#!/usr/bin/env python3
"""gov10f tick-study thunks (63_tick_study.asm, telem builds): callee sees the caller's stack args + registers,
returns EAX / EDX, the stack is balanced, cycles + calls counted.   usage: emu_tt.py build.xbe build.map"""
import sys, struct, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
import re
for line in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', line)
    if m: S[m[1]] = int(m[2], 16)
fails = []
def check(name, ok, info=''):
    print('  %-74s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
if 'tt_tab' not in S: print('not a tick-study build'); sys.exit(0)
E.call(S['apply_static_patches'])
check('static patches: no mismatches', E.r32(S['static_patch_mismatches']) == 0)
names = E.mem(S['tt_names'], 2000).split(b'\0')[0].decode().split()
seen = {}
def stub(a):
    seen['args'] = list(a); seen['esi'] = E.mu.reg_read(UC_X86_REG_ESI); seen['ecx'] = E.mu.reg_read(UC_X86_REG_ECX)
    E.mu.reg_write(UC_X86_REG_EDX, 0x5555)
    return 0x7777
E.stubs[0x090950] = ('typeupd', 1, stub)
k = names.index('ob_typeupd')
E.mu.reg_write(UC_X86_REG_ESI, 0x1234); E.mu.reg_write(UC_X86_REG_EBX, 0x4321); E.mu.reg_write(UC_X86_REG_EDI, 0x9999)
c0 = E.r32(S['tt_tab'] + 8 * k + 4)
E.call(S['ob_typeupd'], args=(0xABCD0011,), ecx=0x2222, edx=0x3333, eax=0x4444)
check('stdcall arg reaches the callee, ECX / ESI kept', seen['args'][:1] == [0xABCD0011] and seen['esi'] == 0x1234 and seen['ecx'] == 0x2222)
check('EAX / EDX of the callee returned, EBX / EDI kept', E.mu.reg_read(UC_X86_REG_EAX) == 0x7777 and E.mu.reg_read(UC_X86_REG_EDX) == 0x5555 and E.mu.reg_read(UC_X86_REG_EBX) == 0x4321 and E.mu.reg_read(UC_X86_REG_EDI) == 0x9999)
check('stack balanced (callee popped its argument)', E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
check('call counted', E.r32(S['tt_tab'] + 8 * k + 4) == c0 + 1)
for s_, n_ in ((0x08FBE6, 'ob_typeupd'), (0x109793, 'OCC_fa_s_ai'), (0x14E3A5, 'ai_actor')):
    b = E.mem(s_, 5); check('CALL @%06x -> %s' % (s_, n_), b[0] == 0xE8 and s_ + 5 + struct.unpack('<i', b[1:])[0] == S[n_])
print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
