package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestGpuZfuncClamp(t *testing.T) {
	// 1. Statically verify both production emitters call gpu_zfunc_sanitize( (prevents tautological test)
	for _, rel := range []string{"src/gpu_ctx.c", "src/gpu_preempt.c"} {
		b, err := os.ReadFile(filepath.Join("..", "..", rel))
		if err != nil {
			t.Fatal(err)
		}
		if !strings.Contains(string(b), "gpu_zfunc_sanitize(") {
			t.Fatalf("%s does not call gpu_zfunc_sanitize(", rel)
		}
	}
	// 2. Compile the REAL production header src/gpu_preempt.h and test valid + opposite-regime invalid inputs
	hdr, err := filepath.Abs(filepath.Join("..", "..", "src", "gpu_preempt.h"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	driver := filepath.Join(dir, "driver.c")
	bin := filepath.Join(dir, "driver")
	src := `#include <assert.h>
#include <stdint.h>
#include <stdio.h>
typedef uint32_t u32;
typedef int32_t  s32;
typedef uint8_t  u8;
#include "` + filepath.ToSlash(hdr) + `"
int main(void) {
  for (u32 v = 0x0200u; v <= 0x0207u; v++) assert(gpu_zfunc_sanitize(v) == v);
  const u32 bad[] = {0u, 1u, 4u, 0x1FFu, 0x208u, 0x2FFu, 0x10203u, 0xFFFFFFFFu};
  for (u32 i = 0; i < sizeof(bad)/sizeof(bad[0]); i++) assert(gpu_zfunc_sanitize(bad[i]) == 0x0203u);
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
