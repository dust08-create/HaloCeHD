"""aa_eval/common.py - shared pieces of the AA competition harness (docs/modules/tooling.md).

Images are float32 HxWx3 sRGB in [0, 1] (8-bit captures / 255). Luma is the TFAA one (77 / 150 / 28, /255).
Regions (docs/modules/tooling.md, the anti-gaming design):
  E = the geometric edge band: where no-AA and the 4X SS reference differ strongly AT A COHERENT STEP (a luma step in
      the reference whose structure tensor is line-like), dilated by 1 px; or, when a depth capture exists, the depth
      discontinuities. Here moving toward SS is rewarded.
  B = everything else that is valid. Here the target is the no-AA image: any change is penalised, and so is a loss of
      high-frequency energy. Moving toward SS in B is NOT rewarded (reported only, as the texture-aliasing diagnostic).
  invalid = the HUD boxes + pixels that move between repeat captures of the same mode (paused-frame noise) + (motion)
      pixels where the reference itself does not match after the camera warp (moving objects, parallax).
FLIP: flip_evaluator (pip install flip-evaluator, NVIDIA FLIP 1.x, LDR); missing -> fallback (1 - SSIM map) with the
metric name changed to 'ssim_err' so the two are never mixed in one table."""
import json, os, sys
import numpy as np

try:
    import cv2
except ImportError:                                    # pragma: no cover
    cv2 = None
try:
    import flip_evaluator as _flip
except ImportError:                                    # pragma: no cover
    _flip = None

W720, H720 = 1280, 720
PPD = 67.0                                             # FLIP pixels per degree (default; ~ a 40" TV at 2.4 m for 720p)

# HUD boxes at 1280x720 (x0, y0, x1, y1), drawn after the post-AA hook and resampled differently under SS: never scored.
HUD_720 = [(88, 48, 222, 108),       # ammo / grenades, top left
           (1046, 48, 1184, 92),     # shield bar, top right
           (82, 570, 196, 676),      # motion sensor + range
           (600, 318, 680, 402)]     # crosshair


def load(path):
    """PNG / BMP capture -> float32 HxWx3 in [0, 1] (alpha dropped)"""
    from PIL import Image
    im = Image.open(path).convert('RGB')
    return np.asarray(im, dtype=np.float32) / 255.0


def save(path, img):
    from PIL import Image
    Image.fromarray(np.clip(img * 255.0 + 0.5, 0, 255).astype(np.uint8)).save(path)


def luma(img):
    return (img[..., 0] * 77 + img[..., 1] * 150 + img[..., 2] * 28) / 255.0


def hud_mask(shape, boxes=None, scale=None):
    """True = HUD (excluded). boxes in 720p coordinates, scaled to the image size"""
    h, w = shape[:2]; m = np.zeros((h, w), bool)
    sx, sy = (w / W720, h / H720) if scale is None else (scale, scale)
    for x0, y0, x1, y1 in (HUD_720 if boxes is None else boxes):
        m[int(y0 * sy):int(np.ceil(y1 * sy)), int(x0 * sx):int(np.ceil(x1 * sx))] = True
    return m


def dilate(m, r=1):
    if r <= 0: return m.copy()
    k = np.ones((2 * r + 1, 2 * r + 1), np.uint8)
    return cv2.dilate(m.astype(np.uint8), k) > 0


def noise_mask(repeats, thr=2.0 / 255, r=2):
    """pixels that change between repeat captures of the same mode / frame (paused-scene animation): True = noisy"""
    m = np.zeros(repeats[0].shape[:2], bool)
    for a in repeats[1:]:
        m |= np.abs(a - repeats[0]).max(axis=2) > thr
    return dilate(m, r)


def _sobel(y):
    gx = cv2.Sobel(y, cv2.CV_32F, 1, 0, ksize=3) / 8.0
    gy = cv2.Sobel(y, cv2.CV_32F, 0, 1, ksize=3) / 8.0
    return gx, gy


