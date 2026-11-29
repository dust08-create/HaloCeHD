# fx

## Purpose

Reduce unnecessary light shading through conservative scissor bounds (`lgt_rdraw`).
Measure sky visibility and skip covered sky work (`sky_probe`).
Preserve stock appearance while avoiding work outside contributing pixels.

## Owns

`src/asm/43_lights.asm`, `src/asm/46_sky.asm`; light-volume state, sky visibility test grid and legacy scissor calls.
Light paths 0x93C00/0x93DD0 collect BSP through 0x544D0/0x547A0; sky stock draw 0xA26B0 is called at 0x18014C (assembly file headers, patch table).

Files: `src/asm/43_lights.asm`, `src/asm/46_sky.asm`.

## Does NOT own

Shadow receiver scissoring belongs to shadows; shared typed setters belong to HAL.
Governor owns quality reduction decisions; these passes must not duplicate the allocator.

## Entry points and who calls them

Stock light collection/draw hooks enter `lgt_*` and `lgt_rdraw`; sky hooks use `sky_probe` and the existing frame markers.
`rd_any` separates the light path from shadow receiver dispatch (`src/asm/43_lights.asm`, `src/asm/45_occ_glue.asm`).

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
