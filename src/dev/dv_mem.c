/* dv_mem.c - dev and playtest-only memory (memory module; dev and playtest builds only: the release has none of it, 0 bytes, D-arch-151).
 * #included by occ.c. Every allocation made by dev or playtest code goes through here, so one isolated 10 MiB dev arena
 * and counter suite tracks everything a release build would not have (D-arch-136, D-arch-237, #1472):
 *
 *   10 MiB Isolated Dev Arena (#1472):
 *     On 128 MiB devkits (!g_ram64), dv_arena_init() reserves ONE contiguous 10 MiB (DV_CAP = 10,485,760 B) block
 *     strictly above 64 MiB (0x04000000..0x04FFAFFF preferred so top 48 MiB 0x05000000..0x07FE0000 stays unfragmented
 *     for elastic fb_pool; fallback 0x04000000..0x07FFAFFF). All dev/playtest pool and cached contiguous allocations
 *     carve exclusively from this isolated arena via an in-band coalescing boundary-tag allocator, so dev allocations
 *     NEVER contaminate retail-equivalent usage (0 KiB impact on rel_used_kb / 64MB SIM).
 *     On physical 64 MiB consoles (g_ram64 == 1), the 10 MiB reservation is skipped (g_dv_arena_cap_b = 0) so dev
 *     never starves a real 64 MiB box.
 *
 *   dv_mem            total live dev/playtest bytes (g_dv_arena_used_b + g_dv_ext_used_b).
 *   dv_img            dev image extra bytes over release = CAVE_SIZE - CAVE_SIZE_REL (set by 10_core_hooks.asm).
 *   dv_refused        allocations refused by the DV_CAP budget or arena exhaustion.
 *   g_dv_arena_cap_b  10 MiB on 128 MiB devkits (0 on physical 64 MiB consoles).
 *   g_dv_arena_used_b live allocated bytes inside the isolated 10 MiB dev arena.
 *   g_dv_arena_peak_b peak bytes inside the isolated 10 MiB dev arena.
 *   g_dv_ext_used_b   live bytes from rare external fallback (<64 MiB LaunchDataPage, WC GPU capture, or 64 MiB box).
 *
 * Gate alloc-dev: dv_kmem is the ONLY function in src/dev/dv_mem.c allowed to touch kernel allocators.
 * Integer-only (no SSE / MMX / tree-vectorize): safe from ASM and receive-DPC callers. */
#if defined(TELEM) || defined(PLAYTEST) || defined(H7_DV_MEM_HOSTTEST)
#ifndef DV_CAP
#ifdef H7_DV_MEM_HOSTTEST
#ifndef H720_DEV_MEM_IMPL
#define H720_DEV_MEM_IMPL 1   /* #1490: dev allocators may call raw allocators (see src/mem_poison.h) */
#endif
#define DV_CAP 10485760u
#else
#error DV_CAP missing: the build gives the dev region size (src/recipe/memory.tsv dev_region_bytes) as -DDV_CAP
#endif
#endif
#ifndef WS_STDCALL
#ifdef H7_DV_MEM_HOSTTEST
#define WS_STDCALL
#else
#define WS_STDCALL __attribute__((stdcall))
#endif
#endif
#ifndef H7_DV_MEM_HOSTTEST
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os", "no-tree-vectorize")
#endif

u32 dv_mem, dv_img, dv_refused;
uintptr_t g_dv_arena_base;
u32 g_dv_arena_cap_b, g_dv_arena_used_b, g_dv_arena_peak_b, g_dv_ext_used_b;
static u8 g_dv_arena_tried;

#define DV_PG(n)        (((n) + 0xFFFu) & ~0xFFFu)
#define DV_ARENA_LO     0x04000000u   /* strictly above 64 MiB */
#define DV_ARENA_HI_P   0x04BFAFFFu   /* preferred ceiling: 12 MiB window for 10 MiB arena, below 0x05500000 1080i fb_pool zone */
#define DV_ARENA_HI_F   0x07FFAFFFu   /* fallback ceiling: upper 64 MiB */
#define DV_BLK_MAGIC    0x44564D45u   /* 'DVME' */
#define DV_BLK_USED     1u
#define DV_BLK_HDR      16u
#define DV_BLK_MIN      32u
#define DV_BLK_SZ_MSK   (~15u)

