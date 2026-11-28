#!/usr/bin/env python3
"""test_uc_cache64.py - task 048a: the C cache model (uc_cache64.Handle) against the original Python model (uc_cache64.PyModel)
on the same short x86 program: nested sections (call / ret), prefetcht0 with base+index*scale+disp, loads and stores over more
data than L1 holds, a seam_post reset in the middle, two L2 sizes. Every counter of every section and of the frame must match;
the program must also make every counter nonzero (so the comparison is not vacuous)."""
import os, struct, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import unicorn
from unicorn import UC_HOOK_MEM_WRITE
from unicorn import Uc, UC_ARCH_X86, UC_MODE_32
from unicorn.x86_const import UC_X86_REG_ESP
import uc_cache64

BASE, DATA, STK = 0x10000, 0x100000, 0x300000


def program():
    c = bytearray(); lab = {}
    def emit(*b): c.extend(b)
    def i32(v): return struct.pack('<i', v)
    fix = []
    def call(name): emit(0xE8); fix.append((len(c), name, 4)); c.extend(b'\0\0\0\0')
    def jcc(op, name): emit(0x0F, op); fix.append((len(c), name, 4)); c.extend(b'\0\0\0\0')
    def label(n): lab[n] = len(c)
    emit(0xBC); c.extend(struct.pack('<I', STK + 0x1000))                      # mov esp, STK+0x1000
    emit(0xBB); c.extend(struct.pack('<I', DATA))                              # mov ebx, DATA
    emit(0x31, 0xC9); call('secB')                                              # xor ecx,ecx ; call secB   (before seam_post: not counted)
    call('seam_post')
    emit(0xBF); c.extend(struct.pack('<I', 3))                                  # mov edi, 3
    label('pass'); emit(0x31, 0xC9)                                             # xor ecx, ecx
    label('loop')
    emit(0x0F, 0x18, 0x4C, 0x8B, 0x40)                                          # prefetcht0 [ebx+ecx*4+0x40]
    emit(0x0F, 0x18, 0x8B); c.extend(i32(0x20000))                              # prefetcht0 [ebx+ecx*4... no: [ebx+0x20000] (base + disp32)
    emit(0x8B, 0x04, 0x8B)                                                      # mov eax, [ebx+ecx*4]
    emit(0x83, 0xC0, 0x01)                                                      # add eax, 1
    emit(0x89, 0x84, 0x8B); c.extend(i32(0x10000))                              # mov [ebx+ecx*4+0x10000], eax
    call('secB')
    emit(0x83, 0xC1, 0x05)                                                      # add ecx, 5
    emit(0x81, 0xF9); c.extend(struct.pack('<I', 0x6000))                       # cmp ecx, 0x6000
    jcc(0x82, 'loop')                                                           # jb loop
    emit(0x4F); jcc(0x85, 'pass')                                               # dec edi ; jnz pass
    emit(0xF4)                                                                  # hlt
    label('secB'); emit(0x03, 0x84, 0x8B); c.extend(i32(0x30000)); call('secA'); emit(0xC3)    # add eax,[ebx+ecx*4+0x30000]; call secA; ret
    label('secA'); emit(0x8B, 0x94, 0x8B); c.extend(i32(0x20000)); emit(0x83, 0xC2, 0x01, 0xC3)   # mov edx,[ebx+ecx*4+0x20000]; add edx,1; ret
    label('seam_post'); emit(0x90, 0xC3)
    for at, name, n in fix: c[at:at + n] = i32(lab[name] - (at + n))
    return bytes(c), {k: BASE + v for k, v in lab.items()}


def run(force_py, l2kb, prog=None, names=('secA', 'secB')):
    code, L = (prog or program)()
    mu = Uc(UC_ARCH_X86, UC_MODE_32)
    mu.mem_map(BASE, 0x10000); mu.mem_write(BASE, code); mu.mem_map(DATA, 0x100000); mu.mem_map(STK, 0x10000)
    secs = {n_: L[n_] for n_ in names}
    h = uc_cache64.install(mu, secs, l2kb, L['seam_post'], force_py=force_py)
    assert isinstance(h, uc_cache64.PyModel) == force_py or (not force_py and not uc_cache64.available()), 'wrong path'
    try: mu.emu_start(BASE, BASE + len(code) + 0x100, count=2_000_000)
    finally: h.remove()
    tot = {k: dict(v) for k, v in h.totals().items()}; h.free()
    return tot


def run_writes(native):
    """mem_in_code (C filter on EIP) against the plain Python hook: the same (address, size) write list; cb tests EIP itself, as _smw does"""
    from unicorn import UC_HOOK_MEM_WRITE
    from unicorn.x86_const import UC_X86_REG_EIP
    code, L = program()
    mu = Uc(UC_ARCH_X86, UC_MODE_32)
    mu.mem_map(BASE, 0x10000); mu.mem_write(BASE, code); mu.mem_map(DATA, 0x100000); mu.mem_map(STK, 0x10000)
    lo, hi = L['pass'], L['secB']; log = []
    def cb(uc, acc, ad, sz, v, ud):
        if lo <= uc.reg_read(UC_X86_REG_EIP) < hi: log.append((ad, sz))
    if native: h = uc_cache64.mem_in_code(mu, UC_HOOK_MEM_WRITE, cb, lo, hi, DATA, DATA + 0x100000)
    else: h = mu.hook_add(UC_HOOK_MEM_WRITE, cb, begin=DATA, end=DATA + 0x100000)
    mu.emu_start(BASE, BASE + len(code) + 0x100, count=2_000_000); mu.hook_del(h)
    return log


