"""#468 round 2: the deploy wall sample, a deploy cut at the soft end, and the release during an upload. A temporary mock agent dir (hw.MOCK_MARK), the real hw.py lease, mailbox
(_agent1 / wait_result / log), ensure_build and release; only the console reads (_snap, the boot-record get) are replaced, because there is no console. No wall-clock dependence beyond
a 0.4 s deadline."""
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


class Base(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup)
        root = Path(s.tmp.name); s.ag = root / 'agent'; s.mod = root / 'mod'
        for d in ('inbox', 'done'): (s.ag / d).mkdir(parents=True)
        (s.ag / hw.MOCK_MARK).write_text('mock'); (s.ag / 'hw_log.jsonl').write_text(''); (s.ag / 'status.json').write_text(json.dumps({'in_game': True, 'pong_age_s': 1.0, 'busy': None, 'pong': {'build': 'other'}}))
        (s.mod / 'builds').mkdir(parents=True)
        b = s.mod / 'builds'; b.joinpath(TAG + '.xbe').write_bytes(b'x' * 3000)
        for e in ('.map', '.syms', '.nm'): b.joinpath(TAG + e).write_text('')
        b.joinpath(TAG + '.json').write_text(json.dumps({'tag': TAG, 'flags': {'telem': True}}))
        saved = {k: getattr(hw, k) for k in ('AG', 'TS', 'DEADLINE', 'OWNER', 'TOKEN')}; env = os.environ.get('HW_DATA_DIR')
        hw.AG, hw.TS, hw.DEADLINE = str(s.ag), 0.02, None; os.environ['HW_DATA_DIR'] = str(s.mod)
        def undo():
            for k, v in saved.items(): setattr(hw, k, v)
            os.environ.pop('HW_DATA_DIR') if env is None else os.environ.__setitem__('HW_DATA_DIR', env)
        s.addCleanup(undo)
        s.lease = hw.acquire('t468', 'test', ttl=900); hw.OWNER, hw.TOKEN = 't468', s.lease['token']
        for n, v in (('_snap', lambda *a, **k: {'build': 'other'}), ('known_bad_refusal', lambda *a, **k: None)):     # the console reads: there is no console
            p = mock.patch.object(hw, n, v); p.start(); s.addCleanup(p.stop)

    def rows(s):
        try: return [l.split('\t') for l in (s.ag / 'deploy_wall.tsv').read_text().splitlines()]
        except OSError: return []

    def sent(s):
        return [e for e in hw.log_tail(only='"kind": "send"') if e.get('cmd') == 'deploy_net']

    def age_send(s, secs):
        """the deploy's 'send' line as if it was written `secs` ago"""
        p = s.ag / 'hw_log.jsonl'; out = []
        for l in p.read_text().splitlines():
            e = json.loads(l)
            if e.get('kind') == 'send' and e.get('cmd') == 'deploy_net': e['ts'] -= secs
            out.append(json.dumps(e))
        p.write_text('\n'.join(out) + '\n')

    def finish(s, cid):
        (s.ag / 'done' / (cid + '.result.json')).write_text(json.dumps({'ok': True, 'result': {'steps': []}}))
        for f in (s.ag / 'inbox').glob(cid + '.json'):
            try: f.unlink()
            except OSError: pass                                                   # (Windows: the waiting reader may hold it for a moment)


