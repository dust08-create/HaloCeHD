/* gov_glue.c - governor frame glue, A/B slots' state and the PERF OPTS mask
 * (governor module; #included by occ.c after gov.c; was src/asm/42_gov_glue_ab.asm, #55).
 * No-Contract-Change: lever semantics, gov_plan_t and every value below are the asm's, unchanged.
 *
 * C owns the storage and the logic; the asm file keeps `equ` aliases for the asm readers, the
 * register-preserving entry stubs (gov_tick / stats_tier / popts_update), the ab_slots table and
 * stats_rec_free (the kernel-import free). State still owned by other asm files reaches C through
 * the gg_in_* snapshots the stub takes before the call (g_ovl_fr, g_dyn_H / maxH / minH / test,
 * occ_rec) and the gg_out_gm_sel word it applies after; dyn_set_level stays an asm call the stub
 * makes with the height gov_glue_tick returns (-1 = no change).
 *
 * Integer-only (no SSE / MMX): gov_tick's stub brackets the whole call with occ_xsave / occ_xrest
 * (the bracket the asm put around gov_frame alone), so gov_frame's float work keeps its saved
 * state; the one float here, g_gov_rs, is x87 like the fild / fmul / fstp it replaces.
 * stats_tier and popts_update run unbracketed inside popts_hotkey's pushad frame, as before:
 * pf_ov_sync must stay x87 / MMX / SSE-free. The frame clock is pf_now() (src/pf.h). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

/* other modules' state (definitions later in this TU; the asm aliases name the same cells) */
extern u8 set_fps, set_pstats;            /* ui_opts.c: FRAME RATE 60, PERF STATS level */
extern u32 g_res_cur, g_res_pending;      /* gpu_res.c: mode in force, pending request (-1 = none) */
extern u32 g_loading_override;            /* gpu_res.c: loading screen forced plain 720P */
extern u32 gov_clip_budget, g_clip_frame; /* lights.c: clip CPU budget (TSC), clip TSC used this frame */
extern u32 g_gov_lv;                      /* lights.c: GL_RAD level in force */
extern float g_gov_rs;                    /* lights.c: omni radius scale (1 - n/8) */
extern u8 g_cpu_bound;                    /* lights.c: busy > 95% and slower than the cap */
extern u8 g_lgt_live;                     /* lights.c: triangle clip switch */
void pf_ov_sync(void);                    /* pf_ov.c: menu stats level -> set_pstats */

#define GG_DYN_MODE 6u                    /* DYN_MODE (00_header.asm): DYNAMIC RESOLUTION */
#define GG_POPT_LSC  0x02u                /* POPT_LSC (43_lights.asm) */
#define GG_POPT_LTRI 0x40u                /* POPT_LTRI */
#define GG_POPT_GOV  0x80u                /* POPT_GOV: ADAPTIVE QUALITY */
#define GG_GM_LITE   7u                   /* GM_LITE (49_gpu_markers.asm): GPU load only */

/* stub snapshots of asm-owned state (written by 42_gov_glue_ab.asm before each call) */
u32 gg_in_ovl_fr;                         /* g_ovl_fr: stats overlay CPU this frame (TSC) */
u32 gg_in_dyn_H, gg_in_dyn_maxH, gg_in_dyn_minH, gg_in_dyn_test;
u32 gg_in_occ_rec;                        /* OCC_occ_rec: the test recorder pool (0 = none) */
u32 gg_in_lgt_last_us;                    /* g_lgt_last_us (45_occ_glue.asm) */
u32 gg_out_gm_sel;                        /* -> g_gm_sel (49_gpu_markers.asm) */
u8 gg_out_lgt_mr;                         /* <-> g_lgt_mr (45_occ_glue.asm) */

