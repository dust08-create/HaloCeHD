; FRAME BUFFER POOL
; D3D frees + reallocates frame buffers on every mode switch. After maps load
; physical memory is fragmented and big contiguous blocks (1080i ~25MB) fail
; -> switch fell back to 720p / later crash. All D3D frame buffer, AA buffer
; and depth allocations (InitFB 0x188B45/0x188C37/0x188D0F) are served from
; one block reserved at boot; FreeFB's MmFreeContiguousMemory (ebx, loaded
; @0x188970) goes to fb_pool_free. Bump allocator, reset when all freed.
; Worst cases (fit 26MB): 720 MSAA2x + triple = 25.8MB, 1080 double = 24.9MB.
; ---------------------------------------------------------------------------
%define FB_POOL_HUGE    0x2A80000         ; 42.5MiB: 1080I TB = 3 x 0xAA0000 (10240 x 1088) + Z
%define KIMP_MMFREECONTIG 0x1D66DC                 ; import thunk slot
%ifdef FLIGHTREC
g_m64_fb:   dd -1                          ; FB pool bytes under mem64 (-1 = mem64 off), from m64_boot
%endif

; Boot: reserve one contiguous write-combined block (FB_POOL_HUGE) that every frame buffer / depth / resolve surface is
; carved from, so mode switches never fail from fragmentation.
fb_pool_init:
    pushad
    mov     dword [OCC_gsurf_fbp_alloc], fb_pool_alloc   ; gpu_surf.c per-mode surfaces (AA1) use the pool
    mov     dword [OCC_gsurf_fbp_free], fb_pool_free
    ; 42.2MiB pool = 1080I triple buffering (3 colour + Z at pitch 10240); every mode fits.
    ; governor no smaller fallbacks (128 MB consoles; boot-time steady state - the size is known)
    mov     esi, FB_POOL_HUGE
%ifdef FLIGHTREC
    mov     eax, [g_m64_fb]               ; under mem64 the ini's m64_fbkb (0 = no pool: D3D allocates per mode, as stock)
    cmp     eax, -1
    je      .huge
    mov     esi, eax
    test    esi, esi
    jz      .x
.huge:
%endif
    push    0x404                         ; PAGE_READWRITE | PAGE_WRITECOMBINE (as D3D)
    push    0x4000                        ; alignment (tiles)
    push    0x07FFAFFF                    ; below D3D's (patched) limit
    push    0
    push    esi
    FR_KCALL call, ptr_MmAllocateContiguous, fr_contig_alloc
    test    eax, eax
    jz      .x
    mov     [g_fbpool_base], eax
    mov     [g_fbpool_bump], eax
    add     eax, esi
    mov     [g_fbpool_end], eax
.x: popad
    ret

; stdcall(size, lowest, highest, alignment, protect) like MmAllocateContiguousMemoryEx
fb_pool_alloc:
    HOOK_ENTER fb_pool_alloc
    mov     eax, [g_fbpool_base]
    test    eax, eax
    jz      .kernel
    mov     ecx, [g_fbpool_bump]
    add     ecx, 0x3FFF
    and     ecx, ~0x3FFF
    mov     edx, ecx
    add     edx, [esp + 4]
    cmp     edx, [g_fbpool_end]
    ja      .kernel
    mov     [g_fbpool_bump], edx
    mov     [g_fbpool_last], ecx              ; top block can be reclaimed
    inc     dword [g_fbpool_live]
    mov     eax, ecx
%ifdef GUARD
    pushfd
    pushad
    push dword [esp+40]              ; original size argument
    push eax
    call OCC_fr_fb_note
    add esp,8
    popad
    popfd
%endif
    HOOK_EXIT fb_pool_alloc
    ret     0x14
.kernel:
    inc     dword [g_fbpool_kernel]
    HOOK_EXIT fb_pool_alloc
    FR_KCALL jmp, ptr_MmAllocateContiguous, fr_contig_alloc

; res_switch reset path (GPU idle, before FreeFB): gpu_surf.c's per-mode surfaces back to the pool
; (no-op while nothing allocated one)
gsurf_mode_switch_free:
    pushad
    call    occ_xsave
    call    OCC_gsurf_mode_free_all
    call    occ_xrest
    popad
    ret

; stdcall(ptr) like MmFreeContiguousMemory
fb_pool_free:
    HOOK_ENTER fb_pool_free
%ifdef GUARD
    pushfd
    pushad
    push dword [esp+40]
    call OCC_fr_fb_poison
    add esp,4
    popad
    popfd
%endif
    mov     eax, [esp + 4]
    cmp     eax, [g_fbpool_base]
    jb      .kernel
    cmp     eax, [g_fbpool_end]
    jae     .kernel
    cmp     eax, [g_fbpool_last]              ; most recent block -> give it back
    jne     .nl
    mov     [g_fbpool_bump], eax
    mov     dword [g_fbpool_last], 0
