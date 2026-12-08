/* gpu_resolve.c - the MSAA resolve surface, the per-frame resolve, the 1x composite and flare visibility (gpu module; #included by occ.c after gpu_own.c).
 * Ported from 34_msaa_resolve.asm (#403, slice A2a of #55, then #404, A2b: flare visibility; D-arch-118).
 *
 * With MSAA the back buffer is 2x / 4x the size, but Halo samples it as the "screen" texture (rasterizer_set_texture_target case 0: the
 * weapon zoom, the sun's quarter-size downsample, camo) with 1x texel coordinates. So a 1x surface (W x H, from the fb pool) is kept and
 * msaa_resolve runs D3D's own filtered AA -> 1x copy (Present's 0x1853A0: save 0x184E50, setup 0x184D80, StartPush 0x188660 + quad
 * 0x185100, restore 0x184FE0) before a screen bind, unless nothing was drawn since the last one (push pointer unchanged: the asm stub's
 * early-out). Per resolve, in D3D's order: SaveState, AA-copy setup, SetTSS x2, Flush, one quad, RestoreState, SetTSS, vs_fix. No clears, no waits.
 * aa1x_*: AA + dynamic resolution composite (g_aa1x_en): the upscale lands in a 1x physical-size surface S, the HUD is drawn into S and
 * Present's copy reads S 1:1 (filter 2, factors 1): no stretch into the AA back buffer and no second filtering (~4.5 ms at 2x, 6 ms at 4x).
 * C owns the data; the asm keeps `equ` aliases (34_msaa_resolve.asm) and stubs where it calls with live registers. The tile regions the
 * old resolve / hybrid temp could take (governor A/B, never on) are gone (D-arch-122). Integer-only (no SSE / MMX): the u / v fix is
 * x87 (6 ops) like the asm. SIMD: rejected (24 B header copy; SSE would need an fxsave mid-frame).
 * Flare visibility (vis_result, vis_poll): see the block at the end of the file. SIMD there: rejected (a 128-id bitmap walked with bsf; an MMX scan would need EMMS). */
#include "stock/stock.h"
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#ifndef GO_COPY
#define GO_COPY      (GO_DEFER | GO_RS | GO_PS | GO_VS | GO_TEX)   /* D3D's AA-copy protocol (save 0x184E50 .. restore 0x184FE0) */
#endif
#define RS_TSS_ALPHAOP    4u                  /* D3D texture stage states used by the copy */
#define RS_TSS_ALPHAARG1  6u
#define RS_TA_TEXTURE     2u                  /* D3DTA_TEXTURE */
#define RS_TOP_SELECTARG1 2u                  /* D3DTOP_SELECTARG1 */
#define RS_FILTER         2u                  /* linear, as Present */
#define RS_UV_OFF         0.65f               /* dynamic res: the copy lands -0.65 internal px off */
#define RS_DYN_MODE       6u                  /* g_res_cur: dynamic resolution */
#define RS_QUAD_DWORDS    0x26u               /* the AA-copy quad of a plain copy: 38 dwords */
#define RS_QUAD_UV0       0x18u               /* its three vertices' u / v at dword 0x18 + 4 k + 2 / 3 */
#define RS_REFCOUNT       0x100u              /* refcount high word: D3D's AddRef / Release around SetRenderTarget never destroys it */

#define RS_STATE_SAVE     ((void (GC_STD *)(u32 *))STK_D3D_AACOPY_SAVE)
#define RS_STATE_RESTORE  ((void (GC_STD *)(u32 *))STK_D3D_AACOPY_RESTORE)
#define RS_AACOPY_SETUP   ((void (GC_STD *)(u32 *, const u32 *, u32, u32))STK_D3D_AACOPY_SETUP)
#define RS_FLUSH          ((void (GC_STD *)(void))STK_D3D_FLUSH_STATE)
#define RS_STARTPUSH      ((u32 (GC_STD *)(u32))STK_D3D_STARTPUSH)
#define RS_AA_QUAD        ((u32 (GC_STD *)(u32, u32, u32, const s32 *))STK_D3D_AA_QUAD)

