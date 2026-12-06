; FRAME BUFFER POOL / RESOLUTION STATE: the C side (#397, D-arch-118)
; The pool is src/fb_pool.c (memory); the resolution-switch state, the screen-alias sync and the loading-screen override are
; src/gpu_res.c (gpu). C owns the storage and the functions; this file keeps the `equ` aliases for the asm code that still reads
; them (the #370 pattern) and the register-preserving stubs of the C routines asm calls with live registers.
; fb_pool_alloc / fb_pool_free are stdcall and the patch table's targets (11_patch_table: InitFB 0x188B45 / 0x188C37 / 0x188D0F,
; FreeFB 0x188971), so they need no stub.

fb_pool_init            equ OCC_fb_pool_init
fb_pool_alloc           equ OCC_fb_pool_alloc
fb_pool_free            equ OCC_fb_pool_free
g_fbpool_base           equ OCC_g_fbpool_base
g_fbpool_bump           equ OCC_g_fbpool_bump
g_fbpool_live           equ OCC_g_fbpool_live
g_fbpool_kernel         equ OCC_g_fbpool_kernel
%ifdef FLIGHTREC
g_m64_fb                equ OCC_g_m64_fb
%endif
sync_screen_alias       equ OCC_sync_screen_alias
g_res_cur               equ OCC_g_res_cur
g_res_pending           equ OCC_g_res_pending
g_cur_ms                equ OCC_g_cur_ms
g_cur_bbcount           equ OCC_g_cur_bbcount
g_force_plain           equ OCC_g_force_plain
g_resolve_surf          equ OCC_g_resolve_surf
g_loading_override      equ OCC_g_loading_override
g_loading_req           equ OCC_g_loading_req
g_loading_seen          equ OCC_g_loading_seen

; res_switch reset path (GPU idle, before FreeFB): gpu_surf.c's per-mode surfaces back to the pool
; (no-op while nothing allocated one)
gsurf_mode_switch_free:
    pushad
    call    occ_xsave
    call    OCC_gsurf_mode_free_all
    call    occ_xrest
    popad
    ret

; loading_screen_wrapper, every loading frame; all registers kept
loading_override_tick:
    pushad
    call    OCC_loading_tick
    test    eax, eax
    jz      .x
    mov     eax, BC_LOADING               ; the override started
    mov     edx, 1
    xor     ecx, ecx
    call    bc_add
.x: popad
    ret

; after every Present; all registers kept
loading_override_present:
    pushad
%ifdef PLAYTEST
    mov     al, [g_loading_seen]          ; pt_in_gameplay needs this frame's flag (cleared by the C side)
    mov     [g_pt_loading], al
%endif
    call    OCC_loading_present
    test    eax, eax
    jz      .x
    call    res_request_for_map           ; the override ended: the mode for whatever is loaded now
.x: popad
    ret
