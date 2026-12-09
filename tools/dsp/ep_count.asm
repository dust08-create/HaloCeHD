; ep_count.asm - #660 probe EP image: counts once per EP frame, writes the count to EP scratch (main RAM) by DMA.
; Replaces the stock EP image (no audio output). Assembled with dsp56300-asm -f u32le; the boot ROM copies it to P:0.
; X:$20 = frame counter (CPU reads it at 0xFE850000 + 4*$20). Scratch byte $D000 (word $3400) = same count, in RAM.
        org     p:0
        jmp     >start          ; the assembler packs words: no org gaps, start is P:2
start:
        movec   #$00,sp
        movec   #$20,sz
        bset    #20,omr
        movep   #$000fff,x:$ffffc5      ; clear all interrupt flags
        movep   #$000001,x:$ffffc4
        movep   #$000000,x:$ffffca
        move    #$004000,x0
        move    x0,x:$ffffd5
        move    x0,x:$ffffd4
        movep   #$000000,x:$ffffd7
        move    #0,x0
        move    x0,x:$20
        ; descriptor at P:$300: next(EOL, self), control (scratch write, linear, 24-in-32), count, DSP addr, scratch byte
        move    #$004300,x0
        movem   x0,p:>$300
        move    #$005be2,x0
        movem   x0,p:>$301
        move    #>1,x0                  ; (long immediates: a short #n into x0 is left-aligned, n << 16)
        movem   x0,p:>$302
        move    #>$20,x0
        movem   x0,p:>$303
        move    #$00d000,x0
        movem   x0,p:>$304
loop:
        movep   #$000002,x:$ffffc5      ; ack start-of-frame
        move    x:$20,a
        move    #>1,x0
        add     x0,a
        move    a1,x:$20
w1:     jset    #4,x:$ffffd6,w1         ; DMA idle
        movep   #$000080,x:$ffffc5
        move    #$2b00,a
        movep   a,x:$ffffd4             ; descriptor at P:$300 = $2800 + $300
        movep   #$000001,x:$ffffd6      ; start
w2:     jclr    #4,x:$ffffd6,w3
        jmp     w2
w3:
        movep   #$000001,x:$ffffc4      ; end of frame work, halt until next frame
w4:     jclr    #1,x:$ffffc5,w4         ; start-of-frame flag
        jmp     loop
