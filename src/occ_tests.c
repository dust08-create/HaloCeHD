/* occ_tests.c - object-level tests: temporal visible skip (vt), sphere / light / shadow box / aabb / object, partial occlusion rects, sky rects.
 * Part of the C module: #included by src/occ.c (one translation unit; the shared types, globals and
 * helpers are declared there and in the files included before this one). */
#include "helpers.h"
/* TEMPORAL SKIP FOR OBJECT-LEVEL TESTS (as for level triangles): an object / model part /
 * light / shadow found VISIBLE is not tested again for 3-8 frames (staggered by key), it is drawn. Always safe
 * (drawing is never wrong; something that went behind a wall is culled a few frames late). Hidden ones are tested
 * every frame. Table in the range pool (after the aux bytes): key (never 0) + frame it counts visible until. */
struct vte { u32 key, until; };
struct rbox;
extern struct rbox *occ_rbc;
#define VT_N 4096u
u32 occ_vt_on = 1;                        /* Object-level visibility skip is always on. Poke occ_vt_on = 0 to test every
 * frame in emulator scenes. Assembly does not write this test override. Visible objects becoming hidden can remain drawn
 * for up to eight frames. */
#define VT_TAB ((struct vte *)((u8 *)occ_rbc + (60u << 11) + 262144u))   /* (RB_POOL layout, static check below) */
static inline u32 vt_key(u32 kind, u32 a, u32 b) { u32 k = (a * 2654435761u) ^ (b * 0x85EBCA77u) ^ (kind << 28); return k ? k : 1; }
static inline u32 vt_recent(u32 key)
{
    struct vte *e;
    if (!occ_vt_on || !occ_rbc) return 0;
    e = VT_TAB + ((key ^ (key >> 15)) & (VT_N - 1));
    if (e->key == key && (s32)(e->until - occ_frame_no) > 0) { occ_st.vtskip++; return 1; }
    return 0;
}
static inline void vt_mark(u32 key, u32 hidden)
{
    struct vte *e;
    if (!occ_vt_on || !occ_rbc) return;
    e = VT_TAB + ((key ^ (key >> 15)) & (VT_N - 1));
    if (hidden) { if (e->key == key) e->key = 0; return; }
    e->key = key; e->until = occ_frame_no + 3u + (key >> 7) % 6u;
}

/* 1 = hidden. c = centre (world), r = radius */
static u32 rtype_sph = 3;
u32 occ_sphere(const float *c, float r)
{
    float v[3], zn, iz, ix, iy, t;
    rtype = rtype_sph;
    if (!occ_valid || !(r > 0.0f && r < 1000.0f)) return 0;
    view(c, v);
    if (v[2] + r < 0.0f) { occ_st.frust++; return 1; }  /* wholly behind the camera */
    zn = v[2] - r;
    if (zn < ZN) return 0;
    iz = 1.0f / v[2]; ix = v[0] * iz; iy = v[1] * iz;
    t = r / zn;
    return box_hidden((ix - t - tx0) * sxk, (ty1 - iy - t) * syk, (ix + t - tx0) * sxk, (ty1 - iy + t) * syk, QK / zn);
}

/* Dynamic-light sphere entry with temporal visibility skipping. ltest/lhid
 * count tests actually run; temporal skips increment vtskip. shd_pre tests the
 * whole shadow volume before the caster, covering its receivers too. */
