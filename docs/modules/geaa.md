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
AA eligibility is defined by `sb_obj` and `sc_bcls`.

## Entry points and who calls them

`gm_post` calls `fa_s_seam`, which calls `seam_post`; `seam_bsp_loaded`, `se_bulk`, `se_bdone` manage BSP input/build completion.
`seam_rec_part` and `seam_rec_fp` record model and first-person parts; `se_model_begin` and `sem_draw` manage their edge work.
`seam_hyb_path` exposes the execution-path choice; `sc_post` builds the contrast input (`seam_ctr.c`).

## Budgets

Release map-linked C symbol bytes: 93,505 B across 511 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

`SEM_PBIG` caps the model table/VB pool at 1.5 MiB (dropping to `SEM_PSMALL` under live `mem_pressure_active()`); `se_budget` is unified under `src/memory.c` contracts (`#1380 Wave B2`, `D-arch-65` — zero 64/128 MB boot split):
- **`seam_cpu`** (`CONTINUOUS`, `MEM_LIFE_MAP`, `Z_LRU`, `0 -> 256 -> 6144 KiB`, 4 KiB page-elastic, `PQ_SEAM`): CPU-cached GEAA tables (`se_glob`, `s->p`, `s->vh`, `sem_blk[cpu]`, `sem_dpool`, `sem_frames`, `sem_lists`, `sem_fs`, `sem_lab`, `sem_abuf`, `se_w.buf`) backed by `Z:\h720\seam\` `.smm`/`.sm` spill/reload. `0 B` when GEAA is OFF or between maps (`seam_mm_map_end()`).
- **`seam_gpu_wc`** (`CONTINUOUS`, `MEM_LIFE_MAP`, `LOW_DMA`, `0 -> 128 -> 2048 KiB`, 4 KiB page-elastic, `PQ_SEAM`): write-combined `< 64 MiB` NV2A buffers (`se_mlut`, `se_crb`, `s->vb`, `sem_blk[wc]`). `0 B` when GEAA is OFF (released behind `se_fence()` + clip-ring reports) or between maps.
- **`seam_build_scratch`** (`CONTINUOUS`, `MEM_LIFE_FRAME`, `HOT_NO_SPILL`, `0 -> 64 -> 2048 KiB`, 4 KiB page-elastic, `PQ_SEAM`): transient single-call bake/cache-load scratch (`se_cload`, `sem_build`, `sems_build`), immediately released at `out:` (`0 B` outside active bake).
All 16 legacy `se_kalloc` / `GS_KFREE` / `gsurf_perm_alloc` sites across `src/seam.c`, `src/seam_model.c`, `src/seam_model_cache.c`, and `src/seam_skin.c` are retired off `tools/h7/data/mem_exceptions.tsv`.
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
- D-arch-65: the model cache is a best-effort disk-backed LRU before the deadline; GEAA asks the memory manager for memory only and does not know the 64 / 128 MB distinction. [no check yet]
- D-geaa-7: target edge data in the visibility frame or at most one frame later; report provisional cache waits and evictions without failing WIP acceptance. [no check yet]

## Design

- **1080i GEAA (`#1189`):** `src/seam.c` accepts up to `1920x1088` (tiled/linear pitch `0x2800` = 10,240 B, within `gsurf_hdr` `0x4000` ceiling and `h * pitch` bounds). Adds **+0 B** release RAM (`gsurf_view` aliases the live backbuffer; `se_budget` stays geometry-bounded), zero stencil, and `gown_chk=2` / `gpu-shadow` clean.

