#!/usr/bin/env python3
"""test_uc_wcread.py - task 044b: tests/uc_wcread.py (rule 4: the CPU never reads write-combined memory) on short x86 programs.

A guest read of a WC range (protect 0x404) is found, with EIP / symbol / address / owner; the same read of a cached range (protect 4)
is not; a host mem_read of the WC range (what the GPU model and the checks do) is not counted; neither are guest writes or code
fetched from a WC range. The C hook is the one under test (the test fails if it is not in use); the Python fallback must give the
same answers."""
import os, struct, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from unicorn import Uc, UC_ARCH_X86, UC_MODE_32
import uc_native, uc_wcread

CODE, WC, CACHED, WC2 = 0x10000, 0x200000, 0x300000, 0x400000
fails = []


def check(name, ok, info=''):
    print('  %-86s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)


def prog(*ins):
    return b''.join(ins)


MOV_EAX_ABS = lambda a: b'\xA1' + struct.pack('<I', a)           # mov eax, [a]
MOV_ABS_EAX = lambda a: b'\xA3' + struct.pack('<I', a)           # mov [a], eax
HLT = b'\xF4'
SYMS = {'OCC_reader_fn': CODE, 'other_fn': CODE + 0x100, 'OCC_writer_fn': CODE + 0x200}


def machine(code_at=CODE, code=b''):
    mu = Uc(UC_ARCH_X86, UC_MODE_32)
    for a in (CODE, WC, CACHED, WC2): mu.mem_map(a, 0x10000)
    mu.mem_map(WC - 0x1000, 0x1000)
    mu.mem_write(code_at, code)
    return mu


def run(mu, at=CODE):
    mu.emu_start(at, 0, count=1000)


def section(native):
    tag = 'C hook' if native else 'Python fallback'
    print('---- %s' % tag)
    # 1. a guest read of a WC range is reported
    mu = machine(code=prog(MOV_EAX_ABS(WC + 0x40), HLT))
    t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native)
    check('%s: the Trap uses the %s' % (tag, tag), t.native == native)
    t.alloc(WC, 0x1000, 0x404, 'wc_block')
    run(mu)
    o = t.offenders()
    check('%s: one guest read of the WC range: symbol reader_fn, EIP, address, owner' % tag,
          len(o) == 1 and o[0][:5] == ('reader_fn', CODE, WC + 0x40, 'wc_block', 1) and not o[0][5], o)
    check('%s: counts() = 1 read, 0 baselined, 1 new' % tag, t.counts() == (1, 0, 1), t.counts())
    if native: check('C path ran: the C callback was called (calls > 0) and the table is the C table', t.calls > 0 and t.total == 1, (t.calls, t.total))
    lines = []; k = t.verdict(lines.append)
    check('%s: verdict line text and K' % tag, k == 1 and lines[-1] == 'wcread: 1 ranges, %d hook calls, 1 guest reads, 0 baselined, 1 new' % t.calls
          and lines[0].startswith('  wcread NEW reader_fn EIP 0x10000 read 0x200040 (wc_block)'), lines)
    # 2. the same read from a cached range (protect 4) is not
    mu = machine(code=prog(MOV_EAX_ABS(CACHED + 0x40), HLT))
    t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native)
    t.alloc(CACHED, 0x1000, 4, 'cached_block'); t.alloc(WC, 0x1000, 0x404, 'wc_block')
    run(mu)
    check('%s: the same read of a cached range (protect 4) is not counted' % tag, t.counts() == (0, 0, 0) and not t.offenders(), t.offenders())
    # 3. a host-side read (mem_read from Python, the GPU model / checks) is not a CPU read
    mu = machine(code=prog(HLT)); t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native)
    t.alloc(WC, 0x1000, 0x404, 'wc_block')
    for i in range(50): mu.mem_read(WC + 4 * i, 4)
    mu.mem_write(WC, b'abcd'); run(mu)
    check('%s: Python mem_read / mem_write of the WC range is not counted' % tag, t.counts() == (0, 0, 0), t.counts())
    # 4. guest writes and code fetched from the WC range are not reads
    mu = machine(code=prog(MOV_ABS_EAX(WC + 8), b'\xE9' + struct.pack('<i', WC - (CODE + 5 + 5)), ))
    mu.mem_write(WC, prog(MOV_ABS_EAX(WC + 16), HLT))
    t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native); t.alloc(WC, 0x1000, 0x404, 'wc_block')
    run(mu)
    check('%s: a guest write and instruction fetch inside the WC range are not counted' % tag, t.counts() == (0, 0, 0) and mu.mem_read(WC + 16, 4) == b'\0\0\0\0', t.counts())
    # 5. several reads from one instruction address are one entry with a count; a loop of reads from two functions
    code = bytearray(0x300)
    c1 = prog(b'\xB9\x05\x00\x00\x00', MOV_EAX_ABS(WC), b'\x49\x75\xF8', HLT)       # mov ecx,5 ; L: mov eax,[WC] ; dec ecx ; jnz L ; hlt
    code[0:len(c1)] = c1
    code[0x100:0x100 + 6] = prog(MOV_EAX_ABS(WC2 + 4), HLT)
    mu = machine(code=bytes(code)); t = uc_wcread.Trap(mu, SYMS, 't', baseline={'reader_fn': 'known bug'}, native=native)
    t.alloc(WC, 0x1000, 0x404, 'a'); t.alloc(WC2, 0x1000, 0x404, 'b')
    run(mu); run(mu, CODE + 0x100)
    check('%s: 5 reads in a loop = one entry x5; reader_fn is baselined, other_fn is new' % tag,
          t.counts() == (6, 5, 1) and [(o[0], o[4], o[5]) for o in t.offenders()] == [('other_fn', 1, False), ('reader_fn', 5, True)], t.offenders())
    # 6. free ends a range; the same block handed out again is one range; overlapping ranges count a read once
    mu = machine(code=prog(MOV_EAX_ABS(WC + 4), HLT)); t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native)
    t.alloc(WC, 0x1000, 0x404, 'first'); t.alloc(WC, 0x1000, 0x404, 'again'); t.fixed('overlap', WC + 0x800, 0x1000)
    run(mu); n1 = t.counts()[0]
    t.free(WC); run(mu)
    check('%s: reallocation at the same place and an overlapping fixed range count once; after free the read is not counted' % tag,
          n1 == 1 and t.counts()[0] == 1 and len(t.ranges) == 2 and t.offenders()[0][3] == 'again', (n1, t.counts(), len(t.ranges)))
    # 7. a range 100 MB away (its own hook) and a protect without the WC bit
    mu = machine(code=prog(MOV_EAX_ABS(WC2), HLT)); t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native)
    t.alloc(WC2, 0x1000, 0x204, 'no wc bit'); t.alloc(0, 0x1000, 0x404, 'null'); t.alloc(WC2, 0, 0x404, 'empty')
    run(mu)
    check('%s: protect without 0x400, a null base and an empty block are not WC ranges' % tag, t.counts() == (0, 0, 0) and not t.ranges, t.ranges)
    # 9. an access that starts below the range and reaches into it (low-edge straddle) is a read of it; one that ends past the top edge too
    mu = machine(code=prog(MOV_EAX_ABS(WC - 2), MOV_EAX_ABS(WC + 0xFFE), MOV_EAX_ABS(WC - 4), HLT)); t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native)
    t.alloc(WC, 0x1000, 0x404, 'wc_block')
    run(mu)
    check('%s: 4-byte reads at WC-2 and WC+0xFFE are counted, the one at WC-4 (ends before the range) is not' % tag,
          t.counts()[0] == 2 and sorted(o[1] for o in t.offenders()) == [CODE, CODE + 5], (t.counts(), t.offenders()))
    # 10. a cached block handed out over the first bytes of a live WC block trims it, it does not drop it (reviewer probe)
    mu = machine(code=prog(MOV_EAX_ABS(WC + 0x10), MOV_EAX_ABS(WC + 0x2000), HLT)); t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native)
    t.alloc(WC, 0x4000, 0x404, 'big wc block'); t.alloc(WC - 0x1000, 0x1100, 4, 'cached block over the first 0x100 bytes')
    run(mu)
    o = t.offenders()
    check('%s: cached 0x1100 block over the first 0x100 bytes of a 0x4000 WC block: read at +0x2000 caught, read at +0x10 not' % tag,
          len(o) == 1 and o[0][2] == WC + 0x2000 and o[0][3] == 'big wc block', o)
    # 11. the same base handed out again smaller (a ring wrap, a fixed kernel result): the rest of the first block stays WC
    mu = machine(code=prog(MOV_EAX_ABS(WC + 0x10), MOV_EAX_ABS(WC + 0x800), HLT)); t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native)
    t.alloc(WC, 0x1000, 0x404, 'first'); t.alloc(WC, 0x100, 0x404, 'second'); t.free(WC)
    run(mu)
    o = t.offenders()
    check('%s: the same base again with 0x100 bytes then freed: only the 0x100 bytes are gone, +0x800 still WC' % tag,
          len(o) == 1 and o[0][2] == WC + 0x800 and o[0][3] == 'first', o)
    # 12. R == 0 (nothing was ever registered) is a failure of the verdict, not a clean 0
    mu = machine(code=prog(HLT)); t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native)
    lines = []; k = t.verdict(lines.append)
    check('%s: no range registered -> the verdict fails and says so' % tag, k == 1 and lines[0].startswith('wcread: 0 ranges,') and 'FAIL' in lines[1], [l.replace('FAIL', 'F-A-I-L') for l in lines])      # (run_all reads a FAIL token in a check line as a failed check: never echo it raw)
    # 13. code that already ran (was translated) before the Trap was created: the read must still be counted
    mu = machine(code=prog(MOV_EAX_ABS(WC + 0x20), HLT)); run(mu); run(mu)
    t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native); t.alloc(WC, 0x1000, 0x404, 'late block')
    run(mu)
    check('%s: a Trap created after the code ran twice still counts its read' % tag, t.counts() == (1, 0, 1), (t.counts(), t.offenders()))
    # 8. an allocator model that is reset without free: a cached block handed out over a WC block replaces it
    mu = machine(code=prog(MOV_EAX_ABS(WC + 0x10), HLT)); t = uc_wcread.Trap(mu, SYMS, 't', baseline={}, native=native)
    t.alloc(WC, 0x1000, 0x404, 'old wc block'); t.alloc(WC, 0x800, 4, 'new cached block')
    run(mu)
    check('%s: a cached block handed out over a live WC block (no free in between) ends the WC range' % tag, t.counts() == (0, 0, 0), t.offenders())


if __name__ == '__main__':
    uc_wcread._selftest()
    print('uc_native.native() = %s%s' % (uc_native.native(), '' if uc_native.native() else '  (%s)' % uc_native.WHY_PYTHON))
    check('the C hooks are available (a compiler and the unicorn layout uc_native needs)', uc_native.native() and uc_wcread._load_c() is not None, uc_native.WHY_PYTHON)
    if uc_native.native(): section(True)
    section(False)
    print('ALL OK' if not fails else 'FAILED: %d' % len(fails))
    sys.exit(1 if fails else 0)
