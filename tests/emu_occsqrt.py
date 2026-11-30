#!/usr/bin/env python3
"""#170 (child of #137, D-arch-31): the occ object bound cache takes ONE sqrtss, not a 30-step Newton loop.
Drives the real compiled occ_part (-> part_info, which fills the part cache entry's centre and radius from the part's vertex data)
in the emulator and reads the cache entry back. The reference is the OLD loop (30 Newton steps, float32 divss / addss, then *1.001f
+0.001f), modelled here in float32 and, with --base, also the real OLD build's cache entry bit for bit.
 A. sweep of cache fills (axis spans, random 3-D clouds, one 65535-vertex part): |new - old| <= 1 ulp; new == the correctly rounded
    sqrtss result exactly (what kills rsqrtss-without-Newton or a dropped sqrt); old model == old build (--base)
 B. one scripted scene of parts through occ_part: the culler counters (occ_st) equal the OLD build's, counter by counter (--base)
usage: emu_occsqrt.py build.xbe [build.map] [--base base.xbe base.map]"""
import sys, struct, os, re, random, math
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
ARGV = sys.argv[:]
BASE = None
if '--base' in ARGV:
    i_ = ARGV.index('--base'); BASE = ARGV[i_ + 1:i_ + 3]; del sys.argv[i_:i_ + 3]
if len(sys.argv) == 2: sys.argv.append(os.path.splitext(sys.argv[1])[0] + '.map')
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)

fails = []
def check(name, ok, info=''):
    print('  %-112s %s %s' % (name, 'OK' if ok else 'FAIL', info if not ok else ''))
    if not ok: fails.append(name)
    return ok
F = lambda *v: struct.pack('<%df' % len(v), *v)
f32 = lambda x: struct.unpack('<f', struct.pack('<f', x))[0]
def ordered(x): b = struct.unpack('<i', struct.pack('<f', x))[0]; return b if b >= 0 else -0x80000000 - b
def ulp(a, b): return abs(ordered(a) - ordered(b))
ZB, LOGB, CBUF, SCT, RBC, PCB = 0x80D80000, 0x80B00000, 0x80F00000, 0x80C00000, 0x82000000, 0x80E50000
MATS, CTX, PART, VB = 0x80E40000, 0x80E41000, 0x80E42000, 0x80E43000     # PART + 0x80: the D3D vertex buffer header
BIG, BIGV = 0x83000000, 0x03000000                                       # a 2.2 MB vertex area (own mapping): virtual, physical
PSZ = 36                                                                 # struct pinfo: part vphys c[3] r m0 m1 ok (9 x u32; the source comment says 40 B)

def build_env(xbe, mapf):
    E = Emu(xbe, mapf)
    for _l in open(os.path.splitext(mapf)[0] + '.syms'):
        _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
        if _m and _m.group(1) not in E.S: E.S[_m.group(1)] = int(_m.group(2), 16)
    return E

_st = open(os.path.join(os.path.dirname(__file__), '..', 'src', 'occ.c')).read().split('struct occ_stats {', 1)[1].split('};', 1)[0]
_st = re.sub(r'/\*.*?\*/', '', _st, flags=re.S)
STN = [x.strip() for d in _st.split(';') if d.strip() for x in d.replace('u32', '', 1).split(',')]

