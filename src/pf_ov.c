/* pf_ov.c - the stats overlay TEXT formatter (profiling module, S5a #349 of #342; docs/modules/profiling.md).
 * Was src/asm/61_stats.asm stats_build / st_wrap / put_* and 47_waits_limiter.asm stats_load_line: the SAME text in every flavour and tier, byte for byte
 * (tests/emu_ovfmt.py replays the recorded inputs on the real formatter and compares with the text main produced). The asm keeps stats_tick (the 1 s clock),
 * the draw (dbg_draw_overlay: one SET_DRAW_MODE + TEXT_RENDER per line) and the data it owns; pf_ov_build reads and clears that data through the table
 * stats_build (61_stats.asm) passes: one pointer per asm-owned variable, in the order of the OVS_ enum below. Tiers (set_stats): 0 OFF, 1 FPS, 2 LIGHT, 3 FULL;
 * set_pstats adds the GPU / CPU phase lines + the GEAA / OPTS / OCC lines + the debug tags line (FULL). Lines are NUL separated, an empty line ends the list.
 * S5b (#350): the TIMINGS and event counts come from the profiling module's rows (src/pf_q.h: PACE_WAIT, GPU_BUSY, GPU_SPAN, GPU_PERIOD, GPU_PHASE, OVL_CPU, OVL_GPU, MK, UPSC (the page column of
 * GPU_PHASE), the idle split in the ATTR line); the state fields (resolution, AA, DYN, memory, lever levels, culler counts) stay read from their owners (D-arch-112), and so do the
 * waits and clocks of the load line that S5c replaces (g_ld_*, g_vw_cyc, g_xs_*). Each line says which pf row it shows in docs/modules/profiling.md.
 * The text is rebuilt once a second, so nothing here is hot (SIMD: rejected). Include after seam.c / telem.c (the sources it reads are C globals). */
#pragma GCC push_options
#pragma GCC optimize("Os")                                /* cold: once a second, size over speed (as the file layer in helpers.h) */
#ifndef PTAGENT                                         /* (the agent build is at the console-checked image end 0x465000 and has no room for two pages: it shows the NEW page only; its hardware job takes the OLD picture from main's build, whose page the fixtures prove byte for byte) */
#define OV_TOGGLE                                         /* S5c (#351, D-arch-114, D-proc-26): the OLD page is still built in every flavour (the emulator suites of main read it: emu_perf, emu_res) and selected by ov_old; the owner's REVIEW build (build.py --owner-test, playtest) starts on the NEW page, registers BACK+RIGHT as the switch and labels the page. DELETE every OV_TOGGLE and OWNERTEST block of this file with the old page */
#endif
#if defined(OWNERTEST) && !defined(TELEM)           /* the review switch takes A/B slot 1: in telem that slot is the SEAM contrast cycle, so the owner-test page switch is playtest only */
#define OV_REVIEW
#endif
#ifdef OV_TOGGLE
#ifdef OV_REVIEW
u8 ov_old = 0;                                            /* the page shown: 0 NEW, 1 OLD; the review build starts on the NEW page */
static const char ov_old_nm[] = "OLD PAGE";               /* its A/B slot name: the old page's tags line shows 'R:OLD PAGE ON' */
#else
u8 ov_old = 1;                                            /* every other flavour: the OLD page of main (nothing changes until the owner approves; a poke of 0 shows the NEW page) */
#endif
#define OV_AB_SKIP(p) ((u32)(p) == (u32)&ov_old)         /* the switch's own A/B slot is not a tag of the page (its label says it) */
#else
#define OV_AB_SKIP(p) 0
#endif
#if defined(TELEM) || defined(PLAYTEST)
u8 ov_rel;                                                /* dev images: a poke of 1 builds the page as the RELEASE tier does (8 lines, no DEV, no detail lines) for the hardware cost measurement of the release FULL page (#351) */
#else
#define ov_rel 0
#endif
#define OV_TEXT_N 4096u                                   /* wchars of the text buffer and of the wrap buffer */
#define OV_DYN_MODE 6u                                    /* 00_header.asm DYN_MODE: the DYNAMIC RESOLUTION row of res_modes */
#define OV_PH 25u                                         /* 40_gpu_timing.asm GM_PH: fine GPU phases; the CPU / GPU sums have GM_PH + 3 slots (UPSC / IDLE / CULL: PF_GPH_N) */
_Static_assert(OV_PH + 3u == PF_GPH_N && OV_PH + 0u == PF_GPH_UPSC && OV_PH + 1u == PF_GPH_IDLE && OV_PH + 2u == PF_GPH_CULL, "pf_ov.c: GPU_PHASE slots");

/* the asm-owned variables, in the order of stats_build's table (61_stats.asm stats_build.src) */
enum {
    OVS_SET_STATS, OVS_SET_PSTATS, OVS_TEXT, OVS_FPS10, OVS_TEARS, OVS_IPK, OVS_MMSTATS, OVS_RES_W, OVS_RES_H, OVS_CUR_MS, OVS_RES_CUR,
    OVS_DYN_H, OVS_DYN_MAXH, OVS_DYN_CHG, OVS_VIS_EXP, OVS_VIS_RAW, OVS_GT_FRAMES, OVS_TSC_US, OVS_VW_CYC, OVS_XS_CULL, OVS_XS_UPSC,
    OVS_POPTS_ON, OVS_LSC_N, OVS_LSC_C, OVS_LSC_K, OVS_LGT_T, OVS_LGT_US, OVS_LGT_M, OVS_LGT_N, OVS_VIS_LATE, OVS_OCC_ON,
    OVS_OC_N, OVS_OC_SUM, OVS_AB, OVS_IP_EN, OVS_LD_GPU, OVS_LD_VBL, OVS_LD_FRAME, OVS_LD_N, OVS_X1, OVS_BLD, OVS_WBUF,
#if defined(TELEM) || defined(PLAYTEST)
    OVS_LD_DEV_PREV,
#endif
    OVS_N
};
static void *const *ov_s;
#define OV_U8(i)  (*(u8 *)ov_s[i])
#define OV_U32(i) (*(u32 *)ov_s[i])
#define OV_A32(i) ((u32 *)ov_s[i])
/* the page rows (src/pf.c): the period sums and sample counts the asm and pf_frame add to, cleared here */
#define OV_GN   pf_pn[PQ_GPU_BUSY]                        /* GPU read-back samples: GPU_BUSY and GPU_SPAN */
#define OV_NPER pf_pn[PQ_GPU_PERIOD]
#define OV_EST (gov_gpu_meas && gov_gpu_busy_last)          /* the busy ESTIMATE exists: the label says EST (else the measured span) */


#ifdef OV_TOGGLE
static u32 ov_ldn;                                        /* frames of the load period: the OVL CPU average (was st_ldn) */
#endif
static u32 ov_sm_runs;                                    /* seam_runs at the last refresh (was st_sm_runs) */

