"""BUG-042 colour-independent single-pixel diagnostics (RGB floats, 0..1).

Candidates are evidence, not proof of cracks: texture detail can also be isolated.
Reference images must be explicitly labelled absent/present at the SAME pixel and
camera. G0 is coarse occluder depth, not a per-pixel scene/object-id buffer.
"""
import numpy as np

SPATIAL = 0.20
MATCH = 6 / 255.0


def spatial(frame, threshold=SPATIAL):
    """Strict RGB L-infinity distance from ALL eight neighbours; omit outer rim."""
    h, w = frame.shape[:2]
    out = np.zeros((h, w), bool)
    c = frame[1:-1, 1:-1]
    hit = np.ones(c.shape[:2], bool)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx or dy:
                hit &= np.max(np.abs(c - frame[1+dy:h-1+dy, 1+dx:w-1+dx]), axis=2) > threshold
    out[1:-1, 1:-1] = hit
    return out


def persistent(frames, threshold=SPATIAL, tolerance=MATCH):
    """Same isolated pixel AND colour in every frozen repeat; at least two."""
    if len(frames) < 2:
        return np.zeros(frames[0].shape[:2], bool)
    hit = spatial(frames[0], threshold)
    for f in frames[1:]:
        hit &= spatial(f, threshold) & (np.max(np.abs(f - frames[0]), axis=2) <= tolerance)
    return hit


def temporal(frames, threshold=SPATIAL):
    """Any-colour screen-space pop, spatially isolated and unlike BOTH paired
    temporal neighbours. No camera warp: pan results remain candidates; edges
    traversing a pixel are rejected by the eight-neighbour spatial condition.
    """
    return {i: spatial(frames[i], threshold) &
            (np.max(np.abs(frames[i] - frames[i-1]), axis=2) > threshold) &
            (np.max(np.abs(frames[i] - frames[i+1]), axis=2) > threshold)
            for i in range(1, len(frames)-1)}


def classify(frame, bad, previous=None, clear=None, background=None, surface=None,
             background_valid=None, surface_valid=None, tolerance=MATCH):
    """Independent signatures with explicit evidence/unknown denominators.
    Crack vs wrong-surface requires BOTH labelled references, distinct colours,
    and validity at that pixel. A match to both is ambiguous, never a crack.
    Previous-frame equality on a frozen scene is persistence, not proof of stale.
    """
    ys, xs = np.nonzero(bad)
    colours = frame[ys, xs]
    def matches(ref):
        return np.max(np.abs(colours - np.asarray(ref)), axis=-1) <= tolerance
    n = len(xs)
    stale = matches(previous[ys, xs]) if previous is not None else np.zeros(n, bool)
    clr = matches(clear) if clear is not None else np.zeros(n, bool)
    known = np.zeros(n, bool); bg = known.copy(); sf = known.copy()
    if background is not None and surface is not None:
        # No mask means UNLABELLED, never assume the surface was absent/present.
        if background_valid is not None and surface_valid is not None:
            known = background_valid[ys, xs] & surface_valid[ys, xs]
            known &= np.max(np.abs(background[ys, xs]-surface[ys, xs]), axis=1) > 2*tolerance
        bg = matches(background[ys, xs]) & known
        sf = matches(surface[ys, xs]) & known
    category = np.full(n, 'unknown', dtype=object)
    category[known] = 'wrong_surface_colour'
    category[sf] = 'surface_match'
    category[bg & ~sf] = 'behind_surface_match'
    category[bg & sf] = 'ambiguous'
    counts = {k: int((category == k).sum()) for k in
              ('behind_surface_match', 'wrong_surface_colour', 'surface_match', 'ambiguous', 'unknown')}
    return dict(pixels=n, comparable=int(known.sum()), counts=counts,
                behind_fraction=counts['behind_surface_match']/n if n else None,
                wrong_surface_fraction=counts['wrong_surface_colour']/n if n else None,
                behind_fraction_comparable=counts['behind_surface_match']/int(known.sum()) if known.any() else None,
                previous_match=int(stale.sum()) if previous is not None else None,
                previous_fraction=float(stale.sum())/n if previous is not None and n else None,
                clear_match=int(clr.sum()) if clear is not None else None,
                clear_fraction=float(clr.sum())/n if clear is not None and n else None,
                defects=[dict(x=int(x), y=int(y), rgb=[float(c) for c in col],
                              signature=str(cat), previous_match=bool(st), clear_match=bool(cl))
                         for x, y, col, cat, st, cl in zip(xs, ys, colours, category, stale, clr)])


