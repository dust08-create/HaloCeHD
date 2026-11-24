#!/usr/bin/env python3
"""test_packet_runner.py - task 070: tools/packet_runner.py against a stub model (a local HTTP server that returns canned
answers in order and records what it was asked), in a throw-away git repository. No LLM, no network.
usage: python3 tests/test_packet_runner.py [--real]
  --real  also runs the real 'clang' packet for src/seam_skin.c in THIS repository with a canned correct answer (needs
          clang + the pinned gcc; two gcc builds of the C module): the family's CHECK and EQUIVALENCE commands end to end."""
import http.server, json, os, shutil, subprocess, sys, tempfile, threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNNER = os.path.join(ROOT, 'tools', 'packet_runner.py')
# Missing source used only in a synthetic packet fixture.
REFCHECK_FIXTURES = {'src/m.c', 'a/add.c', 'b/add.c', 'a/other.c', 'b/other.c'}
fails = []


def check(name, ok, info=''):
    print('  %-86s %s %s' % (name, 'OK' if ok else 'FAIL', info if not ok else ''))
    if not ok: fails.append(name)


class Stub(http.server.BaseHTTPRequestHandler):
    replies = []; asked = []; down = False
    def do_POST(s):
        body = json.loads(s.rfile.read(int(s.headers['Content-Length']))); Stub.asked.append(body)
        if not Stub.replies and Stub.down: s.send_response(503); s.send_header('Content-Length', '0'); s.end_headers(); return
        text = Stub.replies.pop(0) if Stub.replies else 'I have no idea.'
        d = json.dumps(dict(choices=[dict(message=dict(role='assistant', content=text))])).encode()
        s.send_response(200); s.send_header('Content-Type', 'application/json'); s.send_header('Content-Length', str(len(d))); s.end_headers(); s.wfile.write(d)
    def log_message(s, *a): pass


def serve():
    srv = http.server.HTTPServer(('127.0.0.1', 0), Stub); threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, 'http://127.0.0.1:%d/v1' % srv.server_address[1]


def run(args, url, cwd):
    p = subprocess.run([sys.executable, RUNNER] + args + ['--url', url], cwd=cwd, capture_output=True, text=True, env=dict(os.environ, PACKET_NO_WAIT='1'))
    return p.returncode, p.stdout + p.stderr


SR = 'FILE: %s\n<<<<<<< SEARCH\n%s\n=======\n%s\n>>>>>>> REPLACE\n'
GOOD = SR % ('add.c', '    return a - b;', '    return a + b;')


