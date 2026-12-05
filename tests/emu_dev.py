#!/usr/bin/env python3
"""Task 103: dev scopes, double-count protection, CPU emulation, release erasure.
The real CHECK frame entry runs; its scan is replaced with a known 2 ms cost.
No hardware, no wall-clock-dependent timing. Usage: emu_dev.py build.xbe build.map
"""
import os, sys, re
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split('E = Emu(sys.argv[1]')[0])
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
for line in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', line)
    if m: S[m[1]] = int(m[2], 16)
fails = []
def check(name, ok, info=''):
    print('  %-84s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
if 'dev_boot' not in S:
    check('release has no dev accumulator, helpers, scope slots, or dev stats string',
          not any(k.startswith(('OCC_dev_', 'dev_', 'gov_dev_', 'ld_dev_', 's_st_dev')) for k in S))
    print('FAILED' if fails else 'ALL OK'); sys.exit(bool(fails))

from capstone import Cs, CS_ARCH_X86, CS_MODE_32
E.T = 1000000000; TPU = 1000
md = Cs(CS_ARCH_X86, CS_MODE_32)
# Os can outline rdtsc32; O3 can put clock reads after an early return.
# Bound C scans by the next C symbol, so tail calls do not spill into another function.
clocks = ['OCC_dev_begin', 'OCC_dev_end', 'OCC_dev_clock', 'gov_tick', 'ld_vbl']
clocks += [f for f in ('OCC_rdtsc32', 'telem_burn_pt') if f in S]
for f in clocks:
    a = S[f]
    is_c = f.startswith('OCC_')
    limit = min((v for k,v in S.items() if k.startswith('OCC_') and v > a), default=a+0x1000) if is_c else a+0x1000
    for i in md.disasm(E.mem(a, limit-a), a):
        if i.mnemonic == 'rdtsc': E.mu.mem_write(i.address, b'\xcd\x80')
        if not is_c and i.mnemonic == 'ret' and i.address > a + 8: break

def intr(uc, n, _):
    assert n == 0x80
    uc.reg_write(UC_X86_REG_EAX, E.T & 0xffffffff)
    uc.reg_write(UC_X86_REG_EDX, E.T >> 32)
    E.T += 50
E.mu.hook_add(UC_HOOK_INTR, intr)
E.call(S['dev_boot']); E.w32(S['OCC_gov_tsc_us'], TPU)
# dev_frame converts with pf_to_us (pf_tsc_us), the one measured rate since #326/#327 (D-arch-94); before that it read g_tsc_per_us
E.w32(S['OCC_pf_tsc_us'], TPU)
D, W, P = S['OCC_dev_total'], S['g_wait_all'], S['g_pw_wait']
TOKEN, INNER = 0x80F00000, 0x80F00010

def begin(t=TOKEN): E.call(S['OCC_dev_begin'], args=(t,))
def end(t=TOKEN): E.call(S['OCC_dev_end'], args=(t,))
def delta(a, before): return (E.r32(a) - before) & 0xffffffff
# Section clock removes dev CPU, retaining ordinary CPU, GPU waits and burns.
def clock():
    E.call(S['OCC_dev_clock']); return E.mu.reg_read(UC_X86_REG_EAX)
for start in (1000000000, (1 << 32) - 1000000):
    E.T = start; c0 = clock(); begin(); E.T += 2000000; end()
    E.T += 6000000; E.w32(W, (E.r32(W) + 4000000) & 0xffffffff)
    dt = (clock() - c0) & 0xffffffff
    check('section clock: 8 ms wall - 2 ms dev = 6 ms (keeps 4 ms wait), start %d' % start,
          abs(dt - 6000000) < 300, dt)
# Nesting and pre-existing waits: 6 ms elapsed = 2 ms dev CPU + 4 ms GPU wait.
d0,w0,p0 = (E.r32(x) for x in (D,W,P)); begin()
E.T += 1000000; begin(INNER); E.T += 1000000; end(INNER)
E.T += 4000000; E.w32(W, (E.r32(W) + 4000000) & 0xffffffff); end()
check('nested dev scopes book 2 ms CPU once; GPU wait stays 4 ms', abs(delta(D,d0)-2000000) < 300 and abs(delta(W,w0)-6000000) < 300)
check('limiter telemetry receives the same dev exclusion as the burn/governor', delta(P,p0) == delta(D,d0))
# Underflow clamps and cumulative 32-bit TSC/wait wrap.
d0=E.r32(D); begin(); E.w32(W, (E.r32(W)+1000000)&0xffffffff); end()
check('waits greater than elapsed clamp dev CPU to zero', E.r32(D) == d0)
E.T = (1 << 32) - 500000; E.w32(W, 0xffffff00); E.w32(P, 0xffffff00); E.w32(D, 0xffffff00)
begin(); E.T += 1000000; end()
check('TSC and cumulative counters wrap using unsigned deltas', abs(delta(D,0xffffff00)-1000000) < 150 and E.r32(W)==E.r32(D)==E.r32(P))
E.call(S['OCC_dev_frame'])  # establish governor's independent baseline
for key in ('dev_sum_us','dev_n','dev_max_us'): E.w32(S['OCC_'+key], 0)
E.w32(D, (E.r32(D)+2000000)&0xffffffff); E.call(S['OCC_dev_frame'])
check('dev_frame publishes cycles and dev_overhead_us for stats/telemetry', E.r32(S['OCC_dev_last'])==2000000 and E.r32(S['OCC_dev_overhead_us'])==2000)
E.w32(D, (E.r32(D)+4000000)&0xffffffff); E.call(S['OCC_dev_frame'])
check('stats dev mean/max: samples 2000 and 4000 us -> mean 3000, max 4000',
      E.r32(S['OCC_dev_sum_us'])==6000 and E.r32(S['OCC_dev_n'])==2 and E.r32(S['OCC_dev_max_us'])==4000)


# Governor frame and busy time must each lose dev CPU exactly once.
E.call(S['OCC_dev_frame']); E.w32(S['gov_t'], (E.T-10000000)&0xffffffff)
E.w32(S['gov_wl'], E.r32(W)); E.w32(S['g_ovl_fr'], 2000000)
E.w32(D, (E.r32(D)+2000000)&0xffffffff); E.w32(W, (E.r32(W)+5000000)&0xffffffff)
seen=[]
def gov(_):
    sp=E.mu.reg_read(UC_X86_REG_ESP)
    seen.append((E.r32(sp+4), E.r32(sp+8))); return 0
E.stubs[S['OCC_gov_frame']] = ('capture governor inputs', 0, gov)
E.call(S['gov_tick'])
check('governor: 10 ms wall - 2 ms dev = 8 ms frame, minus 3 ms waits = 5 ms CPU',
      seen and abs(seen[-1][0]-8000)<2 and abs(seen[-1][1]-5000)<2, seen)
# A real wait interrupted by dev CPU: the wait hook must not count it again.
def wait(_):
    E.T += 5000000
    for x in (D,W,P): E.w32(x, (E.r32(x)+2000000)&0xffffffff)
    return 0
E.stubs[S['ld_vbl.o']] = ('5 ms wait including 2 ms dev DPC', 0, wait)
w0,p0=E.r32(W),E.r32(P); E.call(S['ld_vbl'])
check('wait interrupted by a dev DPC books 3 ms wait + 2 ms dev exactly once',
      abs(delta(W,w0)-5000000)<500 and abs(delta(P,p0)-5000000)<500, (delta(W,w0),delta(P,p0)))

if 'telem_burn' in S:
    E.mu.mem_write(S['g_tl_pmc_ok'], b'\0'); E.w32(S['g_slow_pm'], 1910)
    E.w32(S['OCC_gown_chk'], 2); E.w32(S['OCC_gown_fput'], 0x80F10000)
    E.w32(0x18F800, 0x80F10010)
    def scan(_): E.T += 2000000; return 0
    E.stubs[S['OCC_gown_scan']] = ('fake CHECK scan 2 ms', 0, scan)
    for mode in (0,1):
        for key in ('g_tl_burn','g_tl_pbusy','g_tl_busy'): E.w32(S[key], 0)
        E.w32(S['g_slow_mode'], mode)
        E.w32(S['g_tl_bp'], (E.T-6000000)&0xffffffff); E.w32(S['g_tl_bpw'], E.r32(W))
        # 6 ms real CPU + 2 ms dev CHECK work: burn must remain 5.46 ms.
        d0=E.r32(D); E.call(S['OCC_gown_frame']); dev=delta(D,d0)
        E.w32(S['OCC_gown_fput'], 0x80F10000)
        E.call(S['telem_burn_pt'], eax=0 if mode else 1)
        burn=E.r32(S['g_tl_burn'])
        check('cpu_slow 1910 mode %d: real CHECK scan excluded; burn=.91*(8-2) ms' % mode,
              abs(dev-2000000)<200 and abs(burn-5460000)<500, (dev,burn))
        pt = delta(D,d0) - dev                       # task 152: the burn point's own cost (entry -> exit minus the burn) is dev CPU too
        check('CPU busy record excludes CHECK; dev is independently visible (+ the burn point\'s own cost, < 300 cyc)',
              abs(E.r32(S['g_tl_busy'])-6000000)<500 and 0 < pt < 300, (E.r32(S['g_tl_busy']), pt))
print('FAILED' if fails else 'ALL OK'); sys.exit(bool(fails))
