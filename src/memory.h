/* memory.h -- L1 `memory` runtime interface (#477, backbone.md S3.2).
 * Layered cleanly over src/mem_contract.h (which stays untouched for
 * tools/hosttest/mem_contract_test.go ABI pinning).
 */
#ifndef H7_MEMORY_H
#define H7_MEMORY_H

#include "mem_contract.h"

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
uint32_t           mem_resize(mem_handle_t *h, uint32_t new_target_bytes);
void               mem_release(mem_handle_t *h);
void               mem_arena_sweep(void);
void               mem_frame_tick(void);
const mem_stats_t *mem_stat_current(void);
const mem_stats_t *gpu_arena_stat_current(void);
uint32_t           mem_pressure_active(void);
uint32_t           mem_arena_free_bytes(void);
uint32_t           mem_arena_free_min_bytes(void);

#ifdef TELEM
extern uint32_t mem_inj_mode;
extern uint32_t mem_drill_req;
extern uint32_t mem_drill_res[8];
#endif

#endif /* H7_MEMORY_H */
