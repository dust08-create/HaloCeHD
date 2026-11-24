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
 * NtAllocateVirtualMemory (commits) go through counting wrappers: failures by the caller (stock code vs our cave). */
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
static u32 m64_orig[4];                          /* the original import targets: contigEx, contig, pool, vm */
typedef u32 (WS_STDCALL *m64_cex_t)(u32, u32, u32, u32, u32);

static u32 m64_kb_of(u32 bytes) { return (bytes + 1023u) >> 10; }
static u32 m64_round(u32 n) { return n >= 0xFF0u ? (n + 0xFFFu) & ~0xFFFu : (n + 15u) & ~15u; }   /* pool: whole pages from ~1 page */
static u32 m64_cex(u32 n, u32 lo, u32 hi, u32 align, u32 prot)     /* the kernel's own MmAllocateContiguousMemoryEx (never counted) */
{
    u32 f = m64_orig[0] ? m64_orig[0] : *(u32 *)M64_SLOT_CONTIG_EX;
    return ((m64_cex_t)f)(n, lo, hi, align, prot);
}
static void m64_kfree(u32 va) { (*(void (WS_STDCALL **)(u32))M64_SLOT_FREE_CONTIG)(va); }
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

/* ---- counting import wrappers (installed only with the wall up) ---- */
static void m64_fail(u32 k, u32 size, u32 ra)
{
    m64_st[k]++; m64_st[M64_LAST_FAIL_SZ] = size; m64_st[M64_LAST_FAIL_RA] = ra;
    if (ra < M64_ORG) m64_st[M64_FAIL_STOCK]++;
}
#define M64_RA() ((u32)__builtin_return_address(0))
u32 WS_STDCALL m64_w_cex(u32 n, u32 lo, u32 hi, u32 align, u32 prot)
{
    u32 va = ((m64_cex_t)m64_orig[0])(n, lo, hi, align, prot);
    if (!va) m64_fail(M64_FAIL_CONTIG, n, M64_RA());
    return va;
}
u32 WS_STDCALL m64_w_contig(u32 n)
{
    u32 va = ((u32 (WS_STDCALL *)(u32))m64_orig[1])(n);
    if (!va) m64_fail(M64_FAIL_CONTIG, n, M64_RA());
    return va;
}
u32 WS_STDCALL m64_w_pool(u32 n)
{
    u32 va = ((u32 (WS_STDCALL *)(u32))m64_orig[2])(n);
    if (!va) m64_fail(M64_FAIL_POOL, n, M64_RA());
    return va;
}
s32 WS_STDCALL m64_w_vm(u32 *base, u32 zero, u32 *size, u32 type, u32 prot)
{
    s32 st = ((s32 (WS_STDCALL *)(u32 *, u32, u32 *, u32, u32))m64_orig[3])(base, zero, size, type, prot);
    if (st < 0 && (type & 0x1000u)) m64_fail(M64_FAIL_VM, size ? *size : 0, M64_RA());   /* MEM_COMMIT only: a reserve is address space */
    return st;
}
static void m64_hook_slots(void)
{
    static const u32 slot[4] = { M64_SLOT_CONTIG_EX, M64_SLOT_CONTIG, M64_SLOT_POOL, M64_SLOT_VM };
    u32 w[4] = { (u32)m64_w_cex, (u32)m64_w_contig, (u32)m64_w_pool, (u32)m64_w_vm }, i, cr0, fl;
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    for (i = 0; i < 4u; i++) { m64_orig[i] = *(u32 *)slot[i]; *(u32 *)slot[i] = w[i]; }
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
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
    if (!m64_on) return;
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
u32 m64_boot(const u8 *ini, u32 dev_img)
{
    u32 mm[9];
    m64_req = bg_key(ini, "mem64=", 0u);
    m64_kb = bg_key(ini, "m64_kb=", 65536u); if (m64_kb < 16384u) m64_kb = 16384u;
    m64_fbkb = bg_key(ini, "m64_fbkb=", 0u); if (m64_fbkb > 0xAA00u) m64_fbkb = 0xAA00u;
    m64_probe = bg_key(ini, "m64_probe=", 600u); if (m64_probe && m64_probe < 30u) m64_probe = 30u;
    if (!m64_req) return 0xFFFFFFFFu;
    if (!m64_query(mm)) { m64_st[M64_STATE] = 3u; return 0xFFFFFFFFu; }
    m64_st[M64_TOTAL_P] = mm[1]; m64_st[M64_BOOT_AVAIL_P] = m64_st[M64_AVAIL_P] = mm[2];
    m64_st[M64_BUDGET_P] = m64_kb >> 2; m64_st[M64_DEV_IMG_KB] = dev_img >> 10;
    m64_st[M64_FB_KB] = m64_fbkb;
    if (mm[1] <= m64_st[M64_BUDGET_P]) { m64_st[M64_STATE] = 2u; return 0xFFFFFFFFu; }   /* already a stock-RAM console */
    m64_orig[0] = *(u32 *)M64_SLOT_CONTIG_EX;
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
