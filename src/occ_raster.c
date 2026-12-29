/* occ_raster.c - triangle raster into the depth buffer (span4 / raster), tile hi-Z, the test recorder, box_hidden.
 * Part of the C module: #included by src/occ.c (one translation unit; the shared types, globals and
 * helpers are declared there and in the files included before this one). */
#include "helpers.h"
OCC_HOT_BEGIN                              /* #1206 Slice D: the raster, hi-Z and box tests are the hot inner loops: -O2 */
/* raster: one triangle (screen x, y, q per vertex) into the buffer.
 *   - back faces skipped (Halo culls CCW = front faces are clockwise on screen, area > 0 here);
 *     dropping occluders is always safe, and a closed surface's front faces cover its back faces
 *   - triangles smaller than ~1/4 texel skipped (cover at most one texel centre; safe)
 *   - triangles whose bbox holds no texel centre inside the guard rect skipped before edge/q
 *     setup (#1067 B2: sub-texel / thin slivers between centres; exact - they would write no
 *     texel, the 1e-3 margin covering the row loop's 1e-4 edge slack, so no covered texel is
 *     ever dropped)
 *   - per row the covered span of texel centres is solved from the 3 edge equations (no per-
 *     texel inside tests; centres on a shared edge belong to both, as the old >= 0 test),
 *     q stepped in 24.8 fixed point
 * Same coverage rule (texel centre) and depth rule (q - bias, farthest over the texel) as
 * before. */
u32 occ_bf_skip, occ_tiny_skip;
u32 occ_wpos, occ_wneg;                   /* screen windings seen this frame (front-face detection) */
u32 occ_twosided;                         /* (emulator tests: no back-face skip) */
static float occ_tiny_min = 0.5f;         /* 0.5 level, 2.0 (1 texel) models */
#ifdef TELEM
float occ_tiny_bsp = 0.5f;                /* governor the level value (PC-pokeable float, x2 area units) */
#else
#define occ_tiny_bsp 0.5f                 /* #1280 (#136 S2): baked compile-time constant in release/playtest */
#endif
/* Raster target is the occluder buffer (rt_reset). */

#define TEXQ(x, y) ((u32)occ_zb[(y) * OW + (x)])
static u16 *rt_buf;
static u32 rt_wind;                       /* count windings (front-face detection) - level only:
                                           * -72 counted the normal-culled model tris (all one, the other,
                                           * winding) -> front flipped -> every BSP occluder skipped as a back face */
static int rt_x0, rt_x1 = OW - 1, rt_y0, rt_y1 = OH - 1, rt_stride = OW;
static inline void rt_reset(void) { rt_buf = occ_zb; rt_x0 = 0; rt_x1 = OW - 1; rt_y0 = 0; rt_y1 = OH - 1; rt_stride = OW; }
typedef float v4f __attribute__((vector_size(16)));
/* n groups of 4 texels from p: q (24.8, lane k = q + k dq) max-merged (MMX, unsigned via the 0x8000 flip) */
static inline void span4(u16 *p, int q, int n, const s32 *dq4)
{
    static const u16 k8000[4] = { 0x8000, 0x8000, 0x8000, 0x8000 };
    __asm__ volatile(
        "movd   %[q], %%mm0\n\t"
        "punpckldq %%mm0, %%mm0\n\t"
        "movq   %%mm0, %%mm1\n\t"
        "paddd  (%[d]), %%mm0\n\t"
        "paddd  8(%[d]), %%mm1\n\t"
        "movq   16(%[d]), %%mm2\n\t"
        "movq   (%[k]), %%mm6\n\t"
        "1:\n\t"
        "movq   %%mm0, %%mm3\n\t"
        "movq   %%mm1, %%mm4\n\t"
        "psrad  $8, %%mm3\n\t"
        "psrad  $8, %%mm4\n\t"
        "packssdw %%mm4, %%mm3\n\t"
        "movq   (%[p]), %%mm5\n\t"
        "pxor   %%mm6, %%mm5\n\t"
        "pmaxsw %%mm5, %%mm3\n\t"
        "pxor   %%mm6, %%mm3\n\t"
        "movq   %%mm3, (%[p])\n\t"
        "paddd  %%mm2, %%mm0\n\t"
        "paddd  %%mm2, %%mm1\n\t"
        "add    $8, %[p]\n\t"
        "dec    %[n]\n\t"
        "jnz    1b\n\t"
        "emms\n\t"
        : [p] "+r"(p), [n] "+r"(n)
        : [q] "r"(q - 0x800000), [d] "r"(dq4), [k] "r"(k8000)
        : "memory", "cc");
}
/* span4 + the span's last group (p2 != 0: 4 texels ending at the span's end, overlapping - max is
 * idempotent) in one asm block: constants loaded once, no second call */
