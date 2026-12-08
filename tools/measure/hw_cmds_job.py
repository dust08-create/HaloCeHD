#!/usr/bin/env python3
"""hw_cmds_job.py CMD... - run hw.py commands as a hw-bridge job under the pm lease (the bridge refuses token args).
Commands are separated by ';;' (e.g. ensure_build tag=X ;; poke addr=sym hex=01 ;; sleep 20 ;; health).
--crash-hunt adds --require-deployed to every ensure_build. 'sleep N' waits N s. The lease is released at the end, and kept (ttl 1800) only when the last command is 'keep'; a trailing 'release' is not a command (hw.py: unknown subcommand, #253). Stops at the first failing command.
Task 164: every hw.py runs in job mode (HW_JOB=1): long steps (to_game via the menus, scene-load) carry their own deadline, so
scene-load works after other commands; --budget may go up to 900. 'scene-load NAME' runs scene-prepare (map via=auto + deathless).
#328: 'wait-map [S]' waits (bounded, default 60 s, passive) until the console reports a map other than ui AND the screen is the game. It is only for AFTER a command that loads a level (to_game, scene-load, scene-prepare): right after an ensure_build / relaunch the console sits on the menu and it times out, so the job REFUSES (rc 2, no lease, nothing sent) a wait-map with no such command before it (a job that continues another one with @JOB is not checked). scene-load / scene-prepare wait for the level themselves (hw.scene_load: up to 90 s), no wait-map needed before them.
#480: `scene-load NAME` runs scene-prepare, which LOADS the scene's map itself (hw_scenes.json: to_game from the menu, then a 6 s settle, then the scene): no to_game / wait-map before it. NAME is a scene (a key of agent/hw_scenes.json, e.g. battle1), never a map (c40): any other name is refused at fit time and before the lease (rc 2, nothing sent), with the valid names listed. to_game waits (bounded, 45 s) for the telemetry link (a pong that names a map) before it sends, and sends once more when the agent refused for lack of one (right after a fresh ensure_build, job 409-r2c).
#531: after a deploy, ensure_build itself waits (up to hw.DEPLOY_READY_S, returns at once when it passes) for a live, ticking, drawn console (result key `ready`; it first waits for a fresh pong naming the new build): plans should drop the `sleep 12` / `sleep 15` they put after ensure_build, the readiness wait replaces it (and the fit price counts it). The manual recipe is `to_game c40 ;; wait-map ;; sleep 6`: the 6 s settle after wait-map is REQUIRED (the level reports its map before it takes input / a core-load: job 409-hwD died without it). to_game / scene-load are priced by the fit check from the measured walls of their map (agent/load_wall.tsv, p90, floor 60 s; img319_job.load_wall_s), the step deadline (~612 s) when there is no data; it stays the run-time cap.
#446: `--fit --ticket N CMD...` (also --restore TAG) sends nothing and takes no lease: it prints the estimate per command, the total, the ticket time left to the job's soft end (the bridge's own ledger and 60 s margin) and FITS (rc 0) / REFUSED (rc 2).
Estimates are typical times x 1.3 (img319_job.TYPICAL_S, source and date there), the link-drop allowance once per job; deploys and loaders keep their worst case.
#417: BEFORE the lease, the job is refused (rc 2, nothing sent) when its commands (seconds per command: ensure_build ~420, set_good ~155, to_game / scene-load ~612 worst cases; peek ~1.6, buttons ~1.8, poke ~0.7, health ~4, screenshot ~5 (fetch=true ~18), menu_path page1 ~130 typical x1.3, #446; settle/get/put 30: p95, #422)
plus, with --restore, the restore (~620 s) do not fit the ticket time left to the job's soft end (the bridge's HW_JOB_SOFT: ticket budget 30 min + waivers, minus what the ticket used). The default per-command --budget (150 s)
is no cause: a loader or deploy carries its own step deadline, but only up to that soft end, so a job that has 261 s of ticket left cannot run a ~612 s menu load (job 411): give the job its own small ticket slice or a waiver, not a bigger --budget.
#529: the restore reserved with --restore is max(1.2 x p90, the largest) of the last 20 measured clean restores (agent/step_wall.tsv `restore` rows, else the hk-*restore* jobs of hw_log.jsonl; floor 200 s, ~620 s without data); a separate hk- restore job reserves nothing. A command priced above its own per-call --budget (default 150 s) REFUSES the job (rc 2, nothing sent, no lease; also at `--fit`: `REFUSED: per-call budget ... add --budget 900 before ensure_build`; sleep / keep / release / profile and the commands that set their own deadline in job mode (ensure_build, set_good, to_game, scene-load, rm, deploy_fault, #568 menu_ready, menu_path: read from hw.py) are exempt; each command is its own hw.py process with its own budget, so a long step does not shrink the next one's). Every price of one `--fit` report comes from one snapshot, so the verdict always matches the printed total. In a job one deploy step waits at most hw.DEPLOY_STEP_CAP_S (300 s), then ends Pending.
#567: this runner then calls the same ensure_build again by itself (it attaches to the deploy in flight; the #531 readiness wait runs in that attach call, after the deploy ends) while the job's soft end (HW_JOB_SOFT, restore reserve out) still leaves 60 s after the later steps' price (img319_job.ATTACH_MIN_S); else the step ends rc 1 Pending as before and `ensure_build again` attaches in a later job. Without a soft end (a hand run) at most 3 attaches. The fit prices 20 s (img319_job.ATTACH_S) per possible cut of a deploy priced above the step cap, inside the commands total (`re-attach allowance` line of --fit).
#567: `ensure_build NAME` with no builds/NAME.xbe in the checkout finds wt/*/builds/NAME.xbe: the one match is copied with its sidecars into builds/ (a `staged ...` line names the worktree, size and build time); the same name in two worktrees REFUSES (rc 1 not sent, naming both); an incomplete worktree build refuses too. Two quiet refusals (rc 1, not sent, named in the message): a worktree .xbe touched less than hw.STAGE_QUIET_S (10 s) ago may still be linking: rerun after it; and an .xbe and its newest sidecar written more than hw.STAGE_SKEW_S (5 s) apart are mixed builds: rebuild. #568: the readiness marker (agent/deploy_ready.txt, last 200 lines kept, unreadable = not seen) is written when the readiness wait saw the console drawn, or ran its full window with a fresh pong and settled undrawn (`ready.settled`); a wait cut by the call deadline, without a pong, or unreadable stays unmarked, so the next ensure_build waits again (the #567 retry; the window is only hw.DEPLOY_READY_S = 20 console s).
--no-fit-check skips this check. With --restore the restore time is reserved: the commands' soft end is set that much earlier, so they cannot use it up.
Job files are `<id>.json` in agent/jobs (a `.request.json` is never picked up). First button presses after a boot must follow `health` directly: a screenshot or idle gap lets the attract demo start and eats them.
Every job ends with a cold reboot at the lease release (the bridge runs it after the job; it is not part of the commands above).
--restore TAG: after the last command, also after a failed one or a job error, put the default build back (img319_job.restore: set_good t291cpta, ensure_build TAG retry + require_deployed, health; it prints `restore ...` lines and a RESTORE FAILED line); the job's rc stays the failing command's, or 3 when only the restore failed.
set_good and ensure_build carry their own job-mode deadline (about 155 s / the deploy wait), still inside the job's ticket budget.
#425: 'menu_ready' brings the console to a DRAWN main menu from the attract demo / a bare background / a level (START, START, B as needed, to_menu in a level) and fails the job when the footer-rule screenshot reading (hw.menu_widget_view) shows no widget; 'menu_path NAME' (profile | mod_options | page1..page5 | resolution; page5 = DYNAMIC RESOLUTION) does menu_ready, then walks the 411/412 presses with one such look per stage. Fit estimates: img319_job TYPICAL_S / hw.menu_path_s.
#568: menu_ready and menu_path carry their own job-mode deadline (hw._step_deadline, the fit's worst case), so a look is never refused for the 150 s call budget (job 515-c). menu_path first resets the main-menu focus (the menu remembers it, job 515-e: SETTINGS): menu_ready's root look reads the white highlighted item (hw._main_focus, result key `focus`); when it is not CAMPAIGN it presses UP x focus and looks again, up to 2 rounds; a focus no look can read, or one still not CAMPAIGN, fails the job (HwError), nothing is walked blind (result `ready.focus_reset`).
#568: 'menu_value ROW' reads the setting byte a mod-options row writes (peek of its set_* symbol, no agent change): ROW = ini key (msaa_menu, dynres_menu), set_dyn_menu / dyn_menu, or the table index; AA rows also give `position` (the spinner's display position, aa_i2p). The value is saved when A leaves the page, so read it after leaving it. The set_* byte is read as a u8. The row table comes from the deployed build's own src/ui_opts.c (its sidecar .json commit, clean, `git show`; result `source: build`); a dirty build, a missing sidecar or a commit not in this checkout falls back to the checkout's file (`source: checkout: why`): then a numeric index is refused and the AA spinner position is `position_from_checkout`. ~1.2 s, priced like a peek.
#526: every step (and the release, a --restore) prints `<< rc N, W s` (W = its wall) and appends a row to agent/step_wall.tsv (phase_table.py ranks them); the running job rewrites jobs/<id>.progress.json (step i/n, command, ETA, used_s) which the bridge merges into status.json.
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
import img319_job as IJ                                                        # (#328: restore())
import phase_table as PT                                                       # (#526: per-step wall rows, live progress)
LOADERS = ('to_game', 'scene-load', 'scene-prepare')                          # #328: commands after which the console is in a level (wait-map is meaningful)
argv = sys.argv[1:]; restore_tag = None
if '--restore' in argv:                                                       # #328: --restore TAG
    i = argv.index('--restore')
    if i + 1 >= len(argv) or argv[i + 1].startswith('-') or argv[i + 1] == ';;': print('hw_cmds_job: --restore needs a build TAG', file=sys.stderr); sys.exit(2)
    restore_tag = argv[i + 1]; argv = argv[:i] + argv[i + 2:]
fit_only, fit_ticket = '--fit' in argv, None                                  # #446: --fit --ticket N: print the estimate, the ticket time left and FITS / REFUSED; sends nothing, takes no lease
if fit_only: argv = [x for x in argv if x != '--fit']
if '--ticket' in argv:
    i = argv.index('--ticket')
    if i + 1 >= len(argv) or not argv[i + 1].isdigit(): print('hw_cmds_job: --ticket needs the issue number', file=sys.stderr); sys.exit(2)
    fit_ticket = int(argv[i + 1]); argv = argv[:i] + argv[i + 2:]
if fit_only and fit_ticket is None: print('hw_cmds_job: --fit needs --ticket N (the ticket whose console time is checked)', file=sys.stderr); sys.exit(2)
crash_hunt = '--crash-hunt' in argv
cmds, cur = [], []
for a in (x for x in argv if x not in ('--crash-hunt', '--no-fit-check')):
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
def cmd_at(c):
    """#328: index of the command name in a job command: hw.py takes `--flag [value]` prefixes (`--budget 600 to_game c40`)"""
    i = 0
    while i < len(c) - 1 and c[i].startswith('--'): i += 2 if c[i] in hw.VALUE_FLAGS else 1
    return i
