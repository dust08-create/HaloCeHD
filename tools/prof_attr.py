#!/usr/bin/env python3
"""prof_attr.py - attribute sampling-profiler samples (prof.c ring dump: u32 EIPs) to functions.

  python3 tools/prof_attr.py telemetry/prof/X.bin [--syms builds/v2.15-telem56.syms] [--top 60] [--n N]

Function starts in the retail image come from a call-target scan (E8 rel32 into code), the alignment/padding
heuristic (16-byte aligned address after ret + CC/90 padding), re/names.tsv names, and the build's OCC_ / asm
syms for the cave. Kernel addresses (>= 0x80000000) are bucketed as 'kernel'.
"""
import sys, struct, bisect, argparse, os, re, collections
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(ROOT, 'tools', 're'))
from knowledge import read_names

def load_xbe(path):
    d = open(path, 'rb').read()
    base = struct.unpack_from('<I', d, 0x104)[0]
    ns = struct.unpack_from('<I', d, 0x11C)[0]; sh = struct.unpack_from('<I', d, 0x120)[0] - base
    secs = []
    for i in range(ns):
        fl, va, vs, ra, rs, nm = struct.unpack_from('<IIIIII', d, sh + i * 56)
        no = nm - base; name = d[no:d.index(b'\0', no)].decode()
        secs.append((name, va, vs, d[ra:ra + rs]))
    return secs

CODE = ('.text', 'D3D', 'D3DX', 'DSOUND', 'XNET', 'BINK', 'XPP')

def func_starts(secs):
    code = [(n, va, data) for n, va, vs, data in secs if n in CODE or n.startswith('BINK')]
    def incode(a): return any(va <= a < va + len(dt) for n, va, dt in code)
    starts = set()
    for n, va, dt in code:
        for i in range(len(dt) - 5):
            if dt[i] == 0xE8:
                t = va + i + 5 + struct.unpack_from('<i', dt, i + 1)[0]
                if incode(t): starts.add(t)
        # aligned address after ret + padding
        for i in range(16, len(dt), 16):
            p = dt[i - 1]
            if p in (0xCC, 0x90):
                j = i - 1
                while j > 0 and dt[j] in (0xCC, 0x90): j -= 1
                if dt[j] == 0xC3 or (j >= 2 and dt[j - 2] == 0xC2):
                    starts.add(va + i)
            elif p == 0xC3 and dt[i] in (0x55, 0x56, 0x53, 0x57, 0x83, 0x8B, 0x51, 0x6A, 0x81, 0xA1, 0xD9):
                starts.add(va + i)
        starts.add(va)
    return starts, code

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('bin'); ap.add_argument('--syms', default=None); ap.add_argument('--top', type=int, default=60)
    ap.add_argument('--n', type=int, default=0); ap.add_argument('--exclude', default='')
    a = ap.parse_args()
    raw = open(a.bin, 'rb').read()
    s = list(struct.unpack('<%dI' % (len(raw) // 4), raw))
    if a.n: s = s[:a.n]
    s = [x for x in s if x]
    if a.exclude:
        ex = [tuple(int(v, 16) for v in r.split('-')) for r in a.exclude.split(',')]
        s = [x for x in s if not any(lo <= x < hi for lo, hi in ex)]
    secs = load_xbe(os.path.join(ROOT, 'base', 'defaultHaloCE.xbe'))
    starts, code = func_starts(secs)
    names = {}
    for row in read_names(os.path.join(ROOT, 're', 'names.tsv')):
        if row['kind'] == 'func':
            addr = int(row['addr'], 16)
            names[addr] = row['name']
            starts.add(addr)
    cave = {}
    syms = a.syms
    if not syms:
        bl = sorted([f for f in os.listdir(os.path.join(ROOT, 'builds')) if f.endswith('.syms')],
                    key=lambda f: os.path.getmtime(os.path.join(ROOT, 'builds', f)))
        syms = os.path.join(ROOT, 'builds', bl[-1])
    for ln in open(syms):
        m = re.match(r'(\S+)\s+equ\s+0x([0-9a-fA-F]+)', ln)
        if m:
            v = int(m.group(2), 16)
            if 0x3B5000 <= v < 0x445000: cave.setdefault(v, m.group(1))
    mp = syms[:-5] + '.map'
    if os.path.exists(mp):
        sec = False
        for ln in open(mp):
            if ln.startswith('---- Section'): sec = True; continue
            m = re.match(r'\s+([0-9A-F]+)\s+([0-9A-F]+)\s+(\S+)$', ln)
            if sec and m and '.' not in m.group(3):
                v = int(m.group(2), 16)
                if 0x3B5000 <= v < 0x445000: cave[v] = m.group(3)
    st = sorted(starts); cs = sorted(cave)
    cnt = collections.Counter(); secc = collections.Counter()
    def secname(x):
        for n, va, vs, dt in secs:
            if va <= x < va + max(vs, len(dt)): return n
        if 0x3B5000 <= x < 0x445000: return 'CAVE'
        if x >= 0x80000000: return 'kernel'
        return 'other'
    for x in s:
        sn = secname(x); secc[sn] += 1
        if sn == 'CAVE':
            i = bisect.bisect_right(cs, x) - 1
            cnt['cave:' + (cave[cs[i]] if i >= 0 else '?')] += 1
        elif sn == 'kernel':
            cnt['kernel:%05x' % (x >> 8 & 0xFFFFF)] += 1
        elif sn in ('other',):
            cnt['other:%x' % (x & ~0xFFF)] += 1
        else:
            i = bisect.bisect_right(st, x) - 1; f = st[i]
            cnt['%s:%06x %s' % (sn, f, names.get(f, ''))] += 1
    N = len(s)
    print('samples %d' % N)
    for k, v in secc.most_common(): print('  %-10s %6d %5.1f%%' % (k, v, 100.0 * v / N))
    print()
    acc = 0
    for k, v in cnt.most_common(a.top):
        acc += v
        print('%6d %5.2f%% %6.1f%%  %s' % (v, 100.0 * v / N, 100.0 * acc / N, k))

if __name__ == '__main__': main()
