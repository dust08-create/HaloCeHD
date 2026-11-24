#!/usr/bin/env python3
"""String search + raw xrefs (imm32 occurrences of a VA in executable sections). Read-only.
Usage: python3 -I strx.py REGEX [REGEX...]   -> string VA, text, xref sites (VA)"""
import re, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from xbe import Xbe

def strings(x, minlen=4):
    for m in re.finditer(rb"[\x20-\x7e\t\n]{%d,}\x00" % minlen, x.data):
        va = x.va(m.start())
        if va is not None:
            yield va, m.group()[:-1].decode("latin1")

def xrefs(x, va, secs=(".text",)):
    pat = va.to_bytes(4, "little")
    out = []
    for s in x.sections:
        if s["name"] not in secs: continue
        seg = x.data[s["raw"]:s["raw"] + s["rsz"]]
        i = seg.find(pat)
        while i >= 0:
            out.append(s["va"] + i); i = seg.find(pat, i + 1)
    return out

def data_xrefs(x, va):
    return xrefs(x, va, (".rdata", ".data"))

if __name__ == "__main__":
    x = Xbe()
    pats = [re.compile(p, re.I) for p in sys.argv[1:]]
    for va, s in strings(x):
        if any(p.search(s) for p in pats):
            xs = xrefs(x, va); ds = data_xrefs(x, va)
            print(f"{va:#x} {s[:100]!r} code:{[hex(a) for a in xs[:8]]} data:{[hex(a) for a in ds[:4]]}")
