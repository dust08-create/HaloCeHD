/* memory.c -- L1 greedy UMA memory manager runtime (#477, #1472, D-arch-141/142/160-162).
 * Included by occ.c after gpu_arena.c (inside the -Os unity build).
 * Integer-only (no SSE / MMX / tree-vectorize): safe from no-SSE callers and
 * lock-free DPC readers (dv_avail_sample in src/dev/dv_mem.c).
 *
 * Zones:
 *   MEM_ZONE_LOW_DMA : physical < 0x03FFB000, WC (0x404) for NV2A DMA clients.
 *   MEM_ZONE_GENERAL : 0x01A00000..0x04FFFFFF, cached (0x004) + top-down
 *                      MEM_LIFE_FRAME bump arena on the largest general chunk.
 *
 * Zero-margin release & synchronous direct reclaim (#1472):
 *   mem_arena_sweep() runs lazily on the first post-Present mem_frame_tick()
 *   (strictly after Halo's texture_cache_init and D3D init) with ZERO dead
 *   kernel reserve (no arbitrary 4-8 MiB cushions). On allocation demand when
 *   arena/kernel space is exhausted, synchronous direct reclaim trims idle
 *   chunks, shrinks lower-priority mem_sl[] elastic clients (Z_LRU first at
 *   equal priority), notifies Ring-0 OXOS MM v2, and retries once before
 *   refusing. In TELEM/PLAYTEST builds (0 B in release), 64MB SIM enforces a
 *   level-triggered 64 MiB retail cap isolated from the 10 MiB dev arena, with
 *   non-crashing emergency spill into remaining 64..118 MiB RAM.
 */
#define MM_V2_BRIDGE_IMPL 1
#ifndef H7_MEMORY_HOSTTEST
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os", "no-tree-vectorize")
#elif !defined(H7_MEMORY_HOSTTEST_CUSTOM)
#include <stdint.h>
#include <string.h>
#ifndef H720_MEM_MANAGER_IMPL
#define H720_MEM_MANAGER_IMPL 1   /* #1490: the memory manager itself may call raw allocators (see src/mem_poison.h) */
#endif
#include "memory.h"
#ifndef H7_TYPES_DEFINED
typedef uint32_t u32;
typedef int32_t  s32;
typedef uint16_t u16;
typedef uint8_t  u8;
#define H7_TYPES_DEFINED 1
#endif
#define HOST_POOL_VA  0x02000000u
#define HOST_POOL_SZ  (2u << 20)
static uint8_t     host_pool[HOST_POOL_SZ];
static mem_stats_t host_ga_stats;
const mem_stats_t *gpu_arena_stat_current(void) { return &host_ga_stats; }
static u32 mem_vis_ready(u16 slot) { (void)slot; return 1u; }
static void mem_copy_reloc(u32 dst, u32 src, u32 bytes)
{
    if (dst < HOST_POOL_VA || src < HOST_POOL_VA) return;
    if ((dst - HOST_POOL_VA) + bytes > HOST_POOL_SZ) return;
    if ((src - HOST_POOL_VA) + bytes > HOST_POOL_SZ) return;
    memmove(host_pool + (dst - HOST_POOL_VA), host_pool + (src - HOST_POOL_VA), bytes);
}
#endif

#define MEM_MAX_CHUNKS        12u
#define MEM_TAG_TAIL_CH       MEM_MAX_CHUNKS /* #1293 S1: external map-only slot (never kernel-trimmed) */
#define MEM_CH_SLOTS          (MEM_MAX_CHUNKS + 1u)
#define MEM_TAG_CACHE_SIZE    0x01600000u    /* stock 22 MiB g_tag_cache_base ([0x2E2D18]) */
#define MEM_TAG_TAIL_ALIGN    0x00001000u    /* 4 KiB page rounding above tag_data + max(sbsp) */
#define MEM_MAX_SPANS         96u
#define MEM_MAX_SLOTS         48u
#define MEM_MAX_RETIRE        8u
#define MEM_FL_SHRINK         1u
#define MEM_FL_Z_LRU          2u
#define MEM_FL_USAGE_FLOOR    4u
#define MEM_FL_FENCE_DEFER    8u
#define MEM_REP_WORDS         (MEM_REPORT_COUNT / 32u)
#define MEM_LOW_MAX           0x03FFAFFFu
#define MEM_GEN_LO            0x01A00000u
#define MEM_GEN_HI            0x054FFFFFu /* #1335/#1380: keep 0x05500000..0x07FE8000 (42.9 MiB) unfragmented for elastic 1080i fb_pool */
#define MEM_PROT_WC           0x404u
#define MEM_PROT_CACHED       0x004u
#define MEM_KRNL_ZERO_PG      4u         /* 16 KiB (= OXOS_MM_RESERVE_MAX) emergency kernel breathing room only */
#define MEM_LOW_DMA_CAP       (4u << 20) /* cap low-DMA WC harvest to 4 MiB until low clients migrate */
#define MEM_MIN_CHUNK         (256u << 10)
#define MEM_MAX_CHUNK         (4u << 20)
#define MEM_DEF_ALIGN         64u
#define MEM_PRESS_FRAMES      4u
#define MEM_ZONE_MASK_ALL     3u         /* bit 0 = GENERAL, bit 1 = LOW_DMA */

struct mem_chunk {
    u32 base, size, frame_top;
    u8  zone, in_use;
};
struct mem_span {
    u32 base, size;
    u8  chunk, used;
};
struct mem_slot {
    u32 id, base, size, min_b, max_b, step_b;
    u32 want_size;          /* pending shrink target when MEM_FL_SHRINK is set */
    u32 dwell_until;        /* mem_frame_seq before this slot may be stolen again */
    u8  profile, chunk, parent_feat, refault_guard;
    u8  flags, rsv0, rsv1, rsv2;
};
/* tools/xbx/cmd_floor_crush.go reads mem_sl[] raw off the console with these exact offsets (#1490) */
_Static_assert(sizeof(struct mem_slot) == 40u && __builtin_offsetof(struct mem_slot, size) == 8u &&
               __builtin_offsetof(struct mem_slot, min_b) == 12u && __builtin_offsetof(struct mem_slot, max_b) == 16u && __builtin_offsetof(struct mem_slot, profile) == 32u,
               "struct mem_slot layout is read by xbx floor-crush");
struct mem_retire_ent {
    u32 base, size;
    u16 slot;
    u8  chunk, used;
};
struct mem_elast_ent {
    u32 peak_b, used_b, win_cur, win_prev;
    u32 frame_used, fixed_hdr_b, elem_b, grow_q, disk_max_b, target_b;
    u32 last_shrink_epoch;
    mem_rebind_fn on_rebind;
    void *ctx;
    mem_handle_t *hptr;
    u16 client_id, hwm_low, grows, deg_fr, ooms, misses;
    u8  pf_stage, bound, win_fr, domain;
};

static struct mem_chunk mem_ch[MEM_CH_SLOTS]   __attribute__((aligned(4)));
static struct mem_span  mem_sp[MEM_MAX_SPANS]  __attribute__((aligned(4)));
static struct mem_slot  mem_sl[MEM_MAX_SLOTS]  __attribute__((aligned(4)));
static struct mem_elast_ent mem_el[MEM_MAX_SLOTS] __attribute__((aligned(4)));
static struct mem_retire_ent mem_ret[MEM_MAX_RETIRE] __attribute__((aligned(4)));
#if defined(TELEM) || defined(PLAYTEST) || defined(H7_MEMORY_HOSTTEST)
static mem_oom_fault_t  mem_oom_last __attribute__((aligned(4)));
#endif
static u32              mem_rep_bm[MEM_REP_WORDS] __attribute__((aligned(4)));
static mem_stats_t      mem_st_own __attribute__((aligned(4)));
static mem_stats_t      mem_st_comb __attribute__((aligned(4)));
static u32              mem_next_id = 1u, mem_frame_seq;
static u32              mem_free_now, mem_free_win_min, mem_krnl_avail_kb;
static u32              mem_ga_ref_prev, mem_ga_deg_prev;
uint32_t                mem_frame_leaks; /* #1206 Slice 5: frame-arena handles swept by safety net (0 = clean requester releases) */
u32                     g_ram_mb = 128u, g_ram64 = 0u; /* #1367: physical RAM detection via MmQueryStatistics */
static u8               mem_swept, mem_frame_chunk = 0xFFu, mem_low_wb_chunk = 0xFFu, mem_press_latch, mem_frame_live, mem_shrink_pend;
#if !defined(H7_MEMORY_HOSTTEST) || defined(H7_MEMORY_HOSTTEST_SIM64)
void mem_sound_tick(u32 avail_pg);
void mem_tex_tick(u32 avail_pg);
void seam_mm_map_end(void);
void seam_mm_idle_tick(void);
#endif
#if defined(TELEM) || defined(PLAYTEST) || defined(H7_MEMORY_HOSTTEST_SIM64)
#define MEM_SIM64_EN         1
#define MEM_SIM64_CAP_B      (64u << 20)
#define MEM_SIM64_CAP_KB     mem_sim64_cap_kb()   /* #1380: live g_sim_cap_mb (xbx floor-crush steps it 64->48->40->32) */
#define MEM_SIM64_HYST_KB    (mem_sim64_cap_kb() - 512u)  /* 512 KiB hysteresis to clear g_sim64_at_cap */
#define MEM_SIM64_BACKOFF_FR 120u    /* #1472: back off periodic reclaim when all elastic slots are already at floor */
#define MEM_CH_FL_SPILL      1u      /* dev-only emergency spill chunk tag */
extern u8  set_sim64;
extern u32 dv_mem, dv_img, g_dv_arena_cap_b, g_dv_arena_used_b, g_dv_ext_used_b;
void dv_arena_init(void);
u32 g_sim64_cap_b = MEM_SIM64_CAP_B;
volatile u32 g_sim_cap_mb = 64u;   /* pokeable simulated RAM cap in MiB (clamped 16..128 on use); default = the 64 MiB retail box */
static inline u32 mem_sim64_cap_kb(void)
{
    u32 mb = g_sim_cap_mb;
    mb = mb < 16u ? 16u : (mb > 128u ? 128u : mb);
    g_sim64_cap_b = mb << 20;
    return mb << 10;
}
u32 g_sim64_rel_used_b, g_sim64_spill_b, g_sim64_spill_peak_b, g_sim64_last_oom_cid;
u32 g_sim64_oom_hit, g_sim64_raw_kb, g_sim64_dv_kb, g_sim64_est_rel_kb, g_sim64_peak_kb;
u32 g_sim64_reclaim_calls;
u8  g_sim64_at_cap;
static u32 mem_sim64_reclaim_cool;
static u32 mem_sl_spill[MEM_MAX_SLOTS] __attribute__((aligned(4)));
static u8  mem_ch_flags[MEM_CH_SLOTS]  __attribute__((aligned(4)));
static u32 g_sim64_fb_spill_b;
#if !defined(H7_MEMORY_HOSTTEST)
void h7_wd_oom_recover_gated(u32 in_drill, u16 stage, u16 client_id, u32 req_bytes, u32 free_kb);
#endif
#endif

#ifdef TELEM
uint32_t mem_inj_mode;
uint32_t mem_press_force; /* #1250: 1 = hold max pressure across bench scenes (xbx --mem-pressure) */
uint32_t mem_drill_req;
uint32_t mem_drill_res[8] __attribute__((aligned(4)));
static u8 mem_in_drill;
static void mem_drill_run(void);
void dev_mem_pressure_tick(void);
#endif

static inline u32 mem_up(u32 v, u32 a) { return (v + (a - 1u)) & ~(a - 1u); }
static inline u32 mem_chunk_limit(u8 c) { return mem_ch[c].base + mem_ch[c].frame_top; }

/* ---- #1380: Branchless Ring-0 OXOS MM v2 bridge (ordinal 453; 100% --cov-branch-elf) ---- */
static u16 mm_fb_bn_cpu_q8, mm_fb_bn_gpu_q8;
static u32 mem_reclaim_epoch;
#ifdef H7_MEMORY_HOSTTEST
const uint32_t *mem_ht_pf_us;
uint32_t        mem_ht_pf_n;
#endif
static const struct { u8 vis, play; } mm_fb_feat_imp[MM_FEAT_COUNT] = OXOS_MM_FEAT_IMP_INIT;
static uint32_t mm_noop_bind(uint32_t *h, const oxos_mm_contract_t *c, uint32_t b) { (void)h; (void)c; (void)b; return 0u; }
static void     mm_noop_u32(uint32_t a) { (void)a; }
static uint32_t mm_noop_need(uint32_t h, uint32_t b) { (void)h; (void)b; return 0u; }
static void    *mm_noop_alloc(uint32_t b) { (void)b; return 0; }
static void     mm_noop_free(void *p) { (void)p; }
static void     mm_noop_gov(uint16_t cpu_q8, uint16_t gpu_q8, uint8_t press) { (void)press; mm_fb_bn_cpu_q8 = cpu_q8; mm_fb_bn_gpu_q8 = gpu_q8; }
static uint32_t mm_noop_recl(uint32_t b, uint32_t ms) { (void)b; (void)ms; return 0u; }
static uint32_t mm_noop_inf(void) { return 0u; }
static uint32_t mm_noop_reg(const mm_page_backend_ops_t *o) { (void)o; return 0u; }
static int      mm_noop_ds(uint32_t h, uint32_t k, const void *b, uint32_t l) { (void)h; (void)k; (void)b; (void)l; return 0; }
static uint32_t mm_noop_df(uint32_t h, uint32_t k, void *d, uint32_t c) { (void)h; (void)k; (void)d; (void)c; return 0u; }
static void     mm_noop_led(oxos_mm_ledger_t *o) { memset(o, 0, sizeof(*o)); }
static void     mm_noop_zst(oxos_zram_stats_t *o) { memset(o, 0, sizeof(*o)); }
static void     mm_noop_spf(const uint32_t *t, uint32_t n) { (void)t; (void)n; }
static uint32_t mm_noop_score(uint8_t parent_feat, uint32_t pf_cost_us, uint16_t miss_cnt, uint8_t refault_guard, uint32_t reclaimable_b)
{
    u32 bn = mm_fb_bn_cpu_q8 > mm_fb_bn_gpu_q8 ? (u32)mm_fb_bn_cpu_q8 : (u32)mm_fb_bn_gpu_q8;
    u32 delta_kb = reclaimable_b >= 1024u ? ((reclaimable_b + 1023u) >> 10) : 1u;
    u32 pf = parent_feat < (u8)MM_FEAT_COUNT ? (u32)parent_feat : (u32)MM_FEAT_NONE;
    u32 num;
    if (!bn) bn = 256u;
    num = (bn * pf_cost_us)
        + (((u32)mm_fb_feat_imp[pf].vis + (u32)mm_fb_feat_imp[pf].play) << 10)
        + ((u32)miss_cnt << 8)
        + ((u32)refault_guard << 11);
    return num / delta_kb;
}

static const oxos_mm_v2_api_t k_mm_noop_api = {
    OXOS_MM_V2_ABI_VER, (uint32_t)sizeof(oxos_mm_v2_api_t),
    mm_noop_bind, mm_noop_u32, mm_noop_need, mm_noop_alloc, mm_noop_free,
    mm_noop_gov, mm_noop_u32, mm_noop_recl, mm_noop_inf, mm_noop_reg,
    mm_noop_ds, mm_noop_df, mm_noop_led, mm_noop_zst,
    0, mm_noop_spf, mm_noop_score
};
static const oxos_mm_v2_api_t *g_mm_api = &k_mm_noop_api;

const oxos_mm_v2_api_t *mem_v2_api_get(void) { return g_mm_api; }

void mm_bridge_attach(const oxos_mm_v2_api_t *api)
{
    uintptr_t p = (uintptr_t)api;
    uintptr_t fb = (uintptr_t)&k_mm_noop_api;
    uintptr_t mask = (uintptr_t)0 - (uintptr_t)(p != 0u);
    g_mm_api = (const oxos_mm_v2_api_t *)((p & mask) | (fb & ~mask));
}

#ifndef H7_MEMORY_HOSTTEST
static const oxos_mm_v2_api_t *GC_STD mm_noop_get_api(u32 ver) { (void)ver; return &k_mm_noop_api; }

void mem_v2_boot_attach(void)
{
    typedef const oxos_mm_v2_api_t *(GC_STD *mm_v2_get_fn)(u32);
    u8 *b = (u8 *)0x80010000u;
    u32 nt = *(u32 *)(b + 0x3Cu), ed = *(u32 *)(b + nt + 0x78u);
    u32 nfn = *(u32 *)(b + ed + 0x14u);
    u32 idx = OXOS_MM_V2_ORDINAL - *(u32 *)(b + ed + 0x10u);
    u32 ok_idx = (u32)(idx < nfn);
    u32 safe_i = idx & (0u - ok_idx);
    u32 rva = *(u32 *)(b + *(u32 *)(b + ed + 0x1Cu) + 4u * safe_i) & (0u - ok_idx);
    uintptr_t mask = (uintptr_t)0 - (uintptr_t)(rva != 0u);
    mm_v2_get_fn fn = (mm_v2_get_fn)((((uintptr_t)(b + rva)) & mask) | (((uintptr_t)mm_noop_get_api) & ~mask));
    mm_bridge_attach(fn(OXOS_MM_V2_ABI_VER));
}
#endif

