/* fb_pool.c - the frame-buffer pool (memory module; #included by occ.c after gpu_ctx.c). Ported from 51_fb_pool.asm (#397, D-arch-118).
 *
 * D3D frees and re-allocates its frame buffers on every mode switch. After maps load, physical memory is fragmented and big contiguous
 * blocks (1080i ~25 MB) fail, so the switch fell back to 720p or crashed. Every D3D frame buffer, AA buffer and depth allocation
 * (InitFB 0x188B45 / 0x188C37 / 0x188D0F, patch table) and the mod's own per-mode surfaces (gpu_surf.c, the MSAA resolve, the hybrid temp)
 * are served from ONE block reserved at boot; FreeFB's MmFreeContiguousMemory (0x188971) goes to fb_pool_free. Bump allocator, reset when
 * every block is back. Worst cases (fit 26 MB): 720 MSAA 2x + triple = 25.8 MB, 1080 double = 24.9 MB.
 *
 * Calling convention: fb_pool_alloc / fb_pool_free are stdcall and are the patch table's targets (D-arch-121: stack-argument sites jump
 * straight into C), so the stock call sites see a kernel-style call: only eax / ecx / edx change. Integer-only (no SSE / MMX), so they
 * need no occ_xsave. The asm callers keep `equ` aliases in 51_fb_pool.asm (the #370 pattern) while they remain. */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define FB_POOL_720    0x1280000u       /* 18.5 MiB: 720P / 480P WIDE / DynRes / GEAA TB + Z + hybrid temp (+24.0 MiB vs 42.5 MiB) */
#define FB_POOL_2X     0x1E00000u       /* 30.0 MiB: 720P 2x MSAA TB + Z + resolve (+12.5 MiB vs 42.5 MiB) */
#define FB_POOL_HUGE   0x2A80000u       /* 42.5 MiB: 1080I TB = 3 x 0xAA0000 (10240 x 1088) + Z, or 720P 4x MSAA */
#define FB_POOL_HIGH   0x07FFAFFFu      /* below D3D's (patched) contiguous limit */
#define FB_POOL_UPPER  0x04000000u      /* the upper 64 MB of a 128 MB console starts here (physical); OXOS must hand the pool out from there (#770) */
#define FB_POOL_ALIGN  0x4000u          /* tile alignment */
#define FB_POOL_PROT   0x404u           /* PAGE_READWRITE | PAGE_WRITECOMBINE (as D3D) */

/* MmAllocateContiguousMemoryEx / MmFreeContiguousMemory (import slots),  */
#define MEM_KALLOC (*(u32 (GC_STD **)(u32, u32, u32, u32, u32))0x1D6728)
#define MEM_KFREE  (*(void (GC_STD **)(u32))0x1D66DC)

u32 g_ram_mb = 128u, g_ram64 = 0u;
static void fb_ram_detect(void)
{
    u32 mm[9], i;
    for (i = 0; i < 9u; i++) mm[i] = 0u;
    mm[0] = 36u;
    if (((s32 (GC_STD *)(u32 *))kx_export(181u))(mm) >= 0 && mm[1]) {
        g_ram_mb = mm[1] >> 8;
        g_ram64  = (u32)(mm[1] <= 16384u);
    }
}
#if defined(TELEM) || defined(PLAYTEST)
void h7_wd_oom_check_ptr(u32 ptr, u16 client_id, u32 req_bytes);
#endif

u32 g_fbpool_base, g_fbpool_bump, g_fbpool_end;   /* the reserved block; 0 = no pool (every request goes to the kernel) */
u32 g_fbpool_live;                                /* blocks handed out and not yet freed */
u32 g_fbpool_kernel;                              /* allocations that fell back to the kernel */
u32 g_fbpool_last;                                /* start of the most recent block: the top one is reclaimed on free */

/* FB_POOL_SIZE_BEGIN (tools/hosttest/fb_pool_test.go compiles this block) */
static u32 fb_pool_bytes_for_mode(u32 phys_h, u32 ms)
{
    u32 samples = ((ms >> 4) & 0xFu) * (ms & 0xFu);
    u32 is_2x = (u32)(samples >= 2u);
    u32 is_huge = (u32)((phys_h >= 1080u) | (samples >= 4u));
    u32 sz = FB_POOL_720 + ((FB_POOL_2X - FB_POOL_720) & (0u - is_2x));
    return (sz & ~(0u - is_huge)) | (FB_POOL_HUGE & (0u - is_huge));
}
/* FB_POOL_SIZE_END */

/* Boot (kernel_init, before D3D and the game allocate): reserve one contiguous write-combined block that every frame buffer, depth and
 * resolve surface is carved from, so a mode switch never fails from fragmentation. 42.5 MiB = 1080I triple buffering; every mode fits. */
/* #770, OXOS only: texture_cache_init (0x32E40) makes four fixed or low allocations right after kernel_init, and its result is used unchecked (a 0 in
 * g_tag_cache_base crashed map_load at 0x35476 with bug check 0x1E, hardware 12-12). The same four calls are made here first and freed again; a
 * refusal stops with a screen (bug check 0x72000002: P1 which, P2 size, P3 lowest, P4 highest). Sizes and ranges as XPhysicalAlloc builds them:
 * an address gives lowest = it, highest = it + size - 1; "anywhere" (-1) gives 0 .. 0x03FFB000 (install_mem_handler_patch). */
