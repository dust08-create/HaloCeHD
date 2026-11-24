#!/usr/bin/env python3
"""rank.py - the competition ranking from HW results only (docs/modules/tooling.md section 3.5).

  python3 tools/aa_eval/rank.py --static S1.json [S2.json ...] --motion M1.json [...] --cost cost.json
      --heldout sniper,int2 [--budget 6.0] [--force] [--out rank.json]

S*.json = score.py --out (or --dir; two sets of one scene: the later file wins, the other is listed under superseded_sets) (one per scene, with --scene and --canaries); M*.json = crawl.py --out (with --scene, --canaries);
cost.json = {"entry": {"paused_ms": [span meter readings, b30 720 paused], "battle_ms": [30 s battle means]}, ...}.
  static(entry)  = weighted mean over scenes of score.py 'static'  (no-AA = 1.0)
  motion(entry)  = weighted mean over motion scenes of crawl.py 'motion'
  weights: held-out scenes together 1/2, dev scenes together 1/2 (equal inside each group; a group with no scene: the
  other gets all)
  S = 0.5 * static + 0.5 * motion;  rel = S / S(tfaa1x). Lower is better.
  margin = max(0.03, 5% of the better S, the noise margins of the scenes): two entries closer than that -> the owner judges
  (side-by-side crops + pan clips); an entry is 'better than TFAA 1X' only if S < S(tfaa1x) - margin.
  budget: median paused AND median battle span <= budget (6.0 ms); within 0.2 ms of it -> 'remeasure' (two more
  readings, the median decides); over -> DQ (unless the owner keeps it as a premium branch: flagged when it beats every
  in-budget entry by more than the margin).
  The metric must pass its canaries on every scene (score / crawl canary_check.valid, and per motion scene the combined
  S_scene check: both blurs worse than no-AA and TFAA 1X, the ideal fix first) or nothing is ranked (--force overrides,
  and the output says so)."""
import argparse, json, statistics, sys


def weights(scenes, heldout):
    h = [s for s in scenes if s in heldout]; d = [s for s in scenes if s not in heldout]
    if not h or not d: return {s: 1.0 / len(scenes) for s in scenes}
    return {**{s: 0.5 / len(h) for s in h}, **{s: 0.5 / len(d) for s in d}}


def combined_canaries(static, motion):
    """per motion scene with a static result of the same scene: S_scene = 1/2 static + 1/2 motion; both blur canaries must
    be worse than no-AA and TFAA 1X (docs/modules/tooling.md, r0.2: the motion metric alone cannot see a spatially stable
    blur, the static detail term can; the ranking uses S, so S is where the blur gate belongs)"""
    st = {r.get('scene'): r for r in static}; out = {}
    for m in motion:
        sc = m.get('scene'); s_ = st.get(sc)
        if not s_: continue
        def S(n):
            a = s_['entries'].get(n if n in s_['entries'] else ('canary_noaa' if n == 'noaa' else n), {}).get('static')
            b = m['entries'].get(n if n in m['entries'] else ('noaa' if n == 'canary_noaa' else n), {}).get('motion')
            return None if a is None or b is None else 0.5 * a + 0.5 * b
        v = {n: S(n) for n in ('canary_noaa', 'canary_blur3', 'canary_gauss1', 'canary_ideal')}
        t = next((k for k in m['entries'] if k.startswith('tfaa')), None)
        if t: v[t] = S(t)
        if None in (v['canary_noaa'], v['canary_blur3'], v['canary_gauss1']): continue
        c = {'S': v, 'blurs_worse_than_noaa': min(v['canary_blur3'], v['canary_gauss1']) > v['canary_noaa']}
        if t and v[t] is not None: c['blurs_worse_than_' + t] = min(v['canary_blur3'], v['canary_gauss1']) > v[t]
        if v['canary_ideal'] is not None: c['ideal_first'] = v['canary_ideal'] == min(x for x in v.values() if x is not None)
        c['valid'] = all(x for k, x in c.items() if k != 'S')
        out[sc] = c
    return out


def one_per_scene(results):
    """a session can hold two sets of one scene (aa-r1: static/ = the first run, static2/ = the one scored on a fresh frame, or a re-scored dir):
    counting both would double that scene's weight. The LATER result in the argument order wins; the dropped ones are returned for the output."""
    last = {}
    for i, r in enumerate(results): last[r.get('scene')] = i
    keep = [r for i, r in enumerate(results) if last[r.get('scene')] == i]
    return keep, [r.get('set') or r.get('scene') for i, r in enumerate(results) if last[r.get('scene')] != i]


