; A4 SKY TILES: render_sky 0x17FCC0 draws the sky model (CALL
; 0xA26B0 @0x18014C, stdcall 11 args, no Z write -> the sky leaves the cleared
; depth 1.0 behind) over the whole window, first, every frame. After the opaque
; passes (marker FLR) an 8x8 grid of visibility tests counts, per tile, the
; samples still at depth 1.0 = where sky is visible (Halo's flare-test state
; 0x64070 mode 6: no colour, Z LEQUAL, no Z write, ZBias 8, screen VS 0x38).
; Next frame, per player window:
;   no tile visible 3 frames in a row -> skip the sky model draw entirely and
;     (A3 skips the colour clear here too; new sky shows last frame for 1 frame);
;   some tiles visible -> draw the sky first as stock, but scissored to the
;     visible tiles grown by one tile (one inclusive rect per tile row, <= 8);
;   all visible / no result yet -> stock full draw.
; The sky's lighting setup in render_sky always runs. Player windows 0..3
; only (RW_PLAYER 0x2FEB88; slots SKY_SLOT0 + p*64 + tile), never mirrors.
; ---------------------------------------------------------------------------
POPT_SKY    equ 0x04
; SKY_SLOT0 (0x500) is defined in the report slot registry, 40_gpu_timing.asm
SKY_STREAK  equ 3
SKY_IDLE    equ 7                             ; probe 1 in 8 frames while the sky is seen
SKY_GSH     equ 0                             ; grid 2^SKY_GSH (8x8 tiles in = 64 visibility
SKY_G       equ (1 << SKY_GSH)                ; reports/view/frame cost more than the scissor saved -> 1x1)
%define D3D_BEGIN_PRIM  0x1846C0              ; stdcall(type)
%define D3D_VTX4F       0x184580              ; stdcall(reg, x, y, z, w)
%define D3D_END_PRIM    0x184700              ; stdcall
%define HALO_FLARE_STATE 0x064070             ; AX = mode, stdcall(flags)
%define RW_PLAYER       0x2FEB88              ; render_window: window player index (word)
%define HALO_SKY_ON     0x2FEDC9              ; per-window sky enabled (render_sky 0x17FCC0 gate, set by 0x581A0)

; sky_decide (from gm_wb, before window begin + its clear): read last frame's
; tile probes for this window -> g_sky_skip_now / g_sky_nrect + sky_rects
sky_decide:
    pushad
    mov     byte [g_sky_skip_now], 0
    mov     dword [g_sky_nrect], 0
    movsx   ebx, word [RW_PLAYER]
    cmp     ebx, 3
    ja      .x                                ; -1 (mirror) / other
    test    byte [g_popts_eff], POPT_SKY
    jz      .off
    cmp     byte [HALO_SKY_ON], 0             ; Halo draws no sky in this
    je      .none                             ; window (render_sky gate): nothing to do
    cmp     byte [g_sky_pend + ebx], 0
    je      .x                                ; no probe last frame (idle
    mov     byte [g_sky_pend + ebx], 0        ; interval): stock draw, keep the state
    ; read the 64 tile results -> sky_vis[64] (1 = sky seen)
    xor     esi, esi                          ; tile
    xor     edi, edi                          ; visible tiles
.rd:push    sky_ts
    push    sky_cnt
    mov     eax, ebx
    shl     eax, 6
    lea     eax, [eax + esi + SKY_SLOT0]
    push    eax
    call    0x1810F0                          ; D3D GetVisibilityTestResult
    test    eax, eax
    jnz     .nores                            ; not finished: stock draw this frame
    xor     eax, eax
    cmp     dword [sky_cnt], 0
    setne   al
    mov     [sky_vis + esi], al
    add     edi, eax
    inc     esi
    cmp     esi, SKY_G * SKY_G
    jb      .rd
    mov     [g_sky_tiles + ebx*4], edi
    test    edi, edi
    jnz     .some
    inc     byte [g_sky_streak + ebx]
    cmp     byte [g_sky_streak + ebx], SKY_STREAK
    jb      .x                                ; not yet trusted: stock draw
    mov     byte [g_sky_skip_now], 1
    jmp     .x
.some:
    mov     byte [g_sky_streak + ebx], 0
    mov     byte [g_sky_wait + ebx], SKY_IDLE ; visible -> next probe later
    cmp     edi, SKY_G * SKY_G
    je      .x                                ; all visible: stock draw
    push    ebx
    call    sky_build_rects                   ; (clobbers all but ESP)
    pop     ebx
    test    ebx, ebx
    jnz     .x
    mov     eax, [g_sky_nrect]
    mov     [g_sky_nrect_p0], eax
    jmp     .x
