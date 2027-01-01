/* SPDX-License-Identifier: MIT
 * oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c
 * Ring-0 C11 Memory Manager v2 Core:
 *   - Single boot-detected mem_limit_bytes (min(phys_ram, 118 MiB) in release; zero 64/128 split branches)
 *   - O(1) 2D-bitmap TLSF small allocator (i386 bsrl/bsfl, zero __udivdi3, zero SSE)
 *   - Unified Floor->Ceiling elastic client contract manager with keep_score + PSI refault guard
 *   - Synchronous direct reclaim + greedy free-page inflator (<= 16 KiB idle reserve)
 *   - Zero initialized .data (const vtable in .rdata, zero-init BSS only)
 */
#include "oxos_mm_v2.h"
#ifdef OXOS_KERNEL
#include <runtime/c_library.h>
#else
#include <string.h>
#endif

#define TLSF_FL_MAX      16u
#define TLSF_SL_LOG2     4u
#define TLSF_SL_CNT      (1u << TLSF_SL_LOG2)
#define TLSF_MIN_BLK     16u
#define BLK_FREE_BIT     1u
#define BLK_PREV_BIT     2u
#define BLK_SIZE_MSK     (~3u)
#define MM_REFAULT_WIN   4u
#define MM_REFAULT_MAX   16u

typedef struct tlsf_blk_s {
    struct tlsf_blk_s *prev_phys;
    uint32_t           size;
    struct tlsf_blk_s *next_free;
    struct tlsf_blk_s *prev_free;
} tlsf_blk_t;

typedef struct {
    oxos_mm_contract_t c;
    uint32_t           granted_b;
    uint32_t           live_need_b;
    uint32_t           last_shrink_epoch;
    uint32_t           pf_cost_us;
    uint16_t           miss_cnt;
    uint8_t            refault_guard;
    uint8_t            active;
} mm_slot_t;

static uint32_t g_fl_bmp, g_sl_bmp[TLSF_FL_MAX], g_bk_cnt;
static uint32_t g_total_phys, g_mem_limit_b, g_free_b;
static uint32_t g_tlsf_used, g_tlsf_req, g_tlsf_pool_b, g_reclaim_epoch;
static tlsf_blk_t *g_bins[TLSF_FL_MAX][TLSF_SL_CNT];
static mm_slot_t g_slots[OXOS_MM_MAX_CLIENTS];
static const mm_page_backend_ops_t *g_backends[4];
static uint16_t g_bn_cpu_q8, g_bn_gpu_q8;
static uint8_t  g_mem_press, g_tlsf_ready;

static oxos_mm_disk_w_cb  g_disk_w;
static oxos_mm_disk_r_cb  g_disk_r;
static void              *g_disk_ctx;
static oxos_mm_zram_st_cb g_zram_st_fn;
static void              *g_zram_st_ctx;
oxos_kern_prof_t          g_oxos_kern_prof;

static inline uint32_t mm_fls(uint32_t x)
{
#if defined(__i386__) && defined(__GNUC__)
    uint32_t r;
    __asm__("bsrl %1, %0" : "=r"(r) : "rm"(x));
    return r;
#else
    return 31u - (uint32_t)__builtin_clz(x);
#endif
}

static inline uint32_t mm_ffs(uint32_t x)
{
#if defined(__i386__) && defined(__GNUC__)
    uint32_t r;
    __asm__("bsfl %1, %0" : "=r"(r) : "rm"(x));
    return r;
#else
    return (uint32_t)__builtin_ctz(x);
#endif
}

static uint32_t blk_sz(const tlsf_blk_t *b) { return b->size & BLK_SIZE_MSK; }
static uint32_t blk_hdr(void) { return (uint32_t)(sizeof(tlsf_blk_t *) + sizeof(uint32_t)); }
static tlsf_blk_t *blk_next(tlsf_blk_t *b) { return (tlsf_blk_t *)((uint8_t *)b + blk_hdr() + blk_sz(b)); }

