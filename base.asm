; ============================================================================
;
; Version:base v1 release cand v3
; ============================================================================


BITS 32
ORG 0x3B5000

; ============================================================================
; CONSTANTS
; ============================================================================

; Xbox Kernel
%define KERNEL_BASE             0x80010000
%define ORDINAL_HalWriteSMBusValue      0x32
%define ORDINAL_MmAllocateContiguous    0xA6
%define ORDINAL_MmQueryStatistics       0x31

; Memory Expansion
%define ALLOC_SIZE              0x01600000
%define ALLOC_ALIGN             0x07FFFFFF
%define ALLOC_TYPE              0x00001000
%define ALLOC_PROTECT           0x00000404
%define MEM_LIMIT_SIGNATURE     0x00003FDF
%define MEM_LIMIT_PATCHED       0x00007FCF

; LED Colors 
%define LED_RED                 0xF0    ; solid red
%define LED_ORANGE              0xFF    ; solid orange (red+green)
%define LED_GREEN               0x0F    ; solid green
%define LED_OFF                 0x00    ; off
%define LED_BLINK_RED           0xA0    ; fast red blink
%define LED_BLINK_GREEN         0x0A    ; fast green blink
%define LED_BLINK_ORANGE        0xAA    ; fast orange blink
%define LED_SLOW_RED            0xC0    ; slow red blink
%define LED_SLOW_GREEN          0x0C    ; slow green blink
%define LED_ALT_RG              0xA5    ; alternating red-green

; Screen Values
%define BOUNDS_640x480          0x028001E0

; Game Addresses
%define g_screen_bounds_0       0x2FC6F4
%define g_screen_bounds_1       0x2FC6F8
%define g_texture_cache_base    0x2E2D1C

; D3D Functions
%define D3D_SetViewport         0x1817F0
%define d3d_draw_textured_quad  0x697C0

; Loading Screen Addresses
%define loading_texture_setup   0x0D4670   ; creates texture + RLE decompress
%define update_loading_screen   0x0D5120   ; called each frame during loading
%define g_loading_texture       0x2E40B8   ; pointer to loading screen texture
%define LOADING_CALL_SITE       0x0D490F   ; CALL loading_texture_setup in ui_rasterizer_init
%define LOADING_WRAPPER_SITE    0x05D30B   ; CALL update_loading_screen
%define D3D_LockRect            0x184BB0   ; D3DTexture_LockRect
%define SWEEP_UV_HELPER         0x0D3EE0   ; sweep texture coordinate helper
%define SWEEP_UV_CONTINUE       0x0D3EE6   ; after displaced 6-byte instruction
%define SetVertexData2f         0x184540   ; D3DDevice_SetVertexData2f

; Game Functions
%define widget_render_all       0x0D35A0

; Patch Targets
%define PATCH_MEM_HANDLER       0x15674
%define PATCH_MEM_ALLOC         0x56965
%define PATCH_ORIG_INIT         0x56960
%define HOOK_WIDGET             0x5D8D0

; Text UV Inset Hook
%define TEXT_GLYPH_CALL         0x5E964

; Widget Text Element Dimension Patches (v64)
%define WIDGET_TEXT_WIDTH       0xC61F4
%define WIDGET_TEXT_HEIGHT      0xC620D

; Cinematic Title Hook (v65j)
%define CINEMATIC_TITLE_HOOK    0x11A868
%define CINEMATIC_TITLE_AFTER   0x11A86F
%define TEXT_RENDER_STRING      0x5EAA0

; Split Screen Divider Patch (v66b)
%define SPLITSCREEN_DIVIDER_PATCH   0xD6A7A

; Element Render Hook (v87)
%define ELEMENT_RENDER_CALL     0xDBE9F
%define HUD_ELEMENT_RENDER      0x0E1830

; Meter/Number Render Hook (v105)
%define METER_RENDER_CALL_1     0xDC011
%define METER_RENDER_CALL_2     0xDC0F0
%define HUD_BITMAP_RENDER       0x0E1A60

; Return Addresses
%define RETURN_WIDGET_HOOK      0x05D8DD

; ============================================================================
; ENTRY POINT - on init from single hook
; ============================================================================

kernel_init:
    pushad
    pushfd
    
    ; Step 1: Resolve kernel exports
    call    resolve_kernel_exports
    
    ; Step 2: LED Red - Starting
    push    LED_RED
    call    set_led_color
    
    ; Step 3: Install memory handler patch
    push    LED_ORANGE
    call    set_led_color
    call    install_mem_handler_patch
    
    ; Step 4: Patch memory limit signature
    push    LED_BLINK_ORANGE
    call    set_led_color
    call    patch_mem_limit_signature
    
    ; Step 5: Install memory allocator hook
    push    LED_SLOW_RED
    call    set_led_color
    call    install_mem_alloc_hook
    
    ; Step 6: Install cold boot handler
    call    install_cold_boot_handler
    
    ; Step 7: Install Widget scaling hook
    call    install_widget_hook
    
    ; Step 8: Install Text UV Inset hook
    call    install_text_uv_hook
    
    ; Step 9: Install render_quad_generic hook
    call    install_render_quad_hook
    
    ; Step 10: Install postgame text hook
    call    install_postgame_text_hook
    
    ; Step 11: Patch widget_render_text_element dimensions
    call    patch_widget_text_dimensions
    
    ; Step 12: Install cinematic title hook
    call    install_cinematic_title_hook
    
    ; Step 13: Disable split screen dividers
    call    patch_splitscreen_dividers
    
    ; Step 14: Install sniper scope fix hook
    call    install_element_hook
    
    ; Step 14b: Suppress scope text/numbers in split-screen
    call    install_scope_text_suppress
    
    ; Step 15: Install meter/number render hook
    call    install_meter_hook
    
    ; Step 16: Install loading screen hooks (v139)
    call    install_loading_hook
    
    ; Step 17: Conditional Vec2/Vec3 2x (v256)
    call    install_geometry_wrapper

    ; v259: scope overlay render skip
    call    install_render_skip_hook
    
    ; Step 18: LED Green - Success
    push    LED_GREEN
    call    set_led_color
    
    popfd
    popad
    
    ; Call original init function and return
    call    PATCH_ORIG_INIT
    ret

