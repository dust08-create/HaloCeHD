#!/usr/bin/env python3
"""g0_register.py - flint G0 (round 2 screening item 2): does the culler's occ_zb + the camera POSITION register a walk / strafe
better than keel's rotation-only H? Offline, on no-AA bursts taken with the old `hw.py burst arm ... --src hook+g0` (archived in #634 S9).

  python3 tools/aa_eval/g0_register.py ROOT [--out g0.json] [--min-shift 0.12]

ROOT holds one folder per burst, SCENARIO_VARIANT_REP (walk_noaa_1, strafe_noaa_2, pan_slow_noaa_1 ...; old hw.py burst fetch folders:
burst.json + hNN.raw + gNN.raw). gNN.raw (src/dev/burst.c header comment): 40 u32 (0 magic 'G0D1', 1 header words, 2/3 occ W/H, 4 present,
5 occ window id, 6 occ frame, 7 occ valid, 8..10 camera position, 11..13 forward, 14..16 up, 17..31 the eye + 4 frustum corners at 100
units, 32..35 tx0 ty1 sxk syk, 36 QK, 37/38 region W/H, 39 0), then occ_zb 256 x 144 u16 (q = QK / z, larger = nearer, 0 = no occluder).

Per pair (i, i+1), frame i is warped onto frame i+1 two ways, both exactly as the reference grid implementation builds flint's P3 grid (33 x 19 vertices at
40 px; (s, t, q) per vertex, interpolated linearly across the cell, texel = (s / q, t / q)):
  rot : every vertex at infinity (rotation only: keel's H, and flint_rotH on the console)
  grid: per-vertex view depth z = QK / (max q over the cells ci-2..ci+1 x cj-2..cj+1 of 8 x 8 occ texels; 0 = open: infinity),
        z >= 0.05, the point  P_cur + z * ray  seen from the previous camera (translation included)
The edge-band statistic is burstscore's: R = warp(Y_i) - Y_{i+1}, high-passed (minus a sigma 3 blur); band = geometric edges of
Y_{i+1} (gradient > 0.05, coherence > 0.55, dilated 1), valid = inside the crop, 10 px margin, both warps inside the crop, and not
moving content (|R| > 0.15 luma under BOTH warps, dilated 2: a real mover is misregistered by either, parallax only by rot).
Per burst: crawl_rot, crawl_grid (RMS pooled over the pairs), ratio = crawl_grid / crawl_rot, mean_shift_px = the mean
history displacement the grid applies in the edge band (--min-shift skips pairs below it: a still pair proves nothing). Per scenario: the median ratio of the
takes against the screening kills: walk 0.75, strafe 0.60 (kill flint if the median ratio EXCEEDS it), slow pan 1.05 (not worse).
Limits: the hook source is post-AA, so take no-AA bursts (variant noaa); the crop is the centre of the frame, vertices outside it
only enter through the maps; pairs whose Presents are not `stride` apart are skipped (the history would not be the previous frame)."""
import argparse, glob, json, os, struct, sys
import numpy as np, cv2
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C

OW, OH = 256, 144
GX, GY = 32, 18                      # occ cells (8 x 8 texels) per axis
PITCH = 40.0                         # grid pitch in pixels
ZN = 0.05                            # near limit of the culler (src/occ.c)
T_MOVE = 0.15
MARGIN = 10
KILL = {'walk': 0.75, 'strafe': 0.60, 'pan_slow': 1.05}
HDR_WORDS = 40