.nores:
    mov     byte [g_sky_streak + ebx], 0
    mov     dword [g_sky_tiles + ebx*4], -1
    jmp     .x
.none:
    mov     dword [g_sky_tiles + ebx*4], -2   ; overlay: NONE
.off:
    mov     byte [g_sky_streak + ebx], 0
    mov     byte [g_sky_pend + ebx], 0
    mov     byte [g_sky_wait + ebx], 0
.x: popad
    ret

; sky_build_rects: sky_vis -> grow by 1 tile (sky_need) -> per row the column
; span -> sky_rects (D3DRECT, D3D viewport pixels), g_sky_nrect (0 = everything)
sky_build_rects:
    xor     ecx, ecx                          ; row
.r1:xor     esi, esi                          ; column
.c1:xor     eax, eax                          ; OR of the 3x3 neighbourhood
    mov     edx, -1                           ; dr
.dr:lea     edi, [ecx + edx]
    cmp     edi, 0
    jl      .drn
    cmp     edi, SKY_G
    jge     .drn
    push    edx
    mov     edx, -1                           ; dc
.dc:lea     ebp, [esi + edx]
    cmp     ebp, 0
    jl      .dcn
    cmp     ebp, SKY_G
    jge     .dcn
    push    edi
    shl     edi, SKY_GSH
    add     edi, ebp
    or      al, [sky_vis + edi]
    pop     edi
.dcn:
    inc     edx
    cmp     edx, 1
    jle     .dc
    pop     edx
.drn:
    inc     edx
    cmp     edx, 1
    jle     .dr
    mov     edi, ecx
    shl     edi, SKY_GSH
    add     edi, esi
    mov     [sky_need + edi], al
    inc     esi
    cmp     esi, SKY_G
    jb      .c1
    inc     ecx
    cmp     ecx, SKY_G
    jb      .r1
    ; rows -> rects
    mov     ebp, [D3D_DEV_PTR]
    mov     dword [sky_tmp], SKY_G
    xor     ecx, ecx                          ; row
    xor     edx, edx                          ; rects
    xor     ebx, ebx                          ; needed tiles
.row:
    mov     dword [sky_c0], -1
    mov     dword [sky_c1], -1
    xor     esi, esi
.col:
    mov     edi, ecx
    shl     edi, SKY_GSH
    add     edi, esi
    cmp     byte [sky_need + edi], 0
    je      .cn
    inc     ebx
    cmp     dword [sky_c0], 0
    jge     .c2
    mov     [sky_c0], esi
.c2:mov     [sky_c1], esi
.cn:inc     esi
    cmp     esi, SKY_G
    jb      .col
    cmp     dword [sky_c0], 0
    jl      .nextrow
    mov     edi, edx
    shl     edi, 4
    add     edi, sky_rects
    push    edx
    mov     eax, [sky_c0]
    imul    eax, [ebp + 0xB08]
    xor     edx, edx
    div     dword [sky_tmp]
    add     eax, [ebp + 0xB00]
    mov     [edi], eax                        ; x1
    mov     eax, [sky_c1]
    inc     eax
    imul    eax, [ebp + 0xB08]
    xor     edx, edx
    div     dword [sky_tmp]
    add     eax, [ebp + 0xB00]
    mov     [edi + 8], eax                    ; x2
    mov     eax, ecx
    imul    eax, [ebp + 0xB0C]
    xor     edx, edx
    div     dword [sky_tmp]
    add     eax, [ebp + 0xB04]
    mov     [edi + 4], eax                    ; y1
    lea     eax, [ecx + 1]
    imul    eax, [ebp + 0xB0C]
    xor     edx, edx
    div     dword [sky_tmp]
    add     eax, [ebp + 0xB04]
    mov     [edi + 12], eax                   ; y2
    pop     edx
    inc     edx
.nextrow:
    inc     ecx
    cmp     ecx, SKY_G
    jb      .row
    cmp     ebx, SKY_G * SKY_G
    jb      .done
    xor     edx, edx                          ; everything needed: no scissor
.done:
    mov     [g_sky_nrect], edx
    ret

; sky_probe (from gm_bsp1e, before the flare tests 0x60560): opaque depth is
; complete; per tile count the samples left at the far plane
sky_probe:
    pushad
    test    byte [g_popts_eff], POPT_SKY
    jz      .x
    cmp     dword [OCC_occ_valid], 0          ; CPU sky tiles decide (no GPU
    je      .pr                               ; depth read every 8th frame)
    cmp     byte [g_occ_on], 2
    jae     .x