static inline void span4t(u16 *p, int q, int n, u16 *p2, int q2, const s32 *dq4)
{
    static const u16 k8000[4] __attribute__((aligned(8))) = { 0x8000, 0x8000, 0x8000, 0x8000 };
    int q2b = q2 - 0x800000;
    __asm__ volatile(
        "movd   %[q], %%mm0\n\t"
        "punpckldq %%mm0, %%mm0\n\t"
        "movq   %%mm0, %%mm1\n\t"
        "paddd  (%[d]), %%mm0\n\t"
        "paddd  8(%[d]), %%mm1\n\t"
        "movq   16(%[d]), %%mm2\n\t"
        "movq   %[k], %%mm6\n\t"
        "1:\n\t"
        "movq   %%mm0, %%mm3\n\t"
        "movq   %%mm1, %%mm4\n\t"
        "psrad  $8, %%mm3\n\t"
        "psrad  $8, %%mm4\n\t"
        "packssdw %%mm4, %%mm3\n\t"
        "movq   (%[p]), %%mm5\n\t"
        "pxor   %%mm6, %%mm5\n\t"
        "pmaxsw %%mm5, %%mm3\n\t"
        "pxor   %%mm6, %%mm3\n\t"
        "movq   %%mm3, (%[p])\n\t"
        "paddd  %%mm2, %%mm0\n\t"
        "paddd  %%mm2, %%mm1\n\t"
        "add    $8, %[p]\n\t"
        "dec    %[n]\n\t"
        "jnz    1b\n\t"
        "test   %[p2], %[p2]\n\t"
        "jz     2f\n\t"
        "movd   %[q2], %%mm0\n\t"
        "punpckldq %%mm0, %%mm0\n\t"
        "movq   %%mm0, %%mm1\n\t"
        "paddd  (%[d]), %%mm0\n\t"
        "paddd  8(%[d]), %%mm1\n\t"
        "psrad  $8, %%mm0\n\t"
        "psrad  $8, %%mm1\n\t"
        "packssdw %%mm1, %%mm0\n\t"
        "movq   (%[p2]), %%mm5\n\t"
        "pxor   %%mm6, %%mm5\n\t"
        "pmaxsw %%mm5, %%mm0\n\t"
        "pxor   %%mm6, %%mm0\n\t"
        "movq   %%mm0, (%[p2])\n\t"
        "2:\n\t"
        "emms\n\t"
        : [p] "+r"(p), [n] "+r"(n)
        : [q] "r"(q - 0x800000), [q2] "m"(q2b), [p2] "r"(p2), [d] "r"(dq4), [k] "m"(*(const unsigned long long *)k8000)
        : "memory", "cc");
}
/* 1 if a texel centre lies in [lo - 1e-3, hi + 1e-3] inside the guard span [g0, g1].
 * Thin bboxes only (width < 0.998): the first centre >= lo - 1e-3 is the only candidate. */