u32 g_vis_div = 1;                            /* flare visibility: the AA sample count, set by resolve_alloc (1 = no MSAA; 32_res_switch.asm reads it through its alias) */
u32 g_resolve_va;                             /* the resolve surface's pool block (g_resolve_surf is in gpu_res.c); 0 = none / no MSAA */
u32 g_resolve_push;                           /* D3D's push pointer after the last resolve (the stub's "nothing drawn since" test) */
u32 g_resolve_count;                          /* resolves since boot (crash log) */
u32 g_resolve_frame_n, g_resolve_last_n;      /* resolves this frame / last frame (stats) */
u32 g_resolve_state[0x260 / 4];               /* D3D's saved state: D3D_aacopy_save_state writes 0x258 B (also the hybrid / shot copies') */
struct gpu_vsk g_vsk;                         /* VSK_KEEP / VSK_FIX (asm sites; the resolve's own too): the sites never nest */
u32 g_aa1x_va;                                /* S, the 1x composite surface's pool block */
u32 g_aa1x_surf[6];                           /* its D3DSurface header */
u32 g_aa1x_halo_bb;                           /* Halo's screen target (0x2E35A4) while S is the target */
u32 g_aa1x_count;                             /* composites begun (telemetry) */
u8  g_aa1x_en = 1;                            /* PC-pokeable A/B: 0 stretches into the AA back buffer */
u8  g_aa1x_on, g_aa1x_pres, g_aa1x_pass;      /* S is the target / Present copies S / this frame's HUD goes into S (35_hybrid_480w.asm) */
u8  g_aa1p;                                   /* one pass (PC poke): stretch straight from the AA back buffer, no resolve pass */

/* the pitch-aligned size of a 1x surface like the front buffer template (dev+0x2168), from its Size word; 0 = no template */
static u32 rs_size(void)
{
    u32 fmt = GC_D(STK_DEV_BACKBUF_LOG + STK_SURF_SIZE);
    if (!fmt || !GC_D(STK_DEV_BACKBUF_LOG + STK_RES_DATA)) return 0;
    return ((((fmt >> 24) + 1u) << 6) * (((fmt >> 12) & 0xFFFu) + 1u) + 0x3FFFu) & ~0x3FFFu;
}

/* the surface header for a block: the front buffer's, Data = the physical address, no fence, no refcount below 0x100 */
static void rs_header(u32 *surf, u32 va)
{
    u32 i;
    for (i = 0; i < 6u; i++) surf[i] = GC_D(STK_DEV_BACKBUF_LOG + 4u * i);
    surf[1] = va & 0x0FFFFFFFu;
    surf[2] = 0;
    surf[5] = 0;
    surf[0] = (surf[0] & 0xFFFF0000u) | RS_REFCOUNT;
}

/* After every res_switch (the stub passes pp MultiSampleType): the 1x resolve surface for an MSAA mode, from the pool, else the kernel
 * (720P 4x does not fit the pool). 1 = allocated (the stub adds the BC_RESOLVE breadcrumb). */
u32 resolve_alloc(u32 ms)
{
    u32 size, va, n = (ms & 0x3000u) ? ((ms >> 4) & 0xFu) * (ms & 0xFu) : 1u;
    g_vis_div = n ? n : 1u;                       /* flare visibility: the GPU counts samples (vis_result below) */
    if (n <= 1u) return 0;   /* no MSAA / the 1x1 copy path (480W without MSAA) */
    size = rs_size();
    if (!size) return 0;
    va = fb_pool_alloc(size, 0, FB_POOL_HIGH, FB_POOL_ALIGN, FB_POOL_PROT);
    if (!va) return 0;
    g_resolve_va = va;
    rs_header(g_resolve_surf, va);
    g_resolve_push = 0;
    return 1;
}

/* the 1x composite surface for AA + dynamic resolution (every switch): S when the resolve surface and the IR mode exist, else freed */
void aa1x_free(void)
{
    u32 va = g_aa1x_va;
    if (!va) return;
    g_aa1x_va = 0;
    g_aa1x_surf[1] = 0;
    fb_pool_free(va);
}

void aa1x_alloc(u32 ir)
{
    u32 size, va;
    if (!g_resolve_va || !ir) { aa1x_free(); return; }
    if (g_aa1x_va) return;
    size = rs_size();
    if (!size) return;
    va = fb_pool_alloc(size, 0, FB_POOL_HIGH, FB_POOL_ALIGN, FB_POOL_PROT);
    if (!va) return;
    g_aa1x_va = va;
    rs_header(g_aa1x_surf, va);
}

/* the resolve surface back to the pool (before a switch; S first) */
void resolve_free(void)
{
    u32 va;
    aa1x_free();
    va = g_resolve_va;
    if (!va) return;
    g_resolve_va = 0;
    g_resolve_surf[1] = 0;
    fb_pool_free(va);
}

/* The AA -> 1x copy on a screen bind (the stub passes pp MultiSampleType, the logical W / H: 480W copies only the logical region, 2.25x less
 * work). One gpu_own.c region: D3D's AA-copy protocol mid-frame. The sun pass writes its geometry occlusion mask into back-buffer ALPHA and
 * 0x719B0 reads it back through the screen texture, so ALPHA is copied too (D3D's copy sets ALPHAOP = DISABLE: RGB only). */
