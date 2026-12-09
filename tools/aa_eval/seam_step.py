#!/usr/bin/env python3
"""seam_step.py - task 071: the SEAM blend pass on ONE straight silhouette, analytically (no console, no emulator).

Model (src/seam.c): a 1-px line along the edge; NV2A evaluates its texcoords at the perpendicular foot of the pixel centre (C2, HW
session 2026-11-01 S3); t0 = the 64 x 64 wrapped LUT (se_lutfill: d = |e|^2 / e_minor, alpha = w = 0.5 - |d|, beta = side), t1 / t2 =
scene taps +-1 px along the minor axis from the foot (point sampled), rgb = t1 beta + t2 (1 - beta), SRCALPHA / INVSRCALPHA.
Scene: structure (S) above the edge, sky (K) below, aliased by pixel centre. Reference: exact area coverage.

What it shows (python3 tools/aa_eval/seam_step.py):
  - raster rule: D3D diamond exit (one pixel per column) vs a perpendicular width-1 rectangle (what C2 attributes imply: extra pixels
    at the line's row changes). The LUT gives the extra pixels alpha 0: the rule is NOT the step error.
  - the step error: the line is not exactly on the rasterised triangle edge (1/16 px vertex snapping of a differently computed clip
    position, the measured LUT index error 0.039 px, S4's 0.035 px phase). A pixel whose centre is within that offset of the edge
    (d ~ 0: exactly where the aliased staircase steps and w is at its maximum 0.5) gets the WRONG SIDE from the hard LUT: it blends
    with its own side's neighbour = stays unblended, an isolated pixel 0.5 x contrast off, once per staircase step.
  - LUT mode 1 (telem: the old `hw.py seam set mode=sigma v=-0.15` (archived in #634 S9), a NEGATIVE sigma; se_lutfill): beta = Phi(d / sigma), alpha = w / max(beta, 1 - beta): the weight on the
    across-edge neighbour stays w whichever side the LUT believes near d = 0 (the rest goes to the own-side neighbour instead of the
    pixel itself). Same fetches, same shader: only the LUT's content changes.
"""
import math, sys

N = 64


def phi(x): return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


BAND = 0.08        # BUG-041 / task 101: se_lutfill's SE_BAND (px): the side-blind band of the default LUT


def lut(mode, sigma, band=0.0):
    """(alpha, beta) per texel [j minor][i major], as se_lutfill writes them (8-bit). mode 2 (BUG-041, the default since task 101):
    the hard LUT outside |d| < band; inside it beta = 1/2, alpha = min(1, 2 w), so the across-edge neighbour gets weight w whichever
    side the (misaligned) line believes."""
    L = [[None] * N for _ in range(N)]
    for j in range(N):
        for i in range(N):
            em = (2 * j + 1 - N) / 128.0; eM = (2 * i + 1 - N) / 128.0
            d = (em * em + eM * eM) / em; w = 0.5 - abs(d)
            be = phi(d / sigma) if sigma > 0 else 0.5 if mode == 2 and abs(d) < band else (1.0 if d > 0 else 0.0)
            if (mode == 1 or be == 0.5) and w > 0: w = min(1.0, w / max(be, 1.0 - be))
            L[j][i] = (int(max(w, 0.0) * 255 + 0.5) / 255.0, int(be * 255 + 0.5) / 255.0)
    return L


def lut_texels(tx):
    """the model's L from 4096 swizzled A8R8G8B8 LUT words as the console / emulator holds them (A = beta, B = alpha)"""
    swz = lambda i, j: sum(((i >> b) & 1) << (2 * b) | ((j >> b) & 1) << (2 * b + 1) for b in range(6))
    return [[((tx[swz(i, j)] & 0xFF) / 255.0, (tx[swz(i, j)] >> 24) / 255.0) for i in range(N)] for j in range(N)]


# ---- BUG-041 (task 101): periodic error along slanted edges vs a supersampled reference ---------------------------------------
SLOPES = (0.03, 0.11, 0.2, 0.37, 0.5, 0.71, 0.93)
OFFS = (0.0, 0.02, -0.02, 0.04, -0.04, 0.06, -0.06)       # line vs rasterised edge: the HW floor (028d / S4: 0.02-0.06 px, two-sided)


