/* SPDX-License-Identifier: MIT
 * oxos/kernel/modules/mm_v2/oxos_mm_v2_zram.c
 * Integrated #1295 WKdm-P3 v2 MMX/SSE1 Compressed Swap (zram / zswap) Plugin:
 *   - 100% Pentium III ISA (MMX + SSE1 pmovmskb/prefetcht0; ZERO SSE2, ZERO __udivdi3)
 *   - Ring-0 FPU/MMX/SSE1 state bracketed with fxsave / emms / fxrstor using struct-owned
 *     16-byte aligned fx_buf[512] and scratch[1024] (0 B Ring-0 kernel stack!)
 *   - Zero-floor zsmalloc-style size-classed slab (0 B start, grows 1 page at a time, frees empty pages)
 *   - same_filled (0 B RAM for all-zero and constant-repeated-word pages)
 *   - Incompressible reject (> 3,072 B -> route to Z: writeback or skip)
 *   - Closed-loop dynamic ratio (>= 2.0x) & CPU-budget cap + hard ceiling <= 30% of mem_limit_bytes
 *   - Cold-tail Z: writeback + non-aliasing slot reuse + FNV-1a integrity verification + live telemetry
 */
#include "oxos_mm_v2.h"
#ifdef OXOS_KERNEL
#include <runtime/c_library.h>
#else
#include <string.h>
#endif

#define WKDM_WORDS         1024u
#define WKDM_CHUNKS        32u
#define WKDM_CHUNK_WORDS   32u
#define WKDM_HDR_BYTES     8u
#define WKDM_DICT_SIZE     32u
#define WKDM_MAX_OUT       3072u
#define WKDM_EARLY_OUT     960u

#define ZRAM_NUM_CLASSES   8u
#define ZRAM_MAX_SLABS     64u
#define ZRAM_MAX_SLOTS     256u
#define ZRAM_SLAB_NONE     0xFFFFu

#define ZRAM_ST_FREE         0u
#define ZRAM_ST_IN_RAM       1u
#define ZRAM_ST_SAME_FILLED  2u /* 0 B RAM: all 1024 u32 words == fill_word */
#define ZRAM_ST_ON_ZSWAP     3u /* compressed payload written to Z: */
#define ZRAM_ST_ON_ZSWAP_RAW 4u /* incompressible 4 KiB page written directly to Z: */

/* Size classes fit exact integer slots per 4 KiB page (zero cross-page spans) */
static const uint16_t k_zram_cls_sz[ZRAM_NUM_CLASSES] = {
    256u, 512u, 680u, 1024u, 1364u, 2048u, 2560u, 3072u
};
static const uint8_t k_zram_cls_cap[ZRAM_NUM_CLASSES] = {
    16u, 8u, 6u, 4u, 3u, 2u, 1u, 1u
};

typedef void *(*zram_page_alloc_fn)(void *ctx);
typedef void  (*zram_page_free_fn)(void *page4k, void *ctx);
typedef int   (*zswap_io_w_fn)(uint32_t slot, const void *buf, uint32_t len, void *io);
typedef int   (*zswap_io_r_fn)(uint32_t slot, void *buf, uint32_t cap, uint32_t *out_len, void *io);

typedef struct {
    uint8_t *page;
    uint16_t used_mask;
    uint8_t  cls;
    uint8_t  used_cnt;
} zram_slab_t;

typedef struct {
    uint32_t key;
    uint32_t fill_word;
    uint32_t clen;
    uint32_t fnv1a;
    uint32_t lru_tick;
    uint16_t slab_idx;
    uint8_t  slot_in_slab;
    uint8_t  state;
} zram_slot_t;

