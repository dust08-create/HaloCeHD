/* gpu_hybrid.c - the hybrid: 480P WIDE / DYNAMIC resolution (the 3D view at internal resolution, HUD and menus at 720p) and the 480P ANA viewport map
 * (gpu module; #included by occ.c after gpu_resolve.c). Ported from 35_hybrid_480w.asm (#408, slice A3a of #55, D-arch-118; #409, A3b: the temp, the
 * render-to-temp and the upscale). Per frame, GPU work (D3D's AA-copy protocol, no clears, no waits):
 *   hybrid_alloc / hybrid_free   the pass-1 temp from the fb pool, after / before every mode switch (32_res_switch.asm; IR modes without MSAA; with
 *                                MSAA the resolve surface is the temp)
 *   hy_rtt_begin / hy_rtt_end    render-to-temp: from window begin (40_gpu_timing.asm gm_wb) Halo's screen target and the current parity's screen alias
 *                                point at the temp, so the upscale only stretches (no pass 1, no region copy); not while zoomed (the scope convolution
 *                                reads the back buffer: ghosting, hy_zoomed asks). End: the saved targets back, one SetRenderTarget (GOR_HYRT).
 *   hy_upscale                   one GOR_HYUP region: VSK_KEEP, pass 1 (back buffer region -> temp, filtered AA downsample under MSAA; none with the
 *                                temp rendered into), pass 2 (temp -> the whole back buffer, scaled; or into the 1x composite S), VSK_FIX. Then
 *                                hy_rtt_end, and aa1x_begin when S takes the HUD. The 3 vertices of pass 2 are patched x87 (about 40 ops: SSE would
 *                                save about 100 cycles but cost about 40 in the XMM save; an MMX copy has no integer work to do).
 * hybrid_begin (the first 3D view of a frame, single player window only) runs the upscale (hy_upscale) and switches Halo's 2D state to the 720P values:
 * g_screen_bounds (0x2FC6F4 / F8), the window rect and the title-safe rect (0x2FEBBC / 0x2FEBC4), the mod's hook variables (res_compute) and the viewport. ANA
 * (480P ANAMORPHIC, native 640x480 3D) has no copy pass: its HUD / UI is laid out as 16:9 854x480 and every viewport Halo or the mod sets is mapped
 * x * 640 / 854 (vp_halo, called from the asm stub at the SetViewport call 0x7E98D). hybrid_end (once per frame, from the present hook) puts the logical
 * state back. cine_overlay (CALL 0x11A3A0 @0x5D3CF, the letterbox bars and chapter title, no HUD) applies the UI state, or re-applies the scaled one.
 * Deleted with #409 (D-arch-122 / 128): hy_direct (the single-pass copy into the next front), the swizzled temp (g_hy_swz, the normalized texcoords), the
 * governor experiment switches g_hy_exp / g_hy_mark_at and the dead stats words g_hy_ran / g_hy_last.
 *
 * hy_at (the first asm_tab, D-arch-118, with no new asm label, D-arch-129): the asm stubs in 35_hybrid_480w.asm build on the stack, for the call, a table of
 * the asm data and code C cannot see (the resolution values, the mod's viewports, the AA present parameters and the scale, the addresses of res_compute /
 * hy_gmark, which C calls with EAX through inline asm); every entry is GC_STD f(const struct hy_at *). The table is declared twice, here and in the asm
 * (hybrid_begin.at); the order below is the asm's order. The stubs of hy_upscale (late_upscale wants EAX) and hy_rtt_present go through the same builder.
 * Ordering: res_compute runs before the scaled snapshot and before SetViewport(viewport_full) (it rewrites the viewports and the
 * hook variables); every access to Halo's globals is volatile, so the compiler keeps that order.
 * C owns the data; the asm keeps `equ` aliases (35_hybrid_480w.asm): the globals tools poke by name are standalone, the other scalars
 * are the one static struct hyu (exported to the asm as OCC_g_hy_* absolute symbols from offsetof, like occ_ov_syms).
 * Integer-only but the upscale's texcoord arithmetic (x87, no SSE / MMX): no float-to-int casts. SIMD: rejected (no pixel loops; hy_scale_short is 12
 * divides, no pmaddwd; the stubs save XMM around hy_zoomed, which is SSE). */
