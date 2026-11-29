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

; FPS line tags (split, docs/modules/dev.md). Tier 1+: ' UNCAPPED' (VSYNC OFF) and
; ' TEARS n' (late frames flipped at once, per s). Tier 3, last line: the debug tags.
st_tag_unc:
    cmp     byte [g_unc_frame], 0
    je      .x
    mov     esi, s_st_unc
    call    put_str_w
.x: ret
st_tag_tears:
    mov     eax, [st_tears]
    test    eax, eax
    jz      .x
    mov     esi, s_st_tear
    call    put_str_w
    mov     eax, [st_tears]
    call    put_dec_w
.x: ret
st_ms10:                                          ; EAX = sum of us, ECX = samples -> 'n.n' (0.1 ms, rounded) at EDI, '-' with no sample.
    test    ecx, ecx                              ; Clobbers EAX / ECX / EDX
    jnz     .v
    mov     ax, '-'
    stosw
    ret
.v: xor     edx, edx
    div     ecx                                   ; us
    add     eax, 50
    xor     edx, edx
    mov     ecx, 100
    div     ecx                                   ; 0.1 ms
    xor     edx, edx
    mov     ecx, 10
    div     ecx                                   ; EAX whole ms, EDX tenths
    push    edx
    call    put_dec_w
    mov     ax, '.'
    stosw
    pop     eax
    call    put_dec_w
    ret
; st_tags_dbg (FULL, last line): active A/B slots, IPK, NET and build tag.
st_tags_dbg:
    push    ebx
    xor     ebx, ebx
.ab:mov     eax, [ab_slots + ebx * 8]
    test    eax, eax
    jz      .an
    mov     esi, [ab_lbl + ebx * 4]
    call    put_str_w
    mov     esi, [ab_slots + ebx * 8 + 4]
    call    put_str_w
    mov     esi, s_st_abon
    cmp     byte [eax], 0
    jne     .ao
    mov     esi, s_st_aboff
.ao:call    put_str_w
.an:inc     ebx
    cmp     ebx, 2
    jb      .ab
    pop     ebx
    cmp     byte [g_ip_en], 0
    je      .b1
    mov     esi, s_st_ip
    call    put_str_w
    mov     eax, [st_ip]
    call    put_dec_w
.b1:
%ifdef TELEM
    mov     esi, s_st_camo                    ; '  CAMO ON|OFF': the BACK+L3 test switch (#51, src/dev/camo.c cm_on)
    call    put_str_w
    mov     esi, s_st_abon
    cmp     dword [OCC_cm_on], 0
    jne     .co
    mov     esi, s_st_aboff
.co:call    put_str_w
    mov     esi, s_st_net                    ; telemetry: '  NET n En' (0 Halo net down, 1 up / no socket,
    call    put_str_w                         ; 2 socket, 3 PC heard; En = socket errors)
    mov     eax, [OCC_telem_net_state]
    call    put_dec_w
    mov     ax, ' '
    stosw
    mov     ax, 'E'
    stosw
    mov     eax, [OCC_telem_stat + 12]
    call    put_dec_w
    mov     eax, [OCC_telem_stat + 8]         ; ' W<step><wsa error>': step 1 socket 2 bind 3 ioctl 4 sendto,
    test    eax, eax                          ; WSA code decimal (10022 EINVAL, 10048 EADDRINUSE, 10050 ENETDOWN ...)
    jz      .nw
    push    eax
    mov     ax, ' '
    stosw
    mov     ax, 'W'
    stosw
    pop     eax
    push    eax
    shr     eax, 16
    call    put_dec_w
    mov     ax, ':'
    stosw
    pop     eax
    and     eax, 0xFFFF
    call    put_dec_w
.nw:mov     esi, s_st_lan                     ; ' LAN a.b.c.d Rn Tn': LAN IP from the PC hello;
    call    put_str_w                         ; datagrams received / sent
    push    ebx                               ; ('*' = PC MAC known: unicast)
    mov     ebx, [OCC_telem_my_ip]            ; the LAN IP the PC gave us (0.0.0.0 = none yet)
    movzx   eax, bl
    call    put_dec_w
    mov     ax, '.'
    stosw
    movzx   eax, bh
    call    put_dec_w
    mov     ax, '.'
    stosw
    shr     ebx, 16
    movzx   eax, bl
    call    put_dec_w
    mov     ax, '.'
    stosw
    movzx   eax, bh
    call    put_dec_w
    pop     ebx
    mov     ax, ' '
    stosw
    mov     ax, 'R'
    stosw
    mov     eax, [OCC_telem_rx]
    call    put_dec_w
    mov     esi, s_st_tx                      ; ' Tn' datagrams sent (unicast + broadcast), '*' = unicast
    call    put_str_w
    mov     eax, [OCC_telem_tx_uni]
    add     eax, [OCC_telem_tx_bc]
    call    put_dec_w
    cmp     byte [OCC_telem_pc_mac_ok], 0
    je      .nm
    mov     ax, '*'
    stosw
.nm:
%endif
    mov     esi, s_st_bld                     ; the build tag, so the owner can see which xbe is running
    call    put_str_w
    xor     eax, eax
    stosw
    ret

; stats_build -> st_text (utf16). Layout per tier (docs/modules/dev.md); lines are NUL separated, an empty line ends the list:
;   1 FPS    FPS 29.9 UNCAPPED TEARS n   (BACK+DOWN: STATS)
;   2 LIGHT  FPS 29.9 UNCAPPED TEARS n
;            720x720  MSAA 2X  FREE 20.5/128MB  DYN 504/720 C 12   (BACK+DOWN: STATS)
;            CPU 36% OF FRAME  GPU EST 78%  WAIT GPU 6.6 LIMIT 14.9 MS            (stats_load_line)
;   3 FULL   the LIGHT lines (L3 + VSYNC / FLARE / FRAME), then stats_gpu_lines, stats_opts_line, st_tags_dbg
stats_build:
    pushad
    mov     edi, st_text
    cmp     byte [set_stats], 0           ; DEBUG STATS: basic lines
    je      .nd
    mov     esi, s_st_fps
    call    put_str_w
    mov     eax, [st_fps10]
    xor     edx, edx
    mov     ecx, 10
    div     ecx
    call    put_dec_w
    mov     ax, '.'
    stosw
    mov     eax, edx
    call    put_dec_w
    call    st_tag_unc
    cmp     byte [set_stats], 1               ; FPS only
    jne     .t2
    call    st_tag_tears
    mov     esi, s_st_hint
    call    put_str_w
    xor     eax, eax
    stosw
    jmp     .end
.t2:
    call    st_tag_tears
    xor     eax, eax                          ; end of line 1
    stosw
    mov     eax, [g_res_W]                    ; line 2: size, AA, free memory, dynamic resolution
    call    put_dec_w
    mov     ax, 'x'
    stosw
    mov     eax, [g_res_H]
    call    put_dec_w
    mov     esi, s_st_ms                  ; AA mode by name
    call    put_str_w
    mov     eax, [OCC_seam_runs]          ; seam_runs advanced since the last refresh (SEAM really drew;
    cmp     eax, [st_sm_runs]             ; seam.c counts while an overlay is shown)? Snapshot every refresh
    mov     [st_sm_runs], eax
    setne   byte [st_sm_adv]
    mov     eax, [g_cur_ms]               ; D3DMULTISAMPLE: 0x1000 MS / 0x2000 SS,
    mov     ecx, eax                      ; bits 4-7 x bits 0-3 = samples, 0x100
    shr     ecx, 4                        ; quincunx, 0x200 gaussian
    and     ecx, 0xF
    mov     edx, eax
    and     edx, 0xF
    imul    ecx, edx
    cmp     ecx, 2
    jae     .am
    cmp     byte [OCC_g_seam_menu], 0     ; no D3D AA; SEAM (src/seam.c)? (the menu's, also at lever step 7, )
    jne     .sm
    mov     esi, s_aa_n0                  ; 1 sample (or 0 = none): no AA
    call    put_str_w
    jmp     .ao
.sm:mov     esi, s_aa_smsk                ; on, but it did not draw since the last refresh (1080I, split screen,
    cmp     byte [st_sm_adv], 0           ; mirror-only, no edges yet, a skipped binding): SEAM SKIP
    je      .sms
    mov     esi, s_aa_sm
.sms:
    call    put_str_w
    cmp     dword [OCC_seam_sbl], 0       ; GEAA budget cut: 'GEAA B<level>' (src/seam_model.c)
    je      .nad                          ; Budget level follows)
    mov     esi, s_aa_sa
    call    put_str_w
    mov     eax, [OCC_seam_sbl]
    call    put_dec_w
.nad:
    cmp     byte [st_sm_adv], 0
    je      .smz
    cmp     byte [OCC_seam_part], 0       ; P1: the live set is an incremental (fallback) one, not the BSP precompute
    je      .smf
    mov     esi, s_aa_smp                 ; ' PARTIAL'
    call    put_str_w
.smf:
    mov     esi, s_aa_smc                 ; ' CPU n.n'
    call    put_str_w
    mov     eax, [OCC_seam_cpu_us]        ; SEAM's CPU time per frame and its GPU span (average of the samples since
    mov     ecx, [OCC_seam_cpu_n]         ; the last refresh), 0.1 ms; '-' = no sample (the GPU span arrives two frames late)
    call    st_ms10
    mov     esi, s_aa_smg                 ; ' GPU n.n'
    call    put_str_w
    mov     eax, [OCC_seam_gpu_us]
    mov     ecx, [OCC_seam_gpu_n]
    call    st_ms10
    mov     esi, s_aa_tfms
    call    put_str_w
