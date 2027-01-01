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
#define OXOS_MM_ALIGNOF(T)               alignof(T)
#else
#define OXOS_MM_STATIC_ASSERT(cond, msg) _Static_assert(cond, msg)
#define OXOS_MM_ALIGNOF(T)               _Alignof(T)
#endif

#define OXOS_MM_V2_ABI_VER       2u
#define OXOS_MM_V2_ORDINAL       453u /* 446..452 used (452=oxos_thermal); 453=oxos_mm_v2_api */
#define OXOS_KERN_PROF_ABI_VER   1u
#define OXOS_KP_FL_ZRAM_ON       0x01u /* XCRSWAP in-RAM compression active */
#define OXOS_KP_FL_ZSWAP_ON      0x02u /* XCRSWAP Z: cold-tail swap active */
#define OXOS_MM_RESERVE_MAX  (16u * 1024u)
#define OXOS_MM_REL_CAP_B    (118u * 1024u * 1024u) /* 30,208 pages non-waivable release cap */
#define OXOS_MM_SCORE_UNLIM  0xFFFFFFFFu /* unconstrained system/OOM reclaim ceiling (zero static priorities) */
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

/* #1380/#1490 UCP parent features: one shared (vis, play) rating per parent feature (table in oxos_mm_v2_core.c);
 * a feature's buffers (e.g. GEAA seam_cpu / seam_gpu_wc / seam_build_scratch) share the rating while pf_stage stays per buffer. */
typedef enum {
    MM_FEAT_NONE   = 0,
    MM_FEAT_GEAA,
    MM_FEAT_CULLER,
    MM_FEAT_INTERP,
    MM_FEAT_UI,
    MM_FEAT_TICK,
    MM_FEAT_FB,
    MM_FEAT_COUNT
} oxos_mm_parent_feat_t;

/* #1380/#1490 UCP owner-rated parent-feature (vis, play) impact table (0..10, row order == oxos_mm_parent_feat_t).
 * The ONLY constants allowed in deflation scoring; all performance terms come strictly from the live profiler. */
#define OXOS_MM_FEAT_IMP_INIT { \
    {  0u,  0u }, /* MM_FEAT_NONE   */ \
    {  8u,  0u }, /* MM_FEAT_GEAA   */ \
    {  0u,  0u }, /* MM_FEAT_CULLER */ \
    {  4u,  2u }, /* MM_FEAT_INTERP */ \
    { 10u, 10u }, /* MM_FEAT_UI     */ \
    {  0u,  0u }, /* MM_FEAT_TICK   */ \
    { 10u, 10u }  /* MM_FEAT_FB     */ \
}

