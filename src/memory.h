/* memory.h -- L1 `memory` runtime interface (#477, backbone.md S3.2).
 * Layered cleanly over src/mem_contract.h (which stays untouched for
 * tools/hosttest/mem_contract_test.go ABI pinning).
 */
#ifndef H7_MEMORY_H
#define H7_MEMORY_H

#include "mem_contract.h"
#include "../oxos/kernel/modules/mm_v2/oxos_mm_v2.h"

/* Optional hard compile-time raw allocator poison for standalone migrated units (#1153/#1380).
 * Unity builds (src/occ.c) enforce the same ban via h7 bb-memory across all non-exempt files. */
#if defined(H7_MM_STRICT_POISON) && defined(__GNUC__) && !defined(MM_V2_BRIDGE_IMPL) && !defined(H7_MM_HOSTTEST)
#pragma GCC poison malloc calloc realloc free \
    MmAllocateContiguousMemory MmAllocateContiguousMemoryEx MmAllocateSystemMemory \
    ExAllocatePool ExAllocatePoolWithTag NtAllocateVirtualMemory
#endif

/* Four supported allocation profiles (bb-memory enforced). */
typedef enum mem_profile_e {
    MEM_PROFILE_FIXED      = 0, /* min == target == max */
    MEM_PROFILE_STEPPED    = 1, /* discrete step_bytes rungs in [min, max] */
    MEM_PROFILE_CONTINUOUS = 2, /* any aligned size in [min, max] */
    MEM_PROFILE_ARENA      = 3  /* MEM_LIFE_FRAME top-down bump arena */
} mem_profile_t;

/* UMA placement zone on Original Xbox (NV2A DMA requires < 64 MiB). */
typedef enum mem_zone_e {
    MEM_ZONE_GENERAL = 0, /* cached 0x01A00000..0x07FFAFFF */
    MEM_ZONE_LOW_DMA = 1  /* write-combined < 0x03FFB000 */
} mem_zone_t;

/* Hybrid priority floors (0..254 elastic, 255 unstealable FIXED) & report-slot pool (#1206 Slice 2). */
#define MEM_PRIO_FIXED         255u
#define MEM_PRIO_ARENA         200u
#define MEM_PRIO_DEFAULT       120u
#define MEM_PRIO_ELASTIC_MAX   254u
#define MEM_STEAL_DWELL_FRAMES 90u
#define MEM_FLAG_PRIO_MASK     0xFFu  /* req.flags bits 0..7: base elastic priority (0=default) */
#define MEM_FLAG_BACK_Z_LRU    0x100u /* req.flags bit 8: Z: LRU disk-backed elastic cache */
#define MEM_FLAG_LOW_64M       0x200u /* req.flags bit 9: FIXED cached GENERAL < 64 MiB (NV2A DMA_ZETA) */
#define MEM_FLAG_USAGE_FLOOR   0x400u /* req.flags bit 10: CONTINUOUS reclaim floor = live used_bytes (#1344) */
#define MEM_FLAG_FENCE_DEFER   0x800u /* req.flags bit 11: defer IoC shrink/reloc until NV2A fence retires (#1360 S7) */
#define MEM_REPORT_BASE        0x480u /* managed dynamic NV2A report-slot pool (0x480..0x4FF) */
#define MEM_REPORT_COUNT       128u   /* never 0x000..0x3FF (flares) or >= 0x1000 (dev+0x4CC) */
#define MEM_REPORT_NONE        0xFFFFu

/* Runtime contract descriptor (no bitfields; Rule T5). */
typedef struct mem_contract_s {
    mem_req_t req;
    uint32_t  step_bytes; /* non-zero for MEM_PROFILE_STEPPED */
    uint8_t   profile;    /* mem_profile_t */
    uint8_t   zone;       /* mem_zone_t */
    uint16_t  reserved;   /* must be 0 */
} mem_contract_t;

_Static_assert(sizeof(mem_contract_t) == 36, "mem_contract_t layout");

uint32_t           mem_acquire(const mem_contract_t *c, mem_handle_t *out);
void               mem_release(mem_handle_t *h);
uint32_t           mem_set_priority(const mem_handle_t *h, uint8_t prio);
uint32_t           mem_get_priority(const mem_handle_t *h);
uint32_t           mem_temp_bump(mem_handle_t *h, uint32_t owner_id, uint8_t boost_prio);
uint32_t           mem_is_disk_backed(const mem_handle_t *h);
uint32_t           mem_pending_shrink(const mem_handle_t *h);
uint32_t           mem_ack_shrink(mem_handle_t *h, uint16_t retire_slot);
uint32_t           mem_safe_tick(void);
void               mem_arena_sweep(void);
void               mem_frame_tick(void);
uint16_t           mem_report_alloc(uint32_t owner_id);
uint32_t           mem_report_free(uint16_t slot);
uint32_t           mem_report_used_count(void);
const mem_stats_t *mem_stat_current(void);
const mem_stats_t *gpu_arena_stat_current(void);
uint32_t           mem_pressure_active(void);
uint32_t           mem_arena_free_bytes(void);
uint32_t           mem_arena_free_min_bytes(void);

