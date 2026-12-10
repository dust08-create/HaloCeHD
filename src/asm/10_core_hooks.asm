; PART 1  CORE HOOKS
; Boot entry, memory expansion and the original HUD / text / loading
; screen hooks, followed by the STATIC PATCH TABLE (all byte patches).
; ############################################################################

; ============================================================================
; ENTRY POINT - on init from single hook
; ============================================================================

kernel_init:
    HOOK_ENTER kernel_init
    pushad
    pushfd

    ; Resolve kernel exports
    call    resolve_kernel_exports

    ; scratch memory for runtime UI tag injection (mod options menu)
    call    mod_menu_boot_init

    ; settings from D:\halo_hd.ini (if present)
%ifdef HANGG
    call    dev_boot
    mov     dword [OCC_dv_img], CAVE_SIZE - CAVE_SIZE_REL   ; the dev image's extra bytes over the release (dv_mem.c)
%endif
    call    ini_load
%ifdef TELEM
    call    telem_boot                    ; telemetry: asm variable addresses for src/dev/telem.c
%endif
    call    crash_init                    ; D:\crash.log on exceptions

    ; Apply former static XBE edits (resolution + 128MB D3D masks)
    call    apply_static_patches

    ; resolution site table for the boot mode (720P),
    call    res_boot_init

    ; Install memory handler patch
    call    install_mem_handler_patch

    ; Patch memory limit signature
    call    patch_mem_limit_signature

%ifdef HANGG
    ; #670 (#659 S1): the dw arena (4 MB at 76 MB, dev / playtest only), reserved right AFTER the limit patch (D-arch-192: a cold boot refuses
    ; anything above 64 MB before it) and before mem64's wall, the FB pool and Halo's fixed blocks. dw_boot(ini); xmm saved for the C code.
    call    occ_xsave
    push    g_ini_buf
    call    OCC_dw_boot
    add     esp, 4
    call    occ_xrest
%endif

%ifdef FLIGHTREC
    ; mem64 = the stock 64 MB budget (ini mem64=1): the wall of upper pages, BEFORE the FB pool and Halo's
    ; fixed XPhysicalAlloc blocks. Returns the FB pool size under mem64 (0 = none) or -1 (mem64 off: FB_POOL_HUGE).
    call    occ_xsave
    push    dword [OCC_dv_img]            ; the dev cave's extra image pages (dev memory)
    push    g_ini_buf
    call    OCC_m64_boot
    add     esp, 8
    call    occ_xrest
    mov     [g_m64_fb], eax
%endif

    ; Stock texture_cache_init owns the 22 MB texture cache.

    ; reserve the D3D frame buffer pool (see PART 3)
    call    fb_pool_init

    ; Install cold boot handler
    call    install_cold_boot_handler

    ; Install Widget scaling hook
    call    install_widget_hook

    ; Install Text UV Inset hook
    call    install_text_uv_hook

    ; Install render_quad_generic hook
    call    install_render_quad_hook

    ; Install postgame text hook
    call    install_postgame_text_hook



    ; Install cinematic title hook
    call    install_cinematic_title_hook

    ; split screen dividers -> resolution site table (HD modes only)

    ; Install sniper scope fix hook
    call    install_element_hook

    ; Suppress scope text/numbers in split-screen
    call    install_scope_text_suppress

    ; Install meter/number render hook
    call    install_meter_hook

    ; Install loading screen hooks (v139)
    call    install_loading_hook

    ; Conditional Vec2/Vec3 2x (v256)
    call    install_geometry_wrapper

    ; v259: scope overlay render skip
    call    install_render_skip_hook

    popfd
    popad

    ; Call original init function and return
    call    PATCH_ORIG_INIT
    HOOK_EXIT kernel_init
    ret

; Walk xboxkrnl's PE export table (base 0x80010000) by ordinal and store
; the function pointers we call directly (ptr_* variables).
resolve_kernel_exports:
    push    esi
    push    ebx
    push    ecx
    push    edx
    mov     esi, KERNEL_BASE
    mov     eax, [esi + 0x3C]
    mov     ebx, [esi + eax + 0x78]
    add     ebx, esi
    mov     edx, [ebx + 0x1C]
    add     edx, esi
    ; HalWriteSMBusValue (ordinal 0x32 = 50)
    mov     ecx, ORDINAL_HalWriteSMBusValue
    sub     ecx, [ebx + 0x10]
    mov     eax, [edx + ecx*4]
    add     eax, esi
    mov     [ptr_HalWriteSMBusValue], eax
    ; MmAllocateContiguousMemoryEx (ordinal 0xA6 = 166)
    mov     ecx, ORDINAL_MmAllocateContiguous
    sub     ecx, [ebx + 0x10]
    mov     eax, [edx + ecx*4]
    add     eax, esi
    mov     [ptr_MmAllocateContiguous], eax
    ; HalReturnToFirmware (ordinal 0x31 = 49) - hooked by the cold-boot trap so
    ; leaving the game (reboot/dashboard) does a full power-cycle reset
    mov     ecx, ORDINAL_HalReturnToFirmware
    sub     ecx, [ebx + 0x10]
    mov     eax, [edx + ecx*4]
    add     eax, esi
    mov     [ptr_HalReturnToFirmware], eax
    ; MmQueryStatistics (ordinal 0xB5 = 181) - debug stats
    mov     ecx, ORDINAL_MmQueryStatistics
    sub     ecx, [ebx + 0x10]
    mov     eax, [edx + ecx*4]
    add     eax, esi
    mov     [ptr_MmQueryStatistics], eax
    ; file I/O for screenshots / ini (NtClose 187, NtCreateFile 190,
    ;       NtReadFile 219, NtWriteFile 236)
    mov     ecx, 187
    sub     ecx, [ebx + 0x10]
    mov     eax, [edx + ecx*4]
    add     eax, esi
    mov     [ptr_NtClose], eax
    mov     ecx, 190
    sub     ecx, [ebx + 0x10]
    mov     eax, [edx + ecx*4]
    add     eax, esi
    mov     [ptr_NtCreateFile], eax
    mov     ecx, 219
    sub     ecx, [ebx + 0x10]
    mov     eax, [edx + ecx*4]
    add     eax, esi
    mov     [ptr_NtReadFile], eax
    mov     ecx, 236
    sub     ecx, [ebx + 0x10]
    mov     eax, [edx + ecx*4]
    add     eax, esi
    mov     [ptr_NtWriteFile], eax
    pop     edx
    pop     ecx
    pop     ebx
    pop     esi
    ret

; ============================================================================
; MEMORY PATCHES (Same as v47)
; ============================================================================

install_mem_handler_patch:
    push    eax
    push    edi
    mov     edi, PATCH_MEM_HANDLER
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    mov     byte [edi], 0xE9
    mov     eax, mem_handler_replacement
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

; JMP target from PATCH_MEM_HANDLER (0x15674): the displaced code with the
; physical address limit raised to 0x03FFB000, then back into Halo.
mem_handler_replacement:
    HOOK_ENTER mem_handler_replacement
    xor     edx, edx
    mov     eax, 0x03FFB000
    HOOK_EXIT mem_handler_replacement
    jmp     PATCH_MEM_HANDLER + 5