static inline int centre1(float lo, float hi, int g0, int g1)
{
    int k = floori(lo - 0.501f) + 1;
    return k >= g0 && k <= g1 && (float)k <= hi - 0.499f;
}
static void raster(const float *a, const float *b, const float *c)
{
    float area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
    float ia, A[3], B[3], C[3], dqx, dqy, q0;
    int y0, y1, y;
    if (rt_wind) { if (area > 0.0f) occ_wpos++; else if (area < 0.0f) occ_wneg++; }   /* level triangles only */
    if (occ_twosided) { if (area < 0.0f) { const float *t = b; b = c; c = t; area = -area; } }   /* (tests) */
    else {
        area *= front;
        if (area <= 0.0f) { if (area < 0.0f) occ_bf_skip++; return; } /* back face / degenerate */
        if (front < 0.0f) { const float *t = b; b = c; c = t; }        /* (positive winding below) */
    }
    OCS(11, 1);
    if (area < occ_tiny_min) { occ_tiny_skip++; return; }             /* (area here = 2x real; per occluder kind) */
    {   /* pre-clip rejection (#1067 B2): one bbox pass (reused for y0/y1), then guard + no-centre
         * rejects before the edge/q setup. A bbox >= ~1 texel wide/tall always holds a centre in
         * that axis, so centre1 runs only for thin bboxes (bounded coords: the guard test above
         * it has already rejected bboxes clear of the guard rect). */
        float xlo = minf(a[0], minf(b[0], c[0])), xhi = maxf(a[0], maxf(b[0], c[0]));
        float ylo = minf(a[1], minf(b[1], c[1])), yhi = maxf(a[1], maxf(b[1], c[1]));
        if (xhi < (float)rt_x0 + 0.499f || xlo > (float)rt_x1 + 0.501f ||
            yhi < (float)rt_y0 + 0.499f || ylo > (float)rt_y1 + 0.501f) return;   /* no guard centre in bbox */
        if ((xhi - xlo < 0.998f && !centre1(xlo, xhi, rt_x0, rt_x1)) ||
            (yhi - ylo < 0.998f && !centre1(ylo, yhi, rt_y0, rt_y1))) { occ_tiny_skip++; return; }   /* between centres */
        y0 = clampi(floori(ylo - 0.5f), rt_y0, rt_y1);
        y1 = clampi(floori(yhi), rt_y0, rt_y1);
    }
    OCS(12, 1);
    /* E_i >= 0 inside for area > 0 */
    A[0] = b[1] - c[1]; B[0] = c[0] - b[0]; C[0] = b[0] * c[1] - b[1] * c[0];
    A[1] = c[1] - a[1]; B[1] = a[0] - c[0]; C[1] = c[0] * a[1] - c[1] * a[0];
    A[2] = a[1] - b[1]; B[2] = b[0] - a[0]; C[2] = a[0] * b[1] - a[1] * b[0];
    if (A[0] * a[0] + B[0] * a[1] + C[0] < 0.0f) { int k; for (k = 0; k < 3; k++) { A[k] = -A[k]; B[k] = -B[k]; C[k] = -C[k]; } }
    ia = 1.0f / area;
    dqx = (A[0] * a[2] + A[1] * b[2] + A[2] * c[2]) * ia;
    dqy = (B[0] * a[2] + B[1] * b[2] + B[2] * c[2]) * ia;
    q0 = (C[0] * a[2] + C[1] * b[2] + C[2] * c[2]) * ia;
    q0 *= 0.995f; dqx *= 0.995f; dqy *= 0.995f;
    q0 -= 0.5f * (fabsf_(dqx) + fabsf_(dqy));
    {   /* per edge the row bound as m * py + n (one divide per edge per triangle, not per row);
         * bounds stepped per row (adds), q in 24.8 fixed point stepped per row, the
         * no-clamp decision once per triangle, MMX for every span >= 4 texels (unaligned) */
        float lm[2] = { 0.0f, 0.0f }, lv[2] = { -1e30f, -1e30f }, hm[2] = { 0.0f, 0.0f }, hv[2] = { 1e30f, 1e30f }, py0, qrow, qmin, qmax, slack;
        int nl = 0, nh = 0, k, fast, dqi, zmark = (rt_buf == occ_zb);
        s32 dq4[6];
        for (k = 0; k < 3; k++) {
            if (A[k] > 1e-9f) { float ia_ = 1.0f / A[k]; if (nl < 2) { lm[nl] = -B[k] * ia_; lv[nl] = -C[k] * ia_ - 0.5f - 1e-4f; } nl++; }
            else if (A[k] < -1e-9f) { float ia_ = 1.0f / A[k]; if (nh < 2) { hm[nh] = -B[k] * ia_; hv[nh] = -C[k] * ia_ - 0.5f + 1e-4f; } nh++; }
            else {                                     /* horizontal edge: rows on its inside only */
                float yb = -C[k] / B[k] - 0.5f;        /* B py + C >= 0 */
                if (B[k] > 0.0f) { int t = floori(yb); if ((float)t < yb) t++; if (t > y0) y0 = t; }
                else { int t = floori(yb); if (t < y1) y1 = t; }
            }
        }
        if (y0 > y1 || nl > 2 || nh > 2) return;       /* (3 edges on one side: degenerate) */
        hiz_ok = 0;                                     /* tiles stale once the spans below write;
                                                         * every reject above wrote nothing */
        py0 = (float)y0 + 0.5f;
        lv[0] += lm[0] * py0; lv[1] += lm[1] * py0;     /* (padding: -1e30 / +1e30, slope 0) */
        hv[0] += hm[0] * py0; hv[1] += hm[1] * py0;
        /* q over the pixel centres the spans can reach: within the vertices' range + 1.5 texels of slope */
        slack = 1.5f * (fabsf_(dqx) + fabsf_(dqy));
        {
            float q1 = q0 + dqx * a[0] + dqy * a[1], q2 = q0 + dqx * b[0] + dqy * b[1], q3 = q0 + dqx * c[0] + dqy * c[1];
            qmin = minf(q1, minf(q2, q3)); qmax = maxf(q1, maxf(q2, q3));
        }
        fast = (qmin - slack >= 0.0f && qmax + slack <= 65535.0f);
        dqi = (int)(dqx * 256.0f);
        dq4[0] = 0; dq4[1] = dqi; dq4[2] = 2 * dqi; dq4[3] = 3 * dqi; dq4[4] = 4 * dqi; dq4[5] = 4 * dqi;
        qrow = q0 + dqy * py0 + dqx * 0.5f;
        {   /* row loop: the 4 edge bounds in one SSE register (left lv0 lv1, right -hv0 -hv1: one
             * max for all, one add to step), ceil / floor through +256 (no compares / branches), row pointer
             * and texel count in locals, a span's last 1-3 texels as one more MMX group ending at xr
             * (overlapping: max-merge is idempotent) */
            /* (+2^-14 on every bound, before the clamp: the +256 rounding below can never ADD a texel vs the exact
             * bounds; < the 1e-4 edge slack, so centres on a shared edge still go to both triangles) */
            v4f E = { lv[0] + 1.0f / 16384.0f, lv[1] + 1.0f / 16384.0f, -hv[0] + 1.0f / 16384.0f, -hv[1] + 1.0f / 16384.0f };
            const v4f M = { lm[0], lm[1], -hm[0], -hm[1] };
            const v4f LIM = { (float)rt_x0, (float)rt_x0, -(float)rt_x1, -(float)rt_x1 };
            const v4f K256 = { 256.0f, 256.0f, 256.0f, 256.0f };
            const int stride = rt_stride;
            u16 *rowp = rt_buf + (y0 - rt_y0) * stride - rt_x0;
            u32 pix = 0;
            for (y = y0; y <= y1; y++, qrow += dqy, rowp += stride) {
                v4f t = __builtin_ia32_maxps(E, LIM), u;
                int xl, xr, x, len;
                u16 *row = rowp;
                t = __builtin_ia32_maxps(t, __builtin_ia32_shufps(t, t, 0xB1));   /* (max lo, ., -min hi, .) */
                u = K256 - t;                                                     /* (256 - lo, ., 256 + hi, .) */
                E += M;
                xl = 256 - __builtin_ia32_cvttss2si(u);                           /* ceil(lo)  (lo >= rt_x0 >= 0) */
#ifdef __clang__                                                                   /* (clang has no movhlps builtin) */
                xr = __builtin_ia32_cvttss2si(__builtin_shufflevector(u, u, 2, 2, 2, 2)) - 256;
#else
                xr = __builtin_ia32_cvttss2si(__builtin_ia32_movhlps(u, u)) - 256; /* floor(hi) (hi <= rt_x1) */
#endif
                if (xl > xr) continue;                                            /* (also hi < 0) */
                len = xr - xl + 1;
                pix += (u32)len;
                if (zmark) zspan(y, xl, xr);
                if (fast) {
                    int qi = (int)((qrow + dqx * (float)xl) * 256.0f);
                    if (len >= 4) {
                        span4t(row + xl, qi, len >> 2, (len & 3) ? row + xr - 3 : 0, qi + (len - 4) * dqi, dq4);
                    } else
                        for (x = xl; x <= xr; x++, qi += dqi) {
                            u32 v = (u32)qi >> 8;
                            if (v > row[x]) row[x] = (u16)v;
                        }
                } else {
                    float qx = qrow + dqx * (float)xl;
                    for (x = xl; x <= xr; x++, qx += dqx) {
                        float qq = qx < 0.0f ? 0.0f : (qx > 65535.0f ? 65535.0f : qx);
                        u32 v = (u32)(int)qq;
                        if (v > row[x]) row[x] = (u16)v;
                    }
                }
            }
            occ_st.rpix += pix;
            OCS(15, (u32)(y1 - y0 + 1));
        }
    }
}

