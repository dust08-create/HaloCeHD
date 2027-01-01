/* pf_ov.c - the stats overlay TEXT formatter (profiling module, S5a #349 of #342; docs/modules/profiling.md).
 * Was src/asm/61_stats.asm stats_build / st_wrap / put_* and 47_waits_limiter.asm stats_load_line: the SAME text in every flavour and tier, byte for byte
 * (emu_ovfmt replays the recorded inputs on the real formatter and compares with the text main produced). The asm keeps stats_tick (the 1 s clock),
 * the draw (dbg_draw_overlay: one SET_DRAW_MODE + TEXT_RENDER per line) and the data it owns; pf_ov_build reads and clears that data through the table
 * stats_build (61_stats.asm) passes: one pointer per asm-owned variable, in the order of the OVS_ enum below. Levels (D-arch-150): set_stats is the TOP level (menu, saved):
 * 0 OFF, 1 FPS, 2 DETAILED, 3 DEV (dev flavours only); pf_ov_lv is the LIVE level BACK+DOWN cycles from OFF up to the top (not saved); the asm reads pf_ov_lv as st_lv.
 * set_pstats (the GPU / CPU phase markers, the culler test recorder) is on only at the DEV level (release --dbg-stats: DETAILED; plain release: never). Lines are NUL separated, an empty line ends the list.
 * S5b (#350): the TIMINGS and event counts come from the profiling module's rows (src/pf_q.h: PACE_WAIT, GPU_BUSY, GPU_SPAN, GPU_PERIOD, GPU_PHASE, OVL_CPU, OVL_GPU, MK, UPSC (the page column of
 * GPU_PHASE), the idle split in the ATTR line); the state fields (resolution, AA, DYN, memory, culler counts) stay read from their owners (D-arch-112), and so do the
 * waits and clocks of the load line that S5c replaces (g_ld_*, g_vw_cyc, g_xs_*). Each line says which pf row it shows in docs/modules/profiling.md.
 * The text is rebuilt once a second, so nothing here is hot (SIMD: rejected). Include after seam.c / telem.c (the sources it reads are C globals). */
#include "pf_contract.h"                                  /* #477 Phase B2b: pf_ov_state_t snapshot contract */
#pragma GCC push_options
#pragma GCC optimize("Os")                                /* cold: once a second, size over speed (as the file layer in helpers.h) */
#if defined(PFDBG) && (defined(TELEM) || defined(PLAYTEST))
u8 ov_rel;                                                /* dev --dbg-stats images: a poke of 1 drops the DEV and detail lines of the debug page (the old release-tier cost measurement, #351) for the hardware cost measurement of the release FULL page (#351) */
#define OV_DETAIL 1                                       /* the dev detail lines (ov_n_detail) and everything only they read */
#else
#define ov_rel 0
#endif
#if defined(TELEM) || defined(PLAYTEST)
#define OV_TOP 3u                                         /* the highest level of the build: DEV */
#define OV_PS_LV 3u                                       /* the level that turns set_pstats on */
#else
#define OV_TOP 2u                                         /* release: DETAILED */
#ifdef PFDBG
#define OV_PS_LV 2u
#else
#define OV_PS_LV 0xFFu                                    /* plain release: no profiler markers at any level */
#endif
#endif
#if defined(PFDBG) || defined(TELEM) || defined(PLAYTEST)
#define OV_DEVLINES 1                                     /* the lines of the top level: build tag, (telem) xl link, (--dbg-stats) the debug page */
#endif
#define OV_HINT_TICKS 4u                                  /* the hint stays up for 3 to 4 s: the forced build at the change, then a decrement per 1 s build */
#ifndef OV_TEST_LINES
#define OV_TEST_LINES(d)                                  /* the playtest page's extra lines go here (an empty hook, 0 bytes) */
#endif
#if defined(TELEM) || defined(PLAYTEST)
#define OV_TEXT_N 4096u                                   /* wchars of the text buffer and of the wrap buffer (dev/playtest: full debug lines) */
#else
#define OV_TEXT_N 2048u                                   /* release (incl. --dbg-stats): <= 13 lines (~1,100 wchars), 2048 keeps ~2x headroom */
#endif
#define OV_PH 25u                                         /* 40_gpu_timing.asm GM_PH: fine GPU phases; the CPU / GPU sums have GM_PH + 5 slots (UPSC / IDLE / CULL / OSH / GEAA: PF_GPH_N) */
_Static_assert(OV_PH + 5u == PF_GPH_N && OV_PH + 0u == PF_GPH_UPSC && OV_PH + 1u == PF_GPH_IDLE && OV_PH + 2u == PF_GPH_CULL && OV_PH + 3u == PF_GPH_OSH && OV_PH + 4u == PF_GPH_GEAA, "pf_ov.c: GPU_PHASE slots");