uint32_t mem_bind_client_v2(uint32_t *h, const oxos_mm_contract_t *c, uint32_t init_b) { return g_mm_api->bind(h, c, init_b); }
void     mem_unbind_client_v2(uint32_t h) { g_mm_api->unbind(h); }
uint32_t mem_need_v2(uint32_t h, uint32_t live_b) { return g_mm_api->need(h, live_b); }
uint32_t mem_shrink_sync_v2(uint32_t need_b, uint32_t max_score) { return g_mm_api->reclaim_sync(need_b, max_score); }
int      mem_disk_store_v2(uint32_t h, uint32_t key, const void *buf, uint32_t len) { return g_mm_api->disk_store(h, key, buf, len); }
uint32_t mem_disk_fetch_v2(uint32_t h, uint32_t key, void *dst, uint32_t cap) { return g_mm_api->disk_fetch(h, key, dst, cap); }
uint32_t mem_unaccounted_v2(void) { oxos_mm_ledger_t l; g_mm_api->ledger(&l); return l.unaccounted_b; }
uint32_t mem_v2_free_bytes(void) { oxos_mm_ledger_t l; g_mm_api->ledger(&l); return l.free_b; }
void     mem_zram_stats_v2(oxos_zram_stats_t *out) { g_mm_api->zram_stats(out); }

#if defined(TELEM) || defined(PLAYTEST) || defined(H7_MEMORY_HOSTTEST)
uint32_t mem_sim64_pressure_pg(uint32_t est_rel_kb)
{
    u32 rem = (est_rel_kb < 65536u) ? (65536u - est_rel_kb) : 0u;
    return rem >> 2;
}
#endif

#ifndef H7_MEMORY_HOSTTEST
static u32 mem_vis_ready(u16 slot)
{
    u32 cnt = 0, ts[2] = { 0, 0 };
    return ((u32 (GC_STD *)(u32, u32 *, u32 *))STK_D3D_GETVIS)((u32)slot, &cnt, ts) == 0u;
}
static void mem_copy_reloc(u32 dst, u32 src, u32 bytes)
{
    /* Forward byte copy: safe for non-overlapping spans and downward overlap (dst < src). */
    u8 *d = (u8 *)(uintptr_t)dst; const u8 *s = (const u8 *)(uintptr_t)src;
    while (bytes--) *d++ = *s++;
}
#endif

static struct mem_slot *mem_slot_find(u32 id)
{
    u32 i;
    if (!id) return 0;
    for (i = 0; i < MEM_MAX_SLOTS; i++) if (mem_sl[i].id == id) return &mem_sl[i];
    return 0;
}

static void mem_sync_free(void)
{
    u32 avail = mem_st_own.capacity_bytes > mem_st_own.used_bytes
              ? mem_st_own.capacity_bytes - mem_st_own.used_bytes : 0u;
    __atomic_store_n(&mem_free_now, avail, __ATOMIC_RELAXED);
    if (!mem_st_own.capacity_bytes || avail < __atomic_load_n(&mem_free_win_min, __ATOMIC_RELAXED))
        __atomic_store_n(&mem_free_win_min, avail, __ATOMIC_RELAXED);
}

static void mem_charge(u32 bytes, u32 add)
{
    if (add) {
        mem_st_own.used_bytes += bytes;
        if (mem_st_own.used_bytes > mem_st_own.high_water_bytes)
            mem_st_own.high_water_bytes = mem_st_own.used_bytes;
    } else {
        mem_st_own.used_bytes = mem_st_own.used_bytes > bytes ? mem_st_own.used_bytes - bytes : 0u;
    }
    mem_sync_free();
}

static u32 mem_fail(mem_handle_t *out, u8 st)
{
    if (out) out->status = st;
    mem_st_own.refused_count++;
    mem_press_latch = MEM_PRESS_FRAMES;
    return (u32)st;
}

#ifndef H7_MEMORY_HOSTTEST
static u32 mem_krnl_query(u32 *tot_pg, u32 *avail_pg)
{
    u32 mm[9], i;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = 36u;
    if (((s32 (GC_STD *)(u32 *))kx_export(181u))(mm) < 0 || !mm[1]) return 0;
    *tot_pg = mm[1]; *avail_pg = mm[2];
    return 1u;
}
#endif

static struct mem_span *mem_span_free_slot(void)
{
    u32 i;
    for (i = 0; i < MEM_MAX_SPANS; i++)
        if (!mem_sp[i].size) return &mem_sp[i];
    return 0;
}

static struct mem_span *mem_span_find(u8 chunk, u32 base, u8 used)
{
    u32 i;
    for (i = 0; i < MEM_MAX_SPANS; i++)
        if (mem_sp[i].size && mem_sp[i].used == used &&
            mem_sp[i].chunk == chunk && mem_sp[i].base == base)
            return &mem_sp[i];
    return 0;
}

static struct mem_span *mem_span_find_prev_free(u8 chunk, u32 base)
{
    u32 i;
    for (i = 0; i < MEM_MAX_SPANS; i++)
        if (mem_sp[i].size && !mem_sp[i].used &&
            mem_sp[i].chunk == chunk && mem_sp[i].base + mem_sp[i].size == base)
            return &mem_sp[i];
    return 0;
}

static int mem_chunk_add(u32 base, u32 size, u8 zone)
{
    u32 c;
    struct mem_span *sp = mem_span_free_slot();
    for (c = 0; c < MEM_MAX_CHUNKS; c++) if (!mem_ch[c].in_use) break;
    if (c >= MEM_MAX_CHUNKS || !sp) return -1;
    mem_ch[c].base = base; mem_ch[c].size = size; mem_ch[c].frame_top = size;
    mem_ch[c].zone = zone; mem_ch[c].in_use = 1u;
    sp->base = base; sp->size = size; sp->chunk = (u8)c; sp->used = 0;
    mem_st_own.capacity_bytes += size;
    /* Keep mm[2] + mem_free_win_min invariant as kernel pages transfer into arena chunks. */
    __atomic_fetch_add(&mem_free_win_min, size, __ATOMIC_RELAXED);
    if (zone == (u8)MEM_ZONE_GENERAL &&
        (mem_frame_chunk >= MEM_MAX_CHUNKS || size >= mem_ch[mem_frame_chunk].size))
        mem_frame_chunk = (u8)c;
    mem_sync_free();
    return (int)c;
}

#if defined(H7_MEMORY_HOSTTEST) && !defined(H7_MEMORY_HOSTTEST_CUSTOM)
void mem_arena_sweep(void)
{
    mem_swept = 1u;
    (void)mem_chunk_add(HOST_POOL_VA, 1024u << 10, (u8)MEM_ZONE_GENERAL);
    (void)mem_chunk_add(HOST_POOL_VA + (1024u << 10), 512u << 10, (u8)MEM_ZONE_LOW_DMA);
}
#endif

#if !defined(H7_MEMORY_HOSTTEST) || defined(H7_MEMORY_HOSTTEST_SIM64)
static void mem_chunk_trim_idle(u32 need_pg)
{
    u32 c, s, freed_pg = 0;
    for (c = MEM_MAX_CHUNKS; c-- && freed_pg < need_pg; ) {
        u32 busy = 0;
        if (!mem_ch[c].in_use || c == mem_low_wb_chunk || (c == mem_frame_chunk && mem_frame_live)) continue;
        for (s = 0; s < MEM_MAX_SPANS; s++)
            if (mem_sp[s].size && mem_sp[s].chunk == (u8)c && mem_sp[s].used) { busy = 1u; break; }
        if (busy) continue;
        for (s = 0; s < MEM_MAX_SPANS; s++)
            if (mem_sp[s].size && mem_sp[s].chunk == (u8)c) mem_sp[s].size = 0;
        MEM_KFREE(mem_ch[c].base);
        mem_st_own.capacity_bytes = mem_st_own.capacity_bytes > mem_ch[c].size
                                  ? mem_st_own.capacity_bytes - mem_ch[c].size : 0u;
        if (c == mem_frame_chunk) mem_frame_chunk = 0xFFu;
        freed_pg += mem_ch[c].size >> 12;
        mem_ch[c].in_use = 0; mem_ch[c].base = 0; mem_ch[c].size = 0;
#ifdef MEM_SIM64_EN
        mem_ch_flags[c] = 0u;
#endif
    }
    if (freed_pg) mem_sync_free();
}

void mem_trim_all_idle(void) { mem_chunk_trim_idle(0xFFFFFFFFu); }

#ifndef H7_MEMORY_HOSTTEST
/* #1380 Wave B1: allocate one 4 KB contiguous low-64M page for MmPersistContiguousMemory
 * LaunchDataPage during warm self-relaunch (sv_relaunch_self); 0 B resident during boot/menu/gameplay. */
void *mem_alloc_persist_page(void)
{
    return (void *)MEM_KALLOC(0x1000u, 0u, 0x03FFFFFFu, 0x1000u, 4u);
}
#endif

/* #1351/#1472: Zero-margin on-demand chunk refill (0 dead kernel reserve).
 * Allocates right up to physical avail_pg, honoring MEM_LOW_DMA_CAP and MEM_MAX_CHUNKS. */
static u32 mem_chunk_refill(u8 zone, u32 need_bytes, u32 low64)
{
    u32 tot_pg, avail_pg, avail_b, sz, va, cur_low = 0u, c, lo, hi, prot;
    if (!mem_krnl_query(&tot_pg, &avail_pg)) return 0u;
    avail_b = avail_pg << 12;
    sz = mem_up(need_bytes, 0x1000u);
    if (sz > MEM_MAX_CHUNK || !sz) return 0u;
    if (zone == (u8)MEM_ZONE_GENERAL && !low64 && sz < (2u << 20) && avail_b >= (4u << 20)) sz = 2u << 20;
    if (sz < MEM_MIN_CHUNK && avail_b >= MEM_MIN_CHUNK) sz = MEM_MIN_CHUNK;
    for (c = 0u; c < MEM_MAX_CHUNKS; c++)
        cur_low += (mem_ch[c].in_use && mem_ch[c].zone == (u8)MEM_ZONE_LOW_DMA) ? mem_ch[c].size : 0u;
    if (sz > avail_b || (zone == (u8)MEM_ZONE_LOW_DMA && cur_low + sz > MEM_LOW_DMA_CAP)) return 0u;
    lo = (zone == (u8)MEM_ZONE_LOW_DMA || low64) ? 0u : MEM_GEN_LO;
    hi = (zone == (u8)MEM_ZONE_LOW_DMA || low64) ? MEM_LOW_MAX : MEM_GEN_HI;
    prot = (zone == (u8)MEM_ZONE_LOW_DMA) ? MEM_PROT_WC : MEM_PROT_CACHED;
    va = MEM_KALLOC(sz, lo, hi, 0x1000u, prot);
    if (!va) return 0u;
    if (mem_chunk_add(va, sz, zone) < 0) { MEM_KFREE(va); return 0u; }
    mem_sync_free();
    return 1u;
}

void mem_arena_sweep(void)
{
    u32 tot_pg, avail_pg, budget, low_cap, low_got = 0, gen_got = 0, sz, n_ch = 0;
    u32 low_wb_va = 0u, low_wb_sz = 0u;
    mem_swept = 1u;
#ifdef MEM_SIM64_EN
    /* #1472: Reserve isolated 10 MiB dev arena above 64 MiB BEFORE release sweep harvests remaining RAM. */
    dv_arena_init();
#endif
    if (!mem_krnl_query(&tot_pg, &avail_pg) || !avail_pg) return;
    budget = avail_pg << 12; /* #1472: zero dead kernel reserve in release */
    if (tot_pg > 20480u) {
        low_wb_sz = MEM_MIN_CHUNK > (256u << 10) ? MEM_MIN_CHUNK : (256u << 10);
        if (budget >= low_wb_sz) {
            low_wb_va = MEM_KALLOC(low_wb_sz, MEM_GEN_LO, MEM_LOW_MAX, 0x1000u, MEM_PROT_CACHED);
            if (low_wb_va) {
                mem_low_wb_chunk = (u8)mem_chunk_add(low_wb_va, low_wb_sz, (u8)MEM_ZONE_GENERAL);
                n_ch++;
                budget -= low_wb_sz;
            }
        }
    }
    low_cap = budget >> 2;
    if (low_cap < (1536u << 10) && budget >= (3u << 20)) low_cap = 1536u << 10;
    if (low_cap > MEM_LOW_DMA_CAP) low_cap = MEM_LOW_DMA_CAP;
    for (sz = MEM_MAX_CHUNK; sz >= MEM_MIN_CHUNK && budget >= MEM_MIN_CHUNK; sz >>= 1) {
        while (budget >= sz) {
            /* Guarantee GENERAL gets a large frame chunk, without starving LOW_DMA below low_cap. */
            u32 want_low = (gen_got > 0u && low_got + sz <= low_cap) ? 1u : 0u;
            u32 va;
            u8 zone = (u8)MEM_ZONE_LOW_DMA;
            if (n_ch >= MEM_MAX_CHUNKS) break;
            if (!want_low && low_got < low_cap && budget - sz < low_cap - low_got) break;
            va = want_low ? MEM_KALLOC(sz, 0u, MEM_LOW_MAX, 0x1000u, MEM_PROT_WC) : 0u;
            if (!va) {
                va = MEM_KALLOC(sz, MEM_GEN_LO, MEM_GEN_HI, 0x1000u, MEM_PROT_CACHED);
                zone = (u8)MEM_ZONE_GENERAL;
            }
            if (!va) break;
            if (mem_chunk_add(va, sz, zone) < 0) { MEM_KFREE(va); break; }
            n_ch++;
            if (zone == (u8)MEM_ZONE_LOW_DMA) low_got += sz; else gen_got += sz;
            budget -= sz;
        }
    }
    /* Re-baseline win_min after initial harvest so dv_avail_sample never pairs post-sweep mm[2] with pre-sweep 0. */
    __atomic_store_n(&mem_free_win_min, __atomic_load_n(&mem_free_now, __ATOMIC_RELAXED), __ATOMIC_RELAXED);
}
#else
static void mem_chunk_trim_idle(u32 need_pg) { (void)need_pg; }
typedef u32 (*mem_host_refill_fn)(u8 zone, u32 need_bytes, u32 low64);
static mem_host_refill_fn mem_host_refill_cb;
static u32 mem_chunk_refill(u8 zone, u32 need_bytes, u32 low64)
{
    return mem_host_refill_cb ? mem_host_refill_cb(zone, need_bytes, low64) : 0u;
}
#endif

/* ---- Centralized NV2A visibility report-slot pool (0x480..0x4FF; #477 B3b, #1206 Slice 2) ---- */
uint16_t mem_report_alloc(uint32_t owner_id)
{
    u32 w, b;
    if (!owner_id) return (uint16_t)MEM_REPORT_NONE;
    for (w = 0; w < MEM_REP_WORDS; w++) {
        u32 inv = ~mem_rep_bm[w];
        if (!inv) continue;
        b = (u32)__builtin_ctz(inv);
        mem_rep_bm[w] |= (1u << b);
        return (uint16_t)(MEM_REPORT_BASE + (w << 5) + b);
    }
    return (uint16_t)MEM_REPORT_NONE;
}

uint32_t mem_report_free(uint16_t slot)
{
    u32 idx, w, mask;
    if (slot < MEM_REPORT_BASE || slot >= MEM_REPORT_BASE + MEM_REPORT_COUNT) return 0u;
    idx = (u32)(slot - MEM_REPORT_BASE);
    w = idx >> 5; mask = 1u << (idx & 31u);
    if ((mem_rep_bm[w] & mask) == 0u) return 0u;
    mem_rep_bm[w] &= ~mask;
    return 1u;
}

uint32_t mem_report_used_count(void)
{
    u32 w, v, n = 0;
    for (w = 0; w < MEM_REP_WORDS; w++)
        for (v = mem_rep_bm[w]; v; v &= v - 1u)
            n++;
    return n;
}

