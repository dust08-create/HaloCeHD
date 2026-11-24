#!/usr/bin/env python3
"""test_seam_count.py - tools/seam_count.py (task 042 P0). Plain unittest, no console: python3 tests/test_seam_count.py
ui.map (empty BSP) is optional: re/maps/ui.map or mod/re/maps/ui.map, or $SEAM_UI_MAP; the test is skipped without it."""
import os, random, struct, sys, unittest
import numpy as np
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import seam_count as SC

F32 = np.float32
CUBE = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]
CUBE_T = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (3, 6, 2), (3, 7, 6), (0, 4, 7), (0, 7, 3), (1, 2, 6), (1, 6, 5)]   # outward


def bits_of(verts, tris):
    p = np.array(verts, F32)
    return np.ascontiguousarray(p[np.array(tris)]).view(np.uint32).reshape(len(tris), 3, 3)


def ref_model(bits):
    """a plain sequential transcription of se_weld / se_tri / se_edge (src/seam.c), the oracle for the vectorised model"""
    pos = bits.view(F32).reshape(-1, 3, 3)
    vh = {}; E = {}; nf = 0
    for t in range(len(pos)):
        v = []; bad = False
        for k in range(3):
            p = pos[t, k]
            if not all(abs(x) < F32(1e5) for x in p): bad = True; break
            key = tuple(int(x) for x in bits[t, k])
            v.append(vh.setdefault(key, len(vh)))
        if bad or len(set(v)) < 3: continue
        A, B, C = pos[t]
        u = B - A; w = C - A
        n = np.array([u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]], F32)
        l2 = F32(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
        if not l2 > F32(1e-12): continue
        n = n * (F32(1) / np.sqrt(l2)); nf += 1
        for k in range(3):
            p, q = v[k], v[(k + 1) % 3]; key = (min(p, q), max(p, q))
            e = E.get(key)
            if e is None: E[key] = dict(a=p, n1=n, open=True, flat=False, nfaces=1)
            else:
                e['nfaces'] += 1
                if e['open']:
                    e['open'] = False
                    c = F32(e['n1'][0] * n[0] + e['n1'][1] * n[1] + e['n1'][2] * n[2])
                    if e['a'] == p: pass
                    elif c > F32(0.99985): e['flat'] = True
    return dict(nv=len(vh), nf=nf, raw=len(E), flat=sum(e['flat'] for e in E.values()), open=sum(e['open'] for e in E.values()))


class Model(unittest.TestCase):
    def test_cube(self):
        m = SC.build_model(bits_of(CUBE, CUBE_T), np.zeros(12, bool))
        self.assertEqual((m['nv'], m['nf'], m['raw'], m['flat'], m['kept'], m['open'], m['incons']), (8, 12, 18, 6, 12, 0, 0))

    def test_quad_and_open(self):
        v = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
        m = SC.build_model(bits_of(v, [(0, 1, 2), (0, 2, 3)]), np.zeros(2, bool))
        self.assertEqual((m['raw'], m['flat'], m['open'], m['kept']), (5, 1, 4, 4))

    def test_inconsistent_winding(self):
        v = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
        m = SC.build_model(bits_of(v, [(0, 1, 2), (0, 3, 2)]), np.zeros(2, bool))        # second face winds the shared edge the same way
        self.assertEqual((m['incons'], m['flat']), (1, 0))

    def test_skips(self):
        v = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (2, 2, 2), (float('nan'), 0, 0)]
        m = SC.build_model(bits_of(v, [(0, 1, 2), (0, 0, 1), (0, 1, 3), (0, 1, 4)]), np.array([0, 0, 1, 0], bool))
        self.assertEqual((m['nf'], m['dup'], m['badv'], m['skipped']), (1, 1, 1, 1))

    def test_random_vs_reference(self):
        rnd = random.Random(7)
        g = 12
        verts = [(x, y, rnd.choice([0, 0, 0, 0.5, 2])) for x in range(g) for y in range(g)]
        tris = []
        for x in range(g - 1):
            for y in range(g - 1):
                a, b, c, d = x * g + y, (x + 1) * g + y, (x + 1) * g + y + 1, x * g + y + 1
                tris += [(a, b, c), (a, c, d)] if rnd.random() < 0.5 else [(a, b, d), (b, c, d)]
        for _ in range(30): tris.append(tuple(rnd.randrange(len(verts)) for _ in range(3)))           # garbage: dup corners, non-manifold, reversed
        b = bits_of(verts, tris)
        want = ref_model(b); got = SC.build_model(b, np.zeros(len(tris), bool))
        for k in want: self.assertEqual(want[k], got[k], k)

    def test_sizes(self):
        z = SC.sizes(19000, 52000, 36000, 35000)                      # the proposal's b30-class example: ~3.1 MB at 48 B, ~2.5 MB at 32 B
        self.assertAlmostEqual(z['res48'] / SC.MB, 3.1, delta=0.35); self.assertAlmostEqual(z['res32'] / SC.MB, 2.5, delta=0.35)


