; A1: scissor the dynamic light passes. dynamic lights 0x93C00 and
; specular lights 0x93DD0 call 0x544D0 / 0x547A0 (stdcall 4: light, radius,
; ..; EBX = sphere centre) which collect + draw the BSP surfaces inside that
; sphere over whole triangles. The scissor = the sphere's projected screen box
; (rasterizer camera + frustum corners from the window params), so pixels
; outside the light's sphere are never touched.
; ---------------------------------------------------------------------------
POPT_LSC    equ 0x02
POPT_CONE   equ 0x10                          ; spot lights bounded by their cone
                                              ; Bit 0x20 is unused
POPT_LTRI   equ 0x40                          ; light receivers triangle-clipped
POPT_GOV    equ 0x80                          ; frame-rate governor (radius; no spec skip)
%define LIGHT_TAB         0x2FCF64            ; rendered lights: +0 tag data, +4 pos, +0x10 dir,
%define LIGHT_TAB_N       0x2FCF60            ;  +0x1C up, +0x28 colour, +0x34 radius (0x38 each)
%define D3D_SetScissors   0x181D50            ; stdcall(count, exclusive, rects)
%define CAM_POS           0x2FC6C8            ; window params: rasterizer camera
%define CAM_FWD           0x2FC6D4
%define CAM_UP            0x2FC6E0
%define CAM_MIRROR        0x2FC6EC
%define FR_VERTS          0x2FC7FC            ; frustum world_vertices[5]
%define D3D_DEV_PTR       0x192390
lsc_544d0:
    HOOK_ENTER lsc_544d0
    push    dword 0x0544D0
    HOOK_EXIT lsc_544d0
    jmp     lsc_common
lsc_547a0:
    HOOK_ENTER lsc_547a0
    push    dword 0x0547A0
    HOOK_EXIT lsc_547a0
lsc_common:                                   ; [esp] target, [esp+4] ret, args
    test    byte [g_popts_eff], POPT_LSC
    jnz     .on
    cmp     dword [OCC_occ_valid], 0          ; culling without PERF OPTS: hidden
    jne     .oc0                              ; light -> skipped, else stock
    ret                                       ; -> target, untouched
.oc0:pushad
    call    occ_xsave
    push    dword [esp + 44]                  ; radius
    push    ebx                               ; centre
    call    OCC_occ_light
    add     esp, 8
    call    occ_xrest
    test    eax, eax
    jz      .oc1
    popad
    add     esp, 4                            ; drop target
    ret     16
.oc1:popad
    ret                                       ; -> target
.on:pushad
    xor     ecx, ecx                          ; arg1 = rendered light index
    test    byte [g_popts_eff], POPT_CONE     ; (0x2FCF64 table, 0x38 each, filled by
    jz      .nc                               ; 0x92890; 0x77A70 sets the pass up from it)
    mov     eax, [esp + 40]
    cmp     eax, 0x80
    jae     .nc
    cmp     eax, [LIGHT_TAB_N]
    jae     .nc
    imul    ecx, eax, 0x38
    add     ecx, LIGHT_TAB
.nc:mov     [lsc_cone_e], ecx                 ; 0 = sphere only
    mov     byte [lsc_omni], 1                ; omni (no spot / hemi tag)
    test    ecx, ecx
    jz      .o1
    mov     edx, [ecx]
    test    edx, edx
    jz      .o1
    movss   xmm0, [edx + 0x14]
    comiss  xmm0, [k_hemi_max]
    ja      .o1
    mov     byte [lsc_omni], 0
    ; governor a spot light (flashlight, vehicle headlights) with the camera inside its sphere or
    ; within 6 units of its origin fills the screen: draw it fully stock (no scissor / cone /
    ; triangle clip / culling / governor) - HW governor our path lost the centre beam / hard-cut it
    ; (apex at the eye) and cost up to 2.5 ms CPU per frame for the own flashlight
    cmp     byte [g_lgt_nst], 0
    je      .o1
    movss   xmm0, [ebx]
    subss   xmm0, [CAM_POS]
    mulss   xmm0, xmm0
    movss   xmm1, [ebx + 4]
    subss   xmm1, [CAM_POS + 4]
    mulss   xmm1, xmm1
    addss   xmm0, xmm1
    movss   xmm1, [ebx + 8]
    subss   xmm1, [CAM_POS + 8]
    mulss   xmm1, xmm1
    addss   xmm0, xmm1
    movss   xmm1, [esp + 44]                  ; radius
    mulss   xmm1, xmm1
    comiss  xmm0, xmm1
    jb      .stk
    movss   xmm0, [ecx + 4]                   ; light origin (rendered-light entry)
    subss   xmm0, [CAM_POS]
    mulss   xmm0, xmm0
    movss   xmm1, [ecx + 8]
    subss   xmm1, [CAM_POS + 4]
    mulss   xmm1, xmm1
    addss   xmm0, xmm1
    movss   xmm1, [ecx + 12]
    subss   xmm1, [CAM_POS + 8]
    mulss   xmm1, xmm1
    addss   xmm0, xmm1
    comiss  xmm0, [k_lgt_near2]
    jae     .o1
