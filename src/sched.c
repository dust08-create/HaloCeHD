/* sched.c -- top-level `scheduler` CPU DAG, GPU N+1 slot registry,
 * culler pass registry, and stall-remediation selector (#477 B5b, #1206 Slice 5).
 *
 * Included by src/occ.c (unity build) inside the -Os block right after
 * gov.c. Pure integer/struct logic (no-sse,no-mmx safe for unbracketed callers),
 * zero heap allocation, zero bitfields (Rule T5), Pentium III safe.
 *
 * Contract source: docs/modules/backbone.md S3.6, S4.1, S4.2, S5 and
 * src/sched_contract.h.
 */
#include "sched_contract.h"
#include "pf_contract.h"
#include "gov_contract.h"

#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")

/* Canonical GPU N+1 slot IDs (#1206 Slice 5, backbone.md S3.6). */
#define SCHED_SLOT_N_PLUS_1_OCC 1u

/* Central bb-sched pass registry metadata (backbone.md S3.6, check_bb_sched.go). */
#define SCHED_GROUP_NONE          0u
#define SCHED_GRP_CULL            1u
#define SCHED_ALIAS_FRAME_SCRATCH 1u
#define SCHED_BARRIER_FRAME_END   1u

typedef struct sched_pass_s {
	uint8_t node_idx;
	uint8_t pass_id;
	uint8_t domain;
	uint8_t can_defer;
	uint16_t dep_mask;
	uint16_t phase_mask;
	uint32_t owner_id;
	uint8_t atomic_group;
	uint8_t alias_region;
	uint8_t barrier;
	uint8_t reserved;
	const struct sched_pass_s *deps[2];
} sched_pass_t;

static const sched_pass_t pass_cull_prewb = {
	.node_idx = 0u, .pass_id = (uint8_t)SCHED_PASS_CULL, .domain = (uint8_t)SCHED_DOM_CPU,
	.can_defer = 0u, .dep_mask = 0u, .phase_mask = 0x1u, .owner_id = 0xC100u,
	.atomic_group = SCHED_GRP_CULL, .alias_region = SCHED_ALIAS_FRAME_SCRATCH,
	.barrier = SCHED_BARRIER_FRAME_END, .reserved = 0u, .deps = { NULL, NULL }
};
static const sched_pass_t pass_cull_hyb_slot = {
	.node_idx = 1u, .pass_id = (uint8_t)SCHED_PASS_N_PLUS_1, .domain = (uint8_t)SCHED_DOM_GPU,
	.can_defer = 1u, .dep_mask = (uint16_t)(1u << 0), .phase_mask = 0x2u, .owner_id = 0xC101u,
	.atomic_group = SCHED_GROUP_NONE, .alias_region = 0,
	.barrier = 0u, .reserved = 0u, .deps = { &pass_cull_prewb, NULL }
};
static const sched_pass_t pass_cull_io = {
	.node_idx = 2u, .pass_id = (uint8_t)SCHED_PASS_N_PLUS_1, .domain = (uint8_t)SCHED_DOM_IO,
	.can_defer = 1u, .dep_mask = (uint16_t)(1u << 0), .phase_mask = 0x4u, .owner_id = 0xC104u,
	.atomic_group = SCHED_GROUP_NONE, .alias_region = 0,
	.barrier = 0u, .reserved = 0u, .deps = { &pass_cull_prewb, NULL }
};
static const sched_pass_t pass_cull_restore = {
	.node_idx = 3u, .pass_id = (uint8_t)SCHED_PASS_SAFE_POINT, .domain = (uint8_t)SCHED_DOM_SYNC,
	.can_defer = 0u, .dep_mask = (uint16_t)(1u << 0), .phase_mask = 0x1u, .owner_id = 0xC102u,
	.atomic_group = SCHED_GRP_CULL, .alias_region = SCHED_ALIAS_FRAME_SCRATCH,
	.barrier = SCHED_BARRIER_FRAME_END, .reserved = 0u, .deps = { &pass_cull_prewb, NULL }
};
static const sched_pass_t pass_seam_post = {
	.node_idx = 4u, .pass_id = (uint8_t)SCHED_PASS_GEAA, .domain = (uint8_t)SCHED_DOM_GPU,
	.can_defer = 0u, .dep_mask = (uint16_t)(1u << 3), .phase_mask = 0x2u, .owner_id = 0x5E00u,
	.atomic_group = SCHED_GROUP_NONE, .alias_region = SCHED_ALIAS_FRAME_SCRATCH,
	.barrier = SCHED_BARRIER_FRAME_END, .reserved = 0u, .deps = { &pass_cull_restore, NULL }
};

