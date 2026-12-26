package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

// #1314 (#1292 S1): host test for elastic stock Xbox texture cache target & borrow-guard predicates.
const memTexDriver = `
#include <stdio.h>
#include <stdint.h>
#define H7_MEM_TEX_HOSTTEST 1
#include "mem_tex.c"

int main(void) {
	/* Normal operation (borrowed == 0): deflate to 12 MiB floor under low free RAM, inflate above threshold. */
	if (TEX_CAP_MIN_PAGES != 0x300u) return 8;
	if (tex_calc_target_pages(1000u, TEX_CAP_MAX_PAGES, 0u) != TEX_CAP_MIN_PAGES) return 1;
	if (tex_calc_target_pages(2047u, TEX_CAP_MAX_PAGES, 0u) != TEX_CAP_MIN_PAGES) return 2;
	if (tex_calc_target_pages(2048u, TEX_CAP_MIN_PAGES, 0u) != TEX_CAP_MAX_PAGES) return 3;
	if (tex_calc_target_pages(4096u, TEX_CAP_MIN_PAGES, 0u) != TEX_CAP_MAX_PAGES) return 4;

	/* Tail borrowed by Bink or zcache_copy ([0x2E2D3C] != 0): hold cur_pages untouched. */
	if (tex_calc_target_pages(0u, 0x07Du, 1u) != 0x07Du) return 5;
	if (tex_calc_target_pages(8192u, 0x339u, 1u) != 0x339u) return 6;
	if (tex_calc_target_pages(8192u, 0x07Du, 255u) != 0x07Du) return 7;

	printf("PASS mem_tex\n");
	return 0;
}
`

func TestMemTexElastic(t *testing.T) {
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
	if err := os.WriteFile(src, []byte(memTexDriver), 0644); err != nil {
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
