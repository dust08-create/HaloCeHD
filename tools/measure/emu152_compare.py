#!/usr/bin/env python3
"""emu152_compare.py - task 152: compare the OLD stock-CPU emulation (g_slow_mode 1: burn at the GPU markers / limiter only, our code
meters native) with the NEW one (5: + region points, every metered region reads stock-speed time) on hardware runs. No console.

  python3 tools/measure/emu152_compare.py OLD_RUN NEW_RUN [--json OUT]

OLD_RUN / NEW_RUN: a profile_job run (telemetry/profile/TAG_TIME, result.json with phases[<scene>_pm<N>].fa) or a geaa_accept_job run
(telemetry/geaa_accept/TAG_TIME, result.json with scenes[S].phases[P].metrics), the directory or its result.json. Both of the same kind.
Profile runs: per phase and 106a bucket, old us / new us / new:old; when the NEW run also has a native phase (pm1000) of the scene, new
stock:native per bucket (the emulation target is g_slow_pm / 1000 for every CPU bucket; dev is excluded and stays ~1). GEAA runs: per
scene / phase: fps, the governor's frame CPU / GPU us, the SEAM hook mean us, old vs new. What to expect: tasks/152-stock-emu.md."""
import argparse, json, os, sys


def load(p):
    if os.path.isdir(p): p = os.path.join(p, 'result.json')
    return json.load(open(p))


def kind(r):
    return 'profile' if 'phases' in r and 'scenes' not in r else 'geaa' if 'scenes' in r else None


def ratio(a, b):
    return round(b / float(a), 3) if a and b is not None else None


def profile_rows(old, new):
    rows = []
    for key in sorted(set(old.get('phases', {})) & set(new.get('phases', {}))):
        fo = (old['phases'][key] or {}).get('fa') or {}; fn = (new['phases'][key] or {}).get('fa') or {}
        bo, bn = fo.get('buckets_us') or {}, fn.get('buckets_us') or {}
        scene = key.rsplit('_pm', 1)[0]
        nat = ((new['phases'].get(scene + '_pm1000') or {}).get('fa') or {}).get('buckets_us') or {}
        pm = int(key.rsplit('_pm', 1)[1]) if '_pm' in key else 1000
        for b in sorted(set(bo) | set(bn)):
            rows.append({'phase': key, 'bucket': b, 'old_us': bo.get(b), 'new_us': bn.get(b), 'new_old': ratio(bo.get(b), bn.get(b)),
                         'new_native': ratio(nat.get(b), bn.get(b)) if pm > 1000 else None, 'target': pm / 1000.0})
        for w in ('frame_us', 'cpu_us'):
            vo, vn = (fo.get('window') or {}).get(w), (fn.get('window') or {}).get(w)
            rows.append({'phase': key, 'bucket': 'window.' + w, 'old_us': vo, 'new_us': vn, 'new_old': ratio(vo, vn), 'new_native': None, 'target': None})
    return rows


def geaa_rows(old, new):
    rows = []
    for sc in sorted(set(old['scenes']) & set(new['scenes'])):
        po, pn = old['scenes'][sc].get('phases', {}), new['scenes'][sc].get('phases', {})
        for pid in sorted(set(po) & set(pn)):
            mo, mn = (po[pid] or {}).get('metrics') or {}, (pn[pid] or {}).get('metrics') or {}
            for name, f in (('fps', lambda m: m.get('fps')), ('gov_cpu_us', lambda m: (m.get('frame') or {}).get('gov_cpu_us')),
                            ('gov_gpu_us', lambda m: (m.get('frame') or {}).get('gov_gpu_us')), ('hook_mean_us', lambda m: (m.get('cpu_us') or {}).get('hook_mean'))):
                vo, vn = f(mo), f(mn)
                rows.append({'phase': '%s/%s' % (sc, pid), 'bucket': name, 'old_us': vo, 'new_us': vn, 'new_old': ratio(vo, vn), 'new_native': None,
                             'target': None})
    return rows


def compare(old, new):
    k = kind(old)
    if k is None or k != kind(new): raise SystemExit('both runs must be profile_job or geaa_accept_job results (got %s / %s)' % (k, kind(new)))
    rows = profile_rows(old, new) if k == 'profile' else geaa_rows(old, new)
    return {'kind': k, 'old_mode': old.get('slow_mode', [s.get('slow_mode') for s in old.get('scenes', {}).values()] or None),
            'new_mode': new.get('slow_mode', [s.get('slow_mode') for s in new.get('scenes', {}).values()] or None), 'rows': rows}


def text(c):
    L = ['task 152 emulation A/B (%s): old g_slow_mode %s, new %s' % (c['kind'], c['old_mode'], c['new_mode']),
         '%-24s %-28s %10s %10s %8s %10s %7s' % ('phase', 'bucket', 'old', 'new', 'new:old', 'new:nat', 'target')]
    f = lambda v: '-' if v is None else str(v)
    for r in c['rows']:
        L.append('%-24s %-28s %10s %10s %8s %10s %7s' % (r['phase'], r['bucket'], f(r['old_us']), f(r['new_us']), f(r['new_old']), f(r['new_native']), f(r['target'])))
    return '\n'.join(L) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('old'); ap.add_argument('new'); ap.add_argument('--json')
    a = ap.parse_args(argv)
    c = compare(load(a.old), load(a.new))
    sys.stdout.write(text(c))
    if a.json: json.dump(c, open(a.json, 'w'), indent=1)
    return 0


if __name__ == '__main__':
    sys.exit(main())
