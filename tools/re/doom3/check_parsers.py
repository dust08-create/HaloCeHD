#!/usr/bin/env python3
"""Focused synthetic parser checks, plus optional read-only retail verification.
Usage: python3 -IB check_parsers.py [--retail INPUT_DIR EXTRACTED_DIR]
EXTRACTED_DIR is the common parent of assets/ and level/ from README extraction commands.
No data or listings are written. Fixtures below are invented, not retail bytes.
"""
import argparse
from pathlib import Path
import struct
import sys
import tempfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gfc
import gob_extract
import mdv_scan
import proc_scan
import xvu_dis


def rejects(fn, *args):
    try: fn(*args)
    except ValueError: return
    raise AssertionError(f'{fn.__name__} accepted malformed input')


def synthetic():
    gob_extract.selftest(); xvu_dis.selftest()
    with tempfile.TemporaryDirectory(prefix='doom3-parser-check-') as tmp:
        root = Path(tmp)
        for name in ('../escape', './base/../../escape', '/absolute', 'C:\\absolute'):
            rejects(gob_extract.safe_path, root, name)
        (root/'link').symlink_to(root.parent, target_is_directory=True)
        rejects(gob_extract.safe_path, root, 'link/escape')
        assert gob_extract.safe_path(root, '.\\base\\ok') == str(root/'base'/'ok')
        # Compressed output is capped, rather than trusted to fit a catalog count.
        blob = b'STBLz' + zlib.compress(b'a'*65537) + b'ENBL'
        cat = dict(chunks=[(len(blob), 0, gfc.END)])
        f = dict(name='test', chain=[0], size=65537)
        rejects(gob_extract.member, cat, blob, f)
        blob = b'STBLz' + zlib.compress(b'abc') + b'ENBL'
        cat['chunks'] = [(len(blob), 0, gfc.END)]; f['size'] = 3
        assert gob_extract.member(cat, blob, f) == b'abc'
        rejects(gob_extract.member, cat, blob, f, 1)
        rejects(gob_extract.member, cat, blob[:-1], f)
        rejects(gob_extract.member, cat, blob[:-4]+b'FAIL', f)
        # Cycles and counts are rejected before following attacker-controlled chains.
        name = b'test\0'.ljust(gfc.NAME_LEN, b'\0')
        header = struct.pack('>4I', 0x8008, len(blob), 1, 1)
        tail = struct.pack('>I3I', 0, 0, 3, 0) + name
        path = root/'test.gfc'
        path.write_bytes(header + struct.pack('>3I', len(blob), 0, 0) + tail)
        rejects(gfc.parse, path)
        path.write_bytes(struct.pack('>4I', 0x8008, 0, 0xffffffff, 1))
        rejects(gfc.parse, path)
    # Comments and whitespace belong to the text header, never to the binary payload.
    header = b'shadowModel { /*n*/ "fixture" /*v*/ 3 0 0 3 1\n# '
    island = struct.pack('<6f', 0,0,0, 1,1,1)
    island += struct.pack('<12h', 0,0,0,1, 32767,0,0,1, 0,32767,0,1)
    island += struct.pack('<3H', 0,1,2)
    blob = header + island + b' # }'
    recs = proc_scan.scan(blob)
    assert len(recs) == 1 and recs[0]['bin_bytes'] == 54 and recs[0]['w_values'] == [1]
    rejects(proc_scan.scan, blob[:-4])
    rejects(proc_scan.scan, header + island[:-2] + struct.pack('<H', 3) + b' # }')
    # Minimal mesh: one joint, one surface, three points, one triangle, no edge section.
    def string(s): return struct.pack('<i', len(s)) + s
    mesh = b'MDVVersion' + struct.pack('<3i', 1, 1, 1)
    mesh += string(b'joint') + struct.pack('<i6f', -1, 0,0,0,0,0,0)
    mesh += string(b'material') + struct.pack('<i', 3)
    mesh += b''.join(struct.pack('<5f', *v) for v in ((0,0,0,0,0),(1,0,0,1,0),(0,1,0,0,1)))
    mesh += struct.pack('<3i3f', -96,999,999,1,0,0)*3
    mesh += struct.pack('<4i', 1, 0,1,2)
    result = mdv_scan.scan(mesh)
    assert result['meshes'][0]['topology']['open'] == 3
    for bad in (mesh[:-1], mesh+b'edge', mesh[:-4]+struct.pack('<i', 3)):
        rejects(mdv_scan.scan, bad)
    print('synthetic parser checks OK')


def retail(inputs, extracted):
    from nv2a_vsh.disassemble import disassemble_to_instructions
    for archive, pattern, expected in (('assets', 'shaders', 66),
                                       ('alphalabs1_1', 'imp.mdvmesh', 1),
                                       ('alphalabs1_1', 'alphalabs1_1.proc.x', 1)):
        cat = gfc.parse(inputs/(archive+'.gfc')); gob = (inputs/(archive+'.gob')).read_bytes()
        assert len(gob) == cat['gob_size']
        files = [f for f in cat['files'] if pattern in f['name']]
        assert len(files) == expected
        for f in files:
            # Every member also extracts identically from its minimal archive range.
            data = gob_extract.member(cat, gob, f)
            lo = min(cat['chunks'][i][1] for i in f['chain'])
            hi = max(cat['chunks'][i][1]+cat['chunks'][i][0] for i in f['chain'])
            allowed = ((0x380800, 0x3a1033) if archive == 'assets' else
                       (0x33c000, 0x341846) if pattern == 'imp.mdvmesh' else (0x23800, 0x143c13))
            assert allowed[0] <= lo < hi <= allowed[1]
            assert data == gob_extract.member(cat, gob[lo:hi], f, lo)
            root = extracted/('assets' if archive == 'assets' else 'level')
            assert Path(gob_extract.safe_path(root, f['name'])).read_bytes() == data
    shaders = list((extracted/'assets'/'base'/'shaders').glob('*.xvu'))
    assert len(shaders) == 49
    for path in shaders:
        _, slots = xvu_dis.load(path)
        # Independent bit-field extraction agrees with the installed reference formatter.
        for words, ref in zip(slots, disassemble_to_instructions(slots)):
            f = xvu_dis.decode(words)
            assert f['mac'] == xvu_dis.MAC[int(ref.mac)] and f['ilu'] == xvu_dis.ILU[int(ref.ilu)]
            assert f['relative'] == ref.a0x and f['final'] == ref.final
            if f['const'] is not None: assert f['const'] == ref.const_reg
            if f['input'] is not None: assert f['input'] == ref.input_reg
    mesh = mdv_scan.scan(next((extracted/'level').rglob('imp.mdvmesh')).read_bytes())
    shadows = proc_scan.report(proc_scan.scan(next((extracted/'level').rglob('*.proc.x')).read_bytes()))
    assert mesh['trailing_bytes'] == 0 and len(shadows['models']) == 143
    assert shadows['totals']['payload_bytes'] == 752540
    print(f'retail checks OK: 68 members (full and ranged), {len(shaders)} shaders, '
          f'{mesh["file_bytes"]} mesh bytes fully consumed, 143 shadow islands')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--retail', nargs=2, type=Path, metavar=('INPUT_DIR', 'EXTRACTED_DIR'))
    a = ap.parse_args(); synthetic()
    if a.retail: retail(*a.retail)
