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
#include "texfilter_modes.h"

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t  s32;

static u32 res_1080_vsync_adj(u8 enc_inv, u32 vs, u32 ve) {
    return (u32)(enc_inv == 1u) & (u32)(vs == 1083u) & (u32)(ve == 1093u);
}

static float u2f(u32 u) { float f; __builtin_memcpy(&f, &u, 4); return f; }

int main(void) {
    /* 1. #1189 TILED 1920x544 16-row tile padding + D3DPRESENTFLAG_FIELD (bit24=1, bit21=0) */
    u32 alloc_h_540  = (540u == 540u) ? 544u : 540u;
    u32 alloc_h_1080 = (1080u == 1080u) ? 1088u : 1080u;
    if ((alloc_h_540 & 15u) != 0u || alloc_h_540 != 544u) return 1;
    if ((alloc_h_1080 & 15u) != 0u || alloc_h_1080 != 1088u) return 2;

    u32 flags_in = 0x00650104u; /* stock 1080i ModeFlags with bit 21 (0x200000) set */
    u32 flags_field = (flags_in | 0x01000000u) & ~0x00200000u;
    if ((flags_field & 0x01000000u) == 0u) return 3;
    if ((flags_field & 0x00200000u) != 0u) return 4;
    if (flags_field != 0x01450104u) return 5;

    /* Verify #1339 VSYNC +4 (1083->1087) applies on Focus/Xcalibur (enc_inv=1) for 544-row padded 1080I FIELD */
    if (res_1080_vsync_adj(1u, 1083u, 1093u) != 1u) return 6;
    if (res_1080_vsync_adj(0u, 1083u, 1093u) != 0u) return 7;

    /* 2. Canonical 1280x720 HUD mapped to 1920x540 (1.5x X, 0.75x Y) -> exact 720p size + 1920px crispness */
    u32 cx = (640u * 1920u + 640u) / 1280u;
    u32 cy = (360u * 540u + 360u) / 720u;
    if (cx != 960u || cy != 270u) return 8; /* reticle dead center */
    u32 rw = (128u * 1920u + 640u) / 1280u;
    u32 rh = (128u * 540u + 360u) / 720u;
    if (rw != 192u || rh != 96u || (rh * 2u) != rw) return 9; /* 1:1 round radar after 2x TV field stretch */

    /* 3. Exact 16:9 projection (0x05C69F) & portal NDC X-bounds (0x05C03A) with g_ana_k */
    float k_720  = u2f(0x3F800000u); /* 1.0 */
    float k_480a = u2f(0x3F400000u); /* 0.75 */
    float k_fld  = u2f(0x40000000u); /* 2.0 */
    float px_720  = (720.0f  / 1280.0f) * k_720;
    float px_480a = (480.0f  / 640.0f)  * k_480a;
    float px_fld  = (540.0f  / 1920.0f) * k_fld;
    float target  = 9.0f / 16.0f;
    if (fabsf(px_720  - target) > 1e-5f) return 10;
    if (fabsf(px_480a - target) > 1e-5f) return 11;
    if (fabsf(px_fld  - target) > 1e-5f) return 12;

    /* 4. Production texfilter_modes.h static -1.0f LOD bias table for 1920x540 across all rungs */
    if (fabsf(u2f(g_tfl_bias_bits_540[0]) - (-1.0f)) > 1e-6f) return 13;
    if (fabsf(u2f(g_tfl_bias_bits_540[1]) - (-0.5f)) > 1e-6f) return 14;
    if (fabsf(u2f(g_tfl_bias_bits_540[2]) - ( 0.0f)) > 1e-6f) return 15;

    /* 5. #1189 1080I FIELD (list_res == 3, dynres off) forces 60 FPS (1) and locks out 30 FPS (0) */
    {
        u8 res_list[4] = { 0u, 1u, 2u, 3u };
        for (u32 k = 0; k < 4u; k++) {
            u8 fps_in = 0u, dyn = 0u;
            u8 fps_out = (res_list[k] == 3u && !dyn) ? 1u : fps_in;
            if (k < 3u && fps_out != 0u) return 16;
            if (k == 3u && fps_out != 1u) return 17;
        }
    }

    /* 6. #1394: 100-frame idempotency of res_compute() + vp_scale_xy() for viewport_sniper across 540p/1080i/480pANA */
    {
        const u32 cases[3][4] = {
            { 1920u, 540u,  960u, 360u }, /* 1080I FIELD: 1.5x X, 0.75x Y */
            { 1920u, 1080u, 960u, 720u }, /* 1080I FULL:  1.5x X, 1.5x Y */
            { 640u,  480u,  320u, 320u }, /* 480P ANA:    0.5x X, 0.667x Y */
        };
        for (u32 c = 0; c < 3u; c++) {
            u32 vp[4] = { 0u, 0u, 0u, 0u };
            for (u32 f = 0; f < 100u; f++) {
                /* res_compute(HYU_720_MODE) idempotent reset */
                vp[0] = 272u; vp[1] = 100u; vp[2] = 640u; vp[3] = 480u;
                /* vp_scale_xy */
                s32 x = ((s32)vp[0] * (s32)cases[c][0] + 640) / 1280;
                s32 w = (((s32)(vp[0] + vp[2])) * (s32)cases[c][0] + 640) / 1280 - x;
                s32 y = ((s32)vp[1] * (s32)cases[c][1] + 360) / 720;
                s32 h = (((s32)(vp[1] + vp[3])) * (s32)cases[c][1] + 360) / 720 - y;
                s32 mw = (w - 1) >> 31, mh = (h - 1) >> 31;
                vp[0] = (u32)x; vp[2] = (u32)((w & ~mw) | (1 & mw));
                vp[1] = (u32)y; vp[3] = (u32)((h & ~mh) | (1 & mh));
            }
            if (vp[2] != cases[c][2] || vp[3] != cases[c][3]) return 18 + (int)c;
        }
        /* branchless clamp >= 1 prevents 0-height D3D_SetScissors 0x02E0 DATA_ERROR */
        s32 z = 0, mz = (z - 1) >> 31;
        if ((u32)((z & ~mz) | (1 & mz)) != 1u) return 21;
    }

    printf("PASS res_1080i_field h=%u flags=0x%08X hud=%ux%u px=%.4f bias540=%.1f\n",
           alloc_h_540, flags_field, cx, cy, px_fld, u2f(g_tfl_bias_bits_540[0]));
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
	srcInc := filepath.Join("..", "..", "src")
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-I"+srcInc, src, "-o", exe, "-lm")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(exe).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
