/* SPDX-License-Identifier: MIT
 * oxos/kernel/modules/mm_v2/oxos_mm_v2_buddy.c
 * <64 MiB Contiguous DMA Buddy Allocator + Targeted Page Compactor (#1380)
 * Pure C11 freestanding (zero SSE, zero __udivdi3, 0 B static kernel BSS).
 */
#include "oxos_mm_v2.h"
#ifdef OXOS_KERNEL
#include <runtime/c_library.h>
#else
#include <string.h>
#endif

#define MM_PAGE_SHIFT        12u
#define MM_LOW_PAGES         16384u /* 64 MiB NV2A DMA-visible low RAM */
#define MM_MAX_ORDER         13u    /* 4 KiB << 13 = 32 MiB */
#define MM_BUDDY_MAX_CLIENTS 64u

typedef enum {
    MM_PG_FREE       = 0,
    MM_PG_PINNED_DMA = 1,
    MM_PG_RELOC_CPU  = 2,
    MM_PG_Z_LRU      = 3
} mm_pg_cls_t;

typedef void (*mm_rebind_fn)(void *new_base, uint32_t granted_b, void *ctx);
typedef int  (*mm_spill_z_fn)(void *ctx);

typedef struct {
    uint8_t  cls;
    uint8_t  order;
    uint16_t cid;
} mm_pg_meta_t;

typedef struct {
    uint32_t      base_pfn;
    uint32_t      n_pages;
    uint32_t      fixed_hdr_b;
    uint8_t       cls;
    uint8_t       active;
    mm_rebind_fn  on_rebind;
    mm_spill_z_fn spill_z;
    void         *ctx;
} mm_buddy_client_t;

typedef struct {
    uint8_t          *low_base;
    uint8_t          *high_base;
    uint32_t          low_pages;
    uint32_t          high_pages;
    uint32_t          high_bump;
    mm_pg_meta_t      meta[MM_LOW_PAGES];
    uint16_t          free_cnt[MM_MAX_ORDER + 1u];
    mm_buddy_client_t clients[MM_BUDDY_MAX_CLIENTS];
    uint32_t          compactions;
    uint32_t          pages_migrated;
} mm_v2_buddy_t;

static void buddy_mark(mm_v2_buddy_t *b, uint32_t pfn, uint32_t ord, uint8_t cls, uint16_t cid)
{
    uint32_t i, n = 1u << ord;
    for (i = 0u; i < n; ++i) {
        b->meta[pfn + i].cls = cls;
        b->meta[pfn + i].order = (uint8_t)ord;
        b->meta[pfn + i].cid = cid;
    }
}

void mm_v2_buddy_init(mm_v2_buddy_t *b, void *low_mem, uint32_t low_pages,
                      void *high_mem, uint32_t high_pages)
{
    uint32_t pfn = 0u;
    memset(b, 0, sizeof(*b));
    b->low_base = (uint8_t *)low_mem;
    b->high_base = (uint8_t *)high_mem;
    b->low_pages = low_pages > MM_LOW_PAGES ? MM_LOW_PAGES : low_pages;
    b->high_pages = high_pages;
    while (pfn < b->low_pages) {
        uint32_t ord = MM_MAX_ORDER;
        while (ord > 0u && ((pfn & ((1u << ord) - 1u)) || pfn + (1u << ord) > b->low_pages)) --ord;
        buddy_mark(b, pfn, ord, MM_PG_FREE, 0u);
        b->free_cnt[ord]++;
        pfn += (1u << ord);
    }
}

static int buddy_find_free(mm_v2_buddy_t *b, uint32_t ord, uint32_t *out_pfn)
{
    uint32_t step = 1u << ord, pfn;
    for (pfn = 0u; pfn + step <= b->low_pages; pfn += step) {
        if (b->meta[pfn].cls == MM_PG_FREE && b->meta[pfn].order == ord) {
            *out_pfn = pfn;
            return 1;
        }
    }
    return 0;
}

int mm_v2_buddy_alloc_pfn(mm_v2_buddy_t *b, uint32_t ord, uint8_t cls, uint16_t cid, uint32_t *out_pfn)
{
    uint32_t cur, pfn;
    if (ord > MM_MAX_ORDER) return 0;
    for (cur = ord; cur <= MM_MAX_ORDER; ++cur) {
        if (b->free_cnt[cur] && buddy_find_free(b, cur, &pfn)) {
            b->free_cnt[cur]--;
            while (cur > ord) {
                --cur;
                buddy_mark(b, pfn + (1u << cur), cur, MM_PG_FREE, 0u);
                b->free_cnt[cur]++;
            }
            buddy_mark(b, pfn, ord, cls, cid);
            *out_pfn = pfn;
            return 1;
        }
    }
    return 0;
}

