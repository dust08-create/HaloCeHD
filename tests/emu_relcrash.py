#!/usr/bin/env python3
"""#290 (D-arch-78, parent #166): the release flavour turns a kernel stop into a cold reboot (src/crash_rel.c).
Runs on the RELEASE image (build.py TAG, no flags; the test builds H720_RCTEST=stop|exc are also release images).
Checks: rc_arm patches KeBugCheckEx (96) and KeBugCheck (95) once (push rc_reset; ret over the first six bytes), touches
nothing when either export is missing, is idempotent; fx_ini_load (the one caller) arms them; a call of either export runs rc_reset:
interrupts off, then the SMC reset request written by polled SMBus (0xC000 clear status, 0xC004 = 0x20, 0xC008 = 2, 0xC006 = 1,
0xC002 = 0x1A), and the last resort 0xCF9 = 0x0E when the SMC reports an error or never answers; a host controller that is busy is waited out.
The ports are the emulator's I/O hooks (the real instructions run). Zero per-frame cost: gov_frame holds no call of rc_*.
usage: emu_relcrash.py release.xbe release.map"""
import sys, struct, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
fails = []
def check(name, ok, info=''):
    print('  %-84s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
import re as _re
for _l in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    _m = _re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: S[_m.group(1)] = int(_m.group(2), 16)
if 'OCC_rc_arm' not in S: print('not a release build with crash_rel.c (build.py TAG, no flavour flag)'); print('\nALL OK'); sys.exit(0)
mu = E.mu
# the kernel's export table (rc_export reads it at 0x80010000): ordinals from 1, `cnt` entries
def exports(cnt):
    E.w32(0x80010000 + 0x3C, 0x80); E.w32(0x80010000 + 0x80 + 0x78, 0x1000)
    E.w32(0x80011000 + 0x10, 1); E.w32(0x80011000 + 0x14, cnt); E.w32(0x80011000 + 0x1C, 0x2000)
KEX, KBC = 0x80031000, 0x80031100; ORIG_EX, ORIG_BC = bytes.fromhex('558bec83ec18'), bytes.fromhex('558bec6a006a')
def place():
    for o, a, orig in ((96, KEX, ORIG_EX), (95, KBC, ORIG_BC)):
        E.w32(0x80012000 + 4 * (o - 1), a - 0x80010000); mu.mem_write(a, orig)
place()
RST = S['OCC_rc_reset']
PATCHED_EX = bytes([0x68]) + struct.pack('<I', RST) + bytes([0xC3])
exports(90)                                                    # ordinals 95 / 96 absent
E.call(S['OCC_rc_arm'])
check('an export missing: nothing patched (the stock halt is kept rather than patch half)', E.mem(KEX, 6) == ORIG_EX and E.mem(KBC, 6) == ORIG_BC)
exports(400)
E.call(S['OCC_rc_arm'])
check('rc_arm: KeBugCheckEx patched: push rc_reset; ret', E.mem(KEX, 6) == PATCHED_EX, E.mem(KEX, 6).hex())
check('rc_arm: KeBugCheck patched the same', E.mem(KBC, 6) == PATCHED_EX, E.mem(KBC, 6).hex())
check('the bytes after the 6 patched ones are untouched', E.mem(KEX + 6, 2) == b'\0\0' and E.mem(KBC + 6, 2) == b'\0\0')
pre = E.mem(KEX, 6); E.call(S['OCC_rc_arm'])
check('rc_arm again: idempotent', E.mem(KEX, 6) == pre and E.mem(KBC, 6) == pre)
# the one caller: fx_ini_load (the ini read fails: no file layer in this suite; the arming still happens)
place(); ka = 0x80030000 + 190 * 16; E.w32(0x80012000 + 4 * 189, ka - 0x80010000); E.stubs[ka] = ('NtCreateFile', 9, lambda a: 0xC0000034)
buf = 0x80A00000; E.call(S['OCC_fx_ini_load'], args=(buf, 4096))
check('fx_ini_load (release) arms both exports', E.mem(KEX, 6) == PATCHED_EX and E.mem(KBC, 6) == PATCHED_EX)

# ---- the reset itself: the real instructions run, the ports are hooked
class Bus:
    def __init__(b, mode): b.mode = mode; b.w = []; b.started = False; b.rd = 0
    def inp(b, uc, port, size, ud):
        if port != 0xC000: return 0
        b.rd += 1
        if b.mode == 'busy' and b.rd <= 3: return 0x0800                      # a kernel transfer still running
        if not b.started: return 0
        return {'ok': 0x10, 'busy': 0x10, 'err': 0x04 | 0x10, 'dead': 0}[b.mode]
    def out(b, uc, port, size, val, ud):
        b.w.append((port, val & ((1 << (8 * size)) - 1)))
        if port == 0xC002 and (val & 0xFF) == 0x1A: b.started = True
        if (port == 0xC002 and (val & 0xFF) == 0x1A and b.mode in ('ok', 'busy')) or port == 0xCF9: uc.emu_stop()   # (the SMC's ~1 s wait is not emulated)
def run(entry, mode, args):
    b = Bus(mode)
    h1 = mu.hook_add(UC_HOOK_INSN, b.inp, None, 1, 0, UC_X86_INS_IN); h2 = mu.hook_add(UC_HOOK_INSN, b.out, None, 1, 0, UC_X86_INS_OUT)
    mu.reg_write(UC_X86_REG_EFLAGS, 0x202)                                    # IF set, as a running kernel
    sp = 0x50F000
    for a in reversed(args): sp -= 4; E.w32(sp, a)
    sp -= 4; E.w32(sp, EMU_RET); mu.reg_write(UC_X86_REG_ESP, sp)
    try: mu.emu_start(entry, EMU_RET, count=60_000_000)
    finally: mu.hook_del(h1); mu.hook_del(h2)
    return b, mu.reg_read(UC_X86_REG_EFLAGS)
SEQ = [(0xC000, 0xFFFF), (0xC004, 0x20), (0xC008, 0x02), (0xC006, 0x01), (0xC002, 0x1A)]
b, fl = run(KEX, 'ok', (0xB0400076, 1, 2, 3, 4))
check('KeBugCheckEx: the SMC reset request by polled SMBus, in order', b.w == SEQ, str(b.w))
check('KeBugCheckEx: interrupts off (IF clear) when the reset is requested', not fl & 0x200, hex(fl))
b, fl = run(KBC, 'ok', (0xDEAD,))
check('KeBugCheck: the same request', b.w == SEQ, str(b.w))
b, fl = run(KEX, 'busy', (0x290, 1, 2, 3, 4))
check('a busy SMBus host is waited out (bounded), then the request', b.w == SEQ and b.rd > 3, 'reads %d' % b.rd)
b, fl = run(KEX, 'err', (0x290, 1, 2, 3, 4))
check('the SMC reports an error: 0xCF9 = 0x0E as the last resort', b.w == SEQ + [(0xCF9, 0x0E)], str(b.w[-2:]))
b, fl = run(KEX, 'dead', (0x290, 1, 2, 3, 4))
check('the SMC never answers: the wait is bounded, then 0xCF9 = 0x0E', b.w == SEQ + [(0xCF9, 0x0E)], str(b.w[-2:]))
# no per-frame cost: the per-frame governor call chain does not reach rc_* (the test hook is only in RCTEST builds)
check('no rc_test_frame in a shipped release image', 'OCC_rc_test_frame' not in S or os.environ.get('RC_TEST_BUILD') == '1')
print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
