/* dbg_d3d.h - opt-in Tier-2 D3D/surface leak + double-free tracker
 * (#1024 T2-5, --dbg-d3d). Records live D3D allocations in a fixed
 * open-addressing table carved from dbg_arena so a leak report can
 * name the allocation site, tag, and epoch of every surface that was
 * never freed, and so a second free of the same pointer is counted
 * instead of crashing.
 *
 * Fail-closed: H7_DBG_D3D without TELEM is a compile error. When
 * H7_DBG_D3D is unset (release, playtest, baseline dev) every macro
 * collapses to a no-op: 0 bytes, 0 cycles, no types or symbols, and
 * macro arguments are not evaluated.
 *
 * When enabled this header is standalone (<stdint.h> types only).
 * Definitions live in src/dev/dbg_d3d.c, which allocates the table
 * from dbg_arena (H7_DBG_PROBE_D3D region); the arena must be
 * initialized and unsealed before h7_d3d_init. */
#if defined(H7_DBG_D3D) && !defined(TELEM)
#error "Tier-2 debug probes are dev-only (TELEM required)"
#endif

#ifndef H7_DBG_D3D_H
#define H7_DBG_D3D_H

#ifdef H7_DBG_D3D
#include <stddef.h>
#include <stdint.h>

#define H7_D3D_TABLE_MAX (1536u * 1024u) /* 1.5 MB table cap */
/* 1.5 MB / 24 B per slot is exactly 65536 slots, so the cap is a
 * whole power-of-two table with no remainder. */
#define H7_D3D_SLOT_MAX 65536u

#define H7_D3D_EMPTY     0u /* never used; terminates a probe chain */
#define H7_D3D_LIVE      1u /* tracked allocation, refcnt >= 1 */
#define H7_D3D_TOMBSTONE 2u /* freed; ptr kept for double-free checks */

/* Return codes for h7_d3d_track_alloc / h7_d3d_track_free. */
#define H7_D3D_OK            0
#define H7_D3D_ERR          (-1) /* not initialized, or ptr == 0 */
#define H7_D3D_DUPLICATE     1   /* alloc: ptr already live (refcnt++) */
#define H7_D3D_TABLE_FULL   (-2) /* alloc: no slot; counted as a drop */
#define H7_D3D_DOUBLE_FREE  (-3) /* free: ptr already freed */
#define H7_D3D_UNKNOWN_FREE (-4) /* free: ptr never tracked (or evicted) */

/* One tracked allocation. Layout exact, naturally aligned on 32-bit
 * and 64-bit. Tombstones keep ptr/site_id/bytes/tag/epoch so a
 * double free is recognized until the slot is reused. */
struct h7_d3d_slot {
    uint32_t ptr;     /* 0x00 tracked pointer, as a 32-bit address */
    uint32_t site_id; /* 0x04 allocation site id */
    uint32_t bytes;   /* 0x08 allocation size in bytes */
    uint16_t tag;     /* 0x0C caller tag (surface kind, pool, ...) */
    uint16_t epoch;   /* 0x0E caller epoch (level load, reset, ...) */
    uint32_t refcnt;  /* 0x10 live references; 0 on a tombstone */
    uint32_t state;   /* 0x14 H7_D3D_EMPTY / LIVE / TOMBSTONE */
};

/* Point-in-time tracker summary. live_bytes/peak_bytes saturate at
 * UINT32_MAX rather than wrapping on bogus sizes. */
struct h7_d3d_summary {
    uint32_t live_count;         /* live slots (refcnt >= 1) */
    uint32_t live_bytes;         /* sum of live slot bytes, once each */
    uint32_t peak_bytes;         /* high-water mark of live_bytes */
    uint32_t double_free_count;  /* frees of an already-freed ptr */
    uint32_t unknown_free_count; /* frees of a never-tracked ptr */
    uint32_t table_full_drops;   /* allocs dropped: table full */
    uint32_t duplicate_allocs;   /* allocs of an already-live ptr */
    uint32_t slot_count;         /* table capacity in slots */
};

_Static_assert(sizeof(struct h7_d3d_slot) == 24, "h7_d3d_slot must be 24 B");
_Static_assert(offsetof(struct h7_d3d_slot, site_id) == 0x04, "site_id offset");
_Static_assert(offsetof(struct h7_d3d_slot, bytes) == 0x08, "bytes offset");
_Static_assert(offsetof(struct h7_d3d_slot, tag) == 0x0C, "tag offset");
_Static_assert(offsetof(struct h7_d3d_slot, epoch) == 0x0E, "epoch offset");
_Static_assert(offsetof(struct h7_d3d_slot, refcnt) == 0x10, "refcnt offset");
_Static_assert(offsetof(struct h7_d3d_slot, state) == 0x14, "state offset");
_Static_assert(sizeof(struct h7_d3d_summary) == 32, "h7_d3d_summary must be 32 B");
_Static_assert(H7_D3D_TABLE_MAX == 1536u * 1024u, "table cap must be 1.5 MB");
_Static_assert(H7_D3D_SLOT_MAX * sizeof(struct h7_d3d_slot) == H7_D3D_TABLE_MAX,
               "slot cap must exactly fill the table cap");

/* Allocate the slot table from dbg_arena (H7_DBG_PROBE_D3D region).
 * table_bytes is clamped to H7_D3D_TABLE_MAX; capacity is the
 * largest power-of-two slot count that fits. Returns 0 on success,
 * -1 on refusal (< 1 slot, no arena space, or already initialized). */
int h7_d3d_init(uint32_t table_bytes);
/* Track an allocation. A new ptr inserts a live slot (reusing the
 * first tombstone on its probe chain) and adds bytes to the live
 * total. An already-live ptr is a duplicate: refcnt is incremented,
 * the original site/tag/epoch/bytes are kept, live totals are not
 * double-counted, and H7_D3D_DUPLICATE is returned. A full table
 * drops the record, counts table_full_drops, and returns
 * H7_D3D_TABLE_FULL. ptr == 0 or no init returns H7_D3D_ERR. */
int h7_d3d_track_alloc(uint32_t ptr, uint32_t site_id, uint16_t tag,
                       uint32_t bytes, uint16_t epoch);
/* Track a free. Decrements refcnt; at zero the slot becomes a
 * tombstone and its bytes leave the live total. Freeing a tombstone
 * counts a double free, freeing a never-tracked (or since-reused)
 * ptr counts an unknown free; neither crashes. ptr == 0 or no init
 * returns H7_D3D_ERR and counts nothing. */
int h7_d3d_track_free(uint32_t ptr);
/* Copy the current summary to *out. Returns 0 on success; -1 if out
 * is null, or before init (in which case *out is zeroed). */
int h7_d3d_stats(struct h7_d3d_summary *out);

#define H7_D3D_INIT(table_bytes) h7_d3d_init((table_bytes))
#define H7_D3D_TRACK_ALLOC(ptr, site, tag, bytes, epoch) \
    h7_d3d_track_alloc((ptr), (site), (tag), (bytes), (epoch))
#define H7_D3D_TRACK_FREE(ptr) h7_d3d_track_free((ptr))
#define H7_D3D_STATS(out)      h7_d3d_stats((out))

#else /* !H7_DBG_D3D: zero-cost in release, playtest, and baseline dev */

#define H7_D3D_INIT(table_bytes)                        (0)
#define H7_D3D_TRACK_ALLOC(ptr, site, tag, bytes, epoch) (0)
#define H7_D3D_TRACK_FREE(ptr)                          (0)
#define H7_D3D_STATS(out)                               (0)

#endif /* H7_DBG_D3D */
#endif /* H7_DBG_D3D_H */
