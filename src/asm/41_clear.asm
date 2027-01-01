; Hotkey trampoline (clear skipping excised #1507; active logic in src/clear_hotkey.c: ab_hotkey_pad).
; ---------------------------------------------------------------------------
g_wb_flag    equ OCC_g_wb_flag
g_clr_n      equ OCC_g_clr_n
g_clr_skip   equ OCC_g_clr_skip
g_clr_last_n equ OCC_g_clr_last_n
g_clr_last_s equ OCC_g_clr_last_s

ab_hotkey:
    pushad
    call    OCC_pf_stats_tier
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
