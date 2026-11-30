; PART 5  CRASH LOG
; Exception filter + breadcrumbs. Zero cost until something crashes.
; ############################################################################

; ============================================================================
; CRASH LOG
; ============================================================================
; Retail Halo never installs a top-level exception filter (XAPI's
; g_XapiCurrentTopLevelFilter @0x2F9B5C is never written), so an exception in
; the game thread just ends in a frozen console. crash_init points it at
; crash_filter, which writes D:\crash.log (exception record, registers, raw
; CONTEXT, stack, code bytes, mod state, recent mod events) and then returns
; EXCEPTION_CONTINUE_SEARCH (same end result as before: the console stops).
; No cost while nothing crashes.
; Breadcrumbs: bc_add records mod events (mode switches, D3D reset results,
; map loads, MSAA resolve setup, ...) in a 32-entry ring that goes into the
; crash log. ini key debug_log=1 (ini only, not in the menu) also writes the
; ring to D:\debug.log after every event - for hangs (GPU lock-ups raise no
; exception). Costs one small file write per mode switch / map load.
; Xbox CONTEXT: ContextFlags, FLOATING_SAVE_AREA (0x204), then
; Edi Esi Ebx Edx Ecx Eax Ebp Eip SegCs EFlags Esp SegSs  (@0x208..0x234)
; ============================================================================
%define XAPI_TOP_FILTER     0x2F9B5C
%define CRASH_BUF_SIZE      0x4000
%define CTX_EDI             0x208
%define BC_COUNT            32

BC_SWITCH_BEGIN equ 1                     ; v1 = mode, v2 = MSAA type
BC_SWITCH_END   equ 2                     ; v1 = mode, v2 = InitFB hr
BC_MAPLOAD      equ 3                     ; v1 = map type, v2 = requested mode
BC_RESOLVE      equ 4                     ; v1 = resolve va, v2 = MSAA type
BC_LOADING      equ 5                     ; v1 = 1 start / 0 end
BC_SHOT         equ 6                     ; v1 = shot number, v2 = ok
%ifdef PLAYTEST
BC_CHECKPOINT   equ 7                     ; (playtest): v1 = checkpoint saved (AL)
BC_REVERT       equ 8                     ; revert to the checkpoint
BC_CORE_SAVE    equ 9                     ; v1 = us Halo's core_save took
BC_CORE_LOAD    equ 10                    ; v1 = AL
BC_SNAPSHOT     equ 11                    ; v1 = bug snapshot number
BC_TESTCRASH    equ 12                    ; v1 = pt_test_crash mode that returned (no fault)
BC_FSSKIP       equ 13                    ; no crash.log written (a file call was in flight / the fault was in the kernel); v1 = EIP, v2 = busy
BC_DMAP         equ 14                    ; D: check at init; v1 = state (1 usable, 2 remapped to the XBE folder, 3 unusable), v2 = NTSTATUS of the first failing open
BC_INI          equ 15                    ; ini load; v1 = fx_ini_state (0 none, 1 ok, 2 partial), v2 = NTSTATUS of the open (0 = opened)
BC_NAMES        equ 16
%else
BC_FSSKIP       equ 7
BC_DMAP         equ 8
BC_INI          equ 9
%ifdef FLIGHTREC
BC_T163         equ 10                    ; trap capture; v1 = kind (1 OOR 2 BSP 4 CLUSTER 8 BSP_UNREADABLE), v2 = cluster after the guard
BC_NAMES        equ 11
%else
BC_NAMES        equ 10
%endif
%endif
DEBUG_LOG_SIZE  equ CRASH_BUF_SIZE                ; slot size of D:\debug.log (crash.log: CRASH_BUF_SIZE)
BC_FLUSH_MIN    equ 1                     ; codes >= this flush debug.log

; Boot: allocate the crash log buffer, resolve MmIsAddressValid and install
; crash_filter as XAPI's top-level exception filter.
crash_init:
    pushad
    push    CRASH_BUF_SIZE
    FR_KCALL call, KIMP_EXALLOCATEPOOL, fr_pool_alloc
    mov     [g_crash_buf], eax
    mov     ecx, 174                      ; MmIsAddressValid
    call    kexport
    mov     [ptr_MmIsAddressValid], eax
    mov     dword [XAPI_TOP_FILTER], crash_filter
%ifdef PLAYTEST
    call    pt_boot                       ; snapshot buffers + the #UD gate
%endif
    popad
    ret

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

; bc_add: EAX = code, EDX = v1, ECX = v2 (all preserved)
bc_add:
    pushad
    mov     ebx, [g_bc_next]
    and     ebx, BC_COUNT - 1
    shl     ebx, 4
    mov     esi, [0x1F8C70]
    mov     [g_bc + ebx + 0], esi         ; frame
    mov     [g_bc + ebx + 4], eax
    mov     [g_bc + ebx + 8], edx
    mov     [g_bc + ebx + 12], ecx
    inc     dword [g_bc_next]
    cmp     dword [g_debug_log], 0
    je      .x
    cmp     eax, BC_FLUSH_MIN
    jb      .x
    call    debug_log_write
