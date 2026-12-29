; PRESENT PACING: the C side (#55)
; The logic is src/present_pacing.c (frame module): the overlay CPU bracket, the debug-overlay draw decision,
; late_upscale, vsync_apply, the vblank stamp, the Present post-flip pieces and the interpolation wrap bodies
; (option bytes, governor meter, pool allocation). This file keeps the hook entry points the patch table names,
; the exact call order around D3D_PRESENT, the stdcall stack dances, occ_xsave / occ_xrest around the SSE
; interpolation bodies, the CR0.WP code patch of the AA flip argument, and the `equ` aliases for the C-owned
; cells sibling asm files read (47 waits, 60 debug tools, 62 telem; the #370 pattern). The C is integer-only
; (no SSE / MMX), so the stubs need no occ_xsave of their own; they keep every register and EFLAGS the asm
; bodies kept (pushfd / cld around each C call, DF restored by popfd).

g_pw_wait               equ OCC_g_pw_wait       ; limiter / vblank waits (present_pacing.c; 47 / 60 / 62 read it)
g_vbl_tsc               equ OCC_g_vbl_tsc       ; last vblank TSC (62 telem reads it)
g_vbl_per               equ OCC_g_vbl_per       ; refresh period (62 telem reads it)
g_vbl_lim               equ OCC_g_vbl_lim       ; SOFT tear window
g_late_up               equ OCC_g_late_up       ; late_upscale stretched this Present
g_ip_low                equ OCC_g_ip_low        ; constant-lag interpolation (always on)
g_pffix                 equ OCC_g_pffix         ; per-frame nodes follow the blended root
pp_flip_arg             equ OCC_pp_flip_arg     ; AA/copy flip argument vsync_apply chose (0x300 / 0x304)

; CreateDevice call hook (0x7FB7A): capture Halo's present parameters (the 16 dwords at entry [esp + 0x20])
; into g_boot_pp, then tail-jump with the caller's stdcall stack untouched. EAX / ECX / EDX / EFLAGS kept by
; the stub, ESI / EDI callee-saved in C: every register the asm copy kept is kept.
createdevice_hook:
    pushfd
    cld
    push    eax
    push    ecx
    push    edx
    push    g_boot_pp
    push    dword [esp + 40]              ; pp (entry [esp + 0x20], five pushes down)
    call    OCC_pp_createdevice_c
    add     esp, 8
    pop     edx
    pop     ecx
    pop     eax
    popfd
    jmp     D3D_CREATEDEVICE

; Present call hook (0x7EF85): present, then apply a pending mode switch. The call order around D3D_PRESENT
; is the contract (docs/modules/frame.md): GPU mark, overlay bracket, ovl_gmark, late_upscale, vsync_apply,
; hy_rtt_present, aa1x_present, the TELEM / hybrid fences, the flip, pp_gmark, the end-of-frame probe; then
; the post-flip block under pushad / pushfd. Only the bracket stamps and the state pieces are C calls.
present_hook:
    pop     dword [present_ret]
    push    eax
    mov     eax, GM_PRESENT                   ; GPU timing: end of frame
    call    gpu_mark                          ; (before our overlay, so the HUD phase is the game's HUD only)
    pop     eax
    pushfd                                    ; overlay CPU bracket open (present_pacing.c pp_ovl_begin_c):
    cld                                       ; stamp + GPU-wait snapshot; eax / ecx / edx / EFLAGS kept
    push    eax
    push    ecx
    push    edx
    push    g_wait_run
    call    OCC_pp_ovl_begin_c
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
    popfd
    DEV_BEGIN dev_overlay
    call    dbg_overlay_late              ; stats / capture prompt on top of everything
    pushfd                                    ; bracket close: net of the GPU waits inside it, booked to
    cld                                       ; OVL_CPU and published in g_ovl_fr (governors exclude it)
    push    eax
    push    ecx
    push    edx
    push    g_ovl_fr
    push    g_wait_run
    call    OCC_pp_ovl_end_c
    add     esp, 8
    pop     edx
    pop     ecx
    pop     eax
    popfd
    DEV_END dev_overlay
    call    ovl_gmark                         ; GPU time after the overlay
    call    late_upscale                  ; split screen 480W + MSAA
    call    vsync_apply                   ; VSYNC: right before the flip
    call    hy_rtt_present                ; governor 3D still in the temp (no HUD hook this frame) -> stretch now
    call    aa1x_present                  ; governor AA + dyn: targets back, Present copies the 1x composite
%ifdef TELEM
    call    cv0_p0                        ; culler v2 V0 fence right before the flip (40_gpu_timing.asm)
%endif
    pushfd                                ; #1171 Slice 1: triple-buffer flip-ring tick (no-SSE, preserves regs)
    cld
    push    eax
    push    ecx
    push    edx
    push    dword [g_cur_physH]
    call    OCC_pp_tb_tick_c
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
    popfd
%ifdef OCC_HYB
    call    hyb_p0                        ; D-STALL - our target bound, D3D defers FLIP_STALL behind N+1's depth pass
%endif
    call    fl0_gmark                     ; #1171: GPU timestamp right before D3D_PRESENT (real FLIP wait start)
    call    D3D_PRESENT                   ; stdcall, consumes caller's args
    mov     byte [g_aa1x_pres], 0
    call    pp_gmark                      ; governor GPU time of Present's copy / flip (+ our overlay)
%ifdef TELEM
    call    t0d_pr                        ; end-of-frame fence probe (bit 32) right after Present (40_gpu_timing.asm)
%endif
    pushfd                                    ; Present copied 1:1 after a late upscale: back to IR state
    cld
    push    eax
    push    ecx
    push    edx
    push    g_ir
    call    OCC_pp_late_up_restore_c
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
    popfd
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
    push    eax                           ; 1 = a batch mode was chosen with the arena off: same-mode switch
    call    OCC_pp_shb_chosen_c           ; after the next Present (present_pacing.c)
    add     esp, 4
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
    cld                                   ; stats: resolves / hybrid this frame (present_pacing.c)
    call    OCC_pp_resolve_latch_c
    call    hybrid_end                    ; back to the 854x480 state for the next frame
    cld                                   ; a pending mode switch, taken once (present_pacing.c):
    push    dword [g_boot_pp]             ; never captured -> can't reset
    call    OCC_pp_res_take_c
    add     esp, 4
    test    eax, eax
    js      .x
    call    res_switch
.x: call    tsc_calibrate                 ; CPU clock measured from boot on
    call    dyn_tick                      ; dynamic resolution controller
    call    sync_screen_alias
    call    loading_override_present
    call    gov_tick                      ; frame-rate governor / CPU budget
    call    occ_pub                       ; culler publish
    call    popts_hotkey                  ; menu ADAPTIVE QUALITY / OCCLUSION apply + BACK combos
    DEV_BEGIN dev_present
%ifdef PLAYTEST
    call    pt_tick                       ; bug snapshot in progress (core.bin copy)
%endif
%ifdef TELEM
    call    telem_file_tick               ; telemetry ring -> D:\h720dev\telem\telemNNNN.bin when asked
%endif
    cld
    call    OCC_dbg_present_tick_c        ; screenshot combo poll (release takes shot directly; 1=dyn_test, 2=pt_snapshot)
    cmp     eax, 1
    je      .shot_dyn
%ifdef PLAYTEST
    cmp     eax, 2
    je      .shot_pt
%endif
    jmp     .shot_done
.shot_dyn:
    call    dyn_test_shot
    jmp     .shot_done
%ifdef PLAYTEST
.shot_pt:
    call    pt_snapshot
%endif
.shot_done:
    cld
    call    OCC_dbg_present_tail_c        ; deferred ini_save + 1 Hz stats_tick
    DEV_END dev_present
    cld
    call    OCC_pp_frame_end_c            ; #1206: release MEM_LIFE_FRAME culler scratch after occ_pub, then mem_frame_tick()
    cld
    call    OCC_sv_tick                   ; save scan / staged import (main menu only, <= 8 ms)
%ifdef PLAYTEST
    cld                                   ; #763 S2 heartbeat (playtest.c wd_beat; dev + playtest only, 0 B in
    call    OCC_pp_wd_beat_arg_c          ; release): a loading screen or a Bink movie = the long limit
    push    eax
    call    OCC_wd_beat                   ; (general registers only)
    add     esp, 4
%endif
    popfd
    popad
    jmp     [present_ret]
present_ret: dd 0

; Draw the debug overlay at Present, after cinematic letterbox 0x5D340. 4:3 modes: 640x480
; UI bounds; HD modes: 854x480 layout on the full 16:9 viewport. The decision and the bounds/viewport
; save-set-restore are C (pp_dbg_overlay_late_c); the stub passes the asm entry points and cells it needs.
dbg_overlay_late:
    pushfd
    pushad
    cld
    movzx   eax, byte [g_hd]
    push    viewport_full
    push    eax
%ifdef PLAYTEST
    push    pt_overlay_flags              ; snapshot notice / pause-menu build tag
    push    pt_draw
%else
    push    0
    push    0
%endif
    call    OCC_pp_dbg_overlay_late_c
    add     esp, 16
    popad
    popfd
    ret

; Called from present_hook before Present. Split screen in 480P WIDE / DYN
; (hybrid path did not run because there are 2+ views): stretch the
; logical image to the full screen once, here, right before presenting.
; The decision and state are C (pp_late_upscale_c); hy_upscale is passed in.
late_upscale:
    pushfd
    pushad
    cld
    push    dword [g_pp + 0x10]           ; MultiSampleType (multisample only)
    push    g_ir
    push    hy_upscale
    call    OCC_pp_late_upscale_c
    add     esp, 12
    popad
    popfd
    ret

; AA/copy Present uses an AA buffer plus two fronts: triple buffering

; VSYNC : D3D reads the device's presentation interval (dev+0x2B64,
; copied from pp+0x30 by InitFB) on every Present: 0x80000000 IMMEDIATE ->
; flip without waiting for vblank (0x300 instead of 0x304 / AA path flips
; right after the copy). ON = Halo's own interval (boot pp; 1 if that was
; IMMEDIATE); SOFT / ADAPTIVE flip a late frame at once (no V-sync OFF, D-arch-77).
; The mode / late / tear decision, the frame-rate target word and the device
; interval write are C (pp_vsync_apply_c, right before the flip, all registers
; / flags kept); only the AA flip argument's code patch stays here: the
; AA/copy Present always takes D3D's 2-front path (patches at 0x1853C3 /
; 0x185461: its IMMEDIATE branch copied into the DISPLAYED front without
; rotating -> diagonal tear with an immediate flip, and switching between
; the two flip-queue sequences hung the GPU), so only its flip argument
; (imm @0x185544) follows the option. Code write -> CR0.WP off.
vsync_apply:
    pushad
    pushfd
    cld