class Occ:
    """occ_part driven on hand-written parts (camera at the origin looking +x; tests/emu_rangekey.py setup)"""
    def __init__(s, xbe, mapf):
        s.E = E = build_env(xbe, mapf); s.S = S = E.S; s.mu = mu = E.mu
        E.call(S['apply_static_patches'])
        mu.mem_map(RBC, 0x80000); mu.mem_map(BIG, 0x230000); mu.mem_write(PCB, bytes(2048 * PSZ))
        pool = [ZB, LOGB, CBUF, SCT, RBC, PCB]
        E.w32(S['OCC_occ_tc_on'], 0); E.w32(S['OCC_occ_osk_on'], 0)
        E.w32(0x1D66A0, EMU_STUB + 0xF500); E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, lambda a: pool.pop(0))
        mu.mem_write(0x2FC6C8, F(0, 0, 0, 1, 0, 0, 0, 0, 1)); mu.mem_write(0x2FC6EC, b'\0')
        th, tv = math.tan(math.radians(35)), math.tan(math.radians(35)) * 720 / 1280
        mu.mem_write(0x2FC7FC, b''.join(F(*c) for c in [(0, 0, 0)] + [(10, sy * 10 * th, sz * 10 * tv) for sy in (1, -1) for sz in (1, -1)]))
        mu.mem_write(S['g_popts_on'], b'\1'); mu.mem_write(S['g_popts_mask'], b'\xff'); E.call(S['popts_update'])
        mu.mem_write(0x2D2B80, b'\1'); E.w32(S['OCC_occ_zb'], 0); E.w32(S['OCC_occ_log'], 0); mu.mem_write(S['g_occ_on'], b'\1')
        E.w32(S['OCC_occ_twosided'], 1)
        for k_ in ('g_occ_gl', 'OCC_occ_gl'):
            if k_ in S: E.w32(S[k_], 0)
        E.stubs[0x188180] = ('KickOff', 0, lambda a: 0)
        E.stubs[0x054010] = ('bsp_walk', 5, lambda a: 0); E.stubs[0x0542F0] = ('collect', 0, lambda a: 0)
        E.call(S['occ_fhook'])
        assert E.r32(S['OCC_occ_valid']) == 1 and E.r32(S['OCC_occ_pcache']) == PCB
        E.call(S['OCC_occ_hiz_build'])
        E.w32(S['OCC_occ_vt_on'], 0)                           # (every part tested every call: no visible-recently skip)
        E.w32(CTX, MATS); mu.mem_write(CTX + 4, struct.pack('<h', 2)); mu.mem_write(CTX + 0xAC, F(25, 0, 0.5, 2.0))
        mu.mem_write(CTX + 0xB8, F(1500.0))
    def mats(s, x, sc=1.0):                                   # two nodes, unit axes, scale sc, translation (x, 0, 0)
        row = lambda: F(sc, 1, 0, 0, 0, 1, 0, 0, 0, 1, x, 0, 0)
        s.mu.mem_write(MATS, row() + row())
    def part(s, verts, ptr=PART, big=False):
        """a type 5 part: 32 B vertices, position at 0, node0 byte @28 = 0, node1 byte @29 = 0xFD (none), weight @30"""
        vs = b''.join(F(*v) + bytes(16) + bytes([0, 0xFD]) + struct.pack('<h', 32767) for v in verts)
        a, ph = (BIG, BIGV) if big else (0x80E80000, 0x00E80000)
        s.mu.mem_write(a, vs)
        s.mu.mem_write(ptr, bytes(0x68)); s.E.w32(ptr + 0x54, 5); s.E.w32(ptr + 0x58, len(verts))
        s.E.w32(ptr + 0x64, ptr + 0x80); s.E.w32(ptr + 0x84, ph)
        return ptr
    def slot(s, ptr):
        return s.E.r32(s.S['OCC_occ_pcache']) + PSZ * ((((ptr >> 3) * 2654435761) & 0xffffffff) >> (32 - 11))
    def fill(s, ptr):
        """clear the part's cache slot, run the real occ_part (-> part_info), return (centre, r, ok) of the entry it filled"""
        E = s.E; a = s.slot(ptr); s.mu.mem_write(a, bytes(PSZ))
        E.call(s.S['OCC_occ_part'], args=(CTX, ptr))
        w = struct.unpack('<2I4f3I', E.mem(a, 36))
        if w[0] != ptr:
            blob = E.mem(PCB, 2048 * PSZ); at = [i for i in range(0, len(blob) - 3, 4) if blob[i:i + 4] == struct.pack('<I', ptr)]
            print('DEBUG slot %x ptr %x found at offsets %s; vb=%x vphys=%x' % (a, ptr, [hex(i) for i in at[:4]], E.r32(ptr + 0x64), E.r32(E.r32(ptr + 0x64) + 4)))
        assert w[0] == ptr, 'cache entry not at the computed slot (struct pinfo layout changed, or occ_part returned early?): %s %s' % (E.mem(a, 36).hex(), {k: v for k, v in s.counters().items() if v})
        return w[2:5], w[5], w[8]
    def counters(s): return {n: s.E.r32(s.S['OCC_occ_st'] + 4 * k) for k, n in enumerate(STN)}

