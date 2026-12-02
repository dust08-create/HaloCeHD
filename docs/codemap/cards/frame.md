# frame

Interpolate rendering between simulation ticks (`ip_begin` / `ip_end`). Avoid unnecessary object/node work while preserving state (`nmx_pre`, `obi_pre`); Attribute frame cost and maintain present pacing (`fa_frame`, `present_hook`).

State: default-on in release. verification not recorded.
Release cave: <span title="19946 bytes">19.5 KB</span> (includes alignment).

## Routines

- `ip_render_wrap` — ip_render_wrap at 0xBD977 brackets stock render 0xBCB30 with ip_begin/ip_end interpolation and restores simulation transforms afterward (src/asm/31_present_pacing.asm:431)
- `thr_wrap` — thr_wrap: measures actual elapsed time for uncapped frames so the game does not speed up above sixty frames per second (src/asm/31_present_pacing.asm:357)
- `present_hook` — present_hook (GM_PRESENT=25) completes overlay/late_upscale and AA output, applies vsync, then calls D3D_PRESENT (src/asm/31_present_pacing.asm:17)
- `vbl_hook` — vbl_hook: records the time of each vblank so soft synchronization can estimate when a tear would be near the top of the frame (src/asm/31_present_pacing.asm:328)
- `ip_tick_wrap` — ip_tick_wrap at 0xFAB11 snapshots object/camera transforms through ip_tick before stock simulation tick 0x109760 (src/asm/31_present_pacing.asm:409)
- `createdevice_hook` — createdevice_hook saves stock D3D presentation parameters at CREATEDEVICE_CALL before device creation (src/asm/31_present_pacing.asm:1)
- `ip_tag` — ip_tag: finds an object’s definition in stock tag table while preparing render interpolation (src/interp.c:111)
- `nmx_pre` — nmx_pre: checks whether an object’s animation matrices can be reused instead of recalculated for this call (src/tick.c:331)
- `obi_pre` — obi_pre: checks whether selected object-update work can be reused and prepares comparison data when verification is enabled (src/tick.c:505)
- `fa_frame` — fa_frame: collects the latest frame’s simulation-tick, visibility and edge costs for the governor (src/fa.c:225)
- 61 more supporting routines; request `--card frame --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x0007EF85 / 0x0007EDF0 rasterizer_present | `present_hook` | optional screenshot copy (GetBackBuffer 0 + LockRect 0xC0) then Present, frame++ |
| 0x0007FB7A / 0x0007FA10 rasterizer_initialize | `createdevice_hook` | CreateDevice(pp@esp+18) + halo surfaces/textures |
| 0x0008FBE6 / 0x0008FB70 object_update | `OCC_fa_s_otyp` | per-object update, called from the objects loop (0x900E0 |
| 0x000BB4E0 / ? unnamed | `vbl_hook` | description not established |
| 0x000BC88C / 0x000BC550 present_path_2 | `present_hook` | second D3DDevice_Present caller @0xBC88C (attract/bink?) - v2.4 hooked too |
| 0x000BC8E5 / 0x000BC8E0 q_render_frame_nogame | `OCC_fa_s_snd` | main-loop else-path when game time is not running: sound update 0x28320 @0xBC8E5 (the 106a SND stub site), layout 0xBBA00, 0x5D260 |
| 0x000BCB43 / 0x000BCB30 render_frame_windows | `OCC_fa_s_snd` | builds window descs via 0xBBA00 (layout from g_window_bounds/title safe), calls 0x5DBC0 |
| 0x000BD801 / 0x000BD420 q_main_loop | `thr_wrap` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x000BD867 / 0x000BD420 q_main_loop | `OCC_fa_s_netf` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x000BD90F / 0x000BD420 q_main_loop | `OCC_fa_s_dir` | Halo main loop (called by main_game 0x56960 @0x56973) |
More: [All hook facts, saves, paths and callbacks](../../../docs/codemap/hooks.tsv).

## Neighbours

Calls: build (3), culler (6), dev (5), gpu (16), hal (1), memory (3), playtest (1), shadows (1).
Called by: culler (1), dev (2), geaa (2), governor (11).

## Buffers and lifetime

- `ip_seen`: <span title="16384 bytes">16 KB</span>; persistent (lazy)
- `obi_vb`: <span title="424 bytes">424 B</span>; static in the cave
- `ip_cam_last`: <span title="208 bytes">208 B</span>; static in the cave
- `ip_cam_prev`: <span title="208 bytes">208 B</span>; static in the cave
- `ip_cam_save`: <span title="208 bytes">208 B</span>; static in the cave
- `i3_c`: <span title="72 bytes">72 B</span>; static in the cave
- `i3_m0`: <span title="72 bytes">72 B</span>; static in the cave
- `i3_m1`: <span title="72 bytes">72 B</span>; static in the cave
- `i3_n`: <span title="72 bytes">72 B</span>; static in the cave
- `obi_rej`: <span title="48 bytes">48 B</span>; static in the cave
- `tkg_lf`: <span title="48 bytes">48 B</span>; static in the cave
- `tkg_lp`: <span title="48 bytes">48 B</span>; static in the cave
- `att_ty`: <span title="32 bytes">32 B</span>; static in the cave
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `ip_on=0 (C zero initialization)` (src/interp.c:42)
- `ip_low=0 (C zero initialization)` (src/interp.c:43)
- `ip_pffix=1` (src/interp.c:61)
- `ip_lazy_n=90` (src/interp.c:154)
- `nmx_on=2u` (src/tick.c:23)
- `obi_on=2u` (src/tick.c:501)
- `i3_ab=0 (C zero initialization)` (src/interp.c:78)
- `i3_chk=0 (C zero initialization)` (src/interp.c:78)
- `i3_en=1` (src/interp.c:78)

## Rules and check status

- Preserve triple-buffer benefits through crash fixes in adaptive and soft Present modes, including changes to stock functions when required. [no check yet]
- Restore interpolated transforms before simulation resumes. [check: tests/emu_interp.py]

## Mechanical flags

- ip_begin: 133 lines, 44 branches (threshold 120 lines / 20 branches)
- vsync_apply: 129 lines, 22 branches (threshold 120 lines / 20 branches)
- 22 buffers with unknown size
- 1 hooks without named containing stock functions
- 1 rules with no check

## Technique

```text
  Stock tick snapshots object nodes
  ip_begin applies interpolated transforms
  Stock render consumes temporary transforms
  ip_end restores simulation transforms
  Present pacing + frame attribution
```

Facts are conservative static candidates; unknown means unresolved.
