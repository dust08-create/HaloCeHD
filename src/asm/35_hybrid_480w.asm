; 480P WIDE HYBRID  - "Riddick style": the 3D view renders at 854x480
; (top-left of the 1280x720 back buffer, as before); right before the HUD
; (hud_draw_hook @0xD6E33) that region is upscaled in place to 1280x720 and
; Halo's 2D state is switched to the 720P values, so HUD, menus and text are
; drawn natively at 720p. Present then copies 1:1 (g_ir=0 in the 720P state).
;   pass 1: bb (854x480 region) -> temp texture   (D3D aacopy, 1:1)
;   pass 2: temp -> bb 1280x720 (quad texcoords x logical/physical)
; 2D state switched: g_screen_bounds 0x2FC6F4/F8, the render window rects
; 0x2FEBBC (window) / 0x2FEBC4 (safe), mod hook variables (res_compute(3)).
; Restored after Present (hybrid_end) -> res_compute(2). Single window only.
; MSAA : pass 1 = filtered AA downsample (quad sx,sy = AA factors),
; pass 2 positions / AA factor (multisample = logical units), tex / AA factor. Menu: RESOLUTION > 480P WIDE UI (720P / 854x480).
; ---------------------------------------------------------------------------
%define HY_MODE     2                     ; 480P WIDE

; 480P WIDE / DYN without MSAA: allocate the pass-1 render target (the 3D
; view at internal resolution) from the fb pool. With MSAA the resolve
; surface is reused instead.
hybrid_alloc:
    pushad
    cmp     dword [g_ir], 0
    je      .x
    cmp     dword [g_resolve_va], 0       ; MSAA -> pass 1 goes into the resolve
    jne     .x                            ; surface (no extra 1.6MB, no extra copy)
    cmp     dword [D3D_DEV + 0x2168 + 4], 0
    je      .x
    mov     dword [g_hy_inv_u], 0x3F800000    ; 1.0: texel coords (linear temp)
    mov     dword [g_hy_inv_v], 0x3F800000
    mov     byte [g_hy_swz_on], 0
    cmp     byte [g_hy_swz], 0
    je      .lin
    call    hy_alloc_swz
    test    eax, eax
    jnz     .x
.lin:
    ; governor pitch = the front surface's (a valid NV2A tile pitch: 0x1400 at 720p) instead of W*4 -> the temp
    ; can be a TILED region (SetTile 2 below). Hardware: the stretch from the linear temp cost 5.1 ms, pass 1
    ; 2.3 ms at 832x468 (Present's 1:1 copy from the tiled back buffer: ~0.5 ms).
    mov     eax, [D3D_DEV + 0x2168 + 0x10]
    shr     eax, 24
    inc     eax
    shl     eax, 6
    mov     [g_hy_pitch], eax
    imul    eax, [g_res_H]
    add     eax, 0x3FFF
    and     eax, ~0x3FFF
    mov     [g_hy_size], eax
    push    0x404
    push    0x4000
    push    0x07FFAFFF
    push    0
    push    eax
    call    fb_pool_alloc
    test    eax, eax
    jz      .x
    mov     [g_hy_va], eax
    mov     esi, D3D_DEV + 0x2168         ; template: 1x front surface
    mov     edi, g_hy_surf
    mov     ecx, 6
    rep     movsd
    and     eax, 0x0FFFFFFF
    mov     [g_hy_surf + 4], eax
    mov     dword [g_hy_surf + 8], 0
    mov     dword [g_hy_surf + 0x14], 0
    mov     eax, [g_hy_surf]
    and     eax, 0xFFFF0000
    or      eax, 0x100
    mov     [g_hy_surf], eax
    mov     eax, [g_hy_pitch]             ; Size
    shr     eax, 6
    dec     eax
    shl     eax, 24
    mov     ecx, [g_res_H]
    dec     ecx
    shl     ecx, 12
    or      eax, ecx
    mov     ecx, [g_res_W]
    dec     ecx
    or      eax, ecx
    mov     [g_hy_surf + 0x10], eax
    cmp     byte [g_tile_tmp], 0          ; governor tile it (A/B: g_tile_tmp)
    je      .x
    mov     eax, 2
    mov     ebx, [g_hy_va]
    mov     ecx, [g_hy_size]
    mov     edx, [g_hy_pitch]
    call    tile_set
.x: popad
    ret
g_hy_size: dd 0

; governor hy_alloc_swz: the pass-1 temp as a SWIZZLED A8R8G8B8 surface, power-of-two size >= the max W x H (1024x512
; at 832x468, 2048x1024 at 1280x720). XDK: 'Rendering from a linear texture will be slower than rendering from a
; swizzled texture' - Hardware: every full-screen pass reading a linear surface costs ~5 ms (pass 2 alone 5.0 ms,
; point = linear filter, both passes at 1:1 720 = 11.2 ms). Render targets may be swizzled (not depth); D3D's
; SetRenderTarget takes Size = 0 + log2 dims from Format. Pass 2 texcoords become normalized (g_hy_inv_u / v).
; EAX = 1 done, 0 = not possible (front format not A8R8G8B8 / X8R8G8B8 linear, no memory).
hy_alloc_swz:
    pushad
    mov     ebx, [D3D_DEV + 0x2168 + 0xC]   ; front Format: keep DMA / dimensionality byte
    mov     eax, ebx
    shr     eax, 8
    and     eax, 0xFF
    mov     edx, 0x06                     ; LIN_A8R8G8B8 0x12 -> A8R8G8B8 0x06
    cmp     eax, 0x12
    je      .fm
    mov     edx, 0x07                     ; LIN_X8R8G8B8 0x1E -> X8R8G8B8 0x07
    cmp     eax, 0x1E
    jne     .no
