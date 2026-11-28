#!/usr/bin/env python3
"""test_uc_prof64.py - task 048b: the C hooks of tests/uc_prof64.py (prof64's per-function counter) and of uc_native.code_filter(tsc_cpi=)
(the RDTSC clock of emu_gpu.py _host_tsc) against the original Python code, on short x86 programs.

prof64: function entry (counts and calls), a branch into the middle of a function (no call), two symbols at one address (the later
name wins), code between the last symbol and hi (belongs to the last symbol), code below the table and above hi, the D3D entry-point
buckets (code after an entry counts for it until the next symbol-range instruction; then 'retail' again), a D3D entry that calls into
the symbol range. The two result dicts must be equal INCLUDING their key order (callers print them in insertion order).
RDTSC: the register values after several RDTSCs (EDX nonzero: a large tsc_cpi), EIP, and the quirk that an unreadable 4-byte window at a
2-byte instruction also calls the callback."""
import os, struct, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from unicorn import Uc, UC_ARCH_X86, UC_MODE_32, UcError
from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_EDX, UC_X86_REG_EIP
import uc_native, uc_prof64

MAIN, SYM, STK = 0x300000, 0x400000, 0x200000
D1, D2, D3 = SYM + 0x6000, SYM + 0x6100, SYM + 0x6200          # beyond hi = last symbol + 0x4000 (D3 is never executed)


class Asm:
    def __init__(s, base): s.base = base; s.c = bytearray(); s.lab = {}; s.fix = []
    def emit(s, *b): s.c.extend(b)
    def label(s, n): s.lab[n] = s.base + len(s.c)
    def at(s, addr): s.c.extend(b'\x90' * (addr - s.base - len(s.c)))
    def rel(s, op, name): s.c.extend(op); s.fix.append((len(s.c), name)); s.c.extend(b'\0\0\0\0')
    def done(s, labs):
        for at, name in s.fix: s.c[at:at + 4] = struct.pack('<i', labs[name] - (s.base + at + 4))
        return bytes(s.c)


def assemble():
    m, s, d = Asm(MAIN), Asm(SYM), Asm(D1)
    m.emit(0xBC); m.c.extend(struct.pack('<I', STK + 0x1000)); m.label('main')
    for t in ('d1', 'fA', 'd2', 'fC', 'fA', 'd1', 'sled'): m.rel(b'\xE8', t)
    m.emit(0xB9, 5, 0, 0, 0)
    m.emit(0x68); m.fix.append((len(m.c), 'back_abs')); m.c.extend(b'\0\0\0\0')       # push back ; jmp into the middle of fB (its ret returns to back)
    m.rel(b'\xE9', 'fBmid'); m.label('back'); m.emit(0xF4)
    s.label('fA'); s.emit(0x90, 0x90); s.rel(b'\xE8', 'fB'); s.emit(0xC3)
    s.at(SYM + 0x40); s.label('fB'); s.emit(0xB9, 3, 0, 0, 0); s.label('fBmid'); s.emit(0x49, 0x75, 0xFD, 0xC3)    # mov ecx,3 ; L: dec ecx ; jnz L ; ret
    s.at(SYM + 0x80); s.label('fC'); s.emit(0x90, 0xC3)
    s.at(SYM + 0xC0); s.label('fL'); s.emit(0x90, 0xC3)
    s.at(SYM + 0xC0 + 0x1000); s.label('sled'); s.emit(0x90, 0x90, 0x90, 0xC3)         # still inside [lo, hi): the last symbol's bucket
    d.label('d1'); d.emit(0x90, 0x90, 0x90); d.rel(b'\xE8', 'fA'); d.emit(0x90, 0x90, 0xC3)    # D3D entry one: nops, call fA, nops after it ('retail' again: cur was reset)
    d.at(D2); d.label('d2'); d.emit(0x90, 0xC3)
    labs = {}
    for a in (m, s, d): labs.update(a.lab)
    return m, s, d, labs


def program_run(force_py):
    m, s, d, labs = assemble()
    mu = Uc(UC_ARCH_X86, UC_MODE_32)
    mu.mem_map(MAIN, 0x1000); mu.mem_map(STK, 0x2000); mu.mem_map(SYM, 0x8000)
    labs['back_abs'] = labs['back'] + 0x100000000 if False else labs['back']
    # the push imm32 takes an absolute address: patch it by hand (Asm.done patches relative fields)
    for at, name in list(m.fix):
        if name == 'back_abs': m.c[at:at + 4] = struct.pack('<I', labs['back']); m.fix.remove((at, name))
    mu.mem_write(MAIN, m.done(labs)); mu.mem_write(SYM, s.done(labs)); mu.mem_write(D1, d.done(labs))
    nm = {'fA': labs['fA'], 'fB': labs['fB'], 'fC1': labs['fC'], 'fC2': labs['fC'], 'fL': labs['fL']}
    syms = sorted((a_, n_) for n_, a_ in nm.items()); d3d = {D1: 'D3D_one', D2: 'D3D_two', D3: 'D3D_three'}
    h = uc_prof64.install(mu, syms, d3d, force_py=force_py)
    assert isinstance(h, uc_prof64.PyModel) == force_py or (not force_py and not uc_prof64.available()), 'wrong path'
    mu.emu_start(MAIN, labs['back'] + 1, count=100000)
    h.remove(); cnt, calls = h.counts()
    return list(cnt.items()), list(calls.items())