; Find the 64MB limit constant (MEM_LIMIT_SIGNATURE) in the first 0x80
; bytes of MmAllocateContiguousMemory and widen it (MEM_LIMIT_PATCHED) so
; contiguous allocations may come from the upper 64MB on 128MB consoles.
patch_mem_limit_signature:
    push    eax
    push    esi
    push    edi
    mov     esi, [ptr_MmAllocateContiguous]
    lea     edi, [esi + 0x80]
.search:
    cmp     dword [esi], MEM_LIMIT_SIGNATURE
    je      .found
    inc     esi
    cmp     esi, edi
    jl      .search
    jmp     .done
.found:
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    mov     dword [esi], MEM_LIMIT_PATCHED
    pop     eax
    mov     cr0, eax
    popfd
.done:
    pop     edi
    pop     esi
    pop     eax
    ret

; Overwrite the start of HalReturnToFirmware with "push
; cold_boot_handler; ret": any reboot/return to dashboard from the game
; becomes a cold reboot (SMC reset for an ordinary request, else the PCI reset 0xCF9; R1), so the patched
; memory setup never survives a warm restart.
install_cold_boot_handler:
    push    eax
    push    edi
    mov     edi, [ptr_HalReturnToFirmware]
%ifdef HANGG
    cmp     dword [OCC_dw_kp_p4va], 0             ; #717 (S14b): the signature was found at a site after the export start (a prologue variant): the trap goes there
    je      .p4va0
    mov     edi, [OCC_dw_kp_p4va]
.p4va0:
%endif
%ifdef TELEM
    cmp     byte [edi], 0x68             ; already trapped (second call): keep the saved bytes
    je      .saved
    mov     eax, [edi]                    ; keep the original bytes for telem_kexec
    mov     [g_hrtf_orig], eax
    mov     ax, [edi + 4]
    mov     [g_hrtf_orig + 4], ax
.saved:
    mov     dword [OCC_dw_halt_addr], halt_spin   ; #675: drill 9 (dw_fire.c) jumps here
%endif
%ifdef HANGG
    cmp     dword [OCC_dw_kp_p4bad], 0            ; #683 (S14): dw_kpatch.c compared HalReturnToFirmware's prologue with its signature and it differs: no write (other kernels run without the trap)
    jne     .skip_trap
%endif
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    ; Replace first 6 bytes with: push cold_boot_handler; ret
    mov     byte [edi], 0x68
    mov     dword [edi + 1], cold_boot_handler
    mov     byte [edi + 5], 0xC3
    pop     eax
    mov     cr0, eax
    popfd
%ifdef HANGG
    call    occ_xsave                         ; #683: the arena record learns the target just written (the restore takes only a trap that goes there)
    push    cold_boot_handler
    call    OCC_dw_kp_p4set
    add     esp, 4
    call    occ_xrest
%endif
.skip_trap:
    pop     edi
    pop     eax
    ret

%ifdef HANGG
; #681 (#659 S12): the call to core_save_file (0x31160) in Halo's main loop (0xBD69F; stdcall (name, base), EDI = size, AL = ok). dw_snap_cs(base, size) (C, dw_snap.c) copies the
; live state into the snapshot buffer when the rolling snapshot asked for this save and sets dw_snap_sw: then the 3.4 MB D: write is skipped (return AL = 1). Any other core_save
; (scene save, playtest bug snapshot) has no request: stock. PLAYTEST's pt_coresave_hook calls this too (its own timing around it).
dw_cs_hook:
    HOOK_ENTER dw_cs_hook
    pushfd
    pushad
    cld
    push    edi                               ; size
    push    dword [esp + 4 + 36 + 8]          ; base (ret, name, base at entry; 36 bytes of saves and the pushed size)
    call    OCC_dw_snap_cs
    add     esp, 8
    popad
    popfd
    cmp     dword [OCC_dw_snap_sw], 0
    je      .real
    mov     dword [OCC_dw_snap_sw], 0
    mov     al, 1                             ; "saved"
    HOOK_EXIT dw_cs_hook
    ret     8
.real:
    push    dword [esp + 8]                   ; base
    push    dword [esp + 8]                   ; name
    call    0x031160
    HOOK_EXIT dw_cs_hook
    ret     8

%ifdef PLAYTEST
%ifndef TELEM
; #682 (#659 S13): the PLAYTEST-only build has no telem hook on input_update's CALL XInputGetState @0xE3991 (EBP = &handles[port], handle and state on the stack): the real read, then dwi_pad(state, 0)
; for port 0 (dw_input.c: log the pad the game saw). Ports 1-3 and any other caller are not logged.
dw_xin:
    HOOK_ENTER dw_xin
    push    dword [esp + 8]                   ; state
    push    dword [esp + 8]                   ; handle
    call    0x1D138D                          ; XInputGetState (stdcall, pops both)
    test    eax, eax
    jl      .x
    mov     edx, ebp
    sub     edx, 0x276A4C                     ; 4 * port (Halo's XInput handle array)
    jnz     .x
    pushad
    cld
    call    occ_xsave
    push    dword 0                           ; port
    push    dword [esp + 44]                  ; XINPUT_STATE * (pushad frame 32 + ret 4 + handle 4 + 4 pushed)
    call    OCC_dwi_pad
    add     esp, 8
    call    occ_xrest
    popad
.x: HOOK_EXIT dw_xin
    ret     8
%endif

; #716 S17 slice D (dw_resume.c, PLAYTEST builds): the resume boot.
; dw_rs_boot_hook replaces the CALL 0xBD120 @0xBD467 in q_main_loop's prologue (after effects_initialize, before the ui map / intro / menu): the C side decides and may set the map name and the core_load request, then 0xBD120 runs.
dw_rs_boot_hook:
    HOOK_ENTER dw_rs_boot_hook
    pushfd
    pushad
    cld
    call    occ_xsave
    push    g_ini_buf
    call    OCC_dw_rs_boot
    add     esp, 4
    call    occ_xrest
    popad
    popfd
    jmp     0x0BD120
; dw_rs_load_hook replaces the CALL 0x31A10 @0xBD6B9 (core_load_file, EAX = name). core_load_file's two halves format "%s" (patched, dw_rs_fmt) instead of "d:\core\%s", so the name must be the full path:
; dw_rs_name gives it ("Z:\h720\snapN.bin" for the resume load, "d:\core\" + the stock name otherwise). Then the playtest hook (counts the load, breadcrumb), then dw_rs_loaded (pause).
dw_rs_load_hook:
    pushad
    cld
    call    occ_xsave
    push    eax
    call    OCC_dw_rs_name
    add     esp, 4
    call    occ_xrest
    mov     [esp + 28], eax                   ; popad's EAX
    popad
    call    pt_coreload_hook
    pushad
    cld
    call    occ_xsave
    call    OCC_dw_rs_loaded
    call    occ_xrest
    popad
    ret
dw_rs_fmt: db '%s', 0
%endif

; #682 (#659 S13): the main loop's CALL 0xBB5D0 @0xBD801 (the frame throttle: it measures the frame dt into 0x2E3680 from wall time; input_update ran BEFORE it in the pass, so the pad hook cannot
; set the dt). Right after it, before `input` (look / aim, 0xFA500) and game_time_update take dt * [0x2E36BE]: dwi_dt() (C, dw_input.c) logs the dt or, in replay, replaces it with the logged one.
dw_thr_hook:
    HOOK_ENTER dw_thr_hook
    call    0x0BB5D0
    pushfd
    pushad
    cld
    call    occ_xsave
    call    OCC_dwi_dt
    call    occ_xrest
    popad
    popfd
    HOOK_EXIT dw_thr_hook
    ret

; #682 (#659 S13): game_time_update (0xFA920) has just worked out how many ticks this frame runs (EBP, from the frame's wall time: the one part of the schedule that differs between two
; runs). dwi_ticks(EBP) (C, dw_input.c) logs it while the input log records and returns the LOGGED count while a replay runs; otherwise it returns EBP. Replaces the stock
; `test ebp,ebp / jle 0xFAB4F` (8 bytes at 0xFAAA6) and rejoins at the tick loop head 0xFAAAE. The x87 stack is not touched (C is SSE code: occ_xsave keeps xmm0-7).
dw_tk_hook:
    HOOK_ENTER dw_tk_hook
    pushfd
    pushad
    cld
    call    occ_xsave
    push    ebp
    call    OCC_dwi_ticks
    add     esp, 4
    call    occ_xrest
    mov     [esp + 8], eax                    ; pushad frame: edi, esi, ebp, ...: the saved EBP is popped back as the count
    popad
    popfd
    HOOK_EXIT dw_tk_hook
    test    ebp, ebp
    jle     near 0x0FAB4F
    jmp     0x0FAAAE
