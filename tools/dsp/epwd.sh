#!/bin/bash
# epwd.sh 4|5 [go] : #660 round 3, the decisive drill. The EP (ep_wd.asm) watches the CPU heartbeat word (page+8 of the page epp_req=6 prepares) and, when it has not
# moved for 300 EP frames (about 1.6 s), fires two DMA writes into the locked CPU's page by itself (nothing pokes it then):
#   4 = the CPU locks with cli and a literal "jmp $" at page+0x104; the EP writes the dword 90 90 EB 00 over it (nop, nop, jmp +0 into jmp *hg_reset).
#   5 = the CPU locks in a flag poll; the EP writes the jump target (hg_reset's value) to page+0, then the flag to page+4.
# Without "go" it loads the EP image, prepares the page and checks the heartbeat moves (harmless). With go it is DESTRUCTIVE (the CPU locks); the owner must be at the console.
# Prints the milliseconds from the lock request to the first xbx answer of a new boot. Needs the seat and the t660pta6 build.
. "$(dirname "$0")/epcommon.sh"
a() { printf '0x%x' $(($1)); }
sym() { $X sym --tag t660pta6 --exact "$1" | grep -v '^#' | grep -o '^0x[0-9a-fA-F]*' | head -1; }
"$(dirname "$0")/epload.sh" "$(dirname "$0")/ep_wd.asm" > /dev/null
$X poke epp_req=u32:6 > /dev/null; sleep 1
RES=$(sym epp_res); PG=$(LE $((RES + 24))); HR=$(LE $(sym hg_reset))
$X poke "$(a SGE+13*8)=u32:$(a PG-0x80000000)" > /dev/null
D1=$(W 0x4310)$(W 0x5BE0)$(W 1)$(W 0x40)$(W 0xD008)                        # heartbeat word into X:$40
if [ "$1" = 4 ]; then
  D2=$(W 0x4320)$(W 0x5BE2)$(W 1)$(W 0x44)$(W 0xD104); D3=$(W 0x4330)$(W 0x5BE2)$(W 1)$(W 0x44)$(W 0xD104)
  $X poke 0xFE850110=hex:$(W 0xEB9090) > /dev/null                         # X:$44 = bytes 90 90 EB 00
else
  D2=$(W 0x4320)$(W 0x5BE2)$(W 1)$(W 0x44)$(W 0xD000); D3=$(W 0x4330)$(W 0x5BE2)$(W 1)$(W 0x45)$(W 0xD004)
  $X poke 0xFE850110=hex:$(W HR)$(W 1) > /dev/null                         # X:$44 = target, X:$45 = flag
fi
$X poke 0xFE85AC40=hex:$D1 0xFE85AC80=hex:$D2 0xFE85ACC0=hex:$D3 > /dev/null
sleep 1
echo "page VA $(a PG): heartbeat $(LE $((PG + 8))) then $(LE $((PG + 8))); EP: X:40=$(LE 0xFE850100) stalled frames X:43=$(LE 0xFE85010C)"
if [ "$2" != go ]; then echo "dry run (add 'go' to fire)"; exit 0; fi
B0=$($X status 2>&1 | grep -o "boot id [0-9a-f]*" | head -1)
ST=$(($(date +%s%N) / 1000000))
echo "LOCK request $(date +%T) (variant $1); the EP limit is 300 frames; $B0"
$X poke 0xFE850088=u32:300 epp_req=u32:$((3 + $1)) > /dev/null
T=$(date +%s)
while [ $(( $(date +%s) - T )) -lt 90 ]; do
  sleep 1; N=$(( $(date +%s%N) / 1000000 - ST ))
  r=$($X --timeout 3s status 2>&1 | head -2 | tr '\n' ' ' | cut -c1-120)
  case "$r" in *"console build"*) case "$r" in *"$B0"*) continue;; esac; echo "answer after ${N} ms: $r"; exit 0;; esac
done
echo "silent for 90 s"