static u32 mem_span_alloc(u8 zone, u32 bytes, u32 align, u32 low64, u32 map_only_ok, u8 *out_chunk)
{
    u32 i, pass, best_sz = 0xFFFFFFFFu;
    int best = -1;
    if (!bytes) return 0;
    if (align < MEM_DEF_ALIGN) align = MEM_DEF_ALIGN;
    for (pass = 0u; pass < 2u && best < 0; pass++) {
        for (i = 0; i < MEM_MAX_SPANS; i++) {
            u32 b, e, lim, ab;
            u8 ch;
            if (!mem_sp[i].size || mem_sp[i].used) continue;
            ch = mem_sp[i].chunk;
            if (mem_ch[ch].zone != zone) continue;
            if (ch == (u8)MEM_TAG_TAIL_CH && !map_only_ok) continue;
            if (low64 && ((mem_ch[ch].base & 0x7FFFFFFFu) + mem_ch[ch].size - 1u) > MEM_LOW_MAX) continue;
            if (!low64 && ch == mem_low_wb_chunk) continue; /* keep <64 MiB WB chunk strictly reserved for MEM_FLAG_LOW_64M */
            b = mem_sp[i].base; e = b + mem_sp[i].size; lim = mem_chunk_limit(ch);
            if (e > lim) e = lim;
            ab = mem_up(b, align);
            if (ab >= e || e - ab < bytes) continue;
            if (mem_sp[i].size < best_sz) { best_sz = mem_sp[i].size; best = (int)i; }
        }
    }
    if (best < 0) return 0;
    {
        u32 b = mem_sp[best].base, sz = mem_sp[best].size, c = mem_sp[best].chunk;
        u32 ab = mem_up(b, align), lead = ab - b, tail = (b + sz) - (ab + bytes);
        struct mem_span *sp;
        if (lead) {
            sp = mem_span_free_slot();
            if (!sp) return 0;
            sp->base = b; sp->size = lead; sp->chunk = (u8)c; sp->used = 0;
        }
        if (tail) {
            sp = mem_span_free_slot();
            if (sp) { sp->base = ab + bytes; sp->size = tail; sp->chunk = (u8)c; sp->used = 0; }
            else {
                bytes += tail;
            }
        }
        mem_sp[best].base = ab; mem_sp[best].size = bytes; mem_sp[best].used = 1u;
        *out_chunk = (u8)c;
        return ab;
    }
}

static u32 mem_span_alloc_or_refill(u8 zone, u32 bytes, u32 align, u32 low64, u32 map_only_ok, u8 *allow_refill, u8 *out_chunk)
{
    u32 va = mem_span_alloc(zone, bytes, align, low64, map_only_ok, out_chunk);
    u32 pad = align > 0x1000u ? align : 0u;
    if (!va && *allow_refill && mem_chunk_refill(zone, bytes + pad, low64)) {
        *allow_refill = 0u;
        va = mem_span_alloc(zone, bytes, align, low64, map_only_ok, out_chunk);
    }
    return va;
}

static void mem_span_coalesce(u8 chunk)
{
    u32 i, j, changed = 1u;
    while (changed) {
        changed = 0;
        for (i = 0; i < MEM_MAX_SPANS; i++) {
            if (!mem_sp[i].size || mem_sp[i].used || mem_sp[i].chunk != chunk) continue;
            for (j = 0; j < MEM_MAX_SPANS; j++) {
                if (i == j || !mem_sp[j].size || mem_sp[j].used || mem_sp[j].chunk != chunk) continue;
                if (mem_sp[i].base + mem_sp[i].size == mem_sp[j].base) {
                    mem_sp[i].size += mem_sp[j].size;
                    mem_sp[j].size = 0;
                    changed = 1u;
                }
            }
        }
    }
}

static u32 mem_frame_bump(u32 bytes, u32 align, u8 *out_chunk)
{
    u32 i, used_hi = 0, top, nb;
    u8 c = mem_frame_chunk;
    if (c >= MEM_MAX_CHUNKS || !mem_ch[c].in_use) return 0;
    if (align < MEM_DEF_ALIGN) align = MEM_DEF_ALIGN;
    for (i = 0; i < MEM_MAX_SPANS; i++) {
        if (mem_sp[i].size && mem_sp[i].used && mem_sp[i].chunk == c) {
            u32 e = (mem_sp[i].base + mem_sp[i].size) - mem_ch[c].base;
            if (e > used_hi) used_hi = e;
        }
    }
    top = mem_ch[c].frame_top;
    if (bytes > top) return 0;
    nb = (top - bytes) & ~(align - 1u);
    if (nb < used_hi) return 0;
    mem_ch[c].frame_top = nb;
    *out_chunk = c;
    return mem_ch[c].base + nb;
}

static u32 mem_clamp_step(u32 want, u32 min_b, u32 max_b, u32 step_b, u8 profile, u32 align)
{
    if (want < min_b) want = min_b;
    if (want > max_b) want = max_b;
    if (profile == (u8)MEM_PROFILE_STEPPED && step_b)
        want = min_b + ((want - min_b) / step_b) * step_b;
    want = mem_up(want, align ? align : MEM_DEF_ALIGN);
    return want > max_b ? max_b : want;
}

static int mem_contract_ok(const mem_contract_t *c)
{
    const mem_req_t *r;
    if (!c || c->reserved || c->profile > (u8)MEM_PROFILE_ARENA || c->zone > (u8)MEM_ZONE_LOW_DMA)
        return 0;
    r = &c->req;
    if (r->lifetime > (u8)MEM_LIFE_DEV || r->mem_class > (u8)MEM_CLASS_ARENA ||
        r->oom_policy > (u8)MEM_OOM_REFUSE || !r->max_bytes ||
        (r->align && (r->align & (r->align - 1u))) ||
        r->min_bytes > r->target_bytes || r->target_bytes > r->max_bytes)
        return 0;
    if (c->profile == (u8)MEM_PROFILE_FIXED && r->min_bytes != r->max_bytes) return 0;
    if (c->profile == (u8)MEM_PROFILE_STEPPED && (!c->step_bytes || r->min_bytes >= r->max_bytes)) return 0;
    if (c->profile == (u8)MEM_PROFILE_ARENA && (r->lifetime != (u8)MEM_LIFE_FRAME || c->zone != (u8)MEM_ZONE_GENERAL)) return 0;
    if ((r->flags & 0xFFu) != 0u) return 0; /* #1380: static priority bits in req.flags forbidden */
    if ((r->flags & MEM_FLAG_BACK_Z_LRU) &&
        (c->profile == (u8)MEM_PROFILE_FIXED || c->profile == (u8)MEM_PROFILE_ARENA)) return 0;
    if ((r->flags & MEM_FLAG_LOW_64M) &&
        (c->zone != (u8)MEM_ZONE_GENERAL || c->profile != (u8)MEM_PROFILE_FIXED)) return 0;
    if ((r->flags & MEM_FLAG_USAGE_FLOOR) &&
        c->profile != (u8)MEM_PROFILE_CONTINUOUS) return 0;
    return 1;
}

static u32 mem_direct_reclaim(u8 zone_mask, u32 need_bytes, u32 max_score, u32 caller_id, u32 ignore_dwell, u32 *out_async);
#ifdef MEM_SIM64_EN
static u32  mem_sim64_cur_rel_kb(void);
static void mem_sim64_update_at_cap(u32 rel_kb, u32 pending_kb);
static u32  mem_sim64_prepare_alloc(u32 req_bytes, u32 max_score, u32 caller_id, u8 lifetime);
static void mem_sim64_record_slot_spill(u32 slot_idx, u8 chunk, u32 rel_kb_before, u32 got_bytes, u32 cid, u8 lifetime);
static void mem_sim64_release_slot_spill(u32 slot_idx, u32 freed_bytes, u8 lifetime);
#endif

static u32 mem_slot_keep_score(u32 idx)
{
    const struct mem_slot *sl = &mem_sl[idx];
    const struct mem_elast_ent *el = &mem_el[idx];
    u32 floor_b = sl->min_b;
    u32 slack_b, cost_us = 0u;
    if (sl->flags & MEM_FL_USAGE_FLOOR) {
        u32 uf = mem_up(el->used_b, MEM_DEF_ALIGN);
        if (uf > floor_b) floor_b = uf;
    }
    slack_b = sl->size > floor_b ? (sl->size - floor_b) : 4096u;
#ifdef H7_MEMORY_HOSTTEST
    if (mem_ht_pf_us && el->pf_stage && (u32)el->pf_stage < mem_ht_pf_n)
        cost_us = mem_ht_pf_us[el->pf_stage];
#else
    if (el->pf_stage && (u32)el->pf_stage < (u32)PQ_LIVE)
        cost_us = pf_us[el->pf_stage];
    if (sl->parent_feat == (u8)MM_FEAT_GEAA && el->client_id == 0xC118u)
        cost_us += pf_mean[PQ_SEAM_GPU];
#endif
    return g_mm_api->keep_score(sl->parent_feat, cost_us, el->misses, sl->refault_guard, slack_b);
}

uint32_t mem_acquire(const mem_contract_t *c, mem_handle_t *out)
{
    u32 i, want, got = 0, va = 0, al;
    u8 chunk = 0xFFu, st = (u8)MEM_ST_REFUSED;
    u8 press_clamp = 0u;
#ifdef MEM_SIM64_EN
    u32 sim64_rel_before = 0u;
#endif
    if (out) memset(out, 0, sizeof *out);
    if (!out || !mem_contract_ok(c)) return mem_fail(out, (u8)MEM_ST_REFUSED);
    if (!mem_swept) mem_arena_sweep();
    al = c->req.align ? c->req.align : MEM_DEF_ALIGN;
    want = mem_clamp_step(c->req.target_bytes, c->req.min_bytes, c->req.max_bytes, c->step_bytes, c->profile, al);
#ifdef TELEM
    if (mem_inj_mode == 3u) return mem_fail(out, (u8)MEM_ST_REFUSED);
    if (mem_inj_mode == 2u && c->profile != (u8)MEM_PROFILE_FIXED)
        want = mem_clamp_step(c->req.min_bytes, c->req.min_bytes, c->req.max_bytes, c->step_bytes, c->profile, al);
#endif
    /* #1380 zero-veto: a MEM_LIFE_FRAME ARENA slot is wiped at every mem_frame_tick() (before any reclaim) and its bump
     * block cannot be shrunk while the client is using it, so under pressure the FLOOR is enforced at grant time:
     * min_bytes instead of target_bytes. (No latch refresh for this deliberate clamp, or pressure could never clear.) */
    if (c->profile == (u8)MEM_PROFILE_ARENA && mem_pressure_active()) {
        u32 mn = mem_clamp_step(c->req.min_bytes, c->req.min_bytes, c->req.max_bytes, c->step_bytes, c->profile, al);
        if (mn < want) { want = mn; press_clamp = 1u; }
    }
    for (i = 0; i < MEM_MAX_SLOTS && mem_sl[i].id; i++) {}
    if (i >= MEM_MAX_SLOTS) return mem_fail(out, (u8)MEM_ST_REFUSED);
#ifdef MEM_SIM64_EN
    if (set_sim64 && !g_ram64) {
        sim64_rel_before = mem_sim64_prepare_alloc(want, OXOS_MM_SCORE_UNLIM, 0u, c->req.lifetime);
        if (c->profile != (u8)MEM_PROFILE_FIXED && c->req.lifetime != (u8)MEM_LIFE_FRAME) {
            u32 cap_kb = MEM_SIM64_CAP_KB;
            u32 want_kb = (want + 1023u) >> 10;
            if (sim64_rel_before + want_kb > cap_kb) {
                if (c->req.oom_policy == (u8)MEM_OOM_REFUSE)
                    return mem_fail(out, (u8)MEM_ST_REFUSED);
                {
                    u32 avail_b = sim64_rel_before < cap_kb ? ((cap_kb - sim64_rel_before) << 10) : 0u;
                    want = mem_clamp_step(avail_b, c->req.min_bytes, want, c->step_bytes, c->profile, al);
                }
            }
        }
    }
#endif
    if (c->profile == (u8)MEM_PROFILE_ARENA) {
        va = mem_frame_bump(want, al, &chunk);
        if (!va && mem_chunk_refill((u8)MEM_ZONE_GENERAL, want + al < (1u << 20) ? (1u << 20) : want + al, 0u))
            va = mem_frame_bump(want, al, &chunk);
        if (!va) {
            u32 async_n = 0u;
            if (mem_direct_reclaim((u8)(1u << MEM_ZONE_GENERAL), want + al, OXOS_MM_SCORE_UNLIM, 0u, 1u, &async_n)) {
                va = mem_frame_bump(want, al, &chunk);
                if (!va && mem_chunk_refill((u8)MEM_ZONE_GENERAL, want + al, 0u))
                    va = mem_frame_bump(want, al, &chunk);
            }
        }
        if (va) { got = want; mem_frame_live++; }
    } else {
        u32 try_b = want, min_b = mem_clamp_step(c->req.min_bytes, c->req.min_bytes, c->req.max_bytes, c->step_bytes, c->profile, al);
        u32 low64 = (c->req.flags & MEM_FLAG_LOW_64M) ? 1u : 0u;
        u32 frame_ok = (u32)(c->req.lifetime == (u8)MEM_LIFE_FRAME);
        u8 allow_refill = 1u, did_reclaim = 0u;
        for (;;) {
            u32 next;
            va = mem_span_alloc_or_refill(c->zone, try_b, al, low64, frame_ok, &allow_refill, &chunk);
            if (va) { got = try_b; break; }
            if (!did_reclaim) {
                u32 async_n = 0u;
                did_reclaim = 1u;
                if (mem_direct_reclaim(MEM_ZONE_MASK_ALL, try_b + al, OXOS_MM_SCORE_UNLIM, 0u, 1u, &async_n)) {
                    allow_refill = 1u;
                    va = mem_span_alloc_or_refill(c->zone, try_b, al, low64, frame_ok, &allow_refill, &chunk);
                    if (va) { got = try_b; break; }
                }
            }
            if (c->profile == (u8)MEM_PROFILE_FIXED || c->req.oom_policy == (u8)MEM_OOM_REFUSE || try_b <= min_b)
                break;
            if (c->profile == (u8)MEM_PROFILE_STEPPED && c->step_bytes)
                next = try_b > min_b + c->step_bytes ? try_b - c->step_bytes : min_b;
            else
                next = try_b - ((try_b - min_b + 1u) >> 1);
            next = mem_clamp_step(next, c->req.min_bytes, c->req.max_bytes, c->step_bytes, c->profile, al);
            if (next >= try_b) next = min_b;
            try_b = next;
        }
    }
    if (!va)
        return mem_fail(out, c->req.oom_policy == (u8)MEM_OOM_BLOCK ? (u8)MEM_ST_BLOCKED : (u8)MEM_ST_REFUSED);
    st = got < c->req.target_bytes ? (u8)MEM_ST_DEGRADED : (u8)MEM_ST_GRANTED;
    if (st == (u8)MEM_ST_DEGRADED) { mem_st_own.degraded_count++; if (!press_clamp) mem_press_latch = MEM_PRESS_FRAMES; }
    if (!++mem_next_id) mem_next_id = 1u;
    mem_sl[i].id = mem_next_id;
    mem_sl[i].base = va; mem_sl[i].size = got;
    mem_sl[i].min_b = c->req.min_bytes;
    mem_sl[i].max_b = c->req.max_bytes; mem_sl[i].step_b = c->step_bytes;
    mem_sl[i].profile = c->profile; mem_sl[i].chunk = chunk;
    mem_sl[i].want_size = 0; mem_sl[i].dwell_until = 0; mem_sl[i].flags = 0;
    mem_sl[i].parent_feat = (u8)MM_FEAT_NONE;
    mem_sl[i].refault_guard = 0u;
    mem_sl[i].rsv0 = c->req.lifetime;
    memset(&mem_el[i], 0, sizeof mem_el[i]);
    if (c->profile == (u8)MEM_PROFILE_STEPPED || c->profile == (u8)MEM_PROFILE_CONTINUOUS) {
        if (c->req.flags & MEM_FLAG_BACK_Z_LRU) mem_sl[i].flags |= MEM_FL_Z_LRU;
        if (c->req.flags & MEM_FLAG_USAGE_FLOOR) mem_sl[i].flags |= MEM_FL_USAGE_FLOOR;
        if (c->req.flags & MEM_FLAG_FENCE_DEFER) mem_sl[i].flags |= MEM_FL_FENCE_DEFER;
    }
    mem_charge(got, 1u);
#ifdef MEM_SIM64_EN
    mem_sl_spill[i] = 0u;
    if (set_sim64 && !g_ram64)
        mem_sim64_record_slot_spill(i, chunk, sim64_rel_before, got, c->req.owner_id, c->req.lifetime);
#endif
    out->id = mem_sl[i].id; out->base_addr = va; out->granted_bytes = got;
    out->peak_bytes = got; out->status = st; out->lifetime = c->req.lifetime;
    return (uint32_t)st;
}

uint32_t mem_is_disk_backed(const mem_handle_t *h)
{
    struct mem_slot *sl = h ? mem_slot_find(h->id) : 0;
    return (sl && (sl->flags & MEM_FL_Z_LRU)) ? 1u : 0u;
}

uint32_t mem_pending_shrink(const mem_handle_t *h)
{
    if (!mem_shrink_pend) return 0u;
    struct mem_slot *sl = h ? mem_slot_find(h->id) : 0;
    if (!sl || !(sl->flags & MEM_FL_SHRINK)) return 0u;
    return sl->want_size ? sl->want_size : 1u;
}

static u32 mem_shrink_tail_now(struct mem_slot *sl, struct mem_span *sp, u32 want)
{
    u32 cut = sl->size - want;
    struct mem_span *nb;
    if (!want) {
        sp->used = 0;
        mem_span_coalesce(sl->chunk);
        sl->base = 0; sl->size = 0;
        mem_charge(cut, 0u);
#ifdef MEM_SIM64_EN
        mem_sim64_release_slot_spill((u32)(sl - mem_sl), cut, sl->rsv0);
#endif
        return 1u;
    }
    nb = mem_span_free_slot();
    if (!nb) return 0u;
    nb->base = sl->base + want; nb->size = cut; nb->chunk = sl->chunk; nb->used = 0;
    sp->size = want;
    mem_span_coalesce(sl->chunk);
    sl->size = want;
    mem_charge(cut, 0u);
#ifdef MEM_SIM64_EN
    mem_sim64_release_slot_spill((u32)(sl - mem_sl), cut, sl->rsv0);
#endif
    return 1u;
}

