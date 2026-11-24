ovl_gmark:
    pushad
    cmp     byte [set_pstats], 0
    je      .x
    mov     ebx, [g_gm_set]
    bt      dword [g_gm_mask + ebx*4], GM_PRESENT
    jnc     .x
    mov     byte [g_ovl_iss + ebx], 1
    lea     ecx, [ebx + OVL_SLOT0]
    push    ecx
    call    D3D_END_VIS
    call    D3D_BEGIN_VIS
.x: popad
    ret
; OVLAP start, end (in gpu_frame's phase loop): EDI += overlap of the interval [start, end] (raw GPU ns stamps) with the
; phase [ECX, EDX] (ns relative to EBP = the window begin). Uses EAX, EBX.
%macro OVLAP 2
    mov     eax, %1
    sub     eax, ebp
    cmp     eax, ecx
    jge     %%a
    mov     eax, ecx
%%a:mov     ebx, eax
    mov     eax, %2
    sub     eax, ebp
    cmp     eax, edx
    jle     %%b
    mov     eax, edx
%%b:sub     eax, ebx
    jle     %%n
    add     edi, eax
%%n:
%endmacro
; governor hy_gmark: EAX = 0 before / 1 after the dynamic-resolution upscale (hy_upscale): report slots
; HY_SLOT0 + set*2 + EAX; gpu_frame turns the pair into g_hy_gpu_us (frame-2, 0 = no upscale that frame)
HY_SLOT0 equ 0x710  ; report slot registry: 40_gpu_timing.asm
hy_gmark:
    pushad
    cmp     byte [g_gmark], 0
    je      .x
    mov     ebx, [g_gm_set]
    lea     ecx, [ebx*2 + eax + HY_SLOT0]
    or      byte [g_hy_iss + ebx], 1
    cmp     byte [set_pstats], 0              ; the upscale's CPU time (UPSC column; net of waits, out of HUD)
    je      .nc
    test    eax, eax
    jnz     .en
    rdtsc
    mov     [hy_c0], eax
    mov     eax, [g_wait_run]
    mov     [hy_w0], eax
    mov     byte [hy_open], 1
    jmp     .nc
.en:cmp     byte [hy_open], 0                 ; (an end without its begin: ignored)
    je      .nc
    mov     byte [hy_open], 0
    rdtsc
    sub     eax, [hy_c0]
    mov     edx, [g_wait_run]
    sub     edx, [hy_w0]
    cmp     edx, eax
    jbe     .ek
    mov     edx, eax
.ek:sub     eax, edx
    add     [g_xs_upsc], eax
    add     [g_wait_run], eax
.nc:push    ecx
    call    D3D_END_VIS
    call    D3D_BEGIN_VIS
.x: popad
    ret
    FR_GUARD_BEGIN g_hy_iss
g_hy_iss: db 0, 0, 0, 0
    FR_GUARD_END g_hy_iss
hy_open:  db 0
ALIGN 4
hy_c0:    dd 0
hy_w0:    dd 0
; governor pp_gmark: report right after D3D_PRESENT (slot PP_SLOT0 + set): GPU time GM_PRESENT -> end of Present
; (overlay + Present's own copy / flip), frame-2 -> gov_pp_us
PP_SLOT0 equ 0x720  ; report slot registry: 40_gpu_timing.asm
pp_gmark:
    pushad
    cmp     byte [g_gmark], 0
    je      .x
    mov     ebx, [g_gm_set]
    bt      dword [g_gm_mask + ebx*4], GM_PRESENT
    jnc     .x
    mov     byte [g_pp_iss + ebx], 1
    lea     ecx, [ebx + PP_SLOT0]
    push    ecx
    call    D3D_END_VIS
    call    D3D_BEGIN_VIS
.x: popad
    ret
    FR_GUARD_BEGIN g_pp_iss
g_pp_iss: db 0, 0, 0, 0
    FR_GUARD_END g_pp_iss
; lm_gmark: from lim_wrap, BEFORE its kick: a GPU timestamp at the end of the frame's issued work (slot LM_SLOT0
; + set) + the CPU TSC. Halo issues GM_PRESENT (and the SCOPE pair without a screen effect) after its limiter, so the
; busy model saw the HUD / upscale phase as issued after the limiter wait and dropped it. gpu_frame passes the pair to
; gov_gpu_busy (gov_lm_g / gov_lm_c, relative to window begin, frame-2). First limiter call of a frame only.
LM_SLOT0 equ 0x44E  ; report slot registry: 40_gpu_timing.asm
lm_gmark:
    pushad
    cmp     byte [g_gmark], 0
    je      .x
    mov     ebx, [g_gm_set]
    bt      dword [g_gm_mask + ebx*4], GM_WB      ; a 3D window this frame, and the first limiter call
    jnc     .x
    cmp     byte [g_lm_iss + ebx], 0
    jne     .x
    mov     byte [g_lm_iss + ebx], 1
    rdtsc
    mov     [g_lm_tsc + ebx*4], eax
    lea     ecx, [ebx + LM_SLOT0]
    push    ecx
    call    D3D_END_VIS
    call    D3D_BEGIN_VIS
.x: popad
    ret
    FR_GUARD_BEGIN g_lm_iss
g_lm_iss: db 0, 0, 0, 0
    FR_GUARD_END g_lm_iss
ALIGN 4
    FR_GUARD_BEGIN g_lm_tsc
g_lm_tsc: dd 0, 0, 0
    FR_GUARD_END g_lm_tsc
ALIGN 4
    FR_GUARD_BEGIN g_hy_ts0
g_hy_ts0: dd 0, 0
    FR_GUARD_END g_hy_ts0
g_hy_te:  dd 0                                 ; raw GPU stamp at the end of the upscale (read back)
g_lm_ts:  dd 0                                 ; raw GPU stamp of limiter point (read back)
; gpu_mark: EAX = marker (all registers preserved). PERF STATS on: records
; the CPU TSC and issues the GPU timestamp report for this marker.
gpu_mark:
%ifdef TELEM
    mov     [tl_dc_phase], eax                ; governor draw-call counter phase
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
    cmp     byte [g_gmark], 0                 ; STATS LIGHT / FULL
    je      .x
    rdtsc                                     ; governor marker CPU cost (overlay MK)
    mov     [g_gm_t0], eax
    mov     eax, [esp + 28]                   ; (marker back from the pushad frame)
    mov     ebx, [g_gm_set]                   ; frame set 0..2
    cmp     eax, GM_PRESENT                   ; no screen effect call this frame
    jne     .m                                ; -> its two markers here (0 ms)
    bt      dword [g_gm_mask + ebx*4], GM_SCOPEA
    jc      .m
    push    eax
    mov     eax, GM_SCOPEA
    call    .one
    mov     eax, GM_SCOPEB
    call    .one
    pop     eax
.m: call    .one
    rdtsc
    sub     eax, [g_gm_t0]
    add     [g_gm_cyc], eax
.x: popad
    ret
.one:                                         ; EAX marker, EBX set
    push    edx                               ; marker set filter (BACK+DOWN)
    mov     edx, [g_gm_sel]
    bt      [gm_sets + edx*4], eax
    pop     edx
    jnc     .skip
    bts     [g_gm_mask + ebx*4], eax
    imul    esi, ebx, GM_N
    add     esi, eax
    push    eax
    rdtsc
    mov     [g_gm_tsc + esi*4], eax           ; CPU time of the marker
    mov     eax, [g_wait_run]                 ; CPU waits so far
    mov     [g_gm_wts + esi*4], eax
    pop     eax
    lea     ecx, [esi + GM_SLOT0]
    test    byte [D3D_DEV + 0xD], 8           ; (gpu_own.c rule R1): never a report inside a D3D draw (dev+0xC 0x800)
    jnz     .refused
    cmp     byte [g_gm_cheap], 0
    je      .d3d
    ; governor CHEAP MARKER: only the NV097 GET_REPORT (0x17D0, timestamp report into the slot's
    ; 16-byte entry) - no CLEAR_REPORT_VALUE / zpass enable pair (BeginVisibilityTest) and no
    ; KickOff per marker (EndVisibilityTest 0x181C30 kicks the push buffer every time; the
    ; culler hooks kick where it matters). Pixel counts are not kept (FULL stats use the D3D path).
    push    GOR_MARK
    push    ecx
    call    OCC_gown_stamp                    ; entry (gown_report's rule) + GET_REPORT type 1 as region GOR_MARK (0 = not issued)
    add     esp, 8
    test    eax, eax
    jz      .skip
    cmp     byte [g_gm_kick], 0               ; (A/B: kick per marker like D3D)
    je      .skip
    mov     ecx, D3D_DEV
    call    D3D_KICKOFF
    jmp     .skip
.d3d:
    push    ecx
    call    D3D_END_VIS                       ; GPU time of the marker (report)
    call    D3D_BEGIN_VIS                     ; restart the sample counter
.skip:
    ret
.refused:                                     ; (not issued: readers must not take the slot's old report)
    btr     [g_gm_mask + ebx*4], eax
    inc     dword [OCC_gown_ck + 9 * 4]       ; GOK_REFUSED
    ret

; marker sets for bisecting the MSAA + PERF STATS artefact
; (black lines on flood). BACK+DOWN cycles; overlay shows 'MARKERS <name>'.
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
gm_set_names: dd s_gms0, s_gms1, s_gms2, s_gms3, s_gms4, s_gms5, s_gms6, s_gms0
s_gms0:     db 'ALL', 0
s_gms1:     db 'OLD', 0
s_gms2:     db 'OLD+CLR', 0
s_gms3:     db 'OLD+LIT', 0
s_gms4:     db 'OLD+BSPN', 0
s_gms5:     db 'OLD+FX', 0
s_gms6:     db 'NONE', 0
ALIGN 4
g_gm_sel:   dd 0

; gpu_frame: after Present. Accumulates the set of frame-2 (= the next set).
gpu_frame:
    pushad
    call    ld_frame                          ; LOAD stats
    mov     eax, [g_clr_n]                    ; clear stats (always)
    mov     [g_clr_last_n], eax
    mov     eax, [g_clr_skip]
    mov     [g_clr_last_s], eax
    xor     eax, eax
    mov     [g_clr_n], eax
    mov     [g_clr_skip], eax
    xchg    eax, [g_lsc_sc]                   ; light scissor stats
    mov     [g_lsc_last_n], eax
    xor     eax, eax
    xchg    eax, [g_lsc_cov]
    mov     [g_lsc_last_c], eax
    mov     dword [g_lsc_calls], 0
    xor     eax, eax                          ; cone-bounded spot lights
    xchg    eax, [g_lsc_cone]
    mov     [g_lsc_last_k], eax
    xor     eax, eax                          ; light triangle clip
    xchg    eax, [g_lgt_tn]
    mov     ecx, eax
    xor     eax, eax
    xchg    eax, [g_lgt_tc]
    xor     edx, edx
    jecxz   .l0
    div     ecx
    jmp     .l1
.l0:mov     eax, -1
.l1:mov     [g_lgt_last_t], eax
    xor     eax, eax
    xchg    eax, [g_lgt_skipd]
    mov     [g_lgt_last_k], eax
    xor     eax, eax
    xchg    eax, [g_lgt_tcyc]
    xor     edx, edx
    mov     ecx, [g_tsc_per_us]
    test    ecx, ecx
    jz      .l2
    div     ecx
.l2:mov     [g_lgt_last_us], eax
    xor     eax, eax                          ; multi-rect light draws
    xchg    eax, [g_lgt_multi]
    mov     [g_lgt_last_m], eax
    xor     eax, eax                          ; governor stock spot lights at the camera
    xchg    eax, [g_lgt_near]
    mov     [g_lgt_last_n], eax
    xor     eax, eax                          ; governor marker CPU cost per frame
    xchg    eax, [g_gm_cyc]
    xor     edx, edx
    mov     ecx, [g_tsc_per_us]
    test    ecx, ecx
    jz      .mk
    div     ecx
.mk:mov     [g_gm_last_us], eax
    xor     eax, eax                          ; sky stats
    xchg    eax, [g_sky_probes]
    mov     [g_sky_last_p], eax
    xor     eax, eax
    xchg    eax, [g_sky_skipped]
    mov     [g_sky_last_s], eax
    xor     eax, eax
    xchg    eax, [g_sky_scissored]
    mov     [g_sky_last_c], eax
    mov     eax, [g_sky_nrect_p0]
    mov     [g_sky_last_r], eax
    cmp     byte [g_gmark], 0                 ;
    je      .x
    inc     dword [g_gt_frames]
    mov     ebx, [g_gm_set]
    inc     ebx
    cmp     ebx, 3
    jb      .s
    xor     ebx, ebx
.s: mov     [g_gm_set], ebx                   ; next frame writes set ebx ...
    mov     eax, [g_gm_mask + ebx*4]          ; ... which held frame-2
    mov     [gt_issued], eax
    test    eax, 1 << GM_PRESENT
    jz      .clr
    test    eax, (1 << GM_WB) | (1 << GM_SKY)
    jz      .clr                              ; no 3D window in that frame
    imul    edi, ebx, GM_N                    ; first slot of the set
    xor     esi, esi                          ; marker
.rd:bt      dword [gt_issued], esi
    jnc     .nx                               ; skipped call: back-filled below
    lea     ecx, [edi + esi + GM_SLOT0]
    push    gt_ts                             ; ts64 -> [gt_ts], [gt_ts+4]
    push    gt_cnt
    push    ecx
    call    0x1810F0                          ; D3D GetVisibilityTestResult
    test    eax, eax
    jnz     .clr                              ; not written yet: skip this set
    mov     eax, [gt_ts]
    mov     [gt_tsa + esi*4], eax
    lea     edx, [edi + esi]
    mov     eax, [g_gm_tsc + edx*4]
    mov     [gt_tsc + esi*4], eax
    mov     eax, [g_gm_wts + edx*4]
    mov     [gt_wts + esi*4], eax
.nx:inc     esi
    cmp     esi, GM_N
    jb      .rd
    mov     dword [OCC_gov_ovl_us], 0         ; overlay GPU us of that frame (0 = not drawn / not read)
    cmp     byte [g_ovl_iss + ebx], 0         ; overlay GPU time
    je      .ov
    mov     byte [g_ovl_iss + ebx], 0
    lea     ecx, [ebx + OVL_SLOT0]
    push    gt_ts
    push    gt_cnt
    push    ecx
    call    0x1810F0                          ; D3D GetVisibilityTestResult
    test    eax, eax
    jnz     .ov
    mov     eax, [gt_ts]
    sub     eax, [gt_tsa + GM_PRESENT*4]
    call    gns_us                        ; calibrated GPU ns -> us
    cmp     eax, 200000
    jae     .ov
    add     [g_ovl_gus], eax
    inc     dword [g_ovl_gn]
    mov     [OCC_gov_ovl_us], eax             ; the busy estimate leaves our overlay out
.ov:mov     dword [OCC_gov_hy_us], 0          ; governor upscale GPU time of that frame
    cmp     byte [g_hy_iss + ebx], 0
    je      .hy
    mov     byte [g_hy_iss + ebx], 0
    lea     ecx, [ebx*2 + HY_SLOT0]
    push    g_hy_ts0
    push    gt_cnt
    push    ecx
    call    0x1810F0
    test    eax, eax
    jnz     .hy
    lea     ecx, [ebx*2 + HY_SLOT0 + 1]
    push    gt_ts
    push    gt_cnt
    push    ecx
    call    0x1810F0
    test    eax, eax
    jnz     .hy
    mov     eax, [gt_ts]
    sub     eax, [g_hy_ts0]
    call    gns_us
    cmp     eax, 200000
    jae     .hy
    mov     [OCC_gov_hy_us], eax
    mov     eax, [gt_ts]
    mov     [g_hy_te], eax                    ; (raw end stamp, the IDLE / UPSC overlap with the phases)
.hy:mov     dword [OCC_gov_pp_us], 0
    cmp     byte [g_pp_iss + ebx], 0
    je      .pp
    mov     byte [g_pp_iss + ebx], 0
    lea     ecx, [ebx + PP_SLOT0]
    push    gt_ts
    push    gt_cnt
    push    ecx
    call    0x1810F0
    test    eax, eax
    jnz     .pp
    mov     eax, [gt_ts]
    sub     eax, [gt_tsa + GM_PRESENT*4]
    call    gns_us
    cmp     eax, 200000
    jae     .pp
    mov     [OCC_gov_pp_us], eax
.pp:mov     dword [g_lm_us], 0                ; GPU idle at the limiter = PRESENT stamp - LM stamp (below)
    mov     esi, GM_N - 2                     ; back-fill (PRESENT always issued)
.bf:bt      dword [gt_issued], esi
    jc      .bn
    mov     eax, [gt_tsa + esi*4 + 4]
    mov     [gt_tsa + esi*4], eax
    mov     eax, [gt_tsc + esi*4 + 4]
    mov     [gt_tsc + esi*4], eax
    mov     eax, [gt_wts + esi*4 + 4]
    mov     [gt_wts + esi*4], eax
.bn:dec     esi
    jns     .bf
    mov     dword [OCC_gov_lm_ok], 0          ; the limiter point of that frame (lm_gmark), relative to
    cmp     byte [g_lm_iss + ebx], 0          ; window begin like the markers below
    je      .lm
    mov     byte [g_lm_iss + ebx], 0
    lea     ecx, [ebx + LM_SLOT0]
    push    gt_ts
    push    gt_cnt
    push    ecx
    call    0x1810F0
    test    eax, eax
    jnz     .lm
    mov     eax, [gt_ts]
    sub     eax, [gt_tsa]
    call    gns_us
    cmp     eax, 200000
    jae     .lm
    mov     [OCC_gov_lm_g], eax
    cmp     byte [set_pstats], 0              ; (FULL only): IDLE column = the GPU idle between this stamp and PRESENT
    je      .lw
    mov     eax, [gt_tsa + GM_PRESENT * 4]
    sub     eax, [gt_ts]
    call    gns_us
    cmp     eax, 200000
    jae     .lw
    mov     [g_lm_us], eax
    mov     eax, [gt_ts]
    mov     [g_lm_ts], eax
.lw:mov     ecx, [g_tsc_per_us]
    test    ecx, ecx
    jz      .lm
    mov     eax, [g_lm_tsc + ebx*4]
    sub     eax, [gt_tsc]
    xor     edx, edx
    div     ecx
    cmp     eax, 200000
    jae     .lm
    mov     [OCC_gov_lm_c], eax
    mov     dword [OCC_gov_lm_ok], 1
.lm:
    mov     ecx, [g_tsc_per_us]
    test    ecx, ecx
    jnz     .tc
    inc     ecx
.tc:mov     [gt_tpu], ecx
    xor     esi, esi
.ph:mov     eax, [gt_tsa + esi*4 + 4]         ; GPU ns of the phase -> us
    sub     eax, [gt_tsa + esi*4]
    call    gns_us                        ; calibrated GPU ns -> us
    add     [g_gt_us + esi*4], eax
    test    dword [gt_issued], 1 << GM_LGT    ; governor all markers in that frame = phase sample
    jz      .pg
    mov     [OCC_gov_ph + esi*4], eax
.pg:
    mov     eax, [gt_tsc + esi*4 + 4]         ; CPU time of the phase
    sub     eax, [gt_tsc + esi*4]
    mov     edx, [gt_wts + esi*4 + 4]         ; minus the GPU / flare waits
    sub     edx, [gt_wts + esi*4]             ; inside it (push buffer full, vis results)
    cmp     edx, eax
    jbe     .wq
    mov     edx, eax
.wq:sub     eax, edx
    xor     edx, edx
    div     dword [gt_tpu]
    add     [g_gt_cpu + esi*4], eax
    inc     esi
    cmp     esi, GM_PH
    jb      .ph
    cmp     byte [set_pstats], 0              ; (FULL only; the governor's inputs above/below are not touched):
    je      .pn0
    ; UPSC (the HY slot pair) and IDLE (PRESENT stamp - LM stamp) get their own columns (g_gt_us[GM_PH + 0 / 1]).
    ; The upscale and the limiter idle sit in whichever phases contain them: HUD normally, but GLOW (SCOPEA / SCOPEB are
    ; issued at Present, after the limiter) when Halo's 0x6C460 does not run. Each phase gives up its overlap with
    ; [HY start, HY end] and [LM stamp, PRESENT].
    mov     eax, [OCC_gov_hy_us]
    add     [g_gt_us + (GM_PH + 0) * 4], eax
    mov     eax, [g_lm_us]
    add     [g_gt_us + (GM_PH + 1) * 4], eax
    push    ebx
    mov     ebp, [gt_tsa]
    xor     esi, esi
.ob:mov     ecx, [gt_tsa + esi*4]
    sub     ecx, ebp                          ; phase start (ns, relative to the window begin)
    mov     edx, [gt_tsa + esi*4 + 4]
    sub     edx, ebp                          ; phase end
    xor     edi, edi                          ; ns to take out of this phase
    cmp     dword [OCC_gov_hy_us], 0
    je      .oh
    OVLAP   [g_hy_ts0], [g_hy_te]
.oh:cmp     dword [g_lm_us], 0
    je      .ol
    OVLAP   [g_lm_ts], [gt_tsa + GM_PRESENT * 4]
.ol:test    edi, edi
    jz      .on
    mov     eax, edi
    push    edx
    call    gns_us
    pop     edx
    cmp     eax, [g_gt_us + esi*4]
    jbe     .oc
    mov     eax, [g_gt_us + esi*4]
.oc:sub     [g_gt_us + esi*4], eax
.on:inc     esi
    cmp     esi, GM_PH
    jb      .ob
    pop     ebx
    xor     eax, eax                          ; CPU columns: the culler (CULL) and the upscale (UPSC) were taken out of
    xchg    eax, [g_xs_cull]                  ; the phases through g_wait_run; here they are summed in us
    xor     edx, edx
    div     dword [gt_tpu]
    add     [g_gt_cpu + (GM_PH + 2) * 4], eax
    xor     eax, eax
    xchg    eax, [g_xs_upsc]
    xor     edx, edx
    div     dword [gt_tpu]
    add     [g_gt_cpu + (GM_PH + 0) * 4], eax
.pn0:
    test    dword [gt_issued], 1 << GM_LGT    ; governor tell the governor a new sample is there
    jz      .pn
    mov     dword [OCC_gov_ph_new], 1
.pn:
    ; governor GPU BUSY estimate (the span counts the GPU waiting for the CPU / the display as GPU time: HW b30
    ; dyn res 360p 2xAA span 30 ms with SCPB 11 ms of waiting). Marker GPU / CPU times relative to window
    ; begin -> C (gov_gpu_busy): starved stretches (GPU caught up with the CPU) are not counted.
    xor     esi, esi
.gb:mov     eax, [gt_tsa + esi*4]
    sub     eax, [gt_tsa]
    call    gns_us
    mov     [OCC_gov_gm_g + esi*4], eax
    mov     eax, [gt_tsc + esi*4]
    sub     eax, [gt_tsc]
    xor     edx, edx
    div     dword [gt_tpu]
    mov     [OCC_gov_gm_c + esi*4], eax
    inc     esi
    cmp     esi, GM_N
    jb      .gb
    mov     eax, [gt_issued]
    mov     [OCC_gov_gm_mask], eax
    call    occ_xsave
    call    OCC_gov_gpu_busy                  ; -> gov_gpu_busy_last (0 = no estimate)
    call    occ_xrest
    mov     eax, [gt_tsa + GM_PRESENT*4]      ; scene span: window begin -> Present
    sub     eax, [gt_tsa]
    call    gns_us                        ; calibrated GPU ns -> us
    mov     [OCC_gov_gpu_span_last], eax
    cmp     byte [set_pstats], 0
    je      .nm
    add     [g_gt_msp], eax                   ; the measured span, summed beside the estimate (g_gt_span)
.nm:
    cmp     dword [OCC_gov_gpu_meas], 0       ; governor the governor gets the busy estimate (span if none)
    je      .sp
    cmp     dword [OCC_gov_gpu_busy_last], 0
    je      .sp
    mov     eax, [OCC_gov_gpu_busy_last]
.sp:mov     [g_gpu_fr_us], eax                ; governor the governor's GPU time (frame-2)
    add     [g_gt_span], eax
    mov     eax, [gt_tsa + GM_PRESENT*4]      ; GPU frame period: Present -> Present
    mov     esi, [gt_tsc + GM_PRESENT*4]      ; and the CPU period of the
    xchg    esi, [g_gt_cprev]                 ; same two Presents (calibration)
    neg     esi
    add     esi, [gt_tsc + GM_PRESENT*4]
    mov     edx, eax
    xchg    edx, [g_gt_prev]
    test    edx, edx
    jz      .np
    sub     eax, edx
    call    gcal_feed
    call    gns_us
    cmp     eax, 1000000                      ; > 1 s: gap (pause, load)
    ja      .np
    add     [g_gt_per], eax
    inc     dword [g_gt_nper]
.np:inc     dword [g_gt_n]
.clr:
    mov     dword [g_gm_mask + ebx*4], 0
    mov     byte [g_lm_iss + ebx], 0          ; the set's limiter point goes with it
.x: popad
    ret

ALIGN 4
g_gm_set:    dd 0                             ; frame set being written (0..2)
    FR_GUARD_BEGIN g_gm_mask
g_gm_mask:   dd 0, 0, 0                       ; markers issued per set
    FR_GUARD_END g_gm_mask
    FR_GUARD_BEGIN g_gm_tsc
g_gm_tsc:    times 3 * GM_N dd 0              ; CPU TSC per set/marker
    FR_GUARD_END g_gm_tsc
gt_issued:   dd 0
    FR_GUARD_BEGIN gt_ts
gt_ts:       dd 0, 0
    FR_GUARD_END gt_ts
gt_cnt:      dd 0
gt_tpu:      dd 1
    FR_GUARD_BEGIN gt_tsa
gt_tsa:      times GM_N dd 0                  ; GPU ns (low dword) per marker
    FR_GUARD_END gt_tsa
    FR_GUARD_BEGIN gt_tsc
gt_tsc:      times GM_N dd 0                  ; CPU TSC per marker (back-filled)
    FR_GUARD_END gt_tsc
    FR_GUARD_BEGIN gt_wts
gt_wts:      times GM_N dd 0                  ; g_wait_run per marker
    FR_GUARD_END gt_wts
    FR_GUARD_BEGIN g_gm_wts
g_gm_wts:    times 3 * GM_N dd 0
    FR_GUARD_END g_gm_wts
g_wait_run:  dd 0
g_ovl_cyc:   dd 0                             ; debug overlay CPU (TSC sum)
; GT_NX extra columns after the GM_PH phases: [GM_PH + 0] UPSC (GPU: upscale, CPU: upscale), [+ 1] IDLE (GPU only),
; [+ 2] CULL (CPU only). Both arrays are cleared together with the scalars below (GT_CLR_DW).
GT_NX        equ 3
    FR_GUARD_BEGIN g_gt_us
g_gt_us:     times GM_PH + GT_NX dd 0         ; GPU us per phase (sum over g_gt_n frames)
    FR_GUARD_END g_gt_us
    FR_GUARD_BEGIN g_gt_cpu
g_gt_cpu:    times GM_PH + GT_NX dd 0         ; CPU us per phase (sum)
    FR_GUARD_END g_gt_cpu
g_gt_span:   dd 0                             ; GPU busy ESTIMATE us (gov_gpu_busy_last, the span only if there is none): sum
g_gt_per:    dd 0
g_gt_nper:   dd 0
g_gt_n:      dd 0
g_gt_msp:    dd 0                             ; measured span (window begin -> Present) us: sum
GT_CLR_DW    equ 2 * (GM_PH + GT_NX) + 5      ; dwords cleared per overlay update (governor no pixel counts)
g_gt_frames: dd 0                             ; presents in the stats period
g_gt_prev:   dd 0
g_gt_cprev:  dd 0                             ; CPU TSC at the last Present read
g_gcal:      dd 1024                          ; GPU timestamp scale (1024 = as reported)
gcal_c:      dd 0                             ; CPU us / GPU us sums for the next scale
gcal_g:      dd 0

; GPU clock calibration. The timestamps D3D returns with the
; visibility results run slow on this console (hardware: x1.375 vs the TSC and
; vblank), which made every GPU ms read ~27% low. Over every 2 s the
; Present->Present periods of both clocks must agree, so the ratio of their sums
; is the scale. EAX = GPU ns, ESI = CPU TSC of the same period. Keeps all regs.
gcal_feed:
    pushad
    cmp     eax, 1000000000
    jae     .x
    mov     ebx, eax
    mov     ecx, [g_tsc_per_us]
    test    ecx, ecx
    jz      .x
    mov     eax, esi
    xor     edx, edx
    div     ecx                               ; CPU us
    cmp     eax, 1000000
    jae     .x
    mov     edi, eax
    mov     eax, ebx
    xor     edx, edx
    mov     ecx, 1000
    div     ecx                               ; GPU us (raw)
    test    eax, eax
    jz      .x
    add     [gcal_c], edi
    add     [gcal_g], eax
    cmp     dword [gcal_c], 2000000
    jb      .x
    mov     eax, [gcal_c]
    mov     ecx, 1024
    mul     ecx
    mov     ecx, [gcal_g]
    cmp     edx, ecx
    jae     .r
    div     ecx
    cmp     eax, 512                          ; sane range 0.5x .. 4x
    jb      .r
    cmp     eax, 4096
    ja      .r
    mov     [g_gcal], eax
.r: mov     dword [gcal_c], 0
    mov     dword [gcal_g], 0
.x: popad
    ret

; EAX = GPU ns -> calibrated us. Keeps ECX; clobbers EDX.
gns_us:
    push    ecx
    mov     ecx, [g_gcal]
    mul     ecx
    mov     ecx, 1024000
    cmp     edx, ecx
    jae     .big
    div     ecx
    pop     ecx
    ret
.big:
    or      eax, -1
    pop     ecx
    ret
g_vw_t0:     dd 0
g_vw_cyc:    dd 0                             ; Halo's visibility spin-wait (TSC)
    FR_GUARD_BEGIN tf_aniso
tf_aniso:  dd 2, 4
    FR_GUARD_END tf_aniso
    FR_GUARD_BEGIN g_tf_save
g_tf_save: times 16 dd 0
    FR_GUARD_END g_tf_save
    FR_GUARD_BEGIN g_tf_elig
g_tf_elig: db 0, 0, 0, 0
    FR_GUARD_END g_tf_elig
