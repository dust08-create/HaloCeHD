#!/usr/bin/env python3
"""Read task 077/119 crash.log / debug.log history (and legacy plain/single-slot logs).
The header is a hint only: a reset can tear it after the slot was committed.
Only complete, bounded bodies whose CRC matches are returned, newest first.
"""
import datetime
import os
import re
import struct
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


def render_report(body):
    """Render task 131b's bounded binary prefix; legacy text remains byte-for-byte unchanged.

    Slot CRC validation happens before rendering. The prefix and text share the persistent
    record's length/CRC, so neither can silently survive a torn copy independently.
    """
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
