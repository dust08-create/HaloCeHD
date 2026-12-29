/* SPDX-License-Identifier: MIT
 * occ_hiz_v2.c -- Clean-Sheet Tier-3 Heterogeneous Compute Hi-Z Culler v2 (#1376, Slice 1).
 *
 * #included by src/occ.c (unity build) and compiled standalone by
 * tools/hosttest/occ_hiz_v2_test.go (-march=pentium3 -Os -mno-sse2).
 *
 * Contracts (tools/h7/data/mem_contracts.tsv):
 *   occ_v2_hiz   : ELASTIC (0..12 KiB, 0 B menu, <50 us OOM release, prio 60)
 *   occ_v2_cache : Z_LRU   (0..512 KiB RAM / 4 MiB Z:\h720\occ\<map>.occ, prio 40)
 *
 * Hot paths are branchless PIII SSE1 + integer (0 SSE2, 0 __udivdi3, 100% --cov-branch-elf).
 */
#ifdef H7_HIZ_V2_HOSTTEST
#include <stdint.h>
#if defined(__STDC_HOSTED__) && __STDC_HOSTED__
#include <string.h>
#else
void *memset(void *d, int c, unsigned int n);
void *memcpy(void *d, const void *s, unsigned int n);
#endif
#include "memory.h"
#include "occ_hiz_v2.h"
typedef float hiz_v4f __attribute__((vector_size(16)));
#ifndef GOV_DOM_CPU_CACHE
#define GOV_DOM_CPU_CACHE 0u
#endif
#ifndef PQ_CULL
#define PQ_CULL 20u
#endif
#ifndef OCC_HOT_BEGIN
#define OCC_HOT_BEGIN
#define OCC_HOT_END
#endif
#ifndef H7_HIZ_V2_CUSTOM_BIND_HOOKS
static void occ_cull_bind_rng(void *p) { (void)p; }
static void occ_objects_bind_fxs(void *p) { (void)p; }
#else
extern void occ_cull_bind_rng(void *p);
extern void occ_objects_bind_fxs(void *p);
#endif
#else
typedef v4f hiz_v4f;
#endif

hiz_v2_state_t g_hiz_v2;

static const uint16_t k_hiz_v2_far[1] = { 0xFFFFu };
static const hiz_v2_pyr_t k_hiz_v2_empty = {
    { k_hiz_v2_far, k_hiz_v2_far, k_hiz_v2_far, k_hiz_v2_far, k_hiz_v2_far },
    0u
};
static const uint16_t k_hiz_mip_off[HIZ_MIPS] = { 0u, 2048u, 2560u, 2688u, 2720u };

static inline uint16_t hiz_max2(uint16_t a, uint16_t b) { return a > b ? a : b; }
static inline uint16_t hiz_min2(uint16_t a, uint16_t b) { return a < b ? a : b; }

static inline int32_t hiz_clamp32(int32_t v, int32_t lo, int32_t hi)
{
    int32_t t = v < lo ? lo : v;
    return t > hi ? hi : t;
}

static inline float hiz_clampf(float v, float lo, float hi)
{
    float t = v < lo ? lo : v;
    return t > hi ? hi : t;
}

static inline int32_t hiz_cvtt(float v)
{
#if defined(__i386__) && defined(__SSE__)
    int32_t i;
    __asm__("cvttss2si %1, %0" : "=r"(i) : "x"(v));
    return i;
#else
    return (int32_t)v;
#endif
}

static inline int32_t hiz_floori(float v)
{
    int32_t i = hiz_cvtt(v);
    return i - (int32_t)(v < (float)i);
}

static inline uint32_t hiz_fls32(uint32_t x)
{
#if defined(__i386__) && defined(__GNUC__)
    uint32_t r;
    __asm__("bsrl %1, %0" : "=r"(r) : "rm"(x));
    return r;
#else
    return 31u - (uint32_t)__builtin_clz(x);
#endif
}

OCC_HOT_BEGIN

/* Build levels 1..4 (32x16 -> 16x8 -> 8x4 -> 4x2) exact 2x2 Max-Z from L0 (64x32 D16). */
void hiz_v2_build_mips(uint16_t *buf, hiz_v2_pyr_t *out)
{
    uint32_t l;
    for (l = 0u; l < HIZ_MIPS; l++)
        out->mip[l] = buf + k_hiz_mip_off[l];
    for (l = 0u; l < HIZ_MIPS - 1u; l++) {
        const uint16_t *src = buf + k_hiz_mip_off[l];
        uint16_t *dst = buf + k_hiz_mip_off[l + 1u];
        uint32_t sw = HIZ_BASE_W >> l;
        uint32_t dw = sw >> 1;
        uint32_t dh = (HIZ_BASE_H >> l) >> 1;
        uint32_t y, x;
        for (y = 0u; y < dh; y++) {
            const uint16_t *r0 = src + (y << 1) * sw;
            const uint16_t *r1 = r0 + sw;
            uint16_t *dr = dst + y * dw;
            for (x = 0u; x < dw; x++) {
                uint32_t sx = x << 1;
                uint16_t m0 = hiz_max2(r0[sx], r0[sx + 1u]);
                uint16_t m1 = hiz_max2(r1[sx], r1[sx + 1u]);
                dr[x] = hiz_max2(m0, m1);
            }
        }
    }
    out->valid = 1u;
}