u32 occ_light(const float *c, float r)
{
    CV_SCOPE(CV_LIGHT);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 k, h;
    T0D_EV(7);
    if (!occ_valid || !c) return 0;
    k = vt_key(4, fbits(c[0]) ^ (fbits(c[1]) << 9), fbits(c[2]) ^ fbits(r));
    if (vt_recent(k)) return 0;
    h = occ_sphere(c, r);
    occ_st.ltest++; occ_st.lhid += h != 0;
    vt_mark(k, h != 0);
    return h;
}
/* BOX8: the 8 corners of a world AABB b (x0 x1 y0 y1 z0 z1, Halo's layout) through view + proj in 2 x 4 SSE1
 * lanes (lane l = corner l + 4 h: x = b[l & 1], y = b[2 + (l >> 1)], z = b[4 + h]) instead of 8 scalar passes (72 mul, 8 div):
 * dx R / dy R are shared by both halves, the camera terms are broadcast once a window (b8k, proj_setup). Every lane does the
 * same IEEE single operations in the same order as view / proj ((dx R0 + dy R1) + dz R2; 1 / vz; (vx iz - tx0) sxk;
 * (ty1 - vy iz) syk; QK iz), and mulps / addps / subps / divps round exactly like their scalar forms, so every corner value
 * is bit-identical to the scalar loop it replaces (emu_perf GOLD / GOLD_ENV / GOLD147: same results, same counters).
 * Both callers give up on a box with a corner nearer than ZN (ret nz != 0) before they read o, so the screen terms (and the
 * two divides) are only computed when all 8 corners are in front: no masked lanes. q = QK iz is monotonic in iz, so the
 * nearest / farthest q are QK x the max / min iz (the same roundings). ret 0 = all 8 corners in front of ZN, o = x0 y0 x1 y1
 * qn (nearest q) qf (farthest q); 1 = all 8 behind the camera (view z < 0); 2 = some corner nearer than ZN (o not written). */
static inline v4f b8_bc(float v) { v4f r = { v, v, v, v }; return r; }
static inline float b8_min(v4f a, v4f b)
{
    v4f m = __builtin_ia32_minps(a, b);
    m = __builtin_ia32_minps(m, __builtin_ia32_shufps(m, m, 0x4E));
    return __builtin_ia32_minps(m, __builtin_ia32_shufps(m, m, 0xB1))[0];
}
static inline float b8_max(v4f a, v4f b)
{
    v4f m = __builtin_ia32_maxps(a, b);
    m = __builtin_ia32_maxps(m, __builtin_ia32_shufps(m, m, 0x4E));
    return __builtin_ia32_maxps(m, __builtin_ia32_shufps(m, m, 0xB1))[0];
}
static __attribute__((noinline)) u32 box8(const float *b, float *o)
{
    const v4f *k = b8k;
    float ex0 = b[0] - cP[0], ex1 = b[1] - cP[0], ey0 = b[2] - cP[1], ey1 = b[3] - cP[1];
    v4f dx = { ex0, ex1, ex0, ex1 }, dy = { ey0, ey0, ey1, ey1 }, dz0 = b8_bc(b[4] - cP[2]), dz1 = b8_bc(b[5] - cP[2]);
    v4f az = dx * k[B8_F0] + dy * k[B8_F1], vz0 = az + dz0 * k[B8_F2], vz1 = az + dz1 * k[B8_F2];
    u32 mz = (u32)__builtin_ia32_movmskps(__builtin_ia32_cmpltps(vz0, b8_zn)) | (u32)__builtin_ia32_movmskps(__builtin_ia32_cmpltps(vz1, b8_zn)) << 4;
    if (mz)                                                 /* a corner nearer than ZN: 1 = all 8 behind the camera, else 2 */
        return ((u32)__builtin_ia32_movmskps(__builtin_ia32_cmpltps(vz0, b8_0)) & (u32)__builtin_ia32_movmskps(__builtin_ia32_cmpltps(vz1, b8_0))) == 15u ? 1u : 2u;
    {
        v4f ax = dx * k[B8_R0] + dy * k[B8_R1], ay = dx * k[B8_U0] + dy * k[B8_U1];
        v4f i0 = b8_1 / vz0, i1 = b8_1 / vz1;
        v4f x0 = ((ax + dz0 * k[B8_R2]) * i0 - k[B8_TX]) * k[B8_SX], x1 = ((ax + dz1 * k[B8_R2]) * i1 - k[B8_TX]) * k[B8_SX];
        v4f y0 = (k[B8_TY] - (ay + dz0 * k[B8_U2]) * i0) * k[B8_SY], y1 = (k[B8_TY] - (ay + dz1 * k[B8_U2]) * i1) * k[B8_SY];
        o[0] = b8_min(x0, x1); o[2] = b8_max(x0, x1); o[1] = b8_min(y0, y1); o[3] = b8_max(y0, y1);
        o[4] = QK * b8_max(i0, i1); o[5] = QK * b8_min(i0, i1);
    }
    return 0;
}
/* The decal box entry (fx_decal.c; the culler owns this test, #542 S1, D-arch-126), built like occ_light: b = x0 x1 y0 y1 z0 z1 (Halo's AABB layout) of one decal,
 * d = its datum, first = its first vertex (the two identify it for the temporal skip). 1 = hidden. A decal found visible is not tested again for 3-8 frames (vt).
 * CULL_DEC (REL, under CULL; 1 decal in 8 timed, exact counts) times the key, the skip test and the box projection; the hi-Z scan after it is CULL_RECT's own leaf,
 * so it is not counted twice. The verdicts are those of the former occ_aabb: behind the camera = hidden (frust), a corner nearer than ZN = drawn. */
