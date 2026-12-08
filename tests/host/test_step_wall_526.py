"""#526 (#487 S1, folds in #482): per-step wall rows, the live progress file and its merge into status.json, and the ranked phase table.
Real tools/measure/phase_table.py (StepLog, the table) and the real tools/hw_bridge.py Bridge.publish_progress / wait_live / write (a temp agent dir, a real child
process for the wait); only the job's clock is a fake counter so the walls are exact."""
import json, os, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
import hw_bridge
import phase_table as PT


class Clock:
    def __init__(self): self.t = 100.0
    def __call__(self): return self.t
    def adv(self, s): self.t += s


def make_log(agent, cmds, price=None, ticket=526):
    os.makedirs(os.path.join(agent, 'jobs'), exist_ok=True)
    clk = Clock()
    return PT.StepLog(agent, '526-x', ticket, cmds, price=price, clock=clk, wall=lambda: 1796700000.0 + clk.t), clk


class Rows(unittest.TestCase):
    def test_row_format(self):
        row = PT.step_row('526-x', 526, 3, 'to_game', 'abcd1234', 0, 61.234, 1796700000.0)
        self.assertEqual(row, '526-x\t526\t3\tto_game\tabcd1234\t0\t61.2\t2026-12-08T03:20:00')
        r = PT.parse_row(row + '\n')
        self.assertEqual((r['job'], r['ticket'], r['step'], r['word'], r['rc'], r['wall']), ('526-x', '526', 3, 'to_game', '0', 61.2))
        self.assertIsNone(PT.parse_row('too\tshort')); self.assertIsNone(PT.parse_row('a\tb\tx\tw\td\t0\t1.0\tt'))
        self.assertEqual(PT.step_row('hk-1', None, 1, 'health', 'd', None, 0.04, 0.0).split('\t')[1:2] + [PT.step_row('hk-1', None, 1, 'health', 'd', None, 0.04, 0.0).split('\t')[5]], ['', ''])

    def test_digest_hides_values_and_differs(self):
        self.assertEqual(len(PT.args_digest(['poke', 'addr=x', 'hex=01'])), 8)
        self.assertNotEqual(PT.args_digest(['poke', 'hex=01']), PT.args_digest(['poke', 'hex=02']))
        self.assertNotIn('hex=01', PT.args_digest(['poke', 'hex=01']))

    def test_step_walls_sum_to_the_job_wall_within_2_percent(self):
        with tempfile.TemporaryDirectory() as ag:
            cmds = [['ensure_build', 'tag=t1'], ['scene-load', 'battle1'], ['sleep', '5'], ['screenshot'], ['peek', 'addr=a']]
            sl, clk = make_log(ag, cmds)
            walls = [118.4, 71.3, 5.0, 4.1, 1.2]
            for i, (c, w) in enumerate(zip(cmds, walls), 1):
                sl.begin(i, c); clk.adv(w); got = sl.end(0); self.assertAlmostEqual(got, w)
                clk.adv(0.01)                                         # the loop's own overhead between steps
            sl.begin_extra(6, 'release', 'release'); clk.adv(300.0); sl.end(0)
            rows = PT.rows_from_tsv(os.path.join(ag, 'step_wall.tsv'))
            self.assertEqual([r['step'] for r in rows], [1, 2, 3, 4, 5, 6])
            self.assertEqual(rows[-1]['word'], 'release')
            job_wall = clk() - sl.t_job
            self.assertLess(abs(sum(r['wall'] for r in rows) - job_wall) / job_wall, 0.02)

    def test_a_row_that_cannot_be_written_never_raises_into_the_job(self):
        sl, clk = make_log(tempfile.gettempdir() + os.sep + 'no_such_agent_526' + os.sep + 'deeper', [['health']])
        sl.begin(1, ['health']); clk.adv(1); sl.end(0)                # no directory: the row and the progress are dropped, the job goes on


