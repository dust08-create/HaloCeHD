/* L3 shadow blur skip and receiver clipping. Design: docs/modules/shadows.md.
 * D-arch-8: always on, with no release switch. Includes only hal/ and stock/ (reads the window context hal/fctx.h, filled by src/fctx.c);
 * shd_S owns all mutable module state. Manifest: shadows.json. */
#include "shadows.h"
#include "../hal/fctx.h"
#include "../hal/cpu.h"
#include "../hal/proj.h"
#include "../hal/rt.h"
#include "../hal/scis.h"
#include "../stock/stock.h"

/* Receiver scissoring is compiled out in every flavour, with no runtime setting. */
#define SHD_RCV_SCIS 0
/* Empty-receiver skipping is disabled; the receiver hook performs no clip work. */
#define SHD_RCV_SKIP 0
/* Enabling receiver clipping requires a measured bound: SHD_CLIP_CAP is
 * unbounded, and a 1024-triangle receiver draw costs ~1.4 M instructions. */
#define SHD_CLIP_CAP 0x7FFFFFFFu        /* clip cycles per frame (D3: a constant until measured) */
#define SHD_TMAX     1024u              /* LSC_TMAX: larger receiver lists are drawn without the clip */
/* Skip blur when the volume box's larger padded window-pixel side is < 150.
 * Stock 0x6AAD2 binds the 128x128 RT 2 through 0x7E8A0; 0x7E94D..0x7E98D
 * sets its viewport from the surface descriptor. RT 3 is bound at 0x6A886 inside
 * 0x6A630, after this test; the window viewport returns at 0x6B01E. The RT 2-space test
 * 5 * max(w,h) < 128 in RT 2 pixels, including 5 px padding (~200x112 window
 * pixels). The 150 px threshold also skips boxes 113..149 px tall. */
#define SHD_BLUR_MAX_PX 150   /* Window pixels, including padding. */
#define SHD_VTYPES   12u                /* vertex types in the stride table */

enum shd_phase { SHD_IDLE, SHD_WALK, SHD_RCV };
enum shd_life_ev { SLE_WALK_BEGIN, SLE_BLUR_BEGIN, SLE_RDRAW_BEFORE, SLE_RDRAW_AFTER, SLE_WALK_END };

struct shd_state {
    uint8_t phase;                      /* enum shd_phase (owned knowledge only; the GPU's state is always asked from D3D) */
    uint8_t vol_valid;                  /* vol holds this walk's volume rect */
    uint8_t blur_skip;                  /* this walk's blur decision (made at walk begin from vol) */
    uint8_t ab;                         /* TELEM A / B bits (bit 1: triangle clip off); 0 and unused in release */
    rect_ndc_t vol;                     /* volume rect, target-free (D2) */
    stock_ptr_t cur;                    /* the shadow whose receivers are walked */
    uint32_t frame, clip_cyc;           /* clip cycles in frame `frame` (the constant cap, D3) */
    uint32_t st[SST_N];                 /* enum shd_stat */
};
_Static_assert(sizeof(struct shd_state) == 64u, "shd_state: the module's static memory (manifest bytes_permanent)");
static struct shd_state shd_S;
#ifdef TELEM
#define SHD_AB() shd_S.ab               /* soak / measurement arms poke OCC_shd_S + 3 */
#else
#define SHD_AB() 0u                     /* release / playtest: no runtime switch (D-arch-8) */
#endif

/* Shadow scissor lifetime: only this function calls scis_set/scis_reset.
 * Every event leaves scissoring unset while receiver clipping is disabled. */
static void shd_scis_life(enum shd_life_ev ev, const rect_ndc_t *r)
{
    switch (ev) {
    case SLE_WALK_BEGIN:                /* RT 2 is bound: nothing may be set (D2: the volume rect is never in force here) */
    case SLE_BLUR_BEGIN:
    case SLE_RDRAW_AFTER:
        break;
    case SLE_RDRAW_BEFORE:
#if SHD_RCV_SCIS
        {
            rt_desc_t t; rect_fb_t fb; rect_rt_t rr;
            if (r && fc_w.ok && rt_current(&t) && rect_fb_from_ndc(r, &fc_w.pv.vp, &fb) >= 0 &&
                rect_rt_from_fb(&fb, &t, &rr)) (void)scis_set(&rr, 1u);
        }
#endif
        break;
    case SLE_WALK_END:
#if SHD_RCV_SCIS
        { scis_view_t v; scis_query(&v); if (v.kind != SCIS_NONE) scis_reset(); }
#endif
        break;
    }
    (void)r;
}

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
    shd_scis_life(SLE_WALK_BEGIN, shd_S.vol_valid ? &shd_S.vol : 0);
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
    shd_scis_life(SLE_WALK_END, 0);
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
    shd_scis_life(SLE_BLUR_BEGIN, 0);
    shd_S.st[shd_S.blur_skip ? SST_BLUR_SKIP : SST_BLUR_KEPT]++;
    return shd_S.blur_skip ? 0u : 1u;
}