class SoftEndPending(Base):
    def test_a_deploy_cut_at_the_soft_end_logs_its_elapsed_wall_and_stays_in_flight(s):
        hw.DEADLINE = time.time() + 0.4
        with s.assertRaises(hw.Pending) as c: hw.ensure_build(TAG)
        (e,) = s.sent(); cid = e['id']
        s.assertIn(cid, str(c.exception))
        (row,) = s.rows(); s.assertEqual(row[1], TAG); s.assertEqual(row[4], 'pending'); s.assertEqual(row[5], cid)
        s.assertGreaterEqual(float(row[3]), 0.0)                              # the elapsed field is there and a number (its size is scheduling: a loaded host can cut the deploy within 0.05 s, which rounds to 0.0)
        s.assertEqual([f for f in os.listdir(s.ag / 'inbox')], [cid + '.json'])  # the command is still queued: nothing was cancelled or doubled
        hw.DEADLINE = time.time() + 0.4; s.age_send(170)                      # the same cut, attached to later: the elapsed wall counts from the first send, so its size is set by the test, not the clock
        with s.assertRaises(hw.Pending): hw.ensure_build(TAG)
        rows = s.rows(); s.assertEqual([r[4] for r in rows], ['pending', 'pending']); s.assertEqual({r[5] for r in rows}, {cid})
        s.assertGreaterEqual(float(rows[1][3]), 170.0)                        # the cut deploy's elapsed wall is logged, not dropped

    def test_the_release_refuses_while_the_cut_deploy_is_in_flight_and_never_reboots(s):
        hw.DEADLINE = time.time() + 0.4
        with s.assertRaises(hw.Pending): hw.ensure_build(TAG)
        hw.DEADLINE = None
        with mock.patch.object(hw, '_vpad_handback', wraps=lambda: {'skipped': 'test'}) as hb, mock.patch.object(hw, 'relaunch') as rl:
            with s.assertRaisesRegex(hw.HwError, 'still in flight'): hw.release(wait=0.3)
            hb.assert_not_called(); rl.assert_not_called()                          # no cold reboot over the upload
        n, cur = hw._top(); s.assertEqual(cur['owner'], 't468')                    # the lease is kept (the bridge's release_job waits the deploy out, ORPHAN_WAIT_S)

    def test_a_deploy_the_log_has_forgotten_still_blocks_the_release_while_the_agent_holds_it(s):
        hw.DEADLINE = time.time() + 0.4
        with s.assertRaises(hw.Pending): hw.ensure_build(TAG)
        hw.DEADLINE = None; s.age_send(hw.DEPLOY_WAIT * hw.TS + 600)               # inflight() lets go 60 s past the wait: the agent's inbox file / busy status still says deploying
        s.assertEqual(hw.inflight('t468', hw.TOKEN), [])
        with mock.patch.object(hw, '_vpad_handback') as hb:
            with s.assertRaisesRegex(hw.HwError, 'still in flight'): hw.release(wait=0.3)
            hb.assert_not_called()

    def test_the_release_goes_ahead_when_the_deploy_has_finished(s):
        hw.DEADLINE = time.time() + 0.4
        with s.assertRaises(hw.Pending): hw.ensure_build(TAG)
        hw.DEADLINE = None; s.finish(s.sent()[0]['id'])
        with mock.patch.object(hw, '_vpad_handback', return_value={'skipped': 'test'}) as hb:
            out = hw.release(wait=0.3)
        s.assertTrue(out['released']); hb.assert_called_once()


class WallSample(Base):
    def test_an_attach_logs_the_wall_from_the_first_send_and_the_pending_line_stops_counting(s):
        hw.DEADLINE = time.time() + 0.4
        with s.assertRaises(hw.Pending): hw.ensure_build(TAG)
        hw.DEADLINE = None; cid = s.sent()[0]['id']; s.age_send(170)
        real_wait = hw.wait_result
        def finish_while_waiting(c, end, *a, **k):                                   # the agent finishes while ensure_build waits on the deploy it attached to: triggered by the
            s.assertEqual(c, cid); threading.Timer(0.2, s.finish, (cid,)).start()    # wait itself (a timer started earlier raced _deploys() reading the inbox file under load)
            return real_wait(c, end, *a, **k)
        with mock.patch.object(hw, '_snap', lambda *a, **k: {'build': TAG}), mock.patch.object(hw, 'wait_result', finish_while_waiting):
            out = hw.ensure_build(TAG)
        s.assertEqual(out['attached'], cid)
        rows = s.rows(); s.assertEqual([r[4] for r in rows], ['pending', 'ok']); s.assertEqual({r[5] for r in rows}, {cid})
        s.assertGreaterEqual(float(rows[1][3]), 170.0)                              # from the first send, not from the attach
        old = os.environ.get('HW_AGENT_DIR'); os.environ['HW_AGENT_DIR'] = str(s.ag); s.addCleanup(lambda: os.environ.pop('HW_AGENT_DIR') if old is None else os.environ.__setitem__('HW_AGENT_DIR', old))
        with (s.ag / 'deploy_wall.tsv').open('a') as f:
            for i in range(4): f.write('2026-12-07T10:00:0%d\tt%d\t3000\t100.0\tok\t\n' % (i, i))
        with mock.patch.object(hw, 'TS', 1.0): sec, why = IJ.deploy_wall_s(hw, TAG)
        s.assertIn('last 5 deploys', why); s.assertGreaterEqual(sec, 170.0)         # 4 + the finished wall: the pending lower bound is not a second sample of it

    def test_a_pending_line_without_a_finish_is_a_sample_at_its_elapsed_time(s):
        old = os.environ.get('HW_AGENT_DIR'); os.environ['HW_AGENT_DIR'] = str(s.ag); s.addCleanup(lambda: os.environ.pop('HW_AGENT_DIR') if old is None else os.environ.__setitem__('HW_AGENT_DIR', old))
        (s.ag / 'deploy_wall.tsv').write_text(''.join('2026-12-07T10:00:0%d\tt%d\t3000\t100.0\tok\tc%d\n' % (i, i, i) for i in range(4)) + '2026-12-07T10:01:00\ttz\t3000\t390.0\tpending\tcx\n')
        with mock.patch.object(hw, 'TS', 1.0): sec, why = IJ.deploy_wall_s(hw, TAG)
        s.assertEqual(sec, 390.0 + hw.DEPLOY_READY_S + hw.READY_VIEW_S); s.assertIn('last 5 deploys', why)
        (s.ag / 'deploy_wall.tsv').write_text(''.join('2026-12-07T10:00:0%d\tt%d\t3000\t100.0\n' % (i, i) for i in range(5)))       # the old 4-column lines still read as ok
        with mock.patch.object(hw, 'TS', 1.0): s.assertEqual(IJ.deploy_wall_s(hw, TAG)[0], 150.0 + hw.DEPLOY_READY_S + hw.READY_VIEW_S)

    def test_a_finished_fresh_deploy_logs_ok_with_its_wall(s):
        def deploy(*a, **k):
            time.sleep(0.05); return {'steps': []}
        with mock.patch.object(hw, 'agent', deploy):
            (s.ag / 'deployed.txt').write_text('2026-12-07T10:00:00 mod/builds/%s.xbe\n' % TAG)
            out = hw.ensure_build(TAG)
        s.assertTrue(out['deployed']); (row,) = s.rows(); s.assertEqual((row[1], row[2], row[4]), (TAG, '3000', 'ok')); s.assertGreaterEqual(float(row[3]), 0.05)