.smz:
    mov     dword [OCC_seam_cpu_us], 0
    mov     dword [OCC_seam_cpu_n], 0
    mov     dword [OCC_seam_gpu_us], 0
    mov     dword [OCC_seam_gpu_n], 0
    jmp     .ao
.am:mov     esi, s_aa_ms
    test    eax, 0x2000
    jz      .a1
    mov     esi, s_aa_ss
.a1:call    put_str_w
    push    eax
    mov     eax, ecx
    call    put_dec_w
    mov     ax, 'X'
    stosw
    pop     eax
    test    eax, 0x2000                   ; 2-sample supersample: which axis (H = 0x2021, V = 0x2012)
    jz      .a1h
    mov     edx, eax
    and     edx, 0xFF
    mov     esi, s_aa_h
    cmp     edx, 0x21
    je      .a1p
    mov     esi, s_aa_v
    cmp     edx, 0x12
    jne     .a1h
.a1p:call   put_str_w
.a1h:
    test    eax, 0x100
    jz      .a2
    mov     esi, s_aa_q
    call    put_str_w
.a2:test    eax, 0x200
    jz      .ao
    mov     esi, s_aa_g
    call    put_str_w
.ao:mov     esi, s_st_mem
    call    put_str_w
    mov     eax, [st_mmstats + 8]         ; available pages -> MB.x
    imul    eax, eax, 10
    shr     eax, 8                        ; pages*4KB/1024*10
    xor     edx, edx
    mov     ecx, 10
    div     ecx
    call    put_dec_w
    mov     ax, '.'
    stosw
    mov     eax, edx
    call    put_dec_w
    mov     esi, s_st_of
    call    put_str_w
    mov     eax, [st_mmstats + 4]         ; total pages -> MB
    shr     eax, 8
    call    put_dec_w
    mov     esi, s_st_mb
    call    put_str_w
    ; DYN: the LIVE render height / its maximum and the level changes so far. g_dyn_H is what dyn_set_level applies, for the
    ; governor (policy 1 / 2) and the legacy controller alike.
    cmp     dword [g_res_cur], DYN_MODE
    jne     .nodyn
    mov     eax, [g_dyn_H]
    test    eax, eax
    jz      .nodyn
    mov     esi, s_st_dyn
    call    put_str_w
    mov     eax, [g_dyn_H]
    call    put_dec_w
    mov     ax, '/'
    stosw
    mov     eax, [g_dyn_maxH]
    call    put_dec_w
    mov     esi, s_st_dync
    call    put_str_w
    mov     eax, [g_dyn_changes]
    call    put_dec_w
.nodyn:
    mov     esi, s_st_hint                ;
    call    put_str_w
    xor     eax, eax                      ; lines are NUL separated,
    stosw                                 ; list ends with an empty line
