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
These passes must not duplicate the allocator.

## Entry points and who calls them

Stock light collection/draw hooks enter `lgt_*`, `lgt_diff_begin` (`0x93C06` -> `0x77D80`), and `lgt_rdraw`; late skybox hooks enter `late_sky_begin_early`, `sky_draw_hook`, `sky_zenable_hook`, and `late_sky_draw` (`gm_bsp1e`); async lens-flare visibility hooks enter `flr_update_entry` (`0x80226` -> `0x60460`), `flr_issue_entry` (`gm_bsp1e` -> `0x60560`), and `flr_test_entry` (`0x60684` -> `0x62240`, C-owned stack-XMM ABI trampoline calling `flr_test_c`).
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
Dynamic light scissoring (`src/lights.c`, `#42` / `#1428`): `lsc_enter_c()` runs `lsc_pre_c()`, `lsc_sphere_scissor_c()` (mode 0: sphere tangent box + optional spot/hemisphere octagon cone hull intersection), and `lsc_post_c()` in one C call; `lgt_rdraw_enter_c()` runs receiver triangle clipping (mode 4: 6-plane Sutherland-Hodgman `lsc_clip_poly`, `lsc_box_add` up to 8 tangent boxes, and `scis_multi_c` 8-window NV2A inclusive scissor when summed area < 95% of union). `lsc_pre_c()` applies the full-viewport stock bypass (`g_lgt_near++`, return `3`) to **omni point lights** (Covenant plasma bolts, grenades, muzzle flashes) as well as spot/hemi lights via branchless `lsc_omni_bypass()` whenever the radius is non-positive/NaN, the camera is inside the `+6.25%` (`1.0625f`) padded sphere, or the sphere crosses the near plane (`cz - rp <= 0.0625f` with `cz + rp >= 0`, leaving wholly behind-camera lights to `occ_light` culling). Non-bypassed passes pad `*radius` (`args[1]` for `lsc_sphere_scissor_c` / `0x53630` BSP gather / `occ_light` / `lgt_volume_c`) by `1.0625f` without altering `LIGHT_TAB[+0x34]` shader attenuation. Both `scis_n_c()` and `scis_multi_c()` apply branchless `lsc_clamp_pad_rect()` (doubling vertical guardband by +2 px top/bottom -> `pad_y = 4` vs `2` in `1920x540` `1080I FIELD` `g_res_cur == 7`, strictly clamped to viewport); `scis_n_c()` keeps compact 1-rect pushbuffer updates when `lsc_mused == 0`, and branchlessly expands to all 8 NV2A windows (unused slots = `(0,0,1,1)` filler) whenever `lsc_mused != 0`; `lsc_done_c()` resets on `g_lsc_active | lsc_mused` so stale windows `1..7` from multi-rect / `POPT_LTRI` draws cannot leak without inflating pushbuffer traffic.
Diffuse dynamic-light filtering (`src/lights.c`, `#1427`): `lgt_diff_begin()` hooks `0x93C06` (`environment_diffuse_lights_begin` `0x77D80`), runs the stock setup, and upgrades Stage 2 (`[0x2E3608]+0x0C` `distance_attenuation`) and Stage 3 (`[0x2E3608]+0x1C` `vector_normalization`) `MINFILTER (14)` and `MIPFILTER (15)` from stock `1 (D3DTEXF_POINT)` to `2 (D3DTEXF_LINEAR)` via `0x182800` (matching `0x78770`/`0x769D0`/`0x78660`), eliminating nearest-neighbor voxel blocks on distant/shrunk-radius/1080I FIELD dynamic lights.
Water shader filtering pin (`src/gpu_rs.c`, `#1449`): `tfl_water_draw()` hooks `0x68266` -> `0x64F90` (`water_draw`, `shader_transparent_water`), pinning all 4 water sub-passes (`0x64A20` RT6 ripple gen, base alpha/color, reflection+ripple) at exact stock filtering and `0.0f` global LOD bias so texture filtering rungs never alter water ripples or reflection cubemaps.
Late skybox (`src/late_sky.c`, `#1192`/`#1381`/`#1455`) defers `0xA26B0` in Phase 1 (`gm_sky` -> `late_sky_early_pass()`, preserving animations/lights and running `gown_clrfix()` directly in C) and draws it in Phase 2 (`gm_bsp1e` -> `late_sky_draw()`, after opaque `OBJ`+`BSP1` + `occ_cull` and strictly before `GM_FLR` / `flr_issue_entry`) with `Z_clip == W_clip` clamped directly in `g_vsm` via `gpu_vsc_set()` / `vsm_hook_c()` and `ZENABLE=1, ZWRITE=0, ZFUNC=LESSEQUAL (0x203)` (NV2A 22-bit `rcp(W)` can round `Z/W` 1 LSB below `0x00FFFFFF`, so `EQUAL` drops sky pixels). Open background pixels retain `gown_clrfix()` tile-culled clear with zero stencil. `late_sky_draw()` calls `lsky_gmark_now()` (`GM_LSKY_SLOT0 0x45C..0x45E`) before `GM_FLR` so deferred skybox GPU/CPU time books back into `GM_SKY` (`SKY`), while `flr_issue_entry()` (`src/flare.c`) stamps `osh_gmark_now()` (`GM_OSH_SLOT0 0x460..0x462`) after `0x060560` whenever `[0x1F869C] != 0` so `GM_FLR` measures pure lens flares (`0x060560`) and `0x5B710` object shadows book into dedicated `SHD` (`PF_GPH_OSH` / `PQ_SHD_GPU`).

