#!/usr/bin/env python3
"""emu_t0d.py - task 012 (gov12 stage T0d, src/dev/t0d.c): the telem-only measurement points, run on the build's own asm
thunks (t0d_rw at CALL 0x5DBC0 @0xBCCC9, gm_wb / gm_sky / gm_obj) and C module with a scripted TSC, slow-down burn
and NV2A timer, and stubbed D3D (0x181080 slot entry, 0x188680 MakeSpace, 0x188180 KickOff). Checks:
  - release: no T0d code, 0xBCCC9 stays stock; telem: the patch goes to t0d_rw and on to 0x5DBC0 with the stack intact;
  - probes off (t0d_on = 0): no counter, no push, no D3D call, no state change through every point and occ_publish;
  - slack: wall / native (minus burns) sums, minimum, histograms, last frame, first window only;
  - fence probe: slot 0x732 (a) / 0x733 (b) armed before ONE 2-dword reservation (GET_REPORT 0x17D0 to that entry),
    KickOff after; landed / late / spin / Present / never / skipped / uncollected; latency (gcal) and virtual
    readiness against the stock slack; the clock check; no probe (b) without a 3D first window;
  - consumer order: events per phase (b -> a, a -> obj, after obj), first occurrence only, last frame's order;
  - cumulative culled counts from occ_st; upside chunk / object / part / decal counters (direct and through
    occ_obj_rect); CPU-transform counters and one XYZRHW vertex with the design §4.2 depth encoding.
  - task 015 (T0d-2): per-probe joint statistics (headroom / pp_us / vblank phase / transitions / predictor),
    end-of-frame probes (slots 0x670.., A1 / C1 / C2, latency, skip), obj -> cull_ranges slack, the per-frame GPU / CPU
    block, the atomic snapshot, inert with every new probe off
usage: emu_t0d.py build.xbe build.map"""
import sys, struct, os, re
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
for _l in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
mu = E.mu; w = E.w32; r = E.r32
fails = []
def check(name, ok, info=''):
    print('  %-96s %s %s' % (name, 'OK' if ok else 'FAIL', info if not ok else ''))
    if not ok: fails.append(name)
    return ok

E.call(S['apply_static_patches'])
site = E.mem(0xBCCC9, 5); tgt = 0xBCCCE + struct.unpack('<i', site[1:])[0]
if 'OCC_t0d_pt_a' not in S:
    print('== release / no T0d in this build')
    check('no T0d symbols; CALL @0xBCCC9 still goes to 0x5DBC0 (stock)', site[0] == 0xE8 and tgt == 0x5DBC0 and
          not any(k.startswith('OCC_t0d') or k == 't0d_rw' for k in S), hex(tgt))
    check('task 147b: no culler v2 V0 code (no OCC_cv0* / cv_* symbols, no cv0_p0 point)',
          not any(k.startswith('OCC_cv0') or k.startswith('OCC_cv_') or k in ('cv0_p0',) for k in S))
    print('ALL OK' if not fails else 'FAILURES'); sys.exit(0)

CAVE = 0x3B5000
K = 1400                                              # TSC per us (g_tsc_per_us through tl_src)
w(S['OCC_pf_tsc_us'], K)                              # t0d_k() = pf_k() = pf_tsc_us since #327 d67e1e97 (the one time base; asm gov_step copies g_tsc_per_us into it, not run here): unset = k 1, every us field in cycles
w(S['OCC_gov_tsc_us'], K); w(S['OCC_tl_src'] + 32, S['OCC_gov_tsc_us']); w(S['OCC_tl_src'] + 36, S['g_wait_all'])   # tl_src.tsc_per_us / .wait_all
# ---- scripted TSC: every rdtsc in the cave returns CLK and advances it by STEP; ON_RD(v) runs at each read ----
# The scripted STEP models probe latency, not the new accounting clocks.
# Keep ledger reads observable to the clock-count check without advancing this
# artificial per-probe STEP; emu_dev verifies real ledger durations separately.
from capstone import Cs, CS_ARCH_X86, CS_MODE_32
ledger_clocks = set()
for fn in ('OCC_dev_begin', 'OCC_dev_end'):
    if fn not in S: continue
    for i in Cs(CS_ARCH_X86, CS_MODE_32).disasm(E.mem(S[fn], 0x400), S[fn]):
        if i.mnemonic == 'rdtsc': ledger_clocks.add(i.address)
        if i.mnemonic == 'ret': break
CLK = [10_000_000]; STEP = [0]; ON_RD = [None]
def rd_hook(uc, addr, size, ud):
    if bytes(uc.mem_read(addr, 2)) != b'\x0f\x31': return
    v = CLK[0]; CLK[0] += 0 if addr in ledger_clocks else STEP[0]
    if ON_RD[0]: ON_RD[0](v)
    uc.reg_write(UC_X86_REG_EAX, v & 0xFFFFFFFF); uc.reg_write(UC_X86_REG_EDX, v >> 32); uc.reg_write(UC_X86_REG_EIP, addr + 2)
mu.hook_add(UC_HOOK_CODE, rd_hook, begin=CAVE, end=CAVE + 0x90000)   # task 029: the largest cave (telem / study)
mu.mem_map(0xFD009000, 0x1000)                        # NV2A PTIMER
PT = 0xFD009400
def ptimer(v): w(PT, v)
# ---- D3D stubs ----
VISE, PUSHB = 0x80E20000, 0x80E30000
def vent(sl): return VISE + ((sl >> 8) & 0xF) * 0x1000 + (sl & 0xFF) * 16
d3d = []
def visentry(a):
    d3d.append(('vis', a[0])); e = vent(a[0]); w(e + 12, 0xFFFFFFFF); return e
def makespace(a):
    d3d.append(('ms', a[1])); return r(0x18F800)
E.stubs[0x181080] = ('VisEntry', 1, visentry)
E.stubs[0x188680] = ('MakeSpace', 2, makespace)
E.stubs[0x188180] = ('KickOff', 0, lambda a: d3d.append(('kick', r(0x18F800))) or 0)
E.stubs[0x5DBC0] = ('render_windows', 0, lambda a: d3d.append(('rw', r(mu.reg_read(UC_X86_REG_ESP) + 4), r(mu.reg_read(UC_X86_REG_ESP) + 24))) or 0)
for t in (0x800E0, 0x17FCC0, 0x5B760): E.stubs[t] = ('T%x' % t, 0, None)
E.stubs[S['telem_burn_pt']] = ('burn_pt', 0, None)    # (the slow-down burn itself: modelled through g_tl_burn)
w(0x18F800, PUSHB)
FH = [0, 0]                                           # occ_fhook stub: culler cycles, burn added
def fhook(a):
    CLK[0] += FH[0]; w(S['g_tl_burn'], r(S['g_tl_burn']) + FH[1]); d3d.append(('fhook',)); return 0
E.stubs[S['occ_fhook']] = ('occ_fhook', 0, fhook)
E.stubs[S['clr_fix']] = ('clr_fix', 0, None)
w(S['g_slow_pm'], 1870); w(S['g_gcal'], 1024); w(S['g_tl_burn'], 0)
mu.mem_write(S['g_gmark'], b'\0'); mu.mem_write(S['set_pstats'], b'\0')   # GPU phase markers off: every D3D call seen is T0d's
ST, NST = S['OCC_t0d_st'], 1102                      # (task 021: + the 12-word M block at 1090)
T_FRAMES, T_FRAMES_B, T_PRE_W, T_PRE_N, T_WB_W, T_FH_W, T_FH_N, T_SA_W, T_SA_N, T_SB_W, T_SB_N, T_SA_MIN, T_SB_MIN = range(13)
T_SA_HIST, T_SB_HIST, T_PA, T_PB, T_UP, T_CUM, T_XF, T_LAST = 13, 29, 45, 76, 107, 127, 145, 153
T_SDA, T_SDB, T_STK, T_UP2, T_CLK, T_COL = 161, 193, 225, 229, 235, 240
(P_ISSUED, P_SKIP, P_READY, P_SPUN, P_SPIN_US, P_LATE, P_LANDED, P_NEVER, P_UNCOLL, P_LAT_N, P_LAT_SUM, P_LAT_MAX,
 P_VREADY, P_VLATE, P_CLOCK, P_LAT_HIST) = range(16)
def st(i=None): v = struct.unpack('<%dI' % NST, E.mem(ST, 4 * NST)); return v if i is None else v[i]
def clear():
    mu.mem_write(ST, b'\0' * 4 * NST); mu.mem_write(S['OCC_t0d_cons'], b'\0' * 512)
def on(v):                                            # poke, then one frame end: a changed t0d_on clears every result (F2)
    w(S['OCC_t0d_on'], v); publish(); clear()
def win(index=0, mirror=0):
    mu.mem_write(0x2FC6C0, struct.pack('<hh', mirror, index))
def desc0(player=0, ovl=0):
    mu.mem_write(0x2E3A40, struct.pack('<hB', player, ovl))
def publish(): E.call(S['OCC_occ_publish'])
def burn_add(n): w(S['g_tl_burn'], r(S['g_tl_burn']) + n)
RWARGS = (0x2E3A40, 2, 0, 0, 0x11, 0x22)
def frame(pre=0, bpre=0, wbd=0, fh=0, bfh=0, sa=0, bsa=0, obj=True, b=True, before_obj=None, gpt=None, before_a=None, after_obj=None, post=False):
    """one frame: b (t0d_rw), wb, a (gm_sky: fhook stub = culler), fh, obj (gm_obj), occ_publish. gpt: PTIMER per point"""
    g = gpt or {}
    w(S['g_tl_burn'], 0)
    if b:
        ptimer(g.get('b', 0)); E.call(S['t0d_rw'], args=RWARGS)
    CLK[0] += pre - wbd; burn_add(bpre)
    ptimer(g.get('wb', 0)); E.call(S['gm_wb'])
    CLK[0] += wbd
    FH[0], FH[1] = fh, bfh
    if before_a: before_a()
    ptimer(g.get('a', 0)); E.call(S['gm_sky'])
    CLK[0] += sa; burn_add(bsa)
    if before_obj: before_obj()
    if obj:
        ptimer(g.get('obj', 0)); E.call(S['gm_obj'])
    if after_obj: after_obj()
    if post:                                          # task 015: gm_post (end-of-frame probe k 0), then right after Present (k 1)
        ptimer(g.get('post', 0)); E.call(S['gm_post']); ptimer(g.get('pres', 0)); E.call(S['t0d_pr'])
    if 'pub' in g: ptimer(g['pub'])
    publish()

check('t0d_margin_us default 100 (owner 10-26: 0.1 ms)', r(S['OCC_t0d_margin_us']) == 100)
win(); desc0()
# ======================================================================================================== patch / inert
print('== patch at 0xBCCC9, probes off = inert')
check('CALL @0xBCCC9 -> t0d_rw (telem patch)', site[0] == 0xE8 and tgt == S['t0d_rw'], hex(tgt))
w(S['OCC_t0d_on'], 0); clear(); del d3d[:]
snap = lambda: (E.mem(ST, 4 * NST), E.mem(S['OCC_t0d_cons'], 512), E.mem(S['OCC_t0d_seq'], 128), r(S['OCC_t0d_seqn']),
                E.mem(S['OCC_f_ph'], 4), E.mem(S['OCC_t0p_a'], 24), E.mem(S['OCC_t0p_b'], 24), r(0x18F800))
