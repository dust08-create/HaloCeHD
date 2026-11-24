# fx

Reduce unnecessary light shading through conservative scissor bounds (`lgt_rdraw`). Measure sky visibility and skip covered sky work (`sky_probe`); Preserve stock appearance while avoiding work outside contributing pixels.

State: default-on in release. verification not recorded.
Release cave: <span title="3289 bytes">3.21 KB</span> (includes alignment).

## Routines

- `sky_draw_hook` — sky_draw_hook: skips hidden sky drawing or restricts it to visible screen rectangles before calling the original sky model draw (src/asm/46_sky.asm:308)
- `lsc_544d0` — lsc_544d0: redirects an original light draw into the shared light-area check before continuing with the stock draw (src/asm/43_lights.asm:22)
- `lsc_547a0` — lsc_547a0: redirects an original light draw into the shared light-area check before continuing with the stock draw (src/asm/43_lights.asm:27)
- `scis_n` — scis_n: changes the legacy light or sky scissor rectangles and fills unused hardware slots so old restrictions cannot remain active (src/asm/43_lights.asm:373)
- `lgt_rdraw` — lgt_rdraw: tries to tighten one light receiver draw to the area its triangles can affect (src/asm/43_lights.asm:224)
- `sky_decide` — sky_decide: chooses whether the sky can be skipped and which screen rectangles still need it for the current view (src/asm/46_sky.asm:31)
- `sky_probe` — sky_probe: counts samples that still show the far distance in each screen tile to estimate where the sky is needed (src/asm/46_sky.asm:212)
- `lgt_volume` — lgt_volume: builds the current light’s volume bounds for a drawing-area estimate, using its cone or bounding cube (src/asm/43_lights.asm:316)
- `lsc_common` — lsc_common queries occ_light and projects the current light volume to a conservative scissor during stock light draws (src/asm/43_lights.asm:31)
- `sky_build_rects` — sky_build_rects: combines visible sky tiles into scissor rectangles, expanding around neighboring tiles to avoid gaps (src/asm/46_sky.asm:101)

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x00093DA4 / 0x00093C00 q_lights_render_dynamic | `lsc_544d0` | render_window @0x5D517 (GM_LGT): per dynamic light 0x544D0 / 0x547A0 (mod light scissor lsc_*) |
| 0x00093EE2 / 0x00093DD0 q_lights_render_specular | `lsc_547a0` | render_window @0x5D693 (GM_SPL) |
| 0x0018014C / 0x0017FCC0 render_sky | `sky_draw_hook` | draws sky model FIRST (0xA26B0 with 0x2E352A=1) before all opaque geometry |

## Neighbours

Calls: culler (9).
Called by: culler (3), gpu (2).

## Buffers and lifetime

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

## Knobs (source defaults)

No explicit knobs derived.

## Rules and check status

- Keep light/sky scissors conservative and route migrated GPU writes through declared ownership regions. [no check yet]

## Mechanical flags

- lsc_common: 193 lines, 28 branches (threshold 120 lines / 20 branches)
- 1 rules with no check

## Technique

```text
  Stock light volume / receiver inputs
  Project conservative light scissor
  Depth probe finds uncovered sky tiles
  Sky rectangles gate stock draw
```

Facts are conservative static candidates; unknown means unresolved.
