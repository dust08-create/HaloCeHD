"""capture_cap.py - size caps for the PC's capture folders (task #60, owner D-proc-80). stdlib only.

What it does: mod/telemetry and mod/screenshots each have a size cap. When a folder is over its cap, the OLDEST files (by mtime)
are deleted until it is at 90 % of the cap. agent_supervisor.pyw calls enforce() at start-up, every 10 minutes and after each
console job finishes; one line per prune goes to agent/agent.log ("capture_cap: telemetry pruned N files, B bytes ...").
Nothing here raises to the caller: every error is logged and skipped.

THE SETTING (so the caps are not code): a "capture_caps" object in agent/settings.json, else in agent/bridge.json:
    {"capture_caps": {"telemetry_gb": 2, "screenshots_gb": 1}}
agent/settings.json wins over agent/bridge.json; a missing key, a missing file or a bad value gives the default (2 GB / 1 GB).
(hw_bridge reads only "allowlist" from bridge.json, so the extra key is harmless there.) Values are GB (1024^3), may be fractional; accepted range 0.1..1024 (finite), anything else: default + one log line.
Links and junctions inside the folders are never walked or deleted.

PROTECTED (never deleted, but counted toward the folder size):
  - anything under telemetry/scenes/ (saved scenes);
  - crash_*.txt (anywhere);
  - files modified in the last 24 h;
  - (a second pass, only when the folder is still over its CAP after the 24 h pass, also deletes files older than 1 h and logs it; scenes,
    crash_*.txt and the running job's folder stay protected in both passes)
  - the output folder of a running job: agent/jobs/<id>.status.json with state "running"; the folder is read from the job log
    (agent/jobs/<id>.log: every telemetry/... or screenshots/... path in it). If the log names none (or is unreadable) everything
    under telemetry/ modified in the last hour is protected.
"""
import datetime
import json
import math
import os
import re
import stat
import time

DEFAULT_GB = {'telemetry_gb': 2.0, 'screenshots_gb': 1.0}
MIN_GB, MAX_GB = 0.1, 1024.0     # accepted range of a cap setting (GB)
HARD_FRESH_S = 3600             # still over the cap after the 24 h pass: files older than this may go too
KEEP_FRACTION = 0.9                  # prune down to this share of the cap
STATUS_DAYS = 2                     # job status files older than this are ignored
FRESH_S = 24 * 3600                  # files younger than this are never deleted
RUNNING_FALLBACK_S = 3600            # running job whose out dir is unknown: telemetry/ files younger than this are kept
GB = 1 << 30
_PATH = re.compile(r'(?:telemetry|screenshots)[\\/][^\s"\',;)\]}<>|*?]+')


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f: d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError): return {}


_WARNED = set()


def load_caps(ag, log=None):
    """-> {'telemetry': bytes, 'screenshots': bytes} from agent/settings.json, else agent/bridge.json, else the defaults.
    A value outside MIN_GB..MAX_GB (or not a finite number) is ignored: the default is used and one line is logged (once per value)."""
    out = {}
    for key, name in (('telemetry_gb', 'telemetry'), ('screenshots_gb', 'screenshots')):
        gb = DEFAULT_GB[key]
        for fn in ('bridge.json', 'settings.json'):                      # later file wins
            c = _read_json(os.path.join(ag, fn)).get('capture_caps')
            if not isinstance(c, dict) or key not in c: continue
            v = c[key]
            try: f = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
            except OverflowError: f = None
            if f is not None and math.isfinite(f) and MIN_GB <= f <= MAX_GB: gb = f
            elif (fn, key, repr(v)[:40]) not in _WARNED:
                _WARNED.add((fn, key, repr(v)[:40]))
                if log: log('capture_cap: %s %s=%s ignored (want %s..%s GB), default %s GB' % (fn, key, repr(v)[:40], MIN_GB, MAX_GB, DEFAULT_GB[key]))
        out[name] = int(gb * GB)
    return out


def running_outdirs(mod, ag):
    """-> (set of absolute protected prefixes, unsure): from the logs of the running jobs. unsure: a running job names no folder"""
    prefixes, unsure = set(), False
    jobs = os.path.join(ag, 'jobs')
    try: names = [n for n in os.listdir(jobs) if n.endswith('.status.json')]
    except OSError: return prefixes, unsure
    for n in names:
        if not _recent(os.path.join(jobs, n)): continue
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


def _recent(path):
    """a status file touched in the last STATUS_DAYS days (older ones are not read: a job does not run for days)"""
    try: return time.time() - os.stat(path).st_mtime < STATUS_DAYS * 86400
    except OSError: return False


