#!/usr/bin/env python3
"""packet_make.py - task 070: write packets (JSON, see tools/packet_runner.py) for the first packet families.

  clang [--out DIR] [--file src/occ.c ...] [--defines TELEM] [--attempts 4]
      One packet per source file in which clang rejects the C module (gcc-only vector builtins such as __builtin_shuffle /
      __builtin_ia32_*): the file's error sites with +-12 lines of context. CHECK: clang reports no error in that file
      (tools/packet_check.py clang-file). EQUIVALENCE: the gcc build of the module is byte-identical to the base commit's
      (packet_check.py gcc-identical <sha of occ.bin at HEAD>, release defines and each --defines set).
  hosttest --src src/occ.c --func NAME [--func NAME2 ...] [--out DIR] [--min-kill 0.8] [--attempts 5]
      One packet per function: write tests/host/test_<func>.c, a host program that includes "fut.inc" (the function, cut out
      of the source by the check) and exits 0. CHECK: tools/packet_check.py host-test: passes on the real function and
      fails on at least min-kill of its mutants (one operator / constant changed each).
Run it in the repository (a clean HEAD: the packets record it as base). Packets go to --out (default telemetry/packets/in),
named <family>-<nn>-<name>.json so `packet_runner.py chunk --slice` sees a stable order."""
import argparse, json, os, re, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import packet_check

PORTABLE = """Background: the module is built with gcc 13 (-m32, SSE1 only, no SSE2) and must also compile with clang.
- __builtin_shuffle(a, mask) / __builtin_shuffle(a, b, mask) is gcc only. Both gcc (12 and later) and clang have
      __builtin_shufflevector(a, b, i0, i1, i2, i3)
  with constant indices: 0-3 pick lanes of a, 4-7 lanes of b. So
      __builtin_shuffle(x, y, (se_i4){ 0, 1, 4, 5 })   becomes   __builtin_shufflevector(x, y, 0, 1, 4, 5)
      __builtin_shuffle(x, (se_i4){ 3, 3, 3, 3 })      becomes   __builtin_shufflevector(x, x, 3, 3, 3, 3)
- A __builtin_ia32_* call that clang lacks (movhlps, andps, ...): write the same operation with __builtin_shufflevector or with
  the vector operators (a & b on integer vectors needs casts: (se_v4)((se_i4)a & (se_i4)b)).
- If gcc generates different bytes for the portable spelling, keep the present gcc expression under #ifndef __clang__ and
  put the portable one under #ifdef __clang__.
- Do not include headers (freestanding build, no <xmmintrin.h>). Do not change any other line."""


def head():
    return subprocess.check_output(['git', '-C', ROOT, 'rev-parse', 'HEAD'], text=True).strip()


def write(out, name, pk):
    os.makedirs(out, exist_ok=True); p = os.path.join(out, name + '.json'); pk['id'] = name
    json.dump(pk, open(p, 'w'), indent=1); print(p)


def clang(a):
    import build_c
    build_c.CC = 'clang'
    p = subprocess.run(['clang'] + build_c.cflags() + ['-fsyntax-only', '-ferror-limit=0', os.path.join(ROOT, 'src', 'occ.c')], capture_output=True, text=True)
    sites = {}
    for m in re.finditer(r'^(\S+?):(\d+):\d+: (?:fatal )?error: (.*)$', p.stderr, re.M):
        f = os.path.relpath(m.group(1), ROOT)
        if a.file and f not in a.file: continue
        sites.setdefault(f, {}).setdefault(int(m.group(2)), m.group(3))
    if not sites: print('clang reports no error%s: nothing to do' % (' in ' + ', '.join(a.file) if a.file else '')); return
    class _A: pass
    eq = []
    for d in [''] + (a.defines or []):
        x = _A(); x.defines = d; sha, n = packet_check.gcc_sha(x)
        if sha is None: sys.exit('the gcc build of HEAD fails (defines %r)' % d)
        eq.append('python3 tools/packet_check.py gcc-identical %s%s' % (sha, ' --defines ' + d if d else ''))
    for k, (f, errs) in enumerate(sorted(sites.items())):
        ctx = []; lines = sorted(errs)
        for ln in lines:
            if ctx and ln - 12 <= ctx[-1]['end'] + 1: ctx[-1]['end'] = ln + 12
            else: ctx.append(dict(path=f, start=max(1, ln - 12), end=ln + 12))
        task = ('Make %s compile with clang without changing what gcc generates.\nclang errors in this file:\n%s\n\n%s' %
                (f, '\n'.join('  line %d: %s' % (ln, errs[ln]) for ln in lines), PORTABLE))
        write(a.out, 'clang-%02d-%s' % (k + 1, os.path.splitext(os.path.basename(f))[0]),
              dict(task=task, files=[f], context=ctx, base=head(), max_attempts=a.attempts, timeout=600,
                   check='python3 tools/packet_check.py clang-file %s' % f, equivalence=' && '.join(eq)))


def hosttest(a):
    text = open(os.path.join(ROOT, a.src), errors='replace').read()
    for k, fn in enumerate(a.func):
        body, muts = packet_check.mutants(text, fn, 24)
        if body is None: sys.exit('%s: no definition of %s' % (a.src, fn))
        s = text.find(body); l0 = text.count('\n', 0, s) + 1; l1 = l0 + body.count('\n')
        test = 'tests/host/test_%s.c' % fn
        task = ('Write %s: a host C program (hosted gcc, <stdio.h> / <string.h> / <math.h> allowed) that unit-tests the function %s from %s.\n'
                '- The function is given to the program as the file "fut.inc" (exactly the function text shown below). First declare what\n'
                '  it needs (typedefs such as u8 / u16 / u32 / s32, structs, macros, globals, stub functions it calls), then write\n'
                '  #include "fut.inc"\n'
                '- main() calls the function on concrete inputs and compares against expected values worked out by hand: boundaries\n'
                '  (0, 1, the largest value, off by one on each compare), every branch, every arithmetic step. On a wrong result print\n'
                '  what differed and return 1; return 0 when all cases pass.\n'
                '- The test is accepted when it passes on the real function and FAILS when one operator or constant of the function\n'
                '  is changed (%d such variants are tried, at least %d%% must be caught).' % (test, fn, a.src, len(muts), round(100 * a.min_kill)))
        write(a.out, 'hosttest-%02d-%s' % (k + 1, fn),
              dict(task=task, files=[test], context=[dict(path=a.src, start=max(1, l0 - a.before), end=l1)], base=head(), max_attempts=a.attempts, timeout=300,
                   check='python3 tools/packet_check.py host-test --src %s --func %s --test %s --min-kill %s' % (a.src, fn, test, a.min_kill)))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0]); sp = ap.add_subparsers(dest='cmd', required=True)
    p = sp.add_parser('clang'); p.add_argument('--file', action='append'); p.add_argument('--defines', action='append'); p.add_argument('--attempts', type=int, default=4)
    q = sp.add_parser('hosttest'); q.add_argument('--src', required=True); q.add_argument('--func', action='append', required=True)
    q.add_argument('--min-kill', type=float, default=0.8); q.add_argument('--attempts', type=int, default=5)
    q.add_argument('--before', type=int, default=30, help='lines of the source shown before the function (its types / macros), default 30')
    for x in (p, q): x.add_argument('--out', default=os.path.join('telemetry', 'packets', 'in'))
    a = ap.parse_args()
    (clang if a.cmd == 'clang' else hosttest)(a)


if __name__ == '__main__':
    main()