def rank(static, motion, cost, heldout=(), budget=6.0, force=False):
    static, dropped_s = one_per_scene(static); motion, dropped_m = one_per_scene(motion)
    problems = [('static', r.get('scene')) for r in static if not (r.get('canary_check') or {}).get('valid')]
    problems += [('motion', r.get('scene')) for r in motion if not (r.get('canary_check') or {}).get('valid')]
    combined = combined_canaries(static, motion)
    problems += [('combined', sc) for sc, c in combined.items() if not c['valid']]
    out = {'metric_valid': not problems, 'canary_failures': problems, 'combined_canaries': combined, 'forced': bool(problems and force), 'superseded_sets': {'static': dropped_s, 'motion': dropped_m}}
    if problems and not force: return out
    ws, wm = weights([r['scene'] for r in static], heldout), weights([r['scene'] for r in motion], heldout)
    names = {k for r in static for k in r['entries']} | {k for r in motion for k in r['entries']}
    names.discard('noaa'); names.add('canary_noaa')
    E = {}
    for n in sorted(names):
        def agg(rs, w, key):
            v = [(w[r['scene']], r['entries'].get(n if n in r['entries'] else ('noaa' if n == 'canary_noaa' else n), {}).get(key)) for r in rs]
            v = [(a, b) for a, b in v if b is not None]
            return sum(a * b for a, b in v) / sum(a for a, _ in v) if v else None, len(v)
        st, ns = agg(static, ws, 'static'); mo, nm = agg(motion, wm, 'motion')
        e = {'static': st, 'motion': mo, 'complete': ns == len(static) and nm == len(motion)}
        e['S'] = 0.5 * st + 0.5 * mo if st is not None and mo is not None else None
        c = cost.get(n)
        if c:
            p, b = statistics.median(c.get('paused_ms') or [0]), statistics.median(c.get('battle_ms') or [0])
            e['cost'] = {'paused_ms': p, 'battle_ms': b}
            e['budget'] = 'DQ' if max(p, b) > budget + 0.2 else 'remeasure' if max(p, b) > budget - 0.2 else 'ok'
            if max(p, b) > budget and e['budget'] == 'remeasure': e['budget'] = 'remeasure (over)'
        E[n] = e
    noise = [r['noise_floor'].get('static_margin', 0.02) for r in static if r.get('noise_floor')]
    noise += [2 * min(1.0, v['noise_rms'] / max(r['entries']['noaa']['crawl'], 1e-9)) for r in motion for k, v in r['entries'].items() if k == 'noaa']
    ranked = sorted([n for n in E if E[n]['S'] is not None], key=lambda n: E[n]['S'])
    best = E[ranked[0]]['S'] if ranked else 1.0
    margin = max([0.03, 0.05 * best] + noise)
    t = E.get('tfaa1x', {}).get('S')
    for n in ranked:
        e = E[n]; e['rel_tfaa1x'] = e['S'] / t if t else None
        e['better_than_tfaa1x'] = bool(t and e['S'] < t - margin)
    real = [n for n in ranked if not n.startswith('canary') and n != 'tfaa1x']
    ok = [n for n in real if E[n].get('budget', 'unmeasured') not in ('DQ',)]
    close = [[a, b] for i, a in enumerate(ok) for b in ok[i + 1:] if abs(E[a]['S'] - E[b]['S']) < margin]
    for n in real:
        if E[n].get('budget') == 'DQ' and ok and E[n]['S'] < min(E[m]['S'] for m in ok) - margin: E[n]['premium_branch_candidate'] = True
    branch = []
    for i, a in enumerate(ok):
        for b in ok[i + 1:]:
            ca, cb = (E[a].get('cost') or {}).get('battle_ms'), (E[b].get('cost') or {}).get('battle_ms')
            if ca and cb and E[a]['S'] < E[b]['S'] - margin and cb <= 0.7 * ca: branch.append({'better': a, 'cheaper': b})
    out.update({'weights': {'static': ws, 'motion': wm}, 'margin': margin, 'order': ranked, 'entries': E,
                'owner_judges': close + ([[ok[0], 'tfaa1x']] if ok and t and abs(E[ok[0]]['S'] - t) < margin else []),
                'branches': branch})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--static', nargs='+', default=[]); ap.add_argument('--motion', nargs='+', default=[])
    ap.add_argument('--cost'); ap.add_argument('--heldout', default=''); ap.add_argument('--budget', type=float, default=6.0)
    ap.add_argument('--force', action='store_true'); ap.add_argument('--out')
    a = ap.parse_args(argv)
    ld = lambda fs: [json.load(open(f)) for f in fs]
    r = rank(ld(a.static), ld(a.motion), json.load(open(a.cost)) if a.cost else {}, set(a.heldout.split(',')) - {''}, a.budget, a.force)
    if not r['metric_valid']:
        print('METRIC INVALID (canaries failed): %s%s' % (r['canary_failures'], '; ranked anyway (--force)' if a.force else '; not ranked'))
        if not a.force: sys.exit(2)
    print('%-18s %7s %7s %7s %7s %10s %8s' % ('entry', 'S', 'rel1X', 'static', 'motion', 'battle_ms', 'budget'))
    for n in r['order']:
        e = r['entries'][n]
        print('%-18s %7.4f %7s %7.4f %7.4f %10s %8s' % (n, e['S'], '%.3f' % e['rel_tfaa1x'] if e.get('rel_tfaa1x') else '-', e['static'], e['motion'],
              (e.get('cost') or {}).get('battle_ms', '-'), e.get('budget', '-')))
    print('margin %.4f; owner judges: %s; branches: %s' % (r['margin'], r['owner_judges'], r['branches']))
    if a.out: json.dump(r, open(a.out, 'w'), indent=1)
    return r


if __name__ == '__main__':
    main()