#include "stock/stock.h"
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define HYU_ANA_MODE     1u                   /* g_res_cur values (30_res_modes.asm) */
#define HYU_WIDE_MODE    2u                   /* 480P WIDE: the hybrid */
#define HYU_720_MODE     3u                   /* the 720P hook variables the HUD is drawn with */
#define HYU_1080I_MODE   4u                   /* #1190: regular 1080I (1920x1080 isotropic DynRes) */
#define HYU_ANA_UI_MODE  5u                   /* ANA UI state: 854x480 layout */
#define HYU_DYN_MODE     6u                   /* dynamic resolution: the same path as 480P WIDE */
#define HYU_1080F_MODE   7u                   /* #1189: 1080I FIELD (1920x540 -> 2x vertical TV stretch) */
#define HYU_1080F_UI     8u                   /* #1189: 1080I FIELD UI state: 960x540 layout stretched 2x X */
#define HYU_SPLIT_MAX    2                    /* single player window only: the local player count word is < 2 */
#define HYU_WIN          (STK_RENDER_CAMERA + 0x2Cu)    /* window rect {y0, x0, y1, x1} then the safe rect (s16 each): 0x2FEBBC */
#define HYU_SAFE         (STK_RENDER_CAMERA + 0x34u)    /* 0x2FEBC4 */

/* #1217: 480P WIDE Gaussian filter removed; always uses standard linear upscale (RS_FILTER). */
typedef const volatile u32 hy_cu32;
struct hy_at {                                /* the table the asm stub builds on the stack (HY_AT_CALL in 35_hybrid_480w.asm): the same order, one dword each */
    hy_cu32 *ir;                              /* g_ir: internal-resolution (backbuffer scale) active */
    hy_cu32 *res_w, *res_h, *res_physw, *res_physh;   /* g_res_W / H (logical), g_res_physW / H (physical) */
    volatile u32 *vp_full, *vp_scaled, *vp_loading, *vp_sniper, *vp_numbers;   /* the mod's viewports (D3DVIEWPORT8, 6 dwords) */
    hy_cu32 *ui_w;                            /* res_modes[ANA_UI_MODE] logical width: 854 */
    void *res_compute;                        /* asm: EAX = mode, every register kept */
    void *gmark;                              /* asm hy_gmark: EAX = 0 before / 1 after the upscale, every register kept */
    hy_cu32 *pp;                              /* g_pp: the present parameters (+0x10 = MultiSampleType: 0x3000 = AA copy, 0xF0 / 0xF = sample factors x / y) */
    const volatile float *bbx, *bby;          /* g_bbscale_x / y: logical / physical, applied to the AA-copy texcoords */
};

/* the asm entries take EAX and keep every register: called through inline asm, no thunk */
static void hy_arg(void *fn, u32 eax)
{
    __asm__ volatile("call *%1" : "+a"(eax) : "r"(fn) : "memory", "cc");
}

u32 g_hy_va;                                  /* the pass-1 temp's pool block (hybrid_alloc / hybrid_free); 0 = none */
u32 g_hy_pitch;                               /* its pitch */
u32 g_hy_active;                              /* the UI state is on this frame (hybrid_begin .. hybrid_end) */
u32 g_hy_surf[6];                             /* the temp's D3DSurface header */
u32 g_vp_on;                                  /* ANA: Halo viewports are mapped x * g_vp_num / g_vp_den */
float g_hy_ou, g_hy_ov, g_hy_k;               /* hy_upscale's pass 2 correction: the u / v offset (dynamic resolution) and the scale about the centre (read by the emulator test) */
u32 g_hy_ok;                                  /* hy_upscale's result for its stub: 1 = done / 0 = no temp surface (late_upscale reads it as EAX) */
u32 g_rtt_count;                              /* render-to-temp frames since boot (telemetry) */
#ifdef TELEM
u8  g_hy_rtt = 1;                             /* render the 3D directly into the temp (PC poke; default on) */
#else
#define g_hy_rtt 1u                           /* #1280 (#136 S2): baked compile-time constant in release/playtest */
#endif
u8  g_rtt_on;                                 /* ... and it is on this frame */

