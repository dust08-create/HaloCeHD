# shadows

Reduce shadow blur work when the shadow occupies little of the window (`shd_walk_begin`). Select the matching caster or blurred texture for receivers (`shd_tex_index`); Keep receiver scissoring isolated behind typed projection and target helpers (`shd_scis_life`); Draw every shadow of a window into one bound atlas grant, in rounds, instead of one target switch per shadow (`shb_frame_walk`, knob `shb_on`, default 0).

State: default-on in release · SHD_RCV_SCIS=0 / SHD_RCV_SKIP=0. verification not recorded.
Release cave: <span title="5880 bytes">5.74 KB</span> (includes alignment).
Release cave: <span title="5863 bytes">5.73 KB</span> (includes alignment).

## Routines

- `shd_t_rdraw` — shd_t_rdraw at 0x6B04B calls shd_rdraw, then culler o3_sub before stock receiver draw (src/stock/thunks_shadows.asm:103)
- `shb_t_cbind` — shb_t_cbind: CALL 0x7E8A0 @0x6AAD2 (the caster&#x27;s RT 2 bind, DI 2, AL 0, stdcall(level, colour 0, clear 1)) and @0x6A886 (the blur&#x27;s RT 3 bind, DI 3, no clear): 220c: CAST first bind clears planned blocks once, each caster sets its map viewport (src/stock/thunks_shadows.asm:188)
- `shb_t_walk` — shb_t_walk: arena S3 shadow batch (src/shd_batch.c (src/stock/thunks_shadows.asm:132)
- `shd_t_blur` — shd_t_blur replaces the 0x6AB70 call to stock shadow blur 0x6A630 (src/stock/thunks_shadows.asm:73)
- `shd_t_walk` — shd_t_walk: brackets stock receiver walk with the start and end of shadow tracking (src/stock/thunks_shadows.asm:36)
- `shb_t_obj` — shb_t_obj: ECX / EDX input (AL = [edi + 8] at 0x5B4A0, ESI = [edi] at 0x5B4A8) and the loop reads only ESI / EDI after the call, so EAX / EDX flags are free here) (src/stock/thunks_shadows.asm:217)
- `shd_t_texsel` — shd_t_texsel: selects the blurred or unblurred shadow texture after the blur decision (src/stock/thunks_shadows.asm:90)
- `shb_t_bbind` — shb_t_bbind: blur RT 3 bind site: keeps the stock bind outside the batch and skips it during a cast walk (the slot viewport is already set) (src/stock/thunks_shadows.asm:201)
- `shb_t_cdraw` — shb_t_cdraw: CALL 0x5B190 @0x5B60C (the caster draw of the walked object (src/stock/thunks_shadows.asm:208)
- `shb_frame_walk` — shb_frame_walk: @0x5D512 instead of CALL 0x5B710 (shb_t_walk) while shb_on != 0: ctx = EAX of the stock call (src/shd_batch.c:275)
- `shb_cbind` — shb_cbind: @0x6AAD2: first CAST bind = atlas + ONE planned-row clear (D-geaa-15) (src/shd_batch.c:201)
- 30 more supporting routines; request `--card shadows --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x0005B151 / 0x0005AE60 q_object_shadow_receivers | `shd_t_walk` | builds the receiver box from ctx+0x10..+0x40 (axes, centre, r) on its own stack, CALL 0x54430 @0x5B151 (ECX 6, EDX = box, 2 stack args), then if word [0x2FC6C0] == 0 and byte 0x1F96F8 == 0: window rebind 0x7E8A0 (DI 0, AL 1) @0x5B173 and 0x1F96F8 = 1 |
| 0x0005B60C / ? unnamed | `shb_t_cdraw` | description not established |
| 0x0005B72C / ? unnamed | `shb_t_obj` | description not established |
| 0x0005D512 / ? unnamed | `shb_t_walk` | description not established |
| 0x0006A886 / ? unnamed | `shb_t_bbind` | description not established |
| 0x0006AAD2 / ? unnamed | `shb_t_cbind` | description not established |
| 0x0006AB70 / 0x0006AB50 shadow_receivers_draw | `shd_t_blur` | tex case 3 (mod: shd_texsel) multiplied over the receiving BSP surfaces |
| 0x0006AB78 / 0x0006AB50 shadow_receivers_draw | `shd_t_texsel` | tex case 3 (mod: shd_texsel) multiplied over the receiving BSP surfaces |
| 0x0006B04B / 0x0006AB50 shadow_receivers_draw | `shd_t_rdraw` | tex case 3 (mod: shd_texsel) multiplied over the receiving BSP surfaces |

## Neighbours

Calls: culler (1), governor (3), gpu (7), hal (17), memory (10), stock (14).
Called by: frame (1).

## Buffers and lifetime

- `shd_S`: <span title="64 bytes">64 B</span>; static in the cave (src/features/shadows.c:43)
- `shb_obj`: <span title="1024 bytes">1 KB</span>; static in the cave
- `shb_ltext`: <span title="160 bytes">160 B</span>; static in the cave
- `shb_st`: <span title="84 bytes">84 B</span>; static in the cave
- `shb_tss_rcv`: <span title="24 bytes">24 B</span>; static in the cave
- `shb_absv`: <span title="16 bytes">16 B</span>; static in the cave
- `shb_llbl`: <span title="12 bytes">12 B</span>; static in the cave
- `shb_rlbl`: <span title="12 bytes">12 B</span>; static in the cave
- `mn`: <span title="8 bytes">8 B</span>; static in the cave
- `shb_it`: size unknown; static in the cave

## Knobs (source defaults)

- `SHD_RCV_SCIS=0` (src/features/shadows.c:13)
- `SHD_RCV_SKIP=0` (src/features/shadows.c:15)
- `SHD_BLUR_MAX_PX=150` (src/features/shadows.c:26)
- `shb_f1=0 (C zero initialization)` (src/shd_batch.c:77)

## Rules and check status

- D-arch-8: small-shadow blur elimination and conservative receiver scissoring are always on in release once proven safe, with no release toggle. [no check yet]
- D-arch-14: replace the entire stock shadow function (caster + blur + receiver; receivers sample the atlas, no per-shadow copy); LIN_L8 goes in as a format option and is tested on hardware. [no check yet]
- D-geaa-13: atlas overflow is handled by rounds (tiling) before 64x64 demotion or dropping; extra binds are accounted through a maximum-rounds control (`shb_rmax` 4, `shb_rmax_m` 3 on a mirror frame). [no check yet]
More: [All module rules](../../../docs/modules/shadows.md).

## Mechanical flags

- shb_frame_walk: 78 lines, 21 branches (threshold 120 lines / 20 branches)
- 1 buffers with unknown size
- 5 hooks without named containing stock functions
- 4 rules with no check

## Technique

```text
  Stock caster → RT 2 · 128 × 128
  Project volume → padded window-pixel bounds
  Side < 150 px? bypass blur; else RT 2 → RT 3
  Receiver samples RT 2 if skipped, RT 3 otherwise
  Receiver draw chains through o3_sub → stock
```

Facts are conservative static candidates; unknown means unresolved.
