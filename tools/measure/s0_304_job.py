#!/usr/bin/env python3
"""s0_304_job.py - #304 (#218 B2): the GEAA face pass (sems_draw's sem_fd loop) split out of SW_KSET, on hardware. Wraps s0_291_job.py (same rig, scenes, stock profile,
rows) and adds the #304 columns from the rows of a t304 telem / ptagent build: S9_CAL = the face pass timed alone (cold), S9_S7E = the same pass run again right after (warm),
S9X_SITE0..4 = per frame faces (lo 16 bits) and faces read by sems_select (hi 16 bits) in total / surely front / surely back / ambiguous / none.
  python3 tools/measure/s0_304_job.py BUILD [s0_291_job.py options]     |     --analyse telemetry/s291/RUN"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import s0_291_job as M

CLS = ('all', 'front', 'back', 'ambig', 'none')


def extra(scene, res, blob):
    rows = M.parse(blob, res['nf']); tpu = float(res['tsc_per_us']); cal = res.get('cal', 0)
    pm = res.get('slow_pm') or 1000; f = pm / 1000.0 if pm > 1000 else 1.0
    def us(k, r): return max(0.0, r['c'][k] - r['n'][k] * cal) / tpu * f          # stock-CPU estimate, us
    def col(fn): return [fn(r) for r in rows]
    def p(v, q): return M.pct(v, q)
    def m(v): return sum(v) / float(len(v))
    kset, face, warm = col(lambda r: us('KSET', r)), col(lambda r: us('CAL', r)), col(lambda r: us('S7E', r))
    def xc(k): return col(lambda r: r['x'][k] / tpu * f)
    new_w, old_w = warm, xc('S7ENODES')
    rest = [a - b for a, b in zip(kset, face)]
    calls = col(lambda r: r['n']['KSET']); fcalls = col(lambda r: r['n']['CAL'])
    nf = col(lambda r: r['x']['SITE0'] & 0xFFFF); rd = col(lambda r: r['x']['SITE0'] >> 16)
    L = ['   #304 face pass [stock-CPU us/frame, p50 / p99 / mean] (scope overhead removed, x %.2f):' % f]
    for name, v in (('SW_KSET (sems_draw setup)', kset), ('  face pass, as run', face), ('  rest of the setup (node compositions etc.)', rest),
                    ('  A/B warm: old one-face loop', old_w), ('  A/B warm: new 4-face pass', new_w)):
        L.append('     %-46s %8.1f %8.1f %8.1f' % (name, p(v, 50), p(v, 99), m(v)))
    L.append('   draws/frame p50 %.0f (face-pass scopes %.0f); faces/frame p50 %.0f mean %.0f -> %.0f faces/draw' % (p(calls, 50), p(fcalls, 50), p(nf, 50), m(nf), sum(nf) / max(1.0, sum(calls))))
    n = float(sum(nf)) or 1.0
    L.append('   per face (stock-CPU cycles @733 MHz): as run %.0f; A/B warm: old %.0f, new %.0f; new saves %.0f us/frame mean (%.0f %% of the face pass)' % (
        sum(face) * 733.0 / n, sum(old_w) * 733.0 / n, sum(new_w) * 733.0 / n, (sum(old_w) - sum(new_w)) / len(rows), 100.0 * (1 - sum(new_w) / max(1e-9, sum(old_w)))))
    L.append('   face classes (share of faces; share of those read by sems_select):')
    for i, c in enumerate(CLS):
        tot = sum(r['x']['SITE%d' % i] & 0xFFFF for r in rows); rdn = sum(r['x']['SITE%d' % i] >> 16 for r in rows)
        L.append('     %-6s %6.1f %% of faces (%.0f/frame)   read %6.1f %% of its faces' % (c, 100.0 * tot / n, tot / float(len(rows)), 100.0 * rdn / tot if tot else 0))
    return '\n'.join(L) + '\n'


orig = M.analyse_scene
def analyse(scene, res, blob):
    txt, st, d = orig(scene, res, blob)
    return txt + extra(scene, res, blob), st, d
M.analyse_scene = analyse
_phase = M.phase
def phase(rig, a, scene, sc, pfile, out_dir, rel_dir, log=print):
    res, blob = _phase(rig, a, scene, sc, pfile, out_dir, rel_dir, log)
    try: res['shot'] = rig.hw.screenshot(fetch=True)                       # the paused scene, local only (never on GitHub)
    except Exception as e: res['shot'] = {'error': str(e)}
    return res, blob
M.phase = phase

if __name__ == '__main__':
    sys.exit(M.main())
