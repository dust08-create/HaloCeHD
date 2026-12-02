; PART 4  DEBUG TOOLS
; Screenshots, settings .ini, DEBUG STATS / PERF STATS overlays.
; ############################################################################

; ============================================================================
; DEBUG TOOLS : screenshots (BACK button), settings .ini, stats overlay
; ============================================================================
; Files go to the title's launch directory (D:):
;   D:\screenshots\shotNNNN.bmp   32-bit top-down BMP of the FRONT buffer
;                                 (the image actually sent to the TV, after the
;                                 480P WIDE upscale / AA resolve). folder
;                                 scan, limits, oldest-delete, free space, .tmp +
;                                 rename, checked writes: src/shotfs.c
;   D:\halo_hd.ini                mod menu settings, read at boot, written on
;                                 menu Accept (key=index, see mod_options)
; Kernel I/O by ordinal: NtCreateFile 190, NtWriteFile 236, NtReadFile 219,
; NtClose 187. OBJECT_ATTRIBUTES on Xbox = {Root, POBJECT_STRING, Attributes}.
; Stats overlay (menu: DEBUG STATS): FPS uses GetTickCount milliseconds because
; RDTSC frequency varies on upgraded CPUs (a 1.4 GHz CPU can halve the reading).
; Free physical memory uses MmQueryStatistics, kernel ordinal 181), resolution / MSAA / pool.
; Drawn with Halo's own text path after widget_render_all:
;   draw_string_set_draw_mode 0x4F450 (ECX font tag, EAX &argb; style,just,flags)
;   text_render_string        0x5EAA0 (EAX &bounds{y0,x0,y1,x1}, EBX clip;
;                                      p1=0, p2=0, p3=wchar*) ret 0xC
;   font = tag_loaded(EDI='font', "ui\small_ui") 0x35210 (cached per map)
; Gamepad: Halo state 0x276A5C + i*0x28, digital held-ticks at +0x18 in
; wButtons bit order (BACK = bit 5 -> +0x1D); ticks==1 = pressed this frame.
; ============================================================================

%define HALO_SET_DRAW_MODE  0x04F450
%define D3D_GETBACKBUFFER   0x181520
%define D3D_LOCKRECT        0x1859B0
%define HALO_TEXT_RENDER    0x05EAA0
%define HALO_TAG_LOADED     0x035210
%define HALO_GAMEPADS       0x276A5C
%define GAMEPAD_STRIDE      0x28
%define GAMEPAD_BACK_TICKS  0x1D
%define HALO_GETTICKCOUNT   0x013030      ; XAPI GetTickCount = [KeTickCount] (ms, PIT based)
%define KIMP_EXALLOCATEPOOL 0x1D66A0      ; kernel import slot, ordinal 14
%define SHOT_BUF_SIZE       0x10000
%define INPUT_UPDATE        0x0E3750      ; input_update (pads -> 0x276A5C)
%define INPUT_UPDATE_CALL   0x0BD746      ; main loop CALL
%define KIMP_MMFREECONTIG_K 0x1D66DC      ; kernel MmFreeContiguousMemory import slot
%define STATUS_NAME_COLLISION 0xC0000035
%define SHOT_OCC_ROOM       0x20000         ; bytes reserved for the occ dump in a shot's free-space check (dump ~80 KB)

ALIGN 4
ptr_NtClose:        dd 0
ptr_NtCreateFile:   dd 0
ptr_NtReadFile:     dd 0
ptr_NtWriteFile:    dd 0

; ---------------------------------------------------------------------------
; file helpers
; ---------------------------------------------------------------------------
; f_open: ESI = ascii path, EAX = access, ECX = disposition, EDX = options,
;         EBX = file attributes -> EAX = handle (0 on failure), [f_status]
f_open:
    pushad
    inc     dword [OCC_fx_busy]           ; a mod file call is in flight (the crash filter must not start file I/O then)
    mov     [f_tmp_access], eax
    mov     [f_tmp_disp], ecx
    mov     [f_tmp_opts], edx
    mov     [f_tmp_attr], ebx
    ; OBJECT_STRING
    xor     ecx, ecx
.len:
    cmp     byte [esi + ecx], 0
    je      .lend
    inc     ecx
    jmp     .len
.lend:
    mov     [f_ostr + 0], cx
    inc     ecx
    mov     [f_ostr + 2], cx
    mov     [f_ostr + 4], esi
    mov     dword [f_oattr + 0], 0
    mov     dword [f_oattr + 4], f_ostr
    mov     dword [f_oattr + 8], 0x40     ; OBJ_CASE_INSENSITIVE
    mov     dword [f_handle], 0
    push    dword [f_tmp_opts]
    push    dword [f_tmp_disp]
    push    3                             ; share read|write
    push    dword [f_tmp_attr]
    push    0                             ; allocation size
    push    f_iosb
    push    f_oattr
    push    dword [f_tmp_access]
    push    f_handle
    call    [ptr_NtCreateFile]
    mov     [f_status], eax
    test    eax, eax
    jns     .ok
    mov     dword [f_handle], 0
.ok:dec     dword [OCC_fx_busy]
    popad
    mov     eax, [f_handle]
    ret