/* Unified real mem_sl[] reclaimer (#1472/#1380):
 *   - Zero static priorities: walks elastic slots in `zone_mask` ranked strictly by live
 *     mm_keep_score() (live pf_us[pf_stage] * bottleneck_q8 + owner-rated (vis+play) +
 *     live misses + PSI refault guard per reclaimable KiB), lowest keep_score evicted first,
 *     with Z_LRU victims preferred on ties.
 *   - When sync_ok != 0, IoC CPU clients (el->bound && el->hptr && !(flags & MEM_FL_FENCE_DEFER) &&
 *     zone != LOW_DMA) are shrunk SYNCHRONOUSLY right now + on_rebind() invoked immediately.
 *   - Fence-deferred / LOW_DMA / manual-ack clients have want_size + MEM_FL_SHRINK armed. */
static u32 mem_steal(u8 zone_mask, u32 need_bytes, u32 max_score, u32 caller_id, u32 sync_ok, u32 ignore_dwell, u32 *out_async)
{
    u32 reclaimed = 0u, queued = 0u, async_n = 0u;
    if (out_async) *out_async = 0u;
    mem_reclaim_epoch++;
    while (reclaimed + queued < need_bytes) {
        u32 i;
        int best = -1;
        u32 best_sc = 0xFFFFFFFFu;
        u8  best_z = 0u;
        for (i = 0u; i < MEM_MAX_SLOTS; i++) {
            struct mem_slot *v = &mem_sl[i];
            u32 floor_b = v->min_b, sc;
            u8 vz;
            if (!v->id || v->id == caller_id) continue;
            if (v->profile != (u8)MEM_PROFILE_STEPPED && v->profile != (u8)MEM_PROFILE_CONTINUOUS) continue;
            if (!(zone_mask & (u8)(1u << mem_ch[v->chunk].zone))) continue;
            if (v->flags & MEM_FL_USAGE_FLOOR) {
                u32 uf = mem_up(mem_el[i].used_b, MEM_DEF_ALIGN);
                if (uf > floor_b) floor_b = uf;
            }
            if (v->size <= floor_b) continue;
            if (v->flags & MEM_FL_SHRINK) continue;
            if (!ignore_dwell && (s32)(mem_frame_seq - v->dwell_until) < 0) continue;
            sc = mem_slot_keep_score(i);
            if (max_score != OXOS_MM_SCORE_UNLIM && (caller_id ? (sc >= max_score) : (sc > max_score))) continue;
            vz = (v->flags & MEM_FL_Z_LRU) ? 1u : 0u;
            if (best < 0 || sc < best_sc || (sc == best_sc && vz > best_z)) {
                best_sc = sc; best_z = vz; best = (int)i;
            }
        }
        if (best < 0) break;
        {
            struct mem_slot *v = &mem_sl[best];
            struct mem_elast_ent *el = &mem_el[best];
            u32 floor_b = v->min_b, slack, drop, target;
            if (v->flags & MEM_FL_USAGE_FLOOR) {
                u32 uf = mem_up(el->used_b, MEM_DEF_ALIGN);
                if (uf > floor_b) floor_b = uf;
            }
            slack = v->size - floor_b;
            drop = need_bytes - (reclaimed + queued);
            if (v->profile == (u8)MEM_PROFILE_STEPPED && v->step_b) {
                u32 steps = (drop + v->step_b - 1u) / v->step_b;
                drop = steps * v->step_b;
            }
            if (drop > slack) drop = slack;
            target = mem_clamp_step(v->size - drop, floor_b, v->max_b, v->step_b, v->profile, MEM_DEF_ALIGN);
            if (target >= v->size) target = floor_b;
            el->last_shrink_epoch = mem_reclaim_epoch;
            if (sync_ok && el->bound && el->hptr &&
                !(v->flags & MEM_FL_FENCE_DEFER) &&
                mem_ch[v->chunk].zone != (u8)MEM_ZONE_LOW_DMA) {
                struct mem_span *sp = mem_span_find(v->chunk, v->base, 1u);
                u32 old_sz = v->size;
                if (sp && mem_shrink_tail_now(v, sp, target)) {
                    u32 cut = old_sz - target;
                    v->flags &= (u8)~MEM_FL_SHRINK;
                    v->want_size = 0u;
                    v->dwell_until = mem_frame_seq + MEM_STEAL_DWELL_FRAMES;
                    mem_st_own.degraded_count++;
                    if (!target) el->hptr->base_addr = 0u;
                    el->hptr->granted_bytes = target;
                    el->hptr->status = (u8)MEM_ST_DEGRADED;
                    if (el->on_rebind) el->on_rebind((void *)(uintptr_t)el->hptr->base_addr, el->hptr->granted_bytes, el->ctx);
                    reclaimed += cut;
                    continue;
                }
            }
            v->want_size = target;
            if (!(v->flags & MEM_FL_SHRINK)) mem_shrink_pend++;
            v->flags |= MEM_FL_SHRINK;
            v->dwell_until = mem_frame_seq + MEM_STEAL_DWELL_FRAMES;
            queued += v->size - target;
            async_n++;
        }
    }
    if (out_async) *out_async = async_n;
    return reclaimed;
}

/* Synchronous direct reclaim pipeline (#1472):
 *   1. mem_safe_tick() — retire any GPU-completed deferred shrinks
 *   2. mem_chunk_trim_idle(need_pg) — return already-idle arena chunks to kernel
 *   3. mem_steal() — shrink real mem_sl[] elastic clients (lowest live mm_keep_score first)
 *   4. mem_chunk_trim_idle(need_pg) — return any chunks emptied by step 3
 *   5. mem_shrink_sync_v2() — notify Ring-0 OXOS MM v2 (ordinal 453) if attached */
static u32 mem_direct_reclaim(u8 zone_mask, u32 need_bytes, u32 max_score, u32 caller_id, u32 ignore_dwell, u32 *out_async)
{
    u32 need_pg = (need_bytes + 0xFFFu) >> 12;
    u32 cap0 = mem_st_own.capacity_bytes;
    u32 reclaimed, trimmed_b;
#ifdef MEM_SIM64_EN
    g_sim64_reclaim_calls++;
#endif
    (void)mem_safe_tick();
    mem_chunk_trim_idle(need_pg);
    reclaimed = mem_steal(zone_mask, need_bytes, max_score, caller_id, 1u, ignore_dwell, out_async);
    mem_chunk_trim_idle(need_pg);
    trimmed_b = cap0 > mem_st_own.capacity_bytes ? cap0 - mem_st_own.capacity_bytes : 0u;
    if (trimmed_b > reclaimed) reclaimed = trimmed_b;
    if (reclaimed < need_bytes)
        reclaimed += mem_shrink_sync_v2(need_bytes - reclaimed, max_score);
    return reclaimed;
}

/* Schedule safe-point shrinks on lowest-keep-score elastic victims in `zone` above min_bytes.
 * Returns non-zero if >= 1 victim was scheduled (caller gets MEM_ST_BLOCKED until acked/retired). */
static u32 mem_reclaim_for(u8 zone, u32 need_bytes, u32 max_score, u32 caller_id)
{
    u32 async_n = 0u;
    u32 sync_b = mem_steal((u8)(1u << zone), need_bytes, max_score, caller_id, 0u, 0u, &async_n);
    return (sync_b > 0u || async_n > 0u) ? 1u : 0u;
}

uint32_t mem_ack_shrink(mem_handle_t *h, uint16_t retire_slot)
{
    struct mem_slot *sl = h ? mem_slot_find(h->id) : 0;
    struct mem_span *sp;
    u32 want, cut, i;
    if (!sl || !(sl->flags & MEM_FL_SHRINK) || sl->want_size >= sl->size)
        return (uint32_t)MEM_ST_REFUSED;
    want = sl->want_size;
    cut = sl->size - want;
    sp = mem_span_find(sl->chunk, sl->base, 1u);
    if (!sp) return (uint32_t)MEM_ST_REFUSED;
    if (mem_ch[sl->chunk].zone == (u8)MEM_ZONE_LOW_DMA && retire_slot != (uint16_t)MEM_REPORT_NONE) {
        u32 idx, w, mask;
        struct mem_span *tail;
        if (retire_slot < MEM_REPORT_BASE || retire_slot >= MEM_REPORT_BASE + MEM_REPORT_COUNT)
            return (uint32_t)MEM_ST_REFUSED;
        idx = (u32)(retire_slot - MEM_REPORT_BASE);
        w = idx >> 5; mask = 1u << (idx & 31u);
        if ((mem_rep_bm[w] & mask) == 0u) return (uint32_t)MEM_ST_REFUSED;
        for (i = 0; i < MEM_MAX_RETIRE && mem_ret[i].used; i++) {}
        if (i >= MEM_MAX_RETIRE) return (uint32_t)MEM_ST_BLOCKED;
        if (!want) {
            mem_ret[i].base = sl->base; mem_ret[i].size = cut;
            mem_ret[i].slot = retire_slot; mem_ret[i].chunk = sl->chunk; mem_ret[i].used = 1u;
            sl->base = 0; sl->size = 0;
        } else {
            tail = mem_span_free_slot();
            if (!tail) return (uint32_t)MEM_ST_BLOCKED;
            /* Hold tail span as used=1 until NV2A report slot completes in mem_safe_tick(). */
            tail->base = sl->base + want; tail->size = cut; tail->chunk = sl->chunk; tail->used = 1u;
            sp->size = want;
            sl->size = want;
            mem_ret[i].base = tail->base; mem_ret[i].size = cut;
            mem_ret[i].slot = retire_slot; mem_ret[i].chunk = sl->chunk; mem_ret[i].used = 1u;
        }
    } else {
        if (!mem_shrink_tail_now(sl, sp, want)) return (uint32_t)MEM_ST_BLOCKED;
    }
    if ((sl->flags & MEM_FL_SHRINK) && mem_shrink_pend) mem_shrink_pend--;
    sl->flags &= (u8)~MEM_FL_SHRINK;
    sl->want_size = 0;
    mem_st_own.degraded_count++;
    if (!want) h->base_addr = 0u;
    h->granted_bytes = want;
    h->status = (u8)MEM_ST_DEGRADED;
    return (uint32_t)MEM_ST_DEGRADED;
}

uint32_t mem_safe_tick(void)
{
    u32 i, retired = 0;
    for (i = 0; i < MEM_MAX_RETIRE; i++) {
        struct mem_span *sp;
        if (!mem_ret[i].used) continue;
        if (!mem_vis_ready(mem_ret[i].slot)) continue;
        sp = mem_span_find(mem_ret[i].chunk, mem_ret[i].base, 1u);
        if (sp) { sp->used = 0; mem_span_coalesce(mem_ret[i].chunk); }
        mem_charge(mem_ret[i].size, 0u);
        mem_report_free(mem_ret[i].slot);
        mem_ret[i].used = 0;
        retired++;
    }
    return retired;
}

static uint32_t mem_resize(mem_handle_t *h, uint32_t new_target_bytes)
{
    u32 want;
    struct mem_slot *sl;
    struct mem_span *sp, *nb;
#ifdef MEM_SIM64_EN
    u32 sim64_rel_before = 0u;
#endif
    if (!h || !h->id) return (uint32_t)MEM_ST_REFUSED;
    sl = mem_slot_find(h->id);
    if (!sl) return mem_fail(0, (u8)MEM_ST_REFUSED);
    if (sl->profile == (u8)MEM_PROFILE_FIXED || sl->profile == (u8)MEM_PROFILE_ARENA ||
        new_target_bytes < sl->min_b || new_target_bytes > sl->max_b)
        return mem_fail(0, (u8)MEM_ST_REFUSED);
#ifdef TELEM
    if (mem_inj_mode == 4u) return (uint32_t)MEM_ST_BLOCKED;
    if (mem_inj_mode == 5u) return (uint32_t)MEM_ST_REFUSED;
#endif
    want = mem_clamp_step(new_target_bytes, sl->min_b, sl->max_b, sl->step_b, sl->profile, MEM_DEF_ALIGN);
    if (want == sl->size) return (uint32_t)MEM_ST_GRANTED;
    if (!sl->size) {
        u8 nc = 0xFFu, allow_refill = 1u;
        u8 zone = mem_ch[sl->chunk].zone;
        u32 nva, my_sc = mem_slot_keep_score((u32)(sl - mem_sl));
#ifdef MEM_SIM64_EN
        if (set_sim64 && !g_ram64) {
            sim64_rel_before = mem_sim64_prepare_alloc(want, my_sc, sl->id, sl->rsv0);
            if (sl->size >= sl->min_b && sim64_rel_before + ((want + 1023u) >> 10) > MEM_SIM64_CAP_KB)
                return (uint32_t)MEM_ST_BLOCKED;
        }
#endif
        nva = mem_span_alloc_or_refill(zone, want, MEM_DEF_ALIGN, 0u, 0u, &allow_refill, &nc);
        if (!nva) {
            u32 async_n = 0u;
            if (mem_steal((u8)(1u << zone), want, my_sc, sl->id, 1u, 0u, &async_n)) {
                allow_refill = 1u;
                nva = mem_span_alloc_or_refill(zone, want, MEM_DEF_ALIGN, 0u, 0u, &allow_refill, &nc);
            }
            if (!nva) {
                if (async_n) return (uint32_t)MEM_ST_BLOCKED;
                return mem_fail(0, (u8)MEM_ST_REFUSED);
            }
        }
        sl->base = nva; sl->chunk = nc; sl->size = want;
        h->base_addr = nva;
        mem_charge(want, 1u);
#ifdef MEM_SIM64_EN
        if (set_sim64 && !g_ram64)
            mem_sim64_record_slot_spill((u32)(sl - mem_sl), nc, sim64_rel_before, want, mem_el[sl - mem_sl].client_id, sl->rsv0);
#endif
        if (want > h->peak_bytes) h->peak_bytes = want;
        h->granted_bytes = want; h->status = (u8)MEM_ST_GRANTED;
        return (uint32_t)MEM_ST_GRANTED;
    }
    sp = mem_span_find(sl->chunk, sl->base, 1u);
    if (!sp) return (uint32_t)MEM_ST_REFUSED;
    if (want < sl->size) {
        if (!mem_shrink_tail_now(sl, sp, want)) return (uint32_t)MEM_ST_DEGRADED;
        h->base_addr = sl->base;
        if ((sl->flags & MEM_FL_SHRINK) && mem_shrink_pend) mem_shrink_pend--;
    sl->flags &= (u8)~MEM_FL_SHRINK; sl->want_size = 0;
    } else {
        u32 add = want - sl->size, end = sl->base + sl->size;
        u32 my_sc = mem_slot_keep_score((u32)(sl - mem_sl));
#ifdef MEM_SIM64_EN
        if (set_sim64 && !g_ram64) {
            sim64_rel_before = mem_sim64_prepare_alloc(add, my_sc, sl->id, (u8)MEM_LIFE_MAP);
            if (sl->size >= sl->min_b && sim64_rel_before + ((add + 1023u) >> 10) > MEM_SIM64_CAP_KB)
                return (uint32_t)MEM_ST_BLOCKED;
        }
#endif
        nb = mem_span_find(sl->chunk, end, 0u);
        if (nb && nb->size >= add && end + add <= mem_chunk_limit(sl->chunk)) {
            sp->size += add; nb->base += add; nb->size -= add;
            sl->size = want;
            mem_charge(add, 1u);
        } else if (mem_ch[sl->chunk].zone == (u8)MEM_ZONE_GENERAL) {
            u8 nc = 0xFFu, allow_refill = 1u;
            u32 nva = mem_span_alloc_or_refill((u8)MEM_ZONE_GENERAL, want, MEM_DEF_ALIGN, 0u, 0u, &allow_refill, &nc);
            if (nva) {
                mem_copy_reloc(nva, sl->base, sl->size);
                sp->used = 0;
                mem_span_coalesce(sl->chunk);
                sl->base = nva; sl->chunk = nc; sl->size = want;
                h->base_addr = nva;
                mem_charge(add, 1u);
            } else {
                struct mem_span *prev = mem_span_find_prev_free(sl->chunk, sl->base);
                u32 lim = mem_chunk_limit(sl->chunk);
                u32 old_end = sl->base + sl->size;
                u32 hi = nb ? (nb->base + nb->size > lim ? lim : nb->base + nb->size) : old_end;
                u32 ab = prev ? mem_up(prev->base, MEM_DEF_ALIGN) : 0u;
                u32 lead = prev ? ab - prev->base : 0u;
                u32 new_end = ab + want;
                struct mem_span *ts = (!nb && prev && new_end < old_end && lead) ? mem_span_free_slot() : 0;
                if (prev && ab < sl->base && new_end <= hi &&
                    (nb || new_end >= old_end || !lead || ts)) {
                    mem_copy_reloc(ab, sl->base, sl->size);
                    if (lead) prev->size = lead; else prev->size = 0;
                    sp->base = ab; sp->size = want;
                    if (new_end > old_end && nb) {
                        u32 eat = new_end - old_end;
                        nb->base += eat; nb->size -= eat;
                    } else if (new_end < old_end) {
                        if (nb) { u32 give = old_end - new_end; nb->base -= give; nb->size += give; }
                        else {
                            struct mem_span *t = lead ? ts : prev;
                            t->base = new_end; t->size = old_end - new_end; t->chunk = sl->chunk; t->used = 0;
                        }
                    }
                    mem_span_coalesce(sl->chunk);
                    sl->base = ab; sl->size = want; h->base_addr = ab;
                    mem_charge(add, 1u);
                } else {
                    u32 async_n = 0u;
                    if (mem_steal((u8)(1u << MEM_ZONE_GENERAL), add, my_sc, sl->id, 1u, 0u, &async_n)) {
                        allow_refill = 1u;
                        nva = mem_span_alloc_or_refill((u8)MEM_ZONE_GENERAL, want, MEM_DEF_ALIGN, 0u, 0u, &allow_refill, &nc);
                        if (nva) {
                            mem_copy_reloc(nva, sl->base, sl->size);
                            sp->used = 0;
                            mem_span_coalesce(sl->chunk);
                            sl->base = nva; sl->chunk = nc; sl->size = want;
                            h->base_addr = nva;
                            mem_charge(add, 1u);
                            goto grow_ok;
                        }
                    }
                    if (async_n) return (uint32_t)MEM_ST_BLOCKED;
                    return mem_fail(0, (u8)MEM_ST_REFUSED);
                }
            }
        } else if (mem_reclaim_for(mem_ch[sl->chunk].zone, add, my_sc, sl->id)) {
            return (uint32_t)MEM_ST_BLOCKED;
        } else {
            return mem_fail(0, (u8)MEM_ST_REFUSED);
        }
    grow_ok:
#ifdef MEM_SIM64_EN
        if (set_sim64 && !g_ram64)
            mem_sim64_record_slot_spill((u32)(sl - mem_sl), sl->chunk, sim64_rel_before, add, mem_el[sl - mem_sl].client_id, sl->rsv0);
#endif
        if (want > h->peak_bytes) h->peak_bytes = want;
    }
    h->granted_bytes = want; h->status = (u8)MEM_ST_GRANTED;
    return (uint32_t)MEM_ST_GRANTED;
}