static void tlsf_map(uint32_t sz, uint32_t *fl, uint32_t *sl)
{
    if (sz < 256u) {
        *fl = 0u;
        *sl = sz >> 4;
        return;
    }
    uint32_t f = mm_fls(sz);
    *sl = (sz >> (f - TLSF_SL_LOG2)) ^ TLSF_SL_CNT;
    *fl = f - 7u;
    if (*fl >= TLSF_FL_MAX) {
        *fl = TLSF_FL_MAX - 1u;
        *sl = TLSF_SL_CNT - 1u;
    }
}

static void bin_ins(tlsf_blk_t *b)
{
    uint32_t fl, sl;
    tlsf_map(blk_sz(b), &fl, &sl);
    tlsf_blk_t *cur = g_bins[fl][sl];
    b->prev_free = NULL;
    b->next_free = cur;
    if (cur) cur->prev_free = b;
    g_bins[fl][sl] = b;
    g_fl_bmp |= (1u << fl);
    g_sl_bmp[fl] |= (1u << sl);
}

static void bin_rem(tlsf_blk_t *b)
{
    uint32_t fl, sl;
    tlsf_map(blk_sz(b), &fl, &sl);
    if (b->prev_free) b->prev_free->next_free = b->next_free;
    else g_bins[fl][sl] = b->next_free;
    if (b->next_free) b->next_free->prev_free = b->prev_free;
    if (!g_bins[fl][sl]) {
        g_sl_bmp[fl] &= ~(1u << sl);
        if (!g_sl_bmp[fl]) g_fl_bmp &= ~(1u << fl);
    }
}

static void *mm_tlsf_alloc(uint32_t req)
{
    if (!g_tlsf_ready || !req) return NULL;
    uint32_t asz = (req < TLSF_MIN_BLK ? TLSF_MIN_BLK : req + 3u) & ~3u;
    uint32_t sz = asz, fl, sl;
    if (sz >= 256u) sz += (1u << (mm_fls(sz) - TLSF_SL_LOG2)) - 1u;
    tlsf_map(sz, &fl, &sl);
    uint32_t slm = g_sl_bmp[fl] & (~0u << sl);
    if (!slm) {
        uint32_t flm = g_fl_bmp & (~0u << (fl + 1u));
        if (!flm) return NULL;
        fl = mm_ffs(flm);
        slm = g_sl_bmp[fl];
    }
    sl = mm_ffs(slm);
    tlsf_blk_t *b = g_bins[fl][sl];
    bin_rem(b);
    uint32_t bsz = blk_sz(b);
    if (bsz >= asz + (uint32_t)sizeof(tlsf_blk_t) + TLSF_MIN_BLK) {
        b->size = (b->size & BLK_PREV_BIT) | asz;
        tlsf_blk_t *rem = blk_next(b);
        rem->prev_phys = b;
        rem->size = (bsz - asz - blk_hdr()) | BLK_FREE_BIT;
        blk_next(rem)->prev_phys = rem;
        blk_next(rem)->size |= BLK_PREV_BIT;
        bin_ins(rem);
    } else {
        b->size &= ~BLK_FREE_BIT;
        blk_next(b)->size &= ~BLK_PREV_BIT;
    }
    g_tlsf_used += blk_sz(b);
    g_tlsf_req += req;
    return (uint8_t *)b + blk_hdr();
}

static void mm_tlsf_free(void *ptr)
{
    if (!ptr || !g_tlsf_ready) return;
    tlsf_blk_t *b = (tlsf_blk_t *)((uint8_t *)ptr - blk_hdr());
    g_tlsf_used -= blk_sz(b);
    b->size |= BLK_FREE_BIT;
    tlsf_blk_t *nx = blk_next(b);
    if (nx->size & BLK_FREE_BIT) {
        bin_rem(nx);
        b->size = (b->size & 3u) | (blk_sz(b) + blk_sz(nx) + blk_hdr());
        nx = blk_next(b);
    }
    if (b->size & BLK_PREV_BIT) {
        tlsf_blk_t *pv = b->prev_phys;
        bin_rem(pv);
        pv->size = (pv->size & 3u) | (blk_sz(pv) + blk_sz(b) + blk_hdr());
        b = pv;
    }
    nx->prev_phys = b;
    nx->size |= BLK_PREV_BIT;
    bin_ins(b);
}

