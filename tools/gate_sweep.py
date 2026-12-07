"""Orphan sweep for gate processes (#455).

A gate run that loses its agent (the claude.exe above it exits or is killed) can leave gate.exe, cargo.exe, rustc.exe and checks-*.exe
running for hours, each one a load on every later run. This kills those that are older than 20 min and have no live claude.exe among
their ancestors, that are true orphans (parent gone, or the parent started after the child) and whose exe or command line is under the project's wt/ or the gate cache, and removes %TEMP%\\gate-checks-* directories older than a day. Safe by construction: only those four names are ever
killed; a process with a claude.exe ancestor is a live chain and is left alone; so is anything under the console agent's supervisor
(a python or pythonw whose command line names agent_supervisor or xbox_agent).

  python tools/gate_sweep.py [--dry-run] [--min-age SECONDS]

One line per kill or removal on stdout ("gate_sweep: killed pid N name age S s: why"). Exit 0.
"""
import json, os, shutil, subprocess, sys, tempfile, time

NAMES = ('gate', 'cargo', 'rustc')
PREFIXES = ('checks-',)
MIN_AGE = 20 * 60
TMP_AGE = 24 * 3600
KEEP_CMD = ('agent_supervisor', 'xbox_agent')


def base(name):
    n = name.lower()
    return n[:-4] if n.endswith('.exe') else n


def is_target(name):
    n = base(name)
    return n in NAMES or n.startswith(PREFIXES)


def chain(procs, pid):
    """the ancestors of pid, nearest first, within the table (a parent that is gone ends the chain: that is what an orphan is)"""
    by = {p['pid']: p for p in procs}
    out, cur = [], by.get(pid)
    while cur and cur['ppid'] in by and cur['ppid'] != cur['pid'] and len(out) < 4096:
        cur = by[cur['ppid']]
        if cur in out: break
        out.append(cur)
    return out


def scopes():
    """path fragments (lower-case, forward slashes) that mark a process as the project's: its wt/ folder and the gate cache"""
    here = os.path.abspath(__file__).replace('\\', '/')
    parts = here.split('/')
    out = [os.path.join(os.path.expanduser('~'), '.cache', 'halo720-gate').replace('\\', '/').lower()]
    if 'wt' in parts:
        out.append('/'.join(parts[:len(parts) - 1 - parts[::-1].index('wt')] + ['wt']).lower() + '/')
    return out


def in_scope(p, scope):
    text = ((p.get('exe') or '') + ' ' + (p.get('cmd') or '')).replace('\\', '/').lower()
    return any(sc in text for sc in scope)


def is_orphan(procs, p):
    """walks up through target-named parents (a gate's cargo and rustc): the first other parent must be gone from the table or have
    started after the child (its pid was reused). A cargo.exe under a live powershell.exe, hand-started by the owner, is not an orphan."""
    by = {q['pid']: q for q in procs}
    cur, seen = p, 0
    while seen < 4096:
        par = by.get(cur['ppid'])
        if par is None or par['started'] > cur['started'] or par['pid'] == cur['pid']: return True
        if not is_target(par['name']): return False
        cur, seen = par, seen + 1
    return False


def orphans(procs, now, min_age=MIN_AGE, scope=None):
    """[(proc, why)] of the targets older than min_age that are true orphans, belong to the project (exe or command line under its wt/ or the
    gate cache), have no live claude.exe above them and are not under the console agent"""
    me = os.getpid()
    scope = scopes() if scope is None else scope
    out = []
    for p in procs:
        if p['pid'] == me or not is_target(p['name']) or now - p['started'] < min_age: continue
        up = chain(procs, p['pid'])
        if any(base(a['name']) == 'claude' for a in up): continue
        if any(k in (a.get('cmd') or '') for a in up for k in KEEP_CMD): continue
        if not is_orphan(procs, p): continue
        if not in_scope(p, scope): continue
        out.append((p, 'orphan (parent gone) under the project, no live claude.exe above it (%d ancestors)' % len(up)))
    return out


def stale_dirs(tmp, now, listdir=os.listdir, mtime=os.path.getmtime, age=TMP_AGE):
    out = []
    for n in listdir(tmp):
        if n.startswith('gate-checks-'):
            try:
                if now - mtime(os.path.join(tmp, n)) >= age: out.append(os.path.join(tmp, n))
            except OSError: pass
    return out


def process_list():
    """[{pid, ppid, name, started (epoch s), cmd}] of every process"""
    if os.name == 'nt':
        ps = ("Get-CimInstance Win32_Process | ForEach-Object { [pscustomobject]@{pid=[int]$_.ProcessId; ppid=[int]$_.ParentProcessId; name=$_.Name; "
              "started=[double]([DateTimeOffset]$_.CreationDate).ToUnixTimeSeconds(); cmd=$_.CommandLine; exe=$_.ExecutablePath} } | ConvertTo-Json -Compress")
        o = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', ps], capture_output=True, text=True, creationflags=0x08000000).stdout
        rows = json.loads(o) if o.strip() else []
        return rows if isinstance(rows, list) else [rows]
    out, hz, boot = [], os.sysconf('SC_CLK_TCK'), 0.0
    with open('/proc/stat') as f:
        boot = next(float(l.split()[1]) for l in f if l.startswith('btime'))
    for n in os.listdir('/proc'):
        if not n.isdigit(): continue
        try:
            with open('/proc/%s/stat' % n) as f: s = f.read()
            rest = s.rsplit(')', 1)[1].split()
            name = s[s.index('(') + 1:s.rindex(')')]
            with open('/proc/%s/cmdline' % n, 'rb') as f: cmd = f.read().replace(b'\0', b' ').decode('utf8', 'replace')
            out.append({'pid': int(n), 'ppid': int(rest[1]), 'name': name, 'started': boot + int(rest[19]) / hz, 'cmd': cmd, 'exe': os.path.realpath('/proc/%s/exe' % n)})
        except (OSError, IndexError, ValueError): pass
    return out


def kill(pid):
    if os.name == 'nt':
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(pid)], capture_output=True, creationflags=0x08000000)
    else:
        import signal
        try: os.kill(pid, signal.SIGKILL)
        except OSError: pass


def sweep(procs, now, tmp, kill=kill, rmtree=shutil.rmtree, min_age=MIN_AGE, dry=False, say=print, scope=None):
    """kills the orphans of procs and removes the old temp dirs; returns (killed pids, removed dirs)"""
    killed, removed = [], []
    for p, why in orphans(procs, now, min_age, scope):
        say('gate_sweep: %s pid %d %s age %d s: %s' % ('would kill' if dry else 'killed', p['pid'], p['name'], now - p['started'], why))
        if not dry: kill(p['pid'])
        killed.append(p['pid'])
    for d in stale_dirs(tmp, now):
        say('gate_sweep: %s %s' % ('would remove' if dry else 'removed', d))
        if not dry: rmtree(d, True)
        removed.append(d)
    return killed, removed


def main(argv):
    dry = '--dry-run' in argv
    age = int(argv[argv.index('--min-age') + 1]) if '--min-age' in argv else MIN_AGE
    sweep(process_list(), time.time(), tempfile.gettempdir(), min_age=age, dry=dry)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
