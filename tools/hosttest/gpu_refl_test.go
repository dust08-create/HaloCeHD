package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func extractGPUReflProd(t *testing.T) string {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("..", "..", "src", "gpu_refl.c"))
	if err != nil {
		t.Fatalf("read src/gpu_refl.c: %v", err)
	}
	s := string(raw)
	const beg = "/* GPU_REFL_PROD_BEGIN"
	const end = "/* GPU_REFL_PROD_END */"
	i0 := strings.Index(s, beg)
	i1 := strings.Index(s, end)
	if i0 < 0 || i1 <= i0 {
		t.Fatalf("production markers %q..%q not found in src/gpu_refl.c", beg, end)
	}
	return s[i0 : i1+len(end)]
}

func runGPUReflDriver(t *testing.T, name, body string) {
	t.Helper()
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	prod := extractGPUReflProd(t)
	code := `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <math.h>
typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t  s32;
#define H7_REFL_HOSTTEST 1
` + prod + "\n" + body

	dir := t.TempDir()
	src := filepath.Join(dir, name+".c")
	exe := filepath.Join(dir, name)
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	if err := os.WriteFile(src, []byte(code), 0644); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", src, "-o", exe, "-lm")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile %s failed: %v\n%s", name, err, out)
	}
	if out, err := exec.Command(exe).CombinedOutput(); err != nil {
		t.Fatalf("run %s failed: %v\n%s", name, err, out)
	}
}

func TestReflContinuousSizingSweep(t *testing.T) {
	runGPUReflDriver(t, "refl_sizing", `
int main(void) {
    struct mode { u32 w, h, res_cur, cap_w, cap_h; } modes[3] = {
        { 1280u, 720u, 3u, 1280u, 720u }, /* 720p */
        {  640u, 480u, 0u,  640u, 480u }, /* 480p */
        { 1920u, 540u, 7u, 1280u, 720u }  /* 1080I FIELD -> progressive 720p cap */
    };
    struct refl_rt_layout lay;

    /* 0 B grant must fail closed. */
    if (refl_calc_rt_size(0u, 1280u, 720u, 3u, REFL_ZFMT_D24S8, 0u, &lay) != 0u || lay.w != 0u) {
        printf("FAIL zero grant\n");
        return 1;
    }

    for (u32 m = 0u; m < 3u; m++) {
        for (u32 zfmt = 0u; zfmt <= 1u; zfmt++) {
            u32 bpp = (zfmt == REFL_ZFMT_D16) ? 4u : 6u;
            u32 distinct = 0u, prev_key = 0u;
            for (u32 kb = 16u; kb <= 5800u; kb += 16u) {
                u32 grant = kb << 10;
                u32 ok = refl_calc_rt_size(grant, modes[m].w, modes[m].h, modes[m].res_cur, zfmt, 0u, &lay);
                if (!ok) {
                    /* Must fail closed only below minimum 160x96 layout. */
                    struct refl_rt_layout minl;
                    refl_layout_for_wh(REFL_MIN_W, REFL_MIN_H, zfmt, &minl);
                    if (grant >= minl.total_bytes) {
                        printf("FAIL unexpected reject m=%u z=%u grant=%u min=%u\n", m, zfmt, grant, minl.total_bytes);
                        return 2;
                    }
                    continue;
                }
                /* Strict zero-overrun & NV2A alignment invariants. */
                if (lay.bpp != bpp) return 3;
                if ((lay.pitch_w & 31u) != 0u) return 4;
                if ((lay.color_pitch & 63u) != 0u || (lay.z_pitch & 63u) != 0u) return 5;
                if ((lay.z_offset & 4095u) != 0u) return 6;
                if (lay.w < REFL_MIN_W || lay.w > modes[m].cap_w) return 7;
                if (lay.h < REFL_MIN_H || lay.h > modes[m].cap_h || (lay.h & 1u) != 0u) return 8;
                if (lay.w + 4u > lay.pitch_w || lay.h_pad != lay.h + 4u) return 9;
                if (lay.pitch_w * (lay.h + 4u) * bpp > grant) return 10;
                if (lay.total_bytes > grant) return 11;
                if (lay.pitch_w * (lay.h + 4u) * bpp > lay.total_bytes) return 12;

                u32 key = (lay.w << 16) | lay.h;
                if (key != prev_key) {
                    distinct++;
                    prev_key = key;
                }
            }
            /* Continuous (not 4-rung STEPPED): must produce many distinct WxH pairs. */
            if (distinct < 12u) {
                printf("FAIL non-continuous m=%u z=%u distinct=%u\n", m, zfmt, distinct);
                return 13;
            }
        }
    }
    printf("PASS TestReflContinuousSizingSweep\n");
    return 0;
}
`)
}

