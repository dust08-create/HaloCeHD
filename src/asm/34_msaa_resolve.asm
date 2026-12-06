; MSAA RESOLVE FOR SCREEN EFFECTS
; With MSAA the back buffer is 2x/4x the size (2560x720 / 2560x1440 at 720P)
; but Halo samples it ("screen" texture, rasterizer_set_texture_target case
; 0: weapon zoom, sun godrays/glow via the quarter-size downsample, ...) with
; 1x texel coordinates -> wrong aspect, top-left part of the frame (hw shots
; ). Fix: a 1x surface (W x H, from the pool or kernel) and, before
; the first case-0 bind of each frame, the same filtered AA->1x copy D3D's
; Present does (0x1853A0): save state 0x184E50, setup 0x184D80(state, dst,
; src=AA bb dev+0x2150, filter 2), StartPush 0x188660 + quad 0x185100(push,
; sx, sy, NULL), restore 0x184FE0. Both screen aliases point at it.
; ---------------------------------------------------------------------------
; MOVED TO C (#403, slice A2a of #55): the resolve surface, the per-frame msaa_resolve, the 1x composite (aa1x_*) and the 1080I tiling
; patch are src/gpu_resolve.c (gpu module). C owns their data; this file keeps the `equ` aliases for the asm that still reads it, the
; register-preserving stubs of the C routines asm calls with live registers, the screen_tex_hook prologue, the visibility hook and
; the gown_ab / gown_ae / VSK macros (asm sites of 35 / 46 / 60 until they are ported; the asm freeze keeps them in this file).
%define D3D_STATE_SAVE      0x184E50
%define D3D_AACOPY_SETUP    0x184D80
%define D3D_STATE_RESTORE   0x184FE0
%define D3D_STARTPUSH       0x188660
%define SCREEN_TEX_FN       0x07E790      ; rasterizer_set_texture_target (CX = case)

; D3D's restore 0x184FE0 puts back D3D's LAST shader (dev+0x474), not Halo's current one (word
; 0x1F9128, cached model shaders 10 / 9 / 27 selected with handle 0), and the AA copy's passthrough clobbers hw c0 / c1.
; VSK_KEEP before D3D_STATE_SAVE, VSK_FIX after D3D_STATE_RESTORE (src/gpu_ctx.c gpu_vs_keep / gpu_vs_fix: reselect
; Halo's shader, cache flags of overwritten slots cleared, hw 0 / 1 back). EAX / ECX / EDX and the stack preserved.
; Sites: msaa_resolve, hy_direct, hy_upscale, shot_gpu_copy (gocc_frame_pass / gocc_post call the C side directly).
%macro VSK_KEEP 0
    push    eax
    push    ecx
    push    edx
    push    g_vsk
    call    OCC_gpu_vs_keep
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
%endmacro
%macro VSK_FIX 0
    push    eax
    push    ecx
    push    edx
    push    g_vsk
    call    OCC_gpu_vs_fix
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
%endmacro

; gpu_own.c region begin / end for asm sites (GOWN_B / GOWN_E, 00_header.asm): cdecl C behind a stub that keeps
; EAX / ECX / EDX and EFLAGS (the C side is general-regs-only: no x87 / SSE state touched).
gown_ab:                                  ; [esp + 4] = region; ret 4
    pushfd
    push    eax
    push    ecx
    push    edx
    push    dword [esp + 20]
    call    OCC_gown_begin
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
    popfd
    ret     4
gown_ae:                                  ; [esp + 4] = region, [esp + 8] = classes; ret 8
    pushfd
    push    eax
    push    ecx
    push    edx
    push    dword [esp + 24]
    push    dword [esp + 24]
    call    OCC_gown_end
    add     esp, 8
    pop     edx
    pop     ecx
    pop     eax
    popfd
    ret     8


g_resolve_va          equ OCC_g_resolve_va
g_resolve_push        equ OCC_g_resolve_push
g_resolve_count       equ OCC_g_resolve_count
g_resolve_frame_n     equ OCC_g_resolve_frame_n
g_resolve_last_n      equ OCC_g_resolve_last_n
g_resolve_state       equ OCC_g_resolve_state
g_vsk                 equ OCC_g_vsk
g_aa1x_va             equ OCC_g_aa1x_va
g_aa1x_surf           equ OCC_g_aa1x_surf
g_aa1x_on             equ OCC_g_aa1x_on
g_aa1x_pres           equ OCC_g_aa1x_pres
g_aa1x_pass           equ OCC_g_aa1x_pass
g_aa1x_en             equ OCC_g_aa1x_en
g_aa1p                equ OCC_g_aa1p
resolve_free          equ OCC_resolve_free
aa1x_free             equ OCC_aa1x_free
aa1x_begin            equ OCC_aa1x_begin
aa1x_setup_hook       equ OCC_aa1x_setup_hook
tile1080_apply        equ OCC_tile1080_apply

; MSAA modes: allocate the 1x resolve surface (C, from the fb pool); called after every res_switch, a no-op without MSAA.
resolve_alloc:
    pushad
    push    dword [g_pp + 0x10]
    call    OCC_resolve_alloc
    add     esp, 4
    test    eax, eax                      ; 1 = allocated: the breadcrumb
    jz      .x
    mov     edx, [g_resolve_va]
    mov     ecx, [g_pp + 0x10]
    mov     eax, BC_RESOLVE
    call    bc_add
.x: popad
    ret

; res_switch .ha (every switch): IR mode + MSAA -> the 1x composite surface S, else freed
aa1x_alloc:
    pushad
    push    dword [g_ir]
    call    OCC_aa1x_alloc
    add     esp, 4
    popad
    ret

; present_hook before D3D_PRESENT: targets back (C), only when the composite was begun this frame
aa1x_present:
    cmp     byte [g_aa1x_on], 0
    je      .r
    pushad
    call    OCC_aa1x_present
    popad
.r: ret

; visibility test result / AA samples (call @0x604DA in flare update 0x60460: visibility = passed*255/expected, 'expected' in 1x pixels; with MSAA
; the GPU counts samples, so the count is divided by the sample count): C, gpu_resolve.c vis_result (#404, A2b of #55). The stub passes ESI = test id,
; EAX = expected, &g_wait_run (the meter books the read as a wait there). vis_poll (gm_bsp1e, 40) is called directly: eax / ecx / edx are dead
; at the 0x5D4FB call site and 0x60560 reads no register; C keeps ebx / esi / edi / ebp.
vis_result_hook:
    push    g_wait_run
    push    eax
    push    esi
    call    OCC_vis_result
    add     esp, 12
    ret
vis_poll              equ OCC_vis_poll
g_vis_late            equ OCC_g_vis_late
g_vis_late_l          equ OCC_g_vis_late_l
g_vis_div             equ OCC_g_vis_div
g_vis_force           equ OCC_g_vis_force
g_vis_dbg_exp         equ OCC_g_vis_dbg_exp
g_vis_dbg_raw         equ OCC_g_vis_dbg_raw

; once per frame, before the first 'screen' texture bind: on EVERY screen bind unless nothing was drawn since the last resolve
; (D3D push pointer unchanged); the copy itself is C (gpu_resolve.c msaa_resolve(ms, W, H))
msaa_resolve:
    push    eax
    mov     eax, [D3D_DEV]                ; push buffer write pointer
    cmp     eax, [g_resolve_push]
    pop     eax
    je      .x
    cld
    pushad
    push    dword [g_res_H]
    push    dword [g_res_W]
    push    dword [g_pp + 0x10]
    call    OCC_msaa_resolve
    add     esp, 12
    popad
.x: ret

screen_tex_hook:
    HOOK_ENTER screen_tex_hook
%ifdef TELEM
    call    rt74_tex                      ; render-target map probe (62_telem.asm)
%endif
    cmp     dword [esp + 4], 3            ; stage 0-2 now holds a render target
    jae     .st                           ; (zoom: that row maps an RT, not a mask)
    push    eax
    mov     eax, [esp + 8]
    mov     byte [g_zoom_mask + eax], 0
    pop     eax
.st:test    cx, cx
    jnz     .orig
    cmp     dword [g_resolve_va], 0
    je      .orig
    call    msaa_resolve
.orig:
    push    ecx                           ; displaced: push ecx; push esi; movsx ecx,cx
    push    esi
    movsx   ecx, cx
    HOOK_EXIT screen_tex_hook
    jmp     SCREEN_TEX_FN + 5


; hy_upscale: use the 1x composite this frame? EAX = 1 / 0
aa1x_use:
    xor     eax, eax
    cmp     byte [g_aa1x_en], 0
    je      .r
    cmp     dword [g_aa1x_va], 0
    je      .r
    cmp     dword [g_resolve_va], 0
    je      .r
    cmp     dword [g_hy_tmp], g_resolve_surf
    jne     .r
    inc     eax
.r: ret