typedef struct {
    uint8_t            fx_buf[512] __attribute__((aligned(16))); /* Ring-0 FPU/MMX/SSE1 save area */
    uint32_t           scratch[1024] __attribute__((aligned(16))); /* 0 B kernel stack */
    zram_slab_t        slabs[ZRAM_MAX_SLABS];
    zram_slot_t        slots[ZRAM_MAX_SLOTS];
    uint32_t           mem_limit_b;
    uint32_t           hard_cap_b;
    uint32_t           dynamic_cap_b;
    uint32_t           phys_pages;
    uint32_t           orig_pages;
    uint32_t           same_filled_pages;
    uint32_t           incomp_rejects;
    uint32_t           ksm_merged_pages;
    uint32_t           decomp_faults_s;
    uint32_t           decomp_us_frame;
    uint32_t           z_writeback_kb;
    uint32_t           zswap_spills;
    uint32_t           crc_rejects;
    uint32_t           tick;
    uint8_t            mem_press;
    zram_page_alloc_fn page_alloc;
    zram_page_free_fn  page_free;
    zswap_io_w_fn      disk_w;
    zswap_io_r_fn      disk_r;
    void              *io_ctx;
} oxos_zram_ctx_t;

static inline uint32_t wkdm_hash(uint32_t w)
{
    return ((w >> 10) * 0x9E3779B1u) >> 27; /* 5-bit hash -> 0..31 */
}

#if defined(__i386__) && !defined(H7_MM_HOSTTEST)
/* 128 B (4 PIII cache lines) zero-chunk scan: MMX por + SSE1 pmovmskb/prefetcht0 (ZERO SSE2). */
static inline uint8_t wkdm_chunk_zero_p3(const uint32_t *p)
{
    uint32_t m;
    __asm__ __volatile__(
        "prefetcht0 128(%1)\n\t"
        "movq   (%1),   %%mm0\n\t"
        "por    8(%1),  %%mm0\n\t"
        "por    16(%1), %%mm0\n\t"
        "por    24(%1), %%mm0\n\t"
        "por    32(%1), %%mm0\n\t"
        "por    40(%1), %%mm0\n\t"
        "por    48(%1), %%mm0\n\t"
        "por    56(%1), %%mm0\n\t"
        "por    64(%1), %%mm0\n\t"
        "por    72(%1), %%mm0\n\t"
        "por    80(%1), %%mm0\n\t"
        "por    88(%1), %%mm0\n\t"
        "por    96(%1), %%mm0\n\t"
        "por    104(%1),%%mm0\n\t"
        "por    112(%1),%%mm0\n\t"
        "por    120(%1),%%mm0\n\t"
        "pxor   %%mm1,  %%mm1\n\t"
        "pcmpeqd %%mm1, %%mm0\n\t"
        "pmovmskb %%mm0, %0"
        : "=r"(m)
        : "r"(p)
        : "cc");
    return (m == 0xFFu) ? 1u : 0u;
}
static inline void zram_fx_enter(uint8_t fx_buf[512])
{
    __asm__ __volatile__("fxsave %0" : "=m"(*fx_buf));
}
static inline void zram_fx_leave(uint8_t fx_buf[512])
{
    __asm__ __volatile__("emms; fxrstor %0" : : "m"(*fx_buf));
}
#else
static inline uint8_t wkdm_chunk_zero_p3(const uint32_t *p)
{
    uint32_t i, acc = 0u;
    for (i = 0u; i < WKDM_CHUNK_WORDS; i++) acc |= p[i];
    return (acc == 0u) ? 1u : 0u;
}
static inline void zram_fx_enter(uint8_t fx_buf[512]) { (void)fx_buf; }
static inline void zram_fx_leave(uint8_t fx_buf[512]) { (void)fx_buf; }
#endif

static inline void wkdm_put_u32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static inline uint32_t wkdm_get_u32(const uint8_t *p)
{
    return (uint32_t)p[0]
         | ((uint32_t)p[1] << 8)
         | ((uint32_t)p[2] << 16)
         | ((uint32_t)p[3] << 24);
}

