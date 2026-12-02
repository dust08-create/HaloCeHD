#!/usr/bin/env python3
"""scall286_read.py DIR TAG SCENE [MODE ...] - #286: the dumps of scall286_job.py (telemetry/286/<tag>_<scene>_<mode>.bin / .json, the psub_read.py format: hist [3][1024] u32 then
trace records {tick, x, y, z, call cycles, class, vz, flags}) for the a10 stairs (scene a10_stairs) and the b30 ride (b30_ride). Per mode: min / max / end z, the xy path length,
the player-call cost p50 / p99 / max in us (exact, from the trace; tsc_per_us from the json, else 733.33); against the first mode (stock): the largest |dz| and xy separation over the ticks
both traces hold, the first tick they differ by more than 1e-4, and the z at ticks 30, 60, 90, 120, 150 of each (the stairs recording walks from tick 30 to 150)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import psub_read as R


def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(p * len(v)))] if v else float('nan')


def stats(rows, tsc=733.33):
    """rows: (tick, x, y, z, cycles, cls, vz, flags) of the player calls, in order"""
    if not rows: return None
    t0 = rows[0][0]; mt = {r[0] - t0: r for r in rows}; ks = sorted(mt)
    path = sum(((mt[b][1] - mt[a][1]) ** 2 + (mt[b][2] - mt[a][2]) ** 2) ** .5 for a, b in zip(ks, ks[1:]))
    us = [r[4] / tsc for r in rows]
    return dict(mt=mt, n=len(rows), zmin=min(r[3] for r in rows), zmax=max(r[3] for r in rows), zend=rows[-1][3], path=path, p50=pct(us, .5), p99=pct(us, .99), umax=max(us),
                zat={t: mt[t][3] for t in (30, 60, 90, 120, 150) if t in mt})


def compare(a, b):
    """b against a (stock): the largest |dz|, the largest xy separation, the first tick that differs by > 1e-4 in any of x y z, over the ticks both hold"""
    common = sorted(set(a['mt']) & set(b['mt']))
    dz = max((abs(a['mt'][t][3] - b['mt'][t][3]) for t in common), default=float('nan'))
    dxy = max((((a['mt'][t][1] - b['mt'][t][1]) ** 2 + (a['mt'][t][2] - b['mt'][t][2]) ** 2) ** .5 for t in common), default=float('nan'))
    first = next((t for t in common if max(abs(a['mt'][t][k] - b['mt'][t][k]) for k in (1, 2, 3)) > 1e-4), None)
    return dict(common=len(common), dz=dz, dxy=dxy, first_diff=first)


def main():
    d, tag, scene = sys.argv[1:4]; modes = sys.argv[4:] or ['stock', 'splitj']
    st = {}
    for m in modes:
        try: info, _h, rows = R.load(d, tag, scene, m)
        except OSError: print('no dump for', m); continue
        s = stats(rows, info.get('tsc_per_us') or 733.33)
        if s is None: print('%-6s empty trace (tn %s)' % (m, info.get('tn'))); continue
        st[m] = s
        print('%-6s ticks %d  z min %.4f max %.4f end %.4f  path xy %.4f  player call us p50 %.1f p99 %.1f max %.1f  nc %s  z@30/60/90/120/150 %s' % (
            m, s['n'], s['zmin'], s['zmax'], s['zend'], s['path'], s['p50'], s['p99'], s['umax'], info.get('nj_jv_nc', [0, 0, 0])[2], ' '.join('%.4f' % v for v in s['zat'].values())))
    base = st.get(modes[0])
    for m, s in st.items():
        if base is not None and s is not base:
            c = compare(base, s); print('%-6s vs %s: over %d ticks max |dz| %.5f, max xy sep %.5f, first tick differing > 1e-4: %s' % (m, modes[0], c['common'], c['dz'], c['dxy'], c['first_diff']))


if __name__ == '__main__': main()
