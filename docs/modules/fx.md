# fx

## Purpose

Reduce unnecessary light shading through conservative scissor bounds (`lgt_rdraw`).
Defer skybox rendering behind opaque world geometry via NV2A Early-Z (`src/late_sky.c`).
Preserve stock appearance while avoiding work outside contributing pixels.

## Owns

`src/asm/43_lights.asm`, `src/late_sky.c`; light-volume state, late Early-Z skybox rendering, and legacy scissor calls.
Light paths 0x93C00/0x93DD0 collect BSP through 0x544D0/0x547A0; sky stock draw 0xA26B0 is hooked at 0x18014D (`sky_draw_hook`, retired from `src/asm/46_sky.asm`).

Files: `src/asm/43_lights.asm`, `src/late_sky.c`.

## Does NOT own

Shadow receiver scissoring belongs to shadows; shared typed setters belong to HAL.
Governor owns quality reduction decisions; these passes must not duplicate the allocator.

## Entry points and who calls them

Stock light collection/draw hooks enter `lgt_*` and `lgt_rdraw`; late skybox hooks enter `late_sky_begin_early`, `sky_draw_hook`, `sky_zenable_hook`, and `late_sky_draw` (`gm_bsp1e`).
`rd_any` separates the light path from shadow receiver dispatch (`src/asm/43_lights.asm`, `src/asm/45_occ_glue.asm`).

## Budgets

Release map-linked C symbol bytes: 0 B across 0 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Per-frame GPU work: not documented.

## Rules

- Keep light/sky scissors conservative and route migrated GPU writes through declared ownership regions. [no check yet]
- **No mod stencil usage (`#1382`, `h7 check no-stencil`):** Stencil rejection runs too late on NV2A and Option B stencil seam-clear broke `a30` lower groundbox; all mod rendering must use NV2A Early-Z / depth-based rejection only.
- **Unified GPU shadow (`#1382`, `h7 check gpu-shadow`):** Route all VS constant writes through `gpu_vsc_set()` (`src/gpu_ctx.c`) and RS writes through `GC_SETRS()` so `g_vsm` and D3D shadows stay 1:1 with NV2A hardware across `gpu_preempt` and `gpu_ctx` save/restore.

## Design

Scissors must conservatively contain all changed pixels; legacy light triangle/projection work remains assembly (`lgt_volume`, `sphere_scissor`).
Late skybox (`src/late_sky.c`, `#1192`/`#1381`) defers `0xA26B0` in Phase 1 (`gm_sky`, preserving animations/lights) and draws it in Phase 2 (`gm_bsp1e`, after opaque `OBJ`+`BSP1`) with `Z_clip == W_clip` clamped directly in `g_vsm` via `gpu_vsc_set()` / `vsm_hook_c()` and `ZENABLE=1, ZWRITE=0, ZFUNC=LESSEQUAL (0x203)` (NV2A 22-bit `rcp(W)` can round `Z/W` 1 LSB below `0x00FFFFFF`, so `EQUAL` drops sky pixels). Open background pixels retain `gown_clrfix()` tile-culled clear with zero stencil.
HAL currently has the migrated shadow subset; lights, sky and partial-object scissor writers remain a counted legacy allow-list in the layer flags of the build. Approved sun behavior preserves stock 480p apparent size at all output resolutions and keeps the target 32-bit; that correction is not documented as implemented here.

## Open questions

Migration of all legacy scissor writers into HAL and hardware proof of sun-size correction remain open.
A per-scene release GPU budget is not documented.
