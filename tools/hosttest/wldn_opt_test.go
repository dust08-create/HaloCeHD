package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestWldnP6ZeroFogSkip(t *testing.T) {
	dir := t.TempDir()
	driver := filepath.Join(dir, "driver.c")
	bin := filepath.Join(dir, "driver")
	src := `#include <assert.h>
#include <stdio.h>
#define H7_WLDN_HOSTTEST 1
#include "wldn_opt.c"

int main(void) {
  const u32 POS_ZERO = 0x00000000u; /* +0.0f */
  const u32 NEG_ZERO = 0x80000000u; /* -0.0f */
  const u32 POS_TINY = 0x3A83126Fu; /* ~0.001f */
  const u32 POS_HALF = 0x3F000000u; /* 0.5f */
  const u32 NEG_HALF = 0xBF000000u; /* -0.5f */
  const u32 SUBNORM  = 0x00000001u; /* smallest positive subnormal */
  const u32 NSUBNORM = 0x80000001u; /* smallest negative subnormal */
  const u32 QNAN     = 0x7FC00000u; /* quiet NaN */
  const u32 SNAN     = 0x7F800001u; /* signaling NaN */
  const u32 POS_INF  = 0x7F800000u; /* +Inf */
  const u32 NEG_INF  = 0xFF800000u; /* -Inf */

  /* 1. Exact zero (+0.0f / -0.0f) in all 4 sign combinations -> skip */
  assert(wldn_p6_should_skip(POS_ZERO, POS_ZERO) == 1u);
  assert(wldn_p6_should_skip(NEG_ZERO, POS_ZERO) == 1u);
  assert(wldn_p6_should_skip(POS_ZERO, NEG_ZERO) == 1u);
  assert(wldn_p6_should_skip(NEG_ZERO, NEG_ZERO) == 1u);

  /* 2. Any non-zero, negative, subnormal, NaN, or Inf -> fail-safe active (0) */
  assert(wldn_p6_should_skip(POS_TINY, POS_ZERO) == 0u);
  assert(wldn_p6_should_skip(POS_ZERO, POS_TINY) == 0u);
  assert(wldn_p6_should_skip(POS_HALF, POS_HALF) == 0u);
  assert(wldn_p6_should_skip(NEG_HALF, POS_ZERO) == 0u);
  assert(wldn_p6_should_skip(POS_ZERO, NEG_HALF) == 0u);
  assert(wldn_p6_should_skip(SUBNORM,  POS_ZERO) == 0u);
  assert(wldn_p6_should_skip(POS_ZERO, NSUBNORM) == 0u);
  assert(wldn_p6_should_skip(QNAN,     POS_ZERO) == 0u);
  assert(wldn_p6_should_skip(POS_ZERO, SNAN)     == 0u);
  assert(wldn_p6_should_skip(POS_INF,  POS_ZERO) == 0u);
  assert(wldn_p6_should_skip(POS_ZERO, NEG_INF)  == 0u);

  /* 3. Latch consume + unconditional auto-clear + telemetry counter */
  assert(wldn_p6_skips == 0u);
  assert(wldn_p6_setup_eval(POS_ZERO, NEG_ZERO) == 1u);
  assert(wldn_p6_draw_c() == 1u);
  assert(wldn_p6_skips == 1u);
  /* Second draw without setup must NOT skip and must NOT increment counter */
  assert(wldn_p6_draw_c() == 0u);
  assert(wldn_p6_skips == 1u);

  /* 4. Active fog path clears latch and does NOT increment counter */
  assert(wldn_p6_setup_eval(POS_HALF, POS_ZERO) == 0u);
  assert(wldn_p6_draw_c() == 0u);
  assert(wldn_p6_skips == 1u);

  /* 5. Window begin reset clears any pending latched skip (split-screen/mirror isolation) */
  assert(wldn_p6_setup_eval(POS_ZERO, POS_ZERO) == 1u);
  wldn_p6_win_reset();
  assert(wldn_p6_draw_c() == 0u);
  assert(wldn_p6_skips == 1u);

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
