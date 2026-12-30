; GPU TIMING (PERF STATS overlay)
; The NV2A stamps every visibility-test report with its nanosecond timer when
; the report is written at the end of the pipeline (XDK: "use the timestamps
; of a test before and after the operations to measure GPU time").
; D3DDevice_EndVisibilityTest(slot) at 11 points of each frame = GPU time per
; phase; BeginVisibilityTest right after it (clear + count) = samples written
; per phase (Halo's lens-flare tests reset that counter inside LIT, so LIT
; under-counts). The CPU TSC is read at the same points: a phase whose GPU
; time ~ its CPU time is the GPU waiting for the CPU (PREP = light
; visibility, OBJ = object setup, both CPU work).
; Slots: GM_SLOT0 + set*GM_N + marker (REPORT SLOT REGISTRY below): 3 frame sets.
; A set is read 2 frames later (non-blocking); incomplete sets are skipped.
; Markers = CALLs in render_window 0x5D410 redirected through gm_* thunks:
;   0 sky 0x17FCC0 | 1 after sky 0xD80C0 | 2 objects 0x5B760 |
;   3 BSP first pass 0x54740 | 4 after it 0x60560 | 5 lightmaps 0x769D0 |
;   6 after BSP passes 0x10C300 | 7 sun glow 0x606B0 |
;   8/9 screen effect / scope convolution 0x6C460 entry/exit | 10 Present
; Phases (marker k -> k+1): SKY PREP OBJ BSP1 LIT BSPN FX GLOW SCOPE HUD. the overlay's UPSC (dynamic-resolution upscale,
; HY slots), IDLE (GPU idle in the limiter, LM slot) and CULL (CPU only) columns are not phases of this list: gpu_frame takes
; UPSC and IDLE out of the phases that contain them (normally HUD), and the culler's CPU out of CLR / BSP1 (XS_BEGIN / XS_END below + g_wait_run).
; ---------------------------------------------------------------------------
%define D3D_BEGIN_VIS     0x181C00            ; stdcall
%define D3D_END_VIS       0x181C30            ; stdcall(slot)
%define D3D_VIS_ENTRY     0x181080            ; stdcall(slot) -> 16-byte report entry (ts64, count, status), status = -1
%define D3D_GET_VIS       0x1810F0            ; stdcall(slot, *count, *ts64) -> 0 ok
; 26 markers in render_window order (fine phases k -> k+1). A marker
; whose call was skipped this frame (conditional pass) is back-filled with the
; next issued one: its interval goes to the previous phase, its own phase = 0.
GM_WB      equ 0                              ; rasterizer_window_begin 0x800E0 (main clear)
GM_SKY     equ 1                              ; render_sky 0x17FCC0
GM_PREP    equ 2                              ; 0xD80C0 (+0x92890)
GM_OBJ     equ 3                              ; render_objects 0x5B760
GM_BSP1    equ 4                              ; env first pass 0x54740
GM_FLR     equ 5                              ; lens-flare tests 0x60560 (overlay FLARE)
GM_LGT     equ 6                              ; dynamic lights 0x93C00
GM_DC1     equ 7                              ; decals 0x7C200 (groups 1,2)
GM_SHD     equ 8                              ; environment lightmap-shadow pass 0x758E0 (NOT the object shadows: those draw in OBJ)
GM_DC2     equ 9                              ; decals 0x7C200 (groups 3,4)
GM_SPL     equ 10                             ; 0x93DD0 (specular lights?)
GM_P1      equ 11                             ; 0x769D0 + 0x54010
GM_P2      equ 12                             ; 0x75780 + 0x54010
GM_P3      equ 13                             ; 0x54010 (cb 0x627F0)
GM_P4      equ 14                             ; 0x54010 (cb 0x627E0)
GM_TRS     equ 15                             ; 0x54010 (transparent cb 0x62980)
GM_P6      equ 16                             ; 0x74D10 + 0x54010 (cb 0x62270)
GM_FXP     equ 17                             ; 0x10C300 .. 0x17F350
GM_TR1     equ 18                             ; transparent_geometry_draw 0x5E270(1) + decals
GM_WAT     equ 19                             ; 0x54C10
GM_TR2     equ 20                             ; 0x5E270(0)
GM_FOG     equ 21                             ; fog planes 0x73FD0 x2
GM_POST    equ 22                             ; sun glow 0x606B0 .. interface
GM_SCOPEA  equ 23
GM_SCOPEB  equ 24
GM_PRESENT equ 25
GM_N       equ 26                             ; markers per frame
GM_PH      equ 25                             ; fine phases per frame
; ---------------------------------------------------------------------------
; REPORT SLOT REGISTRY . The only list of NV2A report slots
; (D3D_VIS_ENTRY 0x181080: slot -> 16-byte entry, page slot>>8 of 16, 0x000..0xFFF,
; no bounds check). Add any new block here first.
;   0x000..0x3FF  Halo lens flares (slot = flare index, cap cmp ecx,0x400 @0x5FE97) - NEVER use
;   0x400..0x44D  GPU phase markers  GM_SLOT0 + set*GM_N + marker (3 sets x 26)   this file
;   0x44E..0x450  LM limiter point     LM_SLOT0 + set       49_gpu_markers.asm
;   0x454..0x456  WB0 first-window start (multi-window / mirror prewin GPU span)  src/gpu_markers.c
;   0x458..0x45A  FL0 pre-D3D_PRESENT stamp (real FLIP wait = pp_ts - fl0_ts)     src/gpu_markers.c
;   0x45B..0x4FF  free
;   0x500..0x5FF  free               (formerly A4 sky probe SKY_SLOT0, retired by #473)
;   0x600..0x62F  GSPAN G12 spans     GSPAN_G12_SLOT0 + set*16 + id*2 + end (3 sets x 8 ids x begin/end)  src/gpu_span.c
;   0x630..0x63F  free
;   0x640..0x66F  GSPAN AA1 spans     GSPAN_AA1_SLOT0 + set*16 + id*2 + end (3 sets x 8 ids x begin/end)  src/gpu_span.c
;                 (ids 0..4 SEAM src/seam.c: id 4 the whole pass, metered while a stats overlay is on, ; 5 / 6 burst.c; 7 reserved (was the SEAM contrast downsample), )
;   0x670..0x675  T0D2 end-of-frame fence probes (telem, , src/dev/t0d.c): 0x670 + set*2 + k, set = frame mod 3,
;                 k 0 = gm_post, 1 = right after Present
;   0x676..0x67F  free
;   0x680..0x68F  CV0 culler v2 V0 fences (telem, , src/dev/cv0.c): 0x680 + set*4 + k, 4 record sets, k 0 = gm_post of
;                 frame N, 1 = right before Present, 2 = right after Present, 3 = E (CALL render_windows @0xBCCC9) of frame N+1
;   0x690..0x693  HYB culler hybrid fences (all flavours, src/occ_hyb.c): 0x690 + k head pass, 0x692 + k slot body (k = buffer)
;   0x694..0x6FF  free
;   0x700..0x702  OVL overlay GPU time   OVL_SLOT0 + set      30_res_modes.asm / 49_gpu_markers.asm
;   0x710..0x715  HY upscale pair        HY_SLOT0 + set*2 + k 49_gpu_markers.asm
;   0x720..0x722  PP post-Present        PP_SLOT0 + set       49_gpu_markers.asm
;   0x732..0x734  T0d fence probes (telem, src/dev/t0d.c): 0x732 candidate (a), 0x733 candidate (b), 0x734 clock bound
;   0x800..0xBFF  reserved queries (1024)
;   0xC00..0xFE7  SEAM alignment probe (telem, , src/seam.c; from ): 0xC00 + 5 * edge + count (200 edges x 5)
;   0xFE8..0xFEE  SEAM depth sweep (telem, ): 0xFE8 + k (7 counts); one-shot, no set rotation
;   0xFEF         SEAM fence (every flavour, , src/seam.c se_rep): a report behind SEAM's draws before a set is freed / the
;                 LUT rewritten (plan §2.4 rule 1)
;   0xFF0..0xFF3  SEAM clip ring fences (every flavour, , src/seam.c se_carm): one per ring slice
;   0xFF4..0xFF5  reserved (#1093 Phase 2: was the SEAM frame-contrast service sc_post / sc_hpost; do not renumber)
;   0xFF6..0xFFF  free (a slot >= 0x1000 overwrites dev+0x4CC: never)
; emu_perf "report slots " checks the marker / sky blocks stay out of 0x000..0x3FF;
; emu_gpu "span meter" checks the GSPAN blocks (inside their blocks, never 0x000..0x3FF, clear of the others).
; ---------------------------------------------------------------------------
GM_SLOT0   equ 0x400                          ; slots 0x400..0x44D (registry above)
GSPAN_G12_SLOT0 equ 0x600                     ; span meter (gpu_span.c GSPAN_G12_SLOT0; emu_gpu compares)
GSPAN_AA1_SLOT0 equ 0x640                     ; span meter (gpu_span.c GSPAN_AA1_SLOT0)
; XS_BEGIN / XS_END : CPU time of one stretch of OUR work inside a phase (the culler's occ_fhook in CLR, occ_cull in
; BSP1, the upscale in HUD): the net time (TSC minus the waits inside it) goes to the accumulator AND to g_wait_run, which the
; phase CPU subtracts, so the work shows in its own column (CULL / UPSC) and not in the phase it ran in. FULL stats only
; (set_pstats): while hidden each site is one C call that returns on the compare (twice a window, not a hot loop).
; The bracket logic is C now (src/gpu_timing.c xs_begin_c / xs_end_c, #55): integer-only, the TSC
; read through pf.h. The macros are the register-preserving stubs: eax / ecx / edx and EFLAGS kept
; (the asm bracket kept eax / edx, and EFLAGS in TELEM builds; keeping them always is strictly
; safer), g_wait_run (49_gpu_markers.asm) passed by pointer. The accumulators are C-owned; the
; equ aliases keep the asm names 49_gpu_markers.asm reads and writes.
g_xs_cull  equ OCC_xs_cull                    ; TSC: culler work this stats period (taken by gpu_frame)
g_xs_upsc  equ OCC_xs_upsc                    ; TSC: dynamic-resolution upscale CPU (hy_gmark)
%macro XS_BEGIN 0
    pushfd
    cld
    push    eax
    push    ecx
    push    edx
    push    g_wait_run
    call    OCC_xs_begin_c
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
    popfd
%endmacro
%macro XS_END 1                               ; %1 = g_xs_cull (the only bracketed accumulator; kept for the call sites)
    pushfd
    cld
    push    eax
    push    ecx
    push    edx
    push    g_wait_run
    call    OCC_xs_end_c
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
    popfd
%endmacro
%ifdef TELEM
; (T0d, src/dev/t0d.c): a C point, only while the PC poke OCC_t0d_on != 0; every register and flag kept.
; Args (cdecl): g_slow_pm, g_gcal, g_tl_burn (this frame's slow-down burn so far: native = wall - burn).
%macro T0D_PT 1
    pushfd
    cmp     dword [OCC_t0d_on], 0
    je      %%n
    pushad
    call    occ_xsave
    push    dword [g_tl_burn]
    push    dword [g_gcal]
    push    dword [g_slow_pm]
    call    %1
    add     esp, 12
    call    occ_xrest
    popad
%%n:
%ifdef TELEM
    popfd
%endif
%endmacro
; (culler v2 V0, src/dev/cv0.c): the same kind of C point, only while the PC poke OCC_cv0_on != 0; every register and flag kept.
%macro CV0_PT 1
    pushfd
    cmp     dword [OCC_cv0_on], 0
    je      %%n
    pushad
    call    occ_xsave
    push    dword [g_tl_burn]
    push    dword [g_gcal]
    push    dword [g_slow_pm]
    call    %1
    add     esp, 12
    call    occ_xrest
    popad
%%n:
    popfd
%endmacro
%macro CV0_CALL1 2                            ; C call(%2) while OCC_cv0_on != 0; every register and flag kept
    pushfd
    cmp     dword [OCC_cv0_on], 0
    je      %%n
    pushad
    call    occ_xsave                         ; (gp registers untouched: %2 may be one)
    push    %2
    call    %1
    add     esp, 4
    call    occ_xrest
    popad
%%n:
    popfd
%endmacro
t0d_pr:                                       ; called right after D3D_PRESENT in present_hook (31_present_pacing.asm)
    CV0_PT  OCC_cv0_pt_p1                     ; the fence right after Present first (then T0d's)
    T0D_PT  OCC_t0d_pt_pr
    ret
cv0_p0:                                       ; called right before D3D_PRESENT in present_hook: the pre-flip fence
    CV0_PT  OCC_cv0_pt_p0
    ret
%endif
%ifdef OCC_HYB
%macro HYB_CALL0 1                            ; C call while OCC_hyb_on != 0; every register and flag kept
    pushfd
    cmp     dword [OCC_hyb_on], 0
    je      %%n
    pushad
    call    occ_xsave
    call    %1
    call    occ_xrest
    popad
%%n:
    popfd
%endmacro
%macro HYB_SLOT_ARM 1                         ; #1171 Slice 2: arm zero-cost 1-dword NOP-JUMP slot sid (%1)
    pushfd
    cmp     dword [OCC_hyb_on], 0
    je      %%n
    pushad
    call    occ_xsave
    push    dword %1
    call    OCC_hyb_slot_arm_id
    add     esp, 4
    call    occ_xrest
    popad
%%n:
    popfd
%endmacro
%macro HYB_E 0                                ; hyb_e(count, gcal) at CALL render_windows (count = its 2nd stdcall argument)
    pushfd
    cmp     dword [OCC_hyb_on], 0
    je      %%n
    pushad
    call    occ_xsave
    push    dword [g_gcal]
    push    dword [esp + 4 + 32 + 4 + 8]      ; (gcal, pushad, pushfd, return address, arg 1)
    call    OCC_hyb_e
    add     esp, 8
    call    occ_xrest
    popad
%%n:
    popfd
%endmacro
; CALL 0x5DBC0 @0xBCCC9 (render_frame_windows -> render_windows, stdcall 6 args): point E (all flavours) + T0d/CV0 (TELEM)
t0d_rw:
    HYB_E                                     ; the hybrid depth pass (slot fill / head of N+1), first
%ifdef TELEM
    T0D_PT  OCC_t0d_pt_b
    CV0_PT  OCC_cv0_pt_e
%endif
    jmp     0x05DBC0
hyb_p0:                                       ; right before D3D_PRESENT (after cv0_p0): D-STALL bind (not before a mode switch)
    pushfd
    cmp     dword [OCC_hyb_on], 0
    je      .n
    pushad
    call    occ_xsave
    push    dword [g_res_pending]
    call    OCC_hyb_present
    add     esp, 4
    call    occ_xrest
    popad
.n: popfd
    ret
%endif
; thunk: CALL site in render_window -> marker, then the original target
%macro GM_THUNK 3                             ; name, marker, original target
%1:
    push    dword %3
    push    dword %2
    jmp     gm_common
%endmacro
gm_wb:
%ifdef TELEM
    T0D_PT  OCC_t0d_pt_wb                     ;
    pushfd                                    ; EFLAGS kept (emu_t0d T0D_PT invariant: add esp / cld below would clear them)
    pushad                                    ; MEM v0 clock (gpu_arena.c mm_window): window seq + kind from Halo's
    cld                                       ; window params pointer = [esp + 4] at gm_wb entry (word +0: 1 mirror window, 0 screen)
    push    dword [esp + 40]
    call    OCC_mm_window
    add     esp, 4
    popad
    popfd
%endif
    call    hy_rtt_begin                      ; 3D into the hybrid temp (before window begin sets the target)
    pushfd                                    ; C (src/gpu_timing.c gm_wb_c): g_wb_flag = 1, and while the arena is in
    cld                                       ; force re-arm the water ripple flag (RT 2..5 share RT 6's memory);
    push    eax                               ; every register and EFLAGS kept for the stock window begin
    push    ecx
    push    edx
    push    dword [esp + 20]                  ; arg1: const u16 *win_p (entry [esp+4]; word +0: 1 mirror, 0 screen)
    push    g_wb_flag                         ; arg0: u8 *wb_flag
    call    OCC_gm_wb_c
    add     esp, 8
    call    OCC_late_sky_on_wb                ; #1192: clear per-window late-sky pending/mode state
    pop     edx
    pop     ecx
    pop     eax
    popfd
    ; #1171: run CPU occlusion culler (occ_fhook) BEFORE GM_WB / 0x0800E0 so NV2A never starves
    ; between window_begin's Z-clear and render_sky (overlaps with prior frame/window in flight).
%ifdef TELEM
    cmp     dword [OCC_occ_prewb_off], 0
    jne     .wb_nocull
%endif
    cmp     dword [0x2E3198], 0               ; Bink video playing: render_window skips gm_sky
    jne     .wb_nocull
    pushfd
    pushad
    cld
    mov     esi, [esp + 40]                   ; entry [esp + 4] = window params (0x96 dwords)
    test    esi, esi
    jz      .wb_cdone
    cmp     word [esi + 2], -1                ; non-3D window: let 0x0800E0 handle reset
    je      .wb_cdone
%ifdef OCC_HYB
    call    occ_xsave
    call    OCC_hyb_defer_prewb               ; if GPU cull pass still in flight, defer occ_fhook to gm_sky
    call    occ_xrest
    test    eax, eax
    jnz     .wb_cdone
%endif
    mov     edi, 0x2FC6C0                     ; mirror 0x0800E0's copy so fc_window / occ_frame see this window
    mov     ecx, 0x96
    rep     movsd
    call    0x07AA10                          ; reset dynamic VB/IB counters early for 0x0542F0 inside occ_fhook
    mov     byte [g_dynbuf_early], 1          ; 0x08012C dynbuf_reset_hook skips duplicate reset
    mov     byte [g_occ_prewb], 1
    XS_BEGIN
    call    occ_fhook                         ; CPU occluder pass + early BSP1 cull (pure CPU; kicks prior GPU work)
    XS_END  g_xs_cull
.wb_cdone:
    popad
    popfd
.wb_nocull:
    push    dword 0x0800E0
    push    dword GM_WB
    jmp     gm_common
gm_sky:
    mov     byte [g_wb_flag], 0
    ; #1004 Slice 4: right after 0x0800E0 bound owned (Color_refl, Z_refl) & uploaded Lengyel oblique g_vsm,
    ; run Option C zero-stencil depth-push portal mask + Bayer viewport + mip/model LOD push-down.
    cmp     byte [OCC_refl_in_pass], 0
    je      .sky_norefl
    pushfd
    pushad
    cld
    call    OCC_refl_on_mirror_wb_done
    popad
    popfd
.sky_norefl:
%ifdef TELEM
    T0D_PT  OCC_t0d_pt_a                      ; candidate (a), right after window begin
%endif
    cmp     byte [g_occ_prewb], 0             ; fallback if pre-GM_WB was skipped (or dev A/B occ_prewb_off=1)
    jne     .sky_culled
    XS_BEGIN
    call    occ_fhook                         ; CPU occluder pass before the sky
    XS_END  g_xs_cull                         ; (CULL column, not CLR)
.sky_culled:
    mov     byte [g_occ_prewb], 0
    cmp     byte [OCC_g_seam_on], 0           ; SEAM needs g_vsm_win (uploaded by 0x0800E0 -> vsm_hook)
    je      .sky_noseam
    pushfd
    pushad
    call    occ_xsave
    call    OCC_seam_frame_begin
    call    occ_xrest
    popad
    popfd
.sky_noseam:
%ifdef DETCTR                                 ; (#796: the colour-clear probe is a --det-ctr build's)
    pushfd                                   ; the fh point must inherit the complete hook context
    pushad
    call    occ_xsave
    call    OCC_b42_clear                     ; full colour-only probe, never tiled/skipped
    call    occ_xrest
    popad
    popfd
%endif
%ifdef TELEM
    T0D_PT  OCC_t0d_pt_fh                     ; the culler's CPU raster ends here
%endif
%ifdef OCC_HYB
    mov     byte [OCC_gp_gate], 1             ; enable automatic draw-paced preemption for this 3D window (incl. mirror/split-screen)
%endif
    push    dword gm_sky_wrap                 ; #1192: runs 0x17FCC0 for lights/anim, defers 0xA26B0 when gated ON
    push    dword GM_SKY
    jmp     gm_common
gm_sky_wrap:
    call    OCC_late_sky_begin_early
    cmp     byte [OCC_g_late_sky_pend], 0
    jne     .defer_clr
    call    clr_fix                           ; #1324 (#1287): clear BEFORE early sky (g_late_sky==0 / mirror / fallback)
    call    0x17FCC0
    jmp     OCC_late_sky_end_early
.defer_clr:
    call    0x17FCC0
    call    OCC_late_sky_end_early
    jmp     clr_fix                           ; #1287 B2: skip clear if skybox deferred, else occ_clear_tiles
gm_prep:
    push    dword 0x0D80C0
    push    dword GM_PREP
    jmp     gm_common
gm_obj:
%ifdef TELEM
    T0D_PT  OCC_t0d_pt_obj                    ; collection point (render_objects entry)
%endif
    push    dword 0x05B760
    push    dword GM_OBJ
    jmp     gm_common
gm_bsp1:
    push    dword 0x054740
    push    dword GM_BSP1
    jmp     gm_common
gm_bsp1e:
    XS_BEGIN
    call    occ_cull                          ; hidden env triangles -> degenerate
    XS_END  g_xs_cull                         ; (CULL column, not BSP1)
    push    dword flr_late_sky_wrap
    push    dword GM_FLR
    jmp     gm_common

; #1192: draw deferred late skybox after opaque OBJ+BSP1, strictly before flares/gm_trs/transparents.
flr_late_sky_wrap:
    call    OCC_late_sky_draw
    jmp     flr_issue_wrap

; ---- #1213: zero-stall batched lens flare visibility (src/flare.c) ----

; Replaces CALL 0x060460 @0x080225 (rasterizer_frame_begin): cdecl void(void).
; OCC_flr_update is target("no-sse,no-mmx"), so no occ_xsave/occ_xrest is needed.
; When flr_async_on == 0, tail-jumps to stock 0x060460 (preserving ld_flare @0x0604DB).
flr_update_hook:
    cmp     dword [OCC_flr_async_on], 0
    jne     .async
    jmp     0x060460
.async:
    jmp     OCC_flr_update

; Wraps 0x060560 inside GM_FLR (gm_bsp1e): cdecl void(void).
; OCC_flr_batch_begin / OCC_flr_batch_end are target("no-sse,no-mmx").
flr_issue_wrap:
    cmp     dword [OCC_flr_async_on], 0
    jne     .async
    jmp     0x060560
.async:
    call    OCC_flr_batch_begin
    call    0x060560
    call    OCC_flr_batch_end
    ret

; Replaces CALL 0x062240 @0x060683 inside 0x060560.
; Custom ABI: EAX = idx, EDX = const float *pos, [esp+4] = float radius (stdcall: ret 4).
; Returns EAX = s32 expected_area; preserves EBX/ESI/EDI/EBP and XMM via occ_xsave/occ_xrest.
flr_test_hook:
    cmp     dword [OCC_flr_async_on], 0
    jne     .async
    jmp     0x062240
.async:
    push    ecx                               ; [esp+4]=retaddr, [esp+8]=radius
    push    edx                               ; [esp+8]=retaddr, [esp+12]=radius
    call    occ_xsave                         ; GP registers untouched; saves xmm0..7
    push    dword [esp + 12]                  ; arg2: float radius
    push    edx                               ; arg1: const float *pos
    push    eax                               ; arg0: u32 idx
    call    OCC_flr_test_c                    ; cdecl -> EAX = expected_area
    add     esp, 12
    call    occ_xrest                         ; GP registers untouched (preserves EAX)
    pop     edx
    pop     ecx
    ret     4                                 ; pop caller's 4-byte float radius
GM_THUNK gm_lgt,   GM_LGT,   0x093C00
GM_THUNK gm_dc1,   GM_DC1,   0x07C200
gm_shd:
    push    dword 0x0758E0
    push    dword GM_SHD
    jmp     gm_common
GM_THUNK gm_dc2,   GM_DC2,   0x07C200
GM_THUNK gm_spl,   GM_SPL,   0x093DD0
gm_lmap:
    push    dword 0x0769D0
    push    dword GM_P1
    jmp     gm_common
GM_THUNK gm_p2,    GM_P2,    0x075780
GM_THUNK gm_p3,    GM_P3,    0x054010
GM_THUNK gm_p4,    GM_P4,    0x054010
GM_THUNK gm_trs,   GM_TRS,   0x054010
GM_THUNK gm_p6,    GM_P6,    0x074D10
GM_THUNK gm_bspe,  GM_FXP,   0x10C300
GM_THUNK gm_tr1,   GM_TR1,   OCC_gm_trs_a
GM_THUNK gm_wat,   GM_WAT,   0x054C10
GM_THUNK gm_tr2,   GM_TR2,   OCC_gm_trs_b
GM_THUNK gm_fog,   GM_FOG,   0x073FD0
gm_post:
%ifdef OCC_HYB
    mov     byte [OCC_gp_gate], 0             ; pause draw-paced preemption before post-AA / HUD
%endif
%ifdef TELEM
    DETONLY cmp dword [OCC_gpass_on], 0       ; (6): empty pass (PC poke, default off; a --det-ctr build's, #796)
    DETONLY je .ne
    DETONLY pushad
    DETONLY call occ_xsave
    DETONLY call OCC_gpass_run
    DETONLY call occ_xrest
    DETONLY popad
    DETONLY .ne:
    T0D_PT  OCC_t0d_pt_gp                     ; end-of-frame fence probe (bit 32), after the 3D / the gpass
    cmp     dword [OCC_burst_hook], 0         ; frame burst capturing: through .after (burst_post after
    jne     .after                            ; the post-AA passes, before interface_draw)
%endif
    cmp     byte [OCC_g_seam_on], 0           ; SEAM (src/seam.c, the AA menu entry, ; res_compute sets it). Off: this
    jne     .after                            ; compare + a not-taken branch is all it costs
    push    dword 0x0606B0
    push    dword GM_POST
    jmp     gm_common
.after:                                       ; the post-sun-glow hook (r3 §2.3): marker GM_POST as gm_common,
    pushfd                                    ; sun glow 0x606B0 called here (same registers as through gm_common), then
    pushad                                    ; the passes, before render_window goes on to interface_draw 0xD6B00
    mov     eax, GM_POST                      ; (screen effects / scope, HUD, the dynamic-resolution upscale)
    call    gpu_mark                          ; (EAX = sun glow's return value kept)
    popad
    popfd
    call    0x0606B0
    pushad
    call    occ_xsave
    cmp     byte [OCC_g_seam_on], 0           ; SEAM lines (src/seam.c), before burst_post (.after is also reached for
    je      .nsm                              ; burst_hook with SEAM off)
    call    OCC_gm_seam_vis_c                 ; vis (src/gpu_timing.c): the stats overlay shows SEAM's ms
    push    eax                               ; (st_lv DETAILED / DEV, or set_pstats; FPS-only level: no SEAM field)
    push    dword [g_gcal]
    push    dword [g_res_H]
    push    dword [g_res_W]
    call    OCC_fa_s_seam                     ; seam_post(W, H, gcal, vis) via its attribution stub (fa.c SEAM)
    add     esp, 16
.nsm:
%ifdef TELEM
    cmp     dword [OCC_burst_hook], 0         ; frame burst: copy the post-AA, pre-HUD crop (src/dev/burst.c).
                                              ; KEEP IT THE LAST PASS HERE: it must see SEAM's output.
                                              ; Read-only on Halo's targets: no depth bound, Z / stencil off.
    je      .nbu
    push    dword [g_gcal]
    push    dword [g_res_H]
    push    dword [g_res_W]
    call    OCC_burst_post
    add     esp, 12
.nbu:
%endif
    call    occ_xrest
    popad
    ret
gm_common:
    pushfd
    pushad
    mov     eax, [esp + 36]
    call    gpu_mark
    popad
    popfd
    add     esp, 4
    ret                                       ; -> target, which returns to render_window
; entry JMP @0x6C460 (screen effect / scope convolution, stdcall 1 arg):
; markers 23/24 around it so the old POST phase splits into GLOW / SCOPE / HUD
scope_wrap:
    push    eax
    mov     eax, GM_SCOPEA
    call    gpu_mark
    pop     eax
    push    dword [esp + 4]
    call    .body                             ; stdcall: pops its argument (ret 4)
    push    eax
    mov     eax, GM_SCOPEB
    call    gpu_mark
    pop     eax
    ret     4
.body:
    mov     eax, [esp + 4]                    ; displaced: mov eax,[esp+4]; sub esp,0x70
    sub     esp, 0x70
    jmp     0x06C467
; (SEAM stage 0; the fix), every flavour: the mod mirror of the view constants hw 0..7. The device is
; PUREDEVICE (CreateDevice 0x40 -> 0x50), so D3D keeps no constant shadow (0x1904C0 stays zero). The only writer
; of hw 0..7 is rasterizer_set_view_constants 0x7E2F0 (static scan, review ): its one call
; SetVertexShaderConstant(-96, rows, 8) at 0x7E40B comes here (PATCH_D32). The C body (src/gpu_timing.c vsm_hook_c, #55) copies the 32 dwords
; D3D is about to push
; (the same source buffer: bit-identical by construction) into g_vsm, records 0x7E2F0's (z0, z1), the window words 0x2FC6C0
; (mirror pass, window index) and a sequence number (g_vsm_inf), keeps window 0's (-1, -1) upload outside the mirror pass in
; g_vsm_win too; the stub then tail-jumps to 0x183F90 with the stack as the call left it. No float, nothing pushed for D3D.
; ESI / EDI are callee-saved in C and ECX is kept by the stub; EAX / EDX / flags are dead (0x183F90 reads only its stack
; arguments; 0x7E2F0 pops EDI / ESI / EBX next). A handful of calls per frame (window begins, depth-hack set / reset pairs).
; Entry stack: [esp] 0x7E410, +4 -96, +8 rows, +0xC 8; 0x7E2F0's own arguments z0 / z1 at +0xA0 / +0xA4.
vsm_hook:
    push    ecx                               ; ESI / EDI are callee-saved in C, ECX kept here, EAX / EDX / flags dead
    push    dword [esp + 0xA8]                ; z1 (entry [esp + 0xA4], one push down)
    push    dword [esp + 0xA8]                ; z0 (entry [esp + 0xA0], two pushes down)
    push    dword [esp + 0x14]                ; rows (entry [esp + 8], three pushes down)
    call    OCC_vsm_hook_c                    ; src/gpu_timing.c: the copy + stamp (integer only, no xsave)
    add     esp, 12
    pop     ecx
    jmp     0x183F90

; every flavour: the node-row upload stamp. Halo's node conversion 0x7E530 (ESI = ctx {node array, u16 n @+4}; the only
; static writer of its row buffer 0x278258..0x278A97, 44 nodes x 48 B) ends with SetVertexShaderConstant(-36 = hw 60, 0x278258, 3n)
; at 0x7E5C9 (PATCH_D32 0x7E5CA), followed by RET. The C body (src/gpu_timing.c nup_hook_c, #55) only stamps
; {sequence, ctx, node array, n} into g_nup (seam_model.c:
; sem_record copies Halo's converted rows instead of converting the matrices itself when the stamp is its draw's); the stub
; tail-jumps to 0x183F90 with the stack as the call left it. CPU only: no D3D state, no copy, no float. EAX / ECX / EDX are
; kept by the stub; flags are dead (0x183F90 reads only its stack arguments, 0x7E530 returns next).
nup_hook:
    push    eax                               ; EAX / ECX / EDX kept (the asm body kept them too), flags dead
    push    ecx
    push    edx
    push    esi                               ; ctx
    call    OCC_nup_hook_c                    ; src/gpu_timing.c: the stamp (integer only, no xsave)
    add     esp, 4
    pop     edx
    pop     ecx
    pop     eax
    jmp     0x183F90

; #1004: planar mirror oblique near-plane hook (jumped from 0x05CCAB in render_camera_build_frustum
; ONLY when z_near == 0.0f; non-mirror frames jump over 0x05CCAB via 0x05CC9A jp 0x05CCB9 with 0 cost).
; OCC_mirror_oblique_build is target("no-sse,no-mmx") so XMM0..7 are untouched (zero xsave overhead);
; finishes 0x05C5E0's exact epilogue (pop edi/ebp/ebx; add esp, 0x54; ret 4).
mirror_oblique_hook:
    mov     eax, esp
    push    eax                               ; arg2: const float *esp_frame
    push    edi                               ; arg1: const u8 *cam_edi
    push    esi                               ; arg0: u8 *frustum_esi
    call    OCC_mirror_oblique_build
    add     esp, 12
    pop     edi
    pop     ebp
    pop     ebx
    add     esp, 0x54
    ret     4

; #1004 Slice 4: Owned Planar Reflection live pipeline hooks (gated on OCC_refl_own=0|1;
; when refl_own == 0, every hook is a single compare + tail-jump with zero overhead & bit-exact stock).
; All C targets are target("general-regs-only") or target("no-sse,no-mmx"): zero XMM touch.
refl_mir_win_hook:                            ; CALL 0x05D410 @0x05DB75 (6 stack args, ret 24, DL=0)
    cmp     byte [OCC_refl_own], 0
    je      0x05D410
    pushfd
    pushad
    cld
    push    dword [esp + 48]                  ; render_frustum (entry [esp+12] + 36 pushad/fd)
    call    OCC_refl_mir_begin_c
    add     esp, 4
    popad
    popfd
    push    dword [esp + 24]                  ; is_mirror
    push    dword [esp + 24]                  ; rasterizer_frustum
    push    dword [esp + 24]                  ; rasterizer_camera
    push    dword [esp + 24]                  ; render_frustum
    push    dword [esp + 24]                  ; render_camera
    push    dword [esp + 24]                  ; player (-1)
    call    0x05D410                          ; pops our 24 B; DL preserved
    pushfd
    pushad
    cld
    call    OCC_refl_mir_end_c
    popad
    popfd
    ret     24

refl_bsp_tex_hook:                            ; CALL 0x07E790 @0x0763B0 (push stage, ret 4)
    cmp     byte [OCC_refl_active], 0
    je      0x07E790
    pushfd
    pushad
    cld
    push    dword 0                           ; is_glass = 0
    push    dword [esp + 44]                  ; stage (entry [esp+4] + 36 + 4)
    call    OCC_refl_comp_bind_tex_c
    add     esp, 8
    popad
    popfd
    ret     4

refl_glass_tex_hook:                          ; CALL 0x07E790 @0x0686D0 (BX==2 glass mirror, push stage, ret 4)
    cmp     byte [OCC_refl_active], 0
    je      0x07E790
    pushfd
    pushad
    cld
    push    dword 1                           ; is_glass = 1
    push    dword [esp + 44]                  ; stage
    call    OCC_refl_comp_bind_tex_c
    add     esp, 8
    popad
    popfd
    ret     4

refl_bsp_vsc_hook:                            ; CALL 0x183F90 @0x07656D (reg, data, count; stdcall ret 12)
    cmp     byte [OCC_refl_active], 0
    je      0x183F90
    pushfd
    pushad
    cld
    push    dword 0                           ; is_glass = 0
    push    dword [esp + 52]                  ; count
    push    dword [esp + 52]                  ; data
    push    dword [esp + 52]                  ; reg
    call    OCC_refl_comp_vsc_c
    add     esp, 16
    popad
    popfd
    ret     12

refl_glass_vsc_hook:                          ; CALL 0x183F90 @0x0688B2 (reg, data, count; stdcall ret 12)
    cmp     byte [OCC_refl_glass_bound], 0
    je      0x183F90
    pushfd
    pushad
    cld
    push    dword 1                           ; is_glass = 1
    push    dword [esp + 52]                  ; count
    push    dword [esp + 52]                  ; data
    push    dword [esp + 52]                  ; reg
    call    OCC_refl_comp_vsc_c
    add     esp, 16
    popad
    popfd
    ret     12

; ---------------------------------------------------------------------------
