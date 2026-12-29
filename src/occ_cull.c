/* occ_cull.c - level culling: BSP occluder ranges, undo log (occ_restore), tri_exact / tri_hidden, occ_cull_ranges.
 * Part of the C module: #included by src/occ.c (one translation unit; the shared types, globals and
 * helpers are declared there and in the files included before this one). */
#include "helpers.h"
#include "fctx.c"                    /* the window context fc_w, filled at window start (occ_restore_win) */
#define MAXR 1024
struct range { u16 *idx; u32 ntri; const u8 *vb; u32 stride; u32 vcount; u16 *cidx; u32 cn; };
static struct range *rng;
static u32 occ_rng_cap;
static u32 nrng;
static u32 occ_rng_peak, occ_rng_last_peak;
static u8 occ_rng_alpha[MAXR];            /* the range's shader is alpha tested (SEAM leaves those to stage 5) */
static mem_handle_t occ_h_rng;
MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 4u << 10, 8u << 10, 28u << 10, 0u, MEM_FLAG_USAGE_FLOOR | MEM_PRIO_DEFAULT, 0u, PQ_CULL);

static void occ_rng_rebind(void *base, uint32_t granted, void *ctx)
{
    u32 cap;
    (void)ctx;
    if (!base || granted < (u32)sizeof(struct range)) {
        rng = 0; occ_rng_cap = 0u; nrng = 0u;
#ifdef OCC_HYB
        hyb_snap_invalidate(0u);
#endif
        return;
    }
    cap = granted / (u32)sizeof(struct range);
    if (cap > MAXR) cap = MAXR;
    rng = (struct range *)base;
    occ_rng_cap = cap;
    if (nrng > cap) nrng = cap;
#ifdef OCC_HYB
    hyb_snap_invalidate(cap);
#endif
}

static __attribute__((unused)) void occ_cull_mem_release(void)
{
    mem_release(&occ_h_rng);
    rng = 0; occ_rng_cap = 0u; nrng = 0u;
}

