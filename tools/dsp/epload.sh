#!/bin/sh
# epload.sh FILE.asm : assemble with dsp56300-asm and load as the EP image through xbx (probe #660, needs the seat).
# Holds EPRST, writes the image into EP scratch page 0 (RAM 0x85278000 = EPSADDR table entry 0; read it first), releases EPRST.
R=$(cd "$(dirname "$0")/../../../.." && pwd)
X=$R/toolchain/bin/xbx.exe
B=$(mktemp)
$R/toolchain/bin/dsp56300-asm.exe "$1" -o "$B" 2>/dev/null || exit 1
HEX=$(od -An -v -tx1 "$B" | tr -d ' \n')
$X --ticket 660 poke 0xFE85FFFC=u32:0 >/dev/null
$X --ticket 660 poke "${SCRATCH:-0x85278000}=hex:$HEX" >/dev/null
$X --ticket 660 poke 0xFE85FFFC=u32:3 >/dev/null
rm -f "$B"