s0 = snap()
frame(pre=K * 300, wbd=K * 50, fh=K * 900, sa=K * 700)
E.call(S['OCC_occ_light'], args=(0, 0)); publish()
check('t0d_on = 0: no counter, no event, no probe state, Put unchanged through b / wb / a / fh / obj / publish', snap() == s0)
check('t0d_on = 0: no D3D call (only the stubbed targets), render_windows got its 6 args with the stack intact',
      [x for x in d3d if x[0] != 'fhook'] == [('rw', 0x2E3A40, 0x22)], d3d[:4])

# ======================================================================================================== slack
print('== slack: wall / native per point, first 3D window only')
on(1)
F1 = dict(pre=K * 400, bpre=K * 150, wbd=K * 60, fh=K * 1000, bfh=K * 300, sa=K * 800, bsa=K * 250)
F2 = dict(pre=K * 200, bpre=0, wbd=K * 30, fh=K * 500, bfh=0, sa=K * 100, bsa=K * 20)
frame(**F1); frame(**F2)
s = st()
exp = {T_FRAMES: 2, T_FRAMES_B: 2, T_PRE_W: 600, T_PRE_N: 250 + 200, T_WB_W: 90, T_FH_W: 1500, T_FH_N: 700 + 500,
       T_SA_W: 900, T_SA_N: 550 + 80, T_SB_W: 1200 + 300, T_SB_N: 800 + 280, T_SA_MIN: 80, T_SB_MIN: 280}
