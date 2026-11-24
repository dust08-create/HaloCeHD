/* L1 hal/proj, receiver-triangle clip (split from proj.c so the ship state, which never clips, links none of it).
 * Port of sphere_scissor lsc_box 3 (.tri / .clipp), same float operation order as the asm. Stateless. */
#include "proj_int.h"

/* .clipp: Sutherland-Hodgman against f = sign * P[axis] + off >= 0; returns the new vertex count */
static uint32_t pj_clip(const float (*in)[3], uint32_t n, float (*out)[3], uint32_t axis, float sign, float off)
{
    uint32_t i, k, m = 0;
    const float *prev;
    float fp, fc;
    if (!n) return 0u;
    prev = in[n - 1u];
    fp = prev[axis] * sign + off;
    for (i = 0; i < n; i++) {
        const float *cur = in[i];
        fc = cur[axis] * sign + off;
        if (fc >= 0.0f) {                                               /* cur inside (comiss jb: NaN counts as outside) */
            if (!(fp >= 0.0f) && m < PJ_VMAX) {                         /* entering (prev outside or NaN): the crossing first */
                float t = fp / (fp - fc);
                for (k = 0; k < 3u; k++) out[m][k] = (cur[k] - prev[k]) * t + prev[k];
                m++;
            }
            if (m < PJ_VMAX) { for (k = 0; k < 3u; k++) out[m][k] = cur[k]; m++; }
        } else if (fp >= 0.0f && m < PJ_VMAX) {                         /* leaving: the crossing */
            float t = fp / (fp - fc);
            for (k = 0; k < 3u; k++) out[m][k] = (cur[k] - prev[k]) * t + prev[k];
            m++;
        }
        prev = cur; fp = fc;
    }
    return m;
}

/* k_tclip: (axis, sign, offset in r units): |a| <= r, |b| <= r, -0.5 r <= c <= 4 r */
static const struct { uint8_t axis; float sign, off; } pj_tclip[6] = {
    { 0u, -1.0f, 1.0f }, { 0u, 1.0f, 1.0f }, { 1u, -1.0f, 1.0f }, { 1u, 1.0f, 1.0f }, { 2u, 1.0f, 0.5f }, { 2u, -1.0f, 4.0f } };

proj_res_t proj_tris(const proj_view_t *pv, const struct stock_shadow *s, stock_ptr_t idx, uint32_t n, stock_ptr_t vb,
                     uint32_t stride, rect_ndc_t *out)
{
    float pa[PJ_VMAX][3], pb[PJ_VMAX][3], cv[PJ_VMAX][3], wp[3];
    uint8_t ed[PJ_VMAX][2];
    pj_box_t b, u = { PJ_BIG, PJ_BIG, -PJ_BIG, -PJ_BIG, 0u };
    uint32_t t, k, q, m, pl;
    for (t = 0; t < n; t++) {
        for (k = 0; k < 3u; k++) {                                     /* vertex -> local (a, b, c) = d.u, d.v, d.w */
            stock_ptr_t p = stk_off(vb, (uint32_t)stk_rd16(stk_off(idx, (t * 3u + k) * 2u)) * stride);
            float d0 = stk_rdf(p) - s->c[0], d1 = stk_rdf(stk_off(p, 4u)) - s->c[1], d2 = stk_rdf(stk_off(p, 8u)) - s->c[2];
            pa[k][0] = d0 * s->u[0] + d1 * s->u[1] + d2 * s->u[2];
            pa[k][1] = d0 * s->v[0] + d1 * s->v[1] + d2 * s->v[2];
            pa[k][2] = d0 * s->w[0] + d1 * s->w[1] + d2 * s->w[2];
        }
        m = 3u;
        for (pl = 0; pl < 6u && m; pl++) {
            m = pj_clip((const float (*)[3])pa, m, pb, pj_tclip[pl].axis, pj_tclip[pl].sign, pj_tclip[pl].off * s->r);
            for (k = 0; k < m; k++) for (q = 0; q < 3u; q++) pa[k][q] = pb[k][q];
        }
        if (!m) continue;                                               /* nothing of it inside the volume */
        for (k = 0; k < m; k++) {                                       /* local -> world -> view */
            for (q = 0; q < 3u; q++) wp[q] = pa[k][0] * s->u[q] + pa[k][1] * s->v[q] + pa[k][2] * s->w[q] + s->c[q];
            pj_view(pv, wp, cv[k]);
            ed[k][0] = (uint8_t)k; ed[k][1] = (uint8_t)(k + 1u < m ? k + 1u : 0u);
        }
        pj_hull((const float (*)[3])cv, m, (const uint8_t (*)[2])ed, m, &b);
        if (!b.n) continue;
        u.n++;
        u.x0 = pj_min(u.x0, b.x0); u.y0 = pj_min(u.y0, b.y0); u.x1 = pj_max(u.x1, b.x1); u.y1 = pj_max(u.y1, b.y1);
    }
    if (!u.n) return PROJ_EMPTY;                                        /* nothing inside the volume (or behind): skip */
    pj_ndc(pv, &u, out);
    return PROJ_RECT;
}
