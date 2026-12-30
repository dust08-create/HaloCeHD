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

func extractLateSkyBlock(t *testing.T, rel, beginMarker, endMarker string) string {
	t.Helper()
	b, err := os.ReadFile(filepath.Join("..", "..", rel))
	if err != nil {
		t.Fatalf("read %s: %v", rel, err)
	}
	s := string(b)
	i := strings.Index(s, beginMarker)
	j := strings.Index(s, endMarker)
	if i < 0 || j < 0 || j <= i {
		t.Fatalf("%s missing markers %q .. %q", rel, beginMarker, endMarker)
	}
	return s[i : j+len(endMarker)]
}

const lateSkyMarkerDriverTemplate = `
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int16_t  s16;
typedef int32_t  s32;
typedef uint64_t u64;

#define H7_GM_HOSTTEST 1
#define GM_ATTR
#define PF_CO
#define PQ_GPU_MIRR 0u
#define PQ_SHD_GPU  1u

static u32 host_tsc;
static u32 host_ptimer;
static u8  host_in_draw;

static inline u32 pf_now(void) { return host_tsc; }
static inline u32 pf_sub_u32(u32 a, u32 b) { return a > b ? a - b : 0u; }

static u32 gspan_cull_t0, gspan_cull_t1, gspan_cull_us;
static u32 pf_us[4], pf_ps[4], pf_pn[4], pf_r3_last[4];
static void pf_r3_push(u32 q, u32 us) { if (q < 4u) pf_r3_last[q] = us; }

/* Real production pf_gpu_busy() block from src/pf.c */
%PF_GPU_BUSY_BLOCK%

#define GM_PTIMER (host_ptimer)
#define GM_IN_DRAW(c) ((void)(c), host_in_draw != 0u)

/* Real production src/gpu_markers.c */
#include "gpu_markers.c"

/* Simulated NV2A report slot table (0x400..0x7FF) */
#define SIM_SLOTS 0x800u
static u32 sim_slot_ts[SIM_SLOTS];
static u8  sim_slot_valid[SIM_SLOTS];
static u32 sim_cur_gpu_ns;
static u32 sim_stamp_calls;

static void sim_end_begin_vis(u32 slot)
{
    if (slot < SIM_SLOTS) {
        sim_slot_ts[slot] = sim_cur_gpu_ns;
        sim_slot_valid[slot] = 1u;
    }
    sim_stamp_calls++;
}

static u32 sim_gown_stamp(u32 slot, u32 r)
{
    (void)r;
    sim_end_begin_vis(slot);
    return 1u;
}

static void sim_kickoff(void) {}
static void sim_ld_frame(void) {}

static u32 sim_get_vis_res(u32 slot, u32 *cnt, u32 *ts)
{
    if (slot >= SIM_SLOTS || !sim_slot_valid[slot]) return 1u;
    if (cnt) *cnt = 1u;
    if (ts) { ts[0] = sim_slot_ts[slot]; ts[1] = 0u; }
    return 0u;
}

static void sim_pf_gpu_busy(void) { (void)pf_gpu_busy(); }

/* Fixture state wired into struct gm_ctx */
static u8  f_set_pstats, f_g_gmark, f_g_gm_cheap, f_g_gm_kick;
static u8  f_g_ovl_iss[3], f_g_hy_iss[3], f_hy_open, f_g_pp_iss[3], f_g_lm_iss[3];
static u32 f_hy_c0, f_hy_w0, f_g_lm_tsc[3], f_g_hy_ts0[2], f_g_hy_te, f_g_lm_ts;
static u32 f_gm_sets[8], f_g_gm_sel, f_g_gm_set, f_g_gm_mask[3];
static u32 f_gt_issued, f_gt_ts[2], f_gt_cnt, f_gt_tpu, f_g_wait_run;
static u32 f_g_gt_frames, f_g_gt_prev, f_g_gt_cprev, f_g_gcal, f_gcal_c, f_gcal_g;
static u32 f_g_gm_t0, f_g_gm_cyc, f_g_gm_tsc[3 * 26], f_g_gm_wts[3 * 26];
static u32 f_gt_tsa[26], f_gt_tsc[26], f_gt_wts[26];
static u32 f_g_tsc_per_us, f_g_xs_upsc, f_g_xs_cull, f_g_lm_us, f_g_gpu_fr_us;
static u32 f_dummy_u32;
static u32 f_pf_u_mk, f_pf_u_upsc, f_pf_s_ovlg, f_pf_p_ovlg, f_pf_s_span;
static u32 f_pf_s_busy, f_pf_p_busy, f_pf_s_per, f_pf_p_per;
static u32 f_pf_gph_us[30], f_pf_gph_cpu[30];
static u32 f_gown_ck[16];

static struct gm_ctx ctx;

static void reset_env(void)
{
    memset(sim_slot_ts, 0, sizeof sim_slot_ts);
    memset(sim_slot_valid, 0, sizeof sim_slot_valid);
    memset(f_g_ovl_iss, 0, sizeof f_g_ovl_iss);
    memset(f_g_hy_iss, 0, sizeof f_g_hy_iss);
    memset(f_g_pp_iss, 0, sizeof f_g_pp_iss);
    memset(f_g_lm_iss, 0, sizeof f_g_lm_iss);
    memset(f_g_gm_mask, 0, sizeof f_g_gm_mask);
    memset(f_g_gm_tsc, 0, sizeof f_g_gm_tsc);
    memset(f_g_gm_wts, 0, sizeof f_g_gm_wts);
    memset(f_gt_tsa, 0, sizeof f_gt_tsa);
    memset(f_gt_tsc, 0, sizeof f_gt_tsc);
    memset(f_gt_wts, 0, sizeof f_gt_wts);
    memset(f_pf_gph_us, 0, sizeof f_pf_gph_us);
    memset(f_pf_gph_cpu, 0, sizeof f_pf_gph_cpu);
    memset(pf_ph, 0, sizeof pf_ph);
    memset(f_gown_ck, 0, sizeof f_gown_ck);
    memset(gm_wb0_iss, 0, sizeof gm_wb0_iss);
    memset(gm_wb_cnt, 0, sizeof gm_wb_cnt);
    memset(gm_fl0_iss, 0, sizeof gm_fl0_iss);
    memset(gm_lsky_iss, 0, sizeof gm_lsky_iss);
    memset(gm_osh_iss, 0, sizeof gm_osh_iss);
    memset(gm_geaa_iss, 0, sizeof gm_geaa_iss);
    memset(gm_wb_pt, 0, sizeof gm_wb_pt);
    memset(gm_lsky_tsc, 0, sizeof gm_lsky_tsc);
    memset(gm_lsky_wts, 0, sizeof gm_lsky_wts);
    memset(gm_osh_tsc, 0, sizeof gm_osh_tsc);
    memset(gm_osh_wts, 0, sizeof gm_osh_wts);
    memset(gm_geaa_tsc, 0, sizeof gm_geaa_tsc);
    memset(gm_geaa_wts, 0, sizeof gm_geaa_wts);
    memset(pf_us, 0, sizeof pf_us);
    memset(pf_ps, 0, sizeof pf_ps);
    memset(pf_pn, 0, sizeof pf_pn);
    memset(pf_r3_last, 0, sizeof pf_r3_last);
    gm_prev_pp_ts = 0u;

    host_tsc = 1000000u;
    host_ptimer = 1000000u;
    host_in_draw = 0u;
    sim_cur_gpu_ns = 1000000u;
    sim_stamp_calls = 0u;

    f_set_pstats = 1u;
    f_g_gmark = 1u;
    f_g_gm_cheap = 0u;
    f_g_gm_kick = 0u;
    f_gm_sets[0] = (1u << 26) - 1u;
    f_g_gm_sel = 0u;
    f_g_gm_set = 0u;
    f_g_wait_run = 0u;
    f_g_gt_frames = 0u;
    f_g_gt_prev = 0u;
    f_g_gt_cprev = 0u;
    f_g_gcal = 1024u; /* 1:1 calibrated GPU ns -> us */
    f_gcal_c = f_gcal_g = 0u;
    f_g_tsc_per_us = 1000u; /* 1000 cycles = 1 us for exact arithmetic */
    f_g_xs_upsc = f_g_xs_cull = f_g_lm_us = f_g_gpu_fr_us = 0u;

    pf_hy_us = pf_pp_us = pf_ovl_us = 0u;
    pf_lm_ok = pf_lm_g = pf_lm_c = 0u;
    pf_lsky_ok = pf_lsky_g = pf_lsky_c = 0u;
    pf_osh_ok = pf_osh_g = pf_osh_c = 0u;
    pf_geaa_ok = pf_geaa0_g = pf_geaa0_c = pf_geaa1_g = pf_geaa1_c = 0u;
    pf_gpu_meas = 1u;
    pf_gpu_busy_last = pf_gpu_span_last = 0u;
    gspan_cull_t0 = gspan_cull_t1 = gspan_cull_us = 0u;
    pf_prewin_us = pf_flip_us = pf_inter_us = 0u;

    memset(&ctx, 0, sizeof ctx);
    ctx.gm_n = 26u;
    ctx.gm_ph = 25u;
    ctx.gm_slot0 = 0x400u;
    ctx.ovl_slot0 = 0x700u;
    ctx.hy_slot0 = 0x710u;
    ctx.pp_slot0 = 0x720u;
    ctx.lm_slot0 = 0x44Eu;
    ctx.gm_wb = 0u;
    ctx.gm_sky = 1u;
    ctx.gm_lgt = 6u;
    ctx.gm_scopea = 23u;
    ctx.gm_scopeb = 24u;
    ctx.gm_present = 25u;
    ctx.gor_mark = 1u;

    ctx.set_pstats = &f_set_pstats;
    ctx.g_gmark = &f_g_gmark;
    ctx.g_gm_cheap = &f_g_gm_cheap;
    ctx.g_gm_kick = &f_g_gm_kick;
    ctx.g_ovl_iss = f_g_ovl_iss;
    ctx.g_hy_iss = f_g_hy_iss;
    ctx.hy_open = &f_hy_open;
    ctx.g_pp_iss = f_g_pp_iss;
    ctx.g_lm_iss = f_g_lm_iss;
    ctx.hy_c0 = &f_hy_c0;
    ctx.hy_w0 = &f_hy_w0;
    ctx.g_lm_tsc = f_g_lm_tsc;
    ctx.g_hy_ts0 = f_g_hy_ts0;
    ctx.g_hy_te = &f_g_hy_te;
    ctx.g_lm_ts = &f_g_lm_ts;
    ctx.gm_sets = f_gm_sets;
    ctx.g_gm_sel = &f_g_gm_sel;
    ctx.g_gm_set = &f_g_gm_set;
    ctx.g_gm_mask = f_g_gm_mask;
    ctx.gt_issued = &f_gt_issued;
    ctx.gt_ts = f_gt_ts;
    ctx.gt_cnt = &f_gt_cnt;
    ctx.gt_tpu = &f_gt_tpu;
    ctx.g_wait_run = &f_g_wait_run;
    ctx.g_gt_frames = &f_g_gt_frames;
    ctx.g_gt_prev = &f_g_gt_prev;
    ctx.g_gt_cprev = &f_g_gt_cprev;
    ctx.g_gcal = &f_g_gcal;
    ctx.gcal_c = &f_gcal_c;
    ctx.gcal_g = &f_gcal_g;
    ctx.g_gm_t0 = &f_g_gm_t0;
    ctx.g_gm_cyc = &f_g_gm_cyc;
    ctx.g_gm_tsc = f_g_gm_tsc;
    ctx.g_gm_wts = f_g_gm_wts;
    ctx.gt_tsa = f_gt_tsa;
    ctx.gt_tsc = f_gt_tsc;
    ctx.gt_wts = f_gt_wts;
    ctx.g_tsc_per_us = &f_g_tsc_per_us;
    ctx.g_xs_upsc = &f_g_xs_upsc;
    ctx.g_xs_cull = &f_g_xs_cull;
    ctx.g_lm_us = &f_g_lm_us;
    ctx.g_gpu_fr_us = &f_g_gpu_fr_us;
    ctx.g_clr_n = &f_dummy_u32;
    ctx.g_clr_skip = &f_dummy_u32;
    ctx.g_clr_last_n = &f_dummy_u32;
    ctx.g_clr_last_s = &f_dummy_u32;
    ctx.g_lsc_sc = &f_dummy_u32;
    ctx.g_lsc_cov = &f_dummy_u32;
    ctx.g_lsc_calls = &f_dummy_u32;
    ctx.g_lsc_cone = &f_dummy_u32;
    ctx.g_lsc_last_n = &f_dummy_u32;
    ctx.g_lsc_last_c = &f_dummy_u32;
    ctx.g_lsc_last_k = &f_dummy_u32;
    ctx.g_lgt_tn = &f_dummy_u32;
    ctx.g_lgt_tc = &f_dummy_u32;
    ctx.g_lgt_skipd = &f_dummy_u32;
    ctx.g_lgt_tcyc = &f_dummy_u32;
    ctx.g_lgt_multi = &f_dummy_u32;
    ctx.g_lgt_near = &f_dummy_u32;
    ctx.g_lgt_last_t = &f_dummy_u32;
    ctx.g_lgt_last_k = &f_dummy_u32;
    ctx.g_lgt_last_us = &f_dummy_u32;
    ctx.g_lgt_last_m = &f_dummy_u32;
    ctx.g_lgt_last_n = &f_dummy_u32;
    ctx.pf_u_mk = &f_pf_u_mk;
    ctx.pf_u_upsc = &f_pf_u_upsc;
    ctx.pf_s_ovlg = &f_pf_s_ovlg;
    ctx.pf_p_ovlg = &f_pf_p_ovlg;
    ctx.pf_s_span = &f_pf_s_span;
    ctx.pf_s_busy = &f_pf_s_busy;
    ctx.pf_p_busy = &f_pf_p_busy;
    ctx.pf_s_per = &f_pf_s_per;
    ctx.pf_p_per = &f_pf_p_per;
    ctx.pf_gph_us = f_pf_gph_us;
    ctx.pf_gph_cpu = f_pf_gph_cpu;
    ctx.pf_ovl_us = &pf_ovl_us;
    ctx.pf_hy_us = &pf_hy_us;
    ctx.pf_pp_us = &pf_pp_us;
    ctx.pf_lm_ok = &pf_lm_ok;
    ctx.pf_lm_g = &pf_lm_g;
    ctx.pf_lm_c = &pf_lm_c;
    ctx.pf_ph = pf_ph;
    ctx.pf_gm_g = pf_gm_g;
    ctx.pf_gm_c = pf_gm_c;
    ctx.pf_gpu_busy_last = &pf_gpu_busy_last;
    ctx.pf_gpu_span_last = &pf_gpu_span_last;
    ctx.pf_gpu_meas = &pf_gpu_meas;
    ctx.gown_ck = f_gown_ck;

    ctx.end_begin_vis = sim_end_begin_vis;
    ctx.gown_stamp = sim_gown_stamp;
    ctx.kickoff = sim_kickoff;
    ctx.ld_frame = sim_ld_frame;
    ctx.get_vis_res = sim_get_vis_res;
    ctx.pf_gpu_busy = sim_pf_gpu_busy;
}

static void advance(u32 gpu_us, u32 cpu_us, u32 wait_us)
{
    sim_cur_gpu_ns += gpu_us * 1000u;
    host_tsc += cpu_us * 1000u;
    f_g_wait_run += wait_us * 1000u;
}

/* Rotate triple-buffered sets twice so set 0 is read back by gpu_frame_c */
static void readback_set0(void)
{
    f_g_gm_set = 2u; /* gpu_frame_c increments set = (2+1)%3 = 0 */
    gpu_frame_c(&ctx);
}

static int fails;
static void check_eq(const char *name, u32 got, u32 want)
{
    if (got != want) {
        printf("FAIL %s: got=%u want=%u\n", name, got, want);
        fails++;
    }
}

/* Emit a full gameplay frame into set 0 */
static void emit_frame_osh(u32 do_lsky, u32 do_osh, u32 early_sky_g, u32 bsp1_g, u32 lsky_g, u32 flr_g, u32 osh_g,
                           u32 bsp1_c, u32 lsky_c, u32 flr_c, u32 osh_c, u32 lag_us)
{
    u32 m;
    host_ptimer = sim_cur_gpu_ns - lag_us * 1000u;
    gpu_mark_c(&ctx, 0u); /* GM_WB (CLR) */
    advance(300u, 100u, 0u);
    gpu_mark_c(&ctx, 1u); /* GM_SKY (Phase 1 defer) */
    advance(early_sky_g, 80u, 0u);
    gpu_mark_c(&ctx, 2u); /* GM_PREP */
    advance(100u, 100u, 0u);
    gpu_mark_c(&ctx, 3u); /* GM_OBJ */
    advance(2000u, 400u, 0u);
    gpu_mark_c(&ctx, 4u); /* GM_BSP1 */
    advance(bsp1_g, bsp1_c, 0u);
    if (do_lsky) {
        lsky_gmark_now();
        advance(lsky_g, lsky_c, 0u);
    }
    gpu_mark_c(&ctx, 5u); /* GM_FLR (0x060560 flares only) */
    advance(flr_g, flr_c, 0u);
    if (do_osh) {
        osh_gmark_now();
        advance(osh_g, osh_c, 0u);
    }
    gpu_mark_c(&ctx, 6u); /* GM_LGT */
    advance(500u, 200u, 0u);
    for (m = 7u; m <= 24u; m++) {
        gpu_mark_c(&ctx, m);
        advance(100u, 50u, 0u);
    }
    gpu_mark_c(&ctx, 25u); /* GM_PRESENT */
}

static void emit_frame(u32 do_lsky, u32 early_sky_g, u32 bsp1_g, u32 lsky_g, u32 flr_g,
                       u32 bsp1_c, u32 lsky_c, u32 flr_c, u32 lag_us)
{
    emit_frame_osh(do_lsky, 0u, early_sky_g, bsp1_g, lsky_g, flr_g, 0u, bsp1_c, lsky_c, flr_c, 0u, lag_us);
}

int main(void)
{
    /* Test 1: Pure skybox frame with deferred late skybox ON (12.0 ms sky, 0.15 ms flares) */
    reset_env();
    emit_frame(1u, 200u, 1500u, 12000u, 150u, 300u, 250u, 60u, 5000u);
    readback_set0();

    check_eq("t1_sky_gpu",  f_pf_gph_us[1], 12200u);
    check_eq("t1_pf_sky",   pf_ph[1],       12200u);
    check_eq("t1_bsp1_gpu", f_pf_gph_us[4], 1500u);
    check_eq("t1_pf_bsp1",  pf_ph[4],       1500u);
    check_eq("t1_flr_gpu",  f_pf_gph_us[5], 150u);
    check_eq("t1_pf_flr",   pf_ph[5],       150u);
    check_eq("t1_sky_cpu",  f_pf_gph_cpu[1], 80u + 250u);
    check_eq("t1_bsp1_cpu", f_pf_gph_cpu[4], 300u);
    check_eq("t1_flr_cpu",  f_pf_gph_cpu[5], 60u);
    check_eq("t1_busy_eq_span", pf_gpu_busy_last, pf_gi_span);
    check_eq("t1_zero_starve",  pf_gi_starve, 0u);
    check_eq("t1_zero_pace",    pf_gi_pace, 0u);
    check_eq("t1_lsky_ok",      pf_lsky_ok, 1u);

    /* Test 2: Late skybox OFF (indoor / mirror / A/B toggle OFF) */
    reset_env();
    emit_frame(0u, 8000u, 1500u, 0u, 200u, 300u, 0u, 60u, 5000u);
    readback_set0();

    check_eq("t2_sky_gpu",  f_pf_gph_us[1], 8000u);
    check_eq("t2_bsp1_gpu", f_pf_gph_us[4], 1500u);
    check_eq("t2_flr_gpu",  f_pf_gph_us[5], 200u);
    check_eq("t2_lsky_ok",  pf_lsky_ok, 0u);
    check_eq("t2_busy_eq_span", pf_gpu_busy_last, pf_gi_span);

    /* Test 3: Multi-window frame (Window 0 draws late sky; Window 1 is indoor, no late sky).
     * GM_WB of Window 1 must clear gm_lsky_iss[set] so Window 0's stamp never leaks into Window 1. */
    reset_env();
    emit_frame(1u, 200u, 1500u, 12000u, 150u, 300u, 250u, 60u, 5000u);
    /* Window 1 in the same set 0 without late sky */
    emit_frame(0u, 500u, 1800u, 0u, 120u, 350u, 0u, 50u, 5000u);
    readback_set0();

    check_eq("t3_lsky_cleared", pf_lsky_ok, 0u);
    check_eq("t3_sky_gpu",  f_pf_gph_us[1], 500u);
    check_eq("t3_bsp1_gpu", f_pf_gph_us[4], 1800u);
    check_eq("t3_flr_gpu",  f_pf_gph_us[5], 120u);

    /* Test 4: Preempted gspan_cull overlapping BOTH BSP1 (last 400 us) and late sky (first 600 us).
     * Zero double-subtraction, exact conservation. */
    reset_env();
    {
        u32 cull_start_ns, cull_end_ns, m;
        host_ptimer = sim_cur_gpu_ns - 5000000u;
        gpu_mark_c(&ctx, 0u); advance(300u, 100u, 0u);
        gpu_mark_c(&ctx, 1u); advance(200u, 80u, 0u);
        gpu_mark_c(&ctx, 2u); advance(100u, 100u, 0u);
        gpu_mark_c(&ctx, 3u); advance(2000u, 400u, 0u);
        gpu_mark_c(&ctx, 4u); /* GM_BSP1 */
        advance(1100u, 200u, 0u);
        cull_start_ns = sim_cur_gpu_ns;
        advance(400u, 100u, 0u);
        lsky_gmark_now();
        advance(600u, 50u, 0u);
        cull_end_ns = sim_cur_gpu_ns;
        advance(11400u, 200u, 0u);
        gpu_mark_c(&ctx, 5u); /* GM_FLR */
        advance(150u, 60u, 0u);
        gpu_mark_c(&ctx, 6u); advance(500u, 200u, 0u);
        for (m = 7u; m <= 24u; m++) { gpu_mark_c(&ctx, m); advance(100u, 50u, 0u); }
        gpu_mark_c(&ctx, 25u);

        gspan_cull_t0 = cull_start_ns;
        gspan_cull_t1 = cull_end_ns;
        gspan_cull_us = 1000u;
    }
    readback_set0();
    check_eq("t4_bsp1_net_cull", f_pf_gph_us[4], 1100u);  /* 1500 - 400 */
    check_eq("t4_sky_net_cull",  f_pf_gph_us[1], 11600u); /* 200 + (12000 - 600) */
    check_eq("t4_flr_unchanged", f_pf_gph_us[5], 150u);

    /* Test 5: 32-bit NV2A timer wrap across 0xFFFFFFFF -> 0x00000000 inside [GM_BSP1 .. lsky .. GM_FLR] */
    reset_env();
    sim_cur_gpu_ns = 0xFFFF0000u; /* wraps during GM_OBJ / GM_BSP1 / lsky */
    emit_frame(1u, 200u, 1500u, 12000u, 150u, 300u, 250u, 60u, 5000u);
    readback_set0();
    check_eq("t5_wrap_sky",  f_pf_gph_us[1], 12200u);
    check_eq("t5_wrap_bsp1", f_pf_gph_us[4], 1500u);
    check_eq("t5_wrap_flr",  f_pf_gph_us[5], 150u);

    /* Test 6: Caught-up GPU (lag=0) with CPU stall during late skybox submission.
     * Starve must attribute to PF_GM_SKY_ (SKY, marker 1), NEVER PF_GM_FLR_ (FLR, marker 5),
     * and busy + starve + pace must equal pf_gi_span identically. */
    reset_env();
    {
        u32 m;
        host_ptimer = sim_cur_gpu_ns; /* lag = 0 */
        gpu_mark_c(&ctx, 0u); advance(300u, 300u, 0u);
        gpu_mark_c(&ctx, 1u); advance(200u, 200u, 0u);
        gpu_mark_c(&ctx, 2u); advance(100u, 100u, 0u);
        gpu_mark_c(&ctx, 3u); advance(1000u, 1000u, 0u);
        gpu_mark_c(&ctx, 4u); advance(1000u, 1000u, 0u);
        lsky_gmark_now();
        /* Big 3000 us CPU stall while GPU sits idle waiting for late skybox draws */
        advance(3000u, 3000u, 0u);
        gpu_mark_c(&ctx, 5u); advance(200u, 100u, 0u);
        gpu_mark_c(&ctx, 6u); advance(200u, 100u, 0u);
        for (m = 7u; m <= 24u; m++) { gpu_mark_c(&ctx, m); advance(100u, 50u, 0u); }
        gpu_mark_c(&ctx, 25u);
    }
    readback_set0();
    check_eq("t6_starve_wk_sky", pf_gi_wk, PF_GM_SKY_);
    check_eq("t6_busy_plus_starve_eq_span", pf_gpu_busy_last + pf_gi_starve + pf_gi_pace, pf_gi_span);

    /* Test 7: Corrupt/out-of-order lsky timestamp fails closed without underflow */
    reset_env();
    emit_frame(1u, 200u, 1500u, 12000u, 150u, 300u, 250u, 60u, 5000u);
    /* Corrupt GM_LSKY_SLOT0 timestamp to before GM_BSP1 */
    sim_slot_ts[GM_LSKY_SLOT0 + 0u] = sim_slot_ts[0x400u + 4u] - 500000u;
    readback_set0();
    check_eq("t7_fail_closed_lsky_ok", pf_lsky_ok, 0u);
    check_eq("t7_fail_closed_flr",     f_pf_gph_us[5], 150u);
    check_eq("t7_fail_closed_bsp1",    f_pf_gph_us[4], 13500u);
    check_eq("t7_fail_closed_sky",     f_pf_gph_us[1], 200u);

    /* Test 8: #1455 object shadows (0x5B710, [0x1F869C]==1) split cleanly out of GM_FLR -> SHD (slot 28 + PQ_SHD_GPU).
     * Verify pure FLR (80 us), pure SHD (2400 us), late sky -> SKY (12200 us), and watertight sum == pf_gi_span. */
    reset_env();
    emit_frame_osh(1u, 1u, 200u, 1500u, 12000u, 80u, 2400u, 300u, 250u, 40u, 320u, 5000u);
    readback_set0();
    {
        u32 i, sum_g = f_pf_gph_us[GM_OSH_GPH_IDX];
        for (i = 0u; i < 25u; i++) sum_g += f_pf_gph_us[i];
        check_eq("t8_sky_gpu",   f_pf_gph_us[1], 12200u);
        check_eq("t8_bsp1_gpu",  f_pf_gph_us[4], 1500u);
        check_eq("t8_flr_pure",  f_pf_gph_us[5], 80u);
        check_eq("t8_pf_flr",    pf_ph[5],       80u);
        check_eq("t8_shd_gph",   f_pf_gph_us[GM_OSH_GPH_IDX], 2400u);
        check_eq("t8_shd_cpu",   f_pf_gph_cpu[GM_OSH_GPH_IDX], 320u);
        check_eq("t8_flr_cpu",   f_pf_gph_cpu[5], 40u);
        check_eq("t8_shd_pq_us", pf_us[PQ_SHD_GPU], 2400u);
        check_eq("t8_shd_pq_ps", pf_ps[PQ_SHD_GPU], 2400u);
        check_eq("t8_shd_pq_pn", pf_pn[PQ_SHD_GPU], 1u);
        check_eq("t8_osh_ok",    pf_osh_ok, 1u);
        check_eq("t8_watertight", sum_g, pf_gi_span);
        check_eq("t8_busy_eq_span", pf_gpu_busy_last, pf_gi_span);
    }

    /* Test 9: Conditional skip ([0x1F869C]==0, no osh_gmark_now): SHD == 0, PQ_SHD_GPU still books 0 sample, FLR pure */
    reset_env();
    emit_frame_osh(1u, 0u, 200u, 1500u, 12000u, 90u, 0u, 300u, 250u, 45u, 0u, 5000u);
    readback_set0();
    check_eq("t9_osh_skip_ok",  pf_osh_ok, 0u);
    check_eq("t9_osh_skip_gph", f_pf_gph_us[GM_OSH_GPH_IDX], 0u);
    check_eq("t9_osh_skip_pq",  pf_us[PQ_SHD_GPU], 0u);
    check_eq("t9_osh_skip_pn",  pf_pn[PQ_SHD_GPU], 1u);
    check_eq("t9_flr_pure",     f_pf_gph_us[5], 90u);

    /* Test 10: Multi-window frame: Window 0 has object shadows, Window 1 skips shadows -> GM_WB clears gm_osh_iss */
    reset_env();
    emit_frame_osh(1u, 1u, 200u, 1500u, 12000u, 80u, 2400u, 300u, 250u, 40u, 320u, 5000u);
    emit_frame_osh(0u, 0u, 500u, 1800u, 0u, 70u, 0u, 350u, 0u, 35u, 0u, 5000u);
    readback_set0();
    check_eq("t10_osh_cleared", pf_osh_ok, 0u);
    check_eq("t10_shd_zero",    f_pf_gph_us[GM_OSH_GPH_IDX], 0u);
    check_eq("t10_flr_win1",    f_pf_gph_us[5], 70u);

    /* Test 11: Starve during 0x5B710 object shadows attributes pf_gi_wk == 28 (SHD), busy+starve+pace == span */
    reset_env();
    {
        u32 m;
        host_ptimer = sim_cur_gpu_ns; /* lag = 0 */
        gpu_mark_c(&ctx, 0u); advance(300u, 300u, 0u);
        gpu_mark_c(&ctx, 1u); advance(200u, 200u, 0u);
        gpu_mark_c(&ctx, 2u); advance(100u, 100u, 0u);
        gpu_mark_c(&ctx, 3u); advance(500u, 500u, 0u);
        gpu_mark_c(&ctx, 4u); advance(500u, 500u, 0u);
        gpu_mark_c(&ctx, 5u); advance(100u, 100u, 0u);
        osh_gmark_now();
        advance(4000u, 4000u, 0u); /* CPU stall submitting object shadows */
        gpu_mark_c(&ctx, 6u); advance(200u, 100u, 0u);
        for (m = 7u; m <= 24u; m++) { gpu_mark_c(&ctx, m); advance(100u, 50u, 0u); }
        gpu_mark_c(&ctx, 25u);
    }
    readback_set0();
    check_eq("t11_starve_wk_shd", pf_gi_wk, 28u);
    check_eq("t11_busy_plus_starve_eq_span", pf_gpu_busy_last + pf_gi_starve + pf_gi_pace, pf_gi_span);

    /* Test 12: #1455 GEAA split out of GM_POST (SUN): occluded sun = 0 us, GEAA = 1900 us, SCOPE = 200 us, HUD = 400 us,
     * with BOTH OSH (2400 us) and GEAA (1900 us) active simultaneously -> watertight sum == pf_gi_span == busy. */
    reset_env();
    {
        u32 m, i, sum_g;
        host_ptimer = sim_cur_gpu_ns - 5000000u;
        gpu_mark_c(&ctx, 0u); advance(300u, 100u, 0u);
        gpu_mark_c(&ctx, 1u); advance(200u, 80u, 0u);
        gpu_mark_c(&ctx, 2u); advance(100u, 100u, 0u);
        gpu_mark_c(&ctx, 3u); advance(2000u, 400u, 0u);
        gpu_mark_c(&ctx, 4u); advance(1500u, 300u, 0u);
        lsky_gmark_now(); advance(4000u, 200u, 0u);
        gpu_mark_c(&ctx, 5u); advance(80u, 40u, 0u);
        osh_gmark_now(); advance(2400u, 320u, 0u);
        gpu_mark_c(&ctx, 6u); advance(500u, 200u, 0u);
        for (m = 7u; m <= 21u; m++) { gpu_mark_c(&ctx, m); advance(100u, 50u, 0u); }
        gpu_mark_c(&ctx, 22u); /* GM_POST (SUN occluded = 0 us) */
        advance(0u, 20u, 0u);
        geaa_gmark_now(0u);
        advance(1900u, 350u, 0u); /* seam_post GEAA */
        geaa_gmark_now(1u);
        advance(0u, 30u, 0u); /* interface_draw CPU-only pre-scope */
        gpu_mark_c(&ctx, 23u); /* GM_SCOPEA */
        advance(200u, 40u, 0u);
        gpu_mark_c(&ctx, 24u); /* GM_SCOPEB -> HUD */
        advance(400u, 100u, 0u);
        gpu_mark_c(&ctx, 25u); /* GM_PRESENT */
        readback_set0();

        sum_g = f_pf_gph_us[GM_OSH_GPH_IDX] + f_pf_gph_us[GM_GEAA_GPH_IDX];
        for (i = 0u; i < 25u; i++) sum_g += f_pf_gph_us[i];
        check_eq("t12_sun_zero",    f_pf_gph_us[22], 0u);
        check_eq("t12_pf_sun",      pf_ph[22],       0u);
        check_eq("t12_geaa_gpu",    f_pf_gph_us[GM_GEAA_GPH_IDX], 1900u);
        check_eq("t12_geaa_cpu",    f_pf_gph_cpu[GM_GEAA_GPH_IDX], 350u);
        check_eq("t12_scope_gpu",   f_pf_gph_us[23], 200u);
        check_eq("t12_hud_gpu",     f_pf_gph_us[24], 400u);
        check_eq("t12_shd_gpu",     f_pf_gph_us[GM_OSH_GPH_IDX], 2400u);
        check_eq("t12_geaa_ok",     pf_geaa_ok, 1u);
        check_eq("t12_watertight",  sum_g, pf_gi_span);
        check_eq("t12_busy_eq_span", pf_gpu_busy_last, pf_gi_span);
    }

    /* Test 13: Unscoped / cutscene / ui.map frame where 0x6C460 (GM_SCOPEA/B) is SKIPPED and back-stamped at GM_PRESENT.
     * SUN = 0 us, GEAA = 1900 us (must NOT absorb the 1200 us post-GEAA UI/HUD!), SCOPE = 0 us, HUD = 1200 us. */
    reset_env();
    {
        u32 m, i, sum_g;
        host_ptimer = sim_cur_gpu_ns - 5000000u;
        gpu_mark_c(&ctx, 0u); advance(300u, 100u, 0u);
        for (m = 1u; m <= 21u; m++) { gpu_mark_c(&ctx, m); advance(100u, 50u, 0u); }
        gpu_mark_c(&ctx, 22u); /* GM_POST (SUN = 0 us) */
        advance(0u, 10u, 0u);
        geaa_gmark_now(0u);
        advance(1900u, 300u, 0u); /* GEAA */
        geaa_gmark_now(1u);
        advance(1200u, 250u, 0u); /* 0x6BF30 + 0xD35A0 UI/HUD with 0x6C460 skipped */
        gpu_mark_c(&ctx, 25u);    /* GM_PRESENT auto-back-stamps GM_SCOPEA + GM_SCOPEB */
        readback_set0();

        sum_g = f_pf_gph_us[GM_OSH_GPH_IDX] + f_pf_gph_us[GM_GEAA_GPH_IDX];
        for (i = 0u; i < 25u; i++) sum_g += f_pf_gph_us[i];
        check_eq("t13_sun_zero",     f_pf_gph_us[22], 0u);
        check_eq("t13_geaa_pure",    f_pf_gph_us[GM_GEAA_GPH_IDX], 1900u);
        check_eq("t13_scope_zero",   f_pf_gph_us[23], 0u);
        check_eq("t13_hud_gets_ui",  f_pf_gph_us[24], 1200u);
        check_eq("t13_watertight",   sum_g, pf_gi_span);
        check_eq("t13_busy_eq_span", pf_gpu_busy_last, pf_gi_span);
    }

    /* Test 14: GEAA OFF (no geaa_gmark_now calls): SUN = 500 us, GEAA = 0 us, watertight */
    reset_env();
    {
        u32 m;
        host_ptimer = sim_cur_gpu_ns - 5000000u;
        for (m = 0u; m <= 21u; m++) { gpu_mark_c(&ctx, m); advance(100u, 50u, 0u); }
        gpu_mark_c(&ctx, 22u); advance(500u, 100u, 0u); /* SUN */
        gpu_mark_c(&ctx, 23u); advance(100u, 40u, 0u);  /* SCOPE */
        gpu_mark_c(&ctx, 24u); advance(300u, 80u, 0u);  /* HUD */
        gpu_mark_c(&ctx, 25u);
        readback_set0();
        check_eq("t14_geaa_off_ok",  pf_geaa_ok, 0u);
        check_eq("t14_sun_500",      f_pf_gph_us[22], 500u);
        check_eq("t14_geaa_zero",    f_pf_gph_us[GM_GEAA_GPH_IDX], 0u);
        check_eq("t14_busy_eq_span", pf_gpu_busy_last, pf_gi_span);
    }

    /* Test 15: Multi-window reset: Window 0 has GEAA, Window 1 has no GEAA -> GM_WB clears gm_geaa_iss */
    reset_env();
    {
        u32 m;
        host_ptimer = sim_cur_gpu_ns - 5000000u;
        for (m = 0u; m <= 22u; m++) { gpu_mark_c(&ctx, m); advance(100u, 50u, 0u); }
        geaa_gmark_now(0u); advance(1500u, 200u, 0u); geaa_gmark_now(1u);
        gpu_mark_c(&ctx, 23u); advance(100u, 50u, 0u);
        gpu_mark_c(&ctx, 24u); advance(100u, 50u, 0u);
        /* Window 1 without GEAA */
        gpu_mark_c(&ctx, 0u);
        for (m = 1u; m <= 24u; m++) { gpu_mark_c(&ctx, m); advance(100u, 50u, 0u); }
        gpu_mark_c(&ctx, 25u);
        readback_set0();
        check_eq("t15_geaa_cleared", pf_geaa_ok, 0u);
        check_eq("t15_geaa_zero",    f_pf_gph_us[GM_GEAA_GPH_IDX], 0u);
    }

    /* Test 16: Starve during GEAA attributes pf_gi_wk == 29 (GEAA), busy+starve+pace == span */
    reset_env();
    {
        u32 m;
        host_ptimer = sim_cur_gpu_ns; /* lag = 0 */
        for (m = 0u; m <= 21u; m++) { gpu_mark_c(&ctx, m); advance(100u, 100u, 0u); }
        gpu_mark_c(&ctx, 22u); advance(50u, 50u, 0u);
        geaa_gmark_now(0u);
        advance(4500u, 4500u, 0u); /* CPU stall submitting GEAA */
        geaa_gmark_now(1u);
        gpu_mark_c(&ctx, 23u); advance(100u, 50u, 0u);
        gpu_mark_c(&ctx, 24u); advance(100u, 50u, 0u);
        gpu_mark_c(&ctx, 25u);
        readback_set0();
        check_eq("t16_starve_wk_geaa", pf_gi_wk, 29u);
        check_eq("t16_busy_plus_starve_eq_span", pf_gpu_busy_last + pf_gi_starve + pf_gi_pace, pf_gi_span);
    }

    if (fails) return 1;
    printf("OK late_sky_marker_hosttest\n");
    return 0;
}
`

