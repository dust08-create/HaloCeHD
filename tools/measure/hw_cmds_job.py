#!/usr/bin/env python3
"""hw_cmds_job.py CMD... - run hw.py commands as a hw-bridge job under the pm lease (the bridge refuses token args).
Commands are separated by ';;' (e.g. ensure_build tag=X ;; poke addr=sym hex=01 ;; sleep 20 ;; health).
--crash-hunt adds --require-deployed to every ensure_build. 'sleep N' waits N s. The lease is released at the end, and kept (ttl 1800) only when the last command is 'keep'; a trailing 'release' is not a command (hw.py: unknown subcommand, #253). Stops at the first failing command.
Task 164: every hw.py runs in job mode (HW_JOB=1): long steps (to_game via the menus, scene-load) carry their own deadline, so
scene-load works after other commands; --budget may go up to 900. 'scene-load NAME' runs scene-prepare (map via=auto + deathless).
#328: 'wait-map [S]' waits (bounded, default 60 s, passive) until the console reports a map other than ui: put it after an ensure_build / relaunch and before scene-load (a redeploy leaves the profile menu up for a while).
set_good and ensure_build carry their own job-mode deadline (about 155 s / the deploy wait), still inside the job's ticket budget.
#283: 'profile stock|owner [WAIT_S]' puts the console in a hardware profile (stock = slow disk mode 1 + g_slow_pm 1910, owner = disk off + 1000), prints one `profile {json}` line
(before / after / in_force) and fails unless both are in force; 'profile status' prints the live state. The job puts both back when it ends, also after a failed command.
A reboot (ensure_build, relaunch, a crash) resets the profile: give `profile` after the last one. tools/measure/stock_profile.py has the details."""
import os, subprocess, sys, time
if '--help' in sys.argv[1:] or '-h' in sys.argv[1:] or len(sys.argv) < 2:   # #278-7: before hw is imported and before the lease is taken (a --help run used to hold it, then release it with a vpad skip)
    print(__doc__); sys.exit(0 if len(sys.argv) >= 2 else 2)
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
import hw
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stock_profile as SP                                                    # (#283: tools/measure is sys.path[0], the script's own directory)
crash_hunt = '--crash-hunt' in sys.argv[1:]
cmds, cur = [], []
for a in (x for x in sys.argv[1:] if x != '--crash-hunt'):
    if a == ';;':
        if cur: cmds.append(cur); cur = []
    else: cur.append(a)
if cur: cmds.append(cur)
import json, re
at = cmds[0][0][1:] if cmds and cmds[0][0].startswith('@') else None
if at:
    cmds[0] = cmds[0][1:]
    if not cmds[0]: cmds.pop(0)
if not cmds:                                                                   # nothing to run: no lease for it
    print('hw_cmds_job: no command given (--help)', file=sys.stderr); sys.exit(2)
try:
    tok = hw.acquire('pm', task='hwcmds', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    print('lease {"token": "%s"}' % t, flush=True)                     # (a later job can reuse it with @THISJOB)
except hw.HwError:
    if not at: raise
    t = re.search(r'"token": "([0-9a-f]+)"', open(os.path.join(hw.AG, 'jobs', at + '.log')).read()).group(1)
env = dict(os.environ, HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1')                 # task 164: job mode
rc = 0
prof = SP.JobProfile(SP.HwConsole(hw), out=lambda m: print(m, flush=True))     # #283: `profile stock|owner|status`; what it changed goes back below
try:
    for c in cmds:
        print('>>', ' '.join(c), flush=True)
        if c[0] == 'sleep': time.sleep(float(c[1])); continue
        if c[0] == 'keep': continue
        if c[0] == 'profile':
            hw.OWNER, hw.TOKEN = 'pm', t                                           # (in this process: the peeks and pokes of the profile run under the job's lease)
            rc = prof.command(c[1:]); print('<< rc', rc, flush=True)
            if rc: break
            continue
        if crash_hunt and c[0] == 'ensure_build' and '--require-deployed' not in c: c = c + ['--require-deployed']
        if c[0] == 'scene-load': c = ['scene-prepare'] + c[1:]
        rc = subprocess.call([sys.executable, os.path.join(MOD, 'tools', 'hw.py')] + c, cwd=MOD, env=env, stdout=sys.stdout, stderr=subprocess.STDOUT, creationflags=hw.DS.win_flags())
        print('<< rc', rc, flush=True)
        if rc: break
except Exception as e:                                                         # (an OSError from subprocess.call, a bad sleep argument): the rc stays failed, the restore and the release below still run
    print('job error', repr(e), flush=True); rc = rc or 1
finally:
    if prof.found is not None:                                                      # #283: both knobs back, after a failed command too (the console may be down: then it says so and rc stays failed)
        hw.OWNER, hw.TOKEN = 'pm', t
        rc = prof.restore_all() or rc
if not (cmds and cmds[-1][:1] == ['keep']):                             # release the lease unless the last command is 'keep'
    try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
    except Exception as e: print('release failed', e, flush=True)
sys.exit(rc)
