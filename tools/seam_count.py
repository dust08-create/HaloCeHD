#!/usr/bin/env python3
"""seam_count.py - offline SEAM counter (task 042 P0). Built on halomap.py.

Per map and per structure BSP: surfaces, kept triangles (the culler's material filter, proposal 1.2), material vcount sum,
welded vertices, raw / flat / kept edges (a Python model of src/seam.c's se_weld + se_edge + the flat rule, float32 maths),
breakables, shader histogram, the partition check (1.4 item 4), resident MB for the 48 B and 32 B edge formats, estimated build
time, compact cache-file size; and the BSP list with switch_bsp calls found in the scenario's compiled scripts.

  python3 -I tools/seam_count.py maps/b30.map [more.map ...] [--json out.json] [--quiet]

Memory units: MB = 2^20 bytes. Formats (seam.c, task 038): vertex 32 B resident (position + per-frame memo), line VB 12 B / vertex,
edge 48 B (two planes inline) or 32 B (D5: snorm16 normals), triangle record 12 B per BSP surface in 4096-surface pages (48 KB),
plane-side cache 2 B / edge.
"""
import struct, sys, os, json
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from halomap import HaloMap

STRIDES = [56, 32, 20, 8, 68, 32, 24, 36, 20, 16, 16, 8]       # xbe 0x1E0AB4 (the retail RE notes 2e Q3)
TRANSPARENT = {1, 5, 6, 7, 8, 9, 10}                           # shader type word +0x24: cb_transparent (0x54186)
SE_MAXV, SE_MAXE = 65534, 131072
FLAT_C, CREASE_C = np.float32(0.99985), np.float32(0.8660254)
MB = float(1 << 20)
# cost model (proposal section 2): us per triangle, (low, high)
COST = {'bulk': {1.4: (0.7, 1.2), 0.733: (1.1, 2.0)}, 'setri': {1.4: (1.5, 3.0), 0.733: (2.5, 5.0)}}


class Blob:
    """One BSP image: file offset / size / load address from the scenario BSP block; pointers inside are VAs in [la, la+size)."""
    def __init__(s, d, off, size, la):
        s.d, s.off, s.size, s.la = d, off, size, la
    def ok(s, va, n): return s.la <= va and va + n <= s.la + s.size and n >= 0
    def rd(s, va, n):
        if not s.ok(va, n): raise ValueError('pointer %08x+%x outside the BSP image' % (va, n))
        o = s.off + va - s.la; return s.d[o:o + n]
    def u32(s, va): return struct.unpack('<I', s.rd(va, 4))[0]
    def u16(s, va): return struct.unpack('<H', s.rd(va, 2))[0]


def bsp_entries(M):
    T = M.tags[0]['data']                                      # scenario tag data
    n, p = struct.unpack('<II', M.rd(T + 0x5A4, 8))
    out = []
    for i in range(n):
        off, size, la, _, _, nm, _, tid = struct.unpack('<8I', M.rd(p + 0x20 * i, 0x20))
        t = M.byid.get(tid)
        out.append(dict(i=i, off=off, size=size, la=la, tag=(t['name'] if t else '?')))
    return out


def shader_info(M, hid):
    """(class, type word, flags word) of the shader tag, or None."""
    if hid in (0xFFFFFFFF, 0xFFFF): return None
    t = M.byid.get(hid)
    if t is None and (hid & 0xFFFF) < len(M.tags): t = M.tags[hid & 0xFFFF]
    if t is None or not t['data']: return None
    try: return t['cls'], M.u16(t['data'] + 0x24), M.u16(t['data'] + 0x28)
    except Exception: return None


