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

Rating builds (#330, D-arch-95 slice A, `src/playtest/pt_rate.c`, owned here as the governor's owner-test harness; owner-test playtest / ptagent only): `H720_RATE=rad|dec|res|shd|geaa|ip|ptl|tl|ai` (an environment switch of `h720-build`, never in the manifest; tag `r330<lever>o`, flavour suffix after it) compiles `RATE_LEV` and gives one build per lever. It reuses the shadows owner path: `shb_tick` takes the two A/B pad slots at boot, BACK + D-pad RIGHT = the lever one reduction step down, BACK + LEFT = one up, clamped 0..max; the boot-active label reads `RATE <lever> step n/max`. `rate_apply` runs after every `gov_frame_core` and writes every level the asm reads: the rated lever = the owner's step, all other levers 0 (full quality), so the governor still measures but cannot move anything. RES needs DYNAMIC RESOLUTION (max 0 otherwise, label says so); IP has no governor steps (CL_IP retired), its two steps are on / off. Release and every other flavour: +0 B (no define). Check: `tests/emu_rate.py` (real `gov_step` + `shb_tick`). Not documented: the owner's ratings (recorded on #330).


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

## Design

Control uses CPU busy time after waits and a completed GPU span, not an assumed clock ratio (`gov_frame`). A window judges the bottleneck, changes a lever and verifies the change on its own measured effect (`gov_frame`, `lr_ord`). Resolution uses a learned pixel-bound share and measured GPU-limit evidence (`gr_F`, `gov_gpu_evidence`). Low-resolution FX should shed before main resolution; a reserved/unimplemented lever is not evidence that its saving exists (`lr_ord`, `GL_RES`).
Architectural contract: scheduling places work and switches execution paths first; governor reduces only work that placement cannot fit. Share costs and the pass/lever registry. Existing `gov.c` still contains path-selection policy and is a legacy combined controller, so this documentation does not invent a scheduler source module.
Every lever reports a predicted saving, then keeps the reduction only when measurement supports it. Soft target bands are owner review; the existing-path regression ratchet is the implementation gate. New prototypes need measurements before a target is set.

## Open questions

The separate scheduler and shared comprehensive registry are not implemented as their intended modules.
An accepted release CPU/GPU target per lever is not documented; scene-specific savings must be measured.