set_led_color:
    push    ebp
    mov     ebp, esp
    push    eax
    push    dword [ebp+8]
    push    0
    push    8
    push    0x20
    call    [ptr_HalWriteSMBusValue]
    push    1
    push    0
    push    7
    push    0x20
    call    [ptr_HalWriteSMBusValue]
    pop     eax
    pop     ebp
    ret     4

resolve_kernel_exports:
    push    esi
    push    ebx
    push    ecx
    push    edx
    mov     esi, KERNEL_BASE
    mov     eax, [esi + 0x3C]
    mov     ebx, [esi + eax + 0x78]
    add     ebx, esi
    mov     edx, [ebx + 0x1C]
    add     edx, esi
    ; HalWriteSMBusValue (ordinal 0x32 = 50)
    mov     ecx, ORDINAL_HalWriteSMBusValue
    sub     ecx, [ebx + 0x10]
    mov     eax, [edx + ecx*4]
    add     eax, esi
    mov     [ptr_HalWriteSMBusValue], eax
    ; MmAllocateContiguousMemoryEx (ordinal 0xA6 = 166)
    mov     ecx, ORDINAL_MmAllocateContiguous
    sub     ecx, [ebx + 0x10]
    mov     eax, [edx + ecx*4]
    add     eax, esi
    mov     [ptr_MmAllocateContiguous], eax
    ; MmQueryStatistics (ordinal 0x31 = 49)
    mov     ecx, ORDINAL_MmQueryStatistics
    sub     ecx, [ebx + 0x10]
    mov     eax, [edx + ecx*4]
    add     eax, esi
    mov     [ptr_MmQueryStatistics], eax
    pop     edx
    pop     ecx
    pop     ebx
    pop     esi
    ret

; ============================================================================
; MEMORY PATCHES (Same as v47)
; ============================================================================

install_mem_handler_patch:
    push    eax
    push    edi
    mov     edi, PATCH_MEM_HANDLER
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    mov     byte [edi], 0xE9
    mov     eax, mem_handler_replacement
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

mem_handler_replacement:
    xor     edx, edx
    mov     eax, 0x03FFB000
    jmp     PATCH_MEM_HANDLER + 5

patch_mem_limit_signature:
    push    eax
    push    esi
    push    edi
    mov     esi, [ptr_MmAllocateContiguous]
    lea     edi, [esi + 0x80]
.search:
    cmp     dword [esi], MEM_LIMIT_SIGNATURE
    je      .found
    inc     esi
    cmp     esi, edi
    jl      .search
    jmp     .done
.found:
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    mov     dword [esi], MEM_LIMIT_PATCHED
    pop     eax
    mov     cr0, eax
    popfd
.done:
    pop     edi
    pop     esi
    pop     eax
    ret

install_mem_alloc_hook:
    push    eax
    push    edi
    mov     edi, PATCH_MEM_ALLOC
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    mov     byte [edi], 0xE8
    mov     eax, mem_alloc_hook
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

mem_alloc_hook:
    push    eax
    push    ecx
    push    edx
    call    0x32E40             ; call_texture_cache_init
    push    ALLOC_PROTECT
    push    ALLOC_TYPE
    push    ALLOC_ALIGN
    push    0
    push    ALLOC_SIZE
    call    [ptr_MmAllocateContiguous]
    test    eax, eax
    jz      .alloc_failed
    mov     [g_texture_cache_base], eax
    mov     [ptr_allocated_memory], eax
.alloc_failed:
    pop     edx
    pop     ecx
    pop     eax
    ret

install_cold_boot_handler:
    push    eax
    push    edi
    mov     edi, [ptr_MmQueryStatistics]
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    ; Replace first 6 bytes with: push cold_boot_handler; ret
    mov     byte [edi], 0x68
    mov     dword [edi + 1], cold_boot_handler
    mov     byte [edi + 5], 0xC3
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

cold_boot_handler:
    ; Blink LED and force cold reboot
    push    1
    push    0
    push    2
    push    0x20
    call    [ptr_HalWriteSMBusValue]
    ; PCI reset
    mov     dx, 0xCF9
    mov     al, 0x0E
    out     dx, al
    cli
    hlt
    jmp     $ - 2

install_widget_hook:
    push    eax
    push    edi
    mov     edi, HOOK_WIDGET
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    ; Write JMP to widget_scale_entry
    mov     byte [edi], 0xE9
    mov     eax, widget_scale_entry
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    ; NOP out remaining bytes (original was 13 bytes)
    mov     dword [edi + 5], 0x90909090
    mov     dword [edi + 9], 0x90909090
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

