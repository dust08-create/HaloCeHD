/* gov.c - UNIFIED GOVERNOR / SCHEDULER (#included by occ.c; design notes: docs/modules/governor.md).
 *
 *  one controller for every load lever.  every lever is linked to the
 * work it reduces, and the bottleneck decides which kind of lever moves.
 *
 * Per frame (gov_frame, from the asm gov_step): the frame's CPU busy time (frame - every wait), the
 * CPU time spent waiting on the GPU, the GPU span (window begin -> Present, frame-2; 0 = unknown), the
 * target frame time (the mode's FRAME RATE) and 'active' (0 = loading: frozen; the main menu is governed, reset at each menu <-> map boundary, D-arch-156). Also, written
 * by the asm side:
 *   gov_meter[lever]  CPU us per frame of OUR extra work behind a CPU lever (light per-draw clip), measured
 *                     directly; [0] = the culler's total (governor M0: no lever behind it any more, GL_OCC reserved -
 *                     kept as the culler's CPU meter for the overlay, telemetry and the governor path prediction);
 *   gov_ph[phase]     GPU us per fine render phase (GM_* markers), from a full-marker SAMPLE frame
 *                     (1 frame in 8 without FULL stats; gov_ph_new = 1 when a new sample arrived).
 *
 * Per 0.5 s window: limit = max(CPU busy, GPU span); bottleneck = GPU when the GPU span clearly exceeds
 * the CPU time or the CPU waited on the GPU for > 10% of the frame, else CPU.
 *   OVER (limit > 92% of target):
 *     CPU-bound: shed OUR CPU work first (CPU levers: zero visual cost, e.g. the light clip GL_LTRI; the
 *       culler is not one since governor M0): the lever with the best measured CPU cost per GPU cost (gov_meter / learned gpu_pm, the GPU
 *       us added per CPU us saved, learned from kept probes). Then GPU levers that also save CPU.
 *     GPU-bound: first give CPU work back (a shed CPU lever, if the CPU has room: busy < 85% of the
 *       limit) - it saves GPU; else shed the visual lever whose render PHASE is the biggest (lights
 *       radius <- LIGHTS, decal LOD <- DEC1 + DEC2; no specular-skip lever any more), lowest
 *       visual cost first on ties; phases < 3% of the target are not worth a visible step.
 *     A shed is kept only if the next window's limit is >= 3% lower (else reverted, hold 2 -> 16 s);
 *     zero-visual-cost levers chain deeper while not worse (governor ); a GPU-bound restore of a CPU lever
 *     is kept when the limit is not > 1% worse.
 *   UNDER (limit < 80% of target) for >= 2 s: restore one step, most visible lever first; reverted (+
 *     hold doubles) if the next window is OVER.
 * One change per window, so every change is measured on its own.
 *
 *  RENDER RESOLUTION as a lever (GL_RES; only with DYNAMIC RESOLUTION on: the asm writes
 * gov_res_steps = number of 36-line steps between the mode's max and min height, gov_res_maxH; level n = maxH - 36 n
 * lines, applied by the asm through dyn_set_level, and DYNAMIC RESOLUTION's own controller stands down). HW b30 beach
 * (1.4 GHz, 720p): GPU-bound 28-49 ms in OBJ / TR1 / SKY / WB phases - none of them behind a lever, the
 * governor sat at 'over, nothing left' for 114 of 281 windows. Resolution cuts all of them at once.
 *   Model: GPU span g = a + b p (p = pixels / max pixels); F = b / (a + b) = the pixel-bound share at full size,
 *   learned from every GPU-bound resolution change (F_obs from the two windows; EMA, 0.15..0.95, start 0.6).
 *   Down (GPU-bound, over): toward the size the model predicts at GR_AIM of the target - only with GPU-limit
 *     evidence (gov_gpu_evidence), on the median of 3 windows, <= GR_MAXSTEP (3) steps per decision.
 *   Up: to the finest size (<= GR_MAXSTEP steps) the model predicts <= gov_res_up (80%) of the target - or, CPU-bound,
 *     <= 90% of the CPU time (GPU idle anyway: free quality); both directions wait GR_CONF windows at a size (fixed
 *     hysteresis band 80 / 86 / 92%, no growing back-off); a step up the next window shows GPU-limited and over is
 *     undone (block below gr_F).
 *   Order (governor , ): GPU-bound -> CPU work back first, then the discrete visible levers (the light radius always
 *   first while lights draw: gov_aqf), the resolution only when none is left (the owner's GPU order, lr_ord; no
 *   spike shortcut any more); restore = resolution first, the discrete levers only at the max size.
 * (governor rework core): the SHED choice is the rank walk over lr_ord (the owner's lever order table),
 * by the bound resource and its largest own bucket; every shed is judged on its OWN measure (lr_judge, noise band); the best reachable limit
 * (gv_reach) stops visual shedding and gives it back when the target is out of reach. The rules above still hold where 106b did not
 * replace them (resolution model, restores, give-backs, the frame-rule fallback of a step without an own measure).
 *  interpolation never shed (metered only); the light clip only
 * CPU-bound with GPU headroom (no resolution cut traded for its GPU fill; a step that leaves the frame GPU-bound is reverted).
 * Extending: a lever = an entry in gl[] (kind, linked phases, visual cost, max) + the asm that applies gov_lv[i];
 * GK_RES-style continuous levers with their own model get a case in gov_cont_*. */
#ifndef H7_GOV_ARBITER_HOSTTEST
#include "stock/stock.h"                 /* STK_MAP_TYPE */
#include "gov.h"                         /* #1243 Slice 2: gov_mem_arbiter_tick + gov_contract.h */
#include "gov_lookahead.h"               /* #1260: intra-frame budget-aware governor lookahead */
#include "texfilter_modes.h"             /* #1286: tfl_rung_t */
extern tfl_rung_t g_tfl_cur;
extern u8 g_tfl_eff;
extern void wldn_p4_set_gov(u8 lv);
#pragma GCC push_options
#pragma GCC optimize("Os")               /* cold: runs once per frame / 0.5 s window, size over speed (as pf.c PF_CO) */
void gov_reset(void);                    /* gov_frame calls it at each menu <-> map boundary */
static __attribute__((noinline)) void gov_zero(u32 *p, u32 n) { while (n) p[--n] = 0; }
static __attribute__((noinline)) u32 gov_sub(u32 a, u32 b) { return a > b ? a - b : 0u; }   /* saturating a - b (cold paths) */
#define GL_OCC   0                        /* Reserved culler-lever slot. Keep the index for the CPU meter and telemetry;
 * the culler remains enabled independently of governor pressure. */
#define GL_LTRI  1                        /* light per-draw clip: 1 multi-rect off, 2 triangle clip off */
#define GL_RAD   2                        /* omni light radius x (1 - n/8), 0-4 (ADAPTIVE QUALITY; AQ-first, gov_aqf) */
#define GL_TFILT 3                        /* #1286: adaptive texture filtering 10-rung ladder (reuses reserved GL_SPEC slot) */
#define GL_DEC   4                        /* decal LOD: small / far decals skipped, 1 stacking layer (AQ) */
#define GL_RES   5                        /* governor render height steps below the max (DYNAMIC RESOLUTION) */
#define GL_SHD   6                        /* governor OBJECT DETAIL 0-4 (AQ): model LOD bias (render_model's on-screen size x
                                           * gov_lod_k[lv] at the render_objects call sites: lower LODs sooner, objects under
                                           * their model's smallest cutoff dropped) + (gov_shd_en only) governor object shadow LOD */
#define GL_WLDN  7                        /* #1297 S3: Pass 4 bumped->flat cubemap (max=1, Visual=4, Gameplay=0; reuses slot 7, keeps GL_N==8 & TL_VER==5) */
#define GL_SEAM  GL_WLDN
#define GL_N     8
#define GBIT(i)  ((i) == GL_WLDN ? 0x100u : (1u << (i)))   /* gov_allow bit of a lever (bit 7 = GOV_AQ is not a lever's) */
#define GK_CPU   1u                       /* lever kind: removes OUR CPU work (costs GPU) */
#define GK_GPU   2u                       /* removes GPU work (visible) */
#define GK_RES   4u                       /* governor continuous, model-driven (gov_res_*) - not in the generic loops */
#define GK_NONE  0u                       /* reserved slot - matches no kind test, max 0: never shed / restored */
#define GR_CPU   1u
#define GR_GPU   2u
#define GW_US    500000u
#define GPH_N    25                       /* = GM_PH (asm) */
#define PHB(m)   (1u << (m))
#define GM_SKY_  1
#define GM_FLR_  5
#define GM_LGT_  6
#define GM_DC1_  7
#define GM_DC2_  9
#define GM_SPL_  10
#define GM_OBJ_  3                        /* (GM_FLR 5 holds render_object_shadows 0x5B710; GM_SHD 8 = environment_shadows_begin lightmap pass) */
#define GM_BSP1_ 4
#define GM_SHD_  8
#define GM_P2_   12
#define GM_P4_   14

struct glever {
    u8 kind, res, vcost, max;
    u32 phases;                           /* GPU phases it reduces (GK_GPU) */
    u32 hold_up, hold_dn, since_up, since_dn;
    u32 gpu_pm;                           /* GK_CPU: learned GPU us added per 1000 CPU us saved */
    u32 cpu_sv;                           /* governor GK_CPU: CPU us the kept sheds saved (what a restore costs back) */
};
static struct glever gl[GL_N] __attribute__((aligned(4))) = {
    { GK_NONE, 0,              0, 0, 0,                       2000000u, 2000000u, 0, 0, 0, 0 },  /* GL_OCC: reserved (governor M0) */
    { GK_CPU, GR_CPU,          0, 2, 0,                       2000000u, 2000000u, 0, 0, 300, 0 },
    { GK_GPU, GR_CPU | GR_GPU, 5, 4, PHB(GM_LGT_) | PHB(GM_SPL_), 150000u, 1500000u, 0, 0, 0, 0 },   /* #1252: v=3, g=2 -> impact 5 */
    { GK_GPU, GR_GPU,          4, (TFL_RUNG_COUNT - 1u), PHB(GM_SKY_) | PHB(GM_OBJ_) | PHB(GM_BSP1_) | PHB(GM_FLR_) | PHB(GM_SHD_) | PHB(GM_P2_) | PHB(GM_P4_), 150000u, 2000000u, 0, 0, 0, 0 },  /* #1286/#1353/#1374/#1381 GL_TFILT: incl. GM_SKY|GM_FLR so ui.map ring scales down */
    { GK_GPU, GR_CPU | GR_GPU, 1, 4, PHB(GM_DC1_) | PHB(GM_DC2_), 150000u, 1500000u, 0, 0, 0, 0 },   /* v=1, g=0 -> impact 1 */
    { GK_RES, GR_GPU,          7, 0, 0,                       0, 0, 0, 0, 0, 0 },           /* v=5, g=2 -> impact 7; max = gov_res_steps */
    { GK_GPU, GR_CPU | GR_GPU, 3, 4, PHB(GM_OBJ_) | PHB(GM_FLR_), 150000u, 1500000u, 0, 0, 0, 0 },   /* v=2, g=1 -> impact 3 */
    { GK_GPU, GR_GPU,          4, 1, PHB(GM_P4_),               150000u, 2000000u, 0, 0, 0, 0 },   /* #1297 S3 GL_WLDN: v=4, g=0, max=1 */
};
u32 gov_lv[GL_N];                         /* current step per lever (asm reads) */
u32 gov_shd_en;                           /* governor shadow LOD rides on lever 6 (HW b30: level 4 = no object shadow saved ~0 GPU -> off by default; PC-pokeable) */
u32 gov_shd_lv;                           /* governor = gov_lv[GL_SHD] when gov_shd_en, else 0 (asm shd_pre / occ.c shd_lod_skip) */
float gov_lod_k = 1.0f;                   /* governor model LOD size factor of lever 6 (asm rm_lod_wrap) */
u8 g_popts_eff;                           /* effective PERF OPT mask (42_gov_glue_ab.asm popts_update writes; gpu_res.c at_apply_c reads) */
u32 gov_odt_en;                           /* governor object detail lever allowed (HW b30 720p, GPU-bound: levels 2-4
                                           * kept by the governor, GPU 30.8-30.9 ms either way = no measurable gain -> off by
                                           * default, like the shadow LOD; PC-pokeable) */
static const float gov_lod_tab[5] = { 1.0f, 0.8f, 0.64f, 0.5f, 0.4f };
u32 gov_allow;                            /* bit per lever (asm writes every frame) */
u32 gov_meter[GL_N];                      /* asm: CPU us of the lever's work this frame ([0] unused: the culler's CPU is pf_us[PQ_CULL] since #339; GL_OCC reserved) */
/* governor (design r1 §3 / §6, r3 decision 1): the culler's PATH = which depth source fills occ_zb for the shared core. The
 * selector is over {CPU, GPU} only: the governor never turns the culler off (OFF is the player's OCCLUSION CULLING).
 * Values are APPEND-ONLY (telemetry, the bench recorder): 2 stays reserved for a possible governor-driven off (AUTO, ini
 * index 2, deferred by r3) and is never selected. M0: nothing writes it -> OCC_PATH_CPU always (asm occ_depth reads it;
 * the GPU source has no producer before M1 and falls back to the CPU raster in the same window). M5 sets it here. */
#define OCC_PATH_CPU 0u
#define OCC_PATH_GPU 1u
#define OCC_PATH_RSV_OFF 2u                /* reserved (r3): never selected */
u32 gov_occ_path = OCC_PATH_GPU;          /* #1206: GPU raster locked in (~0.20 ms GPU saves 2-3.5 ms CPU); zero-wait CPU fallback on late/pressure */
#else
#include <stdint.h>
#include "gov.h"
#include "memory.h"
#ifndef H7_TYPES_DEFINED
typedef uint32_t u32;
typedef int32_t  s32;
typedef uint16_t u16;
typedef uint8_t  u8;
#define H7_TYPES_DEFINED 1
#endif
#ifndef PF_CO
#define PF_CO
#endif
#define GR_CPU 1u
#define GR_GPU 2u
enum { GOV_DOM_CPU_CACHE = 0, GOV_DOM_GPU_RT = 1, GOV_DOM_DMA_STREAM = 2, GOV_DOM_IO_LRU = 3 };
#ifndef PQ_LIVE
#define PQ_LIVE 64u
#endif
extern uint32_t pf_mean[PQ_LIVE];
extern uint32_t pf_med3[PQ_LIVE];
#endif
/* ---- #1206 Slice 4 / #1243 Slice 2: Generalized elastic cache priority (us/MB), LR_OPATH dual-path selector & occ_cht lever ---- */
#define GOV_CACHE_MAX         12u
#define GOV_MEM_SNAP_MAX      24u
#define GOV_MEM_PRIO_DEADBAND 4u
#define GOV_MEM_LOW_FRAMES    30u
struct gov_cache_ent {
    mem_handle_t *h;
    u32 owner_id, min_b, max_b, step_b;
    u8 domain, base_prio, pf_cost_q, eff_prio;
    u8 dwell, active, grow_reqs, rsv;
};
static struct gov_cache_ent gov_caches[GOV_CACHE_MAX] __attribute__((aligned(4)));
u32 gov_cache_n, gov_cache_grows, gov_cache_prio_updates;
#ifndef H7_GOV_ARBITER_HOSTTEST
u32 gov_opath_en = 1u, gov_opath_switches;
u32 gov_cht_en = 1u, gov_cht_changes;
static u8 gov_opath_cnt, gov_opath_dwell, gov_cht_dwell;
extern u32 occ_cht;
#ifdef OCC_HYB
extern u32 hyb_on;
#endif
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#endif
void gov_cache_register(mem_handle_t *h, u32 owner_id, u8 domain, u8 base_prio, u32 min_b, u32 max_b, u32 step_b, u8 pf_cost_q)
{
    u32 i;
    struct gov_cache_ent *e = 0;
    if (!h || !owner_id || max_b <= min_b || !step_b) return;
    for (i = 0u; i < gov_cache_n; i++) {
        if (gov_caches[i].owner_id == owner_id) { e = &gov_caches[i]; break; }
    }
    if (!e) {
        if (gov_cache_n >= GOV_CACHE_MAX) return;
        e = &gov_caches[gov_cache_n++];
        e->dwell = 0u; e->grow_reqs = 0u;
    }
    e->h = h; e->owner_id = owner_id; e->min_b = min_b; e->max_b = max_b; e->step_b = step_b;
    e->domain = domain; e->base_prio = base_prio > MEM_PRIO_ELASTIC_MAX ? (u8)MEM_PRIO_ELASTIC_MAX : base_prio;
    e->pf_cost_q = pf_cost_q; e->eff_prio = e->base_prio; e->active = 1u; e->rsv = 0u;
    if (h->id) (void)mem_elastic_bind(h, (u16)owner_id, pf_cost_q, e->base_prio);
}
#ifndef H7_GOV_ARBITER_HOSTTEST
static void gov_cache_bind_ioc(mem_handle_t *h, u32 id, u8 dom, u8 prio, u32 min_b, u32 max_b, u32 step_b, u8 pf_stage)
{
    gov_cache_register(h, id, dom, prio, min_b, max_b, step_b, pf_stage);
}
#endif
#ifndef H7_GOV_ARBITER_HOSTTEST
#pragma GCC pop_options
#endif

PF_CO static u32 gov_stage_us(u32 stage)
{
    u32 a, b;
    if (!stage || stage >= (u32)PQ_LIVE) return 0u;
    a = pf_mean[stage];
    b = pf_med3[stage];
    return b > a ? b : a;
}

PF_CO static u32 gov_dom_match(u32 bn, u8 domain)
{
    return (bn == GR_CPU) ? (domain == GOV_DOM_CPU_CACHE || domain == GOV_DOM_IO_LRU)
                          : (domain == GOV_DOM_GPU_RT || domain == GOV_DOM_DMA_STREAM);
}

PF_CO uint32_t gov_mem_arbiter_tick(uint32_t bn, uint32_t mem_press)
{
    mem_elastic_stat_t snap[GOV_MEM_SNAP_MAX];
    u32 n = mem_elastic_snapshot(snap, GOV_MEM_SNAP_MAX), i, j, updates = 0u;
    for (i = 0u; i < n; i++) {
        const mem_elastic_stat_t *s = &snap[i];
        struct gov_cache_ent *reg = 0;
        u32 cost_us, match, w_us, q64, boost, pen = 0u, diff;
        s32 prio;
        if (!s->handle_id || s->base_prio >= MEM_PRIO_FIXED) continue;
        for (j = 0u; j < gov_cache_n; j++) {
            if (gov_caches[j].active && gov_caches[j].h && gov_caches[j].h->id == s->handle_id) {
                reg = &gov_caches[j];
                break;
            }
        }
        cost_us = gov_stage_us(s->pf_stage ? s->pf_stage : (reg ? reg->pf_cost_q : 0u));
        match = reg ? gov_dom_match(bn, reg->domain) : (bn == GR_CPU);
        w_us = match ? cost_us : (cost_us >> 2);
        q64 = (s->granted_bytes + 65535u) >> 16;
        if (!q64) q64 = 1u;
        boost = (w_us / q64) >> 2;
        if (boost > 80u) boost = 80u;
        if (s->degraded_frames) boost += 24u;
        if (s->oom_count) boost += 32u;
        if (s->grow_count > 2u) boost += 12u;
        if (s->miss_count) boost += (s->miss_count >= 4u) ? 32u : ((u32)s->miss_count * 8u);
        if (s->flags & MEM_ELAST_FL_Z_LRU) pen += mem_press ? 28u : 14u;
        if (s->hwm_low_frames >= GOV_MEM_LOW_FRAMES || (s->granted_bytes && s->peak_bytes * 2u < s->granted_bytes))
            pen += mem_press ? 24u : 12u;
        if (mem_press && !match) pen += 16u;
        prio = (s32)s->base_prio + (s32)boost - (s32)pen;
        if (prio < 1) prio = 1;
        if (prio > (s32)MEM_PRIO_ELASTIC_MAX) prio = (s32)MEM_PRIO_ELASTIC_MAX;
        diff = (u32)prio > s->eff_prio ? (u32)prio - s->eff_prio : s->eff_prio - (u32)prio;
        if (diff >= GOV_MEM_PRIO_DEADBAND || s->oom_count || (s->flags & MEM_ELAST_FL_DEGRADED)) {
            mem_handle_t mh = {0};
            mh.id = s->handle_id;
            if (mem_set_priority(&mh, (u8)prio)) {
                if (reg) reg->eff_prio = (u8)prio;
                gov_cache_prio_updates++;
                updates++;
            }
        }
    }
    return updates;
}