struct mem_need_fc {
    u32 id, granted_b, base_addr, last_elems, last_need_b;
    struct mem_slot *sl;
    struct mem_elast_ent *el;
};
#define MEM_NFC_MASK 63u
static struct mem_need_fc mem_nfc[64];

void mem_release(mem_handle_t *h)
{
    u32 i;
    mem_rebind_fn cb = 0;
    void *c = 0;
    if (!h || !h->id) return;
    mem_nfc[h->id & MEM_NFC_MASK].id = 0u;
    for (i = 0; i < MEM_MAX_SLOTS; i++) {
        u32 freed_b;
        if (mem_sl[i].id != h->id) continue;
        if ((mem_sl[i].flags & MEM_FL_SHRINK) && mem_shrink_pend) mem_shrink_pend--;
        freed_b = mem_sl[i].size;
        if (mem_sl[i].profile != (u8)MEM_PROFILE_ARENA) {
            struct mem_span *sp = mem_span_find(mem_sl[i].chunk, mem_sl[i].base, 1u);
            if (sp) { sp->used = 0; mem_span_coalesce(mem_sl[i].chunk); }
        } else if (mem_frame_live) {
            mem_frame_live--;
            if (!mem_frame_live && mem_frame_chunk < MEM_MAX_CHUNKS && mem_ch[mem_frame_chunk].in_use) {
                mem_ch[mem_frame_chunk].frame_top = mem_ch[mem_frame_chunk].size;
            }
        }
        cb = mem_el[i].on_rebind; c = mem_el[i].ctx;
        mem_charge(freed_b, 0u);
#ifdef MEM_SIM64_EN
        mem_sim64_release_slot_spill(i, freed_b, mem_sl[i].rsv0);
#endif
        mem_sync_free();
        memset(&mem_sl[i], 0, sizeof mem_sl[i]);
        memset(&mem_el[i], 0, sizeof mem_el[i]);
        break;
    }
    memset(h, 0, sizeof *h);
    if (cb) cb(0, 0u, c);
}

static uint32_t mem_hwm_tick(mem_handle_t *h, uint32_t used_bytes, uint16_t decay_frames);

static void mem_ioc_decay_all(void)
{
    u32 i, press = mem_pressure_active();
    for (i = 0u; i < MEM_MAX_SLOTS; i++) {
        struct mem_elast_ent *el = &mem_el[i];
        if (!mem_sl[i].id || !el->bound || !el->hptr) continue;
        if (!(mem_sl[i].flags & MEM_FL_FENCE_DEFER)) {
            u32 floor_u = el->frame_used;
            if (!(mem_sl[i].flags & MEM_FL_USAGE_FLOOR) && !press && el->target_b > floor_u)
                floor_u = el->target_b;
            if ((mem_sl[i].flags & MEM_FL_SHRINK) && mem_ack_shrink(el->hptr, (u16)MEM_REPORT_NONE) <= (u32)MEM_ST_DEGRADED) {
                if (el->on_rebind) el->on_rebind((void *)(uintptr_t)el->hptr->base_addr, el->hptr->granted_bytes, el->ctx);
            } else if (!(mem_sl[i].flags & MEM_FL_USAGE_FLOOR) && !press
                       && el->target_b > mem_sl[i].size
                       && (s32)(mem_frame_seq - mem_sl[i].dwell_until) >= 0) {
                /* #1380 IoC bidirectional recovery: once pressure clears, regrow shrunk caches back toward target_b. */
                if (mem_resize(el->hptr, el->target_b) <= (u32)MEM_ST_DEGRADED && el->on_rebind)
                    el->on_rebind((void *)(uintptr_t)el->hptr->base_addr, el->hptr->granted_bytes, el->ctx);
            }
            if (mem_hwm_tick(el->hptr, floor_u, 15u) && el->on_rebind)
                el->on_rebind((void *)(uintptr_t)el->hptr->base_addr, el->hptr->granted_bytes, el->ctx);
        }
        el->frame_used = el->fixed_hdr_b;
        if (el->misses) el->misses >>= 1;
    }
}

#if !defined(H7_MEMORY_HOSTTEST) || defined(H7_MEMORY_HOSTTEST_SIM64)
void mem_ram_detect(void)
{
    u32 tot_pg, avail_pg;
    if (mem_krnl_query(&tot_pg, &avail_pg) && tot_pg) {
        g_ram_mb = tot_pg >> 8;
        g_ram64  = (u32)(tot_pg <= 16384u);
    }
}
#endif

#ifdef MEM_SIM64_EN
/* Exact kernel footprint occupied by dev/playtest infrastructure (10 MiB dev arena + external fallback + dv_img + 16 KiB OXOS watchdog).
 * Because the 10 MiB dev arena is reserved once above 64 MiB, allocations inside it change rel_used_kb by 0 KiB! */
static u32 mem_sim64_dev_footprint_kb(void)
{
#ifdef H7_MEMORY_HOSTTEST_SIM64
    u32 watch_b = 0u;
#else
    u32 watch_b = 16384u; /* split-OXOS watchdog kernel delta over release kernel */
#endif
    return (g_dv_arena_cap_b + g_dv_ext_used_b + dv_img + watch_b) >> 10;
}

uint32_t mem_sim64_rel_used_kb(uint32_t tot_pg, uint32_t avail_pg)
{
    u32 krnl_kb  = (tot_pg > avail_pg) ? ((tot_pg - avail_pg) << 2) : 0u;
    u32 arena_kb = mem_arena_free_bytes() >> 10;
    u32 dv_kb    = mem_sim64_dev_footprint_kb();
    u32 raw_kb   = krnl_kb > arena_kb ? (krnl_kb - arena_kb) : 0u;
    return raw_kb > dv_kb ? (raw_kb - dv_kb) : 0u;
}

static u32 mem_sim64_cur_rel_kb(void)
{
    u32 tot_pg, avail_pg;
    if (!mem_krnl_query(&tot_pg, &avail_pg)) return g_sim64_est_rel_kb;
    return mem_sim64_rel_used_kb(tot_pg, avail_pg);
}

static void mem_sim64_update_at_cap(u32 rel_kb, u32 pending_kb)
{
    if (!set_sim64 || g_ram64) {
        g_sim64_at_cap = 0u;
        g_sim64_oom_hit = 0u;
        return;
    }
    if (rel_kb + pending_kb >= MEM_SIM64_CAP_KB || g_sim64_spill_b > 0u) {
        g_sim64_at_cap = 1u;
    } else if (rel_kb < MEM_SIM64_HYST_KB && g_sim64_spill_b == 0u) {
        g_sim64_at_cap = 0u;
    }
}

static u32 mem_sim64_sample(u32 tot_pg, u32 avail_pg)
{
    u32 krnl_kb  = (tot_pg > avail_pg) ? ((tot_pg - avail_pg) << 2) : 0u;
    u32 arena_kb = mem_arena_free_bytes() >> 10;
    u32 raw_kb   = krnl_kb > arena_kb ? (krnl_kb - arena_kb) : 0u;
    u32 dv_kb    = mem_sim64_dev_footprint_kb();
    u32 est_kb   = raw_kb > dv_kb ? (raw_kb - dv_kb) : 0u;
    g_sim64_raw_kb = raw_kb; g_sim64_dv_kb = dv_kb;
    g_sim64_est_rel_kb = est_kb; g_sim64_rel_used_b = est_kb << 10;
    if (est_kb > g_sim64_peak_kb) g_sim64_peak_kb = est_kb;
    if (set_sim64 && !g_ram64 && (est_kb > MEM_SIM64_CAP_KB || g_sim64_spill_b > 0u))
        g_sim64_oom_hit = 5u;
    if (!set_sim64) g_sim64_oom_hit = 0u;
    mem_sim64_update_at_cap(est_kb, 0u);
    return est_kb;
}

/* Trim only idle spill chunks back to the kernel (never churn normal frame chunks on per-frame releases). */
static void mem_chunk_trim_spill_idle(void)
{
    u32 c, s, freed_pg = 0u;
    for (c = MEM_MAX_CHUNKS; c--; ) {
        u32 busy = 0u;
        if (!mem_ch[c].in_use || !(mem_ch_flags[c] & MEM_CH_FL_SPILL)) continue;
        if (c == mem_low_wb_chunk || (c == mem_frame_chunk && mem_frame_live)) continue;
        for (s = 0u; s < MEM_MAX_SPANS; s++)
            if (mem_sp[s].size && mem_sp[s].chunk == (u8)c && mem_sp[s].used) { busy = 1u; break; }
        if (busy) continue;
        for (s = 0u; s < MEM_MAX_SPANS; s++)
            if (mem_sp[s].size && mem_sp[s].chunk == (u8)c) mem_sp[s].size = 0u;
        MEM_KFREE(mem_ch[c].base);
        mem_st_own.capacity_bytes = mem_st_own.capacity_bytes > mem_ch[c].size
                                  ? mem_st_own.capacity_bytes - mem_ch[c].size : 0u;
        if (c == mem_frame_chunk) mem_frame_chunk = 0xFFu;
        freed_pg += mem_ch[c].size >> 12;
        mem_ch[c].in_use = 0u; mem_ch[c].base = 0u; mem_ch[c].size = 0u;
        mem_ch_flags[c] = 0u;
    }
    if (freed_pg) mem_sync_free();
}

/* Enforce 64 MiB retail cap BEFORE granting req_bytes:
 *   - Non-frame allocations & elastic grows immediately clear backoff and invoke direct reclaim.
 *   - Per-frame MEM_LIFE_FRAME transient allocs (occ_zb/occ_log/occ_cbuf) respect backoff so
 *     steady-state over-cap gameplay never thrashes mem_direct_reclaim() 180x/sec.
 * Returns post-reclaim retail-equivalent KiB before the new allocation is charged. */
static u32 mem_sim64_prepare_alloc(u32 req_bytes, u32 max_score, u32 caller_id, u8 lifetime)
{
    u32 rel_kb;
    u32 req_kb = (req_bytes + 1023u) >> 10;
    if (lifetime != (u8)MEM_LIFE_FRAME) {
        mem_sim64_reclaim_cool = 0u;
        rel_kb = mem_sim64_cur_rel_kb();
    } else if (mem_sim64_reclaim_cool > 0u) {
        rel_kb = g_sim64_est_rel_kb;
        mem_sim64_update_at_cap(rel_kb, req_kb);
        return rel_kb;
    } else {
        rel_kb = mem_sim64_cur_rel_kb();
    }
    if (rel_kb + req_kb > MEM_SIM64_CAP_KB) {
        u32 overflow_b = (rel_kb + req_kb - MEM_SIM64_CAP_KB) << 10;
        u32 async_n = 0u, rel_after;
        g_sim64_at_cap = 1u;
        (void)mem_direct_reclaim(MEM_ZONE_MASK_ALL, overflow_b, max_score, caller_id, 1u, &async_n);
        rel_after = mem_sim64_cur_rel_kb();
        if (rel_after >= rel_kb && !async_n) mem_sim64_reclaim_cool = MEM_SIM64_BACKOFF_FR;
        rel_kb = rel_after;
    }
    mem_sim64_update_at_cap(rel_kb, req_kb);
    return rel_kb;
}

/* Record dev-only emergency spill when an allocation still exceeds 64 MiB after full direct reclaim. */
static void mem_sim64_record_slot_spill(u32 slot_idx, u8 chunk, u32 rel_kb_before, u32 got_bytes, u32 cid, u8 lifetime)
{
    u32 head_b = (rel_kb_before < MEM_SIM64_CAP_KB) ? ((MEM_SIM64_CAP_KB - rel_kb_before) << 10) : 0u;
    u32 sp_b = (got_bytes > head_b) ? (got_bytes - head_b) : 0u;
    u32 rel_after = (lifetime == (u8)MEM_LIFE_FRAME && mem_sim64_reclaim_cool > 0u)
                  ? (rel_kb_before + ((got_bytes + 1023u) >> 10))
                  : mem_sim64_cur_rel_kb();
    if (sp_b) {
        mem_sl_spill[slot_idx] += sp_b;
        g_sim64_spill_b += sp_b;
        if (g_sim64_spill_b > g_sim64_spill_peak_b) g_sim64_spill_peak_b = g_sim64_spill_b;
        g_sim64_last_oom_cid = cid;
        g_sim64_oom_hit = 5u;
        if (chunk < MEM_MAX_CHUNKS && lifetime != (u8)MEM_LIFE_FRAME) mem_ch_flags[chunk] |= MEM_CH_FL_SPILL;
    }
    g_sim64_est_rel_kb = rel_after;
    g_sim64_rel_used_b = rel_after << 10;
    if (rel_after > g_sim64_peak_kb) g_sim64_peak_kb = rel_after;
    mem_sim64_update_at_cap(rel_after, 0u);
}

static void mem_sim64_release_slot_spill(u32 slot_idx, u32 freed_bytes, u8 lifetime)
{
    u32 sp = mem_sl_spill[slot_idx];
    if (sp) {
        u32 dec = freed_bytes < sp ? freed_bytes : sp;
        mem_sl_spill[slot_idx] = sp - dec;
        g_sim64_spill_b = g_sim64_spill_b > dec ? g_sim64_spill_b - dec : 0u;
    }
    if (set_sim64 && !g_ram64) {
        if (lifetime == (u8)MEM_LIFE_FRAME) {
            u32 fkb = (freed_bytes + 1023u) >> 10;
            g_sim64_est_rel_kb = g_sim64_est_rel_kb > fkb ? (g_sim64_est_rel_kb - fkb) : 0u;
            g_sim64_rel_used_b = g_sim64_est_rel_kb << 10;
            mem_sim64_update_at_cap(g_sim64_est_rel_kb, 0u);
            return;
        }
        if (sp) mem_chunk_trim_spill_idle();
        {
            u32 rel_kb = mem_sim64_cur_rel_kb();
            g_sim64_est_rel_kb = rel_kb;
            g_sim64_rel_used_b = rel_kb << 10;
            mem_sim64_update_at_cap(rel_kb, 0u);
        }
    }
}

void mem_sim64_fb_before_resize(u32 old_bytes)
{
    (void)old_bytes;
    mem_sim64_reclaim_cool = 0u;
    mem_trim_all_idle();
    if (g_sim64_fb_spill_b) {
        g_sim64_spill_b = g_sim64_spill_b > g_sim64_fb_spill_b ? g_sim64_spill_b - g_sim64_fb_spill_b : 0u;
        g_sim64_fb_spill_b = 0u;
    }
}

void mem_sim64_fb_before_alloc(u32 req_bytes)
{
    if (!set_sim64 || g_ram64) return;
    (void)mem_sim64_prepare_alloc(req_bytes, OXOS_MM_SCORE_UNLIM, 0u, (u8)MEM_LIFE_PERM);
}

