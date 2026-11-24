#!/usr/bin/env python3
"""Enumerate static cvar objects (vtable match) and the code sites that read them. Read-only.
Usage: python3 -I cvars.py [REGEX]"""
import re, sys, os, struct, bisect
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from xbe import Xbe
from strx import xrefs

CVAR_VT = 0x4bf38c   # vtable shared by all static cvars in this build (RE: object dump at 0x51bebc)

def func_starts(x):
    """Function starts = targets of E8 rel32 calls landing in .text (heuristic) - cached list."""
    t = x.sections[0]; seg = x.data[t["raw"]:t["raw"] + t["rsz"]]
    lo, hi = t["va"], t["va"] + t["rsz"]; out = set()
    for m in re.finditer(rb"\xE8", seg):
        i = m.start()
        if i + 5 > len(seg): break
        tgt = lo + i + 5 + struct.unpack_from("<i", seg, i + 1)[0]
        if lo <= tgt < hi: out.add(tgt)
    return sorted(out)

def func_of(starts, va):
    i = bisect.bisect_right(starts, va) - 1
    return starts[i] if i >= 0 else None

def cvars(x):
    d = x.sections[[s["name"] for s in x.sections].index(".data")]
    seg = x.data[d["raw"]:d["raw"] + d["rsz"]]
    pat = CVAR_VT.to_bytes(4, "little")
    i = seg.find(pat)
    while i >= 0:
        obj = d["va"] + i
        name = x.cstr(x.u32(obj + 4) or 0)
        if name and x.u32(obj + 0x2c) == obj:
            yield obj, name, x.cstr(x.u32(obj + 8)), x.cstr(x.u32(obj + 0xc)), x.u32(obj + 0x10)
        i = seg.find(pat, i + 4)

if __name__ == "__main__":
    x = Xbe(); st = func_starts(x)
    rx = re.compile(sys.argv[1] if len(sys.argv) > 1 else ".", re.I)
    for obj, name, val, desc, fl in cvars(x):
        if not rx.search(name): continue
        sites = []
        for off in (0, 0x24, 0x28, 0x2c):
            for a in xrefs(x, obj + off):
                sites.append(f"{a:#x}(+{off:x})@f{func_of(st, a):#x}")
        print(f"{obj:#x} {name} = {val!r} fl {fl:#x} :: {desc!r}\n     {' '.join(sites[:10])}")
