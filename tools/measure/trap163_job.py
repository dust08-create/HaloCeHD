#!/usr/bin/env python3
"""trap163_job.py BUILD [cycles=20] [mode=direct|handback|both|relaunch] [selftest=1] [map=b30] [scene=NAME] [next_via=pc|auto]
- task 163a (BUG-046) repro with the trap armed.

OWNER PRESENT ONLY (): the console may freeze if the trap misses. Runs as a hw-bridge job under the pm lease
(like hw_cmds_job.py), every console step through tools/hw.py:
  ensure_build BUILD -> trap reset -> trap arm -> (selftest: to_game MAP, trap force v=1 with an OUT-OF-RANGE cluster (hw.py
  T163_FORCE_OOR; task 164: the build default 11 is valid on b30), the OOR capture must appear, clamped: proves the trap path on HW)
  -> CYCLES x { to_game MAP via=auto (from the ui map: the real menus, task 044) -> 10 s in game -> the ui load -> back }:
    mode direct   = `hw.py trap loadui` (the load_map ui that _vpad_handback sent before #225: the suspected trigger; every release is now a cold reboot, D-proc-102);
    mode handback = `hw.py vpad 0` then the lease released and re-acquired (the real _vpad_handback path);
    mode both     = cycles alternate direct / handback;
    mode relaunch = task 164, last night's sequence (11-16/17: a crash relaunch, then the acceptance job's next phase loaded c40
                    straight from the ui map): `hw.py relaunch` (kexec of dev.xbe, the KBC relaunch path: the title, ui map),
                    trap arm again (the relaunch cleared it), then the next scene: scene-prepare SCENE (scene=) or to_game MAP,
                    via next_via (default pc = the PC load_map from the ui map, attract timer armed: the suspect; auto = the
                    menus, the fixed path), 40 s in game (an attract bounce shows as the map back on ui: reported).
  Every hw.py call runs in job mode (HW_JOB=1: to_game via the menus / scene-load carry their own deadline).
  After every 5 cycles (and at the end / on a capture): `trap status`; a new capture stops the run and fetches D:\\debug.log
  (telemetry/t163_debug_<time>.log). Health is checked every cycle; console down -> exit 3 (power-cycle, then console-up).
State: telemetry/trap163_state.json (a second run resumes the cycle count; delete it to start over). Log: stdout (the job log).
Exit: 0 = cycles done, no capture; 2 = a capture (read the status / debug.log); 3 = console down; 1 = a step failed."""
import json, os, re, subprocess, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
import hw

ARGS = dict(cycles='20', mode='direct', selftest='1', map='b30', scene='', next_via='pc')
if len(sys.argv) < 2: sys.exit(__doc__)
BUILD = sys.argv[1]
for a in sys.argv[2:]:
    k, eq, v = a.partition('=')
    if not eq or k not in ARGS: sys.exit('unknown argument %s (have %s)' % (a, ', '.join(ARGS)))
    ARGS[k] = v
CYCLES, MODE, MAP, SCENE, NEXT_VIA = int(ARGS['cycles']), ARGS['mode'], ARGS['map'], ARGS['scene'], ARGS['next_via']
if MODE not in ('direct', 'handback', 'both', 'relaunch'): sys.exit('mode=direct|handback|both|relaunch')
if NEXT_VIA not in ('pc', 'auto', 'menu'): sys.exit('next_via=pc|auto|menu')
SP = os.path.join(hw.data_dir(), 'telemetry', 'trap163_state.json')
os.makedirs(os.path.dirname(SP), exist_ok=True)
T = {'token': None}


def now(): return time.strftime('%H:%M:%S')
def out(*a): print(now(), *a, flush=True)
def lease():
    tok = hw.acquire('pm', task='trap163', ttl=1800); T['token'] = tok['token'] if isinstance(tok, dict) else hw.TOKEN
def release():
    try: hw.OWNER, hw.TOKEN = 'pm', T['token']; hw.release('pm', T['token'])
    except Exception as e: out('release failed', e)
HEALTH_BUDGET = 240          # > hw.NONET_GRACE (180 s): a silent console is probed for the whole grace before it is latched (194b)
def run(*c, budget=150, must=True):
    env = dict(os.environ, HW_OWNER='pm', HW_TOKEN=T['token'], HW_JOB='1')         # task 164: job mode (long steps: own deadline)
    p = subprocess.run([sys.executable, os.path.join(MOD, 'tools', 'hw.py'), '--budget', str(budget)] + list(c), cwd=MOD, env=env,
                       capture_output=True, text=True, creationflags=hw.DS.win_flags())
    try: j = json.loads(p.stdout)
    except ValueError: j = {'ok': False, 'error': (p.stdout[-300:] + p.stderr[-300:])}
    out('>>', ' '.join(c), 'rc', p.returncode, '' if j.get('ok') else str(j)[:300])
    if p.returncode == 3: out('*** CONSOLE DOWN during', ' '.join(c)); save(); sys.exit(3)
    if must and not j.get('ok'): save(); sys.exit(1)
    return j.get('result') if j.get('ok') else None
