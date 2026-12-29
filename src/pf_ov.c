/* pf_ov.c - stats overlay clock, text formatter, proportional line wrapper, and renderer
 * (profiling module, #349 / #350 / #351 / #55 Wave 4; docs/modules/profiling.md).
 * Absorbs retired src/asm/61_stats.asm (stats_tick, mem_query, stats_build, dbg_draw_overlay,
 * OVS_* pointer table, virtual BSS st_frames..st_lbounds + st_wbuf + st_text).
 *
 * Pure integer C (no-sse,no-mmx, -Os): stores unwrapped NUL-separated ASCII lines in st_text
 * (< 4096 B in every flavour; zero st_wbuf copy buffer) and wraps + widens one line at a time
 * directly in dbg_draw_overlay_c using the exact stock ui\small_ui character_width table.
 * Include last in src/occ.c so all C globals are in scope directly. */
#ifdef H7_PF_OV_HOSTTEST
#include <stdint.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int16_t s16;
typedef int32_t s32;
#else
#include "shot_cap.c"                                     /* screenshots, custom key capture, Present-tick dispatch (was 60_debug_tools.asm, #55 Wave 4) */
#include "ini_cfg.c"                                      /* D:\halo_hd.ini parser/serializer (was 60_debug_tools.asm, #55 Wave 4) */
#include "pf_contract.h"                                  /* #477 Phase B2b: pf_ov_state_t snapshot contract */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")                                /* cold: once a second, size over speed */
#endif

/* ---- #1411 exact ui\small_ui font-tag character_width wrap up to (x1 - 16) UI units (8 px L/R margin).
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

/* Stream one wrapped visual line from NUL-separated ASCII buffer (*cursor) into UTF-16 out_w[out_cap].
 * Preserves exact 4-space continuation indent (w = 16 UI units) and space-break semantics of legacy ov_wrap
 * while requiring zero st_wbuf staging buffer and reacting immediately to g_st_x1 changes.
 * Returns 1 when a line was emitted, 0 at end-of-page (empty line). */
static u32 ov_wrap_next_line(const char **cursor, u32 *cont, u32 x1, u16 *out_w, u32 out_cap)
{
    const char *s = *cursor;
    u32 m = -(u32)(x1 > 336u), lim = ((x1 - 16u) & m) | (320u & ~m);
    u32 w = 0u, o = 0u;
    const char *c, *sp;

    if (!s || !*s || out_cap < 2u) return 0u;
    if (*cont) {
        u32 i;
        for (i = 0u; i < 4u && o + 1u < out_cap; i++) out_w[o++] = ' ';
        w = 16u; /* 4 spaces * 4 UI units (exact ui\small_ui space width) */
    }
    c = s;
    sp = 0;
    for (;;) {
        if (!*c) {
            while (s < c && o + 1u < out_cap) out_w[o++] = (u16)(u8)*s++;
            out_w[o] = 0u;
            *cursor = c + 1;
            *cont = 0u;
            return 1u;
        }
        if (*c == ' ') sp = c;
        w += ov_ch_w((u16)(u8)*c);
        c++;
        if (w > lim) break;
    }
    if (sp && sp != s) c = sp;
    else if (c > s + 1) c--;
    while (s < c && o + 1u < out_cap) out_w[o++] = (u16)(u8)*s++;
    out_w[o] = 0u;
    s = c;
    while (*s == ' ') s++;
    if (!*s) {
        *cursor = s + 1;
        *cont = 0u;
    } else {
        *cursor = s;
        *cont = 1u;
    }
    return 1u;
}

#ifndef H7_PF_OV_HOSTTEST

#if defined(PFDBG) && (defined(TELEM) || defined(PLAYTEST))
u8 ov_rel;                                                /* dev --dbg-stats images: a poke of 1 drops the DEV and detail lines of the debug page */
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
#if defined(TELEM) || defined(PLAYTEST) || defined(PFDBG)
#define OV_TEXT_N 2048u                                   /* matches legacy ST_TEXT_N = 2048 chars (half the bytes as ASCII) */
#else
#define OV_TEXT_N 1024u                                   /* plain release: <= 3 lines (~250 chars), 4x headroom */
#endif
#define OV_DYN_MODE 6u                                    /* 00_header.asm DYN_MODE: the DYNAMIC RESOLUTION row of res_modes */
#define OV_PH 25u                                         /* 40_gpu_timing.asm GM_PH: fine GPU phases; the CPU / GPU sums have GM_PH + 3 slots (UPSC / IDLE / CULL: PF_GPH_N) */
#define ST_LINE_H 15u
_Static_assert(OV_PH + 3u == PF_GPH_N && OV_PH + 0u == PF_GPH_UPSC && OV_PH + 1u == PF_GPH_IDLE && OV_PH + 2u == PF_GPH_CULL, "pf_ov.c: GPU_PHASE slots");

/* Direct C-owned stats state (replaces 61_stats.asm virtual BSS + .data + OVS_* table). */
static u32 st_frames, st_t0;
u32 st_fps10, st_ready, st_font_map, st_tears, st_ip;
u32 st_mmstats[9] __attribute__((aligned(4)));
static s32 st_font = -1;
u32 g_st_x1 = 632u;
const char *pf_ov_bld = "";                               /* set once in kernel_init -> s_st_bld */
static char st_text[OV_TEXT_N] __attribute__((aligned(4)));

