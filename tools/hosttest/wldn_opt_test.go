package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

// #1316 (#1297 S1): host test for zero-density BSP Pass 6 atmospheric fog skip predicate.
const wldnOptDriver = `
#include <stdio.h>
#include <stdint.h>
#define H7_WLDN_OPT_HOSTTEST 1
#include "wldn_opt.c"

int main(void) {
	/* Both exact zero (+0.0f / -0.0f) -> skip Pass 6 */
	if (wldn_p6_should_skip(0x00000000u, 0x00000000u) != 1u) return 1;
	if (wldn_p6_should_skip(0x80000000u, 0x00000000u) != 1u) return 2;
	if (wldn_p6_should_skip(0x00000000u, 0x80000000u) != 1u) return 3;

	/* Any nonzero atmospheric or planar density (including subnormals, NaN, Inf) -> draw */
	if (wldn_p6_should_skip(0x3F800000u, 0x00000000u) != 0u) return 4; /* a10: atm=1.0 */
	if (wldn_p6_should_skip(0x3F000000u, 0x3F800000u) != 0u) return 5; /* a30: atm=0.5, pln=1.0 */
	if (wldn_p6_should_skip(0x00000000u, 0x3F800000u) != 0u) return 6; /* planar-only */
	if (wldn_p6_should_skip(0x7FC00000u, 0x00000000u) != 0u) return 7; /* NaN conservative */
	if (wldn_p6_should_skip(0x00000001u, 0x00000000u) != 0u) return 8; /* subnormal */

	printf("PASS wldn_opt\n");
	return 0;
}
`

func TestWldnOptFogSkip(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	dir := t.TempDir()
	src := filepath.Join(dir, "driver.c")
	exe := filepath.Join(dir, "driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	if err := os.WriteFile(src, []byte(wldnOptDriver), 0644); err != nil {
		t.Fatal(err)
	}
	repoSrc := filepath.Join("..", "..", "src")
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-I", repoSrc, src, "-o", exe)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(exe).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