static const sched_pass_t *sched_passes[SCHED_MAX_NODES] __attribute__((aligned(4)));
static sched_slot_t sched_slots[SCHED_MAX_SLOTS] __attribute__((aligned(4)));
sched_plan_t sched_active_plan __attribute__((aligned(4)));
uint8_t sched_order[SCHED_MAX_NODES] __attribute__((aligned(4)));
static uint8_t sched_slot_count;
static uint8_t sched_valid_flag;
static uint8_t sched_booted;
static uint8_t sched_stall_seen;
uint32_t sched_pass_count;
uint32_t sched_plan_seq;
uint32_t sched_safe_ticks;
uint32_t sched_safe_skips;
uint32_t sched_occ_late_fallbacks;
uint32_t sched_occ_slot_hits;
uint32_t sched_occ_slot_misses;
uint32_t sched_stall_actions[5] __attribute__((aligned(4)));

extern pf_pass_stall_t pf_stall_ring[];
extern u8 pf_stall_head;

static int sched_pass_register(const sched_pass_t *p)
{
	uint32_t i;
	if (!p || sched_pass_count >= (uint32_t)SCHED_MAX_NODES)
		return 0;
	for (i = 0u; i < sched_pass_count; i++) {
		if (sched_passes[i] == p)
			return 1;
	}
	sched_passes[sched_pass_count++] = p;
	return 1;
}

/* Clear active DAG plan, execution order, and slot registry. */
void sched_reset(void)
{
	uint8_t i;
	uint8_t *p;

	p = (uint8_t *)sched_slots;
	for (i = 0u; i < (uint8_t)sizeof(sched_slots); i++)
		p[i] = 0u;
	sched_slot_count = 0u;
	sched_valid_flag = 0u;
	sched_booted = 0u;
	sched_pass_count = 0u;
	for (i = 0u; i < (uint8_t)SCHED_MAX_NODES; i++)
		sched_order[i] = 0u;
	sched_active_plan.seq = 0u;
	sched_active_plan.frame_id = 0u;
	sched_active_plan.budget_us = 0u;
	sched_active_plan.node_count = 0u;
	sched_active_plan.slot_count = 0u;
	sched_active_plan.oom_skip_opt = 0u;
	sched_active_plan.reserved = 0u;
}

/* Register one typed GPU N+1 command-stream slot hook.
 * Fails closed (returns 0, mutates nothing) on null, invalid fields,
 * duplicate slot_id, or full table (>= SCHED_MAX_SLOTS). */
int sched_slot_register(const sched_slot_t *slot)
{
	uint8_t i;

	if (!sched_slot_valid(slot))
		return 0;
	for (i = 0u; i < sched_slot_count; i++) {
		if (sched_slots[i].slot_id == slot->slot_id)
			return 0;
	}
	if (sched_slot_count >= (uint8_t)SCHED_MAX_SLOTS)
		return 0;
	sched_slots[sched_slot_count] = *slot;
	sched_slot_count++;
	return 1;
}

/* Build and commit a validated CPU DAG frame plan using deterministic
 * O(N^2) Kahn topological ordering on dep_mask (zero heap, no recursion).
 * Fails closed (returns 0, leaves last valid/empty plan untouched) on
 * any invalid field, out-of-range dep_mask bit, self-dep, or cycle. */
