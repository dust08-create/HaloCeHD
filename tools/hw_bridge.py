#!/usr/bin/env python3
"""Windows-side stdlib bridge. Mailbox/lease authority remains tools/hw.py.

Requires agent/bridge_token.txt; optional bridge.json: {"allowlist": ["<client address>"]}.
Agent directory defaults to ../agent (HW_AGENT_DIR overrides it for isolated tests).
"""
import argparse
import ast
from collections import deque
from datetime import datetime, timezone
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid

import deploy_safety as DS
import hw

MOD = Path(__file__).resolve().parent.parent
ID = re.compile(r'[A-Za-z0-9_-]{1,100}')
MAX_BODY = 65536
JOB_MARGIN_S = 60.0         # #71 S6: HW_JOB_SOFT = the hard end minus this (at most a quarter of the cap): hw.py deadlines stop there; only scripts that lift hw.DEADLINE for a restore use the rest
GROUP = dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == 'nt' else dict(start_new_session=True)   # a job is a tree kill_tree ends
CLEAN_S = 470.0             # D-proc-97 (#145) / #225 / #253: the most the bridge's own lease release of an ended job may take. D-proc-102: the release is a cold reboot (+ one black-screen retry, each with its #253 drawn re-read); hw.release_room() = 447 s at TS 1 must fit in CLEAN_S - 10 (the soft end), or relaunch() refuses the reboot (it needs 125 s); a host test checks it
STALE_WAIT_S = 450.0        # #275: the most the bridge waits, before starting a job, for a finished job's unanswered console commands (a deploy_net: up to ~400 s) so that job's lease can be released
PROGRESS_POLL_S = 2.0       # #526: how often the bridge merges a running job's <job>.progress.json into its status.json
KILL_WAIT_S = 30.0         # a killed job that has not exited by then is reported and left; the queue goes on
HOLD_MAX_S = 600.0          # the hold after a budget kill / an unclean start: past this, each next job is refused naming the queue
REF_URL = 'https://github.com/dust08-create/HaloCeHD.git'   # #275 case 5: where a job's "ref" is fetched from. The repo is public: no ssh alias, so it works with any git on the bridge's PATH. The one place that names it.
REF = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,99}')    # #111: a job's "ref" = the name of a branch on origin
GIT_S = 120.0               # a git call of the ref worktree (fetch, worktree add / remove)
git_argv = DS.git_argv                              # #146: one copy, in deploy_safety (its default-build check runs git the same way)


def git_err(r):
    """the last 200 characters of a failed git call's message"""
    text = r.stderr or r.stdout or ''
    return text.strip()[-200:]


def check_ref(ref):
    """#111: the job field "ref" must be a plain branch name (no sha, no revision syntax: only refs/heads/<ref> of origin is ever fetched)"""
    if not isinstance(ref, str) or not REF.fullmatch(ref) or '..' in ref or '//' in ref or ref.endswith(('/', '.', '.lock')) or '/.' in ref or ref == 'HEAD':
        raise ValueError('ref %r: must be the name of a branch on origin (letters, digits, . _ - /)' % (ref if isinstance(ref, str) else type(ref).__name__))
    return ref


AGENT_CALL = re.compile(r"""\bagent\(\s*['"]([A-Za-z0-9_]+)['"]""")    # #532: hw.agent('<command>' call sites; a command named by a variable is not seen


DOCSTRING = re.compile(r"""("\"\"|''')(?:.|\n)*?\1""")    # #577: the fallback strips triple-quoted strings


def scan_agent_calls(text):
    """#577: (names, path): the command names called as agent('<name>' or <x>.agent('<name>' in real Call nodes (path 'ast'; a comment or docstring never counts).
    A text that does not parse falls back to the #532 regex over the text without comment lines and triple-quoted strings (path 'regex')."""
    try: tree = ast.parse(text)
    except (SyntaxError, ValueError):
        body = '\n'.join(l for l in DOCSTRING.sub('', text).splitlines() if not l.lstrip().startswith('#'))
        return set(AGENT_CALL.findall(body)), 'regex'
    names = set()
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and n.args): continue
        f = n.func
        if (isinstance(f, ast.Name) and f.id == 'agent') or (isinstance(f, ast.Attribute) and f.attr == 'agent'):
            names.update(_command_consts(n.args[0]))
    return names, 'ast'


def _command_consts(a):
    """#577: the command-name str constants of a first argument: the literal itself, or both arms of a (nested) ternary: agent('cpoke' if x else 'poke'"""
    if isinstance(a, ast.IfExp): return _command_consts(a.body) | _command_consts(a.orelse)
    if isinstance(a, ast.Constant) and isinstance(a.value, str) and re.fullmatch(r'[A-Za-z0-9_]+', a.value): return {a.value}
    return set()


