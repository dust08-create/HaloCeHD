; MSAA RESOLVE FOR SCREEN EFFECTS
; With MSAA the back buffer is 2x/4x the size (2560x720 / 2560x1440 at 720P)
; but Halo samples it ("screen" texture, rasterizer_set_texture_target case
; 0: weapon zoom, sun godrays/glow via the quarter-size downsample, ...) with
; 1x texel coordinates -> wrong aspect, top-left part of the frame (hw shots
; ). Fix: a 1x surface (W x H, from the pool or kernel) and, before
; the first case-0 bind of each frame, the same filtered AA->1x copy D3D's
; Present does (0x1853A0): save state 0x184E50, setup 0x184D80(state, dst,
; src=AA bb dev+0x2150, filter 2), StartPush 0x188660 + quad 0x185100(push,
; sx, sy, NULL), restore 0x184FE0. Both screen aliases point at it.
; ---------------------------------------------------------------------------
%define D3D_STATE_SAVE      0x184E50
%define D3D_AACOPY_SETUP    0x184D80
%define D3D_STATE_RESTORE   0x184FE0
%define D3D_SET_TSS         0x182800      ; SetTextureStageStateNotInline(stage,state,val) stdcall
%define D3D_TSS0            0x18F180      ; D3D_g_DeferredTextureState, stage 0 (dword per state)
%define TSS_ALPHAOP         4
%define D3D_FLUSH_STATE     0x187330      ; apply dirty deferred state (dev+8 flags)
%define TSS_ALPHAARG1       6
%define D3D_STARTPUSH       0x188660
%define SCREEN_TEX_FN       0x07E790      ; rasterizer_set_texture_target (CX = case)

