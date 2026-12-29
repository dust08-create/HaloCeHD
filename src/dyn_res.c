/* dyn_res.c - DYNAMIC RESOLUTION (was src/asm/33_dyn_res.asm, #55 ASM -> C;
 * #included by occ.c after gpu_timing.c). The asm file keeps only the thin
 * register-preserving entry stubs (dyn_request / dyn_set_level / dyn_tick /
 * dyn_test_shot / clear_front_buffers / tsc_calibrate / dyn_clock), the equ
 * aliases for the state below, and the bridge table. What moved here is all
 * of the logic those stubs ran: the per-map request, the level apply
 * (res_compute + res_halo_apply without a D3D reset), the quarter-texture
 * resize, the dyn_test sweep, the 8-frame window controller, and the
 * front-buffer clear.
 *
 * Every entry is integer-only (general-regs-only, Os, noinline): the stubs
 * call them without occ_xsave, so no SSE / MMX / x87 may appear. The one
 * x87 site the asm had (H * sqrt(0.86 B / GPU) in the slow-window cut) is
 * exact integer arithmetic below, reproducing the fild / fsqrt / fistp
 * result including round-to-nearest-even. The TSC is read only through
 * pf_now() / pf_to_us() (src/pf.h, the only C home of rdtsc); there is no
 * raw rdtsc in this file, so 33_dyn_res.asm leaves meter_exceptions.tsv.
 *
 * Asm-owned cells and entry points reach C through the bridge table the
 * stub file defines (struct dyn_bridge: res_mode_dyn / g_halo_noq /
 * g_cur_dynH / g_res_W / g_res_H / g_res_tmp by pointer, res_compute /
 * res_halo_apply / take_screenshot as function pointers; res_compute's
 * EAX = mode contract goes through the dyn_res_compute_tramp stub).
 * C-owned cells keep their asm names through the equ aliases in
 * 33_dyn_res.asm (g_dyn_H / g_dyn_maxH / g_dyn_minH / g_dyn_changes /
 * g_dyn_test / g_dyn_tcount / g_dyn_tseq are read by 32 / 42 / 60 / 61).
 * The two asm-owned scalars dyn_tick reads once (g_dyn_force in
 * 42_gov_glue_ab.asm, g_gov_en beside it) are snapshot arguments. */
#ifdef H7_DYN_RES_HOSTTEST
#include <stdint.h>
typedef uint32_t u32;
typedef int32_t  s32;
typedef uint16_t u16;
typedef uint8_t  u8;
#define DYN_GR
#else
#define DYN_GR __attribute__((target("general-regs-only"), noinline, optimize("Os")))
#endif

#define DYN_1080I_MODE  4u                /* #1190: regular 1080I (1920x1080..432x240 isotropic 16:9 DynRes) */
#define DYN_MODE        6u                /* DYN_MODE (00_header.asm): DYNAMIC RESOLUTION row of res_modes (720p..240p) */
#define DYN_FIELD_MODE  7u                /* #1189/#1190: 1080I FIELD (1920x540..960x540 horizontal-first DynRes) */
#define DYN_STEP        36                /* one level step for dyn_test sweep */
#define DYN_TEST_FRAMES 4u                /* frames between dyn_test sweep shots */
#define DYN_FIELD_MIN_W 960u
#define DYN_FIELD_MAX_W 1920u
#define DYN_ISO_MIN_H   240u
#define DYN_720P_MAX_H  720u
#define DYN_1080I_MAX_H 1080u

/* #1190/#1387 Unified DynRes preset ladders (integer-only, 0 __udivdi3, 0 SSE2):
 *   - Isotropic 16:9 ladder (k_dyn_iso[0..14], 1080p down to 240p):
 *       1080I    (mode 4) starts at idx 0 (1920x1080 -> 432x240, 14 steps)
 *       720P     (mode 6) starts at idx 4 (1280x720  -> 432x240, 10 steps)
 *       480PWIDE (mode 2) starts at idx 8 ( 848x480  -> 432x240,  6 steps)
 *   - 1080I FIELD (mode 7, k_dyn_field[0..5]): HORIZONTAL-ONLY scaling!
 *       H is pinned strictly to 540 across ALL levels 0..5 (1920 -> 1600 -> 1440 -> 1280 -> 1120 -> 960)
 *       so #1393 +/-0.25-line sub-pixel field deinterlacing and scanline parity stay 100% intact.
 *   Every width across both tables is a multiple of 16 px (NV2A 64-byte pitch alignment at 32bpp). */
