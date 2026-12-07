# gpu

## Purpose

Provide reusable drawing, state restoration and timing primitives (`gpu_ctx_save`, `push_begin`).
Keep mod commands consistent with the stock D3D device (`gown_begin/end`).
Manage render modes, resolution changes and presentation resources (`res_switch`).

## Owns

The module map lists the `gpu_*` helpers other than `gpu_arena`, push replay `occ_pbj.c`, and display/resolve/zoom assembly.
D3D device is [0x192390]; colour/depth targets are dev+0x40C/+0x410; viewport is dev+0xB00 (`GC_D`, `gpu_ctx.c`, `gpu_own.c`).
`src/gpu_res.c` holds the resolution-switch state C owns (`g_res_cur`, `g_res_pending`, `g_cur_ms`, `g_cur_bbcount`, `g_force_plain`, the resolve surface header `g_resolve_surf`), the screen-alias sync run after every Present (`sync_screen_alias`) and the loading-screen override (`loading_tick`, `loading_present`; plain 720P while a loading frame shows). The asm keeps `equ` aliases and the register-preserving stubs in `src/asm/51_fb_pool.asm` (#397, D-arch-118).
`src/gpu_resolve.c` (#403, A2a of #55) holds the MSAA resolve surface (`resolve_alloc` / `resolve_free`, `g_resolve_va`), the per-frame resolve on a screen bind (`msaa_resolve`: D3D's AA-copy protocol as one `gown_*` region, SaveState, AA-copy setup, SetTSS x2, Flush, one quad, RestoreState, SetTSS, `gpu_vs_fix`; no clears, no waits; the push-pointer early-out is in the `msaa_resolve` stub in 34, which `screen_tex_hook` calls), the 1x composite for AA + dynamic resolution (`aa1x_alloc` / `aa1x_begin` / `aa1x_present`, and `aa1x_setup_hook`, the direct stdcall target at the Present copy 0x18544C) and the 1080I tiling patch (`tile1080_apply`, CR0.WP off around the stores). The governor's tile-region A/B (`tile_set`, `tile_clear`, `g_tile_tmp`) is deleted (D-arch-122: never on). Flare visibility moved there too (#404, A2b of #55): `vis_result` (the hook at 0x604DA: one non-blocking status check of D3D's GetVisibilityTestResult 0x1810F0 with a 1-frame cache for 128 ids, a late id reads its last count or dark, the count divided by the AA sample count `g_vis_div`, which `resolve_alloc` sets; the read is metered into `pf_ps[PQ_FLARE_WAIT]`, `g_wait_run` and `g_wait_all`) and `vis_poll` (called straight from `gm_bsp1e`: collects the late reports through a 128-bit pending bitmap walked with bsf). `src/asm/34_msaa_resolve.asm` keeps the `equ` aliases, the `screen_tex_hook` prologue, `aa1x_use`, the 12 B stub of the visibility hook (ESI = id, EAX = expected, `&g_wait_run`) and the `gown_ab` / `gown_ae` / `VSK_*` stubs the asm sites of 35 / 46 / 60 still use.
`src/gpu_hybrid.c` (#408, A3a of #55) holds the hybrid UI state: `hybrid_begin` (the first 3D view of a frame, single player window only: the GPU upscale, then Halo's 2D state to the 720P values: g_screen_bounds 0x2FC6F4 / F8, the window rect 0x2FEBBC and the title-safe rect 0x2FEBC4 rescaled, `res_compute(3)` for the hook variables, `SetViewport(viewport_full)`; DYN takes the safe rect straight from the physical size), `hybrid_end` (per frame from the present hook: puts the saved state back, `res_compute(g_res_cur)`), `cine_overlay` (CALL 0x11A3A0 @0x5D3CF: the letterbox bars and chapter title, no HUD: applies the UI state, or re-applies the scaled one) and the 480P ANA viewport map (`hybrid_ana`: the HUD is laid out 16:9 854x480, every x short and viewport is mapped 640 / 854; `vp_halo` at the SetViewport call 0x7E98D). `res_compute` must run before the scaled snapshot and before `SetViewport(viewport_full)` (it rewrites the viewports and hook variables, and never writes 0x2FC6F4 or 0x2FEBBC itself: its stores are the g_res_* / viewport_* / hook variables and the pitch / MSAA words of 30_res_modes.asm). The GPU half stays asm in `src/asm/35_hybrid_480w.asm` (`hybrid_alloc`, `hy_rtt_*`, `hy_direct`, `hy_upscale`, `hy_gmark` users): the first slice keeps it behind the table below. C owns the UI data: the globals tools poke by name (`g_hy_rtt`, `g_rtt_on`, `g_hy_active`, `g_hy_va`, `g_hy_surf`, `g_hy_pitch`, `g_vp_on`, `g_hy_ou`) are standalone, the other scalars are one static struct (`g_hy_save`, `g_hy_scaled`, `g_hy_count`, `g_hy_ran`, `g_hy_last`, `g_vp_num`, `g_vp_den`, `g_vp_buf`, exported as `OCC_g_hy_*` symbols from `offsetof`); the asm keeps `equ` aliases.
**`hy_at`, the first asm_tab (D-arch-118), with no new asm label (D-arch-129).** C cannot see asm labels, so the stubs `hybrid_begin`, `hybrid_end` and `cine_overlay_hook` (same names as before: 10 / 31 / 32 / 40 and the patch table are unchanged) do `pushad; cld; HY_AT_CALL OCC_<entry>; popad`. `HY_AT_CALL` (an nasm macro in `35_hybrid_480w.asm`, not a label) pushes the table on the stack, 17 dwords, pushes `esp` as the one stdcall argument, calls and drops the table; every C entry is `GC_STD f(const struct hy_at *)` and `struct hy_at` in `gpu_hybrid.c` has the macro's order: the pointers `g_ir`, `g_res_W`, `g_res_H`, `g_res_physW`, `g_res_physH`, the mod's five viewports (`viewport_full / scaled / loading / sniper / sniper_numbers`), the ANA UI width (`res_modes[ANA_UI_MODE]` +20 = 854), `g_hy_direct`, `g_hy_mark_at`, then the addresses of the asm that keeps every register and takes EAX: `hy_direct`, `hy_upscale` (EAX out = 1 done / 0), `res_compute` and `hy_gmark` (EAX = the argument). C calls them with inline asm (`call *fn`, no thunk, so no `hy_at` / thunk label). The single-player test reads the player count live through `fc_players()` (`src/fctx.c`, the one place that spells the cell 0x2FAD20; `fc_w.split` is per window and the emulator's split-screen case shows it stale at the hooks). `g_pp`, `g_bbscale_x / y` and `set_filter` will join the table in the slice that moves the upscale. `vp_halo_hook` stays an asm fast path (`g_vp_on` and DI = 0 are the test; every other target keeps D3D's SetViewport), then `jmp OCC_vp_halo` (stdcall, returns to Halo's call site). `flare_ana_hook` and `sun_ray_stub` stay asm (they pass values in EAX and on the x87 stack mid-function). Owner questions open on #55 (kept as they were, moved or aliased): Q1 `hy_direct`, Q2 `g_hy_exp` / `g_hy_mark_at`, Q3 `g_hy_ran` / `g_hy_last`, Q4 hy_at vs moving 30's scalars, Q6 split screen not proven.
Clear 0x1830A0 is redirected to `gown_clear`; window stage hooks at 0x5D4C6/0x5D8C1 feed `gm_wb`/`gm_post` (patch table).

Files: `src/asm/30_res_modes.asm`, `src/asm/32_res_switch.asm`, `src/asm/33_dyn_res.asm`, `src/asm/34_msaa_resolve.asm`, `src/asm/35_hybrid_480w.asm`, `src/asm/36_tex_filter.asm`, `src/asm/40_gpu_timing.asm`, `src/asm/41_clear.asm`, `src/asm/48_alpha_test.asm`, `src/asm/49_gpu_markers.asm`, `src/asm/50_zoom.asm`, `src/gpu_ctx.c`, `src/gpu_own.c`, `src/dev/gpu_pass.c`, `src/gpu_push.c`, `src/gpu_quad.c`, `src/gpu_rs.c`, `src/gpu_res.c`, `src/gpu_resolve.c`, `src/gpu_hybrid.c`, `src/gpu_span.c`, `src/gpu_surf.c`, `src/occ_pbj.c`.

## Does NOT own

Features own their draw policy; memory owns the offscreen block; HAL owns typed projection/scissor access for migrated features.
GPU ownership does not decide which visual work the governor may shed.

## Entry points and who calls them

Features bracket work with `gpu_ctx_save/restore` and `gown_begin/end`; raw writers use `push_*` and `gown_report`.
`res_switch` calls `gown_res_begin/end`, recreates mode-dependent resources and updates generations.
`gpu_mark`/`gspan_begin/end` issue timing reports; `gspan_frame` consumes completed spans (`gpu_span.c`, `src/asm/49_gpu_markers.asm`).
popts_hotkey: BACK+L3 sets cm_req (TELEM; #51)

## Budgets

Release map-linked C symbol bytes: 12,661 B across 118 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Per-mode allocations and permanent allocation counters are exposed by `gsurf_mode_va`, `gsurf_perm_bytes`; exact release dynamic-memory high water is not documented.
`gspan_us` reports completed timing spans; no fixed per-frame GPU-work budget is documented.

## Rules

- D-geaa-8: keep V2 triple buffered; use double buffering only for diagnostics. [no check yet]
- D-geaa-9: a crash-197 fix keeps the triple-buffer benefit in every present mode (ON / SOFT / ADAPTIVE / OFF); stock functions may change as needed for proper triple buffering. [no check yet]
- Restore exactly the GPU state classes touched by each ownership region. [no check yet]
- D-arch-139 (owner 12-07, #435, Q5): the PBJ cache belongs to gpu.
- D-arch-140 (owner 12-07, #435, Q6): the HUD scaling hooks belong to gpu.

## Design

D3D keeps a CPU-side shadow and sends deferred differences. A raw command without restoration can leave hardware and D3D disagreeing (`gown_end`, `GO_DIRTY_ALL`). Every mod emission declares a region and touched state classes. No nested region, report inside a draw, or D3D call inside a raw push group is permitted (`gown_begin`, `gown_rawok`, `gown_report`).
`GO_SURF` rebinds surfaces and viewport; `GO_DEFER` rearms deferred state. Clear rectangles clamp to the colour/depth intersection (`gown_clamp_rects`, `gown_clear`). A surface/AA/resolution generation bump invalidates recorded push replay (`gown_bump`, `pbj_gen_flush`). Per-mode resources are released only at GPU-idle mode switches (`gsurf_mode_free_all`, `gown_res_begin`).
TELEM CHECK mode records rule counters and first-fault context; it supplements rather than proves the lexical gate (`gown_chk`, `gown_first`, `gate/crates/checks/src/frag.rs`). Region definitions in `gpu_own.c` are the inventory for feature changes; HAL shares `GOR_SCIS` and the shadow batch's `GOR_SHB` through `src/hal/gown_ids.h`.
Shadow batch entry in the ownership inventory (`src/shd_batch.c`, knob `shb_on`): D3D SetRenderTarget 0x1812C0 (atlas header, zeta NULL, one per round), retail SetViewport 0x1817F0 (full atlas, then each slot), one Clear 0x1830A0 per bound round through `gown_clear` (no zeta, colour only), CopyRects 0x181560 (full same-format image to blur scratch, a 2D blit with no Kelvin state change), SetTextureStageState 0x182150 x 8 before every caster but a round's first, and with `shb_f1` 2 a NO_OPERATION + WAIT_FOR_IDLE through `gown_idle(GOR_SHB)`. Each replacement and the window rebind is its own `GOR_SHB` region, classes 0; never inside a D3D draw. The blur is Halo's own pass, relocated. 16-bit bind CHECK passed on hardware; the copy / clear ordering CHECK is owed.
V2 triple buffering remains required across present modes (`createdevice_hook`, `present_hook`). Offscreen format directions belong to memory; corrected/dithered 16-bit mirror and cloak are approved design, while ripple and sun remain 32-bit. The current arena’s header formats must be read from `ar_rt`, not inferred from that approval.

## Open questions

Full inventory enforcement for legacy assembly and console acceptance at all display/present combinations are not documented as complete.
Offscreen elastic client integration is a memory-manager design contract, not an existing scheduler API.
