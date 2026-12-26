/* mem_tex.c - #1314 (#1292 S1): elastic stock Xbox texture cache (module: memory).
 *
 * #included inside src/memory.c after mem_sound.c (or standalone under -DH7_MEM_TEX_HOSTTEST).
 * Stock Halo CE reserves 22.0 MiB (0x580 * 16 KB) via XPhysicalAlloc at 0x32E74 and
 * lruv_cache_new at 0x3238E, while live 4-scene Xbox 1.6 peaks measure 10.4..17.0 MiB
 * (a10 666, a30 723, b30 1041, c40 1090 pages).
 *
 * #1314 sizes the boot physical pool and restore/borrow constants to 18.0 MiB (0x480 pages,
 * borrow cap 0x47E leaving 0x7D pages even during a 16 MiB Bink borrow), saving 4.00 MiB
 * release RAM on every scene, and dynamically deflates/inflates lruv_cache->page_count
 * ([0x2E2D38] + 0x28) between 8.0 MiB (0x200) and 18.0 MiB (0x480) under src/memory.c
 * free-RAM pressure while skipping GPU-busy/in-flight textures via stock 0x32060
 * (D3DResource_IsBusy) and holding page_count untouched while Bink/zcache borrows tail
 * ([0x2E2D3C] != 0).
 */
#ifndef H7_MEM_TEX_C
#define H7_MEM_TEX_C

#ifdef H7_MEM_TEX_HOSTTEST
#include <stdint.h>
typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
#define TEX_LINK
#else
#pragma GCC push_options
#pragma GCC optimize("Os")
#define TEX_LINK static
#endif

#define TEX_CAP_MAX_PAGES  0x480u /* 18.0 MiB ceiling (1152 * 16 KB) */
#define TEX_CAP_MIN_PAGES  0x300u /* #1351: 12.0 MiB emergency floor (768 * 16 KB) */
#define TEX_EVICT_MIN_AGE  2u     /* #1351: never evict textures touched within last 2 frames */
#define TEX_LOW_WM_PAGES   2048u  /* 8.0 MiB free kernel RAM pressure threshold */

TEX_LINK u32 tex_calc_target_pages(u32 free_pages, u32 cur_pages, u8 borrowed)
{
    u32 want = (free_pages < TEX_LOW_WM_PAGES) ? TEX_CAP_MIN_PAGES : TEX_CAP_MAX_PAGES;
    /* Branchless borrow mask: while Bink/zcache_copy borrows tail ([0x2E2D3C] != 0), hold cur. */
    u32 bmask = (u32)0u - (u32)(borrowed != 0u);
    return (cur_pages & bmask) | (want & ~bmask);
}

#ifndef H7_MEM_TEX_HOSTTEST
u32 g_tex_cap_pages = TEX_CAP_MAX_PAGES;
u32 g_tex_evictions;

static u8 tex_xbox_locked(u32 handle)
{
    u32 ret;
    __asm__ __volatile__(
        "call *%2"
        : "=a"(ret), "+c"(handle)
        : "r"(0x00032060u)
        : "edx", "cc", "memory");
    return (u8)(ret != 0u);
}

static void tex_xbox_delete(void *lru, u32 handle)
{
    u32 fn = 0x000A65A0u;
    g_tex_evictions++;
    __asm__ __volatile__(
        "pushl %%ebx\n\t"
        "pushl %%edi\n\t"
        "movl  %%ecx, %%edi\n\t"
        "movl  %%edx, %%ebx\n\t"
        "call  *%%eax\n\t"
        "popl  %%edi\n\t"
        "popl  %%ebx"
        : "+a"(fn), "+c"(lru), "+d"(handle)
        :
        : "cc", "memory");
}

void mem_tex_tick(u32 avail_pg)
{
    volatile u32 *lru = *(volatile u32 *const *)0x002E2D38u;
    u32 cur = lru[10]; /* lruv_cache + 0x28: page_count (16 KB pages) */
    u8 borrowed = *(volatile u8 *)0x002E2D3Cu;
    u32 tgt = tex_calc_target_pages(avail_pg, cur, borrowed);
    u32 next_cap = cur;
    if (tgt < cur) {
        const u32 *blocks_hdr = (const u32 *)lru[15]; /* +0x3C: blocks data_array* */
        const snd_lruv_blk_t *blks = (const snd_lruv_blk_t *)blocks_hdr[13]; /* +0x34: data ptr */
        next_cap = snd_trim_tail_blocks(blks, lru[14], tgt, lru[12], TEX_EVICT_MIN_AGE,
                                        tex_xbox_locked, tex_xbox_delete, (void *)lru);
    } else if (tgt > cur) {
        next_cap = tgt;
    }
    lru[10] = next_cap;
    g_tex_cap_pages = next_cap;
}

#pragma GCC pop_options
#endif
#endif
