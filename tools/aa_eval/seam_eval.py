#!/usr/bin/env python3
"""seam_eval.py - task 031 (SEAM prototype stage 1): pass / kill of the stage-1 HW checklist items (docs/modules/geaa.md 5.6, task
) from the console readings of src/seam.c: `seam status` outputs of the old hw.py (JSON, its wrapper or its "result"; archived in #634 S9),
`seam fetch mode=probe|sweep` files of the old hw.py, and the capture scores of tools/aa_eval/score.py / crawl.py (with --mask). Offline only.
Renamed from task 028's seam2_eval.py: s4 / s4phys / s4kb / s5 are unchanged (the probe / sweep record layout is the same); s1 / s3 (the
stand-in's synthetic benches) are gone with seam2.c; s7 (the stand-in's proxy chain) is replaced by `cost`.

  seam_eval.py precheck STATUS.json                  item 1: 0x183FB5 = 75 14 (stock), the mirror's window rows non-zero, sk_mat 0, vchk < 0.01
  seam_eval.py smoke STATUS.json [--shots A0.bmp A.bmp B.bmp]   item 2: runs, no push error, the walker counters, no skip; A0 / A / B identical
  seam_eval.py build FIRST.json RELOAD.json [LATER.json]   RETIRED: v3 cache round-trip gate; returns INVALID. P2b uses v4 sections;
                                                     inspect chit / cmiss / cverify / crbytes / cpl and the v4 emulator gate.
  seam_eval.py align PROBE.json[+PROBE.json...] ...  item 4: pooled phase-0 residual of the BSP lines (>= 50 usable edges): pass <= 0.08 px
                                                     (no regression vs the stand-in's 0.0766), kill > 0.10
  seam_eval.py s4 / s4cams / s4phys / s4kb / s5 ...  task 028's items, unchanged (s5 = item 5: knee <= 0.012 with a plateau)
  seam_eval.py cost STATUS.json ... [--stock]        item 6 (9 with --stock: the 733 MHz box): BSP chain span <= 0.9 ms battle (kill > 1.5),
                                                     hook CPU <= 0.25 ms at 1.4 GHz (kill > 0.6); stock: <= 0.5 ms (kill > 1.0)
  seam_eval.py capture SCORE_b30.json SCORE_int1.json [SCORE_*.json ...] [--crawl CRAWL_b30.json]   item 7 (the first-capture gate, owner O6):
                                                     masked E (score.py --mask) of seam better than TFAA 1X by the close margin
                                                     max(0.03, 5%, noise) on b30 and int1; B not worse; masked crawl_rel better than TFAA's
  seam_eval.py selftest                              synthetic inputs through every item (the retired test_hw (#379) runs it)
Every item prints one JSON object with "verdict": PASS / KILL / BETWEEN / INVALID (the reading cannot decide; "why" says what to fix).
"""
import json, math, sys

S4_PASS, S4_KILL, S4_CAM = 0.045, 0.10, 0.01                                 # px (task 028's go / no-go line, s4)
AL_PASS, AL_KILL, AL_MIN = 0.08, 0.10, 50                                    # stage 1 item 4: no regression vs 0.0766 (session 4)
S5_KNEE = 0.012
S5_FLAT, S5_RISE = 0.02, 0.05
CH_PASS, CH_KILL = 0.9, 1.5                                                  # ms, BSP chain, battle (plan 5.4)
CPU_PASS, CPU_KILL = 0.25, 0.6                                               # ms hook CPU at 1.4 GHz (plan 5.6 item 6)
CPU_STOCK_PASS, CPU_STOCK_KILL = 0.5, 1.0                                    # ms, the stock 733 MHz box (item 9)
VCHK_MAX = 0.01
CLOSE_ABS, CLOSE_REL = 0.03, 0.05                                            # the close margin max(0.03, 5%, noise) (aa-harness 3.5)


def load(p):
    with open(p) as f: j = json.load(f)
    return j.get('result', j) if isinstance(j, dict) else j


def verdict(ok_pass, ok_kill, extra):
    extra['verdict'] = 'KILL' if ok_kill else 'PASS' if ok_pass else 'BETWEEN'
    return extra


def _sk(c): return {k: v for k, v in c.items() if k.startswith('sk_') and v}


# ---------------------------------------------------------------------------------------------------------------------- item 1
def precheck(st):
    c = st['st']; why = []
    if st.get('patch_183fb5') not in ('7514', None): why.append('0x183FB5 = %s, want 75 14 (a build with the retired 028b patch?)' % st.get('patch_183fb5'))
    if st.get('patch_183fb5') is None: why.append('0x183FB5 not read')
    vs = st.get('vsm') or {}
    if not vs.get('win_nonzero'): why.append('g_vsm_win is all zero (no window-begin upload seen: not in game?)')
    if c.get('sk_mat'): why.append('sk_mat = %d: the mirror rows failed vchk' % c['sk_mat'])
    v = st.get('vchk') or {}
    if not (v.get('xy', 99) < VCHK_MAX and v.get('z', 99) < VCHK_MAX): why.append('vchk %s >= %g (rows are not the world projection)' % (v, VCHK_MAX))
    if not st.get('on'): why.append('seam is not on (poke g_seam_force = 1 with xbx)')
    out = dict(item='precheck', patch=st.get('patch_183fb5'), vchk=v, sk_mat=c.get('sk_mat'), win_nonzero=vs.get('win_nonzero'), why=why)
    out['verdict'] = 'KILL' if why and any('vchk' in w or 'sk_mat' in w or 'zero' in w for w in why) else 'INVALID' if why else 'PASS'
    return out


