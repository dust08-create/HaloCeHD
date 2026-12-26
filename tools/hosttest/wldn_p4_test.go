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
  const u32 F_DIM  = 0x3DC00000u; /* 0.09375f  < 0.18f */
  const u32 F_HI   = 0x3F000000u; /* 0.5f */

  /* Step 0: lossless sub-1-LSB skips, visible keeps bx */
  assert((wldn_p4_eval(0, 0, F_ZERO, F_NEG) >> 16) == 1u);
  assert((wldn_p4_eval(0, 0, F_TINY, F_TINY) >> 16) == 1u);
  assert(wldn_p4_eval(0, 0, F_DIM, F_ZERO) == 0u);
  assert(wldn_p4_eval(0, 2, F_ZERO, F_HI)  == 2u);

  /* Step 1: bx=0 -> bx=1, bx=1/2 unchanged */
  assert(wldn_p4_eval(1, 0, F_HI, F_ZERO) == 1u);
  assert(wldn_p4_eval(1, 1, F_HI, F_ZERO) == 1u);
  assert(wldn_p4_eval(1, 2, F_HI, F_ZERO) == 2u);

  /* Step 2: dim (<0.18f) skips; bright downgrades bx=0->1 */
  assert((wldn_p4_eval(2, 0, F_DIM, F_DIM) >> 16) == 1u);
  assert(wldn_p4_eval(2, 0, F_DIM, F_HI) == 1u);
  assert(g_wldn_p4_skips == 3u);

  /* #1297 S3: governor clamp (0 -> 0, >=1 -> 1; never selects Step 2/3) */
  wldn_p4_set_gov(0); assert(g_wldn_p4_step == 0u);
  wldn_p4_set_gov(1); assert(g_wldn_p4_step == 1u);
  wldn_p4_set_gov(2); assert(g_wldn_p4_step == 1u);
  wldn_p4_set_gov(3); assert(g_wldn_p4_step == 1u);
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