typedef struct { u16 w, h; } dyn_step_t;
enum {
    DYN_M_720P    = 0u,
    DYN_M_1080I   = 1u,
    DYN_M_FIELD   = 2u,
    DYN_M_480W    = 3u,
    DYN_ISO_1080I = 0u,
    DYN_ISO_720P  = 4u,
    DYN_ISO_480W  = 8u,
    DYN_ISO_N     = 15u,
    DYN_FIELD_N   = 6u
};

static const dyn_step_t k_dyn_iso[DYN_ISO_N] = {
    {1920u, 1080u}, /* 0:  1080I start */
    {1728u,  972u}, /* 1 */
    {1536u,  864u}, /* 2 */
    {1344u,  756u}, /* 3 */
    {1280u,  720u}, /* 4:  720P start */
    {1152u,  648u}, /* 5 */
    {1024u,  576u}, /* 6 */
    { 896u,  504u}, /* 7 */
    { 848u,  480u}, /* 8:  480P WIDE start */
    { 768u,  432u}, /* 9 */
    { 640u,  360u}, /* 10 */
    { 576u,  324u}, /* 11 */
    { 512u,  288u}, /* 12 */
    { 448u,  252u}, /* 13 */
    { 432u,  240u}, /* 14: 240p floor */
};

static const dyn_step_t k_dyn_field[DYN_FIELD_N] = {
    {1920u, 540u}, {1600u, 540u}, {1440u, 540u},
    {1280u, 540u}, {1120u, 540u}, { 960u, 540u},
};

static inline u32 dyn_mode_max_lv(u32 mode)
{
    static const u8 k_max[4] = {
        (u8)(DYN_ISO_N - 1u - DYN_ISO_720P), /* DYN_M_720P:  10 */
        (u8)(DYN_ISO_N - 1u),                /* DYN_M_1080I: 14 */
        (u8)(DYN_FIELD_N - 1u),              /* DYN_M_FIELD:  5 */
        (u8)(DYN_ISO_N - 1u - DYN_ISO_480W), /* DYN_M_480W:   6 */
    };
    u32 m = mode & (0u - (u32)(mode <= DYN_M_480W));
    return (u32)k_max[m];
}

static inline dyn_step_t dyn_step_for(u32 mode, u32 lv)
{
    static const u8 k_base[4] = { DYN_ISO_720P, DYN_ISO_1080I, 0u, DYN_ISO_480W };
    u32 m    = mode & (0u - (u32)(mode <= DYN_M_480W));
    u32 maxl = dyn_mode_max_lv(m);
    u32 cl   = (u32)(lv > maxl);
    u32 l    = (lv & ~(0u - cl)) | (maxl & (0u - cl));
    u32 is_f = (u32)(m == DYN_M_FIELD);
    u32 ii   = ((u32)k_base[m] + l) & ~(0u - is_f);
    u32 fi   = l & (0u - is_f);
    dyn_step_t si = k_dyn_iso[ii];
    dyn_step_t sf = k_dyn_field[fi];
    dyn_step_t out;
    out.w = (u16)((sf.w & (0u - is_f)) | (si.w & ~(0u - is_f)));
    out.h = (u16)((sf.h & (0u - is_f)) | (si.h & ~(0u - is_f)));
    return out;
}

