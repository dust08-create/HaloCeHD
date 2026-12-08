"""watchdog_rule.py - when the supervisor kills a running agent (#453). Pure: time and the status.json content are passed in.

Two rules (agent\\status.json is written once a second by the agent's own status thread; busy = {cmd, since, progress}):
  1. heartbeat: status.json not rewritten for HEARTBEAT_S (45 s) -> the process is dead or hung -> kill.
  2. progress: a command whose transfer loop reports progress (busy.progress is not None: get / put / upload bump it per chunk)
     with that counter unchanged for PROGRESS_S (180 s) -> kill. The transfer code itself gives up after 30 s without a new
     chunk (GET_STALL_S) and an upload after 40 x 0.6 s, so 180 s means those guards failed too. Commands that never report
     progress (sweeps, waits) are judged by the heartbeat only: no time limit is invented for them.
"""
HEARTBEAT_S = 45.0
PROGRESS_S = 180.0

def beat_age(now, *mtimes):
    """#494: the heartbeat age = the youngest of the mtimes given (status.json, heartbeat.txt; None = missing). status.json alone starved when OneDrive / AV held it
    (#480 keeps the last good file, so it aged past 45 s under a healthy agent); the agent also touches heartbeat.txt in place every tick. A missing file counts as age 0
    only when none exists (a starting agent), as before."""
    ages = [now - m for m in mtimes if m is not None]
    return max(0.0, min(ages)) if ages else 0.0

# Callers pass time.monotonic() as `now` (the supervisor does), so a clock step cannot fake or hide a stall.
# self_changed() in agent_supervisor.pyw watches this file's mtime too: an edit here restarts the supervisor.
class Watch:
    """keeps (cmd, progress, time it last changed); decide() returns None (leave it) or the kill reason text"""
    def __init__(self): self.key = None; self.since = 0.0
    def decide(self, now, status_age, busy):
        if status_age > HEARTBEAT_S:
            cmd = (busy or {}).get('cmd')
            return 'status.json %d s old (no heartbeat), running command: %s' % (status_age, cmd or 'none')
        busy = busy or {}
        if not busy.get('cmd') or busy.get('progress') is None: self.key = None; return None
        key = (busy['cmd'], busy['progress'])
        if key != self.key: self.key = key; self.since = now; return None
        if now - self.since > PROGRESS_S:
            return 'command %s no progress for %d s (counter stuck at %s)' % (busy['cmd'], now - self.since, busy['progress'])
        return None


# ---- #494: the heartbeat file (agent writes, supervisor reads). Outside OneDrive: it is rewritten every second.
import os, json, hashlib
def state_dir():
    """HW_STATE_DIR (tests), else %LOCALAPPDATA%\halo720 (%TEMP% / home when there is none); created on demand"""
    d = os.environ.get('HW_STATE_DIR') or os.path.join(os.environ.get('LOCALAPPDATA') or os.environ.get('TEMP') or os.path.expanduser('~'), 'halo720')
    try: os.makedirs(d, exist_ok=True)
    except OSError: pass
    return d
def state_path(agent_dir, kind, ext='json'):
    """one file per agent folder (so a test agent never touches the live one's): <state_dir>/<kind>_<hash of the folder>.<ext>"""
    h = hashlib.sha1(os.path.normcase(os.path.abspath(agent_dir)).encode('utf-8')).hexdigest()[:10]
    return os.path.join(state_dir(), '%s_%s.%s' % (kind, h, ext))
def heartbeat_path(agent_dir): return state_path(agent_dir, 'heartbeat')
def read_busy(hb_path, status_path, last=None):
    """#494: the `busy` {cmd, since, progress} the supervisor judges. From the heartbeat file (written every tick, not held like status.json); a torn / unreadable
    read returns `last` (unknown, never a stall and never a reset); no heartbeat file at all (an older agent) falls back to status.json."""
    try:
        with open(hb_path) as f: d = json.load(f)
        b = d.get('busy') if isinstance(d, dict) else None
        if isinstance(b, dict) or (isinstance(d, dict) and 'busy' in d): return b if isinstance(b, dict) else None
        return last
    except FileNotFoundError:
        try:
            with open(status_path) as f: return json.load(f).get('busy')
        except (OSError, ValueError, AttributeError): return last
    except (OSError, ValueError, AttributeError): return last
