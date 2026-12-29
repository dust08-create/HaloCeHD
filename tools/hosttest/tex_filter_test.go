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

const texFilterDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <math.h>

typedef uint8_t   u8;
typedef int32_t   s32;
typedef uint32_t  u32;
typedef uintptr_t tfl_ptr_t;

u32 g_res_cur = 3u; /* 720P */

static volatile u32 fake_tss[4][32];
static u32 fake_tex_buf[4][8];
static u32 fake_dirty;
static u32 fake_bound[4];
static volatile u32 fake_dev_lodbias;
static u32 fake_atest;
static void *fake_water_arg;
static u32 fake_water_calls;
static u32 fake_water_mode;

static void fake_water_draw_cb(void *group);

#define H7_TFL_HOSTTEST 1
#define TFL_TSS(s)      (fake_tss[(s)])
#define TFL_DEVTEX(s)   ((tfl_ptr_t)(fake_bound[(s)] ? fake_tex_buf[(s)] : NULL))
#define TFL_DIRTY       (fake_dirty)
#define TFL_DEV_LODBIAS (fake_dev_lodbias)
#define TFL_ATEST_ON()  (fake_atest)
#define TFL_WATER_DRAW(g) fake_water_draw_cb(g)

/* Compile REAL production src/gpu_rs.c directly — zero copy-pasted stubs (#1374 adversarial Q3)! */
#include "gpu_rs.c"

static int fails;
static void eq(const char *n, u32 got, u32 want)
{
    if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}

/* Simulated NV2A hardware texture-stage registers flushed by D3D_FlushTextureStates (0x1862B0). */
static u32 hw_min[4], hw_mip[4], hw_aniso[4];
static float hw_bias[4];
static u32 hw_flush_count;

static float bits_to_f32(u32 b)
{
    float f;
    memcpy(&f, &b, 4);
    return f;
}

static void sim_d3d_flush_texture_states(void)
{
    u32 s;
    float dev_b = bits_to_f32(fake_dev_lodbias);
    fake_dirty &= ~0x10u;
    hw_flush_count++;
    for (s = 0u; s < 4u; s++) {
        hw_min[s]   = fake_tss[s][14];
        hw_mip[s]   = fake_tss[s][15];
        hw_aniso[s] = fake_tss[s][18];
        /* Mirror re 0x1863C5: fadd [edx+0x50c] adds GC_DEV+0x50C ON TOP of d[16] for ALL 4 stages. */
        hw_bias[s]  = bits_to_f32(fake_tss[s][16]) + dev_b;
    }
}

static void sim_d3d_flush_dirty_state(void)
{
    if (!(fake_dirty & 0x10u)) return;
    /* Mirror OCC_tex_filter_hook in src/gpu_rs.c */
    if (!g_tfl_eff) {
        sim_d3d_flush_texture_states();
        return;
    }
    tfl_flush(g_tfl_eff);
    sim_d3d_flush_texture_states();
    tfl_flush(0u);
}

static u32 water_mip4[8] = {0, 0, 0, (2u << 4) | (4u << 16), 0};
static u32 water_cube[8] = {0, 0, 0, (2u << 4) | (4u << 16) | 4u, 0};
static u32 water_pass_hw_min[4][4], water_pass_hw_mip[4][4], water_pass_hw_aniso[4][4];
static float water_pass_hw_bias[4][4];

static void record_water_pass(u32 p)
{
    u32 s;
    for (s = 0u; s < 4u; s++) {
        water_pass_hw_min[p][s]   = hw_min[s];
        water_pass_hw_mip[p][s]   = hw_mip[s];
        water_pass_hw_aniso[p][s] = hw_aniso[s];
        water_pass_hw_bias[p][s]  = hw_bias[s];
    }
}

