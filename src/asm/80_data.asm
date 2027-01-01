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
ptr_MmAllocateContiguous:   dd 0
ptr_HalReturnToFirmware:    dd 0
ptr_MmQueryStatistics:      dd 0
static_patch_mismatches:    dd 0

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

; Sniper e20a0 (scope meters) wrapper state (#35)
e20a0_return_addr:          dd 0
e20a0_return_value:         dd 0
g_sniper_scope_frame:        db 0, 0, 0, 0     ; #35: scope overlay drawn this window (cleared per window and in present_hook)
g_zoom_scope_win:            db 0, 0, 0, 0     ; #35: weapon zoom_geometry ran this window (cleared with g_sniper_scope_frame)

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
    push    eax                           ; #35: publish param1 (the zoom/screen-effect struct) for
    mov     eax, [esp + 8]                ; zoom_scale_c, which reads each mask stage's bitmap
    mov     [OCC_g_zoom_param1], eax      ; flags (linear masks carry c0 == 1.0, not 1/size)
    pop     eax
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
    mov     dword [OCC_g_zoom_param1], 0  ; #35: param1 is only live inside zoom_geometry (never stale)
    ; Check cutscene flag
    push    eax
    mov     eax, [saved_param1]
    movzx   eax, byte [eax + 0x23]
    test    eax, eax
    pop     eax
    jnz     .cutscene_override
    mov     byte [g_zoom_scope_win], 1
    jmp     .skip_override
.cutscene_override:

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
    jl      .sp_render                  ; single-player: always render (scale zoomed scope overlays)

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
    jmp     .render

.sp_render:
    ; #35: zoomed weapon HUD crosshair overlays (0xDAC60: crosshair_type [esp+0x4C]==1
    ; or overlay flag byte [ebp+0x48]&0x04 show_on_zoomed — sniper black inner brackets,
    ; 2x/8x zoom text, and TARGET DISTANCE/ELEVATION labels) read window_rect 0x2FEBBC
    ; at 0xDB249 and draw via 0xE1590 @0xDB322. Push exact 640x480 bounds + viewport_sniper
    ; here; xhair_e1590_wrapper pops right after 0xE1590 (every path from 0xDB14D reaches 0xDB322).
    cmp     word [esp + 0x4C], 1
    je      .sp_push
    test    byte [ebp + 0x48], 4
    jz      .render
.sp_push:
    pushad
    call    OCC_zoom_hud_push
    push    viewport_sniper
    mov     eax, D3D_SetViewport
    call    eax
    mov     byte [g_xhair_pushed], 1
    popad

.render:
    jmp     RENDER_GATE_CONTINUE

.skip:
    jmp     RENDER_GATE_SKIP

xhair_e1590_wrapper:
    cmp     byte [g_xhair_pushed], 0
    je      .orig
    mov     byte [g_xhair_pushed], 0
    mov     [xhair_save_eax], eax         ; 0xE1590 takes UV rect ptr in EAX (+ __fastcall ECX/EDX, ret 0x1C)
    pop     eax
    mov     [xhair_ret_addr], eax
    mov     eax, [xhair_save_eax]
    call    dword [xhair_fn_ptr]          ; callee pops 0x1C bytes
    pushad
    call    OCC_zoom_hud_pop
    push    dword [hud_vp_restore]
    mov     eax, D3D_SetViewport
    call    eax
    popad
    jmp     [xhair_ret_addr]
.orig:
    jmp     dword [xhair_fn_ptr]

align 4
render_skip_counter: dd 0
xhair_save_eax:      dd 0
xhair_ret_addr:      dd 0
xhair_fn_ptr:        dd 0x000E1590
g_xhair_pushed:      db 0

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
