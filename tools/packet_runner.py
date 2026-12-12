#!/usr/bin/env python3
"""packet_runner.py - task 070: one small, machine-checked code change by the local model (worker box llama-server).

A PACKET is a JSON file (packet_make, archived in #757, wrote the first families):
  id            name (state / result folder)
  task          what to change, in plain text
  files         the files the model may edit (repo-relative). A file that does not exist yet may be created.
  context       excerpts shown to the model: [{"path": "src/occ.c", "start": 100, "end": 140}] or [{"text": "..."}];
                each editable file is shown whole unless it has an excerpt here or is over "max_file_lines" (default 400)
  check         shell command, run in a scratch git worktree of the repo with the model's edit applied; must exit 0
  equivalence   optional second command (e.g. "the gcc -O2 build stays byte-identical"); must exit 0 too
  max_attempts  default 4          timeout   seconds per command, default 900
  base          commit the worktree is made from, default HEAD

Loop: ask the model for an edit -> apply it in the worktree (only `files` may change) -> run check, then equivalence ->
on failure send the output back and retry, up to max_attempts. The model answers with SEARCH/REPLACE blocks (default; small
local models do not count diff line numbers reliably), a unified diff in a ```diff block, or a whole file:
    FILE: src/occ.c
    <<<<<<< SEARCH
    exact old lines
    =======
    new lines
    >>>>>>> REPLACE

Result, in <out>/<id>/: state.json (resumable: a rerun continues at the next attempt, a finished packet is not rerun),
attempt-N.reply.txt / attempt-N.log (apply + command output), and result.diff (git diff of the passing edit, apply
with `git apply`) or failure.json. result.json has status pass | fail, attempts, seconds, sha256 of the diff.

usage: packet_runner.py run PACKET.json [--out DIR] [--repo DIR] [--url URL] [--model NAME]
       packet_runner.py chunk PACKET_DIR [--out DIR] [-k K | --slice A:B] [...]   K packets, each in its own process, then exit
       packet_runner.py status PACKET_DIR [--out DIR]
Exit status (run): 0 pass, 1 fail (attempts used up), 3 the model server could not be reached (nothing recorded: rerun).
Exit status (chunk): 0 when every packet it ran finished (pass or fail: both are results), 3 as above - so a worker box
job `packet_runner.py chunk ... --slice 0:4` is resumable and exits 0 exactly when its slice is done.
Model server: OpenAI-compatible chat completions; --url or $PACKET_LLM_URL (default http://127.0.0.1:8080/v1),
--model or $PACKET_LLM_MODEL (default "local"). Python standard library + git only."""
import argparse, glob, hashlib, json, os, re, shutil, signal, subprocess, sys, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deploy_safety as DS, sysutil                      # #393: win_flags (no console window), process-tree kill

SYSTEM = """You change source code in small, exact steps. Answer ONLY with edits, no explanation.
For each change write the file name, then a SEARCH/REPLACE block:

FILE: path/to/file
<<<<<<< SEARCH
(lines copied exactly from the file, enough of them to be unique)
=======
(the new lines)
>>>>>>> REPLACE

Rules: SEARCH text must match the file character for character. Change only the listed files. Keep every other line
as it is. To create a new file use an empty SEARCH part. Several blocks are allowed."""


def sh(cmd, cwd, timeout, env=None):
    """(exit status or None on timeout, combined output); the command's whole process group dies on timeout"""
    p = subprocess.Popen(cmd, shell=isinstance(cmd, str), cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                         start_new_session=(os.name != 'nt'), creationflags=DS.win_flags(0x200))      # 0x200 CREATE_NEW_PROCESS_GROUP (Windows only)
    try: out = p.communicate(timeout=timeout)[0]; rc = p.returncode
    except subprocess.TimeoutExpired:
        sysutil.kill_group(p)
        out = p.communicate()[0] + b'\n(timeout after %d s)' % timeout; rc = None
    return rc, out.decode(errors='replace')


def git(repo, *a, check=True):
    p = subprocess.run(['git', '-C', repo] + list(a), capture_output=True, text=True, creationflags=DS.win_flags())
    if check and p.returncode: raise RuntimeError('git %s: %s' % (' '.join(a), p.stderr.strip()[:300]))
    return p.stdout