/* Branchless clamp of 1080I FIELD width to [960, 1920] on a 16-px (64-byte pitch) boundary. */
static inline u32 dyn_field_clamp_w(s32 w)
{
    u32 lo = (u32)(w < (s32)DYN_FIELD_MIN_W);
    u32 hi = (u32)(w > (s32)DYN_FIELD_MAX_W);
    u32 v  = ((u32)w & ~(0u - lo)) | (DYN_FIELD_MIN_W & (0u - lo));
    v = (v & ~(0u - hi)) | (DYN_FIELD_MAX_W & (0u - hi));
    return v & ~15u;
}

/* Branchless clamp of isotropic height to [lo_h, hi_h] (even scanlines). */
static inline u32 dyn_iso_clamp_h(s32 h, u32 lo_h, u32 hi_h)
{
    u32 lo = (u32)(h < (s32)lo_h);
    u32 hi = (u32)(h > (s32)hi_h);
    u32 v  = ((u32)h & ~(0u - lo)) | (lo_h & (0u - lo));
    v = (v & ~(0u - hi)) | (hi_h & (0u - hi));
    return v & ~1u;
}

DYN_GR u32 dyn_step_w(u32 mode, u32 lv)
{
    return (u32)dyn_step_for(mode, lv).w;
}

DYN_GR u32 dyn_step_h(u32 mode, u32 lv)
{
    return (u32)dyn_step_for(mode, lv).h;
}

/* Relative pixel area in Q8 (256 = native level 0 for that mode; fits cleanly in 32-bit u32). */
DYN_GR u32 dyn_area_q8(u32 mode, u32 lv)
{
    dyn_step_t s0 = dyn_step_for(mode, 0u);
    dyn_step_t s1 = dyn_step_for(mode, lv);
    u32 p0 = (u32)s0.w * (u32)s0.h;
    u32 p1 = (u32)s1.w * (u32)s1.h;
    return ((p1 << 8) + (p0 >> 1)) / p0;
}

/* Predicts GPU us saved stepping cur_lv -> next_lv (fill-bound fraction = 75% of gpu_us). */
DYN_GR u32 dyn_predict_save_us(u32 mode, u32 cur_lv, u32 next_lv, u32 gpu_us)
{
    u32 maxl = dyn_mode_max_lv(mode);
    u32 ok = (u32)(mode <= DYN_M_480W) &
             (u32)(cur_lv <= maxl) &
             (u32)(next_lv <= maxl) &
             (u32)(next_lv > cur_lv);
    u32 a0 = dyn_area_q8(mode, cur_lv);
    u32 a1 = dyn_area_q8(mode, next_lv);
    u32 da = (a0 - a1) & (0u - ok);
    u32 fill_us = (gpu_us * 3u) >> 2;
    return (fill_us * da) >> 8;
}

/* Exact live bytes for active (mode, lv, nbufs), 4 KiB-aligned (#1378: never granted_bytes). */
DYN_GR u32 dyn_fb_mem_need(u32 mode, u32 lv, u32 nbufs)
{
    dyn_step_t s = dyn_step_for(mode, lv);
    u32 bytes = (u32)s.w * (u32)s.h * 4u * nbufs;
    return (bytes + 4095u) & ~4095u;
}

extern u8 set_dyn, set_fps, set_vsync;    /* ui_opts.c: effective per-map settings (single DYNAMIC RES toggle) */
extern u32 g_res_cur, g_res_pending;      /* gpu_res.c: mode in force, pending request (-1 = none) */
extern u32 g_loading_override;            /* gpu_res.c: loading screen forced plain 720P */
extern u32 g_hy_active;                   /* gpu_hybrid.c: the UI state is on this frame */
extern u32 g_resolve_push;                /* gpu_resolve.c: D3D push pointer after the last resolve */
#ifndef H7_DYN_RES_HOSTTEST
void pf_cal_tick(void);                   /* pf.c: the 1 s TSC-rate fallback (asm tsc_calibrate) */
void tfl_res_sync(void);                  /* gpu_rs.c: re-sync width-aware TFL bucket on dyn_apply() */
#endif