/* #1376 Slice 2: 4-level dual min+max Hi-Z mip pyramid (L1 128x72 -> L2 64x36 -> L3 32x18 -> L4 16x9).
 * Total: 12,240 u16 per plane x 2 planes = 48,960 B inside one 48 KiB (49,152 B, 4 KB-aligned)
 * RELOCATABLE_CPU allocation (`occ_hiz_pyr`, zero static .bss, released on map unload / main menu).
 * L3 (32x18 @ offset 11,520) aliases legacy hiz/hizx so occ_sky_rects / occ_clear_tiles ABI is intact. */
#define TS 8
#define TW (OW / TS)
#define TH (OH / TS)
#define HIZ_PYR_TEXELS 12240u                 /* 9216 + 2304 + 576 + 144 */
#define HIZ_PYR_BYTES  (HIZ_PYR_TEXELS * 4u)  /* 48,960 B actual (min + max planes) */
#define HIZ_PYR_ALLOC  (48u << 10)            /* 49,152 B (48 KiB, 4 KB-aligned) */
#define HIZ_L3_OFF     11520u                 /* L1 (9216) + L2 (2304) */
static u16 *hiz_min;                          /* L1..L4 min_q pyramid (12,240 u16) */
static u16 *hiz_max;                          /* L1..L4 max_q pyramid (12,240 u16) */
static u16 *hiz;                              /* L3 (32x18) alias: &hiz_min[11520] */
static u16 *hizx;                             /* L3 (32x18) alias: &hiz_max[11520] */

