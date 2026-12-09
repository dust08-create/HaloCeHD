#!/usr/bin/env python3
"""temporal.py - task 073: LIVE temporal artifacts of SEAM (line popping / dropping / ghost lines) from bursts of consecutive real
frames, plus the cost and console-counter statistics of a live run. Offline; the old tools/aa_eval/seam_sweep.py (archived in #634 S9) called it per burst.

  python3 tools/aa_eval/temporal.py BURST_DIR [BURST_DIR ...] [--out result.json]      (old hw.py burst fetch folders: burst.json + hNN.raw)

WHAT IT CATCHES (owner 11-11: "faint or extra lines appearing for a frame look like ghosting"): a SEAM line that appears or disappears
for 1-2 frames, and an extra line off any real edge. It is penalised SEPARATELY from aliasing: a config that is aliased but stable
scores 0 here (its aliasing is score.py's / crawl.py's business).

Definition (per burst, luma Y_j, j = 0..K-1; every neighbour is motion-compensated onto frame i, see `register`):
  spike_g(i)  = for g in {1, 2}: P = Y_{i-1}, N = Y_{i+g} warped onto i, dP = Y_i - P, dN = Y_i - N.
                s = sign(dP) min(|dP|, |dN|) where (a) dP and dN have the SAME sign (frame i is off both neighbours the same way),
                (b) the neighbours AGREE: |P - N| < max(T_AGREE, 0.5 min(|dP|, |dN|)) (crawl, animated textures and movers change
                every frame: P and N disagree), (c) it exceeds what resampling alone does to frame i at those sub-pixel shifts (the round
                trip of frame i itself plus |gradient| x REG_TOL for the registration's own error, `_interp_err`: a warped neighbour of a hard
                edge is softer by the same amount on both sides),
                else 0. g = 1 catches a 1-frame pop at i, g = 2 a 1- or 2-frame pop starting at i.
  pop_g(i)    = spike_g(i) where it is ISOLATED in time: |spike_g(i-1)| and |spike_g(i+1)| (warped onto i, dilated 1 px) are below
                half of it. A persistent difference (a line that is always missing, an edge resampling never matches) is rejected.
  per frame   = pop: sum of |max(pop_1, pop_2)| > T_POP on the REAL-EDGE band (the neighbours' geometric edges, burstscore.band,
                dilated 2 px) per Mpx of valid area (a real edge's line appearing / dropping); ghost: the same for LINE-LIKE components
                (PCA length >= L_LINE px, elongation >= ELONG) OFF that band (a line where the frames around it have no edge).
                The first-person weapon (screen-locked) is scored with identity registration inside burstscore's weapon mask and added in.
Per burst:  the per-frame series keyed by game tick, their means (pop_lum / ghost_lum), event lists (line-like components, strongest first).
Comparison (`paired_excess`, seam_sweep.py): a config's frames against the SEAM-full reference's frames OF THE SAME GAME TICK (the same
            input playback from the same start: the camera, and so texture crawl / thin-feature flicker, repeat), positive part only;
            normalised by the forced-drop canary's excess (`seam_drop`: every line off 1 frame in 8): 1.0 = "as bad as dropping every line
            every 8th frame". Noise floor = the reference's own repeats against their mean. Unpaired (ticks differ) falls back to means.

Limits: game content that flashes for one frame off an edge (muzzle flash, a spark) is a GHOST event in every config alike (the
reference subtraction and the repeats' spread absorb it); pops shorter than L_MIN px or weaker than T_POP luma are not counted; a
line that pops in the first two or last two frames of a burst is not seen.

Cost (`cost_stats`): the console's per-frame ring seam_fcr (src/seam.c, telem): mean / p95 / max of SEAM CPU (us, x STOCK_CPU = 1.91 for the
stock 733 MHz box, docs/ARCHITECTURE.md "stock CPU ground truth") and GPU (chain span, us). `counter_rates`: deltas of seam_st / seam_rst / seam_kst
(and 068's seam_cst when the build has it) over a run -> lines per frame, shed records / evictions / penalty changes per object per second."""
import argparse, json, os, sys
import numpy as np, cv2
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C
import burstscore as BS

