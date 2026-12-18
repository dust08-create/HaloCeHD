package hosttest

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #1024 T2-5: host test for src/dev/dbg_d3d.h + dbg_d3d.c.
// Compiles the real dbg_d3d.c and dbg_arena.c as their own TUs (no
// splicing, no includer typedefs). Verifies the 24 B slot layout,
// fail-closed #error without TELEM, zero-cost baseline (TELEM and
// release, macro arguments unevaluated), the 1.5 MB table clamp,
// alloc/free/tombstone reuse, duplicate-alloc refcounting,
// double-free and unknown-free detection, table-full drops, and
// live/peak byte tracking.

const dbgD3DDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "dbg_d3d.h"
#include "dbg_arena.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}
static struct h7_d3d_summary sum;
static void stats(const char *n, uint32_t live, uint32_t bytes, uint32_t peak) {
	eq(n, (uint32_t)h7_d3d_stats(&sum), 0);
	eq("live", sum.live_count, live);
	eq("bytes", sum.live_bytes, bytes);
	eq("peak", sum.peak_bytes, peak);
}
#define OFF(f) ((uint32_t)offsetof(struct h7_d3d_slot, f))
#define A 0x10000000u
#define B 0x10010000u
#define C 0x10020000u
int main(void) {
	_Alignas(16) static uint8_t buf[4096];
	uint32_t i;

	eq("slot_sz", sizeof(struct h7_d3d_slot), 24);
	eq("sum_sz", sizeof(struct h7_d3d_summary), 32);
	eq("ptr_off", OFF(ptr), 0);
	eq("site_off", OFF(site_id), 4);
	eq("bytes_off", OFF(bytes), 8);
	eq("tag_off", OFF(tag), 12);
	eq("epoch_off", OFF(epoch), 14);
	eq("refcnt_off", OFF(refcnt), 16);
	eq("state_off", OFF(state), 20);
	eq("cap_1p5m", H7_D3D_TABLE_MAX, 1536u * 1024u);
	eq("slot_max", H7_D3D_SLOT_MAX, 65536u);

	/* before init: stats zeroes *out, alloc/free refuse, count nothing */
	memset(&sum, 0xFF, sizeof sum);
	eq("stats_preinit", (uint32_t)(h7_d3d_stats(&sum) != 0), 1);
	eq("stats_zeroed", sum.live_count + sum.live_bytes + sum.slot_count, 0);
	eq("stats_null", (uint32_t)(h7_d3d_stats(0) != 0), 1);
	eq("alloc_preinit", (uint32_t)h7_d3d_track_alloc(A, 1, 7, 100, 3),
	   (uint32_t)H7_D3D_ERR);
	eq("free_preinit", (uint32_t)h7_d3d_track_free(A), (uint32_t)H7_D3D_ERR);

	/* init refusals do not latch: a later valid init still works */
	eq("init_zero", (uint32_t)(h7_d3d_init(0) != 0), 1);
	eq("init_tiny", (uint32_t)(h7_d3d_init(23) != 0), 1);
	eq("init_no_arena", (uint32_t)(h7_d3d_init(4096) != 0), 1);
	eq("arena_init", (uint32_t)h7_dbg_arena_init(buf, sizeof buf,
	   H7_DBG_PROBE_D3D, "d3d"), 0);
	/* 8 slots plus a 23 B remainder: capacity floors to a power of two */
	eq("init_ok", (uint32_t)h7_d3d_init(8u * 24u + 23u), 0);
	eq("init_twice", (uint32_t)(h7_d3d_init(4096) != 0), 1);
	stats("stats_init", 0, 0, 0);
	eq("slots_8", sum.slot_count, 8);

	/* alloc three, duplicate one: refcnt rises, totals do not */
	eq("alloc_a", (uint32_t)h7_d3d_track_alloc(A, 1, 7, 100, 3), 0);
	eq("alloc_b", (uint32_t)h7_d3d_track_alloc(B, 2, 7, 200, 3), 0);
	eq("alloc_c", (uint32_t)h7_d3d_track_alloc(C, 3, 8, 300, 3), 0);
	stats("stats_3", 3, 600, 600);
	eq("alloc_dup", (uint32_t)h7_d3d_track_alloc(A, 99, 9, 999, 4),
	   (uint32_t)H7_D3D_DUPLICATE);
	stats("stats_dup", 3, 600, 600);
	eq("dup_1", sum.duplicate_allocs, 1);

	/* free A twice: first drops the duplicate ref, second tombstones */
	eq("free_a1", (uint32_t)h7_d3d_track_free(A), 0);
	stats("stats_refdrop", 3, 600, 600);
	eq("free_a2", (uint32_t)h7_d3d_track_free(A), 0);
	stats("stats_tomb", 2, 500, 600);
	eq("free_a3", (uint32_t)h7_d3d_track_free(A),
	   (uint32_t)H7_D3D_DOUBLE_FREE);
	eq("free_unknown", (uint32_t)h7_d3d_track_free(0x20000000u),
	   (uint32_t)H7_D3D_UNKNOWN_FREE);
	eq("free_null", (uint32_t)h7_d3d_track_free(0), (uint32_t)H7_D3D_ERR);
	eq("alloc_null", (uint32_t)h7_d3d_track_alloc(0, 1, 7, 100, 3),
	   (uint32_t)H7_D3D_ERR);
	stats("stats_errs", 2, 500, 600);
	eq("double_1", sum.double_free_count, 1);
	eq("unknown_1", sum.unknown_free_count, 1);

	/* reallocating the freed ptr reuses a tombstone, peak holds */
	eq("realloc_a", (uint32_t)h7_d3d_track_alloc(A, 9, 7, 50, 4), 0);
	stats("stats_realloc", 3, 550, 600);

	/* fill the remaining five slots, then the table is full */
	for (i = 0; i < 5u; i++)
		eq("fill", (uint32_t)h7_d3d_track_alloc(0x10030000u + i * 0x10000u,
		   10u + i, 7, 20, 4), 0);
	stats("stats_full", 8, 650, 650);
	eq("alloc_full", (uint32_t)h7_d3d_track_alloc(0x10080000u, 20, 7, 40, 4),
	   (uint32_t)H7_D3D_TABLE_FULL);
	/* a duplicate is still found in a table with no empty slot */
	eq("dup_full", (uint32_t)h7_d3d_track_alloc(B, 2, 7, 200, 3),
	   (uint32_t)H7_D3D_DUPLICATE);
	eq("free_b_ref", (uint32_t)h7_d3d_track_free(B), 0);
	stats("stats_drops", 8, 650, 650);
	eq("drops_1", sum.table_full_drops, 1);
	eq("dup_2", sum.duplicate_allocs, 2);

	/* freeing one slot lets the dropped alloc in via its tombstone */
	eq("free_d", (uint32_t)h7_d3d_track_free(0x10030000u), 0);
	eq("alloc_retry", (uint32_t)h7_d3d_track_alloc(0x10080000u, 20, 7, 40, 4), 0);
	stats("stats_retry", 8, 670, 670);
	eq("free_retry", (uint32_t)h7_d3d_track_free(0x10080000u), 0);
	eq("free_retry2", (uint32_t)h7_d3d_track_free(0x10080000u),
	   (uint32_t)H7_D3D_DOUBLE_FREE);
	stats("stats_final", 7, 630, 670);
	eq("double_2", sum.double_free_count, 2);
	eq("unknown_final", sum.unknown_free_count, 1);
	eq("slots_final", sum.slot_count, 8);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgD3DClampDriver = `
#include <stdio.h>
#include <stdint.h>
#include "dbg_d3d.h"
#include "dbg_arena.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}
int main(void) {
	/* arena header + the full 1.5 MB table, with slack */
	_Alignas(16) static uint8_t buf[1600000];
	struct h7_d3d_summary sum;
	eq("arena_init", (uint32_t)h7_dbg_arena_init(buf, sizeof buf,
	   H7_DBG_PROBE_D3D, "d3d"), 0);
	/* an absurd request clamps to the 1.5 MB cap, it does not refuse */
	eq("init_clamp", (uint32_t)h7_d3d_init(0xFFFFFFFFu), 0);
	eq("stats", (uint32_t)h7_d3d_stats(&sum), 0);
	eq("slots_max", sum.slot_count, 65536u);
	eq("alloc", (uint32_t)h7_d3d_track_alloc(0x10000000u, 1, 7, 4096, 1), 0);
	eq("free", (uint32_t)h7_d3d_track_free(0x10000000u), 0);
	eq("stats2", (uint32_t)h7_d3d_stats(&sum), 0);
	eq("live0", sum.live_count, 0);
	eq("peak", sum.peak_bytes, 4096);
	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgD3DOneSlotDriver = `
#include <stdio.h>
#include <stdint.h>
#include "dbg_d3d.h"
#include "dbg_arena.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}
int main(void) {
	_Alignas(16) static uint8_t buf[4096];
	struct h7_d3d_summary sum;
	eq("arena_init", (uint32_t)h7_dbg_arena_init(buf, sizeof buf,
	   H7_DBG_PROBE_D3D, "d3d"), 0);
	eq("init_one", (uint32_t)h7_d3d_init(24u + 23u), 0); /* floors to 1 slot */
	eq("alloc_a", (uint32_t)h7_d3d_track_alloc(0x10000000u, 1, 7, 100, 1), 0);
	eq("alloc_b_full", (uint32_t)h7_d3d_track_alloc(0x10010000u, 2, 7, 100, 1),
	   (uint32_t)H7_D3D_TABLE_FULL);
	eq("dup_a", (uint32_t)h7_d3d_track_alloc(0x10000000u, 1, 7, 100, 1),
	   (uint32_t)H7_D3D_DUPLICATE);
	eq("free_a1", (uint32_t)h7_d3d_track_free(0x10000000u), 0);
	eq("free_a2", (uint32_t)h7_d3d_track_free(0x10000000u), 0);
	eq("free_a3", (uint32_t)h7_d3d_track_free(0x10000000u),
	   (uint32_t)H7_D3D_DOUBLE_FREE);
	eq("alloc_b_reuse", (uint32_t)h7_d3d_track_alloc(0x10010000u, 2, 7, 100, 1), 0);
	eq("stats", (uint32_t)h7_d3d_stats(&sum), 0);
	eq("slots_1", sum.slot_count, 1);
	eq("live_1", sum.live_count, 1);
	eq("drops_1", sum.table_full_drops, 1);
	eq("double_1", sum.double_free_count, 1);
	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgD3DZeroCostDriver = `
#include <stdio.h>
#include "dbg_d3d.h"
#include "dbg_d3d.h" /* include guard */
int main(void) {
	int n = 0;
	int rc = H7_D3D_INIT(n++);
	rc += H7_D3D_TRACK_ALLOC(n++, n++, n++, n++, n++);
	rc += H7_D3D_TRACK_FREE(n++);
	rc += H7_D3D_STATS(n++);
	if (rc != 0 || n != 0) return 1; /* no-op, arguments unevaluated */
	puts("ok");
	return 0;
}
`

func TestDbgD3D(t *testing.T) {
	repo := filepath.Join("..", "..")
	incDir := filepath.Join(repo, "src", "dev")
	impl := filepath.Join(incDir, "dbg_d3d.c")
	arena := filepath.Join(incDir, "dbg_arena.c")

	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}
	// compileAndRun builds the driver together with the real
	// dbg_d3d.c and dbg_arena.c TUs, found via -I; defines selects
	// the flavour (TELEM / H7_DBG_D3D).
	compileAndRun := func(name, code string, defines ...string) {
		t.Helper()
		dir := t.TempDir()
		cpath := filepath.Join(dir, name+".c")
		if err := os.WriteFile(cpath, []byte(code), 0o644); err != nil {
			t.Fatal(err)
		}
		exe := filepath.Join(dir, name)
		if runtime.GOOS == "windows" {
			exe += ".exe"
		}
		args := []string{"-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-I", incDir}
		args = append(args, defines...)
		args = append(args, cpath, impl, arena, "-o", exe)
		if out, err := exec.Command(cc, args...).CombinedOutput(); err != nil {
			t.Fatalf("%s compile failed: %v\n%s", name, err, out)
		}
		var out, errb bytes.Buffer
		cmd := exec.Command(exe)
		cmd.Stdout, cmd.Stderr = &out, &errb
		if err := cmd.Run(); err != nil {
			t.Fatalf("%s run failed: %v\nstdout:\n%s\nstderr:\n%s", name, err, out.String(), errb.String())
		}
		if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
			t.Errorf("%s output = %q, want %q", name, got, "ok")
		}
	}

	// 1. Active tracker: layout, init, alloc/free, duplicate,
	//    double/unknown free, tombstone reuse, full table, peak.
	compileAndRun("dbg_d3d_active", dbgD3DDriver, "-DTELEM=1", "-DH7_DBG_D3D=1")
	// 2. Table-size clamp at the 1.5 MB cap (65536 slots).
	compileAndRun("dbg_d3d_clamp", dbgD3DClampDriver, "-DTELEM=1", "-DH7_DBG_D3D=1")
	// 3. Degenerate 1-slot table (probe mask 0).
	compileAndRun("dbg_d3d_one_slot", dbgD3DOneSlotDriver, "-DTELEM=1", "-DH7_DBG_D3D=1")

	// 4. Fail-closed guard: H7_DBG_D3D without TELEM must not compile,
	//    whether the header or the implementation TU is compiled.
	for _, src := range []string{
		"#include \"dbg_d3d.h\"\n",
		"#include \"dbg_d3d.c\"\n",
	} {
		dir := t.TempDir()
		failSrc := filepath.Join(dir, "fail_no_telem.c")
		if err := os.WriteFile(failSrc, []byte(src), 0o644); err != nil {
			t.Fatal(err)
		}
		failOut, failErr := exec.Command(cc, "-fsyntax-only", "-std=gnu11",
			"-DH7_DBG_D3D=1", "-I", incDir, failSrc).CombinedOutput()
		if failErr == nil || !strings.Contains(string(failOut), "TELEM required") {
			t.Fatalf("expected #error for H7_DBG_D3D without TELEM, got err=%v out=%s", failErr, failOut)
		}
	}

	// 5. Zero-cost baseline: TELEM without H7_DBG_D3D, and release
	//    with neither. Both TUs compile empty; macros are no-ops.
	compileAndRun("dbg_d3d_zerocost_telem", dbgD3DZeroCostDriver, "-DTELEM=1")
	compileAndRun("dbg_d3d_zerocost_release", dbgD3DZeroCostDriver)
}
