# Frame pipeline

Generated from the hook table, GM markers, gown regions and docs/modules/memory.md.
Arrows follow numeric frame markers. Entries sharing a marker are unordered unless the source/doc states order.
Conditional / mirror windows may repeat or skip stages. GOR ids identify ownership, never time.

## render

```mermaid
flowchart LR
  p0["WB / SKY: fb_pool_alloc, gm_sky, gm_wb, b42_clear"]
  p1["PREP / OBJ: gm_obj, gm_prep, gpu_mark, gown_meth"]
  p0 --> p1
  p2["BSP1 / FLR: gm_bsp1, gm_bsp1e, gpu_mark, sky_probe"]
  p1 --> p2
  p3["LGT / DC1: gm_dc1, gm_lgt, gpu_mark, gown_meth"]
  p2 --> p3
  p4["SHD / DC2: gm_dc2, gm_shd, gpu_mark, gown_meth"]
  p3 --> p4
  p5["SPL / P1: gm_lmap, gm_spl, gpu_mark, gown_meth"]
  p4 --> p5
  p6["P2 / P3: gm_p2, gm_p3, gpu_mark, gown_meth"]
  p5 --> p6
  p7["P4 / TRS: gm_p4, gm_trs, gpu_mark, gown_meth"]
  p6 --> p7
  p8["P6 / FXP: gm_bspe, gm_p6, gpu_mark, gown_meth"]
  p7 --> p8
  p9["TR1 / WAT: gm_tr1, gm_wat, gpu_mark, gown_meth"]
  p8 --> p9
  p10["TR2 / FOG: gm_fog, gm_tr2, gpu_mark, gown_meth"]
  p9 --> p10
  p11["POST / SCOPEA: gm_post, scope_wrap, gocc_post, gpass_run"]
  p10 --> p11
  p12["SCOPEB / PRESENT: fb_pool_alloc, fb_pool_free, present_hook, scope_wrap"]
  p11 --> p12
```

- `present_hook` — `src/asm/31_present_pacing.asm:17`; phases: `GM_PRESENT`; regions: none observed
- `aa1x_begin` — `src/asm/34_msaa_resolve.asm:566`; phases: `GM_PRESENT`; regions: `GOR_HYRT`
- `aa1x_present` — `src/asm/34_msaa_resolve.asm:581`; phases: `GM_PRESENT`; regions: `GOR_HYRT`
- `hy_rtt_end` — `src/asm/35_hybrid_480w.asm:266`; phases: `GM_PRESENT`; regions: `GOR_HYRT`
- `hy_direct_end` — `src/asm/35_hybrid_480w.asm:462`; phases: `GM_PRESENT`; regions: `GOR_HYRT`
- `hy_upscale` — `src/asm/35_hybrid_480w.asm:492`; phases: `GM_PRESENT`; regions: `GOR_HYUP`
- `gm_wb` — `src/asm/40_gpu_timing.asm:280`; phases: `GM_WB`; regions: none observed
- `gm_sky` — `src/asm/40_gpu_timing.asm:304`; phases: `GM_SKY`; regions: none observed
- `gm_prep` — `src/asm/40_gpu_timing.asm:330`; phases: `GM_PREP`; regions: none observed
- `gm_obj` — `src/asm/40_gpu_timing.asm:331`; phases: `GM_OBJ`; regions: none observed
- `gm_bsp1` — `src/asm/40_gpu_timing.asm:340`; phases: `GM_BSP1`; regions: none observed
- `gm_bsp1e` — `src/asm/40_gpu_timing.asm:346`; phases: `GM_FLR`; regions: none observed
- `gm_lgt` — `src/asm/40_gpu_timing.asm:357`; phases: `GM_LGT`; regions: none observed
- `gm_dc1` — `src/asm/40_gpu_timing.asm:358`; phases: `GM_DC1`; regions: none observed
- `gm_shd` — `src/asm/40_gpu_timing.asm:359`; phases: `GM_SHD`; regions: none observed
- `gm_dc2` — `src/asm/40_gpu_timing.asm:360`; phases: `GM_DC2`; regions: none observed
- `gm_spl` — `src/asm/40_gpu_timing.asm:361`; phases: `GM_SPL`; regions: none observed
- `gm_lmap` — `src/asm/40_gpu_timing.asm:362`; phases: `GM_P1`; regions: none observed
- `gm_p2` — `src/asm/40_gpu_timing.asm:363`; phases: `GM_P2`; regions: none observed
- `gm_p3` — `src/asm/40_gpu_timing.asm:364`; phases: `GM_P3`; regions: none observed
- Additional entry points: see MODULES.md.
## SEAM/GEAA