#ifndef H7_GOV_ARBITER_HOSTTEST
PF_CO static void gov_cache_tick(u32 bn, u32 mem_press)
{
    u32 i;
    (void)gov_mem_arbiter_tick(bn, mem_press);
    for (i = 0u; i < gov_cache_n; i++) {
        struct gov_cache_ent *e = &gov_caches[i];
        u32 cost_us, w_us;
        if (!e->active || !e->h || !e->h->id) continue;
        cost_us = gov_stage_us(e->pf_cost_q);
        w_us = gov_dom_match(bn, e->domain) ? cost_us : (cost_us >> 2);
        if (e->dwell) { e->dwell--; continue; }
        if (w_us >= 150u && !mem_press && e->h->granted_bytes + e->step_b <= e->max_b) {
            u32 bp = (u32)e->eff_prio + 20u;
            u32 st = mem_gov_step(e->h, e->step_b, e->owner_id,
                w_us >= 300u ? (u8)(bp > MEM_PRIO_ELASTIC_MAX ? MEM_PRIO_ELASTIC_MAX : bp) : 0u);
            if (st == (u32)MEM_ST_GRANTED) { e->dwell = 3u; e->grow_reqs++; gov_cache_grows++; }
            else if (st == (u32)MEM_ST_BLOCKED || st == (u32)MEM_ST_REFUSED) e->dwell = 4u;
        }
    }
}
PF_CO static void gov_occ_cht_tick(u32 mem_press)
{
    if (!gov_cht_en) return;
    if (gov_cht_dwell) { gov_cht_dwell--; return; }
    if (mem_press && occ_cht < 32u) {
        occ_cht = occ_cht < 16u ? 16u : 32u;
        gov_cht_dwell = 4u; gov_cht_changes++;
    } else if (!mem_press && occ_cht > 8u) {
        occ_cht = occ_cht > 16u ? 16u : 8u;
        gov_cht_dwell = 4u; gov_cht_changes++;
    }
}
#ifdef OCC_HYB
u32 hyb_locked(void);
#endif
PF_CO static void gov_opath_tick(u32 bn, u32 over, u32 under, u32 gpu, u32 target_us)
{
    u32 gpu_avail = (gov_opath_en == 2u) ? 1u : 0u, locked = 0u, want;
    (void)bn; (void)over; (void)under; (void)gpu; (void)target_us;
#ifdef OCC_HYB
    if (hyb_on != 0u) gpu_avail = 1u;
    locked = hyb_locked();
#endif
    if (!gov_opath_en || !gpu_avail) { gov_occ_path = OCC_PATH_CPU; gov_opath_cnt = 0u; return; }
    if (locked && gov_occ_path == OCC_PATH_GPU) { gov_occ_path = OCC_PATH_CPU; gov_opath_cnt = 0u; gov_opath_dwell = 4u; gov_opath_switches++; return; }
    if (gov_opath_dwell) { gov_opath_dwell--; return; }
    /* #1206 owner policy: lock GPU depth raster ON whenever eligible (0.20 ms GPU saves 2-3.5 ms stock CPU); drop to CPU only on memory pressure or late-fence lockout */
    want = (mem_pressure_active() || locked) ? OCC_PATH_CPU : OCC_PATH_GPU;
    if (want != gov_occ_path) {
        if (++gov_opath_cnt >= 2u) { gov_occ_path = want; gov_opath_cnt = 0u; gov_opath_dwell = 4u; gov_opath_switches++; }
    } else gov_opath_cnt = 0u;
}
u32 gov_ph[GPH_N], gov_ph_new;            /* asm: GPU us per phase of the last sample frame */
/* governor GPU BUSY from the phase markers (asm gpu_frame fills, frame-2): g = GPU us, c = CPU us of each marker,
 * relative to window begin. The GPU waits for the CPU when it is starved; off = min(g - c) = the latency at the
 * most caught-up marker; the work of phase k starts no earlier than max(g[k-1], c[k] + off). */
#define GM_N_    26
u32 gov_gm_g[GM_N_], gov_gm_c[GM_N_], gov_gm_mask;
u32 gov_gm_lag_us;                        /* NV_PTIMER lag at GM_WB (gpu_exec - cpu_submit, us; gpu_markers.c) */
u32 gov_gpu_busy_last, gov_gpu_span_last, gov_gpu_meas = 1;
u32 gov_hy_us, gov_pp_us;                            /* GPU us of the dynamic-resolution upscale (frame-2) */   /* meas: 1 busy (default), 0 span (governor ) */
/* Busy-model issue time is the phase END marker. Work queued before Halo's
 * limiter (sun/HUD/upscale) needs a marker before that wait: lm_gmark stamps
 * lim_wrap before the kick. gov_lm_g/gov_lm_c are us relative to window begin;
 * gov_lm_ok marks validity. Walk this marker in CPU issue order and include it
 * in off = min(g-c), so limiter slack does not hide already-issued GPU work.
 * Add Present-side work (copy/flip, late_upscale, hy_rtt_present, aa1x):
 * gov_pp_us spans GM_PRESENT through after Present (~0.76-0.99 ms on hardware).
 * Subtract overlay GPU time gov_ovl_us, cap at GB_PPMAX. Overlay CPU is excluded too. */
u32 gov_lm_g, gov_lm_c, gov_lm_ok, gov_ovl_us;
u32 gov_busy_pp;                          /* overlay / tests: Present-side us added to the last estimate */
#define GB_PPMAX 4000u
static u32 gb_prev, gb_busy; static s32 gb_off;
/* GPU IDLE BY CAUSE from the same walk (fa.c header): a gap = the GPU had finished everything issued (gb_prev) before the work
 * of marker k could start (min(st, g)): STARVE before the limiter stamp has been walked, PACE after it. busy + starve + pace = the span to
 * the last marker (gb_prev), by construction. gov_gi_wk / wg = the marker with the largest starve gap (255 = the lm stamp). */
u32 gov_gi_starve, gov_gi_pace, gov_gi_span, gov_gi_wg, gov_gi_wk, gov_gi_seq;
static u32 gb_lmdone;
static void gb_step(u32 g, u32 c, u32 k)
{
    s32 a = (s32)c + gb_off; u32 st = (u32)(a > 0 ? a : 0), e;
    if (gb_prev > st) st = gb_prev;
    e = st < g ? st : g;
    if (e > gb_prev) {
        if (gb_lmdone) gov_gi_pace += e - gb_prev;
        else { gov_gi_starve += e - gb_prev; if (e - gb_prev > gov_gi_wg) { gov_gi_wg = e - gb_prev; gov_gi_wk = k; } }
    }
    if (g > st) gb_busy += g - st;
    if (g > gb_prev) gb_prev = g;
}
u32 gov_gpu_busy(void)
{
    s32 d; u32 k, lm = gov_lm_ok && gov_lm_g < 200000u && gov_lm_c < 200000u, pp;
    gov_gpu_busy_last = 0; gov_busy_pp = 0; gb_prev = 0; gb_busy = 0;
    gb_off = gov_gm_lag_us ? -(s32)gov_gm_lag_us : 0x7FFFFFFF;
    gov_gi_starve = gov_gi_pace = gov_gi_wg = 0; gov_gi_wk = 0xFFu; gb_lmdone = 0;
    for (k = 0; k < GM_N_; k++) {
        if (gov_gm_g[k] > 200000u || gov_gm_c[k] > 200000u) return 0;
        d = (s32)gov_gm_g[k] - (s32)gov_gm_c[k];
        if (d < gb_off) gb_off = d;
    }
    if (lm) { d = (s32)gov_lm_g - (s32)gov_lm_c; if (d < gb_off) gb_off = d; }
    for (k = 1; k < GM_N_; k++) {
        if (lm && gov_gm_c[k] > gov_lm_c) { gb_step(gov_lm_g, gov_lm_c, 0xFFu); lm = 0; gb_lmdone = 1; }
        gb_step(gov_gm_g[k], gov_gm_c[k], k);
    }
    gov_gi_span = gb_prev; gov_gi_seq++;                 /* one idle-split sample (pf_frame takes it) */
    pp = gov_sub(gov_pp_us, gov_ovl_us);
    if (pp > GB_PPMAX) pp = GB_PPMAX;
    if (gb_busy) { gb_busy += pp; gov_busy_pp = pp; }
    gov_gpu_busy_last = gb_busy ? gb_busy : 1u;
    return gb_busy;
}
u32 gov_res_steps, gov_res_maxH = 720;    /* governor asm: resolution steps available (0 = no DYNAMIC RESOLUTION), max height */
#define GR_STEP  36u
u32 gov_res_aim = 86u;                    /* % of the target the resolution aims the GPU at (over = 92%; PC-pokeable) */
#define GR_AIM   gov_res_aim
/* A resolution cut requires GPU evidence: GPU waits or late frames without
 * limiter/vblank slack. Never cut while the target is met with slack.
 * Use the median of three windows, each re-expressed at the current size (with
 * two, choose the less extreme estimate for the requested move). A single noisy
 * window must not move resolution; a sustained rise passes in two windows/1 s.
 * Both directions require two-window agreement and at most GR_MAXSTEP steps
 * (GR_MAXOFF when crossing the maximum size, where there is no upscale).
 * Fixed hysteresis: cut above 92%, aiming at GR_AIM (86%); restore only when the
 * model predicts <= gov_res_up (80%). Undo an over-budget GPU-limited restore,
 * learn F in gr_judge, and wait the same fixed GR_CONF before another restore. */
#define GR_MAXSTEP 3u                     /* 36-line steps per decision, both ways */
#define GR_MAXOFF  6u                     /* ... except the moves off / onto the max size: the max has no upscale pass
                                           * (~8-10 ms of fixed GPU work below it), so it is not on the same curve - the
                                           * first size below it that pays may be 4-6 steps down, and coming back the max
                                           * can fit when one step up does not (governor ) */
#define GR_CONF    2u                     /* windows that must agree before a move, both ways */
u32 gov_res_up = 80u;                     /* % of the target a step up must be predicted under (PC-pokeable) */
static float gr_F = 0.6f;                 /* pixel-bound share of the GPU span at full size */
static u32 gr_since = GR_CONF;            /* windows closed since the last size change */
/* GPU-LIMIT EVIDENCE for one window. Shared by the resolution (policy 1, legacy dyn_tick via gov_gpu_lim) and
 * meant for governor r2 item 7 (the governor owns resolution AND the culler path: GPU-path eligibility needs the GPU idle,
 * i.e. this signal 0 with headroom). Inputs are window means (us): frame, CPU busy, CPU wait on the GPU (BlockOnTime),
 * the GPU estimate and the target; slack = frame - CPU - GPU wait = limiter + vblank + Sleep (+ flare) waits.
 *   veto  (GE_CAPPED): the frame meets its target (mean <= 105%) with slack >= 10% of the target - capped: the GPU
 *         estimate is irrelevant (a wrong estimate must never cost pixels while the frame rate holds)
 *   GE_GPUWAIT: the CPU waited on the GPU >= 10% of the frame and the GPU estimate >= 95% of the CPU time (governor the
 *         pipelined waits of a CPU-bound frame are not GPU-bound)
 *   GE_LATE: frames late (mean > 105% of the target) with slack < 5% of the target and the GPU estimate >= the CPU time
 * Returns the reason bits (0 = not GPU-limited). FRAME RATE 60 with CPU-caused misses: late, but the missed vblank shows
 * up as slack and the CPU does not wait on the GPU -> 0 (no resolution collapse). */
#define GE_GPUWAIT 1u
#define GE_LATE    2u
#define GE_CAPPED  4u
u32 gov_gpu_lim, gov_gpu_why;             /* last window: 1 = GPU-limited; reason bits (GE_*) - overlay / dyn_tick / governor */
u32 gov_pf_fr, gov_pf_cpu, gov_pf_gpu, gov_pf_gage = 255u, gov_pf_tgt, gov_pf_n;   /* r1: THIS frame's frame / CPU busy / last GPU span (its age in
                                          * frames) / target (0 = inactive: menu, loading, a stall) / frame count */
u32 gov_slack_us, gov_gw_us, gov_fr_us;   /* last window means: limiter+vblank slack, CPU wait on the GPU, frame (us) */
u32 gov_gpu_med;                          /* last window: smoothed GPU estimate (median of 3, at the current size; us) */
u32 gov_gpu_evidence(u32 frame, u32 cpu, u32 gw, u32 gpu, u32 target)
{
    u32 slack = gov_sub(frame, cpu + gw), why = 0;
    if (!target || !frame) return 0;
    if (frame * 100u <= target * 105u && slack * 100u >= target * 10u) return GE_CAPPED;
    if (gw * 10u >= frame && gpu * 100u >= cpu * 85u) why |= GE_GPUWAIT;
    if (frame * 100u > target * 105u && slack * 100u < target * 5u && gpu >= cpu) why |= GE_LATE;
    return why;
}
#define GR_HN 3u
static u32 gr_hs[GR_HN], gr_hl[GR_HN], gr_hn;   /* window history: scene GPU us (no upscale), size level it was at */
static s32 gr_dir;                        /* last window changed the size: +1 up (finer) / -1 down, 0 none */
static u32 gr_g0, gr_bn0, gr_lv0;         /* ... GPU span, bottleneck, level before it */
u32 gov_res_F, gov_res_changes;           /* overlay / telemetry: F x 1000, changes */
/* governor A/B: the resolution controller (PC-pokeable; same lever, same apply path):
 *   1 model (gr_*: learned GPU model, per 0.5 s window, jumps down / probes up)
 *   2 frame-history (Unreal-style: 16-frame history, headroom, panic after 3 frames over, 1 step up per period) */
u32 gov_policy = 1;
extern u8 set_aniso; /* ui_opts.c: #1217/#1374/#1393 manual Stage-0 AF (maps to rungs 3..0) */
void tfl_sync_rung(u8 rung);                      /* gpu_rs.c */
#define GU_HIST  16u
#define GU_PER   8u                       /* frames between non-panic changes */
#ifdef TELEM
u32 gov_hist_head = 12u;                  /* policy 2: % headroom under the target (PC-pokeable) */
#define GU_HEAD  gov_hist_head
#else
#define GU_HEAD  12u                      /* #1278 (#136 S1): baked compile-time constant in release/playtest */
#endif
static u32 gu_h[GU_HIST], gu_n, gu_i, gu_over, gu_since;

static u32 gw_t, gw_n, gw_cpu, gw_gpu, gw_gw, gw_gpun, gw_fr, gw_hy, gw_hyn;
static float gw_ls, gw_lq, gw_se, gp_se;   /* governor per-frame limit sum / sum of squares -> window standard error (us) */
static u32 gw_met[GL_N], gw_ph[GPH_N], gw_phn;
static u32 gph_avg[GPH_N], gph_have;      /* last window with samples: GPU us per phase */
static u32 gph_r3[GPH_N][3], gph_med3[GPH_N];  /* #1252: 3-sample rolling median per GPU phase */
static u8  gph_r3_i, gph_r3_n;
static u32 gov_c3[3], gov_g3[3], gov_w3[3]; /* #1252: 3-frame rolling median rings for CPU, GPU & GPU-wait */
static u8  gov_c3_i, gov_c3_n, gov_g3_i, gov_g3_n, gov_w3_i, gov_w3_n;
static u32 gw_under;                      /* us spent UNDER / with restore headroom since the last change */
static u32 gw_last_lim = 0xFFFFFFFFu;     /* governor limit of the last chain step (a visible chain must keep gaining) */
static s32 gp_lever = -1;                 /* probe: lever changed at the end of the last window */
static u32 gp_shed, gp_base, gp_start, gp_rmode, gp_cpu0, gp_gpu0;
static u32 gov_r3_push(u32 *ring, u8 *idx, u8 *cnt, u32 v)
{
    u8 i = *idx, n = *cnt;
    ring[i] = v;
    *idx = (u8)(i == 2u ? 0u : i + 1u);
    if (n < 3u) { n++; *cnt = n; }
    if (n == 1u) return v;
    if (n == 2u) return (ring[0] >> 1) + (ring[1] >> 1) + ((ring[0] & ring[1]) & 1u);
    return gov_med3_u32(ring[0], ring[1], ring[2]);
}
/* overlay / tests */
u32 gov_last_cpu, gov_last_gpu, gov_last_lim, gov_last_target, gov_last_bn, gov_last_state;
u32 gov_probes, gov_kept, gov_last_lever = 0xFFu, gov_last_met[GL_N], gov_last_se;

/* governor CPU STAGE -> governor LOSSY CPU LEVERS ("interpolation is good to drop if we are below the frame
 * target; particle limit is a good lever"; 22:37: "ensure all these lossy levers ... reduce when they actually would
 * significantly help towards reaching the framerate ... shape to fit the current workload of the frame"):
 *   CL_IP   RETIRED (dropping interpolation in and out feels very bad): never shed (cl_max 0, not in lr_ord);
 *           its CPU stays metered (gov_cyc_ip -> pf.c PQ_IP, the frame attribution 'interpolation')
 *   CL_PTL  4 steps: particle creation thinned to 3/4, 1/2, 1/3, 1/4 (asm ptl_new_wrap) - vcost 1
 *   CL_TL   4 steps: TICK DETAIL (tick.c): unseen / far animated bipeds + vehicles get their pose every 2nd..4th tick
 *           (per attachment group - vehicle + seated bipeds + carried objects share one rate / phase; visible
 *           = inside a camera cone with a turn margin, evaluated at the tick)
 * Each is METERED (gov_cyc_ptl: particles_update 0x10E7A0; tkd_full[]: node-
 * matrix cycles per visibility / distance class at full rate) -> cl_est = the CPU us per frame the NEXT step removes.
 * A step is taken only CPU-bound and over, and only when its EFFECTIVE gain - min(estimate, CPU - max(GPU, aim)): what
 * the frame can actually lose before the GPU or the target is the limit - is SIGNIFICANT: >= gov_sig_pct % of the
 * target and >= gov_sig_def % of the deficit (lim - aim; 2 / 5: ~2% FPS, more when far over). Best effective gain per visual cost first. Judged the window
 * after (undone when measurably worse, governor ). Restored after gcs_hold UNDER, most visible first, and only when the
 * frame has room for the step's remembered cost (lim + cost <= 85% of the target) - no restore that would go over. */
