#!/usr/bin/env python3
"""visual_check_job.py - task 167: the hardware visual check of a rendering branch against its base, before the merge (151c / 151d merged on
emulator-only gates and broke GEAA on HW). A hw-bridge job (holds the pm lease). Per build (BASE first, then BRANCH: two deploys) and per scene it
runs edgeaa_job.run with one config ('base' = no pokes): the SAME frozen-tick pixel-matched shots (scene-load task 164: deathless, via=auto; the
route played to exactly T ticks, game paused) and the same 106a timing windows. The two builds are then compared offline.

  python3 tools/measure/visual_check_job.py BASE_BUILD BRANCH_BUILD [--scenes b30_battle,battle1] [--ticks 45,200] [--route pan_only]
                                          [--seconds 16] [--warmup 6] [--thr 0.002] [--regions FILE] [--budget 3000] [--tag NAME]
  python3 tools/measure/visual_check_job.py --resume telemetry/visual_check/RUN      (continue: finished build x scene phases are kept)
  python3 tools/measure/visual_check_job.py --analyse telemetry/visual_check/RUN     (re-write the comparison from the saved files, no console)

OUTPUT telemetry/visual_check/<tag>_<time>/: job.json (args), base/<scene>/ + branch/<scene>/ (edgeaa_job output: result.json, shots/),
  compare.json, summary.txt, crops/<scene>_T<tick>_<region>.png (base | branch | diff x4, each zoomed x4: LOOK AT THESE), diffs/ (whole-frame heat maps).
REGIONS (visual_check_regions.json: per-scene fractional boxes; default = the first-person weapon box) + 'world' (all but the weapon) + hot1..hot4
  (the 4 most changed 96 x 96 tiles outside the named boxes, found automatically); HUD / overlay rows masked (aa_eval common.hud_mask).
  A region is OVER when its changed share (|dluma| > 4/255) exceeds --thr.
PERFORMANCE per scene (base vs branch): fps, GEAA hook mean / max us, skinned S-CPU draws and S-HYB records per frame, culler us (mod: culler).
  A change of more than +/-30 % is SUSPICIOUS until explained (a too-good number is as suspicious as a too-bad one: 151c's 2.7 ms hook).
EXIT 0 = ran OK, nothing flagged; 1 = ran with flags (OVER regions, SUSPICIOUS numbers, a failed / missing shot, an unfinished phase);
  2 = setup / usage error (build without the symbols, no numpy); 3 = console down (power-cycle + console-up, then --resume)."""
import argparse, json, os, sys, time, types

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in ('tools', os.path.join('tools', 'aa_eval'), os.path.join('tools', 'measure')): sys.path.insert(0, os.path.join(MOD, _p))
import edgeaa_job as EJ

REGIONS_FILE = os.path.join(MOD, 'tools', 'measure', 'visual_check_regions.json')
ROLES = ('base', 'branch')
SUSPICIOUS = 0.30                                # relative change of a key number
HOT_PX = 8                                       # changed pixels in one hot tile that make it OVER
TILE, HOT_N, ZOOM, DIFF_GAIN, THR_PX = 96, 4, 4, 4.0, 4.0 / 255
PERF = (('fps', 'fps'), ('hook_mean_us', 'GEAA hook mean us'), ('hook_max_us', 'GEAA hook max us'), ('s_cpu_skinned', 'skinned S-CPU draws / frame'),
        ('s_hyb_skinned', 'skinned S-HYB records / frame'), ('culler_us', 'culler us'))


def jdump(o, p): os.makedirs(os.path.dirname(p) or '.', exist_ok=True); json.dump(o, open(p, 'w'), indent=1, default=str)


def jload(p):
    with open(p) as f: return json.load(f)


# ------------------------------------------------------------------------------------------------ run (console)
def scene_args(a, scene):
    """the edgeaa_job.run namespace: one shot config + one timing config, no pokes (the builds differ, not the settings)"""
    return types.SimpleNamespace(build=a.build, scene=scene, route=a.route, mode='vc', shot_ticks=a.ticks, shot_configs=['base'], time_configs=['base'],
                                 diff='first', seconds=a.seconds, warmup=a.warmup, slow=a.slow, max_loads=a.max_loads, finish_route=False)


def phase_done(d):
    try: top = jload(os.path.join(d, 'result.json'))
    except (OSError, ValueError): return None
    if top.get('error') or top.get('aborted'): return None
    ok = [s for s in top.get('shots', []) if 'configs' in s]
    return top if len(ok) == len(top.get('shots', [])) and top.get('timing', {}).get('base', {}).get('windows') is not None else None


