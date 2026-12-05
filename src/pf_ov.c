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


static u32 ov_ldn;                                        /* frames of the load period: the OVL CPU average (was st_ldn) */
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
static const char *const ov_fine[] = {                    /* names of the fine phases 5..21 (LIT / BSPN / FX detail lines) */
    "FLARE ", "  LIGHTS ", "  DEC1 ", "  ENVSHD ", "  DEC2 ", "  SPEC ", "SPLM ", "  RMASK ", "  MIRR ", "  REFL ", "  TRS ", "  FOG ",
    "PRE ", "  TR1 ", "  WATER ", "  TR2 ", "  PFOG " };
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

/* ---- the governor / OPTS / OCC lines (was stats_opts_line; FULL) ------------------------------------------------------------------------- */
static u32 ov_avg(u32 sum, u32 k, u32 n) { return k ? sum / k / n : 0u; }   /* .avg: a TSC sum over n frames -> us per frame */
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
        if (!ab[2u * i]) continue;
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
static u16 *ov_line2(u16 *d)                              /* size, AA by name, free memory, dynamic resolution, the hint */
{
    u32 ms = OV_U32(OVS_CUR_MS), smp = ((ms >> 4) & 0xFu) * (ms & 0xFu), runs = seam_runs, adv = runs != ov_sm_runs;
    const u32 *mm = OV_A32(OVS_MMSTATS);
    d = ov_dec(d, OV_U32(OVS_RES_W)); *d++ = 'x'; d = ov_dec(d, OV_U32(OVS_RES_H));
    d = pf_put(d, "  ");                                    /* AA mode by name */
    ov_sm_runs = runs;                                      /* seam_runs advanced since the last refresh (SEAM really drew; seam.c counts while an overlay is shown)? */
    if (smp < 2u) {
        if (!g_seam_menu) d = pf_put(d, "NO AA");           /* 1 sample (or 0 = none) */
        else {                                              /* GEAA on (the menu's, also at lever step 7); SKIP = it did not draw since the last refresh */
            d = pf_put(d, adv ? "GEAA" : "GEAA SKIP");
            if (seam_sbl) d = ov_sl(d, " B", seam_sbl);     /* GEAA budget cut: 'GEAA B<level>' */
            if (adv) {
                if (seam_part) d = pf_put(d, " PARTIAL");   /* the live set is an incremental (fallback) one, not the BSP precompute */
                d = pf_put(d, " CPU "); d = ov_ms10(d, seam_cpu_us, seam_cpu_n);   /* average of the samples since the last refresh, 0.1 ms; '-' = none */
                d = pf_put(d, " GPU "); d = ov_ms10(d, seam_gpu_us, seam_gpu_n);   /* (the GPU span arrives two frames late) */
                d = pf_put(d, " MS");
            }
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
    d = pf_put(d, "   (BACK+DOWN: STATS)");
    *d++ = 0;                                               /* lines are NUL separated, the list ends with an empty line */
    return d;
}
void pf_ov_build(void *const *src)
{
    u16 *t, *d;
    u32 t0 = PF_T0(OVL_FMT);                                /* OVL_FMT (dev): the cost of this text build, us (the page does not show it yet; a constant 0 in release) */
    ov_s = src;
    t = d = (u16 *)ov_s[OVS_TEXT];
    if (OV_U8(OVS_SET_STATS)) {                             /* DEBUG STATS: basic lines */
        u32 f = OV_U32(OVS_FPS10);
        d = pf_put(d, "FPS "); d = ov_tenths(d, f);
        d = ov_tag_tears(d);
        if (OV_U8(OVS_SET_STATS) == 1) { d = pf_put(d, "   (BACK+DOWN: STATS)"); *d++ = 0; goto end; }   /* FPS only */
        *d++ = 0;                                           /* end of line 1 */
        d = ov_line2(d);
    }
    d = ov_load_line(d);                                    /* CPU / GPU EST / waits (line 3) */
    if (OV_U8(OVS_SET_PSTATS)) {                            /* PERF STATS: GPU / CPU / sample lines */
        d = ov_gpu_lines(d);
        d = ov_seam_line(d);                                /* rigid counts / skips / CPU / arena / cache (FULL) */
        d = ov_opts_line(d);                                /* PERF OPTS state (FULL only) */
        d = ov_tags_dbg(d);
    } else ov_gpu_clr();                                    /* LIGHT: keep the GPU sums short */
end:
    OV_U32(OVS_VIS_EXP) = 0; OV_U32(OVS_VIS_RAW) = 0;
    *d++ = 0;
    ov_wrap(t);
    if (PF_ON(OVL_FMT)) pf_us[PQ_OVL_FMT] = pf_to_us(pf_now() - t0);
}
#pragma GCC pop_options
