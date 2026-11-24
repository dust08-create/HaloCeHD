#!/usr/bin/env python3
"""costest.py - the measured NV2A post-AA cost model (docs/modules/tooling.md): per-pass GPU ms at b30 720
direct, fitted to every per-pass span of the round-1 HW bench () plus TFAA 1X.

  python3 tools/aa_eval/costest.py SUBMISSION.json                  # Z-culled passes priced from f (default 0.030, thin edges)
  python3 tools/aa_eval/costest.py SUBMISSION.json --in NOAA.png    # Z masks measured on a frame with screen.py (t2 / t8)
  python3 tools/aa_eval/costest.py SUBMISSION.json --f 0.04 --shape block
  python3 tools/aa_eval/costest.py --tfaa1x                         # the shipped TFAA 1X pass
  python3 tools/aa_eval/costest.py --fitcheck                       # the model against every measured r1 pass

Model (ms, paused b30 720; battle = paused x 1.03):
  full pass   (every target pixel shaded; scale s_t):  A*R*s_t^2 + B*Vc + Q*Vd + W*own
  Z-culled    (z func not always; full-size target):   Z0 + pz*(A*R + B*Vc)*(1 + H*nf)
  R  = ceil(sampled stages / 2), at least 1   (texture stages are issued in pairs)
  Vc = sum over stages of the source's area in full-screen units when the source is not finer than the target
       (scene / history / a full-res own surface = 1, a 0.25 surface = 1/16)
  Vd = sum over stages of min(source area, footprint * s_t^2) when the source is finer than the target (decimated
       reads; footprint 4 bilinear / 1 point)
  pz = C2*t2 + C8*t8, t2 / t8 = fraction of 2x2 quads / 8x8 tiles with any Z-passing pixel. Without a frame:
       thin edge masks t2 = 2.1 f, t8 = 7 f; block masks (4x4-aligned blocks) t2 = f, t8 = 2 f; f = Z-mask pixel fraction
  nf = distinct full-res surfaces other than the target read by a Z-culled pass (history, an own full-res surface)
  own = 1 when a full pass writes colour into an own full-res surface instead of the scene in place (keel P1)
Not in the model (no measured variation): render-target format (everything measured is A8R8G8B8), blend (0 +- 0.01),
combiner count (<= 8 free), stencil (no cull saving: a stencil-only gate is a full pass).
UNMODELLED (reported as such, never as a number): a pass that is not one screen-aligned quad, i.e. one with a "draw" /
"geometry" / "primitive" other than "quad", or any of "vertices", "vertex_shader", "vs", "vertex_buffer", "lines", "strips"
(screen-space strips or lines, meshes, wireframe replays, CPU-built vertex buffers): the r1 fit has no vertex-program,
line-setup or vertex-upload term (docs/modules/tooling.md). Its Z masks are not measured either: Z-culled passes after it fall
back to --f."""
import argparse, json, math, os, sys

A, B, Q, Z0, C2, C8, H, W = 1.53, 0.75, 1.56, 0.41, 1.32, 0.235, 0.17, 0.18   # fit r1 (docs/modules/tooling.md); Z0 measured (B1)
BATTLE, BUDGET, MARGIN = 1.03, 6.0, 0.3
SHAPES = {'thin': (2.1, 7.0), 'block': (1.0, 2.0)}
FULLRES = {'scene', 'history', 'depth'}