%endif

cold_boot_handler:
    HOOK_ENTER cold_boot_handler
%ifdef HANGG                                  ; #671: the dev flavours (playtest too, which had no trap report); OCC_dw_hrtf_trap is built in every one of them
    ; : a kernel bugcheck reaches HalReturnToFirmware(4) with IF clear / IRQL HIGH, where the
    ; SMBus write below never completes (silent hard lock). OCC_dw_hrtf_trap: an ordinary reboot request returns 0; a fatal context goes to the
    ; one fatal path (dw_fire: sealed record, quick reboot or SMC reset) and does not return, or returns 1 when dw is not armed: skip the interrupt-driven SMBus write and reset at once.
    pushfd
    cli
    pushad
    cld
    push    dword [esp + 32]                  ; EFLAGS at the trap
    lea     eax, [esp + 4 + 36]               ; entry ESP: [0] caller's return address, [1] routine
    push    eax
    call    OCC_dw_hrtf_trap
    add     esp, 8
    mov     [esp + 28], eax                   ; -> EAX after popad
    popad
    popfd
    test    eax, eax
    jnz     .reset
%endif
    ; R1 (every flavour): SMC power command (SMBus 0x20 reg 2 = 1: reset) only for an ordinary reboot request
    ; (routine 1 / 2, IF set). A fatal context (bugcheck: routine 4 or 0, IF clear) can never finish the SMBus write
    ; (interrupt-driven): go straight to the 0xCF9 full reset, which is equally cold (CPU + MCPX reset, the kernel
    ; is reloaded from flash; the patched memory setup cannot survive).
    pushfd
    pop     eax
    test    eax, 0x200
    jz      .reset
    mov     eax, [esp + 4]                    ; routine
    cmp     eax, 1
    je      .smc
    cmp     eax, 2
    jne     .reset
.smc:
    push    1
    push    0
    push    2
    push    0x20
    call    [ptr_HalWriteSMBusValue]
.ord_reset:
    mov     dx, 0xCF9                         ; (the proven ordinary path: kernel SMBus write, then the PCI reset)
    mov     al, 0x0E
    out     dx, al
    cli
%ifdef HANGG
    jmp     halt_spin                         ; #675: never hlt (only an external reset wakes a halted CPU): spin on halt_cell
%else
    hlt
    jmp     $ - 2
%endif
.reset:
    jmp     smc_reset_polled                  ; b40d: a fatal context resets through the SMC by POLLED SMBus

; b40d (every flavour): reset the box from any context (interrupts off, bugcheck): the SMC reset command
; (SMBus address 0x20 = SMC write, register 2, value 1 = reset; the same request HalWriteSMBusValue(0x20, 2, 0, 1) makes)
; written by POLLING the MCPX SMBus host controller at I/O 0xC000 (status +0, control +2, address +4, data +6, command +8;
; control 0x1A = start a byte-data write) instead of the kernel's interrupt-driven driver. Every wait is bounded; if the SMC
; does not take it (error / timeout) or the box is still running ~1 s later, 0xCF9 = 0x0E is the last resort. Never returns.
smc_reset_polled:
    cli
    mov     ecx, 0x20000                      ; a transfer of the kernel's still running: wait for the host to go idle (bounded)
.bz:mov     dx, 0xC000
    in      ax, dx
    test    ax, 0x0800
    jz      .go
    dec     ecx
    jnz     .bz
.go:mov     dx, 0xC000
    mov     ax, 0xFFFF                        ; clear every status / error bit
    out     dx, ax
    mov     dx, 0xC004
    mov     al, 0x20                          ; SMC, write
    out     dx, al
    mov     dx, 0xC008
    mov     al, 0x02                          ; register 2: power / reset control
    out     dx, al
    mov     dx, 0xC006
    mov     al, 0x01                          ; 1 = reset
    out     dx, al
    mov     dx, 0xC002
    mov     al, 0x1A                          ; start, byte-data protocol
    out     dx, al
    mov     ecx, 0x100000                     ; ~1 s of status reads at most
.st:mov     dx, 0xC000
    in      al, dx
    test    al, 0x36                          ; done (0x10) or an error bit
    jnz     .dn
    dec     ecx
    jnz     .st
    jmp     .cf9
.dn:test    al, 0x24                          ; collision / device error: the SMC did not take it
    jnz     .cf9
    mov     ecx, 0x40000000                   ; taken: the SMC resets the box within ms; give it ~1 s
.sw:dec     ecx
    jnz     .sw
.cf9:
    mov     dx, 0xCF9
    mov     al, 0x0E
    out     dx, al
%ifdef HANGG
    jmp     halt_spin                         ; #675: no hlt (see the ordinary reboot tail)

halt_cell: dd 0                               ; #675: EP-writable (xbx poke halt_cell=u32:1): ends halt_spin, which then retries the SMC reset
halt_spin:
    pause
    cmp     dword [halt_cell], 0
    je      halt_spin
    mov     dword [halt_cell], 0
    jmp     smc_reset_polled
%else
.h: hlt
    jmp     .h
%endif

; JMP widget_scale_entry at HOOK_WIDGET (0x5D8D0), the call to
; widget_render_all in the frame: UI widgets get drawn in a 640x480
; logical viewport scaled to the HD screen.
install_widget_hook:
    push    eax
    push    edi
    mov     edi, HOOK_WIDGET
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    ; Write JMP to widget_scale_entry
    mov     byte [edi], 0xE9
    mov     eax, widget_scale_entry
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    ; NOP the remainder of the 13-byte stock instruction span
    mov     dword [edi + 5], 0x90909090
    mov     dword [edi + 9], 0x90909090
    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

