"""Shared RE wire format and provenance validation; no Ghidra dependency."""
from pathlib import Path
import re

TRUST = {'hw-verified', 'reviewed', 'provisional'}
NAMES_HEADER = ['addr', 'name', 'signature', 'comment', 'trust', 'evidence', 'kind']
KINDS = {'func', 'data', 'label', 'unknown'}
JUMPS_HEADER = ['addr', 'table_addr', 'case_count', 'status', 'trust', 'evidence', 'comment']


def unescape(value):
    return re.sub(r'\\([\\tnr])', lambda m: {'\\': '\\', 't': '\t', 'n': '\n', 'r': '\r'}[m[1]], value)


def escape(value):
    return str(value).replace('\\', '\\\\').replace('\t', '\\t').replace('\r', '\\r').replace('\n', '\\n')


def provenance(row, fallback):
    """Legacy rows stay readable, but untracked export analysis is provisional."""
    trust = row.get('trust', 'provisional' if row.get('name', '').startswith('q_') else 'reviewed')
    evidence = row.get('evidence', 'librarian q_: legacy suggestion' if row.get('name', '').startswith('q_') else fallback)
    if trust not in TRUST or not evidence.strip():
        raise ValueError('invalid trust or empty evidence')
    if row.get('name', '').startswith('q_') and trust != 'provisional':
        raise ValueError('q_ names must remain provisional (rename after review)')
    return trust, evidence


def read_tsv(path, legacy_header=None):
    """Read backslash escaped TSV, accepting comment headers and legacy files."""
    header = None
    rows = []
    for number, line in enumerate(Path(path).read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip():
            continue
        if line.startswith('#'):
            cells = line[1:].strip().split('\t')
            if cells[0] == 'addr' and len(cells) > 1:
                header = ['kind' if v.startswith('kind(') else 'confidence' if v.startswith('confidence(')
                          else 'note' if v == 'note/evidence' else v for v in cells]
            continue
        cells = list(map(unescape, line.split('\t')))
        if header is None and cells[0] in {'addr', 'index', 'entry', 'from_func'}:
            header = cells
            continue
        if header is None:
            if legacy_header is None:
                raise ValueError(f'{path}:{number}: missing header')
            header = legacy_header
        if len(cells) > len(header):
            raise ValueError(f'{path}:{number}: too many fields')
        if 'trust' in header and len(cells) != len(header):
            raise ValueError(f'{path}:{number}: missing provenance fields')
        rows.append(dict(zip(header, cells)))
    return rows


def write_tsv(path, header, rows, preamble=()):
    with Path(path).open('w', encoding='utf-8', newline='\n') as stream:
        for line in preamble:
            stream.write(line + '\n')
        stream.write('\t'.join(header) + '\n')
        for row in rows:
            stream.write('\t'.join(escape(row.get(k, '')) for k in header) + '\n')


def read_names(path):
    rows = read_tsv(path, NAMES_HEADER[:4])
    seen = set()
    names = {}
    for row in rows:
        addr = int(row['addr'], 16)
        if addr in seen or not row.get('name', '').strip():
            raise ValueError(f'duplicate address or empty name: {row["addr"]}')
        seen.add(addr)
        if row['name'] in names and names[row['name']] != addr:
            raise ValueError(f'name {row["name"]} used at two addresses: {names[row["name"]]:08x}, {addr:08x}')
        names[row['name']] = addr
        row['trust'], row['evidence'] = provenance(row, f'{Path(path).name}: legacy row')
        row.setdefault('kind', 'func' if row.get('signature') else 'unknown')
        if row['kind'] not in KINDS:
            raise ValueError(f'invalid kind: {row["kind"]}')
    return rows


def stock_symbols(path):
    """Yield named absolute stock VAs; exclude layout/member offsets."""
    for number, line in enumerate(Path(path).read_text(encoding='utf-8').splitlines(), 1):
        match = re.match(r'^\s*#define\s+(STK_\w+)\s+(0x[0-9a-fA-F]+)[uUlL]*\b', line)
        if match and 0x10000 <= int(match[2], 16) < 0x3b5000:
            yield dict(addr=int(match[2], 16), name=match[1], line=number, evidence=line)


def lint_names(path, stock_header):
    """Validate the authored ledger and coverage without opening an export."""
    # Inspect raw cells too: legacy defaults must not conceal missing provenance.
    for row in read_tsv(path, NAMES_HEADER[:4]):
        if not re.fullmatch(r'(?:0x)?[0-9a-fA-F]{8}', row['addr']):
            raise ValueError(f'address must have 8 hex digits: {row["addr"]}')
        if row.get('trust') not in TRUST or not row.get('evidence', '').strip():
            raise ValueError('invalid trust or empty evidence')
        if row.get('kind') not in KINDS:
            raise ValueError(f'invalid or missing kind: {row.get("kind", "")}')
    rows = read_names(path)
    addresses = {int(row['addr'], 16) for row in rows}
    symbols = list(stock_symbols(stock_header))
    missing = [symbol for symbol in symbols if symbol['addr'] not in addresses]
    if missing:
        raise ValueError('stock symbols missing from ledger: ' + ', '.join(
            f'{symbol["name"]}=0x{symbol["addr"]:08x} (line {symbol["line"]})' for symbol in missing))
    return len(rows), len(symbols)


def read_jumptables(path):
    rows = read_tsv(path)
    seen = set()
    for row in rows:
        addr = int(row['addr'], 16)
        if addr in seen:
            raise ValueError(f'duplicate jump address: {row["addr"]}')
        seen.add(addr)
        row['trust'], row['evidence'] = provenance(row, '')
        if row['status'] not in {'fixed', 'TODO'}:
            raise ValueError('jump status must be fixed or TODO')
        if row['status'] == 'fixed':
            if row['trust'] == 'provisional' or int(row['table_addr'], 16) <= 0 or not 0 < int(row['case_count']) <= 4096:
                raise ValueError('fixed jump requires reviewed evidence, a table and 1..4096 cases')
        elif row['trust'] != 'provisional':
            raise ValueError('TODO jump must be provisional')
    return rows


def type_rows(path):
    """Each RE_TYPE marker owns one C declaration; parser receives no metadata."""
    text = Path(path).read_text(encoding='utf-8')
    marker = re.compile(r'^// RE_TYPE (\w+)\t([^\t\n]+)\t([^\n]+)\n', re.M)
    matches = list(marker.finditer(text))
    if not matches:
        raise ValueError('types.h has no RE_TYPE declarations')
    seen = set()
    for i, match in enumerate(matches):
        row = dict(name=match[1], trust=match[2], evidence=match[3])
        provenance(row, '')
        if row['name'] in seen:
            raise ValueError('duplicate type: ' + row['name'])
        seen.add(row['name'])
        row['declaration'] = text[match.end():matches[i+1].start() if i+1 < len(matches) else len(text)].strip()
        if not row['declaration'] or not row['declaration'].endswith(';'):
            raise ValueError('incomplete type declaration: ' + row['name'])
        yield row


def parse_types(path, parser):
    """Host adapter for fake/real parsers; production Java uses identical markers."""
    return [(row, parser.parse(row['declaration'])) for row in type_rows(path)
            if row['trust'] != 'provisional']