static const float st_color[4] __attribute__((aligned(4))) = { 1.0f, 1.0f, 1.0f, 0.2f };
static const s16 st_bounds[4] __attribute__((aligned(2))) = { 6, 8, 40, 632 };
static const s16 st_cap_b[2][4] __attribute__((aligned(2))) = { { 220, 120, 260, 632 }, { 333, 374, 387, 1056 } };
#if defined(PLAYTEST) || defined(TELEM)
static const float st_color_red[4] __attribute__((aligned(4))) = { 1.0f, 1.0f, 0.12f, 0.12f };
static const s16 st_crash_b[2][4] __attribute__((aligned(2))) = { { 216, 40, 264, 600 }, { 336, 240, 384, 1040 } };
#endif
#if defined(PLAYTEST) && !defined(SHB_DEV)
static const s16 st_ab_b[2][4] __attribute__((aligned(2))) = { { 428, 100, 450, 632 }, { 652, 240, 678, 1080 } };
#endif
#ifdef SHB_DEV
static const s16 st_shb_b[2][4] __attribute__((aligned(2))) = { { 428, 150, 450, 632 }, { 652, 280, 678, 1080 } };
#endif

extern u32 g_cur_physW, g_cur_physH, g_gt_frames;
extern u32 g_lsc_last_n, g_lsc_last_c, g_lsc_last_k, g_lgt_last_t, g_lgt_last_us, g_lgt_last_m, g_lgt_last_n;
extern u8 g_popts_on, g_ip_en;
extern u32 g_oc_n, g_oc_sum[4], g_ld_gpu, g_ld_frame, g_ld_n;
#if defined(TELEM) || defined(PLAYTEST)
extern u32 ld_dev_prev;
#endif
extern void *ab_slots[4];

#define OV_GN   pf_pn[PQ_GPU_BUSY]                        /* GPU read-back samples: GPU_BUSY and GPU_SPAN */
#define OV_NPER pf_pn[PQ_GPU_PERIOD]
#define OV_EST (gov_gpu_meas && gov_gpu_busy_last)        /* the busy ESTIMATE exists: the label says EST (else the measured span) */

static u32 ov_sm_runs;                                    /* seam_runs at the last refresh */

/* ---- text ------------------------------------------------------------------------------------------------------------------------------- */
static char *ov_dec(char *d, u32 v)
{
    char b[10]; u32 n = 0;
    do { b[n++] = (char)('0' + v % 10u); v /= 10u; } while (v);
    while (n) *d++ = b[--n];
    return d;
}
static char *ov_tenths(char *d, u32 t) { d = ov_dec(d, t / 10u); *d++ = '.'; return ov_dec(d, t % 10u); }
#ifdef PFDBG
static char *ov_us(char *d, u32 us) { return ov_tenths(d, us / 100u); }   /* put_us_ms_w: us -> 'ms.d' (truncated) */
#endif
__attribute__((noinline)) static char *ov_sl(char *d, const char *s, u32 v) { return ov_dec(pf_put(d, s), v); }            /* SR_VAL: label + number */
#ifdef PFDBG
static char *ov_pair(char *d, const char *s, u32 a, u32 b) { d = ov_sl(d, s, a); *d++ = '/'; return ov_dec(d, b); }   /* OV_PAIR */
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
static u32 ov_gg_us = 0xFFFFFFFFu;
static const char *const ov_fine[] __attribute__((aligned(4))) = {
    "FLARE ", "  LIGHTS ", "  DEC1 ", "  ENVSHD ", "  DEC2 ", "  SPEC ", "SPLM ", "  RMASK ", "  MIRR ", "  REFL ", "  TRS ", "  FOG ",
    "PRE ", "  TR1 ", "  WATER ", "  TR2 ", "  PFOG " };
static char *ov_seam_line(char *d)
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
        d = ov_sl(d, " SKIN P/FP ", seam_kst[SK_PARTS]); d = ov_sl(d, "/", seam_kst[SK_FP]);
        d = ov_sl(d, " E ", seam_kst[SK_TEST]); d = ov_sl(d, "/", seam_kst[SK_DRAW]);
        d = pf_put(d, " CPU ");
        d = ov_dec(d, seam_skin_n ? seam_skin_us / seam_skin_n : 0u);
        *d++ = 0;
    }
    seam_rigid_us = 0; seam_rigid_n = 0; seam_skin_us = 0; seam_skin_n = 0;
    return d;
}
#endif                                                    /* OV_DETAIL */

