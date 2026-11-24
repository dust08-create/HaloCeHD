; res_switch: EAX = effective mode
; ---------------------------------------------------------------------------
res_switch:
    pushad
    mov     [g_res_switch_mode], eax
    call    res_compute
    push    eax
    mov     edx, eax
    mov     ecx, [g_res_ms]
    mov     eax, BC_SWITCH_BEGIN
    call    bc_add
    pop     eax
    mov     dword [g_res_did_reset], 0
    cmp     dword [g_force_reset], 0          ; forced second reset (1080I)
    jne     .reset
    ; nothing to do? (same mode, MSAA type and back buffer count)
    cmp     eax, [g_res_cur]
    jne     .changed
    mov     ecx, [g_res_ms]
    cmp     ecx, [g_cur_ms]
    jne     .changed
    mov     ecx, [g_res_bbcount]
    cmp     ecx, [g_cur_bbcount]
    jne     .changed
    ; Changing dynamic-resolution bounds requires a full reset: temp and
    ; quarter surfaces are sized for the maximum resolution.
    cmp     eax, DYN_MODE
    jne     .same
    mov     ecx, [g_dyn_maxH]
    cmp     ecx, [g_cur_dynmax]
    jne     .reset
    mov     ecx, [g_dyn_H]
    cmp     ecx, [g_cur_dynH]
    jne     .halo                         ; same buffers, other size: the Halo side only
.same:
    mov     al, [OCC_arena_on]            ; a changed arena knob applies at a same-mode request (Halo side only)
    cmp     al, [OCC_arena_app]           ; (the knob value last acted on, not arena_act: a refused arena stays quiet)
    jne     .halo
    popad
    ret
.changed:
    ; same frame buffers? -> skip the D3D reset (e.g. 720P <-> 480P WIDE)
    mov     eax, [g_res_physW]
    cmp     eax, [g_cur_physW]
    jne     .reset
    mov     eax, [g_res_physH]
    cmp     eax, [g_cur_physH]
    jne     .reset
    mov     eax, [g_res_flags]
    cmp     eax, [g_cur_flags]
    jne     .reset
    mov     eax, [g_res_ms]
    cmp     eax, [g_cur_ms]
    jne     .reset
    mov     eax, [g_res_bbcount]
    cmp     eax, [g_cur_bbcount]
    je      .halo
.reset:
    mov     dword [g_res_did_reset], 1
    ; pp = boot pp with new W/H/flags
    mov     esi, g_boot_pp
    mov     edi, g_pp
    mov     ecx, 16
    rep     movsd
    mov     eax, [g_res_physW]
    mov     [g_pp + 0x00], eax
    mov     eax, [g_res_physH]
    mov     [g_pp + 0x04], eax
    mov     eax, [g_res_flags]
    mov     [g_pp + 0x28], eax
    mov     eax, [g_res_bbcount]
    mov     [g_pp + 0x0C], eax
    mov     eax, [g_res_ms]
    mov     [g_pp + 0x10], eax

    ; --- flush + wait for GPU idle
    call    res_gpu_idle
    call    OCC_gown_res_begin                ; the switch is one gpu_own.c region (GPU idle here; stages unbound)
    ; let queued flips retire before the flip chain is torn down
    ; (triple buffering -> stale flip state after a switch, seen as 1080i
    ; scan/field artifacts)
    mov     dword [g_res_tmp], 8
.flipw:
    mov     ecx, D3D_MINIPORT
    call    D3D_ISFLIPPENDING
    test    eax, eax
    jz      .flipdone
    call    D3D_BLOCKVBLANK
    dec     dword [g_res_tmp]
    jnz     .flipw
.flipdone:
    call    hybrid_free
    call    resolve_free                  ; MSAA resolve target back to the pool first
    call    gsurf_mode_switch_free        ; per-mode GPU surfaces (gpu_surf.c) too
    call    tile1080_apply                ; 1080I TILING option -> InitFB's 0x780 checks
    ; --- frame buffers
    mov     ecx, D3D_DEV
    call    D3D_FREEFB
    ; 1080I: allocate the flip surfaces 8 rows taller (1088, cleared,
    ; never drawn) so a scan-out that runs a few lines past a 1080-line buffer
    ; shows black instead of the next surface / depth (flickering edge garbage
    ; with triple buffering; confirmed on hw). Video mode stays 1080.
    mov     eax, [g_pp + 0x04]
    push    eax
    cmp     eax, 1080
    jne     .nopad
    mov     dword [g_pp + 0x04], 1088
