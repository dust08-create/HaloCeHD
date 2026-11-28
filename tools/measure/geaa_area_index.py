#!/usr/bin/env python3
"""114m2 S1 prototype: offline GEAA AREA INDEX per map (tools only, no product code, no console).

  python3 tools/measure/geaa_area_index.py MAPS_DIR [--census docs/design/geaa-load-build.json]
          [--json OUT.json] [--maps a30,c10] [--policy base|ai_area|veh_area]

For every structure BSP cluster of every map: which GEAA model parts can be drawn while the camera is in that
cluster, and their resident bytes (the 114m census accounting: table chunk + hybrid chunk + 112 B part record).

Reused stock data (the game precomputed all of it; nothing is approximated by us except the policy knobs):
  - scenario placements (scenery 0x48, bipeds / vehicles 0x78, equipment 0x28, weapons 0x5C, machines / controls 0x40,
    light fixtures 0x58; position at +8) and their palettes (0x30, dependency tag id at +0xC);
  - object tag -> model: the object header's model dependency (tag id at +0x34; seam_pf.c sem_pfmdl uses the same);
  - encounters (0xB0) -> squads (0x80, 0xE8 each; actor palette index +0x20; starting locations +0xD0, 0x1C each) and
    firing positions (+0x98, 0x18 each; Halo's precomputed cluster index at +0xE): an encounter's AI only moves between
    its own firing positions, so its units' models are bound to those clusters;
  - actor variants (actv) -> unit / weapon / major variant dependencies (found as typed dependencies in the tag);
  - structure BSP (header ptr at the BSP's file offset): clusters +0x134 (0x68 each: portals +0x5C as s16),
    cluster data +0x140 (Halo's PVS bit matrix: one row of ceil(n/32) words per cluster), cluster portals +0x154
    (0x40 each: front / back cluster s16), collision BSP +0xB0 (bsp3d nodes 12 B, planes 16 B), render leaves +0xE0
    (0x10 each, cluster s16 at +8; same count as the collision leaves).
Point location: collision bsp3d descent (plane test >= 0 -> front child), leaf -> render leaf cluster. Validated against
Halo's own precomputed firing-position clusters (reported as 'fp_cluster_agree').

Sets per camera cluster c (one BSP):
  G         = global: everything not attributable to a place (FP, weapons, sky, equipment, effects / debris models,
              unattributed census models, and per policy the player-team AI and vehicles);
  A(k)      = models placed / spawned in cluster k (placements; encounter units over their firing positions' clusters);
  need(c)   = G + U A(k), k in PVS(c)        (drawable from c);
  res(c)    = need(c) U need(n), n portal-adjacent to c   (what stays resident: one portal of look-ahead);
  delta     = bytes in res(n) not in res(c) for adjacent c -> n (the streaming burst of one cluster crossing).
"""
import argparse
import collections
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
from halomap import HaloMap

CAMPAIGN = 'a10 a30 a50 b30 b40 c10 c20 c40 d20 d40'.split()
PLACE = (  # (scenario offset of the instances, palette offset, instance size, kind)
    (0x210, 0x21C, 0x48, 'scen'), (0x228, 0x234, 0x78, 'bipd'), (0x240, 0x24C, 0x78, 'vehi'),
    (0x258, 0x264, 0x28, 'eqip'), (0x270, 0x27C, 0x5C, 'weap'), (0x294, 0x2A0, 0x40, 'mach'),
    (0x2AC, 0x2B8, 0x40, 'ctrl'), (0x2C4, 0x2D0, 0x58, 'lifi'))
PART_REC = 112