static void fake_water_draw_cb(void *group)
{
    u32 s;
    fake_water_arg = group;
    fake_water_calls++;
    if (fake_water_mode == 2u) {
        /* Bypass test: do not touch fake_dirty */
        return;
    }
    if (fake_water_mode == 1u) {
        /* Pure leakage test: draw without issuing any SetTSS (relies solely on entry TFL_DIRTY |= 0x10) */
        sim_d3d_flush_dirty_state();
        record_water_pass(0u);
        return;
    }
    /* Sub-pass 0: water_ripple_generate (0x64A20): 4 swizzled mip4 ripple maps on Stages 0..3 */
    for (s = 0u; s < 4u; s++) {
        memcpy(fake_tex_buf[s], water_mip4, sizeof water_mip4);
        fake_bound[s] = 1u;
        fake_tss[s][13] = 2u; fake_tss[s][14] = 2u; fake_tss[s][15] = 2u;
        fake_dirty |= 0x10u;
    }
    sim_d3d_flush_dirty_state();
    record_water_pass(0u);

    /* Sub-pass 1: base alpha (0x650C0): Stage 0 base map (mip4) + Stage 1 vector_norm cube */
    memcpy(fake_tex_buf[0], water_mip4, sizeof water_mip4);
    memcpy(fake_tex_buf[1], water_cube, sizeof water_cube);
    fake_tss[0][13] = 2u; fake_tss[0][14] = 2u; fake_tss[0][15] = 2u;
    fake_tss[1][13] = 2u; fake_tss[1][14] = 2u; fake_tss[1][15] = 2u;
    fake_dirty |= 0x10u;
    sim_d3d_flush_dirty_state();
    record_water_pass(1u);

    /* Sub-pass 2: base color (0x652F1): Stage 0 base map (mip4) */
    memcpy(fake_tex_buf[0], water_mip4, sizeof water_mip4);
    fake_tss[0][13] = 2u; fake_tss[0][14] = 2u; fake_tss[0][15] = 2u;
    fake_dirty |= 0x10u;
    sim_d3d_flush_dirty_state();
    record_water_pass(2u);

    /* Sub-pass 3: reflection + ripple (0x6542D): Stage 0 RT6 (4-mip swizzled) + Stage 3 reflection cube,
     * plus stock Stage-0 MIPMAPLODBIAS = -shader+0xE0 (-0.5f = 0xBF000000) @0x65859, reset 0.0f @0x65872. */
    memcpy(fake_tex_buf[0], water_mip4, sizeof water_mip4);
    memcpy(fake_tex_buf[3], water_cube, sizeof water_cube);
    fake_tss[0][13] = 2u; fake_tss[0][14] = 2u; fake_tss[0][15] = 2u;
    fake_tss[3][13] = 2u; fake_tss[3][14] = 2u; fake_tss[3][15] = 2u;
    fake_tss[0][16] = 0xBF000000u; /* -0.5f stock ripple_mip_bias */
    fake_dirty |= 0x10u;
    sim_d3d_flush_dirty_state();
    record_water_pass(3u);
    fake_tss[0][16] = 0u; /* stock reset @0x65872 */
    fake_dirty |= 0x10u;
}