; ============================================================================
; TEXT UV FIX
; ============================================================================
; Hooks the call to d3d_draw_textured_quad_immediate inside text_render_glyph.
; The call at 0x5E964 has the vertex array pointer on the stack.
; Vertex array layout (4 vertices, 20 bytes each):
;   +0x00: x position (float)
;   +0x04: y position (float)
;   +0x08: u coordinate (float)
;   +0x0C: v coordinate (float)
;   +0x10: color (DWORD)
; UV inset to stop bilenear bleeding:
;   Vertex 0 (TL): u += inset, v += inset
;   Vertex 1 (TR): u -= inset, v += inset
;   Vertex 2 (BR): u -= inset, v -= inset
;   Vertex 3 (BL): u += inset, v -= inset

install_text_uv_hook:
    push    eax
    push    edi
    mov     edi, TEXT_GLYPH_CALL
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    ; Patch the CALL instruction at 0x5E964
    ; Original: E8 57 AE 00 00 (call 0x697C0)
    ; New: E8 xx xx xx xx (call text_uv_inset_hook)
    mov     byte [edi], 0xE8
    mov     eax, text_uv_inset_hook
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax

    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

text_uv_inset_hook:
    HOOK_ENTER text_uv_inset_hook
    ; inset per axis, from the effective glyph magnification (UI scale
    ; x MSAA sample factor, res_compute -> g_uv_inset_u/v). Also active in
    ; 480P when MSAA is on (hw: glyph cell borders bled at 480/ANA/480W w/ MSAA).
    cmp     dword [g_uv_inset_on], 0
    jne     .inset
    mov     eax, d3d_draw_textured_quad
    HOOK_EXIT text_uv_inset_hook
    jmp     eax
.inset:
    ; [esp+0] = return address (to text_render_glyph), [esp+4] = vertex array
    ; vertex = {x, y, u, v, color} 20 bytes; order TL, TR, BR, BL
    pushad
    pushfd
    mov     esi, [esp + 0x28]
    fld     dword [g_uv_inset_u]
    fld     dword [esi + 0x08]      ; u0 += iu
    fadd    st0, st1
    fstp    dword [esi + 0x08]
    fld     dword [esi + 0x1C]      ; u1 -= iu
    fsub    st0, st1
    fstp    dword [esi + 0x1C]
    fld     dword [esi + 0x30]      ; u2 -= iu
    fsub    st0, st1
    fstp    dword [esi + 0x30]
    fld     dword [esi + 0x44]      ; u3 += iu
    fadd    st0, st1
    fstp    dword [esi + 0x44]
    fstp    st0
    fld     dword [g_uv_inset_v]
    fld     dword [esi + 0x0C]      ; v0 += iv
    fadd    st0, st1
    fstp    dword [esi + 0x0C]
    fld     dword [esi + 0x20]      ; v1 += iv
    fadd    st0, st1
    fstp    dword [esi + 0x20]
    fld     dword [esi + 0x34]      ; v2 -= iv
    fsub    st0, st1
    fstp    dword [esi + 0x34]
    fld     dword [esi + 0x48]      ; v3 -= iv
    fsub    st0, st1
    fstp    dword [esi + 0x48]
    fstp    st0
    popfd
    popad

    ; Now call the original d3d_draw_textured_quad_immediate
    mov     eax, d3d_draw_textured_quad
    HOOK_EXIT text_uv_inset_hook
    jmp     eax

; ============================================================================
; RENDER_QUAD_GENERIC HOOK
; Scales vertex coordinates for (postgame stats)
; ============================================================================

%define RENDER_QUAD_GENERIC     0x79420
%define RENDER_QUAD_CONTINUE    0x79426     ; After 6-byte displaced instruction
%define WIDGET_BOUNDS_RETADDR   0xD1EB9     ; Return address from widget_bounds_process

; JMP render_quad_hook at render_quad_generic (0x79420).
install_render_quad_hook:
    push    eax
    push    edi
    mov     edi, RENDER_QUAD_GENERIC
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    ; Patch render_quad_generic entry
    ; Original: 81 EC C0 00 00 00 (sub esp, 0xC0)
    ; New: E9 xx xx xx xx 90 (JMP render_quad_hook; NOP)
    mov     byte [edi], 0xE9
    mov     eax, render_quad_hook
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    mov     byte [edi + 5], 0x90    ; NOP for alignment

    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

; render_quad_generic entry: when called from widget_bounds_process in an
; HD mode, scale the quad's 640x480 bounds to the real screen; otherwise run
; the displaced "sub esp,0xC0" and continue at RENDER_QUAD_CONTINUE.
render_quad_hook:
    HOOK_ENTER render_quad_hook
    cmp     byte [g_hd], 0                ; stock pass-through in non-HD modes
    je      .no_transform
    ; Check if called from widget_bounds_process
    ; Return address is at [esp]
    push    eax
    mov     eax, [esp + 4]          ; Get return address (skip our pushed eax)
    cmp     eax, WIDGET_BOUNDS_RETADDR
    pop     eax
    jne     .no_transform

    ; Check if we're already in viewport-scaled context (screen_bounds = 640x480)
    ; If so, skip transform to avoid double-scaling
    push    eax
    mov     eax, [g_screen_bounds_1]        ; Get current bounds (x1<<16 | y1)
    cmp     eax, BOUNDS_640x480             ; 0x028001E0
    pop     eax
    je      .no_transform                   ; Skip if viewport scaling active

    ; Transform vertices for postgame stats scaling
    push    ebx
    push    ecx

    ; Get vertex array pointer from stack
    ; After push ebx, push ecx:
    ;   [esp+0x00] = ecx
    ;   [esp+0x04] = ebx
    ;   [esp+0x08] = return address
    ;   [esp+0x0C] = param2
    ;   [esp+0x10] = param1 (vertex ptr)
    mov     ebx, [esp + 0x10]
    test    ebx, ebx
    jz      .done_transform

    ; Transform vertex 0 (offset +0x00): x at +0, y at +4
    fld     dword [ebx + 0x00]      ; x0
    fmul    dword [scale_x]             ; x scale = UIw/640 (anamorphic != y)
    fadd    dword [x_offset]
    fstp    dword [ebx + 0x00]

    fld     dword [ebx + 0x04]      ; y0
    fmul    dword [scale_factor]
    fstp    dword [ebx + 0x04]

    ; Transform vertex 1 (offset +0x14): x at +0x14, y at +0x18
    fld     dword [ebx + 0x14]      ; x1
    fmul    dword [scale_x]             ; x scale = UIw/640 (anamorphic != y)
    fadd    dword [x_offset]
    fstp    dword [ebx + 0x14]

    fld     dword [ebx + 0x18]      ; y1
    fmul    dword [scale_factor]
    fstp    dword [ebx + 0x18]

    ; Transform vertex 2 (offset +0x28): x at +0x28, y at +0x2C
    fld     dword [ebx + 0x28]      ; x2
    fmul    dword [scale_x]             ; x scale = UIw/640 (anamorphic != y)
    fadd    dword [x_offset]
    fstp    dword [ebx + 0x28]

    fld     dword [ebx + 0x2C]      ; y2
    fmul    dword [scale_factor]
    fstp    dword [ebx + 0x2C]

    ; Transform vertex 3 (offset +0x3C): x at +0x3C, y at +0x40
    fld     dword [ebx + 0x3C]      ; x3
    fmul    dword [scale_x]             ; x scale = UIw/640 (anamorphic != y)
    fadd    dword [x_offset]
    fstp    dword [ebx + 0x3C]

    fld     dword [ebx + 0x40]      ; y3
    fmul    dword [scale_factor]
    fstp    dword [ebx + 0x40]

