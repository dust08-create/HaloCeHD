#!/usr/bin/env python3
"""psub_read.py DIR TAG SCENE - task 264: compare the stock and split dumps written by psub_job.py (telemetry/psub/<tag>_<scene>_<mode>.bin / .json).
Trace records are 32 B {tick, x, y, z, call cycles, class, vz, flags} (the first 512 player calls after the poke of psub_tn = 0 = the recording from its
first tick). Prints run speed (ticks 60-140 of the recording), both jump apexes (max z above the z at the jump), min z, the path separation stock vs split,
and the cost per player call (us p50 / p99 / mean over the recording's moving ticks and over all of them; tsc_per_us from the json or 733.33)."""
import json, os, struct, sys


def load(d, tag, scene, mode):
    base = os.path.join(d, '%s_%s_%s' % (tag, scene, mode))
    blk = open(base + '.bin', 'rb').read(); info = json.load(open(base + '.json'))
    hist = [struct.unpack_from('<256I', blk, 1024 * c) for c in range(3)]
    n = min(info['tn'], 512)
    rows = [struct.unpack_from('<I3fIIfI', blk, 3072 + 32 * i) for i in range(n)]
    return info, hist, rows


def q(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(p * len(v)))] if v else float('nan')


def main():
    d, tag, scene = sys.argv[1:4]
    res = {}
    for mode in ('stock', 'split'):
        try: res[mode] = load(d, tag, scene, mode)
        except OSError: print('no dump for', mode)
    mo = {}
    for m, (info, hist, rows) in res.items():
        t0 = rows[0][0]; mo[m] = {r[0] - t0: r for r in rows}
        mt = mo[m]
        sp = [((mt[t][1] - mt[t - 1][1]) ** 2 + (mt[t][2] - mt[t - 1][2]) ** 2) ** .5 for t in range(60, 140) if t in mt and t - 1 in mt]
        run = sum(sp) / len(sp) if sp else float('nan')
        z0a = mt.get(149, (0, 0, 0, 0))[3]; ap1 = max((mt[t][3] for t in range(150, 215) if t in mt), default=0) - z0a
        z0b = mt.get(240, (0, 0, 0, 0))[3]; ap2 = max((mt[t][3] for t in range(240, 300) if t in mt), default=0) - z0b
        zmin = min(v[3] for v in mt.values())
        sp2 = [((mt[t][1] - mt[t - 1][1]) ** 2 + (mt[t][2] - mt[t - 1][2]) ** 2) ** .5 for t in range(310, 355) if t in mt and t - 1 in mt]
        print('%-5s run speed %.5f /tick  strafe %.5f  apex run-jump %.5f  apex stand-jump %.5f  min z %.4f  ticks %d..%d  end (%.3f %.3f %.3f)' % (
            m, run, sum(sp2) / len(sp2) if sp2 else float('nan'), ap1, ap2, zmin, min(mt), max(mt), *mt[max(mt)][1:4]))
    if len(mo) == 2:
        a, b = mo['stock'], mo['split']; com = sorted(set(a) & set(b))
        dz = max(abs(a[t][3] - b[t][3]) for t in com); dxy = max(((a[t][1] - b[t][1]) ** 2 + (a[t][2] - b[t][2]) ** 2) ** .5 for t in com)
        print('path separation over %d common ticks: max xy %.4f  max z %.4f ; end xy delta %.4f' % (len(com), dxy, dz, ((a[com[-1]][1] - b[com[-1]][1]) ** 2 + (a[com[-1]][2] - b[com[-1]][2]) ** 2) ** .5))
    for m, (info, hist, rows) in res.items():
        k = float(info.get('tsc_per_us') or 733.33)
        for nm, sel in (('moving', lambda r, p: ((r[1] - p[1]) ** 2 + (r[2] - p[2]) ** 2) ** .5 > 1e-4 or abs(r[3] - p[3]) > 1e-4), ('all', lambda r, p: True)):
            cyc = [r[4] / k for p, r in zip(rows, rows[1:]) if sel(r, p)]
            cls = rows[1][5] if len(rows) > 1 else -1
            print('%-5s class %d %-6s n=%3d  us per call: p50 %.1f  p99 %.1f  mean %.1f  max %.1f' % (m, cls, nm, len(cyc), q(cyc, .5), q(cyc, .99), sum(cyc) / max(1, len(cyc)), max(cyc, default=0)))
        for c, nm in enumerate(('player stock', 'player split A+B', 'other bipeds')):
            h = hist[c]; tot = sum(h)
            if tot:
                def pc(p):
                    acc = 0
                    for i, x in enumerate(h):
                        acc += x
                        if acc >= p * tot: return (i + .5) * 2048 / k
                print('%-5s hist %-17s n=%d p50 %.1f us  p99 %.1f us (all calls since boot of the build, 2048-cycle buckets; shift 9 on older builds)' % (m, nm, tot, pc(.5), pc(.99)))


if __name__ == '__main__': main()
