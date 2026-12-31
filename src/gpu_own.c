/* gpu_own.c - : D3D ownership layer (#included by occ.c after gpu_push.c, every flavour). Design:
 * docs/modules/gpu.md (inventory, the XDK D3D shadow / dirty RE, rules, CHECK mode).
 *
 * Halo's XDK D3D keeps a CPU-side shadow of the NV2A state and only sends deltas; anything the GPU executes that D3D did not
 * write in order (a raw method, a JUMP replay that returns to the wrong place, a report inside a draw) leaves the GPU in a state
 * D3D does not know, and the next ordinary method can take a PGRAPH ERROR (D3D's DPC int3 at 0x18A760).
 *
 * API (cdecl; general-regs-only: callable from asm without occ_xsave):
 *   gown_begin(region)            a mod GPU region starts (GOR_*): saves D3D's Put and viewport; CHECK: nesting / inside-a-draw
 *   gown_end(region, classes)     it ends: re-arms D3D for exactly the GO_* classes the region touched (safe superset):
 *                                   GO_DEFER  dev+8 |= GO_DIRTY_ALL (every deferred class re-sent at D3D's next flush 0x187330)
 *                                   GO_SURF   SetRenderTarget(dev+0x40C, dev+0x410) (no early-out: re-derives the whole surface
 *                                             class from the descriptors) + SetViewport(the viewport saved at begin)
 *                                   GO_RS / GO_REPORT / GO_PB: nothing to re-send (gpu_ctx_restore / no D3D shadow)
 *   gown_bump(mask)               state generations (GOG_*): the mode switch (SURF / AA / RES) and the capture code (CAP);
 *                                   SURF / AA / RES flush the push-buffer index cache (occ_pbj.c pbj_gen_flush: no replay
 *                                   across a surface / mode change)
 *   u32 gown_report(slot)         the report entry for a raw GET_REPORT (D3D 0x181080), or 0 = do not push: never while D3D is
 *                                   inside a draw (dev+0xC 0x800: a GET_REPORT inside BEGIN / END is illegal on the NV2A)
 *   u32 gown_rawok              the same rule for raw report words without an entry (zpass enable / CLEAR_REPORT_VALUE)
 *   u32 gown_idle(region)       NO_OPERATION + WAIT_FOR_IDLE as its own region (or inside the open one); 1 = pushed
 *   u32 gown_stamp(slot, region)  a timestamp report (gown_report's entry + its GET_REPORT, type 1) as its own region (GOR_MARK:
 *                                   49_gpu_markers.asm gpu_mark; GOR_SPAN: gpu_span.c), or inside the open region when one is
 *                                   open (a span inside SEAM / SC_POST / PASS: regions never nest); 0 = not issued, else the entry
 *   asm: GOWN_B region / GOWN_E region, classes (00_header.asm macros -> gown_ab / gown_ae, every register and flag kept)
 *   s32 gown_clamp_rects(rc, n)   mod Clear rects (x0, y0, x1, y1) clamped to colour / zeta intersection; empty ones
 *                                   dropped; returns the new count
 *   gown_clear(n, rects, mask, color, z, stencil)  stdcall replacement for retail Clear; all issuers share the clamp (131e)
 *   u32 gown_clr_hook(color)      41_clear.asm clr_hook (window begin, target 0): 0x03 = colour clear owed to clr_fix, 0xF3 = stock
 *   u32 gown_clrfix(void)         41_clear.asm clr_fix: the owed colour clear over the culler's tiles as one region (1 = a Clear was issued)
 *   gown_res_begin / gown_res_end(did_reset)   32_res_switch.asm res_switch (GPU idle at begin, both paths); begin unbinds
 *                                   every texture stage (gown_unbind: the switch frees what they may point at; telem census)
 * CHECK mode (TELEM builds (dev); poke gown_chk: 1 = rules + region scan, 2 = + a frame scan every Present):
 *   counters gown_ck[GOK_*], first violation gown_first[8] = { kind, region, method, value, expected, address, frame, total },
 *   region ring gown_ring[32][4] = { region, put0, put1, frame }, PGRAPH error snapshot gown_dpc[24] (gown_dpc_hook, from the
 *   entry of D3D's PGRAPH error path 0x18A630), plus latest fatal candidate gown_fatal[24] and its ring.
 *   tl_freport prints both samples independently; the printed history belongs to the fatal candidate when present. */
#define GOR_RES      1u                   /* regions */
#pragma GCC push_options
#pragma GCC optimize("Os")

#define GOR_CLRFIX   2u
#define GOR_BURST    3u
#define GOR_SEAM     4u
#define GOR_MARK     5u
#define GOR_SPAN     6u
#define GOR_PBJ      7u
#define GOR_T0D      8u
#define GOR_PASS     10u
#define GOR_FRAME    15u                  /* the frame scan (attribution: D3D / Halo) */
#define GOR_RESOLVE  16u                  /* 34_msaa_resolve.asm msaa_resolve (D3D's AA-copy protocol mid-frame) */
#define GOR_HYUP     17u                  /* gpu_hybrid.c hy_upscale (passes 1 + 2) */
#define GOR_HYRT     19u                  /* render-target hand-backs: hy_rtt_end, aa1x_begin, aa1x_present */
#define GOR_SCPOST   20u                  /* reserved (#1093 Phase 2: was seam_ctr.c sc_post; do not renumber) */
#define GOR_SHOT     21u                  /* 60_debug_tools.asm shot_gpu_copy */
#define GOR_SKY      22u                  /* 46_sky.asm sky_probe (Halo's flare state + D3D quads + visibility tests) */
#define GOR_HYB      24u                  /* (TELEM, occ_hyb.c): culler hybrid depth pass (head / slot bracket) and the D-STALL bind */
#define GOR_EASKIN   23u                  /* (TELEM, ea_skin.c): edge AA on / off + the blend / alpha test re-send around a wrapped part draw */
#include "hal/gown_ids.h"                 /* GOR_SCIS 25 (hal/scis), class GO_SCIS 0x400 (one definition for both layers) */
#define GOR_FLR      27u                  /* #1213 (src/flare.c): batched NV2A lens-flare visibility queries */
#define GOR_MASK     0xFFFFu              /* gown_ring[][0] = region | classes << 16 */
#define GO_SURF      0x01u                /* state classes (re-armed at gown_end: GO_SURF, GO_DEFER; the rest name what the region */
#define GO_DEFER     0x02u                /* touched and who re-sends it: gpu_ctx_restore / D3D's own restore 0x184FE0 / nothing */
#define GO_RS        0x04u                /* to re-send: no shadow) */
#define GO_REPORT    0x08u
#define GO_PB        0x10u
#define GO_PS        0x20u
#define GO_VS        0x40u
#define GO_TEX       0x80u
#define GO_KEEPRT    0x100u               /* CHECK: the region hands back the render target it found (dev+0x40C / 0x410), GOK_RT */
#ifdef TELEM
#define GO_HOLD      0x200u               /* CHECK: the region pauses (another region runs inside its bracket) and begins again with the
                                           * same id in this frame: the resumed one keeps the RT / Z this one found (GO_KEEPRT is judged
                                           * against the bracket's start, not against the inner region's target). 0 in release */
