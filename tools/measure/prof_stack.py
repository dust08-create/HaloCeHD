#!/usr/bin/env python3
"""prof_stack.py - inclusive (call-stack) attribution of telem57+ profiler records.

  python3 tools/measure/prof_stack.py REC.bin [--sh 5] [--syms builds/X.syms] [--top 60] [--root ADDR] [--callers FUNC]

Record = [EIP, return-address candidates...] (prof.c). The chain is validated: a candidate r is accepted when
the call before r is a direct call whose target is the function holding the current frame's pc (strong function
starts = direct call targets), or an indirect call (accepted unverified). Stale return addresses in dead stack
slots almost always fail the direct-call check.
"""
import sys, os, struct, bisect, argparse, collections
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # B4: libs (prof_run, ...) stay in tools/
import prof_attr as PA

class Img:
    def __init__(s, syms):
        s.secs = PA.load_xbe(os.path.join(PA.ROOT, 'base', 'defaultHaloCE.xbe'))
        s.code = [(n, va, dt) for n, va, vs, dt in s.secs if n in PA.CODE or n.startswith('BINK')]
        starts, _ = PA.func_starts(s.secs)
        s.strong = set()
        for n, va, dt in s.code:
            for i in range(len(dt) - 5):
                if dt[i] == 0xE8:
                    t = va + i + 5 + struct.unpack_from('<i', dt, i + 1)[0]
                    if s.incode(t): s.strong.add(t)
        s.names = {}
        for ln in open(os.path.join(PA.ROOT, 're', 'symbols.tsv')):
            if ln.startswith('#') or not ln.strip(): continue
            f = ln.rstrip('\n').split('\t')
            if len(f) >= 3 and f[2] == 'func': s.names[int(f[0], 16)] = f[1]; starts.add(int(f[0], 16))
        s.cave = {}
        import re
        mp = syms[:-5] + '.map'
        for ln in open(syms):
            m = re.match(r'(\S+)\s+equ\s+0x([0-9a-fA-F]+)', ln)
            if m and 0x3B5000 <= int(m.group(2), 16) < 0x445000: s.cave.setdefault(int(m.group(2), 16), m.group(1))
        nmf = syms[:-5] + '.nm'
        if os.path.exists(nmf):
            for ln in open(nmf):
                f = ln.split()
                if len(f) == 3 and f[1] in 'tT': s.cave[int(f[0], 16)] = 'c:' + f[2]
        sec = False
        for ln in open(mp):
            if ln.startswith('---- Section'): sec = True; continue
            m = re.match(r'\s+([0-9A-F]+)\s+([0-9A-F]+)\s+(\S+)$', ln)
            if sec and m and '.' not in m.group(3) and 0x3B5000 <= int(m.group(2), 16) < 0x445000: s.cave[int(m.group(2), 16)] = m.group(3)
        s.cavebytes = b''
        for n, va, vs, dt in PA.load_xbe(syms[:-5] + '.xbe'):
            if va == 0x3B5000: s.cavebytes = dt
        s.cfn = sorted(s.cave)
        import array
        allf = set(starts) | set(s.cave)
        s.taken = set()
        for blob in [dt for n, va, vs, dt in s.secs] + [s.cavebytes]:
            for k in range(4):
                b = blob[k:]; b = b[:len(b) // 4 * 4]
                arr = array.array('I'); arr.frombytes(b)
                s.taken.update(v for v in set(arr) if v in allf)
        s.taken.update(v for v in s.cave if not s.cave[v].startswith('c:'))   # asm cave routines: entered via hooks
        s.starts = sorted(starts | s.strong); s.sl = sorted(s.strong); s.cl = sorted(s.cave)
    def incode(s, a): return any(va <= a < va + len(dt) for n, va, dt in s.code)
    def byte(s, a):
        if 0x3B5000 <= a < 0x445000:
            o = a - 0x3B5000
            return s.cavebytes[o] if o < len(s.cavebytes) else None
        for n, va, dt in s.code:
            if va <= a < va + len(dt): return dt[a - va]
        return None
    def func(s, a):
        if 0x3B5000 <= a < 0x445000:
            i = bisect.bisect_right(s.cl, a) - 1; return s.cl[i] if i >= 0 else 0x3B5000
        if a >= 0x80000000: return 0x80000000
        i = bisect.bisect_right(s.starts, a) - 1; return s.starts[i] if i >= 0 else 0
    def sfunc(s, a):
        i = bisect.bisect_right(s.sl, a) - 1; return s.sl[i] if i >= 0 else 0
    def name(s, f):
        if f in s.cave: return 'cave:' + s.cave[f]
        if f == 0x80000000: return 'kernel'
        return '%06x %s' % (f, s.names.get(f, PA_D3D.get(f, '')))
    def call_target(s, r):
        """('d', target) for E8 rel32 before r, ('i', None) for FF /2 forms, None if not a call"""
        b5 = s.byte(r - 5)
        if b5 == 0xE8:
            d = bytes(s.byte(r - 4 + k) for k in range(4)); return ('d', r + struct.unpack('<i', d)[0])
        for back, mo in ((2, 1), (3, 2), (6, 5)):
            if s.byte(r - back) == 0xFF and (s.byte(r - mo) or 0) & 0x38 == 0x10: return ('i', None)
        return None

PA_D3D = {0x184E50: 'D3D_state_save', 0x184FE0: 'D3D_state_restore', 0x1812C0: 'D3D_SetRenderTarget', 0x1830A0: 'D3D_Clear',
          0x188660: 'D3D_StartPush', 0x188680: 'D3D_MakeSpace', 0x188180: 'D3D_KickOff', 0x1842D0: 'D3D_DrawIndexedVertices',
          0x184230: 'D3D_DrawVertices', 0x183EB0: 'D3D_SetVertexShader', 0x1873A0: 'D3D_PrepareForDraw', 0x1820F0: 'D3D_SetRenderStateNotInline'}

def lib_sec(a):
    if 0x180E40 <= a < 0x1925C0: return 'D3D'
    if 0x192C80 <= a < 0x1D6620: return 'LIB'      # DSOUND / XNET / BINK / XPP
    return None

def walk(img, rec):
    pc = rec[0]; chain = [img.func(pc)]; cur = pc
    for r in rec[1:]:
        if not r: break
        ct = img.call_target(r)
        if not ct: continue
        if ct[0] == 'd':
            t = ct[1]
            incave = 0x3B5000 <= cur < 0x445000
            if not (t == img.sfunc(cur) or t == img.func(cur) or (incave and 0x3B5000 <= t <= cur and img.func(t) == t and cur - t < 0x2000 and not any(t < c <= cur for c in img.cfn))): continue
        else:
            if cur < 0x80000000 and img.func(cur) not in img.taken and img.sfunc(cur) not in img.taken: continue
            # an indirect call from a library section (D3D / DSOUND / XNET / XPP / BINK) only into that section or kernel
            ls = lib_sec(r)
            if ls and lib_sec(cur) != ls and cur < 0x80000000: continue
        chain.append(img.func(r)); cur = r
    return chain

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('bin', nargs='+'); ap.add_argument('--sh', type=int, default=5); ap.add_argument('--syms', default='builds/v2.15-telem57.syms')
    ap.add_argument('--top', type=int, default=60); ap.add_argument('--callers', default=None); ap.add_argument('--callees', default=None)
    ap.add_argument('--exclude', default='3ca951-3cab00,bb060-bb160,8001e019-8001e040', help='EIP ranges (hex) treated as idle / burn')
    ap.add_argument('--tree', default=None, help='print the callee tree under this function (hex start)')
    ap.add_argument('--topdown', type=float, default=0, help='print the top-down call tree (threshold %%)')
    ap.add_argument('--maxd', type=int, default=14)
    a = ap.parse_args()
    img = Img(os.path.join(PA.ROOT, a.syms))
    RW = 1 << a.sh; recs = []
    for fn in a.bin:
        raw = open(fn, 'rb').read()
        recs += [struct.unpack_from('<%dI' % RW, raw, o) for o in range(0, len(raw) - 4 * RW + 1, 4 * RW)]
    recs = [r for r in recs if r[0]]
    ex = [tuple(int(v, 16) for v in x.split('-')) for x in a.exclude.split(',') if x]
    idle = [r for r in recs if any(lo <= r[0] < hi for lo, hi in ex)]
    work = [r for r in recs if not any(lo <= r[0] < hi for lo, hi in ex)]
    print('records %d, idle/burn %d, work %d' % (len(recs), len(idle), len(work)))
    incl = collections.Counter(); excl = collections.Counter(); edges = collections.Counter(); depth = collections.Counter()
    chains = []
    for r in work:
        ch = walk(img, r); chains.append(ch); depth[len(ch)] += 1
        excl[ch[0]] += 1
        for f in set(ch): incl[f] += 1
        for i in range(len(ch) - 1): edges[(ch[i + 1], ch[i])] += 1
    N = len(work)
    if a.topdown: tree(img, chains, N, a.topdown, a.maxd); return
    print('chain depth histogram:', sorted(depth.items()))
    print('\n== inclusive (%% of work samples), exclusive')
    for f, v in incl.most_common(a.top):
        print('%5.1f%% %5.1f%%  %s' % (100.0 * v / N, 100.0 * excl[f] / N, img.name(f)))
    if a.callers:
        t = int(a.callers, 16); print('\n== callers of', img.name(t))
        for (c, e), v in edges.most_common():
            if e == t: print('%5.1f%%  %s' % (100.0 * v / N, img.name(c)))
    if a.callees or a.tree:
        t = int(a.callees or a.tree, 16)
        print('\n== callees of', img.name(t), '(inclusive within this caller)')
        sub = collections.Counter(); tot = 0
        for ch in chains:
            if t in ch:
                tot += 1; i = ch.index(t)
                if i == 0: sub['(self)'] += 1
                else: sub[ch[i - 1]] += 1
        for f, v in sub.most_common(40):
            print('%5.1f%% (of %s: %5.1f%%)  %s' % (100.0 * v / N, img.name(t)[:20], 100.0 * v / max(tot, 1), f if f == '(self)' else img.name(f)))


def tree(img, chains, N, thr=0.6, maxd=14):
    root = {}
    for ch in chains:
        node = root
        for f in reversed(ch):
            e = node.setdefault(f, [0, {}]); e[0] += 1; node = e[1]
    def pr(node, d):
        for f, (v, sub) in sorted(node.items(), key=lambda kv: -kv[1][0]):
            if 100.0 * v / N < thr or d > maxd: continue
            print('%s%5.1f%%  %s' % ('  ' * d, 100.0 * v / N, img.name(f)))
            pr(sub, d + 1)
    pr(root, 0)

if __name__ == '__main__': main()