u32 gov_cs_en = 1, gov_cs_lv, gov_cs_ptl, gov_cs_changes;
#define GOV_AQ  0x80u                     /* gov_allow bit 7 (asm): ADAPTIVE QUALITY on - the lossy CPU levers too */
#define CL_IP   0                         /* retired slot : kept so the CL_* / gov_cl_lv layout does not move */
#define CL_PTL  1
#define CL_TL   2
#define CL_AI   3                         /* governor AI perception detail (tick.c aip_*) */
#define CL_N    4
static const u8 cl_max[CL_N] = { 0, 4, 4, 4 }, cl_vc[CL_N] = { 7, 3, 6, 5 };   /* #1252: impact weights v+g (IP retired, PTL=3, TL=6, AI=5) */
u32 gov_cl_lv[CL_N];                      /* levels (tests / PC) */
u32 gov_cl_est[CL_N];                     /* last window: CPU us / frame the next step would remove (overlay / tests) */
static u32 cl_saved[CL_N][4];             /* (CL_AI included) */             /* estimate when each step was shed = its cost to restore */
u32 gov_cyc_ip, gov_cyc_ptl;              /* asm: TSC of the interpolation work / particle update since the last frame (ip: pf.c PQ_IP only) */
#ifdef TELEM
u32 gov_sig_pct = 2u, gov_sig_def = 5u;  /* significance: % of the target / % of the deficit (PC-pokeable) */
#else
#define gov_sig_pct 2u                    /* #1278 (#136 S1): baked compile-time constants in release/playtest */
#define gov_sig_def 5u
#endif
u32 gov_sig_last, gov_declined;           /* overlay / tests: last significance threshold; lossy steps not worth it */
static u32 gw_cptl, tl_prev[6];
static u32 cm_ptl, cm_tl[6], cm_ai[6], ai_prev[6];       /* us / frame: particles, node matrices per class (full rate) */
static u32 gcs_hold = 2000000u, gcs_rest, gcs_lever, gcs_room, gcs_k = 1u;  /* restore wait; 1 = the last change was a restore (judged next window) */
/* governor /c: a shed is JUDGED the window after: undone when the CPU time got measurably WORSE (> 1% and > 2 standard
 * errors; then no further shed for gcs_shold: 4 s, doubled to 32 s per undone step; a kept step resets it). HW * b30 stock: governor 'kept only if > 2% and 2 sigma better' undid nearly every step (single steps are below the
 * stock-CPU frame noise) -> no gain; keep-everything gave +7% fps with the stage at max all battle. */
static u32 gcs_judge, gcs_cpu0, gcs_shold, gcs_since;
static float gcs_se0;
u32 gov_cs_kept, gov_cs_undone, gov_cs_held;
static void gcs_apply(void)
{
    gov_cs_ptl = gov_cl_lv[CL_PTL]; gov_tl_lv = gov_cl_lv[CL_TL]; gov_ai_lv = gov_cl_lv[CL_AI];
    gov_cs_lv = gov_cl_lv[CL_PTL] + gov_cl_lv[CL_TL] + gov_cl_lv[CL_AI];   /* (0-12: telemetry nibble) */
}
static const u32 cl_keep[5] = { 1000, 750, 500, 333, 250 };   /* particles kept per mille at each thinning level */
static __attribute__((noinline)) u32 cl_share(u32 o, u32 from, u32 to) { return o * (cl_keep[from] - cl_keep[to]) / cl_keep[from]; }   /* the share of o a thinning jump from->to removes */
/* CPU us / frame removed going from level 'from' to 'to' (the meters are measured at the current level) */
static u32 cl_est_ft(u32 i, u32 from, u32 to)
{
    u32 c, e = 0;
    if (to > cl_max[i] || to <= from) return 0;
    if (i == CL_PTL) return (cm_ptl * 1000u / cl_keep[gov_cl_lv[i]]) * (cl_keep[from] - cl_keep[to]) / 1000u;
    for (c = 0; c < 5u; c++) {                                        /* CL_TL / CL_AI: full-rate class cost x (1/div - 1/div') */
        u32 d0 = tkd_div[from][c], d1 = tkd_div[to][c];
        if (d1 > d0) e += (i == CL_AI ? cm_ai[c] : cm_tl[c]) * (d1 - d0) / (d0 * d1);
    }
    return e;
}
static u32 cl_est(u32 i) { return cl_est_ft(i, gov_cl_lv[i], gov_cl_lv[i] + 1u); }
static void cl_save(u32 i, u32 lv, u32 k)   /* remember each shed step's estimate (its cost to restore) */
{
    u32 j;
    for (j = 0; j < k; j++) cl_saved[i][lv + j] = cl_est_ft(i, lv + j, lv + j + 1u);
}
/* ---- LEVER REGISTRY (docs/modules/governor.md: the owner ranks the order; uses this table to choose) -------------
 * Every lever the governor (or a path choice) has -> the frame quantity it is metered by (src/pf_q.h PQ_*; PQ_NONE: only the GPU phases, the CPU part is REST), the GPU phases it relieves
 * (GM_* phase k = marker k -> k+1), its cost type (what it saves: LR_CPU / LR_GPU / LR_MEM; what it may ADD is in 'adds'), its visual
 * impact class (LV_*), and MEASURED GAIN SLOTS filled at runtime: every shed step (gov_start shed, a chain step, a lossy CPU step, a size
 * cut) snapshots the window means; the next window close stores the measured change (baseline - after; > 0 = relieved): total CPU busy,
 * GPU estimate, the lever's own quantity (lr_tab q) - last value + EMA (1/4) + samples. A slot is a measurement, not a verdict: the judge
 * (keep / undo) is unchanged here. Path levers (S-HYB: seam_hyb.c, ; the culler path: governor ) are listed, not driven from here. */
#define LR_CPU   1u
#define LR_GPU   2u
#define LR_MEM   4u
#define LV_NONE  0u                       /* exact / no visible change (path choices, our own CPU work) */
#define LV_LOD   1u                       /* subtle LOD (radius, decals, object detail, AI / tick detail, particles, GEAA edges) */
#define LV_SEEN  2u                       /* visible (resolution, interpolation judder) */
enum { LR_LTRI, LR_RAD, LR_DEC, LR_RES, LR_ODT, LR_GEAA, LR_IP, LR_PTL, LR_TL, LR_AI, LR_SPATH, LR_OPATH, LR_TFILT, LR_N };
#define LR_FGL   0u                       /* family: gl[] lever (idx = GL_*) */
#define LR_FCL   1u                       /* lossy CPU lever (idx = CL_*) */
#define LR_FPATH 2u                       /* path choice (no level; listed only) */
#define GM_FXP_  17
#define GM_POST_ 22
struct lreg { u8 fam, idx, cost, adds, vis, q, q_gpu, rsv; u32 ph; };   /* q / q_gpu: isolated CPU / GPU PQ_* meters (bb-pf-gov enforced); ph = GPU phase mask for legacy stock phases */
const struct lreg lr_tab[LR_N] __attribute__((aligned(4))) = {
    { LR_FGL,   GL_LTRI, LR_CPU,          LR_GPU, LV_NONE, PQ_LCLIP, PQ_NONE,     0, PHB(GM_LGT_) | PHB(GM_SPL_) }, /* light per-draw clip off */
    { LR_FGL,   GL_RAD,  LR_GPU | LR_CPU, 0,      LV_LOD,  PQ_NONE,  PQ_NONE,     0, PHB(GM_LGT_) | PHB(GM_SPL_) },
    { LR_FGL,   GL_DEC,  LR_GPU | LR_CPU, 0,      LV_LOD,  PQ_NONE,  PQ_NONE,     0, PHB(GM_DC1_) | PHB(GM_DC2_) },
    { LR_FGL,   GL_RES,  LR_GPU,          0,      LV_SEEN, PQ_NONE,  PQ_GPU_BUSY, 0, 0x01FFFFFFu },                 /* every phase (pixel share) */
    { LR_FGL,   GL_SHD,  LR_GPU | LR_CPU, 0,      LV_LOD,  PQ_NONE,  PQ_NONE,     0, PHB(GM_OBJ_) | PHB(GM_FLR_) }, /* #1225: object detail (GM_OBJ) + object shadow pass (0x5B710 in GM_FLR) */
    { LR_FGL,   GL_WLDN, LR_GPU,                 0, LV_LOD, 0,       0,           0, PHB(GM_P4_) },                /* #1297 S3 WLDN: Pass 4 bumped->flat cubemap (Visual=4, Gameplay=0) */
    { LR_FCL,   CL_IP,   LR_CPU,          0,      LV_SEEN, PQ_IP,    PQ_NONE,     0, 0 },
    { LR_FCL,   CL_PTL,  LR_CPU | LR_GPU, 0,      LV_LOD,  PQ_FXF,   PQ_PTL_GPU,  0, PHB(GM_FXP_) },
    { LR_FCL,   CL_TL,   LR_CPU,          0,      LV_LOD,  PQ_OBJ,   PQ_NONE,     0, 0 },                           /* tick detail: node matrices */
    { LR_FCL,   CL_AI,   LR_CPU,          0,      LV_LOD,  PQ_AI,    PQ_NONE,     0, 0 },                           /* AI perception detail */
    { LR_FPATH, 0,       LR_CPU,          LR_GPU | LR_MEM, LV_NONE, PQ_SEAM, PQ_SEAM_GPU, 0, 0 },                   /* GEAA S-CPU -> S-HYB */
    { LR_FPATH, 1,       LR_CPU,          LR_GPU, LV_NONE, PQ_CULL,  PQ_CULL_GPU, 0, 0 },                           /* culler CPU -> GPU depth (LR_OPATH) */
    { LR_FGL,   GL_TFILT, LR_GPU,         0,      LV_LOD,  PQ_NONE,  PQ_TFILT_GPU, 0, PHB(GM_SKY_) | PHB(GM_OBJ_) | PHB(GM_BSP1_) | PHB(GM_FLR_) | PHB(GM_SHD_) | PHB(GM_P2_) | PHB(GM_P4_) }, /* #1286/#1381 adaptive texturing */
};
/* v[2] / e[2] = the relief of the lever's OWN measure on the resource it was shed for (lr_own: CPU = its fa buckets, GPU = its
 * phases), PER STEP (a lossy jump of k steps / k); with no own measure, the relief of that resource's total. rsv = that resource (GR_CPU /
 * GR_GPU) | the verdict << 4 (LJ_*). The reachability estimate (gv_reach) uses e[2] x the steps left once n > 0, the priors before. */
struct lgain { s16 v[3], e[3]; u16 n, rsv; };   /* v = last measured relief {CPU busy, GPU estimate, own measure / step} us (+-32 ms), e = EMA 1/4, n = samples */
struct lgain lr_gain[LR_N];               /* frame attribution: levers (xbx peek) */
#ifdef TELEM
u32 lr_ntab = LR_N;
#endif
u32 lr_nstart, lr_njudge;
static s32 lr_cur = -1;
static const u8 lr_gl[GL_N] = { 0xFF, LR_LTRI, LR_RAD, LR_TFILT, LR_DEC, LR_RES, LR_ODT, LR_GEAA };
static const u8 lr_cl[CL_N] = { LR_IP, LR_PTL, LR_TL, LR_AI };
/* #1252/#1286: owner-ratified combined visual + gameplay impact weight (0 = zero-impact, 1..7 = lossy). */
static const u8 lr_imp[LR_N] = { 0u, 5u, 1u, 7u, 3u, 5u, 7u, 3u, 6u, 5u, 0u, 0u, 4u };
/* ---- MEASURED-GAIN JUDGE  ---------------------------------------------------------
 * A shed step is KEPT only when the measure it targets - the lever's own buckets on the resource it was shed for: CPU-bound its fa.c buckets
 * (REST is not a target: it is the remainder), GPU-bound its GPU phases (a fresh sample in the judged window) - dropped by more than the NOISE
 * BAND over the window after it, and the frame limit did not get worse beyond its own noise. Band = max(GJ_ABS, GJ_REL % of the baseline,
 * 2.5 x the measure's window-to-window jitter: pf_jit / gph_jit, EMA of |mean - previous mean|, ~2 sigma of a difference of two windows).
 * Frame noise = max(2 standard errors of the difference, 2.5 x the limit's window jitter gv_ljit, 3 % of the limit: the pre-106b judge's floor). An own measure under
 * GJ_LIVE (or a GPU lever without phase samples) is NOT a measure: the probe judges fall back to the frame (the pre-106b rules, lossy CPU
 * levers: a real CPU drop beyond the noise). Verdicts: LJ_GAIN / LJ_NONE (reverted by the caller) / LJ_DEAD (no own measure: fallback). */
#define GJ_ABS   150u                     /* us */
#define GJ_REL   2u                       /* % (the jitter term carries the measured noise; this covers a jitter not learned yet) */
#define GJ_LIVE  300u                     /* us */
#define LJ_NONE  0u
#define LJ_GAIN  1u
#define LJ_DEAD  2u
static float gov_sqrt(float x);
static __attribute__((noinline)) float gov_noise(float a, float b) { return 2.0f * gov_sqrt(a * a + b * b); }   /* 2 standard errors of a difference */
static __attribute__((noinline)) u32 lr_band(u32 o, u32 j)   /* #1252: bounded judge noise band (never rejects a real >= 10% drop) */
{
    return gov_judge_band(o, j);
}
u32 gov_unr;                              /* the target is out of reach (gv_reach; no visual shed / cut, give back) */
static u16 gph_jit[GPH_N];                /* EMA 1/8 of |phase mean - the previous window's| (us) */
static u32 gph_fresh;                     /* this window brought phase samples */
static u32 gv_ljit, gv_llast, gv_sig;             /* EMA 1/4 of |limit - the previous window's limit| (us), the previous limit, the level signature */
static u32 lr_b0[3], lr_bn, lr_k, lr_bd, lr_lim0, lr_nz0, lr_vid = 0xFFu, lr_vd = LJ_DEAD;
static float lr_se0;
u32 gov_jg_lever = 0xFFu, gov_jg_own, gov_jg_band, gov_jg_vd = LJ_DEAD, gov_jg_lim, gov_jg_nz;   /* readout: the last judged step (LR id, own
                                          * baseline us, band us, verdict, limit before, frame noise us) */
u32 gov_last_lr = 0xFFu;                  /* registry id of the last step / give-back (readout) */
s32 gov_jg_gain;                          /* ... its measured relief per step (own measure, or the bound total when dead) */
PF_CO static u32 lr_own_ok(u32 id, u32 r)          /* #1225: true only when lr_own(id, r) read a fresh sample this window */
{
    if (r == GR_CPU) return lr_tab[id].q ? 1u : (pf_gnw != 0u);
    if (lr_tab[id].q_gpu) return lr_tab[id].q_gpu == PQ_GPU_BUSY ? (pf_gi_n != 0u) : (pf_gnw != 0u);
    return gph_fresh != 0u;
}
static inline u32 tfl_cur_q8(void)
{
    static const u8 an_q8[5] = { 36u, 36u, 58u, 88u, 124u };
    u32 q = (((u32)an_q8[g_tfl_cur.s0] + (u32)an_q8[g_tfl_cur.s1]) >> 1) + (g_tfl_cur.tri ? 18u : 0u);
    static const u8 k_tfl_sub[4] = { 0u, 0u, 18u, 36u };
    u32 sub = (u32)k_tfl_sub[g_tfl_cur.bias_idx & 3u];
    return q > sub ? q - sub : 0u;
}
PF_CO static u32 lr_own(u32 id, u32 r, u32 *jit)   /* the lever's own measure on resource r (us; 3-frame median pf_med3 / gph_med3, #1252) */
{
    u32 i, s = 0, j = 0, m = lr_tab[id].ph, q = lr_tab[id].q, qg = lr_tab[id].q_gpu;
    if (r == GR_CPU) {
        if (q) { *jit = pf_jit[q]; return gov_pf_n ? pf_med3[q] : pf_mean[q]; }
        if (pf_gnw) {
            for (i = 0; m; i++, m >>= 1)
                if (m & 1u) s += pf_wph_cpu[i];
        }
        *jit = s / 6u;
        return s;
    }
    if (qg == PQ_TFILT_GPU) {
        u32 ph = 0u;
        if (gph_r3_n || gph_have) {
            for (i = 0u; m; i++, m >>= 1)
                if (m & 1u) ph += gph_r3_n ? gph_med3[i] : gph_avg[i];
        }
        s = (ph * tfl_cur_q8()) >> 8;
        *jit = s >> 3;
        return s;
    }
    if (qg) {
        s = pf_mean[qg];
        if (gov_pf_n && pf_med3[qg]) s = pf_med3[qg];
        *jit = (qg == PQ_GPU_BUSY) ? gv_ljit : (s / 6u);
        return s;
    }
    if (gph_r3_n || gph_have) {
        for (i = 0; m; i++, m >>= 1)
            if (m & 1u) { s += gph_r3_n ? gph_med3[i] : gph_avg[i]; j += gph_jit[i]; }
    }
    *jit = j; return s;
}
PF_CO static __attribute__((noinline)) void lr_start(u32 id, u32 cpu, u32 gpu, u32 k)   /* a shed step (k steps) was applied at this window close: the baseline */
{
    u32 j, o, b;
    if (id >= LR_N) return;
    lr_cur = (s32)id; gov_last_lr = id; lr_bn = gov_last_bn; lr_k = k ? k : 1u; lr_b0[0] = cpu; lr_b0[1] = gpu; lr_nstart++;
    o = lr_own(id, lr_bn, &j);
    lr_b0[2] = o >= GJ_LIVE && lr_own_ok(id, lr_bn) ? o : 0u;
    lr_bd = lr_band(o, j);
    lr_lim0 = gov_last_lim; b = gv_ljit * 5u / 2u; lr_nz0 = b > gov_last_lim * 3u / 100u ? b : gov_last_lim * 3u / 100u; lr_se0 = gw_se;
    gph_r3_i = gph_r3_n = 0u;            /* #1252: flush pre-step GPU phase median so post-step judgment never reads stale pre-step samples */
}
PF_CO static void lr_put(u32 id, const s32 *v, u32 r, u32 vd)   /* store a measured relief {CPU, GPU, own / step} + verdict in lever id's slot */
{
    struct lgain *G = &lr_gain[id];
    u32 k;
    for (k = 0; k < 3u; k++) {
        s32 x = v[k];
        if (x > 32767) x = 32767;
        if (x < -32767) x = -32767;
        G->v[k] = (s16)x; G->e[k] = (s16)(G->n ? G->e[k] + (x - G->e[k]) / 4 : x);
    }
    G->rsv = (u16)(r | vd << 4);
    if (G->n < 0xFFFFu) G->n++;
}
PF_CO static void lr_judge(u32 cpu, u32 gpu, u32 lim)    /* the window after it closed (before any new decision): measure + verdict */
{
    u32 o, j, nz;
    s32 v[3];
    if (lr_cur < 0) return;
    lr_vid = (u32)lr_cur; lr_cur = -1; lr_njudge++;
    o = lr_own(lr_vid, lr_bn, &j);
    nz = (u32)gov_noise(lr_se0, gw_se); if (nz < lr_nz0) nz = lr_nz0;
    v[0] = (s32)lr_b0[0] - (s32)cpu; v[1] = gpu && lr_b0[1] ? (s32)lr_b0[1] - (s32)gpu : 0;
    if (lr_b0[2] && lr_own_ok(lr_vid, lr_bn)) { v[2] = (s32)lr_b0[2] - (s32)o; lr_vd = v[2] > (s32)lr_bd && lim <= lr_lim0 + nz ? LJ_GAIN : LJ_NONE; }
    else { v[2] = v[lr_bn - 1u]; lr_vd = LJ_DEAD; }
    v[2] /= (s32)lr_k;
    gov_jg_lever = lr_vid; gov_jg_own = lr_b0[2]; gov_jg_band = lr_bd; gov_jg_vd = lr_vd; gov_jg_gain = v[2]; gov_jg_lim = lr_lim0; gov_jg_nz = nz;
    lr_put(lr_vid, v, lr_bn, lr_vd);
}
/* the PROVEN gain per step of lever id on resource r (us): its last judged step on r was a gain -> the measured relief replaces the
 * prediction; 0 = not proven (the prior is used; a step proven NOT to help was reverted and its hold keeps it off, then the prior is tried again) */
