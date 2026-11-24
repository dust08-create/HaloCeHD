#!/usr/bin/env python3
"""occ_proxy.py - task 147f prototype: conservative BOX OCCLUDER PROXIES for model geometry (offline, dev tool; not product code).

Per model geometry (one LOD of one permutation) and per rigid node:
  1. opaque triangles only (the culler's scenery rules: soso type 4 'not alpha tested' or an opaque base-map format, DXT1 unless a
     known keyed bitmap; senv type 3 without the alpha flag; decal bit clear), triangles whose 3 vertices are rigid to that node;
  2. positions welded (1e-4), edge use counted; ODD edges (boundary = holes / windows / open frames, and odd non-manifold fins);
  3. voxel grid (h = max extent / N): BARRIER = every voxel a triangle touches (exact SAT), minus every voxel within LEAK x h of an
     odd edge (so a hole or slit always leaks, however narrow); flood fill from the grid border through non-barrier voxels;
     SOLID = not reached and not touched by any triangle;
  4. greedy boxes over SOLID, by surface area (a convex body's mean projected area is S/4), each new box >= 25 % new voxels;
  5. every box VERIFIED: (a) the box grown by 1e-4 x extent meets no opaque triangle (SAT, float64); (b) rays from 14 points of its
     surface in 512 directions all hit an opaque triangle (no straight escape through a hole). Failing boxes are dropped.
Runtime rule that goes with it: an object's proxies are skipped when the camera is inside its bounding sphere.
Metrics: orthographic coverage over 26 view directions, proxy area / real area, and depth violations (proxy nearer than the real
nearest surface) which must be 0.

  python3 -I tools/occ_proxy.py MAP [--json out.json] [--synthetic] [--n 48] [--quiet]
"""
import argparse, json, os, struct, sys, time
import numpy as np
from scipy import ndimage
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from halomap import HaloMap

KEYED = ('pelican_bay', 'halo_closeup', 'hud')                      # occ_scenery.c shader_opaque: keyed DXT1 bitmaps
OBJ_CLS = ('scen', 'vehi', 'bipd', 'mach', 'ctrl', 'weap', 'eqip', 'garb', 'proj', 'plac', 'lifi', 'ssce')
BOX_BYTES = 32                                                      # runtime format (design s4): node u8, flags u8, pad, centre f32x3,
                                                                    # half extents f16x3 + pad, rotation as a snorm16 quaternion x3


# ---------------------------------------------------------------------------------------------------------------- map reading
def shader_opaque(M, tid):
    """offline mirror of occ_scenery.c shader_opaque + the occ_scen_part type / flag filter. -> (opaque, why)"""
    t = M.byid.get(tid)
    if t is None or not t['data']: return False, 'noshader'
    d = t['data']
    st = struct.unpack('<h', M.rd(d + 0x24, 2))[0]; fl = M.rd(d + 0x28, 1)[0]
    if st == 3: return (not (fl & 1)), ('senv-alpha' if fl & 1 else 'senv')
    if st != 4: return False, 'type%d' % st
    if fl & 8: return False, 'decal'
    if fl & 4: return True, 'soso-not-alpha-tested'
    bt = M.byid.get(M.u32(d + 0xB0))
    if not bt or not bt['data'] or M.u32(bt['data'] + 0x60) == 0: return False, 'nobase'
    fmt = M.u16(M.u32(bt['data'] + 0x64) + 0xC)
    if fmt in (1, 6, 10): return True, 'fmt%d' % fmt
    if fmt != 14: return False, 'fmt%d' % fmt
    if any(k in bt['name'] for k in KEYED): return False, 'dxt1-keyed'
    return True, 'dxt1'


def dec_normal(u):
    x = u & 0x7FF; y = (u >> 11) & 0x7FF; z = (u >> 22) & 0x3FF
    x = np.where(x >= 1024, x - 2048, x) / 1023.0; y = np.where(y >= 1024, y - 2048, y) / 1023.0; z = np.where(z >= 512, z - 1024, z) / 511.0
    return np.stack([x, y, z], 1)


