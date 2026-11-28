#!/usr/bin/env python3
"""check_stack.py - task 044a (issue #44 rule 2b): an asm routine reserves at most STACK_MAX bytes of stack.

The C module's frames are checked by the compiler (tools/build_c.py: -Werror=frame-larger-than=4096). This check covers
src/ asm (.asm .inc; comments removed). It finds every instruction that reserves stack and takes its size:
  sub esp, X          reserves X
  add esp, -X         reserves X (a positive add releases and is not judged)
  lea esp, [esp-X]   reserves X
with an optional size prefix (dword / word / byte / qword) and X a constant expression of literals (decimal, 0x hex,
NASM h suffix) and + - * << >> & | and parentheses. The expression is evaluated by a small AST walker, not eval().
A reservation above STACK_MAX fails. An operand that is not a constant expression (a symbol, a memory reference) fails too,
unless it is listed in tests/stack_baseline.txt as `path:function reason` (function = the nearest asm label, '<top>'
before any). A baseline line that matches no offender is reported as stale (a note, not a failure).

usage: python3 tests/check_stack.py     exit 1 on an offender not in the baseline, or on a baseline line without a reason
"""
import ast, operator, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_alloc as A

ROOT = A.ROOT
BASELINE = os.path.join(ROOT, 'tests', 'stack_baseline.txt')
STACK_MAX = 4096                     # bytes; a reservation above it fails (the same bound as the C flag)
SIZE_PREFIX = re.compile(r'^(?:dword|word|byte|qword|near|short)\s+', re.I)
RESERVE = [
    ('sub', re.compile(r'\bsub\s+esp\s*,\s*(.*?)\s*$', re.M), 'sub'),
    ('add', re.compile(r'\badd\s+esp\s*,\s*(.*?)\s*$', re.M), 'add'),
    ('lea', re.compile(r'\blea\s+esp\s*,\s*\[\s*esp\s*-\s*(.*?)\s*\]', re.M), 'lea'),
]
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.LShift: operator.lshift,
        ast.RShift: operator.rshift, ast.BitAnd: operator.and_, ast.BitOr: operator.or_}


def _ev(n):
    if isinstance(n, ast.Constant) and type(n.value) is int: return n.value
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
        v = _ev(n.operand)
        return -v if isinstance(n.op, ast.USub) else v
    if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
        a, b = _ev(n.left), _ev(n.right)
        if isinstance(n.op, (ast.LShift, ast.RShift)) and not 0 <= b <= 32: raise ValueError('shift')
        v = _BIN[type(n.op)](a, b)
        if abs(v) > 1 << 40: raise ValueError('too big')
        return v
    raise ValueError('not a constant')


def literal(text):
    """the int a constant operand spells (size prefix allowed), or None when it is not a constant expression"""
    t = SIZE_PREFIX.sub('', text.strip())
    t = re.sub(r'\b([0-9][0-9A-Fa-f]*)[hH]\b', lambda m: '0x' + m.group(1), t)
    if not t or not re.fullmatch(r'[0-9A-Fa-fxX+\-*()<>&| \t]+', t): return None
    try: tree = ast.parse(t, mode='eval').body
    except SyntaxError: return None
    try: return _ev(tree)
    except (ValueError, ZeroDivisionError, RecursionError): return None


def reservation(kind, operand):
    """(bytes reserved, or None when not a constant) for one stack instruction"""
    v = literal(operand)
    if v is None: return None
    if kind == 'add': return -v if v < 0 else 0           # add esp, positive releases: not a reservation
    return max(v, 0)                                       # sub esp, -X grows the stack, reserves nothing


def scan(root=ROOT):
    """(offenders, judged, biggest) over src/ asm. offender = {path, line, func, n (None: not constant), text}"""
    offenders, judged, biggest = [], 0, 0
    for dp, dns, fns in os.walk(os.path.join(root, 'src')):
        dns[:] = sorted(d for d in dns if d != 'gen')
        for fn in sorted(fns):
            if not fn.endswith(('.asm', '.inc')): continue
            path = os.path.join(dp, fn)
            with open(path, encoding='utf-8', errors='replace') as fh: text = A.strip(fh.read(), True)
            labels = [(m.start(), m.group(1)) for m in re.finditer(r'^([A-Za-z_]\w*)\s*:', text, re.M)]
            rel = A.rel_of(path, root)
            for kind, pat, _ in RESERVE:
                for m in pat.finditer(text):
                    op = m.group(1)
                    n = reservation(kind, op)
                    if n is not None:
                        judged += 1; biggest = max(biggest, n)
                        if n <= STACK_MAX: continue
                    func = '<top>'
                    for start, lab in labels:
                        if start > m.start(): break
                        func = lab
                    offenders.append(dict(path=rel, line=text.count('\n', 0, m.start()) + 1, func=func, n=n,
                                          text='%s %s' % (kind, op)))
    offenders.sort(key=lambda s: (s['path'], s['line']))
    return offenders, judged, biggest


def judge(offenders, allow):
    """(offenders not in the baseline, stale baseline keys)"""
    used, fails = set(), []
    for s in offenders:
        key = '%s:%s' % (s['path'], s['func'])
        if key in allow: used.add(key)
        else: fails.append(s)
    return fails, sorted(set(allow) - used)


def main():
    allow, bad = A.load_allow(BASELINE)
    offenders, judged, biggest = scan(ROOT)
    fails, stale = judge(offenders, allow)
    for n, s in bad:
        print('FAIL tests/stack_baseline.txt:%d needs `path:function reason`: %s' % (n, s))
    for s in fails:
        if s['n'] is None:
            print('FAIL %s:%d in %s: stack operand is not a constant (%s)' % (s['path'], s['line'], s['func'], s['text']))
        else:
            print('FAIL %s:%d in %s: stack reservation of %d bytes (%s), limit %d' %
                  (s['path'], s['line'], s['func'], s['n'], s['text'], STACK_MAX))
        print('     fix: move the locals to a static buffer, or allowlist `%s:%s <reason>` in tests/stack_baseline.txt' %
              (s['path'], s['func']))
    for k in stale: print('note: tests/stack_baseline.txt entry %s matches no offender (remove it)' % k)
    if bad or fails:
        print('stack: FAILED (%d new offender(s))' % len(fails)); sys.exit(1)
    print('stack: %d constant reservation(s) checked (largest %d, limit %d), %d baselined, 0 new' %
          (judged, biggest, STACK_MAX, len(offenders)))


if __name__ == '__main__':
    main()