def coherence(y, sigma=1.5):
    """structure-tensor coherence ((l1 - l2) / (l1 + l2)) in [0, 1]: 1 = a straight edge, ~0 = isotropic texture / noise"""
    gx, gy = _sobel(y)
    jxx = cv2.GaussianBlur(gx * gx, (0, 0), sigma); jyy = cv2.GaussianBlur(gy * gy, (0, 0), sigma)
    jxy = cv2.GaussianBlur(gx * gy, (0, 0), sigma)
    tr = jxx + jyy; d = np.sqrt((jxx - jyy) ** 2 + 4 * jxy ** 2)
    return np.where(tr > 1e-8, d / np.maximum(tr, 1e-8), 0.0).astype(np.float32)


def edge_band(noaa, ref, depth=None, diff_thr=0.06, grad_thr=0.05, coh_thr=0.55, r=1, valid=None):
    """region E (see module doc). depth: optional HxW float (a depth capture): its discontinuities replace the
    luma / coherence test (then texture detail can never enter E)."""
    yn, yr = luma(noaa), luma(ref)
    if depth is not None:
        gx, gy = _sobel(depth.astype(np.float32))
        core = np.hypot(gx, gy) > 0.002
    else:
        gx, gy = _sobel(yr)
        step = np.hypot(gx, gy) > grad_thr
        differ = dilate(np.abs(yn - yr) > diff_thr, 1)
        core = step & differ & (coherence(yr) > coh_thr)
    e = dilate(core, r)
    if valid is not None: e &= valid
    return e


def hf_energy(y, m):
    """high-frequency energy: mean |Laplacian| over mask m (L1: a squared measure is dominated by the few highest-contrast
    pixels, so one softened stair outside E would outweigh a blur of every texture)"""
    lap = cv2.Laplacian(y.astype(np.float32), cv2.CV_32F, ksize=1)
    return float(np.abs(lap[m]).mean()) if m.any() else 0.0


def flip_map(ref, test):
    """per-pixel perceptual error map in [0, 1] and the metric's name"""
    if _flip is not None:
        e, _, _ = _flip.evaluate(np.ascontiguousarray(ref, np.float32), np.ascontiguousarray(test, np.float32), 'LDR',
                                 applyMagma=False, computeMeanError=False, parameters={'ppd': PPD})
        e = np.asarray(e, np.float32)
        return (e[..., 0] if e.ndim == 3 else e), 'flip'
    from skimage.metrics import structural_similarity
    _, s = structural_similarity(luma(ref), luma(test), data_range=1.0, full=True, gaussian_weights=True, sigma=1.5)
    return np.clip(1.0 - s, 0, 1).astype(np.float32), 'ssim_err'


def mmean(a, m):
    return float(a[m].mean()) if m.any() else float('nan')


# ---- task 031: SEAM's own pixels (the debug mask capture, seam_dbg 1: its lines in solid magenta, no blend, plan 5.6) ----
SEAM_MAGENTA = (1.0, 0.0, 1.0)


def magenta(im, tol=0.12):
    """SEAM's debug-mask colour: |rgb - (1, 0, 1)| < tol per channel (seam_mask; task 099 temporal.mask_metrics)"""
    return (np.abs(im[..., :3] - np.array(SEAM_MAGENTA, np.float32)) < tol).all(axis=2)


def seam_mask(mask_img, noaa, tol=0.12):
    """the pixels SEAM's lines touch: magenta (|rgb - (1, 0, 1)| < tol per channel) in the mask capture and not magenta in the no-AA
    capture of the same frame (a magenta scene pixel is not SEAM's)"""
    return magenta(mask_img, tol) & ~magenta(noaa, tol)


