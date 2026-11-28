#!/usr/bin/env python3
"""prof_sum.py SYMS FILE... : per file: records, idle %, burn %, work %, and the exclusive % of chosen C/asm functions."""
import sys, struct, bisect, os, collections
syms = sys.argv[1]; files = sys.argv[2:]
fn = []
for l in open(syms[:-5] + '.nm'):
    f = l.split()
    if len(f) == 3 and f[1] in 'tT': fn.append((int(f[0], 16), f[2]))
import re
sec = False
for l in open(syms[:-5] + '.map'):
    if l.startswith('---- Section'): sec = True; continue
    m = re.match(r'\s+([0-9A-F]+)\s+([0-9A-F]+)\s+(\S+)$', l)
    if sec and m and '.' not in m.group(3): fn.append((int(m.group(2), 16), m.group(3)))
fn.sort(); ks = [a for a, _ in fn]
def name(e):
    if 0x3B5000 <= e < 0x445000:
        i = bisect.bisect_right(ks, e) - 1; return fn[i][1]
    if 0xbb060 <= e < 0xbb160 or 0x8001e019 <= e < 0x8001e040: return 'IDLE'
    return 'game' if e < 0x80000000 else 'kernel'
for f in files:
    raw = open(f, 'rb').read(); c = collections.Counter()
    for o in range(0, len(raw), 256): c[name(struct.unpack_from('<I', raw, o)[0])] += 1
    n = sum(c.values()); burn = c['telem_burn_pt']; idle = c['IDLE']; work = n - burn - idle
    top = [(k, v) for k, v in c.most_common() if k not in ('IDLE', 'telem_burn_pt', 'game', 'kernel')][:5]
    print('%-34s n %5d idle %5.1f%% burn %5.1f%% work %5.1f%% | %s' % (os.path.basename(f), n, 100. * idle / n, 100. * burn / n, 100. * work / n,
          ' '.join('%s %.1f%%' % (k, 100. * v / max(work, 1)) for k, v in top)))
