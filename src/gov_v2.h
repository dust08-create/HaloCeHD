/* SPDX-License-Identifier: MIT
 * gov_v2.h -- Clean-Sheet Governor v2 Dual-Horizon Core (#1387).
 *
 * Standalone C11 header (zero Halo/occ.c internal dependencies), shared by
 * src/gov.c (in the occ.c unity build) and tools/hosttest/gov_v2_test.go.
 * Pure 32-bit integer arithmetic (zero SSE2, zero 64-bit division).
 */
#ifndef H7_GOV_V2_H
#define H7_GOV_V2_H

#include <stdint.h>

/* Bottleneck bitmask */
#define GOV2_BN_NONE   0u
#define GOV2_BN_CPU    1u
#define GOV2_BN_GPU    2u
#define GOV2_BN_N1     4u

/* Knob & intra-frame checkpoint counts */
#define GOV2_KNOB_N    10u
#define GOV2_CP_N      5u /* CP_TICK, CP_CULL, CP_OBJ, CP_BSP1, CP_LGT */

enum gov2_cp_e {
	GOV2_CP_TICK = 0u,
	GOV2_CP_CULL = 1u,
	GOV2_CP_OBJ  = 2u,
	GOV2_CP_BSP1 = 3u,
	GOV2_CP_LGT  = 4u
};

/* Transient intra-frame trim mask (NEVER includes GK2_DEC -> zero decal flicker) */
#define GOV2_TRIM_LTRI 0x01u
#define GOV2_TRIM_PTL  0x02u
#define GOV2_TRIM_WLDN 0x04u

/* Per-knob behavioral flags */
#define GOV2_KF_SMOOTH_DWELL 0x01u /* base_lv only + blood-decal anti-pop dwell (GK2_DEC) */

/* Asymmetric deadband, hysteresis, dwell & online EWMA Gain ID constants (#1387/#1456) */
#define GOV2_DEADBAND_SHED_US  0     /* Hard VSync ceiling: sustained gpu_eff > tgt_us sheds to lock 60.0 FPS */
#define GOV2_DEADBAND_REST_US  400   /* Minimum under-target margin before integrating restore */
#define GOV2_REST_HYST_US      350u  /* Schmitt-trigger hysteresis margin above EWMA-measured step_save_us */
#define GOV2_DWELL_DEC_30HZ    30u   /* ~1.0 s blood-decal anti-pop dwell @ 30 Hz (GK2_DEC only) */
#define GOV2_DWELL_DEC_60HZ    60u   /* ~1.0 s blood-decal anti-pop dwell @ 60 Hz (GK2_DEC only) */
#define GOV2_DWELL_REST_FR     8u    /* Short ~133 ms @ 60 Hz noise-rejection gate for first restore */
#define GOV2_DWELL_CHAIN_FR    4u    /* Smooth 4-frame (~67 ms) consecutive-rung cadence (matches GID settle) */
#define GOV2_GID_SETTLE_FR     4u    /* 1f GPU pipeline lag + 3f med3 flush */
#define GOV2_GID_ORTH_MAX_US   1200u /* Stationarity guard on orthogonal CPU/GPU domain */
#define GOV2_GID_MIN_FLOOR     50u   /* Physical lower clamp for accepted direct step observation (us) */
#define GOV2_GID_MAX_CEIL      12000u /* Physical upper bound for single-step observation (us) */
#define GOV2_PSI_REFAULT_THR   4u

/* Canonical Governor v2 knob IDs (CL_IP strictly excluded -- frame-owned) */
enum gov2_knob_id_e {
	GK2_DEC   = 0u, /* GL_DEC:   decal LOD / stack (v=1, g=0; smooth dwell) */
	GK2_RAD   = 1u, /* GL_RAD:   omni light radius (v=3, g=2) */
	GK2_TFILT = 2u, /* GL_TFILT: adaptive trilinear/AF ladder (v=4, g=0) */
	GK2_SHD   = 3u, /* GL_SHD:   object detail / shadow LOD (v=2, g=1) */
	GK2_WLDN  = 4u, /* GL_WLDN:  Pass 4 bumped->flat cubemap (v=4, g=0) */
	GK2_RES   = 5u, /* GL_RES:   dynamic render resolution (v=5, g=2) */
	GK2_LTRI  = 6u, /* GL_LTRI:  light per-draw clip (v=0, g=0; zero-impact) */
	GK2_PTL   = 7u, /* CL_PTL:   particle creation thinning (v=2, g=1) */
	GK2_TL    = 8u, /* CL_TL:    tick pose detail (v=4, g=2) */
	GK2_AI    = 9u  /* CL_AI:    AI perception detail (v=0, g=5) */
};

