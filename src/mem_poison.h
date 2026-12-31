/* mem_poison.h -- compile-time raw allocator poison guard (#1153/#1380/#1490).
 * Only src/memory.c (H720_MEM_MANAGER_IMPL), src/dev/dv_mem.c (H720_DEV_MEM_IMPL), the mm_v2 bridge / hosttests
 * (MM_V2_BRIDGE_IMPL, H7_MM_HOSTTEST, H7_DEV_ALLOC_IMPL) and temporary grandfathered TUs listed in
 * tools/h7/data/mem_exceptions.tsv (H720_MEM_LEGACY_EXEMPT; currently none) may opt out.
 * In the occ.c unity build memory.h is first included by occ.c, so the poison applies to the whole unity TU;
 * memory.c / dv_mem.c defining their macro matters when they are compiled on their own (hosttests). */
#ifndef H7_MEM_POISON_H
#define H7_MEM_POISON_H

#if defined(__GNUC__) && !defined(H720_MEM_MANAGER_IMPL) && !defined(H720_DEV_MEM_IMPL) && \
    !defined(H720_MEM_LEGACY_EXEMPT) && !defined(MM_V2_BRIDGE_IMPL) && !defined(H7_MM_HOSTTEST) && \
    !defined(H7_DEV_ALLOC_IMPL)
#pragma GCC poison malloc calloc realloc \
    MmAllocateContiguousMemory MmAllocateContiguousMemoryEx MmAllocateSystemMemory \
    ExAllocatePool ExAllocatePoolWithTag NtAllocateVirtualMemory
#endif

#endif /* H7_MEM_POISON_H */