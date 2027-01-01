/* fb_pool.c - the frame-buffer pool (memory module; #included by occ.c after gpu_ctx.c). Ported from 51_fb_pool.asm (#397, D-arch-118).
 *
 * D3D frees and re-allocates its frame buffers on every mode switch. After maps load, physical memory is fragmented and big contiguous
 * blocks (1080i ~42.5 MiB) fail, so the switch fell back to 720p or crashed. Every D3D frame buffer, AA buffer and depth allocation
 * (InitFB 0x188B45 / 0x188C37 / 0x188D0F, patch table) and the mod's own per-mode surfaces (MSAA resolve, aa1x, hybrid temp)
 * are served from ONE mode-exact block sized by fb_pool_mode_bytes() (#1472: zero slack; reclaims ~4.4 MiB unused hybrid-temp slack in
 * native 720P and includes hybrid temp ONLY in 480P WIDE / IR modes). FreeFB's MmFreeContiguousMemory (0x188971) goes to fb_pool_free.
 *
 * Calling convention: fb_pool_alloc / fb_pool_free are stdcall and are the patch table's targets (D-arch-121: stack-argument sites jump
 * straight into C), so the stock call sites see a kernel-style call: only eax / ecx / edx change. Integer-only (no SSE / MMX), so they
 * need no occ_xsave. The asm callers keep `equ` aliases in 51_fb_pool.asm (the #370 pattern) while they remain. */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define FB_POOL_HIGH   0x07FFAFFFu      /* below D3D's (patched) contiguous limit */
#define FB_POOL_UPPER  0x04000000u      /* the upper 64 MB of a 128 MB console starts here (physical); OXOS must hand the pool out from there (#770) */
#define FB_POOL_ALIGN  0x4000u          /* tile alignment */
#define FB_POOL_PROT   0x404u           /* PAGE_READWRITE | PAGE_WRITECOMBINE (as D3D) */

/* MmAllocateContiguousMemoryEx / MmFreeContiguousMemory (import slots) */
#define MEM_KALLOC (*(u32 (GC_STD **)(u32, u32, u32, u32, u32))0x1D6728)
#define MEM_KFREE  (*(void (GC_STD **)(u32))0x1D66DC)

void mem_trim_all_idle(void);           /* memory.c: return idle arena chunks before resizing fb_pool */
void mem_fb_before_alloc(u32 req_bytes); /* #1380: unconditional reclaim before fb_pool_resize MEM_KALLOC */
extern u32 g_ram_mb, g_ram64;           /* memory.c: detected via MmQueryStatistics (#1367) */
void mem_ram_detect(void);
#if defined(TELEM) || defined(PLAYTEST)
void h7_wd_oom_check_ptr(u32 ptr, u16 client_id, u32 req_bytes);
void mem_sim64_fb_before_resize(u32 old_bytes);
void mem_sim64_fb_before_alloc(u32 req_bytes);
void mem_sim64_fb_after_alloc(u32 got_bytes, u16 cid);
#endif

u32 g_fbpool_base, g_fbpool_bump, g_fbpool_end;   /* the reserved block; 0 = no pool (every request goes to the kernel) */
u32 g_fbpool_live;                                /* blocks handed out and not yet freed */
u32 g_fbpool_kernel;                              /* allocations that fell back to the kernel */
u32 g_fbpool_last;                                /* start of the most recent block: the top one is reclaimed on free */

/* FB_POOL_SIZE_BEGIN (tools/hosttest/fb_pool_test.go and sim64_zero_margin_test.go compile this block) */
static u32 fb_tile_pitch(u32 w)
{
    /* Exact NV2A PFB tile pitch table (D3D8 0x189600 -> 0x18DF58, 32bpp linear surfaces). */
    static const u16 pitches[16] = {
        0x0200u, 0x0300u, 0x0400u, 0x0500u, 0x0600u, 0x0700u, 0x0800u, 0x0A00u,
        0x0C00u, 0x0E00u, 0x1000u, 0x1400u, 0x1800u, 0x1C00u, 0x2800u, 0x3000u
    };
    u32 raw = (w * 4u + 63u) & ~63u, i;
    for (i = 0u; i < 16u; i++)
        if (raw <= (u32)pitches[i]) return (u32)pitches[i];
    return raw;
}

static u32 fb_align16k(u32 b) { return (b + 0x3FFFu) & ~0x3FFFu; }

/* #1472: Mode-exact zero-slack fb_pool footprint (4 KiB aligned).
 * Matches D3D8 CDevice_InitializeFrameBuffers (0x1889F0) + resolve_alloc + aa1x_alloc + hybrid_alloc byte-for-byte:
 *   - Native 720P (1280x720, ms=0, ir=0, bb=2): 3 color + 1 Z = 0xE10000 (14.0625 MiB; reclaims ~4.44 MiB vs 18.5 MiB)
 *   - 480P WIDE (1280x720, ms=0x2011, ir=1, log_h=480): 4x 720p + hybrid_temp (0x258000) = 0x1068000 (16.40625 MiB)
 *   - 480P / 480P ANA (640x480, ms=0, ir=0): 4x 0x12C000 = 0x4B0000 (4.6875 MiB)
 *   - 1080I FIELD (1920x540 -> 544): 4x 0x550000 = 0x1540000 (21.25 MiB)
 *   - 1080I (1920x1080 -> 1088): 4x 0xAA0000 = 0x2A80000 (42.5 MiB) */
