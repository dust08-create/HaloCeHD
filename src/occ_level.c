/* occ_level.c - early env cull: range bounds + chunk boxes cache, compact index lists (occ_sub / occ_sub3).
 * Part of the C module: #included by src/occ.c (one translation unit; the shared types, globals and
 * helpers are declared there and in the files included before this one). */
#include "helpers.h"
/* ------------------------------------------------------------------------------------
 * EARLY ENV CULL + COMPACT INDEX LISTS. Right after the occluder raster
 * (before render_sky, i.e. before BSP1 is drawn) every walked range is tested:
 *   - hidden triangles become degenerate in Halo's dynamic index buffer (undo-logged, as
 *     the post-BSP1 cull did) - covers any draw of a part of a range;
 *   - ranges with hidden triangles also get a COMPACT copy of their visible triangles in
 *     occ_cbuf, placed so that (copy - index buffer) % 6 == 0: a draw of exactly that range
 *     (BSP1 and every later two-stream env pass, asm o2_sub) is redirected to the copy with
 *     the visible count, via a temporary slot-table base; an all-hidden range is skipped.
 *     D3D copies the indices into the push buffer, so fewer indices = less CPU copy,
 *     push-buffer bandwidth and GPU index/setup work, in every pass.
 * A triangle is only "hidden" when OTHER occluders are nearer over its whole box (+margin),
 * so dropping it from BSP1 changes no pixel.
 * ------------------------------------------------------------------------------------ */
#define CMAX (32768u * 3u)               /* compact indices (u16), asm allocates CMAX + 8 */
#define HBITS 12
u16 *occ_cbuf;
u16 *occ_sub_ptr;                        /* out of occ_sub */
static u32 cpos;
static u16 htab[1u << HBITS];            /* range index + 1 */
static inline u32 hslot(const u16 *p) { return ((u32)p >> 1) * 2654435761u >> (32 - HBITS); }

/* RANGE BOUNDS: world AABB per BSP range (static geometry), cached by index pointer
 * and checked against its first indices (map change). Each frame a range is first classified
 * whole: hidden (box behind occluders / off screen) -> every triangle degenerate without tests;
 * certainly visible (its farthest point is nearer than the nearest occluder texel of every tile
 * it covers) -> no per-triangle tests at all. Only the rest is tested triangle by triangle. */
#define RB_BITS 11
struct rbox { u32 fp; u32 ntri; const u8 *vb; u16 i0, i1, i2, ok; float b[6], p0[3]; u32 tv; };   /* p0: map / data guard; fp: surface ID or A/B fingerprint; ok: valid bit + key mode */
typedef char rbox_size_check[(sizeof(struct rbox) == 60) ? 1 : -1];  /* (asm allocates RB_POOL) */
/* keyed by CONTENT (vertex buffer, count, first + last triangle's indices), not by where the range
 * sits in Halo's dynamic index buffer: the BSP lists are re-filled every frame in visibility order, so a range's
 * address shifts whenever the visible set changes (moving / turning) -> -78 rebuilt its bounds (a pass over
 * all its vertices) and lost its temporal bytes on every shift (HW: TC 0.0K in a firefight). */
struct rbox *occ_rbc;                     /* pool (asm), 1 << RB_BITS entries + TV_N bytes; zeroed here on a new index buffer */
#define rbc occ_rbc
static u32 rbc_ib;
/* TEMPORAL COHERENCE (CHC++-style, Mattausch et al. 2008): a level triangle found VISIBLE is not
 * tested again for 2-5 frames (staggered per triangle, so the re-tests spread over frames), it is simply drawn -
 * drawing is never wrong, a triangle that became hidden is culled a few frames late. Hidden triangles are tested
 * every frame (they must show the frame they become visible). Per triangle one byte: the frame number (mod 256)
 * until which it counts as visible; per range rbox.tv = offset + 1 into the byte pool (after the boxes). */