# ---- the model's answer -> file edits ----
BLOCK = re.compile(r'<{5,} *SEARCH[^\n]*\n(.*?)\n?={5,}[^\n]*\n(.*?)\n?>{5,} *REPLACE', re.S)
FILE_LINE = re.compile(r'^(?:#+ *|\*\*)?(?:FILE|File|file) *: *`?([^\s`*]+)`?', re.M)


def parse_reply(text, files):
    """-> ('diff', text) or ('blocks', [(path, search, replace)]) or ('whole', [(path, content)]) or (None, why)"""
    m = re.search(r'```(?:diff|patch)\n(.*?)```', text, re.S)
    if m and re.search(r'^(--- |diff --git )', m.group(1), re.M): return 'diff', m.group(1)
    blocks = []
    for b in BLOCK.finditer(text):
        names = FILE_LINE.findall(text[:b.start()])
        path = names[-1] if names else (files[0] if len(files) == 1 else None)
        if path is None: return None, 'a SEARCH/REPLACE block has no "FILE: path" line before it'
        blocks.append((path, b.group(1), b.group(2)))
    if blocks: return 'blocks', blocks
    if re.search(r'^--- \S+.*\n\+\+\+ \S+.*\n@@ ', text, re.M): return 'diff', text[re.search(r'^(diff --git|--- )', text, re.M).start():]
    whole = re.findall(r'(?:FILE|File|file) *: *`?([^\s`*]+)`?\s*\n```[^\n]*\n(.*?)```', text, re.S)
    if whole: return 'whole', whole
    return None, 'no SEARCH/REPLACE block, ```diff block or "FILE: path" + fenced file found in the answer'


def apply_reply(wt, text, files):
    """apply to the worktree; -> None or the error text for the model"""
    kind, x = parse_reply(text, files)
    if kind is None: return x
    if kind == 'diff':
        paths = set(re.findall(r'^\+\+\+ (?:b/)?(\S+)', x, re.M)) - {'/dev/null'}
        if paths - set(files): return 'the diff touches files that are not editable: %s' % ', '.join(sorted(paths - set(files)))
        open(os.path.join(wt, '.packet.diff'), 'w').write(x if x.endswith('\n') else x + '\n')
        err = ''
        for opt in ([], ['--recount', '--ignore-whitespace'], ['--recount', '-C1', '--ignore-whitespace']):
            p = subprocess.run(['git', '-C', wt, 'apply'] + opt + ['.packet.diff'], capture_output=True, text=True, creationflags=DS.win_flags())
            if p.returncode == 0: break
            err = err or p.stderr
        os.unlink(os.path.join(wt, '.packet.diff'))
        return None if p.returncode == 0 else 'the diff does not apply:\n' + err.strip()[:1500]
    for item in x:
        path = re.sub(r'^(\./)+', '', item[0])
        if path not in files: return 'not an editable file: %s (editable: %s)' % (path, ', '.join(files))
        full = os.path.join(wt, path); old = open(full).read() if os.path.exists(full) else ''
        if kind == 'whole': new = item[1]
        else:
            s, r = item[1], item[2]
            if s.strip() == '': new = r + '\n' if not old else None
            elif old.count(s) == 1: new = old.replace(s, r)
            else:                                   # tolerate differences in trailing blanks / indentation of the whole block
                new = None; ol = old.split('\n'); sl = [l.rstrip() for l in s.split('\n')]
                hits = [i for i in range(len(ol) - len(sl) + 1) if [l.rstrip() for l in ol[i:i + len(sl)]] == sl] or \
                       [i for i in range(len(ol) - len(sl) + 1) if [l.strip() for l in ol[i:i + len(sl)]] == [l.strip() for l in sl]]
                if len(hits) == 1: new = '\n'.join(ol[:hits[0]] + r.split('\n') + ol[hits[0] + len(sl):])
                n = old.count(s) or len(hits)
            if new is None:
                return ('SEARCH text for %s %s. Copy the lines exactly from the file.\nSEARCH was:\n%s' %
                        (path, 'is empty but the file exists' if s.strip() == '' else 'matches %d places (must be exactly 1)' % n, s[:600]))
        os.makedirs(os.path.dirname(full) or '.', exist_ok=True)
        open(full, 'w').write(new)
    return None