.stk:inc    dword [g_lgt_near]
    popad
    ret                                       ; -> target, untouched
.o1:                                          ; (the governor's omni specular skip, GL_SPEC, is gone:
                                              ;  specular passes are always drawn; the radius scaling below stays)
.o0:mov     dword [lsc_rent], 0               ; governor shrinks OMNI lights for
    cmp     dword [g_gov_lv], 0               ; real: sphere arg2 and the rendered-light radius
    je      .o4                               ; (+0x34: 0x77A70 falloff 0.5/r), restored after
    cmp     byte [lsc_omni], 0
    je      .o4
    movss   xmm0, [esp + 44]
    mulss   xmm0, [g_gov_rs]
    movss   [esp + 44], xmm0
    mov     eax, [esp + 40]
    cmp     eax, 0x80
    jae     .o4
    cmp     eax, [LIGHT_TAB_N]
    jae     .o4
    imul    eax, eax, 0x38
    add     eax, LIGHT_TAB
    mov     [lsc_rent], eax
    mov     edx, [eax + 0x34]
    mov     [lsc_rsave], edx
    movss   xmm0, [eax + 0x34]
    mulss   xmm0, [g_gov_rs]
    movss   [eax + 0x34], xmm0
.o4:
    test    ecx, ecx                          ; count "no light entry"
    jnz     .ne
    test    byte [g_popts_eff], POPT_CONE
    jz      .ne
.ne:
    cmp     dword [OCC_occ_valid], 0          ; light sphere hidden -> skip
    je      .oc
    call    occ_xsave
    push    dword [esp + 44]
    push    ebx
    call    OCC_occ_light                     ; (occ_sphere + recently-visible skip)
    add     esp, 8
    call    occ_xrest
    test    eax, eax
    jz      .oc
    mov     eax, [lsc_rent]                   ; (governor radius back)
    test    eax, eax
    jz      .oz
    mov     edx, [lsc_rsave]
    mov     [eax + 0x34], edx
.oz:popad
    add     esp, 4
    ret     16
.oc:mov     esi, ebx                          ; sphere centre
    mov     eax, [esp + 44]                   ; arg2 = radius (float bits)
    mov     [lsc_lc], esi                     ; for the per-draw clip volume
    mov     [lsc_lr], eax
    mov     edx, [g_lsc_cone]
    mov     [lsc_ck0], edx
    call    sphere_scissor
    ; : the radius lever's only target is the OMNI lights (a spot light - flashlight, headlights - never
    ; scales): count the omni passes that are drawn and the screen area (scissor rect, 1024 = the viewport) of omni and
    ; of spot passes - gov.c needs the omni SHARE of the light cost before the radius goes first
    mov     eax, 1024
    cmp     byte [g_lsc_active], 0
    je      .ar
    mov     eax, [lsc_rect + 8]
    sub     eax, [lsc_rect]
    mov     edx, [lsc_rect + 12]
    sub     edx, [lsc_rect + 4]
    imul    eax, edx
    shr     eax, 10                           ; pixels / 1024 (a 720p viewport = 900)
    cmp     eax, 1024
    jbe     .ar
    mov     eax, 1024
.ar:cmp     byte [lsc_omni], 0
    je      .as
    inc     dword [OCC_gov_omni]
    add     [OCC_gov_oarea], eax
    jmp     .ad
.as:add     [OCC_gov_sarea], eax
.ad:mov     byte [lsc_tcur], 0                ; the light rect, put back after a
    mov     al, [g_lsc_active]                ; draw with its own triangle rect
    mov     [lsc_vact], al
    movups  xmm0, [lsc_rect]
    movups  [lsc_vrect], xmm0
    test    byte [g_popts_eff], POPT_LTRI
    jz      .nt
    cmp     byte [g_lgt_live], 0
    je      .nt
    call    lgt_volume
.nt:popad
    push    dword [esp + 20]                  ; copy the 4 args
    push    dword [esp + 20]
    push    dword [esp + 20]
    push    dword [esp + 20]
    call    [esp + 16]                        ; target (stdcall, ret 0x10)
    mov     byte [g_lgt_cur], 0
    push    eax                               ; entry radius back
    mov     eax, [lsc_rent]
    test    eax, eax
    jz      .r0
    push    edx
    mov     edx, [lsc_rsave]
    mov     [eax + 0x34], edx
    pop     edx
