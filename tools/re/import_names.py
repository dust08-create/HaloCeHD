#!/usr/bin/env python3
"""Build a stable, reviewable names.tsv; never execute source Python tables."""
# re.py shares the stdlib regex module's name: exclude this script directory
# before argparse/pathlib import it. No third-party modules are needed here.
import sys
if __name__ == '__main__':
    sys.path.pop(0)

import argparse
import ast
from collections import defaultdict
from pathlib import Path
import re
sys.path.insert(0, str(Path(__file__).resolve().parent))
from knowledge import NAMES_HEADER, read_names, write_tsv

ROOT = Path(__file__).resolve().parents[2]
STOCK_MIN, STOCK_END = 0x10000, 0x3B0000
IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
HEX = r"0x[0-9a-fA-F]{5,8}\b"


def markdown_pairs(text):
    # Markdown decoration is irrelevant; backticks still delimit explicit names.
    text = text.replace('**', '')
    patterns = [
        rf'`({IDENT})(?:\([^`]*\))?`\s*[:=]?\s*`?({HEX})',
        rf'(?<![\w`])({IDENT})\s*(?:\([^()\n`]*\))?\s*[:=]?\s+({HEX})',
    ]
    for pattern in patterns:
        for m in re.finditer(pattern, text):
            name, addr = m.groups()
            # Unquoted prose such as "at 0x12345" is not a symbol.
            explicit = pattern == patterns[0]
            symbol_like = '_' in name or any(c.isupper() for c in name[1:])
            prose_token = name in {'SizeOfImage', 'PATCH_D32', 'PATCH'}
            if (explicit or symbol_like) and not prose_token and (not name.isupper() or '_' in name) and not name.startswith('_'):
                yield int(addr, 16), name
    for m in re.finditer(rf'`({HEX})`\s+({IDENT})\b', text):
        name = m[2]
        if '_' in name or any(c.isupper() for c in name):
            yield int(m[1], 16), name
    for line in text.splitlines():
        # Simple address-first code lines, never ranges or multi-word descriptions.
        m = re.match(rf'^\s*({HEX})\s+({IDENT})(?=\s*(?:\(|$))', line)
        if m:
            yield int(m[1], 16), m[2]
        cells = [c.strip().strip('`') for c in line.strip().strip('|').split('|')]
        if line.lstrip().startswith('|') and len(cells) >= 2:
            if re.fullmatch(IDENT, cells[0]) and re.fullmatch(HEX, cells[1]):
                yield int(cells[1], 16), cells[0]
            elif re.fullmatch(HEX, cells[0]) and re.fullmatch(IDENT, cells[1]):
                yield int(cells[0], 16), cells[1]


def python_pairs(text):
    """Literal dicts (name: addr or addr: name), tuple lists, and constants."""
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            pairs = zip(node.keys, node.values)
        elif isinstance(node, (ast.List, ast.Tuple)):
            pairs = (n.elts for n in node.elts
                     if isinstance(n, (ast.List, ast.Tuple)) and len(n.elts) == 2)
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            pairs = ((ast.Constant(t.id), node.value) for t in node.targets
                     if isinstance(t, ast.Name))
        else:
            continue
        for a, b in pairs:
            try:
                a, b = ast.literal_eval(a), ast.literal_eval(b)
            except (ValueError, TypeError, SyntaxError):
                continue
            if isinstance(a, str) and type(b) is int:
                yield b, a
            elif type(a) is int and isinstance(b, str):
                yield a, b


def asm_pairs(text):
    for m in re.finditer(rf'^\s*(?:%define\s+({IDENT})|({IDENT})\s+equ)\s+(0x[\da-fA-F]+)\s*(?:;.*)?$', text, re.M | re.I):
        name = m[1] or m[2]
        if not name.endswith(('_SIZE', '_COUNT', '_OFF')):
            yield int(m[3], 16), name