void mem_sim64_fb_after_alloc(u32 got_bytes, u16 cid)
{
    u32 rel_kb;
    if (!set_sim64 || g_ram64 || !got_bytes) return;
    rel_kb = mem_sim64_cur_rel_kb();
    g_sim64_est_rel_kb = rel_kb;
    g_sim64_rel_used_b = rel_kb << 10;
    if (rel_kb > MEM_SIM64_CAP_KB) {
        u32 ov_b = (rel_kb - MEM_SIM64_CAP_KB) << 10;
        u32 fb_sp = ov_b > got_bytes ? got_bytes : ov_b;
        g_sim64_fb_spill_b = fb_sp;
        g_sim64_spill_b += fb_sp;
        if (g_sim64_spill_b > g_sim64_spill_peak_b) g_sim64_spill_peak_b = g_sim64_spill_b;
        g_sim64_last_oom_cid = (u32)cid;
        g_sim64_oom_hit = 5u;
    }
    mem_sim64_update_at_cap(rel_kb, 0u);
}

/* Live BACK+UP toggle hook (#1472): immediate clean reset on OFF, immediate single-shot reclaim on ON. */
void mem_sim64_toggle_live(void)
{
    u32 i;
    mem_sim64_reclaim_cool = 0u;
    if (!set_sim64 || g_ram64) {
        g_sim64_at_cap = 0u;
        g_sim64_oom_hit = 0u;
        g_sim64_spill_b = 0u;
        g_sim64_fb_spill_b = 0u;
        for (i = 0u; i < MEM_MAX_SLOTS; i++) mem_sl_spill[i] = 0u;
        for (i = 0u; i < MEM_CH_SLOTS; i++) mem_ch_flags[i] = 0u;
        return;
    }
    {
        u32 tot_pg, avail_pg;
        if (mem_krnl_query(&tot_pg, &avail_pg)) {
            u32 rel_kb = mem_sim64_sample(tot_pg, avail_pg);
            if (rel_kb >= MEM_SIM64_CAP_KB) {
                u32 async_n = 0u, cap0 = mem_st_own.capacity_bytes, trim_pg, rel_after;
                u32 deficit_b = rel_kb > MEM_SIM64_CAP_KB ? ((rel_kb - MEM_SIM64_CAP_KB) << 10) : (256u << 10);
                (void)mem_direct_reclaim(MEM_ZONE_MASK_ALL, deficit_b, OXOS_MM_SCORE_UNLIM, 0u, 1u, &async_n);
                trim_pg = cap0 > mem_st_own.capacity_bytes ? ((cap0 - mem_st_own.capacity_bytes) >> 12) : 0u;
                rel_after = mem_sim64_sample(tot_pg, avail_pg + trim_pg);
                if (rel_after >= rel_kb && !async_n) mem_sim64_reclaim_cool = MEM_SIM64_BACKOFF_FR;
            }
        }
    }
}
#endif

/* #1380: Unconditional (RELEASE + PLAYTEST + DEV) mode-switch reclaim before fb_pool_resize MEM_KALLOC. */
#if !defined(H7_MEMORY_HOSTTEST) || defined(H7_MEMORY_HOSTTEST_SIM64)
void mem_fb_before_alloc(u32 req_bytes)
{
#if (defined(TELEM) || defined(PLAYTEST)) && !defined(H7_MEMORY_HOSTTEST)
    if (set_sim64 && !g_ram64) {
        mem_sim64_fb_before_alloc(req_bytes);
        return;
    }
#endif
    {
        u32 tot_pg = 0u, avail_pg = 0u;
        u32 need_pg = (req_bytes + 0xFFFu) >> 12;
        u32 async_n = 0u;
        mem_trim_all_idle();
        if (mem_krnl_query(&tot_pg, &avail_pg) && avail_pg < need_pg) {
            u32 deficit_b = (need_pg - avail_pg) << 12;
            (void)mem_direct_reclaim(MEM_ZONE_MASK_ALL, deficit_b,
                                     OXOS_MM_SCORE_UNLIM, 0u, 1u, &async_n);
        }
    }
}
#endif

void mem_frame_tick(void)
{
    u32 i;
    if (!mem_swept) mem_arena_sweep();
    mem_frame_seq++;
#if !defined(H7_MEMORY_HOSTTEST) || defined(H7_MEMORY_HOSTTEST_PF)
    g_mm_api->sync_pf_us(pf_us, (u32)PQ_LIVE);
#endif
#if !defined(H7_MEMORY_HOSTTEST)
    if (g_mm_api->set_gov_weights) {
        u32 cu = pf_us[PQ_FRAME_CPU];
        u32 gu = pf_mean[PQ_GPU_BUSY];
        u32 cq = (cu << 8) >> 14; /* 16.38 ms -> 256 (1.0x Q8); pure shift, 0 div */
        u32 gq = (gu << 8) >> 14;
        if (cq < 64u) cq = 64u; else if (cq > 512u) cq = 512u;
        if (gq < 64u) gq = 64u; else if (gq > 512u) gq = 512u;
        g_mm_api->set_gov_weights((u16)cq, (u16)gq, (u8)(mem_pressure_active() ? 2u : 0u));
    }
#endif
    if ((mem_frame_seq & 15u) == 0u) {
        for (i = 0u; i < MEM_MAX_SLOTS; i++) {
            if (!mem_sl[i].id) continue;
            if (mem_el[i].misses) mem_el[i].misses >>= 1;
            if (mem_sl[i].refault_guard) mem_sl[i].refault_guard--;
        }
    }
    mem_safe_tick();
#if !defined(H7_MEMORY_HOSTTEST) || defined(H7_MEMORY_HOSTTEST_SIM64)
#ifdef TELEM
    if (!mem_in_drill)
#endif
    seam_mm_idle_tick();
#endif
    mem_ioc_decay_all();
    if (mem_frame_live && mem_frame_chunk < MEM_MAX_CHUNKS && mem_ch[mem_frame_chunk].in_use) {
        for (i = 0; i < MEM_MAX_SLOTS; i++) {
            if (mem_sl[i].id && mem_sl[i].profile == (u8)MEM_PROFILE_ARENA) {
                mem_rebind_fn cb = mem_el[i].on_rebind;
                void *c = mem_el[i].ctx;
                mem_handle_t *hp = mem_el[i].hptr;
                mem_frame_leaks++;
                mem_charge(mem_sl[i].size, 0u);
#ifdef MEM_SIM64_EN
                mem_sim64_release_slot_spill(i, mem_sl[i].size, (u8)MEM_LIFE_FRAME);
#endif
                memset(&mem_sl[i], 0, sizeof mem_sl[i]);
                memset(&mem_el[i], 0, sizeof mem_el[i]);
                if (hp) memset(hp, 0, sizeof *hp);
                if (cb) cb(0, 0u, c);
            }
        }
        mem_ch[mem_frame_chunk].frame_top = mem_ch[mem_frame_chunk].size;
        mem_frame_live = 0;
        mem_sync_free();
#if (defined(TELEM) || defined(PLAYTEST)) && !defined(H7_MEMORY_HOSTTEST)
#ifdef TELEM
        if (mem_frame_leaks && !mem_in_drill) __builtin_trap();
#else
        if (mem_frame_leaks) __builtin_trap();
#endif
#endif
    }
#ifdef TELEM
    if (mem_press_force) mem_press_latch = 4u;
#endif
    if (mem_press_latch) mem_press_latch--;
#ifdef MEM_SIM64_EN
    if (mem_sim64_reclaim_cool) mem_sim64_reclaim_cool--;
#endif
#if !defined(H7_MEMORY_HOSTTEST) || defined(H7_MEMORY_HOSTTEST_SIM64)
    {
        u32 tot_pg = 0u, avail_pg = 0u;
        /* #1472: At most ONE mem_krnl_query() every 32 frames; g_sim64_at_cap stays level-triggered
         * in O(1) across every frame, and periodic reclaim backs off for MEM_SIM64_BACKOFF_FR frames
         * once all elastic slots are at floor / pending (reset immediately on any new alloc/grow/toggle). */
        if ((mem_frame_seq & 31u) == 0u && mem_krnl_query(&tot_pg, &avail_pg)) {
            u32 cache_pg = avail_pg + (mem_arena_free_bytes() >> 12);
            mem_krnl_avail_kb = avail_pg << 2;
#ifdef MEM_SIM64_EN
            u32 rel_kb = mem_sim64_sample(tot_pg, avail_pg);
            if (set_sim64 && !g_ram64) {
                if ((g_sim64_at_cap || rel_kb >= MEM_SIM64_CAP_KB) && mem_sim64_reclaim_cool == 0u) {
                    u32 async_n = 0u, cap0 = mem_st_own.capacity_bytes, trim_pg, rel_after;
                    u32 deficit_b = (rel_kb > MEM_SIM64_CAP_KB) ? ((rel_kb - MEM_SIM64_CAP_KB) << 10) : (256u << 10);
                    (void)mem_direct_reclaim(MEM_ZONE_MASK_ALL, deficit_b, OXOS_MM_SCORE_UNLIM, 0u, 1u, &async_n);
                    trim_pg = cap0 > mem_st_own.capacity_bytes ? ((cap0 - mem_st_own.capacity_bytes) >> 12) : 0u;
                    avail_pg += trim_pg;
                    rel_after = mem_sim64_sample(tot_pg, avail_pg);
                    if (rel_after >= rel_kb && !async_n) mem_sim64_reclaim_cool = MEM_SIM64_BACKOFF_FR;
                    rel_kb = rel_after;
                    cache_pg = avail_pg + (mem_arena_free_bytes() >> 12);
                }
                {
                    u32 sim_pg = mem_sim64_pressure_pg(rel_kb);
                    if (sim_pg < cache_pg) cache_pg = sim_pg;
                }
            }
#endif
#ifdef TELEM
            if (mem_press_force) cache_pg = 0u;
#endif
            if (avail_pg < MEM_KRNL_ZERO_PG) mem_chunk_trim_idle(MEM_KRNL_ZERO_PG - avail_pg);
            mem_sound_tick(cache_pg);
            mem_tex_tick(cache_pg);
        }
    }
#endif
#ifdef TELEM
    if (mem_drill_req) { mem_drill_req = 0; mem_drill_run(); }
    dev_mem_pressure_tick();
#endif
}

const mem_stats_t *mem_stat_current(void)
{
    const mem_stats_t *ga = gpu_arena_stat_current();
    mem_st_comb.capacity_bytes   = mem_st_own.capacity_bytes + ga->capacity_bytes;
    mem_st_comb.used_bytes       = mem_st_own.used_bytes + ga->used_bytes;
    mem_st_comb.high_water_bytes = mem_st_own.high_water_bytes + ga->high_water_bytes;
    mem_st_comb.degraded_count   = mem_st_own.degraded_count + ga->degraded_count;
    mem_st_comb.refused_count    = mem_st_own.refused_count + ga->refused_count;
    return &mem_st_comb;
}

uint32_t mem_pressure_active(void)
{
    const mem_stats_t *ga = gpu_arena_stat_current();
    u32 ga_trig = (ga->refused_count != mem_ga_ref_prev || ga->degraded_count != mem_ga_deg_prev);
    mem_ga_ref_prev = ga->refused_count;
    mem_ga_deg_prev = ga->degraded_count;
    if (ga_trig) mem_press_latch = 4u;
#ifdef TELEM
    if (mem_inj_mode == 1u) return 1u;
#endif
#ifdef MEM_SIM64_EN
    if (g_sim64_at_cap) return 1u;
#endif
    if (mem_press_latch) return 1u;
    if (mem_st_own.capacity_bytes &&
        mem_st_own.capacity_bytes - mem_st_own.used_bytes <= (mem_st_own.capacity_bytes >> 3))
        return 1u;
    return 0u;
}

uint32_t mem_arena_free_bytes(void)
{
    return __atomic_load_n(&mem_free_now, __ATOMIC_RELAXED);
}

uint32_t mem_avail_kb(void)
{
#ifdef MEM_SIM64_EN
    if (set_sim64 && !g_ram64) {
        u32 cap = MEM_SIM64_CAP_KB;
        return cap > g_sim64_est_rel_kb ? (cap - g_sim64_est_rel_kb) : 0u;
    }
#endif
    return mem_krnl_avail_kb + (mem_arena_free_bytes() >> 10);
}

#if defined(TELEM) || defined(PLAYTEST) || defined(H7_MEMORY_HOSTTEST)
uint32_t mem_arena_free_min_bytes(void)
{
    u32 cur = __atomic_load_n(&mem_free_now, __ATOMIC_RELAXED);
    u32 prev = __atomic_exchange_n(&mem_free_win_min, cur, __ATOMIC_RELAXED);
    return prev < cur ? prev : cur;
}
#endif

static void mem_record_oom(u32 need_b, u32 max_b, u16 cid, u16 fl)
{
#if defined(TELEM) || defined(PLAYTEST) || defined(H7_MEMORY_HOSTTEST)
    mem_oom_last.need_bytes = need_b;
    mem_oom_last.max_bytes  = max_b;
    mem_oom_last.frame_seq  = mem_frame_seq;
    mem_oom_last.client_id  = cid;
    mem_oom_last.flags      = fl;
#if (defined(TELEM) || defined(PLAYTEST)) && !defined(H7_MEMORY_HOSTTEST)
    if (fl != 1u) { /* #1479: only hard-floor / backing OOMs trigger fatal OOM recovery, not soft max_b clamps */
#ifdef TELEM
        h7_wd_oom_recover_gated(mem_in_drill, 4u, cid, need_b, mem_arena_free_bytes() >> 10);
#else
        h7_wd_oom_recover_gated(0u, 4u, cid, need_b, mem_arena_free_bytes() >> 10);
#endif
    }
#endif
#else
    (void)need_b; (void)max_b; (void)cid; (void)fl;
#endif
}

uint32_t mem_elastic_bind(const mem_handle_t *h, uint16_t client_id, uint8_t pf_stage, uint8_t parent_feat)
{
    struct mem_slot *sl;
    u32 idx;
    if (!h || !h->id || !client_id) return 0u;
    sl = mem_slot_find(h->id);
    if (!sl || (sl->profile != (u8)MEM_PROFILE_STEPPED && sl->profile != (u8)MEM_PROFILE_CONTINUOUS)) return 0u;
    sl->parent_feat = parent_feat < (u8)MM_FEAT_COUNT ? parent_feat : (u8)MM_FEAT_NONE;
    sl->refault_guard = 0u;
    idx = (u32)(sl - mem_sl);
    memset(&mem_el[idx], 0, sizeof mem_el[idx]);
    mem_el[idx].client_id = client_id;
    mem_el[idx].pf_stage  = pf_stage;
    mem_el[idx].elem_b    = 1u;
    mem_el[idx].bound     = 1u;
    return 1u;
}

uint32_t mem_elastic_unbind(const mem_handle_t *h)
{
    struct mem_slot *sl;
    u32 idx;
    if (!h || !h->id) return 0u;
    sl = mem_slot_find(h->id);
    if (!sl) return 0u;
    idx = (u32)(sl - mem_sl);
    if (!mem_el[idx].bound) return 0u;
    memset(&mem_el[idx], 0, sizeof mem_el[idx]);
    return 1u;
}

uint32_t mem_elastic_snapshot(mem_elastic_stat_t *out, uint32_t cap)
{
    u32 i, n = 0u;
    if (!out || !cap) return 0u;
    for (i = 0u; i < MEM_MAX_SLOTS && n < cap; i++) {
        if (!mem_sl[i].id || !mem_el[i].bound) continue;
        out[n].handle_id       = mem_sl[i].id;
        out[n].granted_bytes   = mem_sl[i].size;
        out[n].peak_bytes      = mem_el[i].peak_b;
        out[n].used_bytes      = mem_el[i].used_b;
        out[n].client_id       = mem_el[i].client_id;
        out[n].hwm_low_frames  = mem_el[i].hwm_low;
        out[n].grow_count      = mem_el[i].grows;
        out[n].degraded_frames = mem_el[i].deg_fr;
        out[n].oom_count       = mem_el[i].ooms;
        out[n].pf_stage        = mem_el[i].pf_stage;
        out[n].parent_feat     = mem_sl[i].parent_feat;
        out[n].refault_guard   = mem_sl[i].refault_guard;
        out[n].flags           = (uint8_t)(((mem_sl[i].flags & MEM_FL_Z_LRU) ? MEM_ELAST_FL_Z_LRU : 0u)
                               | ((mem_sl[i].flags & MEM_FL_SHRINK) ? MEM_ELAST_FL_SHRINK : 0u)
                               | ((mem_sl[i].size < mem_sl[i].max_b && mem_el[i].deg_fr) ? MEM_ELAST_FL_DEGRADED : 0u));
        out[n].miss_count      = mem_el[i].misses;
        n++;
    }
    return n;
}

