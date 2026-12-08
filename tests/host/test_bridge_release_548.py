"""#548: while the bridge releases a job's lease (clean_lease -> `hw.py release_job`), jobs/<id>.status.json must still say state 'running', or hw.in_bridge_job
refuses the release and the job ends rc 1 holding the lease. The final state (done / failed, rc, finished, budget) is written once, at the end.
Real Bridge.run_one with a real child process; clean_lease is wrapped (not replaced): it records what hw.in_bridge_job / hw.job_running see on disk at that moment."""
import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import hw, hw_bridge

OK_JOB = "import time\ntime.sleep(0.3)\n"
FAIL_JOB = "import sys\nsys.exit(3)\n"


class Release(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name); self.agent = root / 'agent'; self.mod = root / 'mod'
        (self.mod / 'tools' / 'measure').mkdir(parents=True); (self.agent / 'jobs').mkdir(parents=True)
        (self.agent / 'bridge_token.txt').write_text('tok', encoding='utf-8')
        (self.agent / 'open_tickets.txt').write_text('# written %s\n548\n' % time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime()), encoding='utf-8')
        self.cfg = root / 'console_budget.tsv'; self.cfg.write_text('default\tt261mrpta\n', encoding='utf-8')
        old = (hw.AG, hw.BUDGET_FILE, hw.LEASE, dict(hw._JOBOK))
        def restore():
            hw.AG, hw.BUDGET_FILE, hw.LEASE = old[:3]; hw._JOBOK.clear(); hw._JOBOK.update(old[3])
        self.addCleanup(restore)
        hw.AG = str(self.agent); hw.BUDGET_FILE = str(self.cfg); hw.LEASE = None; hw._JOBOK.clear()
        self.b = hw_bridge.Bridge(self.agent, mod=self.mod)

    def queue_job(self, job, code):
        (self.mod / 'tools' / 'measure' / 'fake_job.py').write_text(code, encoding='utf-8')
        data = dict(owner='tester', script='/'.join(('tools', 'measure', 'fake_job' + '.py')), args=[])
        (self.b.old / (job + '.json')).write_text(json.dumps(data), encoding='utf-8')
        hw_bridge.write(self.b.status_path(job), self.b.queued(job, 'tester'))

    def run_and_watch(self, job, code):
        self.queue_job(job, code); seen = {}; real = self.b.clean_lease
        def watch(j, data, wt, status):
            seen['disk'] = hw_bridge.read(self.b.status_path(j))['state']
            seen['running'] = hw.job_running(j)
            with mock.patch.dict(os.environ, dict(HW_JOB_ID=j, HW_JOB_END='%.3f' % (time.time() + 60))):
                seen['in_bridge_job'] = hw.in_bridge_job()
            return real(j, data, wt, status)
        with mock.patch.object(self.b, 'clean_lease', side_effect=watch):
            self.b.run_one()
        return seen, hw_bridge.read(self.b.status_path(job))

    def test_status_says_running_during_the_release_and_done_after(self):
        seen, st = self.run_and_watch('548-ok', OK_JOB)
        self.assertEqual(seen['disk'], 'running'); self.assertTrue(seen['running']); self.assertTrue(seen['in_bridge_job'], seen)
        self.assertEqual((st['state'], st['rc']), ('done', 0), st)
        self.assertIn('finished', st); self.assertEqual(st['progress']['phase'], 'releasing')

    def test_a_failed_job_is_still_running_during_the_release_and_failed_after(self):
        seen, st = self.run_and_watch('548-bad', FAIL_JOB)
        self.assertEqual(seen['disk'], 'running'); self.assertTrue(seen['in_bridge_job'], seen)
        self.assertEqual((st['state'], st['rc']), ('failed', 3), st)
        self.assertIn('finished', st)


if __name__ == '__main__':
    unittest.main()
