"""#567: (1) a Pending ensure_build inside a job attaches again by itself (img319_job.run_attaching, the runner's loop body) and the job goes on to its next step; the extra attach is priced in the fit;
(2) ensure_build NAME finds wt/*/builds/NAME.* when the checkout has no such build, and refuses an ambiguous match. A temporary mock agent dir, the real hw.py CLI entry (hw.main, its JSON and rc),
ensure_build, the lease, the mailbox and the step cap; only the console reads (_snap, the readiness view) are replaced, because there is no console. The deploy is a mock agent that finishes the queued
deploy_net command after a delay (a thread), so the first call ends Pending at the (shortened) step cap and the second attaches."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
import hw
import img319_job as IJ

TAG = 'tz'
REAL_WAIT = hw._wait_deploy_ready                                           # (#568: the setUp below replaces hw._wait_deploy_ready by a console-free stand-in)
WT_TAG = 'twt'


def write_build(d, tag):
    d.mkdir(parents=True, exist_ok=True)
    d.joinpath(tag + '.xbe').write_bytes(b'x' * 3000)
    for e in ('.map', '.syms', '.nm'): d.joinpath(tag + e).write_text('')
    d.joinpath(tag + '.json').write_text(json.dumps({'tag': tag, 'flags': {'telem': True}}))


class Base(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup)
        root = Path(s.tmp.name); s.ag = root / 'agent'; s.mod = root / 'mod'; s.wt = root / 'wt'; s.wt.mkdir()
        for d in ('inbox', 'done'): (s.ag / d).mkdir(parents=True)
        (s.ag / hw.MOCK_MARK).write_text('mock'); (s.ag / 'hw_log.jsonl').write_text('')
        (s.ag / 'status.json').write_text(json.dumps({'in_game': True, 'pong_age_s': 1.0, 'busy': None, 'pong': {'build': 'other'}}))
        s.done = False
        write_build(s.mod / 'builds', TAG)
        keys = ('AG', 'TS', 'DEADLINE', 'OWNER', 'TOKEN', 'JOB', 'DEPLOY_STEP_CAP_S', 'DRY', 'ALLOW_GUARDED', 'START_PAUSE', 'LEASE', 'BUDGET'); saved = {k: getattr(hw, k) for k in keys}   # (hw.main sets most of these)
        env = {k: os.environ.get(k) for k in ('HW_DATA_DIR', 'HW_WT_DIR', 'HW_JOB_SOFT', 'HW_AGENT_DIR')}
        s.stop = threading.Event(); s.threads = []; before = set(threading.enumerate())
        def no_leak():                                                              # every thread this test started is stopped and joined
            s.stop.set()
            for t in s.threads: t.join(5)
            left = [t for t in threading.enumerate() if t not in before and t.is_alive()]
            if left: raise AssertionError('leaked threads: %r' % left)
        s.addCleanup(no_leak)
        hw.AG, hw.TS, hw.DEADLINE, hw.JOB = str(s.ag), 0.02, None, True; hw.DEPLOY_STEP_CAP_S = 25.0       # a 0.5 s step cap
        os.environ['HW_DATA_DIR'] = str(s.mod); os.environ['HW_WT_DIR'] = str(s.wt)
        def undo():
            for k, v in saved.items(): setattr(hw, k, v)
            for k, v in env.items(): os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        s.addCleanup(undo)
        s.lease = hw.acquire('t567', 'test', ttl=900); hw.OWNER, hw.TOKEN = 't567', s.lease['token']
        s.ready_calls = []
        def snap(*a, **k): return {'build': TAG if s.done else 'other'}
        def ready(out, tag): s.ready_calls.append((tag, s.done)); out['ready'] = {'drawn': True, 'waited_s': 0.0}   # the #531 readiness view: a console read; it must run after the deploy ended
        for n, v in (('_snap', snap), ('known_bad_refusal', lambda *a, **k: None), ('_wait_deploy_ready', ready)):
            p = mock.patch.object(hw, n, v); p.start(); s.addCleanup(p.stop)

    def deploys(s):
        return [e for e in hw.log_tail(only='"kind": "send"') if e.get('cmd') == 'deploy_net']

    def finish(s, cid):
        (s.ag / 'done' / (cid + '.result.json')).write_text(json.dumps({'ok': True, 'result': {'steps': []}}))
        try: (s.ag / 'inbox' / (cid + '.json')).unlink()
        except OSError: pass

    def finish_after(s, delay):
        """the mock agent: when a deploy_net command is queued, finish it `delay` s later"""
        def run():
            end = time.time() + 10
            while time.time() < end and not s.stop.is_set():
                ids = [f[:-5] for f in os.listdir(s.ag / 'inbox') if '_deploy_net_' in f and f.endswith('.json')]
                if ids: break
                time.sleep(0.01)
            else: return
            if s.stop.wait(delay): return
            s.done = True
            (s.ag / 'done' / (ids[0] + '.result.json')).write_text(json.dumps({'ok': True, 'result': {'steps': []}}))
            try: (s.ag / 'inbox' / (ids[0] + '.json')).unlink()
            except OSError: pass
        t = threading.Thread(target=run, daemon=True); t.start(); s.threads.append(t)

    def cli(s, tag):
        """one hw.py call of the job runner, in this process: (rc, its stdout)"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf): rc = hw.main(['ensure_build', 'tag=' + tag])
        return rc, buf.getvalue()


