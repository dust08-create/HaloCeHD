#!/usr/bin/env python3
"""screen.py - offline SCREENING simulator: runs a submission's exact pass list (docs/modules/tooling.md section 4)
on real console no-AA captures. It only decides which designs get console time; it never ranks a winner (rules 3-4).

  python3 tools/aa_eval/screen.py SUBMISSION.json --in NOAA.png --out OUT.png [--history PREV_OUT.png --H H.json]
      [--depth depth.npy] [--stencil weapon_mask.png] [--report rep.json] [--c-out standin.c]
  python3 tools/aa_eval/screen.py SUBMISSION.json --sequence DIR --mode-out NAME     (a step-pan: DIR/step*_noaa.png in
      order; history = the previous step's output, H = the ECC warp between the steps' no-AA frames; writes
      DIR/stepNN_NAME.png for crawl.py)
  python3 tools/aa_eval/screen.py --tfaa1x --in NOAA.png --out OUT.png    (the built-in TFAA 1X, the baseline TFAA implementation)

Model (each item is a rule the console stand-in must match, docs/modules/tooling.md):
- surfaces: 'scene' (the frame, in place; read as A8R8G8B8 with alpha = 1.0: the captures carry no scene alpha) and the
  submission's own surfaces (scale 1 / 0.5 / 0.25 of the region, A8R8G8B8, a clear colour, cleared every frame);
  'history' = the previous frame's final scene (read-only); 'depth' only with --depth (Halo's D24S8 through an A8R8G8B8
  view: a = depth[23:16], r = depth[15:8], g = depth[7:0], b = stencil; from a float depth in [0, 1]. Model only: the HW
  texture unit sees Z-compressed packets, the AA evaluation design round-1 facts).
- every texture read of a pass sees the surface as it was when the pass started (the console may see a neighbour
  already blended by the same pass: r2 6.4, slightly stronger smoothing; designs must not depend on either).
- texcoords: target pixel centre (x + 0.5, y + 0.5) mapped into the source's texel space (x scale), + the stage offset
  in source texels; 'projective': (s, t, q) = H (x + 0.5, y + 0.5, 1), divided per pixel. Filter point / bilinear,
  address CLAMP to the source region.
- per pixel: combiners -> alpha test (func, ref 0..255 vs the 8-bit alpha) -> stencil test -> Z test of the quad's z
  against the Z plane -> writes: colour (8-bit, blended: src * SF + dst * DF with the 8-bit values; write mask), Z
  (quad z, if zwrite), stencil (pass op). The Z plane starts as Halo's depth (--depth) or 1.0 everywhere (no capture:
  everything is 'geometry behind z = eps'); the stencil plane as --stencil (bit 0 = weapon) or 0.
- cost (b30 720 model, r0 1.2: fetch cost per full-screen pass by stage count + 1.25 ms x written fraction; a pass with
  a Z test pays 0.4 ms + pf x fetch, pf = the fraction of 4x4 packets with any passing pixel). Screening only."""
import argparse, json, math, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C
import rc

FETCH_MS = {0: 0.02, 1: 2.1, 2: 2.9, 3: 5.7, 4: 6.2}       # b30 720 full-screen fetch cost by sampled stages (r0 1.1)
WRITE_MS, ZCULL_MS, PACKET = 1.25, 0.4, 4   # PACKET: 4x4 reproduces r0's pf (b30 0.15 vs ~0.18, gpu2 0.009 vs ~0.01) from the 1X gate
CMP = {'never': lambda a, b: np.zeros_like(a, bool), 'less': np.less, 'equal': np.equal, 'lessequal': np.less_equal,
       'greater': np.greater, 'notequal': np.not_equal, 'greaterequal': np.greater_equal, 'always': lambda a, b: np.ones_like(a, bool)}
BLEND = ('zero', 'one', 'srccolor', 'invsrccolor', 'srcalpha', 'invsrcalpha', 'dstalpha', 'invdstalpha', 'dstcolor', 'invdstcolor')
SOP = ('keep', 'zero', 'replace', 'incr', 'decr', 'invert')


def _fetch(img, u, v, bilinear):
    """img (h, w, 4) float; u, v texel coordinates (texel centres at .5); CLAMP"""
    h, w = img.shape[:2]
    if not bilinear:
        x = np.clip(np.floor(u).astype(np.int64), 0, w - 1); y = np.clip(np.floor(v).astype(np.int64), 0, h - 1)
        return img[y, x]
    x, y = u - 0.5, v - 0.5; x0, y0 = np.floor(x), np.floor(y); fx, fy = (x - x0)[..., None], (y - y0)[..., None]
    x0, y0 = x0.astype(np.int64), y0.astype(np.int64)
    cx = lambda a: np.clip(a, 0, w - 1); cy = lambda a: np.clip(a, 0, h - 1)
    p = lambda xx, yy: img[cy(yy), cx(xx)]
    return (p(x0, y0) * (1 - fx) + p(x0 + 1, y0) * fx) * (1 - fy) + (p(x0, y0 + 1) * (1 - fx) + p(x0 + 1, y0 + 1) * fx) * fy