/* Conservative downsample from 256x144 reciprocal q (0=far, 65535=near) -> 64x32 D16 Max-Z (0xFFFF=far, 0=near).
 * Partition sy0=(ty*9+1)>>1 .. sy1=((ty+1)*9+1)>>1 matches inverse ty=(y*14564)>>16 bit-exact for all y in [0..143]. */
void hiz_v2_downsample_zb(const uint16_t *zb256, uint16_t *l0_64x32)
{
    uint32_t ty, tx;
    for (ty = 0u; ty < HIZ_BASE_H; ty++) {
        uint32_t sy0 = (ty * 9u + 1u) >> 1;
        uint32_t sy1 = ((ty + 1u) * 9u + 1u) >> 1;
        uint16_t *dst = l0_64x32 + ty * HIZ_BASE_W;
        for (tx = 0u; tx < HIZ_BASE_W; tx++) {
            uint32_t sx = tx << 2, sy;
            uint16_t mn = 0xFFFFu;
            for (sy = sy0; sy < sy1; sy++) {
                const uint16_t *row = zb256 + (sy << 8) + sx;
                uint16_t m0 = hiz_min2(row[0], row[1]);
                uint16_t m1 = hiz_min2(row[2], row[3]);
                mn = hiz_min2(mn, hiz_min2(m0, m1));
            }
            dst[tx] = (uint16_t)(0xFFFFu - mn);
        }
    }
}

/* 1-frame conservative reprojection guard: falls back to all-visible on camera cut/teleport
 * (moved > 4 world units, turned > 45 deg, skipped frame, or first frame). */
void hiz_v2_frame_begin(const float *cam_pos, const float *cam_fwd, uint32_t frame_no)
{
    float dx = cam_pos[0] - g_hiz_v2.prev_pos[0];
    float dy = cam_pos[1] - g_hiz_v2.prev_pos[1];
    float dz = cam_pos[2] - g_hiz_v2.prev_pos[2];
    float d2 = dx * dx + dy * dy + dz * dz;
    float dot = cam_fwd[0] * g_hiz_v2.prev_fwd[0]
              + cam_fwd[1] * g_hiz_v2.prev_fwd[1]
              + cam_fwd[2] * g_hiz_v2.prev_fwd[2];
    uint32_t cut = (uint32_t)((g_hiz_v2.prev_cam_valid == 0u)
                 | (frame_no != g_hiz_v2.prev_frame_no + 1u)
                 | (d2 > 16.0f)
                 | (dot < 0.70710678f));
    uint32_t prev_idx = g_hiz_v2.cur_idx & 1u;
    g_hiz_v2.pyr[prev_idx].valid = (uint8_t)(g_hiz_v2.pyr[prev_idx].valid & (uint8_t)(1u - cut));
    g_hiz_v2.cur_idx = frame_no & 1u;
    g_hiz_v2.pyr[g_hiz_v2.cur_idx].valid = 0u;
    g_hiz_v2.prev_pos[0] = cam_pos[0]; g_hiz_v2.prev_pos[1] = cam_pos[1]; g_hiz_v2.prev_pos[2] = cam_pos[2];
    g_hiz_v2.prev_fwd[0] = cam_fwd[0]; g_hiz_v2.prev_fwd[1] = cam_fwd[1]; g_hiz_v2.prev_fwd[2] = cam_fwd[2];
    g_hiz_v2.prev_frame_no = frame_no;
    g_hiz_v2.prev_cam_valid = 1u;
    g_hiz_v2.cam_cut = (uint8_t)cut;
    memset(g_hiz_v2.vis_bits, 0xFF, sizeof(g_hiz_v2.vis_bits));
}

/* Populate active double-buffered 5-level Max-Z pyramid from live 256x144 occ_zb. */
void hiz_v2_ingest_zb(const uint16_t *zb256)
{
    uint32_t ok = (uint32_t)((g_hiz_v2.hiz_buf != 0) & (zb256 != 0) & (g_hiz_v2.hiz_bytes >= HIZ_BYTES_DBL));
    if (ok) {
        uint32_t idx = g_hiz_v2.cur_idx & 1u;
        uint16_t *dst = (uint16_t *)g_hiz_v2.hiz_buf + idx * HIZ_TEXELS_ONE;
        hiz_v2_downsample_zb(zb256, dst);
        hiz_v2_build_mips(dst, &g_hiz_v2.pyr[idx]);
    }
}

