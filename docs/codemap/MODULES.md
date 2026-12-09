# Modules (generated; source candidates, not a compiler proof)



Reads/writes are lexical candidates; pointer arguments conservatively count as writes. Indirect calls, macros,

local shadowing and aliases can hide accesses.

Machine-local linker maps intentionally excluded for reproducibility.



## src/asm/00_header.asm
PART 0  HEADER

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): none observed
- Calls modules: none observed
- Called by modules: none observed
- Reads (candidate): none observed
- Writes (candidate, includes pointer arguments): none observed
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

## src/asm/10_core_hooks.asm
PART 1  CORE HOOKS

- Exports / asm entry labels (source candidates): `cinematic_title_hook`, `cold_boot_handler`, `element_wrapper`, `hud_draw_hook`, `install_cinematic_title_hook`, `install_cold_boot_handler`, `install_element_hook`, `install_loading_hook`, `install_mem_handler_patch`, `install_meter_hook`, `install_postgame_text_hook`, `install_render_quad_hook`, `install_scope_text_suppress`, `install_text_uv_hook`, `install_widget_hook`, `kernel_init`, `loading_screen_wrapper`, `mem_handler_replacement`, `meter_wrapper`, `patch_mem_limit_signature`, `postgame_stats_wrapper`, `render_quad_hook`, `resolve_kernel_exports`, `scope_text_gate`, `smc_reset_polled`, `sweep_uv_hook`, `sweep_uv_scaled`, `text_uv_inset_hook`, `widget_scale_entry`
- Exported data (source candidates): `hud_vp_restore`
- Calls modules: `src/asm/11_patch_table.asm`, `src/asm/20_menu.asm`, `src/asm/30_res_modes.asm`, `src/asm/35_hybrid_480w.asm`, `src/asm/45_occ_glue.asm`, `src/asm/51_fb_pool.asm`, `src/asm/60_debug_tools.asm`, `src/asm/70_crash.asm`, `src/asm/80_data.asm`, `src/dev/62_telem.asm`, `src/dev/mem64.c`, `src/dev/telem.c`, `src/fb_pool.c`, `src/gpu_hybrid.c`
- Called by modules: `src/dev/62_telem.asm`
- Reads (candidate): `dv_img`, `element_return_addr`, `element_return_value`, `element_saved_bounds_0`, `element_saved_bounds_1`, `g_hd`, `g_hy_active`, `g_res_H`, `g_res_UIw`, `g_res_cur`, `g_res_xoff`, `g_uv_inset_on`, `g_uv_inset_u`, `g_uv_inset_v`, `hud_vp_restore`, `loading_saved_bounds_0`, `loading_saved_bounds_1`, `loading_scale`, `loading_wrapper_ret`, `loading_x_off`, `meter_return_addr`, `meter_return_value`, `meter_saved_bounds_0`, `meter_saved_bounds_1`, `postgame_saved_bounds_0`, `postgame_saved_bounds_1`, `ptr_HalReturnToFirmware`, `ptr_HalWriteSMBusValue`, `ptr_MmAllocateContiguous`, `saved_bounds_0`, `saved_bounds_1`, `scale_factor`, `scale_x`, `scaled_title_bounds`, `x_offset`
- Writes (candidate, includes pointer arguments): `dv_img`, `element_return_addr`, `element_return_value`, `element_saved_bounds_0`, `element_saved_bounds_1`, `g_hrtf_orig`, `g_m64_fb`, `loading_saved_bounds_0`, `loading_saved_bounds_1`, `loading_wrapper_ret`, `meter_return_addr`, `meter_return_value`, `meter_saved_bounds_0`, `meter_saved_bounds_1`, `postgame_saved_bounds_0`, `postgame_saved_bounds_1`, `ptr_HalReturnToFirmware`, `ptr_HalWriteSMBusValue`, `ptr_MmAllocateContiguous`, `ptr_MmQueryStatistics`, `ptr_NtClose`, `ptr_NtCreateFile`, `ptr_NtReadFile`, `ptr_NtWriteFile`, `saved_bounds_0`, `saved_bounds_1`, `scaled_title_bounds`
- Address references (indirect access unknown): `g_ini_buf`, `h`, `viewport_full`, `viewport_loading`, `viewport_scaled`, `viewport_sniper`, `viewport_sniper_numbers`
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/10_core_hooks.asm"]
  n1["src/asm/11_patch_table.asm"]
  n0 --> n1
  n2["src/asm/20_menu.asm"]
  n0 --> n2
  n3["src/asm/30_res_modes.asm"]
  n0 --> n3
  n4["src/asm/35_hybrid_480w.asm"]
  n0 --> n4
  n5["src/asm/45_occ_glue.asm"]
  n0 --> n5
  n6["src/asm/51_fb_pool.asm"]
  n0 --> n6
  n7["src/asm/60_debug_tools.asm"]
  n0 --> n7
  n8["src/asm/70_crash.asm"]
  n0 --> n8
  n9["src/asm/80_data.asm"]
  n0 --> n9
  n10["src/dev/62_telem.asm"]
  n0 --> n10
  n10 --> n0
  n11["src/dev/mem64.c"]
  n0 --> n11
  n12["src/dev/telem.c"]
  n0 --> n12
  n13["src/fb_pool.c"]
  n0 --> n13
  n14["src/gpu_hybrid.c"]
  n0 --> n14
```

## src/asm/11_patch_table.asm
STATIC PATCH TABLE

- Exports / asm entry labels (source candidates): `apply_static_patches`, `static_patch_table`
- Exported data (source candidates): none observed
- Calls modules: none observed
- Called by modules: `src/asm/10_core_hooks.asm`
- Reads (candidate): `static_patch_mismatches`
- Writes (candidate, includes pointer arguments): `static_patch_mismatches`
- Address references (indirect access unknown): `g_sun_hx`
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/asm/11_patch_table.asm"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
```

## src/asm/20_menu.asm
PART 2  MOD OPTIONS MENU

- Exports / asm entry labels (source candidates): `gdi2_dispatch`, `mod_menu_boot_init`, `mod_opts_save`, `ui_map_load_hook`
- Exported data (source candidates): `ui_map_load_ret`
- Calls modules: `src/asm/30_res_modes.asm`, `src/asm/60_debug_tools.asm`, `src/playtest/64_playtest.asm`, `src/ui_inject.c`, `src/ui_menu.c`
- Called by modules: `src/asm/10_core_hooks.asm`
- Reads (candidate): `hg_hold`, `pbc_mapgen`, `ui_map_load_ret`
- Writes (candidate, includes pointer arguments): `g_ini_dirty`, `hg_hold`, `pbc_mapgen`, `st_font_map`, `ui_map_load_ret`
- Address references (indirect access unknown): `ms_ss`, `res_modes`
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/asm/20_menu.asm"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
  n2["src/asm/30_res_modes.asm"]
  n0 --> n2
  n3["src/asm/60_debug_tools.asm"]
  n0 --> n3
  n4["src/playtest/64_playtest.asm"]
  n0 --> n4
  n5["src/ui_inject.c"]
  n0 --> n5
  n6["src/ui_menu.c"]
  n0 --> n6
```

## src/asm/30_res_modes.asm
PART 3  DISPLAY & RENDER

- Exports / asm entry labels (source candidates): `aa_copy_hook`, `res_apply_sites`, `res_boot_init`, `res_compute`, `res_request_for_map`, `res_site_table`, `res_site_value`
- Exported data (source candidates): `aa_copy_p1`, `aa_copy_ret`, `g_ana`, `g_bbscale_x`, `g_bbscale_y`, `g_boot_pp`, `g_cur_flags`, `g_cur_physH`, `g_cur_physW`, `g_hd`, `g_ir`, `g_ir_flip`, `g_ovl_fr`, `g_ovl_iss`, `g_ovl_t0`, `g_ovl_w0`, `g_pp`, `g_req_msaa`, `g_res_343`, `g_res_H`, `g_res_UIw`, `g_res_W`, `g_res_bbcount`, `g_res_caps`, `g_res_fallbacks`, `g_res_flags`, `g_res_forced`, `g_res_last_hr`, `g_res_ms`, `g_res_msidx`, `g_res_physH`, `g_res_physW`, `g_res_pitchW`, `g_res_site_mismatch`, `g_res_switches`, `g_res_tmp`, `g_res_xoff`, `g_uv_inset_on`, `g_uv_inset_u`, `g_uv_inset_v`, `k_0_15`, `k_0_45`, `k_0_5`, `k_0_99`, `k_1_01`, `k_343_u`, `k_343_v`, `ms_samples`, `ms_ss`, `ms_types` (+3; see source)
- Calls modules: `src/asm/33_dyn_res.asm`, `src/asm/70_crash.asm`, `src/ui_opts.c`
- Called by modules: `src/asm/10_core_hooks.asm`, `src/asm/20_menu.asm`, `src/asm/32_res_switch.asm`, `src/asm/33_dyn_res.asm`, `src/asm/51_fb_pool.asm`, `src/dev/62_telem.asm`
- Reads (candidate): `aa_copy_p1`, `aa_copy_ret`, `constants_vec23_2x`, `g_aa1x_pres`, `g_ana`, `g_bbscale_x`, `g_bbscale_y`, `g_force_plain`, `g_hd`, `g_ir`, `g_ir_flip`, `g_loading_override`, `g_req_msaa`, `g_res_H`, `g_res_UIw`, `g_res_W`, `g_res_flags`, `g_res_forced`, `g_res_ms`, `g_res_physH`, `g_res_physW`, `g_res_pitchW`, `g_res_site_mismatch`, `g_res_tmp`, `g_res_xoff`, `g_seam_force`, `g_seam_on`, `g_uv_inset_u`, `g_uv_inset_v`, `k_0_15`, `k_0_45`, `k_0_5`, `k_0_99`, `k_1_01`, `k_343_u`, `k_343_v`, `loading_scale`, `loading_x_off`, `ms_ss`, `ms_types`, `res_modes`, `scale_factor`, `scale_x`, `set_filter`, `x_offset`
- Writes (candidate, includes pointer arguments): `aa_copy_p1`, `aa_copy_ret`, `g_ana`, `g_ana_1mik`, `g_ana_ik`, `g_ana_k`, `g_hd`, `g_ir`, `g_loading_req`, `g_req_msaa`, `g_res_343`, `g_res_H`, `g_res_UIw`, `g_res_W`, `g_res_bbcount`, `g_res_caps`, `g_res_flags`, `g_res_forced`, `g_res_ms`, `g_res_msidx`, `g_res_pending`, `g_res_physH`, `g_res_physW`, `g_res_pitchW`, `g_res_site_mismatch`, `g_res_tmp`, `g_res_xoff`, `g_seam_menu`, `g_sun_hx`, `g_uv_inset_on`, `g_uv_inset_u`, `g_uv_inset_v`, `viewport_full`, `viewport_loading`, `viewport_phys`, `viewport_scaled`, `viewport_sniper`, `viewport_sniper_numbers`
- Address references (indirect access unknown): `ok`, `res_modes`
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/30_res_modes.asm"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
  n2["src/asm/20_menu.asm"]
  n2 --> n0
  n3["src/asm/32_res_switch.asm"]
  n3 --> n0
  n4["src/asm/33_dyn_res.asm"]
  n0 --> n4
  n4 --> n0
  n5["src/asm/51_fb_pool.asm"]
  n5 --> n0
  n6["src/asm/70_crash.asm"]
  n0 --> n6
  n7["src/dev/62_telem.asm"]
  n7 --> n0
  n8["src/ui_opts.c"]
  n0 --> n8
```

## src/asm/31_present_pacing.asm
createdevice_hook:

- Exports / asm entry labels (source candidates): `createdevice_hook`, `dbg_overlay_late`, `ip_render_wrap`, `ip_tick_wrap`, `late_upscale`, `present_hook`, `vbl_hook`, `vsync_apply`
- Exported data (source candidates): `g_ip_low`, `g_late_up`, `g_pffix`, `g_pw_wait`, `g_vbl_lim`, `g_vbl_per`, `g_vbl_tsc`, `ip_alloc_failed`, `ip_ret`, `ipm_t`, `present_ret`
- Calls modules: `src/asm/32_res_switch.asm`, `src/asm/33_dyn_res.asm`, `src/asm/34_msaa_resolve.asm`, `src/asm/35_hybrid_480w.asm`, `src/asm/40_gpu_timing.asm`, `src/asm/45_occ_glue.asm`, `src/asm/49_gpu_markers.asm`, `src/asm/51_fb_pool.asm`, `src/asm/60_debug_tools.asm`, `src/asm/61_stats.asm`, `src/dev/62_telem.asm`, `src/dev/camo.c`, `src/dev/dv_mem.c`, `src/gpu_arena.c`, `src/gpu_hybrid.c`, `src/gpu_res.c`, `src/gpu_resolve.c`, `src/gpu_span.c`, `src/interp.c`, `src/playtest/64_playtest.asm`, `src/shd_batch.c`
- Called by modules: none observed
- Reads (candidate): `g_boot_pp`, `g_cap_state`, `g_cur_physH`, `g_gcal`, `g_hd`, `g_hy_active`, `g_ip_low`, `g_ir`, `g_late_up`, `g_loading_seen`, `g_ovl_t0`, `g_ovl_w0`, `g_pffix`, `g_pp`, `g_res_cur`, `g_res_pending`, `g_resolve_frame_n`, `g_vbl_lim`, `g_vbl_tsc`, `g_wait_run`, `gov_cyc_ip`, `gpass_on`, `ip_alloc_failed`, `ip_prev`, `ip_ret`, `ipm_t`, `present_ret`, `set_fps`, `set_pstats`, `set_vsync`
- Writes (candidate, includes pointer arguments): `g_aa1x_pres`, `g_ir`, `g_late_up`, `g_ovl_fr`, `g_ovl_t0`, `g_ovl_w0`, `g_pw_wait`, `g_res_pending`, `g_resolve_frame_n`, `g_resolve_last_n`, `g_resolve_push`, `g_st_x1`, `g_tl_late`, `g_vbl_lim`, `g_vbl_per`, `g_vbl_tsc`, `gov_cyc_ip`, `ip_alloc_failed`, `ip_aux`, `ip_low`, `ip_on`, `ip_pffix`, `ip_pool`, `ip_pool_n`, `ip_prev`, `ip_ret`, `ip_save`, `ip_save_n`, `ip_svl`, `ipm_t`, `present_ret`
- Address references (indirect access unknown): `ab_slots`, `g_boot_pp`, `viewport_full`
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/31_present_pacing.asm"]
  n1["src/asm/32_res_switch.asm"]
  n0 --> n1
  n2["src/asm/33_dyn_res.asm"]
  n0 --> n2
  n3["src/asm/34_msaa_resolve.asm"]
  n0 --> n3
  n4["src/asm/35_hybrid_480w.asm"]
  n0 --> n4
  n5["src/asm/40_gpu_timing.asm"]
  n0 --> n5
  n6["src/asm/45_occ_glue.asm"]
  n0 --> n6
  n7["src/asm/49_gpu_markers.asm"]
  n0 --> n7
  n8["src/asm/51_fb_pool.asm"]
  n0 --> n8
  n9["src/asm/60_debug_tools.asm"]
  n0 --> n9
  n10["src/asm/61_stats.asm"]
  n0 --> n10
  n11["src/dev/62_telem.asm"]
  n0 --> n11
  n12["src/dev/camo.c"]
  n0 --> n12
  n13["src/dev/dv_mem.c"]
  n0 --> n13
  n14["src/gpu_arena.c"]
  n0 --> n14
  n15["src/gpu_hybrid.c"]
  n0 --> n15
  n16["src/gpu_res.c"]
  n0 --> n16
  n17["src/gpu_resolve.c"]
  n0 --> n17
  n18["src/gpu_span.c"]
  n0 --> n18
  n19["src/interp.c"]
  n0 --> n19
  n20["src/playtest/64_playtest.asm"]
  n0 --> n20
  n21["src/shd_batch.c"]
  n0 --> n21
```

## src/asm/32_res_switch.asm
res_switch: EAX = effective mode

- Exports / asm entry labels (source candidates): `res_gpu_idle`, `res_halo_apply`, `res_switch`
- Exported data (source candidates): `g_cur_dynH`, `g_cur_dynmax`, `g_force_reset`, `g_halo_noq`, `g_res_depth_desc`, `g_res_did_reset`, `g_res_switch_mode`
- Calls modules: `src/asm/30_res_modes.asm`, `src/asm/33_dyn_res.asm`, `src/asm/34_msaa_resolve.asm`, `src/asm/35_hybrid_480w.asm`, `src/asm/51_fb_pool.asm`, `src/asm/70_crash.asm`, `src/gpu_arena.c`, `src/gpu_hybrid.c`, `src/gpu_own.c`, `src/gpu_resolve.c`
- Called by modules: `src/asm/31_present_pacing.asm`, `src/asm/33_dyn_res.asm`
- Reads (candidate): `arena_app`, `arena_on`, `g_cur_bbcount`, `g_cur_dynH`, `g_cur_dynmax`, `g_cur_flags`, `g_cur_ms`, `g_cur_physH`, `g_cur_physW`, `g_dyn_H`, `g_dyn_maxH`, `g_force_reset`, `g_halo_noq`, `g_hy_va`, `g_ir`, `g_pp`, `g_res_H`, `g_res_W`, `g_res_bbcount`, `g_res_cur`, `g_res_depth_desc`, `g_res_did_reset`, `g_res_fallbacks`, `g_res_flags`, `g_res_last_hr`, `g_res_ms`, `g_res_physH`, `g_res_physW`, `g_res_switch_mode`, `g_res_switches`, `g_res_tmp`, `g_resolve_surf`, `g_resolve_va`
- Writes (candidate, includes pointer arguments): `g_cur_bbcount`, `g_cur_dynH`, `g_cur_dynmax`, `g_cur_flags`, `g_cur_ms`, `g_cur_physH`, `g_cur_physW`, `g_force_reset`, `g_pp`, `g_req_msaa`, `g_res_cur`, `g_res_depth_desc`, `g_res_did_reset`, `g_res_fallbacks`, `g_res_last_hr`, `g_res_pending`, `g_res_pitchW`, `g_res_switch_mode`, `g_res_switches`, `g_res_tmp`
- Address references (indirect access unknown): `g_boot_pp`
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/32_res_switch.asm"]
  n1["src/asm/30_res_modes.asm"]
  n0 --> n1
  n2["src/asm/31_present_pacing.asm"]
  n2 --> n0
  n3["src/asm/33_dyn_res.asm"]
  n0 --> n3
  n3 --> n0
  n4["src/asm/34_msaa_resolve.asm"]
  n0 --> n4
  n5["src/asm/35_hybrid_480w.asm"]
  n0 --> n5
  n6["src/asm/51_fb_pool.asm"]
  n0 --> n6
  n7["src/asm/70_crash.asm"]
  n0 --> n7
  n8["src/gpu_arena.c"]
  n0 --> n8
  n9["src/gpu_hybrid.c"]
  n0 --> n9
  n10["src/gpu_own.c"]
  n0 --> n10
  n11["src/gpu_resolve.c"]
  n0 --> n11
```

## src/asm/33_dyn_res.asm
DYNAMIC RESOLUTION . Mode 6 = 480P WIDE's hybrid path with a variable

- Exports / asm entry labels (source candidates): `clear_front_buffers`, `dyn_clock`, `dyn_request`, `dyn_set_level`, `dyn_test_shot`, `dyn_test_step`, `dyn_tick`, `dyn_write_mode`, `quarter_resize`, `tsc_calibrate`
- Exported data (source candidates): `dyn_max_tab`, `dyn_min_tab`, `g_cal_t0`, `g_cal_tsc0`, `g_dyn_H`, `g_dyn_bad`, `g_dyn_changes`, `g_dyn_ema`, `g_dyn_fps`, `g_dyn_gdiv`, `g_dyn_good`, `g_dyn_hitch`, `g_dyn_last`, `g_dyn_maxH`, `g_dyn_minH`, `g_dyn_n`, `g_dyn_probe`, `g_dyn_since`, `g_dyn_skip`, `g_dyn_sum`, `g_dyn_tcount`, `g_dyn_test`, `g_dyn_tsc`, `g_dyn_tseq`, `g_dyn_up_wait`, `g_dyn_valid`, `g_dyn_win`, `g_fps_acc`, `k_dyn_drop`
- Calls modules: `src/asm/30_res_modes.asm`, `src/asm/32_res_switch.asm`, `src/asm/60_debug_tools.asm`
- Called by modules: `src/asm/30_res_modes.asm`, `src/asm/31_present_pacing.asm`, `src/asm/32_res_switch.asm`, `src/asm/42_gov_glue_ab.asm`, `src/asm/60_debug_tools.asm`
- Reads (candidate): `dyn_max_tab`, `dyn_min_tab`, `g_cal_t0`, `g_cal_tsc0`, `g_dyn_H`, `g_dyn_changes`, `g_dyn_force`, `g_dyn_fps`, `g_dyn_gdiv`, `g_dyn_good`, `g_dyn_maxH`, `g_dyn_minH`, `g_dyn_n`, `g_dyn_probe`, `g_dyn_skip`, `g_dyn_sum`, `g_dyn_tcount`, `g_dyn_test`, `g_dyn_tsc`, `g_dyn_tseq`, `g_dyn_up_wait`, `g_dyn_valid`, `g_dyn_win`, `g_gov_en`, `g_hy_active`, `g_loading_override`, `g_res_H`, `g_res_W`, `g_res_cur`, `g_res_pending`, `g_res_tmp`, `gov_gpu_lim`, `gov_gpu_med`, `gov_policy`, `gov_res_cut_ok`, `set_dyn`, `set_dyn_max`, `set_dyn_min`, `set_fps`
- Writes (candidate, includes pointer arguments): `g_cal_t0`, `g_cal_tsc0`, `g_cur_dynH`, `g_dyn_H`, `g_dyn_changes`, `g_dyn_ema`, `g_dyn_good`, `g_dyn_maxH`, `g_dyn_n`, `g_dyn_probe`, `g_dyn_skip`, `g_dyn_sum`, `g_dyn_tcount`, `g_dyn_tsc`, `g_dyn_tseq`, `g_dyn_up_wait`, `g_dyn_valid`, `g_dyn_win`, `g_halo_noq`, `g_res_tmp`, `g_resolve_push`, `gov_res_cut_ok`, `res_mode_dyn`, `set_vsync`
- Address references (indirect access unknown): `dyn_max_tab`, `n`, `own`
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/33_dyn_res.asm"]
  n1["src/asm/30_res_modes.asm"]
  n0 --> n1
  n1 --> n0
  n2["src/asm/31_present_pacing.asm"]
  n2 --> n0
  n3["src/asm/32_res_switch.asm"]
  n0 --> n3
  n3 --> n0
  n4["src/asm/42_gov_glue_ab.asm"]
  n4 --> n0
  n5["src/asm/60_debug_tools.asm"]
  n0 --> n5
  n5 --> n0
```

## src/asm/34_msaa_resolve.asm
MSAA RESOLVE FOR SCREEN EFFECTS

- Exports / asm entry labels (source candidates): `aa1x_alloc`, `aa1x_present`, `gown_ab`, `gown_ae`, `msaa_resolve`, `resolve_alloc`, `screen_tex_hook`, `vis_result_hook`
- Exported data (source candidates): none observed
- Calls modules: `src/asm/70_crash.asm`, `src/dev/62_telem.asm`, `src/gpu_own.c`, `src/gpu_resolve.c`
- Called by modules: `src/asm/31_present_pacing.asm`, `src/asm/32_res_switch.asm`
- Reads (candidate): `g_aa1x_on`, `g_ir`, `g_pp`, `g_res_H`, `g_res_W`, `g_resolve_push`, `g_resolve_va`
- Writes (candidate, includes pointer arguments): `g_zoom_mask`
- Address references (indirect access unknown): `cx`, `g_aa1x_en`, `g_aa1x_on`, `g_aa1x_pres`, `g_aa1x_surf`, `g_aa1x_va`, `g_resolve_count`, `g_resolve_frame_n`, `g_resolve_last_n`, `g_resolve_push`, `g_resolve_state`, `g_resolve_va`, `g_vis_dbg_exp`, `g_vis_dbg_raw`, `g_vis_div`, `g_vis_force`, `g_vis_late`, `g_vis_late_l`, `g_vsk`, `g_wait_run`
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/34_msaa_resolve.asm"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
  n2["src/asm/32_res_switch.asm"]
  n2 --> n0
  n3["src/asm/70_crash.asm"]
  n0 --> n3
  n4["src/dev/62_telem.asm"]
  n0 --> n4
  n5["src/gpu_own.c"]
  n0 --> n5
  n6["src/gpu_resolve.c"]
  n0 --> n6
```

## src/asm/35_hybrid_480w.asm
480P WIDE HYBRID  - "Riddick style": the 3D view renders at 854x480

- Exports / asm entry labels (source candidates): `cine_overlay_hook`, `flare_ana_hook`, `hy_rtt_begin`, `hy_rtt_present`, `hy_upscale`, `hybrid_alloc`, `hybrid_begin`, `hybrid_end`, `hybrid_free`, `sun_ray_stub`, `vp_halo_hook`
- Exported data (source candidates): none observed
- Calls modules: `src/asm/45_occ_glue.asm`, `src/gpu_hybrid.c`
- Called by modules: `src/asm/10_core_hooks.asm`, `src/asm/31_present_pacing.asm`, `src/asm/32_res_switch.asm`, `src/asm/40_gpu_timing.asm`
- Reads (candidate): `g_ana`, `g_ana_k`, `g_flare_s`, `g_hy_active`, `g_hy_ok`, `g_hy_va`, `g_ir`, `g_res_H`, `g_res_W`, `g_rtt_on`, `g_vp_on`
- Writes (candidate, includes pointer arguments): `g_flare_s`
- Address references (indirect access unknown): `at`, `g_bbscale_x`, `g_bbscale_y`, `g_ir`, `g_pp`, `g_res_H`, `g_res_W`, `g_res_physH`, `g_res_physW`, `res_modes`, `viewport_full`, `viewport_loading`, `viewport_scaled`, `viewport_sniper`, `viewport_sniper_numbers`
- Frame phases (call reachability, conditional): `GM_PRESENT`, `GM_WB`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/35_hybrid_480w.asm"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
  n2["src/asm/31_present_pacing.asm"]
  n2 --> n0
  n3["src/asm/32_res_switch.asm"]
  n3 --> n0
  n4["src/asm/40_gpu_timing.asm"]
  n4 --> n0
  n5["src/asm/45_occ_glue.asm"]
  n0 --> n5
  n6["src/gpu_hybrid.c"]
  n0 --> n6
```

## src/asm/36_tex_filter.asm
TEXTURE FILTER (ANTI-ALIASING page): CALL 0x1862B0 @0x187366 (D3D's

- Exports / asm entry labels (source candidates): `settex_hook`, `tex_filter_hook`, `tf_eligible`
- Exported data (source candidates): none observed
- Calls modules: none observed
- Called by modules: none observed
- Reads (candidate): `g_tf_elig`, `set_texfilt`, `tf_aniso`
- Writes (candidate, includes pointer arguments): `g_tf_elig`
- Address references (indirect access unknown): `g_tf_save`, `n`, `ok`
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

## src/asm/40_gpu_timing.asm
GPU TIMING (PERF STATS overlay)

- Exports / asm entry labels (source candidates): `cv0_p0`, `gm_bsp1`, `gm_bsp1e`, `gm_bspe`, `gm_common`, `gm_dc1`, `gm_dc2`, `gm_fog`, `gm_lgt`, `gm_lmap`, `gm_obj`, `gm_p2`, `gm_p3`, `gm_p4`, `gm_p6`, `gm_post`, `gm_prep`, `gm_shd`, `gm_sky`, `gm_spl`, `gm_tr1`, `gm_tr2`, `gm_trs`, `gm_wat`, `gm_wb`, `hyb_p0`, `nup_hook`, `scope_wrap`, `t0d_pr`, `t0d_rw`, `vsm_hook`
- Exported data (source candidates): `g_xs_cull`, `g_xs_upsc`, `xs_c0`, `xs_w0`
- Calls modules: `src/asm/35_hybrid_480w.asm`, `src/asm/41_clear.asm`, `src/asm/45_occ_glue.asm`, `src/asm/46_sky.asm`, `src/asm/49_gpu_markers.asm`, `src/dev/62_telem.asm`, `src/dev/burst.c`, `src/dev/gocc.c`, `src/dev/gpu_pass.c`, `src/dev/occ_hyb.c`, `src/gpu_arena.c`, `src/gpu_hybrid.c`, `src/gpu_own.c`, `src/gpu_resolve.c`
- Called by modules: `src/asm/31_present_pacing.asm`
- Reads (candidate): `arena_act`, `burst_hook`, `g_c36`, `g_gcal`, `g_nup`, `g_res_H`, `g_res_W`, `g_res_pending`, `g_resolve_va`, `g_seam_on`, `g_vsm_inf`, `gocc_stage`, `gpass_on`, `hyb_on`, `set_pstats`, `t163_on`
- Writes (candidate, includes pointer arguments): `g_c36`, `g_nup`, `g_vsm_inf`, `g_wb_flag`
- Address references (indirect access unknown): `g_xs_cull`, `n`
- Frame phases (call reachability, conditional): `GM_BSP1`, `GM_DC1`, `GM_DC2`, `GM_FLR`, `GM_FOG`, `GM_FXP`, `GM_LGT`, `GM_OBJ`, `GM_P1`, `GM_P2`, `GM_P3`, `GM_P4`, `GM_P6`, `GM_POST`, `GM_PREP`, `GM_PRESENT`, `GM_SCOPEA`, `GM_SCOPEB`, `GM_SHD`, `GM_SKY`, `GM_SPL`, `GM_TR1`, `GM_TR2`, `GM_TRS`, `GM_WAT`, `GM_WB`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PREP` marker: src/asm/40_gpu_timing.asm:31
  - `GM_OBJ` marker: src/asm/40_gpu_timing.asm:32
  - `GM_BSP1` marker: src/asm/40_gpu_timing.asm:33
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_LGT` marker: src/asm/40_gpu_timing.asm:35
  - `GM_DC1` marker: src/asm/40_gpu_timing.asm:36
  - `GM_SHD` marker: src/asm/40_gpu_timing.asm:37
  - `GM_DC2` marker: src/asm/40_gpu_timing.asm:38
  - `GM_SPL` marker: src/asm/40_gpu_timing.asm:39
  - `GM_P1` marker: src/asm/40_gpu_timing.asm:40
  - `GM_P2` marker: src/asm/40_gpu_timing.asm:41
  - `GM_P3` marker: src/asm/40_gpu_timing.asm:42
  - `GM_P4` marker: src/asm/40_gpu_timing.asm:43
  - `GM_TRS` marker: src/asm/40_gpu_timing.asm:44
  - `GM_P6` marker: src/asm/40_gpu_timing.asm:45
  - `GM_FXP` marker: src/asm/40_gpu_timing.asm:46
  - `GM_TR1` marker: src/asm/40_gpu_timing.asm:47
  - `GM_WAT` marker: src/asm/40_gpu_timing.asm:48
  - `GM_TR2` marker: src/asm/40_gpu_timing.asm:49
  - `GM_FOG` marker: src/asm/40_gpu_timing.asm:50
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_SCOPEA` marker: src/asm/40_gpu_timing.asm:52
  - `GM_SCOPEB` marker: src/asm/40_gpu_timing.asm:53
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/40_gpu_timing.asm"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
  n2["src/asm/35_hybrid_480w.asm"]
  n0 --> n2
  n3["src/asm/41_clear.asm"]
  n0 --> n3
  n4["src/asm/45_occ_glue.asm"]
  n0 --> n4
  n5["src/asm/46_sky.asm"]
  n0 --> n5
  n6["src/asm/49_gpu_markers.asm"]
  n0 --> n6
  n7["src/dev/62_telem.asm"]
  n0 --> n7
  n8["src/dev/burst.c"]
  n0 --> n8
  n9["src/dev/gocc.c"]
  n0 --> n9
  n10["src/dev/gpu_pass.c"]
  n0 --> n10
  n11["src/dev/occ_hyb.c"]
  n0 --> n11
  n12["src/gpu_arena.c"]
  n0 --> n12
  n13["src/gpu_hybrid.c"]
  n0 --> n13
  n14["src/gpu_own.c"]
  n0 --> n14
  n15["src/gpu_resolve.c"]
  n0 --> n15
```

## src/asm/41_clear.asm
Colour clear of the main target (#592, D-arch-157/167): the decision is C (gpu_own.c gown_clr_hook / gown_clrfix).

- Exports / asm entry labels (source candidates): `clr_fix`, `clr_hook`, `popts_hotkey`
- Exported data (source candidates): none observed
- Calls modules: `src/asm/42_gov_glue_ab.asm`, `src/asm/45_occ_glue.asm`, `src/asm/60_debug_tools.asm`, `src/gpu_own.c`, `src/occ_cull.c`, `src/pf_ov.c`
- Called by modules: `src/asm/40_gpu_timing.asm`, `src/asm/60_debug_tools.asm`
- Reads (candidate): `ab_slots`, `g_cap_state`, `g_clr_n`, `g_clr_skip`, `g_popts_last`, `g_wb_flag`, `gown_clr_pend`, `set_popts`
- Writes (candidate, includes pointer arguments): `cm_req`, `g_clr_n`, `g_clr_skip`, `g_ini_dirty`, `g_popts_last`, `g_popts_on`, `g_wb_flag`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/41_clear.asm"]
  n1["src/asm/40_gpu_timing.asm"]
  n1 --> n0
  n2["src/asm/42_gov_glue_ab.asm"]
  n0 --> n2
  n3["src/asm/45_occ_glue.asm"]
  n0 --> n3
  n4["src/asm/60_debug_tools.asm"]
  n0 --> n4
  n4 --> n0
  n5["src/gpu_own.c"]
  n0 --> n5
  n6["src/occ_cull.c"]
  n0 --> n6
  n7["src/pf_ov.c"]
  n0 --> n7
```

## src/asm/42_gov_glue_ab.asm
GOVERNOR (PERF OPTIMIZATIONS on): per-frame CPU time from the TSC.

- Exports / asm entry labels (source candidates): `gov_step`, `gov_tick`, `popts_update`, `stats_rec_free`, `stats_tier`
- Exported data (source candidates): `ab_slots`, `g_clip_frame`, `g_clr_last_n`, `g_clr_last_s`, `g_clr_n`, `g_clr_skip`, `g_cpu_bound`, `g_dyn_force`, `g_gm_cheap`, `g_gm_cheap_set`, `g_gm_cyc`, `g_gm_kick`, `g_gm_samp`, `g_gm_t0`, `g_gmark`, `g_gov_en`, `g_gov_lv`, `g_gov_rs`, `g_gpu_fr_us`, `g_gw_gpu`, `g_popts_dis`, `g_popts_eff`, `g_popts_last`, `g_popts_mask`, `g_popts_on`, `g_wait_all`, `g_wb_flag`, `gov_busy`, `gov_cap`, `gov_clip_budget`, `gov_cpu_tsc`, `gov_dev_fr`, `gov_ema`, `gov_gw_prev`, `gov_t`, `gov_tmp`, `gov_wl`, `k_gov_100`, `s_ab_gov`, `s_ab_outl`
- Calls modules: `src/asm/33_dyn_res.asm`, `src/asm/45_occ_glue.asm`, `src/dev/dv_mem.c`, `src/gov.c`, `src/pf.h`, `src/pf_ov.c`
- Called by modules: `src/asm/41_clear.asm`, `src/asm/60_debug_tools.asm`
- Reads (candidate): `g_dyn_H`, `g_dyn_force`, `g_dyn_maxH`, `g_dyn_minH`, `g_dyn_test`, `g_gm_cheap_set`, `g_gm_samp`, `g_gm_sel`, `g_gmark`, `g_gov_en`, `g_gov_lv`, `g_gov_rs`, `g_gpu_fr_us`, `g_gw_gpu`, `g_lgt_last_us`, `g_lgt_live`, `g_lgt_mr`, `g_loading_override`, `g_ovl_fr`, `g_popts_eff`, `g_popts_mask`, `g_popts_on`, `g_res_cur`, `g_res_pending`, `g_wait_all`, `gov_allow`, `gov_busy`, `gov_cap`, `gov_cpu_tsc`, `gov_dev_fr`, `gov_ema`, `gov_gw_prev`, `gov_lv`, `gov_res_steps`, `gov_t`, `gov_tmp`, `gov_wl`, `k_gov_100`, `occ_rec`, `set_fps`, `set_pstats`
- Writes (candidate, includes pointer arguments): `g_clip_frame`, `g_cpu_bound`, `g_gm_cheap`, `g_gm_samp`, `g_gm_sel`, `g_gov_lv`, `g_popts_eff`, `g_xs_cull`, `g_xs_upsc`, `gov_busy`, `gov_clip_budget`, `gov_dev_fr`, `gov_ema`, `gov_meter`, `gov_res_H`, `gov_res_maxH`, `gov_tmp`, `gov_wl`, `occ_rec_on`, `pf_wait`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/42_gov_glue_ab.asm"]
  n1["src/asm/33_dyn_res.asm"]
  n0 --> n1
  n2["src/asm/41_clear.asm"]
  n2 --> n0
  n3["src/asm/45_occ_glue.asm"]
  n0 --> n3
  n4["src/asm/60_debug_tools.asm"]
  n4 --> n0
  n5["src/dev/dv_mem.c"]
  n0 --> n5
  n6["src/gov.c"]
  n0 --> n6
  n7["src/pf.h"]
  n0 --> n7
  n8["src/pf_ov.c"]
  n0 --> n8