.pr:
    movsx   ebx, word [RW_PLAYER]
    cmp     ebx, 3
    ja      .x
    cmp     word [0x2FC6C0], 0                ; same window test as the flare code
    jne     .x
    cmp     byte [CAM_MIRROR], 0
    jne     .x
    cmp     byte [HALO_SKY_ON], 0             ; no sky in this window
    je      .x
    cmp     byte [g_sky_wait + ebx], 0        ; sky seen last probe -> probe
    je      .go                               ; only every SKY_IDLE+1 frames (the full-
    dec     byte [g_sky_wait + ebx]           ; screen depth read costs ~1-1.5 ms at 2x MS)
    jmp     .x
.go:movsx   eax, word [0x2FC6FA]              ; window size from the screen bounds
    movsx   ecx, word [0x2FC6F6]
    sub     eax, ecx
    jle     .x
    mov     [sky_w], eax
    movsx   eax, word [0x2FC6F8]
    movsx   ecx, word [0x2FC6F4]
    sub     eax, ecx
    jle     .x
    mov     [sky_h], eax
    GOWN_B  GOR_SKY                           ; one gpu_own.c region (Halo's flare state, D3D quads + visibility tests)
    push    1
    mov     eax, 6
    call    HALO_FLARE_STATE                  ; colour off, Z LEQUAL, VS 0x38 screen coords
    xor     esi, esi                          ; tile = row*SKY_G + col
.t: mov     eax, esi
    and     eax, SKY_G - 1
    mov     ecx, [sky_w]
    call    .edge
    mov     [sky_qx0], eax
    mov     eax, esi
    and     eax, SKY_G - 1
    inc     eax
    call    .edge
    mov     [sky_qx1], eax
    mov     eax, esi
    shr     eax, SKY_GSH
    mov     ecx, [sky_h]
    call    .edge
    mov     [sky_qy0], eax
    mov     eax, esi
    shr     eax, SKY_GSH
    inc     eax
    call    .edge
    mov     [sky_qy1], eax
    call    D3D_BEGIN_VIS
    push    7                                 ; D3DPT_QUADLIST
    call    D3D_BEGIN_PRIM
    xor     edi, edi
.v: push    0x3F800000                        ; w
    push    0x3F800000                        ; z = far plane
    mov     eax, [sky_quad + edi*8 + 4]
    push    dword [eax]                       ; y
    mov     eax, [sky_quad + edi*8]
    push    dword [eax]                       ; x
    push    0                                 ; position register
    call    D3D_VTX4F
    inc     edi
    cmp     edi, 4
    jb      .v
    call    D3D_END_PRIM
    mov     eax, ebx
    shl     eax, 6
    lea     eax, [eax + esi + SKY_SLOT0]
    push    eax
    call    D3D_END_VIS
    inc     esi
    cmp     esi, SKY_G * SKY_G
    jb      .t
    GOWN_E  GOR_SKY, GO_RS | GO_VS | GO_REPORT | GO_KEEPRT   ; (Halo's own state function: D3D setters, shadowed)
    mov     byte [g_sky_pend + ebx], 1
    inc     dword [g_sky_probes]
.x: popad
    ret
.edge:                                        ; EAX = k, ECX = size -> float bits of k*size/SKY_G
    imul    eax, ecx
    shr     eax, SKY_GSH
    mov     [sky_tmp], eax
    fild    dword [sky_tmp]
    fstp    dword [sky_tmp]
    mov     eax, [sky_tmp]
    ret

; CALL 0xA26B0 @0x18014C (sky model draw): skip / scissor / stock
sky_draw_hook:
    HOOK_ENTER sky_draw_hook
    cmp     dword [OCC_occ_valid], 0          ; CPU sky tiles (this frame, exact)
    je      .a4
    cmp     byte [g_occ_on], 2
    jb      .a4
    test    byte [g_popts_eff], POPT_SKY
    jz      .a4
    pushad
    call    occ_xsave
    mov     eax, [D3D_DEV_PTR]
    add     eax, 0xB00
    push    occ_sky_rc
    push    eax
    call    OCC_occ_sky_rects
    add     esp, 8
    call    occ_xrest
    mov     [occ_sky_res], eax                ; NOT in EAX - 0xA26B0 takes
    popad                                     ; EAX (and ECX) as inputs (crash 0xB5B7D)
    cmp     dword [occ_sky_res], 0
    je      .skip                             ; no open texel: no sky this frame
    jl      .a4                               ; (mostly open: the A4 GPU probe decides)
    pushad
    mov     ebx, [occ_sky_res]                ; pad to the 8 hardware windows with rect 0
.pd:cmp     ebx, 8
    jae     .ps
    mov     edi, ebx
    shl     edi, 4
    add     edi, occ_sky_rc
    mov     esi, occ_sky_rc
    mov     ecx, 4
    rep     movsd
    inc     ebx
    jmp     .pd
.ps:push    occ_sky_rc
    push    0                                 ; inclusive
    push    8
    call    D3D_SetScissors
    mov     byte [lsc_mused], 1               ; scis_n rewrites all 8 windows afterwards
    inc     dword [g_sky_scissored]
    popad
%rep 11
    push    dword [esp + 44]
%endrep
    call    0x0A26B0
    pushad
    xor     eax, eax
    call    scis_n                            ; back to the viewport, windows reset
    popad
    HOOK_EXIT sky_draw_hook
    ret     0x2C
.a4:
    cmp     byte [g_sky_skip_now], 0
    jne     .skip
    cmp     dword [g_sky_nrect], 0
    jne     .sc
    HOOK_EXIT sky_draw_hook
    jmp     0x0A26B0                          ; stock
.skip:
    inc     dword [g_sky_skipped]
    HOOK_EXIT sky_draw_hook
    ret     0x2C
.sc:pushad
    push    sky_rects
    push    0                                 ; inclusive
    push    dword [g_sky_nrect]
    call    D3D_SetScissors
    inc     dword [g_sky_scissored]
    popad
%rep 11
    push    dword [esp + 44]                  ; copy the 11 args
%endrep
    call    0x0A26B0                          ; (ECX/EAX inputs intact)
    pushad
    push    0
    push    0
    push    0
    call    D3D_SetScissors                   ; back to the viewport
    popad
    HOOK_EXIT sky_draw_hook
    ret     0x2C

ALIGN 4
sky_zero:   dd 0
    FR_GUARD_BEGIN occ_sky_rc
occ_sky_rc: times 8 * 4 dd 0                ; CPU sky rects (D3DRECT x 8)
    FR_GUARD_END occ_sky_rc
occ_sky_res: dd 0
sky_w:      dd 0
sky_h:      dd 0
sky_tmp:    dd 0
sky_c0:     dd 0
sky_c1:     dd 0
sky_qx0:    dd 0
sky_qx1:    dd 0
sky_qy0:    dd 0
sky_qy1:    dd 0
    FR_GUARD_BEGIN sky_quad
sky_quad:   dd sky_qx0, sky_qy0,  sky_qx1, sky_qy0,  sky_qx1, sky_qy1,  sky_qx0, sky_qy1
    FR_GUARD_END sky_quad
    FR_GUARD_BEGIN sky_ts
sky_ts:     dd 0, 0
    FR_GUARD_END sky_ts
sky_cnt:    dd 0
    FR_GUARD_BEGIN sky_rects
sky_rects:  times SKY_G * 4 dd 0              ; D3DRECT x1 y1 x2 y2 per tile row
    FR_GUARD_END sky_rects
g_sky_nrect: dd 0
    FR_GUARD_BEGIN g_sky_tiles
g_sky_tiles: dd -1, -1, -1, -1                ; visible tiles per window (-1 no result)
    FR_GUARD_END g_sky_tiles
g_sky_probes:  dd 0                           ; probes / skipped / scissored draws this frame
g_sky_skipped: dd 0
g_sky_scissored: dd 0
g_sky_last_p:  dd 0
g_sky_last_s:  dd 0
g_sky_last_c:  dd 0
g_sky_last_r:  dd 0
g_sky_nrect_p0: dd 0
    FR_GUARD_BEGIN g_sky_pend
g_sky_pend:    db 0, 0, 0, 0
    FR_GUARD_END g_sky_pend
    FR_GUARD_BEGIN g_sky_wait
g_sky_wait:    db 0, 0, 0, 0                  ; frames until the next probe
    FR_GUARD_END g_sky_wait
    FR_GUARD_BEGIN g_sky_streak
g_sky_streak:  db 0, 0, 0, 0
    FR_GUARD_END g_sky_streak
    FR_GUARD_BEGIN sky_vis
sky_vis:       times SKY_G * SKY_G db 0
    FR_GUARD_END sky_vis
    FR_GUARD_BEGIN sky_need
sky_need:      times SKY_G * SKY_G db 0
    FR_GUARD_END sky_need
g_sky_skip_now: db 0
ALIGN 4

; ---------------------------------------------------------------------------