static struct hyu_state {                      /* the other scalars; the asm reads g_hy_scaled (OCC_g_hy_* below) */
    u32 save[6];                              /* bounds (2 dwords) + window / safe rects (4) as Halo had them, put back by hybrid_end */
    u32 scaled[6];                            /* the same in the UI state (cine_overlay puts them back; 10_core_hooks reads scaled + 8) */
    u32 count;                                /* hybrid frames since boot (telemetry) */
    u32 vp_num, vp_den;                       /* viewport X scale: physW / 1280 (canonical 720p HUD width) */
    u32 vp_ynum, vp_yden;                     /* #1189/#1190: viewport Y scale: physH / 720 (canonical 720p HUD height) */
    u32 vp_buf[6];                            /* the viewport Halo set, mapped */
} hyu = { .vp_num = 1280, .vp_den = 1280, .vp_ynum = 720, .vp_yden = 720 };

/* the asm's views of the struct (35_hybrid_480w.asm equ aliases, 10_core_hooks.asm, 31_present_pacing.asm): directives only, emitted inside hybrid_end */
#define HYSYM(sym, f) __asm__ volatile(".globl " #sym "\n\t.set " #sym ", hyu + %c0" :: "i"(__builtin_offsetof(struct hyu_state, f)))

/* [p] = [p] * n / d (16 bit, signed, truncating: the asm's hy_scale_short) */
static void hy_scale_short(volatile u16 *p, u32 n, u32 d)
{
    *p = (u16)(((s32)(s16)*p * (s32)n) / (s32)d);
}

/* the 6 rect pairs {y, x} the UI state covers: bounds 0 / 1, then the window rect (2) and the safe rect (2) */
static volatile u16 *hy_pair(u32 i)
{
    return i < 2u ? (volatile u16 *)(STK_SCREEN_BOUNDS + 4u * i) : (volatile u16 *)(HYU_WIN + 4u * (i - 2u));
}

static void hy_snapshot(u32 *dst)             /* bounds + window / safe rects -> 6 dwords */
{
    u32 i;
    for (i = 0; i < 6u; i++) dst[i] = *(volatile u32 *)hy_pair(i);
}

static void hy_apply(const u32 *src)          /* 6 dwords -> bounds + window / safe rects */
{
    u32 i;
    for (i = 0; i < 6u; i++) *(volatile u32 *)hy_pair(i) = src[i];
}

/* Branchless clamp >= 1 so rounded viewport W/H never collapse to 0 and underflow D3D_SetScissors (0x02E0) */
static inline u32 vp_clamp_pos(s32 v)
{
    s32 m = (v - 1) >> 31;
    return (u32)((v & ~m) | (1 & m));
}

/* #1189/#1190/#1394: Map canonical 1280x720 HUD viewport {X, Y, W, H, ..} -> physical (physW x physH). */
static void vp_scale_xy(volatile u32 *vp)
{
    s32 xnum = (s32)hyu.vp_num,  xden = (s32)hyu.vp_den,  xh = (s32)(hyu.vp_den >> 1);
    s32 ynum = (s32)hyu.vp_ynum, yden = (s32)hyu.vp_yden, yh = (s32)(hyu.vp_yden >> 1);
    s32 x = (s32)vp[0], right = x + (s32)vp[2];
    s32 y = (s32)vp[1], bot   = y + (s32)vp[3];
    x = (x * xnum + xh) / xden;
    vp[0] = (u32)x;
    vp[2] = vp_clamp_pos((right * xnum + xh) / xden - x);
    if (ynum != yden) {
        y = (y * ynum + yh) / yden;
        vp[1] = (u32)y;
        vp[3] = vp_clamp_pos((bot * ynum + yh) / yden - y);
    }
}

/* the frame's snapshot of the UI state; the viewport the HUD is drawn into */
static void hy_enter(const struct hy_at *at)
{
    hy_snapshot(hyu.scaled);
    g_hy_active = 1;
    hyu.count++;
    GC_SETVIEWPORT((const u32 *)at->vp_full);
}

