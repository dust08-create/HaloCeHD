/* flare.c - zero-stall batched NV2A lens flare visibility (#1213, module: fx).
 *
 * #included by src/occ.c after src/gpu_own.c (inside #pragma GCC optimize("Os")).
 * Replaces stock Halo CE's synchronous per-flare spin-wait (0x60460 -> 0x63460) and
 * per-flare CDevice_KickOff() spam (0x62240 -> 0x63C00 -> 0x181C30) with:
 *   1. 3-bank NV2A visibility report ring (3 x 340 = 1,020 <= 1,024 slots in 0x000..0x3FF),
 *      allocated lazily via L1 mem_acquire (flr_ring, FIXED 12 KB, MEM_LIFE_PERM, 0xF101).
 *   2. Non-blocking oldest-first FIFO drain in flr_update() (replaces 0x60460 @0x80225):
 *      checks gown_landed(bank.last_entry) once per pending bank; never spin-waits, never
 *      snaps *pb to 0 on late reads, and writes directly to each flare's persistent target
 *      byte *pb (zero queue-index bleed-through).
 *   3. Batched issue in flr_batch_begin() / flr_test_c() / flr_batch_end() (wrapping 0x60560
 *      inside GM_FLR and replacing 0x62240 @0x60683): optional conservative occ_zb / Hi-Z
 *      pre-cull skips GPU queries + sun_glow_draw for behind-wall flares (dynamic characters,
 *      vehicles, and player weapons still occlude flares pixel-accurately via the batched
 *      NV2A query against Halo's full-res GPU Z-buffer), EndVis emits GET_REPORT without
 *      KickOff, and flr_batch_end() executes one push_kick() per window.
 *
 * Pentium III safe (MMX + SSE1 only); flr_update / flr_batch_{begin,end} are no-sse,no-mmx.
 */
#ifndef H7_FLARE_HOSTTEST
#include "helpers.h"
#include "memory.h"
#pragma GCC push_options
#pragma GCC optimize("Os")
#define FLR_NOSSE              __attribute__((target("no-sse,no-mmx")))
#define FLR_QUEUE_BASE         ((const u8 *)0x2C76D0u)
#define FLR_QUEUE_N            (*(volatile s32 *)0x2E34E0u)
#define FLR_QUEUE_ENT(i)       (FLR_QUEUE_BASE + (u32)(i) * 0x28u)
#define FLR_ENTRY_PB_BY_IDX(i) flr_entry_pb(FLR_QUEUE_ENT(i))
#define FLR_BEG_VIS            ((void (GC_STD *)(void))0x181C00u)
#define FLR_END_VIS            ((void (GC_STD *)(u32))0x181C30u)
#define FLR_D3D_BEG            ((void (GC_STD *)(u32))0x1846C0u)
#define FLR_D3D_V4F            ((void (GC_STD *)(u32, float, float, float, float))0x184580u)
#define FLR_D3D_END            ((void (GC_STD *)(void))0x184700u)
typedef u32 flr_rep_t;
#define FLR_REP_PASSED(e)      (((volatile const u32 *)(uintptr_t)(e))[2])
#else
#define FLR_NOSSE
#endif

#define FLR_BANKS          3u
#define FLR_BANK_SLOTS     340u                     /* 3 * 340 = 1,020 <= 1,024 (Halo slots 0x000..0x3FF) */
#define FLR_QUEUE_MAX      1024u
#define MEM_OWN_FLR_RING   0xF101u
#define FLR_CONTRACT_BYTES (12u << 10)              /* 12,288 B exact (3 * 340 * 12 B = 12,240 B) */

enum { FLR_BK_FREE = 0u, FLR_BK_OPEN = 1u, FLR_BK_PENDING = 2u };

struct flr_rec {
    u8        *pb;                                  /* persistent Halo visibility byte target */
    flr_rep_t  entry;                               /* NV2A 16 B report entry VA, or 0 = Hi-Z occluded / off-screen */
    s32        expected;                            /* expected quad pixel area (>0 for GPU, 0 for occluded/off-screen) */
};
#ifndef H7_FLARE_HOSTTEST
_Static_assert(sizeof(struct flr_rec) == 12u, "flr_rec must be 12 bytes");
_Static_assert(FLR_BANKS * FLR_BANK_SLOTS * sizeof(struct flr_rec) <= FLR_CONTRACT_BYTES, "flr_ring exceeds 12 KB contract");
#endif