def run_build(role, build, a, out_dir, make_rig, log=print, deadline=None):
    """every scene of one build: {scene: status}; a finished phase (result.json without error) is kept (resume)"""
    st, rig = {}, None
    for scene in a.scenes:
        d = os.path.join(out_dir, role, scene)
        if phase_done(d): st[scene] = 'kept'; log('== %s %s: kept (resume)' % (role, scene)); continue
        if deadline and time.time() > deadline: st[scene] = 'deferred'; log('== %s %s: out of budget, deferred (--resume)' % (role, scene)); continue
        os.makedirs(d, exist_ok=True)
        if rig is None: rig = make_rig(role, build)
        sa = scene_args(a, scene); sa.build = build
        log('== %s %s (%s)' % (role, scene, build))
        top = EJ.run(rig, sa, d, log=log); top['role'] = role; jdump(top, os.path.join(d, 'result.json'))
        st[scene] = 'down' if top.get('aborted') else 'error' if top.get('error') else 'ran'
        if st[scene] in ('down', 'error'): break                       # the build / console cannot go on: the later scenes would fail the same way
    for scene in a.scenes: st.setdefault(scene, 'skipped')
    return st


# ------------------------------------------------------------------------------------------------ compare (host)
def regions_for(scene, path=None):
    cfg = jload(path or REGIONS_FILE); r = dict(cfg.get('defaults', {})); r.update((cfg.get('scenes') or {}).get(scene) or {})
    return {k: tuple(v) for k, v in r.items() if not k.startswith('_')}


def _box(fr, h, w): return int(fr[1] * h), int(fr[3] * h), int(fr[0] * w), int(fr[2] * w)


def region_stats(d, valid, y0, y1, x0, x1, thr=THR_PX):
    import numpy as np
    m = valid[y0:y1, x0:x1]; dd = d[y0:y1, x0:x1]; n = int(m.sum())
    return {'px': n, 'mean_luma_diff': round(float(dd[m].mean()), 5) if n else None, 'changed_frac': round(float((dd[m] > thr).mean()), 5) if n else None,
            'changed_px': int((dd[m] > thr).sum()) if n else 0}


def hotspots(d, valid, skip, n=HOT_N, tile=TILE, thr=THR_PX):
    """the n most changed tile x tile blocks (changed pixel count) outside the `skip` boxes, non-overlapping; [(y0, y1, x0, x1, count)]"""
    import numpy as np
    h, w = d.shape; ch = ((d > thr) & valid).copy()
    for (y0, y1, x0, x1) in skip: ch[y0:y1, x0:x1] = False
    th, tw = h // tile, w // tile
    if th == 0 or tw == 0: return []
    cnt = ch[:th * tile, :tw * tile].reshape(th, tile, tw, tile).sum(axis=(1, 3)); out = []
    for _ in range(n):
        i = int(cnt.argmax()); ty, tx = divmod(i, tw)
        if cnt[ty, tx] <= 0: break
        out.append((ty * tile, ty * tile + tile, tx * tile, tx * tile + tile, int(cnt[ty, tx]))); cnt[ty, tx] = 0
    return out


def write_crop(path, a, b, d, y0, y1, x0, x1, zoom=ZOOM, gain=DIFF_GAIN):
    """base | branch | diff (gain x, grey) side by side with a 2 px white gap, every panel zoomed (nearest) so single pixels are visible"""
    import numpy as np, common as C
    ca, cb = a[y0:y1, x0:x1], b[y0:y1, x0:x1]; cd = np.repeat(np.clip(d[y0:y1, x0:x1] * gain, 0, 1)[..., None], 3, axis=2)
    z = lambda im: np.repeat(np.repeat(im, zoom, axis=0), zoom, axis=1)
    gap = np.ones((z(ca).shape[0], 2, 3), np.float32)
    os.makedirs(os.path.dirname(path), exist_ok=True); C.save(path, np.concatenate([z(ca), gap, z(cb), gap, z(cd)], axis=1))