def read_g0(path):
    """gNN.raw -> dict(pos, fwd, up, fr (5 x 3), tmap (tx0, ty1, sxk, syk), qk, W, H, valid, present, occ (144 x 256 u16))"""
    with open(path, 'rb') as fh: b = fh.read()
    if len(b) != HDR_WORDS * 4 + OW * OH * 2: raise ValueError('%s: %d bytes, not a G0 file' % (path, len(b)))
    u = struct.unpack('<%dI' % HDR_WORDS, b[:HDR_WORDS * 4])
    if u[0] != 0x31443047 or u[1] != HDR_WORDS or (u[2], u[3]) != (OW, OH): raise ValueError('%s: bad G0 header %s' % (path, [hex(x) for x in u[:4]]))
    f = lambda a, n: struct.unpack('<%df' % n, struct.pack('<%dI' % n, *u[a:a + n]))
    return dict(present=u[4], win=u[5], frame=u[6], valid=u[7], pos=f(8, 3), fwd=f(11, 3), up=f(14, 3), fr=np.array(f(17, 15)).reshape(5, 3),
                tmap=f(32, 4), qk=f(36, 1)[0], W=u[37], H=u[38], occ=np.frombuffer(b[HDR_WORDS * 4:], '<u2').reshape(OH, OW).copy())


def camera(g, W=None, H=None):
    """the render camera of a G0 record (the reference grid implementation ar_camera): basis rows R, U, F; the pixel -> tangent map from the frustum corners"""
    W = W or g['W']; H = H or g['H']
    P = np.array(g['pos'], np.float64); F = np.array(g['fwd'], np.float64); U = np.array(g['up'], np.float64); R = np.cross(F, U)
    ts, us = [], []
    for v in g['fr']:
        d = np.asarray(v, np.float64) - P; z = d @ F
        if z > 1e-4: ts.append(d @ R / z); us.append(d @ U / z)
    if not ts or max(ts) - min(ts) < 1e-4 or max(us) - min(us) < 1e-4: return None
    fx = W / (max(ts) - min(ts)); fy = H / (max(us) - min(us))
    return dict(P=P, M=np.array([R, U, F]), fx=fx, fy=fy, cx=-min(ts) * fx, cy=max(us) * fy)


def cell_tables(occ):
    c = occ.astype(np.int64).reshape(GY, 8, GX, 8)
    return c.max(axis=(1, 3)), c.min(axis=(1, 3))


def vertex_stq(prev, cur, occ, qk, W, H, rot=False):
    """(s, t, q) of every grid vertex (rows = vertex rows) and the number of finite-depth vertices; texel = (s / q, t / q).
    Homogeneous scale 1 / z for a finite depth (the console's (Hrot p + T / z)), 1 at infinity (Hrot p)."""
    nx, ny = int(np.ceil(W / PITCH)) + 1, int(np.ceil(H / PITCH)) + 1
    cmax, cmin = cell_tables(occ) if occ is not None else (None, None)
    out = np.zeros((ny, nx, 3)); nfin = 0
    Mc, Mp = cur['M'], prev['M']
    for j in range(ny):
        for i in range(nx):
            X, Y = min(PITCH * i, W), min(PITCH * j, H); z = None
            if cmax is not None and not rot:
                ci, cj = int(X * GX / W), int(Y * GY / H)
                blk = (slice(max(cj - 2, 0), min(cj + 1, GY - 1) + 1), slice(max(ci - 2, 0), min(ci + 1, GX - 1) + 1))
                qmax = int(cmax[blk].max())
                if qmax: z = max(qk / qmax, ZN)
            tx, ty = (X + .5 - cur['cx']) / cur['fx'], -(Y + .5 - cur['cy']) / cur['fy']
            d = Mc[0] * tx + Mc[1] * ty + Mc[2]
            w = d if z is None else cur['P'] + z * d - prev['P']
            vp = Mp @ w
            if z is not None and not vp[2] / z > 0.05: z = None; vp = Mp @ d  # q = vp_z / z <= 0.05: rotation only, as the module
            if z is not None: nfin += 1
            sc = 1.0 / z if z is not None else 1.0
            out[j, i] = (prev['fx'] * vp[0] + prev['cx'] * vp[2]) * sc, (-prev['fy'] * vp[1] + prev['cy'] * vp[2]) * sc, vp[2] * sc
    return out, nfin


def dense_uv(stq, x0, y0, w, h):
    """the rasteriser: (s, t, q) interpolated linearly across the cells at the pixel centres of the w x h crop at (x0, y0); texel = s / q, t / q"""
    xx, yy = np.meshgrid(np.arange(x0, x0 + w, dtype=np.float32), np.arange(y0, y0 + h, dtype=np.float32))
    gx, gy = xx / PITCH, yy / PITCH
    ch = [cv2.remap(stq[:, :, k].astype(np.float32), gx, gy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE) for k in range(3)]
    q = np.where(np.abs(ch[2]) > 1e-9, ch[2], 1e-9)
    return ch[0] / q, ch[1] / q