.nd:
    call    stats_load_line               ; CPU / GPU EST / waits (line 3)
    cmp     byte [set_pstats], 0          ; PERF STATS: GPU / CPU / sample lines
    je      .ng
    call    stats_gpu_lines
    call    stats_seam_line               ; rigid counts / skips / CPU / arena / cache (FULL)
    call    stats_opts_line               ; PERF OPTS state (FULL only, )
    call    st_tags_dbg
    jmp     .end
.ng:call    stats_gpu_lines.clr           ; LIGHT: keep the GPU sums short
.end:
    mov     dword [g_vis_dbg_exp], 0
    mov     dword [g_vis_dbg_raw], 0
    xor     eax, eax
    stosw
    call    st_wrap                       ; long lines -> continuation lines
    mov     dword [st_ready], 1
    popad
    ret

 ; counters accumulate while an overlay is visible (telem always),
; CPU is the current refresh average; arena KB includes the model tables only.
%macro SR_VAL 2
    mov     esi, %1
    call    put_str_w
    mov     eax, [%2]
    call    put_dec_w
%endmacro
stats_seam_line:
    cmp     byte [OCC_g_seam_on], 0
    je      .clr
    SR_VAL s_sm_parts, OCC_seam_rv_REC
    SR_VAL s_sm_skip, OCC_seam_rv_CAP
    SR_VAL s_sm_slash, OCC_seam_rv_SKIN
    SR_VAL s_sm_slash, OCC_seam_rv_MOVED
    SR_VAL s_sm_slash, OCC_seam_rv_ALPHA
    SR_VAL s_sm_slash, OCC_seam_rv_BAD
    SR_VAL s_sm_slash, OCC_seam_rv_NCAP
    SR_VAL s_sm_edges, OCC_seam_rv_TEST
    SR_VAL s_sm_slash, OCC_seam_rv_DRAW
    mov     esi, s_sm_cpu
    call    put_str_w
    mov     eax, [OCC_seam_rigid_us]
    mov     ecx, [OCC_seam_rigid_n]
    test    ecx, ecx
    jz      .none
    xor     edx, edx
    div     ecx
    call    put_dec_w
    jmp     .mem
.none:
    mov     ax, '-'
    stosw
.mem:
    mov     esi, s_sm_arena
    call    put_str_w
    mov     eax, [OCC_seam_rv_USED]
    shr     eax, 10
    call    put_dec_w
    mov     esi, s_sm_slash
    call    put_str_w
    mov     eax, [OCC_seam_rv_PEAK]
    shr     eax, 10
    call    put_dec_w
    SR_VAL s_sm_smm, OCC_seam_rv_HIT
    SR_VAL s_sm_slash, OCC_seam_rv_MISS
    SR_VAL s_sm_skin, OCC_seam_kv_PARTS           ; skinned part draws / first-person records, edges tested / lines, CPU us
    SR_VAL s_sm_slash, OCC_seam_kv_FP
    SR_VAL s_sm_edges, OCC_seam_kv_TEST
    SR_VAL s_sm_slash, OCC_seam_kv_DRAW
    mov     esi, s_sm_cpu
    call    put_str_w
    xor     eax, eax
    mov     ecx, [OCC_seam_skin_n]
    jecxz   .sk0
    mov     eax, [OCC_seam_skin_us]
    xor     edx, edx
    div     ecx
.sk0:
    call    put_dec_w
    xor     eax, eax
    stosw
.clr:
    mov     dword [OCC_seam_rigid_us], 0
    mov     dword [OCC_seam_rigid_n], 0
    mov     dword [OCC_seam_skin_us], 0
    mov     dword [OCC_seam_skin_n], 0
    ret
s_sm_parts: db 'GEAA RIGID P ', 0
s_sm_skip:  db ' SKIP ', 0
s_sm_slash: db '/', 0
s_sm_edges: db ' E ', 0
s_sm_cpu:   db ' CPU ', 0
s_sm_arena: db ' US ARENA KB ', 0
s_sm_smm:   db ' SMM H/M ', 0
s_sm_skin:  db ' SKIN P/FP ', 0

; st_wrap : every st_text line longer than the overlay width
; (g_st_x1 - 8) / 8 chars (8 UI units per char: wider than the font's average,
; so a wrapped line always fits) is split at its last space before the limit;
; continuation lines are indented 4 spaces. Rebuilt in st_wbuf, copied back
; (both 4096 wchars; the output is cut at the end, always NUL NUL terminated).
ST_TEXT_N equ 4096
st_wrap:
    HOOK_ENTER st_wrap
    pushad
    mov     eax, [g_st_x1]
    sub     eax, 8
    shr     eax, 3
    cmp     eax, 40
    jae     .w0
    mov     eax, 40
.w0:mov     [st_wlim], eax
    mov     esi, st_text
    mov     edi, st_wbuf
    lea     ebp, [st_wbuf + (ST_TEXT_N - 8) * 2] ; output limit (room for the terminators)
.ln:cmp     word [esi], 0
    je      .end                          ; empty line: end of text
    xor     ebx, ebx                      ; chars on this output line
.seg:                                     ; ESI = start of the rest of the line
    mov     ecx, esi                      ; scan up to the limit (or NUL)
    xor     edx, edx                      ; last space position (0 = none)
.sc:movzx   eax, word [ecx]
    test    eax, eax
    jz      .fits
    cmp     eax, ' '
    jne     .ns
    mov     edx, ecx
.ns:add     ecx, 2
    inc     ebx
    cmp     ebx, [st_wlim]
    jbe     .sc
    ; too long: break at the last space (or hard at the limit)
    test    edx, edx
    jz      .hard
    cmp     edx, esi
    je      .hard
    mov     ecx, edx                      ; copy [esi, space)
    jmp     .cp
.hard:sub   ecx, 2
.cp:cmp     esi, ecx
    jae     .ce
    cmp     edi, ebp
    jae     .end
    movsw
    jmp     .cp
.ce:xor     eax, eax                      ; end this output line
    stosw
.sk:cmp     word [esi], ' '               ; skip the spaces at the break
    jne     .ind
    add     esi, 2
    jmp     .sk
