; PART 2  MOD OPTIONS MENU
; Settings > (profile) > MOD OPTIONS. All option/page/list tables and
; the settings bytes (set_*) every other part reads.
; ############################################################################

; ============================================================================
; MOD OPTIONS MENU   - Settings > (profile) > MOD OPTIONS
; ============================================================================
; Native Halo UI. After ui.map loads we inject new tags at runtime:
;   * profile_edit_select_list gets a 6th item "MOD OPTIONS" (SAVE CHANGES moves
;     down one row). Item opens our mod_options_screen.
;   * mod_options_screen/menu/rows/labels/spinners are CLONES of the Advanced
;     Controls definitions (same fonts/colors/behaviour), re-pointed to our data.
;   * Our new definitions get new tag-index entries: the 983-entry tag array is
;     copied to scratch memory, our entries appended, [g_tag_array] re-pointed.
;   * Event handler slots 3/4 ("unused") = mod_opts_init / mod_opts_save.
;     Game-data-input slot 2 ("unused") = mod_edit_list_update (replaces fn 15
;     on the profile edit list so the description pic index can be remapped).
; TO ADD AN OPTION: add a MOD_LIST (if new value set) + one MOD_OPTION line +
; a settings byte. Nothing else changes. Rows are 30px apart; ~11 rows fit.
; RE refs (retail NTSC 1.0):
;   0x353B0 map_load(name) stdcall ret 4; sets [0x2DF1C4]=hdr, [0x39CE24]=tags
;   0x58DD4 the only CALL map_load -> hooked
;   tag entry 0x20: class,parent,parent2,id,name,data,0,0 ; data=(id&0xFFFF)*0x20+0x14
;   0x209030 event fn table [102] : fn(ECX=widget inst, 1 stack arg) -> AL, ret 4
;   0x208930 gdi fn table  [41]  : fn(ECX=widget inst), ret
;   widget instance: +0x0E type(2=spinner) +0x2C next sibling +0x34 first child
;                    +0x38 focused child +0x3C spinner index(w) +0x40 string idx(w)
;                    +0x48 ext-desc widget +0x50 bitmap idx(w)
;   ui_widget_definition (DeLa 0x3EC): +0x24 bounds(t,l,b,r) +0x48 gdi refl
;     +0x54 events refl (72B: flags,type16,fn16,dep16..) +0xEC ustr dep
;     +0x12E string idx  +0x3E0 children refl (80B: dep16,name32,flags,ctl,v@36,h@38)
;   ustr: refl(count,ptr,0) of 20B refs {size_bytes,0,fileoff,ptr,0}
; ============================================================================

; (constants live in PART 0, "Mod options menu: ui.map tag constants")

; ---------------------------------------------------------------------------
; OPTION DATA  (edit here)
; ---------------------------------------------------------------------------
; Simpler/robust form: list = count + pointers to utf16 strings defined by U16
%macro U16 2
    %1: dw __utf16__(%2), 0
%endmacro
%macro U16H 2
    %1: dw __utf16__(%2), 0
%endmacro

ALIGN 4
mod_lists:                            ; list table: ptrs (index = list id)
    dd  list_res, list_onoff, list_msaa, list_filter, list_shot, list_fps, list_dmax, list_dmin
    dd  list_texf, list_stats, list_vsync
MOD_LIST_COUNT equ ($ - mod_lists) / 4

list_res:   dd 5, s_480p, s_480ana, s_480wide, s_720p, s_1080i
list_onoff: dd 2, s_off, s_on
; list_msaa / help_msaa are in DISPLAY order (fix round, owner: cheapest to most expensive GPU cost). The ini
; value (set_msaa_*, = the index into ms_types / ms_ss / ms_samples, 30_res_modes.asm) stays append-only; aa_p2i maps a
; spinner position to the ini value, aa_i2p back (mod_opts_init / mod_opts_save / aa_menu_skip). Basis per entry: menu display order.
; Ini value 10, position 2 loads as SEAM (ini_load); the GEAA budget supplies adaptation.
list_msaa:  dd 10, s_off, s_seam, s_2x, s_2xq, s_2xss, s_2xssh, s_4x, s_4xg, s_4xss, s_4xssg
    FR_GUARD_BEGIN aa_p2i
aa_p2i:     db 0, 9, 1, 3, 5, 6, 2, 4, 7, 8  ; spinner position -> ini value
    FR_GUARD_END aa_p2i
    FR_GUARD_BEGIN aa_i2p
aa_i2p:     db 0, 2, 6, 3, 7, 4, 5, 8, 9, 1  ; ini value -> spinner position
    FR_GUARD_END aa_i2p
AA_LIST_ID  equ 2                                ; mod_lists index of list_msaa
list_texf:  dd 3, s_tfdef, s_tfa2, s_tfa4
list_filter: dd 2, s_linear, s_gauss
list_stats:  dd 4, s_off, s_stf, s_stl, s_stfull     ;
list_shot:  dd 4, s_shk_bb, s_shk_back, s_shk_l3r3, s_shk_custom
list_fps:   dd 2, s_fps30, s_fps60                ; governor UNCAPPED = VSYNC OFF
list_vsync: dd 4, s_off, s_on, s_vsoft, s_vsad   ; governor OFF (uncapped) / ON / SOFT / ADAPTIVE
list_dmax:  dd 5, s_r720, s_r648, s_r576, s_r540, s_r468
list_dmin:  dd 9, s_r360, s_r432, s_r468, s_r540, s_r576, s_r720, s_r324, s_r288, s_r252

U16 s_480p,  '480P'
U16 s_480ana, '480P ANA'
U16 s_480wide, '480P WIDE'
U16 s_720p,  '720P'
U16 s_1080i, '1080I'
U16 s_off,   'OFF'
U16 s_on,    'ON'
U16 s_stf,   'FPS'
U16 s_stl,   'LIGHT'
U16 s_stfull, 'FULL'
U16 s_2x,    '2X'
U16 s_4x,    '4X'
U16 s_2xq,   '2X QUINCUNX'
U16 s_4xg,   '4X GAUSSIAN'
U16 s_2xss,  '2X SS VERTICAL'          ; Index 5, type 0x2012
U16 s_seam, 'GEAA'                   ; Index 9: post-AA Geometric Edge AA (src/seam.c)
U16 s_2xssh, '2X SS HORIZONTAL'
U16 s_4xss,  '4X SUPERSAMPLE'
U16 s_4xssg, '4X SS GAUSSIAN'
U16 s_tfdef, 'DEFAULT'
U16 s_tftri, 'TRILINEAR'
U16 s_tfa2,  'ANISO 2X'
U16 s_tfa4,  'ANISO 4X'
U16 s_linear, 'LINEAR'
U16 s_gauss, 'GAUSSIAN'
U16 s_shk_bb, 'BACK+BLACK'
U16 s_shk_back, 'BACK'
U16 s_shk_l3r3, 'L3+R3'
U16 s_shk_custom, 'CUSTOM'
U16 s_fps30, '30 FPS'
U16 s_fps60, '60 FPS'
U16 s_vsoft, 'SOFT'
U16 s_vsad, 'ADAPTIVE'
U16 s_r720, '1280X720'
U16 s_r648, '1152X648'
U16 s_r576, '1024X576'
U16 s_r540, '960X540'
U16 s_r468, '832X468'          ; exact 16:9, H multiple of 36
U16 s_r432, '768X432'
U16 s_r360, '640X360'
U16 s_r324, '576X324'          ; governor
U16 s_r288, '512X288'
U16 s_r252, '448X252'

; MOD_OPTION label_str, list_id, setting_byte, help_table, ini_key
;   help_table = one utf16 ptr PER VALUE of the option's list (same order).
;   The bottom help line shows help[value] for the focused row (engine gdi 17:
;   index = sum(item counts of rows above) + current value).
ALIGN 4
mod_options:                          ; 20 bytes each
%macro MOD_OPTION 5
    dd  %1, %2, %3, %4, %5
%endmacro
    MOD_OPTION s_lbl_res_menu,  0, set_res_menu,  help_res_menu, k_res_menu
    MOD_OPTION s_lbl_res_sp,    0, set_res_sp,    help_res_sp,   k_res_sp
    MOD_OPTION s_lbl_res_mp,    0, set_res_mp,    help_res_mp,   k_res_mp
    MOD_OPTION s_lbl_msaa_menu, 2, set_msaa_menu, help_msaa,     k_msaa_menu
    MOD_OPTION s_lbl_msaa_sp,   2, set_msaa_sp,   help_msaa,     k_msaa_sp
    MOD_OPTION s_lbl_msaa_mp,   2, set_msaa_mp,   help_msaa,     k_msaa_mp
    MOD_OPTION s_lbl_filter,    3, set_filter,    help_filter,   k_filter
    MOD_OPTION s_lbl_stats,     9, set_stats,     help_stats,    k_stats
    MOD_OPTION s_lbl_shot,      4, set_shot,      help_shot,     k_shot
    MOD_OPTION s_lbl_vsync_menu, 10, set_vsync_menu, help_vsync,  k_vsync_menu
    MOD_OPTION s_lbl_vsync_sp,  10, set_vsync_sp,  help_vsync,    k_vsync_sp
    MOD_OPTION s_lbl_vsync_mp,  10, set_vsync_mp,  help_vsync,    k_vsync_mp
    MOD_OPTION s_lbl_fps_menu,  5, set_fps_menu,  help_fps,      k_fps_menu
    MOD_OPTION s_lbl_fps_sp,    5, set_fps_sp,    help_fps,      k_fps_sp
    MOD_OPTION s_lbl_fps_mp,    5, set_fps_mp,    help_fps,      k_fps_mp
    MOD_OPTION s_lbl_dyn_sp,    1, set_dyn_sp,    help_dyn,      k_dyn_sp
    MOD_OPTION s_lbl_dyn_mp,    1, set_dyn_mp,    help_dyn,      k_dyn_mp
    MOD_OPTION s_lbl_dyn_max,   6, set_dyn_max,   help_dmax,     k_dyn_max
    MOD_OPTION s_lbl_dyn_min,   7, set_dyn_min,   help_dmin,     k_dyn_min
    MOD_OPTION s_lbl_texf_menu, 8, set_texf_menu, help_texf,     k_texf_menu
    MOD_OPTION s_lbl_texf_sp,   8, set_texf_sp,   help_texf,     k_texf_sp
    MOD_OPTION s_lbl_texf_mp,   8, set_texf_mp,   help_texf,     k_texf_mp
    MOD_OPTION s_lbl_popts,     1, set_popts,     help_popts,    k_popts        ; governor ADAPTIVE QUALITY
    MOD_OPTION s_lbl_occ,       1, set_occ,       help_occ,      k_occ          ;
    ; Triple buffering and interpolation are always on. Dynamic resolution uses
    ; FRAME RATE; AA follows the mode, FULL STATS supplies performance counters,
    ; and VSYNC SOFT controls top-band tearing.
