; 32_res_switch.asm - thin register/stack-preserving stubs and D3D ABI thunks
; for src/res_switch.c (#55 ASM->C migration).
; ---------------------------------------------------------------------------
res_switch:
    pushad
    push    eax
    push    res_sw_ctx
    call    OCC_res_switch_c
    add     esp, 8
    popad
    ret

; flush + wait until the GPU fetched everything (Put == GET); EAX / ECX / EDX clobbered
res_gpu_idle:
    push    res_sw_ctx
    call    OCC_res_gpu_idle_c
    add     esp, 4
    ret

; res_halo_apply: Halo window/title-safe globals, screen/depth/RT7 descriptors,
; quarter-size texture (unless g_halo_noq) and the resolution site table.
res_halo_apply:
    pushad
    push    res_sw_ctx
    call    OCC_res_halo_apply_c
    add     esp, 4
    popad
    ret

; --- thin ABI adapters for D3D/ASM helpers (cdecl for src/res_switch.c) ---
res_sw_is_flip_pending:
    mov     ecx, D3D_MINIPORT
    call    D3D_ISFLIPPENDING
    ret

res_sw_free_fb:
    mov     ecx, D3D_DEV
    call    D3D_FREEFB
    ret

res_sw_init_fb:
    push    dword [esp + 4]
    mov     ecx, D3D_DEV
    call    D3D_INITFB
    ret

res_sw_surfhelp:
    push    D3D_DEV + 0x2168
    call    D3D_SURFHELP
    ret

; #16/#1189/#1328: DIRQL-safe 1080i field-parity & Even-field base-restore hooks at
; d3d_set_crtc_start (0x185B00 / 0x185B78) and d3d_service_pcrtc_vblank (0x18A2AF / 0x18A350).
; Zero SSE/MMX/x87/stack use; OCC_g_1080_field_inv: 0=stock, 1=invert bit5, 2=clear bit5.
g_1080_odd_base:  dd 0                    ; un-offset base (base+0) when last Odd-field flip added +pitch
g_1080_even_fix:  dd 0                    ; count of non-flipping Even VBlanks restored to base+0

crtc_field_hook:
    mov     dx, 0x80C0
    in      al, dx
    cmp     byte [OCC_g_1080_field_inv], 1
    je      .inv
    ja      .zero
    jmp     0x00185B05
.inv:
    xor     al, 0x20
    jmp     0x00185B05
.zero:
    and     al, 0xDF
    jmp     0x00185B05

; #1328: hook 0x18A2AF (5B: 66 ba c0 80 ec) so 30 Hz Field-0 lock uses OCC_g_1080_field_inv.
vbl_field_hook:
    mov     dx, 0x80C0
    in      al, dx
    cmp     byte [OCC_g_1080_field_inv], 1
    je      .inv
    ja      .zero
    jmp     0x0018A2B4
.inv:
    xor     al, 0x20
    jmp     0x0018A2B4
.zero:
    and     al, 0xDF
    jmp     0x0018A2B4

; #1328: hook 0x185B78 (6B: mov [ebx+0x600800], eax) — record base+0 whenever Odd field wrote base+pitch.
crtc_start_write_hook:
    mov     [ebx + 0x600800], eax
    test    esi, 0x200000                 ; AV_FLAGS_INTERLACED?
    jz      .clr
    test    edi, edi                      ; Odd field (+pitch applied at 0x185B6F)?
    jz      .clr
    mov     edx, [esp + 0x10]             ; un-offset frontbuffer base (base+0)
    mov     [g_1080_odd_base], edx
    jmp     0x00185B7E
.clr:
    mov     dword [g_1080_odd_base], 0
    jmp     0x00185B7E

; #1328: hook 0x18A350 (6B: mov [edi+0x600100], ebx) — restore base+0 on non-flipping Even VBlank.
; Entry regs: EDI=0xFD000000, EBX=1, ESI=miniport; EAX/EDX dead.
vbl_noflip_even_fix:
    mov     eax, [g_1080_odd_base]
    test    eax, eax
    jz      .done
    mov     dx, 0x80C0
    in      al, dx
    cmp     byte [OCC_g_1080_field_inv], 1
    je      .inv
    ja      .even
    jmp     .chk
.inv:
    xor     al, 0x20
.chk:
    test    al, 0x20                      ; bit5 == 0 -> Even field?
    jnz     .done
.even:
    mov     eax, [g_1080_odd_base]
    mov     [edi + 0x600800], eax         ; NV_PCRTC_START = base+0 for Even field
    mov     dword [g_1080_odd_base], 0
    inc     dword [g_1080_even_fix]
.done:
    mov     [edi + 0x600100], ebx         ; displaced 6B instruction at 0x18A350
    jmp     0x0018A356

res_sw_set_video_mode:
    cmp     byte [0x00185B00], 0xE9       ; idempotent install under CLI + CR0.WP=0 (0 waivers)
    je      .hook_ok
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    mov     byte [0x00185B00], 0xE9
    mov     dword [0x00185B01], crtc_field_hook - 0x00185B05
    mov     byte [0x0018A2AF], 0xE9
    mov     dword [0x0018A2B0], vbl_field_hook - 0x0018A2B4
    mov     byte [0x00185B78], 0xE9
    mov     dword [0x00185B79], crtc_start_write_hook - 0x00185B7D
    mov     byte [0x00185B7D], 0x90
    mov     byte [0x0018A350], 0xE9
    mov     dword [0x0018A351], vbl_noflip_even_fix - 0x0018A355
    mov     byte [0x0018A355], 0x90
    pop     eax
    mov     cr0, eax
    popfd
.hook_ok:
    push    ebx
    mov     ebx, [esp + 8]                ; pp
    push    dword [esp + 12]              ; surfhelp return
    push    dword [ebx + 0x30]            ; interval
    push    dword [ebx + 0x08]            ; format
    push    dword [ebx + 0x28]            ; flags
    push    dword [ebx + 0x2C]            ; refresh
    push    dword [ebx + 0x04]            ; H
    push    dword [ebx + 0x00]            ; W
    mov     ecx, D3D_MINIPORT
    call    D3D_SETVIDEOMODE
    pop     ebx
    ret

res_sw_set_rt:
    push    dword [esp + 4]
    push    D3D_DEV + 0x2150
    call    D3D_SETRT
    ret

res_sw_clear_bb:
    push    0                             ; stencil
    push    0x3F800000                    ; z = 1.0
    push    0                             ; color
    push    3                             ; target | zbuffer
    push    0
    push    0
    call    D3D_CLEAR
    ret

res_sw_kickoff:
    mov     ecx, D3D_DEV
    call    D3D_KICKOFF
    ret

res_sw_site_desc:
    push    ebx
    push    edi
    sub     esp, 4
    mov     edi, esp
    mov     ebx, RK_DESC
    call    res_site_value                ; [esp] = size descriptor
    pop     eax
    pop     edi
    pop     ebx
    ret

res_sw_release:
    push    dword [esp + 4]
    call    D3D_RELEASE
    ret

res_sw_create_tex:
    push    0x2E35AC
    push    0                             ; pool
    push    0x12                          ; format (as Halo)
    push    1                             ; usage
    push    1                             ; levels
    push    dword [esp + 28]              ; H/2
    push    dword [esp + 28]              ; W/2
    call    D3D_CREATETEX
    ret

res_sw_get_surf_level:
    push    0x2E35B4
    push    0
    push    dword [esp + 12]              ; tex
    call    D3D_GETSURFLEVEL
    ret

res_sw_apply_sites_wp:
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    xor     eax, eax
    call    res_apply_sites               ; cli-bounded: fixed-size site table
    pop     eax
    mov     cr0, eax
    popfd
    ret

res_sw_res_compute:
    mov     eax, [esp + 4]                ; mode
    call    res_compute                   ; pushad/popad inside: EAX = mode on return
    ret

ALIGN 4
res_sw_ctx:
    dd D3D_DEV                            ; 0x000
    dd DYN_MODE                           ; 0x004
    dd RES_FALLBACK_MODE                  ; 0x008
    dd g_res_switch_mode                  ; 0x00C
    dd g_cur_dynmax                       ; 0x010
    dd g_cur_dynH                         ; 0x014
    dd g_res_depth_desc                   ; 0x018
    dd g_res_did_reset                    ; 0x01C
    dd g_force_reset                      ; 0x020
    dd g_halo_noq                         ; 0x024
    dd g_res_cur                          ; 0x028
    dd g_res_ms                           ; 0x02C
    dd g_cur_ms                           ; 0x030
    dd g_res_bbcount                      ; 0x034
    dd g_cur_bbcount                      ; 0x038
    dd g_dyn_maxH                         ; 0x03C
    dd g_dyn_H                            ; 0x040
    dd OCC_arena_on                       ; 0x044
    dd OCC_arena_app                      ; 0x048
    dd g_res_physW                        ; 0x04C
    dd g_cur_physW                        ; 0x050
    dd g_res_physH                        ; 0x054
    dd g_cur_physH                        ; 0x058
    dd g_res_flags                        ; 0x05C
    dd g_cur_flags                        ; 0x060
    dd g_boot_pp                          ; 0x064
    dd g_pp                               ; 0x068
    dd g_res_tmp                          ; 0x06C
    dd g_res_last_hr                      ; 0x070
    dd g_res_fallbacks                    ; 0x074
    dd g_req_msaa                         ; 0x078
    dd g_ir                               ; 0x07C
    dd g_hy_va                            ; 0x080
    dd g_res_switches                     ; 0x084
    dd g_res_pending                      ; 0x088
    dd g_res_W                            ; 0x08C
    dd g_res_H                            ; 0x090
    dd g_res_pitchW                       ; 0x094
    dd g_resolve_va                       ; 0x098
    dd g_resolve_surf                     ; 0x09C
    dd res_sw_res_compute                 ; 0x0A0
    dd OCC_gown_res_begin                 ; 0x0A4
    dd OCC_gown_res_end                   ; 0x0A8
    dd res_sw_is_flip_pending             ; 0x0AC
    dd D3D_BLOCKVBLANK                    ; 0x0B0
    dd hybrid_free                        ; 0x0B4
    dd resolve_free                       ; 0x0B8
    dd gsurf_mode_switch_free             ; 0x0BC
    dd tile1080_apply                     ; 0x0C0
    dd res_sw_free_fb                     ; 0x0C4
    dd res_sw_init_fb                     ; 0x0C8
    dd res_sw_surfhelp                    ; 0x0CC
    dd res_sw_set_video_mode              ; 0x0D0
    dd res_sw_set_rt                      ; 0x0D4
    dd res_sw_clear_bb                    ; 0x0D8
    dd clear_front_buffers                ; 0x0DC
    dd resolve_alloc                      ; 0x0E0
    dd hybrid_alloc                       ; 0x0E4
    dd aa1x_alloc                         ; 0x0E8
    dd res_sw_kickoff                     ; 0x0EC
    dd D3D_WAITSTEP                       ; 0x0F0
    dd res_sw_site_desc                   ; 0x0F4
    dd OCC_arena_switch                   ; 0x0F8
    dd res_sw_release                     ; 0x0FC
    dd res_sw_create_tex                  ; 0x100
    dd res_sw_get_surf_level              ; 0x104
    dd res_sw_apply_sites_wp              ; 0x108

g_res_switch_mode: dd 0
g_cur_dynmax:      dd 0
g_cur_dynH:        dd 0
g_res_depth_desc:  dd 0
g_res_did_reset:   dd 0
g_force_reset:     dd 0
g_halo_noq:        db 0
ALIGN 4

; ---- Merged from retired src/asm/51_fb_pool.asm (#1335/#55) ----
fb_pool_init            equ OCC_fb_pool_init
fb_pool_alloc           equ OCC_fb_pool_alloc
fb_pool_free            equ OCC_fb_pool_free
g_fbpool_base           equ OCC_g_fbpool_base
g_fbpool_bump           equ OCC_g_fbpool_bump
g_fbpool_live           equ OCC_g_fbpool_live
g_fbpool_kernel         equ OCC_g_fbpool_kernel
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

gsurf_mode_switch_free:
    pushad
    call    occ_xsave
    call    OCC_gsurf_mode_free_all
    call    occ_xrest
    popad
    ret

loading_override_tick:
    pushad
    call    OCC_loading_tick
    popad
    ret

loading_override_present:
    pushad
%ifdef PLAYTEST
    mov     al, [g_loading_seen]
    mov     [g_pt_loading], al
%endif
    call    OCC_loading_present
    test    eax, eax
    jz      .x
    call    res_request_for_map
.x: popad
    ret

; ---------------------------------------------------------------------------
