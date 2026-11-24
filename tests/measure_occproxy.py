"""task 147f prototype (dev measurement, NOT a gate suite): box occluder proxies vs the real triangles, through the real CPU raster.
usage: measure_occproxy.py build.xbe build.map ui.map [out.json]
Reuses emu_perf.py's window setup (everything before its first BSP-occluder scene). Per object and view, two windows:
  REAL  = the object's opaque front-facing triangles, PROXY = the front faces of its tools/occ_proxy.py boxes,
both fed through occ_cb (the level raster: same per-triangle setup, clip, span code; twosided as in emu_perf, facing pre-culled here
as occ_scen_raster does in world space). Measured: covered texels of the 256x144 buffer, depth violations (a proxy texel nearer than
the real one), cave instructions of the raster calls, and occ_sphere results for probe spheres behind / beside the object:
hidden by REAL, hidden by PROXY, false-hidden (PROXY hides, REAL does not: must be 0) and lost culls (REAL hides, PROXY does not)."""
import os, sys, json, math
HERE = os.path.dirname(os.path.abspath(__file__))
_src = open(os.path.join(HERE, 'emu_perf.py')).read()
_src = _src[:_src.index("wall = [((10, 30, 30), (10, -30, 30), (10, -30, -30))")]
_map = sys.argv[3]; _out = sys.argv[4] if len(sys.argv) > 4 else None
sys.argv = sys.argv[:3]
import io, contextlib
_buf = io.StringIO()
with contextlib.redirect_stdout(_buf):
    exec(_src)                                       # (emu_perf's own checks run silently; only the window state matters here)
import numpy as np
sys.path.insert(0, os.path.join(HERE, '..', 'tools'))
import occ_proxy as O
from halomap import HaloMap

def orient_out(W, ref):                              # synthetic shapes: normal away from ref (star-shaped about ref)
    n = np.cross(W[:, 1] - W[:, 0], W[:, 2] - W[:, 0]); f = ((W.mean(1) - ref) * n).sum(1) < 0
    W = W.copy(); W[f] = W[f][:, [0, 2, 1]]; return W

def orient_vn(parts):                                # Halo parts: cross product along the vertex normal (occ_scen_part perf70)
    out = []
    for p in parts:
        if not p['opaque'] or not len(p['T']): continue
        T = p['T'].copy(); W = p['P'][T]; n = np.cross(W[:, 1] - W[:, 0], W[:, 2] - W[:, 0])
        f = (n * p['N'][T[:, 0]]).sum(1) < 0; T[f] = T[f][:, [0, 2, 1]]; out.append(p['P'][T])
    return np.concatenate(out)

SYN = O.synthetic()
objs = []
r_ = SYN['rock (closed)'][0]; objs.append(('rock (synthetic, r~1.5)', orient_out(r_, r_.reshape(-1, 3).mean(0)), r_))
# bunker / door / hull: built from box_tris (outward) + explicit quads; jamb orientation fixed by the window centre
b_ = SYN['bunker (room + window)'][0]; bo = b_.copy()
n_ = np.cross(bo[:, 1] - bo[:, 0], bo[:, 2] - bo[:, 0]); jam = (np.abs(bo[:, :, 0] - 1.85).max(1) < 0.16) & (np.abs(n_[:, 0]) < 1e-9)
c_ = np.array([1.85, 0, 1.3]); f_ = jam & (((bo.mean(1) - c_) * n_).sum(1) > 0); bo[f_] = bo[f_][:, [0, 2, 1]]
objs.append(('bunker 4x4x2.5 + window (synthetic)', bo, b_))
objs.append(('door frame 3x3 (synthetic)', SYN['door frame (open)'][0], SYN['door frame (open)'][0]))
objs.append(('hull 4x2 + open cab (synthetic, aim mode)', SYN['hull + open cab'][0], SYN['hull + open cab'][0]))
M = HaloMap(_map); MODS = O.load_models(M)
for nm in ('plasma grenade', 'frag grenade'):
    md = [m for m in MODS.values() if m['name'].endswith(nm)][0]
    W = orient_vn(md['geoms'][0]) * 40.0             # (scaled x40 to boulder size: a shape sample, not a game occluder)
    nodes, _, _ = O.node_surfaces(md['geoms'][0])
    objs.append(('%s g0 x40 (ui.map)' % nm, W, nodes[0] * 40.0))