/* the bridge to the asm-owned state (table in 33_dyn_res.asm, this order) */
struct dyn_bridge {
    u32 *mode_dyn;                        /* res_mode_dyn (30_res_modes.asm): [5] = W, [6] = H */
    u8 *halo_noq;                         /* g_halo_noq (32_res_switch.asm): skip the quarter re-create */
    u32 *cur_dynH;                        /* g_cur_dynH (32_res_switch.asm): the height the Halo side has */
    u32 *res_W, *res_H;                   /* g_res_W / g_res_H (30_res_modes.asm): logical size in force */
    u32 *res_tmp;                         /* g_res_tmp (30_res_modes.asm): scratch, kept written as the asm did */
    void (*res_compute)(u32 mode);        /* 30_res_modes.asm via dyn_res_compute_tramp (EAX = mode) */
    void (*res_halo_apply)(void);         /* 32_res_switch.asm (pushad) */
    void (*take_screenshot)(void);        /* 60_debug_tools.asm (pushad) */
};

/* the dynamic-resolution state (was the data tail of 33_dyn_res.asm) */
u32 g_dyn_H;                              /* render height in use (0 = dynamic resolution off; 540 fixed in 1080I FIELD) */
u32 g_dyn_W;                              /* render width in use (1080I FIELD horizontal-first DynRes: 1920..960) */
u32 g_dyn_maxH = DYN_720P_MAX_H;
u32 g_dyn_minH = DYN_ISO_MIN_H;
u32 g_dyn_changes;                        /* level changes so far (overlay DYN) */
u32 g_dyn_fps = 30;                       /* governor target frame rate (30 / 60) */
u32 g_dyn_test;                           /* ini dyn_test: sweep shots instead of controlling */
u32 g_dyn_tcount;                         /* frames until the next sweep shot */
u32 g_dyn_tseq;                           /* sweep state: 1 = stepping down, 2 = back at max, 0 = done */

/* quarter_resize: the quarter texture (0x2E35AC) and its level-0 surface
 * (0x2E35B4) Size -> (H/2-1)<<12 | (W/2-1), pitch bits kept. The texture is
 * LINEAR, created at MAX/2 by the mode switch; only its Size changes, so it
 * samples exactly like a fresh W/2 x H/2 texture. */
static DYN_GR void dyn_quarter_resize(const struct dyn_bridge *b)
{
#ifndef H7_DYN_RES_HOSTTEST
    u32 size = (((*b->res_H >> 1) - 1u) << 12) | ((*b->res_W >> 1) - 1u);
    u32 i;
    for (i = 0; i < 2u; i++) {
        u32 tex = *(volatile const u32 *)(0x2E35ACu + i * 8u);
        u32 old;
        if (!tex) continue;
        old = *(volatile const u32 *)(tex + 0x10u);
        if (!old) continue;               /* swizzled (no Size): leave */
        *(volatile u32 *)(tex + 0x10u) = (old & 0xFF000000u) | size;
    }
#else
    (void)b;
#endif
}

/* EAX = new H (720p/1080I unified isotropic 240p..1080p) or new W (1080I FIELD horizontal-first) ->
 * apply without a D3D reset.
 *   - 1080I FIELD (g_res_cur == 7): H stays strictly 540 across all steps (#1393 +/-0.25-line field shift
 *     intact), W clamps to [960, 1920] on 16-px (64 B pitch) boundaries.
 *   - Regular 1080I (mode 4) & 720p (mode 6): unified isotropic 16:9 H in [240, maxH] (even),
 *     W = round16(H*16/9) — reproduces all 14 k_dyn_iso[] widths bit-identically with 64 B pitch alignment. */
