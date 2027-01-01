/* occ_pbj.c - push-buffer index cache (JUMP replay).
 * Part of the C module: #included by src/occ.c (one translation unit; the shared types, globals and
 * helpers are declared there and in the files included before this one). */
#include "helpers.h"
/* PUSH-BUFFER INDEX CACHE ("work on the draw call work"; HW b30: DrawIndexedVertices' copy of every
 * index into the push buffer = 4.3% of all CPU work, 159K indices / 311 KB a frame, 3/4 of them object model parts
 * whose index data is static tag data). The first draw of a (pointer, count) in the tag data records its index stream
 * - the same NV2A packets D3D writes (ARRAY_ELEMENT16 0x1800 runs of <= 0x1FF dwords, an odd last index as
 * ARRAY_ELEMENT32 0x1808) + a JUMP back - into a write-combined contiguous pool below 64 MB (the push-buffer DMA object
 * limit; 81 MB pool = instant hard lock); later draws emit BEGIN / JUMP copy / END (asm div_hook) instead of
 * copying.
 * Why JUMP, not CALL / RETURN: the NV2A's RETURN does not clear the subroutine-active state (HW mode 3: the
 * 2nd CALL stalls the pusher; Cxbx-Reloaded XbPushBuffer.cpp: "the RET command is broken at the hw level"; XDK docs,
 * Push-Buffer Resources: "The GPU has no CALL or GOSUB command, only JUMP"; their headline use case is exactly this:
 * "rendering large static index lists" without the CPU index copy, XGCompileDrawIndexedVertices). The XDK's
 * own replay (RunPushBuffer; its GPU half is in Halo's D3D: software methods 0x308 / 0x30C in the PGRAPH handler
 * 0x18A430 -> 0x18A3B0) is JUMP based: at GPU time it patches the recorded buffer's end JUMP to the return point and
 * parks that return point in NV_PFIFO_CACHE1_DMA_SUBROUTINE 0x324C (state bit clear) for D3D's GET bookkeeping.
 * Here, without interrupts: each use patches its copy's end JUMP to its own return point, and a copy is only reused
 * once the GPU has fetched past the previous use's return point (GET, mapped to a linear push-buffer position with
 * D3D's lap lengths). Up to PBJ_K copies per stream (meshes drawn several times a frame / the GPU a frame behind);
 * all busy = stock draw. D3D's 4 'GET outside the ring' readers (0x18804A / 0x18807B / 0x18847F / 0x188539) call
 * pbj_gpos: GPU inside a copy = that use's JUMP word in the ring (exact, like the XDK's 0x324C bookkeeping).
 * Entries check the first dword and the last index each use (data changed -> recorded again) and are dropped at every
 * map load (pbc_mapgen). pbc_on: 0 = stock, 2 = record + look up only (every draw stock: CPU side), 4 = replay,
 * 5 = staged GPU test: each draw first JUMPs to an empty copy (just the end JUMP back), then draws stock.
 * HW -72 (b30 paused, slow 187, A/B x4): mode 5 + 4 stable, screenshots identical, a10 map change fine;
 * ~240 replays / 117K indices a frame not copied; draw path CPU 0.86 -> 0.49 ms/frame, +2.5..3% fps. Default ON, K 8.
 * Modes 1 / 3 are reserved; replay uses JUMP, never CALL. */
OCC_HOT_BEGIN                              /* #1206 Slice D: the push-buffer cache is hit by every DrawIndexedVertices (~500 a frame): -O2 */
#define PBC_N     1024u                   /* #1206 HW-sized (22k-frame b30 peak: 225 -> 22% hash load, 4.5x headroom, 32 KB) */
#define PBJ_K     8u                      /* copies per stream (pbj_k = the limit in use) */
#define PBJ_C     2048u                   /* #1206 HW-sized (22k-frame b30 peak: 607 -> 3.4x headroom, 32 KB; meta 192->64 KB) */
/* #1206 Slice D: both records are powers of two (lossless packing, same entry counts): pbc_e 40 -> 32 B (the dead dw is a local of pbj_pick, n / last u16,
 * nc u8), pbj_cp 20 -> 16 B (used == rva != 0): the binary search in pbj_gpos_at shifts instead of imul 20. */
