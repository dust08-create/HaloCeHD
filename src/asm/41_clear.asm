; A3: drop the redundant COLOUR clear of the main target at window
; begin (sky + BSP cover the frame). 0x7E9AB 'mov eax,0xF3' (clear flags for
; targets 0/1) -> CALL clr_hook: EAX = 0xF3 (stock) or 0x03 (Z + stencil).
; Only for target 0 (DI), only the clear issued inside render_window's
; window begin (g_wb_flag from gm_wb), only when render_window then draws the
; 3D scene ([0x2E3198] == 0), not on the UI map (main menu), only with
; PERF OPTS on + bit 0.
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
    test    byte [g_popts_eff], POPT_CLR
    jz      .r
    cmp     dword [0x2E3198], 0
    jne     .r
    ; (kept the colour clear on A4 sky-skipped frames; hw with
    ;  the CLR FORCE test toggle: no visible difference on fast swings into the sky ->
    ;  skips it there too)
    cmp     word [MAP_TYPE_ADDR], 2           ; never on the UI map (main menu
    je      .r                                ; 3D scene doesn't cover the screen)
    push    ecx                               ; never in cinematics (a10 space
    mov     ecx, [0x2F9138]                   ; intro: sky doesn't cover). cinematic globals:
    test    ecx, ecx                          ; +0 letterbox fraction, +8 show letterbox,
    jz      .nc                               ; +9 cinematic in progress
    cmp     byte [ecx + 8], 0
    jne     .cin
    cmp     byte [ecx + 9], 0
    jne     .cin
    test    dword [ecx], 0x7FFFFFFF
    jnz     .cin
.nc:pop     ecx
    mov     eax, [esp + 0x40]                 ; the clear colour (caller's [esp+0x3C])
    mov     [g_clr_color], eax
    mov     byte [g_clr_pend], 1              ; colour cleared later where nothing opaque is (clr_fix)
    mov     eax, 0x03
    inc     dword [g_clr_skip]
.r:
    HOOK_EXIT clr_hook
    ret


.cin:
    pop     ecx
    HOOK_EXIT clr_hook
    ret

; clr_fix (from gm_sky after the occluder pass, before the sky): the colour clear
; A3 dropped is issued for the screen bands where the CPU buffer has NO opaque occluder (q 0,
; dilated, as the sky tiles): fixes every spot where the sky + BSP did not cover the frame
; (alpha-tested holes, sky-less areas, gaps). No buffer this window -> the full colour clear.
clr_fix:
    cmp     byte [g_clr_pend], 0
    je      .x
    mov     byte [g_clr_pend], 0
    pushad                                    ; the band rects (occ_sky_rects), clamped to colour AND zeta, and the
    call    occ_xsave                         ; Clear as one gpu_own.c region (gown_clrfix)
    push    dword [g_clr_color]
    call    OCC_gown_clrfix
    add     esp, 4
    add     [g_clr_fixn], eax
    call    occ_xrest
    popad
.x: ret
ALIGN 4
g_clr_color:  dd 0
g_clr_fixn:   dd 0
g_clr_pend:   db 0
ALIGN 4

g_seam_occ:   db 0                     ; popts_hotkey forced the culler on for SEAM
ALIGN 4

; (the BACK+L3 / BACK+R3 A/B slots 3 / 4 are retired in every flavour: only BACK+RIGHT / BACK+LEFT remain)
; PERF OPTS : ADAPTIVE QUALITY master (menu / ini adaptive_quality; no BACK+UP live toggle) x ini mask
; perf_disable; also applies the menu's OCCLUSION CULLING and runs the remaining BACK combos (A/B slots, stats tier)
POPT_CLR    equ 0x01                          ; A3 colour clear
popts_hotkey:
    pushad
    call    stats_tier                        ; (menu / ini changes too)
    mov     al, [set_popts]                   ; menu / ini setting changed
    cmp     al, [g_popts_last]
    je      .ps
    mov     [g_popts_last], al
    mov     [g_popts_on], al
    call    popts_update
.ps:mov     al, [set_occ]                     ; menu / ini OCCLUSION CULLING changed
    cmp     al, [g_occ_last]
    je      .po
    mov     [g_occ_last], al
    neg     al
    sbb     al, al
    and     al, 2
    mov     [g_occ_on], al
.po:
    cmp     byte [OCC_g_seam_menu], 0         ; (the menu's SEAM, not the per-frame g_seam_on): SEAM takes Halo's rows and grows its edge set from the culler's walk
    je      .pn                               ; (occ_frame / occ_cb): the culler is ON while SEAM is selected, whatever the
    mov     byte [g_occ_on], 2                ; menu says (owner rule, as FRINGE); every tick, so a menu change cannot undo it
    mov     byte [g_seam_occ], 1
    jmp     .pq
.pn:cmp     byte [g_seam_occ], 0                ; SEAM left: the menu's OCCLUSION CULLING back (as the set_occ apply above)
    je      .pq
    mov     byte [g_seam_occ], 0
    mov     al, [set_occ]
    neg     al
    sbb     al, al
    and     al, 2
    mov     [g_occ_on], al
.pq:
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
    movzx   eax, byte [set_stats]             ; BACK+DOWN cycles the stats
    inc     eax                               ; overlay OFF / FPS / LIGHT / FULL (saved)
    cmp     eax, 4
    jb      .ns
    xor     eax, eax
.ns:mov     [set_stats], al
    mov     dword [g_ini_dirty], 1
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