/* #1189/#1190: Canonical 720p-normalized HUD pass for ALL non-720p physical modes
 * (480P ANA 640x480, 1080I 1920x1080, 1080I FIELD 1920x540): lay out HUD in 1280x720
 * (exact 720p screen-fraction size), then map viewports onto native physical (physW x physH). */
static void hybrid_hud_720(const struct hy_at *at)
{
    u32 i, rw = *at->res_w, rh = *at->res_h, pw = *at->res_physw, ph = *at->res_physh;
    hy_snapshot(hyu.save);
    for (i = 0; i < 6u; i++) {
        volatile u16 *p = hy_pair(i);
        hy_scale_short(p,     720u,  rh);
        hy_scale_short(p + 1, 1280u, rw);
    }
    hy_arg(at->res_compute, HYU_720_MODE);
    hyu.vp_num  = pw; hyu.vp_den  = 1280u;
    hyu.vp_ynum = ph; hyu.vp_yden = 720u;
    vp_scale_xy(at->vp_full);
    vp_scale_xy(at->vp_scaled);
    vp_scale_xy(at->vp_loading);
    vp_scale_xy(at->vp_sniper);
    vp_scale_xy(at->vp_numbers);
    g_vp_on = (pw != 1280u || ph != 720u) ? 1u : 0u;
    hy_enter(at);
}

/* ---- the pass-1 temp (the fb pool; 480P WIDE / DYN without MSAA: with MSAA the resolve surface serves, no extra 1.6 MB and no extra copy) ---- */

/* After every res_switch and on a Halo-side mode change (the stub passes g_ir, g_res_W, g_res_H). The temp keeps the front surface's pitch (a valid NV2A tile pitch:
 * 0x1400 at 720p), not W * 4: the stretch from a linear temp of another pitch cost 5.1 ms (hardware), pass 1 2.3 ms at 832x468. */
void hybrid_alloc(u32 ir, u32 w, u32 h)
{
    u32 pitch, va;
    if (!ir || g_resolve_va || !GC_D(STK_DEV_BACKBUF_LOG + STK_RES_DATA)) return;
    pitch = ((GC_D(STK_DEV_BACKBUF_LOG + STK_SURF_SIZE) >> 24) + 1u) << 6;
    g_hy_pitch = pitch;
    va = fb_pool_alloc((pitch * h + 0x3FFFu) & ~0x3FFFu, 0, FB_POOL_HIGH, FB_POOL_ALIGN, FB_POOL_PROT);
    if (!va) return;
    g_hy_va = va;
    rs_header(g_hy_surf, va);                 /* the front surface's template, Data = the block */
    g_hy_surf[4] = (((pitch >> 6) - 1u) << 24) | ((h - 1u) << 12) | (w - 1u);   /* Size: pitch, H, W */
}

void hybrid_free(void)
{
    u32 va = g_hy_va;
    if (!va) return;
    g_hy_va = 0;
    fb_pool_free(va);
}

/* ---- render-to-temp: from window begin (gm_wb) Halo's screen target (0x2E35A4) and the CURRENT parity's screen alias point at the temp (current W x H), so
 * hy_upscale only stretches (no region copy). The alias (0x7E790 selects alias[frame & 1]) is also used by camo (0x7D239) and the sun mask (0x719BD):
 * redirecting only alias 1 made even frames sample the rotating back buffer instead of the scene. Halo's depth 0x2E35A8 (= dev + 0x219C) stays: window begin /
 * screen rebinds attach it to the temp, whose origin and pitch match its top-left W x H; the flare queries test that same scene depth. End puts the saved
 * targets back before the HUD / Present; sync_screen_alias in the present hook repairs the NEXT parity after the flip rotates Data. No additional GPU copy. */
static u32 rtt_size, rtt_halo_bb, rtt_alias, rtt_alias_data;   /* the temp's full Size; Halo's screen target; the alias descriptor and the Data it had */