; ============================================================================
; TEXT UV FIX
; ============================================================================
;
; Hooks the call to d3d_draw_textured_quad_immediate inside text_render_glyph.
; The call at 0x5E964 has the vertex array pointer on the stack.
;
; Vertex array layout (4 vertices, 20 bytes each):
;   +0x00: x position (float)
;   +0x04: y position (float)
;   +0x08: u coordinate (float)
;   +0x0C: v coordinate (float)
;   +0x10: color (DWORD)
;
; UV inset to stop bilenear bleeding:
;   Vertex 0 (TL): u += inset, v += inset
;   Vertex 1 (TR): u -= inset, v += inset
;   Vertex 2 (BR): u -= inset, v -= inset
;   Vertex 3 (BL): u += inset, v -= inset
;

install_text_uv_hook:
    push    eax
    push    edi
    mov     edi, TEXT_GLYPH_CALL
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    
    ; Patch the CALL instruction at 0x5E964
    ; Original: E8 57 AE 00 00 (call 0x697C0)
    ; New: E8 xx xx xx xx (call text_uv_inset_hook)
    mov     byte [edi], 0xE8
    mov     eax, text_uv_inset_hook
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

text_uv_inset_hook:
    ; Stack on entry:
    ;   [esp+0] = return address (to text_render_glyph)
    ;   [esp+4] = vertex array pointer (pushed before call)
    ;
    ; Preserve all registers
    pushad
    pushfd
    
    ; Get vertex array pointer - it's at [esp+0x24] after pushad/pushfd
    ; pushfd = 4 bytes, pushad = 32 bytes, return addr = 4 bytes
    ; So vertex ptr is at esp + 4 + 32 + 4 = esp + 40 = esp + 0x28
    mov     esi, [esp + 0x28]
    
    ; Load inset constant
    fld     dword [uv_inset_constant]
    
    ; Vertex 0 (offset +0x00): u += inset, v += inset
    fld     dword [esi + 0x08]      ; load u0
    fadd    st0, st1                ; u0 + inset
    fstp    dword [esi + 0x08]      ; store u0
    
    fld     dword [esi + 0x0C]      ; load v0
    fadd    st0, st1                ; v0 + inset
    fstp    dword [esi + 0x0C]      ; store v0
    
    ; Vertex 1 (offset +0x14): u -= inset, v += inset
    fld     dword [esi + 0x1C]      ; load u1
    fsub    st0, st1                ; u1 - inset
    fstp    dword [esi + 0x1C]      ; store u1
    
    fld     dword [esi + 0x20]      ; load v1
    fadd    st0, st1                ; v1 + inset
    fstp    dword [esi + 0x20]      ; store v1
    
    ; Vertex 2 (offset +0x28): u -= inset, v -= inset
    fld     dword [esi + 0x30]      ; load u2
    fsub    st0, st1                ; u2 - inset
    fstp    dword [esi + 0x30]      ; store u2
    
    fld     dword [esi + 0x34]      ; load v2
    fsub    st0, st1                ; v2 - inset
    fstp    dword [esi + 0x34]      ; store v2
    
    ; Vertex 3 (offset +0x3C): u += inset, v -= inset
    fld     dword [esi + 0x44]      ; load u3
    fadd    st0, st1                ; u3 + inset
    fstp    dword [esi + 0x44]      ; store u3
    
    fld     dword [esi + 0x48]      ; load v3
    fsub    st0, st1                ; v3 - inset
    fstp    dword [esi + 0x48]      ; store v3
    
    ; Pop inset constant from FPU
    fstp    st0
    
    popfd
    popad
    
    ; Now call the original d3d_draw_textured_quad_immediate
    mov     eax, d3d_draw_textured_quad
    jmp     eax

; ============================================================================
; RENDER_QUAD_GENERIC HOOK
; Scales vertex coordinates for (postgame stats)
; ============================================================================

%define RENDER_QUAD_GENERIC     0x79420
%define RENDER_QUAD_CONTINUE    0x79426     ; After 6-byte displaced instruction
%define WIDGET_BOUNDS_RETADDR   0xD1EB9     ; Return address from widget_bounds_process

install_render_quad_hook:
    push    eax
    push    edi
    mov     edi, RENDER_QUAD_GENERIC
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    
    ; Patch render_quad_generic entry
    ; Original: 81 EC C0 00 00 00 (sub esp, 0xC0)
    ; New: E9 xx xx xx xx 90 (JMP render_quad_hook; NOP)
    mov     byte [edi], 0xE9
    mov     eax, render_quad_hook
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    mov     byte [edi + 5], 0x90    ; NOP for alignment
    
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

