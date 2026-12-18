; A2 ALPHA TEST for blended draws (exact): a fragment whose alpha
; is 0 changes nothing when the draw blends SRC_ALPHA * src + (1-SRC_ALPHA or
; ONE) * dst with ADD and writes neither depth nor stencil. Alpha test
; GREATER 0 then discards it before the framebuffer read + write (8 B per
; sample). Applied at D3D's lazy state flush 0x187330 of every draw
; (DrawVertices/DrawIndexedVertices via 0x1873A8, Begin via 0x1846D2), using
; D3D's render-state cache (0x18F380 + D3DRS*4); Halo's own alpha-test state is
; restored on the next draw that does not qualify. D3D's AA-copy setup
; (0x184E3B: Present downsample + our resolves) only restores, never forces.
; The decision logic is C now (at_hook_c in src/gpu_res.c,
; no-sse/no-mmx so no xmm is touched); these are only the hook trampolines:
; flush first, preserve every general register, call C.
; ---------------------------------------------------------------------------
g_at_forced equ OCC_g_at_forced

at_flush:
    call    0x187330
    pushad
    xor     ecx, ecx
    jmp     at_restore.c
at_restore:
    call    0x187330
    pushad
    mov     ecx, 1
.c: call    OCC_at_hook_c
    popad
    ret


