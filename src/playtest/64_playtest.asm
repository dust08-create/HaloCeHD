; PART 4b  PLAYTEST FLAVOUR (build.py --playtest only; design docs/modules/playtest.md, )
; Bug snapshots on the screenshot button, crash capture into bug folders, last_state.txt for hangs,
; the build tag in the pause menu. Release and telem never include this file.
; ############################################################################

; ============================================================================
; BUG SNAPSHOT (the tester's screenshot button, mod menu SCREENSHOT KEYS)
; ============================================================================
; Press (dbg_present_tick, game thread, after Present):
;   D:\bugs\NNNN\ (next free number; crash folders share the counter), event BC_SNAPSHOT,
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
PT_REGION       equ 0x8000                ; text buffer regions: snapshot, last_state (async write), crash
PT_SNAP         equ 0
PT_LAST         equ PT_REGION
PT_CRASH        equ 2 * PT_REGION
PT_BUF_SIZE     equ 3 * PT_REGION
PT_C_MAX        equ 0x5000                ; the C part of the state text (playtest.c writer is bounded by it)
PT_ASM_MAX      equ 0x1800                ; header + settings + mod state + event ring (worst case ~3.2 KB: emu_playtest)
PT_NOTES_MAX    equ 0x400                 ; snapshot result lines (pt_finish / the provisional line)
%if PT_C_MAX + PT_ASM_MAX + PT_NOTES_MAX + 0x40 > PT_REGION
%error state.txt parts do not fit one PT_REGION
%endif
PT_CORE_SIZE    equ 0x345000
PT_WAIT_FRAMES  equ 600                   ; core_save request not served after this many frames -> give up
PT_NOTICE_MS    equ 2000
PT_CTX_EDI      equ 0x208             ; Xbox CONTEXT: Edi..SegSs (= CTX_EDI, 70_crash.asm)

; Boot (crash_init): buffers + the #UD gate .
pt_boot:
    pushad
    push    PT_BUF_SIZE
    call    OCC_dv_pool_alloc             ; dev memory, counted in dv_mem (dv_mem.c)
    mov     [g_pt_buf], eax
    push    PT_CHUNK
    call    OCC_dv_pool_alloc             ; dev memory, counted in dv_mem (dv_mem.c)
    mov     [g_pt_cbuf], eax
    call    occ_xsave
    call    OCC_ss_boot                   ; the number bitmaps (the crash path must not allocate)
    call    occ_xrest
    mov     ecx, 198                      ; NtFlushBuffersFile (crash path: data on disk before the screenshot)
    call    kexport
    mov     [ptr_NtFlushBuffersFile], eax
    call    pt_idt_hook
    popad
    ret

; ---------------------------------------------------------------------------
; an invalid-instruction fault (#UD, vector 6) is handled by the mod's own IDT gate first.
; The stock path (kernel trap 6 -> exception dispatch -> XAPI thread SEH frame 0x12B4B ->
; UnhandledExceptionFilter 0x129B8 -> [0x2F9B5C] crash_filter) left no log on HW; the gate does
; not depend on it: it builds an EXCEPTION_RECORD / CONTEXT from the trap frame, re-enables
; interrupts if the faulting code had them (the disk driver needs them), runs crash_filter (which
; writes the crash folder and sets g_in_crash), then jumps to the kernel's own handler with registers,
; flags and the trap frame as at entry, so what happens next is unchanged (the XAPI filter sees
; g_in_crash and returns). Playtest builds only.
; Cost: none until a #UD (one IDT entry rewritten at boot).
; ---------------------------------------------------------------------------
pt_idt_hook:
    HOOK_ENTER pt_idt_hook
    pushad
    sidt    [pt_idtr]
    mov     ebx, [pt_idtr + 2]
    test    ebx, ebx
    jz      .x
    add     ebx, 6 * 8                    ; (#UD)
    movzx   eax, word [ebx + 6]
    shl     eax, 16
    mov     ax, [ebx]
    test    eax, eax
    jz      .x
%ifdef PTAGENT                            ; (plain playtest never relaunches: its bytes stay as on main)
    cmp     eax, pt_ud_trap               ; already ours (a relaunched image): never record ourselves
    je      .x                            ; as the kernel's handler (pt_ud_trap would chain to itself)
%endif
    mov     [g_pt_ud_orig], eax
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF               ; CR0.WP off (as the PATCH table)
    mov     cr0, eax
    mov     eax, pt_ud_trap
    mov     [ebx], ax                     ; offset 15..0
    shr     eax, 16
    mov     [ebx + 6], ax                 ; offset 31..16 (selector / type unchanged)
    pop     eax
    mov     cr0, eax
    popfd
.x: popad
    HOOK_EXIT pt_idt_hook
    ret

%ifdef PTAGENT
; telem_kexec (PTAGENT): put the kernel's #UD entry back before the warm reboot. Registers clobbered (kexec never returns).
pt_idt_restore:
    mov     edx, [g_pt_ud_orig]
    test    edx, edx
    jz      .x
    sidt    [pt_idtr]
    mov     ebx, [pt_idtr + 2]
    test    ebx, ebx
    jz      .x
    add     ebx, 6 * 8
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    mov     [ebx], dx
    shr     edx, 16
    mov     [ebx + 6], dx
    pop     eax
    mov     cr0, eax
    mov     dword [g_pt_ud_orig], 0
.x: ret
%endif

; #UD gate. Same privilege (everything runs in ring 0): no stack switch, frame = EIP CS EFLAGS.
pt_ud_trap:
    pushfd                                ; the flags the kernel handler must see (DF / IF as at entry)
    cmp     dword [g_in_crash], 0
    jne     .chain
    pushad                                ; edi esi ebp esp' ebx edx ecx eax | flags | eip cs efl
    cld                                   ; (the faulting code may have had DF set; the log uses stos)
    mov     dword [pt_ud_ctx], 0x10003    ; CONTEXT_CONTROL | CONTEXT_INTEGER
    mov     eax, [esp]
    mov     [pt_ud_ctx + PT_CTX_EDI], eax
    mov     eax, [esp + 4]
    mov     [pt_ud_ctx + PT_CTX_EDI + 4], eax        ; esi
    mov     eax, [esp + 16]
    mov     [pt_ud_ctx + PT_CTX_EDI + 8], eax        ; ebx
    mov     eax, [esp + 20]
    mov     [pt_ud_ctx + PT_CTX_EDI + 12], eax       ; edx
    mov     eax, [esp + 24]
    mov     [pt_ud_ctx + PT_CTX_EDI + 16], eax       ; ecx
    mov     eax, [esp + 28]
    mov     [pt_ud_ctx + PT_CTX_EDI + 20], eax       ; eax
    mov     eax, [esp + 8]
    mov     [pt_ud_ctx + PT_CTX_EDI + 24], eax       ; ebp
    mov     eax, [esp + 36]
    mov     [pt_ud_ctx + PT_CTX_EDI + 28], eax       ; eip
    mov     [pt_ud_rec + 0x0C], eax               ; ExceptionAddress
    mov     eax, [esp + 40]
    mov     [pt_ud_ctx + PT_CTX_EDI + 32], eax       ; cs
    mov     eax, [esp + 44]
    mov     [pt_ud_ctx + PT_CTX_EDI + 36], eax       ; eflags
    lea     eax, [esp + 48]
    mov     [pt_ud_ctx + PT_CTX_EDI + 40], eax       ; esp at the fault
    mov     eax, ss
    mov     [pt_ud_ctx + PT_CTX_EDI + 44], eax
    mov     dword [pt_ud_rec], 0xC000001D         ; STATUS_ILLEGAL_INSTRUCTION
    test    dword [esp + 44], 0x200               ; faulting code had interrupts on -> on for the file I/O
    jz      .noi
    sti
.noi:
    push    pt_ud_ptrs
    call    crash_filter                          ; stdcall
    cli
    popad
.chain:
    popfd                                 ; registers, flags and the trap frame exactly as at entry
    jmp     [g_pt_ud_orig]

; ---------------------------------------------------------------------------
; files: D:\bugs\<prefix>NNNN folders
; ---------------------------------------------------------------------------
pt_mkbugs:                                ; D:\bugs (create if missing)
    pushad
    mov     esi, s_pt_bugs
    mov     eax, 0x00100001               ; FILE_LIST_DIRECTORY | SYNCHRONIZE
    mov     ecx, FILE_OPEN_IF
    mov     edx, OPT_DIR
    mov     ebx, 0x10
    call    f_open
    call    f_close
    popad
    ret

; EBX = prefix ('' / 'crash_') -> pt_dir = \??\D:\bugs\<prefix>NNNN created, g_pt_num; CF=1 on failure.
; ss_bug_new (shotfs.c) scans D:\bugs once, numbers without probing, and for a snapshot (not a crash folder) makes room:
; bug_max snapshots, 700 entries, free space for the folder + the 64 MiB floor: the oldest snapshots are deleted (never a
; crash_NNNN folder). [g_pt_deleted] = snapshots deleted by this call, [OCC_ss_err] = why it failed (1 disk full, 2 limit, 3 other).
pt_new_folder:
    pushad
    mov     dword [g_pt_deleted], 0
    xor     ecx, ecx
    xor     edx, edx
    cmp     ebx, s_empty
    je      .snap
    mov     ecx, 1                        ; a crash folder only needs a name: the text goes first, the screenshot checks the space itself
    jmp     .go
.snap:
    mov     edx, [g_res_physW]            ; screen.bmp + core.bin + state.txt and notes
    imul    edx, [g_res_physH]
    shl     edx, 2
    add     edx, 54 + PT_CORE_SIZE + 0x10000
.go:
    call    occ_xsave
    push    edx
    push    ecx
    push    PT_CHUNK
    push    dword [g_pt_cbuf]
    call    OCC_ss_bug_new
    add     esp, 16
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
    mov     esi, ebx
    call    str_copy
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

; EAX = handle, ESI = buffer, ECX = length -> EAX = bytes written (0 on an error status). Checked
; version of f_write (which release keeps as is).
pt_fwrite:
    pushad
    mov     dword [f_iosb + 4], 0
    push    0
    push    ecx
    push    esi
    push    f_iosb
    push    0
    push    0
    push    0
    push    eax
    call    [ptr_NtWriteFile]
    test    eax, eax
    jns     .ok
    mov     dword [f_iosb + 4], 0
.ok:mov     eax, [f_iosb + 4]
    mov     [esp + 28], eax
    popad
    ret

; EAX = handle: NtFlushBuffersFile (file data + its metadata to the disk). All registers kept.
pt_flush:
    pushad
    mov     ecx, [ptr_NtFlushBuffersFile]
    test    ecx, ecx
    jz      .x
    push    pt_flush_iosb
    push    eax
    call    ecx
.x: popad
    ret

; take_screenshot's writes (PLAYTEST): checked, bytes summed into g_pt_shot_wr. All registers kept.
pt_fwrite_acc:
    pushad
    call    pt_fwrite
    add     [g_pt_shot_wr], eax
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
    cmp     dword [g_pt_flush], 0         ; crash path: flush before closing
    je      .nf
    call    pt_flush
.nf:call    f_close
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
    push    dword [ptr_MmIsAddressValid]  ; every game pointer is checked (also runs in the crash filter)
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
    call    put_breadcrumbs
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
.e: mov     esi, k_shot_custom
    call    str_copy
    mov     al, '='
    stosb
    movzx   eax, word [g_shot_custom]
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
    cmp     dword [g_pt_test_crash], 0
    je      .snap
    call    pt_test_crash                 ; ini pt_test_crash: HW crash test (may not return)
.snap:
    mov     ebx, s_empty
    call    pt_new_folder
    jc      .fail
    cmp     dword [g_pt_buf], 0
    je      .fail
    mov     eax, BC_SNAPSHOT
    mov     edx, [g_pt_num]
    xor     ecx, ecx
    call    bc_add
    mov     esi, s_pt_screen
    call    pt_file_path
    mov     [g_pt_shot_path], esi         ; take_screenshot writes screen.bmp there
    mov     dword [g_shot_ok], 0
    mov     dword [g_pt_shot_wr], 0
    mov     dword [bmp_hdr + 2], 0
    mov     dword [g_pt_shooting], 1
    call    take_screenshot
    mov     dword [g_pt_shooting], 0
    mov     dword [g_pt_shot_path], 0
    mov     eax, [g_shot_ok]
    mov     [g_pt_shotok], eax
    mov     eax, [bmp_hdr + 2]            ; file size of the BMP written (0: none)
    cmp     dword [g_shot_ok], 0
    jne     .se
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
    cmp     byte [0x2E36B5], 0            ; a core_save is already pending (the rolling snapshot's, #681): its hook would swallow this one
    jne     .corebusy
    cmp     byte [0x2E36B6], 0
    jne     .corebusy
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
.corebusy:
    mov     dword [g_pt_corest], s_core_busy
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

; dbg_draw_overlay (UI space): notice in the middle, build tag small at the bottom left
pt_draw:
    call    pt_overlay_flags
    test    eax, eax
    jz      .r
    pushad
    pushfd
    mov     [g_pt_ovl], eax
    test    al, 1
    jz      .tag
    mov     dword [st_draw_text], g_pt_ntext
    mov     dword [st_draw_bounds], st_cap_bounds
    cmp     dword [g_st_x1], 632
    je      .n4
    mov     dword [st_draw_bounds], st_cap_bounds_w
.n4:call    dbg_draw_overlay.draw
.tag:
    test    byte [g_pt_ovl], 2
    jz      .x
    mov     dword [st_draw_text], g_pt_tagtext
    mov     dword [st_draw_bounds], pt_tag_bounds
    cmp     dword [g_st_x1], 632
    je      .t4
    mov     dword [st_draw_bounds], pt_tag_bounds_w
.t4:call    dbg_draw_overlay.draw
.x: popfd
    popad
.r: ret

; ---------------------------------------------------------------------------
; main-loop event hooks (11_patch_table.asm, PLAYTEST): checkpoints, reverts, core save / load
; ---------------------------------------------------------------------------
pt_ckpt_hook:
    HOOK_ENTER pt_ckpt_hook
    call    0x031250
    pushad
    pushfd
    movzx   edx, al
    xor     ecx, ecx
    mov     eax, BC_CHECKPOINT
    call    bc_add
    xor     eax, eax                      ; no open here (the map load opened it)
    call    pt_last_state
    popfd
    popad
    HOOK_EXIT pt_ckpt_hook
    ret

pt_revert_hook:
    HOOK_ENTER pt_revert_hook
    call    0x031AA0
    pushad
    pushfd
    xor     edx, edx
    xor     ecx, ecx
    mov     eax, BC_REVERT
    call    bc_add
    popfd
    popad
    HOOK_EXIT pt_revert_hook
    ret

pt_coresave_hook:
    HOOK_ENTER pt_coresave_hook
    push    eax
    push    edx
    rdtsc
    mov     [g_pt_cs_t0], eax
    pop     edx
    pop     eax
    push    dword [esp + 8]               ; base
    push    dword [esp + 8]               ; name
    call    dw_cs_hook                    ; core_save_file 0x031160 unless the rolling snapshot (#681) asked for this one (then a RAM copy, no D: write)
    pushad
    pushfd
    rdtsc
    sub     eax, [g_pt_cs_t0]
    mov     [g_pt_core_tsc], eax
    mov     dword [g_pt_core_seen], 1
    movzx   ecx, byte [esp + 4 + 28]      ; AL: 1 = the whole core written (0x311D3)
    mov     [g_pt_core_ok], ecx           ; v2 = ok
    call    pt_tsc_us
    mov     edx, eax                      ; v1 = us
    mov     eax, BC_CORE_SAVE
    call    bc_add
    popfd
    popad
    HOOK_EXIT pt_coresave_hook
    ret     8

pt_coreload_hook:
    HOOK_ENTER pt_coreload_hook
    call    0x031A10
    inc     dword [OCC_hg_coreld]         ; a core load counts toward the boot guard's healthy mark (PLAYTEST implies HANGG)
    pushad
    pushfd
    movzx   edx, al
    xor     ecx, ecx
    mov     eax, BC_CORE_LOAD
    call    bc_add
    popfd
    popad
    HOOK_EXIT pt_coreload_hook
    ret

; D:\bugs\last_state.txt (design item 4: a hang leaves the last known state). Map loads + checkpoints.
; Owner rule: the checkpoint refresh must not hitch. So: the file is opened once (EAX=1: map loads only,
; which are hitches anyway) for ASYNCHRONOUS I/O and stays open; each refresh formats the text (CPU only,
; measured in emu_playtest), pads it to a fixed PT_REGION bytes (no truncation needed) and queues one
; NtWriteFile at offset 0 without waiting. A refresh while the previous write is still pending is skipped.
; The time spent inside NtWriteFile is kept (worst, us) and printed in state.txt for the HW check.
pt_last_state:
    pushad
    mov     ebx, eax
    mov     edi, [g_pt_buf]
    test    edi, edi
    jz      .x
    cmp     dword [pt_ls_iosb], 0x103     ; STATUS_PENDING: the previous write is still in flight
    je      .busy
    cmp     dword [g_pt_ls_h], 0
    jne     .have
    test    ebx, ebx
    jz      .x
    call    pt_mkbugs
    mov     esi, s_pt_last
    mov     eax, GENERIC_WRITE_SYNC
    mov     ecx, FILE_OVERWRITE_IF
    mov     edx, 0x40                     ; FILE_NON_DIRECTORY_FILE, no FILE_SYNCHRONOUS_IO_*: asynchronous
    mov     ebx, 0x80
    call    f_open
    test    eax, eax
    jz      .x
    mov     [g_pt_ls_h], eax
.have:
    add     edi, PT_LAST
    mov     ebx, edi                      ; (pt_state_build keeps EBX)
    call    pt_state_build
    mov     esi, s_pt_lsw
    call    str_copy
    mov     eax, [g_pt_ls_us]
    call    put_dec_a
    mov     esi, s_pt_lsk
    call    str_copy
    mov     eax, [g_pt_ls_skip]
    call    put_dec_a
    call    crlf
    lea     ecx, [ebx + PT_REGION - 2]    ; pad with spaces to the fixed size, CR LF last
    sub     ecx, edi
    mov     al, ' '
    rep     stosb
    call    crlf
    mov     dword [pt_ls_iosb], 0x103
    rdtsc
    mov     [g_pt_t1], eax
    push    pt_ls_off                     ; ByteOffset 0 (asynchronous handle: required)
    push    PT_REGION
    push    ebx                           ; the text (EBX = region start)
    push    pt_ls_iosb
    push    0
    push    0
    push    0
    push    dword [g_pt_ls_h]
    call    [ptr_NtWriteFile]
    mov     ebx, eax
    rdtsc
    sub     eax, [g_pt_t1]
    call    pt_tsc_us
    cmp     eax, [g_pt_ls_us]
    jbe     .m
    mov     [g_pt_ls_us], eax
.m: test    ebx, ebx
    jns     .x                            ; pending (0x103) or done: the I/O manager fills pt_ls_iosb
    mov     [pt_ls_iosb], ebx             ; refused: not pending
    inc     dword [g_pt_ls_fail]
    jmp     .x
.busy:
    inc     dword [g_pt_ls_skip]
.x: popad
    ret

; crash_filter (PLAYTEST): EDI = end of the crash text in g_crash_buf -> D:\bugs\crash_NNNN\crash.txt
; + state.txt. CF=1 if no folder could be made (the caller then writes D:\crash.log as before).
pt_crash_write:
    pushad
    mov     dword [g_pt_flush], 1         ; crash.txt / state.txt flushed: a hang in the screenshot can't lose them
    mov     ebx, s_pt_crashpfx
    call    pt_new_folder
    jc      .fail
    mov     esi, s_pt_crash
    call    pt_file_path
    mov     edx, [g_crash_buf]
    mov     ecx, edi
    sub     ecx, edx
    call    pt_write
    mov     edi, [g_pt_buf]
    test    edi, edi
    jz      .ok
    add     edi, PT_CRASH
    call    pt_state_build
    mov     esi, s_pt_state
    call    pt_file_path
    mov     edx, [g_pt_buf]
    add     edx, PT_CRASH
    mov     ecx, edi
    sub     ecx, edx
    call    pt_write
.ok:mov     dword [g_pt_flush], 0
    call    pt_crash_shot                 ; last: best effort
    popad
    clc
    ret
.fail:
    mov     dword [g_pt_flush], 0
    popad
    stc
    ret

; Last-frame screenshot of a crash (design: best effort), after crash.txt and state.txt are written AND
; flushed (NtFlushBuffersFile in pt_write, g_pt_flush), so the worst case (it hangs: a D3D call has no
; timeout) loses nothing: the console stops after a crash anyway. Skipped when re-entering
; the D3D device is not reasonable: fault inside D3D / D3DX (0x180E40-0x192C7C) or the kernel (>= 2 GB),
; interrupts off at the fault (the GPU wait needs them), or a crash inside our own screenshot. The GPU
; waits (gpu_idle) give up after 0.5 s in the crash path (60_debug_tools.asm, PLAYTEST).
pt_crash_shot:
    mov     eax, [g_cr_rec]
    mov     eax, [eax + 0x0C]             ; fault address
    cmp     eax, 0x180E40
    jb      .k
    cmp     eax, 0x192C7C
    jb      .skip
.k: cmp     eax, 0x80000000
    jae     .skip
    mov     eax, [g_cr_ctx]
    test    dword [eax + PT_CTX_EDI + 36], 0x200
    jz      .skip
    cmp     dword [g_pt_shooting], 0
    jne     .skip
    mov     eax, [g_res_physW]            ; not enough free space for it: only the screenshot is skipped (the text is written)
    imul    eax, [g_res_physH]
    shl     eax, 2
    add     eax, 0x1000
    call    occ_xsave
    push    0x04000000                    ; The 64 MiB floor (O3) also applies to crash screenshots
    push    eax
    call    OCC_ss_space
    add     esp, 8
    call    occ_xrest
    test    eax, eax
    jz      .skip
    mov     dword [g_pt_shooting], 1
    mov     esi, s_pt_screen
    call    pt_file_path
    mov     [g_pt_shot_path], esi
    mov     dword [g_shot_ok], 0
    call    take_screenshot
    mov     dword [g_pt_shot_path], 0
    mov     dword [g_pt_shooting], 0
    ret
.skip:
    inc     dword [g_pt_crshot_skip]
    ret

; ini pt_test_crash=N (ini only; HW checklist 3 + probe): the snapshot button crashes on purpose.
;   1 access violation (read [4]), 2 ud2 (#UD), 3 the instruction: movd xmm0,eax (SSE2). A Pentium III
;   either raises #UD for it or (prefix 66 ignored) runs it as MMX movd mm0,eax: then it returns, emms
;   restores the x87 tags and event TEST_CRASH 3/0 ('no fault') goes into the snapshot that follows.
pt_test_crash:
    mov     eax, [g_pt_test_crash]
    cmp     eax, 1
    jne     .t2
    mov     eax, [dword 4]
.t2:cmp     eax, 2
    jne     .t3
    ud2
.t3:cmp     eax, 3
    jne     .r
    movups  [pt_xmm0], xmm0
    mov     eax, 0x3F800000
    db      0x66, 0x0F, 0x6E, 0xC0        ; the SSE2 movd above, as raw bytes on purpose (check_isa skips it)
    emms
    movups  xmm0, [pt_xmm0]
    mov     eax, BC_TESTCRASH
    mov     edx, 3
    xor     ecx, ecx
    call    bc_add
.r: ret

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
g_pt_test_crash: dd 0                     ; ini pt_test_crash
g_pt_ud_orig:   dd 0                      ; kernel's #UD handler
g_pt_written:   dd 0                      ; core.bin bytes actually written into the folder
g_pt_cpfail:    dd 0                      ; a core.bin write came back short
g_pt_core_ok:   dd 0                      ; Halo's core_save result (AL)
g_pt_wfail:     dd 0                      ; pt_write failures (state.txt)
g_pt_shot_wr:   dd 0                      ; screen.bmp bytes written / expected
g_pt_shot_exp:  dd 0
g_pt_shooting:  dd 0
g_pt_crshot_skip: dd 0
g_pt_sb0:       dd 0
g_pt_capped:    dd 0
g_pt_t1:        dd 0
g_pt_ls_h:      dd 0                      ; last_state.txt (asynchronous handle, open for the session)
g_pt_ls_us:     dd 0                      ; worst time inside its NtWriteFile (us)
g_pt_ls_skip:   dd 0
g_pt_ls_fail:   dd 0
g_pt_idle_t0:   dd 0
g_pt_flush:     dd 0                      ; pt_write flushes before closing (crash path)
ptr_NtFlushBuffersFile: dd 0              ; kernel ordinal 198
    FR_GUARD_BEGIN pt_flush_iosb
pt_flush_iosb:  dd 0, 0
    FR_GUARD_END pt_flush_iosb
g_pt_idle_to:   dd 0                      ; gpu_idle gave up (crash path)
    FR_GUARD_BEGIN pt_ls_iosb
pt_ls_iosb:     dd 0, 0
    FR_GUARD_END pt_ls_iosb
    FR_GUARD_BEGIN pt_ls_off
pt_ls_off:      dd 0, 0
    FR_GUARD_END pt_ls_off
pt_asm_max_v:   dd PT_ASM_MAX             ; (tests)
pt_c_max_v:     dd PT_C_MAX
g_pt_loading:   db 0                      ; copy of g_loading_seen before loading_override_present clears it
ALIGN 4
pt_idtr:        dw 0
                dd 0
ALIGN 4
    FR_GUARD_BEGIN pt_ud_ptrs
pt_ud_ptrs:     dd pt_ud_rec, pt_ud_ctx
    FR_GUARD_END pt_ud_ptrs
    FR_GUARD_BEGIN pt_ud_rec
pt_ud_rec:      times 0x50 db 0
    FR_GUARD_END pt_ud_rec
    FR_GUARD_BEGIN pt_ud_ctx
pt_ud_ctx:      times 0x240 db 0
    FR_GUARD_END pt_ud_ctx
ALIGN 16
    FR_GUARD_BEGIN pt_xmm0
pt_xmm0:        times 16 db 0
    FR_GUARD_END pt_xmm0
    FR_GUARD_BEGIN pt_tag_bounds
pt_tag_bounds:   dw 452, 12, 476, 632     ; build tag (y0, x0, y1, x1), 640x480 UI space
    FR_GUARD_END pt_tag_bounds
    FR_GUARD_BEGIN pt_tag_bounds_w
pt_tag_bounds_w: dw 610, 16, 636, 985     ; 1138x640 layout
    FR_GUARD_END pt_tag_bounds_w
s_empty:        db 0
s_pt_bugs:      db '\??\D:\bugs', 0
s_pt_crashpfx:  db 'crash_', 0
s_pt_screen:    db 'screen.bmp', 0
s_pt_state:     db 'state.txt', 0
s_pt_crash:     db 'crash.txt', 0
s_pt_core:      db 'core.bin', 0
s_pt_last:      db '\??\D:\bugs\last_state.txt', 0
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
s_pt_lsw:       db 'last_state.txt write: worst ', 0
s_pt_lsk:       db ' us in NtWriteFile, skipped (write pending) ', 0
s_pt_n_wfail:   db ' WRITE FAILED (DISK FULL?)', 0
s_pt_c2:        db ' frames, slowest chunk ', 0
s_pt_c3:        db ' us; Halo core_save took ', 0
s_pt_c4:        db ' ms', 0
s_core_notgame: db 'core.bin: not saved (not in gameplay: menu, loading or map change)', 0
s_core_busy:    db 'core.bin: not saved (another core save or load is pending; try again)', 0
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
    FR_GUARD_BEGIN k_pt_test_crash
k_pt_test_crash: db 'pt_test_crash', 0
    FR_GUARD_END k_pt_test_crash
ALIGN 2
%ifdef PTAGENT
    FR_GUARD_BEGIN g_pt_tagtext
g_pt_tagtext:   dw __utf16__('PLAYTEST+AGENT (NOT FOR TESTERS) '), __utf16__(BUILD_TAG), 0   ;
    FR_GUARD_END g_pt_tagtext
%else
    FR_GUARD_BEGIN g_pt_tagtext
g_pt_tagtext:   dw __utf16__('PLAYTEST BUILD '), __utf16__(BUILD_TAG), 0
    FR_GUARD_END g_pt_tagtext
%endif
    FR_GUARD_BEGIN g_pt_ntext
g_pt_ntext:     times 64 dw 0
    FR_GUARD_END g_pt_ntext
ALIGN 4
    FR_GUARD_BEGIN pt_dir
pt_dir:         times 64 db 0
    FR_GUARD_END pt_dir
    FR_GUARD_BEGIN pt_path
pt_path:        times 96 db 0
    FR_GUARD_END pt_path
    FR_GUARD_BEGIN pt_nbuf
pt_nbuf:        times 64 db 0
    FR_GUARD_END pt_nbuf
