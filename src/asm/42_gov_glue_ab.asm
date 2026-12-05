; GOVERNOR (PERF OPTIMIZATIONS on): per-frame CPU time from the TSC.
; Frame-rate pressure g_gov_lv 0..GOV_MAX: +1 every 0.5 s while the smoothed frame
; time is above target/0.9 (below 90% of the 30/60 FPS cap), -1 every 2 s while it is
; under target/0.97. Level n scales omni-light clip radius by (1 - 0.05 n).
; CPU busy = frame minus GPU, vsync, sleep and flare waits; busy > 90% -> CPU-bound: no per-draw triangle clips; the
; clips also stop for the frame once they used 10% of the target frame time.
; ---------------------------------------------------------------------------
GOV_MAX     equ 4
gov_tick:
    pushad
%ifdef HANGG
    call    OCC_dev_frame
    mov     [gov_dev_fr], eax
%endif
    rdtsc
    mov     ecx, eax
    xchg    ecx, [gov_t]
    test    ecx, ecx
    jz      .x0
    sub     eax, ecx                          ; frame TSC
%ifdef HANGG
    mov     edx, eax
    sub     edx, [gov_dev_fr]
    ja      .dv
    mov     edx, 1                            ; never divide by zero on an all-dev frame
.dv:mov     eax, edx
%else
    mov     ecx, [g_ovl_fr]                   ; minus our stats overlay (absent in real play;
                                              ; it made the governors shed early with STATS on)
    mov     edx, eax
    shr     edx, 1
    cmp     ecx, edx
    jbe     .ov
    mov     ecx, edx                          ; (at most half the frame)
.ov:sub     eax, ecx
%endif
    call    gov_step
.x0:popad
    ret
gov_step:                                     ; EAX = frame time (TSC)
    pushad
    mov     ebx, eax
    mov     esi, [g_tsc_per_us]
    test    esi, esi
    jz      .x
    xor     edx, edx
    div     esi                               ; frame us
    cmp     eax, 250000
    ja      .x                                ; load / pause: ignore
    mov     edi, eax
    mov     eax, [gov_ema]                    ; ema += (t - ema) / 8
    sub     edi, eax
    sar     edi, 3
    add     eax, edi
    mov     [gov_ema], eax
    mov     ecx, 33333                        ; target (FRAME RATE 30 / 60)
    cmp     byte [set_fps], 0
    je      .t
    mov     ecx, 16667
.t: mov     [gov_cap], ecx                    ; the target of every governor lever (governor the
                                              ; lights too; -ip2 aimed them at 30 always)
    ; CPU safety budget for the clips: 50% of the target frame (the
    ; clips are free while the GPU is the bottleneck, g_cpu_bound stops them)
    mov     eax, ecx
    shr     eax, 1
    imul    eax, esi
    mov     [gov_clip_budget], eax
    mov     dword [g_clip_frame], 0
    ; CPU-bound? (busy = frame - waits of the frame)
    mov     eax, [gov_wl]
    mov     edx, [g_wait_all]
    mov     [gov_wl], edx
    sub     edx, eax                          ; waits (TSC)
%ifdef HANGG
    xor     eax, eax
    xchg    eax, [gov_dev_fr]
    sub     edx, eax                          ; dev already removed from the frame interval
    jae     .dw
    xor     edx, edx
.dw:
%endif
    mov     eax, ebx                          ; busy per mille, smoothed
    sub     eax, edx                          ; over ~16 frames (as the LOAD line averages);
    jae     .bp                               ; CPU-bound above 95% busy
    xor     eax, eax
.bp:mov     [gov_cpu_tsc], eax                ; governor this frame's CPU busy (TSC)
    mov     ecx, 1000
    mul     ecx
    div     ebx
    cmp     eax, 1000
    jbe     .bq
    mov     eax, 1000
.bq:mov     ecx, [gov_busy]
    sub     eax, ecx
    sar     eax, 4
    add     eax, ecx
    mov     [gov_busy], eax
    mov     byte [g_cpu_bound], 0
    cmp     eax, 950
    jbe     .lv
    mov     eax, [gov_ema]                    ; and the frame is slower than
    imul    eax, eax, 100                     ; the cap (at the cap Halo's own frame limiter
    mov     ecx, [gov_cap]                    ; spins = 'busy' but costs nothing)
    imul    ecx, ecx, 105
    cmp     eax, ecx
    jbe     .lv
    mov     byte [g_cpu_bound], 1