def parse_bsp(M, e):
    """-> dict(ns, surf (ns,3) u16, mats [...]) in the culler's walk order (lightmap-major)."""
    B = Blob(M.d, e['off'], e['size'], e['la'])
    T = B.u32(B.la)
    ns, sp, nl, lp = struct.unpack('<IIII', B.rd(T + 0xF8, 16)[:8] + B.rd(T + 0x104, 8))
    surf = np.frombuffer(B.rd(sp, ns * 6), '<u2').reshape(ns, 3) if ns else np.zeros((0, 3), '<u2')
    mats = []
    for l in range(nl):
        L = lp + 0x20 * l
        nm, pm = struct.unpack('<II', B.rd(L + 0x14, 8))
        for m in range(nm):
            Mp = pm + 0x100 * m
            b = B.rd(Mp, 0x100)
            hid, = struct.unpack_from('<I', b, 0xC)
            first, cnt = struct.unpack_from('<II', b, 0x14)
            brk, = struct.unpack_from('<H', b, 0xAC)
            dtype, dcount = struct.unpack_from('<HxxI', b, 0xB0)
            res, = struct.unpack_from('<I', b, 0xB0 + 0x10)
            data = 0; stride = 0
            if dtype <= 11:
                stride = STRIDES[dtype]
                try: data = B.u32(res + 4)
                except Exception: data = 0
            si = shader_info(M, hid)
            why = None
            if si is None: why = 'noshader'
            elif si[1] in TRANSPARENT: why = 'transparent'
            elif si[2] & 1: why = 'alpha'
            elif not (dtype <= 11 and stride >= 12 and dcount <= 0x10000 and data and B.ok(data, dcount * stride)): why = 'vbdesc'
            mats.append(dict(l=l, m=m, first=first, cnt=cnt, brk=(brk != 0xFFFF), shader=(si[0] if si else '-'), stype=(si[1] if si else -1),
                             why=why, vc=dcount, stride=stride, data=data, dtype=dtype))
    return dict(B=B, ns=ns, surf=surf, mats=mats, nl=nl)


def partition(ns, mats):
    """1.4 item 4: the walk is only right if the materials, in walk order, tile [0, ns) ascending with no gap or overlap."""
    pos = gaps = overl = back = 0
    for m in mats:
        if m['cnt'] == 0: continue
        if m['first'] < pos: overl += pos - m['first']; back += 1
        elif m['first'] > pos: gaps += m['first'] - pos
        pos = max(pos, m['first'] + m['cnt'])
    tail = max(0, ns - pos); over = max(0, pos - ns)
    return dict(ok=(gaps == 0 and overl == 0 and tail == 0 and over == 0), gaps=gaps, overlap=overl, backsteps=back, tail=tail, over=over)