typedef struct dv_blk_s {
    u32 size;       /* total block size incl. 16B header (multiple of 16); bit 0 = DV_BLK_USED */
    u32 prev_sz;    /* total size of physically preceding block (0 for first block) */
    u32 req_sz;     /* caller-booked bytes when used (exact g_dv_arena_used_b tracking) */
    u32 magic;      /* DV_BLK_MAGIC */
} dv_blk_t;

typedef struct dv_fnode_s {
    struct dv_fnode_s *next;
    struct dv_fnode_s *prev;
} dv_fnode_t;

static dv_fnode_t *g_dv_free_head;

u32 dv_pool_sz(u32 n) { return n >= 0xFF0u ? DV_PG(n) : (n + 15u) & ~15u; }   /* pool: whole pages from ~1 page */
static void dv_book(s32 d) { if (d) __atomic_fetch_add(&dv_mem, (u32)d, __ATOMIC_RELAXED); }   /* DPC-safe */

static inline u32 dv_arena_slack_b(uintptr_t base, u32 cap, u32 used)
{
    return (base && cap > used) ? (cap - used) : 0u;
}

void dv_avail_calc_pg(u32 mm_avail, u32 mem_free_b, u32 mem_min_b,
                      u32 dv_free_b, u32 dv_free_min_b,
                      u32 *now_pg, u32 *min_pg)
{
    if (now_pg) *now_pg = mm_avail + (mem_free_b >> 12) + (dv_free_b >> 12);
    if (min_pg) *min_pg = mm_avail + (mem_min_b >> 12) + (dv_free_min_b >> 12);
}

#ifndef H7_DV_MEM_HOSTTEST
/* #706: the kernel free-page low-water (dev only, 0 release bytes): dv_avail_min = the fewest available pages ever seen, dv_avail_now the last sample, dv_avail_n the samples.
 * Sampled every Present (telem_net_tick), in every xl datagram (the receive DPC, so during loads). */
u32 dv_avail_min = 0xFFFFFFFFu, dv_avail_now, dv_avail_n, dv_avail_tot;
void dv_avail_sample(void)
{
    u32 mm[9], i;
    u32 now_pg, min_pg;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = 36u;
    if (((s32 (WS_STDCALL *)(u32 *))kx_export(181))(mm) < 0 || !mm[1]) return;   /* MmQueryStatistics */
    u32 used = __atomic_load_n(&g_dv_arena_used_b, __ATOMIC_RELAXED);
    u32 peak = __atomic_load_n(&g_dv_arena_peak_b, __ATOMIC_RELAXED);
    u32 dv_free_b = dv_arena_slack_b(g_dv_arena_base, g_dv_arena_cap_b, used);
    u32 dv_free_min_b = dv_arena_slack_b(g_dv_arena_base, g_dv_arena_cap_b, peak);
    dv_avail_calc_pg(mm[2], mem_arena_free_bytes(), mem_arena_free_min_bytes(),
                     dv_free_b, dv_free_min_b, &now_pg, &min_pg);
    dv_avail_tot = mm[1]; dv_avail_now = now_pg; dv_avail_n++;
    if (min_pg < dv_avail_min) dv_avail_min = min_pg;
}
#endif

static inline u32 dv_irq_save(void)
{
#if defined(__i386__) && !defined(H7_DV_MEM_HOSTTEST)
    u32 fl;
    __asm__ volatile("pushfl\n\tpopl %0\n\tcli" : "=r"(fl) :: "memory");
    return fl;
#else
    return 0u;
#endif
}

static inline void dv_irq_restore(u32 fl)
{
#if defined(__i386__) && !defined(H7_DV_MEM_HOSTTEST)
    __asm__ volatile("pushl %0\n\tpopfl" :: "r"(fl) : "memory", "cc");
#else
    (void)fl;
#endif
}