T_POP = 0.03          # luma: a pop pixel (a SEAM drop at a 0.3-contrast edge moves its stair pixels by ~0.075 on average)
T_AGREE = 0.012       # luma: neighbours that differ by less than this agree (8-bit noise + warp interpolation)
T_MOVE = 0.15         # luma: |P - N| above this = a mover / disocclusion (dilated 3): not scored
L_MIN = 4             # px: the shortest component looked at (bounding box)
L_LINE = 8            # px: a ghost / pop EVENT is a line-like component at least this long (PCA length)
ELONG = 3.0           # and at least this elongated (PCA axis ratio): texture shimmer is blobby
BAND_R = 2            # px: the real-edge band around the neighbours' geometric edges
MARGIN = 6            # px: border not scored (warp borders)
REG_TOL = 0.05        # px: registration uncertainty (ECC translation on real frames: biases of ~0.01-0.03 px, correlated between neighbours)
FPS = 30.0
STOCK_CPU = 1.91      # dev box (1.4 GHz) -> stock 733 MHz CPU time (docs/ARCHITECTURE.md, task 072 HW)
F_PX = 806.0          # render camera focal length at 720 (common.yaw_pitch_homography)


# ------------------------------------------------------------------------------------------------ registration
def _t_of(H): return (float(H[0, 2]), float(H[1, 2]))


def register(src, dst, init=(0.0, 0.0), sigma=1.0):
    """translation H (3x3) with dst(x) ~ src(H x) (common.estimate_warp's convention), ECC on a sigma low-passed luma (near-Nyquist
    texture aliases even when the image is perfect), started at `init` (the yaw / pitch prediction); then a second ECC pass that ignores
    the outliers of the first (movers: a 12 px AI moving 3 px / frame pulls a whole-frame fit by ~0.1 px, and a 0.1 px misregistration
    reads as a same-sign residual on every edge). None if it does not converge"""
    a, b = C.luma(src).astype(np.float32), C.luma(dst).astype(np.float32)
    if sigma > 0: a, b = cv2.GaussianBlur(a, (0, 0), sigma), cv2.GaussianBlur(b, (0, 0), sigma)
    crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 100, 1e-5)
    for t0 in ((init, (0.0, 0.0)) if any(init) else ((0.0, 0.0),)):
        w = np.eye(2, 3, dtype=np.float32); w[:, 2] = t0
        try:
            _, w = cv2.findTransformECC(b, a, w, cv2.MOTION_TRANSLATION, crit, None, 5)
        except cv2.error:
            continue
        if np.abs(w[:, 2]).max() >= 40: continue
        H = np.vstack([w, [0, 0, 1]]).astype(np.float64)
        r = np.abs(_warp(a, H) - b)
        m = ~C.dilate(r > max(0.04, 4 * float(np.median(r))), 4)
        if 0.3 < m.mean() < 0.999:
            try:
                _, w2 = cv2.findTransformECC(b, a, w.copy(), cv2.MOTION_TRANSLATION, crit, m.astype(np.uint8), 5)
                if np.abs(w2[:, 2] - w[:, 2]).max() < 1.0: H = np.vstack([w2, [0, 0, 1]]).astype(np.float64)
            except cv2.error:
                pass
        return H
    return None


def predict(meta, j, i, crop_c):
    """the translation at the crop centre that the yaw / pitch readback predicts for warping frame j onto frame i (pixels)"""
    if not meta or meta[j].get('yaw') is None or meta[i].get('yaw') is None: return (0.0, 0.0)
    dy = (meta[j]['yaw'] - meta[i]['yaw'] + np.pi) % (2 * np.pi) - np.pi; dp = meta[j]['pitch'] - meta[i]['pitch']
    if abs(dy) > 0.2 or abs(dp) > 0.2: return (0.0, 0.0)
    H = np.linalg.inv(C.yaw_pitch_homography(dy, dp))
    return tuple(float(v) for v in C.shift_at(H, *crop_c))


def _warp(img, H, lin=False):
    h, w = img.shape[:2]
    return cv2.warpPerspective(img, np.asarray(H, np.float64), (w, h), flags=(cv2.INTER_LINEAR if lin else cv2.INTER_CUBIC) | cv2.WARP_INVERSE_MAP,
                               borderMode=cv2.BORDER_REPLICATE)


