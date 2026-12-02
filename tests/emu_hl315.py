#!/usr/bin/env python3
"""#315: the hot-loop region machinery (src/dev/hl315.c, the HL_* macros of src/helpers.h; telem / study builds only) run for real in the emulator.
hl_push / hl_pop / the Present hook (telem_net_tick -> hl_frame) are the shipped code; only the three instructions the emulator does not have are replaced by interrupts
(RDPMC -> INT 0x81, WRMSR -> INT 0x82; RDTSC is the harness's own virtual clock, 2 cycles per instruction + E.vt_base): virtual counters that are a fixed fraction of the clock, the MSR writes logged.
Checked: arming (hl_cmd 1: scope overhead measured, self test written, pair 0 programmed), exclusive time of nested regions (the child pauses the parent, call counts, the
counter deltas), the leaf accounting (hl_lcs: a gated leaf's cycles under its parent), a row per Present with the event pair rotating through all HL_NP pairs and the MSRs
following it, a scope still open at a Present (hl_bad), a too deep stack (hl_ovf), stop, disarm (EvtSel0 / 1 back to telem_pmc_init's values), and that tools/measure/hl315_lib.py
reads the block the firmware wrote (parse_block + analyse). No hardware. usage: emu_hl315.py build.xbe build.map"""
import os, re, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools')); sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools', 'measure'))
exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split('E = Emu(sys.argv[1]')[0])
import hl315_lib as L
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
for line in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', line)
    if m: S[m[1]] = int(m[2], 16)
