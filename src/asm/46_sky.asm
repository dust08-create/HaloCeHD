; SKY TILES (#473, D-arch-157) + LATE SKYBOX EARLY-Z (#1192):
; render_sky 0x17FCC0 draws the sky model (CALL 0xA26B0 @0x18014C, stdcall 11 args).
; With #1192 (g_late_sky = 1, default ON), Phase 1 at gm_sky runs 0x17FCC0 for sky
; animation & sky lights (0x091BE0) and defers 0xA26B0; Phase 2 at gm_bsp1e (after
; opaque OBJ 0x05B760 + BSP1 0x054740, before flares/gm_trs/weather/transparents)
; draws 0xA26B0 with Viewport MinZ=MaxZ=1.0f and ZENABLE=1, ZWRITE=0, ZFUNC=LESSEQUAL
; so NV2A Early-Z rejects all opaque-covered pixels while preserving CPU sky-tile
; skip/scissor from OCC_occ_sky_get (src/occ_tests.c):
;   0     -> skip sky draw entirely;
;   1..8  -> draw sky scissored to the culler's hardware scissor windows;
;   < 0   -> full draw (mostly open, hybrid fallback, or culler inactive).
; ---------------------------------------------------------------------------
POPT_SKY    equ 0x04
g_late_sky  equ OCC_g_late_sky                ; runtime A/B toggle (1 = late sky Early-Z, 0 = stock early)

; CALL 0xA26B0 @0x18014C (sky model draw): defer / skip / scissor / late-full / stock
sky_draw_hook:
    cmp     byte [OCC_g_late_sky_mode], 1     ; LSKY_DEFER: Phase 1 early pass (lights/anim done, defer GPU draw)
    je      .defer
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
    jl      .stock                            ; mostly open / fallback: full draw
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
.ps:cmp     byte [OCC_g_late_sky_mode], 2     ; LSKY_DRAW: clamp viewport Z to [1,1] BEFORE SetScissors
    jne     .ps_scis
    call    OCC_late_sky_vp_push              ; no-sse/no-mmx; SetViewport resets scissors, so do it first
.ps_scis:
    push    occ_sky_rc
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
    cmp     byte [OCC_g_late_sky_mode], 2
    jne     .ps_unscis
    call    OCC_late_sky_vp_pop               ; restore [MinZ, MaxZ] BEFORE scis_n rewrites all 8 windows
.ps_unscis:
    xor     eax, eax
    call    scis_n                            ; back to the viewport, windows reset
    popad
    ret     0x2C
.stock:
    cmp     byte [OCC_g_late_sky_mode], 2     ; LSKY_DRAW: full viewport clamped to Z=[1,1]
    jne     .stock_raw
    pushad
    call    OCC_late_sky_vp_push
    popad
%rep 11
    push    dword [esp + 44]
%endrep
    call    0x0A26B0
    pushad
    call    OCC_late_sky_vp_pop
    popad
    ret     0x2C
.stock_raw:
    jmp     0x0A26B0                          ; stock
.skip:
    inc     dword [g_sky_skipped]
.defer:
    ret     0x2C

; #1192 Phase 1 wrapper called from gm_sky (40_gpu_timing.asm) in place of 0x17FCC0.
; Runs stock 0x17FCC0 (sky anim + sky lights 0x091BE0), deferring only 0x0A26B0 when gated ON.
late_sky_early_wrap:
    call    OCC_late_sky_begin_early
    call    0x17FCC0
    call    OCC_late_sky_end_early
    ret

; #1192 Phase 2 entry called from gm_bsp1e (40_gpu_timing.asm) right after opaque OBJ + BSP1.
; Preserves all GP registers; no-op (single byte check) when bypassed/indoor/mirror/off.
late_sky_draw:
    cmp     byte [OCC_g_late_sky_pend], 0
    je      .done
    pushad
    call    OCC_late_sky_begin_late
    test    eax, eax
    jz      .pop
    call    0x17FCC0
    call    OCC_late_sky_end_late
.pop:
    popad
.done:
    ret

; #1192 sky Z-state hook replacing CALL 0x182D50 (stdcall D3DDevice_SetRenderState_ZEnable(0))
; at the 3 sky-flag (&8) draw sites: 0x066891, 0x06F8B1, 0x070315.
; During LSKY_DRAW (mode == 2): forces ZENABLE=TRUE, ZWRITEENABLE=FALSE, ZFUNC=LESSEQUAL (0x203)
; and keeps D3D shadows [0x18F480]/[0x18F464] coherent; otherwise tail-jumps to stock 0x182D50.
sky_zenable_hook:
    cmp     byte [OCC_g_late_sky_mode], 2
    jne     .stock
    push    dword 1
    call    0x182D50                          ; D3DDevice_SetRenderState_ZEnable(TRUE)
    xor     edx, edx
    mov     ecx, 0x4035C                      ; NV097_SET_DEPTH_MASK (ZWRITEENABLE = FALSE)
    mov     dword [0x18F480], edx             ; D3DRS_ZWRITEENABLE shadow = 0
    call    0x1820A0                          ; D3DDevice_SetRenderState_Simple(ecx, edx)
    mov     edx, 0x203                        ; D3DCMP_LESSEQUAL
    mov     ecx, 0x40354                      ; NV097_SET_DEPTH_FUNC (ZFUNC = LESSEQUAL)
    mov     dword [0x18F464], edx             ; D3DRS_ZFUNC shadow = 0x203
    call    0x1820A0                          ; D3DDevice_SetRenderState_Simple(ecx, edx)
    ret     4
.stock:
    jmp     0x182D50

ALIGN 4
occ_sky_rc:      times 8 * 4 dd 0             ; CPU sky rects (D3DRECT x 8)
occ_sky_res:     dd 0
g_sky_skipped:   dd 0                         ; skipped / scissored draws this frame
g_sky_scissored: dd 0
g_sky_last_s:    dd 0
g_sky_last_c:    dd 0
ALIGN 4

; ---------------------------------------------------------------------------
