#!/usr/bin/env python3
"""score.py - static quality of AA candidates on one paused frame (docs/modules/tooling.md section 3).

  python3 tools/aa_eval/score.py --dir caps/aa-r1/<scene>/static2 [--scene b30_battle] [--canaries] [--out result.json]   (old hwcap session layout, archived in #634 S9, below)
  python3 tools/aa_eval/score.py --ref SS.png [--ref-rep SS_r1.png ...] --noaa NOAA.png [--noaa-rep NOAA_r1.png ...]
      --cand tfaa1x=TFAA.png[+TFAA_r1.png...] [--cand NAME=PATH ...] [--canaries] [--scene b30]
      [--hud default|none|boxes.json] [--depth depth.npy] [--ref-shift hw|none|auto|DX,DY] [--out result.json] [--crops DIR]

All images: the same frame (one paused scene, one camera), 1280x720 (any size works; HUD boxes scale).
--ref is the plain 4X SUPERSAMPLE capture (ini 7, never the GAUSSIAN 4X SS: docs/modules/tooling.md). Repeat captures
(--ref-rep / --noaa-rep / PATH+REP) give the noise mask and the noise floor. --canaries adds the calibration canaries
(no-AA, 3x3 box blur, Gaussian sigma 1, the ideal edge-only fix) computed from the no-AA capture.
--ref-shift (default hw): the console's 4X SS front buffer sits a quarter pixel up-left of the no-AA frame
(common.SS_PHASE, docs/modules/tooling.md); the reference (and its repeats) is moved back onto the no-AA grid first. 'none' for
references that are already on the grid (the synthetic scene, selftest); 'auto' measures the offset per frame (ECC).
The residual offset after the move is reported (ref_phase.residual_px); > 0.1 px means the reference is suspect.

--dir DIR: an (old hwcap) static set, <tag>.png per capture of ONE paused frame (aa-r0 static/, aa-r1 static/ or static2/): ref = ss4, noaa = noaa, every
other tag is a candidate; <tag>_rN.png is a repeat of <tag> (noaa_r1 / noaa_r2 / noaa_r3 -> --noaa-rep, ss4_r1 -> --ref-rep, penny_r1 -> a candidate
repeat). A set without ss4 or noaa (the first aa-r1 r1static run: a reload does not reproduce a frame) is refused, never scored against another set's SS.

Per entry (docs/modules/tooling.md; lower is better everywhere):
  edge     = mean FLIP(ref, cand) over E / the same for no-AA      (1.0 = no gain, 0 = SS in the band)
  b_change = mean FLIP(noaa, cand) over B                           (0 = no-AA preserved outside the band)
  b_hf     = max(0, 1 - HF(cand) / HF(noaa)) over B                 (high-frequency energy lost outside the band)
  static   = edge + K_B * b_change + K_H * b_hf                     (no-AA = 1.0 by construction)
Diagnostics (never ranked): whole-image FLIP vs ref (the rules' original metric), FLIP vs ref over B (texture-aliasing
gain, unrewarded), edge-band luma MAE vs ref, whole-image SSIM, static flicker between the entry's own repeats.
Task 031 (SEAM stage 1, plan 5.6 item 7): --mask MASK.png (or a seam_mask.png in a --dir set, which is then no candidate): M = the
pixels SEAM's lines touch (common.seam_mask: magenta in the debug-mask capture, not in no-AA). Per entry also
  edge_mask   = mean FLIP(ref, cand) over E & M / the same for no-AA   (the first-capture gate: seam vs TFAA 1X)
  edge_unmask = the same over E & ~M
and 'mask' = {px, E_px, noise_margin = 2 |edge_mask(no-AA repeat) - 1|}; seam_eval.py capture applies the gate."""
import argparse, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C

K_B, K_H = 5.0, 1.0


def regions(ref, noaa, refs_rep=(), noaa_rep=(), hud='default', depth=None):
    shape = ref.shape
    inval = np.zeros(shape[:2], bool)
    if hud != 'none':
        boxes = None if hud == 'default' else __import__('json').load(open(hud))
        inval |= C.hud_mask(shape, boxes)
    if refs_rep: inval |= C.noise_mask([ref] + list(refs_rep))
    if noaa_rep: inval |= C.noise_mask([noaa] + list(noaa_rep))
    valid = ~inval
    E = C.edge_band(noaa, ref, depth=depth, valid=valid)
    B = valid & ~E
    return valid, E, B