uint32_t oxos_wkdm_p3_compress_4k(const uint32_t *src, uint8_t *dst, uint32_t dst_cap)
{
    uint32_t dict[WKDM_DICT_SIZE];
    uint32_t c, lim, out, zmask = 0u, i;

    lim = (dst_cap < WKDM_MAX_OUT) ? dst_cap : WKDM_MAX_OUT;
    if (lim < WKDM_HDR_BYTES) return 0u;
    for (i = 0u; i < WKDM_DICT_SIZE; i++) dict[i] = 0u;
    dst[0] = 'W'; dst[1] = 'K'; dst[2] = '2'; dst[3] = 0u;
    out = WKDM_HDR_BYTES;

    for (c = 0u; c < WKDM_CHUNKS; c++) {
        const uint32_t *cp = &src[c * WKDM_CHUNK_WORDS];
        uint32_t tag_pos, wi;
        if (c == 8u && out > WKDM_EARLY_OUT) return 0u; /* 1 KB early incompressible bailout */
        if (wkdm_chunk_zero_p3(cp)) {
            zmask |= (1u << c);
            continue;
        }
        if (out + 8u > lim) return 0u;
        tag_pos = out;
        out += 8u;
        for (i = 0u; i < 8u; i++) dst[tag_pos + i] = 0u;

        for (wi = 0u; wi < WKDM_CHUNK_WORDS; ) {
            uint32_t w = cp[wi];
            uint32_t h, d;
            if (w == 0u) {
                wi++;
                continue;
            }
            h = wkdm_hash(w);
            d = dict[h];
            if (d == w) {
                uint32_t run = 1u;
                while (run < 8u && (wi + run) < WKDM_CHUNK_WORDS && cp[wi + run] == w) run++;
                if (out + 1u > lim) return 0u;
                dst[tag_pos + (wi >> 2)] |= (uint8_t)(1u << ((wi & 3u) * 2u));
                dst[out++] = (uint8_t)(((run - 1u) << 5) | h);
                wi += run;
            } else if ((d >> 10) == (w >> 10)) {
                uint16_t v = (uint16_t)((h << 10) | (w & 0x3FFu));
                if (out + 2u > lim) return 0u;
                dst[tag_pos + (wi >> 2)] |= (uint8_t)(2u << ((wi & 3u) * 2u));
                dst[out++] = (uint8_t)v;
                dst[out++] = (uint8_t)(v >> 8);
                dict[h] = w;
                wi++;
            } else {
                if (out + 4u > lim) return 0u;
                dst[tag_pos + (wi >> 2)] |= (uint8_t)(3u << ((wi & 3u) * 2u));
                wkdm_put_u32(&dst[out], w);
                out += 4u;
                dict[h] = w;
                wi++;
            }
        }
    }
    wkdm_put_u32(&dst[4], zmask);
    return out;
}

int oxos_wkdm_p3_decompress_4k(const uint8_t *src, uint32_t src_len, uint32_t *dst)
{
    uint32_t dict[WKDM_DICT_SIZE];
    uint32_t c, i, in, zmask;

    if (src_len < WKDM_HDR_BYTES) return -1;
    if (src[0] != 'W' || src[1] != 'K' || src[2] != '2' || src[3] != 0u) return -1;
    zmask = wkdm_get_u32(&src[4]);
    for (i = 0u; i < WKDM_DICT_SIZE; i++) dict[i] = 0u;
    in = WKDM_HDR_BYTES;

    for (c = 0u; c < WKDM_CHUNKS; c++) {
        uint32_t *dp = &dst[c * WKDM_CHUNK_WORDS];
        uint32_t tag_pos, wi;
        if ((zmask >> c) & 1u) {
            for (wi = 0u; wi < WKDM_CHUNK_WORDS; wi++) dp[wi] = 0u;
            continue;
        }
        if (in + 8u > src_len) return -1;
        tag_pos = in;
        in += 8u;

        for (wi = 0u; wi < WKDM_CHUNK_WORDS; ) {
            uint32_t tag = (src[tag_pos + (wi >> 2)] >> ((wi & 3u) * 2u)) & 3u;
            if (tag == 0u) {
                dp[wi++] = 0u;
            } else if (tag == 1u) {
                uint8_t b;
                uint32_t h, run, w, r;
                if (in + 1u > src_len) return -1;
                b = src[in++];
                h = b & 31u;
                run = ((uint32_t)b >> 5) + 1u;
                if (wi + run > WKDM_CHUNK_WORDS) return -1;
                w = dict[h];
                for (r = 0u; r < run; r++) dp[wi + r] = w;
                wi += run;
            } else if (tag == 2u) {
                uint16_t v;
                uint32_t h, w;
                if (in + 2u > src_len) return -1;
                v = (uint16_t)src[in] | ((uint16_t)src[in + 1u] << 8);
                in += 2u;
                h = (v >> 10) & 31u;
                w = (dict[h] & ~0x3FFu) | (v & 0x3FFu);
                dict[h] = w;
                dp[wi++] = w;
            } else {
                uint32_t w;
                if (in + 4u > src_len) return -1;
                w = wkdm_get_u32(&src[in]);
                in += 4u;
                dict[wkdm_hash(w)] = w;
                dp[wi++] = w;
            }
        }
    }
    return (in == src_len) ? 0 : -1;
}