PF_CO static u32 lr_pv(u32 id, u32 r) { const struct lgain *G = &lr_gain[id]; return G->rsv == (r | LJ_GAIN << 4) && G->e[2] > 0 ? (u32)G->e[2] : 0u; }
/* the significance threshold for a lossy step at this limit */
static u32 gov_sig(u32 lim, u32 target_us)
{
    u32 aim = target_us * 92u / 100u, a = target_us * gov_sig_pct / 100u, b = lim > aim ? (lim - aim) * gov_sig_def / 100u : 0u;
    return gov_sig_last = a > b ? a : b;
}
/* what the frame can lose on the bottleneck side before the other side or the aim limits it (both near: half credit) */
static u32 gov_room(u32 side, u32 other, u32 target_us)
{
    u32 aim = target_us * 92u / 100u, floor_ = other > aim ? other : aim;
    if (side <= aim) return 0;
    if (other > aim && other * 100u >= side * 95u) return (side - aim) / 2u;   /* both over: the other side is next */
    return gov_sub(side, floor_);
}
/* the EFFECTIVE saving of a step predicted to save e us on the bound side bn - what the frame can lose before the other side / the
 * aim limits it (the critical path; lim includes active_fr = cpu + gw for serialized GPU stalls, #1252) - if significant, else 0 */
PF_CO static u32 lr_eff(u32 e, u32 bn, u32 lim, u32 cpu, u32 gpu, u32 tgt)
{
    u32 side = bn == GR_CPU ? (lim > cpu ? lim : cpu) : (lim > gpu ? lim : gpu);
    u32 other = bn == GR_CPU ? gpu : cpu;
    u32 room = gov_room(side, other, tgt);
    if (e > room) e = room;
    return e >= gov_sig(lim, tgt) ? e : 0u;
}
static void gov_wins(u32 *hold) { *hold *= 2u; if (*hold > 3000000u) *hold = 3000000u; }   /* #1252: cap holdback at 3 s (was 16 s) */
/* governor GPU visual levers - estimated GPU us the next step removes: linked phase x the step's share x a learned
 * correction (glr: observed / estimated GPU gain of judged probes; drifts back to 1 so a changed scene is retried) */
static float glr[GL_N] __attribute__((aligned(4))) = { 1, 1, 1, 1, 1, 1, 1, 1 };
static u32 gp_est0;
#define GL_SVN   10u                      /* #1341: covers GL_TFILT max==9 without truncating saved gains */
static u32 gl_svd[GL_N][GL_SVN];          /* remembered gain of each kept GPU-lever step (its cost to restore) */
static u8  gv_tfl_k;                      /* #1341: planned multi-rung jump size (1..4) for GL_TFILT probes */
static u32 gl_svd_last(u32 i)             /* the remembered gain of lever i's last kept step (gov_lv[i] >= 1) */
{
    u32 k = gov_lv[i] - 1u;
    return gl_svd[i][k < GL_SVN ? k : GL_SVN - 1u];
}
static u32 gov_phase_us(const struct glever *L)
{
    u32 i, s = 0, m = L->phases & ((1u << GPH_N) - 1u);
    for (i = 0; m; i++, m >>= 1)
        if (m & 1u) s += gph_r3_n ? gph_med3[i] : gph_avg[i];
    return s;
}
u32 gov_omni;                             /* asm (43_lights): omni light passes drawn (not culled) since the window began */
u32 gov_oarea, gov_sarea;                 /* ... and the screen area (1024 = the viewport) of the omni / of the spot passes */
static u32 gw_omni, gw_oarea, gw_sarea;   /* ... in the last closed window. The radius scales OMNI lights only (spot lights never) */
/* the OMNI share of the dynamic/specular light phases (uses live frame counts before first 0.5 s window closes) */
static u32 gov_omni_us(u32 i)
{
    u32 ph = gov_phase_us(&gl[i]);
    u32 oa = gw_omni ? gw_oarea : gov_oarea;
    u32 sa = gw_omni ? gw_sarea : gov_sarea;
    u32 t = oa + sa;
    return t ? (u32)((float)ph * (float)oa / (float)t) : 0u;
}
static float gl_radf(u32 lv)              /* the share of the omni light cost the radius step lv -> lv + 1 removes (area) */
{
    float a = (8.0f - (float)lv) / 8.0f, b = (7.0f - (float)lv) / 8.0f;
    return a > 0.0f ? 1.0f - (b * b) / (a * a) : 0.0f;
}
static u32 gl_tfilt_est(u32 lv, u32 k)
{
    u32 nxt = lv + k;
    u32 ph, dcost;
    if (nxt >= TFL_RUNG_COUNT) nxt = TFL_RUNG_COUNT - 1u;
    ph = gov_phase_us(&gl[GL_TFILT]);
    dcost = (u32)(g_tfl_cost_q8[lv] - g_tfl_cost_q8[nxt]);
    return (u32)((float)((ph * dcost) >> 8) * glr[GL_TFILT]);
}
static u8 gl_tfilt_pick_k(u32 lv, u32 mx, u32 need_us, u32 sig_us)
{
    u32 rem = mx > lv ? mx - lv : 0u;
    u32 cap = rem < 4u ? rem : 4u;
    u32 k;
    for (k = 1u; k < cap; k++) {
        u32 est = gl_tfilt_est(lv, k);
        if (est >= sig_us && est >= need_us) return (u8)k;
    }
    return (u8)cap;
}
static u32 gov_gpu_est(u32 i)
{
    const struct glever *L = &gl[i];
    u32 ph, lv = gov_lv[i];
    float f;
    if (lv >= L->max) return 0;
    if (i == GL_TFILT) {
        u32 k = gv_tfl_k ? (u32)gv_tfl_k : 1u;
        return gl_tfilt_est(lv, k);
    }
    if (i == GL_RAD) {
        if (!gw_omni && !gov_omni) return 0u;   /* #1252: no omni lights drawn -> 0 saving (never blame spot lights) */
        ph = gov_omni_us(i);
        f = gl_radf(lv);
    } else if (i == GL_DEC) {
        ph = gov_phase_us(L);
        f = 0.25f;
    } else if (i == GL_WLDN) {
        ph = gov_phase_us(L);
        f = 0.45f;                        /* #1297 S3: -16.4 ms measured on a10_owner1 1080i */
    } else {
        ph = gov_phase_us(L);
        f = 0.08f;                        /* GL_SHD (object detail / shadow LOD) */
    }
    return (u32)((float)ph * f * glr[i]);
}
PF_CO static u32 gl_pred(u32 i) { u32 p = lr_pv(lr_gl[i], GR_GPU); return p ? p : gov_gpu_est(i); }   /* #1252: true single-step saving (proven or predicted) */
static u8 gl_nog[GL_N];
static u32 gov_can_rest(u32 i) { const struct glever *L = &gl[i]; return L->kind != GK_RES && (gov_allow & GBIT(i)) && gov_lv[i] && L->since_dn >= L->hold_dn; }
static u32 gov_can_shed(u32 i) { const struct glever *L = &gl[i]; return (gov_allow & GBIT(i)) && gov_lv[i] < L->max && L->since_up >= L->hold_up; }

/* ---- GEAA: reserved lever slot + the S-HYB hook (#1093 Phase 1) -----------------------------------------------------
 * The GEAA adaptive shedding lever (GL_SEAM / GK_SB) is removed: GL_SEAM is a GK_NONE reserved slot (max 0, never allowed,
 * level 0), so GL_N == 8, the lever registry / plan rows and the TL_VER 5 wire layout stay intact and lr_can / lr_left /
 * the rank walk simply never step it. The S-HYB offload hooks below are untouched.
 * Hybrid hook (item 2): with ADAPTIVE QUALITY off, a CPU-bound window over the target while SEAM draws is a window that would use the
 * S-HYB path (no visual change): gov_seam_hyw = 1 for it, gov_seam_hyf counts its frames. seam_hyb_path (seam_hyb.c) picks the path
 * every window (AQ off: CPU-bound -> S-HYB, GPU-bound -> S-CPU; AQ on: the design 4.3 minimum of max(CPU, GPU) with 10 % / 0.5 ms hysteresis;
 * two-window confirmation / dwell, ) and gov_seam_path is the path in use; while a switch is pending or converting (seam_hyb_pend) no lever steps.
 * "SEAM draws" freshness: seam_frame_begin (seam.c) stamps gov_seam_fn = gov_pf_n each frame it runs. */
#define SEAM_PATH_CPU 0u
#define SEAM_PATH_HYB 1u                  /* S-HYB (seam_hyb.c) */
static u32 seam_hyb_path(u32 aq, u32 over, u32 under, u32 cpu, u32 gpu, u32 tgt, u32 nfr);   /* (seam_hyb.c): the SEAM path for the window */
extern u32 seam_hyb_pend;                 /* seam_hyb.c: a path switch pending / converting: no lever steps first (no visual change before any shed) */
static u32 gw_nlast;                      /* the frames of the window just closed */
u32 gov_seam_fn;                          /* seam.c writes: gov_pf_n of the last seam_frame_begin (SEAM drawing) */
u32 gov_seam_hyw, gov_seam_hyf, gov_seam_path;   /* hybrid hook: this window would use S-HYB, frames counted, the path in use (SEAM_PATH_*) */
#define GR_PANIC 115u                     /* governor % of the target above which policy 2 decides on this frame alone (the
                                           * Resolution is always last, after the discrete levers) */
PF_CO static u32 lr_can(u32 id, u32 bn, u32 lim, u32 cpu, u32 gpu, u32 tgt);
/* #1252: returns 1 only if a discrete/lossy GPU lever currently outscores GL_RES
 * on expected_bottleneck_us_saved / impact_weight (used by policy 2 gu_frame). */
PF_CO static u32 gov_better_gpu_lever(void)
{
    u32 i, rsc = lr_can(LR_RES, GR_GPU, gov_last_lim, gov_last_cpu, gov_last_gpu, gov_last_target);
    for (i = 0u; i < LR_N; i++) {
        if (i == LR_RES) continue;
        if (lr_can(i, GR_GPU, gov_last_lim, gov_last_cpu, gov_last_gpu, gov_last_target) > rsc) return 1u;
    }
    return 0u;
}

/* ---- governor resolution lever ---- */
static u32 gr_on(void) { return (gov_allow & GBIT(GL_RES)) && gov_res_steps && gov_res_maxH >= 360u; }
static float gr_p(u32 lv)                 /* pixels at level lv / pixels at max (W ~ H: 16:9 kept) */
{
    float h = (float)(gov_res_maxH - (lv > gov_res_steps ? gov_res_steps : lv) * GR_STEP) / (float)gov_res_maxH;
    return h * h;
}
/* governor the UPSCALE is part of the GPU time below the max size (Hardware: b30, flip present: ~2.4 ms region copy at
 * 468 + ~5 ms full-screen stretch; 0 at the max). Model: hy(p) = gr_hyf + GR_HYV p, gr_hyf learned from gov_hy_us. So
 * the first step down costs ~8 ms - the governor only leaves the max size when the pixels saved pay for it. */
#define GR_HYV   6000.0f
static float gr_hyf = 5000.0f, gr_hynow;  /* fixed part (us); window mean of the measured upscale */
static float gr_hy(u32 lv) { return lv ? gr_hyf + GR_HYV * gr_p(lv) : 0.0f; }
static float gr_scene(u32 g, u32 lv)     /* the GPU time without our upscale */
{
    float s = (float)g - (lv ? (gr_hynow > 0.0f ? gr_hynow : gr_hy(lv)) : 0.0f);
    return s > (float)g * 0.2f ? s : (float)g * 0.2f;
}
/* GPU time at lv_to from a stored scene time measured at lv_from (the upscale from the model) */
static float gr_predict_s(float s, u32 lv_from, u32 lv_to)
{
    float p0 = gr_p(lv_from), p1 = gr_p(lv_to), f = gr_F * p0 / (gr_F * p0 + 1.0f - gr_F);   /* pixel share now */
    return s * (1.0f - f + f * p1 / p0) + gr_hy(lv_to);
}
static float gr_predict(u32 g, u32 lv_from, u32 lv_to)  /* GPU time at lv_to from g measured at lv_from */
{
    return gr_predict_s(gr_scene(g, lv_from), lv_from, lv_to);
}
/* the size level in use (governor-owned; legacy policy 0/3 dyn_tick pruned in #1263) */
static u32 gr_lvnow(void) { return gov_lv[GL_RES]; }
static void gr_hpush(u32 g)               /* per window, after gr_hynow: this window's scene time + level */
{
    u32 i, lv = gr_lvnow();
    if (!g) return;
    for (i = GR_HN - 1u; i; i--) { gr_hs[i] = gr_hs[i - 1u]; gr_hl[i] = gr_hl[i - 1u]; }
    gr_hs[0] = (u32)gr_scene(g, lv); gr_hl[0] = lv;
    if (gr_hn < GR_HN) gr_hn++;
}
/* the smoothed GPU time at the current size: median of 3; with 2 windows the lower (dir < 0: a cut must be confirmed
 * by both) or the higher (dir > 0: so must a climb); 1 window: 0 (no decision yet) */
static u32 gr_med(s32 dir)
{
    u32 lv = gr_lvnow(), i; float v[GR_HN], t;
    for (i = 0; i < gr_hn; i++) v[i] = gr_predict_s((float)gr_hs[i], gr_hl[i], lv);
    if (gr_hn < 2u) return 0;
    if (v[0] > v[1]) { t = v[0]; v[0] = v[1]; v[1] = t; }
    if (gr_hn == 2u) return (u32)(dir < 0 ? v[0] : v[1]);
    if (v[2] < v[0]) return (u32)v[0];
    return (u32)(v[2] > v[1] ? v[1] : v[2]);
}
static void gr_set(u32 lv, s32 dir, u32 g, u32 bn, u32 state)
{
    gr_dir = dir; gr_g0 = (u32)gr_scene(g, gov_lv[GL_RES]); gr_bn0 = bn; gr_lv0 = gov_lv[GL_RES];
    gov_lv[GL_RES] = lv; gr_since = 0; gov_res_changes++;
    if (dir < 0) lr_start(LR_RES, gov_last_cpu, g, 1);      /* a size cut */
    gov_last_state = state; gov_last_lever = GL_RES;
}
/* the window after a size change: learn F; undo a step up that made it over. 1 = undone (window used) */
static u32 gr_judge(u32 g, u32 bn, u32 over)
{
    s32 d = gr_dir; gr_dir = 0;
    if (!d) return 0;
    if (g && gr_g0 && bn == GR_GPU && gr_bn0 == GR_GPU) {
        float p0 = gr_p(gr_lv0), p1 = gr_p(gov_lv[GL_RES]), dp = p0 - p1;
        float s0 = (float)gr_g0, s1 = gr_scene(g, gov_lv[GL_RES]);   /* gr_g0 = scene time before (gr_set) */
        if (dp > 0.04f || dp < -0.04f) {
            float b = (s0 - s1) / dp, a = s0 - b * p0, F;
            if (b > 0.0f) {
                F = a > 0.0f ? b / (a + b) : 0.95f;
                if (F < 0.15f) F = 0.15f;
                if (F > 0.95f) F = 0.95f;
                gr_F = 0.6f * gr_F + 0.4f * F;
            }
        }
    }
    gov_res_F = (u32)(gr_F * 1000.0f);
    if (d > 0) {
        /* undone only when the GPU is shown to limit the frame (evidence), back to the size before; no back-off
         * (the F learned above makes the next prediction for that size honest; the next climb waits GR_CONF windows) */
        if (over && bn == GR_GPU && gov_gpu_lim && gr_lv0 > gov_lv[GL_RES] && gr_lv0 <= gov_res_steps) {
            gr_set(gr_lv0, 0, g, bn, 11); gr_dir = 0;
            return 1;
        }
    }
    return 0;
}
/* policy 2, every frame: frame-history controller (no model; size ~ sqrt(aim / GPU time), Unreal's shape) */
static void gu_frame(u32 cpu, u32 g, u32 target_us, u32 probing)
{
    u32 lv = gov_lv[GL_RES], i, sum = 0, n;
    float aim = (float)target_us * (float)(100u - GU_HEAD) / 100.0f, avg;
    if (!gr_on() || gov_policy != 2u || !g) return;
    gu_h[gu_i] = g; gu_i = (gu_i + 1u) % GU_HIST; if (gu_n < GU_HIST) gu_n++;
    gu_since++;
    gu_over = (g * 100u > target_us * 98u && g > cpu + cpu / 10u) ? gu_over + 1u : 0u;
    if (gu_over >= 3u && g * 100u > target_us * GR_PANIC) avg = (float)g;   /* panic: this frame decides, now */
    else {
        if (gu_since < GU_PER || probing) return;
        for (i = 0; i < gu_n; i++) sum += gu_h[i];
        avg = (float)sum / (float)gu_n;
        if (g < cpu && (float)cpu * 0.9f > aim) aim = (float)cpu * 0.9f;   /* CPU-bound: the GPU may use the CPU's time */
    }
    /* governor the largest size whose predicted time (scene x pixels + upscale) fits the aim */
    for (n = 0; n < gov_res_steps; n++) if (gr_predict((u32)avg, lv, n) <= aim) break;
    if (n + 1u < lv && (n || g >= cpu)) n = lv - 1u;         /* up: one step per period (CPU-bound: straight to the
                                                                * max size is allowed - the upscale goes away there) */
    if (n == lv) { gu_since = 0; return; }
    if (n > lv) {                                            /* policy 2 cuts follow the same evidence gate */
        if (!gov_gpu_lim) { gu_since = 0; return; }          /* and step bound as policy 1 (gr_cut_to) */
        if (n > lv + (lv ? GR_MAXSTEP : GR_MAXOFF)) n = lv + (lv ? GR_MAXSTEP : GR_MAXOFF);
    }
    if (n > lv && gov_better_gpu_lever()) { gu_since = 0; return; }   /* #1252: yield only if another GPU lever outscores GL_RES */
    gov_lv[GL_RES] = n; gov_res_changes++; gu_since = 0; gu_over = 0;
    if (avg > aim) { gu_n = 0; gu_i = 0; }                  /* down: the history is stale */
}

/* THE cut rule for every resolution move down (gr_down, both load-balance paths, policy 2): GPU-limit
 * evidence, GR_CONF windows at this size, the smoothed estimate (+ add: GPU us a CPU shed is predicted to add) over
 * 92% of the target, toward GR_AIM, at most GR_MAXSTEP steps (GR_MAXOFF off the max). Returns the level to go to (the
 * current one = no cut); *gm = the GPU time it decided on. */
