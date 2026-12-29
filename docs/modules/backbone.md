# Backbone Architecture & Interface Spec (`#477`)

**Status:** Draft v0.1 — pending owner + PM sign-off before Phase A/B slicing  
**Base Commit:** `5bfce37f` (reconcile against current `main` at PR merge)  
**Parent Issues:** `#477` (closed backbone design), `#475` (C ownership pass), `#606` (ASM→C migrations), `#54` (elastic memory contracts)  
**Companion Docs:** [memory.md](memory.md), [governor.md](governor.md), [profiling.md](profiling.md), [frame.md](frame.md), [recovery.md](recovery.md), `modules.json`, `entries.toml`, `knobs.tsv`

This is the **living single source of truth** for the HaloCeHD core backbone modules. Whenever a PR discovers a contract hole, adds an entry point, or alters a hardware assumption, update the relevant section and append a row to `§8 Revision Log` in the same PR.

---

## §1 Goals & Non-Goals

### §1.1 Goals
1. **Closed module boundaries with zero dependency cycles:** Every cross-module call goes through an `entries.toml` entry point or an immutable `const` view struct.
2. **Deterministic, serial frame control:** Keep `governor` (policy), `memory` (bytes & OOM safety), and `frame` (pacing, interpolation, present) strictly decoupled and race-free (`src/sched.c` retired in `#1224`).
3. **Zero unnecessary cave growth:** Enforce boundaries inside the existing `src/occ.c` unity build via headers and `h7 own` ratchets so `-Os` cross-module inlining stays intact.
4. **Universal memory tracking:** Route every mod allocation through `memory` (static/on-off for peak tracking; elastic `{min, target, max}` for quality/perf-tradeable buffers).
5. **Dev-only recovery:** Keep `recovery` strictly dev and playtest only (`0 B` in release builds).

### §1.2 Non-Goals
- Splitting `src/occ.c` into separate `.o` translation units during `#477` (revisit only if cave budget or compile-time ergonomics justify it).
- Taking over stock game allocations inside `memory` before the 64 MB / V3 milestone (`D-arch-133`).
- Implementing mid-frame GPU command-stream reordering/preemption (retired in `#1224`; Halo runs single-threaded on a single-core PIII and NV2A mid-frame RT switches regress GPU time; pipelined work runs at Frame N+1 `HEAD` or post-scene 1-frame-pipelined readbacks).
- Moving `dev`/`playtest` diagnostic allocations into the release memory arena (`dv_*` remains separate and compiled out of release per `#1151` / `D-arch-237`: two-bucket RAM rule — `118 MB` release + `10 MB` dev/playtest-only, zero uncounted memory including `oxos/kernel/pages`).

---

## §2 Layering, Dependency DAG & Unity Build Policy

### §2.1 Strict Layer DAG (Zero Cycles)

```text
L0  stock / hal / boot
      stock.h, proj_view, kx_has, kx_export, kern_boot, kern_stop, smc_reset_polled, g_oxos
        ▲
L1  memory            profiling             recovery (dev/playtest only; 0 B release)
      (no upward calls; L1 modules do not call each other except explicit read-only gauges)
        ▲                 ▲                     ▲
L2  governor ─────────────┘                     │
      (reads profiling view; requests memory changes; emits gov_plan_t)
        ▲                                       │
L3  frame ──────────────────────────────────────┘
      (present pacing, vsync_apply, interpolation, tick skips, fctx window context, pp_frame_end_c)
        ▲
L4  features (culler, gpu, shadows, geaa, fx, ui)  &  dev / playtest
```

**Hard invariants:**
- No lower layer may `#include` internal headers, read mutable globals, or call functions owned by a higher layer.
- `memory` **never** calls upward into `governor`, `filesystem`, or `ui`.
- `profiling` **never** calls upward into `governor`, `culler`, or `recovery` (breaks the legacy `pf_pmc_boot → rl_boot` edge).
- `recovery` adds **0 B** (zero symbols, zero data, zero hooks) in release builds.

### §2.2 Unity Build Policy (`src/occ.c`)
- Keep `src/occ.c` unity compilation for now to preserve `-Os` cross-module inlining, tight cave size, and broad symbol visibility.
- Enforce module ownership with:
  1. One public header per backbone module (declaring only `entries.toml` functions and immutable view structs).
  2. Strict `h7 own` checks against `docs/modules/entries.toml` (ratcheting `tests/integ_own_baseline.txt` downward only).
  3. No new macro-exposed cross-module `static` / `static inline` leaks (existing grandfathered sites: `cv_leave_i`, `t0d_ev`, `pf_lw_t0`, `pf_lw_t1`, `fx_each`).