func TestReflParityLockAndMidFrameShrink(t *testing.T) {
	runGPUReflDriver(t, "refl_parity_shrink", `
int main(void) {
    struct refl_rt_layout lay;

    /* 720p parity A/B mode at 6 Bpp (LIN_R5G6B5 + LIN_D24S8): exact 640x360 quarter. */
    if (!refl_calc_rt_size(2048u << 10, 1280u, 720u, 3u, REFL_ZFMT_D24S8, 1u, &lay)) return 1;
    if (lay.w != 640u || lay.h != 360u || lay.pitch_w != 672u || lay.h_pad != 364u) {
        printf("FAIL 720p parity got %ux%u pitch=%u\n", lay.w, lay.h, lay.pitch_w);
        return 2;
    }
    if (lay.total_bytes > (1536u << 10)) return 3;

    /* 480p parity A/B mode: exact 320x240 quarter. */
    if (!refl_calc_rt_size(1024u << 10, 640u, 480u, 0u, REFL_ZFMT_D24S8, 1u, &lay)) return 4;
    if (lay.w != 320u || lay.h != 240u || lay.pitch_w != 352u) return 5;

    /* Mid-frame shrink ladder down to floor and below floor: zero overrun, graceful degrade. */
    const u32 shrinks[6] = { 1500u << 10, 512u << 10, 256u << 10, 160u << 10, 120u << 10, 64u << 10 };
    u32 prev_area = 0xFFFFFFFFu;
    for (u32 i = 0u; i < 6u; i++) {
        u32 ok = refl_calc_rt_size(shrinks[i], 1280u, 720u, 3u, REFL_ZFMT_D24S8, 1u, &lay);
        if (i < 5u) {
            if (!ok) {
                printf("FAIL shrink[%u]=%u rejected\n", i, shrinks[i]);
                return 6;
            }
            if (lay.total_bytes > shrinks[i] || lay.pitch_w * (lay.h + 4u) * 6u > shrinks[i]) return 7;
            u32 area = lay.w * lay.h;
            if (area > prev_area) return 8;
            prev_area = area;
        } else {
            /* 64 KiB < 160x96@6Bpp floor -> fail closed 0 B. */
            if (ok != 0u || lay.w != 0u || lay.total_bytes != 0u) return 9;
        }
    }
    printf("PASS TestReflParityLockAndMidFrameShrink\n");
    return 0;
}
`)
}

func TestReflZeroMirrorDecay(t *testing.T) {
	runGPUReflDriver(t, "refl_zero_decay", `
int main(void) {
    struct refl_ctrl st;
    memset(&st, 0, sizeof st);

    /* Non-mirror map: immediate 0 B demand + want_release = 1. */
    u32 d = refl_demand_bytes(&st, 0u, 640u, 360u, 1280u, 720u, 3u, REFL_ZFMT_D24S8, 0u);
    if (d != 0u || st.want_release != 1u) return 1;

    /* Mirror enters view: positive live demand, idle_frames reset, want_release = 0. */
    d = refl_demand_bytes(&st, 1u, 400u, 220u, 1280u, 720u, 3u, REFL_ZFMT_D24S8, 0u);
    if (d == 0u || d > REFL_MAX_BYTES || st.idle_frames != 0u || st.want_release != 0u) return 2;

    /* Mirror leaves view (vis_w=0): 0 B demand immediately; want_release after REFL_IDLE_RELEASE_FRAMES. */
    for (u32 f = 1u; f < REFL_IDLE_RELEASE_FRAMES; f++) {
        d = refl_demand_bytes(&st, 1u, 0u, 0u, 1280u, 720u, 3u, REFL_ZFMT_D24S8, 0u);
        if (d != 0u || st.want_release != 0u || st.idle_frames != f) {
            printf("FAIL decay early f=%u want=%u\n", f, st.want_release);
            return 3;
        }
    }
    d = refl_demand_bytes(&st, 1u, 0u, 0u, 1280u, 720u, 3u, REFL_ZFMT_D24S8, 0u);
    if (d != 0u || st.want_release != 1u || st.idle_frames != REFL_IDLE_RELEASE_FRAMES) return 4;

    /* Re-entry clears idle_frames & want_release; full-screen mirror caps cleanly <= REFL_MAX_BYTES. */
    d = refl_demand_bytes(&st, 1u, 1920u, 1080u, 1280u, 720u, 3u, REFL_ZFMT_D24S8, 0u);
    if (d == 0u || d > REFL_MAX_BYTES || st.idle_frames != 0u || st.want_release != 0u) return 5;

    printf("PASS TestReflZeroMirrorDecay\n");
    return 0;
}
`)
}

