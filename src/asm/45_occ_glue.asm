; CPU OCCLUSION BUFFER (measurement; FULL stats + BACK+R3): src/occ.c.
; BSP1 opaque draws (CALL 0x7A2F0 @0x78654) are rasterized into a 256x144 depth
; buffer; the later env passes (other 0x7A2F0 sites) and the object spheres are
; tested against it. Nothing is culled yet.
; ---------------------------------------------------------------------------
OCC_ZB_BYTES equ 256 * 144 * 2
OCC_LOG_N    equ 32768                        ; undo log entries (12 B)
OCC_CBUF_BYTES equ (32768 * 3 + 8) * 2          ; compact lists (occ.c CMAX)
OCC_PCACHE_BYTES equ 2048 * 40                  ; part cache (occ.c PC_BITS, struct pinfo)
OCC_SCTRI_BYTES equ 16384 * 6 + 12288 * 12 + 6144 * 24   ; Indexed scenery cache (occ.c SC_POOL)
OCC_REC_BYTES equ 16384 * 24                    ; debug test records (occ.c OREC_N)
occ_active:                                   ; -> ZF=0 when culling may run this window
    push    eax
    xor     eax, eax
    cmp     byte [0x2D2B80], 0                ; BSP1 enabled this window
    je      .x
    jmp     .p
.pre:
    push    eax
    xor     eax, eax
.p:
    cmp     byte [g_occ_on], 0                ; OCCLUSION CULLING (the player's; governor M0: the governor never turns it off -
    je      .x                                ; the old level-4 'governor shed the culler' test is gone)
    cmp     byte [CAM_MIRROR], 0
    jne     .x
    inc     eax
.x: test    eax, eax
    pop     eax
    ret
; CALL 0x542F0 @0x5D4F1 (BSP1 surface collection, between render_objects and BSP1):
; skipped when occ_fhook already ran it for this window
bsp_collect:
    HOOK_ENTER bsp_collect
    cmp     byte [g_occ_early], 0
    HOOK_TAILCC e, 0x0542F0, bsp_collect
    mov     byte [g_occ_early], 0
    HOOK_EXIT bsp_collect
    ret
g_occ_early: db 0
; governor M0  meter cross-check, TELEM only and only with OCC_t0d_on bit 64 (src/dev/t0d.c T_M block): the wall-clock
; span of occ_fhook (minus Halo's own 0x542F0 collection), occ_cull and occ_pub's restore, to check the per-frame culler
; meter gov_meter[0] (= occ_st.cyc_r + cyc_t) against. Release / playtest: nothing.
%macro M0_SPAN_BEGIN 0
%ifdef TELEM
    test    byte [OCC_t0d_on], 64
    jz      %%n
    call    occ_xsave
    call    OCC_t0d_msp_begin
    call    occ_xrest
%%n:
%endif
%endmacro
%macro M0_SPAN_END 1                          ; 0 occ_fhook, 1 occ_cull, 2 occ_pub restore
%ifdef TELEM
    test    byte [OCC_t0d_on], 64
    jz      %%n
    call    occ_xsave
    push    %1
    call    OCC_t0d_msp_end
    add     esp, 4
    call    occ_xrest
%%n:
%endif
%endmacro
; window start (render_objects): undo the last window's degenerate triangles, then fill this window's depth buffer and
; run the level-triangle cull. governor M0 (design r1 §3, ): the shared core plus a depth source -
;   occ_collect    shared core: undo, Halo's BSP1 surface collection (0x542F0, moved here in ), pools, the camera
;                  and the buffer clear (occ_frame)
;   occ_depth      the window's depth source -> occ_zb + hi-Z: the CPU raster (occ_src_cpu) or, from M1, the GPU
;                  micro-frame (occ_src_gpu); the governor's gov_occ_path picks (M0: always CPU, nothing writes it)
;   occ_finish     shared tests that run now: the level-triangle cull of BSP1 (cull_early)
; Everything downstream of occ_zb (object / part / decal / light / shadow / particle tests, sky rects, occ_cull) is one
; code path for both sources.
occ_fhook:
    HOOK_ENTER occ_fhook
    pushad
    cmp     byte [OCC_g_seam_on], 0           ; SEAM's window snapshot (#305): every window, with or without a BSP (occ_collect leaves
    je      .ns                               ; at once for a BSP-less shot, 0x2D2B80 = 0, and occ_frame never ran): not the culler's span
    call    occ_xsave
    call    OCC_seam_frame_begin
    call    occ_xrest
.ns:M0_SPAN_BEGIN
    call    occ_collect
    jz      .x                                ; no usable camera / buffer this window
    call    occ_depth
    call    occ_finish
.x: M0_SPAN_END 0
    popad
    HOOK_EXIT occ_fhook
    ret
occ_collect:                                  ; -> ZF = 0 when this window has a depth buffer to fill (occ_valid)
    call    occ_xsave
    call    OCC_occ_restore_win               ; the window context (fctx.c) + the undo
    call    occ_xrest
    mov     dword [OCC_occ_valid], 0
    call    occ_active.pre                    ; (BSP1 flag not known yet)
    jz      .x                                ; (governor M0: the 'visible recently' skips are always on, occ_tests.c occ_vt_on)
    mov     byte [g_occ_early], 1             ; collect this window's BSP1 surfaces
%ifdef TELEM
    cmp     dword [OCC_t0d_on], 0             ; : TSC of Halo's own collection (slack (a) variant)
    je      .t0
    push    eax
    push    edx
    rdtsc
    mov     [OCC_t0d_col_t0], eax
    mov     eax, [g_tl_burn]                  ; region points inside Halo's collection burn: t0d wants it native
    mov     [OCC_t0d_col_b0], eax
    pop     edx
    pop     eax
.t0:
%endif
    call    0x0542F0                          ; Collect before render_objects; stock collects afterward, leaving
%ifdef TELEM
    pushfd
    cmp     dword [OCC_t0d_on], 0
    je      .t1
    push    eax
    push    edx
    rdtsc
    sub     eax, [OCC_t0d_col_t0]
    add     [OCC_t0d_msc], eax                ; (the M0 meter spans leave Halo's collection out too; wall, like them)
    sub     eax, [g_tl_burn]                  ; native = wall - the burns inside
    add     eax, [OCC_t0d_col_b0]
    add     [OCC_t0d_col_cyc], eax
    pop     edx
    pop     eax
.t1:popfd
%endif
    cmp     byte [0x2D2B80], 0                ; last frame's list with a potentially reused dynamic IB
    je      .x
    cmp     dword [OCC_occ_zb], 0
    jne     .a
    push    OCC_ZB_BYTES
    FR_KCALL call, 0x1D66A0, fr_pool_alloc                        ; ExAllocatePool (kernel import slot)
    mov     [OCC_occ_zb], eax
    test    eax, eax
    jz      .x
.a: cmp     dword [OCC_occ_log], 0
    jne     .b
    push    OCC_LOG_N * 12
    FR_KCALL call, 0x1D66A0, fr_pool_alloc
    mov     [OCC_occ_log], eax
    test    eax, eax
    jz      .x
    mov     dword [OCC_occ_log_cap], OCC_LOG_N
    cmp     dword [OCC_occ_cbuf], 0           ; compact index lists
    jne     .b
    push    OCC_CBUF_BYTES
    FR_KCALL call, 0x1D66A0, fr_pool_alloc
    mov     [OCC_occ_cbuf], eax               ; (0 = no compaction, culling still works)
.b: cmp     dword [OCC_occ_sctri], 0          ; scenery occluder triangles
    jne     .b1
    push    OCC_SCTRI_BYTES
    FR_KCALL call, 0x1D66A0, fr_pool_alloc
    mov     [OCC_occ_sctri], eax
.b1:cmp     dword [OCC_occ_rbc], 0            ; env range bounds cache (2048 x 60 B) + visible bytes
    jne     .b0
    push    2048 * 60 + 262144 + 4096 * 8     ; (governor aux 256 KB) (occ.c RB_POOL: boxes + /79 temporal bytes + chunk boxes + visible table)
    FR_KCALL call, 0x1D66A0, fr_pool_alloc
    mov     [OCC_occ_rbc], eax
.b4:                                          ; no first-person pools (fpc 170 KB + fpt 110 KB: FP occluder
                                              ; dropped in , never used) - title heap back for the game
.b0:cmp     dword [OCC_occ_pcache], 0         ; part bounds cache (zeroed)
    jne     .b2
    push    OCC_PCACHE_BYTES
    FR_KCALL call, 0x1D66A0, fr_pool_alloc
    test    eax, eax
    jz      .b2
    mov     edi, eax
    mov     ecx, OCC_PCACHE_BYTES / 4
    push    eax
    xor     eax, eax
    rep     stosd
    pop     eax
    mov     [OCC_occ_pcache], eax
.b2:mov     al, [set_pstats]                  ; test recorder (FULL stats only)
    movzx   eax, al
    mov     [OCC_occ_rec_on], eax
    test    eax, eax
    jz      .b3
    cmp     dword [OCC_occ_rec], 0
    jne     .b3
    push    OCC_REC_BYTES
    FR_KCALL call, 0x1D66A0, fr_pool_alloc
    mov     [OCC_occ_rec], eax
.b3:
%ifdef TELEM
    cmp     dword [OCC_gocc_stage], 0         ; governor GPU occluder study: our pass + fence + readback
    je      .g9
%ifdef FLIGHTREC
    inc     dword [OCC_m64_dev]               ; the study's buffers are dev memory (mem64 accounting)
%endif
    cmp     dword [OCC_gocc_va], 0
    jne     .g8
    push    0x404
    push    0x4000
    push    0x07FFAFFF
    push    0
    push    0x24000                           ; 2 x 72 KB (colour R5G6B5, depth LIN_D16)
    call    fb_pool_alloc
    mov     [OCC_gocc_va], eax
    test    eax, eax
    jz      .g7d
.g8:cmp     dword [OCC_gocc_cva], 0
    jne     .g6
    push    4                                 ; PAGE_READWRITE: CACHED (stage 2 targets, ping-pong: the CPU reads them)
    push    0x4000
    push    0x07FFAFFF
    push    0
    push    0x48000                           ; 2 x 147 KB A8R8G8B8
    FR_KCALL call, ptr_MmAllocateContiguous, fr_contig_alloc
    mov     [OCC_gocc_cva], eax
.g6:cmp     dword [OCC_gocc_copy], 0
    jne     .g7
    push    0x24000                           ; (stage 2: 147 KB A8R8G8B8 staging)
    FR_KCALL call, 0x1D66A0, fr_pool_alloc                        ; ExAllocatePool (cached)
    mov     [OCC_gocc_copy], eax
.g7:
%ifdef FLIGHTREC
    dec     dword [OCC_m64_dev]
%endif
    call    occ_xsave
    call    OCC_gocc_frame_pass
    call    OCC_gocc_frame_read
    call    OCC_gocc_frame_read2
    call    occ_xrest
    jmp     .g9
.g7d:
%ifdef FLIGHTREC
    dec     dword [OCC_m64_dev]
%endif
.g9:
%endif
    mov     ecx, D3D_DEV                      ; hand the GPU what is queued
    call    D3D_KICKOFF                       ; before ms of CPU work (no idle bubble)
    call    occ_xsave
    call    OCC_occ_frame                     ; shared core: camera from Halo's render camera, buffer clear
    call    occ_xrest
.x: cmp     dword [OCC_occ_valid], 0          ; (ZF = 1: nothing to fill)
    ret
occ_depth:                                    ; governor M0: the depth source (OCC_gov_occ_path, src/gov.c; append-only values)
    cmp     dword [OCC_gov_occ_path], 1       ; OCC_PATH_GPU
    jne     occ_src_cpu                       ; CPU (M0: always - nothing selects the GPU path yet)
%ifdef OCC_HYB
    call    occ_xsave                         ; the deadline - the GPU depth into occ_zb if its fence passed (never a
    call    OCC_hyb_collect                   ; wait); then the walk always (SEAM's ranges, the env cull's input), the BSP raster
    call    occ_xrest                         ; only if the depth was not ready (occ_draw mode 0 tests hyb_used), scenery + hi-Z
    call    occ_src_cpu
    call    occ_xsave
    call    OCC_hyb_verify                    ; VERIFY mode (hyb_on 1): GPU vs CPU per texel
    call    occ_xrest
    ret
%endif
    call    occ_src_gpu
    jz      occ_src_cpu                       ; GPU depth not ready: the CPU raster now, same window (r1 §4.5)
    ret
occ_src_gpu:                                  ; GPU depth source (micro-frame collect + readback): no producer before M1
    xor     eax, eax                          ; ZF = 1: not ready
    ret
occ_src_cpu:                                  ; CPU depth source: this window's BSP1 surfaces via 0x54010 (our callbacks
%ifdef TELEM
    CV0_CALL1 OCC_cv0_walk, dword 1                 ; the range walk's own time (src/dev/cv0.c CV_WALK)
%endif
    mov     ecx, 0x38BE14                     ; rasterize, nothing is drawn), as 0x54740: surfaces, count, list
    mov     eax, [0x38BE10]
    push    0
    push    occ_nop
    push    occ_cb
    push    occ_nop
    push    dword [0x2D2B84]
    call    0x054010
