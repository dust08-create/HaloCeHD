#!/usr/bin/env python3
"""Review aid for the frozen retail export's indirect-jump warnings (task 097).

Requires local stock XBE + capstone; never connects to Ghidra or hardware.
Fixed rows describe absolute 32-bit tables followed by code/alignment bytes.
All other dispatches remain TODO, including import thunks and callbacks.
"""
import sys
if __name__ == '__main__':
    sys.path.pop(0)
import argparse
import hashlib
from pathlib import Path
import re
import struct
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xbe_info import parse as parse_xbe
sys.path.insert(0, str(Path(__file__).resolve().parent))
from knowledge import JUMPS_HEADER, read_jumptables, write_tsv

STOCK_SHA = 'ed3a8e962351ad6c4b3b620768fb6a0bda658963390252439ea036d5ede3a3ac'


def audit(root, export=None):
    import capstone
    stock, _, sections = parse_xbe(root / 'base/defaultHaloCE.xbe')
    if hashlib.sha256(stock).hexdigest() != STOCK_SHA:
        raise ValueError('requires unmodified retail NTSC 1.0 XBE')
    decoder = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)

    def read(va, count):
        for section in sections:
            offset = va - section['va']
            if 0 <= offset and offset + count <= section['rs']:
                raw = section['ra'] + offset
                return stock[raw:raw+count]
        raise ValueError(f'VA 0x{va:x}+{count} is not backed by XBE section bytes')

    rows = {}
    warnings = 0
    inventory = root / 're/jumptables.tsv'
    reviewed = {int(row['addr'], 16): row for row in read_jumptables(inventory)
                if row['status'] == 'fixed'} if inventory.exists() else {}
    paths = sorted(((export or root / 're/export') / 'decomp').glob('*.c'))
    if not paths:
        raise ValueError('no decomp files; pass --export with the frozen Ghidra export')
    for path in paths:
        text = path.read_text(encoding='utf-8')
        entry = int(path.stem, 16)
        for match in re.finditer(r'Could not recover jumptable at (0x[0-9a-f]+)', text):
            warnings += 1
            addr = int(match[1], 16)
            source = f're/export/decomp/{path.name}:{text[:match.start()].count(chr(10))+1}'
            if addr in rows:
                rows[addr]['evidence'] += '; ' + source
                continue
            ins = next(decoder.disasm(read(addr, 16), addr))
            row = dict(addr=f'0x{addr:08x}', table_addr='', case_count='', status='TODO',
                       trust='provisional', evidence='task 097; '+source,
                       comment='TODO: '+ins.mnemonic+' '+ins.op_str+'; callback/import or table bounds unresolved; do not force a switch')
            table = re.fullmatch(r'dword ptr \[\w+\*4 \+ (0x[0-9a-f]+)\]', ins.op_str)
            if ins.mnemonic == 'jmp' and table:
                start = int(table[1], 16)
                targets = []
                while len(targets) < 4096:
                    value = struct.unpack('<I', read(start+4*len(targets), 4))[0]
                    if not entry <= value < start:
                        break
                    targets.append(value)
                instructions = {i.address for i in decoder.disasm(read(entry, start-entry), entry)}
                if not targets or not set(targets) <= instructions:
                    raise ValueError(f'{source}: table target is not an instruction boundary')
                after = read(start+4*len(targets), 16)
                # Retain boundary bytes for human review. A contiguous-pointer
                # scan alone is not proof of a switch or its extent; the checked-in
                # reviewed rows also require inspection of the surrounding code.
                row.update(table_addr=f'0x{start:08x}', case_count=str(len(targets)), status='fixed', trust='reviewed',
                           evidence=f'task 097 static retail sha256 {STOCK_SHA}; '+source,
                           comment=f'{ins.mnemonic} {ins.op_str}; contiguous absolute VA entries, all targets are instruction starts in enclosing code; next bytes {after.hex()}; targets '+','.join(f'0x{v:08x}' for v in targets))
                prior = reviewed.get(addr, {})
                if (prior.get('table_addr'), prior.get('case_count')) != (row['table_addr'], row['case_count']):
                    row.update(status='TODO', trust='provisional', comment='TODO: review candidate; '+row['comment'])
                else:
                    row['trust'] = prior['trust']
            rows[addr] = row
    return warnings, [rows[k] for k in sorted(rows)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--out', type=Path)
    parser.add_argument('--export', type=Path)
    args = parser.parse_args()
    warnings, rows = audit(args.root, args.export)
    write_tsv(args.out or args.root/'re/jumptables.tsv', JUMPS_HEADER, rows)
    fixed = sum(row['status'] == 'fixed' for row in rows)
    print(f'{warnings} warnings; {len(rows)} unique jumps; {fixed} fixed definitions, {len(rows)-fixed} TODO')


if __name__ == '__main__':
    main()
