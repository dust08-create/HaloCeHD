; DYNAMIC RESOLUTION . Mode 6 = 480P WIDE's hybrid path with a variable
; 3D size: H in [min, max] (16:9, W = H*16/9 rounded to even), output and
; HUD/UI at 720p. dyn_tick (present_hook, after Present) times frames over
; 8-frame windows against the target (30/60 FPS, vsync):
;   slow window (>110% of target) AND the governor's GPU-limit evidence (gov_gpu_lim)
;                                     -> down to H*sqrt(0.86 target / GPU estimate), 1..3 steps
;   N fast windows (<=103%)           -> one step up (probe); a probe that is
;                                        followed by a drop doubles N (2..64)
; A step = res_compute + res_halo_apply without touching D3D (frame buffers,
; temp and resolve surfaces and the quarter texture stay at MAX size; all
; per-size constants - site table, descriptors, hook variables - follow).
;
; The logic is C now (src/dyn_res.c, #55 ASM -> C): integer-only
; (general-regs-only, no SSE / MMX / x87 - the sqrt is exact integer
; arithmetic), the TSC read through pf_now() (src/pf.h), so this file has
; no rdtsc left and leaves tools/h7/data/meter_exceptions.tsv. What stays
; here is the register-preserving entry stubs, the equ aliases for the
; C-owned state, and the bridge table of asm-owned cells / entry points
; the C side reaches by pointer (struct dyn_bridge in dyn_res.c, this
; order). Every stub keeps exactly the registers its asm body kept.
; ---------------------------------------------------------------------------
g_dyn_H        equ OCC_g_dyn_H            ; render height in use (0 = off; 32 / 42 / 61 read it)
g_dyn_maxH     equ OCC_g_dyn_maxH
g_dyn_minH     equ OCC_g_dyn_minH
g_dyn_sum      equ OCC_g_dyn_sum
g_dyn_n        equ OCC_g_dyn_n
g_dyn_good     equ OCC_g_dyn_good
g_dyn_probe    equ OCC_g_dyn_probe
g_dyn_up_wait  equ OCC_g_dyn_up_wait
g_dyn_changes  equ OCC_g_dyn_changes
g_dyn_valid    equ OCC_g_dyn_valid
g_dyn_tsc      equ OCC_g_dyn_tsc
g_dyn_ema      equ OCC_g_dyn_ema
g_dyn_skip     equ OCC_g_dyn_skip
g_dyn_gdiv     equ OCC_g_dyn_gdiv
g_dyn_win      equ OCC_g_dyn_win
g_dyn_fps      equ OCC_g_dyn_fps
g_dyn_test     equ OCC_g_dyn_test         ; ini dyn_test (42 / 60 read and write it)
g_dyn_tcount   equ OCC_g_dyn_tcount
g_dyn_tseq     equ OCC_g_dyn_tseq
g_tsc_per_us   equ OCC_gov_tsc_us         ; one variable: the C time base pf_tsc_us (src/pf.c, measured at boot by pf_cal_boot, 733 until then)

ALIGN 4
dyn_bridge_tab:                           ; struct dyn_bridge (src/dyn_res.c)
    dd res_mode_dyn, g_halo_noq, g_cur_dynH, g_res_W, g_res_H, g_res_tmp
    dd dyn_res_compute_tramp, res_halo_apply, take_screenshot
dyn_res_compute_tramp:                    ; res_compute's contract is EAX = mode, not cdecl
    mov     eax, [esp + 4]
    jmp     res_compute                   ; pushad there; its ret lands in the C caller

; called inside res_request_for_map (pushad frame there, after ui_map_pick): EBX = mode in/out.
; The asm body kept EAX / ECX (and ESI / EDI / EBP, callee-saved in C); EDX is kept here too.
dyn_request:
    push    eax
    push    ecx
    push    edx
    push    dyn_bridge_tab
    push    ebx                           ; mode in
    call    OCC_dyn_request_c
    add     esp, 8
    mov     ebx, eax                      ; mode out
    pop     edx
    pop     ecx
    pop     eax
    ret

; EAX = new H -> apply without a D3D reset (pushad: every register kept)
dyn_set_level:
    pushad
    mov     eax, [esp + 28]               ; the pushed EAX (new H)
    push    dyn_bridge_tab
    push    eax
    call    OCC_dyn_set_level_c
    add     esp, 8
    popad
    ret

; tsc_calibrate: the 1 s TSC measurement is C (pf_cal_tick, src/pf.c, #789); this keeps the old call sites and preserves all registers.
tsc_calibrate:
    pushad
    call    OCC_pf_cal_tick
    popad
    ret

dyn_clock:                                ; EAX = TSC low (own label: emu stub); EDX and EFLAGS kept, as rdtsc kept them
    pushfd
    push    ecx
    push    edx
    call    OCC_dyn_clock_c               ; pf_now() (src/pf.h)
    pop     edx
    pop     ecx
    popfd
    ret

; dbg_present_tick screenshot press with dyn_test on (mode 6):
; sweep = shot at MAX, every level down to MIN (36-line steps), MAX again (pushad)
dyn_test_shot:
    pushad
    push    dyn_bridge_tab
    call    OCC_dyn_test_shot_c
    add     esp, 4
    popad
    ret

; DYNAMIC RESOLUTION controller, once per frame from present_hook (pushad).
; g_dyn_force / g_gov_en are 42_gov_glue_ab.asm's cells: snapshot arguments.
dyn_tick:
    pushad
    movzx   eax, byte [g_gov_en]
    push    eax
    push    dword [g_dyn_force]
    push    dyn_bridge_tab
    call    OCC_dyn_tick_c
    add     esp, 12
    popad
    ret

; clear_front_buffers: zero the flip-chain surfaces by their real size (pushad)
clear_front_buffers:
    pushad
    call    OCC_dyn_clear_front_c
    popad
    ret

; ---------------------------------------------------------------------------