struct flr_bank {
    flr_rep_t last_entry;                           /* NV2A report VA of last GPU query in this bank (FIFO fence) */
    u16       count;                                /* total recorded entries (GPU + Hi-Z/off-screen) */
    u16       gpu_n;                                /* NV2A visibility slots consumed in this bank (0..FLR_BANK_SLOTS) */
    u8        state;                                /* FLR_BK_FREE / FLR_BK_OPEN / FLR_BK_PENDING */
    u8        stale;                                /* 1 = map changed while in flight: drain slots, do not write *pb */
    u16       rsv;
};

/* Runtime controls (all flavours default ON; TELEM A/B escape pokes) */
u32 flr_async_on = 1u;                              /* 0 = stock 0x60460 / 0x60560 / 0x62240 path (with ld_flare meter) */
u32 flr_hiz_on   = 1u;                              /* 1 = conservative occ_zb / Hi-Z pre-cull skips GPU quad + sun_glow */

/* Lightweight diagnostic counters (read via xbx peek) */
u32 flr_st_tested, flr_st_gpu, flr_st_hiz, flr_st_drained;
u32 flr_bank_busy, flr_overflow, flr_emit_fail, flr_map_flushes;

static struct flr_rec  *flr_ring;
static mem_handle_t     flr_h_ring;
static struct flr_bank  flr_bk[FLR_BANKS];
static u32              flr_rd;                     /* oldest pending bank index (0..FLR_BANKS-1) */
static u32              flr_wr;                     /* next free bank index == (flr_rd + flr_pending_n) % FLR_BANKS */
static u32              flr_pending_n;              /* number of FLR_BK_PENDING banks (0..FLR_BANKS) */
static s32              flr_open_bank = -1;         /* currently open frame bank (shared across split-screen windows), or -1 */
static u32              flr_batch_emitted;          /* GPU queries emitted in current 0x60560 window call */
static u32              flr_mapgen_seen = 0xFFFFFFFFu;

static const mem_contract_t flr_ring_contract = {
    .req = {
        .owner_id     = MEM_OWN_FLR_RING,
        .align        = 64u,
        .min_bytes    = FLR_CONTRACT_BYTES,
        .target_bytes = FLR_CONTRACT_BYTES,
        .max_bytes    = FLR_CONTRACT_BYTES,
        .flags        = MEM_PRIO_FIXED,
        .lifetime     = (u8)MEM_LIFE_PERM,
        .mem_class    = (u8)MEM_CLASS_CPU,
        .oom_policy   = (u8)MEM_OOM_REFUSE,
        .reserved     = 0u
    },
    .step_bytes = 0u,
    .profile    = (u8)MEM_PROFILE_FIXED,
    .zone       = (u8)MEM_ZONE_GENERAL,
    .reserved   = 0u
};

/* Exact Halo CE persistent target byte formula (0x6048A..0x604D2), including signed movsx on lo. */
static inline u8 *flr_entry_pb(const u8 *ent)
{
    u16 hi = *(const u16 *)(ent + 0x1Eu);
    s16 lo = *(const s16 *)(ent + 0x20u);
    u32 wf = (u32)(*(const u8 *)(ent + 0x22u) & 0x7Fu);
    if ((s16)hi < 0) {
        u32 idx = (((u32)(hi & 0x7FFFu) << 16) | (u32)(s32)lo);
        return (u8 *)(uintptr_t)(0x27FFB0u + idx * 4u + wf);
    }
    return (u8 *)(uintptr_t)(0x2BFFD2u + (u32)(s32)(s16)hi * 0x22u + (u32)(s32)lo * 4u + wf);
}

/* Exact stock temporal smoother (0x604DF..0x60535):
 *   - expected <= 0 or completed passed==0 snaps *pb = 0
 *   - rise: (3*cur + target) >> 2, fall: (cur + target) >> 1
 *   - passed >= expected short-circuits to 255 (overflow-safe under MSAA supersampling) */
FLR_NOSSE static inline void flr_smooth_byte(u8 *pb, u32 passed, s32 expected)
{
    u8 cur, target;
    if (expected <= 0) { *pb = 0u; return; }
    if (passed >= (u32)expected) {
        target = 255u;
    } else {
        u32 exp_u = (u32)expected;
        u32 v = (passed * 255u + (exp_u >> 1)) / exp_u;
        if (v >= 255u) target = 255u;
        else if (v == 0u) { *pb = 0u; return; }
        else target = (u8)v;
    }
    cur = *pb;
    if (target > cur) *pb = (u8)(((u32)cur * 3u + (u32)target) >> 2);
    else if (target < cur) *pb = (u8)(((u32)cur + (u32)target) >> 1);
}

