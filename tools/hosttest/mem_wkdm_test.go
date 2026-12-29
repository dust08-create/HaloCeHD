package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #1295 S1/S2: host test for Pentium III WKdm-P3 v2 4 KB page codec (src/dev/wkdm_p3.c).
const wkdmDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#define H7_WKDM_HOSTTEST 1
#include "dev/wkdm_p3.c"

static int check_roundtrip(const uint32_t *src, uint32_t max_expected, uint32_t *out_len) {
	uint8_t buf[4096];
	uint32_t dec[1024];
	uint32_t n = wkdm_compress_4k(src, buf, sizeof buf);
	if (out_len) *out_len = n;
	if (n == 0u || n > max_expected) return 1;
	if (wkdm_decompress_4k(buf, n, dec) != 0) return 2;
	if (memcmp(src, dec, sizeof dec) != 0) return 3;
	return 0;
}

int main(void) {
	uint32_t src[1024], dec[1024];
	uint8_t buf[4096];
	uint32_t i, n, x;

	/* 1. All-zero page -> 8 B (down from 256 B in v1) */
	memset(src, 0, sizeof src);
	if (check_roundtrip(src, 8u, &n) != 0 || n != 8u) return 1;

	/* 2. Sparse Halo game_state (75% zero chunks + pointer/struct records) */
	memset(src, 0, sizeof src);
	for (i = 0u; i < 1024u; i += 128u) {
		src[i + 0u] = 0x803A6000u + (i & 0xFFu);
		src[i + 1u] = 0x3F800000u;
		src[i + 2u] = 0x3F800000u;
		src[i + 3u] = 0x3F800000u;
		src[i + 4u] = 0xFFFFFFFFu;
	}
	if (check_roundtrip(src, 220u, &n) != 0) return 2;

	/* 3. Halo tag_data pointer slab (dense high-22 partial matches) */
	for (i = 0u; i < 1024u; i++) {
		src[i] = 0x803A4000u + ((i * 12u) & 0x3FFu) + ((i & 7u) << 12);
	}
	if (check_roundtrip(src, 2400u, &n) != 0) return 3;

	/* 4. Float32 vertex / matrix slab (1.0f runs + small deltas) */
	for (i = 0u; i < 1024u; i++) {
		if ((i & 7u) < 4u) src[i] = 0x3F800000u;
		else if ((i & 7u) == 4u) src[i] = 0xBF800000u;
		else src[i] = 0x40400000u + (i & 0x1FFu);
	}
	if (check_roundtrip(src, 1400u, &n) != 0) return 4;

	/* 5. Incompressible PRNG page -> fast early bailout returns 0 */
	x = 0x12345678u;
	for (i = 0u; i < 1024u; i++) {
		x ^= x << 13; x ^= x >> 17; x ^= x << 5;
		src[i] = x;
	}
	if (wkdm_compress_4k(src, buf, sizeof buf) != 0u) return 5;

	/* 6. Truncation & corrupt header guards */
	memset(src, 0, sizeof src);
	src[5] = 0xDEADBEEFu;
	n = wkdm_compress_4k(src, buf, sizeof buf);
	if (n == 0u) return 6;
	if (wkdm_compress_4k(src, buf, 4u) != 0u) return 7;
	if (wkdm_decompress_4k(buf, 4u, dec) != -1) return 8;
	if (wkdm_decompress_4k(buf, n - 1u, dec) != -1) return 9;
	buf[0] = 'X';
	if (wkdm_decompress_4k(buf, n, dec) != -1) return 10;

	printf("PASS wkdm_p3_v2\n");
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
	cmd := exec.Command(gcc, "-O2", "-msse", "-mno-sse2", "-Wall", "-Wextra", "-Werror", "-I", repoSrc, src, "-o", exe)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(exe).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}

	/* Verify zero SSE2 mnemonics in inline ASM of src/dev/wkdm_p3.c and oxos_mm_v2_zram.c */
	for _, rel := range []string{
		filepath.Join(repoSrc, "dev", "wkdm_p3.c"),
		filepath.Join("..", "..", "oxos", "kernel", "modules", "mm_v2", "oxos_mm_v2_zram.c"),
	} {
		raw, err := os.ReadFile(rel)
		if err != nil {
			t.Fatal(err)
		}
		text := strings.ToLower(string(raw))
		for _, banned := range []string{"%%xmm", "movdqa", "movdqu", "pxor %%xmm", "pcmpeqd %%xmm", "pmovmskb %%xmm"} {
			if strings.Contains(text, banned) {
				t.Fatalf("SSE2 instruction %q found in %s (Pentium III forbids SSE2)", banned, rel)
			}
		}
	}
}
