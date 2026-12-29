; CPU OCCLUSION BUFFER (measurement; FULL stats + BACK+R3): src/occ.c.
; BSP1 opaque draws (CALL 0x7A2F0 @0x78654) are rasterized into a 256x144 depth
; buffer; the later env passes (other 0x7A2F0 sites) and the object spheres are
; tested against it. Nothing is culled yet.
; ---------------------------------------------------------------------------
OCC_ZB_BYTES equ 256 * 144 * 2
occ_active:                                   ; -> ZF=0 when culling may run this window
    cmp     byte [0x2D2B80], 0                ; BSP1 enabled this window (ZF=1, EAX kept, when not)
    jne     .pre
    ret
.pre:
    push    eax
    xor     eax, eax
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
    cmp     byte [g_occ_early], 0
    je 0x0542F0
    mov     byte [g_occ_early], 0
    ret
g_occ_early: db 0
; CALL 0x7AA10 @0x8012C (rasterizer_window_begin dynamic VB/IB counter reset):
; skipped when gm_wb already ran it before pre-GM_WB occ_fhook for this window (#1171)
dynbuf_reset_hook:
    cmp     byte [g_dynbuf_early], 0
    je      0x07AA10
    mov     byte [g_dynbuf_early], 0
    ret
g_dynbuf_early: db 0
g_occ_prewb:    db 0
; governor M0  meter cross-check, TELEM only and only with OCC_t0d_on bit 64 (src/dev/t0d.c T_M block): the wall-clock
; span of occ_fhook (minus Halo's own 0x542F0 collection), occ_cull and occ_pub's restore, to check the per-frame culler
; meter pf_us[PQ_CULL] (pf_cull_cyc()) against. Release / playtest: nothing.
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
; run the level-triangle cull. governor M0 (design r1 Â§3, ): the shared core plus a depth source -
;   occ_collect    shared core: undo, Halo's BSP1 surface collection (0x542F0, moved here in ), pools, the camera
;                  and the buffer clear (occ_frame)
;   occ_depth      the window's depth source -> occ_zb + hi-Z: the CPU raster (occ_src_cpu) or, from M1, the GPU
;                  micro-frame (occ_src_gpu); the governor's gov_occ_path picks (M0: always CPU, nothing writes it)
;   occ_finish     shared tests that run now: the level-triangle cull of BSP1 (cull_early)
; Everything downstream of occ_zb (object / part / decal / light / shadow / particle tests, sky rects, occ_cull) is one
; code path for both sources.
occ_fhook:
    pushad
    M0_SPAN_BEGIN
    call    occ_collect
    jz      .x                                ; no usable camera / buffer this window
    call    occ_depth
    call    occ_finish
.x: M0_SPAN_END 0
    popad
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
    call    occ_xsave
    call    OCC_occ_mem_prep                  ; #1206 Slice 3: acquire/refresh culler contracts via src/memory.c
    call    occ_xrest
    test    eax, eax
    jz      .x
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
%ifdef TELEM
    DETONLY call occ_xsave                    ; (the VERIFY mode is a --det-ctr build's, #796)
    DETONLY call OCC_hyb_verify               ; VERIFY mode (hyb_on 1): GPU vs CPU per texel
    DETONLY call occ_xrest
%endif
    ret
%endif
    call    occ_src_gpu
    jz      occ_src_cpu                       ; GPU depth not ready: the CPU raster now, same window (r1 Â§4.5)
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
    call    occ_xsave
    push    ecx                               ; shader
    push    dword [esp + 52]                  ; desc, count, first, id (each push moves esp by 4)
    push    dword [esp + 52]
    push    dword [esp + 52]
    push    dword [esp + 52]
    call    OCC_occ_cb_c                      ; (src/occ_cull.c, #606 O3)
    add     esp, 20
    call    occ_xrest
    popad
    ret     0x10
; slot_idx: ECX = list id, EAX = first -> EBX = slot entry, ECX = index pointer, ZF=1 on failure
; (id -1 or no dynamic IB); EAX / EDX clobbered. The o2_bsp1 / o2_sub / o3_sub copy of the
; computation occ_cb_c now does in C.
slot_idx:
    cmp     ecx, -1
    je      .f
    imul    ecx, ecx, 12
    lea     ebx, [ecx + 0x27CBA8]             ; slot entry
    mov     ecx, [ebx]
    add     ecx, eax
    imul    ecx, ecx, 6
    mov     edx, [0x27FBB0]
    test    edx, edx
    jz      .f
    add     ecx, [edx + 4]
    test    edx, edx                          ; ZF=0 (the IB is there, whatever ECX came to)
    ret
.f: xor     edx, edx                          ; ZF=1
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
    M0_SPAN_BEGIN
    call    occ_xsave
    call    OCC_occ_restore                   ; Halo's index lists back as they were
%ifdef TELEM
    call    occ_xrest                         ; (the span's end calls C with its own xmm save)
    M0_SPAN_END 2
    call    occ_xsave
%endif
    call    OCC_occ_publish
    call    OCC_occ_pub_tail_c                ; #1206: occ_valid=0, g_oc_sum/g_oc_n, g_occ_mm_l
    call    occ_xrest
    mov     byte [g_occ_early], 0
    popad
    ret
; P2a: switch_bsp success tail, every flavour. Preserve the displaced store and all caller state.
seam_bsp_stub:
    mov     [0x2E36BF], al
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
    cmp     dword [OCC_occ_valid], 0          ; did the early pass see this range?
    je 0x07A2F0
    pushad
    mov     ebp, eax
    mov     ecx, [esp + 36]
    mov     eax, [esp + 40]
    call    slot_idx
    jz      .x
    call    occ_xsave
    push    ebp
    push    ecx
    call    OCC_occ_bsp1_check
    add     esp, 8
    call    occ_xrest
.x: popad
    jmp     o2_sub                            ; BSP1 culled too

; o2_sub : CALL 0x7A2F0 (two-stream env draw, stdcall (id, first, vb0, vb1),
; EAX = triangles, index = IB + (slot[id].base + first) * 6). A draw of exactly an early-
; culled range is redirected to its compact copy: slot base temporarily = (copy - IB) / 6 -
; first (occ_cull_early aligned the copies), EAX = visible count; nothing visible = skipped.
o2_sub:
    cmp     dword [OCC_occ_early], 0
    je 0x07A2F0
    cmp     dword [OCC_occ_valid], 0
    je 0x07A2F0
    pushad
    mov     ebp, eax
    mov     ecx, [esp + 36]                   ; id
    mov     eax, [esp + 40]                   ; first
    call    slot_idx                          ; EBX = slot entry, ECX = index pointer
    jz      .o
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
    ret     0x10
.sk:popad                                     ; every triangle hidden: no draw
    ret     0x10
.o: popad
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
    mov     ecx, [esp + 36]                   ; id
    mov     eax, [esp + 40]                   ; first
    call    slot_idx                          ; EBX = slot entry, ECX = index pointer
    jz      .o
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
    cmp     byte [OCC_shb_walk], 2
    jae shb_t_setup
    cmp     dword [OCC_occ_valid], 0
    jne     .go
    cmp     dword [OCC_gov_shd_lv], 0         ; governor shadow LOD (governor lever 6 with gov_shd_en): runs with the culler off too
    je shb_t_setup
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
    je shb_t_setup
    cmp     dword [shd_pre_r], 1
    jne     .lod
    inc     dword [OCC_occ_st + 84]           ; (shdocc)
.lod:xor    eax, eax
    ret     0x10
; OBJECTS FRONT TO BACK. CALL 0x52D50 @0x5A824 = 0x5A7B0's second collection
; (the first group's count is already in [0x2D1FD8]); CALL 0x5A7B0 @0x5B775 (render_objects
; builds its list) -> then occ_obj_sort sorts each group by view depth. PERF OPTS on and
; BACK+R3 mode 1 or 2 (mode 0 = all occlusion work off, for A/B).
obj_grp:
    push    eax
    movsx   eax, word [0x2D1FD8]
    mov     [g_obj_n1], eax
    pop     eax
    jmp     0x052D50
obj_sortw:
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
    ret
; fx_wrap : CALL 0x66510 @0x5E32E (one sorted transparent entry; fastcall
; ECX = entry, DL = 0, no stack args). Measures how many entries have their reference point
; hidden (occ_fx); BACK+L3 toggles g_fx_exp = skip those (EXPERIMENT, not conservative).
fx_wrap:
    cmp     dword [OCC_occ_valid], 0
    je 0x066510
    pushad
    call    occ_xsave
    push    ecx
    call    OCC_occ_fx
    add     esp, 4
    call    occ_xrest
    mov     [fx_res], eax
    popad
    cmp     dword [fx_res], 0
    je 0x066510
    cmp     dword [fx_res], 2                 ; 2 = exact sphere hidden
    jne     .pt
    cmp     byte [g_fx_exp], 0                ; mode 0 = off
    je 0x066510
    ret
.pt:cmp     byte [g_fx_exp], 2                ; 1 = point only: skipped in mode 2 (experiment)
    jne 0x066510
    ret
; fx_sub : CALL 0x6EFC0 @0xA2509 (queue a model's transparent part; stdcall 8,
; EAX input kept, returns the new entry or 0): remember the part's world sphere for that entry.
; SEAM on -> seam_rec_tr records the part (transparent silhouettes; ctx, part, shader, in_obj | fp_src << 8).
fx_sub:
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
    ret 0x20


; dec_wrap : CALL DrawVertices 0x184230 @0x7C1BE (stdcall 3: type, first, count;
; ESI = decal datum): hidden or stacked decals are not drawn. BACK+R3 mode >= 1 (occlusion on).
; ptl_s0 : CALL 0x59550 (append one particle sprite to a batch; thiscall, AX/CX inputs,
; callee pops its args; arg1 = batch). site 0 (particles_render 0x5A35B): world sphere
; tested BEFORE the call; hidden -> not called at all (ret 36 = the 9 args it pops). Args at entry: +0xC world position ptr, +0x18 size;
; the caller's radius local is at [entry esp + 4 + 36 + 0x30].
ptl_s0:
    cmp     dword [OCC_occ_valid], 0
    je 0x059550
    cmp     byte [g_occ_on], 0
    je 0x059550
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
    je 0x059550
.k:
    ret     36
ALIGN 4
ptl_pre_r:   dd 0


; flags 1 = occlusion test (BACK+R3 on), 2 = stacking limit (PERF OPTS on, no buffer needed)
dec_wrap:
    pushad
    xor     ebx, ebx
    cmp     byte [g_occ_on], 0
    je      .m1
    or      bl, 1
.m1:cmp     byte [g_popts_on], 0              ; governor stacking limit = ADAPTIVE QUALITY
    je      .m2
    or      bl, 2
.m2:test    ebx, ebx
    jz      .stock                            ; neither: the stock draw, registers and ZF as at entry
    call    occ_xsave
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
    je 0x184230
    ret     12
.stock:
    popad
    jmp     0x184230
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
    call    ip_mark                           ; governor render list entry -> interpolation 'seen' table
    cmp     dword [OCC_occ_valid], 0
    je obj_draw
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
    je obj_draw
    cmp     dword [obj_res], 1
    jne     .pt
    ret     4                                 ; hidden: not drawn
.pt:cmp     byte [g_occ_on], 2                ; BACK+R3 mode 1: whole-object culling only
    jb obj_draw
    cmp     byte [g_lsc_active], 0            ; (never over another scissor)
    jne obj_draw
    pushad
    mov     eax, 1
    mov     edx, obj_rc
    call    scis_n
    popad
    push    dword [esp + 4]                   ; the stock draw with per-part culling (obj_draw)
    call    obj_draw
    pushad
    xor     eax, eax                          ; back to the viewport
    call    scis_n
    popad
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
    push    eax
    mov     eax, [esp + 16]
    mov     [g_mdl_ctx], eax
    pop     eax
    jmp     0x0A2380

; fp_wpn / fp_arm (docs/modules/geaa.md): Halo's two first-person model calls CALL 0xA26B0 (render_model: EAX
; model datum, ECX the node matrices, 11 stack arguments, ret 0x2C) @0xD8DFA (weapon) / @0xD8E6C (arms). SEAM off: the original call
; (one compare). On: g_fp_src = 1 / 2 while render_model runs (part_wrap's FP branch records its parts), the 11 arguments forwarded,
; EAX / ECX and the return value untouched.
fp_wpn:
    cmp     byte [OCC_g_seam_on], 0
    je 0x0A26B0
    mov     byte [g_fp_src], 1
    jmp     fp_fwd
fp_arm:
    cmp     byte [OCC_g_seam_on], 0
    je 0x0A26B0
    mov     byte [g_fp_src], 2
fp_fwd:
%rep 11
    push    dword [esp + 44]                  ; arg 11 .. arg 1 (each push moves esp by 4)
%endrep
    call    0x0A26B0                          ; (ret 0x2C pops the copies)
    mov     byte [g_fp_src], 0
    ret     0x2C

; part_wrap : CALL 0x70110 @0xA25EF (one opaque model part; stdcall 7, arg 3 =
; part + 0x44). Hidden world sphere of the part -> not drawn (ret 0x1C). BACK+R3 mode 2.
part_wrap:
    cmp     byte [g_in_obj], 0
    jne     .obj
    cmp     byte [g_fp_src], 0                ; inside Halo's first-person model call (fp_wpn / fp_arm, SEAM on only):
    je 0x070110        ; record the part for SEAM (no culling, no scenery capture), then draw it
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
    jmp     0x070110
.obj:
    cmp     dword [OCC_occ_valid], 0
    jne     .eligible
    cmp     byte [OCC_g_seam_on], 0       ; option (ii): capture with the culler off too
    je 0x070110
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
    cmp     byte [st_lv], 2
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
%ifdef DETCTR
    cmp     dword [OCC_ea_cur], 0             ; (ea_skin, --det-ctr): occ_scen_part chose this part for hardware edge AA
    jne     .ea
%endif
    jmp     0x070110
.hidden:
    ret     0x1C
%ifdef DETCTR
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
obj_rc:      dd 0, 0, 0, 0                    ; visible-part rect (D3DRECT)
obj_res:     dd 0
g_occ_mm_l   equ OCC_g_occ_mm_l               ; (src/occ.c occ_pub_tail_c)
g_oc_sum     equ OCC_g_oc_sum                 ; (src/occ.c; 61_stats.asm reads)
g_oc_n       equ OCC_g_oc_n                   ; (src/occ.c; 61_stats.asm reads)
g_occ_on     equ OCC_g_occ_on                 ; 0 off, 1 cull, 2 cull + partial scissor (occ_cull.c occ_on_tick)
             align 4
; occ_xmm is virtual-only BSS in 61_stats.asm (asm_bss_start)
rd_any:
    cmp     byte [g_lgt_cur], 0
    je o3_sub
    jmp     lgt_rdraw                         ; light-only receiver clip (43_lights)
; sphere_scissor: ESI = centre (3 floats), EAX = radius bits. Sets the D3D
ALIGN 4

; ---------------------------------------------------------------------------