/* CHUNK BOUNDS (cluster culling, cf. Wihlidal GDC 2016): per 32 triangles of a range a world AABB,
 * classified like a whole range (hidden -> 32 triangles degenerate with one box test, certainly visible -> no
 * tests), only the undecided chunks are tested triangle by triangle. Stored after the range's temporal bytes:
 * aux = n bytes (rounded to 4) + ceil(n / 32) x 6 floats (empty box: b[0] > b[1] = always test). */
#define AUX_N 262144u                     /* (governor 128 -> 256 KB: 8-triangle chunks = 4 B a triangle) */
/* (recently-visible table VT_N x 8 B after the aux bytes) */
typedef char vt_layout_check[(sizeof(struct rbox) == 60 && AUX_N == 262144u) ? 1 : -1];
#define RB_POOL ((sizeof(struct rbox) << RB_BITS) + AUX_N + VT_N * 8u)
#define CH_T cht_cur                     /* governor runtime chunk size (occ_cht 8 / 16 / 32) */
u32 occ_cht = 8u, occ_chmin = 1u;         /* occ_chmin: classify a chunk only if >= 1/occ_chmin of it needs a test (0: always)
                                           * HW b30 (env cull pass / frame): 32 + always 1245 us (chunks hidden 11);
                                           * 8 + half 1191 (100); 8 + all-need-a-test 1041 us - same 1,780 hidden triangles */
static u32 cht_cur = 8u;
#define CH_F 6u                           /* floats per chunk record */
#define occ_tvis ((u8 *)(rbc + (1u << RB_BITS)))
static u32 tv_used;
u32 occ_tc_on = 1;                        /* (tests: 0 = every triangle every frame) */
u32 occ_ch_on = 1;                        /* (tests: 0 = no chunk boxes) */
u32 occ_osk_on = 1;                       /* (tests: 0 = rasterize hidden-last-frame occluder tris too) */
static void tv_reset(void) { u32 i; for (i = 0; i < (1u << RB_BITS); i++) rbc[i].tv = 0; tv_used = 0; }
#ifdef TELEM
u32 occ_rk_mode = 3, occ_cls_off, occ_rk_chk = 1;
u32 rk_look, rk_hit, rk_false, rk_fallback;
#define RK_MODE occ_rk_mode
#else
#define RK_MODE 3u
#endif
#define RK_SID 0x80000000u
/* Exact modes keep a snapshot only for ranges without a consecutive BSP identity.
 * AUX layout: [optional indices, padded to 4][stride, vcount][temporal bytes][chunk boxes].
 * tv still points at the temporal bytes, so the draw/occluder paths need no changes. */
