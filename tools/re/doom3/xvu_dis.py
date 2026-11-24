#!/usr/bin/env python3
"""Static NV2A .xvu decoder: strict 4-byte header + 16-byte slots, raw field statistics,
and numbered mnemonic listing via the already installed nv2a-vsh package. Never executes input.
Constant numbers are hardware slots (D3D index + 96). An indirect c[A0+96] with
A0 = 3*j-96 reads hardware row 3*j; do not count the base as a direct c96 read.
--selftest uses synthetic instructions only. --quiet omits program listings.
"""
import argparse
from collections import Counter
from pathlib import Path
import struct

MAC = ('NOP', 'MOV', 'MUL', 'ADD', 'MAD', 'DP3', 'DPH', 'DP4', 'DST', 'MIN', 'MAX', 'SLT', 'SGE', 'ARL')
ILU = ('NOP', 'MOV', 'RCP', 'RCC', 'RSQ', 'EXP', 'LOG', 'LIT')
# Source ports consumed by each MAC opcode. ILU consumes port C.
PORTS = ('', 'A', 'AB', 'AC', 'ABC', 'AB', 'AB', 'AB', 'AB', 'AB', 'AB', 'AB', 'AB', 'A')


def decode(words):
    """Decode architectural fields independently of the mnemonic formatter.

    Word 0 is reserved. Word 1: input/constant selectors + MAC/ILU opcodes;
    word 2: A/B port muxes; word 3: C mux, destination masks, relative and end bits.
    Mux 1 = temporary, 2 = input, 3 = constant; MAC and ILU share source selectors.
    """
    if len(words) != 4: raise ValueError('a slot needs four dwords')
    _, b, c, d = words
    mac, ilu = (b >> 21) & 15, (b >> 25) & 7
    if mac >= len(MAC): raise ValueError('unknown MAC opcode')
    muxes = dict(A=(c >> 26) & 3, B=(c >> 11) & 3, C=(d >> 28) & 3)
    ports = set(PORTS[mac] + ('C' if ilu else ''))
    used = {muxes[p] for p in ports}
    return dict(mac=MAC[mac], ilu=ILU[ilu], final=bool(d & 1), relative=bool(d & 2),
                const=(b >> 13) & 255 if 3 in used else None,
                input=(b >> 9) & 15 if 2 in used else None,
                mac_mask=(d >> 24) & 15, ilu_mask=(d >> 16) & 15, output_mask=(d >> 12) & 15)


def parse(data):
    if len(data) < 4: raise ValueError('truncated .xvu header')
    typ, n = struct.unpack_from('<HH', data)
    if typ != 0x2078 or not 1 <= n <= 136 or len(data) != 4 + 16 * n:
        raise ValueError('invalid .xvu type, count or length')
    slots = list(struct.iter_unpack('<4I', data[4:]))
    fields = [decode(s) for s in slots]
    if [i for i, f in enumerate(fields) if f['final']] != [n-1]:
        raise ValueError('end marker must occur only in the last slot')
    return typ, slots


def load(path): return parse(Path(path).read_bytes())


def summarize(slots):
    fields = [decode(s) for s in slots]
    return dict(instructions=len(slots),
                mac=dict(Counter(f['mac'] for f in fields)), ilu=dict(Counter(f['ilu'] for f in fields)),
                arl=sum(f['mac'] == 'ARL' for f in fields),
                relative_reads=sum(f['relative'] and f['const'] is not None for f in fields),
                direct_constants=sorted({f['const'] for f in fields if f['const'] is not None and not f['relative']}),
                relative_bases=sorted({f['const'] for f in fields if f['const'] is not None and f['relative']}),
                inputs=sorted({f['input'] for f in fields if f['input'] is not None}),
                dual_slots=sum(f['mac'] != 'NOP' and f['ilu'] != 'NOP' for f in fields),
                nop_slots=sum(f['mac'] == 'NOP' and f['ilu'] == 'NOP' for f in fields))


def selftest():
    from nv2a_vsh.assemble import assemble
    from nv2a_vsh.disassemble import disassemble
    # Our own fixture, unrelated to any retail program.
    slots, errors = assemble('ARL A0, v1.z\nDP4 R3.x, v0, c[A0+96]\n'
                             'MUL R4.xyz, R3, v2.x + RCP R1.x, R3.w\nMOV oPos, R4\n')
    assert not errors, errors
    blob = struct.pack('<HH', 0x2078, len(slots)) + b''.join(struct.pack('<4I', *s) for s in slots)
    assert parse(blob)[1] == [tuple(s) for s in slots]
    result = summarize(slots)
    assert result['arl'] == 1 and result['relative_reads'] == 1
    assert result['relative_bases'] == [96] and result['inputs'] == [0, 1, 2]
    assert result['dual_slots'] == 1 and 'c[A0+96]' in disassemble(slots, explain=False)[1]
    for bad in (blob[:-1], blob + b'\0', b'', blob[:2] + b'\xff\xff' + blob[4:]):
        try: parse(bad)
        except ValueError: pass
        else: raise AssertionError('accepted malformed header / body')
    print('xvu selftest OK')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('files', nargs='*'); ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--selftest', action='store_true')
    a = ap.parse_args()
    if a.selftest: selftest()
    from nv2a_vsh.disassemble import disassemble
    for path in a.files:
        typ, slots = load(path)
        print(f'{path}: type {typ:#x} {summarize(slots)}')
        if not a.quiet:
            for i, line in enumerate(disassemble(slots, explain=False)):
                print(f'  {i:03d} (+{4+16*i:#06x}) {line}')