/* Branchless conservative 5-level D16 Max-Z screen-rect query (zero false culls).
 * Returns 1 if potentially visible (conservative on invalid/near-plane/clamp/tie), 0 if occluded. */
int hiz_v2_aabb_visible(const hiz_v2_pyr_t *p, int32_t x0, int32_t y0,
                        int32_t x1, int32_t y1, uint16_t min_z, uint8_t near_clip)
{
    uintptr_t pm = (uintptr_t)0 - (uintptr_t)(p != 0);
    const hiz_v2_pyr_t *q = (const hiz_v2_pyr_t *)(((uintptr_t)p & pm) | ((uintptr_t)&k_hiz_v2_empty & ~pm));
    uint32_t force_vis = (uint32_t)((q->valid == 0u) | (near_clip != 0u) | (min_z == 0u));
    uint32_t offscreen = (uint32_t)((x1 < 0) | (y1 < 0) | (x0 >= (int32_t)HIZ_BASE_W) | (y0 >= (int32_t)HIZ_BASE_H));
    int32_t cx0 = hiz_clamp32(x0, 0, (int32_t)HIZ_BASE_W - 1);
    int32_t cy0 = hiz_clamp32(y0, 0, (int32_t)HIZ_BASE_H - 1);
    int32_t cx1 = hiz_clamp32(x1, 0, (int32_t)HIZ_BASE_W - 1);
    int32_t cy1 = hiz_clamp32(y1, 0, (int32_t)HIZ_BASE_H - 1);
    uint32_t inv_box = (uint32_t)((cx0 > cx1) | (cy0 > cy1));
    uint32_t skip = (uint32_t)(force_vis | offscreen | inv_box);
    uint32_t keep_m = (uint32_t)(skip == 0u);
    uint32_t ux0 = (uint32_t)cx0 & (0u - keep_m);
    uint32_t uy0 = (uint32_t)cy0 & (0u - keep_m);
    uint32_t ux1 = (uint32_t)cx1 & (0u - keep_m);
    uint32_t uy1 = (uint32_t)cy1 & (0u - keep_m);
    uint32_t dx = ux1 - ux0, dy = uy1 - uy0;
    uint32_t span = dx > dy ? dx : dy;
    uint32_t l = hiz_fls32(span | 1u);
    l = l >= HIZ_MIPS ? (HIZ_MIPS - 1u) : l;
    l += (uint32_t)((l < HIZ_MIPS - 1u) &
                    (((ux0 >> l) + 1u < (ux1 >> l)) | ((uy0 >> l) + 1u < (uy1 >> l))));
    {
        uint32_t mw = (HIZ_BASE_W >> l) & (0u - keep_m);
        uint32_t tx0 = ux0 >> l, tx1 = ux1 >> l;
        uint32_t ty0 = uy0 >> l, ty1 = uy1 >> l;
        const uint16_t *mp = q->mip[l];
        uintptr_t mm = (uintptr_t)0 - (uintptr_t)((keep_m != 0u) & (mp != 0));
        const uint16_t *m = (const uint16_t *)(((uintptr_t)mp & mm) | ((uintptr_t)k_hiz_v2_far & ~mm));
        uint32_t r0 = ty0 * mw, r1 = ty1 * mw;
        uint32_t c0 = tx0;
        uint32_t c1 = c0 + (uint32_t)(c0 < tx1);
        uint32_t c2 = c1 + (uint32_t)(c1 < tx1);
        uint32_t c3 = tx1;
        uint16_t z0 = hiz_max2(hiz_max2(m[r0 + c0], m[r0 + c1]), hiz_max2(m[r0 + c2], m[r0 + c3]));
        uint16_t z1 = hiz_max2(hiz_max2(m[r1 + c0], m[r1 + c1]), hiz_max2(m[r1 + c2], m[r1 + c3]));
        uint16_t max_z = hiz_max2(z0, z1);
        uint32_t vis = (uint32_t)(min_z <= max_z);
        uint32_t not_off = 1u - offscreen;
        vis = (vis & not_off) | force_vis | (inv_box & not_off);
        return (int)(vis != 0u);
    }
}

/* Pentium III SSE1 4-wide batch AABB test (0 SSE2, 0 __udivdi3, 0 branches).
 * Returns 4-bit mask where bit k == 1 iff lane k is potentially visible. */