# ---------------------------------------------------------------------------------------------------------------------- item 2
def smoke(st, shots=None):
    c = st['st']; why = []
    if c['runs'] == 0: why.append('SEAM never ran (skips: %s)' % _sk(c))
    for k in ('pusherr', 'vs_bad', 'd3dvs_bad', 'bad_idx'):
        if c.get(k): why.append('%s = %d' % (k, c[k]))
    sk = {k: v for k, v in _sk(c).items() if k != 'sk_wait'}
    if sk: why.append('skips counted: %s' % sk)
    if st.get('dbg') != 2: why.append('seam_dbg is %s, the smoke runs with colour writes off (seam set mode=dbg v=2)' % st.get('dbg'))
    out = dict(item='smoke', runs=c['runs'], draws=c['draws'], lines_mean=st.get('lines_mean'), vs_ok=c['vs_ok'], vs_reset=c['vs_reset'],
               linewidth=st.get('linewidth'), edgeaa=c.get('edgeaa'))
    if shots:
        try:
            from PIL import Image, ImageChops
            im = [Image.open(p).convert('RGB') for p in shots]
            bbs = [ImageChops.difference(im[0], x).getbbox() for x in im[1:]]
            out['shots_identical'] = all(b is None for b in bbs)
            for nm, b in zip(shots[1:], bbs):
                if b: why.append('%s differs from %s in %s (a state leak, or the scene moved)' % (nm, shots[0], b))
        except ImportError: out['shots_identical'] = None
    out['why'] = why
    out['verdict'] = 'KILL' if any(k in w for w in why for k in ('pusherr', 'vs_bad', 'd3dvs_bad', 'bad_idx', 'differs')) else 'INVALID' if why else 'PASS'
    return out


# ---------------------------------------------------------------------------------------------------------------------- item 3
def build(first, reload_, later=None):
    """Keep the old CLI callable, with an explicit retirement result for either old or P1 captures."""
    return dict(item='build', verdict='INVALID', retired=True,
                why=['The v3 cache round-trip gate is retired. P2b uses a different v4 section format; '
                     'inspect build.chit / cmiss / cverify / crbytes / cpl and the v4 emulator gate; this command only described v3.'])


# ---------------------------------------------------------------------------------------------------------------------- item 4
def align(ds):
    """one pooled frame at phase 0 (several views at the same phase, distinct edges): the stage-1 gate"""
    f = s4_frame(ds[0] if len(ds) == 1 else pool(ds))
    out = dict(item='align', frame=f, thresholds=dict(pass_px=AL_PASS, kill_px=AL_KILL, min_edges=AL_MIN))
    if not f['n']: return dict(out, verdict='INVALID', why=[f['why']])
    if not 0.2 <= f['inside_frac'] <= 0.8: return dict(out, verdict='INVALID', why=['I / L = %.2f: the alpha test does not gate the count' % f['inside_frac']])
    if f['residual'] > 0.5: return dict(out, verdict='INVALID', why=['residual %.2f > 0.5: a side convention error, not a misalignment' % f['residual']])
    if f['n'] < AL_MIN: return dict(out, verdict='INVALID', why=['only %d usable edges (want >= %d: pool more views at phase 0)' % (f['n'], AL_MIN)])
    out['residual'] = f['residual']
    return verdict(f['residual'] <= AL_PASS, f['residual'] > AL_KILL, out)


# ---------------------------------------------------------------------------------------------------------------------- S4
def s4_frame(d, omax=0.02):
    recs = [r for r in d['records'] if r['L'] not in (0, 0xFFFFFFFF) and 0xFFFFFFFF not in (r['A'], r['B'], r['I'], r['O'])]
    used = [r for r in recs if r['L'] >= 10 and r['O'] <= omax * r['L']]
    A = [0.0] * 4; B = [0.0] * 4; L = [0.0] * 4; I = 0.0; Lt = 0.0
    for r in used:
        A[r['cls']] += r['A']; B[r['cls']] += r['B']; L[r['cls']] += r['L']; I += r['I']; Lt += r['L']
    if not used: return dict(n=0, why='no usable edge (all occluded / empty)')
    oy = (-(A[0] - B[0]) + (A[1] - B[1])) / max(L[0] + L[1], 1)              # align_probe.estimate (design 3.2)
    ox = (-(A[2] - B[2]) + (A[3] - B[3])) / max(L[2] + L[3], 1)
    mad = sum(A[k] + B[k] for k in range(4)) / max(sum(L), 1)
    return dict(n=len(used), n_read=len(recs), n_occluded=sum(1 for r in recs if r['O'] > omax * r['L']), ox=round(ox, 4), oy=round(oy, 4),
                residual=round(mad, 4), inside_frac=round(I / Lt, 3), per_class=[dict(A=A[k], B=B[k], L=L[k]) for k in range(4)])


