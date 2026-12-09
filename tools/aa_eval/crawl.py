#!/usr/bin/env python3
"""crawl.py - the motion metric of the AA competition: a STOP-MOTION step pan (docs/modules/tooling.md section 2).

  python3 tools/aa_eval/crawl.py DIR [--ref ss4] [--noaa noaa] [--modes tfaa1x,candA] [--canaries] [--steps steps.json]
      [--hud default|none|boxes.json] [--ref-shift hw|none|auto|DX,DY] [--out result.json] [--gif GIFDIR] [--scene NAME]

DIR holds one paused frame per step k, captured in every mode on that SAME frame: stepNN_<mode>.png, plus optional
repeats stepNN_<mode>_rM.png (noise). steps.json (optional; DIR/steps.json is used when --steps is not given):
[{"step": k, "yaw": rad, "pitch": rad}, ...] from the old hw.py `player` (archived in #634 S9; peek the player yaw / pitch with xbx): the predicted camera step (start value and check).
--ref-shift: as score.py (default hw: the 4X SS reference is moved a quarter pixel onto the no-AA grid first).

Per consecutive pair (k, k+1): H = the camera warp that maps the 4X SS reference of step k+1 onto step k, fitted only on
the content that follows the camera (common.camera_warp: per-tile ECC consensus near the yaw / pitch prediction, then a
homography over the agreeing tiles; the first-person weapon sways with look input and must not drive it). A pair with
no consensus is REJECTED and listed in 'pairs' with the reason, never scored. Every image of step k+1 is warped by H
(cubic). Valid = not HUD, not noisy in the repeats, and the reference
itself consistent after the warp (|warped ref(k+1) - ref(k)| < 0.04 luma, dilated: moving objects, parallax, disocclusion
are excluded), inside the warp's border margin.
  crawl  (region E_k) = RMS of warped err(k+1) - err(k), err = luma(mode) - luma(ref): how much the error pattern
         changes as the scene moves (a perfect AA has err = 0 everywhere; an aliased stair re-forms each step)
  flick  (region B_k) = RMS of warped dev(k+1) - dev(k), dev = luma(mode) - luma(noaa): change a design adds outside the
         edge band that is not stable under motion (texture shimmer, frame-alternating filters); 0 for no-AA
  pop    (diagnostic) = std over k of the mean signed err in E_k (thin features appearing / vanishing)
  noise  = from repeats: mean (Ya - Yb)^2 of the mode and of ref in E (their sum = the noise part of crawl^2)
Scores (lower is better; no-AA = 1.0): crawl_rel = crawl_excess / crawl_excess(noaa), flick_rel = flick / crawl_excess(noaa),
  motion = crawl_rel + K_F * flick_rel. Canaries as in score.py (no-AA, 3x3 blur, Gaussian, the ideal edge fix). The
  motion gates are: ideal first, TFAA 1X below no-AA, >= MIN_PAIRS pairs, an edge band >= MIN_E_FRAC of the frame per pair;
  the blur canaries are reported here and gated on the combined S in rank.py (r0.2).
Task 031 (SEAM stage 1, plan 5.6 item 7): --mask-mode seam_mask: stepNN_seam_mask.png (SEAM's debug-mask capture of the step) is no mode;
M_k = its magenta pixels (common.seam_mask); per mode also crawl_mask / crawl_rel_mask = the crawl over E_k & M_k (normalised by no-AA's)."""
import argparse, glob, json, os, re, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C

K_F = 2.0
REF_TOL = 0.04


def load_dir(d):
    """-> {step: {mode: [img, repeats...]}}"""
    out = {}
    for f in sorted(glob.glob(os.path.join(d, 'step*_*.png'))):
        m = re.match(r'step(\d+)_(.+?)(?:_r(\d+))?\.png$', os.path.basename(f))
        if not m: continue
        k, mode, rep = int(m.group(1)), m.group(2), m.group(3)
        lst = out.setdefault(k, {}).setdefault(mode, [])
        (lst.append if rep else (lambda x: lst.insert(0, x)))(C.load(f))
    return out


def pair_masks(ref0, ref1w, H, static_valid):
    h, w = ref0.shape[:2]
    consistent = np.abs(C.luma(ref1w) - C.luma(ref0)) < REF_TOL
    bad = C.dilate(~consistent, 2)
    shift = np.abs(H[:2, 2]).max() + 3
    m = int(np.ceil(shift))
    border = np.zeros((h, w), bool); border[m:h - m, m:w - m] = True
    return static_valid & ~bad & border


MIN_PAIRS = 3
MIN_E_FRAC = 0.002     # mean edge band per scored pair >= 0.2% of the frame (b30 0.7%; aa-r0 sniper 0.07%: uninformative)


