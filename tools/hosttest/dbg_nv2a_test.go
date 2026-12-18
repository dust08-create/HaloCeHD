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

// #1022 T2-3: host test for src/dev/dbg_nv2a.h + dbg_nv2a.c.
// Compiles the real dbg_nv2a.c and dbg_arena.c as their own TUs (no
// splicing, no includer typedefs). Verifies 24 B kick / 48 B snapshot
// layout, fail-closed #error without TELEM, zero-cost baseline dev
// compile (TELEM without H7_DBG_NV2A), arena-backed ring init, kick
// wrap-around order, stall classification, and snapshot CRC-32.

const dbgNv2aDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "dbg_arena.h"
#include "dbg_nv2a.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
int main(void) {
	_Alignas(16) static uint8_t buf[65536];
	struct h7_nv2a_kick k;
	struct h7_nv2a_snap s;
	uint32_t i;

	eq("kick_sz", sizeof(struct h7_nv2a_kick), 24);
	eq("snap_sz", sizeof(struct h7_nv2a_snap), 48);
	eq("kick_flags_off", offsetof(struct h7_nv2a_kick, flags), 0x14);
	eq("snap_stalled_off", offsetof(struct h7_nv2a_snap, stalled), 0x24);
	eq("snap_crc_off", offsetof(struct h7_nv2a_snap, crc32), 0x2C);
	eq("ring_max", H7_NV2A_RING_MAX, 2u * 1024u * 1024u);

	/* refusals before init / without an arena */
	eq("log_before_init", (uint32_t)(h7_nv2a_log_kick(1, 2, 3, 4, 5, 6) != 0), 1);
	eq("count_0", h7_nv2a_count(), 0);
	eq("cap_0", h7_nv2a_capacity(), 0);
	eq("get_empty", (uint32_t)(h7_nv2a_get(0, &k) != 0), 1);
	eq("init_zero", (uint32_t)(h7_nv2a_init(0) != 0), 1);
	eq("init_tiny", (uint32_t)(h7_nv2a_init(23) != 0), 1);
	eq("init_no_arena", (uint32_t)(h7_nv2a_init(4096) != 0), 1);

	/* arena + 4-record ring (trailing partial record is dropped) */
	eq("arena_init", (uint32_t)h7_dbg_arena_init(buf, sizeof buf, H7_DBG_PROBE_NV2A, "nv2a"), 0);
	eq("init_ok", (uint32_t)h7_nv2a_init(4 * 24 + 7), 0);
	eq("cap_4", h7_nv2a_capacity(), 4);
	eq("init_twice", (uint32_t)(h7_nv2a_init(4096) != 0), 1);
	eq("region_id", g_h7_dbg_arena->regions[0].id, H7_DBG_PROBE_NV2A);
	eq("region_size", g_h7_dbg_arena->regions[0].size, 96);

	/* log 6 kicks into a 4-record ring: 2 oldest overwritten */
	for (i = 0; i < 6; i++)
		eq("log_ok", (uint32_t)h7_nv2a_log_kick(100 + i, 0x1000 + i, 0x2000 + i, 50 + i, 7, i), 0);
	eq("count_4", h7_nv2a_count(), 4);
	for (i = 0; i < 4; i++) {
		eq("get_ok", (uint32_t)h7_nv2a_get(i, &k), 0);
		eq("get_ms", k.ms, 102 + i);
		eq("get_put", k.put, 0x1002 + i);
		eq("get_get", k.get, 0x2002 + i);
		eq("get_fence", k.fence_id, 52 + i);
		eq("get_tag", k.state_tag, 7);
		eq("get_flags", k.flags, 2 + i);
	}
	eq("get_oob", (uint32_t)(h7_nv2a_get(4, &k) != 0), 1);
	eq("get_null", (uint32_t)(h7_nv2a_get(0, 0) != 0), 1);

	/* stall classification: put != get, pgraph_status, neither */
	eq("snap_null", (uint32_t)(h7_nv2a_capture_snap(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0) != 0), 1);
	eq("snap_ok", (uint32_t)h7_nv2a_capture_snap(&s, 1000, 0x11, 0x22, 0x3000, 0x2000, 0, 0x33, 0x44, 0x80000000u, 77), 0);
	eq("snap_stalled_putget", s.stalled, 1);
	eq("snap_fields", s.pfifo_put + s.pfifo_get + s.last_fence, 0x3000 + 0x2000 + 77);
	eq("snap_crc_kat", s.crc32, 0x4b6757ccu);
	eq("snap_crc_ok", h7_nv2a_snap_crc32(&s), s.crc32);
	eq("snap_crc_null", h7_nv2a_snap_crc32(0), 0);
	s.pfifo_put ^= 1u;
	eq("snap_crc_tamper", (uint32_t)(h7_nv2a_snap_crc32(&s) != s.crc32), 1);

	eq("snap_pgraph", (uint32_t)h7_nv2a_capture_snap(&s, 1001, 0, 0, 0x2000, 0x2000, 1, 0, 0, 0, 78), 0);
	eq("snap_stalled_pgraph", s.stalled, 1);
	eq("snap_idle", (uint32_t)h7_nv2a_capture_snap(&s, 1002, 0, 0, 0x2000, 0x2000, 0, 0, 0, 0, 79), 0);
	eq("snap_not_stalled", s.stalled, 0);
	eq("snap_idle_crc_ok", h7_nv2a_snap_crc32(&s), s.crc32);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgNv2aZeroCostDriver = `
#include <stdio.h>
#include "dbg_nv2a.h"
int main(void) {
	int rc = H7_NV2A_INIT(2097152);
	H7_NV2A_LOG_KICK(1, 2, 3, 4, 5, 6);
	H7_NV2A_CAPTURE_SNAP(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0);
	if (rc != 0) return 1;
	puts("ok");
	return 0;
}
`

func TestDbgNv2a(t *testing.T) {
	repo := filepath.Join("..", "..")
	incDir := filepath.Join(repo, "src", "dev")
	impls := []string{
		filepath.Join(incDir, "dbg_nv2a.c"),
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
	// dbg_nv2a.c + dbg_arena.c TUs, found via -I; defines selects
	// the flavour (TELEM / H7_DBG_NV2A).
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

	// 1. Active NV2A probe tests (layout, ring wrap, stall, CRC-32)
	compileAndRun("dbg_nv2a_active", dbgNv2aDriver, "-DTELEM=1", "-DH7_DBG_NV2A=1")

	// 2. Fail-closed guard: H7_DBG_NV2A without TELEM must not compile,
	// via either header.
	for _, hdr := range []string{"dbg_nv2a.h", "dbg_arena.h"} {
		dir := t.TempDir()
		failSrc := filepath.Join(dir, "fail_no_telem.c")
		src := "#define H7_DBG_NV2A 1\n#include \"" + hdr + "\"\n"
		if err := os.WriteFile(failSrc, []byte(src), 0o644); err != nil {
			t.Fatal(err)
		}
		failOut, failErr := exec.Command(cc, "-fsyntax-only", "-std=gnu11", "-I", incDir, failSrc).CombinedOutput()
		if failErr == nil || !strings.Contains(string(failOut), "TELEM required") {
			t.Fatalf("expected #error for H7_DBG_NV2A without TELEM via %s, got err=%v out=%s", hdr, failErr, failOut)
		}
	}

	// 3. Zero-cost baseline dev compile: TELEM without H7_DBG_NV2A
	compileAndRun("dbg_nv2a_zerocost", dbgNv2aZeroCostDriver, "-DTELEM=1")
}