def pool(ds):
    """task 028c: one S4 frame from several probe fetches at the SAME phase (other views of the session: the phase is one constant,
    per-edge errors are independent). A record seen twice (same edge and screen ends: the same paused view probed again; the counts
    are deterministic) is kept once, so pooling never inflates n."""
    seen = set(); recs = []
    for d in ds:
        for r in d['records']:
            k = (r.get('edge'), r.get('x0'), r.get('y0'), r.get('x1'), r.get('y1'))
            if k not in seen: seen.add(k); recs.append(r)
    return dict(kind='probe', records=recs, pooled=len(ds))


def s4(ds, phase=(0.0, 0.0)):
    fr = [s4_frame(d) for d in ds]
    why = []
    for f in fr:
        if not f['n']: why.append(f['why'])
        elif not 0.2 <= f['inside_frac'] <= 0.8: why.append('I / L = %.2f: the alpha test does not gate the zpass count (or the side LUT is wrong): the probe cannot measure' % f['inside_frac'])
        elif f['residual'] > 0.5: why.append('residual %.2f > 0.5: more than half the fragments on the wrong side, outside the ruler\'s range '
                                             '(it reads |offset| only up to 0.5 px): a side / half-pixel convention error, not a misalignment' % f['residual'])
        elif f['n'] < 50: why.append('only %d usable edges (want >= 50; seam set mode=lmin smaller, or another view)' % f['n'])
    out = dict(item='S4', frames=fr, thresholds=dict(pass_px=S4_PASS, kill_px=S4_KILL))
    if why: out.update(verdict='INVALID', why=why); return out
    f0 = fr[0]
    out['suggested_phase'] = [round(phase[0] - f0['ox'], 4), round(phase[1] - f0['oy'], 4)]
    out['next'] = 'set the seam phase x=%g y=%g (xbx poke), then run the probe and fetch it: the corrected frame gives the residual' % tuple(out['suggested_phase'])
    if len(fr) == 1:
        out['verdict'] = 'BETWEEN'; out['why'] = ['one frame: this is the phase measurement; the gate is the residual of the corrected frame'] if f0['residual'] <= S4_KILL else []
        if f0['residual'] > S4_KILL and abs(f0['ox']) < 0.02 and abs(f0['oy']) < 0.02:
            out['verdict'] = 'KILL'; out['why'] = ['residual %.3f px with no phase offset to correct: misalignment is per edge (scatter)' % f0['residual']]
        return out
    last = fr[-1]
    out['residual'] = last['residual']
    return verdict(last['residual'] <= S4_PASS, last['residual'] > S4_KILL, out)


def _det3(M):
    return (M[0][0] * (M[1][1] * M[2][2] - M[1][2] * M[2][1]) - M[0][1] * (M[1][0] * M[2][2] - M[1][2] * M[2][0])
            + M[0][2] * (M[1][0] * M[2][1] - M[1][1] * M[2][0]))


def _solve3(M, v):
    d = _det3(M)
    return [_det3([[v[i] if j == k else M[i][j] for j in range(3)] for i in range(3)]) / d for k in range(3)]


def _ray(R, x, y, W, H):
    """task 028d: the world point of screen point (x, y) (the probe record's frame, sm_scr: x = W/2 + 0.5 + W/2 x_ndc, the phase
    pokes NOT included) at clip w, as P0 + w P1."""
    nx = (x - W / 2.0 - 0.5) / (W / 2.0); ny = -(y - H / 2.0 - 0.5) / (H / 2.0)
    M = [[R[0][j] - nx * R[3][j] for j in range(3)], [R[1][j] - ny * R[3][j] for j in range(3)], [R[3][j] for j in range(3)]]
    P0 = _solve3(M, [-(R[0][3] - nx * R[3][3]), -(R[1][3] - ny * R[3][3]), -R[3][3]])
    P1 = _solve3(M, [0.0, 0.0, 1.0])
    return P0, P1


def _usable(r, omax=0.02):
    return r['L'] not in (0, 0xFFFFFFFF) and 0xFFFFFFFF not in (r['A'], r['B'], r['I'], r['O']) and r['L'] >= 10 and r['O'] <= omax * r['L']


def s4_world(d, st):
    """the probe's usable records in world space, under the LEVEL-EDGE assumption (both ends at the same world z: b30's floor / ledge /
    wall-top edges). The record has the two screen ends and the MEAN clip w; z(w_a) = z(w_b) and w_a + w_b = 2 w split it. A wrong
    assumption shows as records of one physical edge that do not meet across views (s4phys clusters)."""
    R = st['rows']; W = st['st'].get('w') or 1280; H = st['st'].get('h') or 720
    out = []
    for r in d['records']:
        if not _usable(r): continue
        a0, a1 = _ray(R, r['x0'], r['y0'], W, H); b0, b1 = _ray(R, r['x1'], r['y1'], W, H)
        den = a1[2] + b1[2]
        if abs(den) < 1e-9: continue
        wa = (b0[2] - a0[2] + b1[2] * 2.0 * r['w']) / den; wb = 2.0 * r['w'] - wa
        e = dict(r); e['wa'], e['wb'] = wa, wb
        e['Pa'] = [a0[k] + wa * a1[k] for k in range(3)]; e['Pb'] = [b0[k] + wb * b1[k] for k in range(3)]
        dx, dy = r['x1'] - r['x0'], r['y1'] - r['y0']; ax = abs(dx) < abs(dy)
        e['slope'] = (dx / dy) if ax else (dy / dx)
        # hypothesis check: texcoords interpolated screen-linearly (no perspective correction): the LUT point slides along the line by
        # lambda' - lambda (lambda' = lambda r / (1 - lambda + lambda r), r = w_b / w_a); the side error is |slope| x that shift (px)
        rr = wb / wa if wa > 0 else 1.0
        e['interp_px'] = abs(e['slope']) * r['len'] * sum(abs(l * rr / (1 - l + l * rr) - l) for l in (i / 50.0 for i in range(51))) / 51.0
        out.append(e)
    return out


