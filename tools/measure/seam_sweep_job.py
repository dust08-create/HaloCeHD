#!/usr/bin/env python3
"""seam_sweep_job.py MATRIX.json [BUILD] [extra run args, e.g. --retry-locked] - task 073: run tools/aa_eval/seam_sweep.py as a hw-bridge job (the bridge only runs
tools/measure/*.py; the PM VM kills processes when its call ends). Takes the lease (owner pm, auto-renewed by hw.need),
ensure_build BUILD if given (written into a copy of the matrix as "build"), runs `seam_sweep.py run`, releases the lease,
exits with the sweep's code (3 = console locked: power-cycle + console-up, then submit the same job again; it resumes)."""
import json, os, subprocess, sys, tempfile
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
import hw
def main():
    if len(sys.argv) < 2: sys.exit(__doc__)
    mx = sys.argv[1]; build = sys.argv[2] if len(sys.argv) > 2 else ''
    tok = hw.acquire('pm', task='073', ttl=900)
    env = dict(os.environ, HW_OWNER='pm', HW_TOKEN=tok['token'] if isinstance(tok, dict) else hw.TOKEN)
    rc = 1
    try:
        if build:
            hw.OWNER, hw.TOKEN = 'pm', env['HW_TOKEN']
            print('ensure_build', hw.ensure_build(build), flush=True)
            d = json.load(open(mx)); d['build'] = build
            fd, mx2 = tempfile.mkstemp(suffix='.json', dir=os.path.join(hw.data_dir(), 'telemetry')); os.write(fd, json.dumps(d, indent=1).encode()); os.close(fd)
            mx = mx2
        sys.stdout.flush(); rc = subprocess.call([sys.executable, os.path.join(MOD, 'tools', 'aa_eval', 'seam_sweep.py'), 'run', mx] + sys.argv[3:], cwd=MOD, env=env, stdout=sys.stdout, stderr=subprocess.STDOUT, creationflags=hw.DS.win_flags()); print('sweep exit', rc, 'python', sys.executable, flush=True)
    finally:
        try: hw.OWNER, hw.TOKEN = 'pm', env['HW_TOKEN']; print('release', hw.release('pm', env['HW_TOKEN']), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    sys.exit(rc)
main()
