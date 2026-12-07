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
;   * Event handler slots 3/4 ("unused") = mod_opts_init / mod_opts_save.
;     Game-data-input slot 2 ("unused") = mod_edit_list_update (replaces fn 15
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
; rows: +0 label, +4 list id, +8 setting byte pointer, +12 help table, +16 ini key; mod_pages 36 B rows), the ini keys, the help / label strings,
; the template names, the settings bytes (set_*) and g_ip_en. C owns the data; this file keeps `equ` aliases for what its code and the other
; parts read, and the literal counts below, which ui_opts.c mirrors with _Static_asserts. TO ADD AN OPTION: see ui_opts.c.
; ---------------------------------------------------------------------------
%define MOD_LIST_COUNT 11                 ; ui_opts.c UI_LIST_COUNT
%define PAGE_COUNT     5                  ; UI_PAGE_COUNT
%define MOD_OPT_COUNT  24                 ; UI_OPT_COUNT
%define OPT_SZ         20
%define PAGE_MAXR      6
%define PG_SZ          (12 + 4 * PAGE_MAXR)
%define AA_LIST_ID     2                  ; mod_lists index of list_msaa
%define O_MSAA_MENU    3                  ; first AA row of mod_options
mod_lists       equ OCC_mod_lists
mod_options     equ OCC_mod_options
mod_pages       equ OCC_mod_pages
aa_p2i          equ OCC_aa_p2i             ; spinner position -> ini value
aa_i2p          equ OCC_aa_i2p             ; ini value -> spinner position
edit_pic_map    equ OCC_edit_pic_map       ; description pic remap for the 6-item profile edit list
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

; the injection state lives in src/ui_inject.c (#412); the code below reads these through aliases
g_ui_scratch     equ OCC_g_ui_scratch
g_ui_bump        equ OCC_g_ui_bump
g_page_menu_tag  equ OCC_g_page_menu_tag
g_help_base      equ OCC_g_help_base
g_edit_list_tag  equ OCC_g_edit_list_tag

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