def entry_metrics(ref, noaa, cand, E, B, valid, base=None, reps=(), M=None):
    """base = the no-AA terms (flip over E, HF over B), computed once"""
    f_ref, name = C.flip_map(ref, cand)
    f_na, _ = C.flip_map(noaa, cand)
    yr, yn, yc = C.luma(ref), C.luma(noaa), C.luma(cand)
    if base is None: base = {'e_noaa': None, 'hf_noaa': C.hf_energy(yn, B)}
    e_abs = C.mmean(f_ref, E)
    e_noaa = base['e_noaa'] if base['e_noaa'] is not None else e_abs
    hf = C.hf_energy(yc, B)
    out = {'metric': name,
           'edge': e_abs / e_noaa if e_noaa > 0 else float('nan'), 'edge_abs': e_abs,
           'b_change': C.mmean(f_na, B),
           'b_hf': max(0.0, 1.0 - hf / base['hf_noaa']) if base['hf_noaa'] > 0 else 0.0,
           'diag_flip_whole': C.mmean(f_ref, valid), 'diag_flip_B_vs_ref': C.mmean(f_ref, B),
           'diag_mae_E': C.mmean(np.abs(yc - yr), E), 'diag_ssim': ssim(yr, yc, valid),
           'changed_px_B': int((np.abs(cand - noaa).max(axis=2) > 1.5 / 255)[B].sum())}
    out['static'] = out['edge'] + K_B * out['b_change'] + K_H * out['b_hf']
    if M is not None:                                  # task 031: SEAM's own pixels (score() passes the no-AA terms in base)
        em, eu = E & M, E & ~M
        out['edge_mask'] = C.mmean(f_ref, em) / base['e_mask'] if base.get('e_mask') else float('nan')
        out['edge_unmask'] = C.mmean(f_ref, eu) / base['e_unmask'] if base.get('e_unmask') else float('nan')
    if reps:
        d = [np.sqrt(((C.luma(r) - yc)[valid] ** 2).mean()) for r in reps]
        out['static_flicker_rms'] = float(np.mean(d))
    return out


def ssim(a, b, m):
    from skimage.metrics import structural_similarity
    _, s = structural_similarity(a, b, data_range=1.0, full=True, gaussian_weights=True, sigma=1.5)
    return C.mmean(s, m)


def score(ref, noaa, cands, refs_rep=(), noaa_rep=(), hud='default', depth=None, with_canaries=False, ref_shift=None, mask_img=None,
          line_masks=None):
    """cands: {name: (img, [repeat imgs])}. ref_shift: None (ref already on the no-AA grid), (dx, dy) px or 'auto'
    (C.parse_shift). line_masks: {candidate: same-frame debug image}; reports
    missed_edges over edge_band(r=0), with 1 px line tolerance, independently of
    appearance quality. Returns the result dict (entries sorted by 'static')."""
    phase = None
    if ref_shift is not None:
        hm = ~C.hud_mask(ref.shape)
        raw = C.measure_shift(ref, noaa, hm)
        sh = raw if ref_shift == 'auto' else tuple(ref_shift)
        if sh is None: raise SystemExit('score: --ref-shift auto: ECC did not converge')
        ref = C.align_ref(ref, sh); refs_rep = [C.align_ref(r, sh) for r in refs_rep]
        res_ = C.measure_shift(ref, noaa, hm)
        phase = {'applied_px': [round(v, 4) for v in sh], 'measured_raw_px': raw and [round(v, 4) for v in raw],
                 'residual_px': res_ and [round(v, 4) for v in res_],
                 'suspect': bool(res_ is None or max(abs(v) for v in res_) > 0.1)}
    valid, E, B = regions(ref, noaa, refs_rep, noaa_rep, hud, depth)
    f0, name = C.flip_map(ref, noaa)
    base = {'e_noaa': C.mmean(f0, E), 'hf_noaa': C.hf_energy(C.luma(noaa), B)}
    M = None
    if mask_img is not None:
        M = C.seam_mask(mask_img, noaa) & valid
        base['e_mask'] = C.mmean(f0, E & M); base['e_unmask'] = C.mmean(f0, E & ~M)
    ents = dict(cands)
    if with_canaries:
        for k, v in C.canaries(noaa, ref, E).items(): ents.setdefault(k, (v, []))
    res = {k: entry_metrics(ref, noaa, im, E, B, valid, base, reps, M) for k, (im, reps) in ents.items()}
    # Per-config debug captures: a shared ref_full mask would hide dropped lines.
    masks = dict(line_masks or {})
    if mask_img is not None: masks.setdefault('seam', mask_img)
    if masks:
        core = C.edge_band(noaa, ref, depth=depth, r=0, valid=valid)
        for k, im in masks.items():
            if k in res:
                res[k]['missed_edges'] = C.missed_edges(core, C.seam_mask(im, noaa) & valid)[0]
    floor = {}
    if noaa_rep:                                       # the no-AA repeat scored as if it were an entry
        m = entry_metrics(ref, noaa, noaa_rep[0], E, B, valid, base, M=M)
        if M is not None: floor['noaa_repeat_edge_mask'] = m['edge_mask']
        floor['noaa_repeat'] = {k: m[k] for k in ('edge', 'b_change', 'b_hf', 'static')}
        floor['noaa_rms'] = float(np.sqrt(((C.luma(noaa_rep[0]) - C.luma(noaa))[valid] ** 2).mean()))
    if refs_rep:
        fr, _ = C.flip_map(ref, refs_rep[0])
        floor['ref_repeat_edge_abs'] = C.mmean(fr, E)
        floor['ref_repeat_edge'] = floor['ref_repeat_edge_abs'] / base['e_noaa'] if base['e_noaa'] else None
    floor['static_margin'] = max(0.02, 2 * abs(floor.get('noaa_repeat', {}).get('static', 1.0) - 1.0))
    order = sorted(res, key=lambda k: res[k]['static'])
    mk = None
    if M is not None:
        nr = floor.get('noaa_repeat_edge_mask')
        mk = {'px': int(M.sum()), 'E_px': int((E & M).sum()), 'E_frac_in_mask': float((E & M).sum() / max(M.sum(), 1)),
              'noise_margin': 2 * abs(nr - 1.0) if nr is not None and nr == nr else 0.0}
    return {'metric': name, 'K_B': K_B, 'K_H': K_H, 'ref_phase': phase, 'pixels': {'valid': int(valid.sum()), 'E': int(E.sum()), 'B': int(B.sum()),
            'E_frac': float(E.sum() / max(valid.sum(), 1))}, 'noise_floor': floor, 'order': order, 'entries': res, 'mask': mk,
            'canary_check': canary_check(res) if with_canaries else None}, (valid, E, B)