.lv:                                          ; governor the unified governor (src/gov.c)
    xor     eax, eax                          ; governor levers allowed: bit 1 light per-draw clip (POPT_LTRI), bits 2-4 light
                                              ; radius / decal LOD (ADAPTIVE QUALITY; bit 3 = GL_SPEC: reserved, ;
                                              ; bit 0 = GL_OCC: reserved, governor M0 - the governor never sheds the culler)
    test    byte [g_popts_eff], POPT_LTRI
    jz      .a3
    or      al, 2
.a3:test    byte [g_popts_eff], POPT_GOV
    jz      .ag                               ; governor AQ off drops only the visual levers - the resolution
    or      al, 4 | 16 | 64 | 128             ; (governor bit 7: AQ on = the lossy CPU levers too)
                                              ; lever belongs to DYNAMIC RESOLUTION (Hardware: AQ off + dyn
                                              ; = size stuck at the max, neither controller ran)
    test    byte [g_popts_eff], POPT_LSC      ; the radius is applied on the light-scissor path only
    jnz     .ag                               ; (43_lights .on) - perf_disable 2 masks it: no radius lever
    and     al, ~4                            ; (it would shrink nothing)
.ag:                                          ; (lever 7 GL_SEAM = the GEAA lever; gov.c sets its allow bit 0x100 from bit 7 = AQ)
    ; governor GL_RES (bit 5) = render height steps while DYNAMIC RESOLUTION runs (mode 6, no switch pending, no dyn_test)
    xor     ecx, ecx
    cmp     dword [g_res_cur], DYN_MODE
    jne     .r0
    cmp     dword [g_res_pending], -1
    jne     .r0
    cmp     dword [g_dyn_test], 0
    jne     .r0
    push    eax
    mov     eax, [g_dyn_maxH]
    mov     [OCC_gov_res_maxH], eax
    sub     eax, [g_dyn_minH]
    jbe     .r1
    xor     edx, edx
    mov     ecx, 36
    div     ecx
    mov     ecx, eax
.r1:pop     eax
    jecxz   .r0
    or      al, 32
