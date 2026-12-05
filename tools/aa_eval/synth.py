"""aa_eval/synth.py - analytic test scene with a TRUE supersampled reference, for the self-tests (the retired test_aa_eval (#379),
selftest.py). It contains the trap the anti-gaming design must survive (docs/modules/tooling.md): geometric edges (where SS
is the target) AND a high-frequency texture that point sampling aliases and SS smooths (where a blur would move toward
SS, but the target is the no-AA image).
  frame(shift_x, shift_y, w, h, ss, tex_f) -> (noaa, ref): noaa = one sample at each pixel centre, ref = ss x ss box (= 4X SS
  for ss = 2, the console's 4X SUPERSAMPLE; the tests use ss = 4 for a cleaner target). The camera moves by the shift
  (in px), so a step pan is frame(k * d, ...)."""
import numpy as np

DARK, LIGHT, SKY = np.array([0.12, 0.10, 0.09]), np.array([0.85, 0.80, 0.70]), np.array([0.45, 0.60, 0.85])


def _shade(x, y, tex_f=1.0):
    """scene colour at continuous coordinates (arrays). Layers: sky, a ground plane with a near-Nyquist stripe texture,
    three dark polygons (edges at ~3, ~27, ~62 and ~88 degrees), a thin 0.6-px pole."""
    col = np.empty(x.shape + (3,), np.float32)
    col[:] = SKY
    ground = y > 0.42 * 240 + 0.05 * x                                       # a ~3 deg horizon
    tex = 0.5 + 0.35 * np.sin(2 * np.pi * tex_f * (0.43 * x + 0.11 * y)) * np.sin(2 * np.pi * tex_f * 0.37 * y)  # aliases at 1 spp (tex_f 1)
    g = (0.35 + 0.3 * tex)[..., None] * np.array([1.0, 0.95, 0.85])
    col = np.where(ground[..., None], g, col)
    def poly(pts):
        inside = np.ones(x.shape, bool)
        for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
            inside &= (x1 - x0) * (y - y0) - (y1 - y0) * (x - x0) >= 0
        return inside
    for pts, c in (([(40, 60), (150, 118), (95, 200)], DARK),             # edges ~27 / ~62 / ~90
                   ([(200, 40), (310, 46), (304, 190), (196, 180)], LIGHT * 0.9),
                   ([(330, 150), (420, 118), (430, 210)], DARK)):
        col = np.where(poly(pts)[..., None], c, col)
    pole = np.abs(x - (250 + 0.08 * y)) < 0.3
    col = np.where(pole[..., None], np.array([0.95, 0.95, 0.9]), col)
    return col.astype(np.float32)


def frame(sx=0.0, sy=0.0, w=448, h=240, ss=4, tex_f=1.0):
    """tex_f (task 073): the ground texture's frequency scale; 1 = the near-Nyquist trap (default), ~0.3 = a mipmapped-looking texture
    that does not alias (the temporal-metric tests: real textures are mipmapped, the trap would be texture crawl, not SEAM's)"""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    noaa = _shade(xx + 0.5 + sx, yy + 0.5 + sy, tex_f)
    acc = np.zeros((h, w, 3), np.float64)
    for i in range(ss):
        for j in range(ss):
            acc += _shade(xx + (i + 0.5) / ss + sx, yy + (j + 0.5) / ss + sy, tex_f)
    ref = (acc / (ss * ss)).astype(np.float32)
    q = lambda a: (np.round(a * 255) / 255).astype(np.float32)            # 8-bit captures
    return q(noaa), q(ref)