void msaa_resolve(u32 ms, u32 w, u32 h)
{
    s32 sx = (s32)((ms >> 4) & 0xFu), sy = (s32)(ms & 0xFu), rect[4];
    u32 old, q, e, i;
    float *f;
    rect[0] = rect[1] = 0; rect[2] = (s32)w; rect[3] = (s32)h;
    gown_begin(GOR_RESOLVE);
    gpu_vs_keep(&g_vsk);
    RS_STATE_SAVE(g_resolve_state);
    RS_AACOPY_SETUP(g_resolve_state, g_resolve_surf, GC_DEV + STK_DEV_BACKBUF, RS_FILTER);
    old = GC_TSS[RS_TSS_ALPHAARG1];               /* restored below (not in D3D's save list) */
    GC_SETTSS(0, RS_TSS_ALPHAARG1, RS_TA_TEXTURE);
    GC_SETTSS(0, RS_TSS_ALPHAOP, RS_TOP_SELECTARG1);   /* (ALPHAOP is in the save list) */
    RS_FLUSH();                                   /* setup already flushed once; re-emit the combiner */
    q = RS_STARTPUSH(GC_DEV);
    e = RS_AA_QUAD(q, (u32)sx, (u32)sy, rect);
    if (g_res_cur == RS_DYN_MODE && e == q + RS_QUAD_DWORDS * 4u) {     /* dynamic res only: u -= 0.65 sx, v -= 0.65 sy */
        f = (float *)q;
        for (i = RS_QUAD_UV0; i < RS_QUAD_UV0 + 12u; i += 4u) {
            f[i + 2] -= (float)sx * RS_UV_OFF;
            f[i + 3] -= (float)sy * RS_UV_OFF;
        }
    }
    GC_D(STK_DEV_PUT) = e;
    RS_STATE_RESTORE(g_resolve_state);
    GC_SETTSS(0, RS_TSS_ALPHAARG1, old);
    gpu_vs_fix(&g_vsk);                           /* Halo's shader / cache / hw 0-1 (mid object pass, camo) */
    gown_end(GOR_RESOLVE, GO_COPY | GO_KEEPRT);   /* (stage 0 / combiners re-armed for Halo's next draw) */
    g_resolve_count++;
    g_resolve_frame_n++;
    g_resolve_push = GC_D(STK_DEV_PUT);
}

/* end of hy_upscale (state restored): the render target and Halo's screen target = S for the HUD */
void aa1x_begin(void)
{
    volatile u32 *const bb = (volatile u32 *)STK_SCREEN_BB;
    g_aa1x_halo_bb = *bb;
    *bb = (u32)g_aa1x_surf;
    gown_begin(GOR_HYRT);                         /* render-target hand-over (D3D's SetRenderTarget only) */
    GC_SETRT((u32)g_aa1x_surf, GC_DEV + STK_DEV_BACKBUF_Z);
    gown_end(GOR_HYRT, 0);
    g_aa1x_on = 1;
    g_aa1x_count++;
}

/* present_hook before D3D_PRESENT (the stub tests g_aa1x_on): targets back; Present copies from S (aa1x_setup_hook) */
void aa1x_present(void)
{
    g_aa1x_on = 0;
    *(volatile u32 *)STK_SCREEN_BB = g_aa1x_halo_bb;
    gown_begin(GOR_HYRT);
    GC_SETRT(GC_DEV + STK_DEV_BACKBUF, GC_DEV + STK_DEV_BACKBUF_Z);
    gown_end(GOR_HYRT, 0);
    g_aa1x_pres = 1;
}

/* CALL 0x184D80 @0x18544C (Present_aa: setup(state, dst front, src AA bb, filter)), a direct stdcall target (11_patch_table, D-arch-121).
 * While S is the source: src = S, 1:1 linear (no AA / quincunx filter). Present uses no eax / ecx / edx after the call (0x185451 pushes
 * esi for StartPush; edx and ecx are reloaded from the stack), and C keeps ebx / esi / edi / ebp. */
void GC_STD aa1x_setup_hook(u32 *state, const u32 *dst, u32 src, u32 filter)
{
    FR_SCOPE(aa1x_setup_hook);
    if (g_aa1x_pres) { src = (u32)g_aa1x_surf; filter = RS_FILTER; }
    RS_AACOPY_SETUP(state, dst, src, filter);
}

/* 1080I tiling (always on): InitFB skips SetTile when the width is 1920 (cmp esi, 0x780; jz at 0x188BA8 colour, 0x188C6A depth) -> both
 * become NOPs. Called every res_switch (idempotent); CR0.WP off around the stores, as crash_rel.c rc_patch. */
void tile1080_apply(void)
{
    __asm__ volatile("pushfl; cli; movl %%cr0, %%edx; movl %%edx, %%ecx; andl $0xFFFEFFFF, %%ecx; movl %%ecx, %%cr0\n\t"
                     "movw $0x9090, %c0; movw $0x9090, %c1\n\t"
                     "movl %%edx, %%cr0; popfl"
                     :: "i"(STK_INITFB_COLOR_TILE), "i"(STK_INITFB_DEPTH_TILE) : "ecx", "edx", "memory", "cc");
}