def _q8(x): return np.round(np.clip(x, 0, 1) * 255.0) / 255.0


def _factor(name, src, a_src, dst):
    if name not in BLEND: raise rc.SpecError('blend factor %r (have %s)' % (name, ' '.join(BLEND)))
    o = np.ones_like(dst[..., :3])
    return {'zero': 0 * o, 'one': o, 'srccolor': src, 'invsrccolor': 1 - src, 'srcalpha': a_src[..., None] * o,
            'invsrcalpha': (1 - a_src)[..., None] * o, 'dstalpha': dst[..., 3:4] * o, 'invdstalpha': (1 - dst[..., 3:4]) * o,
            'dstcolor': dst[..., :3], 'invdstcolor': 1 - dst[..., :3]}[name]


def depth_argb(depth, stencil=None):
    """float depth [0, 1] -> D24S8 read through an A8R8G8B8 view. The D24S8 word is (depth24 << 8) | stencil, so the
    little-endian view gives A = depth[23:16], R = depth[15:8], G = depth[7:0], B = the stencil byte
    ( section 3; r0 had a = stencil, r / g / b = depth hi..lo: fixed r0.2, found by kerf).
    Model only: on HW the texture unit sees Halo's Z-COMPRESSED packets, not depth (the AA evaluation design round-1 facts), so
    no design can read depth as a texture today and no round-1 submission does."""
    d = np.clip(np.round(depth * 0xFFFFFF), 0, 0xFFFFFF).astype(np.int64)
    st = np.zeros(d.shape, np.int64) if stencil is None else stencil.astype(np.int64) & 255
    return np.stack([(d >> 8 & 255) / 255.0, (d & 255) / 255.0, st / 255.0, (d >> 16 & 255) / 255.0], -1).astype(np.float32)


class Frame:
    def __init__(self, scene, history=None, depth=None, stencil=None, H=None):
        h, w = scene.shape[:2]; self.h, self.w = h, w
        self.surf = {'scene': np.concatenate([scene.astype(np.float32), np.ones((h, w, 1), np.float32)], -1)}
        if history is not None: self.surf['history'] = np.concatenate([history.astype(np.float32), np.ones((h, w, 1), np.float32)], -1)
        if depth is not None: self.surf['depth'] = depth_argb(depth, stencil)
        self.z = np.ones((h, w), np.float32) if depth is None else depth.astype(np.float32).copy()
        self.st = np.zeros((h, w), np.int64) if stencil is None else stencil.astype(np.int64).copy()
        self.H = np.eye(3) if H is None else np.asarray(H, np.float64)
        self.readonly = {'history', 'depth'}