def prof_test():
    c, p = program_run(False), program_run(True)
    ok = c == p
    print('prof64: %s' % ('IDENTICAL' if ok else 'DIFFERENT'))
    print('  counts', p[0]); print('  calls ', p[1])
    if not ok: print('  C  counts', c[0]); print('  C  calls ', c[1])
    cnt, calls = dict(p[0]), dict(p[1])
    need = ['retail' in cnt, 'D3D_one' in cnt and 'D3D_two' in cnt, 'D3D_three' not in cnt, calls.get('fA') == 4, calls.get('fB') == 4,
            'fC2' in cnt and 'fC1' not in cnt and calls.get('fC2') == 1, cnt.get('fL', 0) >= 4 and 'fL' not in calls, calls.get('D3D_one') == 2]
    print('  exercised: %s' % need)
    return ok and all(need)


# ---- RDTSC ----
def tsc_program(cpi, native, quirk=False):
    """five RDTSCs among other instructions, the results stored at DATA+0..; quirk: then a jump to a 2-byte instruction on the last 2 bytes of the mapped page"""
    base, data = 0x10000, 0x20000
    c = bytearray(b'\xBF' + struct.pack('<I', data))                                    # mov edi, data
    for k in range(5):
        c.extend(b'\x90' * (3 + 40 * k)); c.extend(b'\x0f\x31')                         # nops, rdtsc
        c.extend(b'\x89\x47' + bytes([8 * k]) + b'\x89\x57' + bytes([8 * k + 4]))        # mov [edi+8k], eax ; mov [edi+8k+4], edx
    mu = Uc(UC_ARCH_X86, UC_MODE_32); mu.mem_map(base, 0x1000); mu.mem_map(data, 0x1000)
    if quirk: c.extend(b'\xE9' + struct.pack('<i', 0x1000 - 2 - (len(c) + 5))); mu.mem_write(base + 0x1000 - 2, b'\x89\xc0')   # (mov eax, eax)
    mu.mem_write(base, bytes(c))
    f = []; calls = [0]
    def cb(uc, ad, sz, ud):                      # exactly emu_gpu.py _host_tsc
        calls[0] += 1; t = cpi * f[0].n
        uc.reg_write(UC_X86_REG_EAX, t & 0xFFFFFFFF); uc.reg_write(UC_X86_REG_EDX, (t >> 32) & 0xFFFFFFFF); uc.reg_write(UC_X86_REG_EIP, ad + 2)
    f.append(uc_native.code_filter(mu, cb, rules=[(0, 1 << 32, 2, b'\x0f\x31', None)], tsc_cpi=cpi if native else 0))
    err = None
    try: mu.emu_start(base, base + 0x1000 if quirk else base + len(c), count=100000)
    except UcError as e: err = str(e)
    return (bytes(mu.mem_read(data, 40)), mu.reg_read(UC_X86_REG_EAX), mu.reg_read(UC_X86_REG_EDX), mu.reg_read(UC_X86_REG_EIP), err, f[0].n, calls[0])


def tsc_test():
    ok = True
    for cpi in (4096, 0x30000001):
        for quirk in (False, True):
            c, p = tsc_program(cpi, True, quirk), tsc_program(cpi, False, quirk)
            vals = struct.unpack('<10I', c[0])
            same = c[:6] == p[:6]; ok &= same
            # the C path must not call cb at all (also not for the unreadable window: C does the clock write there too); the Python path calls it for every RDTSC (+ the window)
            calls_ok = c[6] == 0 and p[6] == 5 + (1 if quirk else 0); ok &= calls_ok
            if not calls_ok: print('  FAIL: cb calls C %d (want 0), Python %d (want %d)' % (c[6], p[6], 5 + (1 if quirk else 0)))
            hi = any(vals[1::2]) if cpi > 1 << 20 else True
            ok &= hi and vals[0] > 0 and (not quirk or c[4] is not None or c[3] != 0)
            print('rdtsc cpi %#x%s: %s (EDX nonzero: %s, last eax %#x edx %#x, eip %#x, err %s)' % (cpi, ' + unreadable window' if quirk else '', 'IDENTICAL' if same else 'DIFFERENT', hi, c[1], c[2], c[3], c[4]))
            if not same: print('  C ', c); print('  Py', p)
    return ok


def main():
    assert uc_prof64.available(), 'no C path: the test would compare Python with Python'
    ok = prof_test(); ok &= tsc_test()
    print('test_uc_prof64: %s' % ('ALL OK' if ok else 'FAILED'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
