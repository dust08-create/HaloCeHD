/* dbg_memguard.c - opt-in Tier-2 memory guard probe (#1025 T2-6).
 * Compiles to 0 bytes unless H7_DBG_MEMGUARD is defined with TELEM. */
#include "dbg_memguard.h"

#ifdef H7_DBG_MEMGUARD

struct h7_mg_quarantine_entry *g_h7_mg_quarantine;
uint32_t g_h7_mg_q_entries;
uint32_t g_h7_mg_q_head;
uint32_t g_h7_mg_q_count;
uint32_t g_h7_mg_q_held_bytes;
uint32_t g_h7_mg_q_evicted;
static uint32_t g_h7_mg_q_budget; /* held-payload byte budget */

struct h7_mg_watch {
    const uint8_t *addr;
    uint32_t bytes;
    uint32_t crc32;
    uint32_t used;
};
static struct h7_mg_watch g_h7_mg_watch[H7_MG_WATCH_MAX];

/* IEEE 802.3 CRC-32, same bitwise form as dbg_arena.c. */
static uint32_t h7_mg_crc32(const uint8_t *p, uint32_t bytes)
{
    uint32_t crc = 0xFFFFFFFFu, i;
    int bit;
    for (i = 0; i < bytes; i++) {
        crc ^= p[i];
        for (bit = 0; bit < 8; bit++)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return crc ^ 0xFFFFFFFFu;
}

int h7_mg_init(uint32_t quarantine_bytes)
{
    uint32_t entries, ring_bytes;
    struct h7_mg_quarantine_entry *ring;

    if (g_h7_mg_quarantine)
        return -1; /* already initialized: never allocate a second ring */
    if (quarantine_bytes > H7_MG_QUARANTINE_MAX_BYTES)
        quarantine_bytes = H7_MG_QUARANTINE_MAX_BYTES;
    /* Largest power-of-two entry count whose ring fits the budget, so
     * both the metadata ring and the held payload stay within the cap. */
    entries = quarantine_bytes / (uint32_t)sizeof(struct h7_mg_quarantine_entry);
    if (entries == 0)
        return -1;
    entries |= entries >> 1;
    entries |= entries >> 2;
    entries |= entries >> 4;
    entries |= entries >> 8;
    entries |= entries >> 16;
    entries = (entries >> 1) + 1u;
    ring_bytes = entries * (uint32_t)sizeof(struct h7_mg_quarantine_entry);

    ring = (struct h7_mg_quarantine_entry *)h7_dbg_arena_alloc(
        H7_DBG_PROBE_MEMGUARD, ring_bytes, H7_DBG_ALIGN_DEFAULT);
    if (!ring)
        return -1; /* fail-closed: stay uninitialized, pushes refused */

    g_h7_mg_quarantine = ring;
    g_h7_mg_q_entries = entries;
    g_h7_mg_q_head = 0;
    g_h7_mg_q_count = 0;
    g_h7_mg_q_held_bytes = 0;
    g_h7_mg_q_evicted = 0;
    g_h7_mg_q_budget = quarantine_bytes;
    return 0;
}

/* Guard pattern byte at redzone offset i: little-endian H7_MG_GUARD_WORD
 * repeated, written byte-wise so an unaligned payload is safe. */
static uint8_t h7_mg_guard_byte(uint32_t i)
{
    return (uint8_t)(H7_MG_GUARD_WORD >> (8u * (i & 3u)));
}

static void h7_mg_stamp_side(uint8_t *side)
{
    uint32_t i;
    for (i = 0; i < H7_MG_REDZONE_BYTES; i++)
        side[i] = h7_mg_guard_byte(i);
}

static int h7_mg_check_side(const uint8_t *side)
{
    uint32_t i;
    for (i = 0; i < H7_MG_REDZONE_BYTES; i++) {
        if (side[i] != h7_mg_guard_byte(i))
            return 1;
    }
    return 0;
}

void h7_mg_stamp_redzone(void *buf, uint32_t payload_bytes)
{
    uint8_t *p = (uint8_t *)buf;
    if (!p)
        return;
    h7_mg_stamp_side(p - H7_MG_REDZONE_BYTES);
    h7_mg_stamp_side(p + payload_bytes);
}

int h7_mg_check_redzone(const void *buf, uint32_t payload_bytes)
{
    const uint8_t *p = (const uint8_t *)buf;
    int rc = 0;
    if (!p)
        return (int)(H7_MG_UNDERFLOW | H7_MG_OVERFLOW);
    if (h7_mg_check_side(p - H7_MG_REDZONE_BYTES))
        rc |= (int)H7_MG_UNDERFLOW;
    if (h7_mg_check_side(p + payload_bytes))
        rc |= (int)H7_MG_OVERFLOW;
    return rc;
}

void h7_mg_poison(void *buf, uint32_t bytes)
{
    uint8_t *p = (uint8_t *)buf;
    uint32_t i;
    if (!p)
        return;
    for (i = 0; i < bytes; i++)
        p[i] = (uint8_t)H7_MG_POISON_BYTE;
}

int h7_mg_quarantine_push(uint32_t ptr, uint32_t bytes)
{
    uint32_t tail;
    if (!g_h7_mg_quarantine || ptr == 0 || bytes == 0 ||
        bytes > g_h7_mg_q_budget)
        return -1;
    /* FIFO eviction: drop oldest entries until the new block fits both
     * the ring and the held-byte budget. bytes <= budget and entries >= 1
     * guarantee this terminates with room. */
    while (g_h7_mg_q_count >= g_h7_mg_q_entries ||
           bytes > g_h7_mg_q_budget - g_h7_mg_q_held_bytes) {
        struct h7_mg_quarantine_entry *old =
            &g_h7_mg_quarantine[g_h7_mg_q_head];
        g_h7_mg_q_held_bytes -= old->bytes;
        g_h7_mg_q_head = (g_h7_mg_q_head + 1u) & (g_h7_mg_q_entries - 1u);
        g_h7_mg_q_count--;
        g_h7_mg_q_evicted++;
    }
    tail = (g_h7_mg_q_head + g_h7_mg_q_count) & (g_h7_mg_q_entries - 1u);
    g_h7_mg_quarantine[tail].ptr = ptr;
    g_h7_mg_quarantine[tail].bytes = bytes;
    g_h7_mg_q_count++;
    g_h7_mg_q_held_bytes += bytes;
    return 0;
}

int h7_mg_quarantine_pop(uint32_t *out_ptr)
{
    struct h7_mg_quarantine_entry *old;
    if (!out_ptr || !g_h7_mg_quarantine || g_h7_mg_q_count == 0)
        return -1;
    old = &g_h7_mg_quarantine[g_h7_mg_q_head];
    *out_ptr = old->ptr;
    g_h7_mg_q_held_bytes -= old->bytes;
    g_h7_mg_q_head = (g_h7_mg_q_head + 1u) & (g_h7_mg_q_entries - 1u);
    g_h7_mg_q_count--;
    return 0;
}

int h7_mg_watch_add(uint32_t id, const void *addr, uint32_t bytes)
{
    if (id >= H7_MG_WATCH_MAX || !addr || bytes == 0)
        return -1;
    g_h7_mg_watch[id].addr = (const uint8_t *)addr;
    g_h7_mg_watch[id].bytes = bytes;
    g_h7_mg_watch[id].crc32 = h7_mg_crc32((const uint8_t *)addr, bytes);
    g_h7_mg_watch[id].used = 1u;
    return 0;
}

uint32_t h7_mg_watch_check_all(void)
{
    uint32_t bad = 0, id;
    for (id = 0; id < H7_MG_WATCH_MAX; id++) {
        if (!g_h7_mg_watch[id].used)
            continue;
        if (h7_mg_crc32(g_h7_mg_watch[id].addr, g_h7_mg_watch[id].bytes) !=
            g_h7_mg_watch[id].crc32)
            bad |= 1u << id;
    }
    return bad;
}

#endif /* H7_DBG_MEMGUARD */