# ---- prompt ----
def numbered(lines, first): return ''.join('%5d  %s\n' % (first + i, l) for i, l in enumerate(lines))


def build_prompt(pk, wt):
    out = ['TASK\n' + pk['task'].strip(), 'EDITABLE FILES: ' + ', '.join(pk['files'])]
    excerpted = set()
    for c in pk.get('context', []):
        if 'text' in c: out.append('CONTEXT\n' + c['text'].strip()); continue
        p = os.path.join(wt, c['path'])
        if not os.path.exists(p): continue
        ls = open(p, errors='replace').read().split('\n'); a = max(1, c.get('start', 1)); b = min(len(ls), c.get('end', len(ls)))
        out.append('FILE %s, lines %d-%d (the numbers at the left are NOT part of the file)\n%s' % (c['path'], a, b, numbered(ls[a - 1:b], a)))
        excerpted.add(c['path'])
    for f in pk['files']:
        p = os.path.join(wt, f)
        if f in excerpted: continue
        if not os.path.exists(p): out.append('FILE %s does not exist yet: create it (empty SEARCH part).' % f); continue
        ls = open(p, errors='replace').read().split('\n')
        if len(ls) <= pk.get('max_file_lines', 400): out.append('FILE %s (whole)\n%s' % (f, '\n'.join(ls)))
        else: out.append('FILE %s has %d lines; only the excerpts above are shown.' % (f, len(ls)))
    out.append('The change is accepted when this command exits 0: %s' % pk['check'] +
               ('\nand this one too: %s' % pk['equivalence'] if pk.get('equivalence') else ''))
    return '\n\n'.join(out)


def ask(url, model, messages, temperature, max_tokens, timeout):
    """-> the answer text; raises ConnectionError when the server cannot be reached (after retries)"""
    body = json.dumps(dict(model=model, messages=messages, temperature=temperature, max_tokens=max_tokens, stream=False)).encode()
    last = None
    for wait in (0, 5, 20, 60):
        time.sleep(wait if not os.environ.get('PACKET_NO_WAIT') else 0)
        try:
            rq = urllib.request.Request(url.rstrip('/') + '/chat/completions', body, {'Content-Type': 'application/json'})
            with urllib.request.urlopen(rq, timeout=timeout) as r: d = json.load(r)
            return d['choices'][0]['message'].get('content') or ''
        except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
            last = e
            if isinstance(e, urllib.error.HTTPError) and e.code < 500: break      # a request the server refuses will not get better
    raise ConnectionError('model server %s: %s' % (url, last))


# ---- one packet ----
def tail(s, n=3500):
    return s if len(s) <= n else '(... %d characters cut ...)\n' % (len(s) - n) + s[-n:]