def _is_link(path):
    """symlink, or a Windows junction / any reparse point (os.walk(followlinks=False) still enters junctions)"""
    try:
        if os.path.islink(path): return True
        return bool(getattr(os.lstat(path), 'st_file_attributes', 0) & 0x400)          # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError: return True


def _root_ok(root, mod, log=None):
    """False (and one log line, once) when the capped folder itself is a link / junction / reparse point, or resolves outside the checkout"""
    rmod = os.path.normcase(os.path.realpath(mod)); rr = os.path.normcase(os.path.realpath(root))
    if not _is_link(root) and rr.startswith(rmod + os.sep): return True
    key = ('root', os.path.normcase(os.path.abspath(root)))
    if key not in _WARNED:
        _WARNED.add(key)
        if log: log('capture_cap: %s is a link or resolves outside the checkout (%s): skipped, nothing is deleted there' % (root, rr))
    return False


def _under(path, prefix):
    return path == prefix or path.startswith(prefix + os.sep)


def prune(root, cap, is_protected, log=None, label=None, now=None):
    """delete the oldest unprotected files under root until the folder is <= KEEP_FRACTION * cap (only when it is over cap).
    is_protected(path, mtime, hard) -> bool; pass 1 uses hard=False (the 24 h rule); if the folder is STILL over the cap, pass 2 uses
    hard=True (the 1 h rule) and says so in the log. Links and junctions are neither walked nor deleted, and a file whose real path is not
    under the real root is never deleted. Returns (files deleted, bytes deleted)."""
    label = label or os.path.basename(root)
    rroot = os.path.normcase(os.path.realpath(root)); files = []; total = 0
    for dp, dn, fn in os.walk(root, followlinks=False):
        dn[:] = [d for d in dn if not _is_link(os.path.join(dp, d))]
        for n in fn:
            p = os.path.join(dp, n)
            try: s = os.lstat(p)
            except OSError: continue
            if not stat.S_ISREG(s.st_mode) or getattr(s, 'st_file_attributes', 0) & 0x400: continue
            files.append((s.st_mtime, p, s.st_size)); total += s.st_size
    if total <= cap: return 0, 0
    target = int(cap * KEEP_FRACTION); nfiles = nbytes = nerr = 0; gone = set()
    files.sort()
    for hard in (False, True):
        if hard:
            if total <= cap: break
            if log: log('capture_cap: %s still over its cap after the 24 h pass: removing files older than 1 h too' % label)
        for mt, p, size in files:
            if total <= target: break
            if p in gone or is_protected(p, mt, hard): continue
            try:
                if not os.path.normcase(os.path.realpath(p)).startswith(rroot + os.sep): raise OSError('outside the folder (link?)')
                try: os.remove(p)
                except PermissionError:
                    os.chmod(p, stat.S_IWRITE | stat.S_IREAD); os.remove(p)       # a read-only file
            except OSError as e:
                nerr += 1
                if log and nerr <= 3: log('capture_cap: cannot delete %s: %s' % (p, e))
                continue
            total -= size; nfiles += 1; nbytes += size
            gone.add(p)
    if log:
        log('capture_cap: %s pruned %d files, %d bytes (now %d bytes, cap %d, target %d%s)'
            % (label, nfiles, nbytes, total, cap, target, ', %d failed' % nerr if nerr else '')
            + ('' if total <= target else '; still over target: the rest is protected'))
    return nfiles, nbytes

def enforce(mod, ag, log=None, now=None):
    """prune mod/telemetry and mod/screenshots to their caps. Never raises. Returns {'telemetry': (n, bytes), 'screenshots': (n, bytes)}"""
    now = time.time() if now is None else now; res = {}
    try:
        caps = load_caps(ag, log); prefixes, unsure = running_outdirs(mod, ag)
        scenes = os.path.normcase(os.path.abspath(os.path.join(mod, 'telemetry', 'scenes')))
        tele = os.path.normcase(os.path.abspath(os.path.join(mod, 'telemetry')))

        def protected(path, mt, hard=False):
            q = os.path.normcase(os.path.abspath(path)); base = os.path.basename(q)
            if _under(q, scenes) or (base.startswith('crash_') and base.endswith('.txt')): return True
            if now - mt < (HARD_FRESH_S if hard else FRESH_S): return True
            if any(_under(q, x) for x in prefixes): return True
            return unsure and _under(q, tele) and now - mt < RUNNING_FALLBACK_S
        for name in ('telemetry', 'screenshots'):
            root = os.path.join(mod, name)
            if os.path.lexists(root) and not _root_ok(root, mod, log): res[name] = (0, 0); continue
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
                if e.name.endswith('.status.json') and _recent(e.path) and _read_json(e.path).get('state') == 'running': out.add(e.name)
    except OSError: pass
    return out
