/* dbg_arena.h - opt-in Tier-2 debug RAM reserve (#1020 T2-1a).
 *
 * Fail-closed: defining any H7_DBG_* probe without TELEM is a compile error.
 * When no H7_DBG_* probe is defined (release, playtest, and baseline dev),
 * every macro collapses to a no-op: 0 bytes, 0 cycles.
 *
 * When enabled, this header is standalone: it takes its fixed-width types
 * from <stdint.h> and needs no includer typedefs. Definitions live in
 * src/dev/dbg_arena.c. */
#if defined(H7_DBG_ARENA) || defined(H7_DBG_FLIGHT) || defined(H7_DBG_NV2A) || \
    defined(H7_DBG_STACK) || defined(H7_DBG_D3D) || defined(H7_DBG_MEMGUARD)
#ifndef TELEM
#error "Tier-2 debug probes are dev-only (TELEM required)"
#endif
#define H7_DBG_ANY 1
#endif

#ifndef H7_DBG_ARENA_H
#define H7_DBG_ARENA_H

#ifdef H7_DBG_ANY
#include <stddef.h>
#include <stdint.h>

#define H7_DBG_ARENA_MAGIC   0x41443748u /* 'H7DA' little-endian */
#define H7_DBG_ARENA_VERSION 1u
#define H7_DBG_RESERVE_MAX   (10u * 1024u * 1024u)
#define H7_DBG_HDR_MAX       4096u
#define H7_DBG_REGION_MAX    8u
#define H7_DBG_ALIGN_DEFAULT 16u

#define H7_DBG_PROBE_FLIGHT   (1u << 0)
#define H7_DBG_PROBE_NV2A     (1u << 1)
#define H7_DBG_PROBE_STACK    (1u << 2)
#define H7_DBG_PROBE_D3D      (1u << 3)
#define H7_DBG_PROBE_MEMGUARD (1u << 4)

struct h7_dbg_region {
    uint32_t id;     /* 0x00 H7_DBG_PROBE_* or caller region id */
    uint32_t offset; /* 0x04 byte offset from arena base */
    uint32_t size;   /* 0x08 byte length of region */
    uint32_t flags;  /* 0x0C reserved / region flags */
};

/* Layout is exact, little-endian, naturally aligned on 32-bit and 64-bit.
 * crc32 covers bytes 0x004..0x008 and 0x00C..sizeof(struct h7_dbg_arena_hdr)
 * (version and region_count included; magic and the crc32 field excluded). */
struct h7_dbg_arena_hdr {
    uint32_t magic;                                  /* 0x000 H7_DBG_ARENA_MAGIC */
    uint16_t version, region_count;                  /* 0x004 1, 0..H7_DBG_REGION_MAX */
    uint32_t crc32;                                  /* 0x008 IEEE 802.3 CRC-32, see above */
    uint32_t probe_mask;                             /* 0x00C active H7_DBG_PROBE_* bits */
    uint32_t total_bytes;                            /* 0x010 total reserve capacity in bytes */
    char build_tag[16];                              /* 0x014 NUL-padded build tag */
    uint32_t used_bytes;                             /* 0x024 bump cursor bytes used */
    struct h7_dbg_region regions[H7_DBG_REGION_MAX]; /* 0x028 region table (128 B) */
};

_Static_assert(sizeof(struct h7_dbg_region) == 16, "h7_dbg_region must be 16 B");
_Static_assert(sizeof(struct h7_dbg_arena_hdr) == 168, "h7_dbg_arena_hdr must be 168 B");
_Static_assert(sizeof(struct h7_dbg_arena_hdr) <= H7_DBG_HDR_MAX, "h7_dbg_arena_hdr exceeds 4096 B");
_Static_assert(offsetof(struct h7_dbg_arena_hdr, crc32) == 0x008, "crc32 offset");
_Static_assert(offsetof(struct h7_dbg_arena_hdr, probe_mask) == 0x00C, "crc range start");
_Static_assert(offsetof(struct h7_dbg_arena_hdr, build_tag) == 0x014, "build_tag offset");
_Static_assert(offsetof(struct h7_dbg_arena_hdr, regions) == 0x028, "regions offset");
_Static_assert(H7_DBG_RESERVE_MAX == 10u * 1024u * 1024u, "reserve cap must be 10 MB");

extern struct h7_dbg_arena_hdr *g_h7_dbg_arena;

/* IEEE 802.3 CRC-32 over header bytes 0x004..0x008 and 0x00C..end; 0 if h is null. */
uint32_t h7_dbg_arena_crc32(const struct h7_dbg_arena_hdr *h);
/* Initialize the reserve at base (H7_DBG_ALIGN_DEFAULT-aligned,
 * capacity <= H7_DBG_RESERVE_MAX). Returns 0 on success, -1 on refusal. */
int h7_dbg_arena_init(void *base, uint32_t capacity, uint32_t probe_mask, const char *build_tag);
/* 16-byte-default aligned bump allocator inside the reserve; refuses
 * overflow, 0 size, non-pow2 align, >8 regions, or allocation after seal. */
void *h7_dbg_arena_alloc(uint32_t region_id, uint32_t size, uint32_t align);
/* Update header used_bytes, compute IEEE CRC-32, and publish magic last behind a compiler barrier. */
void h7_dbg_arena_seal(void);

#define H7_DBG_ARENA_INIT(base, cap, mask, tag) h7_dbg_arena_init((base), (cap), (mask), (tag))
#define H7_DBG_ARENA_ALLOC(id, sz, align)       h7_dbg_arena_alloc((id), (sz), (align))
#define H7_DBG_ARENA_SEAL()                     h7_dbg_arena_seal()
#define H7_DBG_MARK(stage, arg0, arg1)          ((void)0)

#else /* !H7_DBG_ANY: zero-cost in release, playtest, and baseline dev */

#define H7_DBG_ARENA_INIT(base, cap, mask, tag) (0)
#define H7_DBG_ARENA_ALLOC(id, sz, align)       ((void *)0)
#define H7_DBG_ARENA_SEAL()                     ((void)0)
#define H7_DBG_MARK(stage, arg0, arg1)          ((void)0)

#endif /* H7_DBG_ANY */
#endif /* H7_DBG_ARENA_H */