fails = []
def check(name, ok, info=''):
    print('  %-100s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
if 'OCC_hl_buf' not in S:
    check('the build has the #315 regions (telem / study builds only)', False, 'no OCC_hl_buf'); print('FAILED'); sys.exit(1)
def rd(n): return E.r32(S['OCC_' + n])
def wr(n, v): E.w32(S['OCC_' + n], v)

# ---- the three instructions: patched to interrupts in the hl functions and the Present hook
from capstone import Cs, CS_ARCH_X86, CS_MODE_32
md = Cs(CS_ARCH_X86, CS_MODE_32)
nm = sorted((int(p[0], 16), p[2]) for p in (l.split() for l in open(os.path.splitext(sys.argv[2])[0] + '.nm')) if len(p) == 3)
def span(name):
    a = S['OCC_' + name]; nxt = min(x for x, _ in nm if x > a); return a, nxt
n_patched = 0
for fn in [f for f in ('hl_rdpmc', 'hl_push', 'hl_pop', 'hl_flush', 'dev_begin', 'dev_end', 'telem_net_tick') if 'OCC_' + f in S]:
    a, b = span(fn)
    for i in md.disasm(bytes(E.mu.mem_read(a, b - a)), a):
        code = {'rdpmc': b'\xcd\x81', 'wrmsr': b'\xcd\x82'}.get(i.mnemonic)
        if code: E.mu.mem_write(i.address, code); n_patched += 1
MSR = []
def now(): return E.vt_base + E.vt_cpi * E.vt_n
PM0 = lambda t: t * 3 // 100; PM1 = lambda t: t // 2           # virtual PMC0 / PMC1: events per cycle 0.03 / 0.5
def intr(uc, n, ud):
    if n == 0x81:
        v = (PM0 if uc.reg_read(UC_X86_REG_ECX) == 0 else PM1)(now()); uc.reg_write(UC_X86_REG_EAX, v & 0xFFFFFFFF); uc.reg_write(UC_X86_REG_EDX, v >> 32)
    elif n == 0x82: MSR.append((uc.reg_read(UC_X86_REG_ECX), uc.reg_read(UC_X86_REG_EAX)))
    else: raise AssertionError((n, hex(uc.reg_read(UC_X86_REG_EIP))))
E.mu.hook_add(UC_HOOK_INTR, intr)
check('rdpmc / wrmsr found and patched in hl_rdpmc, hl_push, hl_pop and the Present hook', n_patched >= 6, n_patched)

# ---- ExAllocatePool -> a 1 MB arena (the block is 0x%X bytes)
ARENA = 0x600000
try: E.mu.mem_map(ARENA, 0x100000)
except UcError: pass
allocs = []
def alloc(a):
    n = E.r32(E.mu.reg_read(UC_X86_REG_ESP) + 4); allocs.append(n); return ARENA if len(allocs) == 1 else 0
E.w32(0x1D66A0, EMU_STUB + 0xD020); E.stubs[EMU_STUB + 0xD020] = ('ExAllocatePool', 1, alloc)
def tick(): E.call(S['OCC_telem_net_tick'])
def push(i): E.call(S['OCC_hl_push'], args=(i,)); return E.mu.reg_read(UC_X86_REG_EAX)
def pop(): E.call(S['OCC_hl_pop'])
HLC = L.HL

print('== arm (hl_cmd 1)')
wr('hl_cmd', 1); tick()
check('hl_state 1, the block (%d words) allocated once' % L.WORDS, rd('hl_state') == 1 and allocs == [4 * L.WORDS] and rd('hl_buf') == ARENA, (rd('hl_state'), allocs))
check('pair 0 programmed: EvtSel1 then EvtSel0 (enable bit), selectors from hl_ev', MSR[-2:] == [(0x187, 0x00030000 | L.events()[0][1]), (0x186, 0x00430000 | L.events()[0][0])], MSR[-2:])
check('scope overhead measured: %d cycles per pair (4 reads of 50 cycles each side + bookkeeping), %d visible in the regions' % (rd('hl_calw'), rd('hl_calv')),
      rd('hl_calw') >= 200 and rd('hl_calv') > 0 and rd('hl_calv') <= rd('hl_calw'), (rd('hl_calw'), rd('hl_calv')))
st = [list(struct.unpack('<4I', E.mem(rd('hl_buf') + 4 * (L.ST0 + 4 * q), 16))) for q in range(L.NP)]
check('the event self test ran for every pair (workload A and B deltas written)', all(x[1] > 0 or x[3] > 0 for x in st), st[:2])
check('armed, not recording: hl_on 0 (the HL_SCOPE macros test it and never call hl_push)', rd('hl_on') == 0 and rd('hl_dep') == 0)

print('== record (hl_run 1)')
wr('hl_run', 1); tick()
check('recording: hl_on 1, the frame under way is dropped, pair 0', rd('hl_on') == 1 and rd('hl_rs') == 1 and rd('hl_nf') == 0)
tick()                                                         # the first full frame boundary: counters from here
A, B = L.CV['CV_RANGES'] + HLC['HL_CV0'], HLC['HL_TRIPRE']
t0 = now()
check('push A (a culler category): opened', push(A) == 1)
E.vt_base += 1000
check('push the gated leaf B inside A: opened', push(B) == 1)
E.vt_base += 300
pop(); E.vt_base += 200; pop()
dt = now() - t0
tick()                                                         # closes the row
rows, sums, pf, st2 = L.parse_block(E.mem(rd('hl_buf'), 4 * L.WORDS), rd('hl_nf'))
r = rows[0]; DEV = HLC['HL_DEV']
check('one row per Present (hl_nf 1), pair 0, the row\'s call counts n[A] = n[B] = 1', rd('hl_nf') == 1 and r['pair'] == 0 and r['n'][A] == 1 and r['n'][B] == 1 and sum(r['n']) - r['n'][DEV] == 2, (rd('hl_nf'), r['pair']))
check('EXCLUSIVE time: B (300 + its reads) and A (1000 + 200 + its reads) add up to the elapsed %d cycles minus the bookkeeping reads' % dt,
      300 <= r['c'][B] <= 700 and 1200 <= r['c'][A] <= 1900 and dt - 600 <= r['c'][A] + r['c'][B] <= dt, (r['c'][A], r['c'][B], dt))
s0 = sums[0]
check('the pair-0 sums carry the same cycles and the counter deltas (virtual PMC1 = cycles / 2, PMC0 = 3 %% of cycles)',
      s0[A]['c'] == r['c'][A] and s0[B]['c'] == r['c'][B] and abs(s0[A]['p1'] - s0[A]['c'] // 2) <= 80 and abs(s0[A]['p0'] - s0[A]['c'] * 3 // 100) <= 40 and pf[0] == 1, (s0[A], pf[:2]))
lcs = [list(struct.unpack('<%dI' % (L.NREG + 1), E.mem(S['OCC_hl_lcs'] + 4 * i * (L.NREG + 1), 4 * (L.NREG + 1)))) for i in range(8)]
check('the gated leaf TRIPRE (hl_lcs[0]) booked its exclusive cycles under its parent A', lcs[0][A] == r['c'][B] and sum(lcs[0]) == r['c'][B], (lcs[0][A], r['c'][B]))
check('the pair rotated: pair 1 programmed after the row', MSR[-2:] == [(0x187, 0x00030000 | L.events()[1][1]), (0x186, 0x00430000 | L.events()[1][0])] and rd('hl_pair') == 1, MSR[-2:])

print('== the dev ledger is its own region (dev_begin / dev_end)')
E.mu.mem_write(0x6F0000, bytes(32)); SC = 0x6F0000
push(A); E.vt_base += 500
E.call(S['OCC_dev_begin'], args=(SC,)); E.vt_base += 300; E.call(S['OCC_dev_end'], args=(SC,))
E.vt_base += 200; pop()
tick()
rows, sums, pf, _ = L.parse_block(E.mem(rd('hl_buf'), 4 * L.WORDS), rd('hl_nf')); r = rows[-1]
check('dev_begin opened HL_DEV (n 1 + the Present hook\'s own scope), dev_end closed it: the 300 cycles inside are the ledger\'s, the 700 outside are A\'s',
      r['n'][DEV] >= 1 and r['c'][DEV] >= 300 and 700 <= r['c'][A] <= 1300, (r['n'][DEV], r['c'][DEV], r['c'][A]))
check('the stack is empty again (every open was closed)', rd('hl_dep') == 0 and rd('hl_bad') == 0, (rd('hl_dep'), rd('hl_bad')))

print('== rotation, a scope open at a Present, a too deep stack')
push(A); E.vt_base += 400; tick()                                   # (hl_bad: the scope is still open at the Present)
check('a scope open at the Present (the Present hook\'s own dev scope is the one allowed): hl_bad 1, the stack reset', rd('hl_bad') == 1)
for i in range(L.NP - 2): tick()
check('after %d rows (HL_NP = %d) the pair is row count mod HL_NP (hl_pair %d)' % (rd('hl_nf'), L.NP, rd('hl_pair')), rd('hl_nf') >= L.NP and rd('hl_pair') == rd('hl_nf') % L.NP, rd('hl_pair'))
ok = [push(A) for _ in range(L.CONST['HL_DEP'] + 2)]
check('deeper than HL_DEP: the extra scopes are refused (return 0) and counted (hl_ovf)', ok.count(0) == 2 and rd('hl_ovf') == 2, (ok, rd('hl_ovf')))
for _ in range(L.CONST['HL_DEP']): pop()
pop()                                                          # (an extra pop on an empty stack is harmless)
tick()
rows, sums, pf, _ = L.parse_block(E.mem(rd('hl_buf'), 4 * L.WORDS), rd('hl_nf'))
check('rows keep coming: %d rows, pairs 0,1,2.. in order, frames per pair sum to the rows' % len(rows), [x['pair'] for x in rows[:4]] == [0, 1, 2, 3] and sum(pf) == len(rows), ([x['pair'] for x in rows], pf))
A_ = L.analyse(rows, sums, pf, lcs, 733.0)
check('lib.analyse reads the firmware block: region A has calls, ms and (from the INST pair) a CPI', A in A_['regions'] and A_['regions'][A]['ms_mean'] > 0, sorted(A_['regions'])[:5])

print('== stop, disarm')
wr('hl_run', 0); n0 = rd('hl_nf'); tick(); wr('hl_run', 0)
check('stop: hl_on 0, no more rows', rd('hl_on') == 0 and rd('hl_nf') == n0)
wr('hl_cmd', 2); tick()
check('hl_cmd 2: EvtSel1 / EvtSel0 back to telem_pmc_init\'s 0x30060 / 0x430024, hl_state 0', MSR[-2:] == [(0x187, 0x00030060), (0x186, 0x00430024)] and rd('hl_state') == 0, MSR[-2:])
print('FAILED' if fails else 'ALL OK')
sys.exit(bool(fails))
