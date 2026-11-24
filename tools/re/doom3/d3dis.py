#!/usr/bin/env python3
"""Annotated linear disassembly of one function (start .. next call-target start), capstone only. Read-only.
Usage: python3 -I d3dis.py VA [maxbytes]   (VA may be inside the function: start is the preceding call target)
       python3 -I d3dis.py --callers VA     (E8 call sites to VA)
       python3 -I d3dis.py --at VA [len]    (explicit start)"""
import sys, os, re, struct, bisect, pickle
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from xbe import Xbe
from cvars import func_starts, cvars
from capstone import Cs, CS_ARCH_X86, CS_MODE_32

CACHE = os.path.join(os.path.expanduser("~"), ".cache", "d3re_starts.pkl")

class Ctx:
    def __init__(self):
        self.x = Xbe()
        if os.path.exists(CACHE):
            self.st = pickle.load(open(CACHE, "rb"))
        else:
            self.st = func_starts(self.x); os.makedirs(os.path.dirname(CACHE), exist_ok=True)
            pickle.dump(self.st, open(CACHE, "wb"))
        self.cv = {}
        for obj, name, *_ in cvars(self.x):
            for off in (0, 0x24, 0x28, 0x2c): self.cv[obj + off] = f"{name}+{off:x}"
        self.md = Cs(CS_ARCH_X86, CS_MODE_32); self.md.detail = False

    def start_of(self, va):
        i = bisect.bisect_right(self.st, va) - 1; return self.st[i]

    def end_of(self, start):
        i = bisect.bisect_right(self.st, start); return self.st[i] if i < len(self.st) else start + 0x1000

    def note(self, v):
        if v in self.cv: return "cvar " + self.cv[v]
        s = self.x.sec_of(v)
        if s and s["name"] == ".rdata":
            c = self.x.cstr(v, 120)
            if c and len(c) >= 3 and all(32 <= ord(ch) < 127 or ch in "\n\t" for ch in c): return repr(c[:70])
            f = self.x.read(v, 4)
            if f: return "f%g" % struct.unpack("<f", f)[0]
        return None

    def dis(self, va, maxb=None, start=None):
        st = start if start is not None else self.start_of(va)
        end = self.end_of(st) if maxb is None else st + maxb
        code = self.x.read(st, end - st)
        out = []
        for ins in self.md.disasm(code, st):
            ann = []
            for h in re.findall(r"0x[0-9a-f]+", ins.op_str):
                n = self.note(int(h, 16))
                if n: ann.append(n)
            out.append(f"{ins.address:08x}  {ins.mnemonic:<7} {ins.op_str}" + (("   ; " + " | ".join(ann)) if ann else ""))
        return st, out

    def callers(self, tgt):
        t = self.x.sections[0]; seg = self.x.data[t["raw"]:t["raw"] + t["rsz"]]; res = []
        for m in re.finditer(rb"\xE8", seg):
            i = m.start()
            if i + 5 <= len(seg) and t["va"] + i + 5 + struct.unpack_from("<i", seg, i + 1)[0] == tgt:
                res.append(t["va"] + i)
        return res

if __name__ == "__main__":
    c = Ctx()
    if sys.argv[1] == "--at":   # explicit start (virtual / indirect-only functions), length hex (default 0x400)
        a = int(sys.argv[2], 16); n = int(sys.argv[3], 16) if len(sys.argv) > 3 else 0x400
        st, lines = c.dis(a, n, start=a); print(f"; at {st:#x}"); print("\n".join(lines)); sys.exit()
    if sys.argv[1] == "--callers":
        t = int(sys.argv[2], 16)
        for a in c.callers(t): print(f"{a:#x} in f{c.start_of(a):#x}")
    else:
        st, lines = c.dis(int(sys.argv[1], 16), int(sys.argv[2], 16) if len(sys.argv) > 2 else None)
        print(f"; function {st:#x}"); print("\n".join(lines))