_SCAN_CACHE = {}    # #577: path -> ((mtime_ns, size), names, how); the bridge process scans tools/hw.py twice per ref job at about 0.6 s each


def agent_calls(*files, paths=None):
    """#532: the agent command names that the given Python files call as hw.agent('<name>' (a missing or unreadable file adds none).
    #577: paths, if a dict, gets file -> 'ast' or 'regex' (which scan ran)"""
    names = set()
    for f in files:
        try:
            p = Path(f); st = p.stat(); key = (st.st_mtime_ns, st.st_size); hit = _SCAN_CACHE.get(str(p.resolve()))
            if hit and hit[0] == key: found, how = hit[1], hit[2]
            else:
                found, how = scan_agent_calls(p.read_text(encoding='utf-8', errors='replace'))
                _SCAN_CACHE[str(p.resolve())] = (key, found, how)
        except OSError: continue
        names.update(found)
        if paths is not None: paths[str(f)] = how
    return names


def live_commands(agent_dir, log=None):
    """#532: the set of command names the running agent published in <agent_dir>/commands.json, or None (unknown: no file, an old agent, unreadable): the caller allows"""
    try: names = read(Path(agent_dir) / 'commands.json').get('commands')
    except (OSError, ValueError, AttributeError) as e:
        if log: log(front='commands', unknown=str(e)[:120])
        return None
    return set(names) if isinstance(names, list) else None


def missing_commands(live, ref_root, base_root, script):
    """#532: commands the branch's code calls that the live agent lacks AND that the mirror's own tools/hw.py does not already call (those were the same before the branch,
    so refusing them would block every ref job on a stale agent). live None = unknown: nothing missing. Scans the ref's tools/hw.py and the job's script."""
    if live is None: return []
    need = agent_calls(Path(ref_root) / 'tools' / 'hw.py', script)
    return sorted(need - live - agent_calls(Path(base_root) / 'tools' / 'hw.py'))


def _rm_readonly(func, path, _exc):
    os.chmod(path, stat.S_IWRITE); func(path)


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def read(path):
    with path.open(encoding='utf-8') as f:
        return json.load(f)


def write(path, data):
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with tmp.open('w', encoding='utf-8') as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except BaseException:                                # #534: a failed dump or replace (Windows PermissionError while a reader holds the file) leaves no .tmp behind
        try: tmp.unlink()
        except OSError: pass
        raise