def compare_shot(pa, pb, scene, tick, out_dir, regions, thr):
    """one pixel-matched pair -> {region: stats + 'over'} + crops + the whole-frame heat map (edgeaa_job.pdiff)"""
    import numpy as np, common as C
    a, b = C.load(pa), C.load(pb)
    if a.shape != b.shape: return {'error': 'sizes differ %s vs %s' % (a.shape, b.shape)}
    h, w = a.shape[:2]; d = np.abs(C.luma(a) - C.luma(b)); valid = ~C.hud_mask((h, w)); res = {'regions': {}}
    named = {k: _box(v, h, w) for k, v in regions.items()}
    for k, bx in named.items():
        s = region_stats(d, valid, *bx); s['box'] = list(regions[k]); s['kind'] = 'named'; res['regions'][k] = s
    wb = np.ones((h, w), bool)
    for (y0, y1, x0, x1) in named.values(): wb[y0:y1, x0:x1] = False
    res['regions']['world'] = dict(region_stats(d, valid & wb, 0, h, 0, w), kind='world')
    for i, (y0, y1, x0, x1, c) in enumerate(hotspots(d, valid, list(named.values()), tile=max(8, round(TILE * w / 1280.0))), 1):
        s = region_stats(d, valid, y0, y1, x0, x1); s.update(kind='hot', box_px=[x0, y0, x1, y1]); res['regions']['hot%d' % i] = s
    for k, s in res['regions'].items():
        s['over'] = bool(s['changed_px'] >= HOT_PX) if s['kind'] == 'hot' else bool(s['changed_frac'] is not None and s['changed_frac'] > thr)   # (a hot tile: a few floating pixels count)
        if s['px'] == 0 or s['changed_px'] == 0: s['crop'] = None; continue
        bx = named[k] if k in named else (s['box_px'][1], s['box_px'][3], s['box_px'][0], s['box_px'][2]) if k.startswith('hot') else None
        if bx is None: s['crop'] = None; continue                                 # (world: no crop, the hot tiles show where)
        cp = os.path.join(out_dir, 'crops', '%s_T%d_%s.png' % (scene, tick, k)); write_crop(cp, a, b, d, *bx); s['crop'] = os.path.relpath(cp, out_dir)
    res['frame'] = EJ.pdiff(pa, pb, os.path.join(out_dir, 'diffs', '%s_T%d.png' % (scene, tick)))
    return res


def perf_of(top):
    """the key numbers of one build x scene from the edgeaa_job result (timing phase 'base' + its counters)"""
    ph = (top.get('timing') or {}).get('base') or {}; ts = EJ.timing_stats(ph)
    if not ts: return None
    ws = [w for w in ph.get('windows', []) if w.get('geaa')]
    cd = ts.get('counters') or {}
    k_draw = (cd.get('kst') or {}).get('draw'); hyc = cd.get('hyc') or {}
    hyb_rec = hyc.get('k_records', hyc.get('k_edges'))                     # (records when the build has the counter, else the skinned edges)
    return {'fps': round(1e6 / ts['frame_us'], 1) if ts.get('frame_us') else None, 'hook_mean_us': ts.get('geaa_hook_us'),
            'hook_max_us': max([w['geaa']['hook_max_us'] for w in ws if w['geaa'].get('hook_max_us') is not None] or [None], key=lambda x: -1 if x is None else x),
            's_cpu_skinned': k_draw, 's_hyb_skinned': hyb_rec, 'culler_us': (ts.get('groups_us') or {}).get('mod: culler')}


def perf_flags(pa, pb, lim=SUSPICIOUS):
    """[(key, a, b, rel)] for every key number that moved by more than lim (a from 0 to nonzero counts)"""
    out = []
    for k, _ in PERF:
        a, b = (pa or {}).get(k), (pb or {}).get(k)
        if a is None or b is None or a == b: continue
        rel = (b - a) / float(a) if a else float('inf')
        if abs(rel) > lim: out.append((k, a, b, rel))
    return out