/* the governor glue state (was the data tail of 42_gov_glue_ab.asm) */
u32 g_dyn_force;                          /* PC-forced dynamic-resolution height (0 = off) */
u32 gov_t;                                /* last frame's TSC stamp */
u32 gov_cpu_tsc;                          /* this frame's CPU busy (TSC) */
u32 gov_gw_prev;                          /* g_gw_gpu at the last frame */
u32 g_gw_gpu;                             /* CPU wait on the GPU, cumulative (TSC) */
u32 g_gpu_fr_us;                          /* GPU span, last measured frame (us; 0 = none) */
u32 gov_wl;                               /* g_wait_all at the last frame */
u32 gov_ema = 33333u;                     /* smoothed frame time (us) */
u32 gov_busy;                             /* smoothed CPU busy, per mille */
u32 gov_cap = 33333u;                     /* target frame time (us): FRAME RATE 30 / 60 */
u32 g_wait_all;                           /* every wait booked, cumulative (TSC) */
u32 gov_dev_fr;                           /* dev CPU this frame (TSC; DEVFLAV stub fills it) */
u8 g_gmark = 1u;                          /* GPU markers on (the governor needs the GPU span) */
u8 g_gm_samp;                             /* cheap-marker sample counter (every 8th frame: all) */
u8 g_gm_cheap_set = 1u;                   /* cheap GET_REPORT markers (A/B BACK+RIGHT) */
u8 g_gm_cheap = 1u;                       /* effective (off with FULL stats) */
u8 g_gm_kick;                             /* KickOff after each cheap marker (A/B BACK+LEFT) */
u32 g_gm_t0;                              /* marker CPU TSC this frame */
u32 g_gm_cyc;
u8 g_gov_en = 1u;                         /* governor enabled (A/B BACK+LEFT) */
u8 g_popts_on;                            /* ADAPTIVE QUALITY master (from set_popts) */
u8 g_popts_last = 0xFFu;                  /* set_popts last applied (0xFF: apply on frame one) */
u8 g_popts_mask = 0xFEu;                  /* POPT_ALL & ~perf_disable */
u8 g_popts_dis;                           /* ini perf_disable */
u8 g_wb_flag;                             /* window begin seen (41_clear.asm) */
u32 g_clr_n, g_clr_skip;                  /* main-target clears / colour skipped, this frame */
u32 g_clr_last_n, g_clr_last_s;

/* busy per mille: busy * 1000 / frame, the asm's mul / div pair (no libgcc in the cave;
 * busy <= frame, so the quotient fits and the division cannot overflow) */
static u32 gg_per_mille(u32 busy, u32 frame)
{
    u32 q, r;
    __asm__("mull %3\n\tdivl %4" : "=a"(q), "=d"(r) : "0"(busy), "r"(1000u), "r"(frame) : "cc");
    return q;
}

/* the omni radius scale tail every gov_step exit runs (was the fild / fmul / fstp at .x) */
static void gg_radius(void)
{
    g_gov_rs = (float)(1000 - 125 * (s32)g_gov_lv) * 0.001f;
}

/* one governor frame from its TSC interval; returns the height for dyn_set_level, or -1 */
static s32 gg_step(u32 frame_tsc)
{
    u32 frame_us, cap, waits, busy_tsc, pm, allow, steps, gpu_us, gw_us, h;
    if (!pf_tsc_us) { gg_radius(); return -1; }
    frame_us = frame_tsc / pf_tsc_us;
    if (frame_us > 250000u) { gg_radius(); return -1; }   /* load / pause: ignore */
    gov_ema = (u32)((s32)gov_ema + (((s32)frame_us - (s32)gov_ema) >> 3));
    cap = set_fps ? 16667u : 33333u;
    gov_cap = cap;
    /* CPU safety budget for the clips: 50% of the target frame (the clips are free while
     * the GPU is the bottleneck; g_cpu_bound stops them) */
    gov_clip_budget = (cap >> 1) * pf_tsc_us;
    g_clip_frame = 0;
    /* CPU-bound? busy = frame - the waits booked since the last frame */
    waits = g_wait_all - gov_wl;
    gov_wl = g_wait_all;
#ifdef TELEM
    /* the dev frame was already removed from the interval (gov_tick); remove it here too.
     * Release has no dev ledger and gov_dev_fr stays 0, so this is the asm's DEVFLAV block. */
    waits = waits >= gov_dev_fr ? waits - gov_dev_fr : 0u;
    gov_dev_fr = 0;
#endif
    busy_tsc = frame_tsc >= waits ? frame_tsc - waits : 0u;
    gov_cpu_tsc = busy_tsc;
    pm = gg_per_mille(busy_tsc, frame_tsc);
    if (pm > 1000u) pm = 1000u;
    gov_busy = (u32)((s32)gov_busy + (((s32)pm - (s32)gov_busy) >> 4));
    /* CPU-bound above 95% busy and slower than the cap (at the cap Halo's own frame
     * limiter spins = 'busy' but costs nothing) */
    g_cpu_bound = gov_busy > 950u && gov_ema * 100u > cap * 105u ? 1u : 0u;
    /* levers allowed: bit 1 light per-draw clip, bits 2-4 light radius / decal LOD
     * (ADAPTIVE QUALITY; bit 0 GL_OCC and bit 3 GL_SPEC are reserved, never allowed) */
    allow = 0;
    if (g_popts_eff & GG_POPT_LTRI) allow |= 2u;
    if (g_popts_eff & GG_POPT_GOV) {
        allow |= 4u | 16u | 64u | 128u;   /* bit 7: AQ on = the lossy CPU levers too; the
                                           * resolution lever belongs to DYNAMIC RESOLUTION */
        if (!(g_popts_eff & GG_POPT_LSC)) allow &= ~4u;  /* no light scissor: no radius */
    }
    /* GL_RES (bit 5): render height steps while DYNAMIC RESOLUTION runs (mode 6, no
     * switch pending, no dyn_test) */
    steps = 0;
    if (g_res_cur == GG_DYN_MODE && g_res_pending == 0xFFFFFFFFu && !gg_in_dyn_test) {
        gov_res_maxH = gg_in_dyn_maxH;
        if (gg_in_dyn_maxH > gg_in_dyn_minH)
            steps = (gg_in_dyn_maxH - gg_in_dyn_minH) / 36u;
        if (steps) allow |= 32u;
    }
    gov_res_steps = steps;
    gov_res_H = gg_in_dyn_H;              /* the height in use, for the estimate history */
    if (!g_gov_en) allow = 0;             /* governor A/B off: no lever allowed */
    gov_allow = allow;
    pf_wait = &g_wait_all;                /* net spans subtract the waits booked inside */
    gov_meter[1] = gg_in_lgt_last_us;     /* light per-draw clip CPU (incl. multi-rect) */
    gpu_us = g_gpu_fr_us;
    g_gpu_fr_us = 0;
    gw_us = (g_gw_gpu - gov_gw_prev) / pf_tsc_us;
    gov_gw_prev = g_gw_gpu;
    gov_frame(frame_us, busy_tsc / pf_tsc_us, gw_us, gpu_us, cap,
              g_loading_override ? 0u : 1u);   /* active: not loading (menu counts) */
    gg_out_lgt_mr = gov_lv[1] < 1u ? 1u : 0u;  /* GL_LTRI: 1 multi-rect off, 2 clip off */
    g_lgt_live = gov_lv[1] < 2u ? 1u : 0u;
    g_gov_lv = gov_lv[2];                 /* GL_RAD (gov_lv[3] GL_SPEC: reserved, 0) */
    h = 0xFFFFFFFFu;
    if (g_dyn_force) {                    /* PC-forced height (measurements) */
        if (g_res_cur == GG_DYN_MODE && g_dyn_force != gg_in_dyn_H)
            h = g_dyn_force;
    } else if (gov_allow & 32u) {         /* GL_RES: height = max - 36 n, no D3D reset */
        u32 want = gov_res_maxH - 36u * gov_lv[5];
        if (want != gg_in_dyn_H) h = want;
    }
    gg_radius();
    return (s32)h;
}

