#!/bin/bash
# epcost.sh HOOK MODE [N] : #660 / D-arch-177. Measures the EP's cycles per frame with and without our hook, in 5.1 (the stock AC-3 encoder) and in stereo.
#   HOOK: 0 = stock (no hook), 1 = the counter hook (ep_hook.asm), 2 = the heartbeat-watch hook (ep_hook2.asm).   MODE: 51 = leave the config as the console booted it
#   (checked: init and encode words nonzero), stereo = set the CPU's config words to stereo. N = samples (default 60, one peek call each).
# Prints the mean and max of P:4 (the stock frame's cycles; the hook runs in the idle gap before the next frame and is NOT in it) and, for a hook, of P:$FA (the hook's own
# cycles per call, the DSP timer ticks at 132.8 MHz: 708000 per 5.33 ms EP frame). Needs the seat; it resets the EP (a short audio glitch, no CPU involvement).
. "$(dirname "$0")/epcommon.sh"
a() { printf '0x%x' $(($1)); }
H=$1; M=$2; N=${3:-60}
B=$(mktemp)
if [ "$M" = stereo ]; then $X poke "$(a CFG+4)=u32:0" "$(a CFG+8)=u32:0" "$(a CFG+12)=u32:2" > /dev/null; fi
if [ "$M" = 51 ]; then $X poke "$(a CFG+4)=u32:1" "$(a CFG+8)=u32:1" "$(a CFG+12)=u32:0" > /dev/null; fi   # the config the console boots with when Dolby Digital is on
$X poke 0xFE85FFFC=u32:0 > /dev/null
if [ "$H" = 0 ]; then
  $X poke "$(a SCR+0xB8)=hex:$(W 0x08F484)$(W 1)" > /dev/null
else
  if [ "$H" = 1 ]; then F=ep_hook.asm; D=$(W 0x40F0)$(W 0x5BE2)$(W 1)$(W 0x28FF)$(W 0xD000); DO=0x3C0
  else F=ep_hook2.asm; D=$(W 0x40F3)$(W 0x5BE0)$(W 1)$(W 0xBD8)$(W 0xD008); DO=0x3CC; fi
  "$R/toolchain/bin/dsp56300-asm.exe" "$(dirname "$0")/$F" -o "$B" 2>/dev/null || exit 1
  S=$(od -An -v -tx1 "$B" | tr -d ' \n')
  $X poke "$(a SCR+0x320)=hex:$S" "$(a SCR+DO)=hex:$D" "$(a SCR+0xB8)=hex:$(W 0x0BF080)$(W 0xC8)" > /dev/null
fi
rm -f "$B"
$X poke 0xFE85FFFC=u32:3 > /dev/null
sleep 2
echo "config X:BC1..BC3 = $(LE 0xFE852F04) $(LE 0xFE852F08) $(LE 0xFE852F0C)   (init, encode, downmix)"
S4=0; M4=0; SF=0; MF=0
for ((i = 0; i < N; i++)); do
  p=$(LE 0xFE85A010); S4=$((S4 + p)); [ $p -gt $M4 ] && M4=$p
  if [ "$H" != 0 ]; then f=$(LE 0xFE85A3E8); SF=$((SF + f)); [ $f -gt $MF ] && MF=$f; fi
done
echo "hook $H mode $M: P:4 mean $((S4 / N)) max $M4 of 708000 ($((S4 / N / 708)) per mille);  hook cycles per call mean $((SF / N)) max $MF"
echo "frames run: P:7 = $(LE 0xFE85A01C), overrun marker P:6 = $(printf '0x%x' $(LE 0xFE85A018))"