class Bridge:
    def __init__(self, agent, mod=MOD):
        self.agent, self.mod = Path(agent).resolve(), Path(mod).resolve()
        self.token = (self.agent / 'bridge_token.txt').read_text(encoding='utf-8').strip()
        if not self.token:
            raise ValueError('bridge_token.txt must contain a nonempty token')
        config = self.agent / 'bridge.json'
        self.allowlist = read(config).get('allowlist', ['192.168.12.135']) if config.exists() else ['192.168.12.135']
        if not isinstance(self.allowlist, list) or not all(isinstance(ip, str) for ip in self.allowlist):
            raise ValueError('bridge.json allowlist must be an array of IP strings')
        self.jobs = self.agent / 'jobs'
        self.old = self.jobs / 'old'
        self.old.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.processes = set()
        self.threads = []
        self.hold = None                                 # #71 S6: {since, why} from a budget kill (or start-up) until hw.queue() is empty
        # A prior process may have sent writes. Never replay an interrupted job.
        hw.AG = str(self.agent)
        for path in self.jobs.glob('*.status.json'):
            status = read(path)
            if status.get('state') == 'running':
                status.update(state='failed', rc=None, finished=now(), error='bridge restarted; outcome unknown; inspect hw inflight/state')
                write(path, status)
                b = status.get('budget')
                if isinstance(b, dict):                  # #71 S5: it ran until this restart at most, and never past its cap
                    start = datetime.fromisoformat(status['started']).timestamp() if status.get('started') else time.time()
                    secs = max(0.0, min(time.time() - start, float(b.get('cap_s') or 0)))
                    hw.log('job', 'end', {'job': status['id'], 'ticket': b['ticket']}, {'rc': None, 'bridge_restart': True}, seconds=round(secs, 1))
        self.wt_root = self.agent / 'wt'                 # #111: scratch worktrees of jobs with a "ref"; one left by a dead bridge is dropped here
        for path in (self.wt_root.iterdir() if self.wt_root.is_dir() else []):
            self.drop_worktree(path)
        try:                                             # no job runs at start, so every refs/jobs/* is a leftover (a crash between the fetch and the cleanup)
            for line in self.git('for-each-ref', '--format=%(refname)', 'refs/jobs').stdout.split():
                self.git('update-ref', '-d', line)
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            self.git('worktree', 'prune')                # unconditionally: an admin entry whose directory is gone (the dir deleted by hand, a crash) must not pile up
        except (OSError, subprocess.SubprocessError):
            pass                                         # (not a git checkout: only the tests' fake mod)
        # Recover a crash between claiming a file and publishing queued status.
        # A running job always has its status persisted before it is spawned.
        for path in self.old.glob('*.json'):
            job = path.stem
            if ID.fullmatch(job) and not self.status_path(job).exists():
                status = self.queued(job, None)
                try:
                    data = read(path)
                    self.validate(data, local=True)
                    status['owner'] = data['owner']
                except (OSError, ValueError, hw.HwError) as e:
                    status.update(state='failed', finished=now(), error=str(e))
                write(self.status_path(job), status)
        # The in-memory hold dies with a restart: a console command left unanswered by the last process holds the queue again.
        try:
            q = hw.queue()
        except (OSError, ValueError, hw.HwError) as e:
            q = ['hw queue unreadable: %s' % e]
        if q:
            self.hold = dict(since=time.monotonic(), why='bridge start-up')
            self.log(front='hold', event='start-up', queue=q)

    def log(self, **data):
        with self.lock, (self.agent / 'bridge.log').open('a', encoding='utf-8') as f:
            f.write(json.dumps(dict(time=now(), **data)) + '\n')

    def script(self, name, root=None, defer=False):
        """the allowlisted script `name` under `root` (the mirror, or a job's ref worktree). defer: the file need not exist yet (a ref job's script
        is checked again, for real, in its worktree)"""
        if not isinstance(name, str) or '\\' in name:
            raise ValueError('script not allowed')
        root = Path(root) if root else self.mod
        path = (root / name).resolve()
        measure = root.resolve() / 'tools' / 'measure'
        allowed = name in ('tools/soak.py', 'tools/hw.py') or (
            name.startswith('tools/measure/') and path.parent == measure and path.suffix == '.py')
        if not allowed or not (defer or path.is_file()) or not path.is_relative_to(root.resolve() / 'tools'):
            raise ValueError('script not allowed')
        return path

    # ---- #111: a job with "ref" runs from a scratch worktree of that origin branch; the PC mirror itself never changes
    def git(self, *args):
        return subprocess.run(git_argv(self.mod) + list(args), capture_output=True, text=True, errors='replace', timeout=GIT_S,
                              creationflags=DS.win_flags())

    def make_worktree(self, job, ref):
        """a detached worktree of origin's branch `ref` at agent/wt/<job>, made from the mirror's .git. Refuses (ValueError) anything that is not a
        branch on origin: a tag, a sha, a branch only the mirror has. The only things written to the mirror's repo are a private ref
        refs/jobs/<job> and the worktree's admin entry, both removed by drop_worktree; HEAD, branches, origin/* and the files stay."""
        check_ref(ref)
        r = self.git('fetch', '--no-tags', REF_URL, '+refs/heads/%s:refs/jobs/%s' % (ref, job))    # a private ref per job: the mirror's origin/* refs are not touched
        if r.returncode:
            raise ValueError('ref %s: no such branch on origin (tags, shas and local-only branches are refused): %s' % (ref, git_err(r)))
        wt =self.wt_root / job
        if wt.exists():
            raise ValueError('worktree %s already exists' % wt)
        self.wt_root.mkdir(parents=True, exist_ok=True)
        r = self.git('worktree', 'add', '--detach', str(wt), 'refs/jobs/' + job)
        if r.returncode:
            self.drop_worktree(wt)
            raise ValueError('ref %s: worktree failed: %s' % (ref, git_err(r)))
        return wt

    def drop_worktree(self, wt):
        """remove a job's scratch worktree and its admin entry; never raises"""
        try:
            self.git('worktree', 'remove', '--force', str(wt))
        except (OSError, subprocess.SubprocessError):
            pass
        if Path(wt).exists():
            try:
                shutil.rmtree(wt, onerror=_rm_readonly)
            except OSError as e:
                self.log(front='worktree', error='could not remove %s: %s' % (wt, e))
        try:
            self.git('worktree', 'prune')
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            self.git('update-ref', '-d', 'refs/jobs/' + Path(wt).name)
        except (OSError, subprocess.SubprocessError):
            pass

    def validate(self, data, local=False, root=None):
        if not isinstance(data, dict):
            raise ValueError('JSON object required')
        ref = data.get('ref')
        if ref is not None:
            if not local:
                raise ValueError('ref is file-front-door only: a job that runs branch code on the PC is written to agent/jobs by the PM, never submitted over HTTP')
            check_ref(ref)
        defer = ref is not None and root is None            # (a ref job's files are in its worktree, made at run time)
        owner = data.get('owner')
        if not isinstance(owner, str) or not ID.fullmatch(owner) or (owner.casefold() == 'pm' and not local):
            raise ValueError('invalid owner (pm is file-front-door only)')
        args = data.get('args', [])
        if not isinstance(args, list) or not all(isinstance(a, str) and '\x00' not in a for a in args):
            raise ValueError('args must be an array of strings')
        if '' in args:                                   # #253: an empty string is dropped or defaulted on its way through PowerShell (an empty flavour became telem)
            raise ValueError('args: an empty-string argument (position %d); say what you mean, or leave it out' % args.index(''))
        # Ownership and mailbox paths are supplied by the bridge, never by argv.
        forbidden = ('--owner', '--agent-dir', '--lease')
        if data.get('script') != 'tools/hw.py':
            forbidden += ('--token',)
        if any(a.startswith('--') and a != '--' and
               any(option.startswith(a.split('=', 1)[0]) for option in forbidden) for a in args):
            raise ValueError('owner/token/mailbox overrides are not allowed in args')
        script = data.get('script')
        path = self.script(script, root, defer)
        if script == 'tools/hw.py':
            base = args[:args.index('--')] if '--' in args else args
            sub, _, _ = hw.parse(base)
            if sub == 'console-up' and not local:
                raise ValueError('console-up is file-front-door only')
            if sub == 'run':
                if '--' not in args or len(args) <= args.index('--') + 1:
                    raise ValueError('run requires an allowlisted measure script')
                nested = args[args.index('--') + 1]
                if not nested.startswith('tools/measure/'):
                    raise ValueError('run requires an allowlisted measure script')
                self.script(nested, root, defer)
        return path, args

    def env(self, owner):
        env = dict(os.environ, HW_AGENT_DIR=str(self.agent), HW_OWNER=owner)
        for key in ('HW_TOKEN', 'HW_LEASE', 'HW_RUN', 'HW_DEADLINE', 'HW_JOB'):   # (HW_JOB: job runners set it for their own children)
            env.pop(key, None)
        return env

    def spawn(self, command, cwd=None, **kwargs):
        with self.lock:
            if self.stopping.is_set():
                raise RuntimeError('bridge is stopping')
            p = subprocess.Popen(command, cwd=cwd or self.mod, creationflags=DS.win_flags(kwargs.pop('creationflags', 0)), **kwargs)
            self.processes.add(p)
            return p

    def forget(self, p):
        with self.lock:
            self.processes.discard(p)

    # (#71 review S1: the uncharged POST /hw endpoint is gone; its one client, the retired Box, last used it on 11-09. Console work is a job.)

    def kill_tree(self, p):
        """#71 S6: the job and every process it started (hw.py children): taskkill /T on Windows, the process group elsewhere.
        A failed tree kill falls back to killing the job process; one that has not exited after KILL_WAIT_S is left.
        Returns what went wrong ('' when the tree is gone), never blocks past KILL_WAIT_S."""
        cmd = ['taskkill', '/T', '/F', '/PID', str(p.pid)] if os.name == 'nt' else ['kill', '-KILL', '--', '-%d' % p.pid]
        try:
            rc = subprocess.run(cmd, capture_output=True, timeout=KILL_WAIT_S, creationflags=DS.win_flags()).returncode
        except (OSError, subprocess.TimeoutExpired) as e:
            rc = str(e)
        notes = []
        if rc != 0:
            notes.append('tree kill failed (%s); killed the job process only, its children may live' % rc)
            try:
                p.kill()
            except OSError:
                pass
        try:
            p.wait(timeout=KILL_WAIT_S)
        except subprocess.TimeoutExpired:
            notes.append('job process %d still running %.0f s after the kill; left behind, queue continues' % (p.pid, KILL_WAIT_S))
        return '; '.join(notes)

    def status_path(self, job):
        if not ID.fullmatch(job):
            raise ValueError('invalid job id')
        return self.jobs / (job + '.status.json')

    def status(self, job):
        status = read(self.status_path(job))
        path = self.jobs / (job + '.log')
        status['tail'] = []
        if path.exists():
            with path.open(encoding='utf-8', errors='replace') as f:
                status['tail'] = list(deque(f, maxlen=40))
        return status

    def queued(self, job, owner):
        return dict(id=job, owner=owner, state='queued', rc=None, started=None, finished=None, log=str(self.jobs / (job + '.log')))

    def submit(self, data):
        self.validate(data)
        ticket = data.get('ticket')                      # #71: an HTTP job names its ticket; the id carries it like a file job's
        if isinstance(ticket, bool) or not isinstance(ticket, int) or not 0 < ticket < 10000:
            raise ValueError('ticket: the GitHub issue number this job is charged to (D-proc-88)')
        job = '%03d-%s' % (ticket, uuid.uuid4().hex)
        with self.lock:
            write(self.jobs / (job + '.json'), data)
            status = self.queued(job, data['owner'])
            write(self.status_path(job), status)
        return status

    def scan(self):
        with self.lock:
            for path in sorted(self.jobs.glob('*.json')):
                if path.name.endswith('.status.json'):
                    continue
                job = path.stem
                if not ID.fullmatch(job):
                    continue
                claimed = self.old / path.name
                if claimed.exists():
                    # Preserve a duplicate without replacing the original request.
                    tag = job + '.duplicate-' + uuid.uuid4().hex
                    os.replace(path, self.old / (tag + '.json'))
                    # #278-8: the submitter sees its .json vanish; <job>.status.json is the ORIGINAL job's (never overwritten), so the refusal is
                    # written beside it under its own name (not a job id and not a queued status, so neither scan nor run_one takes it)
                    err = 'duplicate id: job %s was already submitted; its request and status are untouched; resubmit under a new id' % job
                    refused = dict(id=tag, owner=None, state='failed', rc=2, started=None, finished=now(), error=err, duplicate_of=job,
                                   log=str(self.jobs / (job + '.log')))
                    try: write(self.jobs / (tag + '.status.json'), refused)
                    except OSError as e: self.log(front='file', job=job, refused_status_failed=str(e))
                    self.log(front='file', job=job, accepted=False, error='duplicate id', status=tag + '.status.json')
                    continue
                os.replace(path, claimed)
                try: shutil.copyfile(claimed, self.jobs / (job + '.request.json'))   # #253: the request beside its log (jobs/old/ is cleaned; this name fails ID, so scan never takes it for a job)
                except OSError as e: self.log(front='file', job=job, request_copy_failed=str(e))
                status = self.queued(job, None)
                try:
                    data = read(claimed)
                    self.validate(data, local=True)
                    status['owner'] = data['owner']
                    self.log(front='file', job=job, owner=data['owner'], accepted=True)
                except (ValueError, OSError, hw.HwError) as e:
                    status.update(state='failed', finished=now(), error=str(e))
                    self.log(front='file', job=job, accepted=False, error=str(e))
                write(self.status_path(job), status)

    def run_one(self):
        with self.lock:
            pending = []
            for path in sorted(self.jobs.glob('*.status.json')):
                status = read(path)
                if status['state'] == 'queued' and (self.old / (status['id'] + '.json')).exists():
                    pending.append(status)
                    break
            if not pending or self.stopping.is_set():
                return
            status = pending[0]
            job = status['id']
            if self.hold:                                # #71 S6: after a budget kill, nothing new until its commands are answered
                try: q = hw.queue()
                except (OSError, ValueError, hw.HwError) as e: q = ['hw queue unreadable: %s' % e]
                if q:
                    waited = time.monotonic() - self.hold['since']
                    why = 'held after %s: console commands still unanswered: %s' % (self.hold['why'], ', '.join(q))
                    if waited < HOLD_MAX_S:
                        if status.get('held') != why:    # (status + bridge.log once per change, not every poll)
                            status['held'] = why
                            write(self.status_path(job), status)
                            self.log(front='hold', job=job, queue=q, waited_s=round(waited))
                        return
                    error = 'refused: %s; held %.0f min, the cap; clear hw queue (inbox / inflight) to release' % (why, waited / 60)
                    hw.log('job', 'refused', {'job': job}, error)
                    self.log(front='hold', job=job, queue=q, refused=True, waited_s=round(waited))
                    status.update(state='failed', finished=now(), error=error, budget='refused')
                    write(self.status_path(job), status)
                    return
                self.hold = None; status.pop('held', None)         # (the job's status no longer says it waits)
                self.log(front='hold', event='released', job=job)
            data = read(self.old / (job + '.json'))
            path, args = self.validate(data, local=True)
            wt = None
            try:
                budget = hw.budget_gate(job, data)       # #71 (D-proc-88): the ticket's console minutes
                hw.ticket_gate(budget['ticket'])         # #110 S8: a real, open issue (agent/open_tickets.txt, written by the PM)
                if data.get('ref') is not None:          # #111: run from a scratch worktree of that origin branch, charged to the same ticket
                    wt = self.make_worktree(job, data['ref'])
                    path, args = self.validate(data, local=True, root=wt)
                    lack = missing_commands(live_commands(self.agent, self.log), wt, self.mod, path)   # #532: before the start line and the lease: 0 console seconds
                    if lack:
                        raise hw.HwError('refused (rc 2, 0 console s): ref %s calls agent command(s) %s that the running agent lacks (agent/commands.json); '
                                         'merge the branch and restart the agent, then run the job from main' % (data['ref'], ', '.join(lack)))
                cap = budget['cap_s']                    # S3: the start line is a precondition (must: NotSent when it cannot be written)
                hw.log('job', 'start', {'job': job, 'ticket': budget['ticket'], 'cap': cap}, budget, must=True)
            except (hw.HwError, ValueError, OSError, subprocess.SubprocessError) as e:
                if wt is not None:
                    self.drop_worktree(wt)
                hw.log('job', 'refused', {'job': job}, str(e))
                status.update(state='failed', finished=now(), error=str(e), budget='refused', **({'rc': 2} if str(e).startswith('refused (rc 2') else {}))
                write(self.status_path(job), status)
                return
            status.update(state='running', started=now(), budget=budget)
            write(self.status_path(job), status)
        p = None; t0 = time.monotonic(); end = time.time() + cap; soft = end - min(JOB_MARGIN_S, cap / 4.0)
        try:
            with (self.jobs / (job + '.log')).open('a', encoding='utf-8') as f:
                env = dict(self.env(data['owner']), HW_JOB_ID=job, HW_JOB_END='%.3f' % end, HW_JOB_SOFT='%.3f' % soft)
                if wt is not None:
                    env['HW_DATA_DIR'] = str(self.mod)   # builds/ and telemetry/ are local-only: they stay in the mirror, the code comes from the branch
                    f.write('ref %s: running from %s\n' % (data['ref'], wt)); f.flush()
                self.reclaim_stale_lease(job, data, f)      # #275: a finished job's lease must not fail this one
                end = time.time() + cap; soft = end - min(JOB_MARGIN_S, cap / 4.0)   # (the reclaim is the bridge's own time: the job's clock starts here)
                env.update(HW_JOB_END='%.3f' % end, HW_JOB_SOFT='%.3f' % soft)
                t0 = time.monotonic()
                p = self.spawn([sys.executable, str(path)] + args, cwd=wt, env=env, stdout=f, stderr=subprocess.STDOUT, **GROUP)
                try:
                    rc = self.wait_live(p, job, status, budget, t0, cap)
                except subprocess.TimeoutExpired:
                    trouble = self.kill_tree(p); rc = None
                    self.hold = dict(since=time.monotonic(), why='the budget kill of ' + job)
                    status['error'] = 'stopped at the ticket budget (%.0f s of #%s), with every process it started; the next job waits for hw inflight / queue to clear' % (cap, budget['ticket'])
                    if trouble:
                        status['error'] += '; ' + trouble
                    self.log(front='job', job=job, killed=True, error=status['error'])
            status.update(state='done' if rc == 0 else 'failed', rc=rc)
        except Exception as e:
            status.update(state='failed', error=str(e))
        finally:
            if p is not None:
                self.forget(p)
                final_state = status.get('state'); status['state'] = 'running'     # #548: hw.in_bridge_job needs state 'running' on disk for the bridge's own release_job; the final state is written once at the end
                try:
                    self.publish_progress(job, status, budget, t0, phase='releasing')   # #526 / #482: the job's commands are over; the bridge's own lease release (a cold reboot, minutes) follows
                    try: (self.jobs / (job + '.progress.json')).unlink()                # #534: the last merge is done; the live file goes (status.json keeps the figures)
                    except OSError: pass
                    self.clean_lease(job, data, wt, status)      # D-proc-97: a lease the job still holds, and any CLEAN_FAILED in its log
                finally:
                    status['state'] = final_state
            if wt is not None:
                self.drop_worktree(wt)
            status['finished'] = now()
            secs = round(max(0.0, time.monotonic() - t0), 1)
            hw.log('job', 'end', {'job': job, 'ticket': budget['ticket']}, {'rc': status.get('rc')}, seconds=secs)
            try: status['budget'] = dict(budget, used_before_s=budget['used_s'], job_s=secs, used_s=round(hw.budget_used(budget['ticket']), 1))   # #253: charged at finish (the start figure said 0.0 for a first job)
            except Exception as e: status['budget'] = dict(budget, job_s=secs, used_error=str(e)[:100])
            with self.lock:
                write(self.status_path(job), status)

    def publish_progress(self, job, status, budget, t0, phase=None):
        """#526 / #482: merge the job's <job>.progress.json (step i/n, command, ETA, its own used_s) into status.json through write(), and make budget.used_s live
        (the ticket's used time at the job's start plus this job's wall so far; the finish still replaces it with the ledger's figure). An unreadable or half-written
        progress file is skipped (the job writes it atomically, so this is only a file not yet there); never raises, never blocks the job."""
        try:
            prog = None
            try: prog = read(self.jobs / (job + '.progress.json'))
            except (OSError, ValueError): pass
            if not isinstance(prog, dict) and phase is None: return
            if isinstance(prog, dict): status['progress'] = prog
            if phase: status['progress'] = dict(status.get('progress') or {}, phase=phase)
            status['progress']['bridge_s'] = round(time.monotonic() - t0, 1)
            if isinstance(budget, dict) and 'used_s' in budget:
                status['budget'] = dict(budget, used_before_s=budget['used_s'], job_s=status['progress']['bridge_s'], used_s=round(budget['used_s'] + status['progress']['bridge_s'], 1))
            with self.lock:
                write(self.status_path(job), status)
        except Exception as e:
            self.log(front='progress', job=job, error=str(e)[:100])

    def wait_live(self, p, job, status, budget, t0, cap):
        """p.wait(timeout=cap) in PROGRESS_POLL_S slices, publishing the job's progress between them; TimeoutExpired at the cap as before"""
        end = time.monotonic() + cap
        while True:
            left = end - time.monotonic()
            try: return p.wait(timeout=max(0.0, min(PROGRESS_POLL_S, left)))
            except subprocess.TimeoutExpired:
                if left <= PROGRESS_POLL_S: raise
                self.publish_progress(job, status, budget, t0)

    def reclaim_stale_lease(self, job, data, f):
        """#275 (case 3, 268-a2 failed in 7 s on the lease of 274-a): before it spawns job `job`, the bridge frees the lease a FINISHED job of any ticket left behind
        (its own release_job could not finish, e.g. a deploy was still in flight), through `hw.py release_orphan HOLDER` under this job's id. The skip-the-job
        alternative would only fail the next job later. Why it is safe: the bridge runs one job at a time and this job's script has not started; the lease must
        record a job id (one taken outside a job is never touched) whose status file does not say running; nothing is released while the agent still has a command
        queued or in flight (that wait is bounded by STALE_WAIT_S, then this job fails naming the commands, and release_orphan itself refuses again); and the
        release is the holder's own clean hand-back, which must succeed and leave the lease free, or this job is not started."""
        try:
            cur = hw._top()[1]
            holder = cur.get('job') if cur and cur.get('owner') else None
            if not holder or holder == job or hw.job_running(holder): return
        except (OSError, ValueError, hw.HwError): return              # unreadable: leave it, the job's own acquire says what is wrong
        end = time.monotonic() + STALE_WAIT_S; q = hw.queue()
        while q:
            if time.monotonic() > end or self.stopping.is_set():
                raise RuntimeError('the lease of the finished job %s cannot be released: console commands still unanswered: %s' % (holder, ', '.join(q)))
            self.stopping.wait(2.0); q = hw.queue()
        f.write('bridge: the lease of the finished job %s (%s) is stale: release_orphan\n' % (holder, cur['owner'])); f.flush()
        self.log(front='clean', job=job, stale_job=holder, holder=cur['owner'], event='stale lease: releasing')
        stop = time.time() + CLEAN_S
        env = dict(self.env(data['owner']), HW_JOB_ID=job, HW_JOB_END='%.3f' % stop, HW_JOB_SOFT='%.3f' % (stop - 10.0), HW_JOB='1')
        q = self.spawn([sys.executable, str(self.mod / 'tools' / 'hw.py'), 'release_orphan', holder], env=env, stdout=f, stderr=subprocess.STDOUT, **GROUP)
        try: rc = q.wait(timeout=CLEAN_S + 10.0)
        except subprocess.TimeoutExpired:
            self.kill_tree(q); rc = None
        finally: self.forget(q)
        left = hw._top()[1]
        if rc != 0 or (left and left.get('owner')):
            raise RuntimeError('the stale lease of %s was not released (release_orphan rc=%s): the console is not verified clean; not starting this job' % (holder, rc))

    def clean_lease(self, job, data, wt, status):
        """D-proc-97 (#145): whatever ended the job (rc 0, a failure, the budget kill), a lease it still holds is released here, through the same clean
        hand-back as a script's own release (main menu, one local player, virtual pads off). It runs as `hw.py release_job` under the job's own id while
        its status still says running, bounded by CLEAN_S; its console time is part of the job's. A CLEAN_FAILED line anywhere in the job's log (its own
        release, or this one) becomes status['clean_failed'], whatever rc says; never raises."""
        try:
            try:
                cur = hw._top()[1]
            except (OSError, ValueError, hw.HwError) as e:
                cur = None
                status['clean_failed'] = 'lease record unreadable after the job (%s): the console was not checked' % e
            if cur and cur.get('owner') and cur.get('job') == job:
                end = time.time() + CLEAN_S
                env = dict(self.env(data['owner']), HW_JOB_ID=job, HW_JOB_END='%.3f' % end, HW_JOB_SOFT='%.3f' % (end - 10.0), HW_JOB='1')
                root = self.mod
                if wt is not None:
                    env['HW_DATA_DIR'] = str(self.mod)
                    root = Path(wt)
                self.log(front='clean', job=job, holder=cur['owner'], event='lease still held after the job: releasing')
                with (self.jobs / (job + '.log')).open('a', encoding='utf-8') as f:
                    f.write('bridge: the job ended holding the lease (%s): release_job\n' % cur['owner']); f.flush()
                    q = self.spawn([sys.executable, str(root / 'tools' / 'hw.py'), 'release_job'], cwd=wt, env=env, stdout=f, stderr=subprocess.STDOUT, **GROUP)
                    try:
                        rc = q.wait(timeout=CLEAN_S + 10.0)
                    except subprocess.TimeoutExpired:
                        self.kill_tree(q); rc = None
                    finally:
                        self.forget(q)
                if rc != 0:
                    status['clean_failed'] = 'the bridge\'s release of the lease of %s ended rc=%s: the console was not verified clean' % (job, rc)
            line = self.clean_failed_line(job)
            if line:
                status['clean_failed'] = line
            if status.get('clean_failed'):
                self.log(front='clean', job=job, CLEAN_FAILED=status['clean_failed'])
        except Exception as e:
            status['clean_failed'] = 'clean-up of the lease failed in the bridge: %s: %s' % (type(e).__name__, e)

    def clean_failed_line(self, job):
        """the last `CLEAN_FAILED: ...` line of the job's log (the tail only), or ''"""
        path = self.jobs / (job + '.log')
        try:
            with path.open('rb') as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 200000))
                text = f.read().decode('utf-8', 'replace')
        except OSError:
            return ''
        lines = [l.strip() for l in text.splitlines() if l.startswith('CLEAN_FAILED')]
        return lines[-1][:300] if lines else ''

    def start(self):
        def loop(action):
            while not self.stopping.is_set():
                try:
                    action()
                except Exception as e:
                    self.log(front='worker', error=str(e))
                self.stopping.wait(0.5)
        for action in (self.scan, self.run_one):
            t = threading.Thread(target=loop, args=(action,), daemon=True)
            self.threads.append(t)
            t.start()

    def close(self):
        with self.lock:
            self.stopping.set()
            ps = list(self.processes)
        for p in ps:
            if p.poll() is None:
                p.terminate()
        for p in ps:
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        for t in self.threads:
            t.join(5)


