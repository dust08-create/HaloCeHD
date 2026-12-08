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
/* b = x0 x1 y0 y1 z0 z1 (Halo's AABB layout) */
static u32 occ_aabb(const float *b)
{
    float o[6];
    u32 n;
    rtype = 4;
    if (!occ_valid) return 0;
    n = box8(b, o);
    if (n == 1u) { occ_st.frust++; return 1; }           /* wholly behind the camera */
    if (n) return 0;                                      /* crosses the near plane */
    return box_hidden(o[0], o[1], o[2], o[3], o[4]);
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
 * SKY TILES from the CPU buffer (built before render_sky). The sky can
 * only show where no BSP1 occluder covers a texel (q == 0); dilated by one texel (partly
 * covered border texels), per band of OH/8 rows the column span of such texels becomes
 * one inclusive scissor rect (8 = the hardware window count).
 *   ret 0 = no sky visible (skip the model), n = rects in rc (D3DRECT x4 each),
 *   -1 = draw it whole (most of the view is open / no buffer)
 * ------------------------------------------------------------------------------------ */
#define SKY_BANDS 8
static u8 sky_open[OH][OW / 8];
static s16 sky_lo[OH], sky_hi[OH];       /* per row leftmost / rightmost open texel (none: OW / -1) */
static const u8 popc8[256] = {
#define P2(n) n, n + 1, n + 1, n + 2
#define P4(n) P2(n), P2(n + 1), P2(n + 1), P2(n + 2)
#define P6(n) P4(n), P4(n + 1), P4(n + 1), P4(n + 2)
    P6(0), P6(1), P6(1), P6(2)
#undef P2
#undef P4
#undef P6
};          /* bit per texel: open after dilation */
s32 occ_sky_rects(const s32 *vp, s32 *rc)
{
    CV_SCOPE(CV_SKY);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    int y, x, b, n = 0;
    u32 t0 = PF_R0(CULL), open = 0, area = 0, varea;
    T0D_EV(6);
    if (!occ_valid || vp[2] <= 0 || vp[3] <= 0) return -1;
#ifdef OCC_HYB
    if (hyb_used) return -1;                   /* (D5): GPU depth from last frame's ranges -> stock full clear / sky */
#endif
    /* open texels, dilated: a row's open mask OR its neighbours (x +-1, y +-1) */
    for (y = 0; y < OH; y++) {                 /* outside the written span all open; inside 8 texels a
                                                * step (MMX compare + pmovmskb), bit k of byte x = texel 8x + k */
        const u16 *row = occ_zb + y * OW;
        u8 *m = sky_open[y];
        int b0 = zx0[y] >> 3, b1 = zx1[y] >> 3;
        if (zx0[y] > zx1[y]) { b0 = OW / 8; b1 = OW / 8 - 1; }
        for (x = 0; x < b0; x++) m[x] = 0xFF;
        for (x = b1 + 1; x < OW / 8; x++) m[x] = 0xFF;
        open += (u32)(OW / 8 - (b1 - b0 + 1)) * 8u;
        if (b0 <= b1) {
            const u16 *r = row + b0 * 8; u8 *mo = m + b0; int nb = b1 - b0 + 1;
            __asm__ volatile(
                "pxor   %%mm7, %%mm7\n\t"
                "1:\n\t"
                "movq   (%[r]), %%mm0\n\t"
                "movq   8(%[r]), %%mm1\n\t"
                "pcmpeqw %%mm7, %%mm0\n\t"
                "pcmpeqw %%mm7, %%mm1\n\t"
                "packsswb %%mm1, %%mm0\n\t"
                "pmovmskb %%mm0, %%eax\n\t"
                "movb   %%al, (%[o])\n\t"
                "add    $16, %[r]\n\t"
                "inc    %[o]\n\t"
                "dec    %[n]\n\t"
                "jnz    1b\n\t"
                "emms\n\t"
                : [r] "+r"(r), [o] "+r"(mo), [n] "+r"(nb)
                :
                : "eax", "memory", "cc");
            for (x = b0; x <= b1; x++) open += popc8[m[x]];
        }
        {   /* the row's leftmost / rightmost open texel (bands below: min / max over their rows) */
            int l = 0, r = OW / 8 - 1;
            while (l < OW / 8 && !m[l]) l++;
            if (l == OW / 8) { sky_lo[y] = OW; sky_hi[y] = -1; }
            else {
                while (!m[r]) r--;
                sky_lo[y] = (s16)(l * 8 + __builtin_ctz(m[l]));
                sky_hi[y] = (s16)(r * 8 + 31 - __builtin_clz(m[r]));
            }
        }
    }
    occ_st.sky_tex = open;
    if (open == 0) { PF_R1(CULL, t0); occ_st.sky_n = 0; occ_st.sky_keep = 0; return 0; }
    for (b = 0; b < SKY_BANDS; b++) {
        int y0 = b * OH / SKY_BANDS, y1 = (b + 1) * OH / SKY_BANDS - 1;
        int yy0 = y0 > 0 ? y0 - 1 : 0, yy1 = y1 < OH - 1 ? y1 + 1 : OH - 1;
        int c0 = OW, c1 = -1;
        for (y = yy0; y <= yy1; y++) {
            if (sky_lo[y] < c0) c0 = sky_lo[y];
            if (sky_hi[y] > c1) c1 = sky_hi[y];
        }
        if (c1 < 0) continue;
        c0 = c0 > 0 ? c0 - 1 : 0; c1 = c1 < OW - 1 ? c1 + 1 : OW - 1;
        rc[4 * n + 0] = vp[0] + (c0 * vp[2]) / OW - 2;
        rc[4 * n + 2] = vp[0] + ((c1 + 1) * vp[2] + OW - 1) / OW + 2;
        rc[4 * n + 1] = vp[1] + (yy0 * vp[3]) / OH - 2;
        rc[4 * n + 3] = vp[1] + ((yy1 + 1) * vp[3] + OH - 1) / OH + 2;
        rc[4 * n + 0] = clampi(rc[4 * n + 0], vp[0], vp[0] + vp[2]); rc[4 * n + 2] = clampi(rc[4 * n + 2], vp[0], vp[0] + vp[2]);
        rc[4 * n + 1] = clampi(rc[4 * n + 1], vp[1], vp[1] + vp[3]); rc[4 * n + 3] = clampi(rc[4 * n + 3], vp[1], vp[1] + vp[3]);
        area += (u32)((rc[4 * n + 2] - rc[4 * n + 0]) * (rc[4 * n + 3] - rc[4 * n + 1]));
        n++;
    }
    PF_R1(CULL, t0);
    varea = (u32)vp[2] * (u32)vp[3];
    if (area > varea) area = varea;
    occ_st.sky_keep = varea ? (area * 1000u) / varea : 1000;   /* (< 2^32 up to 4 Mpx) */
    if (n == 0) { occ_st.sky_n = 0; return 0; }
    if (area * 10u > varea * 9u) { occ_st.sky_n = 99; return -1; }  /* > 90% open: whole */
    occ_st.sky_n = (u32)n;
    return n;
}

/* ------------------------------------------------------------------------------------
 * Sky / clear tiles, once per window (#503, D-arch-157): occ_sky_tiles computes occ_sky_rects on its first call for a
 * (window, viewport) and returns the cached rects after; occ_sky_get (the sky draw hook) copies them out, whichever of clr_fix / the sky
 * comes first in the window (the first one computes).
 * ------------------------------------------------------------------------------------ */
static struct { u32 id; s32 n; s32 vp[6]; s32 rc[SKY_BANDS * 4]; } skc;   /* id: the occ_win_id it was computed in, zero when empty; vp: device +0xB00 words */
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
        __builtin_memcpy(skc.vp, vp, sizeof vp);
        skc.id = occ_win_id;
    }
    *rc = skc.rc;
    return skc.n;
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
