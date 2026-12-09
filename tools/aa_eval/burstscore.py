#!/usr/bin/env python3
"""burstscore.py - live-burst motion metrics (docs/modules/tooling.md section 2.5): crawl_live, flick_live, ghost. Reference-free.

  python3 tools/aa_eval/burstscore.py ROOT [--noaa off] [--out result.json]

ROOT holds one folder per burst, SCENARIO_VARIANT_REP (pan_slow_keel_1 ...), each a burst folder of the old `hw.py burst fetch` (archived in #634 S9) (burst.json +
hNN.raw, B8G8R8A8; the hook source is post-AA, pre-HUD, so no HUD mask). The no-AA run of the same scenario is variant `off`.
Per pair (i, i+1): translation ECC (common.estimate_warp, identity start; small pans, 1-2 px) warps frame i+1 onto frame i;
R = warp(Y_{i+1}) - Y_i, high-passed (minus a sigma 3 blur: lighting / exposure drift is not crawl).
  moving content = |R| > T_MOVE (0.15 luma), dilated 2: excluded from crawl / flick (this is the 'reference-consistent' test of
                   section 2.3 without a reference; a fixed threshold, because the no-AA run of another take differs in AI timing)
  E = geometric edges of frame i (gradient > 0.05 and structure-tensor coherence > 0.55, dilated 1), B = not within 4 px of E
  crawl_live = RMS(R_hp over E & valid), flick_live = RMS(R_hp over B & valid), both pooled over the pairs (RMS)
  ghost (r0.5, task 034) has two forms, both on ONE mover band per scenario (see ghost_paired / ghost_res below and docs/modules/tooling.md):
   - PAIRED (run_metrics(..., ref=no-AA frames of the same burst): the replay harness): the design's departure from the no-AA frame, D = Y_design - Y_noaa,
     behind the movers (ring 1..8 px around the no-AA movers, away from geometric edges) over the same departure elsewhere (away from edges and from
     movers), both plus a 2-level noise floor. A trail is a departure that only exists behind movers: reads >> 1; any spatial / crawl-removing /
     blurring design reads <= 1; a design that changes nothing reads 1.0 (no-AA = 1.0 by construction). Gate: ghost > 1.2 is DQ.
   - ghost_res (console takes, no paired frames): mean high-passed (sigma 12) frame residual in the ring around the movers of the design's own frames
     (blurred mover detector, so crawl pops are not movers). No confound with crawl, but a frame-difference statistic is blind to smooth trails
     (a temporal low-pass lowers the residual everywhere): diagnostic, not a trail gate. ghost_own = the pre-r0.5 statistic (own |R| > 0.15 mask).
  The first-person weapon is masked from crawl, flick and ghost by default (--weapon keep to score it); crawl_weapon / weapon_energy_share report it.
Relative to the no-AA run of the same scenario (no-AA = 1.0): crawl_rel, flick_rel, ghost_rel.
  burst_motion = (crawl_rel + K_F * flick_rel) / (1 + K_F), K_F = 2 (no-AA = 1.0; the section 2.5 sum, normalised).
Limits: different takes differ in AI and timing (run-to-run spread is NOT measured without repeats); the ECC shift of a walk
(parallax) is a fit to the dominant depth only."""
import argparse, glob, json, os, sys
import numpy as np, cv2
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C

K_F = 2.0
T_MOVE = 0.15
MARGIN = 10
SIG_MOVER, T_MOVER = 2.5, 0.035       # ghost's mover detector: the residual BLURRED first (a crawl pop is a sub-pixel step: ~0.03 x its contrast after the blur)
RING_BANDS = ((1, 8), (8, 24), (24, 48))   # paired ghost: radial bands (px from the mover) so a DETACHED trail (double image, long lag) is caught too
CTRL_FAR = 56                         # far control: farther than the last band + 8 px
RING_OUT = 8                          # trail band: up to this many px around the mover's edge pixels
SIG_GHOST_HP = 12.0                   # ghost_res's high-pass (lighting drift only: a trail is a smooth band that sigma 3 would remove)
E0_GHOST = (2.0 / 255) ** 2           # paired ghost: noise floor added to both energies (a design that changes nothing reads 1.0)