def run_packet(pkf, a):
    pk = json.load(open(pkf)); pid = pk.get('id') or os.path.splitext(os.path.basename(pkf))[0]
    for k in ('task', 'files', 'check'):
        if not pk.get(k): sys.exit('packet %s: missing "%s"' % (pkf, k))
    repo = os.path.abspath(a.repo or pk.get('repo') or git(os.path.dirname(os.path.abspath(pkf)) or '.', 'rev-parse', '--show-toplevel').strip())
    out = os.path.join(os.path.abspath(a.out), pid); os.makedirs(out, exist_ok=True)
    stf = os.path.join(out, 'state.json')
    st = json.load(open(stf)) if os.path.exists(stf) else dict(id=pid, status='running', attempt=0, history=[], seconds=0.0)
    if st['status'] in ('pass', 'fail'):
        print('packet %s: already %s (%d attempts)' % (pid, st['status'], st['attempt'])); return 0 if st['status'] == 'pass' else 1

    def save():
        open(stf + '.tmp', 'w').write(json.dumps(st, indent=1)); os.replace(stf + '.tmp', stf)
    wt = os.path.join(out, 'wt'); base = st.setdefault('base', git(repo, 'rev-parse', pk.get('base', 'HEAD')).strip())
    if os.path.exists(wt): git(repo, 'worktree', 'remove', '--force', wt, check=False); shutil.rmtree(wt, ignore_errors=True)
    git(repo, 'worktree', 'prune'); git(repo, 'worktree', 'add', '--detach', wt, base)
    env = dict(os.environ, PACKET_WT=wt, PACKET_OUT=out, PACKET_REPO=repo, PACKET_TMP=os.path.join(out, 'tmp'))
    nmax = int(pk.get('max_attempts', 4)); tmo = float(pk.get('timeout', 900)); t0 = time.time(); rc = 1
    try:
        prompt = build_prompt(pk, wt)
        while st['attempt'] < nmax:
            n = st['attempt'] + 1
            msgs = [dict(role='system', content=SYSTEM), dict(role='user', content=prompt)]
            for h in st['history'][-2:]:                            # the last two failures: enough to steer, bounded context
                msgs += [dict(role='assistant', content=open(os.path.join(out, h['reply'])).read()),
                         dict(role='user', content='That did not work (attempt %d of %d).\n%s\n\nAnswer again with corrected SEARCH/REPLACE blocks '
                                                   'against the ORIGINAL file (your previous edit was discarded).' % (h['attempt'], nmax, h['feedback']))]
            try: reply = ask(a.url, a.model, msgs, min(0.2 + 0.2 * (n - 1), 1.0), int(pk.get('max_tokens', 4096)), a.llm_timeout)
            except ConnectionError as e:
                if 'HTTP Error 4' not in str(e):                                # unreachable / 5xx: not the packet's fault
                    print('packet %s: %s (attempt %d not used; rerun)' % (pid, e, n)); rc = 3; return rc
                # 4xx = the request is refused, in practice the prompt exceeds the model's context (history of whole-file replies):
                # retry once with only the last failure and its reply cut short; still refused -> a failed attempt, not a stop
                msgs = [dict(role='system', content=SYSTEM), dict(role='user', content=prompt)]
                for h in st['history'][-1:]:
                    msgs += [dict(role='assistant', content=open(os.path.join(out, h['reply'])).read()[:2500]),
                             dict(role='user', content='That did not work (attempt %d of %d).\n%s\n\nAnswer again with corrected SEARCH/REPLACE '
                                                       'blocks against the ORIGINAL file.' % (h['attempt'], nmax, h['feedback'][-1500:]))]
                try: reply = ask(a.url, a.model, msgs, min(0.2 + 0.2 * (n - 1), 1.0), int(pk.get('max_tokens', 4096)), a.llm_timeout)
                except ConnectionError as e2:
                    if 'HTTP Error 4' not in str(e2): print('packet %s: %s (attempt %d not used; rerun)' % (pid, e2, n)); rc = 3; return rc
                    reply = ''; print('packet %s: attempt %d refused by the server (%s): prompt too large' % (pid, n, e2), flush=True)
            open(os.path.join(out, 'attempt-%d.reply.txt' % n), 'w').write(reply)
            git(wt, 'checkout', '-q', '--', '.'); git(wt, 'clean', '-fdq'); shutil.rmtree(env['PACKET_TMP'], ignore_errors=True); os.makedirs(env['PACKET_TMP'])
            log = []; fb = apply_reply(wt, reply, pk['files']); stage = 'apply'
            if fb is None:
                changed = [l[3:] for l in git(wt, 'status', '--porcelain', '--untracked-files=all').splitlines()]
                if not changed: fb = 'the edit changes nothing'
                elif set(changed) - set(pk['files']): fb = 'files changed that are not editable: %s' % ', '.join(sorted(set(changed) - set(pk['files'])))
            if fb is None:
                for stage, cmd in (('check', pk['check']), ('equivalence', pk.get('equivalence'))):
                    if not cmd: continue
                    crc, cout = sh(cmd, wt, tmo, env); log.append('$ %s\n%s\n(exit %s)\n' % (cmd, cout, crc))
                    if crc != 0:
                        fb = 'The %s command failed (%s):\n$ %s\n%s' % (stage, 'timeout' if crc is None else 'exit %d' % crc, cmd, tail(cout)); break
            open(os.path.join(out, 'attempt-%d.log' % n), 'w').write('\n'.join(log) if log else (fb or '') + '\n')
            st['attempt'] = n; st['seconds'] += time.time() - t0; t0 = time.time()
            if fb is None:
                git(wt, 'add', '-N', '--', *[f for f in pk['files'] if os.path.exists(os.path.join(wt, f))])                # (a created file shows in the diff)
                d = git(wt, 'diff', '--', *pk['files']); open(os.path.join(out, 'result.diff'), 'w').write(d)
                st['status'] = 'pass'; save(); rc = 0
                print('packet %s: PASS at attempt %d (%d diff lines)' % (pid, n, d.count('\n'))); break
            st['history'].append(dict(attempt=n, reply='attempt-%d.reply.txt' % n, stage=stage, feedback=fb)); save()
            print('packet %s: attempt %d failed at %s' % (pid, n, stage), flush=True)
        else:
            st['status'] = 'fail'; save()
            json.dump(dict(id=pid, attempts=st['attempt'], last_stage=st['history'][-1]['stage'] if st['history'] else None,
                           last_feedback=st['history'][-1]['feedback'] if st['history'] else None), open(os.path.join(out, 'failure.json'), 'w'), indent=1)
            print('packet %s: FAIL after %d attempts' % (pid, st['attempt']))
        d = open(os.path.join(out, 'result.diff'), 'rb').read() if rc == 0 else b''
        json.dump(dict(id=pid, status=st['status'], attempts=st['attempt'], seconds=round(st['seconds'], 1), base=base,
                       diff_sha256=hashlib.sha256(d).hexdigest() if d else None), open(os.path.join(out, 'result.json'), 'w'), indent=1)
        return rc
    finally:
        git(repo, 'worktree', 'remove', '--force', wt, check=False); shutil.rmtree(wt, ignore_errors=True); git(repo, 'worktree', 'prune', check=False)
        shutil.rmtree(env['PACKET_TMP'], ignore_errors=True)