```mermaid
flowchart LR
  p0["WB: no static entry found"]
  p1["SKY: seam_frame_begin, sc_bc, sc_bcls, sc_begin"]
  p0 --> p1
  p2["PRESENT: seam_frame, se_apeak, se_aused, se_budget"]
  p1 --> p2
```

- `seam_bsp_stub` — `src/asm/45_occ_glue.asm:390`; phases: none observed; regions: none observed
- `seam_post` — `src/seam.c:2138`; phases: none observed; regions: `GOR_SCPOST`, `GOR_SEAM`
## culler

```mermaid
flowchart LR
  p0["WB: occ_xrest, occ_xsave"]
  p1["SKY: gocc_frame_pass, gocc_frame_read, gocc_frame_read2, occ_active"]
  p0 --> p1
  p2["FLR: occ_cull, occ_cull_ranges, occ_xrest, occ_xsave"]
  p1 --> p2
  p3["LGT: occ_xrest, occ_xsave"]
  p2 --> p3
  p4["POST: gocc_post, occ_xrest, occ_xsave"]
  p3 --> p4
  p5["PRESENT: occ_dump_prep, occ_dump_write, occ_pub, occ_publish"]
  p4 --> p5
```

- `gocc_post` — `src/dev/gocc.c:128`; phases: `GM_POST`; regions: `GOR_GOCC`
- `gocc_frame_pass` — `src/dev/gocc.c:54`; phases: `GM_SKY`; regions: `GOR_GOCC`
## telemetry

```mermaid
flowchart LR
  p0["WB / SKY: fr_assert, fr_fb_note, fr_pool_alloc, t0d_chunk"]
  p1["PREP / OBJ: telem_burn_pt"]
  p0 --> p1
  p2["BSP1 / FLR: telem_burn_pt"]
  p1 --> p2
  p3["LGT / DC1: telem_burn_pt"]
  p2 --> p3
  p4["SHD / DC2: telem_burn_pt"]
  p3 --> p4
  p5["SPL / P1: telem_burn_pt"]
  p4 --> p5
  p6["P2 / P3: telem_burn_pt"]
  p5 --> p6
  p7["P4 / TRS: telem_burn_pt"]
  p6 --> p7
  p8["P6 / FXP: telem_burn_pt"]
  p7 --> p8
  p9["TR1 / WAT: telem_burn_pt"]
  p8 --> p9
  p10["TR2 / FOG: telem_burn_pt"]
  p9 --> p10
  p11["POST / SCOPEA: gspan_mark, burst_post, gspan_begin, gspan_end"]
  p10 --> p11
  p12["SCOPEB / PRESENT: gspan_mark, burst_frame, fr_assert, fr_contig_free"]
  p11 --> p12
```

- `gspan_mark` — `src/gpu_span.c:46`; phases: `GM_POST`, `GM_PRESENT`; regions: `GOR_SPAN`
- `t0d_rw` — `src/asm/40_gpu_timing.asm:230`; phases: none observed; regions: none observed
## governor

```mermaid
flowchart LR
  p0["WB: gov_gpu_busy, gb_step"]
  p1["SKY: gov_gpu_busy, gb_step"]
  p0 --> p1
  p2["LGT: gov_gpu_busy, gb_step"]
  p1 --> p2
  p3["PRESENT: gov_frame, gov_gpu_busy, gov_gpu_evidence, gov_step"]
  p2 --> p3
```


