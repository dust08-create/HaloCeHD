; ############################################################################
; PART 4B  GEAA V1 (SEAM) GLUE HOOKS (#1507)
; Minimal pure-GEAA ASM trampolines (zero occlusion culler code):
;   - seam_bsp_stub : switch_bsp tail -> OCC_seam_bsp_loaded
;   - geaa_bsp_walk : BSP1 surface-range walk (0x54010 -> OCC_geaa_bsp_cb_c) when GEAA on
;   - mdl_ctx       : capture active model context pointer for part_wrap / fx_sub
;   - obj_wrap      : ip_mark (interpolation seen table) + g_sem_datum + g_in_obj bracket
;   - fp_wpn/fp_arm : first-person weapon/arms bracket (g_fp_src = 1/2) when GEAA on
;   - part_wrap     : opaque model / FP part recording -> OCC_seam_rec_part / OCC_seam_rec_fp
;   - fx_sub        : transparent model part recording -> OCC_seam_rec_tr
; ############################################################################

; switch_bsp success tail (patch 0x58DB0 / d32 0x58DB1): preserves displaced store & all state
seam_bsp_stub:
    mov     [0x2E36BF], al
    pushfd
    cmp     byte [OCC_g_seam_menu], 0
    je      .x
    pushad
    sub     esp, 108
    fnsave  [esp]
    cld
    call    occ_xsave
    call    OCC_seam_bsp_loaded
    call    occ_xrest
    frstor  [esp]
    add     esp, 108
    popad
.x: popfd
    ret

; geaa_bsp_walk: called from gm_bsp1 (after stock 0x542F0 collected BSP1 surfaces) when GEAA is on
geaa_bsp_walk:
    cmp     byte [OCC_g_seam_on], 0
    je      .x
    pushfd
    pushad
    cld
    mov     ecx, 0x38BE14
    mov     eax, [0x38BE10]
    push    0
    push    geaa_nop
    push    geaa_bsp_cb
    push    geaa_nop
    push    dword [0x2D2B84]
    call    0x054010
    popad
    popfd
.x: ret

ALIGN 4
geaa_nop:
    ret

geaa_bsp_cb:                                  ; stdcall (list id, first, count, desc), ECX shader
    pushad                                    ; [esp+36] id, +40 first, +44 count, +48 desc
    call    occ_xsave
    push    ecx                               ; shader
    push    dword [esp + 52]                  ; desc, count, first, id (each push moves esp by 4)
    push    dword [esp + 52]
    push    dword [esp + 52]
    push    dword [esp + 52]
    call    OCC_geaa_bsp_cb_c
    add     esp, 20
    call    occ_xrest
    popad
    ret     0x10

; ip_mark: render list entry -> interpolation 'seen' table (ip_seen / ip_frame)
ip_mark:
    push    eax
    push    edx
    mov     edx, [OCC_ip_seen]
    test    edx, edx
    jz      .x
    mov     eax, ebp
    imul    eax, eax, 0x9E3779B1
    shr     eax, 32 - 11
    mov     [edx + eax * 8], ebp
    push    dword [OCC_ip_frame]
    pop     dword [edx + eax * 8 + 4]
.x: pop     edx
    pop     eax
    ret

; obj_wrap: CALL 0x5B190 @0x5B6F6 (render_objects draw entry)
obj_wrap:
    call    ip_mark
    mov     [OCC_g_sem_datum], ebp
    push    dword [esp + 4]
    mov     byte [g_in_obj], 1
    call    0x05B190
    mov     byte [g_in_obj], 0
    ret     4

; mdl_ctx: CALL 0xA2380 @0xA2963 (capture model render context pointer)
mdl_ctx:
    push    eax
    mov     eax, [esp + 16]
    mov     [g_mdl_ctx], eax
    pop     eax
    jmp     0x0A2380

; fp_wpn / fp_arm: CALL 0xA26B0 @0xD8DFA / @0xD8E6C (first-person weapon / arms render_model)
fp_wpn:
    cmp     byte [OCC_g_seam_on], 0
    je      0x0A26B0
    mov     byte [g_fp_src], 1
    jmp     fp_fwd
fp_arm:
    cmp     byte [OCC_g_seam_on], 0
    je      0x0A26B0
    mov     byte [g_fp_src], 2
fp_fwd:
%rep 11
    push    dword [esp + 44]
%endrep
    call    0x0A26B0
    mov     byte [g_fp_src], 0
    ret     0x2C

; part_wrap: CALL 0x70110 @0xA25EF (opaque model part draw) -> record for GEAA when on
part_wrap:
    cmp     byte [OCC_g_seam_on], 0
    je      0x070110
    cmp     byte [g_in_obj], 0
    jne     .obj
    cmp     byte [g_fp_src], 0
    je      0x070110
    pushad
    call    occ_xsave
    movzx   eax, byte [g_fp_src]
    push    eax                               ; src: 1 weapon, 2 arms
    push    dword [esp + 40]                  ; arg 1: shader
    mov     eax, [esp + 52]                   ; arg 3: part + 0x44
    sub     eax, 0x44
    push    eax
    push    dword [g_mdl_ctx]
    call    OCC_seam_rec_fp
    add     esp, 16
    call    occ_xrest
    popad
    jmp     0x070110
.obj:
    pushad
    call    occ_xsave
    push    dword [esp + 36]                  ; arg 1: shader
    mov     eax, [esp + 48]                   ; arg 3: part + 0x44
    sub     eax, 0x44
    push    eax
    push    dword [g_mdl_ctx]
    call    OCC_seam_rec_part
    add     esp, 12
    call    occ_xrest
    popad
    jmp     0x070110

; fx_sub: CALL 0x6EFC0 @0xA2509 (transparent model part submit) -> record for GEAA when on
fx_sub:
    push    edx
    mov     edx, [esp + 16]                   ; arg 3 = part + 0x44
    mov     [fxs_part], edx
    pop     edx
%rep 8
    push    dword [esp + 32]
%endrep
    call    0x06EFC0
    cmp     byte [OCC_g_seam_on], 0
    je      .x
    pushad
    call    occ_xsave
    movzx   ecx, word [g_in_obj]              ; g_in_obj | g_fp_src << 8 (adjacent bytes)
    push    ecx
    push    dword [esp + 40]                  ; arg 1: shader
    push    dword [fxs_part]                  ; part + 0x44
    push    dword [g_mdl_ctx]
    call    OCC_seam_rec_tr
    add     esp, 16
    call    occ_xrest
    popad
.x: ret     0x20

ALIGN 4
g_mdl_ctx:   dd 0
fxs_part:    dd 0
g_in_obj:    db 0                             ; keep adjacent to g_fp_src (fx_sub loads word [g_in_obj])
g_fp_src:    db 0
ALIGN 4