FLR_NOSSE static void flr_ring_ensure(void)
{
    if (flr_ring) return;
    (void)mem_acquire(&flr_ring_contract, &flr_h_ring);
    if (!flr_h_ring.base_addr) __builtin_trap(); /* FIXED 12 KB OOM: crash loudly to OXOS watchdog */
    flr_ring = (struct flr_rec *)(uintptr_t)flr_h_ring.base_addr;
}

FLR_NOSSE static void flr_seal_open(void)
{
    struct flr_bank *bk;
    if (flr_open_bank < 0) return;
    bk = &flr_bk[(u32)flr_open_bank];
    flr_open_bank = -1;
    if (bk->count == 0u) {
        bk->state = (u8)FLR_BK_FREE;
        bk->gpu_n = 0u;
        bk->last_entry = (flr_rep_t)0;
        bk->stale = 0u;
        return;
    }
    bk->state = (u8)FLR_BK_PENDING;
    flr_wr = (flr_wr + 1u) % FLR_BANKS;
    flr_pending_n++;
}

FLR_NOSSE static void flr_check_mapgen(void)
{
    u32 b;
    if (flr_mapgen_seen == pbc_mapgen) return;
    flr_mapgen_seen = pbc_mapgen;
    flr_map_flushes++;
    for (b = 0u; b < FLR_BANKS; b++) {
        if (flr_bk[b].state != (u8)FLR_BK_FREE) flr_bk[b].stale = 1u;
    }
    if (flr_open_bank >= 0) flr_seal_open(); /* keep in-flight NV2A slots pinned until landed; stale=1 suppresses *pb writes */
}

/* Non-blocking oldest-first FIFO drain: preserves strict temporal ordering on *pb.
 * Stops at the first unlanded bank so newer Hi-Z/GPU banks never overtake older in-flight GPU queries. */
FLR_NOSSE static void flr_drain_ready(void)
{
    while (flr_pending_n > 0u) {
        u32 b = flr_rd;
        struct flr_bank *bk = &flr_bk[b];
        if (bk->gpu_n > 0u && !gown_landed(bk->last_entry)) break;
        if (!bk->stale && flr_ring) {
            const struct flr_rec *recs = flr_ring + b * FLR_BANK_SLOTS;
            u32 j;
            for (j = 0u; j < (u32)bk->count; j++) {
                const struct flr_rec *r = &recs[j];
                u32 passed = r->entry ? FLR_REP_PASSED(r->entry) : 0u;
                flr_smooth_byte(r->pb, passed, r->expected);
            }
            flr_st_drained += (u32)bk->count;
        }
        bk->count = 0u;
        bk->gpu_n = 0u;
        bk->last_entry = (flr_rep_t)0;
        bk->stale = 0u;
        bk->state = (u8)FLR_BK_FREE;
        flr_rd = (flr_rd + 1u) % FLR_BANKS;
        flr_pending_n--;
    }
}

/* Hook for 0x060460 @0x080225 (rasterizer_frame_begin): pure integer (no occ_xsave needed). */
FLR_NOSSE void flr_update(void)
{
    flr_check_mapgen();
    flr_seal_open();
    flr_drain_ready();
    FLR_QUEUE_N = 0; /* stock 0x60460 resets the per-frame flare queue count */
}

/* Hook before 0x060560 inside GM_FLR (flr_issue_wrap): pure integer. */
FLR_NOSSE void flr_batch_begin(void)
{
    flr_batch_emitted = 0u;
    flr_check_mapgen();
    if (flr_open_bank >= 0) return; /* split-screen / multi-window: keep appending to this frame's bank */
    flr_ring_ensure();
    flr_drain_ready();              /* reclaim any bank that landed since rasterizer_frame_begin */
    if (flr_pending_n >= FLR_BANKS || flr_bk[flr_wr].state != (u8)FLR_BK_FREE) {
        flr_bank_busy++;            /* GPU >2 full frames behind: leave *pb smoothly untouched */
        return;
    }
    flr_bk[flr_wr].count = 0u;
    flr_bk[flr_wr].gpu_n = 0u;
    flr_bk[flr_wr].last_entry = (flr_rep_t)0;
    flr_bk[flr_wr].stale = 0u;
    flr_bk[flr_wr].state = (u8)FLR_BK_OPEN;
    flr_open_bank = (s32)flr_wr;
}

/* Hook after 0x060560 inside GM_FLR (flr_issue_wrap): one push_kick() for the whole window batch. */
FLR_NOSSE void flr_batch_end(void)
{
    if (flr_batch_emitted > 0u) {
        push_kick();
        flr_batch_emitted = 0u;
    }
}