static uint32_t zram_fnv1a(const void *p, uint32_t n)
{
    const uint8_t *b = (const uint8_t *)p;
    uint32_t h = 2166136261u, i;
    for (i = 0u; i < n; ++i) {
        h ^= b[i];
        h *= 16777619u;
    }
    return h;
}

static int zram_is_same_filled(const uint32_t *w, uint32_t *out_word)
{
    uint32_t first = w[0], i;
    for (i = 1u; i < WKDM_WORDS; ++i) {
        if (w[i] != first) return 0;
    }
    *out_word = first;
    return 1;
}

static uint8_t zram_size_class(uint32_t clen)
{
    for (uint8_t c = 0u; c < ZRAM_NUM_CLASSES; ++c) {
        if (clen <= k_zram_cls_sz[c]) return c;
    }
    return ZRAM_NUM_CLASSES;
}

static void zram_slab_release_slot(oxos_zram_ctx_t *z, uint16_t slab_idx, uint8_t slot_in_slab)
{
    if (slab_idx >= ZRAM_MAX_SLABS || !z->slabs[slab_idx].page) return;
    zram_slab_t *sb = &z->slabs[slab_idx];
    uint16_t bit = (uint16_t)(1u << slot_in_slab);
    if (sb->used_mask & bit) {
        sb->used_mask &= (uint16_t)~bit;
        if (sb->used_cnt) sb->used_cnt--;
    }
    if (sb->used_cnt == 0u) {
        if (z->page_free) z->page_free(sb->page, z->io_ctx);
        sb->page = NULL;
        sb->used_mask = 0u;
        sb->cls = 0u;
        if (z->phys_pages) z->phys_pages--;
    }
}

static int zram_slab_alloc_slot(oxos_zram_ctx_t *z, uint8_t cls, uint16_t *out_slab, uint8_t *out_pos)
{
    uint8_t cap = k_zram_cls_cap[cls];
    uint32_t i, empty = ZRAM_MAX_SLABS;
    for (i = 0u; i < ZRAM_MAX_SLABS; ++i) {
        if (z->slabs[i].page) {
            if (z->slabs[i].cls == cls && z->slabs[i].used_cnt < cap) {
                for (uint8_t p = 0u; p < cap; ++p) {
                    if (!(z->slabs[i].used_mask & (1u << p))) {
                        z->slabs[i].used_mask |= (uint16_t)(1u << p);
                        z->slabs[i].used_cnt++;
                        *out_slab = (uint16_t)i;
                        *out_pos = p;
                        return 1;
                    }
                }
            }
        } else if (empty == ZRAM_MAX_SLABS) {
            empty = i;
        }
    }
    /* Grow by 1 page (4 KiB) if within dynamic cap */
    if (empty == ZRAM_MAX_SLABS || !z->page_alloc) return 0;
    if (((z->phys_pages + 1u) << 12) > z->dynamic_cap_b) return 0;
    uint8_t *pg = (uint8_t *)z->page_alloc(z->io_ctx);
    if (!pg) return 0;
    z->slabs[empty].page = pg;
    z->slabs[empty].cls = cls;
    z->slabs[empty].used_mask = 1u;
    z->slabs[empty].used_cnt = 1u;
    z->phys_pages++;
    *out_slab = (uint16_t)empty;
    *out_pos = 0u;
    return 1;
}

static uint32_t zram_effective_ratio_x100(const oxos_zram_ctx_t *z)
{
    uint32_t orig_kb = z->orig_pages << 2;
    uint32_t phys_kb = z->phys_pages << 2;
    if (phys_kb == 0u) return orig_kb ? 9999u : 200u;
    /* Pure 32-bit math (orig_kb <= 1024 KiB for 256 slots -> orig_kb*100 fits easily in u32) */
    return (orig_kb * 100u) / phys_kb;
}

