; PART 6  DATA
; Shared data plus the late render-gate helpers (cutscene clamp, scope
; overlay skip) that were written after the data block.
; ############################################################################

; ============================================================================
; DATA SECTION
; ============================================================================

ALIGN 4

; Kernel pointers (resolved at runtime)
ptr_HalWriteSMBusValue:     dd 0
ptr_HalReturnToFirmware:    dd 0
static_patch_mismatches:    dd 0
s_st_bld:                   db '  ', BUILD_TAG, 0

; Widget saved state
saved_bounds_0:             dd 0
saved_bounds_1:             dd 0

; Postgame saved state
postgame_saved_bounds_0:    dd 0
postgame_saved_bounds_1:    dd 0

; Element render saved state (v87)
element_saved_bounds_0:     dd 0
element_saved_bounds_1:     dd 0
element_return_addr:        dd 0
element_return_value:       dd 0

; Meter render saved state (v105)
meter_saved_bounds_0:       dd 0
meter_saved_bounds_1:       dd 0
meter_return_addr:          dd 0
meter_return_value:         dd 0

; Loading screen saved state (v139)
loading_wrapper_ret:        dd 0
loading_saved_bounds_0:     dd 0
loading_saved_bounds_1:     dd 0

; Postgame stats vertex scaling constants
scale_factor:               dd 0x3FC00000   ; 1.5f  (y: H/480)
scale_x:                    dd 0x3FC00000   ; 1.5f  (x: UIw/640)
x_offset:                   dd 0x43200000   ; 160.0f

; Scaled bounds buffer for cinematic titles
scaled_title_bounds:        dd 0, 0

; Loading screen UV scaling constants (v144)
loading_scale:              dd 0x3FC00000   ; 1.5f
loading_x_off:              dd 0x43200000   ; 160.0f

ALIGN 4

; Viewport for scaled widgets: (160, 0, 960, 720) with pillarbox
viewport_scaled:
    dd 160              ; X
    dd 0                ; Y
    dd 960              ; Width
    dd 720              ; Height
    dd 0x00000000       ; MinZ = 0.0f
    dd 0x3F800000       ; MaxZ = 1.0f

; Viewport for sniper scope ticks
viewport_sniper:
    dd 272              ; X
    dd 100              ; Y
    dd 640              ; Width
    dd 480              ; Height
    dd 0x00000000       ; MinZ = 0.0f
    dd 0x3F800000       ; MaxZ = 1.0f

; Viewport for sniper scope numbers - 2px lower
viewport_sniper_numbers:
    dd 272              ; X
    dd 102              ; Y
    dd 640              ; Width
    dd 480              ; Height
    dd 0x00000000       ; MinZ = 0.0f
    dd 0x3F800000       ; MaxZ = 1.0f

; Viewport for loading screen: pillarbox (160, 0, 960, 720)
viewport_loading:
    dd 160              ; X
    dd 0                ; Y
    dd 960              ; Width
    dd 720              ; Height
    dd 0x00000000       ; MinZ = 0.0f
    dd 0x3F800000       ; MaxZ = 1.0f

; Viewport for full backbuffer: (0, 0, 1280, 720)
viewport_full:
    dd 0                ; X
    dd 0                ; Y
    dd 1280             ; Width
    dd 720              ; Height
    dd 0x00000000       ; MinZ = 0.0f
    dd 0x3F800000       ; MaxZ = 1.0f

