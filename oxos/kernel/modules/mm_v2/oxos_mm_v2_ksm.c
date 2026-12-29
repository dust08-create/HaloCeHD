/* SPDX-License-Identifier: MIT
 * oxos/kernel/modules/mm_v2/oxos_mm_v2_ksm.c
 * Bounded Idle Same-Page & Zero-Page KSM Compaction (#1295/#1380)
 * Strictly <= 4 cold non-DMA RO pages/frame, <= 80 us/frame, 0 B static kernel BSS.
 */
#include "oxos_mm_v2.h"
#ifdef OXOS_KERNEL
#include <runtime/c_library.h>
#else
#include <string.h>
#endif

#define KSM_MAX_PAGES      128u
#define KSM_MAX_SCAN_PER_F 4u   /* strictly <= 4 cold non-DMA RO pages/frame */
#define KSM_BUDGET_CAP_US  80u  /* strictly <= 80 us/frame */

typedef void (*ksm_free_page_fn)(uint32_t pfn, void *ctx);
typedef void (*ksm_remap_cow_fn)(uint32_t virt_id, uint32_t shared_pfn, void *ctx);

typedef struct {
    uint32_t       virt_id;
    uint32_t       pfn;
    uint32_t       hash;
    const uint8_t *data;
    uint8_t        ro_cold;
    uint8_t        dma_or_wc;
    uint8_t        merged;
} ksm_page_ent_t;

typedef struct {
    ksm_page_ent_t   ents[KSM_MAX_PAGES];
    uint32_t         count;
    uint32_t         cursor;
    uint32_t         zero_pfn;
    uint32_t         zero_merges;
    uint32_t         dup_merges;
    uint32_t         pages_freed;
    ksm_free_page_fn free_fn;
    ksm_remap_cow_fn remap_fn;
    void            *cb_ctx;
} oxos_ksm_ctx_t;

static uint32_t ksm_hash_page(const uint8_t p[4096], int *is_zero)
{
    const uint32_t *w = (const uint32_t *)p;
    uint32_t i, acc = 0u, h = 2166136261u;
    for (i = 0u; i < 1024u; ++i) {
        acc |= w[i];
        h ^= w[i];
        h *= 16777619u;
    }
    *is_zero = (acc == 0u);
    return h;
}

void oxos_ksm_init(oxos_ksm_ctx_t *k, uint32_t zero_pfn,
                   ksm_free_page_fn ff, ksm_remap_cow_fn rf, void *ctx)
{
    memset(k, 0, sizeof(*k));
    k->zero_pfn = zero_pfn;
    k->free_fn = ff;
    k->remap_fn = rf;
    k->cb_ctx = ctx;
}

int oxos_ksm_register(oxos_ksm_ctx_t *k, uint32_t virt_id, uint32_t pfn,
                      const uint8_t *data, uint8_t ro_cold, uint8_t dma_or_wc)
{
    if (k->count >= KSM_MAX_PAGES) return 0;
    k->ents[k->count++] = (ksm_page_ent_t){ virt_id, pfn, 0u, data, ro_cold, dma_or_wc, 0u };
    return 1;
}

uint32_t oxos_ksm_idle_step(oxos_ksm_ctx_t *k, uint32_t budget_us)
{
    uint32_t scanned = 0u, freed = 0u, tries = 0u;
    uint32_t max_scan = budget_us >= KSM_BUDGET_CAP_US ? KSM_MAX_SCAN_PER_F : (budget_us / 20u);
    if (!max_scan || !k->count) return 0u;
    if (max_scan > KSM_MAX_SCAN_PER_F) max_scan = KSM_MAX_SCAN_PER_F;
    while (scanned < max_scan && tries < k->count) {
        ksm_page_ent_t *e = &k->ents[k->cursor];
        k->cursor = (k->cursor + 1u) % k->count;
        ++tries;
        if (!e->ro_cold || e->dma_or_wc || e->merged || !e->data) continue;
        ++scanned;
        int is_zero = 0;
        e->hash = ksm_hash_page(e->data, &is_zero);
        if (is_zero) {
            if (k->remap_fn) k->remap_fn(e->virt_id, k->zero_pfn, k->cb_ctx);
            if (k->free_fn)  k->free_fn(e->pfn, k->cb_ctx);
            e->pfn = k->zero_pfn;
            e->merged = 1u;
            k->zero_merges++;
            k->pages_freed++;
            freed++;
            continue;
        }
        for (uint32_t j = 0u; j < k->count; ++j) {
            ksm_page_ent_t *o = &k->ents[j];
            if (o == e || !o->ro_cold || o->dma_or_wc || !o->hash ||
                o->hash != e->hash || o->pfn == e->pfn) continue;
            if (memcmp(o->data, e->data, 4096u) == 0) {
                if (k->remap_fn) k->remap_fn(e->virt_id, o->pfn, k->cb_ctx);
                if (k->free_fn)  k->free_fn(e->pfn, k->cb_ctx);
                e->pfn = o->pfn;
                e->merged = 1u;
                k->dup_merges++;
                k->pages_freed++;
                freed++;
                break;
            }
        }
    }
    return freed;
}
