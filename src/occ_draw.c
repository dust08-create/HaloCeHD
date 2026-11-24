/* occ_draw.c - SSE projection + view-space vertex cache, raster_clip, occ_draw, occ_objects.
 * Part of the C module: #included by src/occ.c (one translation unit; the shared types, globals and
 * helpers are declared there and in the files included before this one). */
#include "helpers.h"
/* view-space vertex cache (direct mapped by index) for a range's shared vertices */
#define VC_N 512                          /* (L2: 512 x 16 B) */
static float vc_s[VC_N][8] __attribute__((aligned(16)));   /* projected x, y, q (q < 0 = before the near plane), view z, x, y
                                           * (8 floats, written as two 4-wide stores) */
/* SSE projection: per window the view matrix as columns + translation, the projection as scale / offset */
static v4f pv_c0, pv_c1, pv_c2, pv_t, pv_k, pv_kq, pv_o;
enum { B8_R0, B8_R1, B8_R2, B8_U0, B8_U1, B8_U2, B8_F0, B8_F1, B8_F2, B8_TX, B8_SX, B8_TY, B8_SY, B8_N };
static v4f b8k[B8_N];                     /* box8's camera terms, each broadcast to 4 lanes (proj_setup, once a window) */
static const v4f b8_0 = { 0.0f, 0.0f, 0.0f, 0.0f }, b8_1 = { 1.0f, 1.0f, 1.0f, 1.0f }, b8_zn = { ZN, ZN, ZN, ZN };
static void proj_setup(void)
{
    v4f c0 = { cR[0], cU[0], cF[0], 0.0f }, c1 = { cR[1], cU[1], cF[1], 0.0f }, c2 = { cR[2], cU[2], cF[2], 0.0f };
    v4f k = { sxk, -syk, 0.0f, 0.0f }, kq = { 0.0f, 0.0f, QK, 0.0f }, o = { -tx0 * sxk, ty1 * syk, 0.0f, 0.0f };
    v4f px = { cP[0], cP[0], cP[0], cP[0] }, py = { cP[1], cP[1], cP[1], cP[1] }, pz = { cP[2], cP[2], cP[2], cP[2] };
    pv_c0 = c0; pv_c1 = c1; pv_c2 = c2; pv_t = -(c0 * px + c1 * py + c2 * pz);
    pv_k = k; pv_kq = kq; pv_o = o;
    {   const float t_[B8_N] = { cR[0], cR[1], cR[2], cU[0], cU[1], cU[2], cF[0], cF[1], cF[2], tx0, sxk, ty1, syk };
        u32 i_;
        for (i_ = 0; i_ < B8_N; i_++) { v4f v_ = { t_[i_], t_[i_], t_[i_], t_[i_] }; b8k[i_] = v_; } }
}
static u16 vc_i[VC_N];
static u32 vc_stamp[VC_N], vc_cur;
static __attribute__((noinline)) const float *vproj_miss(const u8 *vb, u32 stride, u16 ix, u32 k)
{   /* the cache miss out of line (the hit path inlines into the callers) */
    const float *w = (const float *)(vb + (u32)ix * stride);
    v4f x = { w[0], w[0], w[0], w[0] }, y = { w[1], w[1], w[1], w[1] }, z = { w[2], w[2], w[2], w[2] };
    v4f v = pv_c0 * x + pv_c1 * y + pv_c2 * z + pv_t;          /* (vx, vy, vz, 0) */
    float *o = vc_s[k];
    *(v4f *)(o + 4) = __builtin_ia32_shufps(v, v, 0x12);   /* (vz, vx, vy, vx) */
    if (v[2] < ZN) o[2] = -1.0f;
    else {
        float iz = 1.0f / v[2];
        v4f vi = { iz, iz, iz, iz };
        *(v4f *)o = (v * pv_k + pv_kq) * vi + pv_o;       /* (sx, sy, q, 0) */
    }
    o[3] = o[4]; o[4] = o[5]; o[5] = o[6];                 /* -> [3] vz [4] vx [5] vy */
    vc_stamp[k] = vc_cur; vc_i[k] = ix;
#ifdef TELEM
    DEV_WORK(ocs[ocs_ph * 2]++);
#endif

    return vc_s[k];
}
static inline __attribute__((always_inline)) const float *vproj(const u8 *vb, u32 stride, u16 ix)
{
    u32 k = ix & (VC_N - 1);
#ifdef TELEM
    DEV_WORK(ocs[ocs_ph * 2 + 1]++);
#endif
    if (vc_stamp[k] != vc_cur || vc_i[k] != ix) return vproj_miss(vb, stride, ix, k);
    return vc_s[k];
}