.r0:mov     [OCC_gov_res_steps], ecx
    mov     edx, [g_dyn_H]                    ; the height in use (policy 0 / 3: dyn_tick's) for the
    mov     [OCC_gov_res_H], edx              ; governor's estimate history
.a1:cmp     byte [g_gov_en], 0                ; governor A/B: governor off -> no lever allowed (all 0)
    jne     .a4
    xor     eax, eax
.a4:mov     [OCC_gov_allow], eax
    mov     [OCC_gov_tsc_us], esi             ; governor TSC per us for the C meters
    mov     dword [OCC_pf_wait], g_wait_all   ; the attribution thunks subtract the waits booked inside a bucket
    ; governor meters: CPU us of our work behind each CPU lever (last finished frame). [0] is gone (#339): the culler's own CPU
    ; (governor M0, stats OCC MTR, telem met0) is the profiling module's pf_us[PQ_CULL] (src/pf.c; the asm reads pf_cull_us)
    mov     eax, [g_lgt_last_us]              ; light per-draw clip (incl. multi-rect)
    mov     [OCC_gov_meter + 4], eax
    xor     ecx, ecx                          ; active: not in the main menu / a loading screen
    cmp     word [MAP_TYPE_ADDR], 2
    je      .a2
    cmp     dword [g_loading_override], 0
    jne     .a2
    inc     ecx
.a2:push    ecx                               ; active
    push    dword [gov_cap]                   ; target us (FRAME RATE 30 / 60)
    xor     eax, eax
    xchg    eax, [g_gpu_fr_us]                ; GPU span (0 = none measured since the last frame)
    push    eax
    mov     eax, [g_gw_gpu]                   ; CPU wait on the GPU this frame (us)
    mov     edx, eax
    xchg    edx, [gov_gw_prev]
    sub     eax, edx
    xor     edx, edx
    div     esi
    push    eax
    mov     eax, [gov_cpu_tsc]                ; CPU busy us
    xor     edx, edx
    div     esi
    push    eax
    mov     eax, ebx                          ; frame us
    xor     edx, edx
    div     esi
    push    eax
    call    occ_xsave
    call    OCC_gov_frame
    add     esp, 24
    call    occ_xrest
                                              ; levers -> the existing switches ([OCC_gov_lv] = GL_OCC: reserved, always 0 -
                                              ; governor M0: g_occ_gl / occ_gl, the culler level, are gone)
    mov     eax, [OCC_gov_lv + 4]             ; governor GL_LTRI: 1 multi-rect off, 2 triangle clip off
    cmp     eax, 1
    setb    byte [g_lgt_mr]
    cmp     eax, 2
    setb    byte [g_lgt_live]
    mov     eax, [OCC_gov_lv + 8]             ; GL_RAD
    mov     [g_gov_lv], eax
                                              ; ([OCC_gov_lv + 12] = GL_SPEC: reserved, always 0 - )
    mov     eax, [g_dyn_force]                ; governor measurements: PC-forced height (0 = off)
    test    eax, eax
    jz      .nf
    cmp     dword [g_res_cur], DYN_MODE
    jne     .nr
    cmp     eax, [g_dyn_H]
    je      .nr
    call    dyn_set_level
    jmp     .nr
.nf:test    byte [OCC_gov_allow], 32          ; governor GL_RES: height = max - 36 n (dyn_set_level: no D3D reset)
    jz      .nr
    mov     eax, [OCC_gov_lv + 20]
    imul    eax, eax, 36
    neg     eax
    add     eax, [g_dyn_maxH]
    cmp     eax, [g_dyn_H]
    je      .nr
    call    dyn_set_level
.nr:
.x: mov     eax, [g_gov_lv]                   ; omni radius scale (1 - n/8)
    imul    eax, eax, 125
    neg     eax
    add     eax, 1000
    mov     [gov_tmp], eax
    fild    dword [gov_tmp]
    fmul    dword [k_gov_100]
    fstp    dword [g_gov_rs]
    popad
    ret
ALIGN 4
g_dyn_force:    dd 0                      ; governor PC-forced dynamic-resolution height (measurements)
gov_t:          dd 0
gov_cpu_tsc:    dd 0
%ifdef TELEM
%endif
gov_gw_prev:    dd 0
g_gw_gpu:       dd 0
g_gpu_fr_us:    dd 0
gov_wl:         dd 0
gov_ema:        dd 33333
gov_busy:       dd 0

gov_cap:        dd 33333
gov_tmp:        dd 0
gov_clip_budget: dd 0x7FFFFFFF
g_clip_frame:   dd 0                      ; clip TSC used this frame
g_wait_all:     dd 0
g_gov_lv:       dd 0
g_gov_rs:       dd 1.0
g_cpu_bound:    db 0
k_gov_100:      dd 0.001
; stats_tier : set_stats 0 OFF 1 FPS 2 LIGHT 3 FULL -> set_pstats
; (FULL), g_gmark (GPU markers: LIGHT = window begin + end only, FULL = all)
stats_tier:
    push    eax
    mov     al, [set_stats]
    cmp     al, 3
    jbe     .k
    mov     al, 3
    mov     [set_stats], al
.k: xor     ah, ah
    cmp     al, 3
    jne     .p
    inc     ah
.p: mov     [set_pstats], ah
    test    ah, ah                            ; (owner rule: the test recorder costs only while FULL is shown):
    jnz     .pk                               ; FULL went off -> give the 384 KB record pool back
    mov     dword [g_xs_cull], 0              ; (and drop the culler / upscale CPU sums: they only count while FULL)
    mov     dword [g_xs_upsc], 0
    cmp     dword [OCC_occ_rec], 0
    je      .pk
    call    stats_rec_free
.pk:mov     byte [g_gmark], 1                 ; governor GPU timestamps always on (the governor needs the
    mov     dword [g_gm_sel], GM_LITE         ; GPU frame span): window begin + Present only, all
    mov     ah, [g_gm_cheap_set]          ; governor cheap markers (governor FULL too - no pixel counts any more)
    mov     [g_gm_cheap], ah
    cmp     al, 3                             ; markers with FULL stats
    je      .all
    test    ah, ah                            ; governor cheap markers: every frame is a phase sample
    jnz     .all
    inc     byte [g_gm_samp]                  ; governor every 8th frame all markers = a PHASE SAMPLE for
    test    byte [g_gm_samp], 7               ; the governor (which render phase to cut)
    jnz     .x
.all:mov    dword [g_gm_sel], 0
.x: pop     eax
    ret
; stats_rec_free : stop the recorder, then ExFreePool the pool (kernel import slot 0x1D677C = ordinal 17;
; the allocation is occ_active .b2, which makes a new one when FULL comes back). Keeps every register.
%define KIMP_EXFREEPOOL 0x1D677C
stats_rec_free:
    pushad
    mov     dword [OCC_occ_rec_on], 0         ; (the C side tests rec_on, then rec: both cleared before the free)
    xor     eax, eax
    xchg    eax, [OCC_occ_rec]
    test    eax, eax
    jz      .x
    push    eax
    FR_KCALL call, KIMP_EXFREEPOOL, fr_pool_free                 ; stdcall (1)
.x: popad
    ret
g_gmark:      db 1
g_gm_samp:    db 0
g_gm_cheap_set: db 1                          ; governor cheap GET_REPORT markers (A/B BACK+RIGHT)
g_gm_cheap:   db 1                            ; effective (off with FULL stats)
g_gm_kick:    db 0                            ; governor KickOff after each cheap marker (A/B BACK+LEFT)
ALIGN 4
g_gm_t0:      dd 0
g_gm_cyc:     dd 0                            ; marker CPU TSC this frame
; governor the no-visual-change opts are always on; ADAPTIVE QUALITY (g_popts_on, menu only since )
; adds the ones that trade a little quality (light governor lever; flare results without the
; stall, decal stacking limit and small-shadow blur skip check g_popts_on directly)
popts_update:
    mov     al, POPT_ALWAYS
    cmp     byte [g_popts_on], 0
    je      .s
    or      al, POPT_ADAPT
.s: and     al, [g_popts_mask]
    mov     [g_popts_eff], al
    ret
; live A/B slots (2 since ): BACK+RIGHT, BACK+LEFT -> (on/off byte, overlay name). Point them at the
; feature under test in each build (0 = unused). The FPS line shows 'R:name ON/OFF L:name ON/OFF'.
ALIGN 4
%ifdef TELEM
ab_slots:     dd OCC_seam_ctr_rb, OCC_seam_ctr_lbl ; BACK+RIGHT  cycle the SEAM contrast mode (C resets the byte; the name is C's)
              dd OCC_seam_ctr_lb, s_ab_outl   ; BACK+LEFT   magenta outlines on SEAM objects ranked down by contrast
                                              ; PC sets OCC_telem_play_on / _rec_on by symbol
%else
%ifdef PLAYTEST
ab_slots:     dd OCC_ov_old, s_ab_page        ; BACK+RIGHT  S5c review switch: stats page OLD / NEW (src/pf_ov.c ov_old; delete with the old page, D-arch-114)
%else
ab_slots:     dd 0, 0                       ; BACK+RIGHT unused
%endif
              dd g_gov_en, s_ab_gov           ; BACK+LEFT   governor on / off (every lever at 0)
%endif
                                              ; (no BACK+L3 TELEM toggle, no slots 3 / 4: the PC starts / stops capture with
                                              ;  its commands, telem_on by symbol)
%ifdef TELEM
s_ab_outl:    db 'OUTLINE', 0                 ; (telem only: release asm unchanged)
%endif
s_ab_gov:     db 'GOV', 0
%ifdef PLAYTEST
%ifndef TELEM
s_ab_page:    db 'OLD PAGE', 0                ; (the S5c review switch's name; delete with the switch)
%endif
%endif
g_gov_en:     db 1                            ; governor enabled (A/B)
g_popts_on:   db 0                            ; ADAPTIVE QUALITY master (set from set_popts)
g_popts_last: db 0xFF                         ; set_popts last applied (0xFF: apply on the first frame)
g_occ_last:   db 1                            ; set_occ last applied
POPT_ALL    equ 0xFF                          ; every PERF OPT (CLR, LSC, SKY, AT, CONE, LTRI, GOV; 0x20 unused since )
POPT_ALWAYS equ 0x5F                          ; governor CLR LSC SKY AT CONE LTRI (no visual change; SHD 0x20 gone)
POPT_ADAPT  equ 0x80                          ; governor GOV (light lever; ADAPTIVE QUALITY only)
g_popts_mask: db POPT_ALL                      ; = POPT_ALL & ~perf_disable
g_popts_dis:  db 0                             ; ini perf_disable
g_popts_eff:  db 0
g_wb_flag:    db 0
ALIGN 4
g_clr_n:      dd 0                            ; main-target clears this frame
g_clr_skip:   dd 0                            ; ... of which colour skipped
g_clr_last_n: dd 0
g_clr_last_s: dd 0

; ---------------------------------------------------------------------------
%ifdef HANGG
ALIGN 4
gov_dev_fr: dd 0
%endif
