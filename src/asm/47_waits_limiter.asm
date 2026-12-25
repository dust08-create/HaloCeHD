; LOAD stats: CPU time spent blocked per frame, by cause. The booking logic is C
; (src/gov_waits.c wl_begin / wl_end / ld_frame_c, #55); this file keeps only the
; register-preserving entry/exit stubs: displaced instructions, tail jumps, and the
; addresses of the asm-owned wait counters the C booking adds to.
;   D3D_BlockOnTime 0x1882D0 (stdcall 2): every CPU wait for the GPU (push
;     buffer full via MakeSpace, flip/resource waits, KickOffAndWaitForIdle)
;   D3DDevice_BlockUntilVerticalBlank 0x181170 (stdcall 0): vsync waits
;   Sleep 0x12EBB (stdcall 1): Halo's frame limiter when not in vblank mode
; CPU % = 1 - (these waits + Halo's flare-result spin + the overlay's own CPU) / frame time.
; Every wait also joins g_wait_run, which the phase CPU subtracts. Entry JMPs; the displaced
; instructions run in .o. Wait kinds match the WL_* enum in gov_waits.c.
; ---------------------------------------------------------------------------
%define WL_GW 0
%define WL_W3 1
%define WL_W10 2
%define WL_FLARE 3
%define WL_VBL 4
%define WL_LIM 5
%define WL_PACE 6
%macro WL_BEGIN 1
    push    byte %1
    call    OCC_wl_begin
    add     esp, 4
%endmacro
%macro WL_END 2                                 ; kind, extra counter (g_gw_gpu / g_pw_wait)
    push    %2
    push    g_wait_run
    push    g_wait_all
    push    byte %1
    call    OCC_wl_end
    add     esp, 16
%endmacro

g_ld_gpu     equ OCC_g_ld_gpu                   ; TSC sums over the stats period (gov_waits.c)
g_ld_frame   equ OCC_g_ld_frame
g_ld_n       equ OCC_g_ld_n
g_gw_w3      equ OCC_g_gw_w3                    ; cumulative TSC in the W3 / W10 spins (never reset)
g_gw_w10     equ OCC_g_gw_w10
g_lm_us      equ OCC_g_lm_us                    ; GPU us idle in the limiter (49_gpu_markers)
%ifdef DEVFLAV
ld_dev_prev  equ OCC_ld_dev_prev                ; stats page source table (61_stats)
%endif

ld_bot:
    WL_BEGIN WL_GW
    push    dword [esp + 8]                     ; a2, then a1 (stdcall 2)
    push    dword [esp + 8]
    call    .o
    push    eax                                 ; the stock return survives the booking
    push    edx
    WL_END  WL_GW, g_gw_gpu
    pop     edx
    pop     eax
    ret     8
.o: push    ebp                                 ; displaced: push ebp; push esi;
    push    esi                                 ;            mov esi,[esp+0xc]
    mov     esi, [esp + 0xC]
    jmp     0x1882D6

; #1198: bounded idle-GPU recovery for CDevice_BlockOnFence spin loop (0x00188384..0x0018838D).
; Entry regs: EDX = ref_ptr ([dev+0x3F0]), EDI = cur_time ([dev+0x1C]), EAX = cur_time - target.
; Fast path checks once inline; slow path calls integer-only cdecl OCC_bot_spin_wait(EDX, EDI, EAX)
; preserving EBX/EDI/ESI/EBP and x87/XMM before resuming 0x0018838E (pop ebx/edi/esi/ebp; ret 8).
bot_spin_hook:
    mov     ecx, [edx]
    mov     esi, edi
    sub     esi, ecx
    cmp     eax, esi
    jae     0x18838E
    push    eax
    push    edi
    push    edx
    call    OCC_bot_spin_wait
    add     esp, 12
    jmp     0x18838E

; (153 F2): the two CPU-waits-on-GPU inside D3D that no meter saw (booked as CPU busy = REST, so the governor
; overstated CPU exactly when GPU-bound). Both book as WL_GW plus their own cumulative TSC (g_gw_w3 / g_gw_w10,
; append-only, never reset: PC tools (xbx peek) and tests take deltas).
; W3: JMP from D3D Present 0x185694 (ESI = device): 'at most two frames in flight' - presents issued dev+0x2B60 minus
; flips completed dev+0x2518 (the vblank DPC 0x18A270 / flip software method 0x18A430 increment it) >= 2. Stock loop body.
; ECX is live in Present here, so the stub keeps it around the C calls; EAX / EDX are dead at the exit jump.
w3_spin:
    push    ecx
    WL_BEGIN WL_W3
    pop     ecx
.l: call    D3D_WAITSTEP                        ; 0x187F50: 400-iteration delay, no yield
    mov     edx, [esi + 0x2518]
    mov     eax, [esi + 0x2B60]
    sub     eax, edx
    cmp     eax, 2
    jae     .l
    push    ecx
    WL_END  WL_W3, g_gw_gpu
    pop     ecx
    jmp     0x1856AC                            ; inc dword [esi+0x2B60] (EAX / EDX / flags are dead there)
; W10: MakeRequestedSpace 0x1883C0's no-fence branch spins on the GPU's GET (push ring full). JMP at its start 0x188506
; (replaces mov ecx,0x190; EAX / EDX are reloaded in the loop) and at the shared exit 0x188559 (mov ecx,esi; call
; 0x188030), which the fence path (BlockOnFence = ld_bot, already booked) reaches too: wl_w10_on in C tells them apart.
w10_spin:
    WL_BEGIN WL_W10
    mov     ecx, 0x190
    jmp     0x188510
w10_end:
    push    eax
    push    edx
    WL_END  WL_W10, g_gw_gpu                    ; books nothing when the fence path got here
    pop     edx
    pop     eax
    mov     ecx, esi                            ; displaced
    call    0x188030
    jmp     0x188560

; FLARE (#1225): Halo's lens-flare visibility-result spin 0x63460 (CALL @0x604DA from flare_visibility_update 0x60460;
; ESI = slot [cdecl callee-saved], returns EAX = passed pixels). Books as WL_FLARE -> g_gw_gpu (WAIT GPU) + PQ_FLARE_WAIT + g_wait_all/run.
ld_flare:
    WL_BEGIN WL_FLARE
    call    0x063460
    push    eax
    WL_END  WL_FLARE, g_gw_gpu
    pop     eax
    ret

ld_vbl:
    push    eax
    push    edx
    WL_BEGIN WL_VBL
    pop     edx
    pop     eax
    call    .o
    push    eax
    push    edx
    WL_END  WL_VBL, g_pw_wait
    pop     edx
    pop     eax
    ret
.o: mov     eax, [0x192390]                     ; displaced: mov eax,[g_pDevice]
    jmp     0x181175

; LIMIT: Halo's frame limiter 0xBB060 (vblank mode: spins on the vblank
; counter 0x1F8C80 until the frame's target vblank, opt. Sleep(1)); CALL sites ->
; lim_wrap; its time joins the SLEEP / LIMIT wait (Sleep inside not counted twice, in C).
lim_wrap:
    pushad                                      ; governor hand the GPU everything queued (HUD / post) BEFORE the
    cmp     dword [D3D_DEV_PTR], 0              ; CPU waits here - it sat in the push buffer until Present
    je      .nk                                 ; (HW: GPU HUD phase = the limiter wait, GPU span inflated)
    call    lm_gmark                            ; GPU timestamp at the end of the frame's work (busy model)
    mov     ecx, D3D_DEV
    call    D3D_KICKOFF
.nk:popad
%ifdef TELEM
    call    telem_burn                          ; CPU slow-down emulation (62_telem.asm)
%endif
    pushfd                                      ; #1171 Slice 1: free-running 60 FPS triple buffer skips target-1 spin
    cld                                         ; while inflight < 2 (W3 @0x185694 + NV097 FLIP_STALL cap inflight at 2)
    push    eax
    push    ecx
    push    edx
    push    dword [g_cur_physH]
    call    OCC_tb_skip_lim_c
    add     esp, 4
    test    eax, eax
    pop     edx
    pop     ecx
    pop     eax
    jz      .do_lim
    popfd
    ret
.do_lim:
    popfd
    push    eax
    push    edx
    WL_BEGIN WL_LIM
    pop     edx
    pop     eax
    call    0x0BB060
    push    eax
    push    edx
    WL_END  WL_LIM, g_pw_wait
    pop     edx
    pop     eax
    ret

ld_slp:
    WL_BEGIN WL_PACE
    push    dword [esp + 4]                     ; the Sleep argument (stdcall 1)
    call    .o
    push    eax
    push    edx
    WL_END  WL_PACE, g_pw_wait                  ; extra unused for WL_PACE
    pop     edx
    pop     eax
    ret     4
.o: push    0                                   ; displaced: push 0; push [esp+8]
    push    dword [esp + 8]
    jmp     0x12EC1

; ld_frame: from gpu_frame (after every Present): frame time (TSC), in C. gpu_frame
; pushad's around the call, so the C function's register clobbers are already covered.
ld_frame:
    jmp     OCC_ld_frame_c
