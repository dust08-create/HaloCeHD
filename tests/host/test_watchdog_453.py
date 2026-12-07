"""#453: the supervisor watchdog must not kill a slow transfer that still makes progress, but must kill a hung or stuck agent.
Runs the decision function with injected time; no processes."""
import os, sys, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
import watchdog_rule as W

class Watchdog(unittest.TestCase):
    def test_slow_transfer_with_progress_not_killed(self):       # 120 s get, heartbeat fresh every second, counter bumped every 5 s
        w = W.Watch()
        for t in range(0, 121):
            busy = {'cmd': 'get1', 'progress': t // 5}
            self.assertIsNone(w.decide(float(t), 0.5, busy), 't=%d' % t)

    def test_hang_no_heartbeat_killed(self):
        w = W.Watch()
        why = w.decide(1000.0, W.HEARTBEAT_S + 2, {'cmd': 'put7', 'progress': 3})
        self.assertIsNotNone(why); self.assertIn('put7', why)
        self.assertIn('no heartbeat', w.decide(1000.0, 100.0, None))

    def test_heartbeat_but_no_progress_killed(self):
        w = W.Watch(); busy = {'cmd': 'get2', 'progress': 27}
        self.assertIsNone(w.decide(0.0, 0.5, busy))
        self.assertIsNone(w.decide(W.PROGRESS_S - 1, 0.5, busy))
        why = w.decide(W.PROGRESS_S + 1, 0.5, busy)
        self.assertIsNotNone(why); self.assertIn('get2', why)

    def test_command_without_progress_report_only_heartbeat(self):   # a sweep never bumps: no invented time limit
        w = W.Watch(); busy = {'cmd': 'sweep', 'progress': None}
        for t in (0.0, 500.0, 5000.0): self.assertIsNone(w.decide(t, 0.5, busy))

    def test_idle_and_new_command_reset(self):
        w = W.Watch(); busy = {'cmd': 'a', 'progress': 1}
        w.decide(0.0, 0.5, busy)
        self.assertIsNone(w.decide(500.0, 0.5, {'cmd': None, 'progress': None}))    # idle: timer cleared
        self.assertIsNone(w.decide(501.0, 0.5, busy))                              # same counter, new command run: starts fresh
        self.assertIsNone(w.decide(600.0, 0.5, busy))

if __name__ == '__main__': unittest.main()