static inline dv_fnode_t *dv_fnode(dv_blk_t *b) { return (dv_fnode_t *)((u8 *)b + DV_BLK_HDR); }
static inline dv_blk_t *dv_blk_from_fn(dv_fnode_t *fn) { return (dv_blk_t *)((u8 *)fn - DV_BLK_HDR); }
static inline u32 dv_blk_size(const dv_blk_t *b) { return b->size & DV_BLK_SZ_MSK; }
static inline dv_blk_t *dv_blk_next(dv_blk_t *b) { return (dv_blk_t *)((u8 *)b + dv_blk_size(b)); }
static inline dv_blk_t *dv_blk_prev(dv_blk_t *b) { return (dv_blk_t *)((u8 *)b - b->prev_sz); }

static void dv_fl_ins(dv_blk_t *b)
{
    dv_fnode_t *fn = dv_fnode(b);
    fn->prev = 0;
    fn->next = g_dv_free_head;
    if (g_dv_free_head) g_dv_free_head->prev = fn;
    g_dv_free_head = fn;
}

static void dv_fl_rem(dv_blk_t *b)
{
    dv_fnode_t *fn = dv_fnode(b);
    if (fn->prev) fn->prev->next = fn->next;
    else g_dv_free_head = fn->next;
    if (fn->next) fn->next->prev = fn->prev;
    fn->next = 0; fn->prev = 0;
}

/* The cap for external (non-arena) dev allocations: book sz bytes if dv_mem + sz stays within DV_CAP - dv_img. */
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
#ifdef H7_DV_MEM_HOSTTEST
    return dv_host_kmem(pool, n, lo, hi, align, prot);
#else
    if (pool) return (u32)(*(void *(WS_STDCALL **)(u32))0x1D66A0)(n);                                 /* ExAllocatePool */
    return (*(u32 (WS_STDCALL **)(u32, u32, u32, u32, u32))0x1D6728)(n, lo, hi, align, prot);        /* MmAllocateContiguousMemoryEx */
#endif
}

static void dv_arena_setup(uintptr_t base, u32 cap)
{
    dv_blk_t *first, *sent;
    u32 usable = (cap - DV_BLK_HDR) & DV_BLK_SZ_MSK;
    first = (dv_blk_t *)base;
    first->size = usable;
    first->prev_sz = 0u;
    first->req_sz = 0u;
    first->magic = DV_BLK_MAGIC;
    sent = (dv_blk_t *)(base + usable);
    sent->size = DV_BLK_HDR | DV_BLK_USED;
    sent->prev_sz = usable;
    sent->req_sz = 0u;
    sent->magic = DV_BLK_MAGIC;
    g_dv_free_head = 0;
    dv_fl_ins(first);
    g_dv_arena_base = base;
    g_dv_arena_cap_b = cap;
}

/* Reserve the dedicated 10 MiB dev-only arena above 64 MiB on 128 MiB consoles (!g_ram64).
 * Skipped on physical 64 MiB consoles (g_ram64 == 1) so dev never starves a real 64 MiB box. */
void dv_arena_init(void)
{
    u32 base;
    if (g_dv_arena_tried) return;
    g_dv_arena_tried = 1u;
#ifndef H7_DV_MEM_HOSTTEST
    mem_ram_detect();
#endif
    if (g_ram64) {
        g_dv_arena_base = 0u;
        g_dv_arena_cap_b = 0u;
        return;
    }
    base = dv_kmem(0u, (u32)DV_CAP, DV_ARENA_LO, DV_ARENA_HI_P, 0x1000u, 0x004u);
    if (!base) base = dv_kmem(0u, (u32)DV_CAP, DV_ARENA_LO, DV_ARENA_HI_F, 0x1000u, 0x004u);
    if (!base) {
        g_dv_arena_base = 0u;
        g_dv_arena_cap_b = 0u;
        return;
    }
    dv_arena_setup((uintptr_t)base, (u32)DV_CAP);
}

