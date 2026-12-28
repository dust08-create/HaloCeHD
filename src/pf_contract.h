/* pf_contract.h -- narrowed `profiling` ingestion and intra-frame
 * consumer contract types (#477 Backbone Phase B2a).
 *
 * Standalone C11 header: no Halo/occ.c internal dependencies, so strict
 * layer objects and the occ.c unity build can both include it cleanly.
 * Header-only and not yet wired into release code: 0 B release/playtest/dev.
 *
 * Contract source: docs/modules/backbone.md S3.3 (`profiling` is the
 * single measurement producer; ingestion narrows to pf_wait_add /
 * pf_gpu_sample, the overlay formatter takes a pf_ov_state_t snapshot
 * instead of reading governor/culler globals, and v0.2 intra-frame
 * consumers read buffer lifetime/HWM samples for `memory` and pass
 * stall/dependency timings for `scheduler`).
 *
 * This header pins only the shared value types. It declares no
 * ingestion entry points: pf_wait_add(id, cycles) and
 * pf_ov_build(const pf_ov_state_t *) keep their signatures in
 * backbone.md until the B2 wiring slice gives them a home, so nothing
 * here can collide with the existing pf.h declarations in the unity
 * build. All durations are microseconds on the one pf_tsc_us time
 * base (D-arch-94: no assumed clock rate); a sample's first/last and
 * ready/start fields are offsets within their frame.
 * No bitfields (Rule T5); explicit fixed-width types and explicit
 * reserved padding pin every layout below with _Static_assert.
 * Enum fields are stored as uint8_t, as in mem_contract.h, so a
 * struct's layout never depends on the compiler's enum size.
 */
#ifndef H7_PF_CONTRACT_H
#define H7_PF_CONTRACT_H

#include <stddef.h>
#include <stdint.h>

/* What a caller waited on, for pf_wait_add ingestion. NONE is the
 * zero value so a cleared sample never claims a wait happened. */
typedef enum pf_wait_kind_e {
	PF_WAIT_NONE = 0,      /* no wait; stall fields are zero */
	PF_WAIT_GPU_FENCE = 1, /* GPU completion fence / visibility report */
	PF_WAIT_READBACK = 2,  /* GPU-to-CPU readback result */
	PF_WAIT_VSYNC = 3,     /* present / vertical blank pacing */
	PF_WAIT_IO = 4,        /* disk or other device I/O completion */
	PF_WAIT_LOCK = 5       /* CPU-side lock or queue drain */
} pf_wait_kind_t;

/* Who or what a stall is attributed to, for the `scheduler`
 * consumer: the kind says what was waited on, the source says which
 * side of the dependency was late. */
typedef enum pf_stall_src_e {
	PF_STALL_NONE = 0,     /* no stall attributed */
	PF_STALL_GPU = 1,      /* GPU work ahead of the wait was late */
	PF_STALL_CPU = 2,      /* CPU producer work was late */
	PF_STALL_DEP = 3,      /* a named predecessor pass was late */
	PF_STALL_MEMORY = 4,   /* allocation / aliasing / bandwidth bound */
	PF_STALL_PRESENT = 5   /* display pacing, not work, was the bound */
} pf_stall_src_t;

/* One transient buffer's intra-frame lifetime, produced by
 * `profiling` for `memory` elastic sizing and aliasing: when the
 * buffer was first and last touched inside the frame, how many
 * bytes were live, and the high-water mark. phase_mask carries the
 * scheduler-assigned lifetime phases (backbone.md S3.2: aliasing
 * only across non-overlapping masks); 0 means unassigned.
 * buffer_id 0 is no buffer. */
typedef struct pf_lifetime_sample_s {
	uint32_t buffer_id;       /* manager slot ID; 0 = no buffer */
	uint32_t owner_id;        /* owning module ID */
	uint32_t live_bytes;      /* bytes live at sample close */
	uint32_t high_water_bytes; /* peak live bytes inside the frame */
	uint32_t first_use_us;    /* frame offset of first touch */
	uint32_t last_use_us;     /* frame offset of last touch */
	uint16_t phase_mask;      /* scheduler lifetime phases; 0 = none */
	uint8_t flags;            /* opaque producer bits, not validated */
	uint8_t reserved;         /* must be 0 */
} pf_lifetime_sample_t;