u32 occ_dec_test(const float *b, const u8 *d, u32 first)
{
    float o[6];
    u32 vk, n, h;
#ifdef TELEM
    u32 t_ = 0, f_ = occ_st.frust;                        /* M4b upside */
#endif
    {
        PF_LEAF(CULL_DEC);
        vk = vt_key(6, (u32)d ^ (fbits(b[0]) << 3), fbits(b[2]) ^ (fbits(b[4]) << 7) ^ first);
        if (vt_recent(vk)) return 0;
#ifdef TELEM
        t_ = T0D_UPON ? rdtsc32() : 0;
#endif
        rtype = 4;
        n = occ_valid ? box8(b, o) : 2u;
    }
    if (n == 1u) { occ_st.frust++; h = 1; }              /* wholly behind the camera */
    else if (n) h = 0;                                    /* crosses the near plane (or no buffer) */
    else h = box_hidden(o[0], o[1], o[2], o[3], o[4]);
#ifdef TELEM
    if (t_) t0d_test(2, t_, f_, h != 0);
#endif
    vt_mark(vk, h != 0);
    return h != 0;
}

/* object datum (render list): sphere +0x50 / +0x5C */
static u32 occ_obj(const float *datum)
{
    u32 h;
    if (!datum) return 0;
    occ_st.otests++;
    h = occ_sphere(datum + 0x50 / 4, datum[0x5C / 4]);
    occ_st.occl += h;
    return h;
}

u32 occ_chk_i, occ_mism;
/* BSP1's own draw (CALL 0x7A2F0 @0x78654): the early pass must have seen the same ranges */
void occ_bsp1_check(const u16 *idx, u32 ntri)
{
    CV_SCOPE(CV_CHK);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    if (!occ_valid) return;
    if (occ_chk_i >= nrng || rng[occ_chk_i].idx != idx || rng[occ_chk_i].ntri != ntri) occ_mism++;
    occ_chk_i++;
}

/* ------------------------------------------------------------------------------------
 * PARTIAL OCCLUSION: an object that is partly behind BSP occluders is drawn
 * with a scissor around the texels of its screen box that may still be visible. Halo draws
 * objects BEFORE the environment, so without it the hidden part is fully shaded and then
 * overdrawn by BSP1. Same visibility rule as box_hidden (texel not nearer than the object's
 * nearest point + margin), the visible set dilated by one texel (partly covered border
 * texels), so the scissor never removes a pixel that could survive.
 *   vp   = viewport X Y W H (pixels)    rc = out D3DRECT x1 y1 x2 y2
 *   ret  0 = draw normally, 1 = hidden, 2 = partial: draw with rc
 * ------------------------------------------------------------------------------------ */