def missed_edges(reference, lines, radius=1, origin=(0, 0), top=10):
    """Coverage of the UNDILATED edge_band (r=0), independent of line colour/contrast.

    lines is a decoded same-frame seam_mask, never an appearance difference. The
    square radius-1 neighbourhood accepts rasterisation offsets, including diagonals.
    Counts are pixels in the reference set, not connected edges or dilated-band area.
    Debug magenta carries no silhouette/crease/alpha labels: report regions only.
    Bboxes are [x, y, width, height] in screen coordinates (origin locates a crop).
    """
    reference = np.asarray(reference, bool); lines = np.asarray(lines, bool)
    if reference.shape != lines.shape: raise ValueError('edge / line mask shape mismatch')
    missed = reference & ~dilate(lines, radius)
    def counts(r, m):
        n, k = int(r.sum()), int(m.sum())
        return {'ref_px': n, 'missed_px': k, 'missed_frac': k / n if n else None}
    out = counts(reference, missed)
    out.update(radius_px=radius, line_px=int(lines.sum()), regions={})
    h, w = reference.shape
    for j, row in enumerate(('top', 'middle', 'bottom')):
        for i, col in enumerate(('left', 'centre', 'right')):
            sl = np.s_[j * h // 3:(j + 1) * h // 3, i * w // 3:(i + 1) * w // 3]
            out['regions'][row + '_' + col] = counts(reference[sl], missed[sl])
    n, _, stats, _ = cv2.connectedComponentsWithStats(missed.astype(np.uint8), connectivity=8)
    order = sorted(range(1, n), key=lambda k: (-int(stats[k, 4]), int(stats[k, 1]), int(stats[k, 0])))[:top]
    out['clusters'] = [{'bbox': [int(stats[k, 0]) + origin[0], int(stats[k, 1]) + origin[1],
                                 int(stats[k, 2]), int(stats[k, 3])], 'px': int(stats[k, 4])} for k in order]
    return out, missed


def missed_summary(samples):
    """Sum frame pixel-observations (crawl); retain the largest per-frame clusters."""
    def counts(items):
        n = sum(x['ref_px'] for x in items); k = sum(x['missed_px'] for x in items)
        return {'ref_px': n, 'missed_px': k, 'missed_frac': k / n if n else None}
    out = counts(samples)
    out.update(frames=len(samples), radius_px=1,
               regions={k: counts([s['regions'][k] for s in samples]) for k in samples[0]['regions']} if samples else {},
               clusters=sorted([c for s in samples for c in s['clusters']], key=lambda c: -c['px'])[:10])
    return out


def missed_canary(entries, canary='canary_missed'):
    """Fail closed: a persistent forced-drop config must miss more than ref_full."""
    a = (entries.get('ref_full') or {}).get('missed_edges') or {}
    b = (entries.get(canary) or {}).get('missed_edges') or {}
    complete = bool(a.get('ref_px') and a.get('ref_px') == b.get('ref_px'))
    return {'valid': bool(complete and b['missed_px'] > a['missed_px']),
            'ref_full_px': a.get('missed_px'), 'canary_px': b.get('missed_px'),
            'reference_px': a.get('ref_px'), 'canary': canary}


def missed_overlay(frame, missed):
    out = frame.copy(); out[missed] = (1.0, 0.0, 0.0)
    return out


# ---- calibration canaries (docs/modules/tooling.md): always scored alongside the real entries ----
def blur3(img):
    return cv2.blur(img, (3, 3), borderType=cv2.BORDER_REPLICATE)


def gauss(img, sigma=1.0):
    return cv2.GaussianBlur(img, (0, 0), sigma, borderType=cv2.BORDER_REPLICATE)


def ideal_edge_fix(noaa, ref, band):
    """the ideal edge-only fix: SS pixels inside E, no-AA everywhere else"""
    out = noaa.copy(); out[band] = ref[band]; return out


def canaries(noaa, ref, band):
    return {'canary_noaa': noaa, 'canary_blur3': blur3(noaa), 'canary_gauss1': gauss(noaa, 1.0),
            'canary_ideal': ideal_edge_fix(noaa, ref, band)}


# ---- the console's 4X SS phase (docs/modules/tooling.md, r0.2) ----
# The 4X SS front buffer (ini 7, the 2560x1440 surface box-resolved to 720) is offset from the no-AA frame by a
# quarter pixel up-left: ss4(x) ~ noaa(x + 0.25, y + 0.25) (half a texel of the 2x surface). Measured by ECC on the
# aa-r0 static frames of all four scenes: x 0.25..0.28, y 0.21..0.26, a pure translation (affine: the same at every
# corner). A post-AA works on the no-AA frame and cannot (must not) move the image, so the reference is moved back
# onto the no-AA grid before any scoring. Lanczos-4: the least softening of the reference (ringing <= ~0.03 luma at
# the hardest steps).
SS_PHASE = (0.25, 0.25)


def parse_shift(s):
    """--ref-shift: 'hw' (SS_PHASE), 'none', 'auto' (ECC-measured per frame) or 'DX,DY' px"""
    if s in (None, 'none', '0'): return None
    if s == 'hw': return SS_PHASE
    if s == 'auto': return 'auto'
    dx, dy = (float(v) for v in s.split(',')); return (dx, dy)


def measure_shift(ref, noaa, valid=None):
    """ECC translation (dx, dy): ref(x - dx) ~ noaa(x), i.e. the phase offset of ref relative to no-AA (SS_PHASE on HW)"""
    m = (np.ones(ref.shape[:2], bool) if valid is None else valid).astype(np.uint8)
    w = np.eye(2, 3, dtype=np.float32)
    try:
        _, w = cv2.findTransformECC(luma(noaa).astype(np.float32), luma(ref).astype(np.float32), w, cv2.MOTION_TRANSLATION,
                                    (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 300, 1e-7), m, 5)
    except cv2.error:
        return None
    return (-float(w[0, 2]), -float(w[1, 2]))


def align_ref(ref, shift):
    """move the reference by +shift px (out(x) = ref(x - shift)) onto the no-AA pixel grid; shift None = unchanged"""
    if shift is None: return ref
    M = np.float32([[1, 0, -shift[0]], [0, 1, -shift[1]]])
    return np.clip(cv2.warpAffine(ref, M, (ref.shape[1], ref.shape[0]), flags=cv2.INTER_LANCZOS4 | cv2.WARP_INVERSE_MAP,
                                  borderMode=cv2.BORDER_REPLICATE), 0, 1).astype(np.float32)


# ---- camera warp between steps (motion) ----
def estimate_warp(src, dst, init=None, mode='homography', iters=200):
    """3x3 H with dst(x) ~ src(H x) (ECC on luma, from the 4X SS reference frames); None if it does not converge"""
    a, b = luma(src).astype(np.float32), luma(dst).astype(np.float32)
    mm = {'translation': cv2.MOTION_TRANSLATION, 'affine': cv2.MOTION_AFFINE, 'homography': cv2.MOTION_HOMOGRAPHY}[mode]
    w = np.eye(3, dtype=np.float32) if mode == 'homography' else np.eye(2, 3, dtype=np.float32)
    if init is not None: w = (np.asarray(init, np.float32) if mode == 'homography' else np.asarray(init, np.float32)[:2])
    try:
        _, w = cv2.findTransformECC(b, a, w, mm, (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, iters, 1e-6), None, 5)
    except cv2.error:
        return None
    if w.shape[0] == 2: w = np.vstack([w, [0, 0, 1]])
    return w.astype(np.float64)


def shift_at(H, x, y):
    """the displacement H (x, y) - (x, y) in px"""
    p = np.asarray(H, np.float64) @ np.array([x, y, 1.0]); return p[:2] / p[2] - np.array([x, y], np.float64)


def camera_warp(src, dst, valid=None, pred=None, tiles=(8, 5), tol=0.15, pred_tol=0.3, min_tiles=3, tex_thr=0.006, max_resid=0.05,
                sigma=1.0, min_iso=0.1):
    """robust camera warp for a step pan: 3x3 H with dst(x) ~ src(H x), fitted ONLY on the content that follows the
    camera (docs/modules/tooling.md, r0.2). Whole-frame ECC is pulled off by screen-locked content that does not follow the
    camera: the first-person weapon (its draw animation and its sway with look input) and moving AI.
      1. ECC translation per tile (tiles[0] x tiles[1] grid; textured tiles only, valid pixels only; a tile whose
         gradient structure tensor has lambda_min < min_iso lambda_max holds one straight edge and is skipped: its
         along-edge shift is unconstrained, the aperture problem; fitted on a sigma low-passed copy);
      2. consensus: the largest cluster of tiles whose translation minus the predicted one (pred carries the perspective)
         agrees within tol px; only clusters within pred_tol of the prediction count;
      3. final H = the prediction (pure rotation: it carries the perspective) composed with the median correction of the
         inlier tiles.
    pred: the predicted H (yaw / pitch readback). Without it (synthetic scenes) this is the r0 whole-frame ECC: the tile
    consensus needs the prediction to pick the camera's cluster, and on a sparse scene single-edge tiles and aliased
    texture tiles outvote the true shift. Returns (H or None, info). H is None when fewer than
    min_tiles tiles agree (or none agrees with pred), or the inlier residual RMS exceeds max_resid luma: the pair must
    be rejected and reported, never scored."""
    a0, b0 = luma(src).astype(np.float32), luma(dst).astype(np.float32)
    h, w = a0.shape
    valid = np.ones((h, w), bool) if valid is None else valid
    if pred is None:                                   # no yaw / pitch readback: the r0 whole-frame ECC (synthetic scenes)
        H = estimate_warp(src, dst, mode='homography')
        if H is None: H = estimate_warp(src, dst, mode='translation')
        info = {'model': 'whole-frame ECC (no yaw / pitch prediction: screen-locked content can pull it)'}
        if H is None: info['reject'] = 'ECC did not converge'; return None, info
        info['centre_shift'] = [round(float(v), 3) for v in shift_at(H, w / 2.0, h / 2.0)]
        return H, info
    gx, gy = _sobel(b0); tex = np.hypot(gx, gy)
    # tile fits on a low-passed copy: near-Nyquist texture aliases even in the reference, and its apparent motion is not
    # the camera's
    a, b = (cv2.GaussianBlur(a0, (0, 0), sigma), cv2.GaussianBlur(b0, (0, 0), sigma)) if sigma > 0 else (a0, b0)
    pred = np.asarray(pred, np.float64)
    crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 100, 1e-5)
    res = []                                           # (translation, tile slice, cc, predicted translation)
    th, tw = h // tiles[1], w // tiles[0]
    for j in range(tiles[1]):
        for i in range(tiles[0]):
            sl = (slice(j * th, (j + 1) * th), slice(i * tw, (i + 1) * tw))
            m = valid[sl]
            if m.mean() < 0.5 or tex[sl][m].mean() < tex_thr: continue
            jxx, jyy, jxy = (float((g[sl][m]).mean()) for g in (gx * gx, gy * gy, gx * gy))
            l1, l2 = np.linalg.eigvalsh(np.array([[jxx, jxy], [jxy, jyy]]))
            if l1 < min_iso * l2: continue                 # one straight edge: the aperture problem, no 2-D shift
            w0 = np.eye(2, 3, dtype=np.float32)
            tp = shift_at(pred, (i + 0.5) * tw, (j + 0.5) * th); w0[:, 2] = tp
            try:
                cc, w1 = cv2.findTransformECC(b[sl], a[sl], w0, cv2.MOTION_TRANSLATION, crit, m.astype(np.uint8), 5)
            except cv2.error:
                continue
            t = w1[:, 2].astype(np.float64)
            if cc > 0.9 and np.abs(t).max() < 4: res.append((t, sl, float(cc), tp))
    info = {'tiles_textured': len(res), 'pred_shift': [round(float(v), 3) for v in shift_at(pred, w / 2.0, h / 2.0)]}
    # residual of each tile against the prediction (the prediction carries the perspective: edges move ~1.5x the centre)
    rr = [t - tp for t, _, _, tp in res]
    best = []
    for r0 in rr:
        if np.hypot(*r0) > pred_tol: continue
        grp = [i for i, r in enumerate(rr) if np.hypot(*(r - r0)) <= tol]
        if len(grp) > len(best): best = grp
    info['tiles_inlier'] = len(best)
    if len(best) < min_tiles:
        info['reject'] = 'no camera consensus: %d of %d textured tiles agree with the yaw / pitch prediction' % (len(best), len(res))
        return None, info
    rc_ = np.median(np.array([rr[i] for i in best]), axis=0)
    inl = np.zeros((h, w), bool)
    for i in best: inl[res[i][1]] = True
    inl &= valid
    # final H: the prediction's shape (a pure rotation carries the perspective: the side edges move ~1.5x the centre)
    # composed with the consensus translation. A free homography or a whole-mask ECC refinement over a few tiles was
    # tried (r0.2): it drifts by up to 0.1 px between identical steps and does not lower the residual.
    H = pred @ np.array([[1, 0, rc_[0]], [0, 1, rc_[1]], [0, 0, 1.0]])
    info['model'] = 'prediction + consensus translation'
    info['centre_shift'] = [round(float(v), 3) for v in shift_at(H, w / 2.0, h / 2.0)]
    info['consensus_correction'] = [round(float(v), 3) for v in rc_]
    d = np.abs(luma(warp(src, H)) - b0)[inl & (tex > tex_thr)]
    info['inlier_resid_rms'] = round(float(np.sqrt((d ** 2).mean())), 5) if d.size else None
    if info['inlier_resid_rms'] is None or info['inlier_resid_rms'] > max_resid:
        info['reject'] = 'inlier residual %s > %.3f luma' % (info['inlier_resid_rms'], max_resid)
        return None, info
    return H, info