func TestReflBayerRotationAnd1080IParityLock(t *testing.T) {
	runGPUReflDriver(t, "refl_bayer_1080i", `
int main(void) {
    struct refl_ctrl st;
    memset(&st, 0, sizeof st);
    u32 seen[16];
    memset(seen, 0, sizeof seen);

    /* Progressive 720p: cycles all 16 Bayer (dx, dy) pairs cleanly over 16 frames. */
    for (u32 f = 0u; f < 16u; f++) {
        refl_bayer_step(&st, 3u, 1u, 0u);
        if (st.bayer_dx > 3u || st.bayer_dy > 3u) return 1;
        seen[st.bayer_dy * 4u + st.bayer_dx]++;
    }
    for (u32 k = 0u; k < 16u; k++) {
        if (seen[k] != 1u) {
            printf("FAIL bayer coverage slot %u=%u\n", k, seen[k]);
            return 2;
        }
    }

    /* Deterministic xbx bench mode: locked strictly to (0, 0). */
    for (u32 f = 0u; f < 16u; f++) {
        refl_bayer_step(&st, 3u, 1u, 1u);
        if (st.bayer_dx != 0u || st.bayer_dy != 0u) return 3;
    }

    /* 1080I FIELD (res_cur == 7): steps ONLY on dvbl == 1; locks (0,0) on dvbl == 0 or dvbl == 2. */
    memset(&st, 0, sizeof st);
    refl_bayer_step(&st, 7u, 0u, 0u);
    if (st.bayer_dx != 0u || st.bayer_dy != 0u || st.bayer_phase != 0u) return 4;
    refl_bayer_step(&st, 7u, 2u, 0u);
    if (st.bayer_dx != 0u || st.bayer_dy != 0u || st.bayer_phase != 0u) return 5;
    refl_bayer_step(&st, 7u, 1u, 0u);
    if (st.bayer_dx != 0u || st.bayer_dy != 0u || st.bayer_phase != 1u) return 6;
    refl_bayer_step(&st, 7u, 1u, 0u);
    if (st.bayer_dx != 1u || st.bayer_dy != 0u || st.bayer_phase != 2u) return 7;
    refl_bayer_step(&st, 7u, 0u, 0u); /* missed VBlank -> immediate (0,0) lock */
    if (st.bayer_dx != 0u || st.bayer_dy != 0u || st.bayer_phase != 2u) return 8;

    printf("PASS TestReflBayerRotationAnd1080IParityLock\n");
    return 0;
}
`)
}

