; TEXTURE FILTER (ANTI-ALIASING page): CALL 0x1862B0 @0x187366 (D3D's
; deferred texture-state flush: per stage address/filter/aniso -> NV097
; TEXTURE_CONTROL0/FILTER). The decision is C (gpu_rs.c tfl_flush /
; tfl_settex); this file is the hook glue only: Halo's registers (pushad) and
; the stdcall shape of 0x1862B0 / SetTexture's displaced entry. tf_aniso (the
; 2X / 4X values) stays the asm table; the C side gets its value as argument.
; The C entries are integer only (general-regs-only): no XMM save; they take
; EAX / EDX (regparm(2)).
; ---------------------------------------------------------------------------
; Replaces the CALL 0x1862B0 (texture stage state flush) at 0x187366.
tex_filter_hook:
    cmp     byte [set_texfilt], 0
    je      0x1862B0
    pushad
    movzx   eax, byte [set_texfilt]     ; 1 = ANISO 2X, 2 = ANISO 4X
    dec     eax
    and     eax, 1
    mov     eax, [tf_aniso + eax*4]     ; EAX = aniso (regparm)
    call    OCC_tfl_flush               ; force the filters in D3D's copy (Halo's values saved)
    popad
    push    dword [esp + 4]
    call    0x1862B0
    pushad                              ; (EAX of the flush survives)
    xor     eax, eax
    call    OCC_tfl_flush               ; 0: Halo's values back
    popad
    ret     4

; SetTexture entry (JMP @0x181950): with an override active, tfl_settex marks
; the filter flush dirty (0x10) only when this stage's eligibility changes.
settex_hook:
    cmp     byte [set_texfilt], 0
    je      .o
    pushad
    mov     eax, [esp + 32 + 8]         ; EAX = texture (SetTexture arg 2)
    mov     edx, [esp + 32 + 4]         ; EDX = stage (SetTexture arg 1)
    call    OCC_tfl_settex
    popad
.o: push    ecx                         ; displaced: push ecx; push ebx;
    push    ebx                         ;            mov ebx, [esp+0xC]
    mov     ebx, [esp + 0x0C]
    jmp     0x181956
ALIGN 4

; ---------------------------------------------------------------------------