/* One pass's stall and dependency timing, produced by `profiling`
 * for `scheduler` reordering/pipelining: when its dependencies were
 * ready, when it actually started, and how long it then stalled.
 * dep_pass_id 0 means no single named predecessor (the ready time
 * still stands). pass_id 0 is no pass. */
typedef struct pf_pass_stall_s {
	uint32_t pass_id;     /* scheduler pass ID; 0 = no pass */
	uint32_t dep_pass_id; /* predecessor blamed; 0 = none named */
	uint32_t ready_us;    /* frame offset dependencies were ready */
	uint32_t start_us;    /* frame offset the pass started */
	uint32_t stall_us;    /* time stalled inside the pass */
	uint8_t wait_kind;    /* pf_wait_kind_t */
	uint8_t stall_src;    /* pf_stall_src_t */
	uint16_t reserved;    /* must be 0 */
} pf_pass_stall_t;

/* Overlay formatter snapshot (backbone.md S3.3): everything
 * pf_ov_build(const pf_ov_state_t *) may read, copied at a safe
 * point so the formatter never reads governor or culler globals
 * directly. headroom_us is signed: negative is over frame budget.
 * frame_id 0 is no frame (before the first close). */
typedef struct pf_ov_state_s {
	uint32_t frame_id;      /* closed frame number; 0 = none yet */
	uint32_t frame_us;      /* frame wall time */
	uint32_t cpu_us;        /* CPU busy inside the frame */
	uint32_t gpu_us;        /* GPU busy inside the frame */
	uint32_t wait_us;       /* total wait/stall inside the frame */
	int32_t headroom_us;    /* budget minus frame; may be negative */
	uint32_t visible_count; /* culler visible count at snapshot */
	uint32_t culled_count;  /* culler culled count at snapshot */
	uint16_t gov_level;     /* governor level at snapshot */
	uint8_t flags;          /* opaque snapshot bits, not validated */
	uint8_t reserved;       /* must be 0 */
} pf_ov_state_t;

_Static_assert(sizeof(pf_lifetime_sample_t) == 28,
	       "pf_lifetime_sample_t layout");
_Static_assert(sizeof(pf_pass_stall_t) == 24, "pf_pass_stall_t layout");
_Static_assert(sizeof(pf_ov_state_t) == 36, "pf_ov_state_t layout");
_Static_assert(offsetof(pf_lifetime_sample_t, phase_mask) == 24,
	       "pf_lifetime_sample_t.phase_mask offset");
_Static_assert(offsetof(pf_lifetime_sample_t, flags) == 26,
	       "pf_lifetime_sample_t.flags offset");
_Static_assert(offsetof(pf_pass_stall_t, wait_kind) == 20,
	       "pf_pass_stall_t.wait_kind offset");
_Static_assert(offsetof(pf_pass_stall_t, stall_src) == 21,
	       "pf_pass_stall_t.stall_src offset");
_Static_assert(offsetof(pf_ov_state_t, headroom_us) == 20,
	       "pf_ov_state_t.headroom_us offset");
_Static_assert(offsetof(pf_ov_state_t, gov_level) == 32,
	       "pf_ov_state_t.gov_level offset");

/* Fail-closed sample validation (backbone.md S5): non-null, a real
 * buffer, enum-free ordering invariants only -- the high-water mark
 * covers the live bytes and the lifetime does not run backwards.
 * A zero-length lifetime (first == last) and an unassigned phase
 * mask are valid: a buffer touched once, or not yet scheduled.
 * Returns 1 when valid, 0 otherwise. Pure: mutates no state. */
static inline int pf_lifetime_sample_valid(const pf_lifetime_sample_t *s)
{
	if (s == NULL)
		return 0;
	if (s->buffer_id == 0u)
		return 0;
	if (s->high_water_bytes < s->live_bytes)
		return 0;
	if (s->last_use_us < s->first_use_us)
		return 0;
	return 1;
}