/* Static knob metadata (ZERO hardcoded microsecond costs -- enforced by bb-pf-gov). */
typedef struct gov2_knob_spec_s {
	uint8_t max_step;
	uint8_t bn_mask;
	uint8_t vis_cost_q4; /* owner (v+g)*16; zero-impact LTRI = 4 */
	uint8_t flags;       /* GOV2_KF_* */
} gov2_knob_spec_t;

_Static_assert(sizeof(gov2_knob_spec_t) == 4u, "gov2_knob_spec_t layout");

typedef struct gov2_knob_s {
	uint8_t  max_step;
	uint8_t  bn_mask;
	uint8_t  vis_cost_q4;  /* owner (v+g)*16; zero-impact LTRI = 4 */
	uint8_t  flags;        /* GOV2_KF_* */
	uint16_t step_save_us; /* Runtime-only measured cost (us): 0 until live profiler/EWMA measures */
	uint16_t live_est_us;  /* Latest live profiler estimate (us) from gov2_sync_knobs() */
} gov2_knob_t;

_Static_assert(sizeof(gov2_knob_t) == 8u, "gov2_knob_t layout");

/* Online Per-Knob Integer Q8 EWMA Gain Identification (#1456, 76 B BSS, 0 heap). */
typedef struct gov2_gid_s {
	uint32_t gain_q8[GOV2_KNOB_N]; /* 40 B: Q8 EWMA measured step_save_us */
	uint32_t pre_us;               /*  4 B: pre-step primary med3 */
	uint32_t pre_other_us;         /*  4 B: pre-step orthogonal med3 */
	uint16_t obs_cnt[GOV2_KNOB_N]; /* 20 B: accepted online observations per knob */
	uint8_t  pend_knob;            /*  1 B: 0..GOV2_KNOB_N-1 or 0xFF idle */
	int8_t   pend_dir;             /*  1 B: +1 shed, -1 restore */
	uint8_t  wait_fr;              /*  1 B: settle countdown */
	uint8_t  trim_seen;            /*  1 B: intra_trimmed latched during settle */
	uint8_t  dirty_fr;             /*  1 B: pipeline/med3 settle lockout across rapid steps */
	uint8_t  pre_trim_mask;        /*  1 B: intra-frame trim_mask at step arm (stationarity check) */
	uint8_t  rsv[2];               /*  2 B: 4-byte struct alignment */
} gov2_gid_t;

_Static_assert(sizeof(gov2_gid_t) == 76u, "gov2_gid_t <= 128B");

typedef struct gov2_state_s {
	uint32_t    r_cpu[3];
	uint32_t    r_gpu[3];
	int32_t     r_lead[3];
	uint32_t    r_idx;
	uint32_t    tail_us[GOV2_CP_N];
	int32_t     pi_i;
	uint16_t    dwell_fr[GOV2_KNOB_N];
	uint8_t     base_lv[GOV2_KNOB_N];  /* Smooth inter-frame baseline (never mutated mid-frame) */
	uint8_t     intra_lv[GOV2_KNOB_N]; /* Transient 1-frame shadow reset at frame start/Present */
	uint8_t     trim_mask;
	uint8_t     last_bn;
	uint8_t     last_knob;
	uint8_t     ltri_ok;    /* 1=GPU has headroom for GL_LTRI CPU->GPU trade */
	uint8_t     rest_chain; /* 1=sustained headroom restore chain active (4f rung cadence) */
	uint8_t     rsv[3];
	gov2_knob_t knobs[GOV2_KNOB_N];
	gov2_gid_t  gid;
} gov2_state_t;