uint32_t hiz_v2_aabb_visible4(const hiz_v2_pyr_t *p, const hiz_v2_aabb4_t *b)
{
    const hiz_v4f z0   = { 0.0f, 0.0f, 0.0f, 0.0f };
    const hiz_v4f wmax = { 63.0f, 63.0f, 63.0f, 63.0f };
    const hiz_v4f hmax = { 31.0f, 31.0f, 31.0f, 31.0f };
    const hiz_v4f wlim = { 64.0f, 64.0f, 64.0f, 64.0f };
    const hiz_v4f hlim = { 32.0f, 32.0f, 32.0f, 32.0f };
    hiz_v4f vx0 = *(const hiz_v4f *)b->x0;
    hiz_v4f vy0 = *(const hiz_v4f *)b->y0;
    hiz_v4f vx1 = *(const hiz_v4f *)b->x1;
    hiz_v4f vy1 = *(const hiz_v4f *)b->y1;
    hiz_v4f m_off = __builtin_ia32_orps(
        __builtin_ia32_orps(__builtin_ia32_cmpltps(vx1, z0), __builtin_ia32_cmpltps(vy1, z0)),
        __builtin_ia32_orps(__builtin_ia32_cmpgeps(vx0, wlim), __builtin_ia32_cmpgeps(vy0, hlim)));
    hiz_v4f m_inv = __builtin_ia32_orps(__builtin_ia32_cmpltps(vx1, vx0), __builtin_ia32_cmpltps(vy1, vy0));
    uint32_t off_m = (uint32_t)__builtin_ia32_movmskps(m_off);
    uint32_t inv_m = (uint32_t)__builtin_ia32_movmskps(m_inv) & ~off_m;
    float cx0[4] __attribute__((aligned(16)));
    float cy0[4] __attribute__((aligned(16)));
    float cx1[4] __attribute__((aligned(16)));
    float cy1[4] __attribute__((aligned(16)));
    uint32_t k, res = 0u;
    *(hiz_v4f *)cx0 = __builtin_ia32_minps(__builtin_ia32_maxps(vx0, z0), wmax);
    *(hiz_v4f *)cy0 = __builtin_ia32_minps(__builtin_ia32_maxps(vy0, z0), hmax);
    *(hiz_v4f *)cx1 = __builtin_ia32_minps(__builtin_ia32_maxps(vx1, z0), wmax);
    *(hiz_v4f *)cy1 = __builtin_ia32_minps(__builtin_ia32_maxps(vy1, z0), hmax);
    for (k = 0u; k < 4u; k++) {
        uint32_t is_off = (off_m >> k) & 1u;
        int32_t ix0 = hiz_cvtt(cx0[k]) | (int32_t)(is_off << 6);
        int32_t iy0 = hiz_cvtt(cy0[k]);
        int32_t ix1 = hiz_cvtt(cx1[k]);
        int32_t iy1 = hiz_cvtt(cy1[k]);
        uint8_t nc = (uint8_t)(b->near_clip[k] | ((inv_m >> k) & 1u));
        res |= (uint32_t)hiz_v2_aabb_visible(p, ix0, iy0, ix1, iy1, b->min_z[k], nc) << k;
    }
    return res;
}

/* Bridge from occ.c 256x144 screen box + reciprocal qn -> 64x32 D16 Max-Z pyramid query.
 * Returns 1 if potentially visible, 0 if provably occluded. */
int hiz_v2_query_occ_box(float fx0, float fy0, float fx1, float fy1, float qn)
{
    uint32_t off = (uint32_t)((fx1 < -2.0f) | (fy1 < -2.0f) | (fx0 > 258.0f) | (fy0 > 146.0f));
    int32_t bx0 = hiz_clamp32(hiz_floori(hiz_clampf(fx0, -4.0f, 260.0f)) - 1, 0, 255);
    int32_t bx1 = hiz_clamp32(hiz_floori(hiz_clampf(fx1, -4.0f, 260.0f)) + 1, 0, 255);
    int32_t by0 = hiz_clamp32(hiz_floori(hiz_clampf(fy0, -4.0f, 148.0f)) - 1, 0, 143);
    int32_t by1 = hiz_clamp32(hiz_floori(hiz_clampf(fy1, -4.0f, 148.0f)) + 1, 0, 143);
    int32_t x0 = (bx0 >> 2) | (int32_t)(off << 6);
    int32_t x1 = bx1 >> 2;
    int32_t y0 = (int32_t)(((uint32_t)by0 * 14564u) >> 16);
    int32_t y1 = (int32_t)(((uint32_t)by1 * 14564u) >> 16);
    float qm = qn * 1.02f + 2.0f;
    uint8_t nc = (uint8_t)((qm >= 65535.0f) | (!(qm >= 0.0f)) | (!(fx0 <= fx1)) | (!(fy0 <= fy1)));
    float qcl = hiz_clampf(qm, 0.0f, 65535.0f);
    uint16_t min_z = (uint16_t)(65535u - (uint32_t)hiz_cvtt(qcl));
    const hiz_v2_pyr_t *cur = &g_hiz_v2.pyr[g_hiz_v2.cur_idx & 1u];
    int vis = hiz_v2_aabb_visible(cur, x0, y0, x1, y1, min_z, nc);
    g_hiz_v2.q_total++;
    g_hiz_v2.q_culled += (uint32_t)(vis == 0);
    return vis;
}