func TestReflDepthPushStateMachine(t *testing.T) {
	runGPUReflDriver(t, "refl_depth_push", `
int main(void) {
    struct refl_rt_layout lay;
    struct refl_dp_sm sm;
    struct refl_dp_cmd cmd;
    memset(&sm, 0, sizeof sm);

    if (!refl_calc_rt_size(1536u << 10, 1280u, 720u, 3u, REFL_ZFMT_D24S8, 1u, &lay)) return 1;

    /* Invalid out-of-order transitions must fail closed. */
    if (refl_dp_step(&sm, REFL_EV_WORLD_BEGIN, &lay, 0u, 0u, 0u, &cmd) != 0u) return 2;
    if (refl_dp_step(&sm, REFL_EV_PASS_END, &lay, 0u, 0u, 0u, &cmd) != 0u) return 3;
    if (refl_dp_step(&sm, REFL_EV_PORTAL_BEGIN, &lay, 4u, 0u, 0u, &cmd) != 0u) return 4; /* dx>3 */
    if (sm.state != REFL_ST_IDLE) return 5;

    /* Full Option C sequence with Bayer offset (3, 2) and color+Z clear: */
    if (!refl_dp_step(&sm, REFL_EV_PORTAL_BEGIN, &lay, 3u, 2u, 1u, &cmd)) return 6;
    if (sm.state != REFL_ST_PORTAL_PUSH) return 7;
    if ((cmd.clear_mask & 2u) != 0u || cmd.clear_mask != 0xF1u) return 8;      /* zero stencil clear */
    if (cmd.clear_z_bits != 0x00000000u) return 9;                              /* Z_refl cleared to 0.0 NEAR */
    if (cmd.vp[0] != 3u || cmd.vp[1] != 2u || cmd.vp[2] != lay.w || cmd.vp[3] != lay.h) return 10;
    if (cmd.vp[4] != 0x3F800000u || cmd.vp[5] != 0x3F800000u) return 11;       /* MinZ=MaxZ=1.0f */
    if (cmd.rs_cwrite != 0u || cmd.rs_zen != 1u || cmd.rs_zfunc != REFL_CMP_ALWAYS ||
        cmd.rs_zwrite != 1u || cmd.rs_sen != 0u) return 12;

    /* Duplicate PORTAL_BEGIN fails closed. */
    if (refl_dp_step(&sm, REFL_EV_PORTAL_BEGIN, &lay, 3u, 2u, 0u, &cmd) != 0u) return 13;

    /* Stage 2: World draw restores MinZ=0, MaxZ=1, LESSEQUAL, RGB, DITHER=1, LOD/mip push. */
    if (!refl_dp_step(&sm, REFL_EV_WORLD_BEGIN, &lay, 3u, 2u, 0u, &cmd)) return 14;
    if (sm.state != REFL_ST_WORLD_DRAW) return 15;
    if (cmd.vp[4] != 0x00000000u || cmd.vp[5] != 0x3F800000u) return 16;
    if (cmd.rs_cwrite != REFL_CW_RGB || cmd.rs_zen != 1u || cmd.rs_zfunc != REFL_CMP_LESSEQUAL ||
        cmd.rs_zwrite != 1u || cmd.rs_sen != 0u || cmd.rs_dither != 1u || cmd.push_lod_mip != 1u) return 17;

    /* Stage 3: Pass end restores LOD/mip and returns to IDLE. */
    if (!refl_dp_step(&sm, REFL_EV_PASS_END, &lay, 0u, 0u, 0u, &cmd)) return 18;
    if (sm.state != REFL_ST_IDLE || cmd.pop_lod_mip != 1u) return 19;

    /* Early abort from PORTAL_PUSH (e.g. 0 portals) must NOT pop unpushed LOD/mip. */
    if (!refl_dp_step(&sm, REFL_EV_PORTAL_BEGIN, &lay, 0u, 0u, 0u, &cmd)) return 20;
    if (cmd.clear_mask != 0x01u) return 21;
    if (!refl_dp_step(&sm, REFL_EV_PASS_END, &lay, 0u, 0u, 0u, &cmd)) return 22;
    if (sm.state != REFL_ST_IDLE || cmd.pop_lod_mip != 0u) return 23;

    printf("PASS TestReflDepthPushStateMachine\n");
    return 0;
}
`)
}

func TestReflMipBiasAndModelLodScale(t *testing.T) {
	runGPUReflDriver(t, "refl_lod_mip", `
static float u2f(u32 b) { float f; memcpy(&f, &b, 4u); return f; }
static u32   f2u(float f) { u32 b; memcpy(&b, &f, 4u); return b; }

int main(void) {
    /* Mip LOD bias Q4 -> exact IEEE-754 bits. */
    if (refl_mip_bias_bits(0u) != 0x00000000u) return 1;
    if (refl_mip_bias_bits(16u) != 0x3F800000u) return 2; /* +1.0f */
    if (refl_mip_bias_bits(20u) != 0x3FA00000u) return 3; /* +1.25f */
    if (refl_mip_bias_bits(24u) != 0x3FC00000u) return 4; /* +1.5f */
    if (fabsf(u2f(refl_mip_bias_bits(300u)) - 15.9375f) > 1e-6f) return 5; /* clamped < +15.99f */

    /* Model LOD scale on render_frustum_px_y (0x002FED6C). */
    u32 base_px = f2u(360.0f);
    if (refl_scale_px_y_bits(base_px, 16u) != base_px) return 6; /* 1.0x exact bit-preserve */
    if (refl_scale_px_y_bits(base_px, 8u)  != base_px) return 7; /* clamped >= 1.0x */
    if (fabsf(u2f(refl_scale_px_y_bits(base_px, 24u)) - 240.0f) > 1e-4f) return 8; /* 1.5x -> 240px */
    if (fabsf(u2f(refl_scale_px_y_bits(base_px, 32u)) - 180.0f) > 1e-4f) return 9; /* 2.0x -> 180px */
    if (fabsf(u2f(refl_scale_px_y_bits(base_px, 64u)) - 180.0f) > 1e-4f) return 10; /* clamped <= 2.0x */

    printf("PASS TestReflMipBiasAndModelLodScale\n");
    return 0;
}
`)
}