---

## §3 Module Ownership & Closed Interface Contracts

### §3.1 L0 — `boot` / `hal`
- **Owns:** `src/kern.c`, `src/kio.h`, `src/hal/*`, `src/stock/stock.h`. Moves `kern_boot`, `kern_stop`, `smc_reset_polled`, and `g_oxos` out of `memory`.
- **Entry points:** `kern_boot`, `kern_stop`, `smc_reset_polled`, `kx_has`, `kx_export`, `proj_view`.
- **Dependencies:** None (may call `filesystem::ud_boot` and `recovery::rl_boot` during `kernel_init` **from boot**, removing the `memory ↔ filesystem` and `profiling → recovery` cycles).
- **Read-only view:** `boot_is_oxos()` (replaces external reads of `g_oxos`).

### §3.2 L1 — `memory`
- **Owns:** `src/fb_pool.c`, `src/gpu_arena.c`, `src/asm/51_fb_pool.asm` (transitional aliases only), `src/dev/dv_mem.c` (dev/playtest only), MEM v0 shadow atlas (`mm_*`), and the future GPU visibility-report-slot pool (migrated from the comment table in `40_gpu_timing.asm`).
- **Does NOT own:** `kern.c`, `kio.h`, `smc_reset_polled`, pass ordering, or frame-cost/quality decisions.
- **Allocation classes (universal routing):**
  1. **Static / on-off allocations:** Fixed single-size registration (`min == target == max`) so `memory` tracks peak bytes and prevents hidden allocations.
  2. **Elastic allocations:** Quality/perf-tradeable buffers registered with `{min, target, max}`, lifetime-scoped arena tag, kind, shrink priority, and owner module ID.
- **API contract:**
  - `mem_init()` — boot pool setup (`fb_pool_init` + arena init).
  - `mem_arena_switch(mode)` — GPU-idle video-mode reallocation only (never on dynamic-res step).
  - `mem_req(const mem_req_t *r)` → `mem_result_t` (`MEM_GRANTED` / `MEM_DENIED`, `mem_handle_t {id, gen, base, granted}`).
  - `mem_set_priority(mem_handle_t h, u8 prio)` — updates an elastic client's effective priority (`0..254`; `255` reserved for unstealable `FIXED`, `#1206`).
  - `mem_req_resize(mem_handle_t h, u32 new_target)` → `mem_result_t` (`MEM_GRANTED_PENDING` / `MEM_DENIED` with retry backoff hint).
  - `mem_release(mem_handle_t h)` — marks pending release; never frees until report slot retires.
  - `mem_safe_tick(u32 completed_gen)` — polls visibility report slots and commits queued frees/moves/swaps.
  - `mm_window()`, `mm_q_live()`, `mm_batch_get()`, `mm_put()`, `mm_frame()` — MEM v0 retained until migrated onto `mem_req`.
  - **Priority & safe-point stealing (`#1206`, `#1153`):** Static default floors (`FIXED=255` > active `MEM_LIFE_FRAME` `ARENA` > hot gameplay caches > speculative prefetch) combine with dynamic `governor` priority boosts. When a higher-priority `mem_req_resize` grow cannot fit in free spans, `memory` schedules shrinks on the lowest-priority elastic clients above `min_bytes` (retiring GPU/DMA spans via `mem_safe_tick` fence slots, never stalling inline) with a 2–4 governor-window anti-thrash dwell.
  - Dev-only (`TELEM` / `PLAYTEST`, 0 B release): `dv_pool_alloc`, `dv_pool_free`, `dv_contig_alloc`, `dv_contig_free`, `dv_avail_sample`.
- **Lifetime aliasing rule:** `memory` exposes **lifetime-scoped arena tags** and enforces non-overlapping phase masks (`ar_place`). Temporary elastic priority boosts (`mem_temp_bump`) automatically restore at `mem_frame_tick()`.
- **Read-only view:** `mem_stats_t` (total/used/peak/avail/refused, active OOM pressure flag) and `mem_handle_t`. **Live-loop seam (`task-353`):** `gov_plan_sync()` consumes real `mem_stats_t` + live arena-batch `mem_pressure` (replacing hardcoded `0`), overridden under `#ifdef TELEM` only by `pf_inj_mem_press` (`1` force pressure, `2` force clear).