def load_models(M):
    """-> {model tag id: dict(name, users{cls}, geoms[[part dict]])}"""
    users = {}
    for t in M.tags:
        if t['cls'] in OBJ_CLS and t['data']:
            try: users.setdefault(M.u32(t['data'] + 0x34), set()).add(t['cls'])
            except Exception: pass
    out = {}
    for t in M.tags:
        if t['cls'] != 'mode' or not t['data']: continue
        m = t['data']; ng, gp = M.u32(m + 0xD0), M.u32(m + 0xD4); nsh, shp = M.u32(m + 0xDC), M.u32(m + 0xE0)
        geoms = []
        for g in range(ng):
            ge = gp + 0x30 * g; parts = []
            for p in range(M.u32(ge + 0x24)):
                pe = M.u32(ge + 0x28) + 0x68 * p
                si = struct.unpack('<h', M.rd(pe + 4, 2))[0]
                tid = M.u32(shp + 0x20 * si + 0xC) if 0 <= si < nsh else 0xFFFFFFFF
                ok, why = shader_opaque(M, tid)
                prim, ni, nv, vtype = M.u32(pe + 0x44), M.u32(pe + 0x48), M.u32(pe + 0x58), M.u32(pe + 0x54)
                if vtype != 5 or nv == 0 or ni == 0: continue
                v = np.frombuffer(M.rd(M.u32(M.u32(pe + 0x64) + 4), 32 * nv), np.uint8).reshape(nv, 32)
                pos = v[:, :12].copy().view('<f4').reshape(nv, 3).astype(np.float64)
                nrm = dec_normal(v[:, 12:16].copy().view('<u4').ravel().astype(np.int64))
                cnt = ni + 2 if prim else ni * 3
                ix = np.frombuffer(M.rd(M.u32(pe + 0x4C), 2 * cnt), '<u2').astype(np.int64)
                tris = []
                for k in range(0, cnt - 2, 1 if prim else 3):        # occ_scen_part's strip decode
                    a, b, c = ix[k], ix[k + 1], ix[k + 2]
                    if a == b or b == c or a == c: continue
                    if prim and (k & 1): b, c = c, b
                    tris.append((a, b, c))
                T = np.array(tris, np.int64).reshape(-1, 3)
                parts.append(dict(P=pos, N=nrm, n0=v[:, 28] // 3, n1=v[:, 29], T=T, opaque=ok, why=why, nv=nv))
            geoms.append(parts)
        out[t['id']] = dict(name=t['name'], users=sorted(users.get(t['id'], ())), geoms=geoms)
    return out


def node_surfaces(parts):
    """-> {node: (n,3,3) opaque triangles rigid to that node}, plus all opaque triangles, plus stats"""
    by = {}; allt = []; st = dict(tris=0, opaque=0, rigid=0)
    for p in parts:
        st['tris'] += len(p['T'])
        if not p['opaque'] or not len(p['T']): continue
        st['opaque'] += len(p['T'])
        W = p['P'][p['T']]
        allt.append(W)
        rig = p['n1'] >= 0x80
        nd = p['n0']
        T = p['T']
        ok = rig[T].all(1) & (nd[T[:, 0]] == nd[T[:, 1]]) & (nd[T[:, 0]] == nd[T[:, 2]])
        st['rigid'] += int(ok.sum())
        for n in np.unique(nd[T[ok, 0]]):
            sel = ok & (nd[T[:, 0]] == n)
            by.setdefault(int(n), []).append(W[sel])
    return {k: np.concatenate(v) for k, v in by.items()}, (np.concatenate(allt) if allt else np.zeros((0, 3, 3))), st


# ---------------------------------------------------------------------------------------------------------------- geometry
def odd_edges(W):
    """welded odd-use edges (n,2,3)"""
    P = W.reshape(-1, 3); q = np.round(P / 1e-4).astype(np.int64)
    _, inv = np.unique(q, axis=0, return_inverse=True); inv = inv.ravel().reshape(-1, 3)
    e = np.concatenate([inv[:, [0, 1]], inv[:, [1, 2]], inv[:, [2, 0]]]); e.sort(1)
    ue, cnt = np.unique(e, axis=0, return_counts=True)
    rep = np.zeros((inv.max() + 1, 3)); rep[inv.ravel()] = P
    odd = ue[cnt % 2 == 1]
    E = rep[odd]
    # SEALING (task 147f): an odd edge is not a hole where, at every sample of its interior, (a) the edges through that point
    # are used an even number of times in total (T-junction: the long edge of one face meets several short ones of the next), or
    # (b) the point lies on an opaque triangle not incident to the edge (contact: a part resting on another). Only the unsealed
    # samples count; an edge with any unsealed sample stays a leak edge (dilated in solid_voxels).
    if len(E):
        A_, B_ = rep[ue[:, 0]], rep[ue[:, 1]]; D_ = B_ - A_; L2 = np.maximum((D_ * D_).sum(1), 1e-20)
        ext = float((P.max(0) - P.min(0)).max()); eps = 1e-5 * max(ext, 1e-3)
        keep = np.ones(len(E), bool)
        tri_e = [set() for _ in range(len(inv))]
        for k in range(len(E)):
            ts = np.linspace(0.1, 0.9, 7)
            sealed = True
            for t in ts:
                x = E[k, 0] + t * (E[k, 1] - E[k, 0])
                s = ((x - A_) * D_).sum(1) / L2
                on = (s > -1e-6) & (s < 1 + 1e-6) & (np.linalg.norm(A_ + s[:, None] * D_ - x, axis=1) < eps)
                if cnt[on].sum() % 2 == 0: continue
                # (b) contact: x on a triangle that does not contain the whole edge
                V = W
                e1, e2 = V[:, 1] - V[:, 0], V[:, 2] - V[:, 0]; n = np.cross(e1, e2); nn = np.linalg.norm(n, axis=1) + 1e-30
                d = ((x - V[:, 0]) * n).sum(1) / nn
                c0 = (np.cross(V[:, 1] - V[:, 0], x - V[:, 0]) * n).sum(1); c1 = (np.cross(V[:, 2] - V[:, 1], x - V[:, 1]) * n).sum(1)
                c2 = (np.cross(V[:, 0] - V[:, 2], x - V[:, 2]) * n).sum(1)
                inside = (np.abs(d) < eps) & (c0 >= -eps * nn) & (c1 >= -eps * nn) & (c2 >= -eps * nn)
                a0, a1 = E[k, 0], E[k, 1]
                da = np.minimum.reduce([np.linalg.norm(V[:, j] - a0, axis=1) for j in range(3)])
                db = np.minimum.reduce([np.linalg.norm(V[:, j] - a1, axis=1) for j in range(3)])
                incident = (da < 1e-4) & (db < 1e-4)
                if (inside & ~incident).any(): continue
                sealed = False; break
            keep[k] = not sealed
        E = E[keep]
    aims = []
    for a0, a1 in E:                                               # (aim mode) points just past the edge, inside the hole
        d = a1 - a0
        da = np.minimum.reduce([np.linalg.norm(W[:, j] - a0, axis=1) for j in range(3)])
        db = np.minimum.reduce([np.linalg.norm(W[:, j] - a1, axis=1) for j in range(3)])
        for V in W[(da < 1e-4) & (db < 1e-4)]:
            n = np.cross(V[1] - V[0], V[2] - V[0]); m = np.cross(n, d); m /= np.linalg.norm(m) + 1e-30
            if ((V.mean(0) - a0) * m).sum() > 0: m = -m          # away from the incident triangle
            for t in (0.15, 0.5, 0.85):
                x = a0 + t * d
                for off in (1e-5, 1e-4, 1e-3):                  # (fractions of the object extent: a slit is narrower than an edge is long)
                    aims.append(x + off * ext * m)
    info = dict(edges=len(ue), odd=int(len(odd)), leak=int(len(E)), use3=int((cnt == 3).sum()), use1=int((cnt == 1).sum()))
    return E, info, np.array(aims).reshape(-1, 3)


def tri_box_overlap(V, c, hs):
    """SAT: triangles V (n,3,3) vs boxes centre c (m,3), half size hs (m,3) or (3,) -> (n,m) bool (Akenine-Moller)"""
    v = V[:, None, :, :] - c[None, :, None, :]                     # (n,m,3,3)
    h = np.broadcast_to(hs, c.shape)[None, :, :]
    ok = np.ones(v.shape[:2], bool)
    for a in range(3):                                             # box axes
        mn, mx = v[..., a].min(-1), v[..., a].max(-1)
        ok &= (mn <= h[..., a]) & (mx >= -h[..., a])
    e = [V[:, 1] - V[:, 0], V[:, 2] - V[:, 1], V[:, 0] - V[:, 2]]
    n = np.cross(e[0], e[1])                                       # triangle plane
    d = (n[:, None, :] * v[:, :, 0, :]).sum(-1)
    r = (np.abs(n)[:, None, :] * h).sum(-1)
    ok &= np.abs(d) <= r
    for ei in e:                                                   # 9 edge x axis tests
        for a in range(3):
            ax = np.zeros_like(ei); ax[:, (a + 1) % 3] = -ei[:, (a + 2) % 3]; ax[:, (a + 2) % 3] = ei[:, (a + 1) % 3]
            p = (ax[:, None, None, :] * v).sum(-1)
            r = (np.abs(ax)[:, None, :] * h).sum(-1)
            ok &= (p.min(-1) <= r) & (p.max(-1) >= -r)
    return ok


def ray_hits(o, D, W, tmax):
    """o (3,), D (k,3) -> (k,) bool: ray o + t D, 0 < t < tmax, hits any triangle of W (Moller-Trumbore)"""
    hit = np.zeros(len(D), bool)
    for s in range(0, len(W), 512):
        V = W[s:s + 512]
        e1, e2 = V[:, 1] - V[:, 0], V[:, 2] - V[:, 0]
        p = np.cross(D[:, None, :], e2[None])
        det = (e1[None] * p).sum(-1)
        inv = 1.0 / np.where(np.abs(det) < 1e-14, 1e-14, det)
        tv = o[None, None, :] - V[None, :, 0]
        u = (tv * p).sum(-1) * inv
        q = np.cross(tv, e1[None])
        w = (D[:, None, :] * q).sum(-1) * inv
        t = (e2[None] * q).sum(-1) * inv
        hit |= ((u >= -1e-9) & (w >= -1e-9) & (u + w <= 1 + 1e-9) & (t > 1e-9) & (t < tmax) & (np.abs(det) >= 1e-14)).any(1)
        if hit.all(): break
    return hit


def fib_dirs(n):
    i = np.arange(n) + 0.5; phi = np.arccos(1 - 2 * i / n); th = np.pi * (1 + 5 ** 0.5) * i
    return np.stack([np.cos(th) * np.sin(phi), np.sin(th) * np.sin(phi), np.cos(phi)], 1)


# ---------------------------------------------------------------------------------------------------------------- the builder
def solid_voxels(W, R, N, leak):
    """W triangles in the frame rotated by R (rows = frame axes). -> (solid bool grid, lo, h, info)"""
    X = W @ R.T
    lo, hi = X.reshape(-1, 3).min(0), X.reshape(-1, 3).max(0)
    h = (hi - lo).max() / N
    lo = lo - 1.5 * h
    dims = np.ceil((hi - lo) / h).astype(int) + 2
    touched = np.zeros(dims, bool)
    tl = np.floor((X.min(1) - lo) / h).astype(int); th = np.floor((X.max(1) - lo) / h).astype(int)
    for i in range(len(X)):                                        # exact touched voxels per triangle
        a, b = np.maximum(tl[i], 0), np.minimum(th[i], dims - 1)
        g = np.stack(np.meshgrid(*[np.arange(a[k], b[k] + 1) for k in range(3)], indexing='ij'), -1).reshape(-1, 3)
        c = lo + (g + 0.5) * h
        hit = tri_box_overlap(X[i:i + 1], c, np.full(3, 0.5 * h))[0]
        touched[tuple(g[hit].T)] = True
    E, einfo, aims = odd_edges(W)
    barrier = touched.copy()
    if len(E) and leak > 0:
        E = E @ R.T
        r = leak * h
        for a_, b_ in E:                                           # open every voxel near an odd edge
            mn, mx = np.minimum(a_, b_) - r, np.maximum(a_, b_) + r
            ia, ib = np.maximum(np.floor((mn - lo) / h).astype(int), 0), np.minimum(np.floor((mx - lo) / h).astype(int), dims - 1)
            g = np.stack(np.meshgrid(*[np.arange(ia[k], ib[k] + 1) for k in range(3)], indexing='ij'), -1).reshape(-1, 3)
            c = lo + (g + 0.5) * h
            d = b_ - a_; L = max((d * d).sum(), 1e-20)
            t = np.clip(((c - a_) * d).sum(1) / L, 0, 1)
            dist = np.linalg.norm(c - (a_ + t[:, None] * d), axis=1)
            sel = g[dist <= r + 0.87 * h]
            barrier[tuple(sel.T)] = False
    free = ~barrier
    lab, _ = ndimage.label(free)                                   # 6-connected
    border = np.unique(np.concatenate([lab[0].ravel(), lab[-1].ravel(), lab[:, 0].ravel(), lab[:, -1].ravel(), lab[:, :, 0].ravel(), lab[:, :, -1].ravel()]))
    reached = np.isin(lab, border[border > 0])
    solid = ~reached & ~touched
    return solid, lo, h, dict(einfo, dims=dims.tolist(), touched=int(touched.sum()), solid=int(solid.sum())), aims


def best_box(solid, covered):
    """largest-surface-area box of solid voxels with >= 25 % uncovered voxels -> (i0,i1) inclusive or None"""
    nx, ny, nz = solid.shape
    best, bs = None, 0.0
    cs = np.cumsum(np.pad(covered, ((1, 0), (1, 0), (1, 0))).astype(np.int32), 0).cumsum(1).cumsum(2)
    def ncov(a, b):
        x0, y0, z0 = a; x1, y1, z1 = b[0] + 1, b[1] + 1, b[2] + 1
        return (cs[x1, y1, z1] - cs[x0, y1, z1] - cs[x1, y0, z1] - cs[x1, y1, z0] + cs[x0, y0, z1] + cs[x0, y1, z0] + cs[x1, y0, z0] - cs[x0, y0, z0])
    for z0 in range(nz):
        acc = np.ones((nx, ny), bool)
        for z1 in range(z0, nz):
            acc &= solid[:, :, z1]
            if not acc.any(): break
            d = z1 - z0 + 1
            hgt = np.zeros(ny, int)
            for x in range(nx):                                   # maximal rectangles via histogram stacks (rows = x)
                hgt = np.where(acc[x], hgt + 1, 0)
                stack = []
                for y in range(ny + 1):
                    hy = hgt[y] if y < ny else 0
                    start = y
                    while stack and stack[-1][1] >= hy:
                        s0, hh = stack.pop()
                        w = y - s0
                        if hh:
                            sa = 2 * (hh * w + hh * d + w * d)
                            if sa > bs:
                                a, b = (x - hh + 1, s0, z0), (x, y - 1, z1)
                                vol = hh * w * d
                                if ncov(a, b) <= 0.75 * vol: best, bs = (a, b), sa
                        start = s0
                    stack.append((start, hy))
    return best


def frames(W):
    R0 = np.eye(3)
    P = W.reshape(-1, 3); P = P - P.mean(0)
    _, _, Vt = np.linalg.svd(P, full_matrices=False)
    return [('model', R0), ('pca', Vt)]


def verify_box(Wn, R, a, b, ext, dirs, aims=None):
    """box = [a, b] in frame R. -> (ok, why)"""
    c = 0.5 * (a + b); hs = 0.5 * (b - a) + 1e-4 * ext
    X = Wn @ R.T
    for s in range(0, len(X), 4096):
        if tri_box_overlap(X[s:s + 4096], c[None], hs)[:, 0].any(): return False, 'touch'
    pts = [c + hs * np.array(s) for s in np.array(np.meshgrid([-1, 1], [-1, 1], [-1, 1])).T.reshape(-1, 3)]
    for k in range(3):
        for sg in (-1, 1):
            e = np.zeros(3); e[k] = sg * hs[k]; pts.append(c + e)
    tmax = 4 * ext
    for p in pts:
        if not ray_hits(p, dirs, X, tmax).all(): return False, 'ray-escape'
    if aims is not None and len(aims):                             # rays aimed through every leak edge's hole
        A = aims @ R.T
        for p in pts:
            D = A - p; D /= np.linalg.norm(D, axis=1)[:, None] + 1e-30
            if not ray_hits(p, D, X, tmax).all(): return False, 'aim-escape'
    return True, 'ok'


def build(W, N=48, leak=1.5, kmax=6, min_frac=0.002):
    """leak > 0: dilation mode (open voxels within leak x h of a leak edge; proof-style); leak = 0: aim mode (no dilation, every box
    must also survive rays aimed through each leak edge's hole; sampling-style)"""
    """W (n,3,3) node-space opaque rigid triangles -> list of boxes (R 3x3, lo 3, hi 3), info"""
    ext = float((W.reshape(-1, 3).max(0) - W.reshape(-1, 3).min(0)).max())
    dirs = fib_dirs(512)
    bestset, binfo = [], None
    for fname, R in frames(W):
        solid, lo, h, info, aims = solid_voxels(W, R, N, leak)
        info['frame'] = fname
        boxes, covered, rej = [], np.zeros_like(solid), []
        total_sa = 0.0
        while len(boxes) < kmax and solid.any():
            bb = best_box(solid, covered)
            if bb is None: break
            i0, i1 = np.array(bb[0]), np.array(bb[1])
            a, b = lo + i0 * h + 3e-4 * ext, lo + (i1 + 1) * h - 3e-4 * ext   # (a hair inside the voxel block)
            covered[i0[0]:i1[0] + 1, i0[1]:i1[1] + 1, i0[2]:i1[2] + 1] = True
            s = b - a; sa = 2 * (s[0] * s[1] + s[1] * s[2] + s[0] * s[2])
            if sa < min_frac * 6 * ext * ext: break
            ok, why = verify_box(W, R, a, b, ext, dirs, aims)
            if ok: boxes.append((R, a, b)); total_sa += sa
            else: rej.append(why)
        info.update(nbox=len(boxes), rejected=rej, sa=total_sa)
        if binfo is None or total_sa > binfo['sa']: bestset, binfo = boxes, info
    return bestset, binfo


# ---------------------------------------------------------------------------------------------------------------- metrics
def box_tris(R, a, b):
    """12 outward triangles of the box (world = node space)"""
    c = np.array([[a[0] if i & 1 == 0 else b[0], a[1] if i & 2 == 0 else b[1], a[2] if i & 4 == 0 else b[2]] for i in range(8)]) @ R
    F = [(0, 2, 6, 4), (1, 5, 7, 3), (0, 4, 5, 1), (2, 3, 7, 6), (0, 1, 3, 2), (4, 6, 7, 5)]   # -x +x -y +y -z +z
    T = []
    for q in F:
        T += [(q[0], q[1], q[2]), (q[0], q[2], q[3])]
    T = c[np.array(T)]
    cen = c.mean(0)                                                # orient outward
    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]); out = ((T.mean(1) - cen) * n).sum(1) < 0
    T[out] = T[out][:, [0, 2, 1]]
    return T