class FakeMap:
    """just enough of HaloMap for parse_bsp / count_bsp: shaders by tag id"""
    def __init__(s, shaders): s.tags = []; s.byid = shaders
    def u16(s, va): return s.mem[va]


class Synthetic(unittest.TestCase):
    def test_bsp(self):
        la = 0x81000000; img = bytearray(0x4000)
        def P(va, fmt, *a): struct.pack_into(fmt, img, va - la, *a)
        T = la + 0x100; surf = la + 0x800; lm = la + 0x300; mats = la + 0x400; res = la + 0x20; vbs = la + 0x1800
        P(la, '<I', T); P(T + 0xF8, '<II', 12 + 2, surf); P(T + 0x104, '<II', 1, lm)
        tr = CUBE_T + [(0, 1, 2), (0, 2, 3)]
        for i, t in enumerate(tr): P(surf + 6 * i, '<3H', *t)
        P(lm + 0x14, '<II', 3, mats)
        for i, (first, cnt, hid) in enumerate([(0, 12, 1), (12, 1, 2), (13, 1, 1)]):          # opaque, transparent (excluded), opaque but bad vb desc
            M = mats + 0x100 * i
            P(M + 0xC, '<I', hid); P(M + 0x14, '<II', first, cnt); P(M + 0xAC, '<H', 0xFFFF)
            P(M + 0xB0, '<HxxI', 1, 8 if i < 2 else 3); P(M + 0xB0 + 0x10, '<I', res + 12 * i)
            P(res + 12 * i + 4, '<I', vbs if i < 2 else 0)
        for i, v in enumerate(CUBE): P(vbs + 32 * i, '<3f', *v)
        fm = FakeMap({1: dict(cls='senv', data=1), 2: dict(cls='sotr', data=2)})
        fm.d = bytes(img); fm.mem = {}
        info = {1: ('senv', 3, 0), 2: ('sotr', 5, 0)}
        old = SC.shader_info; SC.shader_info = lambda M, h: info.get(h)
        try:
            P_ = SC.parse_bsp(fm, dict(i=0, off=0, size=len(img), la=la, tag='syn'))
            self.assertEqual([m['why'] for m in P_['mats']], [None, 'transparent', 'vbdesc'])
            self.assertTrue(SC.partition(P_['ns'], P_['mats'])['ok'])
            r = SC.count_bsp(fm, dict(i=0, off=0, size=len(img), la=la, tag='syn'))
        finally: SC.shader_info = old
        self.assertEqual((r['ns'], r['kept_tris'], r['vc_sum'], r['model']['nv'], r['model']['raw'], r['model']['flat']), (14, 12, 8, 8, 18, 6))
        self.assertEqual(r['excl']['transparent'], 1)

    def test_partition(self):
        mk = lambda a: [dict(first=f, cnt=c) for f, c in a]
        self.assertTrue(SC.partition(10, mk([(0, 4), (4, 6)]))['ok'])
        self.assertEqual(SC.partition(10, mk([(0, 4), (5, 5)]))['gaps'], 1)
        self.assertEqual(SC.partition(10, mk([(0, 6), (4, 6)]))['overlap'], 2)
        self.assertEqual(SC.partition(10, mk([(0, 4)]))['tail'], 6)


class UiMap(unittest.TestCase):
    def test_ui_empty_bsp(self):
        c = [os.environ.get('SEAM_UI_MAP', ''), os.path.join(ROOT, 're', 'maps', 'ui.map'), os.path.join(ROOT, 'mod', 're', 'maps', 'ui.map'),
             '/mnt/user-data/uploads/Halo720Project/mod/re/maps/ui.map']
        p = next((x for x in c if x and os.path.exists(x)), None)
        if not p: self.skipTest('ui.map not present')
        r = SC.mapres(p)
        self.assertEqual(len(r['bsps']), 1)
        b = r['bsps'][0]
        self.assertEqual((b['ns'], b['nmat'], b['kept_tris'], b['model']['raw'], b['model']['nv']), (0, 0, 0, 0, 0))
        self.assertEqual(b['nl'], 2); self.assertTrue(b['part']['ok'])


if __name__ == '__main__': unittest.main()
