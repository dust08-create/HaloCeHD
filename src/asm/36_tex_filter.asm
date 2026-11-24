; TEXTURE FILTER (ANTI-ALIASING page): CALL 0x1862B0 @0x187366 (D3D's
; deferred texture-state flush: per stage address/filter/aniso -> NV097
; TEXTURE_CONTROL0/FILTER). Deferred array 0x18F180 + stage*0x80 (Halo's XDK
; order: MAGFILTER 13, MINFILTER 14, MIPFILTER 15, MAXANISOTROPY 18). For
; stages with a bilinear swizzled 2D texture: TRILINEAR = mip point -> linear;
; ANISO 2X/4X (hardware max 4) = min/mag anisotropic + trilinear. The values
; are swapped in only for the flush and restored after (Halo's view intact).
; ---------------------------------------------------------------------------
%define TSS_DEF   0x18F180
; Replaces the CALL 0x1862B0 (texture stage state flush) at 0x187366. With
; TEXTURE FILTER on, temporarily force min/mag/mip filter (+anisotropy) in
; D3D's per-stage state copy, flush, then restore Halo's values.
tex_filter_hook:
    HOOK_ENTER tex_filter_hook
    cmp     byte [set_texfilt], 0
    HOOK_TAILCC e, 0x1862B0, tex_filter_hook
    pushad
.ov:
    xor     ecx, ecx
.sv:mov     esi, ecx
    shl     esi, 7
    add     esi, TSS_DEF
    mov     edi, ecx
    shl     edi, 4
    add     edi, g_tf_save
    mov     eax, [esi + 13*4]
    mov     [edi + 0], eax
    mov     eax, [esi + 14*4]
    mov     [edi + 4], eax
    mov     eax, [esi + 15*4]
    mov     [edi + 8], eax
    mov     eax, [esi + 18*4]
    mov     [edi + 12], eax
    mov     eax, [D3D_DEV + 0xBA0 + ecx*4]
    call    tf_eligible
    mov     [g_tf_elig + ecx], al
    test    al, al
    jz      .nx
    cmp     dword [esi + 14*4], 2         ; bilinear min or mag
    je      .ok
    cmp     dword [esi + 13*4], 2
    jne     .nx
.ok:cmp     dword [esi + 15*4], 1         ; mip POINT -> LINEAR (trilinear)
    jne     .an
    mov     dword [esi + 15*4], 2
.an:movzx   eax, byte [set_texfilt]     ; 1 = ANISO 2X, 2 = ANISO 4X
    mov     dword [esi + 13*4], 3         ; D3DTEXF_ANISOTROPIC
    mov     dword [esi + 14*4], 3
    dec     eax
    and     eax, 1
    mov     eax, [tf_aniso + eax*4]
    mov     [esi + 18*4], eax
.nx:inc     ecx
    cmp     ecx, 4
    jb      .sv
    popad
    push    dword [esp + 4]
    call    0x1862B0
    pushad
    xor     ecx, ecx
.rs:mov     esi, ecx
    shl     esi, 7
    add     esi, TSS_DEF
    mov     edi, ecx
    shl     edi, 4
    add     edi, g_tf_save
    mov     eax, [edi + 0]
    mov     [esi + 13*4], eax
    mov     eax, [edi + 4]
    mov     [esi + 14*4], eax
    mov     eax, [edi + 8]
    mov     [esi + 15*4], eax
    mov     eax, [edi + 12]
    mov     [esi + 18*4], eax
    inc     ecx
    cmp     ecx, 4
    jb      .rs
    popad
    HOOK_EXIT tex_filter_hook
    ret     4

; EAX = texture -> AL = 1 if a swizzled 2D non-cube texture
tf_eligible:
    test    eax, eax
    jz      .n
    cmp     dword [eax + 0x10], 0
    jne     .n
    mov     eax, [eax + 0x0C]             ; NV097 texture format
    test    eax, 4                        ; cube map
    jnz     .n
    shr     eax, 4
    and     eax, 0xF
    cmp     eax, 2                        ; dimensionality 2
    jne     .n
    mov     eax, 1
    ret
.n: xor     eax, eax
    ret

; SetTexture entry (JMP @0x181950): with an override active, re-run the filter
; flush (dirty 0x10) only when this stage's eligibility changes.
settex_hook:
    HOOK_ENTER settex_hook
    cmp     byte [set_texfilt], 0
    je      .o
    push    eax
    push    ecx
    mov     eax, [esp + 12 + 4]           ; texture (arg 2)
    call    tf_eligible
    mov     ecx, [esp + 8 + 4]            ; stage (arg 1)
    and     ecx, 3
    cmp     al, [g_tf_elig + ecx]
    je      .s
    or      dword [D3D_DEV + 8], 0x10
.s: pop     ecx
    pop     eax
.o: push    ecx                           ; displaced: push ecx; push ebx;
    push    ebx                           ;            mov ebx, [esp+0xC]
    mov     ebx, [esp + 0x0C]
    HOOK_EXIT settex_hook
    jmp     0x181956
ALIGN 4

; ---------------------------------------------------------------------------
