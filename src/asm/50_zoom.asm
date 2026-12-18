; Scope-mask zoom: the row scaling is C now (zoom_scale_c in src/gpu_res.c,
; no-sse/no-mmx so the float math stays on the x87 like the asm it replaces
; and no xmm is touched). C owns g_zoom_mask and g_ana_ik (equ aliases below).
g_zoom_mask equ OCC_g_zoom_mask
g_ana_ik    equ OCC_g_ana_ik

zoom_vsc_hook:
    pushad
    mov     ecx, [esp + 32 + 8]           ; rows pointer (2nd arg to SetVertexShaderConstant)
    call    OCC_zoom_scale_c
    popad
    mov     dword [g_zoom_mask], 0        ; next pass re-binds
    jmp     0x183F90

zoom_mask_bind1:
    mov     byte [g_zoom_mask + 0], 1
    jmp     0x080250
zoom_mask_bind2:
    mov     byte [g_zoom_mask + 0], 1
    jmp     0x181950
zoom_mask_bind3:
    mov     byte [g_zoom_mask + 1], 1
    jmp     0x181950
zoom_mask_bind4:
    mov     byte [g_zoom_mask + 2], 1
    jmp     0x181950

ALIGN 4
g_ana_k:     dd 1.0
g_ana_1mik:  dd 0.0
g_sun_hx:    dd 32.0
g_flare_s:   dd 1.0, 1.0

ALIGN 4
; the hybrid (g_hy_va .. g_vp_buf, the upscale's working values) is C: gpu_hybrid.c (#408, #409), aliases in 35_hybrid_480w.asm

; ---------------------------------------------------------------------------