def zbuf(W, D, res, lo, hi):
    """orthographic depth along D (nearest = min) of triangles W on a res x res grid over [lo,hi]^2 of the view plane"""
    u = np.cross(D, [0, 0, 1] if abs(D[2]) < 0.9 else [1, 0, 0]); u /= np.linalg.norm(u); v = np.cross(D, u)
    Q = np.stack([W @ u, W @ v, W @ D], -1)
    z = np.full((res, res), np.inf)
    sc = res / (hi - lo)
    for t in Q:
        x, y, d = (t[:, 0] - lo) * sc, (t[:, 1] - lo) * sc, t[:, 2]
        x0, x1 = max(int(np.floor(x.min())), 0), min(int(np.ceil(x.max())), res - 1)
        y0, y1 = max(int(np.floor(y.min())), 0), min(int(np.ceil(y.max())), res - 1)
        if x0 > x1 or y0 > y1: continue
        gx, gy = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5, indexing='ij')
        den = (y[1] - y[2]) * (x[0] - x[2]) + (x[2] - x[1]) * (y[0] - y[2])
        if abs(den) < 1e-12: continue
        l0 = ((y[1] - y[2]) * (gx - x[2]) + (x[2] - x[1]) * (gy - y[2])) / den
        l1 = ((y[2] - y[0]) * (gx - x[2]) + (x[0] - x[2]) * (gy - y[2])) / den
        l2 = 1 - l0 - l1
        ins = (l0 >= 0) & (l1 >= 0) & (l2 >= 0)
        dd = l0 * d[0] + l1 * d[1] + l2 * d[2]
        sub = z[x0:x1 + 1, y0:y1 + 1]
        np.minimum(sub, np.where(ins, dd, np.inf), out=sub)
    return z


