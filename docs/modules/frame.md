# frame

## Purpose

Interpolate rendering between simulation ticks (`ip_begin` / `ip_end`).
Avoid unnecessary object/node work while preserving state (`nmx_pre`, `obi_pre`).
Maintain present pacing (`present_hook`); the frame-cost attribution moved to the profiling module (`pf_frame`, #327).

## Owns

`src/interp.c`, `src/tick.c`, `src/asm/31_present_pacing.asm`; interpolation/tag rows and counters (`ip_tag`, `ip_nodes`). The attribution (`pf_*`, legacy `fa_*`) is profiling's (`src/pf.c`, ex fa.c).
Tick hook 0xFAB11 calls stock 0x109760 through `ip_tick_wrap`; render hook 0xBD977 wraps 0xBCB30 (`src/asm/11_patch_table.asm`).
Node matrix call 0x8FC07 wraps 0x8DDF0; AI update 0x109793 and object update 0x1097E9 use attribution stubs (patch table).

Window context: `src/fctx.c` / `src/fctx.h` (`fc_w`, `fc_window`, #139), see Design.

Files: `src/asm/31_present_pacing.asm`, `src/fctx.c`, `src/fctx.h`, `src/frame_waits.c`, `src/gpu_bot.h`, `src/interp.c`, `src/present_pacing.c`, `src/tick.c`.

## Does NOT own

Crash/hang monitoring is recovery (the flight recorder was removed in #736).
Frame attribution reports cost in `profiling`.

## Entry points and who calls them

`ip_tick_wrap` snapshots simulation data before stock tick; `ip_render_wrap` applies/reverts render interpolation (**Interpolation v2**, `#95`). `ip_tick` tests the object type in the 12 B object header (+3 = datum +0x64) before touching the datum, always snapshotting vehicles (`type == 1`), projectiles (`type == 5`), and local player units (`[0x276794]+0x10+j*0x40`, never drawn in FP), while gating other objects by `ip_seen`. `ip_begin` uses constant-lag `ip_compute_alpha` (`ip2_constlag_alpha`: `a = clamp(frac + L, 0, 1)` with `L = 1 - ip_fmax` so 60 FPS draws `0.5 / 1.0` with zero added latency and sub-60 FPS / 2-tick / `1080I FIELD` drops stay evenly paced) with `alpha == 1.0f` pass-through and **`0 B` RAM** in main menu (`STK_MAP_TYPE == 2`) and locked 30 FPS (`!set_fps && g_res_cur != 7`). Observer cameras (`0x271550`, stride `0x29C`) use proven `ip_cams` (`ip2_cam_step`: `prev/last/save` with `ip_nticks >= 2` span correction `(a + nticks - 1) / nticks` and camera-cut guard `> 4 wu || dot < 0.5f`), keeping both 30 Hz cutscene animations (`0x120A90` case 1 `camera_set_animation`) and gameplay `observer_update(dt)` (`0x11DD30`) springs in phase with interpolated objects without camera shake. For objects, Pass 0 blends root dynamic objects (linear pos + shortest-arc quaternion nlerp), and Passes 1-2 apply exact **SE(3) rigid parent delta** `dM = M_parent_blend * M_parent_cur^-1` (`ip2_se3_delta` / `ip2_apply_node`) to attached children/grandchildren (`obj+0xCC`, node `+0xD0`; static parent falls back to normal blending) with `0.000 m` / `0.000 rad` relative error on banking/pitching Pelicans, Warthogs, Ghosts, Tanks, Banshees, and turrets. `ip_end` restores every modified object and observer camera immediately after `0xBCB30`. [check: `tools/hosttest/interp_v2_test.go`, `tools/hosttest/ip_pools_test.go`]
`nmx_pre/post` and `obi_pre/post` wrap stock object/node work.
`present_hook` maintains presentation flow; `fa_s_*` stubs (profiling, `src/pf.c`) bracket stock calls and publish the attribution.
present_hook calls cm_frame (TELEM, dev; #51)
`fc_window` is called once per window by `occ_restore_win` (the first call of `occ_collect`, window start, after stock 0x800E0 copied the window params); the Present-time `occ_restore` does not fill. The culler calls it (entries.toml, frame -> culler).

## Budgets

Release map-linked C symbol bytes: 17,525 B across 167 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Per-frame GPU work: not documented.

## Rules

- D-arch-77 (#288): there is no uncapped (V-sync OFF) mode. `vsync_apply` (`src/asm/31_present_pacing.asm`) sets Halo's frame-throttle rate word to the 30 or 60 target on every frame (never -1); the dt call 0xBB5D0 is stock again (the `thr_wrap` patch, `g_unc_frame` and the TSC dt are gone). The VSYNC modes are ON / SOFT / ADAPTIVE, stored as 0 / 1 / 2 (`set_vsync*`). Kept: the late-frame test, SOFT's beam window, the forced ON at 1080I, loading and Bink frames, the vblank hook (they serve SOFT / ADAPTIVE). [check: emu_fps]
- Preserve triple-buffer benefits through crash fixes in adaptive and soft Present modes, including changes to stock functions when required. [no check yet]
- Restore interpolated transforms before simulation resumes. [check: emu_interp]
- `#1189` Field-Rendered `1080i` (`1920x540 @ 60 Hz`, mode `7`): allocates `1920x544` (`34 * 16` NV2A 16-row tile alignment, preserving `NV_PFB_TILE` + 4x Z-compression), sets `D3DPRESENTFLAG_FIELD` (`bit 24 = 0x01000000` on `d3d_dev+0x2510` so `D3DDevice_Present` `0x18572E` halves `Pitch` to `5120 B`, disables TV flicker filter `0x0B=0` at `0x185774`, and syncs field counter `0x0F` at `0x185786`), clears `bit 21` (`0x200000`) so `d3d_set_crtc_start` (`0x185B5F`) never adds `+10240` on odd fields, zeroes `d3d_dev+0x2B28` on switch, applies `#1339` `FP_VSYNC +4` (`1083 -> 1087`), locks `60 FPS` (`set_fps` override + `miniport+0x04 = 1`), applies static `-1.0f` mip LOD bias (`g_tfl_bias_bits_540` via `GC_DEV+0x50C` in `src/gpu_rs.c`), and keeps exact `16:9` projection + portal frustum culling via `0x05C69F -> 0x1EE700` (`g_ana_k = 2.0f`) paired with `ana_portal_rect_hook` at `0x05C03A` (`q_check_view_frustum_culling`). [check: `tools/hosttest/res_1080i_field_test.go`, hardware]

## Design

Rendering must not leak interpolated transforms into the simulation; snapshot/apply/restore has explicit call boundaries (`src/interp.c`, `emu_interp`). Scenery node-matrix skips depend on object type and input/output fingerprints (`src/tick.c`, `emu_nmx`), backed by the `MEM_LIFE_MAP` `CONTINUOUS` `tick_tables` contract (`0 -> 44 KiB`, 4 KiB page elastic via `mem_bind_client`/`mem_need`/`mem_release`, `0 B` in `ui.map` and auto-released on `mem_map_end`, degrading `44 -> 0 KiB` stock fallback under OOM pressure, `#1380 Wave B1`). Attribution separates waits and dev overhead from useful CPU work (`pf_frame`, `pf_window`, `src/frame_waits.c`).
Pacing must preserve triple buffering across soft/adaptive modes (`present_hook`), and never use stale frame data as an AA fallback.

## Window context (fctx, #139)

`struct fc_win fc_w` (128 B, permanent static) holds what the current render window looks like: `pv` (the hal `proj_view_t`: camera basis, tangent box, screen bounds; valid when `ok`), `htan` (tangent of the half screen width from the frustum corners, 0 = bad), `htan_scr` (`htan` of the last non-mirror window 0, so `hy_zoomed`, which asks at window begin before the new fill, still reads a screen window), `mirror` / `idx` (the 0x2FC6C0 / 0x2FC6C2 window words), `split` (local player count at [0x2FAD20] + 0x24 above 1), `frame` (g_frame_count at the fill), `seq` (window serial).
`fc_window()` is the only caller of `proj_view` and the only place `half_tan` is computed (it was recomputed about 2N + 2 times per window). Consumers read `fc_w` directly: `shd_walk_begin`, `shd_rank`, `hy_zoomed`, and (#196) `occ_frame`, which takes its camera basis (`cP`, `cF`, `cU`, `cR`) from `fc_w.pv.pos/fwd/up/right` (bit-identical: same floats, same cross product; `occ_frame` keeps its own five-corner loop, its `v[2] < 0.0001f` and extent `> 0.0001f` tests and `tx0/ty1/sxk/syk`, which differ from `proj_view`'s on NaN, thresholds and corner count). The basis is valid whenever the camera is not mirrored, `ok` or not (`proj_view` fills it before its `n < 4` / degenerate returns); `occ_frame` never runs for a mirrored camera (`occ_active.pre` skips `CAM_MIRROR`), so it never reads an unfilled basis. A mirror camera gives `ok` 0 (as `proj_view` always did) but still `htan` (as `half_tan` always did); the shadow LOD keeps reading the live camera position and forward vector.
Check (TELEM): `fc_wnd` counts windows begun (gm_wb, `mm_window`), `fc_fills` the fills, `fc_stale` the consumer reads whose `fc_w.seq` is not the current window (must stay 0). [check: hardware, D-proc-117: host test retired in #379]

## Shared Camera Prediction (`fc_pred`, Live `#1206` Slice 6a)

`fc_pred_t fc_pred` (`src/hal/fctx.h`, populated by `fc_window()` in `src/fctx.c`) generalizes `src/seam_pf.c`'s camera-motion extrapolation into one L3 `frame`-owned read-only view updated once per primary non-mirror screen window (`!fc_w.mirror && !fc_w.idx && fc_w.ok`; skipped on `fc_w.split`):
- **Cut / teleport suppression:** Suppresses extrapolation (`valid = 0`, `cut = 1`, `kf_med = 0`, `vel_pos = vel_fwd = 0`) when forward-vector dot `< 0.90` (`~25.8 deg` rotation), camera position delta `> 4.0` world units/frame (`dist^2 > 16.0`), or frame jump `> 2` / backward wrap.
- **Explicit movement + multi-horizon prediction:**
  - **Translation & turn deltas:** `vel_pos[3]`, `vel_fwd[3]` (walking, running, Warthog, Banshee motion).
  - **Short (`N+1` / `N+2`):** `pos_n1[3]`, `pos_n2[3]` for async `occ_hyb` GPU depth, CPU prep, and `scheduler::SCHED_DOM_IO` unbuffered `Z:` reads.
  - **Medium (`0.25 s`, `kf_med <= 12`):** `pos_med[3]`, normalized `fwd_med[3]`, and `fc_pred_extrap_rows(cur_R, frame_no, frame_us, out_R)` consumed directly by `src/seam_pf.c` (with zero duplicate camera history; `sem_pfq()` per-object velocity `+0x18` stays intact).
- **Layer contract:** Computed once in L2 `frame` (no upward dependency on `geaa`/`culler`); consumers read `fc_pred` with `seq` staleness checking. Under `#ifdef TELEM`, `fc_pred_updates` and `fc_pred_cuts` expose update/suppression counts.
- **1080i Bink / PLL / XPP Reliability Guards:**
  - `pp_vsync_apply_c` forces `0x18F800+0x230C = 1` whenever loading or playing Bink (`0x2E3190 && 0x2E3198`) so `intro.bik` never stutters in `1080i 30 FPS` mode, delegates tearing to branchless `pp_vsync_tear_c()` (`#1386`: regular interlaced `1080i` `phys_h >= 1080 && g_res_cur != 7` never emits `0x80000000` IMMEDIATE mid-field flips, while progressive modes and `1080I FIELD` retain `SOFT`/`ADAPTIVE`), and latches `g_f540_late_seen = 1` whenever `late != 0 || tear != 0` (`#1453`).
  - `gm_wb_c` (`src/gpu_timing.c`) reads live TV field parity via pure read-only `res_field_peek_c()` (`0x80C0` bit 5 XOR `g_1080_field_inv==1` in `src/res_switch.c`) instead of mutating the 1080i PLL via `res_field_bit_c()`, keeping regular `1080i` field parity locked (`vbl_mid_neq = 0`) AND seeding exact Sign-A field parity in `1080I FIELD` (`D3DPRESENTFLAG_FIELD` never runs `0x185B00`). It consumes `g_f540_late_seen` OR `(s32)(vbl - [0x2E3660]) >= 0` into `f540_vbl_step()` (`#1453`) so any late/immediate flip or missed VBlank immediately drops `g_f540_lock60 = 0` (preventing 180° parity inversion under sub-60 FPS ADAPTIVE/SOFT flips), requiring `30` consecutive clean `dvbl == 1 && !late` frames (`0.50 s`) before a `16`-frame (`0.27 s`) linear ramp-in.
  - `xpp_null_ep_guard` (`0x1D655A` in `xpp_ohcd_submit_urb` `0x1D6551`) guards NULL `URB`/`URB->Endpoint` before `KeRaiseIrqlToDpcLevel` (`0x1D656C`), returning `0x80000600` cleanly via epilogue `0x1D65D0` instead of faulting at `0x1D6056` (`cr2=2`) during boot/relaunch USB re-enumeration.

## Open questions

Clock-scaled, multi-scene hardware validation of every skip class and interpolation edge case is not documented here.
Scheduling deadlines beyond the existing path controllers remain design work.
