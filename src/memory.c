/* memory.c -- L1 greedy UMA memory manager runtime (#477, D-arch-141/142/160-162).
 * Included by occ.c after gpu_arena.c (inside the -Os unity build).
 * Integer-only (no SSE / MMX / tree-vectorize): safe from no-SSE callers and
 * lock-free DPC readers (dv_avail_sample in src/dev/dv_mem.c).
 *
 * Zones:
 *   MEM_ZONE_LOW_DMA : physical < 0x03FFB000, WC (0x404) for NV2A DMA clients.
 *   MEM_ZONE_GENERAL : 0x01A00000..0x07FFAFFF, cached (0x004) + top-down
 *                      MEM_LIFE_FRAME bump arena on the largest general chunk.
 *
 * Greedy sweep & legacy safety:
 *   mem_arena_sweep() runs lazily on the first post-Present mem_frame_tick()
 *   (strictly after Halo's texture_cache_init and D3D init). It leaves a
 *   kernel reserve for still-unmigrated mem_exceptions.tsv callers (+ DV_CAP
 *   headroom in TELEM/PLAYTEST). If kernel available pages drop below
 *   MEM_TRIM_FLOOR_PG during a legacy map load, mem_frame_tick() trims idle
 *   chunks back to the kernel cleanly (zero OOM risk).
 */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os", "no-tree-vectorize")

#define MEM_MAX_CHUNKS        12u
#define MEM_MAX_SPANS         64u
#define MEM_MAX_SLOTS         32u
#define MEM_LOW_MAX           0x03FFAFFFu
#define MEM_GEN_LO            0x01A00000u
#define MEM_GEN_HI            0x07FFAFFFu
#define MEM_PROT_WC           0x404u
#define MEM_PROT_CACHED       0x004u
#define MEM_KRNL_RSV_128_PG   2048u      /* 8 MiB reserve while legacy mem_exceptions.tsv callers remain */
#define MEM_KRNL_RSV_64_PG    1024u      /* 4 MiB reserve on 64 MiB consoles */
#define MEM_TRIM_FLOOR_PG     1024u      /* 4 MiB floor: trim idle arena chunks back to kernel below this */
#define MEM_LOW_DMA_CAP       (4u << 20) /* cap low-DMA WC harvest to 4 MiB until low clients migrate */
#define MEM_MIN_CHUNK         (256u << 10)
#define MEM_MAX_CHUNK         (4u << 20)
#define MEM_DEF_ALIGN         64u
#define MEM_PRESS_FRAMES      4u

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
    u8  profile, chunk;
};

static struct mem_chunk mem_ch[MEM_MAX_CHUNKS] __attribute__((aligned(4)));
static struct mem_span  mem_sp[MEM_MAX_SPANS]  __attribute__((aligned(4)));
static struct mem_slot  mem_sl[MEM_MAX_SLOTS]  __attribute__((aligned(4)));
static mem_stats_t      mem_st_own __attribute__((aligned(4)));
static mem_stats_t      mem_st_comb __attribute__((aligned(4)));
static u32              mem_next_id = 1u;
static u32              mem_free_now, mem_free_win_min;
static u32              mem_ga_ref_prev, mem_ga_deg_prev;
static u8               mem_swept, mem_frame_chunk = 0xFFu, mem_press_latch, mem_frame_live, mem_tick;

#ifdef TELEM
uint32_t mem_inj_mode;
uint32_t mem_drill_req;
uint32_t mem_drill_res[8] __attribute__((aligned(4)));
static void mem_drill_run(void);
#endif

static inline u32 mem_up(u32 v, u32 a) { return (v + (a - 1u)) & ~(a - 1u); }
static inline u32 mem_chunk_limit(u8 c) { return mem_ch[c].base + mem_ch[c].frame_top; }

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

