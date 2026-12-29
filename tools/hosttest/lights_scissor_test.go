package hosttest

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #42 production hosttest: compiles the real src/lights.c under H7_LIGHTS_HOSTTEST
// and verifies:
//   1. Omni light camera-inside & near-plane full-viewport bypass (lsc_omni_bypass + lsc_pre_c).
//   2. Wholly behind-camera omni light is NOT bypassed (flows to occ_light culling).
//   3. Zero / negative / NaN radius safely bypasses scissor without UB.
//   4. +6.25% conservative radius pad (1.0625f) on args[1], lsc_lr, and lgt_volume_c,
//      while preserving LIGHT_TAB+0x34 shader radius and restoring governor-shrunk entries.
//   5. scis_n_c / lsc_clamp_pad_rect: 1280x720 (g_res_cur=3, ey=0 -> pad_y=2) vs
//      1920x540 1080I FIELD (g_res_cur=7, ey=2 -> pad_y=4), strict viewport clamp,
//      and off-screen/out-of-bounds clamp safety.
//   6. scis_n_c / lsc_done_c unconditionally rewrite all 8 NV2A windows (unused=(0,0,1,1))
//      and clear lsc_mused so stale windows 1..7 from multi-rect / POPT_LTRI cannot leak.
const lightsScissorDriver = `
#define H7_LIGHTS_HOSTTEST 1
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <math.h>

typedef uint8_t   u8;
typedef uint16_t  u16;
typedef uint32_t  u32;
typedef int16_t   s16;
typedef int32_t   s32;
typedef uintptr_t lsc_addr_t;

struct lsc_plane { u32 axis_off; float sign; float off_scale; };

static u32 occ_valid;
static u32 occ_light_ret;
static u32 occ_light_calls;
static float occ_light_last_r;
static u32 occ_light(const float *c, float r)
{
    (void)c;
    occ_light_calls++;
    occ_light_last_r = r;
    return occ_light_ret;
}

static u32 gov_omni, gov_oarea, gov_sarea;

static float host_cam_pos[3] = { 0.0f, 0.0f, 0.0f };
static float host_cam_fwd[3] = { 0.0f, 0.0f, 1.0f };
static u8    host_light_tab[4 * 0x38];
static u32   host_light_tab_n = 4u;
static u8    host_is_spot[4];
static s32   host_d3d_dev[0xC00 / 4];
static u32   host_res_cur = 3u;

static u32 host_scis_calls;
static u32 host_scis_last_count;
static u32 host_scis_last_excl;
static s32 host_scis_last_rects[32];

static void host_set_scissors(u32 count, u32 excl, const s32 *rects)
{
    host_scis_calls++;
    host_scis_last_count = count;
    host_scis_last_excl = excl;
    memset(host_scis_last_rects, 0x5A, sizeof(host_scis_last_rects));
    if (rects && count > 0u && count <= 8u) {
        memcpy(host_scis_last_rects, rects, count * 16u);
    }
}

static int host_entry_is_spot(lsc_addr_t lent)
{
    if (!lent) return 0;
    size_t idx = (size_t)(lent - (lsc_addr_t)host_light_tab) / 0x38u;
    return idx < 4u ? host_is_spot[idx] : 0;
}

static u32 host_diff_begin_calls;
static u32 host_tss_calls;
static u32 host_tss[4][32];
static u32 host_tss_before_begin;

static void host_diff_begin(void)
{
    host_diff_begin_calls++;
    /* Mirror stock 0x77D80: Stage 2 & 3 MAG=2 (LINEAR), MIN=1 (POINT), MIP=1 (POINT) */
    host_tss[2][13] = 2u; host_tss[2][14] = 1u; host_tss[2][15] = 1u;
    host_tss[3][13] = 2u; host_tss[3][14] = 1u; host_tss[3][15] = 1u;
}

static void host_set_tss(u32 stage, u32 state, u32 val)
{
    if (!host_diff_begin_calls) host_tss_before_begin++;
    host_tss_calls++;
    if (stage < 4u && state < 32u) host_tss[stage][state] = val;
}

#define LIGHT_TAB               ((lsc_addr_t)host_light_tab)
#define LSC_LIGHT_TAB_N         host_light_tab_n
#define LSC_CAM_POS             host_cam_pos
#define LSC_CAM_FWD             host_cam_fwd
#define LSC_D3D_DEV             host_d3d_dev
#define LSC_RES_CUR             host_res_cur
#define LSC_IS_SPOT(lent)       host_entry_is_spot(lent)
#define LSC_SET_SCISSORS(c,e,r) host_set_scissors((c), (e), (r))
#define LSC_DIFF_BEGIN()        host_diff_begin()
#define LSC_SET_TSS(s,st,v)     host_set_tss((s), (st), (v))

#include "lights.c"

static int fails;
static void check(const char *name, int cond)
{
    if (!cond) {
        printf("FAIL %s\n", name);
        fails++;
    }
}

static void reset_state(void)
{
    host_cam_pos[0] = 0.0f; host_cam_pos[1] = 0.0f; host_cam_pos[2] = 0.0f;
    host_cam_fwd[0] = 0.0f; host_cam_fwd[1] = 0.0f; host_cam_fwd[2] = 1.0f;
    memset(host_light_tab, 0, sizeof(host_light_tab));
    memset(host_is_spot, 0, sizeof(host_is_spot));
    memset(host_d3d_dev, 0, sizeof(host_d3d_dev));
    host_d3d_dev[0xB00 / 4] = 0;
    host_d3d_dev[0xB04 / 4] = 0;
    host_d3d_dev[0xB08 / 4] = 1280;
    host_d3d_dev[0xB0C / 4] = 720;
    host_res_cur = 3u; /* 720p */
    g_popts_eff = POPT_LSC | POPT_CONE | POPT_LTRI;
    g_gov_lv = 0u;
    g_gov_rs = 1.0f;
    g_lgt_nst = 1u;
    g_lgt_live = 1u;
    g_lgt_near = 0u;
    g_lgt_cur = 0u;
    g_lsc_active = 0u;
    lsc_mused = 0u;
    lsc_rent = 0u;
    occ_valid = 1u;
    occ_light_ret = 0u;
    occ_light_calls = 0u;
    occ_light_last_r = 0.0f;
    host_scis_calls = 0u;
}

static u32 f2u(float f) { u32 u; memcpy(&u, &f, 4); return u; }
static float u2f(u32 u) { float f; memcpy(&f, &u, 4); return f; }

int main(void)
{
    /* 1. Camera inside omni light (Covenant plasma bolt/grenade near player) -> bypass (return 3, full-vp + restore) */
    reset_state();
    {
        float c[3] = { 0.2f, 0.1f, 0.5f };
        u32 args[4] = { 0u, f2u(2.0f), 0u, 0u };
        float r_entry = 2.0f;
        memcpy(host_light_tab + 0x34, &r_entry, 4);
        check("omni_inside_helper", lsc_omni_bypass(0.30f, 0.5f, 2.0f) == 1u);
        check("omni_inside_pre_ret3", lsc_pre_c(c, args) == 3u);
        check("omni_inside_near_cnt", g_lgt_near == 1u);
        check("omni_inside_radius_untouched", fabsf(u2f(args[1]) - 2.0f) < 1e-6f);
    }

    /* 1b. Owner playtest fix: walking close to a governor-shrunk omni light MUST keep g_gov_rs shrink (no pop-up!) */
    reset_state();
    {
        float c[3] = { 0.2f, 0.1f, 0.4f };
        u32 args[4] = { 0u, f2u(2.0f), 0u, 0u };
        float r_entry = 2.0f;
        memcpy(host_light_tab + 0x34, &r_entry, 4);
        g_gov_lv = 2u;
        g_gov_rs = 0.5f;
        check("omni_near_gov_ret3", lsc_pre_c(c, args) == 3u);
        check("omni_near_gov_arg_shrunk", fabsf(u2f(args[1]) - 1.0f) < 1e-6f);
        float shrunk_entry = 0.0f;
        memcpy(&shrunk_entry, host_light_tab + 0x34, 4);
        check("omni_near_gov_entry_shrunk", fabsf(shrunk_entry - 1.0f) < 1e-6f);
        lsc_done_c();
        float restored_entry = 0.0f;
        memcpy(&restored_entry, host_light_tab + 0x34, 4);
        check("omni_near_gov_entry_restored", fabsf(restored_entry - 2.0f) < 1e-6f);
    }

    /* 2. Near-plane intersect for omni light (cz=1.2, r=1.2 -> rp=1.275, cz-rp=-0.075 <= 0.0625) */
    reset_state();
    {
        float c[3] = { 0.0f, 0.0f, 1.2f };
        u32 args[4] = { 0u, f2u(1.2f), 0u, 0u };
        check("omni_near_helper", lsc_omni_bypass(1.44f, 1.2f, 1.2f) == 1u);
        check("omni_near_pre_ret3", lsc_pre_c(c, args) == 3u);
        check("omni_near_cnt", g_lgt_near == 1u);
    }

    /* 3. Just touching near plane with +6.25% pad (cz=1.30, r=1.20 -> rp=1.275, cz-rp=0.025 <= 0.0625) */
    reset_state();
    {
        float c[3] = { 0.0f, 0.0f, 1.30f };
        u32 args[4] = { 0u, f2u(1.20f), 0u, 0u };
        check("omni_pad_near_ret3", lsc_pre_c(c, args) == 3u);
    }

    /* 4. Wholly behind-camera omni light (cz=-10, r=2) -> NOT bypassed, flows to occ_light and skips */
    reset_state();
    {
        float c[3] = { 0.0f, 0.0f, -10.0f };
        u32 args[4] = { 0u, f2u(2.0f), 0u, 0u };
        occ_light_ret = 1u;
        check("omni_behind_not_bypassed", lsc_omni_bypass(100.0f, -10.0f, 2.0f) == 0u);
        check("omni_behind_culled_ret1", lsc_pre_c(c, args) == 1u);
        check("omni_behind_occ_called", occ_light_calls == 1u);
        check("omni_behind_near_unchanged", g_lgt_near == 0u);
    }

    /* 5. Zero / negative / NaN radius -> safe full-viewport bypass */
    reset_state();
    {
        float c[3] = { 0.0f, 0.0f, 10.0f };
        u32 args_z[4] = { 0u, f2u(0.0f), 0u, 0u };
        u32 args_n[4] = { 0u, f2u(-1.5f), 0u, 0u };
        u32 args_nan[4] = { 0u, 0x7FC00000u, 0u, 0u };
        check("zero_r_bypass", lsc_pre_c(c, args_z) == 3u);
        check("neg_r_bypass", lsc_pre_c(c, args_n) == 3u);
        check("nan_r_bypass", lsc_pre_c(c, args_nan) == 3u);
    }

    /* 6. Distant omni light with governor shrink: args[1] & lsc_lr get +6.25% pad,
     *    LIGHT_TAB+0x34 gets only rs (restored on lsc_done_c), lgt_volume_c uses padded lsc_lr. */
    reset_state();
    {
        float c[3] = { 0.0f, 0.0f, 10.0f };
        float r0 = 2.0f;
        float r_after_entry;
        u32 args[4] = { 1u, f2u(r0), 0u, 0u };
        memcpy(host_light_tab + 1 * 0x38 + 0x34, &r0, 4);
        g_gov_lv = 2u;
        g_gov_rs = 0.75f;
        check("distant_omni_ret2", lsc_pre_c(c, args) == 2u);
        /* Effective radius = 2.0 * 0.75 = 1.5; padded = 1.5 * 1.0625 = 1.59375 */
        check("distant_args_padded", fabsf(u2f(args[1]) - 1.59375f) < 1e-6f);
        check("distant_lsc_lr_padded", fabsf(lsc_lr - 1.59375f) < 1e-6f);
        check("distant_occ_r_padded", fabsf(occ_light_last_r - 1.59375f) < 1e-6f);
        memcpy(&r_after_entry, host_light_tab + 1 * 0x38 + 0x34, 4);
        check("distant_entry_shader_unpadded", fabsf(r_after_entry - 1.5f) < 1e-6f);
        lsc_post_c();
        check("volume_armed", g_lgt_cur == 1u);
        check("volume_lat_padded", fabsf(lsc_ltab[0].off_scale - 1.59375f) < 1e-6f);
        check("volume_far_padded", fabsf(lsc_ltab[5].off_scale - 1.59375f) < 1e-6f);
        lsc_done_c();
        memcpy(&r_after_entry, host_light_tab + 1 * 0x38 + 0x34, 4);
        check("done_restores_entry_radius", fabsf(r_after_entry - 2.0f) < 1e-6f);
    }

    /* 7. 1280x720 (g_res_cur=3 -> ey=0) vs 1920x540 1080I FIELD (g_res_cur=7 -> ey=2, total pad_y=4) */
    reset_state();
    {
        s32 in_rc[4] = { 800, 200, 1100, 340 };
        /* 720p mode: Y untouched (keeps base pad_y=2 from lsc_conv_rect) */
        host_res_cur = 3u;
        host_d3d_dev[0xB08 / 4] = 1280;
        host_d3d_dev[0xB0C / 4] = 720;
        scis_n_c(1u, in_rc);
        check("720p_slot0_exact",
              host_scis_last_rects[0] == 800 && host_scis_last_rects[1] == 200 &&
              host_scis_last_rects[2] == 1100 && host_scis_last_rects[3] == 340);

        /* 1920x540 1080I FIELD mode: Y widened by -2/+2 (total pad_y=4) */
        host_res_cur = 7u;
        host_d3d_dev[0xB08 / 4] = 1920;
        host_d3d_dev[0xB0C / 4] = 540;
        scis_n_c(1u, in_rc);
        check("field_x_same", host_scis_last_rects[0] == 800 && host_scis_last_rects[2] == 1100);
        check("field_y0_pad4", host_scis_last_rects[1] == 198);
        check("field_y1_pad4", host_scis_last_rects[3] == 342);
    }

    /* 8. Viewport clamp at edges (including non-zero viewport origin) & off-screen clamp */
    reset_state();
    {
        s32 edge_rc[4] = { -10, 8, 1400, 548 };
        s32 off_rc[4]  = { -200, -50, -100, -10 };
        host_res_cur = 7u;
        host_d3d_dev[0xB00 / 4] = 16;
        host_d3d_dev[0xB04 / 4] = 8;
        host_d3d_dev[0xB08 / 4] = 1920;
        host_d3d_dev[0xB0C / 4] = 540;

        scis_n_c(1u, edge_rc);
        check("clamp_x0", host_scis_last_rects[0] == 16);
        check("clamp_y0", host_scis_last_rects[1] == 8);
        check("clamp_x1", host_scis_last_rects[2] == 1400);
        check("clamp_y1", host_scis_last_rects[3] == 8 + 540);

        scis_n_c(1u, off_rc);
        check("offscreen_clamp_x", host_scis_last_rects[0] == 16 && host_scis_last_rects[2] == 16);
        check("offscreen_clamp_y", host_scis_last_rects[1] == 8 && host_scis_last_rects[3] == 8);
    }

    /* 9. Compact 1-rect push when lsc_mused==0; full 8-window wipe when lsc_mused!=0 & in lsc_done_c */
    reset_state();
    {
        s32 one[4] = { 100, 120, 400, 360 };
        int i;
        /* With lsc_mused == 0, scis_n_c(1, one) keeps compact count == 1 (no pushbuffer bloat) */
        lsc_mused = 0u;
        scis_n_c(1u, one);
        check("scis1_compact_count1", host_scis_last_count == 1u && host_scis_last_excl == 0u);
        check("scis1_slot0", host_scis_last_rects[0] == 100 && host_scis_last_rects[1] == 120 &&
                             host_scis_last_rects[2] == 400 && host_scis_last_rects[3] == 360);

        /* With lsc_mused == 1, scis_n_c(1, one) must write all 8 slots (1..7 = (0,0,1,1)) and clear lsc_mused */
        lsc_mused = 1u;
        scis_n_c(1u, one);
        check("scis1_mused_calls_8", host_scis_last_count == 8u && host_scis_last_excl == 0u && lsc_mused == 0u);
        check("scis1_mused_slot0", host_scis_last_rects[0] == 100 && host_scis_last_rects[1] == 120 &&
                                   host_scis_last_rects[2] == 400 && host_scis_last_rects[3] == 360);
        for (i = 1; i < 8; i++) {
            check("scis1_filler", host_scis_last_rects[i*4] == 0 && host_scis_last_rects[i*4+1] == 0 &&
                                  host_scis_last_rects[i*4+2] == 1 && host_scis_last_rects[i*4+3] == 1);
        }

        /* lsc_done_c with g_lsc_active == 0 but stale lsc_mused == 1 must still reset to viewport + clear 1..7 */
        host_scis_calls = 0u;
        g_lsc_active = 0u;
        lsc_mused = 1u;
        lsc_done_c();
        check("done_stale_mused_resets", host_scis_calls == 1u && lsc_mused == 0u);
        check("done_vp_slot0", host_scis_last_count == 8u &&
                               host_scis_last_rects[0] == 0 && host_scis_last_rects[1] == 0 &&
                               host_scis_last_rects[2] == 1280 && host_scis_last_rects[3] == 720);
        for (i = 1; i < 8; i++) {
            check("done_filler", host_scis_last_rects[i*4] == 0 && host_scis_last_rects[i*4+1] == 0 &&
                                 host_scis_last_rects[i*4+2] == 1 && host_scis_last_rects[i*4+3] == 1);
        }
    }

    /* 10. #1427: lgt_diff_begin runs stock 0x77D80 first, then upgrades Stage 2 & 3
     * MINFILTER (14) & MIPFILTER (15) from POINT (1) -> LINEAR (2) without touching Stage 0/1 or MAG (13). */
    reset_state();
    {
        memset(host_tss, 0x33, sizeof(host_tss));
        host_diff_begin_calls = 0u;
        host_tss_calls = 0u;
        host_tss_before_begin = 0u;
        lgt_diff_begin();
        check("diff_begin_called_once", host_diff_begin_calls == 1u);
        check("diff_begin_ordered_first", host_tss_before_begin == 0u);
        check("diff_begin_4_tss_calls", host_tss_calls == 4u);
        check("diff_s2_mag_linear", host_tss[2][13] == 2u);
        check("diff_s2_min_linear", host_tss[2][14] == 2u);
        check("diff_s2_mip_linear", host_tss[2][15] == 2u);
        check("diff_s3_mag_linear", host_tss[3][13] == 2u);
        check("diff_s3_min_linear", host_tss[3][14] == 2u);
        check("diff_s3_mip_linear", host_tss[3][15] == 2u);
        check("diff_s0_untouched", host_tss[0][14] == 0x33333333u && host_tss[0][15] == 0x33333333u);
        check("diff_s1_untouched", host_tss[1][14] == 0x33333333u && host_tss[1][15] == 0x33333333u);
    }

    if (fails) return 1;
    puts("ok");
    return 0;
}
`

func TestLightScissorConservativeAndZeroClip(t *testing.T) {
	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}

	repo, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	srcDir := filepath.Join(repo, "src")

	dir := t.TempDir()
	cpath := filepath.Join(dir, "lights_scissor_driver.c")
	if err := os.WriteFile(cpath, []byte(lightsScissorDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "lights_scissor_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	args := []string{"-Os", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", srcDir, cpath, "-lm", "-o", exe}
	if out, err := exec.Command(cc, args...).CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	var out, errb bytes.Buffer
	cmd := exec.Command(exe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("run failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Errorf("output = %q, want %q", got, "ok")
	}
}
