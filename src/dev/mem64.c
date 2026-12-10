/* stock 64 MB memory simulation on the 128 MB dev console (FLIGHTREC builds only = telem / study; release, playtest and
 * ptagent have none of it: no bytes, no symbols, no ini key).
 *
 * ini mem64=1 (read once at kernel_init; written back on every ini save while m64_req != 0, so the HW job clears it in a finally):
 * m64_boot (after patch_mem_limit_signature widened the kernel's contiguous limit, BEFORE fb_pool_init and before Halo's main makes its
 * four fixed XPhysicalAlloc blocks) holds a WALL of 64 KB contiguous chunks (upper 64 MB first, then anywhere) so that
 *
 *        wall + dev = TotalPhysicalPages - budget            (budget = m64_kb, default 65536 KB = the stock console)
 *
 * i.e. free + everything in use except dev memory = the budget: Halo, the kernel, the XDK libraries and our own workload pools see a
 * stock memory budget; MmQueryStatistics / GlobalMemoryStatus report the real free pages (= the budget's free pages). DEV memory
 * (idea, memory side) is taken out of the wall, never out of the budget: an allocation made inside a dev CPU scope
 * (dev_depth) or under m64_dev (asm / boot sites), GUARD canary padding, the dev cave's extra image pages (CAVE_SIZE - the release
 * cave) and the KBC crash page. Each dev allocation releases wall chunks first (m64_dev_add) and gives them back on free.
 * Granularity: the wall is rounded UP to whole chunks, so the game sees at most 64 KB less than the budget (m64_st[M64_SLACK]).
 *
 * Not modelled: the kernel's PFN database / page tables are sized for 128 MB (the extra is counted against
 * the game: conservative, raise m64_kb to compensate once measured on a stock console); physical placement (pages below 64 MB stay
 * reachable for the 64 MB DMA objects exactly as on the stock console because every free upper page is in the wall).
 * Telemetry: m64_st[] (peek block), refreshed every 30 frames, at every map / core load
 * (fr_load) and on demand; the largest-free-block probe (alloc / free, binary search) every m64_probe frames (0 = off) and at loads.
 * Failure counting: with the wall on, the kernel import slots MmAllocateContiguousMemory(Ex), ExAllocatePool and
 * NtAllocateVirtualMemory (commits) go through counting wrappers: failures by the caller (stock code vs our cave).
 * Allocation ledger (task 141, D-arch-35): the same wrappers, plus the three free imports (MmFreeContiguousMemory, ExFreePool,
 * NtFreeVirtualMemory), are installed by ini m64_count (default 1) with the wall DOWN as well: live / peak bytes per import and
 * caller class (stock / mod / dev) in m64_lg[], and AvailablePages sampled after every allocation (m64_st[M64_AVAIL_MIN_KB]). */
#ifdef FLIGHTREC
#define M64_ORG       0x3B5000u                  /* the cave (build.py ORG): a caller below it is stock code */
#define M64_CHUNK     0x10000u
#define M64_MAXC      1024u                     /* 64 MB of chunks: the most a 128 MB console can need */
#define M64_UPPER     0x04000000u                /* the first physical byte a stock console does not have */
#define M64_HIGHEST   0x07FFAFFFu                /* the mod's contiguous limit (10_core_hooks: MEM_LIMIT_PATCHED) */
#define M64_SLOT_CONTIG_EX  0x1D6728u            /* stock import slots (re/symbols: the thunk table at 0x1D6620) */
#define M64_SLOT_CONTIG     0x1D66D4u
#define M64_SLOT_POOL       0x1D66A0u
#define M64_SLOT_VM         0x1D6688u
#define M64_SLOT_FREE_CONTIG 0x1D66DCu
#define M64_SLOT_FREE_POOL   0x1D677Cu                  /* ExFreePool (ordinal 17) */
#define M64_SLOT_POOL_TAG    0x1D67DCu                  /* ExAllocatePoolWithTag (ordinal 15) */
#define M64_SLOT_SYS         0x1D6704u                  /* MmAllocateSystemMemory (167) */
#define M64_SLOT_FREE_SYS    0x1D66FCu                  /* MmFreeSystemMemory (172) */
#define M64_SLOT_FREE_VM     0x1D668Cu                  /* NtFreeVirtualMemory (ordinal 199; thunk table read from base/defaultHaloCE.xbe) */
/* m64_st[] word indices (M64_NAMES: same order) */
enum { M64_STATE, M64_TOTAL_P, M64_BUDGET_P, M64_AVAIL_P, M64_WALL_KB, M64_WALL_UP_KB, M64_DEV_KB, M64_DEV_PEAK_KB,
       M64_MOD_KB, M64_MOD_PEAK_KB, M64_FREE_MAX_KB, M64_AVAIL_MIN_KB, M64_FAIL_CONTIG, M64_FAIL_POOL, M64_FAIL_VM, M64_FAIL_MOD,
       M64_FAIL_DEV, M64_SHORT_KB, M64_SLACK, M64_BOOT_AVAIL_P, M64_DEV_IMG_KB, M64_BAL_N, M64_LAST_FAIL_SZ, M64_LAST_FAIL_RA,
       M64_FB_KB, M64_FAIL_STOCK, M64_PROBE_N, M64_FREE_MIN_KB, M64_SAMPLES, M64_BUSY_SKIP, M64_NST = 32 };