.r0:pop     eax
    pushad
    cmp     byte [g_lsc_active], 0
    je      .n
    mov     byte [g_lsc_active], 0
    xor     eax, eax                          ; back to the viewport (scis_n
    call    scis_n                            ; also clears multi-rect windows)
.n: popad
    add     esp, 4                            ; drop target
    ret     16
; lgt_rdraw: a receiver draw
; (0x7A3D0 args) of a scissored light (g_lgt_cur = 1; rd_any jumps here) -> per-draw triangle rect inside the light's
; clip volume (lgt_volume), or skipped when none of its triangles is inside. Falls back to the light rect
; (lsc_vrect) when CPU-bound / over the clip budget / a big or unreadable list.
lgt_rdraw:
    HOOK_ENTER lgt_rdraw
    pushad                                    ; bypasses must restore the previous receiver's triangle scissor too
    cmp     byte [g_cpu_bound], 0             ; CPU-bound / over the clip
    jne     .no                               ; budget this frame -> volume rect, then draw
    mov     eax, [g_clip_frame]
    cmp     eax, [gov_clip_budget]
    jae     .no
    mov     eax, [esp + 28]                   ; original EAX = triangle count; +36 list, +40 first, +44 vb desc
    mov     [lsc_tn], eax
    cmp     eax, LSC_TMAX
    ja      .no                               ; big list: keep the volume scissor
    test    eax, eax
    jle     .no
    mov     ecx, [esp + 36]
    cmp     ecx, -1
    je      .no
    imul    ecx, ecx, 12
    mov     ecx, [0x27CBA8 + ecx]
    add     ecx, [esp + 40]
    imul    ecx, ecx, 6
    mov     edx, [0x27FBB0]                   ; the BSP index buffer 0x7A3D0
    test    edx, edx                          ; sets (SetIndices -> 0x18F17C = its Data):
    jz      .no                               ; [0x18F17C] here is still the previous draw's
    add     ecx, [edx + 4]
    mov     [lsc_tidx], ecx
    mov     edx, [esp + 44]
    test    edx, edx
    jz      .no
    movsx   eax, word [edx]                   ; vertex type -> stride (0x1E0AB4)
    cmp     eax, 11
    ja      .no
    movsx   eax, word [0x1E0AB4 + eax*2]
    cmp     eax, 12
    jb      .no
    mov     [lsc_tstr], eax
    mov     edx, [edx + 0x10]                 ; D3D vertex buffer
    test    edx, edx
    jz      .no
    mov     edx, [edx + 4]                    ; Data (physical) -> cached view
    test    edx, edx
    jz      .no
    or      edx, 0x80000000
    mov     [lsc_tvb], edx
    mov     esi, lsc_lst                      ; light volume (lgt_volume)
    mov     byte [lsc_tskip], 0
    mov     al, [g_lsc_active]
    mov     [lsc_oact], al
    mov     byte [g_lsc_active], 0
    mov     byte [lsc_box], 4
    RT_RDTSC                                  ; CPU cost of the clip
    mov     [lsc_t0], eax
    call    sphere_scissor
    RT_RDTSC
    sub     eax, [lsc_t0]
    add     [g_clip_frame], eax               ;
    add     [g_lgt_tcyc], eax
    mov     byte [lsc_box], 0
    cmp     byte [lsc_tskip], 0
    jne     .sk
    cmp     byte [g_lsc_active], 0            ; triangle rect set: it is current now
    je      .nr
    mov     byte [lsc_tcur], 1
    jmp     .ok
.nr:mov     al, [lsc_oact]
    mov     [g_lsc_active], al                ; none (around the camera / whole view)
.no:cmp     byte [lsc_tcur], 0                ; a previous draw's triangle rect is current:
    je      .ok                               ; back to the volume rect (or none)
    mov     byte [lsc_tcur], 0
    cmp     byte [lsc_vact], 0
    je      .nv
    mov     eax, 1
    mov     edx, lsc_vrect
    call    scis_n
    mov     byte [g_lsc_active], 1
    jmp     .ok
.nv:xor     eax, eax
    call    scis_n
    mov     byte [g_lsc_active], 0
.ok:popad
    HOOK_EXIT lgt_rdraw
    jmp     o3_sub
.sk:mov     al, [lsc_oact]
    mov     [g_lsc_active], al
    inc     dword [g_lgt_skipd]
    inc     dword [g_lgt_tn]                  ; (a 0% draw for the stats)
    popad                                     ; nothing of these triangles is inside the
    HOOK_EXIT lgt_rdraw
    ret     0xC                               ; volume: no pixel would change -> skip