#else
#define GO_HOLD      0u
#endif
#define GO_DIRTY_ALL 0x47Fu               /* dev+8: 0x1 0x2 0x4 0x8 0x10 0x20 0x40 0x400 (D3D_FlushDirtyState 0x187330) */
#define GOG_SURF     0u                   /* generations */
#define GOG_AA       1u
#define GOG_RES      2u
#define GOG_CAP      3u
#define GOG_N        4u
#define GOK_NEST     0u                   /* CHECK counters */
#define GOK_INDRAW   1u                   /* a region began while D3D was inside a draw */
#define GOK_INBEGIN  2u                   /* report / clear / surface / semaphore method inside an open BEGIN */
#define GOK_BEGIN    3u                   /* BEGIN while open, END while closed, or a region left a BEGIN open */
#define GOK_JUMP     4u                   /* JUMP / CALL / RETURN that is not D3D's wrap or a div_hook replay */
#define GOK_REPORT   5u                   /* GET_REPORT outside D3D's report pages / misaligned / not type 1 */
#define GOK_CLEAR    6u                   /* CLEAR_SURFACE with a rect outside the surface clip */
#define GOK_SURF     7u                   /* a region left COLOR / ZETA offset or pitch other than D3D's descriptors */
#define GOK_PBJRACE  8u                   /* index-cache copy re-patched while the GPU was inside it */
#define GOK_REFUSED  9u                   /* gown_report refused (inside a draw) */
#define GOK_SCANS    10u
#define GOK_WORDS    11u
#define GOK_TRUNC    12u                  /* a scan stopped early (bad pointer / word cap) */
#define GOK_FRAMES   13u
#define GOK_TEX      14u                  /* a texture stage still bound after the mode switch's unbind, or bound to a
                                           * frame buffer the last reset freed (CHECK, at region begin) */
#define GOK_RT       15u                  /* a GO_KEEPRT region left another render target / depth than it found */
#define GOK_REPLAY   16u                  /* (a): a replayed index-cache copy (CHECK scans follow every replay JUMP): JUMPed to
                                           * outside an open BEGIN (x 0), a word that is not ARRAY_ELEMENT16 / 32 index data (x 1, value =
                                           * the word), or its end JUMP returns neither to the word after the replay JUMP nor to a later
                                           * use of the same copy (x 2, value = the return target, expected = the resume address) */
#define GOK_REPLAYS  17u                  /* replays followed by the scans (coverage of the check, not a violation) */
#define GOK_MTHD     18u                  /* (TELEM, #1493) NV097 method value outside its hardware domain: x 0 enum / boolean, 1 CLEAR_SURFACE mask, 2 inverted clear rect, 3 ZETA offset >= 64 MiB under a Z / stencil clear */
#define GOK_N        24u
#define GO_SETRT     GC_SETRT             /* aliases for the unity files occ.c includes after this one: they call
                                           * SetRenderTarget / SetViewport by these names (task-113 removed the
                                           * duplicate address defines and broke their link); gpu_ctx.c, included
                                           * before this file, holds the one definition of each address */
#define GO_SETVP     GC_SETVIEWPORT
#define GO_CLEAR     ((void (GC_STD *)(u32, const s32 *, u32, u32, u32, u32))0x1830A0)
#define GO_VISENT    ((u32 (GC_STD *)(u32))0x181080)
#define GO_GR        __attribute__((target("general-regs-only")))

/* GCC pads every array of 32 B or more to 32 B on x86 unless an alignment is stated (as ui_opts.c): the arrays below ask for
 * their element alignment only; none of them is touched by an aligned SSE load or store. */
u32 gown_gen[GOG_N] __attribute__((aligned(4))), gown_gen_all;        /* state generations (readers compare gown_gen_all) */
u32 gown_cur, gown_put0, gown_vp[6] __attribute__((aligned(4)));      /* the open region */
u32 gown_ck[GOK_N] __attribute__((aligned(4)));                       /* rule counters (GOK_REFUSED / GOK_NEST / GOK_INDRAW in every flavour) */
u32 gown_clrfix_n;
#ifdef TELEM
u32 gown_chk;                             /* (CHECK mode, below) */
#endif

#ifdef TELEM
GO_GR static void gown_ckf(u32 kind, u32 region, u32 m, u32 v, u32 x, u32 a);
#else
#define gown_ckf(kind, region, m, v, x, a) ((void)0)
#endif
#ifdef TELEM
GO_GR static void gown_begin_chk(u32 region);
#endif

GO_GR void gown_bump(u32 mask)
{
    u32 k;
    for (k = 0; k < GOG_N; k++) if (mask >> k & 1u) { gown_gen[k]++; gown_gen_all++; }
    if (mask & (1u << GOG_SURF | 1u << GOG_AA | 1u << GOG_RES)) pbj_gen_flush();
}