#ifndef H7_FLARE_HOSTTEST
/* Stock 0x637A0 (q_flare_project): EDX = pos, stdcall (float radius, float ctr[3], float half[2]), ret 12.
 * Uses an explicit args[] pointer so pushl operands are never %esp-relative under -fomit-frame-pointer. */
static __attribute__((noinline)) u32 flr_project(const float *pos, float radius, float ctr[3], float half[2])
{
    union { float f; u32 u; } ru;
    u32 args[3], ret, d = (u32)(uintptr_t)pos;
    ru.f = radius;
    args[0] = ru.u;
    args[1] = (u32)(uintptr_t)ctr;
    args[2] = (u32)(uintptr_t)half;
    __asm__ volatile(
        "pushl 8(%[a])\n\t"
        "pushl 4(%[a])\n\t"
        "pushl (%[a])\n\t"
        "movl  $0x000637A0, %%eax\n\t"
        "call  *%%eax\n\t"
        "movzbl %%al, %[ret]\n\t"
        : [ret] "=&a"(ret), "+d"(d)
        : [a] "r"(args)
        : "ecx", "memory", "cc");
    return ret;
}

static inline void flr_viewport(s32 *vx, s32 *vy, s32 *vw, s32 *vh)
{
    const volatile u32 *dev = *(u32 *volatile *)0x192390u;
    if (dev) {
        *vx = (s32)dev[(0xB00u >> 2) + 0u];
        *vy = (s32)dev[(0xB00u >> 2) + 1u];
        *vw = (s32)dev[(0xB00u >> 2) + 2u];
        *vh = (s32)dev[(0xB00u >> 2) + 3u];
        if (*vw > 0 && *vh > 0) return;
    }
    *vx = 0; *vy = 0; *vw = (s32)g_res_W; *vh = (s32)g_res_H;
}

/* Emit BeginVis + screen quad (D3D8 Begin/SetVertexData4f/End) + EndVis_NoKick (NO per-flare KickOff). */
static flr_rep_t flr_emit_quad(u32 slot, s32 x0, s32 y0, s32 x1, s32 y1, float z)
{
    flr_rep_t e;
    float fx0, fy0, fx1, fy1;
    if (!gown_rawok()) return 0u;
    gown_begin(GOR_FLR);
    e = gown_report(slot);
    if (!e) { gown_end(GOR_FLR, 0u); return 0u; }
    fx0 = (float)x0; fy0 = (float)y0; fx1 = (float)x1; fy1 = (float)y1;
    FLR_BEG_VIS();
    FLR_D3D_BEG(7u);
    FLR_D3D_V4F(0u, fx0, fy0, z, 1.0f);
    FLR_D3D_V4F(0u, fx1, fy0, z, 1.0f);
    FLR_D3D_V4F(0u, fx1, fy1, z, 1.0f);
    FLR_D3D_V4F(0u, fx0, fy1, z, 1.0f);
    FLR_D3D_END();
    if (push_begin(3)) {
        PUSH_HDR(0x17CCu, 2u);                          /* ZPASS_COUNT_ENABLE = 0, GET_REPORT */
        PUSH_EMIT(0u);
        PUSH_EMIT((e & 0x02FFFFFFu) | 0x01000000u);
        if (!push_end()) FLR_END_VIS(slot);             /* fail-safe: never leave ZPASS_COUNT_ENABLE=1 */
    } else {
        FLR_END_VIS(slot);
    }
    gown_end(GOR_FLR, GO_REPORT);
    return e;
}
#endif

static inline s32 flr_round_s16(float v)
{
    if (!(v > -32767.0f)) return -32767;
    if (!(v <  32767.0f)) return  32767;
    return floori(v + 0.5f);
}

/* Conservative occ_zb / Hi-Z pre-cull: returns 1 only when the entire flare quad (+1 texel pad)
 * is strictly behind static opaque occluders at near depth (vz - radius). */