# Measured, paused b30 720 (bench025 cost.json, 10 x 1 s window medians), with the Z mask's t2 / t8 that screen.py gives for
# the design on the HW b30 static2 no-AA frame (r1score/b30_battle/noaa.png). keel9 / kerf132 = detector ref 9 / 132.
MEASURED = {
    'penny':   {'zmask': (0.1007, 0.2004), 'ms': {'p0a_detect_ring': 1.794, 'p0b_detect_inner': 1.702, 'p1_ztransfer': 1.573, 'p2_blend': 1.502}},
    'keel':    {'zmask': (0.0778, 0.2443), 'ms': {'p1_detect': 3.254, 'p2_along_edge': 1.381, 'p3_temporal': 1.067}},
    'keel9':   {'zmask': (0.0615, 0.2106), 'ms': {'p1_detect': 3.171, 'p2_along_edge': 1.202, 'p3_temporal': 0.934}, 'json': 'keel'},
    'kerf':    {'zmask': (0.0618, 0.2081), 'ms': {'detect': 3.087, 'classify': 1.205, 'reconstruct': 1.202}},
    'kerf132': {'zmask': (0.0485, 0.1782), 'ms': {'detect': 3.040, 'classify': 1.045, 'reconstruct': 1.060}, 'json': 'kerf'},
    'tfaa1x':  {'zmask': None, 'ms': {'tfaa1x': 6.032}},
}
R1_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'tests', 'data', 'aa-comp', 'r1')


def scales(spec):
    s = {k: 1.0 for k in FULLRES}
    for name, sd in (spec.get('surfaces') or {}).items(): s[name] = float(sd.get('scale', 1.0))
    return s


QUAD = (None, 'quad', 'fullscreen_quad', 'screen_quad')
VERTEX_KEYS = ('vertices', 'vertex_shader', 'vs', 'vertex_buffer', 'lines', 'strips')


def unmodelled(p):
    """None for a screen-aligned quad pass (the fitted kind), else why the model cannot price it"""
    for k in ('draw', 'geometry', 'primitive'):
        v = p.get(k)
        if isinstance(v, dict): v = v.get('primitive', 'custom')
        if v not in QUAD: return '%s %s: vertex / setup work, not in the fragment fit' % (k, str(v)[:48])
    for k in VERTEX_KEYS:
        if k in p: return '%r: vertex / setup work, not in the fragment fit' % k
    return None


def zculled(p):
    z = p.get('z')
    return bool(z) and z.get('func', 'always') != 'always'


def shape_of(p, sc):
    """the cost-relevant shape of one pass"""
    tgt = p.get('target', 'scene'); st_ = sc.get(tgt, 1.0)
    stages = [s for s in p.get('stages', []) if s and s.get('source')]
    R = max(1, math.ceil(len(stages) / 2.0)); Vc = Vd = 0.0; foreign = set(); notes = []
    for s in stages:
        src = s['source']; ss = sc.get(src, 1.0)
        if ss > st_:
            Vd += min(ss * ss, (4.0 if s.get('filter', 'bilinear') == 'bilinear' else 1.0) * st_ * st_)
        else:
            Vc += ss * ss
        if src != tgt and ss == 1.0 and zculled(p): foreign.add(src)
        if s.get('mode', 'project2d') != 'project2d': notes.append('dependent read %r: not measured, priced as a plain tap' % s.get('mode'))
    if p.get('stencil') and p['stencil'].get('func', 'always') != 'always' and not zculled(p):
        notes.append('stencil gate only: no cull saving (T0b), priced as a full pass')
    own = int(tgt != 'scene' and st_ == 1.0 and bool(p.get('color_write', 'rgb')) and not zculled(p))
    return {'target': tgt, 's_t': st_, 'stages': len(stages), 'R': R, 'Vc': round(Vc, 4), 'Vd': round(Vd, 4),
            'nf': len(foreign), 'own': own, 'zc': zculled(p), 'notes': notes}


def pz_of(t2, t8): return min(1.0, C2 * t2 + C8 * t8)


def pass_ms(sh, pz=None):
    if sh['zc']:
        return Z0 + pz * (A * sh['R'] + B * sh['Vc']) * (1 + H * sh['nf'])
    return A * sh['R'] * sh['s_t'] ** 2 + B * sh['Vc'] + Q * sh['Vd'] + W * sh['own']