.done_transform:
    pop     ecx
    pop     ebx

.no_transform:
    ; Execute displaced instruction: sub esp, 0xC0
    sub     esp, 0xC0

    ; Jump back to continue render_quad_generic
    push    RENDER_QUAD_CONTINUE
    HOOK_EXIT render_quad_hook
    ret

; ============================================================================
; POSTGAME STATS WRAPPER HOOK
; Wraps ui_postgame_stats_render (0x106F20) to set up viewport context
; why does this need so much to fix ugh
; ============================================================================

%define UI_POSTGAME_STATS       0x106F20
%define UI_POSTGAME_CONTINUE    0x106F25    ; After 5-byte displaced instruction

; JMP postgame_stats_wrapper at ui_postgame_stats_render (0x106F20).
install_postgame_text_hook:
    push    eax
    push    edi
    mov     edi, UI_POSTGAME_STATS
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    ; Patch ui_postgame_stats_render entry
    ; Original: A1 10 91 2F 00 (mov eax, [0x2f9110])
    ; New: E9 xx xx xx xx (JMP postgame_stats_wrapper)
    mov     byte [edi], 0xE9
    mov     eax, postgame_stats_wrapper
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax

    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

; Post-game carnage report: draw inside the same scaled 640x480 viewport
; as the menu widgets (HD modes), stock path otherwise.
postgame_stats_wrapper:
    HOOK_ENTER postgame_stats_wrapper
    cmp     byte [g_hd], 0                ; stock pass-through in non-HD modes
    jne     .hd
    mov     eax, [0x2f9110]                 ; displaced instruction
    push    UI_POSTGAME_CONTINUE
    HOOK_EXIT postgame_stats_wrapper
    ret
.hd:
    ; Set up viewport context for postgame (same as widget scaling)
    pushfd
    pushad

    ; Save current bounds
    mov     eax, [g_screen_bounds_0]
    mov     [postgame_saved_bounds_0], eax
    mov     eax, [g_screen_bounds_1]
    mov     [postgame_saved_bounds_1], eax

    ; Set screen_bounds to 640x480
    mov     dword [g_screen_bounds_0], 0
    mov     dword [g_screen_bounds_1], BOUNDS_640x480

    ; Set viewport to scaled (160, 0, 960, 720)
    push    viewport_scaled
    mov     eax, D3D_SetViewport
    call    eax

    popad
    popfd

    ; Execute displaced instruction: mov eax, [0x2f9110]
    mov     eax, [0x2f9110]

    ; Push our cleanup address so when function RETs, it comes back to us
    push    .cleanup_after_return

    ; Jump to rest of function
    push    UI_POSTGAME_CONTINUE
    ret

.cleanup_after_return:
    ; Function has returned - restore context
    pushfd
    pushad

    ; Restore original bounds
    mov     eax, [postgame_saved_bounds_0]
    mov     [g_screen_bounds_0], eax
    mov     eax, [postgame_saved_bounds_1]
    mov     [g_screen_bounds_1], eax

    ; Restore viewport to full 1280x720
    push    viewport_full
    mov     eax, D3D_SetViewport
    call    eax

    popad
    popfd

    ; Return to original caller of ui_postgame_stats_render
    HOOK_EXIT postgame_stats_wrapper
    ret

; Hooked call of widget_render_all (all menu/HUD widgets). HD modes: save
; the screen bounds, set a 640x480 logical viewport centred/scaled on the
; real screen, render, restore. Non-HD: the displaced call unchanged.
widget_scale_entry:
    HOOK_ENTER widget_scale_entry
    cmp     byte [g_hd], 0                ; stock pass-through in non-HD modes
    jne     .hd
    mov     edx, [ebp + 0x14]               ; displaced code, no scaling
    add     edx, 0x2C
    push    edx
    push    edi
    call    widget_render_all
    ; (debug overlay moved to present_hook -> drawn over everything)
    HOOK_EXIT widget_scale_entry
    jmp     RETURN_WIDGET_HOOK
.hd:
    ; Save all state
    pushfd
    pushad

    ; Save original screen_bounds
    mov     eax, [g_screen_bounds_0]
    mov     [saved_bounds_0], eax
    mov     eax, [g_screen_bounds_1]
    mov     [saved_bounds_1], eax

    ; Set screen_bounds to (0,0)-(640,480) for widget coordinate space
    mov     dword [g_screen_bounds_0], 0
    mov     dword [g_screen_bounds_1], BOUNDS_640x480

    ; Set viewport to (160, 0, 960, 720) for 1.5x scale + pillarbox
    push    viewport_scaled
    mov     eax, D3D_SetViewport
    call    eax

    popad
    popfd

    ; Execute displaced code from hook site
    ; Original: MOV EDX, [EBP+0x14]; ADD EDX, 0x2C; PUSH EDX; PUSH EDI
    mov     edx, [ebp + 0x14]
    add     edx, 0x2C                       ; window rect (desc+0x2C = 0x2FEBBC copy)
    ; dynamic res draws widgets after the upscale -> the window rect
    ; must be the scaled (physical) one, else full-screen widgets (pause menu
    ; dim) cover only H x 1.5 rows (640x360 -> 540 of 720)
    cmp     dword [g_res_cur], 6        ; DYN_MODE
    jne     .wr
    cmp     dword [g_hy_active], 0
    je      .wr
    mov     edx, g_hy_scaled + 8
.wr:
    push    edx
    push    edi

    ; Call widget_render_all
    call    widget_render_all
    ; (debug overlay moved to present_hook -> drawn over everything)

    ; Restore state
    pushfd
    pushad

    ; Restore original screen_bounds
    mov     eax, [saved_bounds_0]
    mov     [g_screen_bounds_0], eax
    mov     eax, [saved_bounds_1]
    mov     [g_screen_bounds_1], eax

    ; Restore viewport to full 1280x720
    push    viewport_full
    mov     eax, D3D_SetViewport
    call    eax

    popad
    popfd

    ; Return to caller (skip the original code we displaced)
    HOOK_EXIT widget_scale_entry
    jmp     RETURN_WIDGET_HOOK

; ============================================================================

; V1 static edit at 0xC61F5/0xC6212 set 0x500/0x2D0 and the runtime routine
; that lived here restored 0x280/0x1E0 (stock). Net effect = stock bytes, so
; neither the table nor this routine touches them anymore.
; ============================================================================