static void *dv_arena_alloc_aligned(u32 req_sz, u32 align)
{
    u32 fl, steps = 0u, need_pay, lim;
    dv_fnode_t *fn;
    void *res = 0;
    if (!g_dv_arena_base || !req_sz) return 0;
    if (align < 16u) align = 16u;
    need_pay = (req_sz + 15u) & ~15u;
    lim = dv_img < (u32)DV_CAP ? (u32)DV_CAP - dv_img : 0u;
    fl = dv_irq_save();
    if (req_sz > lim || g_dv_arena_used_b + g_dv_ext_used_b > lim - req_sz) {
        dv_irq_restore(fl);
        __atomic_fetch_add(&dv_refused, 1u, __ATOMIC_RELAXED);
        return 0;
    }
    for (fn = g_dv_free_head; fn && steps < 512u; fn = fn->next, steps++) { /* cli-bounded: max 512 free blocks */
        dv_blk_t *b = dv_blk_from_fn(fn);
        u32 bsz = dv_blk_size(b);
        uintptr_t baddr = (uintptr_t)b;
        uintptr_t pay0 = baddr + DV_BLK_HDR;
        uintptr_t pay = (pay0 + (uintptr_t)(align - 1u)) & ~(uintptr_t)(align - 1u);
        u32 lead;
        if (pay > pay0 && (u32)(pay - pay0) < DV_BLK_MIN) pay += align;
        lead = (u32)(pay - pay0);
        if (lead + DV_BLK_HDR + need_pay > bsz) continue;
        dv_fl_rem(b);
        if (lead >= DV_BLK_MIN) {
            dv_blk_t *nb = (dv_blk_t *)(pay - DV_BLK_HDR);
            u32 rem = bsz - lead;
            b->size = lead;
            nb->size = rem;
            nb->prev_sz = lead;
            nb->req_sz = 0u;
            nb->magic = DV_BLK_MAGIC;
            dv_blk_next(nb)->prev_sz = rem;
            dv_fl_ins(b);
            b = nb;
            bsz = rem;
        }
        {
            u32 use_sz = DV_BLK_HDR + need_pay;
            u32 tail = bsz - use_sz;
            if (tail >= DV_BLK_MIN) {
                dv_blk_t *tb = (dv_blk_t *)((u8 *)b + use_sz);
                tb->size = tail;
                tb->prev_sz = use_sz;
                tb->req_sz = 0u;
                tb->magic = DV_BLK_MAGIC;
                dv_blk_next(tb)->prev_sz = tail;
                dv_fl_ins(tb);
                bsz = use_sz;
            }
            b->size = bsz | DV_BLK_USED;
            b->req_sz = req_sz;
            b->magic = DV_BLK_MAGIC;
            g_dv_arena_used_b += req_sz;
            if (g_dv_arena_used_b > g_dv_arena_peak_b) g_dv_arena_peak_b = g_dv_arena_used_b;
            dv_mem = g_dv_arena_used_b + g_dv_ext_used_b;
            res = (void *)((u8 *)b + DV_BLK_HDR);
        }
        break;
    }
    dv_irq_restore(fl);
    if (!res) __atomic_fetch_add(&dv_refused, 1u, __ATOMIC_RELAXED);
    return res;
}

static int dv_arena_owns(uintptr_t addr)
{
    return g_dv_arena_base != 0u &&
           addr >= g_dv_arena_base + DV_BLK_HDR &&
           addr < g_dv_arena_base + g_dv_arena_cap_b;
}

static void dv_arena_free_ptr(void *p)
{
    u32 fl;
    dv_blk_t *b, *nxt, *prv;
    if (!p || !dv_arena_owns((uintptr_t)p)) return;
    fl = dv_irq_save();
    b = (dv_blk_t *)((u8 *)p - DV_BLK_HDR);
    if (b->magic == DV_BLK_MAGIC && (b->size & DV_BLK_USED)) {
        u32 req = b->req_sz;
        b->size &= DV_BLK_SZ_MSK;
        b->req_sz = 0u;
        g_dv_arena_used_b = g_dv_arena_used_b > req ? g_dv_arena_used_b - req : 0u;
        dv_mem = g_dv_arena_used_b + g_dv_ext_used_b;
        nxt = dv_blk_next(b);
        if (!(nxt->size & DV_BLK_USED)) {
            dv_fl_rem(nxt);
            b->size += dv_blk_size(nxt);
            dv_blk_next(b)->prev_sz = dv_blk_size(b);
        }
        if (b->prev_sz) {
            prv = dv_blk_prev(b);
            if (!(prv->size & DV_BLK_USED)) {
                dv_fl_rem(prv);
                prv->size += dv_blk_size(b);
                b = prv;
                dv_blk_next(b)->prev_sz = dv_blk_size(b);
            }
        }
        dv_fl_ins(b);
    }
    dv_irq_restore(fl);
}

