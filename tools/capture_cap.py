"""capture_cap.py - size caps for the PC's capture folders (task #60, owner D-proc-80). stdlib only.

What it does: mod/telemetry and mod/screenshots each have a size cap. When a folder is over its cap, the OLDEST files (by mtime)
are deleted until it is at 90 % of the cap. agent_supervisor.pyw calls enforce() at start-up, every 10 minutes and after each
console job finishes; one line per prune goes to agent/agent.log ("capture_cap: telemetry pruned N files, B bytes ...").
Nothing here raises to the caller: every error is logged and skipped.

THE SETTING (so the caps are not code): a "capture_caps" object in agent/settings.json, else in agent/bridge.json:
    {"capture_caps": {"telemetry_gb": 2, "screenshots_gb": 1}}
agent/settings.json wins over agent/bridge.json; a missing key, a missing file or a bad value gives the default (2 GB / 1 GB).
(hw_bridge reads only "allowlist" from bridge.json, so the extra key is harmless there.) Values are GB (1024^3), may be fractional.

PROTECTED (never deleted, but counted toward the folder size):
  - anything under telemetry/scenes/ (saved scenes);
  - crash_*.txt (anywhere);
  - files modified in the last 24 h;
  - the output folder of a running job: agent/jobs/<id>.status.json with state "running"; the folder is read from the job log
    (agent/jobs/<id>.log: every telemetry/... or screenshots/... path in it). If the log names none (or is unreadable) everything
    under telemetry/ modified in the last hour is protected.
"""
import datetime
import json
import os
import re
import stat
import time

DEFAULT_GB = {'telemetry_gb': 2.0, 'screenshots_gb': 1.0}
KEEP_FRACTION = 0.9                  # prune down to this share of the cap
FRESH_S = 24 * 3600                  # files younger than this are never deleted
RUNNING_FALLBACK_S = 3600            # running job whose out dir is unknown: telemetry/ files younger than this are kept
GB = 1 << 30
_PATH = re.compile(r'(?:telemetry|screenshots)[\\/][^\s"\',;)\]}<>|*?]+')


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f: d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError): return {}


def load_caps(ag):
    """-> {'telemetry': bytes, 'screenshots': bytes} from agent/settings.json, else agent/bridge.json, else the defaults"""
    out = {}
    for key, name in (('telemetry_gb', 'telemetry'), ('screenshots_gb', 'screenshots')):
        gb = DEFAULT_GB[key]
        for fn in ('bridge.json', 'settings.json'):                      # later file wins
            c = _read_json(os.path.join(ag, fn)).get('capture_caps')
            v = c.get(key) if isinstance(c, dict) else None
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0: gb = float(v)
        out[name] = int(gb * GB)
    return out


def running_outdirs(mod, ag):
    """-> (set of absolute protected prefixes, unsure): from the logs of the running jobs. unsure: a running job names no folder"""
    prefixes, unsure = set(), False
    jobs = os.path.join(ag, 'jobs')
    try: names = [n for n in os.listdir(jobs) if n.endswith('.status.json')]
    except OSError: return prefixes, unsure
    for n in names:
        st = _read_json(os.path.join(jobs, n))
        if st.get('state') != 'running': continue
        found = False
        log = st.get('log') if isinstance(st.get('log'), str) else os.path.join(jobs, n[:-len('.status.json')] + '.log')
        if not os.path.isfile(log): log = os.path.join(jobs, n[:-len('.status.json')] + '.log')
        try:
            with open(log, 'rb') as f:
                head = f.read(1 << 18); tail = b''                                   # the first and the last 256 KB
                f.seek(0, 2); size = f.tell()
                if size > (1 << 19): f.seek(size - (1 << 18)); tail = f.read()
            text = (head + b'\n' + tail).decode('utf-8', 'replace')
        except OSError: text = ''
        for m in _PATH.findall(text):
            parts = [p for p in re.split(r'[\\/]+', m) if p]
            if len(parts) > 1 and '.' in parts[-1]: parts = parts[:-1]          # a file: its folder
            rel = os.path.join(mod, *parts)
            if len(parts) < 2: continue                                           # 'telemetry' alone: would protect everything
            prefixes.add(os.path.normcase(os.path.abspath(rel))); found = True
        if not found: unsure = True
    return prefixes, unsure


