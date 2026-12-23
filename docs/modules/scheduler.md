# scheduler

## Purpose

Top-level L3 CPU dependency and deadline DAG, GPU N+1 command-stream slot hooks, and serial `D-arch-162` safe-point dispatcher. Owns benchmark-surfaced CPU/GPU stalls and waits for reordering/pipelining, and runs **before** [governor](governor.md) sheds quality. See [backbone.md](backbone.md) (§2.1, §3.6, §4.1, §7) for the closed L3 contract (`#477` Phase B5a).

## Owns

Matches `docs/modules/modules.json` (`"scheduler"`):
- `src/sched_contract.h` — standalone header-only C11 contract types (`sched_domain_t`, `sched_pass_id_t`, `sched_stall_action_t`, `sched_slot_t`, `sched_node_t`, `sched_plan_t`) with pinned `_Static_assert` layouts and fail-closed DAG cycle/self-dependency validation (`0 B` release/playtest/dev, not yet wired into `.c`/`.asm`).
- Planned Phase B5b implementation files: `src/sched.c`, `src/sched.h`.

## Does NOT own

- Interpolation (`ip_*`), present pacing, `vsync_apply`, or window context (`fc_w`) — owned by [frame](frame.md).
- Quality/lever reduction policy, cost/benefit EMA, or `gov_plan_t` — owned by [governor](governor.md).
- Raw backing bytes, `fb_pool`, arenas, or GPU visibility-report-slot storage — owned by [memory](memory.md).
- Performance counters, `rdtsc`/`rdpmc`/`wrmsr`, or `pf_tsc_us` — owned by [profiling](profiling.md).

## Entry points and who calls them

Live public surface (`docs/modules/entries.toml`, [backbone.md](backbone.md) §3.6, `#1206` Slice 5):
- `frame` (`present_pacing.c:pp_frame_end_c`) calls `sched_safe_point()` to drain `pf_stall_ring` via `sched_stall_choose()` and enforce OOM optional-pass skips (`D-arch-162`).
- `governor` (`gov.c:gov_frame`) calls `sched_frame_begin(gov_plan_current(), mp)` at each window close to commit the validated topological DAG (`sched_plan_build()`) and `SCHED_SLOT_N_PLUS_1_OCC` enable state.
- `culler` (`dev/occ_hyb.c`) queries `sched_slot_is_enabled(SCHED_SLOT_N_PLUS_1_OCC)` when arming the N+1 depth slot and routes late fences through `sched_occ_slot_late()` for immediate zero-wait CPU fallback.
- Consumes intra-frame pass stall/dependency timings (`pf_pass_stall_t` from `src/pf_contract.h`, [profiling](profiling.md)) and `const gov_plan_t *` ([governor](governor.md)).

## Budgets

Release map-linked C symbol bytes: `0 B` in Phase B5a (header-only contract types, not yet wired into release code). Per-frame GPU work: none in Phase B5a; Phase B5b targets cave-neutral or a measured GPU-starve win.

## Rules