.nopad:
    push    g_pp
    mov     ecx, D3D_DEV
    call    D3D_INITFB
    pop     dword [g_pp + 0x04]
    mov     [g_res_last_hr], eax
    test    eax, eax
    jns     .fbok
    ; failed (out of memory) -> free what InitFB DID allocate (it
    ; returns without freeing: the pool stayed full -> the retry failed too ->
    ; black screen, e.g. 1080I + triple buffering), then plain 720P
    mov     ecx, D3D_DEV
    call    D3D_FREEFB
    inc     dword [g_res_fallbacks]
    mov     dword [g_req_msaa], 0         ; (governor stays triple buffered; a fallback = a pool leak bug)
    mov     eax, RES_FALLBACK_MODE
    mov     [g_res_switch_mode], eax
    call    res_compute
    mov     esi, g_boot_pp
    mov     edi, g_pp
    mov     ecx, 16
    rep     movsd
    mov     eax, [g_res_physW]
    mov     [g_pp + 0x00], eax
    mov     eax, [g_res_physH]
    mov     [g_pp + 0x04], eax
    mov     eax, [g_res_flags]
    mov     [g_pp + 0x28], eax
    mov     eax, [g_res_bbcount]
    mov     [g_pp + 0x0C], eax
    mov     eax, [g_res_ms]
    mov     [g_pp + 0x10], eax
    push    g_pp
    mov     ecx, D3D_DEV
    call    D3D_INITFB
.fbok:
    ; --- video mode
    push    D3D_DEV + 0x2168
    call    D3D_SURFHELP
    push    eax
    push    dword [g_pp + 0x30]           ; interval
    push    dword [g_pp + 0x08]           ; format
    push    dword [g_pp + 0x28]           ; flags
    push    dword [g_pp + 0x2C]           ; refresh
    push    dword [g_pp + 0x04]           ; H
    push    dword [g_pp + 0x00]           ; W
    mov     ecx, D3D_MINIPORT
    call    D3D_SETVIDEOMODE
    ; --- render target = new back buffer + depth
    xor     eax, eax
    cmp     dword [D3D_DEV + 0x2198], 0
    je      .nodepth
    mov     eax, D3D_DEV + 0x219C
.nodepth:
    push    eax
    push    D3D_DEV + 0x2150
    call    D3D_SETRT
    push    0                             ; stencil
    push    0x3F800000                    ; z = 1.0
    push    0                             ; color
    push    3                             ; target | zbuffer
    push    0
    push    0
    call    D3D_CLEAR
    call    clear_front_buffers
    call    resolve_alloc
    call    hybrid_alloc
    ; visibility-test divisor = AA sample count (flare/sun occlusion)
    mov     eax, [g_pp + 0x10]
    mov     ecx, 1
    test    eax, 0x3000
    jz      .vd
    mov     ecx, eax
    shr     ecx, 4
    and     ecx, 0xF
    and     eax, 0xF
    imul    ecx, eax
    test    ecx, ecx
    jnz     .vd
    inc     ecx
.vd:mov     [g_vis_div], ecx
    mov     eax, [g_pp + 0x00]
    mov     [g_cur_physW], eax
    mov     eax, [g_pp + 0x04]
    mov     [g_cur_physH], eax
    mov     eax, [g_pp + 0x28]
    mov     [g_cur_flags], eax
    mov     eax, [g_pp + 0x0C]
    mov     [g_cur_bbcount], eax
    mov     eax, [g_pp + 0x10]
    mov     [g_cur_ms], eax
    mov     eax, [g_dyn_maxH]             ; governor temp / quarter surfaces sized for this max
    mov     [g_cur_dynmax], eax