# ------------------------------------------------------------------------------------------------ the pop map
def _interp_err(y, Ha, Hb):
    """per-pixel tolerance: what resampling alone does to THIS frame's content at the neighbours' sub-pixel shifts. A warped neighbour of a
    hard (or box-filtered) edge is softer / sharper than the frame itself by the same amount on both sides (cubic's error is even in the
    shift), which reads as a same-sign, neighbour-agreeing spike on every edge of every frame. The round trip (shift by t, then back) of
    the frame itself costs ~2x one resampling: a spike must exceed it (dilated 1 px) to count."""
    tol = np.zeros_like(y)
    for Hm in (Ha, Hb):
        t = _t_of(Hm); f = np.array([[1, 0, t[0] % 1.0], [0, 1, t[1] % 1.0], [0, 0, 1]], np.float64)
        rt = _warp(_warp(y, f), np.linalg.inv(f))
        tol = np.maximum(tol, np.abs(rt - y))
    gx, gy = C._sobel(y)                                              # + registration uncertainty: an edge misregistered by REG_TOL px
    tol = np.maximum(tol, REG_TOL * np.hypot(gx, gy))                 #   leaves |gradient| x REG_TOL, the same sign on both sides
    return cv2.dilate(tol, np.ones((3, 3), np.uint8))
def _spike(y, P, N, tol=None):
    dP, dN = y - P, y - N
    m = np.minimum(np.abs(dP), np.abs(dN))
    ok = (np.sign(dP) == np.sign(dN)) & (np.abs(P - N) < np.maximum(T_AGREE, 0.5 * m))
    if tol is not None: ok &= m > tol
    return np.where(ok, np.sign(dP) * m, 0.0).astype(np.float32)


def analyse(frames, meta=None, crop_c=None, weapon=None, identity=False):
    """frames: list of HxWx3 float (consecutive); meta: burst.json frames (yaw / pitch / tick) or None; crop_c: the crop centre in
    720p screen coordinates (for the prediction); weapon: bool mask (screen-locked content): scored with identity registration
    (identity=True scores ONLY inside it). Returns (per-frame pop maps {i: (pop, band, valid)}, info)"""
    K = len(frames)
    ys = [C.luma(f).astype(np.float32) for f in frames]
    h, w = ys[0].shape
    crop_c = crop_c or (w / 2.0, h / 2.0)
    Hs, fails = {}, [0]
    def H(j, i):
        if identity: return np.eye(3)
        if (j, i) not in Hs:
            Hs[(j, i)] = register(frames[j], frames[i], predict(meta, j, i, crop_c))
            if Hs[(j, i)] is None: fails[0] += 1
        return Hs[(j, i)]
    def onto(j, i):
        Hm = H(j, i)
        return None if Hm is None else (_warp(ys[j], Hm), Hm)
    inner = np.zeros((h, w), bool); inner[MARGIN:h - MARGIN, MARGIN:w - MARGIN] = True
    scope = (weapon if identity else ~weapon) if weapon is not None else np.ones((h, w), bool)
    spikes = {1: {}, 2: {}}
    for g in (1, 2):
        for i in range(1, K - g):
            a, b = onto(i - 1, i), onto(i + g, i)
            if a is None or b is None: continue
            (P, Ha), (N, Hb) = a, b
            s = _spike(ys[i], P, N, _interp_err(ys[i], Ha, Hb))
            mv = C.dilate(np.abs(P - N) > T_MOVE, 3)
            sh = max(np.abs(_t_of(Ha)).max(), np.abs(_t_of(Hb)).max())
            bd = np.zeros((h, w), bool); m_ = int(np.ceil(sh)) + MARGIN; bd[m_:h - m_, m_:w - m_] = True
            band = C.dilate(BS.band(P) | BS.band(N), BAND_R)
            spikes[g][i] = (s, band, inner & bd & ~mv & scope)
    out = {}
    for g in (1, 2):
        for i, (s, band, valid) in spikes[g].items():
            nb = []
            for j in (i - 1, i + 1):
                if j not in spikes[g]: break
                Hm = H(j, i)
                if Hm is None: break
                nb.append(cv2.dilate(np.abs(_warp(spikes[g][j][0], Hm, lin=True)), np.ones((3, 3), np.uint8)))
            if len(nb) < 2: continue
            iso = (nb[0] < 0.5 * np.abs(s)) & (nb[1] < 0.5 * np.abs(s))
            p = np.where(iso & valid, s, 0.0).astype(np.float32)
            if i in out:                                              # (g = 2 over g = 1 where it is stronger: its pixels take ITS real-edge band, so a
                q, b0, v0 = out[i]                                    #  2-frame extra line is judged by the frames around both, not by its twin)
                w = np.abs(p) > np.abs(q)
                out[i] = (np.where(w, p, q), np.where(w, band, b0), np.where(w, valid, v0))
            else: out[i] = (p, band, valid)
    return out, {'frames': K, 'scored': len(out), 'reg_fail': fails[0], 'valid_frac': float(np.mean([v.mean() for _, _, v in out.values()])) if out else 0.0}


