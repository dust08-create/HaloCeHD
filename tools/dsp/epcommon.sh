# epcommon.sh - sourced by epload.sh / ephook.sh (#660 probe, needs bash and the xbx seat). Sets R, X and the RAM addresses of the EP scratch pages.
R=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)
X="$R/toolchain/bin/xbx.exe --ticket 660"
W() { printf '%02x%02x%02x00' $(($1 & 255)) $((($1 >> 8) & 255)) $((($1 >> 16) & 255)); }
LE() { h=$($X --json peek "$(printf '0x%x' "$1"):4" | grep -o '"hex": "[0-9a-f]*"' | cut -d'"' -f4); echo $((0x${h:6:2}${h:4:2}${h:2:2}${h:0:2})); }
SGE=$(( 0x80000000 | $(LE 0xFE802048) ))           # the scratch scatter-gather table (8 B per 4 KB page: physical address, 0)
SCR=$(( 0x80000000 | $(LE $SGE) ))                  # scratch page 0 = scratch bytes 0..0xFFF (the boot ROM copies words 0..0x7FF = pages 0 and 1 to P)
OUT=$(( 0x80000000 | $(LE $((SGE + 13 * 8))) ))     # scratch page 13 (bytes 0xD000..) = where the probe images write their counter
CFG=$(( SCR + 0x708C ))                             # the CPU's config block (scratch word 0x1C23), contiguous pages assumed
