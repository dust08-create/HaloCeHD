/* SPDX-License-Identifier: MIT
 * oxos/kernel/modules/mm_v2/oxos_mm_v2.h - Canonical Ring-0 & Halo Bridge ABI (#1380/#1295)
 * Included by oxos/kernel/modules/mm_v2, oxos/kernel/src/memory, and src/memory.c
 * (single source of truth; zero duplicate structs).
 */
#ifndef OXOS_MM_V2_H
#define OXOS_MM_V2_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#define OXOS_MM_STATIC_ASSERT(cond, msg) static_assert(cond, msg)
#else
#define OXOS_MM_STATIC_ASSERT(cond, msg) _Static_assert(cond, msg)
#endif

#define OXOS_MM_V2_ABI_VER   2u
#define OXOS_MM_V2_ORDINAL   453u /* 446..452 used (452=oxos_thermal); 453=oxos_mm_v2_api */
#define OXOS_MM_RESERVE_MAX  (16u * 1024u)
#define OXOS_MM_REL_CAP_B    (118u * 1024u * 1024u) /* 30,208 pages non-waivable release cap */
#define OXOS_MM_PRIO_DYNRES  254u
#define OXOS_MM_PRIO_PINNED  255u
#define OXOS_MM_MAX_CLIENTS  32u
#define MM_BK_FL_INRAM_COMP  0x01u /* #1295/#1312 WKdm-P3 zram */
#define MM_BK_FL_DISK_SWAP   0x02u /* Z: zswap */
#define MM_BK_FL_DEDUP_IDLE  0x04u /* KSM same-page dedup */

/* Canonical Optimality Ladder enum (Most Flexible -> Most Restrictive) */
typedef enum {
    MM_CLS_Z_LRU           = 0,
    MM_CLS_ELASTIC         = 1,
    MM_CLS_RELOCATABLE_CPU = 2,
    MM_CLS_TLSF            = 3,
    MM_CLS_PINNED_DMA      = 4
} oxos_mm_cls_t;

typedef struct {
    uint32_t floor_b, ceil_b, step_b, fixed_hdr_b, disk_max_b;
    uint16_t client_id, perf_us_per_mb;
    uint8_t  cls, zone, base_prio, visual_impact;
    uint32_t (*live_need)(void *ctx);
    uint32_t (*grow)(void *base, uint32_t new_b, void *ctx);
    uint32_t (*shrink)(void *base, uint32_t new_b, void *ctx);
    uint32_t (*spill_z)(void *base, uint32_t bytes, void *ctx);
    void    *ctx;
} oxos_mm_contract_t;

typedef struct {
    const char *name;
    uint32_t flags, max_pages;
    uint32_t (*page_store)(void *ctx, const void *page4k, uint32_t *out_comp_b);
    uint32_t (*page_load)(void *ctx, uint32_t slot_id, void *page4k_out);
    void     (*page_drop)(void *ctx, uint32_t slot_id);
    uint32_t (*idle_step)(void *ctx, uint32_t budget_us);
    void    *ctx;
} mm_page_backend_ops_t;

typedef struct {
    uint32_t total_phys_b;
    uint32_t mem_limit_b;
    uint32_t accounted_b;
    uint32_t unaccounted_b;
    uint32_t free_b;
    uint32_t tlsf_used_b;
    uint32_t tlsf_req_b;
} oxos_mm_ledger_t;

typedef struct {
    uint32_t zram_orig_kb;
    uint32_t zram_phys_kb;
    uint32_t effective_ratio_x100;
    uint32_t same_filled_pages;
    uint32_t incomp_rejects;
    uint32_t ksm_merged_pages;
    uint32_t decomp_faults_s;
    uint32_t decomp_us_frame;
    uint32_t z_writeback_kb;
    uint32_t crc_rejects;
    uint32_t dynamic_cap_b;
} oxos_zram_stats_t;

/* Single canonical vtable returned by xk::memory::MmV2GetApi (@453, stdcall 4) */
typedef struct {
    uint32_t abi_ver;
    uint32_t struct_size;
    uint32_t (*bind)(uint32_t *h_out, const oxos_mm_contract_t *c, uint32_t init_b);
    void     (*unbind)(uint32_t h);
    uint32_t (*need)(uint32_t h, uint32_t live_b);
    void    *(*tlsf_alloc)(uint32_t bytes);
    void     (*tlsf_free)(void *ptr);
    void     (*set_gov_weights)(uint16_t bn_cpu_q8, uint16_t bn_gpu_q8, uint8_t mem_press);
    void     (*note_miss)(uint32_t h);
    uint32_t (*reclaim_sync)(uint32_t need_b, uint8_t max_prio);
    uint32_t (*inflate_free_pages)(void);
    uint32_t (*register_backend)(const mm_page_backend_ops_t *ops);
    int      (*disk_store)(uint32_t h, uint32_t key, const void *buf, uint32_t len);
    uint32_t (*disk_fetch)(uint32_t h, uint32_t key, void *dst, uint32_t cap);
    void     (*ledger)(oxos_mm_ledger_t *out);
    void     (*zram_stats)(oxos_zram_stats_t *out);
} oxos_mm_v2_api_t;

OXOS_MM_STATIC_ASSERT(MM_CLS_Z_LRU == 0 && MM_CLS_PINNED_DMA == 4, "Optimality ladder order");
OXOS_MM_STATIC_ASSERT(OXOS_MM_V2_ABI_VER == 2u && OXOS_MM_V2_ORDINAL == 453u, "Ordinal 453 ABI v2");
OXOS_MM_STATIC_ASSERT(sizeof(oxos_mm_v2_api_t) == 2u * sizeof(uint32_t) + 14u * sizeof(void *), "vtable layout");

/* Core init & vtable accessor */
void oxos_mm_v2_init(void *tlsf_pool, uint32_t tlsf_bytes, uint32_t total_phys_b);
const oxos_mm_v2_api_t *oxos_mm_v2_ops(void);
uint32_t oxos_mm_v2_mem_limit_bytes(void);

/* Optional sub-engine attachments for disk_store/disk_fetch and zram_stats */
typedef int      (*oxos_mm_disk_w_cb)(void *ctx, uint32_t h, uint32_t key, const void *buf, uint32_t len);
typedef uint32_t (*oxos_mm_disk_r_cb)(void *ctx, uint32_t h, uint32_t key, void *dst, uint32_t cap);
typedef void     (*oxos_mm_zram_st_cb)(void *ctx, oxos_zram_stats_t *out);

void oxos_mm_v2_attach_disk(oxos_mm_disk_w_cb wf, oxos_mm_disk_r_cb rf, void *ctx);
void oxos_mm_v2_attach_zram_stats(oxos_mm_zram_st_cb sf, void *ctx);

/* WKdm-P3 v2 4 KiB page codec (100% Pentium III MMX + SSE1, zero SSE2) */
uint32_t oxos_wkdm_p3_compress_4k(const uint32_t *src, uint8_t *dst, uint32_t dst_cap);
int      oxos_wkdm_p3_decompress_4k(const uint8_t *src, uint32_t src_len, uint32_t *dst);

#ifdef __cplusplus
}
#endif
#endif /* OXOS_MM_V2_H */
