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

    /* 720p parity A/B mode at 6 Bpp (LIN_R5G6B5 + LIN_D24S8): exact Halo720 quarter 640x360 (res_switch.c:659). */
    if (!refl_calc_rt_size(2048u << 10, 1280u, 720u, 3u, REFL_ZFMT_D24S8, 1u, &lay)) return 1;
    if (lay.w != 640u || lay.h != 360u || lay.pitch_w != 672u || lay.h_pad != 364u) {
        printf("FAIL 720p parity got %ux%u pitch=%u\n", lay.w, lay.h, lay.pitch_w);
        return 2;
    }
    if (lay.total_bytes > (1536u << 10)) return 3;

    /* 720p parity A/B mode at 4 Bpp (LIN_R5G6B5 + LIN_D16): exact 640x360 (<= 964 KiB). */
    if (!refl_calc_rt_size(1024u << 10, 1280u, 720u, 3u, REFL_ZFMT_D16, 1u, &lay)) return 4;
    if (lay.w != 640u || lay.h != 360u || lay.pitch_w != 672u || lay.total_bytes > (964u << 10)) return 5;

    /* 480p parity A/B mode: exact stock 320x240 quarter. */
    if (!refl_calc_rt_size(1024u << 10, 640u, 480u, 0u, REFL_ZFMT_D24S8, 1u, &lay)) return 6;
    if (lay.w != 320u || lay.h != 240u || lay.pitch_w != 352u) return 7;

    /* Mid-frame shrink ladder down to floor and below floor: zero overrun, graceful degrade. */
    const u32 shrinks[6] = { 1500u << 10, 512u << 10, 256u << 10, 160u << 10, 120u << 10, 64u << 10 };
    u32 prev_area = 0xFFFFFFFFu;
    for (u32 i = 0u; i < 6u; i++) {
        u32 ok = refl_calc_rt_size(shrinks[i], 1280u, 720u, 3u, REFL_ZFMT_D24S8, 1u, &lay);
        if (i < 5u) {
            if (!ok) {
                printf("FAIL shrink[%u]=%u rejected\n", i, shrinks[i]);
                return 8;
            }
            if (lay.total_bytes > shrinks[i] || lay.pitch_w * (lay.h + 4u) * 6u > shrinks[i]) return 9;
            u32 area = lay.w * lay.h;
            if (area > prev_area) return 10;
            prev_area = area;
        } else {
            /* 64 KiB < 160x96@6Bpp floor -> fail closed 0 B. */
            if (ok != 0u || lay.w != 0u || lay.total_bytes != 0u) return 11;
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

    /* Progressive 720p: cycles all 4 vertical Bayer dy phases (dx=0 for 64B NV2A linear pitch alignment). */
    for (u32 f = 0u; f < 4u; f++) {
        refl_bayer_step(&st, 3u, 1u, 0u);
        if (st.bayer_dx != 0u || st.bayer_dy > 3u) return 1;
        seen[st.bayer_dy]++;
    }
    for (u32 k = 0u; k < 4u; k++) {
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
    if (st.bayer_dx != 0u || st.bayer_dy != 1u || st.bayer_phase != 2u) return 7;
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
    if (cmd.portal_z_bits != 0x3F800000u) return 24;                            /* XYZRHW v.z=1.0f -> ZScale FAR */
    if (cmd.vp[0] != 3u || cmd.vp[1] != 2u || cmd.vp[2] != lay.w || cmd.vp[3] != lay.h) return 10;
    if (cmd.vp[4] != 0x00000000u || cmd.vp[5] != 0x3F800000u) return 11;       /* MinZ=0.0f, MaxZ=1.0f (no XYZRHW clip!) */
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

func TestReflCompositeVscAndBayerAddr(t *testing.T) {
	runGPUReflDriver(t, "refl_comp_vsc_bayer", `
static float u2f(u32 b) { float f; memcpy(&f, &b, 4u); return f; }

int main(void) {
    /* Pure integer u32 -> IEEE-754 float32 exact for all reflection dimensions 0..1280. */
    const u32 vals[7] = { 0u, 96u, 160u, 240u, 360u, 640u, 1280u };
    for (u32 i = 0u; i < 7u; i++) {
        float got = u2f(refl_u32_to_f32_bits(vals[i]));
        if (got != (float)vals[i]) {
            printf("FAIL u32_to_f32 %u -> %f\n", vals[i], got);
            return 1;
        }
    }

    /* Composite VS c-84 patch preserves bump_scale_u/v and anim rows, overrides c-84.zw = (w, h). */
    u32 src[12] = {
        0x3F800000u, 0x40000000u, 0x43A00000u, 0x43700000u, /* c-84: bump_u=1, bump_v=2, stock 320, 240 */
        0x3F800000u, 0u, 0u, 0x3F000000u,                   /* c-83 */
        0u, 0x3F800000u, 0u, 0xBF000000u                    /* c-82 */
    };
    u32 dst[12];
    refl_comp_patch_vsc(dst, src, 640u, 360u);
    if (dst[0] != src[0] || dst[1] != src[1]) return 2;
    if (u2f(dst[2]) != 640.0f || u2f(dst[3]) != 360.0f) return 3;
    for (u32 i = 4u; i < 12u; i++) {
        if (dst[i] != src[i]) return 4;
    }

    /* NV2A linear texture vertical Bayer offset strictly 64-byte aligned for all dy in 0..3. */
    struct refl_rt_layout lay;
    if (!refl_calc_rt_size(1536u << 10, 1280u, 720u, 3u, REFL_ZFMT_D24S8, 1u, &lay)) return 5;
    u32 base = 0x82000000u;
    for (u32 dy = 0u; dy < 4u; dy++) {
        u32 va = refl_tex_bayer_va(base, dy, lay.color_pitch);
        if ((va & 63u) != 0u) return 6;
        if (va != base + dy * lay.color_pitch) return 7;
        if (va - base + lay.h * lay.color_pitch > lay.z_offset) return 8;
    }

    printf("PASS TestReflCompositeVscAndBayerAddr\n");
    return 0;
}
`)
}

func TestReflPortalClipProject(t *testing.T) {
	runGPUReflDriver(t, "refl_portal_clip", `
int main(void) {
    /* Identity-like RH view-proj: cx = x, cy = y, cz = z, cw = z (camera at origin looking +Z). */
    const float vsm[4][4] = {
        { 1.0f, 0.0f, 0.0f, 0.0f },
        { 0.0f, 1.0f, 0.0f, 0.0f },
        { 0.0f, 0.0f, 1.0f, 0.0f },
        { 0.0f, 0.0f, 1.0f, 0.0f }
    };
    float out_xy[40];
    u32 x0 = 0u, y0 = 0u, x1 = 0u, y1 = 0u;

    /* 1. Interior quad at z=2 spanning x=[-1,+1], y=[-1,+1] -> NDC [-0.5,+0.5] -> [160..480, 92..272] with dy=2. */
    const float q_in[12] = {
        -1.0f, -1.0f, 2.0f,
         1.0f, -1.0f, 2.0f,
         1.0f,  1.0f, 2.0f,
        -1.0f,  1.0f, 2.0f
    };
    u32 n = refl_portal_clip_project(q_in, 4u, vsm, 0u, 2u, 640u, 360u, out_xy, 20u, &x0, &y0, &x1, &y1);
    if (n != 4u) return 1;
    if (x0 != 160u || x1 != 480u || y0 != 92u || y1 != 272u) {
        printf("FAIL interior bbox (%u,%u)-(%u,%u)\n", x0, y0, x1, y1);
        return 2;
    }

    /* 2. Near-plane straddling quad (2 verts behind camera z=-1, 2 verts in front z=+2) -> clips cleanly to >= 4 verts inside vp. */
    const float q_strad[12] = {
        -1.0f, -0.5f, -1.0f,
         1.0f, -0.5f, -1.0f,
         1.0f, -0.5f,  2.0f,
        -1.0f, -0.5f,  2.0f
    };
    n = refl_portal_clip_project(q_strad, 4u, vsm, 0u, 3u, 640u, 360u, out_xy, 20u, &x0, &y0, &x1, &y1);
    if (n < 3u) {
        printf("FAIL straddling clip n=%u\n", n);
        return 3;
    }
    if (x0 > 640u || x1 > 640u || y0 < 3u || y1 > 363u) return 4;

    /* 3. Entirely behind camera (z=-2) -> rejected (returns 0). */
    const float q_behind[12] = {
        -1.0f, -1.0f, -2.0f,
         1.0f, -1.0f, -2.0f,
         1.0f,  1.0f, -2.0f,
        -1.0f,  1.0f, -2.0f
    };
    if (refl_portal_clip_project(q_behind, 4u, vsm, 0u, 0u, 640u, 360u, out_xy, 20u, &x0, &y0, &x1, &y1) != 0u) return 5;

    printf("PASS TestReflPortalClipProject\n");
    return 0;
}
`)
}

func TestReflLiveToggleDrainSafety(t *testing.T) {
	runGPUReflDriver(t, "refl_toggle_drain", `
int main(void) {
    struct refl_life lf;
    memset(&lf, 0, sizeof lf);

    /* 1. Initial start with no grant adopts zfmt=0 immediately. */
    if (!refl_life_can_run(&lf, 1u, REFL_ZFMT_D24S8, 0u, 1u)) return 1;
    if (lf.active_zfmt != REFL_ZFMT_D24S8) return 2;

    /* Frame N used the grant -> retire_left armed to REFL_RETIRE_FRAMES (3). */
    if (refl_life_post_present(&lf, 1u, 0u, 1u, 0u) != 0u) return 3;
    if (lf.retire_left != REFL_RETIRE_FRAMES) return 4;

    /* 2. Live zfmt toggle 0 -> 1 while grant is live: MUST drain 3 frames + fence before running with D16! */
    for (u32 f = 0u; f < REFL_RETIRE_FRAMES; f++) {
        if (refl_life_can_run(&lf, 1u, REFL_ZFMT_D16, 1u, 1u) != 0u) {
            printf("FAIL zfmt switched early at f=%u\n", f);
            return 5;
        }
        if (lf.active_zfmt != REFL_ZFMT_D24S8) return 6;
        if (refl_life_post_present(&lf, 0u, 0u, 1u, 1u) != 0u) return 7;
    }
    /* Fence still busy -> still blocked. */
    if (refl_life_can_run(&lf, 1u, REFL_ZFMT_D16, 1u, 0u) != 0u) return 8;
    /* Retire == 0 AND fence landed -> atomically adopts D16! */
    if (refl_life_can_run(&lf, 1u, REFL_ZFMT_D16, 1u, 1u) != 1u) return 9;
    if (lf.active_zfmt != REFL_ZFMT_D16 || lf.reconfig_pending != 0u) return 10;

    /* 3. Live refl_own toggle 1 -> 0: MUST NOT release until 3-frame GPU drain + fence retire! */
    if (refl_life_post_present(&lf, 1u, 0u, 1u, 0u) != 0u) return 11;
    if (refl_life_can_run(&lf, 0u, REFL_ZFMT_D16, 1u, 1u) != 0u) return 12;
    /* Frames 1 and 2 of drain -> still must NOT release. */
    if (refl_life_post_present(&lf, 0u, 1u, 1u, 1u) != 0u) return 13;
    if (refl_life_post_present(&lf, 0u, 1u, 1u, 1u) != 0u) return 14;
    /* Frame 3: fence still busy -> still must NOT release. */
    if (refl_life_post_present(&lf, 0u, 1u, 1u, 0u) != 0u) return 15;
    /* Fence lands -> NOW safe to release to 0 B! */
    if (refl_life_post_present(&lf, 0u, 1u, 1u, 1u) != 1u) return 16;

    printf("PASS TestReflLiveToggleDrainSafety\n");
    return 0;
}
`)
}

func TestReflDefaultOnAndLowDmaCap(t *testing.T) {
	srcBytes, err := os.ReadFile(filepath.Join("..", "..", "src", "gpu_refl.c"))
	if err != nil {
		t.Fatal(err)
	}
	src := string(srcBytes)
	for _, want := range []string{
		"#define REFL_TARGET_BYTES        (512u  << 10)",
		"#define REFL_MAX_BYTES           (1536u << 10)",
		"u8 refl_own          = 1u;",
		"if (need_b > REFL_MAX_BYTES) need_b = REFL_MAX_BYTES;",
		"if (mem_need(&refl_h, need_kb) > (u32)MEM_ST_DEGRADED)",
	} {
		if !strings.Contains(src, want) {
			t.Fatalf("src/gpu_refl.c missing #1004 invariant %q", want)
		}
	}
	tsvBytes, err := os.ReadFile(filepath.Join("..", "..", "tools", "h7", "data", "mem_contracts.tsv"))
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(tsvBytes), "refl_rt\tsrc/gpu_refl.c\tCONTINUOUS\t0\t512\t1536\tNONE\t0\t") {
		t.Fatalf("mem_contracts.tsv refl_rt row must match 0/512/1536 KiB")
	}
}
