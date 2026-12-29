/* SPDX-License-Identifier: MIT
 * tick_sched.h -- Adaptive Tick Scheduler, Physics Sleep & Stride Interp Core (#1415).
 *
 * Standalone C11 header (zero Halo/occ.c internal dependencies), shared by
 * src/tick.c + src/interp.c (unity build) and tools/hosttest/tick_refactor_test.go.
 * Pentium III clean: SSE1/x87 scalar float + 32-bit integer arithmetic only
 * (zero SSE2, zero 64-bit division, zero static .bss).
 */
#ifndef H7_TICK_SCHED_H
#define H7_TICK_SCHED_H

#include <stdint.h>

#define TKS_MAX_OBJ             2048u
#define TKS_SLEEP_TICKS         15u       /* 0.5 s at 30 Hz before rigid-body sleep */
#define TKS_WAKE_PROX_SQ        144.0f    /* 12.0^2 world units player wake radius */
#define TKS_VEL_EPS_SQ          0.0004f   /* 0.02^2 linear velocity/tick threshold */
#define TKS_ANG_EPS_SQ          0.0004f   /* 0.02^2 angular velocity/tick threshold */
#define TKS_NEAR_PAD            5.0f      /* within r + 5.0 wu of camera: always 30 Hz */
#define TKS_HIGH_SPEED_RATIO_SQ 0.25f     /* (v * stride)^2 > 0.25 * r^2 -> stride 1 */

/* Screen-size solid-angle^2 (r^2 / (d^2 * fov_scale^2)) thresholds:
 *   cls 0: offscreen or Hi-Z occluded (always-on static 15 Hz even at gov_lv == 0)
 *   cls 1: visible tiny   (< 0.0004, ~< 2% screen height)
 *   cls 2: visible small  (< 0.0016, ~< 4% screen height)
 *   cls 3: visible medium (< 0.0064, ~< 8% screen height)
 *   cls 4: visible large  (< 0.0256, ~< 16% screen height)
 *   cls 5: hero / near camera / exempt (always 30 Hz) */
#define TKS_S2_TINY   0.0004f
#define TKS_S2_SMALL  0.0016f
#define TKS_S2_MED    0.0064f
#define TKS_S2_LARGE  0.0256f

enum tks_cls_e {
	TKS_CLS_OFFSCREEN = 0u,
	TKS_CLS_TINY      = 1u,
	TKS_CLS_SMALL     = 2u,
	TKS_CLS_MED       = 3u,
	TKS_CLS_LARGE     = 4u,
	TKS_CLS_FULL      = 5u
};

/* Per-object scheduler flags */
#define TKS_FL_OFFSCREEN 0x01u
#define TKS_FL_OCCLUDED  0x02u
#define TKS_FL_RIGID     0x04u
#define TKS_FL_WAKE_REQ  0x08u
#define TKS_FL_ASLEEP    0x10u
#define TKS_FL_EXEMPT    0x20u

/* Compact 16-byte per-object tick scheduler & physics-sleep record. */
typedef struct tks_entry_s {
	uint32_t prev_hp_bits;   /* datum +0x88 health float bits at last check */
	uint32_t prev_sh_bits;   /* datum +0x8C shield float bits at last check */
	uint16_t root_idx;       /* attachment group root datum index */
	uint16_t last_step_tick; /* low 16 bits of sim tick when object last stepped */
	uint8_t  stride;         /* 0=asleep, 1=30Hz, 2=15Hz, 3=10Hz, 4=7.5Hz */
	uint8_t  sleep_cnt;      /* consecutive quiescent ticks (0..TKS_SLEEP_TICKS) */
	uint8_t  flags;          /* TKS_FL_* */
	uint8_t  cls;            /* last screen-size/visibility class (0..5) */
} tks_entry_t;

_Static_assert(sizeof(tks_entry_t) == 16u, "tks_entry_t layout");

/* Unified [gov_lv 0..4][class 0..4] tick divisor table (class 5 is always 1). */
extern const uint8_t tks_div[5][5];

/* Phase-staggered flat-load step predicate (variance <= 1 entity/tick across frames). */
static inline uint8_t tks_phase_match(uint32_t root_idx, uint32_t tick_seq, uint8_t stride)
{
	if (stride == 0u) return 0u;
	if (stride == 1u) return 1u;
	if (stride == 2u) return (uint8_t)(((root_idx ^ tick_seq) & 1u) == 0u);
	if (stride == 3u) return (uint8_t)(((root_idx + tick_seq) % 3u) == 0u);
	return (uint8_t)(((root_idx ^ tick_seq) & 3u) == 0u);
}

/* Stride-aware Interpolation v2 alpha in [0, 1] (zero float division in hot loop). */
static inline float tks_interp_alpha(uint8_t ticks_since_step, uint8_t stride, float subtick_frac)
{
	static const float k_inv[5] = { 1.0f, 1.0f, 0.5f, 0.33333334f, 0.25f };
	float a;
	if (stride <= 1u) return subtick_frac;
	if (stride > 4u) stride = 4u;
	if (ticks_since_step >= stride) return 1.0f;
	a = ((float)ticks_since_step + subtick_frac) * k_inv[stride];
	if (!(a > 0.0f)) return 0.0f;
	return a > 1.0f ? 1.0f : a;
}

uint8_t tks_screen_class(float radius, float dist_sq, float fov_scale_sq,
                         uint8_t in_view, uint8_t hiz_occl);
uint8_t tks_sleep_step(tks_entry_t *e, float dist_sq, float vel_sq, float ang_sq,
                       uint32_t hp_bits, uint32_t sh_bits, uint8_t wake_ev,
                       uint8_t mp_lock);
uint8_t tks_eval_stride(const tks_entry_t *e, uint8_t cls, uint8_t gov_lv,
                        float radius, float vel_sq, uint8_t mp_lock);
uint8_t tks_should_step(tks_entry_t *tbl, uint32_t cap, uint16_t idx, uint16_t root_idx,
                        uint32_t tick_seq, uint8_t cls, uint8_t gov_lv,
                        float radius, float dist_sq, float vel_sq, float ang_sq,
                        uint32_t hp_bits, uint32_t sh_bits, uint8_t wake_ev,
                        uint8_t mp_lock, uint8_t *out_stride);
void    tks_mark_wake(tks_entry_t *tbl, uint32_t cap, uint16_t idx);

#endif /* H7_TICK_SCHED_H */