MOD_OPT_COUNT equ ($ - mod_options) / 20
%define OPT_SZ 20
    FR_GUARD_BEGIN k_res_menu
k_res_menu:  db 'res_menu', 0
    FR_GUARD_END k_res_menu
    FR_GUARD_BEGIN k_res_sp
k_res_sp:    db 'res_sp', 0
    FR_GUARD_END k_res_sp
    FR_GUARD_BEGIN k_res_mp
k_res_mp:    db 'res_mp', 0
    FR_GUARD_END k_res_mp
    FR_GUARD_BEGIN k_msaa_menu
k_msaa_menu: db 'msaa_menu', 0
    FR_GUARD_END k_msaa_menu
    FR_GUARD_BEGIN k_msaa_sp
k_msaa_sp:   db 'msaa_sp', 0
    FR_GUARD_END k_msaa_sp
    FR_GUARD_BEGIN k_msaa_mp
k_msaa_mp:   db 'msaa_mp', 0
    FR_GUARD_END k_msaa_mp
    FR_GUARD_BEGIN k_filter
k_filter:    db 'wide_filter', 0
    FR_GUARD_END k_filter
    FR_GUARD_BEGIN k_stats
k_stats:     db 'debug_stats', 0
    FR_GUARD_END k_stats
    FR_GUARD_BEGIN k_shot
k_shot:      db 'screenshot_keys', 0
    FR_GUARD_END k_shot
    FR_GUARD_BEGIN k_vsync_menu
k_vsync_menu: db 'vsync_menu', 0
    FR_GUARD_END k_vsync_menu
    FR_GUARD_BEGIN k_fps_menu
k_fps_menu:  db 'fps_menu', 0
    FR_GUARD_END k_fps_menu
    FR_GUARD_BEGIN k_dyn_sp
k_dyn_sp:    db 'dynres_sp', 0
    FR_GUARD_END k_dyn_sp
    FR_GUARD_BEGIN k_dyn_mp
k_dyn_mp:    db 'dynres_mp', 0
    FR_GUARD_END k_dyn_mp
    FR_GUARD_BEGIN k_texf_menu
k_texf_menu: db 'texture_filter_menu', 0
    FR_GUARD_END k_texf_menu
    FR_GUARD_BEGIN k_texf_sp
k_texf_sp:   db 'texture_filter_sp', 0
    FR_GUARD_END k_texf_sp
    FR_GUARD_BEGIN k_texf_mp
k_texf_mp:   db 'texture_filter_mp', 0
    FR_GUARD_END k_texf_mp
    FR_GUARD_BEGIN k_occ
k_occ:       db 'occlusion_culling', 0         ;
    FR_GUARD_END k_occ
    FR_GUARD_BEGIN k_popts
k_popts:     db 'adaptive_quality', 0         ; Governor; perf_disable masks individual options
    FR_GUARD_END k_popts
    FR_GUARD_BEGIN k_dyn_max
k_dyn_max:   db 'dynres_max', 0
    FR_GUARD_END k_dyn_max
    FR_GUARD_BEGIN k_dyn_min
k_dyn_min:   db 'dynres_min', 0
    FR_GUARD_END k_dyn_min
    FR_GUARD_BEGIN k_fps_sp
k_fps_sp:    db 'fps_sp', 0
    FR_GUARD_END k_fps_sp
    FR_GUARD_BEGIN k_fps_mp
k_fps_mp:    db 'fps_mp', 0
    FR_GUARD_END k_fps_mp
    FR_GUARD_BEGIN k_vsync_sp
k_vsync_sp:  db 'vsync_sp', 0
    FR_GUARD_END k_vsync_sp
    FR_GUARD_BEGIN k_vsync_mp
k_vsync_mp:  db 'vsync_mp', 0
    FR_GUARD_END k_vsync_mp
ALIGN 4

