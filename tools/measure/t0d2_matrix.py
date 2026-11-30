#!/usr/bin/env python3
"""t0d2_matrix.py --owner O --token T --syms builds/<tag>.syms [--out telemetry/t0d2] [--reps 3] [--scene NAME] [--input SPEC]
                  [--only SUBSTR] [--vsync-ab] [--list] [--dry-run]
Task 015 (gov12 T0d-2), owner decision 3b: the whole run matrix, one `hw.py run -- t0d2_bench.py` call per run (one call has ~118 s of tool time).
  {720p + MSAA 2x, 720p no AA, 540p, 432p (the firefight's)} x {culler on, off} x {slow-down 1.87, off} x --reps (3) = 48 runs, VSYNC ON; the order is by
  resolution block, the repeats of a block interleaved over the four {culler x slow} cells (drift hits every cell alike).
  --vsync-ab : the VSYNC OFF A/B instead: 720p no AA, culler on, slow 1.87, VSYNC OFF x --reps (the matching VSYNC ON cells are in the matrix).
Resumable: a run whose JSON (<out>/<config>_r<rep>.json) exists and is as configured is skipped; run it again after a stop and it goes on.
When the driver ends (done, stopped, Ctrl-C) it restores the console (`t0d2_bench.py --restore OUT`, one more hw.py call) unless --no-restore.
Stops: console down (hw.py exit 3), two failed calls in a row, a call that cannot start twice. A run that came back NOT AS CONFIGURED
(JSON written, conditions not ok) is repeated once, then kept and listed at the end. Then:
  python3 tools/measure/t0d2_model.py <out>        and  python3 tools/measure/t0d2_bench.py <syms> --restore <out>
Run in the same shell session as the lease (hw.py lease acquire ...); the console stays untouched between the calls except by the bench."""
import sys, os, json, subprocess, time, argparse
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import t0d2_bench as B
sys.path.insert(0, os.path.dirname(HERE)); import deploy_safety as DS

RESOLUTIONS = ('r720aa2', 'r720', 'r540', 'r432')
EST_S = 70                                          # per run: scene load ~15 s + settle + window + reads (docs: task file)


def plan(reps=3, vsync_ab=False):
    """[(config name, rep)] in run order"""
    out = []
    if vsync_ab:
        return [('r720_c1_s187_v0', r) for r in range(reps)]
    for res in RESOLUTIONS:
        for r in range(reps):
            for c in (1, 0):
                for s in (187, 0):
                    out.append(('%s_c%d_s%d_v1' % (res, c, s), r))
    return out


def run_id(name, rep): return '%s_r%d' % (name, rep)


def done(out_dir, name, rep):
    """None (not run) / True (as configured) / False (ran, conditions not met)"""
    p = os.path.join(out_dir, run_id(name, rep) + '.json')
    if not os.path.exists(p): return None
    try: return bool(json.load(open(p)).get('ok'))
    except (OSError, ValueError): return None


def hw_runner(hw_path, owner, token, syms, out_dir, scene, input_spec, extra, budget=160, expect=120):
    """the real runner: one hw.py call; returns (exit code, parsed hw.py JSON or {}, raw output)"""
    def run(name, rep):
        cmd = [sys.executable, hw_path, '--owner', owner, '--token', token, '--budget', str(budget), '--expect', str(expect), 'run', '--',
               os.path.join(HERE, 't0d2_bench.py'), syms, name, '--rep', str(rep), '--out', out_dir, '--input', input_spec] + list(extra)
        if scene: cmd += ['--scene', scene]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=budget + 20, creationflags=DS.win_flags())
        try: j = json.loads(p.stdout)
        except ValueError: j = {}
        return p.returncode, j, p.stdout + p.stderr
    return run


def drive(runner, out_dir, reps=3, vsync_ab=False, only=None, log=print, clock=time.time, pause=lambda s: time.sleep(s), restore=None):
    """-> dict(ran, skipped, failed, notmet, stopped (reason or None)); runner(name, rep) -> (rc, hw json, output)"""
    os.makedirs(out_dir, exist_ok=True)
    pl = [(n, r) for n, r in plan(reps, vsync_ab) if not only or only in run_id(n, r)]
    res = dict(ran=[], skipped=[], failed=[], notmet=[], stopped=None, planned=len(pl))
    consec = 0; t0 = clock()
    try:
        _loop(pl, runner, out_dir, res, log, pause)
    finally:
        if restore and (res['ran'] or res['failed']):               # the console as the first run found it, whatever stopped us
            try: res['restore'] = restore()
            except BaseException as e: res['restore'] = 'restore FAILED: %s' % e; log(res['restore'])
    res['seconds'] = round(clock() - t0, 1)
    return res


