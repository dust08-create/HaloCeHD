/* L3 shadow blur skip. Design: docs/modules/shadows.md.
 * D-arch-8: always on, with no release switch. Includes only hal/ and stock/ (reads the window context hal/fctx.h, filled by src/fctx.c);
 * shd_S owns all mutable module state. Manifest: shadows.json. */
#include "shadows.h"
#include "../hal/fctx.h"
#include "../hal/proj.h"
#include "../hal/scis.h"
#include "../stock/stock.h"
#pragma GCC optimize("Os")               /* per-shadow-caster hook: size over speed */

/* Receivers are drawn as stock: no receiver clip, skip or scissor in any flavour (#845 removed the disabled
 * SHD_RCV_SKIP / SHD_RCV_SCIS paths and hal/proj_tri.c; git history has them). */
/* Skip blur when the volume box's larger padded window-pixel side is < 150.
 * Stock 0x6AAD2 binds the 128x128 RT 2 through 0x7E8A0; 0x7E94D..0x7E98D
 * sets its viewport from the surface descriptor. RT 3 is bound at 0x6A886 inside
 * 0x6A630, after this test; the window viewport returns at 0x6B01E. The RT 2-space test
 * 5 * max(w,h) < 128 in RT 2 pixels, including 5 px padding (~200x112 window
 * pixels). The 150 px threshold also skips boxes 113..149 px tall. */
#define SHD_BLUR_MAX_PX 150   /* Window pixels, including padding. */

enum shd_phase { SHD_IDLE, SHD_WALK, SHD_RCV };

struct shd_state {
    uint8_t phase;                      /* enum shd_phase (owned knowledge only; the GPU's state is always asked from D3D) */
    uint8_t vol_valid;                  /* vol holds this walk's volume rect */
    uint8_t blur_skip;                  /* this walk's blur decision (made at walk begin from vol) */
    uint8_t ab;                         /* unused since #845 (was the TELEM triangle-clip arm); kept for the layout */
    rect_ndc_t vol;                     /* volume rect, target-free (D2) */
    stock_ptr_t cur;                    /* the shadow whose receivers are walked */
    uint32_t frame, clip_cyc;           /* unused since #845 (no receiver clip); kept for the 64-byte layout */
    uint32_t st[SST_N];                 /* enum shd_stat */
};
_Static_assert(sizeof(struct shd_state) == 64u, "shd_state: the module's static memory (manifest bytes_permanent)");
static struct shd_state shd_S;

void shd_walk_begin(uint32_t shadow)
{
    struct stock_shadow s;
    rect_fb_t fb;
    int32_t pm, w, h;
#ifdef DETCTR
    scis_verify(SCS_WALK_IN, 1u);
#endif
    FC_USE();
    shd_S.phase = SHD_WALK; shd_S.cur = stk_ptr(shadow); shd_S.vol_valid = 0u; shd_S.blur_skip = 0u;
    if (shadow && fc_w.ok) {
        stk_shadow(shd_S.cur, &s);
        if (proj_obb(&fc_w.pv, &s, &shd_S.vol) == PROJ_RECT && (pm = rect_fb_from_ndc(&shd_S.vol, &fc_w.pv.vp, &fb)) >= 0 && pm < 1000) {
            shd_S.vol_valid = 1u;
            shd_S.st[SST_VOL_PM] += (uint32_t)pm; shd_S.st[SST_VOL_N]++;
            w = fb.x1 - fb.x0; h = fb.y1 - fb.y0;
            if ((w > h ? w : h) < SHD_BLUR_MAX_PX) shd_S.blur_skip = 1u;
        }
    }
}

/* task 215 (S3 batch, src/shd_batch.c): the RANK and blur decision of a shadow BEFORE its walk, from the same volume rect as
 * shd_walk_begin (shadow = the struct of stock.h; its r must already be set). -> bits 0-15 the larger side of the volume rect in window
 * px (0xFFFF when the rect is not a plain rect: around / behind the camera = treated as the largest, never dropped first), bit 16 = the
 * blur is skipped (the rule of shd_walk_begin / shd_blur_wanted: rect valid and < SHD_BLUR_MAX_PX). No state change. */
uint32_t shd_rank(uint32_t shadow)
{
    struct stock_shadow s;
    rect_ndc_t r;
    rect_fb_t fb;
    int32_t pm, w, h, m;
    if (!shadow) return 0xFFFFu;
    FC_USE();
    if (!fc_w.ok) return 0xFFFFu;
    stk_shadow(stk_ptr(shadow), &s);
    if (proj_obb(&fc_w.pv, &s, &r) != PROJ_RECT || (pm = rect_fb_from_ndc(&r, &fc_w.pv.vp, &fb)) < 0 || pm >= 1000) return 0xFFFFu;
    w = fb.x1 - fb.x0; h = fb.y1 - fb.y0; m = w > h ? w : h;
    if (m < 0) m = 0;
    if (m > 0xFFFE) m = 0xFFFE;
    return (uint32_t)m | (m < SHD_BLUR_MAX_PX ? 1u << 16 : 0u);
}

void shd_walk_end(void)
{
    shd_S.phase = SHD_IDLE; shd_S.cur = stk_ptr(0u); shd_S.vol_valid = 0u; shd_S.blur_skip = 0u;
#ifdef DETCTR
    scis_verify(SCS_WALK_OUT, 1u);
#endif
}

static uint32_t shd_in_walk(void)
{
    switch ((enum shd_phase)shd_S.phase) {
    case SHD_IDLE: return 0u;
    case SHD_WALK:
    case SHD_RCV: return 1u;
    }
    return 0u;
}

uint32_t shd_blur_wanted(void)
{
#ifdef DETCTR
    scis_verify(SCS_BLUR, 1u);
#endif
    if (!shd_in_walk()) return 1u;                                      /* not inside a shadow walk: stock */
    shd_S.st[shd_S.blur_skip ? SST_BLUR_SKIP : SST_BLUR_KEPT]++;
    return shd_S.blur_skip ? 0u : 1u;
}

uint32_t shd_tex_index(void) { return shd_in_walk() && shd_S.blur_skip ? 2u : 3u; }

uint32_t shd_rdraw(uint32_t tris, uint32_t list, uint32_t first, uint32_t desc)
{
    /* no clip work at all; the draw goes on as stock (through the culler's o3_sub) = old arm shd_noR */
#ifdef DETCTR
    scis_verify(SCS_RDRAW, 1u);
#endif
    (void)tris; (void)list; (void)first; (void)desc;
    if (shd_in_walk()) shd_S.phase = SHD_RCV;
    return 1u;
}