uint32_t shd_tex_index(void) { return shd_in_walk() && shd_S.blur_skip ? 2u : 3u; }

#if SHD_RCV_SKIP || SHD_RCV_SCIS
/* the triangle clip's inputs for this draw (old st_rdraw .clip): 0 = not clipped (drawn as stock) */
static uint32_t shd_tri_inputs(uint32_t tris, uint32_t list, uint32_t first, uint32_t desc, stock_ptr_t *idx, stock_ptr_t *vb,
                               uint32_t *stride)
{
    stock_ptr_t ib = stk_bsp_ib(), d = stk_ptr(desc), v;
    uint32_t t, data;
    int32_t str;
    if (shd_S.clip_cyc >= SHD_CLIP_CAP) return 0u;                    /* over the clip allowance this frame */
    if ((int32_t)tris <= 0 || tris > SHD_TMAX) return 0u;              /* big list: no clip */
    if (list == 0xFFFFFFFFu || !ib.va || !desc) return 0u;
    /* (no | 0x80000000 here, unlike the VB: an Xbox D3D index buffer lives in CPU memory and its Data is already a virtual address,
     * the draw copies the indices into the push buffer; o2_sub / o3_sub and the old st_rdraw read [IB + 4] the same way) */
    *idx = stk_ptr(stk_rd32(stk_off(ib, STK_RES_DATA)) + (stk_slot_base(list) + first) * 6u);
    t = (uint32_t)(int32_t)(int16_t)stk_rd16(stk_off(d, STK_VBD_TYPE));
    if (t >= SHD_VTYPES) return 0u;
    str = stk_vtype_stride(t);
    if ((uint32_t)str < 12u) return 0u;                                /* (unsigned, as the old jb) */
    v = stk_ptr(stk_rd32(stk_off(d, STK_VBD_VB)));
    if (!v.va || !(data = stk_rd32(stk_off(v, STK_RES_DATA)))) return 0u;
    *vb = stk_ptr(data | 0x80000000u);                                 /* physical -> cached view */
    *stride = (uint32_t)str;
    return 1u;
}
#endif

uint32_t shd_rdraw(uint32_t tris, uint32_t list, uint32_t first, uint32_t desc)
{
#if !SHD_RCV_SKIP && !SHD_RCV_SCIS
    /* SHIP STATE: no clip work at all; the draw goes on as stock (through the culler's o3_sub) = old arm shd_noR */
#ifdef DETCTR
    scis_verify(SCS_RDRAW, 1u);
#endif
    (void)tris; (void)list; (void)first; (void)desc;
    if (shd_in_walk()) shd_S.phase = SHD_RCV;
    return 1u;
#else
    struct stock_shadow s;
    rect_ndc_t r;
    rect_fb_t fb;
    stock_ptr_t idx, vb;
    uint32_t stride, t0, f, draw = 1u;
    int32_t pm;
    proj_res_t res = PROJ_NONE;
#ifdef DETCTR
    scis_verify(SCS_RDRAW, SHD_RCV_SCIS ? 0u : 1u);
#endif
    if (!shd_in_walk()) return 1u;
    shd_S.phase = SHD_RCV;
    if ((f = stk_frame()) != shd_S.frame) { shd_S.frame = f; shd_S.clip_cyc = 0u; }
    if (SHD_RCV_SKIP && !(SHD_AB() & 2u) && shd_S.cur.va && shd_tri_inputs(tris, list, first, desc, &idx, &vb, &stride)) {
        if (fc_w.ok) {
            t0 = cpu_tsc();
            stk_shadow(shd_S.cur, &s);
            res = proj_tris(&fc_w.pv, &s, idx, tris, vb, stride, &r);
            t0 = cpu_tsc() - t0;
            shd_S.clip_cyc += t0; shd_S.st[SST_CLIP_CYC] += t0;
            if (res == PROJ_EMPTY) { shd_S.st[SST_RCV_SKIP]++; draw = 0u; }
            else if (res == PROJ_RECT && (pm = rect_fb_from_ndc(&r, &fc_w.pv.vp, &fb)) >= 0) {
                shd_S.st[SST_RCV_CLIP]++; shd_S.st[SST_RCV_PM] += (uint32_t)pm;
            }
        }
    }
    /* RDRAW_AFTER has no call site yet: the thunk tail-jumps to the draw; SHD_RCV_SCIS 1 needs it to CALL the draw instead */
    if (draw) shd_scis_life(SLE_RDRAW_BEFORE, res == PROJ_RECT ? &r : shd_S.vol_valid ? &shd_S.vol : 0);
    return draw;
#endif
}