/* gm_wb, before window begin sets the target (the stub keeps g_hy_va = 0 out of here and saves XMM around this call: hy_zoomed is SSE) */
void GC_STD hy_rtt_begin(const struct hy_at *at)
{
    volatile u32 *const bb = (volatile u32 *)STK_SCREEN_BB;
    u32 w = *at->res_w, h = *at->res_h, mode = g_res_cur;
    volatile u32 *d;
    if (!g_hy_rtt || g_rtt_on || !*at->ir || !g_hy_va || g_resolve_va) return;   /* no MSAA: the AA path resolves into its own surface */
    if (!((1u << mode) & ((1u << HYU_DYN_MODE) | (1u << HYU_WIDE_MODE) | (1u << HYU_1080I_MODE) | (1u << HYU_1080F_MODE)))) return;
    if (fc_players(0) >= HYU_SPLIT_MAX) return;   /* single player window only */
    if (w == *at->res_physw && h == *at->res_physh) return;   /* at the max size: no upscale, render normally */
    if (hy_zoomed()) return;                  /* scope convolution reads the back buffer: no render-to-temp this frame (the two-pass path) */
    rtt_size = g_hy_surf[4];                  /* temp Size = current W x H (pitch kept) */
    g_hy_surf[4] = (rtt_size & 0xFF000000u) | ((h - 1u) << 12) | (w - 1u);
    rtt_halo_bb = *bb;
    *bb = (u32)g_hy_surf;
    d = (volatile u32 *)*(volatile u32 *)(STK_SCREEN_ALIAS + 4u * (*(volatile u32 *)STK_FRAME_COUNT & 1u));
    rtt_alias = (u32)d;
    if (d) { rtt_alias_data = d[1]; d[1] = g_hy_surf[1]; }
    g_rtt_on = 1;
    g_rtt_count++;
}

/* the targets back (hy_upscale's end, or hy_rtt_present when the HUD hook never ran): undo exactly what begin changed; D3D's SetRenderTarget only */
static void hy_rtt_end(void)
{
    volatile u32 *const d = (volatile u32 *)rtt_alias;
    if (!g_rtt_on) return;
    g_rtt_on = 0;
    g_hy_surf[4] = rtt_size;
    *(volatile u32 *)STK_SCREEN_BB = rtt_halo_bb;
    if (d) d[1] = rtt_alias_data;
    gown_begin(GOR_HYRT);                     /* render-target hand-back */
    GC_SETRT(GC_DEV + STK_DEV_BACKBUF, GC_DEV + STK_DEV_BACKBUF_Z);
    gown_end(GOR_HYRT, 0);
}

/* ---- the upscale: the logical W x H region of the back buffer -> the temp (AA-filtered under MSAA) -> the whole back buffer, scaled. Returns 1 = done (also at the
 * max size, where nothing is scaled) / 0 = no temp surface. Also used at Present for split screen 480P WIDE + MSAA (late_upscale; no hybrid there): D3D's
 * single scaled AA copy cannot filter a 1.5x stretch of a multisampled buffer (blocky / doubled edges). One gpu_own.c region (both passes), D3D's own
 * protocol: SaveState, AA-copy setup, StartPush, one quad, RestoreState per pass; VSK_KEEP / VSK_FIX once around both (pass 1's restore leaves D3D's shader,
 * its program shadow, Halo's word and the hw 0-1 shadow as pass 2's save finds them). */

/* Dynamic resolution only (fixed modes unchanged): the measured sub-pixel error of the upscale (dyn sweep shots, ECC on the 3D scene vs native 720): content
 * offset d = A + B s output px, s = phys / logical. 1x: A -0.5 B 0 (both axes). Multisample (1021 / 1022): x A +0.30 B -1.0, y A +0.17 B -1.0. Correction in
 * source texels: u += A (W / physW) + B. Table: Ax, Bx, Ay, By. Then the uniform scale residual per level H = 720 - 36 i (average of 6 x / y fits, identical in
 * x / y and in every AA mode, measured on the dyn7 sweeps): k = 1 + table[i]. */