/* ---- text ------------------------------------------------------------------------------------------------------------------------------- */
static u16 *ov_dec(u16 *d, u32 v)
{
    char b[10]; u32 n = 0;
    do { b[n++] = (char)('0' + v % 10u); v /= 10u; } while (v);
    while (n) *d++ = (u16)b[--n];
    return d;
}
static u16 *ov_us(u16 *d, u32 us)                         /* put_us_ms_w: us -> 'ms.d' (truncated) */
{
    u32 t = us / 100u;
    d = ov_dec(d, t / 10u); *d++ = '.';
    return ov_dec(d, t % 10u);
}
static u16 *ov_tenths(u16 *d, u32 t) { d = ov_dec(d, t / 10u); *d++ = '.'; return ov_dec(d, t % 10u); }
static u16 *ov_ms10(u16 *d, u32 sum, u32 n)               /* st_ms10: the average of n samples, 0.1 ms rounded; '-' with none */
{
    if (!n) { *d++ = '-'; return d; }
    return pf_ms(d, sum / n);
}
static u16 *ov_sl(u16 *d, const char *s, u32 v) { return ov_dec(pf_put(d, s), v); }            /* SR_VAL: label + number */
static u16 *ov_pair(u16 *d, const char *s, u32 a, u32 b) { d = ov_sl(d, s, a); *d++ = '/'; return ov_dec(d, b); }   /* OV_PAIR */
static u32 ov_nv2a_mhz(void)                              /* the NV2A core clock from its PLL: 16.6667 MHz * N / (M << P) */
{
    u32 v = *(volatile u32 *)0xFD680500u, m = v & 0xFFu;
    if (!m) return 0u;
    m <<= (v >> 16) & 7u;
    return (((v >> 8) & 0xFFu) * 16667u / m + 500u) / 1000u;
}

static u32 ov_avg(u32 sum, u32 k, u32 n) { return k ? sum / k / n : 0u; }   /* .avg: a TSC sum over n frames -> us per frame */
static u32 ov_gg_us = 0xFFFFFFFFu;                       /* the GEAA GPU span of the last second, us (line 2 of the old page; a dev detail of the new one): set by ov_line2 before it clears the sums, none = 0xFFFFFFFF */
static const char *const ov_fine[] = {                    /* names of the fine phases 5..21 (LIT / BSPN / FX detail lines) */
    "FLARE ", "  LIGHTS ", "  DEC1 ", "  ENVSHD ", "  DEC2 ", "  SPEC ", "SPLM ", "  RMASK ", "  MIRR ", "  REFL ", "  TRS ", "  FOG ",
    "PRE ", "  TR1 ", "  WATER ", "  TR2 ", "  PFOG " };
#ifdef OV_TOGGLE
/* ---- the load line (was 47_waits_limiter.asm stats_load_line) ---------------------------------------------------------------------------- */
static u16 *ov_load_line(u16 *d)
{
    u32 n = OV_U32(OVS_LD_N), k = OV_U32(OVS_TSC_US), fr, w, p;
    if (n && k) {
        d = pf_put(d, "CPU ");
        w = OV_U32(OVS_LD_GPU) + OV_U32(OVS_LD_VBL) + pf_ps[PQ_PACE_WAIT] + OV_U32(OVS_VW_CYC);
#if defined(TELEM) || defined(PLAYTEST)
        { u32 t = dev_total; w += t - OV_U32(OVS_LD_DEV_PREV); OV_U32(OVS_LD_DEV_PREV) = t; }   /* the dev CPU ledger since the last readout */
#else
        w += pf_ps[PQ_OVL_CPU];                           /* (the overlay is not the game's CPU) */
#endif
        fr = OV_U32(OVS_LD_FRAME);
        if (fr) {                                         /* (a zero frame sum leaves the 'CPU ' above unterminated: the next text follows it) */
            if (w >= fr) p = 100u;
            else { u32 hi; __asm__("mull %%ebx\n\tdivl %%ecx" : "=a"(p), "=d"(hi) : "0"(w), "b"(100u), "c"(fr) : "cc"); }   /* w x 100 / frame, w < frame: fits */
            d = ov_dec(d, 100u - p);
            d = pf_put(d, (OV_EST) ? "% OF FRAME  GPU EST " : "% OF FRAME  GPU ");
            if (OV_NPER && OV_GN) {
                u32 a = pf_ps[PQ_GPU_BUSY] / OV_GN * 100u, per = pf_ps[PQ_GPU_PERIOD] / OV_NPER;
                if (per) { a /= per; d = ov_dec(d, a > 100u ? 100u : a); *d++ = '%'; }
                else *d++ = '-';
            } else *d++ = '-';
            d = pf_put(d, "  WAIT GPU "); d = ov_us(d, OV_U32(OVS_LD_GPU) / k / n);
            d = pf_put(d, " LIMIT "); d = ov_us(d, pf_ps[PQ_PACE_WAIT] / k / n);
            if (OV_U8(OVS_SET_STATS) == 3) {
                d = pf_put(d, " VSYNC "); d = ov_us(d, OV_U32(OVS_LD_VBL) / k / n);
                d = pf_put(d, " FLARE "); d = ov_us(d, OV_U32(OVS_VW_CYC) / k / n);
            }
            d = pf_put(d, " MS");
            if (OV_U8(OVS_SET_STATS) == 3) { d = pf_put(d, "  FRAME "); d = ov_us(d, fr / k / n); }
            *d++ = 0;
        }
    }
    ov_ldn = n;                                           /* (frames of this second: the GPU lines average the OVL CPU with it) */
    OV_U32(OVS_LD_GPU) = 0; OV_U32(OVS_LD_VBL) = 0; pf_ps[PQ_PACE_WAIT] = 0; OV_U32(OVS_LD_FRAME) = 0; OV_U32(OVS_LD_N) = 0;
    if (!OV_U8(OVS_SET_PSTATS)) OV_U32(OVS_VW_CYC) = 0;   /* (the GPU lines clear the flare wait and the OVL sums) */
    return d;
}

/* ---- the GPU / CPU phase lines (was stats_gpu_lines) ------------------------------------------------------------------------------------- */
struct ov_grp { const char *nm; u8 first, cnt; };         /* a column: name, first phase (40_gpu_timing.asm GM_*), phases summed */
static const struct ov_grp ov_gg[] = {
    { "CLR ", 0, 1 }, { "  SKY ", 1, 1 }, { "  PREP ", 2, 1 }, { "  OBJ ", 3, 1 }, { "  BSP1 ", 4, 1 }, { "  LIT ", 5, 6 }, { "  BSPN ", 11, 6 },
    { "  FX ", 17, 5 }, { "  GLOW ", 22, 1 }, { "  SCOPE ", 23, 1 }, { "  UPSC ", OV_PH + 0u, 1 }, { "  HUD ", 24, 1 }, { "  IDLE ", OV_PH + 1u, 1 } };
static const struct ov_grp ov_gc[] = {
    { "CULL ", OV_PH + 2u, 1 }, { "  CLR ", 0, 1 }, { "  SKY ", 1, 1 }, { "  PREP ", 2, 1 }, { "  OBJ ", 3, 1 }, { "  BSP1 ", 4, 1 }, { "  LIT ", 5, 6 },
    { "  BSPN ", 11, 6 }, { "  FX ", 17, 5 }, { "  GLOW ", 22, 1 }, { "  SCOPE ", 23, 1 }, { "  UPSC ", OV_PH + 0u, 1 }, { "  HUD ", 24, 1 } };