def main():
    srv, url = serve()
    tmp = tempfile.mkdtemp(prefix='pkt_'); repo = os.path.join(tmp, 'repo'); os.makedirs(repo); out = os.path.join(tmp, 'out'); pk = os.path.join(tmp, 'in'); os.makedirs(pk)
    g = lambda *a: subprocess.run(['git', '-C', repo] + list(a), check=True, capture_output=True, text=True).stdout
    open(os.path.join(repo, 'add.c'), 'w').write('int add(int a, int b)\n{\n    return a - b;\n}\n')
    open(os.path.join(repo, 'other.c'), 'w').write('int other(void) { return 1; }\n')
    open(os.path.join(repo, 't.c'), 'w').write('int add(int, int);\nint main(void) { return add(2, 3) == 5 ? 0 : 1; }\n')
    g('init', '-q'); g('add', '.'); g('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'base')
    CHECK = 'cc -o "$PACKET_TMP/t" add.c t.c && "$PACKET_TMP/t"'

    def packet(name, **kw):
        d = dict(task='add() must return the sum.', files=['add.c'], check=CHECK, max_attempts=3, repo=repo); d.update(kw)
        p = os.path.join(pk, name + '.json'); json.dump(d, open(p, 'w')); return p
    st = lambda name: json.load(open(os.path.join(out, name, 'state.json')))

    print('== retry with feedback, SEARCH/REPLACE answer')
    p = packet('a1'); Stub.asked.clear()
    Stub.replies[:] = [SR % ('add.c', '    return a  -  b;', '    return a + b;'),       # SEARCH that is not in the file
                       SR % ('add.c', '    return a - b;', '    return a * b;'),                               # applies, check fails
                       'Sure! Here is the fix:\n\n' + GOOD + '\nThat should work.']
    rc, o = run(['run', p, '--out', out], url, tmp)
    check('pass at the third attempt, exit 0', rc == 0 and st('a1')['status'] == 'pass' and st('a1')['attempt'] == 3, (rc, o[-300:]))
    d = open(os.path.join(out, 'a1', 'result.diff')).read()
    check('result.diff is the passing edit and applies to the repository', '+    return a + b;' in d and '-    return a - b;' in d and
          subprocess.run(['git', '-C', repo, 'apply', '--check', os.path.join(out, 'a1', 'result.diff')]).returncode == 0)
    check('the repository itself is untouched, the scratch worktree is gone', g('status', '--porcelain') == '' and not os.path.exists(os.path.join(out, 'a1', 'wt')) and
          'a1' not in g('worktree', 'list'))
    m2 = Stub.asked[1]['messages']; m3 = Stub.asked[2]['messages']
    check('attempt 2 is told why the SEARCH did not apply', 'must be exactly 1' in m2[-1]['content'] and m2[-2]['role'] == 'assistant', m2[-1]['content'][:120])
    check('attempt 3 is given the check command\'s failure', 'check command failed (exit 1)' in m3[-1]['content'], m3[-1]['content'][:120])
    check('the prompt carries the task, the file and the check', all(x in Stub.asked[0]['messages'][1]['content'] for x in ('must return the sum', 'return a - b;', 'cc -o')))
    check('temperature rises with the attempts', [round(x['temperature'], 1) for x in Stub.asked] == [0.2, 0.4, 0.6])
    rc, o = run(['run', p, '--out', out], url, tmp); check('a finished packet is not rerun', rc == 0 and 'already pass' in o and len(Stub.asked) == 3, o)

    print('== unified diff answer; whole-file answer; a created file')
    p = packet('a2'); Stub.replies[:] = ['```diff\n--- a/add.c\n+++ b/add.c\n@@ -1,4 +1,4 @@\n int add(int a, int b)\n {\n-    return a - b;\n+    return a + b;\n }\n```\n']
    rc, o = run(['run', p, '--out', out], url, tmp); check('```diff block applied, pass at attempt 1', rc == 0 and st('a2')['attempt'] == 1, o[-200:])
    p = packet('a3'); Stub.replies[:] = ['FILE: add.c\n```c\nint add(int a, int b)\n{\n    return b + a;\n}\n```\n']
    rc, o = run(['run', p, '--out', out], url, tmp); check('whole file answer applied', rc == 0 and 'return b + a' in open(os.path.join(out, 'a3', 'result.diff')).read(), o[-200:])
    p = packet('a4', files=['new.c'], check='test -f new.c && grep -q hello new.c', task='create new.c')
    Stub.replies[:] = ['FILE: new.c\n<<<<<<< SEARCH\n=======\n/* hello */\n>>>>>>> REPLACE\n']
    rc, o = run(['run', p, '--out', out], url, tmp); check('a new file: created, in result.diff', rc == 0 and '+/* hello */' in open(os.path.join(out, 'a4', 'result.diff')).read(), o[-200:])

    print('== only the listed files; equivalence; failure record')
    p = packet('b1', max_attempts=2); Stub.asked.clear()
    Stub.replies[:] = [GOOD + SR % ('other.c', 'return 1;', 'return 2;'), '```diff\n--- a/other.c\n+++ b/other.c\n@@ -1 +1 @@\n-int other(void) { return 1; }\n+int other(void) { return 2; }\n```']
    rc, o = run(['run', p, '--out', out], url, tmp); f = json.load(open(os.path.join(out, 'b1', 'failure.json')))
    check('edits outside `files` are refused (blocks and diff), packet fails after max_attempts, exit 1', rc == 1 and st('b1')['status'] == 'fail' and
          'not an editable file' in Stub.asked[1]['messages'][-1]['content'] and 'not editable' in f['last_feedback'] and not os.path.exists(os.path.join(out, 'b1', 'result.diff')), (rc, f))
    p = packet('b2', max_attempts=2, equivalence='grep -q "a + b" add.c || { echo "output differs from the base build"; exit 1; }'); Stub.asked.clear()
    Stub.replies[:] = [SR % ('add.c', '    return a - b;', '    return b + a;'), GOOD]
    rc, o = run(['run', p, '--out', out], url, tmp)
    check('check passes but equivalence fails -> retried with its output; then pass', rc == 0 and st('b2')['attempt'] == 2 and
          'equivalence command failed' in Stub.asked[1]['messages'][-1]['content'] and 'differs from the base build' in Stub.asked[1]['messages'][-1]['content'])
    p = packet('b3', check='sleep 30', timeout=1, max_attempts=1); Stub.replies[:] = [GOOD]
    rc, o = run(['run', p, '--out', out], url, tmp); check('a check that hangs is killed at the timeout and counts as a failure', rc == 1 and 'timeout' in st('b3')['history'][0]['feedback'])

    print('== resume: the server goes away mid-packet')
    p = packet('c1'); Stub.replies[:] = [SR % ('add.c', '    return a - b;', '    return a * b;')]; Stub.down = True   # (503 once the canned answers are used up)
    rc, o = run(['run', p, '--out', out], url, tmp); Stub.down = False
    check('server fails after attempt 1: exit 3, attempt 1 recorded, attempt 2 not used', rc == 3 and st('c1')['attempt'] == 1 and st('c1')['status'] == 'running', (rc, o[-200:]))
    rc, o = run(['run', p, '--out', out], 'http://127.0.0.1:9/v1', tmp)
    check('server unreachable: exit 3 again, state unchanged', rc == 3 and st('c1')['attempt'] == 1, (rc, o[-200:]))
    Stub.asked.clear(); Stub.replies[:] = [GOOD]; rc, o = run(['run', p, '--out', out], url, tmp)
    check('rerun continues at attempt 2 with attempt 1\'s failure in the conversation, passes', rc == 0 and st('c1')['attempt'] == 2 and
          len(Stub.asked) == 1 and 'a * b' in Stub.asked[0]['messages'][2]['content'] and 'check command failed' in Stub.asked[0]['messages'][3]['content'], (rc, o[-200:]))

    print('== chunk: K packets per job, one process each')
    pk2 = os.path.join(tmp, 'in2'); os.makedirs(pk2); out2 = os.path.join(tmp, 'out2')
    for i in range(5): shutil.copy(packet('a1'), os.path.join(pk2, 'p%d.json' % i))
    for i in range(5): d = json.load(open(os.path.join(pk2, 'p%d.json' % i))); d['id'] = 'p%d' % i; d['max_attempts'] = 1; json.dump(d, open(os.path.join(pk2, 'p%d.json' % i), 'w'))
    Stub.replies[:] = [GOOD, 'nonsense', GOOD, GOOD, GOOD]
    rc, o = run(['chunk', pk2, '--out', out2, '--slice', '0:2'], url, tmp)
    check('--slice 0:2 runs p0, p1 (one fails: still a result) and exits 0', rc == 0 and '1 pass, 1 fail, 0 left' in o, o[-200:])
    rc, o = run(['chunk', pk2, '--out', out2, '--slice', '0:2'], url, tmp); check('the same job again (reboot): nothing to do, exit 0', rc == 0 and 'ran 0' in o, o[-200:])
    rc, o = run(['chunk', pk2, '--out', out2, '-k', '2'], url, tmp); check('-k 2 runs the next two unfinished packets', rc == 0 and 'ran 2' in o and '3 pass, 1 fail, 1 left' in o, o[-200:])
    rc, o = run(['chunk', pk2, '--out', out2, '-k', '2'], 'http://127.0.0.1:9/v1', tmp); check('chunk with the server down: exit 3, packet still pending', rc == 3, (rc, o[-200:]))
    rc, o = run(['status', pk2, '--out', out2], url, tmp); check('status lists every packet', o.split() == ['pass', '1', 'p0', 'fail', '1', 'p1', 'pass', '1', 'p2', 'pass', '1', 'p3', 'pending', '0', 'p4'], o)

    print('== packet_check host-test: a weak test is rejected by the mutation check, a real one passes')
    hr = os.path.join(tmp, 'h'); os.makedirs(os.path.join(hr, 'tools')); os.makedirs(os.path.join(hr, 'src'))
    for f in ('packet_check.py', 'build_c.py'): shutil.copy(os.path.join(ROOT, 'tools', f), os.path.join(hr, 'tools'))
    open(os.path.join(hr, 'src', 'm.c'), 'w').write('static int clampi(int v, int lo, int hi);\n/* 1-based position of v in lo..hi, 0 outside */\nstatic int clampi(int v, int lo, int hi)\n{\n    if (v < lo) return 0;\n    if (v > hi) return 0;\n    return v - lo + 1;\n}\n')
    T = '#include <stdio.h>\n#include "fut.inc"\nint main(void) { %s return 0; }\n'
    hc = lambda body: (open(os.path.join(hr, 't.c'), 'w').write(T % body), subprocess.run([sys.executable, os.path.join(hr, 'tools', 'packet_check.py'), 'host-test', '--src', 'src/m.c',
                       '--func', 'clampi', '--test', 't.c'], capture_output=True, text=True))[1]
    q = hc('if (clampi(5, 0, 9) != 6) return 1;')
    check('weak test (one mid-range case): rejected, surviving mutants listed', q.returncode == 1 and 'mutants killed' in q.stdout and 'line ' in q.stdout, q.stdout[-300:])
    q = hc('if (clampi(5, 2, 9) != 4 || clampi(1, 2, 9) != 0 || clampi(10, 2, 9) != 0 || clampi(2, 2, 9) != 1 || clampi(9, 2, 9) != 8) return 1;')
    check('boundary test: passes with enough mutants killed', q.returncode == 0, q.stdout[-300:])
    q = hc('if (clampi(5, 0, 9) != 5) return 1;'); check('a test that fails on the real function is rejected', q.returncode == 1 and 'does not pass' in q.stdout, q.stdout[-200:])

    if '--real' in sys.argv:
        print('== real packet: clang portability of src/seam_skin.c (canned answer), CHECK + EQUIVALENCE')
        rin = os.path.join(tmp, 'rin'); rout = os.path.join(tmp, 'rout')
        subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'packet_make.py'), 'clang', '--file', 'src/seam_skin.c', '--out', rin], cwd=ROOT, capture_output=True, text=True)
        ps = [f for f in os.listdir(rin)] if os.path.isdir(rin) else []
        check('packet_make clang wrote the seam_skin packet', ps == ['clang-01-seam_skin.json'], ps)
        if ps:
            d = json.load(open(os.path.join(rin, ps[0]))); src = open(os.path.join(ROOT, 'src', 'seam_skin.c')).read().split('\n')
            ln = next(l for l in src if '__builtin_shuffle(cv, -cv' in l)
            bad = ln.replace('__builtin_shuffle(cv, -cv, (se_i4){ 0, 1, 4, 5 })', '__builtin_shufflevector(cv, -cv, 0, 1, 4, 5)').replace('__builtin_shuffle(cv, (se_i4){ 3, 3, 3, 3 })', '__builtin_shufflevector(cv, cv, 3, 3, 3, 3)')
            wrong = bad.replace('0, 1, 4, 5', '1, 0, 4, 5')
            Stub.asked.clear(); Stub.replies[:] = [SR % ('src/seam_skin.c', ln, '    /* removed */'), SR % ('src/seam_skin.c', ln, wrong), SR % ('src/seam_skin.c', ln, bad)]
            rc, o = run(['run', os.path.join(rin, ps[0]), '--out', rout, '--repo', ROOT], url, ROOT)
            fb = [x['messages'][-1]['content'] for x in Stub.asked[1:]]
            check('the line deleted: clang is content, the gcc bytes differ -> equivalence fails', len(fb) == 2 and 'equivalence command failed' in fb[0] and 'DIFFERENT from the base build' in fb[0], fb[0][-300:] if fb else o[-300:])
            check('portable but another lane order: equivalence fails (DIFFERENT)', len(fb) == 2 and 'DIFFERENT from the base build' in fb[1], fb[1][-300:] if len(fb) > 1 else '')
            check('__builtin_shufflevector (gcc 12+ and clang): clang accepts the file, gcc output byte-identical -> pass', rc == 0, o[-300:])
    srv.shutdown(); shutil.rmtree(tmp, ignore_errors=True)
    print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
