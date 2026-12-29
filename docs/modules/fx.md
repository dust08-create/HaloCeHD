# fx

## Purpose

Reduce unnecessary light shading through conservative scissor bounds (`lgt_rdraw`).
Defer skybox rendering behind opaque world geometry via NV2A Early-Z (`src/late_sky.c`).
Preserve stock appearance while avoiding work outside contributing pixels.

## Owns

`src/lights.c`, `src/asm/43_lights.asm`, `src/late_sky.c`, `src/flare.c`; light-volume state, conservative light scissoring, late Early-Z skybox rendering, and legacy scissor calls.
Light paths 0x93C00/0x93DD0 collect BSP through 0x544D0/0x547A0; sky stock draw 0xA26B0 is hooked at 0x18014D (`sky_draw_hook`, retired from `src/asm/46_sky.asm`).

Files: `src/lights.c`, `src/asm/43_lights.asm`, `src/late_sky.c`, `src/flare.c`.

## Does NOT own

Shadow receiver scissoring belongs to shadows; shared typed setters belong to HAL.
Governor owns quality reduction decisions; these passes must not duplicate the allocator.

## Entry points and who calls them

Stock light collection/draw hooks enter `lgt_*`, `lgt_diff_begin` (`0x93C06` -> `0x77D80`), and `lgt_rdraw`; late skybox hooks enter `late_sky_begin_early`, `sky_draw_hook`, `sky_zenable_hook`, and `late_sky_draw` (`gm_bsp1e`).
`rd_any` separates the light path from shadow receiver dispatch (`src/asm/43_lights.asm`, `src/asm/45_occ_glue.asm`).

## Budgets

Release map-linked C symbol bytes: 0 B across 0 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Per-frame GPU work: not documented.

## Rules

- Keep light/sky scissors conservative and route migrated GPU writes through declared ownership regions. [no check yet]
- **No mod stencil usage (`#1382`, `h7 check no-stencil`):** Stencil rejection runs too late on NV2A and Option B stencil seam-clear broke `a30` lower groundbox; all mod rendering must use NV2A Early-Z / depth-based rejection only.
- **Unified GPU shadow (`#1382`, `h7 check gpu-shadow`):** Route all VS constant writes through `gpu_vsc_set()` (`src/gpu_ctx.c`) and RS writes through `GC_SETRS()` so `g_vsm` and D3D shadows stay 1:1 with NV2A hardware across `gpu_preempt` and `gpu_ctx` save/restore.

## Design

Scissors must conservatively contain all changed pixels; all light sphere/cone projection, receiver triangle clipping, and NV2A multi-rect scissor logic now lives in `src/lights.c` (`#1428`, retiring legacy `sphere_scissor` from `src/asm/45_occ_glue.asm` and keeping only minimal register-preserving trampolines in `src/asm/43_lights.asm`).
Dynamic light scissoring (`src/lights.c`, `#42` / `#1428`): `lsc_enter_c()` runs `lsc_pre_c()`, `lsc_sphere_scissor_c()` (mode 0: sphere tangent box + optional spot/hemisphere octagon cone hull intersection), and `lsc_post_c()` in one C call; `lgt_rdraw_enter_c()` runs receiver triangle clipping (mode 4: 6-plane Sutherland-Hodgman `lsc_clip_poly`, `lsc_box_add` up to 8 tangent boxes, and `scis_multi_c` 8-window NV2A inclusive scissor when summed area < 95% of union). `lsc_pre_c()` applies the full-viewport stock bypass (`g_lgt_near++`, return `3`) to **omni point lights** (Covenant plasma bolts, grenades, muzzle flashes) as well as spot/hemi lights via branchless `lsc_omni_bypass()` whenever the radius is non-positive/NaN, the camera is inside the `+6.25%` (`1.0625f`) padded sphere, or the sphere crosses the near plane (`cz - rp <= 0.0625f` with `cz + rp >= 0`, leaving wholly behind-camera lights to `occ_light` culling) while applying `g_gov_rs` before `near_bypass` so approaching a light never pops its radius back to `1.0x`. Non-bypassed passes pad `*radius` (`args[1]` for `lsc_sphere_scissor_c` / `0x53630` BSP gather / `occ_light` / `lgt_volume_c`) by `1.0625f` without altering `LIGHT_TAB[+0x34]` shader attenuation. Both `scis_n_c()` and `scis_multi_c()` apply branchless `lsc_clamp_pad_rect()` (doubling vertical guardband by +2 px top/bottom -> `pad_y = 4` vs `2` in `1920x540` `1080I FIELD` `g_res_cur == 7`, strictly clamped to viewport); `scis_n_c()` keeps compact 1-rect pushbuffer updates when `lsc_mused == 0`, and branchlessly expands to all 8 NV2A windows (unused slots = `(0,0,1,1)` filler) whenever `lsc_mused != 0`; `lsc_done_c()` resets on `g_lsc_active | lsc_mused` so stale windows `1..7` from multi-rect / `POPT_LTRI` draws cannot leak without inflating pushbuffer traffic.
Diffuse dynamic-light filtering (`src/lights.c`, `#1427`): `lgt_diff_begin()` hooks `0x93C06` (`environment_diffuse_lights_begin` `0x77D80`), runs the stock setup, and upgrades Stage 2 (`[0x2E3608]+0x0C` `distance_attenuation`) and Stage 3 (`[0x2E3608]+0x1C` `vector_normalization`) `MINFILTER (14)` and `MIPFILTER (15)` from stock `1 (D3DTEXF_POINT)` to `2 (D3DTEXF_LINEAR)` via `0x182800` (matching `0x78770`/`0x769D0`/`0x78660`), eliminating nearest-neighbor voxel blocks on distant/shrunk-radius/1080I FIELD dynamic lights.
Water shader filtering pin (`src/gpu_rs.c`, `#1449`): `tfl_water_draw()` hooks `0x68266` -> `0x64F90` (`water_draw`, `shader_transparent_water`), pinning all 4 water sub-passes (`0x64A20` RT6 ripple gen, base alpha/color, reflection+ripple) at exact stock filtering and `0.0f` global LOD bias so `GL_TFILT` adaptive rungs never bounce water ripples or reflection cubemaps.
Late skybox (`src/late_sky.c`, `#1192`/`#1381`) defers `0xA26B0` in Phase 1 (`gm_sky`, preserving animations/lights) and draws it in Phase 2 (`gm_bsp1e`, after opaque `OBJ`+`BSP1`) with `Z_clip == W_clip` clamped directly in `g_vsm` via `gpu_vsc_set()` / `vsm_hook_c()` and `ZENABLE=1, ZWRITE=0, ZFUNC=LESSEQUAL (0x203)` (NV2A 22-bit `rcp(W)` can round `Z/W` 1 LSB below `0x00FFFFFF`, so `EQUAL` drops sky pixels). Open background pixels retain `gown_clrfix()` tile-culled clear with zero stencil.
HAL currently has the migrated shadow subset; lights, sky and partial-object scissor writers remain a counted legacy allow-list in the layer flags of the build. Approved sun behavior preserves stock 480p apparent size at all output resolutions and keeps the target 32-bit; that correction is not documented as implemented here.

## Open questions

Migration of all legacy scissor writers into HAL and hardware proof of sun-size correction remain open.
A per-scene release GPU budget is not documented.
