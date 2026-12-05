; DYNAMIC RESOLUTION . Mode 6 = 480P WIDE's hybrid path with a variable
; 3D size: H in [min, max] (16:9, W = H*16/9 rounded to even), output and
; HUD/UI at 720p. dyn_tick (present_hook, after Present) times frames with
; GetTickCount over 8-frame windows against the target (30/60 FPS, vsync):
;   slow window (>110% of target) AND the governor's GPU-limit evidence (gov_gpu_lim)
;                                     -> down to H*sqrt(0.86 target / GPU estimate), 1..3 steps
;   N fast windows (<=103%)           -> one step up (probe); a probe that is
;                                        followed by a drop doubles N (2..64)
; A step = res_compute + res_halo_apply without touching D3D (frame buffers,
; temp and resolve surfaces and the quarter texture stay at MAX size; all
; per-size constants - site table, descriptors, hook variables - follow).
; ---------------------------------------------------------------------------
%define DYN_STEP        36
%define DYN_UP_BASE     2                 ; windows (8 frames) at target before a probe

; called inside res_request_for_map (pushad frame there): EBX = mode in/out
dyn_request:
    push    eax
    push    ecx
    mov     ax, [MAP_TYPE_ADDR]
    cmp     ax, 2
    je      .no                           ; not in the main menu
    mov     cl, [set_dyn_sp]
    cmp     ax, 1
    jne     .t
    mov     cl, [set_dyn_mp]