render_quad_hook:
    ; Check if called from widget_bounds_process
    ; Return address is at [esp]
    push    eax
    mov     eax, [esp + 4]          ; Get return address (skip our pushed eax)
    cmp     eax, WIDGET_BOUNDS_RETADDR
    pop     eax
    jne     .no_transform
    
    ; Check if we're already in viewport-scaled context (screen_bounds = 640x480)
    ; If so, skip transform to avoid double-scaling
    push    eax
    mov     eax, [g_screen_bounds_1]        ; Get current bounds (x1<<16 | y1)
    cmp     eax, BOUNDS_640x480             ; 0x028001E0
    pop     eax
    je      .no_transform                   ; Skip if viewport scaling active
    
    ; Transform vertices for postgame stats scaling
    push    ebx
    push    ecx
    
    ; Get vertex array pointer from stack
    ; After push ebx, push ecx:
    ;   [esp+0x00] = ecx
    ;   [esp+0x04] = ebx
    ;   [esp+0x08] = return address
    ;   [esp+0x0C] = param2
    ;   [esp+0x10] = param1 (vertex ptr)
    mov     ebx, [esp + 0x10]
    test    ebx, ebx
    jz      .done_transform
    
    ; Transform vertex 0 (offset +0x00): x at +0, y at +4
    fld     dword [ebx + 0x00]      ; x0
    fmul    dword [scale_factor]
    fadd    dword [x_offset]
    fstp    dword [ebx + 0x00]
    
    fld     dword [ebx + 0x04]      ; y0
    fmul    dword [scale_factor]
    fstp    dword [ebx + 0x04]
    
    ; Transform vertex 1 (offset +0x14): x at +0x14, y at +0x18
    fld     dword [ebx + 0x14]      ; x1
    fmul    dword [scale_factor]
    fadd    dword [x_offset]
    fstp    dword [ebx + 0x14]
    
    fld     dword [ebx + 0x18]      ; y1
    fmul    dword [scale_factor]
    fstp    dword [ebx + 0x18]
    
    ; Transform vertex 2 (offset +0x28): x at +0x28, y at +0x2C
    fld     dword [ebx + 0x28]      ; x2
    fmul    dword [scale_factor]
    fadd    dword [x_offset]
    fstp    dword [ebx + 0x28]
    
    fld     dword [ebx + 0x2C]      ; y2
    fmul    dword [scale_factor]
    fstp    dword [ebx + 0x2C]
    
    ; Transform vertex 3 (offset +0x3C): x at +0x3C, y at +0x40
    fld     dword [ebx + 0x3C]      ; x3
    fmul    dword [scale_factor]
    fadd    dword [x_offset]
    fstp    dword [ebx + 0x3C]
    
    fld     dword [ebx + 0x40]      ; y3
    fmul    dword [scale_factor]
    fstp    dword [ebx + 0x40]

.done_transform:
    pop     ecx
    pop     ebx
    
.no_transform:
    ; Execute displaced instruction: sub esp, 0xC0
    sub     esp, 0xC0
    
    ; Jump back to continue render_quad_generic
    push    RENDER_QUAD_CONTINUE
    ret

; ============================================================================
; POSTGAME STATS WRAPPER HOOK
; Wraps ui_postgame_stats_render (0x106F20) to set up viewport context
; why does this need so much to fix ugh
; ============================================================================

%define UI_POSTGAME_STATS       0x106F20
%define UI_POSTGAME_CONTINUE    0x106F25    ; After 5-byte displaced instruction

install_postgame_text_hook:
    push    eax
    push    edi
    mov     edi, UI_POSTGAME_STATS
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    
    ; Patch ui_postgame_stats_render entry
    ; Original: A1 10 91 2F 00 (mov eax, [0x2f9110])
    ; New: E9 xx xx xx xx (JMP postgame_stats_wrapper)
    mov     byte [edi], 0xE9
    mov     eax, postgame_stats_wrapper
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

postgame_stats_wrapper:
    ; Set up viewport context for postgame (same as widget scaling)
    pushfd
    pushad
    
    ; Save current bounds
    mov     eax, [g_screen_bounds_0]
    mov     [postgame_saved_bounds_0], eax
    mov     eax, [g_screen_bounds_1]
    mov     [postgame_saved_bounds_1], eax
    
    ; Set screen_bounds to 640x480
    mov     dword [g_screen_bounds_0], 0
    mov     dword [g_screen_bounds_1], BOUNDS_640x480
    
    ; Set viewport to scaled (160, 0, 960, 720)
    push    viewport_scaled
    mov     eax, D3D_SetViewport
    call    eax
    
    popad
    popfd
    
    ; Execute displaced instruction: mov eax, [0x2f9110]
    mov     eax, [0x2f9110]
    
    ; Push our cleanup address so when function RETs, it comes back to us
    push    .cleanup_after_return
    
    ; Jump to rest of function
    push    UI_POSTGAME_CONTINUE
    ret

.cleanup_after_return:
    ; Function has returned - restore context
    pushfd
    pushad
    
    ; Restore original bounds
    mov     eax, [postgame_saved_bounds_0]
    mov     [g_screen_bounds_0], eax
    mov     eax, [postgame_saved_bounds_1]
    mov     [g_screen_bounds_1], eax
    
    ; Restore viewport to full 1280x720
    push    viewport_full
    mov     eax, D3D_SetViewport
    call    eax
    
    popad
    popfd
    
    ; Return to original caller of ui_postgame_stats_render
    ret