static DYN_GR void dyn_apply(s32 val, const struct dyn_bridge *b)
{
    u32 is_f = (u32)(g_res_cur == DYN_FIELD_MODE);
    u32 is_i = (u32)(g_res_cur == DYN_1080I_MODE);
    u32 is_6 = (is_f | is_i) ^ 1u;
    u32 w_f  = dyn_field_clamp_w(val);
    u32 h_iso = dyn_iso_clamp_h(val, g_dyn_minH, g_dyn_maxH);
    u32 w_iso = (((h_iso << 4) / 9u) + 8u) & ~15u;
    u32 new_h = (540u & (0u - is_f)) | (h_iso & ~(0u - is_f));
    u32 new_w = (w_f  & (0u - is_f)) | (w_iso & ~(0u - is_f));
    u32 mode_id;
    s32 row_off;
    u32 *row;
    if (new_h == g_dyn_H && new_w == g_dyn_W) return;
    g_dyn_H = new_h;
    g_dyn_W = new_w;
    row_off = (s32)((10u & (0u - is_f)) | ((u32)-20 & (0u - is_i)));
    row = b->mode_dyn + row_off;
    row[5] = new_w;
    row[6] = new_h;
    mode_id = (DYN_FIELD_MODE & (0u - is_f)) | (DYN_1080I_MODE & (0u - is_i)) | (DYN_MODE & (0u - is_6));
    b->res_compute(mode_id);
    *b->halo_noq = 1u;
    b->res_halo_apply();
    *b->halo_noq = 0u;
    *b->cur_dynH = g_dyn_H;               /* what the Halo side has (res_switch compares) */
    dyn_quarter_resize(b);
#ifndef H7_DYN_RES_HOSTTEST
    tfl_res_sync();                       /* #1190: immediate width-aware TFL bucket re-sync */
#endif
    g_resolve_push = 0;
    g_dyn_changes++;
}

DYN_GR void dyn_set_level_c(s32 h, const struct dyn_bridge *b)
{
    dyn_apply(h, b);
}

/* called inside res_request_for_map (after ui_map_pick): EBX = mode in/out.
 * Single DYNAMIC RES toggle per map type drives preset ladders with zero min/max sliders:
 *   - mode 7 (1080I FIELD): ir=1, horizontal-only 1920..960 x 540 (H=540 fixed)
 *   - mode 4 (regular 1080I): ir=1, unified isotropic 1920x1080..432x240
 *   - mode 2 (480P WIDE): DYN_MODE (6), unified isotropic 848x480..432x240
 *   - mode 3 (720P) / other: DYN_MODE (6), unified isotropic 1280x720..432x240. */
DYN_GR u32 dyn_request_c(u32 mode, const struct dyn_bridge *b)
{
    u32 *mode_1080i = b->mode_dyn - 20u;
    u32 *mode_1080f = b->mode_dyn + 10u;
    u32 is_f, is_i, is_4, is_7, is_6, fps60;
    s32 row_off;
    u32 *row;
    mode_1080i[5] = DYN_FIELD_MAX_W;
    mode_1080i[6] = DYN_1080I_MAX_H;
    mode_1080i[7] = 0u;
    mode_1080f[5] = DYN_FIELD_MAX_W;
    mode_1080f[6] = 540u;
    mode_1080f[7] = 0u;
    if (!set_dyn) {
        g_dyn_H = 0u;
        g_dyn_W = 0u;
        return mode;
    }
    is_f = (u32)(mode == DYN_FIELD_MODE);
    is_i = (u32)(mode == DYN_1080I_MODE);
    is_4 = (u32)(mode == 2u);
    is_7 = (is_f | is_i | is_4) ^ 1u;
    is_6 = is_4 | is_7;
    mode_1080f[7] = is_f;                 /* 1080I FIELD DynRes sets ir=1 for horizontal stretch */
    mode_1080i[7] = is_i;                 /* regular 1080I DynRes sets ir=1 for isotropic stretch */
    set_vsync = (u8)(set_vsync & (u8)(0u - (is_f | is_i))); /* keep VSYNC in 1080i/1080i FIELD; clear in 720p/480W DYN */
    fps60 = is_f | (u32)(set_fps != 0u);
    g_dyn_fps  = 30u + (30u & (0u - fps60));
    g_dyn_maxH = (540u & (0u - is_f)) | (DYN_1080I_MAX_H & (0u - is_i)) | (480u & (0u - is_4)) | (DYN_720P_MAX_H & (0u - is_7));
    g_dyn_minH = (540u & (0u - is_f)) | (DYN_ISO_MIN_H & ~(0u - is_f));
    g_dyn_H    = g_dyn_maxH;
    g_dyn_W    = (DYN_FIELD_MAX_W & (0u - (is_f | is_i))) | (848u & (0u - is_4)) | (1280u & (0u - is_7));
    row_off = (s32)((10u & (0u - is_f)) | ((u32)-20 & (0u - is_i)));
    row = b->mode_dyn + row_off;
    row[5] = g_dyn_W;
    row[6] = g_dyn_H;
    return (DYN_FIELD_MODE & (0u - is_f)) | (DYN_1080I_MODE & (0u - is_i)) | (DYN_MODE & (0u - is_6));
}

