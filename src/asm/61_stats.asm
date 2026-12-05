; stats
; ---------------------------------------------------------------------------
stats_tick:
    pushad
    inc     dword [st_frames]
    call    HALO_GETTICKCOUNT             ; ms since boot (clock interrupt, CPU-speed independent)
    mov     ecx, eax
    cmp     dword [st_t0], 0
    jne     .have
    mov     [st_t0], ecx
    mov     dword [st_frames], 0
    jmp     .x
.have:
    sub     eax, [st_t0]
    cmp     eax, 1000
    jb      .x
    ; fps*10 = frames*10000/ms
    mov     ebx, eax
    mov     [st_t0], ecx
    mov     eax, [st_frames]
    imul    eax, eax, 10000
    xor     edx, edx
    div     ebx
    mov     [st_fps10], eax
    mov     dword [st_frames], 0
    mov     eax, [g_tear_cnt]                 ; late frames flipped at once / s
    mov     [st_tears], eax
    mov     dword [g_tear_cnt], 0
    mov     eax, [OCC_ip_peak]                ; most objects interpolated in a frame
    mov     [st_ip], eax
    mov     dword [OCC_ip_peak], 0
    call    mem_query
    call    stats_build
.x: popad
    ret

; mem_query: MmQueryStatistics (kernel ordinal 181) -> st_mmstats
; (called ordinal 49 = HalReturnToFirmware here by mistake -> reboot)
mem_query:
    pushad
    mov     edi, [ptr_MmQueryStatistics]
    test    edi, edi
    jz      .x
    mov     dword [st_mmstats], 36        ; MM_STATISTICS.Length
    push    st_mmstats
    call    edi                           ; stdcall, ret 4
.x: popad
    ret