```

## src/asm/43_lights.asm
A1: scissor the dynamic light passes. dynamic lights 0x93C00 and

- Exports / asm entry labels (source candidates): `lgt_rdraw`, `lgt_volume`, `lsc_544d0`, `lsc_547a0`, `lsc_common`, `scis_n`
- Exported data (source candidates): none observed
- Calls modules: `src/asm/45_occ_glue.asm`, `src/occ_tests.c`
- Called by modules: `src/asm/45_occ_glue.asm`, `src/asm/46_sky.asm`
- Reads (candidate): `g_clip_frame`, `g_cpu_bound`, `g_gov_lv`, `g_gov_rs`, `g_lgt_live`, `g_lgt_near`, `g_lgt_nst`, `g_lgt_skipd`, `g_lgt_tcyc`, `g_lgt_tn`, `g_lsc_active`, `g_lsc_cone`, `g_popts_eff`, `gov_clip_budget`, `gov_oarea`, `gov_omni`, `gov_sarea`, `k_hemi_max`, `k_lgt_back`, `k_lgt_m`, `k_lgt_near2`, `k_lsc_eps`, `lsc_ck0`, `lsc_cone_e`, `lsc_csin`, `lsc_cu`, `lsc_cv`, `lsc_lc`, `lsc_lr`, `lsc_lst`, `lsc_ltab`, `lsc_mused`, `lsc_oact`, `lsc_omni`, `lsc_rect`, `lsc_rent`, `lsc_rsave`, `lsc_t0`, `lsc_tcur`, `lsc_tskip`, `lsc_vact`, `lsc_vrect`, `occ_valid`
- Writes (candidate, includes pointer arguments): `g_clip_frame`, `g_lgt_cur`, `g_lgt_skipd`, `g_lgt_tcyc`, `g_lgt_tn`, `g_lsc_active`, `gov_oarea`, `gov_omni`, `lsc_box`, `lsc_ck0`, `lsc_lc`, `lsc_lr`, `lsc_lst`, `lsc_oact`, `lsc_omni`, `lsc_rent`, `lsc_rsave`, `lsc_sbuf`, `lsc_t0`, `lsc_tcur`, `lsc_tidx`, `lsc_tn`, `lsc_tskip`, `lsc_tstr`, `lsc_tvb`, `lsc_vact`
- Address references (indirect access unknown): `ar`, `fl`, `k_lgt_axes`, `lsc_lst`, `lsc_vrect`, `n`, `ok`, `on`, `sk`
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/asm/43_lights.asm"]
  n1["src/asm/45_occ_glue.asm"]
  n0 --> n1
  n1 --> n0
  n2["src/asm/46_sky.asm"]
  n2 --> n0
  n3["src/occ_tests.c"]
  n0 --> n3
```

## src/asm/45_occ_glue.asm
CPU OCCLUSION BUFFER (measurement; FULL stats + BACK+R3): src/occ.c.

- Exports / asm entry labels (source candidates): `bsp_collect`, `dec_wrap`, `ea_ath`, `ea_blh`, `fp_arm`, `fp_fwd`, `fp_wpn`, `fx_sub`, `fx_wrap`, `ip_mark`, `mdl_ctx`, `o2_bsp1`, `o2_sub`, `o3_sub`, `obj_draw`, `obj_grp`, `obj_sortw`, `obj_wrap`, `occ_active`, `occ_cb`, `occ_collect`, `occ_cull`, `occ_depth`, `occ_fhook`, `occ_finish`, `occ_nop`, `occ_pub`, `occ_src_cpu`, `occ_src_gpu`, `occ_vbdesc`, `occ_xrest`, `occ_xsave`, `part_wrap`, `ptl_s0`, `rd_any`, `scen_begin`, `scen_end`, `seam_bsp_stub`, `shd_pre`, `sphere_scissor`
- Exported data (source candidates): `dec_res`, `fx_res`, `fxs_part`, `g_fp_src`, `g_fx_exp`, `g_in_obj`, `g_lgt_cur`, `g_lgt_last_k`, `g_lgt_last_m`, `g_lgt_last_n`, `g_lgt_last_t`, `g_lgt_last_us`, `g_lgt_live`, `g_lgt_mr`, `g_lgt_multi`, `g_lgt_near`, `g_lgt_nst`, `g_lgt_skipd`, `g_lgt_tc`, `g_lgt_tcyc`, `g_lgt_tn`, `g_lsc_active`, `g_lsc_calls`, `g_lsc_cone`, `g_lsc_cov`, `g_lsc_hemi`, `g_lsc_last_c`, `g_lsc_last_k`, `g_lsc_last_n`, `g_lsc_sc`, `g_mdl_ctx`, `g_obj_n1`, `g_oc_n`, `g_oc_sum`, `g_occ_early`, `g_occ_mm_l`, `k_box_edges`, `k_cone_edges`, `k_cone_k`, `k_cone_m`, `k_cone_oct`, `k_cone_vert`, `k_cone_zc`, `k_half_pi`, `k_hemi_max`, `k_lgt_axes`, `k_lgt_back`, `k_lgt_m`, `k_lgt_near2`, `k_lsc_1` (+106; see source)
- Calls modules: `src/asm/43_lights.asm`, `src/dev/dv_mem.c`, `src/dev/ea_skin.c`, `src/dev/gocc.c`, `src/dev/occ_hyb.c`, `src/fb_pool.c`, `src/occ.c`, `src/occ_cull.c`, `src/occ_level.c`, `src/occ_objects.c`, `src/occ_scenery.c`, `src/occ_tests.c`, `src/seam.c`, `src/seam_model.c`
- Called by modules: `src/asm/10_core_hooks.asm`, `src/asm/31_present_pacing.asm`, `src/asm/35_hybrid_480w.asm`, `src/asm/40_gpu_timing.asm`, `src/asm/41_clear.asm`, `src/asm/42_gov_glue_ab.asm`, `src/asm/43_lights.asm`, `src/asm/46_sky.asm`, `src/asm/49_gpu_markers.asm`, `src/asm/51_fb_pool.asm`, `src/asm/53_cpu_levers.asm`, `src/asm/60_debug_tools.asm`, `src/asm/70_crash.asm`, `src/dev/62_telem.asm`, `src/dev/63_tick_study.asm`, `src/playtest/64_playtest.asm`, `src/stock/thunks_shadows.asm`
- Reads (candidate): `dec_res`, `ea_act`, `ea_cur`, `ea_ovr`, `ea_skin`, `ea_st`, `fx_res`, `fxs_part`, `g_fp_src`, `g_fx_exp`, `g_in_obj`, `g_lgt_cur`, `g_lgt_mr`, `g_lgt_multi`, `g_lgt_tc`, `g_lgt_tn`, `g_lsc_active`, `g_lsc_calls`, `g_lsc_cone`, `g_lsc_cov`, `g_lsc_hemi`, `g_lsc_sc`, `g_mdl_ctx`, `g_obj_n1`, `g_oc_n`, `g_oc_sum`, `g_occ_early`, `g_occ_mm_l`, `g_occ_on`, `g_popts_eff`, `g_popts_on`, `g_seam_menu`, `g_seam_on`, `g_tl_burn`, `g_vis_late`, `gocc_copy`, `gocc_cva`, `gocc_stage`, `gocc_va`, `gov_occ_path`, `gov_shd_lv`, `ip_frame`, `ip_seen`, `k_cone_k`, `k_cone_m`, `k_cone_oct`, `k_cone_vert`, `k_cone_zc`, `k_half_pi`, `k_hemi_max`, `k_lsc_1`, `k_lsc_2`, `k_lsc_eps`, `k_lsc_m1`, `k_lsc_znear`, `lsc_bnd`, `lsc_box`, `lsc_bx0`, `lsc_bx1`, `lsc_by0` (+96; see source)
- Writes (candidate, includes pointer arguments): `dec_res`, `ea_cur`, `ea_ovr`, `ea_st`, `fx_res`, `fxs_part`, `g_fp_src`, `g_in_obj`, `g_lgt_multi`, `g_lgt_tc`, `g_lgt_tn`, `g_lsc_active`, `g_lsc_calls`, `g_lsc_cone`, `g_lsc_cov`, `g_lsc_hemi`, `g_lsc_sc`, `g_mdl_ctx`, `g_obj_n1`, `g_oc_n`, `g_oc_sum`, `g_occ_early`, `g_occ_mm_l`, `g_vis_late`, `g_vis_late_l`, `gocc_copy`, `gocc_cva`, `gocc_va`, `lsc_bnd`, `lsc_bx0`, `lsc_bx1`, `lsc_by0`, `lsc_by1`, `lsc_cn`, `lsc_cs`, `lsc_cu`, `lsc_cx0`, `lsc_cx1`, `lsc_cy0`, `lsc_cy1`, `lsc_fp`, `lsc_marea`, `lsc_mb`, `lsc_mbest`, `lsc_mbi`, `lsc_mbj`, `lsc_mi`, `lsc_mn`, `lsc_mused`, `lsc_pn`, `lsc_po`, `lsc_rad`, `lsc_rr`, `lsc_ss`, `lsc_tedge`, `lsc_ti`, `lsc_tmp`, `lsc_tskip`, `lsc_tx0`, `lsc_tx1` (+33; see source)
- Address references (indirect access unknown): `b`, `cx`, `k`, `k_box_edges`, `k_cone_edges`, `lsc_ltab`, `lsc_pa`, `lsc_pb`, `lsc_rect`, `mn`, `obj_rc`, `pre`, `sk`
- Frame phases (call reachability, conditional): `GM_FLR`, `GM_LGT`, `GM_POST`, `GM_PRESENT`, `GM_SKY`, `GM_WB`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_LGT` marker: src/asm/40_gpu_timing.asm:35
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/45_occ_glue.asm"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
  n2["src/asm/31_present_pacing.asm"]
  n2 --> n0
  n3["src/asm/35_hybrid_480w.asm"]
  n3 --> n0
  n4["src/asm/40_gpu_timing.asm"]
  n4 --> n0
  n5["src/asm/41_clear.asm"]
  n5 --> n0
  n6["src/asm/42_gov_glue_ab.asm"]
  n6 --> n0
  n7["src/asm/43_lights.asm"]
  n0 --> n7
  n7 --> n0
  n8["src/asm/46_sky.asm"]
  n8 --> n0
  n9["src/asm/49_gpu_markers.asm"]
  n9 --> n0
  n10["src/asm/51_fb_pool.asm"]
  n10 --> n0
  n11["src/asm/53_cpu_levers.asm"]
  n11 --> n0
  n12["src/asm/60_debug_tools.asm"]
  n12 --> n0
  n13["src/asm/70_crash.asm"]
  n13 --> n0
  n14["src/dev/62_telem.asm"]
  n14 --> n0
  n15["src/dev/63_tick_study.asm"]
  n15 --> n0
  n16["src/dev/dv_mem.c"]
  n0 --> n16
  n17["src/dev/ea_skin.c"]
  n0 --> n17
  n18["src/dev/gocc.c"]
  n0 --> n18
  n19["src/dev/occ_hyb.c"]
  n0 --> n19
  n20["src/fb_pool.c"]
  n0 --> n20
  n21["src/occ.c"]
  n0 --> n21
  n22["src/occ_cull.c"]
  n0 --> n22
  n23["src/occ_level.c"]
  n0 --> n23
  n24["src/occ_objects.c"]
  n0 --> n24
```
Diagram shows 24 neighbours; lists above include more.

