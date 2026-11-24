; L0 stock/ calling-convention thunks for features/shadows (B2; asm only in stock/). One thunk per
; patch-table row owned by 'shadows' (11_patch_table.asm, D-arch-3). Each keeps every integer register and DF = 0 for the C
; call; shd_ccall keeps xmm0-7 in its OWN stack frame (no shared save buffer: the walk thunk's C calls run while the stock walk
; is between them). The C entries are cdecl (src/features/shadows.h). No mutable data here.

; shd_ccall: EAX = a cdecl C function, up to 4 dword args pushed by the caller ([esp + 4] ..). EAX = its result; ECX / EDX
; clobbered (the thunks hold them in their pushad frame); xmm0-7 kept (SSE1 movups; the Pentium III has no SSE2).
shd_ccall:
    lea     esp, [esp - 128]
    movups  [esp], xmm0
    movups  [esp + 16], xmm1
    movups  [esp + 32], xmm2
    movups  [esp + 48], xmm3
    movups  [esp + 64], xmm4
    movups  [esp + 80], xmm5
    movups  [esp + 96], xmm6
    movups  [esp + 112], xmm7
    push    dword [esp + 128 + 16]            ; the 4 arg slots, in order
    push    dword [esp + 128 + 16]
    push    dword [esp + 128 + 16]
    push    dword [esp + 128 + 16]
    call    eax
    lea     esp, [esp + 16]
    movups  xmm0, [esp]
    movups  xmm1, [esp + 16]
    movups  xmm2, [esp + 32]
    movups  xmm3, [esp + 48]
    movups  xmm4, [esp + 64]
    movups  xmm5, [esp + 80]
    movups  xmm6, [esp + 96]
    movups  xmm7, [esp + 112]
    lea     esp, [esp + 128]
    ret

; CALL 0x54430 @0x5B151 (collect + draw the receivers of one shadow; ECX, EDX + 2 stack args, ret 8; EBX = shadow + 0x34)
shd_t_walk:
    HOOK_ENTER shd_t_walk
    pushfd
    pushad
    cld
    lea     eax, [ebx - 0x34]
    push    eax
    mov     eax, OCC_shd_walk_begin
    call    shd_ccall
    pop     eax
    popad
    popfd
    push    dword [esp + 8]                   ; the 2 stack args
    push    dword [esp + 8]
    call    0x054430
    pushfd
    pushad
    cld
    mov     eax, OCC_shd_walk_end
    call    shd_ccall
    popad
    popfd
    HOOK_EXIT shd_t_walk
    ret     8

; CALL 0x6A630 @0x6AB70 (the shadow blur RT 2 -> RT 3; nothing after it reads its registers or flags)
shd_t_blur:
    HOOK_ENTER shd_t_blur
    pushad
    cld
    mov     eax, OCC_shd_blur_wanted
    call    shd_ccall
    test    eax, eax
    popad                                     ; (flags kept)
    jz      .skip
    call    0x06A630
.skip:
    HOOK_EXIT shd_t_blur
    ret

; MOV ECX, 3 @0x6AB78 -> CALL here: ECX = the texture index for 0x7E790 (3 = RT 3 blurred, 2 = RT 2)
shd_t_texsel:
    HOOK_ENTER shd_t_texsel
    pushad
    cld
    mov     eax, OCC_shd_tex_index
    call    shd_ccall
    mov     [esp + 24], eax                   ; pushad's ECX slot
    popad
    HOOK_EXIT shd_t_texsel
    ret

; CALL 0x7A3D0 @0x6B04B (receiver draw: EAX = triangles, stdcall(list id, first, vb descriptor), ret 0xC). Chain declared in the
; patch table: shadows -> the culler's o3_sub -> 0x7A3D0 .
shd_t_rdraw:
    HOOK_ENTER shd_t_rdraw
    pushad
    cld
    push    dword [esp + 44]                  ; desc   (pushad base: +28 EAX, +32 return, +36 list, +40 first, +44 desc)
    push    dword [esp + 44]                  ; first
    push    dword [esp + 44]                  ; list
    push    dword [esp + 40]                  ; triangles (EAX)
    mov     eax, OCC_shd_rdraw
    call    shd_ccall
    lea     esp, [esp + 16]
    test    eax, eax
    popad                                     ; (flags kept)
    jz      .skip
    HOOK_EXIT shd_t_rdraw
    jmp     o3_sub
.skip:
    HOOK_EXIT shd_t_rdraw
    ret     0xC                               ; no triangle reaches the volume: no pixel would change