static __attribute__((noinline)) u32 gr_cut_n(u32 g, u32 lv, float aim)   /* the first level the model puts at the aim, bounded (GR_MAXSTEP; GR_MAXOFF off the max) */
{
    u32 n;
    for (n = lv + 1u; n < gov_res_steps && n < lv + (lv ? GR_MAXSTEP : GR_MAXOFF); n++)
        if (gr_predict(g, lv, n) <= aim) break;
    return n;
}
static u32 gr_cut_to(u32 add, u32 target_us, u32 *gm)
{
    u32 lv = gov_lv[GL_RES], g;
    float aim = (float)target_us * (float)GR_AIM / 100.0f;
    if (!gr_on() || lv >= gov_res_steps || !gov_gpu_lim || gr_since < GR_CONF) return lv;
    g = gr_med(-1);
    if (!g) return lv;
    g += add; *gm = g;
    if (g * 100u <= target_us * 92u) return lv;
    return gr_cut_n(g, lv, aim);
}
/* GPU-bound and over: toward the size the model puts at GR_AIM of the target (gr_cut_to), if the frame gains */
static u32 gr_down(u32 g, u32 cpu, u32 bn, u32 target_us)
{
    u32 lv = gov_lv[GL_RES], n, lim, after, gm = 0;
    float pr;
    if (!gr_on() || gov_policy != 1u || !g) return 0;
    n = gr_cut_to(0, target_us, &gm);
    if (n == lv) return 0;
    lim = gm > cpu ? gm : cpu;
    /* governor only when the frame actually gets faster by a significant amount (the CPU may be the next limit) */
    pr = gr_predict(gm, lv, n); after = (u32)pr > cpu ? (u32)pr : cpu;
    if (after >= lim || lim - after < gov_sig(lim, target_us)) { gov_declined++; return 0; }
    gr_set(n, -1, gm, bn, 9);
    return 1;
}
/* room for one step finer? (under the aim, or CPU-bound with the GPU idle part of the frame) */
static u32 gr_up(u32 g, u32 cpu, u32 bn, u32 target_us)
{
    u32 lv = gov_lv[GL_RES], n, to;
    float cap;
    if (!gr_on() || gov_policy != 1u || !lv || !g) return 0;
    /* same pace as down - the smoothed estimate, GR_CONF windows at this size, up to GR_MAXSTEP steps to the
     * finest size the model puts under gov_res_up (CPU-bound: under 90% of the CPU time - free quality); never while
     * the window shows the GPU limiting the frame */
    if (gov_gpu_lim || gr_since < GR_CONF) return 0;
    g = gr_med(1);
    if (!g) return 0;
    cap = (float)target_us * (float)gov_res_up / 100.0f;
    if (bn == GR_CPU && (float)cpu * 0.9f > cap) cap = (float)cpu * 0.9f;
    to = lv;
    for (n = lv; n-- > 0u && lv - n <= GR_MAXSTEP; )
        if (gr_predict(g, lv, n) <= cap) to = n; else break;
    if (to == lv && lv <= GR_MAXOFF && gr_predict(g, lv, 0u) <= cap) to = 0u;   /* governor the max size has no upscale - it can fit when
                                                              * one step up does not (<= GR_MAXOFF steps) */
    if (to == lv) return 0;
    gr_set(to, 1, g, bn, 10);
    return 1;
}

static float gov_sqrt(float x)
{
    float r = x > 1.0f ? x * 0.5f : 1.0f; u32 k;
    if (x <= 0.0f) return 0.0f;
    for (k = 0; k < 12; k++) r = 0.5f * (r + x / r);
    return r;
}
static void gov_start(s32 i, u32 shed, u32 rmode, u32 lim, u32 cpu, u32 gpu, u32 state)
{
    struct glever *L = &gl[i];
    u32 k = 1u;
    gp_start = gov_lv[i];
    if (shed) {
        if (i == GL_TFILT && gv_tfl_k > 1u) {
            u32 rem = L->max > gov_lv[i] ? L->max - gov_lv[i] : 1u;
            k = (u32)gv_tfl_k < rem ? (u32)gv_tfl_k : rem;
        }
        gov_lv[i] += k; L->since_up = 0;
    } else {
        gov_lv[i]--; L->since_dn = 0;
        if (L->kind == GK_CPU) L->cpu_sv = gov_lv[i] ? L->cpu_sv - L->cpu_sv / (gov_lv[i] + 1u) : 0;   /* one step's share back */
    }
    gw_last_lim = 0xFFFFFFFFu;
    gp_lever = i; gp_shed = shed; gp_rmode = rmode; gp_base = lim; gp_cpu0 = cpu; gp_gpu0 = gpu; gp_se = gw_se;
    gov_probes++; gov_last_state = state; gov_last_lever = (u32)i;
    if (shed) lr_start(lr_gl[i], cpu, gpu, k);
}

/* ---- LEVER ORDER, RESOURCE-AWARE SELECTION, REACHABILITY (docs/modules/governor.md) -----
 * ORDER: lr_ord = one row per registry lever, rank << 4 | LR id - THE table the owner ranks (writable: an xbx poke tries a ranking live;
 * rows with an id >= LR_N are skipped). Over the target and in reach, the ranks are walked in order (gv_pick); inside a rank, among the levers
 * that relieve the BOUND resource (lr_tab cost & GR_CPU / GR_GPU: the same bits) and can take a step now (lr_can: the pre-106b eligibility,
 * holds and significance tests per family), the one whose OWN bucket on that resource is the largest (CPU: its fa buckets, GPU: its phases;
 * no live bucket: its gain estimate) goes; ties = row order. The ranking (one table
 * serves both: the GPU-only levers - decals, radius, object detail, size - never step CPU-bound, the CPU-only ones - AI, tick - never GPU-bound):
 *   rank 0 no visual cost: the path choices (S-HYB: seam_hyb_path every window + seam_hyb_pend, which holds every shed while a switch is
 *          pending - so a path always goes before a visual step; the culler path: not wired, governor M5), the light per-draw clip (only
 *          CPU-bound with GPU headroom for the fill it adds: lr_can);
 *   rank 1 (reserved) the low-res FX / transparency layer; rank 2 GEAA (reserved since #1093: never steps); rank 3 decal LOD;
 *   rank 4 particles (both sides) + AI / tick detail (CPU) by the largest bucket; rank 5 light radius; rank 6 (reserved) camo / reflection
 *   resolution; rank 7 object detail; rank 8 the resolution, always last (GPU-bound, only when no other GPU lever would help: gov_gpu_lever_left).
 *   PREDICTED, THEN PROVEN: a lever steps only when its step is predicted to move the frame toward the target - the saving on the
 *   bound side (its own bucket / phases x the step's share; once a step on that side was judged a gain, the MEASURED gain per step, lr_pv),
 *   clipped to what the frame can lose before the other side or the aim limits it (gov_room: the critical path), significant (lr_eff);
 *   otherwise it is skipped and the walk goes on. A step proven not to help is reverted and held (the doubling holds, as before).
 *   Interpolation (LR_IP) is NOT in the walk (owner: dropping in and out feels very bad): never shed; its cost stays metered (pf.c PQ_IP).
 * REACHABILITY (gv_reach, every window): the best reachable limit = max(CPU - what the CPU levers left can still give, GPU - the same for the
 * GPU levers), each lever's part = its MEASURED gain per step (lr_gain e[2] on that resource) x the steps left, else its prior (lossy: the
 * meters, cl_est_ft; GPU levers: the phase estimate x steps; GEAA: its own bucket / (max + 1) per step; the light clip: its meter; the size:
 * the model at the smallest size). A side with a lever that has no estimate (no phase samples yet) is not judged (0 = may be reachable).
 * Out of reach (over and the best reachable limit > GV_UNR % of the target for GV_CONFU windows - the GPU side on the median of 3 window
 * estimates, and only while the evidence says the GPU holds the frame back (gov_gpu_lim; else that side is not judged): HW windows
 * swing +-45 % -; back in reach < GV_BACK % or not over for GV_CONF windows): no visual step is shed (rank walk: LV_NONE levers only, no GEAA re-verify / forced GEAA / resolution panic or cut), and
 * the visual steps are GIVEN BACK, one per window (resolution first, then the most visible discrete lever, then the lossy CPU levers), so the
 * frame settles at the best state it can reach without visual cost. While the test is counting towards out of reach no visual step is
 * shed either (a walk it would have to give back) (Hardware: b30_battle 733 MHz: CPU 45-53 ms vs GPU 20 ms at 33.3). */
#define LR_RK(r, id) (u8)((r) << 4 | (id))
u8 lr_ord[LR_N] = { LR_RK(0, LR_SPATH), LR_RK(0, LR_OPATH), LR_RK(0, LR_LTRI), LR_RK(3, LR_DEC), LR_RK(4, LR_PTL),
                    LR_RK(4, LR_AI), LR_RK(4, LR_TL), LR_RK(5, LR_RAD), LR_RK(6, LR_TFILT), LR_RK(6, LR_GEAA), LR_RK(7, LR_ODT), LR_RK(8, LR_RES), 0xFFu };
u32 gov_unr_n, gov_reach, gov_reach_c, gov_reach_g;   /* #1252: retired out-of-reach telemetry slots kept zeroed for ABI/peek compat */
static u32 gv_any;
static u8 gv_kl[CL_N];                    /* lr_can: the lossy jump (steps) found for each lossy lever */
static u32 gf_mask;                       /* levers the fast plan in progress has finished with (lr_can: 0) */
static u8  gf_in_plan;                    /* #1252: 1 while gf_plan is scoring candidates (no GR_CONF wait for GL_RES) */
/* #1252: algorithmic efficiency score for lever id on bound resource bn:
 * expected_bottleneck_us_saved / impact_weight (gov_shed_score). Returns 0 when
 * ineligible or not significant; zero-impact levers always outrank lossy levers.
 * Never refuses shedding when target is unreachable (owner policy: always get as close to target as possible). */
PF_CO static u32 lr_can(u32 id, u32 bn, u32 lim, u32 cpu, u32 gpu, u32 tgt)
{
    const struct lreg *R = &lr_tab[id];
    u32 i = R->idx, e = 0, j, o = 0, k;
    if (!(R->cost & bn) || (gf_mask >> id & 1u)) return 0;
    if (R->fam == LR_FCL) {
        u32 lv = gov_cl_lv[i];
        if (!gov_cs_en || !(gov_allow & GOV_AQ) || lim * 100u <= tgt * 92u || gcs_since < gcs_shold || lv >= cl_max[i]) return 0;
        gv_any = 1; o = lr_own(id, bn, &j);
        for (k = 1u; lv + k <= cl_max[i]; k++) {
            e = bn == GR_CPU ? cl_est_ft(i, lv, lv + k) : cl_share(o, lv, lv + k);
            if ((e = lr_eff(e, bn, lim, cpu, gpu, tgt))) break;
        }
        if (lv + k > cl_max[i]) return 0;
        gv_kl[i] = (u8)k;
    } else if (R->fam == LR_FGL) {
        const struct glever *L = &gl[i];
        if (L->kind == GK_CPU) {
            u32 st = gov_last_met[i], c1 = gov_sub(cpu, st), g1 = gpu + st * L->gpu_pm / 1000u;
            if (!gov_can_shed(i)) return 0;
            if (!gpu || g1 >= c1 || lim - c1 < gov_sig(lim, tgt)) { gov_declined++; return 0; }
            e = gov_sub(lim, c1);
        } else if (L->kind == GK_GPU) {
            if (bn != GR_GPU || !gov_can_shed(i) || !gph_have) return 0;
            gv_any = 1;
            if (i == GL_TFILT)
                gv_tfl_k = gl_tfilt_pick_k(gov_lv[i], L->max, gov_sub(lim, tgt * 88u / 100u), gov_sig(lim, tgt));
            if (!(e = lr_eff(gl_pred(i), bn, lim, cpu, gpu, tgt))) return 0;
        } else if (L->kind == GK_RES) {
            u32 lv = gov_lv[GL_RES], n, gm = gpu;
            float pr;
            if (bn != GR_GPU || !gr_on() || lv >= gov_res_steps || !gpu) return 0;
            if (gf_in_plan) {
                n = gr_cut_n(gpu, lv, (float)tgt * (float)GR_AIM / 100.0f);
            } else {
                n = gr_cut_to(0, tgt, &gm);
            }
            if (n <= lv) return 0;
            pr = gr_predict(gm, lv, n);
            if ((u32)pr >= gm) return 0;
            if (!(e = lr_eff(gm - (u32)pr, bn, lim, cpu, gpu, tgt))) return 0;
        } else return 0;
    } else return 0;
    return gov_shed_score(e, (u32)lr_imp[id]);
}
PF_CO static s32 gv_pick(u32 bn, u32 lim, u32 cpu, u32 gpu, u32 tgt)
{
    u32 n, id, sc, bs = 0;
    s32 b = -1;
    gv_any = 0;
    for (n = 0; n < LR_N; n++) {
        id = lr_ord[n] & 15u;
        if (id >= LR_N) continue;
        if ((sc = lr_can(id, bn, lim, cpu, gpu, tgt)) > bs) { bs = sc; b = (s32)id; }
    }
    return b;
}
PF_CO static __attribute__((noinline)) u32 gv_go(u32 id, u32 bn, u32 lim, u32 cpu, u32 gpu, u32 tgt)   /* the step of lever id (lr_can said yes); 0 = declined after all */
{
    u32 i = lr_tab[id].idx;
    if (lr_tab[id].fam == LR_FCL) {
        u32 k = gv_kl[i];
        cl_save(i, gov_cl_lv[i], k);
        gov_cl_lv[i] += k; gcs_lever = i; gcs_k = k; gcs_apply(); gov_cs_changes++; gov_last_state = 13;
        gcs_judge = 1; gcs_cpu0 = cpu; gcs_se0 = gw_se; lr_start(id, cpu, gpu, k);
        return 1;
    }
    if (gl[i].kind == GK_CPU) { gov_start((s32)i, 1, 0, lim, cpu, gpu, 3); return 1; }   /* (alone - lr_can checked the GPU headroom) */
    if (gl[i].kind == GK_GPU) { gp_est0 = gph_have ? gov_gpu_est(i) : 0u; gov_start((s32)i, 1, 0, lim, cpu, gpu, 3); return 1; }
    if (gl[i].kind != GK_RES) return 0;       /* reserved slots never step (lr_can already refused them) */
    return gr_down(gpu, cpu, bn, tgt);
}
/* ---- FAST LANE ("respond faster ... react based on realtime or at most frame late data"; design
 * docs/modules/governor.md). Stage 1: GPU-bound spikes. Every frame: the frame's limit (CPU busy this frame, the GPU busy estimate =
 * the newest phase readback, frame-2) and the phase sample of that readback. GF_K frames in a row that MISSED and whose GPU-bound limit is
 * over gov_gf_trig % of the target = a spike: a PLAN closes the gap at once - the deficit = the smallest of those GF_K limits (one outlier
 * does not size it) - GF_AIM % of the target, walked in the owner's order (gv_pick: rank by rank, predicted-then-proven, lr_eff clips each
 * step to the critical path), as many steps as it takes: a lever's step is its proven gain (lr_pv) or its prediction; GEAA / the discrete
 * GPU levers may take several steps, a lossy lever one jump sized to the gap, the size last (lr_can: only when no other lever would help;
 * the model's cut toward GR_AIM, no GR_CONF wait). JUDGE: the phase samples of frames rendered with the plan (readback ages > GF_LAG)
 * judge every step on its OWN phases (lr_judge's band); a step that did not relieve them is reverted and held (>= 4 s, doubling), a proven
 * one stores its gain (lr_gain: the next plan / window uses it). The window governor is paused while a plan is judged and restarts with a
 * clean window. Hysteresis: trigger > gov_gf_trig (115) %, aim 88 % = inside the window governor's dead band (shed > 92, restore < 80 % for
 * 2 s): a steady load neither re-triggers nor restores. Restores stay on the window path (slow up, fast down). CPU-bound spikes: stage 2. */
