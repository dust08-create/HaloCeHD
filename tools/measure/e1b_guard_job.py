#!/usr/bin/env python3
"""e1b_guard_job.py CMD... - hw_cmds_job.py plus two guard commands, so a long E1b cannot pass across a reset (task 220g).
Same command syntax as hw_cmds_job.py (';;' separated hw.py commands, 'sleep N', 'keep').
  guard-snap            ping the console now and remember {boot, build, presents, ticks}; fails if there is no answer.
  guard-check [MIN]     ping again; FAIL (rc 3, the job stops) when the boot id changed, the build changed, the presents did not
                        advance by at least MIN (default 100), or a crash_*.txt newer than the first snap appeared in telemetry/.
                        A missing boot id in the ping (older build) falls back to: presents never go DOWN (a reboot restarts them).
Why: ch0695b (11-23 14:19) reset the console about 2 s after the knobs went on; the job only peeked counters at its end and read the
relaunched STOCK console as a pass. Put guard-snap + the counter peeks BEFORE the long sleep and guard-check + the peeks after it.
The job log prints one 'GUARD ...' line per command; rc 3 = reset / no progress."""
import glob, json, os, re, subprocess, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
import hw


def split(argv):
    cmds, cur = [], []
    for a in argv:
        if a == ';;':
            if cur: cmds.append(cur); cur = []
        else: cur.append(a)
    if cur: cmds.append(cur)
    return cmds


def ping():
    p = hw.agent('ping', 10, timeout=3) or {}
    return {'boot': hw._boot_id(p.get('boot')), 'build': p.get('build'), 'presents': p.get('presents'), 'ticks': p.get('ticks'), 't': time.time()}


def crashes_after(t0):
    return sorted(c for c in glob.glob(os.path.join(hw.data_dir(), 'telemetry', 'crash_*.txt')) if os.path.getmtime(c) > t0)


def check(snap, now, need):
    why = []
    if snap['boot'] is not None and now['boot'] is not None and snap['boot'] != now['boot']: why.append('boot id %x -> %x' % (snap['boot'], now['boot']))
    if snap['build'] != now['build']: why.append('build %s -> %s' % (snap['build'], now['build']))
    if not (isinstance(snap['presents'], int) and isinstance(now['presents'], int)): why.append('no presents in the ping')
    elif now['presents'] < snap['presents']: why.append('presents went DOWN %d -> %d (a reboot)' % (snap['presents'], now['presents']))
    elif now['presents'] - snap['presents'] < need: why.append('presents advanced only %d (need %d)' % (now['presents'] - snap['presents'], need))
    c = crashes_after(snap['t'])
    if c: why.append('new crash record(s): ' + ', '.join(os.path.basename(x) for x in c))
    return why


cmds = split(sys.argv[1:])
import img319_job as IJ                                                          # #480: a scene-load of a name that is no scene is refused before the lease
for c in cmds:
    if c[:1] == ['scene-load'] and len(c) > 1: IJ.require_scenes(hw, [c[1]], 'scene-load')
tok = hw.acquire('pm', task='e1bguard', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
print('lease {"token": "%s"}' % t, flush=True)
hw.OWNER, hw.TOKEN = 'pm', t
env = dict(os.environ, HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1')
rc, snap = 0, None
for c in cmds:
    print('>>', ' '.join(c), flush=True)
    if c[0] == 'sleep': time.sleep(float(c[1])); continue
    if c[0] == 'keep': continue
    if c[0] == 'guard-snap':
        try: snap = ping()
        except hw.HwError as e: print('GUARD FAIL: no answer to the ping: %s' % str(e)[:200], flush=True); rc = 3; break
        print('GUARD snap', json.dumps(snap), flush=True); continue
    if c[0] == 'guard-check':
        if snap is None: print('GUARD FAIL: guard-check without guard-snap', flush=True); rc = 3; break
        try: now = ping()
        except hw.HwError as e: print('GUARD FAIL: no answer to the ping: %s' % str(e)[:200], flush=True); rc = 3; break
        why = check(snap, now, int(c[1]) if len(c) > 1 else 100)
        print('GUARD now', json.dumps(now), flush=True)
        if why: print('GUARD FAIL: ' + '; '.join(why), flush=True); rc = 3; break
        print('GUARD ok: same boot / build, presents +%d' % (now['presents'] - snap['presents']), flush=True); continue
    if c[0] == 'scene-load': c = ['scene-prepare'] + c[1:]
    rc = subprocess.call([sys.executable, os.path.join(MOD, 'tools', 'hw.py')] + c, cwd=MOD, env=env, stdout=sys.stdout, stderr=subprocess.STDOUT, creationflags=hw.DS.win_flags())
    print('<< rc', rc, flush=True)
    if rc: break
if not (cmds and cmds[-1][:1] == ['keep']):
    try: print('release', hw.release('pm', t), flush=True)
    except Exception as e: print('release failed', e, flush=True)
sys.exit(rc)
