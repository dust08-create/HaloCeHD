package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestWldnP4Eval(t *testing.T) {
	dir := t.TempDir()
	driver := filepath.Join(dir, "driver.c")
	bin := filepath.Join(dir, "driver")
	src := `#include <assert.h>
#include <stdio.h>
#define H7_WLDN_P4_HOSTTEST 1
#include "wldn_p4.c"
int main(void) {
  const u32 F_ZERO = 0x00000000u, F_NEG = 0xBF800000u; /* 0.0f, -1.0f */
  const u32 F_TINY = 0x3B000000u; /* ~0.00195f < 1/255 */
  const u32 F_EDGE = 0x3B808081u; /* 1/255 threshold (keep) */
  const u32 F_DIM  = 0x3DC00000u; /* 0.09375f  >= 1/255 (keep) */
  const u32 F_HI   = 0x3F000000u; /* 0.5f */

  /* Lossless sub-1-LSB (< 1/255) skip: skips only when BOTH perp and para are < 1/255 */
  assert(wldn_p4_eval(F_ZERO, F_NEG)  == 1u);
  assert(wldn_p4_eval(F_TINY, F_TINY) == 1u);
  assert(wldn_p4_eval(F_EDGE, F_ZERO) == 0u);
  assert(wldn_p4_eval(F_ZERO, F_EDGE) == 0u);
  assert(wldn_p4_eval(F_DIM,  F_ZERO) == 0u);
  assert(wldn_p4_eval(F_ZERO, F_HI)   == 0u);
  assert(g_wldn_p4_skips == 2u);

  puts("OK");
  return 0;
}
`
	if err := os.WriteFile(driver, []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-I../../src", driver, "-o", bin)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