static const float hy_dc_1x[4] = { -0.5f, 0.0f, -0.5f, 0.0f };
static const float hy_dc_ms[4] = { -0.35f, -0.35f, -0.48f, -0.35f };   /* from UNZOOMED sweeps (zoom path fixed in msaa_resolve) */
static const float hy_dc_scale[11] = { 0.0f, -0.000645f, 0.000261f, 0.001517f, -0.001259f, 0.000068f, 0.001417f, -0.001994f, -0.000305f, 0.001075f, 0.000004f };
#define HY_DC_SSO 0.53125f                    /* the 3D itself lands +0.53125 internal px off at W 640 / 960 and H 360 (D3D's screen-space offset; every AA mode) */

static u32 hy_upscale(const struct hy_at *at)
{
    u32 *tmp, *dst, src, ms = at->pp[4], aa = ms & 0x3000u, filter, q, e, i;
    s32 fx = 1, fy = 1, w = (s32)*at->res_w, h = (s32)*at->res_h, size_save, sz, cu = w >> 1, cv = h >> 1, rect[4];
    float tsx, tsy, psx = 1.0f, psy = 1.0f, bbx = *at->bbx, bby = *at->bby, *f;
    u32 pass;                                 /* this frame's HUD goes into the 1x composite S (the old aa1x_use: S exists, with MSAA, and the temp is the resolve surface) */
    if (w == (s32)*at->res_physw && h == (s32)*at->res_physh) return 1;   /* dynamic res at max = no scaling */
    tmp = g_resolve_va ? g_resolve_surf : g_hy_surf;   /* temp = the resolve surface under MSAA */
    if (!g_resolve_va && !g_hy_va) return 0;
    /* the temp's Size = the CURRENT W x H for the pass (pitch kept): D3D's copy covers the whole target surface, not just the rect (hardware: pass 1 into a
     * 1280x720 temp at H 468 = 10.1 ms, into a 832x468-sized one 2.4 ms; the MSAA resolve temp the same). Restored after pass 2 (the resolve surface is used full-size). */
    sz = size_save = (s32)tmp[4];
    if (sz) tmp[4] = ((u32)sz & 0xFF000000u) | ((u32)(h - 1) << 12) | (u32)(w - 1);   /* (Size 0 = swizzled: dims fixed by Format) */
    rect[0] = rect[1] = 0; rect[2] = w; rect[3] = h;   /* pass 1 region = the logical 3D view */
    if (aa) { fx = (s32)((ms >> 4) & 0xFu); fy = (s32)(ms & 0xFu); }   /* AA sample factors of the back buffer (1, 1 for the 1x1 copy types) */
    pass = g_aa1x_en && g_aa1x_va && g_resolve_va;
    g_aa1x_pass = (u8)pass;
    /* texcoord scale for pass 2 = (logical / physical) / AA factor, position scale = 1 / AA factor for multisample types (D3D draws the AA back buffer in
     * logical units), 1 for supersample / 1x1 */
    tsx = bbx / (float)fx;
    tsy = bby / (float)fy;
    if (pass) {                               /* pass 2 into the 1x composite S (1x scaling) */
        tsx = bbx; tsy = bby;
        if (g_aa1p) { tsx = bbx * (float)fx; tsy = bby * (float)fy; }   /* one pass: sample the AA back buffer itself (texcoords x AA factor) */
    } else if (ms & 0x1000u) {
        psx = 1.0f / (float)fx;
        psy = 1.0f / (float)fy;
    }
    g_hy_ou = g_hy_ov = 0.0f;
    g_hy_k = 1.0f;
    if (g_res_cur == HYU_DYN_MODE) {
        const float *c = (!pass && (ms & 0x1000u)) ? hy_dc_ms : hy_dc_1x;   /* the 1x composite = the 1x chain */
        u32 d = (u32)(720 - h), lv = d / 36u;
        g_hy_ou = c[0] * bbx + c[1];
        g_hy_ov = c[2] * bby + c[3];
        if (w == 640 || w == 960) g_hy_ou += HY_DC_SSO;
        if (h == 360) g_hy_ov += HY_DC_SSO;
        if (h < 720 && d % 36u == 0 && lv <= 10u) g_hy_k = 1.0f + hy_dc_scale[lv];
    }
    gown_begin(GOR_HYUP);                     /* one gpu_own.c region (both passes; hy_gmark's report is inside it, in hybrid_begin) */
    gpu_vs_keep(&g_vsk);
    if (!g_rtt_on && !(pass && g_aa1p)) {     /* pass 1: back buffer region -> temp; none when the 3D was rendered into it, or with one pass (the stretch filters the AA samples) */
        filter = RS_FILTER;                   /* AA downsample filter; Present bypasses filtering with S, so apply the mode's filter here (ms & 0x100 quincunx 4, & 0x200 gaussian 5) */
        if (pass) filter = (ms & 0x100u) ? 4u : (ms & 0x200u) ? 5u : RS_FILTER;
        RS_STATE_SAVE(g_resolve_state);
        RS_AACOPY_SETUP(g_resolve_state, tmp, GC_DEV + STK_DEV_BACKBUF, filter);
        q = RS_STARTPUSH(GC_DEV);
        GC_D(STK_DEV_PUT) = RS_AA_QUAD(q, (u32)fx, (u32)fy, rect);   /* only the logical region (dst pixels) */
        RS_STATE_RESTORE(g_resolve_state);
    }
    /* pass 2: temp -> the whole back buffer (texcoords x logical / physical); the source is the AA back buffer itself with one pass, the target S under the composite */
    src = (pass && g_aa1p) ? GC_DEV + STK_DEV_BACKBUF : (u32)tmp;
    dst = pass ? g_aa1x_surf : (u32 *)(GC_DEV + STK_DEV_BACKBUF);
    RS_STATE_SAVE(g_resolve_state);
    RS_AACOPY_SETUP(g_resolve_state, dst, src, RS_FILTER);   /* #1217: standard linear upscale (480P WIDE) */
    q = RS_STARTPUSH(GC_DEV);
    e = RS_AA_QUAD(q, 1u, 1u, 0);
    if (e == q + RS_QUAD_DWORDS * 4u) {       /* the plain quad: its 3 vertices {x, y, u, v} at dwords 0x18..0x23 */
        f = (float *)q;
        for (i = RS_QUAD_UV0; i < RS_QUAD_UV0 + 12u; i += 4u) {
            f[i] *= psx;
            f[i + 1] *= psy;
            f[i + 2] = (f[i + 2] * tsx + g_hy_ou - (float)cu) * g_hy_k + (float)cu;   /* scale k about the centre */
            f[i + 3] = (f[i + 3] * tsy + g_hy_ov - (float)cv) * g_hy_k + (float)cv;
        }
    }
    GC_D(STK_DEV_PUT) = e;
    RS_STATE_RESTORE(g_resolve_state);
    gpu_vs_fix(&g_vsk);                       /* Halo's shader / cache / hw 0-1 (after both passes) */
    gown_end(GOR_HYUP, GO_COPY | GO_KEEPRT);  /* (before the hand-backs below: regions never nest) */
    tmp[4] = (u32)size_save;                  /* the full Size back */
    hy_rtt_end();
    if (pass) aa1x_begin();                   /* the HUD into S, Present copies S */
    return 1;
}