u32 m64_st[M64_NST];
u32 m64_on;                                      /* 1 = the wall is up (the only state the rest of the mod looks at) */
u32 m64_req;                                     /* ini mem64 (kept for the ini save; the job clears it) */
u32 m64_kb = 65536u, m64_fbkb, m64_probe = 600u; /* ini m64_kb (budget), m64_fbkb (FB pool under mem64: 0 = none, stock-like), m64_probe */
u32 m64_dev;                                     /* > 0: allocations now are dev (asm / boot sites that are not inside a dev scope) */
u32 m64_dev_bytes, m64_mod_bytes;                /* live dev / mod-workload bytes through fr_*_alloc (pool bytes rounded) */
u32 m64_chunk[M64_MAXC], m64_held;               /* the wall's chunk VAs, in allocation order */
u32 m64_kbc_hole;                                /* VA of a chunk handed back for the KBC page (0 = none) */
static u32 m64_busy, m64_frames;
static u32 m64_orig[10];                          /* the original import targets: contigEx, contig, pool, vm, free contig / pool / vm, pool with tag, system alloc / free */
typedef u32 (WS_STDCALL *m64_cex_t)(u32, u32, u32, u32, u32);

static u32 m64_kb_of(u32 bytes) { return (bytes + 1023u) >> 10; }
static u32 m64_round(u32 n) { return dv_pool_sz(n); }   /* pool: whole pages from ~1 page (dv_mem.c: the one rounding of dv_mem and the ledger) */
static u32 m64_cex(u32 n, u32 lo, u32 hi, u32 align, u32 prot)     /* the kernel's own MmAllocateContiguousMemoryEx (never counted) */
{
    u32 f = m64_orig[0] ? m64_orig[0] : *(u32 *)M64_SLOT_CONTIG_EX;
    return ((m64_cex_t)f)(n, lo, hi, align, prot);
}
static void m64_kfree(u32 va)                    /* the kernel's own free (never counted: the wall's chunks and the probe) */
{ ((void (WS_STDCALL *)(u32))(m64_orig[4] ? m64_orig[4] : *(u32 *)M64_SLOT_FREE_CONTIG))(va); }
static u32 m64_query(u32 *mm)                    /* MmQueryStatistics: mm[1] total pages, mm[2] available pages; 0 = failed */
{
    u32 i;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = 36u;
    return ((s32 (WS_STDCALL *)(u32 *))kx_export(181))(mm) >= 0 && mm[1];
}
/* the wall target in chunks: (total - budget) pages minus the dev pages, rounded UP (the game never sees more than the budget) */
static u32 m64_target(void)
{
    u32 tot = m64_st[M64_TOTAL_P], bud = m64_st[M64_BUDGET_P], dev;
    dev = ((m64_dev_bytes + 0xFFFu) >> 12) + (m64_st[M64_DEV_IMG_KB] >> 2);
    if (tot <= bud + dev) return 0;
    tot = (tot - bud - dev + 15u) >> 4;          /* pages -> 64 KB chunks */
    return tot > M64_MAXC ? M64_MAXC : tot;
}
static u32 m64_take(void)                        /* one more chunk: above 64 MB first (a stock console has none there) */
{
    u32 va = m64_cex(M64_CHUNK, M64_UPPER, M64_HIGHEST, 0x1000u, 4u);
    if (!va) va = m64_cex(M64_CHUNK, 0, M64_HIGHEST, 0x1000u, 4u);
    return va;
}
static void m64_publish(void)
{
    u32 i, up = 0, t = m64_target();
    for (i = 0; i < m64_held; i++) if ((m64_chunk[i] & 0x1FFFFFFFu) >= M64_UPPER) up++;
    m64_st[M64_WALL_KB] = m64_held * 64u; m64_st[M64_WALL_UP_KB] = up * 64u;
    m64_st[M64_SHORT_KB] = t > m64_held ? (t - m64_held) * 64u : 0;
    m64_st[M64_DEV_KB] = m64_kb_of(m64_dev_bytes) + m64_st[M64_DEV_IMG_KB];
    if (m64_st[M64_DEV_KB] > m64_st[M64_DEV_PEAK_KB]) m64_st[M64_DEV_PEAK_KB] = m64_st[M64_DEV_KB];
    m64_st[M64_MOD_KB] = m64_kb_of(m64_mod_bytes);
    if (m64_st[M64_MOD_KB] > m64_st[M64_MOD_PEAK_KB]) m64_st[M64_MOD_PEAK_KB] = m64_st[M64_MOD_KB];
    /* slack (bytes, signed): + = the game sees more than the budget (wall short), - = less (chunk rounding) */
    {
        s32 want = (s32)(m64_st[M64_TOTAL_P] - m64_st[M64_BUDGET_P]) * 4096 - (s32)(((m64_dev_bytes + 0xFFFu) & ~0xFFFu) + (m64_st[M64_DEV_IMG_KB] << 10));
        m64_st[M64_SLACK] = (u32)(want - (s32)(m64_held * M64_CHUNK));
    }
}
/* bring the wall to its target; never re-entered (a DPC-level allocation during a balance just waits for the next one) */
static void m64_balance(void)
{
    u32 t;
    if (!m64_on || __atomic_exchange_n(&m64_busy, 1u, __ATOMIC_ACQUIRE)) { if (m64_on) m64_st[M64_BUSY_SKIP]++; return; }
    t = m64_target();
    while (m64_held > t) m64_kfree(m64_chunk[--m64_held]);
    while (m64_held < t) { u32 va = m64_take(); if (!va) break; m64_chunk[m64_held++] = va; }
    m64_st[M64_BAL_N]++;
    m64_publish();
    __atomic_store_n(&m64_busy, 0u, __ATOMIC_RELEASE);
}
/* fr_*_alloc: is the allocation being made now dev memory? (sampled before the wrapper's own dev scope opens) */
u32 m64_is_dev(void) { return m64_dev || dev_depth; }
/* fr_*_alloc / fr_*_free: dev bytes about to be allocated (+) or just freed (-), workload bytes for the counters */
void m64_account(u32 dev, s32 bytes, u32 pool)
{
    u32 n = pool ? m64_round(bytes < 0 ? (u32)-bytes : (u32)bytes) : (bytes < 0 ? (u32)-bytes : (u32)bytes);
    if (dev) m64_dev_bytes = bytes < 0 ? (m64_dev_bytes > n ? m64_dev_bytes - n : 0) : m64_dev_bytes + n;
    else m64_mod_bytes = bytes < 0 ? (m64_mod_bytes > n ? m64_mod_bytes - n : 0) : m64_mod_bytes + n;
    if (dev) m64_balance(); else if (m64_on) m64_publish();
}
void m64_failed(u32 dev) { if (m64_on) m64_st[dev ? M64_FAIL_DEV : M64_FAIL_MOD]++; }

