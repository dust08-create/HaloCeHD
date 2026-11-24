/* hal/proj internals shared by proj.c (view, oriented box, ndc -> fb) and proj_tri.c (the receiver-triangle clip, split out so a
 * flavour with no clip caller links none of it: libhal.a pulls an object only when one of its symbols is called). Not an interface:
 * included by hal/proj*.c only. Same float operations in the same order as 45_occ_glue's sphere_scissor. */
#ifndef H720_HAL_PROJ_INT_H
#define H720_HAL_PROJ_INT_H
#include "proj.h"
#include "fmath.h"

#define PJ_EPS   0.0001f                /* k_lsc_eps */
#define PJ_ZC    0.002f                 /* k_cone_zc: clip plane, below any near plane in use */
#define PJ_BIG   1e30f                  /* 0x7149F2CA */
#define PJ_FMAX  3.40282347e38f         /* 0x7F7FFFFF */
#define PJ_VMAX  12u                    /* clip polygon capacity (a triangle cut by 6 planes has <= 9 vertices) */

#define pj_min minf                     /* minss a, b (hal/fmath.h) */
#define pj_max maxf
typedef struct { float x0, y0, x1, y1; uint32_t n; } pj_box_t;    /* tangent-space box (x / z, y / z) + points added */

static inline void pj_view(const proj_view_t *pv, const float *p, float *o)
{
    float d0 = p[0] - pv->pos[0], d1 = p[1] - pv->pos[1], d2 = p[2] - pv->pos[2];
    o[0] = d0 * pv->right[0] + d1 * pv->right[1] + d2 * pv->right[2];
    o[1] = d0 * pv->up[0] + d1 * pv->up[1] + d2 * pv->up[2];
    o[2] = d0 * pv->fwd[0] + d1 * pv->fwd[1] + d2 * pv->fwd[2];
}
static inline void pj_add(pj_box_t *b, float x, float y, float z)     /* .cadd */
{
    x /= z; y /= z;
    b->x0 = minf(b->x0, x); b->x1 = maxf(b->x1, x); b->y0 = minf(b->y0, y); b->y1 = maxf(b->y1, y);
    b->n++;
}
/* .proj: n view-space points + edges -> box of the part with z >= PJ_ZC (vertices in front + edge crossings of the plane) */
static inline void pj_hull(const float (*p)[3], uint32_t n, const uint8_t (*e)[2], uint32_t ne, pj_box_t *b)
{
    uint32_t i;
    b->x0 = b->y0 = PJ_BIG; b->x1 = b->y1 = -PJ_BIG; b->n = 0;
    for (i = 0; i < n; i++) if (p[i][2] >= PJ_ZC) pj_add(b, p[i][0], p[i][1], p[i][2]);
    for (i = 0; i < ne; i++) {
        const float *A = p[e[i][0]], *B = p[e[i][1]];
        float a = A[2] - PJ_ZC, bb = B[2] - PJ_ZC, t;
        if (a * bb >= 0.0f) continue;                                    /* same side or touching (NaN goes on, as jae) */
        t = (0.0f - a) / (bb - a);
        pj_add(b, (B[0] - A[0]) * t + A[0], (B[1] - A[1]) * t + A[1], PJ_ZC);
    }
}
static inline void pj_ndc(const proj_view_t *pv, const pj_box_t *b, rect_ndc_t *o)  /* .conv, first half */
{
    o->u0 = (b->x0 - pv->tx0) / pv->tw; o->u1 = (b->x1 - pv->tx0) / pv->tw;
    o->v0 = (pv->ty1 - b->y1) / pv->th; o->v1 = (pv->ty1 - b->y0) / pv->th;   /* screen y grows downward */
}
#endif
