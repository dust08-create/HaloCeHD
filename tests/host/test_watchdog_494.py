"""#494: a held status.json must not starve the watchdog heartbeat; a restarted agent must not launch an unverified upload.
Real tools/watchdog_rule.py and the real tools/xbox_agent.py (isolated agent folder); only os.replace (the OneDrive hold) and the console link are patched."""
import os, sys, tempfile, time, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
import watchdog_rule as W
with mock.patch.dict(os.environ, {'HW_AGENT_DIR': tempfile.mkdtemp(prefix='wd494_'), 'HW_AGENT_PORT': '0'}):
    import xbox_agent as A
import deploy_safety as DS


class Heartbeat(unittest.TestCase):
    def test_held_status_json_for_minutes_does_not_kill_a_healthy_agent(self):
        w = W.Watch(); t0 = 1000.0
        # status.json last replaced at t0; the agent then ticks (heartbeat.txt) every second for 10 minutes while every os.replace is refused
        with mock.patch('os.replace', side_effect=PermissionError(5, 'held')):
            self.assertFalse(A.write_status({'x': 1}))
        for t in range(0, 600):
            age = W.beat_age(t0 + t, t0, t0 + t - 0.5)
            self.assertIsNone(w.decide(float(t), age, {'cmd': 'deploy_net', 'progress': None}), 't=%d' % t)

    def test_hung_agent_still_killed_within_the_same_bound(self):
        w = W.Watch()
        age = W.beat_age(2000.0, 1900.0, 2000.0 - W.HEARTBEAT_S - 1)       # both files old: the status thread is dead
        self.assertIn('no heartbeat', w.decide(0.0, age, None))
        self.assertIsNone(w.decide(0.0, W.beat_age(2000.0, 1900.0, 2000.0 - W.HEARTBEAT_S + 5), None))
    def test_missing_files_are_a_starting_agent(self):
        self.assertEqual(W.beat_age(5.0, None, None), 0.0)

    def test_real_write_heartbeat_moves_when_replace_is_refused(self):
        with mock.patch('os.replace', side_effect=PermissionError(5, 'held')):
            self.assertTrue(A.write_heartbeat()); m1 = os.path.getmtime(A.HEARTBEAT)
            time.sleep(0.05); self.assertTrue(A.write_heartbeat())
        self.assertGreaterEqual(os.path.getmtime(A.HEARTBEAT), m1)
    def test_heartbeat_open_refused_falls_back_to_utime(self):
        A.write_heartbeat(); os.utime(A.HEARTBEAT, (1.0, 1.0))
        real = open
        def deny(f, *a, **k):
            if str(f) == A.HEARTBEAT: raise PermissionError(5, 'held')
            return real(f, *a, **k)
        with mock.patch('builtins.open', deny): self.assertTrue(A.write_heartbeat())
        self.assertGreater(os.path.getmtime(A.HEARTBEAT), 100.0)


class LaunchGuard(unittest.TestCase):
    def setUp(self):
        try: os.remove(A.UPSTATE)
        except OSError: pass
        self.sent = []
        import queue
        class Net:                                              # the console link: the only thing replaced
            upq = queue.Queue()
            send = staticmethod(self.sent.append)
            online = staticmethod(lambda *a: False)
        self.net = Net
        self.p = [mock.patch.object(A, 'need_console'), mock.patch.object(A, 'NET', Net)]
        for p in self.p: p.start()
        self.addCleanup(lambda: [p.stop() for p in self.p])

    def test_interrupted_upload_is_never_launched_after_a_restart(self):
        A.set_upload_state('dev.xbe', 0xABCD1234, False)               # the upload began; the agent died before verify_upload passed
        with self.assertRaises(DS.Unsafe) as c: A.c_launch_net({'name': 'dev.xbe'})
        self.assertIn('never verified', str(c.exception)); self.assertEqual(self.sent, [])

    def test_verified_upload_and_untracked_names_launch(self):
        A.set_upload_state('dev.xbe', 1, False); A.set_upload_state('dev.xbe', 1, True)
        A.c_launch_net({'name': 'dev.xbe'}); A.c_launch_net({'name': 'good.xbe'})
        self.assertEqual(len(self.sent), 2)

    def test_real_upload_marks_unverified_before_the_first_byte(self):
        f = os.path.join(A.AG, 'img.bin'); open(f, 'wb').close()
        seen = []
        def first_send(m):
            seen.append(A.upload_state().get('dev.xbe')); raise RuntimeError('link down')       # the console never answers
        with mock.patch.object(self.net, 'send', staticmethod(first_send)):
            with self.assertRaises(RuntimeError): A.upload(f, 'dev.xbe')
        self.assertFalse(seen[0]['verified'])
        self.assertIn('never verified', A.launch_problem('dev.xbe'))


if __name__ == '__main__': unittest.main()
