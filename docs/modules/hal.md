# hal

## Purpose

Give migrated features typed access to render targets and geometry (`rt_current`, `proj_view`).
Keep rectangle coordinate spaces distinct (`rect_ndc_t`, `rect_fb_t`, `rect_rt_t`).
Centralize safe scissor operations for migrated clients (`scis_set`).

## Owns

All `src/hal` files: rectangle/projection math, target and scissor accessors and shared ownership IDs.
D3D target/viewport/scissor access is through stock accessors; SetScissors 0x181D50, SetRenderTarget 0x1812C0 and SetViewport 0x1817F0 are declared in `src/stock/stock.h`.

Files: `src/hal/fctx.h`, `src/hal/fmath.h`, `src/hal/gown.h`, `src/hal/gown_ids.h`, `src/hal/proj.c`, `src/hal/proj.h`, `src/hal/proj_int.h`, `src/hal/rect.h`, `src/hal/rt.c`, `src/hal/rt.h`, `src/hal/scis.c`, `src/hal/scis.h`.

## Does NOT own

Stock addresses/layouts belong to stock; feature-specific decisions belong to their feature.
HAL is not the separate offscreen allocation manager.

## Entry points and who calls them

`shd_walk_begin` uses `proj_view`/`proj_obb` (the receiver-triangle clip `proj_tris` and `cpu.h` went in #845).
`rect_fb_from_ndc` and `rect_rt_from_fb` convert explicitly; `scis_set/reset` call stock through `GOR_SCIS`.
`rt_bind` resets scissors, changes target and sets its full viewport; no current mod path calls it (`src/hal/rt.h`).

`src/hal/fctx.h` is the read-only view of the window context `fc_w` and the shared multi-horizon camera/player-movement predictor `fc_pred` (`fc_pred_t`, `#1206` Slice 6a: `seq`, `frame`, `valid`, `cut`, `pos`, `vel_pos`, `fwd`, `vel_fwd`, `pos_n1`, `pos_n2`, `pos_med`, `fwd_med`, `kf_med`, `world_R_prev`, `world_R_med`, plus TELEM counters `fc_pred_updates`/`fc_pred_cuts`). It holds no state of its own. The definitions and once-per-window fills are `src/fctx.c` (docs/modules/frame.md), so consumers read the camera view and motion prediction without including a frame-module header (#139, #1206).

## Budgets

Release map-linked C symbol bytes: 2,340 B across 4 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Per-frame GPU work: not documented.

## Rules

- Read live D3D target/scissor state through typed accessors and reject invalid or mismatched target-space rectangles. [no check yet]

## Design

A target-space rectangle carries its surface identity so stale window-space bounds cannot be applied to an offscreen target (`rect_rt_t`, `scis_set`). Read real D3D state at use; never maintain a parallel mutable copy (`rt_current`). Bounds clamp to the target and empty/invalid rectangles refuse a write (`rect_rt_from_fb`, `scis_set`).
The scissor writer declares `GOR_SCIS` and `GO_SCIS`; telemetry checks compare live state and latch violations (`src/hal/scis.c`). Integer-only target/scissor objects compile with `-mgeneral-regs-only`; projection kernels may use SSE with saved caller state (`int_only` rows of `src/recipe/sources.tsv`, `shd_ccall`).
`tests/cbmc/scis_harness.c` models target changes and validates rectangle/scissor properties. Model assumptions and bounded loops remain explicit; a model result is not a console acceptance result.

## Open questions

Routing legacy light, sky and culler writers through this interface remains incomplete (the layer flags of the build).
Full formal-verifier coverage beyond the existing harness is not documented.