def compare(out_dir, a):
    """everything from the saved files: per scene x tick the region diffs, per scene the perf table; returns compare.json's dict"""
    cmp = {'base': a.base, 'branch': a.branch, 'thr': a.thr, 'scenes': {}, 'flags': []}
    for scene in a.scenes:
        tops = {}
        for r in ROLES:
            try: tops[r] = jload(os.path.join(out_dir, r, scene, 'result.json'))
            except (OSError, ValueError): tops[r] = None
        sc = {'shots': {}, 'perf': {}, 'perf_flags': []}; cmp['scenes'][scene] = sc
        if not all(tops.values()): cmp['flags'].append('%s: no result for %s' % (scene, ', '.join(r for r in ROLES if not tops[r]))); continue
        regions = regions_for(scene, a.regions)
        sh = {r: {s['tick']: s for s in tops[r].get('shots', [])} for r in ROLES}
        for tick in a.ticks:
            p = {}
            for r in ROLES:
                c = ((sh[r].get(tick) or {}).get('configs') or {}).get('base')
                f = os.path.join(out_dir, r, scene, c['shot']) if c and c.get('shot') else None
                p[r] = f if f and os.path.isfile(f) else None
            if not all(p.values()):
                sc['shots'][tick] = {'error': 'no shot for %s' % ', '.join(r for r in ROLES if not p[r])}
                cmp['flags'].append('%s T%d: shot missing (%s)' % (scene, tick, sc['shots'][tick]['error'])); continue
            try: res = compare_shot(p['base'], p['branch'], scene, tick, out_dir, regions, a.thr)
            except ImportError as e: raise SystemExit(2) from e
            sc['shots'][tick] = res
            if res.get('error'): cmp['flags'].append('%s T%d: %s' % (scene, tick, res['error']))
            for k, s in (res.get('regions') or {}).items():
                if s['over']: cmp['flags'].append('%s T%d region %s OVER: changed %.2f %% (> %.2f %%), mean |dY| %s%s' % (
                    scene, tick, k, 100 * (s['changed_frac'] or 0), 100 * a.thr, s['mean_luma_diff'], ', crop ' + s['crop'] if s.get('crop') else ''))
        sc['perf'] = {r: perf_of(tops[r]) for r in ROLES}
        if not all(sc['perf'].values()): cmp['flags'].append('%s: no timing window for %s' % (scene, ', '.join(r for r in ROLES if not sc['perf'][r]))); continue
        sc['perf_flags'] = perf_flags(sc['perf']['base'], sc['perf']['branch'])
        for k, x, y, rel in sc['perf_flags']:
            cmp['flags'].append('%s SUSPICIOUS %s: %s -> %s (%s) - explain before merging' % (scene, k, x, y, 'from 0' if rel == float('inf') else '%+.0f %%' % (100 * rel)))
    return cmp


def summary(cmp, status=None):
    L = ['VISUAL CHECK (task 167) base %s vs branch %s, region threshold %.2f %% changed' % (cmp['base'], cmp['branch'], 100 * cmp['thr'])]
    for r, st in (status or {}).items(): L.append('%s phases: %s' % (r, ', '.join('%s %s' % kv for kv in st.items())))
    for scene, sc in cmp['scenes'].items():
        L.append('scene %s' % scene)
        for tick, res in sc['shots'].items():
            if res.get('error'): L.append('  T%s: %s' % (tick, res['error'])); continue
            L.append('  T%s: ' % tick + '; '.join('%s %s%s' % (k, s['changed_frac'], ' OVER' if s['over'] else '') for k, s in res['regions'].items()))
        if sc['perf'] and all(sc['perf'].values()):
            L.append('  performance (base -> branch):')
            for k, lab in PERF:
                a, b = sc['perf']['base'].get(k), sc['perf']['branch'].get(k)
                fl = next((f for f in sc['perf_flags'] if f[0] == k), None)
                L.append('    %-30s %s -> %s%s' % (lab, a, b, '   SUSPICIOUS' if fl else ''))
    L.append('FLAGS (%d)%s' % (len(cmp['flags']), ':' if cmp['flags'] else ': none'))
    L += ['  ' + f for f in cmp['flags']]
    L.append('look at crops/*.png (base | branch | diff x4) before merging; flags need an explanation, not just a re-run')
    return '\n'.join(L) + '\n'


def rc_of(status, cmp):
    allst = [v for st in status.values() for v in st.values()]
    if 'down' in allst: return 3
    if 'error' in allst: return 2
    return 1 if cmp['flags'] or any(v in ('deferred', 'skipped') for v in allst) else 0