#define PART_MIN_TEX 48            /* boxes smaller than this: not worth a scissor */
#define PART_MAX_KEEP 900          /* keep more than 90% of the box: no scissor */
static u32 obj_rect0(const float *datum, const s32 *vp, s32 *rc);
u32 occ_obj_rect(const float *datum, const s32 *vp, s32 *rc)
{   /* 'draw normally' results reused for 3-8 frames (partial scissors / hidden: tested every frame) */
    CV_SCOPE(CV_OBJ);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 k, h;
    T0D_EV(10);
    if (!datum || !occ_valid) return 0;
    k = vt_key(1, (u32)datum, 0);
    if (vt_recent(k)) { occ_st.otests++; return 0; }
#ifdef TELEM
    {   u32 t_ = T0D_UPON ? rdtsc32() : 0, f_ = occ_st.frust;   /* M4b upside (CPU of tests that end hidden) */
        h = obj_rect0(datum, vp, rc);
        if (t_) t0d_test(0, t_, f_, h == 1); }
#else
    h = obj_rect0(datum, vp, rc);
#endif
    vt_mark(k, h != 0);
    return h;
}
static u32 obj_rect0(const float *datum, const s32 *vp, s32 *rc)
{
    float v[3], r, zn, iz, ix, iy, t, fx0, fy0, fx1, fy1, qn;
    int x0, x1, y0, y1, x, y, vx0, vx1, vy0, vy1, bw, bh;
    u32 need, keep;
    if (!datum) return 0;
    occ_st.otests++;
    r = datum[0x5C / 4];
    if (!occ_valid || !(r > 0.0f && r < 1000.0f)) return 0;
    view(datum + 0x50 / 4, v);
    if (v[2] + r < 0.0f) { occ_st.frust++; occ_st.occl++; return 1; }   /* behind the camera */
    zn = v[2] - r;
    if (zn < ZN) return 0;
    iz = 1.0f / v[2]; ix = v[0] * iz; iy = v[1] * iz;
    t = r / zn;
    fx0 = (ix - t - tx0) * sxk; fx1 = (ix + t - tx0) * sxk;
    fy0 = (ty1 - iy - t) * syk; fy1 = (ty1 - iy + t) * syk;
    if (fx1 < -2.0f || fy1 < -2.0f || fx0 > (float)OW + 2.0f || fy0 > (float)OH + 2.0f) { occ_st.frust++; occ_st.occl++; return 1; }   /* off screen */
    qn = QK / zn * 1.02f + 2.0f;
    if (qn >= 65535.0f) return 0;
    need = (u32)(int)qn;
    {   /* the hi-Z scan: the part of the call that costs (D-arch-93 q3: 1 call in 8 is timed, every call counted; pf_us[CULL] scales it) */
    PF_LEAF(CULL_RECT);
    x0 = clampi(floori(fx0) - 1, 0, OW - 1); x1 = clampi(floori(fx1) + 1, 0, OW - 1);
    y0 = clampi(floori(fy0) - 1, 0, OH - 1); y1 = clampi(floori(fy1) + 1, 0, OH - 1);
    vx0 = OW; vx1 = -1; vy0 = OH; vy1 = -1;
    if (!hiz_ok) {
        for (y = y0; y <= y1; y++) {             /* per row: first / last visible texel */
            const u16 *row = occ_zb + y * OW;
            int fx = -1, lx = -1;
            for (x = x0; x <= x1; x++) if (row[x] <= need) { fx = x; break; }
            if (fx < 0) continue;
            for (x = x1; x >= fx; x--) if (row[x] <= need) { lx = x; break; }
            if (fx < vx0) vx0 = fx;
            if (lx > vx1) vx1 = lx;
            if (vy0 == OH) vy0 = y;
            vy1 = y;
        }
    } else {                                     /* per TILE (the result is a bounding rect): all nearer
                                                  * -> nothing; all open (nearest texel not nearer) -> its whole part;
                                                  * mixed -> its rows, unless its part is inside the rect already */
        int tx, ty;
        for (ty = y0 >> 3; ty <= y1 >> 3; ty++)
            for (tx = x0 >> 3; tx <= x1 >> 3; tx++) {
                int t = ty * TW + tx, ax = tx << 3, bx = ax + 7, ay = ty << 3, by = ay + 7;
                if (hiz[t] > need) continue;
                if (ax < x0) ax = x0;
                if (bx > x1) bx = x1;
                if (ay < y0) ay = y0;
                if (by > y1) by = y1;
                if (ax >= vx0 && bx <= vx1 && ay >= vy0 && by <= vy1) continue;
                if (hizx[t] <= need) {
                    if (ax < vx0) vx0 = ax;
                    if (bx > vx1) vx1 = bx;
                    if (ay < vy0) vy0 = ay;
                    if (by > vy1) vy1 = by;
                    continue;
                }
                for (y = ay; y <= by; y++) {
                    const u16 *row = occ_zb + y * OW;
                    int fx = -1, lx = -1;
                    for (x = ax; x <= bx; x++) if (row[x] <= need) { fx = x; break; }
                    if (fx < 0) continue;
                    for (x = bx; x >= fx; x--) if (row[x] <= need) { lx = x; break; }
                    if (fx < vx0) vx0 = fx;
                    if (lx > vx1) vx1 = lx;
                    if (y < vy0) vy0 = y;
                    if (y > vy1) vy1 = y;
                }
            }
    }
    }
    rec(2, vx1 < 0 ? 1u : 0u, fx0, fy0, fx1, fy1, qn);
    if (vx1 < 0) { occ_st.occl++; return 1; }           /* nothing visible */
    bw = x1 - x0 + 1; bh = y1 - y0 + 1;
    if (bw * bh < PART_MIN_TEX) return 0;
    vx0 = clampi(vx0 - 1, x0, x1); vx1 = clampi(vx1 + 1, x0, x1);   /* dilate one texel */
    vy0 = clampi(vy0 - 1, y0, y1); vy1 = clampi(vy1 + 1, y0, y1);
    keep = (u32)((vx1 - vx0 + 1) * (vy1 - vy0 + 1)) * 1000u / (u32)(bw * bh);
    if (keep > PART_MAX_KEEP) return 0;
    if (vp[2] <= 0 || vp[3] <= 0) return 0;
    /* texels -> viewport pixels (outward), 2 px pad, clamped */
    rc[0] = vp[0] + (vx0 * vp[2]) / OW - 2;
    rc[2] = vp[0] + ((vx1 + 1) * vp[2] + OW - 1) / OW + 2;
    rc[1] = vp[1] + (vy0 * vp[3]) / OH - 2;
    rc[3] = vp[1] + ((vy1 + 1) * vp[3] + OH - 1) / OH + 2;
    rc[0] = clampi(rc[0], vp[0], vp[0] + vp[2]); rc[2] = clampi(rc[2], vp[0], vp[0] + vp[2]);
    rc[1] = clampi(rc[1], vp[1], vp[1] + vp[3]); rc[3] = clampi(rc[3], vp[1], vp[1] + vp[3]);
    if (rc[2] <= rc[0] || rc[3] <= rc[1]) return 0;
    occ_st.ppart++; occ_st.pkeep += keep;
    return 2;
}

