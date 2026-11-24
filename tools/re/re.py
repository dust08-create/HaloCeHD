#!/usr/bin/env python3
"""Compact offline queries over a GhidraExport directory (Python stdlib only)."""
# re.py shares the stdlib regex module's name: exclude this script directory
# before argparse/pathlib import it. No third-party modules are needed here.
import sys
if __name__ == '__main__':
    sys.path.pop(0)

import argparse
import json
from pathlib import Path
import re
sys.path.insert(0, str(Path(__file__).resolve().parent))
from knowledge import lint_names, read_names

DEFAULT_EXPORT = Path(__file__).resolve().parents[2] / 're/export'


def unescape(value):
    return re.sub(r'\\([\\tnr])', lambda m: {'\\': '\\', 't': '\t', 'n': '\n', 'r': '\r'}[m[1]], value)


def compact(value):
    return str(value).replace('\\', '\\\\').replace('\t', '\\t').replace('\r', '\\r').replace('\n', '\\n')


def address(value):
    if re.fullmatch(r'(?:0x)?[0-9a-fA-F]+', value):
        return int(value, 16)
    return None


class Database:
    def __init__(self, directory, knowledge=None):
        self.directory = Path(directory)
        source = Path(knowledge) if knowledge is not None else (DEFAULT_EXPORT.parent if self.directory == DEFAULT_EXPORT else self.directory.parent)
        names = source / 'names.tsv'
        self.knowledge = {address(row['addr']): row for row in read_names(names)} if names.exists() else {}
        self.functions = self.read('functions.tsv')
        for function in self.functions:
            function['export_name'] = function['name']
            row = self.knowledge.get(address(function['entry']), {})
            for key in ('name', 'signature'):
                if row.get(key):
                    function[key] = row[key]
        self.by_entry = {address(f['entry']): f for f in self.functions}

    def read(self, name):
        # Deliberately no CSV quoting: the wire format uses backslash escapes.
        with (self.directory / name).open(encoding='utf-8') as f:
            header = f.readline().rstrip('\r\n').split('\t')
            return [dict(zip(header, map(unescape, line.rstrip('\r\n').split('\t'))))
                    for line in f if line.strip()]

    def resolve(self, query):
        exact = [f for f in self.functions if query.casefold() in
                 (f['name'].casefold(), f['export_name'].casefold(), (f.get('namespace', '') + '::' + f['name']).casefold())]
        if len(exact) == 1:
            return exact[0]
        a = address(query)
        if not exact and a in self.by_entry:
            return self.by_entry[a]
        matches = exact or [f for f in self.functions if query.casefold() in f['name'].casefold()]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise ValueError(f'no function: {query} (use an entry address or find TEXT)')
        raise ValueError('ambiguous function: ' + ', '.join(f"{f['entry']} {f['name']}" for f in matches[:8]))

    def provenance(self, entry, table='functions.tsv'):
        row = self.knowledge.get(address(entry), {})
        return (f"trust={row.get('trust', 'provisional')} evidence=" +
                compact(row.get('evidence', 'Ghidra export: '+table+'; no git evidence')))

    def label(self, entry):
        f = self.by_entry.get(address(entry))
        row = self.knowledge.get(address(entry), {})
        name = f['name'] if f else row.get('name', '')
        return f"{entry or '?'} {compact(name)} [{self.provenance(entry)}]".strip()

    def neighbours(self, entry, command):
        seen = set()
        for x in self.read('xrefs.tsv'):
            field, other = ('to_func', 'from_func') if command == 'callers' else ('from_func', 'to_func')
            if x['type'] == 'call' and address(x[field]) == entry and x[other] and x[other] not in seen:
                seen.add(x[other])
                yield self.label(x[other]) + ' [edge trust=provisional evidence=Ghidra export: xrefs.tsv]'

    def query(self, command, target, lines):
        if command == 'stats':
            meta = json.loads((self.directory / 'meta.json').read_text(encoding='utf-8'))
            yield 'trust=provisional evidence=Ghidra export: meta.json; snapshot statistics'
            for key, value in meta.items():
                yield f'{key}: {compact(json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value)}'
            return
        if command == 'find':
            needle = target.casefold()
            for f in self.functions:
                if needle in f['name'].casefold():
                    yield f"fn {self.label(f['entry'])}"
            for s in self.read('strings.tsv'):
                if needle in s['text'].casefold():
                    yield f"str {s['addr']} {compact(s['text'])} <- {compact(s.get('referencing_funcs', ''))} [trust=provisional evidence=Ghidra export: strings.tsv]"
            return
        # xrefs can also target a data/string address absent from functions.tsv.
        if command == 'xrefs' and address(target) is not None:
            entry = address(target)
        else:
            f = self.resolve(target)
            entry = address(f['entry'])
        if command == 'fn':
            yield f"{f['entry']} {compact(f['name'])} size={f['size']} cc={compact(f['calling_convention'])} callers={f['caller_count']} callees={f['callee_count']}"
            yield f"namespace={compact(f.get('namespace', ''))} source={f.get('source', '')}"
            yield 'export metadata trust=provisional evidence=Ghidra export: functions.tsv (size/cc/edge counts)'
            yield self.provenance(f['entry'])
            yield 'signature: ' + compact(f['signature']) + (' [trust=provisional evidence=Ghidra export: functions.tsv]' if not self.knowledge.get(entry, {}).get('signature') else '')
            yield 'comment: ' + compact(self.knowledge.get(entry, {}).get('comment', ''))
            yield 'callers: ' + ('; '.join(self.neighbours(entry, 'callers')) or '(none)')
            yield 'callees: ' + ('; '.join(self.neighbours(entry, 'callees')) or '(none)')
            yield 'decomp trust=provisional evidence=Ghidra export: decomp/' + f'{entry:08x}.c (analysis snapshot)'
            # Use only the trusted hex entry as a filename.
            filename = f'{entry:08x}.c'
            path = self.directory / 'decomp' / filename
            if not path.exists():
                yield f'decomp unavailable: {filename}'
                return
            with path.open(encoding='utf-8') as src:
                for index, line in enumerate(src):
                    if lines is not None and index >= lines:
                        yield f'... decomp trimmed to {lines} lines (increase --lines or use --full)'
                        break
                    yield line.rstrip('\r\n').replace('\r', '\\r')
            return
        seen = set()
        for x in self.read('xrefs.tsv'):
            if command == 'xrefs':
                if entry in (address(x['from_addr']), address(x['to_addr']),
                             address(x['from_func']), address(x['to_func'])):
                    yield (f"{x['type']} {self.label(x['from_func'])} @{x['from_addr']} -> "
                           f"{self.label(x['to_func'])} @{x['to_addr']} [edge trust=provisional evidence=Ghidra export: xrefs.tsv]")
            elif x['type'] == 'call':
                field, other = ('to_func', 'from_func') if command == 'callers' else ('from_func', 'to_func')
                if address(x[field]) == entry and x[other] and x[other] not in seen:
                    seen.add(x[other])
                    yield self.label(x[other]) + ' [edge trust=provisional evidence=Ghidra export: xrefs.tsv]'


