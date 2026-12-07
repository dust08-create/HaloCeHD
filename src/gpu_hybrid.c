/* gpu_hybrid.c - the hybrid UI state: 480P WIDE / DYNAMIC resolution (HUD and menus at 720p) and the 480P ANA viewport map (gpu module;
 * #included by occ.c after gpu_resolve.c). Ported from 35_hybrid_480w.asm (#408, slice A3a of #55, D-arch-118).
 *
 * hybrid_begin (the first 3D view of a frame, single player window only) runs the GPU upscale (still asm: hy_direct / hy_upscale, through
 * hy_at) and switches Halo's 2D state to the 720P values: g_screen_bounds (0x2FC6F4 / F8), the window rect and the title-safe rect
 * (0x2FEBBC / 0x2FEBC4), the mod's hook variables (res_compute) and the viewport. ANA (480P ANAMORPHIC, native 640x480 3D) has no copy
 * pass: its HUD / UI is laid out as 16:9 854x480 and every viewport Halo or the mod sets is mapped x * 640 / 854 (vp_halo, called from the
 * asm stub at the SetViewport call 0x7E98D). hybrid_end (once per frame, from the present hook) puts the logical state back.
 * cine_overlay (CALL 0x11A3A0 @0x5D3CF, the letterbox bars and chapter title, no HUD) applies the UI state, or re-applies the scaled one.
 *
 * hy_at (the first asm_tab, D-arch-118, with no new asm label, D-arch-129): the asm stubs in 35_hybrid_480w.asm build on the stack, for the
 * call, a table of the asm data and code C cannot see (the resolution values, the mod's viewports, the addresses of hy_direct / hy_upscale /
 * res_compute / hy_gmark, which C calls with EAX through inline asm); every entry is GC_STD f(const struct hy_at *). The table is declared
 * twice, here and in the asm (macro HY_AT_CALL); the order below is the asm's order.
 * Ordering: res_compute runs before the scaled snapshot and before SetViewport(viewport_full) (it rewrites the viewports and the
 * hook variables); every access to Halo's globals is volatile, so the compiler keeps that order.
 * C owns the data; the asm keeps `equ` aliases (35_hybrid_480w.asm): the globals tools poke by name are standalone, the other scalars
 * are the one static struct hyu (exported to the asm as OCC_g_hy_* absolute symbols from offsetof, like occ_ov_syms).
 * Integer-only (no SSE / MMX / x87): no float-to-int casts. SIMD: rejected (no pixel loops; hy_scale_short is 12 divides, no pmaddwd). */
#include "stock/stock.h"
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define HYU_ANA_MODE     1u                   /* g_res_cur values (30_res_modes.asm) */
#define HYU_WIDE_MODE    2u                   /* 480P WIDE: the hybrid */
#define HYU_720_MODE     3u                   /* the 720P hook variables the HUD is drawn with */
#define HYU_ANA_UI_MODE  5u                   /* ANA UI state: 854x480 layout */
#define HYU_DYN_MODE     6u                   /* dynamic resolution: the same path as 480P WIDE */
#define HYU_SPLIT_MAX    2                    /* single player window only: the local player count word is < 2 */
#define HYU_WIN          (STK_RENDER_CAMERA + 0x2Cu)    /* window rect {y0, x0, y1, x1} then the safe rect (s16 each): 0x2FEBBC */
#define HYU_SAFE         (STK_RENDER_CAMERA + 0x34u)    /* 0x2FEBC4 */

typedef const volatile u32 hy_cu32;
struct hy_at {                                /* the table the asm stub builds on the stack (HY_AT_CALL in 35_hybrid_480w.asm): the same order, one dword each */
    hy_cu32 *ir;                              /* g_ir: internal-resolution (backbuffer scale) active */
    hy_cu32 *res_w, *res_h, *res_physw, *res_physh;   /* g_res_W / H (logical), g_res_physW / H (physical) */
    volatile u32 *vp_full, *vp_scaled, *vp_loading, *vp_sniper, *vp_numbers;   /* the mod's viewports (D3DVIEWPORT8, 6 dwords) */
    hy_cu32 *ui_w;                            /* res_modes[ANA_UI_MODE] logical width: 854 */
    const volatile u8 *direct, *mark_at;      /* g_hy_direct (staged copy into the next front), g_hy_mark_at (governor markers) */
    void *hy_direct;                          /* asm, every register kept but EAX = 1 done / 0 not possible */
    void *hy_upscale;                         /* asm, the same */
    void *res_compute;                        /* asm: EAX = mode, every register kept */
    void *gmark;                              /* asm hy_gmark: EAX = 0 before / 1 after the upscale, every register kept */
    hy_cu32 *players;                         /* g_local_player_info_ptr (0x2FAD20): [ptr + 0x24] word = the local player count, read live (fc_w.split is per window: stale at the HUD / cinematic hooks) */
};

/* the asm entries take EAX and keep every register: called through inline asm, no thunk */
static u32 hy_ret(void *fn)
{
    u32 r;
    __asm__ volatile("call *%1" : "=a"(r) : "r"(fn) : "memory", "cc");
    return r;
}
static void hy_arg(void *fn, u32 eax)
{
    __asm__ volatile("call *%1" : "+a"(eax) : "r"(fn) : "memory", "cc");
}