def evaluate(steps, ref='ss4', noaa='noaa', modes=None, canaries=False, hud='default', yawpitch=None, ref_shift=None, mask_mode=None,
             line_masks=None):
    ks = sorted(steps)
    if len(ks) < 2: raise SystemExit('crawl: need >= 2 steps')
    for k in ks:
        for need in (ref, noaa):
            if need not in steps[k]: raise SystemExit('step %d: no %s capture' % (k, need))
    if line_masks is None:
        tags = {m for k in ks for m in steps[k]}
        line_masks = {m: m + '_mask' for m in tags if m + '_mask' in tags}
    line_masks = dict(line_masks)
    if mask_mode: line_masks.setdefault('seam', mask_mode)
    mask_tags = set(line_masks.values())
    modes = [m for m in (modes or sorted({m for k in ks for m in steps[k]} - {ref, noaa})) if m not in mask_tags]
    shape = steps[ks[0]][ref][0].shape
    hudm = np.zeros(shape[:2], bool) if hud == 'none' else C.hud_mask(shape, None if hud == 'default' else json.load(open(hud)))
    frames = {}                                        # k -> {mode: img}
    phase = []; missed = {m: [] for m in line_masks}
    for k in ks:
        if ref_shift is not None:                      # the 4X SS phase (score.py --ref-shift)
            sh = C.measure_shift(steps[k][ref][0], steps[k][noaa][0], ~hudm) if ref_shift == 'auto' else tuple(ref_shift)
            if sh is None: raise SystemExit('crawl: step %d: --ref-shift auto: ECC did not converge' % k)
            steps[k] = dict(steps[k]); steps[k][ref] = [C.align_ref(im, sh) for im in steps[k][ref]]; phase.append(sh)
        fr = {m: v[0] for m, v in steps[k].items()}
        valid = ~hudm
        for m, v in steps[k].items():
            if len(v) > 1 and m not in mask_tags: valid &= ~C.noise_mask(v)
        E = C.edge_band(fr[noaa], fr[ref], valid=valid)
        # A candidate's own flicker must not erase its missing edges from the
        # denominator. Coverage uses the reference/no-AA repeat exclusions only.
        coverage_valid = ~hudm
        for tag in (ref, noaa):
            if len(steps[k][tag]) > 1: coverage_valid &= ~C.noise_mask(steps[k][tag])
        core = C.edge_band(fr[noaa], fr[ref], r=0, valid=coverage_valid)
        for m, tag in line_masks.items():
            if tag not in fr: continue
            sample, _ = C.missed_edges(core, C.seam_mask(fr[tag], fr[noaa]) & coverage_valid)
            sample['step'] = k
            for cluster in sample['clusters']: cluster['step'] = k
            missed[m].append(sample)
        for tag in mask_tags - {mask_mode}: fr.pop(tag, None)
        if line_masks: fr['_edge_core'] = core; fr['_edge_valid'] = coverage_valid
        if canaries:
            for cn, im in C.canaries(fr[noaa], fr[ref], E).items(): fr[cn] = im
        if mask_mode: fr['_mask'] = C.seam_mask(fr.pop(mask_mode), fr[noaa]) if mask_mode in fr else np.zeros(shape[:2], bool)
        frames[k] = (fr, valid, E)
    allm = [noaa] + modes + ([c for c in ('canary_blur3', 'canary_gauss1', 'canary_ideal')] if canaries else [])
    acc = {m: {'c': [], 'f': [], 'bias': [], 'cm': []} for m in allm}
    noise = {m: [] for m in allm}
    pairs = []
    for k0, k1 in zip(ks, ks[1:]):
        (f0, v0, E0), (f1, v1, _) = frames[k0], frames[k1]
        init = None
        if yawpitch and k0 in yawpitch and k1 in yawpitch:
            init = np.linalg.inv(C.yaw_pitch_homography(yawpitch[k1][0] - yawpitch[k0][0], yawpitch[k1][1] - yawpitch[k0][1], shape[1], shape[0]))
        H, winfo = C.camera_warp(f1[ref], f0[ref], valid=v0 & v1, pred=init)
        if H is None: pairs.append({'k': [k0, k1], 'skipped': winfo['reject'], 'warp': winfo}); continue
        r1w = C.warp(f1[ref], H)
        valid = pair_masks(f0[ref], r1w, H, v0 & (C.warp(v1.astype(np.float32), H) > 0.99))
        Ek, Bk = E0 & valid, valid & ~E0
        y0r, y1r = C.luma(f0[ref]), C.luma(r1w)
        y0n, y1n = C.luma(f0[noaa]), C.luma(C.warp(f1[noaa], H))
        for m in allm:
            if m not in f0 or m not in f1: continue
            y0, y1 = C.luma(f0[m]), C.luma(C.warp(f1[m], H))
            de = (y1 - y1r) - (y0 - y0r); dd = (y1 - y1n) - (y0 - y0n)
            acc[m]['c'].append((de[Ek] ** 2).sum()); acc[m]['f'].append((dd[Bk] ** 2).sum())
            acc[m]['bias'].append(float((y0 - y0r)[Ek].mean()) if Ek.any() else 0.0)
            if mask_mode: acc[m]['cm'].append((de[Ek & f0['_mask']] ** 2).sum())
        acc.setdefault('_n', {'E': [], 'B': [], 'M': []}); acc['_n']['E'].append(int(Ek.sum())); acc['_n']['B'].append(int(Bk.sum()))
        if mask_mode: acc['_n']['M'].append(int((Ek & f0['_mask']).sum()))
        sh = (H @ np.array([shape[1] / 2, shape[0] / 2, 1.0])); sh = sh[:2] / sh[2] - np.array([shape[1] / 2, shape[0] / 2])
        pairs.append({'k': [k0, k1], 'shift_px': [round(float(sh[0]), 3), round(float(sh[1]), 3)], 'E_px': int(Ek.sum()), 'B_px': int(Bk.sum()),
                      'warp': winfo})
    for k in ks:                                       # noise from repeats, in the edge band
        fr, valid, E = frames[k]
        for m in allm:
            v = steps[k].get(m)
            if v and len(v) > 1: noise[m].append(float(((C.luma(v[1]) - C.luma(v[0]))[E] ** 2).mean()))
    used = [p for p in pairs if 'skipped' not in p]
    if not used: raise SystemExit('crawl: every pair rejected: %s' % [(p['k'], p['skipped']) for p in pairs])
    nE, nB = sum(acc['_n']['E']), sum(acc['_n']['B'])
    var_ref = float(np.mean(noise[ref])) if noise.get(ref) else 0.0
    res = {}
    for m in allm:
        if not acc[m]['c']: continue
        c2 = sum(acc[m]['c']) / max(nE, 1); f2 = sum(acc[m]['f']) / max(nB, 1)
        nz = (float(np.mean(noise[m])) if noise[m] else 0.0) + var_ref
        res[m] = {'crawl': float(np.sqrt(c2)), 'crawl_excess': float(np.sqrt(max(0.0, c2 - nz))), 'noise_rms': float(np.sqrt(nz)),
                  'flick': float(np.sqrt(f2)), 'pop': float(np.std(acc[m]['bias']))}
        if mask_mode: res[m]['crawl_mask'] = float(np.sqrt(sum(acc[m]['cm']) / max(sum(acc['_n']['M']), 1)))
    base = res[noaa]['crawl_excess'] or res[noaa]['crawl']
    for m, r in res.items():
        r['crawl_rel'] = (r['crawl_excess'] if res[noaa]['crawl_excess'] else r['crawl']) / base
        r['flick_rel'] = r['flick'] / base
        r['motion'] = r['crawl_rel'] + K_F * r['flick_rel']
        if mask_mode: r['crawl_rel_mask'] = r['crawl_mask'] / res[noaa]['crawl_mask'] if res[noaa]['crawl_mask'] else float('nan')
        if m in missed and len(missed[m]) == len(ks):
            r['missed_edges'] = C.missed_summary(missed[m])
            r['missed_edges']['steps'] = missed[m]
    order = sorted(res, key=lambda k: res[k]['motion'])
    out = {'K_F': K_F, 'steps': ks, 'pairs': pairs, 'pairs_used': len(used), 'pairs_rejected': len(pairs) - len(used),
           'ref_phase_px': [list(p) for p in phase] if phase else None, 'E_px': nE, 'B_px': nB, 'order': order, 'entries': res,
           'mask_px': sum(acc['_n']['M']) if mask_mode else None}
    out['E_frac_per_pair'] = nE / float(max(len(used), 1) * shape[0] * shape[1])
    if canaries:
        # gates (docs/modules/tooling.md, r0.2): the ideal edge fix first, TFAA 1X ahead of no-AA, enough pairs, enough edge band.
        # The blur canaries are REPORTED here and gated on the combined S by rank.py: with an exact camera warp a spatially
        # stable blur really does crawl less (its deviation from no-AA moves with the scene and cancels in flick); its
        # cost is the detail it removes, which static b_hf measures.
        s = {k: v['motion'] for k, v in res.items()}
        chk = {'ideal_first': order[0] == 'canary_ideal'}
        t = next((k for k in s if k.startswith('tfaa')), None)
        if t: chk[t + '_beats_noaa'] = s[t] < s[noaa]
        chk['enough_pairs'] = len(used) >= min(MIN_PAIRS, len(pairs))
        chk['enough_edge'] = out['E_frac_per_pair'] >= MIN_E_FRAC
        chk['valid'] = all(chk.values())
        chk['reported'] = {'blurs_worse_than_noaa': s['canary_blur3'] > s[noaa] and s['canary_gauss1'] > s[noaa]}
        if t: chk['reported']['blurs_worse_than_' + t] = s['canary_blur3'] > s[t] and s['canary_gauss1'] > s[t]
        out['canary_check'] = chk
    return out, frames


