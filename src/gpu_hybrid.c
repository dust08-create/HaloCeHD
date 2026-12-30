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
 * experiment switches g_hy_exp / g_hy_mark_at and the dead stats words g_hy_ran / g_hy_last.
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
#include "res_modes.h"
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define HYU_ANA_MODE     1u                   /* g_res_cur values (30_res_modes.asm) */
#define HYU_WIDE_MODE    2u                   /* 480P WIDE: the hybrid */
#define HYU_720_MODE     3u                   /* the 720P hook variables the HUD is drawn with */
#define HYU_ANA_UI_MODE  5u                   /* ANA UI state: 854x480 layout */
#define HYU_1080F_MODE   7u                   /* #1189: 1080I FIELD (1920x540 -> 2x vertical TV stretch) */
#define HYU_1080F_UI     8u                   /* #1189: 1080I FIELD UI state: 960x540 layout stretched 2x X */
#define HYU_SPLIT_MAX    2                    /* single player window only: the local player count word is < 2 */
#define HYU_WIN          (STK_RENDER_CAMERA + 0x2Cu)    /* window rect {y0, x0, y1, x1} then the safe rect (s16 each): 0x2FEBBC */
#define HYU_SAFE         (STK_RENDER_CAMERA + 0x34u)    /* 0x2FEBC4 */

/* #1217: 480P WIDE Gaussian filter removed; always uses standard linear upscale (RS_FILTER).
 * #55 Wave 5: retired src/asm/35_hybrid_480w.asm and struct hy_at bridge table completely.
 * Reads C-owned g_res_W/H/physW/physH, g_cur_ms, and cached g_rm_ctx directly; calls
 * rm_compute_c directly in C. Only hy_gmark (49_gpu_markers.asm) stays a single boot-bound pointer. */
void *g_hy_gmark_fn;

/* hy_gmark takes EAX (0 before / 1 after) and keeps every register */
static void hy_gmark_call(u32 eax)
{
    if (!g_hy_gmark_fn) return;
    __asm__ volatile("call *%1" : "+a"(eax) : "r"(g_hy_gmark_fn) : "memory", "cc");
}

u32 g_hy_va;                                  /* the pass-1 temp's pool block (hybrid_alloc / hybrid_free); 0 = none */
u32 g_hy_pitch;                               /* its pitch */
u32 g_hy_active;                              /* the UI state is on this frame (hybrid_begin .. hybrid_end) */
u32 g_hy_surf[6];                             /* the temp's D3DSurface header */
u32 g_vp_on;                                  /* ANA: Halo viewports are mapped x * g_vp_num / g_vp_den */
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
static void hy_enter(void)
{
    hy_snapshot(hyu.scaled);
    g_hy_active = 1;
    hyu.count++;
    GC_SETVIEWPORT((const u32 *)g_rm_ctx->viewport_full);
}

/* #1189/#1190: Canonical 720p-normalized HUD pass for ALL non-720p physical modes
 * (480P ANA 640x480, 1080I 1920x1080, 1080I FIELD 1920x540): lay out HUD in 1280x720
 * (exact 720p screen-fraction size), then map viewports onto native physical (physW x physH). */