def warp_prev(yprev, u, v, x0, y0):
    """history luma (a crop at (x0, y0)) read at texel coordinates (u, v) of the full frame (centres at .5); in-crop mask"""
    h, w = yprev.shape
    mx, my = (u - x0 - 0.5).astype(np.float32), (v - y0 - 0.5).astype(np.float32)
    ok = (mx >= 0) & (mx <= w - 1) & (my >= 0) & (my <= h - 1)
    return cv2.remap(yprev.astype(np.float32), mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE), ok


def band(y):
    gx, gy = C._sobel(y)
    return C.dilate((np.hypot(gx, gy) > 0.05) & (C.coherence(y) > 0.55), 1)


def pair_residual(ya, yb, ga, gb, x0, y0, W, H):
    """edge-band sums of the high-passed residual of frame a warped onto frame b, rotation-only and grid: (sum_rot, sum_grid, n, n_fin, shift_px)"""
    h, w = yb.shape
    pc, cc = camera(ga, W, H), camera(gb, W, H)
    if pc is None or cc is None: return None
    res = {}
    for name, rot in (('rot', True), ('grid', False)):
        stq, nfin = vertex_stq(pc, cc, gb['occ'] if gb['valid'] else None, gb['qk'], W, H, rot=rot)
        u, v = dense_uv(stq, x0, y0, w, h)
        wa, ok = warp_prev(ya, u, v, x0, y0)
        r = wa - yb
        res[name] = (r, r - cv2.GaussianBlur(r, (0, 0), 3), ok, u, v, nfin)
    inner = np.zeros((h, w), bool); inner[MARGIN:-MARGIN, MARGIN:-MARGIN] = True
    mv = C.dilate((np.abs(res['rot'][0]) > T_MOVE) & (np.abs(res['grid'][0]) > T_MOVE), 2)
    valid = inner & res['rot'][2] & res['grid'][2] & ~mv
    em = band(yb) & valid
    if not em.any(): return None
    xx, yy = np.meshgrid(np.arange(x0, x0 + w) + .5, np.arange(y0, y0 + h) + .5)
    sh = float(np.hypot(res['grid'][3] - xx, res['grid'][4] - yy)[em].mean())          # (the motion the grid sees; rot-only sees the turn alone)
    return float((res['rot'][1][em] ** 2).sum()), float((res['grid'][1][em] ** 2).sum()), int(em.sum()), res['grid'][5], sh