/* #1380/#1490 parent-feature importance: ONE shared (vis, play) rating per parent feature, 0..10.
 * #1380 UCP owner-rated parent-feature (vis, play) impact table (0..10, row order == oxos_mm_parent_feat_t).
 * No performance constant lives here: the cost term of mm_keep_score() is the LIVE profiler cost (pf_cost_us) only. */
static const struct { uint8_t vis, play; } mm_feat_imp[MM_FEAT_COUNT] = {
    /* MM_FEAT_NONE   */ {  0u,  0u },
    /* MM_FEAT_GEAA   */ {  8u,  0u },   /* owner-rated: visual AA quality only, 0 gameplay */
    /* MM_FEAT_CULLER */ {  0u,  0u },   /* owner-rated: pure profiler-driven perf optimization */
    /* MM_FEAT_INTERP */ {  4u,  2u },   /* owner-rated: 60 Hz smoothing & mild feel on >184 objs */
    /* MM_FEAT_UI     */ { 10u, 10u },   /* owner-rated: 0 B in gameplay; protect Main Menu UI */
    /* MM_FEAT_TICK   */ {  0u,  0u },   /* owner-rated: pure profiler-driven exact-skip optimization */
    /* MM_FEAT_FB     */ { 10u, 10u }    /* owner-rated: static within mode; absolute last resort */
};

static uint32_t mm_keep_score(const mm_slot_t *s)
{
    uint32_t bn = g_bn_cpu_q8 > g_bn_gpu_q8 ? g_bn_cpu_q8 : g_bn_gpu_q8;
    /* UCP (#1380): marginal utility per reclaimable KiB (lowest = evicted first); one 32-bit divl, no __udivdi3. */
    uint32_t delta_b = s->granted_b > s->c.floor_b ? (s->granted_b - s->c.floor_b) : 4096u;
    uint32_t delta_kb = (delta_b + 1023u) >> 10;
    uint32_t pf = s->c.parent_feat < MM_FEAT_COUNT ? s->c.parent_feat : (uint32_t)MM_FEAT_NONE;
    /* cost = live profiler us (pf_us[pf_stage] via oxos_mm_v2_sync_pf_us); 0 until measured, never a static fallback. */
    uint32_t num = (bn * s->pf_cost_us)
                 + (((uint32_t)mm_feat_imp[pf].vis + (uint32_t)mm_feat_imp[pf].play) << 10)
                 + ((uint32_t)s->miss_cnt << 8)
                 + ((uint32_t)s->refault_guard << 11);
    return num / delta_kb;
}
void oxos_mm_v2_sync_pf_us(const uint32_t *pf_us_tbl, uint32_t pf_n)
{
    if (!pf_us_tbl || !pf_n) return;
    for (uint32_t i = 0u; i < OXOS_MM_MAX_CLIENTS; i++) {
        mm_slot_t *s = &g_slots[i];
        uint32_t st = (uint32_t)s->c.pf_stage;
        if (s->active && st && st <= pf_n) s->pf_cost_us = pf_us_tbl[st - 1u];
    }
}

static uint32_t mm_reclaim_sync(uint32_t need_b, uint8_t max_prio)
{
    uint32_t kp_t0 = oxos_mm_rdtsc32();
    uint32_t freed = 0u;
    if (max_prio >= OXOS_MM_PRIO_PINNED) max_prio = OXOS_MM_PRIO_DYNRES;
    g_reclaim_epoch++;
    while (freed < need_b) {
        int best = -1;
        uint32_t best_sc = 0xFFFFFFFFu;
        uint8_t best_is_z = 0u;
        for (int pass = 0; pass < 2 && best < 0; pass++) {
            uint8_t lim = (pass == 0)
                ? (max_prio < OXOS_MM_PRIO_DYNRES ? max_prio : (uint8_t)(OXOS_MM_PRIO_DYNRES - 1u))
                : max_prio;
            for (int i = 0; i < (int)OXOS_MM_MAX_CLIENTS; i++) {
                mm_slot_t *s = &g_slots[i];
                if (!s->active || s->c.base_prio > lim || s->granted_b <= s->c.floor_b) continue;
                uint32_t sc = mm_keep_score(s);
                uint8_t is_z = (s->c.cls == (uint8_t)MM_CLS_Z_LRU) ? 1u : 0u;
                if (sc < best_sc || (sc == best_sc && is_z > best_is_z)) {
                    best_sc = sc;
                    best_is_z = is_z;
                    best = i;
                }
            }
        }
        if (best < 0) break;
        mm_slot_t *s = &g_slots[best];
        uint32_t rem = s->granted_b - s->c.floor_b;
        uint32_t want_drop = need_b - freed;
        uint32_t drop;
        if (s->c.step_b) {
            uint32_t steps = (want_drop + s->c.step_b - 1u) / s->c.step_b;
            drop = steps * s->c.step_b;
            if (drop > rem) drop = rem;
        } else {
            drop = want_drop < rem ? want_drop : rem;
        }
        if (s->c.cls == (uint8_t)MM_CLS_Z_LRU && s->c.spill_z) {
            s->c.spill_z(NULL, drop, s->c.ctx);
        }
        s->granted_b -= drop;
        s->last_shrink_epoch = g_reclaim_epoch;
        g_free_b += drop;
        freed += drop;
        if (s->c.shrink) s->c.shrink(NULL, s->granted_b, s->c.ctx);
    }
    g_oxos_kern_prof.mm_reclaim_tsc += oxos_mm_rdtsc32() - kp_t0;
    g_oxos_kern_prof.reclaim_cnt++;
    return freed;
}

