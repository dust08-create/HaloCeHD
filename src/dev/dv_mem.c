/* dv_mem.c - dev and playtest-only memory (memory module; dev and playtest builds only: the release has none of it, 0 bytes, D-arch-151).
 * #included by occ.c. Every allocation made by dev or playtest code goes through here, so one counter is the exact live
 * size of everything a release build would not have (D-arch-136: the dev-only allocators are one baseline class; #466, slice B of #443);
 * it is the accounting of the 10 MB dev-region rule (D-arch-237; #736 removed the flight recorder's allocation table and mem64's wall, this counter was already the booking):
 *
 *   dv_mem  live bytes of dev / playtest memory, as the kernel rounds them: a pool block of one page or more and every contiguous block
 *           whole pages, a smaller pool block to 16 bytes.
 *   dv_img  the dev image's extra bytes over the release image = CAVE_SIZE - CAVE_SIZE_REL, stored once by 10_core_hooks.asm.
 *
 * dv_pool_alloc(n) / dv_contig_alloc(n, lo, hi, align, prot) / dv_contig_free(va, n) are the whole interface. A dev site never
 * names a kernel allocator (gate alloc check: src/dev and src/playtest have no baseline). Where each dev allocator lives: docs/modules/memory.md.
 * The stock import slots are called directly and booked here.
 * Counter updates on allocation, not loops: no MMX / SSE (the target pragma keeps the compiler off them: asm calls this without a state save). */
#if defined(TELEM) || defined(PLAYTEST)
#ifndef WS_STDCALL
#define WS_STDCALL __attribute__((stdcall))
#endif
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("no-tree-vectorize")
u32 dv_mem, dv_img;
#define DV_PG(n) (((n) + 0xFFFu) & ~0xFFFu)
u32 dv_pool_sz(u32 n) { return n >= 0xFF0u ? DV_PG(n) : (n + 15u) & ~15u; }   /* pool: whole pages from ~1 page (mem64's rounding of the same call) */
static void dv_book(s32 d) { if (d) __atomic_fetch_add(&dv_mem, (u32)d, __ATOMIC_RELAXED); }   /* DPC-safe; a credit wraps back exactly */
/* #706: the kernel free-page low-water (dev only, 0 release bytes): dv_avail_min = the fewest available pages ever seen, dv_avail_now the last sample, dv_avail_n the samples.
 * Sampled every Present (telem_net_tick), in every xl datagram (the receive DPC, so during loads); the low-water between two samples is not seen (peak = 128 MB - 4 KB x dv_avail_min - dev bytes). */
u32 dv_avail_min = 0xFFFFFFFFu, dv_avail_now, dv_avail_n, dv_avail_tot;
void dv_avail_sample(void)
{
    u32 mm[9], i;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = 36u;
    if (((s32 (WS_STDCALL *)(u32 *))kx_export(181))(mm) < 0 || !mm[1]) return;   /* MmQueryStatistics: mm[1] total pages, mm[2] available pages */
    dv_avail_tot = mm[1]; dv_avail_now = mm[2]; dv_avail_n++;
    if (mm[2] < dv_avail_min) dv_avail_min = mm[2];
}
void *WS_STDCALL dv_pool_alloc(u32 n)
{
    void *p = (*(void *(WS_STDCALL **)(u32))0x1D66A0)(n);          /* ExAllocatePool */
    if (p) dv_book((s32)dv_pool_sz(n));
    return p;
}
u32 WS_STDCALL dv_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot)
{
    u32 va = (*(u32 (WS_STDCALL **)(u32, u32, u32, u32, u32))0x1D6728)(n, lo, hi, align, prot);   /* MmAllocateContiguousMemoryEx */
    if (va) dv_book((s32)DV_PG(n));
    return va;
}
void WS_STDCALL dv_contig_free(u32 va, u32 n)                       /* n = the size allocated (the caller keeps it) */
{
    (*(void (WS_STDCALL **)(u32))0x1D66DC)(va);                    /* MmFreeContiguousMemory */
    dv_book(-(s32)DV_PG(n));
}
#pragma GCC pop_options
#endif