; ---------------------------------------------------------------------------
; PAGES : root + sub menus. A row is an option index (into
; mod_options) or LINK(p) = a row that opens page p. Page 0 = root (opened
; by the MOD OPTIONS item). A on a link row opens the page (the row handles
; the event); A elsewhere = save this page + back (the menu's save event).
; ---------------------------------------------------------------------------
%define LINK(p)     (0x8000 | (p))
%define PAGE_MAXR   6
%define O_RES_MENU    0
%define O_RES_SP      1
%define O_RES_MP      2
%define O_MSAA_MENU   3
%define O_MSAA_SP     4
%define O_MSAA_MP     5
%define O_FILTER      6
%define O_STATS       7
%define O_SHOT        8
%define O_VSYNC_MENU  9
%define O_VSYNC_SP    10
%define O_VSYNC_MP    11
%define O_FPS_MENU    12
%define O_FPS_SP      13
%define O_FPS_MP      14
%define O_DYN_SP      15
%define O_DYN_MP      16
%define O_DYN_MAX     17
%define O_DYN_MIN     18
%define O_TEXF_MENU   19
%define O_TEXF_SP     20
%define O_TEXF_MP     21
%define O_POPTS       22
%define O_OCC         23
mod_pages:                            ; title, link help, row count, rows[PAGE_MAXR]
    dd  s_header,   h_lk0, 4, LINK(1), LINK(2), LINK(3), LINK(4), 0, 0
    dd  s_pg_res,   h_lk1, 6, O_RES_MENU, O_RES_SP, O_RES_MP, O_FILTER, O_DYN_SP, O_DYN_MP
    dd  s_pg_aa,    h_lk2, 6, O_MSAA_MENU, O_MSAA_SP, O_MSAA_MP, O_TEXF_MENU, O_TEXF_SP, O_TEXF_MP
    dd  s_pg_fps,   h_lk3, 6, O_FPS_MENU, O_FPS_SP, O_FPS_MP, O_VSYNC_MENU, O_VSYNC_SP, O_VSYNC_MP
    dd  s_pg_adv,   h_lk4, 6, O_POPTS, O_OCC, O_STATS, O_SHOT, O_DYN_MAX, O_DYN_MIN
%define PG_SZ       (12 + 4 * PAGE_MAXR)
PAGE_COUNT equ ($ - mod_pages) / PG_SZ
U16 s_pg_res,  'RESOLUTION'
U16 s_pg_aa,   'ANTI-ALIASING'
U16 s_pg_fps,  'FRAME RATE & VSYNC'
U16 s_pg_adv,  'ADVANCED'
U16H h_lk0, `Halo HD mod settings.`
U16H h_lk1, `Resolution for the main menu, campaign and\r\nmultiplayer, upscale filter, dynamic resolution.`
U16H h_lk2, `Anti-aliasing for the main menu, campaign and\r\nmultiplayer, and texture filtering.`
U16H h_lk3, `Target frame rate and v-sync for the main menu,\r\ncampaign and multiplayer.`
U16H h_lk4, `Adaptive quality, culling, stats overlay,\r\nscreenshot buttons, dynamic resolution range.`

    FR_GUARD_BEGIN help_res_menu
help_res_menu: dd h_rn0, h_rn1, h_rn2, h_rn3, h_rn4
    FR_GUARD_END help_res_menu
    FR_GUARD_BEGIN help_res_sp
help_res_sp: dd h_rs0, h_rs1, h_rs2, h_rs3, h_rs4
    FR_GUARD_END help_res_sp
    FR_GUARD_BEGIN help_res_mp
help_res_mp: dd h_rm0, h_rm1, h_rm2, h_rm3, h_rm4
    FR_GUARD_END help_res_mp
    FR_GUARD_BEGIN help_msaa
help_msaa:   dd h_aa0, h_aa9, h_aa1, h_aa3, h_aa5, h_aa6, h_aa2, h_aa4, h_aa7, h_aa8   ; display order (= list_msaa)
    FR_GUARD_END help_msaa
    FR_GUARD_BEGIN help_popts
help_popts:  dd h_po0, h_po1
    FR_GUARD_END help_popts
    FR_GUARD_BEGIN help_occ
help_occ:    dd h_oc0, h_oc1
    FR_GUARD_END help_occ
    FR_GUARD_BEGIN help_texf
help_texf:   dd h_tf0, h_tf2, h_tf3
    FR_GUARD_END help_texf
    FR_GUARD_BEGIN help_filter
help_filter: dd h_fl0, h_fl1
    FR_GUARD_END help_filter
    FR_GUARD_BEGIN help_stats
help_stats:  dd h_st0, h_st1, h_st2, h_st3
    FR_GUARD_END help_stats
    FR_GUARD_BEGIN help_shot
help_shot:   dd h_sk0, h_sk1, h_sk2, h_sk3
    FR_GUARD_END help_shot
    FR_GUARD_BEGIN help_vsync
help_vsync:  dd h_vs0, h_vs1, h_vs3, h_vs2
    FR_GUARD_END help_vsync
    FR_GUARD_BEGIN help_fps
help_fps:    dd h_fp0, h_fp1
    FR_GUARD_END help_fps
    FR_GUARD_BEGIN help_dyn
help_dyn:    dd h_dy0, h_dy1
    FR_GUARD_END help_dyn
    FR_GUARD_BEGIN help_dmax
help_dmax:   dd h_dx0, h_dx0, h_dx0, h_dx0, h_dx0
    FR_GUARD_END help_dmax
    FR_GUARD_BEGIN help_dmin
help_dmin:   dd h_dn0, h_dn0, h_dn0, h_dn0, h_dn0, h_dn0, h_dn0, h_dn0, h_dn0
    FR_GUARD_END help_dmin
U16H h_dy0, `Fixed resolution (the RESOLUTION setting for\r\nthis mode).`
U16H h_dy1, `3D resolution drops toward MIN (ADVANCED) to hold\r\nthe FRAME RATE. HUD stays sharp. Forces V-sync.`
U16H h_dx0, `Highest 3D resolution (720p output; HUD/UI\r\nalways at 720p).`
U16H h_dn0, `Lowest 3D resolution it may drop to.`
U16H h_fp0, `30 FPS target (original cap). Slow frames are\r\npaced evenly; objects drawn between game ticks.`
U16H h_fp1, `60 FPS target: motion drawn between the 30 Hz\r\ngame ticks (no extra lag). Lower res helps.`
U16H h_vs0, `V-sync off, uncapped: frames show as soon as\r\nready (tearing). On at 1080I, movies, loading.`
U16H h_vs1, `V-sync on: frames flip on the TV refresh.\r\nNo tearing.`
U16H h_vs2, `Adaptive: v-sync, but a late frame is shown\r\nright away (one tear) instead of a refresh later.`
U16H h_vs3, `Soft: v-sync; a frame that is just late flips at\r\nonce (tear in the top 10%, mostly offscreen).`
U16H h_rn0, `Main menu at the original 640x480 (4:3).`
U16H h_rn1, `640x480 anamorphic 16:9 (TV stretches it).`
U16H h_rn2, `Main menu at 854x480 widescreen,\r\nscaled up to a 720p signal.`
U16H h_rn3, `Main menu at 1280x720 widescreen.`
U16H h_rn4, `Main menu at 1920x1080 interlaced. Your TV must\r\nsupport 1080i (dashboard setting is overridden).`
U16H h_rs0, `Campaign at the original 640x480 (4:3).`
U16H h_rs1, `640x480 anamorphic 16:9 (TV stretches it).\r\nHUD is drawn 4:3 in the centre.`
U16H h_rs2, `Campaign 3D at 854x480 scaled to 720p, HUD and\r\ntext sharp at 720p. Faster than 720P.`
U16H h_rs3, `Campaign at 1280x720 widescreen,\r\nwith a pillarboxed HUD.`
U16H h_rs4, `Campaign at 1920x1080 interlaced. Your TV must\r\nsupport 1080i (dashboard setting is overridden).`
U16H h_rm0, `Multiplayer at the original 640x480 (4:3).\r\nBest performance for 4-player split screen.`
U16H h_rm1, `Multiplayer 640x480 anamorphic 16:9\r\n(TV stretches it).`
U16H h_rm2, `Multiplayer at 854x480 widescreen, scaled up\r\nto 720p. Good for split screen performance.`
U16H h_rm3, `Multiplayer at 1280x720 widescreen,\r\nwith a pillarboxed HUD.`
U16H h_rm4, `Multiplayer at 1920x1080 interlaced. Your TV must\r\nsupport 1080i (dashboard setting is overridden).`
U16H h_aa0, `No hardware anti-aliasing.`
U16H h_aa1, `2x multisample anti-aliasing. EXPERIMENTAL:\r\nsome screen effects may break. Off at 1080I.`
U16H h_aa2, `4x multisample anti-aliasing. EXPERIMENTAL.\r\nOff at 1080I.`
U16H h_aa3, `2x multisample, quincunx filter (blurs across\r\nneighbours: smoother, softer). Off at 1080I.`
U16H h_aa4, `4x multisample, gaussian filter (softer than 4X).\r\nOff at 1080I.`
U16H h_aa5, `2x vertical supersample: smooths near-horizontal\r\nedges. EXPERIMENTAL. Not at 480P WIDE/dynamic/1080I.`
U16H h_aa6, `2x horizontal supersample: smooths near-vertical\r\nedges. EXPERIMENTAL. Not at 480P WIDE/dynamic/1080I.`
U16H h_aa7, `4x supersample, linear (very heavy GPU load).\r\nEXPERIMENTAL. Not at 480P WIDE/dynamic/1080I.`
U16H h_aa8, `4x supersample, gaussian (softer, very heavy).\r\nEXPERIMENTAL. Not at 480P WIDE/dynamic/1080I.`
U16H h_aa9, `GEAA (Geometric Edge AA): geometry edge lines.\r\nCuller on. Skips at 1080I.`
U16H h_po0, `Fixed quality. (No-visual-change optimizations\r\nalways stay on.)`
U16H h_oc0, `No CPU occlusion culling (lowest CPU use).`
U16H h_oc1, `CPU skips hidden level/objects/effects (no visual\r\nchange). Costs CPU time: an overclock helps a lot.`
U16H h_po1, `Light radius, flares and decals give a little\r\nquality first to hold the FRAME RATE.`
U16H h_tf0, `Texture filtering as the game sets it\r\n(trilinear).`
U16H h_tf1, `Trilinear: blends between mip levels\r\n(no visible mip bands).`
U16H h_tf2, `Anisotropic 2x: sharper textures at glancing\r\nangles. Costs fill rate.`
U16H h_tf3, `Anisotropic 4x (Xbox hardware maximum; 8x/16x\r\nare not supported). Heavy on fill rate.`
U16H h_st0, `No stats overlay. In game, hold BACK and\r\npress DOWN to cycle the stats modes.`
U16H h_st1, `Frame rate only (lowest overhead).\r\nIn game: BACK+DOWN cycles the modes.`
U16H h_st2, `FPS, resolution, AA, free memory, CPU and GPU\r\nload. In game: BACK+DOWN cycles the modes.`
U16H h_st3, `Everything, incl. GPU/CPU time per render phase\r\n(heavier). In game: BACK+DOWN cycles modes.`
U16H h_sk0, `Screenshot (D:\\screenshots): hold BACK,\r\npress BLACK.`
U16H h_sk1, `Screenshot (D:\\screenshots): BACK alone.\r\n(BACK is also used by some menus.)`
U16H h_sk2, `Screenshot (D:\\screenshots): click both\r\nthumbsticks (L3+R3).`
U16H h_sk3, `Custom combo. After ACCEPT, hold the buttons\r\nyou want, then release them.`
U16H h_fl0, `480P WIDE upscale uses bilinear filtering\r\n(sharper, can look uneven at 1.5x).`
U16H h_fl1, `480P WIDE upscale uses gaussian filtering\r\n(softer, smoother). EXPERIMENTAL.`

U16 s_lbl_res_menu, 'RESOLUTION (MENU):'
U16 s_lbl_res_sp, 'RESOLUTION (SP):'
U16 s_lbl_res_mp, 'RESOLUTION (MP):'
U16 s_lbl_msaa_menu, 'ANTI-ALIASING (MENU):'
U16 s_lbl_msaa_sp, 'ANTI-ALIASING (SP):'
U16 s_lbl_msaa_mp, 'ANTI-ALIASING (MP):'
U16 s_lbl_filter, '480P WIDE SCALING:'
U16 s_lbl_stats, 'STATS OVERLAY:'
U16 s_lbl_shot,  'SCREENSHOT KEYS:'
U16 s_lbl_vsync_menu, 'VSYNC (MENU):'
U16 s_lbl_fps_menu, 'FRAME RATE (MENU):'
U16 s_lbl_dyn_sp, 'DYNAMIC RES (SP):'
U16 s_lbl_dyn_mp, 'DYNAMIC RES (MP):'
U16 s_lbl_dyn_max, 'DYN RES MAX:'
U16 s_lbl_dyn_min, 'DYN RES MIN:'
U16 s_lbl_texf_menu, 'TEXTURE FILTER (MENU):'
U16 s_lbl_texf_sp, 'TEXTURE FILTER (SP):'
U16 s_lbl_texf_mp, 'TEXTURE FILTER (MP):'
U16 s_lbl_popts,   'ADAPTIVE QUALITY:'
U16 s_lbl_occ,     'OCCLUSION CULLING:'
U16 s_lbl_fps_sp, 'FRAME RATE (SP):'
U16 s_lbl_fps_mp, 'FRAME RATE (MP):'
U16 s_lbl_vsync_sp, 'VSYNC (SP):'
U16 s_lbl_vsync_mp, 'VSYNC (MP):'
U16 s_header,     'MOD OPTIONS'
U16 s_item,       'MOD OPTIONS'
s_item_desc: dw __utf16__(`Halo HD mod settings\r\n\r\nCurrent Profile:`), 0

; settings (later: persisted to E:). Values = index into the option's list.
g_mod_settings:
    db  1                             ; settings version
set_res_menu: db 3                    ; 720P (index into list_res)
set_res_sp: db 3                      ; 720P
set_res_mp: db 3                      ; 720P
set_msaa_menu: db 0                   ; OFF
set_msaa_sp: db 0                     ; OFF
set_msaa_mp: db 0                     ; OFF
set_filter: db 0                      ; LINEAR
set_stats:  db 0                      ; OFF
set_shot:   db 0                      ; BACK+BLACK
set_wideui: db 0                      ; Hybrid UI is always on
set_vsync_menu: db 1                  ; ON (per map type)
set_vsync_sp: db 1
set_vsync_mp: db 1
set_fps_menu: db 0                    ; 30 (per map type)
set_dyn_sp: db 0                      ; dynamic resolution
set_dyn_mp: db 0
set_dyn_max: db 0                     ; 1280x720
set_dyn_min: db 0                     ; 640x360
set_fps_sp: db 0
set_fps_mp: db 0
set_texf_menu: db 0                   ; TEXTURE FILTER per map type
set_texf_sp: db 0
set_texf_mp: db 0
set_texfilt: db 0                     ; EFFECTIVE
set_pstats: db 0                      ; PERF STATS overlay (GPU timing)
set_popts:  db 1                      ; governor ADAPTIVE QUALITY (-> g_popts_on; default ON)
set_occ:    db 1                      ; OCCLUSION CULLING (-> g_occ_on 0 / 2)
set_fps:    db 0                      ; EFFECTIVE
set_vsync:  db 1                      ; EFFECTIVE
g_ip_en:    db 1                      ; governor interpolation always on (internal, A/B slot target)
ALIGN 4

; description pic remap for the 6-item profile edit list (bitmap has 5 pics)
    FR_GUARD_BEGIN edit_pic_map
edit_pic_map: dw 0, 1, 2, 3, 2, 4
    FR_GUARD_END edit_pic_map

; ---------------------------------------------------------------------------
; new-tag numbering (deterministic, assigned in this order)
; ---------------------------------------------------------------------------
%define K_ITEM        0
%define K_LISTS       1                                   ; ustr per list
%define K_SPINS       (K_LISTS + MOD_LIST_COUNT)          ; spinner def per list
%define K_PAGES       (K_SPINS + MOD_LIST_COUNT)
%define PK_SCREEN     0                                   ; per-page tag offsets
%define PK_MENU       1
%define PK_HEADER     2
%define PK_HELP_DEF   3
%define PK_USTR_MAIN  4
%define PK_USTR_HELP  5
%define PK_ROWS       6
%define PK_LABELS     (PK_ROWS + PAGE_MAXR)
%define PAGE_K        (PK_LABELS + PAGE_MAXR)
%define K_PAGE(p)     (K_PAGES + (p) * PAGE_K)
%define K_TOTAL       (K_PAGES + PAGE_COUNT * PAGE_K)
%define TAG_ID(k)     ((((TAG_SALT + (k)) & 0xFFFF) << 16) | (UI_TAG_COUNT + (k)))

; template verification table: index, expected name
ALIGN 4
mod_tmpl_check:
    dd TI_COLOR_ITEM, n_t0
    dd TI_ADV_SCREEN, n_t1
    dd TI_ADV_MENU,   n_t2
    dd TI_ROW,        n_t3
    dd TI_LABEL,      n_t4
    dd TI_SPIN,       n_t5
    dd TI_EDIT_LIST,  n_t6
    dd TI_SAVE_ITEM,  n_t7
    dd TI_EDIT_OPTS,  n_t8
    dd TI_EDIT_DESC,  n_t9
    dd TI_EDIT_SCREEN, n_t10
    dd TI_ADV_HELP,   n_t11
    dd UI_TAG_COUNT - 1, n_scen
    dd 0xFFFFFFFF
%define PPE 'ui\shell\main_menu\settings_select\player_setup\player_profile_edit\'
    FR_GUARD_BEGIN n_t0
n_t0: db PPE, 'color_profile_item', 0
    FR_GUARD_END n_t0
    FR_GUARD_BEGIN n_t1
n_t1: db PPE, 'advanced_controls\advanced_controls_screen', 0
    FR_GUARD_END n_t1
    FR_GUARD_BEGIN n_t2
n_t2: db PPE, 'advanced_controls\advanced_controls_menu', 0
    FR_GUARD_END n_t2
    FR_GUARD_BEGIN n_t3
n_t3: db PPE, 'advanced_controls\op_invert_joystick', 0
    FR_GUARD_END n_t3
    FR_GUARD_BEGIN n_t4
n_t4: db PPE, 'advanced_controls\invert_joystick_label', 0
    FR_GUARD_END n_t4
    FR_GUARD_BEGIN n_t5
n_t5: db PPE, 'advanced_controls\invert_joystick_spinner', 0
    FR_GUARD_END n_t5
    FR_GUARD_BEGIN n_t6
n_t6: db PPE, 'profile_edit_select_list', 0
    FR_GUARD_END n_t6
    FR_GUARD_BEGIN n_t7
n_t7: db PPE, 'save_changes_profile_item', 0
    FR_GUARD_END n_t7
    FR_GUARD_BEGIN n_t8
n_t8: db PPE, 'profile_edit_options', 0
    FR_GUARD_END n_t8
    FR_GUARD_BEGIN n_t9
n_t9: db PPE, 'profile_edit_descriptions', 0
    FR_GUARD_END n_t9
    FR_GUARD_BEGIN n_t10
n_t10: db PPE, 'player_profile_edit_screen', 0
    FR_GUARD_END n_t10
    FR_GUARD_BEGIN n_t11
n_t11: db PPE, 'advanced_controls\advanced_controls_help', 0
    FR_GUARD_END n_t11
    FR_GUARD_BEGIN n_scen
n_scen: db 'levels\ui\ui', 0
    FR_GUARD_END n_scen
    FR_GUARD_BEGIN n_newtag
n_newtag: db 'ui\mod720\mod_options', 0
    FR_GUARD_END n_newtag

ALIGN 4
g_ui_scratch:        dd 0             ; base of UI_SCRATCH_SIZE block (alloc at boot)
g_ui_bump:           dd 0             ; bump pointer
g_ui_inject_status:  dd 0             ; 0 never, 1 ok, 2+ = fail reason (debug)
g_ui_inject_count:   dd 0
    FR_GUARD_BEGIN g_tmpl_data
g_tmpl_data:         times 16 dd 0    ; data ptrs of templates (same order as check table)
    FR_GUARD_END g_tmpl_data
    FR_GUARD_BEGIN g_new_data
g_new_data:          times 192 dd 0   ; data ptr per new tag k
    FR_GUARD_END g_new_data
    FR_GUARD_BEGIN g_new_isustr
g_new_isustr:        times 192 db 0
    FR_GUARD_END g_new_isustr
    FR_GUARD_BEGIN g_page_menu_tag
g_page_menu_tag:     times 8 dd 0     ; menu tag id per page (init/save/help dispatch)
    FR_GUARD_END g_page_menu_tag
    FR_GUARD_BEGIN g_help_base
g_help_base:         times 8*PAGE_MAXR dw 0 ; first help string per page row
    FR_GUARD_END g_help_base
g_edit_list_tag:     dd 0
%if K_TOTAL > 192
  %error too many new tags
%endif

; ---------------------------------------------------------------------------
; boot: allocate scratch (called from kernel_init)
; ---------------------------------------------------------------------------
mod_menu_boot_init:
    pushad
    ; MmAllocateContiguousMemoryEx(size, lowest, highest, align, protect)
    ; keep clear of Halo's fixed tag region (phys 0x3A6000-0x19A6000)
    push    4                             ; PAGE_READWRITE (cached)
    push    0x1000
    push    0x03FFFFFF
    push    0x01A00000
    push    UI_SCRATCH_SIZE
    FR_KCALL call, ptr_MmAllocateContiguous, fr_contig_alloc
    mov     [g_ui_scratch], eax
    popad
    ret

; ---------------------------------------------------------------------------
; map load hook  (CALL at 0x58DD4 -> here). map_load is stdcall(1 arg).
; ---------------------------------------------------------------------------
ui_map_load_hook:
    HOOK_ENTER ui_map_load_hook
    pop     dword [ui_map_load_ret]
    inc     dword [OCC_pbc_mapgen]        ; governor recorded index streams belong to the old tag data (before + after)
%ifdef HANGG
    inc     dword [OCC_hg_hold]           ; map_load runs without Presents (watchdog: long limit)
%endif
    call    MAP_LOAD_FUNC                 ; consumes the caller's arg
%ifdef HANGG
    dec     dword [OCC_hg_hold]
%endif
    inc     dword [OCC_pbc_mapgen]
    mov     dword [st_font_map], 0        ; Re-resolve the font each map load. The tag-array pointer is
                                          ; shared by every SP map; a cached datum can reference a NULL
                                          ; glyph table and fault at stock text renderer 0x4FB9D.
    pushad
    pushfd
    call    mod_ui_inject
    FR_LOAD 1
    call    res_request_for_map               ; SP/MP resolution per map
%ifdef PLAYTEST
    mov     eax, 1                            ; (may open the file: map loads only)
    call    pt_last_state                     ; D:\bugs\last_state.txt (hangs)
%endif
    popfd
    popad
    HOOK_EXIT ui_map_load_hook
    jmp     [ui_map_load_ret]
ui_map_load_ret: dd 0

; ---------------------------------------------------------------------------
; helpers
; ---------------------------------------------------------------------------
; salloc: ECX=size -> EAX=ptr (zeroed, 4-aligned). CF=1 on overflow.
salloc:
    push    edi
    mov     eax, [g_ui_bump]
    lea     edi, [eax + ecx + 3]
    and     edi, ~3
    mov     edx, [g_ui_scratch]
    add     edx, UI_SCRATCH_SIZE
    cmp     edi, edx
    ja      .oom
    mov     [g_ui_bump], edi
    push    eax
    push    ecx
    mov     edi, eax
    push    eax
    xor     eax, eax
    rep     stosb
    pop     eax
    pop     ecx
    pop     eax
    pop     edi
    clc
    ret
.oom:
    pop     edi
    stc
    ret

; clone: ESI=src, ECX=size -> EAX=copy
clone:
    push    esi
    push    edi
    push    ecx
    call    salloc
    pop     ecx
    jc      .f
    mov     edi, eax
    push    eax
    rep     movsb
    pop     eax
.f: pop     edi
    pop     esi
    ret

; streq: ESI, EDI zero-terminated -> ZF=1 if equal
streq:
    push    eax
    push    esi
    push    edi
.l: mov     al, [esi]
    cmp     al, [edi]
    jne     .ne
    inc     esi
    inc     edi
    test    al, al
    jnz     .l
.ne:pop     edi
    pop     esi
    pop     eax                           ; (pop doesn't touch ZF)
    ret

; wbytes: ESI=utf16 str -> EAX = byte size incl. terminator
wbytes:
    push    esi
    xor     eax, eax
.l: add     eax, 2
    cmp     word [esi + eax - 2], 0
    jne     .l
    pop     esi
    ret

; set_refl: EDI = reflexive ptr, EAX = count, EDX = array ptr
set_refl:
    mov     [edi], eax
    mov     [edi + 4], edx
    ret

; tagid: EAX = k -> EAX = TAG_ID(k)   (salt and index both step by 1)
tagid:
    push    edx
    mov     edx, eax
    shl     eax, 16
    add     eax, edx
    add     eax, TAG_ID(0)
    pop     edx
    ret

; build_ustr: ESI = array of utf16 ptrs, ECX = count, EBX = template string ref
;   -> EAX = ustr tag data {count, ptr, 0, refs[count]}, CF on oom
build_ustr:
    push    ebp
    push    esi
    push    edi
    push    ecx
    mov     ebp, ecx
    push    esi
    imul    ecx, ecx, 20
    add     ecx, 12
    call    salloc
    pop     esi
    jc      .done
    push    eax                           ; result
    mov     [eax], ebp
    lea     edi, [eax + 12]
    mov     [eax + 4], edi
.s: test    ebp, ebp
    jz      .ok
    push    esi
    mov     esi, ebx
    mov     ecx, 20
    rep     movsb                         ; copy template ref
    pop     esi
    lodsd                                 ; utf16 ptr
    mov     [edi - 20 + 12], eax
    push    esi
    mov     esi, eax
    call    wbytes
    pop     esi
    mov     [edi - 20], eax
    mov     dword [edi - 20 + 8], 0
    dec     ebp
    jmp     .s
.ok:pop     eax
    clc
.done:
    pop     ecx
    pop     edi
    pop     esi
    pop     ebp
    ret

; child_ref: ESI = template ref, EDI = dest (80B), EAX = tag id,
;   EDX = vertical offset or -1 to keep. Preserves all but flags.
child_ref:
    push    ecx
    push    esi
    push    edi
    mov     ecx, CHILD_SIZE
    rep     movsb
    pop     edi
    pop     esi
    pop     ecx
    mov     [edi + 0x0C], eax
    cmp     edx, -1
    je      .x
    mov     [edi + 0x36], dx
.x: ret

; ---------------------------------------------------------------------------
; mod_ui_inject - build everything (runs after every map load; acts on ui.map)
; ---------------------------------------------------------------------------
mod_ui_inject:
    mov     dword [g_ui_inject_status], 2
    cmp     dword [g_ui_scratch], 0
    je      .ret
    mov     ebx, [G_TAG_HEADER]
    test    ebx, ebx
    jz      .ret
    mov     dword [g_ui_inject_status], 3
    mov     eax, [ebx + 0x0C]
    cmp     eax, UI_TAG_COUNT + K_TOTAL
    jne     .fresh
    ; tag data still carries our edits (map not re-read) but the engine reset
    ; the tag array global -> just re-point it at our array
    mov     eax, [mod_newtags]
    test    eax, eax
    jz      .ret
    mov     [G_TAG_ARRAY], eax
    mov     dword [g_ui_inject_status], 6
    ret
.fresh:
    cmp     eax, UI_TAG_COUNT
    jne     .ret                              ; not ui.map (or unexpected build)
    mov     ebp, [G_TAG_ARRAY]
    ; verify templates + scenario name, collect data ptrs
    mov     dword [g_ui_inject_status], 4
    mov     esi, mod_tmpl_check
    xor     ecx, ecx
.vchk:
    mov     eax, [esi]
    cmp     eax, 0xFFFFFFFF
    je      .vok
    shl     eax, 5
    add     eax, ebp
    push    esi
    mov     edi, [esi + 4]
    mov     esi, [eax + 0x10]
    call    streq
    pop     esi
    jne     .ret
    mov     edx, [eax + 0x14]
    mov     [g_tmpl_data + ecx*4], edx
    inc     ecx
    add     esi, 8
    jmp     .vchk
.vok:
    ; ---- writes to tag memory follow: WP off
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    mov     eax, [g_ui_scratch]
    mov     [g_ui_bump], eax
    mov     dword [g_ui_inject_status], 5

    ; ---- new tag array
    mov     ecx, (UI_TAG_COUNT + K_TOTAL) * 32
    call    salloc
    jc      .fail
    mov     [mod_newtags], eax
    mov     edi, eax
    mov     esi, ebp
    mov     ecx, UI_TAG_COUNT * 32
    rep     movsb

    ; ---- ustr per value list
    xor     ecx, ecx
.ul:
    cmp     ecx, MOD_LIST_COUNT
    jae     .uld
    push    ecx
    mov     esi, [mod_lists + ecx*4]
    mov     ecx, [esi]
    add     esi, 4
    mov     ebx, [g_tmpl_data + 8*4]          ; profile_edit_options tag data
    mov     ebx, [ebx + 4]                    ; -> first string ref (template)
    call    build_ustr
    pop     ecx
    jc      .fail
    mov     [g_new_data + (K_LISTS*4) + ecx*4], eax
    mov     byte [g_new_isustr + K_LISTS + ecx], 1
    inc     ecx
    jmp     .ul
.uld:
    ; ---- spinner def per list (clone template spinner -> list ustr)
    xor     ebx, ebx
.sp:
    cmp     ebx, MOD_LIST_COUNT
    jae     .spd
    mov     esi, [g_tmpl_data + 5*4]
    mov     ecx, DEF_SIZE
    call    clone
    jc      .fail
    mov     edi, eax
    lea     eax, [ebx + K_LISTS]
    call    tagid
    mov     [edi + 0xEC + 0x0C], eax          ; ustr dep -> this list
    mov     word [edi + 0x12E], 0
    ; widen symmetrically around the template's centre (25): text stays
    ; centred between the arrows (hdr bitmap = left arrow, ftr = right arrow)
    mov     word [edi + 0x24 + 2], SPIN_L     ; left
    mov     word [edi + 0x24 + 6], SPIN_R     ; right
    mov     word [edi + 0x174 + 2], SPIN_L - 8
    mov     word [edi + 0x174 + 6], SPIN_L - 2
    mov     word [edi + 0x17C + 2], SPIN_R
    mov     word [edi + 0x17C + 6], SPIN_R + 6
    mov     [g_new_data + (K_SPINS*4) + ebx*4], edi
    inc     ebx
    jmp     .sp
.spd:
    ; ---- pages
    mov     dword [g_pg], 0
.page:
    mov     eax, [g_pg]
    cmp     eax, PAGE_COUNT
    jae     .pagesd
    imul    esi, eax, PG_SZ
    add     esi, mod_pages
    mov     [g_pgp], esi
    imul    eax, eax, PAGE_K
    add     eax, K_PAGES
    mov     [g_pk], eax                       ; first k of this page
    call    build_page
    jc      .fail
    inc     dword [g_pg]
    jmp     .page
.pagesd:

    ; ---- item (clone color item): string 5, bounds = save's, events -> screen
    mov     esi, [g_tmpl_data + 0*4]
    mov     ecx, DEF_SIZE
    call    clone
    jc      .fail
    mov     ebx, eax
    mov     [g_new_data + K_ITEM*4], eax
    mov     word [ebx + 0x12E], 5
    mov     esi, [g_tmpl_data + 7*4]          ; save item def (still original)
    mov     edx, [esi + 0x24]
    mov     [ebx + 0x24], edx
    mov     edx, [esi + 0x28]
    mov     [ebx + 0x28], edx
    mov     esi, [ebx + 0x54 + 4]
    mov     ecx, [ebx + 0x54]
    push    ecx
    imul    ecx, ecx, EVENT_SIZE
    call    clone
    pop     ecx
    jc      .fail
    mov     [ebx + 0x54 + 4], eax
.iev:
    test    ecx, ecx
    jz      .ievd
    mov     dword [eax + 8 + 0x0C], TAG_ID(K_PAGE(0) + PK_SCREEN)   ; -> root page screen
    add     eax, EVENT_SIZE
    dec     ecx
    jmp     .iev
.ievd:

    ; ---- append tag entries
    xor     ecx, ecx
.te:
    cmp     ecx, K_TOTAL
    jae     .ted
    mov     edi, ecx
    add     edi, UI_TAG_COUNT
    shl     edi, 5
    add     edi, [mod_newtags]
    mov     esi, TI_COLOR_ITEM                ; DeLa entry template
    cmp     byte [g_new_isustr + ecx], 0
    je      .te1
    mov     esi, TI_EDIT_OPTS                 ; ustr entry template
.te1:
    shl     esi, 5
    add     esi, ebp
    push    ecx
    mov     ecx, 32
    rep     movsb
    pop     ecx
    sub     edi, 32
    mov     eax, ecx
    call    tagid
    mov     [edi + 0x0C], eax
    mov     dword [edi + 0x10], n_newtag
    mov     eax, [g_new_data + ecx*4]
    mov     [edi + 0x14], eax
    inc     ecx
    jmp     .te
.ted:

    ; ---- patch existing ui.map tags --------------------------------------
    ; profile_edit_options: 6 strings [0..4, MOD OPTIONS]
    mov     ebx, [g_tmpl_data + 8*4]
    mov     esi, [ebx + 4]
    mov     ecx, 6 * 20
    call    salloc
    jc      .fail
    mov     edi, eax
    push    edi
    mov     ecx, 5 * 20
    rep     movsb                             ; refs 0..4
    lea     esi, [edi - 20]
    mov     ecx, 20
    rep     movsb                             ; ref 5 = copy of 4
    pop     edi
    mov     dword [edi + 100 + 12], s_item
    mov     dword [edi + 100], 24             ; 'MOD OPTIONS'+0 = 12 chars
    mov     dword [edi + 100 + 8], 0
    mov     dword [ebx], 6
    mov     [ebx + 4], edi

    ; profile_edit_descriptions: [0,1,2,3,MOD,4]
    mov     ebx, [g_tmpl_data + 9*4]
    mov     ecx, 6 * 20
    call    salloc
    jc      .fail
    mov     edi, eax
    mov     esi, [ebx + 4]
    push    edi
    mov     ecx, 4 * 20
    rep     movsb                             ; 0..3
    mov     ecx, 20
    rep     movsb                             ; 4 = copy of old 4 (patched below)
    sub     esi, 20
    mov     ecx, 20
    rep     movsb                             ; 5 = old 4 (save)
    pop     edi
    mov     dword [edi + 80 + 12], s_item_desc
    mov     esi, s_item_desc
    call    wbytes
    mov     [edi + 80], eax
    mov     dword [edi + 80 + 8], 0
    mov     dword [ebx], 6
    mov     [ebx + 4], edi

    ; profile_edit_select_list: children [0,1,2,3,MOD,save], gdi 15 -> 2
    mov     eax, TI_EDIT_LIST
    shl     eax, 5
    mov     eax, [ebp + eax + 0x0C]
    mov     [g_edit_list_tag], eax            ; gdi 2 dispatch (edit list vs mod menus)
    mov     ebx, [g_tmpl_data + 6*4]
    mov     ecx, 6 * CHILD_SIZE
    call    salloc
    jc      .fail
    mov     edi, eax
    mov     esi, [ebx + 0x3E0 + 4]
    push    edi
    mov     ecx, 4 * CHILD_SIZE
    rep     movsb
    push    esi
    sub     esi, CHILD_SIZE                   ; template = color ref
    mov     ecx, CHILD_SIZE
    rep     movsb
    pop     esi
    mov     ecx, CHILD_SIZE
    rep     movsb                             ; save ref
    pop     edi
    mov     dword [edi + 4*CHILD_SIZE + 0x0C], TAG_ID(K_ITEM)
    mov     dword [ebx + 0x3E0], 6
    mov     [ebx + 0x3E0 + 4], edi
    mov     eax, [ebx + 0x48 + 4]             ; gdi array
    cmp     dword [ebx + 0x48], 0
    je      .nogdi
    mov     word [eax], 2
.nogdi:
    ; save item: move down one row (33px)
    mov     ebx, [g_tmpl_data + 7*4]
    add     word [ebx + 0x24], 33
    add     word [ebx + 0x28], 33
    ; separator line (profile_edit_screen child 7 'blueline', v=220): down 33
    mov     ebx, [g_tmpl_data + 10*4]
    cmp     dword [ebx + 0x3E0], 8
    jb      .noline
    mov     eax, [ebx + 0x3E0 + 4]
    cmp     dword [eax + 7*CHILD_SIZE + 0x0C], BLUELINE_TAG_ID
    jne     .noline
    add     word [eax + 7*CHILD_SIZE + 0x36], 33
.noline:

    ; ---- go live: new tag array + count
    mov     eax, [mod_newtags]
    mov     [G_TAG_ARRAY], eax
    mov     ebx, [G_TAG_HEADER]
    mov     dword [ebx + 0x0C], UI_TAG_COUNT + K_TOTAL
    mov     dword [g_ui_inject_status], 1
    inc     dword [g_ui_inject_count]
.fail:
    pop     eax
    mov     cr0, eax                          ; IF restored by caller's popfd
.ret:
    ret

mod_newtags: dd 0

; ---------------------------------------------------------------------------
; build_page: [g_pgp] page record, [g_pk] first k, EBP = original tag array.
; Builds main ustr, help ustr + help box, labels, rows, header, menu, screen.
; CF on failure. (runs inside mod_ui_inject with WP off)
; ---------------------------------------------------------------------------
build_page:
    pushad
    mov     ebx, [g_pgp]
    ; menu tag id for dispatch
    mov     eax, [g_pk]
    add     eax, PK_MENU
    call    tagid
    mov     ecx, [g_pg]
    mov     [g_page_menu_tag + ecx*4], eax
    ; ---- main ustr [title, row labels...]
    mov     ecx, (1 + PAGE_MAXR) * 4
    call    salloc
    jc      .f
    mov     edi, eax
    mov     edx, [ebx + 0]
    mov     [edi], edx                        ; title
    xor     ecx, ecx
.lb:cmp     ecx, [ebx + 8]
    jae     .lbd
    mov     eax, [ebx + 12 + ecx*4]
    call    row_label                         ; EAX row -> EAX utf16 label
    mov     [edi + 4 + ecx*4], eax
    inc     ecx
    jmp     .lb
.lbd:
    mov     esi, edi
    mov     ecx, [ebx + 8]
    inc     ecx
    push    ebx
    mov     ebx, [g_tmpl_data + 8*4]
    mov     ebx, [ebx + 4]
    call    build_ustr
    pop     ebx
    jc      .f
    mov     ecx, [g_pk]
    mov     [g_new_data + (PK_USTR_MAIN*4) + ecx*4], eax
    mov     byte [g_new_isustr + PK_USTR_MAIN + ecx], 1
    ; ---- help strings: option rows -> per-value help, link rows -> 1 string
    mov     ecx, 64 * 4
    call    salloc
    jc      .f
    mov     edi, eax
    push    edi
    xor     ecx, ecx                          ; row
    xor     edx, edx                          ; strings so far
.hr:cmp     ecx, [ebx + 8]
    jae     .hrd
    mov     eax, [g_pg]
    imul    eax, eax, PAGE_MAXR
    add     eax, ecx
    mov     [g_help_base + eax*2], dx
    mov     eax, [ebx + 12 + ecx*4]
    test    eax, 0x8000
    jz      .hopt
    and     eax, 0xFF                         ; link: target page's link help
    imul    eax, eax, PG_SZ
    mov     eax, [mod_pages + eax + 4]
    stosd
    inc     edx
    jmp     .hn
.hopt:
    imul    eax, eax, OPT_SZ
    mov     esi, [mod_options + eax + 12]     ; help table
    mov     eax, [mod_options + eax + 4]
    mov     eax, [mod_lists + eax*4]
    push    ecx
    mov     ecx, [eax]                        ; list count
    add     edx, ecx
    rep     movsd
    pop     ecx
.hn:inc     ecx
    jmp     .hr
.hrd:
    pop     esi
    mov     ecx, edx
    push    ebx
    mov     ebx, [g_tmpl_data + 8*4]
    mov     ebx, [ebx + 4]
    call    build_ustr
    pop     ebx
    jc      .f
    mov     ecx, [g_pk]
    mov     [g_new_data + (PK_USTR_HELP*4) + ecx*4], eax
    mov     byte [g_new_isustr + PK_USTR_HELP + ecx], 1
    ; help text box: clone advanced_controls_help -> this page's help ustr
    mov     esi, [g_tmpl_data + 11*4]
    mov     ecx, DEF_SIZE
    call    clone
    jc      .f
    mov     edi, eax
    mov     eax, [g_pk]
    add     eax, PK_USTR_HELP
    call    tagid
    mov     [edi + 0xEC + 0x0C], eax
    mov     word [edi + 0x12E], 0
    mov     ecx, [g_pk]
    mov     [g_new_data + (PK_HELP_DEF*4) + ecx*4], edi
    ; ---- per row: label + row
    xor     ecx, ecx
.rw:cmp     ecx, [ebx + 8]
    jae     .rwd
    push    ecx
    ; label (clone label tmpl) -> main ustr, string idx row+1
    mov     esi, [g_tmpl_data + 4*4]
    push    ecx
    mov     ecx, DEF_SIZE
    call    clone
    pop     ecx
    jc      .rwf
    mov     edi, eax
    mov     eax, [g_pk]
    add     eax, PK_USTR_MAIN
    call    tagid
    mov     [edi + 0xEC + 0x0C], eax
    lea     edx, [ecx + 1]
    mov     [edi + 0x12E], dx
    mov     eax, [g_pk]
    add     eax, PK_LABELS
    add     eax, ecx
    mov     [g_new_data + eax*4], edi
    ; row (clone row tmpl)
    mov     esi, [g_tmpl_data + 3*4]
    push    ecx
    mov     ecx, DEF_SIZE
    call    clone
    pop     ecx
    jc      .rwf
    mov     edi, eax                          ; row def
    mov     eax, [g_pk]
    add     eax, PK_ROWS
    add     eax, ecx
    mov     [g_new_data + eax*4], edi
    mov     eax, [ebx + 12 + ecx*4]
    test    eax, 0x8000
    jnz     .link
    ; option row: children [label, spinner(list)]
    push    eax
    push    ecx
    mov     ecx, 2 * CHILD_SIZE
    call    salloc
    pop     ecx
    jc      .rwf2
    mov     [edi + 0x3E0], dword 2
    mov     [edi + 0x3E0 + 4], eax
    mov     edi, eax
    mov     esi, [g_tmpl_data + 3*4]
    mov     esi, [esi + 0x3E0 + 4]            ; template row children
    mov     eax, [g_pk]
    add     eax, PK_LABELS
    add     eax, ecx
    call    tagid
    mov     edx, -1
    call    child_ref                         ; [0] label
    pop     eax                               ; option index
    imul    eax, eax, OPT_SZ
    mov     eax, [mod_options + eax + 4]      ; list id
    add     eax, K_SPINS
    call    tagid
    add     esi, CHILD_SIZE
    add     edi, CHILD_SIZE
    call    child_ref                         ; [1] spinner
    jmp     .rwn
.link:
    ; link row: children [label]; events = color item's (A -> open screen)
    push    eax
    push    ecx
    mov     ecx, CHILD_SIZE
    call    salloc
    pop     ecx
    jc      .rwf2
    mov     [edi + 0x3E0], dword 1
    mov     [edi + 0x3E0 + 4], eax
    push    edi
    mov     edi, eax
    mov     esi, [g_tmpl_data + 3*4]
    mov     esi, [esi + 0x3E0 + 4]
    mov     eax, [g_pk]
    add     eax, PK_LABELS
    add     eax, ecx
    call    tagid
    mov     edx, -1
    call    child_ref
    pop     edi
    mov     esi, [g_tmpl_data + 0*4]          ; color item def: its events
    push    ecx
    mov     ecx, [esi + 0x54]
    mov     esi, [esi + 0x54 + 4]
    mov     [edi + 0x54], ecx
    push    ecx
    imul    ecx, ecx, EVENT_SIZE
    call    clone
    pop     ecx
    jc      .rwf3
    mov     [edi + 0x54 + 4], eax
    pop     ecx                               ; row index
    pop     edx                               ; link value  (stack: [row] from .rw)
    and     edx, 0xFF
    imul    edx, edx, PAGE_K
    add     edx, K_PAGES + PK_SCREEN
    xchg    eax, edx                          ; eax = target screen k, edx = events
    call    tagid
    mov     esi, [edi + 0x54]
.lev:test   esi, esi
    jz      .rwn
    mov     [edx + 8 + 0x0C], eax             ; widget tag dep -> target screen
    add     edx, EVENT_SIZE
    dec     esi
    jmp     .lev
.rwn:
    pop     ecx
    inc     ecx
    jmp     .rw
.rwf3:
    pop     ecx
.rwf2:
    pop     eax
.rwf:
    pop     ecx
    jmp     .f
.rwd:
    ; ---- header (label clone, string 0)
    mov     esi, [g_tmpl_data + 4*4]
    mov     ecx, DEF_SIZE
    call    clone
    jc      .f
    mov     edi, eax
    mov     eax, [g_pk]
    add     eax, PK_USTR_MAIN
    call    tagid
    mov     [edi + 0xEC + 0x0C], eax
    mov     word [edi + 0x12E], 0
    mov     dword [edi + 0x24], (40 << 16) | 22   ; top=22 left=40
    mov     dword [edi + 0x28], (500 << 16) | 46  ; bottom=46 right=500
    mov     ecx, [g_pk]
    mov     [g_new_data + (PK_HEADER*4) + ecx*4], edi
    ; ---- menu (clone adv menu): events fn69->3 fn71->4, gdi 17->2, rows
    mov     esi, [g_tmpl_data + 2*4]
    mov     ecx, DEF_SIZE
    call    clone
    jc      .f
    mov     edi, eax
    mov     ecx, [g_pk]
    mov     [g_new_data + (PK_MENU*4) + ecx*4], edi
    mov     eax, [g_pk]
    add     eax, PK_HELP_DEF
    call    tagid
    mov     [edi + 0x1A4 + 0x0C], eax         ; ext-desc widget -> this page's help box
    mov     esi, [edi + 0x54 + 4]
    mov     ecx, [edi + 0x54]
    push    ecx
    imul    ecx, ecx, EVENT_SIZE
    call    clone
    pop     ecx
    jc      .f
    mov     [edi + 0x54 + 4], eax
.ev:test    ecx, ecx
    jz      .evd
    cmp     word [eax + 6], 69
    jne     .ev1
    mov     word [eax + 6], 3
.ev1:
    cmp     word [eax + 6], 71
    jne     .ev2
    mov     word [eax + 6], 4
    ; root page has no accept: the engine dispatches buttons parent
    ; first (0xD0E00), so the menu's A/START save events ate A before the
    ; focused link row could open its page. Disable them (type -> unused);
    ; with no handler the menu (flags 9) passes A to the focused row.
    cmp     dword [g_pg], 0
    jne     .ev2
    mov     word [eax + 4], 0x7FFF
.ev2:
    add     eax, EVENT_SIZE
    dec     ecx
    jmp     .ev
.evd:
    mov     esi, [edi + 0x48 + 4]             ; gdi refl (36B entries, fn16 @0)
    mov     ecx, [edi + 0x48]
    test    ecx, ecx
    jz      .gd
    push    ecx
    imul    ecx, ecx, 36
    call    clone
    pop     ecx
    jc      .f
    mov     [edi + 0x48 + 4], eax
.g: cmp     word [eax], 17
    jne     .g1
    mov     word [eax], 2                     ; our help-line dispatcher
.g1:add     eax, 36
    dec     ecx
    jnz     .g
.gd:
    mov     ecx, [ebx + 8]
    imul    ecx, ecx, CHILD_SIZE
    call    salloc
    jc      .f
    mov     ecx, [ebx + 8]
    mov     [edi + 0x3E0], ecx
    mov     [edi + 0x3E0 + 4], eax
    mov     edx, edi                          ; keep menu def
    mov     edi, eax
    mov     esi, [g_tmpl_data + 2*4]
    mov     esi, [esi + 0x3E0 + 4]            ; template menu child 0
    xor     ecx, ecx
.mr:cmp     ecx, [ebx + 8]
    jae     .mrd
    mov     eax, [g_pk]
    add     eax, PK_ROWS
    add     eax, ecx
    call    tagid
    push    edx
    imul    edx, ecx, ROW_DY
    add     edx, ROW_Y0
    call    child_ref
    pop     edx
    add     edi, CHILD_SIZE
    inc     ecx
    jmp     .mr
.mrd:
    ; ---- screen (clone adv screen): children [menu, header, button key]
    mov     esi, [g_tmpl_data + 1*4]
    mov     ecx, DEF_SIZE
    call    clone
    jc      .f
    mov     edi, eax
    mov     ecx, [g_pk]
    mov     [g_new_data + (PK_SCREEN*4) + ecx*4], edi
    mov     esi, [edi + 0x3E0 + 4]
    mov     ecx, 3 * CHILD_SIZE
    call    clone
    jc      .f
    mov     [edi + 0x3E0 + 4], eax
    mov     edx, eax
    mov     eax, [g_pk]
    add     eax, PK_MENU
    call    tagid
    mov     [edx + 0x0C], eax
    mov     eax, [g_pk]
    add     eax, PK_HEADER
    call    tagid
    mov     [edx + CHILD_SIZE + 0x0C], eax
    popad
    clc
    ret
.f: popad
    stc
    ret

; row_label: EAX = row value -> EAX = utf16 label
row_label:
    test    eax, 0x8000
    jz      .o
    and     eax, 0xFF
    imul    eax, eax, PG_SZ
    mov     eax, [mod_pages + eax]            ; page title
    ret
.o: imul    eax, eax, OPT_SZ
    mov     eax, [mod_options + eax]
    ret

ALIGN 4
g_pg:   dd 0
g_pgp:  dd 0
g_pk:   dd 0

; page_of_menu: ECX = menu widget instance -> EAX = page record ptr or 0,
;   EDX = page index
page_of_menu:
    mov     eax, [ecx]                        ; instance +0 = definition tag id
    xor     edx, edx
.l: cmp     edx, PAGE_COUNT
    jae     .no
    cmp     eax, [g_page_menu_tag + edx*4]
    je      .y
    inc     edx
    jmp     .l
.y: imul    eax, edx, PG_SZ
    add     eax, mod_pages
    ret
.no:xor     eax, eax
    ret

; root_live_apply: EDX = focused row of the root page, EDI = its spinner
root_live_apply:
    pushad
    mov     eax, [mod_pages + 12 + edx*4]     ; page 0 rows
    test    eax, 0x8000
    jnz     .x
    imul    eax, eax, OPT_SZ
    mov     esi, [mod_options + eax + 8]      ; setting byte
    mov     edx, [mod_options + eax + 4]
    mov     edx, [mod_lists + edx*4]
    movzx   ecx, word [edi + 0x3C]
    cmp     ecx, [edx]
    jae     .x
    cmp     cl, [esi]
    je      .x
    mov     [esi], cl
    mov     dword [g_ini_dirty], 1
    call    res_request_for_map
.x: popad
    ret

; aa_menu_skip (spinner values are display positions, aa_p2i -> ini value for aa_ok, so the skip
; and the wrap walk the display order): EAX = page, EDX = row on the page, EDI = the row's spinner. If the row is one of the three
; ANTI-ALIASING rows and the spinner shows an AA type that res_compute would clamp in that row's resolution mode
; (aa_ok: 1080I = OFF and SEAM only, supersample only in the direct modes), move the value on to the next valid entry in the
; direction the player was turning (wraps; entry 0 OFF is always valid). Runs every frame the row is focused
; (gdi fn 2), so the native spinner never rests on an unusable entry. Preserves all registers but EAX / EDX.
AA_ROWS equ 3
aa_menu_skip:
    pushad
    imul    eax, eax, PG_SZ
    mov     eax, [mod_pages + eax + 12 + edx*4]
    test    eax, 0x8000
    jnz     .x
    sub     eax, O_MSAA_MENU
    jb      .x
    cmp     eax, AA_ROWS
    jae     .x
    mov     ebp, eax                          ; row 0 MENU / 1 SP / 2 MP
    mov     esi, [aa_row_res + ebp*4]
    movzx   ecx, byte [esi]                   ; that map type's RESOLUTION setting -> effective mode
    cmp     ecx, RES_MODE_COUNT
    jb      .r
    mov     ecx, RES_BOOT_MODE
.r: imul    ecx, ecx, RM_SIZE
    mov     ebx, [res_modes + ecx + 16]
    mov     esi, [aa_row_dyn + ebp*4]         ; DYNAMIC RESOLUTION on for this map type -> mode 6
    test    esi, esi
    jz      .nd
    cmp     byte [esi], 0
    je      .nd
    mov     ebx, DYN_MODE
.nd:movzx   ecx, word [edi + 0x3C]            ; value now
    cmp     ecx, MS_IDX_COUNT
    jae     .x
    movzx   edx, byte [aa_prev + ebp]         ; value last frame (0xFF = first focus since the page opened)
    cmp     edx, 0xFF
    jne     .turn
    movzx   eax, byte [aa_p2i + ecx]          ; first focus, nobody turned it yet: an invalid stored value goes to
    call    aa_ok                             ; res_compute's own clamp target, so what is shown, saved and played agree
    test    eax, eax
    jnz     .ok
    xor     ecx, ecx                          ; 1080-class: no AA (OFF, position 0)
    imul    eax, ebx, RM_SIZE
    cmp     dword [res_modes + eax + 4], 1080
    jae     .ok
    movzx   ecx, byte [aa_i2p + 1]            ; supersample in an IR mode: res_compute plays 2X multisample
    jmp     .ok
.turn:
    mov     esi, 1                            ; direction: +1 unless the player turned down
    cmp     ecx, edx
    je      .dir
    ja      .up
    test    ecx, ecx                          ; down - but 0 after the last entry is a wrap forward
    jnz     .dn
    cmp     edx, MS_IDX_COUNT - 1
    je      .dir
.dn:mov     esi, -1
    jmp     .dir
.up:test    edx, edx                          ; up - but last entry after 0 is a wrap backward
    jnz     .dir
    cmp     ecx, MS_IDX_COUNT - 1
    jne     .dir
    mov     esi, -1
.dir:
    mov     edx, MS_IDX_COUNT                 ; at most one lap (entry 0 is always valid)
.l: movzx   eax, byte [aa_p2i + ecx]          ; (ECX is the display position, aa_ok takes the ini value)
    call    aa_ok
    test    eax, eax
    jnz     .ok
    add     ecx, esi
    jns     .nw
    mov     ecx, MS_IDX_COUNT - 1
.nw:cmp     ecx, MS_IDX_COUNT
    jb      .nx
    xor     ecx, ecx
.nx:dec     edx
    jnz     .l
    xor     ecx, ecx
.ok:mov     [aa_prev + ebp], cl
    mov     [edi + 0x3C], cx
.x: popad
    ret
    FR_GUARD_BEGIN aa_row_res
aa_row_res: dd set_res_menu, set_res_sp, set_res_mp
    FR_GUARD_END aa_row_res
    FR_GUARD_BEGIN aa_row_dyn
aa_row_dyn: dd 0, set_dyn_sp, set_dyn_mp          ; (no dynamic resolution in the main menu)
    FR_GUARD_END aa_row_dyn
    FR_GUARD_BEGIN aa_prev
aa_prev:    db 0xFF, 0xFF, 0xFF, 0xFF                ; per row: value last seen, 0xFF = not focused yet (reset by mod_opts_init)
    FR_GUARD_END aa_prev

; row_spinner: ESI = row instance -> EDI = spinner instance or 0
row_spinner:
    mov     edi, [esi + 0x34]
.f: test    edi, edi
    jz      .x
    cmp     word [edi + 0x0E], 2
    je      .x
    mov     edi, [edi + 0x2C]
    jmp     .f
.x: ret

; ---------------------------------------------------------------------------
; event fn 3: init spinners from settings  (ECX = menu widget instance)
; ---------------------------------------------------------------------------
mod_opts_init:
    mov     dword [aa_prev], 0xFFFFFFFF       ; AA rows: first focus applies res_compute's clamp, not a direction
    push    ebx
    push    esi
    push    edi
    push    ebp
    call    page_of_menu
    test    eax, eax
    jz      .done
    mov     ebp, eax
    mov     esi, [ecx + 0x34]                 ; first row
    xor     ebx, ebx
.row:
    test    esi, esi
    jz      .done
    cmp     ebx, [ebp + 8]
    jae     .done
    mov     eax, [ebp + 12 + ebx*4]
    test    eax, 0x8000
    jnz     .next
    call    row_spinner
    test    edi, edi
    jz      .next
    imul    eax, eax, OPT_SZ
    cmp     dword [mod_options + eax + 4], AA_LIST_ID
    mov     eax, [mod_options + eax + 8]
    movzx   eax, byte [eax]
    jne     .ni
    cmp     eax, MS_IDX_COUNT                 ; AA rows show the display position of the ini value
    jae     .ni                               ; (out of range: left as is, aa_menu_skip / save clamp it)
    movzx   eax, byte [aa_i2p + eax]
.ni:mov     [edi + 0x3C], ax
.next:
    mov     esi, [esi + 0x2C]
    inc     ebx
    jmp     .row
.done:
    pop     ebp
    pop     edi
    pop     esi
    pop     ebx
    mov     al, 1
    ret     4

; event fn 4: save this page's spinner values (A = accept + back)
mod_opts_save:
    push    ebx
    push    esi
    push    edi
    push    ebp
    call    page_of_menu
    test    eax, eax
    jz      .done
    mov     ebp, eax
    mov     esi, [ecx + 0x34]
    xor     ebx, ebx
.row:
    test    esi, esi
    jz      .apply
    cmp     ebx, [ebp + 8]
    jae     .apply
    mov     eax, [ebp + 12 + ebx*4]
    test    eax, 0x8000
    jnz     .next
    call    row_spinner
    test    edi, edi
    jz      .next
    imul    eax, eax, OPT_SZ
    mov     edx, [mod_options + eax + 4]      ; list id
    mov     edx, [mod_lists + edx*4]
    movzx   ecx, word [edi + 0x3C]
    cmp     ecx, [edx]                        ; clamp to list count
    jb      .ok
    xor     ecx, ecx
.ok:
    cmp     dword [mod_options + eax + 4], AA_LIST_ID
    jne     .ns
    movzx   ecx, byte [aa_p2i + ecx]          ; AA rows: display position -> ini value
.ns:
    mov     eax, [mod_options + eax + 8]
    mov     [eax], cl
.next:
    mov     esi, [esi + 0x2C]
    inc     ebx
    jmp     .row
.apply:
    FR_LOAD 1
    call    res_request_for_map               ; apply resolution now
    mov     dword [g_ini_dirty], 1            ; save D:\halo_hd.ini
    call    shot_opt_saved                    ; CUSTOM screenshot keys -> capture
.done:
    pop     ebp
    pop     edi
    pop     esi
    pop     ebx
    mov     al, 1
    ret     4

; ---------------------------------------------------------------------------
; gdi fn 2 dispatcher : profile edit list -> description remap,
; mod pages -> help line = help_base[page][focused row] + spinner value
; ---------------------------------------------------------------------------
gdi2_dispatch:
    mov     eax, [ecx]
    cmp     eax, [g_edit_list_tag]
    je      mod_edit_list_update
mod_help_update:
    push    ebx
    push    esi
    push    edi
    call    page_of_menu
    test    eax, eax
    jz      .x
    mov     ebx, edx                          ; page index
    mov     esi, [ecx + 0x34]
    mov     edi, [ecx + 0x38]                 ; focused row
    xor     edx, edx
.l: test    esi, esi
    jz      .x
    cmp     esi, edi
    je      .f
    mov     esi, [esi + 0x2C]
    inc     edx
    cmp     edx, PAGE_MAXR
    jb      .l
    jmp     .x
.f: push    ebx                               ; page
    push    edx                               ; row
    imul    ebx, ebx, PAGE_MAXR
    add     ebx, edx
    movzx   ebx, word [g_help_base + ebx*2]
    call    row_spinner
    pop     edx
    pop     eax                               ; page
    test    edi, edi
    jz      .s
    test    eax, eax                          ; root page: apply spinner changes live
    jnz     .nolive
    call    root_live_apply
.nolive:
    call    aa_menu_skip                      ; AA rows skip entries the mode can't use
    movzx   eax, word [edi + 0x3C]
    add     ebx, eax
.s: mov     eax, [ecx + 0x48]                 ; ext-desc instance = help text box
    test    eax, eax
    jz      .x
    mov     [eax + 0x40], bx                  ; string index
.x: pop     edi
    pop     esi
    pop     ebx
    ret

; ---------------------------------------------------------------------------
; gdi fn 2: profile edit list update (replaces fn 15 = 0xC7280 on that list)
;   desc text idx = focused index ; pic idx = edit_pic_map[focused]
; ---------------------------------------------------------------------------
mod_edit_list_update:
    mov     eax, [ecx + 0x34]
    xor     edx, edx
    test    eax, eax
    jz      .set
    push    esi
    mov     esi, [ecx + 0x38]
.l: cmp     eax, esi
    je      .found
    mov     eax, [eax + 0x2C]
    inc     edx
    test    eax, eax
    jnz     .l
.found:
    pop     esi
.set:
    cmp     edx, 5
    jbe     .ok
    mov     edx, 5
.ok:
    mov     eax, [ecx + 0x48]
    test    eax, eax
    jz      .x
    mov     eax, [eax + 0x34]                 ; desc text
    test    eax, eax
    jz      .x
    mov     [eax + 0x40], dx
    mov     ecx, [eax + 0x2C]                 ; desc pic
    test    ecx, ecx
    jz      .x
    mov     dx, [edit_pic_map + edx*2]
    mov     [ecx + 0x50], dx
.x: ret


; ############################################################################
