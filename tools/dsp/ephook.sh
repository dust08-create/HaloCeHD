#!/bin/bash
# ephook.sh [stereo] : #660 probe. Adds the counter stub (ep_hook.asm) to the STOCK EP program through xbx and restarts the EP.
# The EP boot ROM copies scratch words 0..0x7FF into P on every EPRST release, so the patch goes into the scratch RAM (page 0, address from epcommon.sh).
# With "stereo" it also sets the CPU's config words (init 0, encode 0, downmix 2) so the EP runs the stereo downmix instead of the AC-3 encoder.
# The counter shows in P:$FF (peek 0xFE85A3FC) and in RAM at scratch page 13.
. "$(dirname "$0")/epcommon.sh"
B=$(mktemp)
"$R/toolchain/bin/dsp56300-asm.exe" "$(dirname "$0")/ep_hook.asm" -o "$B" 2>/dev/null || exit 1
S=$(od -An -v -tx1 "$B" | tr -d ' \n')
rm -f "$B"
D=$(W 0x40F0)$(W 0x5BE2)$(W 1)$(W 0x28FF)$(W 0xD000)
P=$(W 0x0BF080)$(W 0xC8)
a() { printf '0x%x' $(($1)); }
$X poke 0xFE85FFFC=u32:0 > /dev/null
$X poke "$(a SCR+0x320)=hex:$S" "$(a SCR+0x3C0)=hex:$D" "$(a SCR+0xB8)=hex:$P" > /dev/null
$X poke 0xFE85FFFC=u32:3 > /dev/null
if [ "$1" = stereo ]; then $X poke "$(a CFG+4)=u32:0" "$(a CFG+8)=u32:0" "$(a CFG+12)=u32:2" > /dev/null; fi
echo "scratch $(a SCR) counter RAM $(a OUT)"
