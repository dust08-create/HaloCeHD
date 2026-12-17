/* Shadow projection preserves the assembly float-operation order (scalar SSE,
 * no FMA on this CPU) for matching skip/rectangle decisions. Clip polygons and
 * hull vertices are local, so the module has no mutable global state. */
#include "proj_int.h"
#pragma GCC optimize("Os")               /* per-shadow-caster projection: size over speed */

uint32_t proj_view(proj_view_t *pv)
{
    struct stock_cam c;
    float tx0 = PJ_FMAX, ty0 = PJ_FMAX, tx1 = -PJ_FMAX, ty1 = -PJ_FMAX, v[3];
    uint32_t i, n = 0;
    stk_cam(&c);
    if (c.mirrored) return 0u;                                          /* reflection camera: no scissor */
    for (i = 0; i < 3u; i++) { pv->pos[i] = c.pos[i]; pv->fwd[i] = c.fwd[i]; pv->up[i] = c.up[i]; }
    pv->right[0] = c.fwd[1] * c.up[2] - c.fwd[2] * c.up[1];            /* right = forward x up */
    pv->right[1] = c.fwd[2] * c.up[0] - c.fwd[0] * c.up[2];
    pv->right[2] = c.fwd[0] * c.up[1] - c.fwd[1] * c.up[0];
    for (i = 0; i < 5u; i++) {
        pj_view(pv, c.frv[i], v);
        if (!(v[2] >= PJ_EPS)) continue;                                /* apex / behind (comiss + jb: NaN skips too) */
        v[0] /= v[2]; v[1] /= v[2];
        tx0 = pj_min(tx0, v[0]); tx1 = pj_max(tx1, v[0]); ty0 = pj_min(ty0, v[1]); ty1 = pj_max(ty1, v[1]);
        n++;
    }
    if (n < 4u) return 0u;
    pv->tw = tx1 - tx0; pv->th = ty1 - ty0;
    if (!(pv->tw >= PJ_EPS) || !(pv->th >= PJ_EPS)) return 0u;
    pv->tx0 = tx0; pv->ty1 = ty1;
    pv->vp.y = c.sb[0]; pv->vp.x = c.sb[1]; pv->vp.h = c.sb[2] - c.sb[0]; pv->vp.w = c.sb[3] - c.sb[1];
    return 1u;
}

static const uint8_t pj_box_edges[12][2] = { {0,1}, {2,3}, {4,5}, {6,7}, {0,2}, {1,3}, {4,6}, {5,7}, {0,4}, {1,5}, {2,6}, {3,7} };

proj_res_t proj_obb(const proj_view_t *pv, const struct stock_shadow *s, rect_ndc_t *out)
{
    float cv[8][3], wp[3];
    pj_box_t b;
    uint32_t c, j;
    for (c = 0; c < 8u; c++) {                                         /* corner c: bit 0 u, bit 1 v, bit 2 w (.bo) */
        float a = c & 1u ? s->r : 0.0f - s->r, bv = c & 2u ? s->r : 0.0f - s->r;
        float cw = c & 4u ? s->r * 4.0f : s->r * -0.5f;                 /* k_obb_wf / k_obb_wn */
        for (j = 0; j < 3u; j++) wp[j] = s->u[j] * a + s->v[j] * bv + s->w[j] * cw + s->c[j];
        pj_view(pv, wp, cv[c]);
    }
    pj_hull((const float (*)[3])cv, 8u, pj_box_edges, 12u, &b);
    if (!b.n) return PROJ_FULL;                                         /* all behind the camera: leave it alone */
    pj_ndc(pv, &b, out);
    return PROJ_RECT;
}

static int32_t pj_pix(float f, int32_t origin, int32_t size)          /* .pix */
{
    f = f > -1.0f ? f : -1.0f;                                          /* maxss -1: NaN -> -1 */
    f = f < 2.0f ? f : 2.0f;
    return (int32_t)(f * (float)size) + origin;
}
static void pj_clamp2(int32_t *lo, int32_t *hi, int32_t a, int32_t b)  /* .clamp2: empty -> 1 px at the nearest edge */
{
    *lo = *lo < a ? a : *lo > b ? b : *lo;
    *hi = *hi < a ? a : *hi > b ? b : *hi;
    if (*hi > *lo) return;
    if (*lo >= b) *lo = b - 1;
    *hi = *lo + 1;
}
int32_t rect_fb_from_ndc(const rect_ndc_t *r, const view_fb_t *vp, rect_fb_t *o)
{
    uint32_t area, full;
    o->x0 = pj_pix(r->u0, vp->x, vp->w) - RECT_PAD_LO; o->x1 = pj_pix(r->u1, vp->x, vp->w) + RECT_PAD_HI;
    o->y0 = pj_pix(r->v0, vp->y, vp->h) - RECT_PAD_LO; o->y1 = pj_pix(r->v1, vp->y, vp->h) + RECT_PAD_HI;
    pj_clamp2(&o->x0, &o->x1, vp->x, vp->x + vp->w);
    pj_clamp2(&o->y0, &o->y1, vp->y, vp->y + vp->h);
    full = (uint32_t)vp->w * (uint32_t)vp->h;
    if (!full || vp->w <= 0 || vp->h <= 0) return -1;
    area = (uint32_t)(o->x1 - o->x0) * (uint32_t)(o->y1 - o->y0) * 1000u;
    return (int32_t)(area / full);
}
