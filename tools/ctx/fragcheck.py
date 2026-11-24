#!/usr/bin/env python3
"""Read-only fragmentation gate: fragcheck.py BASE_REF [HEAD_REF] [--json].

Both inputs are committed Git trees (HEAD_REF defaults to HEAD). No checkout,
generated reports, or cache files are written. Exit 0 = OK, 1 = WARN, 2 = FAIL.
This is a lexical gate, with the same source-analysis limits as codemap.py.
"""
import argparse
import ast
from collections import Counter, defaultdict
import difflib
import fnmatch
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True
import codemap

LIMIT = 64 * 1024


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], stderr=subprocess.PIPE)


def tree(root, ref):
    """Use object ids, never interpolate user refs into a shell or checkout."""
    oid = git(root, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}').decode().strip()
    paths = git(root, 'ls-tree', '-rz', '--name-only', oid).decode().split('\0')
    sources = {}
    for rel in paths:
        p = Path(rel)
        if ((rel.startswith('src/') and p.suffix in ('.c', '.h', '.asm') and 'gen' not in p.parts)
                or (p.parent.as_posix() in ('tools', 'tools/ctx', 'tests') and p.suffix == '.py')
                or (p.parent.as_posix() == 'builds' and p.suffix == '.map')
                or (rel.startswith('docs/') and p.suffix == '.md')
                or p.name == 'RESOURCES.md'):
            sources[rel] = git(root, 'show', oid + ':' + rel).decode('utf-8', errors='replace')
    return oid, sources


def added_notes(base, head):
    """Only newly added documentation text can justify a new large resource."""
    out = []
    for rel, text in sorted(head.items()):
        if not (rel.startswith('docs/') or Path(rel).name == 'RESOURCES.md'): continue
        before, after = base.get(rel, '').splitlines(), text.splitlines()
        for op, _, _, start, end in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
            if op in ('insert', 'replace'):
                out.extend((rel, i + 1, after[i]) for i in range(start, end))
    return out


LIVE = 'docs/modules/'


def living_doc_findings(root, base_oid, head_oid, head_sources):
    """WARN living_doc_stale: a module's files changed, its living doc (present in head) did not.

    Globs come from docs/modules/modules.json at head; a missing doc or map means no warning.
    """
    try:
        modules = json.loads(git(root, 'show', head_oid + ':' + LIVE + 'modules.json').decode())
    except (subprocess.CalledProcessError, ValueError):
        return []
    changed = [c for c in git(root, 'diff', '--name-only', '--no-renames', '-z', base_oid, head_oid).decode().split('\0') if c]
    findings = []
    for module, globs in sorted(modules.items()):
        doc = LIVE + module + '.md'
        if doc not in head_sources or doc in changed: continue
        hits = [c for c in changed if any(fnmatch.fnmatchcase(c, g) for g in globs)]
        if hits:
            findings.append(dict(level='WARN', rule='living_doc_stale', file=hits[0], line=1, name=module, existing=None,
                                 message='%d changed file(s) match module %s but %s is not updated (e.g. %s)'
                                         % (len(hits), module, doc, ', '.join(hits[:3]))))
    return findings