class AttachInJob(Base):
    def test_a_pending_ensure_build_attaches_again_and_the_job_goes_on_to_the_next_step(s):
        s.finish_after(0.9)                                                         # the deploy takes ~2 step caps
        calls, said = [], []
        def call(): r = s.cli(TAG); calls.append(r); return r
        c = ['ensure_build', 'tag=' + TAG]
        rc = IJ.run_attaching(hw, call, c, 0, time.time() + 600, 30.0, said.append)
        s.assertEqual(rc, 0)
        s.assertGreaterEqual(len(calls), 2); s.assertEqual(calls[0][0], 1); s.assertIn('"pending": true', calls[0][1]); s.assertEqual(calls[-1][0], 0)
        s.assertTrue(any('attaching again' in m for m in said))
        s.assertEqual(len(s.deploys()), 1)                                           # one deploy sent: the later calls attached, never a second one
        s.assertEqual(s.ready_calls, [(TAG, True)])                                  # the readiness wait ran once, after the deploy had ended

    def test_no_attach_when_the_job_has_no_time_for_it_and_the_later_steps(s):
        s.finish_after(5.0)
        calls, said = [], []
        def call(): r = s.cli(TAG); calls.append(r); return r
        rc = IJ.run_attaching(hw, call, ['ensure_build', 'tag=' + TAG], 0, time.time() + 100, 80.0, said.append)      # 100 s left, 80 s for the later steps: under the 60 s minimum
        s.assertEqual(rc, 1); s.assertEqual(len(calls), 1); s.assertIn('"pending": true', calls[0][1]); s.assertTrue(any('not attaching' in m for m in said))
        s.assertEqual(len(s.deploys()), 1)

    def test_a_failed_ensure_build_or_another_command_is_never_run_again(s):
        for c, rc, text in ((['ensure_build', 'tag=x'], 1, '{"ok": false, "error": "boom"}'), (['to_game', 'c40'], 1, '"pending": true'), (['ensure_build', 'tag=x'], 0, '"pending": true')):
            n = []
            IJ.run_attaching(hw, lambda: (n.append(1), (rc, text))[1], c, 0, time.time() + 600, 0.0, lambda m: None)
            s.assertEqual(len(n), 1, c)

    def test_without_a_soft_end_the_attaches_stop_at_the_maximum(s):
        n = []
        rc = IJ.run_attaching(hw, lambda: (n.append(1), (1, '"pending": true'))[1], ['ensure_build', 'tag=x'], 0, None, 0.0, lambda m: None)
        s.assertEqual(rc, 1); s.assertEqual(len(n), 1 + IJ.ATTACH_MAX)


    def test_a_deploy_that_ends_in_the_gap_between_the_cut_and_the_re_call_still_gets_its_readiness_wait(s):
        hw.DEADLINE = time.time() + 0.4
        with s.assertRaises(hw.Pending): hw.ensure_build(TAG)                         # the cut: the deploy is queued, nobody waits for it
        (e,) = s.deploys(); s.done = True; s.finish(e['id']); hw.DEADLINE = None       # it ends before the re-call looks: _deploys() is empty, nothing attaches
        s.assertEqual(hw._deploys(), [])
        r = hw.ensure_build(TAG)
        s.assertIsNone(r['attached']); s.assertEqual(r['recent_deploy'], e['id'])
        s.assertEqual(s.ready_calls, [(TAG, True)]); s.assertEqual(r['ready']['drawn'], True)   # the readiness wait ran, after the deploy had ended
        s.assertIn(e['id'], (s.ag / hw.READY_FILE).read_text().split())               # marker: the deploy id of a readiness seen drawn
        hw.ensure_build(TAG); s.assertEqual(len(s.ready_calls), 1)                      # a third call does not wait again

    def ended_deploy(s):
        hw.DEADLINE = time.time() + 0.4
        with s.assertRaises(hw.Pending): hw.ensure_build(TAG)
        (e,) = s.deploys(); s.done = True; s.finish(e['id']); hw.DEADLINE = None
        return e

    def run_with_ready(s, ready):
        def view(out, tag): s.ready_calls.append((tag, s.done)); out['ready'] = dict(ready)
        with mock.patch.object(hw, '_wait_deploy_ready', view): hw.ensure_build(TAG)

    def test_seen_drawn_is_marked_and_not_waited_for_again(s):                        # #568 round 2
        e = s.ended_deploy(); s.run_with_ready({'drawn': True})
        s.assertIn(e['id'], (s.ag / hw.READY_FILE).read_text().split()); hw.ensure_build(TAG); s.assertEqual(len(s.ready_calls), 1)

    def test_a_wait_that_settled_undrawn_is_marked_once(s):                           # full window, fresh pong, drawn False: a retry would see the same
        e = s.ended_deploy(); s.run_with_ready({'drawn': False, 'settled': True})
        s.assertIn(e['id'], (s.ag / hw.READY_FILE).read_text().split()); hw.ensure_build(TAG); s.assertEqual(len(s.ready_calls), 1)

    def test_a_wait_cut_short_or_without_a_pong_stays_unmarked_and_is_waited_for_again(s):      # the #567 round 2 retry
        s.ended_deploy(); s.run_with_ready({'drawn': False, 'settled': False})
        s.assertFalse((s.ag / hw.READY_FILE).exists()); hw.ensure_build(TAG); s.assertEqual(len(s.ready_calls), 2)

    def test_an_unreadable_view_stays_unmarked(s):
        s.ended_deploy(); s.run_with_ready({'drawn': None, 'settled': False})
        s.assertFalse((s.ag / hw.READY_FILE).exists())

    def real_wait(s, drawn, pong=True):
        out = {}
        with mock.patch.object(hw, '_pong_names', lambda tag: pong), mock.patch.object(hw, '_wait_drawn', lambda w: {'drawn': drawn}), mock.patch.object(hw, 'nap', lambda x: time.sleep(0.01)):
            REAL_WAIT(out, TAG)
        return out['ready']

    def test_the_real_wait_reports_settled_only_for_a_full_undrawn_window_with_a_pong(s):
        hw.DEADLINE = None
        s.assertTrue(s.real_wait(False)['settled']); s.assertFalse(s.real_wait(True)['settled']); s.assertFalse(s.real_wait(None)['settled'])
        s.assertFalse(s.real_wait(False, pong=False)['settled'])                      # no fresh pong naming the build: HwError inside, not settled
        hw.DEADLINE = time.time() + 0.1                                              # the deadline shortens the window: cut
        s.assertFalse(s.real_wait(False)['settled'])