static u16 *ov_grp(u16 *d, const struct ov_grp *g, const u32 *sum, u32 n)       /* .grp: per-frame ms of each column, then the line end */
{
    u32 i, j;
    for (i = 0; i < 13u; i++) {
        u32 s = 0;
        d = pf_put(d, g[i].nm);
        for (j = 0; j < g[i].cnt; j++) s += sum[g[i].first + j];
        d = ov_us(d, s / n);
    }
    *d++ = 0;
    return d;
}
static u16 *ov_det(u16 *d, const char *pre, u32 first, u32 cnt, u32 n)             /* .det: the fine phases of LIT / BSPN / FX (GPU_PHASE) */
{
    u32 i;
    d = pf_put(d, pre);
    for (i = 0; i < cnt; i++) { d = pf_put(d, ov_fine[first + i - 5u]); d = ov_us(d, pf_gph_us[first + i] / n); }
    *d++ = 0;
    return d;
}
static void ov_gpu_clr(void)                              /* the GPU sums restart (also at LIGHT, which keeps them short) */
{
    u32 i;
    for (i = 0; i < PF_GPH_N; i++) pf_gph_us[i] = pf_gph_cpu[i] = 0;
    pf_ps[PQ_GPU_BUSY] = 0; pf_ps[PQ_GPU_PERIOD] = 0; OV_NPER = 0; OV_GN = 0; pf_ps[PQ_GPU_SPAN] = 0;
    OV_U32(OVS_GT_FRAMES) = 0; OV_U32(OVS_VW_CYC) = 0; pf_ps[PQ_OVL_CPU] = 0; pf_ps[PQ_OVL_GPU] = 0; pf_pn[PQ_OVL_GPU] = 0;
    OV_U32(OVS_XS_CULL) = 0; OV_U32(OVS_XS_UPSC) = 0;     /* (the CULL / UPSC CPU sums restart with g_gt_n) */
    { u32 *q = (u32 *)&pf_gsnap; for (i = 0; i < sizeof pf_gsnap / 4u; i++) q[i] = 0; }   /* (the new page's window deltas restart with the sums) */
}
static u16 *ov_gpu_lines(u16 *d)
{
    u32 n = OV_GN, k = OV_U32(OVS_TSC_US), v;
    if (n) {
        d = pf_put(d, (OV_EST) ? "GPU EST " : "GPU ");
        d = ov_us(d, pf_ps[PQ_GPU_BUSY] / n);
        d = pf_put(d, " (SPAN "); d = ov_us(d, pf_ps[PQ_GPU_SPAN] / n);
        d = pf_put(d, ") OF ");
        v = pf_ps[PQ_GPU_PERIOD];
        if (OV_NPER) v /= OV_NPER;
        d = ov_us(d, v);
        d = pf_put(d, " MS FRAME");
        d = pf_put(d, "  NV2A "); d = ov_dec(d, ov_nv2a_mhz());              /* real clocks: NV2A core PLL, CPU (TSC) */
        d = pf_put(d, " MHZ  CPU "); d = ov_dec(d, k);
        d = pf_put(d, " MHZ");
        d = pf_put(d, "  OVL CPU ");                                         /* the overlay's own cost (CPU: the load line's frame count; GPU: OVL slot) */
        v = (k && ov_ldn) ? pf_ps[PQ_OVL_CPU] / k / ov_ldn : 0u;
        d = ov_us(d, v);
        d = pf_put(d, " GPU ");
        v = pf_ps[PQ_OVL_GPU];
        if (pf_pn[PQ_OVL_GPU]) v /= pf_pn[PQ_OVL_GPU];
        d = ov_us(d, v);
#if defined(TELEM) || defined(PLAYTEST)
        d = pf_put(d, " DEV ");
        v = dev_sum_us; if (dev_n) v /= dev_n;
        d = ov_us(d, v); *d++ = '/'; d = ov_us(d, dev_max_us);
        dev_sum_us = 0; dev_n = 0; dev_max_us = 0;
#endif
        *d++ = 0;
        d = pf_put(d, "GPU "); d = ov_grp(d, ov_gg, pf_gph_us, n);
        d = pf_put(d, "CPU "); d = ov_grp(d, ov_gc, pf_gph_cpu, n);
        d = ov_det(d, "LIT ", 5, 6, n);
        d = ov_det(d, "BSPN ", 11, 6, n);
        d = ov_det(d, "FX ", 17, 5, n);
#if defined(TELEM) || defined(PLAYTEST)
        d = pf_stats_line(d); *d++ = 0;                   /* the ATTR line (dev flavours only) */
#endif
    }
    ov_gpu_clr();
    return d;
}

#endif   /* OV_TOGGLE: the old load line and GPU / CPU phase lines */
/* ---- the GEAA counters line (was stats_seam_line; FULL, GEAA on) ------------------------------------------------------------------------- */
static u16 *ov_seam_line(u16 *d)
{
    if (g_seam_on) {
        d = ov_sl(d, "GEAA RIGID P ", seam_rst[SR_REC]); d = ov_sl(d, " SKIP ", seam_rst[SR_CAP]);
        d = ov_sl(d, "/", seam_rst[SR_SKIN]); d = ov_sl(d, "/", seam_rst[SR_MOVED]); d = ov_sl(d, "/", seam_rst[SR_ALPHA]);
        d = ov_sl(d, "/", seam_rst[SR_BAD]); d = ov_sl(d, "/", seam_rst[SR_NCAP]);
        d = ov_sl(d, " E ", seam_rst[SR_TEST]); d = ov_sl(d, "/", seam_rst[SR_DRAW]);
        d = pf_put(d, " CPU ");
        if (seam_rigid_n) d = ov_dec(d, seam_rigid_us / seam_rigid_n); else *d++ = '-';
        d = ov_sl(d, " US ARENA KB ", seam_rst[SR_USED] >> 10); d = ov_sl(d, "/", seam_rst[SR_PEAK] >> 10);
        d = ov_sl(d, " SMM H/M ", seam_rst[SR_HIT]); d = ov_sl(d, "/", seam_rst[SR_MISS]);
        d = ov_sl(d, " SKIN P/FP ", seam_kst[SK_PARTS]); d = ov_sl(d, "/", seam_kst[SK_FP]);   /* skinned part draws / first-person records, edges tested / lines, CPU us */
        d = ov_sl(d, " E ", seam_kst[SK_TEST]); d = ov_sl(d, "/", seam_kst[SK_DRAW]);
        d = pf_put(d, " CPU ");
        d = ov_dec(d, seam_skin_n ? seam_skin_us / seam_skin_n : 0u);
        *d++ = 0;
    }
    seam_rigid_us = 0; seam_rigid_n = 0; seam_skin_us = 0; seam_skin_n = 0;
    return d;
}

