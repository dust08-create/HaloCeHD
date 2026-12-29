/* SPDX-License-Identifier: MIT
 * occ_hiz_v2.h -- Consolidated Tier-3 Hi-Z Culler v2 (#1376).
 *
 * Single authoritative 4-level dual min+max Hi-Z pyramid (`occ_hiz_pyr`, 48 KiB
 * RELOCATABLE_CPU STEPPED 0..48 KiB, L1 128x72 -> L2 64x36 -> L3 32x18 -> L4 16x9,
 * zero duplicate 64x32 pyramid), conservative PIII SSE1 4-wide batch AABB test
 * (`hiz_v2_aabb_visible4`), 1-bit per-object visibility export (`hiz_v2_vis_bit`)
 * for #1415 Tick v2, and pure Z_LRU per-map visibility prior cache (`occ_v2_cache`,
 * 0..512 KiB RAM / 4 MiB Z:\h720\occ\<map>.occ — zero transient rng/fxs scratch).
 */
#ifndef H7_OCC_HIZ_V2_H
#define H7_OCC_HIZ_V2_H

#include <stdint.h>

#define HIZ_PYR_W              256u
#define HIZ_PYR_H              144u
#define HIZ_PYR_LEVELS         4u       /* L1 128x72, L2 64x36, L3 32x18, L4 16x9 */
#define HIZ_PYR_TEXELS         12240u   /* 9216 + 2304 + 576 + 144 */
#define HIZ_PYR_BYTES          (HIZ_PYR_TEXELS * 4u) /* 48,960 B actual (min + max planes) */
#define HIZ_PYR_ALLOC          (48u << 10)           /* 49,152 B (48 KiB, 4 KB-aligned) */
#define HIZ_L3_OFF             11520u   /* L1 (9216) + L2 (2304) -> L3 32x18 alias */

#define HIZ_CACHE_FLOOR_BYTES  0u
#define HIZ_CACHE_MIN_ACTIVE   4096u    /* minimum active prior buffer (4 KiB) */
#define HIZ_CACHE_TARGET_BYTES 65536u   /* 64 KiB active default */
#define HIZ_CACHE_CEIL_BYTES   524288u  /* 512 KiB RAM cap */
#define HIZ_CACHE_DISK_BYTES   4194304u /* 4 MiB Z:\h720\occ\<map>.occ disk cap */

#define HIZ_VIS_MAX_OBJS       2048u    /* matches NMX_N in src/tick.c */
#define HIZ_VIS_WORDS          (HIZ_VIS_MAX_OBJS / 32u)

#define HIZ_V2_ID_CACHE        0xC111u
#define HIZ_V2_ID_PYR          0xC112u
#define HIZ_V2_ID_FXS          0xC113u
#define HIZ_V2_ID_RNG          0xC115u
#define HIZ_PRIOR_MAGIC        0x325A4948u /* "HIZ2" */

/* Non-owning view into the single authoritative occ_hiz_pyr dual min+max pyramid. */
typedef struct {
    const uint16_t *hmin;  /* L1..L4 min_q (12,240 u16, reciprocal q: larger = nearer) */
    const uint16_t *hmax;  /* L1..L4 max_q (12,240 u16, reciprocal q: larger = nearer) */
    uint8_t         valid; /* 1 iff hmin/hmax are fresh for the current window */
} hiz_v2_pyr_t;

typedef struct {
    float    x0[4] __attribute__((aligned(16)));
    float    y0[4] __attribute__((aligned(16)));
    float    x1[4] __attribute__((aligned(16)));
    float    y1[4] __attribute__((aligned(16)));
    uint16_t need_q[4];    /* reciprocal depth threshold (0=far, 0xFFFF=near) */
    uint8_t  near_clip[4];
} hiz_v2_aabb4_t;

typedef struct {
    uint32_t magic;
    uint32_t map_key;
    uint32_t count;
    uint32_t crc;
} hiz_v2_prior_hdr_t;

typedef struct {
    uint32_t live_b;
    uint32_t granted_b;
} hiz_v2_slot_t;

typedef struct {
    hiz_v2_pyr_t  pyr;
    uint32_t      vis_bits[HIZ_VIS_WORDS]; /* 256 B: 1-bit per-object visibility mask (#1415) */
    float         prev_pos[3];
    float         prev_fwd[3];
    uint32_t      prev_frame_no;
    uint8_t       prev_cam_valid;
    uint8_t       cam_cut;
    uint8_t       active;
    uint8_t       cache_from_tlsf;
    uint8_t      *cache_buf;               /* pure per-map persistent visibility priors (offset 0) */
    uint32_t      cache_bytes;
    uint32_t      cache_alloc_b;
    hiz_v2_slot_t cache_slot;
    uint32_t      map_key;
    uint32_t      h_cache_v2;
    uint32_t      disk_spills;
    uint32_t      disk_fetches;
    uint32_t      q_total;
    uint32_t      q_culled;
} hiz_v2_state_t;

extern hiz_v2_state_t g_hiz_v2;

void     hiz_v2_frame_begin(const float *cam_pos, const float *cam_fwd, uint32_t frame_no);
void     hiz_v2_bind_pyr(const uint16_t *hmin, const uint16_t *hmax, uint8_t valid);
int      hiz_v2_aabb_visible(const hiz_v2_pyr_t *p, int32_t x0, int32_t y0,
                             int32_t x1, int32_t y1, uint16_t need_q, uint8_t near_clip);
uint32_t hiz_v2_aabb_visible4(const hiz_v2_pyr_t *p, const hiz_v2_aabb4_t *b);
void     hiz_v2_vis_set(uint32_t obj_id, uint32_t visible);
uint32_t hiz_v2_vis_bit(uint32_t obj_id);
const hiz_v2_pyr_t *hiz_v2_cur_pyr(void);
uint32_t hiz_v2_mem_sync(uint32_t active, uint32_t map_key, uint32_t prior_bytes);
void     hiz_v2_mem_release(void);
uint32_t hiz_v2_cache_spill_z(uint32_t bytes);
uint32_t hiz_v2_cache_fetch_z(uint32_t map_key, void *dst, uint32_t cap);

#endif /* H7_OCC_HIZ_V2_H */