/* HIZ_PYR_BEGIN (tools/hosttest/occ_hiz_test.go compiles this block as is) */
static const u16 hiz_w[5]   = { 256u, 128u, 64u, 32u, 16u };
static const u16 hiz_off[5] = { 0u, 0u, 9216u, 11520u, 12096u };
static const u64 hiz_pyr_k8000 __attribute__((aligned(8))) = 0x8000800080008000ULL;

/* Fused 2x2 min+max downsample: src_mn/src_mx (sw x sh) -> dst_mn/dst_mx ((sw/2) x (sh/2)).
 * PIII MMX-ext/SSE1 only (pminsw/pmaxsw/pshufw/pxor/punpckldq/emms; zero SSE2, zero 64-bit div).
 * Preconditions: sw % 8 == 0, sh % 2 == 0, sw >= 8, sh >= 2 (zero scalar tail branches). */
__attribute__((noinline)) static void hiz_down2_mmx(const u16 *src_mn, const u16 *src_mx,
                                                    u16 *dst_mn, u16 *dst_mx, int sw, int sh)
{
    int y;
    uintptr_t st = (uintptr_t)sw * 2u;
    if (src_mn == src_mx) {
        /* L0 -> L1: single read of occ_zb produces both L1 min and L1 max in registers (5 GPRs). */
        for (y = 0; y < sh; y += 2) {
            const u16 *r0 = src_mn + y * sw;
            u16 *dn = dst_mn + (y >> 1) * (sw >> 1);
            u16 *dx = dst_mx + (y >> 1) * (sw >> 1);
            uintptr_t cnt = (uintptr_t)(sw >> 3);
            __asm__ volatile(
                "movq   %[k8], %%mm7\n\t"
                "1:\n\t"
                "movq   (%[r0]), %%mm0\n\t"
                "movq   8(%[r0]), %%mm1\n\t"
                "movq   (%[r0], %[st]), %%mm2\n\t"
                "movq   8(%[r0], %[st]), %%mm3\n\t"
                "pxor   %%mm7, %%mm0\n\t"
                "pxor   %%mm7, %%mm1\n\t"
                "pxor   %%mm7, %%mm2\n\t"
                "pxor   %%mm7, %%mm3\n\t"
                "movq   %%mm0, %%mm4\n\t"
                "movq   %%mm1, %%mm5\n\t"
                "pminsw %%mm2, %%mm0\n\t"
                "pminsw %%mm3, %%mm1\n\t"
                "pmaxsw %%mm2, %%mm4\n\t"
                "pmaxsw %%mm3, %%mm5\n\t"
                "pshufw $0xB1, %%mm0, %%mm2\n\t"
                "pshufw $0xB1, %%mm1, %%mm3\n\t"
                "pminsw %%mm2, %%mm0\n\t"
                "pminsw %%mm3, %%mm1\n\t"
                "pshufw $0x88, %%mm0, %%mm0\n\t"
                "pshufw $0x88, %%mm1, %%mm1\n\t"
                "punpckldq %%mm1, %%mm0\n\t"
                "pxor   %%mm7, %%mm0\n\t"
                "movq   %%mm0, (%[dn])\n\t"
                "pshufw $0xB1, %%mm4, %%mm2\n\t"
                "pshufw $0xB1, %%mm5, %%mm3\n\t"
                "pmaxsw %%mm2, %%mm4\n\t"
                "pmaxsw %%mm3, %%mm5\n\t"
                "pshufw $0x88, %%mm4, %%mm4\n\t"
                "pshufw $0x88, %%mm5, %%mm5\n\t"
                "punpckldq %%mm5, %%mm4\n\t"
                "pxor   %%mm7, %%mm4\n\t"
                "movq   %%mm4, (%[dx])\n\t"
                "add    $16, %[r0]\n\t"
                "add    $8, %[dn]\n\t"
                "add    $8, %[dx]\n\t"
                "dec    %[c]\n\t"
                "jnz    1b\n\t"
                : [r0] "+r"(r0), [dn] "+r"(dn), [dx] "+r"(dx), [c] "+r"(cnt)
                : [st] "r"(st), [k8] "m"(hiz_pyr_k8000)
                : "memory", "cc", "mm0", "mm1", "mm2", "mm3", "mm4", "mm5", "mm7");
        }
    } else {
        /* L1 -> L2 -> L3 -> L4: separate min & max planes (4 GPRs per inner loop). */
        for (y = 0; y < sh; y += 2) {
            const u16 *r0n = src_mn + y * sw;
            const u16 *r0x = src_mx + y * sw;
            u16 *dn = dst_mn + (y >> 1) * (sw >> 1);
            u16 *dx = dst_mx + (y >> 1) * (sw >> 1);
            uintptr_t cn = (uintptr_t)(sw >> 3);
            uintptr_t cx = cn;
            __asm__ volatile(
                "movq   %[k8], %%mm7\n\t"
                "1:\n\t"
                "movq   (%[r0]), %%mm0\n\t"
                "movq   8(%[r0]), %%mm1\n\t"
                "movq   (%[r0], %[st]), %%mm2\n\t"
                "movq   8(%[r0], %[st]), %%mm3\n\t"
                "pxor   %%mm7, %%mm0\n\t"
                "pxor   %%mm7, %%mm1\n\t"
                "pxor   %%mm7, %%mm2\n\t"
                "pxor   %%mm7, %%mm3\n\t"
                "pminsw %%mm2, %%mm0\n\t"
                "pminsw %%mm3, %%mm1\n\t"
                "pshufw $0xB1, %%mm0, %%mm4\n\t"
                "pshufw $0xB1, %%mm1, %%mm5\n\t"
                "pminsw %%mm4, %%mm0\n\t"
                "pminsw %%mm5, %%mm1\n\t"
                "pshufw $0x88, %%mm0, %%mm0\n\t"
                "pshufw $0x88, %%mm1, %%mm1\n\t"
                "punpckldq %%mm1, %%mm0\n\t"
                "pxor   %%mm7, %%mm0\n\t"
                "movq   %%mm0, (%[d])\n\t"
                "add    $16, %[r0]\n\t"
                "add    $8, %[d]\n\t"
                "dec    %[c]\n\t"
                "jnz    1b\n\t"
                : [r0] "+r"(r0n), [d] "+r"(dn), [c] "+r"(cn)
                : [st] "r"(st), [k8] "m"(hiz_pyr_k8000)
                : "memory", "cc", "mm0", "mm1", "mm2", "mm3", "mm4", "mm5", "mm7");
            __asm__ volatile(
                "movq   %[k8], %%mm7\n\t"
                "1:\n\t"
                "movq   (%[r0]), %%mm0\n\t"
                "movq   8(%[r0]), %%mm1\n\t"
                "movq   (%[r0], %[st]), %%mm2\n\t"
                "movq   8(%[r0], %[st]), %%mm3\n\t"
                "pxor   %%mm7, %%mm0\n\t"
                "pxor   %%mm7, %%mm1\n\t"
                "pxor   %%mm7, %%mm2\n\t"
                "pxor   %%mm7, %%mm3\n\t"
                "pmaxsw %%mm2, %%mm0\n\t"
                "pmaxsw %%mm3, %%mm1\n\t"
                "pshufw $0xB1, %%mm0, %%mm4\n\t"
                "pshufw $0xB1, %%mm1, %%mm5\n\t"
                "pmaxsw %%mm4, %%mm0\n\t"
                "pmaxsw %%mm5, %%mm1\n\t"
                "pshufw $0x88, %%mm0, %%mm0\n\t"
                "pshufw $0x88, %%mm1, %%mm1\n\t"
                "punpckldq %%mm1, %%mm0\n\t"
                "pxor   %%mm7, %%mm0\n\t"
                "movq   %%mm0, (%[d])\n\t"
                "add    $16, %[r0]\n\t"
                "add    $8, %[d]\n\t"
                "dec    %[c]\n\t"
                "jnz    1b\n\t"
                : [r0] "+r"(r0x), [d] "+r"(dx), [c] "+r"(cx)
                : [st] "r"(st), [k8] "m"(hiz_pyr_k8000)
                : "memory", "cc", "mm0", "mm1", "mm2", "mm3", "mm4", "mm5", "mm7");
        }
    }
    __asm__ volatile("emms" ::: "memory");
}

