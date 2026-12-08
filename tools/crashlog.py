#!/usr/bin/env python3
"""Read task 077/119 crash.log / debug.log history (and legacy plain/single-slot logs).
The header is a hint only: a reset can tear it after the slot was committed.
Only complete, bounded bodies whose CRC matches are returned, newest first.
"""
import bisect
import datetime
import os
import re
import struct
import sys
import time
import zlib

SLOT = 16 * 1024
MARK = re.compile(rb'H720 (CRASH|DEBUG) OK len=([0-9A-F]{8}) crc=([0-9A-F]{8})(?: seq=([0-9A-F]{8}))? *\r\n')


def read_reports(data):
    reports = []
    # debug.log used 4 KB before task 119; only its first marker exists.
    for slot in range(4):
        base = slot * SLOT
        m = MARK.fullmatch(data[base:base + 64])
        if not m:
            continue
        size = 4096 if m[1] == b'DEBUG' and len(data) == 4096 else SLOT
        n, crc = int(m[2], 16), int(m[3], 16)
        limit = size - 64 - (64 if slot == 0 and m[4] else 0)
        body = data[base + 64:base + 64 + n]
        if n > limit or len(body) != n or zlib.crc32(body) & 0xFFFFFFFF != crc:
            continue
        reports.append(dict(slot=slot, seq=int(m[4], 16) if m[4] else 0,
                            kind=m[1].decode().lower(), body=body))
    if reports:
        newest = reports[0]['seq']
        for r in reports[1:]:
            if 0 < (r['seq'] - newest) & 0xFFFFFFFF < 0x80000000:
                newest = r['seq']
        reports.sort(key=lambda r: (newest - r['seq']) & 0xFFFFFFFF)
    elif data and not data.startswith(b'H720 '):
        # Original logs were plain text. Never treat damaged slot files as plain text.
        if data.startswith((b'HALO HD ', b'BUG040 ', b'HANG WATCHDOG ')):
            reports.append(dict(slot=0, seq=0, kind='debug' if data.startswith(b'HALO HD DEBUG') else 'crash', body=data.rstrip(b' \0')))
    return reports


CAPTURE_MAGIC = b'BUG040 CAPTURE1\n'
CAPTURE_SIZE = 256
DPC_NAMES = ('valid intr nsource trapped_addr data_lo data_hi class surface reg720 reg1a88 intr_en '
             'dma_put dma_get cache_put cache_get reg324c put region ring_i frame region_at_get rt z count').split()
REG_NAMES = 'edi esi ebx edx ecx eax ebp eip cs eflags esp ss'.split()


HANG_MAGIC = b'HANG REC v1 '
SYM_LINE = re.compile(r'^([0-9a-fA-F]{8}) [A-Za-z] (\S+)\s*$')


def load_symbols(builds_dir=None, tag=None, names_tsv=None):
    """Sorted [(addr, name)] for a build: builds/<tag>.nm (the C module) and builds/<tag>.map (the nasm labels), both 'addr type name' lines,
    plus re/names.tsv (the stock game's named addresses: column 0 '0x........', column 1 the name). Any file may be missing."""
    syms = {}
    if builds_dir and tag:
        for ext in ('.nm', '.map'):
            try:
                with open(os.path.join(builds_dir, tag + ext), errors='replace') as f:
                    for line in f:
                        m = SYM_LINE.match(line)
                        if m:
                            syms.setdefault(int(m[1], 16), m[2])
            except OSError:
                pass
    if names_tsv:
        try:
            with open(names_tsv, errors='replace') as f:
                for line in f:
                    c = line.split('\t')
                    if len(c) > 1 and re.fullmatch(r'0x[0-9a-fA-F]{8}', c[0]):
                        syms.setdefault(int(c[0], 16), c[1])
        except OSError:
            pass
    return sorted(syms.items())


def symbolize(addr, syms, reach=0x4000):
    """'name+0xOFF' for the nearest symbol at or below addr (within reach bytes), else ''."""
    if not syms or not 0x11000 <= addr < 0x08000000:
        return ''
    i = bisect.bisect_right(syms, (addr, '\U0010ffff')) - 1
    if i < 0 or addr - syms[i][0] > reach:
        return ''
    return '%s+0x%x' % (syms[i][1], addr - syms[i][0])


