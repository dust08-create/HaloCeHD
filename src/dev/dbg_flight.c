/* dbg_flight.c - opt-in Tier-2 flight recorder ring (#1021 T2-2).
 * Compiles to 0 bytes unless H7_DBG_FLIGHT is defined with TELEM. */
#include "dbg_flight.h"

#ifdef H7_DBG_FLIGHT

uint32_t g_h7_flight_mask = H7_FLIGHT_CAT_ALL;
struct h7_flight_ev *g_h7_flight_ring;
uint32_t g_h7_flight_entries;
uint32_t g_h7_flight_written;
uint32_t g_h7_flight_frozen;

int h7_flight_init(uint32_t ring_bytes)
{
    uint32_t entries, bytes;
    struct h7_flight_ev *ring;

    if (g_h7_flight_ring)
        return -1; /* already initialized: never allocate a second ring */
    if (ring_bytes > H7_FLIGHT_MAX_BYTES)
        ring_bytes = H7_FLIGHT_MAX_BYTES;
    /* Largest power-of-two entry count that fits ring_bytes. */
    entries = ring_bytes / (uint32_t)sizeof(struct h7_flight_ev);
    if (entries == 0)
        return -1;
    entries |= entries >> 1;
    entries |= entries >> 2;
    entries |= entries >> 4;
    entries |= entries >> 8;
    entries |= entries >> 16;
    entries = (entries >> 1) + 1u;
    bytes = entries * (uint32_t)sizeof(struct h7_flight_ev);

    ring = (struct h7_flight_ev *)h7_dbg_arena_alloc(
        H7_DBG_PROBE_FLIGHT, bytes, H7_DBG_ALIGN_DEFAULT);
    if (!ring)
        return -1; /* fail-closed: stay uninitialized, logging is a no-op */

    g_h7_flight_ring = ring;
    g_h7_flight_entries = entries;
    g_h7_flight_written = 0;
    g_h7_flight_frozen = 0;
    /* g_h7_flight_mask is left as-is so a mask poked before init sticks. */
    return 0;
}

void h7_flight_log(uint16_t cat, uint16_t ev_id, uint32_t arg0, uint32_t arg1,
                   uint32_t tsc_lo)
{
    struct h7_flight_ev *ev;
    uint32_t written;

    if (!g_h7_flight_ring || g_h7_flight_frozen)
        return;
    if (((uint32_t)cat & g_h7_flight_mask) == 0)
        return;
    written = g_h7_flight_written;
    ev = &g_h7_flight_ring[written & (g_h7_flight_entries - 1u)];
    ev->tsc_lo = tsc_lo;
    ev->cat = cat;
    ev->ev_id = ev_id;
    ev->arg0 = arg0;
    ev->arg1 = arg1;
    /* Publish the slot before advancing the count, so a snapshot or an
     * xbx readout that observes the new count sees the whole event. */
    __asm__ volatile("" ::: "memory");
    g_h7_flight_written = written + 1u;
}

void h7_flight_freeze(void)
{
    g_h7_flight_frozen = 1u;
}

uint32_t h7_flight_snapshot(struct h7_flight_ev *out, uint32_t max_out)
{
    uint32_t written, count, start, i;

    if (!g_h7_flight_ring || !out || max_out == 0)
        return 0;
    written = g_h7_flight_written;
    count = written < g_h7_flight_entries ? written : g_h7_flight_entries;
    if (count > max_out)
        count = max_out; /* keep the most recent max_out events */
    /* Index of the oldest copied event; unsigned wrap is exact because
     * the entry count is a power of two dividing 2^32. */
    start = (written - count) & (g_h7_flight_entries - 1u);
    for (i = 0; i < count; i++)
        out[i] = g_h7_flight_ring[(start + i) & (g_h7_flight_entries - 1u)];
    return count;
}

#endif /* H7_DBG_FLIGHT */
