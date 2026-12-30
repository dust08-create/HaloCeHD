; 49_gpu_markers.asm - thin register/stack-preserving stubs, ABI adapters,
; equates, and data labels for src/gpu_markers.c (#55 ASM->C migration).
; All 6 raw rdtsc sites moved to pf_now() in src/gpu_markers.c.
; ---------------------------------------------------------------------------
HY_SLOT0 equ 0x710  ; report slot registry: 40_gpu_timing.asm
PP_SLOT0 equ 0x720  ; report slot registry: 40_gpu_timing.asm
LM_SLOT0 equ 0x44E  ; report slot registry: 40_gpu_timing.asm

; #1321 (#55 Wave 3B): wait-booking and profiler marker aliases (frame_waits.c / pf.c)
g_ld_gpu       equ OCC_g_ld_gpu
g_ld_frame     equ OCC_g_ld_frame
g_ld_n         equ OCC_g_ld_n
g_gw_w3        equ OCC_g_gw_w3
g_gw_w10       equ OCC_g_gw_w10
g_lm_us        equ OCC_g_lm_us
g_wait_run     equ OCC_g_wait_run
g_gw_gpu       equ OCC_g_gw_gpu
g_gpu_fr_us    equ OCC_g_gpu_fr_us
g_wait_all     equ OCC_g_wait_all
g_ovl_fr       equ OCC_g_ovl_fr
g_gmark        equ OCC_g_gmark
g_gm_samp      equ OCC_g_gm_samp
g_gm_cheap_set equ OCC_g_gm_cheap_set
g_gm_cheap     equ OCC_g_gm_cheap
g_gm_kick      equ OCC_g_gm_kick
g_gm_t0        equ OCC_g_gm_t0
g_gm_cyc       equ OCC_g_gm_cyc
%ifdef DEVFLAV
ld_dev_prev    equ OCC_ld_dev_prev
%endif

; LIMIT: Halo's frame limiter 0xBB060 (moved from retired 47_waits_limiter.asm next to lm_gmark).
lim_wrap:
    pushad
    cmp     dword [D3D_DEV_PTR], 0
    je      .nk
    call    lm_gmark
    mov     ecx, D3D_DEV
    call    D3D_KICKOFF
.nk:popad
%ifdef TELEM
    call    telem_burn
%endif
    pushfd
    cld
    push    eax
    push    ecx
    push    edx
    push    dword [g_cur_physH]
    call    OCC_tb_skip_lim_c
    add     esp, 4
    test    eax, eax
    pop     edx
    pop     ecx
    pop     eax
    jz      .do_lim
    popfd
    ret
.do_lim:
    popfd
    push    eax
    push    edx
    push    byte 5
    call    OCC_wl_begin
    add     esp, 4
    pop     edx
    pop     eax
    call    0x0BB060
    push    eax
    push    edx
    push    byte 5
    call    OCC_wl_end
    add     esp, 4
    pop     edx
    pop     eax
    ret

ovl_gmark:
    pushad
    push    gm_ctx
    call    OCC_ovl_gmark_c
    add     esp, 4
    popad
    ret

; hy_gmark: EAX = 0 before / 1 after the dynamic-resolution upscale
hy_gmark:
    pushad
    push    eax
    push    gm_ctx
    call    OCC_hy_gmark_c
    add     esp, 8
    popad
    ret

; #1171: fl0_gmark: report right before D3D_PRESENT (slot GM_FL0_SLOT0 + set)
fl0_gmark:
    pushad
    push    gm_ctx
    call    OCC_fl0_gmark_c
    add     esp, 4
    popad
    ret

; pp_gmark: report right after D3D_PRESENT (slot PP_SLOT0 + set)
pp_gmark:
    pushad
    push    gm_ctx
    call    OCC_pp_gmark_c
    add     esp, 4
    popad
    ret

; lm_gmark: from lim_wrap, BEFORE its kick
lm_gmark:
    pushad
    push    gm_ctx
    call    OCC_lm_gmark_c
    add     esp, 4
    popad
    ret

; gpu_mark: EAX = marker (all registers preserved).
gpu_mark:
%ifdef TELEM
    mov     [tl_dc_phase], eax                ; draw-call counter phase
    cmp     eax, GM_PRESENT                   ; render-target map probe window (62_telem.asm rt74_frame)
    jne     .r74
    push    eax
    call    rt74_frame
    pop     eax
.r74:
    push    eax                               ; CPU slow-down burn point at every phase marker
    xor     eax, eax
    call    telem_burn_pt
    pop     eax
    CV0_CALL1 OCC_cv0_mark, eax               ; culler v2 V0, this marker's push position (src/dev/cv0.c)
%endif
    pushad
    push    eax
    push    gm_ctx
    call    OCC_gpu_mark_c
    add     esp, 8
    popad
    ret

; gpu_frame: after Present. Accumulates the set of frame-2 (= the next set).
gpu_frame:
    pushad
    push    gm_ctx
    call    OCC_gpu_frame_c
    add     esp, 4
    popad
    ret

; GPU clock calibration. EAX = GPU ns, ESI = CPU TSC of the same period. Keeps all regs.
gcal_feed:
    pushad
    push    esi
    push    eax
    push    gm_ctx
    call    OCC_gcal_feed_c
    add     esp, 12
    popad
    ret

; EAX = GPU ns -> calibrated us. Keeps ECX; clobbers EDX.
gns_us:
    push    ecx
    push    eax
    push    gm_ctx
    call    OCC_gns_us_c
    add     esp, 8
    pop     ecx
    ret

; --- thin cdecl ABI adapters for D3D/ASM helpers ---
gm_end_begin_vis:
    push    dword [esp + 4]
    call    D3D_END_VIS
    call    D3D_BEGIN_VIS
    ret

gm_gown_stamp:
    push    dword [esp + 8]                   ; region
    push    dword [esp + 8]                   ; slot
    call    OCC_gown_stamp
    add     esp, 8
    ret

gm_kickoff:
    mov     ecx, D3D_DEV
    call    D3D_KICKOFF
    ret

gm_get_vis_res:
    push    dword [esp + 12]                  ; ts
    push    dword [esp + 12]                  ; cnt
    push    dword [esp + 12]                  ; slot
    call    0x1810F0                          ; D3D GetVisibilityTestResult
    ret

gm_pf_gpu_busy:
    call    occ_xsave
    call    OCC_pf_gpu_busy                   ; -> pf_gpu_busy_last (0 = no estimate)
    call    occ_xrest
    ret

; marker sets for bisecting the MSAA + PERF STATS artefact
%define GMB(m) (1 << (m))
GM_OLD      equ GMB(GM_SKY)|GMB(GM_PREP)|GMB(GM_OBJ)|GMB(GM_BSP1)|GMB(GM_FLR)|GMB(GM_P1)|GMB(GM_FXP)|GMB(GM_POST)|GMB(GM_SCOPEA)|GMB(GM_SCOPEB)|GMB(GM_PRESENT)
GM_LITG     equ GMB(GM_LGT)|GMB(GM_DC1)|GMB(GM_SHD)|GMB(GM_DC2)|GMB(GM_SPL)
GM_BSPG     equ GMB(GM_P2)|GMB(GM_P3)|GMB(GM_P4)|GMB(GM_TRS)|GMB(GM_P6)
GM_FXG      equ GMB(GM_TR1)|GMB(GM_WAT)|GMB(GM_TR2)|GMB(GM_FOG)
GM_NSETS    equ 8
GM_LITE     equ 7                             ; STATS LIGHT (GPU load only)
gm_sets:    dd (1 << GM_N) - 1                ; 0 ALL
            dd GM_OLD                         ; 1 OLD (= markers)
            dd GM_OLD | GMB(GM_WB)            ; 2 OLD+CLR
            dd GM_OLD | GM_LITG               ; 3 OLD+LIT
            dd GM_OLD | GM_BSPG               ; 4 OLD+BSPN
            dd GM_OLD | GM_FXG                ; 5 OLD+FX
            dd GMB(GM_PRESENT)                ; 6 NONE (only the end-of-frame marker)
            dd GMB(GM_WB) | GMB(GM_PRESENT)   ; 7 LITE: window begin + end (GPU load)
g_gm_sel    equ OCC_g_gm_sel                  ; C-owned (src/pf.c)

ALIGN 4
gm_ctx:
    dd D3D_DEV                                ; 0x000
    dd GM_N                                   ; 0x004
    dd GM_PH                                  ; 0x008
    dd GM_SLOT0                               ; 0x00C
    dd OVL_SLOT0                              ; 0x010
    dd HY_SLOT0                               ; 0x014
    dd PP_SLOT0                               ; 0x018
    dd LM_SLOT0                               ; 0x01C
    dd GM_WB                                  ; 0x020
    dd GM_SKY                                 ; 0x024
    dd GM_LGT                                 ; 0x028
    dd GM_SCOPEA                              ; 0x02C
    dd GM_SCOPEB                              ; 0x030
    dd GM_PRESENT                             ; 0x034
    dd GOR_MARK                               ; 0x038
    dd OCC_set_pstats                         ; 0x03C
    dd g_gmark                                ; 0x040
    dd g_gm_cheap                             ; 0x044
    dd g_gm_kick                              ; 0x048
    dd g_ovl_iss                              ; 0x04C
    dd g_hy_iss                               ; 0x050
    dd hy_open                                ; 0x054
    dd g_pp_iss                               ; 0x058
    dd g_lm_iss                               ; 0x05C
    dd hy_c0                                  ; 0x060
    dd hy_w0                                  ; 0x064
    dd g_lm_tsc                               ; 0x068
    dd g_hy_ts0                               ; 0x06C
    dd g_hy_te                                ; 0x070
    dd g_lm_ts                                ; 0x074
    dd gm_sets                                ; 0x078
    dd g_gm_sel                               ; 0x07C
    dd g_gm_set                               ; 0x080
    dd g_gm_mask                              ; 0x084
    dd gt_issued                              ; 0x088
    dd gt_ts                                  ; 0x08C
    dd gt_cnt                                 ; 0x090
    dd gt_tpu                                 ; 0x094
    dd g_wait_run                             ; 0x098
    dd g_gt_frames                            ; 0x09C
    dd g_gt_prev                              ; 0x0A0
    dd g_gt_cprev                             ; 0x0A4
    dd g_gcal                                 ; 0x0A8
    dd gcal_c                                 ; 0x0AC
    dd gcal_g                                 ; 0x0B0
    dd g_gm_t0                                ; 0x0B4
    dd g_gm_cyc                               ; 0x0B8
    dd g_gm_tsc                               ; 0x0BC
    dd g_gm_wts                               ; 0x0C0
    dd gt_tsa                                 ; 0x0C4
    dd gt_tsc                                 ; 0x0C8
    dd gt_wts                                 ; 0x0CC
    dd g_tsc_per_us                           ; 0x0D0
    dd g_xs_upsc                              ; 0x0D4
    dd g_xs_cull                              ; 0x0D8
    dd g_lm_us                                ; 0x0DC
    dd g_gpu_fr_us                            ; 0x0E0
    dd g_clr_n                                ; 0x0E4
    dd g_clr_skip                             ; 0x0E8
    dd g_clr_last_n                           ; 0x0EC
    dd g_clr_last_s                           ; 0x0F0
    dd OCC_g_lsc_sc                           ; 0x0F4
    dd OCC_g_lsc_cov                          ; 0x0F8
    dd OCC_g_lsc_calls                        ; 0x0FC
    dd OCC_g_lsc_cone                         ; 0x100
    dd OCC_g_lsc_last_n                       ; 0x104
    dd OCC_g_lsc_last_c                       ; 0x108
    dd OCC_g_lsc_last_k                       ; 0x10C
    dd OCC_g_lgt_tn                           ; 0x110
    dd OCC_g_lgt_tc                           ; 0x114
    dd OCC_g_lgt_skipd                        ; 0x118
    dd OCC_g_lgt_tcyc                         ; 0x11C
    dd OCC_g_lgt_multi                        ; 0x120
    dd OCC_g_lgt_near                         ; 0x124
    dd OCC_g_lgt_last_t                       ; 0x128
    dd OCC_g_lgt_last_k                       ; 0x12C
    dd OCC_g_lgt_last_us                      ; 0x130
    dd OCC_g_lgt_last_m                       ; 0x134
    dd OCC_g_lgt_last_n                       ; 0x138
    dd OCC_pf_u_mk                            ; 0x13C
    dd OCC_pf_u_upsc                          ; 0x150
    dd OCC_pf_s_ovlg                          ; 0x154
    dd OCC_pf_p_ovlg                          ; 0x158
    dd OCC_pf_s_span                          ; 0x15C
    dd OCC_pf_s_busy                          ; 0x160
    dd OCC_pf_p_busy                          ; 0x164
    dd OCC_pf_s_per                           ; 0x168
    dd OCC_pf_p_per                           ; 0x16C
    dd OCC_pf_gph_us                          ; 0x170
    dd OCC_pf_gph_cpu                         ; 0x174
    dd OCC_pf_ovl_us                          ; 0x178
    dd OCC_pf_hy_us                           ; 0x17C
    dd OCC_pf_pp_us                           ; 0x180
    dd OCC_pf_lm_ok                           ; 0x184
    dd OCC_pf_lm_g                            ; 0x188
    dd OCC_pf_lm_c                            ; 0x18C
    dd OCC_pf_ph
    dd OCC_pf_gm_g
    dd OCC_pf_gm_c
    dd OCC_pf_gpu_busy_last
    dd OCC_pf_gpu_span_last                   ; 0x1A8
    dd OCC_pf_gpu_meas                        ; 0x1AC
    dd OCC_gown_ck                            ; 0x1B0
    dd gm_end_begin_vis                       ; 0x1B4
    dd gm_gown_stamp                          ; 0x1B8
    dd gm_kickoff                             ; 0x1BC
    dd OCC_ld_frame_c                         ; 0x1C0
    dd gm_get_vis_res                         ; 0x1C4
    dd gm_pf_gpu_busy                         ; 0x1C8

g_hy_iss:    db 0, 0, 0, 0
hy_open:     db 0
g_pp_iss:    db 0, 0, 0, 0
g_lm_iss:    db 0, 0, 0, 0
ALIGN 4
hy_c0:       dd 0
hy_w0:       dd 0
g_lm_tsc:    dd 0, 0, 0
g_hy_ts0:    dd 0, 0
g_hy_te:     dd 0
g_lm_ts:     dd 0
g_gm_set:    dd 0                             ; frame set being written (0..2)
g_gm_mask:   dd 0, 0, 0                       ; markers issued per set
gt_issued:   dd 0
gt_ts:       dd 0, 0
gt_cnt:      dd 0
gt_tpu:      dd 1
g_gt_frames: dd 0                             ; presents in the stats period
g_gt_prev:   dd 0
g_gt_cprev:  dd 0                             ; CPU TSC at the last Present read
g_gcal:      dd 1024                          ; GPU timestamp scale (1024 = as reported)
gcal_c:      dd 0                             ; CPU us / GPU us sums for the next scale
gcal_g:      dd 0
