#!/bin/bash
# epdrill.sh 1|2 [go] : #660 round 2. Arms the EP (ep_c.asm) and starts a CPU lock drill; the EP then overwrites the locked CPU's code through a scratch DMA.
#   1 = literal "jmp $" in a prepared page: the EP writes two nops over it, the code behind it is jmp *hg_reset.   2 = flag poll: the EP writes the target, then the flag.
# Without "go" it only loads the EP image, asks the console to prepare the page (epp_req=6, harmless) and prints. With go it is DESTRUCTIVE: the CPU stays locked
# (no xbx reply) until the EP's write frees it. The owner must be at the console. Needs the seat and the t660pta3 build.
. "$(dirname "$0")/epcommon.sh"
a() { printf '0x%x' $(($1)); }
sym() { $X sym --tag t660pta3 --exact "$1" | grep -v '^#' | grep -o '^0x[0-9a-fA-F]*' | head -1; }
"$(dirname "$0")/epload.sh" "$(dirname "$0")/ep_c.asm" > /dev/null
HR=$(LE $(sym hg_reset))
$X poke epp_req=u32:6 > /dev/null; sleep 1
RES=$(sym epp_res); PG=$(LE $((RES + 24))); J1=$(LE $((RES + 28)))
echo "page VA $(a PG) (physical $(a PG-0x80000000)), jmp-\$ at $(a J1), hg_reset value $(a HR)"
echo "page bytes: $($X peek $(a PG+0x100):16 | cut -d: -f3)"
if [ "$2" != go ]; then echo "dry run (add 'go' to fire)"; exit 0; fi
if [ "$1" = 1 ]; then T=$J1; else T=$PG; fi
PHYS=$(( T - 0x80000000 )); PAGE=$(( PHYS & ~0xFFF )); OFF=$(( 0xD000 + (PHYS & 0xFFF) ))
$X poke "$(a SGE+13*8)=u32:$(a PAGE)" > /dev/null                         # scratch page 13 now aims at the target's physical page
if [ "$1" = 1 ]; then
  D1=$(W 0x4310)$(W 0x45E2)$(W 1)$(W 0x30)$(W OFF); D2=$(W 0x4320)$(W 0x45E2)$(W 1)$(W 0x30)$(W OFF)
  $X poke 0xFE8500C0=hex:$(W 0x909000) > /dev/null                        # 16-bit format writes (value >> 8): bytes 90 90
else
  D1=$(W 0x4310)$(W 0x5BE2)$(W 1)$(W 0x30)$(W OFF); D2=$(W 0x4320)$(W 0x5BE2)$(W 1)$(W 0x31)$(W OFF+4)
  $X poke 0xFE8500C0=hex:$(W HR)$(W 1) > /dev/null                        # X:$30 = target, X:$31 = flag
fi
$X poke 0xFE85AC40=hex:$D1 0xFE85AC80=hex:$D2 > /dev/null
N=$(LE 0xFE850080)
echo "FIRE $(date +%T) counter $N trigger $((N + 400))"
$X poke 0xFE850088=u32:$((N + 400)) epp_req=u32:$((3 + $1))
