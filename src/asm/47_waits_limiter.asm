; LOAD stats: CPU time spent blocked per frame, by cause.
;   D3D_BlockOnTime 0x1882D0 (stdcall 2): every CPU wait for the GPU (push
;     buffer full via MakeSpace, flip/resource waits, KickOffAndWaitForIdle)
;   D3DDevice_BlockUntilVerticalBlank 0x181170 (stdcall 0): vsync waits
;   Sleep 0x12EBB (stdcall 1): Halo's frame limiter when not in vblank mode
; CPU % = 1 - (these waits + Halo's flare-result spin + the overlay's own CPU) / frame time.
; GPU EST % = the governor's GPU busy ESTIMATE (g_gt_span; the measured span is g_gt_msp) / GPU frame period.
; Every wait here also joins g_wait_run , which the phase CPU subtracts. Entry JMPs; the displaced
; instructions run in .o.
; ---------------------------------------------------------------------------
ld_bot:
    HOOK_ENTER ld_bot
    DEV_WAIT_BEGIN ld_bot_devwait
    rdtsc
    push    eax                               ; [esp] t0, +4 ret, +8 a1, +12 a2
    push    dword [esp + 12]
    push    dword [esp + 12]
    call    .o
    push    eax
    push    edx
    rdtsc
    sub     eax, [esp + 8]
    DEV_WAIT_END ld_bot_devwait
    call    gw_book
    pop     edx
    pop     eax
    add     esp, 4
    HOOK_EXIT ld_bot
    ret     8
.o: push    ebp                               ; displaced: push ebp; push esi;
    push    esi                               ;            mov esi,[esp+0xc]
    mov     esi, [esp + 0xC]
    jmp     0x1882D6

; gw_book (EAX = TSC): a CPU wait on the GPU -> WAIT GPU (LOAD line), the governor's gw / cpu_us, 106a (g_wait_all)
gw_book:
    add     [g_ld_gpu], eax
    add     [g_gw_gpu], eax                   ; governor CPU waiting on the GPU (never reset)
    add     [g_wait_run], eax                 ; per-phase CPU minus waits
    add     [g_wait_all], eax                 ;
    ret

; (153 F2): the two CPU-waits-on-GPU inside D3D that no meter saw (booked as CPU busy = REST, so the governor
; overstated CPU exactly when GPU-bound). Both now go through gw_book; g_gw_w3 / g_gw_w10 are their own cumulative TSC
; (append-only, never reset: hw.py / tests take deltas).
; W3: JMP from D3D Present 0x185694 (ESI = device): 'at most two frames in flight' - presents issued dev+0x2B60 minus
; flips completed dev+0x2518 (the vblank DPC 0x18A270 / flip software method 0x18A430 increment it) >= 2. Stock loop body.
w3_spin:
    HOOK_ENTER w3_spin
    DEV_WAIT_BEGIN w3_devwait
    rdtsc
    mov     [w3_t0], eax
.l: call    D3D_WAITSTEP                      ; 0x187F50: 400-iteration delay, no yield
    mov     edx, [esi + 0x2518]
    mov     eax, [esi + 0x2B60]
    sub     eax, edx
    cmp     eax, 2
    jae     .l
    rdtsc
    sub     eax, [w3_t0]
    DEV_WAIT_END w3_devwait
    add     [g_gw_w3], eax
    call    gw_book
    HOOK_EXIT w3_spin
    jmp     0x1856AC                          ; inc dword [esi+0x2B60] (EAX / EDX / flags are dead there)
; W10: MakeRequestedSpace 0x1883C0's no-fence branch spins on the GPU's GET (push ring full). JMP at its start 0x188506
; (replaces mov ecx,0x190; EAX / EDX are reloaded in the loop) and at the shared exit 0x188559 (mov ecx,esi; call
; 0x188030), which the fence path (BlockOnFence = ld_bot, already booked) reaches too: w10_on tells them apart.
w10_spin:
    HOOK_ENTER w10_spin
    DEV_WAIT_BEGIN w10_devwait
    rdtsc
    mov     [w10_t0], eax
    mov     byte [w10_on], 1
    mov     ecx, 0x190
    HOOK_EXIT w10_spin
    jmp     0x188510