; ============================================================================
; CINEMATIC TITLE HOOK (v65j)
; Intercepts text_render_string call for chapter titles
; Scales bounds from 480p to 720p coordinate space
; ============================================================================

install_cinematic_title_hook:
    push    eax
    push    edi
    mov     edi, CINEMATIC_TITLE_HOOK
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    ; Replace 7 bytes: MOV EAX,EBP (2) + CALL (5) with JMP + NOPs
    mov     byte [edi], 0xE9
    mov     eax, cinematic_title_hook
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    mov     byte [edi + 5], 0x90
    mov     byte [edi + 6], 0x90

    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

cinematic_title_hook:
    HOOK_ENTER cinematic_title_hook
    ; EBP points to bounds structure (4 shorts)
    ; Scale and pass to text_render_string
    cmp     byte [g_hd], 0                ; stock pass-through in non-HD modes
    je      .use_original
    test    ebp, ebp
    jz      .use_original

    ; Copy and scale bounds
    push    ebx
    push    ecx
    push    edx

    ; Copy 8 bytes from [EBP]
    mov     eax, [ebp]
    mov     [scaled_title_bounds], eax
    mov     eax, [ebp + 4]
    mov     [scaled_title_bounds + 4], eax

    ; Scale short[0] (y0): y * 1.5
    movsx   eax, word [scaled_title_bounds]
    imul    eax, [g_res_H]                  ; * H/480 (+xoff for x)
    cdq
    mov     ecx, 480
    idiv    ecx
    mov     [scaled_title_bounds], ax

    ; Scale short[1] (x0): x * 1.5 + 160
    movsx   eax, word [scaled_title_bounds + 2]
    imul    eax, [g_res_UIw]                ; x * UIw/640 + xoff
    cdq
    mov     ecx, 640
    idiv    ecx
    add     eax, [g_res_xoff]
    mov     [scaled_title_bounds + 2], ax

    ; Scale short[2] (y1): y * 1.5
    movsx   eax, word [scaled_title_bounds + 4]
    imul    eax, [g_res_H]                  ; * H/480 (+xoff for x)
    cdq
    mov     ecx, 480
    idiv    ecx
    mov     [scaled_title_bounds + 4], ax

    ; Scale short[3] (x1): x * 1.5 + 160
    movsx   eax, word [scaled_title_bounds + 6]
    imul    eax, [g_res_UIw]                ; x * UIw/640 + xoff
    cdq
    mov     ecx, 640
    idiv    ecx
    add     eax, [g_res_xoff]
    mov     [scaled_title_bounds + 6], ax

    pop     edx
    pop     ecx
    pop     ebx

    mov     eax, scaled_title_bounds
    jmp     .call_render

.use_original:
    mov     eax, ebp

.call_render:
    call    TEXT_RENDER_STRING
    push    CINEMATIC_TITLE_AFTER
    HOOK_EXIT cinematic_title_hook
    ret

; ============================================================================
; SPLIT SCREEN DIVIDER PATCH (v66b)
; not worth screwing with anymore just delete these....
; ============================================================================

; (divider JLE->JMP now lives in res_site_table, HD modes only)

; ============================================================================
; ELEMENT RENDER HOOK (v87)
; Apply 640x480 bounds + pillarbox viewport for sniper scope overlay.
; Sniper scope overlay has 3 elements: range text, left ticks, right ticks.
; Check [EBX + 0x60] == 3 to identify sniper scope overlay.
; At hook point 0xDBE9F (inside DB5D0):
;   EBX = overlay tag data pointer
;   [EBX + 0x60] = element count for this overlay
;   ESI = current element index
; thank god for Cluade to spit out test versions this index system is a cluster
; ============================================================================

install_element_hook:
    push    eax
    push    edi
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    ; Replace CALL 0xE1830 at 0xDBE9F with CALL element_wrapper
    mov     edi, ELEMENT_RENDER_CALL
    mov     byte [edi], 0xE8
    mov     eax, element_wrapper
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax

    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

; HUD element render hook: the sniper scope overlay (3 elements, except
; element 0 = ammo flash) is drawn with the bounds fix so it covers the HD
; screen; everything else goes to the original function.
element_wrapper:
    HOOK_ENTER element_wrapper
    cmp     byte [g_hd], 0                ; stock pass-through in non-HD modes
    je      .call_original
    ; Check if this is the sniper scope overlay (element count = 3)
    cmp     dword [ebx + 0x60], 3
    jne     .call_original
    ; v260: exclude element 0 (ammo flash) from viewport fix
    cmp     esi, 0
    je      .call_original

    ; === Sniper scope overlay - apply bounds fix ===

    ; Pop our return address
    pop     eax
    mov     [element_return_addr], eax

    ; Save current bounds
    mov     eax, [g_screen_bounds_0]
    mov     [element_saved_bounds_0], eax
    mov     eax, [g_screen_bounds_1]
    mov     [element_saved_bounds_1], eax

    ; Set 640x480 bounds
    mov     dword [g_screen_bounds_0], 0
    mov     dword [g_screen_bounds_1], BOUNDS_640x480

    ; Set pillarbox viewport (160, 0, 960, 720)
    push    viewport_sniper
    mov     eax, D3D_SetViewport
    call    eax

    ; Call original render - params at [ESP+0]
    mov     eax, HUD_ELEMENT_RENDER
    call    eax

    ; Save return value
    mov     [element_return_value], eax

    ; Restore bounds
    mov     eax, [element_saved_bounds_0]
    mov     [g_screen_bounds_0], eax
    mov     eax, [element_saved_bounds_1]
    mov     [g_screen_bounds_1], eax

    ; Restore viewport (the HUD pass may be running in a squeezed viewport)
    push    dword [hud_vp_restore]
    mov     eax, D3D_SetViewport
    call    eax

    ; Return
    mov     eax, [element_return_value]
    HOOK_EXIT element_wrapper
    jmp     [element_return_addr]

.call_original:
    ; Not sniper scope - tail call to original render
    mov     eax, HUD_ELEMENT_RENDER
    HOOK_EXIT element_wrapper
    jmp     eax

; ============================================================================
; METER/NUMBER RENDER HOOK (v105)
; dont even know how to comment this but FML and used a ruler to measure pixels
; ============================================================================

install_meter_hook:
    push    eax
    push    edi
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    ; Patch CALL E1A60 at 0xDC011 -> CALL meter_wrapper
    mov     edi, METER_RENDER_CALL_1
    mov     byte [edi], 0xE8
    mov     eax, meter_wrapper
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax

    ; Patch CALL E1A60 at 0xDC0F0 -> CALL meter_wrapper
    mov     edi, METER_RENDER_CALL_2
    mov     byte [edi], 0xE8
    mov     eax, meter_wrapper
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax

    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

