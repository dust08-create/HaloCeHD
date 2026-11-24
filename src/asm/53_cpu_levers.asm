; ---------------------------------------------------------------------------
; governor CPU STAGE levers (gov.c gov_cs_*): PARTICLE THINNING. Both particle_new (0x10E8B0, EDI = create params,
; one particle; callers ignore the result) call sites go through ptl_new_wrap; at gov_cs_ptl 1..4 a deterministic
; pattern keeps 3/4, 1/2, 1/3, 1/4 of the new particles (skipped = as if the particle array were full: EAX = -1).
; ---------------------------------------------------------------------------
ptl_new_wrap:
    HOOK_ENTER ptl_new_wrap
    cmp     dword [OCC_gov_cs_ptl], 0
    HOOK_TAILCC e, 0x10E8B0, ptl_new_wrap
    push    edx
    inc     dword [ptl_ctr]
    mov     edx, [ptl_ctr]
    cmp     dword [OCC_gov_cs_ptl], 2
    jb      .l1
    je      .l2
    cmp     dword [OCC_gov_cs_ptl], 3
    je      .l3
    test    edx, 3                            ; 4: 1 in 4
    jz      .keep
    jmp     .skip
.l1:and     edx, 3                            ; 1: 3 in 4
    cmp     edx, 3
    jne     .keep
    jmp     .skip
.l2:test    edx, 1                            ; 2: 1 in 2
    jz      .keep
    jmp     .skip
.l3:inc     dword [ptl_c3]                    ; 3: 1 in 3
    cmp     dword [ptl_c3], 3
    jb      .skip
    mov     dword [ptl_c3], 0
.keep:
    pop     edx
    HOOK_EXIT ptl_new_wrap
    jmp     0x10E8B0
.skip:
    pop     edx
    inc     dword [ptl_skipped]
    or      eax, -1
    HOOK_EXIT ptl_new_wrap
    ret
ptl_ctr:        dd 0
ptl_c3:         dd 0
ptl_skipped:    dd 0
; ---------------------------------------------------------------------------
; governor OBJECT DETAIL (governor lever 6, ADAPTIVE QUALITY): both render_model (0xA26B0) calls of the object draw
; (0x5B3AC, 0x5B420) pass the object's on-screen size (arg 1) through x gov_lod_k (1 / .8 / .64 / .5 / .4): render_model
; picks the model's LOD from that size against the model's cutoffs (lower LODs sooner) and skips an object under its
; smallest cutoff unless forced (flag 2 at the 2nd site). First person, sky, menu models: other call sites, untouched.
; EAX / ECX / EDX are arguments here: only the x87 stack is used (one slot, balanced).
; ---------------------------------------------------------------------------
rm_lod_wrap:
    HOOK_ENTER rm_lod_wrap
    cmp     dword [OCC_gov_lod_k], 0x3F800000
    HOOK_TAILCC e, 0x0A26B0, rm_lod_wrap
    fld     dword [esp + 4]
    fmul    dword [OCC_gov_lod_k]
    fstp    dword [esp + 4]
    HOOK_EXIT rm_lod_wrap
    jmp     0x0A26B0