class Sizes:
    """Bounded integer-expression evaluator; unknown expressions stay unknown.

    Halo720 is 32-bit, including long and pointers. No eval, compiler, or guesses
    about struct layouts, arbitrary call results, runtime dimensions or formats.
    """
    TYPES = {'char': 1, 'u8': 1, 's8': 1, 'uint8_t': 1, 'int8_t': 1,
             'short': 2, 'short int': 2, 'u16': 2, 's16': 2, 'uint16_t': 2, 'int16_t': 2,
             'int': 4, 'long': 4, 'long int': 4, 'u32': 4, 's32': 4, 'float': 4,
             'uint32_t': 4, 'int32_t': 4, 'size_t': 4, 'long long': 8,
             'u64': 8, 's64': 8, 'uint64_t': 8, 'int64_t': 8, 'double': 8}

    def __init__(self, index):
        self.index = index
        self.constants = defaultdict(set)
        self.local = defaultdict(lambda: defaultdict(set))
        self.types = dict(self.TYPES)
        self.resource_cache = {}
        for rel, f in index['files'].items():
            clean = codemap.masked(f['text'])
            definitions = re.findall(r'^\s*[#%]define\s+(\w+)[ \t]+([^\n]+)', clean, re.M)
            definitions += re.findall(r'^\s*(\w+)\s+equ\s+([^;\n]+)', clean, re.M | re.I)
            for block in re.findall(r'\benum\b[^{};]*\{([^{}]+)\}', clean, re.S):
                previous = '-1'
                for field in codemap.split_args(block):
                    m = re.fullmatch(r'\s*(\w+)\s*(?:=\s*(.+))?', field, re.S)
                    if not m: continue
                    expr = m[2] or '(' + previous + ') + 1'
                    definitions.append((m[1], expr)); previous = m[1]
            for name, expr in definitions:
                self.constants[name].add(expr.strip())
                self.local[rel][name].add(expr.strip())
            for typ, name in re.findall(r'\btypedef\s+([\w\s*]+?)\s+(\w+)\s*;', clean):
                n = self.type_size(typ)
                if n is not None: self.types[name] = n

    def type_size(self, typ):
        if '*' in typ: return 4
        typ = re.sub(r'\b(?:static|const|volatile|unsigned|signed)\b', '', typ)
        return self.types.get(' '.join(typ.split()) or 'int')

    def value(self, expr, file='', seen=()):
        if len(seen) > 128 or len(expr) > 4096: return None
        if re.search(r'[\x22\x27\\]', expr): return None
        def sizeof(m):
            value = self.type_size(m[1])
            return str(value) if value is not None else 'UNKNOWN_SIZE'
        expr = re.sub(r'\bsizeof\s*\(([^()]+)\)', sizeof, expr)
        expr = re.sub(r'(?i)\b(0x[0-9a-f]+|\d+)[ul]+\b', r'\1', expr)
        expr = expr.replace(' bytes', '').strip()
        try:
            node = ast.parse(expr, mode='eval').body
            def visit(n):
                if isinstance(n, ast.Constant) and type(n.value) is int: return n.value
                if isinstance(n, ast.Name):
                    if n.id in seen: raise ValueError()
                    options = self.constants.get(n.id, set())
                    options = self.local[file].get(n.id, options)
                    if len(options) != 1: raise ValueError()
                    definition = next(iter(options))
                    value = self.value(definition, file, seen + (n.id,))
                    if value is None: raise ValueError()
                    return value
                if isinstance(n, ast.UnaryOp):
                    v = visit(n.operand)
                    if isinstance(n.op, ast.UAdd): return v
                    if isinstance(n.op, ast.USub): return -v
                    if isinstance(n.op, ast.Invert): return ~v
                if isinstance(n, ast.BinOp):
                    a, b = visit(n.left), visit(n.right)
                    if max(abs(a), abs(b)) > 2**63: raise ValueError()
                    if isinstance(n.op, ast.Add): return a + b
                    if isinstance(n.op, ast.Sub): return a - b
                    if isinstance(n.op, ast.Mult): return a * b
                    if isinstance(n.op, (ast.Div, ast.FloorDiv)): return (abs(a) // abs(b)) * (-1 if (a < 0) != (b < 0) else 1)
                    if isinstance(n.op, ast.Mod): return a % b
                    if isinstance(n.op, ast.LShift) and 0 <= b <= 63: return a << b
                    if isinstance(n.op, ast.RShift) and 0 <= b <= 63: return a >> b
                    if isinstance(n.op, ast.BitOr): return a | b
                    if isinstance(n.op, ast.BitAnd): return a & b
                raise ValueError()
            result = visit(node)
            return result if 0 <= result <= 2**63 else None
        except (SyntaxError, ValueError, TypeError, ZeroDivisionError, RecursionError):
            return None

    def resource(self, r):
        key = (r['file'], r['kind'], r['size'], r.get('type'))
        if key not in self.resource_cache: self.resource_cache[key] = self.resource_size(r)
        return self.resource_cache[key]

    def resource_size(self, r):
        expr = r['size'] or 'sizeof(%s)' % r.get('type', 'unknown')
        if 'inferred array bounds' in expr and self.type_size(r.get('type', 'unknown')) == 1:
            text = '\n'.join(self.index['files'][r['file']]['text'].splitlines()[r['line'] - 1:])
            m = re.search(r'\b' + re.escape(r['name']) + r'\s*\[\s*\]\s*=\s*((?:"(?:\\.|[^"\\])*"\s*)+)', text)
            if m:
                # Each C escape emits one char; adjacent string literals share a NUL.
                return 1 + sum(1 if t.startswith('\\') else len(t.encode('utf-8'))
                               for literal in re.findall(r'"((?:\\.|[^"\\])*)"', m[1])
                               for t in re.findall(r'\\(?:x[0-9a-fA-F]+|[0-7]{1,3}|.)|[^\\]', literal))
        if r['kind'] == 'asm data':
            def byte_string(args):
                count = 0
                for arg in codemap.split_args(args):
                    if len(arg) >= 2 and arg[0] in ('\x22', '\x27') and arg[-1] == arg[0]:
                        count += len(arg[1:-1].encode('utf-8'))
                    elif self.value(arg, r['file']) is not None: count += 1
                    else: return 'UNKNOWN_BYTES'
                return str(count)
            clean = codemap.masked(expr)
            for m in list(re.finditer(r'\bbytes\(', clean))[::-1]:
                end = codemap.close_at(clean, m.end() - 1)
                expr = expr[:m.start()] + byte_string(expr[m.end():end]) + expr[end + 1:]
        if r['kind'].startswith('documented target'):
            values = [float(n) * {'B': 1, 'KB': 1024, 'KIB': 1024, 'MB': 1024**2, 'MIB': 1024**2}[unit.upper()]
                      for n, unit in re.findall(r'\b(\d+(?:\.\d+)?)\s*(KiB|MiB|KB|MB|B)\b', expr, re.I)]
            return int(max(values)) if values else None
        if expr.startswith('dimensions/'):
            # D3D CreateTexture / CreateRenderTarget: W, H, ..., format, ... .
            args = codemap.split_args(expr.split(':', 1)[1])
            bpp = next((n for pattern, n in [('A8R8G8B8|X8R8G8B8|D24S8', 4),
                                             ('R5G6B5|A1R5G5B5|D16', 2), ('(?:^|_)A8$', 1)]
                        if any(re.search(pattern, a) for a in args[2:])), None)
            if len(args) < 2 or bpp is None: return None
            w, h = (self.value(a, r['file']) for a in args[:2])
            if w is None or h is None: return None
            # A mip chain can only increase this known lower bound.
            return w * h * bpp
        return self.value(expr, r['file'])


def identity(s):
    return s['file'], s['name'], s['flavour']


def body_hash(s):
    return hashlib.sha256(codemap.normalized_body(s).encode()).hexdigest()


def param_types(s):
    """task 201: the parameter types of a function signature ('u32 a, u32 b' -> 'u32,u32'). The body hash is type-blind, so
    'return a < b ? a : b;' over u32 (seam_ctr.c sc_min) and over float (hal/fmath.h minf) counted as one duplicate: C cannot merge
    those. Unknown / unparsable signature -> None (see same_params)."""
    sig = s.get('signature') or ''
    if '(' not in sig or ')' not in sig: return None
    inner = sig[sig.index('(') + 1:sig.rindex(')')]
    return ','.join(re.sub(r'\s*\b\w+\s*$', '', p.strip()).replace(' ', '') or p.strip() for p in inner.split(',')) if inner.strip() else ''


def same_params(a, b):
    """exact_duplicate peers: same parameter types, or either signature unknown (then it STILL flags: the old behaviour)"""
    pa, pb = param_types(a), param_types(b)
    return pa is None or pb is None or pa == pb


def new_items(base, head, key):
    """Multiset subtraction preserves extra identical sites; line shifts are free."""
    remaining = Counter(map(key, base))
    for item in head:
        k = key(item)
        if remaining[k]: remaining[k] -= 1
        else: yield item


def resource_key(r, index):
    enclosing = next((s['name'] for s in index['symbols'] if s['file'] == r['file']
                      and s['line'] <= r['line'] <= s['end']), '')
    return (r['file'], enclosing, r['name'], r['kind'], r['flavour'], re.sub(r'\s+', '', r['size']))


def gate_resources(index):
    """Named storage plus EVERY allocation call site (the map list dedupes sites)."""
    return [r for r in index['resources'] if not r['kind'].startswith('allocation')] + index['allocation_sites']


def resource_kind(r):
    if re.search(r'Create(?:Tex|RenderTarget|DepthStencilSurface|ImageSurface)', r['kind'], re.I): return 'render target'
    if r['kind'].startswith('allocation'): return 'allocation'
    if 'target' in r['kind'] or re.search(r'gsurf|surface|target', r.get('type', ''), re.I): return 'render target'
    return 'static buffer'


def gpu_sites(index):
    """Lexical ownership spans, not mere GOR mentions. Raw reports must use gown_report.

    Require a matching local begin/end using a region declared in gpu_own.c.
    Calls through unanalysed wrappers/branches remain review findings.
    """
    regions = {n for n, r in index['regions'].items() if r['file'] == 'src/gpu_own.c'}
    raw_aliases = {'GO_VISENT', 'GS_VIS_ENTRY', 'D3D_GETREPORT', 'GET_REPORT'}
    for f in index['files'].values():
        raw_aliases.update(re.findall(r'^\s*#define\s+(\w+)[^\n]*0x181080[uUlL]*\b', f['text'], re.M | re.I))
    symbols = list(index['symbols'])
    # Macro bodies live outside c_scan's callable inventory, but can emit GPU work.
    for rel, f in index['files'].items():
        if not rel.endswith(('.c', '.h')): continue
        clean = codemap.masked(f['text'])
        for m in re.finditer(r'^\s*#define[ \t]+(\w+)(?:\([^\n]*?\))?[ \t]+((?:[^\n]*\\\n)*[^\n]*)', clean, re.M):
            line = clean[:m.start(2)].count('\n') + 1
            if any(s['file'] == rel and s['line'] <= line <= s['end'] for s in index['symbols']): continue
            symbols.append(dict(kind='func', file=rel, name=m[1], body=m[2], line=line,
                                body_line=line, flavour=f['conditions'][line - 1]))
    for s in symbols:
        if s['kind'] not in ('func', 'label') or s['file'] == 'src/gpu_own.c': continue
        asm = s['kind'] == 'label'
        body = s['body']
        calls = list(codemap.asm_calls(body)) if asm else [(m[1], m.start(), m.end()) for m in codemap.CALL.finditer(body)]
        if not asm:
            calls += [('0x181080', m.start(), m.end()) for m in re.finditer(r'\b0x181080[uUlL]*\s*\)+\s*\(', body, re.I)]
            calls += [('PUSH_PUT', m.start(), m.end()) for m in re.finditer(r'\bPUSH_PUT\s*=(?!=)', body)]
            calls.sort(key=lambda c: c[1])
        spans, opened = [], None
        for name, begin, end in calls:
            name = name.removeprefix('OCC_')
            if name not in ('gown_begin', 'gown_end'): continue
            args = body[max(0, begin - 120):begin] if asm else body[end:codemap.close_at(body, end - 1)]
            names = re.findall(r'\bGOR_\w+', args)
            region = names[-1] if names else None
            if name == 'gown_begin': opened = (begin, region)
            elif opened:
                if region == opened[1] and region in regions: spans.append((opened[0], end))
                opened = None
        for name, begin, end in calls:
            callee = name.removeprefix('OCC_')
            raw = callee in raw_aliases or callee.lower() in ('0x181080', '181080h')
            if not (raw or re.fullmatch(r'(?:push_(?:begin|emit|hdr|end|packet|data|kick)|PUSH_(?:EMIT|HDR|HDR_NI|MAKESPACE|PUT)|gown_report)', callee)): continue
            owned = any(a < begin < b for a, b in spans)
            opening = body.find('(', begin)
            expression = body[begin:codemap.close_at(body, opening) + 1] if not asm else body[begin:body.find('\n', begin) if '\n' in body[begin:] else len(body)]
            yield dict(file=s['file'], line=s.get('body_line', s['line']) + body[:begin].count('\n'),
                       name=callee, function=s['name'], flavour=s['flavour'],
                       expression=re.sub(r'\s+', '', expression), owned=owned, raw=raw)


def compare(base, head, notes, extra_findings=()):
    findings = list(extra_findings)
    def add(level, rule, item, message, existing=None, **extra):
        findings.append(dict(level=level, rule=rule, file=item['file'], line=item['line'],
                             name=item['name'], message=message,
                             existing=({k: existing[k] for k in ('file', 'line', 'name')} if existing else None), **extra))
    old = [s for s in base['symbols'] if s['kind'] == 'func']
    funcs = [s for s in head['symbols'] if s['kind'] == 'func']
    hashes = defaultdict(list)
    for s in funcs: hashes[body_hash(s)].append(s)
    for s in new_items(old, funcs, lambda s: (identity(s), body_hash(s))):
        peers = [p for p in hashes[body_hash(s)] if p is not s and identity(p)[:2] != identity(s)[:2] and same_params(p, s)]
        if peers:
            add('FAIL', 'exact_duplicate', s, 'same normalized body hash', peers[0], body_hash=body_hash(s))
    old_ids = {identity(o) for o in old}
    existing = [s for s in funcs if identity(s) in old_ids]
    for s in new_items(old, funcs, identity):
        peers = [p for p in existing if identity(p) != identity(s)]
        stems = [p for p in peers if codemap.stem(p['name']) == codemap.stem(s['name'])]
        group = codemap.category(s)
        purposes = [p for p in peers if group != 'subsystem helpers' and codemap.category(p) == group]
        if stems or purposes:
            peers = stems or purposes
            peer = max(peers, key=lambda p: difflib.SequenceMatcher(None, s['name'], p['name']).ratio())
            add('WARN', 'helper_reimplementation', s, 'name stem ' + codemap.stem(s['name']) if stems else 'purpose group ' + group, peer)
    sizes, base_sizes = Sizes(head), Sizes(base)
    old_resources = gate_resources(base)
    # Match unchanged sites before pairing modified sizes; extra sites still count.
    remaining = Counter((resource_key(r, base), base_sizes.resource(r)) for r in old_resources)
    additions = []
    for r in gate_resources(head):
        key = resource_key(r, head), sizes.resource(r)
        if remaining[key]: remaining[key] -= 1
        else: additions.append(r)
    for r in additions:
        kind, size = resource_kind(r), sizes.resource(r)
        prior = next((p for p in old_resources if remaining[(resource_key(p, base), base_sizes.resource(p))]
                      and resource_key(p, base)[:-1] == resource_key(r, head)[:-1]), None)
        if prior is not None:
            old_size = base_sizes.resource(prior)
            remaining[(resource_key(prior, base), old_size)] -= 1
            if size is not None and old_size is not None and size <= old_size: continue
        peers = [p for p in old_resources if resource_kind(p) == kind]
        def distance(p):
            n = base_sizes.resource(p)
            return (abs(n - size) if n is not None and size is not None else float('inf'),
                    -difflib.SequenceMatcher(None, r['name'], p['name']).ratio(), p['file'], p['line'])
        nearest = min(peers, key=distance) if peers else None
        name = r['name'].split(' result in ')[-1]
        note = next(('%s:%d' % (f, line) for f, line, text in notes
                     if re.search(r'(?<!\w)' + re.escape(name) + r'(?!\w)', text)), None)
        level = 'FAIL' if size is not None and size > LIMIT and not note else 'WARN'
        lower_bound = r['size'].startswith('dimensions/') and size is not None
        message = ('grown ' if prior is not None else 'new ') + kind + '; size=' + (('>=' if lower_bound else '') + str(size) + ' B' if size is not None else 'unknown')
        message += ' (' + (r['size'] or 'sizeof(' + r.get('type', 'unknown') + ')') + ')'
        if level == 'FAIL': message += '; >64 KB without added resource notes'
        if note: message += '; noted ' + note
        add(level, 'new_resource', r, message, nearest, size_bytes=size, size_formula=r['size'],
            size_is_lower_bound=lower_bound, resource_kind=kind, note=note)
    def site_key(s):
        return tuple(s[k] for k in ('file', 'function', 'flavour', 'expression', 'owned', 'raw'))
    for s in new_items(list(gpu_sites(base)), list(gpu_sites(head)), site_key):
        if s['raw'] or not s['owned']:
            add('FAIL', 'gpu_own', s, 'raw report must use gown_report' if s['raw'] else 'GPU push/report outside a known gown_begin/end region')
    findings.sort(key=lambda f: (f['level'] != 'FAIL', f['file'], f['line'], f['rule'], f['name']))
    code = max((2 if f['level'] == 'FAIL' else 1 for f in findings), default=0)
    return dict(status=('OK', 'WARN', 'FAIL')[code], exit_code=code,
                counts={level: sum(f['level'] == level for f in findings) for level in ('FAIL', 'WARN')}, findings=findings)


def report(result):
    lines = ['fragcheck %s: %s..%s; %d fail, %d warn' %
             (result['status'], result['base'][:12], result['head'][:12], result['counts']['FAIL'], result['counts']['WARN'])]
    for f in result['findings'][:38]:
        message = f['message'] if len(f['message']) <= 240 else f['message'][:237] + '...'
        line = '%s %s %s:%d %s: %s' % (f['level'], f['rule'], f['file'], f['line'], f['name'], message)
        if f['existing']:
            p = f['existing']; line += '; existing %s at %s:%d' % (p['name'], p['file'], p['line'])
        elif f['rule'] == 'new_resource': line += '; existing same kind: none'
        lines.append(' '.join(line.split()))
    if len(result['findings']) > 38:
        lines.append('... %d more findings; use --json for the complete report' % (len(result['findings']) - 38))
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base_ref')
    parser.add_argument('head_ref', nargs='?', default='HEAD')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        root = Path(git(Path.cwd(), 'rev-parse', '--show-toplevel').decode().strip())
        base_oid, base_sources = tree(root, args.base_ref)
        head_oid, head_sources = tree(root, args.head_ref)
        result = compare(codemap.build_index(root, base_sources), codemap.build_index(root, head_sources), added_notes(base_sources, head_sources),
                         living_doc_findings(root, base_oid, head_oid, head_sources))
        result.update(base=base_oid, head=head_oid)
    except (subprocess.CalledProcessError, OSError) as exc:
        detail = exc.stderr.decode(errors='replace').strip() if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        result = dict(status='FAIL', exit_code=2, error=detail)
        print(json.dumps(result, sort_keys=True) if args.json else 'fragcheck FAIL: ' + ' '.join(detail.split()))
        return 2
    print(json.dumps(result, sort_keys=True) if args.json else report(result))
    return result['exit_code']


if __name__ == '__main__':
    sys.exit(main())