.fm:mov     eax, [g_res_W]
    call    .lg
    mov     esi, ecx                      ; log2 W
    mov     eax, [g_res_H]
    call    .lg
    mov     edi, ecx                      ; log2 H
    mov     eax, 4
    mov     ecx, esi
    shl     eax, cl
    mov     ecx, edi
    shl     eax, cl                       ; bytes
    mov     [g_hy_size], eax
    push    edx
    push    0x404
    push    0x4000
    push    0x07FFAFFF
    push    0
    push    eax
    call    fb_pool_alloc
    pop     edx
    test    eax, eax
    jz      .no
    mov     [g_hy_va], eax
    push    esi
    push    edi
    mov     esi, D3D_DEV + 0x2168
    mov     edi, g_hy_surf
    mov     ecx, 6
    rep     movsd
    pop     edi
    pop     esi
    and     eax, 0x0FFFFFFF
    mov     [g_hy_surf + 4], eax
    mov     dword [g_hy_surf + 8], 0
    mov     dword [g_hy_surf + 0x10], 0       ; Size 0: swizzled, dims from Format
    mov     dword [g_hy_surf + 0x14], 0
    mov     eax, [g_hy_surf]
    and     eax, 0xFFFF0000
    or      eax, 0x100
    mov     [g_hy_surf], eax
    and     ebx, 0xFF                     ; Format = DMA / dims | levels 1 | code | log2 U | log2 V
    shl     edx, 8
    or      ebx, edx
    or      ebx, 0x10000
    mov     eax, esi
    shl     eax, 20
    or      ebx, eax
    mov     eax, edi
    shl     eax, 24
    or      ebx, eax
    mov     [g_hy_surf + 0xC], ebx
    mov     eax, 1                        ; 1 / (1 << log2) for normalized texcoords
    mov     ecx, esi
    shl     eax, cl
    mov     [g_res_tmp], eax
    fld1
    fidiv   dword [g_res_tmp]
    fstp    dword [g_hy_inv_u]
    mov     eax, 1
    mov     ecx, edi
    shl     eax, cl
    mov     [g_res_tmp], eax
    fld1
    fidiv   dword [g_res_tmp]
    fstp    dword [g_hy_inv_v]
    mov     byte [g_hy_swz_on], 1
    popad
    mov     eax, 1
    ret
.no:popad
    xor     eax, eax
    ret
.lg:                                      ; EAX -> ECX = ceil(log2 EAX)
    xor     ecx, ecx
.l1:mov     ebp, 1
    shl     ebp, cl
    cmp     ebp, eax
    jae     .l2
    inc     ecx
    jmp     .l1
.l2:ret
ALIGN 4
g_hy_inv_u:  dd 1.0
g_hy_inv_v:  dd 1.0
g_hy_swz:    db 0                         ; governor (off: swizzled = fixed pow2 size, no gain): swizzled pass-1 temp (A/B; applied at the next mode switch)
g_hy_swz_on: db 0
ALIGN 4

; governor RENDER TO TEMP: from window begin (gm_wb) Halo's screen target (0x2E35A4) and the CURRENT parity's
; screen alias point at the hybrid temp (current W x H), so hy_upscale only stretches (no region copy).
; /0x7E790 selects alias[frame & 1], also used by camo (0x7D239) and the sun mask (0x719BD).
; Redirecting only alias1 made even frames sample the rotating back buffer instead of the scene.
; Keep Halo's depth 0x2E35A8 = dev+0x219C: window begin / screen rebinds attach it to the temp, whose origin
; and pitch match its top-left W x H. The flare queries test that same scene depth.
; End restores the saved alias Data before HUD / Present; sync_screen_alias in present_hook repairs the NEXT
; parity after the flip rotates Data (before Halo increments the frame counter). No additional GPU copy.
hy_rtt_begin:
    pushad
    cmp     byte [g_hy_rtt], 0
    je      .x
    cmp     byte [g_rtt_on], 0
    jne     .x
    cmp     dword [g_ir], 0
    je      .x
    cmp     dword [g_hy_va], 0
    je      .x
    cmp     dword [g_resolve_va], 0       ; no MSAA (the AA path resolves into its own surface)
    jne     .x
    cmp     byte [g_hy_swz_on], 0
    jne     .x
    cmp     dword [g_res_cur], DYN_MODE
    je      .m
    cmp     dword [g_res_cur], HY_MODE
    jne     .x
.m: mov     eax, [0x2FAD20]               ; single player window only
    cmp     word [eax + 0x24], 2
    jge     .x
    mov     eax, [g_res_W]
    cmp     eax, [g_res_physW]
    jne     .go
    mov     eax, [g_res_H]
    cmp     eax, [g_res_physH]
    je      .x                            ; at the max size: no upscale, render normally
.go:call    occ_xsave                     ; governor zoomed (scope convolution reads the back buffer) -> no
    call    OCC_hy_zoomed                 ; render-to-temp this frame (the two-pass upscale path)
    call    occ_xrest
    test    eax, eax
    jnz     .x
    mov     eax, [g_hy_surf + 0x10]       ; temp Size = current W x H (pitch kept)
    mov     [g_rtt_size], eax
    and     eax, 0xFF000000
    mov     ecx, [g_res_H]
    dec     ecx
    shl     ecx, 12
    or      eax, ecx
    mov     ecx, [g_res_W]
    dec     ecx
    or      eax, ecx
    mov     [g_hy_surf + 0x10], eax
    mov     eax, [0x2E35A4]
    mov     [g_rtt_halo_bb], eax
    mov     dword [0x2E35A4], g_hy_surf
    mov     eax, [0x1F8C70]
    and     eax, 1
    mov     eax, [0x2E359C + eax*4]
    mov     [g_rtt_alias_desc], eax
    test    eax, eax
    jz      .na
    mov     ecx, [eax + 4]
    mov     [g_rtt_alias], ecx
    mov     ecx, [g_hy_surf + 4]
    mov     [eax + 4], ecx
.na:mov     byte [g_rtt_on], 1
    inc     dword [g_rtt_count]
.x: popad
    ret
hy_rtt_end:
    cmp     byte [g_rtt_on], 0
    je      .r
    pushad
    mov     byte [g_rtt_on], 0
    mov     eax, [g_rtt_size]
    mov     [g_hy_surf + 0x10], eax
    mov     eax, [g_rtt_halo_bb]
    mov     [0x2E35A4], eax
    mov     eax, [g_rtt_alias_desc]
    test    eax, eax
    jz      .na
    mov     ecx, [g_rtt_alias]            ; undo exactly the descriptor changed by begin; post-flip sync follows
    mov     [eax + 4], ecx
