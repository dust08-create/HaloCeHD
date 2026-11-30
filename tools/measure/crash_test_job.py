#!/usr/bin/env python3
"""crash_test_job.py [WAIT_HEALTHY_S] - the deliberate crash-catcher test (11-15 recipe): optionally wait until the boot is healthy
(default 75 s), poke tl_crash_test=1, then poll up to 240 s for the console to answer again and report which build came back
(dev.xbe's tag = the reboot worked; good.xbe's = the boot guard fell back; silence = hang: the owner must power-cycle)."""
import os, subprocess, sys, time, re
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); import hw
wait = float(sys.argv[1]) if len(sys.argv) > 1 else 75
def run(*c, env=None):
    return subprocess.run([sys.executable, os.path.join(MOD, 'tools', 'hw.py')] + list(c), cwd=MOD, env=env, capture_output=True, text=True, creationflags=hw.DS.win_flags()).stdout
tok = hw.acquire('pm', task='crash_test', ttl=900); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
env = dict(os.environ, HW_OWNER='pm', HW_TOKEN=t)
b0 = re.search(r'"build":\s*"([^"]+)"', run('health', env=env)); print('before', b0 and b0.group(1), flush=True)
time.sleep(wait)
print('poke', run('poke', 'tl_crash_test', '01', '--no-verify', env=env)[:200], flush=True); t0 = time.time()
hw.OWNER, hw.TOKEN = 'pm', t
try: hw.release('pm', t)
except Exception: pass
back = None
while time.time() - t0 < 240:
    time.sleep(10)
    subprocess.run([sys.executable, os.path.join(MOD, 'tools', 'hw.py'), 'console-up', '--confirm-owner-reset', '--owner', 'pm', '--note', 'crash_test_job planned crash'], cwd=MOD, capture_output=True, creationflags=hw.DS.win_flags())
    try:
        tk = hw.acquire('pm', task='crash_test_poll', ttl=600); tt = tk['token'] if isinstance(tk, dict) else hw.TOKEN
        h = run('health', env=dict(os.environ, HW_OWNER='pm', HW_TOKEN=tt)); hw.OWNER, hw.TOKEN = 'pm', tt; hw.release('pm', tt)
        m = re.search(r'"build":\s*"([^"]+)"', h)
        if m: back = m.group(1); break
    except Exception as e: print('poll', type(e).__name__, str(e)[:120], flush=True)
print('RESULT', 'back as %s after %.0f s' % (back, time.time() - t0) if back else 'NO REPLY after 240 s: hang, owner power-cycle needed')
