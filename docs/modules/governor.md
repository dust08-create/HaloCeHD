# governor

## Purpose

Measure the work limiting frame rate (`gov_frame`).
Choose quality or CPU-work changes that can improve the frame (`gov_frame`).
Keep or undo changes according to measured benefit (`lr_*`, `gcs_*`).

## Owns

`src/gov.c`, governor assembly glue, wait accounting and CPU-lever wrappers.
`gov_meter`, `gov_ph`, `gov_slack_us`, lever registry `lr_ord` and per-window decisions are governor data.
D3D wait 0x1882D0, vblank 0x181170 and Halo Sleep 0x12EBB are metered by the wait wrappers (`src/asm/47_waits_limiter.asm`).

Files: `src/gov_contract.h` (#477 Backbone Phase B4a2: standalone governor lever & plan contract types + #1252 algorithmic scoring/median/radius helpers), `src/gov_v2.h` / `src/gov_v2.c` (#1387 Step 3: clean-sheet dual-horizon controller core, 5-checkpoint intra-frame trim, anti-flicker `GL_DEC` dwell, and Memory v2 arbiter weights/keep-score), `src/gov.c` (owns governor core wiring, live `lr_tab[]` / `lr_own()` metering, frame glue, `stats_tier`, `popts_update`, `ab_slots`, and `g_gm_sel`; `src/gov_glue.c` consolidated here in #1252; `src/asm/42_gov_glue_ab.asm` reduced to `equ` aliases + the 10-instruction `gov_tick` XMM trampoline), `src/asm/47_waits_limiter.asm`, `src/asm/53_cpu_levers.asm`, `src/playtest/pt_rate.c`.

Rating builds (#330, D-arch-95 slice A, `src/playtest/pt_rate.c`, owned here as the governor's owner-test harness; owner-test playtest / dev only): `H720_RATE=rad|dec|res|shd|geaa|ip|ptl|tl|ai` (the `--rate LEVER` flag of `h7 build`, never in the manifest; tag `r330<lever>o`, flavour suffix after it) compiles `RATE_LEV` and gives one build per lever. It reuses the shadows owner path: `shb_tick` takes the two A/B pad slots at boot, BACK + D-pad RIGHT = the lever one reduction step down, BACK + LEFT = one up, clamped 0..max; the boot-active label reads `RATE <lever> step n/max`. `rate_apply` runs after every `gov_frame_core` and writes every level the asm reads: the rated lever = the owner's step, all other levers 0 (full quality), so the governor still measures but cannot move anything. RES needs DYNAMIC RESOLUTION (max 0 otherwise, label says so); IP has no governor steps (CL_IP retired; `frame`-owned, rated on/off only, not a governor lever), its two steps are on / off. Release and every other flavour: +0 B (no define). Check: `emu_rate` (real `gov_step` + `shb_tick`). Not documented: the owner's ratings (recorded on #330).


## Does NOT own

Interpolation (`ip`, 60fps) is NOT governed: it stays purely `frame`-owned (`src/interp.c`) plus MOD OPTIONS, with zero governor coupling, and is never auto-shed (auto-shedding it causes jarring jitter).
Feature eligibility, memory placement and the user’s culler enable remain with their owners (`sb_obj`, `ar_place`, `GL_OCC`).

## Entry points and who calls them

Present/pacing assembly calls `gov_step`, which supplies frame and GPU-span inputs to `gov_frame`.
Assembly calls `gov_glue_tick` (via `gov_tick` XMM trampoline), `gov_glue_stats_tier`, and `gov_glue_popts` (`src/gov.c`), and consumes lever outputs including `gov_ai_lv`, `gov_tl_lv` and resolution settings (`src/asm/53_cpu_levers.asm`).
GEAA publishes path and shed reachability; `pf_frame`/`pf_window` provide the attribution (`src/pf.c`, profiling; each lever reads its one quantity `lr_tab[].q`), `seam_hyb_path`.

## Budgets

Release map-linked C symbol bytes: 27,618 B across 289 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Per-frame GPU work: measurement and feature levers are scene dependent; a fixed GPU budget is not documented (`gov_ph`, `gov_meter`).

## Rules

- D-arch-1: scheduling (a module separate from the governor) selects when and by which path work runs before the governor reduces eligible work; both use one cost model. [no check yet]
- D-arch-126 (owner 12-06, #316): `occ_decal`'s cost is split by purpose. The stacking limit (no more than 2 overlapping decals; a performance knob) and the governor's decal LOD count as governor time; the occlusion test counts as culling. Quote: "Count as governor time, this should be a performance knob to not draw overlapping decals up to the limit of 2 overlapping, if you mean culling the decals then that should be under culling." The decal code is split by owning module (D-arch-131, #434).
- D-arch-146 (owner 12-07, #434, Q2): the decal stacking limit stays under ADAPTIVE QUALITY as today and its time is governor time. Quote: "yes this should stay as part of the adaptive quality knob scaling".
- D-arch-156 (owner, #471 / #512): the governor is active on the main menu (map type 2, `STK_MAP_TYPE`); only a loading screen (`g_loading_override`) freezes it. `gov_frame` calls `gov_reset` at every main menu <-> map boundary, so menu learning never reaches gameplay and gameplay learning never reaches the menu. Owner-visible: every map entered from the menu starts at boot lever levels. [check: hardware, `xbx peek` of the lever levels after a menu map load; the old `emu_telem` check was archived in #657]
- D-arch-160 to D-arch-162: the governor requests memory contract changes for elastic knobs and tracks them as knobs; see [memory](memory.md) for the serial governor → memory → owner chain (`src/sched.c` retired in `#1224`).
- Live-loop seams (`task-353`, `#1224`): `gov_plan_sync()` consumes real `mem_stats_t` + live arena-batch `mem_pressure` (replacing hardcoded `0`, overridden under `#ifdef TELEM` only by `pf_inj_mem_press` = `1`/`2`), `gov_cache_tick()` uses `memory::mem_temp_bump()` (restored at `mem_frame_tick()`), and `GOV_SHED_MEM_PRESSURE` drives dynamic shadow elastic step-down or clean skip (never stock shadow fallback, `D-arch-14`).
- `GL_TFILT` (`#1374`/`#1190`): folded into master `ADAPTIVE QUALITY` (`g_gov_en` / `set_popts`) when `TEX FILTER` (`O_ANISO` / `set_aniso`) is `0` (`ADAPTIVE`, default/recommended); 6-rung seam-free Trilinear-only diffuse ladder (`AF 8X/4X/2X TRI` -> `1X TRI` stock bypass at `TFL_RUNG_STOCK = 3` -> `1X TRI +0.5` -> `1X TRI +1.0`). Global `BIL` is retired (grazing mip-band seams on water/floors); degrade rungs `4..5` write only native `GC_DEV+0x50C` (`0x1863C5`) with `g_tfl_need_settex = 0` (zero TSS writes, zero `settex_hook` flush thrash). `TEX FILTER` is always clickable: setting static `1X/2X/4X/8X` (`set_aniso = 1..4`) overrides and disables ONLY `GL_TFILT` (`GK2_TFILT`) via `tfl_aniso_to_rung()` while leaving all other Adaptive Quality knobs active; turning `ADAPTIVE QUALITY` OFF falls `set_aniso == 0` (`ADAPTIVE`) back cleanly to static `1X` (`1`) so the menu never displays `ADAPTIVE` when Adaptive Quality is OFF.
- Knob classes (`docs/modules/knobs.tsv`): `lever` changes frame cost and trades some quality; `fixed` has no frame-cost effect (debug, correctness, owner settings); `opt` (D-arch-138, owner 12-07, #435, Q4) is for always-on exact optimizations, such as `nmx_on`, `obi_on` and the scissors, which have no visible or gameplay effect (D-arch-130). D-arch-147 (#434, Q3, owner 12-07): the class also covers always-on optimizations whose visible change the owner judges negligible; each such knob names the owner's OK in its knobs.tsv row. Quote: "yes for what I deem negligible enough can just be always on". The `lever` check accepts the class (#434 S1).

## Design

`src/gov_contract.h` (#477 Backbone Phase B4a2, [backbone.md](backbone.md) §3.5) pins the standalone, header-only canonical `governor` contract types ahead of the Phase B4b ASM glue collapse, simplified to the owner-ratified 2026-12-18 8-lever emergent spec: `gov_lever_id_t` (the 8 active sheddable levers `dec|ptl|shd|rad|tl|geaa|res|ai`, `GOV_LEVER_COUNT == 8`; `ip` is not a governor lever, see Does NOT own), `gov_shed_reason_t` (`none`, `gpu_bound`, `cpu_bound`, `mem_pressure`), `gov_lever_cfg_t` (16 B, align 4), and `gov_plan_t` (152 B, align 4 — the single `const gov_plan_t *` struct Phase B4b's `42_gov_glue_ab.asm`, `47_waits_limiter.asm`, and `53_cpu_levers.asm` will read instead of scattered globals). There are no artificial `never`/`light`/`allow` cap tiers and no owner-cap shed reason: shed depth and order are purely emergent from each lever's measured rolling 3-frame median cost (`gov_lever_cfg_t.est_saving_us`) against target CPU (targeting N+1) / GPU headroom, weighted by the owner's visual (`v`, 0–5) and gameplay (`g`, 0–5) impact scores below (`gov_lever_cfg_t.visual_weight`/`gameplay_weight`, validated to 0–5); `max_step` is only the lever's natural hardware/menu step count. Layouts are pinned with `_Static_assert` for exact ASM byte offsets; fail-closed helpers (`gov_lever_cfg_valid`, `gov_plan_valid`, `gov_plan_is_shedding`) enforce bounds and `reserved == 0` (§5). Header-only and not yet wired into release code (`0 B` release/playtest/dev); host-tested by `tools/hosttest/gov_contract_test.go`.

Owner-ratified lever impact weights (2026-12-18; `#1190`/`#1387` calibrated 2026-12-28):

| Lever | `v` (visual) | `g` (gameplay) | Meaning |
| :--- | ---: | ---: | :--- |
| `dec` | 1 | 0 | Decals (`vis_q4 = 16`) |
| `ptl` | 2 | 1 | Particles (`vis_q4 = 48`) |
| `shd` | 2 | 1 | Dynamic shadows / object detail (`vis_q4 = 48`) |
| `tfilt` | 4 | 0 | Adaptive trilinear/AF ladder (`vis_q4 = 64`) |
| `rad` | 3 | 2 | Radial / omni light radius (`vis_q4 = 80`) |
| `wldn` | 5 | 0 | Pass 4 normal-perturbed reflections/cubemap (`vis_q4 = 80`, bumped `4 -> 5` in `#1190`) |
| `geaa` | 4 | 1 | Edge AA (`D-arch-1` protects required AA) |
| `tl` | 4 | 2 | Tick pose detail (`vis_q4 = 96`) |
| `ai` | 0 | 5 | AI / CPU tick work (`vis_q4 = 80`) |
| `res` | 5 | 3 | Dynamic render resolution (`vis_q4 = 128`, bumped `g +1` in `#1190`) |

`ip` (60fps interpolation) is NOT governed (`frame`-owned only, above); shed order is emergent from rolling 3-frame median `est_saving_us` vs. CPU (N+1) / GPU headroom weighted by `(v, g)`, not a fixed tier order.

Control uses CPU busy time after waits, exact `N-1` per-pass timings + live intra-frame elapsed cursor (`pf_intra_snap()`, `#1390`), `N+1` CPU submit-lead (`n_plus_1_lead_us`), and completed GPU spans, never an assumed clock ratio (`gov_frame`, `gov_checkpoint`).

### Clean-Sheet Governor v2 Dual-Horizon Controller (`#1387` Step 3, `src/gov_v2.h` / `src/gov_v2.c`)
- **Dual-Horizon State (`base_lv[]` vs `intra_lv[]`):**
  - **Inter-Frame Steady-State Horizon (`gov2_step_inter` -> `base_lv[]`):** Runs every active frame on 3-frame rolling medians (`cpu_us`, `gpu_us`, `n_plus_1_lead_us`) to reject single-frame spikes without 0.5 s window lag. Classifies bottlenecks in priority order `N+1 starve (lead < 0) > GPU > CPU > headroom`, drives an asymmetric-deadband Q8 PI controller (`[-900, +300] us`, leaky integral decay inside deadband, anti-windup saturation freeze, conditional-sign integral reset), sheds by live marginal utility `(step_save_us << 8) / vis_cost_q4` (preserving all existing CPU/GPU knobs, steps, and owner-ratified `(v, g)` weights; `CL_IP` excluded), and restores highest-impact knobs first once headroom covers `step_save_us` (`85%` margin) without deadlocking behind `GL_RES`. Every 0.5 s window (`gov2_sync_knobs`), live `lr_own()` / `gov_gpu_est()` / `cl_est()` / `gr_predict()` measurements refresh `step_save_us`.
  - **Intra-Frame Remaining-Budget Horizon (`gov_checkpoint` / `gov2_intra_eval` -> `intra_lv[]`):** Fires at 5 render-window checkpoints (`CP_TICK=0` @ `GM_WB`, `CP_CULL=1` @ `GM_PREP`, `CP_OBJ=2` @ `GM_OBJ`, `CP_BSP1=3` @ `GM_BSP1`, `CP_LGT=4` @ `GM_LGT`) via `gpu_mark_c() -> gov_la_step()`. Projects `elapsed_cpu_us + rem_n1_us` from `pf_intra_snap()`; when projected time exceeds budget or `n_plus_1_lead_us < 0`, transiently trims only zero-flicker downstream knobs (`GL_LTRI`, `CL_PTL`, `GL_WLDN`) in `intra_lv[]`, suppresses inter-frame restore on that frame, and restores `base_lv[]` cleanly at `GM_PRESENT` / `gov2_frame_start()`. Both `gov2_step_inter()` and `gov2_intra_eval()` share branchless `gov2_select_knob_lv()` (`(step_save_us << 8) / vis_cost_q4`), so `GK2_WLDN` (`vis_q4 = 80`) never sheds ahead of cheaper GPU knobs (`DEC`/`PTL`/`SHD`/`TFILT`/`RAD`) and sheds strictly before `GK2_RES` (`vis_q4 = 128`), while `GK2_RES` restores strictly first.
  - **Unified `240p..1080p` & `1080I FIELD` `GK2_RES` Integration (`#1190`):** Driven by separate `DYNAMIC RES (MENU/SP/MP)` toggles on the `RESOLUTION` page (min/max sliders & `DYNAMIC RESOLUTION` submenu retired). `gg_step()` exposes `14` unified isotropic `16:9` steps (`1920x1080 -> 432x240`) for regular `1080I` (`g_res_cur == 4`), `10` isotropic steps (`1280x720 -> 432x240`) for `720P` (`DYN_MODE = 6`), `6` isotropic steps (`848x480 -> 432x240`) for `480P WIDE` (`DYN_MODE = 6, g_dyn_maxH = 480`), and `5` horizontal-only steps (`1920 -> 1600 -> 1440 -> 1280 -> 1120 -> 960` at fixed `H = 540`) for `1080I FIELD` (`g_res_cur == 7`). All modes share `dyn_area_q8()` and integer `dyn_predict_save_us()`.
- **`GL_DEC` Blood-Splatter Anti-Oscillation Fix (`GOV2_KF_SMOOTH_DWELL`):** Live Xbox `1080I FIELD` playtests showed legacy Governor v1 toggling `gov_lv[GL_DEC]` `1 <-> 0` every ~1 s on borderline 60 FPS scenes (`occ_declod` flicker). `GK2_DEC` is now strictly GPU-only, lives exclusively on `base_lv[]` (never mutated mid-frame by `intra_lv[]`), and enforces continuous headroom dwell (`>= 120` frames at 60 Hz / `>= 60` frames at 30 Hz, `~2.0 s`, reset on any frame outside `err < -900` or with intra-frame trim) before stepping back down.
- **Memory v2 Arbiter Seam (`gov2_mem_weights` / `gov2_mem_keep_score` / `gov_mem_v2_arbiter()`):** Computes per-frame Q8 bottleneck weights (`w_cpu_q8`, boosted `+64` on `N+1` starve; `w_gpu_q8`), economic `keep_score`, and a PSI refault guard (`psi_refault` when elastic `miss_count >= 4` adds `+512` protection to actively refaulting clients). Works seamlessly with current `src/memory.h` (`gov_mem_arbiter_tick()`) and exposes `gov_mem_v2_arbiter()` ready for `#1380` `MmV2GetApi` @ ordinal `453`.
- **Legacy retirement:** Replaced legacy `gov.c` ad-hoc holdback/probe/chain/fast-lane state machines (`gf_*`, `gp_*`, `gcs_judge`/`gcs_rest`, `gw_under` 1-step restore, and legacy 2-cp `gov_la_step` mid-frame decal mutation). `src/gov_lookahead.h` remains standalone for legacy unit-test compatibility; resolution pixel-share modeling (`gr_F`, `gov_gpu_evidence`), `lr_tab[]` / `lr_own()` metering, and `gov_plan_current()` remain intact.

Architectural contract: execution-path switches (`LR_OPATH`, `LR_SPATH`) run before quality reductions (`D-arch-1`); governor reduces only work that path switching cannot fit (`src/sched.c` retired in `#1224`).

### Generalized Elastic Cache Priority & Dual-Path Selection (`#1206` Slice 2 & 4, `#1153`)
- **Generic elastic-client scoring (zero feature-specific memory logic):** Every `MEM_PROFILE_CONTINUOUS` / resizable cache registers a descriptor (`handle`, `owner_id`, `domain = CPU_CACHE | GPU_RT | DMA_STREAM | IO_LRU`, `base_priority` `0..254`, `{min, max, step}`, and one single-writer `PQ_*` miss/rebuild cost meter `pf_cost_q`).
- **Profiler-driven `us/KB` priority boost:** Each governor window reads `cost_us = pf_mean[pf_cost_q]`, weights it `1.0x` when `domain` matches the active bottleneck (CPU-bound → `CPU_CACHE`/`IO_LRU`; GPU-bound → `GPU_RT`/`DMA_STREAM`) and discounts it (`0.25x`) off-bottleneck, then computes `effective_priority = clamp(base_priority + k * (weighted_cost_us / max(step_kb, 1)), 0, 254)` (`255` reserved for unstealable `FIXED`).
- **Negotiation & anti-thrash:** Governor emits `mem_set_priority(handle, effective_priority)` and requests `mem_resize(handle, granted + step_bytes)` when `weighted_cost_us` exceeds threshold outside a 2–4 window dwell; `memory` performs safe-point stealing or returns `MEM_DENIED` (`backbone.md` §3.2, §4.2). The same interface serves culler caches, GEAA `.smm` LRU, shadow atlas, `#218` pre-skin VB, and future texture streaming.
- **Culler path & chunk levers:** `LR_OPATH` switches between pre-`GM_WB` CPU `occ_zb` (GPU-bound) and `occ_hyb` Frame N+1 `HEAD` GPU depth (CPU-bound/headroom) using `PQ_CULL` vs. `PQ_CULL_GPU` *before* quality shedding (`D-arch-1`); `occ_cht` (`8/16/32`) trades `AUX_N` footprint vs. per-triangle tests.
- **Per-knob CPU & GPU metering (`#1225`):** `lr_own()` (`src/gov.c`) returns each lever's exact isolated meter on both resources: CPU uses `pf_mean[lr_tab[id].q]` when present or sums `pf_wph_cpu[]` over `lr_tab[id].ph` (metering `GL_RAD`, `GL_DEC`, `GL_SHD` on CPU instead of returning `0`), while GPU uses `pf_mean[lr_tab[id].q_gpu]` when present (`LR_RES` → `PQ_GPU_BUSY`, `LR_GEAA`/`LR_SPATH` → `PQ_SEAM_GPU`, `LR_OPATH` → `PQ_CULL_GPU`) or sums `gph_avg[]` over `lr_tab[id].ph`.

## Open questions

- An accepted release CPU/GPU target per lever is not documented; scene-specific savings must be measured.
- Planned tile-aware perceptual governor weighting (`32×18` `{luma_max, contrast, velocity}` pyramid, continuous `MIPMAPLODBIAS`/AF/LOD offsets, and per-tile GEAA/TAA/reprojection handoff, `#1261`): see [PERCEPTUAL_TILE_RENDERING.md](../PERCEPTUAL_TILE_RENDERING.md).
