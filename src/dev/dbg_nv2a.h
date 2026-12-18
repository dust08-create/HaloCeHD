/* dbg_nv2a.h - opt-in Tier-2 NV2A kick history + stall snapshot
 * (#1022 T2-3, --dbg-nv2a). Separates CPU hangs from GPU wedges by
 * recording pushbuffer/PFIFO/PGRAPH kick state in a dbg_arena ring.
 *
 * Fail-closed: H7_DBG_NV2A without TELEM is a compile error. When
 * H7_DBG_NV2A is unset (release, playtest, baseline dev) every macro
 * collapses to a no-op: 0 bytes, 0 cycles, no types or symbols.
 *
 * When enabled this header is standalone (<stdint.h> types only).
 * Definitions live in src/dev/dbg_nv2a.c. */
#if defined(H7_DBG_NV2A) && !defined(TELEM)
#error "Tier-2 debug probes are dev-only (TELEM required)"
#endif

#ifndef H7_NV2A_H
#define H7_NV2A_H

#ifdef H7_DBG_NV2A
#include <stddef.h>
#include <stdint.h>

#define H7_NV2A_RING_MAX (2u * 1024u * 1024u) /* 2.0 MB kick ring cap */

/* One pushbuffer kick. Layout exact, little-endian, naturally aligned. */
struct h7_nv2a_kick {
    uint32_t ms;        /* 0x00 timestamp, ms */
    uint32_t put;       /* 0x04 pushbuffer PUT at kick */
    uint32_t get;       /* 0x08 PFIFO GET at kick */
    uint32_t fence_id;  /* 0x0C fence submitted with the kick */
    uint32_t state_tag; /* 0x10 caller state tag */
    uint32_t flags;     /* 0x14 caller flags */
};

/* Stall snapshot. crc32 is IEEE 802.3 CRC-32 over bytes 0x00..0x2C
 * (every field except crc32 itself). */
struct h7_nv2a_snap {
    uint32_t ms;            /* 0x00 timestamp, ms */
    uint32_t pmc_intr0;     /* 0x04 PMC_INTR_0 */
    uint32_t pfifo_intr0;   /* 0x08 PFIFO_INTR_0 */
    uint32_t pfifo_put;     /* 0x0C PFIFO PUT */
    uint32_t pfifo_get;     /* 0x10 PFIFO GET */
    uint32_t pgraph_status; /* 0x14 PGRAPH status */
    uint32_t pgraph_intr;   /* 0x18 PGRAPH_INTR */
    uint32_t pfb_cfg0;      /* 0x1C PFB_CFG0 */
    uint32_t pcrtc_start;   /* 0x20 PCRTC_START */
    uint32_t stalled;       /* 0x24 (pfifo_put != pfifo_get) || pgraph_status */
    uint32_t last_fence;    /* 0x28 last fence submitted */
    uint32_t crc32;         /* 0x2C CRC-32 over 0x00..0x2C */
};

_Static_assert(sizeof(struct h7_nv2a_kick) == 24, "h7_nv2a_kick must be 24 B");
_Static_assert(sizeof(struct h7_nv2a_snap) == 48, "h7_nv2a_snap must be 48 B");
_Static_assert(offsetof(struct h7_nv2a_kick, flags) == 0x14, "kick flags offset");
_Static_assert(offsetof(struct h7_nv2a_snap, stalled) == 0x24, "snap stalled offset");
_Static_assert(offsetof(struct h7_nv2a_snap, crc32) == 0x2C, "snap crc32 offset");
_Static_assert(H7_NV2A_RING_MAX == 2u * 1024u * 1024u, "ring cap must be 2 MB");

/* Allocate the kick ring from dbg_arena (H7_DBG_PROBE_NV2A region).
 * ring_bytes is clamped to H7_NV2A_RING_MAX; capacity is whole kick
 * records. The arena must be initialized and unsealed first.
 * Returns 0 on success, -1 on refusal (0 bytes, <1 record, no arena,
 * or already initialized). */
int h7_nv2a_init(uint32_t ring_bytes);
/* O(1) circular ring write; oldest record is overwritten on wrap.
 * Returns 0 on success, -1 before a successful init. */
int h7_nv2a_log_kick(uint32_t ms, uint32_t put, uint32_t get,
                     uint32_t fence_id, uint32_t state_tag, uint32_t flags);
/* Records currently held (<= capacity) and ring capacity in records. */
uint32_t h7_nv2a_count(void);
uint32_t h7_nv2a_capacity(void);
/* Copy the idx-th oldest held record (0 = oldest) to *out.
 * Returns 0 on success, -1 if out is null or idx >= count. */
int h7_nv2a_get(uint32_t idx, struct h7_nv2a_kick *out);
/* Fill *out from register values, classify stalled, stamp CRC-32.
 * Returns 0 on success, -1 if out is null. Does not need init. */
int h7_nv2a_capture_snap(struct h7_nv2a_snap *out, uint32_t ms,
                         uint32_t pmc_intr0, uint32_t pfifo_intr0,
                         uint32_t pfifo_put, uint32_t pfifo_get,
                         uint32_t pgraph_status, uint32_t pgraph_intr,
                         uint32_t pfb_cfg0, uint32_t pcrtc_start,
                         uint32_t last_fence);
/* IEEE 802.3 CRC-32 over snapshot bytes 0x00..0x2C; 0 if s is null. */
uint32_t h7_nv2a_snap_crc32(const struct h7_nv2a_snap *s);

#define H7_NV2A_INIT(ring_bytes) h7_nv2a_init((ring_bytes))
#define H7_NV2A_LOG_KICK(ms, put, get, fence, tag, flags) \
    h7_nv2a_log_kick((ms), (put), (get), (fence), (tag), (flags))
#define H7_NV2A_CAPTURE_SNAP(out, ms, pmc, pfifo_i, pfifo_p, pfifo_g, \
                             pgraph_s, pgraph_i, pfb, pcrtc, fence)   \
    h7_nv2a_capture_snap((out), (ms), (pmc), (pfifo_i), (pfifo_p),     \
                         (pfifo_g), (pgraph_s), (pgraph_i), (pfb),     \
                         (pcrtc), (fence))

#else /* !H7_DBG_NV2A: zero-cost in release, playtest, and baseline dev */

#define H7_NV2A_INIT(ring_bytes)                                        (0)
#define H7_NV2A_LOG_KICK(ms, put, get, fence, tag, flags)               ((void)0)
#define H7_NV2A_CAPTURE_SNAP(out, ms, pmc, pfifo_i, pfifo_p, pfifo_g,   \
                             pgraph_s, pgraph_i, pfb, pcrtc, fence)     ((void)0)

#endif /* H7_DBG_NV2A */
#endif /* H7_NV2A_H */
