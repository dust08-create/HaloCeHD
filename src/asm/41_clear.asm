; Colour clear of the main target (#592, D-arch-157/167): the decision is C (gpu_own.c gown_clr_hook / gown_clrfix).
; 0x7E9AB 'mov eax,0xF3' (clear flags for targets 0/1) -> CALL clr_hook: EAX = 0xF3 (stock) or 0x03 (Z + stencil; the
; colour clear is owed to clr_fix). Glue only: target 0 (DI), inside render_window's window begin (g_wb_flag from gm_wb).
; ---------------------------------------------------------------------------
clr_hook:
    HOOK_ENTER clr_hook
    mov     eax, 0xF3
    test    di, di
    jnz     .r
    inc     dword [g_clr_n]
    cmp     byte [g_wb_flag], 0
    je      .r
    mov     byte [g_wb_flag], 0
    push    ecx
    push    edx
    push    dword [esp + 0x48]                ; the clear colour (caller's [esp+0x3C]; 2 saves + the argument)
    call    OCC_gown_clr_hook                 ; integer only: no XMM save
    add     esp, 4
    pop     edx
    pop     ecx
    cmp     eax, 0x03
    jne     .r
    inc     dword [g_clr_skip]
.r:
    HOOK_EXIT clr_hook
    ret

; clr_fix (from gm_sky after the occluder pass, before the sky): issues the colour clear clr_hook
; dropped (gown_clrfix, C: the culler's open tiles, or the full clear with no buffer this window).
clr_fix:
    cmp     dword [OCC_gown_clr_pend], 0
    je      .x
    pushad
    call    occ_xsave
    call    OCC_gown_clrfix
    call    occ_xrest
    popad
.x: ret


; (the BACK+L3 / BACK+R3 A/B slots 3 / 4 are retired in every flavour: only BACK+RIGHT / BACK+LEFT remain)
; PERF OPTS : ADAPTIVE QUALITY master (menu / ini adaptive_quality; no BACK+UP live toggle) x ini mask
; perf_disable; also applies the menu's OCCLUSION CULLING and runs the remaining BACK combos (A/B slots, stats tier)
popts_hotkey:
    pushad
    call    stats_tier                        ; (menu / ini changes too)
    mov     al, [set_popts]                   ; menu / ini setting changed
    cmp     al, [g_popts_last]
    je      .ps
    mov     [g_popts_last], al
    mov     [g_popts_on], al
    call    popts_update
.ps:call    OCC_occ_on_tick                   ; D-arch-156: g_occ_on (menu 0 / GEAA 2 / OCCLUSION CULLING setting; occ_cull.c, no SSE)

    cmp     dword [g_cap_state], 0            ; not while recording a screenshot combo
    jne     .x
    xor     ecx, ecx
.p: call    pad_held_mask                 ; ECX pad -> EAX held, EDX fresh
                                          ; (the BACK+UP live ADAPTIVE QUALITY toggle is retired - the menu
                                          ;  option is the only switch; BACK+UP is free in every flavour)
.nl:mov     ebx, eax                          ; BACK+RIGHT / BACK+LEFT = live A/B slots
    and     ebx, 0x2800                       ; (ab_slots: whatever feature is under test; the
    cmp     ebx, 0x2800                       ; -86 culling debug cycle is gone: culling
    jne     .nL                               ; follows the menu only)
    test    edx, 0x2800
    jz      .nL
    mov     ebx, [ab_slots]
    jmp     .ab
.nL:mov     ebx, eax
    and     ebx, 0x2400
    cmp     ebx, 0x2400
    jne     .nb
    test    edx, 0x2400
    jz      .nb
    mov     ebx, [ab_slots + 8]
.ab:test    ebx, ebx
    jz      .x
    xor     byte [ebx], 1
    mov     dword [g_ini_dirty], 1            ; (menu settings: the toggle is saved too)
    jmp     .x
.nb:mov     ebx, eax                          ; BACK+DOWN cycles marker sets
    and     ebx, 0x2200
    cmp     ebx, 0x2200
    jne     .nc
    test    edx, 0x2200
    jz      .nc
    call    occ_xsave                         ; BACK+DOWN cycles the live stats level OFF .. the menu's top level (pf_ov.c; not saved)
    call    OCC_pf_ov_cycle
    call    occ_xrest
    call    stats_tier
    jmp     .x
.nc:
%ifdef TELEM
    and     eax, 0x6000                       ; BACK+L3: active-camo toggle at the next Present (#51, src/dev/camo.c cm_frame)
    cmp     eax, 0x6000
    jne     .n2
    test    edx, 0x4000
    jz      .n2
    mov     dword [OCC_cm_req], 1
    jmp     .x
%endif
.n2:inc     ecx
    cmp     ecx, 4
    jb      .p
.x: popad
    ret
; ---------------------------------------------------------------------------
