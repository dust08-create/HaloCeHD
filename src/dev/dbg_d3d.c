/* dbg_d3d.c - opt-in Tier-2 D3D/surface leak + double-free tracker
 * (#1024 T2-5). Compiles to 0 bytes unless H7_DBG_D3D is defined
 * with TELEM (the header enforces the TELEM half). */
#include "dbg_d3d.h"

#ifdef H7_DBG_D3D
#include "dbg_arena.h"

static struct h7_d3d_slot *g_slots;
static uint32_t g_slot_count; /* power of two when initialized */
static uint32_t g_live_count;
static uint32_t g_live_bytes;
static uint32_t g_peak_bytes;
static uint32_t g_double_frees;
static uint32_t g_unknown_frees;
static uint32_t g_table_full_drops;
static uint32_t g_duplicate_allocs;

/* D3D pointers are aligned, so low bits carry little entropy; mix
 * the whole word before masking to a slot index. */
static uint32_t h7_d3d_hash(uint32_t ptr)
{
    uint32_t h = ptr;
    h ^= h >> 16;
    h *= 0x7feb352du;
    h ^= h >> 15;
    return h;
}

int h7_d3d_init(uint32_t table_bytes)
{
    uint32_t slots = 1u, i;
    struct h7_d3d_slot *table;

    if (g_slots)
        return -1; /* already initialized; table is write-once */
    if (table_bytes > H7_D3D_TABLE_MAX)
        table_bytes = H7_D3D_TABLE_MAX;
    if (table_bytes < (uint32_t)sizeof(struct h7_d3d_slot))
        return -1;
    while (slots * 2u <= table_bytes / (uint32_t)sizeof(struct h7_d3d_slot))
        slots *= 2u;

    table = (struct h7_d3d_slot *)h7_dbg_arena_alloc(
        H7_DBG_PROBE_D3D, slots * (uint32_t)sizeof(struct h7_d3d_slot), 16u);
    if (!table)
        return -1;
    for (i = 0; i < slots * (uint32_t)sizeof(struct h7_d3d_slot); i++)
        ((uint8_t *)table)[i] = 0; /* arena memory is not zeroed */

    g_slots = table;
    g_slot_count = slots;
    g_live_count = 0;
    g_live_bytes = 0;
    g_peak_bytes = 0;
    g_double_frees = 0;
    g_unknown_frees = 0;
    g_table_full_drops = 0;
    g_duplicate_allocs = 0;
    return 0;
}

int h7_d3d_track_alloc(uint32_t ptr, uint32_t site_id, uint16_t tag,
                       uint32_t bytes, uint16_t epoch)
{
    uint32_t mask, idx, probe, first_tomb = 0;
    int have_tomb = 0;
    struct h7_d3d_slot *s;

    if (!g_slots || ptr == 0)
        return H7_D3D_ERR;
    mask = g_slot_count - 1u;
    idx = h7_d3d_hash(ptr) & mask;

    /* Scan the whole probe chain before reusing a tombstone, so a
     * duplicate hiding behind one is still detected. The scan is
     * bounded by slot_count, so a table with no EMPTY slot (all
     * live/tombstone) still terminates. */
    for (probe = 0; probe < g_slot_count; probe++) {
        s = &g_slots[(idx + probe) & mask];
        if (s->state == H7_D3D_LIVE && s->ptr == ptr) {
            if (s->refcnt < 0xFFFFFFFFu)
                s->refcnt++;
            g_duplicate_allocs++;
            return H7_D3D_DUPLICATE;
        }
        if (s->state == H7_D3D_TOMBSTONE && !have_tomb) {
            first_tomb = (idx + probe) & mask;
            have_tomb = 1;
        }
        if (s->state == H7_D3D_EMPTY)
            break;
    }
    if (probe == g_slot_count && !have_tomb) {
        g_table_full_drops++;
        return H7_D3D_TABLE_FULL;
    }

    s = &g_slots[have_tomb ? first_tomb : ((idx + probe) & mask)];
    s->ptr = ptr;
    s->site_id = site_id;
    s->bytes = bytes;
    s->tag = tag;
    s->epoch = epoch;
    s->refcnt = 1u;
    s->state = H7_D3D_LIVE;

    g_live_count++;
    if (bytes > 0xFFFFFFFFu - g_live_bytes)
        g_live_bytes = 0xFFFFFFFFu; /* saturate, never wrap */
    else
        g_live_bytes += bytes;
    if (g_live_bytes > g_peak_bytes)
        g_peak_bytes = g_live_bytes;
    return H7_D3D_OK;
}

int h7_d3d_track_free(uint32_t ptr)
{
    uint32_t mask, idx, probe;
    int saw_tomb = 0;
    struct h7_d3d_slot *s;

    if (!g_slots || ptr == 0)
        return H7_D3D_ERR;
    mask = g_slot_count - 1u;
    idx = h7_d3d_hash(ptr) & mask;

    for (probe = 0; probe < g_slot_count; probe++) {
        s = &g_slots[(idx + probe) & mask];
        if (s->state == H7_D3D_EMPTY)
            break; /* end of chain: never tracked */
        if (s->ptr != ptr)
            continue;
        if (s->state == H7_D3D_TOMBSTONE) {
            /* Remember it, but keep scanning: a live slot for the
             * same ptr later in the chain wins over the tombstone
             * left by its previous life. */
            saw_tomb = 1;
            continue;
        }
        /* Live slot: drop one reference. */
        if (s->refcnt > 1u) {
            s->refcnt--;
            return H7_D3D_OK;
        }
        s->refcnt = 0;
        s->state = H7_D3D_TOMBSTONE; /* ptr/site/bytes kept */
        g_live_count--;
        if (s->bytes >= g_live_bytes)
            g_live_bytes = 0;
        else
            g_live_bytes -= s->bytes;
        return H7_D3D_OK;
    }
    if (saw_tomb) {
        g_double_frees++;
        return H7_D3D_DOUBLE_FREE;
    }
    g_unknown_frees++;
    return H7_D3D_UNKNOWN_FREE;
}

int h7_d3d_stats(struct h7_d3d_summary *out)
{
    uint32_t i;
    if (!out)
        return -1;
    if (!g_slots) {
        for (i = 0; i < (uint32_t)sizeof(*out); i++)
            ((uint8_t *)out)[i] = 0;
        return -1;
    }
    out->live_count = g_live_count;
    out->live_bytes = g_live_bytes;
    out->peak_bytes = g_peak_bytes;
    out->double_free_count = g_double_frees;
    out->unknown_free_count = g_unknown_frees;
    out->table_full_drops = g_table_full_drops;
    out->duplicate_allocs = g_duplicate_allocs;
    out->slot_count = g_slot_count;
    return 0;
}

#endif /* H7_DBG_D3D */
