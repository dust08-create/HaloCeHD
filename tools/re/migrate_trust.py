#!/usr/bin/env python3
"""One-time, idempotent provenance migration; preserve all existing RE cells."""
import sys
if __name__ == '__main__':
    sys.path.pop(0)
import argparse
from collections import Counter
from pathlib import Path
import re
sys.path.insert(0, str(Path(__file__).resolve().parent))
from knowledge import NAMES_HEADER, provenance, read_tsv, write_tsv


def migrate(root, legacy_notes=None):
    notes = Path(legacy_notes).read_text(encoding='utf-8') if legacy_notes else ''
    counts = {}
    for filename in ('xbsdb_names.tsv', 'hs_functions.tsv', 'hs_globals.tsv', 'names.tsv'):
        path = root / 're' / filename
        if not path.exists():
            continue
        legacy = NAMES_HEADER[:4]
        rows = read_tsv(path, legacy)
        header = list(rows[0]) if rows else legacy
        for key in ('trust', 'evidence'):
            if key not in header:
                header.append(key)
        if filename == 'names.tsv' and 'kind' not in header:
            header.append('kind')
        for row in rows:
            if filename == 'names.tsv':
                row.setdefault('kind', 'func' if row.get('signature') else 'unknown')
            # Confidence H means static code inspection, NOT hardware proof.
            source = f'{filename}: pre-task097; task 097 migration'
            if filename == 'xbsdb_names.tsv':
                source = 'task 902 XbSymbolDatabase scan; commit c00905da'
            if filename.startswith('hs_'):
                source = 'legacy RE notes section 2d; task 002 static table dump'
            if filename == 'names.tsv':
                source = 'pre-task097 import from legacy RE notes; task 097 migration'
            trust, evidence = provenance(row, source)
            # Upgrade only an explicit statement naming this exact address.
            addr = row.get('addr', '')
            if addr and not row.get('trust'):
                value = int(addr, 16)
                for line_no, line in enumerate(notes.splitlines(), 1):
                    values = [int(a, 16) for a in re.findall(r'0x[0-9a-fA-F]+', line)]
                    if value in values and re.search(r'(?i)HW[- ](?:confirmed|verified)', line) and not re.search(r'(?i)not |unverified|pending', line):
                        trust, evidence = 'hw-verified', f'{legacy_notes}:{line_no}; task 097 migration'
                        break
            if row.get('name', '').startswith('q_'):
                trust, evidence = 'provisional', row.get('evidence') or 'librarian q_: legacy suggestion; task 097 migration'
            row['trust'], row['evidence'] = trust, evidence
        preamble = [line for line in path.read_text(encoding='utf-8').splitlines()
                    if line.startswith('#') and not line.startswith('# addr\t')]
        write_tsv(path, header, rows, preamble)
        counts[filename] = dict(Counter(row['trust'] for row in rows))
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--legacy-notes', type=Path, help='optional external legacy evidence notes')
    args = parser.parse_args()
    for filename, counts in migrate(args.root, args.legacy_notes).items():
        print(filename, counts)


if __name__ == '__main__':
    main()