/* ---- flare visibility (was the visibility hook of 34_msaa_resolve.asm; #404, A2b of #55) ----
 * Halo's flare update 0x60460 calls get_visibility_result at 0x604DA with ESI = test id and EAX = the expected pixel count of the test; stock SPINS
 * until the GPU wrote the report. The hook (patch table 11) replaces it by one non-blocking status check with a 1-frame cache for the common ids
 * (Halo supports 1024, the cache holds VIS_MAXID: a rarer id reads dark when late, with no extra cache and NEVER the stock spin). A late report is
 * collected by vis_poll (40_gpu_timing.asm gm_bsp1e) before the next re-issue. Each report is read once, regardless of AQ. With MSAA the GPU counts
 * samples, so the ratio passed * 255 / expected saturates and the sun never fades behind geometry: the count is divided by the sample count g_vis_div
 * (set per mode, 32_res_switch.asm). The asm stub (34) keeps ESI / EAX as arguments; the flare update uses only EAX of the result (ECX / EDX are free). */
#define VIS_MAXID 128u                        /* ids with a cache: the common ones */
#define VIS_WORDS (VIS_MAXID / 32u)
#define VIS_WAIT_MAX 200000000u               /* no single wait above ~0.14 s (loads, hitches) enters the average */
#define VIS_STATUS ((u32 (GC_STD *)(u32, u32 *, u32 *))STK_D3D_GETVIS)

static u32 vis_cnt, vis_ts[2];                /* the status call's out values (count; 64-bit timestamp) */
static u32 vis_cache[VIS_MAXID];              /* the last completed count of an id */
static u32 vis_pend[VIS_WORDS];               /* bitmap: the id's report was late, a vis_poll still collects it */
u32 g_vis_late, g_vis_late_l;                 /* late reads this period / last period (gres_vis_latch, once a frame from occ_present; the stats page) */
void gres_vis_latch(void) { g_vis_late_l = g_vis_late; g_vis_late = 0; }   /* (general registers only) */
u32 g_vis_force;                              /* ini vis_div=N overrides it (0 = auto; nothing writes it now: owner question on #404) */
u32 g_vis_dbg_exp, g_vis_dbg_raw;             /* the biggest test of the period (= the sun): expected / raw count (cleared by the stats page; not shown) */

static u32 vis_get(u32 id)
{
    u32 r = VIS_STATUS(id, &vis_cnt, vis_ts);
    if (!r) {
        if (id < VIS_MAXID) { vis_cache[id] = vis_cnt; vis_pend[id >> 5] &= ~(1u << (id & 31u)); }
        return vis_cnt;
    }
    g_vis_late++;
    if (id >= VIS_MAXID) return 0;            /* uncached ids: dim the flare if the GPU is late */
    vis_pend[id >> 5] |= 1u << (id & 31u);
    return vis_cache[id];
}

/* the hook at 0x604DA (the asm stub passes ESI = id, EAX = expected, &g_wait_run). Returns the visible count, divided by the sample count. The read is metered
 * as a wait (FLARE_WAIT, g_wait_all, g_wait_run: phase CPU does not count it); in the dev flavours the dev scopes inside it are taken out. */
u32 vis_result(u32 id, u32 expected, u32 *wait_run)
{
    u32 raw, t = pf_now(), div;
#if defined(TELEM) || defined(PLAYTEST)
    u32 d0 = dev_total;
#endif
    FR_SCOPE(vis_result);
    raw = vis_get(id);
    t = pf_now() - t;
#if defined(TELEM) || defined(PLAYTEST)
    d0 = dev_total - d0;
    t = t > d0 ? t - d0 : 0u;
#endif
    if (t <= VIS_WAIT_MAX) { pf_ps[PQ_FLARE_WAIT] += t; *wait_run += t; *pf_wait += t; }
    if (expected >= g_vis_dbg_exp) { g_vis_dbg_exp = expected; g_vis_dbg_raw = raw; }
    div = g_vis_force ? g_vis_force : g_vis_div;
    return div > 1u ? raw / div : raw;
}

/* gm_bsp1e (before the culler): collect the late reports of the previous frame (the stub keeps every register) */
void vis_poll(void)
{
    u32 w, m, id;
    FR_SCOPE(vis_poll);
    for (w = 0; w < VIS_WORDS; w++)
        for (m = vis_pend[w]; m; m &= m - 1u) {
            id = (w << 5) + (u32)__builtin_ctz(m);
            if (VIS_STATUS(id, &vis_cnt, vis_ts)) continue;
            vis_cache[id] = vis_cnt;
            vis_pend[w] &= ~(m & (0u - m));
        }
}

#pragma GCC pop_options