func TestLateSkyMarkerAccounting(t *testing.T) {
	incDir := filepath.Join("..", "..", "src")
	pfBusy := extractLateSkyBlock(t, "src/pf.c", "/* PF_GPU_BUSY_BEGIN", "/* PF_GPU_BUSY_END */")
	driver := strings.Replace(lateSkyMarkerDriverTemplate, "%PF_GPU_BUSY_BLOCK%", pfBusy, 1)

	dir := t.TempDir()
	src := filepath.Join(dir, "late_sky_marker_driver.c")
	if err := os.WriteFile(src, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "late_sky_marker_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		args := []string{"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", incDir, src, "-o", exe}
		cmd := exec.Command(cc, args...)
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
		t.Skipf("no host C compiler available (set H7_HOST_CC):\n%s", tried.String())
	}
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", built, err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "OK late_sky_marker_hosttest" {
		t.Fatalf("output = %q, want %q", got, "OK late_sky_marker_hosttest")
	}

	// Static assembly & C-migration checks (#1455)
	asm40Bytes, err := os.ReadFile(filepath.Join("..", "..", "src", "asm", "40_gpu_timing.asm"))
	if err != nil {
		t.Fatal(err)
	}
	asm40 := string(asm40Bytes)
	if !strings.Contains(asm40, "0x45C..0x45E") {
		t.Fatalf("40_gpu_timing.asm report slot registry missing 0x45C..0x45E LSKY block")
	}
	if !strings.Contains(asm40, "0x460..0x462") {
		t.Fatalf("40_gpu_timing.asm report slot registry missing 0x460..0x462 OSH block")
	}
	if !strings.Contains(asm40, "0x464..0x466") || !strings.Contains(asm40, "0x467..0x469") {
		t.Fatalf("40_gpu_timing.asm report slot registry missing 0x464..0x469 GEAA0/GEAA1 blocks")
	}
	if !strings.Contains(asm40, "push    dword OCC_gm_post_entry") || strings.Contains(asm40, ".after:") {
		t.Fatalf("40_gpu_timing.asm gm_post should dispatch OCC_gm_post_entry with retired .after ASM removed")
	}
	for _, retired := range []string{"flr_late_sky_wrap", "gm_sky_wrap", "flr_update_hook", "flr_issue_wrap"} {
		if strings.Contains(asm40, retired) {
			t.Fatalf("40_gpu_timing.asm still contains retired ASM trampoline %s", retired)
		}
	}
	if !strings.Contains(asm40, "push    dword OCC_late_sky_early_pass") {
		t.Fatalf("40_gpu_timing.asm gm_sky missing C entry OCC_late_sky_early_pass")
	}
	idxBsp1e := strings.Index(asm40, "gm_bsp1e:")
	idxLsky := strings.Index(asm40[idxBsp1e:], "call    OCC_late_sky_draw")
	idxFlr := strings.Index(asm40[idxBsp1e:], "push    dword GM_FLR")
	idxFlrWrap := strings.Index(asm40[idxBsp1e:], "push    dword OCC_flr_issue_entry")
	if idxBsp1e < 0 || idxLsky < 0 || idxFlr < 0 || idxFlrWrap < 0 {
		t.Fatalf("40_gpu_timing.asm gm_bsp1e missing expected OCC_late_sky_draw / OCC_flr_issue_entry / GM_FLR sequence")
	}
	if !(idxLsky < idxFlrWrap && idxFlrWrap < idxFlr) {
		t.Fatalf("40_gpu_timing.asm gm_bsp1e ordering wrong: OCC_late_sky_draw(%d) < OCC_flr_issue_entry(%d) < GM_FLR(%d)",
			idxLsky, idxFlrWrap, idxFlr)
	}

	asm49Bytes, err := os.ReadFile(filepath.Join("..", "..", "src", "asm", "49_gpu_markers.asm"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(asm49Bytes), "lsky_gmark:") {
		t.Fatalf("49_gpu_markers.asm should not carry lsky_gmark ASM trampoline (migrated to lsky_gmark_now in C)")
	}
	asm41Bytes, err := os.ReadFile(filepath.Join("..", "..", "src", "asm", "41_clear.asm"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(asm41Bytes), "clr_fix:") {
		t.Fatalf("41_clear.asm should not carry retired clr_fix trampoline (migrated to late_sky_early_pass in C)")
	}

	// Verify 1:1 profiler overlay labels (no PRE collapsing, explicit CLR/SKY/PREP/FLR/SHD + subsections in ())
	ovBytes, err := os.ReadFile(filepath.Join("..", "..", "src", "pf_ov.c"))
	if err != nil {
		t.Fatal(err)
	}
	ov := string(ovBytes)
	for _, want := range []string{
		`" CLR "`, `" SKY "`, `" PREP "`, `" OBJ "`, `" BSP1 "`, `" FLR "`, `" SHD "`,
		`" LIT "`, `" (LGT "`, `" DEC1 "`, `" DIFF "`, `" DEC2 "`, `" SPEC "`,
		`" WLDN "`, `" (SPLM "`, `" RMASK "`, `" BMIRR "`, `" REFL "`, `" TRS "`, `" FOG "`, `" MIRR "`,
		`" FX "`, `" (FXP "`, `" TR1 "`, `" DETOBJ "`, `" TR2 "`, `" PFOG "`,
		`" POST "`, `" (SUN "`, `" GEAA "`, `" SCOPE "`, `" HUD "`,
	} {
		if !strings.Contains(ov, want) {
			t.Fatalf("pf_ov.c missing 1:1 profiler overlay label %s", want)
		}
	}
	if strings.Contains(ov, `ov_ph(d, a, " PRE "`) || strings.Contains(ov, `"GPU PRE "`) || strings.Contains(ov, `"CPU PH PRE "`) {
		t.Fatalf("pf_ov.c still collapses phases behind opaque PRE")
	}
}