static u32 range_copy(const struct rbox *e)
{
    return ((e->ok >> 1) == 2u || ((e->ok >> 1) == 3u && !(e->fp & RK_SID))) ? ((6u * e->ntri + 3u) & ~3u) : 0u;
}
static u8 *range_aux(struct rbox *e, const struct range *g, u32 n, float **chb)
{
    u32 cp = e ? range_copy(e) : 0u, sz = cp + 8u + ((n + 3u) & ~3u) + ((n + CH_T - 1u) / CH_T) * (CH_F * 4u);
    u8 *t;
    *chb = 0;
    if (!e || n > 20000u || sz > AUX_N) return 0;
    if (!e->tv) {
        u32 i, c, now = occ_frame_no;
        const u16 *ix = g->idx;
        float *bb;
        if (tv_used + sz > AUX_N) tv_reset();                /* full (map with many ranges): start over */
        t = occ_tvis + tv_used;
        if (cp) for (i = 0; i < 3u * n; i++) ((u16 *)t)[i] = ix[i];
        ((u32 *)(t + cp))[0] = g->stride; ((u32 *)(t + cp))[1] = g->vcount;
        e->tv = tv_used + cp + 8u + 1u; tv_used += sz;
        t = occ_tvis + e->tv - 1;
        for (i = 0; i < n; i++) t[i] = (u8)now;              /* expired: tested */
        bb = (float *)(t + ((n + 3u) & ~3u));
        for (c = 0; c * CH_T < n; c++, bb += CH_F) {          /* chunk boxes (static level geometry) */
            u32 k;
            for (k = 0; k < 1; k++) {
                u32 a_ = c * CH_T, b_ = a_ + CH_T, ok = 1;
                float *q = bb + 6 * k;
                if (b_ > n) b_ = n;
                q[0] = q[2] = q[4] = 1e30f; q[1] = q[3] = q[5] = -1e30f;
                for (i = 3 * a_; i < 3 * b_; i++) {
                    const float *p;
                    if (g->vcount && ix[i] >= g->vcount) { ok = 0; break; }
                    p = (const float *)(g->vb + (u32)ix[i] * g->stride);
                    q[0] = minf(q[0], p[0]); q[1] = maxf(q[1], p[0]);
                    q[2] = minf(q[2], p[1]); q[3] = maxf(q[3], p[1]);
                    q[4] = minf(q[4], p[2]); q[5] = maxf(q[5], p[2]);
                }
                if (!ok || !(q[0] <= q[1])) { q[0] = 1.0f; q[1] = 0.0f; }   /* unusable / empty: always test */
            }
        }
    }
    t = occ_tvis + e->tv - 1;
    if (!occ_tc_on && !occ_ch_on && !occ_osk_on) return 0;
    if (occ_ch_on) *chb = (float *)(t + ((n + 3u) & ~3u));
    return t;
}
/* the default key is the BSP surface run, not samples of a mutable IB.
 * / seam.c: one surface = one triangle. Stock 0x542F0 passes
 * bitset 0x30BE10 to 0x54280 -> 0x53E90: IDs are unique and ascending. The
 * 0x54010 walker emits one material per callback.
 * Thus last - first == ntri - 1 proves a consecutive run in O(1). Visibility gaps
 * fail that test. Match SEAM's tri_base mapping, only in the primary, non-mirror window.
 * Other windows/lists/ranges use a snapshot compare on candidate hits. */
static u32 range_sid(const struct range *g)
{
    u32 ib = DYN_IB, off, tb, nid, first;
    s32 k = *(volatile const s32 *)0x2D2B84;
    const u32 *ids;
    if (*(volatile const u32 *)0x2FC6C0 || !ib || (u32)g->idx < ib || k < 0 || k >= 0x3FF) return 0;
    off = (u32)g->idx - ib;
    if (off % 6u) return 0;
    off /= 6u; tb = *(volatile const u32 *)(0x27CBA8u + 12u * (u32)k);
    nid = *(volatile const u32 *)0x38BE10;
    if (nid > 0x10000u || off < tb || off - tb > nid || g->ntri > nid - (off - tb)) return 0;
    ids = (const u32 *)0x38BE14 + (off - tb); first = ids[0];
    if (first >= 0x100000u || ids[g->ntri - 1u] - first != g->ntri - 1u) return 0;
    return first | RK_SID;
}
/* Telem-only sampled A/B key; also a cheap bucket selector for exact fallback. */
#define RK_NS 16u
#define RK_MIX(h, v) ((h) = ((h) ^ (u32)(v)) * 0x9E3779B1u)
typedef u32 __attribute__((aligned(2), may_alias)) u32a;   /* (2 u16 indices as one word: rk_fullhash, the snapshot compare) */
static inline u32 range_fp(const struct range *g, u32 nt)
{
    const u16 *ix = g->idx;
    u32 cnt = 3u * nt, la = cnt - 3u, m = cnt - 1u, j, a = (u32)g->vb, b = 0x9E3779B1u, c = 0x85EBCA77u, h;
    RK_MIX(a, g->ntri); RK_MIX(a, g->stride); RK_MIX(a, g->vcount);
    RK_MIX(a, ix[0]); RK_MIX(a, ix[1]); RK_MIX(a, ix[2]);
    RK_MIX(a, ix[la]); RK_MIX(a, ix[la + 1]); RK_MIX(a, ix[la + 2]);
    for (j = 0; j < RK_NS; j += 2) { RK_MIX(b, ix[(j * m) >> 4]); RK_MIX(c, ix[((j + 1) * m) >> 4]); }   /* (3 independent multiply chains) */
    h = a * 0x85EBCA77u + b; h = (h ^ (h >> 15)) * 0xC2B2AE3Du + c; h ^= h >> 13;
    return h;
}
#ifdef TELEM
/* The 16-bit debug digest diagnoses the approximate A/B modes; it never accepts
 * an exact-mode hit. full mode uses its 32-bit digest only to choose a bucket. */
