#!/usr/bin/env python3
"""gov10 push-buffer index cache, JUMP replay (div_hook + occ_pbj.c pbj_pick / pbj_commit / pbj_gpos) vs the stock
DrawIndexedVertices: a pusher walk (methods, JUMPs) of each draw yields the same BEGIN / index list / END; copies are
only reused once GET has passed the previous use's return point; D3D's GET-outside-the-ring readers see the use's ring
position.   usage: emu_pbc.py build.xbe build.map"""
import sys, struct, os, random
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
import re as _re
for _l in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    _m = _re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: S[_m.group(1)] = int(_m.group(2), 16)
E.call(S['apply_static_patches'])
print('static mismatches', E.r32(S['static_patch_mismatches']))
fails = []
def check(name, ok, info=''):
    print('  %-78s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
b = E.mem(0x1842D0, 5)
tgt = 0x1842D5 + struct.unpack('<i', b[1:])[0]
check('0x1842D0 -> div_hook (or the telem draw counter that chains to it)', b[0] == 0xE9 and tgt in (S['div_hook'], S.get('tl_dc_dip', -1)))
for a in (0x18804A, 0x18807B, 0x18847F, 0x188539):
    b = E.mem(a, 20)
    check('0x%06X: D3D GET-outside-ring reader -> CALL pbj_getfix + 15 NOPs' % a,
          b[0] == 0xE8 and a + 5 + struct.unpack('<i', b[1:5])[0] == S['pbj_getfix'] and b[5:] == b'\x90' * 15)
DEV, PB, POOL, USER, PFIFO = 0x80C00000, 0x80C10000, 0x80E00000, 0x80BF0000, 0x80BE0000
RING_END = PB + 0x40000
E.w32(0x192390, DEV); E.mu.mem_write(DEV, bytes(0x2400)); E.w32(DEV + 4, RING_END)
E.w32(DEV + 0x10, PB); E.w32(DEV + 0x14, RING_END); E.w32(DEV + 0x2304, USER); E.w32(DEV + 0x404, PFIFO)
E.w32(PFIFO + 0x324C, 0x01234567)
def set_get(va): E.w32(USER + 0x44, va & 0x0FFFFFFF)
calls = []
E.stubs[0x1873A0] = ('PrepareForDraw', 1, lambda a: calls.append('prep') or 0)
E.stubs[0x188680] = ('MakeSpace', 2, lambda a: E.r32(DEV))
E.stubs[0x188230] = ('kick', 1, lambda a: calls.append('kick') or 0)
E.w32(S['OCC_pbj_k'], 4); E.w32(S['OCC_pbc_on'], 0)
E.w32(S['OCC_pbj_tint'], 0)                          # (HW: an MMIO GET read at most every 0.5 ms)
E.w32(S['OCC_pbc_pool'], POOL); E.w32(S['OCC_pbc_pool_sz'], 0x100000)
E.w32(0x1D66A0, EMU_STUB + 0xF500); _heap = [0x80D00000]
def _alloc(a):
    r = _heap[0]; _heap[0] += 0x40000; return r
E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, _alloc)
IDX = 0x80800000                                      # inside pbc_lo..pbc_hi (tag data)

def walk(start, stop):
    """NV2A pusher walk from start until GET == stop (VA): -> (begin type, indices, end seen, jumps, error)"""
    get = start; out = []; typ = None; end = False; jumps = []; n = 0
    while get != stop:
        n += 1
        if n > 200000: return typ, out, end, jumps, 'runaway'
        h = E.r32(get); get += 4
        if h & 3 == 1:
            jumps.append((get - 4, h)); get = (h & ~3) | 0x80000000; continue
        if h & 3 == 2 or h == 0x00020000: return typ, out, end, jumps, 'call/return %08x' % h
        cnt = (h >> 18) & 0x7FF; mth = h & 0x1FFC; ni = h & 0x40000000
        data = [E.r32(get + 4 * i) for i in range(cnt)]; get += 4 * cnt
        if mth == 0x17FC and cnt == 1:
            if data[0]: typ = data[0]
            else: end = True
        elif mth == 0x1800 and ni:
            for d in data: out += [d & 0xFFFF, d >> 16]
        elif mth == 0x1808 and cnt == 1: out.append(data[0] & 0xFFFF)
        else: return typ, out, end, jumps, 'bad dword %08x at %x' % (h, get - 4 - 4 * cnt)
    return typ, out, end, jumps, None

