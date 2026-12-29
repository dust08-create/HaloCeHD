; Colour clear & PERF OPTS hotkey trampolines (#592, D-arch-157/167).
; Active logic lives in C (src/clear_hotkey.c: clr_hook_c / popts_hotkey_pad).
; ---------------------------------------------------------------------------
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

popts_hotkey:
    pushad
    cld
    push    ab_slots
    call    OCC_popts_hotkey_c
    add     esp, 4
    popad
    ret
; ---------------------------------------------------------------------------