.x: popad
    ret

; crash_filter(EXCEPTION_POINTERS *p) stdcall -> 0 (continue search)
crash_filter:
    HOOK_ENTER crash_filter
    pushad
    cmp     dword [g_in_crash], 0
    jne     .x
    mov     dword [g_in_crash], 1
    mov     edi, [g_crash_buf]
    test    edi, edi
    jz      .x
    mov     ebx, [esp + 36]               ; EXCEPTION_POINTERS
    mov     esi, [ebx]                    ; record
    mov     ebp, [ebx + 4]                ; context
    mov     [g_cr_rec], esi
    mov     [g_cr_ctx], ebp
    mov     eax, [esi + 0x0C]
    mov     ecx, [OCC_fx_busy]
    test    ecx, ecx                      ; a fault inside one of our file calls: the volume lock may be held, so the log
    jz      .nsk                          ; (fx_log_write checks the same) is skipped; the crumb is in the ring (and so in telem's report)
    mov     edx, eax
    mov     eax, BC_FSSKIP
    call    bc_add
.nsk:
    mov     esi, s_cr_head
    call    str_copy
    ; exception record
    mov     esi, s_cr_code
    call    str_copy
    mov     eax, [g_cr_rec]
    mov     eax, [eax]
    call    put_hex8_a
    mov     esi, s_cr_addr
    call    str_copy
    mov     eax, [g_cr_rec]
    mov     eax, [eax + 0x0C]
    call    put_hex8_a
    mov     esi, s_cr_info
    call    str_copy
    mov     eax, [g_cr_rec]
    mov     eax, [eax + 0x14]             ; info[0] (access violation: 0 read / 1 write)
    call    put_hex8_a
    mov     al, ' '
    stosb
    mov     eax, [g_cr_rec]
    mov     eax, [eax + 0x18]             ; info[1] (address)
    call    put_hex8_a
    call    crlf
    ; where: mod cave or game
    mov     eax, [g_cr_rec]
    mov     eax, [eax + 0x0C]
    cmp     eax, 0x3B5000
    jb      .game
    cmp     eax, 0x3B5000 + CAVE_SIZE
    jae     .game
    mov     esi, s_cr_inmod
    call    str_copy
    jmp     .regs
.game:
    mov     esi, s_cr_ingame
    call    str_copy
.regs:
    ; named registers
    mov     ecx, 0
.r: mov     esi, [cr_regnames + ecx*4]
    call    str_copy
    mov     eax, [g_cr_ctx]
    mov     eax, [eax + CTX_EDI + ecx*4]
    call    put_hex8_a
    inc     ecx
    cmp     ecx, 12
    jb      .r
    call    crlf
    ; code bytes at eip
    mov     esi, s_cr_codeb
    call    str_copy
    mov     eax, [g_cr_rec]
    mov     esi, [eax + 0x0C]
    sub     esi, 16
    mov     ecx, 8                        ; 8 dwords (16 before, 16 after)
    call    dump_dwords
    call    crlf
    ; stack
    mov     esi, s_cr_stack
    call    str_copy
    mov     eax, [g_cr_ctx]
    mov     esi, [eax + CTX_EDI + 10*4]   ; esp
    mov     ecx, 96
    call    dump_dwords
    call    crlf
    ; raw context (0x23C bytes)
    mov     esi, s_cr_ctx
    call    str_copy
    mov     esi, [g_cr_ctx]
    mov     ecx, 0x240 / 4
    call    dump_dwords
    call    crlf
    ; mod state
    call    put_mod_state
    ; breadcrumbs
    call    put_breadcrumbs
%ifdef TELEM
    pushad                                ; the report to the PC first (the file write can hang)
    mov     eax, edi
    sub     eax, [g_crash_buf]
    push    eax
    push    dword [g_crash_buf]
    call    OCC_telem_crash_send
    add     esp, 8
%ifndef PTAGENT                               ; (agent build: report first, but relaunch only AFTER the crash
    cmp     byte [OCC_telem_pc_mac_ok], 0     ; folder / flush / screenshot / crash.log below, so the evidence is on disk)
    je      .nopc                             ; the PC has the report -> relaunch now (the file write
    call    OCC_telem_relaunch_arm            ; below has hung before); else write the file first
    test    eax, eax
    jz      .nopc
%ifdef HANGG
    call    OCC_hg_crashed                    ; #150: the boot guard's crash mark (a strike only for this end)
%endif
    HOOK_EXIT crash_filter
    jmp     telem_kexec
.nopc:
%endif
    popad
%endif
%ifdef PLAYTEST
    cmp     dword [OCC_fx_busy], 0        ; the same skip rule as the log: a mod file call in flight -> no folder (a kernel-range fault still
    jne     .wr                           ; writes crash.txt + state.txt; only its screenshot is skipped, )
    call    pt_crash_write                ; D:\bugs\crash_NNNN\crash.txt + state.txt
%ifdef PTAGENT
    jnc     .rl                           ; folder written: on to the relaunch (else D:\crash.log first)
%else
    jnc     .x                            ; (no folder: D:\crash.log as before)
%endif
%endif
    ; write
.wr:
    mov     esi, s_crash_path
    mov     edx, CRASH_BUF_SIZE
    call    write_buf_file
%ifdef TELEM
.rl:
    pushad
    call    OCC_telem_relaunch_arm            ; relaunch this .xbe (not within 1200 Presents of boot)
    test    eax, eax
    jz      .norl
%ifdef HANGG
    call    OCC_hg_crashed
%endif
    HOOK_EXIT crash_filter
    jmp     telem_kexec
.norl:
    popad
%endif
.x: popad
    xor     eax, eax                      ; EXCEPTION_CONTINUE_SEARCH
    HOOK_EXIT crash_filter
    ret     4

; dump_dwords: ESI = address, ECX = count -> hex lines (8 per line), only
; for readable pages (MmIsAddressValid)
dump_dwords:
    push    ebx
    xor     ebx, ebx
.l: cmp     ebx, ecx
    jae     .d
    test    ebx, 7
    jnz     .nol
    call    crlf
    mov     eax, esi
    call    put_hex8_a
    mov     al, ':'
    stosb
.nol:
    mov     al, ' '
    stosb
    push    ecx
    push    esi
    call    addr_ok
    pop     esi
    pop     ecx
    jc      .bad
    mov     eax, [esi]
    call    put_hex8_a
    jmp     .n
.bad:
    mov     eax, '????'
    stosd
    stosd
.n: add     esi, 4
    inc     ebx
    jmp     .l
.d: pop     ebx
    ret

; addr_ok: ESI = address -> CF=1 if the dword is not readable
addr_ok:
    push    eax
    push    ecx
    push    edx
    mov     eax, [ptr_MmIsAddressValid]
    test    eax, eax
    jz      .no
    push    esi
    call    eax                           ; BOOLEAN MmIsAddressValid(PVOID)
    test    al, al
    jz      .no
    lea     ecx, [esi + 3]
    xor     ecx, esi
    test    ecx, ~0xFFF
    jz      .ok                           ; same page
    lea     ecx, [esi + 3]
    push    ecx
    call    [ptr_MmIsAddressValid]
    test    al, al
    jz      .no
.ok:pop     edx
    pop     ecx
    pop     eax
    clc
    ret
.no:pop     edx
    pop     ecx
    pop     eax
    stc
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
    mov     esi, s_cr_state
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

; Crash log section: the breadcrumb ring, oldest first.
put_breadcrumbs:
    mov     esi, s_cr_bc
    call    str_copy
    mov     ecx, [g_bc_next]
    mov     edx, BC_COUNT
    cmp     ecx, edx
    jae     .full
    mov     edx, ecx
.full:
    sub     ecx, edx                      ; oldest index
.l: test    edx, edx
    jz      .x
    mov     ebx, ecx
    and     ebx, BC_COUNT - 1
    shl     ebx, 4
    mov     eax, [g_bc + ebx + 0]
    call    put_hex8_a
    mov     al, ' '
    stosb
    mov     eax, [g_bc + ebx + 4]
    push    ecx
    push    edx
    cmp     eax, BC_NAMES
    jb      .nm
    xor     eax, eax
.nm:mov     esi, [bc_names + eax*4]
    call    str_copy
    pop     edx
    pop     ecx
    mov     al, ' '
    stosb
    mov     eax, [g_bc + ebx + 8]
    call    put_hex8_a
    mov     al, ' '
    stosb
    mov     eax, [g_bc + ebx + 12]
    call    put_hex8_a
    call    crlf
    inc     ecx
    dec     edx
    jmp     .l
.x: ret

; debug_log_write: D:\debug.log = mod state + breadcrumbs (four-slot history)
debug_log_write:
    pushad
    mov     edi, [g_crash_buf]
    test    edi, edi
    jz      .x
    cmp     dword [g_in_crash], 0
    jne     .x
    mov     esi, s_dbg_head
    call    str_copy
    call    put_mod_state
    call    put_breadcrumbs
    mov     esi, s_debug_path
    mov     edx, DEBUG_LOG_SIZE
    call    write_buf_file
.x: popad
    ret

; write_buf_file: ESI = path, EDX = the file's fixed size, [g_crash_buf .. EDI) = content. fx_log_write (fsx.c) rewrites the one
; log in place (no truncation, marker line INCOMPLETE -> OK len crc, padded to EDX) and does no file call when one was in flight.
write_buf_file:
    pushad
    mov     ecx, edi
    sub     ecx, [g_crash_buf]
    xor     eax, eax                      ; the fault address (crash path only)
    cmp     dword [g_in_crash], 0
    je      .nf
    mov     eax, [g_cr_rec]
    mov     eax, [eax + 0x0C]
.nf:call    occ_xsave
    push    eax
    push    edx
    push    ecx
    push    dword [g_crash_buf]
    push    esi
    call    OCC_fx_log_write
    add     esp, 20
    call    occ_xrest
    popad
    ret

ALIGN 4
ptr_MmIsAddressValid: dd 0
g_crash_buf:    dd 0
g_in_crash:     dd 0
g_debug_log:    dd 0
g_cr_rec:       dd 0
g_cr_ctx:       dd 0
g_bc_next:      dd 0
    FR_GUARD_BEGIN g_bc
g_bc:           times BC_COUNT * 4 dd 0
    FR_GUARD_END g_bc
    FR_GUARD_BEGIN cr_regnames
cr_regnames:    dd s_r_edi, s_r_esi, s_r_ebx, s_r_edx, s_r_ecx, s_r_eax
                dd s_r_ebp, s_r_eip, s_r_cs, s_r_efl, s_r_esp, s_r_ss
    FR_GUARD_END cr_regnames
    FR_GUARD_BEGIN bc_names
bc_names:       dd s_bc0, s_bc1, s_bc2, s_bc3, s_bc4, s_bc5, s_bc6
    FR_GUARD_END bc_names
%ifdef PLAYTEST
                dd s_bc7, s_bc8, s_bc9, s_bc10, s_bc11, s_bc12
%endif
                dd s_bcfs, s_bcdm, s_bcini
%ifdef FLIGHTREC
                dd s_bct163
s_bct163: db 'T163_TRAP    kind/cluster', 0
%endif
%ifdef PLAYTEST
s_bc7:  db 'CHECKPOINT   ok', 0
s_bc8:  db 'REVERT', 0
s_bc9:  db 'CORE_SAVE    us', 0
s_bc10: db 'CORE_LOAD    ok', 0
s_bc11: db 'BUG_SNAPSHOT n', 0
s_bc12: db 'TEST_CRASH   mode (returned: no fault)', 0
%endif
s_bcfs: db 'FILE_IO_SKIPPED eip/busy', 0
s_bcdm: db 'D_MAP        1ok/2remapped/3FAILED status', 0
s_bcini: db 'INI_LOAD     state status(0=opened)', 0
s_bc0: db '?', 0
s_bc1: db 'SWITCH_BEGIN mode/ms', 0
s_bc2: db 'SWITCH_END   mode/hr', 0
s_bc3: db 'MAP_LOAD     type/mode', 0
s_bc4: db 'RESOLVE      va/ms', 0
s_bc5: db 'LOADING      on', 0
s_bc6: db 'SCREENSHOT   n/ok', 0
s_r_edi: db 'edi=', 0
s_r_esi: db ' esi=', 0
s_r_ebx: db ' ebx=', 0
s_r_edx: db ' edx=', 0
s_r_ecx: db ' ecx=', 0
s_r_eax: db ' eax=', 0
s_r_ebp: db 13, 10, 'ebp=', 0
s_r_eip: db ' eip=', 0
s_r_cs:  db ' cs=', 0
s_r_efl: db ' efl=', 0
s_r_esp: db ' esp=', 0
s_r_ss:  db ' ss=', 0
s_cr_head:   db 'HALO HD CRASH LOG (', BUILD_TAG, ')', 13, 10, 0
s_dbg_head:  db 'HALO HD DEBUG LOG (', BUILD_TAG, ')', 13, 10, 0
s_cr_code:   db 'exception=', 0
s_cr_addr:   db ' address=', 0
s_cr_info:   db ' info=', 0
s_cr_inmod:  db 'in MOD code (cave 0x3B5000+, see builds\<tag>.map)', 13, 10, 0
s_cr_ingame: db 'in GAME/kernel code', 13, 10, 0
s_cr_codeb:  db 'code @eip-16:', 0
s_cr_stack:  db 'stack:', 0
s_cr_ctx:    db 'raw CONTEXT:', 0
s_cr_state:  db 'mod state:', 13, 10, 0
s_cr_bc:     db 'recent mod events (frame code v1 v2):', 13, 10, 0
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
s_crash_path: db '\??\D:\crash.log', 0
s_debug_path: db '\??\D:\debug.log', 0




; ############################################################################