/* Memory v2 Arbiter seam (ready for #1380 MmV2GetApi @ ordinal 453 & current memory.h). */
typedef struct gov2_mem_arb_s {
	uint16_t w_cpu_q8;    /* 0..255 CPU bottleneck weight (boosted on N+1 starve) */
	uint16_t w_gpu_q8;    /* 0..255 GPU bottleneck weight */
	uint8_t  mem_press;   /* 0=normal, 1=elevated, 2=critical */
	uint8_t  psi_refault; /* 1=PSI refault thrash guard active */
	uint8_t  rsv[2];
} gov2_mem_arb_t;

_Static_assert(sizeof(gov2_mem_arb_t) == 8u, "gov2_mem_arb_t layout");

/* Effective non-pace GPU frame demand (#1456):
 * Sums real GPU execution (gpu_busy_us, which already includes pre-Present game work
 * gov_busy_pp = GM_PRESENT..FL0 minus overlay) plus non-pace CPU->GPU starve gaps
 * (gpu_starve_us). Strictly excludes GPU_PACE wait and NEVER counts VBlank sleep inside
 * D3D_PRESENT (gpu_flip_us) as GPU load when the frame meets its deadline (incl. NTSC
 * 59.94 Hz = 16,683 us + VBlank jitter). Only when frame_us genuinely misses target_us
 * (frame_us > target_us + 200 us) AND base GPU demand is near saturation
 * (base + 1000 us >= target_us) is the real flip-stall overshoot
 * min(gpu_flip_us, frame_us - base) added so 58-59 FPS misses shed to lock 60.0 FPS. */
static inline uint32_t gov2_gpu_eff_us(uint32_t gpu_busy_us,
                                       uint32_t gpu_starve_us,
                                       uint32_t gpu_flip_us,
                                       uint32_t frame_us,
                                       uint32_t target_us)
{
	uint32_t base, gap, flip_over;
	if (!gpu_busy_us)
		return 0u;
	base = gpu_busy_us + gpu_starve_us;
	if (frame_us > target_us + 200u && frame_us > base && base + 1000u >= target_us) {
		gap = frame_us - base;
		flip_over = gpu_flip_us < gap ? gpu_flip_us : gap;
		base += flip_over;
	}
	return base;
}

static inline uint32_t gov2_med3u(uint32_t a, uint32_t b, uint32_t c)
{
	uint32_t lo = a < b ? a : b;
	uint32_t hi = a > b ? a : b;
	uint32_t m  = hi < c ? hi : c;
	return lo > m ? lo : m;
}

static inline int32_t gov2_med3s(int32_t a, int32_t b, int32_t c)
{
	int32_t lo = a < b ? a : b;
	int32_t hi = a > b ? a : b;
	int32_t m  = hi < c ? hi : c;
	return lo > m ? lo : m;
}

static inline uint32_t gov2_mem_keep_score(uint8_t vis_impact, uint32_t cpu_us_per_mb,
                                           uint32_t gpu_us_per_mb, uint16_t miss_cnt,
                                           const gov2_mem_arb_t *arb)
{
	uint32_t perf = ((uint32_t)arb->w_cpu_q8 * cpu_us_per_mb +
	                 (uint32_t)arb->w_gpu_q8 * gpu_us_per_mb) >> 8;
	uint32_t psi_bonus = (uint32_t)(-(int32_t)((arb->psi_refault != 0u) & (miss_cnt != 0u))) & 512u;
	return ((uint32_t)vis_impact << 8) + perf + ((uint32_t)miss_cnt << 6) + psi_bonus;
}

void     gov2_init(gov2_state_t *g);
void     gov2_gid_reset(gov2_state_t *g);
void     gov2_set_live_est(gov2_state_t *g, uint32_t k, uint32_t est_us);
void     gov2_frame_start(gov2_state_t *g);
uint8_t  gov2_intra_eval(gov2_state_t *g, uint32_t cp, uint32_t elapsed_us,
                         uint32_t rem_n1_us, int32_t lead_us, uint32_t tgt_us,
                         uint16_t allow_mask);
int      gov2_step_inter(gov2_state_t *g, uint32_t cpu_us, uint32_t gpu_us,
                         int32_t lead_us, uint32_t tgt_us, uint16_t allow_mask,
                         uint8_t intra_trimmed);
void     gov2_mem_weights(const gov2_state_t *g, uint32_t tgt_us,
                          uint8_t mem_press, uint32_t refaults,
                          gov2_mem_arb_t *out);

#endif /* H7_GOV_V2_H */
