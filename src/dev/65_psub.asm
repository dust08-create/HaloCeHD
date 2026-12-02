; ---------------------------------------------------------------------------
; psub (task 264, #260 slice 2): MEASURE-ONLY half-step test for the 60 Hz player sub-tick. TELEM builds only (telem / study /
; ptagent): included from halo720.asm under %ifdef TELEM, nothing here exists in release or playtest.
;
; psub_call replaces CALL 0x4B9D0 (biped_movement_physics) @0x4CBA4 in 0x4C980 (stdcall(handle, out[2]), ret 8, ESI = the object).
;   psub_on = 0 (default): the stock call, timed.            psub_on = 1 (2 = + jump rise compensation J - g/4, NOT RUN ON HARDWARE): the PLAYER's biped (obj +0x1C8 != -1) runs A then B
;   back to back with the same input, each covering half a tick; everything else (AI bipeds) is always the stock call.
; Half-step context (all static classification: re/names.tsv "task 264" rows, ticket #264):
;   - psub_phys replaces CALL 0x49600 @0x4C4AB (the only caller): while a half step runs, ctx velocity in (+0x2C..+0x34), control
;     displacement (+0x3C..+0x44), speed cap (+0x4C) and the jump / step offset (+0x38, first half only) are x1/2, the accel cap
;     (+0x50) x1/4; the velocity out (+0xB8..+0xC0) and the landing speed (+0xC4) are x2 again, so every later use inside 0x4B9D0
;     (rest test, 0x47520 landing, 0x4B820 fall damage, obj +0x18) sees per-tick units. Positions are untouched (they are the half
;     step's own displacement).
;   - 0x49600's per-tick constants are read through psub_k_* (operands patched in 11_patch_table.asm): stock bits unless armed
;     (stick 1/128 -> 1/256, gravity /4, step 0.0533 and +-1/30 -> /2). Tag +0x4CC (crouch ramp per tick) is halved for the pair
;     and restored bit-exact.
;   - Integer tick counters run ONCE per tick (not in B): 0x4B330, 0x4B720, 0x40880 (call-site stubs), obj byte +0x42B (restored
;     after B unless B set it to 0x3C). B starts from the caller's original out[2].
; RDTSC around the whole call: hist[class][cycles >> 9] (class 0 player stock, 1 player split A+B, 2 other bipeds), psub_cnt /
; psub_sum; trace = the first 512 player calls after a poke of psub_tn = 0: {tick, pos x, y, z, call cycles, class, vz, flags} (psub_tn counts). Hist (cycles >> 11) + trace live in a 19 KB block
; from the extended pool (psub_buf), not in the cave (the ptagent cave has ~3 KB spare).
; PC: poke psub_on (u8); peek psub_buf, then psub_buf+0 (hist, 3072 B) / +3072 (trace, 16384 B), psub_cnt / psub_sum / psub_tn.
; ---------------------------------------------------------------------------
%define PSUB_TAGARR   0x39CE24
%define PSUB_GTIME    0x2F8CA0

psub_call:
    cmp     dword [psub_buf], 0
    jne     .have
    call    psub_init
.have:
    cmp     dword [esi + 0x1C8], -1
    jne     .player
    mov     dword [psub_cls], 2
    jmp     .stock
.player:
    cmp     byte [psub_on], 0
    jne     .split
    mov     dword [psub_cls], 0
.stock:
    rdtsc
    mov     [psub_t0], eax
    mov     ecx, [esp + 8]
    mov     edx, [esp + 4]
    push    ecx
    push    edx
    call    0x4B9D0
    call    psub_done
    ret     8

.split:
    push    ebx
    push    edi
    mov     edi, [esp + 12]                 ; handle
    mov     ebx, [esp + 16]                 ; out[2]
    mov     dword [psub_cls], 1
    rdtsc
    mov     [psub_t0], eax
    mov     ax, [ebx]
    mov     [psub_o0], ax
    ; arm: tag +0x4CC halved, constants of 0x49600 to their half-step values
    movzx   eax, word [esi]
    shl     eax, 5
    add     eax, [PSUB_TAGARR]
    mov     eax, [eax + 0x14]               ; biped tag
    mov     [psub_tag], eax
    mov     ecx, [eax + 0x4CC]
    mov     [psub_sv4cc], ecx
    fld     dword [eax + 0x4CC]
    fmul    dword [psub_half]
    fstp    dword [eax + 0x4CC]
    mov     dword [psub_k_stick], 0x3B800000
    mov     dword [psub_k_g],     0x3A69A5C8
    mov     dword [psub_k_step],  0x3CDA740E
    mov     dword [psub_k_fneg],  0xBC888889
    mov     dword [psub_k_fpos],  0x3C888889
    ; half step A
    mov     byte [psub_phase], 1
    push    ebx
    push    edi
    call    0x4B9D0
    ; half step B: same out[2] as A started with, counters stay at their A value
    mov     byte [psub_phase], 2
    mov     al, [esi + 0x42B]
    mov     [psub_s42b], al
    mov     ax, [psub_o0]
    mov     [ebx], ax
    push    ebx
    push    edi
    call    0x4B9D0
    mov     al, [esi + 0x42B]
    cmp     al, 0x3C
    je      .k42b
    mov     al, [psub_s42b]
    mov     [esi + 0x42B], al
.k42b:
    mov     byte [psub_phase], 0
    ; disarm: bit-exact stock
    mov     eax, [psub_tag]
    mov     ecx, [psub_sv4cc]
    mov     [eax + 0x4CC], ecx
    mov     dword [psub_k_stick], 0x3C000000
    mov     dword [psub_k_g],     0x3B69A5C8
    mov     dword [psub_k_step],  0x3D5A740E
    mov     dword [psub_k_fneg],  0xBD088889
    mov     dword [psub_k_fpos],  0x3D088889
    call    psub_done
    pop     edi
    pop     ebx
    ret     8

; after a measured call: TSC delta -> psub_hist[psub_cls], psub_cnt / psub_sum, and (players) one trace record
psub_done:
    rdtsc
    sub     eax, [psub_t0]
    mov     [psub_cyc], eax
    mov     ecx, [psub_cls]
    add     [psub_sum + ecx * 8], eax
    adc     dword [psub_sum + ecx * 8 + 4], 0
    inc     dword [psub_cnt + ecx * 4]
    mov     edx, [psub_buf]
    test    edx, edx
    jz      .x                              ; no memory: counts only
    shr     eax, 11
    cmp     eax, 255
    jbe     .b
    mov     eax, 255
.b: shl     ecx, 8
    add     ecx, eax
    inc     dword [edx + ecx * 4]           ; hist
    cmp     dword [psub_cls], 2
    je      .x
    mov     eax, [psub_tn]
    cmp     eax, 512
    jae     .x                              ; the trace is linear: the first 512 calls after a poke of psub_tn
    inc     dword [psub_tn]
    shl     eax, 5
    lea     edx, [edx + eax + 3072]         ; trace record
    mov     ecx, [PSUB_GTIME]
    mov     eax, [ecx + 0xC]
    mov     [edx], eax
    mov     eax, [esi + 0xC]
    mov     [edx + 4], eax
    mov     eax, [esi + 0x10]
    mov     [edx + 8], eax
    mov     eax, [esi + 0x14]
    mov     [edx + 12], eax
    mov     eax, [psub_cyc]
    mov     [edx + 16], eax
    mov     eax, [psub_cls]
    mov     [edx + 20], eax
    mov     eax, [esi + 0x20]
    mov     [edx + 24], eax                 ; vz (per tick)
    mov     eax, [esi + 0x424]
    mov     [edx + 28], eax                 ; jump / state flags
.x: ret

; first use: 19 KB from the game's extended pool (stdcall at [0x1D66A0], as EXALLOC_OCC), zeroed
psub_init:
    push    edi
    push    19456
    call    [0x1D66A0]
    test    eax, eax
    jz      .no
    mov     [psub_buf], eax
    mov     edi, eax
    mov     ecx, 4864
    xor     eax, eax
    rep stosd
.no:pop     edi
    ret

; CALL 0x49600 @0x4C4AB: stdcall(ctx)
psub_phys:
    cmp     byte [psub_phase], 0
    jne     .go
    jmp     0x49600
.go:
    mov     eax, [esp + 4]
    fld     dword [eax + 0x2C]
    fmul    dword [psub_half]
    fstp    dword [eax + 0x2C]
    fld     dword [eax + 0x30]
    fmul    dword [psub_half]
    fstp    dword [eax + 0x30]
    fld     dword [eax + 0x34]
    fmul    dword [psub_half]
    fstp    dword [eax + 0x34]
    fld     dword [eax + 0x3C]
    fmul    dword [psub_half]
    fstp    dword [eax + 0x3C]
    fld     dword [eax + 0x40]
    fmul    dword [psub_half]
    fstp    dword [eax + 0x40]
    fld     dword [eax + 0x44]
    fmul    dword [psub_half]
    fstp    dword [eax + 0x44]
    fld     dword [eax + 0x4C]
    fmul    dword [psub_half]
    fstp    dword [eax + 0x4C]
    fld     dword [eax + 0x50]
    fmul    dword [psub_quarter]
    fstp    dword [eax + 0x50]
    cmp     byte [psub_phase], 2
    jne     .jA
    mov     dword [eax + 0x38], 0           ; the jump / step offset only in A
    jmp     .call
.jA:cmp     byte [psub_on], 2               ; NOT RUN ON HARDWARE (#264); 2 = jump compensation: the half-step Euler rise is J/4 higher than the 30 Hz one
    jne     .jh                             ; (apex +2.6 % on HW, a3): J' = J - g/4 (g/4 = the half-step gravity bits) when J > 0
    mov     ecx, [eax + 0x38]
    test    ecx, ecx
    jle     .jh
    fld     dword [eax + 0x38]
    fsub    dword [psub_k_g]
    fmul    dword [psub_half]
    fstp    dword [eax + 0x38]
    jmp     .call
.jh:fld     dword [eax + 0x38]
    fmul    dword [psub_half]
    fstp    dword [eax + 0x38]
.call:
    push    eax
    call    0x49600
    mov     eax, [esp + 4]
    fld     dword [eax + 0xB8]
    fadd    st0, st0
    fstp    dword [eax + 0xB8]
    fld     dword [eax + 0xBC]
    fadd    st0, st0
    fstp    dword [eax + 0xBC]
    fld     dword [eax + 0xC0]
    fadd    st0, st0
    fstp    dword [eax + 0xC0]
    fld     dword [eax + 0xC4]
    fadd    st0, st0
    fstp    dword [eax + 0xC4]
    ret     4

; once-per-tick callees: skipped in half step B (they return with their stdcall pop)
psub_cnt1:                                  ; 0x4B330: EDX = handle, stdcall(arg)
    cmp     byte [psub_phase], 2
    jne     .r
    ret     4
.r: jmp     0x4B330
psub_cnt2:                                  ; 0x4B720: EAX = other handle, ECX = handle, stdcall(arg)
    cmp     byte [psub_phase], 2
    jne     .r
    ret     4
.r: jmp     0x4B720
psub_anim:                                  ; 0x40880: stdcall(handle, 0) + vector in ECX / EBX / EDI
    cmp     byte [psub_phase], 2
    jne     .r
    ret     8
.r: jmp     0x40880

align 4
psub_on:    db 0
psub_phase: db 0
psub_s42b:  db 0
            db 0
psub_o0:    dw 0
            dw 0
psub_half:    dd 0x3F000000
psub_quarter: dd 0x3E800000
psub_k_stick: dd 0x3C000000                 ; stock bits of 0x1F0D04 (1/128)
psub_k_g:     dd 0x3B69A5C8                 ; 0x1FB648
psub_k_step:  dd 0x3D5A740E                 ; 0x1F1050
psub_k_fneg:  dd 0xBD088889                 ; 0x1F1034
psub_k_fpos:  dd 0x3D088889                 ; 0x1F0AAC (this one site only)
psub_t0:    dd 0
psub_cls:   dd 0
psub_tag:   dd 0
psub_cyc:   dd 0
psub_sv4cc: dd 0
psub_tn:    dd 0
psub_cnt:   times 3 dd 0
psub_sum:   times 6 dd 0
psub_buf:   dd 0                            ; -> 19456 B: hist [3][256] u32 (+0), trace [512] x 32 B {tick, x, y, z, cycles, class, vz, flags 0x424} (+3072)