int sched_plan_build(const sched_plan_t *plan)
{
	uint8_t tmp_order[SCHED_MAX_NODES];
	uint16_t done = 0u;
	uint8_t completed = 0u;
	uint8_t i;

	if (!sched_plan_valid(plan))
		return 0;
	while (completed < plan->node_count) {
		int progressed = 0;

		for (i = 0u; i < plan->node_count; i++) {
			uint16_t bit = (uint16_t)(1u << i);
			if ((done & bit) != 0u)
				continue;
			if ((plan->nodes[i].dep_mask & (uint16_t)(~done)) == 0u) {
				tmp_order[completed] = i;
				done = (uint16_t)(done | bit);
				completed++;
				progressed = 1;
			}
		}
		if (!progressed)
			return 0;
	}
	sched_active_plan = *plan;
	for (i = 0u; i < plan->node_count; i++)
		sched_order[i] = tmp_order[i];
	for (; i < (uint8_t)SCHED_MAX_NODES; i++)
		sched_order[i] = 0u;
	sched_valid_flag = 1u;
	return 1;
}

/* Read-only pointer to the current valid frame plan, or NULL before
 * the first successful sched_plan_build() (or after sched_reset()). */
const sched_plan_t *sched_plan_current(void)
{
	return sched_valid_flag ? &sched_active_plan : NULL;
}

/* Read-only pointer to the topological node execution order matching
 * sched_plan_current(), or NULL when no valid plan is active. */
const uint8_t *sched_plan_order(void)
{
	return sched_valid_flag ? sched_order : NULL;
}

/* Deterministic stall-remediation selector (backbone.md S3.6).
 * Runs BEFORE governor sheds quality. Fails closed to SCHED_STALL_NONE
 * on null or invalid pf_pass_stall_t samples. */
sched_stall_action_t sched_stall_choose(const pf_pass_stall_t *stall)
{
	if (!pf_pass_stall_valid(stall))
		return SCHED_STALL_NONE;
	if (stall->stall_us == 0u ||
	    stall->wait_kind == (uint8_t)PF_WAIT_NONE ||
	    stall->stall_src == (uint8_t)PF_STALL_NONE)
		return SCHED_STALL_NONE;
	if (stall->wait_kind == (uint8_t)PF_WAIT_VSYNC ||
	    stall->stall_src == (uint8_t)PF_STALL_PRESENT)
		return SCHED_STALL_NONE;
	if (sched_valid_flag && (sched_active_plan.oom_skip_opt != 0u || mem_pressure_active() != 0u) &&
	    sched_active_plan.budget_us != 0u &&
	    stall->stall_us >= sched_active_plan.budget_us)
		return SCHED_STALL_SKIP;
	if (stall->wait_kind == (uint8_t)PF_WAIT_READBACK ||
	    stall->wait_kind == (uint8_t)PF_WAIT_GPU_FENCE)
		return SCHED_STALL_PIPELINE;
	if (stall->wait_kind == (uint8_t)PF_WAIT_IO ||
	    stall->wait_kind == (uint8_t)PF_WAIT_LOCK)
		return SCHED_STALL_REORDER;
	return SCHED_STALL_DEFER;
}

static void sched_boot_culler_dag(void)
{
	sched_slot_t occ_slot;
	if (sched_booted)
		return;
	sched_pass_register(&pass_cull_prewb);
	sched_pass_register(&pass_cull_hyb_slot);
	sched_pass_register(&pass_cull_io);
	sched_pass_register(&pass_cull_restore);
	sched_pass_register(&pass_seam_post);
	occ_slot.slot_id = SCHED_SLOT_N_PLUS_1_OCC;
	occ_slot.owner_id = 0xC101u;
	occ_slot.est_cost_us = 0u;
	occ_slot.domain = (uint8_t)SCHED_DOM_GPU;
	occ_slot.enabled = 0u;
	occ_slot.reserved = 0u;
	(void)sched_slot_register(&occ_slot);
	sched_booted = 1u;
}