static u32 flr_hiz_occluded(const float *pos, float radius, s32 x0, s32 y0, s32 x1, s32 y1)
{
    s32 vx, vy, vw, vh;
    float r, vz, sx, sy, ox0, oy0, ox1, oy1, qn;
    u32 rt_save, hid;
    if (!occ_valid || !flr_hiz_on) return 0u;
    if (!(radius >= 0.0f)) return 0u;                   /* NaN / negative radius: never cull */
    r = radius;
    vz = (pos[0] - cP[0]) * cF[0] + (pos[1] - cP[1]) * cF[1] + (pos[2] - cP[2]) * cF[2];
    if (!(vz > r + 0.5f)) return 0u;
    flr_viewport(&vx, &vy, &vw, &vh);
    sx = (float)OW / (float)vw;
    sy = (float)OH / (float)vh;
    ox0 = (float)(x0 - vx) * sx - 1.0f;
    oy0 = (float)(y0 - vy) * sy - 1.0f;
    ox1 = (float)(x1 - vx) * sx + 1.0f;
    oy1 = (float)(y1 - vy) * sy + 1.0f;
    qn = QK / (vz - r);
    rt_save = rtype;
    rtype = 9u;
    hid = (u32)(box_hidden(ox0, oy0, ox1, oy1, qn) != 0);
    rtype = rt_save;
    return hid;
}

static inline void flr_bank_push(u32 b, u8 *pb, flr_rep_t entry, s32 expected)
{
    struct flr_bank *bk = &flr_bk[b];
    struct flr_rec *rec = &flr_ring[b * FLR_BANK_SLOTS + (u32)bk->count];
    rec->pb = pb;
    rec->entry = entry;
    rec->expected = expected;
    bk->count++;
    if (entry) {
        bk->last_entry = entry;
        bk->gpu_n++;
        flr_batch_emitted++;
    }
}

/* Hook for 0x062240 @0x060683 (called under occ_xsave/occ_xrest from flr_test_hook). */
s32 flr_test_c(u32 idx, const float *pos, float radius)
{
    float ctr[3], half[2], hx, hy;
    s32 x0, y0, x1, y1, expected;
    u8 *pb;
    u32 b, slot;
    flr_rep_t e;

    if (idx >= FLR_QUEUE_MAX || !pos) return 0;
    flr_st_tested++;
#ifndef H7_FLARE_HOSTTEST
    occ_st.flrn++;
#endif
    pb = FLR_ENTRY_PB_BY_IDX(idx);
    if (!flr_project(pos, radius, ctr, half) || !(ctr[2] >= 0.0f && half[0] >= 0.0f && half[1] >= 0.0f)) {
        if (flr_open_bank >= 0 && flr_bk[(u32)flr_open_bank].count < (u16)FLR_BANK_SLOTS)
            flr_bank_push((u32)flr_open_bank, pb, (flr_rep_t)0, 0);
        return 0;
    }
    hx = half[0] > 1.0f ? half[0] : 1.0f;
    hy = half[1] > 1.0f ? half[1] : 1.0f;
    x0 = flr_round_s16(ctr[0] - hx);
    y0 = flr_round_s16(ctr[1] - hy);
    x1 = flr_round_s16(ctr[0] + hx);
    y1 = flr_round_s16(ctr[1] + hy);
    expected = (x1 - x0) * (y1 - y0);
    if (expected <= 0) {
        if (flr_open_bank >= 0 && flr_bk[(u32)flr_open_bank].count < (u16)FLR_BANK_SLOTS)
            flr_bank_push((u32)flr_open_bank, pb, (flr_rep_t)0, 0);
        return 0;
    }

    /* Conservative Hi-Z pre-cull: skip GPU quad + return 0 so sun_glow_pass skips sun_glow_draw. */
    if (flr_hiz_occluded(pos, radius, x0, y0, x1, y1)) {
        flr_st_hiz++;
#ifndef H7_FLARE_HOSTTEST
        occ_st.flrhid++;
#endif
        if (flr_open_bank >= 0 && flr_bk[(u32)flr_open_bank].count < (u16)FLR_BANK_SLOTS)
            flr_bank_push((u32)flr_open_bank, pb, (flr_rep_t)0, 0);
        return 0;
    }

    /* Bank busy (GPU >2 frames behind): keep smooth *pb + sun_glow without overwriting in-flight NV2A slots. */
    if (flr_open_bank < 0) return expected;
    b = (u32)flr_open_bank;
    if (flr_bk[b].count >= (u16)FLR_BANK_SLOTS) {
        flr_overflow++;
        return expected;
    }

    slot = b * FLR_BANK_SLOTS + (u32)flr_bk[b].gpu_n;
    e = flr_emit_quad(slot, x0, y0, x1, y1, ctr[2]);
    if (!e) {
        flr_emit_fail++;
        return expected;
    }
    flr_st_gpu++;
    flr_bank_push(b, pb, e, expected);
    return expected;
}

#ifndef H7_FLARE_HOSTTEST
#pragma GCC pop_options
#endif