## Ordering evidence

- `seam_bsp_stub` @ `0x058DB1` → `src/asm/45_occ_glue.asm:390` (src/asm/11_patch_table.asm:66)
- `ui_map_load_hook` @ `0x058DD5` → `src/asm/20_menu.asm:577` (src/asm/11_patch_table.asm:138)
- `mod_opts_init` @ `EVT_TABLE + 3*4` → `src/asm/20_menu.asm:1570` (src/asm/11_patch_table.asm:140)
- `mod_opts_save` @ `EVT_TABLE + 4*4` → `src/asm/20_menu.asm:1615` (src/asm/11_patch_table.asm:142)
- `gdi2_dispatch` @ `GDI_TABLE + 2*4` → `src/asm/20_menu.asm:1672` (src/asm/11_patch_table.asm:144)
- `present_hook` @ `PRESENT_CALL + 1` → `src/asm/31_present_pacing.asm:17` (src/asm/11_patch_table.asm:147)
- `present_hook` @ `PRESENT_CALL2 + 1` → `src/asm/31_present_pacing.asm:17` (src/asm/11_patch_table.asm:148)
- `cine_overlay_hook` @ `0x05D3D0` → `src/asm/35_hybrid_480w.asm:1013` (src/asm/11_patch_table.asm:155)
- `zoom_mask_bind1` @ `0x06C6C7` → `src/asm/50_zoom.asm:77` (src/asm/11_patch_table.asm:156)
- `zoom_mask_bind2` @ `0x06C6F3` → `src/asm/50_zoom.asm:82` (src/asm/11_patch_table.asm:157)
- `zoom_mask_bind3` @ `0x06C5A7` → `src/asm/50_zoom.asm:87` (src/asm/11_patch_table.asm:158)
- `zoom_mask_bind4` @ <code>0x06C61B</code> → `src/asm/50_zoom.asm:92` (src/asm/11_patch_table.asm:159)
- `tex_filter_hook` @ `0x187367` → `src/asm/36_tex_filter.asm:13` (src/asm/11_patch_table.asm:162)
- `gm_sky` @ `0x05D4DE` → `src/asm/40_gpu_timing.asm:304` (src/asm/11_patch_table.asm:164)
- `gm_prep` @ `0x05D4E3` → `src/asm/40_gpu_timing.asm:330` (src/asm/11_patch_table.asm:165)
- `gm_obj` @ `0x05D4ED` → `src/asm/40_gpu_timing.asm:331` (src/asm/11_patch_table.asm:166)
- `bsp_collect` @ `0x05D4F2` → `src/asm/45_occ_glue.asm:32` (src/asm/11_patch_table.asm:167)
- `gm_bsp1` @ `0x05D4F7` → `src/asm/40_gpu_timing.asm:340` (src/asm/11_patch_table.asm:168)
- `gm_bsp1e` @ `0x05D4FC` → `src/asm/40_gpu_timing.asm:346` (src/asm/11_patch_table.asm:169)
- `gm_lmap` @ `0x05D6C8` → `src/asm/40_gpu_timing.asm:362` (src/asm/11_patch_table.asm:170)
- `gm_bspe` @ `0x05D7EE` → `src/asm/40_gpu_timing.asm:368` (src/asm/11_patch_table.asm:171)
- `gm_post` @ `0x05D8C2` → `src/asm/40_gpu_timing.asm:373` (src/asm/11_patch_table.asm:172)
- `gm_wb` @ `0x05D4C7` → `src/asm/40_gpu_timing.asm:280` (src/asm/11_patch_table.asm:174)
- `gm_lgt` @ `0x05D518` → `src/asm/40_gpu_timing.asm:357` (src/asm/11_patch_table.asm:175)
- `gm_dc1` @ `0x05D522` → `src/asm/40_gpu_timing.asm:358` (src/asm/11_patch_table.asm:176)
- `gm_shd` @ `0x05D5CD` → `src/asm/40_gpu_timing.asm:359` (src/asm/11_patch_table.asm:177)
- `gm_dc2` @ `0x05D5FF` → `src/asm/40_gpu_timing.asm:360` (src/asm/11_patch_table.asm:178)
- `gm_spl` @ `0x05D694` → `src/asm/40_gpu_timing.asm:361` (src/asm/11_patch_table.asm:179)
- `gm_p2` @ `0x05D706` → `src/asm/40_gpu_timing.asm:363` (src/asm/11_patch_table.asm:180)
- `gm_p3` @ `0x05D755` → `src/asm/40_gpu_timing.asm:364` (src/asm/11_patch_table.asm:181)
- `gm_p4` @ <code>0x05D77B</code> → `src/asm/40_gpu_timing.asm:365` (src/asm/11_patch_table.asm:182)
- `gm_trs` @ `0x05D7AC` → `src/asm/40_gpu_timing.asm:366` (src/asm/11_patch_table.asm:183)
- `gm_p6` @ `0x05D7B9` → `src/asm/40_gpu_timing.asm:367` (src/asm/11_patch_table.asm:184)
- `gm_tr1` @ `0x05D806` → `src/asm/40_gpu_timing.asm:369` (src/asm/11_patch_table.asm:185)
- `gm_wat` @ `0x05D854` → `src/asm/40_gpu_timing.asm:370` (src/asm/11_patch_table.asm:186)
- `gm_tr2` @ <code>0x05D85B</code> → `src/asm/40_gpu_timing.asm:371` (src/asm/11_patch_table.asm:187)
- `gm_fog` @ `0x05D871` → `src/asm/40_gpu_timing.asm:372` (src/asm/11_patch_table.asm:188)
- `gown_clear` @ `0x1830A1` → `src/gpu_own.c:263` (src/asm/11_patch_table.asm:191)
- `lsc_544d0` @ `0x093DA5` → `src/asm/43_lights.asm:22` (src/asm/11_patch_table.asm:193)
- `lsc_547a0` @ `0x093EE3` → `src/asm/43_lights.asm:27` (src/asm/11_patch_table.asm:194)
- `sky_draw_hook` @ `0x18014D` → `src/asm/46_sky.asm:308` (src/asm/11_patch_table.asm:195)
- `ld_bot` @ `0x1882D1` → `src/asm/47_waits_limiter.asm:11` (src/asm/11_patch_table.asm:198)
- `w3_spin` @ `0x185695` → `src/asm/47_waits_limiter.asm:48` (src/asm/11_patch_table.asm:202)
- `w10_spin` @ `0x188507` → `src/asm/47_waits_limiter.asm:69` (src/asm/11_patch_table.asm:204)
- `w10_end` @ `0x18855A` → `src/asm/47_waits_limiter.asm:78` (src/asm/11_patch_table.asm:206)
- `cbsp_node` @ `0x088B92` → `src/asm/52_cbsp.asm:10` (src/asm/11_patch_table.asm:209)
- `cbsp_sph` @ `0x087EAE` → `src/asm/52_cbsp.asm:128` (src/asm/11_patch_table.asm:211)
- `ptl_new_wrap` @ `0x08A153` → `src/asm/53_cpu_levers.asm:6` (src/asm/11_patch_table.asm:212)
- `ptl_new_wrap` @ `0x112BE2` → `src/asm/53_cpu_levers.asm:6` (src/asm/11_patch_table.asm:213)
- `pf_loop` @ `0x184421` → `src/asm/53_cpu_levers.asm:188` (src/asm/11_patch_table.asm:215)
- `pbj_getfix` @ <code>0x18804B</code> → `src/asm/53_cpu_levers.asm:170` (src/asm/11_patch_table.asm:218)
- `pbj_getfix` @ `0x18807C` → `src/asm/53_cpu_levers.asm:170` (src/asm/11_patch_table.asm:220)
- `pbj_getfix` @ `0x188480` → `src/asm/53_cpu_levers.asm:170` (src/asm/11_patch_table.asm:222)
- `pbj_getfix` @ `0x18853A` → `src/asm/53_cpu_levers.asm:170` (src/asm/11_patch_table.asm:224)
- `ptl_upd_wrap` @ `0x108FFD` → `src/asm/53_cpu_levers.asm:246` (src/asm/11_patch_table.asm:225)
- `aip_wrap` @ `0x14E1D8` → `src/asm/53_cpu_levers.asm:261` (src/asm/11_patch_table.asm:227)
- `nmx_wrap` @ `0x08FC08` → `src/asm/53_cpu_levers.asm:222` (src/asm/11_patch_table.asm:231)
- `att_wrap` @ `0x08FC47` → `src/asm/53_cpu_levers.asm:291` (src/asm/11_patch_table.asm:232)
- `obi_wrap` @ `0x090295` → `src/asm/53_cpu_levers.asm:326` (src/asm/11_patch_table.asm:234)
- `div_hook` @ `0x1842D1` → `src/asm/53_cpu_levers.asm:69` (src/asm/11_patch_table.asm:236)
- `rm_lod_wrap` @ `0x05B3AD` → `src/asm/53_cpu_levers.asm:52` (src/asm/11_patch_table.asm:238)
- `rm_lod_wrap` @ `0x05B421` → `src/asm/53_cpu_levers.asm:52` (src/asm/11_patch_table.asm:239)
- `ld_vbl` @ `0x181171` → `src/asm/47_waits_limiter.asm:104` (src/asm/11_patch_table.asm:240)
- `ld_slp` @ `0x012EBC` → `src/asm/47_waits_limiter.asm:177` (src/asm/11_patch_table.asm:242)
- `at_flush` @ `0x1873A9` → `src/asm/48_alpha_test.asm:22` (src/asm/11_patch_table.asm:243)
- `at_flush` @ `0x1846D3` → `src/asm/48_alpha_test.asm:22` (src/asm/11_patch_table.asm:244)
- `at_restore` @ `0x184E3C` → `src/asm/48_alpha_test.asm:58` (src/asm/11_patch_table.asm:245)
- `shd_t_walk` @ `0x05B152` → `src/stock/thunks_shadows.asm:36` (src/asm/11_patch_table.asm:248)
- `shd_t_blur` @ `0x06AB71` → `src/stock/thunks_shadows.asm:73` (src/asm/11_patch_table.asm:249)
- `shd_t_texsel` @ `0x06AB79` → `src/stock/thunks_shadows.asm:90` (src/asm/11_patch_table.asm:251)
- `shd_t_rdraw` @ `0x06B04C` → `src/stock/thunks_shadows.asm:103` (src/asm/11_patch_table.asm:252)
- `shb_t_walk` @ `0x05D513` → `src/stock/thunks_shadows.asm:132` (src/asm/11_patch_table.asm:255)
- `shb_t_cbind` @ `0x06AAD3` → `src/stock/thunks_shadows.asm:188` (src/asm/11_patch_table.asm:256)
- `shb_t_bbind` @ `0x06A887` → `src/stock/thunks_shadows.asm:201` (src/asm/11_patch_table.asm:257)
- `shb_t_cdraw` @ `0x05B60D` → `src/stock/thunks_shadows.asm:208` (src/asm/11_patch_table.asm:258)
- `shb_t_obj` @ `0x05B72D` → `src/stock/thunks_shadows.asm:217` (src/asm/11_patch_table.asm:259)
- `o2_sub` @ `0x0663E6` → `src/asm/45_occ_glue.asm:461` (src/asm/11_patch_table.asm:260)
- `o2_sub` @ `0x0769BB` → `src/asm/45_occ_glue.asm:461` (src/asm/11_patch_table.asm:261)
- `o2_sub` @ `0x075770` → `src/asm/45_occ_glue.asm:461` (src/asm/11_patch_table.asm:262)
- `o2_sub` @ `0x0761EE` → `src/asm/45_occ_glue.asm:461` (src/asm/11_patch_table.asm:263)
- `shd_pre` @ `0x05A98F` → `src/asm/45_occ_glue.asm:596` (src/asm/11_patch_table.asm:264)
- `obj_grp` @ `0x05A825` → `src/asm/45_occ_glue.asm:627` (src/asm/11_patch_table.asm:265)
- `fx_wrap` @ `0x05E32F` → `src/asm/45_occ_glue.asm:654` (src/asm/11_patch_table.asm:266)
- `mdl_ctx` @ `0x0A2964` → `src/asm/45_occ_glue.asm:895` (src/asm/11_patch_table.asm:267)
- `fx_sub` @ `0x0A250A` → `src/asm/45_occ_glue.asm:681` (src/asm/11_patch_table.asm:268)
- `dec_wrap` @ `0x07C1BF` → `src/asm/45_occ_glue.asm:753` (src/asm/11_patch_table.asm:269)
- `ptl_s0` @ `0x05A35C` → `src/asm/45_occ_glue.asm:728` (src/asm/11_patch_table.asm:271)
- `part_wrap` @ `0x0A25F0` → `src/asm/45_occ_glue.asm:930` (src/asm/11_patch_table.asm:273)
- `fp_wpn` @ `0x0D8DFB` → `src/asm/45_occ_glue.asm:908` (src/asm/11_patch_table.asm:274)
- `fp_arm` @ `0x0D8E6D` → `src/asm/45_occ_glue.asm:914` (src/asm/11_patch_table.asm:275)
- `obj_sortw` @ `0x05B776` → `src/asm/45_occ_glue.asm:635` (src/asm/11_patch_table.asm:276)
- `o2_bsp1` @ `0x078655` → `src/asm/45_occ_glue.asm:430` (src/asm/11_patch_table.asm:277)
- `obj_wrap` @ `0x05B6F7` → `src/asm/45_occ_glue.asm:800` (src/asm/11_patch_table.asm:278)
- `lim_wrap` @ `0x0BD984` → `src/asm/47_waits_limiter.asm:133` (src/asm/11_patch_table.asm:279)
- `thr_wrap` @ `0x0BD802` → `src/asm/31_present_pacing.asm:357` (src/asm/11_patch_table.asm:280)
- `ip_tick_wrap` @ `0x0FAB12` → `src/asm/31_present_pacing.asm:409` (src/asm/11_patch_table.asm:281)
- `ea_blh` @ <code>0x07039B</code> → `src/asm/45_occ_glue.asm:1028` (src/asm/11_patch_table.asm:288)
- `ea_ath` @ <code>0x07040B</code> → `src/asm/45_occ_glue.asm:1037` (src/asm/11_patch_table.asm:289)
- `ip_render_wrap` @ `0x0BD978` → `src/asm/31_present_pacing.asm:431` (src/asm/11_patch_table.asm:313)
- `vbl_hook` @ `0x0BB4E1` → `src/asm/31_present_pacing.asm:328` (src/asm/11_patch_table.asm:315)
- `lim_wrap` @ `0x0BCA57` → `src/asm/47_waits_limiter.asm:133` (src/asm/11_patch_table.asm:316)
- `lim_wrap` @ `0x109294` → `src/asm/47_waits_limiter.asm:133` (src/asm/11_patch_table.asm:317)
- `lim_wrap` @ `0x1093C8` → `src/asm/47_waits_limiter.asm:133` (src/asm/11_patch_table.asm:318)
- `rd_any` @ `0x0663FB` → `src/asm/45_occ_glue.asm:1069` (src/asm/11_patch_table.asm:319)
- `rd_any` @ `0x07A995` → `src/asm/45_occ_glue.asm:1069` (src/asm/11_patch_table.asm:320)
- `rd_any` @ `0x0624EE` → `src/asm/45_occ_glue.asm:1069` (src/asm/11_patch_table.asm:321)
- `rd_any` @ `0x062298` → `src/asm/45_occ_glue.asm:1069` (src/asm/11_patch_table.asm:322)
- `rd_any` @ `0x076773` → `src/asm/45_occ_glue.asm:1069` (src/asm/11_patch_table.asm:323)
- `rd_any` @ `0x076F44` → `src/asm/45_occ_glue.asm:1069` (src/asm/11_patch_table.asm:324)
- `rd_any` @ `0x077915` → `src/asm/45_occ_glue.asm:1069` (src/asm/11_patch_table.asm:325)
- `rd_any` @ `0x077A5D` → `src/asm/45_occ_glue.asm:1069` (src/asm/11_patch_table.asm:326)
- `rd_any` @ `0x0737F3` → `src/asm/45_occ_glue.asm:1069` (src/asm/11_patch_table.asm:327)
- `rd_any` @ `0x073A79` → `src/asm/45_occ_glue.asm:1069` (src/asm/11_patch_table.asm:328)
- `clr_hook` @ `0x07E9AC` → `src/asm/41_clear.asm:9` (src/asm/11_patch_table.asm:330)
- `scope_wrap` @ `0x06C461` → `src/asm/40_gpu_timing.asm:466` (src/asm/11_patch_table.asm:332)
- `settex_hook` @ `0x181951` → `src/asm/36_tex_filter.asm:102` (src/asm/11_patch_table.asm:334)
- `flare_ana_hook` @ `0x063E81` → `src/asm/35_hybrid_480w.asm:1117` (src/asm/11_patch_table.asm:336)
- `sun_ray_stub` @ `0x07244D` → `src/asm/35_hybrid_480w.asm:1137` (src/asm/11_patch_table.asm:341)
- `zoom_vsc_hook` @ `0x06BC92` → `src/asm/50_zoom.asm:1` (src/asm/11_patch_table.asm:344)
- `vsm_hook` @ `0x07E40C` → `src/asm/40_gpu_timing.asm:495` (src/asm/11_patch_table.asm:345)
- `nup_hook` @ `0x07E5CA` → `src/asm/40_gpu_timing.asm:533` (src/asm/11_patch_table.asm:346)
- `c36_hook` @ `0x07B743` → `src/seam_model.c:294` (src/asm/11_patch_table.asm:347)
- `vp_halo_hook` @ `0x07E98D + 1` → `src/asm/35_hybrid_480w.asm:1083` (src/asm/11_patch_table.asm:348)
- `aa1x_setup_hook` @ `0x18544C + 1` → `src/asm/34_msaa_resolve.asm:597` (src/asm/11_patch_table.asm:349)
- `aa_copy_hook` @ `0x18546E + 1` → `src/asm/30_res_modes.asm:901` (src/asm/11_patch_table.asm:350)
- `aa_copy_hook` @ `0x18550A + 1` → `src/asm/30_res_modes.asm:901` (src/asm/11_patch_table.asm:351)
- `aa_copy_hook` @ `0x185525 + 1` → `src/asm/30_res_modes.asm:901` (src/asm/11_patch_table.asm:352)
- `fb_pool_alloc` @ `0x188B46` → `src/asm/51_fb_pool.asm:50` (src/asm/11_patch_table.asm:355)
- `fb_pool_alloc` @ `0x188C38` → `src/asm/51_fb_pool.asm:50` (src/asm/11_patch_table.asm:358)
- `fb_pool_alloc` @ `0x188D10` → `src/asm/51_fb_pool.asm:50` (src/asm/11_patch_table.asm:361)
- `fb_pool_free` @ `0x188971` → `src/asm/51_fb_pool.asm:94` (src/asm/11_patch_table.asm:365)
- `screen_tex_hook` @ `0x07E791` → `src/asm/34_msaa_resolve.asm:439` (src/asm/11_patch_table.asm:368)
- `vis_result_hook` @ `0x0604DB` → `src/asm/34_msaa_resolve.asm:225` (src/asm/11_patch_table.asm:369)
- `input_update_hook` @ `0x0BD747` → `src/asm/60_debug_tools.asm:360` (src/asm/11_patch_table.asm:370)
- `hud_draw_hook` @ `HUD_DRAW_CALL + 1` → `src/asm/10_core_hooks.asm:1145` (src/asm/11_patch_table.asm:371)
- `createdevice_hook` @ `CREATEDEVICE_CALL + 1` → `src/asm/31_present_pacing.asm:1` (src/asm/11_patch_table.asm:372)
- `tl_udpin` @ `0x1B2593` → `src/dev/62_telem.asm:674` (src/asm/11_patch_table.asm:389)
- `tl_ipout` @ `0x1B2BAE` → `src/dev/62_telem.asm:596` (src/asm/11_patch_table.asm:391)
- `tl_dc_dip` @ `0x1842D1` → `src/dev/62_telem.asm:783` (src/asm/11_patch_table.asm:394)
- `nm_wrap` @ `0x08FC08` → `src/dev/62_telem.asm:830` (src/asm/11_patch_table.asm:395)
- `nm_rwrap` @ `0x08FC47` → `src/dev/62_telem.asm:852` (src/asm/11_patch_table.asm:396)
- `t0d_rw` @ `0x0BCCCA` → `src/asm/40_gpu_timing.asm:230` (src/asm/11_patch_table.asm:397)
- `t163_ccu` @ `0x05D9A9` → `src/dev/62_telem.asm:1219` (src/asm/11_patch_table.asm:401)
- `t163_vis` @ `0x05D4AC` → `src/dev/62_telem.asm:1238` (src/asm/11_patch_table.asm:402)
- `tl_dc_dv` @ `0x184231` → `src/dev/62_telem.asm:813` (src/asm/11_patch_table.asm:443)
- `rt74_rt` @ `0x07E8A1` → `src/dev/62_telem.asm:1008` (src/asm/11_patch_table.asm:445)
- `rt74_srt` @ `0x1812C1` → `src/dev/62_telem.asm:1064` (src/asm/11_patch_table.asm:447)
- `gown_dpc_stub` @ `0x18A631` → `src/dev/62_telem.asm:1053` (src/asm/11_patch_table.asm:449)
- `tl_xin` @ `0x0E3992` → `src/dev/62_telem.asm:309` (src/asm/11_patch_table.asm:450)
- `tl_xgdc` @ `0x0E376F` → `src/dev/62_telem.asm:371` (src/asm/11_patch_table.asm:451)
- `tl_xopen` @ `0x0E37C2` → `src/dev/62_telem.asm:428` (src/asm/11_patch_table.asm:452)
- `tl_xclose` @ `0x0E37A5` → `src/dev/62_telem.asm:442` (src/asm/11_patch_table.asm:453)
- `tl_xclose` @ `0x0E3648` → `src/dev/62_telem.asm:442` (src/asm/11_patch_table.asm:454)
- `tl_xset` @ `0x0E36F8` → `src/dev/62_telem.asm:451` (src/asm/11_patch_table.asm:455)
- `tl_xset` @ `0x0E370C` → `src/dev/62_telem.asm:451` (src/asm/11_patch_table.asm:456)
- `pt_ckpt_hook` @ `0x0BD5B9` → `src/playtest/64_playtest.asm:817` (src/asm/11_patch_table.asm:460)
- `pt_revert_hook` @ `0x0BD537` → `src/playtest/64_playtest.asm:833` (src/asm/11_patch_table.asm:461)
- `pt_revert_hook` @ `0x0BD5F5` → `src/playtest/64_playtest.asm:833` (src/asm/11_patch_table.asm:462)
- `pt_revert_hook` @ `0x0BD61C` → `src/playtest/64_playtest.asm:833` (src/asm/11_patch_table.asm:463)
- `pt_coresave_hook` @ `0x0BD6A0` → `src/playtest/64_playtest.asm:847` (src/asm/11_patch_table.asm:464)
- `pt_coreload_hook` @ `0x0BD6BA` → `src/playtest/64_playtest.asm:875` (src/asm/11_patch_table.asm:465)
- `hg_coreload_hook` @ `0x0BD6BA` → `src/dev/62_telem.asm:256` (src/asm/11_patch_table.asm:467)