def main(argv=None):
    # A common parent permits options both before and after the command.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--export', type=Path, default=argparse.SUPPRESS)
    common.add_argument('--knowledge', type=Path, default=argparse.SUPPRESS, help='directory containing git-authored names.tsv')
    common.add_argument('--full', action='store_true', default=argparse.SUPPRESS)
    common.add_argument('--lines', type=int, default=argparse.SUPPRESS, metavar='N')
    ap = argparse.ArgumentParser(description=__doc__, parents=[common])
    sub = ap.add_subparsers(dest='command', required=True)
    for command in ('fn', 'xrefs', 'callers', 'callees', 'find', 'stats'):
        p = sub.add_parser(command, parents=[common])
        if command != 'stats':
            p.add_argument('target')
    p = sub.add_parser('lint', parents=[common], help='validate ledger and stock header coverage; no export needed')
    p.add_argument('--stock-header', type=Path, default=DEFAULT_EXPORT.parent.parent / 'src/stock/stock.h')
    args = ap.parse_args(argv)
    lines = getattr(args, 'lines', None if getattr(args, 'full', False) else 40)
    if lines is not None and lines < 0:
        ap.error('--lines must be nonnegative')
    try:
        if args.command == 'lint':
            source = getattr(args, 'knowledge', DEFAULT_EXPORT.parent)
            count, stock = lint_names(source / 'names.tsv', args.stock_header)
            print(f'RE names OK: {count} rows; {stock} named stock symbols covered')
            return 0
        db = Database(getattr(args, 'export', DEFAULT_EXPORT), getattr(args, 'knowledge', None))
        result = iter(db.query(args.command, getattr(args, 'target', ''), lines))
        if getattr(args, 'full', False):
            for line in result:
                print(line)
        else:
            # Peek one extra line; reserve the sixtieth for the truncation notice.
            from itertools import islice
            first = list(islice(result, 61))
            if len(first) > 60:
                first = first[:59] + ['... output capped at 60 lines; use --full']
            for line in first:
                print(line)
        return 0
    except (OSError, ValueError, KeyError) as e:
        print(f're: {compact(e)}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