void mm_v2_buddy_free_pfn(mm_v2_buddy_t *b, uint32_t pfn, uint32_t ord)
{
    while (ord < MM_MAX_ORDER) {
        uint32_t buddy = pfn ^ (1u << ord);
        if (buddy + (1u << ord) > b->low_pages) break;
        if (b->meta[buddy].cls != MM_PG_FREE || b->meta[buddy].order != ord) break;
        b->free_cnt[ord]--;
        if (buddy < pfn) pfn = buddy;
        ++ord;
    }
    buddy_mark(b, pfn, ord, MM_PG_FREE, 0u);
    b->free_cnt[ord]++;
}

int mm_v2_buddy_bind_movable(mm_v2_buddy_t *b, uint32_t ord, uint8_t cls, uint32_t fixed_hdr_b,
                             mm_rebind_fn on_rebind, mm_spill_z_fn spill_z, void *ctx)
{
    uint32_t i, pfn;
    if (cls != MM_PG_RELOC_CPU && cls != MM_PG_Z_LRU) return -1;
    for (i = 0u; i < MM_BUDDY_MAX_CLIENTS; ++i) {
        if (!b->clients[i].active) break;
    }
    if (i == MM_BUDDY_MAX_CLIENTS || !mm_v2_buddy_alloc_pfn(b, ord, cls, (uint16_t)(i + 1u), &pfn)) return -1;
    b->clients[i] = (mm_buddy_client_t){ pfn, 1u << ord, fixed_hdr_b, cls, 1u, on_rebind, spill_z, ctx };
    if (on_rebind) on_rebind(b->low_base + (pfn << MM_PAGE_SHIFT), (1u << ord) << MM_PAGE_SHIFT, ctx);
    return (int)i;
}

static int migrate_client_out(mm_v2_buddy_t *b, uint32_t idx)
{
    mm_buddy_client_t *c = &b->clients[idx];
    uint32_t bytes = c->n_pages << MM_PAGE_SHIFT, ord = 0u;
    while ((1u << ord) < c->n_pages) ++ord;
    if (c->cls == MM_PG_Z_LRU && c->spill_z) {
        if (!c->spill_z(c->ctx)) return 0;
        mm_v2_buddy_free_pfn(b, c->base_pfn, ord);
        c->active = 0u;
        if (c->on_rebind) c->on_rebind(NULL, 0u, c->ctx);
        b->pages_migrated += c->n_pages;
        return 1;
    }
    if (b->high_bump + c->n_pages > b->high_pages) return 0;
    uint8_t *dst = b->high_base + (b->high_bump << MM_PAGE_SHIFT);
    memcpy(dst, b->low_base + (c->base_pfn << MM_PAGE_SHIFT), bytes); /* preserves 0..fixed_hdr_b */
    b->high_bump += c->n_pages;
    mm_v2_buddy_free_pfn(b, c->base_pfn, ord);
    c->active = 0u;
    if (c->on_rebind) c->on_rebind(dst, bytes, c->ctx);
    b->pages_migrated += c->n_pages;
    return 1;
}

void *mm_v2_compact_dma_window(mm_v2_buddy_t *b, uint32_t ord, uint32_t *out_pfn)
{
    uint32_t step = 1u << ord, best_w = 0xFFFFFFFFu, best_occ = 0xFFFFFFFFu, w, i, pfn;
    if (mm_v2_buddy_alloc_pfn(b, ord, MM_PG_PINNED_DMA, 0u, &pfn)) {
        if (out_pfn) *out_pfn = pfn;
        return b->low_base + (pfn << MM_PAGE_SHIFT);
    }
    for (w = 0u; w + step <= b->low_pages; w += step) {
        uint32_t occ = 0u;
        int pinned = 0;
        for (i = 0u; i < step; ++i) {
            uint8_t c = b->meta[w + i].cls;
            if (c == MM_PG_PINNED_DMA) {
                pinned = 1;
                break;
            }
            if (c != MM_PG_FREE) ++occ;
        }
        if (!pinned && occ < best_occ) {
            best_occ = occ;
            best_w = w;
        }
    }
    if (best_w == 0xFFFFFFFFu) return NULL;
    for (i = 0u; i < step; ++i) {
        uint16_t cid = b->meta[best_w + i].cid;
        if (cid && b->clients[cid - 1u].active && !migrate_client_out(b, cid - 1u)) return NULL;
    }
    b->compactions++;
    if (!mm_v2_buddy_alloc_pfn(b, ord, MM_PG_PINNED_DMA, 0u, &pfn)) return NULL;
    if (out_pfn) *out_pfn = pfn;
    return b->low_base + (pfn << MM_PAGE_SHIFT);
}