def _linelike(xs, ys, lmin):
    """PCA of a component's pixels: (length px, elongation); a line is long and thin"""
    if len(xs) < 3: return 0.0, 0.0
    c = np.cov(np.vstack([xs, ys]).astype(np.float64)); l = np.sort(np.linalg.eigvalsh(c))[::-1]
    return 4.0 * np.sqrt(max(l[0], 0.0)), float(np.sqrt(l[0] / max(l[1], 0.05)))


def frame_terms(pop, band, valid, t=T_POP, area=None):
    """one frame's pop map -> {'pop': sum |pop| on the real-edge band (luma-px per Mpx), 'ghost': sum |pop| of LINE-LIKE components off
    the band (length >= L_LINE, elongation >= ELONG; per Mpx), events [...]}. area: the Mpx to normalise by (default: this map's valid area)"""
    a = np.abs(pop); m = (a > t) & valid
    area = area or max(valid.sum() / 1e6, 1e-3)
    out = {'pop': float(a[m & band].sum() / area), 'ghost': 0.0, 'events': []}
    if not m.any(): return out
    n, lab, st, _ = cv2.connectedComponentsWithStats(C.dilate(m, 1).astype(np.uint8), connectivity=8)
    for k in range(1, n):
        x, y, w, h, _ = st[k]
        if max(w, h) < L_MIN: continue
        px = (lab == k) & m; ys, xs = np.nonzero(px)
        ln, el = _linelike(xs, ys, L_MIN)
        if ln < L_LINE or el < ELONG: continue
        ef = float(band[px].mean()); lum = float(a[px].sum())
        kind = 'pop' if ef >= 0.5 else 'ghost'
        if kind == 'ghost': out['ghost'] += lum / area
        out['events'].append({'kind': kind, 'px': int(px.sum()), 'len': round(ln, 1), 'elong': round(el, 1), 'lum': round(lum, 3),
                              'edge_frac': round(ef, 3), 'bbox': [int(x), int(y), int(w), int(h)]})
    return out


def run_metrics(frames, meta=None, crop_c=None, weapon=None, live_crawl=True):
    """one burst -> per-frame terms (keyed by game tick when meta has ticks: seam_sweep pairs a config's frames with the reference's
    frames of the same tick) and their means; burstscore's live crawl / flick as diagnostics"""
    h, w = frames[0].shape[:2]
    parts = [('world', False)] + ([('weapon', True)] if weapon is not None and weapon.any() else [])
    per, info, area = {}, {}, None
    for name, ident in parts:
        maps, inf = analyse(frames, meta, crop_c, weapon, identity=ident); info[name] = inf
        if name == 'world': area = max(h * w / 1e6 * max(inf['valid_frac'], 1e-3), 1e-3)
        for i, (p, band, valid) in sorted(maps.items()):
            ft = frame_terms(p, band, valid, area=area)
            r = per.setdefault(i, {'i': i, 'tick': (meta[i].get('tick') if meta else None), 'pop': 0.0, 'ghost': 0.0, 'weapon': 0.0, 'events': []})
            r['pop'] += ft['pop']; r['ghost'] += ft['ghost']
            if name == 'weapon': r['weapon'] += ft['pop'] + ft['ghost']
            for e in ft['events']: e['frame'] = i; e['part'] = name; r['events'].append(e)
    fl = [per[i] for i in sorted(per)]
    ev = [e for r in fl for e in r['events']]
    out = {'frames': len(frames), 'frames_scored': len(fl), 'seconds': len(fl) / FPS,
           'pop_lum': float(np.mean([r['pop'] for r in fl])) if fl else None,
           'ghost_lum': float(np.mean([r['ghost'] for r in fl])) if fl else None,
           'weapon_lum': float(np.mean([r['weapon'] for r in fl])) if fl else None,
           'pop_events': sum(e['kind'] == 'pop' for e in ev), 'ghost_events': sum(e['kind'] == 'ghost' for e in ev),
           'series': [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items() if k != 'events'} for r in fl],
           'events': sorted(ev, key=lambda e: -e['lum'])[:40], 'info': info}
    out['temporal_lum'] = (out['pop_lum'] or 0.0) + (out['ghost_lum'] or 0.0) if fl else None
    if live_crawl and len(frames) >= 3:
        try:
            m = BS.run_metrics(frames, 0.0, weapon=weapon)
            out['crawl_live'], out['flick_live'] = m['crawl'], m['flick']
        except Exception as e:                                                             # (diagnostic only)
            out['crawl_live_error'] = str(e)[:120]
    return out