/* Closed-loop elastic registry, ensure/HWM, and OOM/leak diagnostics (#1243). */
#define MEM_HWM_DECAY_DEFAULT  120u
#define MEM_ELAST_FL_Z_LRU     0x01u
#define MEM_ELAST_FL_SHRINK    0x02u
#define MEM_ELAST_FL_DEGRADED  0x04u

typedef struct mem_elastic_stat_s {
    uint32_t handle_id;
    uint32_t granted_bytes;
    uint32_t peak_bytes;
    uint32_t used_bytes;
    uint16_t client_id;
    uint16_t hwm_low_frames;
    uint16_t grow_count;
    uint16_t degraded_frames;
    uint16_t oom_count;
    uint8_t  pf_stage;
    uint8_t  base_prio;
    uint8_t  eff_prio;
    uint8_t  flags;
    uint16_t miss_count; /* #1360: saturating mem_miss() feedback */
} mem_elastic_stat_t;
_Static_assert(sizeof(mem_elastic_stat_t) == 32, "mem_elastic_stat_t layout");

typedef struct mem_oom_fault_s {
    uint32_t need_bytes;
    uint32_t max_bytes;
    uint32_t frame_seq;
    uint16_t client_id;
    uint16_t flags;
} mem_oom_fault_t;
_Static_assert(sizeof(mem_oom_fault_t) == 16, "mem_oom_fault_t layout");

#define MEM_CONTRACT_STATIC_CHECK(prof, life, minb, tgtb, maxb, stpb, flg) \
    _Static_assert(((maxb) > 0u) && ((minb) <= (tgtb)) && ((tgtb) <= (maxb)) && \
        ((prof) != MEM_PROFILE_FIXED || ((minb) == (maxb) && (stpb) == 0u && !((flg) & MEM_FLAG_BACK_Z_LRU))) && \
        ((prof) != MEM_PROFILE_STEPPED || ((stpb) > 0u && (maxb) > (minb))) && \
        ((prof) != MEM_PROFILE_CONTINUOUS || ((stpb) == 0u && (maxb) > (minb))) && \
        ((prof) != MEM_PROFILE_ARENA || ((life) == MEM_LIFE_FRAME && (stpb) == 0u && !((flg) & MEM_FLAG_BACK_Z_LRU))), \
        "mem_contract profile invariant")

#define MEM_CLIENT_CHECK(prof, life, minb, tgtb, maxb, stpb, flg, hdrb, pfs) \
    MEM_CONTRACT_STATIC_CHECK(prof, life, minb, tgtb, maxb, stpb, flg); \
    _Static_assert((((hdrb) & 3u) == 0u) && \
        (((prof) != MEM_PROFILE_STEPPED && (prof) != MEM_PROFILE_CONTINUOUS) || ((pfs) != 0u)), \
        "mem_client_desc invariant: 4B-aligned hdr & non-zero pf_stage for elastic")

/* #1360 IoC client surface (2-3 calls: mem_bind_client / mem_need / optional mem_miss). */
typedef void (*mem_rebind_fn)(void *base, uint32_t granted_bytes, void *ctx);

typedef struct mem_client_desc_s {
    mem_contract_t contract;
    uint32_t       fixed_hdr_bytes;
    uint32_t       elem_bytes;
    uint32_t       grow_quantum;
    uint32_t       disk_max_bytes;
    mem_rebind_fn  on_rebind;
    void          *ctx;
    uint16_t       client_id;
    uint8_t        pf_stage;
    uint8_t        domain;
    uint8_t        base_prio;
    uint8_t        reserved[3];
} mem_client_desc_t;

uint32_t               mem_bind_client(mem_handle_t *h, const mem_client_desc_t *desc);
void                  *mem_need(mem_handle_t *h, uint32_t need_elems);
void                   mem_miss(mem_handle_t *h);
uint32_t               mem_step_grow(mem_handle_t *h, uint32_t delta_bytes, uint32_t owner_id, uint8_t bump_prio);
uint32_t               mem_elastic_bind(const mem_handle_t *h, uint16_t client_id, uint8_t pf_stage, uint8_t base_prio);
uint32_t               mem_elastic_unbind(const mem_handle_t *h);
uint32_t               mem_elastic_snapshot(mem_elastic_stat_t *out, uint32_t cap);
uint32_t               mem_ensure(mem_handle_t *h, uint32_t need_bytes);
uint32_t               mem_map_end(void);
uint32_t               mem_frame_leak_count(void);
const mem_oom_fault_t *mem_last_oom_fault(void);

