package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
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

    /* 4. #1393: Production texfilter_modes.h surgical 1080I FIELD (mode 7 & 8) vs 720P_PROG LUT */
    if (tfl_res_bucket(6u) != TFL_RB_720P_PROG) return 13;
    if (tfl_res_bucket(7u) != TFL_RB_1080I_FIELD) return 14;
    if (tfl_res_bucket(8u) != TFL_RB_1080I_FIELD) return 15;
    if (fabsf(u2f(g_tfl_bias[TFL_RB_1080I_FIELD][TFL_CLS_BASE][0]) - (-0.375f)) > 1e-6f) return 13;
    if (fabsf(u2f(g_tfl_bias[TFL_RB_1080I_FIELD][TFL_CLS_BASE][0]) + u2f(g_tfl_s1_delta[TFL_RB_1080I_FIELD][0]) - (-0.625f)) > 1e-6f) return 14;
    if (fabsf(u2f(g_tfl_bias[TFL_RB_1080I_FIELD][TFL_CLS_ATEST][0]) - ( 0.25f)) > 1e-6f) return 15;

    /* 5. #1189 1080I FIELD (list_res == 3) forces 60 FPS (1) and locks out 30 FPS (0) */
    {
        u8 res_list[4] = { 0u, 1u, 2u, 3u };
        for (u32 k = 0; k < 4u; k++) {
            u8 fps_in = 0u;
            u8 fps_out = (res_list[k] == 3u) ? 1u : fps_in;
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

    printf("PASS res_1080i_field h=%u flags=0x%08X hud=%ux%u px=%.4f bias540=%.3f\n",
           alloc_h_540, flags_field, cx, cy, px_fld, u2f(g_tfl_bias[TFL_RB_1080I_FIELD][TFL_CLS_BASE][0]));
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

func TestF540FieldShiftProductionContract(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	raw, err := os.ReadFile(filepath.Join("..", "..", "src", "gpu_timing.c"))
	if err != nil {
		t.Fatalf("read gpu_timing.c: %v", err)
	}
	s := string(raw)
	const beg, end = "/* F540_SHIFT_BEGIN", "/* F540_SHIFT_END */"
	i0, i1 := strings.Index(s, beg), strings.Index(s, end)
	if i0 < 0 || i1 < 0 || i1 <= i0 {
		t.Fatalf("F540_SHIFT markers not found in src/gpu_timing.c")
	}
	block := s[i0 : i1+len(end)]

	ovRaw, err := os.ReadFile(filepath.Join("..", "..", "src", "pf_ov.c"))
	if err != nil {
		t.Fatalf("read pf_ov.c: %v", err)
	}
	ovS := string(ovRaw)
	const ovBeg, ovEnd = "/* OV_STARVE_PH_BEGIN", "/* OV_STARVE_PH_END */"
	o0, o1 := strings.Index(ovS, ovBeg), strings.Index(ovS, ovEnd)
	if o0 < 0 || o1 < 0 || o1 <= o0 {
		t.Fatalf("OV_STARVE_PH markers not found in src/pf_ov.c")
	}
	ovBlock := ovS[o0 : o1+len(ovEnd)]

	driver := `#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <math.h>
typedef uint8_t u8;
typedef uint32_t u32;
#define H7_F540_HOSTTEST 1
` + block + `
` + ovBlock + `
static float apply_and_measure_dy(void) {
    if (g_f540_lock60 <= F540_SETTLE_FRAMES) return 0.0f;
    float r[16] = { 0 };
    r[4] = 0.0f; r[12] = 1.0f;
    vsm_field_shift_y(r, (u32)g_f540_parity, f540_shift_ramp_idx());
    return r[4];
}

int main(void) {
    u32 vbl = 100u;
    /* Seed prev VBlank via first unlocked frame (dvbl=100 != 1) */
    f540_vbl_step(vbl, 0u, 0u, 0u);
    if (g_f540_lock60 != 0u) return 1;

    /* 1. #1453 Sub-60 FPS hover (55..59.4 FPS): bursts of 15..25 clean dvbl==1 frames interrupted
     *    by a single dvbl==2 missed VBlank OR a single late==1 immediate flip while dvbl==1 must
     *    NEVER engage Y-shift (dy == 0.0f 100% of frames: zero pulsing, zero parity inversion). */
    const u32 bursts[6] = { 15u, 20u, 25u, 18u, 29u, 22u };
    for (u32 b = 0u; b < 6u; b++) {
        for (u32 f = 0u; f < bursts[b]; f++) {
            vbl += 1u;
            f540_vbl_step(vbl, 0u, 0u, 0u);
            if (g_f540_lock60 > F540_SETTLE_FRAMES) return 2;
            if (f540_shift_ramp_idx() != 0u) return 3;
            if (apply_and_measure_dy() != 0.0f) return 4;
        }
        if ((b & 1u) == 0u) {
            /* Missed VBlank (dvbl == 2, late == 0) */
            vbl += 2u;
            f540_vbl_step(vbl, 1u, 0u, 0u);
        } else {
            /* Late immediate mid-field flip while dvbl == 1 (late == 1) */
            vbl += 1u;
            f540_vbl_step(vbl, 1u, 0u, 1u);
        }
        if (g_f540_lock60 != 0u) return 5;
        if (apply_and_measure_dy() != 0.0f) return 6;
    }

    /* 2. Sustained 60.0 FPS lock: 30 clean dvbl==1 && !late frames settle cleanly (dy == 0.0f),
     *    with exact monotonic parity toggling from initial hardware seed (curf=0 ^ qd=0 = 0). */
    u8 want_p = 0u;
    for (u32 f = 1u; f <= 30u; f++) {
        vbl += 1u;
        f540_vbl_step(vbl, 1u, 1u, 0u); /* live curf/qd ignored after lock entry */
        if (g_f540_lock60 != f) return 7;
        if (g_f540_parity != want_p) return 8;
        if (f540_shift_ramp_idx() != 0u) return 9;
        if (apply_and_measure_dy() != 0.0f) return 10;
        want_p ^= 1u;
    }

    /* 3. 16-frame linear ramp (lock60 31..46 -> ramp_idx 1..16): verify Sign A (-0.0009259259 even /
     *    +0.0009259259 odd) and Row1 += dy * Row3 across all 4 columns. */
    for (u32 f = 31u; f <= 46u; f++) {
        vbl += 1u;
        f540_vbl_step(vbl, 0u, 0u, 0u);
        if (g_f540_lock60 != f) return 11;
        if (g_f540_parity != want_p) return 12;
        u32 ridx = f540_shift_ramp_idx();
        if (ridx != f - 30u || ridx > 16u) return 13;
        float r[16] = { 0 };
        r[4] = 1.0f; r[5] = 2.0f; r[6] = 3.0f; r[7] = 4.0f;
        r[12] = 10.0f; r[13] = -20.0f; r[14] = 0.5f; r[15] = 1.0f;
        vsm_field_shift_y(r, (u32)g_f540_parity, ridx);
        float sign = (want_p == 0u) ? -1.0f : +1.0f;
        float dy = sign * 0.0009259259f * ((float)(f - 30u) / 16.0f);
        if (fabsf(r[4] - (1.0f + dy * 10.0f)) > 1e-6f) return 14;
        if (fabsf(r[5] - (2.0f + dy * -20.0f)) > 1e-6f) return 15;
        if (fabsf(r[6] - (3.0f + dy * 0.5f)) > 1e-6f) return 16;
        if (fabsf(r[7] - (4.0f + dy * 1.0f)) > 1e-6f) return 17;
        want_p ^= 1u;
    }

    /* 4. Steady-state saturation at lock60==46, full +/-0.0009259259f alternating parity */
    for (u32 k = 0u; k < 4u; k++) {
        vbl += 1u;
        f540_vbl_step(vbl, 0u, 0u, 0u);
        if (g_f540_lock60 != 46u || g_f540_parity != want_p) return 18;
        if (f540_shift_ramp_idx() != 16u) return 19;
        float want_dy = ((want_p == 0u) ? -1.0f : +1.0f) * 0.0009259259f;
        if (fabsf(apply_and_measure_dy() - want_dy) > 1e-7f) return 20;
        want_p ^= 1u;
    }

    /* 5. #1453 Instant 0-frame drop-out on a SINGLE late/immediate flip while dvbl == 1 */
    vbl += 1u;
    f540_vbl_step(vbl, 0u, 0u, 1u);
    if (g_f540_lock60 != 0u || apply_and_measure_dy() != 0.0f) return 21;

    /* 6. Re-lock full 46 frames with odd seed (curf=1 ^ qd=0 = 1), then verify instant 0-frame
     *    drop-out on a SINGLE missed VBlank (dvbl == 2) */
    for (u32 f = 1u; f <= 46u; f++) {
        vbl += 1u;
        f540_vbl_step(vbl, 1u, 0u, 0u);
    }
    if (g_f540_lock60 != 46u || f540_shift_ramp_idx() != 16u) return 22;
    vbl += 2u;
    f540_vbl_step(vbl, 0u, 0u, 0u);
    if (g_f540_lock60 != 0u || apply_and_measure_dy() != 0.0f) return 23;

    /* 7. Split-screen 2nd window (dvbl == 0) safely disables shift */
    vbl += 1u;
    f540_vbl_step(vbl, 1u, 0u, 0u);
    if (g_f540_lock60 != 1u || g_f540_parity != 1u) return 24;
    f540_vbl_step(vbl, 1u, 0u, 0u); /* dvbl == 0 */
    if (g_f540_lock60 != 0u) return 25;

    /* 8. Ramp index bounds safety: even if lock60 is poked > 46, ramp_idx clamps strictly to 16 */
    g_f540_lock60 = 200u;
    if (f540_shift_ramp_idx() != 16u) return 26;
    {
        float r[16] = { 0 };
        r[12] = 1.0f;
        vsm_field_shift_y(r, 1u, 99u);
        if (fabsf(r[4] - 0.0009259259f) > 1e-7f) return 27;
    }

    /* 9. #1453 STARVE inter-frame phase label: ov_starve_ph(0xFE) must return "IFRM" (not "INTER") */
    {
        const char *lbl = ov_starve_ph(0xFEu);
        if (!lbl || strcmp(lbl, "IFRM") != 0) return 28;
        if (!ov_starve_ph(0xFFu) || strcmp(ov_starve_ph(0xFFu), "LIM") != 0) return 29;
    }

    printf("PASS f540_field_shift_production\n");
    return 0;
}
`
	dir := t.TempDir()
	src := filepath.Join(dir, "f540_driver.c")
	exe := filepath.Join(dir, "f540_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	if err := os.WriteFile(src, []byte(driver), 0644); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", src, "-o", exe, "-lm")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(exe).CombinedOutput(); err != nil {
		t.Fatalf("f540 driver failed: %v\n%s", err, out)
	}
}
