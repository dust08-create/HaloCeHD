; SKY TILES (#473, D-arch-157): render_sky 0x17FCC0 draws the sky model
; (CALL 0xA26B0 @0x18014C, stdcall 11 args, no Z write) over the whole window.
; Driven solely by the CPU occlusion culler's tile buffer (OCC_occ_sky_get in
; src/occ_tests.c; legacy A4 GPU visibility-query grid removed in #473):
;   0     -> skip sky draw entirely;
;   1..8  -> draw sky scissored to the culler's hardware scissor windows;
;   < 0   -> stock full draw (mostly open, hybrid fallback, or culler inactive).
; ---------------------------------------------------------------------------
POPT_SKY    equ 0x04

; CALL 0xA26B0 @0x18014C (sky model draw): skip / scissor / stock
sky_draw_hook:
    cmp     dword [OCC_occ_valid], 0          ; CPU sky tiles (this frame, exact)
    je      .stock
    cmp     byte [g_occ_on], 2
    jb      .stock
    test    byte [g_popts_eff], POPT_SKY
    jz      .stock
    pushad
    call    occ_xsave
    mov     eax, [D3D_DEV_PTR]
    add     eax, 0xB00
    push    occ_sky_rc
    push    eax
    call    OCC_occ_sky_get
    add     esp, 8
    call    occ_xrest
    mov     [occ_sky_res], eax                ; NOT in EAX - 0xA26B0 takes
    popad                                     ; EAX (and ECX) as inputs (crash 0xB5B7D)
    cmp     dword [occ_sky_res], 0
    je      .skip                             ; no open texel: no sky this frame
    jl      .stock                            ; mostly open / fallback: full stock draw
    pushad
    mov     ebx, [occ_sky_res]                ; pad to the 8 hardware windows with rect 0
.pd:cmp     ebx, 8
    jae     .ps
    mov     edi, ebx
    shl     edi, 4
    add     edi, occ_sky_rc
    mov     esi, occ_sky_rc
    mov     ecx, 4
    rep     movsd
    inc     ebx
    jmp     .pd
.ps:push    occ_sky_rc
    push    0                                 ; inclusive
    push    8
    call    D3D_SetScissors
    mov     byte [lsc_mused], 1               ; scis_n rewrites all 8 windows afterwards
    inc     dword [g_sky_scissored]
    popad
%rep 11
    push    dword [esp + 44]
%endrep
    call    0x0A26B0
    pushad
    xor     eax, eax
    call    scis_n                            ; back to the viewport, windows reset
    popad
    ret     0x2C
.stock:
    jmp     0x0A26B0                          ; stock
.skip:
    inc     dword [g_sky_skipped]
    ret     0x2C

ALIGN 4
occ_sky_rc:      times 8 * 4 dd 0             ; CPU sky rects (D3DRECT x 8)
occ_sky_res:     dd 0
g_sky_skipped:   dd 0                         ; skipped / scissored draws this frame
g_sky_scissored: dd 0
g_sky_last_s:    dd 0
g_sky_last_c:    dd 0
ALIGN 4

; ---------------------------------------------------------------------------