.na:GOWN_B  GOR_HYRT                      ; render-target hand-back (D3D's SetRenderTarget only)
    push    D3D_DEV + 0x219C
    push    D3D_DEV + 0x2150
    call    D3D_SETRT
    GOWN_E  GOR_HYRT, 0
    popad
.r: ret
; present_hook before D3D_PRESENT: the HUD hook never ran this frame -> stretch now
hy_rtt_present:
    cmp     byte [g_rtt_on], 0
    je      .r
    call    hy_upscale                    ; (pass 2 only, ends with hy_rtt_end)
    call    hy_rtt_end                    ; (if hy_upscale bailed out)
.r: ret
ALIGN 4
g_rtt_size:    dd 0
g_rtt_halo_bb: dd 0
g_rtt_alias_desc: dd 0
g_rtt_alias:   dd 0
g_rtt_count:   dd 0
g_hy_rtt:      db 1                       ; Render 3D directly into the temp (PC poke; default on; zoom handled by hy_zoomed)
g_rtt_on:      db 0
ALIGN 4

; Release the hybrid pass-1 surface back to the fb pool.
hybrid_free:
    pushad
    mov     eax, [g_hy_va]
    test    eax, eax
    jz      .x
    bt      dword [g_tiles_set], 2        ; governor a tiled temp is only freed inside a reset (its tile region
    jnc     .ok                           ; cannot be cleared on a live GPU) - kept until then
    cmp     dword [g_res_did_reset], 0
    je      .x
.ok:
    push    eax
    mov     eax, 2                        ; governor its tile region first
    call    tile_clear
    pop     eax
    mov     dword [g_hy_va], 0
    push    eax
    call    fb_pool_free
.x: popad
    ret

; scale a rect of 4 shorts {a0,b0,a1,b1} at EDI: a* by EBX/ECX? -> generic:
; hy_scale_short: [EDI] = [EDI] * EAX / EDX  (16-bit)
hy_scale_short:
    push    eax
    push    edx
    push    ecx
    mov     ecx, edx
    movsx   edx, word [edi]
    imul    edx, eax
    mov     eax, edx
    cdq
    idiv    ecx
    mov     [edi], ax
    pop     ecx
    pop     edx
    pop     eax
    ret

; hy_upscale (split out of hybrid_begin): the logical W x H region of
; the back buffer -> temp (AA-filtered under MSAA) -> whole back buffer, scaled.
; EAX = 1 done / 0 no temp surface. Also used at Present for split screen
; 480P WIDE + MSAA (no hybrid there): D3D's single scaled AA copy can't filter
; a 1.5x stretch of a multisampled buffer (blocky / doubled edges).
;-----------------------------------------------------------------------------
; governor hy_direct (XDK back-buffer-scaling pattern, 'API Insight: Present'): the 3D view (logical W x H, top-left of
; the back buffer) is filter-copied, scaled, straight into the front buffer the coming Present flips to - the same
; quad as D3D's Present copy (0x1853A0: AACOPY_SETUP + AA_QUAD), FLIP_STALL first with triple buffering. The HUD /
; UI then draw into that front buffer (render target + Halo's screen surface pointer 0x2E35A4 switched; same size as
; the depth buffer). hy_direct_end (present_hook, before D3D_PRESENT) points both back at the back buffer and arms
; aa_copy_hook to make Present's own copy quad empty (Present still rotates the chain and flips).
; Single-pass upscale instead of hy_upscale's two passes. EAX = 1 done / 0 not possible.
hy_direct:
    pushad
    cmp     dword [D3D_DEV + 0x2168 + 4], 0
    je      .no
    mov     eax, [g_pp + 0x10]            ; copy-present modes only (0x2011 / MSAA): a flip chain has no copy
    test    eax, 0x3000
    jz      .no
    ; the front Present will use: its rotation (bbcount > 2 and not immediate) moves 0x2180's buffer to 0x2168
    mov     esi, D3D_DEV + 0x2168
    cmp     dword [D3D_DEV + 0x214C], 2
    jbe     .t
    cmp     dword [D3D_DEV + 0x2B64], 0x80000000
    je      .t
    mov     esi, D3D_DEV + 0x2180
.t: mov     [g_hd_dst], esi
    mov     ecx, eax                      ; AA sample factors x / y (Present: edi / ebx)
    shr     ecx, 4
    and     ecx, 0xF
    mov     edx, eax
    and     edx, 0xF
    mov     [g_hy_fx], ecx
    mov     [g_hy_fy], edx
    mov     edx, 2                        ; Present's filter choice
    test    ah, 1
    jz      .f1
    mov     edx, 4
    jmp     .f2
.f1:test    ah, 2
    jz      .f2
    mov     edx, 5
.f2:GOWN_B  GOR_HYDIR                     ; one gpu_own.c region (copy into the next front, RT switch to it)
    VSK_KEEP                              ; (EDX = filter, preserved)
    push    g_resolve_state
    call    D3D_STATE_SAVE
    push    edx
    push    D3D_DEV + 0x2150              ; src = back buffer
    push    dword [g_hd_dst]              ; dst = next front
    push    g_resolve_state
    call    D3D_AACOPY_SETUP
    push    D3D_DEV
    call    D3D_STARTPUSH
    test    byte [g_hy_direct], 2         ; staged (HW bring-up): FLIP_STALL only with bit 1
    jz      .q
    cmp     dword [D3D_DEV + 0x214C], 3   ; triple buffered: wait until that buffer is off screen
    jb      .q
    cmp     dword [D3D_DEV + 0x2B64], 0x80000000
    je      .q
    mov     dword [eax], 0x40130          ; NV097 FLIP_STALL
    mov     dword [eax + 4], 0
    add     eax, 8
.q: mov     esi, eax
    push    0
    push    dword [g_hy_fy]
    push    dword [g_hy_fx]
    push    eax
    call    D3D_AA_QUAD
    lea     ecx, [esi + 0x26*4]
    cmp     eax, ecx
    jne     .ns
    mov     ecx, 0x1A                     ; texcoords x logical / physical (as aa_copy_hook)
.sc:fld     dword [esi + ecx*4]
    fmul    dword [g_bbscale_x]
    fstp    dword [esi + ecx*4]
    fld     dword [esi + ecx*4 + 4]
    fmul    dword [g_bbscale_y]
    fstp    dword [esi + ecx*4 + 4]
    add     ecx, 4
    cmp     ecx, 0x26
    jb      .sc
.ns:mov     [D3D_DEV], eax
    push    g_resolve_state
    call    D3D_STATE_RESTORE
    VSK_FIX                               ; Halo's shader / cache / hw 0-1
    inc     dword [g_hd_copies]
    test    byte [g_hy_direct], 4         ; staged: without bit 2 the copy is all (two-pass path runs after;
    jz      .ne                           ; Present's copy overwrites it -> picture unchanged)
    ; HUD / UI into that front buffer
    ; no depth: the depth buffer belongs to the back buffer (its multisample layout); the XDK: 'your z-buffer is
    ; sized to match your back buffer, so it will not be usable when rendering to the front buffer'.
    ; (HW: with the depth attached -> GPU hang / hard lock at the first hybrid frame)
    mov     eax, [0x2E35A4]
    mov     [g_hd_halo_bb], eax
    mov     eax, [0x2E35A8]
    mov     [g_hd_halo_z], eax
    mov     eax, [g_hd_dst]
    mov     [0x2E35A4], eax
    mov     dword [0x2E35A8], 0           ; Halo's rasterizer_set_target(screen) -> no depth
    ; D3D's SetRenderTarget AddRefs the new target (internal count, +0x80000) and Releases the old one: a
    ; swap-chain front has external count 0 -> going back to the back buffer would DESTROY it (0x184AE0 ->
    ; 0x184870: frees the frame buffer) = hard lock. Hold an external reference while it is a target.
    mov     eax, [g_hd_dst]
    inc     dword [eax]
    push    0
    push    dword [g_hd_dst]
    call    D3D_SETRT
    GOWN_E  GOR_HYDIR, GO_COPY | GO_PB    ; (RT left at the front on purpose; GO_PB: the raw FLIP_STALL)
    mov     dword [g_hd_on], 1
    inc     dword [g_hd_count]
    popad
    mov     eax, 1
    ret
.ne:GOWN_E  GOR_HYDIR, GO_COPY | GO_PB | GO_KEEPRT
.no:popad
    xor     eax, eax
    ret
; present_hook, right before D3D_PRESENT
hy_direct_end:
    cmp     dword [g_hd_on], 0
    je      .r
    pushad
    mov     dword [g_hd_on], 0
    mov     eax, [g_hd_halo_bb]
    mov     [0x2E35A4], eax
    mov     eax, [g_hd_halo_z]
    mov     [0x2E35A8], eax
    GOWN_B  GOR_HYRT                      ; render-target hand-back
    push    D3D_DEV + 0x219C
    push    D3D_DEV + 0x2150
    call    D3D_SETRT
    GOWN_E  GOR_HYRT, 0
    mov     eax, [g_hd_dst]               ; drop our external reference (internal ones are back to before)
    dec     dword [eax]
    mov     dword [g_hd_skip], 1          ; aa_copy_hook: Present's copy quad -> empty
    popad
.r: ret
ALIGN 4
g_hd_dst:     dd 0
g_hd_halo_bb: dd 0
g_hd_halo_z:  dd 0
g_hd_on:      dd 0
g_hd_skip:    dd 0
g_hd_count:   dd 0
g_hd_copies:  dd 0
g_hy_direct:  db 0                        ; governor staged: 1 copy into the next front only, 2 + FLIP_STALL, 4 + HUD there / Present copy empty (7 = all)
ALIGN 4

hy_upscale:
    pushad
    test    byte [g_hy_exp], 1            ; governor experiment: force the passes at the max size too (1:1)
    jnz     .scale
    mov     eax, [g_res_W]                ; dynamic res at max = no scaling
    cmp     eax, [g_res_physW]
    jne     .scale
    mov     eax, [g_res_H]
    cmp     eax, [g_res_physH]
    je      .done
.scale:
    mov     eax, g_resolve_surf           ; temp = resolve surface under MSAA
    cmp     dword [g_resolve_va], 0
    jne     .tmp
    mov     eax, g_hy_surf
    cmp     dword [g_hy_va], 0
    je      .none
.tmp:
    mov     [g_hy_tmp], eax
    ; governor the temp's Size = the CURRENT W x H for the pass (pitch kept): D3D's copy covers the whole target
    ; surface, not just the rect (Hardware: pass 1 into a 1280x720 temp at H 468 = 10.1 ms, into a 832x468-sized
    ; one 2.4 ms; MSAA resolve temp the same). Restored after pass 2 (the resolve surface is used full-size).
    mov     ecx, [eax + 0x10]
    mov     [g_hy_size_save], ecx
    test    ecx, ecx                      ; swizzled (Size 0): dims fixed by Format
    jz      .tsz
    and     ecx, 0xFF000000
    mov     edx, [g_res_H]
    dec     edx
    shl     edx, 12
    or      ecx, edx
    mov     edx, [g_res_W]
    dec     edx
    or      ecx, edx
    mov     [eax + 0x10], ecx
.tsz:
    mov     eax, [g_res_W]                ; pass 1 region = logical 3D view
    mov     [g_hy_rect + 8], eax
    mov     eax, [g_res_H]
    mov     [g_hy_rect + 12], eax
    ; AA sample factors of the back buffer (1,1 for the 1x1 copy types)
    mov     eax, [g_pp + 0x10]
    mov     ecx, 1
    mov     edx, 1
    test    eax, 0x3000
    jz      .ff
    mov     ecx, eax
    shr     ecx, 4
    and     ecx, 0xF
    mov     edx, eax
    and     edx, 0xF
.ff:mov     [g_hy_fx], ecx
    mov     [g_hy_fy], edx
    ; texcoord scale for pass 2 = (logical/physical) / AA factor, position
    ; scale = 1/AA factor for multisample types (D3D draws the AA back buffer
    ; in logical units), 1 for supersample/1x1
    push    eax
    call    aa1x_use                      ; governor MSAA pass 2 into the 1x composite S (1x scaling)
    mov     [g_aa1x_pass], al
    pop     eax
    fld     dword [g_bbscale_x]
    fidiv   dword [g_hy_fx]
    fstp    dword [g_hy_tsx]
    fld     dword [g_bbscale_y]
    fidiv   dword [g_hy_fy]
    fstp    dword [g_hy_tsy]
    fld1
    fst     dword [g_hy_psx]
    fstp    dword [g_hy_psy]
    cmp     byte [g_aa1x_pass], 0
    je      .pm
    fld     dword [g_bbscale_x]
    fstp    dword [g_hy_tsx]
    fld     dword [g_bbscale_y]
    fstp    dword [g_hy_tsy]
    cmp     byte [g_aa1p], 0              ; governor one pass: sample the AA back buffer itself (texcoords x AA factor)
    je      .pf
    fld     dword [g_bbscale_x]
    fimul   dword [g_hy_fx]
    fstp    dword [g_hy_tsx]
    fld     dword [g_bbscale_y]
    fimul   dword [g_hy_fy]
    fstp    dword [g_hy_tsy]
    jmp     .pf
.pm:test    eax, 0x1000
    jz      .pf
    fld1
    fidiv   dword [g_hy_fx]
    fstp    dword [g_hy_psx]
    fld1
    fidiv   dword [g_hy_fy]
    fstp    dword [g_hy_psy]
.pf:
    ; measured sub-pixel error of the upscale (dyn sweep shots, ECC
    ; on the 3D scene vs native 720): content offset d = A + B*s output px,
    ; s = phys/logical. 1x: A -0.5 B 0 (both axes). Multisample (1021/1022):
    ; x A +0.30 B -1.0, y A +0.17 B -1.0. Correction in source texels:
    ; u += A*(W/physW) + B. Dynamic resolution only (fixed modes unchanged).
    xor     ecx, ecx
    mov     [g_hy_ou], ecx
    mov     [g_hy_ov], ecx
    mov     dword [g_hy_k], 0x3F800000
    mov     eax, [g_res_W]
    shr     eax, 1
    mov     [g_hy_cu], eax
    mov     eax, [g_res_H]
    shr     eax, 1
    mov     [g_hy_cv], eax
    mov     eax, [g_pp + 0x10]            ; ms
    cmp     dword [g_res_cur], 6          ; DYN_MODE
    jne     .nocorr
    mov     esi, k_dc_1x
    cmp     byte [g_aa1x_pass], 0         ; governor the 1x composite = the 1x chain
    jne     .ct
    test    eax, 0x1000
    jz      .ct
    mov     esi, k_dc_ms
.ct:fld     dword [esi + 0]
    fmul    dword [g_bbscale_x]
    fadd    dword [esi + 4]
    fstp    dword [g_hy_ou]
    fld     dword [esi + 8]
    fmul    dword [g_bbscale_y]
    fadd    dword [esi + 12]
    fstp    dword [g_hy_ov]
    ; the 3D itself lands +0.53125 internal px off at W 640/960 and
    ; H 360 (D3D screen-space offset; same in every AA mode) -> sample +0.53125
    mov     ecx, [g_res_W]
    cmp     ecx, 640
    je      .cx
    cmp     ecx, 960
    jne     .cy
.cx:fld     dword [g_hy_ou]
    fadd    dword [k_dc_sso]
    fstp    dword [g_hy_ou]
.cy:cmp     dword [g_res_H], 360
    jne     .scl
    fld     dword [g_hy_ov]
    fadd    dword [k_dc_sso]
    fstp    dword [g_hy_ov]
.scl:
    ; per-level uniform scale residual (identical in x/y and in all
    ; AA modes, measured on the dyn7 sweeps): k = 1 + table[(720-H)/36]
    mov     ecx, 720
    sub     ecx, [g_res_H]
    jle     .nocorr
    mov     eax, ecx
    xor     edx, edx
    push    ecx
    mov     ecx, 36
    div     ecx
    pop     ecx
    test    edx, edx
    jnz     .nocorr
    cmp     eax, 10
    ja      .nocorr
    fld1
    fadd    dword [k_dc_scale + eax*4]
    fstp    dword [g_hy_k]
.nocorr:
    GOWN_B  GOR_HYUP                      ; one gpu_own.c region (both passes; hy_gmark's report inside it)
    VSK_KEEP                              ; once for both passes (pass 1's restore leaves D3D's shader, its
                                          ; program shadow, Halo's word and the hw 0-1 shadow as pass 2's save finds them)
    ; ---- pass 1: back buffer region -> temp (filtered AA downsample under MSAA)
    test    byte [g_hy_exp], 4            ; governor experiment: skip pass 1 (pass 2 alone, stale picture)
    jnz     .p2s
    cmp     byte [g_rtt_on], 0            ; 3D is rendered directly into the temp
    jne     .p2s
    cmp     byte [g_aa1x_pass], 0         ; governor one pass: no resolve pass (the stretch filters the AA samples)
    je      .p1
    cmp     byte [g_aa1p], 0
    jne     .p2s
.p1:
    push    g_resolve_state
    call    D3D_STATE_SAVE
    mov     ecx, 2                        ; AA downsample filter
    cmp     byte [g_aa1x_pass], 0         ; Present bypasses filtering; apply the mode's filter here
    je      .pf1                          ; (Present_aa: ms & 0x100 quincunx 4, & 0x200 gaussian 5)
    mov     eax, [g_pp + 0x10]
    test    ah, 1
    jz      .pq
    mov     ecx, 4
    jmp     .pf1
.pq:test    ah, 2
    jz      .pf1
    mov     ecx, 5
.pf1:push   ecx
    push    D3D_DEV + 0x2150
    push    dword [g_hy_tmp]
    push    g_resolve_state
    call    D3D_AACOPY_SETUP
    push    D3D_DEV
    call    D3D_STARTPUSH
    push    g_hy_rect                     ; only the 854x480 region (dst pixels)
    push    dword [g_hy_fy]
    push    dword [g_hy_fx]
    push    eax
    call    D3D_AA_QUAD
    mov     [D3D_DEV], eax
    push    g_resolve_state
    call    D3D_STATE_RESTORE
    cmp     byte [g_hy_mark_at], 0        ; governor experiment: end marker after pass 1 (0) or pass 2 (1)
    jne     .p2
    push    eax
    mov     eax, 1
    call    hy_gmark
    pop     eax
.p2:
    ; ---- pass 2: temp -> whole back buffer (texcoords x logical/physical)
.p2s:
    push    g_resolve_state
    call    D3D_STATE_SAVE
    mov     eax, 2                        ; filter: linear / gaussian (480P WIDE SCALING)
    cmp     byte [set_filter], 0
    je      .f
    mov     eax, 5
.f: test    byte [g_hy_exp], 2            ; governor experiment: point filter
    jz      .f2
    mov     eax, 1
.f2:push    eax
    mov     ecx, [g_hy_tmp]
    cmp     byte [g_aa1x_pass], 0
    je      .sr
    cmp     byte [g_aa1p], 0
    je      .sr
    mov     ecx, D3D_DEV + 0x2150         ; governor one pass: source = the AA back buffer
.sr:push    ecx
    mov     ecx, D3D_DEV + 0x2150
    cmp     byte [g_aa1x_pass], 0
    je      .tg
    mov     ecx, g_aa1x_surf              ; governor pass 2 into the 1x composite
.tg:push    ecx
    push    g_resolve_state
    call    D3D_AACOPY_SETUP
    push    D3D_DEV
    call    D3D_STARTPUSH
    mov     esi, eax                      ; quad start
    push    0
    push    1
    push    1
    push    eax
    call    D3D_AA_QUAD
    lea     ecx, [esi + 0x26*4]
    cmp     eax, ecx
    jne     .noscale
    ; vertices {x,y,u,v} x3 at dwords 0x18..0x23
    mov     ecx, 0x18
.vs:fld     dword [esi + ecx*4]
    fmul    dword [g_hy_psx]
    fstp    dword [esi + ecx*4]
    fld     dword [esi + ecx*4 + 4]
    fmul    dword [g_hy_psy]
    fstp    dword [esi + ecx*4 + 4]
    fld     dword [esi + ecx*4 + 8]
    fmul    dword [g_hy_tsx]
    fadd    dword [g_hy_ou]               ;
    fisub   dword [g_hy_cu]               ; scale k about the centre
    fmul    dword [g_hy_k]
    fiadd   dword [g_hy_cu]
    fmul    dword [g_hy_inv_u]            ; governor normalized for a swizzled temp (1.0 linear)
    fstp    dword [esi + ecx*4 + 8]
    fld     dword [esi + ecx*4 + 12]
    fmul    dword [g_hy_tsy]
    fadd    dword [g_hy_ov]
    fisub   dword [g_hy_cv]
    fmul    dword [g_hy_k]
    fiadd   dword [g_hy_cv]
    fmul    dword [g_hy_inv_v]
    fstp    dword [esi + ecx*4 + 12]
    add     ecx, 4
    cmp     ecx, 0x24
    jb      .vs
.noscale:
    mov     [D3D_DEV], eax
    push    g_resolve_state
    call    D3D_STATE_RESTORE
    VSK_FIX                               ; Halo's shader / cache / hw 0-1 (after both passes)
    GOWN_E  GOR_HYUP, GO_COPY | GO_KEEPRT ; (before the hand-backs below: regions never nest)
    mov     eax, [g_hy_tmp]               ; governor full Size back
    mov     ecx, [g_hy_size_save]
    mov     [eax + 0x10], ecx
    call    hy_rtt_end
    cmp     byte [g_aa1x_pass], 0
    je      .done
    call    aa1x_begin                    ; governor HUD into S, Present copies S
.done:
    popad
    mov     eax, 1
    ret
.none:
    popad
    xor     eax, eax
    ret

g_hy_mark_at: db 1
ALIGN 4
g_hy_size_save: dd 0
g_hy_exp:     db 0                        ; governor measurements: 1 passes at max size, 2 point filter, 4 no pass 1
ALIGN 4
g_hy_ou:  dd 0
g_hy_k:   dd 1.0
g_hy_cu:  dd 0                            ; W/2, H/2 (temp texels)
g_hy_cv:  dd 0
; measured content scale per level H = 720-36i (avg of 6 x/y fits)
    FR_GUARD_BEGIN k_dc_scale
k_dc_scale: dd 0.0, -0.000645, 0.000261, 0.001517, -0.001259, 0.000068, 0.001417, -0.001994, -0.000305, 0.001075, 0.000004
    FR_GUARD_END k_dc_scale
g_hy_ov:  dd 0
    FR_GUARD_BEGIN k_dc_1x
k_dc_1x:  dd -0.5, 0.0, -0.5, 0.0         ; Ax, Bx, Ay, By
    FR_GUARD_END k_dc_1x
    FR_GUARD_BEGIN k_dc_ms
k_dc_ms:  dd -0.35, -0.35, -0.48, -0.35     ; from UNZOOMED sweeps (zoom path fixed in msaa_resolve)
    FR_GUARD_END k_dc_ms
k_dc_sso: dd 0.53125
k_rs_off: dd 0.65                          ; msaa_resolve: internal px

; Start of the 3D view (single player view only): redirect rendering to the
; internal-resolution target and shrink the viewport/window globals; ANA mode
; branches to hybrid_ana. Undone by hybrid_end.
hybrid_begin:
    pushad
    cmp     dword [g_hy_active], 0
    jne     .x
    mov     eax, [0x2FAD20]               ; single player window only
    cmp     word [eax + 0x24], 2
    jge     .x
    cmp     dword [g_res_cur], ANA_MODE
    je      hybrid_ana
    cmp     dword [g_res_cur], DYN_MODE   ; dynamic resolution = same path
    je      .hy
    cmp     dword [g_res_cur], HY_MODE
    jne     .x
.hy:cmp     dword [g_ir], 0
    je      .x
    xor     eax, eax                      ; governor GPU time of the upscale (two report slots)
    call    hy_gmark
    cmp     byte [g_hy_direct], 0         ; governor one scaled copy straight into the next front buffer
    je      .two
    call    hy_direct
    test    eax, eax
    jnz     .up
.two:
    call    hy_upscale
.up:
    push    eax
    mov     eax, 1
    cmp     byte [g_hy_mark_at], 0
    je      .nm
    call    hy_gmark
.nm:pop     eax
    test    eax, eax
    jz      .x
    ; ---- 2D state -> 720P
    mov     eax, [0x2FC6F4]
    mov     [g_hy_save + 0], eax
    mov     eax, [0x2FC6F8]
    mov     [g_hy_save + 4], eax
    mov     esi, 0x2FEBBC
    mov     edi, g_hy_save + 8
    mov     ecx, 4
    rep     movsd
    mov     ebx, [g_res_physW]
    mov     ebp, [g_res_W]
    mov     [g_hy_xn], ebx                ; factors for re-scaling later rects
    mov     [g_hy_xd], ebp
    mov     eax, [g_res_physH]
    mov     [g_hy_yn], eax
    mov     eax, [g_res_H]
    mov     [g_hy_yd], eax
    ; g_screen_bounds: _0 = x0<<16|y0, _1 = x1<<16|y1 (shorts: y @+0, x @+2)
    mov     edi, 0x2FC6F4
    call    .yx
    mov     edi, 0x2FC6F8
    call    .yx
    ; window rect {y0,x0,y1,x1} + safe rect {y0,x0,y1,x1}
    mov     edi, 0x2FEBBC
    call    .yx
    mov     edi, 0x2FEBC0
    call    .yx
    mov     edi, 0x2FEBC4
    call    .yx
    mov     edi, 0x2FEBC8
    call    .yx
    ; dynamic res -> title-safe rect straight from the physical size.
    ; Scaling the low-res one (3/40 W truncated, then x phys/W truncated) put
    ; the HUD 1-2 px off at most levels (H612: y0 52 vs 54, x0 95 vs 96).
    cmp     dword [g_res_cur], 6          ; DYN_MODE
    jne     .nsafe
    mov     ecx, 40
    imul    eax, [g_res_physH], 3
    xor     edx, edx
    div     ecx
    mov     [0x2FEBC4], ax                ; y0
    imul    eax, [g_res_physW], 3
    xor     edx, edx
    div     ecx
    mov     [0x2FEBC6], ax                ; x0
    imul    eax, [g_res_physH], 37
    xor     edx, edx
    div     ecx
    mov     [0x2FEBC8], ax                ; y1
    imul    eax, [g_res_physW], 37
    xor     edx, edx
    div     ecx
    mov     [0x2FEBCA], ax                ; x1
.nsafe:
    mov     eax, HY_MODE + 1              ; 720P hook variables
    call    res_compute
    mov     dword [g_resolve_push], 0     ; Resolve surface serves as the temp
    call    hy_save_scaled
    mov     dword [g_hy_active], 1
    mov     dword [g_hy_ran], 1
    inc     dword [g_hy_count]
    push    viewport_full                 ; now (0,0,1280,720)
    mov     eax, D3D_SetViewport
    call    eax
.x: popad
    ret
.yx:                                      ; [EDI] y (short), [EDI+2] x (short)
    mov     eax, [g_res_physH]
    mov     edx, [g_res_H]
    call    hy_scale_short
    add     edi, 2
    mov     eax, ebx
    mov     edx, ebp
    call    hy_scale_short
    ret

; Once per frame from present_hook: restore the window/viewport globals saved
; by hybrid_begin so the next frame starts from the 854x480 logical state.
hybrid_end:
    cmp     dword [g_hy_active], 0
    je      .r
    pushad
    mov     dword [g_hy_active], 0
    mov     dword [g_vp_on], 0
    mov     eax, [g_hy_save + 0]
    mov     [0x2FC6F4], eax
    mov     eax, [g_hy_save + 4]
    mov     [0x2FC6F8], eax
    mov     esi, g_hy_save + 8
    mov     edi, 0x2FEBBC
    mov     ecx, 4
    rep     movsd
    mov     eax, [g_res_cur]
    call    res_compute
    popad
.r: ret

; ---------------------------------------------------------------------------
; 480P ANA UI : the 3D view is native 640x480 (anamorphic projection);
; for the HUD/UI Halo's 2D state is switched to a 16:9 854x480 layout
; (square-pixel coordinates, like 480P WIDE) and every viewport Halo or the
; mod sets is mapped x * 640/854, so the clip-space transform squeezes the
; whole UI onto the 640 wide surface (= correct shapes on the anamorphic TV,
; HUD spread to the 16:9 edges, menus 4:3-pillarboxed). Replaces the old
; HUD-only squeeze into the 4:3 centre (misaligned radar pulse / pause dim:
; the motion sensor's blip pass switches render targets, and 0x7E8A0 then
; reset the viewport from g_screen_bounds -> vp_halo_hook scales that too).
; No copy passes. Single player window only. Restored by hybrid_end.
; ---------------------------------------------------------------------------
hybrid_ana:                               ; jumped to from hybrid_begin (pushad frame)
    mov     eax, [0x2FC6F4]
    mov     [g_hy_save + 0], eax
    mov     eax, [0x2FC6F8]
    mov     [g_hy_save + 4], eax
    mov     esi, 0x2FEBBC
    mov     edi, g_hy_save + 8
    mov     ecx, 4
    rep     movsd
    mov     eax, [res_modes + ANA_UI_MODE*RM_SIZE + 20]   ; 854
    mov     edx, [g_res_W]                                ; 640
    mov     [g_hy_xn], eax
    mov     [g_hy_xd], edx
    mov     dword [g_hy_yn], 1
    mov     dword [g_hy_yd], 1
    mov     edi, 0x2FC6F4 + 2             ; x shorts only (y unchanged: H same)
    call    hy_scale_short
    mov     edi, 0x2FC6F8 + 2
    call    hy_scale_short
    mov     edi, 0x2FEBBC + 2
    call    hy_scale_short
    mov     edi, 0x2FEBC0 + 2
    call    hy_scale_short
    mov     edi, 0x2FEBC4 + 2
    call    hy_scale_short
    mov     edi, 0x2FEBC8 + 2
    call    hy_scale_short
    mov     eax, ANA_UI_MODE
    call    res_compute                   ; hook vars for 854x480 (UIw 640, xoff 107)
    mov     eax, [g_res_physW]
    mov     [g_vp_num], eax
    mov     eax, [g_res_W]
    mov     [g_vp_den], eax
    ; the mod's own viewports -> physical
    mov     esi, viewport_full
    call    vp_scale_x
    mov     esi, viewport_scaled
    call    vp_scale_x
    mov     esi, viewport_loading
    call    vp_scale_x
    mov     esi, viewport_sniper
    call    vp_scale_x
    mov     esi, viewport_sniper_numbers
    call    vp_scale_x
    mov     dword [g_vp_on], 1
    call    hy_save_scaled
    mov     dword [g_hy_active], 1
    mov     dword [g_hy_ran], 1
    inc     dword [g_hy_count]
    push    viewport_full                 ; (0,0,640,480)
    mov     eax, D3D_SetViewport
    call    eax
    jmp     hybrid_begin.x

; CINEMATIC OVERLAY WINDOW . 0x5D340 (letterbox bars + chapter title,
; window desc with flag) copies the window desc into 0x2FEB90.. (window rect
; 0x2FEBBC, safe 0x2FEBC4) and then draws 0x11A3A0. It runs with no HUD, so
; apply hybrid UI state (480W 720p UI / ANA 16:9 layout) and rescale the freshly
; copied rectangles even without HUD drawing. CALL 0x11A3A0 @0x5D3CF -> here.
cine_overlay_hook:
    HOOK_ENTER cine_overlay_hook
    cmp     dword [g_hy_active], 0
    jne     .rescale
    call    hybrid_begin
    HOOK_EXIT cine_overlay_hook
    jmp     0x11A3A0
.rescale:
    ; 0x5D340 also reset g_screen_bounds and (0x800E0 -> 0x7E8A0) the
    ; viewport from them -> bars/title clipped to 75% (ANA) / 66% (480W).
    ; Put back the hybrid's scaled bounds + rects and its full viewport.
    pushad
    mov     esi, g_hy_scaled
    mov     edi, 0x2FC6F4
    movsd
    movsd
    mov     edi, 0x2FEBBC
    mov     ecx, 4
    rep     movsd
    push    viewport_full
    mov     eax, D3D_SetViewport
    call    eax
    popad
    HOOK_EXIT cine_overlay_hook
    jmp     0x11A3A0

; Snapshot the scaled window (0x2FC6F4/F8) and title-safe rect (0x2FEBBC)
; into g_hy_scaled for the UI pass.
hy_save_scaled:
    pushad
    mov     esi, 0x2FC6F4
    mov     edi, g_hy_scaled
    movsd
    movsd
    mov     esi, 0x2FEBBC
    mov     ecx, 4
    rep     movsd
    popad
    ret

; ESI = viewport {X,Y,W,H,..}: X,W (edges) * g_vp_num / g_vp_den
vp_scale_x:
    push    eax
    push    ecx
    push    edx
    mov     ecx, [esi + 0]
    add     ecx, [esi + 8]                ; right edge
    mov     eax, [esi + 0]
    call    .mul
    mov     [esi + 0], eax
    mov     eax, ecx
    call    .mul
    sub     eax, [esi + 0]
    mov     [esi + 8], eax
    pop     edx
    pop     ecx
    pop     eax
    ret
.mul:                                     ; eax = round(eax * num / den)
    imul    dword [g_vp_num]
    push    ecx
    mov     ecx, [g_vp_den]
    shr     ecx, 1
    add     eax, ecx
    adc     edx, 0
    pop     ecx
    idiv    dword [g_vp_den]
    ret

; CALL at 0x7E98D (rasterizer_set_render_target -> SetViewport): stdcall(vp*)
vp_halo_hook:
    HOOK_ENTER vp_halo_hook
    cmp     dword [g_vp_on], 0
    je      .p
    test    di, di                        ; DI = render target case: only 0 (screen,
    jz      .s                            ; viewport from g_screen_bounds); offscreen
.p:
    HOOK_EXIT vp_halo_hook
    jmp D3D_SetViewport
.s: pushad
    mov     esi, [esp + 36]
    mov     edi, g_vp_buf
    mov     ecx, 6
    rep     movsd
    mov     esi, g_vp_buf
    call    vp_scale_x
    push    g_vp_buf
    mov     eax, D3D_SetViewport
    call    eax
    popad
    HOOK_EXIT vp_halo_hook
    ret     4

; ---------------------------------------------------------------------------
; ANAMORPHIC SCREEN-SPACE CIRCLES . 3D-time effects build circles in
; pixel space; on 480P ANA (non-square pixels) they showed as wide ovals.
;  - lens flares / sun glow quads 0x63E80 (EAX = {sx,sy} or 0): sx *= k
;  - sun occlusion box + 16 god-ray quads in 0x71D00: box half-width 32 ->
;    g_sun_hx (0x71F62/0x71F95), ray growth for x via a scaled copy in a free
;    stack slot (0x7244C call -> sun_ray_stub; 0x7248F / 0x724AE disp -> it)
;  - zoom/scope mask texcoords (zoom_geometry 0x6B490 -> VS consts c-0x51):
;    bitmap rows 0,2,4 u = x*c0+c3 -> c0/k, recentred on the screen centre.
; k = 0.75 on ANA (res_compute), else 1 (all no-ops).
; ---------------------------------------------------------------------------
flare_ana_hook:
    HOOK_ENTER flare_ana_hook
    cmp     dword [g_ana], 0
    je      .o
    test    eax, eax
    jnz     .p
    mov     dword [g_flare_s + 4], 0x3F800000
    fld     dword [g_ana_k]
    jmp     .s
.p: push    dword [eax + 4]
    pop     dword [g_flare_s + 4]
    fld     dword [eax]
    fmul    dword [g_ana_k]
.s: fstp    dword [g_flare_s]
    mov     eax, g_flare_s
.o: fld     dword [esp + 8]               ; displaced
    sub     esp, 0x18
    HOOK_EXIT flare_ana_hook
    jmp     0x063E87

sun_ray_stub:
    HOOK_ENTER sun_ray_stub
    fst     dword [esp + 0x1C]            ; original slot B+0x14 (y uses it)
    fmul    dword [g_ana_k]
    fstp    dword [esp + 0x24]            ; B+0x1C, unused in the loop -> x
                                          ; (dbg15 used B+0x10 = a temp -> streak)
    HOOK_EXIT sun_ray_stub
    jmp     0x1846C0                      ; D3DDevice_Begin, returns to 0x72451

; ---------------------------------------------------------------------------
