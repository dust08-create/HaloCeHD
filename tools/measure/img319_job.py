#!/usr/bin/env python3
"""img319_job.py TAG [TAG...] [--relaunches N] [--no-restore] - #319: does the image END or the HL code boot-loop on a cold relaunch?

Per TAG (in the given order): deploy it with the image-range proof (images past the hardware-checked end), wait for two advancing pongs,
check the dev-cave PTEs (pte_job's decode), then N cold relaunches of dev.xbe (hw.relaunch = the release's own kexec path); after each one
the build must stay alive for HOLD_S seconds with advancing presents (the 315-a loop came up on the menu and died 6 - 14 s later). The first
failure STOPS the job (no further deploy, no restore: the console is looping) and the output says OWNER POWER CYCLE NEEDED. Clean: the default
build is put back (set_good t291cpta, ensure_build t261mrpta retry), then the lease release (itself a cold relaunch).
Outcome lines (grep OUTCOME): `OUTCOME <tag> CLEAN n/n` or `OUTCOME <tag> LOOP at relaunch i: ...  OWNER POWER CYCLE NEEDED`. Exit 0 = all clean."""
import argparse
import os
import sys
import time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HOLD_S = 30                      # alive this long after the menu is first seen (loops died after 6 - 14 s)
SOFT_S = 780                     # no new image is started past this many seconds (console <= 15 min)
RESTORE_GOOD, RESTORE_BUILD = 't291cpta', 't261mrpta'


def outcome(tag, relaunches, done, why=None):
    """the one OUTCOME line of an image: CLEAN when all relaunches held, else the loop / stop with the power-cycle warning"""
    if why is None:
        return 'OUTCOME %s CLEAN %d/%d cold relaunches' % (tag, done, relaunches)
    return 'OUTCOME %s LOOP at relaunch %d of %d: %s  ** OWNER POWER CYCLE NEEDED (the boot guard strikes out to good.xbe only after a power cycle, 315-a) **' % (tag, done + 1, relaunches, why)


def one_image(hw, PTE, tag, relaunches, say):
    """deploy + PTE + N held relaunches of one tag. (done, why): why None = clean"""
    try:
        builds = os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'builds')
        import json
        with open(os.path.join(builds, tag + '.json')) as f: end = PTE.image_end(json.load(f))
        if PTE.run(hw, tag, end, proof=True): return 0, 'PTE check failed (forbidden frame)'
    except (hw.HwError, OSError, ValueError, KeyError) as e:
        return 0, 'deploy / PTE: %s' % str(e)[:200]
    for i in range(relaunches):
        try:
            say('relaunch %d/%d %s' % (i + 1, relaunches, hw.relaunch()))
            PTE.wait_healthy(hw, tag, timeout=HOLD_S + 20)
            time.sleep(HOLD_S)
            h = hw.health(); p = h.get('pong') or {}
            if h.get('health') != 'alive' or p.get('build') != tag: return i, 'not alive %d s after the menu: %s' % (HOLD_S, str(h)[:160])
            say('held %d s: presents %s' % (HOLD_S, p.get('presents')))
        except hw.HwError as e:
            return i, str(e)[:200]
    return relaunches, None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('tags', nargs='+')
    ap.add_argument('--relaunches', type=int, default=3)
    ap.add_argument('--no-restore', action='store_true')
    a = ap.parse_args(argv)
    import hw
    import pte_job as PTE
    builds = os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'builds')
    for t in a.tags:                                                  # static, before any lease: a missing / unsafe build stops here
        if not os.path.exists(os.path.join(builds, t + '.xbe')): print('no build %s in %s' % (t, builds), flush=True); return 2
        refusal, _ = PTE.range_refusal(builds, t, True)
        if refusal: print(refusal, flush=True); return 2
    say = lambda m: print(m, flush=True)
    token = hw.acquire('pm', task='319 image end', ttl=1800)['token']
    hw.OWNER, hw.TOKEN = 'pm', token
    t0, rc, looped = time.monotonic(), 0, False
    try:
        for tag in a.tags:
            if time.monotonic() - t0 > SOFT_S: say('OUTCOME %s NOT RUN (%d s used)' % (tag, time.monotonic() - t0)); rc = rc or 4; continue
            done, why = one_image(hw, PTE, tag, a.relaunches, say)
            say(outcome(tag, a.relaunches, done, why))
            if why: rc, looped = 1, True; break
        if not looped and not a.no_restore:
            for step, fn in (('set_good', lambda: hw.set_good(RESTORE_GOOD)), ('ensure_build', lambda: hw.ensure_build(RESTORE_BUILD, retry=True)), ('health', hw.health)):
                try: say('restore %s %s' % (step, fn()))
                except hw.HwError as e: say('restore %s FAILED: %s' % (step, str(e)[:200])); rc = rc or 3; break
    finally:
        if looped: say('NOT releasing: the console is looping; the PM / owner recovers it (power cycle, then console-up)')
        else:
            try: say('release %s' % hw.release('pm', token))
            except hw.HwError as e: say('release failed: %s' % e)
    return rc


if __name__ == '__main__':
    sys.exit(main())