static char *ov_line2(char *d)                            /* size, AA by name, dynamic resolution */
{
    u32 ms = g_cur_ms, smp = ((ms >> 4) & 0xFu) * (ms & 0xFu), runs = seam_runs, adv = runs != ov_sm_runs;
    d = ov_dec(d, (u32)g_res_W); *d++ = 'x'; d = ov_dec(d, (u32)g_res_H);
    d = pf_put(d, "  ");                                    /* AA mode by name */
#ifdef OV_DETAIL
    ov_gg_us = 0xFFFFFFFFu;
#endif
    ov_sm_runs = runs;
    if (smp < 2u) {
        if (!g_seam_menu) d = pf_put(d, "NO AA");
        else {
            d = pf_put(d, adv ? "GEAA" : "GEAA SKIP");
            if (adv && seam_part) d = pf_put(d, " PARTIAL");
#ifdef OV_DETAIL
            ov_gg_us = (adv && seam_gpu_n) ? seam_gpu_us / seam_gpu_n : 0xFFFFFFFFu;
#endif
            seam_cpu_us = 0; seam_cpu_n = 0; seam_gpu_us = 0; seam_gpu_n = 0;
        }
    } else {
        d = pf_put(d, (ms & 0x2000u) ? "SSAA " : "MSAA "); d = ov_dec(d, smp); *d++ = 'X';
        if ((ms & 0x20FFu) == 0x2021u) d = pf_put(d, " H");
        else if ((ms & 0x20FFu) == 0x2012u) d = pf_put(d, " V");
        if (ms & 0x100u) d = pf_put(d, " Q");
        if (ms & 0x200u) d = pf_put(d, " G");
    }
    if (g_res_cur == OV_DYN_MODE && g_dyn_H) {
        d = ov_sl(d, "  DYN ", g_dyn_H); *d++ = '/'; d = ov_dec(d, g_dyn_maxH);
        d = ov_sl(d, " C ", g_dyn_changes);
    }
    {   /* #1124/#1286/#1353: active diffuse-only Stage 0 texture filtering mode + mip bias readout */
        if (g_tfl_cur.s0 > 1u) {
            d = pf_put(d, "  AF ");
            d = ov_dec(d, g_tfl_tap_label[g_tfl_cur.s0]); *d++ = 'X';
            d = pf_put(d, g_tfl_cur.tri ? " TRI" : " BIL");
        } else {
            d = pf_put(d, g_tfl_cur.tri ? "  TRI" : "  BIL");
        }
        static const char *const k_bias_lbl[4] = { " +0.0", " +0.0", " +0.5", " +1.0" };
        d = pf_put(d, k_bias_lbl[g_tfl_cur.bias_idx & 3u]);
    }
    return d;
}

