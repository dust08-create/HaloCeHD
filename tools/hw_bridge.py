#!/usr/bin/env python3
"""Windows-side stdlib bridge. Mailbox/lease authority remains tools/hw.py.

Requires agent/bridge_token.txt; optional bridge.json: {"allowlist": ["<client address>"]}.
Agent directory defaults to ../agent (HW_AGENT_DIR overrides it for isolated tests).
"""
import argparse
from collections import deque
from datetime import datetime, timezone
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid

import hw

MOD = Path(__file__).resolve().parent.parent
ID = re.compile(r'[A-Za-z0-9_-]{1,100}')
MAX_BODY = 65536


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def read(path):
    with path.open(encoding='utf-8') as f:
        return json.load(f)


def write(path, data):
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    with tmp.open('w', encoding='utf-8') as f:
        json.dump(data, f)
    os.replace(tmp, path)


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
        # A prior process may have sent writes. Never replay an interrupted job.
        hw.AG = str(self.agent)
        for path in self.jobs.glob('*.status.json'):
            status = read(path)
            if status.get('state') == 'running':
                status.update(state='failed', rc=None, finished=now(), error='bridge restarted; outcome unknown; inspect hw inflight/state')
                write(path, status)
                if status.get('budget'):                 # #71: charge it up to its log's last write
                    log = self.jobs / (status['id'] + '.log')
                    end = log.stat().st_mtime if log.exists() else time.time()
                    start = datetime.fromisoformat(status['started']).timestamp() if status.get('started') else end
                    hw.log('job', 'end', {'job': status['id'], 'ticket': status['budget']['ticket']}, {'rc': None, 'bridge_restart': True},
                           seconds=round(max(0.0, end - start), 1))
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

    def log(self, **data):
        with self.lock, (self.agent / 'bridge.log').open('a', encoding='utf-8') as f:
            f.write(json.dumps(dict(time=now(), **data)) + '\n')

    def script(self, name):
        if not isinstance(name, str) or '\\' in name:
            raise ValueError('script not allowed')
        path = (self.mod / name).resolve()
        measure = self.mod / 'tools' / 'measure'
        allowed = name in ('tools/soak.py', 'tools/hw.py') or (
            name.startswith('tools/measure/') and path.parent == measure and path.suffix == '.py')
        if not allowed or not path.is_file() or not path.is_relative_to(self.mod / 'tools'):
            raise ValueError('script not allowed')
        return path

    def validate(self, data, local=False, hw_request=False):
        if not isinstance(data, dict):
            raise ValueError('JSON object required')
        owner = data.get('owner')
        if not isinstance(owner, str) or not ID.fullmatch(owner) or (owner.casefold() == 'pm' and not local):
            raise ValueError('invalid owner (pm is file-front-door only)')
        args = data.get('args', [])
        if not isinstance(args, list) or not all(isinstance(a, str) and '\x00' not in a for a in args):
            raise ValueError('args must be an array of strings')
        # Ownership and mailbox paths are supplied by the bridge, never by argv.
        forbidden = ('--owner', '--agent-dir', '--lease')
        if hw_request or data.get('script') != 'tools/hw.py':
            forbidden += ('--token',)
        if any(a.startswith('--') and a != '--' and
               any(option.startswith(a.split('=', 1)[0]) for option in forbidden) for a in args):
            raise ValueError('owner/token/mailbox overrides are not allowed in args')
        script = 'tools/hw.py' if hw_request else data.get('script')
        path = self.script(script)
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
                self.script(nested)
        return path, args

    def env(self, owner):
        env = dict(os.environ, HW_AGENT_DIR=str(self.agent), HW_OWNER=owner)
        for key in ('HW_TOKEN', 'HW_LEASE', 'HW_RUN', 'HW_DEADLINE', 'HW_JOB'):   # (HW_JOB: job runners set it for their own children)
            env.pop(key, None)
        return env

    def spawn(self, command, **kwargs):
        with self.lock:
            if self.stopping.is_set():
                raise RuntimeError('bridge is stopping')
            p = subprocess.Popen(command, cwd=self.mod, **kwargs)
            self.processes.add(p)
            return p

    def forget(self, p):
        with self.lock:
            self.processes.discard(p)

    def hw(self, data):
        path, args = self.validate(data, hw_request=True)
        budget = data.get('budget', 150)
        if isinstance(budget, bool) or not isinstance(budget, (float, int)) or not math.isfinite(budget) or not 0 < budget <= 160:
            raise ValueError('budget must be 0 < seconds <= 160')
        token = data.get('token', '')
        if not isinstance(token, str):
            raise ValueError('token must be a lease token string')
        # The request budget is the single authority for the subprocess timeout.
        if '--budget' in args:
            raise ValueError('supply budget as the request budget field')
        env = self.env(data['owner'])
        env['HW_TOKEN'] = token
        p = self.spawn([sys.executable, str(path), '--budget', str(budget)] + args,
                       env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            try:
                out, _ = p.communicate(timeout=budget + 10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.communicate()
                return dict(ok=False, rc=p.returncode, sent=True, outcome='unknown', error='hw timed out; inspect inflight/state before retrying')
            result = json.loads(out)
            if not isinstance(result, dict):
                raise ValueError('hw returned a non-object')
            return dict(result, rc=p.returncode)
        finally:
            self.forget(p)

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
                    os.replace(path, self.old / (job + '.duplicate-' + uuid.uuid4().hex + '.json'))
                    self.log(front='file', job=job, accepted=False, error='duplicate id')
                    continue
                os.replace(path, claimed)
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
            data = read(self.old / (job + '.json'))
            path, args = self.validate(data, local=True)
            try:
                budget = hw.budget_gate(job, data)       # #71 (D-proc-88): the ticket's console minutes
            except hw.HwError as e:
                hw.log('job', 'refused', {'job': job}, str(e))
                status.update(state='failed', finished=now(), error=str(e), budget='refused')
                write(self.status_path(job), status)
                return
            status.update(state='running', started=now(), budget=budget)
            write(self.status_path(job), status)
        p = None; t0 = time.time(); cap = budget['cap_s']
        hw.log('job', 'start', {'job': job, 'ticket': budget['ticket'], 'cap': cap}, budget)
        try:
            with (self.jobs / (job + '.log')).open('a', encoding='utf-8') as f:
                env = dict(self.env(data['owner']), HW_JOB_ID=job, HW_JOB_END='%.3f' % (t0 + cap))
                p = self.spawn([sys.executable, str(path)] + args, env=env, stdout=f, stderr=subprocess.STDOUT)
                try:
                    rc = p.wait(timeout=cap)
                except subprocess.TimeoutExpired:
                    p.terminate()
                    try:
                        p.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        p.kill(); p.wait()
                    rc = None
                    status['error'] = 'stopped at the ticket budget (%.0f s left of #%s); check hw inflight / state' % (cap, budget['ticket'])
            status.update(state='done' if rc == 0 else 'failed', rc=rc)
        except Exception as e:
            status.update(state='failed', error=str(e))
        finally:
            if p is not None:
                self.forget(p)
            status['finished'] = now()
            hw.log('job', 'end', {'job': job, 'ticket': budget['ticket']}, {'rc': status.get('rc')}, seconds=round(time.time() - t0, 1))
            with self.lock:
                write(self.status_path(job), status)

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
                elif self.command == 'POST' and self.path in ('/hw', '/job'):
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= MAX_BODY:
                        raise ValueError('body size must be 1..65536 bytes')
                    data = json.loads(self.rfile.read(length))
                    result = bridge.hw(data) if self.path == '/hw' else bridge.submit(data)
                    code = 200 if self.path == '/hw' else 202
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
