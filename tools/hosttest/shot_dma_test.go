package hosttest

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const shotDmaDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>

#define H7_SHOT_HOSTTEST 1
/* Compile REAL production shot_bmp512_prepare() directly from src/shotfs.c (#50). */
#include "shotfs.c"

static int fails;

static uint16_t rd_u16(const uint8_t *p)
{
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static uint32_t rd_u32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void eq_u32(const char *tag, uint32_t got, uint32_t want)
{
    if (got != want) {
        printf("FAIL %s got=%u want=%u\n", tag, got, want);
        fails++;
    }
}

static void eq_i32(const char *tag, int got, int want)
{
    if (got != want) {
        printf("FAIL %s got=%d want=%d\n", tag, got, want);
        fails++;
    }
}

static void check_mode(const char *name, uint32_t w, uint32_t h, uint32_t want_trim)
{
    uint8_t raw[1024];
    uint8_t *hdr = (uint8_t *)(((uintptr_t)raw + 511u) & ~(uintptr_t)511u);
    shot_dma_plan_t plan;
    uint32_t img = w * h * 4u;
    uint32_t dma = (img + 511u) & ~511u;
    uint32_t alloc_ok = (dma + 4095u) & ~4095u;
    uint32_t i;

    memset(hdr, 0xA5, SHOT_BMP_HDR_BYTES);
    memset(&plan, 0x5A, sizeof(plan));

    eq_i32(name, shot_bmp512_prepare(hdr, (uintptr_t)0x81234000u, w, h, alloc_ok, &plan), 0);
    eq_u32("magic_B", hdr[0], (uint32_t)'B');
    eq_u32("magic_M", hdr[1], (uint32_t)'M');
    eq_u32("bfSize", rd_u32(hdr + 2u), 512u + img);
    eq_u32("bfReserved", rd_u32(hdr + 6u), 0u);
    eq_u32("bfOffBits", rd_u32(hdr + 10u), 512u);
    eq_u32("biSize", rd_u32(hdr + 14u), 40u);
    eq_u32("biWidth", rd_u32(hdr + 18u), w);
    eq_u32("biHeight_neg", rd_u32(hdr + 22u), (uint32_t)(-(int32_t)h));
    eq_u32("biPlanes", rd_u16(hdr + 26u), 1u);
    eq_u32("biBitCount", rd_u16(hdr + 28u), 32u);
    eq_u32("biCompression", rd_u32(hdr + 30u), 0u);
    eq_u32("biSizeImage", rd_u32(hdr + 34u), img);
    for (i = 54u; i < 512u; ++i) {
        if (hdr[i] != 0u) {
            printf("FAIL %s pad[%u]=%u\n", name, i, hdr[i]);
            fails++;
            break;
        }
    }
    eq_u32("plan_img", plan.img_bytes, img);
    eq_u32("plan_dma", plan.dma_bytes, dma);
    eq_u32("plan_eof", plan.eof_bytes, 512u + img);
    eq_u32("plan_trim", plan.need_trim, want_trim);

    if (want_trim) {
        /* Exact img_bytes (< dma_bytes) must be rejected when odd trim requires rounded DMA tail. */
        eq_i32("short_alloc_odd", shot_bmp512_prepare(hdr, (uintptr_t)0x81234000u, w, h, img, &plan), -1);
    }
    eq_i32("short_alloc_1", shot_bmp512_prepare(hdr, (uintptr_t)0x81234000u, w, h, dma - 1u, &plan), -1);
}

int main(void)
{
    uint8_t raw[1024];
    uint8_t *hdr = (uint8_t *)(((uintptr_t)raw + 511u) & ~(uintptr_t)511u);
    shot_dma_plan_t plan;
    const uint32_t big = 16u * 1024u * 1024u;

    /* 1. Standard Xbox modes: exact 512 B multiples (need_trim == 0) */
    check_mode("640x480",   640u,  480u,  0u);
    check_mode("1280x720",  1280u, 720u,  0u);
    check_mode("1920x540",  1920u, 540u,  0u);
    check_mode("1920x1080", 1920u, 1080u, 0u);

    /* 2. Non-512-byte-aligned dimensions (e.g. 854x480): need_trim == 1 */
    check_mode("854x480",   854u,  480u,  1u);
    check_mode("900x506",   900u,  506u,  1u);

    /* 3. Misalignment & guard rejections (must return -1 and leave caller buffers intact) */
    memset(hdr, 0xCC, SHOT_BMP_HDR_BYTES);
    plan.eof_bytes = 0xDEADBEEFu;
    eq_i32("null_hdr",      shot_bmp512_prepare(NULL, (uintptr_t)0x81234000u, 640u, 480u, big, &plan), -1);
    eq_i32("null_plan",     shot_bmp512_prepare(hdr,  (uintptr_t)0x81234000u, 640u, 480u, big, NULL),  -1);
    eq_i32("unaligned_hdr", shot_bmp512_prepare(hdr + 4u, (uintptr_t)0x81234000u, 640u, 480u, big, &plan), -1);
    eq_i32("unaligned_px",  shot_bmp512_prepare(hdr,  (uintptr_t)0x81234040u, 640u, 480u, big, &plan), -1);
    eq_i32("zero_px",       shot_bmp512_prepare(hdr,  (uintptr_t)0u,          640u, 480u, big, &plan), -1);
    eq_i32("zero_w",        shot_bmp512_prepare(hdr,  (uintptr_t)0x81234000u, 0u,   480u, big, &plan), -1);
    eq_i32("zero_h",        shot_bmp512_prepare(hdr,  (uintptr_t)0x81234000u, 640u, 0u,   big, &plan), -1);
    eq_i32("huge_w",        shot_bmp512_prepare(hdr,  (uintptr_t)0x81234000u, 4097u, 480u, big, &plan), -1);
    eq_i32("huge_h",        shot_bmp512_prepare(hdr,  (uintptr_t)0x81234000u, 640u, 4097u, big, &plan), -1);
    eq_u32("hdr_untouched", hdr[0], 0xCCu);
    eq_u32("plan_untouched", plan.eof_bytes, 0xDEADBEEFu);

    if (fails) return 1;
    printf("OK shot_dma_aligned_bmp512\n");
    return 0;
}
`

const shotDmaCodegenProbe = `
#define H7_SHOT_HOSTTEST 1
#include "shotfs.c"
int shot_probe_entry(uint8_t *hdr512, uintptr_t pixel_va, uint32_t w, uint32_t h, uint32_t alloc_bytes, shot_dma_plan_t *plan)
{
    return shot_bmp512_prepare(hdr512, pixel_va, w, h, alloc_bytes, plan);
}
`

func TestShotDmaAlignedBmp512(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "shot_dma_driver.c")
	if err := os.WriteFile(src, []byte(shotDmaDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "shot_dma_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	srcInc := filepath.Join("..", "..", "src")
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		cmd := exec.Command(cc, "-Os", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wconversion", "-I"+srcInc, src, "-o", exe)
		cmd.Env = env
		out, err := cmd.CombinedOutput()
		if err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		built = cc
		break
	}
	if built == "" {
		t.Fatalf("failed to compile real src/shotfs.c driver:\n%s", tried.String())
	}
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", built, err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "OK shot_dma_aligned_bmp512" {
		t.Fatalf("output = %q, want %q", got, "OK shot_dma_aligned_bmp512")
	}

	// Verify pure PIII -Os -mno-sse2 codegen: 0 __udivdi3, 0 SSE2, branchless entry.
	probeC := filepath.Join(dir, "shot_probe.c")
	probeS := filepath.Join(dir, "shot_probe.s")
	if err := os.WriteFile(probeC, []byte(shotDmaCodegenProbe), 0o644); err != nil {
		t.Fatal(err)
	}
	cc32, err := exec.LookPath("i386-elf-gcc")
	if err == nil {
		asmCmd := exec.Command(cc32, "-m32", "-march=pentium3", "-Os", "-mno-sse2", "-ffreestanding", "-Wall", "-Wextra", "-Werror", "-I"+srcInc, "-S", probeC, "-o", probeS)
		if asmOut, err := asmCmd.CombinedOutput(); err != nil {
			t.Fatalf("i386-elf-gcc codegen check failed: %v\n%s", err, asmOut)
		}
		asmBytes, err := os.ReadFile(probeS)
		if err != nil {
			t.Fatal(err)
		}
		asmText := string(asmBytes)
		for _, bad := range []string{"__udivdi3", "__divdi3", "movdqa", "movdqu", "punpck", "pxor\t%xmm", "movsd"} {
			if strings.Contains(asmText, bad) {
				t.Fatalf("forbidden PIII/-Os symbol or SSE2 instruction %q in shot_bmp512_prepare:\n%s", bad, asmText)
			}
		}
	}
}