GO_GR void gown_begin(u32 region)
{
    u32 i;
    if (gown_cur) { gown_ck[GOK_NEST]++; gown_ckf(GOK_NEST, region, gown_cur, 0, 0, GC_D(0)); }
    if (GC_D(0xC) & 0x800u) { gown_ck[GOK_INDRAW]++; gown_ckf(GOK_INDRAW, region, 0, GC_D(0xC), 0, GC_D(0)); }
    gown_cur = region; gown_put0 = GC_D(0);
    for (i = 0; i < 6u; i++) gown_vp[i] = GC_D(0xB00 + 4u * i);
#ifdef TELEM
    gown_begin_chk(region);
#endif
}

#ifdef TELEM
GO_GR static void gown_region_done(u32 region, u32 cls, u32 put0, u32 put1);
#endif
GO_GR void gown_end(u32 region, u32 cls)
{
#ifdef TELEM
    u32 p0 = gown_put0;
#endif
    if (cls & GO_SURF && GC_D(0x40C)) {
        GC_SETRT(GC_D(0x40C), GC_D(0x410));
        if (gown_vp[2] && gown_vp[3]) GC_SETVIEWPORT(gown_vp);
    }
    if (cls & GO_DEFER) GC_D(8) |= GO_DIRTY_ALL;
    gown_cur = 0;
#ifdef TELEM
    gown_region_done(region, cls, p0, GC_D(0));
#else
    (void)region;
#endif
}

/* a report entry (gown_report / gown_stamp) the GPU has written: status != -1 (shared by cv0.c and occ_hyb.c) */
static inline u32 gown_landed(u32 e) { return e && ((volatile const u32 *)e)[3] != 0xFFFFFFFFu; }

/* rule R1 for every raw report / zpass word (also the zpass enable / CLEAR_REPORT_VALUE of seam.c's telem probes) */
GO_GR u32 gown_rawok(void)
{
    if (GC_D(0xC) & 0x800u) { gown_ck[GOK_REFUSED]++; return 0; }
    return 1;
}
GO_GR u32 gown_report(u32 slot)
{
    if (!gown_rawok()) return 0;                                      /* before arming: a refused entry is never left at -1 */
    return GO_VISENT(slot);
}
#ifdef TELEM
/* task 215 (review t215 F1, knob shb_f1 2): NO_OPERATION + WAIT_FOR_IDLE (the nxdk_pgraph_tests pattern after redirecting colour) as
 * its own region, or inside the open one (as gown_stamp); R1 by gown_rawok (never inside a draw); no report entry: nothing is read
 * back. -> 1 = pushed */
GO_GR u32 gown_idle(u32 region)
{
    u32 own, ok = 0;
    if (!gown_rawok()) return 0;
    own = !gown_cur;
    if (own) gown_begin(region);
    if (push_begin(4)) { PUSH_HDR(0x0100u, 1); PUSH_EMIT(0); PUSH_HDR(0x0110u, 1); PUSH_EMIT(0); ok = (u32)push_end(); }
    if (own) gown_end(region, GO_PB);
    return ok;
}
#endif
GO_GR u32 gown_stamp(u32 slot, u32 region)
{
    u32 e, own, w;
    if (!gown_rawok()) return 0;
    own = !gown_cur;
    if (own) gown_begin(region);
    if ((e = GO_VISENT(slot))) { w = (e & 0x2FFFFFFu) | 0x1000000u; if (!push_packet(0x17D0u, &w, 1)) e = 0; }
    if (own) gown_end(region, GO_REPORT);
    return e;
}

/* Clear clips to the viewport, NOT to zeta (1830A0). Intersect the logical colour size with both physical
 * attachments, undoing Clear's scale (dev+500/504) AND Kelvin AA expansion. Fail closed during an incomplete handoff:
 * no depth, unsupported depth layout / format, bad pitch or unknown scale. No new surface binding or shadow writes. */
GO_GR static void gown_rt_size(u32 *w, u32 *h)
{
    u32 rt = GC_D(0x40C), z = GC_D(0x410), s, f, k, i, dim[2], lim[2] = { 65536u, 65536u };
    *w = *h = 0;
    if (!rt || !z) return;
    s = *(const u32 *)(z + 0x10u); f = *(const u32 *)(z + 0xCu) >> 8 & 0xFFu;
    /* Linear D24S8 / F24S8 / D16 / F16 only; Size's pitch must hold a whole row. */
    if (!s || f - 0x2Eu > 3u || !*(const u32 *)(z + 4u) ||
        ((s & 0xFFFu) + 1u) * (f < 0x30u ? 4u : 2u) > ((s >> 24) + 1u) * 64u) return;
    for (k = 0; k < 3u; k++) {
        u32 at = k == 2u ? z : rt;
        if (!k && rt == GC_DEV + 0x2150u) at = GC_DEV + 0x2168u; /* SetViewport's logical front buffer */
        s = *(const u32 *)(at + 0x10u); f = *(const u32 *)(at + 0xCu);
        if (s) { dim[0] = (s & 0xFFFu) + 1u; dim[1] = (s >> 12 & 0xFFFu) + 1u; }
        else { dim[0] = 1u << (f >> 20 & 0xFu); dim[1] = 1u << (f >> 24 & 0xFu); }
        for (i = 0; i < 2u; i++) {
            if (k) {
                u32 scale = GC_D(0x500 + 4u * i);
                s32 shift;
                /* Exact power-of-two D3D scales 0.5, 1, 2, 4; integer math keeps this helper general-regs-only. */
                if (scale < 0x3F000000u || scale > 0x40800000u || (scale & 0x7FFFFFu)) return;
                shift = (s32)(scale >> 23) - 127;
                if (rt == GC_DEV + 0x2150u && (*(volatile u32 *)0x18F598u & 0x1000u) &&
                    (!i || (*(volatile u32 *)0x18F598u & 0xFu) > 1u)) shift++;
                dim[i] = shift < 0 ? dim[i] << -shift : dim[i] >> shift;
            }
            if (dim[i] < lim[i]) lim[i] = dim[i];
        }
    }
    *w = lim[0]; *h = lim[1];
}

