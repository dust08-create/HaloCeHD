#!/usr/bin/env python3
"""v2.12 frame rate / vsync tests. usage: emu_fps.py build.xbe build.map

RDTSC is virtual (TSC_PER_US = 1000, +50 per read so spin loops advance)."""
import sys, struct, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from unicorn import *; from unicorn.x86_const import *
from xbe_info import parse
exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0])   # task 008: EMU_STUB / EMU_RET from the shared harness (its Emu / load_syms are not used here)

def load_syms(p):
    S = {}
    for line in open(p):
        q = line.split()
        if len(q) == 3:
            try: S[q[2]] = int(q[1], 16)
            except ValueError: pass
        elif len(q) == 2 and q[1].startswith('OCC_'):         # gov2e: C module symbols
            try: S.setdefault(q[1], int(q[0], 16))
            except ValueError: pass
    return S

class Emu:
    def __init__(s, xbe, mapf):
        D, H, secs = parse(xbe); s.S = load_syms(mapf)
        s.mu = mu = Uc(UC_ARCH_X86, UC_MODE_32)
        mu.mem_map(0, 0x400000); mu.mem_map(0x400000, 0x100000); mu.mem_map(0x500000, 0x10000)
        mu.mem_write(0x10000, D[:0x1000])
        for x in secs: mu.mem_write(x['va'], D[x['ra']:x['ra'] + x['rs']])
        s.T = 0
        # task 046: hk runs in Python only at a stub address or at MOV from / to CR0, CLI, STI in the mod (uc_native: tested in C)
        s.hkf = uc_native.code_filter(mu, s.hk, rules=[(0x3B5000, 0x3F1000, 0, b'\x0f\x20', None), (0x3B5000, 0x3F1000, 0, b'\x0f\x22', None),
                                                        (0x3B5000, 0x3F1000, 0, b'\xfa', b'\xfe')])
        s.stubs = uc_native.WatchDict().bind(s.hkf)
        mu.hook_add(UC_HOOK_INTR, s.intr)
    def virt_tsc(s, fns):
        # RDTSC inside these functions -> INT 0x80 (2 bytes) -> virtual clock
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32
        md = Cs(CS_ARCH_X86, CS_MODE_32)
        for f in fns:
            a = s.S[f]
            for i in md.disasm(bytes(s.mu.mem_read(a, 0x1000)), a):
                if i.mnemonic == 'rdtsc': s.mu.mem_write(i.address, b'\xcd\x80')
                if i.mnemonic == 'ret': break
    def intr(s, uc, n, ud):
        assert n == 0x80
        uc.reg_write(UC_X86_REG_EAX, s.T & 0xffffffff); uc.reg_write(UC_X86_REG_EDX, s.T >> 32)
        s.T += 50
    def hk(s, uc, addr, size, ud):
        if addr in s.stubs:
            sp = uc.reg_read(UC_X86_REG_ESP); fn = s.stubs[addr]
            if fn: fn()
            r = struct.unpack('<I', uc.mem_read(sp, 4))[0]
            uc.reg_write(UC_X86_REG_ESP, sp + 4); uc.reg_write(UC_X86_REG_EIP, r); return
        if 0x3B5000 <= addr < 0x3F1000:
            b = bytes(uc.mem_read(addr, 2))
            if b == b'\x0f\x20': uc.reg_write(UC_X86_REG_EAX, 0x8001003b); uc.reg_write(UC_X86_REG_EIP, addr + 3)
            elif b == b'\x0f\x22': uc.reg_write(UC_X86_REG_EIP, addr + 3)
            elif b[0] in (0xfa, 0xfb): uc.reg_write(UC_X86_REG_EIP, addr + 1)
    def w32(s, a, v): s.mu.mem_write(a, struct.pack('<I', v & 0xffffffff))
    def r32(s, a): return struct.unpack('<I', s.mu.mem_read(a, 4))[0]
    def w8(s, a, v): s.mu.mem_write(a, bytes([v]))
    def r8(s, a): return s.mu.mem_read(a, 1)[0]
    def r16(s, a): return struct.unpack('<H', s.mu.mem_read(a, 2))[0]
    def rf(s, a): return struct.unpack('<f', s.mu.mem_read(a, 4))[0]
    def call(s, fn):
        sp = 0x50F000 - 4; s.w32(sp, EMU_RET); s.mu.reg_write(UC_X86_REG_ESP, sp)
        s.mu.emu_start(fn, EMU_RET, count=50_000_000)
        assert s.mu.reg_read(UC_X86_REG_ESP) == 0x50F000, 'stack imbalance'