/* Clip triangles at z = ZN and rasterize the one or two pieces in front,
 * preserving near-camera ground coverage. */
u32 occ_nclip;
static void raster_clip(const float *a, const float *b, const float *c)
{
    const float *v[3] = { a, b, c };
    float out[4][3], sp[4][3];
    int n = 0, i, k;
    for (i = 0; i < 3; i++) {
        const float *p = v[i], *q = v[(i + 1) % 3];
        int pin = p[2] >= ZN, qin = q[2] >= ZN;
        if (pin) { out[n][0] = p[0]; out[n][1] = p[1]; out[n][2] = p[2]; n++; }
        if (pin != qin) {
            float t = (ZN - p[2]) / (q[2] - p[2]);
            for (k = 0; k < 3; k++) out[n][k] = p[k] + t * (q[k] - p[k]);
            out[n][2] = ZN; n++;
        }
    }
    if (n < 3) return;
    for (i = 0; i < n; i++) proj(out[i], sp[i]);
    occ_nclip++;
    raster(sp[0], sp[1], sp[2]);
    if (n == 4) raster(sp[0], sp[2], sp[3]);
}

/* draw = triangle list: idx (3 shorts per tri), vb (float3 position at the start of
 * each vertex), stride. mode 0 = occluder, 1 = test, 2 = occluder skipped (alpha test) */
/* OCCLUDER SKIP: level triangles found hidden by the previous frame's cull (their byte = last frame)
 * are not rasterized as occluders - whatever hid them is still drawn and covers what they would have covered
 * (wrong guesses only cost culling, never a pixel: skipping an occluder is always safe). They are still tested. */
static const u8 *d_osk;
/* governor prefetch the vertices (Halo's BSP vertex records, position first) OCC_PFD triangles ahead in the occluder
 * raster and the env cull loops (HW b30: ~3,900 vertex fetch misses a frame, 45% of projections) */
u32 occ_pf = 1;                           /* bit 0: vertex prefetch (HW: within noise; depth-row prefetch and a cached
                                           * vertex position copy were tried in governor no gain - the cost is compute) */
