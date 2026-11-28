#!/usr/bin/env python3
"""geaa_spikefree_model.py - task 177 (design input, no console): what a runtime GEAA build / S-HYB conversion costs per part, and how
many frames a part waits for its table under wait-time (idle) execution with an optional per-frame minimum slice.

Input: telemetry/geaa-load-build.json (local measurement data, not in the repo; 114m emulator census: per part table_instructions / hybrid_instructions; Unicorn instructions x 2
cycles / 733 MHz, no cache / DRAM: a LOWER bound on HW time). Output: per map the fill time, the per-part cost distribution, the fixed
per-build overhead (smallest build with no edges), spike classes, and the frames-to-table table for idle scenarios.

usage: geaa_spikefree_model.py [--json PATH] [--maps a30,b30,...] [--hw-x 1.0]
  --hw-x  multiply emulator time by this factor (HW cache misses; 066 HW: 946 us / 256 tris vs emu ~1.9-3.8 k cyc/tri - unknown, try 1.5)
"""
import argparse, json, math, os, statistics

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
US = lambda ins, x: ins * 2.0 / 733.0 * x                       # instructions -> us at 733 MHz


def pct(v, q):
    v = sorted(v)
    return v[min(len(v) - 1, int(q * len(v)))] if v else 0.0


def frames(cost_us, idle_us, smin_us):
    """frames until a resumable build of cost_us completes with idle_us of wait-time + smin_us guaranteed per frame"""
    per = idle_us + smin_us
    return math.inf if per <= 0 else max(1, math.ceil(cost_us / per))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--json', default=os.path.join(ROOT, 'telemetry', 'geaa-load-build.json'))
    ap.add_argument('--maps', default='')
    ap.add_argument('--hw-x', type=float, default=1.0)
    a = ap.parse_args()
    d = json.load(open(a.json))
    want = set(a.maps.split(',')) if a.maps else None
    print('# emulator lower bound x %.2f; ms at 733 MHz' % a.hw_x)
    print('| map | parts built | fill table s | fill VB s | fixed/build us | table p50 / p90 / max ms | parts > 1 / 3 / 10 ms | conv p90 / max ms |')
    print('|---|---|---|---|---|---|---|---|')
    allt, allh = [], []
    for m in d['maps']:
        if want and m['map'] not in want: continue
        pr = [p for p in m.get('part_results', []) if p.get('status') == 'built']
        t = [US(p['table_instructions'], a.hw_x) for p in pr]
        h = [US(p['hybrid_instructions'], a.hw_x) for p in pr if p.get('hybrid_instructions')]
        if not t: continue
        fixed = min(US(p['table_instructions'], a.hw_x) for p in pr if p.get('edges', 0) == 0) if any(p.get('edges', 0) == 0 for p in pr) else float('nan')
        allt += t; allh += h
        print('| %s | %d | %.2f | %.2f | %.0f | %.2f / %.2f / %.1f | %d / %d / %d | %.2f / %.1f |' % (
            m['map'], len(pr), sum(t) / 1e6, sum(h) / 1e6, fixed, pct(t, .5) / 1e3, pct(t, .9) / 1e3, max(t) / 1e3,
            sum(x > 1e3 for x in t), sum(x > 3e3 for x in t), sum(x > 1e4 for x in t), pct(h, .9) / 1e3 if h else 0, max(h) / 1e3 if h else 0))
    if not allt: return
    print('\n# all maps: %d built parts; table build median %.2f ms, p99 %.1f ms; fixed-overhead share of the fill: see fixed/build x parts' % (
        len(allt), statistics.median(allt) / 1e3, pct(allt, .99) / 1e3))
    # frames-to-table for the p50 / p90 / p99 / max part under idle scenarios (pb-scheduler study [M]: b30_battle pm1910 100 % CPU-bound;
    # battle1 36 % CPU-bound / 12 % GPU-bound / 52 % balanced; T0d: 24 % of b30 frames have a >= 1.9 ms flip wait)
    cases = [('p50', pct(allt, .5)), ('p90', pct(allt, .9)), ('p99', pct(allt, .99)), ('max', max(allt))]
    print('\n| idle us/frame | min slice us | ' + ' | '.join('%s (%.1f ms)' % (n, c / 1e3) for n, c in cases) + ' |')
    print('|---|---|' + '---|' * len(cases))
    for idle in (0, 500, 1900, 6000):
        for smin in (0, 300, 500):
            print('| %d | %d | ' % (idle, smin) + ' | '.join(str(frames(c, idle, smin)) for _, c in cases) + ' |')


if __name__ == '__main__':
    main()
