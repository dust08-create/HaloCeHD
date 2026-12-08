#!/usr/bin/env python3
"""img319_job.py TAG [TAG...] [--relaunches N] [--no-restore] - #319: does the image END or the HL code boot-loop on a cold relaunch?

Per TAG (in the given order): deploy it with the image-range proof (images past the hardware-checked end), wait for two advancing pongs,
check the dev-cave PTEs (pte_job's decode), then N cold relaunches of dev.xbe (hw.relaunch = the release's own kexec path); after each one
the build must stay alive for HOLD_S seconds with advancing presents (the 315-a loop came up on the menu and died 6 - 14 s later). The first
failure STOPS the job (no further deploy, no restore: the console is looping) and the output says OWNER POWER CYCLE NEEDED. Clean: the default
build is put back (set_good t291cpta, ensure_build t261mrpta retry), then the lease release (itself a cold relaunch).
Outcome lines (grep OUTCOME): `OUTCOME <tag> CLEAN n/n`, `... LOOP ... OWNER POWER CYCLE NEEDED` (only when no pong / no advancing presents), `... TAG MISMATCH` (alive, other build tag: the TAG must equal the file name and the sidecar tag; an -Os build is tagged <tag>-os by the builder unless the tag already ends so). Exit 0 = all clean."""
import argparse
import json
import math
import os
import re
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


# #446: the fit check's per-command estimates are REAL TYPICAL times x FIT_MARGIN, not worst cases (the old table was ~2x pessimistic: job 413-i was refused at 1044 s, the same
# plan trimmed ran in 390 s). Source: the per-command gaps of agent/hw_log.jsonl in the jobs 428-e, 413-k, 413-n (2026-12-07, a gap = log line to log line, a hw.py process start included);
# the job_s of agent/jobs/*.status.json (428-e 151 s, 413-k 390 s, 413-n 566 s) are the end-to-end checks (tests/host/test_fit_446.py). Medians of the clean runs:
# peek 0.3 - 1.3 s (median 1.2 with the process start), poke 0.4, buttons / press 1.1 - 2.3 (median 1.4; +1 s per 60 frames held), health 2.7 - 3.6, screenshot 3.5 - 6
# (the picture; fetch=true adds the get: 8.3 - 13, so ~14 s in all), menu_path page1 96 s and 106 s (the worst-case model hw.menu_path_s says 322 s: ratio 0.31).
# Link drops are NOT in a median: one run had two (75 s and 94 s); they are the link allowance (once per job). A plan is never costed below its typical time x FIT_MARGIN.
# Thin data keeps the old worst case: ensure_build / set_good / to_game / scene-load / wait-map (their own step deadlines), and the PLAIN_S commands below (get, put, pads, settle).
FIT_MARGIN = 1.3                                                                # a stated margin over the typical (median) time of a command; sleep is exact, the worst cases carry theirs already
TYPICAL_S = {'press': 1.4, 'buttons': 1.4, 'peek': 1.2, 'menu_value': 1.2, 'poke': 0.5, 'health': 3.2, 'screenshot': 4.0}   # s, medians (comment above); screenshot fetch=true: SCREENSHOT_FETCH_S
SCREENSHOT_FETCH_S = 14.0                                                       # screenshot + the get of the picture (median of 8 fetched shots: 13.0 / 9.1 + 3.9 ...)
MENU_TYPICAL = 0.31                                                             # typical / worst case of menu_ready and menu_path page1 (MEASURED: page1 ~100 s real of 322 s modelled; menu_ready 25 - 44 s of 186 s)
MENU_PATH_UNMEASURED = 0.5                                                      # the other paths (profile, mod_options, page2..page4): NOT measured yet, a more cautious ratio until a run gives their time (page1 / resolution only have data)
MENU_PATH_MEASURED = ('page1', 'resolution')
LINK_ALLOWANCE_S = 100.0                                                        # #446 review: once per job; covers the worst link drop seen (94 s, 413-n, 12-07); the 60 s soft margin of the bridge is kept
PLAIN_S = {'pads': 30.0, 'settle': 30.0, 'get': 30.0, 'put': 30.0}             # #422 p95 worst cases kept (no per-command data for them: the release's own pads / settle are in the job's 60 s margin)
LINK_CMDS = ('screenshot', 'health', 'state', 'menu_ready', 'menu_path')                                  # #439: hw_cmds_job commands made of idempotent reads (health pings, state peeks, a screenshot's get): resent after a link drop
PLAIN_DEFAULT_S = 15.0                                                        # a command not in a table: the old flat worst case
RESTORE_MAX_S = (62.0, 392.0, 155.0)                                          # #422: measured max of set_good, ensure_build, health
RESTORE_SLACK_S = 11.0                                                        # (sum 609 + 11 = 620 s)
RELEASE_S = 80.0                                                              # #446: the job's own lease release (pads, cold relaunch, settle): 42 s (428-e) - 79 s (413-k); inside the bridge's 60 s soft margin plus the cap, not added to the fit