; lgt_volume : clip volume for the light's receiver draws (lsc_box 4):
; cone-bounded spot -> box along its axis d (u, v lateral +-R sin, axial 0..R);
; else the sphere's cube (world axes, +-radius). g_lgt_cur = 1 while it draws.
lgt_volume:
    mov     eax, [g_lsc_cone]
    cmp     eax, [lsc_ck0]
    je      .om
    mov     edx, [lsc_cone_e]
    test    edx, edx
    jz      .om
    movups  xmm0, [lsc_cu]
    movups  [lsc_lst + 0x10], xmm0
    movups  xmm0, [lsc_cv]
    movups  [lsc_lst + 0x1C], xmm0
    movups  xmm0, [edx + 0x10]                ; d
    movups  [lsc_lst + 0x28], xmm0
    movups  xmm0, [edx + 4]                   ; apex
    movups  [lsc_lst + 0x34], xmm0
    movss   xmm0, [edx + 0x34]                ; R
    movss   xmm1, xmm0
    mulss   xmm1, [lsc_csin]
    mulss   xmm1, [k_lgt_m]                   ; lateral
    mulss   xmm0, [k_lgt_m]                   ; axial far
    movss   xmm2, xmm0
    mulss   xmm2, [k_lgt_back]                ; axial near (a little behind the apex)
    jmp     .tb
.om:mov     esi, [lsc_lc]
    test    esi, esi
    jz      .x
    mov     eax, [esi]
    mov     [lsc_lst + 0x34], eax
    mov     eax, [esi + 4]
    mov     [lsc_lst + 0x38], eax
    mov     eax, [esi + 8]
    mov     [lsc_lst + 0x3C], eax
    mov     esi, k_lgt_axes
    mov     edi, lsc_lst + 0x10
    mov     ecx, 9
    rep     movsd
    movss   xmm1, [lsc_lr]
    mulss   xmm1, [k_lgt_m]
    movss   xmm0, xmm1
    movss   xmm2, xmm1
.tb:comiss  xmm1, [k_lsc_eps]                 ; (NaN / degenerate: no clip)
    jb      .x
    comiss  xmm0, [k_lsc_eps]
    jb      .x
    movss   [lsc_ltab + 8], xmm1              ; a <= L
    movss   [lsc_ltab + 20], xmm1             ; a >= -L
    movss   [lsc_ltab + 32], xmm1
    movss   [lsc_ltab + 44], xmm1
    movss   [lsc_ltab + 56], xmm2             ; c >= -near
    movss   [lsc_ltab + 68], xmm0             ; c <= far
    mov     dword [lsc_lst + 0x40], 0x3F800000 ; offsets absolute (r = 1)
    mov     byte [g_lgt_cur], 1
.x: ret
; scis_n : EAX = rect count (0 = viewport), EDX = rects. After a
; multi-rect scissor (the sky bands), the 8 hardware windows are rewritten (unused ones = the
; 1-px (0,0) window they hold by default) so no stale window widens a later one.
; (callers are the light / sky scissor paths only - no shadow path is left)
scis_n:
    pushad
    cmp     byte [lsc_mused], 0
    jne     .cl
    push    edx
    push    0
    push    eax
    call    D3D_SetScissors
    popad
    ret
.cl:mov     byte [lsc_mused], 0
    test    eax, eax
    jnz     .c1
    mov     ebx, [D3D_DEV_PTR]                ; viewport rect
    mov     ecx, [ebx + 0xB00]
    mov     [lsc_sbuf], ecx
    add     ecx, [ebx + 0xB08]
    mov     [lsc_sbuf + 8], ecx
    mov     ecx, [ebx + 0xB04]
    mov     [lsc_sbuf + 4], ecx
    add     ecx, [ebx + 0xB0C]
    mov     [lsc_sbuf + 12], ecx
    mov     ecx, 1
    jmp     .fl
.c1:mov     esi, edx
    mov     edi, lsc_sbuf
    mov     ecx, eax
    shl     ecx, 2
    rep     movsd
    mov     ecx, eax
.fl:cmp     ecx, 8
    jae     .go
    mov     edx, ecx
    shl     edx, 4
    mov     dword [lsc_sbuf + edx], 0
    mov     dword [lsc_sbuf + edx + 4], 0
    mov     dword [lsc_sbuf + edx + 8], 1
    mov     dword [lsc_sbuf + edx + 12], 1
    inc     ecx
    jmp     .fl
.go:push    lsc_sbuf
    push    0
    push    8
    call    D3D_SetScissors
    popad
    ret

; ---------------------------------------------------------------------------
