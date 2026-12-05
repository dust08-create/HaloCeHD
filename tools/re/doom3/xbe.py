#!/usr/bin/env python3
"""Minimal read-only XBE parser (task 162). Never executes anything: parses headers, maps VA<->file offset.
Usage: python3 -I xbe.py [path]   (default $H720_DOOM3_XBE, else ~/re_doom3/doom3.xbe)"""
import os, struct, sys

DEFAULT = os.environ.get("H720_DOOM3_XBE") or os.path.join(os.path.expanduser("~"), "re_doom3", "doom3.xbe")
XOR_ENTRY_RETAIL, XOR_ENTRY_DEBUG = 0xA8FC57AB, 0x94859D4B
XOR_THUNK_RETAIL, XOR_THUNK_DEBUG = 0x5B6D40B6, 0xEFB1F152

class Xbe:
    def __init__(self, path=DEFAULT):
        self.data = open(path, "rb").read()
        d = self.data
        assert d[:4] == b"XBEH", "not an XBE"
        self.base = struct.unpack_from("<I", d, 0x104)[0]
        nsec, sec_hdr = struct.unpack_from("<II", d, 0x11C)
        ep_enc = struct.unpack_from("<I", d, 0x128)[0]
        thunk_enc = struct.unpack_from("<I", d, 0x158)[0]
        self.lib_n, self.lib_va = struct.unpack_from("<II", d, 0x160)
        self.sections = []
        for i in range(nsec):
            o = sec_hdr - self.base + i * 56
            flags, va, vsz, raw, rsz, name_va = struct.unpack_from("<IIIIII", d, o)
            no = name_va - self.base
            name = d[no:d.index(b"\0", no)].decode("latin1")
            self.sections.append(dict(name=name, va=va, vsz=vsz, raw=raw, rsz=rsz, flags=flags))
        # retail vs debug key: pick the one whose entry lands in an executable section
        self.kind = None
        for kind, k, tk in (("retail", XOR_ENTRY_RETAIL, XOR_THUNK_RETAIL), ("debug", XOR_ENTRY_DEBUG, XOR_THUNK_DEBUG)):
            ep = ep_enc ^ k
            if self.sec_of(ep):
                self.kind, self.entry, self.thunk = kind, ep, thunk_enc ^ tk
                break

    def sec_of(self, va):
        for s in self.sections:
            if s["va"] <= va < s["va"] + s["vsz"]:
                return s
        return None

    def off(self, va):
        hsz = struct.unpack_from("<I", self.data, 0x108)[0]
        if self.base <= va < self.base + hsz:
            return va - self.base
        s = self.sec_of(va)
        if not s or va - s["va"] >= s["rsz"]:
            return None
        return s["raw"] + va - s["va"]

    def va(self, off):
        for s in self.sections:
            if s["raw"] <= off < s["raw"] + s["rsz"]:
                return s["va"] + off - s["raw"]
        return None

    def read(self, va, n):
        o = self.off(va)
        return None if o is None else self.data[o:o + n]

    def u32(self, va):
        b = self.read(va, 4)
        return None if b is None else struct.unpack("<I", b)[0]

    def cstr(self, va, maxn=512):
        o = self.off(va)
        if o is None:
            return None
        e = self.data.find(b"\0", o, o + maxn)
        return self.data[o:e].decode("latin1") if e >= 0 else None

    def libs(self):
        out = []
        for i in range(self.lib_n):
            b = self.read(self.lib_va + i * 16, 16)
            name = b[:8].rstrip(b"\0").decode("latin1")
            maj, mnr, bld, fl = struct.unpack_from("<HHHH", b, 8)
            out.append((name, maj, mnr, bld))
        return out

if __name__ == "__main__":
    x = Xbe(sys.argv[1] if len(sys.argv) > 1 else DEFAULT)
    print(f"base {x.base:#x} entry {x.entry:#x} ({x.kind}) kernel thunk {x.thunk:#x}")
    for s in x.sections:
        print(f"  {s['name']:<10} va {s['va']:#010x} vsz {s['vsz']:#9x} raw {s['raw']:#9x} rsz {s['rsz']:#9x} fl {s['flags']:#x}")
    for l in x.libs():
        print("  lib %-8s %d.%d.%d" % l)