pos = [PB + 0x100]
def draw(typ, idx_addr, idx, write=True):
    if write: E.mu.mem_write(idx_addr, struct.pack('<%dH' % len(idx), *idx))
    start = pos[0]; E.w32(DEV, start); calls.clear()
    E.call(0x1842D0, args=(typ, len(idx), idx_addr))
    stop = E.r32(DEV); pos[0] = stop + 0x40
    return start, stop, E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000
def ok_draw(start, stop, typ, idx):
    t, out, end, jumps, err = walk(start, stop)
    return not err and t == typ and out == idx and end, jumps, err

random.seed(5)
set_get(PB)                                           # GPU far behind (at the ring start)
for on in (0, 4):
    E.w32(S['OCC_pbc_on'], on)
    res = []
    for count in (30, 31, 1022, 1023, 3001):
        idx = [random.randrange(65536) for _ in range(count)]
        a = IDX + 0x10000 * len(res) + (0x200000 if on else 0)
        st, sp_, spb = draw(5, a, idx)
        good, jumps, err = ok_draw(st, sp_, 5, idx)
        res.append((good and spb, (sp_ - st) // 4, len(jumps), err))
    print('   pbc_on %d:' % on, res)
    check('pbc_on %d: pusher walk = BEGIN(5) + the exact index list + END, stack balanced' % on, all(r[0] for r in res))
    if on: check('pbc_on 4: each draw = BEGIN / JUMP / END in the ring (5 dwords), out to the copy and back',
                 all(r[1] == 5 and r[2] == 2 for r in res))
# --- reuse: the same stream while the GPU has not passed the previous use -> a 2nd copy; after -> reuse
E.w32(S['OCC_pbc_on'], 4)
idx = [random.randrange(65536) for _ in range(777)]; A = IDX + 0x300000
u0 = E.r32(S['OCC_pbc_used'])
s1, e1, _ = draw(4, A, idx); g1 = ok_draw(s1, e1, 4, idx)[0]
u1 = E.r32(S['OCC_pbc_used'])
s2, e2, _ = draw(4, A, idx); g2 = ok_draw(s2, e2, 4, idx)[0]
u2 = E.r32(S['OCC_pbc_used'])
check('GET behind the 1st use: the 2nd use gets a new copy (pool grows), both walk right', g1 and g2 and u2 - u1 == u1 - u0 > 0)
j1 = E.r32(s1 + 8); j2 = E.r32(s2 + 8)
set_get(e2)                                           # GPU past both uses
s3, e3, _ = draw(4, A, idx); g3, jumps3, _ = ok_draw(s3, e3, 4, idx)
check('GET past the uses: the 3rd use reuses copy 1 (no new pool space), its end JUMP -> the new return point',
      g3 and E.r32(S['OCC_pbc_used']) == u2 and E.r32(s3 + 8) == j1 and jumps3[1][1] == ((s3 + 12) & 0x0FFFFFFF) | 1)
set_get(s3 + 4)                                       # GPU inside the 3rd use's ring words, before its JUMP back point
s4, e4, _ = draw(4, A, idx)
check('GET before the 3rd use\'s return point: copy 1 busy -> copy 2 (free: GET past its use)', E.r32(s4 + 8) == j2 and ok_draw(s4, e4, 4, idx)[0])
# --- K copies, all busy -> stock
set_get(PB)
b0 = E.r32(S['OCC_pbj_busy']); idx5 = [random.randrange(65536) for _ in range(99)]
lens = []
for i in range(6):
    st, sp_, _ = draw(5, IDX + 0x380000, idx5); lens.append(((sp_ - st) // 4, ok_draw(st, sp_, 5, idx5)[0]))
check('all %d copies busy: stock copy (pbj_busy), every draw walks right' % E.r32(S['OCC_pbj_k']),
      [l for l, g in lens] == [5, 5, 5, 5, lens[4][0], lens[5][0]] and lens[4][0] > 5 and all(g for l, g in lens)
      and E.r32(S['OCC_pbj_busy']) == b0 + 2, str(lens))
# --- pbj_gpos and D3D's patched readers
st, sp_, _ = draw(5, IDX + 0x390000, idx5)
cj = E.r32(st + 8); cva = (cj & ~3) | 0x80000000
set_get(cva + 8)                                      # GPU inside that copy
E.call(S['OCC_pbj_gpos']); gp = E.mu.reg_read(UC_X86_REG_EAX)
check('pbj_gpos: GET inside a copy -> that use\'s JUMP word in the ring', gp == st + 8, hex(gp))
E.call(0x188030, ecx=DEV); r30 = E.mu.reg_read(UC_X86_REG_EAX)
E.mu.reg_write(UC_X86_REG_ECX, DEV)
check('D3D 0x188030 (patched): GET inside a copy -> the use\'s ring position, ECX kept',
      r30 == st + 8 and E.mu.reg_read(UC_X86_REG_ECX) == DEV, hex(r30))
set_get(PB + 0x2000); E.call(S['OCC_pbj_gpos'])
check('pbj_gpos: GET in the ring -> GET | 0x80000000', E.mu.reg_read(UC_X86_REG_EAX) == PB + 0x2000)
set_get(0x81F00000); E.call(S['OCC_pbj_gpos'])
check('pbj_gpos: GET elsewhere -> stock (0x324C & ~1 | 0x80000000)', E.mu.reg_read(UC_X86_REG_EAX) == 0x81234566)
set_get(0x01F00000); E.call(0x188030, ecx=DEV)
check('D3D 0x188030 (patched): uses the GET it read (EAX), elsewhere -> stock', E.mu.reg_read(UC_X86_REG_EAX) == 0x81234566)
# --- ring wrap: a use in the previous lap
E.w32(S['OCC_pbc_on'], 4)
idx6 = [random.randrange(65536) for _ in range(300)]
pos[0] = RING_END - 0x100; set_get(RING_END - 0x200)
sw, ew, _ = draw(5, IDX + 0x3A0000, idx6)            # use at the lap's end
E.w32(DEV + 0x3E8, ew + 0x40 - PB); pos[0] = PB + 0x20   # D3D wraps: lap length, write pointer back at the start
set_get(sw)                                           # GPU (previous lap) before that use's return point
s7, e7, _ = draw(5, IDX + 0x3A0000, idx6)
c7 = E.r32(s7 + 8)
set_get(ew)                                           # GPU (previous lap) past it
s8, e8, _ = draw(5, IDX + 0x3A0000, idx6)
check('wrap: previous-lap use busy while GET (previous lap) is before its return point, free after',
      E.r32(sw + 8) != c7 and E.r32(s8 + 8) == E.r32(sw + 8) and ok_draw(s8, e8, 5, idx6)[0] and E.r32(S['OCC_pbj_wraps']) >= 1,
      'wraps %d' % E.r32(S['OCC_pbj_wraps']))
# --- data checks, windows, map load, mode 2, mode 5
set_get(PB); pos[0] = PB + 0x8000
r0 = E.r32(S['OCC_pbc_rerec']); idx2 = list(idx); idx2[-1] ^= 1
st, sp_, _ = draw(5, A, idx2)
check('index data changed (last index): recorded again, new indices drawn', E.r32(S['OCC_pbc_rerec']) == r0 + 1 and ok_draw(st, sp_, 5, idx2)[0])
st, sp_, _ = draw(5, 0x80200000, idx)
g, jj, _ = ok_draw(st, sp_, 5, idx)
check('pointer outside the tag data window: stock copy (no JUMP)', g and not jj)
st, sp_, _ = draw(5, IDX + 0x500000, idx[:10])
g, jj, _ = ok_draw(st, sp_, 5, idx[:10])
check('under 24 indices: stock copy', g and not jj)
g0 = E.r32(S['OCC_pbc_mapgen']); E.w32(S['OCC_pbc_mapgen'], g0 + 2); m1 = E.r32(S['OCC_pbc_miss'])
st, sp_, _ = draw(5, A, idx)
check('map load (pbc_mapgen changed): table + copies dropped, recorded again',
      E.r32(S['OCC_pbc_miss']) == m1 + 1 and E.r32(S['OCC_pbc_used']) < 0x1000 and E.r32(S['OCC_pbj_nc']) == 1 and ok_draw(st, sp_, 5, idx)[0])
check('hit path calls PrepareForDraw', 'prep' in calls)
E.w32(S['OCC_pbc_on'], 2); m2 = E.r32(S['OCC_pbc_miss']); h2 = E.r32(S['OCC_pbc_hits'])
idx3 = [random.randrange(65536) for _ in range(77)]
s1, e1, _ = draw(5, IDX + 0x70000, idx3); s2, e2, _ = draw(5, IDX + 0x70000, idx3)
g1, j1, _ = ok_draw(s1, e1, 5, idx3); g2, j2, _ = ok_draw(s2, e2, 5, idx3)
check('mode 2 (record + look up only): recorded then hit, both draws stock (no JUMP)',
      g1 and g2 and not j1 and not j2 and E.r32(S['OCC_pbc_miss']) == m2 + 1 and E.r32(S['OCC_pbc_hits']) == h2 + 1)
E.w32(S['OCC_pbc_on'], 5); set_get(PB)
r5 = []
for i in range(10):
    st, sp_, spb = draw(5, IDX + 0x70000, idx3); g, jj, err = ok_draw(st, sp_, 5, idx3); r5.append((g and spb, len(jj)))
check('mode 5: JUMP to an empty copy and straight back, then the stock draw; 8 copies, then plain stock',
      all(g for g, n in r5) and [n for g, n in r5] == [2] * 8 + [0, 0], str(r5))
set_get(sp_)
st, sp_, spb = draw(5, IDX + 0x70000, idx3); g, jj, err = ok_draw(st, sp_, 5, idx3)
check('mode 5: GET past the uses -> the empty copies are reused', g and spb and len(jj) == 2)
# --- BUG-010: the static window is the tag cache only (0x803A6000..0x819A6000); dynamic memory above it is stock
print('   scene counters: hits %d miss %d rerec %d saved %d' % tuple(E.r32(S['OCC_pbc_' + k]) for k in ('hits', 'miss', 'rerec', 'saved')))
check('window = Halo\'s tag cache: pbc_lo 0x803A6000, pbc_hi 0x819A6000',
      E.r32(S['OCC_pbc_lo']) == 0x803A6000 and E.r32(S['OCC_pbc_hi']) == 0x819A6000, '%08x' % E.r32(S['OCC_pbc_hi']))
E.mu.mem_map(0x81900000, 0x400000)                  # last tag-cache MB + the old gap 0x819A6000..0x82000000 (part)
E.w32(S['OCC_pbc_on'], 4); set_get(PB); pos[0] = PB + 0x10000
idx7 = [random.randrange(65536) for _ in range(120)]
for nm, a, cached in (('in the old gap (0x819A6000)', 0x819A6000, False), ('in the old gap (0x81C00000)', 0x81C00000, False),
                      ('last tag-cache page (0x819A5F00)', 0x819A5F00, True)):
    m0 = E.r32(S['OCC_pbc_miss']); h0 = E.r32(S['OCC_pbc_hits']); rr = []
    for i in range(2):
        set_get(pos[0] - 0x40 if i else PB)
        st, sp_, spb = draw(5, a, idx7); g, jj, _ = ok_draw(st, sp_, 5, idx7); rr.append((g and spb, len(jj)))
    dm = E.r32(S['OCC_pbc_miss']) - m0; dh = E.r32(S['OCC_pbc_hits']) - h0
    check('index stream %s: %s' % (nm, 'recorded then replayed (static)' if cached else 'stock, never recorded (dynamic)'),
          all(g for g, n in rr) and ((dm, dh, [n for g, n in rr]) == ((1, 1, [2, 2]) if cached else (0, 0, [0, 0]))),
          'miss +%d hits +%d jumps %s' % (dm, dh, [n for g, n in rr]))
E.w32(S['OCC_pbc_on'], 0)
print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