w10_end:
    HOOK_ENTER w10_end
    cmp     byte [w10_on], 0
    je      .o
    mov     byte [w10_on], 0
    push    eax
    push    edx
    rdtsc
    sub     eax, [w10_t0]
    DEV_WAIT_END w10_devwait
    add     [g_gw_w10], eax
    call    gw_book
    pop     edx
    pop     eax
.o: HOOK_EXIT w10_end
    mov     ecx, esi                          ; displaced
    call    0x188030
    jmp     0x188560
ALIGN 4
g_gw_w3:     dd 0                             ; TSC in Present's frames-in-flight spin (cumulative)
g_gw_w10:    dd 0                             ; TSC in MakeRequestedSpace's push-buffer-full GET spin (cumulative)
w3_t0:       dd 0
w10_t0:      dd 0
w10_on:      db 0
ALIGN 4

ld_vbl:
    HOOK_ENTER ld_vbl
    DEV_WAIT_BEGIN ld_vbl_devwait
    push    eax
    push    edx
    rdtsc
    mov     [ld_vbl_t0], eax
    pop     edx
    pop     eax
    call    .o
    push    eax
    push    edx
    rdtsc
    sub     eax, [ld_vbl_t0]
    DEV_WAIT_END ld_vbl_devwait
    add     [g_pw_wait], eax                  ; telemetry: limiter / vblank waits
    add     [g_ld_vbl], eax
    add     [g_wait_all], eax                 ;
    add     [g_wait_run], eax                 ; a vsync wait is not phase CPU (it sat in HUD)
    pop     edx
    pop     eax
    HOOK_EXIT ld_vbl
    ret
.o: mov     eax, [0x192390]                   ; displaced: mov eax,[g_pDevice]
    jmp     0x181175

; LIMIT: Halo's frame limiter 0xBB060 (vblank mode: spins on the vblank
; counter 0x1F8C80 until the frame's target vblank, opt. Sleep(1)); CALL sites ->
; lim_wrap; its time joins the SLEEP / LIMIT wait (Sleep inside not counted twice).
lim_wrap:
    HOOK_ENTER lim_wrap
    pushad                                    ; governor hand the GPU everything queued (HUD / post) BEFORE the
    cmp     dword [D3D_DEV_PTR], 0            ; CPU waits here - it sat in the push buffer until Present
    je      .nk                               ; (HW: GPU HUD phase = the limiter wait, GPU span inflated)
    call    lm_gmark                          ; GPU timestamp at the end of the frame's work (busy model)
    mov     ecx, D3D_DEV
    call    D3D_KICKOFF
.nk:popad
%ifdef TELEM
    call    telem_burn                        ; CPU slow-down emulation (62_telem.asm)
%endif
    push    eax
    push    edx
    rdtsc
    mov     [lim_t0], eax
    DEV_WAIT_BEGIN lim_devwait
    mov     eax, [g_ld_slp]
    mov     [lim_s0], eax
    pop     edx
    pop     eax
    call    0x0BB060
    push    eax
    push    edx
    rdtsc
    sub     eax, [lim_t0]
    DEV_WAIT_END lim_devwait
    add     [g_pw_wait], eax                  ; telemetry: whole limiter wait
    mov     edx, [g_ld_slp]
    sub     edx, [lim_s0]                     ; Sleep(1)s already counted
    sub     eax, edx
    jb      .z
    add     [g_ld_slp], eax
    add     [g_wait_all], eax
    add     [g_wait_run], eax                 ; Limiter wait is excluded from phase CPU
.z: pop     edx
    pop     eax
    HOOK_EXIT lim_wrap
    ret