static u32 mem_krnl_query(u32 *tot_pg, u32 *avail_pg)
{
    u32 mm[9], i;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = 36u;
    if (((s32 (GC_STD *)(u32 *))kx_export(181u))(mm) < 0 || !mm[1]) return 0;
    *tot_pg = mm[1]; *avail_pg = mm[2];
    return 1u;
}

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
    if (zone == (u8)MEM_ZONE_GENERAL &&
        (mem_frame_chunk >= MEM_MAX_CHUNKS || size > mem_ch[mem_frame_chunk].size))
        mem_frame_chunk = (u8)c;
    mem_sync_free();
    return (int)c;
}

static void mem_chunk_trim_idle(u32 need_pg)
{
    u32 c, s, freed_pg = 0;
    for (c = MEM_MAX_CHUNKS; c-- && freed_pg < need_pg; ) {
        u32 busy = 0;
        if (!mem_ch[c].in_use || (c == mem_frame_chunk && mem_frame_live)) continue;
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
    }
    if (freed_pg) mem_sync_free();
}

void mem_arena_sweep(void)
{
    u32 tot_pg, avail_pg, rsv_pg, budget, low_cap, low_got = 0, gen_got = 0, sz;
    mem_swept = 1u;
    if (!mem_krnl_query(&tot_pg, &avail_pg)) return;
    rsv_pg = tot_pg > 20480u ? MEM_KRNL_RSV_128_PG : MEM_KRNL_RSV_64_PG;
#if defined(TELEM) || defined(PLAYTEST)
    {   /* Leave remaining DV_CAP headroom untouched for dv_* dev/playtest buffers. */
        u32 dv_used = dv_mem + dv_img;
        u32 dv_rem = dv_used < (u32)DV_CAP ? ((u32)DV_CAP - dv_used + 0xFFFu) >> 12 : 0u;
        rsv_pg += dv_rem;
    }
#endif
    if (avail_pg <= rsv_pg) return;
    budget = (avail_pg - rsv_pg) << 12;
    low_cap = budget >> 2;
    if (low_cap > MEM_LOW_DMA_CAP) low_cap = MEM_LOW_DMA_CAP;
    for (sz = MEM_MAX_CHUNK; sz >= MEM_MIN_CHUNK && budget >= MEM_MIN_CHUNK; sz >>= 1) {
        while (budget >= sz) {
            /* Guarantee GENERAL gets the first chunk (+ mem_frame_chunk) before LOW_DMA. */
            u32 want_low = (gen_got > 0u && low_got + sz <= low_cap) ? 1u : 0u;
            u32 va = want_low ? MEM_KALLOC(sz, 0u, MEM_LOW_MAX, 0x1000u, MEM_PROT_WC) : 0u;
            u8 zone = (u8)MEM_ZONE_LOW_DMA;
            if (!va) {
                va = MEM_KALLOC(sz, MEM_GEN_LO, MEM_GEN_HI, 0x1000u, MEM_PROT_CACHED);
                zone = (u8)MEM_ZONE_GENERAL;
            }
            if (!va) break;
            if (mem_chunk_add(va, sz, zone) < 0) { MEM_KFREE(va); return; }
            if (zone == (u8)MEM_ZONE_LOW_DMA) low_got += sz; else gen_got += sz;
            budget -= sz;
        }
    }
}

