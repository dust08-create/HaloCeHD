# hal

## Purpose

Give migrated features typed access to render targets and geometry (`rt_current`, `proj_view`).
Keep rectangle coordinate spaces distinct (`rect_ndc_t`, `rect_fb_t`, `rect_rt_t`).
Centralize safe scissor operations for migrated clients (`scis_set`).

## Owns

All `src/hal` files: rectangle/projection math, CPU contract helpers, target and scissor accessors and shared ownership IDs.
D3D target/viewport/scissor access is through stock accessors; SetScissors 0x181D50, SetRenderTarget 0x1812C0 and SetViewport 0x1817F0 are declared in `src/stock/stock.h`.

Files: `src/hal/cpu.h`, `src/hal/fctx.h`, `src/hal/fmath.h`, `src/hal/gown.h`, `src/hal/gown_ids.h`, `src/hal/proj.c`, `src/hal/proj.h`, `src/hal/proj_int.h`, `src/hal/proj_tri.c`, `src/hal/rect.h`, `src/hal/rt.c`, `src/hal/rt.h`, `src/hal/scis.c`, `src/hal/scis.h`.

## Does NOT own

Stock addresses/layouts belong to stock; feature-specific decisions belong to their feature.
HAL is not the separate offscreen allocation manager.

## Entry points and who calls them

`shd_walk_begin` uses `proj_view`/`proj_obb`; disabled receiver work uses `proj_tris`.
`rect_fb_from_ndc` and `rect_rt_from_fb` convert explicitly; `scis_set/reset` call stock through `GOR_SCIS`.
`rt_bind` resets scissors, changes target and sets its full viewport; no current mod path calls it (`src/hal/rt.h`).

`src/hal/fctx.h` is the read-only view of the window context `fc_w` (struct, extern, TELEM stale-read check `FC_USE`); it holds no state of its own. The definition and the once-per-window fill are `src/fctx.c` (docs/modules/frame.md), so L3 features read the camera view without including a frame-module header (#139).

## Budgets

Release map-linked C symbol bytes: 2,340 B across 4 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Per-frame GPU work: not documented.

## Rules

- Read live D3D target/scissor state through typed accessors and reject invalid or mismatched target-space rectangles. [no check yet]

## Design

A target-space rectangle carries its surface identity so stale window-space bounds cannot be applied to an offscreen target (`rect_rt_t`, `scis_set`). Read real D3D state at use; never maintain a parallel mutable copy (`rt_current`). Bounds clamp to the target and empty/invalid rectangles refuse a write (`rect_rt_from_fb`, `scis_set`).
The scissor writer declares `GOR_SCIS` and `GO_SCIS`; telemetry checks compare live state and latch violations (`src/hal/scis.c`). Integer-only target/scissor objects compile with `-mgeneral-regs-only`; projection kernels may use SSE with saved caller state (`gate/crates/build/src/cmod.rs:INT_ONLY`, `shd_ccall`).
`tests/cbmc/scis_harness.c` models target changes and validates rectangle/scissor properties. Model assumptions and bounded loops remain explicit; a model result is not a console acceptance result.

## Open questions

Routing legacy light, sky and culler writers through this interface remains incomplete (`gate rules`, gate/crates/ctx/src/rules.rs `known`).
Full formal-verifier coverage beyond the existing harness is not documented.
