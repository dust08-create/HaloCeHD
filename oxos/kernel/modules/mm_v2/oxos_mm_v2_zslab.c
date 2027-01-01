/* SPDX-License-Identifier: MIT
 * oxos/kernel/modules/mm_v2/oxos_mm_v2_zslab.c
 * Standardized Z:\<tag>.slab LRU Spill/Reload Slab (#1379/#1380)
 * Pure C11 freestanding (zero SSE, zero __udivdi3, 0 B static kernel BSS).
 */
#include "oxos_mm_v2.h"
#ifdef OXOS_KERNEL
#include <runtime/c_library.h>
#else
#include <string.h>
#endif

#define ZSLAB_MAGIC     0x424C535Au /* "ZSLB" */
#define ZSLAB_VER       1u
#define ZSLAB_MAX_SLOTS 32u

typedef struct {
    uint32_t magic;
    uint32_t ver;
    uint32_t map_crc;
    uint32_t fnv1a;
} zslab_hdr_t;

OXOS_MM_STATIC_ASSERT(sizeof(zslab_hdr_t) == 16u, "zslab_hdr_t 16B layout");

typedef int  (*zslab_io_write_fn)(const char *path, const void *buf, uint32_t len, uint32_t *out_us, void *io);
typedef int  (*zslab_io_read_fn)(const char *path, void *buf, uint32_t cap, uint32_t *out_len, uint32_t *out_us, void *io);
typedef void (*zslab_io_unlink_fn)(const char *path, void *io);

typedef struct {
    char     path[32];
    uint32_t key_hash;
    uint32_t bytes;
    uint32_t lru_tick;
    uint8_t  used;
} zslab_slot_t;

typedef struct {
    zslab_slot_t       slots[ZSLAB_MAX_SLOTS];
    uint32_t           disk_used_b;
    uint32_t           disk_max_b;
    uint32_t           tick;
    uint32_t           map_crc;
    uint32_t           measured_spill_ewma;
    uint32_t           evictions;
    uint32_t           crc_rejects;
    zslab_io_write_fn  write_fn;
    zslab_io_read_fn   read_fn;
    zslab_io_unlink_fn unlink_fn;
    void              *io_ctx;
} zslab_ring_t;

uint32_t zslab_fnv1a(const void *data, uint32_t len)
{
    const uint8_t *p = (const uint8_t *)data;
    uint32_t h = 2166136261u, i;
    for (i = 0u; i < len; ++i) {
        h ^= p[i];
        h *= 16777619u;
    }
    return h;
}

static void zslab_update_udma_cost(zslab_ring_t *r, uint32_t bytes, uint32_t us)
{
    uint32_t kb = (bytes + 1023u) >> 10;
    if (!kb || !us) return;
    uint32_t sample = (us <= 0x3FFFFFu) ? ((us << 10) / kb) : 200000u;
    if (sample > 200000u) sample = 200000u;
    r->measured_spill_ewma = r->measured_spill_ewma ? ((r->measured_spill_ewma * 3u + sample) >> 2) : sample;
}

void zslab_init(zslab_ring_t *r, uint32_t map_crc, uint32_t disk_max_b,
                zslab_io_write_fn wf, zslab_io_read_fn rf, zslab_io_unlink_fn uf, void *io)
{
    memset(r, 0, sizeof(*r));
    r->map_crc = map_crc;
    r->disk_max_b = disk_max_b;
    r->write_fn = wf;
    r->read_fn = rf;
    r->unlink_fn = uf;
    r->io_ctx = io;
    r->measured_spill_ewma = 0u; /* purely measured via zslab_note_io(); zero static perf defaults (#1380) */
}

static void zslab_evict_lru(zslab_ring_t *r)
{
    uint32_t i, best = ZSLAB_MAX_SLOTS, best_t = 0xFFFFFFFFu;
    for (i = 0u; i < ZSLAB_MAX_SLOTS; ++i) {
        if (r->slots[i].used && r->slots[i].lru_tick < best_t) {
            best_t = r->slots[i].lru_tick;
            best = i;
        }
    }
    if (best == ZSLAB_MAX_SLOTS) return;
    if (r->unlink_fn) r->unlink_fn(r->slots[best].path, r->io_ctx);
    r->disk_used_b -= r->slots[best].bytes;
    r->slots[best].used = 0u;
    r->evictions++;
}