; g_lm_us: GPU idle at the limiter (IDLE column) = GM_PRESENT stamp - limiter stamp (lm_gmark, 49_gpu_markers; slot LM_SLOT0 0x44E)
ALIGN 4
g_lm_us: dd 0                                 ; GPU us idle in the limiter, frame-2 (gpu_frame)
lim_t0: dd 0
lim_s0: dd 0
ld_slp:
    HOOK_ENTER ld_slp
    DEV_WAIT_BEGIN ld_slp_devwait
    rdtsc
    push    eax                               ; [esp] t0, +4 ret, +8 a1
    push    dword [esp + 8]
    call    .o
    push    eax
    push    edx
    rdtsc
    sub     eax, [esp + 8]
    DEV_WAIT_END ld_slp_devwait
    add     [g_ld_slp], eax
    add     [g_wait_all], eax                 ;
    add     [g_wait_run], eax                 ; Sleep is a wait (lim_wrap adds only what is not Sleep)
    pop     edx
    pop     eax
    add     esp, 4
    HOOK_EXIT ld_slp
    ret     4
.o: push    0                                 ; displaced: push 0; push [esp+8]
    push    dword [esp + 8]
    jmp     0x12EC1

; ld_frame: from gpu_frame (after every Present): frame time (TSC)
ld_frame:
    mov     al, [set_stats]
    or      al, [set_pstats]
    jnz     .on
    xor     eax, eax                          ; overlays off: keep the sums empty
    mov     [g_ovl_cyc], eax                  ; (the CPU % subtracts it)
    mov     [g_ld_gpu], eax
    mov     [g_ld_vbl], eax
    mov     [g_ld_slp], eax
    mov     [ld_prev], eax
%ifdef HANGG
    mov     eax, [OCC_dev_total]             ; stats off: do not charge earlier off-screen dev work to the next readout
    mov     [ld_dev_prev], eax
%endif
    ret
.on:mov     eax, [g_tsc_per_us]
    imul    eax, eax, 1000000
    mov     [ld_cap], eax
    rdtsc
    mov     edx, eax
    xchg    edx, [ld_prev]
    test    edx, edx
    jz      .x
    sub     eax, edx
    cmp     eax, [ld_cap]                     ; > ~1 s (load, pause): drop the period
    ja      .x
    add     [g_ld_frame], eax
    inc     dword [g_ld_n]
.x: ret