def run_ss(m, phase, off, L, tex=0.0, cols=240, ss=8, seed=1):
    """One edge y = m x + phase, structure (S) above, sky (K) below, each with a per-pixel texture of amplitude tex; the aliased frame
    takes the colour of whichever surface covers the pixel centre; the line (C2 attribute, rectangle rule) is at y + off. Returns
    per blended-or-reference-mixed pixel (x, d_true, error, seam-off error) against an ss x ss supersampled reference."""
    import random
    rnd = random.Random(seed); T = {}
    def tx(x, y, s):
        k = (x, y, s)
        if k not in T: T[k] = (rnd.random() - 0.5) * tex
        return T[k]
    S, K = 0.4, 1.0
    up = lambda x, y, px, py: py < m * px + phase                        # structure covers the point
    frame = lambda x, y: S + tx(x, y, 0) if up(x, y, x + 0.5, y + 0.5) else K + tx(x, y, 1)
    sub = [(k + 0.5) / ss for k in range(ss)]
    nrm = math.sqrt(1.0 + m * m); out = []
    for x in range(cols):
        yt = m * (x + 0.5) + phase; yl = yt + off
        for y in range(int(math.floor(yt)) - 2, int(math.floor(yt)) + 3):
            cov = sum(up(x, y, x + a, y + b) for a in sub for b in sub) / float(ss * ss)
            ref = cov * (S + tx(x, y, 0)) + (1.0 - cov) * (K + tx(x, y, 1))
            c = c0 = frame(x, y)
            d = yl - (y + 0.5)
            if abs(d) / nrm < 0.5:                                          # a line fragment
                em = d / (1.0 + m * m); eM = -m * em
                a, be = L[int(math.floor(((em + 0.5) % 1.0) * N)) % N][int(math.floor(((eM + 0.5) % 1.0) * N)) % N]
                t1 = frame(x, int(math.floor(y + 0.5 + em + 1.0))); t2 = frame(x, int(math.floor(y + 0.5 + em - 1.0)))
                c = c * (1.0 - a) + a * (t1 * be + t2 * (1.0 - be))
            if 0.0 < cov < 1.0 or c != c0: out.append((x, yt - (y + 0.5), abs(c - ref) / (K - S), abs(c0 - ref) / (K - S)))
    return out


def periodic(L, tex=0.0, offs=OFFS, slopes=SLOPES, phases=(0.0, 0.29)):
    """The BUG-041 metric over slopes x offsets x phases: 'step' = pixels whose centre is within 0.1 px of the true edge (one per
    staircase step: where the aliased staircase steps and the blend weight peaks), 'other' = the rest of the edge pixels.
    Returns dict: step_mean / other_mean (mean |error| / contrast), excess = step_mean - other_mean (the step-periodic residue),
    outl = pixels > 0.25 x contrast per 100 staircase steps, max, rms, off_rms (SEAM off, the same pixels)."""
    st, ot, allv, offv, outl, steps = [], [], [], [], 0, 0
    for m in slopes:
        for ph in phases:
            for o in offs:
                r = run_ss(m, ph, o, L, tex=tex)
                steps += max(1, int(m * 240))
                for x, dt, e, e0 in r:
                    (st if abs(dt) < 0.1 else ot).append(e); allv.append(e); offv.append(e0); outl += e > 0.25
    mean = lambda v: sum(v) / max(1, len(v))
    return dict(step_mean=mean(st), other_mean=mean(ot), excess=mean(st) - mean(ot), outl=100.0 * outl / steps, max=max(allv),
                rms=math.sqrt(mean([e * e for e in allv])), off_rms=math.sqrt(mean([e * e for e in offv])))


def study():
    """the BUG-041 table: LUT variants on a flat two-colour edge and on a textured one (tex 0.3: the blur cost)"""
    rows = []
    for name, L in (('hard (pre-101 default)', lut(0, 0.0)), ('071 mode 1 sigma 0.15', lut(1, 0.15)),
                    ('band 0.04', lut(2, 0.0, 0.04)), ('band 0.0625', lut(2, 0.0, 0.0625)), ('band 0.08 (101 default)', lut(2, 0.0, BAND))):
        rows.append((name, periodic(L), periodic(L, tex=0.3)))
    return rows