static void occ_hiz_build_pyr(const u16 *zb, u16 *hmin, u16 *hmax)
{
    hiz_down2_mmx(zb, zb, hmin + hiz_off[1], hmax + hiz_off[1], 256, 144);
    hiz_down2_mmx(hmin + hiz_off[1], hmax + hiz_off[1], hmin + hiz_off[2], hmax + hiz_off[2], 128, 72);
    hiz_down2_mmx(hmin + hiz_off[2], hmax + hiz_off[2], hmin + hiz_off[3], hmax + hiz_off[3], 64, 36);
    hiz_down2_mmx(hmin + hiz_off[3], hmax + hiz_off[3], hmin + hiz_off[4], hmax + hiz_off[4], 32, 18);
}

/* ceil(log2(span)) clamped to [1..4]; span >= 1 */
static inline int hiz_mip_level(int bw, int bh)
{
    int s = (bw > bh) ? bw : bh;
    if (s <= 2) return 1;
    if (s <= 4) return 2;
    if (s <= 8) return 3;
    return 4;
}

/* O(1) conservative multi-level Hi-Z query over [x0..x1]x[y0..y1] in L0 (256x144).
 * Returns 1 = 100% occluded (zero false hides), 0 = 100% visible (zero false early-outs),
 * or -1 = ambiguous (caller runs exact L0 MMX tile scan). */
