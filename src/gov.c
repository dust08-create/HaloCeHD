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
#include "gov.h"                         /* #1243 Slice 2 + #1387 Step 3 Governor v2 */
#include "texfilter_modes.h"             /* #1286: tfl_rung_t */
#include "gov_v2.c"                      /* #1387 Step 3: Clean-Sheet Dual-Horizon Core */
extern tfl_rung_t g_tfl_cur;
extern u8 g_tfl_eff;
extern u8 g_lgt_mr, g_lgt_live;
extern u32 g_res_cur;
extern u32 g_dyn_W;
u32 dyn_field_w(u32 lv);
u32 dyn_field_area_q8(u32 lv);
u32 dyn_1080i_h(u32 lv);
u32 dyn_1080i_area_q8(u32 lv);
u32 dyn_predict_save_us(u32 mode, u32 cur_lv, u32 next_lv, u32 gpu_us);
extern void wldn_p4_set_gov(u8 lv);
static gov2_state_t g_gov2 __attribute__((aligned(4)));
static gov2_mem_arb_t g_gov2_arb __attribute__((aligned(4)));
static u8 g_gov2_ready;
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
    { GK_RES, GR_GPU,          8, 0, 0,                       0, 0, 0, 0, 0, 0 },           /* #1190: v=5, g=3 -> impact 8; max = gov_res_steps */
    { GK_GPU, GR_CPU | GR_GPU, 3, 4, PHB(GM_OBJ_) | PHB(GM_FLR_), 150000u, 1500000u, 0, 0, 0, 0 },   /* v=2, g=1 -> impact 3 */
    { GK_GPU, GR_GPU,          5, 1, PHB(GM_P4_),               150000u, 2000000u, 0, 0, 0, 0 },   /* #1297 S3/#1190 GL_WLDN: v=5, g=0, max=1 */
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

static u32 g_gov2_refaults;

