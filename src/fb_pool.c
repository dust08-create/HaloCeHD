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
#pragma GCC optimize("no-tree-vectorize")

#define FB_POOL_HUGE   0x2A80000u       /* 42.5 MiB: 1080I TB = 3 x 0xAA0000 (10240 x 1088) + Z */
#define FB_POOL_HIGH   0x07FFAFFFu      /* below D3D's (patched) contiguous limit */
#define FB_POOL_ALIGN  0x4000u          /* tile alignment */
#define FB_POOL_PROT   0x404u           /* PAGE_READWRITE | PAGE_WRITECOMBINE (as D3D) */

/* MmAllocateContiguousMemoryEx / MmFreeContiguousMemory (import slots), through the flight recorder's tracked wrappers in dev builds */
#ifdef FLIGHTREC
#define MEM_KALLOC fr_contig_alloc
#define MEM_KFREE  fr_contig_free
#else
#define MEM_KALLOC (*(u32 (GC_STD **)(u32, u32, u32, u32, u32))0x1D6728)
#define MEM_KFREE  (*(void (GC_STD **)(u32))0x1D66DC)
#endif

#ifdef GUARD
void fr_fb_note(u32 va, u32 bytes);     /* dev/fr.c: remember a block's extent so its free can poison the payload */
void fr_fb_poison(u32 va);
#endif

u32 g_fbpool_base, g_fbpool_bump, g_fbpool_end;   /* the reserved block; 0 = no pool (every request goes to the kernel) */
u32 g_fbpool_live;                                /* blocks handed out and not yet freed */
u32 g_fbpool_kernel;                              /* allocations that fell back to the kernel */
u32 g_fbpool_last;                                /* start of the most recent block: the top one is reclaimed on free */
#ifdef FLIGHTREC
u32 g_m64_fb = 0xFFFFFFFFu;                       /* pool bytes under mem64 (-1 = mem64 off), stored by kernel_init from m64_boot */
#endif

/* Boot (kernel_init, before D3D and the game allocate): reserve one contiguous write-combined block that every frame buffer, depth and
 * resolve surface is carved from, so a mode switch never fails from fragmentation. 42.5 MiB = 1080I triple buffering; every mode fits. */
void fb_pool_init(void)
{
    u32 size = FB_POOL_HUGE, base;
#ifdef FLIGHTREC
    if (g_m64_fb != 0xFFFFFFFFu) {      /* under mem64 the ini's m64_fbkb (0 = no pool: D3D allocates per mode, as stock) */
        size = g_m64_fb;
        if (!size) return;
    }
#endif
    base = MEM_KALLOC(size, 0, FB_POOL_HIGH, FB_POOL_ALIGN, FB_POOL_PROT);
    if (!base) return;
    g_fbpool_base = g_fbpool_bump = base;
    g_fbpool_end = base + size;
}

/* stdcall(size, lowest, highest, alignment, protect) like MmAllocateContiguousMemoryEx */
u32 GC_STD fb_pool_alloc(u32 size, u32 lowest, u32 highest, u32 align, u32 prot)
{
    u32 at, top;
    FR_SCOPE(fb_pool_alloc);
    if (g_fbpool_base) {
        at = (g_fbpool_bump + 0x3FFFu) & ~0x3FFFu;
        top = at + size;
        if (top <= g_fbpool_end) {
            g_fbpool_bump = top;
            g_fbpool_last = at;         /* the top block can be reclaimed */
            g_fbpool_live++;
#ifdef GUARD
            fr_fb_note(at, size);
#endif
            return at;
        }
    }
    g_fbpool_kernel++;
    return MEM_KALLOC(size, lowest, highest, align, prot);
}

/* stdcall(ptr) like MmFreeContiguousMemory: a pool block, else the kernel's */
void GC_STD fb_pool_free(u32 ptr)
{
    FR_SCOPE(fb_pool_free);
#ifdef GUARD
    fr_fb_poison(ptr);
#endif
    if (ptr < g_fbpool_base || ptr >= g_fbpool_end) { MEM_KFREE(ptr); return; }
    if (ptr == g_fbpool_last) {         /* most recent block -> give it back */
        g_fbpool_bump = ptr;
        g_fbpool_last = 0;
    }
    if (!--g_fbpool_live) g_fbpool_bump = g_fbpool_base;
}

#pragma GCC pop_options