.halo:
    ; the Halo-side-only path frees / re-makes surfaces too (hybrid temp, aa1x S, Halo's quarter texture): GPU idle and
    ; the gpu_own.c region (texture stages unbound) first, as on the reset path (a reset arrives here with both done)
    cmp     dword [g_res_did_reset], 0
    jne     .hb
    call    res_gpu_idle
    call    OCC_gown_res_begin
.hb:
    ; governor with IR modes presenting by flip (g_ir_flip) 720P <-> DYNAMIC / 480P WIDE share the frame buffers ->
    ; A reset allocates the hybrid temp; otherwise upscale has no target
    cmp     dword [g_res_did_reset], 0
    jne     .ha
    cmp     dword [g_ir], 0
    je      .hf
    cmp     dword [g_hy_va], 0
    jne     .ha
    call    hybrid_alloc
    jmp     .ha
.hf:call    hybrid_free
.ha:call    aa1x_alloc                    ; governor IR mode + MSAA -> the 1x composite surface (else freed)
    call    res_halo_apply
    mov     ecx, [g_dyn_H]                ; governor the size the Halo side has now
    mov     [g_cur_dynH], ecx
    mov     eax, [g_res_switch_mode]
    mov     [g_res_cur], eax
    inc     dword [g_res_switches]
    push    dword [g_res_did_reset]           ; generations (pbj flush), D3D re-armed (deferred + surface class)
    call    OCC_gown_res_end
    pop     ecx
    mov     eax, [g_res_switch_mode]
    mov     edx, eax
    mov     ecx, [g_res_last_hr]
    push    eax
    mov     eax, BC_SWITCH_END
    call    bc_add
    pop     eax
    ; switching INTO 1080I sometimes leaves the scan-out in a bad state
    ; (hw: 'CRT filming' artifact after ANA+TB -> menu 1080I; a second switch
    ; fixed it). Do that second full reset automatically on the next present.
    cmp     dword [g_res_did_reset], 0
    je      .nore
    cmp     dword [g_cur_physH], 1080
    jne     .nore
    cmp     dword [g_force_reset], 0
    jne     .second
    mov     dword [g_force_reset], 1
    mov     [g_res_pending], eax
    jmp     .nore
.second:
    mov     dword [g_force_reset], 0
.nore:
    popad
    ret
; flush + wait until the GPU fetched everything (Put == GET); EAX / ECX / EDX clobbered
res_gpu_idle:
    mov     ecx, D3D_DEV
    call    D3D_KICKOFF
.wait:
    mov     eax, [D3D_DEV]
    mov     ecx, [D3D_DEV + 0x2304]
    xor     eax, [ecx + 0x44]
    test    eax, 0x0FFFFFFF
    jz      .idle
    call    D3D_WAITSTEP
    jmp     .wait
.idle:
    ret
g_res_switch_mode: dd 0
g_cur_dynmax:      dd 0
g_cur_dynH:        dd 0
g_res_depth_desc:  dd 0
g_res_did_reset:   dd 0
g_force_reset:     dd 0


; res_halo_apply (split out of res_switch): Halo window/title-safe
; globals, screen/depth/RT7 descriptors, quarter-size texture (unless
; g_halo_noq) and the resolution site table for the current g_res_* state.
res_halo_apply:
    pushad
    ; --- Halo fixups
    mov     eax, [g_res_W]
    mov     edx, [g_res_H]
    mov     dword [0x1F8C5C], 0           ; window x0,y0
    mov     [0x1F8C60], dx                ; window y1 (H)
    mov     [0x1F8C62], ax                ; window x1 (W)
    ; title safe: 3/40 .. 37/40 of each axis
    push    edx
    imul    ecx, eax, 3
    push    eax
    mov     eax, ecx
    xor     edx, edx
    mov     ecx, 40
    div     ecx
    mov     [0x1F8C66], ax                ; x0
    pop     eax
    imul    eax, eax, 37
    xor     edx, edx
    div     ecx
    mov     [0x1F8C6A], ax                ; x1
    pop     edx
    push    edx
    imul    eax, edx, 3
    xor     edx, edx
    div     ecx
    mov     [0x1F8C64], ax                ; y0
    pop     edx
    imul    eax, edx, 37
    xor     edx, edx
    div     ecx
    mov     [0x1F8C68], ax                ; y1

    ; alias pitch from the REAL surface (1080: D3D picks pitch 10240,
    ; not 1920*4 -> zoom/screen effects sheared at 1080i). With an MSAA
    ; resolve target the aliases point at that 1x surface instead.
    mov     eax, [D3D_DEV + 0x2150 + 0x10]
    cmp     dword [g_resolve_va], 0
    je      .pbb
    mov     eax, [g_resolve_surf + 0x10]
.pbb:
    test    eax, eax
    jz      .pdone
    shr     eax, 24
    inc     eax
    shl     eax, 4                        ; pitch/64 -> pixels (32bpp)
    mov     [g_res_pitchW], eax
.pdone:
    ; framebuffer alias descriptors
    sub     esp, 4
    mov     edi, esp
    mov     ebx, RK_DESC
    call    res_site_value                ; [esp] = size descriptor
    pop     ebx                           ; ebx = desc
    mov     esi, [0x2E35A4]               ; backbuffer surface
    mov     edi, [0x2E35A8]               ; depth surface
    mov     eax, [0x2E359C]
    test    eax, eax
    jz      .d1
    mov     [eax + 0x10], ebx
.d1:mov     eax, [0x2E35A0]
    test    eax, eax
    jz      .d2
    mov     [eax + 0x10], ebx
    mov     ecx, [esi + 4]
    mov     [eax + 4], ecx                ; data = backbuffer data
    ; depth-memory descriptors (depth alias, RT7): logical dims with the DEPTH
    ; buffer's pitch (2x/4x wide under MSAA; the screen alias may point at the
    ; 1x resolve surface instead)
    mov     edx, ebx
    mov     ecx, [D3D_DEV + 0x219C + 0x10]   ; depth surface Size
    test    ecx, ecx
    jnz     .dp
    mov     ecx, [D3D_DEV + 0x2150 + 0x10]   ; else back buffer Size
