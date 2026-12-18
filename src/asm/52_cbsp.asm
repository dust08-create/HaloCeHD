; ---------------------------------------------------------------------------
; governor COLLISION BSP node tests: the logic is C now (src/cbsp.c, #55);
; these are only the hook stubs. cbsp_sse (occ.c) 0 = displaced stock code
; (A/B; load-shedding lever if a visual difference ever shows).
; ---------------------------------------------------------------------------
; vector recursion (0x88B80 via 0x88E90): JMP from 0x88B91, frame as the
; original (sub esp,0xC + push ebx/ebp/esi/edi): locals [esp+0x10..0x18],
; ret [esp+0x1C], t0 [esp+0x20], t1 [esp+0x24]; EBP = ctx, EDX = node >= 0.
; C returns the stock exit (0 = 0x88E76 no hit, 1 = 0x88E27 near hit,
; 2 = 0x88CDA far/one-sided hit); ebx/ebp/esi/edi are C-callee-saved and the
; stock epilogue restores them, eax is set to the boolean the exit expects.
cbsp_node:
    cmp     dword [OCC_cbsp_sse], 0
    jne     .c
    mov     ecx, [ebp + 4]                    ; (displaced stock instructions)
    lea     eax, [edx + edx*2]
    jmp     0x088B97
.c: push    dword [esp + 0x24]                ; t1
    push    dword [esp + 0x24]                ; t0 (0x20 + 4)
    mov     ecx, ebp                          ; fastcall ctx, node (edx)
    call    OCC_cbsp_node_c                   ; (callee pops t0/t1)
    test    eax, eax
    jz      0x088E76
    cmp     eax, 2
    mov     eax, 1
    je      0x088CDA
    jmp     0x088E27
; ---------------------------------------------------------------------------
; sphere descent (0x87EA0 via 0x88110): JMP from 0x87EAD. ESI = ctx
; (+0 bsp, +0xC centre, +0x10 radius), EDX = node >= 0. C returns
; (last node << 32) | exit node: exit >= 0 is the straddled node (stock
; 0x87F9B), exit < 0 the leaf/none child (stock 0x87F1A). The stub rebuilds
; the register state the asm loop held at those exits (ebx = nodes,
; ebp = planes, ecx = centre, edi = last node, eax = its plane,
; xmm3-5 = centre, xmm6 = -r at [esp+0x10], xmm7 = r; esi = ctx throughout,
; C-callee-saved).
; ---------------------------------------------------------------------------
cbsp_sph:
    cmp     dword [OCC_cbsp_sse], 0
    jne     .c
    fld     dword [esi + 0x10]                ; (displaced stock instructions)
    mov     eax, [esi]
    jmp     0x087EB2
.c: mov     ecx, esi                          ; fastcall ctx, node (edx)
    call    OCC_cbsp_sph_c                    ; eax = exit node, edx = last node
    push    eax                               ; exit node
    mov     eax, [esi]                        ; bsp
    mov     ebx, [eax + 4]                    ; nodes
    mov     ebp, [eax + 0x10]                 ; planes
    lea     ecx, [edx + edx*2]
    lea     edi, [ebx + ecx*4]                ; last node
    mov     eax, [edi]
    shl     eax, 4
    add     eax, ebp                          ; its plane
    mov     ecx, [esi + 0xC]                  ; centre
    movss   xmm7, [esi + 0x10]                ; r
    movss   xmm6, xmm7
    xorps   xmm6, [k_cbsp_sign]               ; -r
    movss   [esp + 0x14], xmm6                ; [esp+0x10] before the push
    movss   xmm3, [ecx]
    movss   xmm4, [ecx + 4]
    movss   xmm5, [ecx + 8]
    pop     edx                               ; exit node
    test    edx, edx
    js      0x087F1A                          ; leaf / none
    jmp     0x087F9B                          ; straddles: stock records + recurses
align 16
k_cbsp_sign:    dd 0x80000000, 0, 0, 0

; ---------------------------------------------------------------------------