; f_write: EAX = handle, ESI = buffer, ECX = length
f_write:
    pushad
    inc     dword [OCC_fx_busy]
    mov     dword [f_iosb + 4], 0
    push    0                             ; byte offset (sync: current)
    push    ecx
    push    esi
    push    f_iosb
    push    0
    push    0
    push    0
    push    eax
    call    [ptr_NtWriteFile]
    test    eax, eax
    js      .bad                          ; an error status or a short count sets the sticky g_fw_err
    mov     eax, [f_iosb + 4]
    cmp     eax, [esp + 24]               ; the length asked (pushad's ECX)
    je      .ok
.bad:
    mov     dword [g_fw_err], 1
.ok:dec     dword [OCC_fx_busy]
    popad
    ret

; f_read: EAX = handle, ESI = buffer, ECX = max -> EAX = bytes read
f_read:
    pushad
    inc     dword [OCC_fx_busy]
    mov     dword [f_iosb + 4], 0
    push    0
    push    ecx
    push    esi
    push    f_iosb
    push    0
    push    0
    push    0
    push    eax
    call    [ptr_NtReadFile]
    test    eax, eax
    jns     .ok
    mov     dword [f_iosb + 4], 0
.ok:dec     dword [OCC_fx_busy]
    popad
    mov     eax, [f_iosb + 4]
    ret

f_close:                                  ; EAX = handle
    pushad
    inc     dword [OCC_fx_busy]
    test    eax, eax
    jz      .x
    push    eax
    call    [ptr_NtClose]
.x: dec     dword [OCC_fx_busy]
    popad
    ret

ALIGN 4
g_fw_err:      dd 0                       ; a f_write failed (cleared by the writer that checks it)
    FR_GUARD_BEGIN f_ostr
f_ostr:        dw 0, 0
               dd 0
    FR_GUARD_END f_ostr
    FR_GUARD_BEGIN f_oattr
f_oattr:       dd 0, 0, 0
    FR_GUARD_END f_oattr
    FR_GUARD_BEGIN f_iosb
f_iosb:        dd 0, 0
    FR_GUARD_END f_iosb
f_handle:      dd 0
f_status:      dd 0
f_tmp_access:  dd 0
f_tmp_disp:    dd 0
f_tmp_opts:    dd 0
f_tmp_attr:    dd 0

%define GENERIC_READ_SYNC   0x80100000
%define GENERIC_WRITE_SYNC  0x40100000
%define FILE_OPEN           1
%define FILE_CREATE         2
%define FILE_OPEN_IF        3
%define FILE_OVERWRITE_IF   5
%define OPT_FILE            0x60          ; sync non-alert | non-directory
%define OPT_DIR             0x21          ; directory | sync non-alert

; ---------------------------------------------------------------------------
; GPU idle (same as res_switch)
; ---------------------------------------------------------------------------
gpu_idle:
    pushad
    mov     ecx, D3D_DEV
    call    D3D_KICKOFF
%ifdef PLAYTEST
    mov     dword [g_pt_idle_to], 0       ; in the crash path (crash screenshot) give up after 0.5 s
    rdtsc
    mov     [g_pt_idle_t0], eax
%endif
.w: mov     eax, [D3D_DEV]
    mov     ecx, [D3D_DEV + 0x2304]
    xor     eax, [ecx + 0x44]
    test    eax, 0x0FFFFFFF
    jz      .x
%ifdef PLAYTEST
    cmp     dword [g_in_crash], 0
    je      .wait
    rdtsc
    sub     eax, [g_pt_idle_t0]
    imul    edx, [g_tsc_per_us], 500000
    cmp     eax, edx
    jb      .wait
    mov     dword [g_pt_idle_to], 1
    jmp     .x
.wait:
%endif
    call    D3D_WAITSTEP
    jmp     .w
.x: popad
    ret

; ---------------------------------------------------------------------------
; per-frame tick (present_hook, after Present)
; ---------------------------------------------------------------------------
dbg_present_tick:
    pushad
%ifdef HANGG
    call    OCC_hg_tick                   ; watchdog heartbeat, boot-guard healthy mark (integer C)
%endif
    call    gov_tick                      ; frame-rate governor / CPU budget
    call    occ_pub                       ;
    call    popts_hotkey                  ; menu ADAPTIVE QUALITY / OCCLUSION apply + BACK combos (no BACK+UP)
    DEV_BEGIN dev_present
%ifdef PLAYTEST
    call    pt_tick                       ; bug snapshot in progress (core.bin copy)
%endif
%ifdef TELEM
    call    telem_file_tick               ; telemetry ring -> D:\telemNNNN.bin when asked
%endif
    ; screenshot combo (menu: SCREENSHOT KEYS) on any controller
    cmp     dword [g_cap_state], 0        ; not while recording a new combo (nor during the 2 s failure line, state 4)
    jne     .nopad
    call    shot_combo_mask               ; EAX = required mask
    test    eax, eax
    jz      .nopad
    mov     ebx, eax
    xor     ecx, ecx
.pad:
    cmp     ecx, 4
    jae     .nopad
    call    pad_held_mask                 ; ECX pad -> EAX held, EDX fresh (ticks==1)
    mov     edi, eax
    and     edi, ebx
    cmp     edi, ebx
    jne     .nextpad                      ; not all combo buttons held
    test    edx, ebx
    jnz     .shot                         ; ... and one of them pressed this frame
.nextpad:
    inc     ecx
    jmp     .pad
.shot:
    cmp     dword [g_dyn_test], 0         ; A/B pair across levels
    je      .plain
    cmp     dword [g_res_cur], 6          ; DYN_MODE
    jne     .plain
    cmp     dword [g_dyn_tcount], 0       ; previous pair still pending
    jne     .nopad
    call    dyn_test_shot
    jmp     .nopad
.plain:
%ifdef PLAYTEST
    call    pt_snapshot                   ; the screenshot action is the bug snapshot
%else
    call    take_screenshot
%endif
.nopad:
    cmp     dword [g_ini_dirty], 0
    je      .noini
    mov     dword [g_ini_dirty], 0
    call    ini_save
.noini:
    mov     al, [set_stats]               ; overlay refresh (either overlay)
    or      al, [set_pstats]
    jz      .x
    call    stats_tick
.x: DEV_END dev_present
    popad
    ret

; ---------------------------------------------------------------------------
; screenshot
; ---------------------------------------------------------------------------
; ---------------------------------------------------------------------------
; button masks . Halo pad state (0x276A5C + i*0x28, written by
; input_update 0xE3750): +0x10..0x17 held-ticks of the analog buttons
; A B X Y BLACK WHITE LT RT, +0x18..0x1F held-ticks of the digital ones
; UP DOWN LEFT RIGHT START BACK L3 R3. Mask bit i = analog i, bit 8+j = digital j.
; ---------------------------------------------------------------------------
%define BTN_BLACK   0x0010
%define BTN_WHITE   0x0020
%define BTN_BACK    0x2000
%define BTN_L3      0x4000
%define BTN_R3      0x8000

; ECX = pad -> EAX = held mask, EDX = mask of buttons pressed this frame
pad_held_mask:
    push    ebx
    push    esi
    push    edi
    imul    esi, ecx, GAMEPAD_STRIDE
    add     esi, HALO_GAMEPADS + 0x10
    xor     eax, eax
    xor     edx, edx
    xor     ebx, ebx
.b: movzx   edi, byte [esi + ebx]
    test    edi, edi
    jz      .n
    bts     eax, ebx
    cmp     edi, 1
    jne     .n
    bts     edx, ebx
.n: inc     ebx
    cmp     ebx, 16
    jb      .b
    pop     edi
    pop     esi
    pop     ebx
    ret

; -> EAX = mask for the configured screenshot keys
shot_combo_mask:
    movzx   eax, byte [set_shot]
    cmp     eax, 3
    jae     .custom
    mov     eax, [shot_presets + eax*4]
    ret
.custom:
    movzx   eax, word [g_shot_custom]
    test    eax, eax
    jnz     .r
    mov     eax, BTN_BACK | BTN_BLACK     ; nothing recorded yet
.r: ret

; called from mod_opts_save: switching to CUSTOM starts the capture
shot_opt_saved:
    push    eax
    movzx   eax, byte [set_shot]
    cmp     al, [g_shot_prev]
    mov     [g_shot_prev], al
    je      .x
    cmp     eax, 3
    jne     .x
    mov     dword [g_cap_state], 1        ; wait for all buttons released
    mov     dword [g_cap_mask], 0
    mov     dword [g_cap_frames], 0
    mov     dword [g_cap_timeout], 600    ; ~20 s
.x: pop     eax
    ret

; input hook (CALL input_update @0xBD746): while capturing, read the pads for
; the capture and then clear Halo's pad state so the game ignores them.
input_update_hook:
    HOOK_ENTER input_update_hook
    call    INPUT_UPDATE
    cmp     dword [g_cap_state], 0
    je      .r
    cmp     dword [g_cap_state], 4        ; the screenshot-failure line: counts down, input untouched
    jne     .cap
    dec     dword [g_cap_timeout]
    jnz     .r
    mov     dword [g_cap_state], 0
    HOOK_EXIT input_update_hook
    ret
.cap:
    pushad
    xor     ebx, ebx                      ; held mask over all pads
    xor     ecx, ecx
.p: call    pad_held_mask
    or      ebx, eax
    inc     ecx
    cmp     ecx, 4
    jb      .p
    dec     dword [g_cap_timeout]
    jz      .cancel
    cmp     dword [g_cap_state], 1
    jne     .rec
    test    ebx, ebx                      ; state 1: wait until nothing is held
    jnz     .clear
    mov     dword [g_cap_state], 2
    jmp     .clear
.rec:
    cmp     dword [g_cap_state], 2
    jne     .shown
    test    ebx, ebx
    jz      .released
    or      [g_cap_mask], ebx             ; state 2: union of everything held
    inc     dword [g_cap_frames]
    jmp     .clear
.released:
    cmp     dword [g_cap_frames], 6       ; ignore taps shorter than ~0.2 s
    jb      .clear
    mov     eax, [g_cap_mask]
    mov     [g_shot_custom], ax
    mov     dword [g_ini_dirty], 1
    mov     dword [g_cap_state], 3        ; show the result for a moment
    mov     dword [g_cap_timeout], 90
    call    cap_build_text
    jmp     .clear
.shown:
    jmp     .clear                        ; state 3 ends via timeout
.cancel:
    mov     dword [g_cap_state], 0
.clear:
    mov     edi, HALO_GAMEPADS
    mov     ecx, 0x28                     ; 4 pads x 0x28 bytes
    xor     eax, eax
    rep     stosd
    popad
.r:
    HOOK_EXIT input_update_hook
    ret

; g_cap_text = "SCREENSHOT KEYS: A+BACK..." (utf16) from g_shot_custom
cap_build_text:
    pushad
    mov     edi, g_cap_text_done
    mov     esi, s_cap_done
    call    put_str_w
    movzx   ebx, word [g_shot_custom]
    xor     ecx, ecx
    xor     edx, edx                      ; names written so far
.b: bt      ebx, ecx
    jnc     .n
    test    edx, edx
    jz      .first
    mov     ax, '+'
    stosw
.first:
    mov     esi, [btn_names + ecx*4]
    call    put_str_w
    inc     edx
.n: inc     ecx
    cmp     ecx, 16
    jb      .b
    xor     eax, eax
    stosw
    popad
    ret

ALIGN 4
    FR_GUARD_BEGIN shot_presets
shot_presets:   dd BTN_BACK | BTN_BLACK, BTN_BACK, BTN_L3 | BTN_R3
    FR_GUARD_END shot_presets
g_shot_custom:  dd 0
g_shot_prev:    dd 0
g_cap_state:    dd 0                      ; 0 off, 1 wait release, 2 recording, 3 show result, 4 screenshot-failed line (2 s)
g_cap_mask:     dd 0
g_cap_frames:   dd 0
g_cap_timeout:  dd 0
    FR_GUARD_BEGIN btn_names
btn_names:      dd bn_a, bn_b, bn_x, bn_y, bn_black, bn_white, bn_lt, bn_rt
                dd bn_up, bn_down, bn_left, bn_right, bn_start, bn_back, bn_l3, bn_r3
    FR_GUARD_END btn_names
    FR_GUARD_BEGIN bn_a
bn_a: db 'A', 0
    FR_GUARD_END bn_a
    FR_GUARD_BEGIN bn_b
bn_b: db 'B', 0
    FR_GUARD_END bn_b
    FR_GUARD_BEGIN bn_x
bn_x: db 'X', 0
    FR_GUARD_END bn_x
    FR_GUARD_BEGIN bn_y
bn_y: db 'Y', 0
    FR_GUARD_END bn_y
    FR_GUARD_BEGIN bn_black
bn_black: db 'BLACK', 0
    FR_GUARD_END bn_black
    FR_GUARD_BEGIN bn_white
bn_white: db 'WHITE', 0
    FR_GUARD_END bn_white
    FR_GUARD_BEGIN bn_lt
bn_lt: db 'LT', 0
    FR_GUARD_END bn_lt
    FR_GUARD_BEGIN bn_rt
bn_rt: db 'RT', 0
    FR_GUARD_END bn_rt
    FR_GUARD_BEGIN bn_up
bn_up: db 'UP', 0
    FR_GUARD_END bn_up
    FR_GUARD_BEGIN bn_down
bn_down: db 'DOWN', 0
    FR_GUARD_END bn_down
    FR_GUARD_BEGIN bn_left
bn_left: db 'LEFT', 0
    FR_GUARD_END bn_left
    FR_GUARD_BEGIN bn_right
bn_right: db 'RIGHT', 0
    FR_GUARD_END bn_right
    FR_GUARD_BEGIN bn_start
bn_start: db 'START', 0
    FR_GUARD_END bn_start
    FR_GUARD_BEGIN bn_back
bn_back: db 'BACK', 0
    FR_GUARD_END bn_back
    FR_GUARD_BEGIN bn_l3
bn_l3: db 'L3', 0
    FR_GUARD_END bn_l3
    FR_GUARD_BEGIN bn_r3
bn_r3: db 'R3', 0
    FR_GUARD_END bn_r3
s_cap_done:     db 'SCREENSHOT KEYS: ', 0
    FR_GUARD_BEGIN g_cap_text_wait
g_cap_text_wait: dw __utf16__('RELEASE ALL BUTTONS...'), 0
    FR_GUARD_END g_cap_text_wait
    FR_GUARD_BEGIN g_cap_text_rec
g_cap_text_rec: dw __utf16__('HOLD YOUR SCREENSHOT BUTTONS, THEN RELEASE'), 0
    FR_GUARD_END g_cap_text_rec
ALIGN 4
    FR_GUARD_BEGIN g_cap_text_done
g_cap_text_done: times 96 dw 0
    FR_GUARD_END g_cap_text_done

; ---------------------------------------------------------------------------
; screenshot
; ---------------------------------------------------------------------------
take_screenshot:
    ; no D3D LockRect (dbg1 froze: Lock2DSurface/BlockOnResource on the
    ; front buffer). Read the surface struct directly, CPU address = Data |
    ; 0x80000000 (contiguous memory identity map), validate, stage rows through
    ; a 64KB pool buffer, and write shotNNNN.txt (surface fields) first so a
    ; failure can be diagnosed.
    pushad
    mov     dword [g_shot_surf], 0
    mov     dword [g_shot_tva], 0
    call    gpu_idle
%ifdef PLAYTEST
    cmp     dword [g_pt_idle_to], 0       ; GPU did not go idle (crash path): no screenshot
    jne     .x
%endif
    cmp     dword [g_shot_buf], 0
    jne     .havebuf
    push    SHOT_BUF_SIZE
    FR_KCALL call, KIMP_EXALLOCATEPOOL, fr_pool_alloc
    mov     [g_shot_buf], eax
    test    eax, eax
    jz      .x
.havebuf:
    ; front buffer surface (GetBackBuffer(-1) = dev+0x2168, AddRef'd)
    mov     dword [g_shot_surf], 0
    push    g_shot_surf
    push    0
    push    -1
    call    D3D_GETBACKBUFFER
    mov     esi, [g_shot_surf]
    test    esi, esi
    jz      .x
    mov     eax, [esi + 0x00]
    mov     [g_shot_f + 0], eax           ; Common
    mov     eax, [esi + 0x04]
    mov     [g_shot_f + 4], eax           ; Data
    mov     eax, [esi + 0x0C]
    mov     [g_shot_f + 8], eax           ; Format
    mov     eax, [esi + 0x10]
    mov     [g_shot_f + 12], eax          ; Size
    ; dims: Size field (w-1 | h-1 <<12 | pitch/64-1 <<24) or the mode's phys size
    mov     eax, [g_shot_f + 12]
    test    eax, eax
    jz      .physdims
    mov     ecx, eax
    and     ecx, 0xFFF
    inc     ecx
    mov     [g_shot_w], ecx
    mov     ecx, eax
    shr     ecx, 12
    and     ecx, 0xFFF
    inc     ecx
    cmp     ecx, [g_cur_physH]            ; 1080I surfaces are 1088 rows (padding)
    jbe     .hok
    mov     ecx, [g_cur_physH]
.hok:
    mov     [g_shot_h], ecx
    shr     eax, 24
    inc     eax
    shl     eax, 6
    mov     [g_shot_pitch], eax
    jmp     .dims
.physdims:
    mov     eax, [g_res_physW]
    mov     [g_shot_w], eax
    shl     eax, 2
    mov     [g_shot_pitch], eax
    mov     eax, [g_res_physH]
    mov     [g_shot_h], eax
.dims:
    ; sanity: 32bpp rows fit the pitch, buffer inside 128MB, row fits the stage
    mov     dword [g_shot_ok], 0
    mov     eax, [g_shot_w]
    shl     eax, 2
    cmp     eax, [g_shot_pitch]
    ja      .names
    cmp     eax, SHOT_BUF_SIZE
    ja      .names
    mov     eax, [g_shot_pitch]
    mul     dword [g_shot_h]
    test    edx, edx
    jnz     .names
    mov     ecx, [g_shot_f + 4]
    and     ecx, 0x7FFFFFFF
    add     eax, ecx
    jc      .names
    cmp     eax, 0x08000000
    ja      .names
    or      ecx, 0x80000000               ; direct view (fine for untiled buffers)
    mov     [g_shot_src], ecx
    mov     dword [g_shot_ok], 1
    ; 720P frame buffers are TILED; a CPU read sees tile order (dbg3
    ; garbage) and 0xF0000000 isn't a linear view (dbg4 noise). Let the GPU
    ; untile: D3D's own copy (as Present's AA copy) into a linear temp surface.
    call    shot_gpu_copy
    cmp     dword [g_shot_tva], 0
    je      .names
    mov     eax, [g_shot_tva]
    mov     [g_shot_src], eax
    mov     eax, [g_shot_tpitch]
    mov     [g_shot_pitch], eax
    mov     dword [g_shot_ok], 2          ; 2 = via GPU copy
.names:
%ifdef PLAYTEST
    mov     esi, [g_pt_shot_path]         ; bug snapshot -> <bug folder>\screen.bmp
    test    esi, esi
    jz      .plainname
    cmp     dword [g_shot_ok], 0
    je      .x
    mov     eax, GENERIC_WRITE_SYNC
    mov     ecx, FILE_OVERWRITE_IF
    mov     edx, OPT_FILE
    mov     ebx, 0x80
    call    f_open
    test    eax, eax
    jnz     .bmp
    jmp     .x
.plainname:
%endif
    ; D:\screenshots: ss_shot_begin (shotfs.c) scans the folder once, trims it to the limits (oldest shot and its occ
    ; dump deleted), checks the free space (64 MiB floor) and returns a handle on shotNNNN.tmp; the shot is renamed to .bmp after
    ; the last checked write (ss_shot_end), so a short .bmp never exists.
    cmp     dword [g_shot_ok], 0          ; no capture -> no file (and no .txt any more)
    je      .x
    mov     eax, [g_shot_w]
    imul    eax, [g_shot_h]
    shl     eax, 2
    add     eax, 54 + SHOT_OCC_ROOM       ; the BMP + room for its occ dump
    call    occ_xsave
    push    eax
    push    dword [g_shot_buf]
    call    OCC_ss_shot_begin
    add     esp, 8
    call    occ_xrest
    mov     ecx, [OCC_ss_next0]
    mov     [g_shot_next], ecx
    test    eax, eax
    jnz     .bmp
    mov     ecx, [OCC_ss_err]             ; refused: disk full / folder limit / create failed
    call    shot_fail
    jmp     .x
.bmp:
    mov     [g_shot_handle], eax
    mov     dword [g_fw_err], 0
    ; header (top-down 32bpp)
    mov     eax, [g_shot_w]
    mov     [bmp_hdr + 18], eax
    mov     ecx, [g_shot_h]
    neg     ecx
    mov     [bmp_hdr + 22], ecx
    imul    eax, [g_shot_h]
    shl     eax, 2
    mov     [bmp_hdr + 34], eax
    add     eax, 54
    mov     [bmp_hdr + 2], eax
    mov     eax, [g_shot_handle]
    mov     esi, bmp_hdr
    mov     ecx, 54
    call    .wr
    ; rows -> stage buffer -> file
    mov     esi, [g_shot_src]
    mov     ebx, [g_shot_h]
    mov     edi, [g_shot_buf]
.row:
    test    ebx, ebx
    jz      .flush
    mov     eax, [g_shot_buf]
    add     eax, SHOT_BUF_SIZE
    sub     eax, edi                      ; room left
    mov     ecx, [g_shot_w]
    shl     ecx, 2
    cmp     eax, ecx
    jae     .copy
    call    .write_stage
.copy:
    push    esi
    mov     ecx, [g_shot_w]
    rep     movsd
    pop     esi
    add     esi, [g_shot_pitch]
    dec     ebx
    jmp     .row
.flush:
    call    .write_stage
%ifdef PLAYTEST
    cmp     dword [g_pt_shot_path], 0     ; a bug folder's screen.bmp: closed as it is (checked + counted by pt_fwrite_acc)
    je      .plainend
    mov     eax, [g_shot_handle]
    call    f_close
    jmp     .counted
.plainend:
%endif
    call    occ_xsave
    push    dword [g_fw_err]
    push    dword [g_shot_handle]
    call    OCC_ss_shot_end               ; every write ok -> rename .tmp to .bmp (EAX = number + 1); else delete the .tmp (0)
    add     esp, 8
    call    occ_xrest
    test    eax, eax
    jnz     .shotok
    mov     ecx, [OCC_ss_err]
    call    shot_fail
    jmp     .x
.shotok:
    dec     eax
    mov     [g_shot_last], eax
    inc     eax
    cmp     eax, 10000
    jb      .nowrap
    xor     eax, eax
.nowrap:
    mov     [g_shot_next], eax
    call    occ_dump_write                ; occNNNN.bin next to the shot (FULL stats)
.counted:
    inc     dword [g_shot_count]
    mov     eax, BC_SHOT
    mov     edx, [g_shot_count]
    mov     ecx, [g_shot_ok]
    call    bc_add
.x: mov     eax, [g_shot_tva]
    test    eax, eax
    jz      .notemp
    push    eax
    call    fb_pool_free                  ; pool or kernel
    mov     dword [g_shot_tva], 0
.notemp:
    mov     eax, [g_shot_surf]
    test    eax, eax
    jz      .nosurf
    push    eax
    call    D3D_RELEASE                   ; balance GetBackBuffer's AddRef
    mov     dword [g_shot_surf], 0
.nosurf:
    popad
    ret
.wr:                                      ; EAX = handle, ESI = buffer, ECX = length (all registers kept)
%ifdef PLAYTEST
    cmp     dword [g_pt_shot_path], 0
    je      .wr0
    jmp     pt_fwrite_acc                 ; bug folder: checked, counted
.wr0:
%endif
    jmp     f_write                       ; sets g_fw_err on a failed / short write
.write_stage:                             ; write [g_shot_buf, EDI) and reset EDI
    push    esi
    mov     ecx, edi
    mov     esi, [g_shot_buf]
    sub     ecx, esi
    jz      .ws0
    mov     eax, [g_shot_handle]
    call    .wr
.ws0:
    mov     edi, [g_shot_buf]
    pop     esi
    ret

; shot_fail : ECX = ss_err (1 disk full, 2 folder limit, 3 create / rename failed, 4 write failed): breadcrumb
; BC_SHOT v2 = 0x10 + reason, and a 2 s on-screen line reusing the screenshot-keys text line (state 4: no input is swallowed).
shot_fail:
    pushad
    cmp     ecx, 4
    jbe     .r
    mov     ecx, 3
.r: mov     ebx, ecx
    add     ecx, 0x10
    mov     eax, BC_SHOT
    mov     edx, [g_shot_count]
    call    bc_add
    mov     esi, [shot_fail_txt + ebx*4 - 4]
cap_line:                                 ; (pushad done) ESI = ascii text: the 2 s line, unless a key capture in progress keeps its own
    cmp     dword [g_cap_state], 0
    jne     .x
    mov     edi, g_cap_text_done
    call    put_str_w
    xor     eax, eax
    stosw
    mov     dword [g_cap_state], 4
    mov     dword [g_cap_timeout], 60     ; ~2 s of game ticks (input hook, 30 per second)
.x: popad
    ret
; ini_fail : the settings could not be written (full / read-only drive): they stay active in RAM; the 2 s line shows once per boot.
ini_fail:
    pushad
    cmp     dword [g_ini_warned], 0
    jne     .x
    inc     dword [g_ini_warned]
    mov     esi, sft_ini
    jmp     cap_line
.x: popad
    ret
ALIGN 4
g_ini_warned:   dd 0
    FR_GUARD_BEGIN sft_ini
sft_ini:        db 'SETTINGS NOT SAVED', 0
    FR_GUARD_END sft_ini
ALIGN 4
    FR_GUARD_BEGIN shot_fail_txt
shot_fail_txt:  dd sft_full, sft_limit, sft_create, sft_write
    FR_GUARD_END shot_fail_txt
    FR_GUARD_BEGIN sft_full
sft_full:       db 'SCREENSHOT FAILED: DISK FULL', 0
    FR_GUARD_END sft_full
    FR_GUARD_BEGIN sft_limit
sft_limit:      db 'SCREENSHOT FAILED: FOLDER LIMIT', 0
    FR_GUARD_END sft_limit
    FR_GUARD_BEGIN sft_create
sft_create:     db 'SCREENSHOT FAILED: CANNOT CREATE FILE', 0
    FR_GUARD_END sft_create
    FR_GUARD_BEGIN sft_write
sft_write:      db 'SCREENSHOT FAILED: WRITE ERROR', 0
    FR_GUARD_END sft_write
ALIGN 4
g_shot_last:    dd 0                      ; the number of the shot just written (hw.py / hwcap name the file from it)

; occ_dump_write : D:\screenshots\occNNNN.bin (NNNN = the shot just written):
; header (occ.c struct odump), the 256x144 u16 occlusion buffer, the box-test records of the
; last window. Rendered offline (tools/occ_view.py): buffer + green hidden / red visible boxes.
occ_dump_write:
    pushad
    cmp     dword [OCC_occ_rec_on], 0
    je      .x
    cmp     dword [OCC_occ_zb], 0
    je      .x
    call    occ_xsave
    call    OCC_occ_dump_prep
    call    occ_xrest
    mov     eax, [g_shot_last]
    mov     edi, s_occname_num
    call    put_dec4_a
    mov     dword [s_occname_ext], '.bin'
    mov     esi, s_occpath
    mov     eax, 0x40110000               ; write + DELETE (a failed dump deletes itself)
    mov     ecx, FILE_CREATE
    mov     edx, OPT_FILE
    mov     ebx, 0x80
    call    f_open
    test    eax, eax
    jz      .x
    mov     ebx, eax
    mov     dword [g_fw_err], 0
    mov     esi, OCC_occ_dumphdr
    mov     ecx, 200
    call    f_write
    mov     eax, ebx
    mov     esi, [OCC_occ_zb]
    mov     ecx, OCC_ZB_BYTES
    call    f_write
    mov     ecx, [OCC_occ_rec_n]
    imul    ecx, ecx, 24
    jecxz   .c
    mov     esi, [OCC_occ_rec]
    test    esi, esi
    jz      .c
    mov     eax, ebx
    call    f_write
.c: cmp     dword [g_fw_err], 0           ; a failed write: no partial dump stays
    je      .good
    push    ebx
    call    OCC_ss_unlink                 ; delete on close
    add     esp, 4
    mov     eax, ebx
    call    f_close
    jmp     .x
.good:
    mov     eax, ebx
    call    f_close
    push    1
    call    OCC_ss_occ_note               ; counted in the folder's entries
    add     esp, 4
.x: popad
    ret
    FR_GUARD_BEGIN s_occpath
s_occpath:     db '\??\D:\screenshots\occ'
s_occname_num: db '0000'
s_occname_ext: db '.bin', 0
    FR_GUARD_END s_occpath
ALIGN 4

;  shot_gpu_copy: [g_shot_surf] (front buffer) -> new linear surface -> g_shot_tva
;  the copy is tightly packed (pitch = W*4 rounded to 64): 1080 front
;  buffers have pitch 10240 -> 11MB didn't fit the pool, 1920*4 = 8.3MB does.
shot_gpu_copy:
    pushad
    mov     eax, [g_shot_w]
    shl     eax, 2
    add     eax, 63
    and     eax, ~63
    mov     [g_shot_tpitch], eax
    mul     dword [g_shot_h]
    add     eax, 0xFFF
    and     eax, ~0xFFF
    push    0x404                         ; PAGE_READWRITE | PAGE_WRITECOMBINE
    push    0x4000
    push    0x07FFAFFF
    push    0
    push    eax
    call    fb_pool_alloc                 ; pool first (1080: 8MB contiguous from
    test    eax, eax                      ; the kernel failed -> tiled garbage), else kernel
    jz      .x
    mov     [g_shot_tva], eax
    mov     esi, [g_shot_surf]
    mov     edi, g_shot_tsurf
    mov     ecx, 6
    rep     movsd
    and     eax, 0x0FFFFFFF
    mov     [g_shot_tsurf + 4], eax       ; Data
    mov     eax, [g_shot_tpitch]          ; Size = pitch/64-1 <<24 | h-1 <<12 | w-1
    shr     eax, 6
    dec     eax
    shl     eax, 24
    mov     ecx, [g_shot_h]
    dec     ecx
    shl     ecx, 12
    or      eax, ecx
    mov     ecx, [g_shot_w]
    dec     ecx
    or      eax, ecx
    mov     [g_shot_tsurf + 0x10], eax
    mov     dword [g_shot_tsurf + 8], 0
    mov     dword [g_shot_tsurf + 0x14], 0
    mov     eax, [g_shot_tsurf]
    and     eax, 0xFFFF0000
    or      eax, 0x100                    ; high refcount (never destroyed by D3D)
    mov     [g_shot_tsurf], eax
    GOWN_B  GOR_SHOT                      ; one gpu_own.c region (D3D's AA-copy protocol)
    VSK_KEEP                              ;
    push    g_resolve_state
    call    D3D_STATE_SAVE
    push    2
    push    dword [g_shot_surf]           ; src (tiled front buffer as texture)
    push    g_shot_tsurf                  ; dst (linear)
    push    g_resolve_state
    call    D3D_AACOPY_SETUP
    push    D3D_DEV
    call    D3D_STARTPUSH
    push    0
    push    1
    push    1
    push    eax
    call    D3D_AA_QUAD
    mov     [D3D_DEV], eax
    push    g_resolve_state
    call    D3D_STATE_RESTORE
    VSK_FIX                               ; Halo's shader / cache / hw 0-1
    GOWN_E  GOR_SHOT, GO_COPY | GO_KEEPRT
    call    gpu_idle                      ; copy finished before the CPU reads it
.x: popad
    ret

; put_dec4_a: EAX (0..9999) -> 4 ascii digits at EDI
put_dec4_a:
    push    eax
    push    ebx
    push    ecx
    push    edx
    add     edi, 4
    mov     ecx, 4
    mov     ebx, 10
.d: xor     edx, edx
    div     ebx
    add     dl, '0'
    dec     edi
    mov     [edi], dl
    loop    .d
    add     edi, 4
    pop     edx
    pop     ecx
    pop     ebx
    pop     eax
    ret

; put_hex8_a: EAX -> 8 ascii hex digits at EDI
put_hex8_a:
    push    ecx
    push    edx
    mov     ecx, 8
.h: rol     eax, 4
    mov     edx, eax
    and     edx, 0xF
    add     dl, '0'
    cmp     dl, '9'
    jbe     .o
    add     dl, 7
.o: mov     [edi], dl
    inc     edi
    loop    .h
    pop     edx
    pop     ecx
    ret

ALIGN 4
g_shot_next:    dd 0
g_shot_count:   dd 0
g_shot_handle:  dd 0
g_shot_surf:    dd 0
g_shot_buf:     dd 0
    FR_GUARD_BEGIN g_shot_f
g_shot_f:       dd 0, 0, 0, 0             ; Common, Data, Format, Size
    FR_GUARD_END g_shot_f
g_shot_w:       dd 0
g_shot_h:       dd 0
g_shot_pitch:   dd 0
g_shot_src:     dd 0
g_shot_ok:      dd 0
g_shot_tpitch:  dd 0
g_shot_tva:     dd 0                      ; linear temp copy (kernel contiguous)
    FR_GUARD_BEGIN g_shot_tsurf
g_shot_tsurf:   times 6 dd 0
    FR_GUARD_END g_shot_tsurf
    FR_GUARD_BEGIN bmp_hdr
bmp_hdr:        db 'BM'
                dd 0, 0, 54               ; size, reserved, pixel offset
                dd 40, 0, 0               ; BITMAPINFOHEADER: size, w, h
                dw 1, 32                  ; planes, bpp
                dd 0, 0, 2835, 2835, 0, 0 ; BI_RGB, image size, dpi, colours
    FR_GUARD_END bmp_hdr
s_shotdir:      db '\??\D:\screenshots', 0
    FR_GUARD_BEGIN s_shotpath
s_shotpath:     db '\??\D:\screenshots\shot'
s_shotname_num: db '0000'
s_shotname_ext: db '.bmp', 0
    FR_GUARD_END s_shotpath

; ---------------------------------------------------------------------------
; settings .ini  (key=value, value = index into the option's list)
; ---------------------------------------------------------------------------
ini_save:
    pushad
    mov     edi, g_ini_buf
    mov     esi, s_ini_head
    call    str_copy
    xor     ebx, ebx
.opt:
    cmp     ebx, MOD_OPT_COUNT
    jae     .write
    imul    edx, ebx, OPT_SZ
    mov     esi, [mod_options + edx + 16]     ; key
    call    str_copy
    mov     al, '='
    stosb
    mov     eax, [mod_options + edx + 8]
    movzx   eax, byte [eax]
    call    put_dec_a
    mov     ax, 0x0A0D
    stosw
    inc     ebx
    jmp     .opt
.write:
    mov     esi, k_shot_custom            ; recorded custom screenshot combo
    call    str_copy
    mov     al, '='
    stosb
    movzx   eax, word [g_shot_custom]
    call    put_dec_a
    mov     ax, 0x0A0D
    stosw
    mov     esi, k_debug_log              ; ini-only crash/debug log switch
    call    str_copy
    mov     al, '='
    stosb
    mov     eax, [g_debug_log]
    call    put_dec_a
    mov     ax, 0x0A0D
    stosw
    ; cpu_slow is boot-only; drop even an explicit line on save.
    mov     esi, k_dyn_test               ; ini-only dynamic-res A/B test
    call    str_copy
    mov     al, '='
    stosb
    mov     eax, [g_dyn_test]
    call    put_dec_a
    mov     ax, 0x0A0D
    stosw
    mov     esi, k_perf_opts              ; ini-only PERF OPTS disable mask
    call    str_copy
    mov     al, '='
    stosb
    movzx   eax, byte [g_popts_dis]
    call    put_dec_a
    mov     ax, 0x0A0D
    stosw
    mov     esi, k_shot_max               ; ini-only screenshot count limit (kept across saves)
    call    str_copy
    mov     al, '='
    stosb
    mov     eax, [OCC_ss_shot_max]
    call    put_dec_a
    mov     ax, 0x0A0D
    stosw
%ifdef PLAYTEST
    mov     esi, k_geaa_debug             ; save the public name, never the legacy seam_debug alias
    call    str_copy
    mov     al, '='
    stosb
    mov     eax, [OCC_seam_dbg]
    shr     eax, 2
    and     eax, 3
    call    put_dec_a
    mov     ax, 0x0A0D
    stosw
    mov     esi, k_bug_max                ; ini-only bug snapshot limit (playtest)
    call    str_copy
    mov     al, '='
    stosb
    mov     eax, [OCC_ss_bug_max]
    call    put_dec_a
    mov     ax, 0x0A0D
    stosw
%endif
%ifdef FLIGHTREC
    call    occ_xsave                     ; mem64 / m64_* lines while the request stands (mem64.c m64_ini_put)
    push    edi
    call    OCC_m64_ini_put
    add     esp, 4
    call    occ_xrest
    add     edi, eax
%endif
    mov     ecx, edi
    sub     ecx, g_ini_buf
    call    occ_xsave
    push    ecx
    push    g_ini_buf
    call    OCC_fx_ini_save               ; (fsx.c): in place, fixed size, crc32 trailer, no truncation; 0 = not saved
    add     esp, 8
    call    occ_xrest
    test    eax, eax
    jnz     .x
    call    ini_fail                      ; full / read-only: the settings stay in RAM, "SETTINGS NOT SAVED" once
.x: popad
    ret

; ini_load: called from kernel_init (before the game reads any setting)
ini_load:
    pushad
    cmp     dword [ptr_NtCreateFile], 0
    je      .x
%ifdef HANGG
    push    smc_reset_polled              ; (hang.c, #192): the clock-ISR watchdog armed with the default limit BEFORE the first D: I/O (the mount, the ini read)
    push    s_cr_head + 19                ; BUILD_TAG (ends at ')'): kept for hg_ini
    push    g_ini_buf
    call    OCC_hg_boot                   ; (the boot guard itself runs at the end of fx_ini_load, hg_ini: it needs the ini text; it may quick-reboot into the fallback: nothing is patched yet)
    add     esp, 12
%endif
    call    occ_xsave
    push    4096
    push    g_ini_buf
    call    OCC_fx_ini_load               ; (fsx.c): read <= 4095 bytes, NUL terminated, every line made safe (a missing / corrupt file = defaults)
    add     esp, 8
    call    occ_xrest
    mov     eax, BC_DMAP                  ; breadcrumbs (crash.log / debug.log): D: state and why, ini state and open status
    mov     edx, [OCC_fx_dmap_state]
    mov     ecx, [OCC_fx_dmap_status]
    call    bc_add
    mov     eax, BC_INI
    mov     edx, [OCC_fx_ini_state]
    mov     ecx, [OCC_fx_ini_status]
    call    bc_add
    ; parse lines
    mov     esi, g_ini_buf
.line:
    cmp     byte [esi], 0
    je      .x
    ; try every key
    xor     ebx, ebx
.key:
    cmp     ebx, MOD_OPT_COUNT
    jae     .skip
    imul    edx, ebx, OPT_SZ
    mov     edi, [mod_options + edx + 16]
    push    esi
.cmp:
    mov     al, [edi]
    test    al, al
    jz      .keyend
    cmp     al, [esi]
    jne     .nomatch
    inc     esi
    inc     edi
    jmp     .cmp
.keyend:
    cmp     byte [esi], '='
    jne     .nomatch
    inc     esi
    xor     eax, eax
.num:
    movzx   ecx, byte [esi]
    sub     ecx, '0'
    cmp     ecx, 9
    ja      .numend
    imul    eax, eax, 10
    add     eax, ecx
    inc     esi
    jmp     .num
.numend:
    cmp     eax, SEAM_RETIRED_IDX             ; an AA row's 10 (the retired SEAM ADAPTIVE) loads as SEAM (9); the next save writes 9
    jne     .nr10
    cmp     dword [mod_options + edx + 4], AA_LIST_ID
    jne     .nr10
    mov     al, SEAM_IDX
.nr10:
    ; clamp to list count
    mov     ecx, [mod_options + edx + 4]
    mov     ecx, [mod_lists + ecx*4]
    cmp     eax, [ecx]
    jae     .nomatch
    mov     ecx, [mod_options + edx + 8]
    mov     [ecx], al
    inc     dword [g_ini_loaded]
.nomatch:
    pop     esi
    inc     ebx
    jmp     .key
.skip:
    ; next line
    mov     al, [esi]
    test    al, al
    jz      .x
    inc     esi
    cmp     al, 0x0A
    jne     .skip
    jmp     .line
.x: call    ini_extra_load
%ifdef PLAYTEST
    call    occ_xsave                     ; the GEAA debug colours (geaa_debug=N, seam_hyb.c seam_ini; playtest only)
    push    g_ini_buf
    call    OCC_seam_ini
    add     esp, 4
    call    occ_xrest
%endif
    popad
    ret

; extra (non-list) keys: screenshot_custom=<mask>
ini_extra_load:
    pushad
    mov     esi, g_ini_buf
.l: cmp     byte [esi], 0
    je      .done
    mov     edi, k_shot_custom
    push    esi
.c: mov     al, [edi]
    test    al, al
    jz      .k
    cmp     al, [esi]
    jne     .no
    inc     esi
    inc     edi
    jmp     .c
.k: cmp     byte [esi], '='
    jne     .no
    inc     esi
    xor     eax, eax
.n: movzx   ecx, byte [esi]
    sub     ecx, '0'
    cmp     ecx, 9
    ja      .ne
    imul    eax, eax, 10
    add     eax, ecx
    inc     esi
    jmp     .n
.ne:mov     [g_shot_custom], ax
.no:pop     esi
    ; debug_log=<0/1> (ini only)
    push    esi
    mov     edi, k_debug_log
.c2:mov     al, [edi]
    test    al, al
    jz      .k2
    cmp     al, [esi]
    jne     .no2
    inc     esi
    inc     edi
    jmp     .c2
.k2:cmp     byte [esi], '='
    jne     .no2
    movzx   eax, byte [esi + 1]
    sub     eax, '0'
    cmp     eax, 9
    ja      .no2
    mov     [g_debug_log], eax
.no2:pop    esi
%ifdef TELEM
    ; cpu_slow=<percent> (dev-only boot override, dropped on save): 100 = off .. 400
    push    esi
    mov     edi, k_cpu_slow
.ct:mov     al, [edi]
    test    al, al
    jz      .kt
    cmp     al, [esi]
    jne     .not
    inc     esi
    inc     edi
    jmp     .ct
.kt:cmp     byte [esi], '='
    jne     .not
    inc     esi
    xor     eax, eax
.nt:movzx   ecx, byte [esi]
    sub     ecx, '0'
    cmp     ecx, 9
    ja      .net
    imul    eax, eax, 10
    add     eax, ecx
    inc     esi
    jmp     .nt
.net:imul   eax, eax, 10                  ; percent -> per mille
    cmp     eax, 1000
    jb      .not
    cmp     eax, 4000
    ja      .not
    mov     [g_slow_pm], eax
.not:pop    esi
    ; disk_slow=<0|1|2> (#258, dev-only boot setting, dropped on save): 0 off, 1 stock 5400 rpm / UDMA 2 HDD, 2 measure only.
    ; Stored as mode + 1 in dk_req (src/dev/disk_sim.c); the game thread carries it out at its first Present.
    push    esi
    mov     edi, k_disk_slow
.dp:mov     al, [edi]
    test    al, al
    jz      .dk
    cmp     al, [esi]
    jne     .dno
    inc     esi
    inc     edi
    jmp     .dp
.dk:cmp     byte [esi], '='
    jne     .dno
    movzx   eax, byte [esi + 1]
    sub     eax, '0'
    cmp     eax, 2
    ja      .dno
    inc     eax
    mov     [OCC_dk_req], eax
.dno:pop    esi
%endif
%ifdef PLAYTEST
    ; pt_test_crash=<0..3> (ini only, playtest builds; 64_playtest.asm pt_test_crash)
    push    esi
    mov     edi, k_pt_test_crash
.cp:mov     al, [edi]
    test    al, al
    jz      .kp
    cmp     al, [esi]
    jne     .nop
    inc     esi
    inc     edi
    jmp     .cp
.kp:cmp     byte [esi], '='
    jne     .nop
    movzx   eax, byte [esi + 1]
    sub     eax, '0'
    cmp     eax, 3
    ja      .nop
    mov     [g_pt_test_crash], eax
.nop:pop    esi
%endif
    ; dyn_test=<0/1> (ini only)
    push    esi
    mov     edi, k_dyn_test
.c3:mov     al, [edi]
    test    al, al
    jz      .k3
    cmp     al, [esi]
    jne     .no3
    inc     esi
    inc     edi
    jmp     .c3
.k3:cmp     byte [esi], '='
    jne     .no3
    movzx   eax, byte [esi + 1]
    sub     eax, '0'
    cmp     eax, 9
    ja      .no3
    mov     [g_dyn_test], eax
.no3:pop    esi
    ; perf_disable=<mask 0..63> (ini only, ): PERF OPTS bits to keep OFF
    ; (a disable mask, so options added later default ON; wrote
    ; perf_opts=<enable mask> which is now ignored)
    push    esi
    mov     edi, k_perf_opts
.c4:mov     al, [edi]
    test    al, al
    jz      .k4
    cmp     al, [esi]
    jne     .no4
    inc     esi
    inc     edi
    jmp     .c4
.k4:cmp     byte [esi], '='
    jne     .no4
    movzx   eax, byte [esi + 1]
    sub     eax, '0'
    cmp     eax, 9
    ja      .no4
    movzx   edx, byte [esi + 2]               ; optional 2nd digit (0..31)
    sub     edx, '0'
    cmp     edx, 9
    ja      .d1
    imul    eax, eax, 10
    add     eax, edx
.d1:mov     [g_popts_dis], al
    mov     ah, POPT_ALL
    not     al
    and     al, ah
    mov     [g_popts_mask], al
    call    popts_update
.no4:pop    esi
    ; shot_max=<1..9999> (ini only, ): screenshots kept in D:\screenshots (default 250)
    mov     edi, k_shot_max
    call    ini_num_key
    jnc     .no5
    cmp     eax, 1
    jb      .no5
    cmp     eax, 9999
    ja      .no5
    mov     [OCC_ss_shot_max], eax
.no5:
%ifdef PLAYTEST
    mov     edi, k_bug_max                ; bug_max=<1..9999> (ini only, playtest): bug snapshots kept in D:\bugs (default 100)
    call    ini_num_key
    jnc     .no6
    cmp     eax, 1
    jb      .no6
    cmp     eax, 9999
    ja      .no6
    mov     [OCC_ss_bug_max], eax
.no6:
%endif
.s: mov     al, [esi]
    test    al, al
    jz      .done
    inc     esi
    cmp     al, 0x0A
    jne     .s
    jmp     .l
.done:
    mov     al, [set_shot]                ; no capture for the value loaded at boot
    mov     [g_shot_prev], al
    popad
    ret
; ini_num_key: ESI = line start, EDI = key -> CF = 1 and EAX = the number if the line is 'key=<digits>' (at most 6 digits)
ini_num_key:
    push    esi
    push    edi
.c: mov     al, [edi]
    test    al, al
    jz      .k
    cmp     al, [esi]
    jne     .no
    inc     esi
    inc     edi
    jmp     .c
.k: cmp     byte [esi], '='
    jne     .no
    inc     esi
    xor     eax, eax
    xor     edx, edx
.n: movzx   ecx, byte [esi]
    sub     ecx, '0'
    cmp     ecx, 9
    ja      .e
    imul    eax, eax, 10
    add     eax, ecx
    inc     esi
    inc     edx
    cmp     edx, 6
    jb      .n
.e: test    edx, edx
    jz      .no
    pop     edi
    pop     esi
    stc
    ret
.no:pop     edi
    pop     esi
    clc
    ret
    FR_GUARD_BEGIN k_shot_max
k_shot_max:    db 'shot_max', 0
    FR_GUARD_END k_shot_max
ALIGN 4
%ifdef PLAYTEST
    FR_GUARD_BEGIN k_bug_max
k_bug_max:     db 'bug_max', 0
    FR_GUARD_END k_bug_max
    FR_GUARD_BEGIN k_geaa_debug
k_geaa_debug:  db 'geaa_debug', 0
    FR_GUARD_END k_geaa_debug
%endif
    FR_GUARD_BEGIN k_shot_custom
k_shot_custom: db 'screenshot_custom', 0
    FR_GUARD_END k_shot_custom
    FR_GUARD_BEGIN k_debug_log
k_debug_log:   db 'debug_log', 0
    FR_GUARD_END k_debug_log
    FR_GUARD_BEGIN k_dyn_test
k_dyn_test:    db 'dyn_test', 0
    FR_GUARD_END k_dyn_test
    FR_GUARD_BEGIN k_perf_opts
k_perf_opts:   db 'perf_disable', 0
    FR_GUARD_END k_perf_opts
    FR_GUARD_BEGIN k_vis_div
k_vis_div:     db 'vis_div', 0
    FR_GUARD_END k_vis_div

; str_copy: ESI -> EDI (no terminator copied), EDI advanced
str_copy:
    push    eax
.l: lodsb
    test    al, al
    jz      .x
    stosb
    jmp     .l
.x: pop     eax
    ret

; put_dec_a: EAX unsigned -> ascii at EDI
put_dec_a:
    push    eax
    push    ecx
    push    edx
    push    ebx
    mov     ebx, 10
    xor     ecx, ecx
.d: xor     edx, edx
    div     ebx
    push    edx
    inc     ecx
    test    eax, eax
    jnz     .d
.o: pop     eax
    add     al, '0'
    stosb
    loop    .o
    pop     ebx
    pop     edx
    pop     ecx
    pop     eax
    ret

; put_dec_w: EAX unsigned -> utf16 at EDI
put_dec_w:
    push    eax
    push    ecx
    push    edx
    push    ebx
    mov     ebx, 10
    xor     ecx, ecx
.d: xor     edx, edx
    div     ebx
    push    edx
    inc     ecx
    test    eax, eax
    jnz     .d
.o: pop     eax
    add     ax, '0'
    stosw
    loop    .o
    pop     ebx
    pop     edx
    pop     ecx
    pop     eax
    ret

; put_str_w: ESI ascii -> utf16 at EDI
put_str_w:
    push    eax
.l: lodsb
    test    al, al
    jz      .x
    movzx   ax, al
    stosw
    jmp     .l
.x: pop     eax
    ret

ALIGN 4
g_ini_dirty:   dd 0
g_ini_loaded:  dd 0
s_ini_head:    db '; Halo HD mod settings (values are list indices, see mod menu)', 13, 10
               db '; GEAA contrast default: HIER (all builds)', 13, 10
               db '; AA: 9=GEAA (Geometric Edge AA)', 13, 10, 0
    FR_GUARD_BEGIN g_ini_buf
g_ini_buf:     times 4096 db 0
    FR_GUARD_END g_ini_buf

; ---------------------------------------------------------------------------
%ifdef HANGG
; Same source pointers as tl_src; also wired for plain playtest (no TELEM boot).
dev_boot:
    mov dword [OCC_dev_wait_all], g_wait_all
    mov dword [OCC_dev_pw_wait], g_pw_wait
    mov dword [OCC_dev_wait_run], g_wait_run
    mov dword [OCC_dev_tsc_us], g_tsc_per_us
    ret
%endif