/* ---- counting import wrappers (the wall up, or m64_count: the allocation ledger) ---- */
static void m64_fail(u32 k, u32 size, u32 ra)
{
    m64_st[k]++; m64_st[M64_LAST_FAIL_SZ] = size; m64_st[M64_LAST_FAIL_RA] = ra;
    if (ra < M64_ORG) m64_st[M64_FAIL_STOCK]++;
}
#define M64_RA() ((u32)__builtin_return_address(0))
/* the ledger (task 141): live and peak bytes per import (contiguous, pool, VM commit) and caller class (stock code, mod, dev), charged
 * on allocation and credited on free. m64_lg[(imp*3 + cls)*2] = live, +1 = peak; the totals and the health counters follow.
 * Contiguous and pool blocks are tracked per VA in a hash table (the free imports carry no size); VM by reserved region (commits
 * charged by the size the kernel returns, a decommit / release credits what the region still holds). A free of a block the table does
 * not know (allocated before the hooks, or the table was full) is only counted (LG_UNK), never credited. */
enum { LG_ALLOCS = 24, LG_FREES, LG_UNK, LG_OVF, LG_LIVE_N, LG_TOT_LIVE, LG_TOT_PEAK, LG_VM_OVF, LG_FR_CONTIG, LG_FR_POOL, LG_FR_BAD, LG_MAXPROBE, LG_N = 40 };   /* LG_FR_BAD: a contiguous free of a pointer that is not page aligned */
#define M64_TB   2048u                                  /* hash slots: 2 x 8 KB */
#define M64_VMR  192u                                   /* VM regions tracked */
u32 m64_lg[LG_N];
u32 m64_count;                                          /* ini m64_count (default 1): the ledger on with the wall down */
static u32 m64_tb_va[M64_TB], m64_tb_sz[M64_TB];        /* va (0 = free; linear probing, backward-shift deletion: no tombstones) -> bytes | imp << 30 | cls << 28 */
static u32 m64_vr_base[M64_VMR], m64_vr_size[M64_VMR], m64_vr_com[M64_VMR];   /* base (0 = free), reserved bytes, committed bytes | cls << 28 */
static u32 m64_hooked;
static u32 m64_irq_off(void) { u32 fl; __asm__ volatile("pushfl; popl %0; cli" : "=r"(fl) :: "memory"); return fl; }
static void m64_irq_on(u32 fl) { __asm__ volatile("pushl %0; popfl" :: "r"(fl) : "memory", "cc"); }
static u32 m64_cls(u32 ra) { return ra < M64_ORG ? 0u : m64_is_dev() ? 2u : 1u; }
static void m64_led(u32 imp, u32 cls, s32 d)             /* interrupts off */
{
    u32 i = (imp * 3u + cls) * 2u, n = d < 0 ? (u32)-d : (u32)d;
    if (d < 0) {
        m64_lg[i] = m64_lg[i] > n ? m64_lg[i] - n : 0; m64_lg[LG_TOT_LIVE] = m64_lg[LG_TOT_LIVE] > n ? m64_lg[LG_TOT_LIVE] - n : 0;
    } else {
        m64_lg[i] += n; if (m64_lg[i] > m64_lg[i + 1]) m64_lg[i + 1] = m64_lg[i];
        m64_lg[LG_TOT_LIVE] += n; if (m64_lg[LG_TOT_LIVE] > m64_lg[LG_TOT_PEAK]) m64_lg[LG_TOT_PEAK] = m64_lg[LG_TOT_LIVE];
    }
}
static u32 m64_h(u32 va) { return ((va >> 4) * 2654435761u) >> 21; }   /* 11 bits = M64_TB */
static void m64_probed(u32 k) { if (k > m64_lg[LG_MAXPROBE]) m64_lg[LG_MAXPROBE] = k; }
static void m64_track(u32 va, u32 imp, u32 cls, u32 n)
{
    u32 fl = m64_irq_off(), i = m64_h(va), k;
    if (n >= 0x10000000u) n = 0x0FFFFFFFu;
    for (k = 1; m64_tb_va[i] && m64_tb_va[i] != va; k++) i = (i + 1u) & (M64_TB - 1u);   /* ends: the table never fills (see below) */
    m64_probed(k);
    if (m64_tb_va[i] == va) m64_led(m64_tb_sz[i] >> 30, (m64_tb_sz[i] >> 28) & 3u, -(s32)(m64_tb_sz[i] & 0x0FFFFFFFu));   /* a stale entry for this VA: a free we never saw */
    else if (m64_lg[LG_LIVE_N] >= M64_TB - 1u) { m64_lg[LG_OVF]++; m64_irq_on(fl); return; }   /* one slot stays empty so every probe ends */
    else m64_lg[LG_LIVE_N]++;
    m64_tb_va[i] = va; m64_tb_sz[i] = n | imp << 30 | cls << 28;
    m64_led(imp, cls, (s32)n); m64_lg[LG_ALLOCS]++;
    m64_irq_on(fl);
}
static void m64_untrack(u32 va)                           /* before the kernel free: the VA cannot be reused yet */
{
    u32 fl = m64_irq_off(), i = m64_h(va), j, k = 1, z;
    while (m64_tb_va[i] && m64_tb_va[i] != va) { i = (i + 1u) & (M64_TB - 1u); k++; }
    m64_probed(k);
    if (!m64_tb_va[i]) { m64_lg[LG_UNK]++; m64_irq_on(fl); return; }
    z = m64_tb_sz[i]; m64_led(z >> 30, (z >> 28) & 3u, -(s32)(z & 0x0FFFFFFFu));
    m64_lg[LG_LIVE_N]--; m64_lg[LG_FREES]++;
    for (j = i; ; ) {                                     /* backward-shift deletion: pull later entries of the chain into the hole */
        j = (j + 1u) & (M64_TB - 1u);
        if (!m64_tb_va[j]) break;
        if (((j - m64_h(m64_tb_va[j])) & (M64_TB - 1u)) >= ((j - i) & (M64_TB - 1u))) { m64_tb_va[i] = m64_tb_va[j]; m64_tb_sz[i] = m64_tb_sz[j]; i = j; }
    }
    m64_tb_va[i] = 0; m64_tb_sz[i] = 0;
    m64_irq_on(fl);
}
/* the low-water: AvailablePages after every allocation (the wall's 30-frame sample keeps running beside it) */
static void m64_lowwater(void)
{
    u32 mm[9], kb;
    if (!m64_query(mm)) return;
    m64_st[M64_AVAIL_P] = mm[2]; kb = mm[2] * 4u;
    if (!m64_st[M64_AVAIL_MIN_KB] || kb < m64_st[M64_AVAIL_MIN_KB]) m64_st[M64_AVAIL_MIN_KB] = kb;
}
u32 WS_STDCALL m64_w_cex(u32 n, u32 lo, u32 hi, u32 align, u32 prot)
{
    u32 ra = M64_RA(), va = ((m64_cex_t)m64_orig[0])(n, lo, hi, align, prot);
    if (!va) m64_fail(M64_FAIL_CONTIG, n, ra); else m64_track(va, 0, m64_cls(ra), (n + 0xFFFu) & ~0xFFFu);
    m64_lowwater();
    return va;
}
u32 WS_STDCALL m64_w_contig(u32 n)
{
    u32 ra = M64_RA(), va = ((u32 (WS_STDCALL *)(u32))m64_orig[1])(n);
    if (!va) m64_fail(M64_FAIL_CONTIG, n, ra); else m64_track(va, 0, m64_cls(ra), (n + 0xFFFu) & ~0xFFFu);
    m64_lowwater();
    return va;
}
u32 WS_STDCALL m64_w_pool(u32 n)
{
    u32 ra = M64_RA(), va = ((u32 (WS_STDCALL *)(u32))m64_orig[2])(n);
    if (!va) m64_fail(M64_FAIL_POOL, n, ra); else m64_track(va, 1, m64_cls(ra), m64_round(n));
    m64_lowwater();
    return va;
}
static u32 m64_vr_find(u32 a)                             /* the region holding address a, or M64_VMR */
{
    u32 i;
    for (i = 0; i < M64_VMR; i++) if (m64_vr_base[i] && a - m64_vr_base[i] < m64_vr_size[i]) return i;
    return M64_VMR;
}
s32 WS_STDCALL m64_w_vm(u32 *base, u32 zero, u32 *size, u32 type, u32 prot)
{
    u32 ra = M64_RA(), b, sz, fl, i;
    s32 st = ((s32 (WS_STDCALL *)(u32 *, u32, u32 *, u32, u32))m64_orig[3])(base, zero, size, type, prot);
    if (st < 0 && (type & 0x1000u)) m64_fail(M64_FAIL_VM, size ? *size : 0, ra);   /* MEM_COMMIT only: a reserve is address space */
    if (st >= 0 && base && size && (type & 0x3000u)) {
        b = *base; sz = *size; fl = m64_irq_off(); i = m64_vr_find(b);
        if (i == M64_VMR) {                              /* a new region (a reserve, or a commit into a region reserved before the hooks) */
            for (i = 0; i < M64_VMR && m64_vr_base[i]; i++) {}
            if (i == M64_VMR) m64_lg[LG_VM_OVF]++;
            else { m64_vr_base[i] = b; m64_vr_size[i] = sz; m64_vr_com[i] = m64_cls(ra) << 28; }
        }
        if (i != M64_VMR && (type & 0x1000u)) {          /* a commit is charged to the class of the caller that RESERVED the region (m64_vr_com >> 28), not the committing caller */
            m64_vr_com[i] += sz; m64_led(2u, m64_vr_com[i] >> 28, (s32)sz); m64_lg[LG_ALLOCS]++;
        }
        m64_irq_on(fl);
    }
    m64_lowwater();
    return st;
}
static void m64_free_note(u32 va) { if (va) m64_untrack(va); }
void WS_STDCALL m64_w_free_contig(u32 va) { m64_lg[LG_FR_CONTIG]++; if (va & 0xFFFu) m64_lg[LG_FR_BAD]++; m64_free_note(va); ((void (WS_STDCALL *)(u32))m64_orig[4])(va); }
void WS_STDCALL m64_w_free_pool(u32 va) { m64_lg[LG_FR_POOL]++; m64_free_note(va); ((void (WS_STDCALL *)(u32))m64_orig[5])(va); }
s32 WS_STDCALL m64_w_free_vm(u32 *base, u32 *size, u32 type)
{
    u32 b = base ? *base : 0, sz = size ? *size : 0, fl, i, c, d;
    s32 st = ((s32 (WS_STDCALL *)(u32 *, u32 *, u32))m64_orig[6])(base, size, type);
    if (st >= 0 && b && (type & 0xC000u)) {              /* MEM_DECOMMIT 0x4000 / MEM_RELEASE 0x8000: credit what the region holds */
        fl = m64_irq_off(); i = m64_vr_find(b);
        if (i == M64_VMR) m64_lg[LG_UNK]++;
        else {
            c = m64_vr_com[i] & 0x0FFFFFFFu;
            if (type & 0x8000u) d = c;
            else if (!sz) d = m64_vr_base[i] + m64_vr_size[i] - b;
            else d = (sz + (b & 0xFFFu) + 0xFFFu) & ~0xFFFu;
            if (d > c) d = c;
            m64_led(2u, m64_vr_com[i] >> 28, -(s32)d); m64_vr_com[i] -= d; m64_lg[LG_FREES]++;
            if (type & 0x8000u) { m64_vr_base[i] = 0; m64_vr_size[i] = 0; m64_vr_com[i] = 0; }
        }
        m64_irq_on(fl);
    }
    return st;
}
u32 WS_STDCALL m64_w_pool_tag(u32 n, u32 tag)             /* ExAllocatePoolWithTag (ordinal 15): the pool cells */
{
    u32 ra = M64_RA(), va = ((u32 (WS_STDCALL *)(u32, u32))m64_orig[7])(n, tag);
    if (!va) m64_fail(M64_FAIL_POOL, n, ra); else m64_track(va, 1, m64_cls(ra), m64_round(n));
    m64_lowwater();
    return va;
}
u32 WS_STDCALL m64_w_sys(u32 n, u32 prot)                 /* MmAllocateSystemMemory (167): its own import, cells 18..23 */
{
    u32 ra = M64_RA(), va = ((u32 (WS_STDCALL *)(u32, u32))m64_orig[8])(n, prot);
    if (!va) m64_fail(M64_FAIL_VM, n, ra); else m64_track(va, 3, m64_cls(ra), (n + 0xFFFu) & ~0xFFFu);
    m64_lowwater();
    return va;
}
u32 WS_STDCALL m64_w_free_sys(u32 va, u32 n) { m64_free_note(va); return ((u32 (WS_STDCALL *)(u32, u32))m64_orig[9])(va, n); }   /* MmFreeSystemMemory (172) */
/* one pass, idempotent: m64_orig[] = the kernel's targets (0: contigEx, 1: contig, 2: pool, 3: vm, 4/5/6: the frees) */
static void m64_hook_slots(void)
{
    static const u32 slot[10] = { M64_SLOT_CONTIG_EX, M64_SLOT_CONTIG, M64_SLOT_POOL, M64_SLOT_VM, M64_SLOT_FREE_CONTIG, M64_SLOT_FREE_POOL, M64_SLOT_FREE_VM, M64_SLOT_POOL_TAG, M64_SLOT_SYS, M64_SLOT_FREE_SYS };
    u32 w[10] = { (u32)m64_w_cex, (u32)m64_w_contig, (u32)m64_w_pool, (u32)m64_w_vm, (u32)m64_w_free_contig, (u32)m64_w_free_pool, (u32)m64_w_free_vm, (u32)m64_w_pool_tag, (u32)m64_w_sys, (u32)m64_w_free_sys }, i, cr0, fl;
    if (m64_hooked) return;
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    for (i = 0; i < 10u; i++) { m64_orig[i] = *(u32 *)slot[i]; *(u32 *)slot[i] = w[i]; }
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
    m64_hooked = 1;
}

