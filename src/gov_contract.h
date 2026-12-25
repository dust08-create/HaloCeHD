/* gov_contract.h -- canonical `governor` lever & plan contract types
 * (#477 Backbone Phase B4a2).
 *
 * Standalone C11 header: no Halo/occ.c internal dependencies, so strict
 * layer objects and the occ.c unity build can both include it cleanly.
 * Header-only and not yet wired into release code: 0 B release/playtest/dev.
 *
 * Contract source: docs/modules/backbone.md S3.5 (cost judgment,
 * owner-weighted visual/gameplay shed order, single `const gov_plan_t *`
 * read by Phase B4b ASM glue 42_gov_glue_ab.asm, 47_waits_limiter.asm,
 * 53_cpu_levers.asm), S4.2 (memory wins OOM precedence), and S5
 * (invalid plans fail closed), as simplified by the owner-ratified
 * 2026-12-18 8-lever emergent spec (docs/modules/governor.md): the
 * governor manages only the 8 sheddable levers below, shed depth/order
 * is emergent from each lever's rolling 3-frame median measured cost
 * (est_saving_us) against CPU (targeting N+1) / GPU headroom weighted
 * by the owner's visual/gameplay impact scores, and there are no
 * artificial never/light/allow cap tiers. Interpolation (`ip`) is not
 * governed at all: it stays purely `frame`-owned (src/interp.c) plus
 * MOD OPTIONS, with zero governor coupling, so it is never auto-shed.
 *
 * No bitfields (Rule T5); explicit fixed-width types and explicit
 * reserved padding pin every layout below with _Static_assert so ASM
 * glue can rely on exact byte offsets. Enum fields are stored as
 * uint8_t, matching src/mem_contract.h, so struct layouts never depend
 * on the compiler's enum size.
 */
#ifndef H7_GOV_CONTRACT_H
#define H7_GOV_CONTRACT_H

#include <stddef.h>
#include <stdint.h>

/* Fixed number of canonical governor levers: the 8 active sheddable
 * levers dec, ptl, shd, rad, tl, geaa, res, ai (docs/modules/
 * governor.md). `ip` is deliberately absent (frame-owned, above). */
#define GOV_LEVER_COUNT 8u

/* Canonical governor lever identifiers, dense from 0. Kept free of a
 * sentinel *_COUNT enumerator so -Wswitch-enum enforces exhaustive
 * handling over the real levers only. */
typedef enum gov_lever_id_e {
	GOV_LEV_RAD = 0,  /* radial / draw-distance lever */
	GOV_LEV_DEC = 1,  /* decal LOD / overlap limit (D-arch-126/146) */
	GOV_LEV_RES = 2,  /* dynamic render resolution */
	GOV_LEV_SHD = 3,  /* shadow quality / batching */
	GOV_LEV_GEAA = 4, /* GEAA anti-aliasing */
	GOV_LEV_PTL = 5,  /* particles */
	GOV_LEV_TL = 6,   /* transparency / lights */
	GOV_LEV_AI = 7    /* AI / CPU-side tick work */
} gov_lever_id_t;

/* Reason a governor lever or plan is reducing quality below stock.
 * NONE is the zero value so a cleared struct never claims a shed. */
typedef enum gov_shed_reason_e {
	GOV_SHED_NONE = 0,         /* full quality; no active reduction */
	GOV_SHED_GPU_BOUND = 1,    /* completed GPU span over target */
	GOV_SHED_CPU_BOUND = 2,    /* CPU busy time over target */
	GOV_SHED_MEM_PRESSURE = 3  /* OOM precedence: memory wins (S4.2) */
} gov_shed_reason_t;

/* Per-lever configuration and current decision inside gov_plan_t.
 * visual_weight and gameplay_weight carry the owner's ratified impact
 * scores (visual 0-5, gameplay 0-5; exact per-lever table in
 * docs/modules/governor.md) and are validated to that range below;
 * shed order is emergent from est_saving_us weighted by these scores,
 * never from a cap tier. max_step is only the lever's natural
 * hardware/menu step count. `flags` is opaque to this header and
 * reserved for Phase B4b glue negotiation. */