# ------------------------------------------------------------------------------------------------ main
def main(argv=None, make_rig=None, hw_mod=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('base', nargs='?'); ap.add_argument('branch', nargs='?'); ap.add_argument('--scenes', default='b30_battle,battle1')
    ap.add_argument('--ticks', default='45,200'); ap.add_argument('--route', default='pan_only'); ap.add_argument('--seconds', type=float, default=16.0)
    ap.add_argument('--warmup', type=float, default=6.0); ap.add_argument('--slow', type=int, default=1000); ap.add_argument('--max-loads', type=int, default=32)
    ap.add_argument('--thr', type=float, default=0.002, help='a region is OVER above this changed share'); ap.add_argument('--regions', help='regions JSON (default: visual_check_regions.json)')
    ap.add_argument('--budget', type=float, default=3300.0, help='own deadline in s: phases not started before it are deferred (resume)')
    ap.add_argument('--tag'); ap.add_argument('--resume', metavar='RUN_DIR'); ap.add_argument('--analyse', metavar='RUN_DIR')
    ap.add_argument('--capture-only', action='store_true', help='allow a run where numpy / PIL are missing: shots only, --analyse later')
    a = ap.parse_args(argv)
    run_dir = a.resume or a.analyse
    if run_dir:
        saved = jload(os.path.join(run_dir, 'job.json'))
        for k, v in saved.items(): setattr(a, k, v)
        out_dir = run_dir
    else:
        if not (a.base and a.branch): ap.error('BASE_BUILD BRANCH_BUILD (or --resume / --analyse RUN_DIR)')
        out_dir = None
    a.scenes = a.scenes.split(',') if isinstance(a.scenes, str) else a.scenes; a.scenes = [s.strip() for s in a.scenes if s.strip()]
    a.ticks = [int(x) for x in a.ticks.split(',') if str(x).strip()] if isinstance(a.ticks, str) else a.ticks
    if any(t <= 0 or t > 3000 for t in a.ticks): ap.error('--ticks 1..3000')
    if not 1000 <= a.slow <= 4000: ap.error('--slow: per mille 1000..4000')
    try: import numpy, common                                              # noqa: the compare needs numpy / PIL on this host
    except ImportError as e:
        # PM 11-21: the PC's Python has no numpy / PIL. --capture-only takes the shots (edgeaa_job needs no numpy for that) and exits rc 2 at the compare;
        # the comparison is then written with --analyse RUN where numpy exists (WSL).
        if not getattr(a, 'capture_only', False): print('setup: numpy / PIL missing (%s); --capture-only shoots without the comparison' % e); return 2
        print('capture-only: numpy / PIL missing: shots only, the compare will exit rc 2; run --analyse RUN_DIR afterwards')
    if not a.analyse and run_dir is None:
        out_dir = os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'telemetry', 'visual_check', '%s_%s' % (a.tag or '%s_vs_%s' % (a.base, a.branch), time.strftime('%Y%m%d-%H%M%S')))
    os.makedirs(out_dir, exist_ok=True)
    jdump({k: getattr(a, k) for k in ('base', 'branch', 'scenes', 'ticks', 'route', 'seconds', 'warmup', 'slow', 'max_loads', 'thr', 'regions', 'budget', 'tag')}, os.path.join(out_dir, 'job.json'))
    status = {}
    if not a.analyse:
        hw = hw_mod or __import__('hw'); rel = 'mod/telemetry/visual_check/%s' % os.path.basename(out_dir)
        if make_rig is None:
            def make_rig(role, build): return EJ.JobRig(rel, out_dir, build)
        tok = hw.acquire('pm', task='167 visual check', ttl=7200); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
        os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
        deadline = time.time() + a.budget
        if getattr(hw, 'JOB', False): hw.DEADLINE = min(deadline + 900, hw.JOB_SOFT or 1e18)            # job mode: long steps carry their own deadline (task 164), this is the hard stop
        try:
            for role in ROLES:
                build = getattr(a, role)
                try: print('ensure_build', role, hw.ensure_build(build), flush=True)
                except Exception as e:
                    print('ensure_build %s failed: %s' % (build, e), flush=True); status[role] = {s: 'down' if 'down' in str(e).lower() else 'error' for s in a.scenes}; break
                a.build = build
                status[role] = run_build(role, build, a, out_dir, make_rig, log=lambda s: print(s, flush=True), deadline=deadline)
                if 'down' in status[role].values() or 'error' in status[role].values(): break
        finally:
            try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
            except Exception as e: print('release failed', e, flush=True)
    cmp = compare(out_dir, a); jdump(cmp, os.path.join(out_dir, 'compare.json'))
    txt = summary(cmp, status); open(os.path.join(out_dir, 'summary.txt'), 'w').write(txt); print(txt, end=''); print('out', out_dir)
    return 0 if a.analyse and not cmp['flags'] else rc_of(status, cmp) if status else (1 if cmp['flags'] else 0)


if __name__ == '__main__':
    sys.exit(main())
