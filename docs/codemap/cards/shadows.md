# shadows

Reduce shadow blur work when the shadow occupies little of the window (`shd_walk_begin`). Select the matching caster or blurred texture for receivers (`shd_tex_index`); Keep receiver scissoring isolated behind typed projection and target helpers (`shd_scis_life`).

State: default-on in release · SHD_RCV_SCIS=0 / SHD_RCV_SKIP=0. verification not recorded.
Release cave: <span title="725 bytes">725 B</span> (includes alignment).

## Routines

- `shd_t_walk` — shd_t_walk: brackets stock receiver walk with the start and end of shadow tracking (src/stock/thunks_shadows.asm:36)
- `shd_t_rdraw` — shd_t_rdraw at 0x6B04B calls shd_rdraw, then culler o3_sub before stock receiver draw (src/stock/thunks_shadows.asm:90)
- `shd_t_blur` — shd_t_blur replaces the 0x6AB70 call to stock shadow blur 0x6A630 (src/stock/thunks_shadows.asm:62)
- `shd_t_texsel` — shd_t_texsel: selects the blurred or unblurred shadow texture after the blur decision (src/stock/thunks_shadows.asm:77)
- `shd_walk_begin` — shd_walk_begin at the 0x5B151 walk hook projects the caster volume into window pixels and records blur/receiver bounds in shd_S (src/features/shadows.c:76)
- `shd_ccall` — shd_ccall: calls a shadow helper while preserving stock floating-point registers (src/stock/thunks_shadows.asm:8)
- `shd_blur_wanted` — shd_blur_wanted serves the 0x6AB70 thunk: selects stock 0x6A630 blur only above the projected SHD_BLUR_MAX_PX threshold (150 window pixels) (src/features/shadows.c:117)
- `shd_tex_index` — shd_tex_index at 0x6AB78 selects RT 2 for blur-bypassed casters or RT 3 for blurred casters, matching shd_blur_wanted during the shadow receiver pass (src/features/shadows.c:128)
- `shd_rdraw` — shd_rdraw at 0x6B04B dispatches shadow receivers (src/features/shadows.c:156)
- `shd_walk_end` — shd_walk_end: clears the current shadow’s tracking information after its receiver walk finishes (src/features/shadows.c:98)
- `shd_in_walk` — shd_in_walk: reports whether a shadow receiver walk is currently active (src/features/shadows.c:107)
- `shd_scis_life` — shd_scis_life: marks where shadow scissor bounds would be changed during a shadow (src/features/shadows.c:51)
- `shd_tri_inputs` — shd_tri_inputs: checks whether a shadow receiver’s triangle data can safely be used for clipping (src/features/shadows.c:132)

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x0005B151 / 0x0005AE60 unnamed | `shd_t_walk` | description not established |
| 0x0006AB70 / 0x0006AB50 shadow_receivers_draw | `shd_t_blur` | tex case 3 (mod: shd_texsel) multiplied over the receiving BSP surfaces |
| 0x0006AB78 / 0x0006AB50 shadow_receivers_draw | `shd_t_texsel` | tex case 3 (mod: shd_texsel) multiplied over the receiving BSP surfaces |
| 0x0006B04B / 0x0006AB50 shadow_receivers_draw | `shd_t_rdraw` | tex case 3 (mod: shd_texsel) multiplied over the receiving BSP surfaces |

## Neighbours

Calls: culler (1), hal (18), stock (12).
Called by: no observed cross-module calls.

## Buffers and lifetime

- `shd_S`: <span title="64 bytes">64 B</span>; static in the cave (src/features/shadows.c:42)

## Knobs (source defaults)

- `SHD_RCV_SCIS=0` (src/features/shadows.c:12)
- `SHD_RCV_SKIP=0` (src/features/shadows.c:14)
- `SHD_BLUR_MAX_PX=150` (src/features/shadows.c:25)

## Rules and check status

- Keep small-shadow blur elimination and conservative receiver scissoring always on in release once proven safe, with no release toggle. [no check yet]
- Handle atlas overflow with generic rounds before demotion or dropping, accounting for extra binds through a maximum-rounds control. [no check yet]
- Use the fewest proven-correct atlas clears and retain per-caster blur-scratch clears until two-caster emulator and console evidence excludes stale silhouettes. [no check yet]

## Mechanical flags

- 1 hooks without named containing stock functions
- 3 rules with no check

## Technique

```text
  Stock caster → RT 2 · 128 × 128
  Project volume → padded window-pixel bounds
  Side < 150 px? bypass blur; else RT 2 → RT 3
  Receiver samples RT 2 if skipped, RT 3 otherwise
  Receiver draw chains through o3_sub → stock
```

Facts are conservative static candidates; unknown means unresolved.
