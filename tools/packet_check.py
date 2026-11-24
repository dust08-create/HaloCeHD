#!/usr/bin/env python3
"""packet_check.py - task 070: the CHECK / EQUIVALENCE commands of the first packet families (tools/packet_make.py writes
packets that call these; tools/packet_runner.py runs them inside the scratch worktree, so ROOT below is that worktree).

  clang-file FILE [--all] [--defines A,B]     the C module (src/occ.c, tools/build_c.py flags) through clang -fsyntax-only:
                                              exit 1 when clang reports an error located in FILE (--all: anywhere)
  gcc-sha [--defines A,B]                     print sha256 of the gcc build of the C module (occ.bin)
  gcc-identical SHA [--defines A,B]           exit 1 unless the gcc build's occ.bin has this sha256 (the portable spelling must
                                              cost nothing: same bytes from the pinned gcc at the build's -O level)
  host-test --src FILE --func NAME --test TEST.c [--min-kill 0.8] [--mutants 24] [--cc cc]
                                              host unit test of one function: NAME is cut out of FILE into fut.inc, which
                                              TEST.c includes after declaring what the function needs. The test must pass on
                                              the real function (exit 0) and FAIL (non-zero exit / crash / 10 s timeout) on at
                                              least min-kill of the mutants of it (one operator or constant changed each).
  mutants --src FILE --func NAME              list the mutants host-test would use
Output is written for the model: short, the failing lines first."""
import argparse, hashlib, os, re, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools'))


def defs(a): return tuple(d for d in (a.defines or '').split(',') if d)


def clang_file(a):
    import build_c
    gen = tempfile.mkdtemp(prefix='pkc_'); build_c.CC = 'clang'
    p = subprocess.run(['clang'] + build_c.cflags() + ['-D' + d for d in defs(a)] + ['-I', gen, '-fsyntax-only', '-ferror-limit=0', os.path.join(ROOT, 'src', 'occ.c')],
                       capture_output=True, text=True)
    want = os.path.abspath(os.path.join(ROOT, a.file)) if a.file else None
    errs = []
    for m in re.finditer(r'^(\S+?):(\d+):(\d+): (?:fatal )?error: (.*)$', p.stderr, re.M):
        if a.all or os.path.abspath(m.group(1)) == want: errs.append('%s:%s: %s' % (os.path.relpath(m.group(1), ROOT), m.group(2), m.group(4)))
    if not errs and p.returncode and (a.all or not re.search(r'^\S+:\d+:\d+: (fatal )?error', p.stderr, re.M)):
        errs.append(p.stderr.strip()[-600:])
    for e in errs[:12]: print(e)
    print('clang: %d error(s) %s' % (len(errs), 'in the module' if a.all else 'in ' + a.file))
    return 1 if errs else 0


def gcc_sha(a):
    import build_c
    build_c.CC = 'gcc'; build_c.COPT = '-O2'            # the pinned release compiler, whatever the environment says
    gen = tempfile.mkdtemp(prefix='pkc_')
    log = os.path.join(gen, 'cc.log'); fd = os.open(log, os.O_WRONLY | os.O_CREAT); keep = os.dup(2); sys.stderr.flush(); os.dup2(fd, 2)
    try: binf, n = build_c.build(gen, defines=defs(a), max_size=1 << 30)       # (gcc's warnings: not the model's business)
    except (subprocess.CalledProcessError, SystemExit) as e:
        os.dup2(keep, 2)
        print('gcc build failed:\n' + '\n'.join(l for l in open(log, errors='replace').read().splitlines() if 'error' in l)[:1500]); return None, 0
    finally: os.dup2(keep, 2); os.close(fd); os.close(keep)
    return hashlib.sha256(open(binf, 'rb').read()).hexdigest(), n


def gcc_identical(a):
    sha, n = gcc_sha(a)
    if sha is None: return 1
    ok = sha == a.sha
    print('gcc build: occ.bin %d bytes, sha256 %s: %s' % (n, sha[:16], 'identical to the base build' if ok else
          'DIFFERENT from the base build (%s). The change must not alter the code gcc generates: keep the same operations and the same order.' % a.sha[:16]))
    return 0 if ok else 1


# ---- host test of one function + mutation kill ----
def find_func(text, name):
    """(start, body start, end) of the definition of `name`: first 'name(...) {' at file level that is not a prototype"""
    for m in re.finditer(r'^[A-Za-z_][^\n;{}()]*\b%s\s*\(' % re.escape(name), text, re.M):
        i = m.end(); depth = 1
        while i < len(text) and depth: depth += {'(': 1, ')': -1}.get(text[i], 0); i += 1
        j = i
        while j < len(text):                                             # skip blanks and comments before the body
            if text[j] in ' \t\r\n': j += 1
            elif text.startswith('/*', j): j = text.find('*/', j + 2) + 2 if text.find('*/', j + 2) >= 0 else len(text)
            elif text.startswith('//', j): j = text.find('\n', j) + 1 if text.find('\n', j) >= 0 else len(text)
            else: break
        if j >= len(text) or text[j] != '{': continue
        k = j + 1; depth = 1
        while k < len(text) and depth:
            c = text[k]
            if c == '"' or c == "'":
                k += 1
                while k < len(text) and text[k] != c: k += 2 if text[k] == '\\' else 1
            elif text.startswith('/*', k): k = text.find('*/', k) + 1
            elif text.startswith('//', k): k = text.find('\n', k)
            else: depth += {'{': 1, '}': -1}.get(c, 0)
            k += 1
        return m.start(), j, k
    return None


