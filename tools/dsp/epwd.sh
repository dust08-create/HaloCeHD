#!/bin/bash
# epwd.sh 4|7 [go] : #660 round 3, the decisive drill. The EP (ep_wd.asm) watches the CPU heartbeat word (page+8 of the page epp_req=6 prepares) and, when it has not
# moved for 300 EP frames (about 1.6 s), fires the DMA read at 0xC0000000 by itself. 4 = the CPU locks with cli + a literal "jmp $", 7 = triple fault.
# Without "go" it only arms nothing: loads the EP image, prepares the page and checks the heartbeat moves (harmless). With go it is DESTRUCTIVE (the CPU locks).
# The owner must be at the console. Prints the seconds from the lock request to the first xbx answer of a new boot. Needs the seat and the t660pta5 build.
. "$(dirname "$0")/epcommon.sh"
a() { printf '0x%x' $(($1)); }
sym() { $X sym --tag t660pta5 --exact "$1" | grep -v '^#' | grep -o '^0x[0-9a-fA-F]*' | head -1; }
"$(dirname "$0")/epload.sh" "$(dirname "$0")/ep_wd.asm" > /dev/null
$X poke epp_req=u32:6 > /dev/null; sleep 1
RES=$(sym epp_res); PG=$(LE $((RES + 24)))
$X poke "$(a SGE+13*8)=u32:$(a PG-0x80000000)" "$(a SGE+14*8)=u32:0xC0000000" > /dev/null
D1=$(W 0x4310)$(W 0x5BE0)$(W 1)$(W 0x40)$(W 0xD008); D2=$(W 0x4320)$(W 0x5BE0)$(W 1)$(W 0x42)$(W 0xE000)
$X poke 0xFE85AC40=hex:$D1 0xFE85AC80=hex:$D2 > /dev/null
sleep 1
echo "page VA $(a PG): heartbeat $(LE $((PG + 8))) then $(LE $((PG + 8))); EP saw X:40=$(LE 0xFE850100) stalled frames X:43=$(LE 0xFE85010C)"
if [ "$2" != go ]; then echo "dry run (add 'go' to fire)"; exit 0; fi
B0=$($X status 2>&1 | grep -o "boot id [0-9a-f]*" | head -1)
ST=$(($(date +%s%N) / 1000000))
echo "LOCK request $(date +%T) (variant $1); the EP limit is 300 frames"
$X poke 0xFE850088=u32:300 epp_req=u32:$1
while :; do
  sleep 1; N=$(( $(date +%s%N) / 1000000 - ST ))
  r=$($X --timeout 3s status 2>&1 | head -2 | tr '\n' ' ' | cut -c1-120)
  case "$r" in *"console build"*) case "$r" in *"$B0"*) continue;; esac; echo "answer after ${N} ms: $r"; break;; esac
  [ $N -gt 90000 ] && { echo "silent for ${N} ms"; break; }
done
