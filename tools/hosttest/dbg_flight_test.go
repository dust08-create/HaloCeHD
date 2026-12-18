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

// #1021 T2-2: host test for src/dev/dbg_flight.h + dbg_flight.c.
// Compiles the real dbg_flight.c and dbg_arena.c as their own TUs (no
// splicing, no includer typedefs). Verifies the 16 B event layout,
// fail-closed #error without TELEM, zero-cost collapse without
// H7_DBG_FLIGHT (arguments unevaluated), category-mask filtering,
// power-of-two ring sizing with the 4 MB clamp, fail-closed init on
// arena allocation failure, wrap-around chronological snapshot
// (most-recent truncation), and freeze behavior.

const dbgFlightDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "dbg_flight.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
#define OFF(f) ((uint32_t)offsetof(struct h7_flight_ev, f))
int main(void) {
	_Alignas(16) static uint8_t buf[65536];
	struct h7_flight_ev out[16];
	uint32_t i, n;

	eq("ev_sz", sizeof(struct h7_flight_ev), 16);
	eq("tsc_off", OFF(tsc_lo), 0);
	eq("cat_off", OFF(cat), 4);
	eq("ev_off", OFF(ev_id), 6);
	eq("arg0_off", OFF(arg0), 8);
	eq("arg1_off", OFF(arg1), 12);
	eq("cap_4m", H7_FLIGHT_MAX_BYTES, 4u * 1024u * 1024u);
	eq("cat_bits", H7_FLIGHT_CAT_FRAME | H7_FLIGHT_CAT_PHASE | H7_FLIGHT_CAT_AI |
		H7_FLIGHT_CAT_OCC | H7_FLIGHT_CAT_D3D | H7_FLIGHT_CAT_AUDIO |
		H7_FLIGHT_CAT_WAIT, 0x7Fu);

	eq("arena_init", (uint32_t)h7_dbg_arena_init(buf, sizeof buf, H7_DBG_PROBE_FLIGHT, "t"), 0);
	eq("flight_init", (uint32_t)h7_flight_init(256), 0);
	eq("entries_16", g_h7_flight_entries, 16);
	eq("ring_ok", (uint32_t)(g_h7_flight_ring != 0), 1);
	eq("mask_all", g_h7_flight_mask, H7_FLIGHT_CAT_ALL);
	eq("written_0", g_h7_flight_written, 0);
	eq("frozen_0", g_h7_flight_frozen, 0);
	eq("region_id", g_h7_dbg_arena->regions[0].id, H7_DBG_PROBE_FLIGHT);
	eq("region_sz", g_h7_dbg_arena->regions[0].size, 256);

	/* category filtering: only FRAME passes, cat 0 never does */
	g_h7_flight_mask = H7_FLIGHT_CAT_FRAME;
	h7_flight_log(H7_FLIGHT_CAT_AI, 100, 1, 2, 3);
	h7_flight_log(0, 101, 1, 2, 3);
	eq("filtered_out", g_h7_flight_written, 0);
	h7_flight_log(H7_FLIGHT_CAT_FRAME, 100, 1, 2, 3);
	eq("filtered_in", g_h7_flight_written, 1);
	g_h7_flight_mask = H7_FLIGHT_CAT_ALL;

	/* wrap: 20 more events into a 16-entry ring (21 written total) */
	for (i = 0; i < 20; i++)
		h7_flight_log(H7_FLIGHT_CAT_PHASE, (uint16_t)i, i, i + 100, 1000 + i);
	eq("written_21", g_h7_flight_written, 21);

	/* snapshot: retained 16, oldest-to-newest = ev 4..19 */
	memset(out, 0xCC, sizeof out);
	n = h7_flight_snapshot(out, 16);
	eq("snap_n", n, 16);
	for (i = 0; i < 16; i++) {
		eq("snap_ev", out[i].ev_id, 4 + i);
		eq("snap_cat", out[i].cat, H7_FLIGHT_CAT_PHASE);
		eq("snap_arg0", out[i].arg0, 4 + i);
		eq("snap_arg1", out[i].arg1, 104 + i);
		eq("snap_tsc", out[i].tsc_lo, 1004 + i);
	}
	/* truncated snapshot keeps the most recent events, in order */
	n = h7_flight_snapshot(out, 4);
	eq("snap_trunc_n", n, 4);
	for (i = 0; i < 4; i++)
		eq("snap_trunc_ev", out[i].ev_id, 16 + i);
	eq("snap_null", h7_flight_snapshot(0, 4), 0);
	eq("snap_zero", h7_flight_snapshot(out, 0), 0);

	/* freeze: further logging is skipped, ring is preserved */
	h7_flight_freeze();
	eq("frozen_1", g_h7_flight_frozen, 1);
	h7_flight_log(H7_FLIGHT_CAT_FRAME, 99, 0, 0, 0);
	eq("frozen_written", g_h7_flight_written, 21);
	h7_flight_freeze();
	n = h7_flight_snapshot(out, 16);
	eq("frozen_snap_n", n, 16);
	eq("frozen_snap_first", out[0].ev_id, 4);
	eq("frozen_snap_last", out[15].ev_id, 19);

	/* a second init is refused and leaves the ring untouched */
	eq("reinit_refused", (uint32_t)(h7_flight_init(256) != 0), 1);
	eq("reinit_entries", g_h7_flight_entries, 16);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgFlightFailDriver = `
#include <stdio.h>
#include <stdint.h>
#include "dbg_flight.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
int main(void) {
	_Alignas(16) static uint8_t buf[4096];
	struct h7_flight_ev out[4];

	/* before init: logging and snapshot are no-ops, freeze still sticks */
	h7_flight_log(H7_FLIGHT_CAT_FRAME, 1, 0, 0, 0);
	eq("preinit_written", g_h7_flight_written, 0);
	eq("preinit_snap", h7_flight_snapshot(out, 4), 0);
	h7_flight_freeze();
	eq("preinit_frozen", g_h7_flight_frozen, 1);

	/* fail-closed: no arena yet, and sub-entry ring sizes */
	eq("init_no_arena", (uint32_t)(h7_flight_init(4096) != 0), 1);
	eq("init_zero", (uint32_t)(h7_flight_init(0) != 0), 1);
	eq("init_sub_entry", (uint32_t)(h7_flight_init(15) != 0), 1);
	eq("fail_ring_null", (uint32_t)(g_h7_flight_ring == 0), 1);
	eq("fail_entries_0", g_h7_flight_entries, 0);

	/* fail-closed on arena allocation failure, then retry smaller */
	eq("arena_init", (uint32_t)h7_dbg_arena_init(buf, sizeof buf, H7_DBG_PROBE_FLIGHT, "t"), 0);
	eq("init_too_big", (uint32_t)(h7_flight_init(8192) != 0), 1);
	eq("toobig_ring_null", (uint32_t)(g_h7_flight_ring == 0), 1);
	g_h7_flight_mask = H7_FLIGHT_CAT_WAIT; /* poked before init: must stick */
	eq("init_retry", (uint32_t)h7_flight_init(1024), 0);
	eq("retry_entries", g_h7_flight_entries, 64);
	eq("retry_unfrozen", g_h7_flight_frozen, 0);
	eq("mask_stuck", g_h7_flight_mask, H7_FLIGHT_CAT_WAIT);
	h7_flight_log(H7_FLIGHT_CAT_FRAME, 2, 0, 0, 0);
	eq("mask_filtered", g_h7_flight_written, 0);
	h7_flight_log(H7_FLIGHT_CAT_WAIT, 3, 0, 0, 0);
	eq("mask_passed", g_h7_flight_written, 1);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgFlightClampDriver = `
#include <stdio.h>
#include <stdint.h>
#include "dbg_flight.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
int main(void) {
	_Alignas(16) static uint8_t buf[5u * 1024u * 1024u];
	struct h7_flight_ev out[1];

	eq("arena_init", (uint32_t)h7_dbg_arena_init(buf, sizeof buf, H7_DBG_PROBE_FLIGHT, "t"), 0);
	/* ring_bytes above the cap clamps to exactly 4 MB / 262144 entries */
	eq("init_clamp", (uint32_t)h7_flight_init(64u * 1024u * 1024u), 0);
	eq("clamp_entries", g_h7_flight_entries, 262144);
	eq("clamp_region_sz", g_h7_dbg_arena->regions[0].size, H7_FLIGHT_MAX_BYTES);
	h7_flight_log(H7_FLIGHT_CAT_OCC, 7, 8, 9, 10);
	eq("clamp_snap", h7_flight_snapshot(out, 1), 1);
	eq("clamp_ev", out[0].ev_id, 7);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgFlightPow2Driver = `
#include <stdio.h>
#include <stdint.h>
#include "dbg_flight.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
int main(void) {
	_Alignas(16) static uint8_t buf[65536];

	eq("arena_init", (uint32_t)h7_dbg_arena_init(buf, sizeof buf, H7_DBG_PROBE_FLIGHT, "t"), 0);
	/* 1000 bytes = 62 entries, rounded down to 32 entries / 512 bytes */
	eq("init_pow2", (uint32_t)h7_flight_init(1000), 0);
	eq("pow2_entries", g_h7_flight_entries, 32);
	eq("pow2_region_sz", g_h7_dbg_arena->regions[0].size, 512);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgFlightZeroCostDriver = `
#include <stdio.h>
#include "dbg_flight.h"
int main(void) {
	int n = 0;
	int rc = H7_FLIGHT_INIT(4096);
	H7_FLIGHT_LOG(1, 2, n++, n++, n++);
	H7_FLIGHT_FREEZE();
	if (rc != 0 || n != 0) return 1; /* arguments must not be evaluated */
	if (H7_FLIGHT_SNAPSHOT(0, 0) != 0) return 1;
	puts("ok");
	return 0;
}
`

func TestDbgFlight(t *testing.T) {
	repo := filepath.Join("..", "..")
	incDir := filepath.Join(repo, "src", "dev")
	flightImpl := filepath.Join(incDir, "dbg_flight.c")
	arenaImpl := filepath.Join(incDir, "dbg_arena.c")

	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}
	// compileAndRun builds the driver together with the real dbg_flight.c
	// and dbg_arena.c TUs, found via -I; defines selects the flavour
	// (TELEM / H7_DBG_FLIGHT).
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
		args = append(args, cpath, flightImpl, arenaImpl, "-o", exe)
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

	active := []string{"-DTELEM=1", "-DH7_DBG_FLIGHT=1"}

	// 1. Active flight recorder: layout, filtering, wrap snapshot, freeze
	compileAndRun("dbg_flight_active", dbgFlightDriver, active...)

	// 2. Fail-closed init: no arena, sub-entry size, allocation failure
	compileAndRun("dbg_flight_failclosed", dbgFlightFailDriver, active...)

	// 3. 4 MB clamp and power-of-two round-down of the entry count
	compileAndRun("dbg_flight_clamp", dbgFlightClampDriver, active...)
	compileAndRun("dbg_flight_pow2", dbgFlightPow2Driver, active...)

	// 4. Fail-closed guard: H7_DBG_FLIGHT without TELEM must not compile,
	//    whether reached through the header or the implementation TU
	dir := t.TempDir()
	failSrc := filepath.Join(dir, "fail_no_telem.c")
	if err := os.WriteFile(failSrc, []byte("#define H7_DBG_FLIGHT 1\n#include \"dbg_flight.h\"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	for _, src := range []string{failSrc, flightImpl} {
		failOut, failErr := exec.Command(cc, "-fsyntax-only", "-std=gnu11",
			"-DH7_DBG_FLIGHT=1", "-I", incDir, src).CombinedOutput()
		if failErr == nil || !strings.Contains(string(failOut), "TELEM required") {
			t.Fatalf("expected #error for %s without TELEM, got err=%v out=%s", src, failErr, failOut)
		}
	}

	// 5. Zero-cost collapse: baseline dev (TELEM, no probe) and release
	//    (no defines at all); macro arguments are not evaluated
	compileAndRun("dbg_flight_zerocost_dev", dbgFlightZeroCostDriver, "-DTELEM=1")
	compileAndRun("dbg_flight_zerocost_release", dbgFlightZeroCostDriver)
}