void hiz_v2_vis_set(uint32_t obj_id, uint32_t visible)
{
    uint32_t idx = obj_id & (HIZ_VIS_MAX_OBJS - 1u);
    uint32_t w = idx >> 5;
    uint32_t mask = 1u << (idx & 31u);
    uint32_t bit = (uint32_t)(visible != 0u);
    g_hiz_v2.vis_bits[w] = (g_hiz_v2.vis_bits[w] & ~mask) | ((0u - bit) & mask);
}

uint32_t hiz_v2_vis_bit(uint32_t obj_id)
{
    uint32_t idx = obj_id & (HIZ_VIS_MAX_OBJS - 1u);
    return (g_hiz_v2.vis_bits[idx >> 5] >> (idx & 31u)) & 1u;
}

const hiz_v2_pyr_t *hiz_v2_cur_pyr(void)
{
    return &g_hiz_v2.pyr[g_hiz_v2.cur_idx & 1u];
}

OCC_HOT_END

/* ---- Memory Contracts: occ_v2_hiz (ELASTIC 0..12 KiB) & occ_v2_cache (Z_LRU 0..512 KiB / 4 MiB disk) ---- */
#ifndef H7_HIZ_V2_HOSTTEST
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os", "no-tree-vectorize")
#endif

static mem_handle_t occ_h_hiz_v2, occ_h_cache_v2;

MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 0u, HIZ_CEIL_BYTES, HIZ_CEIL_BYTES,
                 0u, MEM_FLAG_FENCE_DEFER | 60u, 0u, PQ_CULL);
MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 0u, HIZ_CACHE_TARGET_BYTES, HIZ_CACHE_CEIL_BYTES,
                 0u, MEM_FLAG_BACK_Z_LRU | MEM_FLAG_FENCE_DEFER | 40u, 0u, PQ_CULL);

static void hiz_v2_hiz_rebind(void *base, uint32_t granted, void *ctx)
{
    uint32_t ok = (uint32_t)((base != 0) & (granted >= HIZ_BYTES_DBL));
    uintptr_t mask = (uintptr_t)0 - (uintptr_t)ok;
    (void)ctx;
    g_hiz_v2.hiz_buf = (uint8_t *)((uintptr_t)base & mask);
    g_hiz_v2.hiz_bytes = granted & (0u - ok);
    g_hiz_v2.pyr[0].valid = 0u;
    g_hiz_v2.pyr[1].valid = 0u;
}

static void hiz_v2_cache_rebind(void *base, uint32_t granted, void *ctx)
{
    uint32_t ok = (uint32_t)((base != 0) & (granted >= HIZ_CACHE_PRIORS_OFF));
    uintptr_t mask = (uintptr_t)0 - (uintptr_t)ok;
    uint8_t *p = (uint8_t *)((uintptr_t)base & mask);
    (void)ctx;
    g_hiz_v2.cache_buf = p;
    g_hiz_v2.cache_bytes = granted & (0u - ok);
    occ_cull_bind_rng((void *)(((uintptr_t)p + HIZ_CACHE_RNG_OFF) & mask));
    occ_objects_bind_fxs((void *)(((uintptr_t)p + HIZ_CACHE_FXS_OFF) & mask));
}

static const mem_client_desc_t k_hiz_l1_desc = {
    .contract = {
        .req = { HIZ_V2_ID_HIZ, 64u, 0u, HIZ_CEIL_BYTES, HIZ_CEIL_BYTES,
                 MEM_FLAG_FENCE_DEFER | 60u, (uint8_t)MEM_LIFE_MAP,
                 (uint8_t)MEM_CLASS_CPU, (uint8_t)MEM_OOM_DEGRADE, 0u },
        .step_bytes = 0u, .profile = (uint8_t)MEM_PROFILE_CONTINUOUS,
        .zone = (uint8_t)MEM_ZONE_GENERAL, .reserved = 0u
    },
    .fixed_hdr_bytes = 0u, .elem_bytes = 1u, .grow_quantum = 4096u, .disk_max_bytes = 0u,
    .on_rebind = hiz_v2_hiz_rebind, .ctx = 0, .client_id = (uint16_t)HIZ_V2_ID_HIZ,
    .pf_stage = (uint8_t)PQ_CULL, .domain = GOV_DOM_CPU_CACHE, .base_prio = 60u, .reserved = { 0, 0, 0 }
};