%ifdef TELEM
    CV0_CALL1 OCC_cv0_walk, dword 0
%endif
    call    occ_xsave                         ; + the scenery drawn last frame, then the hi-Z
    call    OCC_occ_scen_raster
    call    occ_xrest
    ret
occ_finish:                                   ; env triangles culled NOW (BSP1 included), unless last
    cmp     dword [g_occ_mm_l], 0             ; frame's BSP1 drew other ranges (governor M0: never shed by the governor -
    jne     .x                                ; always enabled by the culler)
    call    occ_xsave
    call    OCC_occ_cull_early
    call    occ_xrest
.x: ret


ALIGN 4
occ_nop:
    ret
occ_cb:                                       ; stdcall (list id, first, count, desc), ECX shader
    pushad                                    ; [esp+36] id, +40 first, +44 count, +48 desc
    mov     ebx, [ecx + 0x28]                 ; shader flags: bit 0 = alpha tested
    and     ebx, 1
    mov     ebp, [esp + 44]
    test    ebp, ebp
    jle     .x
    mov     ecx, [esp + 36]
    cmp     ecx, -1
    je      .x
    imul    ecx, ecx, 12
    mov     ecx, [0x27CBA8 + ecx]
    add     ecx, [esp + 40]
    imul    ecx, ecx, 6
    mov     edx, [0x27FBB0]
    test    edx, edx
    jz      .x
    add     ecx, [edx + 4]
    mov     edx, [esp + 48]
    call    occ_vbdesc                        ; EDX desc -> EDX vb, ESI stride, [OCC_occ_vcount]
    jz      .x
    call    occ_xsave
    push    ebx
    push    esi
    push    edx
    push    ebp
    push    ecx
    call    OCC_occ_bsp_range
    add     esp, 20
    call    occ_xrest
.x: popad
    ret     0x10
occ_vbdesc:                                   ; EDX = vertex buffer desc -> ZF=1 on failure
    test    edx, edx
    jz      .f
    movsx   eax, word [edx]
    cmp     eax, 11
    ja      .f
    movsx   esi, word [0x1E0AB4 + eax*2]
    cmp     esi, 12
    jb      .f
    mov     eax, [edx + 4]                    ; vertex count
    cmp     eax, 0x10000
    jbe     .c
    xor     eax, eax
.c: mov     [OCC_occ_vcount], eax
    mov     edx, [edx + 0x10]
    test    edx, edx
    jz      .f
    mov     edx, [edx + 4]
    test    edx, edx
    jz      .f
    or      edx, 0x80000000
    ret                                       ; (ZF = 0 from the OR)
.f: xor     eax, eax                          ; ZF = 1
    ret
occ_cull:                                     ; after BSP1 (gm_bsp1e)
    pushad
    M0_SPAN_BEGIN
    cmp     dword [OCC_occ_valid], 0          ; (governor M0: never shed by the governor - always enabled by the culler)
    je      .x
    mov     ecx, D3D_DEV                      ; BSP1's draws to the GPU first
    call    D3D_KICKOFF                       ; (it idled during the cull: BSP1 +0.5 ms)
    call    occ_xsave
    call    OCC_occ_cull_ranges
    call    occ_xrest
.x: M0_SPAN_END 1
    popad
    ret
occ_pub:                                      ; per frame (present tick)
    pushad
    mov     eax, [g_vis_late]
    mov     [g_vis_late_l], eax
    mov     dword [g_vis_late], 0
    M0_SPAN_BEGIN
    call    occ_xsave
    call    OCC_occ_restore                   ; Halo's index lists back as they were