static u16 rk_full[1u << RB_BITS];                 /* (16 bits of the whole-list hash: the debug counter, 2^-16 odds; keeps the ptagent cave from filling up) */
static u32 rk_fullhash(const struct range *g, u32 nt)
{ DEV_SCOPE();
    const u16 *ix = g->idx;
    u32 i, c = 3u * nt, h = 2166136261u;
    h = (h ^ g->stride) * 16777619u; h = (h ^ g->vcount) * 16777619u; h = (h ^ g->ntri) * 16777619u;
    for (i = 0; i + 1 < c; i += 2) h = (h ^ *(const u32a *)(ix + i)) * 0x9E3779B1u;
    if (i < c) h = (h ^ ix[i]) * 0x9E3779B1u;
    h ^= h >> 15; h *= 0x85EBCA77u; h ^= h >> 13;
    return h;
}
#define RK_FULL16(g, nt) ((u16)(rk_fullhash((g), (nt)) >> 16))
#endif
/* slot of a range's content key; *hit = the entry holds this range; *fpo = the key to store on a miss */
static struct rbox *range_slot(const struct range *g, u32 *hit, u32 *fpo)
{
    const u16 *ix = g->idx;
    u32 nt = g->ntri, la = 3 * nt - 3, k, fp = 0;
    struct rbox *e;
    *hit = 0;
    if (!nt || nt > 20000u || !rbc) return 0;
    if (ix[0] == ix[1] && ix[1] == ix[2]) return 0;    /* (first triangle already degenerate: can't key it) */
    if (RK_MODE == 3u) {
        fp = range_sid(g);
#ifdef TELEM
        if (!fp) DEV_WORK(rk_fallback++);
#endif
    }
#ifdef TELEM
    if (occ_rk_mode == 2) {
        fp = rk_fullhash(g, nt);
        k = fp >> (32 - RB_BITS);
    } else if (occ_rk_mode == 1) {                     /* the key: last triangle's first 2 indices, its own hash */
        u32 hk = (u32)g->vb ^ ((u32)ix[0] * 0x9E3779B1u) ^ ((u32)ix[1] << 11) ^ ((u32)ix[2] << 22) ^ (g->ntri * 0x85EBCA77u) ^ ((u32)ix[la] << 5);
        fp = (u32)ix[la] | ((u32)ix[la + 1] << 16);
        k = (hk * 2654435761u) >> (32 - RB_BITS);
    } else
#endif
    {
        if (!fp) fp = range_fp(g, nt) & ~RK_SID;
        k = ((fp ^ (u32)g->vb ^ g->ntri * 0x85EBCA77u) * 2654435761u) >> (32 - RB_BITS);
    }
    *fpo = fp;
    e = &rbc[k];
#ifdef TELEM
    DEV_WORK(rk_look++);
#endif
    if ((e->ok >> 1) == RK_MODE && e->tv && e->vb == g->vb && e->ntri == g->ntri && e->i0 == ix[0] && e->i1 == ix[1] && e->i2 == ix[2] && e->fp == fp) {
        const float *p = (const float *)(g->vb + (u32)e->i0 * g->stride);
        const u32 *meta = (const u32 *)(occ_tvis + e->tv - 1u - 8u);
        u32 cp = range_copy(e), i;
        if (meta[0] != g->stride || meta[1] != g->vcount) return e;
        if (cp) {                                        /* 2 indices a compare (same verdict) */
            const u16 *saved = (const u16 *)((const u8 *)meta - cp);
            for (i = 0; i + 1 < 3u * nt; i += 2) if (*(const u32a *)(saved + i) != *(const u32a *)(ix + i)) return e;
            if (i < 3u * nt && saved[i] != ix[i]) return e;
        }
        if (p[0] == e->p0[0] && p[1] == e->p0[1] && p[2] == e->p0[2]) {
            *hit = 1;
#ifdef TELEM
            DEV_WORK(rk_hit++; if (occ_rk_chk && rk_full[k] != RK_FULL16(g, nt)) rk_false++);
#endif
        }
    }
    return e;
}
/* for the occluder raster (before this frame's cull): the range's per-triangle bytes, if any */
static const u8 *range_hidbytes(const struct range *g)
{
    u32 hit, fp;
    struct rbox *e;
    if (!occ_osk_on || rbc_ib != DYN_IB) return 0;
    e = range_slot(g, &hit, &fp);
    return (hit && (e->ok & 1u) && e->tv) ? occ_tvis + e->tv - 1 : 0;
}
static struct rbox *range_box(const struct range *g)
{
    const u16 *ix = g->idx;
    u32 i, n, nt = g->ntri > 20000 ? 20000 : g->ntri, hit, fp;
    struct rbox *e = range_slot(g, &hit, &fp);
    if (!e) return 0;
    if (hit) return (e->ok & 1u) ? e : 0;
    occ_st.rbmiss++;
    e->vb = g->vb; e->ntri = g->ntri; e->ok = RK_MODE << 1; e->tv = 0;   /* (its old bytes leak until a reset) */
    e->i0 = ix[0]; e->i1 = ix[1]; e->i2 = ix[2]; e->fp = fp;
#ifdef TELEM
    DEV_WORK(if (occ_rk_chk) rk_full[e - rbc] = RK_FULL16(g, nt));
#endif
    if (g->vcount && e->i0 >= g->vcount) { e->vb = 0; return 0; }
    {   const float *p = (const float *)(g->vb + (u32)e->i0 * g->stride); e->p0[0] = p[0]; e->p0[1] = p[1]; e->p0[2] = p[2]; }
    n = nt;
    e->b[0] = e->b[2] = e->b[4] = 1e30f; e->b[1] = e->b[3] = e->b[5] = -1e30f;
    for (i = 0; i < 3 * n; i++) {
        const float *p;
        if (g->vcount && ix[i] >= g->vcount) return 0;
        p = (const float *)(g->vb + (u32)ix[i] * g->stride);
        if (!(p[0] > -1e5f && p[0] < 1e5f && p[1] > -1e5f && p[1] < 1e5f && p[2] > -1e5f && p[2] < 1e5f)) return 0;
        e->b[0] = minf(e->b[0], p[0]); e->b[1] = maxf(e->b[1], p[0]);
        e->b[2] = minf(e->b[2], p[1]); e->b[3] = maxf(e->b[3], p[1]);
        e->b[4] = minf(e->b[4], p[2]); e->b[5] = maxf(e->b[5], p[2]);
    }
    e->ok |= 1u;
    { float *chb; range_aux(e, g, nt, &chb); } /* metadata/snapshot must exist even for a wholly visible range */
    return e;
}
/* 0 = test per triangle, 1 = all hidden, 2 = all certainly visible (the unused screen-rect output is gone) */
static u32 range_class(const float *b)
{
    float o[6], x0, y0, x1, y1, qf;
    u32 n = box8(b, o);                                 /* SSE1 corners (bit-identical to the scalar loop) */
    int tx0_, tx1_, ty0_, ty1_, tx, ty;
    if (n) return n == 1u;                              /* 1: wholly behind the camera; 2: crosses the near plane */
    x0 = o[0]; y0 = o[1]; x1 = o[2]; y1 = o[3]; qf = o[5];
    rtype = 1;
    if (box_hidden0(x0, y0, x1, y1, o[4])) return 1;
    if (!hiz_ok) return 0;
    if (x0 < -2.0f || y0 < -2.0f || x1 > (float)OW + 2.0f || y1 > (float)OH + 2.0f) return 0;   /* (keep per-tri frustum culling) */
    tx0_ = clampi(floori(x0) - 1, 0, OW - 1) / TS; tx1_ = clampi(floori(x1) + 1, 0, OW - 1) / TS;
    ty0_ = clampi(floori(y0) - 1, 0, OH - 1) / TS; ty1_ = clampi(floori(y1) + 1, 0, OH - 1) / TS;
    for (ty = ty0_; ty <= ty1_; ty++)
        for (tx = tx0_; tx <= tx1_; tx++)
            if ((float)hizx[ty * TW + tx] >= qf) return 0;  /* an occluder texel may be in front */
    return 2;
}