/* the asm-owned variables, in the order of stats_build's table (61_stats.asm stats_build.src) */
enum {
    OVS_LV, OVS_SET_PSTATS, OVS_TEXT, OVS_FPS10, OVS_TEARS, OVS_IPK, OVS_MMSTATS, OVS_RES_W, OVS_RES_H, OVS_CUR_MS, OVS_RES_CUR,
    OVS_GT_FRAMES, OVS_TSC_US, OVS_VSYNC, OVS_PHYS,
    OVS_LSC_N, OVS_LSC_C, OVS_LSC_K, OVS_LGT_T, OVS_LGT_US, OVS_LGT_M, OVS_LGT_N, OVS_OCC_ON,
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
#define OV_EST (pf_gpu_meas && pf_gpu_busy_last)          /* the busy ESTIMATE exists: the label says EST (else the measured span) */


static u32 ov_sm_runs;                                    /* seam_runs at the last refresh (was st_sm_runs) */

/* ---- text ------------------------------------------------------------------------------------------------------------------------------- */
static u16 *ov_dec(u16 *d, u32 v)
{
    char b[10]; u32 n = 0;
    do { b[n++] = (char)('0' + v % 10u); v /= 10u; } while (v);
    while (n) *d++ = (u16)b[--n];
    return d;
}
static u16 *ov_tenths(u16 *d, u32 t) { d = ov_dec(d, t / 10u); *d++ = '.'; return ov_dec(d, t % 10u); }
#ifdef PFDBG
static u16 *ov_us(u16 *d, u32 us) { return ov_tenths(d, us / 100u); }   /* put_us_ms_w: us -> 'ms.d' (truncated) */
#endif
__attribute__((noinline)) static u16 *ov_sl(u16 *d, const char *s, u32 v) { return ov_dec(pf_put(d, s), v); }            /* SR_VAL: label + number */
#ifdef PFDBG
static u16 *ov_pair(u16 *d, const char *s, u32 a, u32 b) { d = ov_sl(d, s, a); *d++ = '/'; return ov_dec(d, b); }   /* OV_PAIR */
static u32 ov_nv2a_mhz(void)                              /* the NV2A core clock from its PLL: 16.6667 MHz * N / (M << P) */
{
    u32 v = *(volatile u32 *)0xFD680500u, m = v & 0xFFu;
    if (!m) return 0u;
    m <<= (v >> 16) & 7u;
    return (((v >> 8) & 0xFFu) * 16667u / m + 500u) / 1000u;
}

#endif
#ifdef OV_DETAIL
static u32 ov_avg(u32 sum, u32 k, u32 n) { return k ? sum / k / n : 0u; }   /* .avg: a TSC sum over n frames -> us per frame */
static u32 ov_gg_us = 0xFFFFFFFFu;                       /* the GEAA GPU span of the last second, us (line 2 of the old page; a dev detail of the new one): set by ov_line2 before it clears the sums, none = 0xFFFFFFFF */
/* GCC pads every array of 32 B or more to 32 B on x86 unless an alignment is stated (as ui_opts.c): the arrays below ask for
 * their element alignment only; none of them is touched by an aligned SSE load or store. */
static const char *const ov_fine[] __attribute__((aligned(4))) = {                    /* names of the fine phases 5..21 (FLR / LIT / WLDN / FX detail lines) */
    "FLR ", "  LGT ", "  DEC1 ", "  DIFF ", "  DEC2 ", "  SPEC ", "SPLM ", "  RMASK ", "  BMIRR ", "  REFL ", "  TRS ", "  FOG ",
    "FXP ", "  TR1 ", "  DETOBJ ", "  TR2 ", "  PFOG " };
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

#endif                                                    /* OV_DETAIL */
/* ---- wrap (was st_wrap): #1411 exact ui\small_ui font-tag character_width wrap up to (x1 - 16) UI units (8 px L/R margin).
 * 128-byte power-of-two table (0x00..0x7F) dumped verbatim from stock Halo CE ui\small_ui (+0x80 characters[].character_width):
 * branchless single-load ov_gw[ch & 127u] guarantees pixel-exact line fill up to ~98% width with zero clipping! -------- */
static const u8 ov_gw[128] __attribute__((aligned(4))) = {
    /* 0x00..0x1F: control chars */
    0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
    0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
    /* 0x20..0x2F: ' ' ! " # $ % & ' ( ) * + , - . / */
    4,3,7,10,8,13,9,6,5,5,7,8,3,5,3,6,
    /* 0x30..0x3F: 0 1 2 3 4 5 6 7 8 9 : ; < = > ? */
    9,6,9,9,10,9,9,8,9,9,3,3,6,7,6,8,
    /* 0x40..0x4F: @ A B C D E F G H I J K L M N O */
    11,10,10,9,10,8,7,10,10,4,9,9,8,11,10,10,
    /* 0x50..0x5F: P Q R S T U V W X Y Z [ \ ] ^ _ */
    9,10,10,9,9,11,9,12,9,10,9,5,6,4,8,7,
    /* 0x60..0x6F: ` a b c d e f g h i j k l m n o */
    5,8,8,7,9,7,5,9,9,4,5,7,4,12,8,8,
    /* 0x70..0x7F: p q r s t u v w x y z { | } ~ . */
    8,9,6,8,6,9,7,11,7,8,7,6,4,5,8,6
};
static inline u32 ov_ch_w(u16 ch)
{
    u32 m = -(u32)(ch < 128u);
    return ((u32)ov_gw[ch & 127u] & m) | (9u & ~m);
}
static void ov_wrap(u16 *text)
{
    u32 x1 = OV_U32(OVS_X1), m = -(u32)(x1 > 336u), lim = ((x1 - 16u) & m) | (320u & ~m), cnt, i;
    u16 *wb = (u16 *)ov_s[OVS_WBUF], *s = text, *o = wb, *e = wb + (OV_TEXT_N - 8u), *c, *sp;

    while (*s) {                                           /* an empty line ends the text */
        u32 w = 0;
        for (;;) {
            c = s; sp = 0;                                /* scan up to pixel limit (or NUL), remember last space */
            for (;;) {
                if (!*c) {                                /* the rest of the line fits: copy it with its NUL */
                    do { if (o >= e) goto end; *o++ = *s++; } while (s[-1]);
                    goto next;
                }
                if (*c == ' ') sp = c;
                w += ov_ch_w(*c);
                c++;
                if (w > lim) break;
            }
            if (sp && sp != s) c = sp; else c--;          /* too long: break at the last space (or hard at the limit) */
            while (s < c) { if (o >= e) goto end; *o++ = *s++; }
            *o++ = 0;                                     /* end this output line */
            while (*s == ' ') s++;                        /* skip the spaces at the break */
            if (!*s) { s++; goto next; }                  /* (the line ended right after the break) */
            if (o >= e) goto end;
            *o++ = ' '; *o++ = ' '; *o++ = ' '; *o++ = ' ';   /* continuation indent: 4 spaces */
            w = 16u;                                      /* 4 spaces * 4 UI units (exact ui\small_ui space width) */
        }
    next:;
    }
end:
    *o++ = 0; *o++ = 0;
    cnt = (u32)(o - wb);
    for (i = 0; i < cnt; i++) text[i] = wb[i];       /* copy back */
}

/* ---- the whole text: tier FPS / LIGHT lines, then the load line and (FULL) the phase / GEAA / OPTS / OCC / tags lines -> st_text (was stats_build) ------------ */
static u16 *ov_line2(u16 *d)                            /* size, AA by name, dynamic resolution */
{
    u32 ms = OV_U32(OVS_CUR_MS), smp = ((ms >> 4) & 0xFu) * (ms & 0xFu), runs = seam_runs, adv = runs != ov_sm_runs;
    d = ov_dec(d, OV_U32(OVS_RES_W)); *d++ = 'x'; d = ov_dec(d, OV_U32(OVS_RES_H));
    d = pf_put(d, "  ");                                    /* AA mode by name */
#ifdef OV_DETAIL
    ov_gg_us = 0xFFFFFFFFu;
#endif
    ov_sm_runs = runs;                                      /* seam_runs advanced since the last refresh (SEAM really drew; seam.c counts while an overlay is shown)? */
    if (smp < 2u) {
        if (!g_seam_menu) d = pf_put(d, "NO AA");           /* 1 sample (or 0 = none) */
        else {                                              /* GEAA on; SKIP = it did not draw since the last refresh */
            d = pf_put(d, adv ? "GEAA" : "GEAA SKIP");
            if (adv && seam_part) d = pf_put(d, " PARTIAL");   /* the live set is an incremental (fallback) one, not the BSP precompute */
#ifdef OV_DETAIL
            ov_gg_us = (adv && seam_gpu_n) ? seam_gpu_us / seam_gpu_n : 0xFFFFFFFFu;
#endif
            seam_cpu_us = 0; seam_cpu_n = 0; seam_gpu_us = 0; seam_gpu_n = 0;
        }
    } else {                                                /* D3DMULTISAMPLE: 0x1000 MS / 0x2000 SS, bits 4-7 x bits 0-3 = samples, 0x100 quincunx, 0x200 gaussian */
        d = pf_put(d, (ms & 0x2000u) ? "SSAA " : "MSAA "); d = ov_dec(d, smp); *d++ = 'X';
        if ((ms & 0x20FFu) == 0x2021u) d = pf_put(d, " H");   /* 2-sample supersample: which axis (H = 0x2021, V = 0x2012) */
        else if ((ms & 0x20FFu) == 0x2012u) d = pf_put(d, " V");
        if (ms & 0x100u) d = pf_put(d, " Q");
        if (ms & 0x200u) d = pf_put(d, " G");
    }
    {   /* #1124/#1286/#1353: active diffuse-only Stage 0 texture filtering mode + mip bias readout */
        if (g_tfl_cur.s0 > 1u) {
            d = pf_put(d, "  AF ");
            d = ov_dec(d, g_tfl_tap_label[g_tfl_cur.s0]); *d++ = 'X';
            d = pf_put(d, g_tfl_cur.tri ? " TRI" : " BIL");
        } else {
            d = pf_put(d, g_tfl_cur.tri ? "  TRI" : "  BIL");
        }
        /* #1349/#1374: show stock 0.0 mip bias cleanly */
        d = pf_put(d, " +0.0");
    }
    return d;                                               /* the caller adds the rest and ends the line */
}
/* S5e (#381, D-arch-115/116/117): the RELEASE page is 3 lines (L1 FPS + state, L2 CPU = work | WAIT GPU, IDLE, L3 GPU = phases | STARVE PACE FLIP) in every flavour and tier; a
 * --dbg-stats build (PFDBG, flavour.rs) adds the old state / load / bucket / phase / idle / culler lines and, in the dev flavours, the detail lines.
 * ---- the NEW page (S5c, #351 of #342; D-arch-110..114). Every TIMING is the window mean of a pf row over the last closed 500 ms window ('-' until one closed, or until a GPU read-back sample
 * came in for the sample rows: pf_gnw); the state fields (resolution, AA, DYN, memory, culler counts, A/B slots, the build tag) are read from their owners (D-arch-112). */
#define OV_W(q) pf_mean[PQ_##q]
static u16 *ov_dash(u16 *d) { *d++ = '-'; return d; }
static u16 *ov_wms(u16 *d, u32 us) { return pf_win ? pf_ms(d, us) : ov_dash(d); }                  /* a per-frame row: the window mean, ms 0.1 */
static u16 *ov_gms(u16 *d, u32 us) { return (pf_win && pf_gnw) ? pf_ms(d, us) : ov_dash(d); }      /* a sample row: the mean over the window's GPU read-back samples */
#define ov_lab(d, s, us) ov_wms(pf_put((d), (s)), (us))   /* (a macro: as a function it was byte for byte ov_sl, gate integ dupbin) */
#define ov_glab(d, s, us) ov_gms(pf_put((d), (s)), (us))   /* (a macro: as a function it was byte for byte ov_lab) */
#ifdef PFDBG
static u16 *ov_pct(u16 *d, u32 v, u32 fr, u32 ok)                                                 /* v as a percentage of the frame (the window means) */
{
    u32 p;
    if (!ok || !pf_win || !fr) return ov_dash(d);
    p = v * 100u / fr;
    d = ov_dec(d, p > 999u ? 999u : p); *d++ = '%';
    return d;
}
#endif
static u16 *ov_ph(u16 *d, const u32 *a, const char *nm, u32 first, u32 cnt)                         /* a GPU phase column: the window mean of GPU_PHASE (summed phases) of the GPU (pf_wph_us) or CPU (pf_wph_cpu) column */
{
    u32 s = 0, j;
    d = pf_put(d, nm);
    for (j = 0; j < cnt; j++) s += a[first + j];
    return ov_gms(d, s);
}
/* MEM (D-arch-150/151, #467): the used / total a release build would show. used_all = pages in use = total - available; the dev term = the dev / playtest memory
 * (dv_mem live bytes + the dev image's extra bytes, 4 KB pages: memory.md) and is the constant 0 in release; top FREE = total - (used_all - dev) clamped at 0 (#647), total = the budget while the wall is up. */
#if defined(TELEM) || defined(PLAYTEST)
#define OV_DEV_PG ((dv_mem + dv_img + 0xFFFu) >> 12)   /* occ_rec is now booked directly in dv_mem via dv_pool_alloc/dv_pool_free (#1206 Slice 3) */
#else
#define OV_DEV_PG 0u
#endif
#define OV_USED_ALL (OV_A32(OVS_MMSTATS)[1] - OV_A32(OVS_MMSTATS)[2])   /* pages in use (a macro: no symbol of its own in release) */
static u16 *ov_mb(u16 *d, u32 pg) { return ov_tenths(d, (pg * 10u) >> 8); }                                 /* pages -> MB.x */
#if defined(PLAYTEST) || defined(TELEM)
/* OV_FREE_FMT_BEGIN (tools/hosttest/sim64_zero_margin_test.go compiles this block) */
/* #1472: Zero-float, zero-64-bit-div signed KiB -> "[-]M.T" formatter (negative values ceiling-round so any spill displays <= -0.1, never -0.0). */
static u16 *ov_put_signed_mb1(u16 *d, s32 kb)
{
    u32 akb, mb, rem, tenth;
    if (kb < 0) {
        *d++ = '-';
        akb = (u32)(-kb);
        mb = akb >> 10;
        rem = akb & 1023u;
        tenth = (rem * 10u + 1023u) >> 10;
        if (tenth >= 10u) { mb++; tenth = 0u; }
    } else {
        akb = (u32)kb;
        mb = akb >> 10;
        tenth = ((akb & 1023u) * 10u) >> 10;
    }
    d = ov_dec(d, mb);
    *d++ = '.';
    return ov_dec(d, tenth);
}
static u16 *ov_hex16(u16 *d, u32 v)
{
    u32 sh = 12u;
    if (v > 0xFFFFu) sh = 28u;
    for (;;) {
        u32 nib = (v >> sh) & 0xFu;
        *d++ = (u16)(nib < 10u ? ('0' + nib) : ('A' + nib - 10u));
        if (!sh) break;
        sh -= 4u;
    }
    return d;
}
/* OV_FREE_FMT_END */
/* #1411: XCRSWAP (Xbox Compressed RAM Swap) top-line readout: physical(effective)MB (0 B release, 0 branches). */
static u16 *ov_xcrswap_fmt(u16 *d, const oxos_kern_prof_t *kp)
{
    u32 pt = pf_xcrswap_phys_tenths(kp->zram_stored_b);
    u32 et = pf_xcrswap_eff_tenths(kp->zram_pages);
    d = pf_put(d, " XCRSWAP ");
    d = ov_tenths(d, pt);
    *d++ = '(';
    d = ov_tenths(d, et);
    return pf_put(d, ")MB");
}
#endif
#if defined(TELEM) || defined(DBG_STATS)
static u16 *ov_ph_head(u16 *d, const u32 *a, const char *nm)   /* #1455: explicit 1:1 profiler phase columns CLR .. SCOPE (no PRE collapsing; GEAA split out of SUN) */
{
    static const struct { const char *nm; u8 first, cnt; } col[] __attribute__((aligned(4))) = {
        { 0, 0, 1 }, { " SKY ", 1, 1 }, { " PREP ", 2, 1 }, { " OBJ ", 3, 1 }, { " BSP1 ", 4, 1 },
        { " FLR ", 5, 1 }, { " SHD ", PF_GPH_OSH, 1 }, { " LIT ", 6, 5 }, { " WLDN ", 11, 6 }, { " FX ", 17, 5 },
        { " SUN ", 22, 1 }, { " GEAA ", PF_GPH_GEAA, 1 }, { " SCOPE ", 23, 1 } };
    u32 i;
    for (i = 0; i < sizeof col / sizeof col[0]; i++) d = ov_ph(d, a, col[i].nm ? col[i].nm : nm, col[i].first, col[i].cnt);
    return d;
}
#endif
static u16 *ov_n_l1(u16 *d, u32 lv)                     /* line 1: FPS only at the FPS level (D-arch-150), then at DETAILED the state the release page keeps: resolution, AA, VSYNC mode, displayed (output) resolution */
{
    const u32 *ph = OV_A32(OVS_PHYS);                       /* g_cur_physW / g_cur_physH: the frame buffers in use */
    u32 vs = OV_U8(OVS_VSYNC);
    d = pf_put(d, "FPS "); d = ov_tenths(d, OV_U32(OVS_FPS10));
    if (lv < 2u) { *d++ = 0; return d; }
    d = pf_put(d, "  ");
    d = ov_line2(d);
    if (vs > 2u) vs = 0u;
    d = pf_put(d, vs == 1u ? "  VSYNC SOFT" : vs == 2u ? "  VSYNC ADAPTIVE" : "  VSYNC ON");
    d = pf_put(d, "  OUT "); d = ov_dec(d, ph[0]); *d++ = 'x'; d = ov_dec(d, ph[1]);
#if defined(PLAYTEST) || defined(TELEM)
    {   /* #1472: exact retail-equivalent free RAM; goes negative (e.g. FREE -13.5/64MB) when 64MB SIM spills. */
        u32 tp = OV_A32(OVS_MMSTATS)[1], av = OV_A32(OVS_MMSTATS)[2];
        u32 sim64_on = (u32)(set_sim64 != 0u && !g_ram64);
        u32 cap_kb = (g_ram64 || sim64_on) ? 65536u : (tp << 2);
        u32 rel_kb = mem_sim64_rel_used_kb(tp, av);
        s32 free_kb = (s32)cap_kb - (s32)rel_kb;
        d = pf_put(d, "  FREE "); d = ov_put_signed_mb1(d, free_kb); d = ov_sl(d, "/", cap_kb >> 10); d = pf_put(d, "MB");
    }
    d = ov_xcrswap_fmt(d, pf_kp_ptr);
#else
    { u32 tp = OV_A32(OVS_MMSTATS)[1], af = mem_arena_free_bytes() >> 12, u = OV_USED_ALL > af ? OV_USED_ALL - af : 0u; d = pf_put(d, "  FREE "); d = ov_mb(d, tp > u ? tp - u : 0u); d = ov_sl(d, "/", tp >> 8); d = pf_put(d, "MB"); }
#endif
    if (g_thermal_ptr) {
        const volatile u8 *th = (const volatile u8 *)g_thermal_ptr;
        if (*(const volatile u32 *)th == 0x31543748u && (*(const volatile u32 *)(th + 0x2Cu) & 1u)) {
            d = ov_sl(d, "  CPU ", th[0x08]); *d++ = 'C';
            d = ov_sl(d, " MB ", th[0x09]); *d++ = 'C';
            if (th[0x0A]) { d = ov_sl(d, " HDD ", th[0x0A]); *d++ = 'C'; }
            d = ov_sl(d, " FAN ", (u32)th[0x0B] * 2u); *d++ = '%';
        }
    }
    *d++ = 0;
    return d;
}
static u16 *ov_buckets(u16 *d, const char *tick)          /* the CPU work buckets TICK .. REST (they sum to the CPU total) */
{
    static const struct { const char *nm; u8 q; } row[] __attribute__((aligned(4))) = {
        { 0, PQ_TICK }, { " (AI ", PQ_AI }, { " OBJ ", PQ_OBJ }, { " FX ", PQ_FXF }, { " GEAA ", PQ_SEAM },
        { " CULL ", PQ_CULL }, { " IP ", PQ_IP }, { " REND ", PQ_REST }
#if defined(PLAYTEST) || defined(TELEM)
        , { " KRN_MM ", PQ_KERN_MM }, { " XCRSWAP ", PQ_KERN_ZRAM }, { " KRN_IRQ ", PQ_KERN_IRQ }
#endif
    };
    u32 i;
    for (i = 0; i < sizeof row / sizeof row[0]; i++) {
        d = ov_lab(d, row[i].nm ? row[i].nm : tick, pf_mean[row[i].q]);
        if (i == 2u) *d++ = ')';
    }
    return d;
}
static u16 *ov_n_l2(u16 *d)                               /* CPU: total, work buckets, WAIT GPU (incl. FLARE sub-wait), and IDLE = intentional pacing/vsync slack (#1225) */
{
    d = ov_lab(d, "CPU ", OV_W(FRAME_CPU)); d = pf_put(d, " =");
    d = ov_buckets(d, " TICK ");
    d = ov_lab(d, " | WAIT GPU ", OV_W(GPU_WAITED));
    d = ov_lab(d, " (FLARE ", OV_W(FLARE_WAIT)); *d++ = ')';
    d = ov_wms(pf_put(d, " IDLE "), OV_W(PACE_WAIT) + OV_W(VBL_WAIT));
    *d++ = 0;
    return d;
}
/* OV_STARVE_PH_BEGIN (tools/hosttest/res_1080i_field_test.go compiles this block directly) */
static const char *ov_starve_ph(u32 wk)                     /* #1225/#1453/#1455: exact profiler phase bucket name of worst GPU starve gap (pf_gi_wk) */
{
    static const char *const k_starve_nm[30] __attribute__((aligned(4))) = {
        "CLR", "SKY", "PREP", "OBJ", "BSP1", "FLR",
        "LIT", "LIT", "LIT", "LIT", "LIT",
        "WLDN", "WLDN", "WLDN", "WLDN", "WLDN", "WLDN",
        "FX", "FX", "FX", "FX", "FX",
        "SUN", "SCOPE", "HUD",
        0, 0, 0,
        "SHD", "GEAA"
    };
    if (wk < 30u) return k_starve_nm[wk];
    return wk == 0xFEu ? "IFRM" : wk == 0xFFu ? "LIM" : 0;
}
/* OV_STARVE_PH_END */
_Static_assert(PF_GPH_N == 30u, "pf_ov.c: ov_starve_ph table size");
static u16 *ov_starve_tag(u16 *d)
{
    const char *nm;
    if (pf_win && pf_gnw && OV_W(GPU_STARVE) >= 500u && (nm = ov_starve_ph(pf_gi_wk)) != 0) {
        d = pf_put(d, " ("); d = pf_put(d, nm); *d++ = ')';
    }
    return d;
}
/* #1349/#1286/#1455: display every profiler phase 1:1 with zero PRE collapsing and subsections in ()
 * (wrapped cleanly by ov_wrap within st_x1): CLR, SKY, PREP, OBJ, BSP1, FLR (0x60560 only), SHD (0x5B710 only),
 * LIT (LGT/DEC1/DIFF/DEC2/SPEC), WLDN (SPLM/RMASK/BMIRR/REFL/TRS/FOG), MIRR, FX (FXP/TR1/DETOBJ/TR2/PFOG),
 * POST (SUN/GEAA/SCOPE), HUD, PRES, CULL, TFILT | STARVE/PACE/FLIP. */
static u16 *ov_n_l3(u16 *d)
{
    const u32 *a = pf_wph_us;
    d = pf_put(d, OV_EST ? "GPU EST " : "GPU "); d = ov_gms(d, OV_W(GPU_BUSY)); d = pf_put(d, " =");
    d = ov_ph(d, a, " CLR ", 0, 1); d = ov_ph(d, a, " SKY ", 1, 1); d = ov_ph(d, a, " PREP ", 2, 1);
    d = ov_ph(d, a, " OBJ ", 3, 1); d = ov_ph(d, a, " BSP1 ", 4, 1);
    d = ov_ph(d, a, " FLR ", 5, 1); d = ov_ph(d, a, " SHD ", PF_GPH_OSH, 1);
    d = ov_ph(d, a, " LIT ", 6, 5);
    d = ov_ph(d, a, " WLDN ", 11, 6);
    d = pf_put(d, " MIRR "); d = ov_gms(d, pf_mean[PQ_GPU_MIRR]);
    d = ov_ph(d, a, " FX ", 17, 5);
    d = pf_put(d, " POST "); d = ov_gms(d, a[22] + a[PF_GPH_GEAA] + a[23]);
    d = pf_put(d, " (SUN "); d = ov_gms(d, a[22]);
    d = pf_put(d, " GEAA "); d = ov_gms(d, a[PF_GPH_GEAA]);
    d = pf_put(d, " SCOPE "); d = ov_gms(d, a[23]); *d++ = ')';
    d = ov_ph(d, a, " HUD ", 24, 1);
    d = pf_put(d, " PRES "); d = ov_gms(d, a[OV_PH] + pf_gpp);
    d = pf_put(d, " CULL "); d = ov_gms(d, pf_mean[PQ_CULL_GPU]);
    d = pf_put(d, " TFILT "); d = ov_gms(d, pf_mean[PQ_TFILT_GPU]);
    d = ov_glab(d, " | STARVE ", OV_W(GPU_STARVE)); d = ov_starve_tag(d);
    d = ov_glab(d, " PACE ", OV_W(GPU_PACE)); d = ov_glab(d, " FLIP ", OV_W(GPU_FLIP));
    *d++ = 0;
    return d;
}
#ifdef PFDBG
static u16 *ov_tag_tears(u16 *d) { return ov_sl(d, " TEARS ", OV_U32(OVS_TEARS)); }   /* #1349: always show TEARS */
static u16 *ov_d_state(u16 *d)                            /* --dbg-stats: FRAME, TEARS, free memory, IPK */
{
    const u32 *mm = OV_A32(OVS_MMSTATS);
    d = ov_lab(d, "DBG FRAME ", OV_W(FRAME_WALL));
    d = ov_tag_tears(d);
    d = pf_put(d, "  FREE "); d = ov_mb(d, mm[2] + (mem_arena_free_bytes() >> 12));   /* kernel + arena free pages -> MB.x */
    d = ov_sl(d, "/", mm[1] >> 8); d = pf_put(d, "MB");    /* total pages -> MB */
    if (OV_U8(OVS_IP_EN)) d = ov_sl(d, "  IPK ", OV_U32(OVS_IPK));
    *d++ = 0;
    return d;
}
static u16 *ov_d_load(u16 *d)                               /* CPU and GPU against the frame, the waits, the bottleneck */
{
    u32 fr = OV_W(FRAME_WALL);
    d = pf_put(d, "CPU "); d = ov_wms(d, OV_W(FRAME_CPU)); *d++ = ' '; d = ov_pct(d, OV_W(FRAME_CPU), fr, 1u);
    d = pf_put(d, OV_EST ? "  GPU EST " : "  GPU "); d = ov_gms(d, OV_W(GPU_BUSY)); *d++ = ' '; d = ov_pct(d, OV_W(GPU_BUSY), fr, pf_gnw);
    d = ov_lab(d, "  WAIT GPU ", OV_W(GPU_WAITED));
    d = ov_lab(d, " (FLARE ", OV_W(FLARE_WAIT)); *d++ = ')';
    d = ov_lab(d, "  PACE ", OV_W(PACE_WAIT));
    d = pf_put(d, pf_mean[PQ_GPU_BUSY] > pf_mean[PQ_FRAME_CPU] ? "  BOUND GPU" : "  BOUND CPU");
    *d++ = 0;
    return d;
}
static u16 *ov_d_cpu(u16 *d)                               /* the CPU buckets (AI, OBJ, FX, GEAA, CULL, IP, LCLIP inside REST) */
{
    d = ov_buckets(d, "TICK ");
    d = ov_lab(d, " (LCLIP ", OV_W(LCLIP)); *d++ = ')';
    *d++ = 0;
    return d;
}
static u16 *ov_phs(u16 *d, const u32 *a, const char *nm)  /* the columns of the GPU line (GPU us) and of the dev CPU-by-phase line (CPU us) */
{
    d = ov_ph_head(d, a, nm);
    d = ov_ph(d, a, " UPSC ", OV_PH, 1);
    return ov_ph(d, a, " HUD ", 24, 1);
}
static u16 *ov_d_gpu(u16 *d)                               /* the GPU phases (GM_* of 40_gpu_timing.asm: explicit CLR SKY PREP .. GLOW) */
{
    d = ov_phs(d, pf_wph_us, "GPU CLR ");
    if (pf_mean[PQ_GPU_MIRR] >= 50u) { d = pf_put(d, " MIRR "); d = ov_gms(d, pf_mean[PQ_GPU_MIRR]); }
    if (pf_mean[PQ_CULL_GPU]) { d = pf_put(d, " CULL "); d = ov_gms(d, pf_mean[PQ_CULL_GPU]); }
    *d++ = 0;
    return d;
}
static u16 *ov_d_idle(u16 *d)                               /* the GPU idle split, the real clocks, the overlay's own cost (and the dev CPU ledger) */
{
    d = ov_glab(d, "IDLE STARVE ", OV_W(GPU_STARVE)); d = ov_starve_tag(d); d = ov_glab(d, " PACE ", OV_W(GPU_PACE)); d = ov_glab(d, " FLIP ", OV_W(GPU_FLIP));
    d = pf_put(d, "  NV2A "); d = ov_dec(d, ov_nv2a_mhz());              /* NV2A core PLL, CPU (TSC) */
    d = pf_put(d, " CPU "); d = ov_dec(d, OV_U32(OVS_TSC_US)); d = pf_put(d, " MHZ");
    d = ov_lab(d, "  OVL CPU ", OV_W(OVL_CPU)); d = ov_glab(d, " GPU ", OV_W(OVL_GPU));
    d = pf_put(d, "  MK "); d = pf_win ? ov_dec(d, OV_W(MK)) : ov_dash(d); d = pf_put(d, "US");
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
static u16 *ov_d_occ(u16 *d)                               /* the culler: counts of the last frame, from occ_last (their owner) */
{
    u32 occ = OV_U8(OVS_OCC_ON);
    d = pf_put(d, occ ? "OCC ON" : "OCC OFF");
    if (occ) {
        d = ov_pair(d, "  OBJ ", occ_last.occl, occ_last.otests);    /* objects hidden / tested */
        d = ov_pair(d, "  PARTS ", occ_last.pocc, occ_last.ptest);   /* model parts hidden / tested */
        d = ov_pair(d, "  TRIS ", occ_last.ptocc, occ_last.ptris);   /* level triangles hidden / tested */
        d = ov_pair(d, "  LGT ", occ_last.lhid, occ_last.ltest);     /* dynamic-light spheres hidden / tested */
        d = ov_sl(d, "  SHD ", occ_last.shdocc);                    /* whole object shadows culled before their caster */
        d = ov_pair(d, "  FXP ", occ_last.fxcull, occ_last.fxpart);  /* transparent model parts hidden / tested */
        d = ov_pair(d, "  PTL ", occ_last.ptlocc, occ_last.ptln);    /* particles hidden / tested */
        d = ov_pair(d, "  DEC ", occ_last.decocc, occ_last.decn);    /* decals hidden / tested */
        if (occ >= 2u) { d = ov_sl(d, "  SKY ", occ_last.sky_n); *d++ = ' '; d = ov_dec(d, occ_last.sky_keep / 10u); *d++ = '%'; }   /* sky rects (kept %) */
    }
    *d++ = 0;
    return d;
}
#ifdef OV_DETAIL
static u16 *ov_n_detail(u16 *d)                           /* dev detail lines: the fine GPU phases, the GEAA counters (D-arch-113), the optimisations' state */
{
    u32 n;
    d = pf_put(d, "LIT "); { u32 i; for (i = 0; i < 6u; i++) d = ov_gms(pf_put(d, ov_fine[i]), pf_wph_us[5u + i]); } *d++ = 0;
    d = pf_put(d, "WLDN "); { u32 i; for (i = 0; i < 6u; i++) d = ov_gms(pf_put(d, ov_fine[6u + i]), pf_wph_us[11u + i]); } *d++ = 0;
    d = pf_put(d, "FX "); { u32 i; for (i = 0; i < 5u; i++) d = ov_gms(pf_put(d, ov_fine[12u + i]), pf_wph_us[17u + i]); } *d++ = 0;
    /* #6/#1225/#1286/#1455 pass visibility: phase 5 pure FLR (0x60560) vs PF_GPH_OSH SHD (0x5B710) vs phase 8 DIFF (0x758E0) */
    d = pf_put(d, "FLR "); d = ov_gms(d, pf_wph_us[5u]);
    d = pf_put(d, "  SHD "); d = ov_gms(d, pf_wph_us[PF_GPH_OSH]);
    d = pf_put(d, "  DIFF "); d = ov_gms(d, pf_wph_us[8u]);
    d = ov_sl(d, "  CUL ", occ_last.shdocc);
    *d++ = 0;
    d = ov_phs(d, pf_wph_cpu, "CPU PH CLR "); *d++ = 0;                /* (the CPU the render submission spent in each GPU phase: explicit CLR SKY PREP .. HUD) */
    d = ov_seam_line(d);
    n = OV_U32(OVS_LSC_N);                                  /* light scissor / light triangle clip / cone counters */
    d = ov_sl(d, "OPTS LSC ", n); *d++ = ' '; d = ov_dec(d, n ? OV_U32(OVS_LSC_C) / n : 0u); *d++ = '%';
    if (OV_U32(OVS_LGT_T) != 0xFFFFFFFFu) {
        *d++ = ' '; *d++ = 'T'; d = ov_tenths(d, OV_U32(OVS_LGT_T)); *d++ = '%'; *d++ = ' '; d = ov_dec(d, OV_U32(OVS_LGT_US)); *d++ = 'U'; *d++ = 'S';
        *d++ = ' '; *d++ = 'M'; d = ov_dec(d, OV_U32(OVS_LGT_M)); *d++ = ' '; *d++ = 'N'; d = ov_dec(d, OV_U32(OVS_LGT_N));
    }
    d = ov_sl(d, "  CONE ", OV_U32(OVS_LSC_K));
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
        static const struct { u8 q; const char *n; } st[] __attribute__((aligned(4))) = {
            { PQ_C87, "C87 " }, { PQ_OFL, " OFL " }, { PQ_TMR, " TMR " }, { PQ_PLYB, " PLYB " }, { PQ_FXT, " FXT " }, { PQ_PCTL, " PCTL " }, { PQ_FP, " FP " },
            { PQ_ENG, " ENG " }, { PQ_HS, " HS " }, { PQ_OLST, " OLST " }, { PQ_PLYA, " PLYA " }, { PQ_HUD, " HUD " }, { PQ_OTYP, " OTYP " },
            { PQ_SND, " SND " }, { PQ_NETG, " NETG " }, { PQ_NETF, " NETF " }, { PQ_DIR, " DIR " }, { PQ_OBSV, " OBSV " } };
        u32 i;
        d = pf_put(d, "SITES ");
        for (i = 0; i < sizeof st / sizeof st[0]; i++) d = ov_lab(d, st[i].n, pf_mean[st[i].q]);
        *d++ = 0;
        {   /* #1058: CPU REST sub-split (task-318 src/dev/prof_subsplit.h); exact sum == REST (us) */
            u32 r_us = pf_us[PQ_REST];
            d = ov_us(pf_put(d, "REST "), r_us);
            d = pf_put(d, " =");
            for (i = 0u; i < H7_PR_COUNT; i++) {
                u32 v = pf_sub_rest_us[i];
                *d++ = ' ';
                d = pf_put(d, h7_prof_rest_label(i));
                *d++ = ' ';
                d = ov_us(d, v);
                if (i == H7_PR_OTHER && h7_prof_sub_pct_x10(v, r_us) == 1000u && r_us)
                    d = pf_put(d, "!");
            }
            *d++ = 0;
        }
        d = ov_lab(d, "CULL RECT ", OV_W(CULL_RECT));
#ifdef DETCTR
        d = ov_lab(d, " TRI ", OV_W(CULL_TRI)); d = ov_lab(d, " RAS ", OV_W(CULL_RAS));
#else
        d = pf_put(d, " TRI/RAS OFF (h7 build --det-ctr)");   /* #779: the sub-timers are a --det-ctr build only; never a 0.0 that looks measured */
#endif
        d = ov_lab(d, " HYB ", OV_W(CULL_HYB));
        d = ov_lab(d, "  GEAA REC ", OV_W(GEAA_REC)); d = ov_lab(d, "  PFOVH ", OV_W(PFOVH));
        d = pf_put(d, "  OVL FMT "); d = ov_us(d, pf_us[PQ_OVL_FMT]);
        *d++ = 0;
    }
#endif
    return d;
}
#endif
#endif                                                    /* PFDBG */
#ifdef OV_DEVLINES
static u16 *ov_dev_mem(u16 *d)                            /* DEV level: MEM ALL (actual total allocated physical RAM) and DEV (isolated 10 MiB dev arena + spill) */
{
#if defined(PLAYTEST) || defined(TELEM)
    u32 tp = OV_A32(OVS_MMSTATS)[1], av = OV_A32(OVS_MMSTATS)[2];
    u32 krnl_kb = tp > av ? ((tp - av) << 2) : 0u;
    u32 idle_kb = mem_arena_free_bytes() >> 10;
    u32 dv_free_kb = g_dv_arena_cap_b > g_dv_arena_used_b ? ((g_dv_arena_cap_b - g_dv_arena_used_b) >> 10) : 0u;
    u32 all_kb = krnl_kb > (idle_kb + dv_free_kb) ? (krnl_kb - idle_kb - dv_free_kb) : 0u;
    u32 dv_used_kb = (g_dv_arena_cap_b ? g_dv_arena_used_b : (dv_mem + dv_img)) >> 10;
    u32 dv_cap_kb = g_dv_arena_cap_b >> 10;
    d = pf_put(d, "MEM ALL "); d = ov_put_signed_mb1(d, (s32)all_kb);
    d = pf_put(d, " DEV "); d = ov_put_signed_mb1(d, (s32)dv_used_kb);
    *d++ = '/'; d = ov_put_signed_mb1(d, (s32)dv_cap_kb); d = pf_put(d, "MB");
    if (set_sim64 && !g_ram64 && g_sim64_spill_b > 0u) {
        d = pf_put(d, " SPILL +"); d = ov_put_signed_mb1(d, (s32)(g_sim64_spill_b >> 10));
        d = pf_put(d, "MB (0x"); d = ov_hex16(d, g_sim64_last_oom_cid); *d++ = ')';
    }
#else
    d = pf_put(d, "MEM ALL "); d = ov_mb(d, OV_USED_ALL); d = pf_put(d, " DEV "); d = ov_mb(d, OV_DEV_PG); d = pf_put(d, "MB");
#endif
    *d++ = 0;
    return d;
}
#if defined(PLAYTEST) && !defined(OWNERTEST)
extern const char *ab_pt_cur_label(void);
#endif
static u16 *ov_dev_tag(u16 *d)                          /* DEV level: the A/B slots and the build tag (was the tail of ov_d_state) */
{
    d = pf_put(d, "BACK+UP:64M SIM");
#if defined(PLAYTEST) && !defined(OWNERTEST)
    d = pf_put(d, "  BACK+L/R ");
    d = pf_put(d, ab_pt_cur_label());
#else
    const u32 *ab = OV_A32(OVS_AB);
    u32 i;
    for (i = 0; i < 2u; i++) {
        if (!ab[2u * i]) continue;
        d = pf_put(d, i ? "  L:" : "  R:"); d = pf_put(d, (const char *)ab[2u * i + 1u]);
        d = pf_put(d, *(const u8 *)ab[2u * i] ? " ON" : " OFF");
    }
#endif
    d = pf_put(d, (const char *)ov_s[OVS_BLD]);
    *d++ = 0;
    return d;
}
#endif
#ifdef TELEM
static u16 *ov_dev_net(u16 *d)                            /* DEV level, telem: the camo switch, the xl link state and the console's address with the request count */
{
    u32 i;
    d = pf_put(d, "CAMO"); d = pf_put(d, cm_on ? " ON" : " OFF");   /* the BACK+L3 test switch (#51, src/dev/camo.c cm_on) */
    if (!xl_heard) d = pf_put(d, "  XBX -");                /* #662: the xl link (the old telem socket's NET state was removed in S9) */
    else if (xl_qhalf < 10u) { d = pf_put(d, "  LINK up "); d = ov_dec(d, xl_qhalf >> 1); *d++ = 's'; }   /* heard within 5 s */
    else { d = pf_put(d, "  LINK quiet "); d = ov_dec(d, xl_qhalf >> 1); *d++ = 's'; }
    if (xl_my_ip) {
        d = pf_put(d, "  IP ");
        for (i = 0; i < 4u; i++) { if (i) *d++ = '.'; d = ov_dec(d, (xl_my_ip >> (8u * i)) & 0xFFu); }
    } else d = pf_put(d, "  NO IP");
    d = ov_sl(d, " R", xl_cnt[0]);                          /* requests received */
    *d++ = 0;
    return d;
}
#endif
static void ov_new_reset(void)                            /* the asm-owned cells nothing shows any more: reset here so they stay bounded; the sample sums stay (window deltas, pf_wsamples) */
{
    OV_U32(OVS_LD_GPU) = 0; OV_U32(OVS_LD_FRAME) = 0; OV_U32(OVS_LD_N) = 0; OV_U32(OVS_GT_FRAMES) = 0;   /* (the VBL_WAIT sum is cleared below; FLARE_WAIT closes per-frame via pf_cyc) */
    pf_ps[PQ_PACE_WAIT] = 0; pf_ps[PQ_OVL_CPU] = 0;
    OV_U32(OVS_LD_VBL) = 0; pf_vbl0 = 0;   /* (the VSYNC sum with its frame-close snapshot; FLARE_WAIT closes per-frame via pf_cyc) */
    OV_U32(OVS_OC_N) = 0; OV_A32(OVS_OC_SUM)[0] = 0; OV_A32(OVS_OC_SUM)[1] = 0; OV_A32(OVS_OC_SUM)[2] = 0; OV_A32(OVS_OC_SUM)[3] = 0;
#if defined(TELEM) || defined(PLAYTEST)
    OV_U32(OVS_LD_DEV_PREV) = dev_total;
#endif
#if !defined(PFDBG) && (defined(TELEM) || defined(PLAYTEST))
    dev_sum_us = 0; dev_n = 0; dev_max_us = 0;               /* (the dev ledger and the GEAA record sums have no reader without the debug lines: keep them bounded) */
    seam_rigid_us = 0; seam_rigid_n = 0; seam_skin_us = 0; seam_skin_n = 0;
#endif
}
static u32 ov_hint;                                       /* ticks of the "BACK+DOWN: cycle stats" hint left (0 = hidden) */
#if defined(TELEM) || defined(PLAYTEST)
#define OV_CRASH_BANNER_TICKS 12u                         /* ~12 s onscreen before auto-dismiss */
u16 g_h7_crash_banner_wstr[128];                          /* dedicated centered banner buffer (61_stats.asm) */
#ifdef TELEM
extern u32 rl_shell_mode;
u32 g_h7_shell_banner_ready;                              /* set to 1 only after L5 shell banner text is written */
#endif
static u32 ov_crash_ticks;
static void ov_crash_banner_update(void)
{
    char cbuf[128];
    u32 n, i;
#ifdef TELEM
    if (rl_shell_mode) {
        static const char sh_msg[] = "H720 DEV RECOVERY SHELL (L5 fails>=3) - awaiting xbx (or power-cycle)";
        g_h7_crash_ui.pending = 1u;
        for (i = 0u; i + 1u < (u32)sizeof(sh_msg) && i < 127u; i++)
            g_h7_crash_banner_wstr[i] = (u16)(u8)sh_msg[i];
        g_h7_crash_banner_wstr[i] = 0u;
        g_h7_shell_banner_ready = 1u;
        return;
    }
    g_h7_shell_banner_ready = 0u;
#endif
    if (set_sim64 && g_sim64_oom_hit) {
        g_sim64_oom_hit -= (u32)(g_sim64_spill_b == 0u && g_sim64_est_rel_kb <= 65536u);
        if (g_sim64_oom_hit) {
            static const char sim_msg[] = "64MB OOM! PRESS SCREENSHOT FOR BUG PACKET";
            for (i = 0u; i + 1u < (u32)sizeof(sim_msg) && i < 127u; i++)
                g_h7_crash_banner_wstr[i] = (u16)(u8)sim_msg[i];
            g_h7_crash_banner_wstr[i] = 0u;
            return;
        }
    }
    if (!g_h7_crash_ui.pending) {
        ov_crash_ticks = 0u;
        g_h7_crash_banner_wstr[0] = 0u;
        return;
    }
    if (!ov_crash_ticks) ov_crash_ticks = OV_CRASH_BANNER_TICKS;
    n = h7_crash_ui_format(cbuf, (u32)sizeof cbuf);
    if (n >= 128u) n = 127u;
    for (i = 0u; i < n; i++) g_h7_crash_banner_wstr[i] = (u16)(u8)cbuf[i];
    g_h7_crash_banner_wstr[n] = 0u;
    if (!--ov_crash_ticks) {
        g_h7_crash_ui.pending = 0u;
        g_h7_crash_banner_wstr[0] = 0u;
    }
}
#endif
static u16 *ov_build_new(u16 *d)
{
    u32 lv = OV_U8(OVS_LV);
#if defined(TELEM) || defined(PLAYTEST)
    ov_crash_banner_update();                             /* #987 PR 3c: centered banner independent of st_text */
#endif
    if (lv) {
        d = ov_n_l1(d, lv);                                 /* FPS: that alone (D-arch-150) */
        if (lv >= 2u) { d = ov_n_l2(d); d = ov_n_l3(d); }   /* DETAILED: top line, CPU line, and wrapped GPU breakdown */
#ifdef OV_DEVLINES
        if (lv >= OV_TOP) {                                 /* the top level of a dev (or --dbg-stats) build */
            d = ov_dev_mem(d); d = ov_dev_tag(d);
#ifdef TELEM
            d = ov_dev_net(d);
#endif
            OV_TEST_LINES(d);
#ifdef PFDBG
            d = ov_d_state(d); d = ov_d_load(d); d = ov_d_cpu(d); d = ov_d_gpu(d); d = ov_d_idle(d); d = ov_d_occ(d);   /* --dbg-stats: the debug lines */
#if defined(TELEM) || defined(PLAYTEST)
            if (!ov_rel) d = ov_n_detail(d);
#endif
#endif
        }
#endif
        if (ov_hint) { d = pf_put(d, "BACK+DOWN: cycle stats"); *d++ = 0; }
    }
    ov_new_reset();
    return d;
}
static void ov_text(void)                                 /* the page -> st_text, wrapped */
{
    u16 *t = (u16 *)ov_s[OVS_TEXT], *d = ov_build_new(t);
    *d++ = 0;
    ov_wrap(t);
}
void pf_ov_build(void *const *src)
{
    u32 t0 = PF_T0(OVL_FMT);                                /* OVL_FMT (dev): the cost of this text build, us (the dev detail line shows it; a constant 0 in release) */
    ov_s = src;
    if (ov_hint) ov_hint--;                                 /* the 1 s builds time the hint */
    ov_text();
    if (PF_ON(OVL_FMT)) pf_us[PQ_OVL_FMT] = pf_to_us(pf_now() - t0);
}

/* ---- the levels (D-arch-150): set_stats = the top (menu), pf_ov_lv = the live level, BACK+DOWN goes from OFF up to the top and back to OFF ------------------------------------- */
u8 pf_ov_lv;                                              /* the live level (asm: st_lv) */
static u8 ov_top = 0xFFu;                                 /* the top level pf_ov_lv last followed (0xFF: none yet) */
static void ov_set_lv(u32 lv)
{
    pf_ov_lv = (u8)lv;
    ov_hint = lv ? OV_HINT_TICKS : 0u;                      /* the hint shows after every change (and on the first page after boot); OFF draws nothing */
}
void pf_ov_sync(void)                                     /* every frame (stats_tier): clamp the top to the build's, follow a change of it (menu, ini, a tool poke), derive set_pstats */
{
    u32 top = set_stats;
    if (top > OV_TOP) { top = OV_TOP; set_stats = (u8)top; }
    if (top != ov_top) { ov_top = (u8)top; ov_set_lv(top); }
    set_pstats = pf_ov_lv == OV_PS_LV;
}
void pf_ov_cycle(void)                                    /* BACK+DOWN: OFF -> FPS -> ... -> top -> OFF; neither set_stats nor the ini is written */
{
    u32 top = set_stats > OV_TOP ? OV_TOP : set_stats;
    ov_set_lv(pf_ov_lv >= top ? 0u : pf_ov_lv + 1u);
    if (ov_s && pf_ov_lv) ov_text();                        /* the new page at once (after a first 1 s build has given the data tables); the hint is not timed by this build */
}

/* #477 Phase B2b: populate pf_ov_state_t window-mean snapshot at a safe point
 * (backbone.md S3.3). Flags: bit 0 = GPU timing estimated (OV_EST),
 * bit 1 = window-mean timing snapshot (frame_id = closed window count pf_win),
 * bit 2 = visible_count/culled_count populated (PFDBG only; 0 means unavailable).
 * rsv_level is always 0. Returns 1 when valid, 0 on NULL. */
#define PF_OV_F_EST        0x01u
#define PF_OV_F_WIN_MEAN   0x02u
#define PF_OV_F_CULL_VALID 0x04u

static u32 pf_sat_add(u32 a, u32 b) { return a > 0xFFFFFFFFu - b ? 0xFFFFFFFFu : a + b; }

u32 pf_ov_snapshot(pf_ov_state_t *out)
{
    u32 fr, cpu, wait;
    u8 fl = (u8)((OV_EST ? PF_OV_F_EST : 0u) | PF_OV_F_WIN_MEAN);
    if (!out) return 0u;
    fr = pf_mean[PQ_FRAME_WALL];
    cpu = pf_mean[PQ_FRAME_CPU];
    wait = pf_sat_add(pf_sat_add(pf_mean[PQ_GPU_WAITED], pf_mean[PQ_PACE_WAIT]), pf_mean[PQ_VBL_WAIT]); /* #1225: FLARE_WAIT is inside GPU_WAITED */
    if (cpu > fr) cpu = fr;
    if (wait > fr) wait = fr;
    out->frame_id = pf_win;
    out->frame_us = fr;
    out->cpu_us = cpu;
    out->gpu_us = pf_mean[PQ_GPU_BUSY];
    out->wait_us = wait;
    if (!pf_cap) {
        out->headroom_us = 0;
    } else if (pf_cap >= fr) {
        u32 d = pf_cap - fr;
        out->headroom_us = d > 0x7FFFFFFFu ? 0x7FFFFFFF : (int32_t)d;
    } else {
        u32 d = fr - pf_cap;
        out->headroom_us = d > 0x7FFFFFFFu ? -0x7FFFFFFF : -(int32_t)d;
    }
#ifdef PFDBG
    out->visible_count = occ_last.otests > occ_last.occl ? occ_last.otests - occ_last.occl : 0u;
    out->culled_count = occ_last.occl;
    fl |= (u8)PF_OV_F_CULL_VALID;
#else
    out->visible_count = 0u;
    out->culled_count = 0u;
#endif
    out->rsv_level = 0u;
    out->flags = fl;
    out->reserved = 0u;
    return (u32)pf_ov_state_valid(out);
}
#pragma GCC pop_options
