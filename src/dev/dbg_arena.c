/* dbg_arena.c - opt-in Tier-2 debug RAM reserve (#1020 T2-1a).
 * Compiles to 0 bytes unless an H7_DBG_* probe is defined with TELEM. */
#include "dbg_arena.h"

#ifdef H7_DBG_ANY

struct h7_dbg_arena_hdr *g_h7_dbg_arena;
static u8 *g_h7_dbg_base;
static u32 g_h7_dbg_cap;
static u32 g_h7_dbg_cursor;

u32 h7_dbg_arena_crc32(const struct h7_dbg_arena_hdr *h)
{
    const u8 *p = (const u8 *)h;
    u32 crc = 0xFFFFFFFFu, i;
    int bit;
    if (!h)
        return 0;
    for (i = 0x00Cu; i < (u32)sizeof(struct h7_dbg_arena_hdr); i++) {
        crc ^= p[i];
        for (bit = 0; bit < 8; bit++)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return crc ^ 0xFFFFFFFFu;
}

int h7_dbg_arena_init(void *base, u32 capacity, u32 probe_mask, const char *build_tag)
{
    u32 hdr_aligned = ((u32)sizeof(struct h7_dbg_arena_hdr) + (H7_DBG_ALIGN_DEFAULT - 1u)) & ~(H7_DBG_ALIGN_DEFAULT - 1u);
    u8 *b = (u8 *)base;
    u32 i;

    g_h7_dbg_arena = 0;
    g_h7_dbg_base = 0;
    g_h7_dbg_cap = 0;
    g_h7_dbg_cursor = 0;

    if (!base || capacity < hdr_aligned || capacity > H7_DBG_RESERVE_MAX)
        return -1;

    for (i = 0; i < (u32)sizeof(struct h7_dbg_arena_hdr); i++)
        b[i] = 0;

    g_h7_dbg_arena = (struct h7_dbg_arena_hdr *)base;
    g_h7_dbg_base = b;
    g_h7_dbg_cap = capacity;
    g_h7_dbg_cursor = hdr_aligned;

    g_h7_dbg_arena->version = H7_DBG_ARENA_VERSION;
    g_h7_dbg_arena->region_count = 0;
    g_h7_dbg_arena->probe_mask = probe_mask;
    g_h7_dbg_arena->total_bytes = capacity;
    g_h7_dbg_arena->used_bytes = hdr_aligned;
    if (build_tag) {
        for (i = 0; i < 15u && build_tag[i] != '\0'; i++)
            g_h7_dbg_arena->build_tag[i] = build_tag[i];
    }
    return 0;
}

void *h7_dbg_arena_alloc(u32 region_id, u32 size, u32 align)
{
    u32 rem, pad, off, idx;
    if (!g_h7_dbg_arena || !g_h7_dbg_base || size == 0)
        return 0;
    if (g_h7_dbg_arena->region_count >= H7_DBG_REGION_MAX)
        return 0;
    if (align == 0)
        align = H7_DBG_ALIGN_DEFAULT;
    if ((align & (align - 1u)) != 0)
        return 0;
    rem = g_h7_dbg_cursor & (align - 1u);
    pad = rem ? (align - rem) : 0u;
    if (pad > g_h7_dbg_cap - g_h7_dbg_cursor)
        return 0;
    off = g_h7_dbg_cursor + pad;
    if (size > g_h7_dbg_cap - off)
        return 0;

    idx = g_h7_dbg_arena->region_count;
    g_h7_dbg_arena->regions[idx].id = region_id;
    g_h7_dbg_arena->regions[idx].offset = off;
    g_h7_dbg_arena->regions[idx].size = size;
    g_h7_dbg_arena->regions[idx].flags = 0;
    g_h7_dbg_arena->region_count = (u16)(idx + 1u);
    g_h7_dbg_cursor = off + size;
    g_h7_dbg_arena->used_bytes = g_h7_dbg_cursor;
    return g_h7_dbg_base + off;
}

void h7_dbg_arena_seal(void)
{
    if (!g_h7_dbg_arena)
        return;
    g_h7_dbg_arena->magic = 0;
    __asm__ volatile("" ::: "memory");
    g_h7_dbg_arena->version = H7_DBG_ARENA_VERSION;
    g_h7_dbg_arena->used_bytes = g_h7_dbg_cursor;
    g_h7_dbg_arena->crc32 = h7_dbg_arena_crc32(g_h7_dbg_arena);
    __asm__ volatile("" ::: "memory");
    g_h7_dbg_arena->magic = H7_DBG_ARENA_MAGIC;
}

#endif /* H7_DBG_ANY */
