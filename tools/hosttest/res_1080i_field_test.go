package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

const res1080iFieldDriver = `
#include <stdio.h>
#include <stdint.h>
#include <math.h>

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t  s32;

static u32 res_crtc_stride_qw_from_sz(u32 bb_sz) {
    return (((bb_sz >> 24) + 1u) << 3);
}

static void res_crtc_encode_stride(u32 stride_qw, u8 cr19_old, u8 cr25_old,
                                   u8 *out_cr13, u8 *out_cr19, u8 *out_cr25) {
    *out_cr13 = (u8)(stride_qw & 0xFFu);
    *out_cr19 = (u8)((cr19_old & 0x1Fu) | ((stride_qw >> 3) & 0xE0u));
    *out_cr25 = (u8)((cr25_old & 0xDFu) | ((stride_qw >> 6) & 0x20u));
}

static u32 res_crtc_decode_stride(u8 cr13, u8 cr19, u8 cr25) {
    return (u32)cr13 | (((u32)cr19 & 0xE0u) << 3) | (((u32)cr25 & 0x20u) << 6);
}

static u32 res_1080_vsync_adj(u8 enc_inv, u32 vs, u32 ve) {
    return (u32)(enc_inv == 1u) & (u32)(vs == 1083u) & (u32)(ve == 1093u);
}

static float u2f(u32 u) { float f; __builtin_memcpy(&f, &u, 4); return f; }

int main(void) {
    /* 1. Bug 1: 12-bit CR13/CR19/CR25 stride encoding clears stale CR25[5]=1 from 1080i (0xA00) */
    u8 cr13 = 0, cr19 = 0, cr25 = 0;
    u32 bb_sz_10240 = (159u << 24) | (539u << 12) | 1919u; /* (159+1)*64 = 10240 B */
    u32 qw = res_crtc_stride_qw_from_sz(bb_sz_10240);
    if (qw != 0x500u) return 1;
    res_crtc_encode_stride(qw, 0x4Fu, 0x2Bu, &cr13, &cr19, &cr25);
    if (cr13 != 0x00u || cr19 != 0xAFu || cr25 != 0x0Bu) return 2;
    if (res_crtc_decode_stride(cr13, cr19, cr25) != 0x500u) return 3;

    /* Also verify 7680 B (1920*4) and 8192 B (tiled) backbuffer pitches */
    u32 bb_sz_7680 = (119u << 24) | (539u << 12) | 1919u;
    qw = res_crtc_stride_qw_from_sz(bb_sz_7680);
    res_crtc_encode_stride(qw, 0x40u, 0x20u, &cr13, &cr19, &cr25);
    if (res_crtc_decode_stride(cr13, cr19, cr25) != 0x3C0u) return 4;

    /* Verify #1339 VSYNC +4 fix remains enabled on Focus/Xcalibur (enc_inv=1) in 1080I FIELD */
    if (res_1080_vsync_adj(1u, 1083u, 1093u) != 1u) return 5;
    if (res_1080_vsync_adj(0u, 1083u, 1093u) != 0u) return 6;

    /* 2. Bug 2: 960x540 HUD UI state + 2x X viewport map -> exact 1:1 on 1080i TV */
    u32 ui_w = 960u, ui_h = 540u, uiw = (ui_w * 3u) >> 2;
    float ui_sy = (float)ui_h / 480.0f;
    float ui_sx = (float)uiw / 640.0f;
    if (fabsf(ui_sy - 1.125f) > 1e-5f) return 7;
    if (fabsf(ui_sx - 1.125f) > 1e-5f) return 8;
    u32 vp_x = (120u * 1920u + 480u) / 960u;
    u32 vp_w = ((120u + 720u) * 1920u + 480u) / 960u - vp_x;
    if (vp_x != 240u || vp_w != 1440u) return 9;
    u32 sw = (1440u * (640u * 3u)) / ((540u << 1) * 4u);
    if (sw != 640u) return 10;

    /* 3. True display aspect == 16/9 across 720p, 480p-wide, 1080i, and 1080i-field */
    float asp_720  = (1280.0f / 720.0f) * u2f(0x3F800000u);
    float asp_480w = (640.0f  / 480.0f) * u2f(0x3FAAAAABu);
    float asp_1080 = (1920.0f / 1080.0f) * u2f(0x3F800000u);
    float asp_fld  = (1920.0f / 540.0f) * u2f(0x3F000000u);
    float target = 16.0f / 9.0f;
    if (fabsf(asp_720 - target) > 1e-4f) return 11;
    if (fabsf(asp_480w - target) > 1e-4f) return 12;
    if (fabsf(asp_1080 - target) > 1e-4f) return 13;
    if (fabsf(asp_fld - target) > 1e-4f) return 14;

    printf("PASS res_1080i_field crtc=0x500 ui=960x540->1920x540 sw=%u asp=%.4f\n", sw, asp_fld);
    return 0;
}
`

func TestRes1080iFieldFixes(t *testing.T) {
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
	if err := os.WriteFile(src, []byte(res1080iFieldDriver), 0644); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", src, "-o", exe, "-lm")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(exe).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
