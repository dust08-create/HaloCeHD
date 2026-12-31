package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
)

func readSrc1492(t *testing.T, rel string) string {
	t.Helper()
	b, err := os.ReadFile(filepath.Join("..", "..", rel))
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

// TestLimitZeta1492 (#1492): NV_PGRAPH_NSOURCE_LIMIT_ZETA (edx=0x20) on 0x1D94 CLEAR_SURFACE.
// Invariant A: hybrid depth ZETA binding can never exceed the 64 MiB DMA_ZETA window.
// Invariant B: gp_arm/gp_emit_epilogue never restore a ZETA offset/extent past 64 MiB nor emit a wrapped clip rect.
func TestLimitZeta1492(t *testing.T) {
	// --- Static wiring: the production call sites really use the guards (prevents tautological test). ---
	hyb := readSrc1492(t, "src/occ_hyb.c")
	if !strings.Contains(hyb, "hyb_va = hy_depth_va_ok((u32)(uintptr_t)base, granted, 2u * HY_BYTES)") {
		t.Fatal("hy_depth_rebind does not fail-closed through hy_depth_va_ok")
	}
	if !regexp.MustCompile(`(?s)\.req = \{ MEM_OWN_OCC_HYB_DEPTH,.*?MEM_FLAG_LOW_64M.*?\.zone = \(u8\)MEM_ZONE_GENERAL`).MatchString(hyb) {
		t.Fatal("occ_hyb_depth must keep MEM_FLAG_LOW_64M on MEM_ZONE_GENERAL (mem_contract_ok rejects LOW_64M elsewhere)")
	}
	gp := readSrc1492(t, "src/gpu_preempt.c")
	if !strings.Contains(gp, "gp_zoff_ok(zoff, zpitch, zh)") {
		t.Fatal("gp_arm does not call gp_zoff_ok")
	}
	if strings.Count(gp, "gp_clip_last(") < 3 { // definition + 2 uses in gp_emit_epilogue
		t.Fatal("gp_emit_epilogue does not use gp_clip_last for 0x1D98/0x1D9C")
	}
	if strings.Contains(gp, "vx + vw - 1u") || strings.Contains(gp, "vy + vh - 1u") {
		t.Fatal("gp_emit_epilogue still has unguarded vw-1 / vh-1 underflow")
	}
	if !strings.Contains(gp, "if (!vw || !vh) { GP_SF(9); return GP_SID_NONE; }") {
		t.Fatal("gp_arm lost its vw>0 && vh>0 guard")
	}

	// --- memory.c: MEM_FLAG_LOW_64M must be strictly < 64 MiB physical. ---
	mem := readSrc1492(t, "src/memory.c")
	m := regexp.MustCompile(`#define MEM_LOW_MAX\s+0x([0-9A-Fa-f]+)u`).FindStringSubmatch(mem)
	if m == nil {
		t.Fatal("MEM_LOW_MAX not found")
	}
	lowMax, _ := strconv.ParseUint(m[1], 16, 32)
	if lowMax >= 0x04000000 {
		t.Fatalf("MEM_LOW_MAX=%#x not below 64 MiB", lowMax)
	}
	for _, want := range []string{
		"if (low64 && ((mem_ch[ch].base & 0x7FFFFFFFu) + mem_ch[ch].size - 1u) > MEM_LOW_MAX) continue;",
		"hi = (zone == (u8)MEM_ZONE_LOW_DMA || low64) ? MEM_LOW_MAX : MEM_GEN_HI;",
		"if (!low64 && ch == mem_low_wb_chunk) continue;",
	} {
		if !strings.Contains(mem, want) {
			t.Fatalf("memory.c lost LOW_64M strictness: %q", want)
		}
	}

	// --- Dynamic: compile the REAL guard blocks extracted from production sources and exercise them. ---
	hyBlock := extractMarkedBlock(t, "src/occ_hyb.c", "/* HY_DEPTH_GUARD_BEGIN", "/* HY_DEPTH_GUARD_END */")
	gpBlock := extractMarkedBlock(t, "src/gpu_preempt.c", "/* GP_ZETA_GUARD_BEGIN", "/* GP_ZETA_GUARD_END */")
	dir := t.TempDir()
	driver := filepath.Join(dir, "driver.c")
	bin := filepath.Join(dir, "driver.exe")
	csrc := `#include <assert.h>
#include <stdint.h>
#include <stdio.h>
typedef uint32_t u32;
#define HY_BYTES (256u * 144u * 2u)
` + hyBlock + "\n" + gpBlock + `
int main(void) {
  const u32 need = 2u * HY_BYTES, lim = 0x04000000u;
  /* A: hybrid depth */
  assert(hy_depth_va_ok(0x80100000u, need, need) == 1u);            /* low VA ok */
  assert(hy_depth_va_ok(lim - need, need, need) == 1u);             /* ends exactly at limit */
  assert(hy_depth_va_ok(0x80000000u | (lim - need), need, need) == 1u);
  assert(hy_depth_va_ok(0u, need, need) == 0u);                     /* NULL */
  assert(hy_depth_va_ok(0x80100000u, need - 1u, need) == 0u);       /* short grant */
  assert(hy_depth_va_ok(lim - need + 0x1000u, need, need) == 0u);   /* straddles 64 MiB */
  assert(hy_depth_va_ok(lim, need, need) == 0u);                    /* starts at 64 MiB */
  assert(hy_depth_va_ok(0x80000000u | 0x05000000u, need, need) == 0u); /* >= 64 MiB (the #1492 case) */
  assert(hy_depth_va_ok(0x8FFFFFFFu, need, need) == 0u);            /* top of RAM, no wrap */
  /* B: gp_arm ZETA offset/extent (128 MiB DMA_ZETA on 128 MB Xbox; Halo 720p Z lives at ~0x077EC000) */
  const u32 lim128 = 0x08000000u;
  assert(gp_zoff_ok(0x00100000u, 1280u * 2u, 720u) == 1u);
  assert(gp_zoff_ok(0x077EC000u, 1280u * 4u, 720u) == 1u);            /* real 128 MB Xbox 720p Z buffer */
  assert(gp_zoff_ok(lim128 - 0x1000u, 0x1000u, 1u) == 1u);            /* ends exactly at limit */
  assert(gp_zoff_ok(lim128 - 0x1000u, 0x1000u, 2u) == 0u);            /* extent crosses limit */
  assert(gp_zoff_ok(lim128, 64u, 1u) == 0u);
  assert(gp_zoff_ok(0x09000000u, 2560u, 720u) == 0u);                 /* z_off >= 128 MiB */
  assert(gp_zoff_ok(0xFFFFFFFFu, 64u, 1u) == 0u);
  assert(gp_zoff_ok(0u, 16384u, 4096u) == 1u);                        /* 64 MiB inside 128 MiB */
  assert(gp_zoff_ok(0u, 0x10000u, 0x10001u) == 0u);                   /* zh out of range */
  /* B: clip last coordinate: no 0xFFFF wrap for empty viewport */
  assert(gp_clip_last(0u, 0u) == 0u);
  assert(gp_clip_last(100u, 0u) == 100u);
  assert(gp_clip_last(0u, 1280u) == 1279u);
  assert(gp_clip_last(10u, 1u) == 10u);
  puts("OK");
  return 0;
}
`
	if err := os.WriteFile(driver, []byte(csrc), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", driver, "-o", bin).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
