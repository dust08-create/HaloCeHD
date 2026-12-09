#!/bin/bash
# epload.sh FILE.asm : assemble with dsp56300-asm and load as THE EP image through xbx (probe #660, needs the seat).
# Holds EPRST, writes the image into EP scratch page 0, releases EPRST. The stock stereo / AC-3 program is gone until the console is reset.
. "$(dirname "$0")/epcommon.sh"
B=$(mktemp)
"$R/toolchain/bin/dsp56300-asm.exe" "$1" -o "$B" 2>/dev/null || exit 1
HEX=$(od -An -v -tx1 "$B" | tr -d ' \n')
rm -f "$B"
$X poke 0xFE85FFFC=u32:0 > /dev/null
$X poke "$(printf '0x%x' $SCR)=hex:$HEX" > /dev/null
$X poke 0xFE85FFFC=u32:3 > /dev/null
echo "scratch $(printf '0x%x' $SCR) counter RAM $(printf '0x%x' $OUT)"