def s4phys(pairs, tol=0.2, wnear=25.0):
    """task 028d: S4 records grouped by PHYSICAL edge across views (PROBE.json@STATUS.json pairs, the status of the same build / view:
    its clip rows). Per physical edge: views, class, depth, A / L and B / L (B - A > 0: something at the face's depth beyond our line),
    residual; the pooled residual with each physical edge once, the share of the worst edge. Diagnostic only: the S4 gate is s4."""
    seen = set(); E = []
    for d, st in pairs:
        for e in s4_world(d, st):
            k = (e.get('edge'), e['x0'], e['y0'], e['x1'], e['y1'])
            if k not in seen: seen.add(k); E.append(e)
    dist = lambda p, q: math.sqrt(sum((p[i] - q[i]) ** 2 for i in range(3)))
    C = []
    for e in E:
        for c in C:
            p, q = c['P']
            if (dist(e['Pa'], p) < tol and dist(e['Pb'], q) < tol) or (dist(e['Pa'], q) < tol and dist(e['Pb'], p) < tol):
                c['m'].append(e); break
        else: C.append(dict(P=(e['Pa'], e['Pb']), m=[e]))
    rows = []
    for c in C:
        m = c['m']; L = float(sum(e['L'] for e in m)); A = sum(e['A'] for e in m); B = sum(e['B'] for e in m)
        rows.append(dict(n=len(m), mis=A + B, _m=m, cls=sorted({e['cls'] for e in m}), z=round(0.5 * (c['P'][0][2] + c['P'][1][2]), 3),
                         ends=[[round(v, 2) for v in c['P'][0]], [round(v, 2) for v in c['P'][1]]],
                         w=round(sum(e['w'] for e in m) / len(m), 2), slope=round(sum(abs(e['slope']) for e in m) / len(m), 3),
                         A_L=round(A / L, 4), B_L=round(B / L, 4), residual=round((A + B) / L, 4), face_beyond=round((B - A) / L, 4),
                         views=[round((e['A'] + e['B']) / float(e['L']), 3) for e in m], interp_px=round(sum(e['interp_px'] for e in m) / len(m), 3),
                         edges=sorted({e.get('edge') for e in m})))
    rows.sort(key=lambda r: r['w'])
    for i, r in enumerate(rows): r['id'] = 'P%02d' % i
    tot = lambda es: (sum(e['A'] + e['B'] for e in es) / float(sum(e['L'] for e in es))) if es else None
    worst = max(rows, key=lambda r: r['mis']) if rows else None             # the physical edge with the most mismatched fragments
    if worst:
        wsh = worst['mis'] / float(max(sum(r['mis'] for r in rows), 1))
        rest = [e for e in E if not any(e is q for q in worst['_m'])]
    for r in rows: del r['_m'], r['mis']
    near = [e for e in E if e['w'] < wnear]; far = [e for e in E if e['w'] >= wnear]
    out = dict(item='S4-physical', records=len(E), physical_edges=len(rows), multi_view=sum(1 for r in rows if r['n'] > 1),
               residual_pooled=tot(E) and round(tot(E), 4),
               residual_per_physical_edge=rows and round(sum(r['residual'] for r in rows) / len(rows), 4),
               near=dict(n=len(near), residual=tot(near) and round(tot(near), 4)), far=dict(n=len(far), residual=tot(far) and round(tot(far), 4)),
               per_class={k: round(tot([e for e in E if e['cls'] == k]), 4) for k in range(4) if any(e['cls'] == k for e in E)},
               worst=worst and dict(id=worst['id'], share_of_mismatches=round(wsh, 3), residual_without=round(tot(rest), 4) if rest else None),
               interp_hypothesis_max_px=rows and max(r['interp_px'] for r in rows), edges=rows, verdict='DIAGNOSTIC',
               note='not a gate (the S4 verdict is s4); the same physical edge in several views is not independent (review F6)')
    return out


