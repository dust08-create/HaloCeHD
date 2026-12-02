#!/usr/bin/env python3
"""psub_read.py DIR TAG SCENE - task 264: compare the stock and split dumps written by psub_job.py (telemetry/psub/<tag>_<scene>_<mode>.bin / .json).
Prints run speed (horizontal units per tick, ticks 40-149 of the recording), the jump apex of both jumps (max z above the start z), min z, the
path separation stock vs split, and per-class call cost (us p50 / p99 / mean from the cycles >> 9 histogram, tsc_per_us from the json or 733)."""
import json, os, struct, sys


def load(d, tag, scene, mode):
    base = os.path.join(d, '%s_%s_%s' % (tag, scene, mode))
    blk = open(base + '.bin', 'rb').read(); info = json.load(open(base + '.json'))
    hist = [struct.unpack_from('<256I', blk, 1024 * c) for c in range(3)]
    tr = [struct.unpack_from('<I3f', blk, 3072 + 16 * i) for i in range(512)]
    n = min(info['tn'], 512); first = max(0, info['tn'] - 512)
    rows = [tr[i & 511] for i in range(first, info['tn'])]           # oldest first
    return info, hist, rows


def pct(h, q):
    tot = sum(h); acc = 0
    for i, c in enumerate(h):
        acc += c
        if tot and acc >= q * tot: return i
    return 0


def motion(rows):
    """per game tick the last record (the player's position after the call); tick 0 = the first tick whose position changed from the quiet start"""
    bt = {}
    for t, x, y, z in rows: bt[t] = (x, y, z)
    ts = sorted(bt)
    t0 = next((t for a, t in zip(ts, ts[1:]) if (bt[t][0] - bt[a][0]) ** 2 + (bt[t][1] - bt[a][1]) ** 2 > 1e-8), ts[0]) - 30    # the walk starts at tick 30
    return {t - t0: bt[t] for t in ts}


def main():
    d, tag, scene = sys.argv[1:4]
    res = {}
    for mode in ('stock', 'split'):
        try: res[mode] = load(d, tag, scene, mode)
        except OSError: print('no dump for', mode)
    mo = {m: motion(r[2]) for m, r in res.items()}
    for m, mt in mo.items():
        sp = [((mt[t][0] - mt[t - 1][0]) ** 2 + (mt[t][1] - mt[t - 1][1]) ** 2) ** .5 for t in range(60, 140) if t in mt and t - 1 in mt]
        run = sum(sp) / len(sp) if sp else float('nan')
        z0a = mt.get(149, (0, 0, 0))[2]; ap1 = max((mt[t][2] for t in range(150, 215) if t in mt), default=0) - z0a
        z0b = mt.get(240, (0, 0, 0))[2]; ap2 = max((mt[t][2] for t in range(240, 300) if t in mt), default=0) - z0b
        zmin = min(v[2] for v in mt.values())
        print('%-5s run speed %.5f /tick (%d ticks)  apex run-jump %.5f  apex stand-jump %.5f  min z %.4f  ticks %d..%d' % (m, run, len(sp), ap1, ap2, zmin, min(mt), max(mt)))
    if len(mo) == 2:
        a, b = mo['stock'], mo['split']; com = sorted(set(a) & set(b))
        dz = max(abs(a[t][2] - b[t][2]) for t in com); dxy = max(((a[t][0] - b[t][0]) ** 2 + (a[t][1] - b[t][1]) ** 2) ** .5 for t in com)
        print('path separation over %d common ticks: max xy %.4f  max z %.4f ; end xy delta %.4f' % (len(com), dxy, dz, ((a[com[-1]][0] - b[com[-1]][0]) ** 2 + (a[com[-1]][1] - b[com[-1]][1]) ** 2) ** .5))
    for m, (info, hist, rows) in res.items():
        k = float(info.get('tsc_per_us') or 733.0)
        for c, nm in enumerate(('player stock', 'player split A+B', 'other bipeds')):
            if info['cnt'][c]:
                print('%-5s %-17s n=%d mean %.1f us  p50 %.1f us  p99 %.1f us  (tsc_per_us %.0f; buckets 512 cycles)' % (m, nm, info['cnt'][c], info['sum'][c] / info['cnt'][c] / k, (pct(hist[c], .5) + .5) * 512 / k, (pct(hist[c], .99) + .5) * 512 / k, k))


if __name__ == '__main__': main()