/* dyn_test sweep: shot at MAX, every level down to MIN, MAX again */
DYN_GR void dyn_test_shot_c(const struct dyn_bridge *b)
{
    dyn_apply((s32)g_dyn_maxH, b);
    g_dyn_tseq = 1;
    g_dyn_tcount = DYN_TEST_FRAMES;
}

static DYN_GR void dyn_test_step(const struct dyn_bridge *b)
{
    b->take_screenshot();
    if (g_dyn_tseq == 2u) {
        g_dyn_tseq = 0;
        return;
    }
    if ((s32)g_dyn_H > (s32)g_dyn_minH) {
        dyn_apply((s32)g_dyn_H - DYN_STEP, b);
    } else {
        g_dyn_tseq = 2;
        dyn_apply((s32)g_dyn_maxH, b);
    }
    g_dyn_tcount = DYN_TEST_FRAMES;
}

/* Once per frame from present_hook: runs only the ini dyn_test sweep
 * countdown; dynamic resolution scaling is driven by src/gov.c (#1263). */
DYN_GR void dyn_tick_c(const struct dyn_bridge *b)
{
    if (g_res_cur != DYN_MODE || g_res_pending != 0xFFFFFFFFu || g_loading_override) return;
    if (g_hy_active) return;
    /* ini dyn_test=1: controller off; the screenshot press shoots the
     * current level, flips max<->min, and shoots again DYN_TEST_FRAMES later */
    if (g_dyn_test) {
        if (!g_dyn_tcount) return;
        if (--g_dyn_tcount) return;
        dyn_test_step(b);
    }
}

#ifndef H7_DYN_RES_HOSTTEST
/* dyn_clock: EAX = TSC low (own label: emu stub) */
DYN_GR u32 dyn_clock_c(void)
{
    return pf_now();
}

/* clear_front_buffers: new frame buffers come from the pool and hold
 * whatever the previous mode left there; the loading screen (front-buffer
 * feedback) and the screen effects would pick that garbage up. Zero every
 * 1x surface after the back buffer (dev+0x2168, +0x2180, +0x2198 stops at
 * the depth block; AA mode keeps its fronts there too), by their real size
 * (pitch*rows from Size): at 1080 the pitch is 10240 (2560 px), and clearing
 * W*H dwords left a quarter of each surface holding old pool contents
 * (garbage lines flashing between buffers with TB at 1080I). */
DYN_GR void dyn_clear_front_c(void)
{
    u32 s;
    for (s = 0; s < 3u; s++) {
        const volatile u32 *surf = (const volatile u32 *)(0x18F800u + 0x2150u + s * 0x18u); /* D3D_DEV + flip chain */
        u32 data = surf[1];               /* Data (physical) */
        u32 size, count, i;
        volatile u32 *p;
        if (!data || data >= 0x07FE0000u) continue;
        size = surf[4];                   /* Size: pitch/64-1 <<24 | H-1 <<12 | W-1 */
        if (!size) continue;
        count = ((((size >> 24) + 1u) << 4) * (((size >> 12) & 0xFFFu) + 1u)); /* pitch dwords * rows */
        if (count > 0x00400000u || (count << 2) > (0x07FE0000u - data)) continue; /* <=16 MiB and within RAM */
        p = (volatile u32 *)(data | 0x80000000u);
        for (i = 0; i < count; i++) p[i] = 0;
    }
}
#endif
