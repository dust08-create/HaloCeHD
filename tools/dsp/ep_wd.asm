; ep_wd.asm - #660 round 3: the EP as a watchdog (replaces the stock EP program; no audio). Probe image.
; Per EP frame: X:$20 += 1 (DMA-written to scratch byte $C000), then the CPU heartbeat word is read from RAM by DMA (descriptor P:$310: scratch page 13 aimed at the
; heartbeat's physical page) into X:$40. X:$43 counts the frames the word did not change. When X:$43 >= X:$22 (the limit; 0 = disarmed) the EP runs the descriptors
; P:$320 and P:$330 by itself: the host aimed them at the locked CPU's page (epwd.sh). Nothing pokes the EP then.
; The assembler packs words (no org gaps); the code must stay below P:$300.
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
        move    x0,x:$40
        move    x0,x:$41
        move    x0,x:$43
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
        jsr     dma                     ; frame counter to RAM
        move    #$0310,r4
        jsr     dma                     ; heartbeat word from RAM into X:$40
        move    x:$40,a
        move    x:$41,x0
        cmp     x0,a
        jeq     same
        move    a1,x:$41                ; it moved: remember it, restart the count
        move    #0,x0
        move    x0,x:$43
        jmp     chk
same:   move    x:$43,a
        move    #>1,x0
        add     x0,a
        move    a1,x:$43
chk:    move    x:$22,a
        tst     a
        jeq     skip                    ; disarmed
        move    x:$22,x0
        move    x:$43,a
        cmp     x0,a
        jlt     skip
        move    #$0320,r4
        jsr     dma                     ; the watchdog fires: the host's first descriptor (the first write into the locked CPU's page)
        move    #$0330,r4
        jsr     dma                     ; and the second one (the flag; for the "jmp $" variant a copy of the first)
skip:
        movep   #$000001,x:$ffffc4      ; end of frame work
w4:     jclr    #1,x:$ffffc5,w4
        jmp     loop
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