static uint32_t mm_inflate_free(void)
{
    uint32_t given = 0u;
    if (g_mem_press >= 2u) return 0u;
    while (g_free_b > OXOS_MM_RESERVE_MAX) {
        uint32_t avail = g_free_b - OXOS_MM_RESERVE_MAX;
        int best = -1;
        uint32_t best_sc = 0u, want = 0u;
        for (int i = 0; i < (int)OXOS_MM_MAX_CLIENTS; i++) {
            mm_slot_t *s = &g_slots[i];
            if (!s->active || s->granted_b >= s->c.ceil_b) continue;
            if (s->c.step_b && avail < s->c.step_b) continue;
            uint32_t need = s->c.live_need ? s->c.live_need(s->c.ctx) : s->live_need_b;
            if (need > s->c.ceil_b) need = s->c.ceil_b;
            if (need <= s->granted_b) continue;
            uint32_t sc = mm_keep_score(s) + 1u;
            if (sc > best_sc) {
                best_sc = sc;
                best = i;
                want = need - s->granted_b;
            }
        }
        if (best < 0) break;
        mm_slot_t *s = &g_slots[best];
        uint32_t add = want < avail ? want : avail;
        if (s->c.step_b) add = (add / s->c.step_b) * s->c.step_b;
        if (!add) break;
        uint32_t old_b = s->granted_b;
        uint32_t req_b = old_b + add;
        uint32_t got_b = s->c.grow ? s->c.grow(NULL, req_b, s->c.ctx) : req_b;
        if (got_b > req_b) got_b = req_b;
        if (got_b <= old_b) break;
        uint32_t actual = got_b - old_b;
        s->granted_b = got_b;
        g_free_b -= actual;
        given += actual;
    }
    return given;
}

static uint32_t mm_bind(uint32_t *h_out, const oxos_mm_contract_t *c, uint32_t init_b)
{
    if (!h_out || !c || init_b < c->floor_b || init_b > c->ceil_b) return 0u;
    for (uint32_t i = 0u; i < OXOS_MM_MAX_CLIENTS; i++) {
        if (!g_slots[i].active) {
            if (init_b > g_free_b) {
                mm_reclaim_sync(init_b - g_free_b, OXOS_MM_PRIO_DYNRES);
            }
            if (init_b > g_free_b) return 0u;
            g_slots[i].c = *c;
            g_slots[i].granted_b = init_b;
            g_slots[i].live_need_b = init_b;
            g_slots[i].last_shrink_epoch = 0u;
            g_slots[i].pf_cost_us = 0u;
            g_slots[i].miss_cnt = 0u;
            g_slots[i].refault_guard = 0u;
            g_slots[i].active = 1u;
            g_free_b -= init_b;
            *h_out = i + 1u;
            return 1u;
        }
    }
    return 0u;
}

static void mm_unbind(uint32_t h)
{
    if (h && h <= OXOS_MM_MAX_CLIENTS && g_slots[h - 1u].active) {
        g_free_b += g_slots[h - 1u].granted_b;
        memset(&g_slots[h - 1u], 0, sizeof(g_slots[h - 1u]));
    }
}