#define OCC_PFD 2
u32 occ_rast_cyc, occ_bsp_cyc;                 /* governor study (cumulative TSC): BSP occluder raster spans vs all of occ_draw mode 0 */
void occ_draw(const u16 *idx, u32 ntri, const u8 *vb, u32 stride, u32 mode)
{
    FR_SCOPE(occ_draw);
    CV_SCOPE(mode == 0u || mode == 2u ? CV_BSP : CV_ENVD);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 t0 = rt_tsc(), i, hid = 0;
    const u8 *osk = mode == 0 ? d_osk : 0;
    u8 last = (u8)(occ_frame_no - 1u);
    if (!occ_valid || !idx || !vb) return;
    if (mode == 2) { occ_st.askip++; return; }
#ifdef TELEM
    { extern u32 gocc_used; if (mode == 0 && gocc_used) return; }   /* governor occluders come from the GPU depth */
#endif
#ifdef OCC_HYB
    if (mode == 0 && hyb_used) { occ_st.rdraws++; return; }   /* BSP occluders are in the GPU depth (the walk still records the range) */
#endif
    if (ntri > 20000) ntri = 20000;
    occ_tiny_min = occ_tiny_bsp;
    vc_cur++;                                         /* shared vertices once */
#ifdef TELEM
    DEV_WORK(ocs_ph = mode == 0 ? 0u : 1u);
#endif
    rtype = 1;
    for (i = 0; i < ntri; i++) {
        const float *s0, *s1, *s2;
        const u16 *t = idx + 3 * i;
        if ((occ_pf & 1) && i + OCC_PFD < ntri && !(osk && osk[i + OCC_PFD] == last)) {   /* governor vertices OCC_PFD triangles ahead */
            const u16 *tp = t + 3 * OCC_PFD;
            __builtin_prefetch(vb + (u32)tp[0] * stride); __builtin_prefetch(vb + (u32)tp[1] * stride); __builtin_prefetch(vb + (u32)tp[2] * stride);
        }
        if (osk && osk[i] == last) { occ_st.oskip++; continue; }
        if (occ_vcount && (t[0] >= occ_vcount || t[1] >= occ_vcount || t[2] >= occ_vcount)) continue;
        s0 = vproj(vb, stride, t[0]); s1 = vproj(vb, stride, t[1]); s2 = vproj(vb, stride, t[2]);
        if (s0[2] < 0.0f || s1[2] < 0.0f || s2[2] < 0.0f) {          /* near plane: visible (test) */
            if (mode != 0 && s0[3] < 0.0f && s1[3] < 0.0f && s2[3] < 0.0f) { hid++; occ_st.frust++; }   /* behind */
            if (mode == 0) {                                               /* occluder clipped */
                float a[3] = { s0[4], s0[5], s0[3] }, b[3] = { s1[4], s1[5], s1[3] }, c[3] = { s2[4], s2[5], s2[3] };
#ifdef TELEM
                u32 r0 = rdtsc32(); rt_wind = 1; raster_clip(a, b, c); rt_wind = 0; DEV_WORK(occ_rast_cyc += rdtsc32() - r0);
#else
                rt_wind = 1; raster_clip(a, b, c); rt_wind = 0;   /* (governor no TSC pair per triangle in release) */
#endif
            }
            continue;
        }
        if (mode == 0) {
#ifdef TELEM
            u32 r0 = rdtsc32(); rt_wind = 1; raster(s0, s1, s2); rt_wind = 0; DEV_WORK(occ_rast_cyc += rdtsc32() - r0);
#else
            rt_wind = 1; raster(s0, s1, s2); rt_wind = 0;
#endif
        }
        else if (box_hidden(minf(s0[0], minf(s1[0], s2[0])), minf(s0[1], minf(s1[1], s2[1])),
                            maxf(s0[0], maxf(s1[0], s2[0])), maxf(s0[1], maxf(s1[1], s2[1])),
                            maxf(s0[2], maxf(s1[2], s2[2]))))
            hid++;
    }
    if (mode == 0) {
        u32 dt = rt_tsc() - t0;
        occ_st.rdraws++; occ_st.rtris += ntri;
        occ_st.cyc_r += dt; occ_st.c_bsp += dt; occ_bsp_cyc += dt;
    } else {
        occ_st.pdraws++; occ_st.ptris += ntri; occ_st.ptocc += hid;
        if (hid == ntri) occ_st.pdocc++;
        occ_st.cyc_t += rt_tsc() - t0;
    }
}

/* object bounding spheres (render list 0x2D1FDC, datum +0x50 centre, +0x5C radius) */
static void occ_objects(void)
{
    u32 t0 = rt_tsc();
    int n, i;
    if (!occ_valid || !OBJ_TAB) return;
    n = OBJ_N;
    if (n < 0 || n > 512) return;
    for (i = 0; i < n; i++) {
        u32 tab = *(const u32 *)(OBJ_TAB + 0x34);
        const float *o;
        float v[3], r, zn, ix, iy, iz;
        if (!tab) return;
        o = (const float *)(*(const u32 *)(tab + 8 + (OBJ_LIST[i] & 0xFFFF) * 12));
        if (!o) continue;
        r = o[0x5C / 4];
        if (!(r > 0.0f && r < 100.0f)) continue;
        occ_st.otests++;
        view(o + 0x50 / 4, v);
        zn = v[2] - r;
        if (zn < ZN) continue;                        /* camera inside / near: visible */
        iz = 1.0f / v[2];
        ix = v[0] * iz; iy = v[1] * iz;
        r = r / zn;                                   /* tangent half-size, conservative */
        if (box_hidden((ix - r - tx0) * sxk, (ty1 - iy - r) * syk, (ix + r - tx0) * sxk, (ty1 - iy + r) * syk, QK / zn))
            occ_st.occl++;
    }
    occ_st.cyc_t += rt_tsc() - t0;
}