/* the stub of hy_upscale (late_upscale at Present): the result goes through g_hy_ok, the stub loads it as EAX */
void GC_STD hy_upscale_entry(const struct hy_at *at)
{
    g_hy_ok = hy_upscale(at);
}

/* present_hook before D3D_PRESENT (the stub tests g_rtt_on): the HUD hook never ran this frame, the 3D is still in the temp -> stretch now */
void GC_STD hy_rtt_present(const struct hy_at *at)
{
    hy_upscale(at);                           /* (pass 2 only; ends with hy_rtt_end) */
    hy_rtt_end();                             /* (if it bailed out) */
}

/* Start of the 3D view (single player view only): the GPU upscale, then Halo's 2D state -> 720P. ANA branches to hybrid_ana. Undone by hybrid_end. */
void GC_STD hybrid_begin(const struct hy_at *at)
{
    u32 mode = g_res_cur, ok = 0, i, xn, xd, yn, yd;
    if (g_hy_active) return;
    if (fc_players(0) >= HYU_SPLIT_MAX) return;   /* single player window only */
    if (mode == HYU_ANA_MODE || mode == HYU_1080F_MODE || mode == 4u) {
        if (*at->ir) { hy_arg(at->gmark, 0); (void)hy_upscale(at); hy_arg(at->gmark, 1); }
        hybrid_hud_720(at);
        return;
    }
    if (mode != HYU_DYN_MODE && mode != HYU_WIDE_MODE) return;
    if (!*at->ir) return;
    hy_arg(at->gmark, 0);                             /* GPU time of the upscale (two report slots) */
    ok = hy_upscale(at);
    hy_arg(at->gmark, 1);
    if (!ok) return;
    /* ---- 2D state -> 720P */
    hy_snapshot(hyu.save);
    xn = *at->res_physw;                      /* factors for re-scaling the rects */
    xd = *at->res_w;
    yn = *at->res_physh;
    yd = *at->res_h;
    for (i = 0; i < 6u; i++) {                /* g_screen_bounds_0 / _1 = y0 | x0, y1 | x1 (shorts: y @+0, x @+2); window rect, safe rect */
        volatile u16 *p = hy_pair(i);
        hy_scale_short(p, yn, yd);
        hy_scale_short(p + 1, xn, xd);
    }
    if (mode == HYU_DYN_MODE) {               /* title-safe rect straight from the physical size: scaling the low-res one (3/40 W truncated, then x phys/W
                                               * truncated) put the HUD 1-2 px off at most levels (H612: y0 52 vs 54, x0 95 vs 96) */
        volatile u16 *s = (volatile u16 *)HYU_SAFE;
        s[0] = (u16)(*at->res_physh * 3u / 40u);          /* y0 */
        s[1] = (u16)(*at->res_physw * 3u / 40u);          /* x0 */
        s[2] = (u16)(*at->res_physh * 37u / 40u);         /* y1 */
        s[3] = (u16)(*at->res_physw * 37u / 40u);         /* x1 */
    }
    hy_arg(at->res_compute, HYU_720_MODE);            /* 720P hook variables (before the snapshot below and the viewport: it rewrites both) */
    g_resolve_push = 0;                       /* the resolve surface serves as the temp */
    hy_enter(at);                             /* (0, 0, 1280, 720) */
}