#define GF_K     2u                       /* #1252: 2 consecutive over-budget frames reject 1-frame hitches, react in ~66-100 ms */
#define GF_AIM   88u                      /* % of the target the plan aims at */
#define GF_LAG   2u                       /* readback age: samples of frames rendered before the plan (gpu_frame reads frame-2) */
#define GF_J     3u                       /* #1252: judge right after GF_LAG + 1 post-step sample (g_gm_cheap samples every frame) */
#define GF_JMAX  6u                       /* ... or at this age with what there is */
#define GF_NP    8u                       /* plan entries (and steps) at most */
#define GF_COOL  6u                       /* frames without a plan after one found nothing to step */
#define GF_CONT  30u                      /* frames after a judge in which a FOLLOW-UP plan triggers at 92 % */
#define GF_HOLD  100000u                  /* us: kept velocity step may step again almost immediately (~3 frames) */
#ifdef TELEM
u32 gov_fast = 1u, gov_gf_trig = 102u;    /* #1252: per-frame active velocity trigger (>102% target, was 115%) */
#else
#define gov_fast    1u                    /* #1278 (#136 S1): baked compile-time constants in release/playtest */
#define gov_gf_trig 102u
#endif
u32 gov_gf_plans, gov_gf_steps, gov_gf_kept, gov_gf_rev, gov_gf_n;   /* readout / tests: plans, steps, judged kept / reverted, entries of the last plan */
u8 gov_gf_ord[GF_NP];                     /* the last plan's LR ids in the order applied (LR_RES included) */
struct gfe { u8 id, k; u16 rsv; u32 o0; };
static struct gfe gf_e[GF_NP];
static u32 gf_n, gf_ne, gf_pend, gf_age, gf_phn, gf_ph[GPH_N], gf_l[GF_K], gf_c[GF_K], gf_g[GF_K], gf_i, gf_gs, gf_gn, gf_g0, gf_c0, gf_cool, gf_ok, gf_cont;
static u32 gf_med(const u32 *v) { return v[0] < v[1] ? v[0] : v[1]; }   /* conservative min of GF_K=2 over-budget frames */
static void gf_phz(void) { gf_phn = 0; gov_zero(gf_ph, GPH_N); }
static void gf_phset(void) { u32 i; if (!gf_phn) return; for (i = 0; i < GPH_N; i++) gph_avg[i] = gf_ph[i] / gf_phn; gph_have = gph_fresh = 1; }
PF_CO static void gf_wclr(void)           /* the window governor restarts with a clean window (no frames from before / during a plan) */
{
    u32 i;
    gw_t = gw_n = gw_cpu = gw_gpu = gw_gw = gw_gpun = gw_phn = gw_hy = gw_hyn = gw_cptl = 0; gw_ls = gw_lq = 0.0f;
    gov_zero(gw_met, GL_N);
    gov_zero(gw_ph, GPH_N);
    for (i = 0; i < 6u; i++) { tl_prev[i] = tkd_full[i] + att_full[i]; ai_prev[i] = aip_full[i]; }
}
PF_CO static void gcs_undo(u32 i, u32 k)  /* a lossy step that did not help: k steps back, no further lossy shed for gcs_shold (4 s, doubling to 32 s) */
{
    gov_cl_lv[i] = gov_sub(gov_cl_lv[i], k); gcs_apply(); gov_cs_changes++; gov_cs_undone++;
    gcs_shold = gcs_shold ? (gcs_shold * 2u > 32000000u ? 32000000u : gcs_shold * 2u) : 4000000u; gcs_since = 0;
}
PF_CO static void gf_back(u32 id, u32 k)  /* revert k steps of a fast step that did not relieve its phases, and hold the lever */
{
    u32 i = lr_tab[id].idx;
    if (lr_tab[id].fam == LR_FCL) gcs_undo(i, k);
    else {
        struct glever *L = &gl[i];
        gov_lv[i] = gov_sub(gov_lv[i], k); L->since_up = 0; gl_nog[i] = 1;
        if (L->hold_up < 1000000u) L->hold_up = 1000000u; else gov_wins(&L->hold_up);
    }
}
/* one planned step of lever id (gv_pick chose it): applied now; returns the GPU us it is predicted to save (0 = none: the lever is done) */
PF_CO static u32 gf_step(u32 id, u32 gpu, u32 cpu, u32 tgt, u32 *k)
{
    u32 i = lr_tab[id].idx, e, j, p = lr_pv(id, GR_GPU), aim = tgt * GF_AIM / 100u, need = gov_sub(gpu, aim);
    gf_mask |= 1u << id; *k = 1;
    if (lr_tab[id].fam == LR_FCL) {          /* a lossy jump: from lr_can's smallest significant one up to the gap (or the max), once per plan */
        u32 lv = gov_cl_lv[i], n = gv_kl[i], o = lr_own(id, GR_GPU, &j);
        if (!n) n = 1;
        while (lv + n < cl_max[i] && cl_share(o, lv, lv + n) < need) n++;
        e = cl_share(o, lv, lv + n);
        cl_save(i, lv, n);
        gov_cl_lv[i] = lv + n; gcs_apply(); gov_cs_changes++; *k = n;
        return e ? e : 1u;
    }
    if (gl[i].kind == GK_RES) {              /* the size: toward GR_AIM on the model, bounded as gr_cut_to (policy 1; policy 2: its own panic) */
        u32 lv = gov_lv[i], n, q;
        if (!gr_on() || gov_policy != 1u || lv >= gov_res_steps) return 0;
        n = gr_cut_n(gpu, lv, (float)tgt * (float)GR_AIM / 100.0f); q = (u32)gr_predict(gpu, lv, n);
        if (q >= gpu) return 0;
        e = gpu - q;
        gr_set(n, -1, gpu, GR_GPU, 21); *k = n - lv;
        return e;
    }
    if (gl[i].kind != GK_GPU) return 0;
    {   /* #1252/#1341: proportional velocity step sizing; GL_TFILT uses gv_tfl_k on initial probe so single-rung noise doesn't stall it. */
        u32 lv0 = gov_lv[i], rem = gl[i].max > lv0 ? gl[i].max - lv0 : 0u;
        u32 want = (i == GL_TFILT && !p && gv_tfl_k > 1u) ? ((u32)gv_tfl_k < rem ? (u32)gv_tfl_k : rem) : gov_vel_steps(need, p, rem);
        if (!want) return 0;
        gov_lv[i] = lv0 + want;
        *k = want;
        e = p ? (p * want) : (i == GL_TFILT ? gl_tfilt_est(lv0, want) : gov_gpu_est(i) * want);
    }
    return e ? e : 1u;
}
PF_CO static void gf_adopt(void)          /* a window probe in flight when a plan starts: a shed joins the plan's judge, a restore is undone */
{
    if (gp_lever >= 0) {
        if (!gp_shed) { gov_lv[gp_lever] = gp_start; gov_wins(&gl[gp_lever].hold_dn); gl[gp_lever].since_dn = 0; lr_cur = -1; }
        gp_lever = -1; gp_est0 = 0;
    }
    if (gcs_rest) { gov_cl_lv[gcs_lever]++; gcs_apply(); gov_wins(&gcs_hold); gcs_rest = 0; }
    gcs_judge = 0;
    if (lr_cur >= 0 && lr_cur != LR_RES && lr_bn == GR_GPU && lr_b0[2] && gf_ne < GF_NP) { gf_e[gf_ne].id = (u8)lr_cur; gf_e[gf_ne].k = (u8)lr_k; gf_e[gf_ne].o0 = lr_b0[2]; gf_ne++; }
    lr_cur = -1;
}
PF_CO static __attribute__((noinline)) void gf_plan(u32 tgt)
{
    u32 cpu = gf_med(gf_c), gpu = gf_med(gf_g), lim = gf_med(gf_l), aim = tgt * GF_AIM / 100u, n, id, k, e, j;
    s32 b;
    gf_phset();
    if (!gph_have) return;
    if (gpu > lim) lim = gpu;
    if (cpu > lim) lim = cpu;
    gov_last_cpu = cpu; gov_last_target = tgt; gov_last_bn = GR_GPU; gov_fr_us = lim > tgt ? lim : tgt;
    gov_last_lim = lim; gov_last_gpu = gpu;
    gf_in_plan = 1u;
    if (gv_pick(GR_GPU, gov_last_lim, cpu, gpu, tgt) < 0) { gf_in_plan = 0u; gf_cool = GF_COOL; return; }
    gf_ne = 0; gf_adopt(); gf_mask = 0; gov_gf_n = 0; gf_g0 = gpu; gf_c0 = cpu;
    for (n = 0; n < GF_NP && lim > aim && (gpu > cpu + cpu / 10u || lim > gpu); n++) {
        u32 o0_jt;
        gov_last_lim = lim; gov_last_gpu = gpu;
        if ((b = gv_pick(GR_GPU, lim, cpu, gpu, tgt)) < 0) break;
        id = (u32)b;
        if (!(e = gf_step(id, lim, cpu, tgt, &k))) continue;
        gov_gf_ord[gov_gf_n++] = (u8)id; gov_gf_steps += k; gov_last_lr = id; gov_last_state = 21;
        if (id == LR_RES) break;                              /* the size closes the rest of the gap */
        for (j = 0; j < gf_ne && gf_e[j].id != id; j++) ;
        if (j == gf_ne && gf_ne < GF_NP) { gf_e[j].id = (u8)id; gf_e[j].k = 0; gf_e[j].o0 = lr_own(id, GR_GPU, &o0_jt); gf_ne++; }
        if (j < gf_ne) gf_e[j].k = (u8)(gf_e[j].k + k);
        gpu = gov_sub(gpu, e);
        lim = gov_sub(lim, e);
        if (gpu > lim) lim = gpu;
        if (cpu > lim) lim = cpu;
    }
    gf_mask = 0; gf_in_plan = 0u;
    for (j = 0; j < gf_ne; j++) if (lr_tab[gf_e[j].id].fam == LR_FGL) gl[lr_tab[gf_e[j].id].idx].since_up = 0;
    if (!gov_gf_n && !gf_ne) return;
    gov_gf_plans++; gf_pend = 1; gf_age = 0; gf_gs = gf_gn = 0; gf_phz(); gf_wclr(); gw_under = 0;
    gph_r3_i = gph_r3_n = 0u;            /* #1252: flush pre-step median so gf_judge sees strictly post-step phase samples */
}
PF_CO static void gf_judge(u32 cpu)
{
    u32 j, o, jt, bd, g1 = gf_gn ? gf_gs / gf_gn : 0u;
    s32 v[3];
    gf_phset();
    gph_r3_i = gph_r3_n = 0u;            /* #1252: read strictly post-step gf_ph / gf_phn via gph_avg, never pre-step median */
    for (j = 0; j < gf_ne; j++) {
        u32 id = gf_e[j].id, k = gf_e[j].k ? gf_e[j].k : 1u, i = lr_tab[id].idx, vd = LJ_DEAD;
        o = lr_own(id, GR_GPU, &jt);
        v[0] = (s32)gf_c0 - (s32)cpu; v[1] = g1 ? (s32)gf_g0 - (s32)g1 : 0; v[2] = v[1];
        if (gf_e[j].o0 >= GJ_LIVE && gf_phn) {
            bd = lr_band(gf_e[j].o0, jt);
            v[2] = (s32)gf_e[j].o0 - (s32)o; vd = v[2] > (s32)bd ? LJ_GAIN : LJ_NONE;
        }
        v[2] /= (s32)k;
        lr_put(id, v, GR_GPU, vd);
        gov_jg_lever = id; gov_jg_vd = vd; gov_jg_gain = v[2]; gov_jg_own = gf_e[j].o0;
        if (vd == LJ_NONE) { gf_back(id, k); gov_gf_rev++; continue; }
        gov_gf_kept++;
        if (lr_tab[id].fam == LR_FGL) {
            struct glever *L = &gl[i];
            u32 s;
            L->hold_up = GF_HOLD; gl_nog[i] = 0;
            if (vd == LJ_GAIN) for (s = gov_sub(gov_lv[i], k); s < gov_lv[i] && s < GL_SVN; s++) gl_svd[i][s] = (u32)v[2];
        } else gcs_shold = 0;
    }
    gf_pend = 0; gf_n = 0; gf_ne = 0; gf_cont = GF_CONT; gf_phz(); gf_wclr();
}
/* every frame (gov_frame, after the window sums): 1 = the window governor waits (a plan is being judged) */
PF_CO static u32 gf_frame(u32 fr, u32 cpu, u32 gpu, u32 gw, u32 tgt)
{
    u32 g = gpu ? gpu : (gov_pf_gage <= GF_LAG ? gov_pf_gpu : 0u);
    u32 active_fr = cpu + gw;
    u32 lim = cpu > g ? cpu : g;
    if (active_fr > lim) lim = active_fr;
    if (gf_pend) {
        if (++gf_age <= GF_LAG) gf_phz();     /* readbacks of frames rendered before the plan */
        else if (g) { gf_gs += g; gf_gn++; }
        if ((gf_age >= GF_J && gf_phn >= GF_J - GF_LAG) || gf_age >= GF_JMAX) gf_judge(cpu);
        return 1;
    }
    if (!gov_fast) { gf_n = 0; return 0; }
    if (gph_have) gf_ok = 1;             /* #1252: fire per-frame as soon as first GPU phase sample arrives (no 0.5 s window wait) */
    gf_l[gf_i] = lim; gf_c[gf_i] = cpu; gf_g[gf_i] = g; gf_i = (gf_i + 1u) % GF_K;
    if (gf_cont) gf_cont--;
    if (lim * 100u > tgt * (gf_cont ? 92u : gov_gf_trig) && fr * 100u > tgt * 101u &&
        (g > cpu + cpu / 10u || (gw * 10u > fr && g * 100u >= cpu * 85u))) gf_n++;
    else { gf_n = 0; gf_phz(); }
    if (gf_cool) { gf_cool--; return 0; }
    if (gf_n < GF_K || !gf_ok || seam_hyb_pend) return 0;
    gf_plan(tgt);
    gf_n = 0;
    return gf_pend;
}
static __attribute__((noinline)) void gov_chain(u32 cpu, u32 gpu)   /* one more step of the probe lever, same base (AQ-first / shed chain) */
{
    gov_lv[gp_lever]++; gl[gp_lever].since_up = 0; gov_probes++; gov_last_state = 6; lr_start(lr_gl[gp_lever], cpu, gpu, 1);
    gw_under = 0;
}
#if defined(RATE_LEV) && !defined(TELEM)
#define gov_frame gov_frame_core               /* #330: rate_apply runs after the core (wrapper below) */
#endif
#ifdef TELEM
static u32 gov_windows;                  /* telem: windows closed (a decision was made) */
/* #796: the telem recorder runs inside gov_frame (a scope: the part before the core here, the part after at every return), so the core keeps the name
 * release has and the devcost check compares it with release's, not as a dev-only function */
struct gov_tl { u32 w0, pb, ps, d0; s32 pl; };
static void gov_tl_end(struct gov_tl *);
static void telem_frame(u32, u32, u32, u32, u32, u32);
#endif
#ifdef PLAYTEST
void pt_frame(u32 frame_us, u32 cpu_us, u32 gpu_us);   /* frame-time ring for state.txt (playtest.c) */
#endif
#define GOV_WT(v, g) ((u8)((v) | ((g) << 4)))
struct gov_plan_map_s { u8 lr, idx, fam, wt; };
/* Owner-ratified 2026-12-18 8-lever emergent weights (docs/modules/governor.md),
 * indexed by gov_lever_id_t (GOV_LEV_RAD..GOV_LEV_AI). `ip` is not governed. */
static const struct gov_plan_map_s gov_plan_map[GOV_LEVER_COUNT] = {
    { LR_RAD,  GL_RAD,  LR_FGL, GOV_WT(3u, 2u) }, /* GOV_LEV_RAD:  v=3, g=2 */
    { LR_DEC,  GL_DEC,  LR_FGL, GOV_WT(1u, 0u) }, /* GOV_LEV_DEC:  v=1, g=0 */
    { LR_RES,  GL_RES,  LR_FGL, GOV_WT(5u, 2u) }, /* GOV_LEV_RES:  v=5, g=2 */
    { LR_ODT,  GL_SHD,  LR_FGL, GOV_WT(2u, 1u) }, /* GOV_LEV_SHD:  v=2, g=1 */
    { LR_GEAA, GL_SEAM, LR_FGL, GOV_WT(4u, 1u) }, /* GOV_LEV_GEAA: v=4, g=1 */
    { LR_PTL,  CL_PTL,  LR_FCL, GOV_WT(2u, 1u) }, /* GOV_LEV_PTL:  v=2, g=1 */
    { LR_TL,   CL_TL,   LR_FCL, GOV_WT(4u, 2u) }, /* GOV_LEV_TL:   v=4, g=2 */
    { LR_AI,   CL_AI,   LR_FCL, GOV_WT(0u, 5u) }, /* GOV_LEV_AI:   v=0, g=5 */
};
static gov_plan_t gov_plan;
static void gov_plan_sync(u32 target_us, u32 bn, u32 mem_pressure)
{
    u32 i, any = 0u;
    u8 reason = mem_pressure ? (u8)GOV_SHED_MEM_PRESSURE
              : bn == GR_CPU ? (u8)GOV_SHED_CPU_BOUND
                             : (u8)GOV_SHED_GPU_BOUND;
    gov_plan.seq++;
    gov_plan.frame_id = gov_pf_n;
    gov_plan.target_frame_us = target_us;
    gov_plan.res_target_w = 0u;
    gov_plan.res_target_h = 0u;
    gov_plan.mem_pressure = (u8)(mem_pressure ? 1u : 0u);
    gov_plan.lever_count = (u8)GOV_LEVER_COUNT;
    gov_plan.reserved = 0u;
    for (i = 0u; i < GOV_LEVER_COUNT; i++) {
        const struct gov_plan_map_s *m = &gov_plan_map[i];
        gov_lever_cfg_t *c = &gov_plan.levers[i];
        u8 mx = m->fam == LR_FCL ? cl_max[m->idx] : gl[m->idx].max;
        u32 lv = m->fam == LR_FCL ? gov_cl_lv[m->idx] : gov_lv[m->idx];
        s16 g = lr_gain[m->lr].e[2];
        u8 mq = (bn == GR_GPU && lr_tab[m->lr].q_gpu) ? lr_tab[m->lr].q_gpu : lr_tab[m->lr].q;
        u32 med_us = (mq && mq < (u8)PQ_LIVE) ? pf_med3[mq] : 0u;
        if (lv > mx) lv = mx;
        if (lv) any = 1u;
        c->lever_id = (u8)i;
        c->max_step = mx;
        c->current_step = (u8)lv;
        c->shed_reason = lv ? reason : (u8)GOV_SHED_NONE;
        c->visual_weight = (u16)(m->wt & 0x0Fu);
        c->gameplay_weight = (u16)(m->wt >> 4);
        c->est_saving_us = g > 0 ? (u32)g : (med_us ? med_us : (m->fam == LR_FCL ? gov_cl_est[m->idx] : 0u));
        c->flags = 0u;
    }
    gov_plan.active_shed_reason = (mem_pressure || any) ? reason : (u8)GOV_SHED_NONE;
}
/* Canonical immutable plan pointer for scheduler, frame, and Phase B4b ASM glue.
 * Fail-closed (backbone.md S5): returns NULL if validation ever fails. */
const gov_plan_t *gov_plan_current(void)
{
    return gov_plan_valid(&gov_plan) ? &gov_plan : NULL;
}
static struct gov_la_state gov_la;
static u32 gov_la_t0, gov_la_tgt = 33333u, gov_la_pre_us, gov_la_rend_us, gov_la_bdec, gov_la_brad;
static u8  gov_la_app;
#ifdef TELEM
u32 gov_la_hits;                          /* #1260: frames trimmed by intra-frame lookahead */
#endif

/* #1260: intra-frame budget-aware lookahead invoked at render-window phase markers (no-sse,no-mmx). */
static __attribute__((target("no-sse,no-mmx"))) void gov_la_step(u32 marker, u32 gm_wb, u32 gm_lgt, u32 gm_pres)
{
    if (marker == gm_wb) {
        gov_la_t0 = pf_now();
        gov_la.cp_us[0] = 0u; gov_la.cp_us[1] = 0u; gov_la.trim = 0u;
        gov_la_bdec = gov_lv[GL_DEC]; gov_la_brad = gov_lv[GL_RAD];
        gov_la_app = 0u;
    } else if (marker == 4u || marker == gm_lgt) {
        u32 cp = (u32)(marker == gm_lgt);
        u32 el = pf_to_us(pf_now() - gov_la_t0);
        if (gov_la_eval(&gov_la, cp, el + gov_la_pre_us, gov_la_tgt) && !gov_la_app) {
            gov_la_app = 1u;
            gov_lv[GL_DEC] += ((gov_allow >> GL_DEC) & 1u) & (u32)(gov_lv[GL_DEC] < 4u);
            gov_lv[GL_RAD] += ((gov_allow >> GL_RAD) & 1u) & (u32)(gov_lv[GL_RAD] < 4u);
#ifdef TELEM
            gov_la_hits++;
#endif
        }
    } else if (marker == gm_pres) {
        u32 rend = pf_to_us(pf_now() - gov_la_t0);
        gov_la_rend_us = rend;
        gov_la_close(&gov_la, rend + gov_la_pre_us);
        if (gov_la_app) {
            gov_lv[GL_DEC] = gov_la_bdec;
            gov_lv[GL_RAD] = gov_la_brad;
            gov_la_app = 0u;
        }
    }
}

