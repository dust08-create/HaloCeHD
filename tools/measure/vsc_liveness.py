#!/usr/bin/env python3
"""vsc_liveness.py - task 030 (SEAM stage 0, RE R-C): which NV2A vertex-constant slots a mod pass may overwrite after
gm_post without a shadow to restore them from. Static over the retail xbe; the selector tables come from running
Halo's own selector prologue 0x658D0 in unicorn (emulator evidence for the type -> shader mapping).

  python3 tools/measure/vsc_liveness.py [--xbe base/defaultHaloCE.xbe] [-v]

1. Decodes the microcode of all 0x43 vertex programs (table 0x1F91E0: {decl, microcode, handle, size}; header word +2 =
   instruction count; 16-byte instructions, field layout as xemu's nv2a vsh decoder) and lists the hw constant slots
   each instruction reads (A / B / C operand mux = 3 for an operand the MAC / ILU opcode uses), separately the
   a0.x-relative bases (c[a0.x + base]), and any constant writes (none expected).
2. Runs 0x658D0's prologue per shader type 0..0x41 (stop at the lookup 0x65A22: EAX = the type's s16 table, ECX = its
   columns) and reads each type's shader set (entries up to the next table).
3. Lists every direct call of SetVertexShaderConstant 0x183F90 with its user index / count when they are immediates
   (hw = index + 96), and every 0x658D0 call with its type immediate, grouped by the enclosing function (prof_attr's
   function-start heuristic) and its direct callees (2 levels) as that family's setup.
4. Reports: slots no program reads (free unconditionally), slots read by the programs that can run after gm_post in the
   same window (types picked from the post-hook draw sites, see POST below), and per family the absolute reads its
   setup (function + callees) does not write itself (they rely on a value left by an earlier draw: NOT free).
"""
import sys, os, struct, argparse, bisect, collections
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from prof_attr import load_xbe, func_starts, ROOT
import capstone
from unicorn import Uc, UC_ARCH_X86, UC_MODE_32, UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_ESP, UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EIP

ap = argparse.ArgumentParser(); ap.add_argument('--xbe', default=os.path.join(ROOT, 'base', 'defaultHaloCE.xbe'))
ap.add_argument('-v', action='store_true'); A = ap.parse_args()
SECS = load_xbe(A.xbe)
def rd(a, n):
    for nm, va, vs, dt in SECS:
        if va <= a < va + vs:
            b = dt[a - va:a - va + n]; return b + bytes(n - len(b))
    return bytes(n)
u32 = lambda a: struct.unpack('<I', rd(a, 4))[0]
MD = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)

# ---- 1. microcode ----
def fld(t, dw, pos, n): return (t[dw] >> pos) & ((1 << n) - 1)
MACIN = {1: 'A', 2: 'AB', 3: 'AC', 4: 'ABC', 5: 'AB', 6: 'AB', 7: 'AB', 8: 'AB', 9: 'AB', 10: 'AB', 11: 'AB', 12: 'AB', 13: 'A'}
NSH = 0x43
PROG = {}
for i in range(NSH):
    mc = u32(0x1F91E0 + 16 * i + 4); n = (u32(mc) >> 16) & 0xFFFF
    reads, rel, cw = set(), set(), []
    for k in range(n):
        t = struct.unpack('<4I', rd(mc + 4 + 16 * k, 16))
        mac, ilu, c = fld(t, 1, 21, 4), fld(t, 1, 25, 3), fld(t, 1, 13, 8)
        mux = {'A': fld(t, 2, 26, 2), 'B': fld(t, 2, 11, 2), 'C': fld(t, 3, 28, 2)}
        used = set(MACIN.get(mac, '')) | ({'C'} if ilu else set())
        if any(mux[x] == 3 for x in used): (rel if fld(t, 3, 1, 1) else reads).add(c)
        if fld(t, 3, 12, 4) and not fld(t, 3, 11, 1): cw.append(fld(t, 3, 3, 8))
    PROG[i] = dict(n=n, reads=reads, rel=rel, cw=cw)

# ---- 2. selector tables (unicorn: Halo's own 0x658D0 prologue) ----
mu = Uc(UC_ARCH_X86, UC_MODE_32); mu.mem_map(0, 0x500000)
for nm, va, vs, dt in SECS: mu.mem_write(va, dt[:max(0, min(len(dt), 0x500000 - va))])
STK = 0x4F0000
def sel_table(ty):
    sp = STK + 0x8000; mu.mem_write(sp, struct.pack('<4I', 0x4FFFF0, ty, 0, 0)); mu.reg_write(UC_X86_REG_ESP, sp)
    out = {}
    def h(uc, ad, sz, ud):
        if ad == 0x65A22: out['t'] = (uc.reg_read(UC_X86_REG_EAX), uc.reg_read(UC_X86_REG_ECX) & 0xFFFF); uc.emu_stop()
    hh = mu.hook_add(UC_HOOK_CODE, h, begin=0x65A22, end=0x65A22)
    try: mu.emu_start(0x658D0, 0x4FFFF0, count=200)
    except Exception: pass
    mu.hook_del(hh); return out.get('t')