## src/asm/46_sky.asm
A4 SKY TILES: render_sky 0x17FCC0 draws the sky model (CALL

- Exports / asm entry labels (source candidates): `sky_build_rects`, `sky_decide`, `sky_draw_hook`, `sky_probe`
- Exported data (source candidates): `g_sky_last_c`, `g_sky_last_p`, `g_sky_last_r`, `g_sky_last_s`, `g_sky_nrect`, `g_sky_nrect_p0`, `g_sky_pend`, `g_sky_probes`, `g_sky_scissored`, `g_sky_skip_now`, `g_sky_skipped`, `g_sky_streak`, `g_sky_tiles`, `g_sky_wait`, `occ_sky_rc`, `occ_sky_res`, `sky_c0`, `sky_c1`, `sky_cnt`, `sky_h`, `sky_need`, `sky_quad`, `sky_qx0`, `sky_qx1`, `sky_qy0`, `sky_qy1`, `sky_rects`, `sky_tmp`, `sky_ts`, `sky_vis`, `sky_w`, `sky_zero`
- Calls modules: `src/asm/43_lights.asm`, `src/asm/45_occ_glue.asm`, `src/occ_tests.c`
- Called by modules: `src/asm/40_gpu_timing.asm`
- Reads (candidate): `g_occ_on`, `g_popts_eff`, `g_sky_nrect`, `g_sky_pend`, `g_sky_probes`, `g_sky_scissored`, `g_sky_skip_now`, `g_sky_skipped`, `g_sky_streak`, `g_sky_wait`, `occ_sky_res`, `occ_valid`, `sky_c0`, `sky_c1`, `sky_cnt`, `sky_h`, `sky_need`, `sky_quad`, `sky_tmp`, `sky_vis`, `sky_w`
- Writes (candidate, includes pointer arguments): `g_sky_nrect`, `g_sky_nrect_p0`, `g_sky_pend`, `g_sky_probes`, `g_sky_scissored`, `g_sky_skip_now`, `g_sky_skipped`, `g_sky_streak`, `g_sky_tiles`, `g_sky_wait`, `lsc_mused`, `occ_sky_res`, `sky_c0`, `sky_c1`, `sky_h`, `sky_need`, `sky_qx0`, `sky_qx1`, `sky_qy0`, `sky_qy1`, `sky_tmp`, `sky_vis`, `sky_w`
- Address references (indirect access unknown): `occ_sky_rc`, `sc`, `sky_rects`, `sky_ts`, `v`
- Frame phases (call reachability, conditional): `GM_FLR`, `GM_WB`
- Ownership regions (ids do not imply order): `GOR_SKY=22 at src/gpu_own.c:54`
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34

```mermaid
flowchart LR
  n0["src/asm/46_sky.asm"]
  n1["src/asm/40_gpu_timing.asm"]
  n1 --> n0
  n2["src/asm/43_lights.asm"]
  n0 --> n2
  n3["src/asm/45_occ_glue.asm"]
  n0 --> n3
  n4["src/occ_tests.c"]
  n0 --> n4
```

## src/asm/47_waits_limiter.asm
LOAD stats: CPU time spent blocked per frame, by cause.

- Exports / asm entry labels (source candidates): `gw_book`, `ld_bot`, `ld_frame`, `ld_slp`, `ld_vbl`, `lim_wrap`, `w10_end`, `w10_spin`, `w3_spin`
- Exported data (source candidates): `g_gw_w10`, `g_gw_w3`, `g_ld_frame`, `g_ld_gpu`, `g_ld_n`, `g_lm_us`, `ld_cap`, `ld_dev_prev`, `ld_prev`, `ld_vbl_t0`, `lim_s0`, `lim_t0`, `w10_on`, `w10_t0`, `w3_t0`
- Calls modules: `src/asm/49_gpu_markers.asm`, `src/dev/62_telem.asm`
- Called by modules: `src/asm/49_gpu_markers.asm`
- Reads (candidate): `dev_total`, `g_gw_gpu`, `g_gw_w10`, `g_gw_w3`, `g_ld_frame`, `g_ld_gpu`, `g_ld_n`, `g_pw_wait`, `g_wait_all`, `g_wait_run`, `ld_cap`, `ld_prev`, `ld_vbl_t0`, `lim_s0`, `lim_t0`, `set_pstats`, `w10_on`, `w10_t0`, `w3_t0`
- Writes (candidate, includes pointer arguments): `g_gw_gpu`, `g_gw_w10`, `g_gw_w3`, `g_ld_frame`, `g_ld_gpu`, `g_ld_n`, `g_pw_wait`, `g_wait_all`, `g_wait_run`, `ld_cap`, `ld_dev_prev`, `ld_prev`, `ld_vbl_t0`, `lim_s0`, `lim_t0`, `w10_on`, `w10_t0`, `w3_t0`
- Address references (indirect access unknown): `on`
- Frame phases (call reachability, conditional): `GM_LGT`, `GM_PRESENT`, `GM_SKY`, `GM_WB`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_LGT` marker: src/asm/40_gpu_timing.asm:35
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/47_waits_limiter.asm"]
  n1["src/asm/49_gpu_markers.asm"]
  n0 --> n1
  n1 --> n0
  n2["src/dev/62_telem.asm"]
  n0 --> n2
```

## src/asm/48_alpha_test.asm
A2 ALPHA TEST for blended draws (exact): a fragment whose alpha

- Exports / asm entry labels (source candidates): `at_flush`, `at_restore`
- Exported data (source candidates): `g_at_forced`
- Calls modules: none observed
- Called by modules: none observed
- Reads (candidate): `g_at_forced`, `g_popts_eff`
- Writes (candidate, includes pointer arguments): `g_at_forced`
- Address references (indirect access unknown): `d`
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

## src/asm/49_gpu_markers.asm
ovl_gmark:

- Exports / asm entry labels (source candidates): `gcal_feed`, `gns_us`, `gpu_frame`, `gpu_mark`, `hy_gmark`, `lm_gmark`, `ovl_gmark`, `pp_gmark`
- Exported data (source candidates): `g_gcal`, `g_gm_mask`, `g_gm_sel`, `g_gm_set`, `g_gm_tsc`, `g_gm_wts`, `g_gt_cprev`, `g_gt_frames`, `g_gt_prev`, `g_hy_iss`, `g_hy_te`, `g_hy_ts0`, `g_lm_iss`, `g_lm_ts`, `g_lm_tsc`, `g_pp_iss`, `g_tf_elig`, `g_tf_save`, `g_wait_run`, `gcal_c`, `gcal_g`, `gm_set_names`, `gm_sets`, `gt_cnt`, `gt_issued`, `gt_tpu`, `gt_ts`, `gt_tsa`, `gt_tsc`, `gt_wts`, `hy_c0`, `hy_open`, `hy_w0`, `s_gms0`, `s_gms1`, `s_gms2`, `s_gms3`, `s_gms4`, `s_gms5`, `s_gms6`, `tf_aniso`
- Calls modules: `src/asm/45_occ_glue.asm`, `src/asm/47_waits_limiter.asm`, `src/dev/62_telem.asm`, `src/gov.c`, `src/gpu_own.c`
- Called by modules: `src/asm/31_present_pacing.asm`, `src/asm/40_gpu_timing.asm`, `src/asm/47_waits_limiter.asm`
- Reads (candidate): `g_clr_n`, `g_clr_skip`, `g_gcal`, `g_gm_cheap`, `g_gm_cyc`, `g_gm_kick`, `g_gm_mask`, `g_gm_sel`, `g_gm_set`, `g_gm_t0`, `g_gm_tsc`, `g_gm_wts`, `g_gmark`, `g_gpu_fr_us`, `g_gt_cprev`, `g_gt_frames`, `g_gt_prev`, `g_hy_iss`, `g_hy_te`, `g_hy_ts0`, `g_lgt_last_t`, `g_lgt_last_us`, `g_lgt_multi`, `g_lgt_near`, `g_lgt_skipd`, `g_lgt_tc`, `g_lgt_tcyc`, `g_lgt_tn`, `g_lm_iss`, `g_lm_ts`, `g_lm_tsc`, `g_lm_us`, `g_lsc_cone`, `g_lsc_cov`, `g_lsc_sc`, `g_ovl_iss`, `g_pp_iss`, `g_sky_nrect_p0`, `g_sky_probes`, `g_sky_scissored`, `g_sky_skipped`, `g_wait_run`, `g_xs_cull`, `g_xs_upsc`, `gcal_c`, `gcal_g`, `gm_sets`, `gov_gpu_busy_last`, `gov_gpu_meas`, `gov_hy_us`, `gov_pp_us`, `gown_ck`, `gt_issued`, `gt_tpu`, `gt_ts`, `gt_tsa`, `gt_tsc`, `gt_wts`, `hy_c0`, `hy_open` (+4; see source)
- Writes (candidate, includes pointer arguments): `g_clr_last_n`, `g_clr_last_s`, `g_clr_n`, `g_clr_skip`, `g_gcal`, `g_gm_cyc`, `g_gm_mask`, `g_gm_t0`, `g_gm_tsc`, `g_gm_wts`, `g_gt_frames`, `g_hy_iss`, `g_hy_te`, `g_lgt_last_k`, `g_lgt_last_m`, `g_lgt_last_n`, `g_lm_iss`, `g_lm_ts`, `g_lm_tsc`, `g_lm_us`, `g_lsc_calls`, `g_lsc_last_c`, `g_lsc_last_k`, `g_lsc_last_n`, `g_ovl_iss`, `g_pp_iss`, `g_sky_last_c`, `g_sky_last_p`, `g_sky_last_r`, `g_sky_last_s`, `g_wait_run`, `g_xs_upsc`, `gcal_c`, `gcal_g`, `gov_gm_c`, `gov_gm_g`, `gov_gm_mask`, `gov_gpu_span_last`, `gov_hy_us`, `gov_lm_c`, `gov_lm_g`, `gov_lm_ok`, `gov_ovl_us`, `gov_ph`, `gov_ph_new`, `gov_pp_us`, `gown_ck`, `gt_issued`, `gt_tsa`, `gt_tsc`, `gt_wts`, `hy_c0`, `hy_open`, `hy_w0`, `pf_gph_cpu`, `pf_gph_us`, `tl_dc_phase`
- Address references (indirect access unknown): `b`, `gt_cnt`, `n`, `on`, `tf_aniso`
- Frame phases (call reachability, conditional): `GM_BSP1`, `GM_DC1`, `GM_DC2`, `GM_FLR`, `GM_FOG`, `GM_FXP`, `GM_LGT`, `GM_OBJ`, `GM_P1`, `GM_P2`, `GM_P3`, `GM_P4`, `GM_P6`, `GM_POST`, `GM_PREP`, `GM_PRESENT`, `GM_SCOPEA`, `GM_SCOPEB`, `GM_SHD`, `GM_SKY`, `GM_SPL`, `GM_TR1`, `GM_TR2`, `GM_TRS`, `GM_WAT`, `GM_WB`
- Ownership regions (ids do not imply order): `GOR_MARK=5 at src/gpu_own.c:42`
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PREP` marker: src/asm/40_gpu_timing.asm:31
  - `GM_OBJ` marker: src/asm/40_gpu_timing.asm:32
  - `GM_BSP1` marker: src/asm/40_gpu_timing.asm:33
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_LGT` marker: src/asm/40_gpu_timing.asm:35
  - `GM_DC1` marker: src/asm/40_gpu_timing.asm:36
  - `GM_SHD` marker: src/asm/40_gpu_timing.asm:37
  - `GM_DC2` marker: src/asm/40_gpu_timing.asm:38
  - `GM_SPL` marker: src/asm/40_gpu_timing.asm:39
  - `GM_P1` marker: src/asm/40_gpu_timing.asm:40
  - `GM_P2` marker: src/asm/40_gpu_timing.asm:41
  - `GM_P3` marker: src/asm/40_gpu_timing.asm:42
  - `GM_P4` marker: src/asm/40_gpu_timing.asm:43
  - `GM_TRS` marker: src/asm/40_gpu_timing.asm:44
  - `GM_P6` marker: src/asm/40_gpu_timing.asm:45
  - `GM_FXP` marker: src/asm/40_gpu_timing.asm:46
  - `GM_TR1` marker: src/asm/40_gpu_timing.asm:47
  - `GM_WAT` marker: src/asm/40_gpu_timing.asm:48
  - `GM_TR2` marker: src/asm/40_gpu_timing.asm:49
  - `GM_FOG` marker: src/asm/40_gpu_timing.asm:50
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_SCOPEA` marker: src/asm/40_gpu_timing.asm:52
  - `GM_SCOPEB` marker: src/asm/40_gpu_timing.asm:53
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/49_gpu_markers.asm"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
  n2["src/asm/40_gpu_timing.asm"]
  n2 --> n0
  n3["src/asm/45_occ_glue.asm"]
  n0 --> n3
  n4["src/asm/47_waits_limiter.asm"]
  n0 --> n4
  n4 --> n0
  n5["src/dev/62_telem.asm"]
  n0 --> n5
  n6["src/gov.c"]
  n0 --> n6
  n7["src/gpu_own.c"]
  n0 --> n7
```

## src/asm/50_zoom.asm
zoom_vsc_hook:

- Exports / asm entry labels (source candidates): `zoom_mask_bind1`, `zoom_mask_bind2`, `zoom_mask_bind3`, `zoom_mask_bind4`, `zoom_vsc_hook`
- Exported data (source candidates): `g_ana_1mik`, `g_ana_ik`, `g_ana_k`, `g_flare_s`, `g_sun_hx`, `g_zoom_mask`
- Calls modules: none observed
- Called by modules: none observed
- Reads (candidate): `g_ana_ik`, `g_res_H`, `g_res_W`, `g_res_cur`, `g_res_physH`, `g_res_physW`, `g_zoom_mask`, `k_0_5`
- Writes (candidate, includes pointer arguments): `g_zoom_mask`
- Address references (indirect access unknown): `n`, `v`
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

## src/asm/51_fb_pool.asm
FRAME BUFFER POOL / RESOLUTION STATE: the C side (#397, D-arch-118)

- Exports / asm entry labels (source candidates): `gsurf_mode_switch_free`, `loading_override_present`, `loading_override_tick`
- Exported data (source candidates): none observed
- Calls modules: `src/asm/30_res_modes.asm`, `src/asm/45_occ_glue.asm`, `src/asm/70_crash.asm`, `src/gpu_res.c`, `src/gpu_surf.c`
- Called by modules: `src/asm/10_core_hooks.asm`, `src/asm/31_present_pacing.asm`, `src/asm/32_res_switch.asm`
- Reads (candidate): `g_loading_seen`
- Writes (candidate, includes pointer arguments): `g_pt_loading`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/51_fb_pool.asm"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
  n2["src/asm/30_res_modes.asm"]
  n0 --> n2
  n3["src/asm/31_present_pacing.asm"]
  n3 --> n0
  n4["src/asm/32_res_switch.asm"]
  n4 --> n0
  n5["src/asm/45_occ_glue.asm"]
  n0 --> n5
  n6["src/asm/70_crash.asm"]
  n0 --> n6
  n7["src/gpu_res.c"]
  n0 --> n7
  n8["src/gpu_surf.c"]
  n0 --> n8
```

## src/asm/52_cbsp.asm
---------------------------------------------------------------------------

- Exports / asm entry labels (source candidates): `cbsp_node`, `cbsp_sph`
- Exported data (source candidates): `k_cbsp_sign`
- Calls modules: none observed
- Called by modules: none observed
- Reads (candidate): `cbsp_sse`, `k_cbsp_sign`
- Writes (candidate, includes pointer arguments): none observed
- Address references (indirect access unknown): `b`
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

## src/asm/53_cpu_levers.asm
---------------------------------------------------------------------------

- Exports / asm entry labels (source candidates): `aip_wrap`, `att_wrap`, `div_hook`, `nmx_wrap`, `obi_wrap`, `pbj_getfix`, `pf_loop`, `ptl_new_wrap`, `ptl_upd_wrap`, `rm_lod_wrap`
- Exported data (source candidates): `aip_skip`, `aip_t0`, `att_h`, `att_skip`, `att_t0`, `g_pf_dist`, `nmx_t0`, `pbc_alloc_failed`, `pbc_call`, `ptl_c3`, `ptl_ctr`, `ptl_skipped`, `ptlu_t`
- Calls modules: `src/asm/45_occ_glue.asm`, `src/occ_pbj.c`, `src/tick.c`
- Called by modules: `src/dev/62_telem.asm`
- Reads (candidate): `aip_skip`, `aip_t0`, `att_h`, `att_skip`, `att_t0`, `g_pf_dist`, `gov_cs_ptl`, `gov_cyc_ptl`, `gov_lod_k`, `nmx_t0`, `pbc_alloc_failed`, `pbc_call`, `pbc_on`, `pbc_pool`, `ptl_c3`, `ptl_ctr`, `ptl_skipped`, `ptlu_t`
- Writes (candidate, includes pointer arguments): `aip_skip`, `aip_t0`, `att_h`, `att_skip`, `att_t0`, `gov_cyc_ptl`, `nmx_t0`, `pbc_alloc_failed`, `pbc_call`, `pbc_pool`, `pbc_pool_sz`, `ptl_c3`, `ptl_ctr`, `ptl_skipped`, `ptlu_t`
- Address references (indirect access unknown): `ptr_MmAllocateContiguous`
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/asm/53_cpu_levers.asm"]
  n1["src/asm/45_occ_glue.asm"]
  n0 --> n1
  n2["src/dev/62_telem.asm"]
  n2 --> n0
  n3["src/occ_pbj.c"]
  n0 --> n3
  n4["src/tick.c"]
  n0 --> n4
```

## src/asm/60_debug_tools.asm
PART 4  DEBUG TOOLS

- Exports / asm entry labels (source candidates): `cap_build_text`, `cap_line`, `dbg_present_tick`, `dev_boot`, `f_close`, `f_open`, `f_read`, `f_write`, `gpu_idle`, `ini_extra_load`, `ini_fail`, `ini_load`, `ini_num_key`, `ini_save`, `input_update_hook`, `occ_dump_write`, `pad_held_mask`, `put_dec4_a`, `put_dec_a`, `put_dec_w`, `put_hex8_a`, `put_str_w`, `shot_combo_mask`, `shot_fail`, `shot_gpu_copy`, `shot_opt_saved`, `str_copy`, `take_screenshot`
- Exported data (source candidates): `bmp_hdr`, `bn_a`, `bn_b`, `bn_back`, `bn_black`, `bn_down`, `bn_l3`, `bn_left`, `bn_lt`, `bn_r3`, `bn_right`, `bn_rt`, `bn_start`, `bn_up`, `bn_white`, `bn_x`, `bn_y`, `btn_names`, `f_handle`, `f_iosb`, `f_oattr`, `f_ostr`, `f_status`, `f_tmp_access`, `f_tmp_attr`, `f_tmp_disp`, `f_tmp_opts`, `g_cap_frames`, `g_cap_mask`, `g_cap_state`, `g_cap_text_done`, `g_cap_text_rec`, `g_cap_text_wait`, `g_cap_timeout`, `g_fw_err`, `g_ini_buf`, `g_ini_dirty`, `g_ini_loaded`, `g_ini_warned`, `g_shot_buf`, `g_shot_count`, `g_shot_custom`, `g_shot_f`, `g_shot_h`, `g_shot_handle`, `g_shot_last`, `g_shot_next`, `g_shot_ok`, `g_shot_pitch`, `g_shot_prev` (+34; see source)
- Calls modules: `src/asm/33_dyn_res.asm`, `src/asm/41_clear.asm`, `src/asm/42_gov_glue_ab.asm`, `src/asm/45_occ_glue.asm`, `src/asm/61_stats.asm`, `src/asm/70_crash.asm`, `src/dev/62_telem.asm`, `src/dev/hang.c`, `src/dev/mem64.c`, `src/fb_pool.c`, `src/fsx.c`, `src/occ_scenery.c`, `src/playtest/64_playtest.asm`, `src/seam_hyb.c`, `src/shotfs.c`
- Called by modules: `src/asm/10_core_hooks.asm`, `src/asm/20_menu.asm`, `src/asm/31_present_pacing.asm`, `src/asm/33_dyn_res.asm`, `src/asm/41_clear.asm`, `src/asm/70_crash.asm`, `src/dev/62_telem.asm`, `src/playtest/64_playtest.asm`
- Reads (candidate): `btn_names`, `f_handle`, `f_iosb`, `f_tmp_access`, `f_tmp_attr`, `f_tmp_disp`, `f_tmp_opts`, `fx_busy`, `fx_dmap_state`, `fx_dmap_status`, `fx_ini_state`, `fx_ini_status`, `g_cap_frames`, `g_cap_mask`, `g_cap_state`, `g_cap_timeout`, `g_cur_physH`, `g_debug_log`, `g_dyn_tcount`, `g_dyn_test`, `g_fw_err`, `g_in_crash`, `g_ini_dirty`, `g_ini_loaded`, `g_ini_warned`, `g_popts_dis`, `g_pt_idle_t0`, `g_pt_idle_to`, `g_pt_shot_path`, `g_res_cur`, `g_res_physH`, `g_res_physW`, `g_shot_buf`, `g_shot_count`, `g_shot_custom`, `g_shot_f`, `g_shot_h`, `g_shot_handle`, `g_shot_last`, `g_shot_ok`, `g_shot_pitch`, `g_shot_prev`, `g_shot_src`, `g_shot_surf`, `g_shot_tpitch`, `g_shot_tsurf`, `g_shot_tva`, `g_shot_w`, `occ_rec`, `occ_rec_n`, `occ_rec_on`, `occ_zb`, `ptr_NtClose`, `ptr_NtCreateFile`, `ptr_NtReadFile`, `ptr_NtWriteFile`, `seam_dbg`, `set_pstats`, `set_shot`, `shot_fail_txt` (+5; see source)
- Writes (candidate, includes pointer arguments): `bmp_hdr`, `dev_pw_wait`, `dev_tsc_us`, `dev_wait_all`, `dev_wait_run`, `f_handle`, `f_iosb`, `f_oattr`, `f_ostr`, `f_status`, `f_tmp_access`, `f_tmp_attr`, `f_tmp_disp`, `f_tmp_opts`, `fx_busy`, `g_cap_frames`, `g_cap_mask`, `g_cap_state`, `g_cap_timeout`, `g_debug_log`, `g_dyn_test`, `g_fw_err`, `g_ini_dirty`, `g_ini_loaded`, `g_ini_warned`, `g_popts_mask`, `g_pt_idle_t0`, `g_pt_idle_to`, `g_pt_test_crash`, `g_shot_buf`, `g_shot_count`, `g_shot_custom`, `g_shot_f`, `g_shot_h`, `g_shot_handle`, `g_shot_last`, `g_shot_next`, `g_shot_ok`, `g_shot_pitch`, `g_shot_prev`, `g_shot_src`, `g_shot_surf`, `g_shot_tpitch`, `g_shot_tsurf`, `g_shot_tva`, `g_shot_w`, `g_slow_pm`, `s_occname_ext`, `ss_bug_max`, `ss_shot_max`
- Address references (indirect access unknown): `b`, `cx`, `d`, `f_iosb`, `g_bc`, `g_cap_text_done`, `g_ini_buf`, `g_pw_wait`, `g_resolve_state`, `g_wait_all`, `g_wait_run`, `h`, `k`, `k_bug_max`, `k_cpu_slow`, `k_debug_log`, `k_dyn_test`, `k_geaa_debug`, `k_perf_opts`, `k_pt_test_crash`, `k_shot_custom`, `k_shot_max`, `n`, `ok`, `s_cap_done`, `s_cr_head`, `s_ini_head`, `s_occname_num`, `s_occpath`, `sft_ini` (+1; see source)
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): `GOR_SHOT=21 at src/gpu_own.c:53`
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/60_debug_tools.asm"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
  n2["src/asm/20_menu.asm"]
  n2 --> n0
  n3["src/asm/31_present_pacing.asm"]
  n3 --> n0
  n4["src/asm/33_dyn_res.asm"]
  n0 --> n4
  n4 --> n0
  n5["src/asm/41_clear.asm"]
  n0 --> n5
  n5 --> n0
  n6["src/asm/42_gov_glue_ab.asm"]
  n0 --> n6
  n7["src/asm/45_occ_glue.asm"]
  n0 --> n7
  n8["src/asm/61_stats.asm"]
  n0 --> n8
  n9["src/asm/70_crash.asm"]
  n0 --> n9
  n9 --> n0
  n10["src/dev/62_telem.asm"]
  n0 --> n10
  n10 --> n0
  n11["src/dev/hang.c"]
  n0 --> n11
  n12["src/dev/mem64.c"]
  n0 --> n12
  n13["src/fb_pool.c"]
  n0 --> n13
  n14["src/fsx.c"]
  n0 --> n14
  n15["src/occ_scenery.c"]
  n0 --> n15
  n16["src/playtest/64_playtest.asm"]
  n0 --> n16
  n16 --> n0
  n17["src/seam_hyb.c"]
  n0 --> n17
  n18["src/shotfs.c"]
  n0 --> n18
```

## src/asm/61_stats.asm
---------------------------------------------------------------------------

- Exports / asm entry labels (source candidates): `dbg_draw_overlay`, `mem_query`, `stats_build`, `stats_tick`
- Exported data (source candidates): `g_st_x1`, `s_font_name`, `s_st_bld`, `st_bounds`, `st_cap_bounds`, `st_cap_bounds_w`, `st_color`, `st_draw_bounds`, `st_draw_text`, `st_font`, `st_font_map`, `st_fps10`, `st_frames`, `st_ip`, `st_lbounds`, `st_mmstats`, `st_ready`, `st_shb_bounds`, `st_shb_bounds_w`, `st_t0`, `st_tears`, `st_text`, `st_wbuf`
- Calls modules: `src/pf_ov.c`, `src/playtest/64_playtest.asm`
- Called by modules: `src/asm/31_present_pacing.asm`, `src/asm/60_debug_tools.asm`, `src/playtest/64_playtest.asm`
- Reads (candidate): `g_cap_state`, `g_st_x1`, `ip_peak`, `ptr_MmQueryStatistics`, `set_pstats`, `shb_ltext`, `shb_padon`, `st_bounds`, `st_draw_bounds`, `st_draw_text`, `st_font`, `st_font_map`, `st_frames`, `st_ready`, `st_t0`
- Writes (candidate, includes pointer arguments): `ip_peak`, `st_draw_bounds`, `st_draw_text`, `st_font`, `st_font_map`, `st_fps10`, `st_frames`, `st_ip`, `st_lbounds`, `st_mmstats`, `st_ready`, `st_t0`, `st_tears`
- Address references (indirect access unknown): `ab_slots`, `g_cap_text_done`, `g_cap_text_rec`, `g_cap_text_wait`, `g_cur_ms`, `g_cur_physW`, `g_dyn_H`, `g_dyn_changes`, `g_dyn_maxH`, `g_gt_frames`, `g_ip_en`, `g_ld_frame`, `g_ld_gpu`, `g_ld_n`, `g_lgt_last_m`, `g_lgt_last_n`, `g_lgt_last_t`, `g_lgt_last_us`, `g_lsc_last_c`, `g_lsc_last_k`, `g_lsc_last_n`, `g_oc_n`, `g_oc_sum`, `g_occ_on`, `g_popts_on`, `g_res_H`, `g_res_W`, `g_res_cur`, `g_st_x1`, `g_vis_dbg_exp` (+19; see source)
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/61_stats.asm"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
  n2["src/asm/60_debug_tools.asm"]
  n2 --> n0
  n3["src/pf_ov.c"]
  n0 --> n3
  n4["src/playtest/64_playtest.asm"]
  n0 --> n4
  n4 --> n0
```

## src/asm/70_crash.asm
PART 5  CRASH LOG

- Exports / asm entry labels (source candidates): `addr_ok`, `bc_add`, `crash_filter`, `crash_init`, `crlf`, `debug_log_write`, `dump_dwords`, `kexport`, `put_breadcrumbs`, `put_kv`, `put_mod_state`, `write_buf_file`
- Exported data (source candidates): `bc_names`, `cr_regnames`, `g_bc`, `g_bc_next`, `g_cr_ctx`, `g_cr_rec`, `g_crash_buf`, `g_debug_log`, `g_in_crash`, `ptr_MmIsAddressValid`, `s_bc0`, `s_bc1`, `s_bc10`, `s_bc11`, `s_bc12`, `s_bc2`, `s_bc3`, `s_bc4`, `s_bc5`, `s_bc6`, `s_bc7`, `s_bc8`, `s_bc9`, `s_bcdm`, `s_bcfs`, `s_bcini`, `s_bct163`, `s_cr_addr`, `s_cr_bc`, `s_cr_code`, `s_cr_codeb`, `s_cr_ctx`, `s_cr_head`, `s_cr_info`, `s_cr_ingame`, `s_cr_inmod`, `s_cr_stack`, `s_cr_state`, `s_dbg_head`, `s_k_bb`, `s_k_frame`, `s_k_hr`, `s_k_kern`, `s_k_live`, `s_k_loading`, `s_k_map`, `s_k_mode`, `s_k_ms`, `s_k_phys`, `s_k_pool` (+16; see source)
- Calls modules: `src/asm/45_occ_glue.asm`, `src/asm/60_debug_tools.asm`, `src/dev/62_telem.asm`, `src/dev/telem.c`, `src/fsx.c`, `src/playtest/64_playtest.asm`
- Called by modules: `src/asm/10_core_hooks.asm`, `src/asm/30_res_modes.asm`, `src/asm/32_res_switch.asm`, `src/asm/34_msaa_resolve.asm`, `src/asm/51_fb_pool.asm`, `src/asm/60_debug_tools.asm`, `src/dev/62_telem.asm`, `src/playtest/64_playtest.asm`
- Reads (candidate): `bc_names`, `cr_regnames`, `fx_busy`, `g_bc`, `g_bc_next`, `g_cr_ctx`, `g_cr_rec`, `g_crash_buf`, `g_cur_bbcount`, `g_cur_ms`, `g_cur_physH`, `g_cur_physW`, `g_debug_log`, `g_fbpool_base`, `g_fbpool_bump`, `g_fbpool_kernel`, `g_fbpool_live`, `g_in_crash`, `g_loading_override`, `g_res_cur`, `g_res_last_hr`, `g_res_switches`, `g_resolve_count`, `g_resolve_va`, `g_seam_on`, `ptr_MmIsAddressValid`
- Writes (candidate, includes pointer arguments): `g_bc`, `g_bc_next`, `g_cr_ctx`, `g_cr_rec`, `g_crash_buf`, `g_in_crash`, `ptr_MmIsAddressValid`
- Address references (indirect access unknown): `d`, `n`, `ok`, `s_cr_addr`, `s_cr_bc`, `s_cr_code`, `s_cr_codeb`, `s_cr_ctx`, `s_cr_head`, `s_cr_info`, `s_cr_ingame`, `s_cr_inmod`, `s_cr_stack`, `s_cr_state`, `s_dbg_head`, `s_k_bb`, `s_k_frame`, `s_k_hr`, `s_k_kern`, `s_k_live`, `s_k_loading`, `s_k_map`, `s_k_mode`, `s_k_ms`, `s_k_phys`, `s_k_pool`, `s_k_resolve`, `s_k_resolves`, `s_k_seam`, `s_k_switches`
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/asm/70_crash.asm"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
  n2["src/asm/30_res_modes.asm"]
  n2 --> n0
  n3["src/asm/32_res_switch.asm"]
  n3 --> n0
  n4["src/asm/34_msaa_resolve.asm"]
  n4 --> n0
  n5["src/asm/45_occ_glue.asm"]
  n0 --> n5
  n6["src/asm/51_fb_pool.asm"]
  n6 --> n0
  n7["src/asm/60_debug_tools.asm"]
  n0 --> n7
  n7 --> n0
  n8["src/dev/62_telem.asm"]
  n0 --> n8
  n8 --> n0
  n9["src/dev/telem.c"]
  n0 --> n9
  n10["src/fsx.c"]
  n0 --> n10
  n11["src/playtest/64_playtest.asm"]
  n0 --> n11
  n11 --> n0
```

## src/asm/80_data.asm
PART 6  DATA

- Exports / asm entry labels (source candidates): `fr_asm_guards_end`, `geom_conditional`, `install_geometry_wrapper`, `install_render_skip_hook`, `render_skip_gate`
- Exported data (source candidates): `asm_end`, `constants_vec23_2x`, `element_return_addr`, `element_return_value`, `element_saved_bounds_0`, `element_saved_bounds_1`, `fr_asm_guards`, `loading_saved_bounds_0`, `loading_saved_bounds_1`, `loading_scale`, `loading_wrapper_ret`, `loading_x_off`, `meter_return_addr`, `meter_return_value`, `meter_saved_bounds_0`, `meter_saved_bounds_1`, `postgame_saved_bounds_0`, `postgame_saved_bounds_1`, `ptr_HalReturnToFirmware`, `ptr_HalWriteSMBusValue`, `ptr_MmAllocateContiguous`, `ptr_MmQueryStatistics`, `render_skip_counter`, `saved_bounds_0`, `saved_bounds_1`, `saved_param1`, `saved_ret_geom`, `scale_factor`, `scale_x`, `scaled_title_bounds`, `static_patch_mismatches`, `viewport_full`, `viewport_loading`, `viewport_scaled`, `viewport_sniper`, `viewport_sniper_numbers`, `x_offset`
- Calls modules: none observed
- Called by modules: `src/asm/10_core_hooks.asm`
- Reads (candidate): `g_cur_ms`, `g_hd`, `render_skip_counter`, `saved_param1`, `saved_ret_geom`
- Writes (candidate, includes pointer arguments): `render_skip_counter`, `saved_param1`, `saved_ret_geom`
- Address references (indirect access unknown): `constants_vec23_2x`, `fr_asm_guards_end`
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/asm/80_data.asm"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
```

## src/crash_rel.c
crash_rel.c - release (no TELEM, no PLAYTEST): a kernel stop ends in a cold reboot, never in a halt (#290, D-arch-78, parent #166).

- Exports / asm entry labels (source candidates): `rc_arm`, `rc_test_frame`
- Exported data (source candidates): none observed
- Calls modules: none observed
- Called by modules: `src/fsx.c`, `src/gov.c`
- Reads (candidate): `k`, `n`, `v`
- Writes (candidate, includes pointer arguments): `k`, `n`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/crash_rel.c"]
  n1["src/fsx.c"]
  n1 --> n0
  n2["src/gov.c"]
  n2 --> n0
```

## src/dev/62_telem.asm
---------------------------------------------------------------------------

- Exports / asm entry labels (source candidates): `fr_timer_dpc`, `gown_dpc_stub`, `hg_coreload_hook`, `kbc_entry`, `kbc_entry_ex`, `kbc_reset`, `nm_rwrap`, `nm_wrap`, `rt74_frame`, `rt74_rt`, `rt74_site`, `rt74_srt`, `rt74_tex`, `slow_rpt`, `t163_ccu`, `t163_rw`, `t163_vis`, `telem_boot`, `telem_burn`, `telem_burn_pt`, `telem_file_tick`, `telem_frame_start`, `telem_kexec`, `tl_dc_dip`, `tl_dc_dv`, `tl_ipout`, `tl_udpin`, `tl_xclose`, `tl_xgdc`, `tl_xin`, `tl_xopen`, `tl_xset`
- Exported data (source candidates): `g_hrtf_orig`, `g_slow_mode`, `g_slow_pm`, `g_tl_bin`, `g_tl_bo`, `g_tl_bo_last`, `g_tl_bp`, `g_tl_bpw`, `g_tl_bsp`, `g_tl_burn`, `g_tl_burn_last`, `g_tl_busy`, `g_tl_busy_last`, `g_tl_l2`, `g_tl_l2_last`, `g_tl_late`, `g_tl_memcyc`, `g_tl_next`, `g_tl_pbusy`, `g_tl_pl2`, `g_tl_pts`, `g_tl_pts_last`, `g_tl_wait0`, `k_cpu_slow`, `nm_h`, `nm_t0`, `nm_t1`, `rt74_arm`, `rt74_blk`, `rt74_tptr`, `s_tl_num`, `s_tl_path`, `s_tl_tag`, `t163_rw_ret`, `tl_dc_idx`, `tl_dc_n`, `tl_dc_phase`, `tl_dc_rec`, `tl_dc_ri`, `tl_dc_ring`, `tl_dc_vn`
- Calls modules: `src/asm/10_core_hooks.asm`, `src/asm/30_res_modes.asm`, `src/asm/45_occ_glue.asm`, `src/asm/53_cpu_levers.asm`, `src/asm/60_debug_tools.asm`, `src/asm/70_crash.asm`, `src/dev/fr.c`, `src/dev/hang.c`, `src/dev/telem.c`, `src/dev/trap163.c`, `src/gpu_arena.c`, `src/gpu_own.c`, `src/pf.c`, `src/playtest/64_playtest.asm`
- Called by modules: `src/asm/10_core_hooks.asm`, `src/asm/31_present_pacing.asm`, `src/asm/34_msaa_resolve.asm`, `src/asm/40_gpu_timing.asm`, `src/asm/47_waits_limiter.asm`, `src/asm/49_gpu_markers.asm`, `src/asm/60_debug_tools.asm`, `src/asm/70_crash.asm`
- Reads (candidate): `ab_slots`, `arena_act`, `dev_depth`, `dev_total`, `f_status`, `g_pw_wait`, `g_slow_mode`, `g_slow_pm`, `g_tl_bin`, `g_tl_bo`, `g_tl_bp`, `g_tl_bpw`, `g_tl_bsp`, `g_tl_burn`, `g_tl_busy`, `g_tl_l2`, `g_tl_memcyc`, `g_tl_next`, `g_tl_pbusy`, `g_tl_pl2`, `g_tl_pts`, `g_wait_all`, `g_wait_run`, `hg_coreld`, `nm_h`, `nm_t0`, `nm_t1`, `pf_pmc_ok`, `prof_idt`, `prof_installed`, `prof_orig`, `prof_vec`, `ptr_HalReturnToFirmware`, `ptr_NtCreateFile`, `rt74_blk`, `t163_on`, `t163_rw_ret`, `t163_st`, `telem_applied`, `telem_apply_req`, `telem_flush_req`, `telem_launch_req`, `telem_map_go`, `telem_my_ip`, `telem_norumble`, `telem_pc_ip`, `telem_pc_mac`, `telem_pc_mac_ok`, `telem_presents`, `telem_reboot_req`, `telem_ring_head`, `telem_ring_n`, `telem_ring_ptr`, `telem_shot_req`, `telem_tx_bc`, `telem_tx_uni`, `telem_vp`, `tl_dc_idx`, `tl_dc_n`, `tl_dc_phase` (+3; see source)
- Writes (candidate, includes pointer arguments): `dev_total`, `fr_asm`, `fr_asm_guards`, `fr_asm_guards_end`, `fr_timer_entry`, `g_pw_wait`, `g_tl_bin`, `g_tl_bo`, `g_tl_bo_last`, `g_tl_bp`, `g_tl_bpw`, `g_tl_bsp`, `g_tl_burn`, `g_tl_burn_last`, `g_tl_busy`, `g_tl_busy_last`, `g_tl_l2`, `g_tl_l2_last`, `g_tl_next`, `g_tl_pbusy`, `g_tl_pl2`, `g_tl_pts`, `g_tl_pts_last`, `g_tl_wait0`, `g_wait_all`, `g_wait_run`, `gpu_wait_src`, `hg_coreld`, `nm_h`, `nm_t0`, `nm_t1`, `prof_installed`, `rt74_blk`, `slw_fn`, `t163_inr`, `t163_rw_ret`, `t163_snap`, `t163_st`, `telem_applied`, `telem_apply_req`, `telem_flush_req`, `telem_kbc_entry`, `telem_kexec_addr`, `telem_map_go`, `telem_pc_ip`, `telem_pc_mac`, `telem_pc_mac_ok`, `telem_ring_n`, `telem_shot_req`, `telem_tx_bc`, `telem_tx_uni`, `telem_vp`, `telem_where`, `telem_where_p`, `tl_dc_idx`, `tl_dc_rec`, `tl_dc_ri`, `tl_dc_ring`
- Address references (indirect access unknown): `b`, `cx`, `d`, `fr_asm_guards`, `fr_asm_guards_end`, `g_cpu_bound`, `g_crash_buf`, `g_fbpool_base`, `g_fbpool_bump`, `g_gov_en`, `g_gw_gpu`, `g_hrtf_orig`, `g_occ_on`, `g_pw_wait`, `g_slow_mode`, `g_slow_pm`, `g_tl_burn`, `g_tl_busy_last`, `g_tl_late`, `g_tl_memcyc`, `g_ui_bump`, `g_ui_scratch`, `g_vbl_per`, `g_vbl_tsc`, `g_wait_all`, `k`, `n`, `on`, `rt74_tptr`, `s_tl_num` (+3; see source)
- Frame phases (call reachability, conditional): `GM_BSP1`, `GM_DC1`, `GM_DC2`, `GM_FLR`, `GM_FOG`, `GM_FXP`, `GM_LGT`, `GM_OBJ`, `GM_P1`, `GM_P2`, `GM_P3`, `GM_P4`, `GM_P6`, `GM_POST`, `GM_PREP`, `GM_PRESENT`, `GM_SCOPEA`, `GM_SCOPEB`, `GM_SHD`, `GM_SKY`, `GM_SPL`, `GM_TR1`, `GM_TR2`, `GM_TRS`, `GM_WAT`, `GM_WB`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PREP` marker: src/asm/40_gpu_timing.asm:31
  - `GM_OBJ` marker: src/asm/40_gpu_timing.asm:32
  - `GM_BSP1` marker: src/asm/40_gpu_timing.asm:33
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_LGT` marker: src/asm/40_gpu_timing.asm:35
  - `GM_DC1` marker: src/asm/40_gpu_timing.asm:36
  - `GM_SHD` marker: src/asm/40_gpu_timing.asm:37
  - `GM_DC2` marker: src/asm/40_gpu_timing.asm:38
  - `GM_SPL` marker: src/asm/40_gpu_timing.asm:39
  - `GM_P1` marker: src/asm/40_gpu_timing.asm:40
  - `GM_P2` marker: src/asm/40_gpu_timing.asm:41
  - `GM_P3` marker: src/asm/40_gpu_timing.asm:42
  - `GM_P4` marker: src/asm/40_gpu_timing.asm:43
  - `GM_TRS` marker: src/asm/40_gpu_timing.asm:44
  - `GM_P6` marker: src/asm/40_gpu_timing.asm:45
  - `GM_FXP` marker: src/asm/40_gpu_timing.asm:46
  - `GM_TR1` marker: src/asm/40_gpu_timing.asm:47
  - `GM_WAT` marker: src/asm/40_gpu_timing.asm:48
  - `GM_TR2` marker: src/asm/40_gpu_timing.asm:49
  - `GM_FOG` marker: src/asm/40_gpu_timing.asm:50
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_SCOPEA` marker: src/asm/40_gpu_timing.asm:52
  - `GM_SCOPEB` marker: src/asm/40_gpu_timing.asm:53
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/62_telem.asm"]
  n1["src/asm/10_core_hooks.asm"]
  n0 --> n1
  n1 --> n0
  n2["src/asm/30_res_modes.asm"]
  n0 --> n2
  n3["src/asm/31_present_pacing.asm"]
  n3 --> n0
  n4["src/asm/34_msaa_resolve.asm"]
  n4 --> n0
  n5["src/asm/40_gpu_timing.asm"]
  n5 --> n0
  n6["src/asm/45_occ_glue.asm"]
  n0 --> n6
  n7["src/asm/47_waits_limiter.asm"]
  n7 --> n0
  n8["src/asm/49_gpu_markers.asm"]
  n8 --> n0
  n9["src/asm/53_cpu_levers.asm"]
  n0 --> n9
  n10["src/asm/60_debug_tools.asm"]
  n0 --> n10
  n10 --> n0
  n11["src/asm/70_crash.asm"]
  n0 --> n11
  n11 --> n0
  n12["src/dev/fr.c"]
  n0 --> n12
  n13["src/dev/hang.c"]
  n0 --> n13
  n14["src/dev/telem.c"]
  n0 --> n14
  n15["src/dev/trap163.c"]
  n0 --> n15
  n16["src/gpu_arena.c"]
  n0 --> n16
  n17["src/gpu_own.c"]
  n0 --> n17
  n18["src/pf.c"]
  n0 --> n18
  n19["src/playtest/64_playtest.asm"]
  n0 --> n19
```

## src/dev/63_tick_study.asm
Included by study (TICKSTUDY) builds.

- Exports / asm entry labels (source candidates): `tu_wrap`
- Exported data (source candidates): `tt_eax`, `tt_edx`, `tt_names`, `tt_tab`, `tu_t0`
- Calls modules: `src/asm/45_occ_glue.asm`, `src/dev/telem.c`
- Called by modules: none observed
- Reads (candidate): `tu_t0`
- Writes (candidate, includes pointer arguments): `tu_t0`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/dev/63_tick_study.asm"]
  n1["src/asm/45_occ_glue.asm"]
  n0 --> n1
  n2["src/dev/telem.c"]
  n0 --> n2
```

## src/dev/apic_probe.c
apic_probe.c - #599 (#593 S5a): READ-ONLY probe of the local APIC / NMI facts for the NMI watchdog. TELEM builds only (telem / study / ptagent); the release has none of it (<span title="0 bytes">0 B</span>).

- Exports / asm entry labels (source candidates): `ap_run`
- Exported data (source candidates): `ap_cpuid1_eax`, `ap_cpuid1_edx`, `ap_done`, `ap_idt2_hi`, `ap_idt2_lo`, `ap_idt_base`, `ap_idt_lim`, `ap_msr186`, `ap_msr1b_hi`, `ap_msr1b_lo`, `ap_msr2ff_hi`, `ap_msr2ff_lo`, `ap_msrfe_hi`, `ap_msrfe_lo`
- Calls modules: none observed
- Called by modules: `src/dev/disk_sim.c`
- Reads (candidate): `ap_done`, `h`, `ok`, `struct`
- Writes (candidate, includes pointer arguments): `ap_cpuid1_eax`, `ap_cpuid1_edx`, `ap_done`, `ap_idt2_hi`, `ap_idt2_lo`, `ap_idt_base`, `ap_idt_lim`, `ap_msr186`, `ap_msr1b_hi`, `ap_msr1b_lo`, `ap_msr2ff_hi`, `ap_msr2ff_lo`, `ap_msrfe_hi`, `ap_msrfe_lo`, `h`, `ok`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/apic_probe.c"]
  n1["src/dev/disk_sim.c"]
  n1 --> n0
```

## src/dev/burst.c
burst.c - FRAME BURST capture (debug builds only: #included by occ.c under TELEM, after seam.c; telem, study

- Exports / asm entry labels (source candidates): `burst_frame`, `burst_post`
- Exported data (source candidates): `burst_cfg`, `burst_hook`, `burst_span`, `burst_st`
- Calls modules: `src/dev/dv_mem.c`, `src/dev/telem.c`, `src/gpu_ctx.c`, `src/gpu_own.c`, `src/gpu_quad.c`, `src/gpu_rs.c`, `src/gpu_span.c`, `src/gpu_surf.c`, `src/helpers.h`, `src/occ.c`, `src/pf.h`
- Called by modules: `src/asm/40_gpu_timing.asm`, `src/dev/mem64.c`, `src/dev/telem.c`
- Reads (candidate): `bu_ab`, `bu_bytes1`, `bu_canc`, `bu_cap`, `bu_ctx`, `bu_dir`, `bu_dst`, `bu_fence`, `bu_g0`, `bu_gcal`, `bu_h`, `bu_k`, `bu_last`, `bu_lastcap`, `bu_line`, `bu_m`, `bu_n`, `bu_next`, `bu_path`, `bu_ps`, `bu_rmdir`, `bu_spf`, `bu_src`, `bu_step`, `bu_stride`, `bu_t`, `bu_va`, `bu_view`, `bu_w`, `bu_wait`, `bu_warn`, `bu_x`, `bu_y`, `burst_cfg`, `burst_span`, `burst_st`, `gs_ent`, `gs_iss`, `gs_set`, `gspan_us`, `gspan_valid`, `h`, `i`, `k`, `occ_frame_no`, `occ_valid`, `occ_win_id`, `occ_zb`, `ok`, `struct`, `sxk`, `syk`, `telem_presents`, `tl_src`, `tx0`, `ty1`, `v`
- Writes (candidate, includes pointer arguments): `bu_ab`, `bu_bytes1`, `bu_canc`, `bu_cap`, `bu_ctx`, `bu_dir`, `bu_dst`, `bu_fence`, `bu_g0`, `bu_gcal`, `bu_h`, `bu_k`, `bu_last`, `bu_lastcap`, `bu_line`, `bu_m`, `bu_n`, `bu_next`, `bu_path`, `bu_ps`, `bu_rmdir`, `bu_spf`, `bu_src`, `bu_step`, `bu_stride`, `bu_t`, `bu_va`, `bu_view`, `bu_w`, `bu_wait`, `bu_warn`, `bu_x`, `bu_y`, `burst_cfg`, `burst_hook`, `burst_span`, `burst_st`, `gs_iss`, `gspan_valid`, `h`, `i`, `k`, `occ_valid`, `ok`, `sxk`, `syk`, `tl_src`, `tx0`, `ty1`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_POST`, `GM_PRESENT`
- Ownership regions (ids do not imply order): `GOR_BURST=3 at src/gpu_own.c:40`
- Map evidence: none observed
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/burst.c"]
  n1["src/asm/40_gpu_timing.asm"]
  n1 --> n0
  n2["src/dev/dv_mem.c"]
  n0 --> n2
  n3["src/dev/mem64.c"]
  n3 --> n0
  n4["src/dev/telem.c"]
  n0 --> n4
  n4 --> n0
  n5["src/gpu_ctx.c"]
  n0 --> n5
  n6["src/gpu_own.c"]
  n0 --> n6
  n7["src/gpu_quad.c"]
  n0 --> n7
  n8["src/gpu_rs.c"]
  n0 --> n8
  n9["src/gpu_span.c"]
  n0 --> n9
  n10["src/gpu_surf.c"]
  n0 --> n10
  n11["src/helpers.h"]
  n0 --> n11
  n12["src/occ.c"]
  n0 --> n12
  n13["src/pf.h"]
  n0 --> n13
```

## src/dev/camo.c
camo.c - the active-camo test switch (issue #51, D-proc-75). TELEM builds only (telem / study / ptagent): #included by occ.c

- Exports / asm entry labels (source candidates): `cm_frame`
- Exported data (source candidates): `cm_n_off`, `cm_n_on`, `cm_on`, `cm_req`
- Calls modules: none observed
- Called by modules: `src/asm/31_present_pacing.asm`
- Reads (candidate): `cm_n_off`, `cm_n_on`, `cm_on`, `cm_req`, `h`, `hold`, `k`
- Writes (candidate, includes pointer arguments): `cm_n_off`, `cm_n_on`, `cm_on`, `cm_req`, `h`, `hold`, `k`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/camo.c"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
```

## src/dev/cv0.c
cv0.c - culler v2 stage V0 (docs/modules/culler.md V0 / decision D11). TELEM builds only (telem / study

- Exports / asm entry labels (source candidates): `cv0_frame`, `cv0_mark`, `cv0_pt_e`, `cv0_pt_p0`, `cv0_pt_p1`, `cv0_walk`, `cv_enter`, `cv_frame_hit`, `cv_leave`, `cv_ranges_hit`
- Exported data (source candidates): `cv0_cyc`, `cv0_held`, `cv0_hold`, `cv0_on`, `cv0_reset`, `cv0_st`
- Calls modules: `src/dev/t0d.c`, `src/dev/telem.c`, `src/gpu_own.c`, `src/gpu_span.c`, `src/occ_pbj.c`, `src/pf.h`
- Called by modules: `src/dev/occ_hyb.c`, `src/occ.c`
- Reads (candidate): `cull_time`, `cv0_cyc`, `cv0_held`, `cv0_hold`, `cv0_on`, `cv0_reset`, `cv0_st`, `cv_cls`, `cv_cur`, `cv_cur_e`, `cv_erec`, `cv_f_on`, `cv_fn`, `cv_gcal`, `cv_open`, `cv_pm`, `cv_pput`, `cv_pputm`, `cv_put`, `cv_putm`, `cv_seq`, `cv_t`, `cv_tcr`, `cv_te`, `cv_tlm`, `cv_tp1`, `cv_w`, `cv_walk_p`, `cvr`, `gov_gpu_busy_last`, `h`, `i`, `k`, `occ_st`, `pbj_lap`, `pf_cull_last_cyc`, `pf_ras_last`, `prev`, `seam_culler`, `struct`, `tl_src`, `v`
- Writes (candidate, includes pointer arguments): `cull_time`, `cv0_cyc`, `cv0_held`, `cv0_hold`, `cv0_on`, `cv0_reset`, `cv0_st`, `cv_cls`, `cv_cur`, `cv_cur_e`, `cv_erec`, `cv_f_on`, `cv_fn`, `cv_gcal`, `cv_open`, `cv_pm`, `cv_pput`, `cv_pputm`, `cv_put`, `cv_putm`, `cv_seq`, `cv_t`, `cv_tcr`, `cv_te`, `cv_tlm`, `cv_tp1`, `cv_w`, `cv_walk_p`, `cvr`, `h`, `i`, `k`, `occ_st`, `pf_cull_last_cyc`, `prev`, `seam_culler`, `tl_src`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_FLR`, `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/cv0.c"]
  n1["src/dev/occ_hyb.c"]
  n1 --> n0
  n2["src/dev/t0d.c"]
  n0 --> n2
  n3["src/dev/telem.c"]
  n0 --> n3
  n4["src/gpu_own.c"]
  n0 --> n4
  n5["src/gpu_span.c"]
  n0 --> n5
  n6["src/occ.c"]
  n6 --> n0
  n7["src/occ_pbj.c"]
  n0 --> n7
  n8["src/pf.h"]
  n0 --> n8
```

## src/dev/disk_sim.c
disk_sim.c - #254 (#240 slice 1): READ-ONLY hardware probe for the slow-disk simulation. Debug builds only (#included by

- Exports / asm entry labels (source candidates): `dk_stop`, `dk_watch`
- Exported data (source candidates): `dk_c`, `dk_dev`, `dk_devn`, `dk_log`, `dk_logn`, `dk_parts`, `dk_req`, `dk_s`, `dkb_c`, `dkb_r`, `dkb_req`, `dkb_rng`, `ds_done`, `ds_drv`, `ds_dv`, `ds_r`, `ds_req`, `ds_same`, `ds_tdelta`, `ds_tfreq`, `ds_ty`
- Calls modules: `src/dev/apic_probe.c`, `src/dev/disk_model.h`, `src/dev/telem.c`, `src/helpers.h`
- Called by modules: `src/dev/telem.c`
- Reads (candidate): `ap_done`, `dk_arm_t`, `dk_c`, `dk_cfg`, `dk_dev`, `dk_devn`, `dk_done`, `dk_drv`, `dk_ev`, `dk_gen`, `dk_log`, `dk_logn`, `dk_mode`, `dk_ms`, `dk_orig`, `dk_parts`, `dk_q`, `dk_qc`, `dk_qh`, `dk_qn`, `dk_quit`, `dk_req`, `dk_s`, `dk_setev`, `dk_tm`, `dk_wd_last`, `dk_wd_n`, `dkb_buf`, `dkb_c`, `dkb_f`, `dkb_gen0`, `dkb_mode0`, `dkb_r`, `dkb_raw`, `dkb_req`, `dkb_rng`, `dkb_s0`, `dkb_seed`, `ds_done`, `ds_nm`, `ds_r`, `ds_tmr`, `h`, `have`, `hg_disk_slow`, `i`, `k`, `ops`, `pbc_mapgen`, `seq`, `struct`, `telem_presents`
- Writes (candidate, includes pointer arguments): `dk_arm_t`, `dk_c`, `dk_cfg`, `dk_dev`, `dk_devn`, `dk_done`, `dk_drv`, `dk_ev`, `dk_gen`, `dk_logn`, `dk_mode`, `dk_ms`, `dk_orig`, `dk_q`, `dk_qc`, `dk_qh`, `dk_qn`, `dk_quit`, `dk_req`, `dk_s`, `dk_setev`, `dk_tm`, `dk_wd_last`, `dk_wd_n`, `dkb_buf`, `dkb_c`, `dkb_f`, `dkb_gen0`, `dkb_mode0`, `dkb_r`, `dkb_raw`, `dkb_req`, `dkb_s0`, `dkb_seed`, `ds_done`, `ds_drv`, `ds_dv`, `ds_nm`, `ds_r`, `ds_req`, `ds_same`, `ds_tdelta`, `ds_tfreq`, `ds_tmr`, `ds_ty`, `h`, `have`, `hg_disk_slow`, `i`, `k`, `ops`, `seq`, `telem_presents`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/disk_sim.c"]
  n1["src/dev/apic_probe.c"]
  n0 --> n1
  n2["src/dev/disk_model.h"]
  n0 --> n2
  n3["src/dev/telem.c"]
  n0 --> n3
  n3 --> n0
  n4["src/helpers.h"]
  n0 --> n4
```

## src/dev/dv_mem.c
dv_mem.c - dev and playtest-only memory (memory module; TELEM and PLAYTEST builds only: the release has none of it, <span title="0 bytes">0 B</span>, D-arch-151).

- Exports / asm entry labels (source candidates): `dv_contig_alloc`, `dv_contig_free`, `dv_page_alloc`, `dv_pool_alloc`, `dv_pool_sz`, `fr_contig_alloc`, `fr_contig_free`, `fr_pool_alloc`, `fr_pool_free`
- Exported data (source candidates): `dv_img`, `dv_mem`, `fr_mem_live`, `fr_mem_overflow`, `fr_mem_peak`, `fr_mem_used`
- Calls modules: `src/dev/fr.c`, `src/dev/mem64.c`, `src/helpers.h`, `src/occ.c`
- Called by modules: `src/asm/31_present_pacing.asm`, `src/asm/42_gov_glue_ab.asm`, `src/asm/45_occ_glue.asm`, `src/dev/burst.c`, `src/dev/fr.c`, `src/dev/gpu_pass.c`, `src/dev/hang.c`, `src/dev/mem64.c`, `src/dev/occ_hyb.c`, `src/dev/telem.c`, `src/dev/xl/xq.c`, `src/playtest/64_playtest.asm`, `src/playtest/pt_crash.c`
- Reads (candidate): `dv_mem`, `fr_mem`, `fr_mem_live`, `fr_mem_overflow`, `fr_mem_peak`, `fr_mem_used`, `i`, `k`, `m64_dev`, `m64_on`
- Writes (candidate, includes pointer arguments): `dv_mem`, `fr_mem`, `fr_mem_live`, `fr_mem_overflow`, `fr_mem_peak`, `fr_mem_used`, `i`, `k`, `m64_dev`, `m64_on`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_POST`, `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/dv_mem.c"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
  n2["src/asm/42_gov_glue_ab.asm"]
  n2 --> n0
  n3["src/asm/45_occ_glue.asm"]
  n3 --> n0
  n4["src/dev/burst.c"]
  n4 --> n0
  n5["src/dev/fr.c"]
  n0 --> n5
  n5 --> n0
  n6["src/dev/gpu_pass.c"]
  n6 --> n0
  n7["src/dev/hang.c"]
  n7 --> n0
  n8["src/dev/mem64.c"]
  n0 --> n8
  n8 --> n0
  n9["src/dev/occ_hyb.c"]
  n9 --> n0
  n10["src/dev/telem.c"]
  n10 --> n0
  n11["src/dev/xl/xq.c"]
  n11 --> n0
  n12["src/helpers.h"]
  n0 --> n12
  n13["src/occ.c"]
  n0 --> n13
  n14["src/playtest/64_playtest.asm"]
  n14 --> n0
  n15["src/playtest/pt_crash.c"]
  n15 --> n0
```

## src/dev/ea_skin.c
ea_skin.c - : HARDWARE EDGE AA for skinned characters, a dev-only EXPERIMENT. TELEM builds only (telem

- Exports / asm entry labels (source candidates): `ea_key`, `ea_post`, `ea_pre`, `ea_sel`
- Exported data (source candidates): `ea_act`, `ea_cur`, `ea_near`, `ea_ovr`, `ea_skin`, `ea_st`
- Calls modules: `src/gpu_own.c`
- Called by modules: `src/asm/45_occ_glue.asm`, `src/occ_objects.c`, `src/occ_scenery.c`
- Reads (candidate): `ea_act`, `ea_near`, `ea_ovr`, `ea_skin`, `ea_st`, `ea_sv`, `g_sem_datum`, `gown_cur`
- Writes (candidate, includes pointer arguments): `ea_act`, `ea_cur`, `ea_ovr`, `ea_skin`, `ea_st`, `ea_sv`, `gown_cur`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): `GOR_EASKIN=23 at src/gpu_own.c:56`
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/dev/ea_skin.c"]
  n1["src/asm/45_occ_glue.asm"]
  n1 --> n0
  n2["src/gpu_own.c"]
  n0 --> n2
  n3["src/occ_objects.c"]
  n3 --> n0
  n4["src/occ_scenery.c"]
  n4 --> n0
```

## src/dev/fr.c
Included by telem / study (FLIGHTREC) builds.

- Exports / asm entry labels (source candidates): `fr_assert`, `fr_beacon`, `fr_enter`, `fr_exit`, `fr_fb_note`, `fr_fb_poison`, `fr_frame`, `fr_guard_step`, `fr_load`, `fr_timer_start`, `fr_timer_stop`
- Exported data (source candidates): `fr_asm`, `fr_asm_guards`, `fr_asm_guards_end`, `fr_assert_n`, `fr_asserts`, `fr_beacons`, `fr_completed`, `fr_completed_slot`, `fr_completed_valid`, `fr_current`, `fr_depth`, `fr_dpc`, `fr_drops`, `fr_errors`, `fr_game_ticks`, `fr_guard_cursor`, `fr_ids`, `fr_load_i`, `fr_load_no`, `fr_load_sent`, `fr_loads`, `fr_ring_i`, `fr_seq`, `fr_stack`, `fr_timer`, `fr_timer_armed`, `fr_timer_entry`
- Calls modules: `src/dev/dv_mem.c`, `src/dev/mem64.c`, `src/dev/telem.c`, `src/dev/trap163.c`, `src/helpers.h`, `src/occ.c`, `src/seam.c`
- Called by modules: `src/dev/62_telem.asm`, `src/dev/dv_mem.c`, `src/dev/telem.c`, `src/fb_pool.c`, `src/fr_state.c`
- Reads (candidate): `fr_asm`, `fr_asm_guards`, `fr_asm_guards_end`, `fr_assert_n`, `fr_asserts`, `fr_beacons`, `fr_cancel`, `fr_completed`, `fr_completed_slot`, `fr_completed_valid`, `fr_current`, `fr_depth`, `fr_dpc`, `fr_drops`, `fr_errors`, `fr_fb`, `fr_game_ticks`, `fr_gs_mode_count`, `fr_gs_mode_peak`, `fr_gs_mode_used`, `fr_guard_cursor`, `fr_ids`, `fr_load_i`, `fr_load_no`, `fr_load_peak`, `fr_load_sent`, `fr_loads`, `fr_mem`, `fr_mem_live`, `fr_mem_overflow`, `fr_mem_peak`, `fr_mem_used`, `fr_remove`, `fr_ring_i`, `fr_seq`, `fr_stack`, `fr_timer`, `fr_timer_armed`, `fr_timer_entry`, `gsurf_perm_bytes`, `h`, `i`, `k`, `pbc_mapgen`, `pbc_used`, `se_bs`, `se_sp`, `seam_bst`, `slot`, `struct`, `telem_presents`, `telem_where`, `telem_where_p`, `tl_client`, `tl_tx`
- Writes (candidate, includes pointer arguments): `fr_asm_guards_end`, `fr_assert_n`, `fr_asserts`, `fr_beacons`, `fr_cancel`, `fr_completed`, `fr_completed_slot`, `fr_completed_valid`, `fr_current`, `fr_depth`, `fr_dpc`, `fr_drops`, `fr_errors`, `fr_fb`, `fr_game_ticks`, `fr_guard_cursor`, `fr_ids`, `fr_load_i`, `fr_load_no`, `fr_load_peak`, `fr_load_sent`, `fr_loads`, `fr_mem`, `fr_remove`, `fr_ring_i`, `fr_seq`, `fr_stack`, `fr_timer`, `fr_timer_armed`, `fr_timer_entry`, `h`, `i`, `k`, `pbc_used`, `seq`, `slot`, `tl_tx`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_POST`, `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/fr.c"]
  n1["src/dev/62_telem.asm"]
  n1 --> n0
  n2["src/dev/dv_mem.c"]
  n0 --> n2
  n2 --> n0
  n3["src/dev/mem64.c"]
  n0 --> n3
  n4["src/dev/telem.c"]
  n0 --> n4
  n4 --> n0
  n5["src/dev/trap163.c"]
  n0 --> n5
  n6["src/fb_pool.c"]
  n6 --> n0
  n7["src/fr_state.c"]
  n7 --> n0
  n8["src/helpers.h"]
  n0 --> n8
  n9["src/occ.c"]
  n0 --> n9
  n10["src/seam.c"]
  n0 --> n10
```

## src/dev/gocc.c
gocc.c - governor GPU OCCLUDER BUFFER (study, debug builds; included from occ.c under TELEM).

- Exports / asm entry labels (source candidates): `gocc_frame_pass`, `gocc_frame_read`, `gocc_frame_read2`, `gocc_post`
- Exported data (source candidates): `gocc2_conv_cyc`, `gocc2_h`, `gocc2_late`, `gocc2_mid`, `gocc2_min`, `gocc2_posted`, `gocc2_read_cyc`, `gocc2_ready`, `gocc2_sky`, `gocc2_w`, `gocc3_agree`, `gocc3_cpu_near`, `gocc3_cyc`, `gocc3_gpu_near`, `gocc3_n`, `gocc3_skip`, `gocc3_tex`, `gocc4_cyc`, `gocc4_n`, `gocc4_nodata`, `gocc4_reproj`, `gocc4_same`, `gocc4_written`, `gocc_K`, `gocc_K1000`, `gocc_K_fixed`, `gocc_bad`, `gocc_bias`, `gocc_clear_z`, `gocc_copy`, `gocc_cva`, `gocc_dir_eps`, `gocc_n`, `gocc_pos_eps`, `gocc_read_cyc`, `gocc_stage`, `gocc_sum`, `gocc_timeout_n`, `gocc_used`, `gocc_v0`, `gocc_v1`, `gocc_va`, `gocc_wait_cyc`
- Calls modules: `src/gpu_ctx.c`, `src/gpu_own.c`, `src/pf.h`
- Called by modules: `src/asm/40_gpu_timing.asm`, `src/asm/45_occ_glue.asm`, `src/occ.c`
- Reads (candidate): `best`, `cF`, `cP`, `cR`, `cU`, `gc_hist`, `gdc`, `gocc2_conv_cyc`, `gocc2_late`, `gocc2_posted`, `gocc2_read_cyc`, `gocc2_ready`, `gocc3_cyc`, `gocc3_n`, `gocc3_skip`, `gocc4_cyc`, `gocc4_n`, `gocc4_nodata`, `gocc4_reproj`, `gocc4_same`, `gocc_K`, `gocc_K_fixed`, `gocc_bad`, `gocc_bias`, `gocc_clear_z`, `gocc_col`, `gocc_copy`, `gocc_cva`, `gocc_dir_eps`, `gocc_dsrc`, `gocc_dst`, `gocc_entry`, `gocc_entry2`, `gocc_have`, `gocc_have_frame`, `gocc_n`, `gocc_pos_eps`, `gocc_post_frame`, `gocc_raw`, `gocc_rd`, `gocc_read_cyc`, `gocc_ready`, `gocc_stage`, `gocc_state`, `gocc_tgt`, `gocc_timeout_n`, `gocc_va`, `gocc_vsk`, `gocc_wait_cyc`, `gocc_zs`, `gpc`, `i`, `k`, `occ_frame_no`, `occ_valid`, `occ_zb`, `ok`, `sxk`, `syk`, `tx0` (+3; see source)
- Writes (candidate, includes pointer arguments): `best`, `gc_hist`, `gdc`, `gocc2_conv_cyc`, `gocc2_h`, `gocc2_late`, `gocc2_mid`, `gocc2_min`, `gocc2_posted`, `gocc2_read_cyc`, `gocc2_ready`, `gocc2_sky`, `gocc2_w`, `gocc3_agree`, `gocc3_cpu_near`, `gocc3_cyc`, `gocc3_gpu_near`, `gocc3_n`, `gocc3_skip`, `gocc3_tex`, `gocc4_cyc`, `gocc4_n`, `gocc4_nodata`, `gocc4_reproj`, `gocc4_same`, `gocc4_written`, `gocc_K`, `gocc_K1000`, `gocc_bad`, `gocc_clear_z`, `gocc_col`, `gocc_dsrc`, `gocc_dst`, `gocc_entry`, `gocc_entry2`, `gocc_have`, `gocc_have_frame`, `gocc_n`, `gocc_post_frame`, `gocc_raw`, `gocc_rd`, `gocc_read_cyc`, `gocc_ready`, `gocc_stage`, `gocc_state`, `gocc_sum`, `gocc_tgt`, `gocc_timeout_n`, `gocc_used`, `gocc_v0`, `gocc_v1`, `gocc_va`, `gocc_vsk`, `gocc_wait_cyc`, `gocc_zs`, `gpc`, `hiz_ok`, `i`, `k`, `ok` (+8; see source)
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_POST`, `GM_SKY`
- Ownership regions (ids do not imply order): `GOR_GOCC=9 at src/gpu_own.c:46`
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51

```mermaid
flowchart LR
  n0["src/dev/gocc.c"]
  n1["src/asm/40_gpu_timing.asm"]
  n1 --> n0
  n2["src/asm/45_occ_glue.asm"]
  n2 --> n0
  n3["src/gpu_ctx.c"]
  n0 --> n3
  n4["src/gpu_own.c"]
  n0 --> n4
  n5["src/occ.c"]
  n5 --> n0
  n6["src/pf.h"]
  n0 --> n6
```

## src/dev/gpu_pass.c
gpu_pass.c - (6): the EMPTY PASS (debug builds only: #included by occ.c under TELEM, after gocc.c), the

- Exports / asm entry labels (source candidates): `gpass_run`
- Exported data (source candidates): `gpass_color`, `gpass_n`, `gpass_nomem`, `gpass_on`, `gpass_va`
- Calls modules: `src/dev/dv_mem.c`, `src/gpu_ctx.c`, `src/gpu_own.c`, `src/gpu_span.c`, `src/gpu_surf.c`
- Called by modules: `src/asm/40_gpu_timing.asm`
- Reads (candidate): `gp_col`, `gp_ctx`, `gp_z`, `gpass_color`, `gpass_n`, `gpass_nomem`, `gpass_on`, `gpass_va`
- Writes (candidate, includes pointer arguments): `gp_col`, `gp_ctx`, `gp_z`, `gpass_color`, `gpass_n`, `gpass_nomem`, `gpass_va`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_POST`
- Ownership regions (ids do not imply order): `GOR_PASS=10 at src/gpu_own.c:47`
- Map evidence: none observed
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51

```mermaid
flowchart LR
  n0["src/dev/gpu_pass.c"]
  n1["src/asm/40_gpu_timing.asm"]
  n1 --> n0
  n2["src/dev/dv_mem.c"]
  n0 --> n2
  n3["src/gpu_ctx.c"]
  n0 --> n3
  n4["src/gpu_own.c"]
  n0 --> n4
  n5["src/gpu_span.c"]
  n0 --> n5
  n6["src/gpu_surf.c"]
  n0 --> n6
```

## src/dev/hang.c
Included by playtest, ptagent, telem and study builds.

- Exports / asm entry labels (source candidates): `hg_boot`, `hg_crashed`, `hg_ini`, `hg_planned`, `hg_rep_write`, `hg_sec`, `hg_stop`, `hg_tick`, `rc_test_frame`
- Exported data (source candidates): `bg_on`, `bg_st`, `hg_armed`, `hg_beat`, `hg_booted`, `hg_coreld`, `hg_disk_slow`, `hg_drop`, `hg_early_ph`, `hg_fired`, `hg_hold`, `hg_idle`, `hg_ints`, `hg_isp`, `hg_kern`, `hg_last`, `hg_limit`, `hg_pgat`, `hg_prev`, `hg_reset`, `hg_seq`, `hg_stage`, `hg_t`, `hg_tp`, `hg_tries`
- Calls modules: `src/dev/dv_mem.c`, `src/fsx.c`, `src/helpers.h`
- Called by modules: `src/asm/60_debug_tools.asm`, `src/dev/62_telem.asm`, `src/dev/mem64.c`, `src/dev/telem.c`, `src/fsx.c`, `src/gov.c`, `src/playtest/pt_crash.c`
- Reads (candidate): `bg_good`, `bg_me`, `bg_on`, `bg_path`, `bg_r`, `bg_st`, `bg_t0`, `bg_tag`, `fx_busy`, `fx_crash_path`, `fx_dmap_state`, `h`, `hg_armed`, `hg_bcp`, `hg_beat`, `hg_booted`, `hg_coreld`, `hg_drop`, `hg_early_ph`, `hg_fired`, `hg_hold`, `hg_idle`, `hg_ints`, `hg_isp`, `hg_kern`, `hg_last`, `hg_limit`, `hg_nest`, `hg_p`, `hg_pend`, `hg_pg`, `hg_pgat`, `hg_phys`, `hg_prev`, `hg_reset`, `hg_seq`, `hg_slot`, `hg_stage`, `hg_tries`, `i`, `k`, `n`, `ok`, `pbc_mapgen`, `seq`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `bg_good`, `bg_me`, `bg_on`, `bg_path`, `bg_r`, `bg_st`, `bg_t0`, `bg_tag`, `fx_busy`, `fx_crash_path`, `h`, `hg_armed`, `hg_bcp`, `hg_beat`, `hg_booted`, `hg_disk_slow`, `hg_drop`, `hg_early_ph`, `hg_fired`, `hg_hold`, `hg_idle`, `hg_kern`, `hg_last`, `hg_limit`, `hg_nest`, `hg_p`, `hg_pend`, `hg_pg`, `hg_pgat`, `hg_phys`, `hg_prev`, `hg_reset`, `hg_seq`, `hg_slot`, `hg_stage`, `hg_t`, `hg_tp`, `hg_tries`, `i`, `k`, `n`, `ok`, `pbc_mapgen`, `seq`, `struct`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/hang.c"]
  n1["src/asm/60_debug_tools.asm"]
  n1 --> n0
  n2["src/dev/62_telem.asm"]
  n2 --> n0
  n3["src/dev/dv_mem.c"]
  n0 --> n3
  n4["src/dev/mem64.c"]
  n4 --> n0
  n5["src/dev/telem.c"]
  n5 --> n0
  n6["src/fsx.c"]
  n0 --> n6
  n6 --> n0
  n7["src/gov.c"]
  n7 --> n0
  n8["src/helpers.h"]
  n0 --> n8
  n9["src/playtest/pt_crash.c"]
  n9 --> n0
```

## src/dev/hl315.c
hl315.c - #315: hot-loop profile of the culler and the GEAA passes on hardware (D-proc-108). FLIGHTREC builds only (telem / study): #included by telem.c; every site

- Exports / asm entry labels (source candidates): `hl_pop`, `hl_push`
- Exported data (source candidates): `hl_bad`, `hl_buf`, `hl_calv`, `hl_calw`, `hl_cmd`, `hl_gate`, `hl_gc`, `hl_gmask`, `hl_gs`, `hl_lcs`, `hl_nf`, `hl_on`, `hl_ovf`, `hl_pair`, `hl_rs`, `hl_run`, `hl_state`
- Calls modules: `src/helpers.h`
- Called by modules: `src/dev/telem.c`, `src/pf.h`
- Reads (candidate): `hl_a`, `hl_acc`, `hl_b`, `hl_bad`, `hl_buf`, `hl_c`, `hl_cmd`, `hl_dep`, `hl_ev`, `hl_first`, `hl_gc`, `hl_gs`, `hl_last`, `hl_lcs`, `hl_leaf`, `hl_n`, `hl_nf`, `hl_ovf`, `hl_p0`, `hl_p1`, `hl_pair`, `hl_rs`, `hl_run`, `hl_state`, `hl_stk`, `hl_t`, `i`, `k`, `seam_pmc`, `telem_presents`
- Writes (candidate, includes pointer arguments): `hl_a`, `hl_acc`, `hl_b`, `hl_bad`, `hl_buf`, `hl_c`, `hl_calv`, `hl_calw`, `hl_cmd`, `hl_dep`, `hl_first`, `hl_gate`, `hl_gc`, `hl_gs`, `hl_last`, `hl_lcs`, `hl_leaf`, `hl_n`, `hl_nf`, `hl_on`, `hl_ovf`, `hl_p0`, `hl_p1`, `hl_pair`, `hl_rs`, `hl_run`, `hl_state`, `hl_stk`, `hl_t`, `i`, `k`, `seam_pmc`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/hl315.c"]
  n1["src/dev/telem.c"]
  n1 --> n0
  n2["src/helpers.h"]
  n0 --> n2
  n3["src/pf.h"]
  n3 --> n0
```

## src/dev/i303.c
i303.c - #303 (#218 B1): the stage split of ip_tick / ip_begin / ip_end, on hardware. TELEM builds only: #included by telem.c before s291.c, whose rows it rides on (same

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): `i303_buf`
- Calls modules: none observed
- Called by modules: `src/dev/s291.c`
- Reads (candidate): `i`, `i303_buf`, `i3_c`, `i3_m0`, `i3_m1`, `i3_n`, `i3_x`, `telem_presents`
- Writes (candidate, includes pointer arguments): `i`, `i3_c`, `i3_m0`, `i3_m1`, `i3_n`, `i3_x`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/i303.c"]
  n1["src/dev/s291.c"]
  n1 --> n0
```

## src/dev/mem64.c
stock <span title="67108864 bytes">64 MB</span> memory simulation on the <span title="134217728 bytes">128 MB</span> dev console (FLIGHTREC builds only = telem / study; release, playtest and

- Exports / asm entry labels (source candidates): `m64_account`, `m64_boot`, `m64_failed`, `m64_frame`, `m64_ini_put`, `m64_is_dev`, `m64_kbc`, `m64_kbc_done`, `m64_sample`, `m64_total_pages`, `m64_w_cex`, `m64_w_contig`, `m64_w_free_contig`, `m64_w_free_pool`, `m64_w_free_sys`, `m64_w_free_vm`, `m64_w_pool`, `m64_w_pool_tag`, `m64_w_sys`, `m64_w_vm`
- Exported data (source candidates): `m64_chunk`, `m64_count`, `m64_dev`, `m64_dev_bytes`, `m64_fbkb`, `m64_held`, `m64_kb`, `m64_kbc_hole`, `m64_lg`, `m64_mod_bytes`, `m64_on`, `m64_probe`, `m64_req`, `m64_st`
- Calls modules: `src/dev/burst.c`, `src/dev/dv_mem.c`, `src/dev/hang.c`, `src/helpers.h`
- Called by modules: `src/asm/10_core_hooks.asm`, `src/asm/60_debug_tools.asm`, `src/dev/dv_mem.c`, `src/dev/fr.c`, `src/dev/telem.c`
- Reads (candidate): `dev_depth`, `i`, `k`, `m64_busy`, `m64_chunk`, `m64_count`, `m64_dev`, `m64_dev_bytes`, `m64_fbkb`, `m64_frames`, `m64_held`, `m64_hooked`, `m64_kb`, `m64_lg`, `m64_mod_bytes`, `m64_on`, `m64_orig`, `m64_probe`, `m64_req`, `m64_st`, `m64_tb_sz`, `m64_tb_va`, `m64_vr_base`, `m64_vr_com`, `m64_vr_size`, `ok`, `slot`
- Writes (candidate, includes pointer arguments): `i`, `k`, `m64_busy`, `m64_chunk`, `m64_count`, `m64_dev_bytes`, `m64_fbkb`, `m64_frames`, `m64_held`, `m64_hooked`, `m64_kb`, `m64_kbc_hole`, `m64_lg`, `m64_mod_bytes`, `m64_on`, `m64_orig`, `m64_probe`, `m64_req`, `m64_st`, `m64_tb_sz`, `m64_tb_va`, `m64_vr_base`, `m64_vr_com`, `m64_vr_size`, `ok`, `slot`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_POST`, `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/mem64.c"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
  n2["src/asm/60_debug_tools.asm"]
  n2 --> n0
  n3["src/dev/burst.c"]
  n0 --> n3
  n4["src/dev/dv_mem.c"]
  n0 --> n4
  n4 --> n0
  n5["src/dev/fr.c"]
  n5 --> n0
  n6["src/dev/hang.c"]
  n0 --> n6
  n7["src/dev/telem.c"]
  n7 --> n0
  n8["src/helpers.h"]
  n0 --> n8
```

## src/dev/occ_hyb.c
occ_hyb.c - culler v2 HYBRID V1 (docs/modules/culler.md). #included by occ.c under

- Exports / asm entry labels (source candidates): `hs_gmap`, `hs_slotword`, `hyb_collect`, `hyb_e`, `hyb_frame`, `hyb_late_poll`, `hyb_present`, `hyb_slot_arm`, `hyb_snap`, `hyb_verify`
- Exported data (source candidates): `hs_tab`, `hyb_bva`, `hyb_fl`, `hyb_gain`, `hyb_margin`, `hyb_on`, `hyb_ri`, `hyb_ring`, `hyb_st`, `hyb_used`, `hyb_va`, `pbj_rgn`
- Calls modules: `src/dev/cv0.c`, `src/dev/dv_mem.c`, `src/gpu_ctx.c`, `src/gpu_own.c`, `src/gpu_push.c`, `src/gpu_span.c`, `src/gpu_surf.c`, `src/hal/fmath.h`, `src/occ.c`, `src/occ_pbj.c`
- Called by modules: `src/asm/40_gpu_timing.asm`, `src/asm/45_occ_glue.asm`, `src/gpu_own.c`, `src/occ.c`, `src/occ_cull.c`, `src/occ_pbj.c`
- Reads (candidate): `cF`, `cP`, `cU`, `front`, `gocc_stage`, `gown_gen_all`, `h`, `hp`, `hr_h`, `hr_out`, `hr_q`, `hs_tab`, `hy_F`, `hy_body_inuse`, `hy_body_rlin`, `hy_bounds`, `hy_col`, `hy_ctx`, `hy_ds_frame`, `hy_dummy`, `hy_e_fno`, `hy_ecam`, `hy_est_cpu`, `hy_est_hyb`, `hy_fr`, `hy_front_e`, `hy_gcal`, `hy_last_path`, `hy_late_w`, `hy_lock`, `hy_n`, `hy_ntri`, `hy_primary`, `hy_probe`, `hy_qdata`, `hy_rb_cyc`, `hy_rows`, `hy_slot_e`, `hy_slot_front`, `hy_slot_hits`, `hy_slot_k`, `hy_snap_fno`, `hy_snap_ib`, `hy_snap_map`, `hy_snap_ok`, `hy_snap_win`, `hy_sub_cyc`, `hy_vbh`, `hy_vsh`, `hy_z`, `hyb_bva`, `hyb_fl`, `hyb_gain`, `hyb_margin`, `hyb_on`, `hyb_ri`, `hyb_st`, `hyb_used`, `hyb_va`, `i` (+23; see source)
- Writes (candidate, includes pointer arguments): `cF`, `cP`, `cU`, `front`, `gocc_stage`, `gov_occ_path`, `h`, `hiz_ok`, `hp`, `hr_h`, `hr_out`, `hr_q`, `hs_tab`, `hy_F`, `hy_body_inuse`, `hy_body_rlin`, `hy_col`, `hy_ctx`, `hy_ds_frame`, `hy_dummy`, `hy_e_fno`, `hy_ecam`, `hy_est_cpu`, `hy_est_hyb`, `hy_fr`, `hy_front_e`, `hy_gcal`, `hy_last_path`, `hy_late_w`, `hy_lock`, `hy_n`, `hy_ntri`, `hy_probe`, `hy_qdata`, `hy_rb_cyc`, `hy_rows`, `hy_slot_e`, `hy_slot_front`, `hy_slot_hits`, `hy_slot_k`, `hy_snap_fno`, `hy_snap_ib`, `hy_snap_map`, `hy_snap_ok`, `hy_snap_win`, `hy_sub_cyc`, `hy_vbh`, `hy_vsh`, `hy_z`, `hyb_bva`, `hyb_fl`, `hyb_margin`, `hyb_on`, `hyb_ri`, `hyb_ring`, `hyb_st`, `hyb_used`, `hyb_va`, `i`, `k` (+17; see source)
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_BSP1`, `GM_DC1`, `GM_DC2`, `GM_FLR`, `GM_FOG`, `GM_FXP`, `GM_LGT`, `GM_OBJ`, `GM_P1`, `GM_P2`, `GM_P3`, `GM_P4`, `GM_P6`, `GM_POST`, `GM_PREP`, `GM_PRESENT`, `GM_SCOPEA`, `GM_SCOPEB`, `GM_SHD`, `GM_SKY`, `GM_SPL`, `GM_TR1`, `GM_TR2`, `GM_TRS`, `GM_WAT`, `GM_WB`
- Ownership regions (ids do not imply order): `GOR_HYB=24 at src/gpu_own.c:55`
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PREP` marker: src/asm/40_gpu_timing.asm:31
  - `GM_OBJ` marker: src/asm/40_gpu_timing.asm:32
  - `GM_BSP1` marker: src/asm/40_gpu_timing.asm:33
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_LGT` marker: src/asm/40_gpu_timing.asm:35
  - `GM_DC1` marker: src/asm/40_gpu_timing.asm:36
  - `GM_SHD` marker: src/asm/40_gpu_timing.asm:37
  - `GM_DC2` marker: src/asm/40_gpu_timing.asm:38
  - `GM_SPL` marker: src/asm/40_gpu_timing.asm:39
  - `GM_P1` marker: src/asm/40_gpu_timing.asm:40
  - `GM_P2` marker: src/asm/40_gpu_timing.asm:41
  - `GM_P3` marker: src/asm/40_gpu_timing.asm:42
  - `GM_P4` marker: src/asm/40_gpu_timing.asm:43
  - `GM_TRS` marker: src/asm/40_gpu_timing.asm:44
  - `GM_P6` marker: src/asm/40_gpu_timing.asm:45
  - `GM_FXP` marker: src/asm/40_gpu_timing.asm:46
  - `GM_TR1` marker: src/asm/40_gpu_timing.asm:47
  - `GM_WAT` marker: src/asm/40_gpu_timing.asm:48
  - `GM_TR2` marker: src/asm/40_gpu_timing.asm:49
  - `GM_FOG` marker: src/asm/40_gpu_timing.asm:50
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_SCOPEA` marker: src/asm/40_gpu_timing.asm:52
  - `GM_SCOPEB` marker: src/asm/40_gpu_timing.asm:53
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/occ_hyb.c"]
  n1["src/asm/40_gpu_timing.asm"]
  n1 --> n0
  n2["src/asm/45_occ_glue.asm"]
  n2 --> n0
  n3["src/dev/cv0.c"]
  n0 --> n3
  n4["src/dev/dv_mem.c"]
  n0 --> n4
  n5["src/gpu_ctx.c"]
  n0 --> n5
  n6["src/gpu_own.c"]
  n0 --> n6
  n6 --> n0
  n7["src/gpu_push.c"]
  n0 --> n7
  n8["src/gpu_span.c"]
  n0 --> n8
  n9["src/gpu_surf.c"]
  n0 --> n9
  n10["src/hal/fmath.h"]
  n0 --> n10
  n11["src/occ.c"]
  n0 --> n11
  n11 --> n0
  n12["src/occ_cull.c"]
  n12 --> n0
  n13["src/occ_pbj.c"]
  n0 --> n13
  n13 --> n0
```

## src/dev/prof.c
Included by telem / study / ptagent (TELEM) builds.

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): `prof_blo`, `prof_bspan`, `prof_buf`, `prof_bytes`, `prof_ccl`, `prof_chbytes`, `prof_chist`, `prof_clo`, `prof_cn`, `prof_csh`, `prof_dcnt`, `prof_div`, `prof_err`, `prof_gate`, `prof_hbytes`, `prof_hi`, `prof_hist`, `prof_hn`, `prof_hon`, `prof_hsh`, `prof_idt`, `prof_idx`, `prof_ilo`, `prof_installed`, `prof_ispan`, `prof_mask`, `prof_nb`, `prof_on`, `prof_orig`, `prof_req`, `prof_scan`, `prof_sh`, `prof_thi`, `prof_ticks`, `prof_tlo`, `prof_tspan`, `prof_vec`
- Calls modules: none observed
- Called by modules: `src/dev/telem.c`
- Reads (candidate): `i`, `prof_buf`, `prof_bytes`, `prof_chbytes`, `prof_chist`, `prof_cn`, `prof_csh`, `prof_gate`, `prof_hbytes`, `prof_hist`, `prof_hon`, `prof_hsh`, `prof_installed`, `prof_mask`, `prof_nb`, `prof_orig`, `prof_req`, `prof_sh`, `prof_thi`, `prof_tlo`, `prof_vec`, `struct`
- Writes (candidate, includes pointer arguments): `i`, `prof_buf`, `prof_bytes`, `prof_chbytes`, `prof_chist`, `prof_cn`, `prof_csh`, `prof_err`, `prof_gate`, `prof_hbytes`, `prof_hi`, `prof_hist`, `prof_hn`, `prof_hon`, `prof_idt`, `prof_installed`, `prof_mask`, `prof_nb`, `prof_on`, `prof_orig`, `prof_req`, `prof_sh`, `prof_tspan`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/prof.c"]
  n1["src/dev/telem.c"]
  n1 --> n0
```

## src/dev/psub.c
psub.c - #268 (#260 slice 2b): MEASURE-ONLY half-step test for the 60 Hz player sub-tick, the C port of the #264 asm (git tag

- Exports / asm entry labels (source candidates): `psub_anim`, `psub_call`, `psub_call_c`, `psub_cnt1`, `psub_cnt2`, `psub_phys`, `psub_phys_c`
- Exported data (source candidates): `psub_buf`, `psub_clr`, `psub_cmd`, `psub_cnt`, `psub_jv`, `psub_k_fneg`, `psub_k_fpos`, `psub_k_g`, `psub_k_step`, `psub_k_stick`, `psub_lim`, `psub_narm`, `psub_nc`, `psub_nj`, `psub_on`, `psub_phase`, `psub_state`, `psub_sum`, `psub_t0g`, `psub_t_anim`, `psub_t_cnt1`, `psub_t_cnt2`, `psub_t_phys`, `psub_tn`
- Calls modules: `src/dev/telem.c`
- Called by modules: `src/dev/telem.c`
- Reads (candidate): `call_to`, `call_va`, `h`, `i`, `op_old`, `op_va`, `psub_buf`, `psub_clr`, `psub_cmd`, `psub_cnt`, `psub_k_fneg`, `psub_k_fpos`, `psub_k_g`, `psub_k_step`, `psub_k_stick`, `psub_lim`, `psub_narm`, `psub_nc`, `psub_nj`, `psub_on`, `psub_phase`, `psub_state`, `psub_sum`, `psub_t0g`, `psub_tn`, `struct`
- Writes (candidate, includes pointer arguments): `call_to`, `call_va`, `h`, `i`, `op_old`, `op_va`, `psub_buf`, `psub_clr`, `psub_cmd`, `psub_cnt`, `psub_jv`, `psub_k_fneg`, `psub_k_fpos`, `psub_k_g`, `psub_k_step`, `psub_k_stick`, `psub_lim`, `psub_narm`, `psub_nc`, `psub_nj`, `psub_on`, `psub_phase`, `psub_state`, `psub_sum`, `psub_t0g`, `psub_tn`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/psub.c"]
  n1["src/dev/telem.c"]
  n0 --> n1
  n1 --> n0
```

## src/dev/s291.c
s291.c - #291 (#218 S0): inventory of the node-matrix consumers, per frame, on hardware. TELEM builds only: #included by telem.c; the release and

- Exports / asm entry labels (source candidates): `s291_s7e`, `s291_s7e_c`
- Exported data (source candidates): `s291_buf`, `s291_cal`, `s291_calt`, `s291_cmd`, `s291_ctx7`, `s291_first`, `s291_narm`, `s291_nf`, `s291_rs`, `s291_run`, `s291_state`, `s291_t7`, `s291_tgt7`
- Calls modules: `src/dev/i303.c`, `src/dev/telem.c`
- Called by modules: `src/dev/telem.c`
- Reads (candidate): `gov_last_cpu`, `gov_last_gpu`, `gov_last_target`, `i`, `s291_buf`, `s291_c`, `s291_calt`, `s291_cmd`, `s291_ctx7`, `s291_first`, `s291_mod`, `s291_n`, `s291_narm`, `s291_nf`, `s291_on`, `s291_rs`, `s291_run`, `s291_state`, `s291_x`, `s9_last`, `s9_site`, `struct`, `telem_presents`
- Writes (candidate, includes pointer arguments): `i`, `i303_buf`, `s291_buf`, `s291_c`, `s291_cal`, `s291_calt`, `s291_cmd`, `s291_ctx7`, `s291_first`, `s291_mlast`, `s291_mn`, `s291_mod`, `s291_n`, `s291_narm`, `s291_nf`, `s291_on`, `s291_rs`, `s291_run`, `s291_state`, `s291_x`, `s9_last`, `s9_site`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/s291.c"]
  n1["src/dev/i303.c"]
  n0 --> n1
  n2["src/dev/telem.c"]
  n0 --> n2
  n2 --> n0
```

## src/dev/scall.c
scall.c - #286 (#260 slice 2e): a dev-only, poke-driven call of the level-script commands the PC cannot otherwise reach: switch_bsp and a device's position.

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): `sc_arg`, `sc_bsp`, `sc_cmd`, `sc_cyc`, `sc_grp`, `sc_gval`, `sc_n`, `sc_res`, `sc_state`, `sc_tick`, `sc_val`
- Calls modules: none observed
- Called by modules: `src/dev/telem.c`
- Reads (candidate): `sc_arg`, `sc_cmd`, `sc_n`, `sc_val`
- Writes (candidate, includes pointer arguments): `sc_bsp`, `sc_cmd`, `sc_cyc`, `sc_grp`, `sc_gval`, `sc_n`, `sc_res`, `sc_state`, `sc_tick`, `sc_val`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/scall.c"]
  n1["src/dev/telem.c"]
  n1 --> n0
```

## src/dev/t0d.c
t0d.c - governor stage T0d measurements (docs/modules/culler.md).

- Exports / asm entry labels (source candidates): `t0d_chunk`, `t0d_msp_begin`, `t0d_msp_end`, `t0d_pt_a`, `t0d_pt_b`, `t0d_pt_fh`, `t0d_pt_gp`, `t0d_pt_obj`, `t0d_pt_pr`, `t0d_pt_wb`, `t0d_test`
- Exported data (source candidates): `t0d_clk_req`, `t0d_col_b0`, `t0d_col_cyc`, `t0d_col_t0`, `t0d_cons`, `t0d_margin_us`, `t0d_msc`, `t0d_on`, `t0d_pred_lat_us`, `t0d_ra`, `t0d_reset`, `t0d_scn`, `t0d_sco`, `t0d_seq`, `t0d_seqn`, `t0d_snap`, `t0d_snap_cons`, `t0d_snap_req`, `t0d_snap_seq`, `t0d_snap_seqn`, `t0d_spin_us`, `t0d_src`, `t0d_st`, `t0d_xb`
- Calls modules: `src/gpu_own.c`, `src/gpu_push.c`, `src/gpu_span.c`, `src/pf.c`, `src/pf.h`
- Called by modules: `src/dev/cv0.c`, `src/occ.c`, `src/occ_level.c`, `src/occ_objects.c`, `src/occ_scenery.c`, `src/occ_tests.c`
- Reads (candidate): `busy`, `f_ba`, `f_bb`, `f_bfh`, `f_bo`, `f_col`, `f_gcal`, `f_hb`, `f_hrb`, `f_oc`, `f_on`, `f_ovh`, `f_ph`, `f_pm`, `f_seen`, `f_seq`, `f_sn`, `f_ta`, `f_tb`, `f_tfh`, `f_to`, `f_tprev`, `f_twb`, `f_wa`, `f_wb_`, `f_wbt`, `f_wfh`, `f_wo`, `gov_gpu_busy_last`, `gov_gpu_span_last`, `gov_hy_us`, `gov_pp_us`, `h`, `have`, `i`, `k`, `m_c0`, `m_col`, `m_cyc`, `m_m0`, `m_t0`, `nrng`, `occ_st`, `occ_valid`, `pf_cull_last_cyc`, `pf_us`, `pv_c0`, `pv_c1`, `pv_c2`, `pv_k`, `pv_kq`, `pv_o`, `pv_t`, `rng`, `sc`, `slot`, `struct`, `t0_fn`, `t0d_clk_req`, `t0d_col_cyc` (+20; see source)
- Writes (candidate, includes pointer arguments): `busy`, `f_ba`, `f_bb`, `f_bfh`, `f_bo`, `f_col`, `f_gcal`, `f_hb`, `f_hrb`, `f_oc`, `f_on`, `f_ovh`, `f_ph`, `f_pm`, `f_seen`, `f_seq`, `f_sn`, `f_ta`, `f_tb`, `f_tfh`, `f_to`, `f_tprev`, `f_twb`, `f_wa`, `f_wb_`, `f_wbt`, `f_wfh`, `f_wo`, `h`, `have`, `i`, `k`, `m_c0`, `m_col`, `m_cyc`, `m_m0`, `m_t0`, `occ_st`, `pf_cull_last_cyc`, `rng`, `sc`, `slot`, `t0_fn`, `t0d_clk_req`, `t0d_col_cyc`, `t0d_cons`, `t0d_on`, `t0d_ra`, `t0d_reset`, `t0d_seq`, `t0d_seqn`, `t0d_snap`, `t0d_snap_cons`, `t0d_snap_req`, `t0d_snap_seq`, `t0d_snap_seqn`, `t0d_st`, `t0d_xb`, `t0e`, `t0p_a` (+3; see source)
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/t0d.c"]
  n1["src/dev/cv0.c"]
  n1 --> n0
  n2["src/gpu_own.c"]
  n0 --> n2
  n3["src/gpu_push.c"]
  n0 --> n3
  n4["src/gpu_span.c"]
  n0 --> n4
  n5["src/occ.c"]
  n5 --> n0
  n6["src/occ_level.c"]
  n6 --> n0
  n7["src/occ_objects.c"]
  n7 --> n0
  n8["src/occ_scenery.c"]
  n8 --> n0
  n9["src/occ_tests.c"]
  n9 --> n0
  n10["src/pf.c"]
  n0 --> n10
  n11["src/pf.h"]
  n0 --> n11
```

## src/dev/telem.c
telem.c - TELEMETRY (debug builds only: build.py --telem -> -DTELEM / %define TELEM). #included by occ.c

- Exports / asm entry labels (source candidates): `cbsp_selftest`, `nm_acc`, `nm_racc`, `telem_fatal_trap`, `telem_input`, `telem_kbc`, `telem_kbc_unhook`, `telem_net_tick`, `telem_relaunch_arm`, `tu_acc`
- Exported data (source candidates): `cbsp_a_bf`, `cbsp_a_bsp`, `cbsp_a_fl`, `cbsp_a_p`, `cbsp_a_v`, `cbsp_bad_frac`, `cbsp_bad_other`, `cbsp_bad_ret`, `cbsp_cyc`, `cbsp_err`, `cbsp_first`, `cbsp_flags`, `cbsp_fn_s`, `cbsp_n`, `cbsp_req`, `cbsp_rng`, `cbsp_sph_bad`, `cbsp_sph_cyc`, `cbsp_sph_n`, `fr_current`, `fr_depth`, `fr_game_ticks`, `fr_ids`, `fr_ring_i`, `nm_cyc`, `nm_n`, `nm_rc`, `nm_rn`, `nm_tc`, `nm_tn`, `telem_applied`, `telem_apply_req`, `telem_autorecover`, `telem_bugcheck_req`, `telem_fatal_n`, `telem_flush_req`, `telem_hang_req`, `telem_kbc_entry`, `telem_kbc_fn`, `telem_kbc_mode`, `telem_kbc_n`, `telem_kbc_nest`, `telem_kbc_orig`, `telem_kbc_page`, `telem_kbc_prev`, `telem_kbc_state`, `telem_kexec_addr`, `telem_launch_req`, `telem_map_go`, `telem_map_req` (+42; see source)
- Calls modules: `src/dev/burst.c`, `src/dev/disk_sim.c`, `src/dev/dv_mem.c`, `src/dev/fr.c`, `src/dev/hang.c`, `src/dev/hl315.c`, `src/dev/mem64.c`, `src/dev/prof.c`, `src/dev/psub.c`, `src/dev/s291.c`, `src/dev/scall.c`, `src/dev/trap163.c`, `src/dev/xl/xl.c`, `src/fsx.c`, `src/gpu_own.c`, `src/helpers.h`, `src/interp.c`, `src/pf.h`, `src/seam.c`, `src/shotfs.c`
- Called by modules: `src/asm/10_core_hooks.asm`, `src/asm/70_crash.asm`, `src/dev/62_telem.asm`, `src/dev/63_tick_study.asm`, `src/dev/burst.c`, `src/dev/cv0.c`, `src/dev/disk_sim.c`, `src/dev/fr.c`, `src/dev/psub.c`, `src/dev/s291.c`, `src/dev/trap163.c`, `src/dev/xl/xl.c`, `src/dev/xl/xq.c`, `src/gov.c`, `src/seam.c`, `src/seam_ctr.c`, `src/seam_model.c`
- Reads (candidate): `buf`, `cbsp_a_bf`, `cbsp_a_bsp`, `cbsp_a_fl`, `cbsp_bad_frac`, `cbsp_bad_other`, `cbsp_bad_ret`, `cbsp_cyc`, `cbsp_first`, `cbsp_flags`, `cbsp_n`, `cbsp_req`, `cbsp_res`, `cbsp_rng`, `cbsp_sph_bad`, `cbsp_sph_cyc`, `cbsp_sph_n`, `cbsp_sres`, `cbsp_sse`, `ds_req`, `ff`, `fr_current`, `fr_depth`, `fr_game_ticks`, `fr_ids`, `fr_ring_i`, `gov_allow`, `gov_cs_lv`, `gov_gpu_busy_last`, `gov_gpu_meas`, `gov_gpu_span_last`, `gov_hy_us`, `gov_kept`, `gov_last_bn`, `gov_last_cpu`, `gov_last_gpu`, `gov_last_lever`, `gov_last_lim`, `gov_last_met`, `gov_last_se`, `gov_last_state`, `gov_last_target`, `gov_lv`, `gov_meter`, `gov_policy`, `gov_pp_us`, `gov_probes`, `gov_res_F`, `gov_res_changes`, `gov_res_maxH`, `gov_res_steps`, `gown_chk`, `gown_ck`, `gown_cur`, `gown_dpc`, `gown_fatal`, `gown_fatal_ring`, `gown_first`, `gown_gen_all`, `gown_ri` (+115; see source)
- Writes (candidate, includes pointer arguments): `buf`, `cbsp_a_bf`, `cbsp_a_bsp`, `cbsp_a_fl`, `cbsp_a_p`, `cbsp_a_v`, `cbsp_bad_frac`, `cbsp_bad_other`, `cbsp_bad_ret`, `cbsp_cyc`, `cbsp_err`, `cbsp_first`, `cbsp_n`, `cbsp_req`, `cbsp_res`, `cbsp_rng`, `cbsp_sph_bad`, `cbsp_sph_cyc`, `cbsp_sph_n`, `cbsp_sres`, `cbsp_sse`, `ds_req`, `ff`, `fr_current`, `fr_depth`, `fr_game_ticks`, `fr_ids`, `fr_ring_i`, `gov_allow`, `gov_cs_lv`, `gov_gpu_busy_last`, `gov_gpu_span_last`, `gov_hy_us`, `gov_last_bn`, `gov_lv`, `gov_policy`, `gov_pp_us`, `gov_res_maxH`, `gown_chk`, `gown_ck`, `gown_cur`, `gown_dpc`, `gown_fatal`, `gown_first`, `gown_gen_all`, `gown_ri`, `gown_tcen`, `gown_tlast`, `gown_unbound`, `gph_avg`, `gr`, `gw_under`, `h`, `hg_hold`, `i`, `k`, `kbc_phys`, `nm_cyc`, `nm_n`, `nm_rc` (+97; see source)
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_POST`, `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/telem.c"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
  n2["src/asm/70_crash.asm"]
  n2 --> n0
  n3["src/dev/62_telem.asm"]
  n3 --> n0
  n4["src/dev/63_tick_study.asm"]
  n4 --> n0
  n5["src/dev/burst.c"]
  n0 --> n5
  n5 --> n0
  n6["src/dev/cv0.c"]
  n6 --> n0
  n7["src/dev/disk_sim.c"]
  n0 --> n7
  n7 --> n0
  n8["src/dev/dv_mem.c"]
  n0 --> n8
  n9["src/dev/fr.c"]
  n0 --> n9
  n9 --> n0
  n10["src/dev/hang.c"]
  n0 --> n10
  n11["src/dev/hl315.c"]
  n0 --> n11
  n12["src/dev/mem64.c"]
  n0 --> n12
  n13["src/dev/prof.c"]
  n0 --> n13
  n14["src/dev/psub.c"]
  n0 --> n14
  n14 --> n0
  n15["src/dev/s291.c"]
  n0 --> n15
  n15 --> n0
  n16["src/dev/scall.c"]
  n0 --> n16
  n17["src/dev/trap163.c"]
  n0 --> n17
  n17 --> n0
  n18["src/dev/xl/xl.c"]
  n0 --> n18
  n18 --> n0
  n19["src/dev/xl/xq.c"]
  n19 --> n0
  n20["src/fsx.c"]
  n0 --> n20
  n21["src/gov.c"]
  n21 --> n0
  n22["src/gpu_own.c"]
  n0 --> n22
  n23["src/helpers.h"]
  n0 --> n23
  n24["src/interp.c"]
  n0 --> n24
```
Diagram shows 24 neighbours; lists above include more.

## src/dev/trap163.c
Camera-cluster trap (FLIGHTREC: telem/study), armed by t163_on.

- Exports / asm entry labels (source candidates): `t163_check`, `t163_load`, `t163_snapshot`, `t163_tick`, `t163_wlog`
- Exported data (source candidates): `t163_cap`, `t163_ci`, `t163_force`, `t163_force_cl`, `t163_inr`, `t163_li`, `t163_logged`, `t163_logmax`, `t163_logp`, `t163_lring`, `t163_on`, `t163_seq`, `t163_snap`, `t163_st`, `t163_wi`, `t163_wlast`, `t163_wring`
- Calls modules: `src/dev/telem.c`, `src/fsx.c`
- Called by modules: `src/dev/62_telem.asm`, `src/dev/fr.c`, `src/dev/telem.c`
- Reads (candidate): `best`, `fr_current`, `fr_game_ticks`, `fx_busy`, `i`, `k`, `t163_cap`, `t163_ci`, `t163_cn`, `t163_force`, `t163_force_cl`, `t163_inr`, `t163_kn`, `t163_li`, `t163_logged`, `t163_logmax`, `t163_logp`, `t163_lring`, `t163_on`, `t163_seq`, `t163_snap`, `t163_st`, `t163_wi`, `t163_wlast`, `t163_wring`, `telem_presents`, `tl_src`
- Writes (candidate, includes pointer arguments): `best`, `i`, `k`, `t163_ci`, `t163_force`, `t163_force_cl`, `t163_inr`, `t163_kn`, `t163_li`, `t163_logged`, `t163_logp`, `t163_seq`, `t163_snap`, `t163_st`, `t163_wi`, `t163_wlast`, `telem_presents`, `tl_src`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/trap163.c"]
  n1["src/dev/62_telem.asm"]
  n1 --> n0
  n2["src/dev/fr.c"]
  n2 --> n0
  n3["src/dev/telem.c"]
  n0 --> n3
  n3 --> n0
  n4["src/fsx.c"]
  n0 --> n4
```

## src/dev/xl/xl.c
xl.c - #626 (parent #624 S2): the console side of the new PC link `xl`, UDP port 7721, beside telem.c (port 7720 stays as it is).

- Exports / asm entry labels (source candidates): `xl_ipin`, `xl_rx`
- Exported data (source candidates): `xl_ipid`, `xl_last_arp`, `xl_my_ip`, `xl_pc_ip`
- Calls modules: `src/dev/telem.c`, `src/dev/xl/xq.c`, `src/dev/xl/xs.c`, `src/dev/xl/xw.c`, `src/helpers.h`
- Called by modules: `src/dev/telem.c`, `src/dev/xl/xq.c`, `src/dev/xl/xs.c`, `src/dev/xl/xw.c`
- Reads (candidate): `best`, `i`, `k`, `ok`, `pf_tsc_us`, `seq`, `slot`, `struct`, `telem_my_ip`, `telem_presents`, `tl_src`, `xl_ipid`, `xl_last_arp`, `xl_my_ip`, `xl_opnames`, `xl_pc_ip`, `xl_ro`, `xl_stock`
- Writes (candidate, includes pointer arguments): `best`, `i`, `k`, `ok`, `seq`, `slot`, `struct`, `telem_reboot_req`, `tl_src`, `xl_ipid`, `xl_last_arp`, `xl_my_ip`, `xl_pc_ip`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/xl/xl.c"]
  n1["src/dev/telem.c"]
  n0 --> n1
  n1 --> n0
  n2["src/dev/xl/xq.c"]
  n0 --> n2
  n2 --> n0
  n3["src/dev/xl/xs.c"]
  n0 --> n3
  n3 --> n0
  n4["src/dev/xl/xw.c"]
  n0 --> n4
  n4 --> n0
  n5["src/helpers.h"]
  n0 --> n5
```

## src/dev/xl/xq.c
xq.c - #631 (parent #624 S6): the xl frame queue, pad injection, framebuffer grab, scene / map load. #included by xl.c (after xw.c, inside its general-regs-only region),

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): `xq_busymax`, `xq_cntbusy`, `xq_cycbusy`, `xq_oldeq`, `xq_out`, `xq_ph`, `xq_rn`, `xq_seq`, `xq_t0`, `xq_tk0`, `xq_ts`
- Calls modules: `src/dev/dv_mem.c`, `src/dev/telem.c`, `src/dev/xl/xl.c`, `src/fsx.c`, `src/gpu_ctx.c`, `src/gpu_own.c`, `src/helpers.h`, `src/pf.h`
- Called by modules: `src/dev/xl/xl.c`
- Reads (candidate): `g_resolve_state`, `g_vsk`, `h`, `i`, `k`, `okn`, `seq`, `struct`, `telem_launch_req`, `telem_map_go`, `telem_presents`, `telem_vp`, `xl_pc_ip`, `xq_busymax`, `xq_cntbusy`, `xq_cycbusy`, `xq_oldeq`, `xq_out`, `xq_ph`, `xq_rn`, `xq_seq`, `xq_t0`, `xq_tk0`, `xq_ts`
- Writes (candidate, includes pointer arguments): `g_resolve_state`, `g_vsk`, `h`, `i`, `k`, `okn`, `seq`, `telem_map_go`, `telem_map_req`, `telem_vp`, `tl_vp_age`, `xl_pc_ip`, `xq_busymax`, `xq_cntbusy`, `xq_cycbusy`, `xq_oldeq`, `xq_out`, `xq_ph`, `xq_rn`, `xq_seq`, `xq_t0`, `xq_tk0`, `xq_ts`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): `GOR_SHOT=21 at src/gpu_own.c:53`
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/xl/xq.c"]
  n1["src/dev/dv_mem.c"]
  n0 --> n1
  n2["src/dev/telem.c"]
  n0 --> n2
  n3["src/dev/xl/xl.c"]
  n0 --> n3
  n3 --> n0
  n4["src/fsx.c"]
  n0 --> n4
  n5["src/gpu_ctx.c"]
  n0 --> n5
  n6["src/gpu_own.c"]
  n0 --> n6
  n7["src/helpers.h"]
  n0 --> n7
  n8["src/pf.h"]
  n0 --> n8
```

## src/dev/xl/xs.c
xs.c - #633 (parent #624 S8): the xl stream registry. #included by xl.c after xq.c (inside its general-regs-only region), TELEM builds only.

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): `xs_pcyc`, `xs_pmax`, `xs_rmax`, `xs_rsum`, `xs_wlast`, `xs_wmax`, `xs_wsum`
- Calls modules: `src/dev/xl/xl.c`
- Called by modules: `src/dev/xl/xl.c`
- Reads (candidate): `h`, `i`, `k`, `struct`, `telem_presents`, `telem_ring_head`, `telem_ring_n`, `tl_bseq`, `tl_ring`, `xs_ct`, `xs_pcyc`, `xs_pmax`, `xs_tab`
- Writes (candidate, includes pointer arguments): `h`, `i`, `k`, `tl_bseq`, `tl_client_seen_this_capture`, `xs_ct`, `xs_pcyc`, `xs_pmax`, `xs_tab`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/dev/xl/xs.c"]
  n1["src/dev/xl/xl.c"]
  n0 --> n1
  n1 --> n0
```

## src/dev/xl/xw.c
xw.c - #629 (parent #624 S4): the xl worker thread and the bulk path. #included by xl.c (inside its general-regs-only region), TELEM builds only.

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): none observed
- Calls modules: `src/dev/xl/xl.c`, `src/helpers.h`, `src/pf.h`
- Called by modules: `src/dev/xl/xl.c`
- Reads (candidate): `d`, `dirs`, `h`, `i`, `k`, `miss`, `ok`, `own`, `pre`, `seq`, `slot`, `struct`, `xl_pc_ip`
- Writes (candidate, includes pointer arguments): `d`, `dirs`, `h`, `i`, `k`, `miss`, `ok`, `own`, `pre`, `slot`, `xl_pc_ip`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/dev/xl/xw.c"]
  n1["src/dev/xl/xl.c"]
  n0 --> n1
  n1 --> n0
  n2["src/helpers.h"]
  n0 --> n2
  n3["src/pf.h"]
  n0 --> n3
```

## src/fb_pool.c
fb_pool.c - the frame-buffer pool (memory module; #included by occ.c after gpu_ctx.c). Ported from 51_fb_pool.asm (#397, D-arch-118).

- Exports / asm entry labels (source candidates): `fb_pool_alloc`, `fb_pool_free`, `fb_pool_init`
- Exported data (source candidates): `g_fbpool_base`, `g_fbpool_bump`, `g_fbpool_end`, `g_fbpool_kernel`, `g_fbpool_last`, `g_fbpool_live`, `g_m64_fb`
- Calls modules: `src/dev/fr.c`
- Called by modules: `src/asm/10_core_hooks.asm`, `src/asm/45_occ_glue.asm`, `src/asm/60_debug_tools.asm`, `src/gpu_hybrid.c`, `src/gpu_resolve.c`, `src/gpu_surf.c`
- Reads (candidate): `at`, `g_fbpool_base`, `g_fbpool_bump`, `g_fbpool_end`, `g_fbpool_kernel`, `g_fbpool_last`, `g_fbpool_live`, `g_m64_fb`
- Writes (candidate, includes pointer arguments): `at`, `g_fbpool_base`, `g_fbpool_bump`, `g_fbpool_end`, `g_fbpool_kernel`, `g_fbpool_last`, `g_fbpool_live`, `g_m64_fb`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/fb_pool.c"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
  n2["src/asm/45_occ_glue.asm"]
  n2 --> n0
  n3["src/asm/60_debug_tools.asm"]
  n3 --> n0
  n4["src/dev/fr.c"]
  n0 --> n4
  n5["src/gpu_hybrid.c"]
  n5 --> n0
  n6["src/gpu_resolve.c"]
  n6 --> n0
  n7["src/gpu_surf.c"]
  n7 --> n0
```

## src/fctx.c
fctx.c - fc_window(): the window context, filled once per window (#139). Part of the C module: #included by src/occ_cull.c

- Exports / asm entry labels (source candidates): `fc_players`, `fc_window`
- Exported data (source candidates): `fc_fills`, `fc_stale`, `fc_w`, `fc_wnd`
- Calls modules: `src/hal/proj.c`
- Called by modules: `src/gpu_hybrid.c`, `src/occ_cull.c`
- Reads (candidate): `fc_fills`, `fc_w`, `fc_wnd`, `k`, `seq`, `v`
- Writes (candidate, includes pointer arguments): `fc_fills`, `fc_w`, `k`, `ok`, `seq`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_SKY`, `GM_WB`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30

```mermaid
flowchart LR
  n0["src/fctx.c"]
  n1["src/gpu_hybrid.c"]
  n1 --> n0
  n2["src/hal/proj.c"]
  n0 --> n2
  n3["src/occ_cull.c"]
  n3 --> n0
```

## src/features/shadows.c
L3 shadow blur skip and receiver clipping. Design: docs/modules/shadows.md.

- Exports / asm entry labels (source candidates): `shd_blur_wanted`, `shd_rank`, `shd_rdraw`, `shd_tex_index`, `shd_walk_begin`, `shd_walk_end`
- Exported data (source candidates): none observed
- Calls modules: `src/hal/cpu.h`, `src/hal/proj.c`, `src/hal/proj_tri.c`, `src/hal/rt.c`, `src/hal/scis.c`, `src/stock/stock.h`
- Called by modules: `src/shd_batch.c`
- Reads (candidate): `fc_w`, `h`, `ok`, `shd_S`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `fc_w`, `h`, `shd_S`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/features/shadows.c"]
  n1["src/hal/cpu.h"]
  n0 --> n1
  n2["src/hal/proj.c"]
  n0 --> n2
  n3["src/hal/proj_tri.c"]
  n0 --> n3
  n4["src/hal/rt.c"]
  n0 --> n4
  n5["src/hal/scis.c"]
  n0 --> n5
  n6["src/shd_batch.c"]
  n6 --> n0
  n7["src/stock/stock.h"]
  n0 --> n7
```

## src/fr_state.c
no resident bytes or instructions outside --telem. Included after the basic types.

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): none observed
- Calls modules: `src/dev/fr.c`
- Called by modules: none observed
- Reads (candidate): none observed
- Writes (candidate, includes pointer arguments): none observed
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/fr_state.c"]
  n1["src/dev/fr.c"]
  n0 --> n1
```

## src/fsx.c
fsx.c - stage B: the shared file layer (every flavour; release ships it), the Z: cache home, the ini and the crash / debug log.

- Exports / asm entry labels (source candidates): `fx_ini_load`, `fx_ini_save`, `fx_log_write`
- Exported data (source candidates): `at`, `best`, `dbg`, `fx_busy`, `fx_corrupt`, `fx_crash_path`, `fx_debug_path`, `fx_dmap_state`, `fx_dmap_status`, `fx_info`, `fx_ini_fail`, `fx_ini_saves`, `fx_ini_state`, `fx_ini_status`, `fx_last`, `fx_logfail`, `fx_logs`, `fx_logskip`, `fz_aa_del`, `fz_evict`, `fz_n`, `fz_state`, `fz_total`, `h`, `have`, `i`, `k`, `miss`, `ok`, `seq`, `slot`, `v`
- Calls modules: `src/crash_rel.c`, `src/dev/hang.c`, `src/helpers.h`
- Called by modules: `src/asm/60_debug_tools.asm`, `src/asm/70_crash.asm`, `src/dev/hang.c`, `src/dev/telem.c`, `src/dev/trap163.c`, `src/dev/xl/xq.c`, `src/playtest/pt_crash.c`, `src/seam.c`, `src/seam_model.c`, `src/seam_model_cache.c`, `src/shotfs.c`
- Reads (candidate): `at`, `dbg`, `fx_busy`, `fx_corrupt`, `fx_dbuf`, `fx_dm_dir`, `fx_dmap_state`, `fx_info`, `fx_ini_fail`, `fx_ini_path`, `fx_ini_saves`, `fx_ini_status`, `fx_last`, `fx_pb`, `fz_aa_del`, `fz_c`, `fz_clock`, `fz_dir`, `fz_evict`, `fz_home`, `fz_n`, `fz_pin`, `fz_root`, `fz_state`, `fz_tab`, `fz_total`, `h`, `i`, `k`, `lnk`, `ok`, `seq`, `slot`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `at`, `dbg`, `fx_busy`, `fx_corrupt`, `fx_dbuf`, `fx_dm_dir`, `fx_dmap_state`, `fx_dmap_status`, `fx_info`, `fx_ini_fail`, `fx_ini_path`, `fx_ini_saves`, `fx_ini_state`, `fx_ini_status`, `fx_last`, `fx_pb`, `fz_aa_del`, `fz_c`, `fz_clock`, `fz_dir`, `fz_evict`, `fz_home`, `fz_n`, `fz_pin`, `fz_root`, `fz_state`, `fz_tab`, `fz_total`, `h`, `i`, `k`, `lnk`, `ok`, `seq`, `struct`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/fsx.c"]
  n1["src/asm/60_debug_tools.asm"]
  n1 --> n0
  n2["src/asm/70_crash.asm"]
  n2 --> n0
  n3["src/crash_rel.c"]
  n0 --> n3
  n4["src/dev/hang.c"]
  n0 --> n4
  n4 --> n0
  n5["src/dev/telem.c"]
  n5 --> n0
  n6["src/dev/trap163.c"]
  n6 --> n0
  n7["src/dev/xl/xq.c"]
  n7 --> n0
  n8["src/helpers.h"]
  n0 --> n8
  n9["src/playtest/pt_crash.c"]
  n9 --> n0
  n10["src/seam.c"]
  n10 --> n0
  n11["src/seam_model.c"]
  n11 --> n0
  n12["src/seam_model_cache.c"]
  n12 --> n0
  n13["src/shotfs.c"]
  n13 --> n0
```

## src/gov.c
gov.c - UNIFIED GOVERNOR / SCHEDULER (#included by occ.c; design notes: docs/modules/governor.md).

- Exports / asm entry labels (source candidates): `gov_frame`, `gov_gpu_busy`, `gov_gpu_evidence`, `gov_reset`
- Exported data (source candidates): `gov_allow`, `gov_busy_pp`, `gov_cl_est`, `gov_cl_lv`, `gov_cs_changes`, `gov_cs_en`, `gov_cs_held`, `gov_cs_kept`, `gov_cs_lv`, `gov_cs_ptl`, `gov_cs_undone`, `gov_cyc_ip`, `gov_cyc_ptl`, `gov_declined`, `gov_fast`, `gov_fr_us`, `gov_gf_kept`, `gov_gf_n`, `gov_gf_ord`, `gov_gf_plans`, `gov_gf_rev`, `gov_gf_steps`, `gov_gf_trig`, `gov_gi_pace`, `gov_gi_seq`, `gov_gi_span`, `gov_gi_starve`, `gov_gi_wg`, `gov_gi_wk`, `gov_gm_c`, `gov_gm_g`, `gov_gm_mask`, `gov_gpu_busy_last`, `gov_gpu_lim`, `gov_gpu_meas`, `gov_gpu_med`, `gov_gpu_span_last`, `gov_gpu_why`, `gov_gw_us`, `gov_hist_head`, `gov_hy_us`, `gov_jg_band`, `gov_jg_gain`, `gov_jg_lever`, `gov_jg_lim`, `gov_jg_nz`, `gov_jg_own`, `gov_jg_vd`, `gov_kept`, `gov_last_bn` (+70; see source)
- Calls modules: `src/crash_rel.c`, `src/dev/hang.c`, `src/dev/telem.c`, `src/pf.c`, `src/pf.h`, `src/playtest/playtest.c`, `src/playtest/pt_crash.c`, `src/playtest/pt_rate.c`, `src/seam_hyb.c`
- Called by modules: `src/asm/42_gov_glue_ab.asm`, `src/asm/49_gpu_markers.asm`, `src/playtest/pt_rate.c`
- Reads (candidate): `ai_prev`, `aip_full`, `att_full`, `b`, `best`, `cl_keep`, `cl_max`, `cl_saved`, `cm_ai`, `cm_ptl`, `cm_tl`, `dev_total`, `gb_busy`, `gb_lmdone`, `gb_off`, `gb_prev`, `gcs_cpu0`, `gcs_hold`, `gcs_judge`, `gcs_k`, `gcs_lever`, `gcs_rest`, `gcs_room`, `gcs_se0`, `gcs_shold`, `gcs_since`, `gf_age`, `gf_c`, `gf_c0`, `gf_cont`, `gf_cool`, `gf_e`, `gf_g`, `gf_g0`, `gf_gn`, `gf_gs`, `gf_i`, `gf_l`, `gf_mask`, `gf_n`, `gf_ne`, `gf_ok`, `gf_pend`, `gf_ph`, `gf_phn`, `gl`, `gl_nog`, `gl_svd`, `glr`, `gov_allow`, `gov_cl_lv`, `gov_cs_changes`, `gov_cs_en`, `gov_cs_held`, `gov_cs_kept`, `gov_cs_lv`, `gov_cs_undone`, `gov_cyc_ptl`, `gov_declined`, `gov_fast` (+171; see source)
- Writes (candidate, includes pointer arguments): `ai_prev`, `aip_full`, `b`, `best`, `cl_keep`, `cl_max`, `cl_saved`, `cm_ai`, `cm_ptl`, `cm_tl`, `gb_busy`, `gb_lmdone`, `gb_off`, `gb_prev`, `gcs_cpu0`, `gcs_hold`, `gcs_judge`, `gcs_k`, `gcs_lever`, `gcs_rest`, `gcs_room`, `gcs_se0`, `gcs_shold`, `gcs_since`, `gf_age`, `gf_c`, `gf_c0`, `gf_cont`, `gf_cool`, `gf_e`, `gf_g`, `gf_g0`, `gf_gn`, `gf_gs`, `gf_i`, `gf_l`, `gf_mask`, `gf_n`, `gf_ne`, `gf_ok`, `gf_pend`, `gf_ph`, `gf_phn`, `gl`, `gl_nog`, `gl_svd`, `glr`, `gov_ai_lv`, `gov_allow`, `gov_busy_pp`, `gov_cl_est`, `gov_cl_lv`, `gov_cs_changes`, `gov_cs_held`, `gov_cs_kept`, `gov_cs_lv`, `gov_cs_ptl`, `gov_cs_undone`, `gov_cyc_ip`, `gov_cyc_ptl` (+177; see source)
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_LGT`, `GM_PRESENT`, `GM_SKY`, `GM_WB`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_LGT` marker: src/asm/40_gpu_timing.asm:35
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gov.c"]
  n1["src/asm/42_gov_glue_ab.asm"]
  n1 --> n0
  n2["src/asm/49_gpu_markers.asm"]
  n2 --> n0
  n3["src/crash_rel.c"]
  n0 --> n3
  n4["src/dev/hang.c"]
  n0 --> n4
  n5["src/dev/telem.c"]
  n0 --> n5
  n6["src/pf.c"]
  n0 --> n6
  n7["src/pf.h"]
  n0 --> n7
  n8["src/playtest/playtest.c"]
  n0 --> n8
  n9["src/playtest/pt_crash.c"]
  n0 --> n9
  n10["src/playtest/pt_rate.c"]
  n0 --> n10
  n10 --> n0
  n11["src/seam_hyb.c"]
  n0 --> n11
```

## src/gpu_arena.c
gpu_arena.c - the OFFSCREEN ARENA, stage S2 (design docs/modules/memory.md; owner

- Exports / asm entry labels (source candidates): `ar_hdr`, `ar_place`, `arena_bind`, `arena_switch`, `mm_batch_get`, `mm_batch_ok`, `mm_draw`, `mm_frame`, `mm_put`, `mm_q_live`, `mm_tex`, `mm_vp`, `mm_window`
- Exported data (source candidates): `ar_qbpp`, `arena_act`, `arena_app`, `arena_on`, `arena_st`, `mm_hmax`, `mm_st`
- Calls modules: `src/gpu_surf.c`, `src/occ.c`
- Called by modules: `src/asm/31_present_pacing.asm`, `src/asm/32_res_switch.asm`, `src/asm/40_gpu_timing.asm`, `src/dev/62_telem.asm`, `src/shd_batch.c`
- Reads (candidate): `ar_bytes`, `ar_h`, `ar_hslot`, `ar_lay`, `ar_lrel`, `ar_qbpp`, `ar_rt`, `ar_s`, `ar_touch`, `ar_va`, `arena_act`, `arena_on`, `arena_st`, `fc_wnd`, `h`, `i`, `k`, `mm_gen`, `mm_hmax`, `mm_ix`, `mm_lbytes`, `mm_live_gen`, `mm_loff`, `mm_lva`, `mm_s`, `mm_st`, `ok`, `slot`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `ar_bytes`, `ar_h`, `ar_lay`, `ar_lrel`, `ar_rt`, `ar_s`, `ar_touch`, `ar_va`, `arena_act`, `arena_app`, `arena_st`, `fc_wnd`, `h`, `i`, `k`, `mm_gen`, `mm_ix`, `mm_lbytes`, `mm_live_gen`, `mm_loff`, `mm_lva`, `mm_s`, `mm_st`, `ok`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`, `GM_WB`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gpu_arena.c"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
  n2["src/asm/32_res_switch.asm"]
  n2 --> n0
  n3["src/asm/40_gpu_timing.asm"]
  n3 --> n0
  n4["src/dev/62_telem.asm"]
  n4 --> n0
  n5["src/gpu_surf.c"]
  n0 --> n5
  n6["src/occ.c"]
  n0 --> n6
  n7["src/shd_batch.c"]
  n7 --> n0
```

## src/gpu_ctx.c
gpu_ctx.c - (1): save / restore of Halo's D3D state around a mod GPU pass (#included by occ.c, both

- Exports / asm entry labels (source candidates): `gpu_ctx_restore`, `gpu_ctx_save`, `gpu_ps_program`, `gpu_vs_fix`, `gpu_vs_keep`
- Exported data (source candidates): `g_vsm`, `g_vsm_inf`, `g_vsm_win`
- Calls modules: `src/occ.c`
- Called by modules: `src/dev/burst.c`, `src/dev/gocc.c`, `src/dev/gpu_pass.c`, `src/dev/occ_hyb.c`, `src/dev/xl/xq.c`, `src/gpu_hybrid.c`, `src/gpu_resolve.c`, `src/seam.c`, `src/seam_ctr.c`
- Reads (candidate): `g_vsm`, `h`, `i`, `k`, `slot`
- Writes (candidate, includes pointer arguments): `g_vsm`, `h`, `i`, `k`, `slot`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_POST`, `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gpu_ctx.c"]
  n1["src/dev/burst.c"]
  n1 --> n0
  n2["src/dev/gocc.c"]
  n2 --> n0
  n3["src/dev/gpu_pass.c"]
  n3 --> n0
  n4["src/dev/occ_hyb.c"]
  n4 --> n0
  n5["src/dev/xl/xq.c"]
  n5 --> n0
  n6["src/gpu_hybrid.c"]
  n6 --> n0
  n7["src/gpu_resolve.c"]
  n7 --> n0
  n8["src/occ.c"]
  n0 --> n8
  n9["src/seam.c"]
  n9 --> n0
  n10["src/seam_ctr.c"]
  n10 --> n0
```

## src/gpu_hybrid.c
gpu_hybrid.c - the hybrid: 480P WIDE / DYNAMIC resolution (the 3D view at internal resolution, HUD and menus at 720p) and the 480P ANA viewport map

- Exports / asm entry labels (source candidates): `cine_overlay`, `hy_rtt_begin`, `hy_rtt_present`, `hy_upscale_entry`, `hybrid_alloc`, `hybrid_begin`, `hybrid_end`, `hybrid_free`, `vp_halo`
- Exported data (source candidates): `g_hy_active`, `g_hy_k`, `g_hy_ok`, `g_hy_ou`, `g_hy_ov`, `g_hy_pitch`, `g_hy_rtt`, `g_hy_surf`, `g_hy_va`, `g_rtt_count`, `g_rtt_on`, `g_vp_on`
- Calls modules: `src/fb_pool.c`, `src/fctx.c`, `src/gpu_ctx.c`, `src/gpu_own.c`, `src/gpu_resolve.c`, `src/occ_objects.c`
- Called by modules: `src/asm/10_core_hooks.asm`, `src/asm/31_present_pacing.asm`, `src/asm/32_res_switch.asm`, `src/asm/35_hybrid_480w.asm`, `src/asm/40_gpu_timing.asm`
- Reads (candidate): `at`, `g_aa1p`, `g_aa1x_en`, `g_aa1x_surf`, `g_aa1x_va`, `g_hy_active`, `g_hy_k`, `g_hy_ou`, `g_hy_ov`, `g_hy_rtt`, `g_hy_surf`, `g_hy_va`, `g_res_cur`, `g_resolve_state`, `g_resolve_surf`, `g_resolve_va`, `g_rtt_count`, `g_rtt_on`, `g_vsk`, `h`, `hy_dc_1x`, `hy_dc_ms`, `hy_dc_scale`, `i`, `ok`, `rtt_alias`, `rtt_alias_data`, `rtt_halo_bb`, `rtt_size`, `set_filter`
- Writes (candidate, includes pointer arguments): `at`, `g_aa1p`, `g_aa1x_pass`, `g_aa1x_va`, `g_hy_active`, `g_hy_k`, `g_hy_ok`, `g_hy_ou`, `g_hy_ov`, `g_hy_pitch`, `g_hy_surf`, `g_hy_va`, `g_res_cur`, `g_resolve_push`, `g_resolve_state`, `g_resolve_va`, `g_rtt_count`, `g_rtt_on`, `g_vp_on`, `g_vsk`, `h`, `i`, `ok`, `rtt_alias`, `rtt_alias_data`, `rtt_halo_bb`, `rtt_size`, `set_filter`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`, `GM_WB`
- Ownership regions (ids do not imply order): `GOR_HYRT=19 at src/gpu_own.c:51`, `GOR_HYUP=17 at src/gpu_own.c:50`
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gpu_hybrid.c"]
  n1["src/asm/10_core_hooks.asm"]
  n1 --> n0
  n2["src/asm/31_present_pacing.asm"]
  n2 --> n0
  n3["src/asm/32_res_switch.asm"]
  n3 --> n0
  n4["src/asm/35_hybrid_480w.asm"]
  n4 --> n0
  n5["src/asm/40_gpu_timing.asm"]
  n5 --> n0
  n6["src/fb_pool.c"]
  n0 --> n6
  n7["src/fctx.c"]
  n0 --> n7
  n8["src/gpu_ctx.c"]
  n0 --> n8
  n9["src/gpu_own.c"]
  n0 --> n9
  n10["src/gpu_resolve.c"]
  n0 --> n10
  n11["src/occ_objects.c"]
  n0 --> n11
```

## src/gpu_own.c
gpu_own.c - : D3D ownership layer (#included by occ.c after gpu_push.c, every flavour). Design:

- Exports / asm entry labels (source candidates): `b42_clear`, `gown_begin`, `gown_bump`, `gown_clamp_rects`, `gown_clear`, `gown_clr_hook`, `gown_clrfix`, `gown_dpc_hook`, `gown_end`, `gown_frame`, `gown_idle`, `gown_pbj_race`, `gown_rawok`, `gown_report`, `gown_res_begin`, `gown_res_end`, `gown_stamp`
- Exported data (source candidates): `b42_magenta`, `gown_chk`, `gown_ck`, `gown_clr_pend`, `gown_clrfix_n`, `gown_cov`, `gown_cov0`, `gown_cur`, `gown_dpc`, `gown_fatal`, `gown_fatal_ring`, `gown_fbold`, `gown_first`, `gown_fput`, `gown_gen`, `gown_gen_all`, `gown_put0`, `gown_ri`, `gown_ring`, `gown_scan_max`, `gown_tcen`, `gown_tlast`, `gown_unbound`, `gown_vp`
- Calls modules: `src/dev/occ_hyb.c`, `src/gpu_push.c`, `src/occ_pbj.c`, `src/occ_tests.c`
- Called by modules: `src/asm/32_res_switch.asm`, `src/asm/34_msaa_resolve.asm`, `src/asm/40_gpu_timing.asm`, `src/asm/41_clear.asm`, `src/asm/49_gpu_markers.asm`, `src/dev/62_telem.asm`, `src/dev/burst.c`, `src/dev/cv0.c`, `src/dev/ea_skin.c`, `src/dev/gocc.c`, `src/dev/gpu_pass.c`, `src/dev/occ_hyb.c`, `src/dev/t0d.c`, `src/dev/telem.c`, `src/dev/xl/xq.c`, `src/gpu_hybrid.c`, `src/gpu_resolve.c`, `src/gpu_span.c`, `src/hal/scis.c`, `src/occ_pbj.c`, `src/seam.c`, `src/shd_batch.c`
- Reads (candidate): `at`, `b42_magenta`, `ff`, `gown_chk`, `gown_ck`, `gown_clr_color`, `gown_clr_pend`, `gown_clrfix_n`, `gown_cov0`, `gown_cur`, `gown_dpc`, `gown_fatal`, `gown_fatal_ring`, `gown_fbo`, `gown_fbold`, `gown_first`, `gown_fput`, `gown_gen`, `gown_gen_all`, `gown_halo_rt`, `gown_put0`, `gown_rc`, `gown_res_ms`, `gown_ri`, `gown_ring`, `gown_rt0`, `gown_rth`, `gown_scan_max`, `gown_tcen`, `gown_unbound`, `gown_vp`, `gr`, `gs_clip`, `gs_open`, `gs_rect`, `gs_seen`, `gs_surf`, `h`, `i`, `k`, `occ_valid`, `ok`, `pbc_on`, `pbc_pool`, `pbc_pool_sz`, `pbj_cov`, `slot`, `v`
- Writes (candidate, includes pointer arguments): `at`, `ff`, `gown_chk`, `gown_ck`, `gown_clr_color`, `gown_clr_pend`, `gown_clrfix_n`, `gown_cov`, `gown_cov0`, `gown_cur`, `gown_dpc`, `gown_fbo`, `gown_fbold`, `gown_first`, `gown_fput`, `gown_gen`, `gown_gen_all`, `gown_put0`, `gown_rc`, `gown_res_ms`, `gown_ri`, `gown_ring`, `gown_rt0`, `gown_rth`, `gown_tcen`, `gown_tlast`, `gown_unbound`, `gown_vp`, `gr`, `gs_clip`, `gs_open`, `gs_rect`, `gs_seen`, `gs_surf`, `h`, `i`, `k`, `occ_valid`, `ok`, `pbc_on`, `pbc_pool`, `slot`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_BSP1`, `GM_DC1`, `GM_DC2`, `GM_FLR`, `GM_FOG`, `GM_FXP`, `GM_LGT`, `GM_OBJ`, `GM_P1`, `GM_P2`, `GM_P3`, `GM_P4`, `GM_P6`, `GM_POST`, `GM_PREP`, `GM_PRESENT`, `GM_SCOPEA`, `GM_SCOPEB`, `GM_SHD`, `GM_SKY`, `GM_SPL`, `GM_TR1`, `GM_TR2`, `GM_TRS`, `GM_WAT`, `GM_WB`
- Ownership regions (ids do not imply order): `GOR_CLRFIX=2 at src/gpu_own.c:39`, `GOR_FRAME=15 at src/gpu_own.c:48`, `GOR_MASK=0 at src/gpu_own.c:58`, `GOR_PBJ=7 at src/gpu_own.c:44`, `GOR_RES=1 at src/gpu_own.c:38`
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PREP` marker: src/asm/40_gpu_timing.asm:31
  - `GM_OBJ` marker: src/asm/40_gpu_timing.asm:32
  - `GM_BSP1` marker: src/asm/40_gpu_timing.asm:33
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_LGT` marker: src/asm/40_gpu_timing.asm:35
  - `GM_DC1` marker: src/asm/40_gpu_timing.asm:36
  - `GM_SHD` marker: src/asm/40_gpu_timing.asm:37
  - `GM_DC2` marker: src/asm/40_gpu_timing.asm:38
  - `GM_SPL` marker: src/asm/40_gpu_timing.asm:39
  - `GM_P1` marker: src/asm/40_gpu_timing.asm:40
  - `GM_P2` marker: src/asm/40_gpu_timing.asm:41
  - `GM_P3` marker: src/asm/40_gpu_timing.asm:42
  - `GM_P4` marker: src/asm/40_gpu_timing.asm:43
  - `GM_TRS` marker: src/asm/40_gpu_timing.asm:44
  - `GM_P6` marker: src/asm/40_gpu_timing.asm:45
  - `GM_FXP` marker: src/asm/40_gpu_timing.asm:46
  - `GM_TR1` marker: src/asm/40_gpu_timing.asm:47
  - `GM_WAT` marker: src/asm/40_gpu_timing.asm:48
  - `GM_TR2` marker: src/asm/40_gpu_timing.asm:49
  - `GM_FOG` marker: src/asm/40_gpu_timing.asm:50
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_SCOPEA` marker: src/asm/40_gpu_timing.asm:52
  - `GM_SCOPEB` marker: src/asm/40_gpu_timing.asm:53
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gpu_own.c"]
  n1["src/asm/32_res_switch.asm"]
  n1 --> n0
  n2["src/asm/34_msaa_resolve.asm"]
  n2 --> n0
  n3["src/asm/40_gpu_timing.asm"]
  n3 --> n0
  n4["src/asm/41_clear.asm"]
  n4 --> n0
  n5["src/asm/49_gpu_markers.asm"]
  n5 --> n0
  n6["src/dev/62_telem.asm"]
  n6 --> n0
  n7["src/dev/burst.c"]
  n7 --> n0
  n8["src/dev/cv0.c"]
  n8 --> n0
  n9["src/dev/ea_skin.c"]
  n9 --> n0
  n10["src/dev/gocc.c"]
  n10 --> n0
  n11["src/dev/gpu_pass.c"]
  n11 --> n0
  n12["src/dev/occ_hyb.c"]
  n0 --> n12
  n12 --> n0
  n13["src/dev/t0d.c"]
  n13 --> n0
  n14["src/dev/telem.c"]
  n14 --> n0
  n15["src/dev/xl/xq.c"]
  n15 --> n0
  n16["src/gpu_hybrid.c"]
  n16 --> n0
  n17["src/gpu_push.c"]
  n0 --> n17
  n18["src/gpu_resolve.c"]
  n18 --> n0
  n19["src/gpu_span.c"]
  n19 --> n0
  n20["src/hal/scis.c"]
  n20 --> n0
  n21["src/occ_pbj.c"]
  n0 --> n21
  n21 --> n0
  n22["src/occ_tests.c"]
  n0 --> n22
  n23["src/seam.c"]
  n23 --> n0
  n24["src/shd_batch.c"]
  n24 --> n0
```

## src/gpu_push.c
gpu_push.c - (3): bounded-chunk push-buffer writer on top of D3D's MakeSpace (R-B6; #included by

- Exports / asm entry labels (source candidates): `push_begin`, `push_data`, `push_emit`, `push_end`, `push_hdr`, `push_kick`, `push_packet`
- Exported data (source candidates): `push_dwords`, `push_err`, `push_groups`
- Calls modules: none observed
- Called by modules: `src/dev/occ_hyb.c`, `src/dev/t0d.c`, `src/gpu_own.c`, `src/seam.c`
- Reads (candidate): `i`, `k`, `ok`, `pe_bad`, `pe_lim`, `pe_open`, `pe_p`, `pe_start`, `push_dwords`, `push_err`, `push_groups`, `v`
- Writes (candidate, includes pointer arguments): `i`, `k`, `ok`, `pe_bad`, `pe_lim`, `pe_open`, `pe_p`, `pe_start`, `push_dwords`, `push_err`, `push_groups`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_BSP1`, `GM_DC1`, `GM_DC2`, `GM_FLR`, `GM_FOG`, `GM_FXP`, `GM_LGT`, `GM_OBJ`, `GM_P1`, `GM_P2`, `GM_P3`, `GM_P4`, `GM_P6`, `GM_POST`, `GM_PREP`, `GM_PRESENT`, `GM_SCOPEA`, `GM_SCOPEB`, `GM_SHD`, `GM_SKY`, `GM_SPL`, `GM_TR1`, `GM_TR2`, `GM_TRS`, `GM_WAT`, `GM_WB`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PREP` marker: src/asm/40_gpu_timing.asm:31
  - `GM_OBJ` marker: src/asm/40_gpu_timing.asm:32
  - `GM_BSP1` marker: src/asm/40_gpu_timing.asm:33
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_LGT` marker: src/asm/40_gpu_timing.asm:35
  - `GM_DC1` marker: src/asm/40_gpu_timing.asm:36
  - `GM_SHD` marker: src/asm/40_gpu_timing.asm:37
  - `GM_DC2` marker: src/asm/40_gpu_timing.asm:38
  - `GM_SPL` marker: src/asm/40_gpu_timing.asm:39
  - `GM_P1` marker: src/asm/40_gpu_timing.asm:40
  - `GM_P2` marker: src/asm/40_gpu_timing.asm:41
  - `GM_P3` marker: src/asm/40_gpu_timing.asm:42
  - `GM_P4` marker: src/asm/40_gpu_timing.asm:43
  - `GM_TRS` marker: src/asm/40_gpu_timing.asm:44
  - `GM_P6` marker: src/asm/40_gpu_timing.asm:45
  - `GM_FXP` marker: src/asm/40_gpu_timing.asm:46
  - `GM_TR1` marker: src/asm/40_gpu_timing.asm:47
  - `GM_WAT` marker: src/asm/40_gpu_timing.asm:48
  - `GM_TR2` marker: src/asm/40_gpu_timing.asm:49
  - `GM_FOG` marker: src/asm/40_gpu_timing.asm:50
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_SCOPEA` marker: src/asm/40_gpu_timing.asm:52
  - `GM_SCOPEB` marker: src/asm/40_gpu_timing.asm:53
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gpu_push.c"]
  n1["src/dev/occ_hyb.c"]
  n1 --> n0
  n2["src/dev/t0d.c"]
  n2 --> n0
  n3["src/gpu_own.c"]
  n3 --> n0
  n4["src/seam.c"]
  n4 --> n0
```

## src/gpu_quad.c
gpu_quad.c - (5): screen-space quad through D3D's immediate-mode Begin / SetVertexData / End (#included by

- Exports / asm entry labels (source candidates): `gquad_draw`, `gquad_fvf`
- Exported data (source candidates): none observed
- Calls modules: none observed
- Called by modules: `src/dev/burst.c`, `src/seam_ctr.c`
- Reads (candidate): `cx`, `v`
- Writes (candidate, includes pointer arguments): `cx`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_POST`, `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gpu_quad.c"]
  n1["src/dev/burst.c"]
  n1 --> n0
  n2["src/seam_ctr.c"]
  n2 --> n0
```

## src/gpu_res.c
gpu_res.c - resolution-switch state, the screen-alias sync and the loading-screen override (gpu module; #included by occ.c after fb_pool.c).

- Exports / asm entry labels (source candidates): `loading_present`, `loading_tick`, `sync_screen_alias`
- Exported data (source candidates): `g_cur_bbcount`, `g_cur_ms`, `g_force_plain`, `g_loading_override`, `g_loading_req`, `g_loading_seen`, `g_res_cur`, `g_res_pending`, `g_resolve_surf`
- Calls modules: none observed
- Called by modules: `src/asm/31_present_pacing.asm`, `src/asm/51_fb_pool.asm`
- Reads (candidate): `g_cur_bbcount`, `g_cur_ms`, `g_loading_override`, `g_loading_seen`, `g_res_cur`, `g_resolve_surf`
- Writes (candidate, includes pointer arguments): `g_force_plain`, `g_loading_override`, `g_loading_req`, `g_loading_seen`, `g_res_cur`, `g_res_pending`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gpu_res.c"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
  n2["src/asm/51_fb_pool.asm"]
  n2 --> n0
```

## src/gpu_resolve.c
gpu_resolve.c - the MSAA resolve surface, the per-frame resolve, the 1x composite and flare visibility (gpu module; #included by occ.c after gpu_own.c).

- Exports / asm entry labels (source candidates): `aa1x_alloc`, `aa1x_begin`, `aa1x_free`, `aa1x_present`, `aa1x_setup_hook`, `msaa_resolve`, `resolve_alloc`, `resolve_free`, `tile1080_apply`, `vis_poll`, `vis_result`
- Exported data (source candidates): `g_aa1p`, `g_aa1x_count`, `g_aa1x_en`, `g_aa1x_halo_bb`, `g_aa1x_on`, `g_aa1x_pass`, `g_aa1x_pres`, `g_aa1x_surf`, `g_aa1x_va`, `g_resolve_count`, `g_resolve_frame_n`, `g_resolve_last_n`, `g_resolve_push`, `g_resolve_state`, `g_resolve_va`, `g_vis_dbg_exp`, `g_vis_dbg_raw`, `g_vis_div`, `g_vis_force`, `g_vis_late`, `g_vis_late_l`, `g_vsk`
- Calls modules: `src/fb_pool.c`, `src/gpu_ctx.c`, `src/gpu_own.c`, `src/pf.h`
- Called by modules: `src/asm/31_present_pacing.asm`, `src/asm/32_res_switch.asm`, `src/asm/34_msaa_resolve.asm`, `src/asm/40_gpu_timing.asm`, `src/gpu_hybrid.c`
- Reads (candidate): `dev_total`, `g_aa1x_count`, `g_aa1x_halo_bb`, `g_aa1x_pres`, `g_aa1x_surf`, `g_aa1x_va`, `g_res_cur`, `g_resolve_count`, `g_resolve_frame_n`, `g_resolve_state`, `g_resolve_surf`, `g_resolve_va`, `g_vis_dbg_exp`, `g_vis_div`, `g_vis_force`, `g_vis_late`, `g_vsk`, `h`, `i`, `pf_ps`, `pf_wait`, `vis_cache`, `vis_cnt`, `vis_pend`, `vis_ts`
- Writes (candidate, includes pointer arguments): `g_aa1x_count`, `g_aa1x_halo_bb`, `g_aa1x_on`, `g_aa1x_pres`, `g_aa1x_surf`, `g_aa1x_va`, `g_res_cur`, `g_resolve_count`, `g_resolve_frame_n`, `g_resolve_push`, `g_resolve_state`, `g_resolve_surf`, `g_resolve_va`, `g_vis_dbg_exp`, `g_vis_dbg_raw`, `g_vis_div`, `g_vis_late`, `g_vsk`, `i`, `pf_ps`, `pf_wait`, `vis_cache`, `vis_cnt`, `vis_pend`, `vis_ts`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_FLR`, `GM_PRESENT`
- Ownership regions (ids do not imply order): `GOR_HYRT=19 at src/gpu_own.c:51`, `GOR_RESOLVE=16 at src/gpu_own.c:49`
- Map evidence: none observed
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gpu_resolve.c"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
  n2["src/asm/32_res_switch.asm"]
  n2 --> n0
  n3["src/asm/34_msaa_resolve.asm"]
  n3 --> n0
  n4["src/asm/40_gpu_timing.asm"]
  n4 --> n0
  n5["src/fb_pool.c"]
  n0 --> n5
  n6["src/gpu_ctx.c"]
  n0 --> n6
  n7["src/gpu_hybrid.c"]
  n7 --> n0
  n8["src/gpu_own.c"]
  n0 --> n8
  n9["src/pf.h"]
  n0 --> n9
```

## src/gpu_rs.c
Render-state/pixel-shader encodings and stage helper shared by seam.c and

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): none observed
- Calls modules: none observed
- Called by modules: `src/dev/burst.c`, `src/seam.c`, `src/seam_ctr.c`
- Reads (candidate): none observed
- Writes (candidate, includes pointer arguments): none observed
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_POST`, `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gpu_rs.c"]
  n1["src/dev/burst.c"]
  n1 --> n0
  n2["src/seam.c"]
  n2 --> n0
  n3["src/seam_ctr.c"]
  n3 --> n0
```

## src/gpu_span.c
gpu_span.c - (4): GPU span meter for mod passes (#included by occ.c after gpu_push.c, release and telem

- Exports / asm entry labels (source candidates): `gspan_begin`, `gspan_end`, `gspan_frame`
- Exported data (source candidates): `gspan_frames`, `gspan_miss`, `gspan_us`, `gspan_valid`
- Calls modules: `src/gpu_own.c`
- Called by modules: `src/asm/31_present_pacing.asm`, `src/dev/burst.c`, `src/dev/cv0.c`, `src/dev/gpu_pass.c`, `src/dev/occ_hyb.c`, `src/dev/t0d.c`, `src/seam.c`, `src/seam_ctr.c`, `src/seam_p2.c`
- Reads (candidate): `gs_ent`, `gs_iss`, `gs_set`, `gspan_frames`, `gspan_miss`, `gspan_valid`
- Writes (candidate, includes pointer arguments): `gs_ent`, `gs_iss`, `gs_set`, `gspan_frames`, `gspan_miss`, `gspan_us`, `gspan_valid`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_FLR`, `GM_POST`, `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): `GOR_SPAN=6 at src/gpu_own.c:43`
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gpu_span.c"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
  n2["src/dev/burst.c"]
  n2 --> n0
  n3["src/dev/cv0.c"]
  n3 --> n0
  n4["src/dev/gpu_pass.c"]
  n4 --> n0
  n5["src/dev/occ_hyb.c"]
  n5 --> n0
  n6["src/dev/t0d.c"]
  n6 --> n0
  n7["src/gpu_own.c"]
  n0 --> n7
  n8["src/seam.c"]
  n8 --> n0
  n9["src/seam_ctr.c"]
  n9 --> n0
  n10["src/seam_p2.c"]
  n10 --> n0
```

## src/gpu_surf.c
gpu_surf.c - (2): own surfaces and surface / texture views for mod GPU passes (#included by occ.c after

- Exports / asm entry labels (source candidates): `gsurf_depth16`, `gsurf_hdr`, `gsurf_mode_alloc`, `gsurf_mode_free`, `gsurf_mode_free_all`, `gsurf_perm_alloc`, `gsurf_view`
- Exported data (source candidates): `fr_gs_mode_count`, `fr_gs_mode_peak`, `fr_gs_mode_size`, `fr_gs_mode_used`, `gsurf_mode_gen`, `gsurf_mode_va`, `gsurf_perm_bytes`, `gsurf_perm_fail`
- Calls modules: `src/fb_pool.c`, `src/occ.c`
- Called by modules: `src/asm/51_fb_pool.asm`, `src/dev/burst.c`, `src/dev/gpu_pass.c`, `src/dev/occ_hyb.c`, `src/gpu_arena.c`, `src/seam.c`, `src/seam_ctr.c`
- Reads (candidate): `fr_gs_mode_count`, `fr_gs_mode_peak`, `fr_gs_mode_size`, `fr_gs_mode_used`, `gsurf_mode_gen`, `gsurf_mode_va`, `gsurf_perm_bytes`, `gsurf_perm_fail`, `h`, `i`, `v`
- Writes (candidate, includes pointer arguments): `fr_gs_mode_count`, `fr_gs_mode_peak`, `fr_gs_mode_size`, `fr_gs_mode_used`, `gsurf_mode_gen`, `gsurf_mode_va`, `gsurf_perm_bytes`, `gsurf_perm_fail`, `h`, `i`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_POST`, `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/gpu_surf.c"]
  n1["src/asm/51_fb_pool.asm"]
  n1 --> n0
  n2["src/dev/burst.c"]
  n2 --> n0
  n3["src/dev/gpu_pass.c"]
  n3 --> n0
  n4["src/dev/occ_hyb.c"]
  n4 --> n0
  n5["src/fb_pool.c"]
  n0 --> n5
  n6["src/gpu_arena.c"]
  n6 --> n0
  n7["src/occ.c"]
  n0 --> n7
  n8["src/seam.c"]
  n8 --> n0
  n9["src/seam_ctr.c"]
  n9 --> n0
```

## src/hal/proj.c
Shadow projection preserves the assembly float-operation order (scalar SSE,

- Exports / asm entry labels (source candidates): `proj_obb`, `proj_view`, `rect_fb_from_ndc`
- Exported data (source candidates): none observed
- Calls modules: `src/hal/proj_int.h`, `src/stock/stock.h`
- Called by modules: `src/fctx.c`, `src/features/shadows.c`
- Reads (candidate): `h`, `i`, `pj_box_edges`, `struct`, `tx0`, `ty1`, `v`
- Writes (candidate, includes pointer arguments): `h`, `i`, `pj_box_edges`, `tx0`, `ty1`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30

```mermaid
flowchart LR
  n0["src/hal/proj.c"]
  n1["src/fctx.c"]
  n1 --> n0
  n2["src/features/shadows.c"]
  n2 --> n0
  n3["src/hal/proj_int.h"]
  n0 --> n3
  n4["src/stock/stock.h"]
  n0 --> n4
```

## src/hal/proj_tri.c
L1 hal/proj, receiver-triangle clip (split from proj.c so the ship state, which never clips, links none of it).

- Exports / asm entry labels (source candidates): `proj_tris`
- Exported data (source candidates): none observed
- Calls modules: `src/hal/proj_int.h`, `src/stock/stock.h`
- Called by modules: `src/features/shadows.c`
- Reads (candidate): `i`, `k`, `v`
- Writes (candidate, includes pointer arguments): `i`, `k`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/hal/proj_tri.c"]
  n1["src/features/shadows.c"]
  n1 --> n0
  n2["src/hal/proj_int.h"]
  n0 --> n2
  n3["src/stock/stock.h"]
  n0 --> n3
```

## src/hal/rt.c
L1 hal/rt (B1): bound target query + the one hal render-target setter. Integer-only (built -mgeneral-regs-only:

- Exports / asm entry labels (source candidates): `rect_rt_from_fb`, `rt_bind`, `rt_current`
- Exported data (source candidates): none observed
- Calls modules: `src/hal/scis.c`, `src/stock/stock.h`
- Called by modules: `src/features/shadows.c`, `src/hal/scis.c`
- Reads (candidate): `at`, `h`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `at`, `h`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/hal/rt.c"]
  n1["src/features/shadows.c"]
  n1 --> n0
  n2["src/hal/scis.c"]
  n0 --> n2
  n2 --> n0
  n3["src/stock/stock.h"]
  n0 --> n3
```

## src/hal/scis.c
L1 hal/scis (B1): the one mod scissor setter / clearer. Integer-only (-mgeneral-regs-only). Release: no mutable state

- Exports / asm entry labels (source candidates): `scis_query`, `scis_reset`, `scis_set`, `scis_verify`
- Exported data (source candidates): none observed
- Calls modules: `src/gpu_own.c`, `src/hal/rt.c`, `src/stock/stock.h`
- Called by modules: `src/features/shadows.c`, `src/hal/rt.c`
- Reads (candidate): `h`, `i`, `k`, `scis_C`, `scis_fill`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `i`, `k`, `scis_C`, `scis_fill`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): `GOR_SCIS=25 at src/hal/gown_ids.h:4`
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/hal/scis.c"]
  n1["src/features/shadows.c"]
  n1 --> n0
  n2["src/gpu_own.c"]
  n0 --> n2
  n3["src/hal/rt.c"]
  n0 --> n3
  n3 --> n0
  n4["src/stock/stock.h"]
  n0 --> n4
```

## src/halo720.asm
HALO 720  -  Halo: Combat Evolved (Xbox, NTSC 1.0) HD / mod-menu XBE

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): none observed
- Calls modules: none observed
- Called by modules: none observed
- Reads (candidate): none observed
- Writes (candidate, includes pointer arguments): none observed
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

## src/interp.c
interp.c - FRAME INTERPOLATION (included at the end of occ.c: same module, same rules:

- Exports / asm entry labels (source candidates): `ip_begin`, `ip_end`, `ip_tick`
- Exported data (source candidates): `i3_ab`, `i3_c`, `i3_chk`, `i3_en`, `i3_m0`, `i3_m1`, `i3_n`, `i3_x`, `ip_alpha`, `ip_alpha1000`, `ip_aux`, `ip_bhash`, `ip_big`, `ip_big_peak`, `ip_fmax`, `ip_frame`, `ip_hash`, `ip_hdr_on`, `ip_huge`, `ip_huge_peak`, `ip_lazy`, `ip_lazy_frames`, `ip_lazy_n`, `ip_low`, `ip_nsv`, `ip_nticks`, `ip_on`, `ip_peak`, `ip_pf_nodes`, `ip_pf_nodes_pk`, `ip_pf_obj`, `ip_pf_obj_pk`, `ip_pfd`, `ip_pffix`, `ip_pfh`, `ip_pfm`, `ip_pool`, `ip_pool_n`, `ip_prev`, `ip_quiet`, `ip_ready`, `ip_save`, `ip_save_n`, `ip_seen`, `ip_seen_on`, `ip_svl`, `ip_ticked`, `ip_unseen`, `ip_unseen_pk`, `ip_w_nodes` (+3; see source)
- Calls modules: `src/helpers.h`
- Called by modules: `src/asm/31_present_pacing.asm`, `src/dev/telem.c`, `src/seam_pf.c`, `src/tick.c`
- Reads (candidate): `h`, `i`, `i3_c`, `i3_m0`, `i3_m1`, `i3_n`, `i3_p0`, `i3_p1`, `i3_t`, `ip_alpha1000`, `ip_aux`, `ip_bhash`, `ip_big`, `ip_big_peak`, `ip_cam_cut`, `ip_cam_have`, `ip_cam_last`, `ip_cam_prev`, `ip_cam_save`, `ip_fhold`, `ip_fmax`, `ip_frame`, `ip_hash`, `ip_hdr_on`, `ip_huge`, `ip_huge_peak`, `ip_hvalid`, `ip_lazy`, `ip_lazy_frames`, `ip_lazy_n`, `ip_low`, `ip_nsv`, `ip_nticks`, `ip_on`, `ip_peak`, `ip_pf_nodes`, `ip_pf_nodes_pk`, `ip_pf_obj`, `ip_pf_obj_pk`, `ip_pfd`, `ip_pffix`, `ip_pfh`, `ip_pfm`, `ip_pool`, `ip_pool_n`, `ip_prev`, `ip_quiet`, `ip_ready`, `ip_save`, `ip_save_n`, `ip_seen`, `ip_seen_on`, `ip_svl`, `ip_ticked`, `ip_unseen`, `ip_unseen_pk`, `ip_w_nodes`, `ip_w_nodes_pk`, `ip_w_obj`, `ip_w_obj_pk` (+6; see source)
- Writes (candidate, includes pointer arguments): `h`, `i`, `i3_c`, `i3_m0`, `i3_m1`, `i3_n`, `i3_p0`, `i3_p1`, `i3_t`, `ip_alpha`, `ip_alpha1000`, `ip_aux`, `ip_bhash`, `ip_big`, `ip_big_peak`, `ip_cam_cut`, `ip_cam_have`, `ip_cam_last`, `ip_cam_prev`, `ip_cam_save`, `ip_fhold`, `ip_fmax`, `ip_frame`, `ip_hash`, `ip_hdr_on`, `ip_huge`, `ip_huge_peak`, `ip_hvalid`, `ip_lazy`, `ip_lazy_frames`, `ip_lazy_n`, `ip_low`, `ip_nsv`, `ip_nticks`, `ip_on`, `ip_peak`, `ip_pf_nodes`, `ip_pf_nodes_pk`, `ip_pf_obj`, `ip_pf_obj_pk`, `ip_pfd`, `ip_pffix`, `ip_pfh`, `ip_pfm`, `ip_pool`, `ip_prev`, `ip_quiet`, `ip_ready`, `ip_save`, `ip_seen`, `ip_seen_on`, `ip_svl`, `ip_ticked`, `ip_unseen`, `ip_unseen_pk`, `ip_w_nodes`, `ip_w_nodes_pk`, `ip_w_obj`, `ip_w_obj_pk`, `k` (+3; see source)
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/interp.c"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
  n2["src/dev/telem.c"]
  n2 --> n0
  n3["src/helpers.h"]
  n0 --> n3
  n4["src/seam_pf.c"]
  n4 --> n0
  n5["src/tick.c"]
  n5 --> n0
```

## src/occ.c
occ.c - CPU occlusion buffer (MEASUREMENT prototype).

- Exports / asm entry labels (source candidates): `memcpy`, `memset`, `occ_frame`, `occ_ov_syms`, `occ_publish`
- Exported data (source candidates): `cbsp_sse`, `front`, `occ_frame_no`, `occ_last`, `occ_st`, `occ_valid`, `occ_vcount`, `occ_win_id`, `occ_zb`, `ocs`, `ocs_ph`
- Calls modules: `src/dev/cv0.c`, `src/dev/gocc.c`, `src/dev/occ_hyb.c`, `src/dev/t0d.c`, `src/hal/fmath.h`, `src/occ_draw.c`, `src/occ_raster.c`
- Called by modules: `src/asm/45_occ_glue.asm`, `src/dev/burst.c`, `src/dev/dv_mem.c`, `src/dev/fr.c`, `src/dev/occ_hyb.c`, `src/gpu_arena.c`, `src/gpu_ctx.c`, `src/gpu_surf.c`, `src/occ_cull.c`, `src/occ_draw.c`, `src/occ_level.c`, `src/occ_objects.c`, `src/occ_raster.c`, `src/occ_scenery.c`, `src/occ_tests.c`, `src/seam.c`, `src/seam_hyb.c`, `src/seam_model.c`, `src/seam_model_cache.c`, `src/seam_skin.c`
- Reads (candidate): `cF`, `cP`, `cR`, `cU`, `fc_w`, `front`, `i`, `occ_bf_skip`, `occ_frame_no`, `occ_mism`, `occ_pdbg_n`, `occ_st`, `occ_tiny_skip`, `occ_win_id`, `occ_wneg`, `occ_wpos`, `occ_zb`, `pf_cnt`, `pf_cyc`, `pf_pn`, `pf_ps`, `pf_us`, `sxk`, `syk`, `tx0`, `ty1`, `v`, `zb_clr`, `zx0`, `zx1`
- Writes (candidate, includes pointer arguments): `cF`, `cP`, `cR`, `cU`, `front`, `hiz_ok`, `hy_primary`, `hyb_used`, `i`, `occ_bf_skip`, `occ_frame_no`, `occ_last`, `occ_mism0`, `occ_pdbg_n`, `occ_rec_n`, `occ_st`, `occ_tiny_skip`, `occ_valid`, `occ_win_id`, `occ_wneg`, `occ_wpos`, `pf_cnt`, `pf_cyc`, `pf_pn`, `pf_ps`, `pf_us`, `sxk`, `syk`, `tx0`, `ty1`, `v`, `zb_clr`, `zx0`, `zx1`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_FLR`, `GM_POST`, `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/occ.c"]
  n1["src/asm/45_occ_glue.asm"]
  n1 --> n0
  n2["src/dev/burst.c"]
  n2 --> n0
  n3["src/dev/cv0.c"]
  n0 --> n3
  n4["src/dev/dv_mem.c"]
  n4 --> n0
  n5["src/dev/fr.c"]
  n5 --> n0
  n6["src/dev/gocc.c"]
  n0 --> n6
  n7["src/dev/occ_hyb.c"]
  n0 --> n7
  n7 --> n0
  n8["src/dev/t0d.c"]
  n0 --> n8
  n9["src/gpu_arena.c"]
  n9 --> n0
  n10["src/gpu_ctx.c"]
  n10 --> n0
  n11["src/gpu_surf.c"]
  n11 --> n0
  n12["src/hal/fmath.h"]
  n0 --> n12
  n13["src/occ_cull.c"]
  n13 --> n0
  n14["src/occ_draw.c"]
  n0 --> n14
  n14 --> n0
  n15["src/occ_level.c"]
  n15 --> n0
  n16["src/occ_objects.c"]
  n16 --> n0
  n17["src/occ_raster.c"]
  n0 --> n17
  n17 --> n0
  n18["src/occ_scenery.c"]
  n18 --> n0
  n19["src/occ_tests.c"]
  n19 --> n0
  n20["src/seam.c"]
  n20 --> n0
  n21["src/seam_hyb.c"]
  n21 --> n0
  n22["src/seam_model.c"]
  n22 --> n0
  n23["src/seam_model_cache.c"]
  n23 --> n0
  n24["src/seam_skin.c"]
  n24 --> n0
```

## src/occ_cull.c
occ_cull.c - level culling: BSP occluder ranges, undo log (occ_restore), tri_exact / tri_hidden, occ_cull_ranges.

- Exports / asm entry labels (source candidates): `occ_bsp_range`, `occ_cull_ranges`, `occ_on_tick`, `occ_restore`, `occ_restore_win`
- Exported data (source candidates): `g_occ_last`, `g_occ_on`, `g_seam_occ`, `occ_early`, `occ_log`, `occ_log_cap`, `occ_log_n`, `occ_restore_drop`, `occ_tri_exact`
- Calls modules: `src/dev/occ_hyb.c`, `src/fctx.c`, `src/hal/fmath.h`, `src/occ.c`, `src/occ_draw.c`, `src/occ_level.c`, `src/occ_raster.c`, `src/pf.h`, `src/seam.c`
- Called by modules: `src/asm/41_clear.asm`, `src/asm/45_occ_glue.asm`, `src/occ_level.c`
- Reads (candidate): `g_occ_last`, `g_seam_menu`, `g_seam_occ`, `h`, `hiz`, `hiz_ok`, `hizx`, `i`, `k`, `log_ib`, `nrng`, `occ_chk_i`, `occ_early`, `occ_log`, `occ_log_cap`, `occ_log_n`, `occ_mism`, `occ_mism0`, `occ_rec_on`, `occ_restore_drop`, `occ_st`, `occ_tri_exact`, `occ_valid`, `occ_vcount`, `occ_zb`, `ocs`, `rng`, `set_occ`, `vc_cur`
- Writes (candidate, includes pointer arguments): `d_osk`, `g_occ_last`, `g_occ_on`, `g_seam_menu`, `g_seam_occ`, `h`, `hiz`, `hiz_ok`, `i`, `k`, `log_ib`, `nrng`, `occ_chk_i`, `occ_early`, `occ_log`, `occ_log_n`, `occ_mism`, `occ_rec_on`, `occ_restore_drop`, `occ_rng_alpha`, `occ_st`, `occ_tri_exact`, `ocs`, `ocs_ph`, `rng`, `rtype`, `set_occ`, `t0d_ra`, `vc_cur`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_FLR`, `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/occ_cull.c"]
  n1["src/asm/41_clear.asm"]
  n1 --> n0
  n2["src/asm/45_occ_glue.asm"]
  n2 --> n0
  n3["src/dev/occ_hyb.c"]
  n0 --> n3
  n4["src/fctx.c"]
  n0 --> n4
  n5["src/hal/fmath.h"]
  n0 --> n5
  n6["src/occ.c"]
  n0 --> n6
  n7["src/occ_draw.c"]
  n0 --> n7
  n8["src/occ_level.c"]
  n0 --> n8
  n8 --> n0
  n9["src/occ_raster.c"]
  n0 --> n9
  n10["src/pf.h"]
  n0 --> n10
  n11["src/seam.c"]
  n0 --> n11
```

## src/occ_draw.c
occ_draw.c - SSE projection + view-space vertex cache, raster_clip, occ_draw, occ_objects.

- Exports / asm entry labels (source candidates): `occ_draw`
- Exported data (source candidates): `occ_bsp_cyc`, `occ_nclip`, `occ_pf`
- Calls modules: `src/hal/fmath.h`, `src/occ.c`, `src/occ_raster.c`, `src/pf.h`
- Called by modules: `src/occ.c`, `src/occ_cull.c`, `src/occ_scenery.c`
- Reads (candidate): `cF`, `cP`, `cR`, `cU`, `d_osk`, `gocc_used`, `hyb_used`, `i`, `k`, `occ_bsp_cyc`, `occ_frame_no`, `occ_nclip`, `occ_pf`, `occ_st`, `occ_tiny_bsp`, `occ_valid`, `occ_vcount`, `ocs`, `ocs_ph`, `pv_c0`, `pv_c1`, `pv_c2`, `pv_k`, `pv_kq`, `pv_o`, `pv_t`, `sxk`, `syk`, `tx0`, `ty1`, `v`, `vc_cur`, `vc_i`, `vc_s`, `vc_stamp`
- Writes (candidate, includes pointer arguments): `b8k`, `cF`, `cP`, `cR`, `cU`, `gocc_used`, `hyb_used`, `i`, `k`, `occ_bsp_cyc`, `occ_frame_no`, `occ_nclip`, `occ_pf`, `occ_st`, `occ_tiny_min`, `occ_vcount`, `ocs`, `ocs_ph`, `pv_c0`, `pv_c1`, `pv_c2`, `pv_k`, `pv_kq`, `pv_o`, `pv_t`, `rt_wind`, `rtype`, `sxk`, `syk`, `tx0`, `ty1`, `v`, `vc_cur`, `vc_i`, `vc_stamp`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_FLR`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34

```mermaid
flowchart LR
  n0["src/occ_draw.c"]
  n1["src/hal/fmath.h"]
  n0 --> n1
  n2["src/occ.c"]
  n0 --> n2
  n2 --> n0
  n3["src/occ_cull.c"]
  n3 --> n0
  n4["src/occ_raster.c"]
  n0 --> n4
  n5["src/occ_scenery.c"]
  n5 --> n0
  n6["src/pf.h"]
  n0 --> n6
```

## src/occ_level.c
occ_level.c - early env cull: range bounds + chunk boxes cache, compact index lists (occ_sub / occ_sub3).

- Exports / asm entry labels (source candidates): `occ_cull_early`, `occ_sub`, `occ_sub3`
- Exported data (source candidates): `occ_cbuf`, `occ_ch_on`, `occ_chmin`, `occ_cht`, `occ_cls_off`, `occ_osk_on`, `occ_rbc`, `occ_rk_chk`, `occ_rk_mode`, `occ_sub_ptr`, `occ_tc_on`, `rk_fallback`, `rk_false`, `rk_hit`, `rk_look`
- Calls modules: `src/dev/t0d.c`, `src/hal/fmath.h`, `src/occ.c`, `src/occ_cull.c`, `src/occ_raster.c`, `src/occ_tests.c`
- Called by modules: `src/asm/45_occ_glue.asm`, `src/occ_cull.c`
- Reads (candidate): `cht_cur`, `cpos`, `h`, `hiz_ok`, `hizx`, `htab`, `i`, `k`, `log_ib`, `nrng`, `occ_cbuf`, `occ_ch_on`, `occ_chmin`, `occ_cht`, `occ_cls_off`, `occ_early`, `occ_frame_no`, `occ_log`, `occ_log_cap`, `occ_log_n`, `occ_mism`, `occ_mism0`, `occ_osk_on`, `occ_pf`, `occ_rk_chk`, `occ_rk_mode`, `occ_st`, `occ_tc_on`, `occ_valid`, `ocs`, `ok`, `pf_cyc`, `rbc_ib`, `rk_fallback`, `rk_false`, `rk_full`, `rk_hit`, `rk_look`, `rng`, `struct`, `tv_used`, `v`, `vc_cur`
- Writes (candidate, includes pointer arguments): `cht_cur`, `cpos`, `h`, `htab`, `i`, `k`, `log_ib`, `occ_ch_on`, `occ_cht`, `occ_cls_off`, `occ_early`, `occ_log`, `occ_log_n`, `occ_mism`, `occ_pf`, `occ_rk_chk`, `occ_rk_mode`, `occ_st`, `occ_sub_ptr`, `ocs`, `ok`, `pf_cyc`, `rbc_ib`, `rk_fallback`, `rk_false`, `rk_full`, `rk_hit`, `rk_look`, `rng`, `rtype`, `struct`, `tv_used`, `v`, `vc_cur`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30

```mermaid
flowchart LR
  n0["src/occ_level.c"]
  n1["src/asm/45_occ_glue.asm"]
  n1 --> n0
  n2["src/dev/t0d.c"]
  n0 --> n2
  n3["src/hal/fmath.h"]
  n0 --> n3
  n4["src/occ.c"]
  n0 --> n4
  n5["src/occ_cull.c"]
  n0 --> n5
  n5 --> n0
  n6["src/occ_raster.c"]
  n0 --> n6
  n7["src/occ_tests.c"]
  n0 --> n7
```

## src/occ_objects.c
occ_objects.c - shadow test, objects front to back, transparent entries, per-part culling, transparent model parts.

- Exports / asm entry labels (source candidates): `hy_zoomed`, `occ_fx`, `occ_fx_submit`, `occ_obj_sort`, `occ_part`, `occ_shadow_gate`
- Exported data (source candidates): `hy_zoom_n`, `hy_zoom_ref`, `hy_zoom_t`, `occ_pcache`, `occ_pdbg`, `occ_pdbg_n`, `occ_sorted`
- Calls modules: `src/dev/ea_skin.c`, `src/dev/t0d.c`, `src/hal/fmath.h`, `src/helpers.h`, `src/occ.c`, `src/occ_raster.c`, `src/occ_tests.c`
- Called by modules: `src/asm/45_occ_glue.asm`, `src/gpu_hybrid.c`
- Reads (candidate): `fc_w`, `fxs`, `fxs_stamp`, `gov_ph`, `gov_shd_lv`, `h`, `hy_zoom_n`, `hy_zoom_ref`, `i`, `k`, `occ_pcache`, `occ_pdbg_n`, `occ_sorted`, `occ_st`, `occ_valid`, `occ_win_id`, `ok`, `ps_c`, `ps_mode`, `ps_r`, `sc`, `shd_lod_k`, `sort_key`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `fc_w`, `fxs`, `fxs_stamp`, `h`, `hy_zoom_n`, `hy_zoom_ref`, `hy_zoom_t`, `i`, `k`, `occ_pdbg`, `occ_pdbg_n`, `occ_sorted`, `occ_st`, `occ_valid`, `ok`, `ps_c`, `ps_mode`, `ps_r`, `rtype`, `rtype_sph`, `sc`, `sort_key`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_WB`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29

```mermaid
flowchart LR
  n0["src/occ_objects.c"]
  n1["src/asm/45_occ_glue.asm"]
  n1 --> n0
  n2["src/dev/ea_skin.c"]
  n0 --> n2
  n3["src/dev/t0d.c"]
  n0 --> n3
  n4["src/gpu_hybrid.c"]
  n4 --> n0
  n5["src/hal/fmath.h"]
  n0 --> n5
  n6["src/helpers.h"]
  n0 --> n6
  n7["src/occ.c"]
  n0 --> n7
  n8["src/occ_raster.c"]
  n0 --> n8
  n9["src/occ_tests.c"]
  n0 --> n9
```

## src/occ_pbj.c
occ_pbj.c - governor push-buffer index cache (JUMP replay).

- Exports / asm entry labels (source candidates): `pbj_commit`, `pbj_gen_flush`, `pbj_gpos`, `pbj_gpos_at`, `pbj_pick`, `pbj_seg_ok`
- Exported data (source candidates): `pbc_full`, `pbc_gen_seen`, `pbc_hi`, `pbc_hits`, `pbc_lo`, `pbc_mapgen`, `pbc_min`, `pbc_miss`, `pbc_on`, `pbc_pool`, `pbc_pool_sz`, `pbc_rerec`, `pbc_saved`, `pbc_used`, `pbj_busy`, `pbj_cov`, `pbj_cur`, `pbj_flush_lin`, `pbj_flush_req`, `pbj_flushes`, `pbj_gin`, `pbj_gout`, `pbj_k`, `pbj_lap`, `pbj_lapprev`, `pbj_nc`, `pbj_plast`, `pbj_reads`, `pbj_segbad`, `pbj_t5`, `pbj_t5n`, `pbj_tint`, `pbj_tlast`, `pbj_wlast`, `pbj_wraps`
- Calls modules: `src/dev/occ_hyb.c`, `src/gpu_own.c`
- Called by modules: `src/asm/53_cpu_levers.asm`, `src/dev/cv0.c`, `src/dev/occ_hyb.c`, `src/gpu_own.c`
- Reads (candidate): `h`, `i`, `k`, `pbc_full`, `pbc_gen_seen`, `pbc_hi`, `pbc_hits`, `pbc_lo`, `pbc_mapgen`, `pbc_min`, `pbc_miss`, `pbc_on`, `pbc_pool`, `pbc_pool_sz`, `pbc_rerec`, `pbc_saved`, `pbc_t`, `pbc_used`, `pbj_busy`, `pbj_c`, `pbj_cov`, `pbj_cur`, `pbj_flush_lin`, `pbj_flush_req`, `pbj_flushes`, `pbj_gin`, `pbj_gout`, `pbj_k`, `pbj_lap`, `pbj_lapprev`, `pbj_nc`, `pbj_plast`, `pbj_reads`, `pbj_segbad`, `pbj_t5`, `pbj_t5n`, `pbj_tint`, `pbj_tlast`, `pbj_wlast`, `pbj_wraps`, `struct`
- Writes (candidate, includes pointer arguments): `h`, `i`, `k`, `pbc_full`, `pbc_gen_seen`, `pbc_hits`, `pbc_miss`, `pbc_on`, `pbc_rerec`, `pbc_saved`, `pbc_t`, `pbc_used`, `pbj_busy`, `pbj_c`, `pbj_cov`, `pbj_cur`, `pbj_flush_lin`, `pbj_flush_req`, `pbj_flushes`, `pbj_gin`, `pbj_gout`, `pbj_lap`, `pbj_lapprev`, `pbj_nc`, `pbj_plast`, `pbj_reads`, `pbj_segbad`, `pbj_t5`, `pbj_t5n`, `pbj_tlast`, `pbj_wlast`, `pbj_wraps`, `struct`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/occ_pbj.c"]
  n1["src/asm/53_cpu_levers.asm"]
  n1 --> n0
  n2["src/dev/cv0.c"]
  n2 --> n0
  n3["src/dev/occ_hyb.c"]
  n0 --> n3
  n3 --> n0
  n4["src/gpu_own.c"]
  n0 --> n4
  n4 --> n0
```

## src/occ_raster.c
occ_raster.c - triangle raster into the depth buffer (span4 / raster), tile hi-Z, the test recorder, box_hidden.

- Exports / asm entry labels (source candidates): `occ_hiz_build`
- Exported data (source candidates): `occ_bf_skip`, `occ_rec`, `occ_rec_n`, `occ_rec_on`, `occ_tiny_bsp`, `occ_tiny_skip`, `occ_twosided`, `occ_wneg`, `occ_wpos`
- Calls modules: `src/hal/fmath.h`, `src/occ.c`
- Called by modules: `src/occ.c`, `src/occ_cull.c`, `src/occ_draw.c`, `src/occ_level.c`, `src/occ_objects.c`, `src/occ_scenery.c`, `src/occ_tests.c`
- Reads (candidate): `bh_k7fff`, `bh_k8000`, `bh_lmask`, `bh_rmask`, `front`, `h`, `hiz`, `hiz_ok`, `hizx`, `k`, `k8000`, `kx`, `occ_bf_skip`, `occ_rec`, `occ_rec_n`, `occ_rec_on`, `occ_st`, `occ_tiny_min`, `occ_tiny_skip`, `occ_twosided`, `occ_valid`, `occ_wneg`, `occ_wpos`, `occ_zb`, `rt_buf`, `rt_stride`, `rt_wind`, `rt_x0`, `rt_x1`, `rt_y0`, `rt_y1`, `rtype`, `struct`, `tx0`, `ty1`, `v`, `zx0`, `zx1`
- Writes (candidate, includes pointer arguments): `bh_lmask`, `bh_rmask`, `front`, `h`, `hiz`, `hiz_ok`, `hizx`, `k`, `k8000`, `kx`, `occ_bf_skip`, `occ_rec_n`, `occ_st`, `occ_tiny_skip`, `occ_twosided`, `occ_wneg`, `occ_wpos`, `rt_buf`, `rt_stride`, `rt_wind`, `rt_x0`, `rt_x1`, `rt_y0`, `rt_y1`, `rtype`, `tx0`, `ty1`, `v`, `zx0`, `zx1`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_FLR`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34

```mermaid
flowchart LR
  n0["src/occ_raster.c"]
  n1["src/hal/fmath.h"]
  n0 --> n1
  n2["src/occ.c"]
  n0 --> n2
  n2 --> n0
  n3["src/occ_cull.c"]
  n3 --> n0
  n4["src/occ_draw.c"]
  n4 --> n0
  n5["src/occ_level.c"]
  n5 --> n0
  n6["src/occ_objects.c"]
  n6 --> n0
  n7["src/occ_scenery.c"]
  n7 --> n0
  n8["src/occ_tests.c"]
  n8 --> n0
```

## src/occ_scenery.c
occ_scenery.c - scenery occluder cache + raster, debug dump header, decals, particles.

- Exports / asm entry labels (source candidates): `occ_decal`, `occ_dump_prep`, `occ_ptl_pre`, `occ_scen_begin`, `occ_scen_end`, `occ_scen_part`, `occ_scen_raster`
- Exported data (source candidates): `dch_hit`, `dch_miss`, `dch_off`, `dec_goff`, `g_sem_datum`, `occ_declod`, `occ_dumphdr`, `occ_sctri`, `so_dbgblk`, `so_dbgdata`, `so_dbgfmt`
- Calls modules: `src/dev/ea_skin.c`, `src/dev/t0d.c`, `src/hal/fmath.h`, `src/helpers.h`, `src/occ.c`, `src/occ_draw.c`, `src/occ_raster.c`, `src/occ_tests.c`, `src/seam_model.c`
- Called by modules: `src/asm/45_occ_glue.asm`, `src/asm/60_debug_tools.asm`, `src/seam_model.c`
- Reads (candidate): `dch_hit`, `dch_miss`, `dch_off`, `dch_t`, `dec_c`, `dec_ghead`, `dec_gnext`, `dec_goff`, `dec_gst`, `dec_gstamp`, `dec_lod_k`, `dec_n`, `dec_tag`, `dec_win`, `front`, `g_seam_on`, `gocc_used`, `gov_lv`, `h`, `i`, `k`, `occ_bf_skip`, `occ_declod`, `occ_frame_no`, `occ_last`, `occ_rec_n`, `occ_sctri`, `occ_st`, `occ_tiny_bsp`, `occ_twosided`, `occ_valid`, `pv_c0`, `pv_c1`, `pv_c2`, `pv_k`, `pv_kq`, `pv_o`, `pv_t`, `sc`, `sc_cur`, `sc_cur_build`, `sc_cur_n`, `sc_cur_nv`, `sc_cur_ok`, `sc_cur_sig`, `sc_cur_tri0`, `sc_cur_v0`, `sc_used`, `sh_cnt`, `so_res`, `so_sh`, `struct`, `sv_used`, `sxk`, `syk`, `t0d_scn`, `tx0`, `ty1`, `v`
- Writes (candidate, includes pointer arguments): `dch_hit`, `dch_miss`, `dch_t`, `dec_c`, `dec_ghead`, `dec_gnext`, `dec_gst`, `dec_gstamp`, `dec_n`, `dec_tag`, `dec_win`, `front`, `g_seam_on`, `g_sem_datum`, `gocc_used`, `h`, `i`, `k`, `occ_bf_skip`, `occ_declod`, `occ_dumphdr`, `occ_last`, `occ_st`, `occ_tiny_min`, `occ_twosided`, `rtype_sph`, `sc`, `sc_cur`, `sc_cur_build`, `sc_cur_n`, `sc_cur_nv`, `sc_cur_ok`, `sc_cur_sig`, `sc_cur_tri0`, `sc_cur_v0`, `sc_used`, `sh_cnt`, `so_dbgfmt`, `so_res`, `so_sh`, `struct`, `sv_used`, `sxk`, `syk`, `t0d_scn`, `t0d_sco`, `tx0`, `ty1`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/occ_scenery.c"]
  n1["src/asm/45_occ_glue.asm"]
  n1 --> n0
  n2["src/asm/60_debug_tools.asm"]
  n2 --> n0
  n3["src/dev/ea_skin.c"]
  n0 --> n3
  n4["src/dev/t0d.c"]
  n0 --> n4
  n5["src/hal/fmath.h"]
  n0 --> n5
  n6["src/helpers.h"]
  n0 --> n6
  n7["src/occ.c"]
  n0 --> n7
  n8["src/occ_draw.c"]
  n0 --> n8
  n9["src/occ_raster.c"]
  n0 --> n9
  n10["src/occ_tests.c"]
  n0 --> n10
  n11["src/seam_model.c"]
  n0 --> n11
  n11 --> n0
```

## src/occ_tests.c
occ_tests.c - object-level tests: temporal visible skip (vt), sphere / light / shadow box / aabb / object, partial occlusion rects, sky rects.

- Exports / asm entry labels (source candidates): `occ_bsp1_check`, `occ_clear_tiles`, `occ_light`, `occ_obj_rect`, `occ_sky_get`, `occ_sky_rects`, `occ_sky_tiles`, `occ_sphere`
- Exported data (source candidates): `occ_chk_i`, `occ_mism`, `occ_vt_on`
- Calls modules: `src/dev/t0d.c`, `src/helpers.h`, `src/occ.c`, `src/occ_raster.c`
- Called by modules: `src/asm/43_lights.asm`, `src/asm/45_occ_glue.asm`, `src/asm/46_sky.asm`, `src/gpu_own.c`, `src/occ_level.c`, `src/occ_objects.c`, `src/occ_scenery.c`, `src/seam_pf.c`
- Reads (candidate): `b8_0`, `b8k`, `best`, `cP`, `clr_n`, `clr_rc`, `h`, `hiz`, `hiz_ok`, `hizx`, `hyb_used`, `i`, `k`, `nrng`, `occ_chk_i`, `occ_frame_no`, `occ_mism`, `occ_rbc`, `occ_st`, `occ_valid`, `occ_vt_on`, `occ_win_id`, `occ_zb`, `rng`, `rtype_sph`, `skc`, `struct`, `sxk`, `syk`, `tx0`, `ty1`, `v`
- Writes (candidate, includes pointer arguments): `b8_0`, `best`, `clr_keep`, `clr_n`, `clr_rc`, `h`, `hiz`, `hizx`, `hyb_used`, `i`, `k`, `occ_chk_i`, `occ_mism`, `occ_st`, `rtype`, `skc`, `ty1`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30

```mermaid
flowchart LR
  n0["src/occ_tests.c"]
  n1["src/asm/43_lights.asm"]
  n1 --> n0
  n2["src/asm/45_occ_glue.asm"]
  n2 --> n0
  n3["src/asm/46_sky.asm"]
  n3 --> n0
  n4["src/dev/t0d.c"]
  n0 --> n4
  n5["src/gpu_own.c"]
  n5 --> n0
  n6["src/helpers.h"]
  n0 --> n6
  n7["src/occ.c"]
  n0 --> n7
  n8["src/occ_level.c"]
  n8 --> n0
  n9["src/occ_objects.c"]
  n9 --> n0
  n10["src/occ_raster.c"]
  n0 --> n10
  n11["src/occ_scenery.c"]
  n11 --> n0
  n12["src/seam_pf.c"]
  n12 --> n0
```

## src/pf.c
pf.c - the profiling module's FRAME CORE (#317 S1 = #327; was fa.c; #included by occ.c before gov.c; docs/modules/profiling.md, docs/modules/dev.md).

- Exports / asm entry labels (source candidates): `pf_cull_cyc`, `pf_pmc_boot`, `pf_pmc_rd`, `pf_rec_cyc`, `pf_tl_pmc`
- Exported data (source candidates): `b42_stop_tick`, `pf_cnt`, `pf_cull_last_cyc`, `pf_cyc`, `pf_gi_n`, `pf_gi_wk`, `pf_gnw`, `pf_gph_cpu`, `pf_gph_us`, `pf_gpp`, `pf_gsnap`, `pf_jit`, `pf_max`, `pf_mean`, `pf_n`, `pf_nbk`, `pf_nsite`, `pf_pmc`, `pf_pmc_ok`, `pf_pn`, `pf_ps`, `pf_ras_last`, `pf_ret`, `pf_seam_ovl`, `pf_stamp_cy`, `pf_stamps`, `pf_stamps_last`, `pf_stamps_rect_last`, `pf_t0`, `pf_tmp`, `pf_tsc_us`, `pf_us`, `pf_w0`, `pf_wait`, `pf_win`, `pf_wph_cpu`, `pf_wph_us`
- Calls modules: `src/pf.h`
- Called by modules: `src/dev/62_telem.asm`, `src/dev/t0d.c`, `src/gov.c`, `src/pf_ov.c`, `src/seam.c`, `src/seam_model.c`
- Reads (candidate): `dev_overhead_us`, `gov_busy_pp`, `gov_cyc_ip`, `gov_gi_pace`, `gov_gi_seq`, `gov_gi_span`, `gov_gi_starve`, `gov_gi_wg`, `gov_gi_wk`, `gov_gpu_busy_last`, `gov_meter`, `i`, `k`, `pf_cnt`, `pf_cyc`, `pf_fl0`, `pf_gb`, `pf_gm`, `pf_gn`, `pf_gp`, `pf_gph_cpu`, `pf_gph_us`, `pf_gs`, `pf_gseq`, `pf_gsnap`, `pf_gwg`, `pf_gwk`, `pf_jit`, `pf_jskip`, `pf_mean`, `pf_pmc`, `pf_pn`, `pf_ps`, `pf_seam_ovl`, `pf_stamp_cy`, `pf_stamps`, `pf_stamps_rec_last`, `pf_stamps_rect_last`, `pf_us`, `pf_vbl0`, `pf_wait`, `pf_win`, `pf_wm`, `pf_wn`, `pf_ws`, `seam_cpu_n`, `seam_cpu_us`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `gov_gi_seq`, `gov_gi_wg`, `gov_gpu_busy_last`, `i`, `k`, `pf_cnt`, `pf_cull_last_cyc`, `pf_cyc`, `pf_fl0`, `pf_gb`, `pf_gi_n`, `pf_gi_wk`, `pf_gm`, `pf_gn`, `pf_gnw`, `pf_gp`, `pf_gpp`, `pf_gs`, `pf_gseq`, `pf_gsnap`, `pf_gwg`, `pf_gwk`, `pf_jit`, `pf_max`, `pf_mean`, `pf_n`, `pf_pmc`, `pf_pmc_ok`, `pf_pn`, `pf_ps`, `pf_ras_last`, `pf_seam_ovl`, `pf_stamp_cy`, `pf_stamps`, `pf_stamps_last`, `pf_stamps_rec_last`, `pf_stamps_rect_last`, `pf_us`, `pf_vbl0`, `pf_win`, `pf_wm`, `pf_wn`, `pf_wph_cpu`, `pf_wph_us`, `pf_ws`, `seam_cpu_n`, `seam_cpu_us`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_BSP1`, `GM_DC1`, `GM_DC2`, `GM_FLR`, `GM_FOG`, `GM_FXP`, `GM_LGT`, `GM_OBJ`, `GM_P1`, `GM_P2`, `GM_P3`, `GM_P4`, `GM_P6`, `GM_POST`, `GM_PREP`, `GM_PRESENT`, `GM_SCOPEA`, `GM_SCOPEB`, `GM_SHD`, `GM_SKY`, `GM_SPL`, `GM_TR1`, `GM_TR2`, `GM_TRS`, `GM_WAT`, `GM_WB`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_WB` marker: src/asm/40_gpu_timing.asm:29
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PREP` marker: src/asm/40_gpu_timing.asm:31
  - `GM_OBJ` marker: src/asm/40_gpu_timing.asm:32
  - `GM_BSP1` marker: src/asm/40_gpu_timing.asm:33
  - `GM_FLR` marker: src/asm/40_gpu_timing.asm:34
  - `GM_LGT` marker: src/asm/40_gpu_timing.asm:35
  - `GM_DC1` marker: src/asm/40_gpu_timing.asm:36
  - `GM_SHD` marker: src/asm/40_gpu_timing.asm:37
  - `GM_DC2` marker: src/asm/40_gpu_timing.asm:38
  - `GM_SPL` marker: src/asm/40_gpu_timing.asm:39
  - `GM_P1` marker: src/asm/40_gpu_timing.asm:40
  - `GM_P2` marker: src/asm/40_gpu_timing.asm:41
  - `GM_P3` marker: src/asm/40_gpu_timing.asm:42
  - `GM_P4` marker: src/asm/40_gpu_timing.asm:43
  - `GM_TRS` marker: src/asm/40_gpu_timing.asm:44
  - `GM_P6` marker: src/asm/40_gpu_timing.asm:45
  - `GM_FXP` marker: src/asm/40_gpu_timing.asm:46
  - `GM_TR1` marker: src/asm/40_gpu_timing.asm:47
  - `GM_WAT` marker: src/asm/40_gpu_timing.asm:48
  - `GM_TR2` marker: src/asm/40_gpu_timing.asm:49
  - `GM_FOG` marker: src/asm/40_gpu_timing.asm:50
  - `GM_POST` marker: src/asm/40_gpu_timing.asm:51
  - `GM_SCOPEA` marker: src/asm/40_gpu_timing.asm:52
  - `GM_SCOPEB` marker: src/asm/40_gpu_timing.asm:53
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/pf.c"]
  n1["src/dev/62_telem.asm"]
  n1 --> n0
  n2["src/dev/t0d.c"]
  n2 --> n0
  n3["src/gov.c"]
  n3 --> n0
  n4["src/pf.h"]
  n0 --> n4
  n5["src/pf_ov.c"]
  n5 --> n0
  n6["src/seam.c"]
  n6 --> n0
  n7["src/seam_model.c"]
  n7 --> n0
```

## src/pf_ov.c
pf_ov.c - the stats overlay TEXT formatter (profiling module, S5a #349 of #342; docs/modules/profiling.md).

- Exports / asm entry labels (source candidates): `pf_ov_build`, `pf_ov_cycle`, `pf_ov_sync`
- Exported data (source candidates): `ov_rel`, `pf_ov_lv`
- Calls modules: `src/pf.c`, `src/pf.h`
- Called by modules: `src/asm/41_clear.asm`, `src/asm/42_gov_glue_ab.asm`, `src/asm/61_stats.asm`
- Reads (candidate): `cm_on`, `dev_max_us`, `dev_n`, `dev_sum_us`, `dev_total`, `g_seam_menu`, `g_seam_on`, `gov_kept`, `gov_last_bn`, `gov_last_cpu`, `gov_last_gpu`, `gov_last_target`, `gov_lv`, `gov_probes`, `i`, `k`, `occ_last`, `ok`, `ov_fine`, `ov_gg_us`, `ov_hint`, `ov_rel`, `ov_s`, `ov_sm_runs`, `ov_top`, `pf_gnw`, `pf_gpp`, `pf_mean`, `pf_ov_lv`, `pf_us`, `pf_win`, `pf_wph_cpu`, `pf_wph_us`, `seam_gpu_n`, `seam_gpu_us`, `seam_kst`, `seam_part`, `seam_rigid_n`, `seam_rigid_us`, `seam_rst`, `seam_runs`, `seam_sbl`, `seam_skin_n`, `seam_skin_us`, `set_stats`, `struct`, `telem_my_ip`, `telem_net_state`, `telem_pc_mac_ok`, `telem_rx`, `telem_stat`, `telem_tx_bc`, `telem_tx_uni`, `v`
- Writes (candidate, includes pointer arguments): `cm_on`, `dev_max_us`, `dev_n`, `dev_sum_us`, `g_seam_on`, `gov_kept`, `gov_last_bn`, `gov_last_cpu`, `gov_last_gpu`, `gov_last_target`, `gov_lv`, `gov_probes`, `i`, `k`, `occ_last`, `ov_fine`, `ov_gg_us`, `ov_hint`, `ov_s`, `ov_sm_runs`, `ov_top`, `pf_fl0`, `pf_gnw`, `pf_mean`, `pf_ov_lv`, `pf_ps`, `pf_us`, `pf_vbl0`, `pf_win`, `pf_wph_cpu`, `pf_wph_us`, `seam_cpu_n`, `seam_cpu_us`, `seam_gpu_n`, `seam_gpu_us`, `seam_kst`, `seam_part`, `seam_rigid_n`, `seam_rigid_us`, `seam_rst`, `seam_sbl`, `seam_skin_n`, `seam_skin_us`, `set_pstats`, `set_stats`, `telem_my_ip`, `telem_net_state`, `telem_pc_mac_ok`, `telem_rx`, `telem_stat`, `telem_tx_uni`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/pf_ov.c"]
  n1["src/asm/41_clear.asm"]
  n1 --> n0
  n2["src/asm/42_gov_glue_ab.asm"]
  n2 --> n0
  n3["src/asm/61_stats.asm"]
  n3 --> n0
  n4["src/pf.c"]
  n0 --> n4
  n5["src/pf.h"]
  n0 --> n5
```

## src/playtest/64_playtest.asm
PART 4b  PLAYTEST FLAVOUR (build.py --playtest only; design docs/modules/playtest.md, )

- Exports / asm entry labels (source candidates): `pt_boot`, `pt_ckpt_hook`, `pt_coreload_hook`, `pt_coresave_hook`, `pt_crash_shot`, `pt_crash_write`, `pt_draw`, `pt_file_path`, `pt_finish`, `pt_flush`, `pt_fwrite`, `pt_fwrite_acc`, `pt_idt_hook`, `pt_idt_restore`, `pt_in_gameplay`, `pt_last_state`, `pt_mkbugs`, `pt_new_folder`, `pt_notice`, `pt_overlay_flags`, `pt_put_settings`, `pt_revert_hook`, `pt_snapshot`, `pt_state_build`, `pt_test_crash`, `pt_tick`, `pt_tick_ms`, `pt_tsc_us`, `pt_ud_trap`, `pt_write`
- Exported data (source candidates): `g_pt_buf`, `g_pt_bytes`, `g_pt_capped`, `g_pt_cbuf`, `g_pt_chunks`, `g_pt_core_ok`, `g_pt_core_seen`, `g_pt_core_tsc`, `g_pt_corest`, `g_pt_cpfail`, `g_pt_crshot_skip`, `g_pt_cs_t0`, `g_pt_deleted`, `g_pt_dst`, `g_pt_end`, `g_pt_flush`, `g_pt_idle_t0`, `g_pt_idle_to`, `g_pt_loading`, `g_pt_ls_fail`, `g_pt_ls_h`, `g_pt_ls_skip`, `g_pt_ls_us`, `g_pt_maxchunk`, `g_pt_next`, `g_pt_ntext`, `g_pt_num`, `g_pt_nuntil`, `g_pt_ovl`, `g_pt_sb0`, `g_pt_shooting`, `g_pt_shot_exp`, `g_pt_shot_path`, `g_pt_shot_wr`, `g_pt_shotok`, `g_pt_src`, `g_pt_state`, `g_pt_t0`, `g_pt_t1`, `g_pt_tagtext`, `g_pt_test_crash`, `g_pt_tmp`, `g_pt_ud_orig`, `g_pt_wait`, `g_pt_wbuf`, `g_pt_wfail`, `g_pt_wlen`, `g_pt_written`, `k_pt_test_crash`, `pt_asm_max_v` (+57; see source)
- Calls modules: `src/asm/45_occ_glue.asm`, `src/asm/60_debug_tools.asm`, `src/asm/61_stats.asm`, `src/asm/70_crash.asm`, `src/dev/dv_mem.c`, `src/playtest/playtest.c`, `src/shotfs.c`
- Called by modules: `src/asm/20_menu.asm`, `src/asm/31_present_pacing.asm`, `src/asm/60_debug_tools.asm`, `src/asm/61_stats.asm`, `src/asm/70_crash.asm`, `src/dev/62_telem.asm`
- Reads (candidate): `bmp_hdr`, `f_iosb`, `g_cr_ctx`, `g_cr_rec`, `g_crash_buf`, `g_in_crash`, `g_loading_override`, `g_popts_dis`, `g_pt_buf`, `g_pt_bytes`, `g_pt_capped`, `g_pt_cbuf`, `g_pt_chunks`, `g_pt_core_ok`, `g_pt_core_seen`, `g_pt_core_tsc`, `g_pt_corest`, `g_pt_cpfail`, `g_pt_crshot_skip`, `g_pt_cs_t0`, `g_pt_deleted`, `g_pt_dst`, `g_pt_end`, `g_pt_flush`, `g_pt_loading`, `g_pt_ls_fail`, `g_pt_ls_h`, `g_pt_ls_skip`, `g_pt_ls_us`, `g_pt_maxchunk`, `g_pt_next`, `g_pt_num`, `g_pt_nuntil`, `g_pt_ovl`, `g_pt_sb0`, `g_pt_shooting`, `g_pt_shot_exp`, `g_pt_shot_wr`, `g_pt_shotok`, `g_pt_src`, `g_pt_state`, `g_pt_t0`, `g_pt_t1`, `g_pt_test_crash`, `g_pt_tmp`, `g_pt_ud_orig`, `g_pt_wait`, `g_pt_wbuf`, `g_pt_wfail`, `g_pt_wlen`, `g_pt_written`, `g_res_physH`, `g_res_physW`, `g_shot_custom`, `g_shot_ok`, `g_st_x1`, `hg_coreld`, `pt_idtr`, `pt_ls_iosb`, `pt_xmm0` (+5; see source)
- Writes (candidate, includes pointer arguments): `bmp_hdr`, `f_iosb`, `g_pt_buf`, `g_pt_bytes`, `g_pt_capped`, `g_pt_cbuf`, `g_pt_chunks`, `g_pt_core_ok`, `g_pt_core_seen`, `g_pt_core_tsc`, `g_pt_corest`, `g_pt_cpfail`, `g_pt_crshot_skip`, `g_pt_cs_t0`, `g_pt_deleted`, `g_pt_dst`, `g_pt_end`, `g_pt_flush`, `g_pt_ls_fail`, `g_pt_ls_h`, `g_pt_ls_skip`, `g_pt_ls_us`, `g_pt_maxchunk`, `g_pt_num`, `g_pt_nuntil`, `g_pt_ovl`, `g_pt_sb0`, `g_pt_shooting`, `g_pt_shot_path`, `g_pt_shot_wr`, `g_pt_shotok`, `g_pt_src`, `g_pt_state`, `g_pt_t0`, `g_pt_t1`, `g_pt_tmp`, `g_pt_ud_orig`, `g_pt_wait`, `g_pt_wbuf`, `g_pt_wfail`, `g_pt_wlen`, `g_pt_written`, `g_shot_ok`, `hg_coreld`, `pt_ls_iosb`, `pt_ud_ctx`, `pt_ud_rec`, `ptr_NtFlushBuffersFile`, `st_draw_bounds`, `st_draw_text`
- Address references (indirect access unknown): `busy`, `g_pt_ntext`, `g_pt_tagtext`, `have`, `k`, `k_shot_custom`, `ok`, `pt_dir`, `pt_flush_iosb`, `pt_ls_off`, `pt_nbuf`, `pt_path`, `pt_tag_bounds`, `pt_tag_bounds_w`, `pt_ud_ptrs`, `s_core_cleared`, `s_core_copied`, `s_core_dst`, `s_core_failed`, `s_core_notgame`, `s_core_open`, `s_core_src`, `s_core_timeout`, `s_empty`, `s_pt_bugs`, `s_pt_c0`, `s_pt_c1`, `s_pt_c2`, `s_pt_c3`, `s_pt_c4` (+29; see source)
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/playtest/64_playtest.asm"]
  n1["src/asm/20_menu.asm"]
  n1 --> n0
  n2["src/asm/31_present_pacing.asm"]
  n2 --> n0
  n3["src/asm/45_occ_glue.asm"]
  n0 --> n3
  n4["src/asm/60_debug_tools.asm"]
  n0 --> n4
  n4 --> n0
  n5["src/asm/61_stats.asm"]
  n0 --> n5
  n5 --> n0
  n6["src/asm/70_crash.asm"]
  n0 --> n6
  n6 --> n0
  n7["src/dev/62_telem.asm"]
  n7 --> n0
  n8["src/dev/dv_mem.c"]
  n0 --> n8
  n9["src/playtest/playtest.c"]
  n0 --> n9
  n10["src/shotfs.c"]
  n0 --> n10
```

## src/playtest/playtest.c
Included by playtest / ptagent (PLAYTEST) builds.

- Exports / asm entry labels (source candidates): `pt_frame`, `pt_state_fmt`
- Exported data (source candidates): `pt_ft`, `pt_ft_n`
- Calls modules: `src/playtest/pt_crash.c`
- Called by modules: `src/gov.c`, `src/playtest/64_playtest.asm`
- Reads (candidate): `gov_allow`, `gov_lv`, `gov_res_steps`, `h`, `i`, `k`, `pt_diff_names`, `pt_end`, `pt_ft`, `pt_ft_n`, `pt_kbc_n`, `pt_lever_names`, `pt_p`, `pt_valid`, `v`
- Writes (candidate, includes pointer arguments): `gov_allow`, `gov_lv`, `gov_res_steps`, `h`, `i`, `k`, `pt_diff_names`, `pt_end`, `pt_ft_n`, `pt_kbc_n`, `pt_lever_names`, `pt_p`, `pt_valid`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/playtest/playtest.c"]
  n1["src/gov.c"]
  n1 --> n0
  n2["src/playtest/64_playtest.asm"]
  n2 --> n0
  n3["src/playtest/pt_crash.c"]
  n0 --> n3
```

## src/playtest/pt_crash.c
pt_crash.c - the playtest flavour's kernel-stop record (#323, D-arch-91 / D-arch-92; parent #166, builds on #261).

- Exports / asm entry labels (source candidates): `pt_kbc_reset`, `rc_test_frame`
- Exported data (source candidates): `pt_kbc_n`
- Calls modules: `src/dev/dv_mem.c`, `src/dev/hang.c`, `src/fsx.c`, `src/helpers.h`
- Called by modules: `src/gov.c`, `src/playtest/playtest.c`
- Reads (candidate): `hg_reset`, `i`, `k`, `n`, `pc_nest`, `pc_pg`, `pc_phys`, `pt_kbc_n`
- Writes (candidate, includes pointer arguments): `hg_reset`, `i`, `k`, `n`, `pc_nest`, `pc_pg`, `pc_phys`, `pt_kbc_n`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/playtest/pt_crash.c"]
  n1["src/dev/dv_mem.c"]
  n0 --> n1
  n2["src/dev/hang.c"]
  n0 --> n2
  n3["src/fsx.c"]
  n0 --> n3
  n4["src/gov.c"]
  n4 --> n0
  n5["src/helpers.h"]
  n0 --> n5
  n6["src/playtest/playtest.c"]
  n6 --> n0
```

## src/playtest/pt_rate.c
pt_rate.c - #330 (D-arch-95 slice A, parent #329): RATING BUILDS. #included by gov.c (before the gov_frame wrapper) ONLY when the build has

- Exports / asm entry labels (source candidates): `rate_apply`, `rate_key`, `rate_label`, `rate_move`
- Exported data (source candidates): `rate_ip_en`, `rate_n`, `rate_step`
- Calls modules: `src/gov.c`
- Called by modules: `src/gov.c`, `src/shd_batch.c`
- Reads (candidate): `cl_max`, `gl`, `gov_allow`, `gov_lod_tab`, `gov_lv`, `gov_odt_en`, `gov_res_steps`, `gov_shd_en`, `i`, `rate_n`, `rate_nm`, `rate_step`, `v`
- Writes (candidate, includes pointer arguments): `gov_allow`, `gov_cl_lv`, `gov_lod_k`, `gov_lv`, `gov_odt_en`, `gov_policy`, `gov_shd_en`, `gov_shd_lv`, `i`, `rate_ip_en`, `rate_n`, `rate_nm`, `rate_step`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/playtest/pt_rate.c"]
  n1["src/gov.c"]
  n0 --> n1
  n1 --> n0
  n2["src/shd_batch.c"]
  n2 --> n0
```

## src/seam.c
seam.c - SEAM prototype stages 1 / 2a (docs/modules/geaa.md): analytic geometric-edge AA, drawn as

- Exports / asm entry labels (source candidates): `seam_bsp_loaded`, `seam_frame`, `seam_frame_begin`, `seam_post`
- Exported data (source candidates): `g_seam_force`, `g_seam_menu`, `g_seam_on`, `se_vis`, `seam_arkb`, `seam_bst`, `seam_bud`, `seam_bus`, `seam_cap`, `seam_cmd`, `seam_cpu`, `seam_cpu_n`, `seam_cpu_us`, `seam_culler`, `seam_dbg`, `seam_drop`, `seam_dropc`, `seam_fcn`, `seam_fcr`, `seam_flags`, `seam_fv`, `seam_gpu_n`, `seam_gpu_us`, `seam_k3`, `seam_k3th`, `seam_kb`, `seam_ko`, `seam_kov`, `seam_lmin`, `seam_loda`, `seam_lodb`, `seam_lodcv`, `seam_lodd`, `seam_lodl`, `seam_mbat`, `seam_mbud`, `seam_nopf`, `seam_np`, `seam_part`, `seam_pkb`, `seam_pmc`, `seam_pmc1`, `seam_pre`, `seam_px`, `seam_py`, `seam_res`, `seam_reuse`, `seam_runs`, `seam_sbb`, `seam_sbd` (+22; see source)
- Calls modules: `src/dev/telem.c`, `src/fsx.c`, `src/gpu_ctx.c`, `src/gpu_own.c`, `src/gpu_push.c`, `src/gpu_rs.c`, `src/gpu_span.c`, `src/gpu_surf.c`, `src/hal/fmath.h`, `src/helpers.h`, `src/occ.c`, `src/pf.c`, `src/pf.h`, `src/seam_ctr.c`, `src/seam_ls.c`, `src/seam_model.c`, `src/seam_model_cache.c`, `src/seam_p2.c`
- Called by modules: `src/asm/45_occ_glue.asm`, `src/dev/fr.c`, `src/dev/telem.c`, `src/occ_cull.c`, `src/seam_ctr.c`, `src/seam_hyb.c`, `src/seam_model.c`, `src/seam_model_cache.c`, `src/seam_p2.c`, `src/seam_pf.c`, `src/seam_skin.c`
- Reads (candidate): `ar`, `at`, `atf`, `best`, `burst_hook`, `burst_span`, `cull_time`, `cv0_on`, `front`, `fx_corrupt`, `fx_pb`, `fz_n`, `fz_state`, `fz_tab`, `g_seam_on`, `g_vsm_win`, `gpass_on`, `gs_set`, `gspan_us`, `gspan_valid`, `gsurf_perm_bytes`, `h`, `i`, `k`, `miss`, `nrng`, `occ_frame_no`, `occ_log`, `occ_log_n`, `occ_rng_alpha`, `occ_valid`, `occ_zb`, `ok`, `on`, `pbc_mapgen`, `push_err`, `rng`, `sb_b`, `sb_bcl`, `sb_bgen`, `sb_bpen`, `sc`, `sc_spm`, `se_abud`, `se_aleak`, `se_bootnc`, `se_bown`, `se_bs`, `se_bx`, `se_cam`, `se_cand`, `se_cbk`, `se_cbn`, `se_cbp`, `se_ccn`, `se_cfa`, `se_cfe`, `se_chead`, `se_cl`, `se_cnt` (+137; see source)
- Writes (candidate, includes pointer arguments): `ar`, `at`, `atf`, `best`, `cull_time`, `cv0_on`, `fx_corrupt`, `fx_pb`, `fz_state`, `fz_tab`, `g_vsm_win`, `gpass_on`, `gspan_us`, `gspan_valid`, `gsurf_perm_bytes`, `h`, `i`, `k`, `miss`, `occ_frame_no`, `occ_log`, `occ_log_n`, `occ_rng_alpha`, `occ_zb`, `ok`, `on`, `pf_seam_ovl`, `rng`, `sb_b`, `sc`, `se_abud`, `se_aleak`, `se_bootnc`, `se_bown`, `se_bs`, `se_bx`, `se_cam`, `se_cand`, `se_cbk`, `se_cbn`, `se_cbp`, `se_ccn`, `se_cfa`, `se_cfe`, `se_chead`, `se_cl`, `se_cnt`, `se_cnt2`, `se_cok`, `se_crb`, `se_crbad`, `se_csl`, `se_cur`, `se_cvbh`, `se_dc2`, `se_decl_r`, `se_dirty`, `se_fdrawn`, `se_fen`, `se_fene` (+117; see source)
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): `GOR_SCPOST=20 at src/gpu_own.c:52`, `GOR_SEAM=4 at src/gpu_own.c:41`
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/seam.c"]
  n1["src/asm/45_occ_glue.asm"]
  n1 --> n0
  n2["src/dev/fr.c"]
  n2 --> n0
  n3["src/dev/telem.c"]
  n0 --> n3
  n3 --> n0
  n4["src/fsx.c"]
  n0 --> n4
  n5["src/gpu_ctx.c"]
  n0 --> n5
  n6["src/gpu_own.c"]
  n0 --> n6
  n7["src/gpu_push.c"]
  n0 --> n7
  n8["src/gpu_rs.c"]
  n0 --> n8
  n9["src/gpu_span.c"]
  n0 --> n9
  n10["src/gpu_surf.c"]
  n0 --> n10
  n11["src/hal/fmath.h"]
  n0 --> n11
  n12["src/helpers.h"]
  n0 --> n12
  n13["src/occ.c"]
  n0 --> n13
  n14["src/occ_cull.c"]
  n14 --> n0
  n15["src/pf.c"]
  n0 --> n15
  n16["src/pf.h"]
  n0 --> n16
  n17["src/seam_ctr.c"]
  n0 --> n17
  n17 --> n0
  n18["src/seam_hyb.c"]
  n18 --> n0
  n19["src/seam_ls.c"]
  n0 --> n19
  n20["src/seam_model.c"]
  n0 --> n20
  n20 --> n0
  n21["src/seam_model_cache.c"]
  n0 --> n21
  n21 --> n0
  n22["src/seam_p2.c"]
  n0 --> n22
  n22 --> n0
  n23["src/seam_pf.c"]
  n23 --> n0
  n24["src/seam_skin.c"]
  n24 --> n0
```

## src/seam_ctr.c
seam_ctr.c - the FRAME-CONTRAST SERVICE and the contrast weight of SEAM's model priority (#included by seam.c before

- Exports / asm entry labels (source candidates): `seam_ctr_mode`
- Exported data (source candidates): `seam_ccmp`, `seam_ccmpq`, `seam_cdump`, `seam_cfm`, `seam_cfresh`, `seam_cgm`, `seam_cst`, `seam_ctr`, `seam_ctr_lb`, `seam_ctr_lbl`, `seam_ctr_rb`, `seam_ctrd`, `seam_ctrevery`, `seam_ctrf`, `seam_ctrh`, `seam_ctrl`, `seam_ctrmotion`, `seam_ctrp`, `seam_ctrref`, `seam_ctrreproj`, `seam_ctrrpf`
- Calls modules: `src/dev/telem.c`, `src/gpu_ctx.c`, `src/gpu_quad.c`, `src/gpu_rs.c`, `src/gpu_span.c`, `src/gpu_surf.c`, `src/helpers.h`, `src/pf.h`, `src/seam.c`
- Called by modules: `src/seam.c`, `src/seam_hyb.c`, `src/seam_model.c`
- Reads (candidate): `cull_time`, `gof`, `gov_slack_us`, `gs_set`, `gsurf_perm_bytes`, `h`, `i`, `k`, `occ_frame_no`, `ok`, `pos`, `sb_b`, `sb_bcl`, `sb_bcyc`, `sb_bgen`, `sb_bvalid`, `sc_bad`, `sc_cb`, `sc_cmp`, `sc_cpf`, `sc_cpy`, `sc_dec`, `sc_dec2`, `sc_dh`, `sc_dst`, `sc_dst2`, `sc_dw`, `sc_fast`, `sc_fe`, `sc_flip`, `sc_fwd`, `sc_gh`, `sc_gname`, `sc_gp`, `sc_gpos`, `sc_grn`, `sc_grow`, `sc_gt`, `sc_gw`, `sc_hcf`, `sc_hcn`, `sc_hdst`, `sc_hfe`, `sc_hout`, `sc_hpn`, `sc_hva`, `sc_hwt`, `sc_ipos`, `sc_irn`, `sc_irow`, `sc_isf`, `sc_lcol`, `sc_m`, `sc_off`, `sc_ok`, `sc_out`, `sc_rdacc`, `sc_rdcy`, `sc_rdf`, `sc_refn` (+43; see source)
- Writes (candidate, includes pointer arguments): `gof`, `gsurf_perm_bytes`, `h`, `i`, `k`, `occ_frame_no`, `ok`, `pos`, `sb_b`, `sb_bcyc`, `sb_bgen`, `sb_bvalid`, `sc_bad`, `sc_cb`, `sc_cmp`, `sc_cpf`, `sc_cpy`, `sc_dec`, `sc_dec2`, `sc_dh`, `sc_dst`, `sc_dst2`, `sc_dw`, `sc_fast`, `sc_fe`, `sc_flip`, `sc_fwd`, `sc_gh`, `sc_gp`, `sc_gpos`, `sc_grn`, `sc_grow`, `sc_gt`, `sc_gw`, `sc_hcf`, `sc_hcn`, `sc_hdst`, `sc_hfe`, `sc_hout`, `sc_hpn`, `sc_hva`, `sc_hwt`, `sc_ipos`, `sc_irn`, `sc_irow`, `sc_isf`, `sc_lcol`, `sc_li`, `sc_m`, `sc_ok`, `sc_out`, `sc_rdacc`, `sc_rdcy`, `sc_rdf`, `sc_refn`, `sc_refpending`, `sc_refquery`, `sc_refseen`, `sc_rn`, `sc_row` (+35; see source)
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30

```mermaid
flowchart LR
  n0["src/seam_ctr.c"]
  n1["src/dev/telem.c"]
  n0 --> n1
  n2["src/gpu_ctx.c"]
  n0 --> n2
  n3["src/gpu_quad.c"]
  n0 --> n3
  n4["src/gpu_rs.c"]
  n0 --> n4
  n5["src/gpu_span.c"]
  n0 --> n5
  n6["src/gpu_surf.c"]
  n0 --> n6
  n7["src/helpers.h"]
  n0 --> n7
  n8["src/pf.h"]
  n0 --> n8
  n9["src/seam.c"]
  n0 --> n9
  n9 --> n0
  n10["src/seam_hyb.c"]
  n10 --> n0
  n11["src/seam_model.c"]
  n11 --> n0
```

## src/seam_hyb.c
seam_hyb.c - S-HYB, the GEAA GPU HYBRID PATH (docs/modules/geaa.md

- Exports / asm entry labels (source candidates): `seam_ini`
- Exported data (source candidates): none observed
- Calls modules: `src/helpers.h`, `src/occ.c`, `src/pf.h`, `src/seam.c`, `src/seam_ctr.c`, `src/seam_hyb.h`, `src/seam_model.c`, `src/seam_model_cache.c`, `src/seam_skin.c`
- Called by modules: `src/asm/60_debug_tools.asm`, `src/gov.c`, `src/seam_model.c`, `src/seam_skin.c`
- Reads (candidate): `at`, `best`, `g_c36`, `g_seam_on`, `gov_pf_n`, `h`, `i`, `k`, `occ_frame_no`, `ok`, `old`, `rngc`, `rngk`, `se_cok`, `se_hr`, `se_rows_n`, `seam_hyb`, `seam_hyb_pend`, `seam_hyc`, `seam_st`, `sem_all`, `sem_blk`, `sem_buildus`, `sem_c36r`, `sem_evf`, `sem_frame`, `sem_fsum`, `sem_lab`, `sem_live`, `sem_lq`, `sem_lsil`, `sem_nblk`, `sem_tblk`, `sem_tr`, `sem_wnl`, `semh_bad`, `semh_brate`, `semh_ec`, `semh_fc`, `semh_fn`, `semh_hold`, `semh_kc`, `semh_kn`, `semh_ld`, `semh_lock`, `semh_lr`, `semh_mfr`, `semh_mine`, `semh_ndead`, `semh_relk`, `semh_rfr`, `semh_rfree`, `semh_rneed`, `semh_vbh`, `semh_vbi`, `semh_vs`, `semh_vsd`, `semh_want`, `semh_wblk`, `semk_rw` (+2; see source)
- Writes (candidate, includes pointer arguments): `at`, `best`, `h`, `i`, `k`, `occ_frame_no`, `ok`, `old`, `rngc`, `rngk`, `se_ccn`, `se_hr`, `se_rows_n`, `se_strm`, `seam_dbg`, `seam_hyb`, `seam_hyb_pend`, `seam_hyc`, `seam_st`, `sem_buildus`, `sem_c36r`, `sem_evf`, `sem_frame`, `sem_fsum`, `sem_live`, `sem_lq`, `sem_nblk`, `sem_tblk`, `semh_bad`, `semh_brate`, `semh_dfr`, `semh_ec`, `semh_fc`, `semh_fn`, `semh_hold`, `semh_kc`, `semh_kn`, `semh_ld`, `semh_lock`, `semh_lr`, `semh_mfr`, `semh_mine`, `semh_ndead`, `semh_relk`, `semh_rfr`, `semh_rfree`, `semh_rneed`, `semh_vbh`, `semh_vbi`, `semh_vs`, `semh_vsd`, `semh_want`, `semk_rw`, `struct`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/seam_hyb.c"]
  n1["src/asm/60_debug_tools.asm"]
  n1 --> n0
  n2["src/gov.c"]
  n2 --> n0
  n3["src/helpers.h"]
  n0 --> n3
  n4["src/occ.c"]
  n0 --> n4
  n5["src/pf.h"]
  n0 --> n5
  n6["src/seam.c"]
  n0 --> n6
  n7["src/seam_ctr.c"]
  n0 --> n7
  n8["src/seam_hyb.h"]
  n0 --> n8
  n9["src/seam_model.c"]
  n0 --> n9
  n9 --> n0
  n10["src/seam_model_cache.c"]
  n0 --> n10
  n11["src/seam_skin.c"]
  n0 --> n11
  n11 --> n0
```

## src/seam_ls.c
seam_ls.c - NV2A LINE SMOOTHING on GEAA's own edge lines, a dev-only HW EXPERIMENT. TELEM builds only (telem / study

- Exports / asm entry labels (source candidates): `sls_end`, `sls_mark`, `sls_post`, `sls_pre`
- Exported data (source candidates): `geaa_ls`, `geaa_lsa`, `geaa_lsst`, `geaa_lsw`
- Calls modules: none observed
- Called by modules: `src/seam.c`
- Reads (candidate): `geaa_ls`, `geaa_lsa`, `geaa_lsst`, `geaa_lsw`, `k`, `ok`, `sls_act`, `sls_bad`, `sls_lk`, `sls_ph`, `sls_w0`
- Writes (candidate, includes pointer arguments): `geaa_ls`, `geaa_lsa`, `geaa_lsst`, `geaa_lsw`, `k`, `ok`, `sls_act`, `sls_bad`, `sls_lk`, `sls_ph`, `sls_v`, `sls_w0`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/seam_ls.c"]
  n1["src/seam.c"]
  n1 --> n0
```

## src/seam_model.c
, included by seam.c: all owned memory is CPU-only. Node matrices are

- Exports / asm entry labels (source candidates): `c36_hook`, `seam_rec_fp`, `seam_rec_part`, `seam_rec_tr`, `sem_symbols`
- Exported data (source candidates): `g_c36`, `g_nup`, `seam_hmax`, `seam_hoff`, `seam_hst`, `seam_hysp`, `seam_kst`, `seam_mcoff`, `seam_pfc`, `seam_pgoff`, `seam_pmv`, `seam_rbk`, `seam_rigid_n`, `seam_rigid_us`, `seam_rst`, `seam_sbl`, `seam_sbs`, `seam_sbud`, `seam_skin_n`, `seam_skin_us`, `seam_skip`, `seam_skt`, `seam_slog`, `seam_slog_n`, `seam_tcoff`, `seam_vbp`, `seam_wait`
- Calls modules: `src/dev/telem.c`, `src/fsx.c`, `src/helpers.h`, `src/occ.c`, `src/occ_scenery.c`, `src/pf.c`, `src/pf.h`, `src/seam.c`, `src/seam_ctr.c`, `src/seam_hyb.c`, `src/seam_hyb.h`, `src/seam_model_cache.c`, `src/seam_pf.c`, `src/seam_skin.c`
- Called by modules: `src/asm/45_occ_glue.asm`, `src/occ_scenery.c`, `src/seam.c`, `src/seam_hyb.c`, `src/seam_model_cache.c`, `src/seam_pf.c`, `src/seam_skin.c`
- Reads (candidate): `at`, `best`, `cull_time`, `f0`, `f1`, `fx_corrupt`, `g_c36`, `g_nup`, `g_seam_on`, `g_sem_datum`, `g_vsm`, `gov_allow`, `gov_last_bn`, `gov_lv`, `gov_pf_cpu`, `gov_pf_fr`, `gov_pf_gage`, `gov_pf_gpu`, `gov_pf_n`, `gov_pf_tgt`, `gov_sb_memn`, `gov_slack_us`, `h`, `hp`, `i`, `k`, `occ_frame_no`, `ok`, `pbc_mapgen`, `rk_cur`, `rk_cy`, `rk_t0`, `rk_w0`, `rk_wc`, `sb_acur`, `sb_b`, `sb_back`, `sb_bcyc`, `sb_bvalid`, `sb_ec`, `sb_ecur`, `sb_ef`, `sb_eg`, `sb_elg`, `sb_es`, `sb_evl`, `sb_fcur`, `sb_flcur`, `sb_gl`, `sb_glv`, `sb_gt`, `sb_hold`, `sb_kcur`, `sb_mev`, `sb_mhot`, `sb_pfn`, `sb_quiet`, `sb_rbe`, `sb_rbus`, `sb_scur` (+175; see source)
- Writes (candidate, includes pointer arguments): `at`, `best`, `f0`, `f1`, `fx_corrupt`, `g_c36`, `g_nup`, `g_vsm`, `gov_allow`, `gov_last_bn`, `gov_pf_gpu`, `gov_sb_fn`, `gov_sb_left`, `gov_sb_memn`, `h`, `hp`, `i`, `k`, `occ_frame_no`, `ok`, `rk_cur`, `rk_cy`, `rk_t0`, `rk_w0`, `rk_wc`, `sb_acur`, `sb_b`, `sb_back`, `sb_bcyc`, `sb_ec`, `sb_ecur`, `sb_ef`, `sb_eg`, `sb_elg`, `sb_es`, `sb_evl`, `sb_fcur`, `sb_flcur`, `sb_gl`, `sb_glv`, `sb_gt`, `sb_hold`, `sb_kcur`, `sb_mev`, `sb_mhot`, `sb_mlast`, `sb_pfn`, `sb_quiet`, `sb_rbe`, `sb_rbus`, `sb_scur`, `sb_since`, `sb_tq`, `sb_under`, `sc`, `sc_lcol`, `sc_ok`, `sdb_hcr`, `se_ccn`, `se_chead` (+157; see source)
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`, `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/seam_model.c"]
  n1["src/asm/45_occ_glue.asm"]
  n1 --> n0
  n2["src/dev/telem.c"]
  n0 --> n2
  n3["src/fsx.c"]
  n0 --> n3
  n4["src/helpers.h"]
  n0 --> n4
  n5["src/occ.c"]
  n0 --> n5
  n6["src/occ_scenery.c"]
  n0 --> n6
  n6 --> n0
  n7["src/pf.c"]
  n0 --> n7
  n8["src/pf.h"]
  n0 --> n8
  n9["src/seam.c"]
  n0 --> n9
  n9 --> n0
  n10["src/seam_ctr.c"]
  n0 --> n10
  n11["src/seam_hyb.c"]
  n0 --> n11
  n11 --> n0
  n12["src/seam_hyb.h"]
  n0 --> n12
  n13["src/seam_model_cache.c"]
  n0 --> n13
  n13 --> n0
  n14["src/seam_pf.c"]
  n0 --> n14
  n14 --> n0
  n15["src/seam_skin.c"]
  n0 --> n15
  n15 --> n0
```

## src/seam_model_cache.c
new file kind: Z:\h720\seam\<map>.smm (D-arch-64, #249: it was D:\aa; a release build writes nothing to D: but the screenshots and the ini).

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): `seam_wmode`
- Calls modules: `src/fsx.c`, `src/helpers.h`, `src/occ.c`, `src/pf.h`, `src/seam.c`, `src/seam_model.c`, `src/seam_skin.c`
- Called by modules: `src/seam.c`, `src/seam_hyb.c`, `src/seam_model.c`, `src/seam_pf.c`, `src/seam_skin.c`
- Reads (candidate): `at`, `fx_corrupt`, `fx_pb`, `h`, `i`, `k`, `occ_frame_no`, `ok`, `se_w`, `seam_rst`, `sem_abuf`, `sem_ah`, `sem_all`, `sem_aq`, `sem_buildus`, `sem_c`, `sem_count`, `sem_dirty`, `sem_diskoff`, `sem_epoch`, `sem_evlim`, `sem_gfr`, `sem_heads`, `sem_loaded`, `sem_rh`, `sem_rhe`, `sem_w`, `sem_wfr`, `sem_wurg`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `at`, `fx_pb`, `h`, `i`, `k`, `occ_frame_no`, `ok`, `seam_rst`, `sem_abuf`, `sem_ah`, `sem_all`, `sem_aq`, `sem_buildus`, `sem_c`, `sem_count`, `sem_dirty`, `sem_diskoff`, `sem_evlim`, `sem_heads`, `sem_rh`, `sem_rhe`, `sem_w`, `sem_wfr`, `sem_wurg`, `struct`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30

```mermaid
flowchart LR
  n0["src/seam_model_cache.c"]
  n1["src/fsx.c"]
  n0 --> n1
  n2["src/helpers.h"]
  n0 --> n2
  n3["src/occ.c"]
  n0 --> n3
  n4["src/pf.h"]
  n0 --> n4
  n5["src/seam.c"]
  n0 --> n5
  n5 --> n0
  n6["src/seam_hyb.c"]
  n6 --> n0
  n7["src/seam_model.c"]
  n0 --> n7
  n7 --> n0
  n8["src/seam_pf.c"]
  n8 --> n0
  n9["src/seam_skin.c"]
  n0 --> n9
  n9 --> n0
```

## src/seam_p2.c
seam_p2.c - item 3: THE P2 PROBE, the gate of the SEAM GPU paths (docs/modules/geaa.md). TELEM builds only

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): `seam_p2`, `seam_p2d`, `seam_p2r`
- Calls modules: `src/gpu_span.c`, `src/helpers.h`, `src/pf.h`, `src/seam.c`
- Called by modules: `src/seam.c`
- Reads (candidate): `gs_set`, `gspan_us`, `gspan_valid`, `h`, `i`, `k`, `se_hr`, `se_vs_p2a`, `se_vs_p2b`, `seam_p2`, `seam_p2d`, `seam_p2r`, `sep`, `sep_decl_f0`, `sep_decl_f1`, `sep_decl_f2`, `sep_ins`, `sep_stride`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `gspan_valid`, `h`, `i`, `k`, `se_hr`, `se_lvs`, `se_strm`, `se_vs_p2a`, `se_vs_p2b`, `seam_p2`, `seam_p2r`, `sep`, `sep_decl_f0`, `sep_decl_f1`, `sep_decl_f2`, `sep_stride`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/seam_p2.c"]
  n1["src/gpu_span.c"]
  n0 --> n1
  n2["src/helpers.h"]
  n0 --> n2
  n3["src/pf.h"]
  n0 --> n3
  n4["src/seam.c"]
  n0 --> n4
  n4 --> n0
```

## src/seam_pf.c
seam_pf.c - PREDICTIVE TABLE PREFETCH (#included by seam_model.c before sem_draw; every flavour, counters telem only).

- Exports / asm entry labels (source candidates): `sem_pf`, `sem_pflod`, `sem_pfmdl`, `sem_pfobj`, `sem_pfok`, `sem_pfpart`, `sem_pfq`, `sem_pfrows`
- Exported data (source candidates): `seam_pf_on`
- Calls modules: `src/interp.c`, `src/occ_tests.c`, `src/seam.c`, `src/seam_model.c`, `src/seam_model_cache.c`
- Called by modules: `src/seam_model.c`
- Reads (candidate): `gov_fr_us`, `gov_lod_k`, `h`, `i`, `ip_frame`, `ip_seen`, `k`, `occ_frame_no`, `occ_rbc`, `occ_valid`, `ok`, `sc`, `seam_pf_on`, `seam_pfc`, `sem_all`, `sem_buildus`, `sem_live`, `sem_loaded`, `sem_pff`, `sem_pfg`, `sem_pfi`, `sem_pfr`, `sem_pfres`, `sem_pfru`, `sem_pfsalt`, `sem_pfw`, `sem_pfwg`, `sem_pfwn`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `gov_fr_us`, `h`, `i`, `k`, `ok`, `seam_pfc`, `sem_bamap`, `sem_bctx`, `sem_bfail`, `sem_bpen`, `sem_bpri`, `sem_bsh`, `sem_bsmall`, `sem_buildus`, `sem_cq`, `sem_live`, `sem_pff`, `sem_pfi`, `sem_pfm`, `sem_pfr`, `sem_pfres`, `sem_pfru`, `sem_pfsalt`, `sem_pfw`, `sem_pfwg`, `sem_pfwn`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/seam_pf.c"]
  n1["src/interp.c"]
  n0 --> n1
  n2["src/occ_tests.c"]
  n0 --> n2
  n3["src/seam.c"]
  n0 --> n3
  n4["src/seam_model.c"]
  n0 --> n4
  n4 --> n0
  n5["src/seam_model_cache.c"]
  n0 --> n5
```

## src/seam_skin.c
seam_skin.c - included by seam_model.c: SEAM stage 4, skinned parts (docs/modules/geaa.md, seam2 design 2.3

- Exports / asm entry labels (source candidates): none observed
- Exported data (source candidates): none observed
- Calls modules: `src/hal/fmath.h`, `src/helpers.h`, `src/occ.c`, `src/pf.h`, `src/seam.c`, `src/seam_hyb.c`, `src/seam_model.c`, `src/seam_model_cache.c`
- Called by modules: `src/seam_hyb.c`, `src/seam_model.c`, `src/seam_model_cache.c`
- Reads (candidate): `at`, `best`, `h`, `i`, `k`, `se_cnt`, `se_cnt2`, `se_k`, `se_lvsrows`, `se_mc`, `se_rows_n`, `seam_bst`, `seam_kst`, `seam_rst`, `seh_f`, `sem_bamap`, `sem_bsh`, `sem_buildus`, `sem_frame`, `sem_fs`, `sem_fx`, `sem_lab`, `sem_lq`, `sem_lsil`, `sem_ltg`, `sem_serial`, `sem_tr`, `sems_cyd`, `sems_cys`, `sems_nd`, `sems_nob`, `sems_stamp`, `sems_wcd`, `sems_wcs`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `at`, `best`, `h`, `i`, `k`, `se_cnt`, `se_cnt2`, `se_lvs`, `se_lvsrows`, `se_mgd`, `se_rows_n`, `seam_bst`, `seam_kst`, `seam_rst`, `seh_f`, `sem_bfail`, `sem_bsh`, `sem_buildus`, `sem_dirty`, `sem_frame`, `sem_fs`, `sem_fx`, `sem_serial`, `sems_T`, `sems_cyd`, `sems_cys`, `sems_nd`, `sems_stamp`, `sems_wcd`, `sems_wcs`, `struct`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_SKY`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_SKY` marker: src/asm/40_gpu_timing.asm:30

```mermaid
flowchart LR
  n0["src/seam_skin.c"]
  n1["src/hal/fmath.h"]
  n0 --> n1
  n2["src/helpers.h"]
  n0 --> n2
  n3["src/occ.c"]
  n0 --> n3
  n4["src/pf.h"]
  n0 --> n4
  n5["src/seam.c"]
  n0 --> n5
  n6["src/seam_hyb.c"]
  n0 --> n6
  n6 --> n0
  n7["src/seam_model.c"]
  n0 --> n7
  n7 --> n0
  n8["src/seam_model_cache.c"]
  n0 --> n8
  n8 --> n0
```

## src/shd_batch.c
shd_batch.c - task 215: arena stage S3, the SHADOW BATCH (crash 197 fix, owner D-geaa-11 / D-geaa-12; design

- Exports / asm entry labels (source candidates): `shb_cast_walk`, `shb_cbind`, `shb_frame_walk`, `shb_obj_hit`, `shb_rdraw`, `shb_setup`, `shb_tick`
- Exported data (source candidates): `shb_f1`, `shb_lb`, `shb_llbl`, `shb_ltext`, `shb_nexth`, `shb_nskip`, `shb_on`, `shb_pad`, `shb_padon`, `shb_rb`, `shb_rdn`, `shb_rlbl`, `shb_rmax`, `shb_rmax_m`, `shb_st`, `shb_walk`
- Calls modules: `src/features/shadows.c`, `src/gpu_arena.c`, `src/gpu_own.c`, `src/playtest/pt_rate.c`
- Called by modules: `src/asm/31_present_pacing.asm`
- Reads (candidate): `ar_h`, `arena_act`, `h`, `i`, `k`, `last`, `mn`, `shb_absv`, `shb_b`, `shb_bound`, `shb_cbi`, `shb_cur`, `shb_cur_out`, `shb_f1`, `shb_hit`, `shb_it`, `shb_k`, `shb_lb`, `shb_llbl`, `shb_ltext`, `shb_n`, `shb_nblur`, `shb_nskip`, `shb_obj`, `shb_on`, `shb_pad`, `shb_padon`, `shb_rb`, `shb_rdn`, `shb_rlbl`, `shb_rmax`, `shb_rmax_m`, `shb_round`, `shb_scr`, `shb_st`, `shb_tss_rcv`, `shb_units`, `shb_walk`, `v`
- Writes (candidate, includes pointer arguments): `ar_h`, `arena_act`, `arena_on`, `i`, `k`, `last`, `mn`, `shb_absv`, `shb_b`, `shb_bound`, `shb_cbi`, `shb_cur`, `shb_cur_out`, `shb_f1`, `shb_hit`, `shb_it`, `shb_k`, `shb_lb`, `shb_ltext`, `shb_n`, `shb_nblur`, `shb_nexth`, `shb_obj`, `shb_on`, `shb_pad`, `shb_padon`, `shb_rb`, `shb_rdn`, `shb_round`, `shb_scr`, `shb_st`, `shb_tss_rcv`, `shb_units`, `shb_walk`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): `GOR_SHB=26 at src/hal/gown_ids.h:5`
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/shd_batch.c"]
  n1["src/asm/31_present_pacing.asm"]
  n1 --> n0
  n2["src/features/shadows.c"]
  n0 --> n2
  n3["src/gpu_arena.c"]
  n0 --> n3
  n4["src/gpu_own.c"]
  n0 --> n4
  n5["src/playtest/pt_rate.c"]
  n0 --> n5
```

## src/shotfs.c
shotfs.c - stage A: screenshots (D:\screenshots) and playtest bug snapshots (D:\bugs) that survive a full drive,

- Exports / asm entry labels (source candidates): `ss_boot`, `ss_bug_new`, `ss_occ_note`, `ss_poll`, `ss_shot_begin`, `ss_shot_end`, `ss_space`, `ss_unlink`
- Exported data (source candidates): `ss_bug_max`, `ss_cur`, `ss_del`, `ss_err`, `ss_ndel`, `ss_nent0`, `ss_nent1`, `ss_next0`, `ss_prune_done`, `ss_prune_keep`, `ss_scans`, `ss_shot_max`
- Calls modules: `src/fsx.c`
- Called by modules: `src/asm/60_debug_tools.asm`, `src/dev/telem.c`, `src/playtest/64_playtest.asm`
- Reads (candidate): `best`, `fl`, `h`, `i`, `k`, `ok`, `pbuf`, `ss_bug_max`, `ss_cur`, `ss_del`, `ss_ndel`, `ss_nsk`, `ss_p`, `ss_pool`, `ss_prune_done`, `ss_prune_keep`, `ss_scans`, `ss_shot_max`, `ss_sk`, `ss_st`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `best`, `fl`, `h`, `i`, `k`, `ok`, `pbuf`, `ss_cur`, `ss_del`, `ss_err`, `ss_ndel`, `ss_nent0`, `ss_nent1`, `ss_next0`, `ss_nsk`, `ss_p`, `ss_pool`, `ss_prune_done`, `ss_prune_keep`, `ss_scans`, `ss_sk`, `ss_st`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/shotfs.c"]
  n1["src/asm/60_debug_tools.asm"]
  n1 --> n0
  n2["src/dev/telem.c"]
  n2 --> n0
  n3["src/fsx.c"]
  n0 --> n3
  n4["src/playtest/64_playtest.asm"]
  n4 --> n0
```

## src/stock/thunks_shadows.asm
L0 stock/ calling-convention thunks for features/shadows (B2; asm only in stock/). One thunk per

- Exports / asm entry labels (source candidates): `shb_t_bbind`, `shb_t_cbind`, `shb_t_cdraw`, `shb_t_obj`, `shb_t_setup`, `shb_t_walk`, `shd_ccall`, `shd_t_blur`, `shd_t_rdraw`, `shd_t_texsel`, `shd_t_walk`
- Exported data (source candidates): none observed
- Calls modules: `src/asm/45_occ_glue.asm`
- Called by modules: none observed
- Reads (candidate): `shb_nexth`, `shb_nskip`, `shb_on`, `shb_walk`
- Writes (candidate, includes pointer arguments): `shb_nskip`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/stock/thunks_shadows.asm"]
  n1["src/asm/45_occ_glue.asm"]
  n0 --> n1
```

## src/tick.c
tick.c - governor TICK WORK ("dynamic tick ... visible and close objects tick higher").

- Exports / asm entry labels (source candidates): `aip_post`, `aip_pre`, `att_post`, `att_pre`, `nmx_post`, `nmx_pre`, `obi_post`, `obi_pre`
- Exported data (source candidates): `aip_full`, `aip_skips`, `att_full`, `att_mov`, `att_skips`, `att_static`, `att_ty`, `gov_ai_lv`, `gov_tl_lv`, `nmx_bad`, `nmx_calls`, `nmx_elig`, `nmx_ext`, `nmx_extc`, `nmx_on`, `nmx_pend`, `nmx_skip`, `nmx_ver`, `obi_bad`, `obi_bad_off`, `obi_bad_ty`, `obi_cand`, `obi_on`, `obi_rej`, `obi_skip`, `obi_ver`, `tkd_div`, `tkd_full`, `tkd_moves`, `tkd_skips`
- Calls modules: `src/interp.c`
- Called by modules: `src/asm/53_cpu_levers.asm`
- Reads (candidate): `aip_cur`, `aip_full`, `aip_skips`, `att_cur`, `att_full`, `att_mov`, `att_skips`, `att_static`, `att_ty`, `best`, `gov_ai_lv`, `gov_tl_lv`, `h`, `i`, `ip_frame`, `ip_seen`, `k`, `nmx_bad`, `nmx_calls`, `nmx_elig`, `nmx_ext`, `nmx_extc`, `nmx_fck`, `nmx_nn`, `nmx_on`, `nmx_pend`, `nmx_sk_h`, `nmx_skip`, `nmx_t`, `nmx_ver`, `nmx_vf`, `obi_bad`, `obi_cand`, `obi_on`, `obi_skip`, `obi_vb`, `obi_ver`, `obi_vn`, `obi_vo`, `ok`, `s291_c`, `s291_mod`, `s291_n`, `s291_on`, `s291_x`, `struct`, `tkd_cur`, `tkd_div`, `tkd_full`, `tkd_moves`, `tkd_rt`, `tkd_rth`, `tkd_skips`, `tkd_st`, `tkg_c`, `tkg_ctick`, `tkg_have`, `tkg_lf`, `tkg_lp`, `tkg_mv` (+3; see source)
- Writes (candidate, includes pointer arguments): `aip_cur`, `aip_full`, `aip_skips`, `att_cur`, `att_full`, `att_mov`, `att_skips`, `att_static`, `best`, `h`, `i`, `ip_frame`, `k`, `nmx_bad`, `nmx_calls`, `nmx_elig`, `nmx_ext`, `nmx_extc`, `nmx_fck`, `nmx_nn`, `nmx_on`, `nmx_pend`, `nmx_sk_h`, `nmx_skip`, `nmx_t`, `nmx_ver`, `nmx_vf`, `obi_bad`, `obi_bad_off`, `obi_bad_ty`, `obi_cand`, `obi_on`, `obi_skip`, `obi_vb`, `obi_ver`, `obi_vn`, `obi_vo`, `ok`, `s291_c`, `s291_mod`, `s291_n`, `s291_on`, `s291_x`, `struct`, `tkd_cur`, `tkd_full`, `tkd_moves`, `tkd_rt`, `tkd_rth`, `tkd_skips`, `tkd_st`, `tkg_c`, `tkg_ctick`, `tkg_have`, `tkg_lf`, `tkg_lp`, `tkg_mv`, `tkg_ncam`, `tkg_th`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/tick.c"]
  n1["src/asm/53_cpu_levers.asm"]
  n1 --> n0
  n2["src/interp.c"]
  n0 --> n2
```

## src/ui_inject.c
ui_inject.c - the ui module's MOD OPTIONS tag injection (#412, slice U2 of #55; #included by occ.c after ui_opts.c).

- Exports / asm entry labels (source candidates): `ui_boot`, `ui_inject`
- Exported data (source candidates): `g_edit_list_tag`, `g_page_menu_tag`, `g_ui_bump`, `g_ui_inject_status`, `g_ui_scratch`
- Calls modules: none observed
- Called by modules: `src/asm/20_menu.asm`
- Reads (candidate): `g_new_isustr`, `g_tmpl_data`, `g_ui_bump`, `g_ui_scratch`, `hp`, `i`, `k`, `mod_newtags`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `g_edit_list_tag`, `g_new_isustr`, `g_page_menu_tag`, `g_tmpl_data`, `g_ui_bump`, `g_ui_inject_status`, `g_ui_scratch`, `hp`, `i`, `mod_newtags`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/ui_inject.c"]
  n1["src/asm/20_menu.asm"]
  n1 --> n0
```

## src/ui_menu.c
ui_menu.c - the ui module's MOD OPTIONS menu events (#413, slice U3 of #55; #included by occ.c after ui_inject.c).

- Exports / asm entry labels (source candidates): `ui_gdi2`, `ui_opts_init`, `ui_opts_save`
- Exported data (source candidates): none observed
- Calls modules: none observed
- Called by modules: `src/asm/20_menu.asm`
- Reads (candidate): `aa_row_dyn`, `aa_row_res`, `g_edit_list_tag`, `g_page_menu_tag`, `struct`, `v`
- Writes (candidate, includes pointer arguments): `aa_row_dyn`, `g_page_menu_tag`, `v`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): unknown / outside indexed frame paths
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed

```mermaid
flowchart LR
  n0["src/ui_menu.c"]
  n1["src/asm/20_menu.asm"]
  n1 --> n0
```

## src/ui_opts.c
ui_opts.c - the ui module's option registry and settings (#411, slice U1 of #55; #included by occ.c after fsx.c).

- Exports / asm entry labels (source candidates): `ui_map_pick`
- Exported data (source candidates): `g_ip_en`, `set_dyn`, `set_dyn_max`, `set_dyn_menu`, `set_dyn_min`, `set_dyn_mp`, `set_dyn_sp`, `set_filter`, `set_fps`, `set_fps_menu`, `set_fps_mp`, `set_fps_sp`, `set_msaa_menu`, `set_msaa_mp`, `set_msaa_sp`, `set_occ`, `set_popts`, `set_pstats`, `set_res_menu`, `set_res_mp`, `set_res_sp`, `set_shot`, `set_stats`, `set_texf_menu`, `set_texf_mp`, `set_texf_sp`, `set_texfilt`, `set_vsync`, `set_vsync_menu`, `set_vsync_mp`, `set_vsync_sp`
- Calls modules: none observed
- Called by modules: `src/asm/30_res_modes.asm`
- Reads (candidate): `i`, `set_dyn_menu`, `set_dyn_mp`, `set_dyn_sp`
- Writes (candidate, includes pointer arguments): `i`, `set_dyn`, `set_fps`, `set_texfilt`, `set_vsync`
- Address references (indirect access unknown): none observed
- Frame phases (call reachability, conditional): `GM_PRESENT`
- Ownership regions (ids do not imply order): none observed
- Map evidence: none observed
  - `GM_PRESENT` marker: src/asm/40_gpu_timing.asm:54

```mermaid
flowchart LR
  n0["src/ui_opts.c"]
  n1["src/asm/30_res_modes.asm"]
  n1 --> n0
```
