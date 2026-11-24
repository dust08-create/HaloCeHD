; ---------------------------------------------------------------------------
; governor COLLISION BSP: SSE node test for collision_bsp_test_vector's recursion (0x88B80; entered via 0x88E90,
; ~3.6% of all CPU work in the b30 battle at stock speed - x87 with fnstsw per compare). JMP from 0x88B91 (the
; node branch, after 'js leaf'); frame as the original: sub esp,0xC + push ebx/ebp/esi/edi -> locals
; [esp+0x10..0x18], ret [esp+0x1C], t0 [esp+0x20], t1 [esp+0x24]; EBP = ctx (+4 bsp, +0x10 point, +0x14 vector,
; +0x18 result, +0x24 last plane), EDX = node index >= 0. Same decisions as the stock code, in single precision
; (stock keeps one intermediate in an x87 register: results can differ only at the exact plane boundary).
; OCC_cbsp_sse (occ.c) 0 = stock code (A/B; load-shedding lever if a visual difference ever shows).
; ---------------------------------------------------------------------------
cbsp_node:
    HOOK_ENTER cbsp_node
    cmp     dword [OCC_cbsp_sse], 0
    jne     .sse
    mov     ecx, [ebp + 4]                    ; (displaced stock instructions)
    lea     eax, [edx + edx*2]
    HOOK_EXIT cbsp_node
    jmp     0x088B97
.sse:
    mov     ecx, [ebp + 4]                    ; bsp
    lea     eax, [edx + edx*2]
    mov     edx, [ecx + 4]
    lea     esi, [edx + eax*4]                ; node: +0 plane, +4 / +8 children
    mov     edx, [ecx + 0x10]                 ; planes (16 B: n, d)
    mov     eax, [esi]
    shl     eax, 4
    add     eax, edx
    mov     ecx, [ebp + 0x10]                 ; point
    mov     edx, [ebp + 0x14]                 ; vector
    movss   xmm0, [ecx + 8]                   ; dp = (pz nz + py ny) + px nx - d   (stock order)
    mulss   xmm0, [eax + 8]
    movss   xmm1, [ecx + 4]
    mulss   xmm1, [eax + 4]
    addss   xmm0, xmm1
    movss   xmm1, [ecx]
    mulss   xmm1, [eax]
    addss   xmm0, xmm1
    subss   xmm0, [eax + 0xC]
    movss   [esp + 0x14], xmm0
    movss   xmm2, [edx + 8]                   ; dv = n . v
    mulss   xmm2, [eax + 8]
    movss   xmm1, [edx + 4]
    mulss   xmm1, [eax + 4]
    addss   xmm2, xmm1
    movss   xmm1, [edx]
    mulss   xmm1, [eax]
    addss   xmm2, xmm1
    movss   [esp + 0x10], xmm2
    movss   xmm3, xmm2                        ; a = dv t0 + dp
    mulss   xmm3, [esp + 0x20]
    addss   xmm3, xmm0
    movss   xmm4, xmm2                        ; b = dv t1 + dp
    mulss   xmm4, [esp + 0x24]
    addss   xmm4, xmm0
    xorps   xmm5, xmm5
    xor     ecx, ecx                          ; cl = a < 0 || b < 0
    comiss  xmm5, xmm3
    ja      .ng
    comiss  xmm5, xmm4
    jbe     .nn
.ng:mov     cl, 1
.nn:xor     eax, eax                          ; al = a >= 0 || b >= 0  (NaN: neither)
    comiss  xmm3, xmm5
    jae     .ps
    comiss  xmm4, xmm5
    jb      .np