; HUD meter/number render hook: same scope-overlay bounds fix as
; element_wrapper, for the meter elements (zoom level numbers).
meter_wrapper:
    HOOK_ENTER meter_wrapper
    cmp     byte [g_hd], 0                ; stock pass-through in non-HD modes
    je      .meter_original
    ; Check if this is the sniper scope overlay (element count = 3)
    cmp     dword [ebx + 0x60], 3
    jne     .meter_original

    ; === Sniper scope overlay - apply bounds fix ===

    ; Pop our return address
    pop     eax
    mov     [meter_return_addr], eax

    ; Save current bounds
    mov     eax, [g_screen_bounds_0]
    mov     [meter_saved_bounds_0], eax
    mov     eax, [g_screen_bounds_1]
    mov     [meter_saved_bounds_1], eax

    ; Set 640x480 bounds
    mov     dword [g_screen_bounds_0], 0
    mov     dword [g_screen_bounds_1], BOUNDS_640x480

    ; Set sniper numbers viewport (2px lower than ticks)
    push    viewport_sniper_numbers
    mov     eax, D3D_SetViewport
    call    eax

    ; Call original hud_bitmap_element_render
    mov     eax, HUD_BITMAP_RENDER
    call    eax

    ; Save return value
    mov     [meter_return_value], eax

    ; Restore bounds
    mov     eax, [meter_saved_bounds_0]
    mov     [g_screen_bounds_0], eax
    mov     eax, [meter_saved_bounds_1]
    mov     [g_screen_bounds_1], eax

    ; Restore viewport (the HUD pass may be running in a squeezed viewport)
    push    dword [hud_vp_restore]
    mov     eax, D3D_SetViewport
    call    eax

    ; Return
    mov     eax, [meter_return_value]
    HOOK_EXIT meter_wrapper
    jmp     [meter_return_addr]

.meter_original:
    ; Not sniper scope - tail call to original render
    mov     eax, HUD_BITMAP_RENDER
    HOOK_EXIT meter_wrapper
    jmp     eax


; ============================================================================
; ANAMORPHIC HUD
; In 480P ANA the frame is 640x480 but displayed 16:9, so everything drawn in
; screen space is stretched 4:3 -> 16:9 by the TV. hud_draw (0xE3330, called
; once per player window from interface_draw 0xD6B00 @0xD6E33: unit/weapon
; HUD, motion sensor, crosshair, HUD messages) is run with the 4:3 viewport
; (xoff=80, w=480): the 2D rasterizer maps the 640x480 screen bounds into it,
; squeezing the HUD by 0.75 -> correct aspect on the TV, centred like a 4:3
; HUD. Single-window only (split-screen windows keep their own viewports).
; The sniper element/meter wrappers restore [hud_vp_restore] afterwards.
; ============================================================================
%define HUD_DRAW            0x0E3330
%define HUD_DRAW_CALL       0x0D6E33

hud_draw_hook:
    HOOK_ENTER hud_draw_hook
    ; 480P WIDE -> upscale 3D, HUD/UI at 720p.  480P ANA -> HUD/UI in
    ; a 16:9 854x480 layout squeezed by the viewport
    call    hybrid_begin
    HOOK_EXIT hud_draw_hook
    jmp     HUD_DRAW

ALIGN 4
hud_vp_restore: dd viewport_full

; ============================================================================
; SPLIT-SCREEN SNIPER SCOPE TEXT KILL
; this is actually a bug from the default game.... just renders outside screen normally
; ============================================================================

%define SCOPE_TEXT_JZ           0xDD597     ; 6-byte JZ 0xDD696
%define SCOPE_TEXT_CONTINUE     0xDD59D     ; fall-through (render text)
%define SCOPE_TEXT_SKIP         0xDD696     ; original JZ target (skip text only)
%define SCOPE_ALL_SKIP          0xDD747     ; skip text + indicator numbers
%define PLAYER_COUNT_PTR        0x2FAD20

; Replace the JZ at SCOPE_TEXT_JZ (0xDD597) with JMP scope_text_gate:
; split-screen drops the sniper scope text (it overlaps the other view).
install_scope_text_suppress:
    push    eax
    push    edi
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    ; Replace 6-byte JZ at 0xDD597 with 5-byte JMP + NOP
    mov     edi, SCOPE_TEXT_JZ
    mov     byte [edi], 0xE9                ; JMP rel32
    mov     eax, scope_text_gate
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    mov     byte [edi + 5], 0x90            ; NOP (pad 6th byte)

    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

scope_text_gate:
    HOOK_ENTER scope_text_gate
    ; Replaces: TEST AL,AL / JZ 0xDD696
    ; AL = return from network_is_local_game
    test    al, al
    jz      .not_local_game
    cmp     byte [g_hd], 0                ; stock pass-through in non-HD modes
    je      .stock_continue

    ; Local game - check split-screen
    push    eax
    mov     eax, [PLAYER_COUNT_PTR]
    cmp     word [eax + 0x24], 2
    pop     eax
    jge     .split_screen

    ; Single-player local game: render text + indicators normally
    HOOK_EXIT scope_text_gate
    jmp     SCOPE_TEXT_CONTINUE

.stock_continue:
    HOOK_EXIT scope_text_gate
    jmp     SCOPE_TEXT_CONTINUE

.not_local_game:
    ; Not local game: skip text block (original behavior)
    HOOK_EXIT scope_text_gate
    jmp     SCOPE_TEXT_SKIP

.split_screen:
    ; Split-screen: skip text AND indicator numbers
    HOOK_EXIT scope_text_gate
    jmp     SCOPE_ALL_SKIP


; ============================================================================
; LOADING SCREEN HOOKS (v144)
; ============================================================================
; Patch 1: Fix front buffer texture descriptor at 0xD4F90
;          Descriptor: 0x4F2CF4FF = 1280x720, pitch=5120
; Patch 2: Redirect CALL at 0x5D30B -> loading_screen_wrapper
;          Wrapper sets g_screen_bounds=640x480 + pillarbox viewport
; Patch 3: Hook sweep UV helper at 0xD3EE0
;          Scale UVs to sample from pillarbox area of full backbuffer
; ============================================================================

install_loading_hook:
    push    eax
    push    edi
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax

    ; Patch 1: texture descriptor at 0xD4F90 -> 0x4F2CF4FF (1280x720)
    ; V2: now applied by apply_static_patches (static_patch_table)

    ; Patch 2: Redirect CALL at 0x5D30B -> loading_screen_wrapper
    mov     edi, LOADING_WRAPPER_SITE
    mov     byte [edi], 0xE8
    mov     eax, loading_screen_wrapper
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax

    ; Patch 3: Hook sweep UV helper at 0xD3EE0
    ; Original first instruction: D9 05 5C B9 21 00 (FLD [0x21B95C]) = 6 bytes
    ; Replace with: E9 xx xx xx xx 90 (JMP sweep_uv_hook + NOP)
    mov     edi, SWEEP_UV_HELPER
    mov     byte [edi], 0xE9
    mov     eax, sweep_uv_hook
    sub     eax, edi
    sub     eax, 5
    mov     [edi + 1], eax
    mov     byte [edi + 5], 0x90    ; NOP pad

    pop     eax
    mov     cr0, eax
    popfd
    pop     edi
    pop     eax
    ret

