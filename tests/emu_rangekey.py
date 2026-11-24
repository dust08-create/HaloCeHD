#!/usr/bin/env python3
"""BUG-029: exact BSP surface range key and saved-index fallback (every build flavour).
A/B compare old, fp, full and sid against per-triangle truth in telem. Every flavour
runs SID refills at 16/64/256/1024 triangles, the actual stock bitset copy routine,
real surface-list mapping, reordered ranges, gapped/missing mappings, other windows,
unsampled mutations and aux reset. Telem also measures fixed lookup instruction cost.
usage: emu_rangekey.py build.xbe [build.map] [--base base.xbe base.map]"""
import sys, struct, os, re, random, math, subprocess
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
ARGV = sys.argv[:]
BASE = None
if '--base' in ARGV:
    i_ = ARGV.index('--base'); BASE = ARGV[i_ + 1:i_ + 3]; del sys.argv[i_:i_ + 3]
if len(sys.argv) == 2: sys.argv.append(os.path.splitext(sys.argv[1])[0] + '.map')
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)

def build_env(xbe, mapf):
    E = Emu(xbe, mapf); S = E.S
    for _l in open(os.path.splitext(mapf)[0] + '.syms'):
        _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
        if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
    return E

fails = []
def check(name, ok, info=''):
    print('  %-104s %s %s' % (name, 'OK' if ok else 'FAIL', info if not ok else ''))
    if not ok: fails.append(name)
    return ok
F = lambda *v: struct.pack('<%df' % len(v), *v)
ZB, LOGB, CBUF, SCT, RBC, PCB = 0x80D80000, 0x80B00000, 0x80F00000, 0x80C00000, 0x82000000, 0x80E50000
IBH, IB, VB = 0x80E70000, 0x80EA0000, 0x80E80000          # Halo's dynamic index buffer header -> index buffer; vertex buffer (stride 20)
STRIDE, NV = 20, 400
CAVE = (0x3B5000, 0x445000)