static void hybrid_hud_720(void)
{
    u32 i, rw = (u32)g_res_W, rh = (u32)g_res_H, pw = (u32)g_res_physW, ph = (u32)g_res_physH;
    hy_snapshot(hyu.save);
    for (i = 0; i < 6u; i++) {
        volatile u16 *p = hy_pair(i);
        hy_scale_short(p,     720u,  rh);
        hy_scale_short(p + 1, 1280u, rw);
    }
    rm_compute_c(g_rm_ctx, HYU_720_MODE);
    hyu.vp_num  = pw; hyu.vp_den  = 1280u;
    hyu.vp_ynum = ph; hyu.vp_yden = 720u;
    vp_scale_xy(g_rm_ctx->viewport_full);
    vp_scale_xy(g_rm_ctx->viewport_scaled);
    vp_scale_xy(g_rm_ctx->viewport_loading);
    vp_scale_xy(g_rm_ctx->viewport_sniper);
    vp_scale_xy(g_rm_ctx->viewport_sniper_numbers);
    g_vp_on = (pw != 1280u || ph != 720u) ? 1u : 0u;
    hy_enter();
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

/* gm_wb, before window begin sets the target (fast-path entry hy_rtt_begin keeps g_hy_va == 0 out of here) */
static __attribute__((used, noinline)) void hy_rtt_begin_c(void)
{
    volatile u32 *const bb = (volatile u32 *)STK_SCREEN_BB;
    u32 w = (u32)g_res_W, h = (u32)g_res_H, mode = g_res_cur;
    volatile u32 *d;
    if (!g_rm_ctx || !g_hy_rtt || g_rtt_on || !*g_rm_ctx->g_ir || !g_hy_va || g_resolve_va) return;   /* no MSAA: the AA path resolves into its own surface */
    if (mode != HYU_WIDE_MODE) return;
    if (fc_players(0) >= HYU_SPLIT_MAX) return;   /* single player window only */
    if (w == (u32)g_res_physW && h == (u32)g_res_physH) return;   /* at the max size: no upscale, render normally */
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

u32 hy_upscale_c(void)
{
    u32 *tmp, *dst, src, ms = g_cur_ms, aa = ms & 0x3000u, filter, q, e, i;
    s32 fx = 1, fy = 1, w = g_res_W, h = g_res_H, size_save, sz, rect[4];
    float tsx, tsy, psx = 1.0f, psy = 1.0f, bbx, bby, *f;
    u32 pass;                                 /* this frame's HUD goes into the 1x composite S (the old aa1x_use: S exists, with MSAA, and the temp is the resolve surface) */
    if (!g_rm_ctx) return 0;
    if (w == g_res_physW && h == g_res_physH) return 1;
    bbx = *g_rm_ctx->g_bbscale_x;
    bby = *g_rm_ctx->g_bbscale_y;
    tmp = g_resolve_va ? g_resolve_surf : g_hy_surf;   /* temp = the resolve surface under MSAA */
    if (!g_resolve_va && !g_hy_va) return 0;
    /* the temp's Size = the CURRENT W x H for the pass (pitch kept): D3D's copy covers the whole target surface, not just the rect.
     * Restored after pass 2 (the resolve surface is used full-size). */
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
            f[i + 2] *= tsx;
            f[i + 3] *= tsy;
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

/* present_hook before D3D_PRESENT: the HUD hook never ran this frame, the 3D is still in the temp -> stretch now */
void hy_rtt_present(void)
{
    if (!g_rtt_on) return;
    hy_upscale_c();                           /* (pass 2 only; ends with hy_rtt_end) */
    hy_rtt_end();                             /* (if it bailed out) */
}

/* Start of the 3D view (single player view only): the GPU upscale, then Halo's 2D state -> 720P. ANA/1080I branches to hybrid_hud_720. Undone by hybrid_end. */
void hybrid_begin(void)
{
    u32 mode = g_res_cur, ok = 0, i, xn, xd, yn, yd;
    if (g_hy_active || !g_rm_ctx) return;
    if (fc_players(0) >= HYU_SPLIT_MAX) return;   /* single player window only */
    if (mode == HYU_ANA_MODE || mode == HYU_1080F_MODE || mode == 4u) { hybrid_hud_720(); return; }
    if (mode != HYU_WIDE_MODE) return;
    if (!*g_rm_ctx->g_ir) return;
    hy_gmark_call(0);                                 /* GPU time of the upscale (two report slots) */
    ok = hy_upscale_c();
    hy_gmark_call(1);
    if (!ok) return;
    /* ---- 2D state -> 720P */
    hy_snapshot(hyu.save);
    xn = (u32)g_res_physW;                    /* factors for re-scaling the rects */
    xd = (u32)g_res_W;
    yn = (u32)g_res_physH;
    yd = (u32)g_res_H;
    for (i = 0; i < 6u; i++) {                /* g_screen_bounds_0 / _1 = y0 | x0, y1 | x1 (shorts: y @+0, x @+2); window rect, safe rect */
        volatile u16 *p = hy_pair(i);
        hy_scale_short(p, yn, yd);
        hy_scale_short(p + 1, xn, xd);
    }
    rm_compute_c(g_rm_ctx, HYU_720_MODE);     /* 720P hook variables (before the snapshot below and the viewport: it rewrites both) */
    g_resolve_push = 0;                       /* the resolve surface serves as the temp */
    hy_enter();                               /* (0, 0, 1280, 720) */
}

/* Once per frame from the present hook: put back what hybrid_begin saved, so the next frame starts from the logical state. */
void hybrid_end(void)
{
    HYSYM(g_hy_save, save); HYSYM(g_hy_scaled, scaled); HYSYM(g_hy_count, count);
    HYSYM(g_vp_num, vp_num); HYSYM(g_vp_den, vp_den); HYSYM(g_vp_buf, vp_buf);
    if (!g_hy_active) return;
    g_hy_active = 0;
    g_vp_on = 0;
    hy_apply(hyu.save);
    if (g_rm_ctx) rm_compute_c(g_rm_ctx, g_res_cur);
}

/* Helper for cine_overlay_hook (0x5D3CF -> 0x11A3A0): apply hybrid UI state before letterbox/title draw. */
static __attribute__((used, noinline)) void cine_overlay_c(void)
{
    if (!g_hy_active) {
        hybrid_begin();
    } else {
        hy_apply(hyu.scaled);
        if (g_rm_ctx) GC_SETVIEWPORT((const u32 *)g_rm_ctx->viewport_full);
    }
}

/* CALL at 0x7E98D (rasterizer_set_render_target -> SetViewport), ANA/720p-HUD state, screen case: map viewport -> physical */
void GC_STD vp_halo(const u32 *vp)
{
    u32 i;
    for (i = 0; i < 6u; i++) hyu.vp_buf[i] = vp[i];
    vp_scale_xy(hyu.vp_buf);
    GC_SETVIEWPORT(hyu.vp_buf);
}

/* #55 Wave 5: retired src/asm/35_hybrid_480w.asm hooks (custom register / XMM / x87 ABIs).
 * - hy_rtt_begin: gm_wb fast-path entry (preserves all GPRs + EFLAGS + XMM0..7: hy_zoomed uses SSE1).
 * - hud_draw_hook: CALL 0x0E3330 @0xD6E33 (preserves all GPRs + EFLAGS + DF before tail-jump).
 * - cine_overlay_hook: CALL 0x11A3A0 @0x5D3CF (preserves all GPRs + EFLAGS + DF before tail-jump).
 * - vp_halo_hook: CALL 0x1817F0 @0x7E98D (DI = render target case; only 0 maps).
 * - flare_ana_hook: JMP @0x63E80 (EAX = {sx, sy} or NULL; g_ana_k != 1.0f iff g_ana != 0).
 * - sun_ray_stub: CALL 0x1846C0 @0x7244C (ST0 = ray step; writes B+0x14 and scaled x at B+0x1C). */
__asm__(".text\n"
        ".globl hy_rtt_begin\n"
        "hy_rtt_begin:\n"
        "    cmpl $0, g_hy_va\n"
        "    je   1f\n"
        "    pushfl\n"
        "    pushal\n"
        "    cld\n"
        "    subl $128, %esp\n"
        "    movups %xmm0,   0(%esp)\n"
        "    movups %xmm1,  16(%esp)\n"
        "    movups %xmm2,  32(%esp)\n"
        "    movups %xmm3,  48(%esp)\n"
        "    movups %xmm4,  64(%esp)\n"
        "    movups %xmm5,  80(%esp)\n"
        "    movups %xmm6,  96(%esp)\n"
        "    movups %xmm7, 112(%esp)\n"
        "    call hy_rtt_begin_c\n"
        "    movups   0(%esp), %xmm0\n"
        "    movups  16(%esp), %xmm1\n"
        "    movups  32(%esp), %xmm2\n"
        "    movups  48(%esp), %xmm3\n"
        "    movups  64(%esp), %xmm4\n"
        "    movups  80(%esp), %xmm5\n"
        "    movups  96(%esp), %xmm6\n"
        "    movups 112(%esp), %xmm7\n"
        "    addl $128, %esp\n"
        "    popal\n"
        "    popfl\n"
        "1:  ret\n"
        ".globl hud_draw_hook\n"
        "hud_draw_hook:\n"
        "    cmpl $0, g_hy_active\n"
        "    jne  1f\n"
        "    pushfl\n"
        "    pushal\n"
        "    cld\n"
        "    call hybrid_begin\n"
        "    popal\n"
        "    popfl\n"
        "1:  jmp  0x000E3330\n"
        ".globl cine_overlay_hook\n"
        "cine_overlay_hook:\n"
        "    pushfl\n"
        "    pushal\n"
        "    cld\n"
        "    call cine_overlay_c\n"
        "    popal\n"
        "    popfl\n"
        "    jmp  0x0011A3A0\n"
        ".globl vp_halo_hook\n"
        "vp_halo_hook:\n"
        "    cmpl $0, g_vp_on\n"
        "    je   1f\n"
        "    testw %di, %di\n"
        "    jnz  1f\n"
        "    jmp  vp_halo\n"
        "1:  jmp  0x1817F0\n"
        ".globl flare_ana_hook\n"
        "flare_ana_hook:\n"
        "    cmpl $0x3F800000, g_ana_k\n"
        "    je   3f\n"
        "    testl %eax, %eax\n"
        "    jnz  1f\n"
        "    movl $0x3F800000, g_flare_s+4\n"
        "    flds g_ana_k\n"
        "    jmp  2f\n"
        "1:  pushl 4(%eax)\n"
        "    popl g_flare_s+4\n"
        "    flds (%eax)\n"
        "    fmuls g_ana_k\n"
        "2:  fstps g_flare_s\n"
        "    movl $g_flare_s, %eax\n"
        "3:  flds 8(%esp)\n"
        "    subl $0x18, %esp\n"
        "    jmp  0x063E87\n"
        ".globl sun_ray_stub\n"
        "sun_ray_stub:\n"
        "    fsts 0x1C(%esp)\n"
        "    fmuls g_ana_k\n"
        "    fstps 0x24(%esp)\n"
        "    jmp  0x1846C0\n");

#pragma GCC pop_options