def old_sqrt(r2):
    """the OLD loop in float32 (each divss / addss rounded): 30 Newton steps from max(r2, 1)"""
    x = r2 if r2 > 1.0 else 1.0
    for _ in range(30): x = 0.5 * f32(x + f32(r2 / x))
    return x
def old_radius(r2): return f32(f32(old_sqrt(r2) * f32(1.001)) + f32(0.001))      # then *1.001f + 0.001f
def new_radius(r2): return f32(f32(f32(math.sqrt(r2)) * f32(1.001)) + f32(0.001))
def r2_of(verts, c):
    r2 = 0.0
    for p in verts:
        dx, dy, dz = f32(f32(p[0]) - c[0]), f32(f32(p[1]) - c[1]), f32(f32(p[2]) - c[2])
        d2 = f32(f32(f32(dx * dx) + f32(dy * dy)) + f32(dz * dz))
        if d2 > r2: r2 = d2
    return r2

A = Occ(sys.argv[1], sys.argv[2]); B = Occ(*BASE) if BASE else None
for o in [A] + ([B] if B else []): o.mats(-1.0)                        # scale <= 0: occ_part stops right after part_info (nothing else is run)

# ======================================================================================================== A
print('== A: part_info radius, new build vs the old 30-step Newton loop (the real compiled function, cache entry read back)')
rg = random.Random(170); cases = []
for _ in range(2500):                                                 # axis spans: r = d exactly (lo = -d, hi = d), log-uniform d, every mantissa
    d = f32(math.exp(rg.uniform(math.log(1e-3), math.log(999.0)))); cases.append([(-d, 0.0, 0.0), (d, 0.0, 0.0)])
for _ in range(1200):                                                 # random clouds anywhere inside the +-1000 vertex check
    ext = math.exp(rg.uniform(math.log(1e-2), math.log(400.0))); ctr = [rg.uniform(-1000 + ext, 1000 - ext) for _ in range(3)]
    sh = [rg.uniform(0.2, 1.0) for _ in range(3)]
    cases.append([tuple(f32(ctr[j] + sh[j] * rg.uniform(-ext, ext)) for j in range(3)) for _ in range(rg.randrange(3, 80))])
for _ in range(100): cases.append([tuple(f32(rg.uniform(-999, 999)) for _ in range(3)) for _ in range(rg.randrange(2, 12))])   # the widest spans
worst = worst_mod = worst_x = 0; nbad = nbad_r = nbad_exact = nbad_mod = nbad_ok = 0; ex = None
for i, vs in enumerate(cases):
    p = A.part(vs, big=False); c, r, ok = A.fill(p)
    r2 = r2_of(vs, c); old, new = old_radius(r2), new_radius(r2)
    u = ulp(r, old); worst = max(worst, u)
    ux = ulp(f32(math.sqrt(r2)), old_sqrt(r2)) if r2 > 0 else 0; worst_x = max(worst_x, ux)      # the replaced quantity: sqrt(r2) itself
    if ok != 1: nbad_ok += 1
    if ux > 1: nbad += 1; ex = ex or (vs[:2], r, old, ux)
    if u > 2: nbad_r += 1; ex = ex or (vs[:2], r, old, u)
    if r != new: nbad_exact += 1; ex = ex or (vs[:2], r, new, 'exact')
    if B:
        cb, rb, okb = B.fill(B.part(vs)); um = ulp(rb, old); worst_mod = max(worst_mod, um)
        if rb != old or cb != c: nbad_mod += 1; ex = ex or (vs[:2], rb, old, 'base!=model')
