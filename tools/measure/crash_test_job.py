#!/usr/bin/env python3
"""crash_test_job.py [WAIT_HEALTHY_S]     - the deliberate crash-catcher test (11-15 recipe): optionally wait until the boot is healthy
(default 75 s), poke tl_crash_test=1, then poll with PING ONLY up to 240 s for the console to answer again and report which build came back
(dev.xbe's tag = the reboot worked; good.xbe's = the boot guard fell back).
Silence = HANG (#160): the job exits 3 with "RESULT HANG", records the console-down latch if nobody has yet, and NEVER clears it:
only the owner's power cycle plus the PM's `console-up --confirm-owner-reset` does (a job that clears it itself hid the hang, 11-30).

crash_test_job.py --recover NAME         - the evidence step after that power cycle and the PM's console-up: the FIRST console command
is `get h720boot.flg` -> telemetry/console/NAME.flg (parsed with deploy_safety.parse_boot_flg and printed), before any other build is
deployed or booted by anything. Then one ping. It refuses (exit 3) while the latch is still set, which is the point."""
import json, os, re, subprocess, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); import hw, deploy_safety as DS

POLL_S, POLL_STEP = 240, 10
EXIT_HANG = 3
EXIT_CLEANUP = 4
CLEANUP_SCENE = 'b30_battle'


def wait_back(ping, timeout=POLL_S, step=POLL_STEP, sleep=time.sleep, clock=time.time):
    """poll ping() every `step` s for `timeout` s. ping() returns the answering build's tag, or raises (silence / refused).
    -> {'back': tag or None, 'seconds': float, 'errors': [...]}; a ConsoleDown from ping (the agent latched the console meanwhile)
    ends the wait at once: nothing can be sent to a latched console, so it is a hang."""
    t0 = clock(); errs = []
    while clock() - t0 < timeout:
        sleep(step)
        try:
            b = ping()
            if b: return {'back': b, 'seconds': clock() - t0, 'errors': errs}
        except hw.ConsoleDown as e:
            errs.append('latched: ' + str(e)[:160]); return {'back': None, 'seconds': clock() - t0, 'errors': errs, 'latched': True}
        except Exception as e: errs.append('%s %s' % (type(e).__name__, str(e)[:120]))
    return {'back': None, 'seconds': clock() - t0, 'errors': errs}


def hang(res, latch=None):
    """the verdict for silence: leave (or set) the latch, never clear it. `latch` = hw.set_latch (injectable). -> exit code"""
    print('RESULT HANG: NO REPLY after %.0f s: the console needs the OWNER power cycle, then the PM runs console-up --confirm-owner-reset, '
          'then this job with --recover NAME (the latch stays set until then)' % res['seconds'], flush=True)
    if not res.get('latched'):
        try: (latch or hw.set_latch)('crash_test_job: no ping answer for %.0f s after the planted crash (hang)' % res['seconds'])
        except hw.ConsoleDown: pass
    return EXIT_HANG


def fetch_boot_flg(get, name):
    """the first thing after a power cycle: D:\\h720boot.flg -> telemetry/console/<name>.flg, parsed. get(console_name, local) is hw.get
    (injectable); the parse is deploy_safety.parse_boot_flg on the bytes that really landed in the file."""
    if not re.fullmatch(r'[A-Za-z0-9._-]+', name): raise ValueError('bad NAME %r' % name)
    rel = 'mod/telemetry/console/%s.flg' % name
    get(DS.BOOT_FLG, rel)
    _, here = hw._local(rel)
    with open(here, 'rb') as f: rec = DS.parse_boot_flg(f.read())
    rec['file'] = here
    return rec


def _leased(f):
    """run f() holding a short lease of 'pm' (released at once, as the poll always did)"""
    tk = hw.acquire('pm', task='crash_test_poll', ttl=600); t = tk['token'] if isinstance(tk, dict) else hw.TOKEN
    hw.OWNER, hw.TOKEN = 'pm', t
    try: return f()
    finally:
        try: hw.release('pm', t)
        except Exception: pass