/* ------------------------------------------------------------------------------------
 * SKY / CLEAR TILES from the CPU buffer (built before render_sky; #516, D-arch-167). The sky can only show where no BSP1
 * occluder covers a texel (q == 0): a tile of the hi-Z (occ_hiz_build, 8x8 texels, 32 x 18) has an open texel exactly when
 * its minimum q is 0, so the tiles are read from there (576 u16) instead of scanning the 72 KB buffer.
 * Rects are built in tile units (inclusive), then converted to viewport pixels: one texel of dilation (partly covered
 * border texels) and 2 px of pad, clamped to the viewport.
 *   clear: the exact open-tile runs per tile row, merged downward while the row repeats, at most CLR_RECTS; more than
 *          that: the sky's rects.
 *   sky:   at most SKY_RECTS (D3DSCISSORS_MAX): up to 8 exact; 9-12 the pair whose merge adds the least area, repeated;
 *          more: one span per tile row, then the least-area merge of neighbouring rows.
 * The run building is scalar bit work (ctz / clz on a 32-bit row mask): 576 tiles, a few hundred operations a window,
 * so SIMD would not pay for its setup. No popcount builtin (it may become a libgcc call).
 *   ret 0 = no sky visible (skip the model and the clear), n = rects in rc (D3DRECT x4 each),
 *   -1 = draw it whole (most of the view is open / no buffer)
 * ------------------------------------------------------------------------------------ */