/* ---- sampling ---- */
/* the largest contiguous block a caller could get now (binary search to 64 KB, each try freed at once); dev CPU */
static u32 m64_largest(void)
{
    u32 lo = 0, hi = 0x4000000u, mid, va;     /* found / first size known to fail (bytes) */
    while (hi - lo > M64_CHUNK) {
        mid = ((lo + hi) >> 1) & ~0xFFFu;
        va = m64_cex(mid, 0, M64_HIGHEST, 0x1000u, 4u);
        if (va) { m64_kfree(va); lo = mid; } else hi = mid;
    }
    m64_st[M64_PROBE_N]++;
    return lo >> 10;
}
void m64_sample(u32 probe)
{ DEV_SCOPE();
    u32 mm[9], kb;
    if (!m64_on || !m64_query(mm)) return;
    m64_st[M64_AVAIL_P] = mm[2]; kb = mm[2] * 4u; m64_st[M64_SAMPLES]++;
    if (!m64_st[M64_AVAIL_MIN_KB] || kb < m64_st[M64_AVAIL_MIN_KB]) m64_st[M64_AVAIL_MIN_KB] = kb;
    if (probe && !__atomic_exchange_n(&m64_busy, 1u, __ATOMIC_ACQUIRE)) {
        kb = m64_largest(); m64_st[M64_FREE_MAX_KB] = kb;
        if (!m64_st[M64_FREE_MIN_KB] || kb < m64_st[M64_FREE_MIN_KB]) m64_st[M64_FREE_MIN_KB] = kb;
        __atomic_store_n(&m64_busy, 0u, __ATOMIC_RELEASE);
    }
    m64_publish();
}
/* fr_frame (every Present): rebalance (a skipped one catches up) + a sample every 30 frames, the probe every m64_probe */
void m64_frame(void)
{
    if (!m64_on) { if (m64_hooked && !(++m64_frames % 30u)) { DEV_WORK(m64_lowwater()); } return; }   /* ledger only: the 30-frame low-water sample */
    m64_frames++;
    if (m64_held != m64_target()) { DEV_WORK(m64_balance()); }
    if (!(m64_frames % 30u)) m64_sample(m64_probe && !(m64_frames % m64_probe));
}
/* tl_kbc_arm: the KBC page wants a fixed physical page that may be in the wall: hand that chunk back (the 4 KB page is dev) */
void m64_kbc(u32 phys)
{
    u32 i;
    if (!m64_on) return;
    for (i = 0; i < m64_held; i++) if ((m64_chunk[i] & 0x1FFFFFFFu) <= phys && phys < (m64_chunk[i] & 0x1FFFFFFFu) + M64_CHUNK) {
        m64_kfree(m64_chunk[i]); m64_chunk[i] = m64_chunk[--m64_held]; m64_kbc_hole = 1; return;
    }
}
void m64_kbc_done(u32 ok) { if (m64_on && ok) { m64_dev_bytes += 0x1000u; m64_balance(); } }
/* seam.c se_budget and every other RAM-size decision: the budget's pages while the wall is up */
u32 m64_total_pages(u32 real) { return m64_on && m64_st[M64_BUDGET_P] < real ? m64_st[M64_BUDGET_P] : real; }

