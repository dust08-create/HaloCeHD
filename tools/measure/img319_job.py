#!/usr/bin/env python3
"""img319_job.py TAG [TAG...] [--relaunches N] [--no-restore] - #319: does the image END or the HL code boot-loop on a cold relaunch?

Per TAG (in the given order): deploy it with the image-range proof (images past the hardware-checked end), wait for two advancing pongs,
check the dev-cave PTEs (pte_job's decode), then N cold relaunches of dev.xbe (hw.relaunch = the release's own kexec path); after each one
the build must stay alive for HOLD_S seconds with advancing presents (the 315-a loop came up on the menu and died 6 - 14 s later). The first
failure STOPS the job (no further deploy, no restore: the console is looping) and the output says OWNER POWER CYCLE NEEDED. Clean: the default
build is put back (set_good t291cpta, ensure_build t261mrpta retry), then the lease release (itself a cold relaunch).
Outcome lines (grep OUTCOME): `OUTCOME <tag> CLEAN n/n`, `... LOOP ... OWNER POWER CYCLE NEEDED` (only when no pong / no advancing presents), `... TAG MISMATCH` (alive, other build tag: the TAG must equal the file name and the sidecar tag; an -Os build is tagged <tag>-os by the builder unless the tag already ends so). Exit 0 = all clean."""
import argparse
import os
import sys
import time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HOLD_S = 20                      # alive this long after the menu is first seen (loops died after 6 - 14 s)
SOFT_S = 780                     # no new image is started past this many seconds (console <= 15 min)
RESTORE_GOOD, RESTORE_BUILD = 't291cpta', 't261mrpta'


def outcome(tag, relaunches, done, why=None, kind='loop'):
    """the one OUTCOME line of an image: CLEAN when all relaunches held; TAG MISMATCH when the console answers and presents but reports another
    build tag (no power cycle: it is alive); else LOOP (no pong / no advancing presents) with the power-cycle warning"""
    if why is None:
        return 'OUTCOME %s CLEAN %d/%d cold relaunches' % (tag, done, relaunches)
    if kind == 'pte':
        return 'OUTCOME %s STOPPED (PTE check / promote): %s  (console alive: NO power cycle needed)' % (tag, why)
    if kind == 'mismatch':
        return 'OUTCOME %s TAG MISMATCH at relaunch %d of %d: %s  (console alive and presenting: NO power cycle needed)' % (tag, done + 1, relaunches, why)
    return 'OUTCOME %s LOOP at relaunch %d of %d: %s  ** OWNER POWER CYCLE NEEDED (the boot guard strikes out to good.xbe only after a power cycle, 315-a) **' % (tag, done + 1, relaunches, why)


def probe(hw, tag, timeout):
    """('ok' | 'mismatch' | 'silent', last pong): two pongs with advancing presents. ok = on `tag`; mismatch = alive and presenting but another build tag
    (the -Os tag suffix, 319-a); silent = no pong / presents that do not advance (the only evidence of a loop)"""
    deadline = time.monotonic() + timeout
    prev = last = None
    while True:
        h = hw.health(); p = h.get('pong') or {}
        if h.get('health') == 'alive' and p:
            last = p
            if prev and hw._pongs_advance(prev, p): return ('ok' if p.get('build') == tag else 'mismatch'), p
            prev = p
        else: prev = None
        if time.monotonic() >= deadline: return 'silent', last
        time.sleep(2)


def deploy_promoted(hw, tag):
    """#319 (319-b): ALWAYS deploy `tag` (deploy_net, which also promotes it to dev.xbe on D:) and confirm that dev.xbe is now `tag`
    (hw.reset_build = deployed.txt). pte_job's deploy is skipped when the console already RUNS the tag (a RAM test.xbe left by an earlier job), and then a
    relaunch boots whatever dev.xbe is (319-b: t261mrpta). Returns the agent result; HwError when the promote is not confirmed."""
    bad = hw.known_bad_refusal(tag)
    if bad: raise hw.HwError('NOT PROMOTED: %s' % bad)                        # (stops before the upload: nothing sent, console alive)
    try: r = hw.agent('deploy_net', hw.DEPLOY_WAIT, resumable=True, xbe='mod/builds/%s.xbe' % tag)
    finally: del hw._VPAD[:]                                                   # the reboot clears vpad (as ensure_build)
    if hw.reset_build() != tag: raise hw.HwError('NOT PROMOTED: after the deploy of %s dev.xbe on D: is %r (deployed.txt): a relaunch would not boot it' % (tag, hw.reset_build()))
    return r