def zmasks_from_frame(spec, img):
    """t2 / t8 of every Z-culled pass's Z-passing set, by running the chain in screen.py on img (history = img)"""
    import numpy as np
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import screen, rc
    hist = img if any(s.get('source') == 'history' for p in spec['passes'] for s in p.get('stages', [])) else None
    fr = screen.Frame(img, hist)
    for name, sd in (spec.get('surfaces') or {}).items():
        sc_ = sd.get('scale', 1.0); h, w = int(math.ceil(fr.h * sc_)), int(math.ceil(fr.w * sc_))
        fr.surf[name] = np.broadcast_to(rc._col(rc._u32(sd.get('clear', 0)))[[0, 1, 2, 3]], (h, w, 4)).astype(np.float32).copy()

    def tiles(m, k):
        t = m[:m.shape[0] - m.shape[0] % k, :m.shape[1] - m.shape[1] % k]
        return float(t.reshape(t.shape[0] // k, k, -1, k).any(axis=(1, 3)).mean()) if t.size else 0.0
    out = {}
    for p in spec['passes']:
        if unmodelled(p): break                     # screen.py would draw it as a quad: masks after it are unknown
        if zculled(p):
            zq = np.float32(p['z'].get('quad_z', 0.0)); m = screen.CMP[p['z']['func']](np.full_like(fr.z, zq), fr.z)
            out[p.get('name')] = (tiles(m, 2), tiles(m, 8), float(m.mean()))
        screen.run_pass(fr, p)
    return out


def estimate(spec, masks=None, f=0.030, shape='thin'):
    """-> {'passes': [...], 'paused_ms', 'battle_ms', 'verdict'}; masks = {pass name: (t2, t8[, f])} or None"""
    sc = scales(spec); rows = []; k2, k8 = SHAPES[shape]
    for p in spec['passes']:
        sh = shape_of(p, sc); row = dict(sh, name=p.get('name'))
        why = unmodelled(p)
        if why:
            row.update(ms=None, unmodelled=why); rows.append(row); continue
        if sh['zc']:
            pf = p.get('est_zfrac', f)
            if masks and p.get('name') in masks:
                t2, t8 = masks[p['name']][:2]; row['pz_from'] = 'frame'
            else:
                t2, t8 = min(1.0, k2 * pf), min(1.0, k8 * pf); row['pz_from'] = 'f=%.3f %s' % (pf, shape)
            row.update(t2=round(t2, 4), t8=round(t8, 4), pz=round(pz_of(t2, t8), 4))
            row['ms'] = pass_ms(sh, row['pz'])
        else:
            row['ms'] = pass_ms(sh)
        row['ms'] = round(row['ms'], 3); rows.append(row)
    paused = round(sum(r['ms'] for r in rows if r['ms'] is not None), 3); battle = round(paused * BATTLE, 3)
    um = [r['name'] for r in rows if r['ms'] is None]
    verdict = 'ok' if battle <= BUDGET - MARGIN else ('tight (inside the %.1f ms margin)' % MARGIN if battle <= BUDGET else 'OVER budget')
    if um:
        verdict = ('unmodelled: %d pass(es) (%s) have no estimate; the modelled part alone is %s' % (len(um), ', '.join(um), verdict)
                   if battle <= BUDGET else 'OVER budget on the modelled passes alone; %d more unmodelled (%s)' % (len(um), ', '.join(um)))
    return {'name': spec.get('name'), 'passes': rows, 'paused_ms': paused, 'battle_ms': battle, 'verdict': verdict,
            'unmodelled': um, 'complete': not um}


def tfaa1x_spec():
    return {'name': 'tfaa1x', 'passes': [{'name': 'tfaa1x', 'target': 'scene', 'stages': [
        {'source': 'scene', 'filter': 'bilinear', 'dx': 0, 'dy': 0.5}, {'source': 'scene', 'filter': 'bilinear', 'dx': 0, 'dy': -0.5},
        {'source': 'scene', 'filter': 'bilinear', 'dx': 0.5, 'dy': 0}, {'source': 'scene', 'filter': 'bilinear', 'dx': -0.5, 'dy': 0}],
        'alpha_test': {'func': 'greater', 'ref': 16}, 'blend': {'src': 'srcalpha', 'dst': 'invsrcalpha', 'op': 'add'}, 'z': None}]}


def fitcheck():
    """[(design, pass, measured, model, err)] for every measured r1 pass"""
    out = []
    for d, m in MEASURED.items():
        spec = tfaa1x_spec() if d == 'tfaa1x' else json.load(open(os.path.join(R1_DIR, m.get('json', d), 'submission.json')))
        masks = {p['name']: m['zmask'] for p in spec['passes'] if zculled(p)} if m['zmask'] else None
        est = estimate(spec, masks)
        for r in est['passes']:
            meas = m['ms'][r['name']]; out.append((d, r['name'], meas, r['ms'], round(r['ms'] - meas, 3)))
    return out


def report(est):
    L = ['%s: b30 720 estimate (costest, docs/modules/tooling.md)' % est['name'],
         '  %-20s %-9s %3s %2s %6s %6s %2s %-22s %6s' % ('pass', 'kind', 'stg', 'R', 'Vc', 'Vd', 'nf', 'pz (t2 / t8)', 'ms')]
    for r in est['passes']:
        if r['ms'] is None:
            L.append('  %-20s %-9s %s' % (r['name'], 'UNMODELLED', r['unmodelled'])); continue
        kind = 'z-culled' if r['zc'] else ('full' if r['s_t'] == 1.0 else 'reduced %g' % r['s_t'])
        pz = '%.3f (%.3f/%.3f) %s' % (r['pz'], r['t2'], r['t8'], r['pz_from']) if r['zc'] else ''
        L.append('  %-20s %-9s %3d %2d %6.3f %6.3f %2d %-22s %6.3f' % (r['name'], kind, r['stages'], r['R'], r['Vc'], r['Vd'], r['nf'], pz, r['ms']))
        for n in r['notes']: L.append('      note: ' + n)
    L.append('  %s %.2f ms, battle %.2f ms (x %.2f): %s (budget %.1f, recommended margin %.1f)' % (
        'paused (modelled passes only)' if est['unmodelled'] else 'paused', est['paused_ms'], est['battle_ms'], BATTLE, est['verdict'], BUDGET, MARGIN))
    return '\n'.join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('spec', nargs='?'); ap.add_argument('--tfaa1x', action='store_true'); ap.add_argument('--fitcheck', action='store_true')
    ap.add_argument('--in', dest='inp', help='a no-AA frame: measure the Z masks with screen.py')
    ap.add_argument('--f', type=float, default=0.030, help='Z-mask pixel fraction when no frame is given (r1 HW: 0.025-0.036 at b30)')
    ap.add_argument('--shape', choices=sorted(SHAPES), default='thin'); ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    if a.fitcheck:
        rows = fitcheck(); errs = [r[4] for r in rows]
        print('%-8s %-20s %8s %8s %8s' % ('design', 'pass', 'measured', 'model', 'err'))
        for d, n, m, e, er in rows: print('%-8s %-20s %8.3f %8.3f %+8.3f (%+.1f%%)' % (d, n, m, e, er, 100 * er / m))
        print('rms %.3f ms, max |err| %.3f ms over %d passes' % (math.sqrt(sum(x * x for x in errs) / len(errs)), max(map(abs, errs)), len(errs)))
        return rows
    if not a.tfaa1x and not a.spec: ap.error('give SUBMISSION.json, --tfaa1x or --fitcheck')
    spec = tfaa1x_spec() if a.tfaa1x else json.load(open(a.spec))
    masks = None
    if a.inp:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import common as C
        masks = zmasks_from_frame(spec, C.load(a.inp))
    est = estimate(spec, masks, a.f, a.shape)
    print(json.dumps(est, indent=1) if a.json else report(est))
    return est


if __name__ == '__main__':
    main()