; ---------------------------------------------------------------------------
; governor PUSH-BUFFER INDEX CACHE (JUMP replay; occ.c): DrawIndexedVertices (0x1842D0, stdcall type, count, indices)
; entry. OCC_pbj_pick returns a JUMP dword to a free recorded copy of the draw's index stream (static tag data) or 0
; (stock copy). Hit: the stock draw minus the index copy - PrepareForDraw, dirty bit 0x800, BEGIN(type) / JUMP copy /
; END, push pointer, then OCC_pbj_commit points the copy's end JUMP at the END (the return point), the kick-off
; check, dirty bits cleared - the stock prologue / epilogue around its copy loop. Mode 5 (staged GPU test): JUMP to an
; empty copy (its end JUMP comes straight back), then the stock draw.
; ---------------------------------------------------------------------------
div_hook:
    HOOK_ENTER div_hook
    cmp     dword [OCC_pbc_on], 0
    je      .stock
    cmp     dword [OCC_pbc_pool], 0
    jne     .look
    cmp     byte [pbc_alloc_failed], 0
    jne     .stock
    pushad
    push    0x404                             ; PAGE_READWRITE | PAGE_WRITECOMBINE (the GPU reads it like the push buffer)
    push    0x1000
    push    0x03FFAFFF                        ; BELOW 64 MB - the push-buffer DMA object is 64 MB (KickOff masks PUT
                                              ; with 0x3FFFFFF); pool landed at 0x85135000 (phys 81 MB on this
                                              ; 128 MB box) -> a jump beyond the DMA limit = hard lock
    push    0
    push    PBC_POOL_BYTES
    FR_KCALL call, ptr_MmAllocateContiguous, fr_contig_alloc
    mov     [OCC_pbc_pool], eax
    mov     dword [OCC_pbc_pool_sz], PBC_POOL_BYTES
    test    eax, eax
    jnz     .al
    mov     byte [pbc_alloc_failed], 1
.al:popad
    cmp     dword [OCC_pbc_pool], 0
    je      .stock
.look:
    pushad                                    ; (pbj_pick is general-regs-only C: no x87 / MMX / SSE state to save -
                                              ;  HW occ_xsave + xrest were 1.1% of all CPU work here)
    push    dword [esp + 32 + 12]             ; indices
    push    dword [esp + 32 + 4 + 8]          ; count
    call    OCC_pbj_pick
    add     esp, 8
    mov     [pbc_call], eax
    popad
    cmp     dword [pbc_call], 0
    je      .stock
    cmp     dword [OCC_pbc_on], 5
    je      .t5
    push    ebp
    mov     ebp, esp
    push    ebx
    push    esi
    push    edi
    mov     esi, [0x192390]                   ; device
    mov     eax, [esi + 0x478]
    push    eax
    mov     ecx, esi
    call    0x1873A0                          ; PrepareForDraw (ret 4)
    or      dword [esi + 0xC], 0x800
    push    8
    push    esi
    call    0x188680                          ; MakeSpace(device, 8 dwords) -> EAX = write pointer
    mov     ecx, [ebp + 8]                    ; primitive type
    mov     dword [eax], 0x417FC              ; BEGIN
    mov     [eax + 4], ecx
    mov     ecx, [pbc_call]
    mov     [eax + 8], ecx                    ; JUMP to the recorded indices (their end JUMP comes back to +12)
    mov     dword [eax + 12], 0x417FC         ; END
    mov     dword [eax + 16], 0
    lea     ecx, [eax + 12]
    add     eax, 20
    mov     [esi], eax
    push    ecx
    call    OCC_pbj_commit                    ; (integer C: EAX / ECX / EDX)
    add     esp, 4
    test    byte [esi + 0xD], 0x10            ; (stock: dirty 0x1000 -> 0x188230(1))
    jz      .nk
    push    1
    call    0x188230
.nk:and     dword [esi + 0xC], 0xFFFFE7FF
    pop     edi
    pop     esi
    pop     ebx
    mov     esp, ebp
    pop     ebp
    HOOK_EXIT div_hook
    ret     12
.t5:pushad
    mov     esi, [0x192390]
    push    1
    push    esi
    call    0x188680                          ; MakeSpace(device, 1)
    mov     ecx, [pbc_call]
    mov     [eax], ecx                        ; JUMP to an empty copy (-> straight back)
    add     eax, 4
    mov     [esi], eax
    push    eax
    call    OCC_pbj_commit
    add     esp, 4
    popad
.stock:
    push    ebp                               ; displaced: push ebp; mov ebp, esp; sub esp, 8
    mov     ebp, esp
    sub     esp, 8
    HOOK_EXIT div_hook
    jmp     0x1842D6
