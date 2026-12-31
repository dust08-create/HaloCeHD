/* SPDX-License-Identifier: MIT
 * occ_hiz_v2.c -- Consolidated Tier-3 Hi-Z Culler v2 (#1376).
 *
 * #included by src/occ.c (unity build) and compiled standalone by
 * tools/hosttest/occ_hiz_v2_test.go (-march=pentium3 -Os -mno-sse2).
 *
 * Owns ONE memory contract (tools/h7/data/mem_contracts.tsv):
 *   occ_v2_cache : Z_LRU (0..512 KiB RAM / 4 MiB Z:\h720\occ\<map>.occ, prio 40, CPU-only)
 *                  strictly for persistent per-map conservative cluster/portal visibility priors
 *                  (zero transient rng/fxs scratch).
 *
 * Queries operate directly over the single authoritative 4-level PIII MMX dual min+max pyramid
 * (`occ_hiz_pyr`, 48 KiB STEPPED RELOCATABLE_CPU in src/occ.c / src/occ_raster.c) — zero duplicate
 * pyramid allocation and zero duplicate downsample pass.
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
#else
typedef v4f hiz_v4f;
#endif

hiz_v2_state_t g_hiz_v2;

static const uint16_t k_hiz_v2_w[5]   = { 256u, 128u, 64u, 32u, 16u };
static const uint16_t k_hiz_v2_off[5] = { 0u, 0u, 9216u, 11520u, 12096u };

static inline int32_t hiz_v2_clamp32(int32_t v, int32_t lo, int32_t hi)
{
    int32_t t = v < lo ? lo : v;
    return t > hi ? hi : t;
}

static inline int32_t hiz_v2_cvtt(float v)
{
#if defined(__i386__) && defined(__SSE__)
    int32_t i;
    __asm__("cvttss2si %1, %0" : "=r"(i) : "x"(v));
    return i;
#else
    return (int32_t)v;
#endif
}

OCC_HOT_BEGIN

/* Camera-cut guard & per-frame visibility-bit reset (default 1 = visible). */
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
    g_hiz_v2.pyr.valid = 0u;
    g_hiz_v2.prev_pos[0] = cam_pos[0]; g_hiz_v2.prev_pos[1] = cam_pos[1]; g_hiz_v2.prev_pos[2] = cam_pos[2];
    g_hiz_v2.prev_fwd[0] = cam_fwd[0]; g_hiz_v2.prev_fwd[1] = cam_fwd[1]; g_hiz_v2.prev_fwd[2] = cam_fwd[2];
    g_hiz_v2.prev_frame_no = frame_no;
    g_hiz_v2.prev_cam_valid = 1u;
    g_hiz_v2.cam_cut = (uint8_t)cut;
    memset(g_hiz_v2.vis_bits, 0xFF, sizeof(g_hiz_v2.vis_bits));
}

/* Bind non-owning view onto the single authoritative occ_hiz_pyr dual min+max pyramid. */
void hiz_v2_bind_pyr(const uint16_t *hmin, const uint16_t *hmax, uint8_t valid)
{
    uint32_t ok = (uint32_t)((hmin != 0) & (hmax != 0) & (valid != 0u));
    g_hiz_v2.pyr.hmin  = ok ? hmin : 0;
    g_hiz_v2.pyr.hmax  = ok ? hmax : 0;
    g_hiz_v2.pyr.valid = (uint8_t)ok;
}

/* Conservative O(1) query over the single 4-level dual min+max Hi-Z pyramid (256x144 L0 coords,
 * reciprocal depth need_q: larger = nearer, 0 = far).
 * Returns 1 if potentially visible (conservative on invalid/near-plane/clamp/tie/ambiguous),
 * 0 iff offscreen or every pixel in the box is provably nearer (min_q > need_q). Zero false culls. */