- L3 layer invariant ([backbone.md](backbone.md) §2.1): consumes lower layers (`profiling` read-only views, `memory` handles/stats, `governor` plan) with zero dependency cycles.
- Stall & wait ownership rule ([backbone.md](backbone.md) §3.6): any function or pass that introduces a CPU/GPU stall, fence wait, or readback wait surfaced in benchmarks/profiling **must** be moved into or coordinated through `scheduler` so it can be reordered or pipelined rather than stalling inline.
- Runs **before** quality shedding (`D-arch-1`): reorder/pipeline ready CPU work to hide waits before `governor` reduces eligible quality levers.
- OOM precedence ([backbone.md](backbone.md) §4.2): under `memory` pressure (`oom_skip_opt != 0`), `scheduler` skips optional passes as **atomic coupled units** (e.g., shadow casters + receivers together so receivers never sample a stale or cleared atlas slot) — never falling back to heavier stock paths (`D-arch-14`).
- Aliased memory lifetime & N+1 slot rule (`#6` / `task-355`): passes sharing an aliased arena span (e.g., quarter-res reuse between shadows and mirror/camo) require non-overlapping slot assignments or a completed barrier before reuse. Planned GPU N+1 features plug into `SCHED_SLOT_N_PLUS_1_*`, and existing passes are audited for N+1 opportunities to eliminate stalls/bubbles.
- Live-loop seams (`task-353`): `gov_frame()` invokes `sched_frame_begin(gov_plan_current(), mem_pressure)` once per active frame and `shd_batch.c` invokes `sched_safe_point(1u, 0u)` before optional shadow work so `oom_skip_opt` / `SCHED_STALL_SKIP` are reachable live.
- Fail-closed validation ([backbone.md](backbone.md) §5): plans with out-of-range fields, non-zero `reserved`, invalid `dep_mask` bits, self-dependencies, or DAG cycles are rejected by `sched_plan_valid()` with no state mutated.

## Design

Phase B5a establishes the standalone contract surface in `src/sched_contract.h` with zero runtime cost (`0 B` release/playtest/dev), host-tested by `tools/hosttest/sched_contract_test.go`. Bounding `SCHED_MAX_NODES` to `16` keeps predecessor dependency masks in `uint16_t` so `sched_plan_has_cycle()` performs deterministic, non-recursive, heap-free Kahn topological validation in `O(N^2)`. Typing `SCHED_MAX_SLOTS` (`4`) N+1 slots lets future offloaded occlusion/readback passes plug in without altering `frame` or `memory`.

### Culler DAG, Dual-Path `N+1` Slot & Async `Z:` Prefetch (`#1206` Slices 5–6)
- **Central culler pass registration (`bb-sched`):** Register `CULL_PREWB` (`SCHED_DOM_CPU`), `CULL_HYB_SLOT` (`SCHED_DOM_GPU`, `SCHED_SLOT_N_PLUS_1_OCC`), `CULL_IO` (`SCHED_DOM_IO`), and `CULL_RESTORE` centrally in `src/sched.c` with explicit `dep_mask`, `atomic_group` (`can_defer` agreement), and `alias_region` barriers so `MEM_LIFE_FRAME` scratch (`occ_log`, `occ_cbuf`, `SC_SCR`) aliases safely with `seam_post` and `#218` transform scratch.
- **Zero-stall GPU `N+1` fallback:** When `LR_OPATH` selects `occ_hyb`, `scheduler` arms the depth `SLOT` in frame `N` and checks completion non-blocking via `sched_stall_choose` in `N+1`; any late fence falls back cleanly to pre-`GM_WB` CPU `occ_zb` with zero spin-wait.
- **Single IDE-bus `SCHED_DOM_IO` queue (`N+1`/`N+2`, `#241`):** Arbitrates all non-blocking unbuffered `Z:` LRU reads (`1–2` IRPs in flight max over one `memory`-managed `32..64 KB` staging buffer `sched_io_stage`) in strict priority order: (1) urgent on-screen / `N+1` demand, (2) `frame::fc_pred` short horizon (`N+1`/`N+2`, `16–66 ms`), (3) `fc_pred` medium horizon (`0.25–0.5 s`) + warm-up only when RAM headroom `>= 25%` and Halo precache (`0x2E2CE0`) is idle. Recomputes cleanly on miss (`D-arch-65`).

## Open questions

- Phase B5b: stand up `src/sched.c` / `src/sched.h`, wire `sched_safe_point()` from `frame`, and register `"scheduler"` entry points in `docs/modules/entries.toml`.
- First N+1 offloaded pass candidate (occlusion/readback) for Phase C3 hardware verification.
- Full 5-axis interaction stress benchmark (`#1206` Slice 7) exercising bottleneck swaps, `memory` priority stealing, late `occ_hyb` / `Z:` fallbacks, `fc_pred` cuts/reloads, and boundary oscillation.