GO_GR s32 gown_clamp_rects(s32 *rc, s32 n)
{
    u32 w, h; s32 i, k = 0;
    gown_rt_size(&w, &h);
    if (!w || !h) return 0;
    for (i = 0; i < n; i++) {
        s32 x0 = rc[4 * i], y0 = rc[4 * i + 1], x1 = rc[4 * i + 2], y1 = rc[4 * i + 3];
        if (x0 < 0) x0 = 0;
        if (y0 < 0) y0 = 0;
        if (x1 > (s32)w) x1 = (s32)w;
        if (y1 > (s32)h) y1 = (s32)h;
        if (x1 <= x0 || y1 <= y0) continue;
        rc[4 * k] = x0; rc[4 * k + 1] = y0; rc[4 * k + 2] = x1; rc[4 * k + 3] = y1; k++;
    }
    return k;
}

/* the retail Clear entry is redirected here, including Halo clears reached by caves.
 * Keep its stdcall ABI and caller's rectangles; reuse 131d's attachment/AA bounds. No Z means there
 * is no zeta limit to intersect. With Z, unknown bindings fail closed just like clr_fix. The retail
 * body still clips each rectangle to the viewport and converts to inclusive GPU coordinates. */
__attribute__((naked)) static void GC_STD gown_clear_real(u32 n, const s32 *rc, u32 mask, u32 color, u32 z, u32 st)
{
    __asm__("sub $0x38, %esp; push %ebx; push %ebp; mov $0x1830A5, %eax; jmp *%eax");
}
GO_GR __attribute__((optimize("Os"))) void GC_STD gown_clear(u32 n, const s32 *rects, u32 mask, u32 color, u32 z, u32 st)
{
    s32 rc[4]; u32 i = 0, k;
    if (!GC_D(0x40C)) return;
    if (!GC_D(0x410)) { gown_clear_real(n, rects, mask, color, z, st); return; }
    do {
        for (k = 0; k < 4u; k++) rc[k] = n ? rects[4u * i + k] : (k < 2u ? 0 : 65536);
        if (gown_clamp_rects(rc, 1)) gown_clear_real(1, rc, mask, color, z, st);
    } while (++i < n);
}

/* The colour clear of a window's main target (D-arch-157, D-arch-167, #592, #1386): decided here, in one place.
 * gown_clr_hook (41_clear.asm clr_hook: target 0, inside window begin) drops the colour clear (0xF3 -> 0x03, Z + stencil stay) only
 * when the culler can actually run (no Bink video [0x2E3198], non-UI map STK_MAP_TYPE != 2, g_occ_on != 0, non-mirror window
 * STK_CAM_MIRROR == 0). On ui.map / Bink / culler-off / mirror windows there is no culler occlusion win, so stock hardware 0xF3 stays
 * (0.00 ms NV2A fast tile-tag clear, gown_clr_pend = 0) and triple-buffered BB(N-3) never holds stale blocks on frames that skip gm_sky.
 * When deferred, gown_clrfix clears the culler's open tiles (occ_clear_tiles, #516: 0 none open, n exact tile-run rects, -1 full clear). */
/* GOWN_CLR_BEGIN (tools/hosttest/h1386_ui_flash_test.go compiles this block as is) */
static inline u32 gown_clr_should_defer(u32 bink_handle, u32 map_type, u32 occ_on, u32 cam_mirror)
{
    return (u32)(bink_handle == 0u) & (u32)(map_type != 2u) & (u32)(occ_on != 0u) & (u32)(cam_mirror == 0u);
}
/* GOWN_CLR_END */
u32 gown_clr_pend;                                               /* set while a colour clear is owed to this window (clr_fix reads it) */
u32 gown_clr_farz_pend;                                          /* #1406: deferred from gm_sky_wrap to post-opaque late_sky_draw */
u32 gown_clr_color;
#ifdef TELEM
u32 g_clr_mode = 3u;                                             /* #1406 A/B: 0=pre-opaque Clear, 1=post-opaque tile far-Z, 2=oversized far-Z tri, 3=analytical sky-enclosure skip + far-Z fallback */
#else
#define g_clr_mode 3u
#endif
extern u8 g_late_sky_drawn;
extern u8 g_sky_enclosed;
GO_GR u32 gown_clr_hook(u32 color)
{
    u32 defer = gown_clr_should_defer(*(volatile const u32 *)0x2E3198u,
                                      (u32)*(volatile const u16 *)STK_MAP_TYPE,
                                      (u32)g_occ_on,
                                      (u32)*(volatile const u8 *)STK_CAM_MIRROR);
    gown_clr_color = color;
    gown_clr_pend = defer;
    gown_clr_farz_pend = 0u;
    return 0xF3u - (defer * 0xF0u);
}
static s32 gown_rc[16 * 4] __attribute__((aligned(4)));
static s32 gown_clr_collect_rects(s32 *rc, u32 use_tiles)
{
    s32 n = -1;
    if (use_tiles && occ_valid) {
        const s32 *tc;                                           /* the window's cached tiles (occ_clear_tiles): copied, the clamp edits */
        n = occ_clear_tiles(&tc);
        if (n > 0) __builtin_memcpy(rc, tc, (u32)n * 16u);
    }
    if (n < 0) {
        /* A D3D full clear means the viewport, which can still exceed the current depth attachment. */
        rc[0] = rc[1] = 0; rc[2] = rc[3] = 65536; n = 1;
    }
    return gown_clamp_rects(rc, n);
}
u32 gown_clrfix(void)
{
    s32 n;
    if (!gown_clr_pend) return 0;
    gown_clr_pend = 0;
    /* #1406: defer color clear past opaque OBJ+BSP1 whenever no early skybox ran
     * (either indoor !sky_on, or outdoor skybox was deferred to late_sky_draw).
     * When g_clr_mode == 3 and the active skybox is analytically proven 4-pi enclosed,
     * skip the color clear completely (0.00 ms GPU). */
    if (g_clr_mode != 0u && (!*(volatile const u8 *)0x2FEDC9u || g_late_sky_drawn != 0u)) {
        if (g_clr_mode == 3u && g_late_sky_drawn != 0u && g_sky_enclosed != 0u) return 0;
        gown_clr_farz_pend = 1u;
        return 0;
    }
    n = gown_clr_collect_rects(gown_rc, 1u);
    if (!n) return 0;
    gown_begin(GOR_CLRFIX);
    if (GC_D(0x40C)) gown_clear_real((u32)n, gown_rc, 0xF0u, gown_clr_color, 0x3F800000u, 0);   /* the rects are clamped above: one retail Clear for all of them (gown_clear would issue one per rect with a depth buffer) */
    gown_end(GOR_CLRFIX, GO_KEEPRT);
    gown_clrfix_n++;
    return 1;
}

