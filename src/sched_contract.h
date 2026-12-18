/* sched_contract.h -- top-level `scheduler` CPU DAG, GPU N+1 slot,
 * and stall-reordering contract types (#477 Backbone Phase B5a).
 *
 * Standalone C11 header: no Halo/occ.c internal dependencies, so strict
 * layer objects and the occ.c unity build can both include it cleanly.
 * Header-only and not yet wired into release code: 0 B release/playtest/dev.
 *
 * Contract source: docs/modules/backbone.md S3.6 (dedicated top-level
 * L3 module from day one: CPU dependency + deadline DAG, GPU N+1
 * command-stream slot hooks, owns benchmark-surfaced stalls/waits for
 * reordering/pipelining, runs BEFORE `governor` sheds quality),
 * S4.1 (D-arch-162 serial safe-point chain), S4.2 (OOM precedence),
 * and S5 (invalid plans fail closed).
 *
 * No bitfields (Rule T5); explicit fixed-width types and explicit
 * reserved padding pin every layout below with _Static_assert. Enum
 * fields are stored as uint8_t, matching src/mem_contract.h, so struct
 * layouts never depend on the compiler's enum size.
 */
#ifndef H7_SCHED_CONTRACT_H
#define H7_SCHED_CONTRACT_H

#include <stddef.h>
#include <stdint.h>

/* Fixed DAG and slot bounds for one serialized frame plan. Keeping
 * SCHED_MAX_NODES == 16 lets dependency masks fit cleanly in uint16_t
 * with zero heap allocation and deterministic O(N^2) cycle detection. */
#define SCHED_MAX_NODES 16u
#define SCHED_MAX_SLOTS 4u

/* Execution domain for a DAG node or GPU slot hook. */
typedef enum sched_domain_e {
	SCHED_DOM_CPU = 0,  /* CPU-side work */
	SCHED_DOM_GPU = 1,  /* GPU command-stream work */
	SCHED_DOM_SYNC = 2, /* safe-point / fence / wait boundary */
	SCHED_DOM_IO = 3    /* async or polled device I/O */
} sched_domain_t;

/* Canonical pass identifiers modeled by the Phase-1 CPU DAG. NONE is
 * the zero value so a cleared node is never treated as an active pass. */
typedef enum sched_pass_id_e {
	SCHED_PASS_NONE = 0,        /* empty / unused node */
	SCHED_PASS_FRAME_BEGIN = 1, /* fc_window / lifetime binding */
	SCHED_PASS_CULL = 2,        /* occlusion / visibility culling */
	SCHED_PASS_SHADOW = 3,      /* shadow atlas pass */
	SCHED_PASS_WORLD = 4,       /* main world geometry / lighting */
	SCHED_PASS_FX = 5,          /* particles / transparency / decals */
	SCHED_PASS_GEAA = 6,        /* GEAA / resolve */
	SCHED_PASS_UI = 7,          /* HUD / stats overlay */
	SCHED_PASS_SAFE_POINT = 8,  /* D-arch-162 serial chain */
	SCHED_PASS_N_PLUS_1 = 9     /* offloaded N+1 GPU hook slot */
} sched_pass_id_t;

/* Action chosen for a benchmark-surfaced stall/wait (backbone.md S3.6
 * stall & wait ownership rule). NONE means no stall remediation. */
typedef enum sched_stall_action_e {
	SCHED_STALL_NONE = 0,     /* no stall observed; run in place */
	SCHED_STALL_REORDER = 1,  /* move ready CPU work ahead of wait */
	SCHED_STALL_PIPELINE = 2, /* pipeline to N+1 frame / report slot */
	SCHED_STALL_DEFER = 3,    /* defer optional pass to next window */
	SCHED_STALL_SKIP = 4      /* skip optional pass (deadline / OOM) */
} sched_stall_action_t;

/* One typed GPU command-stream slot hook (SCHED_SLOT_N_PLUS_1_*).
 * Allows future offloaded occlusion/readback passes to plug in without
 * changing `frame` or `memory` (backbone.md S3.6). `reserved` must be 0. */