/* #1293 Slice 1: stock 22 MiB tag-cache unused per-map middle gap reclamation
 * (tag_data grows bottom-up from tag_base; structure_bsps pack top-down from tag_base + 22 MiB). */
typedef struct mem_bsp_span_s {
    uint32_t addr;
    uint32_t size;
} mem_bsp_span_t;

void     mem_tag_tail_calc_gap(uint32_t tag_base, uint32_t tag_size, const mem_bsp_span_t *bsps, uint32_t bsp_cnt, uint32_t *out_lo, uint32_t *out_hi);
uint32_t mem_tag_tail_register_ex(uint32_t tag_base, uint32_t tag_size, const mem_bsp_span_t *bsps, uint32_t bsp_cnt);
void     mem_tag_tail_evacuate(void);
void     mem_tag_tail_register(void);

/* #1380: Thin branchless Ring-0 OXOS MM v2 bridge (ordinal 453) & 64MB SIM pressure helper */
void     mm_bridge_attach(const oxos_mm_v2_api_t *api);
void     mem_v2_boot_attach(void);
const oxos_mm_v2_api_t *mem_v2_api_get(void);
uint32_t mem_bind_client_v2(uint32_t *h, const oxos_mm_contract_t *c, uint32_t init_b);
void     mem_unbind_client_v2(uint32_t h);
uint32_t mem_need_v2(uint32_t h, uint32_t live_b);
uint32_t mem_shrink_sync_v2(uint32_t need_b, uint8_t max_prio);
int      mem_disk_store_v2(uint32_t h, uint32_t key, const void *buf, uint32_t len);
uint32_t mem_disk_fetch_v2(uint32_t h, uint32_t key, void *dst, uint32_t cap);
uint32_t mem_unaccounted_v2(void);
void     mem_zram_stats_v2(oxos_zram_stats_t *out);
uint32_t mem_sim64_pressure_pg(uint32_t est_rel_kb);

/* #1379: Standardized Z:\h720_lru.dat 4 KiB-sector-aligned disk LRU slab,
 * layered beneath always-on Tier-1 XCRSWAP (@453 oxos_mm_v2_api_t). */
#define MEM_ZLRU_SLOT_BYTES   4096u
#define MEM_ZLRU_MAX_SLOTS    1024u  /* 4 MiB fixed-slot Z:\h720_lru.dat slab */
#define MEM_ZLRU_MAX_CLIENTS  16u
#define MEM_ZLRU_CLIENT_ALL   0xFFFFu
#define MEM_ZLRU_TIER_NONE    0u
#define MEM_ZLRU_TIER_XCR     1u     /* Tier 1: always-on XCRSWAP (@453) */
#define MEM_ZLRU_TIER_DISK    2u     /* Tier 2: Z:\h720_lru.dat 4 KiB disk slab */

typedef struct mem_zlru_io_s {
    int (*write_4k)(uint32_t slot_idx, const void *buf4k, void *ctx);
    int (*read_4k)(uint32_t slot_idx, void *buf4k, void *ctx);
    void *ctx;
} mem_zlru_io_t;

typedef struct mem_zlru_stats_s {
    uint16_t used_slots;
    uint16_t free_slots;
    uint32_t max_slots;
    uint32_t disk_slots;
    uint32_t disk_bytes;
    uint32_t xcr_spills;
    uint32_t disk_spills;
    uint32_t xcr_hits;
    uint32_t disk_hits;
    uint32_t crc_fails;
    uint32_t evict_drops;
} mem_zlru_stats_t;

void     mem_zlru_set_io(const mem_zlru_io_t *io);
int      mem_zlru_register(uint16_t client_id, uint32_t max_slots);
int      mem_zlru_spill(uint16_t client_id, uint32_t key, const void *buf, uint32_t len);
uint32_t mem_zlru_reload(uint16_t client_id, uint32_t key, void *dst, uint32_t cap);
uint32_t mem_zlru_evict_sync(uint16_t client_id, uint32_t target_free_slots);
void     mem_zlru_stats(mem_zlru_stats_t *out);
void     mem_zlru_reset(void);

#ifdef TELEM
extern uint32_t mem_inj_mode;
extern uint32_t mem_drill_req;
extern uint32_t mem_drill_res[8];
#endif

#endif /* H7_MEMORY_H */