; ---------------------------------------------------------------------------
; loading_screen_wrapper
; Wraps update_loading_screen. Sets g_screen_bounds to 640x480 and viewport
; to pillarbox (160,0,960,720), calls original, restores everything.
; ---------------------------------------------------------------------------

loading_screen_wrapper:
    HOOK_ENTER loading_screen_wrapper
    call    loading_override_tick           ; loading screen always 720P-style
    cmp     byte [g_hd], 0                ; stock pass-through in non-HD modes
    jne     .hd
    HOOK_EXIT loading_screen_wrapper
    jmp     update_loading_screen           ; tail call, stack untouched
.hd:
    ; Pop our return address (we'll jump back manually)
    pop     eax
    mov     [loading_wrapper_ret], eax

    ; Save current bounds
    mov     eax, [g_screen_bounds_0]
    mov     [loading_saved_bounds_0], eax
    mov     eax, [g_screen_bounds_1]
    mov     [loading_saved_bounds_1], eax

    ; Set 640x480 bounds
    mov     dword [g_screen_bounds_0], 0
    mov     dword [g_screen_bounds_1], BOUNDS_640x480

    ; Set pillarbox viewport (160, 0, 960, 720)
    push    viewport_loading
    mov     eax, D3D_SetViewport
    call    eax

    ; Call original update_loading_screen
    ; The float param is still on the stack (caller pushed it before calling us)
    call    update_loading_screen

    ; Restore bounds
    mov     eax, [loading_saved_bounds_0]
    mov     [g_screen_bounds_0], eax
    mov     eax, [loading_saved_bounds_1]
    mov     [g_screen_bounds_1], eax

    ; Restore full viewport
    push    viewport_full
    mov     eax, D3D_SetViewport
    call    eax

    ; Return to original caller
    HOOK_EXIT loading_screen_wrapper
    jmp     [loading_wrapper_ret]

; ---------------------------------------------------------------------------
; sweep_uv_hook
; Entry point for hooked UV helper (0xD3EE0). All 4 callers are in sweep_draw
; (0xD431D-0xD43F8). Routes to scaled version for sweep else original otherwise.
; ---------------------------------------------------------------------------

sweep_uv_hook:
    HOOK_ENTER sweep_uv_hook
    cmp     byte [g_hd], 0                ; stock pass-through in non-HD modes
    je      .use_original_nopush
    ; Check return address - all sweep_draw calls are in 0xD4320..0xD43FF
    push    eax
    mov     eax, [esp + 4]          ; return address (past pushed eax)
    cmp     eax, 0xD4320
    jb      .use_original
    cmp     eax, 0xD4400
    jae     .use_original
    pop     eax
    HOOK_EXIT sweep_uv_hook
    jmp     sweep_uv_scaled         ; full replacement with UV scaling

.use_original:
    pop     eax
.use_original_nopush:
    ; Execute displaced instruction: FLD dword [0x21B95C]
    fld     dword [0x21B95C]
    ; Continue original function
    HOOK_EXIT sweep_uv_hook
    jmp     SWEEP_UV_CONTINUE

; ---------------------------------------------------------------------------
; sweep_uv_scaled
; Replacement for sweep_uv_helper with UV scaling for the buffer persist/ping pong godray
; Same interface: stdcall, params x_pixel(float) and y_pixel(float), RET 8.
; Original UV pattern (4 texture stages for multi-sample sweep):
;   texcoord0 (reg 9):  u = x - offset,  v = offset + y
;   texcoord1 (reg A):  u = x - offset,  v = y - offset
;   texcoord2 (reg B):  u = offset + x,  v = y - offset
;   texcoord3 (reg C):  u = offset + x,  v = offset + y
; Scaling: u' = u * 1.5 + 160,  v' = v * 1.5
; This maps 640x480-space UVs to 1280x720 backbuffer pillarbox coordinates.
; ---------------------------------------------------------------------------

sweep_uv_scaled:
    HOOK_ENTER sweep_uv_scaled
    ; Stack: [ESP] = return addr, [ESP+4] = x_pixel, [ESP+8] = y_pixel

    ; === texcoord0 (reg 9): u=(x-offset)*1.5+160, v=(offset+y)*1.5 ===
    fld     dword [0x21B95C]        ; offset
    fadd    dword [esp + 8]         ; offset + y
    fmul    dword [loading_scale]   ; * 1.5
    sub     esp, 8
    fstp    dword [esp + 4]         ; v = (offset+y)*1.5
    fld     dword [esp + 12]        ; x (ESP+4+8=12 after sub esp 8)
    fsub    dword [0x21B95C]        ; x - offset
    fmul    dword [loading_scale]   ; * 1.5
    fadd    dword [loading_x_off]   ; + 160
    fstp    dword [esp]             ; u = (x-offset)*1.5+160
    push    9
    mov     eax, SetVertexData2f
    call    eax                     ; stdcall cleans 12, ESP restored

    ; === texcoord1 (reg A): u=(x-offset)*1.5+160, v=(y-offset)*1.5 ===
    fld     dword [esp + 8]         ; y
    fsub    dword [0x21B95C]        ; y - offset
    fmul    dword [loading_scale]   ; * 1.5
    sub     esp, 8
    fstp    dword [esp + 4]         ; v = (y-offset)*1.5
    fld     dword [esp + 12]        ; x
    fsub    dword [0x21B95C]        ; x - offset
    fmul    dword [loading_scale]   ; * 1.5
    fadd    dword [loading_x_off]   ; + 160
    fstp    dword [esp]             ; u = (x-offset)*1.5+160
    push    0xA
    mov     eax, SetVertexData2f
    call    eax

    ; === texcoord2 (reg B): u=(offset+x)*1.5+160, v=(y-offset)*1.5 ===
    fld     dword [esp + 8]         ; y
    fsub    dword [0x21B95C]        ; y - offset
    fmul    dword [loading_scale]   ; * 1.5
    sub     esp, 8
    fstp    dword [esp + 4]         ; v = (y-offset)*1.5
    fld     dword [0x21B95C]        ; offset
    fadd    dword [esp + 12]        ; offset + x
    fmul    dword [loading_scale]   ; * 1.5
    fadd    dword [loading_x_off]   ; + 160
    fstp    dword [esp]             ; u = (offset+x)*1.5+160
    push    0xB
    mov     eax, SetVertexData2f
    call    eax

    ; === texcoord3 (reg C): u=(offset+x)*1.5+160, v=(offset+y)*1.5 ===
    fld     dword [0x21B95C]        ; offset
    fadd    dword [esp + 8]         ; offset + y
    fmul    dword [loading_scale]   ; * 1.5
    sub     esp, 8
    fstp    dword [esp + 4]         ; v = (offset+y)*1.5
    fld     dword [0x21B95C]        ; offset
    fadd    dword [esp + 12]        ; offset + x
    fmul    dword [loading_scale]   ; * 1.5
    fadd    dword [loading_x_off]   ; + 160
    fstp    dword [esp]             ; u = (offset+x)*1.5+160
    push    0xC
    mov     eax, SetVertexData2f
    call    eax

    HOOK_EXIT sweep_uv_scaled
    ret     8                       ; clean 2 float params (x, y)


; ============================================================================