def build_model(bits, skip):
    """bits (T,3,3) uint32; skip (T,) bool = triangles se_tri leaves before welding (native degenerate, index >= vcount)."""
    T = len(bits)
    r = dict(tris=T, skipped=int(skip.sum()), nv=0, nf=0, raw=0, flat=0, kept=0, open=0, crease=0, nonman=0, incons=0, badv=0, zero=0, dup=0)
    if T == 0: return r
    pos = bits.view(np.float32)
    fin = (np.abs(pos) < np.float32(1e5)).all(axis=2)                 # (T,3) corner finite and sane
    live = ~skip
    wm = live[:, None] & np.stack([fin[:, 0], fin[:, 0] & fin[:, 1], fin.all(axis=1)], axis=1)   # corner k is welded iff corners 0..k are fine
    r['badv'] = int((live & ~fin.all(axis=1)).sum())
    flat_bits = np.ascontiguousarray(bits[wm])                          # (N,3) rows in (tri, corner) order
    vid = np.full((T, 3), -1, np.int64)
    if len(flat_bits):
        v = flat_bits.view([('', np.uint32)] * 3).ravel()
        u, inv = np.unique(v, return_inverse=True)
        r['nv'] = int(len(u)); vid[wm] = inv.ravel()
    good = live & fin.all(axis=1)
    dist = (vid[:, 0] != vid[:, 1]) & (vid[:, 1] != vid[:, 2]) & (vid[:, 0] != vid[:, 2])
    r['dup'] = int((good & ~dist).sum())
    good &= dist
    A, B_, C = pos[:, 0], pos[:, 1], pos[:, 2]
    u_, w_ = B_ - A, C - A
    n = np.stack([u_[:, 1] * w_[:, 2] - u_[:, 2] * w_[:, 1], u_[:, 2] * w_[:, 0] - u_[:, 0] * w_[:, 2], u_[:, 0] * w_[:, 1] - u_[:, 1] * w_[:, 0]], axis=1)
    with np.errstate(all='ignore'):
        l2 = n[:, 0] * n[:, 0] + n[:, 1] * n[:, 1] + n[:, 2] * n[:, 2]
        okp = good & (l2 > np.float32(1e-12))
        r['zero'] = int((good & ~okp).sum())
        n = n * (np.float32(1.0) / np.sqrt(l2))[:, None]
    idx = np.nonzero(okp)[0]
    r['nf'] = int(len(idx))
    if len(idx) == 0: return r
    n = n[idx]; V = vid[idx]
    P = np.stack([V[:, 0], V[:, 1], V[:, 2]], axis=1); Q = np.roll(P, -1, axis=1)
    p = P.ravel(); q = Q.ravel()                                          # face-corner order = build order (tri, k)
    face = np.repeat(np.arange(len(idx)), 3)
    lo = np.minimum(p, q).astype(np.uint64); hi = np.maximum(p, q).astype(np.uint64)
    key = (lo << np.uint64(32)) | hi
    order = np.argsort(key, kind='stable')                                # stable: keeps build order inside an edge
    ks = key[order]
    start = np.r_[True, ks[1:] != ks[:-1]]
    gi = np.nonzero(start)[0]
    gn = np.diff(np.r_[gi, len(ks)])
    r['raw'] = int(len(gi))
    r['open'] = int((gn == 1).sum())
    two = gi[gn >= 2]
    f1 = order[two]; f2 = order[two + 1]
    n1 = n[face[f1]]; n2 = n[face[f2]]
    c = n1[:, 0] * n2[:, 0] + n1[:, 1] * n2[:, 1] + n1[:, 2] * n2[:, 2]
    inc = p[f1] == p[f2]
    flat = ~inc & (c > FLAT_C)
    crease = inc | (~flat & (c < CREASE_C))
    r['incons'] = int(inc.sum()); r['flat'] = int(flat.sum()); r['crease'] = int(crease.sum())
    r['nonman'] = int((gn >= 3).sum())
    r['kept'] = r['raw'] - r['flat']
    return r