def _order_bc(words):
    """The 32-entry [frame code v1 v2] ring oldest -> newest: all-zero entries dropped, then rotated to start after the last frame descent (the wrap point)."""
    ents = [tuple(words[i:i + 4]) for i in range(0, len(words) - 3, 4)]
    ents = [e for e in ents if any(e)]
    cut = 0
    for i in range(1, len(ents)):
        if ents[i - 1][0] > ents[i][0]:
            cut = i
    return ents[cut:] + ents[:cut]


def parse_hang(body):
    """The text of src/dev/hang.c hg_text -> dict, or None when body is no hang record (D:\\crashes files carry a 'HANG SEQ=' first line: dropped)."""
    text = body.decode('latin-1')
    k = text.find('HANG REC v1 ')
    if k < 0:
        return None
    text = text[k:]
    m = re.match(r'HANG REC v1 build=(\S*) boot=([0-9A-F]{8})', text)
    if not m:
        return None
    r = dict(build=m[1], boot=int(m[2], 16))
    for key, a, b in re.findall(r'\b([a-z_0-9]+)=([0-9A-F]{8})(?::([0-9A-F]{8}))?', text[m.end():]):
        r[key] = (int(a, 16), int(b, 16)) if b else int(a, 16)
    sm = re.search(r'\nstack n=([0-9A-F]{8})((?:[ \r\n]+[0-9A-F]{8})*)', text)
    r['stack'] = [int(w, 16) for w in sm[2].split()][:int(sm[1], 16)] if sm else []
    bm = re.search(r'\nbc frame code v1 v2((?:[ \r\n]+[0-9A-F]{8})*)', text)
    r['bc'] = _order_bc([int(w, 16) for w in bm[1].split()]) if bm else []
    return r


def render_hang(body, syms=None):
    """A hang record as text with the interrupted EIP, the stack words and the breadcrumbs symbolized (syms = load_symbols())."""
    r = parse_hang(body)
    if r is None:
        return body
    S = lambda a: (' (' + symbolize(a, syms) + ')') if symbolize(a, syms) else ''
    g = lambda k: r.get(k, 0)
    out = ['HANG at build %s, boot %d' % (r['build'], r['boot']),
           'interrupted: eip=%08x%s cs=%08x eflags=%08x esp=%08x (irql %d, interrupts %s)' % (g('eip'), S(g('eip')), g('cs'), g('eflags'), g('esp'), g('irql'), 'on' if g('eflags') & 0x200 else 'OFF'),
           'registers: eax=%08x ecx=%08x edx=%08x' % (g('eax'), g('ecx'), g('edx')),
           'watchdog: beat=%d idle=%ds limit=%ds hold=%d fx_busy=%d ints=%d fired=%d mode=%08x stage=%d tick=%d halo_holds=%06x kern=%08x%s' % (
               g('beat'), g('idle_s'), g('limit_s'), g('hold'), g('fx_busy'), g('ints'), g('fired'), g('mode'), g('stage'), g('tick'), g('halo'), g('kern'), S(g('kern')))]
    for nm in ('idt30', 'idt2'):
        lo, hi = g(nm) if isinstance(g(nm), tuple) else (0, 0)
        out.append('%s: handler=%08x selector=%04x type=%04x%s' % (nm, (lo & 0xFFFF) | (hi & 0xFFFF0000), lo >> 16, hi & 0xFFFF, S((lo & 0xFFFF) | (hi & 0xFFFF0000))))
    out.append('stack (%d words from esp):' % len(r['stack']))
    for i, w in enumerate(r['stack']):
        out.append('  [%02d] %08x%s' % (i, w, S(w)))
    out.append('breadcrumbs, oldest first (frame code v1 v2):')
    for e in r['bc']:
        out.append('  %08x %08x %08x %08x' % e)
    return ('\n'.join(out) + '\n').encode()