BSP edge records store face planes; model tables use rigid node or skinned bind-space information (`seam.c`, `struct sem_edge`, `seam_skin.c`). CPU selection emits lines into the clip ring; hybrid selection uses resident edge VBs (`seam_hyb.c`, `seam_tab.h`). Disjoint screen boxes may reorder to group compatible programs (`sem_psched`).
Window constants (#198): `seam_frame_begin` snapshots window 0's rows and camera (`se_rows`, `se_cam`, after `vsm_hook` wrote `g_vsm_win` at window begin) and computes `se_nw` = {|row 0|^2, |row 3|^2} once there (`se_nsq`); `sem_record`'s priority key reads it instead of recomputing the two dot products per object key. `se_nw` is GEAA-owned (8 B .bss), not part of `fc_w`; the order and the one-write rule are asserted in `emu_gpu` (task 198). Snapshot point (#305): `occ_restore_win` (`occ_cull.c`; the first call of `occ_collect` in `occ_fhook`, the window hook at Halo's sky call) calls `seam_frame_begin` for EVERY rendered window, after `fc_window` and before `occ_collect`'s own gates. No asm line changed (asm is frozen, D-arch-18). It used to run from `occ_frame`, which `occ_collect` skips when Halo's BSP1 flag `0x2D2B80` is 0 (a BSP-less cinematic shot, the a10 opening in space): those frames had no snapshot and `seam_post` refused them with SM_SKNOSNAP, so the shot got no GEAA. The rules are unchanged (window 0, not the mirror pass, not a mirrored camera `0x2FC6EC`); `seam_post` needs the culler's walk (`occ_valid`) for the BSP source only: without it that source is dropped for the frame (`se_srcmask`) and the model sources still draw; SM_SKNOSNAP is left for a stale snapshot, or a frame whose only source was the BSP one. Behaviour change with the culler off (`g_occ_on` 0; `occ_collect` skips every window, `occ_valid` stays 0): that used to be SKNOSNAP on every frame, now the model sources draw (D-arch-82: the culler is off, GEAA's model sources still run). A BSP-less frame with the BSP source dropped and no model records takes SM_SKEMPTY before any GPU state setup (the leftover BSP edge count is ignored then). [check: emu_seamsnap (real `occ_fhook` -> `occ_restore_win`: BSP-less and BSP windows snapshot once, refused window kinds do not, a stale snapshot is refused; the same test fails on the pre-#305 build), emu_gpu "305" checks (`seam_post` refusals)]
The node-space camera in `sem_tclook` is per node (`sem_compose`), not `se_cam`, so its length stays per lookup.
One charged pool holds tables and VBs; cache validation checks version and checksums and rebuilds invalid entries (`SEM_PBIG`, `semh_fit`, `sem_verify`, `seam_model_cache.c`). Disk writer steps belong at load/pause, not live gameplay. Prefetch uses predicted views without evicting useful resident work (`seam_pf.c`).
Only non-first-person, non-eye-inside, small and distant low-contrast records may be shed (`sb_obj`, `SB_PROT`, `SB_ETH`, `sc_bcls`). First-person arms have their own rows and no LOD shedding (`seam_rec_fp`). Contrast is a coarse live-colour grid with optional refinement, and 255 means neutral/unknown (`sc_q`, `sc_post`).
Required architecture: precompute where possible, make data available in the visibility frame or one frame later, and choose a fallback per part rather than withhold AA. Existing age admission (`SEM_AGE`, `SEM_AGEFP`), no-table skip and the tiny-part no-draw LOD remain gaps against that contract (`sem_bcap`, `sem_draw`). The hybrid path uses the same table, so it cannot rescue a table miss (`seam_hyb_path`).

Per-element reciprocal square roots use `sse_rsqrt` (`src/helpers.h`: rsqrtss plus one Newton step, relative error <= 2^-22) instead of `1.0f / sse_sqrt(x)` (#174, D-arch-31; inline asm in a C header, D-arch-40: the assembly freeze does not cover inline-asm hot-path optimisations): `se_plane` (per triangle), `sc_reproject` (per contrast query), and the open-edge axes in `semh_emit` / `semk_build` (per edge). Per-frame setup (`sc_begin`, `sep_draws`) keeps the exact divide. `sse_rsqrt(0)` is not finite, so every site keeps its zero guard. The two hybrid guards changed from `l > 0` to `l > 1e-30f` (D-arch-41: small near-zero edges are skipped for speed; the silhouette path will take most of them over) because the estimate is not finite for a denormal: a degenerate open edge with a squared length in (0, 1e-30] now takes the else branch (zero axis scale, so a zero axis) where before it was scaled by 1/sqrt(l), a huge number (1e15 or more). Accuracy proof: `emu_rsqrt`.

The S-HYB rigid conversion (`semh_build`) decides each node's edge format (F2 48 B / F1 72 B) ONCE, in the size pass, from the node's radius enlarged to every face plane's distance (`semh_rr`, the same value the emit pass uses); a stored radius < 4 whose planes push R >= 4 was sized 48 B and written 72 B, a VB chunk overflow (#179; `emu_hybvb`, telem counts a size mismatch in `SH_CFAIL`).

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

### Planned GEAA Evolution: Temporal AA, Adaptive Tile Shedding & GPU/Skinning Offload (`#1261`, `#216`, `#1067`, `#218`)

Per owner direction (`2026-12-26`), GEAA evolves into a unified multi-path anti-aliasing subsystem fed by the `32×18` `{luma_max, contrast, velocity}` GPU Hi-Z tile pyramid (see [PERCEPTUAL_TILE_RENDERING.md](../PERCEPTUAL_TILE_RENDERING.md) for the full cross-module spec):

1. **Folded-In 2× Non-Recursive FIR Temporal AA (Still + Slow Pans):**
   - Owned directly by `geaa` (one unified user `GEAA` feature, not a separate AA toggle).
   - Uses alternating 2-frame sub-pixel jitter `(-0.25,-0.25) <-> (+0.25,+0.25)` and `0.5 * Raw(N) + 0.5 * Reproj(Raw(N-1))` via bilinear camera reprojection (`M_prev * inv(M_curr)`) reading the untouched triple-buffer `BB[(n-1)%3]` (`0 B` extra RAM, zero flip stalls, strictly 1-frame age cap -> zero cumulative drift).
   - Strict 4-condition zero-ghosting gate (slow-pan parallax band, tight `psadbw` temporal color delta, zero prev/curr dynamic object or FP weapon overlap + 1-tile guard band, zero Hi-Z depth discontinuity); any failing tile falls back cleanly to `100% Raw(N)` + edge-extrusion GEAA.
   - High-contrast static / slow-pan tiles passing the temporal gate **skip CPU silhouette selection & GPU edge extrusion completely**.
2. **Adaptive Low-Contrast & High-Velocity Shedding (`#216`):**
   - Low-contrast tiles (`contrast < T_c`) and fast-panning / high-velocity tiles (`vel > T_v`) skip both temporal AA and edge extrusion — confining edge-extrusion GEAA strictly to dynamic/moving/disoccluded high-contrast edges.
3. **GPU Preempt-Queue Offload, Distant Silhouette-Only & Unified Skinning (`#1067`, `#218`):**
   - Offload GEAA edge/silhouette work onto the NV2A GPU preemption queue (`gpu_preempt`, mirroring `occ_hyb.c`) to relieve CPU hot loops (`sem_record`, `sems_draw`, `sem_select`).
   - Drop internal crease edges on distant characters (silhouette-only tier; keep full silhouette + creases on near characters).
   - Consume `#218` unified pre-skinning / shared node-matrix output in `seam_skin.c` (shared with `render_model`, `interp`, `culler`, and `shadows`) to eliminate redundant CPU vertex skinning.

## Open questions

The current code still has table-miss and LOD coverage gaps; cache wait/eviction thresholds remain informational (`geaa_accept_thresholds.json`, archived in #634 S9 with the acceptance job).
First-person arms exceeding the hybrid node limit, hardware-tuned silhouette cutoffs, GPU pre-skin and a contrast mip-chain design are unresolved (`semh_build`, `seam_skin.c`, `seam_ctr.c`).
Full cache-miss/near-crease replacement by wireframe and edge-flag capability remain unproven (`seam_src`).
Planned `#1261`/`#216` unified GEAA + conservative 2× FIR Temporal AA (still + slow-pan temporal path skipping edge extrusion on static/slow-pan tiles; edge-extrusion path reserved for dynamic/moving/disoccluded high-contrast edges): see [PERCEPTUAL_TILE_RENDERING.md](../PERCEPTUAL_TILE_RENDERING.md).

## #315 hot-loop profile (D-proc-108), geaa

Source: #315, `hl315_job.py` (old console path, archived in #634 S9) on hardware (telem build t315, hw_profile stock slow disk, frame-rate target 60, slow-down model OFF so PMC0 / PMC1 carry the rotating event pairs; native clock, the stock-CPU estimate is x 1.91). One recording per scene, 1383 / 505 frames, the pair rotating every frame (~126 / ~46 frames per pair). Every row is an exclusive region (children paused the parent); a 1-in-8 gated leaf is scaled by calls / measured calls and its time taken out of its parent. Verdict thresholds: docs/modules/tooling.md (#315). File:line = the region's first scope site.

**Read these numbers with three caveats (all measured, none fixed in this ticket):**
1. The regions in this run still CONTAIN the telem dev ledger (`dev_begin` / `dev_end` / `fr_lock`, DEV_SCOPE / DEV_WORK sites inside the GEAA and culler code): the sampler puts 25 % (b30) and 10.6 % (battle1) of all samples in those four functions. So the ms below are telem-build times, higher than release; the counters (CPI, misses) include that ledger code. The follow-up build opens the ledger as its own region (HL_DEV, emulator-tested) but could not be run: see the boot-loop note in docs/modules/tooling.md.
2. Timer overhead (corrected formula, measured scope pairs only; the first printout counted the 1-in-8 leaves 8x): one empty scope pair costs 529 / 556 cycles wall (253 visible inside the regions, the rest is bookkeeping that is in no region) at a 1400 cycles/us TSC. Measured pairs per frame: 4598 (b30) and 5167 (battle1). Wall overhead 1.74 / 2.06 ms per frame = 11.2 % / 16.5 % of the culler + GEAA time (3.9 % / 1.7 % of the frame); what the regions themselves contain of it is about 0.83 / 0.93 ms per frame (5 - 8 %).
3. Sampling vs timers: culler + GEAA timers 344 ms/s vs samples 177 ms/s on b30 (x1.95) and 103 vs 60 on battle1 (x1.72): the 15 % rule is NOT met. The gap is the ledger and the scope bookkeeping that sit inside the regions, not an error in either clock.
Event self test (console, per pair): DCU_LINES_IN counts 16440 lines for 16384 line reads (exact); L2_LINES_IN counts only 3153 - 3721 of the same 16384 (a sequential sweep fills about one L2 line in 4.4 per 32 B line read), so the L2 columns understate streams; FLOPS 1000, EMON_KNI 1000, MMX_INSTR_RET 2000 for 1000 rounds (exact); BR_INST_RETIRED 500 (the loop is unrolled 2x); MISALIGN_MEM_REF 0 for a load that crosses an 8 B boundary inside a line (the workload was changed to cross a 32 B line; not re-run).

Verdicts in plain words:
- GEAA is spread thin: no region over 1.1 ms (b30) / 1.3 ms (battle1). Recording a model part (sem_record, 1.1 / 0.8 ms) is the biggest on b30: L1 28 per 1k, 22 branch mispredicts per 1k (the most branchy region measured): a hash / table lookup per record, memory + branch.
- The skinned path (sems_draw setup 0.8 / 1.3 ms, sems_exact 0.46 / 0.65 ms with 1241 / 1637 calls, sems_projx 0.40 / 0.64 ms with 1221 / 1960 calls) runs at CPI 1.4 - 2.3 with 3 - 5 L1 misses per 1k and 18 - 21 % FP + SSE: execution bound (latency chains of the projection and the exact test), not memory bound. The rigid select (sem_select 0.40 / 0.96 ms) is 52 - 62 % bus wait with L1 5 - 7 and L2 2.5 - 4 per 1k: the one GEAA region whose memory share is real.
- The hybrid paths (semh_node 0.29 / 0.17 ms, semk_draw 0.40 / 0.24 ms) are small; the face pass sem_fpass is 0.03 - 0.07 ms in this run (the sem_fd loops of seam_hyb.c are build-time code, not per frame).
- The line-list draw (se_lines + se_cdraw, 0.30 / 0.91 ms) has the worst CPI (2.6) and almost no SIMD or misses: it is the GPU push-buffer writing (uncached / write-combined stores).

**b30_battle** (telem build, ledger included): 1383 frames over 62 s; geaa regions 4.67 ms/frame in this table (of 15.46 ms/frame culler + GEAA; the frame is 45 ms).

| region | file:line | ms/frame | share | CPI | L1D miss /1k | L2 /1k | bus wait % | br miss /1k | FP+SSE % of instr | MMX % | verdict |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| HL_G_REC | src/seam_model.c:1618 | 1.079 | 23.1% | 2.41 | 27.9 | 3.29 | 19 | 22.1 | 6 | 0 | other |
| HL_G_SDRAW | src/seam_skin.c:443 | 0.803 | 17.2% | 1.41 | 4.7 | 1.76 | 39 | 8.3 | 13 | 0 | other |
| HL_G_SEXACT | src/seam_skin.c:332 | 0.457 | 9.8% | 1.84 | 3.3 | 0.75 | 18 | 5.3 | 18 | 0 | other |
| HL_G_SPROJ | src/seam_skin.c:263 | 0.403 | 8.6% | 2.30 | 2.7 | 0.93 | 15 | 8.7 | 21 | 0 | other |
| HL_G_RSEL | src/seam_model.c:2030 | 0.403 | 8.6% | 2.08 | 6.6 | 4.01 | 62 | 10.2 | 19 | 0 | other |
| HL_G_KDRAW | src/seam_hyb.c:433 | 0.396 | 8.5% | 2.24 | 7.0 | 1.67 | 41 | 8.2 | 15 | 0 | other |
| HL_G_RLINES | src/seam.c:1046 | 0.303 | 6.5% | 2.67 | 6.3 | 2.31 | 8 | 5.8 | 2 | 1 | other |
| HL_G_DRAW | src/seam_model.c:2352 | 0.289 | 6.2% | 2.60 | 15.2 | 4.32 | 44 | 12.4 | 14 | 0 | other |
| HL_G_HNODE | src/seam_hyb.c:302 | 0.286 | 6.1% | 2.24 | 4.5 | 0.88 | 18 | 6.6 | 6 | 0 | other |
| HL_G_PF | src/seam_pf.c:158 | 0.065 | 1.4% | 3.68 | 19.6 | 14.77 | 158 | 6.8 | 9 | 0 | memory |
| HL_G_PSCHED | src/seam_model.c:2319 | 0.064 | 1.4% | 2.75 | 14.8 | 5.50 | 202 | 22.5 | 24 | 0 | memory |
| HL_G_COMPOSE | src/seam_model.c:2130 | 0.058 | 1.3% | 2.40 | 10.8 | 3.03 | 49 | 9.7 | 69 | 0 | math |
| HL_G_FPASS | src/seam_model.c:447 | 0.030 | 0.6% | 1.46 | 9.0 | 16.70 | 268 | 2.9 | 49 | 0 | math |

Rows shown cover 4.64 of 4.67 ms/frame (99 %) of the geaa regions.

**battle1** (telem build, ledger included): 505 frames over 61 s; geaa regions 6.24 ms/frame in this table (of 12.45 ms/frame culler + GEAA; the frame is 121 ms).

| region | file:line | ms/frame | share | CPI | L1D miss /1k | L2 /1k | bus wait % | br miss /1k | FP+SSE % of instr | MMX % | verdict |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| HL_G_SDRAW | src/seam_skin.c:443 | 1.306 | 20.9% | 1.39 | 5.4 | 2.06 | 50 | 8.8 | 15 | 0 | other |
| HL_G_RSEL | src/seam_model.c:2030 | 0.961 | 15.4% | 1.73 | 4.9 | 2.52 | 52 | 11.0 | 19 | 0 | other |
| HL_G_RLINES | src/seam.c:1046 | 0.909 | 14.6% | 2.61 | 3.7 | 1.70 | 3 | 4.5 | 2 | 0 | other |
| HL_G_REC | src/seam_model.c:1618 | 0.757 | 12.1% | 2.54 | 27.4 | 3.95 | 28 | 23.2 | 8 | 0 | other |
| HL_G_SEXACT | src/seam_skin.c:332 | 0.650 | 10.4% | 1.89 | 3.6 | 0.95 | 21 | 5.6 | 18 | 0 | other |
| HL_G_SPROJ | src/seam_skin.c:263 | 0.638 | 10.2% | 2.32 | 3.3 | 0.82 | 20 | 8.2 | 20 | 0 | other |
| HL_G_DRAW | src/seam_model.c:2352 | 0.269 | 4.3% | 3.11 | 20.9 | 5.52 | 50 | 16.7 | 11 | 0 | other |
| HL_G_KDRAW | src/seam_hyb.c:433 | 0.242 | 3.9% | 2.31 | 7.7 | 1.94 | 53 | 7.5 | 15 | 0 | other |
| HL_G_HNODE | src/seam_hyb.c:302 | 0.173 | 2.8% | 2.24 | 4.9 | 0.82 | 16 | 7.0 | 6 | 0 | other |
| HL_G_PF | src/seam_pf.c:158 | 0.079 | 1.3% | 4.00 | 20.9 | 17.18 | 152 | 9.9 | 10 | 0 | memory |
| HL_G_FPASS | src/seam_model.c:447 | 0.074 | 1.2% | 1.35 | 15.6 | 15.04 | 316 | 1.5 | 52 | 0 | math |
| HL_G_LPACK | src/seam_model.c:1834 | 0.050 | 0.8% | 1.22 | 7.2 | 0.75 | 0 | 23.7 | 0 | 0 | branch |
| HL_G_PSCHED | src/seam_model.c:2319 | 0.038 | 0.6% | 3.44 | 21.3 | 10.40 | 258 | 30.1 | 24 | 0 | memory |
| HL_G_COMPOSE | src/seam_model.c:2130 | 0.034 | 0.5% | 2.76 | 18.4 | 4.01 | 37 | 16.4 | 70 | 0 | memory |
| HL_G_BUILD | src/seam_hyb.c:168 | 0.031 | 0.5% | 2.19 | - | 3.88 | - | - | 9 | 0 | memory |

Rows shown cover 6.21 of 6.24 ms/frame (100 %) of the geaa regions.

Hot loops by samples (b30; share of ALL samples, the dev ledger and the timers excluded from this list): raster() occ_raster.c:114-145 0.68 %, vproj_miss occ_draw.c:28-43 0.70 %, occ_decal occ_scenery.c:410-435 0.51 %, sems_select seam_skin.c:396-437 0.51 %; the sampler's top lines are the dev ledger (helpers.h dev_end 10.5 %, dev_begin 8.8 %, fr_lock 3.6 %, fr_unlock 2.5 %) and the timers themselves (hl_rdpmc 2.3 %, hl_tsc 0.7 %, hl_push / hl_pop 1.1 %).

Follow-up candidates (no fixes in #315; the owner's D-proc-108 lifts only when the owner reads this):
1. Measure the telem ledger out: HL_DEV is built (src/helpers.h dev_begin / dev_end) and emulator-tested but not run on hardware; every number above includes the ledger. Cheapest: one run of the same job on a build that boots (see the boot-loop note in docs/modules/tooling.md), then re-check the 15 % rule.
2. Culler raster(): per-triangle setup is 33 % FP; the 1.4 - 2.1 ms is 1 ms of setup, 1 ms of spans: skip triangles earlier (back-face / zero-area before the clip test), and count how many of the ~3500 triangles per frame are tiny.
3. tri_hidden0 / vproj_miss: the vertex projection memo misses (vproj_miss shows in the sampler); a per-range projection cache would remove the 3 projections per triangle.
4. tri_exact row loop (0.9 ms, CPI 1.7, scalar float): SSE1 packed edge evaluation (3 edges in one xmm, one movmskps per row) is the MMX / SSE candidate with the largest FP share to remove.
5. sem_record (1.1 ms): branchy table lookup; a flat open-addressed key would cut the 22 mispredicts per 1k.
6. Skinned exact + projection (1.1 - 1.3 ms combined): batch four vertices per SSE op (sems_projx is per vertex).
7. CV_OUT / decal / occ_part / scenery record (~1.8 ms, memory bound by rule): prefetch the next record (P3 has no hardware prefetch) before the hash probe.

## Detail counters (#779, D-arch-259)
In a normal dev or playtest build GEAA counts exactly what release counts (`SE_COUNT = se_vis`: plain increments while an overlay is up, no dev ledger scope, `dev_clock` = `rdtsc32`). The per-record detail (`SEM_T`, `SEH` spike explainer, `SB_T` / `SB_BT` budget stats, `SC_T` contrast stats, the skip log `seam_slog`, the prefetch run counters, the per-kind record counters) is compiled in only with `h7 build --flavour dev --det-ctr` (docs/modules/profiling.md, Detail counters). Runtime tools that stay, each a load and a branch while off: SDB debug colours (`SE_DBG`), PMC reads (`seam_pmc`), the probe / sweep / compare / dump pokes, `ea_skin`.

- **Emergency-out pause hysteresis (#1485, #1380):** `seam_frame_begin` sheds GEAA to the 0 B floor and sets `se_mm_paused` on a client-vetoed extent shrink (`pr&2`), on a second thrash event, or when GEAA CPU exceeds half the frame CPU. A thrash event is a forced extent shrink OR a `sem_trim()` that actually freed table bytes while `pr == 0` (`SEM_PBIG` to `SEM_PSMALL` pool-cap drops). `se_thrash_fr` leaks down by 1 per `SE_LEAK_WIN` (16) clean frames rather than resetting, so alternating-frame shrinks accumulate. GEAA resumes only after `SE_CALM_FR` (120, ~2 s) consecutive pressure-free frames.