static void occ_cull_mem_init(void)
{
    if (!occ_h_rng.id) {
        static const mem_client_desc_t d = {
            .contract = {
                .req = { 0xC11Au, 64u, 4u << 10, 8u << 10, 28u << 10, MEM_FLAG_USAGE_FLOOR | MEM_PRIO_DEFAULT, (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_DEGRADE, 0 },
                .step_bytes = 0u, .profile = (u8)MEM_PROFILE_CONTINUOUS, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
            },
            .fixed_hdr_bytes = 0u, .elem_bytes = (u32)sizeof(struct range), .grow_quantum = 4u << 10, .disk_max_bytes = 0u,
            .on_rebind = occ_rng_rebind, .ctx = 0, .client_id = 0xC11Au,
            .pf_stage = PQ_CULL, .domain = MEM_DOM_CPU_CACHE, .base_prio = MEM_PRIO_DEFAULT, .reserved = { 0, 0, 0 }
        };
        (void)mem_bind_client(&occ_h_rng, &d);
    } else {
        u32 live_n = occ_rng_last_peak ? occ_rng_last_peak : 1u;
        (void)mem_need(&occ_h_rng, live_n);
    }
}

OCC_HOT_BEGIN                              /* #1206 Slice D: -O2 up to the end of occ_cull_ranges */
/* ------------------------------------------------------------------------------------
 * CULLING
 *   occ_bsp_range  early occluder pass (asm walks BSP1's surface lists with 0x54010 at the
 *                    start of render_objects): rasterize + remember the range
 *   occ_cull_ranges after BSP1 was submitted (its indices are copied into the push buffer):
 *                    every remembered triangle that is hidden becomes degenerate (i,i,i) in
 *                    Halo's dynamic index buffer, so the later env passes skip its pixels;
 *                    the originals are logged and put back by occ_restore (end of frame /
 *                    next window), never left behind
 *   occ_sphere, occ_aabb: hidden tests for objects, lights, shadow volumes
 * ------------------------------------------------------------------------------------ */
struct ulog { u16 *p; u16 a, b, c, pad; };
struct ulog *occ_log;                 /* set by asm (pool), occ_log_cap entries */
u32 occ_log_cap, occ_log_n;
static u32 occ_log_peak;              /* #1206 Slice 4: per-frame peak entries for pf_lifetime_sample_t */

static const u8 *range_hidbytes(const struct range *g);
void occ_bsp_range(u16 *idx, u32 ntri, const u8 *vb, u32 stride, u32 alpha)
{
    CV_SCOPE(CV_WALK);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    T0D_EV(2);
    if (!occ_valid || !idx || !vb) return;
    if (nrng >= occ_rng_cap && nrng < MAXR && occ_h_rng.id) {
        u32 need_n = nrng + 64u;
        if (need_n > MAXR) need_n = MAXR;
        (void)mem_need(&occ_h_rng, need_n);
    }
    if (rng && nrng < occ_rng_cap) {
        rng[nrng].idx = idx; rng[nrng].ntri = ntri; rng[nrng].vb = vb; rng[nrng].stride = stride; rng[nrng].vcount = occ_vcount; rng[nrng].cidx = 0; rng[nrng].cn = 0;
        occ_rng_alpha[nrng] = alpha != 0;
        DET_WORK(t0d_ra[nrng] = alpha ? 1 : 0);
        if (!alpha && !hyb_used) d_osk = range_hidbytes(&rng[nrng]);   /* (#1206 Slice D: only the CPU raster reads it: occ_draw mode 0 returns early on a GPU depth) */
        nrng++;
    }
    occ_draw(idx, ntri, vb, stride, alpha ? 2 : 0);
    d_osk = 0;
}

/* occ_cb_c (#606 O3, was 45_occ_glue.asm occ_cb + occ_vbdesc): the 0x54010 callback for one BSP1
 * surface range. The asm stub keeps the callback contract (stdcall id/first/count/desc, ECX shader,
 * pushad + occ_xsave/occ_xrest, ret 0x10) and forwards here. Order and side effects match the asm:
 * the shader flags word is read first, count <= 0 / id -1 / no dynamic IB return before the vertex
 * descriptor is touched, occ_vcount is set (0 when > 0x10000) before the VB pointer checks, and a
 * negative format / stride sign-extends exactly as the movsx + unsigned compares did. */
void occ_cb_c(u32 id, u32 first, s32 count, u32 desc, u32 shader)
{
    u32 alpha = *(const u32 *)(shader + 0x28) & 1;    /* shader flags: bit 0 = alpha tested */
    u32 ib, vb;
    s16 fmt, stride;
    if (count <= 0 || id == 0xFFFFFFFFu) return;
    ib = *(const u32 *)0x27FBB0;
    if (!ib) return;
    if (!desc) return;
    fmt = *(const s16 *)desc;
    if ((u32)(s32)fmt > 11) return;
    stride = ((const s16 *)0x1E0AB4)[fmt];
    if ((u32)(s32)stride < 12) return;
    {   u32 vc = *(const u32 *)(desc + 4);
        occ_vcount = vc > 0x10000 ? 0 : vc;
    }
    vb = *(const u32 *)(desc + 0x10);
    if (!vb) return;
    vb = *(const u32 *)(vb + 4);
    if (!vb) return;
    occ_bsp_range((u16 *)((((const u32 *)0x27CBA8)[id * 3] + first) * 6 + *(const u32 *)(ib + 4)),
                  (u32)count, (const u8 *)(vb | 0x80000000u), (u32)(s32)stride, alpha);
}

/* safety: Halo's dynamic index buffer the log points into */
#define DYN_IB ((*(const u32 *)0x27FBB0) ? *(const u32 *)(*(const u32 *)0x27FBB0 + 4) : 0)
static u32 log_ib;
u32 occ_restore_drop;
u32 occ_early;                        /* early cull + compact lists valid */
void occ_restore(void)
{
    CV_SCOPE(CV_RESTORE);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 i;
    if (occ_log_n > occ_log_peak) occ_log_peak = occ_log_n;
    if (nrng > occ_rng_peak) occ_rng_peak = nrng;
#ifdef TELEM
    if (occ_log_n > occ_hwm[0]) occ_hwm[0] = occ_log_n;
    if (occ_log_n * (u32)sizeof(struct ulog) > occ_hwm_log) occ_hwm_log = occ_log_n * (u32)sizeof(struct ulog);
    if (nrng > occ_hwm[9]) occ_hwm[9] = nrng;
#endif
    occ_chk_i = 0;
    occ_early = 0;
    if (occ_log_n && (log_ib == 0 || DYN_IB != log_ib)) {   /* buffer replaced (map change): */
        occ_restore_drop++;                                  /* never write into it */
        occ_log_n = 0;
    }
    for (i = 0; i < occ_log_n; i++) { u16 *p = occ_log[i].p; p[0] = occ_log[i].a; p[1] = occ_log[i].b; p[2] = occ_log[i].c; }
    occ_log_n = 0;
#ifdef OCC_HYB
    hyb_snap();                           /* the window's occluder ranges (Halo's lists restored) for the next frame's GPU pass */
#endif
    nrng = 0;
}
/* window start (occ_collect, asm; its FIRST call, before any of occ_collect's gates, so it runs for every rendered window, BSP or not): the window
 * context first (gm_wb / 0x800E0 has copied the window params), then the undo of the last window. SEAM's window snapshot (seam_frame_begin)
 * runs in gm_sky after 0x800E0 uploads g_vsm_win. Not occ_restore itself: the Present call (occ_pub) restores too and must not fill. */
void occ_restore_win(void)
{
    fc_window();
    occ_restore();
}

/* exact triangle test, for level triangles whose BOX was not hidden (long thin ones
 * have boxes far bigger than themselves): every texel the triangle can touch, grown by one texel
 * (as the box rule: occluder texels are written from their centre), must be nearer than need.
 * qm is the triangle's nearest q with the box rule's margin already applied (tri_hidden0: qn * 1.02 + 2).
 * Texel centre p belongs to the grown triangle when every edge E_i(p) >= -1.5 (|A_i| + |B_i|)
 * (half a texel to touch the texel's square + one texel of growth). Rows are solved as spans;
 * tiles whose hi-Z min is nearer are skipped. */
static int tri_exact(const float *a, const float *b, const float *c, float qm, int bx0, int bx1, int by0, int by1)
{
    /* #1067 Wave 1 B1: the 3 grown edges are solved as one SSE1 vector per row (lane k = edge k,
     * lane 3 = padding: A = B = C = IA = 0, so it never binds lo/hi and its r = 0 is never < 0).
     * v4f + __builtin_ia32_* is this TU's SSE idiom (occ_raster.c span solve, tri_hidden0 minps/
     * maxps); the emitted instructions are the SSE1 mulps/addps/maxps/minps/cmpgtps/andps/orps/
     * andnps/shufps/movmskps set, no SSE2. The row span is a superset of the scalar solve's:
     * the slack is widened 2e-4 -> 1e-3 to cover SSE single-precision rounding of r and t against
     * the scalar x87 intermediates, so a row can only gain texels, never lose one (a visible
     * triangle is never marked occluded by the vector path). Non-finite edge data (inf/NaN from
     * degenerate projections) returns visible instead of solving: conservative, and it keeps NaN
     * out of the maxps/minps reductions, whose NaN propagation differs from the scalar compares. */
    float A[4] __attribute__((aligned(16))), B[4] __attribute__((aligned(16)));
    float C[4] __attribute__((aligned(16))), IA[4] __attribute__((aligned(16)));
    int y0, y1, y, k;
    u32 need;
    v4f vB, vC, vNIA, vSH, mPos, mNeg, mHor, kHi, pyv;
    const v4f zero = { 0.0f, 0.0f, 0.0f, 0.0f };
    float area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
    if (area > -1e-6f && area < 1e-6f) return 0;
    A[0] = b[1] - c[1]; B[0] = c[0] - b[0]; C[0] = b[0] * c[1] - b[1] * c[0];
    A[1] = c[1] - a[1]; B[1] = a[0] - c[0]; C[1] = c[0] * a[1] - c[1] * a[0];
    A[2] = a[1] - b[1]; B[2] = b[0] - a[0]; C[2] = a[0] * b[1] - a[1] * b[0];
    A[3] = B[3] = C[3] = IA[3] = 0.0f;
    if (A[0] * a[0] + B[0] * a[1] + C[0] < 0.0f) for (k = 0; k < 3; k++) { A[k] = -A[k]; B[k] = -B[k]; C[k] = -C[k]; }
    for (k = 0; k < 3; k++) C[k] += 1.5f * (fabsf_(A[k]) + fabsf_(B[k]));     /* grow */
    {   /* no divides per row; one divide for all three (1 / (A0 A1 A2)) when none is ~0 */
        float p01 = A[0] * A[1], p = p01 * A[2];
        if (fabsf_(A[0]) > 1e-9f && fabsf_(A[1]) > 1e-9f && fabsf_(A[2]) > 1e-9f && fabsf_(p) > 1e-30f) {
            float ip = 1.0f / p;
            IA[0] = A[1] * A[2] * ip; IA[1] = A[0] * A[2] * ip; IA[2] = p01 * ip;
        } else
            for (k = 0; k < 3; k++) IA[k] = (A[k] > 1e-9f || A[k] < -1e-9f) ? 1.0f / A[k] : 0.0f;
    }
    if (qm >= 65535.0f) return 0;
    need = (u32)(int)qm;
    y0 = clampi(floori(minf(a[1], minf(b[1], c[1]))) - 2, 0, OH - 1);
    y1 = clampi(floori(maxf(a[1], maxf(b[1], c[1]))) + 2, 0, OH - 1);
    if (y0 < by0) y0 = by0;                       /* only inside the box rule's texels (bbox +-1): */
    if (y1 > by1) y1 = by1;                       /* every texel the triangle can touch is in there */
    {   v4f vA = *(const v4f *)A, vIA = *(const v4f *)IA, eps = { 1e-9f, 1e-9f, 1e-9f, 1e-9f }, bad;
        vB = *(const v4f *)B; vC = *(const v4f *)C;
        /* finite guard: v * 0 is 0 for finite v, NaN for inf/NaN v (no fast-math in this TU) */
        bad = __builtin_ia32_cmpunordps(vA * zero, vA * zero);
        bad = __builtin_ia32_orps(bad, __builtin_ia32_cmpunordps(vB * zero, vB * zero));
        bad = __builtin_ia32_orps(bad, __builtin_ia32_cmpunordps(vC * zero, vC * zero));
        bad = __builtin_ia32_orps(bad, __builtin_ia32_cmpunordps(vIA * zero, vIA * zero));
        if (__builtin_ia32_movmskps(bad) & 7) return 0;
        mPos = __builtin_ia32_cmpgtps(vA, eps);            /* A > 1e-9: lane bounds lo */
        mNeg = __builtin_ia32_cmpgtps(-eps, vA);           /* A < -1e-9: lane bounds hi */
        mHor = __builtin_ia32_andnps(__builtin_ia32_orps(mPos, mNeg),
                                     __builtin_ia32_cmpeqps(vA, vA));   /* horizontal (A finite here) */
        kHi = __builtin_ia32_andnps(mNeg, (v4f){ (float)OW - 1.0f, (float)OW - 1.0f, (float)OW - 1.0f, (float)OW - 1.0f });
        vNIA = -vIA;
        /* per lane -0.5 - slack (A > 0), -0.5 + slack (A < 0), -0.5 (horizontal / padding) */
        vSH = (v4f){ -0.5f, -0.5f, -0.5f, -0.5f }
            + __builtin_ia32_andps(mNeg, (v4f){ 1e-3f, 1e-3f, 1e-3f, 1e-3f })
            - __builtin_ia32_andps(mPos, (v4f){ 1e-3f, 1e-3f, 1e-3f, 1e-3f });
        pyv = (v4f){ (float)y0 + 0.5f, (float)y0 + 0.5f, (float)y0 + 0.5f, (float)y0 + 0.5f };
    }
    for (y = y0; y <= y1; y++) {
        /* A (x + 0.5) + B py + C >= 0  =>  x >= -r IA - 0.5 - slack (A > 0), x <= -r IA - 0.5 + slack (A < 0),
         * r = B py + C; a horizontal lane with r < 0 empties the row. py steps by exactly 1.0f per row
         * (y + 0.5 is exact in single precision for y < OH), so pyv never drifts from the scalar py. */
        v4f r = vB * pyv + vC;
        v4f t = r * vNIA + vSH;
        v4f loC = __builtin_ia32_andps(t, mPos);                       /* non-lo lanes: 0, the scalar lo seed */
        v4f hiC = __builtin_ia32_orps(__builtin_ia32_andps(t, mNeg), kHi);   /* non-hi lanes: OW - 1, the scalar hi seed */
        float lo, hi;
        int xl, xr, x;
        const u16 *row;
        pyv += (v4f){ 1.0f, 1.0f, 1.0f, 1.0f };
        OCS(19, 1);
        if (__builtin_ia32_movmskps(__builtin_ia32_andps(__builtin_ia32_cmpgtps(zero, r), mHor)) & 7) continue;
        loC = __builtin_ia32_maxps(loC, __builtin_ia32_shufps(loC, loC, 0x4E));
        loC = __builtin_ia32_maxps(loC, __builtin_ia32_shufps(loC, loC, 0xB1));
        lo = loC[0];
        hiC = __builtin_ia32_minps(hiC, __builtin_ia32_shufps(hiC, hiC, 0x4E));
        hiC = __builtin_ia32_minps(hiC, __builtin_ia32_shufps(hiC, hiC, 0xB1));
        hi = hiC[0];
        if (lo > hi) continue;
        xl = floori(lo); if ((float)xl < lo) xl++;
        xr = floori(hi);
        if (xl < bx0) xl = bx0;
        if (xr > bx1) xr = bx1;
        row = occ_zb + y * OW;
        if (!hiz_ok) {
            ZB_NEED();
            for (x = xl; x <= xr; x++) if (row[x] <= need) return 0;
            continue;
        }
        {   /* per tile of the span: all nearer -> skip, nearest not nearer -> open texel: visible */
            const u16 *hz = hiz + (y >> 3) * TW, *hx = hizx + (y >> 3) * TW;
            for (x = xl; x <= xr; ) {
                int t = x >> 3, e = (t << 3) + 7;
                if (e > xr) e = xr;
                if (hz[t] > need) { x = e + 1; continue; }
                if (hx[t] <= need) return 0;
                OCS(18, (u32)(e - x + 1));
                for (; x <= e; x++) if (row[x] <= need) return 0;
            }
        }
    }
    return 1;
}

/* HIZ_MMX_BEGIN (tools/hosttest/occ_cull_hiz_mmx_test.go compiles this block as is) */
static const u64 hiz_kx __attribute__((aligned(8))) = 0x8000800080008000ULL;

/* #1289 (#1261 S2): PIII MMX/SSE1 4-tile unsigned hiz[] check (> need across [ty0..ty1]x[tx0..tx1]).
 * noinline guarantees clean x87 stack across call boundary; emms runs once only when MMX was used. */
__attribute__((noinline, optimize("O2"))) static int hiz_rect_all_gt(const u16 *hz, u32 ty0, u32 ty1, u32 tx0, u32 tx1, u32 need)
{
    u32 w = tx1 - tx0 + 1u, ty;
    int ok = 1;
    if (w >= 4u) {
        for (ty = ty0; ty <= ty1 && ok; ty++) {
            const u16 *p = hz + ty * TW + tx0;
            u32 n = w, t;
            __asm__ volatile(
                "movq   %[k], %%mm7\n\t"
                "movq   (%[p]), %%mm0\n\t"
                "pxor   %%mm7, %%mm0\n\t"
                "add    $8, %[p]\n\t"
                "sub    $4, %[n]\n\t"
                "1:\n\t"
                "cmp    $4, %[n]\n\t"
                "jb     2f\n\t"
                "movq   (%[p]), %%mm1\n\t"
                "pxor   %%mm7, %%mm1\n\t"
                "pminsw %%mm1, %%mm0\n\t"
                "add    $8, %[p]\n\t"
                "sub    $4, %[n]\n\t"
                "jmp    1b\n\t"
                "2:\n\t"
                "pshufw $0x4E, %%mm0, %%mm1\n\t"
                "pminsw %%mm1, %%mm0\n\t"
                "pshufw $0xB1, %%mm0, %%mm1\n\t"
                "pminsw %%mm1, %%mm0\n\t"
                "pxor   %%mm7, %%mm0\n\t"
                "movd   %%mm0, %[t]\n\t"
                : [p] "+r"(p), [n] "+r"(n), [t] "=&r"(t)
                : [k] "m"(hiz_kx)
                : "cc", "mm0", "mm1", "mm7");
            if ((t & 0xFFFFu) <= need) { ok = 0; break; }
            while (n--) { if (*p++ <= need) { ok = 0; break; } }
        }
        __asm__ volatile("emms" ::: "memory");
        return ok;
    }
    for (ty = ty0; ty <= ty1 && ok; ty++) {
        const u16 *p = hz + ty * TW + tx0;
        u32 n = w;
        while (n--) { if (*p++ <= need) { ok = 0; break; } }
    }
    return ok;
}
/* HIZ_MMX_END */

static int tri_hidden0(const u16 *t, const u8 *vb, u32 stride);
static int tri_hidden(const u16 *t, const u8 *vb, u32 stride)
{
#ifdef DETCTR                               /* (--det-ctr builds only: two stamps and two ledger scopes per triangle) */
    u32 c0 = PF_T0(CULL_TRI); int h; DEV_WORK(ocs_ph = 1; ocs[4]++);
    h = tri_hidden0(t, vb, stride);
    DEV_WORK(PF_ADD(CULL_TRI, pf_now() - c0));
    return h;
#else
    return tri_hidden0(t, vb, stride);
#endif
}
static int tri_hidden0(const u16 *t, const u8 *vb, u32 stride)
{
    rtype = 1;
    const float *s0 = vproj(vb, stride, t[0]), *s1 = vproj(vb, stride, t[1]), *s2 = vproj(vb, stride, t[2]);
    v4f va = *(const v4f *)s0, vb_ = *(const v4f *)s1, vc = *(const v4f *)s2;   /* (x, y, q, vz) rows, SSE */
    v4f mn = __builtin_ia32_minps(va, __builtin_ia32_minps(vb_, vc)), mx = __builtin_ia32_maxps(va, __builtin_ia32_maxps(vb_, vc));
    if (mn[2] < 0.0f) {
        OCS(5, 1);
        if (mx[3] < 0.0f) { occ_st.frust++; return 1; }   /* behind the camera (all view z < 0) */
        return 0;
    }
    {   /* the exact (grown) triangle test ALONE, limited to the box rule's texels (bbox +- 1): the box
         * test first cost ~200 instructions per triangle; restricted this way the exact test hides whenever the box
         * test would (its texels are a subset) and is as safe (they contain every texel the triangle can touch) */
        float qn = mx[2], x0 = mn[0], y0 = mn[1], x1 = mx[0], y1 = mx[1];
        int h;
        if (x1 < -2.0f || y1 < -2.0f || x0 > (float)OW + 2.0f || y0 > (float)OH + 2.0f) { occ_st.frust++; h = 1; OCS(5, 1); }
        else {
            /* floor via +64 truncation (values clamped to >= -8 first; the frustum test bounds the rest) */
            int bx0 = clampi((int)(maxf(x0, -8.0f) + 64.0f) - 65, 0, OW - 1), bx1 = clampi((int)(minf(x1, 2048.0f) + 64.0f) - 63, 0, OW - 1);
            int by0 = clampi((int)(maxf(y0, -8.0f) + 64.0f) - 65, 0, OH - 1), by1 = clampi((int)(minf(y1, 2048.0f) + 64.0f) - 63, 0, OH - 1);
            float qm = qn * 1.02f + 2.0f;
            h = 0;
            if (hiz_ok && qm < 65535.0f) {               /* tiles only: every tile of the box all nearer -> hidden */
                h = hiz_rect_all_gt(hiz, (u32)(by0 >> 3), (u32)(by1 >> 3), (u32)(bx0 >> 3), (u32)(bx1 >> 3), (u32)(int)qm);
            }
            if (h) OCS(6, 1);
            else {
#ifdef DETCTR
                u32 e0 = rdtsc32();
#endif
                h = tri_exact(s0, s1, s2, qm, bx0, bx1, by0, by1);
                OCS(9, rdtsc32() - e0);
                OCS(h ? 7 : 8, 1);
            }
        }
        if (occ_rec_on) rec(1, (u32)h, x0, y0, x1, y1, qn);
        return h;
    }
}

void occ_cull_ranges(void)
{
    CV_SCOPE(CV_RANGES);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 t0 = PF_R0(CULL), r, i;
    T0D_EV(15);
#ifdef OCC_HYB
    hyb_late_poll();                      /* a late GPU depth landed by now? (telemetry) */
#endif
    if (!occ_valid || !occ_log || !rng || occ_early) return;          /* done before BSP1 */
    if (occ_mism != occ_mism0 || occ_chk_i != nrng) return;   /* BSP1 drew other ranges: don't touch */
    if (occ_log_n == 0) log_ib = DYN_IB;
    else if (DYN_IB != log_ib) return;
    if (!log_ib) return;
    for (r = 0; r < nrng; r++) {
        u16 *ix = rng[r].idx;
        u32 n = rng[r].ntri > 20000 ? 20000 : rng[r].ntri;
        vc_bind(rng[r].vb, rng[r].stride);
        occ_st.ptris += n;
        for (i = 0; i < n; i++, ix += 3) {
            if (ix[0] == ix[1] && ix[1] == ix[2]) continue;      /* already degenerate */
            if (rng[r].vcount && (ix[0] >= rng[r].vcount || ix[1] >= rng[r].vcount || ix[2] >= rng[r].vcount)) continue;
            if (!tri_hidden(ix, rng[r].vb, rng[r].stride)) continue;
            if (occ_log_n >= occ_log_cap) goto done;
            occ_log[occ_log_n].p = ix; occ_log[occ_log_n].a = ix[0]; occ_log[occ_log_n].b = ix[1]; occ_log[occ_log_n].c = ix[2];
            occ_log_n++;
            ix[1] = ix[0]; ix[2] = ix[0];
            occ_st.ptocc++;
        }
    }
done:
    PF_R1(CULL, t0);
}
OCC_HOT_END

/* ---- occ_on_tick (#511, D-arch-156): ab_hotkey's one call per Present that decides g_occ_on. The main menu (map type 2) never runs the culler;
 * GEAA selected forces it on (as FRINGE: SEAM grows its edge set from the culler's walk); else the menu's OCCLUSION CULLING is applied when it changes
 * (so a telemetry poke of g_occ_on sticks) and once more when GEAA or the menu was just left. Inside ab_hotkey's pushad frame: no SSE / MMX. ---- */
u8 g_occ_on = 2;                                  /* 0 off, 1 cull, 2 cull + partial scissor (asm readers: 45_occ_glue, 46_sky, 61_stats, 62_telem) */
u8 g_occ_last = 1;                                /* set_occ last applied (0xFF on the menu: re-apply on the way out) */
u8 g_seam_occ;                                    /* the GEAA force was applied: re-apply set_occ when GEAA is left */
extern u8 set_occ, g_seam_menu;
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
void occ_on_tick(void)
{
    if (*(volatile u16 *)STK_MAP_TYPE == 2u) { g_occ_on = 0; g_occ_last = 0xFFu; return; }
    if (g_seam_menu) { g_occ_on = 2; g_seam_occ = 1; g_occ_last = set_occ; return; }
    if (set_occ != g_occ_last || g_seam_occ) { g_occ_last = set_occ; g_seam_occ = 0; g_occ_on = set_occ ? 2u : 0u; }
}
#pragma GCC pop_options

/* ---- Light-scissor helper slice (#606, O2): migrated from src/asm/45_occ_glue.asm
 * (.conv/.clamp2/.pix, .madd, and .tp/.clipp/.cint). Called under occ_xsave/occ_xrest. ---- */
struct lsc_plane { u32 axis_off; float sign; float off_scale; };

static s32 lsc_pix(float f, s32 org, s32 sz)
{
    f = minf(maxf(f, -1.0f), 2.0f);
    return org + (s32)(f * (float)sz);
}

static void lsc_clamp2(s32 *lo, s32 *hi, s32 a, s32 b)
{
    s32 x0 = clampi(*lo, a, b), x1 = clampi(*hi, a, b);
    if (x1 <= x0) {
        if (x0 >= b) x0 = b - 1;
        x1 = x0 + 1;
    }
    *lo = x0;
    *hi = x1;
}

/* bbox = {bx0, bx1, by0, by1}; frust = {tx0, tx1, ty0, ty1, tw, th}; vp = {X, Y, W, H}; rect = {x1, y1, x2, y2} */
s32 lsc_conv_rect(const float *bbox, const float *frust, const s32 *vp, s32 *rect)
{
    u32 area;
    rect[0] = lsc_pix((bbox[0] - frust[0]) / frust[4], vp[0], vp[2]) - 2;
    rect[2] = lsc_pix((bbox[1] - frust[0]) / frust[4], vp[0], vp[2]) + 3;
    rect[1] = lsc_pix((frust[3] - bbox[3]) / frust[5], vp[1], vp[3]) - 2;
    rect[3] = lsc_pix((frust[3] - bbox[2]) / frust[5], vp[1], vp[3]) + 3;
    lsc_clamp2(&rect[0], &rect[2], vp[0], vp[0] + vp[2]);
    lsc_clamp2(&rect[1], &rect[3], vp[1], vp[1] + vp[3]);
    area = (u32)(vp[2] * vp[3]);
    if (!area) return -1;
    return (s32)(((u32)(rect[2] - rect[0]) * (u32)(rect[3] - rect[1]) * 1000u) / area);
}

/* cbox = {cx0, cx1, cy0, cy1}; mb[i] = {x0, y0, x1, y1}; max_k = LSC_MK (8) */
void lsc_box_add(float *mb, u32 *mn, const float *cbox, u32 max_k)
{
    u32 n = *mn, i, j, bi = 0, bj = 1;
    float best = 3.40282347e+38f;
    float *dst = mb + n * 4u;
    dst[0] = cbox[0]; dst[1] = cbox[2]; dst[2] = cbox[1]; dst[3] = cbox[3];
    n++;
    if (n <= max_k) { *mn = n; return; }
    for (i = 0; i < max_k; i++) {
        const float *a = mb + i * 4u;
        float aa = (a[2] - a[0]) * (a[3] - a[1]);
        for (j = i + 1u; j <= max_k; j++) {
            const float *b = mb + j * 4u;
            float ux0 = minf(a[0], b[0]), uy0 = minf(a[1], b[1]);
            float ux1 = maxf(a[2], b[2]), uy1 = maxf(a[3], b[3]);
            float g = (ux1 - ux0) * (uy1 - uy0) - aa - (b[2] - b[0]) * (b[3] - b[1]);
            if (g < best) { best = g; bi = i; bj = j; }
        }
    }
    {
        float *a = mb + bi * 4u, *b = mb + bj * 4u, *last = mb + max_k * 4u;
        a[0] = minf(a[0], b[0]); a[1] = minf(a[1], b[1]);
        a[2] = maxf(a[2], b[2]); a[3] = maxf(a[3], b[3]);
        for (i = 0; i < 4u; i++) b[i] = last[i];
    }
    *mn = max_k;
}

/* 6-plane Sutherland-Hodgman clip of triangle in pa (3 verts x 3 floats) using scratch pb.
 * Even plane count leaves the clipped polygon in pa and returns its vertex count (0 = clipped out). */
u32 lsc_clip_poly(float *pa, float *pb, const struct lsc_plane *ltab, float rr)
{
    u32 n = 3u, p;
    float *in = pa, *out = pb;
    for (p = 0; p < 6u; p++) {
        u32 ax = ltab[p].axis_off >> 2, i, no = 0;
        float cs = ltab[p].sign, co = ltab[p].off_scale * rr;
        const float *prev = in + (n - 1u) * 3u;
        float fp = prev[ax] * cs + co;
        for (i = 0; i < n; i++) {
            const float *cur = in + i * 3u;
            float fc = cur[ax] * cs + co;
            if ((fc >= 0.0f) != (fp >= 0.0f)) {
                float t = fp / (fp - fc);
                float *dst = out + no * 3u;
                u32 q;
                for (q = 0; q < 3u; q++) dst[q] = prev[q] + t * (cur[q] - prev[q]);
                no++;
            }
            if (fc >= 0.0f) {
                float *dst = out + no * 3u;
                dst[0] = cur[0]; dst[1] = cur[1]; dst[2] = cur[2];
                no++;
            }
            prev = cur;
            fp = fc;
        }
        n = no;
        if (!n) return 0u;
        { float *tmp = in; in = out; out = tmp; }
    }
    return n;
}