def paired_excess(cfg_runs, ref_runs, key='pop', strict=False):
    """the config's temporal artifacts beyond the reference's: mean over the config's scored frames of max(0, term - the reference's mean
    term at the SAME game tick). Positive part only: a pop is a positive outlier, and it suppresses its neighbours' own terms (the
    neighbours no longer agree), which must not cancel it. Falls back to the reference's mean over all its frames (flag 'paired' False)
    when fewer than half the config's frames have a reference frame of the same tick. The reference's own repeats scored against the
    reference mean (leave-one-out) give the noise floor (seam_sweep.py). strict (task 099, seam_sweep.py): ONLY frames with a reference frame
    of the same tick count (no fallback to the all-frames mean; None when there is none). Returns (excess, paired)"""
    ref = {}
    for r in ref_runs:
        for f in r['series']:
            if f.get('tick') is not None: ref.setdefault(f['tick'], []).append(f[key])
    allr = [f[key] for r in ref_runs for f in r['series']]
    if not allr: return None, False
    fs = [f for r in cfg_runs for f in r['series']]
    if not fs: return None, False
    if strict:
        fs = [f for f in fs if f.get('tick') in ref]
        if not fs: return None, False
        return float(np.mean([max(0.0, f[key] - float(np.mean(ref[f['tick']]))) for f in fs])), True
    paired = sum(f.get('tick') in ref for f in fs) >= 0.5 * len(fs)
    mr = float(np.mean(allr))
    ex = [max(0.0, f[key] - (float(np.mean(ref[f['tick']])) if paired and f.get('tick') in ref else mr)) for f in fs]
    return float(np.mean(ex)), paired