DEPLOY_FLOOR_S = 150.0                                                          # #468: a deploy is never priced below this (the measured median is ~100 s, p90 ~133 s)
DEPLOY_LAST_N, DEPLOY_MIN_N, DEPLOY_PCT = 30, 5, 0.9                            # the last 30 finished deploys, at least 5 of them, the nearest-rank 90th percentile
DEPLOY_SIZE_BAND = 0.2                                                          # only deploys of an image within +-20 % of the build's size (upload time scales with it)


def deploy_worst_s(hw):
    """the old price of ensure_build, and the fallback without data: the step deadline (DEPLOY_WAIT + two mailbox trips + the lease margin) = 420 s"""
    return hw.DEPLOY_WAIT * hw.TS + 2 * hw.MAILBOX_S + hw.MARGIN + hw.deploy_ready_s()          # #531: + the readiness wait after the deploy (hw._wait_deploy_ready)


def deploy_wall_s(hw, tag=None):
    """#468: (s, why) the fit check prices one ensure_build at: the p90 of the last DEPLOY_LAST_N deploys (agent/deploy_wall.tsv, written by hw.ensure_build: iso, tag, bytes, wall s from the first send, outcome ok | pending, cid; a deploy cut at the soft end enters as a pending lower bound;
    of an image within DEPLOY_SIZE_BAND of build `tag`'s size when that file is found), floored at DEPLOY_FLOOR_S and never above the worst case; fewer than DEPLOY_MIN_N samples (or no file):
    the worst case. A slower deploy is still stopped by the job's soft end (hw._step_deadline: min(own deadline, HW_JOB_SOFT); the wait ends as Pending, the job fails and releases), never by the estimate"""
    worst = deploy_worst_s(hw); d = ledger_dir(hw); rows = []
    try:
        with open(os.path.join(d, 'deploy_wall.tsv')) as f:
            for ln in f:
                p = ln.rstrip('\n').split('\t')
                if len(p) >= 4:
                    try: rows.append((int(p[2]), float(p[3]), p[4] if len(p) > 4 else 'ok', p[5] if len(p) > 5 else ''))
                    except ValueError: pass
    except (OSError, TypeError): pass
    done = {r[3] for r in rows if r[2] == 'ok' and r[3]}                           # a pending line is a lower bound: dropped once the same deploy (cid) finished and logged its own wall
    rows = [(r[0], r[1]) for r in rows if not (r[2] == 'pending' and r[3] in done)]
    rows = rows[-DEPLOY_LAST_N:]
    try: size = os.path.getsize(os.path.join(hw.data_dir(), 'builds', tag + '.xbe')) if tag else 0
    except OSError: size = 0
    if size: rows = [r for r in rows if abs(r[0] - size) <= DEPLOY_SIZE_BAND * size]
    if len(rows) < DEPLOY_MIN_N: return worst, 'worst case %.0f s (%d deploys on record, %d needed)' % (worst, len(rows), DEPLOY_MIN_N)
    w = sorted(r[1] for r in rows); p = w[min(len(w) - 1, int(math.ceil(DEPLOY_PCT * len(w))) - 1)]
    s = min(worst, max(DEPLOY_FLOOR_S, p) + hw.deploy_ready_s())                       # #531: the measured wall ends at the deploy; the readiness wait follows it
    return s,'p90 %.0f s of the last %d deploys (median %.0f s, max %.0f s), floor %.0f s, worst case %.0f s' % (p, len(w), w[len(w) // 2], w[-1], DEPLOY_FLOOR_S, worst)


LOAD_LAST_N, LOAD_MIN_N, LOAD_PCT, LOAD_FLOOR_S = 30, 3, 0.9, 60.0              # #480: the last 30 finished loads of the map (via the menus), at least 3, nearest-rank p90, never priced below 60 s


def load_wall_s(hw, kind, m, worst):
    """#480: (s, why) the fit check prices one `to_game` / `scene` (scene-load = scene-prepare) of map `m` at: the p90 of the last LOAD_LAST_N finished loads via the menus (via `menu` or, #579, `highlight`) of that map
    (agent/load_wall.tsv in hw.AG, written by hw.to_game / hw.scene_prepare: iso, kind, map, via, wall s; unreadable bytes replaced, nan / inf / non-positive rows skipped), floored at LOAD_FLOOR_S and never above `worst` (the step deadline); fewer than LOAD_MIN_N samples,
    no map or no file: `worst`. The step deadline stays the run-time cap (hw._step_deadline), so a slower load is stopped by it, never by the estimate"""
    rows = []
    try:
        with open(os.path.join(hw.AG, 'load_wall.tsv'), errors='replace') as f:           # (the writer's own path: hw._load_wall_note)
            for ln in f:
                p = ln.rstrip('\n').split('\t')
                if len(p) >= 5 and p[1] == kind and p[2] == m and p[3] in ('menu', 'highlight'):
                    try: v = float(p[4])
                    except ValueError: continue
                    if math.isfinite(v) and v > 0: rows.append(v)
    except (OSError, TypeError): pass
    rows = rows[-LOAD_LAST_N:]
    if not m or len(rows) < LOAD_MIN_N: return worst, 'worst case %.0f s (%d %s loads of %s on record, %d needed)' % (worst, len(rows), kind, m or '?', LOAD_MIN_N)
    w = sorted(rows); p = w[min(len(w) - 1, int(math.ceil(LOAD_PCT * len(w))) - 1)]
    return min(worst, max(LOAD_FLOOR_S, p)), 'p90 %.0f s of the last %d %s loads of %s (median %.0f s, max %.0f s), floor %.0f s, worst case %.0f s' % (p, len(w), kind, m, w[len(w) // 2], w[-1], LOAD_FLOOR_S, worst)


def scene_table(hw):
    """#480: {scene name: record} of agent/hw_scenes.json (the scene names are its keys, not map names), or None when no such file is found (hw's agent dir, else the ledger's)"""
    for d in (hw.AG, ledger_dir(hw)):
        if d and os.path.isfile(os.path.join(d, 'hw_scenes.json')):
            try:
                with open(os.path.join(d, 'hw_scenes.json')) as f: t = json.load(f)
                if isinstance(t, dict): return t
            except (OSError, ValueError): pass
    return None


def _first_arg(c, k, key):
    """the value of `key=V`, else the first bare (no `=`, no `--`) argument after the command name at k, else None"""
    v = _arg(c, k, key)
    if v: return v
    for x in c[k + 1:]:
        if '=' not in x and not x.startswith('--'): return x
    return None


def scene_names_problem(hw, names, what='scene-load'):
    """#480 review: None, or the refusal text when one of `names` is not a key of agent/hw_scenes.json (the shared check: hw_cmds_job and the jobs that load scenes through hw.scene_prepare / the Rig, which call it
    BEFORE hw.acquire). No scenes file found: None"""
    tab = scene_table(hw)
    if tab is None: return None
    for n in names:
        if n not in tab:
            return '%s: %r is not a scene (agent/hw_scenes.json): the scene names are %s; a map name such as c40 is not one (to_game takes a map)' % (what, n, ' '.join(sorted(tab)))
    return None


def require_scenes(hw, names, what='scene-load'):
    """#480 review: exit 2 (nothing sent, no lease) when scene_names_problem finds a name that is no scene; the jobs call it before taking the lease"""
    bad = scene_names_problem(hw, names, what)
    if bad: print('refused: ' + bad, file=sys.stderr); sys.exit(2)


def scene_problem(hw, cmds, cmd_at=lambda c: 0):
    """#480: None, or the refusal text of the first scene-load / scene-prepare naming a scene that is not a key of agent/hw_scenes.json (job 465-a: `scene-load b30`, a MAP, was accepted and failed on
    the console). Lists the valid names. No file found: None (nothing to judge by)"""
    tab = scene_table(hw)
    if tab is None: return None
    for c in cmds:
        k = cmd_at(c)
        if c[k] not in ('scene-load', 'scene-prepare'): continue
        bad = scene_names_problem(hw, [_first_arg(c, k, 'name')], '`%s`' % ' '.join(c))
        if bad: return bad
    return None


RESTORE_LAST_N, RESTORE_MIN_N, RESTORE_PCT, RESTORE_FLOOR_S = 20, 5, 0.9, 200.0   # #529: the last 20 clean restores, at least 5, nearest-rank p90, never priced below 200 s (12-07: hk- restores 166 - 207 s)
RESTORE_P90_MARGIN = 1.2                                                        # the restore price is 1.2 x p90, or the largest clean wall of the window when that is more (p90 of a short window is its second-largest value)
RESTORE_MAX_WORD ='restore'                                                    # the step word of an in-job restore row in step_wall.tsv (hw_cmds_job: SL.begin_extra(.., 'restore', ..))


def restore_walls(hw):
    """#529: [wall s] of the clean restores on record, oldest first: the `restore` rows (rc 0) of agent/step_wall.tsv (an in-job --restore, #526), else the rc 0 ends of the `hk-*restore*` jobs of
    agent/hw_log.jsonl (the PM's separate restore jobs; their wall also holds the job's cold release, ~40 s, so they over-price an in-job restore a little). Unreadable bytes replaced; nan / inf /
    non-positive walls skipped. [] when neither file is found"""
    d = ledger_dir(hw); rows = []
    for base in ((d,) if os.environ.get('HW_AGENT_DIR') else (hw.AG, d)):                                                      # (the ledger dir is the real agent dir when hw.AG names wt/agent in a worktree)
        try:
            with open(os.path.join(base, 'step_wall.tsv'), errors='replace') as f:
                for ln in f:
                    p = ln.rstrip(chr(10)).split(chr(9))
                    if len(p) >= 7 and p[3] == RESTORE_MAX_WORD and p[5] == '0':
                        try: v = float(p[6])
                        except ValueError: continue
                        if math.isfinite(v) and v > 0: rows.append(v)
        except (OSError, TypeError): pass
        if rows: return rows
    if d is None: return rows
    try:
        with open(os.path.join(d, 'hw_log.jsonl'), errors='replace') as f:
            for ln in f:
                if '"kind": "job"' not in ln or '"end"' not in ln or 'hk-' not in ln: continue    # (cheap filter: the ledger has over a million lines)
                try: e = json.loads(ln)
                except ValueError: continue
                job = str((e.get('args') or {}).get('job', ''))
                if e.get('cmd') != 'end' or not job.startswith('hk-') or 'restore' not in job or '"rc": 0' not in str(e.get('result')): continue
                v = e.get('seconds')
                if isinstance(v, (int, float)) and math.isfinite(v) and v > 0: rows.append(float(v))
    except (OSError, TypeError): pass
    return rows


def restore_wall_s(hw):
    """#529: (s, why) the fit check reserves for a --restore: the p90 of the last RESTORE_LAST_N clean restores (restore_walls), floored at RESTORE_FLOOR_S and never above the old worst case
    (the sum of the measured maxima, ~620 s); fewer than RESTORE_MIN_N restores on record: the old worst case. A slower restore is still stopped by the job's soft end, never by the estimate"""
    worst = sum(RESTORE_MAX_S) + RESTORE_SLACK_S; rows = restore_walls(hw)[-RESTORE_LAST_N:]
    if len(rows) < RESTORE_MIN_N: return worst, 'worst case %.0f s (%d clean restores on record, %d needed)' % (worst, len(rows), RESTORE_MIN_N)
    w = sorted(rows); p = w[min(len(w) - 1, int(math.ceil(RESTORE_PCT * len(w))) - 1)]
    s = min(worst, max(RESTORE_FLOOR_S, RESTORE_P90_MARGIN * p, w[-1]))             # (review MED-3: 1.2 x p90, or the slowest clean restore of the window when that is more)
    return s, 'max(%.1f x p90 %.0f s, largest clean wall %.0f s) of the last %d clean restores (median %.0f s), floor %.0f s, worst case %.0f s' % (RESTORE_P90_MARGIN, p, w[-1], len(w), w[len(w) // 2], RESTORE_FLOOR_S, worst)


def restore_s(hw):
    """#417/#422/#529: s the restore (set_good + a deploy wait + health) reserves before the commands run: the p90 of the measured restores (restore_wall_s), the old ~620 s worst case without data"""
    return restore_wall_s(hw)[0]


def _arg(c, k, key):
    """value of `key=V` among the args of command c (name at k), else None"""
    for x in c[k + 1:]:
        if x.startswith(key + '='): return x.split('=', 1)[1]
    return None


def _ensure_tag(c, k):
    """the build tag of an ensure_build command (tag=X, or the first bare argument that is not a --flag), else None"""
    t = _arg(c, k, 'tag')
    if t: return t
    for x in c[k + 1:]:
        if '=' not in x and not x.startswith('--'): return x
    return None


def deployed_state(hw):
    """#468 (friction 465): (build the console runs now, the HDD reset build) read from the agent's own files only, no console time: agent/status.json (rewritten every second by the agent:
    the last pong's build tag; refused when the file is older than 30 s, the console is not heard, the agent is busy or a deploy is queued) and agent/deployed.txt (hw.reset_build). None when
    unknown. It is the state hw.ensure_build itself reads first (a running build equal to the tag, and with require_deployed the reset build too, ends it without a deploy)"""
    try:
        if not os.path.isfile(hw.P('status.json')): return None                      # (hw.status() retries a missing file for 3 s)
        if hw._deploys(): return None
        s = hw.status(); pong = s.get('pong') or {}
        age = s.get('pong_age_s'); heard = bool(s.get('in_game')) and (age if age is not None else 99) < 6
        if time.time() - os.path.getmtime(hw.P('status.json')) > 30 or not heard or s.get('busy') or not pong.get('build'): return None
        return pong['build'], hw.reset_build()
    except (hw.HwError, OSError, ValueError, AttributeError, TypeError): return None


ALREADY_RUNS = 'the console already runs'                                       # the start of the ensure_prices reason of an ensure_build that deploys nothing
ATTACH_S = 20.0                                                                 # #567: an ESTIMATE, not measured (replace it with the measured start-up of hw.py once a real attach is on record): one re-attach of a Pending ensure_build in a job: the new hw.py process, its checks and the lease read (the deploy's own wait is already in the deploy price)


def attach_extra(hw, price):
    """#567: how many times a deploy priced at `price` s may be cut at the job's step cap (hw.DEPLOY_STEP_CAP_S) and re-attached by hw_cmds_job: ceil(price / cap) - 1, never below 0"""
    return max(0, int(math.ceil(price / hw.DEPLOY_STEP_CAP_S)) - 1)


def attach_allowance(hw, cmds, cmd_at=lambda c: 0, prices=None):
    """#567: s the plan may spend on re-attaches: ATTACH_S for each cut an ensure_build that really deploys (not one priced at the health cost) can take. `prices` = the ensure_prices snapshot
    of the caller, so the verdict and the printed total come from one read"""
    pr = ensure_prices(hw, cmds, cmd_at) if prices is None else prices
    return sum(ATTACH_S * attach_extra(hw, p[0]) for p in pr if p and not p[1].startswith(ALREADY_RUNS))


def run_attaching(hw, call, c, k, soft, later_s, say, now=None):
    """#567: run one job step `call()` -> (rc, output text); a Pending ensure_build (attach_again) is called again, each call waiting at most one step cap, until it ends or the job's time says stop. Returns the last rc"""
    attaches = 0
    while True:
        rc, text = call()
        again, why = attach_again(hw, c, k, rc, text, soft, later_s, attaches, now)
        if why: say(why)
        if not again: return rc
        attaches += 1


def run_step(hw, hwpy, c, env, out=None):
    """#567: one hw.py call of a step (`hwpy` = the interpreter and hw.py argv prefix) with its output echoed live to `out` (default sys.stdout) and kept: (rc, text)"""
    import subprocess
    out = out or sys.stdout
    p = subprocess.Popen(list(hwpy) + c, cwd=MOD, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', creationflags=hw.DS.win_flags())
    keep = []
    for ln in p.stdout: out.write(ln); out.flush(); keep.append(ln)
    return p.wait(), ''.join(keep)


def run_steps(hw, cmds, cmd_at, plan_rows, env, hwpy, say, begin, end, sleep=time.sleep, profile=None, crash_hunt=False):
    """#567: the step loop of hw_cmds_job (extracted so the host test runs the real one): returns the rc of the last step run (the first failing one stops the loop).
    begin(si, c) / end(rc) are the step log hooks, `profile(args)` runs a `profile` step, `plan_rows[si:]` are the later steps' fit prices (si counts from 1), the job's soft end is env['HW_JOB_SOFT'].
    An ensure_build goes through run_attaching; any other hw.py step is one call whose output goes straight through"""
    import subprocess
    rc = 0
    for si, c in enumerate(cmds, 1):
        say('>> ' + ' '.join(c))
        if c[0] == 'keep': continue
        begin(si, c)
        if c[0] == 'sleep': sleep(float(c[1])); end(0); continue
        if c[0] == 'profile':
            rc = profile(c[1:]); end(rc)
            if rc: break
            continue
        if crash_hunt and c[0] == 'ensure_build' and '--require-deployed' not in c: c = c + ['--require-deployed']
        k = cmd_at(c)
        if c[k] == 'scene-load': c = c[:k] + ['scene-prepare'] + c[k + 1:]
        if c[k] == 'ensure_build':                                                 # a Pending ensure_build attaches again while the job's soft end allows (each call waits at most one step cap)
            soft = float(env['HW_JOB_SOFT']) if env.get('HW_JOB_SOFT') else None
            rc = run_attaching(hw, lambda: run_step(hw, hwpy, c, env), c, k, soft, sum(s for _, s in plan_rows[si:]), say)
        else: rc = subprocess.call(list(hwpy) + c, cwd=MOD, env=env, stdout=sys.stdout, stderr=subprocess.STDOUT, creationflags=hw.DS.win_flags())
        end(rc)
        if rc: break
    return rc


ATTACH_MIN_S = 60.0                                                           # #567: no re-attach when less than this is left (after the later steps' own price) before the job's soft end
ATTACH_MAX = 3                                                                  # #567: re-attaches of one ensure_build when the job has no soft end (a hand run)


def attach_again(hw, c, k, rc, text, soft, later_s, attaches, now=None):
    """#567: (True, why) when a step that ended Pending should be run again (hw.ensure_build attaches to the deploy still in flight): an ensure_build, rc 1, `"pending": true` in its JSON,
    and the job's soft end `soft` (HW_JOB_SOFT as the step sees it, the restore reserve already out; None = no bridge job) leaves ATTACH_MIN_S after the later commands' price `later_s`;
    without a soft end at most ATTACH_MAX attaches. Else (False, why-not or '' when the step was no pending ensure_build)"""
    if c[k] != 'ensure_build' or rc != 1 or '"pending": true' not in (text or ''): return False, ''
    if soft is None:
        return (True, 'pending: attaching again (attach %d, no job deadline)' % (attaches + 1)) if attaches < ATTACH_MAX else (False, 'pending, no job deadline and %d attaches done: not attaching' % attaches)
    left = soft - (now if now is not None else time.time()) - later_s
    if left < ATTACH_MIN_S: return False, 'pending, and only %.0f s are left before the job\'s soft end after the %.0f s the later steps need (min %.0f s): not attaching' % (max(0.0, left), later_s, ATTACH_MIN_S)
    return True, 'pending at the %.0f s step cap: attaching again (attach %d, %.0f s left after the later steps)' % (hw.DEPLOY_STEP_CAP_S, attaches + 1, left)


def ensure_prices(hw, cmds, cmd_at=lambda c: 0, state=False):
    """#468: [(s, why) or None] per command: an ensure_build the console already runs (build tag = the tag or its sidecar tag, and with --require-deployed the reset build too) is priced at the health
    cost (what ensure_build spends then: the snapshot), else at deploy_wall_s; the state moves on through the plan (after a deploy the console runs that tag, a relaunch boots the reset build).
    `state` False: read it now (deployed_state); None = unknown (every ensure_build keeps its deploy price). The state is a read of the agent's files at fit time: a job queued before this one can
    change it, so a wrong 'already there' is a deploy the soft end then stops (Pending, safe: the release waits for it, hw.release) - the price only decides the refusal"""
    st = deployed_state(hw) if state is False else state; out = []
    for c in cmds:
        k = cmd_at(c); n = c[k]
        if n == 'relaunch': st = (st[1], st[1]) if st and st[1] else None
        if n != 'ensure_build': out.append(None); continue
        tag = _ensure_tag(c, k); req = any(x.lstrip('-').replace('_', '-') in ('require-deployed',) or x.startswith(('require_deployed=', '--require-deployed=')) for x in c[k + 1:])
        side = None
        try: side = hw._sidecar_tag(tag) if tag else None
        except (OSError, ValueError, AttributeError): pass
        if tag and st and st[0] in (tag, side) and (not req or st[1] == tag):
            out.append((TYPICAL_S['health'] * FIT_MARGIN, ALREADY_RUNS + ' %s (agent/status.json%s): health-check cost, no deploy' % (st[0], ', reset build ' + st[1] if req else '')))
        else:
            out.append(deploy_wall_s(hw, tag)); st = (tag, tag) if tag else None
    return out


def load_price(hw, c, k=0):
    """#480: (s, why) of a to_game / scene-load / scene-prepare command: the p90 of the measured walls of its map (load_wall_s), else the step deadline (the run-time cap, the old price)"""
    n = c[k]; worst = hw.to_game_step_s(100, 'menu') + (0 if n == 'to_game' else 3 * hw.cmd_s(10))
    if n == 'to_game':
        m = _first_arg(c, k, 'map'); return load_wall_s(hw, 'to_game', hw.short(m) if m else None, worst)
    tab = scene_table(hw) or {}; nm = _first_arg(c, k, 'name'); m = (tab.get(nm) or {}).get('map') if nm else None
    return load_wall_s(hw, 'scene', hw.short(m) if m else None, worst)


def command_s(hw, c, k=0):
    """#417/#422/#446: s one hw_cmds_job command is expected to need (its own job-mode step deadline for deploys and loaders; the typical time x FIT_MARGIN for peek / poke / buttons /
    screenshot / health / menu_ready / menu_path; PLAIN_S for the rest); k = index of the command name in `c`"""
    n = c[k]
    if n == 'sleep': return float(c[k + 1]) if len(c) > k + 1 else 0.0
    if n in ('keep', 'release'): return 0.0
    if n == 'ensure_build': return deploy_wall_s(hw, _ensure_tag(c, k))[0]               # (the deploy price; fit_plan prices one the console already runs at the health cost: ensure_prices)
    if n == 'set_good': return hw.cmd_s(150) + 10
    if n == 'rm': return hw.rm_job_s(len([x for x in (c[k + 1].split('=', 1)[-1].split(',') if len(c) > k + 1 else []) if x]))                                 # #517: the paged listing, per file the archive download + delete over the telemetry link, no reboot
    if n in ('to_game', 'scene-load', 'scene-prepare'): return load_price(hw, c, k)[0]
    if n == 'wait-map': return float(c[k + 1]) * hw.TS + hw.cmd_s(10) if len(c) > k + 1 and c[k + 1].replace('.', '', 1).isdigit() else 60 * hw.TS + hw.cmd_s(10)
    if n == 'menu_path':
        name = c[k + 1].split('=', 1)[-1] if len(c) > k + 1 else None
        return (hw.menu_path_s(name) if name else hw.MENU_READY_S) * (MENU_TYPICAL if name is None or name in MENU_PATH_MEASURED else MENU_PATH_UNMEASURED) * FIT_MARGIN
    if n == 'menu_ready': return hw.MENU_READY_S * MENU_TYPICAL * FIT_MARGIN  # (derived, not a second number)
    if n == 'screenshot': return (SCREENSHOT_FETCH_S if _arg(c, k, 'fetch') in ('true', '1', 'True') else TYPICAL_S[n]) * FIT_MARGIN
    if n in ('press', 'buttons'):
        fr = _arg(c, k, 'frames'); extra = max(0.0, float(fr) - 6) / 60.0 if fr and fr.replace('.', '', 1).isdigit() else 0.0
        return (TYPICAL_S[n] + extra) * FIT_MARGIN
    if n in TYPICAL_S: return TYPICAL_S[n] * FIT_MARGIN
    return PLAIN_S.get(n, PLAIN_DEFAULT_S)


BUDGET_FLAG_MAX_S = 900.0                                                       # hw.JOB_BUDGET_MAX: the largest --budget a job step may carry
BUDGET_EXEMPT = ('sleep', 'keep', 'release', 'profile')                         # run by hw_cmds_job itself, no hw.py call budget around them


def call_budget(hw, c, k):
    """#529: the per-call --budget (s) of command c (name at k): the value of a leading `--budget N`, else hw.BUDGET (150 s)"""
    for i in range(0, k, 1):
        if c[i] == '--budget' and i + 1 < len(c):
            try: return float(c[i + 1])
            except ValueError: pass
    return float(hw.BUDGET)


_OWN_DEADLINE = {}


def step_deadline_cmds(hw):
    """#529 review: the set of hw_cmds_job command words that move their own call deadline in job mode (hw._step_deadline: ensure_build, set_good, to_game, scene-load / scene-prepare, rm, deploy_fault),
    read from the `_step_deadline(..., 'word')` calls in hw.py itself, so a new one is exempt from the per-call check without a second list. They run under the default 150 s budget."""
    src = getattr(hw, '__file__', None)
    if src not in _OWN_DEADLINE:
        words = set()
        try:
            with open(src, encoding='utf-8', errors='replace') as f: text = f.read()
            for w in re.findall(r"_step_deadline\(.*?,\s*'([A-Za-z_-]+)[ ']", text):
                words.add(w)
                if w == 'scene-load': words.add('scene-prepare')                 # (hw_cmds_job runs scene-load as scene-prepare)
        except (OSError, TypeError): pass
        _OWN_DEADLINE[src] = frozenset(words)
    return _OWN_DEADLINE[src]


def budget_problems(hw, cmds, cmd_at=lambda c: 0, rows=None):
    """#529: [text] one line per command whose fit price is above its own per-call --budget (r5b / r5c: a ~650 s deploy step under the default 150 s budget was refused at run time, the fit said FITS). Each line names the flag to add.
    Commands that set their own deadline (step_deadline_cmds) are exempt. Every hw_cmds_job command is its own hw.py process with its own deadline (now + its --budget), so a long step does NOT shrink the budget of the commands after it:
    there is no cross-command remaining budget to compute, and each command is checked against its own flag only.
    `rows` = the [(text, s)] of one fit_plan (the same prices as the report's total); None: priced here"""
    out = []; rows = fit_plan(hw, cmds, None, cmd_at)[0] if rows is None else rows; own = step_deadline_cmds(hw)
    for i, c in enumerate(cmds):
        k = cmd_at(c); n = c[k]
        if n in BUDGET_EXEMPT or n in own: continue
        price = rows[i][1]; b = call_budget(hw, c, k)
        if price <= b: continue
        out.append('per-call budget: `%s` is priced at %.0f s but its call budget is %.0f s: add --budget %.0f before %s' % (' '.join(c)[:70], price, b, BUDGET_FLAG_MAX_S, n) if price <= BUDGET_FLAG_MAX_S else
                   'per-call budget: `%s` is priced at %.0f s, above the largest --budget (%.0f s): split it' % (' '.join(c)[:70], price, BUDGET_FLAG_MAX_S))
    return out


def link_allowance(hw, cmds, cmd_at=lambda c: 0):
    """#439 / #446: s the plan may lose to console link drops: each idempotent read (LINK_SAFE, or a command made of them: LINK_CMDS) can be sent again after a drop
    (LINK_ALLOWANCE_S: the worst drop seen, 94 s). Counted ONCE per job (#446: it was hw.LINK_PLAN_DROPS = 2 times hw.LINK_RETRY_S = 70 s)"""
    k = sum(1 for c in cmds if c[cmd_at(c)] in hw.LINK_SAFE or c[cmd_at(c)] in LINK_CMDS)
    return LINK_ALLOWANCE_S if k else 0.0


def fit_plan(hw, cmds, restore_tag, cmd_at=lambda c: 0, prices=None, restore=None):
    """#446: ([(command text, s)], commands s, link allowance s, restore s): the one estimate the bridge-side check (fit_problem) and `hw_cmds_job --fit` share.
    #529: `prices` = a list from ensure_prices taken once by the caller (fit_report), so one report never reads status.json twice"""
    pr = ensure_prices(hw, cmds, cmd_at) if prices is None else prices
    rows = [(' '.join(c), pr[i][0] if pr[i] else command_s(hw, c, cmd_at(c))) for i, c in enumerate(cmds)]
    return rows, sum(s for _, s in rows) + attach_allowance(hw, cmds, cmd_at, pr), link_allowance(hw, cmds, cmd_at), ((restore if restore is not None else restore_s(hw)) if restore_tag else 0.0)


def fit_problem(hw, cmds, restore_tag, soft, now=None, cmd_at=lambda c: 0):
    """#417 (items 3 and 5): None when the job's commands (typical x margin; worst case for deploys and loaders) plus its restore fit in the time left to `soft` (the job's soft end, HW_JOB_SOFT; None = no
    bridge job: no check); else the refusal text. A job that cannot fit used to be refused by the loader step only after the lease was taken and a deploy had run,
    or its restore was refused for lack of ticket time and left the console on the test build."""
    if soft is None: return None
    left = soft - (now if now is not None else time.time())
    _, run, link, rest = fit_plan(hw, cmds, restore_tag, cmd_at)
    return time_problem(run + link, rest, left)


def budget_refusal(hw, cmds, cmd_at=lambda c: 0, rows=None):
    """#529: None, or the refusal text when a command is priced above its own per-call --budget (each line names the flag to add): the job would be refused at run time after it had spent console time (r5b lost 806 s that way)"""
    bad = budget_problems(hw, cmds, cmd_at, rows)
    return ('per-call budget: %d command(s) cannot run inside their own --budget; nothing sent. ' % len(bad) + ' | '.join(b.replace('per-call budget: ', '', 1) for b in bad)) if bad else None


def time_problem(run, rest, left):
    """#529: None when `run` (commands + link allowance) + `rest` (restore) fit in `left` s, else the refusal text of fit_problem; one place, so a report's verdict is computed from its own printed numbers"""
    if run + rest <= left: return None
    return ('the job may need %.0f s (commands %.0f s%s) but has %.0f s of its ticket budget left (D-proc-88); nothing sent. Shorten it%s, or run the restore as an hk- job'
            % (run + rest, run, ' + restore %.0f s reserved up front' % rest if rest else '', max(0.0, left), ' (drop --restore)' if rest else ''))


def ticket_left_s(hw, ticket, now=None):
    """#446: (s the bridge would give a job of `ticket` before its soft end, the budget dict): the bridge's own arithmetic, from the same ledger (hw.budget_gate: docs/console_budget.tsv
    waivers + the 'job' lines of agent/hw_log.jsonl): cap = allowed - used, soft end = cap - min(JOB_MARGIN_S, cap / 4) (tools/hw_bridge.py). hw.NotSent when the ticket has nothing left"""
    import hw_bridge
    b = hw.budget_gate('%d-fit' % ticket, now=now); cap = b['cap_s']
    return cap - min(hw_bridge.JOB_MARGIN_S, cap / 4.0), b


def ledger_dir(hw):
    """#446 review: the agent dir whose hw_log.jsonl is the console-time ledger, or None. HW_AGENT_DIR when set (a missing ledger there is None: it was named on purpose); else hw.AG
    (<parent of the checkout>/agent: right in the checkout, WRONG in a worktree wt/<t>, where it names wt/agent and budget_used would read 0 s); else the first <ancestor>/agent that has
    the ledger, walking up from the checkout (wt/<t> -> the project folder)"""
    env = os.environ.get('HW_AGENT_DIR')
    if env: return env if os.path.isfile(os.path.join(env, 'hw_log.jsonl')) else None
    if os.path.isfile(os.path.join(hw.AG, 'hw_log.jsonl')): return hw.AG
    d = os.path.abspath(hw.MOD)
    for _ in range(4):
        d = os.path.dirname(d)
        if os.path.isfile(os.path.join(d, 'agent', 'hw_log.jsonl')): return os.path.join(d, 'agent')
    return None


def fit_report(hw, cmds, restore_tag, ticket, cmd_at=lambda c: 0, out=print, continuation=None):
    """#446: print the per-command estimates, the total, the ticket time left and FITS / REFUSED; True when it fits. Sends nothing to the console. The ledger is the real agent dir's
    hw_log.jsonl (ledger_dir); without it the answer is REFUSED (budget_used would count 0 s used and say FITS). continuation = the job id of an `@JOB` plan: the real run skips the fit check then
    (it continues a leased job), so the verdict is for information"""
    pr = ensure_prices(hw, cmds, cmd_at)                                       # #529: the one read of status.json; every number below (rows, total, verdict) comes from this snapshot
    rw = restore_wall_s(hw) if restore_tag else None                           # (the restore's price and its printed reason: one read)
    rows, run, link, rest = fit_plan(hw, cmds, restore_tag, cmd_at, prices=pr, restore=rw[0] if rw else None)
    if continuation: out('@%s continuation: the real run skips the fit check (it reuses that lease); the verdict below is information only' % continuation)
    for text, s in rows: out('%7.1f s  %s' % (s, text[:100]))
    for (text, sec), pw in zip(rows, pr):
        if pw: out('ensure_build priced at %.0f s: %s' % (pw[0], pw[1]))
    if rw: out('restore reserved at %.0f s: %s' % (rest, rw[1]))
    over = budget_problems(hw, cmds, cmd_at, rows)
    for w in over: out('REFUSED ' + w)
    for c in cmds:
        if c[cmd_at(c)] in LOADER_CMDS: out('%s priced at %.0f s: %s' % (c[cmd_at(c)], *load_price(hw, c, cmd_at(c))))
    att = attach_allowance(hw, cmds, cmd_at, pr)
    if att: out('re-attach allowance %.0f s is inside the commands total: a deploy priced above the %.0f s step cap may be cut and attached again (%.0f s each)' % (att, hw.DEPLOY_STEP_CAP_S, ATTACH_S))
    out('commands %.0f s + link allowance %.0f s%s = %.0f s (the lease release, ~%.0f s, runs inside the 60 s margin)' % (run, link, ' + restore %.0f s' % rest if rest else '', run + link + rest, RELEASE_S))
    d = ledger_dir(hw)
    if d is None: out('no ledger: agent/hw_log.jsonl not found (set HW_AGENT_DIR to the checkout agent dir); the ticket time used is unknown'); out('REFUSED'); return False
    hw.AG = d
    try: left, b = ticket_left_s(hw, ticket)
    except hw.HwError as e:                                                    # (NotSent is an HwError: the ticket has no time at all)
        out('ticket #%d: %s' % (ticket, e)); out('REFUSED'); return False
    out('ticket #%d: used %.0f s of %.0f s, the job would get a %.0f s cap, %.0f s to its soft end (the bridge refuses a plan above that)' % (ticket, b['used_s'], b['allowed_s'], b['cap_s'], left))
    bad = time_problem(run + link, rest, left) or budget_refusal(hw, cmds, cmd_at, rows)       # (the verdict is computed from the printed total: no second pricing)
    out('REFUSED: ' + bad if bad else 'FITS (%.0f s of %.0f s)' % (run + link + rest, left)); return bad is None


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
