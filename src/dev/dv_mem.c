/* dv_mem.c - dev and playtest-only memory (memory module; TELEM and PLAYTEST builds only: the release has none of it, 0 bytes, D-arch-151).
 * #included by occ.c before fr.c. Every allocation made by dev or playtest code goes through here, so one counter is the exact live
 * size of everything a release build would not have (D-arch-136: the dev-only allocators are one baseline class; #466, slice B of #443):
 *
 *   dv_mem  live bytes of dev / playtest memory, as the kernel rounds them: a pool block of one page or more and every contiguous block
 *           whole pages, a smaller pool block to 16 bytes; the GUARD canary padding of every fr_* allocation (dev or not) and the
 *           reserved crash pages (telem's KBC page, pt_crash.c's record page) are counted too.
 *   dv_img  the dev image's extra bytes over the release image = CAVE_SIZE - CAVE_SIZE_REL, stored once by 10_core_hooks.asm (the value m64_boot
 *           already receives).
 *
 * dv_pool_alloc(n) / dv_contig_alloc(n, lo, hi, align, prot) / dv_contig_free(va, n) / dv_page_alloc(phys) are the whole interface. A dev site never
 * names a kernel allocator (gate alloc check: src/dev and src/playtest have no baseline). Where each dev allocator lives: docs/modules/memory.md.
 * FLIGHTREC (telem): the calls go through the tracking layer below (fr_pool_alloc / fr_contig_alloc: the allocation table, GUARD canaries,
 * mem64's wall), tagged dev with m64_dev; dv_mem is booked there, next to m64_dev_bytes (tests/emu_mem64.py proves the two ledgers agree).
 * Other flavours (playtest, ptagent): the stock import slots directly, booked here.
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
#ifdef FLIGHTREC
extern u32 m64_dev;
static void dv_dev(s32 b, u32 pool)             /* a dev booking of b bytes (< 0: a credit): dv_mem, then mem64's wall when it is up */
{
    u32 n = b < 0 ? (u32)-b : (u32)b;
    if (pool) n = dv_pool_sz(n);
    dv_book(b < 0 ? -(s32)n : (s32)n);
    if (m64_on) m64_account(1, b, pool);
}
#define FR_MEM_N 256u
struct fr_mem { u32 va, bytes, base, kind; };
static struct fr_mem fr_mem[FR_MEM_N];
u32 fr_mem_used[2], fr_mem_peak[2], fr_mem_live, fr_mem_overflow;

