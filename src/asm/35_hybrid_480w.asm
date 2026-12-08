; 480P WIDE HYBRID  - "Riddick style": the 3D view renders at 854x480
; (top-left of the 1280x720 back buffer, as before); right before the HUD
; (hud_draw_hook @0xD6E33) that region is upscaled in place to 1280x720 and
; Halo's 2D state is switched to the 720P values, so HUD, menus and text are
; drawn natively at 720p. Present then copies 1:1 (g_ir=0 in the 720P state).
; Menu: RESOLUTION > 480P WIDE UI (720P / 854x480). Single window only; the passes, the temp, the
; render-to-temp and the UI state are C now: src/gpu_hybrid.c (the stubs below).
; ---------------------------------------------------------------------------
%define HY_MODE     2                     ; 480P WIDE

; The hybrid is C (gpu_hybrid.c, #408 / #409); the asm that still reads it keeps these aliases.
g_hy_va         equ OCC_g_hy_va
g_hy_active     equ OCC_g_hy_active
g_hy_scaled     equ OCC_g_hy_scaled
g_rtt_on        equ OCC_g_rtt_on
g_vp_on         equ OCC_g_vp_on

; Register-preserving stubs of the C entries asm calls (#409). The table builder is hybrid_begin.at (below).
; hybrid_alloc (32_res_switch.asm, after every switch / Halo-side mode change): the pass-1 temp from the fb pool (C: gpu_hybrid.c), a no-op without IR / with MSAA.
hybrid_alloc:
    pushad
    cld
    push    dword [g_res_H]
    push    dword [g_res_W]
    push    dword [g_ir]
    call    OCC_hybrid_alloc
    add     esp, 12
    popad
    ret
hybrid_free:
    pushad
    call    OCC_hybrid_free
    popad
    ret

; gm_wb (40_gpu_timing.asm): governor RENDER TO TEMP. Out when no temp (720P, MSAA, split, ..): the fast path costs one compare. C (hy_rtt_begin) asks
; hy_zoomed, which is SSE: XMM saved around it; the stub keeps every register.
hy_rtt_begin:
    cmp     dword [g_hy_va], 0
    je      .r
    push    OCC_hy_rtt_begin
    call    occ_xsave
    call    hybrid_begin.at
    call    occ_xrest
.r: ret
; present_hook before D3D_PRESENT: the HUD hook never ran this frame, the 3D is still in the temp -> stretch now (C)
hy_rtt_present:
    cmp     byte [g_rtt_on], 0
    je      .r
    push    OCC_hy_rtt_present
    call    hybrid_begin.at
.r: ret
; hy_upscale (late_upscale at Present, split screen 480P WIDE + MSAA): EAX = 1 done / 0 no temp surface (C writes g_hy_ok); every other register kept
hy_upscale:
    push    OCC_hy_upscale_entry
    call    hybrid_begin.at
    mov     eax, [OCC_g_hy_ok]
    ret

; ---------------------------------------------------------------------------
; MOVED TO C (#408, slice A3a of #55; #409, A3b): hybrid_begin / hybrid_end / hybrid_ana, the cinematic overlay, the ANA viewport map, the temp (hybrid_alloc / free),
; the render-to-temp and the upscale: src/gpu_hybrid.c. The stubs keep their labels and pass C the hy_at table (D-arch-118, D-arch-129: no asm label),
; built on the stack by hybrid_begin.at (the entry = the one stdcall argument pushed under the stub's return; same order as struct hy_at: g_ir, g_res_W / H / physW / physH,
; the 5 viewports, the ANA UI width 854, then res_compute, hy_gmark: the asm code C calls with EAX, every register kept, then g_pp, g_bbscale_x / y). The table pointer is the entry's one stdcall argument.
hybrid_begin:
    cmp     dword [g_hy_active], 0        ; main: `hybrid_begin: pushad / cmp dword [g_hy_active], 0 / jne .x`: the already-on frame never builds the table
    jne     .r
    push    OCC_hybrid_begin
    call    .at
.r: ret
.at:                                      ; [esp] = return, [esp + 4] = the C entry (ret 4 pops it); every register kept
    pushad
    cld
    mov     eax, [esp + 36]
    push    g_bbscale_y
    push    g_bbscale_x
    push    g_pp
    push    hy_gmark
    push    res_compute
    push    res_modes + ANA_UI_MODE*RM_SIZE + 20
    push    viewport_sniper_numbers
    push    viewport_sniper
    push    viewport_loading
    push    viewport_scaled
    push    viewport_full
    push    g_res_physH
    push    g_res_physW
    push    g_res_H
    push    g_res_W
    push    g_ir
    push    esp
    call    eax
    add     esp, 16*4
    popad
    ret     4

; Once per frame from present_hook: restore the window/viewport globals saved by hybrid_begin
hybrid_end:
    cmp     dword [g_hy_active], 0
    je      .r
    push    OCC_hybrid_end
    call    hybrid_begin.at
.r: ret

; CINEMATIC OVERLAY WINDOW . 0x5D340 (letterbox bars + chapter title, window desc with flag): CALL 0x11A3A0 @0x5D3CF -> here (C: cine_overlay)
cine_overlay_hook:
    HOOK_ENTER cine_overlay_hook
    push    OCC_cine_overlay
    call    hybrid_begin.at
    HOOK_EXIT cine_overlay_hook
    jmp     0x11A3A0

; CALL at 0x7E98D (rasterizer_set_render_target -> SetViewport): stdcall(vp*). The ANA screen case (DI = 0, viewport from g_screen_bounds) goes
; to C (vp_halo: x * 640 / 854, then SetViewport); everything else is D3D's. C is stdcall(vp*) too and returns to Halo's call site.
vp_halo_hook:
    HOOK_ENTER vp_halo_hook
    cmp     dword [g_vp_on], 0
    je      .p
    test    di, di                        ; DI = render target case: only 0 (screen), offscreen targets keep their viewport
    jnz     .p
    HOOK_EXIT vp_halo_hook
    jmp     OCC_vp_halo
.p:
    HOOK_EXIT vp_halo_hook
    jmp D3D_SetViewport

; ---------------------------------------------------------------------------
; ANAMORPHIC SCREEN-SPACE CIRCLES . 3D-time effects build circles in
; pixel space; on 480P ANA (non-square pixels) they showed as wide ovals.
;  - lens flares / sun glow quads 0x63E80 (EAX = {sx,sy} or 0): sx *= k
;  - sun occlusion box + 16 god-ray quads in 0x71D00: box half-width 32 ->
;    g_sun_hx (0x71F62/0x71F95), ray growth for x via a scaled copy in a free
;    stack slot (0x7244C call -> sun_ray_stub; 0x7248F / 0x724AE disp -> it)
;  - zoom/scope mask texcoords (zoom_geometry 0x6B490 -> VS consts c-0x51):
;    bitmap rows 0,2,4 u = x*c0+c3 -> c0/k, recentred on the screen centre.
; k = 0.75 on ANA (res_compute), else 1 (all no-ops).
; ---------------------------------------------------------------------------
flare_ana_hook:
    HOOK_ENTER flare_ana_hook
    cmp     dword [g_ana], 0
    je      .o
    test    eax, eax
    jnz     .p
    mov     dword [g_flare_s + 4], 0x3F800000
    fld     dword [g_ana_k]
    jmp     .s
.p: push    dword [eax + 4]
    pop     dword [g_flare_s + 4]
    fld     dword [eax]
    fmul    dword [g_ana_k]
.s: fstp    dword [g_flare_s]
    mov     eax, g_flare_s
.o: fld     dword [esp + 8]               ; displaced
    sub     esp, 0x18
    HOOK_EXIT flare_ana_hook
    jmp     0x063E87

sun_ray_stub:
    HOOK_ENTER sun_ray_stub
    fst     dword [esp + 0x1C]            ; original slot B+0x14 (y uses it)
    fmul    dword [g_ana_k]
    fstp    dword [esp + 0x24]            ; B+0x1C, unused in the loop -> x
                                          ; (dbg15 used B+0x10 = a temp -> streak)
    HOOK_EXIT sun_ray_stub
    jmp     0x1846C0                      ; D3DDevice_Begin, returns to 0x72451

; ---------------------------------------------------------------------------