Late skybox (`src/late_sky.c`, `#1192`/`#1381`/`#1406`) defers `0xA26B0` in Phase 1 (`gm_sky`, preserving animations/lights) and draws it in Phase 2 (`gm_bsp1e`, after opaque `OBJ`+`BSP1`) with `Z_clip == W_clip` clamped directly in `g_vsm` via `gpu_vsc_set()` / `vsm_hook_c()` and `ZENABLE=1, ZWRITE=0, ZFUNC=LESSEQUAL (0x203)` (NV2A 22-bit `rcp(W)` can round `Z/W` 1 LSB below `0x00FFFFFF`, so `EQUAL` drops sky pixels). Zero-stencil hybrid background clear (`#1406`): `late_sky_update_enclosed()` analytically rasterizes the active skybox `modl`'s opaque/alpha-blend (`senv`/`soso`/`sotr`/`schi`/`scex`) triangles onto a `6x16x16` (`1536`-ray, `192 B` stack, `0.00 ms/frame` cached per `(pbc_mapgen, sky_idx)`) cubemap solid-angle bitmask to compute both 4-pi enclosure (`g_sky_enclosed`) and the exact uncovered elevation ceiling `g_sky_gap_max_z` (+half-cell safety margin). Open tile rects from `occ_clear_tiles` whose 4 corners + center lie strictly inside the analytically covered sky cap (`late_sky_rect_in_dome`, sqrt-free) are pruned to `0.00 ms` GPU; any remaining gap rects (or indoor/non-enclosing frames) execute post-opaque, pre-skybox in `late_sky_farz_clr()` (`Z=1.0f`, `ZFUNC=LESSEQUAL`, `ZWRITE=0`, `OCULL=1`, zero stencil, single oversized far-Z triangle fallback if culler tiles are unavailable).
Zero-stall batched lens-flare visibility (`src/flare.c`, `#1213`/`#1459`) replaces stock Halo CE's synchronous per-flare spin-wait (`0x60460 -> 0x63460`) and per-flare `CDevice_KickOff()` (`0x62240 -> 0x63C00 -> 0x181C30`) with a 3-bank NV2A visibility report ring (`flr_ring`, FIXED 12 KB L1 contract, `3 x 340 = 1,020 <= 1,024` slots in `0x000..0x3FF`) and one `push_kick()` per window in `flr_batch_end()`. `#1459` migrated all three flare hooks (`flr_update_entry`, `flr_issue_entry`, `flr_test_entry`) out of `src/asm/40_gpu_timing.asm` into `src/flare.c` and fixed three discrepancies that caused 343 Guilty Spark and world flares to intermittently snap to `*pb = 0` and pulse on camera pan: (1) `flr_bank_ready()` verifies `gown_landed(r->entry)` (`e[3] != 0xFFFFFFFF`) on every GPU entry in the bank (after fast-rejecting on `bk->last_entry`) with a memory barrier before reading `FLR_REP_PASSED(e)` (`e[2]`), eliminating stale-zero `e[2]` reads across 4 KB report-page boundaries when camera pan shifts slot indices; (2) `flr_emit_quad()` arms `gown_report(slot)` after `FLR_D3D_END()` (matching `0x181C30`) and brackets `ZPASS_COUNT_ENABLE=0 + GET_REPORT` with `NV097_WAIT_FOR_IDLE` (`0x0110`) so back-to-back batched queries drain Z-ROP fragments and retire `GET_REPORT` cleanly before the next flare's `CLEAR_REPORT_VALUE` (`0x17C8=1`); (3) `flr_floor_s16()` and `half >= 1.0f` clamping match stock `0x63C00` (`floor()`, not `floor(v + 0.5f)`).
HAL currently has the migrated shadow subset; lights, sky and partial-object scissor writers remain a counted legacy allow-list in the layer flags of the build. Approved sun behavior preserves stock 480p apparent size at all output resolutions and keeps the target 32-bit; that correction is not documented as implemented here.

## Open questions

Migration of all legacy scissor writers into HAL and hardware proof of sun-size correction remain open.
A per-scene release GPU budget is not documented.