typedef struct {
    uint32_t floor_b, ceil_b, step_b, disk_max_b;
    uint8_t  cls, reserved0;
    uint8_t  pf_stage;    /* 1-based (PQ index + 1, 0 = none): live per-frame pf_us[] cost via oxos_mm_v2_sync_pf_us() */
    uint8_t  parent_feat; /* oxos_mm_parent_feat_t: shared owner-rated (vis, play) impact */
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

/* #1411: 64-byte cache-line aligned Ring-0 OXOS kernel & XCRSWAP profiler block
 * (0 locks, 0 FPU/SSE2, 0 __udivdi3; single-core PIII plain 32-bit loads are atomic). */
typedef struct __attribute__((aligned(64))) {
    uint32_t abi_ver;          /* +0x00: OXOS_KERN_PROF_ABI_VER (=1) */
    uint32_t flags;            /* +0x04: bit0=zram_on, bit1=zswap_on */
    uint32_t mm_reclaim_tsc;   /* +0x08: cumulative 32-bit rdtsc in direct reclaim */
    uint32_t reclaim_cnt;      /* +0x0C: direct reclaim invocations */
    uint32_t zram_comp_tsc;    /* +0x10: WKdm-P3 compress rdtsc */
    uint32_t zram_decomp_tsc;  /* +0x14: WKdm-P3 decompress rdtsc */
    uint32_t zram_pages;       /* +0x18: live uncompressed 4 KiB pages stored in XCRSWAP */
    uint32_t zram_stored_b;    /* +0x1C: live physical compressed bytes in RAM (XCRSWAP) */
    uint32_t zram_same_filled; /* +0x20: zero/same-filled pages compacted (0 B RAM) */
    uint32_t zram_incomp_rej;  /* +0x24: incompressible pages rejected */
    uint32_t zswap_io_tsc;     /* +0x28: Z: swap read/write rdtsc */
    uint32_t zswap_refaults;   /* +0x2C: refault count -> #1387 PSI guard */
    uint32_t pf_handler_tsc;   /* +0x30: Ring-0 #PF handler rdtsc */
    uint32_t pf_cnt;           /* +0x34: Ring-0 #PF count */
    uint32_t irq_tsc;          /* +0x38: Ring-0 ISR rdtsc (subtracted in src/pf.c) */
    uint32_t irq_cnt;          /* +0x3C: Ring-0 ISR count */
} oxos_kern_prof_t;

OXOS_MM_STATIC_ASSERT(sizeof(oxos_kern_prof_t) == 64u, "oxos_kern_prof_t must be 64 B");
OXOS_MM_STATIC_ASSERT(OXOS_MM_ALIGNOF(oxos_kern_prof_t) == 64u, "oxos_kern_prof_t must be 64 B aligned");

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
    uint32_t (*reclaim_sync)(uint32_t need_b, uint32_t max_score);
    uint32_t (*inflate_free_pages)(void);
    uint32_t (*register_backend)(const mm_page_backend_ops_t *ops);
    int      (*disk_store)(uint32_t h, uint32_t key, const void *buf, uint32_t len);
    uint32_t (*disk_fetch)(uint32_t h, uint32_t key, void *dst, uint32_t cap);
    void     (*ledger)(oxos_mm_ledger_t *out);
    void     (*zram_stats)(oxos_zram_stats_t *out);
    const oxos_kern_prof_t *kern_prof; /* #1411 backwards-safe tail pointer */
    void     (*sync_pf_us)(const uint32_t *pf_us_tbl, uint32_t pf_n); /* #1380 UCP live pf_us[] */
    uint32_t (*keep_score)(uint8_t parent_feat, uint32_t pf_cost_us, uint16_t miss_cnt, uint8_t refault_guard, uint32_t reclaimable_b);
} oxos_mm_v2_api_t;

OXOS_MM_STATIC_ASSERT(MM_CLS_Z_LRU == 0 && MM_CLS_PINNED_DMA == 4, "Optimality ladder order");
OXOS_MM_STATIC_ASSERT(OXOS_MM_V2_ABI_VER == 2u && OXOS_MM_V2_ORDINAL == 453u, "Ordinal 453 ABI v2");
OXOS_MM_STATIC_ASSERT(sizeof(oxos_mm_v2_api_t) == 2u * sizeof(uint32_t) + 17u * sizeof(void *), "vtable layout");

/* Ring-0 mutable counter block (owned by oxos_mm_v2_core.c .bss) + inline rdtsc */
extern oxos_kern_prof_t g_oxos_kern_prof;

static inline uint32_t oxos_mm_rdtsc32(void)
{
#if defined(__i386__) || defined(__x86_64__)
    uint32_t lo, hi;
    __asm__ __volatile__("rdtsc" : "=a"(lo), "=d"(hi));
    (void)hi;
    return lo;
#else
    return 0u;
#endif
}

/* Core init & vtable accessor */
/* #1380 UCP: copy the per-frame profiler table (pf_us[], us) into each slot's pf_cost_us by its 1-based pf_stage. */
void oxos_mm_v2_sync_pf_us(const uint32_t *pf_us_tbl, uint32_t pf_n);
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