def s4kb(items, kref=0.03):
    """task 028d: the push-back sweep on ONE paused view (same build, phase, records): KB=PROBE.json per probe. The probe's B counts
    predicted-background pixels whose depth is < (1 + kb) x the line's; A predicted-face pixels deeper than that. Per edge: B / L
    falling with kb = what lies beyond the line is BEHIND it by about kb (a depth gap the ruler reads as misalignment: instrument);
    B / L flat down to the smallest kb = it is at the face's depth (real misregistration, or geometry Halo draws that the edge set
    lacks); A / L rising at small kb = the face recedes from the line (the other instrument side)."""
    items = sorted(items, key=lambda t: t[0])
    ks = [k for k, _ in items]
    kr = min(ks, key=lambda k: abs(k - kref)); klo = ks[0]
    per = {}
    for k, d in items:
        for r in d['records']:
            key = (r.get('edge'), r['x0'], r['y0'], r['x1'], r['y1'])
            per.setdefault(key, {})[k] = r
    rows = []
    for key, m in per.items():
        if len(m) < 2 or kr not in m or klo not in m or not all(_usable(r) for r in m.values()): continue
        L = float(m[kr]['L'])
        bl = {k: m[k]['B'] / float(m[k]['L']) for k in m}; al = {k: m[k]['A'] / float(m[k]['L']) for k in m}
        noise = max(0.02, 2.0 / L)
        diag = 'aligned'
        if bl[kr] - al[kr] >= max(0.06, 3.0 / L):
            diag = 'depth_gap' if bl[klo] <= 0.5 * bl[kr] else 'coplanar' if bl[klo] >= bl[kr] - noise else 'mixed'
        elif al[klo] - al[kr] >= max(0.03, 3.0 / L): diag = 'face_recedes'
        elif (bl[kr] + al[kr]) >= 0.06: diag = 'two_sided'
        rows.append(dict(edge=key[0], cls=m[kr]['cls'], w=round(m[kr]['w'], 2), L=int(L), diag=diag,
                         B_L={str(k): round(bl[k], 4) for k in sorted(bl)}, A_L={str(k): round(al[k], 4) for k in sorted(al)}))
    res = {}
    for k, d in items:
        sel = [r for r in d['records'] if any(e['edge'] == r.get('edge') for e in rows)]
        Lt = sum(r['L'] for r in sel)
        res[str(k)] = round(sum(r['A'] + r['B'] for r in sel) / float(Lt), 4) if Lt else None
    cnt = {}
    for r in rows: cnt[r['diag']] = cnt.get(r['diag'], 0) + 1
    return dict(item='S4-kb', kb=ks, kb_ref=kr, edges=rows, residual_by_kb=res, diagnosis=cnt, verdict='DIAGNOSTIC' if rows else 'INVALID',
                why=[] if rows else ['no edge usable in the reference and the smallest kb (same view, same build?)'],
                note='not a gate: it says whether the one-sided error is the ruler (depth_gap / face_recedes) or the geometry (coplanar)')


def s4_cameras(ds):
    """(px, py) from several frame-1 probes at different camera positions: equal within 0.01 px"""
    fr = [s4_frame(d) for d in ds]
    xs = [f['ox'] for f in fr if f['n']]; ys = [f['oy'] for f in fr if f['n']]
    sp = max(max(xs) - min(xs), max(ys) - min(ys)) if xs else None
    return dict(item='S4-cameras', ox=xs, oy=ys, spread=sp, verdict='PASS' if sp is not None and sp <= S4_CAM else 'BETWEEN' if sp is not None else 'INVALID')


# ---------------------------------------------------------------------------------------------------------------------- S5
def s5(d):
    L = d['all']; c = d['counts']; ks = d['k']
    if not L or L == 0xFFFFFFFF or 0xFFFFFFFF in c: return dict(item='S5', verdict='INVALID', why=['sweep counts missing (timeout)'])
    f = [x / L for x in c]
    top = f[-1]
    knee = next((k for k, v in zip(ks, f) if v >= 0.9 * top), None) if top > 0 else None
    s_lo = (f[2] - f[0]) / (ks[2] - ks[0]) if ks[2] > ks[0] else 0.0
    s_hi = (f[5] - f[4]) / (ks[5] - ks[4]) if ks[5] > ks[4] else 0.0
    rise = f[5] - f[4]                                                       # absolute rise over the last step (review F2)
    plateau = s_lo > 0 and s_hi <= 0.25 * s_lo or (s_lo <= 0 and abs(s_hi) < 1e-3) or rise <= S5_FLAT + 1e-9
    keeps_rising = rise > S5_RISE and not (s_lo > 0 and s_hi <= 0.25 * s_lo)
    out = dict(item='S5', fractions=[round(x, 4) for x in f], k=ks, knee=knee, slope_0_004=round(s_lo, 3), slope_016_03=round(s_hi, 3), last_step_rise=round(rise, 4), plateau=plateau,
               not_measured='lines over culler-hidden triangles at k 0.03 (stage 1 never draws them: the culler-hidden skip)')
    return verdict(plateau and knee is not None and knee <= S5_KNEE, not plateau and keeps_rising, out)