static u32 gov_ui_map;                   /* the last frame's map was the UI map (main menu) */
void gov_frame(u32 frame_us, u32 cpu_us, u32 gpu_wait_us, u32 gpu_us, u32 target_us, u32 active)
{
#ifdef TELEM
    struct gov_tl tl_ __attribute__((cleanup(gov_tl_end))) = { gov_windows, gp_base, gp_shed, dev_total, gp_lever };
    telem_frame(frame_us, cpu_us, gpu_wait_us, gpu_us, target_us, active);
#endif
    PF_GOV_SCOPE();                                                      /* the governor's own CPU (pf.c PQ_GOV) */
    u32 i, cpu, gpu, gw, lim, bn, over, under;
    { u32 ui = *(volatile u16 *)STK_MAP_TYPE == 2u;                      /* D-arch-156: the menu is governed, but never shares learning with a map */
      if (ui != gov_ui_map) { gov_ui_map = ui; gov_reset(); } }
    pf_frame(frame_us, cpu_us, gpu_wait_us, active);                     /* close the frame's attribution buckets */
#ifdef PLAYTEST
    pt_frame(frame_us, cpu_us, gpu_us);
#endif
    gov_pf_fr = frame_us; gov_pf_cpu = cpu_us; gov_pf_tgt = active && frame_us <= 250000u ? target_us : 0u; gov_pf_n++;   /* r1 */
    if (gpu_us) { gov_pf_gpu = gpu_us; gov_pf_gage = 0; } else if (gov_pf_gage < 255u) gov_pf_gage++;
    gov_seam_hyf += gov_seam_hyw;                                        /* frames that would use the hybrid SEAM path */
    if (!gov_odt_en && !gov_shd_en) gov_allow &= ~(1u << GL_SHD);
    gov_allow &= ~(1u << GL_OCC); /* GL_OCC reserved; GL_WLDN enabled via GOV_AQ */
    for (i = 0; i < GL_N; i++) if (!(gov_allow & GBIT(i))) gov_lv[i] = (i == GL_TFILT) ? TFL_RUNG_STOCK : 0u;
    gov_lod_k = gov_odt_en ? gov_lod_tab[gov_lv[GL_SHD] > 4u ? 4u : gov_lv[GL_SHD]] : 1.0f;
    gov_shd_lv = gov_shd_en ? gov_lv[GL_SHD] : 0u;
    gl[GL_RES].max = (u8)(gov_res_steps > 255u ? 255u : gov_res_steps);
    if (gov_lv[GL_RES] > gov_res_steps) gov_lv[GL_RES] = gov_res_steps;
    if (!active || frame_us > 250000u || !target_us) {
        gf_wclr();                                                               /* (one window clear; + the phase / upscale / meter sums) */
        gp_lever = -1; gov_ph_new = 0; gr_dir = 0; gr_hn = 0; gov_gpu_lim = 0;   /* history stale after a load */
        lr_cur = -1; gf_pend = gf_n = gf_ne = gf_ok = gf_cont = 0;
        gph_r3_i = gph_r3_n = gov_c3_i = gov_c3_n = gov_g3_i = gov_g3_n = gov_w3_i = gov_w3_n = 0u;
        gov_omni = gov_oarea = gov_sarea = 0;
        gov_cyc_ip = gov_cyc_ptl = 0;
        return;
    }
    if (g_res_cur == 7u && target_us > 15500u) target_us = 15500u; /* #1189: 1080i field 60 Hz drop guard (-1.17 ms margin) */
    gov_la_tgt = target_us;
    { u32 d = cpu_us - gov_la_rend_us; gov_la_pre_us = d & (u32)(-(s32)(cpu_us > gov_la_rend_us)); }
    {   /* #1252: 3-frame rolling median rejects single-frame CPU/GPU/wait spikes before window & fast-lane evaluation */
        u32 cm = gov_r3_push(gov_c3, &gov_c3_i, &gov_c3_n, cpu_us);
        u32 gm = gpu_us ? gov_r3_push(gov_g3, &gov_g3_i, &gov_g3_n, gpu_us) : 0u;
        u32 gwm = gov_r3_push(gov_w3, &gov_w3_i, &gov_w3_n, gpu_wait_us);
        u32 fl = cm + gwm;
        if (gm > fl) fl = gm;
        gw_t += frame_us; gw_n++; gw_cpu += cm; gw_gw += gwm;
        if (gov_lv[GL_RES] && gov_hy_us) { gw_hy += gov_hy_us; gw_hyn++; }
        if (gpu_us) { gw_gpu += gm; gw_gpun++; }
        { float lf = (float)fl; gw_ls += lf; gw_lq += lf * lf; }
        gw_met[0] += pf_us[PQ_CULL];
        for (i = 0; i < GL_N; i++) { gw_met[i] += gov_meter[i]; gl[i].since_up += frame_us; gl[i].since_dn += frame_us; }
        if (gcs_since < 0x7FFFFFFFu) gcs_since += frame_us;
        gw_cptl += gov_cyc_ptl; gov_cyc_ip = gov_cyc_ptl = 0;
        gu_frame(cm, gm, target_us, gp_lever >= 0);
        if (gov_ph_new) {
            u8 idx = gph_r3_i;
            gov_ph_new = 0; gw_phn++; gf_phn++;
            gph_r3_i = (u8)(idx == 2u ? 0u : idx + 1u);
            if (gph_r3_n < 3u) gph_r3_n++;
            for (i = 0; i < GPH_N; i++) {
                u32 p = gov_ph[i] < 200000u ? gov_ph[i] : 0u;
                gw_ph[i] += p; gf_ph[i] += p;
                gph_r3[i][idx] = p;
                gph_med3[i] = gph_r3_n == 1u ? p
                            : gph_r3_n == 2u ? ((gph_r3[i][0] >> 1) + (gph_r3[i][1] >> 1) + ((gph_r3[i][0] & gph_r3[i][1]) & 1u))
                                             : gov_med3_u32(gph_r3[i][0], gph_r3[i][1], gph_r3[i][2]);
            }
            gph_have = 1;
        }
        if (gf_frame(frame_us, cm, gm, gwm, target_us)) return;
    }
    if (gw_t < GW_US) return;
    gf_ok = 1;
    {   /* noise is learned only across windows at the same lever levels (a step's own change is not noise) */
        u32 sg = gov_cs_lv * 4099u;
        for (i = 0; i < GL_N; i++) sg = sg * 31u + gov_lv[i];
        for (i = 0; i < CL_N; i++) sg = sg * 7u + gov_cl_lv[i];
        pf_jskip = sg != gv_sig; gv_sig = sg;
    }
    pf_window();                                                         /* publish the window's bucket means / maxima */
    cpu = gw_cpu / gw_n; gw = gw_gw / gw_n; gpu = gw_gpun ? gw_gpu / gw_gpun : 0;
    {   /* governor lossy-lever meters, us per frame */
        u32 k = pf_k();
        cm_ptl = gw_cptl / gw_n / k; gw_cptl = 0;
        for (i = 0; i < 6u; i++) { cm_tl[i] = (tkd_full[i] + att_full[i] - tl_prev[i]) / gw_n / k; tl_prev[i] = tkd_full[i] + att_full[i];   /* (governor + attachments) */ cm_ai[i] = (aip_full[i] - ai_prev[i]) / gw_n / k; ai_prev[i] = aip_full[i]; }
        for (i = 0; i < CL_N; i++) gov_cl_est[i] = cl_est(i);
        for (i = 0; i < GL_N; i++) glr[i] += (1.0f - glr[i]) / 64.0f;   /* learned corrections drift back to 1 */
    }
    gw_fr = gw_t / gw_n;
    gw_omni = gov_omni; gw_oarea = gov_oarea; gw_sarea = gov_sarea; gov_omni = gov_oarea = gov_sarea = 0;
    for (i = 0; i < GL_N; i++) { gov_last_met[i] = gw_met[i] / gw_n; gw_met[i] = 0; }
    gph_fresh = gw_phn != 0;
    if (gw_phn) {
        for (i = 0; i < GPH_N; i++) {
            u32 m = gw_ph[i] / gw_phn, d = m > gph_avg[i] ? m - gph_avg[i] : gph_avg[i] - m;
            if (gph_have && !pf_jskip) gph_jit[i] = (u16)((s32)gph_jit[i] + ((s32)(d < 65535u ? d : 65535u) - (s32)gph_jit[i]) / 8);   /* phase noise */
            gph_avg[i] = m; gw_ph[i] = 0;
        }
        gph_have = 1; gw_phn = 0;
    }
    {   /* governor standard error of the window's per-frame limit (CPU-bound frames at 15 FPS swing +-20%) */
        float m = gw_ls / (float)gw_n, v = gw_lq / (float)gw_n - m * m;
        gw_se = gov_sqrt(v > 0.0f ? v / (float)gw_n : 0.0f);
        gov_last_se = (u32)gw_se;
    }
    gw_nlast = gw_n;
    gw_t = gw_n = gw_cpu = gw_gpu = gw_gw = gw_gpun = 0; gw_ls = gw_lq = 0.0f;
    if (gw_hyn) {                          /* governor learn the upscale's fixed part */
        float m = (float)gw_hy / (float)gw_hyn, f = m - GR_HYV * gr_p(gov_lv[GL_RES]);
        gr_hynow = m;
        if (f < 1000.0f) f = 1000.0f;
        if (f > 15000.0f) f = 15000.0f;
        gr_hyf = 0.7f * gr_hyf + 0.3f * f;
    } else gr_hynow = 0.0f;
    gw_hy = gw_hyn = 0;
#ifdef TELEM
    gov_windows++;
#endif
    /* #1252: active_fr = cpu + gw accounts for serialized GPU sync stalls while excluding vsync/limiter idle slack. */
    gov_frame_eval(gw_fr, cpu, gpu, gw, target_us, &lim, &bn, &over, &under);
    lr_judge(cpu, gpu, lim);                             /* the gain slot of the step the last window close applied (+ verdict) */
    { u32 d = lim > gv_llast ? lim - gv_llast : gv_llast - lim; if (gv_llast) gv_ljit = gv_ljit ? gv_ljit + (u32)(((s32)d - (s32)gv_ljit) / 4) : d; gv_llast = lim; }
    {   /* GPU-limit evidence + the smoothed estimate for this window */
        gov_fr_us = gw_fr; gov_gw_us = gw; gov_slack_us = gov_sub(gw_fr, cpu + gw);
        gov_gpu_why = gov_gpu_evidence(gw_fr, cpu, gw, gpu, target_us);
        gov_gpu_lim = (gov_gpu_why & (GE_GPUWAIT | GE_LATE)) ? 1u : 0u;
        gr_hpush(gpu);
        gov_gpu_med = gr_med(0);
        if (gr_since < 0xFFFFu) gr_since++;
    }
    gov_last_cpu = cpu; gov_last_gpu = gpu; gov_last_lim = lim; gov_last_target = target_us; gov_last_bn = bn;
    {   /* #1286/#1341/#1374: real-time GPU cost meter for active texture filtering (manual or adaptive) */
        u32 tex_us = pf_wph_us[3] + pf_wph_us[4] + pf_wph_us[8] + pf_wph_us[12] + pf_wph_us[14];
        u32 q = tfl_cur_q8();
        u32 adapt_tfl = (gov_allow & GBIT(GL_TFILT)) ? 1u : 0u;
        u32 base = (0u - (u32)(adapt_tfl == 0u)) & 46u;
        u32 eff = 0u - (u32)((g_tfl_eff | adapt_tfl) != 0u);
        u32 d = (q > base ? q - base : 0u) & eff;
        pf_mean[PQ_TFILT_GPU] = (tex_us * d) >> 8;
    }
    {
        u32 mp = mem_pressure_active();
        gov_plan_sync(target_us, bn, mp);
        gov_cache_tick(bn, mp);
        gov_occ_cht_tick(mp);
        gov_opath_tick(bn, over, under, gpu, target_us);
    }
    /* hybrid hook: ADAPTIVE QUALITY off, CPU-bound and over while SEAM draws = a window for the S-HYB path (no visual change) */
    gov_seam_hyw = gov_pf_n - gov_seam_fn <= 2u && !(gov_allow & GOV_AQ) && bn == GR_CPU && over;
    gov_seam_path = seam_hyb_path(!!(gov_allow & GOV_AQ), over, under, cpu, gpu, target_us, gw_nlast) ? SEAM_PATH_HYB : SEAM_PATH_CPU;
    if ((!gov_cs_en || !(gov_allow & GOV_AQ)) && gov_cs_lv) { for (i = 0; i < CL_N; i++) gov_cl_lv[i] = 0; gcs_apply(); }   /* governor lossy = ADAPTIVE QUALITY */
    if (gcs_judge) {                                      /* governor the window after a CPU-stage shed */
        float noise = gov_noise(gcs_se0, gw_se);
        u32 keep = lr_vd != LJ_DEAD && lr_vid == lr_cl[gcs_lever] ? lr_vd : ((float)cpu + noise < (float)gcs_cpu0 && cpu * 100u < gcs_cpu0 * 99u);   /* its own bucket
                                                  * dropped beyond the band (frame not worse); no bucket: the CPU time dropped beyond the noise */
        gcs_judge = 0; lr_vd = LJ_DEAD;
        if (keep) { gov_cs_kept++; gcs_shold = 0; }
        else {
            gcs_undo(gcs_lever, gcs_k); gw_under = 0; gov_last_state = 15; return;
        }
    }
    if (gcs_rest) {                                       /* governor the window after a CPU-stage restore */
        gcs_rest = 0;
        if (over && (lr_tab[lr_cl[gcs_lever]].cost & bn)) { gov_wins(&gcs_hold); gov_cl_lv[gcs_lever]++; gcs_apply(); gov_cs_changes++; gw_under = 0; return; }
    }
    /* 0. governor the window after a resolution change (learn the model; undo a step up that went over) */
    if (gr_judge(gpu, bn, over)) { gw_under = 0; return; }
    /* 1. judge the probe of the last window */
    if (gp_lever >= 0) {
        struct glever *L = &gl[gp_lever];
        /* governor a shed must beat the noise too: gain > 3% AND > 2 standard errors of the difference
         * (stock CPU: +-20% frame swings made 3% 'gains' random -> visible levers kept for nothing) */
        float noise = gov_noise(gp_se, gw_se);
        /* governor a CPU lever removes metered work of ours (zero visual cost): kept unless the window after is
         * measurably worse (beyond the noise) or GPU-bound over and worse (HW stock box: frame noise +-20% failed
         * the old 3% / 2-sigma gain test for nearly every culler step - the CPU-bound beach kept the culler on) */
        /* a shed with an own measure (lr_judge) is judged on it: kept only for a real drop of the bucket / phases it targets with
         * the frame not worse; without one the rules below (frame-based) still apply */
        u32 vd = gp_shed && lr_vid == lr_gl[gp_lever] ? lr_vd : LJ_DEAD;
        u32 ok = vd != LJ_DEAD ? vd
               : (gp_shed && L->kind == GK_CPU) ? ((float)lim <= (float)gp_base + noise && bn == GR_CPU)   /* never kept GPU-bound */
               : gp_shed ? (lim * 100u < gp_base * 97u && (float)gp_base - (float)lim > noise)
                         : gp_rmode ? (L->kind == GK_GPU ? (bn == GR_CPU || !over)   /* a visible GPU step given back cannot slow the CPU */
                                                  : ((float)lim <= (float)gp_base * 1.01f + noise)) : !over;
        /* governor SHED CHAIN (zero-visual-cost levers only): not 3% better yet but not worse -> one step
         * deeper against the same base; worse / at the max without the 3% -> back to the start level */
        if (!ok && gp_shed && gov_lv[gp_lever] < L->max && over && (vd == LJ_DEAD || L->kind == GK_CPU) &&   /* a measured no-gain visual step is not chained */
            (L->kind != GK_CPU || bn == GR_CPU) &&                                                          /* the light clip never deeper GPU-bound */
            (L->vcost ? (lim < gp_base && lim < gw_last_lim) : lim * 100u <= gp_base * 103u) &&
            (L->kind != GK_GPU || !gph_have || gov_gpu_est((u32)gp_lever) >= gov_sig(lim, target_us))) {
            gw_last_lim = lim;
            gov_chain(cpu, gpu);
            return;                                       /* keep gp_lever / gp_base / gp_start */
        }
        /* A light-clip shed must leave GPU headroom; revert one that makes GPU the
         * limit. Learn added GPU time per saved CPU time even from a reverted probe. */
        if (gp_shed && L->kind == GK_CPU && gp_cpu0 > cpu + 200u) {
            u32 dg = gov_sub(gpu, gp_gpu0), pm = dg * 1000u / (gp_cpu0 - cpu);
            if (pm > 3000u) pm = 3000u;
            L->gpu_pm = (L->gpu_pm * 3u + pm) / 4u;
        }
        if (gp_shed && L->kind == GK_GPU && gp_est0) {   /* learn observed / estimated GPU gain */
            float r = (float)gov_sub(gp_gpu0, gpu) / (float)gp_est0;
            if (r < 0.1f) r = 0.1f;
            if (r > 2.0f) r = 2.0f;
            glr[gp_lever] = 0.5f * glr[gp_lever] + 0.5f * r;
            if (ok && gp_start < GL_SVN) gl_svd[gp_lever][gp_start] = gp_gpu0 > gpu ? gp_gpu0 - gpu : gp_est0;
            gp_est0 = 0;
        }
        if (ok) {
            gov_kept++;
            if (gp_shed) {
                gl_nog[gp_lever] = 0;
                L->hold_up = (L->kind == GK_CPU) ? 500000u : GF_HOLD;
                if (L->kind == GK_CPU && gp_cpu0 > cpu) L->cpu_sv += gp_cpu0 - cpu;
            } else L->hold_dn = 1500000u;
        } else {
            if (gp_shed) { gov_lv[gp_lever] = gp_start; gov_wins(&L->hold_up); L->since_up = 0; gl_nog[gp_lever] = vd == LJ_NONE; }
            else { gov_lv[gp_lever] = gp_start; gov_wins(&L->hold_dn); L->since_dn = 0; }
        }
        gp_lever = -1; gw_under = 0; lr_vd = LJ_DEAD;
        gov_last_state = ok ? 1 : 2;
        return;                                           /* next window = clean measurement */
    }
    if (under) gw_under += GW_US; else gw_under = 0;
    /* governor lossy CPU levers back - most visible first among those whose cost fits the CPU (CPU + cost <= 85% of the
     * target): under, or GPU-bound with the CPU idle (HW b30: GPU-bound at 28 ms with the CPU at 15 ms kept the
     * interpolation off because the frame was never 'under') - for gcs_hold in a row */
    if (gov_cs_lv && (under || bn == GR_GPU)) {
        s32 b = -1; u32 jk;
        for (i = 0; i < CL_N; i++)
            if (gov_cl_lv[i] && (cpu + cl_saved[i][gov_cl_lv[i] - 1u]) * 100u <= target_us * 85u &&
                (under || (cpu + cl_saved[i][gov_cl_lv[i] - 1u] < gpu && lr_own(lr_cl[i], GR_GPU, &jk) < GJ_LIVE)) &&   /* (not one whose GPU bucket is live) */
                (b < 0 || cl_vc[i] > cl_vc[b])) b = (s32)i;
        if (b >= 0) {
            gcs_room += GW_US;
            if (gcs_room >= gcs_hold) { gov_cl_lv[b]--; gcs_lever = (u32)b; gcs_apply(); gov_cs_changes++; gcs_rest = 1; gw_under = 0; gcs_room = 0; gov_last_state = 14; return; }
        } else { gcs_room = 0; if (under) { gov_last_state = 16; gov_cs_held++; } }   /* held: giving any back would not fit */
    } else gcs_room = 0;
    if (over && seam_hyb_pend) { gov_last_state = 17; return; }   /* the SEAM path (S-CPU <-> S-HYB: no visual change) goes BEFORE any shed */
    if (over) {
        s32 best = -1;
        if (bn == GR_CPU) {
            /* #1252: visible GPU steps never help a CPU-bound frame; restore highest-impact first without GL_RAD lockout */
            for (i = 0; i < GL_N; i++)
                if (gl[i].kind == GK_GPU && gov_can_rest(i) && (gpu + gl_svd_last(i)) * 100u < cpu * 95u &&
                    (best < 0 || gl[i].vcost > gl[best].vcost)) best = (s32)i;
            if (best >= 0) { gov_start(best, 0, 1, lim, cpu, gpu, 8); return; }
        } else {
            /* GPU-bound: CPU work back first while the CPU has room (it saves GPU). Independent of the
             * resolution to take the GPU load instead (the owner: the light clip never stays off while GPU-bound) */
            {   /* governor or whenever the frame is predicted to get faster with it back (CPU + back vs GPU - its GPU saving) */
                u32 bp = 0;
                for (i = 0; i < GL_N; i++) {
                    u32 back, c1, g1, l1;
                    if (gl[i].kind != GK_CPU || !gov_can_rest(i)) continue;
                    back = gov_lv[i] ? gl[i].cpu_sv / gov_lv[i] : 0;
                    c1 = cpu + back; g1 = back * gl[i].gpu_pm / 1000u; g1 = gov_sub(gpu, g1); l1 = c1 > g1 ? c1 : g1;
                    if (!(cpu * 100u < lim * 85u) && !(l1 * 100u < lim * 98u)) continue;
                    if (best < 0 || gl[i].gpu_pm > bp) { best = (s32)i; bp = gl[i].gpu_pm; }
                }
                if (best >= 0) { gov_start(best, 0, 1, lim, cpu, gpu, 7); return; }
            }
            /* (the governor / spike shortcuts - > 115 %: the radius to its max, then the size, before the walk - are gone: the
             * owner's GPU order holds in a spike too, the size always last) */
        }
        /* the rank walk over the lever order table (lr_ord): rank by rank, the bound resource's levers, largest own bucket first */
        best = gv_pick(bn, lim, cpu, gpu, target_us);
        if (best >= 0 && gv_go((u32)best, bn, lim, cpu, gpu, target_us)) return;
        if (best < 0 && gv_any) gov_declined++;
        if (bn == GR_CPU && gr_up(gpu, cpu, bn, target_us)) return;      /* governor CPU-bound -> GPU time is free: finer */
        gov_last_state = 4;                               /* over: nothing left to shed */
        return;
    }
    /* #1252 restore: highest visual/gameplay impact first (GL_RES impact 7 via gr_up first;
     * if GL_RES cannot step up yet, never deadlock discrete levers like GL_RAD behind GL_RES). */
    gov_last_state = 0;
    if (!gov_cs_lv) gcs_hold = 2000000u;
    if (gr_up(gpu, cpu, bn, target_us)) return;
    if (gw_under >= 2000000u) {
        s32 best = -1;
        for (i = 0; i < GL_N; i++)
            if (gov_can_rest(i) &&
                (gl[i].kind != GK_GPU || (gpu + gl_svd_last(i)) * 100u <= target_us * 85u) &&
                (best < 0 || gl[i].vcost > gl[best].vcost)) best = (s32)i;
        if (best >= 0) { gov_start(best, 0, 0, lim, cpu, gpu, 5); return; }
    }
}

