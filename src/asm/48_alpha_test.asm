; A2 ALPHA TEST for blended draws (exact): a fragment whose alpha
; is 0 changes nothing when the draw blends SRC_ALPHA * src + (1-SRC_ALPHA or
; ONE) * dst with ADD and writes neither depth nor stencil. Alpha test
; GREATER 0 then discards it before the framebuffer read + write (8 B per
; sample). Applied at D3D's lazy state flush 0x187330 of every draw
; (DrawVertices/DrawIndexedVertices via 0x1873A8, Begin via 0x1846D2), using
; D3D's render-state cache (0x18F380 + D3DRS*4); Halo's own alpha-test state is
; restored on the next draw that does not qualify. D3D's AA-copy setup
; (0x184E3B: Present downsample + our resolves) only restores, never forces.
; ---------------------------------------------------------------------------
POPT_AT     equ 0x08
%define RS_ALPHAFUNC   0x18F468
%define RS_ABLEND      0x18F46C
%define RS_ATEST       0x18F470
%define RS_AREF        0x18F474
%define RS_SRCBLEND    0x18F478
%define RS_DSTBLEND    0x18F47C
%define RS_ZWRITE      0x18F480
%define RS_BLENDOP     0x18F4A8
%define RS_STENCIL     0x18F570
%define D3D_RS_SIMPLE  0x1820A0               ; ECX = 0x40000|method, EDX = value
at_flush:
    HOOK_ENTER at_flush
    call    0x187330
    pushad
    test    byte [g_popts_eff], POPT_AT
    jz      at_restore.r
    cmp     dword [RS_ABLEND], 0
    je      at_restore.r
    cmp     dword [RS_SRCBLEND], 0x302        ; GL SRC_ALPHA
    jne     at_restore.r
    mov     eax, [RS_DSTBLEND]
    cmp     eax, 0x303                        ; ONE_MINUS_SRC_ALPHA
    je      .d
    cmp     eax, 1                            ; ONE (alpha-weighted additive)
    jne     at_restore.r
.d: cmp     dword [RS_BLENDOP], 0x8006        ; FUNC_ADD
    jne     at_restore.r
    cmp     dword [RS_ZWRITE], 0
    jne     at_restore.r
    cmp     dword [RS_STENCIL], 0
    jne     at_restore.r
    cmp     dword [RS_ATEST], 0               ; Halo already alpha tests: leave it
    jne     at_restore.r
    mov     ecx, 0x40300                      ; ALPHA_TEST_ENABLE 1
    mov     edx, 1
    call    D3D_RS_SIMPLE
    mov     ecx, 0x4033C                      ; ALPHA_FUNC GREATER
    mov     edx, 0x204
    call    D3D_RS_SIMPLE
    mov     ecx, 0x40340                      ; ALPHA_REF 0
    xor     edx, edx
    call    D3D_RS_SIMPLE
    mov     byte [g_at_forced], 1
    popad
    HOOK_EXIT at_flush
    ret
at_restore:
    HOOK_ENTER at_restore
    call    0x187330
    pushad
.r: cmp     byte [g_at_forced], 0             ; put Halo's state back
    je      .x
    mov     byte [g_at_forced], 0
    mov     ecx, 0x40300
    mov     edx, [RS_ATEST]
    call    D3D_RS_SIMPLE
    mov     ecx, 0x4033C
    mov     edx, [RS_ALPHAFUNC]
    call    D3D_RS_SIMPLE
    mov     ecx, 0x40340
    mov     edx, [RS_AREF]
    call    D3D_RS_SIMPLE
.x: popad
    HOOK_EXIT_CURRENT
    ret
ALIGN 4
g_at_forced:  db 0
ALIGN 4