### §3.3 L1 — `profiling`
- **Owns:** `src/pf.h`, `src/pf_q.h`, `src/pf_cal.h`, `src/pf.c`, `src/pf_ov.c`, and (planned move) `src/dev/prof.c` (rename `pf_samp.c`). Only C home of `rdtsc`, `rdpmc`, `wrmsr`, and `pf_tsc_us`.
- **Does NOT own:** `governor` decisions, telemetry packet format (`dev`), or `rl_boot` (`boot`). (`src/pf_ov.c` absorbed the stats clock and overlay draw path from retired `src/asm/61_stats.asm` in `#55` Wave 4.)
- **API contract:**
  - Ingestion (write-only from callers): `PF_*` site macros, `pf_wait_add(id, cycles)`, `pf_gpu_sample(const pf_gpu_sample_t *)`, `pf_frame_close()`, `pf_window_close()`. Replaces direct ASM writes into `pf_c_pace`, `pf_c_ovl`, `OCC_pf_s_vbl`, `pf_ps`, `pf_pn`, `pf_gph_us`, `pf_gph_cpu`.
  - Control: `pf_cal_boot()`, `pf_cal_tick()`, `pf_pmc_boot()`, `pf_pmc_acquire()` / `pf_pmc_release()`.
  - Overlay formatter: `pf_ov_sync()`, `pf_ov_cycle()`, `pf_ov_build(const pf_ov_state_t *snap)` (snapshot eliminates direct reads of `governor` and `culler` globals).
  - **Shared consumer expansion (intra-frame telemetry):** `profiling` expands as the single measurement producer for all backbone consumers — including **intra-frame measurements** of transient buffer lifetimes and high-water marks (for `memory` elastic sizing & aliasing), per-pass stall/wait durations (for `governor` and bubble diagnosis), and CPU/GPU headroom (for `governor`).
  - **Release cache-miss / rebuild sub-meters (`#1206`):** Elastic caches expose lightweight `REL` single-writer `PQ_*` meters on rare miss/rebuild paths (`~0` cycles on steady-state hits) so `governor` computes marginal `us/KB` priority boosts generically across culler, GEAA, and future clients.
- **Read-only view:** `pf_get_us(id)`, `pf_get_mean(id)`, `pf_get_jit(id)`, `pf_get_phase_us(ph)`, `pf_get_mem_stats()`.

### §3.4 L1 — `recovery` (Dev & Playtest Only — `0 B` Release)
- **Owns:** `src/dev/rl.c`, `src/dev/crash_rec.h`, `src/dev/crumb.c`, and (future `#1020`) `src/dev/dbg_arena.h` / `dbg_arena.c`. Zero ASM (`D-arch-129`).
- **Release strip invariant:** Strictly **dev and playtest only** (`0 B` text, data, BSS, and zero call sites in release builds). Enforced by compile guards and gate size check.
- **Entry points (dev/playtest only):** `rl_boot()` (called from L0 `boot` / `kernel_init`, **not** `pf_pmc_boot`), `rl_service()` (polled from `dev::telem_net_tick` or L3 safe point), and future `h7_crash_seal()` / `dbg_arena_*`.
- **Read-only view:** `rl_status_t` (`rl_st`, `rl_err`, snapshot header).

### §3.5 L2 — `governor`
- **Owns:** `src/gov.c`, `lr_ord` lever registry, cost/benefit EMA, `gov_frame`, `gov_reset`, and policy tuning state. (`src/playtest/pt_rate.c` moves to `playtest`.) Transitional ASM glue: `42_gov_glue_ab.asm`, `47_waits_limiter.asm`, `53_cpu_levers.asm`.
- **Does NOT own:** Buffer allocation/freeing (`memory`) or counters (`profiling`).
- **API contract:**
  - `gov_reset()` — called at main menu ↔ map boundary (`D-arch-156`).
  - `gov_frame(const pf_view_t *pf, const mem_stats_t *mem)` — evaluates bottleneck, handles memory pressure signals, proposes lever changes and elastic memory resize requests.
  - **Generic elastic cache priority scoring (`#1206`, `#1153`):** Evaluates registered elastic clients uniformly from their single-writer `PQ_*` miss/rebuild meter (`us` saved per KB, weighted `1.0x` on active bottleneck domain and discounted off-bottleneck) to emit `mem_set_priority()` and bounded `mem_resize()` requests without feature-specific memory logic.
  - `gov_plan_get()` → `const gov_plan_t *` (lever levels `lv[]`, resolution target, pending `mem_req_t[]`).