int hiz_v2_aabb_visible(const hiz_v2_pyr_t *p, int32_t x0, int32_t y0,
                        int32_t x1, int32_t y1, uint16_t need_q, uint8_t near_clip)
{
    int32_t cx0, cy0, cx1, cy1, bw, bh, span, lv;
    if (!p || !p->valid || !p->hmin || !p->hmax || near_clip || need_q == 0xFFFFu)
        return 1;
    if (x1 < 0 || y1 < 0 || x0 >= (int32_t)HIZ_PYR_W || y0 >= (int32_t)HIZ_PYR_H)
        return 0;
    cx0 = hiz_v2_clamp32(x0, 0, (int32_t)HIZ_PYR_W - 1);
    cy0 = hiz_v2_clamp32(y0, 0, (int32_t)HIZ_PYR_H - 1);
    cx1 = hiz_v2_clamp32(x1, 0, (int32_t)HIZ_PYR_W - 1);
    cy1 = hiz_v2_clamp32(y1, 0, (int32_t)HIZ_PYR_H - 1);
    if (cx0 > cx1 || cy0 > cy1)
        return 1;
    bw = cx1 - cx0 + 1;
    bh = cy1 - cy0 + 1;
    span = bw > bh ? bw : bh;
    lv = (span <= 2) ? 1 : (span <= 4) ? 2 : (span <= 8) ? 3 : 4;
    for (; lv >= 1; lv--) {
        int32_t mx0 = cx0 >> lv, mx1 = cx1 >> lv, my0 = cy0 >> lv, my1 = cy1 >> lv;
        int32_t w = (int32_t)k_hiz_v2_w[lv], mx, my, all_hid = 1;
        const uint16_t *mn  = p->hmin + k_hiz_v2_off[lv];
        const uint16_t *mxp = p->hmax + k_hiz_v2_off[lv];
        for (my = my0; my <= my1; my++) {
            int32_t row = my * w;
            for (mx = mx0; mx <= mx1; mx++) {
                if (mxp[row + mx] <= need_q) return 1; /* 100% open -> visible */
                if (mn[row + mx]  <= need_q) all_hid = 0;
            }
        }
        if (all_hid) return 0; /* 100% occluded -> culled */
        if ((mx1 - mx0) > 2 || (my1 - my0) > 2) break;
    }
    return 1; /* ambiguous silhouette -> conservatively visible */
}

/* Pentium III SSE1 4-wide batch AABB test over the single occ_hiz_pyr (0 SSE2, 0 __udivdi3).
 * Returns 4-bit mask where bit k == 1 iff lane k is potentially visible. */
uint32_t hiz_v2_aabb_visible4(const hiz_v2_pyr_t *p, const hiz_v2_aabb4_t *b)
{
    const hiz_v4f z0   = { 0.0f, 0.0f, 0.0f, 0.0f };
    const hiz_v4f wmax = { 255.0f, 255.0f, 255.0f, 255.0f };
    const hiz_v4f hmax = { 143.0f, 143.0f, 143.0f, 143.0f };
    const hiz_v4f wlim = { 256.0f, 256.0f, 256.0f, 256.0f };
    const hiz_v4f hlim = { 144.0f, 144.0f, 144.0f, 144.0f };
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
        int32_t ix0 = hiz_v2_cvtt(cx0[k]) | (int32_t)(is_off << 8);
        int32_t iy0 = hiz_v2_cvtt(cy0[k]);
        int32_t ix1 = hiz_v2_cvtt(cx1[k]);
        int32_t iy1 = hiz_v2_cvtt(cy1[k]);
        uint8_t nc = (uint8_t)(b->near_clip[k] | ((inv_m >> k) & 1u));
        int vis = hiz_v2_aabb_visible(p, ix0, iy0, ix1, iy1, b->need_q[k], nc);
        g_hiz_v2.q_total++;
        g_hiz_v2.q_culled += (uint32_t)(vis == 0);
        res |= (uint32_t)vis << k;
    }
    return res;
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
    return &g_hiz_v2.pyr;
}

OCC_HOT_END