.ind:cmp    word [esi], 0
    je      .eol
    cmp     edi, ebp
    jae     .end
    mov     eax, 0x00200020               ; continuation indent: 4 spaces
    stosd
    stosd
    mov     ebx, 4
    jmp     .seg2
.seg2:                                    ; scan again counting from the indent
    mov     ecx, esi
    xor     edx, edx
    jmp     .sc
.fits:                                    ; rest of the line fits: copy with its NUL
    cmp     edi, ebp
    jae     .end
    movsw
    cmp     word [esi - 2], 0
    jne     .fits
    jmp     .ln
.eol:add    esi, 2                        ; (line ended right after the break)
    jmp     .ln
.end:xor    eax, eax
    stosw
    stosw
    mov     esi, st_wbuf                  ; copy back
    mov     ecx, edi
    sub     ecx, esi
    shr     ecx, 1
    mov     edi, st_text
    rep     movsw
    popad
    HOOK_EXIT st_wrap
    ret
ALIGN 4
st_wlim:     dd 0


; GPU lines (EDI = text): averages since the last stats update, then the sums restart. Nothing while no complete GPU
; frame is read. layout (every number is a per-frame average of the second, ms):
;   GPU EST 24.9 (SPAN 30.1) OF 31.9 MS FRAME  NV2A 246 MHZ  CPU 1399 MHZ  OVL CPU 0.8 GPU 0.8
;   GPU CLR .. SKY .. PREP .. OBJ .. BSP1 .. LIT .. BSPN .. FX .. GLOW .. SCOPE .. UPSC .. HUD .. IDLE ..
;   CPU CULL .. CLR .. SKY .. PREP .. OBJ .. BSP1 .. LIT .. BSPN .. FX .. GLOW .. SCOPE .. UPSC .. HUD ..
;   LIT FLARE .. LIGHTS .. DEC1 .. ENVSHD .. DEC2 .. SPEC ..    BSPN ..    FX ..
; EST = the governor's busy estimate (gov_gpu_busy_last), SPAN = measured window begin -> Present
; (the estimate includes Present-side work). HUD excludes UPSC and IDLE (the GPU idle while the CPU sits in the limiter);
; CPU phases exclude the waits, the limiter, the culler (CULL) and the upscale (UPSC).
stats_gpu_lines:
    mov     ecx, [g_gt_n]
    test    ecx, ecx
    jz      .clr
    mov     esi, s_st_gpu
    cmp     dword [OCC_gov_gpu_meas], 0   ; the label says EST only when the number is the busy estimate (else the measured span)
    je      .ge
    cmp     dword [OCC_gov_gpu_busy_last], 0
    jne     .gf
.ge:mov     esi, s_st_gpum
.gf:                                      ; GPU EST <busy estimate, Present side included > (SPAN <measured span>) OF <period> MS FRAME
    call    put_str_w
    mov     eax, [g_gt_span]
    xor     edx, edx
    div     ecx
    call    put_us_ms_w
    mov     esi, s_st_gspan
    call    put_str_w
    mov     eax, [g_gt_msp]
    xor     edx, edx
    div     ecx
    call    put_us_ms_w
    mov     esi, s_st_gper
    call    put_str_w
    mov     eax, [g_gt_per]
    mov     ebx, [g_gt_nper]
    test    ebx, ebx
    jz      .p0
    xor     edx, edx
    div     ebx
.p0:call    put_us_ms_w
    mov     esi, s_st_gfrm
    call    put_str_w
    mov     esi, s_st_nv2a                ; real clocks: NV2A core PLL, CPU (TSC)
    call    put_str_w
    call    nv2a_mhz
    call    put_dec_w
    mov     esi, s_st_cpum
    call    put_str_w
    mov     eax, [g_tsc_per_us]
    call    put_dec_w
    mov     esi, s_st_mhzs
    call    put_str_w
    mov     esi, s_ld_ovl                 ; the overlay's own cost (CPU: stats_load_line's frame count; GPU: OVL slot)
    call    put_str_w
    mov     eax, [g_ovl_cyc]
    mov     ebx, [g_tsc_per_us]
    mov     esi, [st_ldn]
    test    ebx, ebx
    jz      .o0
    test    esi, esi
    jz      .o0
    xor     edx, edx
    div     ebx
    xor     edx, edx
    div     esi
    jmp     .o1
.o0:xor     eax, eax
.o1:call    put_us_ms_w
    mov     esi, s_ld_ovg
    call    put_str_w
    mov     eax, [g_ovl_gus]
    mov     ebx, [g_ovl_gn]
    test    ebx, ebx
    jz      .o2
    xor     edx, edx
    div     ebx
.o2:call    put_us_ms_w
%ifdef HANGG
    push    ecx                          ; GPU sample count remains live for .grp / .det
    mov     esi, s_st_dev
    call    put_str_w
    mov     eax, [OCC_dev_sum_us]
    mov     ecx, [OCC_dev_n]
    test    ecx, ecx
    jz      .dev0
    xor     edx, edx
    div     ecx
.dev0:
    call    put_us_ms_w
    mov     ax, '/'
    stosw
    mov     eax, [OCC_dev_max_us]
    call    put_us_ms_w
    mov     dword [OCC_dev_sum_us], 0
    mov     dword [OCC_dev_n], 0
    mov     dword [OCC_dev_max_us], 0
    pop     ecx
%endif
    xor     eax, eax
    stosw
    mov     esi, s_st_gpuln               ; 'GPU ' + the groups
    call    put_str_w
    mov     edx, g_gt_us                  ; GPU ms per group
    mov     ebp, gt_groups_g
    call    .grp
    mov     esi, s_st_cpu                 ; CPU ms per group (same points)
    call    put_str_w
    mov     edx, g_gt_cpu
    mov     ebp, gt_groups_c
    call    .grp
    ; detail lines: GPU ms of the fine phases inside LIT / BSPN / FX
    mov     esi, s_dt_lit
    mov     ebx, GM_FLR
    mov     ebp, 6
    call    .det
    mov     esi, s_dt_bspn
    mov     ebx, GM_P1
    mov     ebp, 6
    call    .det
    mov     esi, s_dt_fx
    mov     ebx, GM_FXP
    mov     ebp, 5
    call    .det
