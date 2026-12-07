"""sup_lock.py - supervisor lock with ownership and heartbeat (#444). The lock file holds "pid token" (token = random, unique per
supervisor run); its mtime is the heartbeat. A lock is held only when it parses, its pid is alive AND the heartbeat is younger than
STALE_S, so a pid reused by another process (csrss.exe once blocked the minute task for 22 h) is a stale lock. Writes are atomic
(temp file + os.replace); only the owner token may remove or refresh the lock; a supervisor that finds a foreign token exits."""
import os, subprocess, time, uuid
STALE_S = 180            # heartbeat older than this = stale
BEAT_S = 15              # heartbeat period (the folder is OneDrive-synced)
RECHECK_S = 30           # a stale lock with a live pid is re-checked this much later before takeover
def new_token(): return uuid.uuid4().hex
def pid_alive(pid):
    try:
        out = subprocess.run(['tasklist', '/FI', 'PID eq %d' % pid, '/NH'], capture_output=True, text=True, creationflags=0x08000000).stdout
        return str(pid) in out
    except Exception: return False
def read_lock(path):
    """(pid, token, mtime) or None when missing, unparsable or pid <= 0."""
    try:
        with open(path) as f: parts = f.read().split()
        pid = int(parts[0]); mt = os.path.getmtime(path)
    except (OSError, ValueError, IndexError): return None
    if pid <= 0: return None
    return pid, (parts[1] if len(parts) > 1 else ''), mt
def _now(now): return time.time() if now is None else now
def lock_held(path, now=None, alive=pid_alive):
    """True if `path` is a live supervisor's lock. now/alive are injectable for tests."""
    r = read_lock(path)
    if r is None or _now(now) - r[2] > STALE_S: return False
    return alive(r[0])
def write_lock(path, token, pid=None):
    """Atomic: temp file in the same folder, then os.replace (no empty-file window)."""
    tmp = '%s.%s.tmp' % (path, token[:8])
    with open(tmp, 'w') as f: f.write('%d %s' % (os.getpid() if pid is None else pid, token))
    os.replace(tmp, path)
def owns(path, token):
    r = read_lock(path)
    return r is not None and r[1] == token
def release(path, token):
    """Exit path: remove the lock only if it still names us. True if removed."""
    if not owns(path, token): return False
    try: os.remove(path); return True
    except OSError: return False
def acquire(path, token, now=None, alive=pid_alive, sleep=time.sleep, log=lambda *a: None, pid=None):
    """True: we own the lock now. False: a live supervisor holds it (or may still be exiting): do not start.
    Missing, unparsable, or stale with a dead pid: take over at once. Stale heartbeat but live pid: wait RECHECK_S and
    take over only if the lock is unchanged and still stale (gives an exiting old supervisor time to finish)."""
    clock = (lambda: time.time()) if now is None else now
    r = read_lock(path)
    if r is not None:
        if lock_held(path, clock(), alive): return False
        if alive(r[0]):
            log('stale lock', r[0], 'pid alive, rechecking in', RECHECK_S, 's')
            sleep(RECHECK_S)
            r2 = read_lock(path)
            if r2 is not None and (r2[:2] != r[:2] or r2[2] != r[2] or lock_held(path, clock(), alive)): return False
        log('stale lock', r[0], '- taking over')
    write_lock(path, token, pid)
    return True
class Beat:
    """Heartbeat every BEAT_S. tick() -> 'lost' when the lock no longer names us (sleep/resume, takeover race), else 'ok'/None."""
    def __init__(self, path, token, now=None, log=lambda *a: None, every=BEAT_S):
        self.path, self.token, self.log, self.every = path, token, log, every
        self.clock = (lambda: time.time()) if now is None else now
        self.last = self.clock(); self.fails = 0
    def tick(self):
        t = self.clock()
        if t - self.last < self.every: return None
        self.last = t
        if not owns(self.path, self.token):
            self.log('lost lock'); return 'lost'
        try: os.utime(self.path, None); self.fails = 0
        except OSError as e:
            self.fails += 1
            if self.fails == 3: self.log('heartbeat failed 3 times in a row:', repr(e))
        return 'ok'
