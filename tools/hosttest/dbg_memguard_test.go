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

// #1025 T2-6: host test for src/dev/dbg_memguard.h + dbg_memguard.c.
// Compiles the real dbg_memguard.c and dbg_arena.c as their own TUs (no
// splicing, no includer typedefs). Verifies fail-closed #error without
// TELEM, zero-cost baseline compile (with and without TELEM), redzone
// stamp/underflow/overflow detection, poison fill, quarantine FIFO
// eviction by held bytes and by ring capacity, and watch-region CRC-32
// corruption detection.

const dbgMemguardDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "dbg_memguard.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
int main(void) {
	_Alignas(16) static uint8_t arena[65536];
	static uint8_t raw[16 + 64 + 16];
	static uint8_t watch_a[32], watch_b[32];
	static uint8_t regions[16][8];
	uint8_t *payload = raw + 16;
	uint32_t out, i;

	eq("entry_sz", sizeof(struct h7_mg_quarantine_entry), 8);
	eq("cap_1m", H7_MG_QUARANTINE_MAX_BYTES, 1u * 1024u * 1024u);
	eq("watch_max", H7_MG_WATCH_MAX, 16);

	/* redzones: stamp, intact check, pattern bytes, each side tripped */
	memset(raw, 0x11, sizeof raw);
	h7_mg_stamp_redzone(payload, 64);
	eq("rz_ok", (uint32_t)h7_mg_check_redzone(payload, 64), 0);
	eq("rz_lead_pat", raw[0] | (raw[1] << 8) | (raw[2] << 16) | ((uint32_t)raw[3] << 24), 0xDEADBEEFu);
	eq("rz_trail_pat", raw[80] | (raw[81] << 8) | (raw[82] << 16) | ((uint32_t)raw[83] << 24), 0xDEADBEEFu);
	eq("rz_payload_untouched", payload[0] | payload[63], 0x11);
	raw[15] ^= 0xFF; /* last leading guard byte: underflow write */
	eq("rz_under", (uint32_t)h7_mg_check_redzone(payload, 64), H7_MG_UNDERFLOW);
	h7_mg_stamp_redzone(payload, 64);
	raw[16 + 64] ^= 0xFF; /* first trailing guard byte: overflow write */
	eq("rz_over", (uint32_t)h7_mg_check_redzone(payload, 64), H7_MG_OVERFLOW);
	raw[0] ^= 0xFF;
	eq("rz_both", (uint32_t)h7_mg_check_redzone(payload, 64), H7_MG_UNDERFLOW | H7_MG_OVERFLOW);
	eq("rz_null", (uint32_t)h7_mg_check_redzone(0, 64), H7_MG_UNDERFLOW | H7_MG_OVERFLOW);
	h7_mg_stamp_redzone(0, 64); /* must not crash */
	/* zero-length payload: trailing zone starts at buf itself */
	h7_mg_stamp_redzone(payload, 0);
	eq("rz_zero_len", (uint32_t)h7_mg_check_redzone(payload, 0), 0);

	/* poison fill */
	memset(payload, 0, 64);
	h7_mg_poison(payload, 64);
	for (i = 0; i < 64; i++)
		eq("poison_byte", payload[i], 0xA5);
	h7_mg_poison(0, 64); /* must not crash */
	h7_mg_poison(payload, 0);

	/* watch regions: CRC baseline, corruption bitmask, re-baseline */
	memset(watch_a, 0x3C, sizeof watch_a);
	memcpy(watch_b, "123456789", 9);
	memset(watch_b + 9, 0x5A, sizeof watch_b - 9);
	eq("watch_add0", (uint32_t)h7_mg_watch_add(0, watch_a, sizeof watch_a), 0);
	eq("watch_add3", (uint32_t)h7_mg_watch_add(3, watch_b, sizeof watch_b), 0);
	eq("watch_ok", h7_mg_watch_check_all(), 0);
	watch_b[4] ^= 1u;
	eq("watch_bad3", h7_mg_watch_check_all(), 1u << 3);
	watch_a[31] ^= 1u;
	eq("watch_bad03", h7_mg_watch_check_all(), (1u << 0) | (1u << 3));
	watch_a[31] ^= 1u;
	watch_b[4] ^= 1u;
	eq("watch_restored", h7_mg_watch_check_all(), 0);
	eq("watch_id16", (uint32_t)(h7_mg_watch_add(16, watch_a, 8) != 0), 1);
	eq("watch_null", (uint32_t)(h7_mg_watch_add(1, 0, 8) != 0), 1);
	eq("watch_zero", (uint32_t)(h7_mg_watch_add(1, watch_a, 0) != 0), 1);
	watch_a[0] = 0x77; /* legitimate change, then re-baseline slot 0 */
	eq("watch_changed", h7_mg_watch_check_all(), 1u << 0);
	eq("watch_readd", (uint32_t)h7_mg_watch_add(0, watch_a, sizeof watch_a), 0);
	eq("watch_rebaselined", h7_mg_watch_check_all(), 0);
	/* fill every remaining slot: 16 registered regions all check clean */
	for (i = 0; i < 16; i++) {
		memset(regions[i], (int)(0x40 + i), sizeof regions[i]);
		if (i != 0 && i != 3)
			eq("watch_fill", (uint32_t)h7_mg_watch_add(i, regions[i], sizeof regions[i]), 0);
	}
	eq("watch_full_ok", h7_mg_watch_check_all(), 0);
	regions[15][7] ^= 0x80;
	eq("watch_bad15", h7_mg_watch_check_all(), 1u << 15);
	regions[15][7] ^= 0x80;

	/* quarantine: fail-closed before init / before arena init */
	eq("q_push_uninit", (uint32_t)(h7_mg_quarantine_push(0x1000, 16) != 0), 1);
	out = 0xCAFEBABEu;
	eq("q_pop_uninit", (uint32_t)(h7_mg_quarantine_pop(&out) != 0), 1);
	eq("q_pop_uninit_out", out, 0xCAFEBABEu);
	eq("q_init_no_arena", (uint32_t)(h7_mg_init(256) != 0), 1);

	/* 256-byte budget: 32-entry ring, 256 held payload bytes */
	eq("arena_init", (uint32_t)h7_dbg_arena_init(arena, sizeof arena, H7_DBG_PROBE_MEMGUARD, "mgtest"), 0);
	eq("q_init_tiny", (uint32_t)(h7_mg_init(4) != 0), 1);
	eq("q_init_ok", (uint32_t)h7_mg_init(256), 0);
	eq("q_entries", g_h7_mg_q_entries, 32);
	eq("q_init_twice", (uint32_t)(h7_mg_init(256) != 0), 1);
	eq("q_push_null", (uint32_t)(h7_mg_quarantine_push(0, 16) != 0), 1);
	eq("q_push_zero", (uint32_t)(h7_mg_quarantine_push(0x1000, 0) != 0), 1);
	eq("q_push_oversize", (uint32_t)(h7_mg_quarantine_push(0x1000, 257) != 0), 1);

	/* FIFO eviction by held bytes: third 100-byte block evicts the first */
	eq("q_push1", (uint32_t)h7_mg_quarantine_push(0x1000, 100), 0);
	eq("q_push2", (uint32_t)h7_mg_quarantine_push(0x2000, 100), 0);
	eq("q_push3", (uint32_t)h7_mg_quarantine_push(0x3000, 100), 0);
	eq("q_count_2", g_h7_mg_q_count, 2);
	eq("q_held_200", g_h7_mg_q_held_bytes, 200);
	eq("q_evicted_1", g_h7_mg_q_evicted, 1);
	eq("q_pop_a", (uint32_t)h7_mg_quarantine_pop(&out), 0);
	eq("q_pop_a_ptr", out, 0x2000);
	eq("q_pop_b", (uint32_t)h7_mg_quarantine_pop(&out), 0);
	eq("q_pop_b_ptr", out, 0x3000);
	out = 0xCAFEBABEu;
	eq("q_pop_empty", (uint32_t)(h7_mg_quarantine_pop(&out) != 0), 1);
	eq("q_pop_empty_out", out, 0xCAFEBABEu);
	eq("q_pop_null_out", (uint32_t)(h7_mg_quarantine_pop(0) != 0), 1);
	eq("q_held_0", g_h7_mg_q_held_bytes, 0);

	/* FIFO eviction by ring capacity: 33 one-byte blocks in a 32 ring */
	for (i = 0; i < 33; i++)
		eq("q_fill", (uint32_t)h7_mg_quarantine_push(0x10000 + i, 1), 0);
	eq("q_full_count", g_h7_mg_q_count, 32);
	eq("q_full_held", g_h7_mg_q_held_bytes, 32);
	eq("q_evicted_2", g_h7_mg_q_evicted, 2);
	for (i = 1; i < 33; i++) {
		eq("q_drain", (uint32_t)h7_mg_quarantine_pop(&out), 0);
		eq("q_drain_ptr", out, 0x10000 + i); /* oldest (0x10000) evicted */
	}
	eq("q_drained", g_h7_mg_q_count, 0);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgMemguardZeroCostDriver = `
#include <stdio.h>
#include "dbg_memguard.h"
int main(void) {
	static unsigned char buf[64];
	uint32_t out = 0;
	(void)buf; (void)out; /* collapsed macros do not evaluate arguments */
	if (h7_mg_init(1024) != 0) return 1;
	h7_mg_stamp_redzone(buf, sizeof buf);
	if (h7_mg_check_redzone(buf, sizeof buf) != 0) return 1;
	h7_mg_poison(buf, sizeof buf);
	if (h7_mg_quarantine_push(0x1000, 16) != 0) return 1;
	if (h7_mg_quarantine_pop(&out) != -1) return 1; /* nothing retained */
	if (h7_mg_watch_add(0, buf, sizeof buf) != 0) return 1;
	if (h7_mg_watch_check_all() != 0) return 1;
	puts("ok");
	return 0;
}
`

func TestDbgMemguard(t *testing.T) {
	repo := filepath.Join("..", "..")
	incDir := filepath.Join(repo, "src", "dev")
	impl := filepath.Join(incDir, "dbg_memguard.c")
	arena := filepath.Join(incDir, "dbg_arena.c")

	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}
	// compileAndRun builds the driver together with the real
	// dbg_memguard.c and dbg_arena.c TUs, found via -I; defines selects
	// the flavour (TELEM / H7_DBG_MEMGUARD).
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

	// 1. Active Tier-2 memguard unit tests (redzones, poison, quarantine
	// FIFO eviction, watch-region CRC-32).
	compileAndRun("dbg_memguard_active", dbgMemguardDriver, "-DTELEM=1", "-DH7_DBG_MEMGUARD=1")

	// 2. Fail-closed guard: H7_DBG_MEMGUARD without TELEM must not compile.
	dir := t.TempDir()
	failSrc := filepath.Join(dir, "fail_no_telem.c")
	src := "#define H7_DBG_MEMGUARD 1\n#include \"dbg_memguard.h\"\n"
	if err := os.WriteFile(failSrc, []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	failOut, failErr := exec.Command(cc, "-fsyntax-only", "-std=gnu11", "-I", incDir, failSrc).CombinedOutput()
	if failErr == nil || !strings.Contains(string(failOut), "TELEM required") {
		t.Fatalf("expected #error for H7_DBG_MEMGUARD without TELEM, got err=%v out=%s", failErr, failOut)
	}

	// 3. Zero-cost baseline: TELEM without the probe, and neither defined
	// (release/playtest shape).
	compileAndRun("dbg_memguard_zerocost_telem", dbgMemguardZeroCostDriver, "-DTELEM=1")
	compileAndRun("dbg_memguard_zerocost_release", dbgMemguardZeroCostDriver)
}