- **Read-only view:** `gov_plan_t` (consumed by `frame` and L4 feature owners; ASM reads offsets from one struct instead of scattered globals).

### §3.6 Retired — `scheduler` (`#1224`)
`src/sched.c`, `src/sched_contract.h`, and `bb-sched` were retired in `#1224`: Halo renders single-threaded on a single-core PIII and NV2A mid-frame RT-switching slots regressed GPU time on 1.6 hardware. Temporary elastic priority bumps moved to `memory::mem_temp_bump()` / `mem_frame_tick()`; optional background I/O checks `mem_pressure_active()` directly; GPU pipelined passes attach directly to Frame N+1 `HEAD` or post-scene 1-frame readbacks.

### §3.7 L3 — `frame`
- **Owns:** `src/tick.c`, `src/interp.c`, `src/fctx.c`, `src/fctx.h`, `src/asm/31_present_pacing.asm`.
- **Does NOT own:** Lever policy (`governor`) or performance counters (`profiling`).
- **API contract:**
  - `fc_window()`, `fc_players()` — populates immutable `fc_w` once per window.
  - `ip_tick_wrap`, `ip_render_wrap`, `nmx_pre`/`post`, `obi_pre`/`post` — simulation-safe interpolation and skip wrappers.
  - `present_hook` / `vsync_apply` — ON / SOFT / ADAPTIVE pacing (no uncapped mode, `D-arch-77`); invokes post-`dbg_present_tick` `pp_frame_end_c()` (`culler::occ_arena_end_frame()` strictly after `occ_pub -> occ_restore()` and before `memory::mem_frame_tick()`).
  - **Shared camera prediction (`fc_pred`, `#1206` Slice 6):** Computes multi-horizon cut-guarded camera extrapolation (`N+1`/`N+2` `16–66 ms` + medium `0.25–0.5 s` frustum, generalized from `src/seam_pf.c`) once per window for GEAA, culler, async `Z:` prefetch, and future texture streaming.
- **Read-only view:** `const fc_win_t *` (`fc_w` with `seq` staleness guard) and planned `const fc_pred_t *` (`fc_pred`).

---

## §4 Data/Control Flow, Precedence & Conflict Resolution

### §4.1 Per-Frame Serial Chain (`D-arch-162`)
Executed strictly in order at frame end (`frame::pp_frame_end_c()` / `gov_frame()`) — **no step runs concurrently or out of order**:

1. `profiling::pf_frame_close()` (and `pf_window_close()` at window boundary).
2. `governor::gov_frame(pf_view, mem_stats)` → computes desired lever changes + any elastic `mem_resize` intents (using `mem_temp_bump` when needed).
3. `memory::mem_resize(...)` → returns `MEM_ST_GRANTED` / `MEM_ST_BLOCKED` / `MEM_ST_REFUSED`.
4. `memory::mem_frame_tick()` → restores temporary bumps (`mem_temp_bump_restore`), runs `mem_safe_tick()` to retire completed GPU visibility report slots, and reclaims the `MEM_LIFE_FRAME` arena.
5. L4 feature owners read their `gov_plan_t` levels and `mem_handle_t` grants at pass begin, emit `PF_*` site macros, and never touch each other's internal state.

### §4.2 Precedence & Conflict Resolution

| Situation | Winner | Rule |
|---|---|---|
| **OOM / low-headroom risk** (`mem_stats.pressure != 0` or `MEM_DENIED` on required allocation) | **`memory`** | `memory` **always wins**. `governor` sheds elastic buffers/levers before retrying growth; optional I/O/passes check `mem_pressure_active()` and skip cleanly as atomic coupled units (under `D-arch-14`, shadows never fall back to stock shadows). |
| **Normal headroom, missing 30/60 FPS target** | **`governor`** | Execution-path switches (`LR_OPATH`, `LR_SPATH`) run before quality reductions (`D-arch-1`); `governor` reduces eligible quality levers only for work that cannot fit. |
| **Stale `mem_handle_t` or `fc_w.seq`** | **Fail closed** | Request refused, mismatch counted in dev telemetry, owner skips optional draw or falls back to safe minimum. |
| **Conflicting owner setting vs. governor lever** | **Owner setting** | Owner menu choices (`set_occ`, `set_vsync*`, `set_res*`) bound the governor's range; never overwritten by `gov_frame`. |

