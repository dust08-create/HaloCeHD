#!/usr/bin/env python3
"""psub280_job.py BUILD [--budget S] [--modes stock,splitj] [--reps N] [--restore BUILD] - #280: the b30_battle hang of psub mode 2 (psub276_job.py's rig).
One hw-bridge job: ensure_build, smoke (arm / disarm), scene-prepare b30_battle (via=pc), then the modes of --modes interleaved --reps times (stock splitj stock splitj ...)
on the saved scene (core-load between runs). A run that ends short of 390 trace ticks is a hang / reset: it is counted, the build is ensured again, the scene prepared
and psub armed again (the patches are gone), and the series goes on while the job budget allows (a new scene-prepare needs about 200 s). Modes: stock = psub_on 0,
stockj = the stock call + the mode 2 vz correction (3), split = 1, splitj = 2. A table of hangs per mode is printed at the end.
Dumps: telemetry/280/<tag>_b30_battle_<mode>[_<n>].bin / .json (psub_read.py)."""
import argparse, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import psub_job as P
import psub276_job as Q
hw = P.hw
PREP_S = 220.0                                           # a scene-prepare after a reset, with the margin


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build'); ap.add_argument('--budget', type=float, default=900.0); ap.add_argument('--restore', default='')
    ap.add_argument('--modes', default='stock,splitj'); ap.add_argument('--reps', type=int, default=1)
    a = ap.parse_args(); start = time.time(); budget_end = start + a.budget
    tok = hw.acquire('pm', task='psub280', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    print('lease {"token": "%s"}' % t, flush=True)
    os.environ.update(HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1'); hw.OWNER, hw.TOKEN = 'pm', t
    out_dir = os.path.join(hw.data_dir(), 'telemetry', '280'); rc = 1
    stat = {}                                            # mode -> [runs, hangs]
    def prepare():
        if Q._cli('--budget', '450', 'ensure_build', a.build):
            if Q._cli('--budget', '450', 'set_good', 't274bpta') or Q._cli('--budget', '450', 'ensure_build', a.build, 'retry=true'): raise RuntimeError('ensure_build failed')
        if not P.check_sites(False): raise RuntimeError('stock sites differ before arming')
        if not P.arm(True): raise RuntimeError('arm failed (psub_state %#x)' % P.sym32('psub_state'))
        if Q._cli('scene-prepare', 'b30_battle', 'via=pc'): raise RuntimeError('scene-prepare failed')
        if not P.arm(True) and not P.sym32('psub_state') == 1: raise RuntimeError('arm failed')
        Q.SKIP[0] = True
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
        runs = [(m, r) for r in range(a.reps) for m in a.modes.split(',')]
        for i, (mode, r) in enumerate(runs):
            if time.time() + 75 > budget_end: print('BUDGET: stop before run %d (%s)' % (i, mode), flush=True); break
            P.run_one(a.build, 'b30_battle', mode + ('' if a.reps == 1 else '_%d' % r), out_dir, budget_end) if False else None
            tag = mode
            # the dump name carries the repetition; run_one's mode argument selects the psub_on value, so map the name back after the run
            P.run_one(a.build, 'b30_battle', mode, out_dir, budget_end)
            for ext in ('.bin', '.json'):
                f = os.path.join(out_dir, '%s_b30_battle_%s%s' % (a.build, mode, ext))
                if os.path.exists(f) and a.reps > 1: os.replace(f, os.path.join(out_dir, '%s_b30_battle_%s_%d%s' % (a.build, mode, r, ext)))
            tn = P.sym32('psub_tn'); st = stat.setdefault(mode, [0, 0]); st[0] += 1
            print('RUN %d mode %s rep %d trace ticks %d' % (i, mode, r, tn), flush=True)
            if tn < P.TICKS:
                st[1] += 1; print('HANG/RESET in run %d (%s)' % (i, mode), flush=True)
                if i + 1 < len(runs) and time.time() + PREP_S + 75 < budget_end: prepare()
                else: print('BUDGET: no re-prepare, stop', flush=True); break
            else: Q.SKIP[0] = False
        rc = 0
    except Exception as e:
        print('FAILED', type(e).__name__, e, flush=True)
    finally:
        print('HANGTABLE ' + ' '.join('%s runs=%d hangs=%d' % (m, v[0], v[1]) for m, v in sorted(stat.items())), flush=True)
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
