; PART 4b  PLAYTEST FLAVOUR (h7 build --playtest only; design docs/modules/playtest.md, )
; Bug snapshots on the screenshot button, the build tag in the pause menu. Release and telem never include this file.
; ############################################################################

; ============================================================================
; BUG SNAPSHOT (the tester's screenshot button, mod menu SCREENSHOT KEYS)
; ============================================================================
; Press (dbg_present_tick, game thread, after Present):
;   D:\bugs\NNNN\ (next free number), event BC_SNAPSHOT,
;   screen.bmp (take_screenshot, same capture as the plain screenshot), the state text built
;   in memory (pt_state_build: game state from playtest.c, mod settings, mod state, event ring).
;   In gameplay: Halo's own core_save is requested (byte 0x2E36B5); the main loop runs
;   it on the game thread before the next frame (0xBD685, our pt_coresave_hook times it). Outside
;   gameplay (UI map, loading, map change pending) no core_save, state.txt says why.
;   state.txt is written right away (a crash during the copy still leaves it) and rewritten at the end.
; Following frames (pt_tick): if Halo's core_save succeeded (AL), d:\core\core.bin (0x345000 B) is
;   copied into the folder in PT_CHUNK pieces, one per frame (bounded stall; the slowest chunk is
;   reported), every write checked (bytes written, short write = disk full flagged); then state.txt
;   is rewritten with the results and "BUG SNAPSHOT NNNN SAVED" (or "WRITE FAILED") shows for 2 s.
; Per-frame cost while idle: pt_tick (2 instructions), pt_overlay_flags (~12), the loading flag
; copy (3), pt_frame in gov_frame (C, 3 stores). No file I/O unless something happens.
; ============================================================================
PT_CHUNK        equ 0x10000               ; core.bin copy: bytes per frame
PT_REGION       equ 0x8000                ; text buffer: the snapshot's state.txt
PT_SNAP         equ 0
PT_BUF_SIZE     equ PT_REGION
PT_C_MAX        equ 0x5000                ; the C part of the state text (playtest.c writer is bounded by it)
PT_ASM_MAX      equ 0x1800                ; header + settings + mod state + event ring (worst case ~3.2 KB: emu_playtest)
PT_NOTES_MAX    equ 0x400                 ; snapshot result lines (pt_finish / the provisional line)
%if PT_C_MAX + PT_ASM_MAX + PT_NOTES_MAX + 0x40 > PT_REGION
%error state.txt parts do not fit one PT_REGION
%endif
PT_CORE_SIZE    equ 0x345000
PT_WAIT_FRAMES  equ 600                   ; core_save request not served after this many frames -> give up
PT_NOTICE_MS    equ 2000

%ifndef GENERIC_READ_SYNC
%define GENERIC_READ_SYNC   0x80100000
%define GENERIC_WRITE_SYNC  0x40100000
%define FILE_OPEN           1
%define FILE_CREATE         2
%define FILE_OPEN_IF        3
%define FILE_OVERWRITE_IF   5
%define OPT_FILE            0x60
%endif

; Thin register-preserving adapters to playtest.c (fsx.c) file helpers (0 B in release).
f_open:
    pushad
    cld
    push    ebx
    push    edx
    push    ecx
    push    eax
    push    esi
    call    OCC_pt_fopen_c
    add     esp, 20
    mov     [esp + 28], eax
    popad
    ret

f_write:
    pushad
    cld
    push    ecx
    push    esi
    push    eax
    call    OCC_pt_fwrite_c
    add     esp, 12
    popad
    ret

f_read:
    pushad
    cld
    push    ecx
    push    esi
    push    eax
    call    OCC_pt_fread_c
    add     esp, 12
    mov     [esp + 28], eax
    popad
    ret

f_close:
    pushad
    cld
    push    eax
    call    OCC_pt_fclose_c
    add     esp, 4
    popad
    ret

str_copy:
    push    eax
.l: lodsb
    test    al, al
    jz      .x
    stosb
    jmp     .l
.x: pop     eax
    ret

put_dec_a:
    push    eax
    push    ecx
    push    edx
    push    ebx
    push    10
    pop     ebx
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

put_dec4_a:
    push    eax
    push    ebx
    push    ecx
    push    edx
    add     edi, 4
    push    4
    pop     ecx
    push    10
    pop     ebx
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

; ---------------------------------------------------------------------------
; Boot (kernel_init): buffers for the bug snapshots (#733: the crash-filter / #UD gate half of this is gone).
; ---------------------------------------------------------------------------
pt_boot:
    pushad
    push    PT_BUF_SIZE
    call    OCC_dv_pool_alloc             ; dev memory, counted in dv_mem (dv_mem.c)
    mov     [g_pt_buf], eax
    push    PT_CHUNK
    call    OCC_dv_pool_alloc             ; dev memory, counted in dv_mem (dv_mem.c)
    mov     [g_pt_cbuf], eax
    call    occ_xsave
    call    OCC_ss_boot                   ; the number bitmaps
    call    occ_xrest
    mov     ecx, 174                      ; MmIsAddressValid (pt_state_build hands it to the C state formatter)
    call    kexport
    mov     [ptr_MmIsAddressValid], eax
    popad
    ret
ptr_MmIsAddressValid: dd 0

; kexport: ECX = kernel ordinal -> EAX = address (0 if out of range)
kexport:
    push    esi
    push    ebx
    push    edx
    mov     esi, KERNEL_BASE
    mov     eax, [esi + 0x3C]
    mov     ebx, [esi + eax + 0x78]
    add     ebx, esi
    sub     ecx, [ebx + 0x10]
    xor     eax, eax
    cmp     ecx, [ebx + 0x14]
    jae     .x
    mov     edx, [ebx + 0x1C]
    add     edx, esi
    mov     eax, [edx + ecx*4]
    add     eax, esi
.x: pop     edx
    pop     ebx
    pop     esi
    ret

; Append CR LF at EDI.
crlf:
    mov     ax, 0x0A0D
    stosw
    ret

; one "name=value" pair: ESI name, EAX value (hex)
put_kv:
    call    str_copy
    call    put_hex8_a
    ret

; Crash log section: current mode, MSAA, buffer count, pool and other mod
; state as name=value pairs.
put_mod_state:
    mov     esi, .ms_state
    call    str_copy
    mov     esi, s_k_mode
    mov     eax, [g_res_cur]
    call    put_kv
    mov     esi, s_k_ms
    mov     eax, [g_cur_ms]
    call    put_kv
    mov     esi, s_k_seam                 ; SEAM on (1) / off (0)
    movzx   eax, byte [OCC_g_seam_on]
    call    put_kv
    mov     esi, s_k_bb
    mov     eax, [g_cur_bbcount]
    call    put_kv
    mov     esi, s_k_phys
    mov     eax, [g_cur_physW]
    shl     eax, 16
    or      eax, [g_cur_physH]
    call    put_kv
    mov     esi, s_k_pool
    mov     eax, [g_fbpool_bump]
    sub     eax, [g_fbpool_base]
    call    put_kv
    mov     esi, s_k_live
    mov     eax, [g_fbpool_live]
    call    put_kv
    mov     esi, s_k_kern
    mov     eax, [g_fbpool_kernel]
    call    put_kv
    call    crlf
    mov     esi, s_k_resolve
    mov     eax, [g_resolve_va]
    call    put_kv
    mov     esi, s_k_resolves
    mov     eax, [g_resolve_count]
    call    put_kv
    mov     esi, s_k_map
    movzx   eax, word [MAP_TYPE_ADDR]
    call    put_kv
    mov     esi, s_k_frame
    mov     eax, [0x1F8C70]
    call    put_kv
    mov     esi, s_k_switches
    mov     eax, [g_res_switches]
    call    put_kv
    mov     esi, s_k_hr
    mov     eax, [g_res_last_hr]
    call    put_kv
    mov     esi, s_k_loading
    mov     eax, [g_loading_override]
    call    put_kv
    call    crlf
    ret

.ms_state: db 'mod state:', 13, 10, 0                ; local to put_mod_state: no new global asm label (D-arch-129)
s_k_mode:    db 'mode=', 0
s_k_ms:      db ' ms=', 0
s_k_seam:    db ' geaa=', 0
s_k_bb:      db ' bb=', 0
s_k_phys:    db ' physWH=', 0
s_k_pool:    db ' pool_used=', 0
s_k_live:    db ' live=', 0
s_k_kern:    db ' kern_allocs=', 0
s_k_resolve: db 'resolve_va=', 0
s_k_resolves: db ' resolves=', 0
s_k_map:     db ' map_type=', 0
s_k_frame:   db ' frame=', 0
s_k_switches: db ' switches=', 0
s_k_hr:      db ' last_hr=', 0
s_k_loading: db ' loading=', 0
; ---------------------------------------------------------------------------
; files: D:\bugs\<prefix>NNNN folders
; ---------------------------------------------------------------------------
; -> pt_dir = \??\D:\bugs\NNNN created, g_pt_num; CF=1 on failure.
; ss_bug_new (shotfs.c) scans D:\bugs once, numbers without probing, and makes room:
; bug_max snapshots, 700 entries, free space for the folder + the 64 MiB floor: the oldest snapshots are deleted.
; [g_pt_deleted] = snapshots deleted by this call, [OCC_ss_err] = why it failed (1 disk full, 2 limit, 3 other).
pt_new_folder:
    pushad
    mov     dword [g_pt_deleted], 0
    mov     edx, [g_res_physW]            ; screen.bmp + core.bin + state.txt and notes
    imul    edx, [g_res_physH]
    shl     edx, 2
    add     edx, 512 + PT_CORE_SIZE + 0x10000
    call    occ_xsave
    push    edx
    push    PT_CHUNK
    push    dword [g_pt_cbuf]
    call    OCC_ss_bug_new
    add     esp, 12
    call    occ_xrest
    mov     ecx, [OCC_ss_ndel]
    mov     [g_pt_deleted], ecx
    cmp     eax, -1
    je      .fail
    mov     [g_pt_num], eax
    mov     edx, eax
    inc     edx
    cmp     edx, 10000
    jb      .nw
    xor     edx, edx
.nw:mov     [g_pt_next], edx
    mov     edi, pt_dir
    mov     esi, s_pt_bugs
    call    str_copy
    mov     byte [edi], '\'
    inc     edi
    call    put_dec4_a
    mov     byte [edi], 0
    popad
    clc
    ret
.fail:
    popad
    stc
    ret

; ESI = file name -> ESI = pt_path (pt_dir \ name)
pt_file_path:
    push    edi
    push    esi
    mov     edi, pt_path
    mov     esi, pt_dir
    call    str_copy
    mov     byte [edi], '\'
    inc     edi
    pop     esi
    call    str_copy
    mov     byte [edi], 0
    mov     esi, pt_path
    pop     edi
    ret

; EAX = handle, ESI = buffer, ECX = length -> EAX = bytes written (0 on error).
pt_fwrite:
    pushad
    cld
    push    ecx
    push    esi
    push    eax
    call    OCC_pt_fwrite_c
    add     esp, 12
    mov     [esp + 28], eax
    popad
    ret

; ESI = path, EDX = buffer, ECX = length (overwrite) -> CF=1 if the file could not be written in full
pt_write:
    pushad
    mov     [g_pt_wbuf], edx
    mov     [g_pt_wlen], ecx
    mov     eax, GENERIC_WRITE_SYNC
    mov     ecx, FILE_OVERWRITE_IF
    mov     edx, OPT_FILE
    mov     ebx, 0x80
    call    f_open
    test    eax, eax
    jz      .f
    mov     esi, [g_pt_wbuf]
    mov     ecx, [g_pt_wlen]
    mov     ebx, eax
    call    pt_fwrite
    xchg    eax, ebx
    call    f_close
    cmp     ebx, [g_pt_wlen]
    jne     .f
    popad
    clc
    ret
.f: inc     dword [g_pt_wfail]
    popad
    stc
    ret

; ---------------------------------------------------------------------------
; state text: EDI = buffer -> EDI = end. Header (build tag), game state (playtest.c), mod settings,
; mod state + event ring (70_crash.asm). Clobbers EAX ECX EDX ESI.
; ---------------------------------------------------------------------------
pt_state_build:
    push    ebx
    mov     [g_pt_sb0], edi
    mov     esi, s_pt_head
    call    str_copy
    pushad
    call    occ_xsave
    push    dword [ptr_MmIsAddressValid]  ; every game pointer is checked
    push    PT_C_MAX
    push    edi
    call    OCC_pt_state_fmt
    add     esp, 12
    mov     [g_pt_tmp], eax
    call    occ_xrest
    popad
    add     edi, [g_pt_tmp]
    call    pt_put_settings
    call    put_mod_state
    sub     edi, [g_pt_sb0]               ; cap (PT_ASM_MAX is a static bound; emu_playtest measures the
    cmp     edi, PT_C_MAX + PT_ASM_MAX    ; worst case): never past it, so the notes always fit the region
    jbe     .in
    mov     edi, PT_C_MAX + PT_ASM_MAX
    inc     dword [g_pt_capped]
.in:add     edi, [g_pt_sb0]
    pop     ebx
    ret

pt_put_settings:                          ; mod menu settings, as the ini (key=list index)
    push    ebx
    mov     esi, s_pt_settings
    call    str_copy
    xor     ebx, ebx
.o: cmp     ebx, MOD_OPT_COUNT
    jae     .e
    imul    edx, ebx, OPT_SZ
    mov     esi, [mod_options + edx + 16]
    call    str_copy
    mov     al, '='
    stosb
    mov     eax, [mod_options + edx + 8]
    movzx   eax, byte [eax]
    call    put_dec_a
    mov     al, ' '
    stosb
    inc     ebx
    test    bl, 7
    jnz     .o
    call    crlf
    jmp     .o
.e: mov     esi, s_pt_shcust
    call    str_copy
    movzx   eax, word [OCC_g_shot_custom]
    call    put_dec_a
    mov     esi, s_pt_pdis
    call    str_copy
    movzx   eax, byte [g_popts_dis]
    call    put_dec_a
    call    crlf
    pop     ebx
    ret

; -> ZF=1 in gameplay: game time initialized and running or paused (the pause menu has active=0 paused=1
; and a Halo core_save there loads fine, ), not the UI map, no loading frame / override, no map change
; pending (the real request byte 0x2E369D, cleared when the game start runs; NOT 0x2E36CC, which main_map_change
; sets for any by-name load and nothing clears). core_save is only ever requested then. Clobbers EAX.
pt_in_gameplay:
    mov     eax, [0x2F8CA0]               ; game time globals: +0 initialized, +1 active, +2 paused
    test    eax, eax
    jz      .no
    cmp     byte [eax], 0
    je      .no
    cmp     byte [eax + 1], 0             ; active, or else paused (pause menu)
    jne     .run
    cmp     byte [eax + 2], 0
    je      .no
.run:
    cmp     word [MAP_TYPE_ADDR], 2       ; UI map (main menu)
    je      .no
    cmp     byte [g_pt_loading], 0        ; a loading-screen frame this frame
    jne     .no
    cmp     dword [g_loading_override], 0
    jne     .no
    cmp     byte [0x2E369D], 0            ; map change requested (main loop 0xBD5DD -> 0xBCF10)
    jne     .no
    cmp     byte [0x2E369C], 0            ; map_reset requested: held off while paused (0xBD643) and lost if a core is
    jne     .no                           ; saved meanwhile (the byte is not in the core)
    xor     eax, eax
    ret
.no:or      eax, 1
    ret

; ---------------------------------------------------------------------------
; the snapshot (screenshot action, PLAYTEST) and its per-frame tail
; ---------------------------------------------------------------------------
pt_snapshot:
    pushad
    cmp     dword [g_pt_state], 0         ; one at a time
    jne     .x
    call    pt_new_folder
    jc      .fail
    cmp     dword [g_pt_buf], 0
    je      .fail
    mov     esi, s_pt_screen
    call    pt_file_path
    mov     dword [g_pt_shot_wr], 0
    mov     dword [OCC_ss_shot_eof], 0
    mov     dword [g_pt_shooting], 1
    cld
    push    g_pt_shot_wr
    push    esi
    call    OCC_take_screenshot_to_c
    add     esp, 8
    mov     dword [g_pt_shooting], 0
    mov     [g_pt_shotok], eax
    test    eax, eax
    jz      .se0
    mov     eax, [OCC_ss_shot_eof]        ; file size of the BMP written (0: none)
    jmp     .se
.se0:
    xor     eax, eax
.se:mov     [g_pt_shot_exp], eax
    xor     eax, eax
    mov     [g_pt_bytes], eax
    mov     [g_pt_written], eax
    mov     [g_pt_chunks], eax
    mov     [g_pt_maxchunk], eax
    mov     [g_pt_core_seen], eax
    mov     [g_pt_core_ok], eax
    mov     [g_pt_core_tsc], eax
    mov     [g_pt_cpfail], eax
    mov     [g_pt_wfail], eax
    mov     edi, [g_pt_buf]
    call    pt_state_build
    mov     [g_pt_end], edi
    mov     esi, s_pt_prov                ; state.txt now: a crash during the copy still leaves it
    call    str_copy
    mov     esi, s_pt_state
    call    pt_file_path
    mov     edx, [g_pt_buf]
    mov     ecx, edi
    sub     ecx, edx
    call    pt_write
    call    pt_in_gameplay
    jnz     .nocore
    mov     dword [g_pt_wait], PT_WAIT_FRAMES
    mov     byte [0x2E36B5], 1            ; Halo's core_save, next main-loop pass (game thread)
    mov     dword [g_pt_state], 1
    mov     esi, s_pt_n_saving
    cmp     dword [g_pt_deleted], 0
    je      .nsd
    mov     esi, s_pt_n_savingd           ; the oldest snapshot(s) were deleted to make room
.nsd:
    mov     eax, 60000
    call    pt_notice
    jmp     .x
.nocore:
    mov     dword [g_pt_corest], s_core_notgame
    call    pt_finish
    jmp     .x
.fail:
    mov     dword [g_pt_num], -1
    mov     esi, s_pt_n_failed
    mov     ecx, [OCC_ss_err]
    cmp     ecx, 1
    jne     .nf
    mov     esi, s_pt_n_full              ; nothing deletable and still no room
    jmp     .sh
.nf:cmp     ecx, 2
    jne     .sh
    mov     esi, s_pt_n_limit
.sh:mov     eax, 4000
    call    pt_notice
.x: popad
    ret

pt_tick:                                  ; dbg_present_tick, every frame
    cmp     dword [g_pt_state], 0
    jne     .busy
    ret
.busy:
    pushad
    cmp     dword [g_pt_state], 1
    jne     .copy
    cmp     byte [0x2E36B5], 0            ; Halo clears it after core_save (or a map start does)
    je      .served
    dec     dword [g_pt_wait]
    jnz     .x
    mov     byte [0x2E36B5], 0            ; never let it fire later at a bad moment
    mov     dword [g_pt_corest], s_core_timeout
    call    pt_finish
    jmp     .x
.served:
    cmp     dword [g_pt_core_seen], 0
    jne     .ran
    mov     dword [g_pt_corest], s_core_cleared
    call    pt_finish
    jmp     .x
.ran:
    cmp     dword [g_pt_core_ok], 0       ; Halo's result (AL): 0 = nothing (or not all) written, so a
    jne     .open                         ; d:\core\core.bin there now is an older one: never copy it
    mov     dword [g_pt_corest], s_core_failed
    call    pt_finish
    jmp     .x
.open:
    cmp     dword [g_pt_cbuf], 0
    je      .nodst0
    mov     esi, s_core_src
    mov     eax, GENERIC_READ_SYNC
    mov     ecx, FILE_OPEN
    mov     edx, OPT_FILE
    mov     ebx, 0x80
    call    f_open
    test    eax, eax
    jz      .nosrc
    mov     [g_pt_src], eax
    mov     esi, s_pt_core
    call    pt_file_path
    mov     eax, GENERIC_WRITE_SYNC
    mov     ecx, FILE_OVERWRITE_IF
    mov     edx, OPT_FILE
    mov     ebx, 0x80
    call    f_open
    test    eax, eax
    jz      .nodst
    mov     [g_pt_dst], eax
    mov     dword [g_pt_state], 2         ; copy from the next frame on (this one had core_save)
    jmp     .x
.nosrc:
    mov     dword [g_pt_corest], s_core_open
    call    pt_finish
    jmp     .x
.nodst:
    mov     eax, [g_pt_src]
    call    f_close
.nodst0:
    mov     dword [g_pt_corest], s_core_dst
    call    pt_finish
    jmp     .x
.copy:                                    ; state 2: one chunk per frame
    rdtsc
    mov     [g_pt_t0], eax
    mov     eax, [g_pt_src]
    mov     esi, [g_pt_cbuf]
    mov     ecx, PT_CHUNK
    call    f_read                        ; -> EAX bytes (0 at the end)
    mov     ecx, eax
    test    ecx, ecx
    jz      .done
    add     [g_pt_bytes], ecx
    mov     eax, [g_pt_dst]
    call    pt_fwrite
    add     [g_pt_written], eax
    inc     dword [g_pt_chunks]
    cmp     eax, ecx
    je      .wok
    mov     dword [g_pt_cpfail], 1        ; short / failed write (disk full?): stop, report
    xor     ecx, ecx
.wok:
    rdtsc
    sub     eax, [g_pt_t0]
    cmp     eax, [g_pt_maxchunk]
    jbe     .nm
    mov     [g_pt_maxchunk], eax
.nm:cmp     ecx, PT_CHUNK
    jae     .x                            ; full chunk: more next frame
.done:
    mov     eax, [g_pt_src]
    call    f_close
    mov     eax, [g_pt_dst]
    call    f_close
    mov     dword [g_pt_corest], s_core_copied
    call    pt_finish
.x: popad
    ret

; snapshot notes -> state.txt, notice, idle
pt_finish:
    pushad
    mov     edi, [g_pt_end]
    mov     esi, s_pt_snap
    call    str_copy
    mov     eax, [g_pt_num]
    call    put_dec4_a
    mov     esi, s_pt_shotok
    call    str_copy
    mov     eax, [g_pt_shotok]
    call    put_dec_a
    mov     esi, s_pt_sw1
    call    str_copy
    mov     eax, [g_pt_shot_wr]
    call    put_dec_a
    mov     esi, s_pt_sw2
    call    str_copy
    mov     eax, [g_pt_shot_exp]
    call    put_dec_a
    mov     esi, s_pt_sw3
    call    str_copy
    mov     eax, [g_pt_shot_wr]
    cmp     eax, [g_pt_shot_exp]
    je      .sok
    mov     esi, s_pt_short
    call    str_copy
.sok:call   crlf
    mov     esi, [g_pt_corest]
    call    str_copy
    cmp     dword [g_pt_corest], s_core_copied
    jne     .nc
    mov     eax, [g_pt_written]
    call    put_dec_a
    mov     esi, s_pt_c0
    call    str_copy
    mov     eax, [g_pt_bytes]
    call    put_dec_a
    mov     esi, s_pt_c1
    call    str_copy
    mov     eax, [g_pt_chunks]
    call    put_dec_a
    mov     esi, s_pt_c2
    call    str_copy
    mov     eax, [g_pt_maxchunk]
    call    pt_tsc_us
    call    put_dec_a
    mov     esi, s_pt_c3
    call    str_copy
    mov     eax, [g_pt_core_tsc]
    call    pt_tsc_us
    xor     edx, edx
    mov     ecx, 1000
    div     ecx
    call    put_dec_a
    mov     esi, s_pt_c4
    call    str_copy
    mov     eax, [g_pt_written]
    cmp     eax, PT_CORE_SIZE
    jne     .inc
    cmp     eax, [g_pt_bytes]
    jne     .inc
    cmp     dword [g_pt_cpfail], 0
    je      .nc
.inc:
    mov     esi, s_pt_short
    call    str_copy
.nc:call    crlf
    mov     esi, s_pt_state
    call    pt_file_path
    mov     edx, [g_pt_buf]
    mov     ecx, edi
    sub     ecx, edx
    call    pt_write
    mov     dword [g_pt_state], 0
    mov     esi, s_pt_n_saved
    cmp     dword [g_pt_deleted], 0
    je      .nsv
    mov     esi, s_pt_n_savedd
.nsv:
    cmp     dword [g_pt_wfail], 0         ; state.txt (or the provisional one) not written in full
    jne     .wf
    mov     eax, [g_pt_shot_wr]
    cmp     eax, [g_pt_shot_exp]
    jne     .wf
    cmp     dword [g_pt_cpfail], 0
    je      .nt
.wf:mov     esi, s_pt_n_wfail
.nt:mov     eax, PT_NOTICE_MS
    call    pt_notice
    popad
    ret

pt_tsc_us:                                ; EAX TSC -> EAX us (0 if not calibrated)
    push    ecx
    push    edx
    mov     ecx, [g_tsc_per_us]
    test    ecx, ecx
    jz      .z
    xor     edx, edx
    div     ecx
    jmp     .x
.z: xor     eax, eax
.x: pop     edx
    pop     ecx
    ret

; ESI = ascii suffix, EAX = ms to show -> "BUG SNAPSHOT [NNNN]<suffix>" (utf16) until tick + EAX
pt_notice:
    pushad
    mov     ebx, eax
    mov     edx, esi
    mov     edi, pt_nbuf
    mov     esi, s_pt_n_head
    call    str_copy
    mov     eax, [g_pt_num]
    cmp     eax, 10000
    jae     .nonum
    call    put_dec4_a
.nonum:
    mov     esi, edx
    call    str_copy
    mov     byte [edi], 0
    mov     edi, g_pt_ntext
    mov     esi, pt_nbuf
    call    put_str_w
    xor     eax, eax
    stosw
    call    pt_tick_ms
    add     eax, ebx
    mov     [g_pt_nuntil], eax
    popad
    ret

pt_tick_ms:                               ; -> EAX = KeTickCount (ms)
    mov     eax, [0x1D6680]               ; kernel import slot (GetTickCount 0x13030 reads it the same way)
    mov     eax, [eax]
    ret

; -> EAX bit 0 notice showing, bit 1 build tag (game paused in a level = the pause menu). Every frame.
pt_overlay_flags:
    push    ecx
    xor     ecx, ecx
    call    pt_tick_ms
    cmp     eax, [g_pt_nuntil]
    jae     .t
    or      ecx, 1
.t: mov     eax, [0x2F8CA0]
    test    eax, eax
    jz      .x
    cmp     byte [eax + 1], 0
    je      .x
    cmp     byte [eax + 2], 0             ; paused
    je      .x
    cmp     word [MAP_TYPE_ADDR], 2
    je      .x
    or      ecx, 2
.x: mov     eax, ecx
    pop     ecx
    ret

; dbg_draw_overlay_c (UI space): notice in the middle, build tag small at the bottom left
pt_draw:
    call    pt_overlay_flags
    test    eax, eax
    jz      .r
    pushad
    pushfd
    cld
    mov     [g_pt_ovl], eax
    test    al, 1
    jz      .tag
    mov     eax, pt_cap_bounds
    cmp     dword [OCC_g_st_x1], 632
    je      .n4
    mov     eax, pt_cap_bounds_w
.n4:push    eax
    push    g_pt_ntext
    call    OCC_ov_draw_str_c
    add     esp, 8
.tag:
    test    byte [g_pt_ovl], 2
    jz      .x
    mov     eax, pt_tag_bounds
    cmp     dword [OCC_g_st_x1], 632
    je      .t4
    mov     eax, pt_tag_bounds_w
.t4:push    eax
    push    g_pt_tagtext
    call    OCC_ov_draw_str_c
    add     esp, 8
.x: popfd
    popad
.r: ret

; ---------------------------------------------------------------------------
; main-loop event hook (11_patch_table.asm, PLAYTEST): core save
; ---------------------------------------------------------------------------
pt_coresave_hook:
    push    eax
    push    edx
    rdtsc
    mov     [g_pt_cs_t0], eax
    pop     edx
    pop     eax
    push    dword [esp + 8]               ; base
    push    dword [esp + 8]               ; name
    call    0x031160
    pushad
    pushfd
    rdtsc
    sub     eax, [g_pt_cs_t0]
    mov     [g_pt_core_tsc], eax
    mov     dword [g_pt_core_seen], 1
    movzx   ecx, byte [esp + 4 + 28]      ; AL: 1 = the whole core written (0x311D3)
    mov     [g_pt_core_ok], ecx           ; v2 = ok
    call    pt_tsc_us
    popfd
    popad
    ret     8

ALIGN 4
g_pt_state:     dd 0                      ; 0 idle, 1 waiting for Halo's core_save, 2 copying core.bin
g_pt_next:      dd 0                      ; next folder number (from the scan of D:\bugs, wraps at 9999)
g_pt_deleted:   dd 0                      ; snapshots the last pt_new_folder deleted to make room
g_pt_num:       dd 0                      ; current folder number
g_pt_buf:       dd 0                      ; PT_BUF_SIZE text buffer (pool)
g_pt_cbuf:      dd 0                      ; PT_CHUNK copy buffer (pool)
g_pt_end:       dd 0
g_pt_tmp:       dd 0
g_pt_wbuf:      dd 0
g_pt_wlen:      dd 0
g_pt_wait:      dd 0
g_pt_src:       dd 0
g_pt_dst:       dd 0
g_pt_bytes:     dd 0
g_pt_chunks:    dd 0
g_pt_maxchunk:  dd 0                      ; TSC of the slowest chunk
g_pt_t0:        dd 0
g_pt_cs_t0:     dd 0
g_pt_core_seen: dd 0                      ; Halo's core_save ran since the request
g_pt_core_tsc:  dd 0                      ; ... and took this long (TSC)
g_pt_corest:    dd 0                      ; core.bin status line
g_pt_shotok:    dd 0                      ; g_shot_ok of the snapshot's screenshot
g_pt_shot_path: dd 0                      ; take_screenshot: write here instead of D:\screenshots
g_pt_nuntil:    dd 0                      ; notice shown while KeTickCount < this
g_pt_ovl:       dd 0
g_pt_written:   dd 0                      ; core.bin bytes actually written into the folder
g_pt_cpfail:    dd 0                      ; a core.bin write came back short
g_pt_core_ok:   dd 0                      ; Halo's core_save result (AL)
g_pt_wfail:     dd 0                      ; pt_write failures (state.txt)
g_pt_shot_wr:   dd 0                      ; screen.bmp bytes written / expected
g_pt_shot_exp:  dd 0
g_pt_shooting:  dd 0
g_pt_sb0:       dd 0
g_pt_capped:    dd 0
pt_asm_max_v:   dd PT_ASM_MAX             ; (tests)
pt_c_max_v:     dd PT_C_MAX
g_pt_loading:   db 0                      ; copy of g_loading_seen before loading_override_present clears it
pt_cap_bounds:   dw 220, 120, 260, 632
pt_cap_bounds_w: dw 333, 374, 387, 1056
pt_tag_bounds:   dw 452, 12, 476, 632     ; build tag (y0, x0, y1, x1), 640x480 UI space
pt_tag_bounds_w: dw 610, 16, 636, 985     ; 1138x640 layout
s_pt_shcust:    db 'screenshot_custom=', 0
s_pt_bugs:      db '\??\D:\bugs', 0
s_pt_screen:    db 'screen.bmp', 0
s_pt_state:     db 'state.txt', 0
s_pt_core:      db 'core.bin', 0
s_core_src:     db '\??\D:\core\core.bin', 0
s_pt_head:      db 'HALO HD STATE (', BUILD_TAG, ')', 13, 10, 0
s_pt_settings:  db 'settings: ', 0
s_pt_pdis:      db ' perf_disable=', 0
s_pt_snap:      db 'snapshot ', 0
s_pt_shotok:    db ': screen.bmp capture=', 0                     ; 0 none, 1 direct, 2 GPU copy
s_core_copied:  db 'core.bin: copied ', 0
s_pt_c0:        db ' bytes written (', 0
s_pt_c1:        db ' read; a full core is 3428352) in ', 0
s_pt_sw1:       db ', ', 0
s_pt_sw2:       db ' of ', 0
s_pt_sw3:       db ' bytes written', 0
s_pt_short:     db '  INCOMPLETE: short or failed write (disk full?)', 0
s_pt_prov:      db 'snapshot in progress: core.bin not finished (if this is the last line, it never finished)', 13, 10, 0
s_core_failed:  db 'core.bin: not copied (Halo', 39, 's core_save failed: D: read-only or full?)', 0
s_pt_n_wfail:   db ' WRITE FAILED (DISK FULL?)', 0
s_pt_c2:        db ' frames, slowest chunk ', 0
s_pt_c3:        db ' us; Halo core_save took ', 0
s_pt_c4:        db ' ms', 0
s_core_notgame: db 'core.bin: not saved (not in gameplay: menu, loading or map change)', 0
s_core_cleared: db 'core.bin: not saved (request cleared before Halo ran it, e.g. a map load)', 0
s_core_timeout: db 'core.bin: not saved (Halo did not run core_save in time)', 0
s_core_open:    db 'core.bin: nothing to copy (d:\core\core.bin missing: D: read-only?)', 0
s_core_dst:     db 'core.bin: could not create the copy in the bug folder', 0
s_pt_n_head:    db 'BUG SNAPSHOT ', 0
s_pt_n_saving:  db ' SAVING...', 0
s_pt_n_saved:   db ' SAVED', 0
s_pt_n_failed:  db 'FAILED (D: NOT WRITABLE?)', 0
s_pt_n_full:    db 'FAILED: DISK FULL', 0
s_pt_n_limit:   db 'FAILED: FOLDER LIMIT', 0
s_pt_n_savingd: db ' SAVING... (OLDEST DELETED)', 0
s_pt_n_savedd:  db ' SAVED (OLDEST DELETED)', 0
ALIGN 2
%ifdef DEVBUILD
g_pt_tagtext:   dw __utf16__('DEV BUILD (NOT FOR TESTERS) '), __utf16__(BUILD_TAG), 0
%else
g_pt_tagtext:   dw __utf16__('PLAYTEST BUILD '), __utf16__(BUILD_TAG), 0
%endif
g_pt_ntext:     times 64 dw 0
ALIGN 4
pt_dir:         times 64 db 0
pt_path:        times 96 db 0
pt_nbuf:        times 64 db 0
