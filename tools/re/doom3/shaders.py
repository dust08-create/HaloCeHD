#!/usr/bin/env python3
"""List the renderer's vertex/pixel program table (load calls in the init routine) and decode the D3D8/Xbox
vertex declarations passed with each .xvu. Read-only, capstone.
Usage: python3 -I shaders.py [start_va end_va]   (default 0x22200..0x22520, the table found via 'shaders\\*.xvu')"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from d3dis import Ctx
from capstone import Cs, CS_ARCH_X86, CS_MODE_32
from capstone.x86 import X86_OP_IMM, X86_OP_REG

LOAD_VS, LOAD_PS = 0x205a0, 0x204f0      # RE: callees taking the pushed path (VS gets edi=id, ebx=decl)
VSDT = {0x12: "FLOAT1", 0x22: "FLOAT2", 0x32: "FLOAT3", 0x42: "FLOAT4", 0x40: "D3DCOLOR", 0x25: "SHORT2", 0x45: "SHORT4",
        0x11: "NORMSHORT1", 0x21: "NORMSHORT2", 0x31: "NORMSHORT3", 0x41: "NORMSHORT4", 0x16: "NORMPACKED3",
        0x15: "SHORT1", 0x35: "SHORT3", 0x14: "PBYTE1", 0x24: "PBYTE2", 0x34: "PBYTE3", 0x44: "PBYTE4", 0x72: "FLOAT2H", 0x02: "NONE"}
SIZE = {"FLOAT1": 4, "FLOAT2": 8, "FLOAT3": 12, "FLOAT4": 16, "D3DCOLOR": 4, "SHORT2": 4, "SHORT4": 8, "NORMSHORT1": 2,
        "NORMSHORT2": 4, "NORMSHORT3": 6, "NORMSHORT4": 8, "NORMPACKED3": 4, "SHORT1": 2, "SHORT3": 6, "PBYTE1": 1,
        "PBYTE2": 2, "PBYTE3": 3, "PBYTE4": 4, "FLOAT2H": 12, "NONE": 0}

def decode_decl(x, va, maxw=40):
    out, stream, stride = [], None, {}
    for i in range(maxw):
        t = x.u32(va + 4 * i)
        if t is None: break
        if t == 0xFFFFFFFF: out.append("END"); break
        kind = t >> 29
        if kind == 1: stream = t & 0xF; out.append(f"STREAM{stream}"); stride.setdefault(stream, 0)
        elif kind == 2:
            if t & (1 << 28):
                n = (t >> 16) & 0xF; out.append(f"SKIP{n}dw"); stride[stream] = stride.get(stream, 0) + 4 * n
            else:
                ty = VSDT.get((t >> 16) & 0xFF, hex((t >> 16) & 0xFF)); reg = t & 0x1F
                out.append(f"v{reg}:{ty}"); stride[stream] = stride.get(stream, 0) + SIZE.get(ty, 0)
        elif kind == 4: out.append(f"CONST({t:#x})")
        else: out.append(f"?{t:#x}")
    return " ".join(out), stride

def table(c, lo, hi):
    md = Cs(CS_ARCH_X86, CS_MODE_32); md.detail = True
    regs, last_push, rows = {}, None, []
    for ins in md.disasm(c.x.read(lo, hi - lo), lo):
        if ins.mnemonic == "mov" and ins.operands[0].type == X86_OP_REG and ins.operands[1].type == X86_OP_IMM:
            regs[ins.reg_name(ins.operands[0].reg)] = ins.operands[1].imm
        elif ins.mnemonic == "mov" and ins.operands[0].type == X86_OP_REG and ins.operands[1].type == X86_OP_REG:
            regs[ins.reg_name(ins.operands[0].reg)] = regs.get(ins.reg_name(ins.operands[1].reg))
        elif ins.mnemonic == "push" and ins.operands[0].type == X86_OP_IMM:
            last_push = ins.operands[0].imm
        elif ins.mnemonic == "call" and ins.operands[0].type == X86_OP_IMM:
            tgt = ins.operands[0].imm
            if tgt in (LOAD_VS, LOAD_PS):
                rows.append((ins.address, "VS" if tgt == LOAD_VS else "PS", c.x.cstr(last_push), regs.get("edi"),
                             regs.get("ebx") if tgt == LOAD_VS else None))
    return rows

if __name__ == "__main__":
    c = Ctx()
    lo, hi = (int(sys.argv[1], 16), int(sys.argv[2], 16)) if len(sys.argv) > 2 else (0x22200, 0x22520)
    decls = {}
    for a, k, name, idx, decl in table(c, lo, hi):
        print(f"{a:#x} {k} id={idx} {name}" + (f" decl={decl:#x}" if decl else ""))
        if decl: decls[decl] = 1
    print()
    for d in decls:
        s, st = decode_decl(c.x, d); print(f"decl {d:#x}: {s}   strides {st}")