; stats_build: the overlay text (src/pf_ov.c pf_ov_build, #349: the formatter and the wrap) -> st_text, wrapped lines. .src lists the asm-owned data the formatter
; reads and clears, one pointer each, in the order of the OVS_ enum of pf_ov.c.
stats_build:
    pushad
    push    .src
    call    OCC_pf_ov_build
    add     esp, 4
    mov     dword [st_ready], 1
    popad
    ret
.src:
    dd set_stats, set_pstats, st_text, st_fps10, st_tears, st_ip, st_mmstats, g_res_W, g_res_H, g_cur_ms, g_res_cur
    dd g_dyn_H, g_dyn_maxH, g_dyn_changes, g_vis_dbg_exp, g_vis_dbg_raw, g_gt_n, g_gt_span, g_gt_msp, g_gt_per, g_gt_nper
    dd g_gt_us, g_gt_cpu, g_gt_frames, g_tsc_per_us, g_ovl_cyc, g_ovl_gus, g_ovl_gn, g_vw_cyc, g_xs_cull, g_xs_upsc
    dd g_gm_last_us, g_popts_on, g_lsc_last_n, g_lsc_last_c, g_lsc_last_k, g_lgt_last_t, g_lgt_last_us, g_lgt_last_m, g_lgt_last_n
    dd g_vis_late_l, g_occ_on, g_oc_n, g_oc_sum, ab_slots, g_ip_en, g_ld_gpu, g_ld_vbl, g_ld_slp, g_ld_frame, g_ld_n, g_st_x1, s_st_bld, st_wbuf
%ifdef HANGG
    dd ld_dev_prev
%endif

; dbg_draw_overlay: called right after widget_render_all (UI coordinate space)
dbg_draw_overlay:
    cmp     dword [g_cap_state], 0        ; screenshot-keys capture prompt
    je      .nocap
    pushad
    pushfd
    mov     eax, g_cap_text_wait
    cmp     dword [g_cap_state], 1
    je      .ct
    mov     eax, g_cap_text_rec
    cmp     dword [g_cap_state], 2
    je      .ct
    mov     eax, g_cap_text_done
.ct:mov     [st_draw_text], eax
    mov     dword [st_draw_bounds], st_cap_bounds
    cmp     dword [g_st_x1], 632
    je      .c4
    mov     dword [st_draw_bounds], st_cap_bounds_w
.c4:call    .draw
    popfd
    popad
.nocap:
%ifdef PLAYTEST
    call    pt_draw                       ; snapshot notice, build tag in the pause menu
%endif
%ifdef SHB_DEV
    cmp     dword [OCC_shb_padon], 0      ; task 215: the owner's shadow-batch switch label, always visible (src/shd_batch.c)
    je      .nshb
    cmp     word [OCC_shb_ltext], 0
    je      .nshb
    pushad
    pushfd
    mov     dword [st_draw_text], OCC_shb_ltext
    mov     dword [st_draw_bounds], st_shb_bounds
    cmp     dword [g_st_x1], 632
    je      .sb4
    mov     dword [st_draw_bounds], st_shb_bounds_w
.sb4:call   .draw
    popfd
    popad
.nshb:
%endif
    mov     al, [set_stats]
    or      al, [set_pstats]
    jz      .r
    cmp     dword [st_ready], 0
    je      .r
    pushad
    pushfd
    ; one draw per line (NUL separated, empty line ends), lines
    ; ST_LINE_H apart, x from 8 to g_st_x1 (632 in 4:3, 848 in the 16:9 layout)
    mov     dword [st_draw_text], st_text
    mov     dword [st_draw_bounds], st_lbounds
    mov     ax, [st_bounds + 2]
    mov     [st_lbounds + 2], ax
    mov     eax, [g_st_x1]
    mov     [st_lbounds + 6], ax
    mov     ebx, [st_bounds]              ; y0 (low word)
    mov     ebp, 30                       ; at most 30 lines (wrapped lines)
.ln:mov     esi, [st_draw_text]
    cmp     word [esi], 0
    je      .ld
    mov     [st_lbounds], bx
    lea     eax, [ebx + ST_LINE_H + 6]
    mov     [st_lbounds + 4], ax
    push    ebx
    push    ebp
    call    .draw
    pop     ebp
    pop     ebx
    mov     esi, [st_draw_text]
.nx:lodsw
    test    ax, ax
    jnz     .nx
    mov     [st_draw_text], esi
    add     ebx, ST_LINE_H
    dec     ebp
    jnz     .ln
.ld:
    popfd
    popad
.r: ret
.draw:
    ; font tag for the current map (tag array changes on every map load)
    mov     eax, [G_TAG_ARRAY]
    cmp     eax, [st_font_map]
    je      .havefont
    mov     [st_font_map], eax
    push    s_font_name
    mov     edi, 0x666F6E74               ; 'font'
    call    HALO_TAG_LOADED
    mov     [st_font], eax
.havefont:
    mov     ecx, [st_font]
    cmp     ecx, -1
    je      .x
    push    0                             ; flags
    push    0                             ; justification left
    push    -1                            ; style
    mov     eax, st_color
    call    HALO_SET_DRAW_MODE
    push    dword [st_draw_text]
    push    0
    push    0
    mov     eax, [st_draw_bounds]
    xor     ebx, ebx
    call    HALO_TEXT_RENDER
.x: ret

ALIGN 4
st_frames:    dd 0
st_t0:        dd 0
st_fps10:     dd 0
st_ready:     dd 0
st_font:      dd -1
st_font_map:  dd 0
    FR_GUARD_BEGIN st_mmstats
st_mmstats:   times 9 dd 0
    FR_GUARD_END st_mmstats
    FR_GUARD_BEGIN st_color
st_color:     dd 1.0, 1.0, 1.0, 0.2       ; a, r, g, b (yellow)
    FR_GUARD_END st_color
    FR_GUARD_BEGIN st_bounds
st_bounds:    dw 6, 8, 40, 632            ; y0, x0, y1, x1 (UI space)
    FR_GUARD_END st_bounds
    FR_GUARD_BEGIN st_cap_bounds
st_cap_bounds: dw 220, 120, 260, 632      ; capture prompt
    FR_GUARD_END st_cap_bounds
    FR_GUARD_BEGIN st_cap_bounds_w
st_cap_bounds_w: dw 293, 303, 347, 985    ; same, 1138x640 layout
    FR_GUARD_END st_cap_bounds_w
%ifdef SHB_DEV
    FR_GUARD_BEGIN st_shb_bounds
st_shb_bounds:   dw 428, 150, 450, 632    ; task 215: the shadow-batch switch label (bottom, right of the motion sensor; 210d's slot)
    FR_GUARD_END st_shb_bounds
    FR_GUARD_BEGIN st_shb_bounds_w
st_shb_bounds_w: dw 580, 240, 606, 985    ; same, 1138x640 layout
    FR_GUARD_END st_shb_bounds_w
%endif
    FR_GUARD_BEGIN st_lbounds
st_lbounds:   dw 0, 0, 0, 0               ; current overlay line
    FR_GUARD_END st_lbounds
ST_LINE_H     equ 15
g_st_x1:      dd 632                      ; overlay right edge (dbg_overlay_late)
ALIGN 4
st_draw_text:   dd 0
st_draw_bounds: dd 0
s_font_name:  db 'ui\small_ui', 0
s_st_bld:     db '  ', BUILD_TAG, 0
st_tears:     dd 0
st_ip:        dd 0
ALIGN 4
    FR_GUARD_BEGIN st_wbuf
st_wbuf:      times 4096 dw 0                ; the wrap output (pf_ov.c ov_wrap)
    FR_GUARD_END st_wbuf
    FR_GUARD_BEGIN st_text
st_text:      times 4096 dw 0
    FR_GUARD_END st_text