def render_report(body, syms=None):
    """Render task 131b's bounded binary prefix; legacy text remains byte-for-byte unchanged. A hang record (#594) is decoded and symbolized.

    Slot CRC validation happens before rendering. The prefix and text share the persistent
    record's length/CRC, so neither can silently survive a torn copy independently.
    """
    if body.startswith(HANG_MAGIC):
        return render_hang(body, syms)
    if not body.startswith(CAPTURE_MAGIC):
        return body
    if len(body) < CAPTURE_SIZE:
        return b'BUG040 capture truncated\n'
    b = struct.unpack_from('<64I', body)
    text = body[CAPTURE_SIZE:]
    first, _, rest = text.partition(b'\n')
    lines = []
    if b[6] > 256 or b[11] > 16 or b[9] > 256:
        lines.append('capture invalid bounds')
    else:
        lines.append('capture recorder_sp=%08x stack_base=%08x readable_dwords=%08x' % b[4:7])
        lines.append('context candidate=%08x flags=%08x matches=%08x (stack scan; p4 not dereferenced)' % b[7:10])
        if b[7]:
            lines.append('saved candidate ' + ' '.join('%s=%08x' % (n, v) for n, v in zip(REG_NAMES, b[12:24])))
        else:
            lines.append('saved candidate registers unavailable')
        lines.append('capture recorder stack from %08x: ' % b[4] + ' '.join('%08x' % v for v in b[24:24 + min(b[6], 16)]))
        lines.append('capture saved stack from %08x dwords=%08x: ' % b[10:12] + ' '.join('%08x' % v for v in b[40:40 + b[11]]))
    # Give the newest candidate descriptive names, retaining the raw array for old readers.
    match = re.search(rb'^gown fatal-candidate((?: [0-9a-fA-F]{8}){24})$', text, re.M)
    if match:
        vals = [int(v, 16) for v in match[1].split()]
        lines.append('nv2a fatal-candidate ' + ' '.join('%s=%08x' % (n, v) for n, v in zip(DPC_NAMES, vals)))
        lines.append('nv2a fatal-candidate method=%04x channel=%x subchannel=%x' %
                     (vals[3] & 0x1FFC, (vals[3] >> 20) & 31, (vals[3] >> 16) & 7))
    return first + b'\n' + ('\n'.join(lines) + '\n').encode() + rest


def main(argv):
    """crashlog.py FILE [--builds DIR] [--names re/names.tsv]: FILE is a pulled D:\\crash.log (every valid slot, newest first) or one D:\\crashes report
    (crash0001.txt / crash0002.txt). A hang record is decoded; its build tag picks builds/<tag>.{nm,map} (default DIR: builds/ next to tools/)."""
    here = os.path.dirname(os.path.abspath(__file__))
    args = list(argv)
    opt = {}
    for k in ('--builds', '--names'):
        if k in args:
            i = args.index(k)
            opt[k] = args[i + 1]
            del args[i:i + 2]
    if len(args) != 1:
        print(main.__doc__)
        return 2
    data = open(args[0], 'rb').read()
    reports = [r['body'] for r in read_reports(data)]
    if not reports and data:
        reports = [data]                      # a D:\crashes report: one plain text file
    for body in reports:
        h = parse_hang(body)
        syms = load_symbols(opt.get('--builds', os.path.join(here, '..', 'builds')), h['build'] if h else None,
                            opt.get('--names', os.path.join(here, '..', 're', 'names.tsv')))
        sys.stdout.write(render_report(body if not h else body[body.find(HANG_MAGIC):], syms).decode('latin-1') + '\n')
    return 0


def save_reports(data, directory, prefix=None):
    """Archive every valid slot, newest first, without replacing same-second PC copies."""
    os.makedirs(directory, exist_ok=True)
    saved = []
    stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    now = time.time()
    for order, r in enumerate(read_reports(data)):
        stem = '%s_%s' % (prefix or r['kind'], stamp)
        i = 0
        while True:
            path = os.path.join(directory, stem + ('_%d' % i if i else '') + '.txt')
            try:
                with open(path, 'xb') as f:
                    f.write(render_report(r['body']))
                break
            except FileExistsError:
                i += 1
        os.utime(path, (now - order * 0.001, now - order * 0.001))
        saved.append(path)
    return saved


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