check('%d cache fills filled (ok = 1)' % len(cases), nbad_ok == 0)
check('%d cache fills: |sqrtss - old loop| <= 1 ulp on every one (the replaced value; worst %d ulp)' % (len(cases), worst_x), nbad == 0, ex)
check('%d cache fills: stored radius (sqrt * 1.001 + 0.001) within 2 ulp of the old loop\'s (the two roundings after it add one; worst %d ulp)' % (len(cases), worst), nbad_r == 0, ex)
check('%d cache fills: new radius == the correctly rounded sqrt(r2) * 1.001 + 0.001 exactly (sqrtss, not an approximation)' % len(cases), nbad_exact == 0, ex)
if B: check('the float32 model of the old loop == the real OLD build\'s cache entry (radius and centre), bit for bit, on all %d' % len(cases), nbad_mod == 0, ex)
else: print('  (no --base: the old loop is the float32 model only)')
# degenerate: one vertex, r2 = 0. The old loop never reaches 0 (30 halvings of 1 = 2^-30), so old = 0.001 + 1e-9: both are conservative.
c, r, ok = A.fill(A.part([(3.0, 4.0, 5.0)])); old = old_radius(0.0)
check('degenerate part (one vertex, r2 = 0): radius 0.001 (the old loop left a 2^-30 residue: %.9g, %.2e apart, not part of the 1 ulp claim)' % (old, abs(old - r)),
      ok == 1 and r == f32(0.001) and abs(old - r) < 1e-8)
ph = A.part([(rg.uniform(-999, 999), rg.uniform(-999, 999), rg.uniform(-999, 999)) for _ in range(65535)], big=True); c, r, ok = A.fill(ph)
vs = [struct.unpack('<3f', A.E.mem(BIG + 32 * k, 12)) for k in range(65535)]
check('65535-vertex part (the largest the cache accepts): radius == the exact sqrtss form and within 2 ulp of the old loop',
      ok == 1 and r == new_radius(r2_of(vs, c)) and ulp(r, old_radius(r2_of(vs, c))) <= 2)

# ======================================================================================================== B
print('== B: culler counters (occ_st) on a scripted scene of parts, against the OLD build')
def scene(o):
    """40 objects x 4 parts: the centre and radius sanity checks pass or fail by r, so the counters follow the radius"""
    rs = random.Random(7); o.E.w32(o.S['OCC_occ_valid'], 1); o.mu.mem_write(o.S['OCC_occ_st'], bytes(4 * len(STN))); out = []
    for ob in range(40):
        x = rs.uniform(-30, 60); o.mats(x, 1.0); o.mu.mem_write(CTX + 0xAC, F(x + rs.uniform(-0.5, 0.5), 0, 0.5, 2.0)); o.mu.mem_write(CTX + 0xB8, F(rs.choice((0.3, 0.9, 2.0, 5.0))))
        for pt in range(4):
            ext = rs.choice((0.05, 0.3, 0.8, 1.2, 3.0)); ptr = 0x80E90000 + 0x100 * (ob * 4 + pt)
            ctr = [rs.uniform(-1, 1) for _ in range(3)]
            vs = [tuple(f32(ctr[j] + rs.uniform(-ext, ext)) for j in range(3)) for _ in range(rs.randrange(3, 40))]
            o.part(vs, ptr=ptr); o.mu.mem_write(o.slot(ptr), bytes(PSZ)); out.append(o.E.call(o.S['OCC_occ_part'], args=(CTX, ptr)))
    return o.counters()
rsc = None
SA = scene(A)
check('the scene exercises the radius: parts tested %d, bad %d (sanity), world-sphere tests that hid %d' % (SA['ptest'], SA['pbad'], SA['pocc']), SA['ptest'] > 0 and SA['pbad'] > 0)
if B:
    SB = scene(B); diff = {k: (SA[k], SB[k]) for k in SA if SA[k] != SB[k]}
    check('every occ_st counter equals the OLD build\'s on the same scene (%d counters; ptest %d, pbad %d, pocc %d)' % (len(SA), SA['ptest'], SA['pbad'], SA['pocc']), not diff, diff)
else: print('  (no --base: counters not compared with the old build)')
print('  NOTE: no recorded route is replayed by the emulator harness (hardware routes are not in tests/); this scripted scene is the nearest.')
print('ALL OK' if not fails else 'FAILURES: ' + ', '.join(fails))
sys.exit(0 if not fails else 1)
