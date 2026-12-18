/* dbg_nv2a.c - opt-in Tier-2 NV2A kick history + stall snapshot
 * (#1022 T2-3). Compiles to 0 bytes unless H7_DBG_NV2A is defined
 * with TELEM. */
#include "dbg_nv2a.h"

#ifdef H7_DBG_NV2A
#include "dbg_arena.h"

static struct h7_nv2a_kick *g_nv2a_ring;
static uint32_t g_nv2a_cap;   /* capacity in records */
static uint32_t g_nv2a_head;  /* next write index */
static uint32_t g_nv2a_count; /* records held, <= g_nv2a_cap */

int h7_nv2a_init(uint32_t ring_bytes)
{
    uint32_t bytes;
    void *p;

    if (g_nv2a_ring || ring_bytes == 0)
        return -1;
    if (ring_bytes > H7_NV2A_RING_MAX)
        ring_bytes = H7_NV2A_RING_MAX;
    bytes = ring_bytes - (ring_bytes % (uint32_t)sizeof(struct h7_nv2a_kick));
    if (bytes == 0)
        return -1;
    p = h7_dbg_arena_alloc(H7_DBG_PROBE_NV2A, bytes, H7_DBG_ALIGN_DEFAULT);
    if (!p)
        return -1;
    g_nv2a_ring = (struct h7_nv2a_kick *)p;
    g_nv2a_cap = bytes / (uint32_t)sizeof(struct h7_nv2a_kick);
    g_nv2a_head = 0;
    g_nv2a_count = 0;
    return 0;
}

int h7_nv2a_log_kick(uint32_t ms, uint32_t put, uint32_t get,
                     uint32_t fence_id, uint32_t state_tag, uint32_t flags)
{
    struct h7_nv2a_kick *k;
    if (!g_nv2a_ring)
        return -1;
    k = &g_nv2a_ring[g_nv2a_head];
    k->ms = ms;
    k->put = put;
    k->get = get;
    k->fence_id = fence_id;
    k->state_tag = state_tag;
    k->flags = flags;
    g_nv2a_head++;
    if (g_nv2a_head >= g_nv2a_cap)
        g_nv2a_head = 0;
    if (g_nv2a_count < g_nv2a_cap)
        g_nv2a_count++;
    return 0;
}

uint32_t h7_nv2a_count(void)
{
    return g_nv2a_count;
}

uint32_t h7_nv2a_capacity(void)
{
    return g_nv2a_cap;
}

int h7_nv2a_get(uint32_t idx, struct h7_nv2a_kick *out)
{
    uint32_t start;
    if (!out || idx >= g_nv2a_count)
        return -1;
    /* Oldest held record: head-count (mod cap); head==count pre-wrap. */
    start = (g_nv2a_head + g_nv2a_cap - g_nv2a_count) % g_nv2a_cap;
    *out = g_nv2a_ring[(start + idx) % g_nv2a_cap];
    return 0;
}

uint32_t h7_nv2a_snap_crc32(const struct h7_nv2a_snap *s)
{
    const uint8_t *p = (const uint8_t *)s;
    uint32_t crc = 0xFFFFFFFFu, i;
    int bit;
    if (!s)
        return 0;
    for (i = 0; i < (uint32_t)offsetof(struct h7_nv2a_snap, crc32); i++) {
        crc ^= p[i];
        for (bit = 0; bit < 8; bit++)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return crc ^ 0xFFFFFFFFu;
}

int h7_nv2a_capture_snap(struct h7_nv2a_snap *out, uint32_t ms,
                         uint32_t pmc_intr0, uint32_t pfifo_intr0,
                         uint32_t pfifo_put, uint32_t pfifo_get,
                         uint32_t pgraph_status, uint32_t pgraph_intr,
                         uint32_t pfb_cfg0, uint32_t pcrtc_start,
                         uint32_t last_fence)
{
    if (!out)
        return -1;
    out->ms = ms;
    out->pmc_intr0 = pmc_intr0;
    out->pfifo_intr0 = pfifo_intr0;
    out->pfifo_put = pfifo_put;
    out->pfifo_get = pfifo_get;
    out->pgraph_status = pgraph_status;
    out->pgraph_intr = pgraph_intr;
    out->pfb_cfg0 = pfb_cfg0;
    out->pcrtc_start = pcrtc_start;
    out->stalled = (pfifo_put != pfifo_get || pgraph_status != 0) ? 1u : 0u;
    out->last_fence = last_fence;
    out->crc32 = h7_nv2a_snap_crc32(out);
    return 0;
}

#endif /* H7_DBG_NV2A */