void *WS_STDCALL dv_pool_alloc(u32 n)
{
    u32 sz = dv_pool_sz(n), p;
    if (!g_dv_arena_tried) dv_arena_init();
    if (sz < n) { __atomic_fetch_add(&dv_refused, 1u, __ATOMIC_RELAXED); return 0; }
    if (g_dv_arena_base) return dv_arena_alloc_aligned(sz, sz >= 0x1000u ? 0x1000u : 16u);
    if (!dv_take(sz)) return 0;
    p = dv_kmem(1u, n, 0, 0, 0, 0);
    if (!p) dv_book(-(s32)sz);
    else __atomic_fetch_add(&g_dv_ext_used_b, sz, __ATOMIC_RELAXED);
    return (void *)(uintptr_t)p;
}

void WS_STDCALL dv_pool_free(void *p, u32 n)                       /* n = the size allocated (the caller keeps it) */
{
    u32 sz;
    if (!p) return;
    if (dv_arena_owns((uintptr_t)p)) { dv_arena_free_ptr(p); return; }
    sz = dv_pool_sz(n);
#ifdef H7_DV_MEM_HOSTTEST
    dv_host_kfree(1u, (u32)(uintptr_t)p);
#else
    (*(void (WS_STDCALL **)(void *))0x1D677Cu)(p);                 /* ExFreePool */
#endif
    __atomic_fetch_sub(&g_dv_ext_used_b, sz, __ATOMIC_RELAXED);
    dv_book(-(s32)sz);
}

u32 WS_STDCALL dv_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot)
{
    u32 sz = DV_PG(n), va, req_hi = hi;
    if (!g_dv_arena_tried) dv_arena_init();
    if (sz < n) { __atomic_fetch_add(&dv_refused, 1u, __ATOMIC_RELAXED); return 0; }
    /* Route cached contiguous dev allocations into the isolated 10 MiB dev arena whenever [lo..hi] allows it. */
    if (g_dv_arena_base && (prot & 0x400u) == 0u) {
        u32 pa = g_dv_arena_base & 0x0FFFFFFFu;
        if (pa >= lo && (pa + g_dv_arena_cap_b - 1u) <= hi) {
            u32 al = align < 0x1000u ? 0x1000u : align;
            return (u32)(uintptr_t)dv_arena_alloc_aligned(sz, al);
        }
    }
    if (!dv_take(sz)) return 0;
    if (hi > 0x054FFFFFu) hi = 0x054FFFFFu;                        /* #1335/#1381/#1380: keep 0x05500000..0x07FE8000 unfragmented for 1080i fb_pool */
    va = dv_kmem(0, n, lo, hi, align, prot);
#ifndef H7_DV_MEM_HOSTTEST
    if (!va) {                                                     /* #95: release idle MEM_ZONE_GENERAL chunks hoarded below 0x04FFFFFF */
        mem_trim_all_idle();
        va = dv_kmem(0, n, lo, hi, align, prot);
        if (!va && req_hi > hi) va = dv_kmem(0, n, lo, req_hi, align, prot);
    }
#else
    (void)req_hi;
#endif
    if (!va) dv_book(-(s32)sz);
    else __atomic_fetch_add(&g_dv_ext_used_b, sz, __ATOMIC_RELAXED);
    return va;
}

void WS_STDCALL dv_contig_free(u32 va, u32 n)                      /* n = the size allocated (the caller keeps it) */
{
    u32 sz;
    if (!va) return;
    if (dv_arena_owns((uintptr_t)va)) { dv_arena_free_ptr((void *)(uintptr_t)va); return; }
    sz = DV_PG(n);
#ifdef H7_DV_MEM_HOSTTEST
    dv_host_kfree(0u, va);
#else
    (*(void (WS_STDCALL **)(u32))0x1D66DC)(va);                    /* MmFreeContiguousMemory */
#endif
    __atomic_fetch_sub(&g_dv_ext_used_b, sz, __ATOMIC_RELAXED);
    dv_book(-(s32)sz);
}

#ifndef H7_DV_MEM_HOSTTEST
#pragma GCC pop_options
#endif
#endif