def one_image(hw, PTE, tag, relaunches, say):
    """deploy + PTE + N held relaunches of one tag. (done, why, kind): why None = clean; kind 'loop' | 'mismatch' | 'pte'"""
    try:
        builds = os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'builds')
        import json
        with open(os.path.join(builds, tag + '.json')) as f: meta = json.load(f)
        if meta.get('tag') != tag: return 0, 'sidecar tag %r is not %r: the image will report that tag (rebuild with --tag = the file name)' % (meta.get('tag'), tag), 'mismatch'
        end = PTE.image_end(meta)
        say('deploy %s' % str(deploy_promoted(hw, tag))[:300])
        if PTE.run(hw, tag, end): return 0, 'PTE check failed (forbidden frame)', 'pte'
    except (hw.HwError, OSError, ValueError, KeyError) as e:
        if 'NOT PROMOTED' in str(e): return 0, str(e)[:240], 'pte'     # alive, nothing looping: no power cycle
        st, p = probe(hw, tag, 10)                                    # PTE.run's wait only says "no healthy advancing pong": tell a tag mismatch from silence
        if st == 'mismatch': return 0, 'deploy: console alive, reports build %r (wanted %r): %s' % (p.get('build'), tag, str(e)[:100]), 'mismatch'
        return 0, 'deploy / PTE: %s' % str(e)[:200], 'loop'
    for i in range(relaunches):
        try:
            say('relaunch %d/%d %s' % (i + 1, relaunches, hw.relaunch()))
            st, p = probe(hw, tag, HOLD_S + 20)
            if st == 'ok': time.sleep(HOLD_S); st, p = probe(hw, tag, 20)       # alive HOLD_S later too (the 315-a loop died 6 - 14 s after the menu)
            if st == 'mismatch': return i, 'console alive and presenting (presents %s) but reports build %r, wanted %r' % (p.get('presents'), p.get('build'), tag), 'mismatch'
            if st != 'ok': return i, 'no pong with advancing presents (last pong %s)' % (p,), 'loop'
            say('held %d s: presents %s' % (HOLD_S, p.get('presents')))
        except hw.HwError as e:
            return i, str(e)[:200], 'loop'
    return relaunches, None, None


LOADER_CMDS = ('to_game', 'scene-load', 'scene-prepare')


# #422: estimated s per plain command, from the p95 of the console log gaps (agent/hw_log.jsonl, 12-05..06); the one table the fit check uses. ensure_build / set_good / loaders keep their step deadlines.
PLAIN_S = {'press': 5.0, 'buttons': 5.0, 'peek': 13.0, 'poke': 8.0, 'screenshot': 8.0, 'health': 30.0, 'pads': 30.0, 'settle': 30.0, 'get': 30.0, 'put': 30.0}
LINK_CMDS = ('screenshot', 'health', 'state', 'menu_ready', 'menu_path')                                  # #439: hw_cmds_job commands made of idempotent reads (health pings, state peeks, a screenshot's get): resent after a link drop
PLAIN_DEFAULT_S = 15.0                                                        # a command not in the table: the old flat worst case
RESTORE_MAX_S = (62.0, 392.0, 155.0)                                          # #422: measured max of set_good, ensure_build, health
RESTORE_SLACK_S = 11.0                                                        # (sum 609 + 11 = 620 s)


def restore_s(hw):
    """#417/#422: s the restore (set_good + a deploy wait + health) reserves before the commands run: the measured maxima, ~620 s (was 600 from the step deadlines)"""
    return sum(RESTORE_MAX_S) + RESTORE_SLACK_S


def command_s(hw, c, k=0):
    """#417/#422: s one hw_cmds_job command is expected to need (its own job-mode step deadline for deploys and loaders, PLAIN_S for the rest); k = index of the command name in `c`"""
    n = c[k]
    if n == 'sleep': return float(c[k + 1]) if len(c) > k + 1 else 0.0
    if n in ('keep', 'release'): return 0.0
    if n == 'ensure_build': return hw.DEPLOY_WAIT * hw.TS + 2 * hw.MAILBOX_S + hw.MARGIN
    if n == 'set_good': return hw.cmd_s(150) + 10
    if n == 'to_game': return hw.to_game_step_s(100, 'menu')
    if n in ('scene-load', 'scene-prepare'): return hw.to_game_step_s(100, 'menu') + 3 * hw.cmd_s(10)
    if n == 'wait-map': return float(c[k + 1]) * hw.TS + hw.cmd_s(10) if len(c) > k + 1 and c[k + 1].replace('.', '', 1).isdigit() else 60 * hw.TS + hw.cmd_s(10)
    if n == 'menu_path': return hw.menu_path_s(c[k + 1].split('=', 1)[-1]) if len(c) > k + 1 else hw.MENU_READY_S
    if n == 'menu_ready': return hw.MENU_READY_S                              # (derived, not a second number)
    return PLAIN_S.get(n, PLAIN_DEFAULT_S)


