# culler

Decide which game geometry cannot contribute visible pixels (`occ_cull`, `occ_objects`). Build a conservative small depth image from opaque geometry (`occ_raster.c`); Feed visibility information to later draws and edge AA (`occ_publish`, `sem_vis`).

State: default-on in release · g_occ_on=2. verification not recorded.
Release cave: <span title="140755 bytes">137 KB</span> (includes alignment).

## Routines

- `o2_sub` — o2_sub: checks an original world draw for a compact visible-triangle list before continuing to the stock drawing routine (src/asm/45_occ_glue.asm:461)
- `fx_sub` — fx_sub: records transparent model parts after their stock submission so later effects and GEAA can reuse their bounds (src/asm/45_occ_glue.asm:681)
- `obj_wrap` — obj_wrap: rejects hidden objects or limits a partially visible object draw to its visible rectangle (src/asm/45_occ_glue.asm:800)
- `ptl_s0` — ptl_s0: skips a hidden particle draw when software visibility is active (src/asm/45_occ_glue.asm:728)
- `fx_wrap` — fx_wrap: rejects hidden transparent effects before entering the stock effect renderer (src/asm/45_occ_glue.asm:654)
- `o2_bsp1` — o2_bsp1: checks opaque world triangle indices before routing the stock draw through visibility redirection (src/asm/45_occ_glue.asm:430)
- `part_wrap` — part_wrap: tests and records individual model parts before drawing them, including protected first-person geometry (src/asm/45_occ_glue.asm:930)
- 200 more supporting routines; request `--card culler --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x00058DB0 / 0x00058CD0 structure_bsp_switch | `seam_bsp_stub` | SI = bsp index (HS switch_bsp) |
| 0x0005A35B / 0x00059D80 particles_render | `ptl_s0` | render_window&#x27;s particle pass over the &#x27;particle&#x27; array [0x2FAB48]: per particle Halo&#x27;s own projected diameter px = 2 r [0x2FED6C] / /z_view/ (z_view = view matrix 0x2FEBF4 col 3, clamp [0x1F0AC4]) at caller [esp+0x34] |
| 0x0005A824 / 0x0005A7B0 unnamed | `obj_grp` | description not established |
| 0x0005A98E / 0x0005A860 q_object_shadow_setup | `shd_pre` | shadow volume setup: lighting direction 0xB1260 / 0x11120 / axes 0xB68B0 into ctx+0xC.. |
| 0x0005B6F6 / 0x0005B4A0 q_render_object_shadow | `obj_wrap` | one object in shadow mode: gates 0x5A9A0 / object flags +4 / distance fade (0x5A430, 0x5AE10 -&gt; ctx+4, thresholds 0x1F0AA8 / 0x1F1184), then CALL 0x5A860 (setup) |
| 0x0005B775 / 0x0005B760 render_objects | `obj_sortw` | first-person weapon (0xD8C40) then visible objects (0x5B4A0 each) |
| 0x0005D4F1 / 0x0005D410 render_window | `bsp_collect` | sky 0x17FCC0, objects 0x5B760, BSP first pass 0x54740, lights 0x93C00, decals 0x7C200/0x7BFE0, BSP passes via 0x54010 |
| 0x0005E32E / 0x0005E270 rasterizer_transparent_geometry_draw | `fx_wrap` | sorted transparent list (0x2E34C0 count) -&gt; 0x66510 |
More: [All hook facts, saves, paths and callbacks](../../../docs/codemap/hooks.tsv).

## Neighbours

Calls: build (6), dev (8), frame (1), fx (3), geaa (9), gpu (50), hal (20), memory (10), profiling (8).
Called by: build (2), crash (2), dev (22), frame (6), fx (9), geaa (50), governor (6), gpu (23), memory (8), playtest (8), shadows (1).
Calls: build (6), dev (9), frame (1), fx (3), geaa (9), gpu (50), hal (20), memory (1), profiling (8).
Called by: build (2), crash (2), dev (23), frame (6), fx (9), geaa (50), governor (6), gpu (25), memory (7), playtest (8), shadows (1).

## Buffers and lifetime

- `occ_rbc`: <span title="60 bytes">60 B</span>; static in the cave (src/occ_level.c:39)
- `OCC_occ_rbc`: <span title="417792 bytes">408 KB</span>; persistent (lazy)
- `OCC_occ_log`: <span title="393216 bytes">384 KB</span>; persistent (lazy)
- `OCC_occ_rec`: <span title="393216 bytes">384 KB</span>; persistent (lazy)
- `OCC_occ_sctri`: <span title="393216 bytes">384 KB</span>; persistent (lazy)
- `OCC_gocc_cva`: <span title="294912 bytes">288 KB</span>; unknown
- `OCC_occ_cbuf`: <span title="196624 bytes">192 KB</span>; persistent (lazy)
- `OCC_gocc_copy`: <span title="147456 bytes">144 KB</span>; unknown
- `OCC_gocc_va`: <span title="147456 bytes">144 KB</span>; unknown
- `hyb_va`: <span title="147456 bytes">144 KB</span>; unknown
- `hyb_bva`: <span title="131072 bytes">128 KB</span>; unknown
- `occ_pcache (part bounds cache)`: <span title="81920 bytes">80 KB</span>; persistent (lazy)
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `g_fx_exp=1` (src/asm/45_occ_glue.asm:792)
- `g_occ_on=2` (src/asm/45_occ_glue.asm:1064)
- `g_lgt_live=1` (src/asm/45_occ_glue.asm:2122)
- `occ_tc_on=1` (src/occ_level.c:63)
- `occ_ch_on=1` (src/occ_level.c:64)
- `occ_osk_on=1` (src/occ_level.c:65)
- `occ_tiny_bsp=0.5f` (src/occ_raster.c:18)
- `dec_goff=0 (C zero initialization)` (src/occ_scenery.c:361)
- `dch_off=0 (C zero initialization)` (src/occ_scenery.c:395)
- `occ_vt_on=1` (src/occ_tests.c:13)
- `cv0_on=0 (C zero initialization)` (src/dev/cv0.c:81)
- `cv0_reset=0 (C zero initialization)` (src/dev/cv0.c:82)
More: [Module controls and context](../../../docs/modules/culler.md).

## Rules and check status

- Keep uncertain visibility conservative and restore stock indices before their next consumer. [no check yet]

## Mechanical flags

- sphere_scissor: 978 lines, 70 branches (threshold 120 lines / 20 branches)
- occ_collect: 150 lines, 26 branches (threshold 120 lines / 20 branches)
- cull_early_impl: 142 lines, 55 branches (threshold 120 lines / 20 branches)
- occ_decal: 99 lines, 38 branches (threshold 120 lines / 20 branches)
- 12 buffers with unknown size
- 15 hooks without named containing stock functions
- 1 rules with no check

## Technique

```text
  Stock BSP1 surfaces + camera
  CPU raster → 256 × 144 u16 reciprocal depth
  Object spheres + later triangles tested
  Compact / degenerate hidden index ranges
  Publish visibility; restore before next consumer
```

Facts are conservative static candidates; unknown means unresolved.