#ifdef OV_TOGGLE
/* ---- the governor / OPTS / OCC lines (was stats_opts_line; FULL) ------------------------------------------------------------------------- */
static u16 *ov_opts_line(u16 *d)
{
    u32 i, n, tot, lt = OV_U32(OVS_LGT_T);
    d = pf_put(d, "GOV T "); d = ov_us(d, gov_last_target);        /* target, CPU / GPU ms (window), bottleneck, levers, probes / kept */
    d = pf_put(d, " C "); d = ov_us(d, gov_last_cpu);
    d = pf_put(d, " G EST "); d = ov_us(d, gov_last_gpu);
    d = pf_put(d, gov_last_bn == 2u ? "  GPU LV " : "  CPU LV ");
    for (i = 1; i < 8u; i++) {                                      /* light clip / light radius / decal LOD / resolution steps / object detail / GEAA (slots 0 and 3 reserved) */
        if (i == 3u) continue;
        d = ov_dec(d, gov_lv[i]);
        if (i != 7u) *d++ = '/';
    }
    d = ov_pair(d, "  P ", gov_probes, gov_kept);
    d = ov_sl(d, "  MK ", pf_us[PQ_MK]); *d++ = 'U'; *d++ = 'S'; *d++ = 0;
    d = pf_put(d, OV_U8(OVS_POPTS_ON) ? "ADAPTIVE QUALITY ON" : "ADAPTIVE QUALITY OFF");   /* --- ADAPTIVE QUALITY + what the opts did */
    n = OV_U32(OVS_LSC_N);
    d = ov_sl(d, "  LIGHT SC ", n); *d++ = ' '; d = ov_dec(d, n ? OV_U32(OVS_LSC_C) / n : 0u); *d++ = '%';
    if (lt != 0xFFFFFFFFu) {                                        /* light triangle clip: T avg%, CPU us, multi-rect / stock draws */
        *d++ = ' '; *d++ = 'T'; d = ov_tenths(d, lt); *d++ = '%'; *d++ = ' '; d = ov_dec(d, OV_U32(OVS_LGT_US)); *d++ = 'U'; *d++ = 'S';
        *d++ = ' '; *d++ = 'M'; d = ov_dec(d, OV_U32(OVS_LGT_M)); *d++ = ' '; *d++ = 'N'; d = ov_dec(d, OV_U32(OVS_LGT_N));
    }
    d = ov_sl(d, "  CONE ", OV_U32(OVS_LSC_K));
    d = ov_sl(d, "  SHD LOD ", occ_last.shdlod);                    /* shadows skipped by the shadow LOD (last frame) */
    d = ov_sl(d, "  VIS LATE ", OV_U32(OVS_VIS_LATE));             /* flare results used one frame late */
    *d++ = 0;
    d = ov_sl(d, OV_U8(OVS_OCC_ON) ? "OCC ON MTR " : "OCC OFF MTR ", pf_us[PQ_CULL]);   /* --- OCC line (also with the culler OFF): the culler's CPU, last frame */
    d = pf_put(d, " US");
    if (OV_U8(OVS_OCC_ON)) {
        const u32 *sm = OV_A32(OVS_OC_SUM); u32 k = OV_U32(OVS_TSC_US);
        d = pf_put(d, "  CPU ");                                    /* the average over the stats second (g_oc_sum / g_oc_n) */
        n = OV_U32(OVS_OC_N);
        if (n) {
            tot = ov_avg(sm[0], k, n);
            d = ov_us(d, tot); d = pf_put(d, " MS AVG");
            d = ov_sl(d, "  BSP ", ov_avg(sm[1], k, n)); tot -= ov_avg(sm[1], k, n);     /* BSP / SCN / ENV in us, TESTS = what the total has beyond them */
            d = ov_sl(d, "  SCN ", ov_avg(sm[2], k, n)); tot -= ov_avg(sm[2], k, n);
            d = ov_sl(d, "  ENV ", ov_avg(sm[3], k, n)); tot -= ov_avg(sm[3], k, n);
            d = ov_sl(d, "  TESTS ", (s32)tot < 0 ? 0u : tot); d = pf_put(d, " US");
        } else { d = ov_us(d, 0u); d = pf_put(d, " MS AVG"); }     /* (no frame summed: stats just came on) */
        OV_U32(OVS_OC_N) = 0; OV_A32(OVS_OC_SUM)[0] = 0; OV_A32(OVS_OC_SUM)[1] = 0; OV_A32(OVS_OC_SUM)[2] = 0; OV_A32(OVS_OC_SUM)[3] = 0;
        d = ov_pair(d, "  OBJ ", occ_last.occl, occ_last.otests);    /* objects hidden / tested */
        d = ov_pair(d, "  PARTS ", occ_last.pocc, occ_last.ptest);   /* model parts hidden / tested */
        d = ov_pair(d, "  TRIS ", occ_last.ptocc, occ_last.ptris);   /* level triangles hidden / tested */
        d = ov_pair(d, "  LGT ", occ_last.lhid, occ_last.ltest);     /* dynamic-light spheres hidden / tested */
        d = ov_sl(d, "  SHD ", occ_last.shdocc);                    /* whole object shadows culled before their caster */
        d = ov_pair(d, "  FXP ", occ_last.fxcull, occ_last.fxpart);  /* transparent model parts hidden / tested */
        d = ov_pair(d, "  PTL ", occ_last.ptlocc, occ_last.ptln);    /* particles hidden / tested */
        d = ov_pair(d, "  DEC ", occ_last.decocc, occ_last.decstack); *d++ = '/'; d = ov_dec(d, occ_last.decn);   /* decals hidden / layer-limited / tested */
        if (OV_U8(OVS_OCC_ON) >= 2u) { d = ov_sl(d, "  SKY ", occ_last.sky_n); *d++ = ' '; d = ov_dec(d, occ_last.sky_keep / 10u); *d++ = '%'; }   /* sky rects (kept %) */
    }
    *d++ = 0;
    return d;
}

/* ---- the debug tags line (was st_tags_dbg; FULL, last line) ------------------------------------------------------------------------------ */
static u16 *ov_tags_dbg(u16 *d)
{
    const u32 *ab = OV_A32(OVS_AB);                         /* active A/B slots (on/off byte, name), IPK, NET and the build tag */
    u32 i;
    for (i = 0; i < 2u; i++) {
        if (!ab[2u * i] || OV_AB_SKIP(ab[2u * i])) continue;
        d = pf_put(d, i ? "  L:" : "  R:"); d = pf_put(d, (const char *)ab[2u * i + 1u]);
        d = pf_put(d, *(const u8 *)ab[2u * i] ? " ON" : " OFF");
    }
    if (OV_U8(OVS_IP_EN)) d = ov_sl(d, "  IPK ", OV_U32(OVS_IPK));
#ifdef TELEM
    d = pf_put(d, "  CAMO"); d = pf_put(d, cm_on ? " ON" : " OFF");   /* the BACK+L3 test switch (#51, src/dev/camo.c cm_on) */
    d = ov_sl(d, " NET ", telem_net_state);                  /* '0' Halo net down, 1 up / no socket, 2 socket, 3 PC heard; En = socket errors */
    *d++ = ' '; *d++ = 'E'; d = ov_dec(d, telem_stat[3]);
    if (telem_stat[2]) {                                     /* ' W<step><wsa error>': step 1 socket 2 bind 3 ioctl 4 sendto, WSA code decimal */
        *d++ = ' '; *d++ = 'W'; d = ov_dec(d, telem_stat[2] >> 16); *d++ = ':'; d = ov_dec(d, telem_stat[2] & 0xFFFFu);
    }
    d = pf_put(d, "  LAN ");                                 /* the LAN IP the PC gave us (0.0.0.0 = none yet); datagrams received / sent */
    for (i = 0; i < 4u; i++) { if (i) *d++ = '.'; d = ov_dec(d, (telem_my_ip >> (8u * i)) & 0xFFu); }
    *d++ = ' '; *d++ = 'R'; d = ov_dec(d, telem_rx);
    d = ov_sl(d, " T", telem_tx_uni + telem_tx_bc);          /* ('*' = PC MAC known: unicast) */
    if (telem_pc_mac_ok) *d++ = '*';
#endif
    d = pf_put(d, (const char *)ov_s[OVS_BLD]);              /* the build tag, so the owner can see which xbe is running */
    *d++ = 0;
    return d;
}