FAKE_HW = '''import json, os, sys
d = os.path.dirname(os.path.abspath(__file__)); words = sys.argv[1:]
with open(os.path.join(d, 'calls.txt'), 'a') as f: f.write(' '.join(words) + '\\n')
n = sum(1 for l in open(os.path.join(d, 'calls.txt')) if l.startswith(words[0] + ' ') or l.strip() == words[0])
pend = words[0] == 'ensure_build' and n <= int(os.environ.get('FAKE_PENDING', '0'))
fail = words[0] == 'boom'
print(json.dumps({'ok': not (pend or fail), 'pending': True} if pend else {'ok': not fail}, indent=1))
sys.exit(1 if pend or fail else 0)
'''


class RealLoop(unittest.TestCase):
    """the real step loop of hw_cmds_job (img319_job.run_steps + run_step + run_attaching) over a fake hw.py: a tiny script that answers Pending the first FAKE_PENDING ensure_build calls"""
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup); s.dir = Path(s.tmp.name)
        (s.dir / 'fake_hw.py').write_text(FAKE_HW); s.log = s.dir / 'calls.txt'

    def run_loop(s, plan, pending, soft, rows=None, restore_soft=None):
        cmds = [x.split() for x in plan]; rows = rows or [(x, 1.0) for x in plan]; said, steps = [], []
        env = dict(os.environ, FAKE_PENDING=str(pending)); env.pop('HW_JOB_SOFT', None)
        if soft is not None: env['HW_JOB_SOFT'] = '%.3f' % (time.time() + soft)
        rc = IJ.run_steps(hw, cmds, lambda c: 0, rows, env, [sys.executable, str(s.dir / 'fake_hw.py')], said.append, lambda si, c: steps.append(('begin', si)), lambda rc: steps.append(('end', rc)))   # (the fake's JSON goes to the real stdout)
        calls = s.log.read_text().splitlines() if s.log.exists() else []
        return rc, calls, said, steps

    def test_a_pending_ensure_build_attaches_and_the_job_goes_on_to_the_next_step(s):
        rc, calls, said, steps = s.run_loop(['ensure_build tag=x', 'health', 'peek a'], 1, 600)
        s.assertEqual(rc, 0); s.assertEqual(calls, ['ensure_build tag=x', 'ensure_build tag=x', 'health', 'peek a'])
        s.assertEqual(steps, [('begin', 1), ('end', 0), ('begin', 2), ('end', 0), ('begin', 3), ('end', 0)])   # one step row for the two calls
        s.assertTrue(any('attaching again' in m for m in said))

    def test_a_failing_step_stops_the_loop(s):
        rc, calls, said, steps = s.run_loop(['ensure_build tag=x', 'boom', 'health'], 0, 600)
        s.assertEqual(rc, 1); s.assertEqual(calls, ['ensure_build tag=x', 'boom'])

    def test_the_soft_end_from_the_env_and_the_later_steps_price_decide_the_attach(s):
        rows = [('ensure_build tag=x', 5000.0), ('health', 1.0)]                        # the step's own price (plan_rows[si - 1]) never counts against its attach
        rc, calls, _, _ = s.run_loop(['ensure_build tag=x', 'health'], 1, 600, rows); s.assertEqual((rc, len(calls)), (0, 3))
        s.log.unlink()
        rows = [('ensure_build tag=x', 1.0), ('health', 5000.0)]                        # the later step needs more than is left: no attach, the step ends rc 1, nothing after it runs
        rc, calls, said, _ = s.run_loop(['ensure_build tag=x', 'health'], 1, 600, rows); s.assertEqual((rc, calls), (1, ['ensure_build tag=x'])); s.assertTrue(any('not attaching' in m for m in said))
        s.log.unlink()
        rc, calls, _, _ = s.run_loop(['ensure_build tag=x', 'health'], 1, 30); s.assertEqual((rc, len(calls)), (1, 1))      # 30 s to the soft end: under the 60 s minimum
        s.log.unlink()
        rc, calls, _, _ = s.run_loop(['ensure_build tag=x', 'health'], 1, None); s.assertEqual((rc, len(calls)), (0, 3))     # no soft end: attaches up to ATTACH_MAX

    def test_crash_hunt_and_scene_load_are_rewritten_by_the_loop(s):
        cmds = [['ensure_build', 'tag=x'], ['scene-load', 'b']]; env = dict(os.environ, FAKE_PENDING='0'); env.pop('HW_JOB_SOFT', None)
        IJ.run_steps(hw, cmds, lambda c: 0, [('a', 1.0), ('b', 1.0)], env, [sys.executable, str(s.dir / 'fake_hw.py')], lambda m: None, lambda si, c: None, lambda rc: None, crash_hunt=True)
        s.assertEqual(s.log.read_text().splitlines(), ['ensure_build tag=x --require-deployed', 'scene-prepare b'])