%ifdef HANGG
    push    edi                          ; the ATTR line after the phase / detail lines (src/fa.c fa_stats_line:
    call    OCC_fa_stats_line            ; the governor window's bucket means + GPU idle split; dev flavours only)
    add     esp, 4
    mov     edi, eax
    xor     eax, eax
    stosw
%endif
.clr:
    push    edi
    xor     eax, eax
    mov     edi, g_gt_us
    mov     ecx, GT_CLR_DW                ; us, cpu, span, per, nper, n, msp
    rep     stosd
    mov     [g_gt_frames], eax
    mov     [g_vw_cyc], eax
    mov     [g_ovl_cyc], eax              ; (printed above, summed by present_hook / gpu_frame)
    mov     [g_ovl_gus], eax
    mov     [g_ovl_gn], eax
    mov     [g_xs_cull], eax              ; (the CULL / UPSC CPU sums restart with g_gt_n)
    mov     [g_xs_upsc], eax
    pop     edi
    ret
; .grp: EBP = group table (GT_NGROUP x name, first phase, count), EDX = per-phase sums (us), ECX = frames
.grp:
    xor     ebx, ebx
.gl:mov     esi, [ebp + ebx*4]            ; name, first, count (3 dd)
    call    put_str_w
    mov     esi, [ebp + ebx*4 + 4]
    mov     eax, [ebp + ebx*4 + 8]
    push    ecx
    push    ebx
    mov     ebx, eax
    xor     eax, eax
.gs:add     eax, [edx + esi*4]
    inc     esi
    dec     ebx
    jnz     .gs
    pop     ebx
    pop     ecx
    push    edx
    xor     edx, edx
    div     ecx                           ; per frame
    call    put_us_ms_w
    pop     edx
    add     ebx, 3
    cmp     ebx, 3 * GT_NGROUP
    jb      .gl
    xor     eax, eax
    stosw
    ret
; .det: ESI = line prefix, EBX = first fine phase, EBP = count (GPU ms)
.det:
    call    put_str_w
.dl:mov     esi, [gt_fine_names + ebx*4]
    call    put_str_w
    mov     eax, [g_gt_us + ebx*4]
    xor     edx, edx
    div     ecx
    call    put_us_ms_w
    inc     ebx
    dec     ebp
    jnz     .dl
    xor     eax, eax
    stosw
    ret

put_tenths_w:                             ; EAX tenths -> 'n.d' utf16
    push    ecx
    push    edx
    xor     edx, edx
    mov     ecx, 10
    div     ecx
    call    put_dec_w
    mov     ax, '.'
    stosw
    mov     eax, edx
    call    put_dec_w
    pop     edx
    pop     ecx
    ret

; governor FULL stats, last block (cleanup): GOV line, ADAPTIVE QUALITY / opts line, OCC line
;  GOV T 33.3 C 15.5 G EST 25.8 CPU LV a/b/c/d/e P 12/5  MK 9US
;      LV = the governor's levers in order LTRI / RAD / DEC / RES / ODT / GEAA (light triangle clip, light radius, decal LOD,
;      resolution steps, OBJECT DETAIL, the GEAA budget's band - ADAPTIVE QUALITY only); gov_lv[0] = GL_OCC (reserved
;      since governor M0, the culler is never shed) and gov_lv[3] = GL_SPEC (reserved since ) are always 0, not shown.
;      G EST = the governor's 0.5 s window GPU busy ESTIMATE (a different average from the GPU EST line).
;  ADAPTIVE QUALITY ON  LIGHT SC 3 45% T5.7% 477US M2 N1  CONE 2  SHD LOD 0  VIS LATE 0   (SHD SC gone)
;  OCC ON MTR 2140 US  CPU 2.1 MS AVG  BSP 695  SCN 40  ENV 1204  TESTS 300 US  OBJ 33/38  PARTS 1/3  TRIS 1867/2480  LGT 0/4  SHD 0
;      FXP 1/6  PTL 34/49  DEC 2/0/2  SKY 0 0%
; MTR = gov_meter[0], the culler's CPU of the last finished frame as the governor reads it (governor M0; OFF: 'OCC OFF MTR 0 US'
; and nothing else). OCC CPU is the average over the second (g_oc_sum, summed per frame in occ_pub while FULL); TESTS = total - BSP - SCN - ENV
; (object / part / light / decal tests and the hi-Z build). The counters (OBJ ... SKY) are the last frame, h/t = hidden / tested.
; Every occ_last field is read through OCC_ovf_<field> (src/occ.c): no struct offsets here.
%macro OV_PAIR 3                              ; label, hidden field, tested field
    mov     esi, %1
    call    put_str_w
    mov     eax, [%2]
    call    put_dec_w
    mov     ax, '/'
    stosw
    mov     eax, [%3]
    call    put_dec_w
%endmacro
stats_opts_line:
    mov     esi, s_po_gov                 ; target, CPU / GPU ms (window), bottleneck, levers, probes / kept
    call    put_str_w
    mov     eax, [OCC_gov_last_target]
    call    put_us_ms_w
    mov     esi, s_po_gc
    call    put_str_w
    mov     eax, [OCC_gov_last_cpu]
    call    put_us_ms_w
    mov     esi, s_po_gg
    call    put_str_w
    mov     eax, [OCC_gov_last_gpu]
    call    put_us_ms_w
    mov     esi, s_po_gbc
    cmp     dword [OCC_gov_last_bn], 2
    jne     .gb
    mov     esi, s_po_gbg
.gb:call    put_str_w
    push    ebx                           ; 'LV a/b/c/d/e/f' = light clip / light radius / decal LOD / resolution steps /
    mov     ebx, 1                        ; object detail / GEAA (slot 0 = reserved GL_OCC, governor M0, and slot 3 = reserved
.gl:cmp     ebx, 3                        ; GL_SPEC, skipped)
    je      .gn
    mov     eax, [OCC_gov_lv + ebx*4]
    call    put_dec_w
    cmp     ebx, 7                        ; GEAA (lever 7 GL_SEAM, ) is the last shown
    je      .gn
    mov     ax, '/'
    stosw