#define OV_W(q) pf_mean[PQ_##q]
static char *ov_dash(char *d) { *d++ = '-'; return d; }
static char *ov_wms(char *d, u32 us) { return pf_win ? pf_ms(d, us) : ov_dash(d); }
static char *ov_gms(char *d, u32 us) { return (pf_win && pf_gnw) ? pf_ms(d, us) : ov_dash(d); }
#define ov_lab(d, s, us) ov_wms(pf_put((d), (s)), (us))
#define ov_glab(d, s, us) ov_gms(pf_put((d), (s)), (us))
#ifdef PFDBG
static char *ov_pct(char *d, u32 v, u32 fr, u32 ok)
{
    u32 p;
    if (!ok || !pf_win || !fr) return ov_dash(d);
    p = v * 100u / fr;
    d = ov_dec(d, p > 999u ? 999u : p); *d++ = '%';
    return d;
}
#endif
static char *ov_ph(char *d, const u32 *a, const char *nm, u32 first, u32 cnt)
{
    u32 s = 0, j;
    d = pf_put(d, nm);
    for (j = 0; j < cnt; j++) s += a[first + j];
    return ov_gms(d, s);
}
#if defined(TELEM) || defined(PLAYTEST)
#define OV_DEV_PG ((dv_mem + dv_img + 0xFFFu) >> 12)
#else
#define OV_DEV_PG 0u
#endif
#define OV_USED_ALL (st_mmstats[1] - st_mmstats[2])
static char *ov_mb(char *d, u32 pg) { return ov_tenths(d, (pg * 10u) >> 8); }
#if defined(PLAYTEST) || defined(TELEM)
/* #1411: XCRSWAP (Xbox Compressed RAM Swap) top-line readout: physical(effective)MB (0 B release, 0 branches). */
static char *ov_xcrswap_fmt(char *d, const oxos_kern_prof_t *kp)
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
#ifdef PFDBG
static char *ov_ph_head(char *d, const u32 *a, const char *nm)
{
    static const struct { const char *nm; u8 first, cnt; } col[] __attribute__((aligned(4))) = {
        { 0, 0, 3 }, { " OBJ ", 3, 1 }, { " WLD1 ", 4, 1 }, { " LIT ", 5, 6 }, { " WLDN ", 11, 6 }, { " FX ", 17, 5 }, { " GLOW ", 22, 2 } };
    u32 i;
    for (i = 0; i < sizeof col / sizeof col[0]; i++) d = ov_ph(d, a, col[i].nm ? col[i].nm : nm, col[i].first, col[i].cnt);
    return d;
}
#endif
static char *ov_n_l1(char *d, u32 lv)
{
    u32 vs = set_vsync;
    d = pf_put(d, "FPS "); d = ov_tenths(d, st_fps10);
    if (lv < 2u) { *d++ = 0; return d; }
    d = pf_put(d, "  ");
    d = ov_line2(d);
    if (vs > 2u) vs = 0u;
    d = pf_put(d, vs == 1u ? "  VSYNC SOFT" : vs == 2u ? "  VSYNC ADAPTIVE" : "  VSYNC ON");
    d = pf_put(d, "  OUT "); d = ov_dec(d, g_cur_physW); *d++ = 'x'; d = ov_dec(d, g_cur_physH);
    { u32 tp = st_mmstats[1], af = mem_arena_free_bytes() >> 12, u = OV_USED_ALL > af + OV_DEV_PG ? OV_USED_ALL - af - OV_DEV_PG : 0u; d = pf_put(d, "  FREE "); d = ov_mb(d, tp > u ? tp - u : 0u); d = ov_sl(d, "/", tp >> 8); d = pf_put(d, "MB"); }
#if defined(PLAYTEST) || defined(TELEM)
    d = ov_xcrswap_fmt(d, pf_kp_ptr);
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
static char *ov_buckets(char *d, const char *tick)
{
    static const struct { const char *nm; u8 q; } row[] __attribute__((aligned(4))) = {
        { 0, PQ_TICK }, { " (AI ", PQ_AI }, { " OBJ ", PQ_OBJ }, { " FX ", PQ_FXF }, { " GEAA ", PQ_SEAM },
        { " CULL ", PQ_CULL }, { " IP ", PQ_IP }, { " GOV ", PQ_GOV }, { " REND ", PQ_REST }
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
static char *ov_n_l2(char *d)
{
    d = ov_lab(d, "CPU ", OV_W(FRAME_CPU)); d = pf_put(d, " =");
    d = ov_buckets(d, " TICK ");
    d = ov_lab(d, " | WAIT GPU ", OV_W(GPU_WAITED));
    d = ov_lab(d, " (FLARE ", OV_W(FLARE_WAIT)); *d++ = ')';
    d = ov_wms(pf_put(d, " IDLE "), OV_W(PACE_WAIT) + OV_W(VBL_WAIT));
    *d++ = 0;
    return d;
}
static const char *ov_starve_ph(u32 wk)
{
    if (wk == 0xFEu) return "INTER";
    if (wk == 0xFFu) return "LIM";
    if (wk < 3u) return "PRE";
    if (wk == 3u) return "OBJ";
    if (wk == 4u) return "WLD1";
    if (wk < 11u) return "LIT";
    if (wk < 17u) return "WLDN";
    if (wk < 22u) return "FX";
    if (wk < 24u) return "GLOW";
    if (wk == 24u) return "HUD";
    return 0;
}
static char *ov_starve_tag(char *d)
{
    const char *nm;
    if (pf_win && pf_gnw && OV_W(GPU_STARVE) >= 500u && (nm = ov_starve_ph(pf_gi_wk)) != 0) {
        d = pf_put(d, " ("); d = pf_put(d, nm); *d++ = ')';
    }
    return d;
}
static char *ov_n_l3(char *d)
{
    const u32 *a = pf_wph_us;
    d = pf_put(d, OV_EST ? "GPU EST " : "GPU "); d = ov_gms(d, OV_W(GPU_BUSY)); d = pf_put(d, " =");
    d = ov_ph(d, a, " PRE ", 0, 3); d = ov_ph(d, a, " OBJ ", 3, 1); d = ov_ph(d, a, " WLD1 ", 4, 1);
    d = ov_ph(d, a, " LIT ", 5, 6);
    d = pf_put(d, " (LGT "); d = ov_gms(d, a[6] + a[10]);
    d = pf_put(d, " FLR "); d = ov_gms(d, a[5]);
    d = pf_put(d, " DIFF "); d = ov_gms(d, a[8]);
    d = pf_put(d, " DEC "); d = ov_gms(d, a[7] + a[9]); *d++ = ')';
    d = ov_ph(d, a, " WLDN ", 11, 6);
    d = pf_put(d, " (MIRR "); d = ov_gms(d, pf_mean[PQ_GPU_MIRR]); *d++ = ')';
    d = ov_ph(d, a, " FX ", 17, 5); d = ov_ph(d, a, " GLOW ", 22, 2);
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
static char *ov_tag_tears(char *d) { return ov_sl(d, " TEARS ", st_tears); }
static char *ov_d_state(char *d)
{
    d = ov_lab(d, "DBG FRAME ", OV_W(FRAME_WALL));
    d = ov_tag_tears(d);
    d = pf_put(d, "  FREE "); d = ov_mb(d, st_mmstats[2] + (mem_arena_free_bytes() >> 12));
    d = ov_sl(d, "/", st_mmstats[1] >> 8); d = pf_put(d, "MB");
    if (g_ip_en) d = ov_sl(d, "  IPK ", st_ip);
    *d++ = 0;
    return d;
}
static char *ov_d_load(char *d)
{
    u32 fr = OV_W(FRAME_WALL);
    d = pf_put(d, "CPU "); d = ov_wms(d, OV_W(FRAME_CPU)); *d++ = ' '; d = ov_pct(d, OV_W(FRAME_CPU), fr, 1u);
    d = pf_put(d, OV_EST ? "  GPU EST " : "  GPU "); d = ov_gms(d, OV_W(GPU_BUSY)); *d++ = ' '; d = ov_pct(d, OV_W(GPU_BUSY), fr, pf_gnw);
    d = ov_lab(d, "  WAIT GPU ", OV_W(GPU_WAITED));
    d = ov_lab(d, " (FLARE ", OV_W(FLARE_WAIT)); *d++ = ')';
    d = ov_lab(d, "  PACE ", OV_W(PACE_WAIT));
    d = pf_put(d, gov_last_bn == 2u ? "  BOUND GPU" : "  BOUND CPU");
    *d++ = 0;
    return d;
}
static char *ov_d_cpu(char *d)
{
    d = ov_buckets(d, "TICK ");
    d = ov_lab(d, " (LCLIP ", OV_W(LCLIP)); *d++ = ')';
    *d++ = 0;
    return d;
}
static char *ov_phs(char *d, const u32 *a, const char *nm)
{
    d = ov_ph_head(d, a, nm);
    d = ov_ph(d, a, " UPSC ", OV_PH, 1);
    return ov_ph(d, a, " HUD ", 24, 1);
}
static char *ov_d_gpu(char *d)
{
    d = ov_phs(d, pf_wph_us, "GPU PRE ");
    if (pf_mean[PQ_GPU_MIRR] >= 50u) { d = pf_put(d, " MIRR "); d = ov_gms(d, pf_mean[PQ_GPU_MIRR]); }
    if (pf_mean[PQ_CULL_GPU]) { d = pf_put(d, " CULL "); d = ov_gms(d, pf_mean[PQ_CULL_GPU]); }
    *d++ = 0;
    return d;
}
static char *ov_d_idle(char *d)
{
    d = ov_glab(d, "IDLE STARVE ", OV_W(GPU_STARVE)); d = ov_starve_tag(d); d = ov_glab(d, " PACE ", OV_W(GPU_PACE)); d = ov_glab(d, " FLIP ", OV_W(GPU_FLIP));
    d = pf_put(d, "  NV2A "); d = ov_dec(d, ov_nv2a_mhz());
    d = pf_put(d, " CPU "); d = ov_dec(d, pf_tsc_us); d = pf_put(d, " MHZ");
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
static char *ov_d_gov(char *d)
{
    u32 i;
    d = pf_put(d, "GOV T "); d = ov_us(d, gov_last_target);
    d = pf_put(d, " C "); d = ov_us(d, gov_last_cpu);
    d = pf_put(d, " G EST "); d = ov_us(d, gov_last_gpu);
    d = pf_put(d, gov_last_bn == 2u ? "  GPU LV " : "  CPU LV ");
    for (i = 1; i < 8u; i++) {
        if (i == 3u) continue;
        d = ov_dec(d, gov_lv[i]);
        if (i != 7u) *d++ = '/';
    }
    d = ov_pair(d, "  P ", gov_probes, gov_kept);
    d = pf_put(d, "  MK "); d = pf_win ? ov_dec(d, OV_W(MK)) : ov_dash(d); d = pf_put(d, "US");
    d = pf_put(d, g_popts_on ? "  AQ ON" : "  AQ OFF");
    *d++ = 0;
    return d;
}
static char *ov_d_occ(char *d)
{
    u32 occ = g_occ_on;
    d = pf_put(d, occ ? "OCC ON" : "OCC OFF");
    if (occ) {
        d = ov_pair(d, "  OBJ ", occ_last.occl, occ_last.otests);
        d = ov_pair(d, "  PARTS ", occ_last.pocc, occ_last.ptest);
        d = ov_pair(d, "  TRIS ", occ_last.ptocc, occ_last.ptris);
        d = ov_pair(d, "  LGT ", occ_last.lhid, occ_last.ltest);
        d = ov_sl(d, "  SHD ", occ_last.shdocc);
        d = ov_pair(d, "  FXP ", occ_last.fxcull, occ_last.fxpart);
        d = ov_pair(d, "  PTL ", occ_last.ptlocc, occ_last.ptln);
        d = ov_pair(d, "  DEC ", occ_last.decocc, occ_last.decstack); *d++ = '/'; d = ov_dec(d, occ_last.decn);
        if (occ >= 2u) { d = ov_sl(d, "  SKY ", occ_last.sky_n); *d++ = ' '; d = ov_dec(d, occ_last.sky_keep / 10u); *d++ = '%'; }
    }
    *d++ = 0;
    return d;
}
#ifdef OV_DETAIL
static char *ov_n_detail(char *d)
{
    u32 n;
    d = pf_put(d, "LIT "); { u32 i; for (i = 0; i < 6u; i++) d = ov_gms(pf_put(d, ov_fine[i]), pf_wph_us[5u + i]); } *d++ = 0;
    d = pf_put(d, "WLDN "); { u32 i; for (i = 0; i < 6u; i++) d = ov_gms(pf_put(d, ov_fine[6u + i]), pf_wph_us[11u + i]); } *d++ = 0;
    d = pf_put(d, "FX "); { u32 i; for (i = 0; i < 5u; i++) d = ov_gms(pf_put(d, ov_fine[12u + i]), pf_wph_us[17u + i]); } *d++ = 0;
    d = pf_put(d, "LIT FLR "); d = ov_gms(d, pf_wph_us[5u]);
    d = pf_put(d, "  DIFF "); d = ov_gms(d, pf_wph_us[8u]);
    d = ov_sl(d, "  CUL ", occ_last.shdocc);
    d = ov_sl(d, "  LOD ", occ_last.shdlod);
    *d++ = 0;
    d = ov_phs(d, pf_wph_cpu, "CPU PH PRE "); *d++ = 0;
    d = ov_seam_line(d);
    n = g_lsc_last_n;
    d = ov_sl(d, "OPTS LSC ", n); *d++ = ' '; d = ov_dec(d, n ? g_lsc_last_c / n : 0u); *d++ = '%';
    if (g_lgt_last_t != 0xFFFFFFFFu) {
        *d++ = ' '; *d++ = 'T'; d = ov_tenths(d, g_lgt_last_t); *d++ = '%'; *d++ = ' '; d = ov_dec(d, g_lgt_last_us); *d++ = 'U'; *d++ = 'S';
        *d++ = ' '; *d++ = 'M'; d = ov_dec(d, g_lgt_last_m); *d++ = ' '; *d++ = 'N'; d = ov_dec(d, g_lgt_last_n);
    }
    d = ov_sl(d, "  CONE ", g_lsc_last_k); d = ov_sl(d, "  SHD LOD ", occ_last.shdlod);
    d = pf_put(d, "  GEAA GPU "); d = ov_gg_us == 0xFFFFFFFFu ? ov_dash(d) : ov_us(d, ov_gg_us);
    d = ov_lab(d, "  WAITS VSYNC ", OV_W(VBL_WAIT)); d = ov_lab(d, " FLARE ", OV_W(FLARE_WAIT));
    *d++ = 0;
    if (g_occ_on) {
        const u32 *sm = g_oc_sum; u32 k = pf_tsc_us, tot;
        n = g_oc_n;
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
    {
        static const struct { u8 q; const char *n; } st[] __attribute__((aligned(4))) = {
            { PQ_C87, "C87 " }, { PQ_OFL, " OFL " }, { PQ_TMR, " TMR " }, { PQ_PLYB, " PLYB " }, { PQ_FXT, " FXT " }, { PQ_PCTL, " PCTL " }, { PQ_FP, " FP " },
            { PQ_ENG, " ENG " }, { PQ_HS, " HS " }, { PQ_OLST, " OLST " }, { PQ_PLYA, " PLYA " }, { PQ_HUD, " HUD " }, { PQ_OTYP, " OTYP " },
            { PQ_SND, " SND " }, { PQ_NETG, " NETG " }, { PQ_NETF, " NETF " }, { PQ_DIR, " DIR " }, { PQ_OBSV, " OBSV " } };
        u32 i;
        d = pf_put(d, "SITES ");
        for (i = 0; i < sizeof st / sizeof st[0]; i++) d = ov_lab(d, st[i].n, pf_mean[st[i].q]);
        *d++ = 0;
        {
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
        d = pf_put(d, " TRI/RAS OFF (h7 build --det-ctr)");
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
static char *ov_dev_mem(char *d)
{
    d = pf_put(d, "MEM ALL "); d = ov_mb(d, OV_USED_ALL); d = pf_put(d, " DEV "); d = ov_mb(d, OV_DEV_PG); d = pf_put(d, "MB");
    *d++ = 0;
    return d;
}
#if defined(PLAYTEST) && !defined(OWNERTEST)
extern const char *ab_pt_cur_label(void);
#endif
static char *ov_dev_tag(char *d)
{
#if defined(PLAYTEST) && !defined(OWNERTEST)
    d = pf_put(d, "BACK+L/R ");
    d = pf_put(d, ab_pt_cur_label());
#else
    const u32 *ab = (const u32 *)ab_slots;
    u32 i;
    for (i = 0; i < 2u; i++) {
        if (!ab[2u * i]) continue;
        d = pf_put(d, i ? "  L:" : "  R:"); d = pf_put(d, (const char *)ab[2u * i + 1u]);
        d = pf_put(d, *(const u8 *)ab[2u * i] ? " ON" : " OFF");
    }
#endif
    d = pf_put(d, pf_ov_bld);
    *d++ = 0;
    return d;
}
#endif
#ifdef TELEM
static char *ov_dev_net(char *d)
{
    u32 i;
    d = pf_put(d, "CAMO"); d = pf_put(d, cm_on ? " ON" : " OFF");
    if (!xl_heard) d = pf_put(d, "  XBX -");
    else if (xl_qhalf < 10u) { d = pf_put(d, "  LINK up "); d = ov_dec(d, xl_qhalf >> 1); *d++ = 's'; }
    else { d = pf_put(d, "  LINK quiet "); d = ov_dec(d, xl_qhalf >> 1); *d++ = 's'; }
    if (xl_my_ip) {
        d = pf_put(d, "  IP ");
        for (i = 0; i < 4u; i++) { if (i) *d++ = '.'; d = ov_dec(d, (xl_my_ip >> (8u * i)) & 0xFFu); }
    } else d = pf_put(d, "  NO IP");
    d = ov_sl(d, " R", xl_cnt[0]);
    *d++ = 0;
    return d;
}
#endif
static void ov_new_reset(void)
{
    g_ld_gpu = 0u; g_ld_frame = 0u; g_ld_n = 0u; g_gt_frames = 0u;
    pf_ps[PQ_PACE_WAIT] = 0u; pf_ps[PQ_OVL_CPU] = 0u;
    pf_ps[PQ_VBL_WAIT] = 0u; pf_vbl0 = 0u;
    g_oc_n = 0u; g_oc_sum[0] = 0u; g_oc_sum[1] = 0u; g_oc_sum[2] = 0u; g_oc_sum[3] = 0u;
#if defined(TELEM) || defined(PLAYTEST)
    ld_dev_prev = dev_total;
#endif
#if !defined(PFDBG) && (defined(TELEM) || defined(PLAYTEST))
    dev_sum_us = 0; dev_n = 0; dev_max_us = 0;
    seam_rigid_us = 0; seam_rigid_n = 0; seam_skin_us = 0; seam_skin_n = 0;
#endif
}
static u32 ov_hint;
#if defined(TELEM) || defined(PLAYTEST)
#define OV_CRASH_BANNER_TICKS 12u
u16 g_h7_crash_banner_wstr[128] __attribute__((aligned(2)));
#ifdef TELEM
extern u32 rl_shell_mode;
u32 g_h7_shell_banner_ready;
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
        g_sim64_oom_hit -= (u32)(g_sim64_est_rel_kb <= 65536u);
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
static char *ov_build_new(char *d)
{
    u32 lv = pf_ov_lv;
#if defined(TELEM) || defined(PLAYTEST)
    ov_crash_banner_update();
#endif
    if (lv) {
        d = ov_n_l1(d, lv);
        if (lv >= 2u) { d = ov_n_l2(d); d = ov_n_l3(d); }
#ifdef OV_DEVLINES
        if (lv >= OV_TOP) {
            d = ov_dev_mem(d); d = ov_dev_tag(d);
#ifdef TELEM
            d = ov_dev_net(d);
#endif
            OV_TEST_LINES(d);
#ifdef PFDBG
            d = ov_d_state(d); d = ov_d_load(d); d = ov_d_cpu(d); d = ov_d_gpu(d); d = ov_d_idle(d); d = ov_d_gov(d); d = ov_d_occ(d);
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
static void ov_text(void)
{
    char *d = ov_build_new(st_text);
    *d++ = 0;
}
static void pf_ov_build_c(void)
{
    u32 t0 = PF_T0(OVL_FMT);
    if (ov_hint) ov_hint--;
    ov_text();
    if (PF_ON(OVL_FMT)) pf_us[PQ_OVL_FMT] = pf_to_us(pf_now() - t0);
}

/* ---- Stock Halo register-ABI shims (replaces 61_stats.asm .draw) ---- */
static inline s32 halo_tag_loaded(u32 tag_class, const char *name)
{
    s32 id;
    u32 d = tag_class, c = (u32)(uintptr_t)name;
    __asm__ __volatile__(
        "pushl %%ecx\n\tmovl $0x035210, %%edx\n\tcall *%%edx"
        : "=a"(id), "+D"(d), "+c"(c) : : "edx", "memory", "cc");
    return id;
}

static inline void halo_set_draw_mode(s32 font, const float *col)
{
    u32 a = (u32)(uintptr_t)col, c = (u32)font;
    __asm__ __volatile__(
        "pushl $0\n\tpushl $0\n\tpushl $-1\n\t"
        "movl $0x04F450, %%edx\n\tcall *%%edx"
        : "+a"(a), "+c"(c) : : "edx", "memory", "cc");
}

static inline void halo_text_render(const s16 *rect, const u16 *wstr)
{
    u32 a = (u32)(uintptr_t)rect, c = (u32)(uintptr_t)wstr;
    __asm__ __volatile__(
        "pushl %%ebx\n\t"
        "pushl %%ecx\n\tpushl $0\n\tpushl $0\n\t"
        "xorl %%ebx, %%ebx\n\t"
        "movl $0x05EAA0, %%edx\n\tcall *%%edx\n\t"
        "popl %%ebx"
        : "+a"(a), "+c"(c) : : "edx", "memory", "cc");
}

static void ov_draw_one(const u16 *wstr, const s16 *rect, const float *col)
{
    u32 tag_arr = *(volatile const u32 *)0x39CE24u;
    if (tag_arr != st_font_map) {
        st_font_map = tag_arr;
        st_font = halo_tag_loaded(0x666F6E74u, "ui\\small_ui");
    }
    if (st_font != -1) {
        halo_set_draw_mode(st_font, col);
        halo_text_render(rect, wstr);
    }
}

#ifdef PLAYTEST
/* Helper for remaining 64_playtest.asm pt_draw (0 B release). */
void ov_draw_str_c(const u16 *wstr, const s16 *rect)
{
    ov_draw_one(wstr, rect, st_color);
}
#endif

/* 1 Hz stats clock, memory query, and text rebuild (replaces 61_stats.asm stats_tick / mem_query / stats_build). */
void stats_tick_c(void)
{
    u32 now = ((u32 (*)(void))0x013030u)();               /* HALO_GETTICKCOUNT (PIT ms) */
    st_frames++;
    if (!st_t0) {
        st_t0 = now;
        st_frames = 0u;
        return;
    }
    {
        u32 dt = now - st_t0;
        if (dt < 1000u) return;
        st_t0 = now;
        st_fps10 = (st_frames * 10000u) / dt;             /* pure 32-bit div: zero __udivdi3 */
        st_frames = 0u;
    }
    st_tears = __atomic_exchange_n(&pf_ps[PQ_TEAR], 0u, __ATOMIC_RELAXED);
    st_ip    = __atomic_exchange_n(&ip_peak,        0u, __ATOMIC_RELAXED);
    {
        void *fn = kx_export(181u);                       /* MmQueryStatistics (ordinal 181) */
        if (fn) {
            st_mmstats[0] = 36u;
            ((void (__attribute__((stdcall)) *)(u32 *))fn)(st_mmstats);
        }
    }
    pf_ov_build_c();
    st_ready = 1u;
}

/* Draw capture prompt, playtest/A/B/SHB/crash banners, and wrapped stats lines (replaces 61_stats.asm dbg_draw_overlay). */
void dbg_draw_overlay_c(void (*pt_draw_fn)(void))
{
    u32 w = (u32)(g_st_x1 != 632u);
    if (g_cap_state) {
        const u16 *t = (g_cap_state == 1u) ? g_cap_text_wait
                     : (g_cap_state == 2u) ? g_cap_text_rec : g_cap_text_done;
        ov_draw_one(t, st_cap_b[w], st_color);
    }
#ifdef PLAYTEST
    if (pt_draw_fn) pt_draw_fn();
#ifndef SHB_DEV
    if (ab_osd_text[0]) ov_draw_one(ab_osd_text, st_ab_b[w], st_color);
#endif
#else
    (void)pt_draw_fn;
#endif
#ifdef SHB_DEV
    if (shb_padon && shb_ltext[0]) ov_draw_one(shb_ltext, st_shb_b[w], st_color);
#endif
#if defined(PLAYTEST) || defined(TELEM)
    if ((g_h7_crash_ui.pending | g_sim64_oom_hit) && g_h7_crash_banner_wstr[0])
        ov_draw_one(g_h7_crash_banner_wstr, st_crash_b[w],
                    g_sim64_oom_hit ? st_color_red : st_color);
#endif
    if (!(pf_ov_lv | set_pstats) || !st_ready) return;
    {
        s16 lb[4] = { st_bounds[0], st_bounds[1], 0, (s16)g_st_x1 };
        u16 wline[256];
        const char *p = st_text;
        u32 cont = 0u, n;
        for (n = 0u; n < 30u && ov_wrap_next_line(&p, &cont, g_st_x1, wline, 256u); n++) {
            lb[2] = (s16)(lb[0] + ST_LINE_H + 6);
            ov_draw_one(wline, lb, st_color);
            lb[0] = (s16)(lb[0] + ST_LINE_H);
        }
    }
}

/* ---- the levels (D-arch-150): set_stats = the top (menu), pf_ov_lv = the live level, BACK+DOWN goes from OFF up to the top and back to OFF ------------------------------------- */
u8 pf_ov_lv;                                              /* the live level (asm: st_lv) */
static u8 ov_top = 0xFFu;                                 /* the top level pf_ov_lv last followed (0xFF: none yet) */
static void ov_set_lv(u32 lv)
{
    pf_ov_lv = (u8)lv;
    ov_hint = lv ? OV_HINT_TICKS : 0u;
}
void pf_ov_sync(void)
{
    u32 top = set_stats;
    if (top > OV_TOP) { top = OV_TOP; set_stats = (u8)top; }
    if (top != ov_top) { ov_top = (u8)top; ov_set_lv(top); }
    set_pstats = pf_ov_lv == OV_PS_LV;
}
void pf_ov_cycle(void)
{
    u32 top = set_stats > OV_TOP ? OV_TOP : set_stats;
    ov_set_lv(pf_ov_lv >= top ? 0u : pf_ov_lv + 1u);
    if (st_ready && pf_ov_lv) ov_text();
}

/* #477 Phase B2b: populate pf_ov_state_t window-mean snapshot at a safe point */
#define PF_OV_F_EST        0x01u
#define PF_OV_F_WIN_MEAN   0x02u
#define PF_OV_F_CULL_VALID 0x04u

static u32 pf_sat_add(u32 a, u32 b) { return a > 0xFFFFFFFFu - b ? 0xFFFFFFFFu : a + b; }

u32 pf_ov_snapshot(pf_ov_state_t *out)
{
    u32 fr, cpu, wait, i, lv = 0u;
    u8 fl = (u8)((OV_EST ? PF_OV_F_EST : 0u) | PF_OV_F_WIN_MEAN);
    if (!out) return 0u;
    fr = pf_mean[PQ_FRAME_WALL];
    cpu = pf_mean[PQ_FRAME_CPU];
    wait = pf_sat_add(pf_sat_add(pf_mean[PQ_GPU_WAITED], pf_mean[PQ_PACE_WAIT]), pf_mean[PQ_VBL_WAIT]);
    if (cpu > fr) cpu = fr;
    if (wait > fr) wait = fr;
    out->frame_id = pf_win;
    out->frame_us = fr;
    out->cpu_us = cpu;
    out->gpu_us = pf_mean[PQ_GPU_BUSY];
    out->wait_us = wait;
    if (!gov_last_target) {
        out->headroom_us = 0;
    } else if (gov_last_target >= fr) {
        u32 d = gov_last_target - fr;
        out->headroom_us = d > 0x7FFFFFFFu ? 0x7FFFFFFF : (int32_t)d;
    } else {
        u32 d = fr - gov_last_target;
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
    for (i = 1u; i < 8u; i++) {
        if (i == 3u) continue;
        if (gov_lv[i] > lv) lv = gov_lv[i];
    }
    out->gov_level = (uint16_t)lv;
    out->flags = fl;
    out->reserved = 0u;
    return (u32)pf_ov_state_valid(out);
}

#pragma GCC pop_options
#endif /* !H7_PF_OV_HOSTTEST */
