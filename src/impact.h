/* impact.h - #1298 S1: unified owner-ratified visual/gameplay impact table (module: governor).
 *
 * Shared read-only rating table driving BOTH src/gov.c load-shedding weight (v + g, 0..7)
 * and src/memory.c elastic eviction priority (10 = lossless steal-first, 55..205 = levers,
 * 250 = MEM_PRIO_EMERGENCY_KEEP right before #1295 swap, 255 = MEM_PRIO_FIXED).
 */
#ifndef H7_IMPACT_H
#define H7_IMPACT_H

#ifdef H7_IMPACT_HOSTTEST
#include <stdint.h>
typedef uint8_t  u8;
typedef uint32_t u32;
#endif

#define IMP_MEM_PRIO_EMERGENCY_KEEP 250u /* last resort right before #1295 swap */
#define IMP_MEM_PRIO_FIXED          255u /* unstealable */

enum impact_id {
    IMP_MEM_LOSSLESS = 0, /* offscreen/distant mip trim, tag-tail/sound-tail (0,0) */
    IMP_LR_DEC,           /* (1, 0) -> 1 */
    IMP_LR_ODT,           /* (2, 1) -> 3 */
    IMP_LR_PTL,           /* (3, 0) -> 3 */
    IMP_LR_FXRES,         /* #1298: (3, 0) -> 3 (owner-ratified 2026-12-25) */
    IMP_LR_TFILT,         /* #1286: (4, 0) -> 4 (owner-ratified 2026-12-25) */
    IMP_LR_RAD,           /* (3, 2) -> 5 */
    IMP_LR_AI,            /* (3, 2) -> 5 */
    IMP_LR_TL,            /* (4, 2) -> 6 */
    IMP_LR_RES,           /* (5, 2) -> 7 */
    IMP_MEM_MIP_VIS,      /* #1292: emergency visible Mip 0/1 ceiling -> 250 */
    IMP_COUNT
};

typedef struct {
    u8 visual;    /* 0..5 */
    u8 gameplay;  /* 0..2 */
    u8 flags;     /* bit0 = lossless, bit1 = emergency_keep */
} impact_entry_t;

#define IMP_F_LOSSLESS  0x01u
#define IMP_F_EMERGENCY 0x02u

static const impact_entry_t g_impact_tab[IMP_COUNT] = {
    [IMP_MEM_LOSSLESS] = { 0u, 0u, IMP_F_LOSSLESS  }, /* weight 0, mem_prio  10 */
    [IMP_LR_DEC]       = { 1u, 0u, 0u              }, /* weight 1, mem_prio  55 */
    [IMP_LR_ODT]       = { 2u, 1u, 0u              }, /* weight 3, mem_prio 105 */
    [IMP_LR_PTL]       = { 3u, 0u, 0u              }, /* weight 3, mem_prio 105 */
    [IMP_LR_FXRES]     = { 3u, 0u, 0u              }, /* weight 3, mem_prio 105 */
    [IMP_LR_TFILT]     = { 4u, 0u, 0u              }, /* weight 4, mem_prio 130 */
    [IMP_LR_RAD]       = { 3u, 2u, 0u              }, /* weight 5, mem_prio 155 */
    [IMP_LR_AI]        = { 3u, 2u, 0u              }, /* weight 5, mem_prio 155 */
    [IMP_LR_TL]        = { 4u, 2u, 0u              }, /* weight 6, mem_prio 180 */
    [IMP_LR_RES]       = { 5u, 2u, 0u              }, /* weight 7, mem_prio 205 */
    [IMP_MEM_MIP_VIS]  = { 5u, 2u, IMP_F_EMERGENCY }, /* weight 7, mem_prio 250 */
};

static inline u8 impact_gov_weight(u32 id)
{
    if (id >= IMP_COUNT) return 7u;
    return (u8)(g_impact_tab[id].visual + g_impact_tab[id].gameplay);
}

static inline u8 impact_mem_prio(u32 id)
{
    const impact_entry_t *e;
    u32 p;
    if (id >= IMP_COUNT) return IMP_MEM_PRIO_EMERGENCY_KEEP;
    e = &g_impact_tab[id];
    if (e->flags & IMP_F_EMERGENCY) return IMP_MEM_PRIO_EMERGENCY_KEEP;
    if (e->flags & IMP_F_LOSSLESS)  return 10u;
    p = 30u + (u32)(e->visual + e->gameplay) * 25u;
    return (p >= IMP_MEM_PRIO_EMERGENCY_KEEP) ? (IMP_MEM_PRIO_EMERGENCY_KEEP - 1u) : (u8)p;
}

#endif
