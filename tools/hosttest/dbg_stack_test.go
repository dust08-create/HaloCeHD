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

// #1023 T2-4: host test for src/dev/dbg_stack.h + dbg_stack.c.
// Compiles the real dbg_stack.c and dbg_arena.c as their own TUs (no
// splicing, no includer typedefs). Verifies the 64-byte sample layout,
// fail-closed #error without TELEM, zero-cost baseline compile (with
// and without TELEM), canary plant/detect, ring allocation from the
// debug arena (1.0 MB cap, floor to whole samples, refusal paths),
// and wrap-around chronological snapshot.

const dbgStackDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "dbg_stack.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
#define OFF(f) ((uint32_t)offsetof(struct h7_stack_sample, f))
int main(void) {
	_Alignas(16) static uint8_t arena[64u * 1024u];
	struct h7_stack_sample out[8];
	uint32_t canary[8];
	uint32_t words[20];
	uint32_t i, n;

	eq("sample_sz", sizeof(struct h7_stack_sample), 64);
	eq("ms_off", OFF(ms), 0);
	eq("eip_off", OFF(eip), 4);
	eq("esp_off", OFF(esp), 8);
	eq("ebp_off", OFF(ebp), 12);
	eq("words_off", OFF(words), 16);
	eq("ring_max", H7_STACK_RING_MAX, 1024u * 1024u);
	eq("hang_default", g_h7_stack_hang_ms, 250);

	/* before init: push/snapshot refuse, nothing recorded */
	h7_stack_sample_push(1, 2, 3, 4, 0, 0); /* dropped pre-init */
	eq("snap_pre_init", h7_stack_snapshot(out, 8), 0);

	/* canaries: plant, intact, corruption index, restore, bad args */
	h7_stack_canary_plant(canary, 8);
	eq("canary_0", canary[0], H7_STACK_CANARY);
	eq("canary_7", canary[7], H7_STACK_CANARY ^ 7u);
	eq("check_ok", h7_stack_canary_check(canary, 8), 0);
	canary[3] ^= 1u;
	eq("check_idx3", h7_stack_canary_check(canary, 8), 4);
	canary[3] ^= 1u;
	canary[0] = H7_STACK_CANARY ^ 1u; /* shifted word still caught */
	eq("check_idx0", h7_stack_canary_check(canary, 8), 1);
	h7_stack_canary_plant(0, 4); /* no-op; check_null below reports it */
	h7_stack_canary_plant(0, 0);
	eq("check_null", h7_stack_canary_check(0, 4), 5);
	eq("check_empty", h7_stack_canary_check(0, 0), 0);

	/* init a 4-sample ring from the arena */
	eq("arena_init", (uint32_t)h7_dbg_arena_init(arena, sizeof arena,
		H7_DBG_PROBE_STACK, "t"), 0);
	g_h7_stack_hang_ms = 999;
	eq("stack_init", (uint32_t)h7_stack_init(4u * 64u), 0);
	eq("hang_reset", g_h7_stack_hang_ms, 250);
	eq("region_cnt", g_h7_dbg_arena->region_count, 1);
	eq("region_id", g_h7_dbg_arena->regions[0].id, H7_DBG_PROBE_STACK);
	eq("region_sz", g_h7_dbg_arena->regions[0].size, 256);
	eq("reinit_refused", (uint32_t)(h7_stack_init(256) != 0), 1);
	eq("region_cnt2", g_h7_dbg_arena->region_count, 1);

	/* push 6 samples into the 4-deep ring: 0..3, then wrap 4, 5 */
	for (i = 0; i < 20; i++) words[i] = 0xA000u + i;
	for (i = 0; i < 6; i++) {
		h7_stack_sample_push(i * 10u, 0x1000u + i, 0x2000u + i,
			0x3000u + i, words, 20);
	}
	n = h7_stack_snapshot(out, 8);
	eq("snap_n", n, 4);
	for (i = 0; i < 4; i++) {
		eq("snap_ms", out[i].ms, (i + 2u) * 10u);
		eq("snap_eip", out[i].eip, 0x1002u + i);
		eq("snap_esp", out[i].esp, 0x2002u + i);
		eq("snap_ebp", out[i].ebp, 0x3002u + i);
		eq("snap_w0", out[i].words[0], 0xA000u);
		eq("snap_w11", out[i].words[11], 0xA00Bu); /* nwords clamped */
	}
	/* truncated snapshot keeps the newest samples, in order */
	n = h7_stack_snapshot(out, 2);
	eq("snap2_n", n, 2);
	eq("snap2_ms0", out[0].ms, 40);
	eq("snap2_ms1", out[1].ms, 50);
	eq("snap_null", h7_stack_snapshot(0, 4), 0);
	eq("snap_zero", h7_stack_snapshot(out, 0), 0);

	/* short / null word lists zero-fill the tail */
	h7_stack_sample_push(60, 1, 2, 3, words, 2);
	h7_stack_sample_push(70, 1, 2, 3, 0, 12);
	n = h7_stack_snapshot(out, 8);
	eq("snap_n2", n, 4);
	eq("short_ms", out[2].ms, 60);
	eq("short_w1", out[2].words[1], 0xA001u);
	eq("short_w2", out[2].words[2], 0);
	eq("short_w11", out[2].words[11], 0);
	eq("nullw_ms", out[3].ms, 70);
	eq("nullw_w0", out[3].words[0], 0);
	eq("nullw_w11", out[3].words[11], 0);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

// Refusal paths plus ring_bytes floored to whole samples: init before
// the arena, init too large for the arena (state not poisoned), then
// a 200-byte request floors to a 3-sample / 192-byte ring.
const dbgStackRefusalDriver = `
#include <stdio.h>
#include <stdint.h>
#include "dbg_stack.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
int main(void) {
	_Alignas(16) static uint8_t arena[4096];
	struct h7_stack_sample out[4];
	uint32_t i;

	eq("init_no_arena", (uint32_t)(h7_stack_init(256) != 0), 1);
	eq("arena_init", (uint32_t)h7_dbg_arena_init(arena, sizeof arena,
		H7_DBG_PROBE_STACK, "t"), 0);
	eq("init_too_big", (uint32_t)(h7_stack_init(H7_STACK_RING_MAX) != 0), 1);
	eq("init_floor", (uint32_t)h7_stack_init(200), 0);
	eq("region_sz", g_h7_dbg_arena->regions[0].size, 192);
	for (i = 0; i < 4; i++)
		h7_stack_sample_push(i, 0, 0, 0, 0, 0);
	eq("snap_n", h7_stack_snapshot(out, 4), 3);
	eq("snap_oldest", out[0].ms, 1);
	eq("snap_newest", out[2].ms, 3);
	if (fails) return 1;
	puts("ok");
	return 0;
}
`

// 1.0 MB cap: STACK_INIT_BYTES is 0 (selects the full ring) in one
// run and 2 MB (clamped to the cap) in the other; either way the
// arena region must be exactly H7_STACK_RING_MAX.
const dbgStackCapDriver = `
#include <stdio.h>
#include <stdint.h>
#include "dbg_stack.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
int main(void) {
	_Alignas(16) static uint8_t arena[H7_STACK_RING_MAX + 4096u];
	struct h7_stack_sample out[1];

	eq("arena_init", (uint32_t)h7_dbg_arena_init(arena, sizeof arena,
		H7_DBG_PROBE_STACK, "t"), 0);
	eq("stack_init", (uint32_t)h7_stack_init(STACK_INIT_BYTES), 0);
	eq("region_sz", g_h7_dbg_arena->regions[0].size, H7_STACK_RING_MAX);
	h7_stack_sample_push(7, 8, 9, 10, 0, 0);
	eq("snap_n", h7_stack_snapshot(out, 1), 1);
	eq("snap_ms", out[0].ms, 7);
	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgStackZeroCostDriver = `
#include <stdio.h>
#include "dbg_stack.h"
int main(void) {
	int n = 0;
	int rc = H7_STACK_INIT(n++);
	unsigned int bad = H7_STACK_CANARY_CHECK(0, 4);
	unsigned int got = H7_STACK_SNAPSHOT(0, 4);
	H7_STACK_CANARY_PLANT(0, 4);
	H7_STACK_SAMPLE_PUSH(1, 2, 3, 4, 0, 0);
	if (rc != 0 || bad != 0 || got != 0 || n != 0) return 1;
	puts("ok");
	return 0;
}
`

func TestDbgStack(t *testing.T) {
	repo := filepath.Join("..", "..")
	incDir := filepath.Join(repo, "src", "dev")
	impls := []string{
		filepath.Join(incDir, "dbg_stack.c"),
		filepath.Join(incDir, "dbg_arena.c"),
	}

	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}
	// compileAndRun builds the driver together with the real
	// dbg_stack.c + dbg_arena.c TUs, found via -I; defines selects
	// the flavour (TELEM / H7_DBG_STACK).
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
		args = append(args, cpath)
		args = append(args, impls...)
		args = append(args, "-o", exe)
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

	active := []string{"-DTELEM=1", "-DH7_DBG_STACK=1"}

	// 1. Active sampler: layout, canaries, wrap-around snapshot.
	compileAndRun("dbg_stack_active", dbgStackDriver, active...)

	// 2. Refusals (no arena, arena too small) and size flooring.
	compileAndRun("dbg_stack_refusal", dbgStackRefusalDriver, active...)

	// 3. 1.0 MB cap: 0 selects the full ring, 2 MB clamps to it.
	compileAndRun("dbg_stack_cap_default", dbgStackCapDriver,
		append(active, "-DSTACK_INIT_BYTES=0")...)
	compileAndRun("dbg_stack_cap_clamp", dbgStackCapDriver,
		append(active, "-DSTACK_INIT_BYTES=(2u*1024u*1024u)")...)

	// 4. Fail-closed guard: H7_DBG_STACK without TELEM must not compile.
	dir := t.TempDir()
	failSrc := filepath.Join(dir, "fail_no_telem.c")
	src := "#define H7_DBG_STACK 1\n#include \"dbg_stack.h\"\n"
	if err := os.WriteFile(failSrc, []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	failOut, failErr := exec.Command(cc, "-fsyntax-only", "-std=gnu11", "-I", incDir, failSrc).CombinedOutput()
	if failErr == nil || !strings.Contains(string(failOut), "TELEM required") {
		t.Fatalf("expected #error for H7_DBG_STACK without TELEM, got err=%v out=%s", failErr, failOut)
	}

	// 5. Zero-cost baseline: TELEM without H7_DBG_STACK, and neither.
	compileAndRun("dbg_stack_zerocost_telem", dbgStackZeroCostDriver, "-DTELEM=1")
	compileAndRun("dbg_stack_zerocost_plain", dbgStackZeroCostDriver)
}
