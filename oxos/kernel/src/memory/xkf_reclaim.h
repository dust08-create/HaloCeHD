/* SPDX-License-Identifier: GPL-2.0-only
 * oxos/kernel/src/memory/xkf_reclaim.h - Boot-time conditional 4 KB page reclaim (.xkf_exfat, .xkf_vdvd, .xkf_dvd) (#1413)
 * Pure C99/C++ header shared by OXOS kernel (memory/init.cpp) and host unit tests (tools/hosttest/oxos_bespoke_reclaim_test.go).
 */
#ifndef OXOS_XKF_RECLAIM_H
#define OXOS_XKF_RECLAIM_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define OXOS_PAGE_SIZE      4096u
#define OXOS_PAGE_MASK      (OXOS_PAGE_SIZE - 1u)
#define OXOS_XKF_MAX_PAGES  64u

#define OXOS_XKF_BIT_EXFAT  (1u << 0)
#define OXOS_XKF_BIT_VDVD   (1u << 1)
#define OXOS_XKF_BIT_DVD    (1u << 2)

typedef int (*oxos_free_page_fn)(uint32_t va);

typedef struct {
    uintptr_t start_va;
    uintptr_t end_va;
} oxos_xkf_range_t;

/* Validates 4 KB alignment, checks active guard, and hands unused .xkf_* pages back to the physical pool.
 * Returns number of 4 KB pages reclaimed (0 if *guard_flag != 0), or -1 on invalid/unaligned bounds or callback error. */
static inline int oxos_reclaim_xkf_region(uintptr_t start_va, uintptr_t end_va,
                                          volatile uint8_t *guard_flag,
                                          oxos_free_page_fn free_page_cb)
{
    if (!guard_flag || !free_page_cb) return -1;
    if (*guard_flag != 0u) return 0; /* subsystem active: keep resident */
    if (start_va == 0u || end_va <= start_va) return -1;
    if ((start_va & OXOS_PAGE_MASK) != 0u || (end_va & OXOS_PAGE_MASK) != 0u)
        return -1;

    uint32_t pages = (uint32_t)((end_va - start_va) >> 12);
    if (pages > OXOS_XKF_MAX_PAGES) return -1; /* sanity bound (max 256 KB per .xkf_* section) */

    *guard_flag = 0u; /* lock disabled before unmapping */
    uint32_t reclaimed = 0u;
    for (uint32_t i = 0u; i < pages; ++i) {
        uint32_t va = (uint32_t)(start_va + (i << 12));
        if (free_page_cb(va) != 0) return -1;
        reclaimed++;
    }
    return (int)reclaimed;
}

/* Computes active subsystem guards for all 4 supported boot media (FATX HDD, exFAT HDD, .iso vDVD, retail DVD).
 * Dashboard launches keep vDVD and DVD resident so a dashboard can still launch any disc or ISO. */
static inline void oxos_xkf_select_active(uint8_t is_exfat_disk, uint8_t is_vdvd_mounted,
                                          uint8_t is_dvd_boot, uint8_t is_dashboard,
                                          uint8_t *out_has_exfat, uint8_t *out_has_vdvd,
                                          uint8_t *out_has_dvd)
{
    if (out_has_exfat) *out_has_exfat = is_exfat_disk ? 1u : 0u;
    if (out_has_vdvd)  *out_has_vdvd  = (is_vdvd_mounted || is_dashboard) ? 1u : 0u;
    if (out_has_dvd)   *out_has_dvd   = (is_dvd_boot || is_vdvd_mounted || is_dashboard) ? 1u : 0u;
}

/* Verifies that every non-empty range is 4 KB aligned and pairwise page-disjoint (zero page-aliasing).
 * Returns 1 if valid & disjoint, 0 on any alignment violation or overlap. */
static inline int oxos_xkf_regions_disjoint(const oxos_xkf_range_t *ranges, uint32_t count)
{
    if (!ranges) return 0;
    for (uint32_t i = 0u; i < count; ++i) {
        if (ranges[i].start_va == 0u && ranges[i].end_va == 0u) continue;
        if (ranges[i].end_va <= ranges[i].start_va) return 0;
        if ((ranges[i].start_va & OXOS_PAGE_MASK) != 0u || (ranges[i].end_va & OXOS_PAGE_MASK) != 0u)
            return 0;
        for (uint32_t j = i + 1u; j < count; ++j) {
            if (ranges[j].start_va == 0u && ranges[j].end_va == 0u) continue;
            if (ranges[i].start_va < ranges[j].end_va && ranges[j].start_va < ranges[i].end_va)
                return 0;
        }
    }
    return 1;
}

#ifdef __cplusplus
}
#endif

#endif /* OXOS_XKF_RECLAIM_H */
