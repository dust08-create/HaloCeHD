/* gov_glue.c - governor frame glue, A/B slots' state and the PERF OPTS mask
 * (governor module; #included by occ.c after gov.c; migrated from src/asm/42_gov_glue_ab.asm, #55/#1196).
 * No-Contract-Change: lever semantics, gov_plan_t and every value below are the asm's, unchanged.
 *
 * C owns all governor glue logic, ab_slots, stats_tier (incl. test-recorder free), popts_update,
 * and cross-file scalars (g_ovl_fr, g_gm_sel, g_lgt_mr, g_lgt_last_us). src/asm/42_gov_glue_ab.asm
 * keeps only `equ` aliases for sibling asm readers and the 10-instruction gov_tick XMM trampoline
 * calling OCC_gov_glue_tick -> dyn_set_level.
 *
 * Integer-only (no SSE / MMX): gov_tick brackets gov_glue_tick with occ_xsave / occ_xrest;
 * gov_glue_stats_tier and gov_glue_popts run unbracketed inside callers' pushad frames and
 * stay x87 / MMX / SSE-free. The frame clock is pf_now() (src/pf.h). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

/* other modules' state (definitions later in this TU; the asm aliases name the same cells) */
extern u8 set_fps, set_pstats, set_popts; /* ui_opts.c: FRAME RATE 60, PERF STATS, ADAPTIVE QUALITY */
extern u32 g_dyn_H, g_dyn_maxH, g_dyn_minH, g_dyn_test; /* dyn_res.c */
extern u32 xs_cull, xs_upsc;              /* gpu_timing.c: DEV culler / upscale CPU sums */
extern u32 g_res_cur, g_res_pending;      /* gpu_res.c: mode in force, pending request (-1 = none) */
extern u32 g_loading_override;            /* gpu_res.c: loading screen forced plain 720P */
extern u32 gov_clip_budget, g_clip_frame; /* lights.c: clip CPU budget (TSC), clip TSC used this frame */
extern u32 g_gov_lv;                      /* lights.c: GL_RAD level in force */
extern float g_gov_rs;                    /* lights.c: omni radius scale (1 - n/8) */
extern u8 g_cpu_bound;                    /* lights.c: busy > 95% and slower than the cap */
extern u8 g_lgt_live;                     /* lights.c: triangle clip switch */
void pf_ov_sync(void);                    /* pf_ov.c: menu stats level -> set_pstats */
#if defined(TELEM) || defined(PLAYTEST)
void __attribute__((stdcall)) dv_pool_free(void *p, u32 n);
#endif

#define GG_DYN_MODE 6u                    /* DYN_MODE (00_header.asm): DYNAMIC RESOLUTION */
#define GG_POPT_LSC  0x02u                /* POPT_LSC (43_lights.asm) */
#define GG_POPT_LTRI 0x40u                /* POPT_LTRI */
#define GG_POPT_GOV  0x80u                /* POPT_GOV: ADAPTIVE QUALITY */
#define GG_GM_LITE   7u                   /* GM_LITE (49_gpu_markers.asm): GPU load only */

/* the governor glue state (was the data tail of 42_gov_glue_ab.asm) */
u32 g_ovl_fr;                             /* stats overlay CPU this frame (TSC; present_pacing.c writes) */
u32 g_gm_sel;                             /* GPU marker set index (49_gpu_markers.asm reads) */
u32 g_lgt_last_us;                        /* light receiver-clip CPU us (gpu_markers.c writes) */
u8 g_lgt_mr = 1u;                         /* governor multi-rect light scissor (45_occ_glue.asm reads) */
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