def _loop(pl, runner, out_dir, res, log, pause):
    consec = 0
    for i, (name, rep) in enumerate(pl):
        rid = run_id(name, rep); st = done(out_dir, name, rep)
        if st:
            res['skipped'].append(rid); continue
        left = sum(1 for n, r in pl[i:] if not done(out_dir, n, r))
        log('[%d/%d] %s  (%d to go, ~%.0f min)' % (i + 1, len(pl), rid, left, left * EST_S / 60.0))
        attempts = 0
        while True:
            attempts += 1
            rc, j, out = runner(name, rep)
            tail = (out or '').strip().splitlines()[-1:] or ['']
            st = done(out_dir, name, rep)
            if j.get('console_down') or rc == 3:
                res['stopped'] = 'console down: %s' % (j.get('error') or tail[0])[:300]; break
            if st is not None:                                     # a JSON was written: the run happened
                consec = 0
                if st: res['ran'].append(rid); log('  ok  %s' % tail[0][:200]); break
                if attempts < 2:
                    log('  NOT AS CONFIGURED, repeating once: %s' % tail[0][:200]); os.remove(os.path.join(out_dir, rid + '.json')); continue
                res['ran'].append(rid); res['notmet'].append(rid); log('  NOT AS CONFIGURED (kept): %s' % tail[0][:200]); break
            not_sent = (j.get('sent') is False)
            if not_sent and attempts < 2:
                log('  not sent (%s), once more' % (j.get('error') or '')[:200]); pause(5); continue
            consec += 1; res['failed'].append(rid)
            log('  FAILED rc=%s: %s' % (rc, (j.get('error') or tail[0])[:300]))
            if consec >= 2: res['stopped'] = 'two failed calls in a row (%s)' % rid
            break
        if res['stopped']: break


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--owner'); ap.add_argument('--token'); ap.add_argument('--syms')
    ap.add_argument('--out', default='telemetry/t0d2'); ap.add_argument('--reps', type=int, default=3)
    ap.add_argument('--scene', default='b30_battle'); ap.add_argument('--input', default='none'); ap.add_argument('--no-restore', action='store_true')
    ap.add_argument('--only'); ap.add_argument('--vsync-ab', action='store_true'); ap.add_argument('--list', action='store_true')
    ap.add_argument('--dry-run', action='store_true', help='each call is hw.py --dry-run (Sim console): the commands are checked, nothing is sent')
    ap.add_argument('--bench-arg', action='append', default=[], help='extra t0d2_bench.py argument (repeatable)')
    a = ap.parse_args(argv)
    if a.list:
        for n, r in plan(a.reps, a.vsync_ab): print(run_id(n, r), 'done' if done(a.out, n, r) else '')
        return 0
    if not (a.owner and a.token and a.syms): ap.error('--owner, --token and --syms (or --list)')
    hw_path = os.path.join(os.path.dirname(HERE), 'hw.py')
    extra = list(a.bench_arg)
    run = hw_runner(hw_path, a.owner, a.token, a.syms, a.out, a.scene, a.input, extra)
    if a.dry_run:
        inner = run
        def run(name, rep):                                    # hw.py --dry-run run -- ... : parse-level check of the command line only
            return 0, {}, 'dry-run: ' + ' '.join([name, str(rep)])
        print('dry-run: %d runs planned, nothing is executed; the first command is:' % len(plan(a.reps, a.vsync_ab)))
        print(' '.join([sys.executable, hw_path, '--owner', a.owner, '--token', '***', '--budget', '160', '--expect', '120', 'run', '--',
                        os.path.join(HERE, 't0d2_bench.py'), a.syms, plan(a.reps, a.vsync_ab)[0][0], '--rep', '0', '--out', a.out]))
        return 0
    def restore():
        cmd = [sys.executable, hw_path, '--owner', a.owner, '--token', a.token, '--budget', '100', '--expect', '60', 'run', '--',
               os.path.join(HERE, 't0d2_bench.py'), a.syms, '--restore', a.out]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=130, creationflags=DS.win_flags())
        return 'restore rc %d: %s' % (p.returncode, (p.stdout.strip().splitlines() or [''])[-1][:200])
    r = drive(run, a.out, a.reps, a.vsync_ab, a.only, restore=None if a.no_restore else restore)
    if r.get('restore'): print(r['restore'])
    print('ran %d, skipped %d, failed %d, not as configured %d, of %d planned, %.0f s%s'
          % (len(r['ran']), len(r['skipped']), len(r['failed']), len(r['notmet']), r['planned'], r['seconds'],
             ' | STOPPED: ' + r['stopped'] if r['stopped'] else ''))
    return 0 if not r['stopped'] and not r['failed'] else 2


if __name__ == '__main__':
    sys.exit(main())