def ping_held():
    """one ping under a lease the caller already holds (hw.OWNER / hw.TOKEN set): the build tag that answers; raises on silence"""
    return (hw.agent('ping', 10, timeout=3) or {}).get('build')


def ping_build():
    """one ping under its own short lease (--recover): the build tag that answers (None when the pong has none); raises on silence"""
    return _leased(ping_held)


def cleanup(run, scene=CLEANUP_SCENE):
    """#188: after a successful return the console may sit in the attract demo / gameplay, which fails the lease release's menu-drawn
    check (CLEAN_FAILED, GPU est < 50 %). Bring it to a drawn menu the way hw_cmds_job does: scene-load SCENE (= scene-prepare) then
    to_menu. run(*hw_args) -> (rc, text) (injectable). Stops at the first failing step. -> (ok, [(cmd, rc)])"""
    steps = []
    for c in (('scene-prepare', scene), ('to_menu',)):
        rc, out = run(*c)
        print('cleanup >>', ' '.join(c), '<< rc', rc, (out or '').strip()[-200:], flush=True)
        steps.append((' '.join(c), rc))
        if rc: return False, steps
    return True, steps


def main(argv):
    if argv[:1] == ['--recover']:
        if len(argv) != 2: sys.exit('usage: crash_test_job.py --recover NAME')
        try:
            rec = _leased(lambda: fetch_boot_flg(lambda n, l: hw.get(n, local=l, overwrite=True), argv[1]))
            print('BOOT_RECORD', json.dumps(rec, sort_keys=True), flush=True)
            print('RESULT RECOVERY ping build', ping_build(), flush=True); return 0
        except hw.ConsoleDown as e: print('RESULT STILL LATCHED:', str(e)[:300], flush=True); return EXIT_HANG
    wait = float(argv[0]) if argv else 75
    def run(*c, env=None):
        return subprocess.run([sys.executable, os.path.join(MOD, 'tools', 'hw.py')] + list(c), cwd=MOD, env=env, capture_output=True, text=True, creationflags=DS.win_flags()).stdout
    # #215: ONE lease for the whole job (poke, poll, cleanup). hw.release runs the clean check (menu drawn, GPU EST >= 50 %), so it
    # happens once, at the very end and after the #188 cleanup; a release between polls hit the post-reboot attract demo (CLEAN_FAILED).
    tok = hw.acquire('pm', task='crash_test', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    env = dict(os.environ, HW_OWNER='pm', HW_TOKEN=t)
    b0 = re.search(r'"build":\s*"([^"]+)"', run('health', env=env)); print('before', b0 and b0.group(1), flush=True)
    time.sleep(wait)
    print('poke', run('poke', 'tl_crash_test', '01', '--no-verify', env=env)[:200], flush=True)
    hw.OWNER, hw.TOKEN = 'pm', t
    res = wait_back(ping_held)
    for e in res['errors'][-5:]: print('poll', e, flush=True)
    if not res['back']:
        code = hang(res)
        try: hw.release('pm', t)                              # console not heard: the hand-back skips, the latch stays
        except Exception as e: print('release failed', e, flush=True)
        return code
    print('RESULT back as %s after %.0f s' % (res['back'], res['seconds']), flush=True)
    return clean_after_return(t)


def clean_after_return(t):
    """success path only: on the lease `t` the job still holds, in job mode (long steps carry their own deadline): cleanup(), then the one
    release (the full clean check). -> exit code"""
    env = dict(os.environ, HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1')
    def run_hw(*c):
        r = subprocess.run([sys.executable, os.path.join(MOD, 'tools', 'hw.py')] + list(c), cwd=MOD, env=env, capture_output=True, text=True, creationflags=DS.win_flags())
        return r.returncode, r.stdout + r.stderr
    try: ok, steps = cleanup(run_hw)
    finally:
        try: hw.OWNER, hw.TOKEN = 'pm', t; hw.release('pm', t)
        except Exception as e: print('cleanup release failed', e, flush=True)
    print('RESULT CLEANUP %s %s' % ('ok' if ok else 'FAILED', steps), flush=True)
    return 0 if ok else EXIT_CLEANUP


if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