#define FR_CANARY 0xF17ECAFEu
static u32 fr_track(u32 va, u32 n, u32 kind, u32 base)
{ DEV_SCOPE();
    u32 i;
    if (!va) return 0;
    for (i = 0; i < FR_MEM_N; i++) if (!fr_mem[i].va) {
        fr_mem[i].va = va; fr_mem[i].base = base; fr_mem[i].bytes = n; fr_mem[i].kind = kind;
        kind &= 0x101u; fr_mem[i].kind = kind; kind &= 1u;   /* bit 8 = dev memory (mem64 accounting) */
        fr_mem_used[kind] += n + 2u*(va-base); if (fr_mem_used[kind] > fr_mem_peak[kind]) fr_mem_peak[kind] = fr_mem_used[kind];
        fr_mem_live++;
#ifdef GUARD
        *(u32 *)(va-4u) = FR_CANARY; *(u32 *)(va+n) = FR_CANARY;
#endif
        return 1;
    }
    fr_mem_overflow++;
#ifdef GUARD
    fr_assert(0xFFFF0001u,va,n);
#endif
    return 0;
}
#ifdef GUARD
static void fr_check_word(u32 id, u32 addr)
{
    u32 value = *(volatile u32 *)addr;
    if (value != FR_CANARY) fr_assert(id,addr,value);
}
static void fr_check_mem(struct fr_mem *m)
{
    if (!m->va) return;
    fr_check_word(m->va,m->va-4u); fr_check_word(m->va,m->va+m->bytes);
}
#endif
void *WS_STDCALL fr_pool_alloc(u32 n)
{
    u32 base, va, pad = 0;
#ifdef GUARD
    pad = 32u;
#endif
    u32 dev = m64_is_dev();
    if (!n || n > 0x7FFFFFFFu - 2u*pad) return 0;
    dv_dev((s32)(dev ? n+2u*pad : 2u*pad), 1);                         /* dv_mem, and the wall gives the dev part back first */
    base = (u32)(*(void *(WS_STDCALL **)(u32))0x1D66A0)(n+2u*pad);
    if (!base) { dv_dev(-(s32)(dev ? n+2u*pad : 2u*pad), 1); m64_failed(dev); }
    else if (m64_on && !dev) m64_account(0, (s32)n, 1);
    if (!base) return 0;
    va = base+pad;
    if (!fr_track(va,n,dev ? 0x100u : 0u,base)) {
#ifdef GUARD
        (*(void (WS_STDCALL **)(u32))0x1D677C)(base); return 0;
#endif
    }
    return (void *)va;
}
u32 WS_STDCALL fr_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot)
{
    u32 base, va, pad = 0;
#ifdef GUARD
    pad = align > 0x1000u ? align : 0x1000u;
    if (pad & (pad-1u)) return 0;
#endif
    u32 dev = m64_is_dev(), pg = (n+0xFFFu) & ~0xFFFu;
    if (!n || n > 0x7FFFFFFFu-2u*pad) return 0;
    dv_dev((s32)(dev ? pg+2u*pad : 2u*pad), 0);
    base = (*(u32 (WS_STDCALL **)(u32,u32,u32,u32,u32))0x1D6728)(n+2u*pad,lo,hi,align,prot);
    if (!base) { dv_dev(-(s32)(dev ? pg+2u*pad : 2u*pad), 0); m64_failed(dev); }
    else if (m64_on && !dev) m64_account(0, (s32)pg, 0);
    if (!base) return 0;
    va = base+pad;
    if (!fr_track(va,n,dev ? 0x101u : 1u,base)) {
#ifdef GUARD
        (*(void (WS_STDCALL **)(u32))0x1D66DC)(base); return 0;
#endif
    }
    return va;
}
static u32 fr_untrack(u32 va, s32 *dev_b, s32 *mod_b)
{ DEV_SCOPE();
    u32 i, base, k, pad, n;
    *dev_b = *mod_b = 0;
    for (i = 0; i < FR_MEM_N; i++) if (fr_mem[i].va == va && va) {
#ifdef GUARD
        fr_check_mem(&fr_mem[i]); memset((void *)va,0xDD,fr_mem[i].bytes);
#endif
        k = fr_mem[i].kind; base = fr_mem[i].base; pad = 2u*(va-base); n = fr_mem[i].bytes;
        if (k & 1u) n = (n+0xFFFu) & ~0xFFFu;
        if (k & 0x100u) *dev_b = (s32)(n+pad); else { *dev_b = (s32)pad; *mod_b = (s32)n; }   /* what the wrapper booked */
        fr_mem_used[k & 1u] -= fr_mem[i].bytes + pad; fr_mem[i].va = 0; fr_mem_live--; return base;
    }
    return va; /* kernel / Halo-owned pointers can pass through framebuffer fallback frees */
}
static void fr_unbook(s32 dev_b, s32 mod_b, u32 pool)   /* after the kernel free: the wall takes the dev part back */
{
    if (m64_on && mod_b) m64_account(0, -mod_b, pool);
    if (dev_b) dv_dev(-dev_b, pool);
}
void WS_STDCALL fr_pool_free(u32 va) { s32 d, m; va=fr_untrack(va,&d,&m); (*(void (WS_STDCALL **)(u32))0x1D677C)(va); fr_unbook(d,m,1); }
void WS_STDCALL fr_contig_free(u32 va) { s32 d, m; va=fr_untrack(va,&d,&m); (*(void (WS_STDCALL **)(u32))0x1D66DC)(va); fr_unbook(d,m,0); }

void *WS_STDCALL dv_pool_alloc(u32 n) { void *p; m64_dev++; p = fr_pool_alloc(n); m64_dev--; return p; }
u32 WS_STDCALL dv_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot)
{ u32 p; m64_dev++; p = fr_contig_alloc(n, lo, hi, align, prot); m64_dev--; return p; }
void WS_STDCALL dv_contig_free(u32 va, u32 n) { (void)n; fr_contig_free(va); }   /* (the table knows the size) */
#else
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
#endif
/* the crash record page (telem.c tl_kbc_arm, pt_crash.c pc_page_arm): one page at a fixed physical address, through the kernel export (never the slot, so
 * mem64's ledger does not see it; mem64 hands the wall chunk back around it, m64_kbc). Cached RW, 4 KB aligned. 0 = the kernel refused. */
u32 WS_STDCALL dv_fixed_alloc(u32 n, u32 phys)                      /* the same for n bytes (a multiple of 4 KB): the dw arena (#670), 4 MB at 76 MB */
{
    u32 va;
    void *f = kx_export(166);                                      /* MmAllocateContiguousMemoryEx */
    if ((u32)f == 0x80010000u) return 0;                           /* (an absent export has RVA 0: the emulator's table) */
    va = ((u32 (WS_STDCALL *)(u32, u32, u32, u32, u32))f)(n, phys, phys + n - 1u, 0x1000u, 4u);
    if (va) dv_book((s32)n);
    return va;
}
u32 WS_STDCALL dv_page_alloc(u32 phys) { return dv_fixed_alloc(0x1000u, phys); }
#pragma GCC pop_options
#endif
