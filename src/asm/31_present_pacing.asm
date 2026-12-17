createdevice_hook:
    push    esi
    push    edi
    push    ecx
    mov     esi, [esp + 12 + 0x14]        ; pp (5th arg)
    mov     edi, g_boot_pp
    mov     ecx, 16
    rep     movsd
    pop     ecx
    pop     edi
    pop     esi
    jmp     D3D_CREATEDEVICE

; Present call hook (0x7EF85): present, then apply a pending mode switch
present_hook:
    pop     dword [present_ret]
    push    eax
    mov     eax, GM_PRESENT                   ; GPU timing: end of frame
    call    gpu_mark                          ; (before our overlay, so the
    push    edx                               ; HUD phase is the game's HUD only)
    rdtsc
    mov     [g_ovl_t0], eax
    mov     eax, [g_wait_run]                 ; minus GPU waits inside it
    mov     [g_ovl_w0], eax
    pop     edx
    pop     eax
    DEV_BEGIN dev_overlay
    call    dbg_overlay_late              ; stats / capture prompt on top of everything
    push    eax
    push    edx
    rdtsc
    sub     eax, [g_ovl_t0]
    mov     edx, [g_wait_run]
    sub     edx, [g_ovl_w0]
    cmp     edx, eax
    jbe     .ow
    mov     edx, eax
.ow:sub     eax, edx
    add     [OCC_pf_c_ovl], eax               ; the profiling module's OVL_CPU (pf_frame closes it)
    mov     [g_ovl_fr], eax                   ; this frame's overlay CPU (governors exclude it)
    pop     edx
    pop     eax
    DEV_END dev_overlay
    call    ovl_gmark                         ; GPU time after the overlay
    call    late_upscale                  ; split screen 480W + MSAA
    call    vsync_apply                   ; VSYNC: right before the flip
    call    hy_rtt_present                ; governor 3D still in the temp (no HUD hook this frame) -> stretch now
    call    aa1x_present                  ; governor AA + dyn: targets back, Present copies the 1x composite
%ifdef TELEM
    call    cv0_p0                        ; culler v2 V0 fence right before the flip (40_gpu_timing.asm)
%endif
%ifdef OCC_HYB
    call    hyb_p0                        ; D-STALL - our target bound, D3D defers FLIP_STALL behind N+1's depth pass
%endif
    call    D3D_PRESENT                   ; stdcall, consumes caller's args
    mov     byte [g_aa1x_pres], 0
    call    pp_gmark                      ; governor GPU time of Present's copy / flip (+ our overlay)
%ifdef TELEM
    call    t0d_pr                        ; end-of-frame fence probe (bit 32) right after Present (40_gpu_timing.asm)
%endif
    cmp     dword [g_late_up], 0
    je      .nolate
    mov     dword [g_late_up], 0
    mov     dword [g_ir], 1               ; Present copied 1:1, back to IR state
.nolate:
    pushad
    pushfd
    call    gpu_frame                     ; GPU timing (results of frame-2)
%ifdef TELEM
    cld                                   ; MEM v0 clock + I4 leak check (gpu_arena.c mm_frame, general regs only)
    call    OCC_mm_frame
    call    OCC_cm_frame                  ; BACK+L3 active-camo toggle (#51, src/dev/camo.c; general regs only)
%endif
%ifdef SHB_DEV
    cld                                   ; owner shadow-batch pad switch + label (owner-test builds only)
    push    ab_slots
    call    OCC_shb_tick
    add     esp, 4
    test    eax, eax                      ; 1 = a batch mode was chosen with the arena off: same-mode switch after the next Present
    jz      .nsw
    cmp     dword [g_res_pending], -1
    jne     .nsw
    mov     eax, [g_res_cur]
    mov     [g_res_pending], eax
.nsw:
%endif
%ifdef TELEM
    cld                                   ; #147: BACK+RIGHT 16-bit vs 32-bit quarter A/B switch (dev builds)
    push    ab_slots
    call    OCC_ar_q16_ab_tick
    add     esp, 4
    test    eax, eax
    jz      .qnsw
    cmp     dword [g_res_pending], -1
    jne     .qnsw
    mov     eax, [g_res_cur]
    mov     [g_res_pending], eax
.qnsw:
%endif
%ifdef DETCTR                                 ; (#796: the empty pass is a --det-ctr build's)
    cmp     dword [OCC_gpass_on], 0       ; (6): empty pass span meter (frame-2 readback)
    je      .ngp
    call    occ_xsave
    push    dword [g_gcal]
    call    OCC_gspan_frame
    add     esp, 4
    call    occ_xrest
.ngp:
%endif
    mov     eax, [g_resolve_frame_n]      ; stats: resolves / hybrid this frame
    mov     [g_resolve_last_n], eax
    mov     dword [g_resolve_frame_n], 0
    call    hybrid_end                    ; back to the 854x480 state for the next frame
    mov     eax, [g_res_pending]
    cmp     eax, -1
    je      .x
    mov     dword [g_res_pending], -1
    cmp     dword [g_boot_pp], 0          ; never captured -> can't reset
    je      .x
    call    res_switch
.x: call    tsc_calibrate                 ; CPU clock measured from boot on
    call    dyn_tick                      ; dynamic resolution controller
    call    sync_screen_alias
    call    loading_override_present
    call    dbg_present_tick              ; screenshot / ini save / stats (PART 4)
    cld
    call    OCC_sv_tick                   ; save scan / staged import (main menu only, <= 8 ms)
%ifdef PLAYTEST
	movzx eax, byte [g_loading_seen]	; #763 S2 heartbeat (playtest.c wd_beat; dev + playtest only, 0 B in release): a loading screen
	cmp byte [BINK_PLAYING], 0		; or a Bink movie (the test vsync_apply makes) = the kernel watchdog's long limit
	je .wdb
	cmp dword [BINK_HANDLE], 0
	je .wdb
	or al, 1
.wdb:	push eax				; (DF is clear: cld above, and sv_tick returns with it clear)
	call OCC_wd_beat			; (general registers only)
	add esp, 4
%endif
    popfd
    popad
    jmp     [present_ret]
present_ret: dd 0

; Draw the debug overlay at Present, after cinematic letterbox 0x5D340. 4:3 modes: 640x480
; UI bounds; HD modes: 854x480 layout on the full 16:9 viewport.
dbg_overlay_late:
    pushfd
    pushad
    cmp     dword [g_cap_state], 0
    jne     .go
%ifdef PLAYTEST
    call    pt_overlay_flags              ; snapshot notice / pause-menu build tag
    test    eax, eax
    jnz     .go
%endif
    mov     al, [st_lv]
    or      al, [set_pstats]
    jz      .x
.go:cmp     byte [g_hd], 0
    jne     .hd
    mov     dword [g_st_x1], 632
    call    dbg_draw_overlay
    jmp     .x
.hd:push    dword [0x2FC6F4]              ; 854x480 layout on the full
    push    dword [0x2FC6F8]              ; viewport
    mov     dword [0x2FC6F4], 0
    mov     dword [0x2FC6F8], 0x04720280  ; 1138x640 (x1 << 16 | y1): the
    mov     dword [g_st_x1], 1132         ; overlay at 3/4 of the 854x480 size
    push    viewport_full
    mov     eax, D3D_SetViewport
    call    eax
    call    dbg_draw_overlay
    pop     dword [0x2FC6F8]
    pop     dword [0x2FC6F4]
    push    viewport_full
    mov     eax, D3D_SetViewport
    call    eax
.x: popad
    popfd
    ret

; Called from present_hook before Present. Split screen in 480P WIDE / DYN
; (hybrid path did not run because there are 2+ views): stretch the
; logical image to the full screen once, here, right before presenting.
late_upscale:
    pushfd
    pushad
    cmp     dword [g_hy_active], 0        ; hybrid already upscaled (single window)
    jne     .x
    cmp     dword [g_res_cur], 6                ; DYN_MODE
    je      .lu
    cmp     dword [g_res_cur], 2                ; HY_MODE (480P WIDE)
    jne     .x
.lu:
    cmp     dword [g_ir], 0
    je      .x
    test    dword [g_pp + 0x10], 0x1000   ; multisample only (1x1 copy type is fine)
    jz      .x
    call    hy_upscale
    test    eax, eax
    jz      .x
    mov     dword [g_resolve_push], 0
    mov     dword [g_ir], 0               ; aa_copy_hook: no texcoord scaling this Present
    mov     dword [g_late_up], 1
.x: popad
    popfd
    ret
g_late_up: dd 0

; AA/copy Present uses an AA buffer plus two fronts: triple buffering

; VSYNC : D3D reads the device's presentation interval (dev+0x2B64,
; copied from pp+0x30 by InitFB) on every Present: 0x80000000 IMMEDIATE ->
; flip without waiting for vblank (0x300 instead of 0x304 / AA path flips
; right after the copy). ON = Halo's own interval (boot pp; 1 if that was
; IMMEDIATE); SOFT / ADAPTIVE flip a late frame at once (no V-sync OFF, D-arch-77).
vsync_apply:
    ; governor FRAME RATE 30 / 60 (the target), VSYNC ON / SOFT / ADAPTIVE,
    ; Runs right before D3D Present (all registers / flags kept).
    ;  late frame = the vblank counter already reached Halo's target vblank for
    ;  this frame (0x2E3660; the throttle 0xBB060 waited until target-1), so an
    ;  on-vblank flip would show it one refresh late.
    ;  ADAPTIVE: late frames flip immediately (one tear) instead of waiting.
    ;  SOFT: late frames flip immediately only while the
    ;  beam is still in the vblank / top ~10% of the picture (time since the
    ;  vblank interrupt, vbl_hook), where the tear is barely visible.
    pushfd
    pushad
    ; --- effective vsync mode -> BL (0 on, 1 soft, 2 adaptive); 1080I always on
    mov     bl, [set_vsync]
    cmp     bl, 2
    jbe     .vm
    xor     bl, bl
.vm:cmp     dword [g_cur_physH], 1080     ; 1080I immediate flips showed the
    jb      .v0                           ; half-rendered buffer every other frame
    xor     bl, bl                        ; (rapid flashing) -> never tear there
    mov     bh, 1
    jmp     .v1
.v0:xor     bh, bh
.v1:
    ;  loading-screen and Bink movie frames (attract / intro) are not game frames: always
    ; v-synced whatever VSYNC MENU / SP / MP say, never "late" (they are almost always late against Halo's target
    ; vblank, so SOFT / ADAPTIVE tore them).
    cmp     byte [g_loading_seen], 0
    jne     .nogame
    cmp     byte [BINK_PLAYING], 0
    je      .game
    cmp     dword [BINK_HANDLE], 0
    je      .game
.nogame:
    xor     bl, bl
    xor     esi, esi
    jmp     .nl
.game:
    ; --- late?
    xor     esi, esi                      ; ESI = late flag
    mov     eax, [0x1F8C80]               ; vblank counter (lo)
    sub     eax, [0x2E3660]               ; - target vblank (lo)
    js      .nl
    inc     esi
.nl:
    ; Fixed user target for Halo's NEXT frame; never predict or lock a cadence.
    mov     ax, 60
    cmp     byte [set_fps], 0
    jne     .rate
    xor     eax, eax                      ; stock 30 FPS = 2 refreshes
.rate:
    mov     [0x1F8C98], ax
    mov     dword [g_pw_wait], 0          ; limiter/vblank measurement boundary
%ifdef TELEM
    test    esi, esi
    setnz   [g_tl_late]
%endif
    ; --- flip mode -> EDI (1 = immediate)
    xor     edi, edi
    test    bh, bh
    jnz     .fm
    test    esi, esi
    jz      .fm
    cmp     bl, 2
    je      .tear                         ; ADAPTIVE: late -> flip now
    cmp     bl, 1
    jne     .fm                           ; ON
    rdtsc                                 ; SOFT: beam position from the
    sub     eax, [g_vbl_tsc]              ; vblank interrupt time
    mov     ecx, [g_vbl_lim]
    test    ecx, ecx
    jz      .fm
    cmp     eax, ecx
    jae     .fm
.tear:
    inc     dword [OCC_pf_n_tear]             ; the profiling module's TEAR
    inc     edi
.fm:
    mov     eax, 0x80000000
    mov     ecx, 0x300                    ; AA path flip: immediate
    test    edi, edi
    jnz     .w
    mov     ecx, 0x304                    ; ... on vblank
    mov     eax, [g_boot_pp + 0x30]
    cmp     eax, 0x80000000
    jne     .w
    mov     eax, 1
.w: mov     [D3D_DEV + 0x2B64], eax       ; non-AA swap 0x185580 (0x300/0x304 by this)
    ; the AA/copy Present always takes D3D's 2-front path (patches at
    ; 0x1853C3 / 0x185461: its IMMEDIATE branch copied into the DISPLAYED front
    ; without rotating -> diagonal tear with an immediate flip, and switching between
    ; the two flip-queue sequences hung the GPU) - only its flip argument
    ; (imm @0x185544) follows the option. Code write -> CR0.WP off.
    cmp     [0x185544], ecx
    je      .x
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    mov     [0x185544], ecx
    pop     eax
    mov     cr0, eax