int zslab_spill(zslab_ring_t *r, const char *tag, uint32_t key_hash,
                const void *payload, uint32_t len, uint8_t *scratch, uint32_t scratch_cap)
{
    uint32_t total = (uint32_t)sizeof(zslab_hdr_t) + len, i, slot = ZSLAB_MAX_SLOTS, us = 0u;
    if (!r->write_fn || total > scratch_cap || total > r->disk_max_b) return 0;
    for (i = 0u; i < ZSLAB_MAX_SLOTS; ++i) {
        if (r->slots[i].used && r->slots[i].key_hash == key_hash) {
            r->disk_used_b -= r->slots[i].bytes;
            r->slots[i].used = 0u;
            slot = i;
            break;
        }
    }
    while (r->disk_used_b + total > r->disk_max_b) zslab_evict_lru(r);
    if (slot == ZSLAB_MAX_SLOTS) {
        for (i = 0u; i < ZSLAB_MAX_SLOTS; ++i) {
            if (!r->slots[i].used) {
                slot = i;
                break;
            }
        }
        if (slot == ZSLAB_MAX_SLOTS) {
            zslab_evict_lru(r);
            for (i = 0u; i < ZSLAB_MAX_SLOTS; ++i) {
                if (!r->slots[i].used) {
                    slot = i;
                    break;
                }
            }
        }
    }
    zslab_hdr_t hdr = { ZSLAB_MAGIC, ZSLAB_VER, r->map_crc, zslab_fnv1a(payload, len) };
    memcpy(scratch, &hdr, sizeof(hdr));
    memcpy(scratch + sizeof(hdr), payload, len);
    char path[32];
    memset(path, 0, sizeof(path));
    path[0] = 'Z'; path[1] = ':'; path[2] = '\\';
    uint32_t p = 3u, t = 0u;
    while (tag[t] && p < 25u) path[p++] = tag[t++];
    memcpy(path + p, ".slab", 6u);
    if (!r->write_fn(path, scratch, total, &us, r->io_ctx)) return 0;
    zslab_update_udma_cost(r, total, us);
    memcpy(r->slots[slot].path, path, sizeof(path));
    r->slots[slot].key_hash = key_hash;
    r->slots[slot].bytes = total;
    r->slots[slot].lru_tick = ++r->tick;
    r->slots[slot].used = 1u;
    r->disk_used_b += total;
    return 1;
}

uint32_t zslab_reload(zslab_ring_t *r, uint32_t key_hash, void *dst, uint32_t dst_cap,
                      uint8_t *scratch, uint32_t scratch_cap)
{
    uint32_t i, got = 0u, us = 0u;
    if (!r->read_fn) return 0u;
    for (i = 0u; i < ZSLAB_MAX_SLOTS; ++i) {
        if (!r->slots[i].used || r->slots[i].key_hash != key_hash) continue;
        if (!r->read_fn(r->slots[i].path, scratch, scratch_cap, &got, &us, r->io_ctx)) return 0u;
        if (got < sizeof(zslab_hdr_t)) {
            r->crc_rejects++;
            return 0u;
        }
        zslab_hdr_t hdr;
        memcpy(&hdr, scratch, sizeof(hdr));
        uint32_t plen = got - (uint32_t)sizeof(zslab_hdr_t);
        if (hdr.magic != ZSLAB_MAGIC || hdr.ver != ZSLAB_VER || hdr.map_crc != r->map_crc ||
            plen > dst_cap || zslab_fnv1a(scratch + sizeof(hdr), plen) != hdr.fnv1a) {
            r->crc_rejects++;
            return 0u;
        }
        memcpy(dst, scratch + sizeof(hdr), plen);
        r->slots[i].lru_tick = ++r->tick;
        zslab_update_udma_cost(r, got, us);
        return plen;
    }
    return 0u;
}