/* Once per frame from the present hook (the stub tests g_hy_active): put back what hybrid_begin saved, so the next frame starts from the 854x480 logical state. */
void GC_STD hybrid_end(const struct hy_at *at)
{
    HYSYM(g_hy_save, save); HYSYM(g_hy_scaled, scaled); HYSYM(g_hy_count, count);
    HYSYM(g_vp_num, vp_num); HYSYM(g_vp_den, vp_den); HYSYM(g_vp_buf, vp_buf);
    g_hy_active = 0;
    g_vp_on = 0;
    hy_apply(hyu.save);
    hy_arg(at->res_compute, g_res_cur);
}

/* CINEMATIC OVERLAY WINDOW 0x5D340 (letterbox bars + chapter title) copies the window desc into 0x2FEB90.. (window rect 0x2FEBBC, safe 0x2FEBC4) and
 * then draws 0x11A3A0, with no HUD: apply the hybrid UI state (480W 720p UI / ANA 16:9 layout) even without HUD drawing. When it is already on,
 * 0x5D340 also reset g_screen_bounds and (0x800E0 -> 0x7E8A0) the viewport from them -> bars / title clipped to 75% (ANA) / 66% (480W):
 * put the scaled bounds and rects back, and the full viewport. */
void GC_STD cine_overlay(const struct hy_at *at)
{
    if (!g_hy_active) { hybrid_begin(at); return; }
    hy_apply(hyu.scaled);
    GC_SETVIEWPORT((const u32 *)at->vp_full);
}

/* CALL at 0x7E98D (rasterizer_set_render_target -> SetViewport), ANA UI state, the screen case: the viewport Halo built, x * 640 / 854 */
void GC_STD vp_halo(const u32 *vp)
{
    u32 i;
    for (i = 0; i < 6u; i++) hyu.vp_buf[i] = vp[i];
    vp_scale_xy(hyu.vp_buf);
    GC_SETVIEWPORT(hyu.vp_buf);
}

#pragma GCC pop_options