def canary_check(res):
    """the metric is valid only if: ideal ranks first, both blurs rank below TFAA 1X (when present) and below no-AA"""
    s = {k: v['static'] for k, v in res.items()}
    ok = {'ideal_first': min(s, key=s.get) == 'canary_ideal',
          'blurs_worse_than_noaa': s['canary_blur3'] > s['canary_noaa'] and s['canary_gauss1'] > s['canary_noaa']}
    t = next((k for k in s if k.startswith('tfaa')), None)
    if t: ok['blurs_worse_than_' + t] = s['canary_blur3'] > s[t] and s['canary_gauss1'] > s[t]; ok[t + '_beats_noaa'] = s[t] < s['canary_noaa']
    ok['valid'] = all(ok.values())
    return ok


def crops(path, ref, noaa, cands, E, n=4, win=(48, 30), zoom=4):
    """side-by-side crops for the owner: ref | no-AA | each entry, at the windows where the entries differ most from
    no-AA inside E (nearest x zoom)."""
    os.makedirs(path, exist_ok=True)
    import cv2
    d = sum(np.abs(c - noaa).max(axis=2) for c in cands.values()) * E
    k = np.ones((win[1], win[0]), np.float32)
    s = cv2.filter2D(d.astype(np.float32), -1, k, anchor=(0, 0), borderType=cv2.BORDER_CONSTANT)
    files = []
    for i in range(n):
        y, x = np.unravel_index(np.argmax(s), s.shape)
        y = min(y, ref.shape[0] - win[1]); x = min(x, ref.shape[1] - win[0])
        tiles = [im[y:y + win[1], x:x + win[0]] for im in [ref, noaa] + list(cands.values())]
        strip = np.concatenate([np.pad(t, ((0, 0), (0, 1), (0, 0)), constant_values=1.0) for t in tiles], axis=1)
        strip = np.repeat(np.repeat(strip, zoom, 0), zoom, 1)
        f = os.path.join(path, 'crop%d_x%d_y%d.png' % (i, x, y)); C.save(f, strip); files.append(f)
        s[max(0, y - win[1]):y + win[1], max(0, x - win[0]):x + win[0]] = -1
    return {'files': files, 'columns': ['ref', 'noaa'] + list(cands)}


def load_set(d, ref='ss4', noaa='noaa'):
    """an (old hwcap) static directory -> (ref, [ref repeats], noaa, [noaa repeats], {cand: (img, [repeat imgs])}, names of the files used)"""
    import glob, re
    tags = {}
    for f in sorted(glob.glob(os.path.join(d, '*.png'))):
        m = re.match(r'(.+?)(?:_r(\d+))?\.png$', os.path.basename(f))
        tags.setdefault(m.group(1), {})[int(m.group(2) or 0)] = f
    for need in (ref, noaa):
        if need not in tags or 0 not in tags[need]:
            raise SystemExit('score --dir %s: no %s.png: a set needs its own same-frame %s (and %s) capture; not scored against another set\'s' % (d, need, ref, noaa))
    reps = lambda t: [C.load(tags[t][r]) for r in sorted(tags[t]) if r]
    cands = {t: (C.load(v[0]), reps(t)) for t, v in tags.items() if t not in (ref, noaa) and not t.endswith('_mask') and 0 in v}
    return C.load(tags[ref][0]), reps(ref), C.load(tags[noaa][0]), reps(noaa), cands, sorted(os.path.basename(f) for v in tags.values() for f in v.values())