/* Fail-closed stall validation: non-null, a real pass, enum fields
 * in bounds, the pass did not start before its dependencies were
 * ready, and a stall is attributed exactly when one is timed --
 * PF_WAIT_NONE / PF_STALL_NONE pair with stall_us == 0, and a
 * timed stall names both what was waited on and who was late, so
 * `scheduler` never has to guess. A pass may not blame itself.
 * Returns 1 when valid, 0 otherwise. Pure: mutates no state. */
static inline int pf_pass_stall_valid(const pf_pass_stall_t *s)
{
	if (s == NULL)
		return 0;
	if (s->pass_id == 0u)
		return 0;
	if (s->dep_pass_id == s->pass_id)
		return 0;
	if (s->wait_kind > (uint8_t)PF_WAIT_LOCK)
		return 0;
	if (s->stall_src > (uint8_t)PF_STALL_PRESENT)
		return 0;
	if (s->start_us < s->ready_us)
		return 0;
	if (s->stall_us == 0u)
		return s->wait_kind == (uint8_t)PF_WAIT_NONE &&
		       s->stall_src == (uint8_t)PF_STALL_NONE;
	return s->wait_kind != (uint8_t)PF_WAIT_NONE &&
	       s->stall_src != (uint8_t)PF_STALL_NONE;
}

/* Fail-closed snapshot validation: non-null and internally
 * consistent -- CPU busy and waits are parts of the frame, so
 * neither exceeds frame_us. GPU busy may exceed it (pipelined
 * across the frame boundary) and headroom may be negative, so
 * neither is bounded here. A zero frame (frame_id 0, all zero) is
 * the valid pre-first-close snapshot.
 * Returns 1 when valid, 0 otherwise. Pure: mutates no state. */
static inline int pf_ov_state_valid(const pf_ov_state_t *s)
{
	if (s == NULL)
		return 0;
	if (s->cpu_us > s->frame_us)
		return 0;
	if (s->wait_us > s->frame_us)
		return 0;
	return 1;
}

/* Step 1 (#1390): Live intra-frame elapsed cursor + exact N-1 per-pass
 * breakdown + Queue N+1 CPU submit-lead contract (88 bytes, 4-byte aligned).
 * Written solely by profiling (pf.c) and consumed by Governor v2 checkpoints
 * via pf_intra_snap() and live telemetry/xbx peek. */
typedef struct {
	uint32_t frame_id;
	uint32_t frame_t0_tsc;
	uint32_t elapsed_cpu_us;
	int32_t  n_plus_1_lead_us;
	uint32_t n1_cpu_total_us;
	uint32_t n1_gpu_total_us;
	uint32_t n1_tick_us;
	uint32_t n1_cull_us;
	uint32_t n1_obj_us;
	uint32_t n1_bsp_us;
	uint32_t n1_lgt_us;
	uint32_t n1_seam_us;
	uint32_t n1_fx_us;
	uint32_t n1_ai_us;
	uint32_t n1_cull_gpu_us;
	uint32_t n1_seam_gpu_us;
	uint32_t n1_ptl_gpu_us;
	uint32_t n1_trs_gpu_us;
	uint32_t n1_mirr_gpu_us;
	uint32_t n1_submit_tsc;
	uint32_t n1_gpu_end_tsc;
	uint32_t q_n1_preempt_us;
} pf_intra_t;

_Static_assert(sizeof(pf_intra_t) == 88u, "pf_intra_t must stay 88 bytes");

/* Compute signed Queue N+1 CPU submit lead (us): positive means CPU submitted
 * ahead of GPU end + preempt slack; negative means CPU submit is late. */
static inline int32_t pf_calc_n1_lead(uint32_t gpu_n1_end_us, uint32_t cpu_submit_us,
                                      uint32_t q_n1_preempt_us)
{
	return (int32_t)(gpu_n1_end_us - cpu_submit_us) + (int32_t)q_n1_preempt_us;
}

#endif /* H7_PF_CONTRACT_H */
