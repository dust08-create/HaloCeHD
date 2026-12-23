/* sched.c -- top-level `scheduler` CPU DAG, GPU N+1 slot registry,
 * and stall-remediation selector (#477 Backbone Phase B5b).
 *
 * Included by src/occ.c (unity build) inside the -Os block right after
 * gov.c. Zero heap allocation, zero bitfields (Rule T5), Pentium III
 * safe (-march=pentium3 -msse -mno-sse2).
 *
 * Contract source: docs/modules/backbone.md S3.6, S4.1, S4.2, S5 and
 * src/sched_contract.h.
 */
#include "sched_contract.h"
#include "pf_contract.h"

static sched_slot_t sched_slots[SCHED_MAX_SLOTS] __attribute__((aligned(4)));
static sched_plan_t sched_active_plan __attribute__((aligned(4)));
static uint8_t sched_order[SCHED_MAX_NODES] __attribute__((aligned(4)));
static uint8_t sched_slot_count;
static uint8_t sched_valid_flag;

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