static u32 fb_pool_mode_bytes(u32 phys_w, u32 phys_h, u32 ms, u32 ir, u32 bbcount, u32 log_h)
{
    u32 h = (phys_h == 1080u) ? 1088u : ((phys_h == 540u) ? 544u : phys_h);
    u32 aa = ms & 0x3000u;
    u32 sx = aa ? ((ms >> 4) & 0xFu) : 1u;
    u32 sy = aa ? (ms & 0xFu) : 1u;
    u32 samples = sx * sy;
    u32 n_bb = bbcount ? bbcount : 1u; /* InitFB 0x1889FD: max(1, BackBufferCount) */
    u32 p1x = fb_tile_pitch(phys_w);
    u32 s1x = p1x * h;
    u32 saa = fb_tile_pitch(phys_w * sx) * (h * sy);
    u32 total;
    if (!aa) {
        total = fb_align16k((n_bb + 1u) * s1x) + fb_align16k(s1x);
    } else {
        total = fb_align16k(saa) + fb_align16k(saa) + fb_align16k(n_bb * s1x);
    }
    if (samples > 1u) {
        total += fb_align16k(s1x);
        if (ir) total += fb_align16k(s1x);
    } else if (ir) {
        u32 hh = log_h ? log_h : 480u;
        total += fb_align16k(p1x * hh);
    }
    return (total + 0xFFFu) & ~0xFFFu;
}
/* FB_POOL_SIZE_END */

/* #770, OXOS only: texture_cache_init (0x32E40) makes four fixed or low allocations right after kernel_init, and its result is used unchecked (a 0 in
 * g_tag_cache_base crashed map_load at 0x35476 with bug check 0x1E, hardware 12-12). The same four calls are made here first and freed again; a
 * refusal stops with a screen (bug check 0x72000002: P1 which, P2 size, P3 lowest, P4 highest). */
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
    u32 boot_sz = fb_pool_mode_bytes(1280u, 720u, 0u, 0u, 2u, 720u); /* exact 720P boot size (14.0625 MiB; 0 B slack) */
    u32 size, lo, base;
    mem_ram_detect();
    /* #1367: 64 MB console skips upper-64M pool reservation so Halo's 51.3 MiB init fits; fb_pool_alloc uses kernel directly */
    size = boot_sz & (0u - (u32)!g_ram64);
    lo = (0u - (u32)(g_oxos != 0u && !g_ram64)) & FB_POOL_UPPER;
    base = size ? MEM_KALLOC(size, lo, FB_POOL_HIGH, FB_POOL_ALIGN, FB_POOL_PROT) : 0u;
    if (g_oxos && size && (!base || base - 0x80000000u < FB_POOL_UPPER)) {
        u32 pa = base ? base - 0x80000000u : 0;
        if (base) MEM_KFREE(base);
        kern_stop("GRAPHICS MEMORY MISSING", "No 720p pool above 64 MB: OXOS limit", 0x72000001u, size, base, pa, 0);
    }
    if (g_oxos && size) kern_probe_game_memory();
    if (!base) return;
    g_fbpool_base = g_fbpool_bump = base;
    g_fbpool_end = base + size;
}

/* #1335/#1189/#1472: resize fb_pool between FreeFB and InitFB while GPU is idle and g_fbpool_live == 0.
 * Always releases old mode's pool BEFORE computing/acquiring new mode's exact bytes (prevents transient double-spill). */
void fb_pool_resize(u32 phys_w, u32 phys_h, u32 ms, u32 ir, u32 bbcount, u32 log_h)
{
    u32 want = fb_pool_mode_bytes(phys_w, phys_h, ms, ir, bbcount, log_h);
    u32 old_sz = g_fbpool_end - g_fbpool_base;
    u32 lo = (0u - (u32)(g_oxos != 0u)) & FB_POOL_UPPER;
    u32 base;
    if (g_ram64 | g_fbpool_live | (u32)(old_sz == want)) return;
    if (g_fbpool_base) {
        MEM_KFREE(g_fbpool_base);
        g_fbpool_base = g_fbpool_bump = g_fbpool_end = g_fbpool_last = 0u;
#if defined(TELEM) || defined(PLAYTEST)
        mem_sim64_fb_before_resize(old_sz);
#endif
    }
    mem_fb_before_alloc(want);
    base = MEM_KALLOC(want, lo, FB_POOL_HIGH, FB_POOL_ALIGN, FB_POOL_PROT);
    if (!base && want > 0u) {
        mem_trim_all_idle();
        base = MEM_KALLOC(want, 0u, FB_POOL_HIGH, FB_POOL_ALIGN, FB_POOL_PROT);
    }
    g_fbpool_base = g_fbpool_bump = base;
    g_fbpool_end = base + (want & (0u - (u32)(base != 0u)));
#if defined(TELEM) || defined(PLAYTEST)
    mem_sim64_fb_after_alloc(base ? want : 0u, 0xFB00u);
#endif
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

/* #1335/#1381/#1380: permanent & arena contiguous allocations stay below 0x04800000
 * (0x04800000..0x07FE0000) reserved for elastic 1080i fb_pool so mode switches never fragment it. */
#define GS_HIGHEST        0x047FFFFFu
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
