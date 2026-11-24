#!/usr/bin/env python3
"""halomap.py - read Halo CE Xbox .map (decompressed) tags. API: M=HaloMap(path); M.tags list;
M.tag(name_substr, cls); M.rd(ptr, n); M.u32(ptr) etc. Pointers are runtime VAs (tag base 0x803A6000)."""
import struct, zlib, sys
class HaloMap:
    def __init__(s, path):
        d = open(path, 'rb').read()
        if d[0x800:0x802] == b'\x78\xda' or d[0x800] == 0x78:
            d = d[:0x800] + zlib.decompress(d[0x800:])
        s.d = d
        s.idx_off = struct.unpack_from('<I', d, 0x10)[0]
        s.base = struct.unpack_from('<I', d, s.idx_off)[0]   # VA of tag array
        # index header VA == 0x803A6000 (Xbox) -> va2off
        s.hdr_va = 0x803A6000
        s.delta = s.idx_off - s.hdr_va
        tag_arr, scen, mapid, cnt = struct.unpack_from('<4I', d, s.idx_off)
        s.scenario = scen; s.tags = []
        for i in range(cnt):
            o = s.off(tag_arr) + i * 0x20
            c1, c2, c3, tid, nptr, dptr, u1, u2 = struct.unpack_from('<4s4s4sIIIII', d, o)
            name = s.cstr(nptr)
            s.tags.append(dict(i=i, cls=c1[::-1].decode('latin1'), id=tid, name=name, data=dptr, ext=u1))
        s.byid = {t['id']: t for t in s.tags}
    def off(s, va): return va + s.delta
    def rd(s, va, n): return s.d[s.off(va):s.off(va) + n]
    def u32(s, va): return struct.unpack_from('<I', s.d, s.off(va))[0]
    def u16(s, va): return struct.unpack_from('<H', s.d, s.off(va))[0]
    def cstr(s, va):
        o = s.off(va); return s.d[o:s.d.index(b'\0', o)].decode('latin1')
    def find(s, sub, cls=None):
        return [t for t in s.tags if sub in t['name'] and (cls is None or t['cls'] == cls)]
if __name__ == '__main__':
    M = HaloMap(sys.argv[1])
    print('tags', len(M.tags))
    for t in M.tags:
        if len(sys.argv) < 3 or sys.argv[2] in t['name'] or sys.argv[2] == t['cls']:
            print('%08x %-4s %08x %s' % (t['id'], t['cls'], t['data'], t['name']))