#ifdef DETCTR
/* after the CPU culler + tiled clr_fix, BEFORE sky/scene. Never consult
 * occ_sky_rects here: a colour-only full-target Clear cannot change occlusion
 * depth, CPU tiles, GPU visibility queries, or which sky tiles will be drawn. */
u32 b42_magenta;
void b42_clear(void)
{
    if (!b42_magenta) return;
    gown_begin(GOR_CLRFIX);
    GO_CLEAR(0, 0, 0xF0u, 0xFFFF00FFu, 0x3F800000u, 0);
    gown_end(GOR_CLRFIX, GO_KEEPRT);
}
#endif

/* res_switch (32_res_switch.asm): begin after the GPU-idle wait; end after the Halo side is applied. A reset changed the frame
 * buffers (SURF, AA when the MS type changed): D3D re-arms every deferred class and re-sends the surface class once more */
static u32 gown_res_ms;
u32 gown_unbound;                         /* texture stages the mode switch unbound (every flavour) */
#ifdef TELEM
u32 gown_tcen[4] __attribute__((aligned(4))), gown_tlast[4] __attribute__((aligned(4)));          /* census of what the switch found bound: none / Halo render-target texture / frame-buffer
                                           * memory / other (bitmap); the last switch's 4 stage pointers */
u32 gown_fbold[4] __attribute__((aligned(4)));                        /* the frame buffers' Data before the last reset (CHECK: GOK_TEX) */
static const u32 gown_halo_rt[9] __attribute__((aligned(4))) = { 0x2E359Cu, 0x2E35A0u, 0x2E35ACu, 0x2E35BCu, 0x2E35C4u, 0x2E35CCu, 0x2E35D4u, 0x2E35DCu, 0x2E35F0u };
static const u16 gown_fbo[4] = { 0x2150u, 0x2168u, 0x2180u, 0x219Cu };
GO_GR static u32 gown_tkind(u32 t)
{
    u32 k, d;
    if (!t) return 0;
    for (k = 0; k < 9u; k++) if (t == *(volatile const u32 *)gown_halo_rt[k]) return 1u;
    d = *(volatile const u32 *)(t + 4u) & 0x0FFFFFFFu;
    for (k = 0; k < 4u; k++) if (d && d == (GC_D(gown_fbo[k] + 4u) & 0x0FFFFFFFu)) return 2u;
    return 3u;
}
#endif
/* the switch (GPU idle) frees / re-makes the frame buffers, Halo's quarter texture and the mod's per-mode surfaces: a stage still
 * holding one would be re-sent from freed memory by the deferred re-arm (dev+8 |= 0x47F) at the next draw. Unbind every bound
 * stage through D3D (shadow + internal references kept right), as Halo's own render_windows epilogue 0x5DD10 does every frame
 * (SetTexture(s, NULL) x 4): stock never relies on a binding surviving into the next frame. */
GO_GR static void gown_unbind(void)
{
    u32 s, t;
    for (s = 0; s < 4u; s++) {
        t = GC_D(0xBA0 + 4u * s);
#ifdef TELEM
        gown_tlast[s] = t; gown_tcen[gown_tkind(t)]++;
#endif
        if (t) { GC_SETTEXTURE(s, 0); gown_unbound++; }
    }
}
GO_GR void gown_res_begin(void)
{
    gown_res_ms = *(volatile u32 *)0x18F598u;
    gown_begin(GOR_RES);
    gown_vp[2] = 0;                       /* the new mode keeps SetRenderTarget's full-surface viewport (Halo sets its own) */
#ifdef TELEM
    { u32 k; for (k = 0; k < 4u; k++) gown_fbold[k] = GC_D(gown_fbo[k] + 4u) & 0x0FFFFFFFu; }
#endif
    gown_unbind();
}
GO_GR void gown_res_end(u32 did_reset)
{
    u32 m = 1u << GOG_RES;
    if (gown_cur != GOR_RES) gown_res_begin();                       /* (safety: the Halo-side-only path begins in res_switch .halo) */
    if (did_reset) m |= 1u << GOG_SURF;
#ifdef TELEM
    if (gown_chk) { u32 k; for (k = 0; k < 4u; k++) if (GC_D(0xBA0 + 4u * k)) gown_ckf(GOK_TEX, GOR_RES, k, GC_D(0xBA0 + 4u * k), 0, GC_D(0)); }
#endif
    if (*(volatile u32 *)0x18F598u != gown_res_ms) m |= 1u << GOG_AA;
    gown_bump(m);
    gown_end(GOR_RES, GO_DEFER | (did_reset ? GO_SURF : 0u));
}

#ifdef TELEM
/* ---------------------------------------------------------------- CHECK mode (dev) ----------------------- */
/* gown_chk (declared above) - poke: 0 off, 1 rules + region scan, 2 + frame scan */
u32 gown_first[8] __attribute__((aligned(4)));                        /* kind, region, method, value, expected, address, frame, total violations */
u32 gown_ring[32][4] __attribute__((aligned(4))), gown_ri;            /* region, put0, put1, frame */
u32 gown_dpc[24] __attribute__((aligned(4)));                         /* first ERROR / NOTIFY, plus total event count */
u32 gown_fatal[24] __attribute__((aligned(4))), gown_fatal_ring[32][4] __attribute__((aligned(4))); /* latest terminal candidate and its ownership history */
u32 gown_fput, gown_scan_max = 0x40000u;  /* frame scan start (Put at the last Present), word cap per scan */
static u32 gs_open, gs_clip[2], gs_rect[2], gs_surf[3], gs_seen;
static u32 gown_rt0[2];                   /* dev+0x40C / 0x410 at the open region's begin (GO_KEEPRT) */
static u32 gown_rth[4];                   /* GO_HOLD: { region, rt, z, frame } of a paused region (its resume takes rt / z as rt0) */