ring = [m for m in MODS.values() if m['name'].endswith('halo\\halo')][0]
Wr = orient_vn(ring['geoms'][0]); Wr = Wr / 19.2 * 3.0
objs.append(('halo ring scenery /6.4 (ui.map, no proxy)', Wr, None))

def rotz(W, a):
    c, s = math.cos(a), math.sin(a); R = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]]); return W @ R.T

def frame_raster(tris):                              # one window: clear + feed -> (instructions, zb as u16 array)
    E.call(S['occ_fhook'])
    hh = uc_native.counter(E.mu, 0x3CD000, 0x444FFF)
    for blk in range(0, len(tris), 400):
        t = [tuple(map(tuple, x)) for x in tris[blk:blk + 400]]
        setup(t, slot=9, base=0); E.mu.mem_write(SH + 0x28, b'\0\0\0\0')
        E.call(S['occ_cb'], ecx=SH, args=(9, 0, len(t), DESC2))
    n = hh.n; hh.remove()
    E.call(S['OCC_occ_hiz_build'])
    return n, np.frombuffer(E.mem(ZB, 256 * 144 * 2), '<u2').reshape(144, 256).copy()

def probes(W):                                       # spheres behind and around the object (world, camera at origin)
    P = W.reshape(-1, 3); lo, hi = P.min(0), P.max(0); c = 0.5 * (lo + hi); r = np.linalg.norm(hi - lo) / 2
    out = []
    for dx in (0.5, 2.0, 6.0):
        for fy in np.linspace(-1.2, 1.2, 9):
            for fz in np.linspace(-1.2, 1.2, 7):
                for rad in (0.05, 0.2, 0.5):
                    k = (c[0] + r + dx) / c[0]
                    out.append(((c[0] + r + dx, (c[1] + fy * r) * k, (c[2] + fz * r) * k), rad * r / 1.5))
    return out

def call_sphere(c, r):                               # u32 occ_sphere(const float *c, float r): cdecl, float on the stack
    E.mu.mem_write(0x80EF0200, F(*c))
    E.call(S['OCC_occ_sphere'], args=(0x80EF0200, struct.unpack('<I', F(r))[0]))
    return E.mu.reg_read(UC_X86_REG_EAX) & 0xFF

def front(W):                                        # camera at the origin
    n = np.cross(W[:, 1] - W[:, 0], W[:, 2] - W[:, 0]); return W[(n * W.mean(1)).sum(1) < 0]

E.w32(S['OCC_occ_twosided'], 1)
if os.environ.get('TINY0'): E.mu.mem_write(S['OCC_occ_tiny_bsp'], F(0.0))   # (diagnosis: no tiny-triangle skip in the REAL raster)
TH, TV = math.tan(math.radians(35)), math.tan(math.radians(35)) * 720 / 1280
def truth(W, u, v):                                  # nearest hit of W through texel (u, v)'s centre -> q (0 = miss)
    s_ = (u + 0.5) / 256 * 2 * TH - TH; t_ = (v + 0.5) / 144 * 2 * TV - TV
    d = np.array([1.0, -s_, -t_]); best = np.inf
    e1, e2 = W[:, 1] - W[:, 0], W[:, 2] - W[:, 0]; p = np.cross(d, e2); det = (e1 * p).sum(1)
    inv = 1 / np.where(np.abs(det) < 1e-14, 1e-14, det); tv = -W[:, 0]; uu = (tv * p).sum(1) * inv
    q = np.cross(tv, e1); ww = (q @ d) * inv; tt = (e2 * q).sum(1) * inv
    ok = (uu >= 0) & (ww >= 0) & (uu + ww <= 1) & (tt > 0)
    return 0.0 if not ok.any() else 0.02 * 65535.0 / tt[ok].min()   # (d has x = 1: t = view depth)
