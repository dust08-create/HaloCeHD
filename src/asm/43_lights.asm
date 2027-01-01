; Minimal register-preserving ABI trampolines for fx-owned src/lights.c (#55, #1428).
; All light scissor, cone hull, receiver triangle clip, and multi-rect NV2A
; logic now lives in src/lights.c; sphere_scissor is retired from 45_occ_glue.asm.
; dynamic lights 0x93C00 and specular lights 0x93DD0 call 0x544D0 / 0x547A0
; (stdcall 4: light, radius, ..; EBX = sphere centre).
; ---------------------------------------------------------------------------
%define CAM_MIRROR        0x2FC6EC            ; read by 45_occ_glue.asm
%define D3D_DEV_PTR       0x192390            ; read by 45_occ_glue.asm / 49_gpu_markers.asm
; Live C-owned aliases referenced by 45_occ_glue.asm, 49_gpu_markers.asm, 61_stats.asm
g_lsc_active  equ OCC_g_lsc_active
g_lsc_sc      equ OCC_g_lsc_sc
g_lsc_cov     equ OCC_g_lsc_cov
g_lsc_calls   equ OCC_g_lsc_calls
g_lsc_cone    equ OCC_g_lsc_cone
g_lsc_last_n  equ OCC_g_lsc_last_n
g_lsc_last_c  equ OCC_g_lsc_last_c
g_lsc_last_k  equ OCC_g_lsc_last_k
g_lgt_cur     equ OCC_g_lgt_cur
g_lgt_tn      equ OCC_g_lgt_tn
g_lgt_tc      equ OCC_g_lgt_tc
g_lgt_skipd   equ OCC_g_lgt_skipd
g_lgt_tcyc    equ OCC_g_lgt_tcyc
g_lgt_multi   equ OCC_g_lgt_multi
g_lgt_near    equ OCC_g_lgt_near
g_lgt_last_t  equ OCC_g_lgt_last_t
g_lgt_last_k  equ OCC_g_lgt_last_k
g_lgt_last_us equ OCC_g_lgt_last_us           ; C-owned (src/pf.c)
g_lgt_last_m  equ OCC_g_lgt_last_m
g_lgt_last_n  equ OCC_g_lgt_last_n
lsc_544d0:
    push    dword 0x0544D0
    jmp     lsc_common
lsc_547a0:
    push    dword 0x0547A0
lsc_common:                                   ; [esp] target, [esp+4] ret, args; ebx = centre
    pushad
    call    occ_xsave
    lea     eax, [esp + 40]                   ; args (light, radius, ..)
    push    eax
    push    ebx                               ; centre
    call    OCC_lsc_enter_c                   ; 0 target untouched, 1 skip, 2/3 draw + lsc_done_c
    add     esp, 8
    cmp     eax, 2
    jb      .fin
    call    occ_xrest
    popad
    push    dword [esp + 20]                  ; copy the 4 args
    push    dword [esp + 20]
    push    dword [esp + 20]
    push    dword [esp + 20]
    call    [esp + 16]                        ; target (stdcall, ret 0x10)
    pushad                                    ; g_lgt_cur = 0, radius back, viewport scissor
    call    OCC_lsc_done_c                    ; (integer-only C: xmm untouched)
    popad
    add     esp, 4                            ; drop target
    ret     16
.fin:cmp     eax, 1                           ; flags survive occ_xrest / popad
    call    occ_xrest
    popad
    je      .sk
    ret                                       ; -> target, untouched
.sk:add     esp, 4                            ; drop target
    ret     16
; lgt_rdraw: a receiver draw (0x7A3D0 args, eax = triangles) of a scissored
; light (g_lgt_cur = 1; rd_any jumps here). All clip/multi-rect logic is C.
lgt_rdraw:
    pushad
    call    occ_xsave
    push    esp                               ; pushad frame (eax, args)
    call    OCC_lgt_rdraw_enter_c             ; 0 draw (o3_sub), 1 skip
    add     esp, 4
    cmp     eax, 1
    call    occ_xrest
    popad
    je      .sk
    jmp     0x07A3D0
.sk:ret     0xC                               ; nothing inside the volume: skip
rd_any:
    cmp     byte [g_lgt_cur], 0
    je      0x07A3D0
    jmp     lgt_rdraw                         ; light-only receiver clip (43_lights)
; scis_n : EAX = rect count (0 = viewport), EDX = rects.
scis_n:
    pushad
    push    edx
    push    eax
    call    OCC_scis_n_c
    add     esp, 8
    popad
    ret

; ---------------------------------------------------------------------------
