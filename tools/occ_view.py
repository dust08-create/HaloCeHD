#!/usr/bin/env python3
"""occ_view.py - render a v2.11-perf59+ occlusion debug dump (screenshots/occNNNN.bin).

  python3 tools/occ_view.py occ0012.bin [out.png]

Writes a 4x image of the CPU occlusion buffer (brighter = nearer occluder, black = nothing
written) with every box test of the window drawn on top:
  green  = hidden (culled)      red = visible (drawn)
  thin   = level triangle       thick = object / part / light / shadow
and prints counts per test type plus how many 'visible' level triangles had an occluder in
front over most of their box (near misses = the margin or a gap in the buffer).
"""
import struct, sys
from PIL import Image, ImageDraw

TYPES = {1: 'level tri', 2: 'object', 3: 'light', 4: 'shadow', 5: 'model part', 6: 'fx point', 7: 'fx part', 8: 'particle'}   # 8: pad = CALL site, res 2 near plane, 3 behind

def load(path):
    d = open(path, 'rb').read()
    magic, ow, oh, nrec, frame, front = struct.unpack_from('<6I', d, 0)
    tx0, ty1, sxk, syk = struct.unpack_from('<4f', d, 24)
    if magic != 0x44434F4F: raise SystemExit('not an occ dump')
    zb = struct.unpack_from('<%dH' % (ow * oh), d, 200)
    off = 200 + ow * oh * 2
    recs = []
    for i in range(nrec):
        if off + 24 > len(d): break
        t, r, pad, x0, y0, x1, y1, q = struct.unpack_from('<BBH5f', d, off); off += 24
        recs.append((t, r, x0, y0, x1, y1, q, pad))
    return ow, oh, zb, recs, dict(frame=frame, front=front)

def main():
    ow, oh, zb, recs, info = load(sys.argv[1])
    out = sys.argv[2] if len(sys.argv) > 2 else sys.argv[1].rsplit('.', 1)[0] + '_view.png'
    S = 4
    mx = max(zb) or 1
    im = Image.new('RGB', (ow, oh))
    im.putdata([(min(255, int(40 + 215 * z / mx)) if z else 0,) * 3 for z in zb])
    im = im.resize((ow * S, oh * S), Image.NEAREST)
    dr = ImageDraw.Draw(im, 'RGBA')
    cnt = {}
    near_miss = 0
    for t, r, x0, y0, x1, y1, q, pad in recs:
        if t == 8 and r >= 2: cnt.setdefault((8, 'near' if r == 2 else 'behind', pad), 0); cnt[(8, 'near' if r == 2 else 'behind', pad)] += 1; continue
        if t == 8: cnt.setdefault((8, r, pad), 0); cnt[(8, r, pad)] += 1
        cnt.setdefault((t, r), 0); cnt[(t, r)] += 1
        col = (0, 255, 0, 110) if r else (255, 40, 40, 150)
        w = 1 if t == 1 else 3
        bx = [max(-4, min(ow + 4, v)) * S for v in (x0, y0, x1, y1)]
        dr.rectangle([bx[0], bx[1], bx[2], bx[3]], outline=col, width=w)
        if t == 1 and not r:                     # visible level triangle: how much of its box is covered?
            need = q * 1.02 + 2
            xa, xb = max(0, int(x0)), min(ow - 1, int(x1)); ya, yb = max(0, int(y0)), min(oh - 1, int(y1))
            tot = cov = 0
            for y in range(ya, yb + 1):
                for x in range(xa, xb + 1):
                    tot += 1; cov += zb[y * ow + x] > need
            if tot and cov >= 0.9 * tot: near_miss += 1
    im.save(out)
    print('frame', info['frame'], 'front', '+' if info['front'] == 1 else '-', 'records', len(recs), '->', out)
    sites = sorted(set(k[2] for k in cnt if k[0] == 8 and len(k) > 2))
    for st in sites:
        print('  particle site %d: hidden %d visible %d near %d behind %d' % (st, cnt.get((8, 1, st), 0), cnt.get((8, 0, st), 0), cnt.get((8, 'near', st), 0), cnt.get((8, 'behind', st), 0)))
    for t in sorted(set(k[0] for k in cnt if k[0] != 8 and len(k) == 2)):
        h, v = cnt.get((t, 1), 0), cnt.get((t, 0), 0)
        print('  %-11s hidden %5d  visible %5d' % (TYPES.get(t, t), h, v))
    print('  visible level tris with >= 90%% of their box behind occluders: %d' % near_miss)
    written = sum(1 for z in zb if z)
    print('  buffer texels written: %d of %d (%.0f%%)' % (written, ow * oh, 100.0 * written / (ow * oh)))

if __name__ == '__main__':
    main()