; 343GS OVERLAY FIX — v256: X=1/2048 off=0.188, Y=1/640 off=-0.02
; ============================================================================
; F*** this stupid cutscene don't want to rewrite did CLAMP inline ugh
; v227 (Vec2/Vec3 at 1/1280, 1/720) → 1.5× enlargement (~960×720)
; Need 2× to fill 1280×720 backbuffer. Double the fake bitmap dims:
;   X: 1/2560
;   Y: 1/1440
; Conditional: [param1+0x23] != 0 → cutscene → override
;              [param1+0x23] == 0 → weapon zoom → skip
; Hook: CALL zoom_geometry at 0x6C7EA
; NOTE (zoom / screen render targets, doc):
;   zoom_geometry (0x6B490) draws the full-screen pass shared by the weapon
;   zoom effect and the 343GS cutscene overlay. Only the cutscene case gets the
;   2x Vec2/Vec3 override here (720p only, g_res_343). The weapon zoom pass and
;   the quarter-size downsample sample the CURRENT back buffer through Halo's
;   'screen' texture (render-target/texture case 0, 0x7E790), i.e. the two
;   frame-parity descriptors at 0x2E359C/0x2E35A0. Their size field is the
;   res site 0x7E7EB and their data pointers are kept valid by
;   sync_screen_alias (PART 3) after every Present. If those go stale
;   (mode switch / triple buffering) the zoom view corrupts and flickers every
;   other frame.
;   Related 720p settings in res_site_table, computed per mode:
;     quarter-size buffer 640x360 quad (0x7D3F3..) + VS half-texel consts
;     (0x7D2EE..), cloak reciprocals (.rdata 0x1F0C10/14), descriptors.
; ============================================================================

%define ZOOM_GEOM_CALL_SITE  0x6C7EA
%define ZOOM_GEOM_FUNC       0x6B490
%define SVSC_FUNC            0x183F90

; --- Wrapper ---
geom_conditional:
    cmp     byte [g_hd], 0                ; stock pass-through in non-HD modes
    jne     .hd
    test    dword [g_cur_ms], 0x3000      ; ... except with MSAA (stock 480P +
    jnz     .hd                           ; MSAA broke the 343GS overlay mapping)
    jmp     ZOOM_GEOM_FUNC
.hd:
    ; all HD modes; Vec2/Vec3 are per mode (res_compute: 0.625/W, 1.125/H =
    ; the V1 720p values 1/2048, 1/640 generalised -> the overlay fills any W x H)
.hd343:
    ; Save return addr + param1 for post-check
    push    eax
    mov     eax, [esp+4]               ; real return address
    mov     [saved_ret_geom], eax
    mov     dword [esp+4], .post_geom
    mov     eax, [esp+8]               ; param1
    mov     [saved_param1], eax
    pop     eax
    jmp     ZOOM_GEOM_FUNC

.post_geom:
    ; Check cutscene flag
    push    eax
    mov     eax, [saved_param1]
    movzx   eax, byte [eax + 0x23]
    test    eax, eax
    pop     eax
    jz      .skip_override

    ; Cutscene → override Vec2/Vec3 with 2× scale
    pushad
    push    2
    push    constants_vec23_2x
    push    -0x4F
    call    SVSC_FUNC
    popad

.skip_override:
    jmp     [saved_ret_geom]

; --- Static data ---
align 4
saved_ret_geom: dd 0
saved_param1:   dd 0

constants_vec23_2x:
    dd 0x3A000000, 0x00000000, 0x00000000, 0x3E408312  ; Vec2: [1/2048, 0, 0, 0.188]
    dd 0x00000000, 0x3ACCCCCD, 0x00000000, 0xBCA3D70A  ; Vec3: [0, 1/640, 0, -0.02]
; ============================================================================
; SCOPE OVERLAY RENDER SKIP (v259)
; ============================================================================
; I hate this index thank god again for Claude to find this crap for me
; ============================================================================

%define RENDER_GATE             0xDB145     ; TEST EAX,EAX / JZ DB327 (8 bytes)
%define RENDER_GATE_CONTINUE    0xDB14D     ; original fall-through
%define RENDER_GATE_SKIP        0xDB327     ; original skip target
%define SKIP_NTH_VALUE          8           ; 8th render call = scope text overlay
%define PLAYER_COUNT_PTR2       0x2FAD20    ; player count for split-screen check

render_skip_gate:
    ; Original: TEST EAX,EAX / JZ RENDER_GATE_SKIP
    test    eax, eax
    jz      .skip
    cmp     byte [g_hd], 0                ; stock pass-through in non-HD modes
    je      .render

    ; Only suppress in split-screen
    push    eax
    mov     eax, [PLAYER_COUNT_PTR2]
    cmp     word [eax + 0x24], 2
    pop     eax
    jl      .render                     ; single-player: always render

    ; Reset counter when all loop indices == 0
    cmp     dword [esp + 0x44], 0
    jne     .no_reset
    cmp     dword [esp + 0x50], 0
    jne     .no_reset
    cmp     dword [esp + 0x58], 0
    jne     .no_reset
    mov     dword [render_skip_counter], 0