static void kern_probe_game_memory(void)
{
    static const u32 sz[4] = {0x345000u, 0x1600000u, 0x1600000u, 0x400000u};
    static const u32 lo[4] = {0x61000u, 0x3A6000u, 0u, 0u};
    static const u32 pr[4] = {4u, 4u, 0x404u, 4u};
    u32 i, hi, v[4];
    for (i = 0; i < 4u; i++) {
        hi = i < 2u ? lo[i] + sz[i] - 1u : 0x03FFB000u;
        v[i] = MEM_KALLOC(sz[i], lo[i], hi, 0, pr[i]);
        if (!v[i]) {
            u32 j = i;
            while (j--) MEM_KFREE(v[j]);
            kern_stop("GAME MEMORY NOT FREE", "A block the game allocates first is taken", 0x72000002u, i + 1u, sz[i], lo[i], hi);
        }
    }
    for (i = 4u; i--;) MEM_KFREE(v[i]);
}

void fb_pool_init(void)
{
    u32 size, lo, base;
    fb_ram_detect();
    /* #1367: 64 MB console skips 42.5 MiB reservation so Halo's 51.3 MiB init fits; fb_pool_alloc uses kernel directly */
    size = FB_POOL_HUGE & (0u - (u32)!g_ram64);
    lo = (0u - (u32)(g_oxos != 0u && !g_ram64)) & FB_POOL_UPPER;
    base = size ? MEM_KALLOC(size, lo, FB_POOL_HIGH, FB_POOL_ALIGN, FB_POOL_PROT) : 0u;
    if (g_oxos && size && (!base || base - 0x80000000u < FB_POOL_UPPER)) {
        /* #770, OXOS only: the kernel's contiguous ceiling is 64 MB, so the pool is absent. Stop here with a screen (bug check 0x72000001: P1 size,
         * P2 base or 0, P3 its physical address or 0). */
        u32 pa = base ? base - 0x80000000u : 0;
        if (base) MEM_KFREE(base);
        kern_stop("GRAPHICS MEMORY MISSING", "No 42.5 MB block above 64 MB: OXOS limit", 0x72000001u, size, base, pa, 0);
    }
    if (g_oxos && size) kern_probe_game_memory();
    if (!base) return;
    g_fbpool_base = g_fbpool_bump = base;
    g_fbpool_end = base + size;
}

/* #1335/#1189: resize fb_pool between FreeFB and InitFB while GPU is idle and g_fbpool_live == 0 */
void fb_pool_resize(u32 phys_h, u32 ms)
{
    u32 want = fb_pool_bytes_for_mode(phys_h, ms);
    u32 lo = (0u - (u32)(g_oxos != 0u)) & FB_POOL_UPPER;
    u32 base;
    if (g_ram64 | g_fbpool_live | (u32)((g_fbpool_end - g_fbpool_base) == want)) return;
    if (g_fbpool_base) {
        MEM_KFREE(g_fbpool_base);
        g_fbpool_base = g_fbpool_bump = g_fbpool_end = g_fbpool_last = 0u;
    }
    base = MEM_KALLOC(want, lo, FB_POOL_HIGH, FB_POOL_ALIGN, FB_POOL_PROT);
    g_fbpool_base = g_fbpool_bump = base;
    g_fbpool_end = base + (want & (0u - (u32)(base != 0u)));
}

/* stdcall(size, lowest, highest, alignment, protect) like MmAllocateContiguousMemoryEx */
u32 GC_STD fb_pool_alloc(u32 size, u32 lowest, u32 highest, u32 align, u32 prot)
{
    u32 at, top;
    if (g_fbpool_base) {
        at = (g_fbpool_bump + 0x3FFFu) & ~0x3FFFu;
        top = at + size;
        if (top <= g_fbpool_end) {
            g_fbpool_bump = top;
            g_fbpool_last = at;         /* the top block can be reclaimed */
            g_fbpool_live++;
            return at;
        }
    }
    g_fbpool_kernel++;
    at = MEM_KALLOC(size, lowest, g_oxos ? FB_POOL_HIGH : highest, align, prot);
#if defined(TELEM) || defined(PLAYTEST)
    h7_wd_oom_check_ptr(at, 0xFB00u, size);
#endif
    return at;
}

/* stdcall(ptr) like MmFreeContiguousMemory: a pool block, else the kernel's */
void GC_STD fb_pool_free(u32 ptr)
{
    if (ptr < g_fbpool_base || ptr >= g_fbpool_end) { MEM_KFREE(ptr); return; }
    if (ptr == g_fbpool_last) {         /* most recent block -> give it back */
        g_fbpool_bump = ptr;
        g_fbpool_last = 0;
    }
    if (!--g_fbpool_live) g_fbpool_bump = g_fbpool_base;
}

/* #1335/#1381: permanent & arena contiguous allocations stay below top 48 MiB
 * (0x05000000..0x07FE0000) reserved for elastic fb_pool so mode switches never fragment it. */
#define GS_HIGHEST        0x04FFFFFFu
#define GS_KALLOC         MEM_KALLOC
#define GS_KFREE          MEM_KFREE

u32 gsurf_perm_bytes, gsurf_perm_fail;    /* permanent bytes allocated / allocations refused */

u32 gsurf_perm_alloc(u32 bytes, u32 protect)
{
    u32 va;
    bytes = (bytes + 0xFFFu) & ~0xFFFu;
    if (!bytes) return 0;
    va = GS_KALLOC(bytes, 0, GS_HIGHEST, 0x1000, protect);
    if (!va) { gsurf_perm_fail++; return 0; }
    if ((va & 0x0FFFFFFFu) + bytes > GS_HIGHEST + 1u) { GS_KFREE(va); gsurf_perm_fail++; return 0; }
    gsurf_perm_bytes += bytes;
    return va;
}

#pragma GCC pop_options
