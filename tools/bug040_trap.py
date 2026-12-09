#!/usr/bin/env python3
"""BUG-040 (tasks 076/131b): annotate HRTF, KBC or watchdog crash reports.

python3 tools/bug040_trap.py telemetry/crash_<time>.txt [builds/<tag>.map]   (map default: builds/<the report's tag>.map)

Old-format reports only (the retired telem trap, "FATAL TRAP REPORT"); since #671 reports are D:/crashes/<id>/report.txt, read them with `xbx crash decode`. A report dumped 192 stack dwords from HalReturnToFirmware's entry. This prints the header, then
every stack dword that is a known bugcheck code, a code address (the build's asm labels / C symbols, re/names.tsv for Halo, the
kernel range 0x80010000+) or the 0xB0400076 test code. KeBugCheckEx(code, p1..p4) appears as a kernel return address followed by
the code and its four parameters; the faulting EIP of the original exception sits in a trap frame further up (an address in Halo /
the cave / XNet / D3D that is not a return address after a call: check it against the .map)."""
import bisect
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / 'tools/re'))
from knowledge import read_names
BUGCHECKS = {0x0A: 'IRQL_NOT_LESS_OR_EQUAL', 0x1E: 'KMODE_EXCEPTION_NOT_HANDLED', 0x7F: 'UNEXPECTED_KERNEL_MODE_TRAP',
             0x8E: 'KERNEL_MODE_EXCEPTION_NOT_HANDLED', 0xD1: 'DRIVER_IRQL_NOT_LESS_OR_EQUAL', 0x50: 'PAGE_FAULT_IN_NONPAGED_AREA',
             0x19: 'BAD_POOL_HEADER', 0xC2: 'BAD_POOL_CALLER', 0x4A: 'IRQL_GT_ZERO_AT_SYSTEM_SERVICE', 0x77: 'KERNEL_STACK_INPAGE_ERROR',
             0xB0400076: 'task 076 deliberate test (telem_bugcheck_req BUGC)'}


def symbols(map_path):
    out = []
    if map_path and Path(map_path).exists():
        for line in open(map_path, errors='replace'):
            m = re.match(r'\s+([0-9A-F]{6,8})\s+[0-9A-F]{6,8}\s+(\S+)$', line)
            if m: out.append((int(m.group(1), 16), m.group(2)))
        syms = Path(map_path).with_suffix('.syms')
        if syms.exists():
            for line in open(syms):
                m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', line)
                if m: out.append((int(m.group(2), 16), m.group(1)))
    tsv = ROOT / 're' / 'names.tsv'
    if tsv.exists():
        out.extend((int(row['addr'], 16), row['name']) for row in read_names(tsv)
                   if row['kind'] in ('func', 'label'))
    out.sort()
    return out


def name(syms, keys, v):
    if 0x80010000 <= v < 0x80100000: return 'kernel+%x' % (v - 0x80010000)
    if not 0x11000 <= v < 0x500000: return None
    i = bisect.bisect_right(keys, v) - 1
    return '%s+%x' % (syms[i][1], v - syms[i][0]) if i >= 0 and v - syms[i][0] < 0x4000 else None


def annotate(text, map_path=None):
    start = re.search(r'BUG040 (?:HRTF TRAP|KBC)|HANG WATCHDOG', text)
    if start: text = text[start.start():]
    tag = re.search(r'build (\S+)', text)
    mp = map_path if map_path else (ROOT / 'builds' / (tag.group(1) + '.map') if tag else None)
    syms = symbols(mp); keys = [a for a, _ in syms]
    head, _, stack = text.partition('\nstack from ')
    print(head.strip())
    m = re.match(r'([0-9a-f]{8})', stack); base = int(m.group(1), 16) if m else 0
    words = [int(w, 16) for line in stack.splitlines()[1:] if re.fullmatch(r'(?: [0-9a-f]{8})+', line) for w in line.split()]
    print('map: %s (%d symbols); stack base %08x, %d dwords' % (mp, len(syms), base, len(words)))
    for i, v in enumerate(words):
        what = ('bugcheck code? ' + BUGCHECKS[v]) if v in BUGCHECKS else name(syms, keys, v)
        if what: print('  sp+%03x  %08x  %s' % (4 * i, v, what))


def main(argv):
    if not argv: sys.exit(__doc__)
    from crashlog import read_reports, render_report
    reports = [r for r in read_reports(Path(argv[0]).read_bytes()) if any(tag in r['body'] for tag in (b'BUG040 HRTF TRAP', b'BUG040 KBC', b'HANG WATCHDOG'))]
    if not reports: sys.exit('no fatal-trap / KBC / watchdog report in %s' % argv[0])
    for r in reports:
        annotate(render_report(r['body']).decode(errors='replace'), argv[1] if len(argv) > 1 else None)


if __name__ == '__main__':
    main(sys.argv[1:])
