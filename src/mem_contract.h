/* mem_contract.h -- universal `memory` contract types (#477 Phase B3a).
 *
 * Standalone C11 header: no Halo/occ.c internal dependencies, so strict
 * layer objects and the occ.c unity build can both include it cleanly.
 * Header-only and not yet wired into release code: 0 B release/playtest/dev.
 *
 * Contract source: docs/modules/backbone.md S3.2 (universal routing:
 * static min == target == max, or elastic {min, target, max}), S4.2
 * (memory wins OOM precedence) and S5 (invalid requests fail closed).
 * No bitfields (Rule T5); explicit fixed-width types and explicit
 * reserved padding pin every layout below with _Static_assert.
 */
#ifndef H7_MEM_CONTRACT_H
#define H7_MEM_CONTRACT_H

#include <stddef.h>
#include <stdint.h>

/* Lifetime scope of a grant. MEM_LIFE_DEV is dev/playtest only and must
 * never be charged to a release grant. */
typedef enum mem_lifetime_e {
	MEM_LIFE_PERM = 0, /* boot/permanent: never freed */
	MEM_LIFE_MAP = 1,  /* one map load */
	MEM_LIFE_FRAME = 2, /* one frame/window; aliases only non-overlapping tags */
	MEM_LIFE_DEV = 3   /* dev/playtest diagnostics (0 B release) */
} mem_lifetime_t;

/* Backing class the manager must place the grant in. */
typedef enum mem_class_e {
	MEM_CLASS_CPU = 0,       /* ordinary CPU-addressable bytes */
	MEM_CLASS_GPU_CONTIG = 1, /* GPU-visible, physically contiguous */
	MEM_CLASS_GPU_TILED = 2,  /* GPU-visible tiled surface backing */
	MEM_CLASS_ARENA = 3      /* slot inside a manager-owned arena */
} mem_class_t;

/* Outcome of a request. Degraded/blocked/refused are ordinary contract
 * answers, not errors: the caller falls back or retries at a safe point
 * (backbone.md S4.2/S5), it never stalls waiting on the GPU. */
typedef enum mem_status_e {
	MEM_ST_GRANTED = 0,  /* granted at target_bytes */
	MEM_ST_DEGRADED = 1, /* granted below target, at or above min_bytes */
	MEM_ST_BLOCKED = 2,  /* not yet: retry after a safe point / report slot */
	MEM_ST_REFUSED = 3   /* refused: shed elastic load before retrying */
} mem_status_t;

/* OOM precedence policy for a request (backbone.md S4.2: memory always
 * wins; the governor sheds elastic buffers/levers before any retry). */
typedef enum mem_oom_policy_e {
	MEM_OOM_SHED_ELASTIC = 0, /* shed elastic grants first, then retry */
	MEM_OOM_DEGRADE = 1,      /* accept a degraded grant down to min_bytes */
	MEM_OOM_BLOCK = 2,        /* block the pass until a safe point frees bytes */
	MEM_OOM_REFUSE = 3        /* refuse outright; caller skips optional work */
} mem_oom_policy_t;

/* One allocation contract request. Static/on-off clients set
 * min_bytes == target_bytes == max_bytes; elastic clients give the full
 * range and must tolerate any grant inside it. `flags` is opaque to this
 * header (reserved for manager/client negotiation bits) and is not
 * validated here. `reserved` must be zero when a request is built. */
typedef struct mem_req_s {
	uint32_t owner_id;    /* owning module ID */
	uint32_t align;       /* 0 = manager default, else a power of two */
	uint32_t min_bytes;   /* below this the buffer is unusable */
	uint32_t target_bytes; /* preferred grant */
	uint32_t max_bytes;   /* hard ceiling; must be > 0 */
	uint32_t flags;       /* opaque negotiation bits */
	uint8_t lifetime;     /* mem_lifetime_t */
	uint8_t mem_class;    /* mem_class_t */
	uint8_t oom_policy;   /* mem_oom_policy_t */
	uint8_t reserved;     /* must be 0 */
} mem_req_t;

/* A grant as read by its owner at a safe point. Owners hold handles, not
 * addresses; base_addr is valid only while status is granted/degraded. */
typedef struct mem_handle_s {
	uint32_t id;           /* manager slot ID; 0 = no grant */
	uint32_t base_addr;    /* backing address (0 unless granted/degraded) */
	uint32_t granted_bytes; /* bytes actually granted */
	uint32_t peak_bytes;   /* high-water bytes used inside the grant */
	uint8_t status;        /* mem_status_t */
	uint8_t lifetime;      /* mem_lifetime_t */
	uint16_t reserved;     /* must be 0 */
} mem_handle_t;

/* Read-only manager view for governor/profiling (backbone.md S3.2). */
typedef struct mem_stats_s {
	uint32_t capacity_bytes;  /* bytes under management */
	uint32_t used_bytes;      /* bytes currently granted */
	uint32_t high_water_bytes; /* peak used_bytes since boot */
	uint32_t degraded_count;  /* grants issued below target */
	uint32_t refused_count;   /* requests refused (OOM precedence) */
} mem_stats_t;

_Static_assert(sizeof(mem_req_t) == 28, "mem_req_t layout");
_Static_assert(sizeof(mem_handle_t) == 20, "mem_handle_t layout");
_Static_assert(sizeof(mem_stats_t) == 20, "mem_stats_t layout");
_Static_assert(offsetof(mem_req_t, lifetime) == 24, "mem_req_t.lifetime offset");
_Static_assert(offsetof(mem_req_t, mem_class) == 25, "mem_req_t.mem_class offset");
_Static_assert(offsetof(mem_req_t, oom_policy) == 26, "mem_req_t.oom_policy offset");
_Static_assert(offsetof(mem_handle_t, status) == 16, "mem_handle_t.status offset");
_Static_assert(offsetof(mem_handle_t, lifetime) == 17, "mem_handle_t.lifetime offset");
_Static_assert(offsetof(mem_stats_t, refused_count) == 16, "mem_stats_t.refused_count offset");

/* Fail-closed request validation (backbone.md S5): non-null, enum fields
 * in bounds, align 0 or a power of two, and
 * 0 < max_bytes with min_bytes <= target_bytes <= max_bytes.
 * Returns 1 when valid, 0 otherwise. Pure: mutates no state. */
static inline int mem_req_valid(const mem_req_t *r)
{
	if (r == NULL)
		return 0;
	if (r->lifetime > (uint8_t)MEM_LIFE_DEV)
		return 0;
	if (r->mem_class > (uint8_t)MEM_CLASS_ARENA)
		return 0;
	if (r->oom_policy > (uint8_t)MEM_OOM_REFUSE)
		return 0;
	if (r->align != 0u && (r->align & (r->align - 1u)) != 0u)
		return 0;
	if (r->max_bytes == 0u)
		return 0;
	if (r->min_bytes > r->target_bytes || r->target_bytes > r->max_bytes)
		return 0;
	return 1;
}

/* 1 when the request is elastic (a real range), 0 when static/invalid. */
static inline int mem_req_is_elastic(const mem_req_t *r)
{
	if (!mem_req_valid(r))
		return 0;
	return r->min_bytes != r->max_bytes;
}

#endif /* H7_MEM_CONTRACT_H */