class Progress(unittest.TestCase):
    def test_progress_has_step_command_eta_and_used_s(self):
        with tempfile.TemporaryDirectory() as ag:
            cmds = [['ensure_build', 'tag=t1'], ['sleep', '20'], ['health']]
            prices = {'ensure_build': 150.0, 'sleep': 20.0, 'health': 4.0}
            sl, clk = make_log(ag, cmds, price=lambda c: prices[c[0]])
            sl.begin(1, cmds[0]); clk.adv(50)
            doc = sl.progress('commands', 1, 'ensure_build tag=t1', sl.eta(1))
            self.assertEqual((doc['step'], doc['n'], doc['used_s'], doc['eta_s']), (1, 3, 50.0, 124.0))      # 150 - 50 run + 20 + 4
            with open(os.path.join(ag, 'jobs', '526-x.progress.json'), encoding='utf-8') as f: on_disk = json.load(f)
            self.assertEqual(on_disk, doc)
            self.assertIsNone(make_log(ag, cmds, price=lambda c: 1 / 0)[0].eta(1))                         # an unpriced command: no ETA, no guess


class Merge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.agent = Path(self.tmp.name)
        (self.agent / 'bridge_token.txt').write_text('tok', encoding='utf-8')
        self.b = hw_bridge.Bridge(self.agent, mod=self.agent)
        self.budget = dict(ticket=526, cap_s=900, used_s=100.0); self.status = dict(id='526-x', state='running', started=hw_bridge.now(), budget=self.budget)
        hw_bridge.write(self.b.status_path('526-x'), self.status)

    def tearDown(self):
        self.tmp.cleanup()

    def stat(self): return hw_bridge.read(self.b.status_path('526-x'))

    def test_merge_shows_progress_and_live_used_s(self):
        (self.agent / 'jobs' / '526-x.progress.json').write_text(json.dumps(dict(step=2, n=5, command='to_game c40', eta_s=70.0, used_s=30.0)), encoding='utf-8')
        self.b.publish_progress('526-x', self.status, self.budget, time.monotonic() - 42.0)
        st = self.stat()
        self.assertEqual((st['progress']['step'], st['progress']['n'], st['progress']['command']), (2, 5, 'to_game c40'))
        self.assertAlmostEqual(st['budget']['used_s'], 142.0, delta=1.0)                                     # the ticket's 100 s at the start + 42 s of this job
        self.assertEqual(st['budget']['used_before_s'], 100.0); self.assertEqual(self.budget['used_s'], 100.0)   # the start figure is untouched for the finish

    def test_a_torn_progress_file_leaves_status_json_valid_and_unchanged(self):
        (self.agent / 'jobs' / '526-x.progress.json').write_text('{"step": 2, "n"', encoding='utf-8')       # a partial write
        self.b.publish_progress('526-x', self.status, self.budget, time.monotonic())
        st = self.stat(); self.assertEqual(st['state'], 'running'); self.assertNotIn('progress', st)
        self.b.publish_progress('526-x', self.status, self.budget, time.monotonic())               # no file at all
        os.remove(self.agent / 'jobs' / '526-x.progress.json'); self.b.publish_progress('526-x', self.status, self.budget, time.monotonic())
        self.assertEqual(self.stat()['state'], 'running')

    def test_readers_never_see_a_partial_status_json_while_it_is_rewritten(self):
        stop = threading.Event(); bad = []
        def reader():
            while not stop.is_set():
                try: hw_bridge.read(self.b.status_path('526-x'))
                except ValueError as e: bad.append(e)
                except OSError: pass                              # (a Windows replace may refuse a reader for a moment: not a torn file)
        th = threading.Thread(target=reader); th.start()
        try:
            for i in range(300):
                self.status['progress'] = dict(step=i, pad='x' * 5000)
                try: hw_bridge.write(self.b.status_path('526-x'), self.status)
                except PermissionError: pass                      # Windows refuses a replace while a reader has the file open: publish_progress logs and skips that tick
        finally:
            stop.set(); th.join()
        self.assertEqual(bad, [])
        hw_bridge.write(self.b.status_path('526-x'), self.status); self.assertEqual(self.stat()['state'], 'running')

    def test_releasing_phase_after_the_commands(self):
        (self.agent / 'jobs' / '526-x.progress.json').write_text(json.dumps(dict(step=5, n=5, phase='done')), encoding='utf-8')
        self.b.publish_progress('526-x', self.status, self.budget, time.monotonic(), phase='releasing')
        self.assertEqual(self.stat()['progress']['phase'], 'releasing')

    def test_wait_live_publishes_between_slices_and_times_out_at_the_cap(self):
        (self.agent / 'jobs' / '526-x.progress.json').write_text(json.dumps(dict(step=1, n=1, command='sleep 3')), encoding='utf-8')
        old = hw_bridge.PROGRESS_POLL_S; hw_bridge.PROGRESS_POLL_S = 0.2
        try:
            p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
            try:
                t0 = time.monotonic()
                with self.assertRaises(subprocess.TimeoutExpired): self.b.wait_live(p, '526-x', self.status, self.budget, t0, 1.0)
                self.assertGreater(time.monotonic() - t0, 0.9); self.assertIsNone(p.poll())          # it gave up at the cap with the child (sleeping 30 s) still running, not by waiting it out
                self.assertEqual(self.stat()['progress']['command'], 'sleep 3')                               # merged while the job ran
            finally:
                p.kill(); p.wait()
            q = subprocess.Popen([sys.executable, '-c', 'pass'])
            self.assertEqual(self.b.wait_live(q, '526-x', self.status, self.budget, time.monotonic(), 30.0), 0)
        finally:
            hw_bridge.PROGRESS_POLL_S = old