static void cull_early_impl(void)
{
    FR_SCOPE(cull_early_impl);
    u32 t0 = PF_R0(CULL), r, i, ib, d;
    occ_early = 0;
    if (!occ_valid || !occ_log || !occ_cbuf) return;
    if (occ_mism != occ_mism0) return;
    ib = DYN_IB;
    if (!ib || (ib & 1)) return;
    if (!rbc) return;
    if (rbc_ib != ib) { memset(rbc, 0, sizeof(struct rbox) << RB_BITS); rbc_ib = ib; tv_used = 0; }
    if (occ_cht != cht_cur && (occ_cht == 8u || occ_cht == 16u || occ_cht == 32u)) { tv_reset(); cht_cur = occ_cht; }   /* governor */
    if (occ_log_n == 0) log_ib = ib;
    else if (ib != log_ib) return;
    {
        memset(htab, 0, sizeof htab);
        d = ((u32)occ_cbuf - ib) % 6u;                     /* even - even: 0, 2 or 4 */
        cpos = ((6u - d) % 6u) / 2u;
    }
    for (r = 0; r < nrng; r++) {
        u16 *ix = rng[r].idx, *ix0 = ix;
        const u8 *vb = rng[r].vb;
        u32 n = rng[r].ntri > 20000 ? 20000 : rng[r].ntri, hid = 0, vis = 0, c0 = cpos, room, cls = 0, newh = 0;
        u32 st = rng[r].stride, vlim = rng[r].vcount ? rng[r].vcount : 0x10000u, tc = occ_tc_on, nskip = 0, pf, dcl;
        u16 *cp;
        struct rbox *bx = range_box(&rng[r]);
        u8 *tv = 0, now = (u8)occ_frame_no;
        float *chb = 0;
        u32 ccls = 0;
        if (bx) cls = range_class(bx->b);
#ifdef TELEM
        DEV_WORK(if (occ_cls_off) cls = 0);                        /* A/B: no range / chunk classification, per-triangle test only */
#endif
        if (cls != 2) tv = range_aux(bx, &rng[r], n, &chb);   /* (also hidden ranges - their stamps) */
        if (cls == 1) chb = 0;
#ifdef TELEM
        DEV_WORK(if (occ_cls_off) chb = 0);
#endif
        if (cls == 1) occ_st.rhid++;
        else if (cls == 2) occ_st.rvis++;
        room = (cpos + 3u * n + 3u <= CMAX && n == rng[r].ntri) ? 1 : 0;
        cp = occ_cbuf + cpos;
        vc_cur++;
        occ_st.ptris += n;
        pf = (occ_pf & 1) && cls == 0;                     /* (per range, not per triangle) */
        dcl = cls;                                         /* cls | ccls - chunk boxes exist only when cls is 0 */
#ifdef TELEM
        /* (T0d M4a upside): per CH_T-triangle group, closed at the next group's start and after the loop:
         * class of its box test, visible triangles, tri_hidden calls (ocs[4]), CPU of tri_hidden + classification,
         * frustum rejects (ocs[5]) */
        u32 t0u = T0D_UPON, g_vis = 0, g_t = ocs[4], g_c = pf_cyc[PQ_CULL_TRI] + ocs[14], g_f = ocs[5];
#else
        const u32 t0u = 0;
#endif
        /* a CERTAINLY VISIBLE range (cls 2: no tests, no stamps, no prefetch) only changes anything if it holds a
         * degenerate triangle (hid > 0 -> a compact copy without it): without one, the loop below would just count n visible
         * triangles and drop its copy - skip it (same result, same counters) */
        if (cls == 2 && !t0u) {
            for (i = 0; i < n && !(ix[3 * i] == ix[3 * i + 1] && ix[3 * i + 1] == ix[3 * i + 2]); i++) ;
            if (i == n) { vis = n; goto range_done; }
        }
        for (i = 0; i < n; i++, ix += 3) {
            int h;
#ifdef TELEM
            if (t0u && i && (i & (CH_T - 1)) == 0) { DEV_SCOPE();
                t0d_chunk(ccls, vis - g_vis, ocs[4] - g_t, pf_cyc[PQ_CULL_TRI] + ocs[14] - g_c, CH_T, ocs[5] - g_f);
                g_vis = vis; g_t = ocs[4]; g_c = pf_cyc[PQ_CULL_TRI] + ocs[14]; g_f = ocs[5];
            }
#endif
            if (chb && (i & (CH_T - 1)) == 0) {            /* next chunk: classify its box */
                const float *cb_ = chb + CH_F * (i / CH_T);
                u32 need = CH_T, e_ = i + CH_T < n ? i + CH_T : n, k_, chm = occ_chmin;
                if (tc && tv && chm) {                     /* governor mostly recently-visible (skipped anyway): no box test */
                    for (need = 0, k_ = i; k_ < e_; k_++)  /* chm 1 (default) only asks 'all need a test': stop at a skip */
                        if ((signed char)(u8)(tv[k_] - now) <= 0) need++; else if (chm == 1u) { need = 0; break; }
                }
                if (chm && need * chm < e_ - i) { ccls = 0; dcl = 0; goto chunk_done; }
#ifdef TELEM
                u32 k0 = rdtsc32();
#endif
                ccls = cb_[0] <= cb_[1] ? range_class(cb_) : 0;
                OCS(13, 1); OCS(14, rdtsc32() - k0);
                if (ccls == 1) occ_st.chid++; else if (ccls == 2) occ_st.cvis++;
                dcl = ccls;
            }
chunk_done:
            if (pf && i + OCC_PFD < n && !(tv && (signed char)(u8)(tv[i + OCC_PFD] - now) > 0)) {   /* governor prefetch */
                const u16 *tp = ix + 3 * OCC_PFD;
                __builtin_prefetch(vb + (u32)tp[0] * st); __builtin_prefetch(vb + (u32)tp[1] * st); __builtin_prefetch(vb + (u32)tp[2] * st);
            }
            if (ix[0] == ix[1] && ix[1] == ix[2]) { h = 2; goto drop; }
            if (dcl == 2) h = 0;
            else if (dcl == 1) h = 1;
            else if (ix[0] >= vlim || ix[1] >= vlim || ix[2] >= vlim) h = 0;   /* (an index outside the range's vertices: drawn as is;
                                                                                * vlim 0x10000 when vcount is 0) */
            else if (tc && tv && (signed char)(u8)(tv[i] - now) > 0) { h = 0; nskip++; }   /* recently visible */
            else {
                h = tri_hidden(ix, vb, st);
                if (tv) tv[i] = h ? now : (u8)(now + 3u + ((i * 7u + r) % 6u));   /* visible: skip 3-8 frames */
            }
            if (h && tv) tv[i] = now;                     /* hidden this frame (also whole range / chunk) */
            if (h && occ_log_n < occ_log_cap) {
                occ_log[occ_log_n].p = ix; occ_log[occ_log_n].a = ix[0]; occ_log[occ_log_n].b = ix[1]; occ_log[occ_log_n].c = ix[2];
                occ_log_n++;
                ix[1] = ix[0]; ix[2] = ix[0];
                newh++;
drop:                                                     /* (h 2: already degenerate) */
                if (!hid && room) {                       /* the first dropped triangle: now the copy is needed - */
                    u32 k_;                                /* its visible prefix (triangles 0 .. i - 1, unchanged) first */
                    for (k_ = 0; k_ < 3u * i; k_++) cp[k_] = ix0[k_];
                    cp += 3u * i;
                }
                hid++;
                continue;
            }
            if (room && hid) { cp[0] = ix[0]; cp[1] = ix[1]; cp[2] = ix[2]; cp += 3; }   /* (copied only once one dropped) */
            vis++;
        }
        occ_st.tskip += nskip; occ_st.ptocc += newh;
range_done:
#ifdef TELEM
        if (t0u && n) t0d_chunk(ccls, vis - g_vis, ocs[4] - g_t, pf_cyc[PQ_CULL_TRI] + ocs[14] - g_c, n - ((n - 1u) & ~(CH_T - 1u)), ocs[5] - g_f);
#endif
        rng[r].cidx = 0; rng[r].cn = 0;
        if (room && hid) {
            u32 k = hslot(rng[r].idx), m;
            for (m = 0; m < (1u << HBITS); m++, k = (k + 1) & ((1u << HBITS) - 1)) {
                if (htab[k] == 0) { htab[k] = (u16)(r + 1); break; }
                if (htab[k] == r + 1) break;                                         /* (re-run: itself) */
                if (rng[htab[k] - 1].idx == rng[r].idx) { m = 1u << HBITS; break; }   /* first one wins */
            }
            if (m < (1u << HBITS)) { rng[r].cidx = occ_cbuf + c0; rng[r].cn = vis; cpos = c0 + 3u * vis; }
            else cpos = c0;
        } else {
            cpos = c0;
        }
    }
    occ_early = nrng ? 1 : 0;                  /* (none walked: the post-BSP1 cull) */
    d = PF_CLOSE(CULL, t0);
    occ_st.c_env += d;
    OCS(16, d);
}
void occ_cull_early(void) { CV_SCOPE(CV_EARLY); T0D_EV(5); cull_early_impl(); }