def sizes(nv, raw, kept, ns, nf=None):
    """Bytes. Resident (compacted set: flat edges dropped, build tables freed) per record format; the build peak; the cache file.
      res48: today's records (vertex 32 B incl. the per-frame memo, 12 B line VB, edge 48 B, 12 B triangle record per surface in 48 KB pages,
             2 B plane-side cache per edge).
      res32: D5, edge 32 B (snorm16 normals).
      resM : res32 + the memo-free vertex (12 B: the memo becomes a small per-frame cache) + 6 B triangle records (3 x u16: after
             compaction kept edges < 65536 in every BSP) in 24 KB pages.
      resMM: resM + 24 B edge (d1 / d2 recomputed from the endpoint: a dependent vertex read per plane test, a P3 measurement).
    File = the same arrays without runtime-only parts (no memo, no plane cache), 12 B positions."""
    pages = -(-ns // 4096) * 49152 if ns else 0
    pages6 = -(-ns // 4096) * 24576 if ns else 0
    pc = kept * 2
    res48 = nv * 32 + nv * 12 + pages + pc + kept * 48
    res32 = nv * 32 + nv * 12 + pages + pc + kept * 32
    resM = nv * 12 + nv * 12 + pages6 + pc + kept * 32
    resMM = nv * 12 + nv * 12 + pages6 + pc + kept * 24
    f = lambda e, t: (64 + nv * 12 + ns * t + kept * e) if ns else 64
    peak = nv * 32 + 768 * 1024 + raw * 48 + pages + (256 + 1024 + 16) * 1024      # today's records + WC VB + weld / edge hash / flat bitset
    return dict(res48=res48, res32=res32, resM=resM, resMM=resMM, file48=f(48, 12), file32=f(32, 12), fileM=f(32, 6), fileMM=f(24, 6), peak=peak)


def count_bsp(M, e):
    P = parse_bsp(M, e)
    B, ns, surf, mats = P['B'], P['ns'], P['surf'], P['mats']
    r = dict(i=e['i'], tag=e['tag'], blob_mb=e['size'] / MB, ns=ns, nl=P['nl'], nmat=len(mats))
    r['part'] = partition(ns, mats)
    kept = [m for m in mats if m['why'] is None]
    r['kept_mats'] = len(kept)
    r['excl'] = {w: sum(1 for m in mats if m['why'] == w) for w in ('noshader', 'transparent', 'alpha', 'vbdesc')}
    r['excl_tris'] = {w: sum(m['cnt'] for m in mats if m['why'] == w) for w in ('noshader', 'transparent', 'alpha', 'vbdesc')}
    r['kept_tris'] = sum(m['cnt'] for m in kept)
    r['vc_sum'] = sum(m['vc'] for m in kept)
    r['vc_max'] = max([m['vc'] for m in kept] or [0])
    r['brk_mats'] = sum(1 for m in mats if m['brk']); r['brk_tris'] = sum(m['cnt'] for m in mats if m['brk'])
    h = {}
    for m in mats: k = '%s/%d%s' % (m['shader'], m['stype'], '' if m['why'] is None else '*'); h[k] = h.get(k, 0) + m['cnt']
    r['shaders'] = h
    # needed read bytes: surfaces + material headers + the position VBs of kept materials
    r['read_bytes'] = ns * 6 + len(mats) * 0x100 + sum(m['vc'] * m['stride'] for m in kept)
    # corners
    chunks = []; skips = []
    for m in kept:
        c = min(m['cnt'], max(0, ns - m['first']))
        if c <= 0: continue
        ix = surf[m['first']:m['first'] + c].astype(np.int64)
        raw = np.frombuffer(B.rd(m['data'], m['vc'] * m['stride']), np.uint8).reshape(m['vc'], m['stride'])[:, :12]
        posb = np.ascontiguousarray(raw).view('<u4').reshape(m['vc'], 3)
        native = (ix[:, 0] == ix[:, 1]) & (ix[:, 1] == ix[:, 2])
        bad = (ix >= m['vc']).any(axis=1)
        ixc = np.minimum(ix, max(m['vc'] - 1, 0))
        chunks.append(posb[ixc] if m['vc'] else np.zeros((c, 3, 3), np.uint32)); skips.append(native | bad)
    if chunks: bits = np.concatenate(chunks).astype(np.uint32); skip = np.concatenate(skips)
    else: bits = np.zeros((0, 3, 3), np.uint32); skip = np.zeros(0, bool)
    r['model'] = build_model(bits, skip)
    mo = r['model']
    r['sizes'] = sizes(mo['nv'], mo['raw'], mo['kept'], ns, mo['nf'])
    r['caps'] = dict(nv_over=mo['nv'] > SE_MAXV, ne_over=mo['raw'] > SE_MAXE)
    return r


# ---- scenario scripts: switch_bsp calls ---------------------------------------------------------------------------------------
def scripts(M):
    """-> dict(volumes, scripts [{name, type, calls: [(fn, arg)], vols: [...]}], switches [...]) or an error string."""
    T = M.tags[0]['data']
    def rf(off): return struct.unpack('<II', M.rd(T + off, 8))
    try:
        tv_n, tv_p = rf(0x360)
        vols = []
        for i in range(tv_n):
            b = M.rd(tv_p + 96 * i, 96)
            nm = b[4:36].split(b'\0')[0].decode('latin1')
            vols.append(nm)
        sn_size, = struct.unpack('<I', M.rd(T + 0x474, 4)); sn_p, = struct.unpack('<I', M.rd(T + 0x480, 4))
        st_size, = struct.unpack('<I', M.rd(T + 0x488, 4)); st_p, = struct.unpack('<I', M.rd(T + 0x494, 4))
        sc_n, sc_p = rf(0x49C)
        if sn_size < 56 or b'script node' not in M.rd(sn_p, 32): return 'syntax data header not recognised'
        nn = (sn_size - 56) // 20
        nodes = struct.unpack('<' + 'HHHHIII' * nn, M.rd(sn_p + 56, nn * 20))
        strs = M.rd(st_p, st_size)
    except Exception as ex:
        return 'script parse failed: %r' % (ex,)
    def S(o):
        if not 0 <= o < len(strs): return ''
        e = strs.find(b'\0', o)
        return strs[o:(e if e >= 0 else len(strs))].decode('latin1')
    def N(i): return nodes[i * 7:i * 7 + 7]                      # salt, idx, type, flags, next, stroff, data
    volset = set(v for v in vols if v)
    out = []
    for si in range(sc_n):
        b = M.rd(sc_p + 92 * si, 92)
        name = b[:32].split(b'\0')[0].decode('latin1')
        stype, rtype, root = struct.unpack_from('<HHI', b, 32)
        calls = []; vs = []; seen = set()
        def walk(did):
            stack = [did]
            while stack:
                d = stack.pop()
                if d in (0xFFFFFFFF, 0) or (d & 0xFFFF) >= nn: continue
                i = d & 0xFFFF
                while i != 0xFFFF and i < nn and i not in seen:
                    seen.add(i)
                    salt, idx, ty, fl, nxt, so, data = N(i)
                    if ty == 2:                                       # function_name: next node(s) = the arguments
                        fn = S(so); args = []; a = nxt
                        while a != 0xFFFFFFFF and (a & 0xFFFF) < nn:
                            ai = a & 0xFFFF; sa = N(ai)
                            if sa[3] & 1:
                                args.append(('v', sa[2], sa[6] & 0xFFFF, S(sa[5])))
                            else: args.append(('x', sa[2], 0, ''))
                            a = sa[4]
                        calls.append((fn, args))
                    if fl & 1:
                        t = S(so)
                        if t in volset: vs.append(t)
                    elif data != 0xFFFFFFFF: stack.append(data)
                    i = nxt & 0xFFFF if nxt != 0xFFFFFFFF else 0xFFFF
        walk(root)
        out.append(dict(name=name, stype=stype, calls=calls, vols=sorted(set(vs))))
    names = set(s['name'] for s in out)
    parents = {}                                                      # callee script -> scripts that call / wake it
    for s in out:
        for fn, args in s['calls']:
            if fn in names: parents.setdefault(fn, set()).add(s['name'])
            if fn == 'wake':
                for a in args:
                    if a[3] in names: parents.setdefault(a[3], set()).add(s['name'])
    byname = dict((s['name'], s) for s in out)
    sw = []
    for s in out:
        for fn, args in s['calls']:
            if fn != 'switch_bsp': continue
            anc = []; frontier = [s['name']]; seen_a = {s['name']}
            for _ in range(8):
                nf = []
                for n_ in frontier:
                    for p_ in sorted(parents.get(n_, ())):
                        if p_ not in seen_a: seen_a.add(p_); anc.append(p_); nf.append(p_)
                frontier = nf
            chain = [s['name']] + anc
            vs = sorted(set(v for n_ in chain for v in byname[n_]['vols']))
            sv = sorted(set(f for n_ in chain for f, _ in byname[n_]['calls'] if f.startswith('game_save')))
            sw.append(dict(script=s['name'], stype=s['stype'], arg=(args[0][2] if args and args[0][0] == 'v' else None), argtxt=(args[0][3] if args else ''),
                           own_vols=s['vols'], chain=chain[:10], vols=vs, saves=sv, own_saves=sorted(set(f for f, _ in s['calls'] if f.startswith('game_save')))))
    return dict(volumes=vols, scripts=out, switches=sw, nnodes=nn)


def triggers(M):
    """Scenario 'BSP switch trigger volumes' (8 B each at +0x39C: u16 trigger volume, u16 source BSP, u16 destination BSP, u16 pad):
    Halo switches BSP by itself when the player is in the volume and the current BSP is the source. Volumes are 96 B at +0x360
    (name at +4, position floats 21..23, extents 24..26 of the 96 B record)."""
    T = M.tags[0]['data']
    try:
        tn, tp = struct.unpack('<II', M.rd(T + 0x360, 8)); n, p = struct.unpack('<II', M.rd(T + 0x39C, 8))
        nb = struct.unpack('<I', M.rd(T + 0x5A4, 4))[0]
        out = []
        for i in range(n):
            tv, src, dst, _ = struct.unpack('<4H', M.rd(p + 8 * i, 8))
            if tv >= tn or src >= nb or dst >= nb: return 'implausible record %d: %s' % (i, (tv, src, dst, tn, nb))
            b = M.rd(tp + 96 * tv, 96)
            f = struct.unpack('<24f', b)
            out.append(dict(vol=b[4:36].split(b'\0')[0].decode('latin1'), src=src, dst=dst, pos=[round(x, 2) for x in f[18:21]], ext=[round(x, 2) for x in f[21:24]]))
        return out
    except Exception as ex:
        return 'trigger parse failed: %r' % (ex,)


def mapres(path, quiet=False):
    M = HaloMap(path)
    ents = bsp_entries(M)
    res = dict(map=os.path.basename(path), bsps=[count_bsp(M, e) for e in ents])
    tg = triggers(M)
    if isinstance(tg, str): res['triggers_err'] = tg
    else: res['triggers'] = tg
    sc = scripts(M)
    if isinstance(sc, str): res['scripts_err'] = sc
    else:
        res['switches'] = sc['switches']; res['nvolumes'] = len(sc['volumes']); res['nscripts'] = len(sc['scripts'])
        res['save_scripts'] = sorted(s['name'] for s in sc['scripts'] if any(f.startswith('game_save') for f, _ in s['calls']))[:40]
    return res


def fmt(res):
    out = ['%s: %d BSP(s)' % (res['map'], len(res['bsps']))]
    for b in res['bsps']:
        m = b['model']; z = b['sizes']
        out.append('  [%d] %-22s NS %6d kept %6d (mats %d/%d) vc %6d nv %6d raw %6d flat %6d kept_e %6d | brk %d part %s | res48 %.2f res32 %.2f MB peak %.2f file48 %.2f file32 %.2f%s' % (
            b['i'], b['tag'].split('\\')[-1], b['ns'], b['kept_tris'], b['kept_mats'], b['nmat'], b['vc_sum'], m['nv'], m['raw'], m['flat'], m['kept'],
            b['brk_tris'], 'OK' if b['part']['ok'] else 'BAD%s' % (b['part'],), z['res48'] / MB, z['res32'] / MB, z['peak'] / MB, z['file48'] / MB, z['file32'] / MB,
            ' CAP!' if (b['caps']['nv_over'] or b['caps']['ne_over']) else ''))
    for t in res.get('triggers', []): out.append('  trigger %-14s bsp %d -> %d  at %s ext %s' % (t['vol'], t['src'], t['dst'], t['pos'], t['ext']))
    if 'triggers_err' in res: out.append('  triggers: ' + res['triggers_err'])
    if 'scripts_err' in res: out.append('  scripts: ' + res['scripts_err'])
    else:
        out.append('  switch_bsp calls: %d (volumes %d, scripts %d)' % (len(res['switches']), res['nvolumes'], res['nscripts']))
        for s in res['switches']: out.append('    %s (type %d) -> bsp %s  via %s  vols %s  saves %s' % (s['script'], s['stype'], s['arg'], s['chain'][1:5], s['vols'][:8], s['saves']))
    return '\n'.join(out)


# ---- report: aggregates over the BSPs of a map ---------------------------------------------------------------------------------
HDD = {'low': 9.7, 'typ': 18.2}                # MB/s, xboxdevwiki.net "Xbox Hard Disk Technical Details": hdparm -t, WD 8 GB (mdma2) / Seagate 10 GB (udma2)
SEEK_MS = 15.0                                 # assumption: one seek + rotational latency per file
CLK = (1.4, 0.733)                             # GHz


def graph(res):
    """BSP adjacency from the scenario's BSP switch trigger table (src -> {dst})"""
    g = {}
    for t in res.get('triggers', []): g.setdefault(t['src'], set()).add(t['dst'])
    return g


def summarize(res):
    bs = res['bsps']
    for b in bs:                               # re-derive sizes (the model counts are the source of truth)
        m = b['model']; b['sizes'] = sizes(m['nv'], m['raw'], m['kept'], b['ns'], m['nf'])
    o = dict(map=res['map'], nb=len(bs), ns=sum(b['ns'] for b in bs), kept_tris=sum(b['kept_tris'] for b in bs), nv=sum(b['model']['nv'] for b in bs),
             raw=sum(b['model']['raw'] for b in bs), kept_e=sum(b['model']['kept'] for b in bs), flat=sum(b['model']['flat'] for b in bs))
    big = max(bs, key=lambda b: b['kept_tris'])
    o['big'] = (big['tag'].split('\\')[-1], big['kept_tris'])
    o['blob_mb_max'] = max(b['blob_mb'] for b in bs); o['blob_mb_sum'] = sum(b['blob_mb'] for b in bs)
    o['read_mb_sum'] = sum(b['read_bytes'] for b in bs) / MB
    for f in ('res48', 'res32', 'resM', 'resMM', 'file48', 'file32', 'fileM', 'fileMM'):
        v = [b['sizes'][f] for b in bs]
        o[f + '_sum'] = sum(v) / MB; o[f + '_max'] = max(v) / MB
        if f.startswith('res'):
            pk = [b['sizes']['peak'] for b in bs]
            o[f + '_build_all'] = max(sum(v[:j]) + pk[j] for j in range(len(bs))) / MB      # all BSPs built in order, previous ones resident
            g = graph(res); win_all = []; win_max = []
            for k in range(len(bs)):
                nb = [d for d in g.get(k, ()) if d < len(bs)]
                win_all.append(v[k] + sum(v[d] for d in nb)); win_max.append(v[k] + max([v[d] for d in nb] or [0]))
            o[f + '_win_all'] = max(win_all) / MB; o[f + '_win_max'] = max(win_max) / MB
    o['peak_max'] = max(b['sizes']['peak'] for b in bs) / MB
    kt = o['kept_tris']
    o['build_s'] = {('bulk', c): (kt * COST['bulk'][c][0] / 1e6, kt * COST['bulk'][c][1] / 1e6) for c in CLK}
    o['build_s'].update({('setri', c): (kt * COST['setri'][c][0] / 1e6, kt * COST['setri'][c][1] / 1e6) for c in CLK})
    bt = big['kept_tris']
    o['big_build_ms'] = {('bulk', c): (bt * COST['bulk'][c][0] / 1e3, bt * COST['bulk'][c][1] / 1e3) for c in CLK}
    o['big_build_ms'].update({('setri', c): (bt * COST['setri'][c][0] / 1e3, bt * COST['setri'][c][1] / 1e3) for c in CLK})
    bigs = max(bs, key=lambda b: b['sizes']['file32'])
    o['big_file32_mb'] = bigs['sizes']['file32'] / MB; o['big_fileMM_mb'] = max(b['sizes']['fileMM'] for b in bs) / MB
    o['big_blob_read_s'] = {k: o['blob_mb_max'] / v for k, v in HDD.items()}
    o['ntrig'] = len(res.get('triggers', [])); o['npairs'] = len(set((t['src'], t['dst']) for t in res.get('triggers', [])))
    o['fanout_max'] = max([len(v) for v in graph(res).values()] or [0])
    o['nscr_sw'] = len(res.get('switches', []))
    o['caps'] = [b['tag'] for b in bs if b['caps']['nv_over'] or b['caps']['ne_over']]
    o['part_bad'] = [b['tag'] for b in bs if not b['part']['ok']]
    return o


if __name__ == '__main__' and '--report' in sys.argv:
    import glob
    outs = []
    for p in sys.argv[sys.argv.index('--report') + 1:]:
        for f in sorted(glob.glob(p)): outs += json.load(open(f))
    for r in outs: print(json.dumps({k: (v if not isinstance(v, dict) else {str(a): b for a, b in v.items()}) for k, v in summarize(r).items()}))
    sys.exit(0)


if __name__ == '__main__':
    a = [x for x in sys.argv[1:] if not x.startswith('--')]
    jp = None
    if '--json' in sys.argv: jp = sys.argv[sys.argv.index('--json') + 1]; a.remove(jp)
    allr = []
    for p in a:
        r = mapres(p); allr.append(r); print(fmt(r)); sys.stdout.flush()
    if jp: json.dump(allr, open(jp, 'w'), indent=1, default=int)