### §4.3 Buffer Lifetime Aliasing & Safe GPU Frees
- A buffer backing region may be aliased across two passes **only** when their phase lifetimes do not overlap and a fence/barrier separates reuse.
- Frees, shrinks, and moves of GPU-visible buffers wait on a **GPU visibility report slot** inserted after the last GPU use and polled in a later frame (`mem_safe_tick`). Never stall the CPU waiting for the GPU.
- Whole-block free/resize of render-target arenas runs only at a GPU-idle mode switch (`mem_arena_switch`), never on a dynamic-resolution step.

---

## §5 Refusal, Backoff & Failure Paths

| Condition | Response | Caller Obligation |
|---|---|---|
| `mem_req` / `mem_req_resize` returns `MEM_DENIED` | No allocation occurs; `backoff_frames` returned; denial counter incremented. | `governor` records the denial and **must not retry** the same grow request until `backoff_frames` elapses or memory headroom rises. |
| `mem_req` on unaligned / invalid bounds (`min > max` or zero size) | Fail closed (`MEM_ERR_ARG`), no state mutated. | Caller treats buffer as unavailable. |
| `mem_handle_t.gen` mismatch | `MEM_ERR_STALE`, counter incremented. | Re-query current handle at next safe point. |
| Dev/playtest `dv_*` cap reached (`DV_CAP - dv_img`) | Returns `0` / `NULL` without kernel call; `dv_refused++`. | Caller skips optional dev/telemetry capture cleanly. |
| `recovery` invoked or referenced in release build | Compile-time `#error` or stripped to `0 B`. | Enforced by build flavour guards and `h7` size gate. |
| `pf_cal_boot` PM timer stopped or out of `300..4000` range | Stops after `<= 2^14` port reads, keeps `733` default, leaves `pf_cal_ok = 0`. | `pf_cal_tick` (1–2.5 s fallback) continues calibrating at runtime. |

---

## §6 Metadata Alignment & Agent Spec-Surfacing Rule

### §6.1 Required Alignment (`modules.json`, `entries.toml`, `knobs.tsv`)
- **`modules.json`:** Maintain `boot` (`src/kern.c`, `src/kio.h`, `src/bootsec.c`, `src/dev/boot_sec.c`) and the core backbone modules (`scheduler` retired in `#1224`).
- **`entries.toml`:** Populate actual public entry points for `boot`/`hal`, `memory`, `profiling`, `recovery`, `governor`, and `frame`. Remove raw writable global leaks as ASM transitions to C helpers.
- **`knobs.tsv`:** Enable `opt` class (`#434 S1`) for `nmx_on`/`obi_on`, reconcile `seam_mbud`/`seam_mbat` against `--det-ctr` (`#779`), and classify remaining `unclassified: owner` rows.
- **`recovery.md`:** Document `crash_rec.h`, `crumb.c`, and `#1020` `dbg_arena` alongside `rl.c` (explicitly marked dev/playtest only, `0 B` release).

### §6.2 Automatic Spec Surfacing for Coding Agents
Per PM convention (preventing missing-spec gaps like `#987` §1.1):
1. Every `staging/` draft touching any backbone module (`boot`/`hal`, `memory`, `profiling`, `recovery`, `governor`, `frame`) **MUST** list `docs/modules/backbone.md` plus the owning `docs/modules/<mod>.md` in `FILES.txt`.
2. Every such `BRIEF.md` **MUST** include a `## Spec Anchors` line citing exact section numbers (e.g., `backbone.md §3.2, §4.1, §5`).
3. The bundle packer automatically includes those files in `CONTEXT.txt` and `files.tar.gz`.

---

## §7 Sequenced Ratchet-Safe Milestones