GO_GR static void gown_ckf(u32 kind, u32 region, u32 m, u32 v, u32 x, u32 a)
{ DEV_SCOPE();
    if (kind == GOK_NEST || kind == GOK_INDRAW || kind == GOK_REFUSED || kind == GOK_PBJRACE) { /* counted by the caller */ }
    else gown_ck[kind]++;
    gown_first[7]++;
    if (gown_first[7] == 1u) {
        gown_first[0] = kind; gown_first[1] = region; gown_first[2] = m; gown_first[3] = v; gown_first[4] = x; gown_first[5] = a;
        gown_first[6] = gown_ck[GOK_FRAMES];
    }
}

/* the region whose words contain address a (newest first), else GOR_FRAME (D3D / Halo) */
GO_GR static u32 gown_who(u32 a)
{
    u32 i, k;
    for (i = 0; i < 32u; i++) {
        k = (gown_ri - 1u - i) & 31u;
        if (gown_ring[k][0] && a >= gown_ring[k][1] && a < gown_ring[k][2]) return gown_ring[k][0] & GOR_MASK;
    }
    return GOR_FRAME;
}

GO_GR static u32 gown_inpage(u32 off)
{
    u32 k, pg;
    if (off & 0xFu) return 0;
    for (k = 0; k < 16u; k++) {
        pg = GC_D(0x48C + 4u * k);
        if (pg && off - (pg & 0x2FFFFFFu) < 0x1000u) return 1;
    }
    return 0;
}

/* GOWN_METH_BEGIN */
GO_GR static void gown_meth(u32 region, u32 m, u32 v, u32 a)
{
    u32 r = region == GOR_FRAME ? gown_who(a) : region;
    if (m == 0x17FCu) {
        if (v) { if (gs_open) gown_ckf(GOK_BEGIN, r, m, v, 0, a); gs_open = 1; }
        else { if (!gs_open && region != GOR_FRAME) gown_ckf(GOK_BEGIN, r, m, v, 1, a); gs_open = 0; }
        return;
    }
    if (gs_open && (m == 0x1D94u || m == 0x17D0u || m == 0x17C8u || m == 0x17CCu || m == 0x1D98u || m == 0x1D9Cu
                    || (m >= 0x200u && m <= 0x214u) || m == 0x1D70u || m == 0x110u || m == 0x130u)) gown_ckf(GOK_INBEGIN, r, m, v, 0, a);
    switch (m) {
    /* #1493 NV097 value domains (an out-of-domain word is a PGRAPH ERROR, #1484 ZFUNC 0): GL enums / booleans / CLEAR_SURFACE */
    case 0x0354u: if ((v & ~7u) != 0x200u) gown_ckf(GOK_MTHD, r, m, v, 0, a); break;   /* SET_DEPTH_FUNC (0x033C ALPHA_FUNC is not checked: gpu_preempt.c / occ_hyb.c write a 0 / 1 there, see docs/modules/gpu.md) */
    case 0x02A4u: case 0x0300u: case 0x0304u: case 0x0308u: case 0x030Cu: case 0x0310u: case 0x032Cu: case 0x0330u: case 0x035Cu:
        if (v > 1u) { gown_ckf(GOK_MTHD, r, m, v, 0, a); }
        break;                                                       /* FOG / ALPHA_TEST / BLEND / CULL_FACE / DEPTH_TEST / DITHER / STENCIL_TEST / POLY_OFFSET_POINT enable, DEPTH_MASK */
    case 0x039Cu: if (v != 0x404u && v != 0x405u && v != 0x408u) gown_ckf(GOK_MTHD, r, m, v, 0, a); break;   /* SET_CULL_FACE */
    case 0x03A0u: if (v != 0x900u && v != 0x901u) gown_ckf(GOK_MTHD, r, m, v, 0, a); break;                  /* SET_FRONT_FACE */
    case 0x17D0u: if (v >> 24 != 1u || !gown_inpage(v & 0xFFFFFFu)) gown_ckf(GOK_REPORT, r, m, v, 0, a); break;
    case 0x200u: gs_clip[0] = v; gs_seen |= 1u; break;
    case 0x204u: gs_clip[1] = v; gs_seen |= 2u; break;
    case 0x1D98u: gs_rect[0] = v; gs_seen |= 4u; break;
    case 0x1D9Cu: gs_rect[1] = v; gs_seen |= 8u; break;
    case 0x20Cu: gs_surf[0] = v; gs_seen |= 0x10u; break;
    case 0x210u: gs_surf[1] = v; gs_seen |= 0x20u; break;
    case 0x214u: gs_surf[2] = v; gs_seen |= 0x40u; break;
    case 0x1D94u:
        if (!v || (v & ~0xF3u)) gown_ckf(GOK_MTHD, r, m, v, 1, a);                                                /* colour / Z / stencil bits only */
        if ((gs_rect[0] & 0xFFFFu) > (gs_rect[0] >> 16)) gown_ckf(GOK_MTHD, r, m, gs_rect[0], 2, a);            /* min <= max */
        if ((gs_rect[1] & 0xFFFFu) > (gs_rect[1] >> 16)) gown_ckf(GOK_MTHD, r, m, gs_rect[1], 2, a);
        if ((v & 3u) && (gs_seen & 0x40u) && gs_surf[2] >= 0x08000000u) gown_ckf(GOK_MTHD, r, m, gs_surf[2], 3, a); /* #1492: DMA_ZETA covers 128 MiB on 128 MB Xbox (Halo 720p Z lives at ~0x077EC000) */
        if ((gs_seen & 15u) == 15u) {                                 /* rect max (inclusive) vs clip x + w / y + h */
            u32 cx = (gs_clip[0] & 0xFFFFu) + (gs_clip[0] >> 16), cy = (gs_clip[1] & 0xFFFFu) + (gs_clip[1] >> 16);
            if ((gs_rect[0] >> 16) >= cx || (gs_rect[1] >> 16) >= cy) gown_ckf(GOK_CLEAR, r, m, gs_rect[0], gs_clip[0], a);
        }
        break;
    }
}
/* GOWN_METH_END */