class Asm:
    def __init__(s): s.c = bytearray(); s.lab = {}; s.fix = []
    def emit(s, *b): s.c.extend(b)
    def raw(s, b): s.c.extend(b)
    def label(s, n): s.lab[n] = len(s.c)
    def rel(s, op, name): s.c.extend(op); s.fix.append((len(s.c), name)); s.c.extend(b'\0\0\0\0')
    def done(s):
        for at, name in s.fix: s.c[at:at + 4] = struct.pack('<i', s.lab[name] - (at + 4))
        return bytes(s.c), {k: BASE + v for k, v in s.lab.items()}


def prog_pftable():
    """2000 distinct instruction addresses after seam_post, half of them prefetcht0 [ebx+disp32] (each its own line): the C prefetch table (1024 slots) must grow"""
    a = Asm(); a.emit(0xBC); a.raw(struct.pack('<I', STK + 0x1000)); a.emit(0xBB); a.raw(struct.pack('<I', DATA))
    a.rel(b'\xE8', 'seam_post')
    for i in range(1000): a.emit(0x90); a.emit(0x0F, 0x18, 0x8B); a.raw(struct.pack('<i', (i * 64) % 0x80000))
    a.emit(0xF4); a.label('seam_post'); a.emit(0x90, 0xC3)
    return a.done()


def prog_deep():
    """secR recurses 40 deep (ecx = 40): the section stack holds 40 return addresses (the C stack starts at 16 and grows)"""
    a = Asm(); a.emit(0xBC); a.raw(struct.pack('<I', STK + 0x1000)); a.emit(0xBB); a.raw(struct.pack('<I', DATA))
    a.rel(b'\xE8', 'seam_post')
    for _ in range(3):
        a.emit(0xB9); a.raw(struct.pack('<I', 40)); a.rel(b'\xE8', 'secR')
    a.emit(0xF4)
    a.label('secR'); a.emit(0x8B, 0x03, 0x49); a.rel(b'\x0F\x84', 'out'); a.rel(b'\xE8', 'secR'); a.label('out'); a.emit(0xC3)   # mov eax,[ebx]; dec ecx; jz out; call secR; out: ret
    a.label('seam_post'); a.emit(0x90, 0xC3)
    return a.done()


def prog_l2():
    """1 MB read twice (stride 32 B), then written once: far more than the 256 KB L2 holds, so lines are evicted by LRU and re-fetched"""
    a = Asm(); a.emit(0xBC); a.raw(struct.pack('<I', STK + 0x1000)); a.emit(0xBB); a.raw(struct.pack('<I', DATA))
    a.rel(b'\xE8', 'seam_post')
    for k in range(3):
        a.emit(0x31, 0xC9); a.label('l%d' % k)
        a.emit(0x8B, 0x04, 0x8B) if k < 2 else a.emit(0x89, 0x04, 0x8B)              # mov eax,[ebx+ecx*4]  /  mov [ebx+ecx*4],eax
        a.emit(0x83, 0xC1, 0x08); a.emit(0x81, 0xF9); a.raw(struct.pack('<I', 0x40000)); a.rel(b'\x0F\x82', 'l%d' % k)
    a.emit(0xF4); a.label('seam_post'); a.emit(0x90, 0xC3)
    return a.done()


CASES = [('prefetch table growth', prog_pftable, ('seam_post',), 256), ('stack nesting 40 deep', prog_deep, ('secR',), 256), ('L2 eviction at 256 KB', prog_l2, ('seam_post',), 256)]


def cases():
    ok = True
    for name, prog, names, l2kb in CASES:
        c, p = run(False, l2kb, prog, names), run(True, l2kb, prog, names)
        f = p['frame']
        sane = f['pf'] > 700 if name.startswith('prefetch') else p['secR']['instr'] > 400 if name.startswith('stack') else f['rd'] > 40000 and f['rfo'] > 20000
        print('%s: %s, %s   frame %s' % (name, 'IDENTICAL' if c == p else 'DIFFERENT', 'exercised' if sane else 'NOT EXERCISED', f))
        ok &= c == p and sane
    return ok


def main():
    assert uc_cache64.available(), 'no C path: the test would compare Python with Python'
    ok = True
    for l2kb in (256, 128):
        c, p = run(False, l2kb), run(True, l2kb)
        same = c == p
        ok &= same
        print('l2kb %d: %s   frame %s' % (l2kb, 'IDENTICAL' if same else 'DIFFERENT', p['frame']))
        if not same: print('  C  ', c); print('  Py ', p)
        for k, v in p['frame'].items():
            if not v: ok = False; print('  FAIL: frame counter %s is zero, the program does not exercise it' % k)
        for n_, t_ in p.items():
            if n_ != 'frame' and not t_['instr']: ok = False; print('  FAIL: section %s never counted' % n_)
    a, b = run_writes(True), run_writes(False)
    print('mem_in_code: %d writes, %s' % (len(b), 'IDENTICAL' if a == b else 'DIFFERENT')); ok &= a == b and len(b) > 1000
    ok &= cases()
    print('test_uc_cache64: %s' % ('ALL OK' if ok else 'FAILED'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
