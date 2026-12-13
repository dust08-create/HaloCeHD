; SPDX-License-Identifier: GPL-2.0-only
; probe1 trampoline (#780). Copied to the staging block at TR_CODE and entered at its identity-mapped physical address with interrupts off, every device
; quiesced and the stage block's page-directory entry set. Position independent: relative jumps and calls only, every datum through EBX (the block's
; address), no relocation. Own GDT, paging off, the copies, the bss clear, a checksum of the copied kernel and a zero check of page 2, then the signs
; (LED pattern and screen colour) and the hand-over exactly as agent/oxos/probe1/CONTRACT.md section 4 gives it: the 2BL's page directory at 0xF000,
; CR4/CR3/CR0, 'OXOS', a zero key argument and the record on the stack, a call to the kernel's entry. A failed check ends in a red screen, an LED pattern and
; the SMC power cycle. Derived in part from OXOS's kernel-from-disk trampoline (GPL-2.0, v0.6.9, https://github.com/kooscode/oxos), see
; loader/NOTICE.md. Never touches 0xCF9, flash, EEPROM or disk; the only SMBus address written is the SMC's 0x20.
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
    mov ebp, 2                          ; outcome: 2 passed, 3 a check failed, 4 PG still set
    mov eax, cr0
    test eax, 0x80000000
    jnz .pgfail
    mov edx, [ebx+PB_NCOPY]             ; the copies: source, destination, bytes
    lea ebp, [ebx+PB_COPY]
.copy:
    test edx, edx
    jz .copied
    mov esi, [ebp]
    mov edi, [ebp+4]
    mov ecx, [ebp+8]
    rep movsb
    add ebp, 12
    dec edx
    jmp short .copy
.copied:
    mov edi, [ebx+PB_BSS_DST]           ; the bss: zeroes (length 0 when the file already holds it)
    mov ecx, [ebx+PB_BSS_LEN]
    xor eax, eax
    rep stosb
    wbinvd
    mov ebp, 2
    mov esi, [ebx+PB_COPY+4]            ; the kernel, as copied
    mov ecx, [ebx+PB_COPY+8]
    shr ecx, 2
    call sumdw
    cmp edx, [ebx+PB_SUM]
    jne .badsum
    mov esi, PAGE2_PHYS                 ; page 2, as copied: all zero
    mov ecx, PAGE2_LEN / 4
    xor edx, edx
.zero:
    or edx, [esi]
    add esi, 4
    dec ecx
    jnz .zero
    test edx, edx
    jz .good
.badsum:
    mov ebp, 3
    jmp short .paint
.pgfail:
    mov ebp, 4
.paint:                                 ; failure: red (or blue) screen, LED pattern, hold, power cycle
    mov [ebx+PB_RESULT], ebp
    mov cl, 7                           ; SMC LED: custom pattern on
    mov ch, 1
    call smb_write
    lea esi, [ebx + PB_LED_JUMP - 2]    ; outcome 3 -> PB_LED_BAD, 4 -> PB_LED_PG (PB_LED_JUMP is outcome 2)
    mov ch, [esi+ebp]
    mov cl, 8
    call smb_write
    lea esi, [ebx + PB_FILL_JUMP - 8]   ; outcome n -> dword at PB_FILL_JUMP + 4*(n-2)
    mov eax, [esi+ebp*4]
    call fill
    mov esi, [ebx+PB_HOLD]
    call wait_ticks
    mov esi, [ebx+PB_HOLD]
    call wait_ticks
    mov cl, 2                           ; SMC: power cycle
    mov ch, 0x40
    call smb_write
    mov esi, 6750000                    ; two seconds for the SMC to cut the power
    call wait_ticks
.stop:
    hlt                                 ; no 0xCF9: power off by hand
    jmp short .stop

.good:
    mov dword [ebx+PB_RESULT], 2
    mov cl, 7                           ; the sign right before the jump: LED pattern and screen colour, distinct from every other stage
    mov ch, 1
    call smb_write
    mov ch, [ebx+PB_LED_JUMP]
    mov cl, 8
    call smb_write
    mov eax, [ebx+PB_FILL_JUMP]
    call fill
    mov esi, [ebx+PB_HOLD_GOOD]
    call wait_ticks
    ; the 2BL's page directory at 0xF000 (CONTRACT section 4): 4 MB pages, 0-256 MB identity and at 0x80000000, the directory itself, the NV2A, the top 4 MB
    mov edi, PD_PHYS
    xor eax, eax
    mov ecx, 1024
    rep stosd
    xor ecx, ecx
.pde:
    mov eax, ecx
    shl eax, 22
    or eax, 0xE3                        ; present, writable, accessed, dirty, 4 MB
    mov [PD_PHYS + ecx*4], eax
    mov [PD_PHYS + 0x800 + ecx*4], eax  ; the same at 0x80000000
    inc ecx
    cmp ecx, 0x40
    jb .pde
    mov dword [PD_PHYS + 0xC00], PD_PHYS + 0x63            ; entry 0x300: the directory itself
    mov dword [PD_PHYS + 0xFD0], 0xFD0000FB                ; 0x3F4-0x3F7: the NV2A and the other MMIO, write-through, uncached
    mov dword [PD_PHYS + 0xFD4], 0xFD4000FB
    mov dword [PD_PHYS + 0xFD8], 0xFD8000FB
    mov dword [PD_PHYS + 0xFDC], 0xFDC000FB
    mov dword [PD_PHYS + 0xFFC], 0xFFC000E3                ; 0x3FF: the top 4 MB (flash)
    wbinvd
    clts                                ; the host's lazy FPU switching may have left CR0.TS set
    fninit                              ; CONTRACT: the FPU is reset at entry. This is the only x87 instruction, after the point of no return
    mov eax, cr4
    or eax, 0x610                       ; PSE and the two FXSR/XMM bits, as the 2BL sets them
    mov cr4, eax
    mov eax, PD_PHYS
    mov cr3, eax
    mov eax, 0x80010031                 ; PG, WP, NE, ET, PE; TS and EM clear
    mov cr0, eax
    push dword [ebx+PB_RECORD]
    push dword [ebx+PB_KEYS]
    push dword ARG_OXOS
    call dword [ebx+PB_ENTRY]
.never:
    hlt
    jmp short .never

; fill the frame buffer with EAX. Clobbers eax, ecx, edi.
fill:
    mov edi, [ebx+PB_FB]
    mov ecx, [ebx+PB_FBDW]
    rep stosd
    wbinvd
    ret

; checksum of ECX dwords at ESI: for each, rotate EDX left by 1 and add (EDX starts at 0). Clobbers ecx, edx, esi.
sumdw:
    xor edx, edx
.l:
    rol edx, 1
    add edx, [esi]
    add esi, 4
    dec ecx
    jnz .l
    ret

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
