# culler

## Purpose

Decide which game geometry cannot contribute visible pixels (`occ_cull`, `occ_objects`).
Build a conservative small depth image from opaque geometry (`occ_raster.c`).
Feed visibility information to later draws and edge AA (`occ_publish`, `sem_vis`).

## Owns

All elastic culler caches (`occ_rbc`, `occ_rbc_aux`, `occ_sctri`, `occ_pcache`, `dch_t`, `occ_pbj`, `occ_hiz_pyr`, `occ_rng`, `occ_v2_cache`) bind via `#1360` / `#1380` `mem_bind_client()` + `oxos_mm_v2` `mem_need()` with centralized `mem_frame_tick()` decay (only GPU-DMA `occ_pbj` is tagged `MEM_FLAG_FENCE_DEFER`; CPU-only `occ_hiz_pyr`, `occ_rng`, and `occ_v2_cache` are synchronously relocatable/reclaimable); transient per-frame `occ_fxs` uses `MEM_LIFE_FRAME` `ARENA`; `dch_t` uses `#1342` LIFO decal-stacking culling.

The `occ*` visibility files, `cv0.c` and the two assembly glue files are listed in the module map.
`OW=256`, `OH=144`, `zbuf` and camera/object globals are declared in `src/occ.c`.
Camera position/forward/up are at 0x2FC6C8/0x2FC6D4/0x2FC6E0; object table is at [0x2FC6AC] (`CAM_POS`, `OBJ_TAB`).
Opaque BSP draw call 0x78654 redirects the stock 0x7A2F0 draw; caster culling owns 0x5A98E (`occ_draw` glue, `shd_pre`, patch table).

Files: `src/asm/45_occ_glue.asm`, `src/asm/52_cbsp.asm`, `src/dev/cv0.c`, `src/occ.c`, `src/occ_cull.c`, `src/occ_draw.c`, `src/occ_hiz_v2.h`, `src/occ_hiz_v2.c`, `src/occ_hyb.c`, `src/occ_level.c`, `src/occ_objects.c`, `src/occ_raster.c`, `src/occ_scenery.c`, `src/occ_tests.c`.

## Does NOT own

Shadow receiver scissoring belongs to shadows; AA edge selection belongs to GEAA.
The governor does not own the player's culler enable choice (`GL_OCC` is reserved/inert in `src/gov.c`).

## Entry points and who calls them

`occ_fhook` is called by `gm_wb` before sky work; the assembly wrapper calls C `occ_frame`.
`occ_draw` sees BSP geometry; `occ_objects` checks object bounds; `occ_cull` and `o3_sub` wrap later draws (`src/asm/45_occ_glue.asm`).
The collision BSP recursion enters `cbsp_node` through the 0x88B91 patch (`src/asm/52_cbsp.asm`, patch table).
occ.c includes dev/camo.c (TELEM; #51)
`occ_on_tick` (occ_cull.c, called once per Present by `popts_hotkey`) owns `g_occ_on`: map type 2 (main menu) writes 0 every tick (D-arch-156), GEAA selected writes 2, else the OCCLUSION CULLING setting is applied when it changes or when the menu or GEAA was just left.

## Budgets

Release map-linked C symbol bytes: 128,731 B across 189 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Depth image: 256 × 144 × 2 = 73,728 B (`OW`, `OH`, `zbuf`). Per-frame GPU work: not documented for the production CPU path; dev paths are not a measured release budget.

## Rules

- Keep uncertain visibility conservative and restore stock indices before their next consumer. [no check yet]
- D-arch-144 (owner 12-07, #434; also fixes #28, the black pixel static was sub-pixel decals): cull decals at 4 px or less of projected screen size, an always-on optimization (knobs class `opt`, D-arch-138). Quote: "we should cull decals when they reach 4 pixels or less in screen size as an optimization, this can be always on but may work better going through the culler? Or is there a cheaper way to have the projected screen size to easily set this?"
- D-arch-145 (owner 12-07, #434, Q1): the 4 px threshold is in output pixels, not render pixels: `tpp = pv.th / out_h` per window, scaled by the window's share of the output height in split screen, and not by the dynamic-resolution render height. Quote: "yes final output".
- D-arch-148 (owner 12-07, #434, Q4): the decal LOD steps (`dec_lod_k`) are redefined in output pixels through the same `tpp`. Quote: "yes".
- D-arch-149 (owner 12-07, #434, Q5): the 4 px cut has hysteresis: a decal is cut at 4 px or less and comes back only above a higher threshold (about 5 px, the author proposes the value). The state is one bit in the decal's `dch` entry, no extra pass; a `dch` miss defaults to "shown". Hardware check: a slow pan over the #28 hill shows no popping. Quote: "yes some buffer is a good idea to prevent popping on camera pans".
- D-arch-156 (owner 12-07, #471): occlusion culling is skipped on the main menu, the one allowed menu-only exception (a single model against a skybox); the menu takes the full stock clear and sky. See [ui](ui.md) for the map-type setup.
- D-arch-157 (owner 12-07, #473): the colour clear and the sky use one mechanism, screen tiles tested against the culler's CPU depth buffer (`occ_sky_rects` or its successor); clear and sky are drawn only in tiles the culler says are not occluded. Quote: "the color clear skip was an older optimization and should just be scrubbed or migrated entirely to the culling system, currently the skybox and clear should be done in screen tiles checked against the occlusion culler, so that we save clear and skybox drawing work where they are occluded." The old A3 colour-clear skip and its special cases go, as does the A4 GPU visibility-query grid unless a measurement shows it still saves work the culler cannot (that case returns to the owner with numbers). With no culler buffer for the window (main menu, cinematics, hybrid fallback) both are full stock draws.
- Sky/clear tiles once per window (#503, S1 of #473): `occ_sky_tiles` (src/occ_tests.c) runs `occ_sky_rects` on its first call per window and viewport (key `occ_win_id` + the 6 viewport words at device +0xB00) and returns the cached rects; `gown_clrfix` reads the clear list through `occ_clear_tiles` (#516). The sky draw hook (46_sky.asm, under occ_xsave) calls `occ_sky_get`: the cached tiles, or computed through `occ_sky_tiles` when `clr_fix` has not run in this window (a video window, where render_window skips the sky call), so clear and sky together compute once per window.
- D-arch-167 (owner 12-07, #473, #516): real tiles for both the sky and the clear. Quote: "probably better to use actual tiles for tighter culling". `occ_sky_rects` reads the hi-Z tiles (`occ_hiz_build`, 8x8 texels, 32 x 18; a tile has an open texel exactly when its minimum q is 0) instead of scanning the 72 KB buffer, and rebuilds them when a raster made them stale (`hiz_ok` 0). Clear: the exact open-tile runs per tile row, merged downward while the row repeats, at most 16 rects (more: the sky's rects); `gown_clrfix` reads them through `occ_clear_tiles` and issues one Clear after `gown_clamp_rects`. Sky: inclusive scissor rects, at most 8 (D3DSCISSORS_MAX): up to 8 exact, 9-12 the pair merge that adds the least area, more than 12 one span per tile row and then the least-area merge of neighbours. Kept: -1 above 90 % of the tiles open, on no buffer or the GPU depth (`hyb_used`); 0 when nothing is open (no clear, no sky); one texel of dilation and 2 px of pad in the texel-to-pixel conversion; the window cache now holds both lists. Statics `clr_n`, `clr_keep` (not `struct occ_stats` fields: asm reads it at fixed offsets). The run building is scalar bit work (576 tiles); exclusive scissor mode and several sky draws were rejected (frozen asm operand and split-screen clip; the stock draw repeats and blended layers would double-blend). Proof: the #503 block of tests/emu_res.py (5 seeded patterns).

## Design

Depth keys are reciprocal distance: larger is nearer; rasterization biases occluders away and tests use a conservative near bound (`QK`, `occ_raster.c`, `occ_cull.c`).
Alpha-tested geometry cannot safely fill holes as opaque occluders (`occ_draw`). Visibility is per window, so restoration and publishing must follow the window hooks (`occ_restore`, `occ_publish`).
The software path, scenery proxies and later-pass tests are distinct stages (`occ_scenery.c`, `occ_level.c`, `occ_objects.c`). The hybrid GPU depth path (`src/occ_hyb.c`) runs in all flavours (`hyb_on=2` governor-locked GPU path via `LR_OPATH`, `HEAD` WC-body JUMP default with `HF_SLOT` TELEM-only opt-in, lazy L1 `mem_acquire` contracts `occ_hyb_depth`/`occ_hyb_push`, conservative sky scissor active on `hyb_used` frames with `TELEM` escape `hyb_sky_off`); #1206 Slice B draws the active cached scenery occluders (`sc[]`, drawn last frame, nearest first, `SC_BUDGET`) in the same pass: their float3 vertices are copied into the tail of the `occ_hyb_push` WC buffer (commands grow up, vertices grow down, one all-or-nothing fit check, `hp.scn_ok`), drawn with `SET_CULL_FACE` (NV097 `0x039C`) = FRONT because scenery front faces have screen area < 0 (opposite of BSP `front` = +1); `hyb_scn_used` makes `occ_scen_raster` build only the hi-Z (`TELEM` escape `hyb_scn_off`, counters `H_SCN_*`); `cv0_on` gates dev measurement support (`cv0.c`).
The per-part bound cache (`part_info`, `occ_objects.c`) takes its radius with one `sse_sqrt` (D-arch-31, #170; always on, no toggle): it replaced a 30-step Newton loop (about 30 `divss` per cache fill). The caller `occ_part` runs inside the xmm save of `45_occ_glue.asm`. The stored radius is `sqrt(r2) * 1.001 + 0.001`; the old loop was within 1 ulp of the root, so the stored radius differs by at most 2 ulp, except a one-vertex part (r2 = 0) where the old loop left a 2^-30 residue. `emu_occsqrt` proves it through the real compiled function (`--base` also compares the old build's cache entries and `occ_st` counters).
The per-node bound radius in `occ_part` is `occ_node_r` (`helpers.h`): one `sqrtss` times a 1.0000005 round-up (never below the exact root, so no false cull), `d < 1e-6` gives 0; it replaced a 24-step Newton divide loop per used node (#292, #218 S1; result: docs/measure/292_result.md; host test: the retired test_occ_sqrt (#379)).
Culler work may move between CPU and GPU, but arbitrary visibility suppression is not a governor lever (`GL_OCC`, `gov_occ_path`).

## Open questions

- Planned `#1261` GPU Hi-Z color/luma/velocity pyramid, tile-aware perceptual VRS, anchor-frame `Z = 0.0` Early-Z reprojection, and 2× non-recursive FIR TAA architecture: see [PERCEPTUAL_TILE_RENDERING.md](../PERCEPTUAL_TILE_RENDERING.md).

CPU/GPU hybrid promotion criteria and proven GPU-readback lifetime: not documented as accepted production behavior.
Per-scene conservative-cull hardware coverage remains a verification obligation (on the console; the emulator suites are archived).py`, `emu_hyb`).

## #315 hot-loop profile (D-proc-108), culler

Source: #315, `hl315_job.py` (old console path, archived in #634 S9) on hardware (telem build t315, hw_profile stock slow disk, frame-rate target 60, slow-down model OFF so PMC0 / PMC1 carry the rotating event pairs; native clock, the stock-CPU estimate is x 1.91). One recording per scene, 1383 / 505 frames, the pair rotating every frame (~126 / ~46 frames per pair). Every row is an exclusive region (children paused the parent); a 1-in-8 gated leaf is scaled by calls / measured calls and its time taken out of its parent. Verdict thresholds: docs/modules/tooling.md (#315). File:line = the region's first scope site.

**Read these numbers with three caveats (all measured, none fixed in this ticket):**
1. The regions in this run still CONTAIN the telem dev ledger (`dev_begin` / `dev_end` / `fr_lock`, DEV_SCOPE / DEV_WORK sites inside the GEAA and culler code): the sampler puts 25 % (b30) and 10.6 % (battle1) of all samples in those four functions. So the ms below are telem-build times, higher than release; the counters (CPI, misses) include that ledger code. The follow-up build opens the ledger as its own region (HL_DEV, emulator-tested) but could not be run: see the boot-loop note in docs/modules/tooling.md.
2. Timer overhead (corrected formula, measured scope pairs only; the first printout counted the 1-in-8 leaves 8x): one empty scope pair costs 529 / 556 cycles wall (253 visible inside the regions, the rest is bookkeeping that is in no region) at a 1400 cycles/us TSC. Measured pairs per frame: 4598 (b30) and 5167 (battle1). Wall overhead 1.74 / 2.06 ms per frame = 11.2 % / 16.5 % of the culler + GEAA time (3.9 % / 1.7 % of the frame); what the regions themselves contain of it is about 0.83 / 0.93 ms per frame (5 - 8 %).
3. Sampling vs timers: culler + GEAA timers 344 ms/s vs samples 177 ms/s on b30 (x1.95) and 103 vs 60 on battle1 (x1.72): the 15 % rule is NOT met. The gap is the ledger and the scope bookkeeping that sit inside the regions, not an error in either clock.
Event self test (console, per pair): DCU_LINES_IN counts 16440 lines for 16384 line reads (exact); L2_LINES_IN counts only 3153 - 3721 of the same 16384 (a sequential sweep fills about one L2 line in 4.4 per 32 B line read), so the L2 columns understate streams; FLOPS 1000, EMON_KNI 1000, MMX_INSTR_RET 2000 for 1000 rounds (exact); BR_INST_RETIRED 500 (the loop is unrolled 2x); MISALIGN_MEM_REF 0 for a load that crosses an 8 B boundary inside a line (the workload was changed to cross a 32 B line; not re-run).

Verdicts in plain words (b30, the CPU-bound scene, 45 ms frame, culler regions 10.8 ms of it in this telem build):
- The big culler costs are NOT memory bound. raster() (2.1 ms, MMX span loop + float setup), the BSP occluder draw (1.9 ms), the early cull (1.5 ms), the tri_hidden0 projection + tile test (1.3 ms) and the tri_exact row loop (0.9 ms) all run at CPI 1.6 - 2.2 with 0.7 - 4.3 L1D misses per 1k instructions, 0 - 24 % bus wait and 4 - 8 branch mispredicts per 1k instructions (~5 - 8 % of their cycles): the P6 core is waiting on dependency chains and issue width, not on RAM. The sampler agrees (the hot lines are in raster(), vproj_miss and the tri_exact row loop, no single load stalls).
- Memory bound by the rule: CV_OUT (GEAA's per-window snapshot, 140 % bus wait, L1 11.9 / L2 6.7 per 1k), the decal tests (67 % bus, L1 10 / L2 5.8 per 1k), occ_part (L1 33 / L2 4.4 per 1k) and the scenery record (L1 52 per 1k): together ~1.8 ms on b30, scattered table lookups (hash probes, per-object records).
- Branch: occ_obj (21 mispredicts per 1k instructions, ~28 % of its cycles).
- SIMD: raster() has 33 % FP + SSE and 5 % MMX instructions (the MMX span4 loop is 12 % on battle1); the tri_exact setup is 58 % FP; tri_hidden0 and the tri_exact row loop are scalar float (13 - 16 %): the edge equations and row solve are one scalar op per edge, the packed form (3 edges in one xmm, SSE1) is untried.

**b30_battle** (telem build, ledger included): 1383 frames over 62 s; culler regions 10.78 ms/frame in this table (of 15.46 ms/frame culler + GEAA; the frame is 45 ms).

| region | file:line | ms/frame | share | CPI | L1D miss /1k | L2 /1k | bus wait % | br miss /1k | FP+SSE % of instr | MMX % | verdict |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| raster() per triangle (1 in 8 measured) | src/occ_raster.c:119 | 2.087 | 19.4% | 1.56 | 2.3 | 0.13 | 2 | 8.5 | 33 | 5 | math |
| BSP occluder draw (occ_draw) | src/occ_draw.c:98 | 1.915 | 17.8% | 1.72 | 4.3 | 1.42 | 24 | 4.6 | 21 | 3 | other |
| early cull (cull_early_impl) | src/occ_level.c:431 | 1.475 | 13.7% | 1.67 | 4.1 | 1.46 | 14 | 4.8 | 15 | 0 | other |
| tri_hidden0: 3 projections, bbox, hi-Z tile test (1 in 8) | src/occ_cull.c:168 | 1.299 | 12.0% | 2.17 | 3.0 | 1.41 | 3 | 4.3 | 13 | 0 | other |
| tri_exact row loop (1 in 8) | src/occ_cull.c:114 | 0.949 | 8.8% | 1.73 | 0.7 | 0.20 | 1 | 7.1 | 16 | 0 | other |
| GEAA window snapshot / recording hooks (seam.c, seam_model.c CV_OUT scopes) | src/seam.c:2126 | 0.860 | 8.0% | 1.66 | 11.9 | 6.74 | 140 | 11.0 | 16 | 0 | memory |
| decal tests (occ_decal) | src/occ_scenery.c:420 | 0.639 | 5.9% | 2.19 | 10.1 | 5.76 | 67 | 11.0 | 31 | 3 | memory |
| tri_exact setup (1 in 8) | src/occ_cull.c:90 | 0.279 | 2.6% | 1.80 | 0.2 | 0.47 | 1 | 14.5 | 58 | 0 | math |
| occ_obj | src/occ_objects.c:109 | 0.238 | 2.2% | 1.65 | 20.3 | 2.62 | 36 | 21.5 | 13 | 0 | branch |
| occ_part | src/occ_objects.c:248 | 0.213 | 2.0% | 2.41 | 32.8 | 4.38 | 69 | 20.7 | 36 | 3 | memory |
| scenery rasterize | src/occ_scenery.c:261 | 0.200 | 1.9% | 1.48 | 6.8 | 1.89 | 58 | 4.0 | 45 | 0 | math |
| occ_frame | src/occ.c:213 | 0.115 | 1.1% | 2.13 | 25.1 | 25.39 | 7 | 2.2 | 1 | 0 | other |
| sky rects | src/occ_tests.c:289 | 0.109 | 1.0% | 0.82 | 22.1 | 0.89 | 54 | 5.7 | 0 | 23 | other |
| occ_bsp_range walk | src/occ_cull.c:29 | 0.100 | 0.9% | 1.99 | 23.8 | 3.30 | 122 | 2.5 | 0 | 0 | memory |
| scenery record | src/occ_scenery.c:106 | 0.074 | 0.7% | 2.03 | 51.7 | 2.23 | 37 | 10.9 | 4 | 0 | memory |
| particles | src/occ_scenery.c:532 | 0.055 | 0.5% | 1.33 | 1.9 | 1.85 | 6 | 4.0 | 32 | 7 | math |
| hi-Z build | src/occ_raster.c:240 | 0.049 | 0.5% | 1.08 | 31.6 | 3.23 | 71 | 8.4 | 0 | 51 | memory |
| occ_restore | src/occ_cull.c:52 | 0.044 | 0.4% | 4.77 | 63.0 | 20.67 | 283 | 1.0 | 0 | 0 | other |
| occ_sub | src/occ_level.c:436 | 0.032 | 0.3% | 4.42 | 26.0 | 5.54 | 30 | 17.6 | 0 | 0 | other |

Rows shown cover 10.73 of 10.78 ms/frame (100 %) of the culler regions.

**battle1** (telem build, ledger included): 505 frames over 61 s; culler regions 6.21 ms/frame in this table (of 12.45 ms/frame culler + GEAA; the frame is 121 ms).

| region | file:line | ms/frame | share | CPI | L1D miss /1k | L2 /1k | bus wait % | br miss /1k | FP+SSE % of instr | MMX % | verdict |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| raster() per triangle (1 in 8 measured) | src/occ_raster.c:119 | 1.412 | 22.7% | 1.42 | 5.2 | 0.44 | 2 | 8.6 | 32 | 12 | math |
| decal tests (occ_decal) | src/occ_scenery.c:420 | 0.986 | 15.9% | 3.18 | 11.7 | 6.19 | 64 | 12.0 | 32 | 0 | memory |
| BSP occluder draw (occ_draw) | src/occ_draw.c:98 | 0.743 | 12.0% | 1.56 | 5.4 | 1.15 | 20 | 6.0 | 24 | 8 | math |
| tri_hidden0: 3 projections, bbox, hi-Z tile test (1 in 8) | src/occ_cull.c:168 | 0.640 | 10.3% | 2.26 | 3.8 | 1.98 | 8 | 4.6 | 13 | 0 | other |
| GEAA window snapshot / recording hooks (seam.c, seam_model.c CV_OUT scopes) | src/seam.c:2126 | 0.576 | 9.3% | 2.19 | 13.2 | 9.62 | 120 | 11.1 | 14 | 0 | memory |
| early cull (cull_early_impl) | src/occ_level.c:431 | 0.531 | 8.6% | 1.75 | 5.7 | 2.22 | 17 | 4.5 | 14 | 0 | other |
| tri_exact row loop (1 in 8) | src/occ_cull.c:114 | 0.233 | 3.7% | 1.80 | 1.2 | 0.15 | 3 | 6.6 | 20 | 0 | other |
| particles | src/occ_scenery.c:532 | 0.164 | 2.6% | 1.47 | 1.3 | 2.23 | 10 | 4.5 | 41 | 1 | math |
| occ_frame | src/occ.c:213 | 0.148 | 2.4% | 2.16 | 24.8 | 25.22 | 5 | 1.7 | 0 | 0 | other |
| occ_part | src/occ_objects.c:248 | 0.137 | 2.2% | 2.47 | 31.5 | 5.17 | 86 | 18.9 | 40 | 1 | memory |
| occ_obj | src/occ_objects.c:109 | 0.133 | 2.1% | 1.75 | 19.9 | 3.58 | 48 | 20.1 | 7 | 0 | memory |
| tri_exact setup (1 in 8) | src/occ_cull.c:90 | 0.081 | 1.3% | 1.87 | 0.3 | 0.84 | 8 | 15.2 | 57 | 0 | math |
| occ_bsp_range walk | src/occ_cull.c:29 | 0.076 | 1.2% | 2.32 | 21.5 | 4.85 | 121 | 3.4 | 0 | 0 | memory |
| sky rects | src/occ_tests.c:289 | 0.058 | 0.9% | 0.74 | 22.8 | 0.58 | 68 | 4.1 | 0 | 26 | math |
| scenery rasterize | src/occ_scenery.c:261 | 0.056 | 0.9% | 1.39 | 3.8 | 0.72 | 41 | 5.6 | 40 | 3 | math |
| occ_sub | src/occ_level.c:436 | 0.056 | 0.9% | 4.40 | 22.0 | 4.48 | 26 | 17.9 | 0 | 0 | other |
| hi-Z build | src/occ_raster.c:240 | 0.043 | 0.7% | 0.79 | 31.8 | 1.30 | 16 | 8.1 | 0 | 52 | branch |
| scenery record | src/occ_scenery.c:106 | 0.042 | 0.7% | 2.63 | 66.1 | 2.91 | 48 | 14.1 | 11 | 0 | memory |
| occ_fx | src/occ_objects.c:153 | 0.032 | 0.5% | 2.16 | 15.4 | 4.35 | 16 | 11.7 | 33 | 0 | math |

Rows shown cover 6.15 of 6.21 ms/frame (99 %) of the culler regions.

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
The counters `ocs[]` (vproj hits and misses, tri_hidden calls, frustum / tile / exact outcomes, rows and texels of tri_exact, chunk classes), the sub-timers `CULL_TRI` and `CULL_RAS`, the T0d upside hooks (`T0D_EV`, `T0D_UPON`, chunk and test records) and the cv0 `CV_SCOPE` cost split exist only in a dev build made with `--det-ctr` (docs/modules/profiling.md, Detail counters). Caveat 1 of the #315 table above (the telem dev ledger inside the regions) describes the dev build of that time; a normal dev build no longer has any of it. Hardware numbers of the culler in a normal dev build are comparable to release; a `--det-ctr` build is for finding hot loops only.

## Full-Backbone Migration Plan (`#1206`, `#37`, `#241`, `#1153`)

First end-to-end migration of a major feature across `memory`, `profiling`, `governor`, and `frame::fc_pred` (tracked as Slices 0–7 in `#1206`), informed by the 4.4-minute live `b30` playtest (`prewb1171v2dev`, 263 gameplay samples):

- **Pre-`GM_WB` CPU placement (`#1171`, PR `#1207`):** `occ_fhook` runs in `gm_wb` before `0x0800E0` (`dynbuf_reset_hook` skips duplicate dynamic-buffer reset; `seam_frame_begin` runs in `gm_sky` after `g_vsm_win` upload), cutting mid-window GPU starve by 53–100% on `b30_warthog` and `dropship_shadow`.
- **Dual-path depth & coarse HW visibility (`#37`, `#300`, `#1067`):** Retain both paths behind `governor` (`LR_OPATH`): pre-`GM_WB` CPU `occ_zb` on GPU-bound scenes (`c40_battle`, `a10_owner1`, `0 ms` GPU occlusion overhead) and Frame N+1 `HEAD` `occ_hyb` (`256x144` `LIN_D16` depth) on CPU-bound/headroom scenes with zero-wait CPU fallback on late fences.
- **Lens flare visibility (`#37`):** Keep flares occluded by Halo's full GPU Z-buffer (`0x60560` already runs after `GM_OBJ` + `GM_BSP1`) by ring-buffering Halo's existing `0x000..0x3FF` slots across 3 frames (`3 x 128 = 384 <= 1024`) and reading completed slots non-blocking — zero stalls and zero extra depth passes.
- **Measured live `b30` buffer contracts & anti-thrash targets (`#1206` Slice 3):**
  - `occ_zb`: `FIXED` `72 KB` (`MEM_LIFE_PERM`, `GENERAL`).
  - `occ_log` (`82.3 KB` peak, `0` drops) & `occ_cbuf` (`30.7 KB` peak, `0` drops): `MEM_LIFE_FRAME` `ARENA` (`64/128/384 KB` and `64/64/384 KB`, culler-adaptive (Slice D)), reclaimed every frame at `pp_frame_end_c`.
  - `occ_sctri`: fix `SC_OVMAX` (`6144 -> 2048`; largest live scenery mesh was `1,499` verts / `35.1 KB`), move `144 KB` `SC_SCR` to `MEM_LIFE_FRAME` (`48 KB`), and replace bump-and-nuke (`206` wipes / `47.2/min`, `+1.1 ms` CPU spikes) with a `CONTINUOUS` RAM LRU (`128/240/384 KB`) + `Z:` disk backing.
  - `occ_rbc`: keep `2,048` `rbox` slots (`1,798` live peak = `87.8%`) + `32 KB` `VT_TAB` (`STEPPED` `92/152/152 KB`), split immutable static BSP/chunk AABBs out of ephemeral `tv` bytes so `tv_reset()` (`72` wipes / `16.5/min`) stops discarding static AABBs, and back static AABBs with `CONTINUOUS` (`128/384/512 KB`) + `Z:` disk.
  - `occ_pcache`: `STEPPED` `16/32/80 KB` (`380` live slots = `14.8 KB`) + `Z:` disk backing.
  - `occ_pbj`: `CONTINUOUS`/`STEPPED` `512/1024/1536 KB` in `MEM_ZONE_LOW_DMA`, **RAM-only LRU (explicit IDE-bus exception — NO `Z:` disk backing)** because rebuilding an index stream from resident static tag RAM takes `~1–5 us` vs `0.5–2.5 ms` HDD read; avoids contending with GEAA, culler AABBs, and future texture streaming.
  - `dch_t`: `STEPPED` `34/60/60 KB` (`99.9%` hit rate); `occ_rec`: `FIXED` `384 KB` `MEM_LIFE_DEV`.
- **Release sub-section profiling & governor priority (`#1206` Slice 4):** Eliminate `src/occ_level.c` (`4->0`) from `gov_exceptions.tsv` and add 6 lightweight `REL` single-writer meters (`PQ_CULL_SCEN_MISS`, `PQ_CULL_RBC_MISS`, `PQ_CULL_PC_MISS`, `PQ_CULL_DEC_MISS`, `PQ_CULL_PBJ_FALLBACK`, `PQ_CULL_DEPTH`) driving `governor` `us/KB` cache priority/resize and `LR_OPATH`.
- **Full-matrix stress benchmark (`#1206` Slice 7):** Automated 5-axis hardware suite artificially triggering bottleneck swaps, `mem_inj_mode` pressure/stealing, late `occ_hyb` fences / slow `Z:` reads, `fc_pred` motion vs cuts/reloads, and boundary oscillation + frozen pixel invariants.

## Slice D: culler audit fixes, stock-CPU hot loops, adaptive frame buffers (#1206)
- **P0 cross-frame use-after-free (`occ_cbuf` -> `hy_ix`):** the hybrid snapshot kept `rng[r].cidx` (compact lists in the `MEM_LIFE_FRAME` `occ_cbuf`) for the next frame's `hyb_e`. `mem_frame_tick` (right after `occ_arena_end_frame`) reclaims every still-held frame-arena slot as a leak, so the block cannot simply be kept alive across the frame boundary. `occ_arena_end_frame` now calls `hyb_snap_flush()`: the snapshot forgets `cidx` and `hy_ix` / `hy_nt` fall back to `rng[r].idx` / `ntri` (Halo's dynamic IB, restored by `occ_restore`, still guarded by `hy_snap_ib == DYN_IB`). Cost: the GPU occluder pass also draws the few % of triangles the culler hid last frame (conservative; they sit behind other occluders).
- **`occ_disk.c` deferred (`OCC_DISK_WIP`, default OFF):** its gameplay `fx_flush` hitch, the async-IRP-vs-`od_close_reset` race and the RBC / SCEN records that were written and read back but never hydrated are out of every flavour (about 1.6 KB BSS + 3.5 KB `.text`). `tools/hosttest/occ_disk_test.go` defines `OCC_DISK_WIP` and keeps the WIP module green; re-enable only with multi-sector hydration and writes confined to pause / map unload with an IRP drain.
- **Adaptive working buffers (culler-owned):** `occ_log` starts at 128 KB and `occ_cbuf` starts at 64 KB (min 64, max 384, step 64). At `occ_arena_end_frame` a buffer whose peak reached 7/8 of its capacity (before triangles are dropped, unless under memory pressure) steps up 64 KB for the next frame; 120 consecutive frames below 1/2 (or `mem_pressure_active()`) step it back toward its default. Sticky `occ_log_want` / `occ_cbuf_want`. `sc_h_dch` now follows `mem_pending_shrink` and `so_sh[]` is cleared on `pbc_mapgen` change.
- **Live high-water marks (`TELEM` only, monotonic per boot, zeroed by the `occ_hwm_reset` poke; read with `xbx peek`):** `occ_hwm_log` (bytes of undo log, one-frame peak), `occ_hwm_log_drop` (most triangles one frame could not log), `occ_hwm_cbuf` (bytes), `occ_hwm_pbc` (live `pbc_e`), `occ_hwm_pbj_c` (live `pbj_cp`), `occ_hwm_pc` (live `pinfo` slots), `occ_hwm_dch` (live decal boxes), `occ_hwm_rbc_ch` (bytes of static chunk AABBs). **No capacity was reduced** (`PBC_N`, `PBJ_C`, `hy_z[2]`, `occ_rbc_aux` / `occ_log` initial targets): the owner decides from these numbers.
- **Lossless packing (entry counts unchanged):** `pbc_e` 40 -> 32 B, `pbj_cp` 20 -> 16 B (`pbj_h_meta` 240 -> 192 KB), `pinfo` 36 -> 32 B (`ok` = bit 31 of `vp`; `occ_pcache` contract target 40 -> 32 KB for the same 1024 entries), `dch` 56 -> 52 B (`st` in `k[6]` bits 16+, valid while `count <= 4096`; `dch_t` contract 34/60/60 KB, step 26 KB).
- **Hot loops:** the per-object / per-range modules stay `-Os` for setup; their hot loops are bracketed by `OCC_HOT_BEGIN` / `OCC_HOT_END` (`-O2`, a region so the small helpers inline); `floori` / `flr` is one SSE1 `cvttss2si` helper (every caller is under `occ_xsave`); `memset` / `memcpy` are `rep stosl` / `rep movsl`; `htab` is cleared through a dirty list; `% 6` stagger is an 8-entry table; `occ_sphere` / `obj_rect0` divide once; whole-hidden ranges (`cls == 1`) take a tight loop; `occ_fx` runs the speculative point test only in `TELEM`; `part0` walks set node bits and has a one-node fast path; `pbj_pick` rejects dynamic draws before `pbj_init` and polls the pool shrink once a frame; `occ_zb` is cleared lazily (`occ_zb_flush` before the first CPU raster / test, never on a GPU-depth window).
- **Fused GPU depth readback:** `hy_collect_zb` reads the GPU depth in 8-row bands (aligned qword horizontal 3-tap erode, one `emms` per band) and builds `hiz` / `hizx` from the band while it is in L1; `hyb_collect` sets `hiz_ok = 1` so `occ_scen_raster` / `occ_hiz_build` skip the second 72 KB pass unless a CPU raster wrote. Covered bit-exact by `TestOccHybReadbackMMXBitExact`. `hy_idx_draw` / `hy_scn_pack` copy dwords (`rep movsl`) into the WC body. The 4-slot insertion point is `TELEM`-only (`HY_SLOT_EN`, `HS_N` 1 outside dev).

## Async `Z:` Disk LRU Backing (`src/occ_disk.c`, `#1206` Slice 6b) - DEFERRED: compiled only with `OCC_DISK_WIP` (default OFF, Slice D)
- **File & budget:** `Z:\h720\seam\<map>.occ` via shared `src/fsx.c` (`fz_mok`, `fz_mbegin`, `fz_note`, `fz_rbad`, `47 MiB` budget / `4 MiB` floor, zero I/O during `fz_loading()`), capped at **`1,344 KB`** (`768 KB` `occ_sctri` + `512 KB` `occ_rbc_aux` static AABBs + `64 KB` `occ_pcache`). **`occ_pbj` remains strictly RAM-only** (`NONE / 0 KB`).
- **Layout:** Dual alternating 1,024 B header+directory slots (`gen & 1 ? 0 : 1024`, 512 B `"OCC1"` header + 512 B `od_dir[16]`, both CRC-32 verified via `fx_crc`) + sector-aligned records (`"OCR1"` prefix + payload CRC-32) staged through a 1 KB sector-aligned buffer (`od_buf`).
- **Zero-stall lifecycle:** Polled once per frame from `occ_publish()` (inside `occ_xsave`/`occ_xrest`) via `occ_disk_tick()`. Header loads use synchronous `0x60` I/O; record reads are unbuffered async (`0x48` `FILE_NO_INTERMEDIATE_BUFFERING`, max 1 in flight) with immediate CPU fallback on miss/in-flight/corrupt CRC. Writes run only once at end of map-start grace or explicit `#ifdef TELEM` `occ_disk_flush_req`.
- **`fc_pred` & OOM precedence:** `od_pick_prefetch()` selects the closest on-disk entry within 64 world units of `fc_pred.pos_n1`/`pos_n2`/`pos_med` (when `fc_pred.valid`); skipped whenever `mem_pressure_active()`.
- **Counters & pokes:** `occ_disk_hits`, `occ_disk_misses`, `occ_disk_reads`, `occ_disk_writes`, `occ_disk_bad`, `occ_disk_pf_iss`, `occ_disk_gen`, `occ_disk_bytes`; `#ifdef TELEM` pokes `occ_disk_off`, `occ_disk_flush_req`.

## Tier-3 Consolidated Hi-Z Culler v2 (`#1376`, folds `#1232` — Slices 1–2)
- **Single authoritative 4-level reciprocal-depth `min` + `max` Hi-Z pyramid (`src/occ_raster.c`, `src/occ.c`):** Replaces both the legacy static `hiz[32*18]` / `hizx[32*18]` `.bss` arrays (`2,304 B`) and the redundant Slice 1 `64x32` `occ_v2_hiz` (`12 KiB`) pyramid with ONE `48 KiB` (`49,152 B`, 4 KB-aligned, `48,960 B` actual) `RELOCATABLE_CPU` allocation `occ_hiz_pyr` (`MEM_PROFILE_STEPPED`, `0..48 KiB`, step `48 KiB`, `MEM_LIFE_MAP`, client `0xC112`, prio 70, CPU-only with NO `MEM_FLAG_FENCE_DEFER`, `0 B` on main menu / map unload / OOM reclaim) managed via `occ_hiz_pyr_sync()` (`mem_bind_client()` / live `mem_need(48960)` / `mem_release()`). Layout: `hiz_min` (`12,240` u16 = `24,480 B`) followed by `hiz_max` (`12,240` u16 = `24,480 B`) across `L1` (`128x72`, off `0`), `L2` (`64x36`, off `9216`), `L3` (`32x18`, off `11520`), and `L4` (`16x9`, off `12096`). `hiz` and `hizx` alias `&hiz_min[11520]` and `&hiz_max[11520]` (`L3`), keeping `occ_sky_rects` / `occ_clear_tiles` / `occ_cull` / `occ_level` / `occ_tests` ABI 100% intact.
- **PIII MMX-ext/SSE1 `hiz_down2_mmx()` & `occ_hiz_build_pyr()`:** Uses `pxor` (`0x8000` bias) + `pminsw`/`pmaxsw` + `pshufw` (`$0xB1`, `$0x88`) + `punpckldq` + `emms` (zero SSE2, zero `__udivdi3`, zero scalar tail branches across widths `256, 128, 64, 32` and even heights `144, 72, 36, 18`; single-read fused min+max for `L0 -> L1`). Invoked in both `occ_hiz_build()` (CPU path) and `hyb_collect()` (GPU hybrid path, which falls back to CPU if `occ_hiz_pyr` is OOM-released), then bound as a zero-copy view via `hiz_v2_bind_pyr(hiz_min, hiz_max, valid)`.
- **O(1) conservative queries & 1-bit `#1415` Tick v2 visibility export (`src/occ_raster.c`, `src/occ_hiz_v2.c`):** `hiz_query_pyr()` (wired into `box_hidden0()` and `obj_rect0()`) selects `lv = ceil(log2(max(bw, bh)))` clamped to `[1..4]`; any texel with `hiz_max <= need` returns `0` (visible) immediately (zero false-visible early-outs), all texels with `hiz_min > need` returns `1` (occluded) immediately (zero false hides), ambiguous boxes descend while compact (`<= 4x4` texels at `lv-1`) or fall back (`-1`) to the exact L0 MMX tile scan. `hiz_v2_frame_begin()` provides the camera-cut guard (`> 4` world units, `> 45°` turn, or non-consecutive frame); `hiz_v2_aabb_visible4()` executes a Pentium III SSE1 4-wide batch AABB test over the same `occ_hiz_pyr` inside `occ_obj_sort()` and exports the 2,048-object (`256 B`) 1-bit visibility mask via `hiz_v2_vis_set()` / `hiz_v2_vis_bit(obj_id)` for `#1415` Tick v2.
- **Cleanly separated memory contracts & `mem_exceptions.tsv` retirements (zero `Z_LRU` conflation, zero `MEM_FLAG_FENCE_DEFER` on CPU buffers):**
  - `occ_hiz_pyr` (`src/occ.c`, `STEPPED` `0..48 KiB`, step `48 KiB`, `MEM_LIFE_MAP`, `NONE` disk, `RELOCATABLE_CPU`): single authoritative 4-level dual min+max Hi-Z pyramid (`0 B` menu/unload/OOM).
  - `occ_rng` (`src/occ_cull.c`, `STEPPED` `0..28 KiB`, step `28 KiB`, `MEM_LIFE_MAP`, `NONE` disk, `RELOCATABLE_CPU`): transient BSP1 occluder range table `rng[1024]` (`28,672 B`, held across frame boundary solely for `occ_hyb` Frame N+1 `hyb_snap()` snapshot; invalidates `hyb_snap` on unbind; never spilled to `Z:`).
  - `occ_fxs` (`src/occ.c`, `ARENA` `6..6..8 KiB`, `MEM_LIFE_FRAME`, `NONE` disk): transient per-frame transparent model-part sphere scratch `fxs[384][4]` (`6,144 B`, acquired in `occ_mem_prep()` and released every frame in `occ_arena_end_frame()` for immediate frame-arena aliasing; `0 B` cross-frame/menu; never spilled to `Z:`).
  - `occ_v2_cache` (`src/occ_hiz_v2.c`, `CONTINUOUS` `0..64..512 KiB`, `Z_LRU` `4 MiB` disk `Z:\h720\occ\<map>.occ`, prio 40): strictly persistent per-map conservative cluster/portal visibility priors only (zero transient `rng`/`fxs` data).
- **Hosttests:**
  - `tools/hosttest/occ_hiz_test.go` (`TestHiZDownsampleBitExact`, `TestHiZConservativeParity`, `TestHiZL3SkyTileCompatibility`, `TestHiZPyrISACleanAndMemContract`): compiles real `HIZ_PYR_BEGIN..HIZ_PYR_END` from `src/occ_raster.c` and real `src/memory.c`, verifying bit-exact MMX vs pure-C across boundary `u16` values, 50,000 randomized AABBs with 0 false hides and 0 false-visible early-outs, L3 byte-for-byte sky-tile parity, 4 KB-aligned `STEPPED` `0..48 KiB` (no `MEM_FLAG_FENCE_DEFER`) + `occ_rng` / `occ_fxs` contract lifecycles, and `i686-elf-gcc -m32 -march=pentium3 -O2/-Os` zero SSE2 / zero `__udivdi3`.
  - `tools/hosttest/occ_hiz_v2_test.go` (`TestHiZV2ConservativeNoFalseCull`): compiles real `src/occ_hiz_v2.c` + `oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c` over the consolidated 4-level pyramid view, verifying 10,000-box zero-false-cull fuzzing (scalar + SSE1 4-wide), near-plane/clamp/tie/cut invariants, true occlusion + `hiz_v2_vis_bit == 0`, pure `Z_LRU` `occ_v2_cache` `0 B` menu + grow/reclaim/`Z:` spill-reload (0 double-alloc on Ring-0 v2, clean Cerbios L1 fallback), and `i686-elf-gcc -march=pentium3 -Os -mno-sse2` 0 SSE2 / 0 `__udivdi3`.