int main(void)
{
    u32 s, r;
    u32 mip4[8] = {0, 0, 0, (2u << 4) | (4u << 16), 0};
    u32 mip1[8] = {0, 0, 0, (2u << 4) | (1u << 16), 0};
    u32 cube[8] = {0, 0, 0, (2u << 4) | (4u << 16) | 4u, 0};
    u32 lin[8]  = {0, 0, 0, (2u << 4) | (4u << 16), 128u};

    /* 1. Real tfl_eligible: 2D swizzled non-cube >1 mip only */
    eq("elig_mip4", tfl_eligible((tfl_ptr_t)mip4), 1u);
    eq("elig_mip1", tfl_eligible((tfl_ptr_t)mip1), 0u);
    eq("elig_cube", tfl_eligible((tfl_ptr_t)cube), 0u);
    eq("elig_lin",  tfl_eligible((tfl_ptr_t)lin),  0u);
    eq("elig_null", tfl_eligible(0u),              0u);

    /* 1b. All 6 rungs obey 1-based d[18] in 1..4, Stage 1 stock 1X, tri==1 (no global BIL seams), TFL_RUNG_STOCK==3, g_tfl_need_settex==0 for rungs 3..5 */
    eq("rung_count", TFL_RUNG_COUNT, 6u);
    eq("rung_stock", TFL_RUNG_STOCK, 3u);
    for (r = 0u; r < TFL_RUNG_COUNT; r++) {
        eq("rung_s0_lo", g_tfl_rungs[r].s0 >= 1u, 1u);
        eq("rung_s0_hi", g_tfl_rungs[r].s0 <= 4u, 1u);
        eq("rung_s1_stock", g_tfl_rungs[r].s1, 1u);
        eq("rung_tri_always", g_tfl_rungs[r].tri, 1u);
        if (r > 0u) eq("cost_monotonic", g_tfl_cost_q8[r] < g_tfl_cost_q8[r - 1u], 1u);
        tfl_sync_rung((u8)r);
        eq("need_settex_720p", g_tfl_need_settex, (r == 3u) ? 0u : 1u);
    }

    /* 2. Real tfl_sync_manual(4X): Stage 0 AF 4X + Trilinear preserved, Stage 1-3 untouched */
    for (s = 0u; s < 4u; s++) {
        memcpy(fake_tex_buf[s], mip4, sizeof mip4);
        fake_bound[s] = 1u;
        fake_tss[s][13] = 2u; fake_tss[s][14] = 2u; fake_tss[s][15] = 2u; fake_tss[s][16] = 0u; fake_tss[s][18] = 1u;
    }
    tfl_sync_manual(2u);
    eq("man4_eff", g_tfl_eff, 1u);
    eq("man4_need_settex", g_tfl_need_settex, 1u);
    tfl_flush(g_tfl_eff);
    eq("s0_mag", fake_tss[0][13], 2u); eq("s0_min", fake_tss[0][14], 3u); eq("s0_mip_tri", fake_tss[0][15], 2u); eq("s0_an", fake_tss[0][18], 3u);
    eq("s1_min", fake_tss[1][14], 2u); eq("s1_an", fake_tss[1][18], 1u); eq("s1_mip", fake_tss[1][15], 2u);
    tfl_flush(0u);
    eq("s0_rest_min", fake_tss[0][14], 2u); eq("s0_rest_an", fake_tss[0][18], 1u); eq("s0_rest_mip", fake_tss[0][15], 2u);
    eq("mod_mask_clr", tfl_mod_mask, 0u);

    /* 2b. Manual 1X (OFF): complete bypass, g_tfl_eff == 0, g_tfl_need_settex == 0 */
    tfl_sync_manual(0u);
    eq("man0_eff", g_tfl_eff, 0u);
    eq("man0_no_settex", g_tfl_need_settex, 0u);

    /* 3. Manual 8X: upgrades d[15] 1->2, leaves d[15]==0 untouched */
    fake_tss[0][15] = 1u; fake_tss[1][15] = 0u;
    tfl_sync_manual(3u);
    tfl_flush(g_tfl_eff);
    eq("tri8_s0_an", fake_tss[0][18], 4u); eq("tri8_s0_mip_up", fake_tss[0][15], 2u);
    eq("tri8_s1_mip0", fake_tss[1][15], 0u);
    tfl_flush(0u);
    eq("tri8_s0_rest", fake_tss[0][15], 1u);

    fake_tss[0][15] = 0u;
    tfl_sync_rung(5u);
    tfl_flush(g_tfl_eff);
    eq("r5_mip0_untouched", fake_tss[0][15], 0u);
    tfl_flush(0u);

    /* 3c. Adaptive rungs: rung 3 stock bypass, rung 4 (+0.5f) & rung 5 (+1.0f) via GC_DEV+0x50C, d[15]==2 untouched, g_tfl_need_settex==0 */
    tfl_sync_rung(TFL_RUNG_STOCK);
    eq("r3_bypass", g_tfl_eff, 0u);
    eq("r3_no_settex", g_tfl_need_settex, 0u);

    fake_tss[0][15] = 2u; fake_dev_lodbias = 0u; fake_tss[1][16] = 0u;
    tfl_sync_rung(4u);
    tfl_flush(g_tfl_eff);
    eq("r4_s0_min_unchanged", fake_tss[0][14], 2u); eq("r4_mip_tri", fake_tss[0][15], 2u); eq("r4_dev_bias", fake_dev_lodbias, 0x3F000000u);
    eq("r4_s1_delta", fake_tss[1][16], 0xBF000000u); /* B1(0.0) - B0(+0.5) = -0.5 */
    eq("r4_mask_bias_s1", tfl_mod_mask, 6u);
    tfl_flush(0u);
    eq("r4_rest_bias", fake_dev_lodbias, 0u);
    eq("r4_rest_s1", fake_tss[1][16], 0u);

    tfl_sync_rung(5u);
    tfl_flush(g_tfl_eff);
    eq("r5_s0_min_unchanged", fake_tss[0][14], 2u); eq("r5_s0_mip_tri", fake_tss[0][15], 2u);
    eq("r5_dev_bias", fake_dev_lodbias, 0x3F800000u);
    eq("r5_s1_delta", fake_tss[1][16], 0xBF000000u); /* B1(+0.5) - B0(+1.0) = -0.5 */
    eq("r5_mask_bias_s1", tfl_mod_mask, 6u);
    tfl_flush(0u);
    eq("r5_rest_mip", fake_tss[0][15], 2u); eq("r5_rest_bias", fake_dev_lodbias, 0u);

    /* 4. Real tfl_settex: Stage 0 & 1 dirty with dedup; stages 2-3 ignored */
    fake_dirty = 0u;
    tfl_settex((tfl_ptr_t)mip1, 2u);
    tfl_settex((tfl_ptr_t)mip1, 3u);
    eq("dirty_s23_ignored", fake_dirty, 0u);
    tfl_settex((tfl_ptr_t)mip1, 1u);
    eq("dirty_s1_flagged", fake_dirty, 0x10u);
    fake_dirty = 0u;
    tfl_settex((tfl_ptr_t)mip1, 1u);
    eq("dirty_s1_dedup", fake_dirty, 0u);
    tfl_settex((tfl_ptr_t)mip1, 0u);
    eq("dirty_s0_flagged", fake_dirty, 0x10u);
    fake_dirty = 0u;
    tfl_settex((tfl_ptr_t)mip1, 0u);
    eq("dirty_s0_dedup", fake_dirty, 0u);

    /* 5. #1393 All-Mode Surgical Table & Zero Double-Add Verification (all 5 res buckets x 4 tiers) */
    {
        u32 rb, ti;
        eq("lut_dyn6_720p", tfl_res_bucket(6u), TFL_RB_720P_PROG);
        eq("lut_fld7",      tfl_res_bucket(7u), TFL_RB_1080I_FIELD);
        eq("lut_fld8_ui",   tfl_res_bucket(8u), TFL_RB_1080I_FIELD);
        for (rb = 0u; rb < TFL_RB_COUNT; rb++) {
            for (ti = 0u; ti < 4u; ti++) {
                float b0, b1, d1;
                memcpy(&b0, &g_tfl_bias[rb][TFL_CLS_BASE][ti], 4);
                memcpy(&b1, &g_tfl_detail_target[rb][ti], 4);
                memcpy(&d1, &g_tfl_s1_delta[rb][ti], 4);
                eq("no_double_add_exact", fabsf((b0 + d1) - b1) == 0.0f ? 1u : 0u, 1u);
            }
        }
    }

    /* 6. #1393 1080I FIELD (g_res_cur == 7u): BASE -0.375 (AF) / -0.25 (1X), DETAIL delta -0.25, ATEST +0.25 */
    g_res_cur = 7u;
    fake_tss[0][14] = 2u; fake_tss[0][15] = 2u; fake_tss[0][18] = 1u;
    fake_dev_lodbias = 0u; fake_tss[1][16] = 0u; fake_atest = 0u;
    tfl_sync_manual(0u);
    eq("f540_man0_eff", g_tfl_eff, 1u);
    tfl_flush(g_tfl_eff);
    eq("f540_man0_base", fake_dev_lodbias, 0xBE800000u);   /* -0.25f */
    eq("f540_man0_s1d",  fake_tss[1][16],  0xBE800000u);   /* -0.25f -> effective -0.50f */
    tfl_flush(0u);
    eq("f540_man0_rest", fake_dev_lodbias, 0u);
    eq("f540_man0_s1r",  fake_tss[1][16],  0u);

    /* Alpha-tested grates/foliage in 1080I FIELD: +0.25f, Stage 1 untouched */
    fake_atest = 1u;
    tfl_sync_manual(3u); /* 8X AF */
    tfl_flush(g_tfl_eff);
    eq("f540_atest_bias", fake_dev_lodbias, 0x3E800000u);  /* +0.25f */
    eq("f540_atest_s1_0", fake_tss[1][16],  0u);
    tfl_flush(0u);
    fake_atest = 0u;

    /* Rung 4 (+0.125f BASE, -0.625f S1 delta -> -0.50f DETAIL) & Rung 5 (+0.5f BASE, -0.5f S1 delta -> 0.0f DETAIL) */
    tfl_sync_rung(4u);
    tfl_flush(g_tfl_eff);
    eq("f540_r4_bias", fake_dev_lodbias, 0x3E000000u);     /* +0.125f */
    eq("f540_r4_s1d",  fake_tss[1][16],  0xBF200000u);     /* -0.625f */
    tfl_flush(0u);

    tfl_sync_rung(5u);
    tfl_flush(g_tfl_eff);
    eq("f540_r5_bias", fake_dev_lodbias, 0x3F000000u);     /* +0.50f */
    eq("f540_r5_s1d",  fake_tss[1][16],  0xBF000000u);     /* -0.50f */
    tfl_flush(0u);
    g_res_cur = 3u;

    /* 7. #1449 Water shader stock pin (tfl_water_draw): across ALL 6 GL_TFILT rungs x ALL 5 resolution modes:
     *    - Prior non-water draw leaves NV2A HW loaded with GL_TFILT AF/LOD bias and TFL_DIRTY==0.
     *    - All 4 water sub-passes emit exact stock 1X LINEAR/TRI & 0.0f global LOD bias (with Stage 0
     *      preserving stock -0.5f shader+0xE0 ripple bias in sub-pass 3 and Stage 3 reflection cube at 0.0f).
     *    - Pure leakage sub-pass (zero SetTSS inside water) still flushes stock HW via entry TFL_DIRTY|=0x10.
     *    - Subsequent non-water draw (zero SetTSS) restores full GL_TFILT AF/LOD bias via exit TFL_DIRTY|=0x10. */
    {
        static const u32 k_modes[5] = { 0u, 1u, 3u, 4u, 7u };
        u32 mi, p;
        int dummy_group = 0x1449;
        for (mi = 0u; mi < 5u; mi++) {
            u32 mode = k_modes[mi];
            u32 rb = (u32)tfl_res_bucket(mode);
            g_res_cur = mode;
            for (r = 0u; r < TFL_RUNG_COUNT; r++) {
                u32 tier = (u32)(g_tfl_rungs[r].bias_idx & 3u);
                u32 want_min = (g_tfl_rungs[r].s0 > 1u) ? 3u : 2u;
                u32 want_an  = (u32)g_tfl_rungs[r].s0;
                float want_b0 = bits_to_f32(g_tfl_bias[rb][TFL_CLS_BASE][tier]);
                float want_b1 = bits_to_f32(g_tfl_detail_target[rb][tier]);

                /* Reset CPU shadow to stock and simulate a prior diffuse/BSP draw under rung r */
                for (s = 0u; s < 4u; s++) {
                    memcpy(fake_tex_buf[s], mip4, sizeof mip4);
                    fake_bound[s] = 1u;
                    fake_tss[s][13] = 2u; fake_tss[s][14] = 2u; fake_tss[s][15] = 2u;
                    fake_tss[s][16] = 0u; fake_tss[s][18] = 1u;
                }
                fake_dev_lodbias = 0u; fake_atest = 0u;
                tfl_sync_rung((u8)r);
                fake_dirty = 0x10u;
                sim_d3d_flush_dirty_state();
                eq("pre_water_dirty_clr", fake_dirty & 0x10u, 0u);
                eq("pre_water_hw_min0", hw_min[0], want_min);
                eq("pre_water_hw_an0",  hw_aniso[0], want_an);
                eq("pre_water_hw_b0",   fabsf(hw_bias[0] - want_b0) == 0.0f ? 1u : 0u, 1u);
                eq("pre_water_hw_b1",   fabsf(hw_bias[1] - want_b1) == 0.0f ? 1u : 0u, 1u);

                /* Pure leakage check: water draws without any SetTSS (relies strictly on entry TFL_DIRTY|=0x10),
                 * and leaves fake_dirty==0 at callback return so next non-water draw relies strictly on exit TFL_DIRTY|=0x10. */
                fake_water_mode = 1u;
                fake_water_arg = NULL;
                tfl_water_draw(&dummy_group);
                eq("leak_arg_fwd", fake_water_arg == &dummy_group ? 1u : 0u, 1u);
                eq("leak_exit_dirty", fake_dirty & 0x10u, g_tfl_eff ? 0x10u : 0u);
                for (s = 0u; s < 4u; s++) {
                    eq("leak_hw_min",   water_pass_hw_min[0][s],   2u);
                    eq("leak_hw_mip",   water_pass_hw_mip[0][s],   2u);
                    eq("leak_hw_aniso", water_pass_hw_aniso[0][s], 1u);
                    eq("leak_hw_bias0", fabsf(water_pass_hw_bias[0][s]) == 0.0f ? 1u : 0u, 1u);
                }
                /* Subsequent non-water draw with ZERO SetTSS (proves exit TFL_DIRTY|=0x10 re-arms GL_TFILT) */
                sim_d3d_flush_dirty_state();
                eq("leak_post_hw_min0", hw_min[0], want_min);
                eq("leak_post_hw_an0",  hw_aniso[0], want_an);
                eq("leak_post_hw_b0",   fabsf(hw_bias[0] - want_b0) == 0.0f ? 1u : 0u, 1u);
                eq("leak_post_hw_b1",   fabsf(hw_bias[1] - want_b1) == 0.0f ? 1u : 0u, 1u);

                /* Full 4-sub-pass water_draw simulation */
                fake_water_mode = 0u;
                fake_dirty = 0x10u;
                sim_d3d_flush_dirty_state(); /* re-load prior diffuse GL_TFILT into NV2A HW */
                tfl_water_draw(&dummy_group);
                for (p = 0u; p < 4u; p++) {
                    for (s = 0u; s < 4u; s++) {
                        float exp_b = (p == 3u && s == 0u) ? -0.5f : 0.0f;
                        eq("wat_hw_min",   water_pass_hw_min[p][s],   2u);
                        eq("wat_hw_mip",   water_pass_hw_mip[p][s],   2u);
                        eq("wat_hw_aniso", water_pass_hw_aniso[p][s], 1u);
                        eq("wat_hw_bias",  fabsf(water_pass_hw_bias[p][s] - exp_b) == 0.0f ? 1u : 0u, 1u);
                    }
                }

                /* Subsequent non-water diffuse/BSP draw (NO SetTSS -> relies on exit TFL_DIRTY|=0x10) */
                memcpy(fake_tex_buf[0], mip4, sizeof mip4);
                memcpy(fake_tex_buf[1], mip4, sizeof mip4);
                fake_tss[0][16] = 0u;
                sim_d3d_flush_dirty_state();
                eq("post_water_hw_min0", hw_min[0], want_min);
                eq("post_water_hw_an0",  hw_aniso[0], want_an);
                eq("post_water_hw_b0",   fabsf(hw_bias[0] - want_b0) == 0.0f ? 1u : 0u, 1u);
                eq("post_water_hw_b1",   fabsf(hw_bias[1] - want_b1) == 0.0f ? 1u : 0u, 1u);
            }
        }
        /* 7b. Stock bypass (720P Rung 3, g_tfl_eff == 0): tfl_water_draw does not dirty TFL_DIRTY */
        g_res_cur = 3u;
        tfl_sync_rung(TFL_RUNG_STOCK);
        eq("wat_bypass_eff0", g_tfl_eff, 0u);
        fake_dirty = 0u;
        fake_water_mode = 2u;
        fake_water_calls = 0u;
        tfl_water_draw(&dummy_group);
        eq("wat_bypass_called", fake_water_calls, 1u);
        eq("wat_bypass_no_dirty", fake_dirty, 0u);
    }

    if (fails) return 1;
    printf("OK tex_filter_hosttest\n");
    return 0;
}
`

func TestTexFilterContract(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "tex_filter_driver.c")
	if err := os.WriteFile(src, []byte(texFilterDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "tex_filter_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		cmd := exec.Command(cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wconversion", "-I"+filepath.Join("..", "..", "src"), src, "-o", exe)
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
		t.Fatalf("failed to compile real src/gpu_rs.c driver:\n%s", tried.String())
	}
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", built, err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "OK tex_filter_hosttest" {
		t.Fatalf("output = %q, want %q", got, "OK tex_filter_hosttest")
	}
}