static int hiz_query_pyr(int x0, int y0, int x1, int y1, u32 need,
                         const u16 *hmin, const u16 *hmax)
{
    int lv = hiz_mip_level(x1 - x0 + 1, y1 - y0 + 1);
    for (; lv >= 1; lv--) {
        int mx0 = x0 >> lv, mx1 = x1 >> lv, my0 = y0 >> lv, my1 = y1 >> lv;
        int w = (int)hiz_w[lv], mx, my, all_hid = 1;
        const u16 *mn = hmin + hiz_off[lv];
        const u16 *mxp = hmax + hiz_off[lv];
        for (my = my0; my <= my1; my++) {
            int row = my * w;
            for (mx = mx0; mx <= mx1; mx++) {
                if (mxp[row + mx] <= need) return 0; /* 100% open -> O(1) visible */
                if (mn[row + mx] <= need) all_hid = 0;
            }
        }
        if (all_hid) return 1; /* 100% occluded -> O(1) hidden */
        /* Ambiguous (min <= need < max): descend only if box stays compact (<= 4x4 texels at lv-1) */
        if ((mx1 - mx0) > 2 || (my1 - my0) > 2) break;
    }
    return -1;
}
/* HIZ_PYR_END */

void occ_hiz_build(void)
{
    CV_SCOPE(CV_HIZ);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 t0 = PF_R0(CULL), d;
    T0D_EV(4);
    if (!occ_valid) return;
    ZB_NEED();                            /* #1206 Slice D: the buffer clear is lazy */
    if (hiz_min) {
        occ_hiz_build_pyr(occ_zb, hiz_min, hiz_max);
        hiz_ok = 1;
    } else {
        hiz_ok = 0;
    }
    hiz_v2_ingest_zb(occ_zb);
    d = PF_CLOSE(CULL, t0);
    occ_st.c_hiz += d;
}

/* 1 if every texel of [x0..x1]x[y0..y1] is nearer than qn (tile hi-Z first) */
/* test recorder for the debug dump (screenshot writes occNNNN.bin): every box test of
 * the current window (type, result, screen box, nearest q), while occ_rec is set (asm: FULL stats) */
struct orec { u8 type, res; u16 pad; float x0, y0, x1, y1, q; };
struct orec *occ_rec;                       /* pool (asm), OREC_N entries */
#define OREC_N 16384
u32 occ_rec_n, occ_rec_on;
static u32 rtype;
static void rec(u32 type, u32 res, float x0, float y0, float x1, float y1, float q)
{
    struct orec *r;
    if (!occ_rec_on || !occ_rec || occ_rec_n >= OREC_N) return;
    r = occ_rec + occ_rec_n++;
    r->type = (u8)type; r->res = (u8)res; r->pad = 0; r->x0 = x0; r->y0 = y0; r->x1 = x1; r->y1 = y1; r->q = q;
}
static int box_hidden0(float fx0, float fy0, float fx1, float fy1, float qn);
static int box_hidden(float fx0, float fy0, float fx1, float fy1, float qn)
{
    int h = box_hidden0(fx0, fy0, fx1, fy1, qn);
    rec(rtype, (u32)h, fx0, fy0, fx1, fy1, qn);
    return h;
}
/* lane masks for a tile row of 8 texels: lanes >= c (left); right <= c is ~bh_lmask[c+1] */
#define L8(c) { (0 >= c) ? 0xFFFF : 0, (1 >= c) ? 0xFFFF : 0, (2 >= c) ? 0xFFFF : 0, (3 >= c) ? 0xFFFF : 0, \
                (4 >= c) ? 0xFFFF : 0, (5 >= c) ? 0xFFFF : 0, (6 >= c) ? 0xFFFF : 0, (7 >= c) ? 0xFFFF : 0 }