typedef struct sched_slot_s {
	uint32_t slot_id;     /* non-zero registered slot ID */
	uint32_t owner_id;    /* owning module ID */
	uint32_t est_cost_us; /* estimated cost (pf_tsc_us base) */
	uint8_t domain;       /* sched_domain_t */
	uint8_t enabled;      /* 0 = disabled, 1 = active */
	uint16_t reserved;    /* must be 0 */
} sched_slot_t;

/* One pass node in the CPU dependency + deadline DAG. dep_mask is a
 * bitmask of predecessor node indices (bit k -> nodes[k], k < node_count).
 * phase_mask carries scheduler-assigned lifetime aliasing tags consumed
 * by `memory` (backbone.md S3.2/S4.3; 0 = unassigned). `reserved` must be 0. */
typedef struct sched_node_s {
	uint32_t pass_id;     /* sched_pass_id_t (non-zero when active) */
	uint32_t owner_id;    /* owning module ID */
	uint32_t est_cost_us; /* predicted cost (pf_tsc_us base) */
	uint32_t deadline_us; /* frame-relative deadline; 0 = none */
	uint16_t dep_mask;    /* predecessor node-index bitmask */
	uint16_t phase_mask;  /* lifetime aliasing mask; 0 = unassigned */
	uint8_t domain;       /* sched_domain_t */
	uint8_t stall_action; /* sched_stall_action_t */
	uint8_t flags;        /* opaque scheduler bits, not validated */
	uint8_t reserved;     /* must be 0 */
} sched_node_t;

/* Immutable published frame schedule plan. seq == 0 marks an
 * uninitialized / pre-first-safe-point plan. `reserved` must be 0. */
typedef struct sched_plan_s {
	uint32_t seq;                         /* monotonic safe-point seq */
	uint32_t frame_id;                    /* frame number bound to plan */
	uint32_t budget_us;                   /* target frame budget (us) */
	uint8_t node_count;                   /* active nodes[] count */
	uint8_t slot_count;                   /* active slots[] count */
	uint8_t oom_skip_opt;                 /* non-zero: skip opt on OOM */
	uint8_t reserved;                     /* must be 0 */
	sched_slot_t slots[SCHED_MAX_SLOTS];  /* GPU N+1 hook slots */
	sched_node_t nodes[SCHED_MAX_NODES];  /* CPU DAG pass nodes */
} sched_plan_t;

/* Pinned ABI layout assertions (identical on 32-bit i686 & 64-bit host). */
_Static_assert(sizeof(sched_slot_t) == 16, "sched_slot_t layout");
_Static_assert(offsetof(sched_slot_t, domain) == 12,
	       "sched_slot_t.domain offset");
_Static_assert(offsetof(sched_slot_t, enabled) == 13,
	       "sched_slot_t.enabled offset");
_Static_assert(offsetof(sched_slot_t, reserved) == 14,
	       "sched_slot_t.reserved offset");

_Static_assert(sizeof(sched_node_t) == 24, "sched_node_t layout");
_Static_assert(offsetof(sched_node_t, dep_mask) == 16,
	       "sched_node_t.dep_mask offset");
_Static_assert(offsetof(sched_node_t, phase_mask) == 18,
	       "sched_node_t.phase_mask offset");
_Static_assert(offsetof(sched_node_t, domain) == 20,
	       "sched_node_t.domain offset");
_Static_assert(offsetof(sched_node_t, stall_action) == 21,
	       "sched_node_t.stall_action offset");
_Static_assert(offsetof(sched_node_t, reserved) == 23,
	       "sched_node_t.reserved offset");

_Static_assert(sizeof(sched_plan_t) == 464, "sched_plan_t layout");
_Static_assert(offsetof(sched_plan_t, node_count) == 12,
	       "sched_plan_t.node_count offset");
_Static_assert(offsetof(sched_plan_t, slot_count) == 13,
	       "sched_plan_t.slot_count offset");
_Static_assert(offsetof(sched_plan_t, oom_skip_opt) == 14,
	       "sched_plan_t.oom_skip_opt offset");