.x:
%ifdef TELEM
    rdtsc
    mov     ebp, eax
    call    telem_frame_start             ; slow-down accounting boundary, no pacing wait
%endif
    popad
    popfd
    ret

; vblank interrupt callback 0xBB4E0 (Halo's vblank counter 0x1F8C80++): JMP here.
; Keeps the TSC of the last vblank + the refresh period (for TEAR TOP 10%).
vbl_hook:
    rdtsc
    mov     edx, eax
    sub     edx, [g_vbl_tsc]
    mov     [g_vbl_tsc], eax
    mov     eax, [g_tsc_per_us]
    imul    eax, eax, 12000               ; accept 12..25 ms (50 / 60 Hz)
    cmp     edx, eax
    jb      .o
    mov     eax, [g_tsc_per_us]
    imul    eax, eax, 25000
    cmp     edx, eax
    ja      .o
    mov     [g_vbl_per], edx
    mov     eax, edx                      ; vblank + top 10% of the active lines
    shr     eax, 3                        ; ~ 12.5% + 1.5% of the period
    shr     edx, 6
    add     eax, edx
    mov     [g_vbl_lim], eax
.o: mov     eax, [0x1F8C80]               ; displaced (5 bytes)
    jmp     0x0BB4E5

ALIGN 4
g_pw_wait:    dd 0                        ; limiter / vblank waits (telemetry/dev accounting)
g_vbl_tsc:    dd 0
g_vbl_per:    dd 0
g_vbl_lim:    dd 0
g_ip_low:     db 1                        ; constant-lag interpolation (always on)
g_pffix:      db 1                        ; per-frame nodes follow the blended root
ALIGN 4
%define IP_MAXOBJ_      2048
%define IP_POOL_FLOATS  65536                 ; 256 KB each: prev nodes / saved current nodes
%define IP_AUX_BYTES_   ((65536 / 13 + 1) * 8 + 2048 * 21)   ; = interp.c IP_AUX_BYTES
; INTERPOLATION (src/interp.c). CALL 0x109760 @0xFAB11 (one game tick, no register args):
; snapshot the state the tick replaces.
ip_tick_wrap:
    pushad
    pushfd
    movzx   eax, byte [IP_EN_SRC]
    mov     [OCC_ip_on], eax
    call    occ_xsave
    RT_RDTSC                                  ; governor interpolation meter (governor's estimate of the ip lever)
    mov     [ipm_t], eax
    call    OCC_ip_tick
    RT_RDTSC
    sub     eax, [ipm_t]
    add     [OCC_gov_cyc_ip], eax
    call    occ_xrest
    popfd
    popad
    jmp     OCC_fa_s_tick                     ; TICK excludes the interpolation snapshot
%ifdef DETCTR
g_b42_stop_tick equ OCC_b42_stop_tick          ; stop check runs inside fa_s_tick's wrapped call
%endif
; CALL 0xBCB30 @0xBD977 (render frame, stdcall: double dt): blend -> render -> restore.
ip_render_wrap:
    pushad
    pushfd
    movzx   eax, byte [g_ip_low]
    mov     [OCC_ip_low], eax
    movzx   eax, byte [g_pffix]
    mov     [OCC_ip_pffix], eax

    movzx   eax, byte [IP_EN_SRC]
    mov     [OCC_ip_on], eax
    test    eax, eax
    jz      .go
    cmp     dword [OCC_ip_prev], 0            ; pools (title heap), once
    jne     .go
    cmp     byte [ip_alloc_failed], 0
    jne     .go
    push    IP_MAXOBJ_ * 24
    call [0x1D66A0]                        ; ExAllocatePool
    test    eax, eax
    jz      .fail
    mov     ebx, eax
    push    IP_POOL_FLOATS * 4
    call [0x1D66A0]
    test    eax, eax
    jz      .fail
    mov     esi, eax
    push    IP_MAXOBJ_ * 16
    call [0x1D66A0]
    test    eax, eax
    jz      .fail
    mov     edi, eax
    push    IP_POOL_FLOATS * 4
    call [0x1D66A0]
    test    eax, eax
    jz      .fail
    mov     [OCC_ip_save], eax
    mov     dword [OCC_ip_save_n], IP_POOL_FLOATS
    push    IP_AUX_BYTES_                     ; per-frame node detection (optional)
    call [0x1D66A0]
    mov     [OCC_ip_aux], eax
    mov     [OCC_ip_svl], edi
    mov     [OCC_ip_pool], esi
    mov     dword [OCC_ip_pool_n], IP_POOL_FLOATS
    mov     edi, ebx                          ; prev table zeroed (handles 0 = none)
    mov     ecx, IP_MAXOBJ_ * 24 / 4
    xor     eax, eax
    rep     stosd
    mov     [OCC_ip_prev], ebx
    jmp     .go
.fail:
    mov     byte [ip_alloc_failed], 1         ; (a partial set leaks; memory is that low anyway)
.go:call    occ_xsave
    RT_RDTSC
    mov     [ipm_t], eax
    call    OCC_ip_begin
    RT_RDTSC
    sub     eax, [ipm_t]
    add     [OCC_gov_cyc_ip], eax
    call    occ_xrest
    popfd
    popad
    pop     dword [ip_ret]
    call    0x0BCB30                          ; ret 8 consumes the caller's argument
    pushad
    pushfd
    call    occ_xsave
    RT_RDTSC
    mov     [ipm_t], eax
    call    OCC_ip_end
    RT_RDTSC
    sub     eax, [ipm_t]
    add     [OCC_gov_cyc_ip], eax
    call    occ_xrest
    popfd
    popad
    push    dword [ip_ret]
    ret
ip_ret:          dd 0
ipm_t:           dd 0
ip_alloc_failed: db 0
ALIGN 4