.ps:mov     al, 1
.np:test    cl, cl
    jz      .one
    test    al, al
    jz      .one
    ; straddles the plane: split at t = -dp / dv, near side first
    xor     ebx, ebx
    comiss  xmm2, xmm5                        ; bl = dv > 0
    seta    bl
    movss   xmm6, xmm0
    divss   xmm6, xmm2
    xorps   xmm6, [k_cbsp_sign]               ; (fchs)
    movss   [esp + 0x18], xmm6
    mov     edi, [esp + 0x18]
    xor     ecx, ecx
    test    bl, bl
    sete    cl
    mov     edx, [esi + ecx*4 + 4]
    mov     ecx, ebp
    push    edi                               ; t1' = t
    push    dword [esp + 0x24]                ; t0  (0x20 + 4)
    call    0x088B80
    test    al, al
    HOOK_TAILCC nz, 0x088E27, cbsp_node
    mov     edx, [ebp + 0x18]
    movss   xmm0, [edx]                       ; result fraction <= t (ordered): nothing nearer -> return 0
    comiss  xmm0, [esp + 0x18]
    jp      .far
    HOOK_TAILCC be, 0x088E76, cbsp_node
.far:
    mov     ecx, [esp + 0x24]
    mov     eax, [esi]
    movzx   edx, bl
    push    ecx                               ; t1
    mov     [ebp + 0x24], eax                 ; plane crossed
    mov     edx, [esi + edx*4 + 4]
    push    edi                               ; t0' = t
    jmp     .rec
.one:                                         ; one side: child[al] with the same span
    mov     ecx, [esp + 0x24]
    mov     edx, [esp + 0x20]
    movzx   eax, al
    push    ecx
    push    edx
    mov     edx, [esi + eax*4 + 4]
.rec:
    mov     ecx, ebp
    call    0x088B80
    test    al, al
    HOOK_TAILCC e, 0x088E76, cbsp_node
    HOOK_EXIT cbsp_node
    jmp     0x088CDA                          ; return 1
align 16
    FR_GUARD_BEGIN k_cbsp_sign
k_cbsp_sign:    dd 0x80000000, 0, 0, 0
    FR_GUARD_END k_cbsp_sign
; ---------------------------------------------------------------------------
; governor the same for the collision BSP SPHERE descent (0x87EA0, via 0x88110; ~1.8% of CPU work in the b30
; battle): JMP from 0x87EAD (node branch). ESI = ctx (+0 bsp, +0xC centre, +0x10 radius), EDX = node >= 0. The
; one-sided descent loops here; a node the sphere straddles goes to the stock code at 0x87F9B (EDI = node: it
; records the plane and recurses into both children, which re-enter here); a leaf / -1 to 0x87F1A.
; ---------------------------------------------------------------------------
cbsp_sph:
    HOOK_ENTER cbsp_sph
    cmp     dword [OCC_cbsp_sse], 0
    jne     .sse
    fld     dword [esi + 0x10]                ; (displaced stock instructions)
    mov     eax, [esi]
    HOOK_EXIT cbsp_sph
    jmp     0x087EB2
.sse:
    mov     eax, [esi]
    mov     ebx, [eax + 4]                    ; nodes
    mov     ebp, [eax + 0x10]                 ; planes
    movss   xmm7, [esi + 0x10]                ; r
    movss   xmm6, xmm7
    xorps   xmm6, [k_cbsp_sign]               ; -r
    movss   [esp + 0x10], xmm6
    mov     ecx, [esi + 0xC]
    movss   xmm3, [ecx]
    movss   xmm4, [ecx + 4]
    movss   xmm5, [ecx + 8]
.lp:lea     eax, [edx + edx*2]
    lea     edi, [ebx + eax*4]
    mov     eax, [edi]
    shl     eax, 4
    add     eax, ebp
    movss   xmm0, [eax + 8]                   ; dist = (nz cz + ny cy) + nx cx - d   (stock order)
    mulss   xmm0, xmm5
    movss   xmm1, [eax + 4]
    mulss   xmm1, xmm4
    addss   xmm0, xmm1
    movss   xmm1, [eax]
    mulss   xmm1, xmm3
    addss   xmm0, xmm1
    subss   xmm0, [eax + 0xC]
    comiss  xmm0, xmm6
    jbe     .c0                               ; dist <= -r (or NaN): back child
    comiss  xmm0, xmm7
    HOOK_TAILCC b, 0x087F9B, cbsp_sph
    mov     edx, [edi + 8]                    ; dist >= r: front child
    jmp     .nx
.c0:mov     edx, [edi + 4]
.nx:test    edx, edx
    jns     .lp
    HOOK_EXIT cbsp_sph
    jmp     0x087F1A                          ; leaf / none