; D3D's restore 0x184FE0 puts back D3D's LAST shader (dev+0x474), not Halo's current one (word
; 0x1F9128, cached model shaders 10 / 9 / 27 selected with handle 0), and the AA copy's passthrough clobbers hw c0 / c1.
; VSK_KEEP before D3D_STATE_SAVE, VSK_FIX after D3D_STATE_RESTORE (src/gpu_ctx.c gpu_vs_keep / gpu_vs_fix: reselect
; Halo's shader, cache flags of overwritten slots cleared, hw 0 / 1 back). EAX / ECX / EDX and the stack preserved.
; Sites: msaa_resolve, hy_direct, hy_upscale, shot_gpu_copy (gocc_frame_pass / gocc_post call the C side directly).
%macro VSK_KEEP 0
    push    eax
    push    ecx
    push    edx
    push    g_vsk
    call    OCC_gpu_vs_keep
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
%endmacro
%macro VSK_FIX 0
    push    eax
    push    ecx
    push    edx
    push    g_vsk
    call    OCC_gpu_vs_fix
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
%endmacro

; gpu_own.c region begin / end for asm sites (GOWN_B / GOWN_E, 00_header.asm): cdecl C behind a stub that keeps
; EAX / ECX / EDX and EFLAGS (the C side is general-regs-only: no x87 / SSE state touched).
gown_ab:                                  ; [esp + 4] = region; ret 4
    pushfd
    push    eax
    push    ecx
    push    edx
    push    dword [esp + 20]
    call    OCC_gown_begin
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
    popfd
    ret     4
gown_ae:                                  ; [esp + 4] = region, [esp + 8] = classes; ret 8
    pushfd
    push    eax
    push    ecx
    push    edx
    push    dword [esp + 24]
    push    dword [esp + 24]
    call    OCC_gown_end
    add     esp, 8
    pop     edx
    pop     ecx
    pop     eax
    popfd
    ret     8

; MSAA modes (pp MultiSampleType has 0x3000 bits): allocate the 1x resolve
; surface (W x H, from the fb pool) that screen effects sample from. Called
; after every res_switch. No-op without MSAA.
resolve_alloc:
    pushad
    mov     eax, [g_pp + 0x10]
    test    eax, 0x3000
    jz      .x
    mov     ecx, eax
    shr     ecx, 4
    and     ecx, 0xF
    and     eax, 0xF
    imul    eax, ecx
    cmp     eax, 1
    jbe     .x                            ; 1x1 copy path (480W w/o MSAA): no AA
    mov     ebx, [D3D_DEV + 0x2168 + 0x10] ; template: front surface (1x) Size
    test    ebx, ebx
    jz      .x
    cmp     dword [D3D_DEV + 0x2168 + 4], 0
    je      .x
    mov     eax, ebx
    shr     eax, 24
    inc     eax
    shl     eax, 6                        ; pitch bytes
    mov     ecx, ebx
    shr     ecx, 12
    and     ecx, 0xFFF
    inc     ecx                           ; rows
    mov     [g_rs_pitch], eax
    imul    eax, ecx
    add     eax, 0x3FFF
    and     eax, ~0x3FFF
    mov     [g_rs_size], eax
    push    0x404
    push    0x4000
    push    0x07FFAFFF
    push    0
    push    eax
    call    fb_pool_alloc                 ; pool, else kernel (720P 4x doesn't fit the pool)
    test    eax, eax
    jz      .x
    mov     [g_resolve_va], eax
    cmp     byte [g_tile_tmp], 0          ; governor tiled (region 3)
    je      .nt
    push    eax
    mov     ebx, eax
    mov     eax, 3
    mov     ecx, [g_rs_size]
    mov     edx, [g_rs_pitch]
    call    tile_set
    pop     eax
.nt:
    mov     esi, D3D_DEV + 0x2168
    mov     edi, g_resolve_surf
    mov     ecx, 6
    rep     movsd
    and     eax, 0x0FFFFFFF
    mov     [g_resolve_surf + 4], eax     ; Data (physical)
    mov     dword [g_resolve_surf + 8], 0 ; Lock (fence)
    mov     dword [g_resolve_surf + 0x14], 0
    mov     eax, [g_resolve_surf]
    and     eax, 0xFFFF0000
    or      eax, 0x100                    ; refcount high: D3D's AddRef/Release
    mov     [g_resolve_surf], eax         ; around SetRenderTarget never destroys it
    mov     dword [g_resolve_frame], -1
    mov     dword [g_resolve_push], 0
    mov     edx, [g_resolve_va]
    mov     ecx, [g_pp + 0x10]
    mov     eax, BC_RESOLVE
    call    bc_add
.x: popad
    ret

; governor tile_set: EAX = NV2A tile region (2 hybrid temp, 3 resolve; D3D owns 0 colour / 1 depth), EBX = VA,
; ECX = size (0x4000 multiple), EDX = pitch (valid tile pitch) -> D3DDevice_SetTile(index, D3DTILE*) 0x181C90.
; Called inside res_switch (GPU idle). tile_clear: EAX = region -> SetTile(index, NULL).
%define D3D_SETTILE 0x181C90
tile_set:
    pushad
    cmp     dword [g_res_did_reset], 0        ; governor SetTile only inside a reset (GPU idle) - Hardware: a
    je      .x0                               ; tile change on a live GPU (720P<->DYN without reset) hard-locked
    jmp     .go
.x0:popad
    ret
.go:
    mov     dword [g_tile + 0], 0             ; Flags (colour, no compression)
    mov     [g_tile + 4], ebx                 ; pMemory
    mov     [g_tile + 8], ecx                 ; Size
    mov     [g_tile + 12], edx                ; Pitch
    mov     dword [g_tile + 16], 0            ; ZStartTag
    mov     dword [g_tile + 20], 0            ; ZOffset
    bts     dword [g_tiles_set], eax
    push    g_tile
    push    eax
    call    D3D_SETTILE
    popad
    ret
tile_clear:
    pushad
    bt      dword [g_tiles_set], eax
    jnc     .x
    cmp     dword [g_res_did_reset], 0        ; governor not on a live GPU (see tile_set)
    je      .x
    btr     dword [g_tiles_set], eax
    push    0
    push    eax
    call    D3D_SETTILE
.x: popad
    ret
ALIGN 4
    FR_GUARD_BEGIN g_tile
g_tile:       times 6 dd 0
    FR_GUARD_END g_tile
g_tiles_set:  dd 0
g_rs_pitch:   dd 0
g_rs_size:    dd 0
g_tile_tmp:   db 0                            ; governor A/B: tiled temp surfaces (HW: 7.4 -> 7.2 ms, no real gain; off)
ALIGN 4

; 1080I TILING (always on since ): InitFB skips SetTile when the
; width is 1920 (cmp esi,0x780; jz @0x188BA8 color, @0x188C6A depth) -> NOP both.
tile1080_apply:
    pushad
    mov     cx, 0x9090                    ; always tiled (hw: big 1080I win)
    mov     dx, 0x9090

    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    mov     [0x188BA8], cx
    mov     [0x188C6A], dx
    pop     eax
    mov     cr0, eax
    popfd
    popad
    ret

; visibility test result / AA samples (call @0x604DA in flare update 0x60460:
; visibility = passed*255/expected with 'expected' in 1x pixels, but with MSAA
; the GPU counts samples -> ratio saturates and the sun never fades behind
; geometry)
vis_result_hook:
    HOOK_ENTER vis_result_hook
    DEV_WAIT_BEGIN vis_devwait
    push    eax                           ; EAX = expected pixels ([EDI+0x24])
    rdtsc                                 ; meter the visibility-result read
    mov     [g_vw_t0], eax                ; always non-blocking
    call    vis_get                       ; get_visibility_result (ESI = test id);
    push    eax                           ; non-blocking with a 1-frame cache
    rdtsc
    sub     eax, [g_vw_t0]
    DEV_WAIT_END vis_devwait
    cmp     eax, 200000000                ; always (LOAD line); no single
    ja      .vw                           ; wait > ~0.14 s (loads, hitches) in the average
    add     [g_vw_cyc], eax
    add     [OCC_pf_c_flare], eax             ; FLARE_WAIT (the profiling module; the new stats page reads its window mean, S5c #351)
    add     [g_wait_run], eax                 ;
    add     [g_wait_all], eax                 ;
.vw:pop     eax
    pop     edx
    ; diagnostics: keep the biggest test of the period (= the sun) for
    ; the stats overlay: raw GPU count / expected / divisor
    cmp     edx, [g_vis_dbg_exp]
    jb      .nd
    mov     [g_vis_dbg_exp], edx
    mov     [g_vis_dbg_raw], eax
.nd:
    mov     ecx, [g_vis_force]            ; ini vis_div=N overrides (0 = auto)
    test    ecx, ecx
    jnz     .dv
    mov     ecx, [g_vis_div]
.dv:cmp     ecx, 1
    jbe     .r
    xor     edx, edx
    div     ecx
.r:
    HOOK_EXIT vis_result_hook
    ret
; / Halo's own flare quads test the REAL depth after FP / objects / BSP1.
; Read each report once, regardless of AQ. Late -> last completed count for the common 128 ids;
; rarer ids (Halo supports 1024) -> dark for this read, with no extra cache and NEVER the stock spin.
; vis_poll before re-issue still collects late common-id reports. No culler / CPU proxy approximation.
vis_get:
    push    ecx
    push    edx
    push    vis_ts
    push    vis_cnt
    push    esi
    call    0x1810F0                          ; D3D GetVisibilityTestResult (one status check, no wait)
    test    eax, eax
    jnz     .late
    mov     eax, [vis_cnt]
    cmp     esi, VIS_MAXID
    jae     .r
    mov     [vis_cache + esi*4], eax
    mov     byte [vis_pend + esi], 0
    jmp     .r
.late:
    inc     dword [g_vis_late]
    xor     eax, eax                          ; uncached ids: dim the flare if the GPU is late
    cmp     esi, VIS_MAXID
    jae     .r
    mov     byte [vis_pend + esi], 1
    mov     eax, [vis_cache + esi*4]
.r: pop     edx
    pop     ecx
    ret
vis_poll:
    pushad
    xor     esi, esi
.l: cmp     byte [vis_pend + esi], 0
    je      .n
    push    vis_ts
    push    vis_cnt
    push    esi
    call    0x1810F0                          ; D3D GetVisibilityTestResult
    test    eax, eax
    jnz     .n
    mov     eax, [vis_cnt]
    mov     [vis_cache + esi*4], eax
    mov     byte [vis_pend + esi], 0
.n: inc     esi
    cmp     esi, VIS_MAXID
    jb      .l
.x: popad
    ret
VIS_MAXID     equ 128
vis_cnt:       dd 0
    FR_GUARD_BEGIN vis_ts
vis_ts:        dd 0, 0
    FR_GUARD_END vis_ts
    FR_GUARD_BEGIN vis_cache
vis_cache:     times VIS_MAXID dd 0
    FR_GUARD_END vis_cache
    FR_GUARD_BEGIN vis_pend
vis_pend:      times VIS_MAXID db 0
    FR_GUARD_END vis_pend
ALIGN 4
g_vis_late:    dd 0
g_vis_late_l:  dd 0
g_vis_div:     dd 1
g_vis_force:   dd 0
g_vis_dbg_exp: dd 0
g_vis_dbg_raw: dd 0

; Release the MSAA resolve surface back to the fb pool (before a switch).
resolve_free:
    call    aa1x_free                     ; governor
    pushad
    mov     eax, [g_resolve_va]
    test    eax, eax
    jz      .x
    push    eax
    mov     eax, 3                        ; governor its tile region first
    call    tile_clear
    pop     eax
    mov     dword [g_resolve_va], 0
    mov     dword [g_resolve_surf + 4], 0
    push    eax
    call    fb_pool_free
.x: popad
    ret

; once per frame, before the first 'screen' texture bind
msaa_resolve:
    ; on EVERY screen bind unless nothing was drawn since the last
    ; resolve (D3D push pointer unchanged). Once per frame left a stale copy
    ; for later users (sun glow 0x606B0 downsample, zoom ping-pong passes).
    pushfd
    pushad
    mov     eax, [D3D_DEV]                ; push buffer write pointer
    cmp     eax, [g_resolve_push]
    je      .x
    GOWN_B  GOR_RESOLVE                   ; one gpu_own.c region (D3D's AA-copy protocol mid-frame)
    VSK_KEEP                              ;
    push    g_resolve_state
    call    D3D_STATE_SAVE
    push    2                             ; filter (linear, as Present)
    push    D3D_DEV + 0x2150              ; src: AA back buffer
    push    g_resolve_surf                ; dst: 1x resolve surface
    push    g_resolve_state
    call    D3D_AACOPY_SETUP
    ; D3D's AA copy sets ALPHAOP=DISABLE (RGB only, alpha = diffuse =
    ; 1.0) - fine for Present, but the sun pass (0x71D00) writes its geometry
    ; occlusion mask into back buffer ALPHA and 0x719B0 reads it back through
    ; the screen texture. Copy alpha too, else the sun/godray is never occluded.
    push    dword [D3D_TSS0 + TSS_ALPHAARG1*4]   ; restored below (not in D3D's save list)
    push    2                             ; D3DTA_TEXTURE
    push    TSS_ALPHAARG1
    push    0
    call    D3D_SET_TSS
    push    2                             ; D3DTOP_SELECTARG1 (ALPHAOP is in the save list)
    push    TSS_ALPHAOP
    push    0
    call    D3D_SET_TSS
    call    D3D_FLUSH_STATE               ; setup already flushed once; re-emit the combiner
    push    D3D_DEV
    call    D3D_STARTPUSH
    mov     ecx, [g_pp + 0x10]
    mov     edx, ecx
    shr     ecx, 4
    and     ecx, 0xF
    and     edx, 0xF
    mov     esi, [g_res_W]                ; only the logical region (480W:
    mov     [g_resolve_rect + 8], esi     ; 854x480 of 1280x720 -> 2.25x less work)
    mov     esi, [g_res_H]
    mov     [g_resolve_rect + 12], esi
    push    g_resolve_rect
    push    edx                           ; sy
    push    ecx                           ; sx
    push    eax                           ; push buffer
    mov     edi, eax                      ; quad start
    mov     [g_rs_fx], ecx
    mov     [g_rs_fy], edx
    call    D3D_AA_QUAD
    ; (dynamic res only): the resolve copy (zoom/cloak screen
    ; texture) lands -0.65 px off -> u -= 0.65*sx, v -= 0.65*sy
    cmp     dword [g_res_cur], 6
    jne     .nrs
    lea     ecx, [edi + 0x26*4]
    cmp     eax, ecx
    jne     .nrs
    mov     ecx, 0x18
.rv:fild    dword [g_rs_fx]
    fmul    dword [k_rs_off]
    fsubr   dword [edi + ecx*4 + 8]
    fstp    dword [edi + ecx*4 + 8]
    fild    dword [g_rs_fy]
    fmul    dword [k_rs_off]
    fsubr   dword [edi + ecx*4 + 12]
    fstp    dword [edi + ecx*4 + 12]
    add     ecx, 4
    cmp     ecx, 0x24
    jb      .rv
.nrs:
    mov     [D3D_DEV], eax
    push    g_resolve_state
    call    D3D_STATE_RESTORE
    pop     eax                           ; old ALPHAARG1
    push    eax
    push    TSS_ALPHAARG1
    push    0
    call    D3D_SET_TSS
    VSK_FIX                               ; Halo's shader / cache / hw 0-1 (mid object pass, camo)
    GOWN_E  GOR_RESOLVE, GO_COPY | GO_KEEPRT   ; (stage 0 / combiners re-armed for Halo's next draw)
    inc     dword [g_resolve_count]
    inc     dword [g_resolve_frame_n]
    mov     eax, [D3D_DEV]
    mov     [g_resolve_push], eax
.x: popad
    popfd
    ret

g_rs_fx: dd 1
g_rs_fy: dd 1

screen_tex_hook:
    HOOK_ENTER screen_tex_hook
%ifdef TELEM
    call    rt74_tex                      ; render-target map probe (62_telem.asm)
%endif
    cmp     dword [esp + 4], 3            ; stage 0-2 now holds a render target
    jae     .st                           ; (zoom: that row maps an RT, not a mask)
    push    eax
    mov     eax, [esp + 8]
    mov     byte [g_zoom_mask + eax], 0
    pop     eax
.st:test    cx, cx
    jnz     .orig
    cmp     dword [g_resolve_va], 0
    je      .orig
    call    msaa_resolve
.orig:
    push    ecx                           ; displaced: push ecx; push esi; movsx ecx,cx
    push    esi
    movsx   ecx, cx
    HOOK_EXIT screen_tex_hook
    jmp     SCREEN_TEX_FN + 5

ALIGN 4
g_resolve_va:    dd 0
g_resolve_frame: dd -1
g_resolve_push:  dd 0
g_resolve_count: dd 0
    FR_GUARD_BEGIN g_resolve_surf
g_resolve_surf:  times 6 dd 0
    FR_GUARD_END g_resolve_surf
    FR_GUARD_BEGIN g_resolve_rect
g_resolve_rect:  dd 0, 0, 1280, 720
    FR_GUARD_END g_resolve_rect
g_resolve_frame_n: dd 0                   ; resolves this frame (stats)
g_resolve_last_n:  dd 0
    FR_GUARD_BEGIN g_resolve_state
g_resolve_state: times 0x300 db 0         ; D3D saves 0x258 bytes
    FR_GUARD_END g_resolve_state
    FR_GUARD_BEGIN g_vsk
g_vsk:           times 9 dd 0             ; struct gpu_vsk (VSK_KEEP / VSK_FIX; sites never nest)
    FR_GUARD_END g_vsk

; ---------------------------------------------------------------------------
; ---------------------------------------------------------------------------
; AA + dynamic-resolution 1x composite (g_aa1x_en): upscale into a 1x physical-size
; surface S, draw the HUD into S (Halo screen target 0x2E35A4 + render target),
; and let Present's copy at 0x1853A0 read S 1:1 (filter 2, quad factors 1).
; This avoids stretching into an AA back buffer and filtering a second time,
; which blurs the image and costs ~4.5 ms at 2x / 6 ms at 4x. The AA back buffer
; holds only the 3D scene.
; ---------------------------------------------------------------------------
aa1x_alloc:                               ; res_switch .ha (every switch): IR mode + MSAA -> S; else free it
    pushad
    cmp     dword [g_resolve_va], 0
    je      .free
    cmp     dword [g_ir], 0
    je      .free
    cmp     dword [g_aa1x_va], 0
    jne     .x
    mov     ebx, [D3D_DEV + 0x2168 + 0x10]    ; template: front (1x, phys size)
    test    ebx, ebx
    jz      .x
    cmp     dword [D3D_DEV + 0x2168 + 4], 0
    je      .x
    mov     eax, ebx
    shr     eax, 24
    inc     eax
    shl     eax, 6                            ; pitch
    mov     ecx, ebx
    shr     ecx, 12
    and     ecx, 0xFFF
    inc     ecx
    imul    eax, ecx
    add     eax, 0x3FFF
    and     eax, ~0x3FFF
    push    0x404
    push    0x4000
    push    0x07FFAFFF
    push    0
    push    eax
    call    fb_pool_alloc
    test    eax, eax
    jz      .x
    mov     [g_aa1x_va], eax
    mov     esi, D3D_DEV + 0x2168
    mov     edi, g_aa1x_surf
    mov     ecx, 6
    rep     movsd
    and     eax, 0x0FFFFFFF
    mov     [g_aa1x_surf + 4], eax
    mov     dword [g_aa1x_surf + 8], 0
    mov     dword [g_aa1x_surf + 0x14], 0
    mov     eax, [g_aa1x_surf]
    and     eax, 0xFFFF0000
    or      eax, 0x100                        ; (refcount high, as the resolve / temp surfaces)
    mov     [g_aa1x_surf], eax
    jmp     .x
.free:
    call    aa1x_free
.x: popad
    ret
aa1x_free:
    pushad
    mov     eax, [g_aa1x_va]
    test    eax, eax
    jz      .x
    mov     dword [g_aa1x_va], 0
    mov     dword [g_aa1x_surf + 4], 0
    push    eax
    call    fb_pool_free
.x: popad
    ret
; hy_upscale: use the 1x composite this frame? EAX = 1 / 0
aa1x_use:
    xor     eax, eax
    cmp     byte [g_aa1x_en], 0
    je      .r
    cmp     dword [g_aa1x_va], 0
    je      .r
    cmp     dword [g_resolve_va], 0
    je      .r
    cmp     dword [g_hy_tmp], g_resolve_surf
    jne     .r
    inc     eax
.r: ret
; end of hy_upscale (state restored): render target + Halo's screen target = S for the HUD
aa1x_begin:
    pushad
    mov     eax, [0x2E35A4]
    mov     [g_aa1x_halo_bb], eax
    mov     dword [0x2E35A4], g_aa1x_surf
    GOWN_B  GOR_HYRT                      ; render-target hand-over (D3D's SetRenderTarget only)
    push    D3D_DEV + 0x219C
    push    g_aa1x_surf
    call    D3D_SETRT
    GOWN_E  GOR_HYRT, 0
    mov     byte [g_aa1x_on], 1
    inc     dword [g_aa1x_count]
    popad
    ret
; present_hook before D3D_PRESENT: targets back; Present copies from S (aa1x_setup_hook / aa_copy_hook)
aa1x_present:
    cmp     byte [g_aa1x_on], 0
    je      .r
    pushad
    mov     byte [g_aa1x_on], 0
    mov     eax, [g_aa1x_halo_bb]
    mov     [0x2E35A4], eax
    GOWN_B  GOR_HYRT
    push    D3D_DEV + 0x219C
    push    D3D_DEV + 0x2150
    call    D3D_SETRT
    GOWN_E  GOR_HYRT, 0
    mov     byte [g_aa1x_pres], 1
    popad
.r: ret
; CALL 0x184D80 @0x18544C (Present_aa: setup(state, dst front, src AA bb, filter))
aa1x_setup_hook:
    HOOK_ENTER aa1x_setup_hook
    cmp     byte [g_aa1x_pres], 0
    HOOK_TAILCC e, D3D_AACOPY_SETUP, aa1x_setup_hook
    mov     dword [esp + 12], g_aa1x_surf     ; src = S
    mov     dword [esp + 16], 2               ; 1:1 linear (no AA / quincunx filter)
    HOOK_EXIT aa1x_setup_hook
    jmp     D3D_AACOPY_SETUP
ALIGN 4
g_aa1x_va:      dd 0
    FR_GUARD_BEGIN g_aa1x_surf
g_aa1x_surf:    times 6 dd 0
    FR_GUARD_END g_aa1x_surf
g_aa1x_halo_bb: dd 0
g_aa1x_count:   dd 0
g_aa1x_en:      db 1                      ; PC-pokeable A/B: 0 stretches into the AA back buffer
g_aa1x_on:      db 0
g_aa1x_pres:    db 0
g_aa1x_pass:    db 0
g_aa1p:         db 0                      ; governor one pass (PC poke): stretch straight from the AA back buffer, no resolve pass
ALIGN 4