#define SKY_RECTS 8
#define CLR_RECTS 16
#define TR_MAX 32                         /* exact tile rects tracked: more than CLR_RECTS means the clear takes the sky's */
struct trect { u8 x0, y0, x1, y1; };      /* inclusive tile coordinates */
static s32 clr_rc[CLR_RECTS * 4];         /* the clear's rects of the last occ_sky_rects (copied into the window cache) */
static s32 clr_n;                         /* its count: 0 none, -1 the full clear, n rects */
static u32 clr_keep __attribute__((used));   /* its area, per mille of the viewport (statics: asm reads struct occ_stats at fixed offsets) */

static s32 tr_area(const struct trect *r) { return (s32)(r->x1 - r->x0 + 1) * (r->y1 - r->y0 + 1); }
/* the exact rects of the open tiles (row masks rm, bit x = tile x): runs per row, a run that repeats the previous row's
 * x span extends that rect; TR_MAX + 1 when there are more rects than TR_MAX */
static int tr_runs(const u32 *rm, struct trect *R)
{
    int ty, k = 0;
    for (ty = 0; ty < TH; ty++) {
        u32 m = rm[ty];
        while (m) {
            int a = __builtin_ctz(m), len, i;
            u32 inv = ~(m >> a);
            len = inv ? __builtin_ctz(inv) : 32 - a;
            m = len >= 32 ? 0u : m & ~(((1u << len) - 1u) << a);
            for (i = 0; i < k; i++)
                if (R[i].y1 == ty - 1 && R[i].x0 == a && R[i].x1 == a + len - 1) { R[i].y1 = (u8)ty; break; }
            if (i < k) continue;
            if (k == TR_MAX) return TR_MAX + 1;
            R[k].x0 = (u8)a; R[k].x1 = (u8)(a + len - 1); R[k].y0 = R[k].y1 = (u8)ty; k++;
        }
    }
    return k;
}
/* one span (leftmost .. rightmost open tile) per non-empty row, equal spans of consecutive rows joined */
static int tr_rows(const u32 *rm, struct trect *R)
{
    int ty, k = 0;
    for (ty = 0; ty < TH; ty++) {
        u32 m = rm[ty];
        int lo, hi;
        if (!m) continue;
        lo = __builtin_ctz(m); hi = 31 - __builtin_clz(m);
        if (k && R[k - 1].y1 == ty - 1 && R[k - 1].x0 == lo && R[k - 1].x1 == hi) R[k - 1].y1 = (u8)ty;
        else { R[k].x0 = (u8)lo; R[k].x1 = (u8)hi; R[k].y0 = R[k].y1 = (u8)ty; k++; }
    }
    return k;
}
/* merge down to `target` rects: each step joins the pair (adj: neighbours in the list only) whose bounding box adds the least area */
static int tr_merge(struct trect *R, int k, int target, int adj)
{
    while (k > target) {
        s32 best = 0x7FFFFFFF; int bi = 0, bj = 1, i, j;
        for (i = 0; i < k - 1; i++)
            for (j = i + 1; j < (adj ? i + 2 : k); j++) {
                int x0 = R[i].x0 < R[j].x0 ? R[i].x0 : R[j].x0, y0 = R[i].y0 < R[j].y0 ? R[i].y0 : R[j].y0;
                int x1 = R[i].x1 > R[j].x1 ? R[i].x1 : R[j].x1, y1 = R[i].y1 > R[j].y1 ? R[i].y1 : R[j].y1;
                s32 c = (x1 - x0 + 1) * (y1 - y0 + 1) - tr_area(&R[i]) - tr_area(&R[j]);
                if (c < best) { best = c; bi = i; bj = j; }
            }
        if (R[bj].x0 < R[bi].x0) R[bi].x0 = R[bj].x0;
        if (R[bj].y0 < R[bi].y0) R[bi].y0 = R[bj].y0;
        if (R[bj].x1 > R[bi].x1) R[bi].x1 = R[bj].x1;
        if (R[bj].y1 > R[bi].y1) R[bi].y1 = R[bj].y1;
        for (i = bj; i < k - 1; i++) R[i] = R[i + 1];
        k--;
    }
    return k;
}
/* a tile rect -> a viewport pixel rect (x0, y0, x1, y1 exclusive): one texel dilation, outward conversion, 2 px pad, clamped; returns its area */
static u32 tr_px(const struct trect *t, const s32 *vp, s32 *o)
{
    int c0 = clampi(t->x0 * TS - 1, 0, OW - 1), c1 = clampi(t->x1 * TS + TS, 0, OW - 1);
    int r0 = clampi(t->y0 * TS - 1, 0, OH - 1), r1 = clampi(t->y1 * TS + TS, 0, OH - 1);
    o[0] = clampi(vp[0] + (c0 * vp[2]) / OW - 2, vp[0], vp[0] + vp[2]);
    o[2] = clampi(vp[0] + ((c1 + 1) * vp[2] + OW - 1) / OW + 2, vp[0], vp[0] + vp[2]);
    o[1] = clampi(vp[1] + (r0 * vp[3]) / OH - 2, vp[1], vp[1] + vp[3]);
    o[3] = clampi(vp[1] + ((r1 + 1) * vp[3] + OH - 1) / OH + 2, vp[1], vp[1] + vp[3]);
    return (u32)((o[2] - o[0]) * (o[3] - o[1]));
}
s32 occ_sky_rects(const s32 *vp, s32 *rc)
{
    CV_SCOPE(CV_SKY);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    struct trect R[TR_MAX + 1];
    u32 rm[TH];
    int ty, tx, k, n = 0, kc;
    u32 t0, open = 0, area = 0, carea = 0, varea;
    T0D_EV(6);
    clr_n = -1; clr_keep = 1000;
    if (!occ_valid || vp[2] <= 0 || vp[3] <= 0) return -1;
#ifdef OCC_HYB
    if (hyb_used) return -1;                   /* (D5): GPU depth from last frame's ranges -> stock full clear / sky */
#endif
    if (!hiz_ok) { occ_hiz_build(); if (!hiz_ok) return -1; }   /* a raster since the build made the tiles stale: rebuild them (its own CULL span closes before ours opens) */
    t0 = PF_R0(CULL);
    for (ty = 0; ty < TH; ty++) {              /* row masks of the open tiles (min q == 0), and their count */
        u32 m = 0, c;
        for (tx = 0; tx < TW; tx++) if (!hiz[ty * TW + tx]) m |= 1u << tx;
        rm[ty] = m;
        for (c = m; c; c &= c - 1u) open++;
    }
    occ_st.sky_tex = open * (TS * TS);
    if (open == 0) { PF_R1(CULL, t0); occ_st.sky_n = 0; occ_st.sky_keep = 0; clr_n = 0; clr_keep = 0; return 0; }
    varea = (u32)vp[2] * (u32)vp[3];
    if (open * 10u > (u32)(TW * TH) * 9u) {    /* > 90% of the tiles open: whole */
        PF_R1(CULL, t0); occ_st.sky_keep = 1000; occ_st.sky_n = 99; return -1;
    }
    kc = tr_runs(rm, R);                       /* the clear's exact rects (kept when there are at most CLR_RECTS) */
    if (kc <= CLR_RECTS) {
        for (k = 0; k < kc; k++) carea += tr_px(&R[k], vp, clr_rc + 4 * k);
        clr_n = kc;
    }
    if (kc > SKY_RECTS) {                      /* the sky: pair merge for 9-12, row spans first above that */
        int rows = kc > 12;
        if (rows) kc = tr_rows(rm, R);
        kc = tr_merge(R, kc, SKY_RECTS, rows);
    }
    for (n = 0; n < kc; n++) area += tr_px(&R[n], vp, rc + 4 * n);
    if (area > varea) area = varea;
    if (clr_n < 0) { __builtin_memcpy(clr_rc, rc, (u32)n * 16u); clr_n = n; carea = area; }   /* too many exact rects: the sky's */
    if (carea > varea) carea = varea;
    clr_keep = varea ? (carea * 1000u) / varea : 1000;
    PF_R1(CULL, t0);
    occ_st.sky_keep = varea ? (area * 1000u) / varea : 1000;   /* (< 2^32 up to 4 Mpx) */
    occ_st.sky_n = (u32)n;
    return n;
}

