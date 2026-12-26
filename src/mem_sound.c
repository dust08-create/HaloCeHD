/* mem_sound.c - #1291: elastic stock Xbox sound cache (module: memory).
 *
 * #included inside src/memory.c (or compiled standalone under -DH7_MEM_SOUND_HOSTTEST).
 * Stock Halo CE reserves 4.0 MiB (0x400 * 4 KB) via XPhysicalAlloc at 0x32E89 and
 * lruv_cache_new at 0x32D0D, while live levels use ~0.2..1.0 MiB (17..48 blocks).
 *
 * #1291 S1 sizes the initial physical pool to 2.0 MiB (0x200 pages, saving 2.0 MiB
 * release RAM on every scene) and dynamically deflates/inflates lruv_cache->page_count
 * ([0x2E2D2C] + 0x28) between 512 KiB (128 pages) and 2.0 MiB (512 pages) under
 * src/memory.c free-RAM pressure, strictly skipping playing/locked voices via stock
 * xbox_sound_cache_locked_cb (0x326D0) and evicting unlocked tail blocks via stock
 * lruv_cache_block_delete (0xA65A0).
 */
#ifndef H7_MEM_SOUND_C
#define H7_MEM_SOUND_C

#ifdef H7_MEM_SOUND_HOSTTEST
#include <stdint.h>
typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
#else
#pragma GCC push_options
#pragma GCC optimize("Os")
#endif

#define SND_CAP_MAX_PAGES  512u   /* 2.0 MiB ceiling (0x200 * 4 KB) */
#define SND_CAP_MIN_PAGES   64u   /* 256 KiB emergency pressure floor (0x40 * 4 KB) */
#define SND_LOW_WM_PAGES  2048u   /* 8.0 MiB free RAM pressure threshold */

/* Verified Halo CE lruv_block layout (stride 0x1C = 28 B, [lru->blocks_data + 0x34]). */
typedef struct {
    u16 salt;
    u16 pad;
    u32 page_count;
    u32 first_page;
    u32 next_block;
    u32 prev_block;
    u32 last_frame;
    u32 user_data;
} snd_lruv_blk_t;

typedef u8   (*snd_lock_fn)(u32 handle);
typedef void (*snd_del_fn)(void *ctx, u32 handle);

#ifdef H7_MEM_SOUND_HOSTTEST
#define SND_LINK
#else
#define SND_LINK static
#endif

SND_LINK u32 snd_calc_target_pages(u32 free_pages)
{
    return (free_pages < SND_LOW_WM_PAGES) ? SND_CAP_MIN_PAGES : SND_CAP_MAX_PAGES;
}

/* Walk tail-to-head evicting unlocked blocks extending past target_pages.
 * Skips blocks touched within min_age frames ((u32)(cur_frame - b->last_frame) <= min_age)
 * so active-frame textures/sounds are never evicted mid-draw (#1351).
 * Returns the lowest safe page_count >= target_pages (clamped up if a playing voice sits above target). */
SND_LINK u32 snd_trim_tail_blocks(const snd_lruv_blk_t *blks, u32 last_handle, u32 target_pages,
                                  u32 cur_frame, u32 min_age,
                                  snd_lock_fn is_locked, snd_del_fn del_blk, void *del_ctx)
{
    u32 safe_cap = target_pages;
    u32 h = last_handle;
    while (h != 0xFFFFFFFFu) {
        const snd_lruv_blk_t *b = &blks[h & 0xFFFFu];
        u32 prev = b->prev_block;
        u32 end_pg = b->first_page + b->page_count;
        if (end_pg > target_pages) {
            u8 recent = (min_age != 0u && (u32)(cur_frame - b->last_frame) <= min_age) ? 1u : 0u;
            if (!recent && !is_locked(h)) {
                del_blk(del_ctx, h);
            } else if (end_pg > safe_cap) {
                safe_cap = end_pg;
            }
        }
        h = prev;
    }
    return safe_cap;
}

#ifndef H7_MEM_SOUND_HOSTTEST
u32 g_snd_cap_pages = SND_CAP_MAX_PAGES;
u32 g_snd_evictions;

static u8 snd_xbox_locked(u32 handle)
{
    u32 ret;
    __asm__ __volatile__(
        "call *%2"
        : "=a"(ret), "+c"(handle)
        : "r"(0x000326D0u)
        : "edx", "cc", "memory");
    return (u8)(ret != 0u);
}

static void snd_xbox_delete(void *lru, u32 handle)
{
    u32 fn = 0x000A65A0u;
    g_snd_evictions++;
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

void mem_sound_tick(u32 avail_pg)
{
    volatile u32 *lru = *(volatile u32 *const *)0x002E2D2Cu;
    u32 cur = lru[10]; /* lruv_cache + 0x28: page_count (init in 0x32CD0 before first Present) */
    u32 tgt = snd_calc_target_pages(avail_pg);
    u32 next_cap = cur;
    if (tgt < cur) {
        const u32 *blocks_hdr = (const u32 *)lru[15]; /* +0x3C: blocks data_array* */
        const snd_lruv_blk_t *blks = (const snd_lruv_blk_t *)blocks_hdr[13]; /* +0x34: data ptr */
        next_cap = snd_trim_tail_blocks(blks, lru[14], tgt, lru[12], 0u,
                                        snd_xbox_locked, snd_xbox_delete, (void *)lru);
    } else if (tgt > cur) {
        next_cap = tgt;
    }
    lru[10] = next_cap;
    g_snd_cap_pages = next_cap;
}

#pragma GCC pop_options
#endif
#endif
