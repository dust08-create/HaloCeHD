; SPDX-License-Identifier: GPL-2.0-only
; probe0 trampoline (#776). Copied to the staging block at TR_CODE and entered at its identity-mapped physical address with
; interrupts off, every device quiesced and the stage block's page-directory entry set. Position independent: relative jumps
; and calls only, every datum through EBX (the block's address), no relocation. Derived in part from OXOS's kernel-from-disk
; trampoline (GPL-2.0, v0.6.9, https://github.com/kooscode/oxos), see loader/NOTICE.md. Own GDT, paging off, copy, check,
; paint, hold, SMC power cycle. Never touches 0xCF9, flash, EEPROM or disk.
bits 32
%include "layout.inc"
section .text
global tramp_start, tramp_end

tramp_start:
    cli
    mov ebx, [esp+4]                    ; the block's address
    lgdt [ebx+PB_GDTR]
    lea eax, [ebx + TR_CODE + (.reload - tramp_start)]
    push dword 0x08
    push eax
    retf                                ; far return: CS = flat code
.reload:
    mov eax, 0x10
    mov ds, ax
    mov es, ax
    mov fs, ax
    mov gs, ax
    mov ss, ax
    lea esp, [ebx + PB_STACK_TOP]
    mov eax, cr0
    and eax, 0x7FFFFFFF                 ; paging off (this page is identity mapped, so the next fetch is the same byte)
    mov cr0, eax
    jmp short .nopg
.nopg:
    xor eax, eax
    mov cr3, eax                        ; flush
    cld
    mov dword [ebx+PB_RESULT], 1
    mov ebp, 2                          ; outcome: 2 pass, 3 sum failed, 4 PG still set
    mov eax, cr0
    test eax, 0x80000000
    jnz .pgfail
    mov esi, [ebx+PB_SRC]
    mov edi, [ebx+PB_DST]
    mov ecx, [ebx+PB_LEN]
    rep movsb
    wbinvd
    mov esi, [ebx+PB_DST]
    mov ecx, [ebx+PB_LEN]
    shr ecx, 2
    xor edx, edx
.sum:
    rol edx, 1
    add edx, [esi]
    add esi, 4
    dec ecx
    jnz .sum
    cmp edx, [ebx+PB_SUM]
    je .paint
    mov ebp, 3
    jmp short .paint
.pgfail:
    mov ebp, 4
.paint:
    mov [ebx+PB_RESULT], ebp
    mov cl, 7                           ; SMC LED: custom pattern on
    mov ch, 1
    call smb_write
    lea esi, [ebx + PB_LED_OK - 2]      ; outcome 2 -> PB_LED_OK, 3 -> PB_LED_SUM, 4 -> PB_LED_PG
    mov ch, [esi+ebp]
    mov cl, 8
    call smb_write
    lea esi, [ebx + PB_FILL_OK - 8]     ; outcome n -> dword at PB_FILL_OK + 4*(n-2)
    mov eax, [esi+ebp*4]
    mov edi, [ebx+PB_FB]
    mov ecx, [ebx+PB_FBDW]
    rep stosd
    wbinvd
    mov esi, [ebx+PB_HOLD]
    call wait_ticks                     ; hold the colour
    mov cl, 2                           ; SMC: power cycle
    mov ch, 0x40
    call smb_write
    mov esi, 6750000                    ; two seconds for the SMC to cut the power
    call wait_ticks
.stop:
    hlt                                 ; no 0xCF9: power off by hand
    jmp short .stop

; wait ESI ticks of the 3.375 MHz PM timer (port 0x8008). The counter may be 24 or 32 bits wide: differences are masked to 24 bits and
; the wait is cut into chunks of at most 3,375,000 ticks (one second; a 24-bit counter wraps after 4.97 s). Each chunk is bounded by a
; loop count in case the timer does not run. Clobbers eax, ecx, edx, esi, edi.
wait_ticks:
    push ebp
    mov ebp, esi
.chunk:
    test ebp, ebp
    jz .done
    mov esi, 3375000
    cmp ebp, esi
    jae .full
    mov esi, ebp
.full:
    sub ebp, esi
    mov dx, 0x8008
    in eax, dx
    mov edi, eax
    mov ecx, 6000000
.w:
    in eax, dx
    sub eax, edi
    and eax, 0xFFFFFF
    cmp eax, esi
    jae .chunk
    dec ecx
    jnz .w
    jmp short .chunk
.done:
    pop ebp
    ret

; SMC write: register CL, value CH, SMBus address 0x20, polled. CF set when no attempt completed. Clobbers eax, edx, esi.
smb_write:
    mov esi, 20
.attempt:
    mov dx, 0xC004
    mov al, 0x20
    out dx, al
    mov dx, 0xC008
    mov al, cl
    out dx, al
    mov dx, 0xC006
    movzx eax, ch
    out dx, ax
    mov dx, 0xC000
    in ax, dx
    out dx, ax                          ; clear the status
    mov dx, 0xC002
    mov al, 0x0A                        ; start a byte write
    out dx, al
    mov dx, 0xC000
    push ecx
    mov ecx, 100000
.poll:
    in al, dx
    test al, 0x36                       ; done, timeout, collision, protocol error are 0x10, 0x20, 0x02, 0x04
    jnz .polled
    dec ecx
    jnz .poll
.polled:
    pop ecx
    test al, 0x10
    jnz .ok
    dec esi
    jnz .attempt
    stc
    ret
.ok:
    clc
    ret
tramp_end:
