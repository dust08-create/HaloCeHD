; ep_c.asm - #660 round 2 probe EP image (replaces the stock EP program; no audio). Per EP frame: X:$20 += 1, DMA-written to scratch byte $C000 (a RAM page).
; X:$22 = trigger frame (0 = disarmed). When X:$20 equals it, the EP runs the two DMA descriptors the host poked at P:$310 and P:$320 (once per frame
; while equal, i.e. once), then carries on counting. The descriptors and their payload words (X:$30, X:$31) are poked live by xbx before the CPU is locked:
; a locked CPU cannot take any xbx packet, so the trigger has to fire by itself.
; The assembler packs words (no org gaps): the code must stay below P:$300.
        org     p:0
        jmp     >start
start:
        movec   #$00,sp
        movec   #$20,sz
        bset    #20,omr
        movep   #$000fff,x:$ffffc5
        movep   #$000001,x:$ffffc4
        movep   #$000000,x:$ffffca
        move    #$004000,x0
        move    x0,x:$ffffd5
        move    x0,x:$ffffd4
        movep   #$000000,x:$ffffd7
        move    #0,x0
        move    x0,x:$20
        move    x0,x:$22
        ; counter descriptor at P:$300
        move    #>$004300,x0
        movem   x0,p:>$300
        move    #>$005be2,x0
        movem   x0,p:>$301
        move    #>1,x0
        movem   x0,p:>$302
        move    #>$20,x0
        movem   x0,p:>$303
        move    #>$00c000,x0
        movem   x0,p:>$304
loop:
        movep   #$000002,x:$ffffc5      ; ack start-of-frame
        move    x:$20,a
        move    #>1,x0
        add     x0,a
        move    a1,x:$20
        move    #$0300,r4
        jsr     dma                     ; counter to RAM
        move    x:$22,x0
        move    x:$20,a
        cmp     x0,a
        jne     skip
        move    #$0310,r4
        jsr     dma
        move    #$0320,r4
        jsr     dma
skip:
        movep   #$000001,x:$ffffc4      ; end of frame work
w4:     jclr    #1,x:$ffffc5,w4         ; next start-of-frame
        jmp     loop
; dma: r4 = descriptor address in P. Waits for the engine, clears the end-of-list flag, starts, waits until idle.
dma:
w1:     jset    #4,x:$ffffd6,w1
        movep   #$000080,x:$ffffc5
        move    r4,a
        add     #$2800,a
        movep   a,x:$ffffd4
        movep   #$000001,x:$ffffd6
w2:     jclr    #4,x:$ffffd6,w3
        jmp     w2
w3:     rts