%ifdef TELEM
    push    g_tl_late                     ; this frame was late (62_telem.asm)
%else
    push    0
%endif
    push    dword [g_boot_pp + 0x30]      ; Halo's own presentation interval
    push    dword [g_cur_physH]           ; 1080I never tears
    call    OCC_pp_vsync_apply_c
    add     esp, 12
    mov     ecx, [pp_flip_arg]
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
    popfd                                 ; close cli window before TELEM calls (0 B release delta)
%ifdef TELEM
    pushfd
    cld
    call    OCC_pp_now_c                  ; frame-start stamp in EBP for telem_frame_start (62_telem.asm)
    mov     ebp, eax
    call    telem_frame_start             ; slow-down accounting boundary, no pacing wait
    popfd
%endif
    popad
    ret

; vblank interrupt callback 0xBB4E0 (Halo's vblank counter 0x1F8C80++): JMP here.
; Keeps the TSC of the last vblank + the refresh period (for TEAR TOP 10%):
; the stamp and period filter are C (pp_vbl_tick_c, integer-only). EAX / EDX
; are dead as in the asm body (EAX is reloaded with the displaced counter
; read); ECX and EFLAGS are kept by the stub, EBX / ESI / EDI / EBP are
; callee-saved in C.
vbl_hook:
    pushfd
    cld
    push    ecx
    call    OCC_pp_vbl_tick_c
    pop     ecx
    popfd
    mov     eax, [0x1F8C80]               ; displaced (5 bytes)
    jmp     0x0BB4E5

; INTERPOLATION (src/interp.c). CALL 0x109760 @0xFAB11 (one game tick, no register args):
; snapshot the state the tick replaces. The option byte, the governor meter
; and the ip_tick call are C (pp_ip_tick_c); occ_xsave / occ_xrest stay here
; around the SSE body, and the attribution tail is unchanged.
ip_tick_wrap:
    pushad
    pushfd
    cld
    call    occ_xsave
    movzx   eax, byte [IP_EN_SRC]         ; g_ip_en, or the rating build's byte (recipe define)
    push    eax
    call    OCC_pp_ip_tick_c
    add     esp, 4
    call    occ_xrest
    popfd
    popad
    jmp     OCC_fa_s_tick                     ; TICK excludes the interpolation snapshot
%ifdef DETCTR
g_b42_stop_tick equ OCC_b42_stop_tick          ; stop check runs inside fa_s_tick's wrapped call
%endif
; CALL 0xBCB30 @0xBD977 (render frame, stdcall: double dt): blend -> render -> restore.
; The option bytes and the once-only pool allocation are C (pp_ip_render_pre_c,
; before occ_xsave as the asm allocation was); the metered ip_begin / ip_end
; calls are C inside occ_xsave / occ_xrest; the stock call's ret 8 stack
; dance stays here.
ip_render_wrap:
    pushad
    pushfd
    cld
    movzx   eax, byte [IP_EN_SRC]
    push    eax
    call    OCC_pp_ip_render_pre_c
    add     esp, 4
    call    occ_xsave
    call    OCC_pp_ip_begin_c
    call    occ_xrest
    popfd
    popad
    pop     dword [ip_ret]
    call    0x0BCB30                          ; ret 8 consumes the caller's argument
    pushad
    pushfd
    cld
    call    occ_xsave
    call    OCC_pp_ip_end_c
    call    occ_xrest
    popfd
    popad
    push    dword [ip_ret]
    ret
ALIGN 4
ip_ret:          dd 0