typedef struct gov_lever_cfg_s {
	uint8_t lever_id;         /* gov_lever_id_t */
	uint8_t max_step;         /* natural hardware/menu step count */
	uint8_t current_step;     /* active step: 0 = full, <= max_step */
	uint8_t shed_reason;      /* gov_shed_reason_t */
	uint16_t visual_weight;   /* owner visual-impact score, 0-5 */
	uint16_t gameplay_weight; /* owner gameplay-impact score, 0-5 */
	uint32_t est_saving_us;   /* rolling 3-frame median measured cost /
	                           * predicted saving per step (pf_tsc_us) */
	uint32_t flags;           /* opaque glue bits, not validated */
} gov_lever_cfg_t;

/* Immutable per-window / per-frame plan published by `governor` and
 * read by `scheduler`, `frame`, and Phase B4b ASM glue through a
 * single `const gov_plan_t *` pointer instead of scattered globals.
 * res_target_w and res_target_h are either both 0 (stock/unchanged)
 * or both > 0. `reserved` must be 0. */
typedef struct gov_plan_s {
	uint32_t seq;                          /* monotonic plan seq; 0 = none */
	uint32_t frame_id;                     /* frame snapshot responded to */
	uint32_t target_frame_us;              /* target frame budget (us) */
	uint32_t res_target_w;                 /* 0 = unchanged, else > 0 */
	uint32_t res_target_h;                 /* 0 = unchanged, else > 0 */
	uint8_t active_shed_reason;            /* gov_shed_reason_t */
	uint8_t mem_pressure;                  /* non-zero = memory pressure */
	uint8_t lever_count;                   /* populated levers[] count */
	uint8_t reserved;                      /* must be 0 */
	gov_lever_cfg_t levers[GOV_LEVER_COUNT]; /* per-lever cfg & step */
} gov_plan_t;

/* Pinned ABI layout assertions (identical on 32-bit i686 & 64-bit host). */
_Static_assert(sizeof(gov_lever_cfg_t) == 16, "gov_lever_cfg_t layout");
_Static_assert(offsetof(gov_lever_cfg_t, lever_id) == 0,
	       "gov_lever_cfg_t.lever_id offset");
_Static_assert(offsetof(gov_lever_cfg_t, max_step) == 1,
	       "gov_lever_cfg_t.max_step offset");
_Static_assert(offsetof(gov_lever_cfg_t, current_step) == 2,
	       "gov_lever_cfg_t.current_step offset");
_Static_assert(offsetof(gov_lever_cfg_t, shed_reason) == 3,
	       "gov_lever_cfg_t.shed_reason offset");
_Static_assert(offsetof(gov_lever_cfg_t, visual_weight) == 4,
	       "gov_lever_cfg_t.visual_weight offset");
_Static_assert(offsetof(gov_lever_cfg_t, gameplay_weight) == 6,
	       "gov_lever_cfg_t.gameplay_weight offset");
_Static_assert(offsetof(gov_lever_cfg_t, est_saving_us) == 8,
	       "gov_lever_cfg_t.est_saving_us offset");
_Static_assert(offsetof(gov_lever_cfg_t, flags) == 12,
	       "gov_lever_cfg_t.flags offset");

_Static_assert(sizeof(gov_plan_t) == 152, "gov_plan_t layout");
_Static_assert(offsetof(gov_plan_t, seq) == 0, "gov_plan_t.seq offset");
_Static_assert(offsetof(gov_plan_t, frame_id) == 4,
	       "gov_plan_t.frame_id offset");
_Static_assert(offsetof(gov_plan_t, target_frame_us) == 8,
	       "gov_plan_t.target_frame_us offset");
_Static_assert(offsetof(gov_plan_t, res_target_w) == 12,
	       "gov_plan_t.res_target_w offset");