static u32 mem_span_alloc(u8 zone, u32 bytes, u32 align, u8 *out_chunk)
{
    u32 i, best_sz = 0xFFFFFFFFu;
    int best = -1;
    if (align < MEM_DEF_ALIGN) align = MEM_DEF_ALIGN;
    for (i = 0; i < MEM_MAX_SPANS; i++) {
        u32 b, e, lim, ab;
        if (!mem_sp[i].size || mem_sp[i].used || mem_ch[mem_sp[i].chunk].zone != zone) continue;
        b = mem_sp[i].base; e = b + mem_sp[i].size; lim = mem_chunk_limit(mem_sp[i].chunk);
        if (e > lim) e = lim;
        ab = mem_up(b, align);
        if (ab >= e || e - ab < bytes) continue;
        if (mem_sp[i].size < best_sz) { best_sz = mem_sp[i].size; best = (int)i; }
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
    return 1;
}

uint32_t mem_acquire(const mem_contract_t *c, mem_handle_t *out)
{
    u32 i, want, got = 0, va = 0, al;
    u8 chunk = 0xFFu, st = (u8)MEM_ST_REFUSED;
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
    for (i = 0; i < MEM_MAX_SLOTS && mem_sl[i].id; i++) {}
    if (i >= MEM_MAX_SLOTS) return mem_fail(out, (u8)MEM_ST_REFUSED);
    if (c->profile == (u8)MEM_PROFILE_ARENA) {
        va = mem_frame_bump(want, al, &chunk);
        if (va) { got = want; mem_frame_live = 1u; }
    } else {
        u32 try_b = want;
        for (;;) {
            va = mem_span_alloc(c->zone, try_b, al, &chunk);
            if (va) { got = try_b; break; }
            if (c->profile == (u8)MEM_PROFILE_FIXED || c->req.oom_policy == (u8)MEM_OOM_REFUSE || try_b <= c->req.min_bytes)
                break;
            if (c->profile == (u8)MEM_PROFILE_STEPPED && c->step_bytes)
                try_b = try_b > c->req.min_bytes + c->step_bytes ? try_b - c->step_bytes : c->req.min_bytes;
            else
                try_b = try_b - ((try_b - c->req.min_bytes + 1u) >> 1);
            try_b = mem_clamp_step(try_b, c->req.min_bytes, c->req.max_bytes, c->step_bytes, c->profile, al);
        }
    }
    if (!va)
        return mem_fail(out, c->req.oom_policy == (u8)MEM_OOM_BLOCK ? (u8)MEM_ST_BLOCKED : (u8)MEM_ST_REFUSED);
    st = got < c->req.target_bytes ? (u8)MEM_ST_DEGRADED : (u8)MEM_ST_GRANTED;
    if (st == (u8)MEM_ST_DEGRADED) { mem_st_own.degraded_count++; mem_press_latch = MEM_PRESS_FRAMES; }
    if (!++mem_next_id) mem_next_id = 1u;
    mem_sl[i].id = mem_next_id;
    mem_sl[i].base = va; mem_sl[i].size = got;
    mem_sl[i].min_b = c->req.min_bytes;
    mem_sl[i].max_b = c->req.max_bytes; mem_sl[i].step_b = c->step_bytes;
    mem_sl[i].profile = c->profile; mem_sl[i].chunk = chunk;
    mem_charge(got, 1u);
    out->id = mem_sl[i].id; out->base_addr = va; out->granted_bytes = got;
    out->peak_bytes = got; out->status = st; out->lifetime = c->req.lifetime;
    return (uint32_t)st;
}

uint32_t mem_resize(mem_handle_t *h, uint32_t new_target_bytes)
{
    u32 i, want;
    struct mem_slot *sl;
    struct mem_span *sp, *nb;
    if (!h || !h->id) return (uint32_t)MEM_ST_REFUSED;
    for (i = 0; i < MEM_MAX_SLOTS && mem_sl[i].id != h->id; i++) {}
    if (i >= MEM_MAX_SLOTS) return mem_fail(0, (u8)MEM_ST_REFUSED);
    sl = &mem_sl[i];
    if (sl->profile == (u8)MEM_PROFILE_FIXED || sl->profile == (u8)MEM_PROFILE_ARENA ||
        new_target_bytes < sl->min_b || new_target_bytes > sl->max_b)
        return mem_fail(0, (u8)MEM_ST_REFUSED);
    want = mem_clamp_step(new_target_bytes, sl->min_b, sl->max_b, sl->step_b, sl->profile, MEM_DEF_ALIGN);
    if (want == sl->size) return (uint32_t)MEM_ST_GRANTED;
    sp = mem_span_find(sl->chunk, sl->base, 1u);
    if (!sp) return (uint32_t)MEM_ST_REFUSED;
    if (want < sl->size) {
        u32 cut = sl->size - want;
        nb = mem_span_free_slot();
        if (!nb) return (uint32_t)MEM_ST_DEGRADED;
        nb->base = sl->base + want; nb->size = cut; nb->chunk = sl->chunk; nb->used = 0;
        sp->size = want;
        mem_span_coalesce(sl->chunk);
        sl->size = want;
        mem_charge(cut, 0u);
    } else {
        u32 add = want - sl->size, end = sl->base + sl->size;
        nb = mem_span_find(sl->chunk, end, 0u);
        if (!nb || nb->size < add || end + add > mem_chunk_limit(sl->chunk))
            return mem_fail(0, (u8)MEM_ST_REFUSED);
        sp->size += add; nb->base += add; nb->size -= add;
        sl->size = want;
        mem_charge(add, 1u);
        if (want > h->peak_bytes) h->peak_bytes = want;
    }
    h->granted_bytes = want; h->status = (u8)MEM_ST_GRANTED;
    return (uint32_t)MEM_ST_GRANTED;
}

void mem_release(mem_handle_t *h)
{
    u32 i;
    if (!h || !h->id) return;
    for (i = 0; i < MEM_MAX_SLOTS; i++) {
        if (mem_sl[i].id != h->id) continue;
        if (mem_sl[i].profile != (u8)MEM_PROFILE_ARENA) {
            struct mem_span *sp = mem_span_find(mem_sl[i].chunk, mem_sl[i].base, 1u);
            if (sp) { sp->used = 0; mem_span_coalesce(mem_sl[i].chunk); }
        }
        mem_charge(mem_sl[i].size, 0u);
        memset(&mem_sl[i], 0, sizeof mem_sl[i]);
        break;
    }
    memset(h, 0, sizeof *h);
}

void mem_frame_tick(void)
{
    u32 i, tot_pg, avail_pg;
    if (!mem_swept) mem_arena_sweep();
    if (mem_frame_live && mem_frame_chunk < MEM_MAX_CHUNKS && mem_ch[mem_frame_chunk].in_use) {
        for (i = 0; i < MEM_MAX_SLOTS; i++) {
            if (mem_sl[i].id && mem_sl[i].profile == (u8)MEM_PROFILE_ARENA) {
                mem_charge(mem_sl[i].size, 0u);
                memset(&mem_sl[i], 0, sizeof mem_sl[i]);
            }
        }
        mem_ch[mem_frame_chunk].frame_top = mem_ch[mem_frame_chunk].size;
        mem_frame_live = 0;
        mem_sync_free();
    }
    if (mem_press_latch) mem_press_latch--;
    if ((++mem_tick & 31u) == 0u && mem_krnl_query(&tot_pg, &avail_pg) && avail_pg < MEM_TRIM_FLOOR_PG)
        mem_chunk_trim_idle(MEM_TRIM_FLOOR_PG - avail_pg);
#ifdef TELEM
    if (mem_drill_req) { mem_drill_req = 0; mem_drill_run(); }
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

uint32_t mem_arena_free_min_bytes(void)
{
    u32 cur = __atomic_load_n(&mem_free_now, __ATOMIC_RELAXED);
    u32 prev = __atomic_exchange_n(&mem_free_win_min, cur, __ATOMIC_RELAXED);
    return prev < cur ? prev : cur;
}

#ifdef TELEM
/* Zero-leak on-console self-test of every profile, resize path, and fault injection (--cov-branch). */
static void mem_drill_run(void)
{
    u32 used0 = mem_st_own.used_bytes, ok = 0, bad = 0, last = 0, i, chunks = 0, low_cap = 0;
    mem_handle_t hf, hs, hc, ha, hl, hbad;
    mem_contract_t c;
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
    /* Release all & reset frame bump */
    mem_release(&hf); mem_release(&hs); mem_release(&hc); mem_release(&ha); mem_release(&hl);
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
#endif

#pragma GCC pop_options
