# gpu

Provide reusable drawing, state restoration and timing primitives (`gpu_ctx_save`, `push_begin`). Keep mod commands consistent with the stock D3D device (`gown_begin/end`); Manage render modes, resolution changes and presentation resources (`res_switch`).

State: default-on in release. verification not recorded.
Release cave: <span title="33728 bytes">32.9 KB</span> (includes alignment).

## Routines

- `gown_clear` — gown_clear: limits clears to the valid colour-and-depth intersection before calling the original clear routine (src/gpu_own.c:263)
- `gm_sky` — gm_sky at 0x5D4DD calls occ_fhook and clear correction before stock sky 0x17FCC0 (src/asm/40_gpu_timing.asm:304)
- `gm_bsp1e` — gm_bsp1e: updates hidden-triangle and sky decisions after the first world pass, then continues with the next original stage (src/asm/40_gpu_timing.asm:346)
- `vsm_hook` — vsm_hook: copies the exact camera-projection values sent by stock Halo so mod drawing uses the same view (src/asm/40_gpu_timing.asm:495)
- `clr_hook` — clr_hook: applies the current safe frame-clear decision while preserving the depth and stencil information needed by drawing (src/asm/41_clear.asm:9)
- `at_flush` — at_flush: enables a zero-alpha rejection optimization only for compatible transparent draws after deferred state is flushed (src/asm/48_alpha_test.asm:22)
- `zoom_vsc_hook` — zoom_vsc_hook: corrects screen-texture transforms so zoom effects stay centred under anamorphic or reduced-resolution rendering (src/asm/50_zoom.asm:1)
- `gm_post` — gm_post replaces the 0x5D8C1 call to stock sun glow 0x606B0 (GM_POST=22) (src/asm/40_gpu_timing.asm:373)
- 178 more supporting routines; request `--card gpu --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x0005D3CF / 0x0005D340 render_overlay_window | `cine_overlay_hook` | stdcall(desc) ret 4: window begin (+2 = -1), letterbox / HUD messages, no 3D |
| 0x0005D4C6 / 0x0005D410 render_window | `gm_wb` | sky 0x17FCC0, objects 0x5B760, BSP first pass 0x54740, lights 0x93C00, decals 0x7C200/0x7BFE0, BSP passes via 0x54010 |
| 0x0005D4DD / 0x0005D410 render_window | `gm_sky` | sky 0x17FCC0, objects 0x5B760, BSP first pass 0x54740, lights 0x93C00, decals 0x7C200/0x7BFE0, BSP passes via 0x54010 |
| 0x0005D4E2 / 0x0005D410 render_window | `gm_prep` | sky 0x17FCC0, objects 0x5B760, BSP first pass 0x54740, lights 0x93C00, decals 0x7C200/0x7BFE0, BSP passes via 0x54010 |
| 0x0005D4EC / 0x0005D410 render_window | `gm_obj` | sky 0x17FCC0, objects 0x5B760, BSP first pass 0x54740, lights 0x93C00, decals 0x7C200/0x7BFE0, BSP passes via 0x54010 |
| 0x0005D4F6 / 0x0005D410 render_window | `gm_bsp1` | sky 0x17FCC0, objects 0x5B760, BSP first pass 0x54740, lights 0x93C00, decals 0x7C200/0x7BFE0, BSP passes via 0x54010 |
| 0x0005D4FB / 0x0005D410 render_window | `gm_bsp1e` | sky 0x17FCC0, objects 0x5B760, BSP first pass 0x54740, lights 0x93C00, decals 0x7C200/0x7BFE0, BSP passes via 0x54010 |
More: [All hook facts, saves, paths and callbacks](../../../docs/codemap/hooks.tsv).

## Neighbours

Calls: build (1), crash (3), culler (23), dev (7), fx (2), governor (4), memory (10).
Called by: build (6), culler (50), dev (25), frame (16), geaa (50), governor (5), hal (2), memory (3), shadows (7).

## Buffers and lifetime

- `gpass_va`: <span title="147456 bytes">144 KB</span>; unknown
- `g_resolve_state`: <span title="768 bytes">768 B</span>; static in the cave
- `gown_fatal_ring`: <span title="512 bytes">512 B</span>; static in the cave
- `gown_ring`: <span title="512 bytes">512 B</span>; static in the cave
- `gs_ent`: <span title="384 bytes">384 B</span>; static in the cave
- `res_modes`: <span title="240 bytes">240 B</span>; static in the cave
- `g_vsm`: <span title="128 bytes">128 B</span>; static in the cave
- `g_vsm_win`: <span title="128 bytes">128 B</span>; static in the cave
- `gown_rc`: <span title="128 bytes">128 B</span>; static in the cave
- `gown_ck`: <span title="96 bytes">96 B</span>; static in the cave
- `gown_dpc`: <span title="96 bytes">96 B</span>; static in the cave
- `gown_fatal`: <span title="96 bytes">96 B</span>; static in the cave
- `g_boot_pp`: <span title="64 bytes">64 B</span>; static in the cave
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `g_tile_tmp=0` (src/asm/34_msaa_resolve.asm:197)
- `g_aa1x_en=1` (src/asm/34_msaa_resolve.asm:612)
- `g_aa1p=0` (src/asm/34_msaa_resolve.asm:616)
- `g_hy_swz=0` (src/asm/35_hybrid_480w.asm:194)
- `g_hy_rtt=1` (src/asm/35_hybrid_480w.asm:300)
- `g_hy_direct=0` (src/asm/35_hybrid_480w.asm:489)
- `g_hy_exp=0` (src/asm/35_hybrid_480w.asm:789)
- `pbc_min=24u` (src/occ_pbj.c:44)
- `gpass_on=0 (C zero initialization)` (src/dev/gpu_pass.c:24)

## Rules and check status

- D-geaa-8: keep V2 triple buffered; use double buffering only for diagnostics. [no check yet]
- D-geaa-9: a crash-197 fix keeps the triple-buffer benefit in every present mode (ON / SOFT / ADAPTIVE / OFF); stock functions may change as needed for proper triple buffering. [no check yet]
- Restore exactly the GPU state classes touched by each ownership region. [no check yet]

## Mechanical flags

- gpu_frame: 356 lines, 46 branches (threshold 120 lines / 20 branches)
- hy_upscale: 294 lines, 35 branches (threshold 120 lines / 20 branches)
- res_compute: 293 lines, 24 branches (threshold 120 lines / 20 branches)
- dyn_tick: 195 lines, 31 branches (threshold 120 lines / 20 branches)
- 27 buffers with unknown size
- 3 hooks without named containing stock functions
- 3 rules with no check

## Technique

```text
  Stock D3D state / live surfaces
  gown_begin declares ownership region
  Save context → issue feature commands
  Restore context + gown_end state classes
  Stock D3D resumes
```

Facts are conservative static candidates; unknown means unresolved.
