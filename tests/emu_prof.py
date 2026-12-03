#!/usr/bin/env python3
"""Task 140: the stock-code sampling histogram in prof_isr (src/dev/prof.c; telem / study only).
The real prof_service (via telem_net_tick) installs the clock-vector hook on an emulated IDT and allocates the histogram; prof_isr is
then entered with synthetic interrupt frames (EIP / CS / EFLAGS on the stack, as the CPU pushes them ring 0 -> ring 0) and must put each
interrupted EIP in the right bucket: stock code (EIP - lo) >> sh, then cave / burn / kernel idle / kernel / other. Start / stop (prof_hon),
reset (req 6), reconfiguration limits (req 5), register transparency, uninstall (req 2) and the per-tick instruction cost are checked.
No hardware. usage: emu_prof.py build.xbe build.map"""
import os, re, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split('E = Emu(sys.argv[1]')[0])
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
for line in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', line)
    if m: S[m[1]] = int(m[2], 16)
fails = []
def check(name, ok, info=''):
    print('  %-92s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
if 'OCC_prof_hist' not in S:
    check('the build has the task-140 histogram (telem / study builds only)', False, 'no OCC_prof_hist'); print('FAILED'); sys.exit(1)

def rd(n): return E.r32(S['OCC_' + n])
def wr(n, v): E.w32(S['OCC_' + n], v)
HX = 5; CAVE, BURN, KIDLE, KERN, OTHER = range(HX)

# ExAllocatePool (fr_pool_alloc's import) -> a 1 MB arena; the IDT with a kernel-range clock handler at vector 0x30
ARENA = 0x600000
try: E.mu.mem_map(ARENA, 0x100000)
except UcError: pass
allocs = []
def alloc(a):
    n = E.r32(E.mu.reg_read(UC_X86_REG_ESP) + 4); allocs.append(n)
    return ARENA if len(allocs) == 1 else ARENA + 0x80000 if len(allocs) == 2 and alloc2[0] else 0     # (#315: the fine cave histogram is the second block)
alloc2 = [False]
E.w32(0x1D66A0, EMU_STUB + 0xD020); E.stubs[EMU_STUB + 0xD020] = ('ExAllocatePool', 1, alloc)
IDT = 0x6E0000; E.mu.mem_write(IDT, bytes(0x800))          # (the harness maps low memory)
E.mu.reg_write(UC_X86_REG_IDTR, (0, IDT, 0x7FF, 0))
ORIG = 0x80012340
E.mu.mem_write(IDT + 0x30 * 8, struct.pack('<HHHH', ORIG & 0xFFFF, 8, 0x8E00, ORIG >> 16))
E.mu.mem_write(ORIG, b'\xF4')                                   # (the 'original ISR': the run stops on reaching it)
def service(req):
    wr('prof_req', req); E.call(S['OCC_telem_net_tick'])
def gate():
    lo, sel, g, hi = struct.unpack('<HHHH', E.mem(IDT + 0x30 * 8, 8)); return hi << 16 | lo, sel, g

print('== task 140: install (req 5) - hook + histogram, no ring')
service(5)
nb_exp = (0x1D6620 - 0x11000 + 15) >> 4
h, sel, g = gate()
check('req 5: clock vector -> prof_isr (selector / gate kept), installed, prof_err 0', h == S['OCC_prof_isr'] and sel == 8 and g == 0x8E00 and rd('prof_installed') == 1 and rd('prof_err') == 0, hex(h))
check('histogram: stock code 0x11000..0x1D6620 at 16 B = %d buckets + %d extra, %.1f KB, one allocation' % (nb_exp, HX, 4.0 * (nb_exp + HX) / 1024),
      rd('prof_hist') == ARENA and rd('prof_nb') == nb_exp and rd('prof_hbytes') == 4 * (nb_exp + HX) and allocs == [4 * (nb_exp + HX)], (rd('prof_nb'), allocs))
check('... no ring allocated (prof_buf 0), stopped (prof_hon 0), count 0', rd('prof_buf') == 0 and rd('prof_hon') == 0 and rd('prof_hn') == 0)
check('... prof_orig = the kernel handler (uninstall / telem_kexec restore it)', rd('prof_orig') == ORIG)

# synthetic interrupt: the CPU pushed EFLAGS, CS, EIP on the interrupted stack; the ISR runs and jumps to the original handler
STK = 0x6D0F00
REGS = ((UC_X86_REG_EAX, 0x11111111), (UC_X86_REG_ECX, 0x22222222), (UC_X86_REG_EDX, 0x33333333), (UC_X86_REG_EBX, 0x44444444),
        (UC_X86_REG_ESI, 0x55555555), (UC_X86_REG_EDI, 0x66666666), (UC_X86_REG_EBP, 0x77777777))
icount = [0]
def _cnt(uc, a, n, u): icount[0] += 1
E.mu.hook_add(UC_HOOK_CODE, _cnt)
def tick(eip):
    E.w32(STK, eip); E.w32(STK + 4, 8); E.w32(STK + 8, 0x202)
    for r, v in REGS: E.mu.reg_write(r, v)
    E.mu.reg_write(UC_X86_REG_ESP, STK); icount[0] = 0
    E.mu.emu_start(S['OCC_prof_isr'], ORIG, count=100000)
    ok = E.mu.reg_read(UC_X86_REG_EIP) == ORIG and E.mu.reg_read(UC_X86_REG_ESP) == STK and all(E.mu.reg_read(r) == v for r, v in REGS)
    return ok, icount[0]
def hist():
    n = rd('prof_nb') + HX; return list(struct.unpack('<%dI' % n, E.mem(rd('prof_hist'), 4 * n)))
def nz(hv): return {i: c for i, c in enumerate(hv) if c}

print('== the sample path: interrupted EIP -> bucket')
t0 = rd('prof_ticks'); ok, n_off = tick(0x14A162)
check('stopped: the tick is counted, nothing recorded, registers / stack transparent, original ISR reached', ok and rd('prof_ticks') == t0 + 1 and rd('prof_hn') == 0 and not nz(hist()))
burn_lo = S.get('telem_burn_pt'); burn_hi = S.get('telem_frame_start')
check('the build has telem_burn_pt .. telem_frame_start (the burn range the job pokes)', burn_lo and burn_hi and burn_lo < burn_hi, (burn_lo, burn_hi))
wr('prof_blo', burn_lo); wr('prof_bspan', burn_hi - burn_lo)
wr('prof_hon', 1)
nb = rd('prof_nb')
cases = [  # EIP, expected bucket, why
    (0x14A162, (0x14A162 - 0x11000) >> 4, 'ai_update (stock .text)'),
    (0x14A16F, (0x14A162 - 0x11000) >> 4, 'same 16 B bucket'),
    (0x14A170, ((0x14A162 - 0x11000) >> 4) + 1, 'next bucket'),
    (0x11000, 0, 'first stock byte'),
    (0x1D661F, nb - 1, 'last stock byte (XPP end)'),
    (0x188000, (0x188000 - 0x11000) >> 4, 'D3D section (stock library code)'),
    (0x1D6620, nb + OTHER, '.rdata start = other'),
    (0x10FFF, nb + OTHER, 'below .text = other'),
    (0x2FC6AC, nb + OTHER, '.data = other'),
    (0x3B5000 + 0x100, nb + CAVE, 'our cave'),
    (burn_lo + 4, nb + BURN, 'slow-down burn (inside the cave, its own bucket)'),
    (burn_hi, nb + CAVE, 'just past the burn range = cave'),
    (0x8001E020, nb + KIDLE, 'kernel idle loop'),
    (0x80012345, nb + KERN, 'other kernel'),
    (0xFFFFFFF0, nb + KERN, 'top of the address space = kernel'),
]
exp = {}; allok = True; n_on = 0
for eip, b, why in cases:
    ok, n = tick(eip); n_on = max(n_on, n); allok &= ok
    exp[b] = exp.get(b, 0) + 1
    got = nz(hist())
    check('EIP 0x%08X -> bucket %s (%s)' % (eip, ('stock %d' % b) if b < nb else ('extra %d' % (b - nb)), why), ok and got == exp, '' if got == exp else ('got %s' % {k: v for k, v in got.items() if exp.get(k) != v}))
check('every sample: registers / stack transparent, the original ISR reached', allok)
check('prof_hn = the histogram sum = the samples taken', rd('prof_hn') == len(cases) == sum(hist()), rd('prof_hn'))
check('per-tick cost: on %d vs off %d instructions (+%d; stopped = 5 instructions of the histogram check)' % (n_on, n_off, n_on - n_off), n_on - n_off <= 30, (n_on, n_off))

print('== start / stop / reset')
wr('prof_hon', 0); snap = hist(); tick(0x14A162)
check('stop (prof_hon 0): no change', hist() == snap and rd('prof_hn') == len(cases))
wr('prof_hon', 1); tick(0x14A162)
check('start again: counts continue', hist()[(0x14A162 - 0x11000) >> 4] == snap[(0x14A162 - 0x11000) >> 4] + 1 and rd('prof_hn') == len(cases) + 1)
service(6)
check('reset (req 6) while on: zeroed, count 0, still on', not nz(hist()) and rd('prof_hn') == 0 and rd('prof_hon') == 1 and rd('prof_req') == 0)
tick(0x80012345)
check('... samples after the reset land', nz(hist()) == {nb + KERN: 1} and rd('prof_hn') == 1)
wr('prof_hon', 0); service(6)
check('reset while stopped: zeroed, stays stopped', not nz(hist()) and rd('prof_hon') == 0)

print('== reconfiguration (req 5 again) within the first allocation')
wr('prof_hsh', 5); wr('prof_hon', 1); service(5)
nb5 = (0x1D6620 - 0x11000 + 31) >> 5
check('prof_hsh 5: %d buckets (%.1f KB), the same block, stopped and zeroed, hook still ours' % (nb5, 4.0 * (nb5 + HX) / 1024),
      rd('prof_nb') == nb5 and rd('prof_hist') == ARENA and len(allocs) == 1 and rd('prof_hon') == 0 and rd('prof_err') == 0 and gate()[0] == S['OCC_prof_isr'])
wr('prof_hon', 1); tick(0x14A162); tick(0x8001E020)
check('... EIP >> 5 bucket, extras after the new count', nz(hist()) == {(0x14A162 - 0x11000) >> 5: 1, nb5 + KIDLE: 1}, nz(hist()))
wr('prof_hsh', 3); service(5)
check('prof_hsh 3 needs more than the first block -> prof_err 5, configuration kept', rd('prof_err') == 5 and rd('prof_nb') == nb5 and len(allocs) == 1)
wr('prof_err', 0); wr('prof_hsh', 13); service(5)
check('prof_hsh 13 -> prof_err 6 (bad shift)', rd('prof_err') == 6 and rd('prof_nb') == nb5)
wr('prof_err', 0); wr('prof_hsh', 4); service(5)
check('back to prof_hsh 4: fits the first block exactly', rd('prof_err') == 0 and rd('prof_nb') == nb_exp and len(allocs) == 1)

if 'OCC_prof_chist' in S:                                   # (only the H720_HL=1 build has the fine histogram)
    print('== #315: the fine cave histogram (prof_chist): one bucket per 1 << prof_csh bytes from prof_ccl')
    CCL, CN, CSH = 0x3C0000, 0x400, 3
    def chist(): return nz(struct.unpack('<%dI' % CN, E.mem(rd('prof_chist'), 4 * CN)))
    check('before it is configured nothing is allocated (prof_cn 0): the coarse cave bucket alone', rd('prof_chist') == 0 and len(allocs) == 1)
    wr('prof_ccl', CCL); wr('prof_cn', CN); wr('prof_csh', CSH); alloc2[0] = True; service(5)
    check('req 5 with prof_cn: the second block of 4 x prof_cn bytes, no error', rd('prof_err') == 0 and rd('prof_chist') == ARENA + 0x80000 and allocs[-1] == 4 * CN and len(allocs) == 2, (rd('prof_err'), allocs))
    wr('prof_hon', 1)
    cave = [CCL, CCL + 7, CCL + 8, CCL + (CN - 1) * 8 + 3, CCL + CN * 8, 0x3B5100, 0x3C0010]       # the 2nd + 3rd share buckets 0 / 1; the 5th is past the end; the 6th is in the cave below prof_ccl
    rs = [tick(e)[0] for e in cave]
    check('cave samples: every register / stack transparent', all(rs))
    check('... the fine bucket (EIP - prof_ccl) >> prof_csh: 0 x2, 1, 2 (the 0x3C0010), the last one; the two outside the range only in the coarse bucket',
          chist() == {0: 2, 1: 1, 2: 1, CN - 1: 1}, chist())
    check('... and the coarse cave bucket [nb + 0] still counts all %d of them' % len(cave), hist()[rd('prof_nb') + CAVE] == len(cave), hist()[rd('prof_nb') + CAVE])
    tick(0x14A162)
    check('a stock-code sample does not touch the fine histogram', sum(chist().values()) == 5)
    service(6)
    check('reset (req 6) zeroes the fine histogram too', not chist() and rd('prof_hn') == 0)
    wr('prof_csh', 1); wr('prof_err', 0); service(5)
    check('prof_csh 1 -> prof_err 6 (bad shift), nothing re-allocated', rd('prof_err') == 6 and len(allocs) == 2)
    wr('prof_csh', CSH); wr('prof_cn', CN * 2); wr('prof_err', 0); service(5)
    check('a bigger fine histogram than the first allocation -> prof_err 5', rd('prof_err') == 5 and len(allocs) == 2)
    wr('prof_cn', CN); wr('prof_err', 0); service(5); wr('prof_hon', 0)

print('== the ring path stays independent')
wr('prof_hon', 0); wr('prof_on', 1); i0 = rd('prof_idx'); ok, _ = tick(0x14A162)
check('prof_on 1 without a ring (histogram install): no write, no index change, transparent', ok and rd('prof_idx') == i0 and not nz(hist()))
wr('prof_on', 0)

print('== uninstall (req 2)')
wr('prof_hon', 1); service(2)
check('req 2: the kernel handler back, not installed, histogram stopped', gate()[0] == ORIG and rd('prof_installed') == 0 and rd('prof_hon') == 0)
E.mu.mem_write(IDT + 0x30 * 8, struct.pack('<HHHH', 0x1234, 8, 0x8E00, 0x0040))
service(5)
check('req 5 with a clock handler outside the kernel -> refused (prof_err 1), not installed', rd('prof_err') == 1 and rd('prof_installed') == 0)

print('== #184: the profiler on top of the dev watchdog (hg_isr owns the clock gate: IDT -> prof_isr -> hg_isr -> kernel handler)')
E.mu.mem_write(IDT + 0x30 * 8, struct.pack('<HHHH', ORIG & 0xFFFF, 8, 0x8E00, ORIG >> 16)); wr('prof_err', 0)
E.kx(1, 'x', 0)                                                          # (the PE export table kx_export reads) ...
E.w32(0x80012000 + 4 * (156 - 1), 0x80040F20 - 0x80010000); E.w32(0x80040F20, 1000)   # ... with KeTickCount (ms) as export 156
E.mu.mem_write(0x6D0100, b'boot_guard=0\nhang_s=10\n\0'); E.mu.mem_write(0x6D0200, b'tag\0')
E.call(S['OCC_hg_boot'], args=(0x6D0100, 0x6D0200, 0))   # the real boot path, guard off: arms the watchdog
HGI = S['OCC_hg_isr']
check('hg_boot armed it: the clock gate = hg_isr, hg_kern = the kernel handler', gate()[0] == HGI and rd('hg_kern') == ORIG and rd('hg_armed') == 1, hex(gate()[0]))
service(5)
check('req 5 with the watchdog on: accepted (prof_err 0), gate = prof_isr, prof_orig = hg_isr, installed', gate()[0] == S['OCC_prof_isr'] and rd('prof_orig') == HGI and rd('prof_installed') == 1 and rd('prof_err') == 0, (hex(gate()[0]), rd('prof_err')))
wr('prof_hon', 1)
h0 = rd('hg_ints'); ok, n_chain = tick(0x14A162)
check('a tick: the sample lands, hg_isr counted it, registers / stack transparent, the kernel handler reached (+%d instructions of hg_isr)' % (n_chain - n_on), ok and rd('hg_ints') == h0 + 1 and nz(hist()) == {(0x14A162 - 0x11000) >> 4: 1} and rd('prof_hn') == 1, (ok, rd('hg_ints') - h0, nz(hist())))
i0 = rd('hg_idle'); E.w32(0x80040F20, E.r32(0x80040F20) + 1000); ok, n_sec = tick(0x14A162)
check('the 1000 ms tick runs hg_sec through the chain (hg_idle +1) with every register transparent (%d instructions that tick)' % n_sec, ok and rd('hg_idle') == i0 + 1 and rd('hg_fired') == 0, (ok, rd('hg_idle') - i0))
service(2)
check('req 2: the gate back to hg_isr (what the profiler found), the watchdog stays armed', gate()[0] == HGI and rd('prof_installed') == 0 and rd('hg_armed') == 1)
E.call(S['OCC_hg_stop'])
check('hg_stop (telem_kexec / bg_launch): the kernel handler back', gate()[0] == ORIG and rd('hg_armed') == 0)
print('FAILED' if fails else 'ALL OK')
sys.exit(bool(fails))