def gif(path, frames, modes, win=(64, 40), zoom=4, ms=400):
    """the owner's 'pan clip' from the stop-motion steps: one animated GIF, the modes side by side, at the window with
    the most no-AA crawl in E (frames are NOT motion-compensated: what the eye sees during the pan)"""
    from PIL import Image
    import cv2
    os.makedirs(path, exist_ok=True)
    ks = sorted(frames); f0, _, E = frames[ks[0]]
    k = np.ones((win[1], win[0]), np.float32)
    s = cv2.filter2D(E.astype(np.float32), -1, k, anchor=(0, 0), borderType=cv2.BORDER_CONSTANT)
    y, x = np.unravel_index(np.argmax(s), s.shape); y = min(y, E.shape[0] - win[1]); x = min(x, E.shape[1] - win[0])
    imgs = []
    for kk in ks:
        fr = frames[kk][0]
        tiles = [np.pad(fr[m][y:y + win[1], x:x + win[0]], ((0, 0), (0, 1), (0, 0)), constant_values=1.0) for m in modes if m in fr]
        t = np.repeat(np.repeat(np.concatenate(tiles, 1), zoom, 0), zoom, 1)
        imgs.append(Image.fromarray(np.clip(t * 255 + 0.5, 0, 255).astype(np.uint8)))
    f = os.path.join(path, 'pan_x%d_y%d.gif' % (x, y))
    imgs[0].save(f, save_all=True, append_images=imgs[1:], duration=ms, loop=0)
    return {'file': f, 'columns': [m for m in modes if m in frames[ks[0]][0]]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('dir'); ap.add_argument('--ref', default='ss4'); ap.add_argument('--noaa', default='noaa')
    ap.add_argument('--modes'); ap.add_argument('--canaries', action='store_true'); ap.add_argument('--steps')
    ap.add_argument('--ref-shift', default='hw', help="hw (the console's 4X SS phase, default) | none | auto | DX,DY")
    ap.add_argument('--hud', default='default'); ap.add_argument('--out'); ap.add_argument('--gif'); ap.add_argument('--scene', default='')
    ap.add_argument('--mask-mode', help='task 031: the SEAM debug-mask capture tag of every step (seam_mask): masked crawl, never a mode')
    a = ap.parse_args(argv)
    yp = None
    sf = a.steps or (os.path.join(a.dir, 'steps.json') if os.path.exists(os.path.join(a.dir, 'steps.json')) else None)
    if sf: yp = {int(e['step']): (e['yaw'], e['pitch']) for e in json.load(open(sf))}
    r, frames = evaluate(load_dir(a.dir), a.ref, a.noaa, a.modes.split(',') if a.modes else None, a.canaries, a.hud, yp,
                         C.parse_shift(a.ref_shift), a.mask_mode)
    r['steps_file'] = sf
    r['scene'] = a.scene
    if a.gif: r['gif'] = gif(a.gif, frames, [a.ref, a.noaa] + [m for m in r['order'] if m not in (a.noaa,) and not m.startswith('canary')])
    print('%-16s %7s %9s %9s %8s %8s %8s' % ('entry', 'motion', 'crawl_rel', 'flick_rel', 'crawl', 'noise', 'pop'))
    for k in r['order']:
        e = r['entries'][k]
        print('%-16s %7.4f %9.4f %9.4f %8.4f %8.4f %8.4f' % (k, e['motion'], e['crawl_rel'], e['flick_rel'], e['crawl'], e['noise_rms'], e['pop']))
    print('pairs (%d used, %d rejected):' % (r['pairs_used'], r['pairs_rejected']),
          [(p['k'], p.get('shift_px'), p.get('skipped')) for p in r['pairs']])
    if r.get('canary_check'): print('canary check:', r['canary_check'])
    if a.out: C.dump(r, a.out)
    return r


if __name__ == '__main__':
    main()