/* ---- Pure Z_LRU Memory Contract: occ_v2_cache (0..512 KiB RAM / 4 MiB Z:\h720\occ\<map>.occ, CPU-only) ---- */
#ifndef H7_HIZ_V2_HOSTTEST
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os", "no-tree-vectorize")
#endif

static mem_handle_t occ_h_cache_v2;

MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 0u, HIZ_CACHE_TARGET_BYTES, HIZ_CACHE_CEIL_BYTES,
                 0u, MEM_FLAG_BACK_Z_LRU | 40u, 0u, PQ_CULL);

static void hiz_v2_cache_rebind(void *base, uint32_t granted, void *ctx)
{
    uint32_t ok = (uint32_t)((base != 0) & (granted >= HIZ_CACHE_MIN_ACTIVE));
    uintptr_t mask = (uintptr_t)0 - (uintptr_t)ok;
    (void)ctx;
    g_hiz_v2.cache_buf = (uint8_t *)((uintptr_t)base & mask);
    g_hiz_v2.cache_bytes = granted & (0u - ok);
}

static const mem_client_desc_t k_cache_l1_desc = {
    .contract = {
        .req = { HIZ_V2_ID_CACHE, 64u, 0u, HIZ_CACHE_TARGET_BYTES, HIZ_CACHE_CEIL_BYTES,
                 MEM_FLAG_BACK_Z_LRU | 40u, (uint8_t)MEM_LIFE_MAP,
                 (uint8_t)MEM_CLASS_CPU, (uint8_t)MEM_OOM_DEGRADE, 0u },
        .step_bytes = 0u, .profile = (uint8_t)MEM_PROFILE_CONTINUOUS,
        .zone = (uint8_t)MEM_ZONE_GENERAL, .reserved = 0u
    },
    .fixed_hdr_bytes = 0u, .elem_bytes = 1u, .grow_quantum = 16384u, .disk_max_bytes = HIZ_CACHE_DISK_BYTES,
    .on_rebind = hiz_v2_cache_rebind, .ctx = 0, .client_id = (uint16_t)HIZ_V2_ID_CACHE,
    .pf_stage = (uint8_t)PQ_CULL, .domain = GOV_DOM_CPU_CACHE, .base_prio = 40u, .reserved = { 0, 0, 0 }
};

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

static uint32_t hiz_v2_l1_elems(uint32_t bytes)
{
    uint32_t eb = k_cache_l1_desc.elem_bytes;
    return (eb <= 1u) ? bytes : ((bytes + eb - 1u) / eb);
}

/* Authoritative Ring-0 grow/shrink callback for pure Z_LRU occ_v2_cache:
 *   - new_b < HIZ_CACHE_MIN_ACTIVE (including 0 on reclaim_sync): synchronously frees backing & clears cache_buf.
 *   - new_b >= HIZ_CACHE_MIN_ACTIVE: binds single backing (Ring-0 base -> Ring-0 TLSF -> L1 fallback only when TLSF unavailable). */
