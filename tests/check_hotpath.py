#!/usr/bin/env python3
"""check_hotpath.py - task 048c (owner rule D-proc-70): a unicorn hook with a Python callback on a hot range is refused.

A static check (ast only, nothing is emulated) over tests/*.py and tools/**/*.py. It flags a hook_add(...) call whose hook
type includes UC_HOOK_CODE or UC_HOOK_MEM_* (also through |) and whose scope is unbounded:
  - begin or end missing (unicorn then covers every address),
  - begin > end (every address),
  - begin and end both constant and the range wider than 0x1000 bytes (end is inclusive).
Non-constant begin / end are not judged (their width is unknown here). uc_native.counter / code_filter and the uc_cache64
helpers are not hook_add calls, so they pass by construction.

An offender passes only if tests/hotpath_allow.txt has a line `file:function reason` (file relative to the repo root,
function = the innermost enclosing def, '<module>' at top level). The key is the function, not the line, so edits do
not break it; one entry therefore covers every hook in that function.

usage: python3 tests/check_hotpath.py     exit 1 on any offender not in the allowlist, or on an allowlist line without a reason
"""
import ast, glob, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALLOW = os.path.join(ROOT, 'tests', 'hotpath_allow.txt')
MAX_BYTES = 0x1000
_OPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
        ast.LShift: lambda a, b: a << b, ast.BitOr: lambda a, b: a | b, ast.BitAnd: lambda a, b: a & b}


def _hook_names(node):
    """the names in a hook-type expression: UC_HOOK_CODE, e['UC_HOOK_CODE'], uc.UC_HOOK_CODE, a | b"""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _hook_names(node.left) + _hook_names(node.right)
    if isinstance(node, ast.Name): return [node.id]
    if isinstance(node, ast.Attribute): return [node.attr]
    if isinstance(node, ast.Subscript):
        s = node.slice.value if isinstance(node.slice, ast.Index) else node.slice    # ast.Index: Python 3.8
        if isinstance(s, ast.Constant) and isinstance(s.value, str): return [s.value]
    return []


def _is_hot(node):
    return any(n == 'UC_HOOK_CODE' or n.startswith('UC_HOOK_MEM_') for n in _hook_names(node))


def _const(node):
    """an int literal (with + - * << | & and unary -) or None"""
    if isinstance(node, ast.Constant) and type(node.value) is int: return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        v = _const(node.operand); return None if v is None else -v
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        a, b = _const(node.left), _const(node.right)
        return None if a is None or b is None else _OPS[type(node.op)](a, b)
    return None


def _scope_problem(call):
    """None if the hook is bounded or cannot be judged; else the reason it is hot and unbounded"""
    if any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
        return None                                                   # *args / **kw: cannot judge
    kw = {k.arg: k.value for k in call.keywords}
    def pick(name, pos):                                              # hook_add(htype, cb, ud, begin, end)
        if name in kw: return kw[name]
        return call.args[pos] if len(call.args) > pos else None
    b, e = pick('begin', 3), pick('end', 4)
    if b is None or e is None: return 'begin or end missing (every address)'
    (bb, bo), (eb, eo) = _lin(b), _lin(e)
    if bb is None and eb is None:                                     # both literal
        if bo > eo: return 'begin 0x%x > end 0x%x (every address)' % (bo, eo)
        if eo - bo + 1 > MAX_BYTES: return 'literal range 0x%x..0x%x is %d bytes (over 0x1000)' % (bo, eo, eo - bo + 1)
        return None
    if bb == eb:                                                      # same name (+ or - a constant) on both ends
        w = eo - bo + 1
        if w <= 0: return 'end before begin on the same base (every address)'
        if w > MAX_BYTES: return 'range on the same base %s is %d bytes (over 0x1000)' % (bb, w)
        return None
    return 'bounds are different names or expressions (%s .. %s): width unknown' % (ast.unparse(b), ast.unparse(e))