diag = []
rows = []
for name, Wreal, Wsurf in objs:
    if Wsurf is not None:
        leak = 0.0 if 'aim' in name else 1.5
        boxes, info = O.build(Wsurf, N=48, leak=leak)
        PT = np.concatenate([O.box_tris(*b) for b in boxes]) if boxes else np.zeros((0, 3, 3))
    else:
        boxes, PT = [], np.zeros((0, 3, 3))
    cen = 0.5 * (Wreal.reshape(-1, 3).min(0) + Wreal.reshape(-1, 3).max(0))
    for dist in (6.0, 12.0, 25.0):
        for yaw in (0.0, 0.6, 1.3, 2.4):
            A = rotz(Wreal - cen, yaw) + [dist, 0, 0]; B = rotz(PT - cen, yaw) + [dist, 0, 0] if len(PT) else PT
            fa = front(A); fb = front(B) if len(B) else B
            ia, za = frame_raster(fa)
            pr = probes(A)
            ha = [call_sphere(c, r) for c, r in pr]
            ib, zb = frame_raster(fb) if len(fb) else frame_raster(np.zeros((0, 3, 3)))
            hb = [call_sphere(c, r) for c, r in pr]
            cov_a, cov_b = int((za > 0).sum()), int((zb > 0).sum())
            viol = int(((zb > 0) & ((za == 0) | (zb.astype(int) > za.astype(int)))).sum())
            if viol and os.environ.get('DIAG'):
                for v_, u_ in zip(*np.nonzero((zb > 0) & ((za == 0) | (zb.astype(int) > za.astype(int))))):
                    qt = truth(A, u_, v_)
                    diag.append(dict(obj=name, dist=dist, yaw=yaw, u=int(u_), v=int(v_), q_real_raster=int(za[v_, u_]), q_proxy=int(zb[v_, u_]), q_true=round(qt, 1),
                                     true_violation=bool(qt == 0 or zb[v_, u_] > qt + 1)))
            fh = sum(1 for x, y in zip(ha, hb) if y and not x); lost = sum(1 for x, y in zip(ha, hb) if x and not y)
            rows.append(dict(obj=name, dist=dist, yaw=yaw, tris_real=int(len(fa)), tris_proxy=int(len(fb)), boxes=len(boxes),
                             cov_real=cov_a, cov_proxy=cov_b, viol=viol, ins_real=ia, ins_proxy=ib,
                             probes=len(pr), hid_real=sum(ha), hid_proxy=sum(hb), false_hidden=fh, lost=lost))
    rs = [r for r in rows if r['obj'] == name]
    ca, cb = sum(r['cov_real'] for r in rs), sum(r['cov_proxy'] for r in rs)
    print('%-42s boxes %d | front tris real %5.0f proxy %4.1f | texels real %6d proxy %6d (%5.1f %%) viol %d | raster instr real %8.0f proxy %7.0f (%5.1f %%) | probes hidden real %4d proxy %4d false-hidden %d lost %d'
          % (name, len(boxes), np.mean([r['tris_real'] for r in rs]), np.mean([r['tris_proxy'] for r in rs]), ca // len(rs), cb // len(rs), 100.0 * cb / max(ca, 1),
             sum(r['viol'] for r in rs), np.mean([r['ins_real'] for r in rs]), np.mean([r['ins_proxy'] for r in rs]),
             100.0 * sum(r['ins_proxy'] for r in rs) / max(1, sum(r['ins_real'] for r in rs)),
             sum(r['hid_real'] for r in rs), sum(r['hid_proxy'] for r in rs), sum(r['false_hidden'] for r in rs), sum(r['lost'] for r in rs)))
# cost model: instructions = a + b x triangles + c x covered texels (least squares over every window)
X = np.array([[1, r['tris_real'], r['cov_real']] for r in rows] + [[1, r['tris_proxy'], r['cov_proxy']] for r in rows if r['tris_proxy']], float)
Y = np.array([r['ins_real'] for r in rows] + [r['ins_proxy'] for r in rows if r['tris_proxy']], float)
coef, *_ = np.linalg.lstsq(X, Y, rcond=None)
print('raster cost fit (cave instructions per window): %.0f + %.1f / front triangle + %.2f / covered texel  (R^2 %.3f)'
      % (coef[0], coef[1], coef[2], 1 - ((X @ coef - Y) ** 2).sum() / ((Y - Y.mean()) ** 2).sum()))
if diag:
    tv_ = [d for d in diag if d['true_violation']]
    print('DIAG: %d violating texels vs the real raster; vs the TRUE surface (texel-centre ray, 1 q unit slack): %d' % (len(diag), len(tv_)))
    for d in (tv_ or diag)[:12]: print('   ', d)
if _out: json.dump(dict(rows=rows, fit=coef.tolist(), diag=diag), open(_out, 'w'), indent=1)