def run_pass(fr, p, quant=False):
    """one pass of the submission; returns its report (written fraction, pf, cost)"""
    tgt = p.get('target', 'scene')
    if tgt not in fr.surf or tgt in fr.readonly: raise rc.SpecError('pass %s: target %r is not a writable surface' % (p.get('name'), tgt))
    T = fr.surf[tgt]; th, tw = T.shape[:2]
    yy, xx = np.mgrid[0:th, 0:tw].astype(np.float64); px, py = xx + 0.5, yy + 0.5
    snap = {k: v.copy() for k, v in fr.surf.items()}               # reads see the pass-start state
    st = p.get('stages', [])
    if len(st) > 4: raise rc.SpecError('pass %s: %d texture stages > 4' % (p.get('name'), len(st)))
    tex = []
    for i in range(4):
        s = st[i] if i < len(st) else None
        if not s or not s.get('source'): tex.append(np.zeros((th * tw, 4), np.float32)); continue
        src = s['source']
        if src not in snap:
            raise rc.SpecError('pass %s stage %d: source %r not available (%s)' % (p.get('name'), i, src,
                               'needs --depth: not screenable without a depth capture' if src == 'depth' else
                               'needs --history (a step sequence)' if src == 'history' else 'unknown surface'))
        S = snap[src]; sh_, sw_ = S.shape[:2]
        if s.get('mode', 'project2d') != 'project2d': raise rc.SpecError('stage mode %r: not modelled' % s.get('mode'))
        if s.get('projective'):
            Hm = fr.H
            q = Hm[2, 0] * px + Hm[2, 1] * py + Hm[2, 2]
            u = (Hm[0, 0] * px + Hm[0, 1] * py + Hm[0, 2]) / q; v = (Hm[1, 0] * px + Hm[1, 1] * py + Hm[1, 2]) / q
            u, v = u * sw_ / tw, v * sh_ / th
        else:
            u, v = px * sw_ / tw, py * sh_ / th
        u = u + s.get('dx', 0.0); v = v + s.get('dy', 0.0)
        tex.append(_fetch(S, u, v, s.get('filter', 'bilinear') == 'bilinear').reshape(-1, 4).astype(np.float32))
    words = rc.encode(p['ps'])
    rgb, a = rc.evaluate(words, tex, quant)
    rgb, a = _q8(rgb.reshape(th, tw, 3)), _q8(a.reshape(th, tw))
    ok = np.ones((th, tw), bool)
    at = p.get('alpha_test')
    if at: ok &= CMP[at.get('func', 'greater')](np.round(a * 255), at.get('ref', 0))
    full = (th, tw) == (fr.h, fr.w)
    zt, sp = p.get('z'), p.get('stencil')
    if (zt or sp) and not full: raise rc.SpecError('pass %s: Z / stencil only on full-size targets (they share Halo\'s depth)' % p.get('name'))
    zpass_tiles = None
    if sp and sp.get('func', 'always') != 'always':
        ref_, m = sp.get('ref', 0), sp.get('mask', 0xFF)
        ok &= CMP[sp['func']](np.full_like(fr.st, ref_ & m), fr.st & m)
    if zt and zt.get('func', 'always') != 'always':
        zq = np.float32(zt.get('quad_z', 0.0))
        zok = CMP[zt['func']](np.full_like(fr.z, zq), fr.z)
        t = zok[:th - th % PACKET or th, :tw - tw % PACKET or tw]
        zpass_tiles = float(t.reshape(t.shape[0] // PACKET, PACKET, -1, PACKET).any(axis=(1, 3)).mean()) if t.size else 0.0
        ok &= zok
    dst = T
    bl = p.get('blend')
    if bl:
        sf = _factor(bl.get('src', 'one'), rgb, a, dst); df = _factor(bl.get('dst', 'zero'), rgb, a, dst)
        op = bl.get('op', 'add')
        s_, d_ = rgb * sf, dst[..., :3] * df
        col = {'add': s_ + d_, 'subtract': s_ - d_, 'revsubtract': d_ - s_, 'min': np.minimum(rgb, dst[..., :3]),
               'max': np.maximum(rgb, dst[..., :3])}[op]
        col = _q8(col)
        aout = a                                                     # (alpha blended like rgb is not modelled: writes a)
    else:
        col, aout = rgb, a
    cw = p.get('color_write', 'rgb')
    new = dst.copy()
    for ci, ch in enumerate('rgb'):
        if ch in cw: new[..., ci] = np.where(ok, col[..., ci], dst[..., ci])
    if 'a' in cw: new[..., 3] = np.where(ok, aout, dst[..., 3])
    fr.surf[tgt] = new
    if zt and zt.get('write'): fr.z = np.where(ok, np.float32(zt.get('quad_z', 0.0)), fr.z)
    if sp and sp.get('pass_op', 'keep') != 'keep':
        o = sp['pass_op']; r_ = sp.get('ref', 0); wm = sp.get('write_mask', 0xFF)
        nv = {'zero': 0 * fr.st, 'replace': 0 * fr.st + r_, 'incr': np.minimum(fr.st + 1, 255), 'decr': np.maximum(fr.st - 1, 0),
              'invert': ~fr.st & 255}[o]
        fr.st = np.where(ok, (fr.st & ~wm) | (nv & wm), fr.st)
    nfetch = sum(1 for s in st if s and s.get('source'))
    area = th * tw / float(fr.h * fr.w); wfrac = float(ok.mean()) * area if cw else 0.0
    cost = (ZCULL_MS + zpass_tiles * FETCH_MS[nfetch] * area) if zpass_tiles is not None else FETCH_MS[nfetch] * area
    cost += WRITE_MS * wfrac
    return {'pass': p.get('name'), 'target': tgt, 'stages': nfetch, 'written_frac': wfrac, 'pf': zpass_tiles,
            'est_ms_b30_720': round(cost, 3), 'words': words}


def run(spec, scene, history=None, depth=None, stencil=None, H=None, quant=False):
    """the whole submission on one frame -> (output rgb (h, w, 3), report)"""
    fr = Frame(scene, history, depth, stencil, H)
    for name, sd in (spec.get('surfaces') or {}).items():
        if name in fr.surf: raise rc.SpecError('surface name %r is reserved' % name)
        sc = sd.get('scale', 1.0)
        if sc not in (1.0, 0.5, 0.25): raise rc.SpecError('surface %s: scale 1 / 0.5 / 0.25' % name)
        h, w = int(math.ceil(fr.h * sc)), int(math.ceil(fr.w * sc))
        fr.surf[name] = np.broadcast_to(rc._col(rc._u32(sd.get('clear', 0)))[[0, 1, 2, 3]], (h, w, 4)).astype(np.float32).copy()
    rep = [run_pass(fr, p, quant) for p in spec['passes']]
    return fr.surf['scene'][..., :3].copy(), {'name': spec.get('name'), 'passes': rep,
                                              'est_ms_b30_720': round(sum(r['est_ms_b30_720'] for r in rep), 3)}


TFAA1X = {'name': 'tfaa1x (the baseline TFAA implementation)', 'passes': [{
    'name': 'tfaa1x', 'target': 'scene',
    'stages': [{'source': 'scene', 'filter': 'bilinear', 'dx': 0, 'dy': 0.5}, {'source': 'scene', 'filter': 'bilinear', 'dx': 0, 'dy': -0.5},
               {'source': 'scene', 'filter': 'bilinear', 'dx': 0.5, 'dy': 0}, {'source': 'scene', 'filter': 'bilinear', 'dx': -0.5, 'dy': 0}],
    'ps': rc.TFAA1X_PS, 'alpha_test': {'func': 'greater', 'ref': 16},
    'blend': {'src': 'srcalpha', 'dst': 'invsrcalpha', 'op': 'add'}, 'color_write': 'rgb'}]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('spec', nargs='?'); ap.add_argument('--tfaa1x', action='store_true')
    ap.add_argument('--in', dest='inp'); ap.add_argument('--out'); ap.add_argument('--history'); ap.add_argument('--H')
    ap.add_argument('--depth'); ap.add_argument('--stencil'); ap.add_argument('--report'); ap.add_argument('--c-out')
    ap.add_argument('--sequence'); ap.add_argument('--mode-out'); ap.add_argument('--quant', action='store_true')
    a = ap.parse_args(argv)
    spec = TFAA1X if a.tfaa1x else json.load(open(a.spec))
    if a.sequence:
        import glob
        import re
        steps = sorted(glob.glob(os.path.join(a.sequence, 'step*_noaa.png')))
        sf = os.path.join(a.sequence, 'steps.json')
        yp = {int(e['step']): (e['yaw'], e['pitch']) for e in json.load(open(sf))} if os.path.exists(sf) else {}
        prev_in = prev_out = None; prev_k = None; reps = []; warps = []
        for f in steps:
            cur = C.load(f); H = None; k = int(re.search(r'step(\d+)_', os.path.basename(f)).group(1))
            hist = cur                                 # first step / rejected warp: history reset to the current frame
            if prev_in is not None:
                # the camera warp of crawl.py (common.camera_warp: the weapon / AI must not drive it): prev(H x) ~ cur(x)
                pred = (C.yaw_pitch_homography(yp[k][0] - yp[prev_k][0], yp[k][1] - yp[prev_k][1], cur.shape[1], cur.shape[0])
                        if prev_k in yp and k in yp else None)
                H, info = C.camera_warp(prev_in, cur, valid=~C.hud_mask(cur.shape), pred=pred)
                warps.append({'k': [prev_k, k], **({'reset': info['reject']} if H is None else {'centre_shift': info['centre_shift']})})
                if H is not None: hist = prev_out
            out, rep = run(spec, cur, history=hist, H=H, quant=a.quant)
            C.save(f.replace('_noaa.png', '_%s.png' % (a.mode_out or 'cand')), out); reps.append(rep['est_ms_b30_720'])
            prev_in, prev_out, prev_k = cur, out, k
        print(json.dumps({'steps': len(steps), 'est_ms_b30_720': reps, 'warps': warps}))
        return
    scene = C.load(a.inp)
    out, rep = run(spec, scene, C.load(a.history) if a.history else None, np.load(a.depth) if a.depth else None,
                   (np.asarray(__import__('PIL.Image', fromlist=['Image']).open(a.stencil).convert('L')) > 127).astype(np.int64) if a.stencil else None,
                   json.load(open(a.H)) if a.H else None, a.quant)
    if a.out: C.save(a.out, out)
    for r in rep['passes']: print('%-16s target %-8s stages %d written %.4f pf %s  est %.2f ms' % (r['pass'], r['target'], r['stages'], r['written_frac'], 'full' if r['pf'] is None else '%.3f' % r['pf'], r['est_ms_b30_720']))
    print('total est %.2f ms (b30 720 model; screening only)' % rep['est_ms_b30_720'])
    if a.c_out:
        with open(a.c_out, 'w') as f:
            f.write('\n\n'.join(rc.as_c(r['words'], 'ps_%s' % (r['pass'] or i)) for i, r in enumerate(rep['passes'])) + '\n')
    if a.report:
        for r in rep['passes']: r['words'] = ['0x%08X' % x for x in r['words']]
        C.dump(rep, a.report)
    return out, rep


if __name__ == '__main__':
    main()