widget_scale_entry:
    ; Save all state
    pushfd
    pushad
    
    ; Save original screen_bounds
    mov     eax, [g_screen_bounds_0]
    mov     [saved_bounds_0], eax
    mov     eax, [g_screen_bounds_1]
    mov     [saved_bounds_1], eax
    
    ; Set screen_bounds to (0,0)-(640,480) for widget coordinate space
    mov     dword [g_screen_bounds_0], 0
    mov     dword [g_screen_bounds_1], BOUNDS_640x480
    
    ; Set viewport to (160, 0, 960, 720) for 1.5x scale + pillarbox
    push    viewport_scaled
    mov     eax, D3D_SetViewport
    call    eax
    
    popad
    popfd
    
    ; Execute displaced code from hook site
    ; Original: MOV EDX, [EBP+0x14]; ADD EDX, 0x2C; PUSH EDX; PUSH EDI
    mov     edx, [ebp + 0x14]
    add     edx, 0x2C
    push    edx
    push    edi
    
    ; Call widget_render_all
    call    widget_render_all
    
    ; Restore state
    pushfd
    pushad
    
    ; Restore original screen_bounds
    mov     eax, [saved_bounds_0]
    mov     [g_screen_bounds_0], eax
    mov     eax, [saved_bounds_1]
    mov     [g_screen_bounds_1], eax
    
    ; Restore viewport to full 1280x720
    push    viewport_full
    mov     eax, D3D_SetViewport
    call    eax
    
    popad
    popfd
    
    ; Return to caller (skip the original code we displaced)
    jmp     RETURN_WIDGET_HOOK

; ============================================================================
; WIDGET KEYBOARD FIX
; This fixes the virtual keyboard background being ~2x oversized
; ============================================================================

patch_widget_text_dimensions:
    push    eax
    push    edi
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    
    ; Patch width: MOV EBX, 0x500 -> MOV EBX, 0x280
    ; At 0xC61F4: BB 00 05 00 00 -> BB 80 02 00 00
    mov     edi, WIDGET_TEXT_WIDTH
    mov     byte [edi + 1], 0x80    ; Low byte of 0x280
    mov     byte [edi + 2], 0x02    ; High byte of 0x280
    
    ; Patch height: MOV word [ESP+0x40], 0x2D0 -> 0x1E0
    ; At 0xC620D: 66 C7 44 24 40 D0 02 -> 66 C7 44 24 40 E0 01
    mov     edi, WIDGET_TEXT_HEIGHT
    mov     byte [edi + 5], 0xE0    ; Low byte of 0x1E0
    mov     byte [edi + 6], 0x01    ; High byte of 0x1E0
    
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

; ============================================================================
; CINEMATIC TITLE HOOK (v65j)
; Intercepts text_render_string call for chapter titles
; Scales bounds from 480p to 720p coordinate space
; ============================================================================

install_cinematic_title_hook:
    push    eax
    push    edi
    mov     edi, CINEMATIC_TITLE_HOOK
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    
    ; Replace 7 bytes: MOV EAX,EBP (2) + CALL (5) with JMP + NOPs
    mov     byte [edi], 0xE9
    mov     eax, cinematic_title_hook
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    mov     byte [edi + 5], 0x90
    mov     byte [edi + 6], 0x90
    
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

cinematic_title_hook:
    ; EBP points to bounds structure (4 shorts)
    ; Scale and pass to text_render_string
    
    test    ebp, ebp
    jz      .use_original
    
    ; Copy and scale bounds
    push    ebx
    push    ecx
    push    edx
    
    ; Copy 8 bytes from [EBP]
    mov     eax, [ebp]
    mov     [scaled_title_bounds], eax
    mov     eax, [ebp + 4]
    mov     [scaled_title_bounds + 4], eax
    
    ; Scale short[0] (y0): y * 1.5
    movsx   eax, word [scaled_title_bounds]
    imul    eax, 3
    shr     eax, 1
    mov     [scaled_title_bounds], ax
    
    ; Scale short[1] (x0): x * 1.5 + 160
    movsx   eax, word [scaled_title_bounds + 2]
    imul    eax, 3
    shr     eax, 1
    add     eax, 160
    mov     [scaled_title_bounds + 2], ax
    
    ; Scale short[2] (y1): y * 1.5
    movsx   eax, word [scaled_title_bounds + 4]
    imul    eax, 3
    shr     eax, 1
    mov     [scaled_title_bounds + 4], ax
    
    ; Scale short[3] (x1): x * 1.5 + 160
    movsx   eax, word [scaled_title_bounds + 6]
    imul    eax, 3
    shr     eax, 1
    add     eax, 160
    mov     [scaled_title_bounds + 6], ax
    
    pop     edx
    pop     ecx
    pop     ebx
    
    mov     eax, scaled_title_bounds
    jmp     .call_render
    
.use_original:
    mov     eax, ebp
    
.call_render:
    call    TEXT_RENDER_STRING
    push    CINEMATIC_TITLE_AFTER
    ret

; ============================================================================
; SPLIT SCREEN DIVIDER PATCH (v66b)
; not worth screwing with anymore just delete these....
; ============================================================================

patch_splitscreen_dividers:
    push    eax
    push    edi
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    
    ; At 0xD6A7A: Change JLE (7E) to JMP (EB)
    mov     edi, SPLITSCREEN_DIVIDER_PATCH
    mov     byte [edi], 0xEB
    
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

; ============================================================================
; ELEMENT RENDER HOOK (v87)
; Apply 640x480 bounds + pillarbox viewport for sniper scope overlay.
;
; Sniper scope overlay has 3 elements: range text, left ticks, right ticks.
; Check [EBX + 0x60] == 3 to identify sniper scope overlay.
;
; At hook point 0xDBE9F (inside DB5D0):
;   EBX = overlay tag data pointer
;   [EBX + 0x60] = element count for this overlay
;   ESI = current element index
; thank god for Cluade to spit out test versions this index system is a cluster
; ============================================================================

