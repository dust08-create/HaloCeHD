; A1: scissor the dynamic light passes. The decision logic is C now
; (src/lights.c, #55), which also owns the light state; the equ aliases below
; keep the old names for the other asm users (42 governor glue, 45
; sphere_scissor, 46 sky, 49 markers). These are only the entry stubs:
; preserve every general register, bracket the float C phases with
; occ_xsave/occ_xrest, make the sphere_scissor call, tail-call the target.
; dynamic lights 0x93C00 and specular lights 0x93DD0 call 0x544D0 / 0x547A0
; (stdcall 4: light, radius, ..; EBX = sphere centre).
; ---------------------------------------------------------------------------
POPT_LSC    equ 0x02
POPT_CONE   equ 0x10                          ; spot lights bounded by their cone
                                              ; Bit 0x20 is unused
POPT_LTRI   equ 0x40                          ; light receivers triangle-clipped
POPT_GOV    equ 0x80                          ; frame-rate governor (radius; no spec skip)
%define CAM_POS           0x2FC6C8            ; window params: rasterizer camera
%define CAM_FWD           0x2FC6D4
%define CAM_UP            0x2FC6E0
%define CAM_MIRROR        0x2FC6EC
%define FR_VERTS          0x2FC7FC            ; frustum world_vertices[5]
%define D3D_DEV_PTR       0x192390
%define D3D_SetScissors   0x181D50            ; stdcall(count, exclusive, rects)
; C-owned state (src/lights.c)
g_popts_eff   equ OCC_g_popts_eff
g_gov_lv      equ OCC_g_gov_lv
g_gov_rs      equ OCC_g_gov_rs
gov_clip_budget equ OCC_gov_clip_budget
g_clip_frame  equ OCC_g_clip_frame
g_cpu_bound   equ OCC_g_cpu_bound
lsc_cone_e    equ OCC_lsc_cone_e
lsc_tidx      equ OCC_lsc_tidx
lsc_tn        equ OCC_lsc_tn
lsc_tvb       equ OCC_lsc_tvb
lsc_tstr      equ OCC_lsc_tstr
lsc_tskip     equ OCC_lsc_tskip
lsc_tcur      equ OCC_lsc_tcur
lsc_omni      equ OCC_lsc_omni
lsc_rent      equ OCC_lsc_rent
lsc_rsave     equ OCC_lsc_rsave
g_lgt_nst     equ OCC_g_lgt_nst
lsc_mused     equ OCC_lsc_mused
g_lgt_cur     equ OCC_g_lgt_cur
g_lgt_live    equ OCC_g_lgt_live
g_lgt_near    equ OCC_g_lgt_near
lsc_lst       equ OCC_lsc_lst
lsc_ltab      equ OCC_lsc_ltab
lsc_lc        equ OCC_lsc_lc
lsc_lr        equ OCC_lsc_lr
lsc_ck0       equ OCC_lsc_ck0
lsc_csin      equ OCC_lsc_csin
g_lgt_tn      equ OCC_g_lgt_tn
g_lgt_skipd   equ OCC_g_lgt_skipd
g_lgt_tcyc    equ OCC_g_lgt_tcyc
lsc_vact      equ OCC_lsc_vact
lsc_oact      equ OCC_lsc_oact
lsc_vrect     equ OCC_lsc_vrect
lsc_t0        equ OCC_lsc_t0
lsc_box       equ OCC_lsc_box
lsc_cu        equ OCC_lsc_cu
lsc_cv        equ OCC_lsc_cv
g_lsc_cone    equ OCC_g_lsc_cone
lsc_rect      equ OCC_lsc_rect
g_lsc_active  equ OCC_g_lsc_active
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
    call    OCC_lsc_pre_c                     ; 0 target untouched, 1 skip, 2 scissored draw, 3 full-vp + lsc_done_c
    add     esp, 8
    cmp     eax, 2
    jb      .fin
    ja      .draw                             ; #42: near-bypass keeps governor radius shrink & restores in lsc_done_c
    mov     esi, ebx                          ; sphere_scissor: esi = centre,
    mov     eax, [esp + 44]                   ; eax = radius bits (arg2, after pushad)
    call    sphere_scissor
    call    OCC_lsc_post_c
.draw:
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
.fin:cmp     eax, 1                            ; flags survive occ_xrest / popad
    call    occ_xrest
    popad
    je      .sk
    ret                                       ; -> target, untouched
.sk:add     esp, 4                            ; drop target
    ret     16
; lgt_rdraw: a receiver draw (0x7A3D0 args, eax = triangles) of a scissored
; light (g_lgt_cur = 1; rd_any jumps here). C decides skip / volume rect /
; per-draw triangle rect; the stub runs sphere_scissor mode 4 between phases.
lgt_rdraw:
    pushad
    call    occ_xsave
    push    esp                               ; pushad frame (eax, args)
    call    OCC_lgt_rdraw_c                   ; 0 draw, 1 skip, 2 triangle clip first
    add     esp, 4
    cmp     eax, 2
    jne     .fin
    mov     esi, lsc_lst                      ; clip volume
    mov     eax, [OCC_lsc_tstr]               ; (the asm held the stride in eax here)
    call    sphere_scissor
    call    OCC_lgt_rdraw_post_c
.fin:cmp     eax, 1
    call    occ_xrest
    popad
    je      .sk
    jmp     o3_sub
.sk:ret     0xC                               ; nothing inside the volume: skip
; scis_n : EAX = rect count (0 = viewport), EDX = rects. Logic in C
; (scis_n_c, integer-only); preserve every general register as before.
scis_n:
    pushad
    push    edx
    push    eax
    call    OCC_scis_n_c
    add     esp, 8
    popad
    ret

; ---------------------------------------------------------------------------