class Cull:
    """the env cull (occ_cull_early) driven on a hand-written rng[]: camera at the origin looking +x (tests/emu_perf.py setup)"""
    def __init__(s, xbe, mapf):
        s.E = E = build_env(xbe, mapf); s.S = S = E.S; s.mu = mu = E.mu
        E.call(S['apply_static_patches'])
        mu.mem_map(RBC, 0x80000); mu.mem_write(PCB, bytes(2048 * 40))
        pool = [ZB, LOGB, CBUF, SCT, RBC, PCB]
        E.w32(S['OCC_occ_tc_on'], 0); E.w32(S['OCC_occ_osk_on'], 0)          # (deterministic: every triangle tested, no occluder skip)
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
        assert E.r32(S["OCC_occ_valid"]) == 1 and E.r32(S["OCC_occ_rbc"]) == RBC
        E.call(S['OCC_occ_hiz_build'])                                       # (no occluders: nothing hides a triangle by depth)
        E.w32(S['OCC_occ_log_cap'], 200000)
        E.w32(0x27FBB0, IBH); E.w32(IBH + 4, IB)
        mu.mem_write(S['OCC_occ_mism'], bytes(4)); mu.mem_write(S['OCC_occ_mism0'], bytes(4))
        # vertices: ids 0..99 behind the camera (x < 0), 100..399 in front of it and inside the view
        rv = random.Random(29)
        s.verts = [(-rv.uniform(5, 50), rv.uniform(-20, 20), rv.uniform(-10, 10)) if i < 100 else
                   (rv.uniform(10, 60), rv.uniform(-1.8, 1.8), rv.uniform(-1.2, 1.2)) for i in range(NV)]
        mu.mem_write(VB, b''.join(F(*v) + bytes(STRIDE - 12) for v in s.verts))
        s.has_tel = 'OCC_rk_false' in S
    def r(s, sym): return s.E.r32(s.S['OCC_' + sym])
    def fresh(s, old=3, cls_off=False):
        """a frame state with an empty range cache and zero counters"""
        s.mu.mem_write(RBC, bytes(0x80000)); s.E.w32(s.S['OCC_rbc_ib'], 0)
        s.E.w32(s.S['OCC_tv_used'], 0); s.E.w32(0x38BE10, 0); s.E.w32(0x2D2B84, 0xffffffff); s.E.w32(0x2FC6C0, 0)
        if s.has_tel:
            s.E.w32(s.S['OCC_occ_rk_mode'], (1 if old is True else old if old else 0)); s.E.w32(s.S['OCC_occ_cls_off'], 1 if cls_off else 0)
            s.E.w32(s.S['OCC_occ_rk_chk'], 1)
            for k in ('rk_look', 'rk_hit', 'rk_false', 'rk_fallback'): s.E.w32(s.S['OCC_' + k], 0)
    def frame(s, ranges, count_instr=False, ids=None, tri_base=0, list_id=2, window=0, stride=STRIDE, vcount=0):
        """one env-cull pass over `ranges` = [index list, ...] laid out back to back in the dynamic IB (refilled every frame, as Halo
        does). Returns [hidden triangles per range] (degenerate after the pass, not before) and, with count_instr, the instructions"""
        E, S, mu = s.E, s.S, s.mu
        pos = 3 * tri_base; recs = []
        E.w32(0x2FC6C0, window); E.w32(0x2D2B84, list_id if ids is not None else 0xffffffff)
        if ids is not None:
            surface_ids = [v for run in ids for v in run]
            E.w32(0x38BE10, len(surface_ids)); E.w32(0x27CBA8 + 12 * list_id, tri_base)
            mu.mem_write(0x38BE14, struct.pack('<%dI' % len(surface_ids), *surface_ids))
        else: E.w32(0x38BE10, 0)
        mu.mem_write(IB, bytes(2 * 3 * 40000 + 64))
        for ix in ranges:
            mu.mem_write(IB + 2 * pos, struct.pack('<%dH' % len(ix), *ix)); recs.append((IB + 2 * pos, len(ix) // 3, VB, stride, vcount, 0, 0)); pos += len(ix)
        mu.mem_write(S['OCC_rng'], b''.join(struct.pack('<7I', *x) for x in recs)); E.w32(S['OCC_nrng'], len(recs))
        E.w32(S['OCC_occ_log_n'], 0); E.w32(S['OCC_occ_valid'], 1)
        ic = [0]; active = [None, 0]; s.lookup_instr = []
        def _c(uc, a, sz, u):
            ic[0] += 1
            if a == active[0]: s.lookup_instr.append(active[1]); active[0] = None
            if a == S['OCC_range_slot']:
                active[0] = E.r32(mu.reg_read(UC_X86_REG_ESP)); active[1] = 0
            if active[0] is not None: active[1] += 1
        hh = mu.hook_add(UC_HOOK_CODE, _c, begin=CAVE[0], end=CAVE[1]) if count_instr else None
        E.call(S['OCC_occ_cull_early'])
        if hh is not None: mu.hook_del(hh)
        out = []; pos = 3 * tri_base
        for ix in ranges:
            a = struct.unpack('<%dH' % len(ix), E.mem(IB + 2 * pos, 2 * len(ix))); pos += len(ix)
            out.append(sum(1 for t in range(len(ix) // 3) if a[3 * t] == a[3 * t + 1] == a[3 * t + 2] and not ix[3 * t] == ix[3 * t + 1] == ix[3 * t + 2]))
        return (out, ic[0]) if count_instr else out

C = Cull(sys.argv[1], sys.argv[2])
S, E, mu = C.S, C.E, C.mu
def flat(ts): return [x for t in ts for x in t]
def cost(cull, nrng, ntri, mode=0, seed=5, mapped=False):
    rg = random.Random(seed); lst = []
    for m in range(nrng):                                                     # ntri triangles behind the camera each (class 1: little other work)
        base = rg.randrange(0, 90); lst.append(flat([((base + t) % 98, (base + t + 1) % 98, (base + t + 2) % 98) for t in range(ntri)]))
    cull.fresh(mode)
    if cull.has_tel: cull.E.w32(cull.S['OCC_occ_rk_chk'], 0)
    ids = [list(range(m * 1000, m * 1000 + ntri)) for m in range(nrng)] if mapped else None
    cull.frame(lst, ids=ids); cull.frame(lst, ids=ids)
    h0 = cull.r('rk_hit') if cull.has_tel else 0
    out, n1 = cull.frame(lst, count_instr=True, ids=ids)
    if not hasattr(cull, 'lookup_costs'): cull.lookup_costs = {}
    cull.lookup_costs[mode] = sum(cull.lookup_instr) / len(cull.lookup_instr)
    if cull.has_tel and cull.r('rk_hit') - h0 < nrng: return None          # (two ranges on one bucket: a rebuild every frame; another seed)
    return n1
def release_cost():
    """release / playtest builds: no pokes, no counters; the lookup cost against a baseline build of the same flavour (--base)"""
    CB = Cull(BASE[0], BASE[1])
    for ntri in (4, 100, 800):
        nrng = 64 if ntri <= 100 else 16
        cb_, cn_ = cost(CB, nrng, ntri), cost(C, nrng, ntri)
        print('  RELEASE-FLAVOUR BASELINE %s: %3d ranges of %3d triangles: %d instr -> %d instr: %+.1f instr per lookup' % (os.path.basename(BASE[0]), nrng, ntri, cb_, cn_, (cn_ - cb_) / nrng))
def surf_tris(sid, k=2):                                                      # a surface: k triangles over 6 vertices; 7 in 10 behind the camera
    v = (sid * 7) % 90 if sid % 10 < 7 else 100 + (sid * 7) % 290
    return [(v, v + 1 + t % 4, v + 2 + t % 4) for t in range(k)]
def lists_for(nsurf, nfr, swap, seed):
    """4 ranges (materials) of one vb; each frame `swap` middle surfaces of each range are replaced (same triangle count)"""
    rg = random.Random(seed); mids = [[rg.randrange(1000) for _ in range(nsurf - 2)] for _ in range(4)]; seq = []
    for fr in range(nfr):
        fl = []
        for m in range(4):
            for _ in range(swap):
                i = rg.randrange(len(mids[m])); mids[m][i] = rg.randrange(1000)
            fl.append(flat(sum((surf_tris(x) for x in [7000 + m] + mids[m] + [8000 + m]), [])))
        seq.append(fl)
    return seq
# SID correctness runs on EVERY flavour, including builds without diagnostic counters.
# rbmiss is present in release and distinguishes a true hit from a conservative rebuild.
_st = open(os.path.join(os.path.dirname(__file__), '..', 'src', 'occ.c')).read().split('struct occ_stats {', 1)[1].split('};', 1)[0]
_st = re.sub(r'/\*.*?\*/', '', _st, flags=re.S)
_stnames = [x.strip() for d in _st.split(';') if d.strip() for x in d.replace('u32', '', 1).split(',')]
def misses(): return E.r32(S['OCC_occ_st'] + 4 * _stnames.index('rbmiss'))
def sid_counts(label):
    if C.has_tel: print('  %s: fallback %d / %d lookups, hits %d, false %d' % (label, C.r('rk_fallback'), C.r('rk_look'), C.r('rk_hit'), C.r('rk_false')))

def sid_suite():
    print('== SID: exact default, real surface-ID layout, refills, unmapped/gapped fallback (every flavour)')
    if C.has_tel: check('sid is the telem default before any poke', C.r('occ_rk_mode') == 3)
    # Execute the stock BSP1 producer: 0x542F0 supplies a non-null bitset to
    # 0x54280, which calls 0x53E90. Its bit walk emits sorted unique IDs and
    # unchanged 3-u16 triangles. No sorting/uniqueness pass is needed in a lookup.
    old_tag = E.r32(0x39BE58); tag, source = 0x80E60000, 0x80E61000
    chosen = [1, 2, 4, 9, 11]; src_ix = flat([(3*t, 3*t+1, 3*t+2) for t in range(12)])
    E.w32(0x39BE58, tag); E.w32(tag + 0xF8, 12); E.w32(tag + 0xFC, source)
    mu.mem_write(source, struct.pack('<36H', *src_ix)); E.w32(0x30BE10, sum(1 << t for t in chosen))
    E.w32(0x38BE10, len(chosen)); E.call(0x53E90, args=(len(chosen), 0x38BE14, 0x30BE10, IB + 78))
    check('stock BSP copy emits ascending unique surface IDs and one unchanged triangle each',
          list(struct.unpack('<5I', E.mem(0x38BE14, 20))) == chosen and
          E.mem(IB + 78, 30) == struct.pack('<15H', *flat([src_ix[3*t:3*t+3] for t in chosen])))
    E.w32(0x39BE58, old_tag)
    aa = flat([(i, (i + 1) % 100, (i + 2) % 100) for i in range(40)])
    bb = aa[:]
    for t in range(1, 39): bb[3*t:3*t+3] = [100 + 3*t, 101 + 3*t, 102 + 3*t]
    bb[-1] = 150
    C.fresh(); C.frame([aa]); C.frame([aa]); result = C.frame([bb])
    check('A: sid fallback cannot reuse the hidden AABB for the visible refill', result == [1])
    sid_counts('A (no mapping)')
    for ns, nf in ((8, 24), (32, 24), (128, 10), (512, 6)):
        seq = lists_for(ns, nf, 1, 1000 + ns)
        truth = []
        for fl in seq:
            C.fresh(); truth.append(C.frame(fl))
        C.fresh(); got = [C.frame(fl) for fl in seq]
        check('B: sid matches fresh bounds at %d triangles, every refill' % (2*ns), got == truth and (not C.has_tel or C.r('rk_false') == 0))
        sid_counts('B %d tris (no mapping)' % (2*ns))
    # A BSP surface is ONE triangle, not a polygon or a pair of triangles. Use
    # nonzero list ID and tri_base, then move ranges in the IB in visibility order.
    ids = [list(range(100, 140)), list(range(500, 564))]
    rr = [flat([surf_tris(i, 1)[0] for i in run]) for run in ids]
    C.fresh(); C.frame(rr, ids=ids, tri_base=13)
    m = misses(); expected = C.frame(rr, ids=ids, tri_base=13)
    moved = C.frame(rr[::-1], ids=ids[::-1], tri_base=37)
    check('real BSP layout: moved ranges retain their identity and hit after visibility-order refill', moved == expected[::-1] and misses() == m)
    check('consecutive BSP runs take no fallback and no false hit', not C.has_tel or (C.r('rk_fallback') == 0 and C.r('rk_false') == 0))
    sid_counts('consecutive BSP runs (including reordered refill)')
    m = misses(); C.frame(rr, ids=ids, vcount=NV)
    check('sid checks vcount exactly even when the ID, indices and VB are unchanged', misses() == m + len(rr))
    mu.mem_write(VB, b''.join(F(*v) + bytes(24 - 12) for v in C.verts))
    m = misses(); C.frame(rr, ids=ids, stride=24, vcount=NV)
    check('sid checks stride exactly even when positions and the ID are unchanged', misses() == m + len(rr))
    mu.mem_write(VB, b''.join(F(*v) + bytes(STRIDE - 12) for v in C.verts))
    # Gapped sorted IDs with the same endpoints and count; alter an UNSAMPLED
    # middle index, so the fallback bucket/fingerprint really collides.
    nt = 100; base = flat([(i % 90, (i+1) % 90, (i+2) % 90) for i in range(nt)])
    samples = {0, 1, 2, 3*nt-3, 3*nt-2, 3*nt-1} | {(j*(3*nt-1)) >> 4 for j in range(16)}
    at = next(i for i in range(120, 180) if i not in samples)
    changed = base[:]; changed[at] = 150
    gaps = [list(range(1000, 1100, 2)) + list(range(1200, 1300, 2))]
    cases = [('gapped', dict(ids=gaps)), ('unmapped', {}), ('mirror', dict(ids=[list(range(nt))], window=1)),
             ('other window', dict(ids=[list(range(nt))], window=0x10000)),
             ('short list', dict(ids=[list(range(nt-1))])), ('invalid list ID', dict(ids=[list(range(nt))], list_id=0x3FF))]
    for label, kw in cases:
        C.fresh(); C.frame([base], **kw); m = misses(); C.frame([base], **kw)
        check(label + ': unchanged full snapshot hits', misses() == m)
        # Ignore diagnostic digest: correctness must come from the saved indices.
        if C.has_tel: E.w32(S['OCC_occ_rk_chk'], 0)
        C.frame([changed], **kw)
        check(label + ': unsampled middle mutation is rejected on a candidate hit', misses() == m + 1)
        sid_counts(label)
    # Exhaustion invalidates snapshots, rather than retaining dangling offsets.
    C.fresh(); C.frame([base]); E.w32(S['OCC_tv_used'], 262144)
    C.frame([bb]); m = misses(); C.frame([changed])
    check('aux pool reset invalidates earlier snapshots safely', misses() == m + 1)
    # A cached SID and an unmapped candidate may never share key domains.
    C.fresh(); C.frame(rr, ids=ids); m = misses(); C.frame(rr)
    check('losing the BSP mapping rebuilds in the fallback key domain', misses() > m)

sid_suite()

if not C.has_tel:
    if BASE: release_cost()
    print('== release / playtest build: SID scenarios passed; telemetry and A/B controls absent')
    check('no rk_false / occ_rk_mode / occ_cls_off / rk_look symbols', not any(k in S for k in ('OCC_rk_look', 'OCC_occ_rk_mode', 'OCC_occ_cls_off')))
    print('ALL OK' if not fails else 'FAILURES'); sys.exit(0 if not fails else 1)


# ======================================================================================================== A
print('== A: the refilled index buffer lands another range on a cached key (same vb / ntri / ends, other middle)')
NT = 40
A = flat([(i, (i + 1) % 100, (i + 2) % 100) for i in range(NT)])             # range A: wholly behind the camera
B = list(A)                                                                   # B: A's first triangle and last triangle's first 2 indices,
for t in range(1, NT - 1): B[3 * t:3 * t + 3] = [100 + 3 * t, 101 + 3 * t, 102 + 3 * t]   # middle triangles in front of the camera, in view,
B[3 * (NT - 1) + 2] = 150                                                     # and the last triangle's 3rd index differs
res = {}
for mode in ('truth', 'old', 'new', 'sid'):
    C.fresh(3 if mode == 'sid' else mode == 'old', cls_off=(mode == 'truth'))
    C.frame([A]); hA = C.frame([A])[0]
    hB = C.frame([B])[0]
    res[mode] = (hA, hB, C.r('rk_hit'), C.r('rk_false'), C.r('rk_look'))
    print('  %-6s A hidden %2d, B hidden %2d of %d; lookups %d hits %d FALSE HITS %d' % (mode, hA, hB, NT, res[mode][4], res[mode][2], res[mode][3]))
check('truth (per-triangle test, classification off): A all hidden (behind the camera), B at most its behind-camera triangles',
      res['truth'][0] == NT and res['truth'][1] <= 2 and res['truth'][3] == 0)
check('OLD key: B takes A\'s entry (1 false hit): A\'s hidden box culls ALL of B, its visible triangles included',
      res['old'][3] == 1 and res['old'][1] == NT)
check('FINGERPRINT key: no false hit, B rebuilds its own box, hidden = the per-triangle truth', res['new'][3] == 0 and res['new'][1] == res['truth'][1])
check('a repeated range is still a hit (A twice: 1 hit, 0 false; the old key also hits B on A\'s entry: 2)', res['new'][2] == 1 and res['old'][2] == 2)
check('SID: no false hit, hidden = per-triangle truth', res['sid'][3] == 0 and res['sid'][1] == res['truth'][1])
FALSE_A = (res['old'][3], res['new'][3])

# ======================================================================================================== B
print('== B: randomised refills of BSP-like surface lists (a few middle surfaces enter / leave a frame, the ends and the count stay)')
ROWS = []
MODES = (('truth', 0), ('old', 1), ('new', 0), ('full', 2), ('sid', 3))
for nsurf, nfr in ((8, 24), (32, 24), (128, 10), (512, 6)):
    seq = lists_for(nsurf, nfr, 1, 1000 + nsurf); got = {}
    for mode, mc in MODES:
        C.fresh(mc, cls_off=(mode == 'truth'))
        got[mode] = ([C.frame(fl) for fl in seq], (C.r('rk_look'), C.r('rk_hit'), C.r('rk_false')))
    wr = {m_: sum(max(0, a - b) for fa, fb in zip(got[m_][0], got['truth'][0]) for a, b in zip(fa, fb)) for m_ in ('old', 'new', 'full', 'sid')}
    ROWS.append((2 * nsurf, got, wr))
    print('  list %4d tris, 1 surface swapped / range / frame, %3d lookups:' % (2 * nsurf, got['old'][1][0]) +
          ''.join('  %s hits %3d FALSE %3d wrongly culled %4d |' % (m_.upper(), got[m_][1][1], got[m_][1][2], wr[m_]) for m_ in ('old', 'new', 'full', 'sid')))
byn = {x[0]: x for x in ROWS}
check('16-triangle lists (the samples cover the swap): old key false hits on every lookup it hit; fingerprint 0 false hits, 0 wrongly culled',
      byn[16][1]['old'][1][2] > 20 and byn[16][1]['new'][1][2] == 0 and byn[16][2]['new'] == 0)
check('old key: every hit is a false hit on every list size (the middle changes each frame)', all(x[1]['old'][1][2] == x[1]['old'][1][1] > 0 for x in ROWS))
check('fingerprint: never more false hits than the old key; the residual (long lists, one swapped surface) is the sampling gap, printed above',
      all(x[1]['new'][1][2] <= x[1]['old'][1][2] for x in ROWS))
check('EXPERIMENT whole-list hash in the key: 0 false hits and 0 wrongly culled triangles on every list size',
      all(x[1]['full'][1][2] == 0 and x[2]['full'] == 0 for x in ROWS))
check('SID: 0 false hits and 0 wrongly culled triangles on every list size', all(x[1]['sid'][1][2] == 0 and x[2]['sid'] == 0 for x in ROWS))
RES_B = ROWS

# ======================================================================================================== C
print('== C: tiny ranges (1..6 triangles) read nothing outside their index list')
bad = []
for nt in range(1, 7):
    ix = flat([(100 + 3 * t, 101 + 3 * t, 102 + 3 * t) for t in range(nt)])
    reads = []
    def _rd(uc, access, addr, size, value, ud): reads.append(addr)
    pre = flat([(200, 201, 202)] * 4); lo = IB + 2 * len(pre); hi = lo + 2 * len(ix)      # the tiny range last: 64 guard bytes behind it
    C.fresh(0)
    h = mu.hook_add(UC_HOOK_MEM_READ, _rd, begin=hi, end=hi + 63)
    mu.mem_write(IB, bytes(2 * 3 * 40000 + 64)); mu.mem_write(lo, struct.pack('<%dH' % len(ix), *ix))
    mu.mem_write(hi, struct.pack('<8H', *([0x7777] * 8)))
    mu.mem_write(S['OCC_rng'], struct.pack('<7I', lo, nt, VB, STRIDE, 0, 0, 0)); E.w32(S['OCC_nrng'], 1); E.w32(S['OCC_occ_log_n'], 0)
    E.call(S['OCC_occ_cull_early']); mu.hook_del(h)
    if reads: bad.append((nt, [hex(a) for a in reads[:3]]))
    mu.mem_write(hi, struct.pack('<8H', *([0x1234] * 8))); h0 = C.r('rk_hit'); E.w32(S['OCC_occ_log_n'], 0)       # the key must not depend on what follows
    mu.mem_write(lo, struct.pack('<%dH' % len(ix), *ix)); E.call(S['OCC_occ_cull_early'])
    if C.r('rk_hit') != h0 + 1: bad.append((nt, 'guard words changed the key'))
check('ntri 1..6: no read past the list end (64 bytes after it watched), the key does not depend on what follows', not bad, bad)

# ======================================================================================================== D
print('== D: A/B poke occ_cls_off (no range / chunk classification, per-triangle test only)')
_b = open(os.path.join(os.path.dirname(__file__), '..', 'src', 'occ.c')).read()
_b = _b[_b.index('struct occ_stats {') + 18:]; _b = _b[:_b.index('};')]
_b = re.sub(r'/\*.*?\*/', '', _b, flags=re.S)
NAMES = [x.strip() for d in _b.split(';') if d.strip() for x in d.replace('u32', '', 1).split(',')]
def occ_st_now(): return {n_: E.r32(S['OCC_occ_st'] + 4 * k) for k, n_ in enumerate(NAMES)}
d_ = {}
for off in (0, 1):
    C.fresh(0, cls_off=bool(off)); E.w32(S['OCC_occ_cht'], 8)
    C.frame([A, B]); mu.mem_write(S['OCC_occ_st'], bytes(4 * len(NAMES))); h_ = C.frame([A, B])
    d_[off] = (h_, occ_st_now())
cls_names = ('rhid', 'rvis', 'chid', 'cvis')
print('  class counters (rhid rvis chid cvis) classification on:', [d_[0][1][n_] for n_ in cls_names], ' off:', [d_[1][1][n_] for n_ in cls_names],
      '; hidden triangles A, B:', d_[0][0], d_[1][0])
check('classification on: ranges / chunks are decided whole (rhid + rvis + chid + cvis > 0)', sum(d_[0][1][n_] for n_ in cls_names) > 0)
check('classification off (occ_cls_off = 1): rhid = rvis = chid = cvis = 0, the per-triangle test decides', all(d_[1][1][n_] == 0 for n_ in cls_names))
check('both hide the same triangles of A and B', d_[0][0] == d_[1][0])

# ======================================================================================================== E
print('== E: cost of the lookup (instructions of the env cull; N ranges, all hits, steady state, the debug compare off)')
COSTS = {}; SEEDS = {}; SLOT_COSTS = {}
for ntri in (4, 100, 800):
    nrng = 64 if ntri <= 100 else 16
    # Deterministic conflict-free starting layouts; retain the search if a future
    # bucket selector changes. Avoid rebuilding 64 x 100 tris for 19 rejected seeds.
    for seed in range(24 if ntri == 100 else 5, 60):
        c1 = {m_: cost(C, nrng, ntri, mc, seed, mapped=True) for m_, mc in (('new', 0), ('old', 1), ('full', 2), ('sid', 3))}
        if None not in c1.values(): break
    assert None not in c1.values(); SEEDS[ntri] = seed
    SLOT_COSTS[ntri] = dict(C.lookup_costs)
    print('  range_slot instructions per hit: sid %.1f, fp %.1f' % (C.lookup_costs[3], C.lookup_costs[0]))
    COSTS[ntri] = {m_: (c1[m_] - c1['old']) / nrng for m_ in c1}
    print('  SID vs FP: %+.1f instructions / lookup' % ((c1['sid'] - c1['new']) / nrng))
    print('  %3d ranges of %3d triangles: fingerprint %+.1f, whole-list hash %+.1f instructions per lookup vs the old key (old key: %d instr for the frame)'
          % (nrng, ntri, COSTS[ntri]['new'], COSTS[ntri]['full'], c1['old']))
check('fingerprint: a fixed cost per lookup, the same for 4, 100 and 800 triangle ranges (+-5 instructions), under 160 instructions',
      max(COSTS[n_]['new'] for n_ in COSTS) - min(COSTS[n_]['new'] for n_ in COSTS) <= 5 and max(COSTS[n_]['new'] for n_ in COSTS) < 160,
      {n_: COSTS[n_]['new'] for n_ in COSTS})
check('range_slot: sid has fixed instruction count and costs no more than fp + 32',
      len({r[3] for r in SLOT_COSTS.values()}) == 1 and all(r[3] <= r[0] + 32 for r in SLOT_COSTS.values()), SLOT_COSTS)
check('sid lookup cost is fixed across list lengths (within 5 instructions)', max(COSTS[n]['sid'] for n in COSTS) - min(COSTS[n]['sid'] for n in COSTS) <= 5, COSTS)
check('(for the record) the whole-list hash grows with the list: its cost on 800 triangles is >> the fingerprint\'s', COSTS[800]['full'] > 4 * COSTS[800]['new'])
if BASE:
    CB = Cull(BASE[0], BASE[1])
    for ntri in (4, 100, 800):
        nrng = 64 if ntri <= 100 else 16
        cb_ = cost(CB, nrng, ntri, 0, SEEDS[ntri]); cn_ = cost(C, nrng, ntri, 0, SEEDS[ntri])
        print('  BASELINE %s: %3d ranges of %3d triangles: %d instr -> fingerprint build %d instr: %+.1f instr per lookup' % (os.path.basename(BASE[0]), nrng, ntri, cb_, cn_, (cn_ - cb_) / nrng))

print('ALL OK' if not fails else 'FAILURES: ' + ', '.join(fails))
sys.exit(0 if not fails else 1)
