/* dbg_memguard.h - opt-in Tier-2 memory guard probe (#1025 T2-6).
 *
 * Fail-closed: defining H7_DBG_MEMGUARD without TELEM is a compile error.
 * When H7_DBG_MEMGUARD is not defined (release, playtest, and baseline
 * dev), every h7_mg_* call collapses to ((void)0) / (0) / (-1) for an
 * empty quarantine pop: 0 bytes, 0 cycles, arguments not evaluated.
 *
 * When enabled, this header is standalone: it takes its fixed-width types
 * from <stdint.h> and needs no includer typedefs. The quarantine ring is
 * allocated from the dbg_arena reserve (H7_DBG_PROBE_MEMGUARD) by
 * h7_mg_init(); definitions live in src/dev/dbg_memguard.c. */
#if defined(H7_DBG_MEMGUARD) && !defined(TELEM)
#error "Tier-2 debug probes are dev-only (TELEM required)"
#endif

#ifndef H7_DBG_MEMGUARD_H
#define H7_DBG_MEMGUARD_H

#include <stdint.h>

#include "dbg_arena.h"

/* Redzone geometry: 16 guard bytes on each side of the payload, filled
 * with the little-endian byte pattern of H7_MG_GUARD_WORD. Callers must
 * reserve H7_MG_REDZONE_BYTES writable bytes before and after the payload
 * they pass to h7_mg_stamp_redzone() / h7_mg_check_redzone(). */
#define H7_MG_REDZONE_BYTES 16u
#define H7_MG_GUARD_WORD    0xDEADBEEFu
#define H7_MG_POISON_BYTE   0xA5u

/* h7_mg_check_redzone() result bits (0 = both redzones intact). */
#define H7_MG_UNDERFLOW (1u << 0) /* leading redzone was overwritten */
#define H7_MG_OVERFLOW  (1u << 1) /* trailing redzone was overwritten */

/* Quarantine cap: at most 1.0 MB of freed payload bytes are held back
 * from reuse, and the metadata ring allocated from dbg_arena is at most
 * 1.0 MB. h7_mg_init() clamps its argument to this cap. */
#define H7_MG_QUARANTINE_MAX_BYTES (1u * 1024u * 1024u)

/* Watch-region table capacity; a watch id is a slot 0..15 and bit
 * (1u << id) of the h7_mg_watch_check_all() result. */
#define H7_MG_WATCH_MAX 16u

#ifdef H7_DBG_MEMGUARD

/* One quarantined block: the freed pointer (as a 32-bit console address)
 * and its payload length in bytes. */
struct h7_mg_quarantine_entry {
    uint32_t ptr;   /* 0x00 freed block address */
    uint32_t bytes; /* 0x04 payload length */
};

_Static_assert(sizeof(struct h7_mg_quarantine_entry) == 8,
               "h7_mg_quarantine_entry must be 8 B");
_Static_assert(H7_MG_QUARANTINE_MAX_BYTES == 1u * 1024u * 1024u,
               "quarantine cap must be 1 MB");
_Static_assert(H7_MG_WATCH_MAX == 16u, "watch table must hold 16 regions");

/* Quarantine state, exposed for xbx readout after a lock: the oldest
 * retained entry is g_h7_mg_quarantine[g_h7_mg_q_head], followed by
 * g_h7_mg_q_count - 1 entries wrapping modulo g_h7_mg_q_entries. */
extern struct h7_mg_quarantine_entry *g_h7_mg_quarantine;
extern uint32_t g_h7_mg_q_entries;    /* ring capacity, 0 if uninit */
extern uint32_t g_h7_mg_q_head;       /* ring index of the oldest entry */
extern uint32_t g_h7_mg_q_count;      /* entries currently retained */
extern uint32_t g_h7_mg_q_held_bytes; /* payload bytes currently held */
extern uint32_t g_h7_mg_q_evicted;    /* monotonic FIFO eviction count */

/* Allocate the quarantine ring from dbg_arena (H7_DBG_PROBE_MEMGUARD).
 * quarantine_bytes is clamped to H7_MG_QUARANTINE_MAX_BYTES and is both
 * the held-payload byte budget and the ring size budget: the ring holds
 * the largest power-of-two entry count that fits it. Returns 0 on
 * success, -1 on refusal: quarantine_bytes smaller than one entry, arena
 * not initialized / allocation failure (fail-closed: no ring, pushes are
 * refused), or a ring already initialized. A failed init may be retried;
 * a successful one may not be repeated. Call before h7_dbg_arena_seal().
 * Redzones, poison, and watch regions need no init. */
int h7_mg_init(uint32_t quarantine_bytes);

/* Stamp the 16-byte leading (buf - 16 .. buf - 1) and trailing
 * (buf + payload_bytes .. buf + payload_bytes + 15) redzones around a
 * payload with the H7_MG_GUARD_WORD pattern. No-op if buf is null. */
void h7_mg_stamp_redzone(void *buf, uint32_t payload_bytes);
/* Verify both redzones. Returns 0 if intact, else H7_MG_UNDERFLOW and/or
 * H7_MG_OVERFLOW for the side(s) overwritten; a null buf fails closed
 * with both bits set. */
int h7_mg_check_redzone(const void *buf, uint32_t payload_bytes);
/* Fill bytes at buf with H7_MG_POISON_BYTE so use-after-free reads see a
 * recognizable pattern. No-op if buf is null or bytes is 0. */
void h7_mg_poison(void *buf, uint32_t bytes);

/* Hold a freed block in the quarantine FIFO instead of returning it to
 * the allocator, so a dangling write lands in poisoned memory that is
 * not yet reused. When the ring or the held-byte budget is full, the
 * oldest entries are evicted (counted in g_h7_mg_q_evicted) to make
 * room. Returns 0 on success, -1 on refusal: not initialized, ptr is 0,
 * bytes is 0, or bytes exceeds the whole held-byte budget. The caller
 * poisons the block (h7_mg_poison) before pushing; this only records
 * the metadata. */
int h7_mg_quarantine_push(uint32_t ptr, uint32_t bytes);
/* Remove the oldest quarantined block, oldest first, storing its address
 * in *out_ptr (the caller may then really free / reuse it). Returns 0 on
 * success, -1 if the quarantine is empty or out_ptr is null (out_ptr is
 * left untouched on refusal). */
int h7_mg_quarantine_pop(uint32_t *out_ptr);

/* Register (or re-baseline) watch slot id (0..H7_MG_WATCH_MAX - 1) over
 * the static region addr[0..bytes), recording its IEEE CRC-32. Returns 0
 * on success, -1 on refusal: id out of range, addr null, or bytes 0. */
int h7_mg_watch_add(uint32_t id, const void *addr, uint32_t bytes);
/* Recompute every registered region's CRC-32 and return the bitmask of
 * corrupted watch ids (bit 1u << id); 0 means all regions intact. */
uint32_t h7_mg_watch_check_all(void);

#else /* !H7_DBG_MEMGUARD: zero-cost in release, playtest, baseline dev */

#define h7_mg_init(quarantine_bytes)          (0)
#define h7_mg_stamp_redzone(buf, bytes)       ((void)0)
#define h7_mg_check_redzone(buf, bytes)       (0)
#define h7_mg_poison(buf, bytes)              ((void)0)
#define h7_mg_quarantine_push(ptr, bytes)     (0)
#define h7_mg_quarantine_pop(out_ptr)         (-1)
#define h7_mg_watch_add(id, addr, bytes)      (0)
#define h7_mg_watch_check_all()               (0u)

#endif /* H7_DBG_MEMGUARD */
#endif /* H7_DBG_MEMGUARD_H */
