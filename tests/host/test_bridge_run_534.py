"""#534 (#526 follow-up): hw_bridge.write leaves no .tmp when the replace fails, and Bridge.run_one end to end with real child processes.
Real tools/hw_bridge.py run_one / wait_live / publish_progress / kill_tree / clean_lease and the real hw ledger (hw_log.jsonl) in a temp agent dir, no lease, no console;
only the job script is a tiny python file that writes its progress file (or overruns)."""
import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import hw, hw_bridge

OK_JOB = """import json, os, time
jobs = os.path.join(os.environ['HW_AGENT_DIR'], 'jobs'); job = os.environ['HW_JOB_ID']
with open(os.path.join(jobs, job + '.progress.json'), 'w') as f: json.dump(dict(step=2, n=3, command='fake step', eta_s=1.0, used_s=0.5), f)
time.sleep(0.8)
"""
SLOW_JOB = "import time\ntime.sleep(60)\n"


class Write(unittest.TestCase):
    def test_a_failed_replace_leaves_no_tmp_and_reraises(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'status.json'; hw_bridge.write(p, dict(a=1))
            with mock.patch.object(hw_bridge.os, 'replace', side_effect=PermissionError('held by a reader')):
                with self.assertRaises(PermissionError): hw_bridge.write(p, dict(a=2))
            self.assertEqual(sorted(x.name for x in Path(d).iterdir()), ['status.json']); self.assertEqual(hw_bridge.read(p), dict(a=1))
            with self.assertRaises(TypeError): hw_bridge.write(p, dict(a=object()))                  # a dump that fails midway
            self.assertEqual(sorted(x.name for x in Path(d).iterdir()), ['status.json']); self.assertEqual(hw_bridge.read(p), dict(a=1))


class RunOne(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name); self.agent = root / 'agent'; self.mod = root / 'mod'
        (self.mod / 'tools' / 'measure').mkdir(parents=True); (self.agent / 'jobs').mkdir(parents=True)
        (self.agent / 'bridge_token.txt').write_text('tok', encoding='utf-8')
        (self.agent / 'open_tickets.txt').write_text('# written %s\n534\n' % time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime()), encoding='utf-8')
        self.cfg = root / 'console_budget.tsv'; self.cfg.write_text('default\tt261mrpta\n', encoding='utf-8')
        old = (hw.AG, hw.BUDGET_FILE, hw.LEASE, hw_bridge.PROGRESS_POLL_S)
        self.addCleanup(lambda: (setattr(hw, 'AG', old[0]), setattr(hw, 'BUDGET_FILE', old[1]), setattr(hw, 'LEASE', old[2]), setattr(hw_bridge, 'PROGRESS_POLL_S', old[3])))
        hw.AG = str(self.agent); hw.BUDGET_FILE = str(self.cfg); hw.LEASE = None; hw_bridge.PROGRESS_POLL_S = 0.2
        self.b = hw_bridge.Bridge(self.agent, mod=self.mod)

    def ledger(self, used_s):
        lines = [json.dumps(dict(ts=1e9, kind='job', cmd='start', args=dict(job='534-old', ticket=534, cap=1800))),
                 json.dumps(dict(ts=1e9 + used_s, kind='job', cmd='end', args=dict(job='534-old', ticket=534), seconds=used_s))]
        (self.agent / 'hw_log.jsonl').write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def queue_job(self, job, code):
        (self.mod / 'tools' / 'measure' / 'fake_job.py').write_text(code, encoding='utf-8')
        data = dict(owner='tester', script='/'.join(('tools', 'measure', 'fake_job' + '.py')), args=[])
        (self.b.old / (job + '.json')).write_text(json.dumps(data), encoding='utf-8')
        hw_bridge.write(self.b.status_path(job), self.b.queued(job, 'tester'))

    def leftovers(self):
        return sorted(x.name for x in (self.agent / 'jobs').iterdir() if x.name.endswith('.tmp') or x.name.endswith('.progress.json'))

    def test_a_job_that_finishes_shows_progress_releasing_and_the_ledger_figure(self):
        self.ledger(100.0); self.queue_job('534-ok', OK_JOB)
        self.b.run_one()
        st = hw_bridge.read(self.b.status_path('534-ok'))
        self.assertEqual((st['state'], st['rc']), ('done', 0), st)
        self.assertEqual(st['progress']['phase'], 'releasing'); self.assertEqual((st['progress']['step'], st['progress']['command']), (2, 'fake step'))   # merged from the job's file
        b = st['budget']; self.assertEqual(b['used_before_s'], 100.0); self.assertGreater(b['job_s'], 0.5)
        self.assertEqual(b['used_s'], round(hw.budget_used(534), 1)); self.assertGreater(b['used_s'], 100.0)             # the finish overwrote the live figure with the ledger's
        self.assertEqual(self.leftovers(), [])

    def test_a_job_over_its_cap_is_killed_by_wait_live_with_the_same_error(self):
        self.ledger(1795.0); self.queue_job('534-slow', SLOW_JOB)                                                         # cap = 1800 - 1795 = 5 s
        t0 = time.monotonic(); self.b.run_one(); took = time.monotonic() - t0
        st = hw_bridge.read(self.b.status_path('534-slow'))
        self.assertEqual((st['state'], st['rc']), ('failed', None), st)
        self.assertTrue(st['error'].startswith('stopped at the ticket budget (5 s of #534), with every process it started; the next job waits for hw inflight / queue to clear'), st['error'])
        self.assertLess(took, 30.0); self.assertIsNotNone(self.b.hold)
        self.assertEqual(st['progress']['phase'], 'releasing')                                                            # published even for a killed job (no job file: phase only)
        self.assertEqual(self.leftovers(), [])


if __name__ == '__main__':
    unittest.main()
