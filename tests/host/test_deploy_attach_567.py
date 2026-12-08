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
        keys = ('AG', 'TS', 'DEADLINE', 'OWNER', 'TOKEN', 'JOB', 'DEPLOY_STEP_CAP_S'); saved = {k: getattr(hw, k) for k in keys}
        env = {k: os.environ.get(k) for k in ('HW_DATA_DIR', 'HW_WT_DIR')}
        hw.AG, hw.TS, hw.DEADLINE, hw.JOB = str(s.ag), 0.02, None, True; hw.DEPLOY_STEP_CAP_S = 25.0       # a 0.5 s step cap
        os.environ['HW_DATA_DIR'] = str(s.mod); os.environ['HW_WT_DIR'] = str(s.wt)
        def undo():
            for k, v in saved.items(): setattr(hw, k, v)
            for k, v in env.items(): os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        s.addCleanup(undo)
        s.lease = hw.acquire('t567', 'test', ttl=900); hw.OWNER, hw.TOKEN = 't567', s.lease['token']
        s.ready_calls = []
        def snap(*a, **k): return {'build': TAG if s.done else 'other'}
        def ready(out, tag): s.ready_calls.append((tag, s.done))                   # the #531 readiness view: a console read; it must run after the deploy ended
        for n, v in (('_snap', snap), ('known_bad_refusal', lambda *a, **k: None), ('_wait_deploy_ready', ready)):
            p = mock.patch.object(hw, n, v); p.start(); s.addCleanup(p.stop)

    def deploys(s):
        return [e for e in hw.log_tail(only='"kind": "send"') if e.get('cmd') == 'deploy_net']

    def finish_after(s, delay):
        """the mock agent: when a deploy_net command is queued, finish it `delay` s later"""
        def run():
            end = time.time() + 10
            while time.time() < end:
                ids = [f[:-5] for f in os.listdir(s.ag / 'inbox') if '_deploy_net_' in f and f.endswith('.json')]
                if ids: break
                time.sleep(0.01)
            else: return
            time.sleep(delay); s.done = True
            (s.ag / 'done' / (ids[0] + '.result.json')).write_text(json.dumps({'ok': True, 'result': {'steps': []}}))
            try: (s.ag / 'inbox' / (ids[0] + '.json')).unlink()
            except OSError: pass
        t = threading.Thread(target=run, daemon=True); t.start(); s.addCleanup(t.join, 5)

    def cli(s, tag):
        """one hw.py call of the job runner, in this process: (rc, its stdout)"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf): rc = hw.main(['ensure_build', 'tag=' + tag])
        return rc, buf.getvalue()


class AttachInJob(Base):
    def test_a_pending_ensure_build_attaches_again_and_the_job_goes_on_to_the_next_step(s):
        s.finish_after(0.9)                                                         # the deploy takes ~2 step caps
        calls, said, steps = [], [], []
        def call(): r = s.cli(TAG); calls.append(r); return r
        c = ['ensure_build', 'tag=' + TAG]
        rc = IJ.run_attaching(hw, call, c, 0, time.time() + 600, 30.0, said.append)
        steps.append(('ensure_build', rc))
        if rc == 0: steps.append(('next step', 0))                                  # what the runner does after a clean step: go on (it breaks on rc != 0)
        s.assertEqual(rc, 0); s.assertEqual([n for n, _ in steps], ['ensure_build', 'next step'])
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
    def put(s, name, tag=WT_TAG): write_build(s.wt / name / 'builds', tag)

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