#ifdef RATE_LEV
#include "playtest/pt_rate.c"   /* #330 rating builds (H720_RATE): the owner-pinned lever, after the core */
#endif
#ifdef TELEM
/* WHY RING (telem; the 'governor' frame attribution): one record per window that changed or judged something: the state, the lever,
 * the bound resource + out-of-reach flag + the last verdict, the last judged step's own measure (baseline), band and measured gain per step,
 * the best reachable limit, the limit and the target (us, saturated at 65535) */
struct gwhy { u8 state, lever, fl, seq; u16 own, band; s16 gain; u16 reach, lim, tgt; };
#define GWHY_N 32u
struct gwhy gov_whyr[GWHY_N];
u32 gov_whyn;                             /* records written (ring index = n % GWHY_N) */
static u16 gw16(u32 v) { return (u16)(v > 65535u ? 65535u : v); }
static void gwhy_push(u32 st)
{
    struct gwhy *w = &gov_whyr[gov_whyn++ % GWHY_N];
    s32 g = gov_jg_gain;
    w->state = (u8)st; w->lever = (u8)gov_last_lr; w->fl = (u8)(gov_last_bn | gov_unr << 2 | gov_jg_vd << 4); w->seq = (u8)gov_windows;
    w->own = gw16(gov_jg_own); w->band = gw16(gov_jg_band); w->gain = (s16)(g > 32767 ? 32767 : g < -32767 ? -32767 : g);
    w->reach = gw16(gov_reach); w->lim = gw16(gov_last_lim); w->tgt = gw16(gov_last_target);
}
u32 telem_gov_cost;
static void telem_window(u32 judged, u32 ok, u32 shed, u32 base);
static __attribute__((noinline)) void gov_tl_end(struct gov_tl *t)   /* every return of gov_frame, after the core's own scope */
{
#ifdef RATE_LEV
    rate_apply();                         /* #330: the owner's level wins over everything the governor just wrote */
#endif
    if (gov_windows != t->w0) {
        u32 st = gov_last_state;
        telem_window(t->pl >= 0, st == 1 ? 1u : st == 6 ? 2u : 0u, t->ps, t->pb);
        if (st && st != 4u && st != 17u && st != 20u) gwhy_push(st);    /* why the governor did this window's step */
    }
    telem_gov_cost = dev_total - t->d0;
}
#endif
#if defined(RATE_LEV) && !defined(TELEM)
#undef gov_frame
void gov_frame(u32 frame_us, u32 cpu_us, u32 gpu_wait_us, u32 gpu_us, u32 target_us, u32 active)
{
    gov_frame_core(frame_us, cpu_us, gpu_wait_us, gpu_us, target_us, active);
    rate_apply();
}
#endif

/* governor back to the boot state: at every main menu <-> map boundary (gov_frame, D-arch-156) and in tests */
void gov_reset(void)
{
    u32 i, k;
    for (i = 0; i < GL_N; i++) {
        gov_lv[i] = (i == GL_TFILT) ? TFL_RUNG_STOCK : 0u; gl[i].cpu_sv = 0; gl[i].hold_up = gl[i].hold_dn = 2000000u; gl[i].since_up = gl[i].since_dn = 2000000u; gl[i].gpu_pm = i == GL_LTRI ? 300u : 0u;   /* (slot 0 reserved; was a function-local table pm0[], whose numbered symbol moved with every unrelated change in the one C unit: dead-code baseline keys pm0.N) */
        gw_met[i] = 0; glr[i] = 1.0f; gl_nog[i] = 0;
        gov_zero(gl_svd[i], GL_SVN);
    }
    gw_t = gw_n = gw_cpu = gw_gpu = gw_gw = gw_gpun = gw_phn = gw_under = 0;
    gov_zero(gw_ph, GPH_N); gov_zero(gph_avg, GPH_N); gov_zero(gph_med3, GPH_N);
    gov_zero(&gph_r3[0][0], GPH_N * 3u); gph_r3_i = gph_r3_n = gov_c3_i = gov_c3_n = gov_g3_i = gov_g3_n = gov_w3_i = gov_w3_n = 0u;
    gph_have = 0; gp_lever = -1; gov_ph_new = 0; gov_omni = gw_omni = gov_oarea = gw_oarea = gov_sarea = gw_sarea = 0; gw_ls = gw_lq = gw_se = gp_se = 0.0f;
    gu_n = gu_i = gu_over = gu_since = 0;
    gr_hyf = 5000.0f; gr_hynow = 0.0f; gw_hy = gw_hyn = 0;
    gr_F = 0.6f; gr_since = GR_CONF; gr_hn = 0; gr_dir = 0; gov_gpu_lim = gov_gpu_why = gov_gpu_med = 0; gov_res_F = 600u; gov_res_changes = 0;
    for (i = 0; i < CL_N; i++) { gov_cl_lv[i] = 0; gov_cl_est[i] = 0; }
    gov_meter[GL_SEAM] = 0;
    gov_seam_hyw = gov_seam_hyf = 0; gov_seam_path = SEAM_PATH_CPU; gov_seam_fn = 0;
    gov_occ_path = OCC_PATH_GPU; gov_opath_cnt = 0u; gov_opath_dwell = 0u;
    occ_cht = 8u; gov_cht_dwell = 0u;
    for (i = 0u; i < gov_cache_n; i++) gov_caches[i].dwell = 0u;
    cm_ptl = 0; gw_cptl = 0; for (i = 0; i < 6u; i++) { cm_tl[i] = cm_ai[i] = 0; tl_prev[i] = tkd_full[i] + att_full[i]; ai_prev[i] = aip_full[i]; }
    gov_declined = 0;
    pf_clear(); lr_cur = -1;                                             /* the attribution window restarts with the governor's */
    {   /* measured gains, noise, reachability start over (a new scene / test) */
        u8 *z = (u8 *)lr_gain; for (k = 0; k < sizeof lr_gain; k++) z[k] = 0;
        for (i = 0; i < GPH_N; i++) gph_jit[i] = 0;
        gov_zero(pf_jit, PQ_LIVE);
        gph_fresh = gv_ljit = gv_llast = gv_sig = 0; lr_vd = LJ_DEAD; lr_vid = 0xFFu; gov_unr = gov_reach = gov_reach_c = gov_reach_g = 0;
    }
    gf_pend = gf_n = gf_ne = gf_cool = gf_ok = gf_cont = 0; gf_phz(); gov_gf_plans = gov_gf_steps = gov_gf_kept = gov_gf_rev = gov_gf_n = 0;
    gov_cs_lv = 0; gcs_apply(); gcs_hold = 2000000u; gcs_rest = 0; gcs_room = 0; gov_cs_changes = 0;
    gcs_judge = 0; gcs_shold = 0; gcs_since = 0; gov_cs_kept = gov_cs_undone = 0;
    gov_zero((u32 *)&gov_plan, (u32)(sizeof(gov_plan) / 4u));
}
#pragma GCC pop_options

/* ---- Consolidated Governor Frame Glue / A/B / PERF OPTS (was src/gov_glue.c, #55/#1196/#1252) ----
 * Integer-only (no SSE / MMX): gov_tick brackets gov_glue_tick with occ_xsave / occ_xrest;
 * gov_glue_stats_tier and gov_glue_popts run unbracketed inside callers' pushad frames and
 * stay x87 / MMX / SSE-free. The frame clock is pf_now() (src/pf.h). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

extern u8 set_fps, set_pstats, set_popts; /* ui_opts.c: FRAME RATE 60, PERF STATS, ADAPTIVE QUALITY */
extern u32 g_dyn_H, g_dyn_maxH, g_dyn_minH, g_dyn_test; /* dyn_res.c */
extern u32 xs_cull, xs_upsc;              /* gpu_timing.c: DEV culler / upscale CPU sums */
extern u32 g_res_cur, g_res_pending;      /* gpu_res.c: mode in force, pending request (-1 = none) */
extern u32 g_loading_override;            /* gpu_res.c: loading screen forced plain 720P */
extern u32 gov_clip_budget, g_clip_frame; /* lights.c: clip CPU budget (TSC), clip TSC used this frame */
extern u32 g_gov_lv;                      /* lights.c: GL_RAD level in force */
extern float g_gov_rs;                    /* lights.c: omni radius scale (1 - n/8, >= 0.5) */
extern u8 g_cpu_bound;                    /* lights.c: busy > 95% and slower than the cap */
extern u8 g_lgt_live;                     /* lights.c: triangle clip switch */
void pf_ov_sync(void);                    /* pf_ov.c: menu stats level -> set_pstats */
#if defined(TELEM) || defined(PLAYTEST)
void __attribute__((stdcall)) dv_pool_free(void *p, u32 n);
#endif

#define GG_DYN_MODE 6u                    /* DYN_MODE (00_header.asm): DYNAMIC RESOLUTION */
#define GG_POPT_LTRI 0x40u                /* POPT_LTRI */
#define GG_POPT_GOV  0x80u                /* POPT_GOV: ADAPTIVE QUALITY */
#define GG_GM_LITE   7u                   /* GM_LITE (49_gpu_markers.asm): GPU load only */

u32 g_ovl_fr;                             /* stats overlay CPU this frame (TSC; present_pacing.c writes) */
u32 g_gm_sel;                             /* GPU marker set index (49_gpu_markers.asm reads) */
u32 g_lgt_last_us;                        /* light receiver-clip CPU us (gpu_markers.c writes) */
u8 g_lgt_mr = 1u;                         /* governor multi-rect light scissor (45_occ_glue.asm reads) */
#ifdef TELEM
u32 g_dyn_force;                          /* PC-forced dynamic-resolution height (0 = off; dev-only #1263) */
#endif
u32 gov_t;                                /* last frame's TSC stamp */
u32 gov_cpu_tsc;                          /* this frame's CPU busy (TSC) */
u32 gov_gw_prev;                          /* g_gw_gpu at the last frame */
static u32 gov_w3_prev;                   /* #1381: g_gw_w3 at the last frame (tb_on VSync pacing) */
extern u32 g_gw_w3, tb_on;                /* gov_waits.c / res_switch.c */
u32 g_gw_gpu;                             /* CPU wait on the GPU, cumulative (TSC) */
u32 g_gpu_fr_us;                          /* GPU span, last measured frame (us; 0 = none) */
u32 gov_wl;                               /* g_wait_all at the last frame */
u32 gov_ema = 33333u;                     /* smoothed frame time (us) */
u32 gov_busy;                             /* smoothed CPU busy, per mille */
u32 gov_cap = 33333u;                     /* target frame time (us): FRAME RATE 30 / 60 */
u32 g_wait_all;                           /* every wait booked, cumulative (TSC) */
u32 gov_dev_fr;                           /* dev CPU this frame (TSC; DEVFLAV stub fills it) */
u8 g_gmark = 1u;                          /* GPU markers on (the governor needs the GPU span) */
u8 g_gm_samp;                             /* cheap-marker sample counter (every 8th frame: all) */
u8 g_gm_cheap_set = 1u;                   /* cheap GET_REPORT markers (A/B BACK+RIGHT) */
u8 g_gm_cheap = 1u;                       /* effective (off with FULL stats) */
u8 g_gm_kick;                             /* KickOff after each cheap marker (A/B BACK+LEFT) */
u32 g_gm_t0;                              /* marker CPU TSC this frame */
u32 g_gm_cyc;
u8 g_gov_en = 1u;                         /* governor enabled (A/B BACK+LEFT) */
u8 g_popts_on;                            /* ADAPTIVE QUALITY master (from set_popts) */
u8 g_popts_last = 0xFFu;                  /* set_popts last applied (0xFF: apply on frame one) */
u8 g_popts_mask = 0xFEu;                  /* POPT_ALL & ~perf_disable */
u8 g_popts_dis;                           /* ini perf_disable */
u8 g_wb_flag;                             /* window begin seen (41_clear.asm) */
u32 g_clr_n, g_clr_skip;                  /* main-target clears / colour skipped, this frame */
u32 g_clr_last_n, g_clr_last_s;

static const char s_ab_gov[] __attribute__((aligned(2))) = "GOV";
void *ab_slots[4] __attribute__((aligned(4))) = { 0, 0, &g_gov_en, (void *)s_ab_gov };

static u32 gg_per_mille(u32 busy, u32 frame)
{
    u32 q, r;
    __asm__("mull %3\n\tdivl %4" : "=a"(q), "=d"(r) : "0"(busy), "r"(1000u), "r"(frame) : "cc");
    return q;
}

static void gg_radius(void)
{
    g_gov_rs = (float)gov_rad_scale_pm(g_gov_lv) * 0.001f;
}

static s32 gg_step(u32 frame_tsc)
{
    u32 frame_us, cap, waits, busy_tsc, pm, allow, steps, gpu_us, gw_us, h;
    if (!pf_tsc_us) { gg_radius(); return -1; }
    frame_us = frame_tsc / pf_tsc_us;
    if (frame_us > 250000u) { gg_radius(); return -1; }
    gov_ema = (u32)((s32)gov_ema + (((s32)frame_us - (s32)gov_ema) >> 3));
    cap = set_fps ? 16667u : 33333u;
    gov_cap = cap;
    gov_clip_budget = (cap >> 1) * pf_tsc_us;
    g_clip_frame = 0;
    waits = g_wait_all - gov_wl;
    gov_wl = g_wait_all;
#if defined(TELEM) || defined(PLAYTEST)
    waits = waits >= gov_dev_fr ? waits - gov_dev_fr : 0u;
    gov_dev_fr = 0;
#endif
    busy_tsc = frame_tsc >= waits ? frame_tsc - waits : 0u;
    gov_cpu_tsc = busy_tsc;
    pm = gg_per_mille(busy_tsc, frame_tsc);
    if (pm > 1000u) pm = 1000u;
    gov_busy = (u32)((s32)gov_busy + (((s32)pm - (s32)gov_busy) >> 4));
    g_cpu_bound = gov_busy > 950u && gov_ema * 100u > cap * 105u ? 1u : 0u;
    allow = 0;
    if (g_popts_eff & GG_POPT_LTRI) allow |= 2u;
    if (g_popts_eff & GG_POPT_GOV)
        allow |= 4u | 16u | 64u | 128u | GBIT(GL_WLDN) | GBIT(GL_TFILT); /* #1374: folded into ADAPTIVE QUALITY */
    steps = 0;
    if (g_res_cur == GG_DYN_MODE && g_res_pending == 0xFFFFFFFFu && !g_dyn_test) {
        gov_res_maxH = g_dyn_maxH;
        if (g_dyn_maxH > g_dyn_minH)
            steps = (g_dyn_maxH - g_dyn_minH) / 36u;
        if (steps) allow |= 32u;
    }
    gov_res_steps = steps;
    if (!g_gov_en) allow = 0;
    gov_allow = allow;
    pf_wait = &g_wait_all;
    gov_meter[1] = g_lgt_last_us;
    gpu_us = g_gpu_fr_us;
    g_gpu_fr_us = 0;
    gw_us = (g_gw_gpu - gov_gw_prev) / pf_tsc_us;
    gov_gw_prev = g_gw_gpu;
    {   /* #1381: under tb_on=1 (limiter skipped), 60 FPS VSync idle pacing lands in WL_W3 (g_gw_w3).
         * When measured GPU time is already below target, strip that VSync pacing from gw_us so
         * gov_frame_eval/gov_gpu_evidence do not mistake 60 FPS VSync idle for GPU overload. */
        u32 w3_us = (g_gw_w3 - gov_w3_prev) / pf_tsc_us;
        gov_w3_prev = g_gw_w3;
        if (tb_on && gpu_us && gpu_us * 100u <= cap * 95u)
            gw_us = gov_sub(gw_us, w3_us);
    }
    gov_frame(frame_us, busy_tsc / pf_tsc_us, gw_us, gpu_us, cap,
              g_loading_override ? 0u : 1u);
    g_lgt_mr = gov_lv[1] < 1u ? 1u : 0u;
    g_lgt_live = gov_lv[1] < 2u ? 1u : 0u;
    g_gov_lv = gov_lv[2] > 4u ? 4u : gov_lv[2];
    {
        /* #1393: unified branchless adaptive/manual sync (manual set_aniso 0..3 == rungs 3..0) */
        u32 m = -(u32)((gov_allow & GBIT(GL_TFILT)) != 0u);
        tfl_sync_rung((u8)((gov_lv[GL_TFILT] & m) | ((3u - (set_aniso & 3u)) & ~m)));
    }
    wldn_p4_set_gov((u8)gov_lv[GL_WLDN]);
    h = 0xFFFFFFFFu;
#ifdef TELEM
    if (g_dyn_force) {
        if (g_res_cur == GG_DYN_MODE && g_dyn_force != g_dyn_H)
            h = g_dyn_force;
    } else
#endif
    if (gov_allow & 32u) {
        u32 want = gov_res_maxH - 36u * gov_lv[5];
        if (want != g_dyn_H) h = want;
    }
    gg_radius();
    return (s32)h;
}

s32 gov_glue_tick(void)
{
    u32 now = pf_now(), prev = gov_t, frame;
#if defined(TELEM) || defined(PLAYTEST)
    gov_dev_fr = dev_frame();
#endif
    gov_t = now;
    if (!prev) return -1;
    frame = now - prev;
#if defined(TELEM) || defined(PLAYTEST)
    frame = frame > gov_dev_fr ? frame - gov_dev_fr : 1u;
#else
    {
        u32 ovl = g_ovl_fr;
        if (ovl > (frame >> 1)) ovl = frame >> 1;
        frame -= ovl;
    }
#endif
    return gg_step(frame);
}

u8 gov_glue_popts(void)
{
    u8 al = g_popts_on ? (u8)(0x5Eu | 0x80u) : (u8)0x5Eu;
    al = (u8)(al & g_popts_mask);
    g_popts_eff = al;
    return al;
}

void gov_glue_stats_tier(void)
{
    pf_ov_sync();
    if (!set_pstats) {
        xs_cull = 0u;
        xs_upsc = 0u;
        occ_rec_on = 0u;
#if defined(TELEM) || defined(PLAYTEST)
        {
            void *p = __atomic_exchange_n(&occ_rec, (struct orec *)0, __ATOMIC_RELAXED);
            if (p) dv_pool_free(p, OREC_N * (u32)sizeof(struct orec));
        }
#endif
    }
    g_gmark = 1u;
    g_gm_cheap = g_gm_cheap_set;
    g_gm_sel = (set_pstats || g_gm_cheap || !(++g_gm_samp & 7u)) ? 0u : GG_GM_LITE;
    if (set_popts != g_popts_last) {
        g_popts_last = g_popts_on = set_popts;
        gov_glue_popts();
    }
}
#pragma GCC pop_options
#endif