def handler(bridge):
    class Handler(BaseHTTPRequestHandler):
        def log_request(self, code='-', size='-'):
            bridge.log(front='http', ip=self.client_address[0], method=getattr(self, 'command', None),
                       path=getattr(self, 'path', ''), status=code)

        def log_message(self, *args):
            pass  # pythonw has no stderr; all request auditing goes to bridge.log

        def do_GET(self):
            self.request_job()

        def do_POST(self):
            self.request_job()

        def request_job(self):
            code, result = 500, {'ok': False, 'error': 'bridge error'}
            try:
                if self.client_address[0] not in bridge.allowlist or not hmac.compare_digest(
                        self.headers.get('X-H720-Token', '').encode(), bridge.token.encode()):
                    code, result = 403, {'ok': False, 'error': 'forbidden'}
                elif self.command == 'GET' and self.path.startswith('/job/'):
                    result = bridge.status(self.path[len('/job/'):])
                    code = 200
                elif self.command == 'POST' and self.path == '/job':
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= MAX_BODY:
                        raise ValueError('body size must be 1..65536 bytes')
                    data = json.loads(self.rfile.read(length))
                    result = bridge.submit(data)
                    code = 202
                else:
                    code, result = 404, {'ok': False, 'error': 'unknown endpoint'}
            except FileNotFoundError:
                code, result = 404, {'ok': False, 'error': 'job not found'}
            except (ValueError, hw.HwError) as e:
                code, result = 400, {'ok': False, 'error': str(e)}
            except Exception as e:
                bridge.log(front='http_error', error=type(e).__name__)
            body = json.dumps(result).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def setup(self):
            super().setup()
            self.connection.settimeout(180)

    return Handler


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--agent-dir', default=os.environ.get('HW_AGENT_DIR', str(MOD.parent / 'agent')))
    a = p.parse_args(argv)
    try:
        bridge = Bridge(a.agent_dir)
    except (OSError, ValueError) as e:
        print('hw bridge refused to start: %s' % e, file=sys.stderr)
        return 1
    server = ThreadingHTTPServer(('0.0.0.0', 7721), handler(bridge))
    server.timeout = 0.5
    stamp = Path(__file__).stat().st_mtime_ns
    supervisor = MOD / 'tools' / 'agent_supervisor.pyw'
    supervisor_stamp = supervisor.stat().st_mtime_ns
    bridge.start()
    bridge.log(front='lifecycle', event='started')
    try:
        while (not (bridge.agent / 'stop.flag').exists() and Path(__file__).stat().st_mtime_ns == stamp
               and supervisor.stat().st_mtime_ns == supervisor_stamp):
            server.handle_request()
    except KeyboardInterrupt:
        pass
    finally:
        bridge.close()
        server.server_close()
        bridge.log(front='lifecycle', event='stopped')
    return 0


if __name__ == '__main__':
    sys.exit(main())