_Static_assert(offsetof(gov_plan_t, res_target_h) == 16,
	       "gov_plan_t.res_target_h offset");
_Static_assert(offsetof(gov_plan_t, active_shed_reason) == 20,
	       "gov_plan_t.active_shed_reason offset");
_Static_assert(offsetof(gov_plan_t, mem_pressure) == 21,
	       "gov_plan_t.mem_pressure offset");
_Static_assert(offsetof(gov_plan_t, lever_count) == 22,
	       "gov_plan_t.lever_count offset");
_Static_assert(offsetof(gov_plan_t, reserved) == 23,
	       "gov_plan_t.reserved offset");
_Static_assert(offsetof(gov_plan_t, levers) == 24,
	       "gov_plan_t.levers offset");

/* Fail-closed per-lever validation (backbone.md S5): non-null, enum
 * fields in bounds, impact scores within the ratified 0-5 range, and
 * current_step <= max_step.
 * Returns 1 when valid, 0 otherwise. Pure: mutates no state. */
static inline int gov_lever_cfg_valid(const gov_lever_cfg_t *c)
{
	if (c == NULL)
		return 0;
	if (c->lever_id > (uint8_t)GOV_LEV_AI)
		return 0;
	if (c->shed_reason > (uint8_t)GOV_SHED_MEM_PRESSURE)
		return 0;
	if (c->visual_weight > 5u || c->gameplay_weight > 5u)
		return 0;
	if (c->current_step > c->max_step)
		return 0;
	return 1;
}

/* Fail-closed plan validation (backbone.md S5): non-null, reserved == 0,
 * active_shed_reason in bounds, lever_count <= GOV_LEVER_COUNT,
 * res_target_w/h either both 0 or both > 0, and every populated
 * levers[0..lever_count-1] entry passes gov_lever_cfg_valid().
 * Returns 1 when valid, 0 otherwise. Pure: mutates no state. */
static inline int gov_plan_valid(const gov_plan_t *p)
{
	uint8_t i;

	if (p == NULL)
		return 0;
	if (p->reserved != 0u)
		return 0;
	if (p->active_shed_reason > (uint8_t)GOV_SHED_MEM_PRESSURE)
		return 0;
	if (p->lever_count > (uint8_t)GOV_LEVER_COUNT)
		return 0;
	if ((p->res_target_w == 0u) != (p->res_target_h == 0u))
		return 0;
	for (i = 0u; i < p->lever_count; i++) {
		if (!gov_lever_cfg_valid(&p->levers[i]))
			return 0;
	}
	return 1;
}

/* 1 when a valid plan is actively shedding (either active_shed_reason is
 * non-NONE or at least one populated lever has current_step > 0), 0 when
 * at full quality or invalid. Pure: mutates no state. */
static inline int gov_plan_is_shedding(const gov_plan_t *p)
{
	uint8_t i;

	if (!gov_plan_valid(p))
		return 0;
	if (p->active_shed_reason != (uint8_t)GOV_SHED_NONE)
		return 1;
	for (i = 0u; i < p->lever_count; i++) {
		if (p->levers[i].current_step > 0u)
			return 1;
	}
	return 0;
}

/* Rolling 3-sample median (single-frame spike rejection, integer-only). */
static inline uint32_t gov_med3_u32(uint32_t a, uint32_t b, uint32_t c)
{
	if (a > b) {
		uint32_t t = a;
		a = b;
		b = t;
	}
	if (b > c) {
		b = c;
		if (a > b)
			b = a;
	}
	return b;
}

/* Combined owner visual + gameplay impact weight (0..10; 0 = zero-impact). */
static inline uint32_t gov_impact_weight(uint32_t visual_weight,
					 uint32_t gameplay_weight)
{
	return visual_weight + gameplay_weight;
}