/* ------------------------------------------------------------------------------------
 * Sky / clear tiles, once per window (#503, D-arch-157): occ_sky_tiles computes occ_sky_rects on its first call for a
 * (window, viewport) and returns the cached rects after; occ_clear_tiles returns the cached clear rects; occ_sky_get (the sky draw hook) copies them out, whichever of clr_fix / the sky
 * comes first in the window (the first one computes).
 * ------------------------------------------------------------------------------------ */
static struct { u32 id; s32 n, cn; s32 vp[6]; s32 rc[SKY_RECTS * 4]; s32 crc[CLR_RECTS * 4]; } skc;   /* id: the occ_win_id it was computed in, zero when empty; vp: device +0xB00 words; cn: the clear's count */
static inline int skc_hit(const s32 *vp)       /* cached for this window and viewport */
{
    return skc.id == occ_win_id && !((skc.vp[0] ^ vp[0]) | (skc.vp[1] ^ vp[1]) | (skc.vp[2] ^ vp[2]) | (skc.vp[3] ^ vp[3]) | (skc.vp[4] ^ vp[4]) | (skc.vp[5] ^ vp[5]));
}
s32 occ_sky_tiles(const s32 **rc)
{
    s32 vp[6]; u32 i; const volatile u32 *dev = *(u32 *volatile *)0x192390u;     /* g_pDevice */
    for (i = 0; i < 6u; i++) vp[i] = (s32)dev[(0xB00u >> 2) + i];
    if (!skc_hit(vp)) {
        skc.n = occ_sky_rects(vp, skc.rc);
        skc.cn = clr_n;
        if (clr_n > 0) __builtin_memcpy(skc.crc, clr_rc, (u32)clr_n * 16u);
        __builtin_memcpy(skc.vp, vp, sizeof vp);
        skc.id = occ_win_id;
    }
    *rc = skc.rc;
    return skc.n;
}
s32 occ_clear_tiles(const s32 **rc)           /* the colour clear's rects (gown_clrfix): 0 none, n rects, -1 the full clear */
{
    const s32 *sk;
    (void)occ_sky_tiles(&sk);                 /* (computes the window's tiles when they are not cached yet) */
    *rc = skc.crc;
    return skc.cn;
}
s32 occ_sky_get(const s32 *vp, s32 *rc)      /* the sky draw hook (46_sky.asm, under occ_xsave): this window's tiles, computed here when clr_fix has not */
{
    const s32 *tc; s32 n;
    (void)vp;                                 /* (occ_sky_tiles reads the same device viewport words) */
    if (!occ_valid) return -1;
    n = occ_sky_tiles(&tc);
    if (n > 0) __builtin_memcpy(rc, tc, (u32)n * 16u);
    return n;
}
