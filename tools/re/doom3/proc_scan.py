#!/usr/bin/env python3
"""Read shadowModel binary islands in an extracted retail .proc.x. Never execute input.
Header: name, vertex count, index counts (no caps / no front caps / all), plane bits.
Binary after '# ': LE float3 min/max, SHORT4 vertices, u16 indexes, closing '#'.
Checks every index, w, bounds and exact closing delimiter. JSON contains metadata only.
Usage: python3 -IB proc_scan.py FILE.proc.x [--json | --markdown] [--max N]
"""
import argparse
import json
import math
import re
import struct
from pathlib import Path

SPACE = rb'(?:\s|/\*.*?\*/|//[^\r\n]*)*'
TOK = re.compile(SPACE + rb'("[^"\r\n]*"|-?\d+)', re.S)
START = re.compile(rb'\bshadowModel\s*\{')


def scan(d, maxn=None):
    out, pos = [], 0
    while (m := START.search(d, pos)) and (maxn is None or len(out) < maxn):
        p, toks = m.end(), []
        for _ in range(6):
            t = TOK.match(d, p)
            if not t: raise ValueError(f'invalid shadow header at {p:#x}')
            toks.append(t[1]); p = t.end()
        if not toks[0].startswith(b'"'): raise ValueError('missing model name')
        name = toks[0][1:-1].decode('latin1')
        nv, nc, nfc, ni, pb = map(int, toks[1:])
        if not (0 <= nv <= 65536 and 0 <= nc <= nfc <= ni <= len(d) // 2):
            raise ValueError('invalid shadow counts')
        if any(n % 3 for n in (nc, nfc, ni)): raise ValueError('non-triangle index count')
        h = re.compile(SPACE + rb'# ').match(d, p)
        if not h: raise ValueError(f'missing binary marker at {p:#x}')
        b = h.end(); v = b + 24; idx = v + 8 * nv; end = idx + 2 * ni
        if end > len(d) or not re.match(rb'\s*#\s*}', d[end:end+32]):
            raise ValueError(f'bad binary length / closing marker in {name}')
        bounds = struct.unpack_from('<6f', d, b)
        if not all(math.isfinite(x) for x in bounds) or any(bounds[k] > bounds[k+3] for k in range(3)):
            raise ValueError('invalid bounds')
        verts = list(struct.iter_unpack('<4h', d[v:idx]))
        indexes = [x[0] for x in struct.iter_unpack('<H', d[idx:end])]
        if any(x >= nv for x in indexes): raise ValueError('index out of range')
        if any(x[3] not in (0, 1) for x in verts): raise ValueError('invalid homogeneous w')
        out.append(dict(name=name, header_offset=m.start(), binary_offset=b,
                        verts=nv, noCaps=nc, noFrontCaps=nfc, indexes=ni, planeBits=pb,
                        bounds=bounds, vertex_bytes=nv*8, index_bytes=ni*2,
                        bin_bytes=end-b, w_values=sorted({x[3] for x in verts}),
                        xyz_min=[min(x[k] for x in verts) for k in range(3)] if nv else [],
                        xyz_max=[max(x[k] for x in verts) for k in range(3)] if nv else []))
        pos = end
    return out


def report(recs):
    totals = {key: sum(r[key] for r in recs) for key in
              ('verts', 'indexes', 'vertex_bytes', 'index_bytes', 'bin_bytes')}
    totals['models'] = len(recs)
    totals['bounds_bytes'] = 24 * len(recs)
    totals['payload_bytes'] = totals['vertex_bytes'] + totals['index_bytes']
    return dict(models=recs, totals=totals)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('file', type=Path)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument('--json', action='store_true'); mode.add_argument('--markdown', action='store_true')
    ap.add_argument('--max', type=int)
    a = ap.parse_args(); result = report(scan(a.file.read_bytes(), a.max))
    if a.json: print(json.dumps(result, indent=2))
    elif a.markdown:
        print('| Prelight name suffix | Verts | Indexes | VB B | IB B | Binary B |')
        print('|---|---:|---:|---:|---:|---:|')
        for r in result['models']:
            name = r['name'].removeprefix('_prelight_').replace('|', r'\|')
            print(f"| {name} | {r['verts']} | {r['indexes']} | {r['vertex_bytes']} | "
                  f"{r['index_bytes']} | {r['bin_bytes']} |")
        t = result['totals']
        print(f"| **Total ({t['models']})** | **{t['verts']}** | **{t['indexes']}** | "
              f"**{t['vertex_bytes']}** | **{t['index_bytes']}** | **{t['bin_bytes']}** |")
    else:
        for r in result['models']: print(r)
        print('totals:', result['totals'])