class AttachPrice(Base):
    def cmds(s): return [['ensure_build', 'tag=' + TAG], ['health']]

    def test_the_fit_prices_the_extra_attach_and_the_verdict_matches_the_total(s):
        with mock.patch.object(hw, 'DEPLOY_STEP_CAP_S', 300.0), mock.patch.object(hw, 'TS', 1.0), mock.patch.object(IJ, 'ensure_prices', return_value=[(IJ.deploy_worst_s(hw), 'worst case'), None]):
            rows, run, link, rest = IJ.fit_plan(hw, s.cmds(), None)
            s.assertGreater(IJ.deploy_worst_s(hw), 300.0)
            s.assertEqual(run, sum(x for _, x in rows) + IJ.ATTACH_S)                # one cut possible: one attach priced
            lines = []
            with mock.patch.object(IJ, 'ledger_dir', return_value=None): IJ.fit_report(hw, s.cmds(), None, 567, out=lines.append)
            text = '\n'.join(lines); s.assertIn('re-attach allowance %.0f s' % IJ.ATTACH_S, text); s.assertIn('commands %.0f s' % run, text)

    def test_a_deploy_inside_one_step_cap_and_one_the_console_already_runs_add_nothing(s):
        with mock.patch.object(hw, 'DEPLOY_STEP_CAP_S', 300.0):
            for pr in ([(150.0, 'p90 of the last deploys'), None], [(4.1, IJ.ALREADY_RUNS + ' tz'), None]):
                s.assertEqual(IJ.attach_allowance(hw, s.cmds(), prices=pr), 0.0)


