# geaa

## Purpose

Find edges and soften them through a shared depth mask and resolve (`seam_post`).
Support world, rigid and skinned geometry (`seam.c`, `seam_model.c`, `seam_skin.c`).
Choose CPU or hybrid execution without changing the intended edge coverage (`seam_hyb_path`).

## Owns

All `seam*` C/header files and the `ea_skin.c` experiment, including table/cache ownership (`sem_dpool`, `se_budget`).
The stock geometry inputs come through the culler and model hooks (`sem_vis`, `seam_rec_fp`, `src/asm/45_occ_glue.asm`).
Post processing is reached from the stock 0x5D8C1 call to 0x606B0 through `gm_post` and `fa_s_seam` (patch table, `src/asm/40_gpu_timing.asm`).

Files: `src/dev/ea_skin.c`, `src/seam.c`, `src/seam_ctr.c`, `src/seam_hyb.c`, `src/seam_hyb.h`, `src/seam_ls.c`, `src/seam_model.c`, `src/seam_model_cache.c`, `src/seam_p2.c`, `src/seam_pf.c`, `src/seam_skin.c`, `src/seam_tab.h`.

## Does NOT own

The culler owns visibility verdicts; GPU owns D3D state restoration; memory owns the separate offscreen block.
Governor levels select eligible reductions but do not redefine AA eligibility (`sb_obj`, `sc_bcls`).

## Entry points and who calls them

`gm_post` calls `fa_s_seam`, which calls `seam_post`; `seam_bsp_loaded`, `se_bulk`, `se_bdone` manage BSP input/build completion.
`seam_rec_part` and `seam_rec_fp` record model and first-person parts; `se_model_begin` and `sem_draw` manage their edge work.
`seam_hyb_path` exposes the execution-path choice to `gov.c`; `sc_post` builds the contrast input (`seam_ctr.c`).

## Budgets

Release map-linked C symbol bytes: 93,505 B across 511 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

`SEM_PBIG` caps the model table/VB pool at 1.5 MiB; `se_budget` charges the BSP arena (`src/seam_model.c`, `src/seam.c`). These pools are distinct from the offscreen arena.
Per-frame GPU work is scene-dependent; the comparison table below preserves the documented evidence and its confidence. An accepted release timing budget is not documented.

## Rules

- D-geaa-2: provide AA for every non-eligible edge, including skinned and first-person geometry; remove cost spikes through design rather than admission deadlines. [no check yet]
- D-geaa-3: resolve GEAA spikes and failures without caps, back-off or skipped required AA; crash recovery obeys the crash module recovery rule. [no check yet]
- D-geaa-4: retain analytical lines for static and rigid geometry and feed cheaper character edge sources into the same resolve. [no check yet]
- D-geaa-5: keep shell, analytical-line and wireframe sources with per-part scheduling and a table-free cache-miss fallback. [no check yet]
- D-geaa-5a: replace analytical edges with wireframe only after selective edge control and matched quality/cost evidence justify losing CPU offload. [no check yet]
- D-geaa-5b: test each proposed edge source and maintain one quality, CPU/GPU time and memory comparison matrix. [no check yet]
- D-geaa-6: retain load-time reservation, table caching, streaming and LRU eviction for operation within 64 MB. [no check yet]
- D-arch-64 / D-arch-63: the model cache `.smm` is `Z:\h720\seam\<map>.smm` (it was `D:\aa`), under the one shared Z: budget of the filesystem module with the free-space floor; the loaded map's file is pinned (never evicted, no 6 MiB `.smm` cap). A release build writes nothing to D: but the screenshots and the ini. [no check yet]
- D-arch-65: the model cache is a best-effort disk-backed LRU before the deadline; GEAA asks the memory manager and the governor for memory only and does not know the 64 / 128 MB distinction. [no check yet]
- D-geaa-7: target edge data in the visibility frame or at most one frame later; report provisional cache waits and evictions without failing WIP acceptance. [no check yet]

## Design