| Phase | Slice | Scope & Goal | Budget / Gate |
|---|---|---|---|
| **A** | **A1** | Reconcile `modules.json`, `entries.toml`, `memory.md` (drop stale `dv_page_alloc` note), and `recovery.md` (`crash_rec.h`, `crumb.c`, `#1020`). Add `boot` + `scheduler` skeleton entries. | `0 B` release (docs/metadata) |
| **A** | **A2** | Clean `knobs.tsv` (`#434 S1` `opt` class, `--det-ctr` reconciliation, owner classification batch). | `0 B` release (gate check) |
| **B** | **B1** | **Phase B1 completely landed:** B1a ownership split (`src/kern.c`, `src/kio.h`, `src/bootsec.c`, `src/dev/boot_sec.c` moved to L0 [boot](boot.md), `modules.json`); B1b moved the `rl_boot()` call from `pf_pmc_boot` (`src/pf.c`) to dev-only `telem_boot` (`src/dev/62_telem.asm`, before `pf_pmc_boot` / `install_cold_boot_handler`). Breaks `memory ↔ filesystem` and `profiling → recovery`; L0 `boot` makes no upward call. | `0 B` release delta |
| **B** | **B2** | **B2a contract header landed:** `src/pf_contract.h` (`pf_wait_kind_t`/`pf_stall_src_t`/`pf_lifetime_sample_t`/`pf_pass_stall_t`/`pf_ov_state_t` + hosttest, `0 B`, PR `#1043`). **Remaining (B2b):** narrow `profiling` ingestion (`pf_wait_add`, `pf_gpu_sample`) + snapshot `pf_ov_build(const pf_ov_state_t*)`. Breaks `profiling ↔ governor` and `profiling ↔ gpu`. | Byte-identical `emu_ovfmt`; `integ_asm_baseline.txt` flat/shrinking |
| **B** | **B3** | **B3a contract header landed:** `src/mem_contract.h` (`mem_lifetime_t`/`mem_class_t`/`mem_status_t`/`mem_oom_policy_t`, pinned `mem_req_t`/`mem_handle_t`/`mem_stats_t`, fail-closed `mem_req_valid()`), registered under `memory` in `modules.json`, host-tested by `tools/hosttest/mem_contract_test.go`; not yet wired into release code. **Remaining (B3b):** extract GPU visibility-report-slot pool registry from `40_gpu_timing.asm`. Align `#800` (512 KB stack reclaim) & `#846` (fb-pool right-sizing) under `memory`. | `0 B` runtime overhead for contract header |
| **B** | **B4** | **B4a contract header landed:** `src/gov_contract.h` (`gov_lever_id_t`/`gov_shed_reason_t`/`gov_lever_cfg_t`/`gov_plan_t` + hosttest, `0 B`, PR `#1044`). **Remaining (B4b):** collapse `governor` ASM glue (`42_gov_glue_ab.asm`, `47_waits_limiter.asm`, `53_cpu_levers.asm`) to read single `const gov_plan_t *` struct (`#606` slice). | `integ_asm_baseline.txt` shrinking |
| **B** | **B5** | **B5a contract header & living doc landed:** `src/sched_contract.h` + `docs/modules/scheduler.md` + `modules.json` `"scheduler"` entry + hosttest (`0 B`). **Remaining (B5b):** stand up `src/sched.c` with CPU dependency + deadline DAG, `SCHED_SLOT_N_PLUS_1_*` hooks, and `sched_safe_point()` invoked from `frame`. | Cave-neutral / measured GPU-starve win |
| **C** | **C1** | Move `recovery`, `boot`, `memory`, `profiling`, `governor`, `scheduler`, `frame` off `tests/integ_own_baseline.txt` one module at a time. | `h7 own` ratchet strictly shrinking |
| **C** | **C2** | Migrate first elastic `memory` clients (`shd_batch`, `se_budget`) onto `mem_req_resize` + report-slot polling (`#54`). | `0` leaks, hardware-verified |
| **C** | **C3** | Plug first N+1 offloaded pass (occlusion/readback) into `scheduler` GPU command-stream slot hook. | Hardware-verified frame-time win |

---

## §8 Revision Log