# ---------------------------------------------------------------------------------------------------------------------- item 6 / 9
def cost(sts, stock=False):
    rows = []
    for s in sts:
        sp = s.get('spans') or {}; c = s['st']; cu = s.get('cpu_us') or {}
        if 'chain' not in sp: continue
        rows.append(dict(chain_ms=round(sp['chain']['mean'] / 1000.0, 3), chain_max_ms=round(sp['chain']['max'] / 1000.0, 3),
                         lines_ms=round(sp.get('lines', {}).get('mean', 0) / 1000.0, 3), state_ms=round(sp.get('state', {}).get('mean', 0) / 1000.0, 3),
                         lines_mean=round(c['lines_sum'] / c['runs'], 1) if c['runs'] else 0, lines_max=c['lines_max'], capped=c['capped'],
                         cand=c.get('cand'), hook_cpu_ms=round((cu.get('hook_mean') or 0) / 1000.0, 3), hook_cpu_max_ms=round((cu.get('hook_max') or 0) / 1000.0, 3),
                         gather_ms=round((cu.get('gather_mean') or 0) / 1000.0, 3), select_ms=round((cu.get('select_mean') or 0) / 1000.0, 3), n=sp['chain']['n'],
                         need=s['build'].get('need')))
    if not rows: return dict(item='cost', verdict='INVALID', why=['no status with the chain span filled (seam on, telem build, a few seconds)'])
    ch = max(r['chain_ms'] for r in rows); cpu = max(r['hook_cpu_ms'] for r in rows)
    cp, ck = (CPU_STOCK_PASS, CPU_STOCK_KILL) if stock else (CPU_PASS, CPU_KILL)
    out = dict(item='cost' + (' (stock box)' if stock else ''), windows=rows, chain_ms=ch, hook_cpu_ms=cpu,
               thresholds=dict(chain_pass=CH_PASS, chain_kill=CH_KILL, cpu_pass=cp, cpu_kill=ck))
    why = []
    if any(r['need'] for r in rows): why.append('the set was still growing in a window (need > 0): its build CPU is in the hook time; measure after growth')
    if stock: v = verdict(cpu <= cp, cpu > ck, out)
    else: v = verdict(ch <= CH_PASS and cpu <= cp, ch > CH_KILL or cpu > ck, out)
    if why: v['load_warnings'] = why
    return v


# ---------------------------------------------------------------------------------------------------------------------- item 7
def _close(t, noise=0.0): return max(CLOSE_ABS, CLOSE_REL * abs(t), noise)


def capture(scores, crawls=()):
    """score.py --mask results per scene (entries seam / tfaa1x / noaa / msaa2x, each with edge_mask / b_change / b_hf) and crawl.py --mask
    results. Gate (plan 5.6 item 7, owner O6): b30 and int1 masked E better than TFAA by the close margin; B not worse; masked crawl better."""
    rows = {}; why = []
    for sc in scores:
        nm = sc.get('scene') or sc.get('set') or '?'
        e = sc['entries']; m = sc.get('mask') or {}
        if 'seam' not in e or not any(k.startswith('tfaa') for k in e) or 'edge_mask' not in e['seam']:
            why.append('%s: no seam / tfaa1x entry with masked metrics (score.py --mask / a seam_mask capture)' % nm); continue
        t = next(k for k in e if k.startswith('tfaa'))
        noise = m.get('noise_margin', 0.0) or 0.0
        mg = _close(e[t]['edge_mask'], noise)
        r = dict(seam_edge_mask=e['seam']['edge_mask'], tfaa_edge_mask=e[t]['edge_mask'], margin=round(mg, 4),
                 seam_b_change=e['seam']['b_change'], tfaa_b_change=e[t]['b_change'], seam_b_hf=e['seam']['b_hf'], tfaa_b_hf=e[t]['b_hf'],
                 mask_px=m.get('px'), whole_static=dict(seam=e['seam'].get('static'), tfaa=e[t].get('static')))
        r['masked_better'] = e['seam']['edge_mask'] < e[t]['edge_mask'] - mg
        r['b_ok'] = e['seam']['b_change'] <= e[t]['b_change'] + 1e-4 and e['seam']['b_hf'] <= e[t]['b_hf'] + 1e-4
        rows[nm] = r
    gate = [k for k in rows if any(g in k for g in ('b30', 'int1'))]
    have = {g: [k for k in gate if g in k] for g in ('b30', 'int1')}
    ok_gate = all(have.values())                      # (review F9: one of EACH, not any two files naming b30 / int1)
    if not ok_gate: why.append('the gate needs a b30 and an int1 score (have %s)' % sorted(rows))
    mot = []
    for cr in crawls:
        e = cr['entries']; t = next((k for k in e if k.startswith('tfaa')), None)
        if 'seam' in e and t and 'crawl_rel_mask' in e['seam']:
            mot.append(dict(scene=cr.get('scene'), seam=e['seam']['crawl_rel_mask'], tfaa=e[t]['crawl_rel_mask'], better=e['seam']['crawl_rel_mask'] < e[t]['crawl_rel_mask']))
        else: why.append('crawl %s: no masked crawl for seam / tfaa1x (crawl.py --mask-mode seam_mask)' % cr.get('scene'))
    out = dict(item='capture', scenes=rows, motion=mot, gate_scenes=gate, why=why)
    if not ok_gate: out['verdict'] = 'INVALID'; return out
    passed = all(rows[k]['masked_better'] and rows[k]['b_ok'] for k in gate) and all(m_['better'] for m_ in mot) and mot
    killed = any(not rows[k]['masked_better'] for k in gate)
    out['verdict'] = 'KILL' if killed else 'PASS' if passed else 'BETWEEN'
    if killed: out['note'] = 'design loop (owner O6): exact edges do not beat TFAA on the pixels they own; back to the owner before stage 2'
    return out


