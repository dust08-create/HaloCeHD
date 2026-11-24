#!/usr/bin/env python3
"""Validate and summarize an extracted MDVVersion 1 mesh without executing it.
Reports layout offsets, influence counts and topology aggregates; never exports vertices.
The 24-byte disk influence record is converted by the game to a 10-byte runtime record.
Usage: python3 -I mdv_scan.py FILE.mdvmesh
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import struct


class Reader:
    def __init__(self, data): self.data, self.pos = data, 0

    def take(self, n):
        if n < 0 or n > len(self.data) - self.pos: raise ValueError('truncated mesh')
        out = self.data[self.pos:self.pos+n]; self.pos += n
        return out

    def unpack(self, fmt): return struct.unpack('<' + fmt, self.take(struct.calcsize('<' + fmt)))

    def count(self, stride):
        n, = self.unpack('i')
        if n < 0 or n > (len(self.data) - self.pos) // stride: raise ValueError('invalid count')
        return n

    def string(self): return self.take(self.count(1)).decode('latin1')


def topology(indexes):
    edges = Counter(tuple(sorted((tri[k], tri[(k+1) % 3])))
                    for tri in zip(*[iter(indexes)]*3) for k in range(3))
    return dict(edges=len(edges), open=sum(n == 1 for n in edges.values()),
                paired=sum(n == 2 for n in edges.values()), nonmanifold=sum(n > 2 for n in edges.values()))


def scan(data):
    r = Reader(data)
    if r.take(10) != b'MDVVersion' or r.unpack('i') != (1,): raise ValueError('unsupported MDV version')
    nj, nm = r.unpack('2i')
    if not (0 <= nj <= len(data)//32 and 0 <= nm <= len(data)//12): raise ValueError('bad model counts')
    for j in range(nj):
        r.string(); parent, *values = r.unpack('i6f')
        if not (-1 <= parent < j) or not all(math.isfinite(v) for v in values): raise ValueError('bad joint')
    joint_end = r.pos
    meshes = []
    for _ in range(nm):
        start = r.pos; material = r.string(); nv = r.count(44); vert_start = r.pos
        verts = [r.unpack('5f') for _ in range(nv)]
        if not all(math.isfinite(v) for row in verts for v in row): raise ValueError('nonfinite vertex')
        skin_start = r.pos; influence_hist = Counter(); zero_ids = Counter(); used_joints = set(); sums = []
        for _ in range(nv):
            ids = r.unpack('3i'); weights = r.unpack('3f')
            if not all(math.isfinite(w) and 0 <= w <= 1 for w in weights): raise ValueError('bad weights')
            sums.append(sum(weights)); influence_hist[sum(w > 0 for w in weights)] += 1
            for idx, w in zip(ids, weights):
                if w == 0: zero_ids[idx] += 1; continue
                if (idx+96) % 3 or not 0 <= (idx+96)//3 < nj: raise ValueError('invalid active palette row')
                used_joints.add((idx+96)//3)
        tri_count_offset = r.pos; nt = r.count(12); index_start = r.pos
        indexes = [v for _ in range(nt) for v in r.unpack('3i')]
        if any(v < 0 or v >= nv for v in indexes): raise ValueError('invalid mesh index')
        positions = {}; remap = []
        for vert in verts: remap.append(positions.setdefault(vert[:3], len(positions)))
        meshes.append(dict(material=material, start=start, verts=nv, vertex_offset=vert_start,
                           disk_vertex_bytes=20*nv, skin_offset=skin_start, disk_skin_bytes=24*nv,
                           runtime_skin_bytes=10*nv, triangle_count_offset=tri_count_offset,
                           triangles=nt, index_offset=index_start, disk_index_bytes=12*nt, end=r.pos,
                           influence_histogram=dict(sorted(influence_hist.items())),
                           zero_weight_ids=dict(sorted(zero_ids.items())), used_joints=len(used_joints),
                           weight_sum_min=min(sums) if sums else None, weight_sum_max=max(sums) if sums else None,
                           distinct_positions=len(positions), topology=topology(indexes),
                           position_welded_topology=topology([remap[i] for i in indexes])))
    if r.pos != len(data): raise ValueError(f'unaccounted trailing bytes at {r.pos:#x}')
    return dict(version=1, joints=nj, mesh_count=nm, joint_end=joint_end, file_bytes=len(data),
                meshes=meshes, trailing_bytes=0)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument('file', type=Path)
    print(json.dumps(scan(ap.parse_args().file.read_bytes()), indent=2))