static uint32_t hiz_v2_cache_v2_cb(void *base, uint32_t new_b, void *ctx)
{
    ((hiz_v2_slot_t *)ctx)->granted_b = new_b;
    if (new_b < HIZ_CACHE_MIN_ACTIVE) {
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
            if ((g_hiz_v2.cache_alloc_b - new_b) >= 4096u) {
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
        if (occ_h_cache_v2.id)
            (void)mem_need(&occ_h_cache_v2, hiz_v2_l1_elems(new_b));
    } else {
        (void)mem_need(&occ_h_cache_v2, hiz_v2_l1_elems(new_b));
    }
    return g_hiz_v2.cache_bytes;
}

uint32_t hiz_v2_cache_spill_z(uint32_t bytes)
{
    uint32_t len = bytes < g_hiz_v2.cache_bytes ? bytes : g_hiz_v2.cache_bytes;
    if (g_hiz_v2.h_cache_v2 && g_hiz_v2.cache_buf && len >= (uint32_t)sizeof(hiz_v2_prior_hdr_t)) {
        if (mem_disk_store_v2(g_hiz_v2.h_cache_v2, g_hiz_v2.map_key, g_hiz_v2.cache_buf, len) >= 0) {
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
    g_hiz_v2.cache_slot.live_b = 0u;
    g_hiz_v2.active = 0u;
    if (mem_v2_is_active()) {
        if (g_hiz_v2.h_cache_v2) {
            (void)hiz_v2_cache_spill_z(g_hiz_v2.cache_bytes);
            (void)mem_need_v2(g_hiz_v2.h_cache_v2, 0u);
            g_hiz_v2.cache_slot.granted_b = 0u;
        }
    }
    if (g_hiz_v2.cache_buf || occ_h_cache_v2.id) hiz_v2_cache_drop_backing();
}

/* Single-authoritative allocator sync for pure Z_LRU persistent per-map visibility priors:
 *   - OXOS Ring-0 MM v2 active (ordinal 453): binds & drives backing solely via oxos_mm_v2 callbacks (0 double-alloc).
 *   - Legacy Cerbios/stock kernel (!mem_v2_is_active()): falls back to src/memory.c L1 IoC contract only. */
uint32_t hiz_v2_mem_sync(uint32_t active, uint32_t map_key, uint32_t prior_bytes)
{
    uint32_t cache_want;
    if (!active) {
        hiz_v2_mem_release();
        return 0u;
    }
    cache_want = prior_bytes < HIZ_CACHE_MIN_ACTIVE ? HIZ_CACHE_MIN_ACTIVE : prior_bytes;
    if (cache_want > HIZ_CACHE_CEIL_BYTES) cache_want = HIZ_CACHE_CEIL_BYTES;
    g_hiz_v2.active = 1u;
    g_hiz_v2.cache_slot.live_b = cache_want;
    if (mem_v2_is_active()) {
        if (!g_hiz_v2.h_cache_v2) {
            oxos_mm_contract_t c = {
                0u, HIZ_CACHE_CEIL_BYTES, 0u, 0u, HIZ_CACHE_DISK_BYTES, (uint16_t)HIZ_V2_ID_CACHE, 300u,
                (uint8_t)MM_CLS_Z_LRU, (uint8_t)MEM_ZONE_GENERAL, 40u, 1u,
                hiz_v2_live_need_cb, hiz_v2_cache_v2_cb, hiz_v2_cache_v2_cb, hiz_v2_cache_spill_cb, &g_hiz_v2.cache_slot
            };
            if (mem_bind_client_v2(&g_hiz_v2.h_cache_v2, &c, cache_want) && !g_hiz_v2.cache_buf)
                (void)hiz_v2_cache_v2_cb(0, cache_want, &g_hiz_v2.cache_slot);
        } else {
            uint32_t g = mem_need_v2(g_hiz_v2.h_cache_v2, cache_want);
            if (g >= HIZ_CACHE_MIN_ACTIVE && !g_hiz_v2.cache_buf)
                (void)hiz_v2_cache_v2_cb(0, g, &g_hiz_v2.cache_slot);
        }
    } else {
        if (occ_h_cache_v2.id && !g_hiz_v2.cache_buf) mem_release(&occ_h_cache_v2);
        if (!occ_h_cache_v2.id) (void)mem_bind_client(&occ_h_cache_v2, &k_cache_l1_desc);
        if (occ_h_cache_v2.id) (void)mem_need(&occ_h_cache_v2, hiz_v2_l1_elems(cache_want));
    }
    if (map_key != g_hiz_v2.map_key && g_hiz_v2.cache_buf) {
        if (g_hiz_v2.map_key) (void)hiz_v2_cache_spill_z(g_hiz_v2.cache_bytes);
        g_hiz_v2.map_key = map_key;
        (void)hiz_v2_cache_fetch_z(map_key, g_hiz_v2.cache_buf, g_hiz_v2.cache_bytes);
    }
    return (uint32_t)(g_hiz_v2.cache_buf != 0);
}

#ifndef H7_HIZ_V2_HOSTTEST
#pragma GCC pop_options
#endif
