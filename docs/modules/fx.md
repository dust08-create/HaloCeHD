# fx

## Purpose

Reduce unnecessary light shading through conservative scissor bounds (`lgt_rdraw`).
Measure sky visibility and skip covered sky work (`sky_probe`).
Preserve stock appearance while avoiding work outside contributing pixels.
Gate the decal draw (`fx_decal`): skip decals that are hidden, too small for the governor level, or stacked on one spot.

## Owns

`src/asm/43_lights.asm`, `src/asm/46_sky.asm`; light-volume state, sky visibility test grid and legacy scissor calls.
Light paths 0x93C00/0x93DD0 collect BSP through 0x544D0/0x547A0; sky stock draw 0xA26B0 is called at 0x18014C (assembly file headers, patch table).

Decals (#542, S1 of #434, D-arch-131): `src/fx_decal.c` owns the entry `fx_decal` (replaces `occ_decal`; called by `dec_wrap`, 45_occ_glue.asm, hook 0x7C1BF), `dec_box` (the per-decal box cache `dch_*`, 1024 entries, and the box, centre and size: once per decal; meter `DEC_BOX`, inside REST) and `dec_stacked` (the stacking limit, knob `dec_stack` = 2 layers, grid `dec_g*`; meter `GOV_DEC`, governor time, D-arch-126 / D-arch-146). Per decal, in main's order: cached reject, box, occlusion (`occ_dec_test`, culler, meter `CULL_DEC`), governor LOD (reads `gov_dec_lv` / `gov_dec_k2` that gov.c publishes, D-arch-137), stacking. The box cache entry keeps a spare bit `DCH_CUT` for the 4 px cut's hysteresis (S2, D-arch-149), unused now. SIMD: none; after its box a decal costs about 10 scalar operations and packing them gains nothing. The three meters time 1 decal in 8 with exact counts (`PF_LEAF`). Output is unchanged by the split; proof is hardware counters and pictures (the emulator decal checks were deleted in #376).

Files: `src/asm/43_lights.asm`, `src/asm/46_sky.asm`, `src/fx_decal.c`.

## Does NOT own

Shadow receiver scissoring belongs to shadows; shared typed setters belong to HAL.
Governor owns quality reduction decisions; these passes must not duplicate the allocator.

## Entry points and who calls them

Stock light collection/draw hooks enter `lgt_*` and `lgt_rdraw`; sky hooks use `sky_probe` and the existing frame markers.
`rd_any` separates the light path from shadow receiver dispatch (`src/asm/43_lights.asm`, `src/asm/45_occ_glue.asm`).
`dec_wrap` (45_occ_glue.asm) calls `fx_decal`, which calls the culler's `occ_dec_test` (listed in entries.toml).

## Budgets

Release map-linked C symbol bytes: 0 B across 0 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Per-frame GPU work: not documented.

## Rules

- Keep light/sky scissors conservative and route migrated GPU writes through declared ownership regions. [no check yet]

## Design

Scissors must conservatively contain all changed pixels; legacy light triangle/projection work remains assembly (`lgt_volume`, `sphere_scissor`). Sky tests run after opaque geometry and detect tiles retaining far depth, using stock flare state rather than inventing a new arbitrary GPU state sequence (`sky_probe`, `src/asm/46_sky.asm`).
HAL currently has the migrated shadow subset; lights, sky and partial-object scissor writers remain a counted legacy allow-list in `gate rules` (gate/crates/ctx/src/rules.rs `known`). Approved sun behavior preserves stock 480p apparent size at all output resolutions and keeps the target 32-bit; that correction is not documented as implemented here.

## Open questions

Migration of all legacy scissor writers into HAL and hardware proof of sun-size correction remain open.
A per-scene release GPU budget is not documented.