static const mem_client_desc_t k_cache_l1_desc = {
    .contract = {
        .req = { HIZ_V2_ID_CACHE, 64u, 0u, HIZ_CACHE_TARGET_BYTES, HIZ_CACHE_CEIL_BYTES,
                 MEM_FLAG_BACK_Z_LRU | MEM_FLAG_FENCE_DEFER | 40u, (uint8_t)MEM_LIFE_MAP,
                 (uint8_t)MEM_CLASS_CPU, (uint8_t)MEM_OOM_DEGRADE, 0u },
        .step_bytes = 0u, .profile = (uint8_t)MEM_PROFILE_CONTINUOUS,
        .zone = (uint8_t)MEM_ZONE_GENERAL, .reserved = 0u
    },
    .fixed_hdr_bytes = 0u, .elem_bytes = 1u, .grow_quantum = 16384u, .disk_max_bytes = HIZ_CACHE_DISK_BYTES,
    .on_rebind = hiz_v2_cache_rebind, .ctx = 0, .client_id = (uint16_t)HIZ_V2_ID_CACHE,
    .pf_stage = (uint8_t)PQ_CULL, .domain = GOV_DOM_CPU_CACHE, .base_prio = 40u, .reserved = { 0, 0, 0 }
};

static void hiz_v2_hiz_drop_backing(void)
{
    if (g_hiz_v2.hiz_from_tlsf && g_hiz_v2.hiz_buf) {
        void *p = g_hiz_v2.hiz_buf;
        g_hiz_v2.hiz_from_tlsf = 0u;
        hiz_v2_hiz_rebind(0, 0u, 0);
        mem_tlsf_free_v2(p);
    } else if (occ_h_hiz_v2.id) {
        mem_release(&occ_h_hiz_v2);
    } else {
        hiz_v2_hiz_rebind(0, 0u, 0);
    }
}

static void hiz_v2_cache_drop_backing(void)
{
    if (g_hiz_v2.cache_from_tlsf && g_hiz_v2.cache_buf) {
        void *p = g_hiz_v2.cache_buf;
        g_hiz_v2.cache_from_tlsf = 0u;
        g_hiz_v2.cache_alloc_b = 0u;
        hiz_v2_cache_rebind(0, 0u, 0);
        mem_tlsf_free_v2(p);
    } else if (occ_h_cache_v2.id) {
        g_hiz_v2.cache_alloc_b = 0u;
        mem_release(&occ_h_cache_v2);
    } else {
        g_hiz_v2.cache_alloc_b = 0u;
        hiz_v2_cache_rebind(0, 0u, 0);
    }
}

static uint32_t hiz_v2_live_need_cb(void *ctx)
{
    return ((const hiz_v2_slot_t *)ctx)->live_b;
}

/* Authoritative Ring-0 grow/shrink callback for occ_v2_hiz:
 *   - new_b < HIZ_BYTES_DBL (including 0 on reclaim_sync): synchronously frees backing & clears hiz_buf + pyr[0..1].valid.
 *   - new_b >= HIZ_BYTES_DBL: binds single backing (Ring-0 base -> Ring-0 TLSF -> L1 fallback only when TLSF unavailable). */
static uint32_t hiz_v2_hiz_v2_cb(void *base, uint32_t new_b, void *ctx)
{
    ((hiz_v2_slot_t *)ctx)->granted_b = new_b;
    if (new_b < HIZ_BYTES_DBL) {
        hiz_v2_hiz_drop_backing();
        return 0u;
    }
    if (base) {
        if (g_hiz_v2.hiz_from_tlsf || occ_h_hiz_v2.id) hiz_v2_hiz_drop_backing();
        hiz_v2_hiz_rebind(base, new_b, 0);
        return g_hiz_v2.hiz_bytes;
    }
    if (g_hiz_v2.hiz_buf && g_hiz_v2.hiz_bytes >= HIZ_BYTES_DBL) {
        if (occ_h_hiz_v2.id) (void)mem_need(&occ_h_hiz_v2, new_b);
        return g_hiz_v2.hiz_bytes;
    }
    {
        void *p = mem_tlsf_alloc_v2(new_b);
        if (p) {
            g_hiz_v2.hiz_from_tlsf = 1u;
            hiz_v2_hiz_rebind(p, new_b, 0);
            return g_hiz_v2.hiz_bytes;
        }
    }
    if (!occ_h_hiz_v2.id) (void)mem_bind_client(&occ_h_hiz_v2, &k_hiz_l1_desc);
    else (void)mem_need(&occ_h_hiz_v2, new_b);
    return g_hiz_v2.hiz_bytes;
}

/* Authoritative Ring-0 grow/shrink callback for occ_v2_cache:
 *   - new_b < HIZ_CACHE_PRIORS_OFF (including 0 on reclaim_sync): synchronously frees backing & clears cache_buf, rng, fxs.
 *   - new_b >= HIZ_CACHE_PRIORS_OFF: binds single backing (Ring-0 base -> Ring-0 TLSF -> L1 fallback only when TLSF unavailable). */
