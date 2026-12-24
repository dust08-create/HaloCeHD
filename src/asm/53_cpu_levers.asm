; ---------------------------------------------------------------------------
; Governor CPU-lever hook stubs (#55): the logic is C (src/gov_waits.c, with tick.c /
; occ_pbj.c / gov.c); this file keeps only what must stay asm: register-preserving
; entry/exit stubs, the x87 LOD scale (its arguments live in EAX/ECX/EDX), and the
; MMX index-copy loop.
; ---------------------------------------------------------------------------
; governor CPU STAGE levers (gov.c gov_cs_*): PARTICLE THINNING. Both particle_new (0x10E8B0, EDI = create params,
; one particle; callers ignore the result) call sites go through ptl_new_wrap; ptl_keep_c decides (gov_cs_ptl
; 1..4 keeps 3/4, 1/2, 1/3, 1/4; skipped = as if the particle array were full: EAX = -1). EDI and the
; caller's EAX/ECX/EDX survive the decision call.
ptl_new_wrap:
    push    eax
    push    ecx
    push    edx
    call    OCC_ptl_keep_c
    test    eax, eax
    pop     edx
    pop     ecx
    pop     eax
    jz      .skip
    jmp     0x10E8B0
.skip:
    or      eax, -1
    ret
ptl_skipped     equ OCC_ptl_skipped
; ---------------------------------------------------------------------------
; governor OBJECT DETAIL (governor lever 6, ADAPTIVE QUALITY): both render_model (0xA26B0) calls of the object draw
; (0x5B3AC, 0x5B420) pass the object's on-screen size (arg 1) through x gov_lod_k (1 / .8 / .64 / .5 / .4): render_model
; picks the model's LOD from that size against the model's cutoffs (lower LODs sooner) and skips an object under its
; smallest cutoff unless forced (flag 2 at the 2nd site). First person, sky, menu models: other call sites, untouched.
; EAX / ECX / EDX are arguments here: only the x87 stack is used (one slot, balanced), so this stays asm.
; ---------------------------------------------------------------------------
rm_lod_wrap:
    cmp     dword [OCC_gov_lod_k], 0x3F800000
    je 0x0A26B0
    fld     dword [esp + 4]
    fmul    dword [OCC_gov_lod_k]
    fstp    dword [esp + 4]
    jmp     0x0A26B0
; ---------------------------------------------------------------------------
; governor PUSH-BUFFER INDEX CACHE (JUMP replay; occ_pbj.c + gov_waits.c div_try_c):
; DrawIndexedVertices (0x1842D0, stdcall type, count, indices) entry. div_try_c returns 1
; when it emitted BEGIN / JUMP copy / END itself; 0 runs the stock draw below (displaced
; prologue). pushad/popad keeps every register for the stock path, as the old alloc /
; pick paths did. Mode 5 (staged GPU test) emits its empty-copy JUMP in C, then stock.
; ---------------------------------------------------------------------------
div_hook:
    pushad
    push    dword [esp + 44]                    ; indices, then count, then type (stdcall 3)
    push    dword [esp + 44]
    push    dword [esp + 44]
    call    OCC_div_try_c
    add     esp, 12
    test    eax, eax
    popad                                       ; flags survive popad
    jnz     .done
%ifdef OCC_HYB
    cmp     word [OCC_gp_gate], 1               ; active==1 && in_preempt==0?
    jne     .orig
    push    dword [esp + 12]                    ; indices, count, type (stdcall 3)
    push    dword [esp + 12]
    push    dword [esp + 12]
    call    .orig                               ; stock DrawIndexedVertices ends in ret 12
    jmp     .tick
.orig:
%endif
    push    ebp                                 ; displaced: push ebp; mov ebp, esp; sub esp, 8
    mov     ebp, esp
    sub     esp, 8
    jmp     0x1842D6
.done:
%ifdef OCC_HYB
    cmp     word [OCC_gp_gate], 1
    jne     .ret12
.tick:
    pushfd
    pushad
    cld
    call    occ_xsave
    call    OCC_gp_draw_tick
    call    occ_xrest
    popad
    popfd
.ret12:
%endif
    ret     12

dv_hook:
%ifdef OCC_HYB
    cmp     word [OCC_gp_gate], 1
    jne     .orig
    push    dword [esp + 12]                    ; VertexCount, StartVertex, PrimitiveType (stdcall 3)
    push    dword [esp + 12]
    push    dword [esp + 12]
    call    .orig                               ; stock DrawVertices ends in ret 12
    jmp     div_hook.tick
.orig:
%endif
    push    ebx                                 ; displaced: push ebx; mov ebx, [0x192390]
    mov     ebx, [0x192390]
    jmp     0x184237