| Rev | Date (UTC) | PR / Issue | Summary |
|---|---|---|---|
| v0.1 | 2026-12-18 | `#477` / `task-145` | Initial living spec capturing ratified owner decisions (L0 `boot`/`hal`, top-level `scheduler` with CPU DAG + N+1 hooks, `src/occ.c` unity build retained, universal `memory` contracts with OOM precedence, dev/playtest-only `recovery`). Merged in PR `#1027`. |
| v0.2 | 2026-12-18 | `#477` | Added `scheduler` stall/wait ownership rule (benchmark-surfaced stalls/waits move into `scheduler` for reordering/pipelining) and `profiling` intra-frame consumer expansion (buffer lifetimes/HWMs for `memory`, pass stall/dependency timings for `scheduler`). |
| v0.2.1 | 2026-12-18 | `#477` / `task-161` | Phase B1a ownership split: added L0 `boot` module (`docs/modules/boot.md`, `modules.json`) owning `src/kern.c`, `src/kio.h`, `src/bootsec.c`, `src/dev/boot_sec.c`. `rl_boot()` call-site move deferred to Phase B1b. |
| v0.2.2 | 2026-12-18 | `#477` / `task-163` | Phase B3a: universal `memory` contract header `src/mem_contract.h` landed (types + `mem_req_valid()`, `modules.json` registration, hosttest); 0 B release, clients not yet wired. Report-slot pool extraction remains B3b. |
| v0.2.3 | 2026-12-18 | `#477` / `task-164` | Phase B1b: `rl_boot()` call site moved from `pf_pmc_boot` (`src/pf.c`) to dev-only `telem_boot` (`src/dev/62_telem.asm`, `call OCC_rl_boot` before `call OCC_pf_pmc_boot`); Phase B1 completely landed, 0 B release / 0 B playtest. |
| v0.2.4 | 2026-12-18 | `#477` / `task-166..168` | Contract headers landed across all 4 core backbone modules (0 B release/playtest/dev, hosttest-verified): `src/pf_contract.h` (B2a, PR `#1043`), `src/mem_contract.h` (B3a, PR `#1040`), `src/gov_contract.h` (B4a, PR `#1044`), and top-level `scheduler` `src/sched_contract.h` + `docs/modules/scheduler.md` (B5a). |
| v0.2.5 | 2026-12-20 | `#6` / `task-355` | Folded approved `MSG_gemini_20261220-0202.md` design updates: `D-arch-14` full replacement (no stock shadow fallback on `MEM_OOM_REFUSE` / `oom_skip_opt`), atomic caster+receiver deferral/skip, aliased memory lifetime barrier/reuse rule, GPU N+1 slot coverage & stall/bubble audit, `task-353` live-loop seams (`mem_stats_t` `mem_pressure`, `sched_frame_begin` / `sched_safe_point`, elastic `shd_batch.c`), and `#1151` two-bucket RAM rule (`118 MB` release + `10 MB` dev/playtest-only, zero uncounted memory incl. `oxos/kernel/pages`). |
| v0.2.6 | 2026-12-23 | `#1206` / `#1153` | Crystallized full-backbone culler migration plan (Slices 0–7): hybrid static-floor + profiler-driven `us/KB` `governor`→`memory` priority stealing (`mem_set_priority` + safe-point reclaim), `REL` single-writer cache miss/rebuild sub-meters, `SCHED_DOM_IO` `N+1`/`N+2` async `Z:` prefetch, shared `frame::fc_pred` multi-horizon camera predictor (GEAA, culler, future texture streaming), and 5-axis full-matrix hardware benchmark. |
| v0.2.7 | 2026-12-23 | `#1206` Slice 3 | Migrated all 10 culler buffers onto `src/memory.c` contracts (`occ_zb`, `occ_log`, `occ_cbuf`, `occ_sctri_scr`, `occ_sctri`, `occ_rbc`, `occ_rbc_aux`, `occ_pcache`, `occ_pbj`, `dch_t`), added `memory:dv_pool_free` for DEV-only `occ_rec`, and added `culler:occ_arena_end_frame` invoked by `frame:pp_frame_end_c` strictly after `occ_pub -> occ_restore()` and before `mem_frame_tick()`. |
| v0.2.8 | 2026-12-23 | `#1206` Slice 4 | Eliminated `src/occ_level.c` (`4->0`) from `gov_exceptions.tsv` via `profiling::pf_cyc_get`, added 4 single-writer `REL` cache-miss sub-meters (`PQ_CULL_{SC,RBC,PC,PBJ}_MISS`), wired `pf_life_record()` (`occ_log`/`occ_cbuf`/`occ_sc_scr`) and `pf_stall_record()` (`occ_hyb`/`occ_pbj`), and wired `governor::gov_cache_register()` + `us/KB` priority/resize tick, `LR_OPATH` dual-path selector (`gov_occ_path`), and `occ_cht` pressure scaling. |
| v0.2.9 | 2026-12-23 | `#1206` Slice 5 | Centrally registered culler/GEAA DAG passes + multi-slot `SCHED_SLOT_N_PLUS_1_OCC` (`hs_tab[0..1]` at `gm_post` + pre-Present, single Z-clear, zero-wait CPU fallback), wired `pf_med3[]` 3-frame rolling median + isolated `PQ_CULL_GPU`/`PQ_SEAM_GPU` spans with `gm_ovlap` phase subtraction, moved `occ_zb` to requester-released `MEM_LIFE_FRAME` (344 KB/frame explicitly freed), tightened `bb-memory` per-contract release + `bb-pf-gov` per-knob CPU/GPU meter enforcement, and reverted lens-flare visibility hooks to 100% stock pending full backbone redesign (`#1213`). |
| v0.2.10 | 2026-12-23 | `#1206` Slice 5b | Moved `occ_hyb` `LIN_D16` Z-only clear (`0x0000FFFF`) inside the WC `hy_body()` push-buffer so unused armed slots issue zero GPU clear work; added `scheduler::sched_mem_bump()` (4-slot bounded temporary priority boost restored at the next `sched_safe_point()`) and `TestSchedRuntimeDAGAndSafePoint`. |
| v0.2.11 | 2026-12-23 | `#1206` Slice 6a | Extracted shared L3 `frame::fc_pred` multi-horizon camera & player-movement predictor (`pos_n1`, `pos_n2`, `pos_med`, `fwd_med`, `vel_pos`, `vel_fwd`, `fc_pred_extrap_rows`) into `src/fctx.c` / `src/hal/fctx.h` with NaN-safe rotation (`>25.8 deg`) + teleport (`>4.0 u/frame`) + frame-gap cut suppression; migrated `src/seam_pf.c` off duplicate camera history and added `tools/hosttest/fc_pred_test.go`. |
| v0.2.12 | 2026-12-23 | `#1206` Slice 6b | Added `src/occ_disk.c` (`culler` `<map>.occ` async `Z:` LRU backing capped at `1,344 KB` for `occ_sctri`/`occ_rbc_aux`/`occ_pcache` only, keeping `occ_pbj` strictly RAM-only): dual 1,024 B alternating header+directory slots + CRC-32 (`fx_crc`), synchronous `0x60` header load + unbuffered async `0x48` reads (`fx_aread`, max 1 in flight), live cache snapshot/hydration, `fc_pred`-driven `SCHED_DOM_IO` prefetch suppressed under OOM, wired inside `occ_publish()` (`occ_xsave`-protected), and host-tested in `tools/hosttest/occ_disk_test.go`. |
| v0.2.13 | 2026-12-23 | `#1206` Slice A | Graduated `src/occ_hyb.c` across `release`/`playtest`/`dev` (`hyb_on=2` governor auto-select, `PQ_CULL_HYB` promoted to `REL`), migrated off `dv_contig_alloc` onto lazy L1 `mem_acquire` contracts (`occ_hyb_depth` `FIXED` `144 KB` `GENERAL`, `occ_hyb_push` `STEPPED` `64..128 KB` `LOW_DMA`) with NV2A fence/GET-idle release, armed all 4 `HS_N=4` N+1 slots (`gm_lgt`, `gm_trs`, `gm_post`, `hyb_present`) with single WC body build + tail-JUMP retargeting, and re-enabled conservative sky scissor on `hyb_used` frames (`TELEM` escape `hyb_sky_off=0`). |
| v0.2.14 | 2026-12-25 | `#1243` | Closed-loop Memory Manager + Governor enforcement & `bb-memory` R1–R5: added `mem_elastic_bind`/`unbind`/`snapshot`, `mem_ensure`, `mem_hwm_tick`, `mem_map_end`, `mem_frame_leak_count`, `mem_last_oom_fault` (`src/memory.h`), `gov_mem_arbiter_tick` (`src/gov.h`, registered under `governor` in `modules.json`), wired `gov_cache_register` to `mem_elastic_bind`, enforced `bb-memory` R1–R5 in `tools/h7`, and verified 99/99 (100%) live Xbox branch coverage. |
| v0.2.15 | 2026-12-29 | `#55` Wave 4 | Retired `src/asm/60_debug_tools.asm` (1,261 L) and `src/asm/61_stats.asm` (329 L) into pure C (`src/shot_cap.c`, `src/ini_cfg.c` under `filesystem`; `src/pf_ov.c` under `profiling`; `src/clear_hotkey.c`; `src/present_pacing.c`; `src/playtest/playtest.c`), statically wired `dev_wait_*`/`dev_tsc_us` in `src/gov_waits.c`, deleted `OVS_*` pointer table and `st_wbuf`, shrunk `ASM_BSS_SIZE` and `OCC_OFF` (`0x5000`/`0x6000`/`0x8000`), and updated `modules.json`. |
