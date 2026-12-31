package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestGpuZfuncClamp(t *testing.T) {
	dir := t.TempDir()
	driver := filepath.Join(dir, "driver.c")
	bin := filepath.Join(dir, "driver")
	src := `#include <assert.h>
#include <stdint.h>
#include <stdio.h>
typedef uint32_t u32;
static inline u32 gpu_zfunc_sanitize(u32 v) { return ((v - 0x0200u) <= 7u) ? v : 0x0203u; }
int main(void) {
  /* 1. All 8 valid NV097_SET_DEPTH_FUNC values (0x0200..0x0207) pass bit-exact */
  for (u32 v = 0x0200u; v <= 0x0207u; v++) assert(gpu_zfunc_sanitize(v) == v);
  /* 2. Opposite regime: zero (#1484 crash) & out-of-range values clamp to 0x0203 */
  const u32 bad[] = {0u, 1u, 4u, 0x1FFu, 0x208u, 0x2FFu, 0x10203u, 0xFFFFFFFFu};
  for (u32 i = 0; i < sizeof(bad)/sizeof(bad[0]); i++) assert(gpu_zfunc_sanitize(bad[i]) == 0x0203u);
  /* 3. Simulated gpu_ctx_restore rs[57] restore with zeroed shadow word */
  u32 gc_rs = 0x0207u, saved_rs = 0u, emitted = 0u;
  if (gc_rs != saved_rs) emitted = gpu_zfunc_sanitize(saved_rs);
  assert(emitted == 0x0203u);
  puts("OK");
  return 0;
}
`
	if err := os.WriteFile(driver, []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-Werror", driver, "-o", bin).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
