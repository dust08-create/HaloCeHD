# fx

Reduce unnecessary light shading through conservative scissor bounds (`lgt_rdraw`). Measure sky visibility and skip covered sky work (`sky_probe`); Preserve stock appearance while avoiding work outside contributing pixels; Gate the decal draw (`fx_decal`): skip decals that are hidden, too small for the governor level, or stacked on one spot.

State: default-on in release. verification not recorded.
Release cave: <span title="16785 bytes">16.4 KB</span> (includes alignment).

## Routines

- `sky_draw_hook` — sky_draw_hook: skips hidden sky drawing or restricts it to visible screen rectangles before calling the original sky model draw (src/asm/46_sky.asm:308)
- `lsc_544d0` — lsc_544d0: redirects an original light draw into the shared light-area check before continuing with the stock draw (src/asm/43_lights.asm:22)
- `lsc_547a0` — lsc_547a0: redirects an original light draw into the shared light-area check before continuing with the stock draw (src/asm/43_lights.asm:27)
- `scis_n` — scis_n: changes the legacy light or sky scissor rectangles and fills unused hardware slots so old restrictions cannot remain active (src/asm/43_lights.asm:373)
- `fx_decal` — fx_decal: decides, before the stock draw, whether one decal is skipped: hidden behind geometry, too small for the governor level, or piled on others at one spot (src/fx_decal.c:163)
- `lgt_rdraw` — lgt_rdraw: tries to tighten one light receiver draw to the area its triangles can affect (src/asm/43_lights.asm:224)
- `sky_decide` — sky_decide: chooses whether the sky can be skipped and which screen rectangles still need it for the current view (src/asm/46_sky.asm:31)
- `sky_probe` — sky_probe: counts samples that still show the far distance in each screen tile to estimate where the sky is needed (src/asm/46_sky.asm:212)
- `lgt_volume` — lgt_volume: builds the current light’s volume bounds for a drawing-area estimate, using its cone or bounding cube (src/asm/43_lights.asm:316)
- `lsc_common` — lsc_common queries occ_light and projects the current light volume to a conservative scissor during stock light draws (src/asm/43_lights.asm:31)
- `sky_build_rects` — sky_build_rects: combines visible sky tiles into scissor rectangles, expanding around neighboring tiles to avoid gaps (src/asm/46_sky.asm:101)
- `dch_alloc` — dch_alloc: allocates tracking storage for decal visibility and reuse checks on first use (src/fx_decal.c:63)
- `dch_slot` — dch_slot: validates an stock decal slot before using it for a cached visibility decision (src/fx_decal.c:75)
- `dec_box` — dec_box: gives one decal&#x27;s world box, centre and size, reusing a remembered box while the decal is unchanged (src/fx_decal.c:88)
- 4 more supporting routines; request `--card fx --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x00093DA4 / 0x00093C00 q_lights_render_dynamic | `lsc_544d0` | render_window @0x5D517 (GM_LGT): per dynamic light 0x544D0 / 0x547A0 (mod light scissor lsc_*) |
| 0x00093EE2 / 0x00093DD0 q_lights_render_specular | `lsc_547a0` | render_window @0x5D693 (GM_SPL) |
| 0x0018014C / 0x0017FCC0 render_sky | `sky_draw_hook` | draws sky model FIRST (0xA26B0 with 0x2E352A=1) before all opaque geometry |

## Neighbours

Calls: culler (10), hal (2).
Called by: culler (4), gpu (2).

## Buffers and lifetime

- `dec_c`: <span title="8192 bytes">8 KB</span>; static in the cave
- `dec_tag`: <span title="2048 bytes">2 KB</span>; static in the cave
- `occ_sky_rc`: <span title="128 bytes">128 B</span>; static in the cave
- `sky_quad`: <span title="32 bytes">32 B</span>; static in the cave
- `g_sky_tiles`: <span title="16 bytes">16 B</span>; static in the cave
- `sky_rects`: <span title="16 bytes">16 B</span>; static in the cave
- `sky_ts`: <span title="8 bytes">8 B</span>; static in the cave
- `g_sky_pend`: <span title="4 bytes">4 B</span>; static in the cave
- `g_sky_streak`: <span title="4 bytes">4 B</span>; static in the cave
- `g_sky_wait`: <span title="4 bytes">4 B</span>; static in the cave
- `sky_need`: <span title="1 bytes">1 B</span>; static in the cave
- `sky_vis`: <span title="1 bytes">1 B</span>; static in the cave
- `dch_alloc result in dch_slot`: size unknown; persistent (lazy); excluded from totals
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `dec_stack=2` (src/fx_decal.c:19)
- `dec_goff=0 (C zero initialization)` (src/fx_decal.c:26)
- `dch_off=0 (C zero initialization)` (src/fx_decal.c:62)

## Rules and check status

- Keep light/sky scissors conservative and route migrated GPU writes through declared ownership regions. [no check yet]

## Mechanical flags

- lsc_common: 193 lines, 28 branches (threshold 120 lines / 20 branches)
- 2 buffers with unknown size
- 1 rules with no check

## Technique

```text
  Stock light volume / receiver inputs
  Project conservative light scissor
  Depth probe finds uncovered sky tiles
  Sky rectangles gate stock draw
```

Facts are conservative static candidates; unknown means unresolved.