PBC_POOL_BYTES  equ 0x100000                  ; 1 MB of recorded copies per map (HW b30: 125 streams = 104 KB per copy)
pbc_call:           dd 0
pbc_alloc_failed:   db 0
; D3D's 'GPU read position' when GET is outside the ring (stock: NV_PFIFO_CACHE1_DMA_SUBROUTINE 0x324C & ~1) at
; 0x18804A / 0x18807B / 0x18847F / 0x188539 (20 bytes each -> CALL + NOPs): EAX = ring VA, other registers kept.
pbj_getfix:
    HOOK_ENTER pbj_getfix
    push    ecx
    push    edx
    push    eax
    call    OCC_pbj_gpos_at
    add     esp, 4
    pop     edx
    pop     ecx
    HOOK_EXIT pbj_getfix
    ret
; ---------------------------------------------------------------------------
; governor INDEX COPY PREFETCH: DrawIndexedVertices' 64-byte copy loop (0x184420: prefetchnta +0x40 / +0x60, 8 x movq
; from the index data, 8 x movntq into the push buffer) is bound by the index reads (HW profile: ~90% of its samples
; on the movq loads; ~200 MB/s) - the stock prefetch is one iteration (two 32-byte lines) ahead. Same loop with the
; prefetch g_pf_dist bytes ahead (default 0x180 = 6 iterations; 0x40 = stock). EAX is free in the loop (recomputed
; at 0x184477); ESI / EDI / ECX as stock; exits to 0x184471 like the stock back-edge falling through.
; ---------------------------------------------------------------------------
pf_loop:
    HOOK_ENTER pf_loop
    mov     eax, [g_pf_dist]
.l: prefetchnta [esi + eax]
    prefetchnta [esi + eax + 0x20]
    movq    mm0, [esi]
    movq    mm1, [esi + 8]
    movq    mm2, [esi + 0x10]
    movq    mm3, [esi + 0x18]
    movq    mm4, [esi + 0x20]
    movq    mm5, [esi + 0x28]
    movq    mm6, [esi + 0x30]
    movq    mm7, [esi + 0x38]
    movntq  [edi], mm0
    movntq  [edi + 8], mm1
    movntq  [edi + 0x10], mm2
    movntq  [edi + 0x18], mm3
    movntq  [edi + 0x20], mm4
    movntq  [edi + 0x28], mm5
    movntq  [edi + 0x30], mm6
    movntq  [edi + 0x38], mm7
    add     esi, 0x40
    add     edi, 0x40
    dec     ecx
    jnz     .l
    HOOK_EXIT pf_loop
    jmp     0x184471
g_pf_dist:      dd 0x40                           ; (HW A/B 0x40 / 0x180 / 0x300: no difference - not latency-bound; kept stock)
; ---------------------------------------------------------------------------
; governor NODE-MATRIX SKIP (tick.c): object_update's CALL 0x8DDF0 (stdcall object handle) @0x8FC07 -> nmx_wrap.
; OCC_nmx_pre says whether the call would rewrite the same bits (an object without animation whose inputs and
; outputs are unchanged since its last computation); OCC_nmx_post records the result's checksum. Both are
; general-regs-only C (EAX / ECX / EDX only, no FPU state) - the caller expects those clobbered by the call anyway.
; ---------------------------------------------------------------------------
nmx_wrap:
    HOOK_ENTER nmx_wrap
    push    dword [esp + 4]
    call    OCC_nmx_pre
    add     esp, 4
    test    eax, eax
    jnz     .skip
    RT_RDTSC
    mov     [nmx_t0], eax
    push    dword [esp + 4]
    call    0x8DDF0
    RT_RDTSC
    sub     eax, [nmx_t0]
    push    eax                               ; cycles of the real computation (tick-detail meter)
    push    dword [esp + 8]
    call    OCC_nmx_post
    add     esp, 8
.skip:
    HOOK_EXIT nmx_wrap
    ret     4