/* a draw of (idx, ntri): -1 = not ours (draw as is), else visible count; occ_sub_ptr = copy */
s32 occ_sub(const u16 *idx, u32 ntri)
{
    CV_SCOPE(CV_SUB);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 k, m;
    T0D_EV(16);
    if (!occ_early) return -1;
    k = hslot(idx);
    for (m = 0; m < (1u << HBITS); m++, k = (k + 1) & ((1u << HBITS) - 1)) {
        u32 e = htab[k];
        if (!e) return -1;
        if (rng[e - 1].idx == idx) {
            if (rng[e - 1].ntri != ntri || !rng[e - 1].cidx) return -1;
            occ_sub_ptr = rng[e - 1].cidx;
            occ_st.sdraws++;
            occ_st.ssaved += ntri - rng[e - 1].cn;
            if (rng[e - 1].cn == 0) occ_st.sskip++;
            return (s32)rng[e - 1].cn;
        }
    }
    return -1;
}

/* the same for the single-stream draws 0x7A3D0 (light + shadow receiver passes):
 * left them on the full list with degenerate triangles (vertex + setup cost each). */
s32 occ_sub3(const u16 *idx, u32 ntri)
{
    CV_SCOPE(CV_SUB);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 d = occ_st.sdraws, k = occ_st.sskip, v = occ_st.ssaved;
    s32 r = occ_sub(idx, ntri);
    if (r >= 0) {
        occ_st.l3draws++; occ_st.l3saved += occ_st.ssaved - v; if (occ_st.sskip != k) occ_st.l3skip++;
        occ_st.sdraws = d; occ_st.sskip = k; occ_st.ssaved = v;
    }
    return r;
}