static uint32_t mm_need(uint32_t h, uint32_t live_b)
{
    if (!h || h > OXOS_MM_MAX_CLIENTS || !g_slots[h - 1u].active) return 0u;
    mm_slot_t *s = &g_slots[h - 1u];
    uint32_t target = live_b;
    if (target < s->c.floor_b) target = s->c.floor_b;
    if (target > s->c.ceil_b) target = s->c.ceil_b;
    if (s->c.step_b) {
        uint32_t delta = target - s->c.floor_b;
        if (delta) {
            target = s->c.floor_b + (((delta + s->c.step_b - 1u) / s->c.step_b) * s->c.step_b);
            if (target > s->c.ceil_b) target = s->c.ceil_b;
        }
    }
    if (target == s->granted_b && target == s->live_need_b) return s->granted_b;
    s->live_need_b = target;
    if (target > s->granted_b) {
        uint32_t need_more = target - s->granted_b;
        if (need_more > g_free_b && s->c.base_prio > 0u) {
            mm_reclaim_sync(need_more - g_free_b, (uint8_t)(s->c.base_prio - 1u));
        }
        uint32_t add = need_more <= g_free_b ? need_more : g_free_b;
        if (s->c.step_b) add = (add / s->c.step_b) * s->c.step_b;
        if (add) {
            uint32_t old_b = s->granted_b;
            uint32_t req_b = old_b + add;
            uint32_t got_b = s->c.grow ? s->c.grow(NULL, req_b, s->c.ctx) : req_b;
            if (got_b > req_b) got_b = req_b;
            if (got_b > old_b) {
                s->granted_b = got_b;
                g_free_b -= (got_b - old_b);
            }
        }
    } else if (target < s->granted_b) {
        uint32_t give = s->granted_b - target;
        s->granted_b = target;
        g_free_b += give;
        if (s->c.shrink) s->c.shrink(NULL, s->granted_b, s->c.ctx);
    }
    return s->granted_b;
}

static void mm_set_gov(uint16_t cpu_q8, uint16_t gpu_q8, uint8_t press)
{
    g_bn_cpu_q8 = cpu_q8;
    g_bn_gpu_q8 = gpu_q8;
    g_mem_press = press;
    for (uint32_t i = 0u; i < OXOS_MM_MAX_CLIENTS; i++) {
        if (g_slots[i].active) {
            if (g_slots[i].miss_cnt) g_slots[i].miss_cnt >>= 1;
            if (g_slots[i].refault_guard) g_slots[i].refault_guard--;
        }
    }
}

static void mm_note_miss(uint32_t h)
{
    if (!h || h > OXOS_MM_MAX_CLIENTS || !g_slots[h - 1u].active) return;
    mm_slot_t *s = &g_slots[h - 1u];
    if (s->miss_cnt < 65535u) s->miss_cnt++;
    /* PSI refault guard: refaulting shortly after reclaim elevates keep_score */
    if (s->last_shrink_epoch && (g_reclaim_epoch - s->last_shrink_epoch) <= MM_REFAULT_WIN) {
        if (s->refault_guard < MM_REFAULT_MAX) s->refault_guard += 2u;
        g_oxos_kern_prof.zswap_refaults++;
    }
}

static uint32_t mm_reg_bk(const mm_page_backend_ops_t *ops)
{
    if (!ops || g_bk_cnt >= 4u) return 0u;
    g_backends[g_bk_cnt++] = ops;
    return g_bk_cnt;
}

static int mm_disk_store(uint32_t h, uint32_t key, const void *buf, uint32_t len)
{
    return g_disk_w ? g_disk_w(g_disk_ctx, h, key, buf, len) : 0;
}

static uint32_t mm_disk_fetch(uint32_t h, uint32_t key, void *dst, uint32_t cap)
{
    return g_disk_r ? g_disk_r(g_disk_ctx, h, key, dst, cap) : 0u;
}

