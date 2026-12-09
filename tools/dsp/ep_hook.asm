; ep_hook.asm - #660 probe: a counter stub added to the STOCK EP program (option A of re/ep/ep_map.md section 11).
; ephook.sh patches the stock frame loop word pair at P:$2E (movep #1,x:$ffffc4, "end of frame work") into jsr >$C8; this stub runs in the free words P:$C8..$FF,
; adds 1 to the counter P:$FF, DMA-writes it to EP scratch byte $D000 (main RAM, page 13 of the scratch table), then does the replaced instruction.
; It reuses the stock loader helpers: P:$2B1 (wait DMA idle, clear the end-of-list flag) and P:$2C2 (r4 = descriptor address: start the DMA and wait).
; The descriptor P:$F0..$F4 (next|EOL, control $5BE2 = DSP to linear scratch, count 1, DSP address $28FF = P:$FF, scratch byte $D000) is poked by ephook.sh.
; P:$FB = the timer at the stub start, P:$FA = the cycles the last call took (the stub runs in the idle gap before the next frame, so the stock P:4 does not include it).
        org     p:$c8
stub:   move    x:$ffffb3,x0
        movem   x0,p:>$00fb
        movem   p:>$00ff,a
        move    #>1,x0
        add     x0,a
        movem   a,p:>$00ff
        move    #$00f0,r4
        move    #1,n5
        jsr     >$02b1
        jsr     >$02c2
        movep   #$000001,x:$ffffc4
        move    x:$ffffb3,a
        movem   p:>$00fb,x0
        sub     x0,a
        movem   a1,p:>$00fa
        rts
