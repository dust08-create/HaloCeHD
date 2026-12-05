#!/usr/bin/env python3
"""D-proc-113 (#346): the per-suite wall of tests/run_all.py, on real subprocesses. run_all.loop() runs fake suite rows (python -c sleep)
through the real CPU slot pool, the real timer and the real process-group kill: a suite that sleeps past 2 x its est is killed and FAILs
with "over its wall: N s > 2 x est", one under it passes, and the slot wait is not part of the suite's wall (a job queued behind a busy
slot is not killed for waiting). WALL_FLOOR is set to 0 so a tiny est can be tested in seconds (the floor itself is checked too)."""
import os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'tools'))
import run_all


def sleeper(name, est, secs, verdict='rc'):
    return dict(name=name, flavour='-', est=est, skip=None, verdict=verdict,
                cmd=[sys.executable, '-c', 'import time; print("start"); time.sleep(%s); print("done")' % secs])


class Args:
    timeout = 1200.0
    known_data = None
    j = 4


class Walls(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='walls-')
        self.saved = dict(os.environ)
        os.environ['CPU_SLOTS_DIR'] = os.path.join(self.d, 'slots'); os.environ['CPU_SLOTS_N'] = '2'
        os.environ.pop('CPU_SLOTS_HELD', None)
        self.floor = run_all.WALL_FLOOR; run_all.WALL_FLOOR = 0.0

    def tearDown(self):
        run_all.WALL_FLOOR = self.floor
        os.environ.clear(); os.environ.update(self.saved)

    def run_jobs(self, jobs, j=4):
        a = Args(); a.j = j
        t0 = time.time()
        run_all.loop(list(jobs), [], self.d, a)
        return time.time() - t0

    def test_over_and_under(self):
        over, under = sleeper('slow', 1, 30), sleeper('ok', 3, 0.3)
        t = self.run_jobs([over, under])
        self.assertLess(t, 10, 'the 30 s sleeper was killed at 2 x est 1 s')
        self.assertEqual(over['result'], 'FAIL')
        self.assertRegex(over['why'], r'over its wall: \d+ s > 2 x est 1 s')
        self.assertEqual(under['result'], 'PASS', under['why'])
        self.assertIn('over its wall', open(over['log']).read())
        self.assertEqual(over['p'].poll(), -9, 'killed, not exited')

    def test_slot_wait_not_in_wall(self):
        # pool of 2, three jobs of 1.2 s with est 1 (wall 2 s): the third queues ~1.2 s for a slot, then runs 1.2 s. Counting the queue it
        # would be 2.4 s > 2 s and die; counted from the slot it passes.
        jobs = [sleeper('a%d' % i, 1, 1.2) for i in range(3)]
        self.run_jobs(jobs, j=3)
        for j in jobs: self.assertEqual(j['result'], 'PASS', (j['name'], j['why']))

    def test_floor_and_no_est(self):
        run_all.WALL_FLOOR = 30.0
        j = sleeper('fast', 1, 2.5)                 # 2 x est = 2 s, under the 30 s floor: not killed
        self.assertEqual(run_all.suite_wall(j), 30.0)
        self.assertEqual(run_all.suite_wall(dict(est=0)), 0.0)
        self.run_jobs([j]); self.assertEqual(j['result'], 'PASS', j['why'])

    def test_touched_total_over_600(self):
        # the report of a --touched run: a begin time 700 s ago FAILs (exit 1, line names the wall), 5 s ago passes
        import argparse
        for ago, rc, text in ((700, 1, 'FAIL, over the --touched wall'), (5, 0, '<= 600 s')):
            r = subprocess.run([sys.executable, '-c', (
                'import sys, time; sys.path.insert(0, %r); import run_all, argparse\n'
                'a = argparse.Namespace(tier="full", j=4, known=None, write_known=None, touched="origin/main", t_begin=time.time() - %d, slot_wait=0)\n'
                'run_all.report([dict(name="x", flavour="-", skip=None, result="PASS", why="", secs=1.0)], time.time(), %r, a, write=False)\n'
                % (str(ROOT / 'tests'), ago, self.d))], capture_output=True, text=True)
            self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
            self.assertIn(text, r.stdout)


if __name__ == '__main__':
    unittest.main()
