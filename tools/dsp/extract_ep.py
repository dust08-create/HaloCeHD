#!/usr/bin/env python3
"""Extract the stock Encode Processor (EP) program parts from base/defaultHaloCE.xbe.

Reads the XBE section DOLBY and writes the parts the DSOUND loader (0x19C487)
copies into EP scratch to a LOCAL, gitignored folder (re/ep/local/ by default).
The outputs are copyrighted game bytes: they never go into the repo or GitHub.

Parts (all little-endian u32 words, one 24-bit DSP word per u32, the format
dsp56300-disasm reads as "u32le"):
  boot.bin       200 words  XBE 0x3A5FA0, scratch byte 0      (loader 0x19C4FF)
  loader.bin     352 words  XBE 0x3A62C0, scratch byte 0x600  (loader 0x19C50C)
  ov0..ov5.bin   6 overlays, table at 0x19C2EB
  config.bin     24 words   XBE 0x3ACCD8
  dolby.bin      the whole DOLBY section (vsize 0x6D98, zero padded)
  ep_scratch.bin the image of scratch words 0..end as the loader lays it out
                 (boot, loader, overlays back to back from word 0x300, config)

Usage: extract_ep.py [--xbe base/defaultHaloCE.xbe] [--out re/ep/local] [--check]
--check extracts to a temp folder and verifies section and sizes; exit 1 on a mismatch.
"""
import argparse
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

DOLBY_VA = 0x3A5FA0
DOLBY_VSIZE = 0x6D98

# (name, xbe va, size in bytes, scratch byte offset or None = after the previous overlay)
BOOT = ('boot', 0x3A5FA0, 0x320, 0x0)
LOADER = ('loader', 0x3A62C0, 0x580, 0x600)
# overlay table at 0x19C2EB: index -> (address, words). Read from the switch in that function.
OVERLAYS = [
    (0x3A6840, 0x2B3),
    (0x3A7310, 0x844),
    (0x3A9420, 0x652),
    (0x3AAD68, 0x6D3),
    (0x3AC8B8, 0x07D),
    (0x3ACAB0, 0x08A),
]
OVERLAY_BASE_WORD = 0x300       # loader 0x19C539: edi = 0x300, scratch byte 0xC00
CONFIG = ('config', 0x3ACCD8, 0x60)


def read_sections(d):
    base = struct.unpack_from('<I', d, 0x104)[0]
    count = struct.unpack_from('<I', d, 0x11C)[0]
    table = struct.unpack_from('<I', d, 0x120)[0] - base
    out = {}
    for i in range(count):
        flags, va, vsize, raw, rsize, name_va = struct.unpack_from('<IIIII I', d, table + 56 * i)
        n = name_va - base
        name = d[n:d.index(b'\0', n)].decode('ascii')
        out[name] = (flags, va, vsize, raw, rsize)
    return out


def dolby_bytes(d):
    sec = read_sections(d).get('DOLBY')
    if sec is None:
        raise SystemExit('extract_ep: XBE has no DOLBY section')
    flags, va, vsize, raw, rsize = sec
    if va != DOLBY_VA or vsize != DOLBY_VSIZE:
        raise SystemExit('extract_ep: DOLBY at 0x%X size 0x%X, expected 0x%X / 0x%X' % (va, vsize, DOLBY_VA, DOLBY_VSIZE))
    return d[raw:raw + rsize].ljust(vsize, b'\0')


def part(sec, va, size):
    off = va - DOLBY_VA
    if off < 0 or off + size > len(sec):
        raise SystemExit('extract_ep: range 0x%X+0x%X is outside DOLBY' % (va, size))
    return sec[off:off + size]


def extract(xbe, out):
    d = Path(xbe).read_bytes()
    sec = dolby_bytes(d)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    parts = {}
    parts['boot'] = part(sec, BOOT[1], BOOT[2])
    parts['loader'] = part(sec, LOADER[1], LOADER[2])
    for i, (va, words) in enumerate(OVERLAYS):
        parts['ov%d' % i] = part(sec, va, words * 4)
    parts['config'] = part(sec, CONFIG[1], CONFIG[2])
    parts['dolby'] = sec
    # scratch image as the loader builds it
    total_ov = sum(w for _, w in OVERLAYS)
    scratch = bytearray((OVERLAY_BASE_WORD + total_ov + CONFIG[2] // 4) * 4)
    scratch[BOOT[3]:BOOT[3] + BOOT[2]] = parts['boot']
    scratch[LOADER[3]:LOADER[3] + LOADER[2]] = parts['loader']
    w = OVERLAY_BASE_WORD
    for i, (va, words) in enumerate(OVERLAYS):
        scratch[w * 4:(w + words) * 4] = parts['ov%d' % i]
        w += words
    scratch[w * 4:w * 4 + CONFIG[2]] = parts['config']
    parts['ep_scratch'] = bytes(scratch)
    for name, data in parts.items():
        (out / (name + '.bin')).write_bytes(data)
    return parts


def check(xbe):
    d = Path(xbe).read_bytes()
    secs = read_sections(d)
    assert 'DOLBY' in secs, 'DOLBY section missing'
    assert secs['DOLBY'][1:3] == (DOLBY_VA, DOLBY_VSIZE), secs['DOLBY']
    with tempfile.TemporaryDirectory() as tmp:
        parts = extract(xbe, tmp)
    assert len(parts['dolby']) == 0x6D98
    assert len(parts['boot']) == 0x320 and len(parts['loader']) == 0x580 and len(parts['config']) == 0x60
    assert [len(parts['ov%d' % i]) // 4 for i in range(6)] == [w for _, w in OVERLAYS]
    # every overlay and the config block sit inside DOLBY and the config ends at its end
    assert CONFIG[1] + CONFIG[2] == DOLBY_VA + DOLBY_VSIZE
    assert all(v + w * 4 <= CONFIG[1] for v, w in OVERLAYS)
    # words are 24-bit values
    for name, data in parts.items():
        if name != 'dolby':
            hi = max(struct.unpack('<%dI' % (len(data) // 4), data))
            assert hi < (1 << 24), '%s has a word above 24 bits' % name
    print('extract_ep check ok: DOLBY 0x%X+0x%X, boot 200 w, loader 352 w, overlays %s w, config 24 w'
          % (DOLBY_VA, DOLBY_VSIZE, [w for _, w in OVERLAYS]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--xbe', default=str(ROOT / 'base/defaultHaloCE.xbe'))
    ap.add_argument('--out', default=str(ROOT / 're/ep/local'))
    ap.add_argument('--check', action='store_true')
    a = ap.parse_args()
    try:
        if a.check:
            check(a.xbe)
        else:
            parts = extract(a.xbe, a.out)
            print('wrote %d files to %s (local only, gitignored)' % (len(parts), a.out))
    except AssertionError as e:
        print('extract_ep check FAILED: %s' % e)
        sys.exit(1)


if __name__ == '__main__':
    main()