S = json.load(open(SP)) if os.path.exists(SP) else {'build': BUILD, 'done': 0, 'caps': 0, 'selftest': False, 'log': []}
def save(): json.dump(S, open(SP, 'w'), indent=1)
if S.get('build') != BUILD: sys.exit('state file is for %s: delete %s to start over' % (S.get('build'), SP))


def status(tag):
    st = run('trap', 'status')
    s = st['st']
    out('trap', tag, 'captures', st['captures_total'], 'windows', s['windows'], 'clamped', s['clamped'], 'mirror', s['mirror_windows'],
        'loads', s['loads'], 'in_render', s['loads_in_render'], 'writer_logs', s['writer_logs'], 'renders', s['armed_renders'])
    S['log'].append({'t': now(), 'tag': tag, 'st': s, 'captures_total': st['captures_total']})
    return st


def fetch_debug_log():
    loc = 'telemetry/t163_debug_%s.log' % time.strftime('%Y%m%d_%H%M%S')
    run('get', 'debug.log', 'local=' + loc, must=False); out('debug.log ->', loc)


lease()
try:
    run('ensure_build', 'tag=' + BUILD, budget=160)
    if not S['done'] and not S['selftest']: run('trap', 'reset')
    run('trap', 'arm')
    run('health', budget=HEALTH_BUDGET)
    if ARGS['selftest'] == '1' and not S['selftest']:
        run('to_game', MAP, 'via=auto', budget=160)
        c0 = run('trap', 'status')['captures_total']
        run('trap', 'force', 'v=1'); time.sleep(3)                                # cl = hw.T163_FORCE_OOR (out of range)
        st = status('selftest')
        new = [c for c in st['captures'] if c['n'] >= c0]
        if not (new and 'OOR' in new[-1]['kinds'] and new[-1]['clamped'] and new[-1]['cl_site'].startswith('forced')):
            out('*** SELFTEST FAILED: the forced out-of-range cluster was not caught', new[-1:] if new else 'no capture'); save(); sys.exit(1)
        out('selftest OK: forced cluster caught and clamped, the console renders on'); S['selftest'] = True
        S['caps'] = st['captures_total']; run('trap', 'reset'); S['caps'] = 0; save()
    while S['done'] < CYCLES:
        i = S['done'] + 1; how = MODE if MODE != 'both' else ('direct' if i % 2 else 'handback')
        out('--- cycle %d/%d (%s)' % (i, CYCLES, how))
        if how == 'relaunch':
            r = run('relaunch', budget=160); out('relaunched:', r)
            run('trap', 'arm'); S['caps'] = 0                                     # the relaunch cleared t163_on and the capture ring
            nxt = run('scene-prepare', SCENE, 'via=' + NEXT_VIA, budget=160) if SCENE else run('to_game', MAP, 'via=' + NEXT_VIA, budget=160)
            out('next scene:', SCENE or MAP, 'via', NEXT_VIA, (nxt or {}).get('via') or ((nxt or {}).get('map')))
            S['log'].append({'t': now(), 'cycle': i, 'relaunch': r, 'next': SCENE or MAP, 'via': NEXT_VIA}); save()
            time.sleep(40)
            h = run('health', budget=HEALTH_BUDGET)
            m = ((h or {}).get('pong') or {}).get('map')
            if m == 'ui': out('*** ATTRACT BOUNCE: the level went back to the ui map within 40 s (cycle %d)' % i); S.setdefault('bounces', []).append(i)
        elif how == 'direct':
            run('to_game', MAP, 'via=auto', budget=160); time.sleep(10)
            run('trap', 'loadui')
        else:
            run('to_game', MAP, 'via=auto', budget=160); time.sleep(10)
            run('vpad', '0'); release(); time.sleep(5); lease()        # lease release -> _vpad_handback: always a cold reboot (D-proc-102, #225) + vpad off
        run('health', budget=HEALTH_BUDGET)
        S['done'] = i; save()
        if i % 5 == 0 or i == CYCLES or how == 'relaunch':                   # (relaunch: every cycle, the next relaunch clears the ring)
            st = status('cycle %d' % i)
            if st['captures_total'] > S['caps']:
                for c in st['captures'][-(st['captures_total'] - S['caps']):]:
                    out('*** CAPTURE', c['n'], c['kinds'], 'cluster', c['cluster'], 'count', c['count'], 'bsp', c['bsp'], 'snap_bsp',
                        c['snap_bsp'], 'caller', c['caller'], 'in_render', c['in_render'], 'cl_site', c['cl_site'], 'notes', c['notes'])
                S['caps'] = st['captures_total']; save(); fetch_debug_log(); sys.exit(2)
    out('DONE: %d cycles, no capture' % S['done']); save()
finally:
    release()