def load_burst(d):
    j = json.load(open(os.path.join(d, 'burst.json')))
    w, h, pitch = j['w'], j['h'], j['pitch']
    ys, gs, xy = [], [], []
    for f in j['frames']:
        if 'g0' not in f: raise ValueError('%s: frame %s has no g0 file (arm with src hook+g0)' % (d, f.get('i')))
        b = np.fromfile(os.path.join(d, f['hook']), np.uint8).reshape(h, pitch // 4, 4)[:, :w, :3][..., ::-1].astype(np.float32) / 255.0
        ys.append(C.luma(b).astype(np.float32)); gs.append(read_g0(os.path.join(d, f['g0']))); xy.append((f['x'], f['y'], f['rw'], f['rh']))
    return ys, gs, xy, j


def burst_metrics(d, min_shift=0.0):
    ys, gs, xy, j = load_burst(d)
    sr = sg = 0.0; n = 0; pairs = 0; shifts = []; fins = []; skipped = 0
    for i in range(len(ys) - 1):
        a, b = j['frames'][i], j['frames'][i + 1]
        if b['present'] - a['present'] != j.get('stride', 1) or not (gs[i]['valid'] and gs[i + 1]['valid']): skipped += 1; continue
        if gs[i + 1]['frame'] - gs[i]['frame'] != j.get('stride', 1): skipped += 1; continue   # stale occ_zb (occ_win_id counts windows, it changes every frame: HW 2026-11-02)
        W, H = gs[i + 1]['W'], gs[i + 1]['H']
        r = pair_residual(ys[i], ys[i + 1], gs[i], gs[i + 1], xy[i + 1][0], xy[i + 1][1], W, H)
        if r is None: skipped += 1; continue
        if r[4] < min_shift: skipped += 1; continue
        sr += r[0]; sg += r[1]; n += r[2]; pairs += 1; shifts.append(r[4]); fins.append(r[3])
    if not n or sr <= 0: return dict(pairs=pairs, skipped=skipped, ratio=None)
    cr, cg = (sr / n) ** 0.5, (sg / n) ** 0.5
    return dict(pairs=pairs, skipped=skipped, crawl_rot=cr, crawl_grid=cg, ratio=cg / cr, n_edge=n, mean_shift_px=float(np.mean(shifts)),
                finite_vertices=float(np.mean(fins)))


def verdict(scen, ratios):
    """median of the takes against the screening kill: 'KILL' when the median ratio exceeds it, else 'go'"""
    k = KILL.get(scen)
    if k is None or not ratios: return None
    m = float(np.median(ratios))
    return dict(median_ratio=m, kill_above=k, verdict='KILL' if m > k else 'go', n_takes=len(ratios))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('root'); ap.add_argument('--out'); ap.add_argument('--min-shift', type=float, default=0.1, help='skip pairs whose mean grid displacement (px) is below this')
    ap.add_argument('--noaa', default='noaa', help='the variant name of the no-AA takes (default noaa)')
    a = ap.parse_args(argv)
    runs = {}
    for d in sorted(glob.glob(os.path.join(a.root, '*_*_*'))):
        if not os.path.exists(os.path.join(d, 'burst.json')): continue
        parts = os.path.basename(d).split('_')
        rest = parts[:-1]; k = 2 if rest[0] == 'pan' else 1
        sc, v = '_'.join(rest[:k]), '_'.join(rest[k:])
        if v != a.noaa: continue
        m = burst_metrics(d, a.min_shift); m['folder'] = os.path.basename(d)
        runs.setdefault(sc, []).append(m)
    out = {}
    print('%-9s %-18s %5s %7s %10s %10s %7s' % ('scenario', 'take', 'pairs', 'shift', 'crawl_rot', 'crawl_grid', 'ratio'))
    for sc, ms in sorted(runs.items()):
        for m in ms:
            if m['ratio'] is None: print('%-9s %-18s %5d  (no usable pairs; skipped %d)' % (sc, m['folder'], m['pairs'], m['skipped'])); continue
            print('%-9s %-18s %5d %7.2f %10.5f %10.5f %7.3f' % (sc, m['folder'], m['pairs'], m['mean_shift_px'], m['crawl_rot'], m['crawl_grid'], m['ratio']))
        v = verdict(sc, [m['ratio'] for m in ms if m['ratio'] is not None])
        out[sc] = dict(takes=ms, **(v or {}))
        if v:
            if sc not in ('walk', 'strafe'): v['verdict'] = 'check' if v['verdict'] == 'KILL' else 'go'   # screening kills on walk / strafe only
            print('  -> %s: median ratio %.3f (%s %.2f, %d takes): %s' % (sc, v['median_ratio'], 'kill above' if sc in ('walk', 'strafe') else 'must stay below', v['kill_above'], v['n_takes'], v['verdict']))
    kills = [sc for sc in ('walk', 'strafe') if out.get(sc, {}).get('verdict') == 'KILL']; seen = [sc for sc in ('walk', 'strafe') if out.get(sc, {}).get('verdict')]
    chk = [sc for sc, o in out.items() if o.get('verdict') == 'check']
    print('FLINT: %s' % ('KILL (%s)' % ', '.join(kills) if kills else 'no data for walk / strafe' if not seen else 'go' + (' (slow pan worse than rotation-only: check)' if chk else '')))
    if a.out: json.dump(out, open(a.out, 'w'), indent=1)
    return out


if __name__ == '__main__':
    main()