install_element_hook:
    push    eax
    push    edi
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    
    ; Replace CALL 0xE1830 at 0xDBE9F with CALL element_wrapper
    mov     edi, ELEMENT_RENDER_CALL
    mov     byte [edi], 0xE8
    mov     eax, element_wrapper
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

element_wrapper:
    ; Check if this is the sniper scope overlay (element count = 3)
    cmp     dword [ebx + 0x60], 3
    jne     .call_original
    ; v260: exclude element 0 (ammo flash) from viewport fix
    cmp     esi, 0
    je      .call_original
    
    ; === Sniper scope overlay - apply bounds fix ===
    
    ; Pop our return address
    pop     eax
    mov     [element_return_addr], eax
    
    ; Save current bounds
    mov     eax, [g_screen_bounds_0]
    mov     [element_saved_bounds_0], eax
    mov     eax, [g_screen_bounds_1]
    mov     [element_saved_bounds_1], eax
    
    ; Set 640x480 bounds
    mov     dword [g_screen_bounds_0], 0
    mov     dword [g_screen_bounds_1], BOUNDS_640x480
    
    ; Set pillarbox viewport (160, 0, 960, 720)
    push    viewport_sniper
    mov     eax, D3D_SetViewport
    call    eax
    
    ; Call original render - params at [ESP+0]
    mov     eax, HUD_ELEMENT_RENDER
    call    eax
    
    ; Save return value
    mov     [element_return_value], eax
    
    ; Restore bounds
    mov     eax, [element_saved_bounds_0]
    mov     [g_screen_bounds_0], eax
    mov     eax, [element_saved_bounds_1]
    mov     [g_screen_bounds_1], eax
    
    ; Restore viewport
    push    viewport_full
    mov     eax, D3D_SetViewport
    call    eax
    
    ; Return
    mov     eax, [element_return_value]
    jmp     [element_return_addr]
    
.call_original:
    ; Not sniper scope - tail call to original render
    mov     eax, HUD_ELEMENT_RENDER
    jmp     eax

; ============================================================================
; METER/NUMBER RENDER HOOK (v105)
; dont even know how to comment this but FML and used a ruler to measure pixels
; ============================================================================

install_meter_hook:
    push    eax
    push    edi
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    
    ; Patch CALL E1A60 at 0xDC011 -> CALL meter_wrapper
    mov     edi, METER_RENDER_CALL_1
    mov     byte [edi], 0xE8
    mov     eax, meter_wrapper
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    
    ; Patch CALL E1A60 at 0xDC0F0 -> CALL meter_wrapper
    mov     edi, METER_RENDER_CALL_2
    mov     byte [edi], 0xE8
    mov     eax, meter_wrapper
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

meter_wrapper:
    ; Check if this is the sniper scope overlay (element count = 3)
    cmp     dword [ebx + 0x60], 3
    jne     .meter_original
    
    ; === Sniper scope overlay - apply bounds fix ===
    
    ; Pop our return address
    pop     eax
    mov     [meter_return_addr], eax
    
    ; Save current bounds
    mov     eax, [g_screen_bounds_0]
    mov     [meter_saved_bounds_0], eax
    mov     eax, [g_screen_bounds_1]
    mov     [meter_saved_bounds_1], eax
    
    ; Set 640x480 bounds
    mov     dword [g_screen_bounds_0], 0
    mov     dword [g_screen_bounds_1], BOUNDS_640x480
    
    ; Set sniper numbers viewport (2px lower than ticks)
    push    viewport_sniper_numbers
    mov     eax, D3D_SetViewport
    call    eax
    
    ; Call original hud_bitmap_element_render
    mov     eax, HUD_BITMAP_RENDER
    call    eax
    
    ; Save return value
    mov     [meter_return_value], eax
    
    ; Restore bounds
    mov     eax, [meter_saved_bounds_0]
    mov     [g_screen_bounds_0], eax
    mov     eax, [meter_saved_bounds_1]
    mov     [g_screen_bounds_1], eax
    
    ; Restore viewport
    push    viewport_full
    mov     eax, D3D_SetViewport
    call    eax
    
    ; Return
    mov     eax, [meter_return_value]
    jmp     [meter_return_addr]
    
.meter_original:
    ; Not sniper scope - tail call to original render
    mov     eax, HUD_BITMAP_RENDER
    jmp     eax


; ============================================================================
; SPLIT-SCREEN SNIPER SCOPE TEXT KILL
; this is actually a bug from the default game.... just renders outside screen normally
; ============================================================================

%define SCOPE_TEXT_JZ           0xDD597     ; 6-byte JZ 0xDD696
%define SCOPE_TEXT_CONTINUE     0xDD59D     ; fall-through (render text)
%define SCOPE_TEXT_SKIP         0xDD696     ; original JZ target (skip text only)
%define SCOPE_ALL_SKIP          0xDD747     ; skip text + indicator numbers
%define PLAYER_COUNT_PTR        0x2FAD20

install_scope_text_suppress:
    push    eax
    push    edi
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    ; Replace 6-byte JZ at 0xDD597 with 5-byte JMP + NOP
    mov     edi, SCOPE_TEXT_JZ
    mov     byte [edi], 0xE9                ; JMP rel32
    mov     eax, scope_text_gate
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    mov     byte [edi + 5], 0x90            ; NOP (pad 6th byte)

    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