#endif   /* OV_TOGGLE: the old governor / OPTS / OCC and tags lines */
/* ---- wrap (was st_wrap): a line longer than (x1 - 8) / 8 chars (8 UI units per char) is split at its last space before the limit, continuation lines are
 * indented 4 spaces; rebuilt in st_wbuf (asm-owned, like st_text) and copied back (both OV_TEXT_N wchars; the output is cut at the end, always NUL NUL terminated). ------------------ */
static void ov_wrap(u16 *text)
{
    u32 lim = (OV_U32(OVS_X1) - 8u) >> 3, cnt, i;
    u16 *wb = (u16 *)ov_s[OVS_WBUF], *s = text, *o = wb, *e = wb + (OV_TEXT_N - 8u), *c, *sp;
    if (lim < 40u) lim = 40u;

    while (*s) {                                           /* an empty line ends the text */
        u32 b = 0;
        for (;;) {
            c = s; sp = 0;                                /* scan up to the limit (or NUL), remember the last space */
            for (;;) {
                if (!*c) {                                /* the rest of the line fits: copy it with its NUL */
                    do { if (o >= e) goto end; *o++ = *s++; } while (s[-1]);
                    goto next;
                }
                if (*c == ' ') sp = c;
                c++; b++;
                if (b > lim) break;
            }
            if (sp && sp != s) c = sp; else c--;          /* too long: break at the last space (or hard at the limit) */
            while (s < c) { if (o >= e) goto end; *o++ = *s++; }
            *o++ = 0;                                     /* end this output line */
            while (*s == ' ') s++;                        /* skip the spaces at the break */
            if (!*s) { s++; goto next; }                  /* (the line ended right after the break) */
            if (o >= e) goto end;
            *o++ = ' '; *o++ = ' '; *o++ = ' '; *o++ = ' ';   /* continuation indent: 4 spaces */
            b = 4;
        }
    next:;
    }
end:
    *o++ = 0; *o++ = 0;
    cnt = (u32)(o - wb);
    for (i = 0; i < cnt; i++) text[i] = wb[i];       /* copy back */
}

/* ---- the whole text: tier FPS / LIGHT lines, then the load line and (FULL) the phase / GEAA / OPTS / OCC / tags lines -> st_text (was stats_build) ------------ */
static u16 *ov_tag_tears(u16 *d) { return OV_U32(OVS_TEARS) ? ov_sl(d, " TEARS ", OV_U32(OVS_TEARS)) : d; }   /* FPS tag: late frames flipped at once, per s */
static u16 *ov_line2(u16 *d, u32 newp)                            /* size, AA by name, free memory, dynamic resolution, the hint */
{
    u32 ms = OV_U32(OVS_CUR_MS), smp = ((ms >> 4) & 0xFu) * (ms & 0xFu), runs = seam_runs, adv = runs != ov_sm_runs;
    const u32 *mm = OV_A32(OVS_MMSTATS);
    d = ov_dec(d, OV_U32(OVS_RES_W)); *d++ = 'x'; d = ov_dec(d, OV_U32(OVS_RES_H));
    d = pf_put(d, "  ");                                    /* AA mode by name */
    ov_gg_us = 0xFFFFFFFFu; ov_sm_runs = runs;                                      /* seam_runs advanced since the last refresh (SEAM really drew; seam.c counts while an overlay is shown)? */
    if (smp < 2u) {
        if (!g_seam_menu) d = pf_put(d, "NO AA");           /* 1 sample (or 0 = none) */
        else {                                              /* GEAA on (the menu's, also at lever step 7); SKIP = it did not draw since the last refresh */
            d = pf_put(d, adv ? "GEAA" : "GEAA SKIP");
            if (seam_sbl) d = ov_sl(d, " B", seam_sbl);     /* GEAA budget cut: 'GEAA B<level>' */
            if (adv) {
                if (seam_part) d = pf_put(d, " PARTIAL");   /* the live set is an incremental (fallback) one, not the BSP precompute */
                if (!newp) {                                /* the old page: the GEAA CPU / GPU of the second here; the new page has them in line 4 (GEAA) and the GEAA counters line */
                    d = pf_put(d, " CPU "); d = ov_ms10(d, seam_cpu_us, seam_cpu_n);   /* average of the samples since the last refresh, 0.1 ms; '-' = none */
                    d = pf_put(d, " GPU "); d = ov_ms10(d, seam_gpu_us, seam_gpu_n);   /* (the GPU span arrives two frames late) */
                    d = pf_put(d, " MS");
                }
            }
            ov_gg_us = (adv && seam_gpu_n) ? seam_gpu_us / seam_gpu_n : 0xFFFFFFFFu;
            seam_cpu_us = 0; seam_cpu_n = 0; seam_gpu_us = 0; seam_gpu_n = 0;
        }
    } else {                                                /* D3DMULTISAMPLE: 0x1000 MS / 0x2000 SS, bits 4-7 x bits 0-3 = samples, 0x100 quincunx, 0x200 gaussian */
        d = pf_put(d, (ms & 0x2000u) ? "SSAA " : "MSAA "); d = ov_dec(d, smp); *d++ = 'X';
        if ((ms & 0x2000u) && (ms & 0xFFu) == 0x21u) d = pf_put(d, " H");   /* 2-sample supersample: which axis (H = 0x2021, V = 0x2012) */
        else if ((ms & 0x2000u) && (ms & 0xFFu) == 0x12u) d = pf_put(d, " V");
        if (ms & 0x100u) d = pf_put(d, " Q");
        if (ms & 0x200u) d = pf_put(d, " G");
    }
    d = pf_put(d, "  FREE "); d = ov_tenths(d, (mm[2] * 10u) >> 8);   /* available pages -> MB.x */
    d = ov_sl(d, "/", mm[1] >> 8); d = pf_put(d, "MB");    /* total pages -> MB */
    if (OV_U32(OVS_RES_CUR) == OV_DYN_MODE && OV_U32(OVS_DYN_H)) {   /* DYN: the LIVE render height / its maximum and the level changes so far (g_dyn_H: governor and legacy alike) */
        d = ov_sl(d, "  DYN ", OV_U32(OVS_DYN_H)); *d++ = '/'; d = ov_dec(d, OV_U32(OVS_DYN_MAXH));
        d = ov_sl(d, " C ", OV_U32(OVS_DYN_CHG));
    }
    if (newp) return d;                                     /* the new page: the caller adds the tags and ends the line */
    d = pf_put(d, "   (BACK+DOWN: STATS)");
    *d++ = 0;                                               /* lines are NUL separated, the list ends with an empty line */
    return d;
}
/* ---- the NEW page (S5c, #351 of #342; D-arch-110..114). Every TIMING is the window mean of a pf row over the last closed governor window ('-' until one closed, or until a GPU read-back sample
 * came in for the sample rows: pf_gnw); the state fields (resolution, AA, DYN, memory, lever levels, culler counts, A/B slots, the build tag) are read from their owners (D-arch-112).
 * Release FULL = 8 lines: 1 FPS / FRAME / TEARS, 2 state, 3 CPU / GPU / WAIT GPU / PACE / bound, 4 CPU buckets, 5 GPU phases, 6 GPU idle split + clocks + overlay cost, 7 governor, 8 culler counts.
 * LIGHT = lines 1-3, FPS = line 1. Playtest and telem add the dev detail lines (D-arch-113: the GEAA counters line is dev only), telem more. Which row each number shows: docs/modules/profiling.md. */