u32 g_hy_va;                                  /* the pass-1 temp's pool block (hybrid_alloc / hybrid_free); 0 = none */
u32 g_hy_pitch;                               /* its pitch */
u32 g_hy_active;                              /* the UI state is on this frame (hybrid_begin .. hybrid_end) */
u32 g_hy_surf[6];                             /* the temp's D3DSurface header */
u32 g_vp_on;                                  /* ANA: Halo viewports are mapped x * g_vp_num / g_vp_den */
u32 g_hy_ou;                                  /* hy_upscale's u offset (a float; written and read by the asm) */
u8  g_hy_rtt = 1;                             /* render the 3D directly into the temp (PC poke; default on) */
u8  g_rtt_on;                                 /* ... and it is on this frame */

static struct hyu_state {                      /* the other scalars; the asm reads g_hy_scaled, g_hy_ran and g_hy_last (OCC_g_hy_* below) */
    u32 save[6];                              /* bounds (2 dwords) + window / safe rects (4) as Halo had them, put back by hybrid_end */
    u32 scaled[6];                            /* the same in the UI state (cine_overlay puts them back; 10_core_hooks reads scaled + 8) */
    u32 count;                                /* hybrid frames since boot (telemetry) */
    u32 ran, last;                            /* a hybrid frame ran this frame / the last frame (stats) */
    u32 vp_num, vp_den;                       /* ANA: viewport x * num / den (physical 640 / UI 854) */
    u32 vp_buf[6];                            /* the viewport Halo set, mapped */
} hyu = { .vp_num = 640, .vp_den = 854 };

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

/* ESI = viewport {X, Y, W, H, ..}: X and the right edge * hyu.vp_num / hyu.vp_den, rounded */
static void vp_scale_x(volatile u32 *vp)
{
    s32 num = (s32)hyu.vp_num, den = (s32)hyu.vp_den, half = (s32)(hyu.vp_den >> 1);
    s32 x = (s32)vp[0], right = x + (s32)vp[2];
    x = (x * num + half) / den;
    vp[0] = (u32)x;
    vp[2] = (u32)((right * num + half) / den - x);
}

/* the frame's snapshot of the UI state; the viewport the HUD is drawn into */
static void hy_enter(const struct hy_at *at)
{
    hy_snapshot(hyu.scaled);
    g_hy_active = 1;
    hyu.ran = 1;
    hyu.count++;
    GC_SETVIEWPORT((const u32 *)at->vp_full);
}

/* 480P ANA: the layout is 16:9 854x480, the surface 640 wide: x shorts * 854 / 640, then every viewport * 640 / 854 */
static void hybrid_ana(const struct hy_at *at)
{
    u32 i, xn, xd;
    hy_snapshot(hyu.save);
    xn = *at->ui_w;                           /* 854: y unchanged, H is the same */
    xd = *at->res_w;                          /* 640 */
    for (i = 0; i < 6u; i++) hy_scale_short(hy_pair(i) + 1, xn, xd);
    hy_arg(at->res_compute, HYU_ANA_UI_MODE);         /* hook vars for 854x480 (UIw 640, xoff 107) */
    hyu.vp_num = *at->res_physw;
    hyu.vp_den = *at->res_w;
    vp_scale_x(at->vp_full);                  /* the mod's own viewports -> physical */
    vp_scale_x(at->vp_scaled);
    vp_scale_x(at->vp_loading);
    vp_scale_x(at->vp_sniper);
    vp_scale_x(at->vp_numbers);
    g_vp_on = 1;
    hy_enter(at);                             /* (0, 0, 640, 480) */
}

/* Start of the 3D view (single player view only): the GPU upscale, then Halo's 2D state -> 720P. ANA branches to hybrid_ana. Undone by hybrid_end. */
void GC_STD hybrid_begin(const struct hy_at *at)
{
    u32 mode = g_res_cur, ok = 0, i, xn, xd, yn, yd;
    if (g_hy_active) return;
    if ((s16)*(volatile u16 *)(*at->players + 0x24u) >= HYU_SPLIT_MAX) return;   /* single player window only */
    if (mode == HYU_ANA_MODE) { hybrid_ana(at); return; }
    if (mode != HYU_DYN_MODE && mode != HYU_WIDE_MODE) return;
    if (!*at->ir) return;
    hy_arg(at->gmark, 0);                             /* GPU time of the upscale (two report slots) */
    if (*at->direct) ok = hy_ret(at->hy_direct);    /* governor: one scaled copy straight into the next front buffer */
    if (!ok) ok = hy_ret(at->hy_upscale);
    if (*at->mark_at) hy_arg(at->gmark, 1);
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
    HYSYM(g_hy_save, save); HYSYM(g_hy_scaled, scaled); HYSYM(g_hy_count, count); HYSYM(g_hy_ran, ran); HYSYM(g_hy_last, last);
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
    vp_scale_x(hyu.vp_buf);
    GC_SETVIEWPORT(hyu.vp_buf);
}

#pragma GCC pop_options
