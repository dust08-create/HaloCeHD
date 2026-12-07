#!/usr/bin/env python3
"""task 067: SEAM model-table pool cap sweep on HW (telem build). One phase per call (each fits one ~170 s shell call):
  python3 tools/measure/pool_sweep.py CAP_KB warm|meas [SCENE=beach]
  python3 tools/measure/pool_sweep.py CAP_KB warm   scene-load beach, seam on, pkb CAP, the route once (warm-up), counters reset
  python3 tools/measure/pool_sweep.py CAP_KB meas   the route again, then status -> telemetry/task067/pool_CAP.json + one summary line
Needs HW_OWNER / HW_TOKEN (a lease). CAP_KB 0 = the build's default cap. The route: 4 x quarter turns right, 5 s forward, 5 s back,
a half turn left (~25 s at 30 fps). Load the scene's map at ITS difficulty first (`to_game c20 normal`;
agent/hw_scenes.json): a core of another difficulty is skipped silently (player not moved). Every pass starts from the saved scene 'beach' (b30) only in `warm`."""
import json, os, subprocess, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); import deploy_safety as DS
ROUTE = [('look', '20000', '0', '360'), ('move', '0', '20000', '150'), ('move', '0', '-20000', '150'), ('look', '-20000', '0', '180')]   # (11-10: 4 commands, not 7: BUG-040 locks came under heavy command traffic)

def hw(*a):
    p = subprocess.run([sys.executable, os.path.join(MOD, 'tools/hw.py')] + list(a), capture_output=True, text=True, cwd=MOD, creationflags=DS.win_flags())
    try: d = json.loads(p.stdout)
    except ValueError: d = {'ok': False, 'error': p.stdout[-300:] + p.stderr[-300:]}
    if not d.get('ok'): raise SystemExit('hw %s failed: %s' % (' '.join(a), d.get('error')))
    return d['result']

def route():
    for r in ROUTE: hw(*r)

cap, phase = int(sys.argv[1]), sys.argv[2]
scene = sys.argv[3] if len(sys.argv) > 3 else 'beach'
if phase == 'warm' and not os.environ.get('NOLOAD'):                  # #480: a name that is no scene is refused before anything is sent
    import hw as HW, img319_job as IJ; IJ.require_scenes(HW, [scene], 'scene-load')
if phase == 'warm':
    if not os.environ.get('NOLOAD'):                  # NOLOAD=1: keep the loaded scene, step the cap live (fewer loads per boot: BUG-040)
        hw('scene-load', scene, 'tol=%s' % os.environ.get('SCENE_TOL', '0.01'))   # (deathless: scene-load sets it, task 164)
    hw('seam', 'on'); hw('seam', 'set', 'mode=pkb', 'v=%d' % cap)
    time.sleep(5); route(); g = hw('seam', 'status')['pool']
    os.makedirs(os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'telemetry/task067'), exist_ok=True)
    json.dump(g, open(os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'telemetry/task067/warm_%s_%d.json' % (scene, cap)), 'w'))   # (reset zeroes the pool gauges)
    hw('seam', 'cmd', 'mode=reset'); print(json.dumps({'cap': cap, 'warm_used_kb': g['used_kb'], 'warm_peak_kb': g['peak_kb'], 'warm_evict': g['evict']}))
else:
    route(); time.sleep(1); s = hw('seam', 'status')
    os.makedirs(os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'telemetry/task067'), exist_ok=True)
    json.dump(s, open(os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'telemetry/task067/pool_%s_%d.json' % (scene, cap)), 'w'), indent=1)
    r, k, p = s['rigid'], s['skin'], s['pool']; f = max(r['frames'], 1)
    print(json.dumps({'scene': scene, 'cap': cap, 'frames': r['frames'], 'used_kb': p['used_kb'], 'peak_kb': p['peak_kb'], 'pool_kb': p['pool_kb'],
        'rig_us': r['cpu_mean_us'], 'skin_us': k['cpu_mean_us'], 'rig_usmax': r['usmax'], 'skin_usmax': k['usmax'],
        'evict': p['evict'], 'refused': p['refused'], 'rebuilt': p['rebuilt'], 'builds': r['build'] + k['build'],
        'stream_n': p['stream']['hit'], 'stream_kb': p['stream']['kb'], 'stream_max': p['stream']['us_max'], 'swait': p['stream']['wait'],
        # task 067: stream_max is now CPU us of one stream call; the disk wait is the latency (first issue to resident), issue_us_max the longest NtReadFile call
        'lat_fr': p['stream'].get('latency_frames_max'), 'lat_us': p['stream'].get('latency_us_max'), 'issue_us': p['stream'].get('issue_us_max'), 'inflight_max': p['stream'].get('inflight_max'),
        'frame_us_max': p.get('budget', {}).get('frame_us_max'), 'build_us_max': p.get('budget', {}).get('build_us_max'), 'build_wait': p.get('budget', {}).get('build_wait'),
        'wr_us_max': p['smm'].get('writer_step_us_max'),
        'shed': r['shed'], 'lines': s['lines_mean'], 'hook_max': s['cpu_us']['hook_max']}))