.gn:inc     ebx
    cmp     ebx, 8
    jb      .gl
    pop     ebx
    mov     esi, s_po_gp
    call    put_str_w
    mov     eax, [OCC_gov_probes]
    call    put_dec_w
    mov     ax, '/'
    stosw
    mov     eax, [OCC_gov_kept]
    call    put_dec_w
    mov     esi, s_po_mk                  ; governor GPU marker CPU us per frame
    call    put_str_w
    mov     eax, [g_gm_last_us]
    call    put_dec_w
    mov     ax, 'U'
    stosw
    mov     ax, 'S'
    stosw
    xor     eax, eax
    stosw
    mov     esi, s_po_off                 ; --- ADAPTIVE QUALITY + what the opts did
    cmp     byte [g_popts_on], 0
    je      .o
    mov     esi, s_po_on
.o: call    put_str_w
    mov     esi, s_po_lsc                 ; lights scissored, avg screen %
    call    put_str_w
    mov     eax, [g_lsc_last_n]
    call    put_dec_w
    mov     ecx, [g_lsc_last_n]
    mov     ax, ' '
    stosw
    xor     eax, eax
    jecxz   .l0
    mov     eax, [g_lsc_last_c]
    xor     edx, edx
    div     ecx
.l0:call    put_dec_w
    mov     ax, '%'
    stosw
    mov     eax, [g_lgt_last_t]           ; light triangle clip: T avg%, CPU us, multi-rect / stock draws
    cmp     eax, -1
    je      .lt
    mov     ax, ' '
    stosw
    mov     ax, 'T'
    stosw
    mov     eax, [g_lgt_last_t]
    call    put_tenths_w
    mov     ax, '%'
    stosw
    mov     ax, ' '
    stosw
    mov     eax, [g_lgt_last_us]
    call    put_dec_w
    mov     ax, 'U'
    stosw
    mov     ax, 'S'
    stosw
    mov     ax, ' '
    stosw
    mov     ax, 'M'
    stosw
    mov     eax, [g_lgt_last_m]
    call    put_dec_w
    mov     ax, ' '
    stosw
    mov     ax, 'N'
    stosw
    mov     eax, [g_lgt_last_n]
    call    put_dec_w
