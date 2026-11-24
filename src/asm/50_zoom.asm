zoom_vsc_hook:
    HOOK_ENTER zoom_vsc_hook
    ; mask rows scaled by kx = ana_ik * (DYN ? physW/W : 1) and
    ; ky = (DYN ? physH/H : 1) about the bounds centre -> the scope mask keeps
    ; its 720p output size whatever the dynamic internal resolution.
    pushad
    sub     esp, 16                       ; [esp] xc  +4 kx  +8 ky  +12 yc
    mov     esi, [esp + 16 + 32 + 8]
    fld     dword [g_ana_ik]
    fld1
    cmp     dword [g_res_cur], DYN_MODE
    jne     .nd
    fstp    st0
    fild    dword [g_res_physW]
    fidiv   dword [g_res_W]
    fmulp   st1, st0                      ; kx
    fild    dword [g_res_physH]
    fidiv   dword [g_res_H]               ; ky
.nd:fstp    dword [esp + 8]
    fstp    dword [esp + 4]
    cmp     dword [esp + 4], 0x3F800000
    jne     .go
    cmp     dword [esp + 8], 0x3F800000
    je      .q
.go:movsx   eax, word [0x2FC6F6]          ; bounds x0
    movsx   ecx, word [0x2FC6FA]          ; bounds x1
    add     eax, ecx
    mov     [esp], eax
    fild    dword [esp]
    fmul    dword [k_0_5]
    fstp    dword [esp]                   ; xc
    movsx   eax, word [0x2FC6F4]          ; bounds y0
    movsx   ecx, word [0x2FC6F8]          ; bounds y1
    add     eax, ecx
    mov     [esp + 12], eax
    fild    dword [esp + 12]
    fmul    dword [k_0_5]
    fstp    dword [esp + 12]              ; yc
    xor     ecx, ecx                      ; rows 0,2,4; screen copies (c0 = 1) are skipped
.r: mov     eax, ecx                      ; row 2s only if stage s holds a MASK
    shr     eax, 5                        ; bitmap bound this pass (0x6C6C6/0x6C6F2
    cmp     byte [g_zoom_mask + eax], 0   ; stage 0, 0x6C5A6 stage 1, 0x6C61A stage 2);
    je      .n                            ; RTs sampled through the row are left alone
    cmp     dword [esi + ecx], 0x3F800000 ; c0 = 1.0: the screen copy -> leave it
    je      .v
    ; u: c3 += c0*xc*(1-kx); c0 *= kx
    fld1
    fsub    dword [esp + 4]
    fmul    dword [esi + ecx]
    fmul    dword [esp]
    fadd    dword [esi + ecx + 12]
    fstp    dword [esi + ecx + 12]
    fld     dword [esi + ecx]
    fmul    dword [esp + 4]
    fstp    dword [esi + ecx]
.v: cmp     dword [esi + ecx + 20], 0x3F800000
    je      .n
    ; v: c3 += c1*yc*(1-ky); c1 *= ky
    fld1
    fsub    dword [esp + 8]
    fmul    dword [esi + ecx + 20]
    fmul    dword [esp + 12]
    fadd    dword [esi + ecx + 28]
    fstp    dword [esi + ecx + 28]
    fld     dword [esi + ecx + 20]
    fmul    dword [esp + 8]
    fstp    dword [esi + ecx + 20]
.n: add     ecx, 32
    cmp     ecx, 96
    jb      .r
.q: add     esp, 16
    popad
    mov     dword [g_zoom_mask], 0        ; next pass re-binds
    HOOK_EXIT zoom_vsc_hook
    jmp     0x183F90

zoom_mask_bind1:
    HOOK_ENTER zoom_mask_bind1
    mov     byte [g_zoom_mask + 0], 1
    HOOK_EXIT zoom_mask_bind1
    jmp     0x080250
zoom_mask_bind2:
    HOOK_ENTER zoom_mask_bind2
    mov     byte [g_zoom_mask + 0], 1
    HOOK_EXIT zoom_mask_bind2
    jmp     0x181950
zoom_mask_bind3:
    HOOK_ENTER zoom_mask_bind3
    mov     byte [g_zoom_mask + 1], 1
    HOOK_EXIT zoom_mask_bind3
    jmp     0x181950
zoom_mask_bind4:
    HOOK_ENTER zoom_mask_bind4
    mov     byte [g_zoom_mask + 2], 1
    HOOK_EXIT zoom_mask_bind4
    jmp     0x181950
ALIGN 4
    FR_GUARD_BEGIN g_zoom_mask
g_zoom_mask: db 0, 0, 0, 0
    FR_GUARD_END g_zoom_mask

ALIGN 4
g_ana_k:     dd 1.0
g_ana_ik:    dd 1.0
g_ana_1mik:  dd 0.0
g_sun_hx:    dd 32.0
    FR_GUARD_BEGIN g_flare_s
g_flare_s:   dd 1.0, 1.0
    FR_GUARD_END g_flare_s

ALIGN 4
g_hy_va:     dd 0
g_hy_pitch:  dd 0
g_hy_active: dd 0
g_hy_count:  dd 0
    FR_GUARD_BEGIN g_hy_surf
g_hy_surf:   times 6 dd 0
    FR_GUARD_END g_hy_surf
    FR_GUARD_BEGIN g_hy_save
g_hy_save:   times 6 dd 0
    FR_GUARD_END g_hy_save
g_hy_fx:     dd 1
g_hy_fy:     dd 1
g_hy_tsx:    dd 0
g_hy_tsy:    dd 0
g_hy_psx:    dd 1.0
g_hy_psy:    dd 1.0
g_hy_tmp:    dd 0
    FR_GUARD_BEGIN g_hy_scaled
g_hy_scaled: times 6 dd 0             ; bounds (2 dw) + window/safe rects (4 dw) in UI state
    FR_GUARD_END g_hy_scaled
g_hy_xn:     dd 1
g_hy_xd:     dd 1
g_hy_yn:     dd 1
g_hy_yd:     dd 1
    FR_GUARD_BEGIN g_hy_rect
g_hy_rect:   dd 0, 0, 854, 480
    FR_GUARD_END g_hy_rect
g_hy_ran:    dd 0                     ; set when a hybrid frame ran (stats)
g_hy_last:   dd 0
g_vp_on:     dd 0                     ; Halo viewports: x,w * g_vp_num / g_vp_den
g_vp_num:    dd 640
g_vp_den:    dd 854
    FR_GUARD_BEGIN g_vp_buf
g_vp_buf:    times 6 dd 0
    FR_GUARD_END g_vp_buf

; ---------------------------------------------------------------------------