MUT = [(r'<=', '<'), (r'>=', '>'), (r'==', '!='), (r'!=', '=='), (r'&&', '||'), (r'\|\|', '&&'),
       (r'(?<=[\w\)\] ])<(?=[ \w\(])(?![<=])', '<='), (r'(?<=[\w\)\] ])>(?=[ \w\(])(?![>=])', '>='),
       (r'(?<=[\w\)\]] )\+(?= [\w\(])', '-'), (r'(?<=[\w\)\]] )-(?= [\w\(])', '+'), (r'(?<=[\w\)\]] )\*(?= [\w\(])', '+'),
       (r'(?<![\w.])(\d+)(?![\w.])', lambda m: str(int(m.group(1)) + 1))]


def mutants(text, name, limit):
    """[(description, whole mutated function text)], spread evenly over the function body when more than `limit`"""
    f = find_func(text, name)
    if not f: return None, []
    s, b, e = f; fn = text[s:e]; off = b - s
    blank = re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|^[ \t]*#[^\n]*', lambda m: ' ' * len(m.group(0)), fn, flags=re.S | re.M)
    out = []
    for pat, rp in MUT:
        for m in re.finditer(pat, blank):
            if m.start() < off or blank[max(0, m.start() - 1):m.end() + 1].strip() in ('->', '<<', '>>', '<<=', '>>='): continue
            if blank[m.start() - 1:m.start() + 1] in ('->', '<<', '>>') or blank[m.start():m.end() + 1] in ('<<', '>>', '->'): continue
            new = rp(m) if callable(rp) else rp
            ln = fn.count('\n', 0, m.start()) + 1
            out.append((m.start(), 'line %d of the function: "%s" -> "%s" in: %s' % (ln, m.group(0), new, fn.split('\n')[ln - 1].strip()[:90]),
                        fn[:m.start()] + new + fn[m.end():]))
    out.sort()
    if len(out) > limit: out = [out[int(i * len(out) / limit)] for i in range(limit)]
    return fn, [(d, t) for _, d, t in out]


def host_test(a):
    text = open(os.path.join(ROOT, a.src), errors='replace').read()
    fn, muts = mutants(text, a.func, a.mutants)
    if fn is None: print('function %s not found in %s' % (a.func, a.src)); return 1
    if a.list:
        for d, _ in muts: print(d)
        print('%d mutants' % len(muts)); return 0
    test = os.path.join(ROOT, a.test)
    if not os.path.exists(test): print('%s does not exist' % a.test); return 1
    if 'fut.inc' not in open(test, errors='replace').read(): print('%s must #include "fut.inc" (the function under test, %s)' % (a.test, a.func)); return 1
    tmp = tempfile.mkdtemp(prefix='pkh_'); exe = os.path.join(tmp, 't')

    def run(body):
        open(os.path.join(tmp, 'fut.inc'), 'w').write(body + '\n')
        p = subprocess.run([a.cc, '-O1', '-w', '-I', tmp, '-I', os.path.join(ROOT, 'src'), test, '-lm', '-o', exe], capture_output=True, text=True)
        if p.returncode: return 'compile', p.stderr.strip()
        try: q = subprocess.run([exe], capture_output=True, text=True, timeout=10)
        except subprocess.TimeoutExpired: return 'fail', 'timeout'
        return ('pass' if q.returncode == 0 else 'fail'), (q.stdout + q.stderr).strip()

    r, out = run(fn)
    if r != 'pass':
        print('the test does not %s on the real %s:\n%s' % ('compile' if r == 'compile' else 'pass (exit 0)', a.func, out[-1500:])); return 1
    if not muts: print('no mutants for %s (nothing to check the test against)' % a.func); return 1
    alive = []; bad = 0
    for d, body in muts:
        r, out = run(body)
        if r == 'compile': bad += 1
        elif r == 'pass': alive.append(d)
    n = len(muts) - bad; killed = n - len(alive); ratio = killed / n if n else 0.0
    ok = n > 0 and ratio >= a.min_kill
    print('mutation check: %d of %d mutants killed (%.0f%%, need %.0f%%)%s' % (killed, n, 100 * ratio, 100 * a.min_kill, '' if ok else
          '. The test passes although the function was changed like this (add cases that tell the difference):'))
    if not ok:
        for d in alive[:8]: print('  ' + d)
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0]); sp = ap.add_subparsers(dest='cmd', required=True)
    p = sp.add_parser('clang-file'); p.add_argument('file', nargs='?'); p.add_argument('--all', action='store_true'); p.add_argument('--defines')
    p = sp.add_parser('gcc-sha'); p.add_argument('--defines')
    p = sp.add_parser('gcc-identical'); p.add_argument('sha'); p.add_argument('--defines')
    for nm in ('host-test', 'mutants'):
        p = sp.add_parser(nm); p.add_argument('--src', required=True); p.add_argument('--func', required=True); p.add_argument('--test', default='')
        p.add_argument('--min-kill', type=float, default=0.8); p.add_argument('--mutants', type=int, default=24); p.add_argument('--cc', default=os.environ.get('CC', 'cc'))
    a = ap.parse_args()
    if a.cmd == 'clang-file':
        if not a.file and not a.all: ap.error('give FILE or --all')
        sys.exit(clang_file(a))
    if a.cmd == 'gcc-sha':
        sha, n = gcc_sha(a); print(sha or 'build failed'); sys.exit(0 if sha else 1)
    if a.cmd == 'gcc-identical': sys.exit(gcc_identical(a))
    a.list = a.cmd == 'mutants'; sys.exit(host_test(a))


if __name__ == '__main__':
    main()