# ------------------------------------------------------------------------------------------------ task 099: the LINE-MASK metric
def mask_metrics(frames, meta=None, crop_c=None, weapon=None):
    """task 099: temporal stability of SEAM's LINE SET from a burst taken in the debug-mask mode (seam_dbg 1). Live takes are not
    pixel-repeatable (the core reload restores game time, but a frame at one tick differs by render phase: HW calib3 0.0005-0.025 mean
    |d| between ref_full takes at the same tick), so the appearance metric's floor is the scene's own crawl (calib3: 246 units, a
    canary of ~10-20). The mask holds only SEAM's lines, so the scene cancels: ref_off's mask is empty, ref_full's is steady.
    Per frame i (neighbours warped onto i as `analyse`; g = 1: i-1 / i+1, g = 2: i-1 / i+2 for 2-frame events, the larger count wins):
      pop   = VANISH px: on in both neighbours, off in frame i (1 px tolerance): a line dropped for 1-2 frames (the forced-drop canary)
      ghost = APPEAR px: on in frame i, off in both neighbours (1 px tolerance): a line flashing in for 1-2 frames
    per Mpx of the crop (pixel counts, not luma). A line entering or leaving the view persists, so it is not counted. The first-person
    weapon (screen-locked) is scored with identity registration inside burstscore's weapon mask. Same series layout as run_metrics
    ({i, tick, pop, ghost}) so seam_sweep pairs and normalises it the same way."""
    K = len(frames); h, w = frames[0].shape[:2]
    ms = [C.magenta(f) for f in frames]                               # (SEAM's lines: seam_dbg 1 draws them solid magenta)
    crop_c = crop_c or (w / 2.0, h / 2.0); area = max(h * w / 1e6, 1e-6)
    inner = np.zeros((h, w), bool); inner[MARGIN:h - MARGIN, MARGIN:w - MARGIN] = True
    wm = weapon if weapon is not None and weapon.any() else None
    Hs = {}; fails = [0]
    def H(j, i):
        if (j, i) not in Hs:
            Hs[(j, i)] = register(frames[j], frames[i], predict(meta, j, i, crop_c))
            if Hs[(j, i)] is None: fails[0] += 1
        return Hs[(j, i)]
    k3 = np.ones((3, 3), np.uint8)
    dil = lambda m: cv2.dilate(m.astype(np.uint8), k3) > 0
    def counts(i, j0, j1, ident):
        Ha, Hb = (np.eye(3), np.eye(3)) if ident else (H(j0, i), H(j1, i))
        if Ha is None or Hb is None: return None
        P = _warp(ms[j0].astype(np.float32), Ha, lin=True) > 0.5; N = _warp(ms[j1].astype(np.float32), Hb, lin=True) > 0.5
        sh = 0.0 if ident else max(np.abs(_t_of(Ha)).max(), np.abs(_t_of(Hb)).max())
        bd = np.zeros((h, w), bool); m_ = int(np.ceil(sh)) + MARGIN; bd[m_:h - m_, m_:w - m_] = True
        scope = inner & bd & ((wm if ident else ~wm) if wm is not None else (np.zeros((h, w), bool) if ident else np.ones((h, w), bool)))
        van = P & N & ~dil(ms[i]) & scope
        app = ms[i] & ~dil(P) & ~dil(N) & scope
        return int(van.sum()), int(app.sum())
    series = []
    for i in range(1, K - 1):
        v = a = 0; ok = False
        for ident in ((False, True) if wm is not None else (False,)):
            best = None
            for g in (1, 2):
                if i + g >= K: continue
                c = counts(i, i - 1, i + g, ident)
                if c is None: continue
                best = c if best is None else (max(best[0], c[0]), max(best[1], c[1]))
            if best is not None: v += best[0]; a += best[1]; ok = True
        if ok: series.append({'i': i, 'tick': (meta[i].get('tick') if meta else None), 'pop': round(v / area, 2), 'ghost': round(a / area, 2)})
    out = {'frames': K, 'frames_scored': len(series), 'series': series, 'mask_px_mean': float(np.mean([m.sum() for m in ms])),
           'pop_lum': float(np.mean([f['pop'] for f in series])) if series else None,
           'ghost_lum': float(np.mean([f['ghost'] for f in series])) if series else None, 'reg_fail': fails[0], 'metric': 'line_mask'}
    out['temporal_lum'] = (out['pop_lum'] or 0.0) + (out['ghost_lum'] or 0.0) if series else None
    return out


# ------------------------------------------------------------------------------------------------ offline canaries on any burst
def add_line(frame, x0, y0, x1, y1, amp=0.25):
    """a 1-px antialiased-ish line of luma offset amp drawn into a copy of frame (the offline GHOST canary)"""
    out = frame.copy(); m = np.zeros(frame.shape[:2], np.float32)
    cv2.line(m, (int(x0), int(y0)), (int(x1), int(y1)), 1.0, 1, cv2.LINE_AA)
    sgn = -1.0 if C.luma(frame)[int((y0 + y1) / 2), int((x0 + x1) / 2)] > 0.5 else 1.0
    out += sgn * amp * m[..., None]
    return np.clip(out, 0, 1).astype(np.float32)