%ifdef TELEM
    call    occ_xrest                         ; (the span's end calls C with its own xmm save)
    M0_SPAN_END 2
    call    occ_xsave
%endif
    call    OCC_occ_publish
    call    occ_xrest
    mov     dword [OCC_occ_valid], 0
    cmp     byte [set_pstats], 0              ; the overlay's culler CPU is the average over its second
    je      .noc                              ; (FULL only: nothing is summed while the stats are hidden)
    mov     eax, [OCC_ovf_cyc_r]
    add     eax, [OCC_ovf_cyc_t]
    add     [g_oc_sum], eax
    mov     eax, [OCC_ovf_c_bsp]
    add     [g_oc_sum + 4], eax
    mov     eax, [OCC_ovf_c_scn]
    add     [g_oc_sum + 8], eax
    mov     eax, [OCC_ovf_c_env]
    add     [g_oc_sum + 12], eax
    inc     dword [g_oc_n]
.noc:    xor     eax, eax
    xchg    eax, [OCC_occ_mism]
    mov     [g_occ_mm_l], eax
    mov     byte [g_occ_early], 0
    popad
    ret
; P2a: switch_bsp success tail, every flavour. Preserve the displaced store and all caller state.
seam_bsp_stub:
    HOOK_ENTER seam_bsp_stub
    mov     [0x2E36BF], al
    FR_LOAD 2
    pushfd
    cmp     byte [OCC_g_seam_menu], 0         ; (the menu's SEAM, so a set is prepared at lever step 4 too)
    je      .x
    pushad
    sub     esp, 108
    fnsave  [esp]
    cld
    call    occ_xsave
    call    OCC_seam_bsp_loaded
    call    occ_xrest
    frstor  [esp]
    add     esp, 108
    popad
.x: popfd
    HOOK_EXIT seam_bsp_stub
    ret
occ_xsave:
    movups  [occ_xmm], xmm0
    movups  [occ_xmm + 16], xmm1
    movups  [occ_xmm + 32], xmm2
    movups  [occ_xmm + 48], xmm3
    movups  [occ_xmm + 64], xmm4
    movups  [occ_xmm + 80], xmm5
    movups  [occ_xmm + 96], xmm6
    movups  [occ_xmm + 112], xmm7
    ret
occ_xrest:
    movups  xmm0, [occ_xmm]
    movups  xmm1, [occ_xmm + 16]
    movups  xmm2, [occ_xmm + 32]
    movups  xmm3, [occ_xmm + 48]
    movups  xmm4, [occ_xmm + 64]
    movups  xmm5, [occ_xmm + 80]
    movups  xmm6, [occ_xmm + 96]
    movups  xmm7, [occ_xmm + 112]
    ret
o2_bsp1:
    HOOK_ENTER o2_bsp1
    cmp     dword [OCC_occ_valid], 0          ; did the early pass see this range?
    HOOK_TAILCC e, 0x07A2F0, o2_bsp1
    pushad
    mov     ebp, eax
    mov     ecx, [esp + 36]
    cmp     ecx, -1
    je      .x
    imul    ecx, ecx, 12
    mov     ecx, [0x27CBA8 + ecx]
    add     ecx, [esp + 40]
    imul    ecx, ecx, 6
    mov     edx, [0x27FBB0]
    test    edx, edx
    jz      .x
    add     ecx, [edx + 4]
    call    occ_xsave
    push    ebp
    push    ecx
    call    OCC_occ_bsp1_check
    add     esp, 8
    call    occ_xrest
.x: popad
    HOOK_EXIT o2_bsp1
    jmp     o2_sub                            ; BSP1 culled too

; o2_sub : CALL 0x7A2F0 (two-stream env draw, stdcall (id, first, vb0, vb1),
; EAX = triangles, index = IB + (slot[id].base + first) * 6). A draw of exactly an early-
; culled range is redirected to its compact copy: slot base temporarily = (copy - IB) / 6 -
; first (occ_cull_early aligned the copies), EAX = visible count; nothing visible = skipped.
o2_sub:
    HOOK_ENTER o2_sub
    cmp     dword [OCC_occ_early], 0
    HOOK_TAILCC e, 0x07A2F0, o2_sub
    cmp     dword [OCC_occ_valid], 0
    HOOK_TAILCC e, 0x07A2F0, o2_sub
    pushad
    mov     ebp, eax
    mov     ebx, [esp + 36]                   ; id
    cmp     ebx, -1
    je      .o
    imul    ebx, ebx, 12
    add     ebx, 0x27CBA8                     ; slot entry
    mov     ecx, [ebx]
    add     ecx, [esp + 40]
    imul    ecx, ecx, 6
    mov     edx, [0x27FBB0]
    test    edx, edx
    jz      .o
    add     ecx, [edx + 4]
    call    occ_xsave
    push    ebp
    push    ecx
    call    OCC_occ_sub
    add     esp, 8
    call    occ_xrest
    cmp     eax, -1
    je      .o
    test    eax, eax
    jz      .sk
    mov     [o2s_cnt], eax
    mov     [o2s_slot], ebx
    mov     edx, [ebx]
    mov     [o2s_save], edx
    mov     eax, [OCC_occ_sub_ptr]
    mov     edx, [0x27FBB0]
    sub     eax, [edx + 4]                    ; (copy - IB) mod 2^32, a multiple of 6
    xor     edx, edx
    mov     ecx, 6
    div     ecx
    sub     eax, [esp + 40]
    mov     [ebx], eax
    popad
    push    dword [esp + 16]                  ; the 4 args
    push    dword [esp + 16]
    push    dword [esp + 16]
    push    dword [esp + 16]
    mov     eax, [o2s_cnt]
    call    0x07A2F0
    push    eax
    push    edx
    mov     eax, [o2s_slot]
    mov     edx, [o2s_save]
    mov     [eax], edx                        ; slot base back
    pop     edx
    pop     eax
    HOOK_EXIT o2_sub
    ret     0x10
.sk:popad                                     ; every triangle hidden: no draw
    HOOK_EXIT o2_sub
    ret     0x10
.o: popad
    HOOK_EXIT o2_sub
    jmp     0x07A2F0

; o3_sub : CALL 0x7A3D0 (single-stream env draw: light / shadow receivers, stdcall
; (id, first, vb), EAX = triangles) -> the early-culled compact copy, exactly as o2_sub.
o3_sub:
    cmp     dword [OCC_occ_early], 0
    je      0x07A3D0
    cmp     dword [OCC_occ_valid], 0
    je      0x07A3D0
    pushad
    mov     ebp, eax
    mov     ebx, [esp + 36]                   ; id
    cmp     ebx, -1
    je      .o
    imul    ebx, ebx, 12
    add     ebx, 0x27CBA8                     ; slot entry
    mov     ecx, [ebx]
    add     ecx, [esp + 40]
    imul    ecx, ecx, 6
    mov     edx, [0x27FBB0]
    test    edx, edx
    jz      .o
    add     ecx, [edx + 4]
    call    occ_xsave
    push    ebp
    push    ecx
    call    OCC_occ_sub3
    add     esp, 8
    call    occ_xrest
    cmp     eax, -1
    je      .o
    test    eax, eax
    jz      .sk
    mov     [o2s_cnt], eax
    mov     [o2s_slot], ebx
    mov     edx, [ebx]
    mov     [o2s_save], edx
    mov     eax, [OCC_occ_sub_ptr]
    mov     edx, [0x27FBB0]
    sub     eax, [edx + 4]
    xor     edx, edx
    mov     ecx, 6
    div     ecx
    sub     eax, [esp + 40]
    mov     [ebx], eax
    popad
    push    dword [esp + 12]                  ; the 3 args
    push    dword [esp + 12]
    push    dword [esp + 12]
    mov     eax, [o2s_cnt]
    call    0x07A3D0
    push    eax
    push    edx
    mov     eax, [o2s_slot]
    mov     edx, [o2s_save]
    mov     [eax], edx                        ; slot base back
    pop     edx
    pop     eax
    ret     0xC
.sk:popad
    ret     0xC
.o: popad
    jmp     0x07A3D0

; shd_pre : CALL 0x6A910 @0x5A98E = shadow caster setup (render target,
; states; then 0x5B4A0 draws the caster and 0x5AE60 the receivers). stdcall (object,
; &colour, radius, &entry->r), ESI-0x40 = arg4 - 0x40 = the shadow entry, axes + centre
; already set by 0x5A860. Volume hidden -> return 0 (0x5B4A0 then skips caster, blur and
; receivers; 0x6A910 changed nothing yet).
; task 215: declared chain culler (this gate) -> shadows (shb_t_setup, src/stock/thunks_shadows.asm) -> 0x6A910. shb_t_setup goes
; straight on to 0x6A910 unless an S3 batch walk runs; in its CAST / RECV walks (shb_walk >= 2) the gate is NOT run again: the
; batch consumes the verdict of its PROBE walk (which ran this gate), so a culled shadow takes no atlas slot and is never drawn.
shd_pre:
    HOOK_ENTER shd_pre
    cmp     byte [OCC_shb_walk], 2
    HOOK_TAILCC ae, shb_t_setup, shd_pre
    cmp     dword [OCC_occ_valid], 0
    jne     .go
    cmp     dword [OCC_gov_shd_lv], 0         ; governor shadow LOD (governor lever 6 with gov_shd_en): runs with the culler off too
    HOOK_TAILCC e, shb_t_setup, shd_pre
.go:pushad
    call    occ_xsave
    push    dword [esp + 44]                  ; radius
    mov     eax, [esp + 52]                   ; &entry->r
    sub     eax, 0x40
    push    eax
    call    OCC_occ_shadow_gate               ; governor 2 = shadow LOD, 1 = hidden, 0 = draw
    add     esp, 8
    call    occ_xrest
    mov     [shd_pre_r], eax
    popad
    cmp     dword [shd_pre_r], 0
    HOOK_TAILCC e, shb_t_setup, shd_pre
    cmp     dword [shd_pre_r], 1
    jne     .lod
    inc     dword [OCC_occ_st + 84]           ; (shdocc)
.lod:xor    eax, eax
    HOOK_EXIT shd_pre
    ret     0x10
; OBJECTS FRONT TO BACK. CALL 0x52D50 @0x5A824 = 0x5A7B0's second collection
; (the first group's count is already in [0x2D1FD8]); CALL 0x5A7B0 @0x5B775 (render_objects
; builds its list) -> then occ_obj_sort sorts each group by view depth. PERF OPTS on and
; BACK+R3 mode 1 or 2 (mode 0 = all occlusion work off, for A/B).
obj_grp:
    HOOK_ENTER obj_grp
    push    eax
    movsx   eax, word [0x2D1FD8]
    mov     [g_obj_n1], eax
    pop     eax
    HOOK_EXIT obj_grp
    jmp     0x052D50
obj_sortw:
    HOOK_ENTER obj_sortw
    mov     dword [g_obj_n1], 0x7FFFFFFF      ; (no second collection seen: one group)
    call    0x05A7B0
    cmp     byte [g_occ_on], 0                ; (front-to-back for culling, no PERF OPTS needed)
    je      .x
    pushad
    call    occ_xsave
    push    dword [g_obj_n1]
    call    OCC_occ_obj_sort
    add     esp, 4
    call    occ_xrest
    popad
.x:
    HOOK_EXIT obj_sortw
    ret
; fx_wrap : CALL 0x66510 @0x5E32E (one sorted transparent entry; fastcall
; ECX = entry, DL = 0, no stack args). Measures how many entries have their reference point
; hidden (occ_fx); BACK+L3 toggles g_fx_exp = skip those (EXPERIMENT, not conservative).
fx_wrap:
    HOOK_ENTER fx_wrap
    cmp     dword [OCC_occ_valid], 0
    HOOK_TAILCC e, 0x066510, fx_wrap
    pushad
    call    occ_xsave
    push    ecx
    call    OCC_occ_fx
    add     esp, 4
    call    occ_xrest
    mov     [fx_res], eax
    popad
    cmp     dword [fx_res], 0
    HOOK_TAILCC e, 0x066510, fx_wrap
    cmp     dword [fx_res], 2                 ; 2 = exact sphere hidden
    jne     .pt
    cmp     byte [g_fx_exp], 0                ; mode 0 = off
    HOOK_TAILCC e, 0x066510, fx_wrap
    HOOK_EXIT fx_wrap
    ret
.pt:cmp     byte [g_fx_exp], 2                ; 1 = point only: skipped in mode 2 (experiment)
    HOOK_TAILCC ne, 0x066510, fx_wrap
    HOOK_EXIT fx_wrap
    ret
; fx_sub : CALL 0x6EFC0 @0xA2509 (queue a model's transparent part; stdcall 8,
; EAX input kept, returns the new entry or 0): remember the part's world sphere for that entry.
; SEAM on -> seam_rec_tr records the part (transparent silhouettes; ctx, part, shader, in_obj | fp_src << 8).
fx_sub:
    HOOK_ENTER fx_sub
    push    edx
    mov     edx, [esp + 16]                   ; arg 3 = part + 0x44
    mov     [fxs_part], edx
    pop     edx
%rep 8
    push    dword [esp + 32]
%endrep
    call    0x06EFC0
    cmp     byte [OCC_g_seam_on], 0           ; SEAM records the transparent part (silhouettes only, shader types 5..10)
    je      .o
    pushad
    call    occ_xsave
    movzx   ecx, word [g_in_obj]              ; g_in_obj | g_fp_src << 8 (adjacent bytes)
    push    ecx
    push    dword [esp + 40]                  ; arg 1: shader
    push    dword [fxs_part]                  ; part + 0x44
    push    dword [g_mdl_ctx]
    call    OCC_seam_rec_tr
    add     esp, 16
    call    occ_xrest
    popad
.o: cmp     byte [g_in_obj], 0
    je      .x
    cmp     dword [OCC_occ_valid], 0
    je      .x
    pushad
    call    occ_xsave
    push    eax
    push    dword [fxs_part]
    push    dword [g_mdl_ctx]
    call    OCC_occ_fx_submit
    add     esp, 12
    call    occ_xrest
    popad
.x:
    HOOK_EXIT fx_sub
    ret 0x20


; dec_wrap : CALL DrawVertices 0x184230 @0x7C1BE (stdcall 3: type, first, count;
; ESI = decal datum): hidden or stacked decals are not drawn. BACK+R3 mode >= 1 (occlusion on).
; ptl_s0 : CALL 0x59550 (append one particle sprite to a batch; thiscall, AX/CX inputs,
; callee pops its args; arg1 = batch). site 0 (particles_render 0x5A35B): world sphere
; tested BEFORE the call; hidden -> not called at all (ret 36 = the 9 args it pops). Args at entry: +0xC world position ptr, +0x18 size;
; the caller's radius local is at [entry esp + 4 + 36 + 0x30].
ptl_s0:
    HOOK_ENTER ptl_s0
    cmp     dword [OCC_occ_valid], 0
    HOOK_TAILCC e, 0x059550, ptl_s0
    cmp     byte [g_occ_on], 0
    HOOK_TAILCC e, 0x059550, ptl_s0
    pushad
    call    occ_xsave
    push    dword [esp + 32 + 0x58]           ; radius (caller local)
    push    dword [esp + 32 + 0x18 + 4]       ; size
    push    dword [esp + 32 + 0x0C + 8]       ; world position ptr
    call    OCC_occ_ptl_pre
    add     esp, 12
    call    occ_xrest
    mov     [ptl_pre_r], eax
    popad
    cmp     dword [ptl_pre_r], 0
    HOOK_TAILCC e, 0x059550, ptl_s0
.k: HOOK_EXIT ptl_s0
    ret     36
ALIGN 4
ptl_pre_r:   dd 0


; flags 1 = occlusion test (BACK+R3 on), 2 = stacking limit (PERF OPTS on, no buffer needed)
dec_wrap:
    HOOK_ENTER dec_wrap
    push    eax
    xor     eax, eax
    cmp     byte [g_occ_on], 0
    je      .n1
    or      al, 1
.n1:cmp     byte [g_popts_on], 0              ; governor stacking limit = ADAPTIVE QUALITY
    je      .n2
    or      al, 2
.n2:test    eax, eax
    pop     eax
    HOOK_TAILCC e, 0x184230, dec_wrap
    pushad
    xor     ebx, ebx
    cmp     byte [g_occ_on], 0
    je      .m1
    or      bl, 1
.m1:cmp     byte [g_popts_on], 0
    je      .m2
    or      bl, 2
.m2:call    occ_xsave
    push    ebx                               ; flags
    push    dword [esp + 48]                  ; count
    push    dword [esp + 48]                  ; first (esp moved by 8)
    push    esi
    call    OCC_occ_decal
    add     esp, 16
    call    occ_xrest
    mov     [dec_res], eax
    popad
    cmp     dword [dec_res], 0
    HOOK_TAILCC e, 0x184230, dec_wrap
    HOOK_EXIT dec_wrap
    ret     12
ALIGN 4
dec_res:     dd 0
fxs_part:    dd 0
fx_res:      dd 0
g_fx_exp:    db 1                             ; 0 off, 1 exact (default), 2 + point experiment
ALIGN 4
g_obj_n1:    dd 0
ALIGN 4
o2s_cnt:     dd 0
o2s_slot:    dd 0
o2s_save:    dd 0
shd_pre_r:   dd 0
obj_wrap:
    HOOK_ENTER obj_wrap
    call    ip_mark                           ; governor render list entry -> interpolation 'seen' table
    cmp     dword [OCC_occ_valid], 0
    HOOK_TAILCC e, obj_draw, obj_wrap
    pushad
    call    occ_xsave
    mov     eax, [D3D_DEV_PTR]                ; viewport X Y W H (as sphere_scissor)
    add     eax, 0xB00
    push    obj_rc
    push    eax
    push    ebp
    call    OCC_occ_obj_rect                  ; 0 draw, 1 hidden, 2 partial
    add     esp, 12
    call    occ_xrest
    mov     [obj_res], eax                    ; (all registers kept for 0x5B190)
    popad
    cmp     dword [obj_res], 0
    HOOK_TAILCC e, obj_draw, obj_wrap
    cmp     dword [obj_res], 1
    jne     .pt
    HOOK_EXIT obj_wrap
    ret     4                                 ; hidden: not drawn
.pt:cmp     byte [g_occ_on], 2                ; BACK+R3 mode 1: whole-object culling only
    HOOK_TAILCC b, obj_draw, obj_wrap
    cmp     byte [g_lsc_active], 0            ; (never over another scissor)
    HOOK_TAILCC ne, obj_draw, obj_wrap
    pushad
    mov     eax, 1
    mov     edx, obj_rc
    call    scis_n
    popad
    call    scen_begin                        ;
    push    dword [esp + 4]
    mov     byte [g_in_obj], 1                ; per-part culling on
    call    0x05B190                          ; stdcall 1
    mov     byte [g_in_obj], 0
    call    scen_end
    pushad
    xor     eax, eax                          ; back to the viewport
    call    scis_n
    popad
    HOOK_EXIT obj_wrap
    ret     4
; ip_mark (governor ): seen[hash(datum)] = { datum, render frame } (interp.c snapshots only objects drawn in the last
; renders, plus their attachments). All registers kept (flags are free at this call boundary).
ip_mark:
    push    eax
    push    edx
    mov     edx, [OCC_ip_seen]
    test    edx, edx
    jz      .x
    mov     eax, ebp
    imul    eax, eax, 0x9E3779B1
    shr     eax, 32 - 11
    mov     [edx + eax * 8], ebp
    push    dword [OCC_ip_frame]
    pop     dword [edx + eax * 8 + 4]
.x: pop     edx
    pop     eax
    ret
; obj_draw : the stock object draw with g_in_obj set, so per-part culling
; (part_wrap) only ever acts on render_objects' own draws (never shadow casters, sky, first
; person, or any other render_model user). Jumped to with [esp] = ret, [esp+4] = the arg.
obj_draw:
    call    scen_begin                        ; scenery occluder capture
    push    dword [esp + 4]
    mov     byte [g_in_obj], 1
    call    0x05B190
    mov     byte [g_in_obj], 0
    call    scen_end
    ret     4
scen_begin:                                   ; EBP = datum; all registers kept
    cmp     byte [g_occ_on], 0
    je      .x
    pushad
    call    occ_xsave
    push    ebp
    call    OCC_occ_scen_begin
    add     esp, 4
    call    occ_xrest
    popad
.x: ret
scen_end:
    cmp     byte [g_occ_on], 0
    je      .x
    pushad
    call    occ_xsave
    call    OCC_occ_scen_end
    call    occ_xrest
    popad
.x: ret

; mdl_ctx : CALL 0xA2380 @0xA2963 (render_model -> parts): remember its ctx
; (arg 3: node matrices, node count, object sphere) for part_wrap.
mdl_ctx:
    HOOK_ENTER mdl_ctx
    push    eax
    mov     eax, [esp + 16]
    mov     [g_mdl_ctx], eax
    pop     eax
    HOOK_EXIT mdl_ctx
    jmp     0x0A2380

; fp_wpn / fp_arm (docs/modules/geaa.md): Halo's two first-person model calls CALL 0xA26B0 (render_model: EAX
; model datum, ECX the node matrices, 11 stack arguments, ret 0x2C) @0xD8DFA (weapon) / @0xD8E6C (arms). SEAM off: the original call
; (one compare). On: g_fp_src = 1 / 2 while render_model runs (part_wrap's FP branch records its parts), the 11 arguments forwarded,
; EAX / ECX and the return value untouched.
fp_wpn:
    HOOK_ENTER fp_wpn
    cmp     byte [OCC_g_seam_on], 0
    HOOK_TAILCC e, 0x0A26B0, fp_wpn
    mov     byte [g_fp_src], 1
    jmp     fp_fwd
fp_arm:
    HOOK_ENTER fp_wpn
    cmp     byte [OCC_g_seam_on], 0
    HOOK_TAILCC e, 0x0A26B0, fp_wpn
    mov     byte [g_fp_src], 2
fp_fwd:
%rep 11
    push    dword [esp + 44]                  ; arg 11 .. arg 1 (each push moves esp by 4)
%endrep
    call    0x0A26B0                          ; (ret 0x2C pops the copies)
    mov     byte [g_fp_src], 0
    HOOK_EXIT fp_wpn
    ret     0x2C

; part_wrap : CALL 0x70110 @0xA25EF (one opaque model part; stdcall 7, arg 3 =
; part + 0x44). Hidden world sphere of the part -> not drawn (ret 0x1C). BACK+R3 mode 2.
part_wrap:
    HOOK_ENTER part_wrap
    cmp     byte [g_in_obj], 0
    jne     .obj
    cmp     byte [g_fp_src], 0                ; inside Halo's first-person model call (fp_wpn / fp_arm, SEAM on only):
    HOOK_TAILCC e, 0x070110, part_wrap        ; record the part for SEAM (no culling, no scenery capture), then draw it
    pushad
    call    occ_xsave
    movzx   eax, byte [g_fp_src]
    push    eax                               ; src: 1 weapon, 2 arms
    push    dword [esp + 40]                  ; arg 1: shader
    mov     eax, [esp + 52]                   ; arg 3: part + 0x44
    sub     eax, 0x44
    push    eax
    push    dword [g_mdl_ctx]                 ; (mdl_ctx runs for the FP render_model too, E4)
    call    OCC_seam_rec_fp
    add     esp, 16
    call    occ_xrest
    popad
    HOOK_EXIT part_wrap
    jmp     0x070110
.obj:
    cmp     dword [OCC_occ_valid], 0
    jne     .eligible
    cmp     byte [OCC_g_seam_on], 0       ; option (ii): capture with the culler off too
    HOOK_TAILCC e, 0x070110, part_wrap
.eligible:
    cmp     byte [g_occ_on], 2
    jb      .capture
    pushad
    call    occ_xsave
    mov     eax, [esp + 44]
    sub     eax, 0x44
    push    eax
    push    dword [g_mdl_ctx]
    call    OCC_occ_part
    add     esp, 8
    call    occ_xrest
    mov     [part_res], eax
    popad
    cmp     dword [part_res], 0
    jne     .hidden
.capture:                                    ; record only draws that survived the per-part cull
    pushad
    cmp     byte [OCC_g_seam_on], 0
    je      .vis_done
    xor     eax, eax                         ; recording precedes gm_post: use this frame's overlay setting
    cmp     byte [set_pstats], 0
    setne   al
    cmp     byte [set_stats], 2
    jb      .vis_set
    mov     al, 1
.vis_set:
    mov     [OCC_se_vis], eax
.vis_done:
    call    occ_xsave
    push    dword [esp + 36]
    mov     eax, [esp + 48]
    sub     eax, 0x44
    push    eax
    push    dword [g_mdl_ctx]
    call    OCC_occ_scen_part
    add     esp, 12
    call    occ_xrest
    popad
%ifdef TELEM
    cmp     dword [OCC_ea_cur], 0             ; (ea_skin, telem): occ_scen_part chose this part for hardware edge AA
    jne     .ea
%endif
    HOOK_EXIT part_wrap
    jmp     0x070110
.hidden:
    HOOK_EXIT part_wrap
    ret     0x1C
%ifdef TELEM
; (src/dev/ea_skin.c): Halo's part draw wrapped: ea_pre (edge AA on through D3D's setter, ea_act = 1: ea_blh / ea_ath act inside),
; the 7 stdcall arguments forwarded (registers as at entry), ea_post (edge AA back, blend / alpha test re-sent from D3D's shadow).
.ea:
    mov     dword [OCC_ea_cur], 0
    pushad
    call    occ_xsave
    call    OCC_ea_pre
    call    occ_xrest
    popad
%rep 7
    push    dword [esp + 28]                  ; arg 7 .. arg 1 (each push moves esp by 4)
%endrep
    call    0x070110                          ; (ret 0x1C pops the copies)
    pushad
    call    occ_xsave
    call    OCC_ea_post
    call    occ_xrest
    popad
    HOOK_EXIT part_wrap
    ret     0x1C
; ea_blh: CALL 0x1820A0 @0x7039A in 0x70110's base pass (ECX = 0x40304 SET_BLEND_ENABLE, EDX = Halo's value; Halo writes the shadow
; from EDI afterwards). Inside a wrapped draw: push 1 (the shadow keeps Halo's value: ea_post re-sends it). ea_ath: CALL 0x1820A0
; @0x7040A (ECX = 0x40300 SET_ALPHA_TEST_ENABLE): push 0 with ea_skin bit 2. Outside a wrap: the original call (one compare).
ea_blh:
    cmp     dword [OCC_ea_act], 0
    je      .go
    test    dword [OCC_ea_skin], 16           ; EA_NOBLEND
    jnz     .go
    mov     edx, 1
    or      dword [OCC_ea_ovr], 1
    inc     dword [OCC_ea_st + 4 * 5]         ; EA_BLEND
.go:jmp     0x1820A0
ea_ath:
    cmp     dword [OCC_ea_act], 0
    je      .go
    test    dword [OCC_ea_skin], 2            ; EA_NOAT
    jz      .go
    xor     edx, edx
    or      dword [OCC_ea_ovr], 2
    inc     dword [OCC_ea_st + 4 * 6]         ; EA_AT
.go:jmp     0x1820A0
%endif
ALIGN 4
g_mdl_ctx:   dd 0
part_res:    dd 0
g_in_obj:    db 0                             ; (fx_sub reads g_in_obj | g_fp_src << 8 as one word: keep them adjacent)
g_fp_src:    db 0                             ; 1 / 2 while Halo's first-person weapon / arms model is drawn (SEAM on)

ALIGN 4
    FR_GUARD_BEGIN obj_rc
obj_rc:      dd 0, 0, 0, 0                    ; visible-part rect (D3DRECT)
    FR_GUARD_END obj_rc
obj_res:     dd 0
g_occ_mm_l:  dd 0
    FR_GUARD_BEGIN g_oc_sum
g_oc_sum:    dd 0, 0, 0, 0                    ; culler TSC per stats second: total, BSP, SCN, ENV (occ_pub, FULL)
    FR_GUARD_END g_oc_sum
g_oc_n:      dd 0                             ; frames in that sum
o2_mode:     db 0
g_occ_on:    db 2                             ; 0 off, 1 cull, 2 cull + partial scissor
             align 4
    FR_GUARD_BEGIN occ_xmm
occ_xmm:     times 32 dd 0
    FR_GUARD_END occ_xmm
rd_any:
    HOOK_ENTER rd_any
    cmp     byte [g_lgt_cur], 0
    HOOK_TAILCC e, o3_sub, rd_any
    HOOK_EXIT rd_any
    jmp     lgt_rdraw                         ; light-only receiver clip (43_lights)
; sphere_scissor: ESI = centre (3 floats), EAX = radius bits. Sets the D3D
; scissor to the sphere's screen box (g_lsc_active = 1) when that is smaller
; than the viewport. SSE scratch registers saved/restored.
sphere_scissor:
    inc     dword [g_lsc_calls]
    mov     dword [lsc_mn], 0                ; boxes belong to THIS receiver only; volumes / next lights must not reuse them
    movups  [lsc_xmm], xmm0
    movups  [lsc_xmm + 16], xmm1
    movups  [lsc_xmm + 32], xmm2
    movups  [lsc_xmm + 48], xmm3
    movups  [lsc_xmm + 64], xmm4
    movups  [lsc_xmm + 80], xmm5
    mov     [lsc_rad], eax
    cmp     byte [CAM_MIRROR], 0              ; mirrored (reflection) camera: no scissor
    jne     .x
    ; right = forward x up
    movss   xmm0, [CAM_FWD + 4]
    mulss   xmm0, [CAM_UP + 8]
    movss   xmm1, [CAM_FWD + 8]
    mulss   xmm1, [CAM_UP + 4]
    subss   xmm0, xmm1
    movss   [lsc_r], xmm0
    movss   xmm0, [CAM_FWD + 8]
    mulss   xmm0, [CAM_UP]
    movss   xmm1, [CAM_FWD]
    mulss   xmm1, [CAM_UP + 8]
    subss   xmm0, xmm1
    movss   [lsc_r + 4], xmm0
    movss   xmm0, [CAM_FWD]
    mulss   xmm0, [CAM_UP + 4]
    movss   xmm1, [CAM_FWD + 4]
    mulss   xmm1, [CAM_UP]
    subss   xmm0, xmm1
    movss   [lsc_r + 8], xmm0
    ; frustum corner tangents -> [tx0,tx1] x [ty0,ty1]
    mov     dword [lsc_tx0], 0x7F7FFFFF       ; +FLT_MAX
    mov     dword [lsc_ty0], 0x7F7FFFFF
    mov     dword [lsc_tx1], 0xFF7FFFFF       ; -FLT_MAX
    mov     dword [lsc_ty1], 0xFF7FFFFF
    xor     ecx, ecx                          ; valid corners
    mov     edi, FR_VERTS
    mov     edx, 5
.cv:call    .view                             ; EDI point -> xmm0 x, xmm1 y, xmm2 z
    comiss  xmm2, [k_lsc_eps]
    jb      .cn                               ; apex / behind
    divss   xmm0, xmm2
    divss   xmm1, xmm2
    movss   xmm3, [lsc_tx0]
    minss   xmm3, xmm0
    movss   [lsc_tx0], xmm3
    movss   xmm3, [lsc_tx1]
    maxss   xmm3, xmm0
    movss   [lsc_tx1], xmm3
    movss   xmm3, [lsc_ty0]
    minss   xmm3, xmm1
    movss   [lsc_ty0], xmm3
    movss   xmm3, [lsc_ty1]
    maxss   xmm3, xmm1
    movss   [lsc_ty1], xmm3
    inc     ecx
.cn:add     edi, 12
    dec     edx
    jnz     .cv
    cmp     ecx, 4
    jb      .x
    movss   xmm4, [lsc_tx1]                   ; widths (tangent space)
    subss   xmm4, [lsc_tx0]
    comiss  xmm4, [k_lsc_eps]
    jb      .x
    movss   [lsc_tw], xmm4
    movss   xmm4, [lsc_ty1]
    subss   xmm4, [lsc_ty0]
    comiss  xmm4, [k_lsc_eps]
    jb      .x
    movss   [lsc_th], xmm4
    ; tangent-space box [bx0,bx1] x [by0,by1] of the lit volume:
    ; the sphere's box (unbounded when the sphere reaches the camera plane),
    ; intersected with the spot cone's box when the light is a spot.
    mov     byte [lsc_bnd], 0
    mov     dword [lsc_bx0], 0xF149F2CA       ; -1e30
    mov     dword [lsc_by0], 0xF149F2CA
    mov     dword [lsc_bx1], 0x7149F2CA       ; +1e30
    mov     dword [lsc_by1], 0x7149F2CA
    cmp     byte [lsc_box], 0                 ; ESI = world AABB instead
    jne     .boxm
    ; sphere in view space
    mov     edi, esi
    call    .view
    movss   xmm5, [lsc_rad]
    movss   xmm3, xmm2
    subss   xmm3, xmm5                        ; zn = z - r
    comiss  xmm3, [k_lsc_znear]
    jb      .sinf                             ; touches the camera plane: no sphere bound
    movss   [lsc_zn], xmm3
    movss   xmm3, xmm2
    addss   xmm3, xmm5
    movss   [lsc_zf], xmm3                    ; zf = z + r
    movss   [lsc_vy], xmm1
    call    .ext                              ; xmm0 = x -> lsc_e0/e1 (min/max tangent)
    mov     eax, [lsc_e0]
    mov     [lsc_bx0], eax
    mov     eax, [lsc_e1]
    mov     [lsc_bx1], eax
    movss   xmm0, [lsc_vy]
    call    .ext
    mov     eax, [lsc_e0]
    mov     [lsc_by0], eax
    mov     eax, [lsc_e1]
    mov     [lsc_by1], eax
    mov     byte [lsc_bnd], 1
.sinf:
    cmp     dword [lsc_cone_e], 0
    je      .ncn
    call    .cone
.ncn:
    cmp     byte [lsc_bnd], 0
    je      .full
    cmp     dword [lsc_mn], 1                 ; light clip kept >1 boxes
    ja      .multi
    lea     edi, [lsc_rect]
    call    .conv
    cmp     eax, -1
    je      .x
.one:
    cmp     eax, 1000
    jae     .full                             ; whole viewport anyway
    call    .stat
    mov     eax, 1
    mov     edx, lsc_rect
    call    scis_n
    mov     byte [g_lsc_active], 1
    jmp     .x
; .multi: up to LSC_MK boxes (lsc_mb) -> 8 hardware window rects (inclusive =
; union); used when their summed area is < 95% of the single union rect
.multi:
    lea     edi, [lsc_rect]
    call    .conv
    cmp     eax, -1
    je      .x
    cmp     eax, 1000
    jae     .full
    mov     [lsc_uarea], eax
    mov     dword [lsc_marea], 0
    mov     dword [lsc_mi], 0
.ml:mov     ecx, [lsc_mi]
    shl     ecx, 4
    mov     eax, [lsc_mb + ecx]
    mov     [lsc_bx0], eax
    mov     eax, [lsc_mb + ecx + 4]
    mov     [lsc_by0], eax
    mov     eax, [lsc_mb + ecx + 8]
    mov     [lsc_bx1], eax
    mov     eax, [lsc_mb + ecx + 12]
    mov     [lsc_by1], eax
    lea     edi, [lsc_mrect + ecx]
    call    .conv
    cmp     eax, -1
    je      .x
    add     [lsc_marea], eax
    inc     dword [lsc_mi]
    mov     eax, [lsc_mi]
    cmp     eax, [lsc_mn]
    jb      .ml
    mov     eax, [lsc_marea]                  ; worth it when < 95% of the union
    imul    eax, eax, 20
    mov     ecx, [lsc_uarea]
    imul    ecx, ecx, 19
    cmp     eax, ecx
    jb      .mu
    mov     eax, [lsc_uarea]                  ; not worth it: the single union rect
    jmp     .one
.mu:mov     ecx, [lsc_mi]                     ; pad to 8 with rect 0 (union unchanged)
.mp:cmp     ecx, 8
    jae     .ms
    mov     edx, ecx
    shl     edx, 4
    movups  xmm0, [lsc_mrect]
    movups  [lsc_mrect + edx], xmm0
    inc     ecx
    jmp     .mp
.ms:mov     eax, [lsc_marea]
    call    .stat
    push    lsc_mrect
    push    0
    push    8
    call    D3D_SetScissors
    mov     byte [lsc_mused], 1
    mov     byte [g_lsc_active], 1
    inc     dword [g_lgt_multi]
    jmp     .x
; .conv: tangent box lsc_b* -> padded, clamped pixel rect at EDI; EAX = per mille
; of the viewport (-1: no viewport)
.conv:
    movss   xmm0, [lsc_bx0]
    subss   xmm0, [lsc_tx0]
    divss   xmm0, [lsc_tw]
    movss   [lsc_u0], xmm0
    movss   xmm0, [lsc_bx1]
    subss   xmm0, [lsc_tx0]
    divss   xmm0, [lsc_tw]
    movss   [lsc_u1], xmm0
    movss   xmm0, [lsc_ty1]                   ; screen y grows downward
    subss   xmm0, [lsc_by1]
    divss   xmm0, [lsc_th]
    movss   [lsc_v0], xmm0
    movss   xmm0, [lsc_ty1]
    subss   xmm0, [lsc_by0]
    divss   xmm0, [lsc_th]
    movss   [lsc_v1], xmm0
    ; fractions -> viewport pixels (clamped, padded)
    mov     ebx, [D3D_DEV_PTR]
    mov     eax, [lsc_u0]
    mov     ecx, [ebx + 0xB00]                ; X
    mov     edx, [ebx + 0xB08]                ; W
    call    .pix
    mov     [edi], eax                        ; x1
    mov     eax, [lsc_u1]
    call    .pix
    mov     [edi + 8], eax                    ; x2
    mov     eax, [lsc_v0]
    mov     ecx, [ebx + 0xB04]                ; Y
    mov     edx, [ebx + 0xB0C]                ; H
    call    .pix
    mov     [edi + 4], eax                    ; y1
    mov     eax, [lsc_v1]
    call    .pix
    mov     [edi + 12], eax                   ; y2
    sub     dword [edi], 2                    ; pad 2 px, clamp to the viewport
    sub     dword [edi + 4], 2
    add     dword [edi + 8], 3
    add     dword [edi + 12], 3
    mov     ecx, [ebx + 0xB00]                ; x range [X, X+W]
    mov     edx, ecx
    add     edx, [ebx + 0xB08]
    push    edi
    call    .clamp2
    add     edi, 4
    mov     ecx, [ebx + 0xB04]                ; y range [Y, Y+H]
    mov     edx, ecx
    add     edx, [ebx + 0xB0C]
    call    .clamp2
    pop     edi
    mov     eax, [edi + 8]                    ; area fraction for the stats
    sub     eax, [edi]
    mov     ecx, [edi + 12]
    sub     ecx, [edi + 4]
    imul    eax, ecx
    imul    eax, eax, 1000                    ; per mille (tri rects are < 1%)
    mov     ecx, [ebx + 0xB08]
    imul    ecx, [ebx + 0xB0C]
    test    ecx, ecx
    jz      .cvz
    xor     edx, edx
    div     ecx
    ret
.cvz:mov    eax, -1
    ret
.full:
    mov     eax, 1000
    call    .stat
.x: movups  xmm0, [lsc_xmm]
    movups  xmm1, [lsc_xmm + 16]
    movups  xmm2, [lsc_xmm + 32]
    movups  xmm3, [lsc_xmm + 48]
    movups  xmm4, [lsc_xmm + 64]
    movups  xmm5, [lsc_xmm + 80]
    ret
; .clamp2: [EDI] lo, [EDI+8] hi clamped to [ECX, EDX]; empty -> 1 px inside
.stat:                                        ; EAX = % of the viewport -> light or shadow stats
    cmp     byte [lsc_box], 4                 ; light per-draw triangle rects
    jne     .st3
    add     [g_lgt_tc], eax
    inc     dword [g_lgt_tn]
    ret
.st3:
    push    edx
    xor     edx, edx                          ; light / volume stats stay in %
    push    ecx
    mov     ecx, 10
    div     ecx
    pop     ecx
    pop     edx
    add     [g_lsc_cov], eax
    inc     dword [g_lsc_sc]
    ret
; .boxm: 8 corners of the AABB at ESI -> view space -> hull box -> lsc_b*
.boxm:
    xor     ecx, ecx
    cmp     byte [lsc_box], 3
    jae     .tri                              ; 4 light (2 / 3 were the shadow module, )
.bv:mov     eax, ecx
    and     eax, 1
    mov     eax, [esi + eax*4]
    mov     [lsc_wp], eax
    mov     eax, ecx
    shr     eax, 1
    and     eax, 1
    mov     eax, [esi + 8 + eax*4]
    mov     [lsc_wp + 4], eax
    mov     eax, ecx
    shr     eax, 2
    and     eax, 1
    mov     eax, [esi + 16 + eax*4]
    mov     [lsc_wp + 8], eax
    mov     edi, lsc_wp
    call    .view
    mov     ebx, ecx
    shl     ebx, 4
    add     ebx, lsc_cvt
    call    .st4
    inc     ecx
    cmp     ecx, 8
    jb      .bv
.bp:mov     ecx, 8
    mov     edx, k_box_edges
    mov     ebp, k_box_edges + 24
    call    .proj
    cmp     dword [lsc_cn], 0
    je      .full                             ; all behind the camera: leave it alone
    mov     eax, [lsc_cx0]
    mov     [lsc_bx0], eax
    mov     eax, [lsc_cx1]
    mov     [lsc_bx1], eax
    mov     eax, [lsc_cy0]
    mov     [lsc_by0], eax
    mov     eax, [lsc_cy1]
    mov     [lsc_by1], eax
    mov     byte [lsc_bnd], 1
    jmp     .ncn

; .tri : ESI = shadow struct; lsc_tidx/tn/tvb/tstr = the draw's
; triangles. Each triangle -> local (u, v, w) coords -> clipped to the volume
; (|a| <= r, |b| <= r, -0.5r <= c <= 4r) -> back to world -> view -> near-
; clipped projection (.proj) -> union of the boxes. Nothing left: lsc_tskip.
.tri:
    mov     [lsc_ss], esi
    mov     dword [lsc_ux0], 0x7149F2CA
    mov     dword [lsc_uy0], 0x7149F2CA
    mov     dword [lsc_ux1], 0xF149F2CA
    mov     dword [lsc_uy1], 0xF149F2CA
    mov     dword [lsc_un], 0
    mov     dword [lsc_ti], 0
    mov     eax, [esi + 0x40]                 ; plane offsets (r units)
    mov     [lsc_rr], eax
.tl:mov     eax, [lsc_ti]
    cmp     eax, [lsc_tn]
    jae     .td
    imul    eax, eax, 6
    add     eax, [lsc_tidx]
    xor     ecx, ecx
.tv:movzx   edx, word [eax + ecx*2]           ; vertex index -> world position
    imul    edx, [lsc_tstr]
    add     edx, [lsc_tvb]
    mov     esi, [lsc_ss]
    movss   xmm0, [edx]
    subss   xmm0, [esi + 0x34]
    movss   xmm1, [edx + 4]
    subss   xmm1, [esi + 0x38]
    movss   xmm2, [edx + 8]
    subss   xmm2, [esi + 0x3C]
    imul    edi, ecx, 12
    add     edi, lsc_pa
%assign q 0
%rep 3
    movss   xmm3, xmm0
    mulss   xmm3, [esi + 0x10 + q*12]
    movss   xmm4, xmm1
    mulss   xmm4, [esi + 0x14 + q*12]
    addss   xmm3, xmm4
    movss   xmm4, xmm2
    mulss   xmm4, [esi + 0x18 + q*12]
    addss   xmm3, xmm4
    movss   [edi + q*4], xmm3                 ; a = d.u, b = d.v, c = d.w
%assign q q + 1
%endrep
    inc     ecx
    cmp     ecx, 3
    jb      .tv
    mov     dword [lsc_pn], 3
    xor     ebx, ebx                          ; 6 planes: (axis, sign, offset*r)
.tp:imul    edx, ebx, 12
    add     edx, lsc_ltab                     ; the light's table (k_tclip went with the shadow module, )
    mov     eax, [edx + 4]
    mov     [lsc_cs], eax
    movss   xmm0, [edx + 8]
    mulss   xmm0, [lsc_rr]
    movss   [lsc_co], xmm0
    push    ebx
    mov     ebx, [edx]                        ; axis byte offset
    mov     esi, lsc_pa
    mov     edi, lsc_pb
    call    .clipp
    pop     ebx
    mov     esi, lsc_pb                       ; copy back
    mov     edi, lsc_pa
    mov     ecx, [lsc_pn]
    imul    ecx, ecx, 3
    rep     movsd
    cmp     dword [lsc_pn], 0
    je      .tn
    inc     ebx
    cmp     ebx, 6
    jb      .tp
    ; polygon (local) -> world -> view -> lsc_cvt
    xor     ecx, ecx
.tw:mov     esi, [lsc_ss]
    imul    edi, ecx, 12
    add     edi, lsc_pa
%assign q 0
%rep 3
    movss   xmm3, [edi]
    mulss   xmm3, [esi + 0x10 + q*4]
    movss   xmm4, [edi + 4]
    mulss   xmm4, [esi + 0x1C + q*4]
    addss   xmm3, xmm4
    movss   xmm4, [edi + 8]
    mulss   xmm4, [esi + 0x28 + q*4]
    addss   xmm3, xmm4
    addss   xmm3, [esi + 0x34 + q*4]
    movss   [lsc_wp + q*4], xmm3
%assign q q + 1
%endrep
    mov     edi, lsc_wp
    call    .view
    mov     ebx, ecx
    shl     ebx, 4
    add     ebx, lsc_cvt
    call    .st4
    mov     eax, ecx                          ; edge (i, i+1 mod n)
    inc     eax
    cmp     eax, [lsc_pn]
    jb      .te
    xor     eax, eax
.te:mov     [lsc_tedge + ecx*2], cl
    mov     [lsc_tedge + ecx*2 + 1], al
    inc     ecx
    cmp     ecx, [lsc_pn]
    jb      .tw
    mov     ecx, [lsc_pn]
    mov     edx, lsc_tedge
    lea     ebp, [lsc_tedge + ecx*2]
    call    .proj
    cmp     dword [lsc_cn], 0
    je      .tn
    inc     dword [lsc_un]
    movss   xmm0, [lsc_ux0]
    minss   xmm0, [lsc_cx0]
    movss   [lsc_ux0], xmm0
    movss   xmm0, [lsc_uy0]
    minss   xmm0, [lsc_cy0]
    movss   [lsc_uy0], xmm0
    movss   xmm0, [lsc_ux1]
    maxss   xmm0, [lsc_cx1]
    movss   [lsc_ux1], xmm0
    movss   xmm0, [lsc_uy1]
    maxss   xmm0, [lsc_cy1]
    movss   [lsc_uy1], xmm0
    cmp     byte [lsc_box], 4                 ; lights keep up to LSC_MK boxes
    jne     .tn
    test    byte [g_popts_eff], POPT_LTRI
    jz      .tn
    cmp     byte [g_lgt_mr], 0                ; governor multi-rect always on (HW governor A/B: -0.3..0.8 ms)
    je      .tn
    call    .madd
.tn:inc     dword [lsc_ti]
    jmp     .tl
.td:cmp     dword [lsc_un], 0
    jne     .tu
    mov     byte [lsc_tskip], 1               ; nothing inside the volume (or behind)
    jmp     .x
.tu:mov     eax, [lsc_ux0]
    mov     [lsc_bx0], eax
    mov     eax, [lsc_ux1]
    mov     [lsc_bx1], eax
    mov     eax, [lsc_uy0]
    mov     [lsc_by0], eax
    mov     eax, [lsc_uy1]
    mov     [lsc_by1], eax
    mov     byte [lsc_bnd], 1
    jmp     .ncn
; .madd : add box lsc_c* to lsc_mb; past LSC_MK boxes merge the
; pair whose union grows the least (tangent-space area)
.madd:
    pushad
    mov     ecx, [lsc_mn]
    shl     ecx, 4
    mov     eax, [lsc_cx0]
    mov     [lsc_mb + ecx], eax
    mov     eax, [lsc_cy0]
    mov     [lsc_mb + ecx + 4], eax
    mov     eax, [lsc_cx1]
    mov     [lsc_mb + ecx + 8], eax
    mov     eax, [lsc_cy1]
    mov     [lsc_mb + ecx + 12], eax
    inc     dword [lsc_mn]
    cmp     dword [lsc_mn], LSC_MK
    jbe     .mx
    mov     dword [lsc_mbest], 0x7F7FFFFF
    xor     esi, esi                          ; i
.mi:lea     edi, [esi + 1]                    ; j
.mj:mov     eax, esi
    shl     eax, 4
    mov     edx, edi
    shl     edx, 4
    movss   xmm0, [lsc_mb + eax]              ; union
    minss   xmm0, [lsc_mb + edx]
    movss   xmm1, [lsc_mb + eax + 4]
    minss   xmm1, [lsc_mb + edx + 4]
    movss   xmm2, [lsc_mb + eax + 8]
    maxss   xmm2, [lsc_mb + edx + 8]
    movss   xmm3, [lsc_mb + eax + 12]
    maxss   xmm3, [lsc_mb + edx + 12]
    subss   xmm2, xmm0
    subss   xmm3, xmm1
    mulss   xmm2, xmm3                        ; area(union)
    movss   xmm0, [lsc_mb + eax + 8]
    subss   xmm0, [lsc_mb + eax]
    movss   xmm1, [lsc_mb + eax + 12]
    subss   xmm1, [lsc_mb + eax + 4]
    mulss   xmm0, xmm1
    subss   xmm2, xmm0
    movss   xmm0, [lsc_mb + edx + 8]
    subss   xmm0, [lsc_mb + edx]
    movss   xmm1, [lsc_mb + edx + 12]
    subss   xmm1, [lsc_mb + edx + 4]
    mulss   xmm0, xmm1
    subss   xmm2, xmm0                        ; growth
    comiss  xmm2, [lsc_mbest]
    jae     .mn
    movss   [lsc_mbest], xmm2
    mov     [lsc_mbi], esi
    mov     [lsc_mbj], edi
.mn:inc     edi
    cmp     edi, LSC_MK
    jbe     .mj
    inc     esi
    cmp     esi, LSC_MK
    jb      .mi
    mov     eax, [lsc_mbi]                    ; box i = union(i, j); box j = last
    shl     eax, 4
    mov     edx, [lsc_mbj]
    shl     edx, 4
    movss   xmm0, [lsc_mb + eax]
    minss   xmm0, [lsc_mb + edx]
    movss   [lsc_mb + eax], xmm0
    movss   xmm0, [lsc_mb + eax + 4]
    minss   xmm0, [lsc_mb + edx + 4]
    movss   [lsc_mb + eax + 4], xmm0
    movss   xmm0, [lsc_mb + eax + 8]
    maxss   xmm0, [lsc_mb + edx + 8]
    movss   [lsc_mb + eax + 8], xmm0
    movss   xmm0, [lsc_mb + eax + 12]
    maxss   xmm0, [lsc_mb + edx + 12]
    movss   [lsc_mb + eax + 12], xmm0
    movups  xmm0, [lsc_mb + LSC_MK * 16]
    movups  [lsc_mb + edx], xmm0
    mov     dword [lsc_mn], LSC_MK
.mx:popad
    ret
; .clipp: Sutherland-Hodgman, keep f = sign * P[axis] + off >= 0.
; ESI in (lsc_pn verts x 12 B) -> EDI out, EBX = axis byte offset; lsc_pn updated
.clipp:
    mov     ecx, [lsc_pn]
    mov     dword [lsc_po], 0
    test    ecx, ecx
    jz      .cx
    lea     eax, [ecx - 1]
    imul    eax, eax, 12
    add     eax, esi                          ; prev = last
    movss   xmm0, [eax + ebx]
    mulss   xmm0, [lsc_cs]
    addss   xmm0, [lsc_co]
    movss   [lsc_fp], xmm0
    xor     edx, edx
.ci:imul    ebp, edx, 12
    add     ebp, esi                          ; cur
    movss   xmm1, [ebp + ebx]
    mulss   xmm1, [lsc_cs]
    addss   xmm1, [lsc_co]
    movss   [lsc_fc], xmm1
    xorps   xmm2, xmm2
    movss   xmm0, [lsc_fp]
    comiss  xmm1, xmm2
    jb      .cco                              ; cur outside
    comiss  xmm0, xmm2
    jae     .cin
    call    .cint                             ; entering: intersection
.cin:mov    ecx, [ebp]                        ; emit cur
    mov     [edi], ecx
    mov     ecx, [ebp + 4]
    mov     [edi + 4], ecx
    mov     ecx, [ebp + 8]
    mov     [edi + 8], ecx
    add     edi, 12
    inc     dword [lsc_po]
    jmp     .cnx
.cco:comiss xmm0, xmm2
    jb      .cnx
    call    .cint                             ; leaving: intersection
.cnx:mov    eax, ebp
    mov     ecx, [lsc_fc]
    mov     [lsc_fp], ecx
    inc     edx
    cmp     edx, [lsc_pn]
    jb      .ci
.cx:mov     eax, [lsc_po]
    mov     [lsc_pn], eax
    ret
.cint:                                        ; EAX prev, EBP cur -> emit prev + t (cur - prev)
    movss   xmm3, [lsc_fp]
    movss   xmm4, xmm3
    subss   xmm4, [lsc_fc]
    divss   xmm3, xmm4                        ; t = fp / (fp - fc)
%assign q 0
%rep 3
    movss   xmm4, [ebp + q*4]
    subss   xmm4, [eax + q*4]
    mulss   xmm4, xmm3
    addss   xmm4, [eax + q*4]
    movss   [edi + q*4], xmm4
%assign q q + 1
%endrep
    add     edi, 12
    inc     dword [lsc_po]
    ret
.clamp2:
    mov     eax, [edi]
    cmp     eax, ecx
    jge     .k1
    mov     eax, ecx
.k1:cmp     eax, edx
    jle     .k2
    mov     eax, edx
.k2:mov     [edi], eax
    mov     eax, [edi + 8]
    cmp     eax, ecx
    jge     .k3
    mov     eax, ecx
.k3:cmp     eax, edx
    jle     .k4
    mov     eax, edx
.k4:mov     [edi + 8], eax
    cmp     eax, [edi]
    jg      .k6
    mov     eax, [edi]                        ; empty: 1 px at the nearest edge
    cmp     eax, edx
    jl      .k5
    lea     eax, [edx - 1]
    mov     [edi], eax
.k5:inc     eax
    mov     [edi + 8], eax
.k6:ret
; .view: EDI = world point -> xmm0 = v.right, xmm1 = v.up, xmm2 = v.forward
.view:
    movss   xmm3, [edi]
    subss   xmm3, [CAM_POS]
    movss   xmm4, [edi + 4]
    subss   xmm4, [CAM_POS + 4]
    movss   xmm5, [edi + 8]
    subss   xmm5, [CAM_POS + 8]
.rot:
    movss   xmm0, xmm3
    mulss   xmm0, [lsc_r]
    movss   xmm1, xmm4
    mulss   xmm1, [lsc_r + 4]
    addss   xmm0, xmm1
    movss   xmm1, xmm5
    mulss   xmm1, [lsc_r + 8]
    addss   xmm0, xmm1                        ; x
    movss   xmm2, xmm3
    mulss   xmm2, [CAM_FWD]
    movss   xmm1, xmm4
    mulss   xmm1, [CAM_FWD + 4]
    addss   xmm2, xmm1
    movss   xmm1, xmm5
    mulss   xmm1, [CAM_FWD + 8]
    addss   xmm2, xmm1                        ; z
    mulss   xmm3, [CAM_UP]
    mulss   xmm4, [CAM_UP + 4]
    mulss   xmm5, [CAM_UP + 8]
    movss   xmm1, xmm3
    addss   xmm1, xmm4
    addss   xmm1, xmm5                        ; y
    ret
; .vdir: EDI = world direction -> view-space xmm0/1/2 (no translation)
.vdir:
    movss   xmm3, [edi]
    movss   xmm4, [edi + 4]
    movss   xmm5, [edi + 8]
    jmp     .rot
; .st4: xmm0/1/2 -> [EBX] as (x, y, z, 0)
.st4:
    movss   [ebx], xmm0
    movss   [ebx + 4], xmm1
    movss   [ebx + 8], xmm2
    mov     dword [ebx + 12], 0
    ret

; .cone : rendered light [lsc_cone_e]; a spot when its tag cutoff
; angle (+0x14) < pi/2 (Halo's own test in 0x93C00 / 0x91570). The lit volume
; (cone of half-angle cutoff, range r from the apex) lies inside the hull of the
; apex, the rim octagon (axial r cos, radius r sin) and the end octagon (axial
; r, same radius); octagons scaled to cover the circle. The hull is clipped at
; z = k_cone_zc, its vertices + edge crossings projected, and the box of those
; intersected with lsc_b*. Tag +0x20 = cos(cutoff), +0x28 = sin(cutoff).
.cone:
    mov     edx, [lsc_cone_e]
    mov     ecx, [edx]                        ; light tag data
    test    ecx, ecx
    jz      .cr
    movss   xmm0, [ecx + 0x14]                ; cutoff angle
    comiss  xmm0, [k_half_pi]
    jp      .cr
    jb      .csp
    comiss  xmm0, [k_hemi_max]                ; exactly 90 deg (warthog
    ja      .cr                               ; headlights): the front hemisphere; Halo
    xorps   xmm2, xmm2                        ; culls these by the sphere, the gel may leak
    movss   xmm3, [k_lsc_1]                   ; a little behind (accepted)
    inc     dword [g_lsc_hemi]
    jmp     .crr
.csp:
    xorps   xmm1, xmm1
    comiss  xmm0, xmm1
    jbe     .cr
    movss   xmm2, [ecx + 0x20]                ; cos
    comiss  xmm2, xmm1
    jp      .cr
    jb      .cr
    movss   xmm3, [ecx + 0x28]                ; sin
    comiss  xmm3, xmm1
    jp      .cr
    jbe     .cr
.crr:
    movss   [lsc_csin], xmm3
    movss   xmm0, [edx + 0x34]                ; r
    comiss  xmm0, [k_lsc_eps]
    jb      .cr                               ; (NaN too)
    mulss   xmm2, xmm0
    movss   [lsc_h1], xmm2                    ; rim: axial r cos
    mulss   xmm3, xmm0
    mulss   xmm3, [k_cone_k]
    movss   [lsc_rho], xmm3                   ; octagon radius
    mulss   xmm0, [k_cone_m]
    movss   [lsc_h2], xmm0                    ; end: axial r (+margin)
    ; world basis u, v perpendicular to the axis d (entry +0x10)
    movss   xmm0, [edx + 0x10]                ; dx
    movss   xmm1, [edx + 0x14]                ; dy
    movss   xmm2, xmm0
    mulss   xmm2, xmm2
    movss   xmm3, xmm1
    mulss   xmm3, xmm3
    addss   xmm2, xmm3                        ; dx^2 + dy^2
    comiss  xmm2, [k_cone_vert]
    jb      .cvt
    sqrtss  xmm2, xmm2                        ; u = (-dy, dx, 0) / |.|
    movss   xmm3, [k_lsc_1]
    divss   xmm3, xmm2
    xorps   xmm4, xmm4
    subss   xmm4, xmm1
    mulss   xmm4, xmm3
    movss   [lsc_cu], xmm4
    mulss   xmm0, xmm3
    movss   [lsc_cu + 4], xmm0
    mov     dword [lsc_cu + 8], 0
    jmp     .cuv
.cvt:                                         ; near vertical: u = (0, -dz, dy) / |.|
    movss   xmm0, [edx + 0x18]                ; dz
    movss   xmm2, xmm0
    mulss   xmm2, xmm2
    movss   xmm3, xmm1
    mulss   xmm3, xmm3
    addss   xmm2, xmm3
    comiss  xmm2, [k_cone_vert]
    jb      .cr                               ; degenerate axis
    sqrtss  xmm2, xmm2
    movss   xmm3, [k_lsc_1]
    divss   xmm3, xmm2
    mov     dword [lsc_cu], 0
    xorps   xmm4, xmm4
    subss   xmm4, xmm0
    mulss   xmm4, xmm3
    movss   [lsc_cu + 4], xmm4
    mulss   xmm1, xmm3
    movss   [lsc_cu + 8], xmm1
.cuv:                                         ; v = d x u
    movss   xmm0, [edx + 0x14]
    mulss   xmm0, [lsc_cu + 8]
    movss   xmm1, [edx + 0x18]
    mulss   xmm1, [lsc_cu + 4]
    subss   xmm0, xmm1
    movss   [lsc_cv], xmm0
    movss   xmm0, [edx + 0x18]
    mulss   xmm0, [lsc_cu]
    movss   xmm1, [edx + 0x10]
    mulss   xmm1, [lsc_cu + 8]
    subss   xmm0, xmm1
    movss   [lsc_cv + 4], xmm0
    movss   xmm0, [edx + 0x10]
    mulss   xmm0, [lsc_cu + 4]
    movss   xmm1, [edx + 0x14]
    mulss   xmm1, [lsc_cu]
    subss   xmm0, xmm1
    movss   [lsc_cv + 8], xmm0
    ; to view space: apex (vertex 0), d, u, v
    lea     edi, [edx + 4]
    call    .view
    mov     ebx, lsc_cvt
    call    .st4
    lea     edi, [edx + 0x10]
    call    .vdir
    mov     ebx, lsc_vd
    call    .st4
    mov     edi, lsc_cu
    call    .vdir
    mov     ebx, lsc_vu
    call    .st4
    mov     edi, lsc_cv
    call    .vdir
    mov     ebx, lsc_vv
    call    .st4
    movups  xmm0, [lsc_vd]                    ; ring centres apex + d h1 / apex + d h2
    movss   xmm1, [lsc_h1]
    shufps  xmm1, xmm1, 0
    mulps   xmm1, xmm0
    movups  xmm2, [lsc_cvt]
    addps   xmm1, xmm2
    movups  [lsc_c1], xmm1
    movss   xmm1, [lsc_h2]
    shufps  xmm1, xmm1, 0
    mulps   xmm1, xmm0
    addps   xmm1, xmm2
    movups  [lsc_c2], xmm1
    xor     ecx, ecx                          ; octagon vertices 1..8 (rim), 9..16 (end)
.ov:movss   xmm0, [k_cone_oct + ecx*8]
    shufps  xmm0, xmm0, 0
    movups  xmm1, [lsc_vu]
    mulps   xmm1, xmm0
    movss   xmm0, [k_cone_oct + ecx*8 + 4]
    shufps  xmm0, xmm0, 0
    movups  xmm2, [lsc_vv]
    mulps   xmm2, xmm0
    addps   xmm1, xmm2
    movss   xmm0, [lsc_rho]
    shufps  xmm0, xmm0, 0
    mulps   xmm1, xmm0
    mov     eax, ecx
    shl     eax, 4
    movups  xmm2, [lsc_c1]
    addps   xmm2, xmm1
    movups  [lsc_cvt + 16 + eax], xmm2
    movups  xmm2, [lsc_c2]
    addps   xmm2, xmm1
    movups  [lsc_cvt + 16 + 128 + eax], xmm2
    inc     ecx
    cmp     ecx, 8
    jb      .ov
    mov     ecx, 17                           ; project the hull (vertices + clip crossings)
    mov     edx, k_cone_edges
    mov     ebp, k_cone_edges + 64
    call    .proj
    cmp     dword [lsc_cn], 0
    je      .cr                               ; nothing in front: keep the sphere result
    movss   xmm0, [lsc_bx0]                   ; intersect
    maxss   xmm0, [lsc_cx0]
    movss   [lsc_bx0], xmm0
    movss   xmm0, [lsc_bx1]
    minss   xmm0, [lsc_cx1]
    movss   [lsc_bx1], xmm0
    movss   xmm0, [lsc_by0]
    maxss   xmm0, [lsc_cy0]
    movss   [lsc_by0], xmm0
    movss   xmm0, [lsc_by1]
    minss   xmm0, [lsc_cy1]
    movss   [lsc_by1], xmm0
    mov     byte [lsc_bnd], 1
    inc     dword [g_lsc_cone]
    ret
.cr:ret                                       ; not coned: the sphere rect
; .proj: ECX vertices in lsc_cvt (16 B each, view space), EDX..EBP edge table
; (vertex index pairs) -> lsc_c* tangent box of the part with z >= k_cone_zc
.proj:
    mov     dword [lsc_cx0], 0x7149F2CA
    mov     dword [lsc_cy0], 0x7149F2CA
    mov     dword [lsc_cx1], 0xF149F2CA
    mov     dword [lsc_cy1], 0xF149F2CA
    mov     dword [lsc_cn], 0
    mov     ebx, lsc_cvt
.pv:movss   xmm2, [ebx + 8]
    comiss  xmm2, [k_cone_zc]
    jb      .pn
    movss   xmm0, [ebx]
    movss   xmm1, [ebx + 4]
    call    .cadd
.pn:add     ebx, 16
    dec     ecx
    jnz     .pv
.pe:movzx   eax, byte [edx]
    movzx   ebx, byte [edx + 1]
    shl     eax, 4
    shl     ebx, 4
    add     eax, lsc_cvt                      ; A
    add     ebx, lsc_cvt                      ; B
    movss   xmm0, [eax + 8]
    subss   xmm0, [k_cone_zc]                 ; a = za - zc
    movss   xmm1, [ebx + 8]
    subss   xmm1, [k_cone_zc]                 ; b = zb - zc
    movss   xmm2, xmm0
    mulss   xmm2, xmm1
    xorps   xmm3, xmm3
    comiss  xmm2, xmm3
    jae     .en                               ; same side (or touching)
    subss   xmm1, xmm0                        ; t = -a / (b - a)
    xorps   xmm3, xmm3
    subss   xmm3, xmm0
    divss   xmm3, xmm1
    movss   xmm0, [ebx]                       ; x = xa + t (xb - xa)
    subss   xmm0, [eax]
    mulss   xmm0, xmm3
    addss   xmm0, [eax]
    movss   xmm1, [ebx + 4]
    subss   xmm1, [eax + 4]
    mulss   xmm1, xmm3
    addss   xmm1, [eax + 4]
    movss   xmm2, [k_cone_zc]
    call    .cadd
.en:add     edx, 2
    cmp     edx, ebp
    jb      .pe
    ret
; .cadd: view point xmm0 x, xmm1 y, xmm2 z (>= zc) -> tangent box lsc_c*
.cadd:
    divss   xmm0, xmm2
    divss   xmm1, xmm2
    movss   xmm3, [lsc_cx0]
    minss   xmm3, xmm0
    movss   [lsc_cx0], xmm3
    movss   xmm3, [lsc_cx1]
    maxss   xmm3, xmm0
    movss   [lsc_cx1], xmm3
    movss   xmm3, [lsc_cy0]
    minss   xmm3, xmm1
    movss   [lsc_cy0], xmm3
    movss   xmm3, [lsc_cy1]
    maxss   xmm3, xmm1
    movss   [lsc_cy1], xmm3
    inc     dword [lsc_cn]
    ret
; .ext: xmm0 = centre coordinate c -> lsc_e0 = min (c-r)/z, lsc_e1 = max (c+r)/z
; over z in [zn, zf] (conservative box of the sphere's perspective image)
.ext:
    movss   xmm1, xmm0
    subss   xmm1, [lsc_rad]                   ; a = c - r
    movss   xmm2, [lsc_zf]
    xorps   xmm3, xmm3
    comiss  xmm1, xmm3
    jae     .e0
    movss   xmm2, [lsc_zn]                    ; a < 0: divide by the nearest z
.e0:divss   xmm1, xmm2
    movss   [lsc_e0], xmm1
    movss   xmm1, xmm0
    addss   xmm1, [lsc_rad]                   ; b = c + r
    movss   xmm2, [lsc_zf]
    comiss  xmm1, xmm3
    jbe     .e1
    movss   xmm2, [lsc_zn]                    ; b > 0: divide by the nearest z
.e1:divss   xmm1, xmm2
    movss   [lsc_e1], xmm1
    ret
; .pix: EAX = fraction bits, ECX = origin, EDX = size -> EAX = clamp(origin + f*size)
.pix:
    mov     [lsc_tmp], eax                    ; (no movd xmm,r32: that is SSE2, the
    movss   xmm0, [lsc_tmp]                   ;  Xbox Pentium III only has SSE1)
    maxss   xmm0, [k_lsc_m1]                  ; keep in -1..2 before the int convert
    minss   xmm0, [k_lsc_2]
    cvtsi2ss xmm1, edx
    mulss   xmm0, xmm1
    cvttss2si eax, xmm0
    add     eax, ecx
    ret

ALIGN 4
k_half_pi:   dd 1.5707964                     ; = [0x1F0B74]
k_lsc_1:     dd 1.0
k_cone_k:    dd 1.1040                        ; 1/cos(22.5 deg) (octagon covers the circle) x 1.02
k_cone_m:    dd 1.02                          ; range margin
k_cone_zc:   dd 0.002
LSC_TMAX    equ 1024                            ; triangles per receiver draw for the per-draw clip                         ; clip plane (below any near plane in use)
k_cone_vert: dd 0.01
    FR_GUARD_BEGIN k_cone_oct
k_cone_oct:  dd 1.0, 0.0, 0.70710678, 0.70710678, 0.0, 1.0, -0.70710678, 0.70710678
             dd -1.0, 0.0, -0.70710678, -0.70710678, 0.0, -1.0, 0.70710678, -0.70710678
    FR_GUARD_END k_cone_oct
k_cone_edges:                                 ; hull edges (vertex pairs), 32
%assign k 0
%rep 8
             db 0, 1 + k                                  ; apex - rim
             db 1 + k, 1 + ((k + 1) % 8)                  ; rim ring
             db 1 + k, 9 + k                              ; rim - end
             db 9 + k, 9 + ((k + 1) % 8)                  ; end ring
%assign k k + 1
%endrep
    FR_GUARD_BEGIN k_box_edges
k_box_edges:                                  ; AABB corner i = (x bit0, y bit1, z bit2)
             db 0,1, 2,3, 4,5, 6,7, 0,2, 1,3, 4,6, 5,7, 0,4, 1,5, 2,6, 3,7
    FR_GUARD_END k_box_edges
ALIGN 4
lsc_cone_e:  dd 0                             ; rendered light entry (0 = no cone bound)
    FR_GUARD_BEGIN lsc_wp
lsc_wp:      dd 0, 0, 0                       ; world point scratch
    FR_GUARD_END lsc_wp
lsc_ss:      dd 0
lsc_tidx:    dd 0
lsc_tn:      dd 0
lsc_tvb:     dd 0
lsc_tstr:    dd 0
lsc_ti:      dd 0
lsc_rr:      dd 0
lsc_cs:      dd 0
lsc_co:      dd 0
lsc_fp:      dd 0
lsc_fc:      dd 0
lsc_pn:      dd 0
lsc_po:      dd 0
lsc_un:      dd 0
lsc_ux0:     dd 0
lsc_ux1:     dd 0
lsc_uy0:     dd 0
lsc_uy1:     dd 0
    FR_GUARD_BEGIN lsc_pa
lsc_pa:      times 12 * 3 dd 0                ; clip polygons (local a, b, c)
    FR_GUARD_END lsc_pa
    FR_GUARD_BEGIN lsc_pb
lsc_pb:      times 12 * 3 dd 0
    FR_GUARD_END lsc_pb
    FR_GUARD_BEGIN lsc_tedge
lsc_tedge:   times 24 db 0
    FR_GUARD_END lsc_tedge
lsc_tskip:   db 0
lsc_tcur:    db 0
lsc_omni:    db 0
             align 4
lsc_rent:    dd 0
lsc_rsave:   dd 0
g_lgt_mr:    db 1                             ; governor multi-rect light scissor, always on (internal switch)
g_lgt_nst:   db 1                             ; governor spot lights at the camera drawn stock, always on
lsc_mused:   db 0                             ; 8 windows in use (multi-rect / sky bands)
g_lgt_cur:   db 0                             ; a light's receivers are drawing
g_lgt_live:  db 1                             ; (A/B, no hotkey since always 1)
             align 4
LSC_MK      equ 8                             ; boxes kept per light draw
    FR_GUARD_BEGIN lsc_mb
lsc_mb:      times (LSC_MK + 1) * 4 dd 0      ; tangent boxes x0 y0 x1 y1
    FR_GUARD_END lsc_mb
lsc_mn:      dd 0
lsc_mi:      dd 0
lsc_mbi:     dd 0
lsc_mbj:     dd 0
lsc_mbest:   dd 0
lsc_uarea:   dd 0
lsc_marea:   dd 0
    FR_GUARD_BEGIN lsc_mrect
lsc_mrect:   times 8 * 4 dd 0
    FR_GUARD_END lsc_mrect
    FR_GUARD_BEGIN lsc_sbuf
lsc_sbuf:    times 8 * 4 dd 0
    FR_GUARD_END lsc_sbuf
g_lgt_multi: dd 0                             ; light draws scissored by >1 rect (frame)
g_lgt_last_m: dd 0
g_lgt_near:  dd 0                             ; governor spot-light draws left stock (camera at the light)
g_lgt_last_n: dd 0
k_lgt_near2: dd 36.0                          ; (6 world units)^2 from the light origin
    FR_GUARD_BEGIN lsc_lst
lsc_lst:     times 0x44 db 0                  ; light clip volume (shadow-struct layout)
    FR_GUARD_END lsc_lst
    FR_GUARD_BEGIN lsc_ltab
lsc_ltab:    dd 0, -1.0, 0,  0, 1.0, 0,  4, -1.0, 0,  4, 1.0, 0,  8, 1.0, 0,  8, -1.0, 0
    FR_GUARD_END lsc_ltab
lsc_lc:      dd 0
lsc_lr:      dd 0
lsc_ck0:     dd 0
lsc_csin:    dd 0
g_lsc_hemi:  dd 0
k_hemi_max:  dd 1.5900                       ; 91.1 deg
k_lgt_m:     dd 1.02
k_lgt_back:  dd 0.02
    FR_GUARD_BEGIN k_lgt_axes
k_lgt_axes:  dd 1.0, 0, 0,  0, 1.0, 0,  0, 0, 1.0
    FR_GUARD_END k_lgt_axes
g_lgt_tn:    dd 0
g_lgt_tc:    dd 0
g_lgt_skipd: dd 0
g_lgt_tcyc:  dd 0
g_lgt_last_t: dd -1
g_lgt_last_k: dd 0
g_lgt_last_us: dd 0                             ; a triangle rect (not the volume's) is set
lsc_vact:    db 0
lsc_oact:    db 0
    FR_GUARD_BEGIN lsc_vrect
lsc_vrect:   dd 0, 0, 0, 0
    FR_GUARD_END lsc_vrect
lsc_t0:      dd 0
lsc_box:     db 0                             ; sphere_scissor mode: 0 sphere, 1 AABB (ESI = AABB), 4 light triangle clip
ALIGN 4
lsc_bnd:     dd 0
lsc_bx0:     dd 0
lsc_bx1:     dd 0
lsc_by0:     dd 0
lsc_by1:     dd 0
lsc_h1:      dd 0
lsc_h2:      dd 0
lsc_rho:     dd 0
    FR_GUARD_BEGIN lsc_cu
lsc_cu:      dd 0, 0, 0
    FR_GUARD_END lsc_cu
    FR_GUARD_BEGIN lsc_cv
lsc_cv:      dd 0, 0, 0
    FR_GUARD_END lsc_cv
lsc_cx0:     dd 0
lsc_cx1:     dd 0
lsc_cy0:     dd 0
lsc_cy1:     dd 0
lsc_cn:      dd 0
    FR_GUARD_BEGIN lsc_vd
lsc_vd:      dd 0, 0, 0, 0                    ; view-space axis / basis (x, y, z, 0)
    FR_GUARD_END lsc_vd
    FR_GUARD_BEGIN lsc_vu
lsc_vu:      dd 0, 0, 0, 0
    FR_GUARD_END lsc_vu
    FR_GUARD_BEGIN lsc_vv
lsc_vv:      dd 0, 0, 0, 0
    FR_GUARD_END lsc_vv
    FR_GUARD_BEGIN lsc_c1
lsc_c1:      dd 0, 0, 0, 0
    FR_GUARD_END lsc_c1
    FR_GUARD_BEGIN lsc_c2
lsc_c2:      dd 0, 0, 0, 0
    FR_GUARD_END lsc_c2
    FR_GUARD_BEGIN lsc_cvt
lsc_cvt:     times 17 * 4 dd 0                ; hull vertices (view space)
    FR_GUARD_END lsc_cvt
g_lsc_cone:  dd 0                             ; spot lights bounded by the cone this frame
g_lsc_last_k: dd 0
k_rad2deg:   dd 57.29578
             align 4
k_lsc_eps:   dd 0.0001
k_lsc_znear: dd 0.05
k_lsc_m1:    dd -1.0
k_lsc_2:     dd 2.0
    FR_GUARD_BEGIN lsc_xmm
lsc_xmm:     times 24 dd 0
    FR_GUARD_END lsc_xmm
    FR_GUARD_BEGIN lsc_r
lsc_r:       dd 0, 0, 0
    FR_GUARD_END lsc_r
lsc_rad:     dd 0
lsc_tx0:     dd 0
lsc_tx1:     dd 0
lsc_ty0:     dd 0
lsc_ty1:     dd 0
lsc_tw:      dd 0
lsc_th:      dd 0
lsc_zn:      dd 0
lsc_zf:      dd 0
lsc_vy:      dd 0
lsc_e0:      dd 0
lsc_e1:      dd 0
lsc_u0:      dd 0
lsc_u1:      dd 0
lsc_v0:      dd 0
lsc_v1:      dd 0
lsc_tmp:     dd 0
    FR_GUARD_BEGIN lsc_rect
lsc_rect:    dd 0, 0, 0, 0                    ; D3DRECT x1 y1 x2 y2
    FR_GUARD_END lsc_rect
g_lsc_calls: dd 0                             ; light draws this frame
g_lsc_sc:    dd 0                             ; ... evaluated (scissored or full)
g_lsc_cov:   dd 0                             ; sum of screen % covered
g_lsc_last_n: dd 0
g_lsc_last_c: dd 0
g_lsc_active: db 0
ALIGN 4

; ---------------------------------------------------------------------------