scope_text_gate:
    ; Replaces: TEST AL,AL / JZ 0xDD696
    ; AL = return from network_is_local_game()
    test    al, al
    jz      .not_local_game

    ; Local game - check split-screen
    push    eax
    mov     eax, [PLAYER_COUNT_PTR]
    cmp     word [eax + 0x24], 2
    pop     eax
    jge     .split_screen

    ; Single-player local game: render text + indicators normally
    jmp     SCOPE_TEXT_CONTINUE

.not_local_game:
    ; Not local game: skip text block (original behavior)
    jmp     SCOPE_TEXT_SKIP

.split_screen:
    ; Split-screen: skip text AND indicator numbers
    jmp     SCOPE_ALL_SKIP


; ============================================================================
; LOADING SCREEN HOOKS (v144)
; ============================================================================
;
; Patch 1: Fix front buffer texture descriptor at 0xD4F90
;          Descriptor: 0x4F2CF4FF = 1280x720, pitch=5120
;
; Patch 2: Redirect CALL at 0x5D30B -> loading_screen_wrapper
;          Wrapper sets g_screen_bounds=640x480 + pillarbox viewport
;
; Patch 3: Hook sweep UV helper at 0xD3EE0
;          Scale UVs to sample from pillarbox area of full backbuffer
; ============================================================================

install_loading_hook:
    push    eax
    push    edi
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    
    ; Patch 1: Change texture descriptor to 1280x720 full backbuffer
    ; Original stock: 0x271DF27F (640x480, pitch=2560)
    ; 720p_base had: depends on version
    ; We need: 0x4F2CF4FF (1280x720, pitch=5120)
    mov     dword [0xD4F90], 0x4F2CF4FF
    
    ; Patch 2: Redirect CALL at 0x5D30B -> loading_screen_wrapper
    mov     edi, LOADING_WRAPPER_SITE
    mov     byte [edi], 0xE8
    mov     eax, loading_screen_wrapper
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    
    ; Patch 3: Hook sweep UV helper at 0xD3EE0
    ; Original first instruction: D9 05 5C B9 21 00 (FLD [0x21B95C]) = 6 bytes
    ; Replace with: E9 xx xx xx xx 90 (JMP sweep_uv_hook + NOP)
    mov     edi, SWEEP_UV_HELPER
    mov     byte [edi], 0xE9
    mov     eax, sweep_uv_hook
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    mov     byte [edi + 5], 0x90    ; NOP pad
    
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

; ---------------------------------------------------------------------------
; loading_screen_wrapper
;
; Wraps update_loading_screen. Sets g_screen_bounds to 640x480 and viewport
; to pillarbox (160,0,960,720), calls original, restores everything.
; ---------------------------------------------------------------------------