def run(m, phase, off, rule, L, S=0.4, K=1.0, cols=400, holes=False, twice=False):
    """edge y = m x + phase (structure above: y smaller); the line is drawn at y + off. Returns (max |error|, rms, outliers) over the
    blended pixels, error against exact coverage (m small: the column's box filter)."""
    errs = []
    scene = lambda x, y: S if (y + 0.5) < m * (x + 0.5) + phase else K      # pixel (x, y), centre (x + .5, y + .5)
    nrm = math.sqrt(1.0 + m * m)
    for x in range(cols):
        yl = m * (x + 0.5) + phase + off                                    # the line at the column centre
        for y in (math.floor(yl) - 1, math.floor(yl), math.floor(yl) + 1):
            d = yl - (y + 0.5)                                              # minor-axis distance, pixel centre -> line
            if not (abs(d) < 0.5 if rule == 'diamond' else abs(d) / nrm < 0.5): continue
            em = d / (1.0 + m * m); eM = -m * em                            # C2: the perpendicular foot minus the centre
            a, be = L[int(math.floor(((em + 0.5) % 1.0) * N)) % N][int(math.floor(((eM + 0.5) % 1.0) * N)) % N]
            py = y + 0.5 + em; px = x + 0.5 + eM
            t1 = scene(math.floor(px), math.floor(py + 1.0)); t2 = scene(math.floor(px), math.floor(py - 1.0))
            c = scene(x, y)
            for _ in range(0 if holes and c == S else 2 if twice else 1): c = c * (1.0 - a) + a * (t1 * be + t2 * (1.0 - be))   # (holes: the structure-side fragments fail the depth test)
            dt = (m * (x + 0.5) + phase) - (y + 0.5)                        # the TRUE edge
            cov = min(1.0, max(0.0, 0.5 + dt))                              # structure's share of the pixel
            errs.append(abs(c - (S * cov + K * (1.0 - cov))))
    n = len(errs) or 1
    return max(errs or [0]), math.sqrt(sum(e * e for e in errs) / n), sum(e > 0.2 * abs(K - S) for e in errs)


def table():
    rows = []
    for name, kw, lm in (('hard LUT, line on the edge, diamond', dict(off=0.0, rule='diamond'), (0, 0.0)),
                         ('hard LUT, line on the edge, rectangle', dict(off=0.0, rule='rect'), (0, 0.0)),
                         ('hard LUT, line 0.04 px off', dict(off=0.04, rule='rect'), (0, 0.0)),
                         ('hard LUT, line -0.04 px off', dict(off=-0.04, rule='rect'), (0, 0.0)),
                         ('hard LUT, structure side fails depth', dict(off=0.0, rule='rect', holes=True), (0, 0.0)),
                         ('hard LUT, edge drawn twice', dict(off=0.0, rule='rect', twice=True), (0, 0.0)),
                         ('soft LUT sigma 0.08 (mode 0), 0.04 off', dict(off=0.04, rule='rect'), (0, 0.08)),
                         ('mode 1 sigma 0.08, line on the edge', dict(off=0.0, rule='rect'), (1, 0.08)),
                         ('mode 1 sigma 0.08, 0.04 off', dict(off=0.04, rule='rect'), (1, 0.08)),
                         ('mode 1 sigma 0.15, 0.04 off', dict(off=0.04, rule='rect'), (1, 0.15))):
        L = lut(*lm); mx = rms = 0.0; out = 0
        for m in (0.03, 0.11, 0.37, 0.71):
            for ph in (0.0, 0.13, 0.31):
                a, b, c = run(m, ph, L=L, **kw); mx = max(mx, a); rms = max(rms, b); out += c
        rows.append((name, mx / 0.6, rms / 0.6, out))
    return rows


if __name__ == '__main__':
    print('%-42s %9s %9s %s' % ('case (errors / contrast)', 'max', 'rms', 'pixels > 0.2 (12 edges x 400 columns)'))
    for r in table(): print('%-42s %9.3f %9.3f %d' % r)
    sys.exit(0)
