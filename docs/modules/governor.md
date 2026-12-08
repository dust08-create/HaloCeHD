# governor

## Purpose

Measure the work limiting frame rate (`gov_frame`).
Choose quality or CPU-work changes that can improve the frame (`gov_frame`).
Keep or undo changes according to measured benefit (`lr_*`, `gcs_*`).

## Owns

`src/gov.c`, governor assembly glue, wait accounting and CPU-lever wrappers.
`gov_meter`, `gov_ph`, `gov_slack_us`, lever registry `lr_ord` and per-window decisions are governor data.
D3D wait 0x1882D0, vblank 0x181170 and Halo Sleep 0x12EBB are metered by the wait wrappers (`src/asm/47_waits_limiter.asm`).

Files: `src/asm/42_gov_glue_ab.asm`, `src/asm/47_waits_limiter.asm`, `src/asm/53_cpu_levers.asm`, `src/gov.c`, `src/playtest/pt_rate.c`.

Rating builds (#330, D-arch-95 slice A, `src/playtest/pt_rate.c`, owned here as the governor's owner-test harness; owner-test playtest / ptagent only): `H720_RATE=rad|dec|res|shd|geaa|ip|ptl|tl|ai` (an environment switch of `h720-build`, never in the manifest; tag `r330<lever>o`, flavour suffix after it) compiles `RATE_LEV` and gives one build per lever. It reuses the shadows owner path: `shb_tick` takes the two A/B pad slots at boot, BACK + D-pad RIGHT = the lever one reduction step down, BACK + LEFT = one up, clamped 0..max; the boot-active label reads `RATE <lever> step n/max`. `rate_apply` runs after every `gov_frame_core` and writes every level the asm reads: the rated lever = the owner's step, all other levers 0 (full quality), so the governor still measures but cannot move anything. RES needs DYNAMIC RESOLUTION (max 0 otherwise, label says so); IP has no governor steps (CL_IP retired), its two steps are on / off. Release and every other flavour: +0 B (no define). Check: `emu_rate` (real `gov_step` + `shb_tick`). Not documented: the owner's ratings (recorded on #330).


## Does NOT own

A separate deadline scheduler is the required architecture, not another name for this governor.
Feature eligibility, memory placement and the user’s culler enable remain with their owners (`sb_obj`, `ar_place`, `GL_OCC`).

## Entry points and who calls them

Present/pacing assembly calls `gov_step`, which supplies frame and GPU-span inputs to `gov_frame`.
Assembly consumes lever outputs including `gov_ai_lv`, `gov_tl_lv` and resolution settings (`src/asm/42_gov_glue_ab.asm`, `src/asm/53_cpu_levers.asm`).
GEAA publishes path and shed reachability; `pf_frame`/`pf_window` provide the attribution (`src/pf.c`, profiling; each lever reads its one quantity `lr_tab[].q`), `seam_hyb_path`.

## Budgets

Release map-linked C symbol bytes: 27,618 B across 289 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Per-frame GPU work: measurement and feature levers are scene dependent; a fixed GPU budget is not documented (`gov_ph`, `gov_meter`).

## Rules

- D-arch-1: scheduling (a module separate from the governor) selects when and by which path work runs before the governor reduces eligible work; both use one cost model. [no check yet]
- D-arch-126 (owner 12-06, #316): `occ_decal`'s cost is split by purpose. The stacking limit (no more than 2 overlapping decals; a performance knob) and the governor's decal LOD count as governor time; the occlusion test counts as culling. Quote: "Count as governor time, this should be a performance knob to not draw overlapping decals up to the limit of 2 overlapping, if you mean culling the decals then that should be under culling." The decal code is split by owning module (D-arch-131, #434).
- D-arch-137 / #542 (S1 of #434): the governor owns the decal LOD steps (`dec_lod_k` in `src/gov.c`) and publishes the level and the squared step as `gov_dec_lv` / `gov_dec_k2` with `gov_pub()`; `fx_decal` only reads them. `gov_pub()` is the one publish of the levels that other modules read as plain values (object detail factor `gov_lod_k`, shadow level `gov_shd_lv`, the two decal values): it replaces the two copies in `gov_frame` and `rate_apply`. Meter `GOV_DEC` (pf_q.h, lever DEC): the decal LOD and the stacking limit (`dec_stacked`, knob `dec_stack` = 2 layers, 1 with the decal LOD level), 1 decal in 8 timed with exact counts, added to the governor bucket `GOV` by the frame close. `lr_tab` still has no own meter for LR_DEC (judge unchanged). The published level changes one frame after the window decision, like `gov_lod_k` always did; main read `gov_lv` live in the decal draw.
- D-arch-146 (owner 12-07, #434, Q2): the decal stacking limit stays under ADAPTIVE QUALITY as today and its time is governor time. Quote: "yes this should stay as part of the adaptive quality knob scaling".
- D-arch-156 (owner, #471 / #512): the governor is active on the main menu (map type 2, `STK_MAP_TYPE`); only a loading screen (`g_loading_override`) freezes it. `gov_frame` calls `gov_reset` at every main menu <-> map boundary, so menu learning never reaches gameplay and gameplay learning never reaches the menu. Owner-visible: every map entered from the menu starts at boot lever levels. [check: `emu_telem`]
- D-arch-160 to D-arch-162: the governor requests memory contract changes for elastic knobs and tracks them as knobs; see [memory](memory.md) for the chain governor, memory, scheduler, owner, governor.
- Knob classes (`docs/modules/knobs.tsv`): `lever` changes frame cost and trades some quality; `fixed` has no frame-cost effect (debug, correctness, owner settings); `opt` (D-arch-138, owner 12-07, #435, Q4) is for always-on exact optimizations, such as `nmx_on`, `obi_on` and the scissors, which have no visible or gameplay effect (D-arch-130). D-arch-147 (#434, Q3, owner 12-07): the class also covers always-on optimizations whose visible change the owner judges negligible; each such knob names the owner's OK in its knobs.tsv row. Quote: "yes for what I deem negligible enough can just be always on". The gate's lever check accepts the class since #542 (`gate/crates/checks/src/integ/lever.rs`); it does not judge whether a knob deserves `opt`, the owner's OK in the row does, and an unknown class still fails.

## Design

Control uses CPU busy time after waits and a completed GPU span, not an assumed clock ratio (`gov_frame`). A window judges the bottleneck, changes a lever and verifies the change on its own measured effect (`gov_frame`, `lr_ord`). Resolution uses a learned pixel-bound share and measured GPU-limit evidence (`gr_F`, `gov_gpu_evidence`). Low-resolution FX should shed before main resolution; a reserved/unimplemented lever is not evidence that its saving exists (`lr_ord`, `GL_RES`).
Architectural contract: scheduling places work and switches execution paths first; governor reduces only work that placement cannot fit. Share costs and the pass/lever registry. Existing `gov.c` still contains path-selection policy and is a legacy combined controller, so this documentation does not invent a scheduler source module.
Every lever reports a predicted saving, then keeps the reduction only when measurement supports it. Soft target bands are owner review; the existing-path regression ratchet is the implementation gate. New prototypes need measurements before a target is set.

## Open questions

The separate scheduler and shared comprehensive registry are not implemented as their intended modules.
An accepted release CPU/GPU target per lever is not documented; scene-specific savings must be measured.