static __attribute__((noinline)) void zram_prof_sync(const oxos_zram_ctx_t *z)
{
    g_oxos_kern_prof.zram_pages       = z->orig_pages;
    g_oxos_kern_prof.zram_stored_b    = z->phys_pages << 12;
    g_oxos_kern_prof.zram_same_filled = z->same_filled_pages;
    g_oxos_kern_prof.zram_incomp_rej  = z->incomp_rejects;
}

static __attribute__((noinline)) int zram_disk_w(oxos_zram_ctx_t *z, uint32_t slot, const void *buf, uint32_t len)
{
    if (!z->disk_w) return 0;
    uint32_t t0 = oxos_mm_rdtsc32();
    int ok = z->disk_w(slot, buf, len, z->io_ctx);
    g_oxos_kern_prof.zswap_io_tsc += oxos_mm_rdtsc32() - t0;
    return ok;
}

static __attribute__((noinline)) int zram_disk_r(oxos_zram_ctx_t *z, uint32_t slot, void *buf, uint32_t cap, uint32_t *got)
{
    uint32_t t0 = oxos_mm_rdtsc32();
    int ok = z->disk_r ? z->disk_r(slot, buf, cap, got, z->io_ctx) : 0;
    g_oxos_kern_prof.zswap_io_tsc += oxos_mm_rdtsc32() - t0;
    g_oxos_kern_prof.zswap_refaults++;
    return ok;
}

static int zram_spill_coldest(oxos_zram_ctx_t *z)
{
    uint32_t i, best = ZRAM_MAX_SLOTS, bt = 0xFFFFFFFFu;
    if (!z->disk_w) return 0;
    for (i = 0u; i < ZRAM_MAX_SLOTS; ++i) {
        if (z->slots[i].state == ZRAM_ST_IN_RAM && z->slots[i].lru_tick < bt) {
            bt = z->slots[i].lru_tick;
            best = i;
        }
    }
    if (best == ZRAM_MAX_SLOTS) return 0;
    zram_slot_t *s = &z->slots[best];
    zram_slab_t *sb = &z->slabs[s->slab_idx];
    uint8_t *src = sb->page + ((uint32_t)s->slot_in_slab * (uint32_t)k_zram_cls_sz[sb->cls]);
    if (!zram_disk_w(z, best, src, s->clen)) return 0;
    zram_slab_release_slot(z, s->slab_idx, s->slot_in_slab);
    s->slab_idx = ZRAM_SLAB_NONE; /* non-aliasing: evicted slot owns zero slab memory */
    s->slot_in_slab = 0u;
    s->state = ZRAM_ST_ON_ZSWAP;
    z->zswap_spills++;
    z->z_writeback_kb += (s->clen + 1023u) >> 10;
    zram_prof_sync(z);
    return 1;
}

void oxos_zram_init(oxos_zram_ctx_t *z, uint32_t mem_limit_b,
                    zram_page_alloc_fn palloc, zram_page_free_fn pfree,
                    zswap_io_w_fn dw, zswap_io_r_fn dr, void *io)
{
    memset(z, 0, sizeof(*z));
    z->mem_limit_b = mem_limit_b;
    /* Hard thrash-stop ceiling: ~30% of mem_limit_b (77/256 = 30.08%), page-aligned, zero 64-bit div */
    z->hard_cap_b = (((mem_limit_b >> 8) * 77u) & ~0xFFFu);
    if (z->hard_cap_b < 4096u && mem_limit_b >= 4096u) z->hard_cap_b = 4096u;
    /* Zero-floor: starts at 0 B physically allocated; dynamic_cap_b adapts up to hard_cap_b */
    z->dynamic_cap_b = z->hard_cap_b;
    z->page_alloc = palloc;
    z->page_free = pfree;
    z->disk_w = dw;
    z->disk_r = dr;
    z->io_ctx = io;
    g_oxos_kern_prof.flags |= OXOS_KP_FL_ZRAM_ON | (dw ? OXOS_KP_FL_ZSWAP_ON : 0u);
    zram_prof_sync(z);
}

