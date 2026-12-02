#!/usr/bin/env python3
"""psub_read.py DIR TAG SCENE - #264 / #268: compare the stock / split / splitj dumps written by psub_job.py (telemetry/psub/<tag>_<scene>_<mode>.bin / .json;
the symbols are those of src/dev/psub.c). Block = hist [3][1024] u32 (cycles >> 10, the last bucket = the rest) then up to 1024 trace records of 32 B
{tick, x, y, z, call cycles, class, vz, flags} (the player calls since psub_clr, tick limit psub_lim = the recording). Prints per mode: run speed (ticks 60-140),
both jump apexes (max z above the z at the jump), min z, strafe speed; against stock: the differences in %, the path separation; and the cost per 0x4B9D0 call in
us (tsc_per_us from the json, else 733.33): player calls from the trace (exact p50 / p99 / max) and every class from the histogram (p50 / p99, share in the last bucket)."""
import json, os, struct, sys
HB, TRN = 1024, 1024


def load(d, tag, scene, mode):
    base = os.path.join(d, '%s_%s_%s' % (tag, scene, mode))
    blk = open(base + '.bin', 'rb').read(); info = json.load(open(base + '.json'))
    hist = [struct.unpack_from('<%dI' % HB, blk, 4 * HB * c) for c in range(3)]
    n = min(info['tn'], TRN)
    rows = [struct.unpack_from('<I3fIIfI', blk, 12 * HB + 32 * i) for i in range(n)]
    return info, hist, rows


def rel(a, b):
    """percent change a vs b; nan when b is ~0 (a standing recording has no run or strafe speed)"""
    return 100 * (a / b - 1) if abs(b) > 1e-4 else float('nan')


def q(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(p * len(v)))] if v else float('nan')


def stats(rows):
    t0 = rows[0][0]; mt = {r[0] - t0: r for r in rows}
    sp = [((mt[t][1] - mt[t - 1][1]) ** 2 + (mt[t][2] - mt[t - 1][2]) ** 2) ** .5 for t in range(60, 140) if t in mt and t - 1 in mt]
    sp2 = [((mt[t][1] - mt[t - 1][1]) ** 2 + (mt[t][2] - mt[t - 1][2]) ** 2) ** .5 for t in range(310, 355) if t in mt and t - 1 in mt]
    z0a = mt.get(149, (0, 0, 0, 0))[3]; z0b = mt.get(239, (0, 0, 0, 0))[3]
    return dict(mt=mt, run=sum(sp) / len(sp) if sp else float('nan'), strafe=sum(sp2) / len(sp2) if sp2 else float('nan'),
                ap1=max((mt[t][3] for t in range(150, 215) if t in mt), default=0) - z0a, ap2=max((mt[t][3] for t in range(240, 300) if t in mt), default=0) - z0b,
                zmin=min(v[3] for v in mt.values()), ticks=(min(mt), max(mt)))


def pct(h, p, k):
    tot = sum(h); acc = 0
    for i, x in enumerate(h):
        acc += x
        if acc >= p * tot: return (i + .5) * 1024 / k
    return float('nan')


def main():
    d, tag, scene = sys.argv[1:4]
    res = {}
    for mode in ('stock', 'split', 'splitj'):
        try: res[mode] = load(d, tag, scene, mode)
        except OSError: print('no dump for', mode)
    st = {m: stats(v[2]) for m, v in res.items() if v[2]}
    for m, s in st.items():
        print('%-6s run %.5f /tick  strafe %.5f  apex run-jump %.5f  stand-jump %.5f  min z %.4f  ticks %d..%d' % (m, s['run'], s['strafe'], s['ap1'], s['ap2'], s['zmin'], *s['ticks']))
    if 'stock' in st:
        b = st['stock']
        for m, s in st.items():
            if m == 'stock': continue
            com = sorted(set(b['mt']) & set(s['mt']))
            dxy = max(((b['mt'][t][1] - s['mt'][t][1]) ** 2 + (b['mt'][t][2] - s['mt'][t][2]) ** 2) ** .5 for t in com)
            print('%-6s vs stock: run %+.2f %%  strafe %+.2f %%  apex run-jump %+.2f %%  stand-jump %+.2f %%  min z %+.4f ; path max xy %.4f max z %.4f over %d ticks' % (
                m, rel(s['run'], b['run']), rel(s['strafe'], b['strafe']), rel(s['ap1'], b['ap1']), rel(s['ap2'], b['ap2']),
                s['zmin'] - b['zmin'], dxy, max(abs(b['mt'][t][3] - s['mt'][t][3]) for t in com), len(com)))
    for m, (info, hist, rows) in res.items():
        k = float(info.get('tsc_per_us') or 733.33)
        cyc = [r[4] / k for r in rows]
        if cyc: print('%-6s trace  player calls n=%d us: p50 %.1f  p99 %.1f  mean %.1f  max %.1f' % (m, len(cyc), q(cyc, .5), q(cyc, .99), sum(cyc) / len(cyc), max(cyc)))
        for c, nm in enumerate(('player stock', 'player A+B', 'AI / other')):
            h = hist[c]
            if sum(h): print('%-6s hist   %-12s n=%d us: p50 %.1f  p99 %.1f  (1.4 us buckets; %.2f %% in the last bucket >= 1.43 ms)' % (m, nm, sum(h), pct(h, .5, k), pct(h, .99, k), 100.0 * h[-1] / sum(h)))


if __name__ == '__main__': main()