.nl:dec     dword [g_fbpool_live]
    jnz     .r
    mov     ecx, [g_fbpool_base]
    mov     [g_fbpool_bump], ecx
.r:
    HOOK_EXIT fb_pool_free
    ret 4
.kernel:
    HOOK_EXIT fb_pool_free
    FR_KCALL jmp, KIMP_MMFREECONTIG, fr_contig_free

ALIGN 4
g_fbpool_base:   dd 0
g_fbpool_bump:   dd 0
g_fbpool_end:    dd 0
g_fbpool_live:   dd 0
g_fbpool_kernel: dd 0                     ; allocations that fell back to the kernel
g_fbpool_last:   dd 0                     ; start of the most recent allocation                     ; 1 = big pool (720P 4x MSAA allowed)

; ---------------------------------------------------------------------------
; SCREEN ALIAS SYNC  - fixes the "zoom RT" corruption/flicker
; Halo's render-target/texture case 0 ("screen", used e.g. by the weapon zoom
; effect and the quarter-size downsample) samples the CURRENT back buffer
; through two surface descriptors used by frame parity:
;     tex = alias[g_frame_count & 1]      (0x2E359C/0x2E35A0, 0x7E790 case 0)
; alias1.data is set once at init, alias0.data lazily on first use (if 0) and
; never again. After a mode switch (frame buffers reallocated) or with a
; 3-buffer flip chain the parity does not match -> every other frame reads
; freed/wrong memory. Called after every Present (rasterizer_present increments
; the frame counter 0x1F8C70 right after): point the descriptor for the NEXT
; frame at the back buffer that frame will render into.
; ---------------------------------------------------------------------------
sync_screen_alias:
    mov     eax, [g_resolve_surf + 4]     ; MSAA -> 1x resolve surface
    test    eax, eax
    jnz     .both
    mov     eax, [0x2E35A4]               ; back buffer surface (D3D swaps .data)
    test    eax, eax
    jz      .x
    mov     eax, [eax + 4]
    mov     ecx, [0x1F8C70]               ; frame counter (incremented after us)
    inc     ecx
    and     ecx, 1
    mov     edx, [0x2E359C + ecx*4]
    test    edx, edx
    jz      .x
    mov     [edx + 4], eax
.x: ret
.both:                                    ; resolve active: both parity aliases
    mov     edx, [0x2E359C]
    test    edx, edx
    jz      .b1
    mov     [edx + 4], eax
.b1:mov     edx, [0x2E35A0]
    test    edx, edx
    jz      .x
    mov     [edx + 4], eax
    ret

; ---------------------------------------------------------------------------
; LOADING SCREEN OVERRIDE
; The loading screen (front-buffer feedback sweep) only works in plain 720P
; (hw: broken in every other menu mode, incl. MSAA and stock 480P).
; Show it in plain 720P (no MSAA/TB, g_force_plain): the first loading frame
; requests 720P, map/menu requests are deferred, and once a present happens
; with no loading frame the real mode for the loaded map is requested.
; ---------------------------------------------------------------------------
loading_override_tick:                    ; called from loading_screen_wrapper
    mov     byte [g_loading_seen], 1
    cmp     dword [g_loading_override], 0
    jne     .x
    ; anything but plain 720P (incl. MSAA / triple buffering / stock 480P)
    cmp     dword [g_res_cur], RES_BOOT_MODE
    jne     .force
    cmp     dword [g_cur_ms], 0
    jne     .force
    cmp     dword [g_cur_bbcount], 0
    je      .x
.force:
    mov     dword [g_loading_override], 1
    mov     dword [g_force_plain], 1
    push    eax
    push    ecx
    push    edx
    mov     eax, BC_LOADING
    mov     edx, 1
    xor     ecx, ecx
    call    bc_add
    pop     edx
    pop     ecx
    pop     eax
    mov     dword [g_loading_req], 0
    mov     dword [g_res_pending], RES_BOOT_MODE
.x: ret

loading_override_present:                 ; after every Present
%ifdef PLAYTEST
    push    eax                           ; pt_in_gameplay needs this frame's flag (cleared below)
    mov     al, [g_loading_seen]
    mov     [g_pt_loading], al
    pop     eax
%endif
    cmp     dword [g_loading_override], 0
    je      .clr
    cmp     byte [g_loading_seen], 0
    jne     .clr
    mov     dword [g_loading_override], 0
    mov     dword [g_force_plain], 0
    call    res_request_for_map           ; mode for whatever is loaded now
.clr:
    mov     byte [g_loading_seen], 0
    ret

ALIGN 4
g_loading_override: dd 0
g_loading_req:      dd 0
g_loading_seen:     db 0
ALIGN 4


; ############################################################################
