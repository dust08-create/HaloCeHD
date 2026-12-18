/* dbg_flight.h - opt-in Tier-2 high-rate flight recorder ring (#1021 T2-2).
 *
 * Fail-closed: defining H7_DBG_FLIGHT without TELEM is a compile error.
 * When H7_DBG_FLIGHT is not defined (release, playtest, and baseline dev),
 * every H7_FLIGHT_* macro collapses to ((void)0) / (0): 0 bytes, 0 cycles,
 * and macro arguments are not evaluated.
 *
 * When enabled, this header is standalone: it takes its fixed-width types
 * from <stdint.h> (via dbg_arena.h) and needs no includer typedefs. The
 * ring itself is allocated from the dbg_arena reserve (H7_DBG_PROBE_FLIGHT)
 * by h7_flight_init(); definitions live in src/dev/dbg_flight.c. */
#if defined(H7_DBG_FLIGHT) && !defined(TELEM)
#error "Tier-2 debug probes are dev-only (TELEM required)"
#endif

#ifndef H7_DBG_FLIGHT_H
#define H7_DBG_FLIGHT_H

#include "dbg_arena.h"

#ifdef H7_DBG_FLIGHT

/* Ring capacity cap: up to 4.0 MB of the dbg_arena reserve. */
#define H7_FLIGHT_MAX_BYTES (4u * 1024u * 1024u)

/* Event categories: single bits, tested against g_h7_flight_mask.
 * The mask is a plain global so xbx can poke it at runtime to narrow
 * (or widen) what gets recorded without a rebuild. */
#define H7_FLIGHT_CAT_FRAME (1u << 0)
#define H7_FLIGHT_CAT_PHASE (1u << 1)
#define H7_FLIGHT_CAT_AI    (1u << 2)
#define H7_FLIGHT_CAT_OCC   (1u << 3)
#define H7_FLIGHT_CAT_D3D   (1u << 4)
#define H7_FLIGHT_CAT_AUDIO (1u << 5)
#define H7_FLIGHT_CAT_WAIT  (1u << 6)
#define H7_FLIGHT_CAT_ALL   0xFFFFFFFFu

/* One flight event, exactly 16 bytes. tsc_lo is supplied by the caller
 * (low 32 bits of the timestamp counter) so logging stays a plain O(1)
 * store with no rdtsc dependency in this TU. */
struct h7_flight_ev {
    uint32_t tsc_lo; /* 0x00 caller-supplied timestamp, low 32 bits */
    uint16_t cat;    /* 0x04 H7_FLIGHT_CAT_* bit */
    uint16_t ev_id;  /* 0x06 category-local event id */
    uint32_t arg0;   /* 0x08 */
    uint32_t arg1;   /* 0x0C */
};

_Static_assert(sizeof(struct h7_flight_ev) == 16, "h7_flight_ev must be 16 B");
_Static_assert(offsetof(struct h7_flight_ev, cat) == 0x04, "cat offset");
_Static_assert(offsetof(struct h7_flight_ev, ev_id) == 0x06, "ev_id offset");
_Static_assert(offsetof(struct h7_flight_ev, arg0) == 0x08, "arg0 offset");
_Static_assert(offsetof(struct h7_flight_ev, arg1) == 0x0C, "arg1 offset");
_Static_assert(H7_FLIGHT_MAX_BYTES == 4u * 1024u * 1024u, "flight cap must be 4 MB");

/* Runtime category filter (default H7_FLIGHT_CAT_ALL); poke via xbx. */
extern uint32_t g_h7_flight_mask;
/* Ring state, exposed for xbx readout of a frozen ring after a lock:
 * g_h7_flight_ring[g_h7_flight_written & (g_h7_flight_entries - 1)] is
 * the next slot to be written; the oldest retained event is
 * min(g_h7_flight_written, g_h7_flight_entries) events back from it. */
extern struct h7_flight_ev *g_h7_flight_ring;
extern uint32_t g_h7_flight_entries; /* power-of-two capacity, 0 if uninit */
extern uint32_t g_h7_flight_written; /* monotonic total events recorded */
extern uint32_t g_h7_flight_frozen;  /* nonzero after h7_flight_freeze() */

/* Allocate the ring from dbg_arena (H7_DBG_PROBE_FLIGHT). ring_bytes is
 * clamped to H7_FLIGHT_MAX_BYTES and rounded down to a power-of-two entry
 * count. Returns 0 on success, -1 on refusal: ring_bytes smaller than one
 * entry, arena not initialized / allocation failure (fail-closed: no ring,
 * logging stays a no-op), or a ring already initialized. A failed init may
 * be retried; a successful one may not be repeated. Call before
 * h7_dbg_arena_seal(). */
int h7_flight_init(uint32_t ring_bytes);
/* Lock-free O(1) ring write, single-writer. Skips (records nothing) when
 * uninitialized, frozen, or (cat & g_h7_flight_mask) == 0, so cat must be
 * a nonzero H7_FLIGHT_CAT_* bit. Oldest events are overwritten on wrap. */
void h7_flight_log(uint16_t cat, uint16_t ev_id, uint32_t arg0, uint32_t arg1,
                   uint32_t tsc_lo);
/* Stop recording (idempotent); the ring keeps its last events for readout. */
void h7_flight_freeze(void);
/* Copy retained events to out, oldest-to-newest, returning how many were
 * copied. If max_out is smaller than the retained count, the most recent
 * max_out events are copied (still oldest-to-newest). Returns 0 when
 * uninitialized or out/max_out is empty. Freeze first for a consistent
 * copy while another context may be logging. */
uint32_t h7_flight_snapshot(struct h7_flight_ev *out, uint32_t max_out);

#define H7_FLIGHT_INIT(ring_bytes)              h7_flight_init((ring_bytes))
#define H7_FLIGHT_LOG(cat, ev, a0, a1, tsc)     h7_flight_log((cat), (ev), (a0), (a1), (tsc))
#define H7_FLIGHT_FREEZE()                      h7_flight_freeze()
#define H7_FLIGHT_SNAPSHOT(out, max_out)        h7_flight_snapshot((out), (max_out))

#else /* !H7_DBG_FLIGHT: zero-cost in release, playtest, and baseline dev */

#define H7_FLIGHT_INIT(ring_bytes)              (0)
#define H7_FLIGHT_LOG(cat, ev, a0, a1, tsc)     ((void)0)
#define H7_FLIGHT_FREEZE()                      ((void)0)
#define H7_FLIGHT_SNAPSHOT(out, max_out)        (0)

#endif /* H7_DBG_FLIGHT */
#endif /* H7_DBG_FLIGHT_H */
