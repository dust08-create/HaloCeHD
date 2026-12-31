/* dv_mem.c - dev and playtest-only memory (memory module; dev and playtest builds only: the release has none of it, 0 bytes, D-arch-151).
 * #included by occ.c. Every allocation made by dev or playtest code goes through here, so one counter is the exact live
 * size of everything a release build would not have (D-arch-136: the dev-only allocators are one baseline class; #466, slice B of #443);
 * it is the accounting of the 10 MB dev-region rule (D-arch-237; #736 removed the flight recorder's allocation table and mem64's wall, this counter was already the booking):
 *
 *   dv_mem  live bytes of dev / playtest memory, as the kernel rounds them: a pool block of one page or more and every contiguous block
 *           whole pages, a smaller pool block to 16 bytes.
 *   dv_img  the dev image's extra bytes over the release image = CAVE_SIZE - CAVE_SIZE_REL, stored once by 10_core_hooks.asm.
 *
 *   dv_refused  allocations refused because they would pass the cap (below).
 *
 * dv_pool_alloc(n) / dv_contig_alloc(n, lo, hi, align, prot) / dv_contig_free(va, n) are the whole interface. A dev site never
 * names a kernel allocator (gate alloc-dev: every dev-only site, in src/dev, src/playtest or under TELEM / PLAYTEST in a shared file,
 * has no baseline); dv_kmem below is the one region-setup function that does. Where each dev allocator lives: docs/modules/memory.md.
 * THE CAP (D-arch-237, D-proc-232 Q4): the dev region is DV_CAP bytes (-DDV_CAP from src/recipe/memory.tsv dev_region_bytes), the static dev image
 * (dv_img) counted inside it. An allocation that would take dv_mem past DV_CAP - dv_img gets 0 / NULL (no kernel call) and counts in dv_refused.
 * Counter updates on allocation, not loops: no MMX / SSE (the target pragma keeps the compiler off them: asm calls this without a state save). */
#if defined(TELEM) || defined(PLAYTEST)
#ifndef DV_CAP
#error DV_CAP missing: the build gives the dev region size (src/recipe/memory.tsv dev_region_bytes) as -DDV_CAP
#endif
#ifndef WS_STDCALL
#define WS_STDCALL __attribute__((stdcall))
#endif
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("no-tree-vectorize")
u32 dv_mem, dv_img, dv_refused;
#define DV_PG(n) (((n) + 0xFFFu) & ~0xFFFu)
u32 dv_pool_sz(u32 n) { return n >= 0xFF0u ? DV_PG(n) : (n + 15u) & ~15u; }   /* pool: whole pages from ~1 page */
static void dv_book(s32 d) { if (d) __atomic_fetch_add(&dv_mem, (u32)d, __ATOMIC_RELAXED); }   /* DPC-safe; a credit wraps back exactly */
/* #706: the kernel free-page low-water (dev only, 0 release bytes): dv_avail_min = the fewest available pages ever seen, dv_avail_now the last sample, dv_avail_n the samples.
 * Sampled every Present (telem_net_tick), in every xl datagram (the receive DPC, so during loads); the low-water between two samples is not seen (peak = 128 MB - 4 KB x dv_avail_min - dev bytes). */
u32 dv_avail_min = 0xFFFFFFFFu, dv_avail_now, dv_avail_n, dv_avail_tot;
void dv_avail_sample(void)
{
    u32 mm[9], i;
    u32 now_pg, min_pg;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = 36u;
    if (((s32 (WS_STDCALL *)(u32 *))kx_export(181))(mm) < 0 || !mm[1]) return;   /* MmQueryStatistics: mm[1] total pages, mm[2] available pages */
    now_pg = mm[2] + (mem_arena_free_bytes() >> 12);
    min_pg = mm[2] + (mem_arena_free_min_bytes() >> 12);
    dv_avail_tot = mm[1]; dv_avail_now = now_pg; dv_avail_n++;
    if (min_pg < dv_avail_min) dv_avail_min = min_pg;
}
/* The cap: book sz bytes if dv_mem + sz stays within DV_CAP - dv_img, else count a refusal. A compare-exchange loop: the receive DPC allocates too. */
static u32 dv_take(u32 sz)
{
    u32 lim = dv_img < (u32)DV_CAP ? (u32)DV_CAP - dv_img : 0u;
    u32 cur = __atomic_load_n(&dv_mem, __ATOMIC_RELAXED);
    do {
        if (sz > lim || cur > lim - sz) { __atomic_fetch_add(&dv_refused, 1u, __ATOMIC_RELAXED); return 0; }
    } while (!__atomic_compare_exchange_n(&dv_mem, &cur, cur + sz, 1, __ATOMIC_RELAXED, __ATOMIC_RELAXED));
    return 1;
}
/* The one region-setup function (gate alloc-dev, class region-setup): the only place of dev or playtest code that names a kernel allocator. */
static u32 dv_kmem(u32 pool, u32 n, u32 lo, u32 hi, u32 align, u32 prot)
{
    if (pool) return (u32)(*(void *(WS_STDCALL **)(u32))0x1D66A0)(n);                                 /* ExAllocatePool */
    return (*(u32 (WS_STDCALL **)(u32, u32, u32, u32, u32))0x1D6728)(n, lo, hi, align, prot);        /* MmAllocateContiguousMemoryEx */
}
void *WS_STDCALL dv_pool_alloc(u32 n)
{
    u32 sz = dv_pool_sz(n), p;
    if (sz < n) { __atomic_fetch_add(&dv_refused, 1u, __ATOMIC_RELAXED); return 0; }   /* (the rounding wrapped: a refusal too) */
    if (!dv_take(sz)) return 0;
    p = dv_kmem(1u, n, 0, 0, 0, 0);
    if (!p) dv_book(-(s32)sz);                                     /* (rolled back: dv_mem was over-booked by sz for this short window, so a racing allocation near the cap can be refused once) */
    return (void *)p;
}
void WS_STDCALL dv_pool_free(void *p, u32 n)                       /* n = the size allocated (the caller keeps it) */
{
    if (!p) return;
    (*(void (WS_STDCALL **)(void *))0x1D677Cu)(p);                 /* ExFreePool */
    dv_book(-(s32)dv_pool_sz(n));
}
u32 WS_STDCALL dv_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot)
{
    u32 sz = DV_PG(n), va, req_hi = hi;
    if (sz < n) { __atomic_fetch_add(&dv_refused, 1u, __ATOMIC_RELAXED); return 0; }
    if (!dv_take(sz)) return 0;
    if (hi > 0x04FFFFFFu) hi = 0x04FFFFFFu;                        /* #1335/#1381: keep top 48 MiB unfragmented for elastic fb_pool */
    va = dv_kmem(0, n, lo, hi, align, prot);
    if (!va) {                                                     /* #95: release idle MEM_ZONE_GENERAL chunks hoarded below 0x04FFFFFF */
        mem_trim_all_idle();
        va = dv_kmem(0, n, lo, hi, align, prot);
        if (!va && req_hi > hi) va = dv_kmem(0, n, lo, req_hi, align, prot);
    }
    if (!va) dv_book(-(s32)sz);                                    /* (rolled back: the same brief over-booking as dv_pool_alloc) */
    return va;
}
void WS_STDCALL dv_contig_free(u32 va, u32 n)                       /* n = the size allocated (the caller keeps it) */
{
    (*(void (WS_STDCALL **)(u32))0x1D66DC)(va);                    /* MmFreeContiguousMemory */
    dv_book(-(s32)DV_PG(n));
}
#pragma GCC pop_options
#endif