loading_screen_wrapper:
    ; Pop our return address (we'll jump back manually)
    pop     eax
    mov     [loading_wrapper_ret], eax
    
    ; Save current bounds
    mov     eax, [g_screen_bounds_0]
    mov     [loading_saved_bounds_0], eax
    mov     eax, [g_screen_bounds_1]
    mov     [loading_saved_bounds_1], eax
    
    ; Set 640x480 bounds
    mov     dword [g_screen_bounds_0], 0
    mov     dword [g_screen_bounds_1], BOUNDS_640x480
    
    ; Set pillarbox viewport (160, 0, 960, 720)
    push    viewport_loading
    mov     eax, D3D_SetViewport
    call    eax
    
    ; Call original update_loading_screen
    ; The float param is still on the stack (caller pushed it before calling us)
    call    update_loading_screen
    
    ; Restore bounds
    mov     eax, [loading_saved_bounds_0]
    mov     [g_screen_bounds_0], eax
    mov     eax, [loading_saved_bounds_1]
    mov     [g_screen_bounds_1], eax
    
    ; Restore full viewport
    push    viewport_full
    mov     eax, D3D_SetViewport
    call    eax
    
    ; Return to original caller
    jmp     [loading_wrapper_ret]

; ---------------------------------------------------------------------------
; sweep_uv_hook
;
; Entry point for hooked UV helper (0xD3EE0). All 4 callers are in sweep_draw
; (0xD431D-0xD43F8). Routes to scaled version for sweep else original otherwise.
; ---------------------------------------------------------------------------

sweep_uv_hook:
    ; Check return address - all sweep_draw calls are in 0xD4320..0xD43FF
    push    eax
    mov     eax, [esp + 4]          ; return address (past pushed eax)
    cmp     eax, 0xD4320
    jb      .use_original
    cmp     eax, 0xD4400
    jae     .use_original
    pop     eax
    jmp     sweep_uv_scaled         ; full replacement with UV scaling
    
.use_original:
    pop     eax
    ; Execute displaced instruction: FLD dword [0x21B95C]
    fld     dword [0x21B95C]
    ; Continue original function
    jmp     SWEEP_UV_CONTINUE

; ---------------------------------------------------------------------------
; sweep_uv_scaled
;
; Replacement for sweep_uv_helper with UV scaling for the buffer persist/ping pong godray
; Same interface: stdcall, params x_pixel(float) and y_pixel(float), RET 8.
;
; Original UV pattern (4 texture stages for multi-sample sweep):
;   texcoord0 (reg 9):  u = x - offset,  v = offset + y
;   texcoord1 (reg A):  u = x - offset,  v = y - offset
;   texcoord2 (reg B):  u = offset + x,  v = y - offset
;   texcoord3 (reg C):  u = offset + x,  v = offset + y
;
; Scaling: u' = u * 1.5 + 160,  v' = v * 1.5
; This maps 640x480-space UVs to 1280x720 backbuffer pillarbox coordinates.
; ---------------------------------------------------------------------------

sweep_uv_scaled:
    ; Stack: [ESP] = return addr, [ESP+4] = x_pixel, [ESP+8] = y_pixel
    
    ; === texcoord0 (reg 9): u=(x-offset)*1.5+160, v=(offset+y)*1.5 ===
    fld     dword [0x21B95C]        ; offset
    fadd    dword [esp + 8]         ; offset + y
    fmul    dword [loading_scale]   ; * 1.5
    sub     esp, 8
    fstp    dword [esp + 4]         ; v = (offset+y)*1.5
    fld     dword [esp + 12]        ; x (ESP+4+8=12 after sub esp 8)
    fsub    dword [0x21B95C]        ; x - offset
    fmul    dword [loading_scale]   ; * 1.5
    fadd    dword [loading_x_off]   ; + 160
    fstp    dword [esp]             ; u = (x-offset)*1.5+160
    push    9
    mov     eax, SetVertexData2f
    call    eax                     ; stdcall cleans 12, ESP restored
    
    ; === texcoord1 (reg A): u=(x-offset)*1.5+160, v=(y-offset)*1.5 ===
    fld     dword [esp + 8]         ; y
    fsub    dword [0x21B95C]        ; y - offset
    fmul    dword [loading_scale]   ; * 1.5
    sub     esp, 8
    fstp    dword [esp + 4]         ; v = (y-offset)*1.5
    fld     dword [esp + 12]        ; x
    fsub    dword [0x21B95C]        ; x - offset
    fmul    dword [loading_scale]   ; * 1.5
    fadd    dword [loading_x_off]   ; + 160
    fstp    dword [esp]             ; u = (x-offset)*1.5+160
    push    0xA
    mov     eax, SetVertexData2f
    call    eax
    
    ; === texcoord2 (reg B): u=(offset+x)*1.5+160, v=(y-offset)*1.5 ===
    fld     dword [esp + 8]         ; y
    fsub    dword [0x21B95C]        ; y - offset
    fmul    dword [loading_scale]   ; * 1.5
    sub     esp, 8
    fstp    dword [esp + 4]         ; v = (y-offset)*1.5
    fld     dword [0x21B95C]        ; offset
    fadd    dword [esp + 12]        ; offset + x
    fmul    dword [loading_scale]   ; * 1.5
    fadd    dword [loading_x_off]   ; + 160
    fstp    dword [esp]             ; u = (offset+x)*1.5+160
    push    0xB
    mov     eax, SetVertexData2f
    call    eax
    
    ; === texcoord3 (reg C): u=(offset+x)*1.5+160, v=(offset+y)*1.5 ===
    fld     dword [0x21B95C]        ; offset
    fadd    dword [esp + 8]         ; offset + y
    fmul    dword [loading_scale]   ; * 1.5
    sub     esp, 8
    fstp    dword [esp + 4]         ; v = (offset+y)*1.5
    fld     dword [0x21B95C]        ; offset
    fadd    dword [esp + 12]        ; offset + x
    fmul    dword [loading_scale]   ; * 1.5
    fadd    dword [loading_x_off]   ; + 160
    fstp    dword [esp]             ; u = (offset+x)*1.5+160
    push    0xC
    mov     eax, SetVertexData2f
    call    eax
    
    ret     8                       ; clean 2 float params (x, y)


; ============================================================================
; DATA SECTION
; ============================================================================

ALIGN 4

; Kernel pointers (resolved at runtime)
ptr_HalWriteSMBusValue:     dd 0
ptr_MmAllocateContiguous:   dd 0
ptr_MmQueryStatistics:      dd 0
ptr_allocated_memory:       dd 0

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

; UV inset constant - 0.4 texels works well for 1.5x scaling
; 0.4f = 0x3ECCCCCD
uv_inset_constant:          dd 0x3ECCCCCD

; Postgame stats vertex scaling constants
scale_factor:               dd 0x3FC00000   ; 1.5f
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
;   X: 1/2560 (was 1/1280)
;   Y: 1/1440 (was 1/720)
; 
; Conditional: [param1+0x23] != 0 → cutscene → override
;              [param1+0x23] == 0 → weapon zoom → skip
;
; Hook: CALL zoom_geometry at 0x6C7EA
; ============================================================================

%define ZOOM_GEOM_CALL_SITE  0x6C7EA
%define ZOOM_GEOM_FUNC       0x6B490
%define SVSC_FUNC            0x183F90

; --- Installer ---
install_geometry_wrapper:
    push    eax
    push    edi

    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    mov     edi, ZOOM_GEOM_CALL_SITE
    mov     eax, geom_conditional
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax

    pop     eax
    mov     cr0, eax
    popfd

    pop     edi
    pop     eax
    ret

; --- Wrapper ---
geom_conditional:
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

install_render_skip_hook:
    push    eax
    push    edi
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    ; Replace 8 bytes at RENDER_GATE with JMP + 3 NOPs
    mov     edi, RENDER_GATE
    mov     byte [edi], 0xE9
    mov     eax, render_skip_gate
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    mov     byte [edi + 5], 0x90
    mov     byte [edi + 6], 0x90
    mov     byte [edi + 7], 0x90

    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

render_skip_gate:
    ; Original: TEST EAX,EAX / JZ RENDER_GATE_SKIP
    test    eax, eax
    jz      .skip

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