void oxos_zram_eval_cap(oxos_zram_ctx_t *z, uint32_t decomp_us_frame, uint32_t cpu_budget_us)
{
    z->decomp_us_frame = decomp_us_frame;
    uint32_t ratio = zram_effective_ratio_x100(z);
    if ((z->phys_pages > 0u && ratio < 200u) || (cpu_budget_us > 0u && decomp_us_frame > cpu_budget_us)) {
        /* Ratio < 2.0x or CPU budget exceeded: tighten dynamic cap & spill cold tail to Z: */
        uint32_t cur_b = z->phys_pages << 12;
        uint32_t target = cur_b > 4096u ? (cur_b - 4096u) : 0u;
        if (target < z->dynamic_cap_b) z->dynamic_cap_b = target;
        while ((z->phys_pages << 12) > z->dynamic_cap_b) {
            if (!zram_spill_coldest(z)) break;
        }
    } else if (z->dynamic_cap_b < z->hard_cap_b) {
        uint32_t step = 16384u;
        z->dynamic_cap_b = (z->dynamic_cap_b + step <= z->hard_cap_b)
                         ? (z->dynamic_cap_b + step) : z->hard_cap_b;
    }
}

void oxos_zram_drop(oxos_zram_ctx_t *z, uint32_t key)
{
    for (uint32_t i = 0u; i < ZRAM_MAX_SLOTS; ++i) {
        zram_slot_t *s = &z->slots[i];
        if (s->state == ZRAM_ST_FREE || s->key != key) continue;
        if (s->state == ZRAM_ST_IN_RAM) {
            zram_slab_release_slot(z, s->slab_idx, s->slot_in_slab);
        } else if (s->state == ZRAM_ST_SAME_FILLED && z->same_filled_pages) {
            z->same_filled_pages--;
        }
        if (z->orig_pages) z->orig_pages--;
        memset(s, 0, sizeof(*s));
        zram_prof_sync(z);
        return;
    }
}

int oxos_zram_store(void *vctx, uint32_t key, const uint8_t page[4096])
{
    oxos_zram_ctx_t *z = (oxos_zram_ctx_t *)vctx;
    uint32_t fill_word = 0u, clen, i, slot = ZRAM_MAX_SLOTS;
    if (!z || !page) return 0;

    /* Reuse existing slot for same key (drops old storage cleanly first) */
    for (i = 0u; i < ZRAM_MAX_SLOTS; ++i) {
        if (z->slots[i].state != ZRAM_ST_FREE && z->slots[i].key == key) {
            oxos_zram_drop(z, key);
            slot = i;
            break;
        }
        if (z->slots[i].state == ZRAM_ST_FREE && slot == ZRAM_MAX_SLOTS) slot = i;
    }
    if (slot == ZRAM_MAX_SLOTS) return 0;

    /* 1. same_filled fast path: 0 B RAM for all-zero or constant-word pages */
    if (zram_is_same_filled((const uint32_t *)page, &fill_word)) {
        z->slots[slot] = (zram_slot_t){
            key, fill_word, 0u, 0u, ++z->tick, ZRAM_SLAB_NONE, 0u, ZRAM_ST_SAME_FILLED
        };
        z->same_filled_pages++;
        z->orig_pages++;
        zram_prof_sync(z);
        return 1;
    }

    /* 2. WKdm-P3 v2 compress into struct-owned scratch (0 B kernel stack, fxsave/fxrstor guarded) */
    {
        uint32_t comp_t0 = oxos_mm_rdtsc32();
        zram_fx_enter(z->fx_buf);
        clen = oxos_wkdm_p3_compress_4k((const uint32_t *)page, (uint8_t *)z->scratch, WKDM_MAX_OUT);
        zram_fx_leave(z->fx_buf);
        g_oxos_kern_prof.zram_comp_tsc += oxos_mm_rdtsc32() - comp_t0;
    }

    /* 3. Incompressible reject (> 3,072 B): route directly to Z: writeback if available, else skip */
    if (clen == 0u || clen > WKDM_MAX_OUT) {
        z->incomp_rejects++;
        if (z->mem_press >= 1u && zram_disk_w(z, slot, page, 4096u)) {
            z->slots[slot] = (zram_slot_t){
                key, 0u, 4096u, zram_fnv1a(page, 4096u), ++z->tick,
                ZRAM_SLAB_NONE, 0u, ZRAM_ST_ON_ZSWAP_RAW
            };
            z->orig_pages++;
            z->zswap_spills++;
            z->z_writeback_kb += 4u;
            zram_prof_sync(z);
            return 1;
        }
        zram_prof_sync(z);
        return 0;
    }

    /* 4. Allocate zsmalloc size-class slot (spill cold-tail to Z: if cap hit) */
    uint8_t cls = zram_size_class(clen);
    uint16_t slab_idx = ZRAM_SLAB_NONE;
    uint8_t pos = 0u;
    while (!zram_slab_alloc_slot(z, cls, &slab_idx, &pos)) {
        if (!zram_spill_coldest(z)) return 0;
    }
    uint8_t *dst = z->slabs[slab_idx].page + ((uint32_t)pos * (uint32_t)k_zram_cls_sz[cls]);
    memcpy(dst, z->scratch, clen);
    z->slots[slot] = (zram_slot_t){
        key, 0u, clen, zram_fnv1a(z->scratch, clen), ++z->tick, slab_idx, pos, ZRAM_ST_IN_RAM
    };
    z->orig_pages++;
    zram_prof_sync(z);
    return 1;
}