/* (a): follow a replay JUMP at jp into its copy at tgt: the copy may hold only index data (ARRAY_ELEMENT16 runs, one
 * ARRAY_ELEMENT32), must be entered inside an open BEGIN (div_hook: BEGIN / JUMP / END; pbc_on 5's empty test copies are entered
 * outside one), and its end JUMP must return to jp + 4 (div_hook's END) - or, when the copy was used again later in the ring
 * (legal once the GPU passed this use: pbj_free), to that later use's END (the word before it is a JUMP to the same copy). */
GO_GR static void gown_replay(u32 r, u32 jp, u32 tgt)
{
    u32 q = tgt, lim = (pbc_pool | 0x80000000u) + pbc_pool_sz, h, n, ret, exp = (jp + 4u) & 0x0FFFFFFCu, k = 0;
    gown_ck[GOK_REPLAYS]++;
    if (!gs_open && pbc_on != 5u) gown_ckf(GOK_REPLAY, r, 0x17FCu, *(volatile const u32 *)jp, 0, jp);
    for (;;) {
        if (q + 4u > lim || k++ > 0x10000u) { gown_ck[GOK_TRUNC]++; return; }
        h = *(volatile const u32 *)q;
        if ((h & 0xE003FFFFu) == 0x40001800u && (n = h >> 18 & 0x7FFu)) { q += 4u * (n + 1u); gown_ck[GOK_WORDS] += n + 1u; continue; }
        if (h == 0x00041808u) { q += 8u; gown_ck[GOK_WORDS] += 2u; continue; }
        if ((h & 3u) == 1u) break;
        gown_ckf(GOK_REPLAY, r, 0, h, 1, q); return;
    }
    ret = h & 0x0FFFFFFCu;
    if (ret == exp) return;
    {   /* a later use of the same copy re-patched the end JUMP: the word before its return point JUMPs to this copy */
        u32 base = GC_D(0x10), top = GC_D(0x14), rv = ret | 0x80000000u;
        if (rv - 4u >= base && rv < top && (*(volatile const u32 *)(rv - 4u) & 0x0FFFFFFCu) == (tgt & 0x0FFFFFFCu)
            && (*(volatile const u32 *)(rv - 4u) & 3u) == 1u && rv - 4u != jp) return;
    }
    gown_ckf(GOK_REPLAY, r, 0, ret, exp, jp);
}

/* parse the words [p, end) as PFIFO does: D3D's wrap JUMP is followed, a div_hook replay JUMP (into the index-cache pool) counts
 * as a replay and the scan goes on after it; anything else that is not a method packet is a violation and stops the scan */
GO_GR static void gown_scan(u32 region, u32 p, u32 end)
{
    u32 base = GC_D(0x10), lim = GC_D(0x14), n = 0, w, c, m, i, ni, tgt;
    if (p < base || p > lim || end < base || end > lim) { gown_ck[GOK_TRUNC]++; return; }
    gown_ck[GOK_SCANS]++;
    while (p != end) {
        if (n++ > gown_scan_max || p < base || p >= lim + 0x2000u) { gown_ck[GOK_TRUNC]++; break; }
        w = *(volatile const u32 *)p;
        if ((w & 3u) == 1u || (w & 0xE0000003u) == 0x20000000u) {    /* JUMP (new / old form) */
            tgt = ((w & 3u) == 1u ? (w & 0x0FFFFFFCu) : (w & 0x1FFFFFFCu)) | 0x80000000u;
            if (tgt == (base | 0x80000000u) || (w & 0x0FFFFFFCu) == (base & 0x0FFFFFFCu)) { p = base; continue; }
            if (pbc_pool && tgt >= (pbc_pool | 0x80000000u) && tgt < (pbc_pool | 0x80000000u) + pbc_pool_sz) {
                gown_replay(region == GOR_FRAME ? gown_who(p) : region, p, tgt); p += 4u; continue;
            }
#ifdef OCC_HYB
            { GO_GR u32 hs_slotword(u32 q); if (hs_slotword(p)) { p += 4u; continue; } }   /* a reserved slot word (no-op / body JUMP) */
#endif
            gown_ckf(GOK_JUMP, region == GOR_FRAME ? gown_who(p) : region, 0, w, 0, p); break;
        }
        if ((w & 3u) == 2u || w == 0x00020000u) { gown_ckf(GOK_JUMP, region == GOR_FRAME ? gown_who(p) : region, 0, w, 1, p); break; }
        c = w >> 18 & 0x7FFu; m = w & 0x1FFCu; ni = w & 0x40000000u;
        if (!c) { p += 4u; continue; }
        if (!(w >> 13 & 7u))                                          /* subchannel 0 (3D, as D3D) */
            for (i = 0; i < c; i++) gown_meth(region, ni ? m : m + 4u * i, *(volatile const u32 *)(p + 4u + 4u * i), p);
        p += 4u * (c + 1u);
        gown_ck[GOK_WORDS] += c + 1u;
    }
}

/* CHECK at every region begin : the render target it found (GO_KEEPRT; a GO_HOLD resume: the paused region's) and no stage bound to a frame buffer the last
 * reset freed (a texture header whose Data is an old frame buffer that is not one of the current ones) */
GO_GR static void gown_begin_chk(u32 region)
{ DET_SCOPE();   /* (#779: per region begin; the ledger scope is a --det-ctr build's) */
    u32 s, t, d, k, j, cur;
    if (gown_rth[0] == region && gown_rth[3] == gown_ck[GOK_FRAMES]) { gown_rt0[0] = gown_rth[1]; gown_rt0[1] = gown_rth[2]; gown_rth[0] = 0; }
    else { gown_rt0[0] = GC_D(0x40C); gown_rt0[1] = GC_D(0x410); }  /* (an inner region leaves the hold for the resume) */
    if (!gown_chk) return;
    for (s = 0; s < 4u; s++) {
        if (!(t = GC_D(0xBA0 + 4u * s))) continue;
        d = *(volatile const u32 *)(t + 4u) & 0x0FFFFFFFu;
        for (k = 0; k < 4u; k++) {
            if (!d || d != gown_fbold[k]) continue;
            for (j = 0, cur = 0; j < 4u; j++) cur |= d == (GC_D(gown_fbo[j] + 4u) & 0x0FFFFFFFu);
            if (!cur) gown_ckf(GOK_TEX, region, s, t, d, GC_D(0));
        }
    }
}

