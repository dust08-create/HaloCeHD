"""sup_lock.py - supervisor lock with heartbeat (#444). The lock file holds the supervisor pid; its mtime is the heartbeat
(the supervisor touches it every few seconds). A lock is held only when its pid is alive AND the heartbeat is younger than
STALE_S, so a pid reused by another process (csrss.exe once blocked the minute task for 22 h) is a stale lock."""
import os, subprocess, time
STALE_S = 180
def pid_alive(pid):
    try:
        out = subprocess.run(['tasklist', '/FI', 'PID eq %d' % pid, '/NH'], capture_output=True, text=True, creationflags=0x08000000).stdout
        return str(pid) in out
    except Exception: return False
def lock_held(path, now=None, alive=pid_alive):
    """True if `path` is a live supervisor's lock. now/alive are injectable for tests."""
    try:
        with open(path) as f: pid = int(f.read().strip() or 0)
        mt = os.path.getmtime(path)
    except (OSError, ValueError): return False
    if (time.time() if now is None else now) - mt > STALE_S: return False
    return alive(pid)
def heartbeat(path):
    try: os.utime(path, None)
    except OSError: pass
