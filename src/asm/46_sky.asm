; LATE SKYBOX EARLY-Z (#1192, #1259):
; render_sky 0x17FCC0 draws the sky model (CALL 0xA26B0 @0x18014C, stdcall 11 args).
; With #1192 (g_late_sky = 1, default ON), Phase 1 at gm_sky runs 0x17FCC0 for sky
; animation & sky lights (0x091BE0) and defers 0xA26B0; Phase 2 at gm_bsp1e (after
; opaque OBJ 0x05B760 + BSP1 0x054740, before flares/gm_trs/weather/transparents)
; draws 0xA26B0 with Z_clip == W_clip (Z=1.0) and ZENABLE=1, ZWRITE=0, ZFUNC=LESSEQUAL
; so NV2A Early-Z rejects all opaque-covered pixels in hardware.
; CPU-tiled sky scissor (#473) is retired (#1259); gown_clrfix keeps NV2A tiled color clear.
; ---------------------------------------------------------------------------
g_late_sky  equ OCC_g_late_sky                ; runtime A/B toggle (1 = late sky Early-Z, 0 = stock early)

; CALL 0xA26B0 @0x18014C (sky model draw): defer / late-Z-clamped / stock
sky_draw_hook:
    cmp     byte [OCC_g_late_sky_mode], 1     ; LSKY_DEFER: Phase 1 early pass (lights/anim done, defer GPU draw)
    je      .defer
    cmp     byte [OCC_g_late_sky_mode], 2     ; LSKY_DRAW: Phase 2 late pass with Z_clip == W_clip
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
.defer:
    mov     byte [OCC_g_late_sky_drawn], 1    ; #1287 B2: skybox actually deferred this window
    ret     0x2C

; #1192 Phase 1 wrapper called from gm_sky (40_gpu_timing.asm) in place of 0x17FCC0.
; Runs stock 0x17FCC0 (sky anim + sky lights 0x091BE0), deferring only 0x0A26B0 when gated ON.
late_sky_early_wrap:
    call    OCC_late_sky_begin_early
    call    0x17FCC0
    call    OCC_late_sky_end_early
    call    clr_fix                           ; #1287 B2: skip clear if skybox deferred, else occ_clear_tiles
    ret

; #1192 Phase 2 entry called from gm_bsp1e (40_gpu_timing.asm) right after opaque OBJ + BSP1.
; Preserves all GP registers; no-op (single byte check) when bypassed/indoor/mirror/off.
late_sky_draw:
    cmp     byte [OCC_g_late_sky_drawn], 0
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

; ---------------------------------------------------------------------------