TAB = {ty: sel_table(ty) for ty in range(0x42)}
bases = sorted(set(t[0] for t in TAB.values() if t))
TYPESH = {}
for ty, t in TAB.items():
    if not t: continue
    i = bases.index(t[0]); end = bases[i + 1] if i + 1 < len(bases) else t[0] + 2 * t[1]
    TYPESH[ty] = sorted(set(x for x in struct.unpack('<%dh' % ((end - t[0]) // 2), rd(t[0], end - t[0])) if 0 <= x < NSH))

# ---- 3. call sites ----
STARTS, CODE = func_starts(SECS)
STARTS = sorted(STARTS)
def fstart(a): return STARTS[bisect.bisect_right(STARTS, a) - 1]
def fend(a): i = bisect.bisect_right(STARTS, a); return STARTS[i] if i < len(STARTS) else a + 0x1000
text = next((va, dt) for nm, va, vs, dt in SECS if nm == '.text')
def calls_to(tgt):
    va, dt = text; out = []
    for i in range(len(dt) - 5):
        if dt[i] == 0xE8 and (va + i + 5 + struct.unpack_from('<i', dt, i + 1)[0]) & 0xFFFFFFFF == tgt: out.append(va + i)
    return out
def pushes_before(site, k=3):
    """the immediates of the k pushes right before a call (None for a register push), nearest first"""
    for back in range(64, 0, -1):
        ins = list(MD.disasm(rd(site - back, back + 5), site - back))
        if not ins or ins[-1].address != site: continue
        out = []
        for x in reversed(ins[:-1]):
            if x.mnemonic == 'push':
                try: out.append(int(x.op_str, 0) & 0xFFFFFFFF)
                except ValueError: out.append(None)
                if len(out) == k: break
        return out
    return []
def callees(f):
    va, dt = text; out = set()
    for a in range(f, fend(f) - 5):
        o = a - va
        if 0 <= o < len(dt) - 5 and dt[o] == 0xE8:
            t = (a + 5 + struct.unpack_from('<i', dt, o + 1)[0]) & 0xFFFFFFFF
            if va <= t < va + len(dt): out.add(t)
    return out
VSC = []
for s in calls_to(0x183F90):
    p = pushes_before(s, 3)
    idx = p[0] if p else None; cnt = p[2] if len(p) > 2 else None
    hw = (idx - 0x100000000 + 96 if idx and idx >= 0x80000000 else idx + 96 if idx is not None else None)
    VSC.append(dict(site=s, f=fstart(s), hw=hw, n=cnt))
SEL = []
for s in calls_to(0x658D0):
    p = pushes_before(s, 1); SEL.append(dict(site=s, f=fstart(s), ty=p[0] if p else None))
WR = collections.defaultdict(list)
for v in VSC: WR[v['f']].append(v)
def setup_writes(f, depth=2):
    seen, frontier, out = {f}, {f}, []
    for _ in range(depth + 1):
        nxt = set()
        for g in frontier:
            out += WR.get(g, [])
            for c in callees(g):
                if c not in seen and c != 0x183F90: seen.add(c); nxt.add(c)
        frontier = nxt
    return out

# ---- 4. report ----
allreads = set().union(*(p['reads'] for p in PROG.values()))
allrel = set().union(*(p['rel'] for p in PROG.values()))
print('programs: %d; constant writes inside programs: %s' % (NSH, [i for i in PROG if PROG[i]['cw']] or 'none'))
print('relative (a0.x) bases: %s (by %s)' % (sorted(allrel), sorted(i for i in PROG if PROG[i]['rel'])))
print('absolute reads, union: %s' % sorted(allreads))
never = [s for s in range(192) if s not in allreads and not any(b <= s <= 183 for b in allrel if b >= 60) and not any(b <= s <= 27 for b in allrel if b < 60)]
print('never read by any program (absolute or relative within the written tables): %s' % never)
print('screen-space programs (no hw 0..3 read): %s' % [i for i in PROG if not PROG[i]['reads'] & {0, 1, 2, 3}])
for i in sorted(PROG):
    if A.v: print('  sh %2d n %2d reads %s rel %s' % (i, PROG[i]['n'], sorted(PROG[i]['reads']), sorted(PROG[i]['rel'])))
print('\nSetVertexShaderConstant sites: %d (immediate index: %d)' % (len(VSC), sum(v['hw'] is not None for v in VSC)))
hist = collections.Counter((v['hw'], v['n']) for v in VSC)
print('  (hw, count): ' + ', '.join('%s x%s: %d' % (k[0], k[1], c) for k, c in sorted(hist.items(), key=lambda kv: (kv[0][0] if kv[0][0] is not None else 999))))
written = set()
for v in VSC:
    if v['hw'] is not None and isinstance(v['n'], int) and v['n'] < 64: written |= set(range(v['hw'], v['hw'] + v['n']))
print('  slots with a static immediate write: %s' % sorted(written))
print('\nfamilies (0x658D0 sites): type -> shaders; absolute reads its setup does not write (hw 0..7 = window begin, 58/59 = viewport excluded)')
rely = collections.defaultdict(set)
for s in SEL:
    sh = TYPESH.get(s['ty'], []) if s['ty'] is not None else list(PROG)
    rd_ = set().union(*(PROG[i]['reads'] for i in sh)) if sh else set()
    wr = set(); var = []
    for v in setup_writes(s['f']):
        if v['hw'] is None or not isinstance(v['n'], int) or v['n'] >= 64: var.append(v); continue
        wr |= set(range(v['hw'], v['hw'] + v['n']))
    miss = sorted(x for x in rd_ - wr if x > 7 and x not in (58, 59))
    for x in miss: rely[x].add(s['site'])
    print('  site %06x f %06x type %s shaders %s: writes %s%s; unwritten reads %s' % (s['site'], s['f'], s['ty'], sh,
          sorted(wr), ' + %d variable' % len(var) if var else '', miss))
print('\nslots some family reads without writing them in its setup (value left by an earlier draw): %s' % sorted(rely))
