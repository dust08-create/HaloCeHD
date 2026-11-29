#!/usr/bin/env python3
"""Sizes: the bounded size evaluator of tools/ctx/views (model.py, shape.py).

The fragmentation check itself is Rust since 048g (D-proc-81): gate check frag,
gate frag BASE [HEAD]. The gate's copy of this evaluator is gate/crates/codemap/src/sizes.rs.
"""
import ast
from collections import defaultdict
import re
import sys

sys.dont_write_bytecode = True
import codemap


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