; stats_load_line (EDI = text), layout (docs/modules/dev.md):
;   LIGHT: 'CPU 36% OF FRAME  GPU EST 78%  WAIT GPU 6.6 LIMIT 14.9 MS'
;   FULL : the same + ' VSYNC 0.0 FLARE 0.0' before MS and '  FRAME 33.3' after it
; CPU % = 1 - (waits + the overlay's own CPU) / frame; WAIT GPU = CPU blocked on the GPU, LIMIT = limiter + Sleep.
; GPU EST = busy ESTIMATE / GPU period (g_gt_span is gov_gpu_busy_last, not a span). Then the sums restart; the OVL sums
; (printed by stats_gpu_lines at FULL) are cleared there. Called before stats_gpu_lines (which clears the GPU sums).
stats_load_line:
    mov     ecx, [g_ld_n]
    test    ecx, ecx
    jz      .clr
    mov     ebx, [g_tsc_per_us]
    test    ebx, ebx
    jz      .clr
    mov     esi, s_ld_cpu
    call    put_str_w
    mov     eax, [g_ld_gpu]                   ; total waits (TSC)
    add     eax, [g_ld_vbl]
    add     eax, [g_ld_slp]
    add     eax, [g_vw_cyc]
%ifdef HANGG
    push    eax
    mov     eax, [OCC_dev_total]
    mov     edx, eax
    sub     eax, [ld_dev_prev]
    mov     [ld_dev_prev], edx
    pop     edx
    add     eax, edx
%else
    add     eax, [g_ovl_cyc]                  ; (the overlay is not the game's CPU)
%endif
    mov     edx, 100
    mul     edx                               ; EDX:EAX = waits*100
    mov     esi, [g_ld_frame]
    test    esi, esi
    jz      .clr
    cmp     edx, esi
    jae     .z
    div     esi                               ; wait %
    cmp     eax, 100
    jbe     .p
.z: mov     eax, 100
.p: neg     eax
    add     eax, 100
    call    put_dec_w
    mov     esi, s_ld_of                      ; '% OF FRAME  GPU EST ' (GPU when there is no busy estimate: gpu_meas 0 / no samples)
    cmp     dword [OCC_gov_gpu_meas], 0
    je      .ge
    cmp     dword [OCC_gov_gpu_busy_last], 0
    jne     .gf
.ge:mov     esi, s_ld_ofm
.gf:    call    put_str_w
    mov     eax, [g_gt_nper]
    test    eax, eax
    jz      .ng
    cmp     dword [g_gt_n], 0
    je      .ng
    mov     eax, [g_gt_span]                  ; avg busy estimate (us)
    xor     edx, edx
    div     dword [g_gt_n]
    imul    eax, eax, 100
    push    eax
    mov     eax, [g_gt_per]                   ; avg period (us)
    xor     edx, edx
    div     dword [g_gt_nper]
    mov     esi, eax
    pop     eax
    test    esi, esi
    jz      .ng
    xor     edx, edx
    div     esi
    cmp     eax, 100
    jbe     .g
    mov     eax, 100
.g: call    put_dec_w
    mov     ax, '%'
    stosw
    jmp     .w
.ng:mov     ax, '-'
    stosw
.w: mov     esi, s_ld_w1                      ; '  WAIT GPU a LIMIT b' per-frame wait ms by cause
    call    put_str_w
    mov     eax, [g_ld_gpu]
    call    .ms
    mov     esi, s_ld_w3
    call    put_str_w
    mov     eax, [g_ld_slp]
    call    .ms
    cmp     byte [set_stats], 3               ; FULL: + the other waits
    jne     .w9
    mov     esi, s_ld_w2
    call    put_str_w
    mov     eax, [g_ld_vbl]
    call    .ms
    mov     esi, s_ld_w4
    call    put_str_w
    mov     eax, [g_vw_cyc]
    call    .ms
.w9:mov     esi, s_ld_ms
    call    put_str_w
    cmp     byte [set_stats], 3
    jne     .e2
    mov     esi, s_ld_w5
    call    put_str_w
    mov     eax, [g_ld_frame]
    call    .ms
.e2:xor     eax, eax
    stosw
.clr:
    mov     eax, [g_ld_n]                     ; (frames of this second: stats_gpu_lines averages the OVL CPU with it)
    mov     [st_ldn], eax
    xor     eax, eax
    mov     [g_ld_gpu], eax
    mov     [g_ld_vbl], eax
    mov     [g_ld_slp], eax
    mov     [g_ld_frame], eax
    mov     [g_ld_n], eax
    cmp     byte [set_pstats], 0              ; (the GPU lines clear the flare wait and the OVL sums)
    jne     .r
    mov     [g_vw_cyc], eax
.r: ret
.ms:                                          ; EAX = TSC sum -> per-frame 'ms.d'
    xor     edx, edx
    div     ebx                               ; us (sum)
    xor     edx, edx
    div     ecx                               ; per frame
    jmp     put_us_ms_w

ALIGN 4
st_ldn:      dd 0
ld_prev:     dd 0
ld_vbl_t0:   dd 0
ld_cap:      dd 0x7FFFFFFF                    ; set from the TSC rate (1 s)
g_ld_gpu:    dd 0                             ; TSC sums over the stats period
g_ld_vbl:    dd 0
g_ld_slp:    dd 0
g_ld_frame:  dd 0
g_ld_n:      dd 0
s_ld_cpu:    db 'CPU ', 0
s_ld_of:     db '% OF FRAME  GPU EST ', 0
s_ld_ofm:    db '% OF FRAME  GPU ', 0
s_ld_ovl:    db '  OVL CPU ', 0
s_ld_ovg:    db ' GPU ', 0
s_ld_w1:     db '  WAIT GPU ', 0
s_ld_w2:     db ' VSYNC ', 0
s_ld_w3:     db ' LIMIT ', 0
s_ld_w4:     db ' FLARE ', 0
s_ld_ms:     db ' MS', 0
s_ld_w5:     db '  FRAME ', 0
ALIGN 4

; ---------------------------------------------------------------------------
%ifdef HANGG
ld_dev_prev: dd 0
%endif