bad = {k: (s[k], v) for k, v in exp.items() if s[k] != v}
check('sums: b->a, wb->a, a->fh, slack (a) = fh->obj, slack (b) = b->a + fh->obj (wall, native = minus burn), minima', not bad, bad)
hb = [0] * 16; hb[550 // 128] += 1; hb[80 // 128] += 1
hbb = [0] * 16; hbb[800 // 128] += 1; hbb[280 // 128] += 1
check('native slack histograms (128 us bins)', list(s[T_SA_HIST:T_SA_HIST + 16]) == hb and list(s[T_SB_HIST:T_SB_HIST + 16]) == hbb)
check('last frame: pre 200, culler 500, slack a 80, slack b 280 (native us), tsc/us 1400',
      [s[T_LAST + i] for i in (0, 1, 2, 3, 7)] == [200, 500, 80, 280, 1400], [s[T_LAST + i] for i in (0, 1, 2, 3, 7)])
clear(); win(index=1); frame(**F1); win(mirror=1); frame(**F1); win()
check('not the first window (index 1, mirror pass): no slack frame', st(T_FRAMES) == 0)
frame(b=False, **F1)
check('frame without b: slack (a) counted, (b) not', st(T_FRAMES) == 1 and st(T_FRAMES_B) == 0 and st(T_SA_N) == 550)

# ======================================================================================================== fence probe
print('== fence probe: slots 0x732 (a) / 0x733 (b), one reservation each, landed / late / spin / never / skipped')
on(1 | 2 | 4); del d3d[:]
EA, EB = vent(0x732), vent(0x733)
def land(e, ts): mu.mem_write(e, struct.pack('<IIII', ts & 0xFFFFFFFF, 0, 0, 0))
put0 = r(0x18F800)
G = dict(b=1_000_000, a=1_400_000, obj=2_400_000, pub=4_000_000)
# frame 1: (a) lands 300 us after a (before obj): ready, virtually ready; (b) lands after obj, by Present: late -> landed
frame(gpt=G, before_obj=lambda: land(EA, G['a'] + 300_000), **F1)
pk = [r(put0 + 4 * i) for i in range(4)]
calls = [x for x in d3d if x[0] != 'fhook' and x[0] != 'rw']
check('frame 1 D3D order: (b) entry 0x733, MakeSpace(2), KickOff; then (a) entry 0x732, MakeSpace(2), KickOff',
      [c[:2] if c[0] != 'kick' else ('kick',) for c in calls] == [('vis', 0x733), ('ms', 2), ('kick',), ('vis', 0x732), ('ms', 2), ('kick',)], calls)
check('pushes: GET_REPORT 0x17D0 (1 dword) to each entry, type 1; Put advanced by exactly 4 dwords',
      pk == [0x000417D0, (EB & 0x2FFFFFF) | 0x1000000, 0x000417D0, (EA & 0x2FFFFFF) | 0x1000000] and r(0x18F800) == put0 + 16,
      [hex(x) for x in pk])
check('KickOff after each group was committed (Put at the kick = end of the group)',
      [c[1] for c in calls if c[0] == 'kick'] == [put0 + 8, put0 + 16])
land(EB, 0)                                            # ((b) never landed in that frame)
s = st()
a_ = s[T_PA:T_PA + 31]
check('(a): issued 1, ready at obj 1, latency 300 us (gcal 1024), virtually ready (300 <= 550 x 1.87)',
      (a_[P_ISSUED], a_[P_READY], a_[P_LATE], a_[P_LAT_N], a_[P_LAT_SUM], a_[P_VREADY], a_[P_CLOCK]) == (1, 1, 0, 1, 300, 1, 0),
      a_[:16])
# redo frame 1's (b) properly: land it between obj and Present
clear(); del d3d[:]
E.stubs[0x5B760] = ('T5b760', 0, lambda a: [land(EB, G['b'] + 1_900_000)] and 0)   # render_objects runs after the collection
frame(gpt=G, before_obj=lambda: land(EA, G['a'] + 100_000), **F1)
E.stubs[0x5B760] = ('T5b760', 0, None)
b_ = st()[T_PB:T_PB + 31]
vb = (250 + 550) * 1870 // 1000
check('(b): late at obj, landed by Present, latency 1900 us > stock slack (b) %d us -> virtually late, clock check 0' % vb,
      (b_[P_ISSUED], b_[P_READY], b_[P_LATE], b_[P_LANDED], b_[P_LAT_SUM], b_[P_VREADY], b_[P_VLATE], b_[P_CLOCK]) == (1, 0, 1, 1, 1900, 0, 1, 0),
      b_[:16])
check('latency histograms: (a) 100 us bin 0, (b) 1900 us bin 14', st(T_PA + P_LAT_HIST) == 1 and st(T_PB + P_LAT_HIST + 14) == 1)
check('last frame latency (a) 100, (b) 1900', (st(T_LAST + 4), st(T_LAST + 5)) == (100, 1900))
# frame: (a) never lands -> never; next frame (a) is skipped (not re-armed), (b) normal
clear(); del d3d[:]
frame(gpt=G, before_obj=lambda: land(EB, G['b'] + 50_000), **F1)
s = st()
check('(a) never landed: late + never + virtually late; (b) ready', (s[T_PA + P_LATE], s[T_PA + P_NEVER], s[T_PA + P_VLATE], s[T_PB + P_READY]) == (1, 1, 1, 1))
del d3d[:]
frame(gpt=G, before_obj=lambda: land(EB, G['b'] + 50_000), **F1)
s = st()
check('next frame: (a) skipped (its last report never landed: not re-armed, no D3D call for 0x732)',
      s[T_PA + P_SKIP] == 1 and s[T_PA + P_ISSUED] == 1 and ('vis', 0x732) not in [c[:2] for c in d3d])
land(EA, 0)
# spin budget: (a) lands during the spin (after 40 us of polling), (b) never within 30 us
clear(); del d3d[:]
w(S['OCC_t0d_spin_us'], 30)
def spin_rd(v):
    if v >= SPIN_LAND[0] and SPIN_LAND[0]: land(EA, G['obj'] + 20_000); SPIN_LAND[0] = 0
SPIN_LAND = [0]
def arm_spin():
    STEP[0] = K; SPIN_LAND[0] = CLK[0] + K * 12          # every rdtsc = 1 us later; (a) lands 12 us into the frame's obj
ON_RD[0] = spin_rd
frame(gpt=G, before_obj=arm_spin, **F1)
STEP[0] = 0; ON_RD[0] = None; w(S['OCC_t0d_spin_us'], 0)
s = st()
check('spin 30 us: (a) lands while spinning -> spun-ready, spin us > 0; (b) not within 30 us -> late',
      s[T_PA + P_SPUN] == 1 and 0 < s[T_PA + P_SPIN_US] <= 30 and s[T_PA + P_READY] == 0 and s[T_PB + P_LATE] == 1,
      (s[T_PA + P_SPUN], s[T_PA + P_SPIN_US], s[T_PB + P_LATE]))
land(EB, 0)
# clock check: a report read as landed at obj whose timestamp is after the timer read there
clear()
frame(gpt=G, before_obj=lambda: (land(EA, G['obj'] + 5000), land(EB, G['b'] + 1000)), **F1)
check('clock check: landed at obj but stamped after the timer read there -> counted (a), not (b)',
      st(T_PA + P_CLOCK) == 1 and st(T_PB + P_CLOCK) == 0)
# uncollected: no obj in the frame
clear(); frame(gpt=G, obj=False, **F1)
check('no collection point this frame: both uncollected', st(T_PA + P_UNCOLL) == 1 and st(T_PB + P_UNCOLL) == 1)
land(EA, 0); land(EB, 0)
# no 3D first window at b: no (b) probe
clear(); del d3d[:]; desc0(player=-1); frame(gpt=G, **F1); desc0(); land(EA, 0)
check('desc 0 without a player: no (b) probe (no entry 0x733)', st(T_PB + P_ISSUED) == 0 and ('vis', 0x733) not in [c[:2] for c in d3d])
clear(); del d3d[:]; desc0(ovl=1); frame(gpt=G, **F1); desc0(); land(EA, 0)
check('desc 0 overlay: no (b) probe', st(T_PB + P_ISSUED) == 0)
on(1); frame(**F1)   # (flush the probe state)

# ======================================================================================================== consumers
print('== consumer order and phases, cumulative culled counts')
on(1)
OST = S['OCC_occ_st']
def ost(i, v): w(OST + 4 * i, v)
w(S['g_tl_burn'], 0)
E.call(S['t0d_rw'], args=RWARGS)
E.call(S['OCC_occ_light'], args=(0, 0)); E.call(S['OCC_occ_light'], args=(0, 0))   # phase 1 (b -> a), twice
E.call(S['gm_wb']); FH[0] = FH[1] = 0; E.call(S['gm_sky'])
E.call(S['OCC_occ_sky_rects'], args=(0, 0))   # phase 2 (task 016: occ_shdbox, consumer 8, is gone)
E.call(S['gm_obj'])
E.call(S['OCC_occ_obj_rect'], args=(0, 0, 0)); E.call(S['OCC_occ_sub'], args=(0, 0)); E.call(S['OCC_occ_light'], args=(0, 0))
for i, v in ((12, 3), (8, 4000), (9, 1700), (4, 50), (5, 20), (25, 60), (26, 11), (42, 9), (43, 2), (48, 400), (49, 77),
             (41, 5), (21, 6), (58, 7), (65, 8), (63, 900), (70, 33)):
    ost(i, v)
publish()
cons = struct.unpack('<128I', E.mem(S['OCC_t0d_cons'], 512))
seq = [x for x in struct.unpack('<32I', E.mem(S['OCC_t0d_seq'], 128))[:r(S['OCC_t0d_seqn'])]]
want = {(1, 7): 1, (1, 24): 1, (1, 25): 1, (2, 26): 1, (2, 27): 1, (2, 6): 1, (3, 28): 1, (3, 10): 1, (3, 16): 1, (3, 7): 1}
got = {(i // 32, i % 32): v for i, v in enumerate(cons) if v}
check('frames per (phase, consumer): light in b->a and after obj, sky rects in a->obj, obj rect / sub after', got == want, got)
check('last frame order (id | phase << 8, first occurrence per phase)',
      seq == [24 | 256, 7 | 256, 25 | 256, 26 | 512, 27 | 512, 6 | 512, 28 | 768, 10 | 768, 16 | 768, 7 | 768], seq)
c = st()[T_CUM:T_CUM + 18]
check('cumulative culled counts = occ_st of the frame (windows, level tris, objects, parts, decals, particles, fx, shadows, ranges, chunks, skips)',
      list(c) == [1, 3, 4000, 1700, 50, 20, 60, 11, 9, 2, 400, 77, 5, 6, 7, 8, 900, 33], list(c))
publish()
check('a second frame (occ_st cleared by publish): frames 2, sums unchanged', st(T_CUM) == 2 and st(T_CUM + 2) == 4000)

# ======================================================================================================== upside
print('== M4 upside counters')
on(8)
E.call(S['OCC_t0d_chunk'], args=(1, 0, 8, K * 99, 8, 0))    # decided hidden by its box: not counted
E.call(S['OCC_t0d_chunk'], args=(0, 0, 8, K * 10, 8, 2))    # all hidden after 8 tests (2 of them frustum rejects)
E.call(S['OCC_t0d_chunk'], args=(0, 2, 6, K * 2, 8, 0))     # tested, 2 visible
E.call(S['OCC_t0d_chunk'], args=(0, 0, 0, K * 50, 8, 0))    # nothing tested (recently visible / degenerate)
E.call(S['OCC_t0d_chunk'], args=(0, 0, 3, K * 4, 3, 0))     # last partial group, all hidden
E.call(S['OCC_t0d_chunk'], args=(0, 0, 8, K * 6, 8, 8))     # all hidden, every test a frustum reject: reported apart
fr = r(OST + 4 * 38)
for kind, us, f0, hid in ((0, 5, fr - 1, 1), (0, 7, fr, 0), (1, 3, fr, 1), (2, 2, fr, 1)):
    CLK[0] += K * 100; E.call(S['OCC_t0d_test'], args=(kind, CLK[0] - K * us, f0, hid))
DAT = 0x80E40000; mu.mem_write(DAT, b'\0' * 0x100)          # occ_obj_rect -> obj_rect0 (radius 0: drawn) -> kind 0 tested
w(S['OCC_occ_valid'], 1); w(S['OCC_occ_vt_on'], 0); E.call(S['OCC_occ_obj_rect'], args=(DAT, 0, 0)); w(S['OCC_occ_valid'], 0)
publish()
u = st()[T_UP:T_UP + 20]
check('chunks: tested 4, all hidden 2 (not the frustum-only one), triangles 11, us in all-hidden 14, in all tested 22', list(u[:5]) == [3 + 1, 2, 11, 14, 22], list(u[:5]))
u2_ = st()[T_UP2:T_UP2 + 6]
check('frustum-only all-hidden chunk apart: 1, 6 us; frustum-hidden object 5 us apart (not in the hidden us)', list(u2_[:3]) == [1, 6, 5], list(u2_))
check('objects: tested 3 (2 direct + occ_obj_rect), hidden 1, by the frustum 1, us hidden (non-frustum) 0, us all 12',
      list(u[5:10]) == [3, 1, 1, 0, 12], list(u[5:10]))
check('parts: tested 1 hidden 1 us 3; decals: tested 1 hidden 1 us 2', list(u[10:15]) == [1, 1, 0, 3, 3] and list(u[15:20]) == [1, 1, 0, 2, 2],
      list(u[10:20]))
on(0); E.call(S['OCC_t0d_test'], args=(0, CLK[0], fr, 1))
w(S['OCC_occ_valid'], 1); E.call(S['OCC_occ_obj_rect'], args=(DAT, 0, 0)); w(S['OCC_occ_valid'], 0); publish()
check('t0d_on = 0: occ_obj_rect adds nothing (the direct t0d_test call is the only count)', st(T_UP + 5) == 1 and st(T_UP + 8) == 0)

# ======================================================================================================== transform
print('== CPU-transform cost of the occluder set (bit 4)')
on(16)
f4 = lambda *v: struct.pack('<4f', *v)
mu.mem_write(S['OCC_pv_c0'], f4(1, 0, 0, 0)); mu.mem_write(S['OCC_pv_c1'], f4(0, 1, 0, 0)); mu.mem_write(S['OCC_pv_c2'], f4(0, 0, 1, 0))
mu.mem_write(S['OCC_pv_t'], f4(0, 0, 0, 0)); QK = struct.unpack('<f', struct.pack('<f', 0.02 * 65535))[0]
mu.mem_write(S['OCC_pv_k'], f4(2, -3, 0, 0)); mu.mem_write(S['OCC_pv_kq'], f4(0, 0, QK, 0)); mu.mem_write(S['OCC_pv_o'], f4(128, 72, 0, 0))
IDX, VB, SCB = 0x80E50000, 0x80E60000, 0x80E80000
mu.mem_write(IDX, struct.pack('<6H', 5, 7, 6, 9, 5, 8) + struct.pack('<3H', 0, 1, 2))
for i in range(12): mu.mem_write(VB + 20 * i, struct.pack('<3f', 1.0 * i, 2.0, 4.0) + b'\xEE' * 8)
RNG = S['OCC_rng']
mu.mem_write(RNG, struct.pack('<7I', IDX, 2, VB, 20, 0, 0, 0) + struct.pack('<7I', IDX + 12, 1, VB, 20, 0, 0, 0))
w(S['OCC_nrng'], 2); mu.mem_write(S['OCC_t0d_ra'], b'\0\1')
w(S['OCC_occ_sctri'], SCB); SCV = SCB + 16384 * 6
for i in range(6): mu.mem_write(SCV + 12 * i, struct.pack('<3f', 0.0, 0.0, 2.0))
SC3 = S['OCC_sc'] + 52 * 3
mu.mem_write(SC3 + 40, struct.pack('<3I', 2, 1, 4))   # ntri 2, v0 1, nv 4
w(S['OCC_t0d_scn'], 1); mu.mem_write(S['OCC_t0d_sco'], b'\3')
w(S['OCC_occ_valid'], 1)
frame(**F2)
w(S['OCC_occ_valid'], 0)
x = st()[T_XF:T_XF + 8]
check('ranges 1 (alpha range skipped), triangles 2 + 2 scenery, indices 6, BSP vertices 5 (span 5..9), scenery vertices 4',
      list(x[:6]) == [1, 1, 4, 6, 5, 4], list(x[:6]))
xb = [struct.unpack('<4f', E.mem(S['OCC_t0d_xb'] + 16 * i, 16)) for i in range(9)]
v0 = xb[0]                                               # vertex 5 = (5, 2, 4): iz .25, sx 5*2*.25+128, sy -6*.25+72, q QK/4
q = QK / 4; z = 1.0 - (0.995 * q + 1.0) / 65535.0
ok = abs(v0[0] - 130.5) < 1e-3 and abs(v0[1] - 70.5) < 1e-3 and abs(v0[2] - z) < 1e-5 and abs(v0[3] - 0.25) < 1e-6
check('XYZRHW of vertex 5: (130.5, 70.5, 1 - (0.995 q + 1) / 65535, 1/w)', ok, v0)
check('scenery vertices follow the BSP span in the ring (5 BSP + 4 scenery; z = 2 -> rhw 0.5)', all(abs(xb[i][3] - 0.5) < 1e-6 for i in range(5, 9)), xb[5])


# ======================================================================================================== upside, wired
print('== M4 upside through the real env cull (occ_cull_early): 8-triangle groups, chunk boxes off')
on(8)
mu.mem_write(S['OCC_cP'], struct.pack('<3f', 0, 0, 0)); mu.mem_write(S['OCC_cF'], struct.pack('<3f', 0, 0, 1))
mu.mem_write(S['OCC_cU'], struct.pack('<3f', 0, 1, 0)); mu.mem_write(S['OCC_cR'], struct.pack('<3f', 1, 0, 0))
IBD, IB2, VB2, LOG, CB, RBC = 0x80E90000, 0x80EA0000, 0x80EB0000, 0x80EC0000, 0x80F00000, 0x80B00000
w(0x27FBB0, IBD); w(IBD + 4, IB2)
tris = [(3 * t, 3 * t + 1, 3 * t + 2) for t in range(16)]
mu.mem_write(IB2, b''.join(struct.pack('<3H', *t) for t in tris))
for t in range(16):                                    # group 0: wholly behind the camera; group 1: crosses the near plane
    zs = (-1.0, -1.0, -1.0) if t < 8 else (-1.0, 5.0, 5.0)
    for k, z in enumerate(zs): mu.mem_write(VB2 + 12 * (3 * t + k), struct.pack('<3f', 0.1 * t + k, 0.2 * k, z))
mu.mem_write(RBC, b'\0' * 0x70000)
w(S['OCC_occ_rbc'], RBC); w(S['OCC_occ_log'], LOG); w(S['OCC_occ_log_cap'], 1000); w(S['OCC_occ_cbuf'], CB)
w(S['OCC_occ_ch_on'], 0); w(S['OCC_occ_mism'], 0); w(S['OCC_occ_mism0'], 0); w(S['OCC_hiz_ok'], 0); w(S['OCC_occ_rec_on'], 0)
mu.mem_write(RNG, struct.pack('<7I', IB2, 16, VB2, 12, 0, 0, 0)); w(S['OCC_nrng'], 1)
w(S['OCC_occ_valid'], 1); E.call(S['OCC_occ_cull_early']); w(S['OCC_occ_valid'], 0)
u = st()[T_UP:T_UP + 5]
publish(); u2 = st()[T_UP:T_UP + 5]
check('occ_cull_early: 2 groups tested per triangle; the all-hidden one is all frustum rejects (behind): apart, not M4 upside',
      list(u[:3]) == [2, 0, 0] and list(u2[:3]) == [2, 0, 0] and st(T_UP2) == 1, (list(u), list(u2), st(T_UP2)))
on(0); mu.mem_write(IB2, b''.join(struct.pack('<3H', *t) for t in tris)); w(S['OCC_occ_log'], LOG)
w(S['OCC_occ_valid'], 1); E.call(S['OCC_occ_cull_early']); w(S['OCC_occ_valid'], 0); publish()
check('t0d_on = 0: the same cull adds nothing', st()[T_UP:T_UP + 5] == (0, 0, 0, 0, 0))
w(S['OCC_occ_ch_on'], 1); w(S['OCC_nrng'], 0); w(0x27FBB0, 0)


# ======================================================================================================== F1 margin / W
print('== F1: margin, (stock slack + W - latency) histogram, W in virtual readiness; busy-only stock estimate')
on(1 | 2); land(EA, 0); w(S['OCC_t0d_margin_us'], 150)
def fA(lat, **kw):
    frame(gpt=G, before_obj=lambda: land(EA, G['a'] + lat * 1000), **dict(F1, **kw))
fA(300)                                                # stock slack (a) 550 x 1.87 = 1028: d = 728 -> bin 27, ready
w(S['OCC_t0d_margin_us'], 800); fA(300); w(S['OCC_t0d_margin_us'], 150)   # the same frame with margin 800: late
s_ = st()
check('margin 150: ready; margin 800: virtually late; both frames in histogram bin (728 + 1024) / 64 = 27',
      (s_[T_PA + P_VREADY], s_[T_PA + P_VLATE], s_[T_SDA + 27]) == (1, 1, 2), (s_[T_PA + P_VREADY], s_[T_PA + P_VLATE], s_[T_SDA:T_SDA + 32]))
on(1 | 2); land(EA, 0); w(S['OCC_t0d_spin_us'], 300); wa0 = r(S['g_wait_all'])
E.stubs[0x5B760] = ('T5b760', 0, lambda a: [land(EA, G['a'] + 1_100_000)] and 0)   # lands after the collection (late)
def stepon(): STEP[0] = K * 10
frame(gpt=G, before_obj=stepon, **F1)
STEP[0] = 0; E.stubs[0x5B760] = ('T5b760', 0, None); w(S['OCC_t0d_spin_us'], 0)
s_ = st()
check('W 300 us: latency 1100 > slack 1028 - 150 but <= 1028 + 300 - 150 -> virtually ready only through W (d 228 -> bin 19)',
      (s_[T_PA + P_LATE], s_[T_PA + P_LANDED], s_[T_PA + P_VREADY], s_[T_SDA + 19]) == (1, 1, 1, 1), s_[T_PA:T_PA + 15])
check('the spin is added to g_wait_all (the slow-down sim does not burn it): +%d cycles' % (r(S['g_wait_all']) - wa0),
      r(S['g_wait_all']) - wa0 >= 300 * K)
on(1 | 2); land(EA, 0)
w(S['g_tl_burn'], 0); E.call(S['t0d_rw'], args=RWARGS); E.call(S['gm_wb']); E.call(S['gm_sky']); E.call(S['gm_obj']); publish()
check('never landed by Present -> histogram bin 0', st(T_SDA) == 1, st()[T_SDA:T_SDA + 4])
land(EA, 0); on(1)
wa = S['g_wait_all']
def waits(): w(wa, r(wa) + K * 100)                    # 100 us of waits between fh and obj
frame(before_obj=waits, **F1)
check('stock (a) = (550 - 100) x 1.87 + 100 = 941 us; waits 100 us', (st(T_STK), st(T_STK + 2)) == (941, 100), st()[T_STK:T_STK + 4])

# ======================================================================================================== F2 reset
print('== F2: reset (poke, or t0d_on changed) clears sums, minima, maxima, histograms, consumers')
on(1 | 16); frame(**F1); frame(**F2)
check('before: min slack (a) 80, consumers / transform maxima set', st(T_SA_MIN) == 80)
ovh = st(T_UP2 + 5)
w(S['OCC_t0d_reset'], 1); publish()
z = st(); cz = E.mem(S['OCC_t0d_cons'], 512)
check('t0d_reset 1: every result 0 (except the rdtsc overhead calibration), consumers 0, poke back to 0',
      all(v == 0 for i, v in enumerate(z) if i != T_UP2 + 5) and z[T_UP2 + 5] == ovh and cz == b'\0' * 512 and r(S['OCC_t0d_reset']) == 0)
frame(**F1)
check('next window: min slack (a) = 550 (not since boot), histogram 1 frame', st(T_SA_MIN) == 550 and sum(st()[T_SA_HIST:T_SA_HIST + 16]) == 1)
w(S['OCC_t0d_on'], 1); publish()
check('t0d_on changed: cleared at that frame end', st(T_FRAMES) == 0 and st(T_SA_MIN) == 0)
for i in (T_PA + P_LAT_MAX, T_PB + P_LAT_MAX, T_XF + 7, T_SA_MIN, T_SB_MIN): w(ST + 4 * i, 77)
w(S['OCC_t0d_reset'], 1); publish()
check('maxima (latency a / b, transform) and minima reset too', all(st(i) == 0 for i in (T_PA + P_LAT_MAX, T_PB + P_LAT_MAX, T_XF + 7, T_SA_MIN, T_SB_MIN)))

# ======================================================================================================== clock bound
print('== clock bound: drain report, then one at an idle GPU between two timer reads (slot 0x734)')
EC = vent(0x734); on(1); del d3d[:]
KICKS = []
def kick_land(a):
    KICKS.append(1); P = r(PT)
    if len(KICKS) == 1: land(EC, P - 999)              # the drain report
    else: land(EC, P + KS[0]); ptimer(P + 20)
    return 0
KS = [10]
E.stubs[0x188180] = ('KickOff', 0, kick_land); ptimer(5000)
w(S['OCC_t0d_clk_req'], 1); publish()
c = st()[T_CLK:T_CLK + 5]
check('inside: runs 1, inside 1, ts - g0 10, g1 - ts 10; two reports on 0x734; request cleared',
      list(c) == [1, 1, 10, 10, 0] and [x[1] for x in d3d if x[0] == 'vis'] == [0x734, 0x734] and r(S['OCC_t0d_clk_req']) == 0, list(c))
KICKS[:] = []; KS[0] = -30; w(S['OCC_t0d_clk_req'], 1); publish()
check('a stamp before the first timer read: run counted, not inside', list(st()[T_CLK:T_CLK + 2]) == [2, 1])
KICKS[:] = []; KS[0] = 50; w(S['OCC_t0d_clk_req'], 1); publish()
check('a stamp after the second timer read (+50, timer +20): run counted, not inside', list(st()[T_CLK:T_CLK + 2]) == [3, 1])
E.stubs[0x188180] = ('KickOff', 0, lambda a: 0); land(EC, 0)
def noland(a): mu.mem_write(EC + 12, struct.pack('<I', 0xFFFFFFFF)); return 0
E.stubs[0x188180] = ('KickOff', 0, noland); STEP[0] = K * 5000
w(S['OCC_t0d_clk_req'], 1); publish()
check('report never lands: timeout counted after 50 ms, no run', st(T_CLK + 4) == 1 and st(T_CLK) == 3)
del d3d[:]; w(S['OCC_t0d_clk_req'], 1); publish(); STEP[0] = 0
check('next request while that report is still in flight: not re-armed (no entry call), timeout counted',
      st(T_CLK + 4) == 2 and not [x for x in d3d if x[0] == 'vis'])
E.stubs[0x188180] = ('KickOff', 0, lambda a: d3d.append(('kick', r(0x18F800))) or 0); land(EC, 0)

# ======================================================================================================== slack (a) + 0x542F0
print('== owner (4): slack (a) also counting Halo\'s BSP surface collection 0x542F0 (TSC bracket in occ_fhook)')

fh_stub = E.stubs.pop(S['occ_fhook'])
E.stubs[0x542F0] = ('collect', 0, lambda a: CLK.__setitem__(0, CLK[0] + K * 200) or 0)
mu.mem_write(S['g_occ_on'], b'\1'); mu.mem_write(0x2D2B80, b'\0'); mu.mem_write(0x2FC6EC, b'\0')
w(S['OCC_t0d_on'], 1); w(S['OCC_t0d_col_cyc'], 0); E.call(S['occ_fhook'])
c1 = r(S['OCC_t0d_col_cyc'])
w(S['OCC_t0d_on'], 0); E.call(S['occ_fhook']); c0 = r(S['OCC_t0d_col_cyc'])
check('occ_fhook: TSC around CALL 0x542F0 summed in t0d_col_cyc (200 us); nothing with t0d_on = 0', c1 == K * 200 and c0 == c1, (c1, c0))
E.stubs[S['occ_fhook']] = fh_stub; del E.stubs[0x542F0]
def fh_col(a):
    w(S['OCC_t0d_col_cyc'], r(S['OCC_t0d_col_cyc']) + K * 200); return fhook(a)
E.stubs[S['occ_fhook']] = ('occ_fhook', 0, fh_col)
on(1 | 2); land(EA, 0); w(S['OCC_t0d_margin_us'], 100)
frame(gpt=G, before_obj=lambda: land(EA, G['a'] + 1_200_000), **F1)    # latency 1200 us
E.stubs[S['occ_fhook']] = fh_stub
c = st()[T_COL:T_COL + 26]
check('variant: frames 1, collection 200 us, slack (a)+col 750 native, stock 1028 + 374 = 1402, min 750, (b)+col 1496 + 374',
      list(c[:6]) == [1, 200, 750, 1402, 750, 1870], list(c[:6]))
check('latency 1200: conservative virtually late (1028 - 1200 < 100), with the collection ready (1402 - 1200 >= 100); hist bin 5',
      st(T_PA + P_VLATE) == 1 and st(T_PA + P_VREADY) == 0 and list(c[6:8]) == [1, 0] and c[10 + 5] == 1, (list(c[6:10]), st(T_PA + P_VLATE)))
land(EA, 0)

# ======================================================================================================== thunk context
print('== T0D_PT keeps every register, EFLAGS and XMM (bit 4 transform touches XMM)')
on(1 | 16)
mu.mem_write(RNG, struct.pack('<7I', IDX, 2, VB, 20, 0, 0, 0)); w(S['OCC_nrng'], 1); mu.mem_write(S['OCC_t0d_ra'], b'\0')
w(S['OCC_t0d_scn'], 0); w(S['OCC_occ_valid'], 1)
XM = [(0x1111111122222222 * (i + 1) ^ (0xA5 << (8 * i))) & ((1 << 128) - 1) | (i + 7) << 100 for i in range(8)]
GPR = dict(eax=0x0A0A0A0A, ebx=0x0B0B0B0B, ecx=0x0C0C0C0C, edx=0x0D0D0D0D, esi=0x51515151, edi=0xD1D1D1D1, ebp=0x0BADF00D)
FLG = 0x8D7 | 0x2                                      # CF PF AF ZF SF OF
seen = {}
CUR = ['']
def capture(name=None):
    def f(a):
        g = {k: mu.reg_read(getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_' + k.upper())) for k in GPR}
        if name is None:                               # gpu_mark: only the fh / obj points (EAX = the marker number by then)
            if CUR[0] not in ('fh', 'obj'): return GPR['eax']
            g.pop('eax')
        seen[name or CUR[0]] = (g, mu.reg_read(UC_X86_REG_EFLAGS) & 0x8D5,
                                [mu.reg_read(getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_XMM%d' % i)) for i in range(8)])
        return GPR['eax']
    return f
def ctx():
    for k, v in GPR.items(): mu.reg_write(getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_' + k.upper()), v)
    for i in range(8): mu.reg_write(getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_XMM%d' % i), XM[i])
    mu.reg_write(UC_X86_REG_EFLAGS, FLG)
# the instruction right after each T0D_PT: b -> JMP 0x5DBC0; wb -> CALL hy_rtt_begin; a -> CALL occ_fhook;
# fh / obj -> (push, push, jmp gm_common: pushfd ...) gpu_mark entry (flags untouched on the way)
save = {a_: E.stubs.get(a_) for a_ in (0x5DBC0, S['hy_rtt_begin'], S['occ_fhook'], S['gpu_mark'], S['clr_fix'])}
E.stubs[0x5DBC0] = ('rw', 0, capture('b')); E.stubs[S['hy_rtt_begin']] = ('hy', 0, capture('wb'))
E.stubs[S['occ_fhook']] = ('fh', 0, capture('a')); E.stubs[S['gpu_mark']] = ('gm', 0, capture())
E.stubs[S['clr_fix']] = ('clr', 0, lambda a: ctx() or GPR['eax'])   # (fh: context set again right before its T0D_PT)
w(S['g_tl_burn'], 0)
for nm, fn in (('b', 't0d_rw'), ('wb', 'gm_wb'), ('fh', 'gm_sky'), ('obj', 'gm_obj')):
    CUR[0] = nm; ctx(); E.call(S[fn], args=RWARGS if nm == 'b' else ())
x0 = st(T_XF)
publish(); w(S['OCC_occ_valid'], 0)
for a_, v in save.items():
    if v is None: E.stubs.pop(a_, None)
    else: E.stubs[a_] = v
bad = []
for nm in ('b', 'wb', 'a', 'fh', 'obj'):
    g = dict(GPR)
    if nm in ('fh', 'obj'): g.pop('eax')
    if seen.get(nm) != (g, FLG & 0x8D5, XM): bad.append(nm)
check('right after each point (b, wb, a, fh, obj; obj ran the SSE transform, %d frame): GPRs, EFLAGS, XMM0-7 unchanged' % x0,
      x0 == 1 and not bad and len(seen) == 5, (bad, [(k, seen[k][1]) for k in bad if k in seen], sorted(seen)))

# ======================================================================================================== R1 / overhead
print('== R1: reset and the on -> 0 change honoured while t0d_on = 0; rdtsc overhead subtracted from the upside')
on(1); frame(**F1)
w(S['OCC_t0d_on'], 0); publish()
check('t0d_on 1 -> 0: results cleared at that frame end (step 5 reads zeros)', st(T_FRAMES) == 0 and st(T_SA_MIN) == 0)
w(ST + 4 * T_SA_MIN, 55); w(S['OCC_t0d_reset'], 1); publish()
check('t0d_reset 1 while t0d_on = 0: cleared, poke back to 0', st(T_SA_MIN) == 0 and r(S['OCC_t0d_reset']) == 0)
s0 = E.mem(ST, 4 * NST); publish()
check('t0d_on = 0 and no request: still nothing changes', E.mem(ST, 4 * NST) == s0)
on(8); ov0 = r(S['OCC_f_ovh']); w(S['OCC_f_ovh'], K)          # 1 us of rdtsc overhead per test
fr = r(OST + 4 * 38)
CLK[0] += K * 100; E.call(S['OCC_t0d_test'], args=(1, CLK[0] - K * 5, fr, 1))
E.call(S['OCC_t0d_chunk'], args=(0, 0, 4, K * 10, 8, 0))
publish(); w(S['OCC_f_ovh'], ov0)
check('overhead 1 us/test subtracted: part hidden 5 -> 4 us, chunk (4 tests) 10 -> 6 us',
      (st(T_UP + 5 + 5 + 3), st(T_UP + 3)) == (4, 6), (st(T_UP + 13), st(T_UP + 3)))


# ======================================================================================================== task 015 (T0d-2)
print('== task 015: present_hook calls t0d_pr right after D3D_PRESENT (pp_gmark in between)')
_ph = E.mem(S['present_hook'], S['present_hook.x'] - S['present_hook'] + 5)
_calls = [S['present_hook'] + i + 5 + struct.unpack('<i', _ph[i + 1:i + 5])[0] for i in range(len(_ph) - 4) if _ph[i] == 0xE8]
_i = _calls.index(S['t0d_pr']) if S['t0d_pr'] in _calls else -1
check('present_hook: CALL D3D_PRESENT (0x185670), CALL pp_gmark, CALL t0d_pr in that order',
      _i >= 2 and _calls[_i - 1] == S['pp_gmark'] and _calls[_i - 2] == 0x185670, [hex(c) for c in _calls[:12]])

print('== task 015: inert with every new point off (gm_post, t0d_pr, obj -> cull_ranges, snapshot request)')
Q_HR, Q_RF, Q_TR, Q_PRED, Q_PPH, Q_PH, Q_PP_N, Q_PP_SUM, Q_PP_MAX, Q_NV, Q_NOEST, Q_PLAT_NA, Q_N = 0, 80, 90, 94, 158, 190, 222, 223, 224, 225, 226, 227, 228
T_X, T_QA, T_QB, T_EA, T_OC, T_G = 266, 266, 266 + 228, 266 + 456, 266 + 456 + 248, 266 + 456 + 248 + 21
(E_ISSUED, E_SKIP, E_A1_N, E_A1_RDY, E_C1_N, E_C1_RDY, E_C2_N, E_C2_RDY, E_NEVER, E_LAT_N, E_LAT_SUM, E_LAT_MAX) = range(12)
E_LAT_HIST, E_A1HR, E_N = 12, 44, 124
OC_N, OC_WALL, OC_NAT, OC_STOCK, OC_MIN, OC_HIST = range(6)
(G_FRAMES, G_VALID, G_BUSY, G_SPAN, G_PP, G_HY, G_PER_N, G_PER_US, G_CPU_N, G_CPU_STOCK, G_CPU_NAT, G_CPUB, G_GPUB, G_BAL) = range(14)
G_CAD, G_BUSY_HIST, G_CPU_HIST = 14, 19, 59
T_M, M_SZ = T_G + 99, 12                              # task 021 (gov12 M0): the meter cross-check block
check('layout: T_M = T_G + 99 = 1090, T_N = %d words = T_M + 12' % NST, T_M == 1090 and NST == T_M + M_SZ, (NST, T_M))
E.stubs[0x606B0] = ('T606b0', 0, None)                 # the target gm_post jumps on to (sun glow .. interface)
E.stubs[0x188180] = ('KickOff', 0, lambda a: d3d.append(('kick', r(0x18F800))) or 0)
E.stubs[0x188680] = ('MakeSpace', 2, makespace)
w(S['OCC_t0d_src'] + 0, S['g_vbl_tsc']); w(S['OCC_t0d_src'] + 4, S['g_vbl_per']); w(S['OCC_t0d_src'] + 8, S['g_tl_burn'])
w(S['OCC_t0d_src'] + 12, S['set_fps']); w(S['OCC_tl_src'] + 76, S['g_tl_busy_last'])
KP = K * 16667                                           # TSC per refresh (60 Hz)
w(S['g_vbl_per'], KP); mu.mem_write(S['set_fps'], b'\0')
for v_ in (0, 1 | 2 | 4 | 8 | 16):                       # off, and every bit but 32
    on(v_); del d3d[:]; s0 = snap(); E.call(S['gm_post']); E.call(S['t0d_pr'])
    check('t0d_on = 0x%x (bit 32 off): gm_post / t0d_pr add no D3D call, no push, no state' % v_,
          snap() == s0 and not [x for x in d3d if x[0] in ('vis', 'ms', 'kick')], d3d[:3])
on(0); w(S['OCC_t0d_snap_req'], 1); publish()
check('t0d_on = 0: a snapshot request is still served (all zero) and cleared', r(S['OCC_t0d_snap_req']) == 0)

save_pmc = E.stubs.get(S['telem_pmc_init']); E.stubs[S['telem_pmc_init']] = ('pmc', 0, None)
mu.mem_write(S['OCC_t0d_src'], b'\0' * 16); E.call(S['telem_boot'])
check('telem_boot hands src/dev/t0d.c the vblank time / period, the burn and set_fps',
      [r(S['OCC_t0d_src'] + 4 * i) for i in range(4)] == [S['g_vbl_tsc'], S['g_vbl_per'], S['g_tl_burn'], S['set_fps']],
      [hex(r(S['OCC_t0d_src'] + 4 * i)) for i in range(4)])
if save_pmc is None: E.stubs.pop(S['telem_pmc_init'])
else: E.stubs[S['telem_pmc_init']] = save_pmc
w(S['OCC_tl_src'] + 76, S['g_tl_busy_last']); w(S['OCC_tl_src'] + 32, S['OCC_gov_tsc_us']); w(S['OCC_tl_src'] + 36, S['g_wait_all'])
print('== task 015: per-probe joint statistics (headroom, pp_us, vblank phase, transitions, predictor)')
on(2); land(EA, 0); land(EB, 0)
def qframe(busy, lat, pp, phase, b_lat=None, **kw):
    def ba():
        w(S['OCC_gov_gpu_busy_last'], busy); w(S['OCC_gov_pp_us'], pp)
        w(S['g_vbl_tsc'], (CLK[0] - (KP // 16) * phase - KP // 32) & 0xFFFFFFFF)
    def bo():
        land(EA, G['a'] + lat * 1000)
        if b_lat is not None: land(EB, G['b'] + b_lat * 1000)
    frame(gpt=G, before_a=ba, before_obj=bo, **dict(F1, **kw))
qframe(12000, 300, 700, 8)        # headroom (2 x 16667 - 12000) = 21334 us -> bin 21; ready; first frame: no previous latency
qframe(12000, 300, 700, 0)        # previous latency 300 < 1000: predicted yes for every h <= 21
qframe(30000, 5000, 1100, 15)     # headroom 3334 -> bin 3; late (latency 5000 > slack 1028); previous 300: yes for h <= 3
qframe(30000, 300, 700, 4)        # ready after a late one; previous latency 5000: no
q = st()[T_QA:T_QA + Q_N]
R_, L_ = 0, 40
want_hr = [0] * 80; want_hr[R_ + 21] = 2; want_hr[R_ + 3] = 1; want_hr[L_ + 3] = 1
check('headroom joint (R / L x 1 ms bin): R: bin 21 x 2, bin 3 x 1; L: bin 3 x 1', list(q[Q_HR:Q_HR + 80]) == want_hr, [(i, v) for i, v in enumerate(q[:80]) if v])
check('retired refresh-count joint stays zero', list(q[Q_RF:Q_RF + 10]) == [0] * 10, list(q[Q_RF:Q_RF + 10]))
check('transitions R->R 1, R->L 1, L->R 1, L->L 0', list(q[Q_TR:Q_TR + 4]) == [1, 1, 1, 0], list(q[Q_TR:Q_TR + 4]))
want_p = []
for h in range(16):
    want_p += [1, 1 if h <= 3 else 0, 2, 0 if h <= 3 else 1]
check('predictor (previous latency < 1000, headroom >= h), h = 0..15: [yes&R, yes&L, no&R, no&L]', list(q[Q_PRED:Q_PRED + 64]) == want_p,
      [list(q[Q_PRED + 4 * h:Q_PRED + 4 * h + 4]) for h in (0, 3, 4)])
want_pp = [0] * 32; want_pp[5] = 3; want_pp[16 + 8] = 1
check('pp_us joint (128 us bins): 700 -> bin 5 x 3 (R), 1100 -> bin 8 (L); sum 3200, max 1100, n 4',
      list(q[Q_PPH:Q_PPH + 32]) == want_pp and (q[Q_PP_N], q[Q_PP_SUM], q[Q_PP_MAX]) == (4, 3200, 1100), (q[Q_PP_N], q[Q_PP_SUM], q[Q_PP_MAX]))
want_ph = [0] * 32; want_ph[8] = 1; want_ph[0] = 1; want_ph[4] = 1; want_ph[16 + 15] = 1
check('vblank phase at submit (1/16 refresh bins): 8, 0, 4 (R), 15 (L)', list(q[Q_PH:Q_PH + 32]) == want_ph, [(i, v) for i, v in enumerate(q[Q_PH:Q_PH + 32]) if v])
check('verdict frames 4, no estimate 0, first frame without a previous latency 1', (q[Q_NV], q[Q_NOEST], q[Q_PLAT_NA]) == (4, 0, 1), (q[Q_NV], q[Q_NOEST], q[Q_PLAT_NA]))
w(S['OCC_t0d_pred_lat_us'], 200); clear()
qframe(12000, 300, 700, 0); qframe(12000, 300, 700, 0)      # the previous latency 300 is not < 200 any more
q = st()[T_QA:T_QA + Q_N]
check('t0d_pred_lat_us honoured: with 200 us the 300 us previous latency predicts "no" (h = 0: yes 0, no&R 2)', list(q[Q_PRED:Q_PRED + 4]) == [0, 0, 2, 0], list(q[Q_PRED:Q_PRED + 4]))
w(S['OCC_t0d_pred_lat_us'], 1000); clear()
qframe(0, 300, 700, 0)                                          # gov_gpu_busy_last = 0: no estimate
q = st()[T_QA:T_QA + Q_N]
check('no GPU busy estimate: counted apart, not in the headroom joint or the predictor', (q[Q_NV], q[Q_NOEST]) == (1, 1) and not any(q[Q_HR:Q_HR + 80]) and not any(q[Q_PRED:Q_PRED + 64]))
on(2 | 4); land(EA, 0); land(EB, 0)
w(S['OCC_gov_gpu_busy_last'], 12000)                                 # (the (b) point is earlier in the frame than before_a)
qframe(12000, 300, 700, 0, b_lat=200)
qb = st()[T_QB:T_QB + Q_N]
check('probe (b) has its own block: its verdict in the headroom bin 21 (R), 1 verdict frame; (a) block separate',
      qb[Q_NV] == 1 and qb[Q_HR + 21] == 1 and st(T_QA + Q_NV) == 1, (qb[Q_NV], qb[Q_HR + 21], st(T_QA + Q_NV)))
on(2); land(EA, 0); land(EB, 0)
w(S['OCC_gov_gpu_busy_last'], 12000)
frame(gpt=G, **F1)                                                 # never landed (a): verdict late, latency 0xFFFFFFFF kept
land(EA, 0); w(S['OCC_t0d_snap_req'], 0)
frame(gpt=G, before_obj=lambda: land(EA, G['a'] + 300_000), **F1)  # next frame: previous latency unknown -> predictor "no"
q = st()[T_QA:T_QA + Q_N]
check('a probe that never landed: verdict L (bin of the late row), next frame has no previous latency (Q_PLAT_NA 2 of 2)',
      (q[Q_NV], q[Q_PLAT_NA], q[Q_TR + 2]) == (2, 2, 1), (q[Q_NV], q[Q_PLAT_NA], list(q[Q_TR:Q_TR + 4])))

print('== task 015: end-of-frame probes (bit 32): slots 0x670 + set * 2 + k, A1 / C1 / C2, latency, skip')
on(32); del d3d[:]
for sl in range(0x670, 0x676): land(vent(sl), 0)
def stamp(f, k, lat): return (10_000_000 + 1_000_000 * f + (0 if k == 0 else 500_000) + lat * 1000)
def ef(i, at_a=(), at_obj=()):
    """frame i with a, obj, gm_post (k 0) and Present (k 1): the reports (frame, k, latency us) land before (a) / obj"""
    def put(lst):
        for (f, k, lat) in lst: land(vent(0x670 + (f % 3) * 2 + k), stamp(f, k, lat))
    w(S['OCC_gov_gpu_busy_last'], 12000)
    frame(gpt=dict(a=5, obj=6, post=stamp(i, 0, 0), pres=stamp(i, 1, 0)), before_a=lambda: put(at_a), before_obj=lambda: put(at_obj), post=True, **F2)
ef(0)
ef(1, at_a=[(0, 0, 400)], at_obj=[(0, 1, 2500)])
ef(2, at_a=[(1, 1, 600)])
ef(3, at_a=[(2, 0, 900)])
ef(4, at_obj=[(3, 0, 1500)], at_a=[(3, 1, 100)])
slots = [x[1] for x in d3d if x[0] == 'vis']
check('registry slots: 0x670 + (frame mod 3) * 2 + k, k 0 at gm_post then k 1 after Present (frames 0..3, frame 4 skips set 1 k 0)',
      slots == [0x670, 0x671, 0x672, 0x673, 0x674, 0x675, 0x670, 0x671, 0x673], [hex(x) for x in slots])
e0, e1 = st()[T_EA:T_EA + E_N], st()[T_EA + E_N:T_EA + 2 * E_N]
check('probe k 0 (gm_post): issued 4, skipped 1 (frame 1\'s report never landed: not re-armed)', (e0[E_ISSUED], e0[E_SKIP]) == (4, 1), (e0[E_ISSUED], e0[E_SKIP]))
check('probe k 0: ready at (a) of the next frame 2 / 4, at its collection 3 / 4, two frames later 2 / 3, never 1',
      (e0[E_A1_N], e0[E_A1_RDY], e0[E_C1_N], e0[E_C1_RDY], e0[E_C2_N], e0[E_C2_RDY], e0[E_NEVER]) == (4, 2, 4, 3, 3, 2, 1),
      list(e0[2:9]))
check('probe k 1 (after Present): issued 5, skipped 0; (a) 2 / 4, collection 3 / 4, two frames later 2 / 3, never 1',
      (e1[E_ISSUED], e1[E_SKIP], e1[E_A1_N], e1[E_A1_RDY], e1[E_C1_N], e1[E_C1_RDY], e1[E_C2_N], e1[E_C2_RDY], e1[E_NEVER]) == (5, 0, 4, 2, 4, 3, 3, 2, 1),
      list(e1[:9]))
hist0 = [0] * 32; hist0[0] = 2; hist0[1] = 1
hist1 = [0] * 32; hist1[0] = 2; hist1[2] = 1
check('latency (report stamp - timer at submit, 1 ms bins), each probe once when first seen landed: k 0 400 / 900 / 1500 us, k 1 2500 / 600 / 100 us',
      (e0[E_LAT_N], e0[E_LAT_SUM], e0[E_LAT_MAX]) == (3, 2800, 1500) and (e1[E_LAT_N], e1[E_LAT_SUM], e1[E_LAT_MAX]) == (3, 3200, 2500)
      and list(e0[E_LAT_HIST:E_LAT_HIST + 32]) == hist0 and list(e1[E_LAT_HIST:E_LAT_HIST + 32]) == hist1,
      (list(e0[9:12]), list(e1[9:12])))
ah0 = [0] * 80; ah0[21] = 2; ah0[40 + 21] = 2
check('readiness at (a) of the next frame by the headroom at that (a) (bin 21): k 0 ready 2 / late 2',
      list(e0[E_A1HR:E_A1HR + 80]) == ah0, [(i, v) for i, v in enumerate(e0[E_A1HR:E_A1HR + 80]) if v])
for sl in range(0x670, 0x676): land(vent(sl), 0)
clear(); del d3d[:]
win(index=1); ef(5); win()
check('not the first 3D window (index 1): no end-of-frame probe at gm_post or after Present (no entry call)', not [x for x in d3d if x[0] == 'vis'], d3d[:3])
for sl in range(0x670, 0x676): land(vent(sl), 0)
on(1 | 2 | 32); on(32); del d3d[:]
frame(**F2)                                                   # no gm_post / Present in this frame (post=False): nothing armed
check('bit 32 without gm_post / Present points in the frame: no end-of-frame report armed', not [x for x in d3d if x[0] == 'vis'], d3d[:3])

print('== task 015: slack from the collection to the first occ_cull_ranges (bit 0 events)')
on(1)
def ocf(wall_us, burn_us, wait_us, calls=1):
    def ao():
        CLK[0] += K * wall_us; burn_add(K * burn_us); w(wa, r(wa) + K * wait_us)
        for _ in range(calls): E.call(S['OCC_occ_cull_ranges'])
    frame(after_obj=ao, **F2)
ocf(300, 100, 50, calls=2)                                    # (a second call in the same frame is not another sample)
ocf(100, 0, 0)
frame(**F2)                                                   # a frame without cull_ranges: not counted
o = st()[T_OC:T_OC + 21]
check('obj -> first cull_ranges: 2 frames; wall 300 + 100, native 200 + 100, stock (200 - 50) x 1.87 + 50 + 100 x 1.87 = 517; min 100',
      (o[OC_N], o[OC_WALL], o[OC_NAT], o[OC_STOCK], o[OC_MIN]) == (2, 400, 300, 517, 100), list(o[:5]))
check('native histogram (128 us bins): 100 -> bin 0, 200 -> bin 1', (o[OC_HIST], o[OC_HIST + 1], sum(o[OC_HIST:OC_HIST + 16])) == (1, 1, 2), list(o[OC_HIST:OC_HIST + 3]))

on(2); land(EA, 0); land(EB, 0); clear(); mu.mem_write(S['set_fps'], b'\1')
qframe(12000, 300, 700, 0)
q60 = st()[T_QA:T_QA + Q_N]
check('154: FRAME RATE 60 headroom uses one refresh (16667 - 12000 -> bin 4)', q60[Q_HR + 4] == 1)
mu.mem_write(S['set_fps'], b'\0'); clear()
print('== task 015: per published frame GPU / CPU block (owner decision 1), class counts')
on(1 | 2)
def gf(busy, span, pp, hy, cpu_busy, cpu_burn, gap):
    w(S['OCC_gov_gpu_busy_last'], busy); w(S['OCC_gov_gpu_span_last'], span); w(S['OCC_gov_pp_us'], pp); w(S['OCC_gov_hy_us'], hy)
    mu.mem_write(S['g_tl_busy_last'], struct.pack('<4I', K * cpu_busy, K * cpu_burn, 0, 0))
    CLK[0] += K * gap; frame(**F2)
gf(20000, 25000, 900, 100, 10000, 8700, 33000)
gf(20000, 24000, 1100, 0, 13000, 12000, 33000)
gf(30000, 36000, 500, 0, 6000, 9000, 50000)
g = st()[T_G:T_G + 99]
check('frames 3, valid 3; GPU busy 70000, span 85000, pp 2500, upscale 100 us; CPU (busy + burn) 58700, native 29000',
      (g[G_FRAMES], g[G_VALID], g[G_BUSY], g[G_SPAN], g[G_PP], g[G_HY], g[G_CPU_N], g[G_CPU_STOCK], g[G_CPU_NAT]) == (3, 3, 70000, 85000, 2500, 100, 3, 58700, 29000),
      list(g[:11]))
check('class (10% band): CPU-bound 1 (25.0 vs 20.0 ms), GPU-bound 1 (15.0 vs 30.0), balanced 1 (18.7 vs 20.0)', (g[G_CPUB], g[G_GPUB], g[G_BAL]) == (1, 1, 1), list(g[11:14]))
check('frame period from the publish times: 2 samples (the first frame has no previous), 33800 + 50800 us', (g[G_PER_N], g[G_PER_US]) == (2, 84600), (g[G_PER_N], g[G_PER_US]))
check('retired cadence slots stay zero', list(g[G_CAD:G_CAD + 5]) == [0] * 5, list(g[G_CAD:G_CAD + 5]))
hb = [0] * 40; hb[20] = 2; hb[30] = 1
hc = [0] * 40; hc[18] = 1; hc[25] = 1; hc[15] = 1
check('1 ms histograms: GPU busy 20 x 2, 30; CPU 18, 25, 15', list(g[G_BUSY_HIST:G_BUSY_HIST + 40]) == hb and list(g[G_CPU_HIST:G_CPU_HIST + 40]) == hc)
gf(0, 0, 0, 0, 10000, 5000, 33000)
g = st()[T_G:T_G + 99]
check('no GPU busy estimate: the frame counts for the CPU, not for the GPU sums / classes', (g[G_FRAMES], g[G_VALID], g[G_BUSY], g[G_CPU_N], g[G_CPUB] + g[G_GPUB] + g[G_BAL]) == (4, 3, 70000, 4, 3))
gf(20000, 20000, 0, 0, 10500, 10500, 33000)                 # CPU 21.0 vs GPU 20.0 ms: inside the 10% band
g2 = st()[T_G:T_G + 99]
check('class band: CPU 5% above the GPU is balanced, not CPU-bound', (g2[G_CPUB] - g[G_CPUB], g2[G_GPUB] - g[G_GPUB], g2[G_BAL] - g[G_BAL]) == (0, 0, 1),
      (g2[G_CPUB], g2[G_GPUB], g2[G_BAL]))

print('== task 015: atomic snapshot (t0d_snap_req)')
w(S['OCC_t0d_snap_req'], 1); frame(**F2)
a_ = E.mem(ST, 4 * NST); b_ = E.mem(S['OCC_t0d_snap'], 4 * NST)
check('snapshot = every result at that frame end (st, consumers, last order); request cleared',
      a_ == b_ and E.mem(S['OCC_t0d_snap_cons'], 512) == E.mem(S['OCC_t0d_cons'], 512) and E.mem(S['OCC_t0d_snap_seq'], 128) == E.mem(S['OCC_t0d_seq'], 128)
      and r(S['OCC_t0d_snap_seqn']) == r(S['OCC_t0d_seqn']) and r(S['OCC_t0d_snap_req']) == 0 and struct.unpack('<I', b_[4 * T_G:4 * T_G + 4])[0] == 6)
frame(**F2)
check('the live counters move on, the snapshot stays (frames 7 vs 6)', st(T_G) == 7 and struct.unpack('<I', E.mem(S['OCC_t0d_snap'], 4 * NST)[4 * T_G:4 * T_G + 4])[0] == 6)
w(S['OCC_t0d_reset'], 1); w(S['OCC_t0d_snap_req'], 1); publish()
check('snapshot and reset in one frame end: the snapshot keeps the frames, the live counters are cleared',
      struct.unpack('<I', E.mem(S['OCC_t0d_snap'], 4 * NST)[4 * T_G:4 * T_G + 4])[0] == 8 and st(T_G) == 0)

print('== task 021 (gov12 M0): culler meter vs spans (t0d_on bit 64, T_M block)')
(M_FRAMES, M_RUN, M_MTR, M_GOV, M_FH, M_CL, M_PUB, M_IN, M_MAX, M_OFF, M_COL) = range(11)
OSTF = lambda n: S['OCC_occ_st'] + S['OCC_ovf_' + n] - S['OCC_occ_last']   # occ_st.<field>
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pf_ids import qid
PFL = S['OCC_pf_cull_last_cyc']; PFR = S['OCC_pf_cyc'] + 4 * qid(S, 'CULL_RAS')   # the latches pf_frame sets (cv0 / t0d read them at occ_publish, after the frame close)
PFC = S['OCC_pf_cyc'] + 4 * qid(S, 'CULL'); PFU = S['OCC_pf_us'] + 4 * qid(S, 'CULL')   # #339 S2: the culler meter is pf_cyc[CULL] (cycles of the frame), pf_us[CULL] (the last frame's us)
w(S['OCC_tl_src'] + 12, S['g_occ_on'])                # tl_src.occ_on (telem_boot sets it on HW)
STEP[0] = 0; ON_RD[0] = None
on(64); mu.mem_write(S['g_occ_on'], b'\2'); w(PFU, 1234)
w(PFC, 150 * K)
E.call(S['OCC_t0d_msp_begin'])
CLK[0] += 3000 * K; w(S['OCC_t0d_msc'], r(S['OCC_t0d_msc']) + 1000 * K)     # 3 ms wall, of which 1 ms Halo's collection
w(PFC, 1650 * K)                                                  # the culler's meter grew 1.5 ms inside the span
E.call(S['OCC_t0d_msp_end'], args=(0,))
E.call(S['OCC_t0d_msp_begin']); CLK[0] += 400 * K; w(PFC, 2050 * K); E.call(S['OCC_t0d_msp_end'], args=(1,))   # occ_cull: 0.4 ms, meter +0.4
E.call(S['OCC_t0d_msp_begin']); CLK[0] += 150 * K; E.call(S['OCC_t0d_msp_end'], args=(2,))                              # occ_pub's restore
w(PFC, 2250 * K); w(PFL, 2250 * K)                                  # + 0.2 ms of tests in other hooks (the frame's latched total, as pf_frame leaves it)
publish()
m = st()[T_M:T_M + M_SZ]
print('  M block:', list(m))
check('one frame: meter 2250 us (pf_cull_cyc()), pf_us[CULL] 1234 as read, spans fh 2000 (3000 - 1000 collection) / cull 400 / pub 150, inside 1900, collection 1000',
      (m[M_FRAMES], m[M_MTR], m[M_GOV], m[M_FH], m[M_CL], m[M_PUB], m[M_IN], m[M_MAX], m[M_COL]) == (1, 2250, 1234, 2000, 400, 150, 1900, 2250, 1000), list(m))
check('SPAN = fh + cull + pub + (meter - inside) = 2900 us (the 0.2 ms tests outside count once)', m[M_FH] + m[M_CL] + m[M_PUB] + m[M_MTR] - m[M_IN] == 2900)
mu.mem_write(S['g_occ_on'], b'\0'); w(PFC, 0); w(PFL, 0); w(PFU, 0); publish()
mu.mem_write(S['g_occ_on'], b'\0'); w(PFC, 0); w(PFL, 0); w(PFU, 7); publish()
m = st()[T_M:T_M + M_SZ]
check('culler OFF: frames with a non-zero meter counted in M_OFF (1 of 2), the OFF frame without one not', (m[M_FRAMES], m[M_OFF]) == (3, 1), list(m))
mu.mem_write(S['g_occ_on'], b'\2'); w(PFU, 0); w(PFC, 0)
cl_ = []
STEP[0] = 7; w(S['OCC_occ_valid'], 0); ON_RD[0] = lambda v: cl_.append(v)
on(64); n0 = len(cl_); E.call(S['occ_cull']); n1 = len(cl_)
on(1); n2 = len(cl_); E.call(S['occ_cull']); n3 = len(cl_)
ON_RD[0] = None
check('asm: bit 64 -> two span clocks plus two dev pairs; without it no clocks', n1 - n0 == (6 if ledger_clocks else 2) and n3 - n2 == 0, (n1 - n0, n3 - n2))
on(64); E.call(S['occ_cull']); E.call(S['occ_pub'])
m = st()[T_M:T_M + M_SZ]
check('asm: occ_cull / occ_pub spans land in M_CL / M_PUB (7 TSC each = 0 us at 1400 / us), M_FH untouched; one frame', m[M_FRAMES] == 1 and m[M_FH] == 0, list(m))
STEP[0] = 0
w(S['OCC_t0d_on'], 0); publish(); clear()

# ======================================================================================================== task 147b: culler v2 V0
print('== task 147b (culler v2 V0, src/dev/cv0.c): cost split, GPU position at E, fence latencies, D-STALL estimate')
OSTW = OSTF('windows')                                  # occ_st.windows
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import hw as HW
CV = HW.CV0
check('hw.py CV0 layout = the C enum (cv0_layout_check): V_N 1048, V_POS 96, V_LAT 216, V_PC 744, V_GEN 808, V_SLK 824, V_TL 984, 24 categories',
      (CV['N'], CV['POS'], CV['LAT'], CV['LND'], CV['STALL'], CV['TAIL'], CV['BEH'], CV['PC'], CV['GEN'], CV['SLK'], CV['TL'], CV['TLN'], len(HW.CV0_CATS))
      == (1048, 96, 216, 376, 536, 576, 616, 744, 808, 824, 984, 1016, 24))
CST, CN = S['OCC_cv0_st'], CV['N']
def cst(i=None): v = struct.unpack('<%dI' % CN, E.mem(CST, 4 * CN)); return v if i is None else v[i]
def cv_on(v): w(S['OCC_cv0_on'], v); publish(); w(S['OCC_cv0_reset'], 1); publish()      # (a change of cv0_on clears; reset again: fresh)
CAT = {n: i for i, n in enumerate(HW.CV0_CATS)}
def pc(c, n): return cst(CV['PC'] + c * len(HW.CV0_PC) + HW.CV0_PC.index(n))
def gen(n): return cst(CV['GEN'] + HW.CV0_GEN.index(n))
# ---- inert ----
cl_ = []; ON_RD[0] = lambda v: cl_.append(v); STEP[0] = 0
w(S['OCC_cv0_on'], 0); publish(); mu.mem_write(CST, b'\0' * 4 * CN); del d3d[:]
s0 = E.mem(CST, 4 * CN)
w(S['OCC_occ_valid'], 0)
del cl_[:]; E.call(S['OCC_occ_bsp1_check'], args=(0, 0)); n_chk = len(cl_)
E.call(S['OCC_occ_cull_ranges']); E.call(S['t0d_rw'], args=RWARGS)
E.call(S['cv0_p0']); E.call(S['t0d_pr']); E.call(S['gpu_mark'], eax=22); publish()
check('cv0_on = 0: no counter, no report in the scoped culler entries / E / Present points / gpu_mark; a scope adds no clock',
      E.mem(CST, 4 * CN) == s0 and not [x for x in d3d if x[0] in ('vis', 'ms')] and n_chk == 0, (n_chk, d3d[:3]))
ON_RD[0] = None
# ---- bit 1: exclusive scopes ----
cv_on(1)
w(OSTW, 1)
STEP[0] = 0
DEPTH = [0]
def scope(cat, cyc, inner=None):
    """enter cat, cyc/2 TSC, [inner()], cyc/2 TSC, leave: the C entry points as the scopes call them (one saved word per depth,
    as the cleanup locals on the real stack)"""
    pp = 0x50E000 + 4 * DEPTH[0]; DEPTH[0] += 1
    w(pp, 0)
    E.call(S['OCC_cv_enter'], args=(cat,)); w(pp, mu.reg_read(UC_X86_REG_EAX))
    CLK[0] += cyc // 2
    if inner: inner()
    CLK[0] += cyc - cyc // 2
    E.call(S['OCC_cv_leave'], args=(pp,)); DEPTH[0] -= 1
scope(CAT['frame'], 100 * K)
scope(CAT['walk'], 300 * K, lambda: scope(CAT['bsp'], 1000 * K, lambda: scope(CAT['hiz'], 40 * K)))
scope(CAT['scn'], 500 * K); scope(CAT['early'], 800 * K); scope(CAT['obj'], 200 * K); scope(CAT['part'], 160 * K)
w(OSTW, 1); w(OSTF('c_bsp'), 990 * K); w(PFC, 2400 * K); w(PFR, 600 * K)                                  # the culler's cycles of the frame, 600 us of them raster
E.call(S['gov_step'], eax=20000 * K)                            # the REAL order of dbg_present_tick: the frame close (pf_frame, clears pf_cyc, latches) BEFORE occ_publish
check('#339: pf_frame cleared the live cycles and latched them (culler 2400 us, raster 600 us)', r(PFC) == 0 and r(PFR) == 0 and r(PFL) == 2400 * K and r(S['OCC_pf_ras_last']) == 600 * K, (r(PFC), r(PFL), r(S['OCC_pf_ras_last'])))
publish()
v = cst()
us = lambda n: v[1 + CAT[n]] / 16.0
check('nested scopes are exclusive: walk 300 / bsp 1000 / hiz 40 / frame 100 / scn 500 / early 800 / obj 200 / part 160 us (us/16 sums)',
      (us('walk'), us('bsp'), us('hiz'), us('frame'), us('scn'), us('early'), us('obj'), us('part')) == (300, 1000, 40, 100, 500, 800, 200, 160),
      [us(n) for n in ('walk', 'bsp', 'hiz', 'frame', 'scn', 'early', 'obj', 'part')])
check('one frame; raster() 600 us (occ_rast_cyc delta), meter parts c_bsp 990 / meter 2400 us', (v[0], v[CV['RAST']] / 16, v[CV['CBSP']] / 16, v[CV['MTR']] / 16) == (1, 600, 990, 2400),
      (v[0], v[CV['RAST']], v[CV['CBSP']], v[CV['MTR']]))
tot = 3100
check('per-frame total 3100 us -> 0.25 ms bin 12, max 3100; raster share (bsp + scn) 1500 / 3100 = 48 %% -> 5 %% bin 9',
      v[CV['TOT_HIST'] + 12] == 1 and v[CV['TOT_MAX']] == tot and v[CV['RS_HIST'] + 9] == 1, (v[CV['TOT_HIST']:CV['TOT_HIST'] + 40], v[CV['RS_HIST']:CV['RS_HIST'] + 20]))
dd = HW.cv0_decode(lambda sym, n: struct.unpack('<%dI' % n, E.mem(S['OCC_' + sym], 4 * n)))
sp = dd['split']
check('hw.cv0_decode: raster share 48.4 %% of 3100 us (bsp + scn), walk 300, level cull 800, tests 360, D11 verdict "> 25 %%"',
      abs(sp['raster_share_pct'] - 48.4) < 0.1 and sp['groups_us']['walk'] == 300 and sp['groups_us']['level_cull'] == 800 and sp['groups_us']['tests'] == 360
      and sp['d11'].startswith('raster > 25'), sp)
# a real scoped entry point (C macro wiring) and the asm walk bracket
cv_on(1); w(OSTW, 1)
STEP[0] = 5 * K; w(S['OCC_occ_valid'], 0)
E.call(S['OCC_occ_bsp1_check'], args=(0, 0))
E.stubs[0x54010] = ('walk_0x54010', 5, lambda a: CLK.__setitem__(0, CLK[0] + 250 * K) or 0)
E.stubs[S['OCC_occ_scen_raster']] = ('scen_raster', 0, None)
E.call(S['occ_src_cpu'])
STEP[0] = 0; publish(); v = cst()
check('occ_bsp1_check scope -> chk (one STEP 5 us); the asm bracket of Halo\'s 0x54010 walk -> walk (250 us + its clocks)',
      v[1 + CAT['chk']] / 16 == 5 and 250 <= v[1 + CAT['walk']] / 16 <= 270, (v[1 + CAT['chk']] / 16, v[1 + CAT['walk']] / 16))
del E.stubs[S['OCC_occ_scen_raster']]
w(OSTW, 0); publish()
check('a frame without a culler window is not folded', cst(0) == 1)
# ---- bit 2: GPU position at E + fences ----
DEV = 0x18F800
RING0, RING1 = 0x80E30000, 0x80E38000
USR = 0x80E50000
try: mu.mem_map(USR, 0x1000)
except Exception: pass
w(0x192390, DEV); w(DEV + 0x2304, USR - 0x40 + 0x40); w(DEV + 0x2304, USR)
w(DEV + 4 * 4, RING0); w(DEV + 5 * 4, RING1); w(DEV + 0x3E8, 0)
w(S['OCC_pbj_lap'], 0); w(S['OCC_pbj_lapprev'], 0); w(S['OCC_pbj_wlast'], 0)
for sl in range(0x680, 0x690): land(vent(sl), 0)
win(); desc0()
w(S['OCC_gov_gpu_busy_last'], 0)                      # (load class 3 = no estimate for the first E)
cv_on(2); del d3d[:]
def setw(off): w(DEV, RING0 + off)
def mark(m): E.call(S['gpu_mark'], eax=m)
def gpu(get_off, put_off): w(USR + 0x44, (RING0 + get_off) & 0x7FFFFFFF); w(USR + 0x40, (RING0 + put_off) & 0x7FFFFFFF)
# frame N: markers WB (0) at 0x100, OBJ (3) at 0x800, POST (22) at 0x3000 (+ its fence), PRESENT (25) at 0x4000, P0 / P1 fences
setw(0x100); mark(0); setw(0x800); mark(3)
setw(0x3000); ptimer(2_000_000); mark(22)
setw(0x4000); mark(25)
ptimer(3_000_000); E.call(S['cv0_p0'])
setw(0x4100); ptimer(3_100_000); E.call(S['t0d_pr'])
vis_ = [x[1] for x in d3d if x[0] == 'vis']
check('frame N: fences on 0x680 (gm_post), 0x681 (before Present), 0x682 (after Present), each one 2-dword group', vis_ == [0x680, 0x681, 0x682] and gen('armed') == 1, (vis_, gen('armed')))
# E of N+1: GET inside N's POST phase (0x3400), kicked PUT at 0x4100 (backlog 0xD00 B -> 16 KB bin 0)
setw(0x4200); gpu(0x3400, 0x4100); ptimer(5_000_000)
E.call(S['t0d_rw'], args=RWARGS)
vis_ = [x[1] for x in d3d if x[0] == 'vis']
check('E: GET in N\'s phase POST (2 + 22), class 3 (no estimate yet), backlog bin 0; fence on 0x683',
      cst(CV['POS'] + 3 * 30 + 24) == 1 and cst(CV['BEH'] + 3 * 32 + 0) == 1 and vis_[-1] == 0x683 and pc(3, 'e') == 1, (vis_, cst()[CV['POS'] + 90:CV['POS'] + 120]))
check('render_windows still called with its args', [x for x in d3d if x[0] == 'rw'][-1] == ('rw', 0x2E3A40, 0x22))
# the frame runs on: 12 ms to the first cull_ranges, then the reports land: POST 2.5 ms, P0 4.0 ms, P1 9.0 ms, E 9.1 ms (ns stamps)
CLK[0] += 12000 * K; w(S['OCC_occ_valid'], 0); E.call(S['OCC_occ_cull_ranges'])   # (any cv0_on bit opens the scopes)
land(vent(0x680), 2_500_000); land(vent(0x681), 4_000_000); land(vent(0x682), 9_000_000); land(vent(0x683), 14_100_000)
w(OSTW, 0); publish()
L, Lnd = 14_100_000 - 5_000_000, 4_000_000 - 5_000_000
check('resolved: L = 9100 us (bin 9), D-STALL estimate 0 (the pre-flip stamp is before E: bin 0), stall 5000 us (0.5 ms bin 10), '
      'tail after gm_post 1500 us (0.25 ms bin 6), pre-flip at E, slack 12000 us: ready with D-STALL and without',
      (pc(3, 'res'), pc(3, 'lsum'), pc(3, 'lndsum'), cst(CV['LAT'] + 3 * 40 + 9), cst(CV['LND'] + 3 * 40 + 0), cst(CV['STALL'] + 10),
       cst(CV['TAIL'] + 6), pc(3, 'preflip'), pc(3, 'slk_n'), pc(3, 'slk_sum'), pc(3, 'rdy'), pc(3, 'rdy_nd'), pc(3, 'order'))
      == (1, 9100, 0, 1, 1, 1, 1, 1, 1, 12000, 1, 1, 0),
      dict(res=pc(3, 'res'), l=pc(3, 'lsum'), lnd=pc(3, 'lndsum'), slk=pc(3, 'slk_sum'), rdy=(pc(3, 'rdy'), pc(3, 'rdy_nd')), order=pc(3, 'order')))
# frame 2: CPU-bound class (cpu 40 ms vs GPU busy 20 ms), the GPU behind: E at 1 ms, pre-flip stamp at 7 ms -> Lnd 6000; L 20000 > slack 8000
w(S['OCC_gov_gpu_busy_last'], 20000); w(S['g_tl_busy_last'], 40000 * K); w(S['g_tl_busy_last'] + 4, 0)
w(OSTW, 0); publish()
check('load class of the last published frame: CPU-bound', gen('cls') == 0, gen('cls'))
for sl in range(0x680, 0x690): land(vent(sl), 0)
d0 = len(d3d)
setw(0x5000); mark(0); setw(0x5800); mark(22); setw(0x6000); mark(25); ptimer(30_000_000); E.call(S['cv0_p0']); setw(0x6100); E.call(S['t0d_pr'])
setw(0x6200); gpu(0x5100, 0x6100); ptimer(31_000_000); te = CLK[0]
E.call(S['t0d_rw'], args=RWARGS)
sl_ = [x[1] for x in d3d[d0:] if x[0] == 'vis']
CLK[0] += 8000 * K; E.call(S['OCC_occ_cull_ranges'])
land(vent(sl_[0]), 36_000_000); land(vent(sl_[1]), 37_000_000); land(vent(sl_[2]), 47_000_000); land(vent(sl_[3]), 51_000_000)
publish()
check('frame 2 (class 0): GET in N\'s WB phase (2 + 0); L 20000 (bin 20), Lnd 6000 (bin 6); slack 8000: late now, ready with D-STALL',
      (cst(CV['POS'] + 0 * 30 + 2), cst(CV['LAT'] + 20), cst(CV['LND'] + 6), pc(0, 'rdy'), pc(0, 'rdy_nd'), pc(0, 'slk_sum'), sl_[0] in (0x680, 0x684, 0x688, 0x68C) and sl_[3] - sl_[0] == 3)
      == (1, 1, 1, 0, 1, 8000, True), (sl_, pc(0, 'rdy'), pc(0, 'rdy_nd'), pc(0, 'slk_sum')))
tlv = cst()[CV['TL']:CV['TL'] + 32]; tln = cst()[CV['TLN']:CV['TLN'] + 32]
check('timeline (owner 147c D8 / D4): frame 2 measured from frame 1\'s after-Present: E, WB, POST, PRESENT, before / after Present, '
      'first cull_ranges 12000 / 8000 us after the two E (frames 1 and 2), markers 12000 us after frame 1\'s Present',
      (tln[28], tln[30], tln[0], tln[22], tln[27], tlv[30] - tlv[28], tlv[0], tlv[27] >= tlv[26]) == (2, 2, 1, 1, 1, 20000, 12000, True),
      (list(tlv[:31]), list(tln[:31])))
# idle at E, and a fence that never lands
for sl in range(0x680, 0x690): land(vent(sl), 0)
d0 = len(d3d)
setw(0x7000); mark(22); ptimer(60_000_000); E.call(S['cv0_p0']); setw(0x7100); E.call(S['t0d_pr'])
gpu(0x7100, 0x7100); E.call(S['t0d_rw'], args=RWARGS)
check('idle at E (GET == PUT): position 0, idle counted', cst(CV['POS'] + 0) == 1 and pc(0, 'idle') == 1)
for _ in range(6): publish()
check('an E fence that never lands is given up after CV_AGE frames (never 1); no resolution counted', pc(0, 'never') == 1 and pc(0, 'res') == 1, (pc(0, 'never'), pc(0, 'res')))
# hold: a frozen window
for sl in range(0x680, 0x690): land(vent(sl), 0)
w(S['OCC_cv0_hold'], 1); publish(); f0 = E.mem(CST, 4 * CN)
setw(0x8000); mark(22); E.call(S['cv0_p0']); E.call(S['t0d_pr']); gpu(0x8000, 0x8100); E.call(S['t0d_rw'], args=RWARGS); publish()
check('cv0_hold: cv0_held 1, nothing folded, no fence issued while held', r(S['OCC_cv0_held']) == 1 and E.mem(CST, 4 * CN) == f0)
w(S['OCC_cv0_hold'], 0); w(S['OCC_cv0_reset'], 1); publish()
check('hold off + reset: a fresh window, held 0', r(S['OCC_cv0_held']) == 0 and cst(CV['POS']) == 0)
dd = HW.cv0_decode(lambda sym, n: struct.unpack('<%dI' % n, E.mem(S['OCC_' + sym], 4 * n)))
check('hw.cv0_decode runs on a fresh window (no frames: no verdict, no division by zero)', dd['split']['frames'] == 0 and dd['split']['d11'].startswith('no '), dd['split'].get('d11'))
w(S['OCC_cv0_on'], 0); publish()

print('ALL OK' if not fails else 'FAILURES')
