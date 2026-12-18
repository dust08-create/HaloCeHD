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

// #1020 T2-1a: host test for src/dev/dbg_arena.h + dbg_arena.c.
// Verifies layout/_Static_asserts, fail-closed #error without TELEM,
// zero-cost baseline dev compile (TELEM without H7_DBG_*), and
// init + aligned bump alloc + overflow refusal + seal CRC-32.

const dbgArenaDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
#define TELEM 1
#define H7_DBG_ARENA 1
@HEADER@
@IMPL@
static int fails;
static void eq(const char *n, u32 got, u32 want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
#define OFF(f) ((u32)offsetof(struct h7_dbg_arena_hdr, f))
int main(void) {
	static u8 buf[4096];
	void *p1, *p2, *p;
	u32 crc, i;

	eq("reg_sz", sizeof(struct h7_dbg_region), 16);
	eq("hdr_sz", sizeof(struct h7_dbg_arena_hdr), 168);
	eq("magic_off", OFF(magic), 0);
	eq("ver_off", OFF(version), 4);
	eq("cnt_off", OFF(region_count), 6);
	eq("crc_off", OFF(crc32), 8);
	eq("mask_off", OFF(probe_mask), 12);
	eq("tot_off", OFF(total_bytes), 16);
	eq("tag_off", OFF(build_tag), 20);
	eq("used_off", OFF(used_bytes), 36);
	eq("regs_off", OFF(regions), 40);
	eq("cap_10m", H7_DBG_RESERVE_MAX, 10u * 1024u * 1024u);

	/* init refusals */
	eq("init_null", (u32)(h7_dbg_arena_init(0, 4096, 1, "t") != 0), 1);
	eq("init_small", (u32)(h7_dbg_arena_init(buf, 100, 1, "t") != 0), 1);
	eq("init_huge", (u32)(h7_dbg_arena_init(buf, H7_DBG_RESERVE_MAX + 1u, 1, "t") != 0), 1);
	eq("alloc_before_init", (u32)(h7_dbg_arena_alloc(1, 16, 0) == 0), 1);

	/* valid init + tag truncation */
	memset(buf, 0xCC, sizeof buf);
	eq("init_ok", (u32)h7_dbg_arena_init(buf, sizeof buf, H7_DBG_PROBE_FLIGHT | H7_DBG_PROBE_NV2A, "0123456789ABCDEFGH"), 0);
	eq("init_magic0", g_h7_dbg_arena->magic, 0);
	eq("init_ver", g_h7_dbg_arena->version, 1);
	eq("init_mask", g_h7_dbg_arena->probe_mask, 3);
	eq("init_total", g_h7_dbg_arena->total_bytes, 4096);
	eq("tag_nul", (u32)g_h7_dbg_arena->build_tag[15], 0);
	eq("tag_len", (u32)strlen(g_h7_dbg_arena->build_tag), 15);
	eq("used_init", g_h7_dbg_arena->used_bytes, 176);

	/* alloc alignment + refusals */
	eq("alloc_zero", (u32)(h7_dbg_arena_alloc(1, 0, 16) == 0), 1);
	eq("alloc_bad_align", (u32)(h7_dbg_arena_alloc(1, 16, 12) == 0), 1);
	p1 = h7_dbg_arena_alloc(H7_DBG_PROBE_FLIGHT, 100, 0);
	eq("p1_ok", (u32)(p1 != 0), 1);
	eq("p1_off", (u32)((u8 *)p1 - buf), 176);
	eq("p1_align16", (u32)(((u8 *)p1 - buf) & 15u), 0);
	p2 = h7_dbg_arena_alloc(H7_DBG_PROBE_NV2A, 32, 64);
	eq("p2_ok", (u32)(p2 != 0), 1);
	eq("p2_off", (u32)((u8 *)p2 - buf), 320);
	eq("p2_align64", (u32)(((u8 *)p2 - buf) & 63u), 0);
	eq("alloc_overflow", (u32)(h7_dbg_arena_alloc(H7_DBG_PROBE_STACK, 4096, 16) == 0), 1);
	eq("alloc_wrap", (u32)(h7_dbg_arena_alloc(H7_DBG_PROBE_STACK, 0xFFFFFFFFu, 16) == 0), 1);
	eq("cnt_2", g_h7_dbg_arena->region_count, 2);

	/* fill remaining 6 regions, then 9th must be refused */
	for (i = 0; i < 6; i++) {
		p = h7_dbg_arena_alloc(H7_DBG_PROBE_D3D + i, 16, 16);
		eq("fill_ok", (u32)(p != 0), 1);
	}
	eq("cnt_8", g_h7_dbg_arena->region_count, 8);
	eq("cnt_9_refused", (u32)(h7_dbg_arena_alloc(99, 16, 16) == 0), 1);

	/* seal + CRC verification */
	h7_dbg_arena_seal();
	eq("seal_magic", g_h7_dbg_arena->magic, H7_DBG_ARENA_MAGIC);
	crc = g_h7_dbg_arena->crc32;
	eq("seal_crc_nz", (u32)(crc != 0), 1);
	eq("seal_crc_ok", h7_dbg_arena_crc32(g_h7_dbg_arena), crc);
	eq("crc_null", h7_dbg_arena_crc32(0), 0);
	g_h7_dbg_arena->magic ^= 1u;
	eq("crc_hdr_excl", h7_dbg_arena_crc32(g_h7_dbg_arena), crc);
	g_h7_dbg_arena->magic = H7_DBG_ARENA_MAGIC;
	g_h7_dbg_arena->regions[7].size ^= 1u;
	eq("crc_tamper", (u32)(h7_dbg_arena_crc32(g_h7_dbg_arena) != crc), 1);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgArenaZeroCostDriver = `
#include <stdio.h>
#include <stdint.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
#define TELEM 1
@HEADER@
@IMPL@
int main(void) {
	void *p = H7_DBG_ARENA_ALLOC(1, 64, 16);
	H7_DBG_ARENA_INIT(0, 0, 0, 0);
	H7_DBG_ARENA_SEAL();
	H7_DBG_MARK(1, 2, 3);
	if (p != 0) return 1;
	puts("ok");
	return 0;
}
`

func TestDbgArena(t *testing.T) {
	repo := filepath.Join("..", "..")
	read := func(p string) string {
		b, err := os.ReadFile(filepath.Join(repo, p))
		if err != nil {
			t.Fatalf("read %s: %v", p, err)
		}
		return string(b)
	}
	hdr := read("src/dev/dbg_arena.h")
	impl := strings.Replace(read("src/dev/dbg_arena.c"), `#include "dbg_arena.h"`, "", 1)

	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}
	compileAndRun := func(name, code string) {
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
		args := []string{"-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror", cpath, "-o", exe}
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

	// 1. Active Tier-2 arena unit tests (layout, init, align, overflow, cap, seal CRC-32)
	src := strings.Replace(dbgArenaDriver, "@HEADER@", hdr, 1)
	src = strings.Replace(src, "@IMPL@", impl, 1)
	compileAndRun("dbg_arena_active", src)

	// 2. Fail-closed guard: H7_DBG_ARENA without TELEM must fail to compile
	dir := t.TempDir()
	failSrc := filepath.Join(dir, "fail_no_telem.c")
	if err := os.WriteFile(failSrc, []byte("#define H7_DBG_ARENA 1\n"+hdr), 0o644); err != nil {
		t.Fatal(err)
	}
	failOut, failErr := exec.Command(cc, "-fsyntax-only", "-std=gnu11", failSrc).CombinedOutput()
	if failErr == nil || !strings.Contains(string(failOut), "TELEM required") {
		t.Fatalf("expected #error for H7_DBG_ARENA without TELEM, got err=%v out=%s", failErr, failOut)
	}

	// 3. Zero-cost baseline dev compile: TELEM without H7_DBG_*
	zsrc := strings.Replace(dbgArenaZeroCostDriver, "@HEADER@", hdr, 1)
	zsrc = strings.Replace(zsrc, "@IMPL@", impl, 1)
	compileAndRun("dbg_arena_zerocost", zsrc)
}
