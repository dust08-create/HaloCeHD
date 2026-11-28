#!/usr/bin/env python3
"""dis.py ADDR [N] - capstone disassembly of the retail xbe (or cave of a build with --xbe)."""
import sys, struct, os, capstone
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # B4: libs (prof_run, ...) stay in tools/
from prof_attr import load_xbe, ROOT
args = [a for a in sys.argv[1:] if not a.startswith('--')]
xbe = next((a[6:] for a in sys.argv if a.startswith('--xbe=')), os.path.join(ROOT, 'base', 'defaultHaloCE.xbe'))
addr = int(args[0], 16); n = int(args[1]) if len(args) > 1 else 40
for nm, va, vs, dt in load_xbe(xbe):
    if va <= addr < va + len(dt):
        md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
        for k, i in enumerate(md.disasm(dt[addr - va:addr - va + n * 8], addr)):
            if k >= n: break
            print('%06x  %-20s %s %s' % (i.address, i.bytes.hex(), i.mnemonic, i.op_str))
        break