nmx_t0: dd 0
; governor particle update meter - CALL 0x10E7A0 (particles_update, stdcall dt) @0x108FFC -> ptl_upd_wrap: cycles to
; OCC_gov_cyc_ptl (the governor's estimate of the particle-thinning lever). EAX / EDX are dead here (the callee
; sets them before use), the caller keeps its dt in EDI.
ptl_upd_wrap:
    HOOK_ENTER ptl_upd_wrap
    RT_RDTSC
    mov     [ptlu_t], eax
    push    dword [esp + 4]
    call    0x10E7A0
    RT_RDTSC
    sub     eax, [ptlu_t]
    add     [OCC_gov_cyc_ptl], eax
    HOOK_EXIT ptl_upd_wrap
    ret     4
ptlu_t: dd 0
; governor AI PERCEPTION DETAIL (tick.c aip_*): the actor update's CALL 0x156770 (perception, stdcall actor handle)
; @0x14E1D7 -> aip_wrap. OCC_aip_pre: 1 = skip this tick's perception (unseen / far actor at the lever's rate);
; OCC_aip_post: its cycles (the governor's estimate). xmm / x87 saved around the C (it uses SSE floats).
aip_wrap:
    HOOK_ENTER aip_wrap
    pushad
    call    occ_xsave
    push    dword [esp + 32 + 4]
    call    OCC_aip_pre
    add     esp, 4
    mov     [aip_skip], eax
    call    occ_xrest
    popad
    cmp     dword [aip_skip], 0
    jne     .skip
    RT_RDTSC
    mov     [aip_t0], eax
    push    dword [esp + 4]
    call    0x156770
    pushad
    RT_RDTSC
    sub     eax, [aip_t0]
    push    eax
    call    OCC_aip_post                      ; (integer only)
    add     esp, 4
    popad
.skip:
    HOOK_EXIT aip_wrap
    ret     4
aip_t0:   dd 0
aip_skip: dd 0
; governor TICK DETAIL attachments (tick.c att_*): object_update's CALL 0x8D760 (EAX object, stdcall 2) @0x8FC46 ->
; att_wrap (telem builds: via nm_rwrap). OCC_att_pre (SSE floats: xmm / x87 saved) 1 = skip this tick's update.
att_wrap:
    HOOK_ENTER att_wrap
    mov     [att_h], eax
    pushad
    call    occ_xsave
    push    dword [att_h]
    call    OCC_att_pre
    add     esp, 4
    mov     [att_skip], eax
    call    occ_xrest
    popad
    cmp     dword [att_skip], 0
    jne     .skip
    RT_RDTSC
    mov     [att_t0], eax
    mov     eax, [att_h]
    push    dword [esp + 8]
    push    dword [esp + 8]
    call    0x8D760
    pushad
    RT_RDTSC
    sub     eax, [att_t0]
    push    eax
    call    OCC_att_post                      ; (integer only)
    add     esp, 4
    popad
.skip:
    HOOK_EXIT att_wrap
    ret     8
att_h:    dd 0
att_t0:   dd 0
att_skip: dd 0
; governor INERT OBJECTS (tick.c obi_pre): the objects loop's CALL object_update 0x8FB70 (ECX handle) @0x90294 ->
; obi_wrap; 1 = nothing in this object's update would change anything: skip it whole. EAX / EDX are dead at the
; site (the loop reloads EBP), xmm / x87 free (object_update clobbers xmm itself, no x87 state in the loop).
obi_wrap:
    HOOK_ENTER obi_wrap
    push    ecx
    push    ecx
    call    OCC_obi_pre
    add     esp, 4
    pop     ecx
    test    eax, eax
    jz      .run
    cmp     eax, 2
    je      .verify
    HOOK_EXIT obi_wrap
    ret
.run:
    HOOK_EXIT obi_wrap
    jmp     0x8FB70
.verify:                                      ; obi_on 3: run it, then compare (OCC_obi_post)
    call    0x8FB70
    call    OCC_obi_post
    HOOK_EXIT obi_wrap
    ret