GO_GR static void gown_region_done(u32 region, u32 cls, u32 put0, u32 put1)
{ DET_SCOPE();   /* (#779: per region end) */
    u32 *e = gown_ring[gown_ri++ & 31u];
    e[0] = region | cls << 16; e[1] = put0; e[2] = put1; e[3] = gown_ck[GOK_FRAMES];
    if (cls & GO_HOLD) { gown_rth[0] = region; gown_rth[1] = gown_rt0[0]; gown_rth[2] = gown_rt0[1]; gown_rth[3] = e[3]; }
    if (!gown_chk) return;
    if ((cls & GO_KEEPRT) && (GC_D(0x40C) != gown_rt0[0] || GC_D(0x410) != gown_rt0[1]))
        gown_ckf(GOK_RT, region, GC_D(0x40C), GC_D(0x410), gown_rt0[0], put1);
    if (put0 == put1) return;
    gs_open = 0; gs_seen = 0;
    gown_scan(region, put0, put1);
    if (gs_open) gown_ckf(GOK_BEGIN, region, 0x17FCu, 1, 0, put1);
    if (gs_seen & 0x70u) {                                            /* the surface the region left vs D3D's descriptors */
        u32 rt = GC_D(0x40C), z = GC_D(0x410);
        if ((gs_seen & 0x20u) && rt && gs_surf[1] != *(const u32 *)(rt + 4u)) gown_ckf(GOK_SURF, region, 0x210u, gs_surf[1], *(const u32 *)(rt + 4u), put1);
        if ((gs_seen & 0x40u) && gs_surf[2] != (z ? *(const u32 *)(z + 4u) : 0u)) gown_ckf(GOK_SURF, region, 0x214u, gs_surf[2], z ? *(const u32 *)(z + 4u) : 0u, put1);
    }
}

/* every Present (telem.c): mode 2 scans the frame's words since the last Present, attributing each violation */
u32 gown_cov[4] __attribute__((aligned(4))), gown_cov0[4] __attribute__((aligned(4)));            /* (c): the last frame's index-cache coverage (pbj_cov deltas): draws, replayed
                                           * draws, indices, replayed indices */
GO_GR void gown_frame(void)
{ DEV_SCOPE();
    u32 put = GC_D(0), k;
    for (k = 0; k < 4u; k++) { gown_cov[k] = pbj_cov[k] - gown_cov0[k]; gown_cov0[k] = pbj_cov[k]; }
    gown_ck[GOK_FRAMES]++;
    if (gown_chk >= 2u && gown_fput && gown_fput != put) { gs_open = 0; gs_seen = 0; gown_scan(GOR_FRAME, gown_fput, put); }
    gown_fput = put;
}

/* index-cache race check (occ_pbj.c, CHECK only): 1 = the GPU is inside [va, end) right now (do not re-patch that copy) */
GO_GR u32 gown_pbj_race(u32 va, u32 end)
{
    u32 g;
    if (!gown_chk) return 0;                  /* (#779: off = one load; the ledger scope only when the CHECK mode runs) */
    DEV_SCOPE();
    g = *(volatile const u32 *)(GC_D(0x2304) + 0x44u) | 0x80000000u;
    if (g >= (va | 0x80000000u) && g < (end | 0x80000000u)) { gown_ck[GOK_PBJRACE]++; gown_ckf(GOK_PBJRACE, GOR_PBJ, 0, g, va, end); return 1; }
    return 0;
}

/* Entry of D3D's PGRAPH handler, before acknowledge. Keep the first event independently from the latest
 * fatal candidate: ERROR/NOTIFY, nonzero NSOURCE, bit 0x40 clear, method != 0x100 (disassembly).
 * This is an entry-time candidate, not proof that D3D's later re-read still takes the int3. */
GO_GR void gown_dpc_hook(const u32 *pnv)
{ DEV_SCOPE();
    volatile const u32 *nv = (volatile const u32 *)*pnv;
    static const u16 gr[] __attribute__((aligned(2))) = { 0x014C, 0x0710, 0x0720, 0x1A88, 0x0140 };
    static const u16 ff[] __attribute__((aligned(2))) = { 0x3240, 0x3244, 0x3210, 0x3270, 0x324C };
    u32 intr, source, addr, fatal, i, *d;
    if (!nv) return;
    intr = nv[0x400100u >> 2];
    if (!(intr & 0x00100001u)) return;
    source = nv[0x400108u >> 2]; addr = nv[0x400704u >> 2];
    fatal = source && !(source & 0x40u) && (addr & 0x1FFCu) != 0x100u;
    gown_dpc[23]++;
    if (!fatal && gown_dpc[0]) return;
    d = fatal ? gown_fatal : gown_dpc;
    d[0] = 0;
    if (fatal) d[23]++;
    d[1] = intr; d[2] = source; d[3] = addr;
    d[4] = nv[0x400708u >> 2]; d[5] = nv[0x40070Cu >> 2];
    for (i = 0; i < 5u; i++) d[6 + i] = nv[(0x400000u + gr[i]) >> 2];
    for (i = 0; i < 5u; i++) d[11 + i] = nv[ff[i] >> 2];
    d[16] = GC_D(0); d[17] = gown_cur; d[18] = gown_ri; d[19] = gown_ck[GOK_FRAMES];
    d[20] = gown_who((d[12] & 0x0FFFFFFFu) | 0x80000000u);
    d[21] = GC_D(0x40C); d[22] = GC_D(0x410);
    if (fatal) {
        for (i = 0; i < 128u; i++) ((u32 *)gown_fatal_ring)[i] = ((const u32 *)gown_ring)[i];
        if (!gown_dpc[0]) for (i = 1; i < 23u; i++) gown_dpc[i] = d[i];
        if (!gown_dpc[0]) gown_dpc[0] = 0x4F574E47u;
    }
    d[0] = 0x4F574E47u;                                               /* valid last */
}
#else
GO_GR u32 gown_pbj_race(u32 va, u32 end) { (void)va; (void)end; return 0; }
#endif
#pragma GCC pop_options