int oxos_zram_load(void *vctx, uint32_t key, uint8_t page[4096])
{
    oxos_zram_ctx_t *z = (oxos_zram_ctx_t *)vctx;
    uint32_t i, got = 0u;
    if (!z || !page) return 0;

    for (i = 0u; i < ZRAM_MAX_SLOTS; ++i) {
        zram_slot_t *s = &z->slots[i];
        if (s->state == ZRAM_ST_FREE || s->key != key) continue;
        s->lru_tick = ++z->tick;

        if (s->state == ZRAM_ST_SAME_FILLED) {
            uint32_t *w = (uint32_t *)page;
            for (uint32_t k = 0u; k < WKDM_WORDS; ++k) w[k] = s->fill_word;
            return 1;
        }
        if (s->state == ZRAM_ST_ON_ZSWAP_RAW) {
            if (!zram_disk_r(z, i, z->scratch, 4096u, &got) || got != 4096u) {
                z->crc_rejects++;
                return 0;
            }
            if (zram_fnv1a(z->scratch, 4096u) != s->fnv1a) {
                z->crc_rejects++;
                return 0;
            }
            memcpy(page, z->scratch, 4096u);
            return 1;
        }

        const uint8_t *src;
        if (s->state == ZRAM_ST_ON_ZSWAP) {
            if (!zram_disk_r(z, i, z->scratch, sizeof(z->scratch), &got) || got != s->clen) {
                z->crc_rejects++;
                return 0;
            }
            src = (const uint8_t *)z->scratch;
        } else {
            zram_slab_t *sb = &z->slabs[s->slab_idx];
            src = sb->page + ((uint32_t)s->slot_in_slab * (uint32_t)k_zram_cls_sz[sb->cls]);
        }
        if (zram_fnv1a(src, s->clen) != s->fnv1a) {
            z->crc_rejects++;
            return 0;
        }
        z->decomp_faults_s++;
        {
            uint32_t dec_t0 = oxos_mm_rdtsc32();
            zram_fx_enter(z->fx_buf);
            int rc = oxos_wkdm_p3_decompress_4k(src, s->clen, (uint32_t *)page);
            zram_fx_leave(z->fx_buf);
            g_oxos_kern_prof.zram_decomp_tsc += oxos_mm_rdtsc32() - dec_t0;
            return rc == 0;
        }
    }
    return 0;
}

void oxos_zram_get_stats(void *vctx, oxos_zram_stats_t *out)
{
    const oxos_zram_ctx_t *z = (const oxos_zram_ctx_t *)vctx;
    if (!z || !out) return;
    out->zram_orig_kb         = z->orig_pages << 2;
    out->zram_phys_kb         = z->phys_pages << 2;
    out->effective_ratio_x100 = zram_effective_ratio_x100(z);
    out->same_filled_pages    = z->same_filled_pages;
    out->incomp_rejects       = z->incomp_rejects;
    out->ksm_merged_pages     = z->ksm_merged_pages;
    out->decomp_faults_s      = z->decomp_faults_s;
    out->decomp_us_frame      = z->decomp_us_frame;
    out->z_writeback_kb       = z->z_writeback_kb;
    out->crc_rejects          = z->crc_rejects;
    out->dynamic_cap_b        = z->dynamic_cap_b;
}