class Table(unittest.TestCase):
    def fixture(self, ag):
        rows = [('526-a', 1, 'ensure_build', 120.0), ('526-a', 2, 'scene-load', 80.0), ('526-a', 3, 'sleep', 5.0), ('526-a', 4, 'screenshot', 4.0), ('526-a', 5, 'peek', 1.0), ('526-a', 6, 'weird', 2.0), ('526-a', 7, 'release', 300.0),
                ('526-b', 1, 'health', 3.0), ('526-b', 2, 'release', 100.0)]
        with open(os.path.join(ag, 'step_wall.tsv'), 'w', encoding='utf-8', newline='\n') as f:
            for j, i, w, s in rows: f.write(PT.step_row(j, 526, i, w, 'd', 0, s, 1796700000.0) + '\n')
            f.write('garbage line\n')

    def test_ranked_phases(self):
        with tempfile.TemporaryDirectory() as ag:
            self.fixture(ag)
            ranked, total = PT.phase_table(PT.rows_from_tsv(os.path.join(ag, 'step_wall.tsv')))
            self.assertEqual([(p, round(s, 1)) for p, s, _, _ in ranked],
                             [('release', 400.0), ('deploy', 120.0), ('level load', 80.0), ('sleep', 5.0), ('screenshot', 4.0), ('game work', 4.0), ('other', 2.0)])
            self.assertAlmostEqual(total, 615.0)

    def test_job_bound_and_cli(self):
        with tempfile.TemporaryDirectory() as ag:
            self.fixture(ag)
            self.assertEqual(len(PT.rows_from_tsv(os.path.join(ag, 'step_wall.tsv'), jobs={'526-b'})), 2)
            p = subprocess.run([sys.executable, str(ROOT / 'tools' / 'measure' / 'phase_table.py'), '--agent', ag, '--job', '526-a'], capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn('7 steps', p.stdout); self.assertIn('release', p.stdout.splitlines()[2])
            p = subprocess.run([sys.executable, str(ROOT / 'tools' / 'measure' / 'phase_table.py'), '--agent', ag, '--job', 'nope'], capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 1)

    def test_legacy_rows_from_a_log_slice(self):
        class FakeHw:
            @staticmethod
            def job_log(job, limit=0, path=None):
                return dict(found=True, start_utc='2026-12-07T10:00:00.000Z', end_utc='2026-12-07T10:05:00.000Z', lines=[
                    dict(kind='send', cmd='ensure_build', utc='2026-12-07T10:00:05.000Z'), dict(kind='result', cmd='ensure_build', utc='2026-12-07T10:02:05.000Z'),
                    dict(kind='send', cmd='peek', utc='2026-12-07T10:02:06.000Z'), dict(kind='result', cmd='peek', utc='2026-12-07T10:02:07.500Z')])
        rows = PT.rows_from_log(['old-1'], hw=FakeHw)
        ranked, total = PT.phase_table(rows)
        self.assertAlmostEqual(total, 300.0, places=1)                       # the job's wall: pairs + the gap as `other`
        self.assertEqual(dict((p, s) for p, s, _, _ in ranked)["deploy"], 120.0)


if __name__ == '__main__':
    unittest.main()
