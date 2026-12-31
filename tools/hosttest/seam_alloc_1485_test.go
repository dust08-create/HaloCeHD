package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// TestSeamAlloc1485 (#1485): compiles the real se_kalloc + se_palloc blocks from src/seam.c
// and verifies (1) prot==4 CPU-only >GS_HIGHEST fallback while GPU prot!=4 stays <=GS_HIGHEST,
// (2) sub-1MB halving fallback under fragmentation, and (3) clean se_nomem=1 on exhaustion.
func TestSeamAlloc1485(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "src", "seam.c"))
	if err != nil {
		t.Fatal(err)
	}
	s := string(raw)
	if !strings.Contains(s, "b >>= 1") {
		t.Fatal("src/seam.c se_palloc missing halving fallback loop")
	}
	if !strings.Contains(s, "if (prot == 4u && sz)") {
		t.Fatal("src/seam.c se_kalloc missing prot==4 >GS_HIGHEST fallback")
	}
	kblk := extractMarkedBlock(t, "src/seam.c", "/* SEAM_KALLOC_1485_BEGIN", "/* SEAM_KALLOC_1485_END */")
	pblk := extractMarkedBlock(t, "src/seam.c", "/* SEAM_PALLOC_1485_BEGIN", "/* SEAM_PALLOC_1485_END */")
	driver := `#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef uint32_t u32;
#define SE_NI static
#define SE_BLK 0x100000u
#define SB_PAGES 0
static u32 seam_bst[4], gsurf_perm_bytes, se_nomem, g_budget = 6u << 20, g_max_contig = SE_BLK;
static int g_low_full = 0;
static u32 g_next_va = 0x05000000u;
struct se_pool { u32 blk[64], nblk, nmax, bump, bend, bytes, want, ar; };
static void se_zero32(u32 *d, u32 n) { (void)d; (void)n; }
static void se_inc(u32 *p) { (*p)++; }
static u32 se_aused(void) { return 0; }
static u32 se_budget(void) { return g_budget; }
static void se_apeak(void) {}
static u32 gsurf_perm_alloc(u32 n, u32 prot) {
    (void)prot;
    if (g_low_full || n > g_max_contig) return 0u;
    gsurf_perm_bytes += n;
    u32 va = 0x01000000u + n;
    return va;
}
static u32 GS_KALLOC(u32 sz, u32 lo, u32 hi, u32 aln, u32 prot) {
    (void)lo; (void)aln; (void)prot;
    if (hi != 0xFFFFFFFFu || sz > g_max_contig) return 0u;
    u32 va = g_next_va;
    g_next_va += sz;
    return va;
}
` + kblk + "\n" + pblk + `
int main(void) {
    struct se_pool p;
    memset(&p, 0, sizeof p);
    p.nmax = 64u; p.ar = 1u; p.want = 0u;
    /* 1. Low-64M full + fragmented upper RAM (max 256 KiB): 1 MiB fails, halves to 256 KiB and succeeds. */
    g_low_full = 1; g_max_contig = 256u << 10;
    u32 va = se_palloc(&p, 24u << 10);
    assert(va >= 0x05000000u && se_nomem == 0u && p.nblk == 1u && p.bytes == (256u << 10));
    /* 2. prot==4 CPU table succeeds when low-64M is full; GPU prot=0x404 fails closed. */
    assert(se_kalloc(64u << 10, 4u) >= 0x05000000u);
    assert(se_kalloc(64u << 10, 0x404u) == 0u);
    /* 3. Opposite regime: max_contig < request -> sets se_nomem=1 cleanly without corrupting pool. */
    g_max_contig = 4096u;
    assert(se_palloc(&p, 512u << 10) == 0u && se_nomem == 1u && p.nblk == 1u);
    return 0;
}
`
	dir := t.TempDir()
	src, bin := filepath.Join(dir, "t.c"), filepath.Join(dir, "t.exe")
	if err := os.WriteFile(src, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-int-to-pointer-cast", src, "-o", bin).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
