#!/usr/bin/env python3
"""psub280_job.py BUILD [--budget S] [--modes stockj,splitj] [--restore BUILD] - #280: the b30_battle hang of psub mode 2 (psub276_job.py's rig).
One hw-bridge job: ensure_build, smoke (arm / disarm), scene-prepare b30_battle (via=pc), then each mode of --modes on the saved scene in order, stopping
after the first run that ends short of 390 trace ticks (a hang resets the console: the next mode needs a new scene-prepare = a new job). The modes:
stockj = the stock call + the mode 2 vz correction (psub_on 3), splitj = mode 2. Dumps: telemetry/280/<tag>_b30_battle_<mode>.bin / .json (psub_read.py)."""
import argparse, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import psub_job as P
import psub276_job as Q
hw = P.hw


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build'); ap.add_argument('--budget', type=float, default=900.0); ap.add_argument('--restore', default='')
    ap.add_argument('--modes', default='stockj,splitj')
    a = ap.parse_args(); start = time.time(); budget_end = start + a.budget
    tok = hw.acquire('pm', task='psub280', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    print('lease {"token": "%s"}' % t, flush=True)
    os.environ.update(HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1'); hw.OWNER, hw.TOKEN = 'pm', t
    out_dir = os.path.join(hw.data_dir(), 'telemetry', '280'); rc = 1
    try:
        if Q._cli('--budget', '450', 'ensure_build', a.build):
            if Q._cli('--budget', '450', 'set_good', 't274bpta') or Q._cli('--budget', '450', 'ensure_build', a.build, 'retry=true'): raise RuntimeError('ensure_build failed')
        if not P.check_sites(False): raise RuntimeError('stock sites differ before arming')
        if not P.arm(True): raise RuntimeError('arm failed')
        if not P.arm(False): raise RuntimeError('disarm failed')
        print('SMOKE PASS', flush=True)
        Q.upload(P.REC_NAME, P.recording())
        if Q._cli('scene-prepare', 'b30_battle', 'via=pc'): raise RuntimeError('scene-prepare failed')
        if not P.arm(True): raise RuntimeError('arm failed (psub_state %#x)' % P.sym32('psub_state'))
        Q.SKIP[0] = True
        for mode in a.modes.split(','):
            P.run_one(a.build, 'b30_battle', mode, out_dir, budget_end)
            tn = P.sym32('psub_tn'); print('MODE %s trace ticks %d' % (mode, tn), flush=True)
            if tn < P.TICKS: print('SHORT RUN (hang or reset): stop here', flush=True); break
            Q.SKIP[0] = False                                  # the next mode reloads the slot
        rc = 0
    except Exception as e:
        print('FAILED', type(e).__name__, e, flush=True)
    finally:
        try: Q._cli('resume')
        except Exception as e: print('resume failed', e, flush=True)
        try: P.cmd_poke('psub_cmd', 2); time.sleep(2.5); print('final psub_state', hex(P.sym32('psub_state')), flush=True)
        except Exception as e: print('disarm failed', e, flush=True)
        try: Q._cli('poke', 'addr=psub_on', 'hex=00')
        except Exception as e: print('psub_on reset failed', e, flush=True)
        try: hw.agent('play', 10, on=False)
        except Exception as e: print('play off failed', e, flush=True)
        if a.restore:
            try: Q._cli('--budget', '450', 'ensure_build', a.restore)
            except Exception as e: print('restore failed', e, flush=True)
        try: print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
        print('job seconds', round(time.time() - start, 1), flush=True)
    sys.exit(rc)


if __name__ == '__main__': main()