/* ---- boot ---- */
/* asm kernel_init after patch_mem_limit_signature: ini = the cleaned ini text, dev_img = CAVE_SIZE - the release cave (bytes).
 * Returns the FB pool size to reserve under mem64 (bytes; 0 = no pool) or 0xFFFFFFFF = mem64 off (the normal FB_POOL_HUGE). */
static u32 m64_boot_wall(const u8 *ini, u32 dev_img);
/* key=<digits> at a line start of the (cleaned) ini text; def when absent */
static u32 m64_key(const u8 *b, const char *key, u32 def)
{
    u32 i, v;
    while (*b) {
        for (i = 0; key[i] && b[i] == (u8)key[i]; i++) ;
        if (!key[i]) { for (v = 0, b += i; *b >= '0' && *b <= '9'; b++) v = v * 10u + (*b - '0'); return v; }
        while (*b && *b++ != 0x0A) ;
    }
    return def;
}
u32 m64_boot(const u8 *ini, u32 dev_img)
{
    m64_count = m64_key(ini, "m64_count=", 1u);     /* the ledger hooks go in first (before the wall's own allocations, which never count) */
    if (m64_count) m64_hook_slots();
    return m64_boot_wall(ini, dev_img);
}
static u32 m64_boot_wall(const u8 *ini, u32 dev_img)
{
    u32 mm[9];
    m64_req = m64_key(ini, "mem64=", 0u);
    m64_kb = m64_key(ini, "m64_kb=", 65536u); if (m64_kb < 16384u) m64_kb = 16384u;
    m64_fbkb = m64_key(ini, "m64_fbkb=", 0u); if (m64_fbkb > 0xAA00u) m64_fbkb = 0xAA00u;
    m64_probe = m64_key(ini, "m64_probe=", 600u); if (m64_probe && m64_probe < 30u) m64_probe = 30u;
    if (!m64_req) return 0xFFFFFFFFu;
    if (!m64_query(mm)) { m64_st[M64_STATE] = 3u; return 0xFFFFFFFFu; }
    m64_st[M64_TOTAL_P] = mm[1]; m64_st[M64_BOOT_AVAIL_P] = m64_st[M64_AVAIL_P] = mm[2];
    m64_st[M64_BUDGET_P] = m64_kb >> 2; m64_st[M64_DEV_IMG_KB] = dev_img >> 10;
    m64_st[M64_FB_KB] = m64_fbkb;
    if (mm[1] <= m64_st[M64_BUDGET_P]) { m64_st[M64_STATE] = 2u; return 0xFFFFFFFFu; }   /* already a stock-RAM console */
    m64_on = 1; m64_st[M64_STATE] = 1u;
    m64_balance();
    m64_hook_slots();
    m64_sample(0);
    return m64_fbkb << 10;
}
/* ini save (asm ini_save, TELEM + FLIGHTREC): the mem64 lines while the request stands; returns the bytes written */
u32 m64_ini_put(char *d)
{
    u32 k = 0;
    if (!m64_req) return 0;
    k = str_cat(d, k, "mem64="); k = bu_dec(d, k, m64_req);
    k = str_cat(d, k, "\r\nm64_kb="); k = bu_dec(d, k, m64_kb);
    k = str_cat(d, k, "\r\nm64_fbkb="); k = bu_dec(d, k, m64_fbkb);
    k = str_cat(d, k, "\r\nm64_probe="); k = bu_dec(d, k, m64_probe);
    return str_cat(d, k, "\r\n");
}
#endif