def load_burst(d):
    j = json.load(open(os.path.join(d, 'burst.json')))
    w, h, pitch = j['w'], j['h'], j['pitch']
    fr = []
    for f in j['frames']:
        b = np.fromfile(os.path.join(d, f['hook']), np.uint8).reshape(h, pitch // 4, 4)[:, :w, :3][..., ::-1].astype(np.float32) / 255.0
        fr.append(b)
    return fr, j


def band(y):
    gx, gy = C._sobel(y)
    return C.dilate((np.hypot(gx, gy) > 0.05) & (C.coherence(y) > 0.55), 1)


# The first-person weapon (Halo's stencil bit 0: no AA pass may touch it): the union of its positions (it bobs 5-10 px) over the five G0 takes of
#  (assault rifle, the scripted scenes), 1280x720 coordinates, grown 4 px. Screen-locked, so the world registration of
# a pan misregisters it: its crawl is a metric artefact (49 % of the real slow pan's crawl energy), not an AA property. Task 034: masked by default.
WEAPON_720 = [(709, 504), (714, 431), (729, 398), (759, 388), (844, 386), (896, 388), (896, 504)]
WEAPON_GROW = 4


def weapon_mask(j, h, w):
    """bool h x w mask of the weapon in the crop of burst.json j. UNITS (assumption, task 034 r1): the crop origin x, y of burst.json is in RENDER pixels
    (the rw x rh target logged beside it; at 720P identical to 1280x720), so the 1280x720 polygon is scaled by rw / 1280 and THEN shifted by the origin.
    Only 720P takes (G0) exist and are verified; 540 / 1080 is unverified until a take at that size is checked by eye."""
    f = j['frames'][0]; x0, y0 = f.get('x', 0), f.get('y', 0); s = f.get('rw', 1280) / 1280.0
    m = np.zeros((h, w), np.uint8)
    cv2.fillPoly(m, [np.array([(px * s - x0, py * s - y0) for px, py in WEAPON_720], np.int32)], 1)
    return cv2.dilate(m, np.ones((2 * WEAPON_GROW + 1,) * 2, np.uint8)) > 0


def mover_core(yb_warped, ya):
    """the edge pixels of the true movers of a registered pair: the sharp residual > T_MOVE, kept only where the BLURRED residual also shows a
    mover (crawl pops are sharp but fall under the blurred threshold), dilated 2. Independent of the AA design when taken from the no-AA frames."""
    r = yb_warped - ya
    return C.dilate((np.abs(r) > T_MOVE) & C.dilate(np.abs(cv2.GaussianBlur(r, (0, 0), SIG_MOVER)) > T_MOVER, 2), 2)


WEAPON_SMEAR = 1.10                   # crawl_weapon_rel above this = a design that damages the (masked) weapon: warn
FIRE_PREFIXES = ('fire', 'ff', 'mover')  # console takes with movers and a still camera: the only ones where a trail can show
GHOST_RES_MAX = 1.2


def console_ghost_gate(by_scenario):
    """Console takes have no paired no-AA frames, so no real trail gate exists (ghost_res is blind to smooth trails). What they CAN gate: (1) a design
    with no firefight / mover take is 'NOT GATED: no firefight take' (a temporal design cannot pass ghosting on pan / walk / strafe takes alone);
    (2) ghost_res > GHOST_RES_MAX on a mover take is 'FAIL' (a necessary check: a sharp trail or double image shows); (3) otherwise
    'DIAG-ONLY-OK': the owner's eye on the firefight burst decides (a smooth trail passes this statistic)."""
    fire = {sc: e for sc, e in by_scenario.items() if sc.startswith(FIRE_PREFIXES)}
    if not fire: return 'NOT GATED: no firefight / mover take (ghost_res on pan / walk / strafe cannot see a trail)'
    if any(e.get('ghost_rel') is not None and e['ghost_rel'] > GHOST_RES_MAX for e in fire.values()): return 'FAIL: ghost_res > %.1f on a mover take' % GHOST_RES_MAX
    if any(e.get('ghost_rel') is None or not e.get('n_ring') for e in fire.values()): return 'NOT GATED: firefight take has no movers in view'
    return 'DIAG-ONLY-OK'


def ghost_ratio(zE, nz, cE, nc, cF, nf):
    """paired ghost: the worst radial band's departure energy over the cleaner of the two controls (beyond 16 px / beyond CTRL_FAR px: a detached trail
    pollutes the near control, never the far one, so it cannot LOWER the ratio). >= 1 for a trail, 1.0 for no-AA by construction."""
    if not nc or not any(nz): return None
    den = cE / nc
    if nf > 2000: den = min(den, cF / nf)
    return max((z / n + E0_GHOST) / (den + E0_GHOST) for z, n in zip(zE, nz) if n)


def run_metrics(frames, min_shift=0.0, ref=None, weapon=None, weapon_report=None):
    """ref: the frames of the SAME burst without AA (replay harness: every design on the same no-AA frames). The ghost band is then built from the
    reference's movers: ONE band for every design. Without it (console takes of different variants are different takes) it is built from the
    design's own frames (`paired` False: a strong trail then widens its own mask and under-reads; the gate wants the paired run).
    weapon_report: the mask to REPORT crawl_weapon / weapon_energy_share with when weapon is None (--weapon keep).
    weapon: bool mask of the screen-locked first-person weapon (crop coordinates): dropped from crawl, flick and ghost (see weapon_mask)."""
    ys = [C.luma(f).astype(np.float32) for f in frames]
    yr = [C.luma(f).astype(np.float32) for f in ref] if ref is not None else None
    h, w = ys[0].shape
    inner = np.zeros((h, w), bool); inner[MARGIN:-MARGIN, MARGIN:-MARGIN] = True
    se = sc = sb = sg = so = sw = cE = cF = 0.0; zE = [0.0] * len(RING_BANDS); nz = [0] * len(RING_BANDS); ne = nb = ng = no = nw = nc = nf = 0; shifts = []; rej = 0; npair = 0
    for i in range(len(ys) - 1):
        a, b = frames[i], frames[i + 1]
        H = C.estimate_warp(b, a, mode='translation')
        if H is None: rej += 1; continue
        sh = C.shift_at(H, w / 2, h / 2)
        if float(np.hypot(*sh)) < min_shift: continue          # pan scenarios: the pan has stopped (a still pair has trivially low crawl)
        shifts.append(sh.tolist()); npair += 1
        wb = cv2.warpPerspective(ys[i + 1], H, (w, h), flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
        r = wb - ys[i]
        rh = r - cv2.GaussianBlur(r, (0, 0), 3)
        rg = r - cv2.GaussianBlur(r, (0, 0), SIG_GHOST_HP)
        mv = C.dilate(np.abs(r) > T_MOVE, 2)
        valid = inner & ~mv
        vall = valid
        if weapon is not None: valid = valid & ~weapon
        e = band(ys[i]); bb = ~C.dilate(e, 4)
        em, bm = e & valid, bb & valid
        ring0 = C.dilate(mv, 8) & ~C.dilate(mv, 1) & inner                   # pre-r0.5 ghost: the ring of the design's OWN mask (confounded, kept as ghost_own)
        if yr is not None:
            Hr = C.estimate_warp(ref[i + 1], ref[i], mode='translation')
            wr = cv2.warpPerspective(yr[i + 1], Hr if Hr is not None else H, (w, h), flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
            core = mover_core(wr, yr[i])
        else: core = mover_core(wb, ys[i])
        ring = C.dilate(core, RING_OUT) & ~core & inner
        if weapon is not None: ring &= ~weapon; core = core & ~weapon
        if yr is not None:                                                    # paired ghost: the design's departure from the no-AA frame, behind the movers vs elsewhere
            bref = ~C.dilate(band(yr[i + 1]), 4) & inner & (~weapon if weapon is not None else True)
            D = ys[i + 1] - yr[i + 1]; D = D - np.median(D)
            cc = ~C.dilate(core, RING_OUT + 8) & bref; cf = ~C.dilate(core, CTRL_FAR) & bref
            dil = {}
            for k, (lo, hi) in enumerate(RING_BANDS):
                for r_ in (lo - 1, hi):
                    if r_ > 0 and r_ not in dil: dil[r_] = C.dilate(core, r_)
                zk = (dil[hi] & ~(dil[lo - 1] if lo > 1 else core) & inner & bref) if core.any() else None
                if zk is not None and zk.any() and cc.any(): zE[k] += float((D[zk] ** 2).sum()); nz[k] += int(zk.sum())
            if cc.any(): cE += float((D[cc] ** 2).sum()); nc += int(cc.sum())
            if cf.any(): cF += float((D[cf] ** 2).sum()); nf += int(cf.sum())
        wrep = weapon if weapon is not None else weapon_report
        if wrep is not None:
            ew = e & vall & wrep
            if ew.any(): sw += float((rh[ew] ** 2).sum()); nw += int(ew.sum())
        if em.any(): se += float((rh[em] ** 2).sum()); ne += int(em.sum())
        if bm.any(): sb += float((rh[bm] ** 2).sum()); nb += int(bm.sum())
        if mv.any() and ring0.any(): so += float((rh[ring0] ** 2).sum()); no += int(ring0.sum())
        if core.any() and ring.any(): sg += float((rg[ring] ** 2).sum()); ng += int(ring.sum())
    return dict(crawl=(se / ne) ** 0.5 if ne else None, flick=(sb / nb) ** 0.5 if nb else None, ghost=ghost_ratio(zE, nz, cE, nc, cF, nf), ghost_res=sg / ng if ng else None, ghost_own=so / no if no else None, paired=ref is not None,
                crawl_weapon=(sw / nw) ** 0.5 if nw else None, weapon_energy_share=(sw / (sw + se) if weapon is not None else sw / se if se else None) if nw else None, n_e=ne, n_b=nb, n_ring=ng, rejected=rej, pairs=npair, shift_mean=np.mean(shifts, 0).round(3).tolist() if shifts else None)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('root'); ap.add_argument('--noaa', default='off'); ap.add_argument('--out'); ap.add_argument('--weapon', choices=('mask', 'keep'), default='mask', help='mask: drop the first-person weapon from crawl / flick / ghost (default); keep: score it too'); ap.add_argument('--min-shift', type=float, default=0.12, help='pan scenarios: only pairs whose ECC shift (px) is at least this')
    a = ap.parse_args(argv)
    runs = {}
    for d in sorted(glob.glob(os.path.join(a.root, '*_*_*'))):
        if not os.path.exists(os.path.join(d, 'burst.json')): continue
        parts = os.path.basename(d).split('_')
        rep = parts[-1]; rest = parts[:-1]
        # scenario = first one or two tokens (pan_slow, pan_fast, fire, walk, strafe); variant = the rest
        k = 2 if rest[0] == 'pan' else 1
        sc, v = '_'.join(rest[:k]), '_'.join(rest[k:])
        fr, j = load_burst(d)
        wm = weapon_mask(j, *fr[0].shape[:2]); m = run_metrics(fr, a.min_shift if sc.startswith('pan') else 0.0, weapon=wm if a.weapon == 'mask' else None, weapon_report=wm); m['frames'] = len(fr)
        ys = [f['yaw'] for f in j['frames']]; m['yaw_px_per_frame'] = round((ys[-1] - ys[0]) * 914 / max(1, len(ys) - 1), 3)
        runs.setdefault(sc, {}).setdefault(v, []).append(m)
    out = {}
    for sc, vs in runs.items():
        base = vs.get(a.noaa)
        if not base: continue
        bc = np.mean([x['crawl'] for x in base]); bf = np.mean([x['flick'] for x in base]); bg = np.mean([x['ghost_res'] for x in base if x['ghost_res'] is not None] or [np.nan])
        out[sc] = {}
        for v, ms in vs.items():
            c = np.mean([x['crawl'] for x in ms]); f = np.mean([x['flick'] for x in ms])
            g = np.mean([x['ghost_res'] for x in ms if x['ghost_res'] is not None] or [np.nan])
            e = dict(crawl=float(c), flick=float(f), ghost=float(g), crawl_rel=float(c / bc), flick_rel=float(f / bf), ghost_rel=float(g / bg) if bg == bg else None, runs=len(ms),
                     yaw_px_per_frame=ms[0]['yaw_px_per_frame'], shift=ms[0]['shift_mean'], rejected=sum(x['rejected'] for x in ms), pairs=ms[0]['pairs'], n_ring=ms[0]['n_ring'])
            cw = [x['crawl_weapon'] for x in ms if x.get('crawl_weapon') is not None]; bw = [x['crawl_weapon'] for x in base if x.get('crawl_weapon') is not None]
            e['crawl_weapon_rel'] = float(np.mean(cw) / np.mean(bw)) if cw and bw else None
            e['weapon_energy_share'] = float(np.mean([x['weapon_energy_share'] for x in ms if x.get('weapon_energy_share') is not None] or [np.nan]))
            e['weapon_smear'] = bool(e['crawl_weapon_rel'] is not None and e['crawl_weapon_rel'] > WEAPON_SMEAR)
            e['burst_motion'] = (e['crawl_rel'] + K_F * e['flick_rel']) / (1 + K_F)
            out[sc][v] = e
    for v in {v for sc in out for v in out[sc]} - {a.noaa}:       # console ghost gate: see console_ghost_gate
        gg = console_ghost_gate({sc: out[sc][v] for sc in out if v in out[sc]})
        for sc in out:
            if v in out[sc]: out[sc][v]['ghost_gate'] = gg
    for sc in out:
        t = out[sc].get('tfaa1x')
        for v, e in out[sc].items():
            if t: e['crawl_rel_tfaa'] = e['crawl'] / t['crawl']; e['flick_rel_tfaa'] = e['flick'] / t['flick']; e['ghost_rel_tfaa'] = e['ghost'] / t['ghost'] if t['ghost'] else None
    for sc in out:
        for v, e in out[sc].items():
            if e.get('weapon_smear'): print('WARNING weapon smear: %s %s crawl_weapon_rel %.2f > %.2f (the weapon is worse than no-AA; it is masked from the ranking, the owner must look)' % (sc, v, e['crawl_weapon_rel'], WEAPON_SMEAR))
    for v in sorted({v for sc in out for v in out[sc]} - {a.noaa}):
        g = [out[sc][v]['ghost_gate'] for sc in out if v in out[sc]][0]
        if g != 'DIAG-ONLY-OK': print('GHOST GATE %s: %s' % (v, g))
    print('ghost_rel here = ghost_res (unpaired takes: a diagnostic, not a trail gate; the paired replay is - docs/modules/tooling.md)')
    print('%-9s %-9s %5s %5s %9s %9s %9s %9s %9s %9s' % ('scenario', 'variant', 'pairs', 'shift', 'crawl_rel', 'flick_rel', 'ghost_rel', 'burst_mot', 'crawl/tf', 'ghost/tf'))
    f3 = lambda x: '%.3f' % x if x is not None else '-'
    for sc in out:
        for v, e in sorted(out[sc].items(), key=lambda kv: (kv[0] != a.noaa, kv[0])):
            sh = e['shift']; sm = '%.2f' % float(np.hypot(*sh)) if sh else '-'
            print('%-9s %-9s %5s %5s %9.3f %9.3f %9s %9.3f %9s %9s' % (sc, v, e['pairs'], sm, e['crawl_rel'], e['flick_rel'], f3(e['ghost_rel']), e['burst_motion'],
                  f3(e.get('crawl_rel_tfaa')), f3(e.get('ghost_rel_tfaa'))))
    if a.out: json.dump(out, open(a.out, 'w'), indent=1)
    return out


if __name__ == '__main__':
    main()