static uint32_t hiz_v2_cache_v2_cb(void *base, uint32_t new_b, void *ctx)
{
    ((hiz_v2_slot_t *)ctx)->granted_b = new_b;
    if (new_b < HIZ_CACHE_PRIORS_OFF) {
        hiz_v2_cache_drop_backing();
        return 0u;
    }
    if (base) {
        if (g_hiz_v2.cache_from_tlsf || occ_h_cache_v2.id) hiz_v2_cache_drop_backing();
        g_hiz_v2.cache_alloc_b = new_b;
        hiz_v2_cache_rebind(base, new_b, 0);
        return g_hiz_v2.cache_bytes;
    }
    if (g_hiz_v2.cache_from_tlsf && g_hiz_v2.cache_buf) {
        if (new_b <= g_hiz_v2.cache_alloc_b) {
            g_hiz_v2.cache_bytes = new_b;
            return new_b;
        }
        {
            void *np = mem_tlsf_alloc_v2(new_b);
            if (np) {
                void *old = g_hiz_v2.cache_buf;
                uint32_t cpy = g_hiz_v2.cache_bytes < new_b ? g_hiz_v2.cache_bytes : new_b;
                memcpy(np, old, cpy);
                g_hiz_v2.cache_alloc_b = new_b;
                hiz_v2_cache_rebind(np, new_b, 0);
                mem_tlsf_free_v2(old);
                return g_hiz_v2.cache_bytes;
            }
        }
        return g_hiz_v2.cache_bytes;
    }
    if (!occ_h_cache_v2.id) {
        void *p = mem_tlsf_alloc_v2(new_b);
        if (p) {
            g_hiz_v2.cache_from_tlsf = 1u;
            g_hiz_v2.cache_alloc_b = new_b;
            hiz_v2_cache_rebind(p, new_b, 0);
            return g_hiz_v2.cache_bytes;
        }
        (void)mem_bind_client(&occ_h_cache_v2, &k_cache_l1_desc);
        if (occ_h_cache_v2.id && new_b > occ_h_cache_v2.granted_bytes)
            (void)mem_need(&occ_h_cache_v2, new_b);
    } else {
        (void)mem_need(&occ_h_cache_v2, new_b);
    }
    return g_hiz_v2.cache_bytes;
}

uint32_t hiz_v2_cache_spill_z(uint32_t bytes)
{
    uint32_t avail = g_hiz_v2.cache_bytes > HIZ_CACHE_PRIORS_OFF
                   ? (g_hiz_v2.cache_bytes - HIZ_CACHE_PRIORS_OFF) : 0u;
    uint32_t len = bytes < avail ? bytes : avail;
    if (g_hiz_v2.h_cache_v2 && g_hiz_v2.cache_buf && len >= (uint32_t)sizeof(hiz_v2_prior_hdr_t)) {
        if (mem_disk_store_v2(g_hiz_v2.h_cache_v2, g_hiz_v2.map_key,
                              g_hiz_v2.cache_buf + HIZ_CACHE_PRIORS_OFF, len) >= 0) {
            g_hiz_v2.disk_spills++;
            return len;
        }
    }
    return 0u;
}

uint32_t hiz_v2_cache_fetch_z(uint32_t map_key, void *dst, uint32_t cap)
{
    uint32_t got = 0u;
    if (g_hiz_v2.h_cache_v2 && dst && cap >= (uint32_t)sizeof(hiz_v2_prior_hdr_t)) {
        got = mem_disk_fetch_v2(g_hiz_v2.h_cache_v2, map_key, dst, cap);
        g_hiz_v2.disk_fetches += (uint32_t)(got > 0u);
    }
    return got;
}

static uint32_t hiz_v2_cache_spill_cb(void *base, uint32_t bytes, void *ctx)
{
    (void)base; (void)ctx;
    return hiz_v2_cache_spill_z(bytes);
}

void hiz_v2_mem_release(void)
{
    g_hiz_v2.hiz_slot.live_b = 0u;
    g_hiz_v2.cache_slot.live_b = 0u;
    g_hiz_v2.active = 0u;
    if (mem_v2_is_active()) {
        if (g_hiz_v2.h_hiz_v2) {
            (void)mem_need_v2(g_hiz_v2.h_hiz_v2, 0u);
            g_hiz_v2.hiz_slot.granted_b = 0u;
        }
        if (g_hiz_v2.h_cache_v2) {
            (void)hiz_v2_cache_spill_z(g_hiz_v2.cache_bytes);
            (void)mem_need_v2(g_hiz_v2.h_cache_v2, 0u);
            g_hiz_v2.cache_slot.granted_b = 0u;
        }
    }
    if (g_hiz_v2.hiz_buf || occ_h_hiz_v2.id) hiz_v2_hiz_drop_backing();
    if (g_hiz_v2.cache_buf || occ_h_cache_v2.id) hiz_v2_cache_drop_backing();
}

