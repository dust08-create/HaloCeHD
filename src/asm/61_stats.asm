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
    xor     eax, eax                          ; latch and clear: late frames flipped at once / s (the profiling module's TEAR sum)
    xchg    eax, [OCC_pf_s_tear]
    mov     [st_tears], eax
    xor     eax, eax                          ; most objects interpolated in a frame
    xchg    eax, [OCC_ip_peak]
    mov     [st_ip], eax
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
    inc     dword [st_ready]                  ; nonzero from the first build on (only tested against 0)
    popad
    ret
.src:
    dd OCC_pf_ov_lv, OCC_set_pstats, st_text, st_fps10, st_tears, st_ip, st_mmstats, g_res_W, g_res_H, g_cur_ms, g_res_cur
    dd OCC_g_dyn_H, OCC_g_dyn_maxH, OCC_g_dyn_changes, g_gt_frames, g_tsc_per_us, OCC_set_vsync, g_cur_physW
    dd OCC_g_popts_on, g_lsc_last_n, g_lsc_last_c, g_lsc_last_k, g_lgt_last_t, g_lgt_last_us, g_lgt_last_m, g_lgt_last_n
    dd g_occ_on, g_oc_n, g_oc_sum, OCC_ab_slots, g_ip_en, g_ld_gpu, OCC_pf_s_vbl, g_ld_frame, g_ld_n, g_st_x1, s_st_bld, st_wbuf
%ifdef DEVFLAV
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
%ifndef SHB_DEV
    cmp     word [OCC_ab_osd_text], 0     ; #1382: live BACK+D-Pad L/R A/B badge (always visible when active)
    je      .nab
    pushad
    pushfd
    mov     dword [st_draw_text], OCC_ab_osd_text
    mov     dword [st_draw_bounds], st_ab_bounds
    cmp     dword [g_st_x1], 632
    je      .ab4
    mov     dword [st_draw_bounds], st_ab_bounds_w
.ab4:call   .draw
    popfd
    popad
.nab:
%endif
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
%ifdef PLAYTEST
    mov     eax, [OCC_g_h7_crash_ui]      ; #987 PR 3c / #1367: centered crash or 64MB SIM OOM banner
    or      eax, [OCC_g_sim64_oom_hit]
    jz      .ncrash
    cmp     word [OCC_g_h7_crash_banner_wstr], 0
    je      .ncrash
    pushad
    pushfd
    mov     dword [st_draw_text], OCC_g_h7_crash_banner_wstr
    mov     dword [st_draw_bounds], st_crash_bounds
    cmp     dword [g_st_x1], 632
    je      .cr4
    mov     dword [st_draw_bounds], st_crash_bounds_w
.cr4:
    cmp     dword [OCC_g_sim64_oom_hit], 0
    je      .cr4_y
    call    .draw_red
    jmp     .cr4_d
.cr4_y:
    call    .draw
.cr4_d:
    popfd
    popad
.ncrash:
%elifdef DEVFLAV
    mov     eax, [OCC_g_h7_crash_ui]      ; #987 PR 3c / #1367: centered crash or 64MB SIM OOM banner
    or      eax, [OCC_g_sim64_oom_hit]
    jz      .ncrash
    cmp     word [OCC_g_h7_crash_banner_wstr], 0
    je      .ncrash
    pushad
    pushfd
    mov     dword [st_draw_text], OCC_g_h7_crash_banner_wstr
    mov     dword [st_draw_bounds], st_crash_bounds
    cmp     dword [g_st_x1], 632
    je      .cr4
    mov     dword [st_draw_bounds], st_crash_bounds_w
.cr4:
    cmp     dword [OCC_g_sim64_oom_hit], 0
    je      .cr4_y
    call    .draw_red
    jmp     .cr4_d
.cr4_y:
    call    .draw
.cr4_d:
    popfd
    popad
.ncrash:
%endif
    mov     al, [OCC_pf_ov_lv]
    or      al, [OCC_set_pstats]
    jz      .r
.st_ok:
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
    mov     edx, st_color
    jmp     .draw_col
%ifdef PLAYTEST
.draw_red:
    mov     edx, st_color_red
    jmp     .draw_col
%elifdef DEVFLAV
.draw_red:
    mov     edx, st_color_red
    jmp     .draw_col
%endif
.draw_col:
    ; font tag for the current map (tag array changes on every map load)
    mov     eax, [G_TAG_ARRAY]
    cmp     eax, [OCC_st_font_map]
    je      .havefont
    push    edx
    mov     [OCC_st_font_map], eax
    push    s_font_name
    mov     edi, 0x666F6E74               ; 'font'
    call    HALO_TAG_LOADED
    mov     [st_font], eax
    pop     edx
.havefont:
    mov     ecx, [st_font]
    cmp     ecx, -1
    je      .x
    push    0                             ; flags
    push    0                             ; justification left
    push    -1                            ; style
    mov     eax, edx
    call    HALO_SET_DRAW_MODE
    push    dword [st_draw_text]
    push    0
    push    0
    mov     eax, [st_draw_bounds]
    xor     ebx, ebx
    call    HALO_TEXT_RENDER
.x: ret

ALIGN 4
; the zero-initialized stats state (st_frames .. st_lbounds, 80 B) is in the virtual BSS below (#843)
st_font:      dd -1
st_color:     dd 1.0, 1.0, 1.0, 0.2       ; a, r, g, b (yellow)
st_bounds:    dw 6, 8, 40, 632            ; y0, x0, y1, x1 (UI space)
st_cap_bounds: dw 220, 120, 260, 632      ; capture prompt
st_cap_bounds_w: dw 333, 374, 387, 1056   ; same, 1280x720 layout
%ifdef PLAYTEST
st_color_red:      dd 1.0, 1.0, 0.12, 0.12 ; #1367: bright red 64MB SIM OOM alert
st_crash_bounds:   dw 216, 40, 264, 600   ; #987 PR 3c: dead-center 4:3 (640x480)
st_crash_bounds_w: dw 336, 240, 384, 1040 ; same, 1280x720 widescreen layout
%ifndef SHB_DEV
st_ab_bounds:      dw 428, 100, 450, 632  ; #1382: live BACK+D-Pad L/R A/B cycle badge
st_ab_bounds_w:    dw 652, 240, 678, 1080 ; same, 1280x720 widescreen layout
%endif
%elifdef DEVFLAV
st_color_red:      dd 1.0, 1.0, 0.12, 0.12 ; #1367: bright red 64MB SIM OOM alert
st_crash_bounds:   dw 216, 40, 264, 600   ; #987 PR 3c: dead-center 4:3 (640x480)
st_crash_bounds_w: dw 336, 240, 384, 1040 ; same, 1280x720 widescreen layout
%endif
%ifdef SHB_DEV
st_shb_bounds:   dw 428, 150, 450, 632    ; task 215: the shadow-batch switch label (bottom, right of the motion sensor; 210d's slot)
st_shb_bounds_w: dw 652, 280, 678, 1080   ; same, 1280x720 layout
%endif
ST_LINE_H     equ 15
g_st_x1:      dd 632                      ; overlay right edge (dbg_overlay_late)
ALIGN 4
s_font_name:  db 'ui\small_ui', 0
s_st_bld:     db '  ', BUILD_TAG, 0
ALIGN 4
%ifdef PLAYTEST
OV_TEXT_N     equ 4096
%else
OV_TEXT_N     equ 2048
%endif
; #843 S2 + #889: virtual-only BSS at the top of .cave: no emitted bytes, so asm_end (and
; xbe/release/bytes) drops by ASM_BSS_SIZE, and the XBE loader zero-fills [RawSize, VirtualSize) at boot.
; $$ is the cave org. The C module must end at or below asm_bss_start (the #843 spec 3.4 build check).
ASM_BSS_SIZE  equ 80 + 4*OV_TEXT_N + 4096 + 9*GM_N*4 + (32 + 24 + 72 + (LSC_MK+1)*4 + 64 + 68)*4 + 8 + 16384 + 8192
asm_bss_start equ $$ + CAVE_SIZE - ASM_BSS_SIZE
asm_bss_end   equ $$ + CAVE_SIZE
st_frames     equ asm_bss_start                 ; stats state, zero-filled at boot (80 B: 9 dwords, st_mmstats, st_lbounds)
st_t0         equ st_frames + 4
st_fps10      equ st_t0 + 4
st_ready      equ st_fps10 + 4
st_font_map   equ st_ready + 4
st_draw_text  equ st_font_map + 4
st_draw_bounds equ st_draw_text + 4
st_tears      equ st_draw_bounds + 4
st_ip         equ st_tears + 4
st_mmstats    equ st_ip + 4                     ; 9 dwords (mem_query)
st_lbounds    equ st_mmstats + 36               ; current overlay line (4 words)
vc_s_buf      equ asm_bss_start + 80            ; occ_draw.c: 512*8 floats (16384 B, 16-byte aligned)
htab_buf      equ vc_s_buf + 16384              ; occ_level.c: 4096 u16 (8192 B)
occ_xmm       equ htab_buf + 8192               ; 45_occ_glue: 32 dwords (16-byte aligned)
lsc_xmm       equ occ_xmm + 32*4                ; 45_occ_glue: 24 dwords
lsc_cvt       equ lsc_xmm + 24*4                ; 45_occ_glue: 17*4 dwords
lsc_mb        equ lsc_cvt + 17*4*4              ; 45_occ_glue: (LSC_MK+1)*4 dwords
lsc_mrect     equ lsc_mb + (LSC_MK+1)*4*4       ; 45_occ_glue: 8*4 dwords
lsc_sbuf      equ lsc_mrect + 8*4*4             ; 45_occ_glue: 8*4 dwords
lsc_pa        equ lsc_sbuf + 8*4*4              ; 45_occ_glue: 12*3 dwords
lsc_pb        equ lsc_pa + 12*3*4               ; 45_occ_glue: 12*3 dwords
g_gm_tsc      equ lsc_pb + 12*3*4               ; 49_gpu_markers: 3*GM_N dwords
gt_tsa        equ g_gm_tsc + 3*GM_N*4           ; 49_gpu_markers: GM_N dwords
gt_tsc        equ gt_tsa + GM_N*4               ; 49_gpu_markers: GM_N dwords
gt_wts        equ gt_tsc + GM_N*4               ; 49_gpu_markers: GM_N dwords
g_gm_wts      equ gt_wts + GM_N*4               ; 49_gpu_markers: 3*GM_N dwords
g_ini_buf     equ g_gm_wts + 3*GM_N*4 + 8       ; 60_debug_tools: 4096 bytes (+8 keeps 16-byte align)
st_wbuf       equ g_ini_buf + 4096              ; the wrap output (pf_ov.c ov_wrap)
st_text       equ st_wbuf + 2*OV_TEXT_N
; Compile-time assert st_text + 2*OV_TEXT_N == $$ + CAVE_SIZE (zero bytes emitted; negative TIMES fails assembly)
times (st_text + 2*OV_TEXT_N) - ($$ + CAVE_SIZE) db 0
times ($$ + CAVE_SIZE) - (st_text + 2*OV_TEXT_N) db 0
