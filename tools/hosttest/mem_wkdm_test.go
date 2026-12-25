package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

// #1295 S1: host test for Pentium III WKdm-P3 4 KB page codec (src/dev/wkdm_p3.c).
const wkdmDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#define H7_WKDM_HOSTTEST 1
#include "dev/wkdm_p3.c"

int main(void) {
	uint32_t src[1024], dec[1024];
	uint8_t buf[4096];
	uint32_t i, n, x;

	/* 1. All-zero page */
	memset(src, 0, sizeof src);
	n = wkdm_compress_4k(src, buf, sizeof buf);
	if (n != 256u) return 1;
	if (wkdm_decompress_4k(buf, n, dec) != 0 || memcmp(src, dec, sizeof src) != 0) return 2;

	/* 2. Mixed Halo tag/float/pointer page (exact + partial 22-bit + literal + zero) */
	for (i = 0u; i < 1024u; i++) {
		switch (i & 3u) {
		case 0u: src[i] = 0u; break;
		case 1u: src[i] = 0x803A6000u + (i & 0x3Fu); break;
		case 2u: src[i] = 0x3F800000u; break;
		default: src[i] = 0x40000000u + i * 17u; break;
		}
	}
	n = wkdm_compress_4k(src, buf, sizeof buf);
	if (n == 0u || n >= WKDM_MAX_OUT) return 3;
	if (wkdm_decompress_4k(buf, n, dec) != 0 || memcmp(src, dec, sizeof src) != 0) return 4;

	/* 3. Incompressible pseudo-random page aborts cleanly returning 0 */
	x = 0x12345678u;
	for (i = 0u; i < 1024u; i++) {
		x ^= x << 13; x ^= x >> 17; x ^= x << 5;
		src[i] = x;
	}
	if (wkdm_compress_4k(src, buf, sizeof buf) != 0u) return 5;

	/* 4. Error / truncation guards */
	if (wkdm_compress_4k(src, buf, 128u) != 0u) return 6;
	if (wkdm_decompress_4k(buf, 100u, dec) != -1) return 7;
	if (wkdm_decompress_4k(buf, n - 1u, dec) != -1) return 8;

	printf("PASS wkdm_p3 mix_bytes=%u\n", n);
	return 0;
}
`

func TestWkdmP3Codec(t *testing.T) {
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
	if err := os.WriteFile(src, []byte(wkdmDriver), 0644); err != nil {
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