_Static_assert(offsetof(sched_plan_t, reserved) == 15,
	       "sched_plan_t.reserved offset");
_Static_assert(offsetof(sched_plan_t, slots) == 16,
	       "sched_plan_t.slots offset");
_Static_assert(offsetof(sched_plan_t, nodes) == 80,
	       "sched_plan_t.nodes offset");

/* Fail-closed slot validation: non-null, reserved == 0, non-zero
 * slot_id, domain in bounds, enabled in {0, 1}. Pure: mutates no state. */
static inline int sched_slot_valid(const sched_slot_t *s)
{
	if (s == NULL)
		return 0;
	if (s->reserved != 0u)
		return 0;
	if (s->slot_id == 0u)
		return 0;
	if (s->domain > (uint8_t)SCHED_DOM_IO)
		return 0;
	if (s->enabled > 1u)
		return 0;
	return 1;
}

/* Fail-closed node validation: non-null, reserved == 0, pass_id in
 * [SCHED_PASS_FRAME_BEGIN, SCHED_PASS_N_PLUS_1], domain and
 * stall_action in bounds. Pure: mutates no state. */
static inline int sched_node_valid(const sched_node_t *n)
{
	if (n == NULL)
		return 0;
	if (n->reserved != 0u)
		return 0;
	if (n->pass_id < (uint32_t)SCHED_PASS_FRAME_BEGIN ||
	    n->pass_id > (uint32_t)SCHED_PASS_N_PLUS_1)
		return 0;
	if (n->domain > (uint8_t)SCHED_DOM_IO)
		return 0;
	if (n->stall_action > (uint8_t)SCHED_STALL_SKIP)
		return 0;
	return 1;
}

/* Iterative Kahn topological check using uint16_t bitmasks (no recursion,
 * no heap). Returns 1 if the node dependency graph contains a cycle or
 * self-dependency, 0 if acyclic. Caller ensures p != NULL and
 * node_count <= SCHED_MAX_NODES. Pure: mutates no state. */
static inline int sched_plan_has_cycle(const sched_plan_t *p)
{
	uint16_t done = 0u;
	uint8_t completed = 0u;

	while (completed < p->node_count) {
		uint8_t i;
		int progressed = 0;

		for (i = 0u; i < p->node_count; i++) {
			uint16_t bit = (uint16_t)(1u << i);
			if ((done & bit) != 0u)
				continue;
			if ((p->nodes[i].dep_mask & (uint16_t)(~done)) == 0u) {
				done = (uint16_t)(done | bit);
				completed++;
				progressed = 1;
			}
		}
		if (!progressed)
			return 1;
	}
	return 0;
}

/* Fail-closed plan validation (backbone.md S5): non-null, reserved == 0,
 * node_count <= SCHED_MAX_NODES, slot_count <= SCHED_MAX_SLOTS, every
 * active slot and node valid, no dep_mask bit outside 0..node_count-1,
 * no self-dependency, and acyclic DAG. Pure: mutates no state. */
static inline int sched_plan_valid(const sched_plan_t *p)
{
	uint32_t valid_mask;
	uint8_t i;

	if (p == NULL)
		return 0;
	if (p->reserved != 0u)
		return 0;
	if (p->node_count > (uint8_t)SCHED_MAX_NODES)
		return 0;
	if (p->slot_count > (uint8_t)SCHED_MAX_SLOTS)
		return 0;
	for (i = 0u; i < p->slot_count; i++) {
		if (!sched_slot_valid(&p->slots[i]))
			return 0;
	}
	valid_mask = (p->node_count == 0u)
		? 0u
		: ((1u << p->node_count) - 1u);
	for (i = 0u; i < p->node_count; i++) {
		if (!sched_node_valid(&p->nodes[i]))
			return 0;
		if (((uint32_t)p->nodes[i].dep_mask & ~valid_mask) != 0u)
			return 0;
		if (((uint32_t)p->nodes[i].dep_mask & (1u << i)) != 0u)
			return 0;
	}
	if (sched_plan_has_cycle(p))
		return 0;
	return 1;
}

#endif /* H7_SCHED_CONTRACT_H */