/* #1360 IoC client API: mem_bind_client / mem_need / mem_miss / mem_step_grow */
uint32_t mem_bind_client(mem_handle_t *h, const mem_client_desc_t *d)
{
    struct mem_slot *sl;
    struct mem_elast_ent *el;
    u32 st;
    if (!h || !d || !d->client_id || (d->fixed_hdr_bytes & 3u)) return (u32)MEM_ST_REFUSED;
    st = mem_acquire(&d->contract, h);
    if (st > (u32)MEM_ST_DEGRADED) return st;
    sl = mem_slot_find(h->id);
    if (sl) {
        if (sl->profile == (u8)MEM_PROFILE_STEPPED || sl->profile == (u8)MEM_PROFILE_CONTINUOUS) {
            (void)mem_elastic_bind(h, d->client_id, d->pf_stage, d->parent_feat);
        } else {
            sl->parent_feat = d->parent_feat < (u8)MM_FEAT_COUNT ? d->parent_feat : (u8)MM_FEAT_NONE;
        }
        el = &mem_el[sl - mem_sl];
        el->hptr = h; el->on_rebind = d->on_rebind; el->ctx = d->ctx;
        el->fixed_hdr_b = d->fixed_hdr_bytes; el->elem_b = d->elem_bytes;
        el->grow_q = d->grow_quantum; el->disk_max_b = d->disk_max_bytes; el->target_b = d->contract.req.target_bytes;
        el->domain = d->domain; el->frame_used = d->fixed_hdr_bytes;
    }
    if (d->on_rebind) d->on_rebind((void *)(uintptr_t)h->base_addr, h->granted_bytes, d->ctx);
    if (h && h->id) mem_nfc[h->id & MEM_NFC_MASK].id = 0u;
    return st;
}

void *mem_need(mem_handle_t *h, uint32_t need_elems)
{
    struct mem_need_fc *fc;
    struct mem_slot *sl;
    struct mem_elast_ent *el;
    u32 need_b, prev_b, prev_va;
    if (!h || !h->id) return 0;
    fc = &mem_nfc[h->id & MEM_NFC_MASK];
    if (fc->id == h->id && fc->sl->id == h->id &&
        fc->granted_b == h->granted_bytes && fc->base_addr == h->base_addr &&
        fc->sl->size == h->granted_bytes) {
        sl = fc->sl;
        el = fc->el;
        need_b = el->fixed_hdr_b + need_elems * el->elem_b;
        if (need_b > el->frame_used) el->frame_used = need_b;
        if (need_b <= sl->size) return (void *)(uintptr_t)h->base_addr;
    } else {
        sl = mem_slot_find(h->id);
        if (!sl) return 0;
        el = &mem_el[sl - mem_sl];
        need_b = el->fixed_hdr_b + need_elems * el->elem_b;
        if (need_b > el->frame_used) el->frame_used = need_b;
    }
    if (need_b > sl->size) {
        u32 req_b = el->grow_q ? mem_up(need_b, el->grow_q) : need_b;
        if (req_b > sl->max_b && need_b <= sl->max_b) req_b = sl->max_b;
        prev_b = h->granted_bytes; prev_va = h->base_addr;
        if (mem_ensure(h, req_b) > (u32)MEM_ST_DEGRADED) { fc->id = 0u; return 0; }
        if (el->on_rebind && (h->granted_bytes != prev_b || h->base_addr != prev_va))
            el->on_rebind((void *)(uintptr_t)h->base_addr, h->granted_bytes, el->ctx);
        if (need_b > sl->size) { fc->id = 0u; return 0; }
    }
    if (need_b <= sl->size) {
        fc->id = h->id; fc->granted_b = h->granted_bytes; fc->base_addr = h->base_addr;
        fc->last_elems = need_elems; fc->last_need_b = need_b; fc->sl = sl; fc->el = el;
    } else {
        fc->id = 0u;
    }
    return (void *)(uintptr_t)h->base_addr;
}

void mem_miss(mem_handle_t *h)
{
    struct mem_slot *sl = (h && h->id) ? mem_slot_find(h->id) : 0;
    if (!sl) return;
    {
        struct mem_elast_ent *el = &mem_el[sl - mem_sl];
        if (el->misses < 0xFFFFu) el->misses++;
        if (el->last_shrink_epoch && (mem_reclaim_epoch - el->last_shrink_epoch) <= 4u && sl->refault_guard < 16u)
            sl->refault_guard = (u8)(sl->refault_guard + 2u);
    }
}

uint32_t mem_step_grow(mem_handle_t *h, uint32_t delta_bytes, uint32_t owner_id)
{
    struct mem_slot *sl = (h && h->id) ? mem_slot_find(h->id) : 0;
    struct mem_elast_ent *el;
    u32 st;
    (void)owner_id;
    if (!sl) return (u32)MEM_ST_REFUSED;
    st = mem_resize(h, h->granted_bytes + delta_bytes);
    el = &mem_el[sl - mem_sl];
    if (st == (u32)MEM_ST_GRANTED && el->on_rebind)
        el->on_rebind((void *)(uintptr_t)h->base_addr, h->granted_bytes, el->ctx);
    mem_nfc[h->id & MEM_NFC_MASK].id = 0u;
    return st;
}

uint32_t mem_ensure(mem_handle_t *h, uint32_t need_bytes)
{
    struct mem_slot *sl;
    struct mem_elast_ent *el;
    u32 tgt, st;
    if (!h || !h->id) return (uint32_t)MEM_ST_REFUSED;
    sl = mem_slot_find(h->id);
    if (!sl) return (uint32_t)MEM_ST_REFUSED;
    el = &mem_el[sl - mem_sl];
    el->used_b = need_bytes;
    if (need_bytes > el->peak_b) el->peak_b = need_bytes;
    if (need_bytes <= sl->size) return (uint32_t)MEM_ST_GRANTED;
    if (need_bytes > sl->max_b) {
        if (el->ooms < 0xFFFFu) el->ooms++;
        mem_record_oom(need_bytes, sl->max_b, el->client_id, 1u);
        mem_st_own.refused_count++;
        return (uint32_t)MEM_ST_REFUSED;
    }
    tgt = need_bytes < sl->min_b ? sl->min_b : need_bytes;
    if (sl->profile == (u8)MEM_PROFILE_STEPPED && sl->step_b) {
        u32 d = tgt - sl->min_b;
        if (d) tgt = sl->min_b + (((d - 1u) / sl->step_b) + 1u) * sl->step_b;
    } else {
        u32 gran = (sl->max_b < 65536u) ? 1024u : 4096u;
        u32 pad = tgt >> 4;
        if (pad > 8192u) pad = 8192u;
        tgt = mem_up(tgt + pad, gran);
    }
    if (tgt > sl->max_b) tgt = sl->max_b;
    st = mem_resize(h, tgt);
    mem_nfc[h->id & MEM_NFC_MASK].id = 0u;
    if (st == (uint32_t)MEM_ST_GRANTED) {
        if (el->grows < 0xFFFFu) el->grows++;
        el->hwm_low = 0u;
        return st;
    }
    if (st == (uint32_t)MEM_ST_BLOCKED) {
        if (el->deg_fr < 0xFFFFu) el->deg_fr++;
        return st;
    }
    if (el->ooms < 0xFFFFu) el->ooms++;
    mem_record_oom(need_bytes, sl->max_b, el->client_id, 2u);
    return st;
}

static uint32_t mem_hwm_tick(mem_handle_t *h, uint32_t used_bytes, uint16_t decay_frames)
{
    struct mem_slot *sl;
    struct mem_elast_ent *el;
    u32 step, lim, tgt;
    if (!h || !h->id) return 0u;
    sl = mem_slot_find(h->id);
    if (!sl) return 0u;
    el = &mem_el[sl - mem_sl];
    el->used_b = used_bytes;
    if (used_bytes > el->peak_b) el->peak_b = used_bytes;
    if (used_bytes > el->win_cur) el->win_cur = used_bytes;
    if (sl->profile == (u8)MEM_PROFILE_CONTINUOUS) {
        u32 gran = (sl->max_b < 65536u) ? 1024u : 4096u;
        u32 period = decay_frames ? (u32)decay_frames : 15u;
        if (mem_pressure_active()) {
            tgt = mem_up(used_bytes, MEM_DEF_ALIGN);
            if (tgt < sl->min_b) tgt = sl->min_b;
            if (sl->size > tgt && mem_resize(h, tgt) == (uint32_t)MEM_ST_GRANTED) {
                mem_nfc[h->id & MEM_NFC_MASK].id = 0u;
                el->peak_b = used_bytes;
                return 1u;
            }
            return 0u;
        }
        if (++el->win_fr >= period) {
            u32 rmax = el->win_cur > el->win_prev ? el->win_cur : el->win_prev;
            el->win_prev = el->win_cur;
            el->win_cur = used_bytes;
            el->win_fr = 0u;
            tgt = mem_up(rmax + gran, gran);
            if (tgt < sl->min_b) tgt = sl->min_b;
            if (tgt > sl->max_b) tgt = sl->max_b;
            if (sl->size > tgt && (s32)(mem_frame_seq - sl->dwell_until) >= 0 &&
                mem_resize(h, tgt) == (uint32_t)MEM_ST_GRANTED) {
                el->peak_b = used_bytes;
                return 1u;
            }
        }
        return 0u;
    }
    step = sl->step_b ? sl->step_b : (sl->size >> 2);
    lim = decay_frames ? (u32)decay_frames : MEM_HWM_DECAY_DEFAULT;
    if (sl->size > sl->min_b && step && used_bytes + step <= sl->size) {
        if (el->hwm_low < 0xFFFFu) el->hwm_low++;
        if ((u32)el->hwm_low >= lim && (s32)(mem_frame_seq - sl->dwell_until) >= 0) {
            tgt = sl->size > step ? sl->size - step : sl->min_b;
            if (tgt < sl->min_b) tgt = sl->min_b;
            if (mem_resize(h, tgt) == (uint32_t)MEM_ST_GRANTED) {
                el->hwm_low = 0u;
                el->peak_b = used_bytes;
                return 1u;
            }
        }
    } else {
        el->hwm_low = 0u;
    }
    return 0u;
}

uint32_t mem_map_end(void)
{
    u32 i, swept = 0u;
#ifndef H7_MEMORY_HOSTTEST
#ifdef TELEM
    if (!mem_in_drill)
#endif
    seam_mm_map_end();
#endif
    for (i = 0u; i < MEM_MAX_SLOTS; i++) {
        mem_handle_t tmp;
        mem_handle_t *hp;
        if (!mem_sl[i].id || mem_sl[i].rsv0 != (u8)MEM_LIFE_MAP) continue;
        hp = mem_el[i].hptr;
        if (hp) {
            mem_release(hp);
        } else {
            memset(&tmp, 0, sizeof tmp);
            tmp.id = mem_sl[i].id;
            mem_release(&tmp);
        }
        swept++;
    }
    return swept;
}

__attribute__((noinline)) uint32_t mem_frame_leak_count(void) { return mem_frame_leaks; }
#if defined(TELEM) || defined(PLAYTEST) || defined(H7_MEMORY_HOSTTEST)
__attribute__((noinline)) const mem_oom_fault_t *mem_last_oom_fault(void) { return &mem_oom_last; }
#endif

/* ---- #1293 Slice 1: stock 22 MiB tag-cache unused per-map gap reclamation ----
 * Halo CE packs tag_data bottom-up from tag_base (0x803A6000) and every structure_bsp
 * top-down from tag_base + 22 MiB (0x819A6000). The middle hole
 * [align_up(tag_base + tag_size, 4096) .. align_down(min_i(bsp[i].addr), 4096))
 * is never touched by map_load or mid-level structure_bsp_switch. */
void mem_tag_tail_calc_gap(uint32_t tag_base, uint32_t tag_size, const mem_bsp_span_t *bsps, uint32_t bsp_cnt,
                           uint32_t *out_lo, uint32_t *out_hi)
{
    u32 lo = (tag_base + tag_size + (MEM_TAG_TAIL_ALIGN - 1u)) & ~(MEM_TAG_TAIL_ALIGN - 1u);
    u32 hi = tag_base + MEM_TAG_CACHE_SIZE;
    u32 i;
    for (i = 0u; i < bsp_cnt; i++) {
        u32 a = bsps[i].addr & ~(MEM_TAG_TAIL_ALIGN - 1u);
        if (a < hi) hi = a;
    }
    *out_lo = lo;
    *out_hi = hi;
}

void mem_tag_tail_evacuate(void)
{
    u32 i;
    struct mem_chunk *ch = &mem_ch[MEM_TAG_TAIL_CH];
    if (!ch->in_use) return;
    for (i = 0u; i < MEM_MAX_SPANS; i++) {
        if (mem_sp[i].size && mem_sp[i].chunk == (u8)MEM_TAG_TAIL_CH) mem_sp[i].size = 0u;
    }
    mem_st_own.capacity_bytes -= ch->size;
    memset(ch, 0, sizeof *ch);
    mem_sync_free();
}

uint32_t mem_tag_tail_register_ex(uint32_t tag_base, uint32_t tag_size, const mem_bsp_span_t *bsps, uint32_t bsp_cnt)
{
    u32 lo, hi, avail;
    struct mem_span *sp;
    struct mem_chunk *ch = &mem_ch[MEM_TAG_TAIL_CH];
    mem_tag_tail_calc_gap(tag_base, tag_size, bsps, bsp_cnt, &lo, &hi);
    avail = hi - lo;
    sp = mem_span_free_slot();
    ch->base = lo; ch->size = avail; ch->frame_top = avail;
    ch->zone = (u8)MEM_ZONE_GENERAL; ch->in_use = 1u;
    sp->base = lo; sp->size = avail; sp->chunk = (u8)MEM_TAG_TAIL_CH; sp->used = 0u;
    mem_st_own.capacity_bytes += avail;
    __atomic_fetch_add(&mem_free_win_min, avail, __ATOMIC_RELAXED);
    mem_sync_free();
    return avail;
}

#ifndef H7_MEMORY_HOSTTEST
void mem_tag_tail_register(void)
{
    u32 tag_base = *(volatile u32 *)0x002E2D18u;
    u32 tag_size = *(volatile u32 *)0x002DE9D8u; /* map_load 0x3544b: cache_file_header+0x14 */
    u32 hdr = *(volatile u32 *)0x002DF1C4u;
    u32 tidx = *(volatile u32 *)0x0039CE24u;
    u32 scnr_id = *(volatile u32 *)(hdr + 4u);
    u32 scnr = *(volatile u32 *)(tidx + ((scnr_id & 0xFFFFu) << 5) + 0x14u);
    u32 bsp_cnt = *(volatile u32 *)(scnr + 0x5A4u); /* structure_bsp_switch 0x58cf8 */
    u32 bsp_ptr = *(volatile u32 *)(scnr + 0x5A8u); /* structure_bsp_switch 0x58d09 */
    mem_bsp_span_t bsps[16];
    u32 i;
    for (i = 0u; i < bsp_cnt; i++) {
        bsps[i].size = *(volatile u32 *)(bsp_ptr + (i << 5) + 4u); /* structure_bsp_load 0x3551b */
        bsps[i].addr = *(volatile u32 *)(bsp_ptr + (i << 5) + 8u); /* structure_bsp_load 0x35511 */
    }
    (void)mem_tag_tail_register_ex(tag_base, tag_size, bsps, bsp_cnt);
}

void mem_tag_tail_register_bsp(uint32_t bsp_addr)
{
    mem_bsp_span_t one;
    one.addr = bsp_addr;
    one.size = 0u;
    (void)mem_tag_tail_register_ex(*(volatile u32 *)0x002E2D18u, *(volatile u32 *)0x002DE9D8u, &one, 1u);
}

/* #1293 S1b: hook structure_bsp_switch (0x58D62 -> structure_bsp_load 0x35510)
 * so MEM_TAG_TAIL_CH expands to the active BSP's exact [tag_end .. active_bsp_addr) gap. */
__asm__(".text\n"
        ".globl mem_bsp_load_hook\n"
        "mem_bsp_load_hook:\n"
        "    pushal\n"
        "    pushfl\n"
        "    call mem_tag_tail_evacuate\n"
        "    popfl\n"
        "    popal\n"
        "    call 0x35510\n"
        "    pushal\n"
        "    pushfl\n"
        "    testb %al, %al\n"
        "    jz   1f\n"
        "    pushl 8(%edi)\n"
        "    call mem_tag_tail_register_bsp\n"
        "    addl $4, %esp\n"
        "1:  popfl\n"
        "    popal\n"
        "    ret\n");
#endif