struct pbc_e { const u16 *p; u32 first; u16 n, last; u16 c[PBJ_K]; u8 nc; };
struct pbj_cp { u32 va, end, rva, rlin; };   /* pool range [va, end), last use: return point (ring VA, 0 = never used), linear */
typedef char pbc_e_size_check[(sizeof(struct pbc_e) == 32 && sizeof(struct pbj_cp) == 16) ? 1 : -1];
static struct pbc_e *pbc_t;
static struct pbj_cp *pbj_c;
static mem_handle_t pbj_h_pool, pbj_h_meta;
static u8 pbj_alloc_failed, pbj_shrink_pend, pbj_stall_logged;
u32 pbc_on = 4u, pbc_pool, pbc_pool_sz, pbc_used, pbc_mapgen, pbc_gen_seen;
/* Static tag cache: XPhysicalAlloc(0x1600000, phys 0x3A6000) at 0x32E5C;
 * the base is stored at [0x2E2D18]. Size is constant; no global holds the end.
 * Bound the static-data window to that allocation: memory beyond it can hold
 * kernel-allocated dynamic index streams and must not be cached as static. */
u32 pbc_lo = 0x803A6000u, pbc_hi = 0x803A6000u + 0x1600000u;   /* 0x819A6000 (instances array 0x803A6024 on HW) */
u32 pbc_hits, pbc_miss, pbc_rerec, pbc_full, pbc_saved;   /* counters (indices not copied) */
#ifdef TELEM
u32 pbc_min = 24u;                         /* fewer indices: stock (XDK: the JUMP pair has 'significant GPU overhead' - HW A/B) */
#else
#define pbc_min 24u                        /* #1280 (#136 S2): baked compile-time constant in release/playtest */
#endif
u32 pbj_k = 8u, pbj_nc, pbj_cur, pbj_busy, pbj_gin, pbj_gout, pbj_wraps;
#ifdef TELEM
u32 pbj_t5[8], pbj_t5n;                    /* the staged empty-copy test (pbc_on 5, dev builds only) */
#endif
u32 pbj_wlast, pbj_lap, pbj_lapprev, pbj_plast, pbj_wrap_gap;   /* linear push-buffer positions: lap start (current / previous) & early-wrap gap */
#ifndef PBJ_DEV
#define PBJ_DEV   (*(u32 *volatile *)0x192390u)
#endif
#ifndef PBJ_MMIO_GET
#define PBJ_MMIO_GET(dev) (*(volatile u32 *)((dev)[0x2304u / 4u] + 0x44u))
#endif
#ifndef PBJ_MMIO_SUB
#define PBJ_MMIO_SUB(dev) (*(volatile u32 *)((dev)[0x404u / 4u] + 0x324Cu))
#endif
/* linear position of a ring VA the CPU has written (this lap or the last one): shared by cv0.c and occ_hyb.c's slots */
static inline u32 pbj_lin(const u32 *dev, u32 va) { return va <= dev[0] ? pbj_lap + (va - dev[4]) : pbj_lapprev + (va - dev[4]); }
#ifndef PBJ_GR
#define PBJ_GR    __attribute__((target("general-regs-only")))   /* integer only: div_hook / pbj_getfix call these without saving x87 / MMX / SSE */
#endif
/* PBJ_GPOS_BEGIN (tools/hosttest/pbj_gpos_test.go compiles this block as is) */
PBJ_GR static void pbj_track(const u32 *dev)
{
    u32 w = dev[0];
    if (w < pbj_wlast) {
        u32 r = dev[0x3E8u / 4u], used = pbj_wlast - dev[4];
        pbj_wraps++; pbj_lapprev = pbj_lap;
        pbj_lap += r ? r : used;
        pbj_wrap_gap = (r && used < r) ? (r - used) : 0u;
    }
    pbj_wlast = w;
}
/* linear position of a ring VA the GPU has reached (it is at most one lap behind the CPU's write pointer); monotonic.
 * #1323 (#1206): if CPU wrapped dev[0] past a lagging GPU GET still on pbj_lapprev (1080i >1-frame lag),
 * lp = pbj_lapprev + off is already >= pbj_plast; FIFO invariant (PUT_lin - GET_lin < ring) proves g cannot be on pbj_lap. */