# ---------------------------------------------------------------------------------------------------------------------- selftest
def _synth_probe(off, sigma, n=200, seed=1):
    import random
    rnd = random.Random(seed); recs = []
    for e in range(n):
        cls = e % 4; Ln = rnd.randint(40, 200)
        o = (off[1] if cls < 2 else off[0]) + rnd.gauss(0, sigma)
        sgn = 1 if cls in (0, 2) else -1                                      # face on +minor (0, 2) / -minor (1, 3)
        t = o * sgn                                                           # offset toward the face
        A = round(Ln * max(0.0, -t)); B = round(Ln * max(0.0, t))            # away from the face: predicted-inside background
        recs.append(dict(A=A, B=B, I=Ln // 2, L=Ln, O=0, cls=cls, len=Ln, x0=0, y0=0, x1=0, y1=0, w=1.0, edge=e))
    return dict(kind='probe', records=recs)


def _synth_rows(P, yaw, pitch, W=1280, H=720, n=0.0625, f=1024.0, vfov=0.8397):
    """clip rows of a Halo-like camera (as emu_gpu cam_rows) and the status / probe-record helpers for the 028d tests"""
    F = (math.cos(pitch) * math.cos(yaw), math.cos(pitch) * math.sin(yaw), math.sin(pitch))
    U = (-math.sin(pitch) * math.cos(yaw), -math.sin(pitch) * math.sin(yaw), math.cos(pitch))
    Rr = (F[1] * U[2] - F[2] * U[1], F[2] * U[0] - F[0] * U[2], F[0] * U[1] - F[1] * U[0])
    sy = 1 / math.tan(vfov / 2); sx = sy * H / W; A = f / (f - n); Bz = -n * f / (f - n)
    d = lambda a, b: sum(x * y for x, y in zip(a, b))
    return [[sx * c for c in Rr] + [-sx * d(Rr, P)], [sy * c for c in U] + [-sy * d(U, P)], [A * c for c in F] + [-A * d(F, P) + Bz], list(F) + [-d(F, P)]]


def _synth_rec(R, a, b, edge, W=1280, H=720, **cnt):
    c = lambda p: [sum(R[k][i] * p[i] for i in range(3)) + R[k][3] for k in range(4)]
    s = lambda q: (W / 2.0 + 0.5 + W / 2.0 * q[0] / q[3], H / 2.0 + 0.5 - H / 2.0 * q[1] / q[3])
    ca, cb = c(a), c(b); sa, sb = s(ca), s(cb)
    r = dict(A=1, B=1, I=50, L=100, O=0, cls=0, len=int(math.hypot(sb[0] - sa[0], sb[1] - sa[1])), x0=sa[0], y0=sa[1], x1=sb[0], y1=sb[1],
             w=0.5 * (ca[3] + cb[3]), edge=edge)
    r.update(cnt)
    return r


def _st(**kw):
    c = {k: 0 for k in ('runs', 'draws', 'vs_ok', 'vs_reset', 'vs_bad', 'd3dvs_bad', 'pusherr', 'bad_idx', 'sk_mat', 'sk_busy', 'sk_wait',
                        'edgeaa', 'lines_sum', 'lines_max', 'capped', 'cand')}
    b = {k: 0 for k in ('verts', 'edges', 'faces', 'tris', 'need', 'full', 'bytes', 'H', 'fence_to', 'cpl', 'pre', 'prefail', 'prewhy', 'arused', 'arpeak', 'arbud')}
    st = dict(st=c, build=b, on=1, dbg=2, patch_183fb5='7514', vsm=dict(win_nonzero=True), vchk=dict(xy=1e-7, z=1e-7), spans={}, cpu_us={})
    for k, v in kw.items():
        if k in c: c[k] = v
        elif k in b: b[k] = v
        else: st[k] = v
    return st


def selftest():
    out = []
    ok = lambda name, c: out.append((name, bool(c)))
    ok('precheck pass', precheck(_st())['verdict'] == 'PASS')
    ok('precheck kill on vchk', precheck(_st(vchk=dict(xy=0.5, z=0.0)))['verdict'] == 'KILL')
    ok('precheck invalid on the 028b patch bytes', precheck(_st(patch_183fb5='9090'))['verdict'] == 'INVALID')
    ok('smoke pass', smoke(_st(runs=1800, draws=12000, vs_ok=1800))['verdict'] == 'PASS')
    ok('smoke kill on a shader desync', smoke(_st(runs=1800, vs_bad=2))['verdict'] == 'KILL')
    ok('smoke invalid with colour writes on', smoke(_st(runs=1800, dbg=0))['verdict'] == 'INVALID')
    f = _st(verts=19000, edges=52000, faces=35000, tris=35000, cpl=1, pre=1)
    ok('v3 build gate retired with P1 captures (no cache keys)', build(f, f, f)['verdict'] == 'INVALID')
    ok('v3 build gate retired with legacy captures', build(dict(build=dict(cache_read=0)), dict(build=dict(cache_read=1)))['retired'])
    p1 = _synth_probe((0.0, 0.0), 0.06, n=60, seed=3)
    ok('align pass at 0.06 px scatter (pooled 60)', align([p1])['verdict'] == 'PASS')
    ok('align kill at 0.2 px scatter', align([_synth_probe((0.0, 0.0), 0.2, n=60, seed=4)])['verdict'] == 'KILL')
    ok('align invalid with 30 edges', align([_synth_probe((0.0, 0.0), 0.02, n=30, seed=5)])['verdict'] == 'INVALID')
    p2 = _synth_probe((0.0, 0.0), 0.06, n=30, seed=6); p3 = _synth_probe((0.0, 0.0), 0.06, n=30, seed=7)
    for rr in p3['records']: rr['edge'] += 1000
    ok('align pools two views at phase 0', align([p2, p3])['frame']['n'] == 60)
    ok('s5 pass (unchanged)', s5(dict(all=1000, counts=[400, 700, 850, 900, 910, 912], k=[0, 0.002, 0.004, 0.008, 0.016, 0.03]))['verdict'] == 'PASS')
    w = lambda ch, cpu, need=0: _st(runs=900, lines_sum=900 * 1400, lines_max=1700, need=need, spans=dict(chain=dict(mean=ch * 1000, max=ch * 1200, n=900),
                                                                                                       lines=dict(mean=ch * 800, n=900)),
                                    cpu_us=dict(hook_mean=cpu * 1000, hook_max=cpu * 1500, gather_mean=cpu * 400, select_mean=cpu * 400))
    ok('cost pass', cost([w(0.6, 0.2), w(0.7, 0.22)])['verdict'] == 'PASS')
    ok('cost kill on the chain', cost([w(1.6, 0.2)])['verdict'] == 'KILL'); ok('cost kill on the CPU', cost([w(0.6, 0.7)])['verdict'] == 'KILL')
    ok('cost between', cost([w(1.2, 0.2)])['verdict'] == 'BETWEEN')
    ok('cost stock: 0.45 ms pass, 1.1 kill', cost([w(0.6, 0.45)], stock=True)['verdict'] == 'PASS' and cost([w(0.6, 1.1)], stock=True)['verdict'] == 'KILL')
    ok('cost warns while growing', 'load_warnings' in cost([w(0.6, 0.2, need=500)]))
    sc = lambda nm, se, tf, bs=0.001: dict(scene=nm, mask=dict(px=40000, noise_margin=0.0), entries=dict(
        seam=dict(edge_mask=se, b_change=bs, b_hf=0.0, static=0.9), tfaa1x=dict(edge_mask=tf, b_change=0.01, b_hf=0.002, static=0.88),
        noaa=dict(edge_mask=1.0, b_change=0.0, b_hf=0.0)))
    cr = dict(scene='b30_battle', entries=dict(seam=dict(crawl_rel_mask=0.5), tfaa1x=dict(crawl_rel_mask=0.8)))
    ok('capture pass', capture([sc('b30_battle', 0.5, 0.8), sc('int1', 0.45, 0.82)], [cr])['verdict'] == 'PASS')
    ok('capture kill (int1 inside the margin)', capture([sc('b30_battle', 0.5, 0.8), sc('int1', 0.80, 0.82)], [cr])['verdict'] == 'KILL')
    ok('capture between (B worse)', capture([sc('b30_battle', 0.5, 0.8, bs=0.05), sc('int1', 0.45, 0.82)], [cr])['verdict'] == 'BETWEEN')
    ok('capture invalid without int1', capture([sc('b30_battle', 0.5, 0.8)], [cr])['verdict'] == 'INVALID')
    ok('capture invalid with two b30 scores and no int1 (review F9)', capture([sc('b30_battle', 0.5, 0.8), sc('b30_ledge', 0.5, 0.8)], [cr])['verdict'] == 'INVALID')
    return out


def main(argv):
    if not argv: sys.exit(__doc__)
    cmd, rest = argv[0], argv[1:]
    opt = {}
    for flag in ('--shots', '--phase', '--crawl'):
        if flag in rest:
            i = rest.index(flag); j = i + 1
            while j < len(rest) and not rest[j].startswith('--'): j += 1
            opt[flag] = rest[i + 1:j]; rest = rest[:i] + rest[j:]
    stock = '--stock' in rest; rest = [x for x in rest if x != '--stock']
    ph = tuple(float(x) for x in opt['--phase'][0].split(',')) if '--phase' in opt else (0.0, 0.0)
    if cmd == 'selftest':
        res = selftest(); print(json.dumps(res)); return 0 if all(v for _, v in res) else 1
    if cmd == 'precheck': r = precheck(load(rest[0]))
    elif cmd == 'smoke': r = smoke(load(rest[0]), opt.get('--shots'))
    elif cmd == 'build': r = build(load(rest[0]), load(rest[1]), load(rest[2]) if len(rest) > 2 else None)
    elif cmd == 'align': r = align([load(q) for p in rest for q in p.split('+')])
    elif cmd == 's4': r = s4([pool([load(q) for q in p.split('+')]) if '+' in p else load(p) for p in rest], ph)
    elif cmd == 's4cams': r = s4_cameras([load(p) for p in rest])
    elif cmd == 's4phys': r = s4phys([(load(p.split('@')[0]), load(p.split('@')[1])) for p in rest])
    elif cmd == 's4kb': r = s4kb([(float(p.split('=')[0]), load(p.split('=', 1)[1])) for p in rest])
    elif cmd == 's5': r = s5(load(rest[0]))
    elif cmd == 'cost': r = cost([load(p) for p in rest], stock)
    elif cmd == 'capture': r = capture([load(p) for p in rest], [load(p) for p in opt.get('--crawl', [])])
    else: sys.exit(__doc__)
    print(json.dumps(r, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