static const u16 bh_lmask[9][8] __attribute__((aligned(8))) = { L8(0), L8(1), L8(2), L8(3), L8(4), L8(5), L8(6), L8(7), L8(8) };
static const u16 bh_k7fff[4] __attribute__((aligned(8))) = { 0x7FFF, 0x7FFF, 0x7FFF, 0x7FFF };
static const u16 bh_k8000[4] __attribute__((aligned(8))) = { 0x8000, 0x8000, 0x8000, 0x8000 };
static int box_hidden0(float fx0, float fy0, float fx1, float fy1, float qn)
{
    int x0, x1, y0, y1, x, y, tx0, tx1, ty0, ty1, tx, ty;
    u32 need;
    if (fx1 < -2.0f || fy1 < -2.0f || fx0 > (float)OW + 2.0f || fy0 > (float)OH + 2.0f) { occ_st.frust++; return 1; }   /* outside the view frustum = invisible */
    x0 = clampi(floori(fx0) - 1, 0, OW - 1); x1 = clampi(floori(fx1) + 1, 0, OW - 1);
    y0 = clampi(floori(fy0) - 1, 0, OH - 1); y1 = clampi(floori(fy1) + 1, 0, OH - 1);
    qn = qn * 1.02f + 2.0f;                           /* margin: its own surface never hides it */
    if (qn >= 65535.0f) return 0;
    need = (u32)(int)qn;
    if (!hiz_ok || !hiz_min) {
        ZB_NEED();
        for (y = y0; y <= y1; y++) {
            const u16 *row = occ_zb + y * OW;
            for (x = x0; x <= x1; x++)
                if (row[x] <= need) return 0;
        }
        return 1;
    }
    {
        int q = hiz_query_pyr(x0, y0, x1, y1, need, hiz_min, hiz_max);
        if (q >= 0) return q;
    }
    tx0 = x0 / TS; tx1 = x1 / TS; ty0 = y0 / TS; ty1 = y1 / TS;
    /* pass 1 (tiles only): a tile whose NEAREST texel is not nearer than need -> every texel of
     * it in the box is open -> visible at once (most visible boxes end here, no texel reads) */
    for (ty = ty0; ty <= ty1; ty++)
        for (tx = tx0; tx <= tx1; tx++)
            if (hizx[ty * TW + tx] <= need) return 0;
    /* pass 2: tiles that are neither all nearer (hiz min > need) nor decided: the box's part of the tile,
     * MMX - rows max-flipped, columns outside the box forced to +max, min over rows and lanes */
    {
        const u16 nf = (u16)(need ^ 0x8000u);
        for (ty = ty0; ty <= ty1; ty++)
            for (tx = tx0; tx <= tx1; tx++) {
                int ax, bx, ay, by, nrow;
                u16 mn[4];
                const u16 *r;
                if (hiz[ty * TW + tx] > need) continue;    /* whole tile nearer */
                ax = tx * TS; bx = ax + TS - 1; ay = ty * TS; by = ay + TS - 1;
                if (ax < x0) ax = x0;
                if (bx > x1) bx = x1;
                if (ay < y0) ay = y0;
                if (by > y1) by = y1;
                r = occ_zb + ay * OW + tx * TS;
                nrow = by - ay + 1;
                __asm__ volatile(
                    "movq   (%[rm]), %%mm4\n\t"           /* right complement lanes 0-3 */
                    "movq   8(%[rm]), %%mm5\n\t"          /* right complement lanes 4-7 */
                    "pandn  (%[lm]), %%mm4\n\t"           /* keep = ~rm & lm (lanes 0-3) */
                    "pandn  8(%[lm]), %%mm5\n\t"          /* keep = ~rm & lm (lanes 4-7) */
                    "movq   %%mm4, %%mm6\n\t"
                    "movq   %%mm5, %%mm7\n\t"
                    "pandn  %[k7], %%mm6\n\t"           /* excluded lanes: 0x7FFF */
                    "pandn  %[k7], %%mm7\n\t"
                    "movq   %[k7], %%mm0\n\t"           /* running min (flipped) = +max */
                    "movq   %%mm0, %%mm1\n\t"
                    "1:\n\t"
                    "movq   (%[r]), %%mm2\n\t"
                    "movq   8(%[r]), %%mm3\n\t"
                    "pxor   %[k8], %%mm2\n\t"
                    "pxor   %[k8], %%mm3\n\t"
                    "pand   %%mm4, %%mm2\n\t"
                    "pand   %%mm5, %%mm3\n\t"
                    "por    %%mm6, %%mm2\n\t"
                    "por    %%mm7, %%mm3\n\t"
                    "pminsw %%mm2, %%mm0\n\t"
                    "pminsw %%mm3, %%mm1\n\t"
                    "add    $512, %[r]\n\t"               /* (OW * 2) */
                    "dec    %[n]\n\t"
                    "jnz    1b\n\t"
                    "pminsw %%mm1, %%mm0\n\t"
                    "pshufw $0x4E, %%mm0, %%mm1\n\t"
                    "pminsw %%mm1, %%mm0\n\t"
                    "pshufw $0xB1, %%mm0, %%mm1\n\t"
                    "pminsw %%mm1, %%mm0\n\t"
                    "movq   %%mm0, %[o]\n\t"
                    "emms\n\t"
                    : [r] "+r"(r), [n] "+r"(nrow), [o] "=m"(*(unsigned long long *)mn)   /* (n is decremented -> "+r"; k7 / k8 / o as */
                    : [lm] "r"(bh_lmask[ax - tx * TS]), [rm] "r"(bh_lmask[bx - tx * TS + 1]),           /* memory operands: 4 GPRs, builds at -Os / -O3) */
                      [k7] "m"(*(const unsigned long long *)bh_k7fff), [k8] "m"(*(const unsigned long long *)bh_k8000)
                    : "memory", "cc");
                if ((short)mn[0] <= (short)nf) return 0;   /* a texel in the box not nearer than need */
            }
    }
    return 1;
}
OCC_HOT_END