def quiet_spot(frame, length=40):
    """a straight run of `length` px far from any geometric edge (the canary line's place): (x0, y0, x1, y1) or None"""
    y = C.luma(frame).astype(np.float32); h, w = y.shape
    far = ~C.dilate(BS.band(y), 6)
    for yy in range(h // 4, 3 * h // 4, 7):
        for xx in range(w // 6, w - w // 6 - length, 9):
            if far[yy - 2:yy + 3, xx:xx + length].all(): return (xx, yy, xx + length, yy + 3)
    return None


def offline_canaries(frames, meta=None, crop_c=None, weapon=None, i=None, amp=0.25):
    """known-bad versions of a real burst, scored like it (the metric's sensitivity on real content):
       ghost1 = one extra line off any edge in ONE frame; ghost2 = the same in two consecutive frames; persistent = the same line in every
       frame (must NOT count: it is a static artifact, score.py's B region catches it); blur = a 3x3 box blur of every frame (spatial,
       stable: must not count). Returns {name: metrics}"""
    i = len(frames) // 2 if i is None else i
    sp = quiet_spot(frames[i])
    res = {}
    if sp:
        g1 = list(frames); g1[i] = add_line(frames[i], *sp, amp=amp)
        g2 = list(frames); g2[i] = add_line(frames[i], *sp, amp=amp); g2[i + 1] = add_line(frames[i + 1], *sp, amp=amp)
        pe = [add_line(f, *sp, amp=amp) for f in frames]
        for nm, fr in (('ghost1', g1), ('ghost2', g2), ('persistent', pe)):
            res[nm] = run_metrics(fr, meta, crop_c, weapon, live_crawl=False)
    res['blur'] = run_metrics([C.blur3(f) for f in frames], meta, crop_c, weapon, live_crawl=False)
    res['spot'] = sp
    return res


# ------------------------------------------------------------------------------------------------ cost and counters
def _pct(a, q):
    return float(np.percentile(np.asarray(a, np.float64), q)) if len(a) else None


def cost_stats(cpu, gpu, scale=STOCK_CPU):
    """per-frame SEAM cost lists (us) -> mean / p95 / max (CPU also x scale = stock 733 MHz) and the frame-total (CPU stock + GPU) view"""
    cpu = [float(x) for x in cpu if x is not None]; gpu = [float(x) for x in gpu if x is not None]
    st = lambda a, k=1.0: {'n': len(a), 'mean': round(k * float(np.mean(a)), 1) if a else None, 'p95': round(k * _pct(a, 95), 1) if a else None,
                           'max': round(k * max(a), 1) if a else None}
    out = {'cpu_us': st(cpu), 'cpu_stock_us': st(cpu, scale), 'gpu_us': st(gpu), 'stock_scale': scale}
    m = min(len(cpu), len(gpu))
    if m:
        tot = [scale * c + g for c, g in zip(cpu[-m:], gpu[-m:])]                     # (the GPU span is two frames late: a pairing in the steady state, not frame-exact)
        out['total_stock_us'] = st(tot)
    return out


def ring_entries(words16, n_before, n_after, off=0):
    """the newest min(n_after - n_before, 256) entries of one 256-entry u16 ring (seam_fcr half at `off`) in time order"""
    d = (n_after - n_before) & 0xFFFFFFFF
    k = min(d, 256)
    return [words16[off + ((n_after - k + j) & 255)] for j in range(k)]


def counter_rates(a, b, seconds):
    """seam status blocks before / after a live run ({'st': {...}, 'rigid': {...}, 'skin': {...}, 'cst': {...} or None, 'dropc': n})
    -> per-frame / per-object-second rates. Missing blocks give None."""
    d = lambda blk, k: (b.get(blk) or {}).get(k, 0) - (a.get(blk) or {}).get(k, 0) if (b.get(blk) and k in b[blk]) else None
    runs = d('st', 'runs') or 0
    rec = (d('rigid', 'rec') or 0) + (d('skin', 'rec') or 0)
    per_obj_s = lambda v: round(v * FPS / rec, 4) if v is not None and rec else None
    out = {'frames': runs, 'seconds': seconds,
           'lines_per_frame': round(d('st', 'lines_sum') / runs, 1) if runs and d('st', 'lines_sum') is not None else None,
           'records_per_frame': round(rec / runs, 1) if runs else None,
           'shed_per_object_s': per_obj_s(d('rigid', 'shed')), 'evict_per_s': round(d('rigid', 'evict') / seconds, 3) if seconds and d('rigid', 'evict') is not None else None,
           'stream_wait_per_s': round(d('rigid', 'swait') / seconds, 3) if seconds and d('rigid', 'swait') is not None else None,
           'skips': {k: d('st', k) for k in (b.get('st') or {}) if k.startswith('sk_') and d('st', k)},
           'forced_drops': (b.get('dropc') or 0) - (a.get('dropc') or 0)}
    if b.get('cst'):                                                                   # task 068 (when the build has it): penalty changes per weighted object per second
        crec = d('cst', 'rec') or 0
        out['pen_changes_per_object_s'] = round(d('cst', 'flip') * FPS / crec, 4) if crec else None
        out['penalised_frac'] = round(d('cst', 'pen') / crec, 4) if crec else None
        out['evict_by_contrast_per_s'] = round(d('cst', 'evc') / seconds, 3) if seconds else None
    if b.get('sbs'):                                                                   # task 078 r1 (when the build has it): the GEAA BUDGET over the take
        bf = d('sbs', 'frames') or 0; bo = d('sbs', 'obj') or 0
        pf = lambda k: round(d('sbs', k) / bf, 3) if bf and d('sbs', k) is not None else None
        out['budget'] = {'level_end': b['sbs'].get('lv'), 'level_max': b['sbs'].get('lvmax'), 'target_us': b['sbs'].get('tgt'),
                         'below_target_frac': pf('latef'), 'floor_hit_frac': pf('floor'), 'frames_shedding_frac': pf('shedf'),
                         'eligible_objects_per_frame': pf('eligsum'), 'eligible_bsp_lines_per_frame': pf('beligsum'),
                         'shed_per_frame': {'object': pf('oshedsum'), 'object_interior': pf('ointsum'), 'bsp_interior': pf('bintsum'), 'bsp_silhouette': pf('bsilsum')},
                         'raises': d('sbs', 'up'), 'restores': d('sbs', 'dn'),
                         'changes_per_object_s': round(d('sbs', 'och') * FPS / bo, 4) if bo else None,
                         'logic_us_per_frame': round(((d('sbs', 'cyf') or 0) + (d('sbs', 'cyo') or 0) + (d('sbs', 'cyb') or 0)) / bf / 733.0, 2) if bf else None}
        if 'evsum' in b['sbs']:                                                        # task 078c: memory pressure over the take (pool evictions, the rebuild
            out['budget']['memory'] = {'evictions_per_frame': pf('evsum'), 'rebuild_attributable_us_per_frame': pf('rbsum'),   # time the frame waited for,
                                       'memory_frac': pf('memf'), 'pressure_no_cost_frac': pf('memok'), 'raises_memory': d('sbs', 'upmem')}   # frames shed for it)
            out['budget']['lever_steps'] = d('sbs', 'gsteps'); out['budget']['bsp_cpu_joins'] = d('sbs', 'bcpu')
    return out


# ------------------------------------------------------------------------------------------------ CLI over burst folders
def load_burst(d):
    fr, j = BS.load_burst(d)
    return fr, j


def burst_args(j, shape):
    """(meta, crop centre in 720p coordinates, weapon mask) from a burst.json"""
    f = j['frames'][0]; h, w = shape[:2]
    x, y = f.get('x', 0), f.get('y', 0); s = 1280.0 / f.get('rw', 1280)
    return j['frames'], ((x + w / 2.0) * s, (y + h / 2.0) * s), BS.weapon_mask(j, h, w)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('dirs', nargs='+'); ap.add_argument('--out'); ap.add_argument('--canaries', action='store_true', help='also the offline canaries per burst')
    a = ap.parse_args(argv)
    res = {}
    for d in a.dirs:
        fr, j = load_burst(d); meta, cc, wm = burst_args(j, fr[0].shape)
        r = run_metrics(fr, meta, cc, wm)
        if a.canaries: r['canaries'] = {k: (v if k == 'spot' else {q: v[q] for q in ('pop_lum', 'ghost_lum', 'pop_events', 'ghost_events')}) for k, v in offline_canaries(fr, meta, cc, wm).items()}
        res[d] = r
        print('%-40s pop %.3f (%d ev)  ghost %.3f (%d ev)  crawl %s' % (d, r['pop_lum'], r['pop_events'], r['ghost_lum'], r['ghost_events'], r.get('crawl_live')))
    if a.out: C.dump(res, a.out)
    return res


if __name__ == '__main__':
    main()
