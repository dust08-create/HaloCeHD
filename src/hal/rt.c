/* L1 hal/rt (B1): bound target query + the one hal render-target setter. Integer-only (built -mgeneral-regs-only:
 * no float / SIMD here). No mutable state (T4: 0 writable symbols). */
#include "rt.h"
#include "scis.h"
#ifdef DETCTR            /* (#796: no caller in the ship state; the live check of hal/scis, a --det-ctr build's, was the only code that reached this module. CBMC: compile with -DDETCTR) */

static uint32_t rt_dims(stock_ptr_t surf, uint32_t *w, uint32_t *h)
{
    uint32_t s = stk_rd32(stk_off(surf, STK_SURF_SIZE)), f;
    if (s) { *w = (s & 0xFFFu) + 1u; *h = (s >> 12 & 0xFFFu) + 1u; return 1u; }
    f = stk_rd32(stk_off(surf, STK_SURF_FORMAT));                       /* swizzled: log2 sizes in Format */
    *w = 1u << (f >> 20 & 0xFu); *h = 1u << (f >> 24 & 0xFu);
    return 1u;
}

uint32_t rt_current(rt_desc_t *out)
{
    stock_ptr_t dev = stk_dev(), rt, at;
    uint32_t w, h;
    if (!dev.va) return 0u;
    rt = stk_ptr(stk_rd32(stk_off(dev, STK_DEV_RT)));
    if (!rt.va) return 0u;
    at = rt;
    out->window = rt.va == dev.va + STK_DEV_BACKBUF ? 1u : 0u;
    if (out->window) at = stk_off(dev, STK_DEV_BACKBUF_LOG);         /* the logical size SetViewport uses (sct_rtsz) */
    rt_dims(at, &w, &h);
    if (w > 0xFFFFu || h > 0xFFFFu) return 0u;
    out->w = (uint16_t)w; out->h = (uint16_t)h; out->rt = rt.va;
    return 1u;
}

static int32_t rt_clamp(int32_t v, int32_t lo, int32_t hi) { return v < lo ? lo : v > hi ? hi : v; }

uint32_t rect_rt_from_fb(const rect_fb_t *r, const rt_desc_t *t, rect_rt_t *out)
{
    int32_t w = (int32_t)t->w, h = (int32_t)t->h;
    if (!t->window || !w || !h) return 0u;                              /* fb space is the window target's space only */
    out->x0 = rt_clamp(r->x0, 0, w); out->x1 = rt_clamp(r->x1, 0, w);
    out->y0 = rt_clamp(r->y0, 0, h); out->y1 = rt_clamp(r->y1, 0, h);
    out->rt = t->rt;
    return out->x0 < out->x1 && out->y0 < out->y1 ? 1u : 0u;
}

void rt_bind(stock_ptr_t colour, stock_ptr_t depth)
{
    struct stock_d3d_vp vp;
    stock_ptr_t dev = stk_dev();
    rt_desc_t t;
    scis_reset();                       /* while the old target is bound: after a multi-rect scissor this rewrites all 8 windows */
    stk_d3d_set_rt(colour, depth);
    if (!dev.va || !rt_current(&t)) return;
    stk_dev_vp(dev, &vp);
    vp.x = 0u; vp.y = 0u; vp.w = t.w; vp.h = t.h;                       /* the whole new target (as 0x7E8A0 does) */
    stk_d3d_set_vp(&vp);                /* D3D's SetViewport ends in SetScissors(0, 0, 0): count 1 = the new viewport */
}
#else
enum { H720_HAL_RT_UNUSED };                    /* (an empty translation unit without --det-ctr) */
#endif