class Bsp:
    def __init__(s, M, entry):
        s.M = M
        s.fo, s.size, s.addr = struct.unpack('<3I', M.rd(entry, 12))
        s.name = M.byid[M.u32(entry + 0x1C)]['name']
        s.sb = s.u32(s.addr)                                    # header +0: the sbsp tag data
        nc, cp = s.refl(0x134)
        s.nc = nc
        s.portals = []
        for i in range(nc):
            n, p = s.refl_at(cp + 0x68 * i + 0x5C)
            s.portals.append([s.s16(p + 2 * k) for k in range(n)])
        npo, pp = s.refl(0x154)
        s.pfb = [(s.s16(pp + 0x40 * i), s.s16(pp + 0x40 * i + 2)) for i in range(npo)]
        s.adj = [set() for _ in range(nc)]
        for a, b in s.pfb:
            if 0 <= a < nc and 0 <= b < nc and a != b:
                s.adj[a].add(b); s.adj[b].add(a)
        dsz, dptr = s.u32(s.sb + 0x140), s.u32(s.sb + 0x14C)
        w = (nc + 31) // 32
        s.pvs_ok = dsz == 4 * w * nc
        s.pvs = []
        for i in range(nc):
            if s.pvs_ok:
                row = struct.unpack_from('<%dI' % w, s.M.d, s.off(dptr + 4 * w * i))
                s.pvs.append({j for j in range(nc) if row[j >> 5] >> (j & 31) & 1} | {i})
            else:
                s.pvs.append(set(range(nc)))                    # (no PVS: everything; reported)
        _, cb = s.refl(0x134 - 0x84)                            # collision bsp reflexive at +0xB0
        s.nodes = s.refl_at(cb + 0x0); s.planes = s.refl_at(cb + 0xC)
        nl, lp = s.refl(0xE0)
        s.leafc = [s.s16(lp + 0x10 * i + 8) for i in range(nl)]

    def off(s, va): return s.fo + va - s.addr
    def u32(s, va): return struct.unpack_from('<I', s.M.d, s.off(va))[0]
    def s16(s, va): return struct.unpack_from('<h', s.M.d, s.off(va))[0]
    def refl_at(s, va): return struct.unpack_from('<2I', s.M.d, s.off(va))
    def refl(s, o): return s.refl_at(s.sb + o)

    def locate(s, p):
        """cluster of point p, or -1 (outside / solid)."""
        n, base = s.nodes; pn, pb = s.planes; d = s.M.d
        node, guard = 0, 0
        while node >= 0 and guard < 4096:
            pl, back, front = struct.unpack_from('<iii', d, s.off(base + 12 * node))
            i, j, k, dd = struct.unpack_from('<4f', d, s.off(pb + 16 * (pl & 0x7FFFFFFF)))
            t = i * p[0] + j * p[1] + k * p[2] - dd
            if pl < 0: t = -t
            node = front if t >= 0 else back
            guard += 1
            if node < 0:
                if node == -1: return -1
                leaf = node & 0x7FFFFFFF
                return s.leafc[leaf] if leaf < len(s.leafc) else -1
        return -1

    def locate_obj(s, p):
        """an object's origin is often on / just inside a surface: try a few lifted probes."""
        for dz in (0.05, 0.25, 0.6, 0.0, 1.2):
            c = s.locate((p[0], p[1], p[2] + dz))
            if c >= 0: return c
        return -1


def deps(M, data, size, classes):
    """typed tag dependencies inside [data, data + size): (class, tag) for tags of the given classes."""
    out = []
    for o in range(0, size - 16, 4):
        try:
            k = M.rd(data + o, 4)[::-1].decode('latin1')
            tid = M.u32(data + o + 12)
        except (UnicodeDecodeError, struct.error, IndexError):
            continue
        t = M.byid.get(tid)
        if t and t['cls'] in classes and (k == t['cls'] or k in ('unit', 'obje', 'item')):
            out.append(t)
    return out


def model_of(M, tag):
    t = M.byid.get(M.u32(tag['data'] + 0x34)) if tag else None
    return t['name'] if t and t['cls'] in ('mod2', 'mode') else None