/* Algorithmic shed efficiency score: expected_bottleneck_us_saved / impact_weight.
 * Zero-impact levers (impact_weight == 0) always outrank lossy levers (scored in
 * the high bit); lossy levers scale by 16 for integer precision without 64-bit
 * division. Returns 0 when est_saving_us == 0. */
static inline uint32_t gov_shed_score(uint32_t est_saving_us,
				      uint32_t impact_weight)
{
	uint32_t s;

	if (est_saving_us == 0u)
		return 0u;
	if (impact_weight == 0u)
		return 0x80000000u |
		       (est_saving_us > 0x7FFFFFFFu ? 0x7FFFFFFFu : est_saving_us);
	s = (est_saving_us > 0x07FFFFFFu ? 0x07FFFFFFu : est_saving_us) * 16u /
	    impact_weight;
	return s != 0u ? s : 1u;
}

/* Dynamic-light radius scale in per-mille for GL_RAD step (0..4 => 1000..500).
 * Clamped to a strict 50% (500 per-mille) floor so lights never vanish. */
static inline uint32_t gov_rad_scale_pm(uint32_t step)
{
	if (step > 4u)
		step = 4u;
	return 1000u - 125u * step;
}

/* Proportional velocity step sizing (#1252):
 * Probes +1 step when step_save_us is unmeasured; once a step's real saving
 * is observed, accelerates or decelerates to close deficit_us within
 * rem_steps (reacts in ~N frames for an N-step knob instead of crawling). */
static inline uint32_t gov_vel_steps(uint32_t deficit_us, uint32_t step_save_us,
				     uint32_t rem_steps)
{
	uint32_t want;

	if (rem_steps == 0u || deficit_us == 0u)
		return 0u;
	if (step_save_us == 0u)
		return 1u;
	want = (deficit_us + (step_save_us >> 1)) / step_save_us;
	if (want < 1u)
		want = 1u;
	if (want > rem_steps)
		want = rem_steps;
	return want;
}

/* Bounded own-measure noise band (#1252):
 * Floor max(150 us, 2% of own_us); jitter term capped at own_us / 12 (~8.3%)
 * so transient camera jitter never rejects a real >= 10% phase saving. */
static inline uint32_t gov_judge_band(uint32_t own_us, uint32_t jit_us)
{
	uint32_t b = own_us * 2u / 100u;
	uint32_t cap = own_us / 12u;

	if (b < 150u)
		b = 150u;
	if (cap < b)
		cap = b;
	if (jit_us > b)
		b = jit_us < cap ? jit_us : cap;
	return b;
}

/* Frame limit, bottleneck, and over/under evaluation (#1252).
 * active_fr = cpu_us + gw_us accounts for serialized CPU+GPU sync stalls while
 * excluding vsync/limiter idle sleep (frame_us - active_fr).
 * out_bn: 1 = CPU-bound (GR_CPU), 2 = GPU-bound (GR_GPU). */
static inline void gov_frame_eval(uint32_t frame_us, uint32_t cpu_us,
				  uint32_t gpu_us, uint32_t gw_us,
				  uint32_t target_us, uint32_t *out_lim,
				  uint32_t *out_bn, uint32_t *out_over,
				  uint32_t *out_under)
{
	uint32_t active_fr = cpu_us + gw_us;
	uint32_t lim = cpu_us > gpu_us ? cpu_us : gpu_us;
	uint32_t bn;

	if (active_fr > lim)
		lim = active_fr;
	bn = (gpu_us > cpu_us + cpu_us / 10u ||
	      (gw_us * 10u > frame_us && gpu_us * 100u >= cpu_us * 85u))
		     ? 2u
		     : 1u;
	if (out_lim)
		*out_lim = lim;
	if (out_bn)
		*out_bn = bn;
	if (out_over)
		*out_over = (target_us != 0u && lim * 100u > target_us * 92u) ? 1u : 0u;
	if (out_under)
		*out_under = (target_us != 0u && lim * 100u < target_us * 85u) ? 1u : 0u;
}

#endif /* H7_GOV_CONTRACT_H */