class EnsurePrice(Base):
    """item 3: ensure_build is priced at the health cost when agent/status.json + deployed.txt say the console already runs the tag"""
    def status(s, build, age=1.0, busy=None, in_game=True):
        p = s.ag / 'status.json'
        p.write_text(json.dumps({'in_game': in_game, 'pong_age_s': age, 'busy': busy, 'pong': {'build': build}}))

    def deployed(s, tag): (s.ag / 'deployed.txt').write_text('2026-12-07T10:00:00 mod/builds/%s.xbe\n' % tag)

    def prices(s, text, **kw):
        cmds = [c.split() for c in text.split(' ;; ')]
        return IJ.ensure_prices(hw, cmds, **kw)

    def setUp(s):
        super().setUp(); p = mock.patch.object(hw, 'TS', 1.0); p.start(); s.addCleanup(p.stop)          # the real prices (no mailbox command is sent here)
        old = os.environ.get('HW_AGENT_DIR'); os.environ['HW_AGENT_DIR'] = str(s.ag); s.addCleanup(lambda: os.environ.pop('HW_AGENT_DIR') if old is None else os.environ.__setitem__('HW_AGENT_DIR', old))

    def test_the_running_tag_costs_a_health_check(s):
        s.status(TAG); s.deployed(TAG)
        (p,) = s.prices('ensure_build tag=tz'); s.assertAlmostEqual(p[0], IJ.TYPICAL_S['health'] * IJ.FIT_MARGIN); s.assertIn('already runs tz', p[1])
        (p,) = s.prices('ensure_build tz --require-deployed'); s.assertLess(p[0], 10)

    def test_another_tag_or_an_unpromoted_one_keeps_the_deploy_price(s):
        s.status('other'); s.deployed('other')
        (p,) = s.prices('ensure_build tag=tz'); s.assertEqual(p[0], IJ.deploy_wall_s(hw, TAG)[0])
        s.status(TAG); s.deployed('other')                                          # running, but dev.xbe on D: is another build: require_deployed would deploy
        s.assertLess(s.prices('ensure_build tag=tz')[0][0], 10); s.assertGreater(s.prices('ensure_build tag=tz --require-deployed')[0][0], 100)

    def test_unknown_state_keeps_the_deploy_price(s):
        s.assertGreater(s.prices('ensure_build tag=tz')[0][0], 100)                 # no status.json
        s.status(TAG, age=30); s.assertGreater(s.prices('ensure_build tag=tz')[0][0], 100)               # console not heard
        s.status(TAG, busy={'cmd': 'x_deploy_net_1'}); s.assertGreater(s.prices('ensure_build tag=tz')[0][0], 100)
        s.status(TAG); os.utime(s.ag / 'status.json', (time.time() - 120, time.time() - 120)); s.assertGreater(s.prices('ensure_build tag=tz')[0][0], 100)   # agent stopped
        s.status(TAG); (s.ag / 'inbox' / '1_deploy_net_x.json').write_text('{}'); s.assertGreater(s.prices('ensure_build tag=tz')[0][0], 100)           # a deploy is queued

    def test_the_state_moves_on_through_the_plan(s):
        s.status(TAG); s.deployed(TAG)
        p = s.prices('ensure_build tag=other ;; ensure_build tag=other ;; ensure_build tag=tz')
        s.assertGreater(p[0][0], 100); s.assertLess(p[1][0], 10); s.assertGreater(p[2][0], 100)    # the second is already there after the first, the third is not

    def test_the_plan_total_and_the_report_use_it(s):
        s.status(TAG); s.deployed(TAG)
        rows, run, link, rest = IJ.fit_plan(hw, [c.split() for c in ('ensure_build tag=tz', 'menu_path page4')], None)
        s.assertLess(rows[0][1], 10); out = []
        IJ.fit_report(hw, [['ensure_build', 'tag=tz']], None, 468, out=out.append)
        s.assertTrue(any(x.startswith('ensure_build priced at 4 s: the console already runs tz') for x in out), out)


if __name__ == '__main__':
    unittest.main()