def analyse(path, census, policy):
    M = HaloMap(path)
    S = M.byid[M.scenario]['data']
    name = Path(path).stem
    rows = census['maps_by_name'][name]
    mbytes = collections.Counter(); mtab = collections.Counter(); mvb = collections.Counter(); mvbhi = collections.Counter()
    for p in rows['part_results']:
        t = p.get('table_chunk_bytes', 0) + PART_REC; v = p.get('hybrid_chunk_bytes', 0)
        mbytes[p['model']] += t + v; mtab[p['model']] += t; mvb[p['model']] += v
        if p['uses'] and min(u[2] for u in p['uses']) == 4: mvbhi[p['model']] += v     # VB of a part drawn only at the nearest LOD
    total = sum(mbytes.values())
    nb, bp = struct.unpack('<2I', M.rd(S + 0x5A4, 8))
    bsps = [Bsp(M, bp + 0x20 * i) for i in range(nb)]

    def refl(o): return struct.unpack('<2I', M.rd(S + o, 8))
    place = collections.defaultdict(lambda: collections.defaultdict(set))   # bsp -> cluster -> models
    kinds = {}; unplaced = collections.Counter(); placed_n = collections.Counter()
    for io, po, sz, kind in PLACE:
        n, p = refl(io); pn, pp = refl(po)
        pal = [M.byid.get(M.u32(pp + 0x30 * i + 12)) for i in range(pn)]
        for i in range(n):
            e = p + sz * i
            ty = struct.unpack('<h', M.rd(e, 2))[0]
            if not 0 <= ty < pn: continue
            mdl = model_of(M, pal[ty])
            if not mdl: continue
            kinds.setdefault(mdl, kind)
            pos = struct.unpack('<3f', M.rd(e + 8, 12))
            hit = 0
            for b, B in enumerate(bsps):
                c = B.locate_obj(pos)
                if c >= 0: place[b][c].add(mdl); hit = 1
            placed_n[kind] += 1
            if not hit: unplaced[kind] += 1
    # encounters: units by the clusters of their firing positions + squad starting locations
    an, ap = refl(0x420)
    actv = [M.byid.get(M.u32(ap + 0x10 * i + 12)) for i in range(an)]
    def actv_models(t, seen=None):
        seen = seen or set(); out = set()
        if not t or t['i'] in seen: return out
        seen.add(t['i'])
        for d in deps(M, t['data'], 0x400, ('bipd', 'vehi', 'weap', 'actv')):
            if d['cls'] == 'actv': out |= actv_models(d, seen)
            else:
                m = model_of(M, d)
                if m: out.add(m); kinds.setdefault(m, d['cls'])
        return out
    en, ep = refl(0x42C)
    fp_agree = [0, 0]; enc_team = {}
    for i in range(en):
        e = ep + 0xB0 * i
        team = M.u16(e + 0x24)
        sqn, sqp = struct.unpack('<2I', M.rd(e + 0x80, 8))
        fn, fpp = struct.unpack('<2I', M.rd(e + 0x98, 8))
        models = set()
        for q in range(sqn):
            s = sqp + 0xE8 * q
            at = struct.unpack('<h', M.rd(s + 0x20, 2))[0]
            if 0 <= at < an: models |= actv_models(actv[at])
        pts = [(struct.unpack('<3f', M.rd(fpp + 0x18 * k, 12)), struct.unpack('<h', M.rd(fpp + 0x18 * k + 0xE, 2))[0]) for k in range(fn)]
        for q in range(sqn):
            s = sqp + 0xE8 * q
            ln, lp = struct.unpack('<2I', M.rd(s + 0xD0, 8))
            pts += [(struct.unpack('<3f', M.rd(lp + 0x1C * k, 12)), None) for k in range(ln)]
        for m in models: enc_team.setdefault(m, set()).add(team)
        for pos, hc in pts:
            got = []
            for b, B in enumerate(bsps):
                c = B.locate_obj(pos)
                if c >= 0:
                    got.append(c)
                    for m in models: place[b][c].add(m)
            if hc is not None and got:                          # (Halo's index is in the encounter's own BSP: one of these)
                fp_agree[1] += 1; fp_agree[0] += hc in got
    # policy: what is global
    def is_global(m):
        k = kinds.get(m)
        if m not in kinds: return True                          # unattributed: FP, effects, debris, cinematic-only, sky
        if k in ('weap', 'eqip'): return True                   # dropped / carried anywhere
        if k == 'vehi' and policy != 'veh_area': return True    # driven / flown anywhere
        if k == 'bipd':
            if 'cyborg' in m: return True                       # the player
            if policy == 'base': return True                    # AI may migrate / follow: everything global
            if any(t in (1, 2) for t in enc_team.get(m, ())) or 'marine' in m: return True   # player-team allies follow
        return False
    G = {m for m in mbytes if is_global(m)}
    gb = sum(mbytes[m] for m in G)
    W = dict(all=mbytes, tab=mtab, vb=mvb, vb_nohi={m: mvb[m] - mvbhi[m] for m in mvb})
    out = dict(map=name, total=total, global_bytes=gb, tab_total=sum(mtab.values()), vb_total=sum(mvb.values()),
               vb_hi_total=sum(mvbhi.values()), vb_global=sum(mvb[m] for m in G), n_models=len(mbytes), bsps=[],
               fp_cluster_agree=fp_agree, unplaced=dict(unplaced), placed=dict(placed_n))
    for b, B in enumerate(bsps):
        A = [ {m for m in place[b][k] if m in mbytes and m not in G} for k in range(B.nc)]
        need = [set().union(*(A[k] for k in B.pvs[c])) for c in range(B.nc)]
        res = [set(need[c]).union(*(need[n] for n in B.adj[c])) for c in range(B.nc)]
        nb_ = [sum(mbytes[m] for m in x) for x in need]
        rb = [sum(mbytes[m] for m in x) for x in res]
        deltas = [sum(mbytes[m] for m in res[n] - res[c]) for c in range(B.nc) for n in B.adj[c]]
        local = set().union(*A) if A else set()
        def wmax(w, sets): return max([sum(W[w][m] for m in x | G) for x in sets] or [sum(W[w][m] for m in G)])
        def dmax(w): return max([sum(W[w][m] for m in res[n] - res[c]) for c in range(B.nc) for n in B.adj[c]] or [0])
        split = {w: dict(need=wmax(w, need), res=wmax(w, res), delta_max=dmax(w)) for w in W}
        cmax = max(range(B.nc), key=lambda c: rb[c]) if B.nc else 0
        out['bsps'].append(dict(split=split, bsp=B.name, clusters=B.nc, portals=len(B.pfb), pvs=B.pvs_ok,
                                pvs_mean=sum(map(len, B.pvs)) / max(1, B.nc),
                                local_bytes=sum(mbytes[m] for m in local),
                                need_max=gb + max(nb_ or [0]), res_max=gb + max(rb or [0]),
                                res_mean=gb + (sum(rb) / len(rb) if rb else 0),
                                delta_max=max(deltas or [0]), delta_mean=(sum(deltas) / len(deltas)) if deltas else 0,
                                worst_cluster=cmax,
                                worst_models=sorted(((mbytes[m], m) for m in res[cmax]), reverse=True)[:8] if B.nc else []))
    out['res_max'] = max([x['res_max'] for x in out['bsps']] or [gb])
    out['top_global'] = sorted(((mbytes[m], m) for m in G), reverse=True)[:10]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('maps')
    ap.add_argument('--census', default=str(ROOT / 'docs/design/geaa-load-build.json'))
    ap.add_argument('--json')
    ap.add_argument('--maps', dest='only')
    ap.add_argument('--policy', default='ai_area', choices=('base', 'ai_area', 'veh_area'))
    a = ap.parse_args()
    census = json.load(open(a.census))
    census['maps_by_name'] = {m['map']: m for m in census['maps']}
    names = a.only.split(',') if a.only else [m for m in census['maps_by_name'] if m != 'ui']
    res = []
    MiB = 2.0 ** 20
    print('%-14s %7s %7s %7s %8s %8s %7s %6s %s' % ('map', 'all', 'global', 'local', 'need max', 'res max', 'dmax', 'fp ok', 'bsps(clusters)'))
    for n in names:
        r = analyse(str(Path(a.maps) / (n + '.map')), census, a.policy)
        res.append(r)
        loc = max([x['local_bytes'] for x in r['bsps']] or [0])
        print('%-14s %7.2f %7.2f %7.2f %8.2f %8.2f %7.2f %6s %s' % (
            n, r['total'] / MiB, r['global_bytes'] / MiB, loc / MiB,
            max([x['need_max'] for x in r['bsps']] or [0]) / MiB, r['res_max'] / MiB,
            max([x['delta_max'] for x in r['bsps']] or [0]) / MiB,
            '%d/%d' % tuple(r['fp_cluster_agree']), ' '.join(str(x['clusters']) for x in r['bsps'])))
    if a.json:
        Path(a.json).write_text(json.dumps(dict(policy=a.policy, maps=res), indent=1))


if __name__ == '__main__':
    main()