/* Single-authoritative allocator sync:
 *   - OXOS Ring-0 MM v2 active (ordinal 453): binds & drives backing solely via oxos_mm_v2 callbacks (0 double-alloc).
 *   - Legacy Cerbios/stock kernel (!mem_v2_is_active()): falls back to src/memory.c L1 IoC contracts only. */
uint32_t hiz_v2_mem_sync(uint32_t active, uint32_t map_key, uint32_t prior_bytes)
{
    uint32_t hiz_want, cache_want;
    if (!active) {
        hiz_v2_mem_release();
        return 0u;
    }
    hiz_want = HIZ_CEIL_BYTES;
    cache_want = prior_bytes < HIZ_CACHE_TARGET_BYTES ? HIZ_CACHE_TARGET_BYTES : prior_bytes;
    if (cache_want > HIZ_CACHE_CEIL_BYTES) cache_want = HIZ_CACHE_CEIL_BYTES;
    g_hiz_v2.active = 1u;
    g_hiz_v2.hiz_slot.live_b = hiz_want;
    g_hiz_v2.cache_slot.live_b = cache_want;
    if (mem_v2_is_active()) {
        if (!g_hiz_v2.h_hiz_v2) {
            oxos_mm_contract_t c = {
                0u, HIZ_CEIL_BYTES, 0u, 0u, 0u, (uint16_t)HIZ_V2_ID_HIZ, 600u,
                (uint8_t)MM_CLS_ELASTIC, (uint8_t)MEM_ZONE_GENERAL, 60u, 2u,
                hiz_v2_live_need_cb, hiz_v2_hiz_v2_cb, hiz_v2_hiz_v2_cb, 0, &g_hiz_v2.hiz_slot
            };
            if (mem_bind_client_v2(&g_hiz_v2.h_hiz_v2, &c, hiz_want))
                (void)hiz_v2_hiz_v2_cb(0, hiz_want, &g_hiz_v2.hiz_slot);
        } else {
            uint32_t g = mem_need_v2(g_hiz_v2.h_hiz_v2, hiz_want);
            if (g >= HIZ_BYTES_DBL && !g_hiz_v2.hiz_buf)
                (void)hiz_v2_hiz_v2_cb(0, g, &g_hiz_v2.hiz_slot);
        }
        if (!g_hiz_v2.h_cache_v2) {
            oxos_mm_contract_t c = {
                0u, HIZ_CACHE_CEIL_BYTES, 0u, 0u, HIZ_CACHE_DISK_BYTES, (uint16_t)HIZ_V2_ID_CACHE, 300u,
                (uint8_t)MM_CLS_Z_LRU, (uint8_t)MEM_ZONE_GENERAL, 40u, 1u,
                hiz_v2_live_need_cb, hiz_v2_cache_v2_cb, hiz_v2_cache_v2_cb, hiz_v2_cache_spill_cb, &g_hiz_v2.cache_slot
            };
            if (mem_bind_client_v2(&g_hiz_v2.h_cache_v2, &c, cache_want))
                (void)hiz_v2_cache_v2_cb(0, cache_want, &g_hiz_v2.cache_slot);
        } else {
            uint32_t g = mem_need_v2(g_hiz_v2.h_cache_v2, cache_want);
            if (g >= HIZ_CACHE_PRIORS_OFF && !g_hiz_v2.cache_buf)
                (void)hiz_v2_cache_v2_cb(0, g, &g_hiz_v2.cache_slot);
        }
    } else {
        if (!occ_h_hiz_v2.id) {
            (void)mem_bind_client(&occ_h_hiz_v2, &k_hiz_l1_desc);
        } else if (mem_pending_shrink(&occ_h_hiz_v2)) {
            mem_release(&occ_h_hiz_v2);
        } else {
            (void)mem_need(&occ_h_hiz_v2, hiz_want);
        }
        if (!occ_h_cache_v2.id) {
            (void)mem_bind_client(&occ_h_cache_v2, &k_cache_l1_desc);
        } else if (mem_pending_shrink(&occ_h_cache_v2)) {
            mem_release(&occ_h_cache_v2);
        } else {
            (void)mem_need(&occ_h_cache_v2, cache_want);
        }
    }
    if (map_key != g_hiz_v2.map_key && g_hiz_v2.cache_buf) {
        if (g_hiz_v2.map_key) (void)hiz_v2_cache_spill_z(g_hiz_v2.cache_bytes);
        g_hiz_v2.map_key = map_key;
        (void)hiz_v2_cache_fetch_z(map_key, g_hiz_v2.cache_buf + HIZ_CACHE_PRIORS_OFF,
                                   g_hiz_v2.cache_bytes - HIZ_CACHE_PRIORS_OFF);
    }
    return (uint32_t)((g_hiz_v2.hiz_buf != 0) & (g_hiz_v2.cache_buf != 0));
}

#ifndef H7_HIZ_V2_HOSTTEST
#pragma GCC pop_options
#endif