def _imgs(spec):
    parts = spec.split('+'); return C.load(parts[0]), [C.load(p) for p in parts[1:]]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--dir', help='an (old hwcap) static set directory (ss4.png, noaa.png, <design>.png, *_rN.png repeats)')
    ap.add_argument('--ref'); ap.add_argument('--ref-rep', action='append', default=[])
    ap.add_argument('--noaa'); ap.add_argument('--noaa-rep', action='append', default=[])
    ap.add_argument('--cand', action='append', default=[], help='NAME=PATH[+REPEAT...]')
    ap.add_argument('--canaries', action='store_true'); ap.add_argument('--scene', default='')
    ap.add_argument('--hud', default='default'); ap.add_argument('--depth')
    ap.add_argument('--ref-shift', default='hw', help="hw (the console's 4X SS phase, default) | none | auto | DX,DY")
    ap.add_argument('--out'); ap.add_argument('--crops')
    ap.add_argument('--mask', help='task 031: the SEAM debug-mask capture (seam_dbg 1) of the same frame; in --dir sets seam_mask.png is used by default')
    ap.add_argument('--line-mask', action='append', default=[], help='NAME=PATH: same-frame debug mask for this candidate; --dir also finds NAME_mask.png')
    a = ap.parse_args(argv)
    if a.dir:
        ref, ref_reps, noaa, noaa_reps, cands, used = load_set(a.dir)
    else:
        if not (a.ref and a.noaa): ap.error('--ref and --noaa (or --dir)')
        ref, noaa, used = C.load(a.ref), C.load(a.noaa), None
        ref_reps, noaa_reps = [C.load(p) for p in a.ref_rep], [C.load(p) for p in a.noaa_rep]
        cands = {}
    for c in a.cand:
        k, _, p = c.partition('='); cands[k] = _imgs(p)
    mp = a.mask or (os.path.join(a.dir, 'seam_mask.png') if a.dir and os.path.exists(os.path.join(a.dir, 'seam_mask.png')) else None)
    masks = {k: C.load(os.path.join(a.dir, k + '_mask.png')) for k in cands
             if a.dir and os.path.exists(os.path.join(a.dir, k + '_mask.png'))}
    for spec in a.line_mask:
        k, p = spec.split('=', 1); masks[k] = C.load(p)
    r, (valid, E, B) = score(ref, noaa, cands, ref_reps, noaa_reps, a.hud,
                             np.load(a.depth) if a.depth else None, a.canaries, C.parse_shift(a.ref_shift), C.load(mp) if mp else None,
                             line_masks=masks)
    r['scene'] = a.scene; r['set'] = os.path.normpath(a.dir) if a.dir else None; r['files'] = used
    if a.crops: r['crops'] = crops(a.crops, C.align_ref(ref, r['ref_phase'] and r['ref_phase']['applied_px']), noaa,
                                   {k: v[0] for k, v in cands.items()}, E)
    print('%-16s %7s %8s %7s %7s | %8s %8s %8s' % ('entry', 'static', 'edge', 'b_chg', 'b_hf', 'flipAll', 'flipBref', 'maeE'))
    for k in r['order']:
        e = r['entries'][k]
        print('%-16s %7.4f %8.4f %7.4f %7.4f | %8.4f %8.4f %8.4f' % (k, e['static'], e['edge'], e['b_change'], e['b_hf'],
              e['diag_flip_whole'], e['diag_flip_B_vs_ref'], e['diag_mae_E']))
    print('metric %s, E %.2f%% of valid px, noise floor %s, ref phase %s' % (r['metric'], 100 * r['pixels']['E_frac'], r['noise_floor'], r['ref_phase']))
    if r['mask']:
        print('SEAM mask: %d px (%d in E); edge_mask / edge_unmask: %s' % (r['mask']['px'], r['mask']['E_px'],
              {k: (round(v['edge_mask'], 4), round(v['edge_unmask'], 4)) for k, v in r['entries'].items() if 'edge_mask' in v}))
    if r['canary_check']: print('canary check:', r['canary_check'])
    if masks: print('missed edges:', {k: v.get('missed_edges') for k, v in r['entries'].items() if k in masks})
    if a.out: C.dump(r, a.out)
    return r


if __name__ == '__main__':
    main()