def packets(d): return sorted(glob.glob(os.path.join(d, '*.json')))


def status_of(pkf, out):
    pid = json.load(open(pkf)).get('id') or os.path.splitext(os.path.basename(pkf))[0]
    f = os.path.join(out, pid, 'state.json')
    return pid, (json.load(open(f)) if os.path.exists(f) else dict(status='pending', attempt=0))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('cmd', choices=('run', 'chunk', 'status')); ap.add_argument('target', help='PACKET.json (run) or the packet folder (chunk, status)')
    ap.add_argument('--out', default='telemetry/packets', help='state / result root (default telemetry/packets)')
    ap.add_argument('--repo', help='git repository the packet applies to (default: the packet\'s "repo", else the repo holding the packet file)')
    ap.add_argument('--url', default=os.environ.get('PACKET_LLM_URL', 'http://127.0.0.1:8080/v1'))
    ap.add_argument('--model', default=os.environ.get('PACKET_LLM_MODEL', 'local'))
    ap.add_argument('--llm-timeout', type=float, default=1800, help='seconds for one model answer (default 1800)')
    ap.add_argument('-k', type=int, help='chunk: run at most K unfinished packets')
    ap.add_argument('--slice', help='chunk: only packets A:B of the name-sorted list (a fixed job: finished ones are skipped)')
    a = ap.parse_args()
    if a.cmd == 'run': sys.exit(run_packet(a.target, a))
    ps = packets(a.target)
    if a.cmd == 'status':
        for p in ps:
            pid, st = status_of(p, a.out); print('%-8s %d  %s' % (st['status'], st['attempt'], pid))
        sys.exit(0)
    if a.slice: lo, hi = (int(x) if x else None for x in a.slice.split(':')); ps = ps[lo:hi]
    todo = [p for p in ps if status_of(p, a.out)[1]['status'] not in ('pass', 'fail')][:a.k]
    for p in todo:                                              # one packet per process: a crash or a leak ends with it
        rc = subprocess.call([sys.executable, os.path.abspath(__file__), 'run', p, '--out', a.out, '--url', a.url, '--model', a.model,
                              '--llm-timeout', str(a.llm_timeout)] + (['--repo', a.repo] if a.repo else []))
        if rc not in (0, 1): print('chunk: stopped at %s (exit %d)' % (os.path.basename(p), rc)); sys.exit(3 if rc == 3 else 2)
    n = [status_of(p, a.out)[1]['status'] for p in ps]
    print('chunk: ran %d; of %d packets: %d pass, %d fail, %d left' % (len(todo), len(ps), n.count('pass'), n.count('fail'), len(ps) - n.count('pass') - n.count('fail')))
    sys.exit(0)


if __name__ == '__main__':
    main()