/* gov_tick (the stub keeps every register and brackets this with occ_xsave / occ_xrest):
 * per-frame CPU time from the TSC; returns the dyn_set_level height, or -1 */
s32 gov_glue_tick(void)
{
    u32 now = pf_now(), prev = gov_t, frame;
    gov_t = now;
    if (!prev) return -1;                 /* first frame: no interval yet */
    frame = now - prev;
#ifdef TELEM
    frame = frame > gov_dev_fr ? frame - gov_dev_fr : 1u;  /* never divide by zero */
#else
    {
        u32 ovl = gg_in_ovl_fr;           /* minus our stats overlay (absent in real play;
                                           * it made the governors shed early with STATS on) */
        if (ovl > (frame >> 1)) ovl = frame >> 1;          /* at most half the frame */
        frame -= ovl;
    }
#endif
    return gg_step(frame);
}

/* stats_tier, first half: sync the stats level; returns bit 0 = drop the culler / upscale
 * CPU sums, bit 1 = free the test recorder pool (the stub does both, in that order) */
u32 gov_glue_stats_pre(void)
{
    pf_ov_sync();
    if (set_pstats) return 0;
    return gg_in_occ_rec ? 3u : 1u;       /* DEV went off: give the 384 KB pool back */
}

/* stats_tier, second half: the GPU marker tier (gg_out_gm_sel -> g_gm_sel in the stub) */
void gov_glue_stats_post(void)
{
    g_gmark = 1u;                         /* markers always on: the governor needs the
                                           * GPU frame span (window begin + Present) */
    gg_out_gm_sel = GG_GM_LITE;
    g_gm_cheap = g_gm_cheap_set;
    if (set_pstats) {                     /* markers with the DEV level: all of them */
        gg_out_gm_sel = 0;
        return;
    }
    if (g_gm_cheap) return;               /* cheap markers: every frame is a phase sample */
    if (!(++g_gm_samp & 7u))              /* every 8th frame all markers: a PHASE SAMPLE */
        gg_out_gm_sel = 0;
}

/* popts_update: the no-visual-change opts are always on; ADAPTIVE QUALITY adds the ones
 * that trade a little quality. Returns the effective mask (the stub puts it in AL). */
u8 gov_glue_popts(void)
{
    u8 al = g_popts_on ? (u8)(0x5Eu | 0x80u) : (u8)0x5Eu;  /* POPT_ALWAYS | POPT_ADAPT */
    al = (u8)(al & g_popts_mask);
    g_popts_eff = al;
    return al;
}

#pragma GCC pop_options
