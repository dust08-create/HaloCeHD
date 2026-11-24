#!/usr/bin/env python3
"""Task 149 dev probes: compiled x86 tick batch stop and colour-only clear.
Usage: python3 tests/emu_bug042.py builds/TAG.xbe builds/TAG.map
Reuses the interpolation emulator; no GPU/console required.
"""
import os, sys, struct
here = os.path.dirname(os.path.abspath(__file__))
exec(open(os.path.join(here, 'emu_interp.py')).read().split('\nE = Emu(sys.argv[1]')[0])
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
E.call(S['apply_static_patches'])
assert E.r32(S['static_patch_mismatches']) == 0
assert 'g_b42_stop_tick' in S and 'OCC_b42_clear' in S, 'telem/study build required'
for name in ('occ_xsave', 'occ_xrest', 'OCC_ip_tick', 'OCC_fr_enter', 'OCC_fr_exit'):
    if name in S: E.stubs[S[name]] = (0, None)
calls = []
E.stubs[0x109760] = (0, lambda a: calls.append(E.r32(0x73000C)))
GT = 0x730000; E.w32(0x2F8CA0, GT)
# Execute the REAL retail loop body including both counter increments and ESI
# decrement, with the patched call. A seven-tick batch must stop after five.
for stop, want in [(0, 7), (105, 5), (101, 1), (107, 7), (109, 7)]:
    calls.clear(); E.w32(GT+0xC, 100); E.w32(GT+0x14, 100)
    E.wf(GT+0x18, 1.); E.wf(GT+0x1C, .5)
    E.w32(S['g_b42_stop_tick'], stop)
    E.mu.reg_write(UC_X86_REG_ESP, 0x50F000)
    E.mu.reg_write(UC_X86_REG_ESI, 7)
    E.mu.emu_start(0xFAB11, 0xFAB29, count=100000)
    assert len(calls) == want, (stop, calls)
    assert E.r32(GT+0xC) == E.r32(GT+0x14) == 100+want
    assert E.mu.reg_read(UC_X86_REG_ESI) == 0
    assert E.rf(GT+0x18) == (0. if stop and stop <= 107 else 1.)
    if stop and stop <= 107: assert E.rf(GT+0x1C) == 0.
print('exact tick stop: 5 stock batch cases passed')

# GPU API stub checks the complete stdcall argument list. Snapshot the culler
# decisions: probe must not mutate these or issue depth/stencil clears.
clears = []
for name in ('OCC_gown_begin', 'OCC_gown_end'):
    E.stubs[S[name]] = (0, None)  # cdecl caller removes arguments
E.stubs[0x1830A0] = (6, lambda args: clears.append(args))
tracked = [('OCC_occ_valid', 4), ('occ_sky_res', 4), ('g_sky_skip_now', 1), ('occ_sky_rc', 128)]
for name, size in tracked: E.mu.mem_write(S[name], bytes([0x5A])*size)
before = {name: bytes(E.mu.mem_read(S[name], size)) for name, size in tracked}
E.w32(S['OCC_b42_magenta'], 0); E.call(S['OCC_b42_clear']); assert not clears
E.w32(S['OCC_b42_magenta'], 1); E.call(S['OCC_b42_clear'])
assert clears == [(0, 0, 0xF0, 0xFFFF00FF, 0x3F800000, 0)], clears
assert before == {name: bytes(E.mu.mem_read(S[name], size)) for name, size in tracked}
print('magenta clear: full target, colour only, culler/sky decisions unchanged')

# Exercise the actual gm_sky probe bracket with both settings. The Clear stub
# obeys the ABI but dirties volatile registers, flags and every XMM register.
for name in ('occ_xsave', 'occ_xrest'):
    E.stubs.pop(S[name])
regs = [UC_X86_REG_EAX, UC_X86_REG_EBX, UC_X86_REG_ECX, UC_X86_REG_EDX,
        UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP]
xregs = [globals()['UC_X86_REG_XMM%d' % i] for i in range(8)]
values = [0x12340000 + i for i in range(len(regs))]
xvalues = [(i + 1) * 0x123456789ABCDEF0011223344556677 for i in range(8)]
flags = 0x8D7

def seed(args=()):
    for reg, value in zip(regs + xregs, values + xvalues): E.mu.reg_write(reg, value)
    E.mu.reg_write(UC_X86_REG_EFLAGS, flags)
    return values[0]

def dirty_clear(args):
    for reg in (UC_X86_REG_ECX, UC_X86_REG_EDX) + tuple(xregs): E.mu.reg_write(reg, 0)
    E.mu.reg_write(UC_X86_REG_EFLAGS, 0x46)
    return 0

seen = []
def mark(args):
    # gm_common loads EAX with its marker before calling gpu_mark.
    seen.append(([E.mu.reg_read(reg) for reg in regs[1:] + xregs],
                 E.mu.reg_read(UC_X86_REG_EFLAGS) & 0x8D5))
    return 0

E.stubs[S['occ_fhook']] = (0, None)
E.stubs[S['clr_fix']] = (0, seed)
E.stubs[S['gpu_mark']] = (0, mark)
E.stubs[0x17FCC0] = (0, None)
E.stubs[0x1830A0] = (6, dirty_clear)
for enabled in (0, 1):
    E.w32(S['OCC_b42_magenta'], enabled)
    seed(); E.call(S['gm_sky'])
    assert seen[-1] == (values[1:] + xvalues, flags & 0x8D5), (enabled, seen[-1])
print('magenta hook: GPRs, EFLAGS and XMM0-7 preserved with probe off/on')