def build_pairs(text):
    yield from asm_pairs(text)  # builds/*.syms = NASM OCC_name equ 0x...
    for line in text.splitlines():
        # NASM map: real-address virtual-address name; nm-style: address type name.
        m = re.fullmatch(rf'\s*[\da-fA-F]+\s+([\da-fA-F]+)\s+({IDENT})\s*', line)
        if m:
            yield int(m[1], 16), m[2]
            continue
        m = re.fullmatch(rf'\s*([\da-fA-F]+)\s+[a-zA-Z]\s+({IDENT})\s*', line)
        if m:
            yield int(m[1], 16), m[2]
        else:
            m = re.fullmatch(rf'\s*([\da-fA-F]+)\s+({IDENT})\s*', line)
            if m:
                yield int(m[1], 16), m[2]


def collect(root, legacy_notes=None):
    sources = []
    # Authored ledger wins over every candidate source.
    curated = root / 're/names.tsv'
    if curated.exists():
        sources.append((curated, [(int(row['addr'], 16), row['name'])
                                  for row in read_names(curated)]))
    for path, parser in ([(str(legacy_notes), markdown_pairs)] if legacy_notes else []) + [('tools/halomap.py', python_pairs),
                         ('src/asm/00_header.asm', asm_pairs)]:
        p = root / path
        if p.exists():
            sources.append((p, list(parser(p.read_text(encoding='utf-8')))))
    # Newest per extension, using mtime_ns and filename as a stable tie breaker.
    for ext in ('map', 'syms'):
        paths = list((root / 'builds').glob('*.' + ext))
        if paths:
            p = max(paths, key=lambda p: (p.stat().st_mtime_ns, p.name))
            sources.append((p, list(build_pairs(p.read_text(encoding='utf-8')))))
    by_addr = defaultdict(dict)
    for path, pairs in sources:
        for addr, name in pairs:
            if STOCK_MIN <= addr < STOCK_END and re.fullmatch(IDENT, name):
                by_addr[addr].setdefault(name, []).append(str(path.relative_to(root)))
    return by_addr


def legacy_reviewed(choices, notes):
    return notes is not None and any(str(notes) in source for source in choices)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root', type=Path, default=ROOT, help='repository root')
    ap.add_argument('--legacy-notes', type=Path, help='optional external legacy Markdown name notes')
    ap.add_argument('--out', type=Path, help='default: ROOT/re/names.tsv')
    args = ap.parse_args(argv)
    try:
        names = collect(args.root.resolve(), args.legacy_notes)
        out = args.out or args.root / 're/names.tsv'
        out.parent.mkdir(parents=True, exist_ok=True)
        conflicts = 0
        # names.tsv is now authored knowledge, never disposable generated output.
        # Preserve complete existing rows, including librarian proposals and ABI notes.
        authored = args.root / 're/names.tsv'
        existing = {int(row['addr'], 16): row for row in read_names(authored)} if authored.exists() else {}
        rows = []
        used_names = {row['name']: addr for addr, row in existing.items()}
        for addr, choices in sorted(names.items()):
            winner = next(iter(choices))
            if len(choices) > 1:
                conflicts += 1
                details = '; '.join(f'{n} ({", ".join(sorted(set(s)))})' for n, s in choices.items())
                print(f'conflict 0x{addr:08x}: {details}; keeping authored row or {winner}', file=sys.stderr)
            if addr in existing:
                rows.append(existing.pop(addr))
                continue
            if winner in used_names and used_names[winner] != addr:
                print(f'conflict name {winner}: already at 0x{used_names[winner]:08x}; '
                      f'skipping candidate at 0x{addr:08x}', file=sys.stderr)
                continue
            used_names[winner] = addr
            source = '; '.join(choices[winner])
            row = dict(addr=f'0x{addr:08x}', name=winner, signature='', comment='', kind='unknown')
            row['trust'] = 'reviewed' if legacy_reviewed(choices[winner], args.legacy_notes) and not winner.startswith('q_') else 'provisional'
            row['evidence'] = ('librarian q_; ' if winner.startswith('q_') else '') + source
            rows.append(row)
        rows.extend(existing.values())
        rows.sort(key=lambda row: int(row['addr'], 16))
        write_tsv(out, NAMES_HEADER, rows)
        print(f'{len(rows)} names -> {out}; {conflicts} conflicting addresses', file=sys.stderr)
        return 0
    except (OSError, ValueError, SyntaxError) as e:
        print(f'import_names: {e}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