def locations(mask, ox, oy, rw, rh):
    """Actual CPU sky bands (8 horizontal bands), plus hi-Z tile grid (8x8
    cells of 256x144). These are different grids; correlation is not causation.
    Fractions include the image rim and their area share for comparison.
    """
    h, w = mask.shape
    y, x = np.indices((h, w)); x = x+ox; y = y+oy
    def near(v, step):
        rem = v % step
        return np.minimum(rem, step-rem) <= 1
    grids = {'sky_band': near(y, rh/8),
             'hiz_tile': near(x, rw*8/256) | near(y, rh*8/144)}
    n = int(mask.sum())
    return {k: dict(pixels=int((mask & m).sum()), fraction=float((mask & m).sum())/n if n else None,
                    area_fraction=float(m.mean())) for k, m in grids.items()}


def bsp_mesh(path, bsp):
    """Reuse the existing Xbox BSP decoder, preserve stock surface/material IDs."""
    from halomap import HaloMap
    from seam_count import bsp_entries, parse_bsp
    M = HaloMap(path); e = bsp_entries(M)[bsp]; p = parse_bsp(M, e)
    tris, ids = [], []
    for m in p['mats']:
        if m['why'] is not None: continue
        raw = np.frombuffer(p['B'].rd(m['data'], m['vc']*m['stride']), np.uint8).reshape(m['vc'], m['stride'])
        vertices = np.ascontiguousarray(raw[:, :12]).view('<f4').reshape(-1, 3)
        for sid in range(m['first'], min(p['ns'], m['first']+m['cnt'])):
            ix = p['surf'][sid]
            if (ix >= len(vertices)).any(): continue
            tris.append(vertices[ix]); ids.append(dict(bsp=bsp, surface=sid, lightmap=m['l'], material=m['m'], vertices=ix.tolist()))
    return np.asarray(tris, dtype=float).reshape(-1, 3, 3), ids


def ray_surfaces(mesh, pose, x, y, rw, rh, projection=None):
    """CPU raycast of pixel + eight neighbours. BSP candidates, NOT object IDs
    or proof of visibility (models/alpha/transparency are absent from this mesh).
    Emit world-space triangles and barycentrics for T-junction/sliver inspection.
    FOV is horizontal (same projection as occ_frame); pixel centres at +0.5.
    """
    tris, ids = mesh
    if not len(tris): return []
    f = np.asarray(pose['forward']); u = np.asarray(pose['up']); r = np.cross(f, u)
    origin = np.asarray(pose['camera']); scale = np.tan(pose['fov']/2)
    e1 = tris[:, 1]-tris[:, 0]; e2 = tris[:, 2]-tris[:, 0]; tvec = origin-tris[:, 0]
    out = []
    for dy, dx in [(0, 0)]+[(dy, dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx]:
        direction = f + r*((2*(x+dx+0.5)/rw-1)*scale) + u*((1-2*(y+dy+0.5)/rh)*scale*rh/rw)
        if projection is not None:
            origin = projection['P']; basis = projection['M']
            direction = basis[2] + basis[0]*((x+dx+0.5-projection['cx'])/projection['fx']) - basis[1]*((y+dy+0.5-projection['cy'])/projection['fy'])
            tvec = origin-tris[:, 0]
        p = np.cross(direction, e2); det = np.sum(e1*p, axis=1)
        inv = np.divide(1., det, out=np.zeros_like(det), where=np.abs(det)>1e-12)
        a = np.sum(tvec*p, axis=1)*inv; q = np.cross(tvec, e1)
        b = q.dot(direction)*inv; t = np.sum(e2*q, axis=1)*inv
        valid = (np.abs(det)>1e-12) & (a>=0) & (b>=0) & (a+b<=1) & (t>0)
        if not valid.any(): continue
        k = int(np.argmin(np.where(valid, t, np.inf)))
        basis = projection['M'] if projection is not None else np.array([r, u, f])
        view = (tris[k]-origin) @ basis.T
        distance = None
        if (view[:, 2] > 0).all():
            fx = projection['fx'] if projection is not None else rw/(2*scale)
            fy = projection['fy'] if projection is not None else fx
            cx = projection['cx'] if projection is not None else rw/2
            cy = projection['cy'] if projection is not None else rh/2
            xy = np.stack([cx+fx*view[:, 0]/view[:, 2], cy-fy*view[:, 1]/view[:, 2]], axis=1)
            ends = np.roll(xy, -1, axis=0); edges = ends-xy
            lengths = np.sum(edges*edges, axis=1)
            point = np.array([x+.5, y+.5])
            u_edge = np.clip(np.sum((point-xy)*edges, axis=1)/np.maximum(lengths, 1e-20), 0, 1)
            distance = float(np.min(np.linalg.norm(point-(xy+u_edge[:, None]*edges), axis=1)))
        out.append(dict(dx=dx, dy=dy, **ids[k], world=(origin+t[k]*direction).tolist(), edge_distance_px=distance,
                        barycentric=[float(1-a[k]-b[k]), float(a[k]), float(b[k])], triangle=tris[k].tolist()))
    return out