#ifdef TELEM
/* Zero-leak on-console self-test of every profile, resize path, and fault injection (--cov-branch). */
static void drill_ioc_cb(void *b, uint32_t g, void *ctx) { (void)b; (void)g; (*(u32 *)ctx)++; }
static void mem_drill_run(void)
{
    u32 used0 = mem_st_own.used_bytes, id0 = mem_next_id, leaks0 = mem_frame_leaks, ok = 0, bad = 0, last = 0, i, chunks = 0, low_cap = 0;
    mem_handle_t hf, hs, hc, ha, hl, hbad, h_im, h_ia;
    u32 cb_cnt = 0u;
    mem_contract_t c;
    mem_in_drill = 1u;
    if (!mem_swept) mem_arena_sweep();
    for (i = 0; i < MEM_MAX_CHUNKS; i++) if (mem_ch[i].in_use) {
        chunks++;
        if (mem_ch[i].zone == (u8)MEM_ZONE_LOW_DMA) low_cap += mem_ch[i].size;
    }
    /* 1. Invalid contract fails closed */
    memset(&c, 0, sizeof c);
    if (mem_acquire(&c, &hbad) == (u32)MEM_ST_REFUSED) ok++; else { bad++; last = 1u; }
    /* 2. FIXED general */
    c.req.owner_id = 0xD1u; c.req.align = 64u; c.req.min_bytes = 4096u; c.req.target_bytes = 4096u; c.req.max_bytes = 4096u;
    c.req.lifetime = (u8)MEM_LIFE_MAP; c.req.mem_class = (u8)MEM_CLASS_CPU; c.req.oom_policy = (u8)MEM_OOM_REFUSE;
    c.profile = (u8)MEM_PROFILE_FIXED; c.zone = (u8)MEM_ZONE_GENERAL;
    if (mem_acquire(&c, &hf) == (u32)MEM_ST_GRANTED && hf.base_addr) ok++; else { bad++; last = 2u; }
    if (mem_resize(&hf, 8192u) == (u32)MEM_ST_REFUSED) ok++; else { bad++; last = 3u; }
    /* 3. STEPPED shrink + grow + veto */
    c.req.min_bytes = 4096u; c.req.target_bytes = 16384u; c.req.max_bytes = 32768u;
    c.step_bytes = 4096u; c.profile = (u8)MEM_PROFILE_STEPPED; c.req.oom_policy = (u8)MEM_OOM_DEGRADE;
    if (mem_acquire(&c, &hs) == (u32)MEM_ST_GRANTED && hs.granted_bytes == 16384u) ok++; else { bad++; last = 4u; }
    if (mem_resize(&hs, 8192u) == (u32)MEM_ST_GRANTED && hs.granted_bytes == 8192u) ok++; else { bad++; last = 5u; }
    if (mem_resize(&hs, 16384u) == (u32)MEM_ST_GRANTED && hs.granted_bytes == 16384u) ok++; else { bad++; last = 6u; }
    if (mem_resize(&hs, 65536u) == (u32)MEM_ST_REFUSED) ok++; else { bad++; last = 7u; }
    /* 4. CONTINUOUS + injected DEGRADED + REFUSED + pressure */
    c.step_bytes = 0; c.profile = (u8)MEM_PROFILE_CONTINUOUS;
    mem_inj_mode = 2u;
    if (mem_acquire(&c, &hc) == (u32)MEM_ST_DEGRADED && hc.granted_bytes == 4096u) ok++; else { bad++; last = 8u; }
    mem_inj_mode = 3u;
    if (mem_acquire(&c, &hbad) == (u32)MEM_ST_REFUSED) ok++; else { bad++; last = 9u; }
    mem_inj_mode = 1u;
    if (mem_pressure_active() == 1u) ok++; else { bad++; last = 10u; }
    mem_inj_mode = 0u;
    /* 5. ARENA frame bump */
    c.req.lifetime = (u8)MEM_LIFE_FRAME; c.req.mem_class = (u8)MEM_CLASS_ARENA;
    c.req.min_bytes = 2048u; c.req.target_bytes = 4096u; c.req.max_bytes = 8192u;
    c.profile = (u8)MEM_PROFILE_ARENA;
    if (mem_acquire(&c, &ha) == (u32)MEM_ST_GRANTED && ha.base_addr) ok++; else { bad++; last = 11u; }
    /* 6. FIXED low-DMA WC zone */
    c.req.lifetime = (u8)MEM_LIFE_MAP; c.req.mem_class = (u8)MEM_CLASS_GPU_CONTIG;
    c.req.min_bytes = 4096u; c.req.target_bytes = 4096u; c.req.max_bytes = 4096u;
    c.profile = (u8)MEM_PROFILE_FIXED; c.zone = (u8)MEM_ZONE_LOW_DMA;
    if (mem_acquire(&c, &hl) == (u32)MEM_ST_GRANTED && hl.base_addr) ok++; else { bad++; last = 12u; }
    /* 7. Zero static priorities in req.flags + report-slot pool bounds (#1380/#1206) */
    {
        mem_contract_t cbad = c;
        cbad.req.flags = 80u; /* low-byte static priority bits must be rejected fail-closed */
        if (mem_acquire(&cbad, &hbad) == (u32)MEM_ST_REFUSED) ok += 2u; else { bad++; last = 13u; }
    }
    {
        u16 r0 = mem_report_alloc(0xD1u), r1 = mem_report_alloc(0xD1u);
        if (r0 >= MEM_REPORT_BASE && r0 < MEM_REPORT_BASE + MEM_REPORT_COUNT &&
            r1 != r0 && r1 != MEM_REPORT_NONE &&
            mem_report_free(r0) == 1u && mem_report_free(r0) == 0u &&
            mem_report_free(r1) == 1u && mem_report_free(0x100u) == 0u &&
            mem_report_free(0x1000u) == 0u) ok++;
        else { bad++; last = 15u; }
    }
    /* 8. Z_LRU disk-backing policy: fail-closed on FIXED, accepted on elastic (#1206) */
    {
        mem_handle_t hz;
        c.req.flags = MEM_FLAG_BACK_Z_LRU;
        if (mem_acquire(&c, &hbad) == (u32)MEM_ST_REFUSED) {
            c.req.min_bytes = 4096u; c.req.target_bytes = 8192u; c.req.max_bytes = 16384u;
            c.step_bytes = 4096u; c.profile = (u8)MEM_PROFILE_STEPPED; c.zone = (u8)MEM_ZONE_GENERAL;
            if (mem_acquire(&c, &hz) == (u32)MEM_ST_GRANTED &&
                mem_is_disk_backed(&hz) == 1u && mem_is_disk_backed(&hs) == 0u) ok++;
            else { bad++; last = 16u; }
            /* 9. #1243/#1380 closed-loop elastic bind/ensure/hwm/keep_score/unbind drill (zero-leak) */
            {
                mem_elastic_stat_t snap[4];
                mem_handle_t hinv = {0};
                u32 b_ok = mem_elastic_bind(&hz, 0xD2u, 1u, (u8)MM_FEAT_CULLER) &
                           mem_elastic_bind(&hs, 0xD1u, 2u, (u8)MM_FEAT_GEAA) &
                           mem_elastic_bind(&hc, 0xD3u, 1u, (u8)MM_FEAT_TICK);
                u32 sn = mem_elastic_snapshot(snap, 4u);
                u32 e1 = mem_ensure(&hz, 8192u);
                u32 e2 = mem_ensure(&hz, 12288u);
                u32 e3 = mem_ensure(&hc, 8192u);
                u32 e4 = mem_ensure(&hz, 32768u);
                u32 e5, e6, k, u_ok, p9;
                struct mem_slot *slz = mem_slot_find(hz.id);
                mem_inj_mode = 4u; e5 = mem_ensure(&hz, 16384u);
                mem_inj_mode = 5u; e6 = mem_ensure(&hz, 16384u);
                mem_inj_mode = 0u;
                hinv.id = 0xDEAD0001u;
                (void)mem_hwm_tick(&hinv, 0u, 2u);
                (void)mem_hwm_tick(&hs, 16384u, 2u);
                if (slz) slz->dwell_until = mem_frame_seq;
                for (k = 0u; k < 4u; k++) (void)mem_hwm_tick(&hz, 4096u, 2u);
                u_ok = mem_elastic_unbind(&hz) & mem_elastic_unbind(&hs) & mem_elastic_unbind(&hc);
                p9 = (u32)((b_ok != 0u) & (sn >= 3u) &
                           (e1 == (u32)MEM_ST_GRANTED) & (e2 == (u32)MEM_ST_GRANTED) &
                           (e3 == (u32)MEM_ST_GRANTED) & (e4 == (u32)MEM_ST_REFUSED) &
                           (e5 == (u32)MEM_ST_BLOCKED) & (e6 == (u32)MEM_ST_REFUSED) &
                           (u_ok != 0u) & (mem_last_oom_fault()->client_id == 0xD2u));
                ok += p9;
                bad += 1u - p9;
            }
            mem_release(&hz);
        } else { bad++; last = 16u; }
    }
    /* 10. #1344 MEM_FLAG_USAGE_FLOOR + tight CONTINUOUS 15-frame rolling_max & 0%-margin pressure shrink */
    {
        mem_handle_t hu, hb;
        u32 k, r1, r2, p10;
        struct mem_slot *slu;
        c.req.min_bytes = 4096u; c.req.target_bytes = 4096u; c.req.max_bytes = 4096u;
        c.step_bytes = 0u; c.profile = (u8)MEM_PROFILE_FIXED; c.zone = (u8)MEM_ZONE_GENERAL;
        c.req.flags = (u16)MEM_FLAG_USAGE_FLOOR;
        r1 = (mem_acquire(&c, &hbad) == (u32)MEM_ST_REFUSED);
        c.req.max_bytes = 32768u; c.profile = (u8)MEM_PROFILE_CONTINUOUS;
        r2 = (mem_acquire(&c, &hu) == (u32)MEM_ST_GRANTED);
        (void)mem_elastic_bind(&hu, 0xD4u, 1u, (u8)MM_FEAT_CULLER);
        (void)mem_ensure(&hu, 16000u);
        slu = mem_slot_find(hu.id);
        if (slu) slu->dwell_until = mem_frame_seq;
        (void)mem_reclaim_for((u8)MEM_ZONE_GENERAL, 4096u, OXOS_MM_SCORE_UNLIM, 0u);
        if (mem_pending_shrink(&hu)) (void)mem_ack_shrink(&hu, (u16)MEM_REPORT_NONE);
        if (slu) slu->dwell_until = mem_frame_seq;
        for (k = 0u; k < 4u; k++) (void)mem_hwm_tick(&hu, 6000u, 2u);
        mem_inj_mode = 1u;
        (void)mem_hwm_tick(&hu, 6000u, 2u);
        (void)mem_hwm_tick(&hu, 6000u, 2u);
        mem_inj_mode = 0u;
        mem_release(&hu);
        c.req.min_bytes = 65536u; c.req.target_bytes = 65536u; c.req.max_bytes = 262144u;
        if (mem_acquire(&c, &hb) == (u32)MEM_ST_GRANTED) {
            (void)mem_ensure(&hb, 160000u);
            mem_release(&hb);
        }
        p10 = r1 & r2;
        ok += p10; bad += 1u - p10;
    }
    /* 11. #1360 IoC drill: mem_bind_client, mem_need, mem_miss, pending shrink, arena & map_end callbacks */
    {
        mem_client_desc_t d_ioc;
        struct mem_slot *slim;
        memset(&h_im, 0, sizeof h_im);
        memset(&h_ia, 0, sizeof h_ia);
        memset(&d_ioc, 0, sizeof d_ioc);
        d_ioc.contract.req.owner_id = 0xD5u; d_ioc.contract.req.align = 64u;
        d_ioc.contract.req.min_bytes = 4096u; d_ioc.contract.req.target_bytes = 4096u; d_ioc.contract.req.max_bytes = 32768u;
        d_ioc.contract.req.flags = 0u; d_ioc.contract.req.lifetime = (u8)MEM_LIFE_MAP;
        d_ioc.contract.req.mem_class = (u8)MEM_CLASS_CPU; d_ioc.contract.req.oom_policy = (u8)MEM_OOM_DEGRADE;
        d_ioc.contract.profile = (u8)MEM_PROFILE_CONTINUOUS; d_ioc.contract.zone = (u8)MEM_ZONE_GENERAL;
        d_ioc.fixed_hdr_bytes = 256u; d_ioc.elem_bytes = 64u; d_ioc.grow_quantum = 4096u;
        d_ioc.on_rebind = drill_ioc_cb; d_ioc.ctx = &cb_cnt; d_ioc.client_id = 0xD5u; d_ioc.pf_stage = 1u; d_ioc.parent_feat = (u8)MM_FEAT_CULLER;
        if (mem_bind_client(&h_im, &d_ioc) <= (u32)MEM_ST_DEGRADED) {
            (void)mem_need(&h_im, 200u);
            mem_miss(&h_im);
            (void)mem_step_grow(&h_im, 4096u, 0xD5u);
            mem_inj_mode = 5u;
            (void)mem_step_grow(&h_im, 4096u, 0xD5u);
            mem_inj_mode = 0u;
            slim = mem_slot_find(h_im.id);
            if (slim) { slim->dwell_until = mem_frame_seq; if (!(slim->flags & MEM_FL_SHRINK)) mem_shrink_pend++; slim->flags |= MEM_FL_SHRINK; slim->want_size = 4096u; }
        }
        d_ioc.contract.req.min_bytes = 2048u; d_ioc.contract.req.target_bytes = 4096u; d_ioc.contract.req.max_bytes = 8192u;
        d_ioc.contract.req.flags = 0u; d_ioc.contract.req.lifetime = (u8)MEM_LIFE_FRAME;
        d_ioc.contract.req.mem_class = (u8)MEM_CLASS_ARENA; d_ioc.contract.profile = (u8)MEM_PROFILE_ARENA;
        d_ioc.client_id = 0xD6u;
        (void)mem_bind_client(&h_ia, &d_ioc);
        ok += (u32)(cb_cnt >= 2u);
        /* 12. #1367 / #1418 mem_record_oom drill (dev-only: must not call release fb_pool_alloc) */
        {
            mem_record_oom(4096u, 4096u, 0xD7u, 0u);
            ok += 1u;
        }
        /* 13. #1380 OXOS MM v2 bridge drill (noop fallback + real ordinal 453 re-attach) */
        {
            oxos_zram_stats_t zs;
            uint32_t vh = 0u;
            oxos_mm_contract_t vc;
            const oxos_mm_v2_api_t *(GC_STD * volatile noop_get)(u32) = mm_noop_get_api;
            memset(&vc, 0, sizeof vc);
            mm_bridge_attach(0);
            (void)mem_bind_client_v2(&vh, &vc, 0u);
            mem_unbind_client_v2(0u);
            (void)mem_need_v2(0u, 0u);
            (void)g_mm_api->tlsf_alloc(0u);
            g_mm_api->tlsf_free(0);
            (void)mem_shrink_sync_v2(0u, OXOS_MM_SCORE_UNLIM);
            (void)g_mm_api->inflate_free_pages();
            (void)g_mm_api->register_backend(0);
            (void)mem_disk_store_v2(0u, 0u, &vc, 4u);
            (void)mem_disk_fetch_v2(0u, 0u, &vc, 4u);
            (void)mem_unaccounted_v2();
            mem_zram_stats_v2(&zs);
            mm_bridge_attach(noop_get(0u));
            mem_v2_boot_attach();
            (void)mem_unaccounted_v2();
            mem_zram_stats_v2(&zs);
            {
                u8 sv = set_sim64;
                set_sim64 = 1u;
                mem_sim64_update_at_cap(65536u, 0u);
                ok += (u32)(g_sim64_at_cap == 1u && mem_pressure_active() == 1u);
                set_sim64 = sv;
                mem_sim64_toggle_live();
            }
            ok += (u32)(mem_sim64_pressure_pg(65536u) == 0u && mem_sim64_pressure_pg(61440u) == 1024u);
        }
    }
    /* Exercise mem_frame_tick() arena leak sweep & mem_map_end() on drill-owned slots only */
    mem_inj_mode = 1u;
    mem_frame_tick();
    mem_inj_mode = 0u;
    mem_frame_leaks = leaks0;
    for (i = 0u; i < MEM_MAX_SLOTS; i++)
        if (mem_sl[i].id && mem_sl[i].id < id0 && mem_sl[i].rsv0 == (u8)MEM_LIFE_MAP) mem_sl[i].rsv0 |= 0x80u;
    (void)mem_map_end();
    for (i = 0u; i < MEM_MAX_SLOTS; i++)
        if (mem_sl[i].id && mem_sl[i].id < id0) mem_sl[i].rsv0 &= 0x7Fu;
    /* Release any remaining drill handles & reset frame bump */
    mem_release(&hf); mem_release(&hs); mem_release(&hc); mem_release(&ha); mem_release(&hl);
    bad += (u32)(mem_frame_leak_count() != leaks0);
    mem_in_drill = 0u;
    if (mem_frame_chunk < MEM_MAX_CHUNKS) mem_ch[mem_frame_chunk].frame_top = mem_ch[mem_frame_chunk].size;
    mem_frame_live = 0; mem_press_latch = 0;
    mem_sync_free();
    mem_drill_res[0]++;
    mem_drill_res[1] = ok;
    mem_drill_res[2] = bad;
    mem_drill_res[3] = mem_st_own.used_bytes > used0 ? mem_st_own.used_bytes - used0 : 0u;
    mem_drill_res[4] = chunks;
    mem_drill_res[5] = mem_st_own.capacity_bytes;
    mem_drill_res[6] = low_cap;
    mem_drill_res[7] = last;
}
#include "dev/mem_pressure.c"
#endif

#ifndef H7_MEMORY_HOSTTEST
#include "mem_sound.c"
#include "mem_tex.c"
#pragma GCC pop_options
#endif
