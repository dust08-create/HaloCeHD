# frame

Interpolate rendering between simulation ticks (`ip_begin` / `ip_end`). Avoid unnecessary object/node work while preserving state (`nmx_pre`, `obi_pre`); Maintain present pacing (`present_hook`); the frame-cost attribution moved to the profiling module (`pf_frame`, #327).

State: default-on in release. verification not recorded.
Release cave: <span title="18261 bytes">17.8 KB</span> (includes alignment).

## Routines

- `ip_render_wrap` — ip_render_wrap at 0xBD977 brackets stock render 0xBCB30 with ip_begin/ip_end interpolation and restores simulation transforms afterward (src/asm/31_present_pacing.asm:369)
- `present_hook` — present_hook (GM_PRESENT=25) completes overlay/late_upscale and AA output, applies vsync, then calls D3D_PRESENT (src/asm/31_present_pacing.asm:17)
- `vbl_hook` — vbl_hook: records the time of each vblank so soft synchronization can estimate when a tear would be near the top of the frame (src/asm/31_present_pacing.asm:310)
- `ip_tick_wrap` — ip_tick_wrap at 0xFAB11 snapshots object/camera transforms through ip_tick before stock simulation tick 0x109760 (src/asm/31_present_pacing.asm:347)
- `createdevice_hook` — createdevice_hook saves stock D3D presentation parameters at CREATEDEVICE_CALL before device creation (src/asm/31_present_pacing.asm:1)
- `fc_players` — fc_players: the local player count, read live from Halo&#x27;s players block (src/fctx.c:44)
- `ip_tag` — ip_tag: finds an object’s definition in stock tag table while preparing render interpolation (src/interp.c:111)
- `nmx_pre` — nmx_pre: checks whether an object’s animation matrices can be reused instead of recalculated for this call (src/tick.c:331)
- `obi_pre` — obi_pre: checks whether selected object-update work can be reused and prepares comparison data when verification is enabled (src/tick.c:505)
- `att_pre` — att_pre: decides whether this object needs its attachment update on the current tick according to the workload setting and group priority (src/tick.c:454)
- `nmx_post` — nmx_post: records the completed animation result and its measured cost after the original calculation runs (src/tick.c:391)
- `i3_lap` — Ends a stage and starts the next (src/interp.c:84)
- 51 more supporting routines; request `--card frame --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x0007EF85 / 0x0007EDF0 rasterizer_present | `present_hook` | optional screenshot copy (GetBackBuffer 0 + LockRect 0xC0) then Present, frame++ |
| 0x0007FB7A / 0x0007FA10 rasterizer_initialize | `createdevice_hook` | CreateDevice(pp@esp+18) + halo surfaces/textures |
| 0x000BB4E0 / ? unnamed | `vbl_hook` | description not established |
| 0x000BC88C / 0x000BC550 present_path_2 | `present_hook` | second D3DDevice_Present caller @0xBC88C (attract/bink?) - v2.4 hooked too |
| 0x000BD977 / 0x000BD420 q_main_loop | `ip_render_wrap` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x000FAB11 / 0x000FA920 game_time_update | `ip_tick_wrap` | Stock tick loop CALL @0xFAB11 |

## Neighbours

Calls: build (1), culler (6), dev (5), gpu (19), hal (1), memory (2), playtest (1), shadows (1).
Called by: culler (1), dev (1), geaa (2), governor (8), gpu (2).
Calls: build (1), culler (6), dev (4), gpu (19), hal (1), memory (3), playtest (1), shadows (1).
Called by: culler (1), dev (1), geaa (2), governor (8), gpu (1).

## Buffers and lifetime

- `OCC_ip_save`: <span title="262144 bytes">256 KB</span>; persistent (lazy)
- `fr_pool_alloc result in ip_render_wrap`: <span title="262144 bytes">256 KB</span>; persistent (lazy)
- `OCC_ip_aux`: <span title="83344 bytes">81.4 KB</span>; persistent (lazy)
- `fr_pool_alloc result in ip_render_wrap`: <span title="49152 bytes">48 KB</span>; persistent (lazy)
- `OCC_ip_save`: <span title="32768 bytes">32 KB</span>; persistent (lazy)
- `ip_seen`: <span title="16384 bytes">16 KB</span>; persistent (lazy)
- `obi_vb`: <span title="424 bytes">424 B</span>; static in the cave
- `ip_cam_last`: <span title="208 bytes">208 B</span>; static in the cave
- `ip_cam_prev`: <span title="208 bytes">208 B</span>; static in the cave
- `ip_cam_save`: <span title="208 bytes">208 B</span>; static in the cave
- `i3_c`: <span title="72 bytes">72 B</span>; static in the cave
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

- D-arch-77 (#288): there is no uncapped (V-sync OFF) mode. `vsync_apply` (`src/asm/31_present_pacing.asm`) sets Halo&#x27;s frame-throttle rate word to the 30 or 60 target on every frame (never -1); the dt call 0xBB5D0 is stock again (the `thr_wrap` patch, `g_unc_frame` and the TSC dt are gone). The VSYNC modes are ON / SOFT / ADAPTIVE, stored as 0 / 1 / 2 (`set_vsync*`). Kept: the late-frame test, SOFT&#x27;s beam window, the forced ON at 1080I, loading and Bink frames, the vblank hook (they serve SOFT / ADAPTIVE). [check: emu_fps]
- Preserve triple-buffer benefits through crash fixes in adaptive and soft Present modes, including changes to stock functions when required. [no check yet]
- Restore interpolated transforms before simulation resumes. [check: emu_interp]

## Mechanical flags

- ip_begin: 133 lines, 44 branches (threshold 120 lines / 20 branches)
- 5 buffers with unknown size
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