def menu_wait_map(cmds):
    """#328: the first `wait-map` that no level-loading command precedes (job 349-a: wait-map right after ensure_build waited 60 s on the menu), else None"""
    loaded = False
    for c in cmds:
        n = c[cmd_at(c)]
        if n in LOADERS: loaded = True
        elif n == 'wait-map' and not loaded: return c
    return None
bad = None if at else menu_wait_map(cmds)
if bad:                                                                        # before the lease: nothing sent, nothing to undo
    print('hw_cmds_job: refused: `%s` with no to_game / scene-load / scene-prepare before it: wait-map waits for screen=game and the console sits on the menu after an ensure_build / relaunch; '
          'put the load first (scene-load / scene-prepare wait for the level themselves)' % ' '.join(bad), file=sys.stderr); sys.exit(2)
bad = IJ.scene_problem(hw, cmds, cmd_at)                                       # #480: a scene-load of a name that is no scene (a MAP, job 465-a) is refused before the lease and at --fit
if bad: print('hw_cmds_job: refused: ' + bad, file=sys.stderr); sys.exit(2)
if fit_only: sys.exit(0 if IJ.fit_report(hw, cmds, restore_tag, fit_ticket, cmd_at=cmd_at, continuation=at) else 2)   # #446: the same estimate and ledger as the check below; no lease, nothing sent
fit_check = '--no-fit-check' not in argv
bad = None
if fit_check and not at:                                                       # #529: one pricing for both checks: the ticket time and the per-call --budget
    _rows, _run, _link, _rest = IJ.fit_plan(hw, cmds, restore_tag, cmd_at)
    bad = (IJ.time_problem(_run + _link, _rest, hw.JOB_SOFT - time.time()) if hw.JOB_SOFT is not None else None) or IJ.budget_refusal(hw, cmds, cmd_at, _rows)
