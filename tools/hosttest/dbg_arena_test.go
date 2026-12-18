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
// Compiles the real dbg_arena.c as its own TU (no splicing, no includer
// typedefs). Verifies layout/_Static_asserts, fail-closed #error without
// TELEM for every H7_DBG_* probe, zero-cost baseline dev compile (TELEM
// without H7_DBG_*), and init (incl. unaligned-base refusal) + aligned
// bump alloc + overflow/alloc-after-seal refusal + seal CRC-32.

const dbgArenaDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "dbg_arena.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
#define OFF(f) ((uint32_t)offsetof(struct h7_dbg_arena_hdr, f))
int main(void) {
	_Alignas(16) static uint8_t buf[4096];
	void *p1, *p2, *p;
	uint32_t crc, i;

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
	eq("init_null", (uint32_t)(h7_dbg_arena_init(0, 4096, 1, "t") != 0), 1);
	eq("init_small", (uint32_t)(h7_dbg_arena_init(buf, 100, 1, "t") != 0), 1);
	eq("init_huge", (uint32_t)(h7_dbg_arena_init(buf, H7_DBG_RESERVE_MAX + 1u, 1, "t") != 0), 1);
	eq("init_unaligned", (uint32_t)(h7_dbg_arena_init(buf + 1, sizeof buf - 1, 1, "t") != 0), 1);
	eq("alloc_before_init", (uint32_t)(h7_dbg_arena_alloc(1, 16, 0) == 0), 1);

	/* valid init + tag truncation */
	memset(buf, 0xCC, sizeof buf);
	eq("init_ok", (uint32_t)h7_dbg_arena_init(buf, sizeof buf, H7_DBG_PROBE_FLIGHT | H7_DBG_PROBE_NV2A, "0123456789ABCDEFGH"), 0);
	eq("init_magic0", g_h7_dbg_arena->magic, 0);
	eq("init_ver", g_h7_dbg_arena->version, 1);
	eq("init_mask", g_h7_dbg_arena->probe_mask, 3);
	eq("init_total", g_h7_dbg_arena->total_bytes, 4096);
	eq("tag_nul", (uint32_t)g_h7_dbg_arena->build_tag[15], 0);
	eq("tag_len", (uint32_t)strlen(g_h7_dbg_arena->build_tag), 15);
	eq("used_init", g_h7_dbg_arena->used_bytes, 176);

	/* alloc alignment + refusals */
	eq("alloc_zero", (uint32_t)(h7_dbg_arena_alloc(1, 0, 16) == 0), 1);
	eq("alloc_bad_align", (uint32_t)(h7_dbg_arena_alloc(1, 16, 12) == 0), 1);
	p1 = h7_dbg_arena_alloc(H7_DBG_PROBE_FLIGHT, 100, 0);
	eq("p1_ok", (uint32_t)(p1 != 0), 1);
	eq("p1_off", (uint32_t)((uint8_t *)p1 - buf), 176);
	eq("p1_align16", (uint32_t)(((uint8_t *)p1 - buf) & 15u), 0);
	p2 = h7_dbg_arena_alloc(H7_DBG_PROBE_NV2A, 32, 64);
	eq("p2_ok", (uint32_t)(p2 != 0), 1);
	eq("p2_off", (uint32_t)((uint8_t *)p2 - buf), 320);
	eq("p2_align64", (uint32_t)(((uint8_t *)p2 - buf) & 63u), 0);
	eq("alloc_overflow", (uint32_t)(h7_dbg_arena_alloc(H7_DBG_PROBE_STACK, 4096, 16) == 0), 1);
	eq("alloc_wrap", (uint32_t)(h7_dbg_arena_alloc(H7_DBG_PROBE_STACK, 0xFFFFFFFFu, 16) == 0), 1);
	eq("cnt_2", g_h7_dbg_arena->region_count, 2);

	/* fill remaining 6 regions, then 9th must be refused */
	for (i = 0; i < 6; i++) {
		p = h7_dbg_arena_alloc(H7_DBG_PROBE_D3D + i, 16, 16);
		eq("fill_ok", (uint32_t)(p != 0), 1);
	}
	eq("cnt_8", g_h7_dbg_arena->region_count, 8);
	eq("cnt_9_refused", (uint32_t)(h7_dbg_arena_alloc(99, 16, 16) == 0), 1);

	/* seal + CRC verification */
	h7_dbg_arena_seal();
	eq("seal_magic", g_h7_dbg_arena->magic, H7_DBG_ARENA_MAGIC);
	crc = g_h7_dbg_arena->crc32;
	eq("seal_crc_nz", (uint32_t)(crc != 0), 1);
	eq("seal_crc_ok", h7_dbg_arena_crc32(g_h7_dbg_arena), crc);
	eq("crc_null", h7_dbg_arena_crc32(0), 0);
	g_h7_dbg_arena->magic ^= 1u;
	eq("crc_hdr_excl", h7_dbg_arena_crc32(g_h7_dbg_arena), crc);
	g_h7_dbg_arena->magic = H7_DBG_ARENA_MAGIC;
	g_h7_dbg_arena->regions[7].size ^= 1u;
	eq("crc_tamper", (uint32_t)(h7_dbg_arena_crc32(g_h7_dbg_arena) != crc), 1);
	g_h7_dbg_arena->regions[7].size ^= 1u;
	g_h7_dbg_arena->version ^= 1u;
	eq("crc_ver_tamper", (uint32_t)(h7_dbg_arena_crc32(g_h7_dbg_arena) != crc), 1);
	g_h7_dbg_arena->version ^= 1u;
	g_h7_dbg_arena->region_count ^= 1u;
	eq("crc_cnt_tamper", (uint32_t)(h7_dbg_arena_crc32(g_h7_dbg_arena) != crc), 1);
	g_h7_dbg_arena->region_count ^= 1u;
	eq("crc_restored", h7_dbg_arena_crc32(g_h7_dbg_arena), crc);

	/* known-answer CRC vector: fixed header, crc32 field zeroed */
	{
		struct h7_dbg_arena_hdr kat;
		memset(&kat, 0, sizeof kat);
		kat.magic = H7_DBG_ARENA_MAGIC;
		kat.version = 1;
		kat.region_count = 2;
		kat.probe_mask = H7_DBG_PROBE_FLIGHT | H7_DBG_PROBE_NV2A;
		kat.total_bytes = 4096;
		memcpy(kat.build_tag, "test", 4);
		kat.used_bytes = 176;
		kat.regions[0].id = H7_DBG_PROBE_FLIGHT;
		kat.regions[0].offset = 176;
		kat.regions[0].size = 100;
		kat.regions[1].id = H7_DBG_PROBE_NV2A;
		kat.regions[1].offset = 320;
		kat.regions[1].size = 32;
		eq("crc_kat", h7_dbg_arena_crc32(&kat), 0x12b7569fu);
	}

	/* alloc after seal is refused and leaves the header untouched */
	eq("reinit_ok", (uint32_t)h7_dbg_arena_init(buf, sizeof buf, H7_DBG_PROBE_FLIGHT, "t"), 0);
	eq("pre_seal_alloc", (uint32_t)(h7_dbg_arena_alloc(H7_DBG_PROBE_FLIGHT, 16, 16) != 0), 1);
	h7_dbg_arena_seal();
	eq("alloc_after_seal", (uint32_t)(h7_dbg_arena_alloc(H7_DBG_PROBE_NV2A, 16, 16) == 0), 1);
	eq("sealed_cnt", g_h7_dbg_arena->region_count, 1);
	eq("sealed_crc_ok", h7_dbg_arena_crc32(g_h7_dbg_arena), g_h7_dbg_arena->crc32);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const dbgArenaZeroCostDriver = `
#include <stdio.h>
#include "dbg_arena.h"
int main(void) {
	void *p = H7_DBG_ARENA_ALLOC(1, 64, 16);
	int rc = H7_DBG_ARENA_INIT(0, 0, 0, 0);
	H7_DBG_ARENA_SEAL();
	H7_DBG_MARK(1, 2, 3);
	if (p != 0 || rc != 0) return 1;
	puts("ok");
	return 0;
}
`

func TestDbgArena(t *testing.T) {
	repo := filepath.Join("..", "..")
	incDir := filepath.Join(repo, "src", "dev")
	impl := filepath.Join(incDir, "dbg_arena.c")

	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}
	// compileAndRun builds the driver together with the real dbg_arena.c
	// TU, found via -I; defines selects the flavour (TELEM / H7_DBG_*).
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
		args = append(args, cpath, impl, "-o", exe)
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
	compileAndRun("dbg_arena_active", dbgArenaDriver, "-DTELEM=1", "-DH7_DBG_ARENA=1")

	// 2. Fail-closed guard: any H7_DBG_* probe without TELEM must fail to compile
	for _, probe := range []string{
		"H7_DBG_ARENA", "H7_DBG_FLIGHT", "H7_DBG_NV2A",
		"H7_DBG_STACK", "H7_DBG_D3D", "H7_DBG_MEMGUARD",
	} {
		dir := t.TempDir()
		failSrc := filepath.Join(dir, "fail_no_telem.c")
		src := "#define " + probe + " 1\n#include \"dbg_arena.h\"\n"
		if err := os.WriteFile(failSrc, []byte(src), 0o644); err != nil {
			t.Fatal(err)
		}
		failOut, failErr := exec.Command(cc, "-fsyntax-only", "-std=gnu11", "-I", incDir, failSrc).CombinedOutput()
		if failErr == nil || !strings.Contains(string(failOut), "TELEM required") {
			t.Fatalf("expected #error for %s without TELEM, got err=%v out=%s", probe, failErr, failOut)
		}
	}

	// 3. Zero-cost baseline dev compile: TELEM without H7_DBG_*
	compileAndRun("dbg_arena_zerocost", dbgArenaZeroCostDriver, "-DTELEM=1")
}