PBC_POOL_BYTES  equ 0x100000                    ; 1 MB of recorded copies per map (gov_waits.c WL_PBC_BYTES)
; D3D's 'GPU read position' when GET is outside the ring (stock: NV_PFIFO_CACHE1_DMA_SUBROUTINE 0x324C & ~1) at
; 0x18804A / 0x18807B / 0x18847F / 0x188539 (20 bytes each -> CALL + NOPs): EAX = ring VA, other registers kept.
pbj_getfix:
    push    ecx
    push    edx
    push    eax
    call    OCC_pbj_gpos_at
    add     esp, 4
    pop     edx
    pop     ecx
    ret
; ---------------------------------------------------------------------------
; governor INDEX COPY PREFETCH: DrawIndexedVertices' 64-byte copy loop (0x184420: prefetchnta +0x40 / +0x60, 8 x movq
; from the index data, 8 x movntq into the push buffer) is bound by the index reads (HW profile: ~90% of its samples
; on the movq loads; ~200 MB/s) - the stock prefetch is one iteration (two 32-byte lines) ahead. Same loop with the
; prefetch g_pf_dist bytes ahead (default 0x180 = 6 iterations; 0x40 = stock). EAX is free in the loop (recomputed
; at 0x184477); ESI / EDI / ECX as stock; exits to 0x184471 like the stock back-edge falling through.
; The MMX loop itself stays asm; g_pf_dist is C-owned (gov_waits.c).
; ---------------------------------------------------------------------------
pf_loop:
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
    jmp     0x184471
g_pf_dist       equ OCC_g_pf_dist               ; (HW A/B 0x40 / 0x180 / 0x300: no difference - not latency-bound; kept stock)
; ---------------------------------------------------------------------------
; governor NODE-MATRIX SKIP (tick.c): object_update's CALL 0x8DDF0 (stdcall object handle) @0x8FC07 -> nmx_wrap.
; The whole wrap is C (gov_waits.c nmx_wrap_c, stdcall like the stock call): OCC_nmx_pre says whether the call
; would rewrite the same bits; OCC_nmx_post records the result's checksum. EAX / ECX / EDX are the callee's
; to clobber, as at the call site.
; ---------------------------------------------------------------------------
nmx_wrap:
    jmp     OCC_nmx_wrap_c
; governor particle update meter - CALL 0x10E7A0 (particles_update, stdcall dt) @0x108FFC -> ptl_upd_wrap:
; cycles to OCC_gov_cyc_ptl in C (ptl_upd_c, stdcall). EAX / EDX are dead here, the caller keeps dt in EDI
; (callee-saved, so the C wrap keeps it).
ptl_upd_wrap:
    jmp     OCC_ptl_upd_c
; governor AI PERCEPTION DETAIL (tick.c aip_*): the actor update's CALL 0x156770 (perception, stdcall actor handle)
; @0x14E1D7 -> aip_wrap. OCC_aip_pre: 1 = skip this tick's perception (unseen / far actor at the lever's rate);
; the meter stamp / post booking is C (aip_begin_c / aip_end_c). xmm / x87 saved around the pre-check C
; (it uses SSE floats); the stock call keeps its own register contract.
aip_wrap:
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
    call    OCC_aip_begin_c
    push    dword [esp + 4]
    call    0x156770
    pushad
    call    OCC_aip_end_c
    popad
.skip:
    ret     4
aip_skip        equ OCC_aip_skip
; governor TICK DETAIL attachments (tick.c att_*): object_update's CALL 0x8D760 (EAX object, stdcall 2) @0x8FC46 ->
; att_wrap (dev builds: via nm_rwrap). OCC_att_pre (SSE floats: xmm / x87 saved) 1 = skip this tick's update;
; the meter stamp / post booking is C (att_begin_c / att_end_c).
att_wrap:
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
    call    OCC_att_begin_c
    mov     eax, [att_h]
    push    dword [esp + 8]
    push    dword [esp + 8]
    call    0x8D760
    pushad
    call    OCC_att_end_c
    popad
.skip:
    ret     8
att_h           equ OCC_att_h
att_skip        equ OCC_att_skip
; governor INERT OBJECTS (tick.c obi_pre): the objects loop's CALL object_update 0x8FB70 (ECX handle) @0x90294 ->
; obi_wrap; the wrap is C (obi_wrap_c): 1 = skip the update whole, 2 = run it then verify, 0 = run it.
; EAX / EDX are dead at the site; ECX (the handle) is kept around the C call.
obi_wrap:
    push    ecx
    push    ecx
    call    OCC_obi_wrap_c
    add     esp, 4
    pop     ecx
    ret