.t: test    cl, cl
    jz      .no
    mov     ebx, DYN_MODE
    mov     byte [set_vsync], 0           ; frame timing needs vblank pacing (g_req_msaa = the mode's AA, governor )
    mov     eax, 30                       ; governor target = the mode's FRAME RATE (30 / 60)
    cmp     byte [set_fps], 0
    je      .tk
    mov     eax, 60
.tk:mov     [g_dyn_fps], eax
    movzx   eax, byte [set_dyn_max]
    cmp     eax, 5
    jb      .m1
    xor     eax, eax
.m1:movzx   eax, word [dyn_max_tab + eax*2]
    mov     [g_dyn_maxH], eax
    movzx   ecx, byte [set_dyn_min]
    cmp     ecx, 9
    jb      .m2
    xor     ecx, ecx
.m2:movzx   ecx, word [dyn_min_tab + ecx*2]
    cmp     ecx, eax
    jbe     .m3
    mov     ecx, eax                      ; min > max -> fixed at max
.m3:mov     [g_dyn_minH], ecx
    mov     [g_dyn_H], eax                ; start at MAX (buffers sized for it)
    call    dyn_write_mode
    mov     byte [g_dyn_valid], 0
    mov     dword [g_dyn_up_wait], DYN_UP_BASE
    jmp     .x
.no:mov     dword [g_dyn_H], 0
.x: pop     ecx
    pop     eax
    ret

; res_mode_dyn W/H from g_dyn_H
dyn_write_mode:
    push    eax
    push    edx
    mov     eax, [g_dyn_H]
    mov     [res_mode_dyn + 24], eax
    shl     eax, 4
    xor     edx, edx
    push    ecx
    mov     ecx, 9
    div     ecx
    pop     ecx
    inc     eax
    and     eax, ~1
    mov     [res_mode_dyn + 20], eax
    pop     edx
    pop     eax
    ret

; EAX = new H -> apply without a D3D reset
dyn_set_level:
    pushad
    cmp     eax, [g_dyn_minH]
    jge     .lo
    mov     eax, [g_dyn_minH]
.lo:cmp     eax, [g_dyn_maxH]
    jle     .hi
    mov     eax, [g_dyn_maxH]
.hi:cmp     eax, [g_dyn_H]
    je      .x
    mov     [g_dyn_H], eax
    call    dyn_write_mode
    mov     eax, DYN_MODE
    call    res_compute
    ; no GPU idle wait / texture re-create per step (each step used
    ; to stall the pipeline and re-allocate contiguous memory -> slow windows
    ; -> more drops). The quarter effect texture is LINEAR (0x12): created at
    ; MAX/2 by the mode switch, only its Size (W/2 x H/2, pitch kept) changes,
    ; so it samples exactly like a fresh W/2 x H/2 texture. Descriptors are
    ; read when bound -> queued work keeps the old size.
    mov     byte [g_halo_noq], 1
    call    res_halo_apply
    mov     byte [g_halo_noq], 0
    mov     eax, [g_dyn_H]                ; governor what the Halo side has (res_switch compares)
    mov     [g_cur_dynH], eax
    call    quarter_resize
    mov     dword [g_resolve_push], 0
    inc     dword [g_dyn_changes]
    mov     dword [g_dyn_skip], 1
.x: popad
    ret

; tsc_calibrate: TSC cycles per microsecond from GetTickCount (clock
; interrupt, CPU-speed independent) over >= 1 s; keeps g_tsc_per_us
; (733 until the first measurement). Preserves all registers.
tsc_calibrate:
    pushad
    mov     eax, 0x013030                 ; GetTickCount (ms)
    call    eax
    mov     ebx, eax
    call    dyn_clock
    mov     esi, eax
    cmp     dword [g_cal_t0], 0
    je      .set
    mov     ecx, ebx
    sub     ecx, [g_cal_t0]
    cmp     ecx, 1000
    jb      .x
    cmp     ecx, 2500                     ; too long (TSC low dword may wrap) -> restart
    ja      .set
    mov     eax, esi
    sub     eax, [g_cal_tsc0]
    imul    ecx, ecx, 1000                ; us
    xor     edx, edx
    div     ecx
    cmp     eax, 300
    jb      .set
    cmp     eax, 4000
    ja      .set
    mov     [g_tsc_per_us], eax
.set:
    mov     [g_cal_t0], ebx
    mov     [g_cal_tsc0], esi
.x: popad
    ret
ALIGN 4
g_tsc_per_us equ OCC_gov_tsc_us         ; one variable: the C time base pf_tsc_us (src/pf.c, 733 until measured)
g_cal_t0:     dd 0
g_cal_tsc0:   dd 0

dyn_clock:                                ; EAX = TSC low (own label: emu stub)
    push    edx
    rdtsc
    pop     edx
    ret

; quarter_resize: 0x2E35AC (texture) / 0x2E35B4 (its level-0 surface) Size
; -> (H/2-1)<<12 | (W/2-1), pitch bits kept
quarter_resize:
    pushad
    mov     eax, [g_res_H]
    shr     eax, 1
    dec     eax
    shl     eax, 12
    mov     ecx, [g_res_W]
    shr     ecx, 1
    dec     ecx
    or      ecx, eax
    mov     eax, [0x2E35AC]
    call    .one
    mov     eax, [0x2E35B4]
    call    .one
    popad
    ret
.one:
    test    eax, eax
    jz      .r
    mov     edx, [eax + 0x10]
    test    edx, edx                      ; swizzled (no Size) -> leave
    jz      .r
    and     edx, 0xFF000000
    or      edx, ecx
    mov     [eax + 0x10], edx
.r: ret

%define DYN_TEST_FRAMES 4
; dbg_present_tick screenshot press with dyn_test on (mode 6):
; sweep = shot at MAX, every level down to MIN (36-line steps), MAX again
dyn_test_shot:
    pushad
    mov     eax, [g_dyn_maxH]
    call    dyn_set_level
    mov     dword [g_dyn_tseq], 1
    mov     dword [g_dyn_tcount], DYN_TEST_FRAMES
    popad
    ret
dyn_test_step:                            ; countdown hit 0 (from dyn_tick)
    call    take_screenshot
    cmp     dword [g_dyn_tseq], 2
    je      .end
    mov     eax, [g_dyn_H]
    cmp     eax, [g_dyn_minH]
    jle     .back
    sub     eax, 36
    jmp     .set
.back:
    mov     dword [g_dyn_tseq], 2
    mov     eax, [g_dyn_maxH]
.set:
    call    dyn_set_level
    mov     dword [g_dyn_tcount], DYN_TEST_FRAMES
    ret
.end:
    mov     dword [g_dyn_tseq], 0
    ret
g_dyn_test:   dd 0
g_dyn_tcount: dd 0
g_dyn_tseq:   dd 0

; DYNAMIC RESOLUTION controller, once per frame from present_hook: from the
; measured frame time pick the next render height (DYN_STEP granularity)
; within the min/max of the menu setting; idle while loading / switching.
dyn_tick:
    pushad
    cmp     dword [g_res_cur], DYN_MODE
    jne     .off
    cmp     dword [g_res_pending], -1
    jne     .off
    cmp     dword [g_loading_override], 0
    jne     .off
    cmp     dword [g_hy_active], 0
    jne     .x
    ; ini dyn_test=1 -> controller off; screenshot press shoots the
    ; current level, flips max<->min, and shoots again DYN_TEST_FRAMES later
    cmp     dword [g_dyn_test], 0
    je      .ctl
    cmp     dword [g_dyn_tcount], 0
    je      .x
    dec     dword [g_dyn_tcount]
    jnz     .x
    call    dyn_test_step
    jmp     .x
.ctl:
    cmp     dword [g_dyn_force], 0            ; governor forced height -> no controller
    jne     .clr
    cmp     byte [g_gov_en], 0                ; governor the governor drives the size (policy 1 model / 2 history)
    je      .own
    cmp     dword [OCC_gov_policy], 1
    je      .clr
    cmp     dword [OCC_gov_policy], 2
    je      .clr
.own:
    ; Evaluate windows rather than a per-frame EMA: a single missed vblank
    ; under vsync must not drive repeated drops to the minimum resolution.
    ;  8-frame windows of RDTSC frame time (us), mean of the 6 fastest;
    ;  r = avg / B (B = 1e6/TARGET)
    ;  r > 1.10 -> H *= sqrt(1/r) (nearest 36-line step, at least one);
    ;    a single 50 ms frame in 8 (r 1.06) does not count
    ;  r <= 1.03 for up_wait windows (2..16) -> +1 step; a slow window within
    ;    2 windows after = failed probe -> up_wait x2, a survived probe resets it
    ;  frames > 250 ms (load / pause) restart the window
    call    dyn_clock
    mov     ecx, eax
    sub     ecx, [g_dyn_tsc]
    mov     [g_dyn_tsc], eax
    cmp     byte [g_dyn_valid], 0
    jne     .acc
    mov     byte [g_dyn_valid], 1
    jmp     .clr
.acc:
    call    tsc_calibrate                 ; cycles per us measured (1.4 GHz
    mov     eax, ecx                      ; upgrades / overclocks require measured TSC frequency)
    xor     edx, edx
    div     dword [g_tsc_per_us]
    cmp     eax, 250000
    ja      .clr
    mov     ecx, [g_dyn_n]
    mov     [g_dyn_win + ecx*4], eax
    add     [g_dyn_sum], eax
    inc     dword [g_dyn_n]
    cmp     dword [g_dyn_n], 8
    jb      .x
    cmp     dword [g_dyn_skip], 0         ; first window after a level change:
    je      .ns                           ; a switch can cost a frame or two
    mov     dword [g_dyn_skip], 0         ; (Halo re-sizes per-window state) ->
    jmp     .clr                          ; never judge it
.ns:
    ; ---- one window: trimmed mean = (sum - 2 largest) / 6 -> one or two
    ; spikes per window (CPU hitches, streaming: resolution can't fix those)
    ; don't count; B = 1e6/fps
    xor     eax, eax                      ; largest
    xor     edx, edx                      ; second
    xor     ecx, ecx
.tm:mov     esi, [g_dyn_win + ecx*4]
    cmp     esi, eax
    jbe     .t2
    mov     edx, eax
    mov     eax, esi
    jmp     .t3
.t2:cmp     esi, edx
    jbe     .t3
    mov     edx, esi
.t3:inc     ecx
    cmp     ecx, 8
    jb      .tm
    mov     ecx, [g_dyn_sum]
    sub     ecx, eax
    sub     ecx, edx
    mov     eax, ecx
    xor     edx, edx
    mov     ecx, 6
    div     ecx
    mov     ecx, eax                      ; trimmed avg (us)
    mov     eax, 1000000
    xor     edx, edx
    div     dword [g_dyn_fps]
    mov     ebx, eax                      ; B
    imul    eax, ecx, 100                 ; slow?  avg*100 > B*110
    imul    edx, ebx, 110
    cmp     eax, edx
    jbe     .notslow
    mov     dword [g_dyn_good], 0
    ; a slow window moves the size only when the GPU is what holds the frame back (gov.c gov_gpu_evidence,
    ; last governor window: the CPU waited on the GPU, or late with no limiter / vblank slack). Under vsync a frame
    ; is quantised (33.3 when 16.7 is missed): at FRAME RATE 60 any CPU-caused miss read r = 2 here and the size
    ; stepped to the minimum and never came back.
    cmp     dword [OCC_gov_gpu_lim], 0
    je      .clr
    cmp     dword [g_dyn_probe], 0        ; a probe just failed -> wait longer
    je      .s2
    mov     dword [g_dyn_probe], 0
    mov     eax, [g_dyn_up_wait]
    add     eax, eax
    cmp     eax, 16
    jbe     .s3
    mov     eax, 16
.s3:mov     [g_dyn_up_wait], eax
    mov     eax, [g_dyn_H]                ; ... and just undo it (vsync turns a
    sub     eax, DYN_STEP                 ; small overload into a 50 ms frame:
    call    dyn_set_level                 ; r says 1.5 when it is barely over)
    mov     dword [OCC_gov_res_cut_ok], 0     ; estimate is for the old size until GR_CONF windows at this one
    jmp     .clr
.s2:cmp     dword [OCC_gov_res_cut_ok], 0     ; a cut also needs GR_CONF governor windows at this size (else
    je      .clr                          ; gov_gpu_med is still the pre-cut estimate: a 3-step cut repeated ~1.5 s)
    ; newH = H * sqrt(0.86 B / GPU) on the governor's smoothed GPU estimate (gov_gpu_med), not the
    ; vsync-quantised frame time; nearest step, at least one, at most 3 (gov.c GR_MAXSTEP)
    mov     [g_dyn_ema], ecx              ; (avg, kept for the debug view)
    mov     eax, [OCC_gov_gpu_med]
    test    eax, eax
    jnz     .s6
    mov     eax, ebx                      ; no estimate: one step (sqrt(0.86) rounds to H - 1 step or less)
.s6:mov     [g_dyn_gdiv], eax
    fild    dword [g_dyn_H]
    imul    eax, ebx, 86
    xor     edx, edx
    mov     ecx, 100
    div     ecx
    mov     [g_res_tmp], eax
    fild    dword [g_res_tmp]
    fidiv   dword [g_dyn_gdiv]
    fsqrt
    fmulp   st1, st0
    fistp   dword [g_res_tmp]
    mov     eax, [g_res_tmp]
    add     eax, DYN_STEP / 2
    xor     edx, edx
    mov     ecx, DYN_STEP
    div     ecx
    imul    eax, eax, DYN_STEP
    mov     ecx, [g_dyn_H]
    sub     ecx, DYN_STEP
    cmp     eax, ecx
    jle     .s5
    mov     eax, ecx                      ; at least one step
.s5:mov     ecx, [g_dyn_H]
    sub     ecx, 3 * DYN_STEP
    cmp     eax, ecx
    jge     .s4
    mov     eax, ecx                      ; At most 3 steps per window
.s4:call    dyn_set_level
    mov     dword [OCC_gov_res_cut_ok], 0     ; estimate is for the old size until GR_CONF windows at this one
    jmp     .clr
.notslow:
    cmp     dword [g_dyn_probe], 0        ; probe window passed without a slow
    je      .np                           ; one -> it survived: base wait again
    dec     dword [g_dyn_probe]
    jnz     .np
    mov     dword [g_dyn_up_wait], DYN_UP_BASE
.np:
    imul    eax, ecx, 100                 ; at target?  avg*100 <= B*103
    imul    edx, ebx, 103
    cmp     eax, edx
    ja      .clr
    inc     dword [g_dyn_good]
    mov     eax, [g_dyn_good]
    cmp     eax, [g_dyn_up_wait]
    jb      .clr
    mov     dword [g_dyn_good], 0
    mov     eax, [g_dyn_H]
    cmp     eax, [g_dyn_maxH]
    jge     .clr
    add     eax, DYN_STEP
    call    dyn_set_level
    mov     dword [OCC_gov_res_cut_ok], 0     ; estimate is for the old size until GR_CONF windows at this one
    mov     dword [g_dyn_probe], 2        ; a slow window within 2 = failed probe
    jmp     .clr
.off:
    mov     byte [g_dyn_valid], 0
    mov     dword [g_dyn_ema], 0
.clr:
    mov     dword [g_dyn_sum], 0
    mov     dword [g_dyn_n], 0
.x: popad
    ret

ALIGN 4
    FR_GUARD_BEGIN dyn_max_tab
dyn_max_tab:   dw 720, 648, 576, 540, 468   ; all H = 36k -> W = 64k, exact 16:9
    FR_GUARD_END dyn_max_tab
    FR_GUARD_BEGIN dyn_min_tab
dyn_min_tab:   dw 360, 432, 468, 540, 576, 720, 324, 288, 252   ; governor lower minimums appended (ini indices kept)
    FR_GUARD_END dyn_min_tab
g_dyn_H:       dd 0
g_dyn_maxH:    dd 720
g_dyn_minH:    dd 360
g_dyn_last:    dd 0
g_dyn_sum:     dd 0
g_dyn_n:       dd 0
g_dyn_bad:     dd 0
g_dyn_good:    dd 0
g_dyn_probe:   dd 0
g_dyn_up_wait: dd DYN_UP_BASE
g_dyn_changes: dd 0
g_dyn_valid:   db 0
ALIGN 4
g_dyn_tsc:     dd 0
g_dyn_ema:     dd 0
g_dyn_since:   dd 0
g_dyn_hitch:   dd 0
g_dyn_skip:    dd 0
g_dyn_gdiv:    dd 1                       ; GPU us the step-down size is computed from
    FR_GUARD_BEGIN g_dyn_win
g_dyn_win:     times 8 dd 0
    FR_GUARD_END g_dyn_win
k_dyn_drop:    dd 0.97
g_dyn_fps:     dd 30
g_fps_acc:     dd 0
ALIGN 4

; clear_front_buffers : new frame buffers come from the pool and hold
; whatever the previous mode left there; the loading screen (front-buffer
; feedback) and the screen effects would pick that garbage up. Zero every
; 1x surface after the back buffer (dev+0x2168, +0x2180, +0x2198 stops at
; the depth block; AA mode keeps its fronts there too).
clear_front_buffers:
    ; clear all 3 flip-chain surfaces (bb 0x2150 + fronts 0x2168/0x2180)
    ; by their real size (pitch*rows from Size). cleared W*H dwords: at
    ; 1080 the pitch is 10240 (2560 px) -> a quarter of each surface kept old
    ; pool contents (garbage lines flashing between buffers with TB at 1080I).
    pushad
    mov     ebx, D3D_DEV + 0x2150
    mov     ebp, 3
.s: mov     eax, [ebx + 4]                ; Data (physical)
    test    eax, eax
    jz      .n
    cmp     eax, 0x08000000
    jae     .n
    or      eax, 0x80000000
    mov     edi, eax
    mov     edx, [ebx + 0x10]             ; Size: pitch/64-1 <<24 | H-1 <<12 | W-1
    test    edx, edx
    jz      .n
    mov     ecx, edx
    shr     ecx, 24
    inc     ecx
    shl     ecx, 4                        ; pitch in dwords
    shr     edx, 12
    and     edx, 0xFFF
    inc     edx                           ; rows
    imul    ecx, edx
    xor     eax, eax
    rep     stosd
.n: add     ebx, 0x18
    dec     ebp
    jnz     .s
    popad
    ret

; ---------------------------------------------------------------------------