def warp(img, H):
    """img resampled so that out(x) = img(H x) (cubic, border replicated)"""
    h, w = img.shape[:2]
    return cv2.warpPerspective(img, np.asarray(H, np.float64), (w, h), flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
                               borderMode=cv2.BORDER_REPLICATE)


def yaw_pitch_homography(dyaw, dpitch, w=W720, h=H720, fov_rad=1.22173):
    """pure camera rotation (Halo: rx > 0 turns right, yaw falls; pitch + = up) as an image homography: the yaw / pitch
    prediction of a step (crawl.py: inv() of it maps step k+1 onto step k). fov_rad = the observer fov (70 deg, horizontal
    at 4:3); the render camera's vfov = 2 atan(0.6375 tan(fov / 2)) (docs/modules/culler.md), square pixels,
    so f = (h / 2) / (0.6375 tan(fov / 2)) = 806 px at 720 (hfov ~77 deg). A yaw step moves the centre by f * dyaw px
    and the side edges ~1.5x that. r0.2, checked on the aa-r0 HW steps (yaw -0.000467, pitch +0.000233): predicted
    centre (-0.38, +0.19) px, edge columns ~-0.55; the world tiles' ECC gives centre ~-0.34, edges ~-0.49, y +0.17..0.20.
    r0 assumed a 70 deg hfov (0.43 px) and had the pitch sign inverted (predicted the y shift as -0.21)."""
    f = (h / 2.0) / (0.6375 * np.tan(fov_rad / 2.0))
    K = np.array([[f, 0, w / 2.0], [0, f, h / 2.0], [0, 0, 1]])
    cy, sy, cp, sp = np.cos(dyaw), np.sin(dyaw), np.cos(dpitch), np.sin(dpitch)
    Ry = np.array([[cy, 0, -sy], [0, 1, 0], [sy, 0, cy]]); Rp = np.array([[1, 0, 0], [0, cp, -sp], [0, sp, cp]])
    return K @ Ry @ Rp @ np.linalg.inv(K)


def dump(obj, path=None):
    s = json.dumps(obj, indent=1, sort_keys=False, default=lambda o: float(o) if isinstance(o, np.floating) else str(o))
    if path:
        with open(path, 'w') as f: f.write(s + '\n')
    return s