/* Live window-boundary plan commit (called from governor::gov_frame). */
void sched_frame_begin(const gov_plan_t *gov, uint32_t mem_pressure)
{
	sched_plan_t plan;
	uint32_t i;
	uint8_t *z = (uint8_t *)&plan;

	sched_boot_culler_dag();
	for (i = 0u; i < (uint32_t)sizeof(plan); i++)
		z[i] = 0u;
	plan.seq = ++sched_plan_seq;
	plan.frame_id = gov ? gov->frame_id : 0u;
	plan.budget_us = (gov && gov->target_frame_us) ? gov->target_frame_us : 33333u;
	plan.oom_skip_opt = mem_pressure ? 1u : 0u;
	plan.slot_count = sched_slot_count;
	for (i = 0u; i < (uint32_t)sched_slot_count; i++) {
		plan.slots[i] = sched_slots[i];
		if (plan.slots[i].slot_id == SCHED_SLOT_N_PLUS_1_OCC) {
			plan.slots[i].enabled = (gov_occ_path == OCC_PATH_GPU) ? 1u : 0u;
			plan.slots[i].est_cost_us = pf_med3[PQ_CULL_GPU] ? pf_med3[PQ_CULL_GPU] : (PF_ON(CULL_HYB) ? pf_med3[PQ_CULL_HYB] : 0u);
		}
	}
	plan.node_count = (uint8_t)sched_pass_count;
	for (i = 0u; i < sched_pass_count; i++) {
		const sched_pass_t *sp = sched_passes[i];
		sched_node_t *nd = &plan.nodes[i];
		nd->pass_id = sp->pass_id;
		nd->owner_id = sp->owner_id;
		nd->est_cost_us = (sp->owner_id == 0xC100u) ? pf_med3[PQ_CULL]
		                : (sp->owner_id == 0x5E00u) ? pf_med3[PQ_SEAM] : 0u;
		nd->deadline_us = plan.budget_us;
		nd->dep_mask = sp->dep_mask;
		nd->phase_mask = sp->phase_mask;
		nd->domain = sp->domain;
		nd->stall_action = (uint8_t)SCHED_STALL_NONE;
		nd->flags = sp->can_defer;
		nd->reserved = 0u;
	}
	(void)sched_plan_build(&plan);
}

/* D-arch-162 safe-point dispatcher: drains recorded stalls through sched_stall_choose()
 * and enforces OOM optional-pass skipping without stalling inline. */
uint32_t sched_safe_point(uint32_t opt_pass, uint32_t pass_id)
{
	(void)pass_id;
	sched_safe_ticks++;
	while (sched_stall_seen != pf_stall_head) {
		sched_stall_action_t act = sched_stall_choose(&pf_stall_ring[sched_stall_seen & 15u]);
		if ((uint32_t)act < 5u)
			sched_stall_actions[(uint32_t)act]++;
		sched_stall_seen = (uint8_t)((sched_stall_seen + 1u) & 15u);
	}
	if (opt_pass && ((sched_valid_flag && sched_active_plan.oom_skip_opt != 0u) || mem_pressure_active() != 0u)) {
		sched_safe_skips++;
		return (uint32_t)SCHED_STALL_SKIP;
	}
	return (uint32_t)SCHED_STALL_NONE;
}

uint32_t sched_slot_is_enabled(uint32_t slot_id)
{
	uint8_t i;
	if (!sched_valid_flag)
		return 0u;
	for (i = 0u; i < sched_active_plan.slot_count; i++) {
		if (sched_active_plan.slots[i].slot_id == slot_id)
			return sched_active_plan.slots[i].enabled;
	}
	return 0u;
}

void sched_occ_slot_record(uint32_t hit)
{
	if (hit) sched_occ_slot_hits++;
	else sched_occ_slot_misses++;
}

/* Zero-wait CPU fallback hook for late N+1 GPU occlusion depth fences (#1206 Slice 5). */
uint32_t sched_occ_slot_late(uint32_t frame_no, uint32_t pass_id)
{
	pf_pass_stall_t st = { pass_id, 0xC100u, 0u, 0u, 1u, (uint8_t)PF_WAIT_GPU_FENCE, (uint8_t)PF_STALL_GPU, 0u };
	(void)frame_no;
	(void)pf_stall_record(&st);
	sched_occ_late_fallbacks++;
	return (uint32_t)sched_stall_choose(&st);
}

#pragma GCC pop_options