def link_allowance(hw, cmds, cmd_at=lambda c: 0):
    """#439: s the plan may lose to console link drops: each idempotent read (LINK_SAFE, or a command made of them: LINK_CMDS) can be sent again after a drop
    (wait for the link + the read again, hw.LINK_RETRY_S); at most hw.LINK_PLAN_DROPS drops are allowed for per job"""
    k = sum(1 for c in cmds if c[cmd_at(c)] in hw.LINK_SAFE or c[cmd_at(c)] in LINK_CMDS)
    return hw.LINK_RETRY_S * min(k, hw.LINK_PLAN_DROPS)


def fit_problem(hw, cmds, restore_tag, soft, now=None, cmd_at=lambda c: 0):
    """#417 (items 3 and 5): None when the job's commands (worst case) plus its restore fit in the time left to `soft` (the job's soft end, HW_JOB_SOFT; None = no
    bridge job: no check); else the refusal text. A job that cannot fit used to be refused by the loader step only after the lease was taken and a deploy had run,
    or its restore was refused for lack of ticket time and left the console on the test build."""
    if soft is None: return None
    left = soft - (now if now is not None else time.time())
    run = sum(command_s(hw, c, cmd_at(c)) for c in cmds); run += link_allowance(hw, cmds, cmd_at); rest = restore_s(hw) if restore_tag else 0.0
    if run + rest <= left: return None
    return ('the job may need %.0f s (commands %.0f s%s) but has %.0f s of its ticket budget left (D-proc-88); nothing sent. Shorten it%s, or run the restore as an hk- job'
            % (run + rest, run, ' + restore %.0f s reserved up front' % rest if rest else '', max(0.0, left), ' (drop --restore)' if rest else ''))


def restore(hw, say, build=RESTORE_BUILD, good=RESTORE_GOOD):
    """#328: put the default build back (`build`, default t261mrpta; hw_cmds_job --restore TAG): set_good, ensure_build (retry, require_deployed: dev.xbe on D: must be the default too, not only the running image),
    health. Returns 0 when all held, else 3 at the first failure (the later steps are skipped: the console state is then unknown)."""
    for step, fn in (('set_good', lambda: hw.set_good(good)), ('ensure_build', lambda: hw.ensure_build(build, retry=True, require_deployed=True)), ('health', hw.health)):
        try:
            r = fn()
            if step == 'ensure_build' and hw.reset_build() != build: raise hw.HwError('dev.xbe on D: is %r, not %s (deployed.txt)' % (hw.reset_build(), build))
            say('restore %s %s' % (step, r))
        except hw.HwError as e: say('restore %s FAILED: %s' % (step, str(e)[:200])); return 3
    return 0


def main(argv=None):
    global HOLD_S
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('tags', nargs='+')
    ap.add_argument('--relaunches', type=int, default=3)
    ap.add_argument('--no-restore', action='store_true')
    ap.add_argument('--hold', type=int, default=HOLD_S, help='seconds alive after the menu is seen, per relaunch (the 315-a loops died 6 - 14 s after it)')
    a = ap.parse_args(argv)
    HOLD_S = a.hold
    import hw
    import pte_job as PTE
    builds = os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'builds')
    for t in a.tags:                                                  # static, before any lease: a missing / unsafe build stops here
        if not os.path.exists(os.path.join(builds, t + '.xbe')): print('no build %s in %s' % (t, builds), flush=True); return 2
    say = lambda m: print(m, flush=True)
    token = hw.acquire('pm', task='319 image end', ttl=1800)['token']
    hw.OWNER, hw.TOKEN = 'pm', token
    t0, rc, looped, restore_failed = time.monotonic(), 0, False, False
    try:
        for tag in a.tags:
            if time.monotonic() - t0 > SOFT_S: say('OUTCOME %s NOT RUN (%d s used)' % (tag, time.monotonic() - t0)); rc = rc or 4; continue
            if tag != a.tags[0]:                                       # a deploy keeps the old dev.xbe as good.xbe: after the first test image that would be a test image
                try: say('set_good %s' % hw.set_good(RESTORE_GOOD))
                except hw.HwError as e: say('OUTCOME %s NOT RUN: set_good %s failed: %s' % (tag, RESTORE_GOOD, str(e)[:160])); rc = rc or 3; break
            done, why, kind = one_image(hw, PTE, tag, a.relaunches, say)
            say(outcome(tag, a.relaunches, done, why, kind))
            if why: rc, looped = 1, kind == 'loop'; break
        if not looped and not a.no_restore:      # (a tag mismatch: the console is alive, restore and release as usual)
            r = restore(hw, say); restore_failed = bool(r); rc = r or rc
    finally:
        if restore_failed: say('RESTORE FAILED: the console may not run %s / dev.xbe may not be %s (see the restore lines above); the lease release below still runs' % (RESTORE_BUILD, RESTORE_BUILD))
        if looped: say('NOT releasing: the console is looping; the PM / owner recovers it (power cycle, then console-up)')
        else:
            try: say('release %s' % hw.release('pm', token))
            except hw.HwError as e: say('release failed: %s' % e)
    return rc


if __name__ == '__main__':
    sys.exit(main())