static void mm_ledger(oxos_mm_ledger_t *out)
{
    if (!out) return;
    uint32_t acc = g_tlsf_pool_b + g_free_b;
    for (uint32_t i = 0u; i < OXOS_MM_MAX_CLIENTS; i++) {
        if (g_slots[i].active) acc += g_slots[i].granted_b;
    }
    out->total_phys_b  = g_total_phys;
    out->mem_limit_b   = g_mem_limit_b;
    out->accounted_b   = acc;
    out->unaccounted_b = g_mem_limit_b >= acc ? g_mem_limit_b - acc : 0u;
    out->free_b        = g_free_b;
    out->tlsf_used_b   = g_tlsf_used;
    out->tlsf_req_b    = g_tlsf_req;
}

static void mm_zram_stats(oxos_zram_stats_t *out)
{
    if (!out) return;
    if (g_zram_st_fn) {
        g_zram_st_fn(g_zram_st_ctx, out);
    } else {
        memset(out, 0, sizeof(*out));
    }
}

static const oxos_mm_v2_api_t g_ops = {
    OXOS_MM_V2_ABI_VER,
    (uint32_t)sizeof(oxos_mm_v2_api_t),
    mm_bind,
    mm_unbind,
    mm_need,
    mm_tlsf_alloc,
    mm_tlsf_free,
    mm_set_gov,
    mm_note_miss,
    mm_reclaim_sync,
    mm_inflate_free,
    mm_reg_bk,
    mm_disk_store,
    mm_disk_fetch,
    mm_ledger,
    mm_zram_stats,
    &g_oxos_kern_prof,
    oxos_mm_v2_sync_pf_us
};

void oxos_mm_v2_attach_disk(oxos_mm_disk_w_cb wf, oxos_mm_disk_r_cb rf, void *ctx)
{
    g_disk_w = wf;
    g_disk_r = rf;
    g_disk_ctx = ctx;
}

void oxos_mm_v2_attach_zram_stats(oxos_mm_zram_st_cb sf, void *ctx)
{
    g_zram_st_fn = sf;
    g_zram_st_ctx = ctx;
}

void oxos_mm_v2_init(void *tlsf_pool, uint32_t tlsf_bytes, uint32_t total_phys_b)
{
    uint32_t limit = total_phys_b;
#if !defined(H720_WATCHDOG) || (H720_WATCHDOG == 0)
    /* Non-waivable 118 MiB (30,208 pages) release cap on 128 MB consoles; 64 MB consoles preserved. */
    if (limit > OXOS_MM_REL_CAP_B) limit = OXOS_MM_REL_CAP_B;
#endif
    memset(g_sl_bmp, 0, sizeof(g_sl_bmp));
    memset(g_bins, 0, sizeof(g_bins));
    memset(g_slots, 0, sizeof(g_slots));
    memset(&g_oxos_kern_prof, 0, sizeof(g_oxos_kern_prof));
    g_oxos_kern_prof.abi_ver = OXOS_KERN_PROF_ABI_VER;
    g_fl_bmp = 0u;
    g_bk_cnt = 0u;
    g_tlsf_used = 0u;
    g_tlsf_req = 0u;
    g_reclaim_epoch = 0u;
    g_bn_cpu_q8 = 0u;
    g_bn_gpu_q8 = 0u;
    g_mem_press = 0u;
    g_tlsf_ready = 0u;
    g_total_phys = total_phys_b;
    g_mem_limit_b = limit;
    if (tlsf_pool && tlsf_bytes >= blk_hdr() * 2u + TLSF_MIN_BLK && tlsf_bytes <= limit) {
        g_tlsf_pool_b = tlsf_bytes;
        g_free_b = limit - tlsf_bytes;
        tlsf_blk_t *b = (tlsf_blk_t *)tlsf_pool;
        b->prev_phys = NULL;
        b->size = ((tlsf_bytes - blk_hdr() * 2u) & BLK_SIZE_MSK) | BLK_FREE_BIT;
        tlsf_blk_t *end = blk_next(b);
        end->prev_phys = b;
        end->size = BLK_PREV_BIT;
        bin_ins(b);
        g_tlsf_ready = 1u;
    } else {
        g_tlsf_pool_b = 0u;
        g_free_b = limit;
    }
}

uint32_t oxos_mm_v2_mem_limit_bytes(void)
{
    return g_mem_limit_b;
}

const oxos_mm_v2_api_t *oxos_mm_v2_ops(void)
{
    return &g_ops;
}
