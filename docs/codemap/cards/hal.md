# hal

Give migrated features typed access to render targets and geometry (`rt_current`, `proj_view`). Keep rectangle coordinate spaces distinct (`rect_ndc_t`, `rect_fb_t`, `rect_rt_t`); Centralize safe scissor operations for migrated clients (`scis_set`).

State: default-on in release. verification not recorded.
Release cave: <span title="3728 bytes">3.64 KB</span> (includes alignment).
Release cave: <span title="3264 bytes">3.19 KB</span> (includes alignment).

## Routines

- `maxf` — maxf: chooses the larger of two numbers during projection calculations (src/hal/fmath.h:7)
- `minf` — minf: chooses the smaller of two numbers during projection calculations (src/hal/fmath.h:6)
- `rect_fb_from_ndc` — rect_fb_from_ndc: converts a projected shadow rectangle into padded screen pixels and reports how much of the view it covers (src/hal/proj.c:65)
- `proj_obb` — proj_obb: projects a shadow’s oriented box into the camera view to estimate the area it can affect (src/hal/proj.c:34)
- `proj_view` — proj_view: reads the current camera and view bounds to prepare shadow projection calculations (src/hal/proj.c:6)
- `cpu_tsc` — cpu_tsc: reads the low part of the processor clock when a helper needs a short timing measurement (src/hal/cpu.h:6)
- `proj_tris` — proj_tris: clips receiver triangles to a shadow volume and finds the screen area they can affect (src/hal/proj_tri.c:38)
- `rect_rt_from_fb` — rect_rt_from_fb: converts a screen rectangle into a rectangle tied to the current render target (src/hal/rt.c:33)
- `rt_current` — rt_current reads the current D3D8 colour/depth binding for HAL projection/scissor clients (src/hal/rt.c:15)
- `scis_query` — scis_query: reads the current scissor rectangles and reports whether any meaningful drawing restriction is active (src/hal/scis.c:59)
- `scis_reset` — scis_reset: restores drawing over the full current view and clears stale extra hardware rectangles (src/hal/scis.c:47)
- `scis_set` — scis_set validates target-tagged rect_rt_t against rt_current, clamps bounds and calls stock D3D_SetScissors 0x181D50 inside GOR_SCIS (src/hal/scis.c:28)
- `pj_clamp2` — pj_clamp2: clamps the ends of a projected span to the view and retains a one-pixel span at the nearest edge if it would otherwise be empty (src/hal/proj.c:57)
- `pj_pix` — pj_pix: converts a projected coordinate to a pixel position within the current view, limiting extreme values before conversion (src/hal/proj.c:51)
- `pj_add` — pj_add: adds one visible projected point to a growing screen-area bound (src/hal/proj_int.h:26)
- `pj_hull` — pj_hull: finds the visible projected bounds of a shape, including edges crossing the camera’s near plane (src/hal/proj_int.h:33)
- 11 more supporting routines; request `--card hal --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: gpu (2), stock (22).
Called by: culler (20), frame (1), geaa (2), shadows (17).

## Buffers and lifetime

- `pj_box_edges`: <span title="24 bytes">24 B</span>; static in the cave
- `scis_fill`: <span title="16 bytes">16 B</span>; static in the cave

## Knobs (source defaults)

No explicit knobs derived.

## Rules and check status

- Read live D3D target/scissor state through typed accessors and reject invalid or mismatched target-space rectangles. [no check yet]

## Mechanical flags

- 1 rules with no check

## Technique

```text
  Shared helpers; no independent pipeline.
```

Facts are conservative static candidates; unknown means unresolved.
