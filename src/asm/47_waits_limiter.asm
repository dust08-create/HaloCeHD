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
    DW_WAIT 1, 1                              ; #670: DW_W_BOT enter (the dw wait ring)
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
    DW_WAIT 1, 2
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
; (append-only, never reset: PC tools (xbx peek) and tests take deltas).
; W3: JMP from D3D Present 0x185694 (ESI = device): 'at most two frames in flight' - presents issued dev+0x2B60 minus
; flips completed dev+0x2518 (the vblank DPC 0x18A270 / flip software method 0x18A430 increment it) >= 2. Stock loop body.
w3_spin:
    HOOK_ENTER w3_spin
    DW_WAIT 2, 1                              ; #670: DW_W_W3 enter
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
    DW_WAIT 2, 2
    HOOK_EXIT w3_spin
    jmp     0x1856AC                          ; inc dword [esi+0x2B60] (EAX / EDX / flags are dead there)
; W10: MakeRequestedSpace 0x1883C0's no-fence branch spins on the GPU's GET (push ring full). JMP at its start 0x188506
; (replaces mov ecx,0x190; EAX / EDX are reloaded in the loop) and at the shared exit 0x188559 (mov ecx,esi; call
; 0x188030), which the fence path (BlockOnFence = ld_bot, already booked) reaches too: w10_on tells them apart.
w10_spin:
    HOOK_ENTER w10_spin
    DW_WAIT 3, 1                              ; #670: DW_W_W10 enter (the exit is in w10_end)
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
    DW_WAIT 3, 2
.o: HOOK_EXIT w10_end
    mov     ecx, esi                          ; displaced
    call    0x188030
    jmp     0x188560
%ifdef HANGG
; #670 (#659 S1): the dw arena's GPU ring. JMP at the start of CDevice_KickOff 0x188180 (ECX = the device; stock bytes 51 A1 78 F1 18 00 = push ecx; mov eax,[0x18F178]).
; dw_kick(dev) reads the device's own counters; every register and EFLAGS kept; the displaced instructions run here. Dev / playtest only (release: no patch, no bytes).
dw_kick_hook:
    pushfd
    pushad
    cld
    push    ecx
    call    OCC_dw_kick
    add     esp, 4
    popad
    popfd
    push    ecx                               ; displaced
    mov     eax, [0x18F178]                   ; displaced
    jmp     0x188186
; #698: the DSOUND page-pool canary (src/dw/dw_pool.c). Dev / playtest only (release: no patch, no bytes).
; dw_pool_hook: JMP at the entry of dsound_pool_alloc_range 0x19B603 (ECX = the pool object; stock bytes 55 8B EC 51 51 = push ebp; mov ebp,esp; push ecx; push ecx). Every register and EFLAGS kept.
dw_pool_hook:
    pushfd
    pushad
    cld
    push    ecx
    call    OCC_dw_pc_chk
    add     esp, 4
    popad
    popfd
    push    ebp                               ; displaced
    mov     ebp, esp                          ; displaced
    push    ecx                               ; displaced
    push    ecx                               ; displaced
    jmp     0x19B608
; dw_zalloc_hook: JMP at the entry of dsound_contig_alloc_zero 0x19A696 (stock bytes 55 8B EC 53 FF 75 10 = push ebp; mov ebp,esp; push ebx; push [ebp+0x10]). The return address is swapped for
; dw_zalloc_back so the result (EAX) can be listed; the stack is left exactly as the callee leaves it (cdecl or stdcall alike), the original return runs from dw_zalloc_back. The swap keeps the caller in
; globals, so it is only done before the first Present (boot, one thread: a thread switch inside the callee with a second entry would overwrite dwz_ret); after it the displaced instructions run plainly.
dw_zalloc_hook:
    cmp     dword [OCC_hg_beat], 0
    jne     .plain
    push    eax
    mov     eax, [esp+4]                      ; caller
    mov     [dwz_ret], eax
    mov     eax, [esp+8]                      ; arg 1: the byte count
    mov     [dwz_size], eax
    mov     eax, [esp+20]                     ; arg 4: the copy source (0 = zero fill)
    mov     [dwz_src], eax
    mov     dword [esp+4], dw_zalloc_back
    pop     eax
.plain:
    push    ebp                               ; displaced
    mov     ebp, esp                          ; displaced
    push    ebx                               ; displaced
    push    dword [ebp+0x10]                  ; displaced
    jmp     0x19A69D
dw_zalloc_back:
    pushfd
    pushad
    cld
    push    dword [dwz_ret]
    push    dword [dwz_src]
    push    dword [dwz_size]
    push    eax
    call    OCC_dw_pc_zrec
    add     esp, 16
    popad
    popfd
    jmp     dword [dwz_ret]
ALIGN 4
dwz_ret:     dd 0
dwz_size:    dd 0
dwz_src:     dd 0
%endif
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
    add     [OCC_pf_s_vbl], eax               ; VBL_WAIT period sum (the profiling module row, was g_ld_vbl; pf_frame derives the frame value)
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
    mov     eax, [OCC_pf_c_pace]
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
    mov     edx, [OCC_pf_c_pace]
    sub     edx, [lim_s0]                     ; Sleep(1)s already counted
    sub     eax, edx
    jb      .z
    add     [OCC_pf_c_pace], eax              ; PACE_WAIT (the profiling module)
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
    add     [OCC_pf_c_pace], eax              ; PACE_WAIT (the profiling module)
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
    mov     al, [st_lv]
    or      al, [set_pstats]
    jnz     .on
    xor     eax, eax                          ; overlays off: keep the sums empty
    mov     [OCC_pf_s_ovl], eax               ; (the CPU % subtracts it)
    mov     [g_ld_gpu], eax
    mov     [OCC_pf_s_vbl], eax
    mov     [OCC_pf_s_pace], eax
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


ALIGN 4
ld_prev:     dd 0
ld_vbl_t0:   dd 0
ld_cap:      dd 0x7FFFFFFF                    ; set from the TSC rate (1 s)
g_ld_gpu:    dd 0                             ; TSC sums over the stats period
g_ld_frame:  dd 0
g_ld_n:      dd 0
ALIGN 4

; ---------------------------------------------------------------------------
%ifdef HANGG
ld_dev_prev: dd 0
%endif