/* live A/B slots: BACK+RIGHT (unused since #1093), BACK+LEFT (governor on/off g_gov_en) */
static const char s_ab_gov[] __attribute__((aligned(2))) = "GOV";
void *ab_slots[4] __attribute__((aligned(4))) = { 0, 0, &g_gov_en, (void *)s_ab_gov };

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
#if defined(TELEM) || defined(PLAYTEST)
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
    if (g_res_cur == GG_DYN_MODE && g_res_pending == 0xFFFFFFFFu && !g_dyn_test) {
        gov_res_maxH = g_dyn_maxH;
        if (g_dyn_maxH > g_dyn_minH)
            steps = (g_dyn_maxH - g_dyn_minH) / 36u;
        if (steps) allow |= 32u;
    }
    gov_res_steps = steps;
    gov_res_H = g_dyn_H;                  /* the height in use, for the estimate history */
    if (!g_gov_en) allow = 0;             /* governor A/B off: no lever allowed */
    gov_allow = allow;
    pf_wait = &g_wait_all;                /* net spans subtract the waits booked inside */
    gov_meter[1] = g_lgt_last_us;         /* light per-draw clip CPU (incl. multi-rect) */
    gpu_us = g_gpu_fr_us;
    g_gpu_fr_us = 0;
    gw_us = (g_gw_gpu - gov_gw_prev) / pf_tsc_us;
    gov_gw_prev = g_gw_gpu;
    gov_frame(frame_us, busy_tsc / pf_tsc_us, gw_us, gpu_us, cap,
              g_loading_override ? 0u : 1u);   /* active: not loading (menu counts) */
    g_lgt_mr = gov_lv[1] < 1u ? 1u : 0u;  /* GL_LTRI: 1 multi-rect off, 2 clip off */
    g_lgt_live = gov_lv[1] < 2u ? 1u : 0u;
    g_gov_lv = gov_lv[2];                 /* GL_RAD (gov_lv[3] GL_SPEC: reserved, 0) */
    h = 0xFFFFFFFFu;
    if (g_dyn_force) {                    /* PC-forced height (measurements) */
        if (g_res_cur == GG_DYN_MODE && g_dyn_force != g_dyn_H)
            h = g_dyn_force;
    } else if (gov_allow & 32u) {         /* GL_RES: height = max - 36 n, no D3D reset */
        u32 want = gov_res_maxH - 36u * gov_lv[5];
        if (want != g_dyn_H) h = want;
    }
    gg_radius();
    return (s32)h;
}

/* gov_tick (the stub keeps every register and brackets this with occ_xsave / occ_xrest):
 * per-frame CPU time from the TSC; returns the dyn_set_level height, or -1 */
s32 gov_glue_tick(void)
{
    u32 now = pf_now(), prev = gov_t, frame;
#if defined(TELEM) || defined(PLAYTEST)
    gov_dev_fr = dev_frame();
#endif
    gov_t = now;
    if (!prev) return -1;                 /* first frame: no interval yet */
    frame = now - prev;
#if defined(TELEM) || defined(PLAYTEST)
    frame = frame > gov_dev_fr ? frame - gov_dev_fr : 1u;  /* never divide by zero */
#else
    {
        u32 ovl = g_ovl_fr;               /* minus our stats overlay (absent in real play;
                                           * it made the governors shed early with STATS on) */
        if (ovl > (frame >> 1)) ovl = frame >> 1;          /* at most half the frame */
        frame -= ovl;
    }
#endif
    return gg_step(frame);
}

/* popts_update: the no-visual-change opts are always on; ADAPTIVE QUALITY adds the ones
 * that trade a little quality. */
u8 gov_glue_popts(void)
{
    u8 al = g_popts_on ? (u8)(0x5Eu | 0x80u) : (u8)0x5Eu;  /* POPT_ALWAYS | POPT_ADAPT */
    al = (u8)(al & g_popts_mask);
    g_popts_eff = al;
    return al;
}

/* stats_tier + ADAPTIVE QUALITY sync: sync stats level, free test recorder pool when DEV
 * turns off, and pick GPU marker set (#1196: g_gm_cheap selects ALL markers = 0 so
 * gov_gpu_busy() and STARVE/GPU EST work outside DEV overlay). */
void gov_glue_stats_tier(void)
{
    pf_ov_sync();
    if (!set_pstats) {
        xs_cull = 0u;
        xs_upsc = 0u;
        occ_rec_on = 0u;
#if defined(TELEM) || defined(PLAYTEST)
        {
            void *p = __atomic_exchange_n(&occ_rec, (struct orec *)0, __ATOMIC_RELAXED);
            if (p) dv_pool_free(p, OREC_N * (u32)sizeof(struct orec));
        }
#endif
    }
    g_gmark = 1u;
    g_gm_cheap = g_gm_cheap_set;
    g_gm_sel = (set_pstats || g_gm_cheap || !(++g_gm_samp & 7u)) ? 0u : GG_GM_LITE;
    if (set_popts != g_popts_last) {
        g_popts_last = g_popts_on = set_popts;
        gov_glue_popts();
    }
}

#pragma GCC pop_options