PBJ_GR static void pbj_seen(const u32 *dev, u32 g)
{
    u32 off = g - dev[4];
    u32 put_lin = pbj_lap + (dev[0] - dev[4]);
    u32 lp = pbj_lapprev + off;
    u32 l = (g <= dev[0] && (s32)(lp - pbj_plast) < 0) ? (pbj_lap + off) : lp;
    if ((s32)(l - put_lin) > 0) l = put_lin;
    if ((s32)(l - pbj_plast) > 0) pbj_plast = l;
}
/* the GPU's push-buffer read position (ring VA) for a GET value (| 0x80000000) - D3D's 'GET outside the ring' readers
 * come here with the GET they just read (asm pbj_getfix; HW a 2nd MMIO GET read here = 2% of all CPU work) */
#ifdef OCC_HYB
PBJ_GR u32 hs_gmap(u32 g);                /* (gpu_preempt.c): GET inside a push-buffer slot body -> the slot word */
PBJ_GR u32 hs_gmap_lin(u32 g, u32 *rlin); /* (gpu_preempt.c): same + exact linear pos (avoids lap-guess jump) */
#endif
PBJ_GR u32 pbj_gpos_at(u32 g)
{
    const u32 *dev = PBJ_DEV;
    u32 lo, hi, r;
#ifdef OCC_HYB
    u32 rlin;
#endif
    pbj_track(dev);                                      /* #1205/#1171: always sync wrap state before mapping GET */
    if (g >= dev[4] && g < dev[5]) r = g;
#ifdef OCC_HYB
    else if ((r = hs_gmap_lin(g, &rlin)) != 0) {
        if ((s32)(rlin - pbj_plast) > 0) pbj_plast = rlin;
        return r;
    }
#endif
    else if (pbj_c && pbj_nc && g >= pbj_c[0].va && g < pbj_c[pbj_nc - 1u].end) {
        lo = 0; hi = pbj_nc;                            /* copies are allocated in address order */
        while (hi - lo > 1u) { u32 m = (lo + hi) >> 1; if (pbj_c[m].va <= g) lo = m; else hi = m; }
        if (!(g < pbj_c[lo].end && pbj_c[lo].rva)) goto stock;
        pbj_gin++; r = pbj_c[lo].rva - 4u;              /* its use's JUMP word */
        if ((s32)((pbj_c[lo].rlin - 4u) - pbj_plast) > 0) pbj_plast = pbj_c[lo].rlin - 4u;
        return r;
    } else {
stock:  pbj_gout++;
        return (PBJ_MMIO_SUB(dev) & ~1u) | 0x80000000u;
    }
    pbj_seen(dev, r);                                    /* monotonic linear progress for copy & preemption reuse */
    return r;
}
/* #1171/#1205: preemption-safe GET reader — rejects inactive (bit 0 == 0) stale 0x324C DMA_SUBROUTINE */
PBJ_GR u32 pbj_gpos_checked(void)
{
    const u32 *dev = PBJ_DEV;
    u32 raw = PBJ_MMIO_GET(dev) | 0x80000000u;
    u32 gout0 = pbj_gout, r = pbj_gpos_at(raw);
    if (pbj_gout != gout0) {
        if (!(PBJ_MMIO_SUB(dev) & 1u)) return 0u;
        if (r >= dev[4] && r < dev[5]) pbj_seen(dev, r);
    }
    return r;
}
PBJ_GR u32 pbj_gpos(void) { return pbj_gpos_at(PBJ_MMIO_GET(PBJ_DEV) | 0x80000000u); }
/* PBJ_GPOS_END */
/* the GPU's linear position: an MMIO GET read (~1 us) at most every pbj_tint TSC cycles, else the last known one */
u32 pbj_tint = 700000u, pbj_tlast, pbj_reads;
PBJ_GR static u32 pbj_glin(const u32 *dev)
{
    u32 t = rdtsc32();
    if (t - pbj_tlast >= pbj_tint) { pbj_tlast = t; pbj_reads++; pbj_gpos(); }
    return pbj_plast;
}
/* PBJ_FREE_BEGIN (tools/hosttest/pbj_gpos_test.go compiles this block as is) */
PBJ_GR static u32 pbj_free(const u32 *dev, u32 ci)
{
    struct pbj_cp *c = &pbj_c[ci];
    if (!c->rva || (s32)(pbj_plast - c->rlin) >= 16) return 1;
    return (s32)(pbj_glin(dev) - c->rlin) >= 16;
}
PBJ_GR static inline u32 pbj_commit_rlin(const u32 *dev, u32 rva)
{
    return (rva <= dev[0] || (rva - dev[0]) <= 64u) ? (pbj_lap + (rva - dev[4])) : (pbj_lapprev + (rva - dev[4]));
}
/* PBJ_FREE_END */
u32 pbj_flush_req, pbj_flush_lin, pbj_flushes;
PBJ_GR void pbj_gen_flush(void);
PBJ_GR static u32 pbj_new(u32 dw)
{
    struct pbj_cp *c;
    if (pbj_nc >= PBJ_C || pbc_used + dw * 4u > pbc_pool_sz) {
        pbc_full++;
        /* #1206 Slice 3: trigger GPU-fence-safe ring reset instead of permanent saturation
         * while keeping pbj_c[0..pbj_nc-1] strictly ascending for pbj_gpos_at() binary search. */
        if (!pbj_flush_req) pbj_gen_flush();
        return 0xFFFFu;
    }
    c = &pbj_c[pbj_nc]; c->va = pbc_pool + pbc_used; c->end = c->va + dw * 4u; c->rva = 0;
    pbc_used += dw * 4u;
    return pbj_nc++;
}
/* state-generation flush (gpu_own.c gown_bump: a surface / AA / resolution change). From the request on, every draw
 * goes stock until the GPU has passed the Put of the request (no copy can still be in use), then the pool and the table are
 * reset: recorded push content is never replayed across a surface / mode change. */