def _lin(node):
    """(base, offset): base None for a literal, else the text of the non-literal part; the value is base + offset"""
    c = _const(node)
    if c is not None: return (None, c)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        lb, lo = _lin(node.left); rb, ro = _lin(node.right)
        if isinstance(node.op, ast.Add):
            if lb is None: return (rb, lo + ro)
            if rb is None: return (lb, lo + ro)
        elif rb is None: return (lb, lo - ro)
    return (ast.unparse(node), 0)


class _Finder(ast.NodeVisitor):
    def __init__(self):
        self.stack, self.found, self.hot = [], [], 0

    def _def(self, node):
        self.stack.append(node.name); self.generic_visit(node); self.stack.pop()
    visit_FunctionDef = visit_AsyncFunctionDef = _def

    def visit_Call(self, node):
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
        htype = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == 'htype'), None)
        if name == 'hook_add' and htype is not None and _is_hot(htype):
            self.hot += 1
            why = _scope_problem(node)
            if why: self.found.append((node.lineno, self.stack[-1] if self.stack else '<module>', why))
        self.generic_visit(node)


def find(src, rel):
    """(offenders, hot_calls) for one source text: offenders = [(rel, function, line, why)]; raises SyntaxError"""
    f = _Finder(); f.visit(ast.parse(src, filename=rel))
    return [(rel, fn, ln, why) for ln, fn, why in f.found], f.hot


def load_allow(path):
    """(dict 'file:function' -> reason, [(line_no, text)] of lines without a reason)"""
    allow, bad = {}, []
    if not os.path.exists(path): return allow, bad
    with open(path, encoding='utf-8') as fh:
        for n, line in enumerate(fh, 1):
            s = line.strip()
            if not s or s.startswith('#'): continue
            key, _, reason = s.partition(' ')
            if ':' not in key or not reason.strip(): bad.append((n, s))
            else: allow[key] = reason.strip()
    return allow, bad


def scan(root, allow):
    """(offenders not allowlisted, parse errors, hot calls seen, allowlisted offenders, allowlist keys matching nothing)"""
    files = sorted(set(glob.glob(os.path.join(root, 'tests', '*.py'))) |
                   set(glob.glob(os.path.join(root, 'tools', '**', '*.py'), recursive=True)))
    offenders, errors, hot, allowed, used = [], [], 0, 0, set()
    for path in files:
        rel = os.path.relpath(path, root).replace(os.sep, '/')
        try: found, n = find(open(path, encoding='utf-8', errors='replace').read(), rel)
        except SyntaxError as e: errors.append('%s: %s' % (rel, e)); continue
        hot += n
        for r, fn, ln, why in found:
            key = '%s:%s' % (r, fn)
            if key in allow: allowed += 1; used.add(key)
            else: offenders.append((r, fn, ln, why))
    return offenders, errors, hot, allowed, sorted(set(allow) - used)


def main():
    allow, bad = load_allow(ALLOW)
    for n, s in bad:
        print('FAIL tests/hotpath_allow.txt:%d needs `file:function reason`: %s' % (n, s))
    offenders, errors, hot, allowed, stale = scan(ROOT, allow)
    for e in errors: print('FAIL cannot parse %s' % e)
    for r, fn, ln, why in offenders:
        print('FAIL %s:%d in %s: hook_add with a Python callback on a hot range: %s' % (r, ln, fn, why))
        print('     fix: uc_native.counter / code_filter, or a bounded begin/end; else allowlist `%s:%s <reason>` in tests/hotpath_allow.txt' % (r, fn))
    for k in stale: print('note: tests/hotpath_allow.txt entry %s matches no offender (remove it)' % k)
    if bad or offenders or errors:
        print('hotpath: FAILED (%d new offender(s))' % len(offenders)); sys.exit(1)
    print('hotpath: %d hot hook_add call(s) checked, %d allowlisted, 0 new offenders' % (hot, allowed))


if __name__ == '__main__':
    main()
