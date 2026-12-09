; ep_hook2.asm - #660 cost probe: the watchdog's per-frame logic as a hook in the STOCK EP frame loop (ephook.sh patches P:$2E into jsr >$C8; see ep_hook.asm).
; Per EP frame: DMA-read the CPU heartbeat word (descriptor P:$F3, scratch byte $D008, into X:$BD8), compare it with the last one (P:$FE), count the frames it did
; not move (P:$FD). The fire path (a second DMA at the limit) is not in this cost probe: it runs once. P:$FB = the timer at the stub start, P:$FA = the cycles the
; last call took (stock helpers P:$2B1 / P:$2C2 as in ep_hook.asm). The stub runs in the idle gap before the next frame starts, so the stock P:4 (cycles per frame)
; does not include it: the headroom is the 708000-cycle frame minus P:4 minus P:$FA.
        org     p:$c8
stub:   move    x:$ffffb3,x0
        movem   x0,p:>$00fb
        move    #$00f3,r4
        move    #1,n5
        jsr     >$02b1
        jsr     >$02c2
        move    x:$0bd8,a
        movem   p:>$00fe,x0
        cmp     x0,a
        jeq     same
        movem   a1,p:>$00fe
        clr     a
        movem   a1,p:>$00fd
        jmp     done
same:   movem   p:>$00fd,a
        move    #>1,x0
        add     x0,a
        movem   a1,p:>$00fd
done:   movep   #$000001,x:$ffffc4
        move    x:$ffffb3,a
        movem   p:>$00fb,x0
        sub     x0,a
        movem   a1,p:>$00fa
        rts