E = Emu(sys.argv[1], sys.argv[2]); S = E.S
E.call(S['apply_static_patches'])
E.virt_tsc(['vsync_apply', 'vbl_hook', 'thr_wrap'])
print('static mismatches', E.r32(S['static_patch_mismatches']))
fails = []
def check(name, ok, info=''):
    print('  %-58s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)

US = 1000
E.w32(S['g_tsc_per_us'], US)
DEV = 0x18F800
E.w32(S['g_boot_pp'] + 0x30, 1)
E.w32(S['g_cur_physH'], 720); E.w32(S['g_res_cur'], 3)
CNT, TGT, RATE = 0x1F8C80, 0x2E3660, 0x1F8C98
PER = 16683 * US

print('== vblank callback hook (0xBB4E0 -> vbl_hook)')
check('0xBB4E0 is a JMP to vbl_hook', E.mu.mem_read(0xBB4E0, 1)[0] == 0xE9 and
      0xBB4E5 + struct.unpack('<i', E.mu.mem_read(0xBB4E1, 4))[0] == S['vbl_hook'])
E.w32(CNT, 100); E.w32(0x1F8C84, 0); E.w8(0x276B3C, 0)      # no event signal (kernel call)
E.T = 5_000_000; E.call(0xBB4E0)
E.w8(0x276B3C, 0); E.T = 5_000_000 + PER; E.call(0xBB4E0)
check('counter still incremented by Halo', E.r32(CNT) == 102, E.r32(CNT))
check('period measured', abs(E.r32(S['g_vbl_per']) - PER) < 200, E.r32(S['g_vbl_per']))
check('beam limit ~14% of the period', abs(E.r32(S['g_vbl_lim']) - PER * 0.1406) < PER * 0.005, E.r32(S['g_vbl_lim']))
vt = E.r32(S['g_vbl_tsc'])

def frame(vs, late, beam_us=None, fps=1, h=720):
    E.w8(S['set_vsync'], vs); E.w8(S['set_fps'], fps)
    E.w32(S['g_cur_physH'], h)
    E.w32(CNT, 200); E.w32(TGT, 200 if late else 201)
    E.T = vt + (beam_us if beam_us is not None else 8000) * US
    n0 = E.r32(S['g_tear_cnt'])
    E.call(S['vsync_apply'])
    imm = E.r32(DEV + 0x2B64) == 0x80000000
    aa = E.r32(0x185544)
    assert (aa == 0x300) == imm, 'AA flip arg out of step'
    return imm, E.r32(S['g_tear_cnt']) - n0

print('== gov2 flip mode (VSYNC OFF 0 / ON 1 / SOFT 2 / ADAPTIVE 3)')
E.w8(S['g_unc_frame'], 0)
check('OFF -> immediate', frame(0, False)[0])
check('ON on time -> vblank', not frame(1, False)[0])
check('ON late -> vblank', not frame(1, True)[0])
check('ON late, beam at 1 ms -> vblank (no tear)', frame(1, True, 1000) == (False, 0))
check('SOFT late, beam at 1 ms -> immediate (+1 tear)', frame(2, True, 1000) == (True, 1))
check('SOFT late, beam at 3 ms -> vblank', frame(2, True, 3000) == (False, 0))
check('SOFT on time, beam at 1 ms -> vblank', frame(2, False, 1000) == (False, 0))
check('ADAPTIVE on time -> vblank', not frame(3, False)[0])
check('ADAPTIVE late -> immediate (+1 tear)', frame(3, True) == (True, 1))
check('1080I: OFF -> vblank (forced)', not frame(0, False, h=1080)[0])
check('1080I: ADAPTIVE late -> vblank (forced)', not frame(3, True, h=1080)[0])
check('1080I: SOFT late beam 1 ms -> vblank (forced)', not frame(2, True, 1000, h=1080)[0])
E.w32(S['g_cur_physH'], 720)

print('== BUG-034: loading screen / Bink movie frames always v-synced')
E.w8(S['g_loading_seen'], 1)
check('loading: OFF -> vblank', not frame(0, False)[0])
check('loading: ADAPTIVE late -> vblank, no tear', frame(3, True) == (False, 0))
check('loading: SOFT late beam 1 ms -> vblank, no tear', frame(2, True, 1000) == (False, 0))
frame(0, False, fps=1); check('loading: OFF not uncapped (rate 60)', E.r16(RATE) == 60 and E.r8(S['g_unc_frame']) == 0, E.r16(RATE))
E.w8(S['g_loading_seen'], 0)
E.w8(0x2E3190, 1); E.w32(0x2E3198, 0x123450)
check('Bink: OFF -> vblank', not frame(0, False)[0])
check('Bink: ADAPTIVE late -> vblank, no tear', frame(3, True) == (False, 0))
E.w32(0x2E3198, 0)
check('Bink flag without a handle: OFF -> immediate (game frame)', frame(0, False)[0])
E.w8(0x2E3190, 0)
check('no flags: OFF -> immediate again (no regression)', frame(0, False)[0])
E.w8(S['g_unc_frame'], 0)   # (the OFF frame above left an uncapped frame: never 'late')
check('no flags: ADAPTIVE late -> immediate (+1 tear)', frame(3, True) == (True, 1))
E.w8(S['g_unc_frame'], 0)

print('== rate word (Halo throttle for the next frame)')
frame(1, False, fps=0); check('30 FPS -> 0 (2 vblanks)', E.r16(RATE) == 0, E.r16(RATE))
frame(1, False, fps=1); check('60 FPS -> 60', E.r16(RATE) == 60, E.r16(RATE))
frame(3, False, fps=1); check('60 + ADAPTIVE -> 60, capped', E.r16(RATE) == 60 and E.r8(S['g_unc_frame']) == 0)
frame(2, False, fps=0); check('30 + SOFT -> 0, capped', E.r16(RATE) == 0 and E.r8(S['g_unc_frame']) == 0)
frame(0, False, fps=1); check('VSYNC OFF (60) -> -1, uncapped frame', E.r16(RATE) == 0xFFFF and E.r8(S['g_unc_frame']) == 1)
frame(0, False, fps=0); check('VSYNC OFF (30) -> -1, uncapped frame', E.r16(RATE) == 0xFFFF and E.r8(S['g_unc_frame']) == 1)
frame(0, False, fps=1, h=1080); check('VSYNC OFF at 1080I (vsync forced) -> 60, capped', E.r16(RATE) == 60 and E.r8(S['g_unc_frame']) == 0)
E.w32(S['g_res_cur'], 6)
frame(0, False, fps=1); check('VSYNC OFF in dynamic resolution -> 60', E.r16(RATE) == 60)
E.w32(S['g_res_cur'], 3)

check('154: AA/copy Present retains both front-rotation / queue patches',
      bytes(E.mu.mem_read(0x1853C3, 2)) == b'\x90\x90' and E.r8(0x185461) == 0xEB)
print('== task 154: every vsync mode keeps its flip policy without a cadence lock')
for vs in range(4):
    for fps in (0, 1):
        for beam, expected in ((1000, vs in (0, 2, 3)), (8000, vs in (0, 3))):
            # More than the old 16-frame history / 90-frame lock. Alternate late
            # and on-time frames after the late streak to verify no recovery wait.
            flips = []
            rates = []
            for i in range(128):
                late = i < 100 or bool(i & 1)
                E.w8(S['g_unc_frame'], 0)  # entering with a previously throttled frame
                imm, tears = frame(vs, late, beam, fps)
                flips.append(imm == (expected if late else vs == 0) and tears == int(late and vs != 0 and expected))
                rates.append(E.r16(RATE) == (0xffff if vs == 0 else 60 if fps else 0))
                # No EMA spin; SOFT's beam check is the only release clock read.
                assert E.T - (vt + beam * US) < 1000, 'unexpected Present-side wait'
            check('mode %d, target %d, beam %d: 128 frames, fixed rate and original flip policy' % (vs, 60 if fps else 30, beam),
                  all(flips) and all(rates))
check('cadence state and spin code removed', not any(k.startswith(('g_pace_', 'pace_dev_', 'g_pb_', 'g_unc_ema', 'g_unc_dev')) or k == 'pace_step' for k in S))

# thr_wrap: dt override
E.stubs[0xBB5D0] = None
def thr(dt_us, fixed=0, mode=0, b38=0, unc=1):
    E.w8(S['g_unc_frame'], unc); E.w32(0x2E3688, fixed); E.mu.mem_write(0x2E3684, struct.pack('<H', mode)); E.w8(0x2E3A38, b38)
    E.mu.mem_write(0x2E3680, struct.pack('<f', -1.0))
    E.T = E.r32(S['g_thr_tsc']) + dt_us * US
    E.call(S['thr_wrap']); return E.rf(0x2E3680)
check('CALL @0xBD801 -> thr_wrap', 0xBD806 + struct.unpack('<i', E.mu.mem_read(0xBD802, 4))[0] == S['thr_wrap'])
thr(1000)
v = thr(7000); check('uncapped dt 7 ms', abs(v - 0.007) < 1e-5, v)
v = thr(200000); check('uncapped dt 200 ms -> clamp 1/15', abs(v - 1 / 15) < 1e-4, v)
v = thr(200000, b38=1); check('uncapped dt 200 ms, 0x2E3A38 -> clamp 1/30', abs(v - 1 / 30) < 1e-4, v)
v = thr(200000, mode=1); check('uncapped dt 200 ms, 0x2E3684 != 0 -> 0.2', abs(v - 0.2) < 1e-4, v)
v = thr(7000, fixed=1); check('fixed-dt mode (0x2E3688): untouched', v == -1.0, v)
v = thr(7000, unc=0); check('capped frame: Halo dt untouched', v == -1.0, v)

print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
