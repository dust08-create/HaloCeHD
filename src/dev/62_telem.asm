
; ---------------------------------------------------------------------------
; TELEMETRY (debug builds: build.py --telem). The C side is src/dev/telem.c (UDP streamer, ring, PC
; commands); this is the glue: boot wiring of the asm variables it reads, the CPU slow-down burn,
; the ring -> D:\telemNNNN.bin writer, ini keys. Everything here and every %ifdef TELEM elsewhere
; assembles to nothing in a normal build, which stays byte-identical.
; CPU SLOW-DOWN (g_slow_pm, per mille; 1000 = off; ini cpu_slow=<percent>, PC command 1): BURN POINTS
; (telem_burn_pt below) spin for busy_since_the_last_point * (pm - 1000) / 1000, busy = TSC minus the
; waits booked since (GPU waits + dev scopes). Points: lim_wrap (always), every GPU phase
; marker (g_slow_mode bit 0) and, (bit 2, default on), the entry AND exit of every metered mod /
; attribution region (slow_rpt: fa.c thunks, the culler / SEAM / interpolation / lever meters, the
; governor scope - helpers.h rt_tsc, 00_header RT_RDTSC). A region's interior is burnt before its end
; stamp, so every meter, bucket and budget reads stock-speed time, not only the frame total.
; ---------------------------------------------------------------------------
%ifdef TELEM
%define TL_VPAD_H 0x7AD00001                ; virtual controller 1's fake XInput handle
%define TL_HANDLES 0x276A4C                   ; Halo's XInput handles, ports 0-3
%define TL_DEF_IP 0x144DFEA9                ; 169.254.77.20: console source IP until the PC sends one
telem_boot:                                   ; kernel_init: addresses the C side reads every frame
    pushad
    call    dev_boot
    mov     dword [OCC_telem_kexec_addr], telem_kexec   ; relaunch from a crash / the DPC
    mov dword [OCC_telem_kbc_entry + 0], kbc_entry_ex   ; b40d: only addresses at boot; tl_kbc_tick arms at Present 600 (#261: every telem-set build)
    mov dword [OCC_telem_kbc_entry + 4], kbc_entry
%ifdef FLIGHTREC
%ifdef GUARD
    mov dword [OCC_fr_asm_guards], fr_asm_guards
    mov dword [OCC_fr_asm_guards_end], fr_asm_guards_end
%endif
    mov dword [OCC_fr_timer_entry], fr_timer_dpc
    mov dword [OCC_fr_asm + 0], g_fbpool_base
    mov dword [OCC_fr_asm + 4], g_fbpool_bump
    mov dword [OCC_fr_asm + 8], g_ui_scratch
    mov dword [OCC_fr_asm + 12], g_ui_bump
%endif
    mov     dword [OCC_gpu_wait_src], g_gw_gpu ; all GPU waits, once, never reset
    mov     edi, OCC_tl_src
    mov     dword [edi + 0], 0                      ; retired pacing source
    mov     dword [edi + 4], g_tl_late
    mov     dword [edi + 8], g_cpu_bound
    mov     dword [edi + 12], g_occ_on
    mov     dword [edi + 16], 0                      ; retired pacing source
    mov     dword [edi + 20], g_gov_en
    mov     dword [edi + 24], 0                      ; retired pacing source
    mov     dword [edi + 28], 0                      ; retired pacing source
    mov     dword [edi + 32], g_tsc_per_us
    mov     dword [edi + 36], g_wait_all
    mov     dword [edi + 40], g_pw_wait
    mov     dword [edi + 44], g_slow_pm
    mov     dword [edi + 48], 0                      ; retired pacing source
    mov     dword [edi + 52], MAP_TYPE_ADDR
    mov     eax, [ab_slots]                   ; the 4 A/B slot bytes (0 = unused)
    mov     [edi + 56], eax
    mov     eax, [ab_slots + 8]
    mov     [edi + 60], eax
    xor     eax, eax                          ; (slots 3 / 4 retired; the pong fields stay, 0 = unused)
    mov     [edi + 64], eax
    mov     [edi + 68], eax
    mov     dword [edi + 72], s_tl_tag        ; build tag for the pong
    mov     dword [edi + 76], g_tl_busy_last  ; per-frame CPU record sources (6 dwords + pts byte)
    mov     dword [edi + 80], g_slow_mode
    mov     dword [edi + 84], g_tl_memcyc
    mov     dword [edi + 88], OCC_dev_last
    mov     dword [edi + 92], g_crash_buf    ; existing 16 KB scratch for KBC history
    mov     dword [OCC_slw_fn], slow_rpt      ; C region points (helpers.h rt_tsc, fa.c thunks)
    mov     edi, OCC_t0d_src                  ; (T0d-2): vblank time / period, burn, fps target for src/dev/t0d.c
    mov     dword [edi + 0], g_vbl_tsc
    mov     dword [edi + 4], g_vbl_per
    mov     dword [edi + 8], g_tl_burn
    mov     dword [edi + 12], set_fps
    call    telem_pmc_init
    popad
    ret

; lim_wrap, before the limiter: the slow-down burn (see the header)
; CPU SLOW-DOWN = BURN POINTS. Called at every GPU phase marker (gpu_mark entry), at lim_wrap (before
; Halo's limiter) and at the Present marker, so the extra CPU time lands where a slower CPU would have spent it
; (the GPU starves mid-frame as on the real box) - -12 burnt once, before the limiter, after all the
; frame's GPU work was queued. At each point: busy = TSC since the last point - waits since then;
;   mode bit 1 (PMC): busy -= L2 misses since the last point x g_tl_memcyc (memory stalls do not scale with clock)
;   burn = busy x (pm - 1000) / 1000, spun, accumulated per frame (g_tl_burn, g_tl_busy, g_tl_l2, g_tl_pts).
; g_slow_mode bit 0 = 0: only the lim_wrap point burns (the -12 model, for A/B); bit 0 = 1: every point.
; PMCs (P6: PerfEvtSel0/1 MSR 0x186/0x187, counters via RDPMC): PMC0 = L2_LINES_IN (0x24), PMC1 =
; BUS_REQ_OUTSTANDING (0x60, weighted cycles: logged for model fitting). Programmed by telem_pmc_init.
telem_pmc_init:
    pushad
    mov     ecx, 0x187
    mov     eax, 0x00030060                   ; BUS_REQ_OUTSTANDING, USR | OS
    xor     edx, edx
    wrmsr
    mov     ecx, 0x186
    mov     eax, 0x00430024                   ; L2_LINES_IN, USR | OS | EN (EN in sel0 enables both)
    xor     edx, edx
    wrmsr
    mov     byte [g_tl_pmc_ok], 1
    popad
    ret

; REGION POINT (g_slow_mode bit 2): slow_rpt at the entry and the exit of a metered region (before its
; start / end stamp). Every register and EFLAGS preserved (it sits right before an rdtsc / inside fa.c's thunks).
; Nothing when the slow-down is off (the totals are the same with fewer points), inside a dev scope (
; dev CPU is never burnt; the next point outside handles the span) - game thread only.
slow_rpt:
    pushfd
    cmp     dword [g_slow_pm], 1000
    jbe     .x
    test    byte [g_slow_mode], 4
    jz      .x
    cmp     dword [OCC_dev_depth], 0
    jne     .x
    push    eax
    mov     eax, 2
    call    telem_burn_pt
    pop     eax
.x: popfd
    ret

telem_burn_pt:                                ; EAX = 1: the lim_wrap point (burns in every mode); 0: a marker; 2: a region (152)
    cmp     dword [g_slow_pm], 1000
    ja      .go
    cmp     byte [g_tl_pmc_ok], 0             ; slow-down off: still account busy / misses for the record
    je      .x
.go:pushad
    mov     ebp, eax                          ; point kind
    rdtsc
    mov     ebx, eax                          ; now
    mov     [g_tl_bin], eax                   ; the point's own cost (now -> exit, minus burn) is dev CPU
    mov     dword [g_tl_bsp], 0
    sub     eax, [g_tl_bp]                    ; since the last point
    mov     ecx, [g_wait_all]
    sub     ecx, [g_tl_bpw]                   ; waits since then
    sub     eax, ecx                          ; busy
    jg      .b
    xor     eax, eax
.b: mov     esi, eax                          ; busy (TSC)
    add     [g_tl_busy], eax
    xor     edi, edi                          ; L2 misses since the last point
    cmp     byte [g_tl_pmc_ok], 0
    je      .nm
    xor     ecx, ecx
    rdpmc
    mov     edi, eax
    sub     edi, [g_tl_bpl2]
    mov     [g_tl_bpl2], eax
    add     [g_tl_l2], edi
    mov     ecx, 1
    rdpmc
    mov     edx, eax
    sub     edx, [g_tl_bpbo]
    mov     [g_tl_bpbo], eax
    add     [g_tl_bo], edx
.nm:add     [g_tl_pbusy], esi                 ; pending (not yet burnt) busy + misses: mode 0 burns them all
    add     [g_tl_pl2], edi                   ; at lim_wrap (fix: mode 0 burnt only the last span)
    cmp     dword [g_slow_pm], 1000
    jbe     .d0
    cmp     ebp, 1
    je      .k                                ; lim_wrap point: always
    ja      .rg
    test    byte [g_slow_mode], 1
    jz      .d                                ; end-only model: markers do not burn
    jmp     .k
.rg:test    byte [g_slow_mode], 4             ; region points (slow_rpt checked it; a direct caller may not)
    jz      .d
.k: mov     eax, [g_tl_pbusy]
    mov     edi, [g_tl_pl2]
    mov     dword [g_tl_pbusy], 0
    mov     dword [g_tl_pl2], 0
    test    byte [g_slow_mode], 2             ; PMC model: minus the memory stalls
    jz      .s
    mov     ecx, edi
    imul    ecx, [g_tl_memcyc]
    sub     eax, ecx
    jg      .s
    xor     eax, eax
.s: mov     ecx, [g_tsc_per_us]
    imul    ecx, ecx, 100000                  ; busy capped at 100 ms (keeps the division in range)
    cmp     eax, ecx
    jbe     .c
    mov     eax, ecx
.c: mov     ecx, [g_slow_pm]
    sub     ecx, 1000
    mul     ecx
    mov     ecx, 1000
    div     ecx                               ; burn = busy x (pm - 1000) / 1000
    add     [g_tl_burn], eax
    mov     [g_tl_bsp], eax
    cmp     byte [g_tl_pts], 255              ; (saturates: region points can be hundreds per frame)
    je      .pt
    inc     byte [g_tl_pts]
.pt:add     ebx, eax                          ; spin until now + burn + the dev DPCs that interrupt the spin
    mov     edi, [g_wait_all]                 ; (Exclude dev-DPC time inside the spin from the burn)
.sp:rdtsc
    sub     eax, ebx
    mov     edx, [g_wait_all]
    sub     edx, edi
    sub     eax, edx
    js      .sp
    mov     eax, [g_wait_all]
    sub     eax, edi
    add     [g_tl_bsp], eax                   ; (dev already booked: not this point's own cost)
.d0:mov     dword [g_tl_pbusy], 0             ; slow-down off: nothing pending
    mov     dword [g_tl_pl2], 0
.d: rdtsc
    mov     [g_tl_bp], eax                    ; the next point measures from here (after the burn)
    sub     eax, [g_tl_bin]                   ; this point's own cost = now -> here minus the burn (and the
    sub     eax, [g_tl_bsp]                   ; dev DPCs in it) -> the dev ledger like a scope: governor,
    jbe     .nb                               ; pacer and buckets exclude it, the burn stays CPU busy
    add     [OCC_dev_total], eax
    add     [g_wait_all], eax
    add     [g_pw_wait], eax
    add     [g_wait_run], eax
.nb:mov     eax, [g_wait_all]
    mov     [g_tl_bpw], eax
    popad
.x: ret

; frame start (vsync_apply, EBP = this Present's TSC): last frame's totals -> *_last (telemetry), reset
telem_frame_start:
    push    eax
    mov     eax, [g_tl_busy]
    mov     [g_tl_busy_last], eax
    mov     eax, [g_tl_burn]
    mov     [g_tl_burn_last], eax
    mov     eax, [g_tl_l2]
    mov     [g_tl_l2_last], eax
    mov     eax, [g_tl_bo]
    mov     [g_tl_bo_last], eax
    mov     al, [g_tl_pts]
    mov     [g_tl_pts_last], al
    xor     eax, eax
    mov     [g_tl_busy], eax
    mov     [g_tl_burn], eax
    mov     [g_tl_l2], eax
    mov     [g_tl_bo], eax
    mov     [g_tl_pts], al
    mov     [g_tl_pbusy], eax                 ; (anything left after lim_wrap belongs to the next frame's count)
    mov     [g_tl_pl2], eax
    mov     [g_tl_bp], ebp
    mov     eax, [g_wait_all]
    mov     [g_tl_bpw], eax
    mov     [g_tl_wait0], eax
    pop     eax
    ret

telem_burn:                                   ; lim_wrap (kept name): the end-of-frame point
    push    eax
    mov     eax, 1
    call    telem_burn_pt
    pop     eax
    ret


%ifndef PLAYTEST
; (telem / study; PLAYTEST builds count in pt_coreload_hook): Halo's core_load call (0xBD6BA) -> counted for the boot
; guard's healthy mark (hang.c hg_tick): a sweep's live take restores a core after the relaunch.
hg_coreload_hook:
    HOOK_ENTER hg_coreload_hook
    call    0x031A10
    inc     dword [OCC_hg_coreld]
    HOOK_EXIT hg_coreload_hook
    ret
%endif

; kexec: undo the cold-boot trap on HalReturnToFirmware (install_cold_boot_handler saved the 6 bytes)
; and quick-reboot: the kernel loads the xbe named in LaunchDataPage (telem.c tl_launch_prep). Never returns.
telem_kexec:
    call OCC_dk_stop                       ; #258: the HDD driver's dispatch pointers back, the slow-disk thread ended (the next image overwrites its code)
%ifdef FLIGHTREC
    call OCC_fr_timer_stop                 ; no queued callback may survive image replacement
%endif
    call OCC_telem_kbc_unhook              ; KeBugCheckEx / KeBugCheck bytes back (the kernel survives a quick reboot; #261: every telem-set build)
    cli
    cmp     dword [OCC_prof_installed], 0     ; governor the profiler's clock-ISR hook out of the IDT first (prof_orig = hg_isr when the watchdog is on; hg_stop below; the new
    je      .np                               ; image reloads over prof_isr)
    mov     edx, [OCC_prof_idt]
    mov     ecx, [OCC_prof_vec]
    lea     edx, [edx + ecx*8]
    mov     eax, [OCC_prof_orig]
    mov     [edx], ax
    shr     eax, 16
    mov     [edx + 6], ax
    mov     dword [OCC_prof_installed], 0
.np:
%ifdef PTAGENT
    call    pt_idt_restore                    ; the original #UD entry back (the IDT survives the warm reboot)
%endif
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    mov     edi, [ptr_HalReturnToFirmware]
    mov     esi, g_hrtf_orig
    mov     ecx, 6
    cld
    rep     movsb
    pop     eax
    mov     cr0, eax
    sti
    call    OCC_hg_stop                       ; #183: LAST step before the reboot: the watchdog covers the code up to here only. Its ISR lives in
                                              ; this image and the IDT survives the quick reboot, so #184 puts the kernel's clock handler back (after prof_orig above):
                                              ; coverage ENDS here and stays off until the next image's hg_boot re-arms (that gap is not covered: docs/modules/crash.md, #192; the gate stays hg_isr until this call)
    push    2                                 ; ReturnFirmwareQuickReboot
    call    [ptr_HalReturnToFirmware]
    jmp     cold_boot_handler                 ; (not reached)


; CALL XInputGetState @0xE3991 (input_update's per-port read; EBP = &handles[port]) -> tl_xin:
; the real read, then the XINPUT_STATE goes to telem_input(state, port) (telem.c): port 0 on every read (record /
; playback + PC input), ports 1-3 only while their mailbox slot telem_vp.inj[port].n is non-zero (an idle
; port makes no C call and no xsave). Any fake handle (TL_VPAD_H + port) gets a neutral pad, no XAPI call.
tl_xin:
    HOOK_ENTER tl_xin
    mov     eax, [esp + 4]
    sub     eax, TL_VPAD_H                    ; fake handle of port 0..3?
    cmp     eax, 4
    jae     .real
    mov     eax, [esp + 8]
    inc     dword [eax]                       ; packet number
    push    edi
    lea     edi, [eax + 4]
    xor     eax, eax
    stosd                                     ; gamepad: 18 bytes of neutral (playback / PC input fill it)
    stosd
    stosd
    stosd
    stosw
    pop     edi
    xor     eax, eax
    jmp     .p0
.real:
    push    dword [esp + 8]
    push    dword [esp + 8]
    call    0x1D138D                          ; XInputGetState
    test    eax, eax
    jl      .x
.p0:mov     edx, ebp
    sub     edx, TL_HANDLES                   ; 4 * port
    cmp     edx, 16
    jae     .x                                ; not input_update's per-port loop
    test    edx, edx
    jz      .go                               ; port 0: record / playback / PC input on every read
    lea     ecx, [edx + edx * 4]              ; 20 * port
    cmp     word [OCC_telem_vp + 4 + ecx], 0  ; mailbox slot idle: nothing to lay over this port
    je      .x
.go:DEV_BEGIN dev_input
    pushad
    mov     ebx, edx
    shr     ebx, 2                            ; port (C callee-saved: survives the call)
    call    occ_xsave
    push    ebx                               ; telem_input(XINPUT_STATE *, port)
    push    dword [esp + 44]                  ; XINPUT_STATE * (pushad frame 32 + ret 4 + handle 4 + 4 pushed)
    call    OCC_telem_input
    add     esp, 8
    call    occ_xrest
    popad
    DEV_END dev_input
.x:
    HOOK_EXIT tl_xin
    ret 8

; VIRTUAL CONTROLLERS + RUMBLE OFF; ports 0-3. telem_vp.mask bit p = a fake pad (handle
; TL_VPAD_H + p) may fill port p; bit p of telem_vp.excl (with mask) = the real pad of p is closed and ignored too.
; Halo never sees a fake pad unplugged (no 'reconnect controller' pause) and reads neutral input plus playback / PC
; input. Default (option B, fill empty ports): a real pad in a masked port is left alone and wins the same frame it
; is plugged in; no real pad -> the fake. telem_vp.want bit p (set here, read by tl_xopen) = "the next open of p is
; the fake". XGetDeviceChanges(type, *ins, *rem) @0xE376E, per port p (h = Halo's handle, r = type[0] bit p = a
; real pad is connected now, K = mask && (excl || !r) = "p wants a fake"):
;   h fake, K    : keep; the real change bits of p are hidden
;   h fake, !K   : close the fake (rem) and, if r, open the real pad in the same call (ins)
;   h other, K   : (close the real pad if open) + open: tl_xopen hands out the fake; real bits hidden
;   h other, !K  : stock, untouched
; XInputOpen @0xE37C1, XInputClose @0xE37A4 / @0xE3647, XInputSetState @0xE36F7 / @0xE370B: a fake never reaches XAPI.
tl_xgdc:
    HOOK_ENTER tl_xgdc
    push    dword [esp + 12]
    push    dword [esp + 12]
    push    dword [esp + 12]
    call    0x1D129F
    pushad
    mov     esi, [esp + 32 + 8]               ; *ins
    mov     edi, [esp + 32 + 12]              ; *rem
    mov     eax, [esp + 32 + 4]               ; type: [+0] = connected ports now
    mov     ebp, [eax]
    xor     ecx, ecx                          ; port
    mov     ebx, 1                            ; its bit
.lp:mov     edx, [TL_HANDLES + ecx * 4]
    test    byte [OCC_telem_vp], bl           ; K: masked, and (exclusive or no real pad)
    jz      .k0
    test    byte [OCC_telem_vp + 1], bl
    jnz     .k1
    test    ebp, ebx
    jnz     .k0
.k1:or      byte [OCC_telem_vp + 2], bl       ; want the fake
    mov     eax, ebx
    not     eax
    and     [esi], eax                        ; the real change bits of p are invisible
    and     [edi], eax
    lea     eax, [ecx + TL_VPAD_H]
    cmp     edx, eax
    je      .nx                               ; the fake is already open
    test    edx, edx
    jz      .o
    or      [edi], ebx                        ; a real pad is open there: close it first
.o: or      [esi], ebx                        ; -> XInputOpen(p) -> tl_xopen hands out the fake
    jmp     .nx
.k0:mov     eax, ebx
    not     eax
    and     [OCC_telem_vp + 2], al            ; no fake wanted
    lea     eax, [ecx + TL_VPAD_H]
    cmp     edx, eax
    jne     .nx                               ; real / none: stock
    or      [edi], ebx                        ; close the fake ...
    mov     eax, ebx
    not     eax
    and     [esi], eax
    test    ebp, ebx
    jz      .nx
    or      [esi], ebx                        ; ... and reopen the real one if it is plugged in
.nx:add     ebx, ebx
    inc     ecx
    cmp     ecx, 4
    jb      .lp
    mov     eax, [esi]
    or      eax, [edi]
    mov     [esp + 28], eax                   ; return ins | rem (as XGetDeviceChanges)
    popad
    HOOK_EXIT tl_xgdc
    ret     12

tl_xopen:
    HOOK_ENTER tl_xopen
    mov     eax, [esp + 8]
    cmp     eax, 4
    jae     .real
    bt      dword [OCC_telem_vp + 2], eax           ; tl_xgdc asked for the fake on this port
    jnc     .real
    add     eax, TL_VPAD_H
    HOOK_EXIT tl_xopen
    ret     16
.real:
    HOOK_EXIT tl_xopen
    jmp     0x1D130C                          ; XInputOpen (same frame: it returns to our caller)

tl_xclose:
    HOOK_ENTER tl_xclose
    mov     eax, [esp + 4]
    sub     eax, TL_VPAD_H
    cmp     eax, 4
    HOOK_TAILCC ae, 0x1D1381, tl_xclose
    HOOK_EXIT tl_xclose
    ret     4                                 ; a fake: swallowed

tl_xset:
    HOOK_ENTER tl_xset
    mov     eax, [esp + 4]
    sub     eax, TL_VPAD_H
    cmp     eax, 4
    jae     .real
    xor     eax, eax
    HOOK_EXIT tl_xset
    ret     8
.real:
    cmp     byte [OCC_telem_norumble], 0
    HOOK_TAILCC e, 0x1D13FE, tl_xset
    mov     eax, [esp + 8]
    mov     dword [eax + 0x42], 0             ; left + right motor speed (Halo writes them at 0xE36E9 / 0xE3707)
    HOOK_EXIT tl_xset
    jmp     0x1D13FE                          ; XInputSetState

; telem.c's breadcrumb for the asm steps below (6 screenshot, 7 ring flush, 8 apply, 9 map load; 0 = back in
; Halo's code), with the Present it was set in; epeek reads them while the game thread is hung. Clobbers nothing.
%macro TL_AT 1
    push    eax
    mov     dword [OCC_telem_where], %1
    mov     eax, [OCC_telem_presents]
    mov     [OCC_telem_where_p], eax
    pop     eax
%endmacro

; dbg_present_tick: ring -> file when the C side asks (capture stopped with no PC listening)
telem_file_tick:
    call    occ_xsave
    call    OCC_telem_net_tick
    call    occ_xrest
    cmp     byte [OCC_telem_map_go], 0        ; PC 'L': load a map (Halo's map_name: 0xBBDC0, EAX = name)
    je      .nm
    mov     byte [OCC_telem_map_go], 0
    TL_AT   9
    pushad
    mov     eax, OCC_telem_map_req
    call    0x0BBDC0
    popad
    TL_AT   0
.nm:cmp     byte [OCC_telem_launch_req], 0    ; PC 'X': LaunchDataPage is set -> quick reboot into it
    je      .nl
%ifdef HANGG
    call    OCC_hg_planned                    ; an intended relaunch (launch_net / deploy_net) is not a failed boot
%endif
    jmp     telem_kexec
.nl:cmp     byte [OCC_telem_reboot_req], 0    ; PC cmd 5: reboot (cold reset via the cold-boot handler)
    je      .nr
%ifdef HANGG
    call    OCC_hg_planned                    ; (planned too; registers are dead past here)
%endif
    jmp     cold_boot_handler
.nr:cmp     byte [OCC_telem_shot_req], 0      ; PC cmd 6: screenshot
    je      .ns
    mov     byte [OCC_telem_shot_req], 0
    TL_AT   6
    pushad
    call    take_screenshot
    popad
    TL_AT   0
.ns:cmp     byte [OCC_telem_apply_req], 0     ; PC cmd 14: the PC poked set_* bytes -> apply them
    je      .na                               ; like the menu's Accept (resolution / AA / dynres / fps ...)
    mov     byte [OCC_telem_apply_req], 0
    TL_AT   8
    pushad
    call    res_request_for_map
    inc     dword [OCC_telem_applied]
    popad
    TL_AT   0
.na:cmp     byte [OCC_telem_flush_req], 0
    je      .x
    mov     byte [OCC_telem_flush_req], 0
    TL_AT   7
    pushad
    cmp     dword [ptr_NtCreateFile], 0
    je      .d
    cmp     dword [OCC_telem_ring_ptr], 0
    je      .d
.name:
    mov     eax, [g_tl_next]
    cmp     eax, 10000
    jae     .d
    mov     edi, s_tl_num
    call    put_dec4_a
    mov     esi, s_tl_path
    mov     eax, GENERIC_WRITE_SYNC
    mov     ecx, FILE_CREATE
    mov     edx, OPT_FILE
    mov     ebx, 0x80
    call    f_open
    inc     dword [g_tl_next]
    test    eax, eax
    jnz     .w
    cmp     dword [f_status], STATUS_NAME_COLLISION
    je      .name
    jmp     .d
.w: mov     ebp, eax                          ; handle
    ; chronological order: start = (head - n) mod TL_RING, TL_RING = 256 batches of 1040 bytes
    mov     ecx, [OCC_telem_ring_n]           ; n
    mov     eax, [OCC_telem_ring_head]
    sub     eax, ecx
    and     eax, 255                          ; start index
    mov     edx, 256
    sub     edx, eax                          ; batches to the end of the array
    cmp     edx, ecx
    jbe     .two
    mov     edx, ecx                          ; one piece
.two:
    push    ecx
    sub     ecx, edx                          ; remaining after the first piece
    push    ecx
    imul    esi, eax, 1040
    add     esi, [OCC_telem_ring_ptr]
    imul    ecx, edx, 1040
    mov     eax, ebp
    call    f_write
    pop     ecx
    pop     eax
    test    ecx, ecx
    jz      .close
    mov     esi, [OCC_telem_ring_ptr]         ; wrapped part from index 0
    imul    ecx, ecx, 1040
    mov     eax, ebp
    call    f_write
.close:
    mov     eax, ebp
    call    f_close
    mov     dword [OCC_telem_ring_n], 0
.d: popad
    TL_AT   0
.x: ret

; ---------------------------------------------------------------------------
; NETWORK . Halo's XNet cannot send a plain UDP datagram: ip_output 0x1B2BAD never
; fills the IP source / header checksum (the secure layer does), drops non-secure packets and has no ARP.
; tl_ipout takes over ip_output for the telemetry socket's datagrams only (UDP source port 7720) and hands
; XNet's TX queue (0x1B3FE9 -> DPC 0x1B40D4 -> NIC 0x1B376F) a finished frame:
;   IP source = OCC_telem_my_ip (the console's LAN address, sent by the PC in its hello), TTL 64, header
;   checksum, UDP checksum 0 (= none, legal for IPv4);
;   PC's MAC known (tl_udpin saw a hello): unicast to the PC's IP + MAC, ethernet header built here and pkt
;   flag 0x800 set (the TX worker then sends it as is); else 255.255.255.255 / broadcast MAC (next hop -1).
; Everything else Halo sends runs the stock code. Called at DISPATCH_LEVEL (0x1B2C25 raised IRQL): asm only.
; Packet: [pkt] -> IP header (ethernet header room before it), word [pkt+4] IP length, word [pkt+6] flags.
; ---------------------------------------------------------------------------
tl_ipout:
    HOOK_ENTER tl_ipout
    DEV_BEGIN tl_ipout_dev
    mov     eax, [esp + 4]
    mov     edx, [eax]                        ; IP header
    cmp     byte [edx + 9], 17                ; UDP
    jne     .stock
    cmp     word [edx + 20], 0x281E           ; source port 7720 (network order): the telemetry socket
    jne     .stock
    pushad
    mov     ebx, eax                          ; pkt
    mov     edi, edx                          ; IP header
    mov     eax, [OCC_telem_my_ip]
    test    eax, eax
    jnz     .src
    mov     eax, TL_DEF_IP
.src:
    mov     [edi + 12], eax
    mov     byte [edi + 8], 64                ; TTL (XNet's instance default is meant for the secure wrapper)
    mov     word [edi + 6], 0                 ; no fragment
    mov     word [edi + 26], 0                ; UDP checksum: none
    mov     ebp, -1                           ; next hop: broadcast
    cmp     byte [OCC_telem_pc_mac_ok], 0
    je      .bcast
    mov     eax, [OCC_telem_pc_ip]            ; unicast to the PC
    mov     [edi + 16], eax
    mov     eax, [OCC_telem_pc_mac]           ; ethernet: dst = PC, src = ours (instance+0x1C0), type 0x0800
    mov     [edi - 14], eax
    mov     ax, [OCC_telem_pc_mac + 4]
    mov     [edi - 10], ax
    mov     eax, [ecx + 0x1C0]
    mov     [edi - 8], eax
    mov     ax, [ecx + 0x1C4]
    mov     [edi - 4], ax
    mov     word [edi - 2], 0x0008
    or      byte [ebx + 7], 8                 ; flag 0x800: ethernet header built, TX worker sends as is
    inc     dword [OCC_telem_tx_uni]
    jmp     .ck
.bcast:
    mov     dword [edi + 16], -1
    and     byte [ebx + 7], 0xF7
    inc     dword [OCC_telem_tx_bc]
.ck:mov     word [edi + 10], 0                ; IP header checksum (one's complement of the 10-word sum)
    xor     eax, eax
    xor     esi, esi
.w: movzx   edx, word [edi + esi * 2]
    add     eax, edx
    inc     esi
    cmp     esi, 10
    jb      .w
    mov     edx, eax
    shr     edx, 16
    and     eax, 0xFFFF
    add     eax, edx
    mov     edx, eax
    shr     edx, 16
    add     eax, edx
    not     eax
    mov     [edi + 10], ax
    mov     [esp + 28], ebp                   ; popad -> eax = next hop
    popad
    push    eax                               ; next hop (ignored with flag 0x800)
    push    dword [esp + 8]                   ; pkt
    call    0x1B3FE9                          ; XNet: queue for the TX DPC (ecx = instance, ret 8)
    DEV_END tl_ipout_dev
    HOOK_EXIT tl_ipout
    ret     8
.stock:
    push    esi                               ; displaced: push esi / push edi / mov edi,[esp+0xC]
    push    edi
    mov     edi, [esp + 0xC]
    DEV_END tl_ipout_dev
    HOOK_EXIT tl_ipout
    jmp     0x1B2BB3

; udp_input 0x1B2592 (eax = UDP header, edx = IP header, cl = pkt flags): datagrams to port 7720 are
; delivered (stock XNet drops every plain datagram) and an 'HTLM' one records the sender's IP and MAC (the
; ethernet header sits right before the IP header in the RX buffer: source MAC at -8).
tl_udpin:
    HOOK_ENTER tl_udpin
    DEV_BEGIN tl_udpin_dev
    cmp     word [eax + 2], 0x281E            ; destination port 7720
    jne     .stock
    cmp     dword [eax + 8], 0x4D4C5448       ; 'HTLM'
    jne     .dl
    cmp     byte [eax + 12], 'E'              ; emergency channel: answered here, in the DPC
    je      .em
    push    ecx
    mov     ecx, [edx + 12]
    cmp     ecx, [OCC_telem_my_ip]            ; never learn ourselves
    je      .p
    mov     [OCC_telem_pc_ip], ecx
    mov     ecx, [edx - 8]
    mov     [OCC_telem_pc_mac], ecx
    mov     cx, [edx - 4]
    mov     [OCC_telem_pc_mac + 4], cx
    mov     byte [OCC_telem_pc_mac_ok], 1
.p: pop     ecx
.dl:
    DEV_END tl_udpin_dev
    HOOK_EXIT tl_udpin
    jmp 0x1B25C9
.em:pushad                                    ; (DPC: never touch occ_xmm - the game thread may be inside it)
    mov     ebp, esp
    sub     esp, 128
    and     esp, -16
    movups  [esp], xmm0
    movups  [esp + 16], xmm1
    movups  [esp + 32], xmm2
    movups  [esp + 48], xmm3
    movups  [esp + 64], xmm4
    movups  [esp + 80], xmm5
    movups  [esp + 96], xmm6
    movups  [esp + 112], xmm7
    movzx   ecx, word [eax + 4]               ; UDP length (network order)
    xchg    cl, ch
    sub     ecx, 8
    lea     edx, [eax + 8]
    push    ecx
    push    edx
    call    OCC_telem_dpc_cmd
    add     esp, 8
    movups  xmm0, [esp]
    movups  xmm1, [esp + 16]
    movups  xmm2, [esp + 32]
    movups  xmm3, [esp + 48]
    movups  xmm4, [esp + 64]
    movups  xmm5, [esp + 80]
    movups  xmm6, [esp + 96]
    movups  xmm7, [esp + 112]
    mov     esp, ebp
    popad
    DEV_END tl_udpin_dev
    HOOK_EXIT tl_udpin
    jmp     0x1B25DA                          ; consumed (udp_input's exit)
.stock:
    test    cl, 2                             ; displaced: test cl,2 / jnz deliver
    jnz     .dl
    DEV_END tl_udpin_dev
    HOOK_EXIT tl_udpin
    jmp     0x1B2597

ALIGN 4
    FR_GUARD_BEGIN g_hrtf_orig
g_hrtf_orig: times 8 db 0                     ; HalReturnToFirmware's first 6 bytes (install_cold_boot_handler)
    FR_GUARD_END g_hrtf_orig
g_slow_pm:   dd 1000                          ; CPU slow-down per mille (1000 = off)
g_slow_mode: dd 5                             ; bit 0 burn at every marker, bit 1 minus L2-miss stalls;
                                              ; bit 2 burn at every metered region's entry / exit (5 = default; 1 = the old model)
g_tl_bin:    dd 0                             ; the running point's entry TSC / its burn + dev DPCs in the spin
g_tl_bsp:    dd 0
g_tl_memcyc: dd 160                           ; TSC cycles charged per L2 miss (PMC model; fitted on HW)
g_tl_bp:     dd 0                             ; last burn point TSC / g_wait_all / PMC0 / PMC1
g_tl_bpw:    dd 0
g_tl_bpl2:   dd 0
g_tl_bpbo:   dd 0
g_tl_pbusy:  dd 0                             ; busy / L2 misses since the last point that burnt
g_tl_pl2:    dd 0
g_tl_busy:   dd 0                             ; this frame: busy TSC (native), L2 misses, bus-outstanding
g_tl_l2:     dd 0
g_tl_bo:     dd 0
g_tl_busy_last: dd 0                          ; ... the previous complete frame (telemetry TLR_CPU): busy,
g_tl_burn_last: dd 0                          ; burn, L2, bus-outstanding, then g_tl_pts (+16), g_tl_pts_last (+17)
g_tl_l2_last:   dd 0
g_tl_bo_last:   dd 0
g_tl_pts:    db 0                             ; burn points that burnt this frame
g_tl_pts_last: db 0
g_tl_pmc_ok: db 0
ALIGN 4
g_tl_wait0:  dd 0                             ; g_wait_all at the frame start (vsync_apply)
g_tl_burn:   dd 0                             ; TSC burnt this frame (reset at Present)
g_tl_next:   dd 0
g_tl_late:   db 0                             ; vsync_apply: this frame was late
s_tl_tag:    db BUILD_TAG, 0
s_st_tx:     db ' T', 0
s_st_net:    db ' NET ', 0
    FR_GUARD_BEGIN s_tl_path
s_tl_path:   db '\??\D:\telem'
s_tl_num:    db '0000'
             db '.bin', 0
    FR_GUARD_BEGIN k_cpu_slow
    FR_GUARD_END s_tl_path
k_cpu_slow:  db 'cpu_slow', 0
    FR_GUARD_END k_cpu_slow
    FR_GUARD_BEGIN k_disk_slow
k_disk_slow: db 'disk_slow', 0                  ; #258: ini disk_slow=0|1|2 (60_debug_tools.asm)
    FR_GUARD_END k_disk_slow
; governor DRAW-CALL COUNTER (+): DrawIndexedVertices (0x1842D0: stdcall type, count, indices - the indices are
; copied into the push buffer) and DrawVertices (0x184230) counted per GPU phase (tl_dc_phase = the last gpu_mark
; marker): tl_dc_n[26] draws, tl_dc_idx[26] indices / vertices; the PC reads them twice and divides by frames.
tl_dc_dip:
    HOOK_ENTER tl_dc_dip
    DEV_BEGIN tl_dc_dip_dev
    push    eax
    mov     eax, [tl_dc_phase]
    cmp     eax, 25
    jbe     .k
    mov     eax, 25
.k: inc     dword [tl_dc_n + eax*4]
    push    edx
    mov     edx, [esp + 16]                   ; count (2nd arg: ret, type, count)
    add     [tl_dc_idx + eax*4], edx
    cmp     dword [tl_dc_rec], 0              ; governor record (phase, indices pointer, count) of the next tl_dc_rec draws
    je      .nr
    dec     dword [tl_dc_rec]
    push    ecx
    mov     ecx, [tl_dc_ri]
    and     ecx, 255
    imul    ecx, ecx, 12
    mov     [tl_dc_ring + ecx], eax
    mov     [tl_dc_ring + ecx + 8], edx
    mov     edx, [esp + 24]                   ; indices pointer (3rd arg)
    mov     [tl_dc_ring + ecx + 4], edx
    inc     dword [tl_dc_ri]
    pop     ecx
.nr:pop     edx
    pop     eax
    DEV_END tl_dc_dip_dev
    HOOK_EXIT tl_dc_dip
    jmp     div_hook                          ; governor the push-buffer index cache (53_cpu_levers.asm), then stock
tl_dc_dv:
    HOOK_ENTER tl_dc_dv
    DEV_BEGIN tl_dc_dv_dev
    push    eax
    mov     eax, [tl_dc_phase]
    cmp     eax, 25
    jbe     .k
    mov     eax, 25
.k: inc     dword [tl_dc_vn + eax*4]
    pop     eax
    push    ebx                               ; displaced: push ebx; mov ebx, [0x192390]
    mov     ebx, [0x192390]
    DEV_END tl_dc_dv_dev
    HOOK_EXIT tl_dc_dv
    jmp     0x184237
;  governor tick study : object_update's node-matrix (0x8DDF0, stdcall handle) and map reconnect (0x8D760: EAX
;  handle, stdcall 2 args) calls timed with RDTSC -> OCC_nm_acc / OCC_nm_racc (buckets: seen x distance, type)
nm_wrap:
    HOOK_ENTER nm_wrap
    DEV_BEGIN nm_wrap_pre
    rdtsc
    mov     [nm_t0], eax
    push    dword [esp + 4]
    DEV_END nm_wrap_pre
    call    nmx_wrap                          ; (the node-matrix skip, 53_cpu_levers.asm)
    DEV_BEGIN nm_wrap_post
    rdtsc
    sub     eax, [nm_t0]
    pushad
    call    occ_xsave
    push    eax
    push    dword [esp + 36 + 4]
    call    OCC_nm_acc
    add     esp, 8
    call    occ_xrest
    popad
    DEV_END nm_wrap_post
    HOOK_EXIT nm_wrap
    ret     4
nm_rwrap:
    HOOK_ENTER nm_rwrap
    DEV_BEGIN nm_rwrap_pre
    mov     [nm_h], eax
    rdtsc
    mov     [nm_t1], eax
    mov     eax, [nm_h]
    push    dword [esp + 8]
    push    dword [esp + 8]
    DEV_END nm_rwrap_pre
    call    att_wrap                          ; (governor tick-detail attachments, 53_cpu_levers.asm)
    DEV_BEGIN nm_rwrap_post
    rdtsc
    sub     eax, [nm_t1]
    pushad
    call    occ_xsave
    push    eax
    push    dword [nm_h]
    call    OCC_nm_racc
    add     esp, 8
    call    occ_xrest
    popad
    DEV_END nm_rwrap_post
    HOOK_EXIT nm_rwrap
    ret     8
nm_t0:  dd 0
nm_t1:  dd 0
nm_h:   dd 0
tl_dc_phase:    dd 0
    FR_GUARD_BEGIN tl_dc_n
tl_dc_n:        times 26 dd 0
    FR_GUARD_END tl_dc_n
    FR_GUARD_BEGIN tl_dc_idx
tl_dc_idx:      times 26 dd 0
    FR_GUARD_END tl_dc_idx
    FR_GUARD_BEGIN tl_dc_vn
tl_dc_vn:       times 26 dd 0
    FR_GUARD_END tl_dc_vn
tl_dc_rec:      dd 0
tl_dc_ri:       dd 0
    FR_GUARD_BEGIN tl_dc_ring
tl_dc_ring:     times 256 * 3 dd 0
    FR_GUARD_END tl_dc_ring

; RENDER-TARGET MAP PROBE (telem only; docs/modules/memory.md). Counts, over a window of N whole frames,
; every rasterizer_set_render_target 0x7E8A0 (DI = case, AL = bind depth) and rasterizer_set_texture_target 0x7E790
; (CX = case, stage on the stack) call by (caller, case, stage / depth flag, phase = tl_dc_phase, the last gpu_mark), and
; every D3DDevice_SetRenderTarget 0x1812C0 (Halo's, D3D's AA copy's and the mod's own binds) by (surface, phase) with the
; surface's Data / Size / Format and the zeta. At the end of the window it snapshots Format / Size of Halo's texture-target
; headers. Idle cost: one compare per call; one poke arms it and one 1 KB peek reads it.
; Block rt74_blk (1024 B):
;   +0x000 hdr  magic 'RT74', arm (PC writes N; taken at the next GM_PRESENT mark), left, frames, nsite, nsurf, drops,
;               g_frame_count 0x1F8C70 at the end
;   +0x020 sites[48] x 12 B: caller (return address), key = phase | case << 8 | stage_or_depth << 16 | kind << 24
;               (kind 0 = render target 0x7E8A0, 1 = texture target 0x7E790), count
;   +0x260 surfs[12] x 28 B: surface, Data, Size, Format, zeta, caller of 0x1812C0, phase | flags << 8 | count << 16
;               (flags bit 0: Data differed between binds, i.e. a rotating back buffer)
;   +0x3B0 tex[9] x 8 B: Format, Size of [0x2E359C] [0x2E35A0] [0x2E35AC] [0x2E35BC] [0x2E35C4] [0x2E35CC] [0x2E35D4]
;               [0x2E35DC] [0x2E35F0] (0 when the pointer is 0)
RT74_NSITE equ 48
RT74_NSURF equ 12
RT74_SITES equ 0x20
RT74_SURFS equ 0x260
RT74_TEX   equ 0x3B0
; rt74_frame: from gpu_mark at GM_PRESENT (pushad context, EAX free). Arms a window or counts one frame of it.
rt74_frame:
    DEV_BEGIN rt74_frame_dev
    mov     eax, [rt74_blk + 4]
    test    eax, eax
    jz      .cnt
    push    edi
    push    ecx
    mov     edi, rt74_blk + 8
    xor     eax, eax
    mov     ecx, (1024 - 8) / 4
    rep     stosd
    pop     ecx
    pop     edi
    mov     eax, [rt74_blk + 4]
    mov     [rt74_blk + 8], eax                ; left = N
    mov     dword [rt74_blk + 4], 0

    DEV_END rt74_frame_dev
    ret
.cnt:
    cmp     dword [rt74_blk + 8], 0
    je      .x
    inc     dword [rt74_blk + 0xC]
    dec     dword [rt74_blk + 8]
    jnz     .x
    push    esi                               ; window end: snapshot Halo's texture-target headers
    push    edi
    push    ecx
    mov     esi, rt74_tptr
    mov     edi, rt74_blk + RT74_TEX
    mov     ecx, 9
.t: mov     eax, [esi]
    mov     eax, [eax]
    test    eax, eax
    jz      .z
    push    dword [eax + 0x10]
    mov     eax, [eax + 0xC]
    mov     [edi], eax
    pop     eax
    mov     [edi + 4], eax
.z: add     esi, 4
    add     edi, 8
    dec     ecx
    jnz     .t
    mov     eax, [0x1F8C70]
    mov     [rt74_blk + 0x1C], eax
    pop     ecx
    pop     edi
    pop     esi
.x:
    DEV_END rt74_frame_dev
    ret
; rt74_site: EAX = key without phase (case | stage << 8 | kind << 16, shifted below), EDX = caller. All registers kept.
rt74_site:
    DEV_BEGIN rt74_site_dev
    pushad
    shl     eax, 8
    mov     ecx, [tl_dc_phase]
    and     ecx, 0xFF
    or      eax, ecx
    mov     esi, rt74_blk + RT74_SITES
    mov     ecx, [rt74_blk + 0x10]
.l: test    ecx, ecx
    jz      .new
    cmp     [esi], edx
    jne     .n
    cmp     [esi + 4], eax
    je      .hit
.n: add     esi, 12
    dec     ecx
    jmp     .l
.new:
    cmp     dword [rt74_blk + 0x10], RT74_NSITE
    jae     .drop
    mov     [esi], edx
    mov     [esi + 4], eax
    mov     dword [esi + 8], 0
    inc     dword [rt74_blk + 0x10]
.hit:
    inc     dword [esi + 8]
    popad

    DEV_END rt74_site_dev
    ret
.drop:
    inc     dword [rt74_blk + 0x18]
    popad

    DEV_END rt74_site_dev
    ret
; entry JMP @0x7E8A0 (rasterizer_set_render_target): DI = case, AL = bind depth, [esp] = caller
rt74_rt:
    HOOK_ENTER rt74_rt
    DEV_BEGIN rt74_rt_dev
    cmp     dword [rt74_blk + 8], 0
    je      .go
    push    eax
    push    edx
    movzx   edx, al
    neg     edx
    sbb     edx, edx
    and     edx, 0x100                        ; depth flag -> bit 8
    movzx   eax, di
    and     eax, 0xFF
    or      eax, edx                          ; kind 0
    mov     edx, [esp + 8]
    call    rt74_site
    pop     edx
    pop     eax
.go:
    sub     esp, 0x34                         ; displaced: sub esp, 0x34; movsx ecx, di
    movsx   ecx, di
    DEV_END rt74_rt_dev
    HOOK_EXIT rt74_rt
    jmp     0x07E8A6
; from screen_tex_hook (0x7E790): CX = case, [esp + 4] = Halo's caller, [esp + 8] = stage. All registers kept.
rt74_tex:
    DEV_BEGIN rt74_tex_dev
    cmp     dword [rt74_blk + 8], 0
    je      .x
    push    eax
    push    edx
    mov     eax, [esp + 16]                   ; stage
    and     eax, 0xFF
    shl     eax, 8
    mov     al, cl
    or      eax, 0x10000                      ; kind 1
    mov     edx, [esp + 12]
    call    rt74_site
    pop     edx
    pop     eax
.x:
    DEV_END rt74_tex_dev
    ret
; entry JMP @0x18A630 (D3D's PGRAPH interrupt / error path, fastcall ECX -> [ECX] = NV2A base; DPC or D3D's idle
; waits): gpu_own.c gown_dpc_hook snapshots INTR / NSOURCE / TRAPPED_* / PFIFO before D3D clears them, then the 5 displaced bytes.
gown_dpc_stub:
    pushad
    push    ecx
    call    OCC_gown_dpc_hook                 ; (general-regs-only C, MMIO reads only)
    add     esp, 4
    popad
    sub     esp, 8                            ; displaced: sub esp, 8; push ebx; push ebp
    push    ebx
    push    ebp
    jmp     0x18A635
; entry JMP @0x1812C0 (D3DDevice_SetRenderTarget, stdcall (surface, zeta)): [esp] = caller
rt74_srt:
    HOOK_ENTER rt74_srt
    DEV_BEGIN rt74_srt_dev
    cmp     dword [rt74_blk + 8], 0
    je      .go
    pushad
    mov     ebx, [esp + 36]                   ; surface (0 = keep the current one: dev+0x40C)
    test    ebx, ebx
    jnz     .s
    mov     eax, [0x192390]
    mov     ebx, [eax + 0x40C]
.s: test    ebx, ebx
    jz      .pop
    mov     ecx, [tl_dc_phase]
    and     ecx, 0xFF
    mov     esi, rt74_blk + RT74_SURFS
    mov     edx, [rt74_blk + 0x14]
.l: test    edx, edx
    jz      .new
    cmp     [esi], ebx
    jne     .n
    cmp     [esi + 24], cl
    je      .hit
.n: add     esi, 28
    dec     edx
    jmp     .l
.new:
    cmp     dword [rt74_blk + 0x14], RT74_NSURF
    jae     .drop
    inc     dword [rt74_blk + 0x14]
    mov     [esi], ebx
    mov     eax, [ebx + 4]
    mov     [esi + 4], eax
    mov     eax, [ebx + 0x10]
    mov     [esi + 8], eax
    mov     eax, [ebx + 0xC]
    mov     [esi + 12], eax
    mov     eax, [esp + 40]
    mov     [esi + 16], eax
    mov     eax, [esp + 32]
    mov     [esi + 20], eax
    mov     [esi + 24], ecx
.hit:
    mov     eax, [ebx + 4]
    cmp     [esi + 4], eax
    je      .c
    or      byte [esi + 25], 1
.c: add     dword [esi + 24], 0x10000
.pop:
    popad
.go:
    cmp     byte [OCC_arena_act], 0           ; binds of the arena's headers (gpu_arena.c telemetry)
    je      .ga
    pushad
    push    dword [esp + 36]                  ; surface
    call    OCC_arena_bind
    add     esp, 4
    popad
.ga:
    sub     esp, 0x20                         ; displaced: sub esp, 0x20; push ebx; push ebp
    push    ebx
    push    ebp
    DEV_END rt74_srt_dev
    HOOK_EXIT rt74_srt
    jmp     0x1812C5
.drop:
    inc     dword [rt74_blk + 0x18]
    jmp     .pop
rt74_tptr: dd 0x2E359C, 0x2E35A0, 0x2E35AC, 0x2E35BC, 0x2E35C4, 0x2E35CC, 0x2E35D4, 0x2E35DC, 0x2E35F0
ALIGN 4
    FR_GUARD_BEGIN rt74_blk
rt74_blk:   dd 0x34375452                     ; 'RT74'
rt74_arm:   times 255 dd 0                    ; (rt74_blk + 4 = the arm word)
    FR_GUARD_END rt74_blk
%endif

; KeBugCheckEx / KeBugCheck entries (#261: assembled in every telem-set build; the fr_timer_dpc below stays FLIGHTREC) (6-byte push / ret patch at the export, telem_kbc_boot). [esp] = the caller's return
; address, then the arguments. Record (OCC_telem_kbc), write back the caches, full reset (0xCF9): never returns to the kernel.
kbc_entry_ex:
    pushfd
    cli
    pushad
    push    dword [esp + 32]                  ; EFLAGS
    push    0                                 ; KeBugCheckEx
    lea     eax, [esp + 8 + 36]
    push    eax
    call    OCC_telem_kbc
    jmp     kbc_reset
kbc_entry:
    pushfd
    cli
    pushad
    push    dword [esp + 32]
    push    1                                 ; KeBugCheck
    lea     eax, [esp + 8 + 36]
    push    eax
    call    OCC_telem_kbc
kbc_reset:
    cli
    wbinvd                                    ; the record page (cached) reaches DRAM
    jmp     smc_reset_polled                  ; SMC reset by polled SMBus, 0xCF9 only as the last resort

%ifdef FLIGHTREC
; KDPC DeferredRoutine stdcall(dpc, context, arg1, arg2). Private save area: the
; game thread may already be in occ_xsave. Preserve x87, MXCSR and all XMM regs.
fr_timer_dpc:
    pushfd
    pushad
    sub esp, 528
    lea eax, [esp+15]
    and eax, -16
    fxsave [eax]
    push eax
    cld
    call OCC_fr_beacon
    pop eax
    fxrstor [eax]
    add esp, 528
    popad
    popfd
    ret 16
%endif

%ifdef FLIGHTREC
; ---------------------------------------------------------------------------
; : the camera-cluster trap (C side: src/dev/trap163.c, armed by the poke t163_on). Patch table entries in
; 11_patch_table.asm (FLIGHTREC block). Every stub keeps every register and EFLAGS; with t163_on = 0 each one is the stock
; instruction plus a flag test.
; ---------------------------------------------------------------------------
; the six stock writers of [0x2FEDC4] / [0x39BE58]: the store, then (armed) t163_wlog(site, value). Reached by a 5-byte CALL
; (+ NOPs) over the store; flags are live across some of them (0x531DE cmp -> 0x531FB je, 0x58D81 test -> 0x58DA6 je).
%macro T163_W 4                                   ; label, destination, source, site
%1:
    pushfd
    mov     dword [%2], %3
    cmp     dword [OCC_t163_on], 0
    je      %%x
    pushad
    cld
    push    dword [%2]
    push    %4
    call    OCC_t163_wlog
    add     esp, 8
    popad
%%x:
    popfd
    ret
%endmacro
T163_W t163_w1, 0x2FEDC4, 0xFFFFFFFF, 1           ; 0x531E1 mov [0x2FEDC4], -1      (render_camera_cluster_update)
T163_W t163_w2, 0x2FEDC4, eax, 2                  ; 0x53210 mov [0x2FEDC4], eax     (the camera leaf's cluster)
T163_W t163_w3, 0x2FEDC4, eax, 3                  ; 0x5DB5F mov [0x2FEDC4], eax     (mirror camera cluster)
T163_W t163_w4, 0x2FEDC4, edx, 4                  ; 0x5DB7F mov [0x2FEDC4], edx     (mirror pass restore)
T163_W t163_w5, 0x39BE58, eax, 5                  ; 0x58D87 mov [0x39BE58], eax     (structure_bsp_switch)
T163_W t163_w6, 0x39BE58, ebx, 6                  ; 0x58492 mov [0x39BE58], ebx     (scenario_unload)
; CALL 0x531B0 @0x5D9A8 (render_player_window; register arguments edx / bl): armed -> call it, then t163_snapshot(bsp before)
t163_ccu:
    cmp     dword [OCC_t163_on], 0                ; (flags: 0x531B0 sets its own; nothing before it reads them)
    jne     .on
    jmp     0x0531B0
.on:
    push    dword [0x39BE58]                      ; the BSP pointer before (0x531B0 takes no stack arguments)
    call    0x0531B0
    pushfd
    pushad
    cld
    push    dword [esp + 36]
    call    OCC_t163_snapshot
    add     esp, 4
    popad
    popfd
    lea     esp, [esp + 4]                        ; (drop the saved pointer, flags kept)
    ret
; CALL 0x539C0 @0x5D4AB (render_window; no register arguments): armed -> t163_check(sp, caller); a capture -> breadcrumb
; (t163_check already clamped the cluster to -1 when it could)
t163_vis:
    pushfd
    cmp     dword [OCC_t163_on], 0
    je      .x
    pushad
    cld
    push    dword [ebp + 4]                       ; render_window's return address (ebp = its frame: 0x5D410 push ebp / mov ebp, esp)
    lea     eax, [esp + 4 + 32 + 4]               ; the call site's stack: [0] = 0x5D4B0
    push    eax
    call    OCC_t163_check
    add     esp, 8
    test    eax, eax
    jz      .n
    mov     edx, eax                              ; v1 = kind, v2 = the cluster now (after the guard)
    mov     ecx, [0x2FEDC4]
    mov     eax, BC_T163
    call    bc_add
.n: popad
.x: popfd
    jmp     0x0539C0
; t0d_rw tail (armed): render_windows (stdcall, 6 args) as a call between t163_inr = 1 / 0
t163_rw:
    pop     dword [t163_rw_ret]
    mov     dword [OCC_t163_inr], 1
    mov     dword [OCC_t163_snap], 0              ; no snapshot of this frame yet
    inc     dword [OCC_t163_st + 4 * 14]          ; T163_RENDERS (trap163.c enum)
    call    0x05DBC0
    mov     dword [OCC_t163_inr], 0
    push    dword [t163_rw_ret]
    ret
t163_rw_ret: dd 0
%endif