.no_reset:
    ; Increment and check
    inc     dword [render_skip_counter]
    cmp     dword [render_skip_counter], SKIP_NTH_VALUE
    je      .skip

.render:
    jmp     RENDER_GATE_CONTINUE

.skip:
    jmp     RENDER_GATE_SKIP

align 4
render_skip_counter: dd 0

; ============================================================================
; END
; ============================================================================

; the C module (src/occ.c), linked at OCC_VA = cave + OCC_OFF
%ifdef DEVFLAV
align 4
%macro DEV_SLOT 1-*
%rep %0
%ifnidni %1, 0
%1: dd 0, 0
%endif
%rotate 1
%endrep
%endmacro
DEV_SLOT DEV_SITES
%endif
asm_end:                                ; h7 build reports OCC_OFF - (asm_end - cave) as the asm room
    times OCC_OFF - ($ - $$) db 0       ; (negative = the asm part grew past OCC_OFF)
    incbin "gen/occ.bin"

; #843 S2 + #889 + #55 Wave 4: shrunk virtual-only BSS at the top of .cave (st_frames..st_lbounds,
; g_ini_buf, st_wbuf, st_text, and lsc_sbuf retired into pure C). Zero emitted bytes; XBE entry
; zero-fills [asm_bss_start, asm_bss_end) at boot. 16-byte aligned for vc_s_buf and occ_xmm.
ASM_BSS_SIZE  equ 16384 + 8192 + (32 + 24 + 68 + (LSC_MK+1)*4 + 32 + 36 + 36)*4 + 9*GM_N*4 + 8
asm_bss_start equ $$ + CAVE_SIZE - ASM_BSS_SIZE
asm_bss_end   equ $$ + CAVE_SIZE
vc_s_buf      equ asm_bss_start                 ; occ_draw.c: 512*8 floats (16384 B, 16-byte aligned)
htab_buf      equ vc_s_buf + 16384              ; occ_level.c: 4096 u16 (8192 B)
occ_xmm       equ htab_buf + 8192               ; 45_occ_glue: 32 dwords (16-byte aligned)
lsc_xmm       equ occ_xmm + 32*4                ; 45_occ_glue: 24 dwords
lsc_cvt       equ lsc_xmm + 24*4                ; 45_occ_glue: 17*4 dwords
lsc_mb        equ lsc_cvt + 17*4*4              ; 45_occ_glue: (LSC_MK+1)*4 dwords
lsc_mrect     equ lsc_mb + (LSC_MK+1)*4*4       ; 45_occ_glue: 8*4 dwords
lsc_pa        equ lsc_mrect + 8*4*4             ; 45_occ_glue: 12*3 dwords
lsc_pb        equ lsc_pa + 12*3*4               ; 45_occ_glue: 12*3 dwords
g_gm_tsc      equ lsc_pb + 12*3*4               ; 49_gpu_markers: 3*GM_N dwords
gt_tsa        equ g_gm_tsc + 3*GM_N*4           ; 49_gpu_markers: GM_N dwords
gt_tsc        equ gt_tsa + GM_N*4               ; 49_gpu_markers: GM_N dwords
gt_wts        equ gt_tsc + GM_N*4               ; 49_gpu_markers: GM_N dwords
g_gm_wts      equ gt_wts + GM_N*4               ; 49_gpu_markers: 3*GM_N dwords
; Compile-time assert g_gm_wts + 3*GM_N*4 + 8 == $$ + CAVE_SIZE (zero bytes emitted)
times (g_gm_wts + 3*GM_N*4 + 8) - ($$ + CAVE_SIZE) db 0
times ($$ + CAVE_SIZE) - (g_gm_wts + 3*GM_N*4 + 8) db 0
