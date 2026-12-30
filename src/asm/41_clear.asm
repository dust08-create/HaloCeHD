; Colour clear & hotkey trampolines (#592, D-arch-157/167).
; Active logic lives in C (src/clear_hotkey.c: clr_hook_c / ab_hotkey_pad).
; ---------------------------------------------------------------------------
g_wb_flag    equ OCC_g_wb_flag
g_clr_n      equ OCC_g_clr_n
g_clr_skip   equ OCC_g_clr_skip
g_clr_last_n equ OCC_g_clr_last_n
g_clr_last_s equ OCC_g_clr_last_s
clr_hook:
    mov     eax, 0xF3
    test    di, di
    jnz     .r
    push    ecx
    push    edx
    push    dword [esp + 0x48]                ; caller's [esp+0x3C] (2 saves + arg)
    call    OCC_clr_hook_c                    ; integer only: no XMM save
    add     esp, 4
    pop     edx
    pop     ecx
.r: ret

; Pure trampoline (NO_OP_TRAMPOLINE candidate for #1072):
clr_fix:
    cmp     dword [OCC_gown_clr_pend], 0
    je      .x
    pushad
    call    occ_xsave
    call    OCC_gown_clrfix
    call    occ_xrest
    popad
.x: ret

ab_hotkey:
    pushad
    call    OCC_pf_stats_tier
    call    OCC_occ_on_tick
%ifdef PLAYTEST
%ifndef SHB_DEV
    call    OCC_ab_osd_tick                   ; #1382: tick playtest/dev A/B OSD badge timer
%endif
%endif
    cmp     dword [g_cap_state], 0
    jne     .x
    xor     ecx, ecx
.p: call    pad_held_mask                     ; ECX pad -> EAX held, EDX fresh
    push    ecx
    push    ab_slots
    push    edx
    push    eax
    call    OCC_ab_hotkey_pad                 ; integer only: returns 0/1/2
    add     esp, 12
    pop     ecx
    cmp     eax, 2
    je      .ov
    test    eax, eax
    jnz     .x
    inc     ecx
    cmp     ecx, 4
    jb      .p
    jmp     .x
.ov:call    occ_xsave
    call    OCC_pf_ov_cycle
    call    occ_xrest
    call    OCC_pf_stats_tier
.x: popad
    ret
; ---------------------------------------------------------------------------