PF_CO uint32_t gov_mem_arbiter_tick(uint32_t bn, uint32_t mem_press)
{
    mem_elastic_stat_t snap[GOV_MEM_SNAP_MAX];
    u32 n = mem_elastic_snapshot(snap, GOV_MEM_SNAP_MAX), i, j, updates = 0u, refaults = 0u;
    for (i = 0u; i < n; i++) {
        const mem_elastic_stat_t *s = &snap[i];
        struct gov_cache_ent *reg = 0;
        u32 cost_us, match, w_us, q64, boost, pen = 0u, diff;
        s32 prio;
        refaults += s->miss_count;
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
    g_gov2_refaults = refaults;
    return updates;
}

#ifndef H7_GOV_ARBITER_HOSTTEST
PF_CO static void gov_cache_tick(u32 bn, u32 mem_press)
{
    u32 i;
    const gov2_mem_arb_t *arb = gov_mem_v2_arbiter();
    (void)gov_mem_arbiter_tick(bn, mem_press);
    for (i = 0u; i < gov_cache_n; i++) {
        struct gov_cache_ent *e = &gov_caches[i];
        u32 cost_us, w_us;
        if (!e->active || !e->h || !e->h->id) continue;
        cost_us = gov_stage_us(e->pf_cost_q);
        w_us = gov_dom_match(bn, e->domain) ? cost_us : (cost_us >> 2);
        if (e->dwell) { e->dwell--; continue; }
        if (w_us >= 150u && !(mem_press | arb->psi_refault) && e->h->granted_bytes + e->step_b <= e->max_b) {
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
u32 gov_res_F = 600u, gov_res_changes;    /* overlay / telemetry: F x 1000, changes */
u32 gov_policy = 1;
extern u8 set_aniso; /* ui_opts.c: #1217/#1374/#1393 manual Stage-0 AF (maps to rungs 3..0) */
void tfl_sync_rung(u8 rung);                      /* gpu_rs.c */

static u32 gw_t, gw_n, gw_cpu, gw_gpu, gw_gw, gw_gpun, gw_fr, gw_hy, gw_hyn;
static float gw_ls, gw_lq, gw_se;         /* per-frame limit sum / sum of squares -> window standard error (us) */
static u32 gw_met[GL_N], gw_ph[GPH_N], gw_phn;
static u32 gph_avg[GPH_N], gph_have;      /* last window with samples: GPU us per phase */
static u32 gph_r3[GPH_N][3], gph_med3[GPH_N];  /* #1252: 3-sample rolling median per GPU phase */
static u8  gph_r3_i, gph_r3_n;
static u32 gov_c3[3], gov_g3[3], gov_w3[3]; /* #1252: 3-frame rolling median rings for CPU, GPU & GPU-wait */
static u8  gov_c3_i, gov_c3_n, gov_g3_i, gov_g3_n, gov_w3_i, gov_w3_n;
static u32 gw_under;                      /* us spent UNDER since the last change (telem readout) */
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

u32 gov_cs_en = 1, gov_cs_lv, gov_cs_ptl, gov_cs_changes;
#define GOV_AQ  0x80u                     /* gov_allow bit 7 (asm): ADAPTIVE QUALITY on - the lossy CPU levers too */
#define CL_IP   0                         /* retired slot : kept so the CL_* / gov_cl_lv layout does not move */
#define CL_PTL  1
#define CL_TL   2
#define CL_AI   3                         /* governor AI perception detail (tick.c aip_*) */
#define CL_N    4
static const u8 cl_max[CL_N] = { 0, 4, 4, 4 };
u32 gov_cl_lv[CL_N];                      /* levels (tests / PC) */
u32 gov_cl_est[CL_N];                     /* last window: CPU us / frame the next step would remove (overlay / tests) */
u32 gov_cyc_ip, gov_cyc_ptl;              /* asm: TSC of the interpolation work / particle update since the last frame (ip: pf.c PQ_IP only) */
static u32 gw_cptl, tl_prev[6];
static u32 cm_ptl, cm_tl[6], cm_ai[6], ai_prev[6];       /* us / frame: particles, node matrices per class (full rate) */
static void gcs_apply(void)
{
    gov_cs_ptl = gov_cl_lv[CL_PTL]; gov_tl_lv = gov_cl_lv[CL_TL]; gov_ai_lv = gov_cl_lv[CL_AI];
    gov_cs_lv = gov_cl_lv[CL_PTL] + gov_cl_lv[CL_TL] + gov_cl_lv[CL_AI];   /* (0-12: telemetry nibble) */
}
static const u32 cl_keep[5] = { 1000, 750, 500, 333, 250 };   /* particles kept per mille at each thinning level */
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
static float gov_sqrt(float x);
u32 gov_unr;                              /* retired out-of-reach telemetry slot (zeroed for ABI/peek compat) */
static u16 gph_jit[GPH_N];                /* EMA 1/8 of |phase mean - the previous window's| (us) */
static u32 gph_fresh;                     /* this window brought phase samples */
static u32 gv_ljit, gv_llast, gv_sig;     /* EMA 1/4 of |limit - the previous window's limit| (us), the previous limit, the level signature */
u32 gov_last_lr = 0xFFu;                  /* registry id of the last step (readout) */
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
static u32 gov_omni_us(u32 i)
{
    u32 ph = gov_phase_us(&gl[i]);
    u32 oa = gw_omni ? gw_oarea : gov_oarea;
    u32 sa = gw_omni ? gw_sarea : gov_sarea;
    u32 t = oa + sa;
    return t ? (u32)((float)ph * (float)oa / (float)t) : 0u;
}
static u32 gl_tfilt_est(u32 lv, u32 k)
{
    u32 nxt = lv + k;
    u32 ph, dcost;
    if (nxt >= TFL_RUNG_COUNT) nxt = TFL_RUNG_COUNT - 1u;
    ph = gov_phase_us(&gl[GL_TFILT]);
    dcost = (u32)(g_tfl_cost_q8[lv] - g_tfl_cost_q8[nxt]);
    return (ph * dcost) >> 8;
}
static __attribute__((noinline)) u32 gov_gpu_est(u32 i)
{
    static const u8 rad_q8[4] = { 60u, 68u, 78u, 92u };
    const struct glever *L = &gl[i];
    u32 lv = gov_lv[i], ok = (u32)(lv < L->max), ph, q8;
    if (i == GL_RAD) {
        ph = gov_omni_us(i);
        q8 = rad_q8[lv < 4u ? lv : 3u];
    } else {
        ph = gov_phase_us(L);
        q8 = (i == GL_DEC) ? 64u : (i == GL_WLDN) ? 115u : 20u;
    }
    return ((ph * q8) >> 8) & (0u - ok);
}

/* ---- GEAA: S-HYB path hook (#1093 Phase 1) ---- */
#define SEAM_PATH_CPU 0u
#define SEAM_PATH_HYB 1u                  /* S-HYB (seam_hyb.c) */
static u32 seam_hyb_path(u32 aq, u32 over, u32 under, u32 cpu, u32 gpu, u32 tgt, u32 nfr);   /* (seam_hyb.c): the SEAM path for the window */
extern u32 seam_hyb_pend;                 /* seam_hyb.c: a path switch pending / converting */
static u32 gw_nlast;                      /* the frames of the window just closed */
u32 gov_seam_fn;                          /* seam.c writes: gov_pf_n of the last seam_frame_begin (SEAM drawing) */
u32 gov_seam_hyw, gov_seam_hyf, gov_seam_path;   /* hybrid hook: this window would use S-HYB, frames counted, the path in use */

/* ---- Resolution pixel-share model (feeds GL_RES step saving & telemetry) ---- */
static float gr_p(u32 lv)                 /* pixels at level lv / pixels at max (1080I FIELD/1080I: area_q8/256, 720p: (H/maxH)^2) */
{
    u32 ov = (u32)(lv > gov_res_steps);
    u32 clv = (lv & ~(0u - ov)) | (gov_res_steps & (0u - ov));
    u32 is_f = (u32)(g_res_cur == 7u);
    u32 is_i = (u32)(g_res_cur == 4u);
    u32 aq = (dyn_field_area_q8(lv) & (0u - is_f)) | (dyn_1080i_area_q8(lv) & (0u - is_i));
    float is_tab = (float)(is_f | is_i);
    float h = (float)(gov_res_maxH - clv * GR_STEP) / (float)gov_res_maxH;
    return (1.0f - is_tab) * (h * h) + is_tab * ((float)aq * (1.0f / 256.0f));
}
#define GR_HYV   6000.0f
static float gr_hyf = 5000.0f, gr_hynow;  /* fixed part (us); window mean of the measured upscale */
static float gr_hy(u32 lv) { return lv ? gr_hyf + GR_HYV * gr_p(lv) : 0.0f; }
static float gr_scene(u32 g, u32 lv)      /* the GPU time without our upscale */
{
    float s = (float)g - (lv ? (gr_hynow > 0.0f ? gr_hynow : gr_hy(lv)) : 0.0f);
    return s > (float)g * 0.2f ? s : (float)g * 0.2f;
}
static float gr_predict_s(float s, u32 lv_from, u32 lv_to)
{
    float p0 = gr_p(lv_from), p1 = gr_p(lv_to), f = gr_F * p0 / (gr_F * p0 + 1.0f - gr_F);
    return s * (1.0f - f + f * p1 / p0) + gr_hy(lv_to);
}
static float gr_predict(u32 g, u32 lv_from, u32 lv_to)
{
    return gr_predict_s(gr_scene(g, lv_from), lv_from, lv_to);
}
static void gr_hpush(u32 g)
{
    u32 i, lv = gov_lv[GL_RES];
    if (!g) return;
    for (i = GR_HN - 1u; i; i--) { gr_hs[i] = gr_hs[i - 1u]; gr_hl[i] = gr_hl[i - 1u]; }
    gr_hs[0] = (u32)gr_scene(g, lv); gr_hl[0] = lv;
    if (gr_hn < GR_HN) gr_hn++;
}
static u32 gr_med(void)
{
    u32 lv = gov_lv[GL_RES], i; float v[GR_HN], t;
    for (i = 0; i < gr_hn; i++) v[i] = gr_predict_s((float)gr_hs[i], gr_hl[i], lv);
    if (gr_hn < 2u) return 0;
    if (v[0] > v[1]) { t = v[0]; v[0] = v[1]; v[1] = t; }
    if (gr_hn == 2u) return (u32)v[1];
    if (v[2] < v[0]) return (u32)v[0];
    return (u32)(v[2] > v[1] ? v[1] : v[2]);
}
static float gov_sqrt(float x)
{
    float r = x > 1.0f ? x * 0.5f : 1.0f; u32 k;
    if (x <= 0.0f) return 0.0f;
    for (k = 0; k < 12; k++) r = 0.5f * (r + x / r);
    return r;
}
#define LR_RK(r, id) (u8)((r) << 4 | (id))
u8 lr_ord[LR_N] = { LR_RK(0, LR_SPATH), LR_RK(0, LR_OPATH), LR_RK(0, LR_LTRI), LR_RK(3, LR_DEC), LR_RK(4, LR_PTL),
                    LR_RK(4, LR_AI), LR_RK(4, LR_TL), LR_RK(5, LR_RAD), LR_RK(6, LR_TFILT), LR_RK(6, LR_GEAA), LR_RK(7, LR_ODT), LR_RK(8, LR_RES), 0xFFu };
PF_CO static void gov_wclr(void)
{
    u32 i;
    gw_t = gw_n = gw_cpu = gw_gpu = gw_gw = gw_gpun = gw_phn = gw_hy = gw_hyn = gw_cptl = 0; gw_ls = gw_lq = 0.0f;
    gov_zero(gw_met, GL_N);
    gov_zero(gw_ph, GPH_N);
    for (i = 0; i < 6u; i++) { tl_prev[i] = tkd_full[i] + att_full[i]; ai_prev[i] = aip_full[i]; }
}
#if defined(RATE_LEV) && !defined(TELEM)
#define gov_frame gov_frame_core               /* #330: rate_apply runs after the core (wrapper below) */
#endif
#ifdef TELEM
static u32 gov_windows;                  /* telem: windows closed */
struct gov_tl { u32 w0, d0; };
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
    { LR_RES,  GL_RES,  LR_FGL, GOV_WT(5u, 3u) }, /* GOV_LEV_RES:  v=5, g=3 (#1190 calibrated) */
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
static u32 gov_la_tgt = 33333u;
#ifdef TELEM
u32 gov_la_hits;                          /* #1260/#1387: frames trimmed by intra-frame checkpoints */
#endif

static void gov_v2_reset(void)
{
    gov2_init(&g_gov2);
    g_gov2.base_lv[GK2_TFILT] = TFL_RUNG_STOCK;
    gov2_frame_start(&g_gov2);
    g_gov2_arb.w_cpu_q8 = 0u; g_gov2_arb.w_gpu_q8 = 0u;
    g_gov2_arb.mem_press = 0u; g_gov2_arb.psi_refault = 0u;
    g_gov2_refaults = 0u;
}

PF_CO const gov2_mem_arb_t *gov_mem_v2_arbiter(void)
{
    return &g_gov2_arb;
}

static __attribute__((target("no-sse,no-mmx"))) u16 gov2_allow_mask(u32 allow_res_shed)
{
    u32 a = gov_allow;
    u32 shd_ok = (u32)(((a & GBIT(GL_SHD)) != 0u) & ((gov_odt_en | gov_shd_en) != 0u));
    u32 res_ok = (u32)(((a & GBIT(GL_RES)) != 0u) & (gov_res_steps != 0u) &
                       ((allow_res_shed | g_gov2.base_lv[GK2_RES]) != 0u));
    u32 cs_ok  = (u32)((gov_cs_en != 0u) & ((a & GOV_AQ) != 0u));
    u32 m = (((a >> GL_DEC) & 1u) << GK2_DEC)
          | (((a >> GL_RAD) & 1u) << GK2_RAD)
          | (((a >> GL_TFILT) & 1u) << GK2_TFILT)
          | (shd_ok << GK2_SHD)
          | (((a >> 8) & 1u) << GK2_WLDN)
          | (res_ok << GK2_RES)
          | (((a >> GL_LTRI) & 1u) << GK2_LTRI)
          | (cs_ok * ((1u << GK2_PTL) | (1u << GK2_TL) | (1u << GK2_AI)));
    return (u16)m;
}

static void gov2_apply_levers(const u8 lv[GOV2_KNOB_N])
{
    gov_lv[GL_LTRI]  = (gov_allow & GBIT(GL_LTRI))  ? (u32)lv[GK2_LTRI]  : 0u;
    gov_lv[GL_RAD]   = (gov_allow & GBIT(GL_RAD))   ? (u32)lv[GK2_RAD]   : 0u;
    gov_lv[GL_TFILT] = (gov_allow & GBIT(GL_TFILT)) ? (u32)lv[GK2_TFILT] : TFL_RUNG_STOCK;
    gov_lv[GL_DEC]   = (gov_allow & GBIT(GL_DEC))   ? (u32)lv[GK2_DEC]   : 0u;
    gov_lv[GL_RES]   = (gov_allow & GBIT(GL_RES))   ? (u32)lv[GK2_RES]   : 0u;
    gov_lv[GL_SHD]   = (gov_allow & GBIT(GL_SHD))   ? (u32)lv[GK2_SHD]   : 0u;
    gov_lv[GL_WLDN]  = (gov_allow & GBIT(GL_WLDN))  ? (u32)lv[GK2_WLDN]  : 0u;
    if (gov_lv[GL_RES] > gov_res_steps) gov_lv[GL_RES] = gov_res_steps;
    gov_cl_lv[CL_PTL] = (gov_cs_en && (gov_allow & GOV_AQ)) ? (u32)lv[GK2_PTL] : 0u;
    gov_cl_lv[CL_TL]  = (gov_cs_en && (gov_allow & GOV_AQ)) ? (u32)lv[GK2_TL]  : 0u;
    gov_cl_lv[CL_AI]  = (gov_cs_en && (gov_allow & GOV_AQ)) ? (u32)lv[GK2_AI]  : 0u;
    gcs_apply();
    gov_shd_lv = gov_shd_en ? gov_lv[GL_SHD] : 0u;
    gov_lod_k  = gov_odt_en ? gov_lod_tab[gov_lv[GL_SHD] > 4u ? 4u : gov_lv[GL_SHD]] : 1.0f;
}

static void gov2_set_save(u32 k, u32 est)
{
    est = est > 65535u ? 65535u : est;
    if (est || !g_gov2.base_lv[k])
        g_gov2.knobs[k].step_save_us = (u16)est;
}

static void gov2_set_save_nz(u32 k, u32 est)
{
    u32 cur = g_gov2.knobs[k].step_save_us;
    est = est > 65535u ? 65535u : est;
    g_gov2.knobs[k].step_save_us = (u16)(est ? est : cur);
}

PF_CO static void gov2_sync_knobs(u32 gpu)
{
    u32 j, ltri_us, lv, nxt, pr;
    g_gov2.knobs[GK2_RES].max_step = (u8)(gov_res_steps > 255u ? 255u : gov_res_steps);
    if (gph_have) {
        gov2_set_save(GK2_DEC,   gov_gpu_est(GL_DEC));
        gov2_set_save(GK2_RAD,   gov_gpu_est(GL_RAD));
        gov2_set_save(GK2_TFILT, gl_tfilt_est(g_gov2.base_lv[GK2_TFILT], 1u));
        gov2_set_save(GK2_SHD,   gov_gpu_est(GL_SHD));
        gov2_set_save(GK2_WLDN,  gov_gpu_est(GL_WLDN));
    }
    lv = g_gov2.base_lv[GK2_RES];
    nxt = lv + (u32)(lv < gov_res_steps);
    pr = (u32)(s32)gr_predict(gpu, lv, nxt);
    {
        u32 is_f    = (u32)(g_res_cur == 7u);
        u32 is_i    = (u32)(g_res_cur == 4u);
        u32 use_tab = is_f | is_i;
        u32 dm      = (2u & (0u - is_f)) | (1u & (0u - is_i));
        u32 gt      = (u32)(gpu > pr);
        u32 sv6     = ((gpu - pr) & (0u - gt)) | (1100u & ~(0u - gt));
        u32 svt     = dyn_predict_save_us(dm, lv, nxt, gpu);
        u32 sv      = (svt & (0u - use_tab)) | (sv6 & ~(0u - use_tab));
        u32 nz      = (u32)(sv != 0u);
        gov2_set_save(GK2_RES, (sv & (0u - nz)) | (1100u & ~(0u - nz)));
    }
    ltri_us = lr_own_ok(LR_LTRI, GR_CPU) ? lr_own(LR_LTRI, GR_CPU, &j) : 0u;
    gov2_set_save(GK2_LTRI, ltri_us ? ltri_us : 500u);
    gov2_set_save_nz(GK2_PTL, gov_cl_est[CL_PTL]);
    gov2_set_save_nz(GK2_TL,  gov_cl_est[CL_TL]);
    gov2_set_save_nz(GK2_AI,  gov_cl_est[CL_AI]);
}

/* Transient 1-frame intra-frame apply (NEVER touches GL_DEC -> zero blood-splatter flicker). */
static __attribute__((target("no-sse,no-mmx"))) void gov2_apply_intra(const u8 lv[GOV2_KNOB_N])
{
    gov_lv[GL_LTRI]   = lv[GK2_LTRI];
    g_lgt_mr          = lv[GK2_LTRI] < 1u ? 1u : 0u;
    g_lgt_live        = lv[GK2_LTRI] < 2u ? 1u : 0u;
    gov_cl_lv[CL_PTL] = lv[GK2_PTL];
    gov_cs_ptl        = lv[GK2_PTL];
    gov_lv[GL_WLDN]   = lv[GK2_WLDN];
    wldn_p4_set_gov(lv[GK2_WLDN]);
}

/* #1387 Step 3: 5-checkpoint intra-frame remaining-budget evaluator (no-sse,no-mmx). */
__attribute__((target("no-sse,no-mmx"))) void gov_checkpoint(uint32_t cp_id)
{
    pf_intra_t snap;
    u32 rem_n1;
    if (!g_gov2_ready) return;
    pf_intra_snap(&snap);
    rem_n1 = snap.n1_seam_us;
    if (cp_id <= GOV2_CP_BSP1) rem_n1 += snap.n1_lgt_us;
    if (cp_id <= GOV2_CP_OBJ)  rem_n1 += snap.n1_bsp_us;
    if (cp_id <= GOV2_CP_CULL) rem_n1 += snap.n1_obj_us;
    if (cp_id == GOV2_CP_TICK) rem_n1 += snap.n1_cull_us;
    if (gov2_intra_eval(&g_gov2, cp_id, snap.elapsed_cpu_us, rem_n1,
                        snap.n_plus_1_lead_us, gov_la_tgt, gov2_allow_mask(0u))) {
        gov2_apply_intra(g_gov2.intra_lv);
#ifdef TELEM
        gov_la_hits++;
#endif
    }
}

/* Invoked at render-window phase markers from gpu_markers.c (no-sse,no-mmx). */
static __attribute__((target("no-sse,no-mmx"))) void gov_la_step(u32 marker, u32 gm_wb, u32 gm_lgt, u32 gm_pres)
{
    if (marker == gm_wb) {
        if (g_gov2_ready) gov2_frame_start(&g_gov2);
        gov_checkpoint(GOV2_CP_TICK);
    } else if (marker == 2u) {
        gov_checkpoint(GOV2_CP_CULL);
    } else if (marker == 3u) {
        gov_checkpoint(GOV2_CP_OBJ);
    } else if (marker == 4u) {
        gov_checkpoint(GOV2_CP_BSP1);
    } else if (marker == gm_lgt) {
        gov_checkpoint(GOV2_CP_LGT);
    } else if (marker == gm_pres && g_gov2.trim_mask) {
        gov2_apply_intra(g_gov2.base_lv);
    }
}

static u32 gov_ui_map;                   /* the last frame's map was the UI map (main menu) */
void gov_frame(u32 frame_us, u32 cpu_us, u32 gpu_wait_us, u32 gpu_us, u32 target_us, u32 active)
{
#ifdef TELEM
    struct gov_tl tl_ __attribute__((cleanup(gov_tl_end))) = { gov_windows, dev_total };
    telem_frame(frame_us, cpu_us, gpu_wait_us, gpu_us, target_us, active);
#endif
    PF_GOV_SCOPE();                                                      /* the governor's own CPU (pf.c PQ_GOV) */
    u32 i, cpu, gpu, gw, lim, bn, over, under;
    if (!g_gov2_ready) { gov_v2_reset(); g_gov2_ready = 1u; }
    { u32 ui = *(volatile u16 *)STK_MAP_TYPE == 2u;                      /* D-arch-156: the menu is governed, but never shares learning with a map */
      if (ui != gov_ui_map) { gov_ui_map = ui; gov_reset(); } }
    pf_frame(frame_us, cpu_us, gpu_wait_us, active);                     /* close the frame's attribution buckets */
#ifdef PLAYTEST
    pt_frame(frame_us, cpu_us, gpu_us);
#endif
    gov_pf_fr = frame_us; gov_pf_cpu = cpu_us; gov_pf_tgt = active && frame_us <= 250000u ? target_us : 0u; gov_pf_n++;
    if (gpu_us) { gov_pf_gpu = gpu_us; gov_pf_gage = 0; } else if (gov_pf_gage < 255u) gov_pf_gage++;
    gov_seam_hyf += gov_seam_hyw;                                        /* frames that would use the hybrid SEAM path */
    if (!gov_odt_en && !gov_shd_en) gov_allow &= ~(1u << GL_SHD);
    gov_allow &= ~(1u << GL_OCC); /* GL_OCC reserved; GL_WLDN enabled via GOV_AQ */
    gl[GL_RES].max = (u8)(gov_res_steps > 255u ? 255u : gov_res_steps);
    if (!active || frame_us > 250000u || !target_us) {
        gov_wclr();
        gov_ph_new = 0; gr_hn = 0; gov_gpu_lim = 0;
        gph_r3_i = gph_r3_n = gov_c3_i = gov_c3_n = gov_g3_i = gov_g3_n = gov_w3_i = gov_w3_n = 0u;
        gov_omni = gov_oarea = gov_sarea = 0;
        gov_cyc_ip = gov_cyc_ptl = 0;
        g_gov2.trim_mask = 0u;
        gov2_apply_levers(g_gov2.base_lv);
        return;
    }
    if (g_res_cur == 7u && target_us > 15500u) target_us = 15500u; /* #1189: 1080i field 60 Hz drop guard (-1.17 ms margin) */
    gov_la_tgt = target_us;
    {   /* #1252: 3-frame rolling median feeds window telemetry & phase samples */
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
        for (i = 0; i < GL_N; i++) gw_met[i] += gov_meter[i];
        gw_cptl += gov_cyc_ptl; gov_cyc_ip = gov_cyc_ptl = 0;
        if (gov_ph_new) {
            u8 idx = gph_r3_i;
            gov_ph_new = 0; gw_phn++;
            gph_r3_i = (u8)(idx == 2u ? 0u : idx + 1u);
            if (gph_r3_n < 3u) gph_r3_n++;
            for (i = 0; i < GPH_N; i++) {
                u32 p = gov_ph[i] < 200000u ? gov_ph[i] : 0u;
                gw_ph[i] += p;
                gph_r3[i][idx] = p;
                gph_med3[i] = gph_r3_n == 1u ? p
                            : gph_r3_n == 2u ? ((gph_r3[i][0] >> 1) + (gph_r3[i][1] >> 1) + ((gph_r3[i][0] & gph_r3[i][1]) & 1u))
                                             : gov_med3_u32(gph_r3[i][0], gph_r3[i][1], gph_r3[i][2]);
            }
            gph_have = 1;
        }
    }
    /* #1387 Step 3: Per-frame Governor v2 Dual-Horizon steady-state update + Memory v2 arbiter weights */
    {
        pf_intra_t snap;
        u32 g_in, c_in, active_fr, mp;
        s32 lead_in;
        int act;
        pf_intra_snap(&snap);
        {
            u32 g_fb = snap.n1_gpu_total_us ? snap.n1_gpu_total_us : gov_pf_gpu;
            g_in = gpu_us ? gpu_us : g_fb;
        }
        active_fr = cpu_us + gpu_wait_us;
        if (active_fr > g_in && g_in * 100u >= cpu_us * 85u) g_in = active_fr;
        c_in = snap.n1_cpu_total_us;
        lead_in = snap.n1_submit_tsc ? snap.n_plus_1_lead_us : 0;
        act = seam_hyb_pend ? 0 : gov2_step_inter(&g_gov2, c_in, g_in, lead_in, target_us,
                                                  gov2_allow_mask(gov_gpu_lim), (u8)(g_gov2.trim_mask != 0u));
        if (act != 0) {
            gov_probes++;
            if (act > 0) { gov_kept++; gov_last_state = 3u; }
            else         { gov_last_state = 5u; }
            gov_last_lever = g_gov2.last_knob;
            gov_last_lr = g_gov2.last_knob;
            gov_res_changes += (u32)(g_gov2.last_knob == GK2_RES);
            gov_cs_changes  += (u32)(g_gov2.last_knob >= GK2_PTL);
        }
        gov2_frame_start(&g_gov2);
        gov2_apply_levers(g_gov2.base_lv);
        mp = mem_pressure_active();
        gov2_mem_weights(&g_gov2, target_us, (u8)mp, g_gov2_refaults, &g_gov2_arb);
    }
    if (gw_t < GW_US) return;
    {   /* noise is learned only across windows at the same lever levels */
        u32 sg = gov_cs_lv * 4099u;
        for (i = 0; i < GL_N; i++) sg = sg * 31u + gov_lv[i];
        for (i = 0; i < CL_N; i++) sg = sg * 7u + gov_cl_lv[i];
        pf_jskip = sg != gv_sig; gv_sig = sg;
    }
    pf_window();                                                         /* publish the window's bucket means / maxima */
    cpu = gw_cpu / gw_n; gw = gw_gw / gw_n; gpu = gw_gpun ? gw_gpu / gw_gpun : 0;
    {   /* lossy-lever meters, us per frame */
        u32 k = pf_k();
        cm_ptl = gw_cptl / gw_n / k; gw_cptl = 0;
        for (i = 0; i < 6u; i++) { cm_tl[i] = (tkd_full[i] + att_full[i] - tl_prev[i]) / gw_n / k; tl_prev[i] = tkd_full[i] + att_full[i]; cm_ai[i] = (aip_full[i] - ai_prev[i]) / gw_n / k; ai_prev[i] = aip_full[i]; }
        for (i = 0; i < CL_N; i++) gov_cl_est[i] = cl_est(i);
    }
    gw_fr = gw_t / gw_n;
    gw_omni = gov_omni; gw_oarea = gov_oarea; gw_sarea = gov_sarea; gov_omni = gov_oarea = gov_sarea = 0;
    for (i = 0; i < GL_N; i++) { gov_last_met[i] = gw_met[i] / gw_n; gw_met[i] = 0; }
    gph_fresh = gw_phn != 0;
    if (gw_phn) {
        for (i = 0; i < GPH_N; i++) {
            u32 m = gw_ph[i] / gw_phn, d = m > gph_avg[i] ? m - gph_avg[i] : gph_avg[i] - m;
            if (gph_have && !pf_jskip) gph_jit[i] = (u16)((s32)gph_jit[i] + ((s32)(d < 65535u ? d : 65535u) - (s32)gph_jit[i]) / 8);
            gph_avg[i] = m; gw_ph[i] = 0;
        }
        gph_have = 1; gw_phn = 0;
    }
    {
        float m = gw_ls / (float)gw_n, v = gw_lq / (float)gw_n - m * m;
        gw_se = gov_sqrt(v > 0.0f ? v / (float)gw_n : 0.0f);
        gov_last_se = (u32)gw_se;
    }
    gw_nlast = gw_n;
    gw_t = gw_n = gw_cpu = gw_gpu = gw_gw = gw_gpun = 0; gw_ls = gw_lq = 0.0f;
    if (gw_hyn) {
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
    gov_frame_eval(gw_fr, cpu, gpu, gw, target_us, &lim, &bn, &over, &under);
    { u32 d = lim > gv_llast ? lim - gv_llast : gv_llast - lim; if (gv_llast) gv_ljit = gv_ljit ? gv_ljit + (u32)(((s32)d - (s32)gv_ljit) / 4) : d; gv_llast = lim; }
    {
        gov_fr_us = gw_fr; gov_gw_us = gw; gov_slack_us = gov_sub(gw_fr, cpu + gw);
        gov_gpu_why = gov_gpu_evidence(gw_fr, cpu, gw, gpu, target_us);
        gov_gpu_lim = (gov_gpu_why & (GE_GPUWAIT | GE_LATE)) ? 1u : 0u;
        gr_hpush(gpu);
        gov_gpu_med = gr_med();
    }
    gov_last_cpu = cpu; gov_last_gpu = gpu; gov_last_lim = lim; gov_last_target = target_us; gov_last_bn = bn;
    if (under) gw_under += GW_US; else gw_under = 0;
    {   /* #1286/#1341/#1374: real-time GPU cost meter for active texture filtering */
        u32 tex_us = pf_wph_us[3] + pf_wph_us[4] + pf_wph_us[8] + pf_wph_us[12] + pf_wph_us[14];
        u32 q = tfl_cur_q8();
        u32 adapt_tfl = (gov_allow & GBIT(GL_TFILT)) ? 1u : 0u;
        u32 base = (0u - (u32)(adapt_tfl == 0u)) & 46u;
        u32 eff = 0u - (u32)((g_tfl_eff | adapt_tfl) != 0u);
        u32 d = (q > base ? q - base : 0u) & eff;
        pf_mean[PQ_TFILT_GPU] = (tex_us * d) >> 8;
    }
    gov2_sync_knobs(gpu);
    {
        const gov2_mem_arb_t *arb = gov_mem_v2_arbiter();
        u32 mp = arb->mem_press;
        gov_plan_sync(target_us, bn, mp);
        gov_cache_tick(bn, mp);
        gov_occ_cht_tick(mp);
        gov_opath_tick(bn, over, under, gpu, target_us);
    }
    gov_seam_hyw = gov_pf_n - gov_seam_fn <= 2u && !(gov_allow & GOV_AQ) && bn == GR_CPU && over;
    gov_seam_path = seam_hyb_path(!!(gov_allow & GOV_AQ), over, under, cpu, gpu, target_us, gw_nlast) ? SEAM_PATH_HYB : SEAM_PATH_CPU;
}

#ifdef RATE_LEV
#include "playtest/pt_rate.c"   /* #330 rating builds (H720_RATE): the owner-pinned lever, after the core */
#endif
#ifdef TELEM
struct gwhy { u8 state, lever, fl, seq; u16 own, band; s16 gain; u16 reach, lim, tgt; };
#define GWHY_N 32u
struct gwhy gov_whyr[GWHY_N];
u32 gov_whyn;
static u16 gw16(u32 v) { return (u16)(v > 65535u ? 65535u : v); }
static void gwhy_push(u32 st)
{
    struct gwhy *w = &gov_whyr[gov_whyn++ % GWHY_N];
    w->state = (u8)st; w->lever = (u8)gov_last_lr; w->fl = (u8)gov_last_bn; w->seq = (u8)gov_windows;
    w->own = 0u; w->band = 0u; w->gain = 0; w->reach = 0u;
    w->lim = gw16(gov_last_lim); w->tgt = gw16(gov_last_target);
}
u32 telem_gov_cost;
static void telem_window(u32 judged, u32 ok, u32 shed, u32 base);
static __attribute__((noinline)) void gov_tl_end(struct gov_tl *t)
{
#ifdef RATE_LEV
    rate_apply();
#endif
    if (gov_windows != t->w0) {
        u32 st = gov_last_state;
        telem_window(0u, 0u, st == 3u ? 1u : 0u, 0u);
        if (st) gwhy_push(st);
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
        gov_lv[i] = (i == GL_TFILT) ? TFL_RUNG_STOCK : 0u;
        gw_met[i] = 0;
    }
    gov_v2_reset();
    g_gov2_ready = 1u;
    gw_t = gw_n = gw_cpu = gw_gpu = gw_gw = gw_gpun = gw_phn = gw_under = 0;
    gov_zero(gw_ph, GPH_N); gov_zero(gph_avg, GPH_N); gov_zero(gph_med3, GPH_N);
    gov_zero(&gph_r3[0][0], GPH_N * 3u); gph_r3_i = gph_r3_n = gov_c3_i = gov_c3_n = gov_g3_i = gov_g3_n = gov_w3_i = gov_w3_n = 0u;
    gph_have = 0; gov_ph_new = 0; gov_omni = gw_omni = gov_oarea = gw_oarea = gov_sarea = gw_sarea = 0; gw_ls = gw_lq = gw_se = 0.0f;
    gr_hyf = 5000.0f; gr_hynow = 0.0f; gw_hy = gw_hyn = 0;
    gr_F = 0.6f; gr_hn = 0; gov_gpu_lim = gov_gpu_why = gov_gpu_med = 0; gov_res_F = 600u; gov_res_changes = 0;
    for (i = 0; i < CL_N; i++) { gov_cl_lv[i] = 0; gov_cl_est[i] = 0; }
    gov_meter[GL_SEAM] = 0;
    gov_seam_hyw = gov_seam_hyf = 0; gov_seam_path = SEAM_PATH_CPU; gov_seam_fn = 0;
    gov_occ_path = OCC_PATH_GPU; gov_opath_cnt = 0u; gov_opath_dwell = 0u;
    occ_cht = 8u; gov_cht_dwell = 0u;
    for (i = 0u; i < gov_cache_n; i++) gov_caches[i].dwell = 0u;
    cm_ptl = 0; gw_cptl = 0; for (i = 0; i < 6u; i++) { cm_tl[i] = cm_ai[i] = 0; tl_prev[i] = tkd_full[i] + att_full[i]; ai_prev[i] = aip_full[i]; }
    pf_clear();
    {
        u8 *z = (u8 *)lr_gain; for (k = 0; k < sizeof lr_gain; k++) z[k] = 0;
        for (i = 0; i < GPH_N; i++) gph_jit[i] = 0;
        gov_zero(pf_jit, PQ_LIVE);
        gph_fresh = gv_ljit = gv_llast = gv_sig = 0; gov_unr = 0;
    }
    gov_cs_lv = 0; gcs_apply(); gov_cs_changes = 0;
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
    {
        u32 ok_pend = (u32)(g_res_pending == 0xFFFFFFFFu) & (u32)(!g_dyn_test);
        u32 is_dyn6 = ok_pend & (u32)(g_res_cur == GG_DYN_MODE);
        u32 is_108i = ok_pend & (u32)(g_res_cur == 4u) & (u32)(g_dyn_H != 0u);
        u32 is_fld7 = ok_pend & (u32)(g_res_cur == 7u) & (u32)(g_dyn_H == 540u);
        u32 dh      = (g_dyn_maxH - g_dyn_minH) & (0u - (u32)(g_dyn_maxH > g_dyn_minH));
        u32 s6      = (dh / 36u) & (0u - is_dyn6);
        u32 s47     = 5u & (0u - (is_108i | is_fld7));
        u32 any_dyn = is_dyn6 | is_108i | is_fld7;
        gov_res_maxH = (g_dyn_maxH & (0u - any_dyn)) | (gov_res_maxH & ~(0u - any_dyn));
        steps = s6 | s47;
        allow |= 32u & (0u - (u32)(steps != 0u));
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
        u32 is_f = (u32)(g_res_cur == 7u);
        u32 is_i = (u32)(g_res_cur == 4u);
        u32 is_6 = (is_f | is_i) ^ 1u;
        u32 want = (dyn_field_w(gov_lv[5]) & (0u - is_f))
                 | (dyn_1080i_h(gov_lv[5]) & (0u - is_i))
                 | ((gov_res_maxH - 36u * gov_lv[5]) & (0u - is_6));
        u32 cur  = (g_dyn_W & (0u - is_f)) | (g_dyn_H & ~(0u - is_f));
        if (want != cur) h = want;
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