#define OV_W(q) pf_mean[PQ_##q]
static u16 *ov_dash(u16 *d) { *d++ = '-'; return d; }
static u16 *ov_wms(u16 *d, u32 us) { return pf_win ? pf_ms(d, us) : ov_dash(d); }                  /* a per-frame row: the window mean, ms 0.1 */
static u16 *ov_gms(u16 *d, u32 us) { return (pf_win && pf_gnw) ? pf_ms(d, us) : ov_dash(d); }      /* a sample row: the mean over the window's GPU read-back samples */
static u16 *ov_lab(u16 *d, const char *s, u32 us) { return ov_wms(pf_put(d, s), us); }
#define ov_glab(d, s, us) ov_gms(pf_put((d), (s)), (us))   /* (a macro: as a function it was byte for byte ov_lab) */
static u16 *ov_pct(u16 *d, u32 v, u32 fr, u32 ok)                                                 /* v as a percentage of the frame (the window means) */
{
    u32 p;
    if (!ok || !pf_win || !fr) return ov_dash(d);
    p = v * 100u / fr;
    d = ov_dec(d, p > 999u ? 999u : p); *d++ = '%';
    return d;
}
static u16 *ov_ph(u16 *d, const u32 *a, const char *nm, u32 first, u32 cnt)                         /* a GPU phase column: the window mean of GPU_PHASE (summed phases) of the GPU (pf_wph_us) or CPU (pf_wph_cpu) column */
{
    u32 s = 0, j;
    d = pf_put(d, nm);
    for (j = 0; j < cnt; j++) s += a[first + j];
    return ov_gms(d, s);
}
static u16 *ov_n_l1(u16 *d)
{
    d = pf_put(d, "FPS "); d = ov_tenths(d, OV_U32(OVS_FPS10));
    d = ov_lab(d, "  FRAME ", OV_W(FRAME_WALL));
    d = ov_tag_tears(d);
    d = pf_put(d, "   (BACK+DOWN: STATS)");
    *d++ = 0;
    return d;
}
static u16 *ov_n_l2(u16 *d)                               /* state: size, AA, free memory, DYN, the A/B slots, IPK, the build tag */
{
    const u32 *ab = OV_A32(OVS_AB);
    u32 i;
    d = ov_line2(d, 1u);
    for (i = 0; i < 2u; i++) {
        if (!ab[2u * i] || OV_AB_SKIP(ab[2u * i])) continue;
        d = pf_put(d, i ? "  L:" : "  R:"); d = pf_put(d, (const char *)ab[2u * i + 1u]);
        d = pf_put(d, *(const u8 *)ab[2u * i] ? " ON" : " OFF");
    }
    if (OV_U8(OVS_IP_EN)) d = ov_sl(d, "  IPK ", OV_U32(OVS_IPK));
    d = pf_put(d, (const char *)ov_s[OVS_BLD]);
    *d++ = 0;
    return d;
}
static u16 *ov_n_l3(u16 *d)                               /* CPU and GPU against the frame, the waits, the bottleneck */
{
    u32 fr = OV_W(FRAME_WALL);
    d = pf_put(d, "CPU "); d = ov_wms(d, OV_W(FRAME_CPU)); *d++ = ' '; d = ov_pct(d, OV_W(FRAME_CPU), fr, 1u);
    d = pf_put(d, OV_EST ? "  GPU EST " : "  GPU "); d = ov_gms(d, OV_W(GPU_BUSY)); *d++ = ' '; d = ov_pct(d, OV_W(GPU_BUSY), fr, pf_gnw);
    d = ov_lab(d, "  WAIT GPU ", OV_W(GPU_WAITED));
    d = ov_lab(d, "  PACE ", OV_W(PACE_WAIT));
    d = pf_put(d, gov_last_bn == 2u ? "  BOUND GPU" : "  BOUND CPU");
    *d++ = 0;
    return d;
}
static u16 *ov_n_l4(u16 *d)                               /* the CPU buckets (the governor's lever meters: AI, TL = OBJ, PTL = FX, GEAA, OPATH = CULL, IP, LTRI = LCLIP inside REST) */
{
    d = ov_lab(d, "TICK ", OV_W(TICK));
    d = ov_lab(d, " (AI ", OV_W(AI)); d = ov_lab(d, " OBJ ", OV_W(OBJ)); *d++ = ')';
    d = ov_lab(d, " FX ", OV_W(FXF)); d = ov_lab(d, " GEAA ", OV_W(SEAM)); d = ov_lab(d, " CULL ", OV_W(CULL));
    d = ov_lab(d, " IP ", OV_W(IP)); d = ov_lab(d, " GOV ", OV_W(GOV));
    d = ov_lab(d, " REST ", OV_W(REST)); d = ov_lab(d, " (LCLIP ", OV_W(LCLIP)); *d++ = ')';
    *d++ = 0;
    return d;
}
static u16 *ov_phs(u16 *d, const u32 *a, const char *nm)  /* the columns of the GPU line (GPU us) and of the dev CPU-by-phase line (CPU us) */
{
    d = ov_ph(d, a, nm, 0, 3); d = ov_ph(d, a, " OBJ ", 3, 1); d = ov_ph(d, a, " BSP1 ", 4, 1); d = ov_ph(d, a, " LIT ", 5, 6);
    d = ov_ph(d, a, " BSPN ", 11, 6); d = ov_ph(d, a, " FX ", 17, 5); d = ov_ph(d, a, " GLOW ", 22, 2); d = ov_ph(d, a, " UPSC ", OV_PH, 1); d = ov_ph(d, a, " HUD ", 24, 1);
    return d;
}
static u16 *ov_n_l5(u16 *d)                               /* the GPU phases (GM_* of 40_gpu_timing.asm: PRE = CLR SKY PREP, GLOW with SCOPE) */
{
    d = ov_phs(d, pf_wph_us, "GPU PRE ");
    *d++ = 0;
    return d;
}
static u16 *ov_n_l6(u16 *d)                               /* the GPU idle split, the real clocks, the overlay's own cost (and the dev CPU ledger) */
{
    d = ov_glab(d, "IDLE STARVE ", OV_W(GPU_STARVE)); d = ov_glab(d, " PACE ", OV_W(GPU_PACE)); d = ov_glab(d, " FLIP ", OV_W(GPU_FLIP));
    d = pf_put(d, "  NV2A "); d = ov_dec(d, ov_nv2a_mhz());              /* NV2A core PLL, CPU (TSC) */
    d = pf_put(d, " CPU "); d = ov_dec(d, OV_U32(OVS_TSC_US)); d = pf_put(d, " MHZ");
    d = ov_lab(d, "  OVL CPU ", OV_W(OVL_CPU)); d = ov_glab(d, " GPU ", OV_W(OVL_GPU));
#if defined(TELEM) || defined(PLAYTEST)
    {
        u32 v = dev_sum_us;
        if (!ov_rel) { d = pf_put(d, " DEV "); if (dev_n) v /= dev_n;
        d = ov_us(d, v); *d++ = '/'; d = ov_us(d, dev_max_us); }
        dev_sum_us = 0; dev_n = 0; dev_max_us = 0;
    }
#endif
    *d++ = 0;
    return d;
}
static u16 *ov_n_l7(u16 *d)                               /* the governor: target, CPU / GPU of its window, bottleneck, lever levels, probes / kept, the marker cost, ADAPTIVE QUALITY */
{
    u32 i;
    d = pf_put(d, "GOV T "); d = ov_us(d, gov_last_target);
    d = pf_put(d, " C "); d = ov_us(d, gov_last_cpu);
    d = pf_put(d, " G EST "); d = ov_us(d, gov_last_gpu);
    d = pf_put(d, gov_last_bn == 2u ? "  GPU LV " : "  CPU LV ");
    for (i = 1; i < 8u; i++) {                              /* light clip / light radius / decal LOD / resolution steps / object detail / GEAA (slots 0 and 3 reserved) */
        if (i == 3u) continue;
        d = ov_dec(d, gov_lv[i]);
        if (i != 7u) *d++ = '/';
    }
    d = ov_pair(d, "  P ", gov_probes, gov_kept);
    d = pf_put(d, "  MK "); d = pf_win ? ov_dec(d, OV_W(MK)) : ov_dash(d); d = pf_put(d, "US");
    d = pf_put(d, OV_U8(OVS_POPTS_ON) ? "  AQ ON" : "  AQ OFF");
    *d++ = 0;
    return d;
}
static u16 *ov_n_l8(u16 *d)                               /* the culler: counts of the last frame, from occ_last (their owner) */
{
    d = pf_put(d, OV_U8(OVS_OCC_ON) ? "OCC ON" : "OCC OFF");
    if (OV_U8(OVS_OCC_ON)) {
        d = ov_pair(d, "  OBJ ", occ_last.occl, occ_last.otests);    /* objects hidden / tested */
        d = ov_pair(d, "  PARTS ", occ_last.pocc, occ_last.ptest);   /* model parts hidden / tested */
        d = ov_pair(d, "  TRIS ", occ_last.ptocc, occ_last.ptris);   /* level triangles hidden / tested */
        d = ov_pair(d, "  LGT ", occ_last.lhid, occ_last.ltest);     /* dynamic-light spheres hidden / tested */
        d = ov_sl(d, "  SHD ", occ_last.shdocc);                    /* whole object shadows culled before their caster */
        d = ov_pair(d, "  FXP ", occ_last.fxcull, occ_last.fxpart);  /* transparent model parts hidden / tested */
        d = ov_pair(d, "  PTL ", occ_last.ptlocc, occ_last.ptln);    /* particles hidden / tested */
        d = ov_pair(d, "  DEC ", occ_last.decocc, occ_last.decstack); *d++ = '/'; d = ov_dec(d, occ_last.decn);   /* decals hidden / layer-limited / tested */
        if (OV_U8(OVS_OCC_ON) >= 2u) { d = ov_sl(d, "  SKY ", occ_last.sky_n); *d++ = ' '; d = ov_dec(d, occ_last.sky_keep / 10u); *d++ = '%'; }   /* sky rects (kept %) */
    }
    *d++ = 0;
    return d;
}
#if defined(TELEM) || defined(PLAYTEST)
static u16 *ov_n_detail(u16 *d)                           /* dev detail lines: the fine GPU phases, the GEAA counters (D-arch-113), the optimisations' state */
{
    u32 n;
    d = pf_put(d, "LIT "); { u32 i; for (i = 0; i < 6u; i++) d = ov_gms(pf_put(d, ov_fine[i]), pf_wph_us[5u + i]); } *d++ = 0;
    d = pf_put(d, "BSPN "); { u32 i; for (i = 0; i < 6u; i++) d = ov_gms(pf_put(d, ov_fine[6u + i]), pf_wph_us[11u + i]); } *d++ = 0;
    d = pf_put(d, "FX "); { u32 i; for (i = 0; i < 5u; i++) d = ov_gms(pf_put(d, ov_fine[12u + i]), pf_wph_us[17u + i]); } *d++ = 0;
    d = ov_phs(d, pf_wph_cpu, "CPU PH PRE "); *d++ = 0;                /* (the CPU the render submission spent in each GPU phase: the old CPU line; its CULL column was the XS bracket, which read high: CULL is line 4) */
    d = ov_seam_line(d);
    n = OV_U32(OVS_LSC_N);                                  /* the light scissor / light triangle clip / cone / shadow LOD / late flares of ADAPTIVE QUALITY */
    d = ov_sl(d, "OPTS LSC ", n); *d++ = ' '; d = ov_dec(d, n ? OV_U32(OVS_LSC_C) / n : 0u); *d++ = '%';
    if (OV_U32(OVS_LGT_T) != 0xFFFFFFFFu) {
        *d++ = ' '; *d++ = 'T'; d = ov_tenths(d, OV_U32(OVS_LGT_T)); *d++ = '%'; *d++ = ' '; d = ov_dec(d, OV_U32(OVS_LGT_US)); *d++ = 'U'; *d++ = 'S';
        *d++ = ' '; *d++ = 'M'; d = ov_dec(d, OV_U32(OVS_LGT_M)); *d++ = ' '; *d++ = 'N'; d = ov_dec(d, OV_U32(OVS_LGT_N));
    }
    d = ov_sl(d, "  CONE ", OV_U32(OVS_LSC_K)); d = ov_sl(d, "  SHD LOD ", occ_last.shdlod); d = ov_sl(d, "  VIS LATE ", OV_U32(OVS_VIS_LATE));
    d = pf_put(d, "  GEAA GPU "); d = ov_gg_us == 0xFFFFFFFFu ? ov_dash(d) : ov_us(d, ov_gg_us);   /* seam.c's GPU span of GEAA (arrives two frames late) */
    d = ov_lab(d, "  WAITS VSYNC ", OV_W(VBL_WAIT)); d = ov_lab(d, " FLARE ", OV_W(FLARE_WAIT));
    *d++ = 0;
    if (OV_U8(OVS_OCC_ON)) {                                /* the culler's per-second breakdown (the XS sums of 45_occ_glue.asm: BSP / SCN / ENV in us, TESTS = the rest of its total) */
        const u32 *sm = OV_A32(OVS_OC_SUM); u32 k = OV_U32(OVS_TSC_US), tot;
        n = OV_U32(OVS_OC_N);
        d = pf_put(d, "CULL AVG ");
        if (n) {
            tot = ov_avg(sm[0], k, n); d = ov_us(d, tot); d = pf_put(d, " MS");
            d = ov_sl(d, "  BSP ", ov_avg(sm[1], k, n)); tot -= ov_avg(sm[1], k, n);
            d = ov_sl(d, "  SCN ", ov_avg(sm[2], k, n)); tot -= ov_avg(sm[2], k, n);
            d = ov_sl(d, "  ENV ", ov_avg(sm[3], k, n)); tot -= ov_avg(sm[3], k, n);
            d = ov_sl(d, "  TESTS ", (s32)tot < 0 ? 0u : tot); d = pf_put(d, " US");
        } else d = ov_dash(d);
        *d++ = 0;
    }
#ifdef TELEM
    {   /* telem: the thunk sites, the culler parts, the GEAA record path, the cost of the meters and of this text */
        static const struct { u8 q; const char *n; } st[] = {
            { PQ_C87, "C87 " }, { PQ_OFL, " OFL " }, { PQ_TMR, " TMR " }, { PQ_PLYB, " PLYB " }, { PQ_FXT, " FXT " }, { PQ_PCTL, " PCTL " }, { PQ_FP, " FP " },
            { PQ_ENG, " ENG " }, { PQ_HS, " HS " }, { PQ_OLST, " OLST " }, { PQ_PLYA, " PLYA " }, { PQ_HUD, " HUD " }, { PQ_OTYP, " OTYP " },
            { PQ_SND, " SND " }, { PQ_NETG, " NETG " }, { PQ_NETF, " NETF " }, { PQ_DIR, " DIR " }, { PQ_OBSV, " OBSV " } };
        u32 i;
        d = pf_put(d, "SITES ");
        for (i = 0; i < sizeof st / sizeof st[0]; i++) d = ov_lab(d, st[i].n, pf_mean[st[i].q]);
        *d++ = 0;
        d = ov_lab(d, "CULL RECT ", OV_W(CULL_RECT)); d = ov_lab(d, " TRI ", OV_W(CULL_TRI)); d = ov_lab(d, " RAS ", OV_W(CULL_RAS)); d = ov_lab(d, " HYB ", OV_W(CULL_HYB));
        d = ov_lab(d, "  GEAA REC ", OV_W(GEAA_REC)); d = ov_lab(d, "  PFOVH ", OV_W(PFOVH));
        d = pf_put(d, "  OVL FMT "); d = ov_us(d, pf_us[PQ_OVL_FMT]);
        *d++ = 0;
        d = pf_put(d, "CAMO"); d = pf_put(d, cm_on ? " ON" : " OFF");   /* the BACK+L3 test switch (#51, src/dev/camo.c cm_on) */
        d = ov_sl(d, " NET ", telem_net_state);              /* '0' Halo net down, 1 up / no socket, 2 socket, 3 PC heard; En = socket errors */
        *d++ = ' '; *d++ = 'E'; d = ov_dec(d, telem_stat[3]);
        if (telem_stat[2]) { *d++ = ' '; *d++ = 'W'; d = ov_dec(d, telem_stat[2] >> 16); *d++ = ':'; d = ov_dec(d, telem_stat[2] & 0xFFFFu); }
        d = pf_put(d, "  LAN ");
        for (i = 0; i < 4u; i++) { if (i) *d++ = '.'; d = ov_dec(d, (telem_my_ip >> (8u * i)) & 0xFFu); }
        *d++ = ' '; *d++ = 'R'; d = ov_dec(d, telem_rx);
        d = ov_sl(d, " T", telem_tx_uni + telem_tx_bc);
        if (telem_pc_mac_ok) *d++ = '*';
        *d++ = 0;
    }
#endif
    return d;
}
#endif
static void ov_new_reset(void)                            /* the cells only the OLD page read: reset here so a switch to it starts clean; the sample sums stay (window deltas, pf_wsamples) */
{
    OV_U32(OVS_LD_GPU) = 0; OV_U32(OVS_LD_FRAME) = 0; OV_U32(OVS_LD_N) = 0; OV_U32(OVS_GT_FRAMES) = 0;   /* (the VBL_WAIT / FLARE_WAIT sums are cleared below) */
    pf_ps[PQ_PACE_WAIT] = 0; pf_ps[PQ_OVL_CPU] = 0;
    OV_U32(OVS_LD_VBL) = 0; OV_U32(OVS_VW_CYC) = 0; pf_vbl0 = 0; pf_fl0 = 0;   /* (the VSYNC / FLARE sums too, with their frame-close snapshots: a switch to the old page must not show the sums of the whole NEW stretch; pf_wdelta reads a cleared sum with a zero snapshot as 0 change) */
    OV_U32(OVS_OC_N) = 0; OV_A32(OVS_OC_SUM)[0] = 0; OV_A32(OVS_OC_SUM)[1] = 0; OV_A32(OVS_OC_SUM)[2] = 0; OV_A32(OVS_OC_SUM)[3] = 0;
#if defined(TELEM) || defined(PLAYTEST)
    OV_U32(OVS_LD_DEV_PREV) = dev_total;
#endif
}
static u16 *ov_build_new(u16 *d)
{
    u32 tier = OV_U8(OVS_SET_STATS);
    if (OV_U8(OVS_SET_PSTATS)) tier = 3u;                   /* (PERF STATS shows the whole page) */
    if (tier) {
        if (tier == 1u) { d = ov_n_l1(d); goto end; }       /* FPS only */
        d = ov_n_l1(d); d = ov_n_l2(d); d = ov_n_l3(d);     /* LIGHT = lines 1-3 */
        if (tier >= 3u) {
            d = ov_n_l4(d); d = ov_n_l5(d); d = ov_n_l6(d); d = ov_n_l7(d); d = ov_n_l8(d);
#if defined(TELEM) || defined(PLAYTEST)
            if (!ov_rel) d = ov_n_detail(d);
#endif
        }
    }
end:
    ov_new_reset();
    return d;
}
#ifdef OV_TOGGLE
static u16 *ov_build_old(u16 *d)                          /* the page of main (S5a / S5b), unchanged */
{
    if (OV_U8(OVS_SET_STATS)) {                             /* DEBUG STATS: basic lines */
        u32 f = OV_U32(OVS_FPS10);
        d = pf_put(d, "FPS "); d = ov_tenths(d, f);
        d = ov_tag_tears(d);
        if (OV_U8(OVS_SET_STATS) == 1) { d = pf_put(d, "   (BACK+DOWN: STATS)"); *d++ = 0; return d; }   /* FPS only */
        *d++ = 0;                                           /* end of line 1 */
        d = ov_line2(d, 0u);
    }
    d = ov_load_line(d);                                    /* CPU / GPU EST / waits (line 3) */
    if (OV_U8(OVS_SET_PSTATS)) {                            /* PERF STATS: GPU / CPU / sample lines */
        d = ov_gpu_lines(d);
        d = ov_seam_line(d);                                /* rigid counts / skips / CPU / arena / cache (FULL) */
        d = ov_opts_line(d);                                /* PERF OPTS state (FULL only) */
        d = ov_tags_dbg(d);
    } else ov_gpu_clr();                                    /* LIGHT: keep the GPU sums short */
    return d;
}
#endif
void pf_ov_build(void *const *src)
{
    u16 *t, *d;
    u32 t0 = PF_T0(OVL_FMT);                                /* OVL_FMT (dev): the cost of this text build, us (the dev detail line shows it; a constant 0 in release) */
    ov_s = src;
    t = d = (u16 *)ov_s[OVS_TEXT];
#ifdef OV_TOGGLE
#ifdef OV_REVIEW
    {   /* the review build: BACK+RIGHT (A/B slot 1) flips ov_old (41_clear.asm xors the byte the slot points at); it takes the slot from the shadow-batch switch of shd_batch.c (shb_pad 0 gives the slots back) */
        u32 *ab = OV_A32(OVS_AB);
        shb_pad = 0; ab[0] = (u32)&ov_old; ab[1] = (u32)ov_old_nm;
    }
    if (OV_U8(OVS_SET_STATS) || OV_U8(OVS_SET_PSTATS)) {    /* the label of the switch: its own line, so the page below wraps as it did */
        d = pf_put(d, ov_old ? "PAGE OLD   (BACK+RIGHT: OLD / NEW)" : "PAGE NEW   (BACK+RIGHT: OLD / NEW)");
        *d++ = 0;
    }
#endif
    d = ov_old ? ov_build_old(d) : ov_build_new(d);
#else
    d = ov_build_new(d);
#endif
    OV_U32(OVS_VIS_EXP) = 0; OV_U32(OVS_VIS_RAW) = 0;
    *d++ = 0;
    ov_wrap(t);
    if (PF_ON(OVL_FMT)) pf_us[PQ_OVL_FMT] = pf_to_us(pf_now() - t0);
}
#pragma GCC pop_options
