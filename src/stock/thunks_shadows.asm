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
    pushfd                                    ; (EFLAGS kept: the compare below runs after the save)
    cmp     byte [OCC_shb_walk], 2            ; task 215: the S3 CAST walk runs no receivers (src/shd_batch.c shb_cast_walk: blur
    jne     .stk                              ; into the slot, 0x1F96F8 = 1); the receivers come in its RECV walk
    pushad
    cld
    mov     eax, OCC_shb_cast_walk
    call    shd_ccall
    popad
    popfd
    HOOK_EXIT shd_t_walk
    ret     8
.stk:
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
    cmp     byte [OCC_shb_walk], 3            ; task 215: S3 RECV walk: the map in the atlas slot is already blurred
    je      .skip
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
%ifdef TELEM
    cmp     byte [OCC_shb_walk], 3            ; task 215: receiver draws per batched shadow (shb_st NORCV / RDN)
    jne     .nrc
    mov     eax, OCC_shb_rdraw
    call    shd_ccall
.nrc:
%endif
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

; ---- task 215: arena S3 shadow batch (src/shd_batch.c; design in its header). Stock path = one compare per site. ----------------
; CALL 0x5B710 @0x5D512 (render_window's shadow walk; EAX = the shadow context, no stack args, plain ret)
shb_t_walk:
    cmp     byte [OCC_shb_on], 0
    je      0x05B710
    HOOK_ENTER shb_t_walk
    pushfd
    pushad
    cld
    push    eax
    mov     eax, OCC_shb_frame_walk
    call    shd_ccall
    pop     eax
    popad
    popfd
    HOOK_EXIT shb_t_walk
    ret

; the culler's shd_pre (45_occ_glue.asm) -> here instead of 0x6A910 (stdcall(object, &colour, radius, &ctx->r), EAX = ctx + 0xC,
; AL = result). Not in a batch walk: straight into 0x6A910. C answer: 0 = return 0 (nothing drawn), 1 = tail into 0x6A910 (CAST),
; 2 = call 0x6A910, then 0x1F96F8 = 1 (RECV: the window stays bound).
shb_t_setup:
    cmp     byte [OCC_shb_walk], 0
    je      0x06A910
    HOOK_ENTER shb_t_setup
    pushad
    cld
    push    dword [esp + 48]                  ; &ctx->r   (pushad 32 + return 4: args at +36 .. +48)
    push    dword [esp + 48]                  ; radius
    push    dword [esp + 48]                  ; &colour
    push    dword [esp + 48]                  ; object
    mov     eax, OCC_shb_setup
    call    shd_ccall
    lea     esp, [esp + 16]
    mov     [esp + 24], eax                   ; -> ECX (0x6A910 reads no ECX: it is set at 0x6A93A before any use)
    popad
    test    ecx, ecx
    jz      .zero
    cmp     ecx, 1
    jne     .recv
    HOOK_EXIT shb_t_setup
    jmp     0x06A910
.recv:
    push    dword [esp + 16]                  ; the 4 args again (EAX = ctx + 0xC kept by popad)
    push    dword [esp + 16]
    push    dword [esp + 16]
    push    dword [esp + 16]
    call    0x06A910
    mov     byte [0x1F96F8], 1
    HOOK_EXIT shb_t_setup
    ret     0x10
.zero:
    xor     eax, eax
    HOOK_EXIT shb_t_setup
    ret     0x10

; CALL 0x7E8A0 @0x6AAD2 (the caster's RT 2 bind, DI 2, AL 0, stdcall(level, colour 0, clear 1)) and @0x6A886 (the blur's RT 3 bind,
; DI 3, no clear): 220c: CAST first bind clears planned blocks once, each caster sets its map viewport; blur bind and RECV binds do nothing.
shb_t_cbind:
    cmp     byte [OCC_shb_walk], 2
    jb      0x07E8A0
    HOOK_ENTER shb_t_cbind
    pushfd
    pushad
    cld
    mov     eax, OCC_shb_cbind
    call    shd_ccall
    popad
    popfd
    HOOK_EXIT shb_t_cbind
    ret     0xC
shb_t_bbind:
    cmp     byte [OCC_shb_walk], 2
    jb      0x07E8A0
    ; 220c: CAST blur writes the same map as its caster: viewport already selected; no bind or state write.
    ret     0xC

; CALL 0x5B190 @0x5B60C (the caster draw of the walked object; ECX = ctx, EDX = 0, 1 stack arg, ret 4): skipped in the RECV walk
shb_t_cdraw:
    cmp     byte [OCC_shb_walk], 3
    jne     0x05B190
    ret     4

; CALL 0x5B4A0 @0x5B72C (render_object_shadows' loop: [EDI] = the handle it just stored at 0x5B72A, EDI = ctx; 0x5B4A0 takes no EAX /
; ECX / EDX input (AL = [edi + 8] at 0x5B4A0, ESI = [edi] at 0x5B4A8) and the loop reads only ESI / EDI after the call, so EAX / EDX /
; flags are free here). Review t215 F2: in the S3 CAST / RECV walks only the round's next planned handle (shb_nexth) reaches 0x5B4A0;
; every other object costs this compare. Probe walk / stock path: straight on (one compare).
shb_t_obj:
    cmp     byte [OCC_shb_walk], 2
    jb      0x05B4A0
    mov     eax, [edi]
    cmp     eax, [OCC_shb_nexth]
    je      .hit
%ifdef TELEM
    inc     dword [OCC_shb_nskip]
%endif
    ret
.hit:
    HOOK_ENTER shb_t_obj
    pushad
    cld
    mov     eax, OCC_shb_obj_hit
    call    shd_ccall
    mov     [esp + 28], eax                   ; -> EAX
    popad
    test    eax, eax
    jz      .skip
    HOOK_EXIT shb_t_obj
    jmp     0x05B4A0
.skip:
    HOOK_EXIT shb_t_obj
    ret