.lt:mov     esi, s_po_cone
    call    put_str_w
    mov     eax, [g_lsc_last_k]
    call    put_dec_w
    mov     esi, s_po_slod                ; shadows skipped by the shadow LOD (last frame)
    call    put_str_w
    mov     eax, [OCC_ovf_shdlod]
    call    put_dec_w
    mov     esi, s_po_vis                 ; flare results used one frame late
    call    put_str_w
    mov     eax, [g_vis_late_l]
    call    put_dec_w
    xor     eax, eax                          ; --- OCC line (governor M0: also with the culler OFF, as 'OCC OFF MTR 0 US')
    stosw
    mov     esi, s_po_occ                     ; ON / OFF (the player's OCCLUSION CULLING; the governor never changes it)
    cmp     byte [g_occ_on], 0
    jne     .on
    mov     esi, s_po_occf
.on:call    put_str_w
    mov     eax, [OCC_gov_meter]              ; governor M0: the culler's CPU meter gov_meter[0], last frame (us; 0 when OFF)
    call    put_dec_w
    mov     esi, s_po_ous
    call    put_str_w
    cmp     byte [g_occ_on], 0
    je      .e
    mov     esi, s_po_ocpu                    ; culler CPU: the average over the stats second (g_oc_sum / g_oc_n)
    call    put_str_w
    mov     ebx, [g_oc_n]
    test    ebx, ebx
    jz      .c0
    mov     eax, [g_oc_sum]                   ; total (us)
    call    .avg
    mov     ebp, eax
    call    put_us_ms_w
    mov     esi, s_po_oavg
    call    put_str_w
    mov     esi, s_po_ocb                     ; BSP / SCN / ENV in us, TESTS = what the total has beyond them
    call    put_str_w
    mov     eax, [g_oc_sum + 4]
    call    .avg
    call    put_dec_w
    sub     ebp, eax
    mov     esi, s_po_ocs
    call    put_str_w
    mov     eax, [g_oc_sum + 8]
    call    .avg
    call    put_dec_w
    sub     ebp, eax
    mov     esi, s_po_oce
    call    put_str_w
    mov     eax, [g_oc_sum + 12]
    call    .avg
    call    put_dec_w
    sub     ebp, eax
    jns     .c1
    xor     ebp, ebp
.c1:mov     esi, s_po_oct
    call    put_str_w
    mov     eax, ebp
    call    put_dec_w
    mov     esi, s_po_ous
    call    put_str_w
    jmp     .c2
.c0:xor     eax, eax                          ; (no frame summed: stats just came on)
    call    put_us_ms_w
    mov     esi, s_po_oavg
    call    put_str_w
.c2:xor     eax, eax
    mov     [g_oc_n], eax
    mov     [g_oc_sum], eax
    mov     [g_oc_sum + 4], eax
    mov     [g_oc_sum + 8], eax
    mov     [g_oc_sum + 12], eax
    OV_PAIR s_po_oobj, OCC_ovf_occl, OCC_ovf_otests       ; objects hidden / tested
    OV_PAIR s_po_opt, OCC_ovf_pocc, OCC_ovf_ptest         ; model parts hidden / tested
    OV_PAIR s_po_opass, OCC_ovf_ptocc, OCC_ovf_ptris      ; level triangles hidden / tested
    OV_PAIR s_po_olgt, OCC_ovf_lhid, OCC_ovf_ltest        ; Dynamic-light spheres hidden / tested
    mov     esi, s_po_oshd                    ; whole object shadows culled before their caster
    call    put_str_w
    mov     eax, [OCC_ovf_shdocc]
    call    put_dec_w
    OV_PAIR s_po_ofxp, OCC_ovf_fxcull, OCC_ovf_fxpart     ; transparent model parts hidden / tested
    OV_PAIR s_po_optl, OCC_ovf_ptlocc, OCC_ovf_ptln       ; particles hidden / tested
    mov     esi, s_po_odec                    ; decals hidden / layer-limited / tested
    call    put_str_w
    mov     eax, [OCC_ovf_decocc]
    call    put_dec_w
    mov     ax, '/'
    stosw
    mov     eax, [OCC_ovf_decstack]
    call    put_dec_w
    mov     ax, '/'
    stosw
    mov     eax, [OCC_ovf_decn]
    call    put_dec_w
    cmp     byte [g_occ_on], 2                ; sky rects (kept %)
    jb      .e
    mov     esi, s_po_osky
    call    put_str_w
    mov     eax, [OCC_ovf_sky_n]
    call    put_dec_w
    mov     ax, ' '
    stosw
    mov     eax, [OCC_ovf_sky_keep]
    xor     edx, edx
    mov     ecx, 10
    div     ecx
    call    put_dec_w
    mov     ax, '%'
    stosw
.e: xor     eax, eax
    stosw
    ret
.avg:                                         ; EAX = TSC sum, EBX = frames -> EAX = us per frame (keeps ECX, EDX)
    push    ecx
    push    edx
    xor     edx, edx
    mov     ecx, [g_tsc_per_us]
    test    ecx, ecx
    jz      .a0
    div     ecx
    xor     edx, edx
    div     ebx
    jmp     .a1
.a0:xor     eax, eax
.a1:pop     edx
    pop     ecx
    ret
s_po_gov:   db 'GOV T ', 0
s_po_gc:    db ' C ', 0
s_po_gg:    db ' G EST ', 0
s_po_gbc:   db '  CPU LV ', 0
s_po_gbg:   db '  GPU LV ', 0
s_po_gp:    db '  P ', 0
s_po_vis:   db '  VIS LATE ', 0
s_po_slod:  db '  SHD LOD ', 0
s_po_occ:    db 'OCC ON MTR ', 0               ; Governor M0
s_po_occf:   db 'OCC OFF MTR ', 0
s_po_mk:     db '  MK ', 0
s_po_oobj:    db '  OBJ ', 0
s_po_olgt:    db '  LGT ', 0
s_po_oshd:    db '  SHD ', 0
s_po_opass:    db '  TRIS ', 0
s_po_osky:    db '  SKY ', 0
s_po_ocpu:    db '  CPU ', 0
s_po_oavg:    db ' MS AVG', 0
s_po_ocb:     db '  BSP ', 0
s_po_ocs:     db '  SCN ', 0
s_po_oce:     db '  ENV ', 0
s_po_oct:     db '  TESTS ', 0
s_po_ous:     db ' US', 0
s_po_ofxp:    db '  FXP ', 0
s_po_odec:    db '  DEC ', 0
s_po_optl:    db '  PTL ', 0
s_po_opt:    db '  PARTS ', 0
; NV2A core clock from its PLL: NV_PRAMDAC_NVPLL_COEFF (0xFD680500) = M [7:0],
; N [15:8], P [18:16]; f = 16.6667 MHz * N / (M << P) (stock 233). EAX = MHz, keeps the rest.
nv2a_mhz:
    push    ecx
    push    edx
    mov     eax, [0xFD680500]
    movzx   ecx, al                           ; M
    test    ecx, ecx
    jz      .z
    mov     edx, eax
    shr     edx, 16
    and     edx, 7
    xchg    ecx, edx                          ; ECX = P, EDX = M
    shl     edx, cl
    mov     ecx, edx                          ; M << P
    movzx   eax, ah                           ; N
    imul    eax, eax, 16667
    xor     edx, edx
    div     ecx
    xor     edx, edx
    mov     ecx, 1000
    add     eax, 500
    div     ecx
    jmp     .x
.z: xor     eax, eax
.x: pop     edx
    pop     ecx
    ret
put_us_ms_w:                              ; EAX us -> 'ms.d' utf16
    push    ecx
    push    edx
    xor     edx, edx
    mov     ecx, 100
    div     ecx                           ; tenths of ms
    xor     edx, edx
    mov     ecx, 10
    div     ecx
    call    put_dec_w
    mov     ax, '.'
    stosw
    mov     eax, edx
    call    put_dec_w
    pop     edx
    pop     ecx
    ret

put_mb_w:                                 ; EAX bytes -> 'M.m' utf16
    push    eax
    push    ecx
    push    edx
    shr     eax, 10                       ; KB
    imul    eax, eax, 10
    shr     eax, 10                       ; MB*10
    xor     edx, edx
    mov     ecx, 10
    div     ecx
    call    put_dec_w
    mov     ax, '.'
    stosw
    mov     eax, edx
    call    put_dec_w
    pop     edx
    pop     ecx
    pop     eax
    ret

put_hex_w:                                ; EAX -> 4 hex digits utf16
    push    ecx
    push    edx
    mov     ecx, 4
    rol     eax, 16
.h: rol     eax, 4
    mov     edx, eax
    and     edx, 0xF
    add     dl, '0'
    cmp     dl, '9'
    jbe     .ok
    add     dl, 7
.ok:movzx   dx, dl
    mov     [edi], dx
    add     edi, 2
    loop    .h
    pop     edx
    pop     ecx
    ret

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
s_st_fps:     db 'FPS ', 0
s_st_unc:     db ' UNCAPPED', 0
s_st_tear:    db ' TEARS ', 0
s_st_ip:      db '  IPK ', 0
s_st_lan:     db '  LAN ', 0
s_st_bld:     db '  ', BUILD_TAG, 0
s_st_abr:     db '  R:', 0
s_st_abl:     db '  L:', 0
ALIGN 4
    FR_GUARD_BEGIN ab_lbl
ab_lbl:       dd s_st_abr, s_st_abl
    FR_GUARD_END ab_lbl
s_st_abon:    db ' ON', 0
s_st_aboff:   db ' OFF', 0
%ifdef TELEM
s_st_camo:    db '  CAMO', 0
%endif
st_tears:     dd 0
st_ip:        dd 0
s_st_hint:    db '   (BACK+DOWN: STATS)', 0
s_aa_n0:      db 'NO AA', 0
s_aa_sm:      db 'GEAA', 0                ; (+ ' CPU n.n GPU n.n MS')
s_aa_smsk:    db 'GEAA SKIP', 0           ; SEAM selected, no pass drew since the last refresh
s_aa_sa:      db ' B', 0                  ; the GEAA BUDGET's level (' A' = SEAM ADAPTIVE)
s_aa_smp:     db ' PARTIAL', 0            ; P1: SEAM drew from an incremental set (no BSP precompute)
s_aa_smc:     db ' CPU ', 0
s_aa_smg:     db ' GPU ', 0
st_sm_runs:   dd 0                        ; seam_runs at the last refresh
st_sm_adv:    db 0                        ; 1 = it advanced since the refresh before
s_aa_tfms:    db ' MS', 0
s_aa_ms:      db 'MSAA ', 0
s_aa_ss:      db 'SSAA ', 0
s_aa_q:       db ' Q', 0
s_aa_g:       db ' G', 0
s_aa_h:       db ' H', 0
s_aa_v:       db ' V', 0
s_st_mem:     db '  FREE ', 0
s_st_of:      db '/', 0
s_st_mb:      db 'MB', 0
s_st_ms:      db '  ', 0
s_st_dyn:     db '  DYN ', 0
s_st_dync:    db ' C ', 0
s_st_gpu:     db 'GPU EST ', 0
s_st_gpum:    db 'GPU ', 0
s_st_gspan:   db ' (SPAN ', 0
s_st_gper:    db ') OF ', 0
s_st_gfrm:    db ' MS FRAME', 0
s_st_gpuln:   db 'GPU ', 0
s_st_nv2a:    db '  NV2A ', 0
s_st_cpum:    db ' MHZ  CPU ', 0
s_st_mhzs:    db ' MHZ', 0
GT_NGROUP     equ 13
; group tables: name, first phase, count (phases GM_PH + 0 / 1 / 2 = UPSC / WAIT / CULL: 49_gpu_markers, GT_NX)
    FR_GUARD_BEGIN gt_groups_g
gt_groups_g:  dd s_gtc, GM_WB, 1,  s_gt0, GM_SKY, 1,  s_gt7, GM_PREP, 1,  s_gt1, GM_OBJ, 1
              dd s_gt2, GM_BSP1, 1,  s_gt3, GM_FLR, 6,  s_gt4, GM_P1, 6,  s_gt5, GM_FXP, 5
              dd s_gt6, GM_POST, 1,  s_gt8, GM_SCOPEA, 1,  s_gtu, GM_PH + 0, 1,  s_gt9, GM_SCOPEB, 1
              dd s_gtw, GM_PH + 1, 1
    FR_GUARD_END gt_groups_g
    FR_GUARD_BEGIN gt_groups_c
gt_groups_c:  dd s_gtl, GM_PH + 2, 1,  s_gtc2, GM_WB, 1,  s_gt0, GM_SKY, 1,  s_gt7, GM_PREP, 1
              dd s_gt1, GM_OBJ, 1,  s_gt2, GM_BSP1, 1,  s_gt3, GM_FLR, 6,  s_gt4, GM_P1, 6
              dd s_gt5, GM_FXP, 5,  s_gt6, GM_POST, 1,  s_gt8, GM_SCOPEA, 1,  s_gtu, GM_PH + 0, 1
              dd s_gt9, GM_SCOPEB, 1
    FR_GUARD_END gt_groups_c
    FR_GUARD_BEGIN gt_fine_names
gt_fine_names: dd 0, 0, 0, 0, 0
              dd s_fn_flr, s_fn_lgt, s_fn_dc1, s_fn_shd, s_fn_dc2, s_fn_spl
              dd s_fn_p1, s_fn_p2, s_fn_p3, s_fn_p4, s_fn_trs, s_fn_p6
              dd s_fn_fxp, s_fn_tr1, s_fn_wat, s_fn_tr2, s_fn_fog
    FR_GUARD_END gt_fine_names
s_gtc:        db 'CLR ', 0
s_gtc2:       db '  CLR ', 0
s_gtl:        db 'CULL ', 0
s_gtu:        db '  UPSC ', 0
s_gtw:        db '  IDLE ', 0
s_dt_lit:     db 'LIT ', 0
ALIGN 4
s_dt_bspn:    db 'BSPN ', 0
s_dt_fx:      db 'FX ', 0
s_fn_flr:     db 'FLARE ', 0            ; Lens-flare tests 0x60560; object shadows draw in OBJ
s_fn_lgt:     db '  LIGHTS ', 0
s_fn_dc1:     db '  DEC1 ', 0
s_fn_shd:     db '  ENVSHD ', 0         ; Environment lightmap-shadow pass 0x758E0
s_fn_dc2:     db '  DEC2 ', 0
s_fn_spl:     db '  SPEC ', 0
s_fn_p1:      db 'SPLM ', 0
s_fn_p2:      db '  RMASK ', 0
s_fn_p3:      db '  MIRR ', 0
s_fn_p4:      db '  REFL ', 0
s_fn_trs:     db '  TRS ', 0
s_fn_p6:      db '  FOG ', 0
s_fn_fxp:     db 'PRE ', 0
s_fn_tr1:     db '  TR1 ', 0
s_fn_wat:     db '  WATER ', 0
s_fn_tr2:     db '  TR2 ', 0
s_fn_fog:     db '  PFOG ', 0
s_po_off:     db 'ADAPTIVE QUALITY OFF', 0
s_po_on:      db 'ADAPTIVE QUALITY ON', 0
s_po_lsc:     db '  LIGHT SC ', 0
s_po_cone:    db '  CONE ', 0
s_gt0:        db '  SKY ', 0
s_gt7:        db '  PREP ', 0
s_st_cpu:     db 'CPU ', 0
s_gt1:        db '  OBJ ', 0
s_gt2:        db '  BSP1 ', 0
s_gt3:        db '  LIT ', 0
s_gt4:        db '  BSPN ', 0
s_gt5:        db '  FX ', 0
s_gt6:        db '  GLOW ', 0
s_gt8:        db '  SCOPE ', 0
s_gt9:        db '  HUD ', 0
ALIGN 4
    FR_GUARD_BEGIN st_wbuf
st_wbuf:      times 4096 dw 0                ; st_wrap output
    FR_GUARD_END st_wbuf
    FR_GUARD_BEGIN st_text
st_text:      times 4096 dw 0
    FR_GUARD_END st_text


; ############################################################################
%ifdef HANGG
s_st_dev: db ' DEV ', 0
%endif