.dp:test    ecx, ecx
    jz      .dpd
    and     ecx, 0xFF000000
    and     edx, 0x00FFFFFF
    or      edx, ecx
.dpd:
    mov     [g_res_depth_desc], edx
.d2:mov     eax, [0x2E35F0]
    test    eax, eax
    jz      .d3
    mov     [eax + 0x10], edx
    test    edi, edi
    jz      .d3
    mov     ecx, [edi + 4]
    mov     [eax + 4], ecx                ; data = depth data
.d3:mov     eax, [0x2E35F4]
    test    eax, eax
    jz      .d4
    push    esi
    push    edi
    mov     edi, eax
    mov     ecx, 6
    rep     movsd                         ; copy backbuffer surface struct
    pop     edi
    pop     esi
    test    edi, edi
    jz      .d4
    mov     ecx, [edi + 4]
    mov     [eax + 4], ecx                ; with depth data (as Halo does)
.d4:
    ; render target 7 (this copy) is the scratch target of the zoom blur
    ; ping-pong (0x6C460: screen -> RT7, then depth alias tex 7 -> bb). For any
    ; target but 0, rasterizer_set_render_target (0x7E8A0) takes the viewport
    ; from the surface SIZE - the physical (or AA) size - while the read-back
    ; alias 0x2E35F0 uses the logical size -> 480P WIDE/MSAA zoom showed the
    ; top-left 2/3 magnified ('zoom up-left'). Logical dims + real pitch here.
    mov     eax, [0x2E35F4]
    test    eax, eax
    jz      .d5
    mov     edx, [g_res_depth_desc]
    mov     [eax + 0x10], edx
.d5:
    ; quarter-size effect texture: recreate at W/2 x H/2 (not on a
    ; dynamic-resolution step: keep the MAX/2 texture, Halo draws/samples the
    ; W/2 x H/2 corner of it through the site constants)
    cmp     byte [g_halo_noq], 0
    jne     .q3
    push    dword [g_res_H]               ; knob arena_on -> the quarter + RT 2..6 live in the arena (gpu_arena.c)
    push    dword [g_res_W]
    call    OCC_arena_switch
    add     esp, 8
    test    eax, eax
    jnz     .q3
    mov     eax, [0x2E35B4]
    test    eax, eax
    jz      .q1
    push    eax
    call    D3D_RELEASE
.q1:mov     eax, [0x2E35AC]
    test    eax, eax
    jz      .q2
    push    eax
    call    D3D_RELEASE
.q2:mov     dword [0x2E35AC], 0
    mov     dword [0x2E35B4], 0
    push    0x2E35AC
    push    0                             ; pool
    push    0x12                          ; format (as Halo)
    push    1                             ; usage
    push    1                             ; levels
    mov     eax, [g_res_H]
    shr     eax, 1
    push    eax
    mov     eax, [g_res_W]
    shr     eax, 1
    push    eax
    call    D3D_CREATETEX
    mov     eax, [0x2E35AC]
    test    eax, eax
    jz      .q3
    push    0x2E35B4
    push    0
    push    eax
    call    D3D_GETSURFLEVEL
.q3:
    ; --- code/data sites
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    xor     eax, eax
    call    res_apply_sites
    pop     eax
    mov     cr0, eax
    popfd

    popad
    ret
g_halo_noq: db 0
ALIGN 4

; ---------------------------------------------------------------------------