class WorktreeBuild(Base):
    def put(s, name, tag=WT_TAG, age=60.0):
        d = s.wt / name / 'builds'; write_build(d, tag); t = time.time() - age
        for e in ('.xbe', '.map', '.syms', '.nm', '.json'): os.utime(d / (tag + e), (t, t))

    def test_a_worktree_xbe_written_a_moment_ago_may_still_be_linking_and_is_refused(s):
        s.put('567', age=2.0)
        with s.assertRaisesRegex(hw.NotSent, 'still be linking'): hw.ensure_build(WT_TAG)
        s.assertFalse((s.mod / 'builds' / (WT_TAG + '.xbe')).exists()); s.assertEqual(s.deploys(), [])

    def test_an_xbe_and_sidecars_from_different_builds_are_refused(s):
        s.put('567'); t = time.time() - 30                                               # the sidecars are 30 s newer than the .xbe: not one build
        os.utime(s.wt / '567' / 'builds' / (WT_TAG + '.map'), (t, t))
        with s.assertRaisesRegex(hw.NotSent, 'mixed builds'): hw.ensure_build(WT_TAG)
        s.assertFalse((s.mod / 'builds' / (WT_TAG + '.xbe')).exists()); s.assertEqual(s.deploys(), [])

    def test_a_failed_copy_is_an_hw_error_and_leaves_no_temp_file(s):
        s.put('567')
        with mock.patch.object(hw.shutil, 'copy2', side_effect=OSError('disk full')), s.assertRaisesRegex(hw.HwError, 'staging twt.* failed: disk full'): hw.stage_worktree_build(WT_TAG)
        s.assertEqual([f for f in os.listdir(s.mod / 'builds') if f.startswith(WT_TAG)], [])
        real = hw.os.replace
        def bad(a, b): raise OSError('locked')
        with mock.patch.object(hw.os, 'replace', bad), s.assertRaisesRegex(hw.HwError, 'locked'): hw.stage_worktree_build(WT_TAG)
        s.assertEqual([f for f in os.listdir(s.mod / 'builds') if f.startswith(WT_TAG)], [])        # the pid-named temp file is removed

    def test_the_temp_name_carries_the_pid_and_none_is_left_after_a_good_copy(s):
        s.put('567'); seen = []; real = hw.shutil.copy2
        def spy(a, b): seen.append(os.path.basename(b)); return real(a, b)
        with mock.patch.object(hw.shutil, 'copy2', spy): hw.stage_worktree_build(WT_TAG)
        s.assertTrue(all('.stage%d' % os.getpid() in n for n in seen) and len(seen) == 5)
        s.assertEqual(sorted(os.listdir(s.mod / 'builds')), sorted([TAG + e for e in ('.xbe', '.map', '.syms', '.nm', '.json')] + [WT_TAG + e for e in ('.xbe', '.map', '.syms', '.nm', '.json')]))

    def test_a_build_only_in_one_worktree_is_staged_and_deployed(s):
        s.put('567')
        hw.DEADLINE = time.time() + 0.4
        with s.assertRaises(hw.Pending): hw.ensure_build(WT_TAG)
        for e in ('.xbe', '.map', '.syms', '.nm', '.json'): s.assertTrue((s.mod / 'builds' / (WT_TAG + e)).is_file(), e)
        s.assertEqual((s.mod / 'builds' / (WT_TAG + '.xbe')).read_bytes(), b'x' * 3000)
        (e,) = s.deploys(); s.assertEqual(e['args']['xbe'], 'mod/builds/%s.xbe' % WT_TAG)

    def test_the_same_build_in_two_worktrees_is_refused_and_nothing_is_sent_or_copied(s):
        s.put('567'); s.put('568')
        with s.assertRaisesRegex(hw.NotSent, 'in 2 worktrees \\(wt/567, wt/568\\): ambiguous'): hw.ensure_build(WT_TAG)
        s.assertEqual(s.deploys(), []); s.assertFalse((s.mod / 'builds' / (WT_TAG + '.xbe')).exists())

    def test_a_build_in_the_checkout_wins_and_is_never_overwritten(s):
        s.put('567', TAG); (s.wt / '567' / 'builds' / (TAG + '.xbe')).write_bytes(b'new')
        s.assertIsNone(hw.stage_worktree_build(TAG)); s.assertEqual((s.mod / 'builds' / (TAG + '.xbe')).read_bytes(), b'x' * 3000)

    def test_an_incomplete_worktree_build_is_refused_and_no_build_anywhere_keeps_the_old_error(s):
        s.put('567'); (s.wt / '567' / 'builds' / (WT_TAG + '.nm')).unlink()
        with s.assertRaisesRegex(hw.NotSent, 'lacks.*twt.nm'): hw.ensure_build(WT_TAG)
        s.assertIsNone(hw.stage_worktree_build('nobody'))
        with s.assertRaisesRegex(hw.HwError, 'required build files not found'): hw.ensure_build('nobody')


if __name__ == '__main__':
    unittest.main()