PBJ_GR u32 gown_pbj_race(u32 va, u32 end);
#ifdef TELEM
PBJ_GR void gown_flush_frame(void);
#else
static inline void gown_flush_frame(void) {}
#endif
PBJ_GR void pbj_gen_flush(void)
{
    const u32 *dev = PBJ_DEV;
    if (!pbj_c) return;
    pbj_track(dev);
    pbj_flush_lin = pbj_lap + (dev[0] - dev[4]); pbj_flush_req = 1;
}
PBJ_GR __attribute__((unused)) static void pbj_mem_release(void)
{
    gown_flush_frame();
    mem_release(&pbj_h_pool);
    mem_release(&pbj_h_meta);
    pbc_pool = 0; pbc_pool_sz = 0; pbc_t = 0; pbj_c = 0; pbj_alloc_failed = 0; pbj_shrink_pend = 0;
}
MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 512u << 10, 1024u << 10, 1536u << 10, 0u, MEM_FLAG_FENCE_DEFER, 0u, PQ_CULL_PBJ_MISS, MM_FEAT_CULLER);

static void pbj_pool_rebind(void *base, uint32_t granted, void *ctx)
{
    (void)ctx;
    if (!base || !granted) {
        gown_flush_frame();
        pbc_pool = 0; pbc_pool_sz = 0; pbc_t = 0; pbj_c = 0; pbj_alloc_failed = 0; pbj_shrink_pend = 0;
        if (pbj_h_meta.id) mem_release(&pbj_h_meta);
        return;
    }
    pbc_pool = (u32)(uintptr_t)base;
    if (granted >= pbc_pool_sz) pbc_pool_sz = granted; /* in-place LOW_DMA grow: zero GPU race */
}
/* #1206 Slice D: polled once a frame from occ_mem_prep; deferred NV2A fence-retire shrink stays gated by pbj_gen_flush + mem_ack_shrink */
static void pbj_shrink_poll(void)
{
    if (pbj_h_pool.id && pbj_c && !pbj_shrink_pend && mem_pending_shrink(&pbj_h_pool)) {
        pbj_shrink_pend = 1u;
        if (!pbj_flush_req) pbj_gen_flush();
    }
}
PBJ_GR static int pbj_init(void)
{
    u32 i;
    if (!pbc_pool || !pbc_t || !pbj_c) {
        if (pbj_alloc_failed) return 0;
        if (!pbc_pool) {
            static const mem_client_desc_t d = {
                .contract = {
                    .req = { 0xC108u, 4096u, 512u << 10, 1024u << 10, 1536u << 10, MEM_FLAG_FENCE_DEFER, (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_GPU_CONTIG, (u8)MEM_OOM_DEGRADE, 0 },
                    .step_bytes = 0u, .profile = (u8)MEM_PROFILE_CONTINUOUS, .zone = (u8)MEM_ZONE_LOW_DMA, .reserved = 0
                },
                .fixed_hdr_bytes = 0u, .elem_bytes = 1u, .grow_quantum = 128u << 10, .disk_max_bytes = 0u,
                .on_rebind = pbj_pool_rebind, .ctx = 0, .client_id = 0xC108u,
                .pf_stage = PQ_CULL_PBJ_MISS, .domain = MEM_DOM_DMA_STREAM, .parent_feat = (u8)MM_FEAT_CULLER, .reserved = { 0, 0, 0 }
            };
            if (mem_bind_client(&pbj_h_pool, &d) > (u32)MEM_ST_DEGRADED || !pbc_pool) {
                pbj_alloc_failed = 1u; return 0;
            }
        }
        if (!pbc_t || !pbj_c) {
            u32 sz_t = PBC_N * (u32)sizeof(struct pbc_e), sz_c = PBJ_C * (u32)sizeof(struct pbj_cp);
            u32 sz = (sz_t + sz_c + 63u) & ~63u;
            mem_contract_t c = {
                .req = { 0xC10Au, 64u, sz, sz, sz, 0u, (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_REFUSE, 0 },
                .step_bytes = 0u, .profile = (u8)MEM_PROFILE_FIXED, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
            };
            if (mem_acquire(&c, &pbj_h_meta) != (u32)MEM_ST_GRANTED || !pbj_h_meta.base_addr) {
                pbj_alloc_failed = 1u; pbc_on = 0; return 0;
            }
            pbc_t = (struct pbc_e *)(uintptr_t)pbj_h_meta.base_addr;
            pbj_c = (struct pbj_cp *)(uintptr_t)(pbj_h_meta.base_addr + sz_t);
            pbc_gen_seen = pbc_mapgen + 1u;
        }
    }
    if (pbj_h_pool.id && pbj_h_pool.granted_bytes > pbc_pool_sz) {
        pbc_pool_sz = pbj_h_pool.granted_bytes;            /* LOW_DMA in-place tail growth: immediate, zero race */
    }
    if (pbc_gen_seen != pbc_mapgen) {                  /* new map: tag data replaced */
        for (i = 0; i < PBC_N; i++) pbc_t[i].p = 0;
        pbc_used = 0; pbj_nc = 0; pbc_gen_seen = pbc_mapgen;
#ifdef TELEM
        pbj_t5n = 0;
#endif
    }
    if (pbj_flush_req) {
        if ((s32)(pbj_glin(PBJ_DEV) - pbj_flush_lin) < 0) {          /* the GPU may still run a copy: draw stock */
            if (!pbj_stall_logged) {
                pf_pass_stall_t st = { 0xC108u, 0xC107u, 0u, 0u, 1u, (u8)PF_WAIT_GPU_FENCE, (u8)PF_STALL_GPU, 0u };
                pf_stall_record(&st);
                pbj_stall_logged = 1u;
            }
            return 0;
        }
        for (i = 0; i < PBC_N; i++) pbc_t[i].p = 0;
        pbc_used = 0; pbj_nc = 0; pbj_flush_req = 0; pbj_stall_logged = 0; pbj_flushes++;
#ifdef TELEM
        pbj_t5n = 0;
#endif
        if (pbj_shrink_pend) {
            gown_flush_frame();
            if (mem_ack_shrink(&pbj_h_pool, (u16)MEM_REPORT_NONE) == (u32)MEM_ST_DEGRADED)
                pbc_pool_sz = pbj_h_pool.granted_bytes;
            pbj_shrink_pend = 0;
        }
    }
    return 1;
}
/* (b): what a recorded copy may hold. A copy is ONLY index data: ARRAY_ELEMENT16 0x1800 (non-incrementing, 1..0x1FF
 * dwords), at most one ARRAY_ELEMENT32 0x1808 (1 dword, the odd last index), then the end JUMP; no surface / RT / report / clear /
 * state method, no BEGIN / END (div_hook writes those in the ring). Checked at record time, every flavour (one header per 511
 * index pairs: ~125 streams per map): anything else is refused (the copy is dropped, the draw goes stock), pbj_segbad counts.
 * 1 = the copy [va, end) is pure index data with its end JUMP last. CHECK mode re-checks every replayed copy (gpu_own.c). */
u32 pbj_segbad;
#ifdef TELEM
PBJ_GR u32 pbj_seg_ok(const u32 *w, const u32 *end)
{
    u32 h, n, a32 = 0;
    while (w < end - 1) {
        h = *w;
        if ((h & 0xE003FFFFu) == 0x40001800u && (n = h >> 18 & 0x7FFu) && n <= 0x1FFu && !a32) { w += 1u + n; continue; }
        if (h == 0x00041808u && !a32) { a32 = 1; w += 2; continue; }
        return 0;
    }
    return w == end - 1 && ((*w & 3u) == 1u || *w == 0x00020000u);
}
#endif
/* (c): coverage (every flavour, cumulative; telem keeps the last frame's deltas, gown_frame): DrawIndexedVertices calls
 * that reached the cache, those served by a replay (BEGIN / JUMP / END = 5 ring dwords, the indices fetched from the pool) and
 * the index counts of each; fresh = total - replay (the stock copy: ~count / 2 + count / 1022 + 1 ring dwords written by the CPU). */
u32 pbj_cov[4];                           /* draws, replayed draws, indices, replayed indices */
/* -> JUMP word to a free copy of this draw's index stream (pbj_cur = the copy), 0 = draw stock */
PBJ_GR u32 pbj_pick(u32 count, const u16 *idx)
{
    u32 h, k, i, ci, pairs, pk, dw, *w;
    const u32 *src, *dev = PBJ_DEV;
    struct pbc_e *e = 0;
    pbj_cov[0]++; pbj_cov[2] += count;
    if (!pbc_on) return 0;
#ifdef TELEM
    if (pbc_on == 5u) {                                /* staged test: an empty copy = just the end JUMP */
        if (!pbj_init() || !pbc_pool) return 0;
        pbj_track(dev);
        for (k = 0; k < 8u; k++) {
            if (!pbj_t5n) { for (i = 0; i < 8u; i++) pbj_t5[i] = pbj_new(1); pbj_t5n = 8; }
            ci = pbj_t5[k];
            if (ci != 0xFFFFu && pbj_free(dev, ci)) { pbj_cur = ci; pbc_hits++; return (pbj_c[ci].va & 0x0FFFFFFFu) | 1u; }
        }
        pbj_busy++; return 0;
    }
#endif
    /* #1206 Slice D: the cheap rejects first - a dynamic or short draw never needs the pool state (pbj_init / pbj_track) */
    if (count < pbc_min || count > 0xFFFFu || (u32)idx < pbc_lo || (u32)idx >= pbc_hi || ((u32)idx & 1u)) return 0;
    if (!pbj_init() || !pbc_pool) return 0;
    pbj_track(dev);
    h = (((u32)idx >> 1) * 2654435761u ^ count * 40503u) & (PBC_N - 1u);
    for (k = 0; k < 8u; k++) {
        struct pbc_e *c = &pbc_t[(h + k) & (PBC_N - 1u)];
        if (c->p == idx && c->n == count) {
            if (c->first == *(const u32 *)idx && c->last == idx[count - 1u]) { e = c; break; }
            pbc_rerec++; c->nc = 0; e = c; break;     /* content changed: record again (new pool space) */
        }
        if (!c->p && !e) e = c;
    }
    if (!e) return 0;                                 /* probe chain full: stock copy */
    if (e->p != idx || e->n != count) { e->p = idx; e->n = (u16)count; e->nc = 0; }
    for (i = 0; i < e->nc; i++)
        if (pbj_free(dev, e->c[i]) && !gown_pbj_race(pbj_c[e->c[i]].va, pbj_c[e->c[i]].end)) {
            pbc_hits++; pbc_saved += count;
            if (pbc_on != 4u) return 0;
            pbj_cov[1]++; pbj_cov[3] += count;
            pbj_cur = e->c[i]; return (pbj_c[pbj_cur].va & 0x0FFFFFFFu) | 1u;
        }
    if (e->nc >= pbj_k || e->nc >= PBJ_K) { pbj_busy++; return 0; }
    pairs = count >> 1; pk = (pairs + 0x1FEu) / 0x1FFu;
    dw = pairs + pk + ((count & 1u) ? 2u : 0u) + 1u;
    ci = pbj_new(dw);
    if (ci == 0xFFFFu) return 0;
    { u32 mt0 = PF_T0(CULL_PBJ_MISS);
    w = (u32 *)pbj_c[ci].va; src = (const u32 *)idx;
    while (pairs) {
        u32 n = pairs > 0x1FFu ? 0x1FFu : pairs;
        *w++ = (n << 18) | 0x40001800u;
        for (i = 0; i < n; i++) *w++ = *src++;
        pairs -= n;
    }
    if (count & 1u) { *w++ = 0x41808u; *w++ = idx[count - 1u]; }
    *w = 0x00020000u;                                 /* end JUMP: patched by every use (pbj_commit) */
    PF_T1(CULL_PBJ_MISS, mt0);
    if (w + 1 != (u32 *)pbj_c[ci].end
#ifdef TELEM
        || !pbj_seg_ok((const u32 *)pbj_c[ci].va, w + 1)   /* (b): refuse anything else (#1206 Slice D: the recording loop above emits only the three legal packet kinds; the uncached WC readback is a dev check) */
#endif
       ) {
        pbj_segbad++; pbj_nc--; pbc_used -= dw * 4u;                 /* (the last copy allocated: its pool space back) */
        return 0;
    }
    }
    e->first = *(const u32 *)idx; e->last = (u16)idx[count - 1u];
    e->c[e->nc++] = (u16)ci; pbc_miss++;
    if (pbc_on != 4u) return 0;                       /* (2: record + look up only, every draw stock) */
    pbj_cov[1]++; pbj_cov[3] += count;
    pbj_cur = ci; return (pbj_c[ci].va & 0x0FFFFFFFu) | 1u;
}
/* the draw's ring words are written: point the copy's end JUMP at the return point (before KickOff's sfence + PUT) */
PBJ_GR void pbj_commit(u32 rva)
{
    const u32 *dev = PBJ_DEV;
    struct pbj_cp *c = &pbj_c[pbj_cur];
    pbj_track(dev);
    *(volatile u32 *)(c->end - 4u) = (rva & 0x0FFFFFFFu) | 1u;
    __asm__ __volatile__("sfence" ::: "memory");        /* #1205: order WC return-JUMP write before PFIFO fetches copy */
    c->rva = rva;
    c->rlin = pbj_commit_rlin(dev, rva);
}
OCC_HOT_END

#ifdef TELEM
static void occ_hwm_tick(void)
{
    u32 i, n;
    if (occ_hwm_reset) {
        for (i = 0; i < 14u; i++) occ_hwm[i] = 0;
        occ_hwm_log = occ_hwm_log_drop = occ_hwm_cbuf = occ_hwm_pbc = occ_hwm_pbj_c = occ_hwm_pc = occ_hwm_dch = occ_hwm_rbc_ch = 0;
        occ_hwm_reset = 0;
    }
    if (occ_log_drop_f > occ_hwm_log_drop) occ_hwm_log_drop = occ_log_drop_f;
    occ_log_drop_f = 0;
    if (pbj_nc > occ_hwm_pbj_c) occ_hwm_pbj_c = pbj_nc;
    if (ch_used > occ_hwm_rbc_ch) occ_hwm_rbc_ch = ch_used;
    if (sc_used > occ_hwm[2]) occ_hwm[2] = sc_used;
    if (sv_used > occ_hwm[3]) occ_hwm[3] = sv_used;
    if (ch_used + tv_used > occ_hwm[5]) occ_hwm[5] = ch_used + tv_used;
    if (pbc_used > occ_hwm[8]) occ_hwm[8] = pbc_used;
    if ((occ_frame_no & 31u) == 0u) {
        for (i = 0; i < SC_N; i++) if (sc[i].datum && sc[i].nv > occ_hwm[4]) occ_hwm[4] = sc[i].nv;
        if (occ_rbc) {
            for (i = 0, n = 0; i < (1u << occ_rb_bits); i++) if (occ_rbc[i].vb) n++;
            if (n > occ_hwm[6]) occ_hwm[6] = n;
        }
        if (occ_pcache) {
            for (i = 0, n = 0; i < (1u << occ_pc_bits); i++) if (occ_pcache[i].part) n++;
            if (n > occ_hwm[7]) occ_hwm[7] = n;
            if (n > occ_hwm_pc) occ_hwm_pc = n;
        }
        if (pbc_t) {
            for (i = 0, n = 0; i < PBC_N; i++) if (pbc_t[i].p) n++;
            if (n > occ_hwm_pbc) occ_hwm_pbc = n;
        }
        if (dch_t) {
            for (i = 0, n = 0; i <= dch_mask; i++) if (DCH_ST(&dch_t[i])) n++;
            if (n > occ_hwm_dch) occ_hwm_dch = n;
        }
    }
}
#endif
