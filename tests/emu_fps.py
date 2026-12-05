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
import pf_ids; pf_ids.legacy(S, sys.argv[2])   # (S5b #350: g_tear_cnt is the TEAR count of the profiling module)
E.call(S['apply_static_patches'])
E.virt_tsc(['vsync_apply', 'vbl_hook'])
print('static mismatches', E.r32(S['static_patch_mismatches']))
fails = []
def check(name, ok, info=''):
    print('  %-58s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)

US = 1000
E.w32(S['OCC_gov_tsc_us'], US)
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

print('== gov2 flip mode (VSYNC ON 0 / SOFT 1 / ADAPTIVE 2; no OFF, D-arch-77)')
check('ON on time -> vblank', not frame(0, False)[0])
check('ON late -> vblank', not frame(0, True)[0])
check('ON late, beam at 1 ms -> vblank (no tear)', frame(0, True, 1000) == (False, 0))
check('SOFT late, beam at 1 ms -> immediate (+1 tear)', frame(1, True, 1000) == (True, 1))
check('SOFT late, beam at 3 ms -> vblank', frame(1, True, 3000) == (False, 0))
check('SOFT on time, beam at 1 ms -> vblank', frame(1, False, 1000) == (False, 0))
check('ADAPTIVE on time -> vblank', not frame(2, False)[0])
check('ADAPTIVE late -> immediate (+1 tear)', frame(2, True) == (True, 1))
check('a stored value past the list (3, 255) plays as ON', not frame(3, True)[0] and not frame(255, True)[0])
check('1080I: ON -> vblank', not frame(0, False, h=1080)[0])
check('1080I: ADAPTIVE late -> vblank (forced)', not frame(2, True, h=1080)[0])
check('1080I: SOFT late beam 1 ms -> vblank (forced)', not frame(1, True, 1000, h=1080)[0])
E.w32(S['g_cur_physH'], 720)

print('== BUG-034: loading screen / Bink movie frames always v-synced')
E.w8(S['g_loading_seen'], 1)
check('loading: ON -> vblank', not frame(0, False)[0])
check('loading: ADAPTIVE late -> vblank, no tear', frame(2, True) == (False, 0))
check('loading: SOFT late beam 1 ms -> vblank, no tear', frame(1, True, 1000) == (False, 0))
frame(0, False, fps=1); check('loading: rate 60', E.r16(RATE) == 60, E.r16(RATE))
E.w8(S['g_loading_seen'], 0)
E.w8(0x2E3190, 1); E.w32(0x2E3198, 0x123450)
check('Bink: ON -> vblank', not frame(0, False)[0])
check('Bink: ADAPTIVE late -> vblank, no tear', frame(2, True) == (False, 0))
E.w32(0x2E3198, 0)
check('Bink flag without a handle: ADAPTIVE late -> immediate (game frame)', frame(2, True) == (True, 1))
E.w8(0x2E3190, 0)
check('no flags: ADAPTIVE late -> immediate (+1 tear)', frame(2, True) == (True, 1))

print('== rate word (Halo throttle for the next frame): always the 30 / 60 target, never -1 (no uncapped mode)')
frame(0, False, fps=0); check('30 FPS -> 0 (2 vblanks)', E.r16(RATE) == 0, E.r16(RATE))
frame(0, False, fps=1); check('60 FPS -> 60', E.r16(RATE) == 60, E.r16(RATE))
frame(2, False, fps=1); check('60 + ADAPTIVE -> 60', E.r16(RATE) == 60)
frame(1, False, fps=0); check('30 + SOFT -> 0', E.r16(RATE) == 0)
frame(0, False, fps=1, h=1080); check('1080I -> 60', E.r16(RATE) == 60)
E.w32(S['g_res_cur'], 6)
frame(0, False, fps=1); check('dynamic resolution -> 60', E.r16(RATE) == 60)
E.w32(S['g_res_cur'], 3)
check('the uncapped code is gone: no thr_wrap / g_unc_frame / s_st_unc symbol',
      not any(k in S for k in ('thr_wrap', 'g_unc_frame', 's_st_unc', 'st_tag_unc')))
check('CALL @0xBD801 is Halo\'s own dt (0xBB5D0, not patched)', 0xBD806 + struct.unpack('<i', E.mu.mem_read(0xBD802, 4))[0] == 0xBB5D0)

check('154: AA/copy Present retains both front-rotation / queue patches',
      bytes(E.mu.mem_read(0x1853C3, 2)) == b'\x90\x90' and E.r8(0x185461) == 0xEB)
print('== task 154: every vsync mode keeps its flip policy without a cadence lock')
for vs in range(3):
    for fps in (0, 1):
        for beam, expected in ((1000, vs in (1, 2)), (8000, vs == 2)):
            # More than the old 16-frame history / 90-frame lock. Alternate late
            # and on-time frames after the late streak to verify no recovery wait.
            flips = []
            rates = []
            for i in range(128):
                late = i < 100 or bool(i & 1)
                imm, tears = frame(vs, late, beam, fps)
                flips.append(imm == (expected if late else False) and tears == int(late and expected))
                rates.append(E.r16(RATE) == (60 if fps else 0))
                # No EMA spin; SOFT's beam check is the only release clock read.
                assert E.T - (vt + beam * US) < 1000, 'unexpected Present-side wait'
            check('mode %d, target %d, beam %d: 128 frames, fixed rate and original flip policy' % (vs, 60 if fps else 30, beam),
                  all(flips) and all(rates))
check('cadence state and spin code removed', not any(k.startswith(('g_pace_', 'pace_dev_', 'g_pb_', 'g_unc_ema', 'g_unc_dev')) or k == 'pace_step' for k in S))

print('== #288 / D-arch-77: the mod menu VSYNC list has no OFF (the image data, as shipped)')
u16s = lambda a: bytes(E.mu.mem_read(a, 40)).decode('utf-16le').split('\0')[0]
cstr = lambda a: bytes(E.mu.mem_read(a, 16)).split(b'\0')[0].decode()
NV = E.r32(S['list_vsync'])
check('list_vsync: 3 entries ON / SOFT / ADAPTIVE', NV == 3 and [u16s(E.r32(S['list_vsync'] + 4 + 4 * q)) for q in range(3)] == ['ON', 'SOFT', 'ADAPTIVE'])
check('help_vsync: one help line per entry, in step (no h_vs0 "uncapped" line)',
      [E.r32(S['help_vsync'] + 4 * q) for q in range(3)] == [S['h_vs1'], S['h_vs3'], S['h_vs2']] and 'h_vs0' not in S)
check('every VSYNC setting byte defaults to position 0 = ON', all(E.r8(S[k]) == 0 for k in ('set_vsync_menu', 'set_vsync_sp', 'set_vsync_mp')))
check('ini keys vsyn3_menu / vsyn3_sp / vsyn3_mp (an old vsync_* line is rewritten to them by fsx.c: tests/host/test_ini_vsync.py)',
      [cstr(S[k]) for k in ('k_vsync_menu', 'k_vsync_sp', 'k_vsync_mp')] == ['vsyn3_menu', 'vsyn3_sp', 'vsyn3_mp'])

print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