if bad:                                                                        # #417: before the lease: a job whose commands + restore cannot fit its ticket time is refused, not started
    print('hw_cmds_job: refused: ' + bad, file=sys.stderr); sys.exit(2)
try:
    tok = hw.acquire('pm', task='hwcmds', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    print('lease {"token": "%s"}' % t, flush=True)                     # (a later job can reuse it with @THISJOB)
except hw.HwError:
    if not at: raise
    t = re.search(r'"token": "([0-9a-f]+)"', open(os.path.join(hw.AG, 'jobs', at + '.log')).read()).group(1)
env = dict(os.environ, HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1')                 # task 164: job mode
if restore_tag and hw.JOB_SOFT:                                                # #417: the restore's time is reserved: the commands' own soft end is that much earlier (the restore runs here, up to the job's soft end)
    env['HW_JOB_SOFT'] = '%.3f' % (hw.JOB_SOFT - IJ.restore_s(hw))
rc = 0
JID = os.environ.get('HW_JOB_ID') or 'nojob'                                   # #526: the step log's job and ticket (the bridge sets HW_JOB_ID; a hand run is `nojob`)
_m = hw.TICKET_ID.match(JID)
def _price(c):                                                                 # the fit price of one command (typical x margin; worst case for deploys and loaders), for the live ETA
    return IJ.command_s(hw, c, cmd_at(c))
SL = PT.StepLog(hw.AG, JID, int(_m.group(1)) if _m else None, cmds, price=_price, word=lambda c: c[cmd_at(c)])
def step_end(rc):
    """#526: `<< rc N, W s` (W: the step's wall, 1 decimal) and its row in agent/step_wall.tsv"""
    w = SL.end(rc); print('<< rc %s, %.1f s' % (rc, w), flush=True)
try: plan_rows = _rows if fit_check and not at else IJ.fit_plan(hw, cmds, restore_tag, cmd_at)[0]   # #567: the later steps' price, for the re-attach check (the same snapshot as the fit check when there was one)
except Exception: plan_rows = [(' '.join(x), _price(x)) for x in cmds]
prof = SP.JobProfile(SP.HwConsole(hw), out=lambda m: print(m, flush=True))     # #283: `profile stock|owner|status`; what it changed goes back below
def profile_step(args):
    hw.OWNER, hw.TOKEN = 'pm', t                                               # (in this process: the peeks and pokes of the profile run under the job's lease)
    return prof.command(args)
try:
    rc = IJ.run_steps(hw, cmds, cmd_at, plan_rows, env, [sys.executable, os.path.join(MOD, 'tools', 'hw.py')], lambda m: print(m, flush=True), SL.begin, step_end, profile=profile_step, crash_hunt=crash_hunt)   # #567: the step loop lives in img319_job (the host test runs it)
except Exception as e:                                                         # (an OSError from subprocess.call, a bad sleep argument): the rc stays failed, the restore and the release below still run
    print('job error', repr(e), flush=True); rc = rc or 1
    if SL.cur: step_end(rc)                                                    # (the step that raised still gets its row)
finally:
    if prof.found is not None:                                                      # #283: both knobs back, after a failed command too (the console may be down: then it says so and rc stays failed)
        hw.OWNER, hw.TOKEN = 'pm', t
        rc = prof.restore_all() or rc
    if restore_tag:                                                                 # #328: the default build back after a failed command too (the profile first: the deploy reboots the console)
        hw.OWNER, hw.TOKEN = 'pm', t
        SL.begin_extra(len(cmds) + 2, 'restore', 'restore')
        try: r = IJ.restore(hw, lambda m: print(m, flush=True), build=restore_tag)
        except Exception as e: print('restore FAILED: %r' % (e,), flush=True); r = 3
        step_end(r)
        if r: print('RESTORE FAILED: the console may not run %s / dev.xbe may not be %s (see the restore lines above)' % (restore_tag, restore_tag), flush=True)
        rc = rc or r
if not (cmds and cmds[-1][:1] == ['keep']):                             # release the lease unless the last command is 'keep'
    SL.begin_extra(len(cmds) + 1, 'release', 'release')
    rel_rc = 0
    try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
    except Exception as e: print('release failed', e, flush=True); rel_rc = 1
    step_end(rel_rc)
SL.progress('done', len(cmds), 'finished', 0.0)                                  # (the bridge's own lease clean-up may still follow: it sets phase `releasing` itself)
sys.exit(rc)
