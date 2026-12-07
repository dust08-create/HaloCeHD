"""#444: the supervisor lock must not trust a reused pid and must be owned. Wall-clock independent: now, alive, sleep injected."""
import os, re, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
import sup_lock

class Clock:
    def __init__(self, t): self.t = t
    def __call__(self): return self.t

class SupLock(unittest.TestCase):
    def setUp(self): self.p = os.path.join(tempfile.mkdtemp(), 'supervisor.lock')
    def rd(self):
        with open(self.p) as f: return f.read()
    def mk(self, pid, mtime, token='aaaa'):
        with open(self.p, 'w') as f: f.write('%s %s' % (pid, token))
        os.utime(self.p, (mtime, mtime))
    def test_live_pid_stale_heartbeat_not_held(self):         # pid reused by csrss: alive, but nobody touches the lock
        self.mk(1200, 1000.0)
        self.assertFalse(sup_lock.lock_held(self.p, now=1000.0 + sup_lock.STALE_S + 1, alive=lambda pid: True))
    def test_live_pid_fresh_heartbeat_blocks(self):
        self.mk(1200, 1000.0)
        self.assertTrue(sup_lock.lock_held(self.p, now=1005.0, alive=lambda pid: True))
        self.assertFalse(sup_lock.acquire(self.p, 'bbbb', now=Clock(1005.0), alive=lambda pid: True, sleep=lambda s: self.fail('slept')))
    def test_bad_locks_not_held(self):
        for body in ('', 'x', '0 tok', '-5 tok'):
            with open(self.p, 'w') as f: f.write(body)
            self.assertFalse(sup_lock.lock_held(self.p, alive=lambda pid: True), body)
    def test_dead_pid_taken_over_at_once(self):
        self.mk(1200, 1000.0); logs = []
        self.assertTrue(sup_lock.acquire(self.p, 'bbbb', now=Clock(1001.0), alive=lambda pid: False, sleep=lambda s: self.fail('slept'), log=lambda *a: logs.append(a), pid=77))
        self.assertEqual(self.rd(), '77 bbbb'); self.assertTrue(any(a[0] == 'stale lock' for a in logs))
    def test_takeover_waits_for_second_stale_check(self):
        self.mk(1200, 1000.0); slept = []
        self.assertTrue(sup_lock.acquire(self.p, 'bbbb', now=Clock(5000.0), alive=lambda pid: True, sleep=slept.append, pid=77))
        self.assertEqual(slept, [sup_lock.RECHECK_S]); self.assertEqual(self.rd(), '77 bbbb')
    def test_takeover_aborts_if_old_holder_beats_during_recheck(self):
        self.mk(1200, 1000.0)
        def sleep(s): os.utime(self.p, (4990.0, 4990.0))        # the old supervisor was only slow: it beats during our wait
        self.assertFalse(sup_lock.acquire(self.p, 'bbbb', now=Clock(5000.0), alive=lambda pid: True, sleep=sleep, pid=77))
        self.assertEqual(self.rd(), '1200 aaaa')
    def test_takeover_aborts_if_lock_replaced_during_recheck(self):
        self.mk(1200, 1000.0)
        def sleep(s): self.mk(1300, 4000.0, 'cccc')             # a third supervisor took the lock first
        self.assertFalse(sup_lock.acquire(self.p, 'bbbb', now=Clock(5000.0), alive=lambda pid: True, sleep=sleep, pid=77))
    def test_write_is_atomic_no_leftover_tmp(self):
        sup_lock.write_lock(self.p, 'tok1', pid=5)
        self.assertEqual(os.listdir(os.path.dirname(self.p)), ['supervisor.lock'])
    def test_exit_path_keeps_foreign_lock(self):
        self.mk(1300, 1000.0, 'cccc')
        self.assertFalse(sup_lock.release(self.p, 'aaaa')); self.assertEqual(self.rd(), '1300 cccc')
    def test_exit_path_removes_own_lock(self):
        sup_lock.write_lock(self.p, 'aaaa', pid=5)
        self.assertTrue(sup_lock.release(self.p, 'aaaa')); self.assertFalse(os.path.exists(self.p))
    def test_heartbeat_foreign_lock_is_lost(self):
        sup_lock.write_lock(self.p, 'aaaa', pid=5); c = Clock(100.0); logs = []
        b = sup_lock.Beat(self.p, 'aaaa', now=c, log=lambda *a: logs.append(a))
        c.t = 100.0 + 1; self.assertIsNone(b.tick())             # inside the 15 s period: no file access
        self.mk(1300, 1000.0, 'cccc'); c.t = 100.0 + sup_lock.BEAT_S
        self.assertEqual(b.tick(), 'lost'); self.assertEqual(logs, [('lost lock',)])
        self.assertEqual(self.rd(), '1300 cccc')        # never touched or removed
    def test_heartbeat_refreshes_own_lock_every_15s_only(self):
        sup_lock.write_lock(self.p, 'aaaa', pid=5); os.utime(self.p, (1000.0, 1000.0)); c = Clock(100.0)
        b = sup_lock.Beat(self.p, 'aaaa', now=c)
        c.t = 110.0; b.tick(); self.assertEqual(os.path.getmtime(self.p), 1000.0)
        c.t = 115.0; self.assertEqual(b.tick(), 'ok'); self.assertGreater(os.path.getmtime(self.p), 1000.0)
    def test_heartbeat_logs_after_three_failures(self):
        sup_lock.write_lock(self.p, 'aaaa', pid=5); c = Clock(0.0); logs = []
        b = sup_lock.Beat(self.p, 'aaaa', now=c, log=lambda *a: logs.append(a))
        real = os.utime
        def bad(*a, **k): raise OSError('locked')
        os.utime = bad
        try:
            for i in range(1, 5): c.t = i * 15.0; b.tick()
        finally: os.utime = real
        self.assertEqual(len(logs), 1)

class Wiring(unittest.TestCase):
    """The supervisor script must use these paths (it is a top-level script, so check its source)."""
    with open(os.path.join(HERE, '..', '..', 'tools', 'agent_supervisor.pyw')) as _f: src = _f.read()
    def test_exit_uses_ownership_release(self):
        self.assertIn('sup_lock.release(LOCK, TOKEN)', self.src); self.assertNotIn('os.remove(LOCK)', self.src)
    def test_heartbeat_wired_with_lost_exit(self):
        self.assertIn("beat.tick() == 'lost'", self.src); self.assertIn('sup_lock.acquire(LOCK, TOKEN', self.src)
        self.assertNotIn('time.sleep(1)\n    rc', self.src)
if __name__ == '__main__': unittest.main()