BSP edge records store face planes; model tables use rigid node or skinned bind-space information (`seam.c`, `struct sem_edge`, `seam_skin.c`). CPU selection emits lines into the clip ring; hybrid selection uses resident edge VBs (`seam_hyb.c`, `seam_tab.h`). Disjoint screen boxes may reorder to group compatible programs (`sem_psched`).
Window constants (#198): `seam_frame_begin` snapshots window 0's rows and camera (`se_rows`, `se_cam`, after `vsm_hook` wrote `g_vsm_win` at window begin) and computes `se_nw` = {|row 0|^2, |row 3|^2} once there (`se_nsq`); `sem_record`'s priority key reads it instead of recomputing the two dot products per object key. `se_nw` is GEAA-owned (8 B .bss), not part of `fc_w`; the order and the one-write rule are asserted in `tests/emu_gpu.py` (task 198). Snapshot point (#305): `occ_restore_win` (`occ_cull.c`; the first call of `occ_collect` in `occ_fhook`, the window hook at Halo's sky call) calls `seam_frame_begin` for EVERY rendered window, after `fc_window` and before `occ_collect`'s own gates. No asm line changed (asm is frozen, D-arch-18). It used to run from `occ_frame`, which `occ_collect` skips when Halo's BSP1 flag `0x2D2B80` is 0 (a BSP-less cinematic shot, the a10 opening in space): those frames had no snapshot and `seam_post` refused them with SM_SKNOSNAP, so the shot got no GEAA. The rules are unchanged (window 0, not the mirror pass, not a mirrored camera `0x2FC6EC`); `seam_post` needs the culler's walk (`occ_valid`) for the BSP source only: without it that source is dropped for the frame (`se_srcmask`) and the model sources still draw; SM_SKNOSNAP is left for a stale snapshot, or a frame whose only source was the BSP one. Behaviour change with the culler off (`g_occ_on` 0; `occ_collect` skips every window, `occ_valid` stays 0): that used to be SKNOSNAP on every frame, now the model sources draw (D-arch-82: the culler is off, GEAA's model sources still run). A BSP-less frame with the BSP source dropped and no model records takes SM_SKEMPTY before any GPU state setup (the leftover BSP edge count is ignored then). [check: tests/emu_seamsnap.py (real `occ_fhook` -> `occ_restore_win`: BSP-less and BSP windows snapshot once, refused window kinds do not, a stale snapshot is refused; the same test fails on the pre-#305 build), tests/emu_gpu.py "305" checks (`seam_post` refusals)]
The node-space camera in `sem_tclook` is per node (`sem_compose`), not `se_cam`, so its length stays per lookup.
One charged pool holds tables and VBs; cache validation checks version and checksums and rebuilds invalid entries (`SEM_PBIG`, `semh_fit`, `sem_verify`, `seam_model_cache.c`). Disk writer steps belong at load/pause, not live gameplay. Prefetch uses predicted views without evicting useful resident work (`seam_pf.c`).
Only non-first-person, non-eye-inside, small and distant low-contrast records may be shed (`sb_obj`, `SB_PROT`, `SB_ETH`, `sc_bcls`). First-person arms have their own rows and no LOD shedding (`seam_rec_fp`). Contrast is a coarse live-colour grid with optional refinement, and 255 means neutral/unknown (`sc_q`, `sc_post`).
Required architecture: precompute where possible, make data available in the visibility frame or one frame later, and choose a fallback per part rather than withhold AA. Existing age admission (`SEM_AGE`, `SEM_AGEFP`), no-table skip and the tiny-part no-draw LOD remain gaps against that contract (`sem_bcap`, `sem_draw`). The hybrid path uses the same table, so it cannot rescue a table miss (`seam_hyb_path`).

Per-element reciprocal square roots use `sse_rsqrt` (`src/helpers.h`: rsqrtss plus one Newton step, relative error <= 2^-22) instead of `1.0f / sse_sqrt(x)` (#174, D-arch-31; inline asm in a C header, D-arch-40: the assembly freeze does not cover inline-asm hot-path optimisations): `se_plane` (per triangle), `sc_reproject` (per contrast query), and the open-edge axes in `semh_emit` / `semk_build` (per edge). Per-frame setup (`sc_begin`, `sep_draws`) keeps the exact divide. `sse_rsqrt(0)` is not finite, so every site keeps its zero guard. The two hybrid guards changed from `l > 0` to `l > 1e-30f` (D-arch-41: small near-zero edges are skipped for speed; the silhouette path will take most of them over) because the estimate is not finite for a denormal: a degenerate open edge with a squared length in (0, 1e-30] now takes the else branch (zero axis scale, so a zero axis) where before it was scaled by 1/sqrt(l), a huge number (1e15 or more). Accuracy proof: `tests/emu_rsqrt.py`.

The S-HYB rigid conversion (`semh_build`) decides each node's edge format (F2 48 B / F1 72 B) ONCE, in the size pass, from the node's radius enlarged to every face plane's distance (`semh_rr`, the same value the emit pass uses); a stored radius < 4 whose planes push R >= 4 was sized 48 B and written 72 B, a VB chunk overflow (#179; `tests/emu_hybvb.py`, telem counts a size mismatch in `SH_CFAIL`).

### Edge-source comparison

These are carried-forward measurements or estimates, not a fresh console validation. Historical runs with fewer than three windows remain indicative. No candidate is accepted solely by these numbers.

| Source / path | Coverage and memory | Cost evidence | Remaining proof |
|---|---|---|---|
| Analytical CPU | silhouette + crease; table estimate 8.3 KiB/part | fixture 94.5 us select/emit; forced battle hook 9.7–13.6 ms/frame | forced-path honoring and cache wait |
| Analytical hybrid | same edges; additional VB estimate 16.9 KiB/part | estimate 30–100 us CPU + 0.10–0.15 ms GPU/part | matched three-window console runs |
| Back-face shell / GPU | silhouette only; no topology table | 2.2–2.5 ms/skinned group, b30 stock, two windows | owner quality verdict; near creases |
| Wireframe / GPU | all back-face triangle edges; no table | 8.0–10.5 ms/same group, two windows | suppress interior edges without losing required edges |
| Wireframe depth/bias | silhouette-like, no table | estimate 0.03–0.08 ms/part if early Z saves | measure vertex/setup floor and fragment savings |
| Small-part shell/coarse LOD | silhouette only | estimate <1 us choice; GPU not documented | LOD census, tunable cutoff, required-edge coverage |
| Selected line list | exact table-selected set; extra 4 B/edge list | estimate 80–140 us CPU + 0.01–0.03 ms GPU/part | matched selector and draw cost |
| Indexed edge flags | exact only if hardware supports control; estimate 87 B mask/part | estimate 45–170 us CPU; GPU unknown | indexed/skinned capability probe |
| Screen-space SDAA | screen-space; no topology table | historical ~9 ms/near Elite | cost is prohibitive without a new design |
| Stencil-masked consumer | screen-space rejection | historical 6.9–7.0 ms vs depth reject 0.27 ms | mechanism not established; no speed claim |

Current analytical implementation anchors are `sem_draw` and `seam_hyb.c`; shell/wireframe and edge-flag variants are unlanded candidates, not code in this checkout. `seam_src` here selects geometry classes, not edge-source algorithms. Compare identical edge sets, scenes, clocks and part scopes over at least three windows, include memory and selector/build cost, then inspect frozen HUD-free images and an owner-playable A/B. Near parts retain creases; silhouette-only is a small/distant tier. Tables/streaming remain required for 64 MB even if a table-free fallback succeeds.
Depth compression prevents treating the stock depth surface as an ordinary sampled texture; the current shared mask uses depth push (`seam_post`). A fresh stencil architecture or multi-pass per-pixel math needs measured cost before implementation.

Convex/concave edge classification and quantized-length LOD are implemented by `sem_cvx` and `sem_lod` in `src/seam_model.c`: concave plain edges cannot be visible silhouettes and are omitted, while concave creases remain interior edges. Open, inconsistent and deforming edges retain their conservative treatment. The four current screen-radius thresholds include a no-draw smallest tier; that remains a gap against the coverage contract.

## Open questions

The current code still has table-miss and LOD coverage gaps; cache wait/eviction thresholds remain informational (`tools/measure/geaa_accept_thresholds.json`).
First-person arms exceeding the hybrid node limit, hardware-tuned silhouette cutoffs, GPU pre-skin and a contrast mip-chain design are unresolved (`semh_build`, `seam_skin.c`, `seam_ctr.c`).
Full cache-miss/near-crease replacement by wireframe and edge-flag capability remain unproven (`seam_src`).