def coverage(Wall, PT, res=96, ndir=26):
    """-> (mean proxy / real projected area, depth violations, texels compared)"""
    if not len(PT): return 0.0, 0, 0
    P = Wall.reshape(-1, 3); c = P.mean(0); r = np.linalg.norm(P - c, axis=1).max() * 1.02
    ratios, viol, n = [], 0, 0
    for D in fib_dirs(ndir):
        zr = zbuf(Wall - c, D, res, -r, r); zp = zbuf(PT - c, D, res, -r, r)
        cr, cp = np.isfinite(zr), np.isfinite(zp)
        ratios.append(cp.sum() / max(cr.sum(), 1))
        viol += int((cp & (~cr | (zp < zr - 1e-6 * r))).sum()); n += int(cr.sum())
    return float(np.mean(ratios)), viol, n


# ---------------------------------------------------------------------------------------------------------------- synthetic set
def _quad(a, b, c, d): return [(a, b, c), (a, c, d)]


def box_mesh(lo, hi, skip=()):
    T = box_tris(np.eye(3), np.array(lo, float), np.array(hi, float))
    keep = [i for i in range(12) if i // 2 not in skip]
    return T[keep]


def synthetic():
    """adversarial / representative shapes (SYNTHETIC: not Halo art). name -> (triangles, expected)"""
    rng = np.random.default_rng(147)
    out = {}
    # rock: noisy closed icosphere radius ~1.5 (b30 boulders are 0.76-1.19 sphere radius; bigger rocks / pillars exist)
    t = (1 + 5 ** 0.5) / 2
    V = [(-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0), (0, -1, t), (0, 1, t), (0, -1, -t), (0, 1, -t), (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1)]
    F = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4), (11, 10, 2), (10, 7, 6), (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9), (4, 9, 5), (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1)]
    V = [np.array(v, float) / np.linalg.norm(v) for v in V]
    for _ in range(3):
        mid = {}; F2 = []
        def m(i, j):
            k = (min(i, j), max(i, j))
            if k not in mid: p = V[i] + V[j]; V.append(p / np.linalg.norm(p)); mid[k] = len(V) - 1
            return mid[k]
        for a, b, c in F:
            ab, bc, ca = m(a, b), m(b, c), m(c, a); F2 += [(a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)]
        F = F2
    V = np.array(V) * (1.5 * (1 + 0.15 * rng.standard_normal((len(V), 1)))) * np.array([1.3, 1.0, 0.8])
    out['rock (closed)'] = (V[np.array(F)], 'boxes')
    # bunker: closed outer box 4x4x2.5 with 0.3 walls (inner box reversed) and a 1.2 x 0.6 window through one wall
    o = box_mesh((-2, -2, 0), (2, 2, 2.5)); i_ = box_mesh((-1.7, -1.7, 0.3), (1.7, 1.7, 2.2))[:, [0, 2, 1]]
    def holed(T, axis_face, x, hole):                              # replace face 'axis_face' by a frame around the hole
        keep = [k for k in range(12) if k // 2 != axis_face]
        return T[keep]
    wall_o = []; wall_i = []
    y0, y1, z0, z1 = -0.6, 0.6, 1.0, 1.6                            # window in the +x wall
    for (ya, yb, za, zb) in ((-2, 2, 0, z0), (-2, 2, z1, 2.5), (-2, y0, z0, z1), (y1, 2, z0, z1)):
        wall_o += _quad((2, ya, za), (2, yb, za), (2, yb, zb), (2, ya, zb))
    for (ya, yb, za, zb) in ((-1.7, 1.7, 0.3, z0), (-1.7, 1.7, z1, 2.2), (-1.7, y0, z0, z1), (y1, 1.7, z0, z1)):
        wall_i += [(q[0], q[2], q[1]) for q in _quad((1.7, ya, za), (1.7, yb, za), (1.7, yb, zb), (1.7, ya, zb))]
    jamb = []                                                      # window reveal: 4 quads between the two wall faces
    for (p, q) in (((y0, z0), (y1, z0)), ((y1, z0), (y1, z1)), ((y1, z1), (y0, z1)), ((y0, z1), (y0, z0))):
        jamb += _quad((1.7, p[0], p[1]), (2, p[0], p[1]), (2, q[0], q[1]), (1.7, q[0], q[1]))
    W = np.concatenate([holed(o, 1, 2, None), holed(i_, 1, 1.7, None), np.array(wall_o + wall_i + jamb, float)])
    out['bunker (room + window)'] = (W, 'walls only, room empty')
    # open frame: doorway arch of three 0.4 beams, 3 wide 3 tall
    W = np.concatenate([box_mesh((-1.5, -0.2, 0), (-1.1, 0.2, 3)), box_mesh((1.1, -0.2, 0), (1.5, 0.2, 3)), box_mesh((-1.5, -0.2, 2.6), (1.5, 0.2, 3))])
    out['door frame (open)'] = (W, 'beams only')
    # tub: box 3x2x1 missing its top (single sheet, open) - nothing may be solid
    out['open tub (no lid)'] = (box_mesh((-1.5, -1, 0), (1.5, 1, 1), skip=(5,)), 'none')
    # crate with a 2 cm slit right through its lid into a sealed cavity (lid = two plates)
    o = box_mesh((-1, -1, 0), (1, 1, 1), skip=(5,))
    lid = np.array(_quad((-1, -1, 1), (0.99, -1, 1), (0.99, 1, 1), (-1, 1, 1)) + _quad((1.0, -1, 1), (1, -1, 1), (1, 1, 1), (1.0, 1, 1)), float)
    lid = np.array(_quad((-1, -1, 1), (-0.01, -1, 1), (-0.01, 1, 1), (-1, 1, 1)) + _quad((0.01, -1, 1), (1, -1, 1), (1, 1, 1), (0.01, 1, 1)), float)
    out['crate, 2 cm slit in the lid'] = (np.concatenate([o, lid]), 'none (sheet walls, cavity open through the slit)')
    lid2 = np.array(_quad((-1, -1, 1), (-0.001, -1, 1), (-0.001, 1, 1), (-1, 1, 1)) + _quad((0.001, -1, 1), (1, -1, 1), (1, 1, 1), (0.001, 1, 1)), float)
    out['crate, 2 mm slit in the lid'] = (np.concatenate([o, lid2]), 'none')
    slab = box_mesh((-1, -1, 0), (1, 1, 1)); tun = []
    for (p, q) in (((-0.002, -0.002), (0.002, -0.002)), ((0.002, -0.002), (0.002, 0.002)), ((0.002, 0.002), (-0.002, 0.002)), ((-0.002, 0.002), (-0.002, -0.002))):
        tun += _quad((p[0], p[1], 0), (q[0], q[1], 0), (q[0], q[1], 1), (p[0], p[1], 1))
    out['solid block + 4 mm pinhole tunnel (faces not cut)'] = (np.concatenate([slab, np.array(tun, float)]), 'boxes beside the tunnel only')
    # vehicle-like hull: closed chamfered body 4 x 2 x 1 plus an open cockpit tub sunk into it (the tub is not closed)
    body = box_mesh((-2, -1, 0.3), (2, 1, 1.0))
    cab = box_mesh((-0.8, -0.7, 1.0), (0.6, 0.7, 1.7), skip=(1,))  # cab with its +x face missing (windscreen)
    out['hull + open cab'] = (np.concatenate([body, cab]), 'body only')
    return out


# ---------------------------------------------------------------------------------------------------------------- report
def run_set(items, N, quiet, leak=1.5):
    res = []
    for name, W, Wall, users in items:
        t0 = time.time()
        boxes, info = build(W, N=N, leak=leak)
        dt = time.time() - t0
        PT = np.concatenate([box_tris(*b) for b in boxes]) if boxes else np.zeros((0, 3, 3))
        cov, viol, n = coverage(Wall, PT)
        r = dict(name=name, users=users, tris=int(len(Wall)), surf_tris=int(len(W)), boxes=len(boxes), cov=round(cov, 3), viol=viol,
                 texels=n, build_s=round(dt, 2), info=info,
                 box=[dict(R=b[0].tolist(), lo=b[1].tolist(), hi=b[2].tolist()) for b in boxes])
        res.append(r)
        if not quiet:
            print('  %-34s %-10s tris %5d  boxes %d  ortho coverage %5.1f %%  depth violations %d/%d  odd edges %d/%d leak %d  solid vox %d  rejected %s  (%.1f s, %s frame)'
                  % (name[:34], ','.join(users) or '-', len(Wall), len(boxes), 100 * cov, viol, n, info['odd'], info['edges'], info['leak'], info['solid'], info['rejected'] or '-', dt, info['frame']))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('map', nargs='?'); ap.add_argument('--json'); ap.add_argument('--synthetic', action='store_true')
    ap.add_argument('--n', type=int, default=48); ap.add_argument('--mode', choices=('dilate', 'aim'), default='dilate'); ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--all-models', action='store_true', help='not only models used by scenery / vehicles / bipeds')
    a = ap.parse_args()
    out = dict(map=a.map, n=a.n, mode=a.mode, models=[], synthetic=[])
    if a.map:
        M = HaloMap(a.map); mods = load_models(M)
        print('== %s: %d models' % (os.path.basename(a.map), len(mods)))
        items = []; mem = dict(models=0, boxes=0)
        for mid, md in mods.items():
            if not a.all_models and not set(md['users']) & {'scen', 'vehi', 'bipd'}: continue
            for g, parts in enumerate(md['geoms']):
                nodes, Wall, st = node_surfaces(parts)
                if not a.quiet: print('  %s g%d: tris %d opaque %d rigid-1-node %d nodes %s; shaders %s' % (md['name'], g, st['tris'], st['opaque'], st['rigid'], sorted(nodes), sorted({p['why'] for p in parts})))
                for n_, W in nodes.items():
                    if len(W) >= 12: items.append(('%s g%d n%d' % (md['name'].split('\\')[-1], g, n_), W, Wall, md['users']))
        out['models'] = run_set(items, a.n, a.quiet, 1.5 if a.mode == 'dilate' else 0.0)
        nb = sum(r['boxes'] for r in out['models'])
        out['memory'] = dict(boxes=nb, bytes=nb * BOX_BYTES, geoms=len(items))
        print('  proxies: %d boxes over %d node surfaces = %d B at %d B a box' % (nb, len(items), nb * BOX_BYTES, BOX_BYTES))
    if a.synthetic:
        print('== synthetic shapes (not Halo art; conservativeness cases)')
        out['synthetic'] = run_set([(k, v[0], v[0], [v[1]]) for k, v in synthetic().items()], a.n, a.quiet, 1.5 if a.mode == 'dilate' else 0.0)
    if a.json: json.dump(out, open(a.json, 'w'), indent=1)


if __name__ == '__main__':
    main()
