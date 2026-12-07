"""#444: the supervisor lock must not trust a reused pid. Wall-clock independent: now and alive are injected."""
import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'tools'))
import sup_lock

class SupLock(unittest.TestCase):
    def mk(self, pid, mtime):
        d = tempfile.mkdtemp(); p = os.path.join(d, 'supervisor.lock')
        with open(p, 'w') as f: f.write(str(pid))
        os.utime(p, (mtime, mtime)); return p
    def test_live_pid_stale_heartbeat_starts(self):          # pid reused by csrss: alive, but nobody touches the lock
        p = self.mk(1200, 1000.0)
        self.assertFalse(sup_lock.lock_held(p, now=1000.0 + sup_lock.STALE_S + 1, alive=lambda pid: True))
    def test_live_pid_fresh_heartbeat_blocks(self):
        p = self.mk(1200, 1000.0)
        self.assertTrue(sup_lock.lock_held(p, now=1000.0 + 5, alive=lambda pid: True))
    def test_dead_pid_starts(self):
        p = self.mk(1200, 1000.0)
        self.assertFalse(sup_lock.lock_held(p, now=1001.0, alive=lambda pid: False))
    def test_garbage_lock_starts(self):
        p = self.mk('x', 1000.0)
        self.assertFalse(sup_lock.lock_held(p, now=1001.0, alive=lambda pid: True))
    def test_heartbeat_refreshes(self):
        p = self.mk(os.getpid(), 1000.0); sup_lock.heartbeat(p)
        self.assertTrue(sup_lock.lock_held(p))                # real clock, real tasklist, own pid
if __name__ == '__main__': unittest.main()