def _under(path, prefix):
    return path == prefix or path.startswith(prefix + os.sep)


def prune(root, cap, is_protected, log=None, label=None, now=None):
    """delete the oldest unprotected files under root until the folder is <= KEEP_FRACTION * cap (only when it is over cap).
    Returns (files deleted, bytes deleted). is_protected(path, mtime) -> bool."""
    label = label or os.path.basename(root)
    files = []; total = 0
    for dp, dn, fn in os.walk(root, followlinks=False):
        for n in fn:
            p = os.path.join(dp, n)
            try: s = os.lstat(p)
            except OSError: continue
            if not stat.S_ISREG(s.st_mode): continue
            files.append((s.st_mtime, p, s.st_size)); total += s.st_size
    if total <= cap: return 0, 0
    target = int(cap * KEEP_FRACTION); nfiles = nbytes = nerr = 0
    for mt, p, size in sorted(files):
        if total <= target: break
        if is_protected(p, mt): continue
        try:
            try: os.remove(p)
            except PermissionError:
                os.chmod(p, stat.S_IWRITE | stat.S_IREAD); os.remove(p)       # a read-only file
        except OSError as e:
            nerr += 1
            if log and nerr <= 3: log('capture_cap: cannot delete %s: %s' % (p, e))
            continue
        total -= size; nfiles += 1; nbytes += size
    if log:
        log('capture_cap: %s pruned %d files, %d bytes (now %d bytes, cap %d, target %d%s)'
            % (label, nfiles, nbytes, total, cap, target, ', %d failed' % nerr if nerr else '')
            + ('' if total <= target else '; still over target: the rest is protected'))
    return nfiles, nbytes


def enforce(mod, ag, log=None, now=None):
    """prune mod/telemetry and mod/screenshots to their caps. Never raises. Returns {'telemetry': (n, bytes), 'screenshots': (n, bytes)}"""
    now = time.time() if now is None else now; res = {}
    try:
        caps = load_caps(ag); prefixes, unsure = running_outdirs(mod, ag)
        scenes = os.path.normcase(os.path.abspath(os.path.join(mod, 'telemetry', 'scenes')))
        tele = os.path.normcase(os.path.abspath(os.path.join(mod, 'telemetry')))

        def protected(path, mt):
            q = os.path.normcase(os.path.abspath(path)); base = os.path.basename(q)
            if _under(q, scenes) or (base.startswith('crash_') and base.endswith('.txt')): return True
            if now - mt < FRESH_S: return True
            if any(_under(q, x) for x in prefixes): return True
            return unsure and _under(q, tele) and now - mt < RUNNING_FALLBACK_S
        for name in ('telemetry', 'screenshots'):
            root = os.path.join(mod, name)
            try:
                res[name] = prune(root, caps[name], protected, log, name) if os.path.isdir(root) else (0, 0)
            except Exception as e:
                res[name] = (0, 0)
                if log: log('capture_cap: %s failed: %r' % (name, e))
    except Exception as e:
        if log:
            try: log('capture_cap: failed: %r' % (e,))
            except Exception: pass
    return res


def agent_log_writer(ag):
    """a log(msg) that appends 'HH:MM:SS msg' to agent/agent.log (the agent's own format); never raises"""
    path = os.path.join(ag, 'agent.log')

    def log(msg):
        try:
            with open(path, 'a', encoding='utf-8') as f: f.write('%s %s\n' % (datetime.datetime.now().strftime('%H:%M:%S'), msg))
        except OSError: pass
    return log


def running_jobs(ag):
    """ids of jobs whose status.json says running (cheap scandir); the supervisor compares two calls to see a job finish"""
    out = set()
    try:
        with os.scandir(os.path.join(ag, 'jobs')) as it:
            for e in it:
                if e.name.endswith('.status.json') and _read_json(e.path).get('state') == 'running': out.add(e.name)
    except OSError: pass
    return out
