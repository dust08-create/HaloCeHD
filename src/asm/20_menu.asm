; PART 2  MOD OPTIONS MENU
; Settings > (profile) > MOD OPTIONS. All option/page/list tables and
; the settings bytes (set_*) every other part reads.
; ############################################################################

; ============================================================================
; MOD OPTIONS MENU   - Settings > (profile) > MOD OPTIONS
; ============================================================================
; Native Halo UI. After ui.map loads we inject new tags at runtime (src/ui_inject.c):
;   * profile_edit_select_list gets a 6th item "MOD OPTIONS" (SAVE CHANGES moves
;     down one row). Item opens our mod_options_screen.
;   * mod_options_screen/menu/rows/labels/spinners are CLONES of the Advanced
;     Controls definitions (same fonts/colors/behaviour), re-pointed to our data.
;   * Our new definitions get new tag-index entries: the 983-entry tag array is
;     copied to scratch memory, our entries appended, [g_tag_array] re-pointed.
;   * Event handler slots 3/4 ("unused") = ui_opts_init (src/ui_menu.c, direct) / mod_opts_save.
;     Game-data-input slot 2 ("unused") = gdi2_dispatch -> ui_gdi2 (replaces fn 15
;     on the profile edit list so the description pic index can be remapped).
; TO ADD AN OPTION: src/ui_opts.c (a UI_LIST if the value set is new, one UI_OPT row, a settings byte; raise the counts in both files).
; Rows are 30px apart; ~11 rows fit.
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

; THE TAG INJECTION (ui_inject, ui_boot, the page builder, the injection state) is src/ui_inject.c (#412, slice U2 of #55); the hook below calls it.

; ---------------------------------------------------------------------------
; OPTION DATA now lives in src/ui_opts.c (#411, slice U1 of #55; the ui module): the value lists, the option / page registry (mod_options 20 B
; rows: +0 label, +4 list id, +8 setting byte pointer, +12 help table, +16 ini key; mod_pages 36 B rows, read only by C now), the ini keys, the help / label strings,
; the template names, the settings bytes (set_*) and g_ip_en. C owns the data; this file keeps `equ` aliases for what its code and the other
; parts read, and the literal counts below, which ui_opts.c mirrors with _Static_asserts. TO ADD AN OPTION: see ui_opts.c.
; ---------------------------------------------------------------------------
%define MOD_OPT_COUNT  24                 ; ui_opts.c UI_OPT_COUNT
%define OPT_SZ         20
%define AA_LIST_ID     2                  ; mod_lists index of list_msaa
mod_lists       equ OCC_mod_lists
mod_options     equ OCC_mod_options
g_ip_en         equ OCC_g_ip_en

set_res_menu     equ OCC_set_res_menu
set_res_sp       equ OCC_set_res_sp
set_res_mp       equ OCC_set_res_mp
set_msaa_menu    equ OCC_set_msaa_menu
set_msaa_sp      equ OCC_set_msaa_sp
set_msaa_mp      equ OCC_set_msaa_mp
set_filter       equ OCC_set_filter
st_lv           equ OCC_pf_ov_lv            ; the live stats level (pf_ov.c; set_stats is the top level, C only)
set_shot         equ OCC_set_shot
set_vsync_menu   equ OCC_set_vsync_menu
set_vsync_sp     equ OCC_set_vsync_sp
set_vsync_mp     equ OCC_set_vsync_mp
set_fps_menu     equ OCC_set_fps_menu
set_dyn_sp       equ OCC_set_dyn_sp
set_dyn_mp       equ OCC_set_dyn_mp
set_dyn_max      equ OCC_set_dyn_max
set_dyn_min      equ OCC_set_dyn_min
set_fps_sp       equ OCC_set_fps_sp
set_fps_mp       equ OCC_set_fps_mp
set_texf_menu    equ OCC_set_texf_menu
set_texf_sp      equ OCC_set_texf_sp
set_texf_mp      equ OCC_set_texf_mp
set_texfilt      equ OCC_set_texfilt
set_pstats       equ OCC_set_pstats
set_popts        equ OCC_set_popts
set_occ          equ OCC_set_occ
set_fps          equ OCC_set_fps
set_vsync        equ OCC_set_vsync

; the injection state lives in src/ui_inject.c (#412); the telemetry (62_telem.asm) reads these two through aliases
g_ui_scratch     equ OCC_g_ui_scratch
g_ui_bump        equ OCC_g_ui_bump

; ---------------------------------------------------------------------------
; boot: allocate scratch (called from kernel_init) -> ui_boot (src/ui_inject.c)
; ---------------------------------------------------------------------------
mod_menu_boot_init:
    pushad
    call    OCC_ui_boot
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
    call    OCC_ui_inject                     ; the tag injection (src/ui_inject.c)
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
; the menu events are src/ui_menu.c (#413, slice U3 of #55). Event fn 3 (mod_opts_init) is the engine's EVT table entry itself: OCC_ui_opts_init
; (a GC_FAST function, ret 4, patch table 11). The two stubs below keep what stays asm: the save's three asm calls and the gdi fn's arguments.
; ---------------------------------------------------------------------------

; event fn 4: save this page's spinner values (A = accept + back). ECX = menu widget instance.
; ui_opts_save (fastcall, ECX) copies the spinners into the settings and returns 1 when the page was found.
mod_opts_save:
    call    OCC_ui_opts_save
    test    eax, eax
    jz      .done
    FR_LOAD 1
    call    res_request_for_map               ; apply resolution now
    mov     dword [g_ini_dirty], 1            ; save D:\halo_hd.ini
    call    shot_opt_saved                    ; CUSTOM screenshot keys -> capture
.done:
    mov     al, 1
    ret     4

; gdi fn 2 dispatcher (ECX = widget instance): profile edit list -> description remap, mod pages -> help line = help_base[page][focused row]
; + spinner value, with the AA skip. res_modes and ms_ss (30_res_modes.asm) are the AA skip's data; ui_gdi2 is stdcall (pops the 12 B).
gdi2_dispatch:
    push    ms_ss
    push    res_modes
    push    ecx
    call    OCC_ui_gdi2
    ret

; ############################################################################
