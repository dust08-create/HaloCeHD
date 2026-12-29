/* SPDX-License-Identifier: MIT
 * occ_hiz_v2.h -- Clean-Sheet Tier-3 Heterogeneous Compute Hi-Z Culler v2 (#1376, Slice 1).
 *
 * True 5-level D16 Max-Z Hi-Z mip pyramid (64x32 -> 32x16 -> 16x8 -> 8x4 -> 4x2;
 * 2,728 texels x 2 B x 2 double-buffered = 10,912 B, 12 KiB ELASTIC ceiling, 0 B menu),
 * conservative O(1) AABB visibility query (0 false culls on near-plane/clamp/tie),
 * Pentium III SSE1 4-wide batch AABB test (0 SSE2, 0 __udivdi3), and 1-bit per-object
 * visibility export (`hiz_v2_vis_bit`) for #1415 Tick v2.
 */
#ifndef H7_OCC_HIZ_V2_H
#define H7_OCC_HIZ_V2_H

#include <stdint.h>

#define HIZ_BASE_W             64u
#define HIZ_BASE_H             32u
#define HIZ_MIPS               5u       /* 64x32, 32x16, 16x8, 8x4, 4x2 */
#define HIZ_TEXELS_ONE         2728u    /* 2048 + 512 + 128 + 32 + 8 */
#define HIZ_BYTES_ONE          5456u    /* 2728 * 2 */
#define HIZ_BYTES_DBL          10912u   /* 2 * 5456 */
#define HIZ_CEIL_BYTES         12288u   /* 12 KiB ELASTIC cap */

#define HIZ_CACHE_FLOOR_BYTES  0u
#define HIZ_CACHE_RNG_OFF      0u       /* 1024 * 28 = 28,672 B (retires occ_cull.c rng[] BSS) */
#define HIZ_CACHE_FXS_OFF      28672u   /* 384 * 16  =  6,144 B (retires occ_objects.c fxs[] BSS) */
#define HIZ_CACHE_PRIORS_OFF   34816u   /* per-map conservative cluster/portal visibility priors */
#define HIZ_CACHE_TARGET_BYTES 65536u   /* 64 KiB active default */
#define HIZ_CACHE_CEIL_BYTES   524288u  /* 512 KiB RAM cap */
#define HIZ_CACHE_DISK_BYTES   4194304u /* 4 MiB Z:\h720\occ\<map>.occ disk cap */

#define HIZ_VIS_MAX_OBJS       2048u    /* matches NMX_N in src/tick.c */
#define HIZ_VIS_WORDS          (HIZ_VIS_MAX_OBJS / 32u)

#define HIZ_V2_ID_HIZ          0xC110u
#define HIZ_V2_ID_CACHE        0xC111u
#define HIZ_PRIOR_MAGIC        0x325A4948u /* "HIZ2" */

typedef struct {
    const uint16_t *mip[HIZ_MIPS]; /* D16 Max-Z per mip (0xFFFF = far, 0 = near) */
    uint8_t         valid;
} hiz_v2_pyr_t;

typedef struct {
    float    x0[4] __attribute__((aligned(16)));
    float    y0[4] __attribute__((aligned(16)));
    float    x1[4] __attribute__((aligned(16)));
    float    y1[4] __attribute__((aligned(16)));
    uint16_t min_z[4];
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
    hiz_v2_pyr_t  pyr[2];
    uint32_t      cur_idx;
    uint32_t      vis_bits[HIZ_VIS_WORDS]; /* 256 B: 1-bit per-object visibility mask (#1415) */
    float         prev_pos[3];
    float         prev_fwd[3];
    uint32_t      prev_frame_no;
    uint8_t       prev_cam_valid;
    uint8_t       cam_cut;
    uint8_t       active;
    uint8_t       hiz_from_tlsf;
    uint8_t       cache_from_tlsf;
    uint8_t       pad0;
    uint8_t      *hiz_buf;
    uint32_t      hiz_bytes;
    hiz_v2_slot_t hiz_slot;
    uint8_t      *cache_buf;
    uint32_t      cache_bytes;
    uint32_t      cache_alloc_b;
    hiz_v2_slot_t cache_slot;
    uint32_t      map_key;
    uint32_t      h_hiz_v2;
    uint32_t      h_cache_v2;
    uint32_t      disk_spills;
    uint32_t      disk_fetches;
    uint32_t      q_total;
    uint32_t      q_culled;
} hiz_v2_state_t;

extern hiz_v2_state_t g_hiz_v2;

void     hiz_v2_build_mips(uint16_t *buf, hiz_v2_pyr_t *out);
void     hiz_v2_downsample_zb(const uint16_t *zb256, uint16_t *l0_64x32);
void     hiz_v2_frame_begin(const float *cam_pos, const float *cam_fwd, uint32_t frame_no);
void     hiz_v2_ingest_zb(const uint16_t *zb256);
int      hiz_v2_aabb_visible(const hiz_v2_pyr_t *p, int32_t x0, int32_t y0,
                             int32_t x1, int32_t y1, uint16_t min_z, uint8_t near_clip);
uint32_t hiz_v2_aabb_visible4(const hiz_v2_pyr_t *p, const hiz_v2_aabb4_t *b);
int      hiz_v2_query_occ_box(float fx0, float fy0, float fx1, float fy1, float qn);
void     hiz_v2_vis_set(uint32_t obj_id, uint32_t visible);
uint32_t hiz_v2_vis_bit(uint32_t obj_id);
const hiz_v2_pyr_t *hiz_v2_cur_pyr(void);
uint32_t hiz_v2_mem_sync(uint32_t active, uint32_t map_key, uint32_t prior_bytes);
void     hiz_v2_mem_release(void);
uint32_t hiz_v2_cache_spill_z(uint32_t bytes);
uint32_t hiz_v2_cache_fetch_z(uint32_t map_key, void *dst, uint32_t cap);

static inline void *hiz_v2_rng_ptr(void)
{
    return g_hiz_v2.cache_buf ? (void *)(g_hiz_v2.cache_buf + HIZ_CACHE_RNG_OFF) : 0;
}

static inline void *hiz_v2_fxs_ptr(void)
{
    return g_hiz_v2.cache_buf ? (void *)(g_hiz_v2.cache_buf + HIZ_CACHE_FXS_OFF) : 0;
}

#endif /* H7_OCC_HIZ_V2_H */
