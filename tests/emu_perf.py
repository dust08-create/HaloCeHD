import os
"""v2.11 checks: fine GPU markers (patch sites, back-fill, per-phase sums), A3 clear hook, PERF OPTS hotkey + ini.
usage: emu_perf.py build.xbe build.map"""
import sys, struct, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
import tempfile
_OUT = os.environ.get('EMU_OUT') or tempfile.mkdtemp(prefix='emu_perf_')   # scratch files (occ0012.bin + its png, PROF json); run_all.py sets EMU_OUT
os.makedirs(_OUT, exist_ok=True)
if not os.environ.get('EMU_OUT'): print('scratch output dir:', _OUT)
import re as _re0
_syms = os.path.splitext(sys.argv[2])[0] + '.syms'                 # the build's own C symbols (build.py writes it next to the .map)
if not os.path.exists(_syms): sys.exit('emu_perf: %s missing: the build\'s C symbols are required (tools/build.py writes <tag>.syms next to <tag>.map)' % _syms)
for _l in open(_syms):
    _m = _re0.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
import pf_ids; pf_ids.legacy(S)   # (S5b #350: the stats page's old cells are rows of the profiling module)
OLDP = 'OCC_ov_old' in S or 'OCC_pf_stats_line' in S          # the OLD stats page is built in this image (S5c #351: not in ptagent); its text checks are skipped otherwise
def OST(n): return S['OCC_occ_st'] + S['OCC_ovf_' + n] - S['OCC_occ_last']   # task 016: address of occ_st.<field> (the overlay's OCC_ovf_ symbols = &occ_last.<field>)
for _l in open(sys.argv[2]):                                          # BUG-012: report slot constants (equ) from the map
    _m = _re0.match(r'\s*([0-9A-Fa-f]{8})\s+(\w+_SLOT0)\s*$', _l)
    if _m: S.setdefault(_m.group(2), int(_m.group(1), 16))
E.mu.mem_map(0xFD680000, 0x1000); E.w32(0xFD680500, 0x00011C01)        # v2.11-perf69 NV2A PLL (stock 233 MHz)
E.call(S['apply_static_patches'])
print('static mismatches', E.r32(S['static_patch_mismatches']))
ok_all = True
def check(name, cond):
    global ok_all
    ok_all &= bool(cond); print('  %-58s %s' % (name, 'OK' if cond else 'FAIL'))

print('== marker call sites')
sites = {0x5D4C6: 'gm_wb', 0x5D4DD: 'gm_sky', 0x5D4E2: 'gm_prep', 0x5D4EC: 'gm_obj', 0x5D4F6: 'gm_bsp1',
         0x5D4FB: 'gm_bsp1e', 0x5D517: 'gm_lgt', 0x5D521: 'gm_dc1', 0x5D5CC: 'gm_shd', 0x5D5FE: 'gm_dc2',
         0x5D693: 'gm_spl', 0x5D6C7: 'gm_lmap', 0x5D705: 'gm_p2', 0x5D754: 'gm_p3', 0x5D77A: 'gm_p4',
         0x5D7AB: 'gm_trs', 0x5D7B8: 'gm_p6', 0x5D7ED: 'gm_bspe', 0x5D805: 'gm_tr1', 0x5D853: 'gm_wat',
         0x5D85A: 'gm_tr2', 0x5D870: 'gm_fog', 0x5D8C1: 'gm_post'}
for a, n in sorted(sites.items()):
    b = E.mem(a, 5); tgt = a + 5 + struct.unpack('<i', b[1:])[0]
    check('CALL @%06x -> %s' % (a, n), b[0] == 0xE8 and tgt == S[n])
b = E.mem(0x7E9AB, 5)
check('0x7E9AB -> CALL clr_hook', b[0] == 0xE8 and 0x7E9AB + 5 + struct.unpack('<i', b[1:])[0] == S['clr_hook'])

print('== thunks reach the original targets with the stack intact')
targets = {}
for a, n in sites.items():
    b = E.mem(a, 5)
    stock_t = {'gm_wb': 0x800E0, 'gm_sky': 0x17FCC0, 'gm_prep': 0xD80C0, 'gm_obj': 0x5B760, 'gm_bsp1': 0x54740,
               'gm_bsp1e': 0x60560, 'gm_lgt': 0x93C00, 'gm_dc1': 0x7C200, 'gm_shd': 0x758E0, 'gm_dc2': 0x7C200,
               'gm_spl': 0x93DD0, 'gm_lmap': 0x769D0, 'gm_p2': 0x75780, 'gm_p3': 0x54010, 'gm_p4': 0x54010,
               'gm_trs': 0x54010, 'gm_p6': 0x74D10, 'gm_bspe': 0x10C300, 'gm_tr1': 0x5E270, 'gm_wat': 0x54C10,
               'gm_tr2': 0x5E270, 'gm_fog': 0x73FD0, 'gm_post': 0x606B0}[n]
    targets[n] = stock_t
seen = []
for t in set(targets.values()):
    E.stubs[t] = ('T%x' % t, 0, (lambda t: lambda a: seen.append((t, E.r32(E.mu.reg_read(UC_X86_REG_ESP) + 4))) or 0)(t))
E.stubs[0x181C30] = ('EndVis', 1, None); E.stubs[0x181C00] = ('BeginVis', 0, None)
VISE = 0x80E20000; PUSHB = 0x80E30000; pushes = []
E.stubs[0x181080] = ('VisEntry', 1, lambda a: VISE + (a[0] & 0xFF) * 16 + ((a[0] >> 8) & 0xF) * 0x1000)
def _sp(a):
    pushes.append(1); return PUSHB
E.stubs[0x188660] = ('StartPush', 1, _sp)                  # gov4 cheap markers push GET_REPORT themselves
E.mu.mem_map(0xA5A5A000, 0x1000)                          # task 215: gm_wb (TELEM) reads Halo's window params through its [esp + 4] arg
for pst in (0, 1):
    E.mu.mem_write(S['set_pstats'], bytes([pst])); E.mu.mem_write(S['g_gmark'], bytes([pst]))
    bad = 0
    for n, t in targets.items():
        seen.clear()
        E.call(S[n], args=(0xA5A5A5A5,))          # stack: [ret EMU_RET][arg]
        if seen != [(t, 0xA5A5A5A5)]: bad += 1
    check('pstats=%d: all 23 thunks -> target, arg at [esp+4]' % pst, bad == 0)

print('== GPU timing: back-fill of skipped markers')
GM = {k[3:]: v for k, v in S.items() if False}
N = 26
ts = {}; clock = [1000000]
def endvis(a):
    clock[0] += 1000000                           # +1 ms per marker
    ts[a[0]] = clock[0]; return 0
def getvis(a):
    slot, pc, pts = a
    if slot not in ts: return 1
    E.w32(pc, 1000); E.w32(pts, ts[slot]); E.w32(pts + 4, 0); return 0
E.stubs[0x181C30] = ('EndVis', 1, endvis); E.stubs[0x1810F0] = ('GetVis', 3, getvis)
E.mu.mem_write(S['set_pstats'], bytes([1])); E.mu.mem_write(S['g_gmark'], bytes([1])); E.mu.mem_write(S['g_gm_cheap'], b'\0')   # D3D path (FULL)
skip = {8, 21, 23, 24}                            # no shadows, no fog, no scope (scope added at PRESENT)
for i in range(3): E.w32(S['g_gm_mask'] + 4 * i, 0)   # drop the thunk test's partial set
def frame():
    for m in range(N):
        if m in skip:
            clock[0] += 5000000                   # work of the skipped call's interval
            continue
        E.call(S['gpu_mark'], eax=m)
    E.call(S['gpu_frame'])
for i in range(5): frame()
n = E.r32(S['g_gt_n'])
us = [E.r32(S['g_gt_us'] + 4 * k) // max(n, 1) for k in range(25)]
print('  frames read', n, ' us/phase', us)
exp = [1000] * 25
exp[7] = 6000; exp[8] = 0                         # DC1 absorbs the skipped SHD interval
exp[20] = 6000; exp[21] = 0                       # TR2 absorbs FOG
exp[22] = 11000; exp[23] = 1000; exp[24] = 1000   # GLOW absorbs 2 skipped scope intervals; A/B issued at PRESENT
check('frames read >= 3', n >= 3)
check('per-phase GPU us match the back-fill model', us == exp)
print('== gov4 cheap markers (GET_REPORT only, no Begin/End VisibilityTest, no KickOff)')
ev_n = []; kk = []
E.stubs[0x181C30] = ('EndVis', 1, lambda a: ev_n.append(a[0]) or 0); E.stubs[0x181C00] = ('BeginVis', 0, lambda a: ev_n.append('b') or 0)
E.stubs[0x188180] = ('KickOff', 0, lambda a: kk.append(1) or 0)
ent = []
E.stubs[0x181080] = ('VisEntry', 1, lambda a: ent.append(a[0]) or (VISE + (a[0] & 0xFF) * 16))
E.mu.mem_write(S['g_gm_cheap'], b'\1'); E.mu.mem_write(S['g_gm_kick'], b'\0'); E.w32(S['g_gm_sel'], 0)
E.stubs[0x188680] = ('MakeSpace', 2, lambda a: pushes.append(1) or E.r32(0x18F800))   # 085 follow-up: gown_stamp -> gpu_push.c (MakeSpace = Put)
E.w32(0x18F800, PUSHB); E.mu.mem_write(PUSHB, bytes(16)); pushes.clear()
E.call(S['gpu_mark'], eax=3)
w = struct.unpack('<2I', E.mem(PUSHB, 8)); slot = ent[-1] if ent else None
print('  marker 3: entry slot', hex(slot) if slot else None, 'push', [hex(x) for x in w], 'D3D vis calls', ev_n, 'kicks', kk)
check('cheap marker: one GET_REPORT (0x000417D0, entry | type 1), no Begin/EndVis, no KickOff, push ptr +8',
      w[0] == 0x000417D0 and w[1] == (((VISE + (slot & 0xFF) * 16) & 0x2FFFFFF) | 0x1000000) and ev_n == [] and kk == [] and E.r32(0x18F800) == PUSHB + 8)
E.mu.mem_write(S['g_gm_kick'], b'\1'); E.call(S['gpu_mark'], eax=4); E.mu.mem_write(S['g_gm_kick'], b'\0')
check('MK KICK (A/B): KickOff after the marker', kk == [1])
E.w32(S['g_gm_cyc'], 0); E.call(S['gpu_mark'], eax=5)
check('marker CPU time counted (g_gm_cyc)', E.r32(S['g_gm_cyc']) > 0)
del E.stubs[0x188680]
for sv in (0, 1):
    E.mu.mem_write(S['g_gm_cheap_set'], bytes([1])); E.mu.mem_write(S['set_stats'], bytes([1 if sv else 3])); E.call(S['stats_tier'])
    print('  stats', 1 if sv else 3, '-> cheap', E.mem(S['g_gm_cheap'], 1)[0], 'sel', E.r32(S['g_gm_sel']))
E.mu.mem_write(S['set_stats'], b'\3'); E.call(S['stats_tier']); c3 = (E.mem(S['g_gm_cheap'], 1)[0], E.r32(S['g_gm_sel']))
E.mu.mem_write(S['set_stats'], b'\1'); E.call(S['stats_tier']); c1 = (E.mem(S['g_gm_cheap'], 1)[0], E.r32(S['g_gm_sel']))
E.call(S['stats_tier']); c1b = (E.mem(S['g_gm_cheap'], 1)[0], E.r32(S['g_gm_sel']))
check('gov5: FULL and LIGHT -> cheap + all markers every frame (no pixel counts)', c3 == (1, 0) and c1 == (1, 0) and c1b == (1, 0))
E.stubs[0x181C30] = ('EndVis', 1, endvis); E.stubs[0x181C00] = ('BeginVis', 0, None); del E.stubs[0x188180]
E.mu.mem_write(S['g_gm_cheap'], b'\0')

print('== task 016: phase boundaries (HUD without the limiter wait; UPSC / IDLE / CULL columns)')
# One synthetic frame with a virtual TSC (E.vt_base) and a virtual GPU clock (the EndVis stub stamps +1 ms per report):
#   WB -1 ms- SKY[occ_fhook 3 ms CPU] ... BSP1 -> FLR[occ_cull 2 ms] ... SCOPEB, upscale (0.8 ms CPU, 4 ms GPU), HUD 0.5 ms,
#   limiter (20 ms CPU, GPU idle 20 ms, stamp at its entry), PRESENT. Before task 016 HUD held all of it.
E.w32(S['OCC_gov_tsc_us'], 1400); E.w32(S['g_gcal'], 1024)
CK = {}
def us_adv(us): E.vt_base += us * 1400
def fh_body(a): us_adv(3000); return 0
def oc_body(a): us_adv(2000); return 0
E.stubs[S['occ_fhook']] = ('occ_fhook', 0, fh_body); E.stubs[S['occ_cull']] = ('occ_cull', 0, oc_body)
def lim_body2(a): us_adv(20000); clock[0] += 20000000; return 0
def mk(m):
    E.call(S['gpu_mark'], eax=m)
def pframe(vsync_us=0, no_scope=False):
    for m in range(25):
        us_adv(1000)
        if no_scope and m in (23, 24): continue
        if m == 1: E.call(S['gm_sky'], args=(0,))
        elif m == 5: E.call(S['gm_bsp1e'], args=(0,))
        else: mk(m)
        if m == (22 if no_scope else 24):
            E.call(S['hy_gmark'], eax=0); us_adv(800); clock[0] += 4000000; E.call(S['hy_gmark'], eax=1)
            us_adv(500); clock[0] += 500000
            E.call(S['lim_wrap'], eax=0x1234)
    mk(25)
    E.call(S['gpu_frame'])
def run_frames(n, **kw):
    for k_ in ('g_gt_us', 'g_gt_cpu'): E.mu.mem_write(S[k_], bytes(4 * 28))
    for k_ in ('g_gt_n', 'g_gt_span', 'g_gt_msp', 'g_gt_per', 'g_gt_nper', 'g_gt_prev'): E.w32(S[k_], 0)
    for i_ in range(3): E.w32(S['g_gm_mask'] + 4 * i_, 0)
    E.mu.mem_write(S['g_lm_iss'], bytes(4)); E.mu.mem_write(S['g_hy_iss'], bytes(4)); E.w32(S['g_xs_cull'], 0); E.w32(S['g_xs_upsc'], 0)
    for i_ in range(n): pframe(**kw)
    nn = E.r32(S['g_gt_n'])
    return nn, [E.r32(S['g_gt_us'] + 4 * k) // max(nn, 1) for k in range(28)], [E.r32(S['g_gt_cpu'] + 4 * k) // max(nn, 1) for k in range(28)]
E.stubs[0x0BB060] = ('limiter', 0, lim_body2)
E.mu.mem_write(S['g_gm_cheap'], b'\0'); E.mu.mem_write(S['set_pstats'], b'\1'); E.mu.mem_write(S['g_gmark'], b'\1'); E.w32(0x192390, 0x80F00000); E.w32(S['g_gm_sel'], 0)
E.stubs[0x188180] = ('KickOff', 0, None)
nn, g_, c_ = run_frames(6)
print('  frames', nn, ' GPU us: CLR %d BSP1 %d HUD %d | UPSC %d WAIT %d   CPU us: CLR %d BSP1 %d HUD %d | UPSC %d CULL %d' % (g_[0], g_[4], g_[24], g_[25], g_[26], c_[0], c_[4], c_[24], c_[25], c_[27]))
check('frames read >= 3', nn >= 3)
check('task 016 GPU: WAIT = PRESENT stamp - the limiter-entry stamp (21 ms incl. 1 ms report step), UPSC = the HY pair (5 ms)', g_[26] == 21000 and g_[25] == 5000)
check('task 016 GPU: HUD = SCOPEB..PRESENT minus UPSC and WAIT (28.5 - 5 - 21 = 2.5 ms; was 28.5)', g_[24] == 2500)
# CULL / UPSC are summed per rendered frame (6) while g_gt_n counts the read-back frames (the 2-frame lag): rescale
c_x = lambda v: v * nn // 6
check('task 016 CPU: HUD excludes the 20 ms limiter wait (+ the 0.8 ms upscale): 0.5 ms; UPSC 0.8 ms in its own column', abs(c_[24] - 500) <= 40 and abs(c_x(c_[25]) - 800) <= 40)
check('task 016 CPU: the culler leaves CLR (occ_fhook 3 ms) and BSP1 (occ_cull 2 ms): CLR / BSP1 1.0 ms each, CULL 5.0 ms', abs(c_[0] - 1000) <= 40 and abs(c_[4] - 1000) <= 40 and abs(c_x(c_[27]) - 5000) <= 40)
check('task 016 the governor phase samples are not touched (OCC_gov_ph keeps the raw HUD phase: 28.5 ms)', E.r32(S['OCC_gov_ph'] + 4 * 24) == 28500)
# Halo's 0x6C460 did not run: SCOPEA / SCOPEB are issued at Present, after the limiter, so the upscale, the HUD and the limiter idle
# all fall in GLOW. The columns must still add up to the measured span (nothing counted twice) and UPSC / IDLE must come out.
sum_ = lambda g, nn_: sum(g[:27])
check('task 016 columns add up to the span (normal frame: 25 phases + UPSC + IDLE = SCOPEB..PRESENT counted once)', abs(sum_(g_, nn) - E.r32(S['g_gt_msp']) // nn) <= 40)
nn2, g2_, c2_ = run_frames(6, no_scope=True)
msp2 = E.r32(S['g_gt_msp']) // max(nn2, 1)
print('  no-scope frame GPU us (phases 21..26):', g2_[21:27], ' span', msp2)
check('task 016 no markers 23 / 24 (SCOPEA / B issued at Present): IDLE (21 ms + the 2 report steps of SCOPEA / B issued at Present) and UPSC 5 ms still come out, taken from GLOW (2.5 ms left, was 30)', g2_[26] == 23000 and g2_[25] == 5000 and g2_[22] == 2500)
check('task 016 no markers 23 / 24: the columns still add up to the span (no double count of IDLE / UPSC)', abs(sum_(g2_, nn2) - msp2) <= 40)
# stats off: no bookkeeping
E.mu.mem_write(S['set_pstats'], b'\0'); wr0 = E.r32(S['g_wait_run']); cl0 = E.r32(S['g_xs_cull'])
us_adv(10); E.call(S['gm_sky'], args=(0,)); E.call(S['gm_bsp1e'], args=(0,)); E.call(S['hy_gmark'], eax=0); E.call(S['hy_gmark'], eax=1); E.call(S['lim_wrap'], eax=0x1234)
check('task 016 FULL off: culler / upscale / limiter-entry bookkeeping does not run (no CULL / UPSC sums, no LM report); only the limiter wait (always a wait) is added',
      E.r32(S['g_xs_cull']) == cl0 and E.r32(S['g_xs_upsc']) == 0 and abs(E.r32(S['g_wait_run']) - wr0 - 20000 * 1400) < 20000)
del E.stubs[0x188180]; del E.stubs[0x0BB060]; del E.stubs[S['occ_fhook']]; del E.stubs[S['occ_cull']]
E.mu.mem_write(S['g_lm_iss'], bytes(4)); E.mu.mem_write(S['g_hy_iss'], bytes(4))      # no pending LM / HY reports leak into the later report-slot checks
E.mu.mem_write(S['set_pstats'], b'\1'); E.w32(0x192390, 0)
for k_ in ('g_gt_us', 'g_gt_cpu'): E.mu.mem_write(S[k_], bytes(4 * 28))
for k_ in ('g_gt_n', 'g_gt_span', 'g_gt_msp', 'g_gt_per', 'g_gt_nper', 'g_gt_prev', 'g_xs_cull', 'g_xs_upsc'): E.w32(S[k_], 0)
for i_ in range(3): E.w32(S['g_gm_mask'] + 4 * i_, 0)
for k_ in range(28): E.w32(S['g_gt_us'] + 4 * k_, 1000 + 100 * k_); E.w32(S['g_gt_cpu'] + 4 * k_, 500 + 50 * k_)
E.w32(S['g_gt_n'], 1); E.w32(S['g_gt_span'], 30000); E.w32(S['g_gt_msp'], 31000); E.w32(S['g_gt_nper'], 1); E.w32(S['g_gt_per'], 33333)
print('== stats text')
E.w32(S['st_mmstats'] + 4, 32768); E.w32(S['st_mmstats'] + 8, 11264); E.w32(S['st_fps10'], 299)
if OLDP:                                            # the OLD page text: tiers, phase lines, load line, wrap
    E.w32(S['OCC_gov_tsc_us'], 1400)
    E.mu.mem_write(S['set_stats'], bytes([3])); E.call(S['stats_tier'])
    E.w32(S['g_st_x1'], 1132)                          # v2.11-perf40 HD overlay width
    E.call(S['res_compute'], eax=3); E.call(S['stats_build'])
    txt = E.mem(S['st_text'], 3072).decode('utf-16le').split('\0\0')[0].split('\0')
    for l in txt: print('   |', l, ' (%d ch)' % len(l))
    gl = [l for l in txt if l.startswith('GPU CLR ')][0]; cl = [l for l in txt if l.startswith('CPU CULL ')][0]
    names_ = lambda l: [w for w in l.split()[1:] if not w.replace('.', '').isdigit()]
    check('task 016 GPU phase line: GPU prefix, 13 columns CLR..SCOPE UPSC HUD IDLE', names_(gl) == 'CLR SKY PREP OBJ BSP1 LIT BSPN FX GLOW SCOPE UPSC HUD IDLE'.split())
    check('task 016 CPU phase line: CULL first, UPSC, no WAIT', names_(cl) == 'CULL CLR SKY PREP OBJ BSP1 LIT BSPN FX GLOW SCOPE UPSC HUD'.split())
    check('task 016 load line (CPU n% OF FRAME, GPU EST, WAIT GPU / LIMIT) after the basic lines', any(l.startswith('CPU ') and '% OF FRAME  GPU EST ' in l and 'WAIT GPU ' in l and ' LIMIT ' in l for l in txt) and not any(l.startswith('LOAD CPU') for l in txt))
    check('task 016 estimate line: GPU EST (SPAN) OF .. MS FRAME, NV2A, CPU MHZ, OVL', any(l.startswith('GPU EST ') and ' (SPAN ' in l and '+POST' not in l and ') OF ' in l and 'NV2A ' in l and ' OVL CPU ' in l for l in txt))
    check('LIT / BSPN / FX detail lines present (LIT starts with FLARE, ENVSHD; no SHADOW / DIFF)', any(l.startswith('LIT FLARE ') and '  ENVSHD ' in l for l in txt) and any(l.startswith('BSPN SPLM') for l in txt) and any(l.startswith('FX PRE') for l in txt)
          and not any('SHADOW' in l or 'DIFF' in l for l in txt))
    check('task 016 removed fields gone: HIZ, RCV, GL_SPEC slot; LGT shown h/t; gov12 M0: levers 6 values (GL_OCC slot gone too; task 078c: slot 7 = the GEAA lever shown last)', not any(x in ' '.join(txt) for x in ('HIZ', 'RCV', 'LGT/', 'DYN avg')) and any(' LGT ' in l and '/' in l.split(' LGT ')[1].split()[0] for l in txt)
          and any(_re0.match(r'GOV T \S+ C \S+ G EST \S+  (CPU|GPU) LV \d+/\d+/\d+/\d+/\d+/\d+  P ', l) for l in txt))
    check('gov12 M0 OCC line: OCC ON MTR n US (the culler meter gov_meter[0]), no culler level (OCC LV)', any(_re0.match(r'OCC ON MTR \d+ US  CPU ', l) for l in txt) and not any('OCC LV' in l for l in txt))
    wl = max(40, (E.r32(S['g_st_x1']) - 8) >> 3)          # the wrap limit (src/pf_ov.c ov_wrap)
    check('v2.11-perf40 every overlay line within the wrap limit (%d ch at 1138x640)' % wl, wl == 140 and all(len(l) <= wl for l in txt))
    E.call(S['stats_build']); txt2 = E.mem(S['st_text'], 8192).decode('utf-16le').split('\0\0')[0].split('\0')
    E.w32(S['g_st_x1'], 632); E.call(S['stats_build'])
    t43 = E.mem(S['st_text'], 8192).decode('utf-16le').split('\0\0')[0].split('\0')
    check('4:3 layout (78 ch): long lines wrapped at spaces, continuations indented, no text lost',
          all(len(l) <= 78 for l in t43) and len(t43) > len(txt2) and ' '.join(' '.join(t43).split()) == ' '.join(' '.join(txt2).split()) and any(l.startswith('    ') for l in t43))
    E.w32(S['g_st_x1'], 1132)
    def perf_only_lines():                               # #349: stats_build with the basic lines off, PERF STATS on, no load sums, one line per text line (no wrap)
        sv = (E.mem(S['set_stats'], 1), E.mem(S['set_pstats'], 1), E.r32(S['g_st_x1']), E.r32(S['g_ld_n']))
        E.mu.mem_write(S['set_stats'], b'\0'); E.mu.mem_write(S['set_pstats'], b'\1'); E.w32(S['g_st_x1'], 8 + 8 * 1000); E.w32(S['g_ld_n'], 0)
        E.call(S['stats_build']); out = E.mem(S['st_text'], 3200).decode('utf-16le').split('\0\0')[0].split('\0')
        E.mu.mem_write(S['set_stats'], sv[0]); E.mu.mem_write(S['set_pstats'], sv[1]); E.w32(S['g_st_x1'], sv[2]); E.w32(S['g_ld_n'], sv[3])
        return out
    if 'OCC_dev_n' in S:
        # Task 103: DEV and GPU refresh counts are independent. The DEV formatter
        # must preserve the GPU divisor even with no DEV samples (the box crash).
        phase_text = []
        for dn, want in ((0, 'DEV 0.0/0.0'), (2, 'DEV 3.0/4.0')):
            for k_ in range(28):
                E.w32(S['g_gt_us'] + 4 * k_, 6000); E.w32(S['g_gt_cpu'] + 4 * k_, 6000)
            E.w32(S['g_gt_n'], 3); E.w32(S['g_xs_cull'], 6000); E.w32(S['g_xs_upsc'], 6000)
            E.w32(S['OCC_dev_n'], dn); E.w32(S['OCC_dev_sum_us'], 6000 if dn else 0)
            E.w32(S['OCC_dev_max_us'], 4000 if dn else 0)
            lines = perf_only_lines()                        # the real stats_build, PERF STATS lines only (stats_gpu_lines is C now: src/pf_ov.c ov_gpu_lines)
            check('DEV count %d: correct mean/max and counters reset' % dn,
                  want in lines[0] and all(E.r32(S['OCC_' + k]) == 0 for k in ('dev_n', 'dev_sum_us', 'dev_max_us')))
            phase_text.append(lines[1:4])
        check('GPU count 3 survives DEV counts 0 and 2: group/detail averages stay 2.0 ms',
              phase_text[0] == phase_text[1] and phase_text[1][0].startswith('GPU CLR 2.0  SKY 2.0')
              and phase_text[1][1].startswith('CPU CULL 2.0  CLR 2.0') and phase_text[1][2].startswith('LIT FLARE 2.0'))
    def tier_txt(t, ms=0, est=True):
        E.mu.mem_write(S['set_stats'], bytes([t])); E.call(S['stats_tier']); E.w32(S['g_cur_ms'], ms)
        E.w32(S['g_ld_n'], 10); E.w32(S['g_ld_frame'], 1400 * 33333 * 10 & 0xffffffff); E.w32(S['g_ld_gpu'], 1400 * 10000 * 10)
        E.w32(S['OCC_gov_gpu_meas'], 1); E.w32(S['OCC_gov_gpu_busy_last'], 30000 if est else 0)       # an estimate exists: the label says EST
        E.w32(S['g_gt_n'], 10); E.w32(S['g_gt_span'], 30000 * 10); E.w32(S['g_gt_nper'], 10); E.w32(S['g_gt_per'], 33333 * 10)
        if 'OCC_dev_total' in S:
            # The synthetic overlay cost is part of the dev ledger in dev builds.
            E.w32(S['ld_dev_prev'], E.r32(S['OCC_dev_total']) - E.r32(S['g_ovl_cyc']))
        E.call(S['stats_build'])
        return E.mem(S['st_text'], 3072).decode('utf-16le').split('\0\0')[0].split('\0')
    E.w32(S['st_tears'], 3); E.w32(S['st_ip'], 7)
    E.w32(S['g_res_cur'], 3); E.w32(S['g_ovl_cyc'], 1400 * 800 * 10); E.w32(S['g_ovl_gus'], 800 * 10); E.w32(S['g_ovl_gn'], 10)
    E.mu.mem_write(S['g_ip_en'], b'\1')
    t1 = tier_txt(1); E.w32(S['g_ovl_cyc'], 1400 * 800 * 10); t2 = tier_txt(2, 0x1021); E.w32(S['g_ovl_cyc'], 1400 * 800 * 10); E.w32(S['g_ovl_gus'], 800 * 10); E.w32(S['g_ovl_gn'], 10); t3 = tier_txt(3, 0x1121)
    print('   tier 1:', t1); print('   tier 2:', t2); print('   tier 3:', t3)
    check('task 016 FPS tier: one line = FPS + TEARS + the BACK+DOWN hint; no CAD / SLK / IPK / FREE / load line',
          len(t1) == 1 and t1[0].startswith('FPS 29.9') and ' TEARS 3' in t1[0] and 'BACK+DOWN' in t1[0] and not any(x in t1[0] for x in ('CAD', 'SLK', 'IPK', 'FREE', 'R:')))
    check('task 016 LIGHT tier: 3 lines: FPS TEARS / size AA FREE hint / CPU % OF FRAME GPU EST WAIT GPU LIMIT (68% = 100 - (10.0 wait + 0.8 overlay) / 33.3)',
          len(t2) == 3 and t2[0].startswith('FPS 29.9') and ' CAD ' not in t2[0] and ' TEARS 3' in t2[0] and 'SLK' not in t2[0]
          and 'MSAA 2X' in t2[1] and 'FREE ' in t2[1] and 'BACK+DOWN' in t2[1] and t2[1].index('MSAA') < t2[1].index('FREE')
          and t2[2].startswith('CPU 68% OF FRAME  GPU EST 90%  WAIT GPU 10.0 LIMIT 0.0 MS') and 'VSYNC' not in t2[2])
    check('task 016 FULL tier: same 3 lines + VSYNC / FLARE / FRAME on the load line, AA by name (MSAA 2X Q), GPU lines, OVL CPU + GPU on the estimate line',
          'MSAA 2X Q' in t3[1] and t3[2].startswith('CPU ') and ' VSYNC ' in t3[2] and ' FLARE ' in t3[2] and 'MS  FRAME 33.3' in t3[2]
          and any(l.startswith('GPU CLR ') for l in t3) and any(l.startswith('GPU EST ') and 'OVL CPU 0.8 GPU 0.8' in l for l in t3))
    check('task 016 FULL: debug tags last (A/B slots, IPK; NET with LAN in telem builds), not on the lower tiers',
          not any('SLK' in l or ' CAD ' in l or 'PACE ON' in l for l in t3) and 'IPK 7' in t3[-1] and (' R:' in ' ' + t3[-1] if 'OCC_seam_ctr_rb' in S else 'L:GOV' in t3[-1]) and not any('IPK' in l or ' IP ' in l for l in t3[:-1]) and ('NET' not in t3[-1] or ' LAN ' in t3[-1]))
    check('FULL: the debug tags line ends with the build tag (which xbe is running)',
          t3[-1].endswith('  ' + os.path.splitext(os.path.basename(sys.argv[1]))[0]))
    for ms_, nm in ((0x2012, 'SSAA 2X V'), (0x2021, 'SSAA 2X H'), (0x2022, 'SSAA 4X'), (0x2222, 'SSAA 4X G'), (0x1222, 'MSAA 4X G'), (0x2011, 'NO AA'), (0, 'NO AA'), (0x1022, 'MSAA 4X')):
        check('AA name %04x -> %s' % (ms_, nm), ('  %s ' % nm) in tier_txt(2, ms_)[1])
    # DYN: the live height (governor or legacy: both go through dyn_set_level -> g_dyn_H), not the legacy window
    E.w32(S['g_res_cur'], 6); E.w32(S['g_dyn_H'], 504); E.w32(S['g_dyn_maxH'], 720); E.w32(S['g_dyn_changes'], 12)
    d2 = tier_txt(2)
    check('task 016 DYN: live height / max and the change count, (no legacy window globals any more)', '  DYN 504/720 C 12' in d2[1] and d2[1].index('FREE') < d2[1].index('DYN'))
    E.w32(S['g_dyn_H'], 360)
    check('task 016 DYN: follows g_dyn_H', '  DYN 360/720 C 12' in tier_txt(2)[1] and 'DYN 360/720 C 12' in tier_txt(3)[1])
    E.w32(S['g_dyn_H'], 0); E.w32(S['g_res_cur'], 3)
    ne2, ne3 = tier_txt(2, 0x1021, est=False), tier_txt(3, 0x1121, est=False)
    check('task 016 no busy estimate (gpu_meas 0 / no samples): the label says GPU, not GPU EST (load line and estimate line)',
          ne2[2].startswith('CPU ') and '% OF FRAME  GPU ' in ne2[2] and 'GPU EST' not in ne2[2] and any(l.startswith('GPU ') and ' (SPAN ' in l for l in ne3) and not any(l.startswith('GPU EST') for l in ne3))
    E.w32(S['g_xs_cull'], 777); E.w32(S['g_xs_upsc'], 777); E.mu.mem_write(S['set_stats'], bytes([2])); E.call(S['stats_tier'])
    check('task 016 FULL off (tier change): the CULL / UPSC CPU sums are cleared', E.r32(S['g_xs_cull']) == 0 and E.r32(S['g_xs_upsc']) == 0)
    E.w32(S['g_xs_cull'], 777); E.w32(S['g_xs_upsc'], 777); E.mu.mem_write(S['set_stats'], bytes([3])); E.call(S['stats_tier']); E.w32(S['g_gt_n'], 1); E.call(S['stats_build'])
    check('task 016 the overlay period restart (stats_gpu_lines .clr) clears them too', E.r32(S['g_xs_cull']) == 0 and E.r32(S['g_xs_upsc']) == 0)
    check('task 016 DYN: absent outside dynamic resolution', 'DYN' not in ' '.join(tier_txt(3)))
E.w32(S['st_tears'], 0); E.w32(S['st_ip'], 0); E.w32(S['g_ovl_cyc'], 0); E.w32(S['g_ovl_gus'], 0); E.w32(S['g_ovl_gn'], 0)
E.mu.mem_write(S['set_pstats'], b'\0'); E.mu.mem_write(S['g_gmark'], b'\0')
for t_, want in ((0, (0, 1, 0)), (1, (0, 1, 0)), (2, (0, 1, 0)), (3, (1, 1, 0))):   # gov4: cheap markers = all every frame
    E.mu.mem_write(S['set_stats'], bytes([t_])); E.mu.mem_write(S['g_gm_samp'], b'\1'); E.call(S['stats_tier'])   # (not a sample frame)
    got = (E.mem(S['set_pstats'], 1)[0], E.mem(S['g_gmark'], 1)[0], E.r32(S['g_gm_sel']))
    check('tier %d -> perf stats %d, GPU markers %d, marker set %d' % ((t_,) + want), got == want)
sels = []; E.mu.mem_write(S['set_stats'], b'\1'); E.mu.mem_write(S['g_gm_cheap_set'], b'\0')
for _ in range(16): E.call(S['stats_tier']); sels.append(E.r32(S['g_gm_sel']))
check('gov3 (CHEAP MK off): every 8th frame is a full-marker phase sample', sels.count(0) == 2 and sels.count(7) == 14)
E.mu.mem_write(S['g_gm_cheap_set'], b'\1')
E.mu.mem_write(S['set_stats'], b'\1'); E.call(S['stats_tier'])

E.mu.mem_write(S['g_lgt_nst'], b'\0')    # gov2c: the light-math tests below use the optimized path (own section re-enables)
print('== A3 clear hook')
F = lambda *v: struct.pack('<%df' % len(v), *v)
E.mu.mem_write(0x2E3198, b'\0\0\0\0')
def clr(di, flag, on, mask=1, f2=0):
    E.mu.mem_write(S['g_wb_flag'], bytes([flag])); E.mu.mem_write(S['g_popts_on'], bytes([on]))
    E.mu.mem_write(S['g_popts_mask'], bytes([mask])); E.call(S['popts_update'])
    E.w32(0x2E3198, f2); E.mu.reg_write(UC_X86_REG_EDI, di)
    E.call(S['clr_hook']); return E.mu.reg_read(UC_X86_REG_EAX), E.mem(S['g_wb_flag'], 1)[0]
check('gov2: ADAPTIVE QUALITY off -> clear still skipped (always-on opt) 0x03', clr(0, 1, 0) == (0x03, 0))
check('opts on, window begin, target 0 -> 0x03 (flag consumed)', clr(0, 1, 1) == (0x03, 0))
check('opts on, target 1 (quarter) -> 0xF3', clr(1, 1, 1)[0] == 0xF3)
check('opts on, not from window begin -> 0xF3', clr(0, 0, 1)[0] == 0xF3)
check('opts on, mask bit off -> 0xF3', clr(0, 1, 1, mask=0)[0] == 0xF3)
check('opts on, [0x2E3198] != 0 -> 0xF3', clr(0, 1, 1, f2=1)[0] == 0xF3)
E.mu.mem_write(0x2DEA24, b'\2\0'); check('opts on, UI map (main menu) -> 0xF3', clr(0, 1, 1)[0] == 0xF3)
E.mu.mem_write(0x2DEA24, b'\1\0'); check('opts on, MP map -> 0x03', clr(0, 1, 1)[0] == 0x03)
E.mu.mem_write(0x2DEA24, b'\0\0')
CG = 0x80D00000; E.w32(0x2F9138, CG)
for off, val, name in ((8, b'\1', 'show letterbox'), (9, b'\1', 'cinematic in progress'), (0, F(0.25), 'letterbox fraction > 0')):
    E.mu.mem_write(CG, bytes(16)); E.mu.mem_write(CG + off, val)
    check('opts on, cinematic (%s) -> 0xF3' % name, clr(0, 1, 1)[0] == 0xF3)
E.mu.mem_write(CG, bytes(16)); check('opts on, cinematic globals idle -> 0x03', clr(0, 1, 1)[0] == 0x03)
E.w32(0x2F9138, 0)
E.mu.mem_write(S['g_wb_flag'], b'\1'); E.call(S['gm_sky'], args=(0,))
check('sky marker clears the window-begin flag', E.mem(S['g_wb_flag'], 1)[0] == 0)

print('== BACK+UP retired (task 036: no live ADAPTIVE QUALITY toggle; the menu option is the only switch)')
E.mu.mem_write(S['g_popts_last'], E.mem(S['set_popts'], 1))           # gov2: the setting is applied (last = 0xFF at boot)
E.mu.mem_write(S['g_popts_on'], b'\0'); E.mu.mem_write(S['g_popts_mask'], b'\1'); E.call(S['popts_update'])
PADS = 0x276A5C
def pad(back, up, i=1):
    E.mu.mem_write(PADS + i * 0x28 + 0x10, bytes(16))
    E.mu.mem_write(PADS + i * 0x28 + 0x18 + 5, bytes([back])); E.mu.mem_write(PADS + i * 0x28 + 0x18 + 0, bytes([up]))
E.w32(S['g_cap_state'], 0)
_aq = []
for on_ in (0, 1):
    E.mu.mem_write(S['g_popts_on'], bytes([on_])); E.call(S['popts_update'])
    for b_, u_ in ((5, 1), (5, 2), (0, 1), (1, 7)):          # BACK held + UP pressed, both held, UP alone, UP held + BACK pressed
        pad(b_, u_); E.call(S['popts_hotkey']); _aq.append(E.mem(S['g_popts_on'], 1)[0] == on_ and E.mem(S['g_popts_eff'], 1)[0] == 1)
check('task 036: BACK+UP (any order, pad 2) never changes ADAPTIVE QUALITY (off stays off, on stays on, eff = mask)', all(_aq))
_asm_src = ''.join(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src', 'asm', f_)).read() for f_ in sorted(os.listdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src', 'asm'))) if f_.endswith('.asm'))
check('task 036: the BACK+UP key mask (POPT_KEYS) is gone from the asm sources (it was an equ: never in the map, so this reads the source)', 'POPT_KEYS' not in _asm_src and 'POPT_KEYS' in 'x POPT_KEYS y')
E.mu.mem_write(S['g_popts_on'], b'\0'); E.call(S['popts_update'])
E.mu.mem_write(S['g_popts_mask'], b'\xff'); E.mu.mem_write(S['g_popts_on'], b'\0'); E.call(S['popts_update']); e0 = E.mem(S['g_popts_eff'], 1)[0]
E.mu.mem_write(S['g_popts_on'], b'\1'); E.call(S['popts_update']); e1 = E.mem(S['g_popts_eff'], 1)[0]
print('  eff off/on', hex(e0), hex(e1)); check('gov2b: eff = ALWAYS (0x5F since task 202: no SHD bit 0x20) off / 0xDF with ADAPTIVE QUALITY', (e0, e1) == (0x5F, 0xDF))
E.mu.mem_write(S['g_popts_mask'], b'\1'); E.mu.mem_write(S['g_popts_on'], b'\1'); E.call(S['popts_update'])
pad(0, 0)

print('== stats tiers (BACK+DOWN) + marker sets')
def padd(back, down, i=0):
    E.mu.mem_write(PADS + i * 0x28 + 0x10, bytes(16))
    E.mu.mem_write(PADS + i * 0x28 + 0x18 + 5, bytes([back])); E.mu.mem_write(PADS + i * 0x28 + 0x18 + 1, bytes([down]))
E.mu.mem_write(S['set_stats'], b'\0'); on0 = E.mem(S['g_popts_on'], 1)[0]
sels = []
for k in range(5):
    E.mu.mem_write(S['g_gm_samp'], b'\1'); padd(3, 1); E.call(S['popts_hotkey']); sels.append((E.mem(S['set_stats'], 1)[0], E.r32(S['g_gm_sel']), E.mem(S['set_pstats'], 1)[0])); padd(0, 0); E.call(S['popts_hotkey'])
check('v2.11-perf30 BACK+DOWN cycles stats FPS, LIGHT, FULL (perf lines), OFF, FPS (gov4: all cheap markers); saved; PERF OPTS alone',
      sels == [(1, 0, 0), (2, 0, 0), (3, 0, 1), (0, 0, 0), (1, 0, 0)] and E.r32(S['g_ini_dirty']) == 1 and E.mem(S['g_popts_on'], 1)[0] == on0)
E.mu.mem_write(S['set_stats'], b'\3'); E.call(S['stats_tier'])
ev = []
E.stubs[0x181C30] = ('EndVis', 1, lambda a: ev.append(a[0]) or 0)
for i in range(3): E.w32(S['g_gm_mask'] + 4 * i, 0)
E.w32(S['g_gm_set'], 0)
E.mu.mem_write(S['g_gm_cheap'], b'\0')    # (marker-set filter via the D3D path)
for sel, want in ((1, [1, 2, 3, 4, 5, 11, 17, 22]), (6, []), (3, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 17, 22]), (7, [0])):
    E.w32(S['g_gm_sel'], sel); ev.clear(); E.w32(S['g_gm_mask'], 0)
    for m in range(23): E.call(S['gpu_mark'], eax=m)
    check('set %d issues markers %s' % (sel, want), [x - S['GM_SLOT0'] for x in ev] == want)
E.w32(S['g_gm_sel'], 1); ev.clear(); E.w32(S['g_gm_mask'], 0); E.call(S['gpu_mark'], eax=25)
check('OLD at Present: scope A/B fallback + Present', [x - S['GM_SLOT0'] for x in ev] == [23, 24, 25])
E.w32(S['g_gm_sel'], 6); ev.clear(); E.w32(S['g_gm_mask'], 0); E.call(S['gpu_mark'], eax=25)
check('NONE at Present: only Present', [x - S['GM_SLOT0'] for x in ev] == [25])
E.w32(S['g_gm_sel'], 7); ev.clear(); E.w32(S['g_gm_mask'], 0); E.call(S['gpu_mark'], eax=25)
check('LITE (stats LIGHT) at Present: only Present', [x - S['GM_SLOT0'] for x in ev] == [25])
E.w32(S['g_gm_sel'], 0)
print('== A1 light scissor')
import math
F = lambda *v: struct.pack('<%df' % len(v), *v)
DEV = 0x80F00000
E.w32(0x192390, DEV); E.mu.mem_write(DEV + 0xB00, struct.pack('<4I', 0, 0, 1280, 720))
E.mu.mem_write(0x2FC6C8, F(0, 0, 0, 1, 0, 0, 0, 0, 1)); E.mu.mem_write(0x2FC6EC, b'\0')   # pos, fwd +x, up +z
th, tv = math.tan(math.radians(35)), math.tan(math.radians(35)) * 720 / 1280
corners = [(0, 0, 0)] + [(10, sy * 10 * th, sz * 10 * tv) for sy in (1, -1) for sz in (1, -1)]
E.mu.mem_write(0x2FC7FC, b''.join(F(*c) for c in corners))
def proj(p):   # reference projection: screen x right = -y (Halo y is left), y down = -z
    return 640 + (-p[1] / p[0]) / th * 640, 360 + (-p[2] / p[0]) / tv * 360
sc = []
E.stubs[0x181D50] = ('SetScissors', 3, lambda a: sc.append((a[0], a[1], struct.unpack('<4i', E.mem(a[2], 16)) if a[0] else None)) or 0)
drawn = []
E.stubs[0x0544D0] = ('lights', 4, lambda a: drawn.append((a, E.mu.reg_read(UC_X86_REG_EBX), list(sc))) or 0)
CEN = 0x80E00000
E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], b'\3'); E.call(S['popts_update'])
def light(c, r):
    sc.clear(); drawn.clear(); E.mu.mem_write(CEN, F(*c))
    E.mu.reg_write(UC_X86_REG_EBX, CEN)
    E.call(S['lsc_544d0'], args=(0x1234, struct.unpack('<I', F(r))[0], 7, 8))
    return drawn, list(sc), E.mu.reg_read(UC_X86_REG_ESP)
d, s2, sp = light((10, 0, 0), 1)
print('  centre light: draw args', [hex(x) for x in d[0][0]], 'ebx ok', d[0][1] == CEN, 'scissor at draw', d[0][2], 'after', s2[-1])
check('target got the 4 args + EBX, stack balanced (stdcall)', d[0][0] == (0x1234, struct.unpack('<I', F(1))[0], 7, 8) and d[0][1] == CEN and sp == 0x50F000)
r = d[0][2][0][2]
# expected conservative box of a radius-1 sphere at distance 10
check('centre light rect contains the sphere image and is small', r[0] < 640 - 64 and r[2] > 640 + 64 and r[0] > 500 and r[2] < 780 and r[1] < 360 - 64 and r[3] > 360 + 64)
check('scissor reset to the viewport after the draw', s2[-1] == (0, 0, None))
cx, cy = proj((10, 4, 1))
d, s2, sp = light((10, 4, 1), 0.5)
r = d[0][2][0][2]; print('  left/up light at screen (%.0f,%.0f): rect %s' % (cx, cy, r))
check('off-centre light rect contains its projected centre', r[0] < cx < r[2] and r[1] < cy < r[3] and (r[2] - r[0]) < 200)
d, s2, sp = light((0.5, 0, 0), 2)
check('light around the camera -> no scissor (full)', d[0][2] == [] and s2 == [])
d, s2, sp = light((10, -40, 0), 1)
r = d[0][2][0][2]; print('  off-screen right light rect', r)
check('off-screen light -> 1 px rect at the right edge', r == (1279, 256, 1280, 464))
E.mu.mem_write(0x2FC6EC, b'\1'); d, s2, sp = light((10, 0, 0), 1); E.mu.mem_write(0x2FC6EC, b'\0')
check('mirrored camera -> no scissor', d[0][2] == [] and s2 == [])
E.mu.mem_write(S['g_popts_on'], b'\0'); E.call(S['popts_update'])
d, s2, sp = light((10, 0, 0), 1)
check('gov2: ADAPTIVE QUALITY off -> light scissor still on (always-on)', d and d[0][2] != [] and sp == 0x50F000)
mk = E.mem(S['g_popts_mask'], 1); E.mu.mem_write(S['g_popts_mask'], b'\0'); E.call(S['popts_update'])
d, s2, sp = light((10, 0, 0), 1)
check('LSC masked off (perf_disable) -> straight through, no scissor calls', d and d[0][2] == [] and s2 == [] and sp == 0x50F000)
E.mu.mem_write(S['g_popts_mask'], mk); E.call(S['popts_update'])
E.stubs[0x0547A0] = ('spec', 4, lambda a: drawn.append((a, E.mu.reg_read(UC_X86_REG_EBX), list(sc))) or 0)
E.mu.mem_write(S['g_popts_on'], b'\1'); E.call(S['popts_update'])
sc.clear(); drawn.clear(); E.mu.reg_write(UC_X86_REG_EBX, CEN); E.mu.mem_write(CEN, F(10, 0, 0))
E.call(S['lsc_547a0'], args=(1, struct.unpack('<I', F(1))[0], 0, 0))
check('specular path scissored too', drawn and drawn[0][2] and drawn[0][2][0][0] == 1)
for a, tgt, n in ((0x93DA4, 0x544D0, 'lsc_544d0'), (0x93EE2, 0x547A0, 'lsc_547a0')):
    b = E.mem(a, 5); check('CALL @%x -> %s' % (a, n), b[0] == 0xE8 and a + 5 + struct.unpack('<i', b[1:])[0] == S[n])
print('== A1 spot-light cone bound (v2.11-perf12)')
import random
TAG = 0x80E10000; TAB = 0x2FCF64
def spot_tag(cut):
    E.mu.mem_write(TAG, bytes(0x40)); E.mu.mem_write(TAG + 0x14, F(cut)); E.mu.mem_write(TAG + 0x20, F(math.cos(cut)))
    E.mu.mem_write(TAG + 0x28, F(math.sin(cut)))
def entry(i, apex, d, r, cut=math.radians(45)):
    spot_tag(cut); n = math.sqrt(sum(x * x for x in d)); d = [x / n for x in d]
    E.mu.mem_write(TAB + i * 0x38, struct.pack('<I', TAG) + F(*apex) + F(*d) + bytes(0x18) + F(r))
    E.w32(0x2FCF60, i + 1); return d
def stock_sphere(apex, d, r, cut):     # 0x93C00's spot sphere
    if cut >= math.pi / 2: return apex, r
    if cut >= math.pi / 4: return [a + x * r * math.cos(cut) for a, x in zip(apex, d)], r * math.sin(cut)
    R = r / math.cos(cut); return [a + x * R for a, x in zip(apex, d)], R
def spot(apex, d, r, cut=math.radians(45), idx=0, fn='lsc_544d0', mask=0x13):
    E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], bytes([mask])); E.call(S['popts_update'])
    d = entry(idx, apex, d, r, cut); c, R = stock_sphere(apex, d, r, cut)
    sc.clear(); drawn.clear(); E.mu.mem_write(CEN, F(*c)); E.mu.reg_write(UC_X86_REG_EBX, CEN)
    k0 = E.r32(S['g_lsc_cone'])
    E.call(S[fn], args=(idx, struct.unpack('<I', F(R))[0], 0, 0))
    rect = drawn[0][2][0][2] if drawn and drawn[0][2] else None
    return rect, E.r32(S['g_lsc_cone']) - k0, d
def lit_points(apex, d, r, cut, n=4000):
    rnd = random.Random(7); a = [1, 0, 0] if abs(d[0]) < 0.9 else [0, 1, 0]
    u = [a[1] * d[2] - a[2] * d[1], a[2] * d[0] - a[0] * d[2], a[0] * d[1] - a[1] * d[0]]
    un = math.sqrt(sum(x * x for x in u)); u = [x / un for x in u]
    v = [d[1] * u[2] - d[2] * u[1], d[2] * u[0] - d[0] * u[2], d[0] * u[1] - d[1] * u[0]]
    for _ in range(n):
        al = cut * math.sqrt(rnd.random()) if rnd.random() < 0.7 else cut; ph = rnd.random() * 2 * math.pi
        s_ = r * (rnd.random() ** 0.5 if rnd.random() < 0.7 else 1.0)
        w = [math.cos(al) * dd + math.sin(al) * (math.cos(ph) * uu + math.sin(ph) * vv) for dd, uu, vv in zip(d, u, v)]
        yield [p + s_ * x for p, x in zip(apex, w)]
def contains(rect, apex, d, r, cut):
    bad = 0; seen = 0
    for p in lit_points(apex, d, r, cut):
        if p[0] < 0.01: continue
        x, y = proj(p)
        if not (0 <= x < 1280 and 0 <= y < 720): continue
        seen += 1
        if not (rect[0] - 1 <= x <= rect[2] + 1 and rect[1] - 1 <= y <= rect[3] + 1): bad += 1
    return bad, seen
def area(r): return (r[2] - r[0]) * (r[3] - r[1]) / (1280 * 720) if r else 1.0
# 1) marine flashlight seen from the side, 10 units ahead, beam to screen-right
ap, dd = (10, 3, 0), (0, -1, 0)
rs_, k, d = spot(ap, dd, 6, mask=0x03); rc, k2, _ = spot(ap, dd, 6)
b, n = contains(rc, ap, d, 6, math.radians(45))
print('  side flashlight: sphere rect %s (%.0f%%)  cone rect %s (%.0f%%)  lit samples %d outside %d' % (rs_, 100 * area(rs_), rc, 100 * area(rc), n, b))
check('side flashlight: cone rect holds every visible lit sample', b == 0 and n > 500)
check('side flashlight: cone used, rect inside the sphere rect, smaller', k2 == 1 and rc[0] >= rs_[0] and rc[2] <= rs_[2] and rc[1] >= rs_[1] and rc[3] <= rs_[3] and area(rc) < 0.8 * area(rs_))
# 2) spot beside the camera aimed sideways: its sphere reaches the camera plane (stock A1: full screen)
ap, dd = (2, -0.5, 0), (0, -1, 0)
rs_, k, d = spot(ap, dd, 6, mask=0x03); rc, k2, _ = spot(ap, dd, 6)
b, n = contains(rc, ap, d, 6, math.radians(45))
print('  beside-camera spot: sphere-only %s  cone %s (%.0f%%)  lit samples %d outside %d' % (rs_, rc, 100 * area(rc), n, b))
check('beside-camera spot: sphere-only = no scissor, cone = right part of the screen', rs_ is None and rc is not None and rc[0] > 800 and rc[2] == 1280 and b == 0 and n > 100)
# 3) own flashlight (apex at the eye, along the view): the cone covers the view
ap, dd = (0.02, -0.05, -0.05), (1, 0, 0)
rc, k2, _ = spot(ap, dd, 6)
print('  first-person flashlight: cone rect', rc, ' (%.0f%%)' % (100 * area(rc)))
check('first-person flashlight: no useful bound -> no scissor (full)', rc is None)
# 4) narrow spot (< 45 deg, Bungie's r/cos sphere) far away, and a 75 deg spot (Scorpion-like)
for cut, ap, dd, r_, nm in ((math.radians(15), (12, 2, 1), (1, -1, 0), 8, 'narrow 15 deg'), (1.309, (8, 0, 2), (0.3, 0.2, -1), 12, '75 deg down')):
    rs_, k, d = spot(ap, dd, r_, cut, mask=0x03); rc, k2, _ = spot(ap, dd, r_, cut)
    b, n = contains(rc or (0, 0, 1280, 720), ap, d, r_, cut)
    print('  %s: sphere %s (%.0f%%)  cone %s (%.0f%%)  samples %d outside %d' % (nm, rs_, 100 * area(rs_), rc, 100 * area(rc), n, b))
    check('%s: conservative, never larger than the sphere rect' % nm, b == 0 and n > 200 and area(rc) <= area(rs_) + 1e-9)
# 5) omni / disabled / bad index -> exactly the sphere path
ap, dd = (10, 3, 0), (0, -1, 0)
rs_, _, _ = spot(ap, dd, 6, math.pi, mask=0x03); ro, ko, _ = spot(ap, dd, 6, math.pi)
check('omni light (cutoff pi): sphere only, cone not used', ro == rs_ and ko == 0)
if 'OCC_gov_omni' in S:                                # task 036: the governor counts omni passes (the radius lever's only target)
    om = []
    for cut_, fn_ in ((math.pi, 'lsc_544d0'), (math.radians(45), 'lsc_544d0'), (math.pi, 'lsc_547a0'), (math.radians(30), 'lsc_547a0')):
        o0 = E.r32(S['OCC_gov_omni']); spot(ap, dd, 6, cut_, fn=fn_); om.append(E.r32(S['OCC_gov_omni']) - o0)
    oa_ = []
    for cut_, fn_ in ((math.pi, 'lsc_544d0'), (math.radians(45), 'lsc_544d0')):
        a0, b0 = E.r32(S['OCC_gov_oarea']), E.r32(S['OCC_gov_sarea']); spot(ap, dd, 6, cut_, fn=fn_); oa_.append((E.r32(S['OCC_gov_oarea']) - a0, E.r32(S['OCC_gov_sarea']) - b0))
    print('  omni / spot area deltas (1024 = viewport)', oa_)
    check('fix r1: an omni pass adds its scissor area to gov_oarea only, a spot pass to gov_sarea only', oa_[0][0] > 0 and oa_[0][1] == 0 and oa_[1][0] == 0 and oa_[1][1] > 0 and max(oa_[0][0], oa_[1][1]) <= 1024)
    print('  omni count deltas', om); check('task 036: gov_omni counts omni light passes (diffuse + specular), never spot passes', om == [1, 0, 1, 0])
kw = E.r32(S['g_lsc_cone']); rw, kw2, _ = spot(ap, dd, 6, math.radians(100))
check('wide spot (100 deg): sphere only (gov5: no reason counters)', kw2 == 0)
rs_, _, _ = spot(ap, dd, 6, mask=0x03); r0, k0_, _ = spot(ap, dd, 6, mask=0x0F)
check('POPT_CONE off (perf_disable 16): sphere only', r0 == rs_ and k0_ == 0)
E.w32(0x2FCF60, 0); E.mu.mem_write(S['g_popts_mask'], b'\x13'); E.call(S['popts_update'])
sc.clear(); drawn.clear(); E.mu.reg_write(UC_X86_REG_EBX, CEN); kk = E.r32(S['g_lsc_cone'])
E.call(S['lsc_544d0'], args=(0, struct.unpack('<I', F(4.24))[0], 0, 0))
check('index >= rendered-light count -> sphere only', E.r32(S['g_lsc_cone']) == kk)
rc, k2, _ = spot((2, -0.5, 0), (0, -1, 0), 6, fn='lsc_547a0', idx=5)
check('specular path (0x547A0) uses the cone too (entry 5)', k2 == 1 and rc is not None and rc[0] > 800)
check('stack balanced after the cone path', E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
BUF = 0x80E70000
if OLDP:                                            # the OLD page GOV / ADAPTIVE QUALITY / OCC lines
    def opts_lines():                                     # the GOV / ADAPTIVE QUALITY / OCC lines (stats_opts_line is C now: ov_opts_line): the real stats_build with no GPU / load sums
        g0 = E.r32(S['g_gt_n']); E.w32(S['g_gt_n'], 0)
        out = perf_only_lines(); E.w32(S['g_gt_n'], g0)
        return out
    E.w32(S['g_lgt_last_t'], 37); E.w32(S['g_lgt_last_us'], 150); L_ = opts_lines(); print('  overlay:', L_[:3])
    check('gov5 overlay: GOV line first, then ADAPTIVE QUALITY with LIGHT SC n a% T3.7% 150US M n N n  CONE n  VIS LATE (009: no SPEC SKIP; task 202: no SHD SC)',
          L_[0].startswith('GOV T') and ' MK ' in L_[0] and 'LIGHT SC 0 0% T3.7% 150US M0 N0  CONE 0' in L_[1] and 'SPEC SKIP' not in L_[1] and 'VIS LATE' in L_[1]
          and 'SHD SC' not in ' '.join(L_))
    check('gov5 overlay: removed fields gone (ATEST, cone reasons, CPU!, PERF OPTS label)', all(x not in ' '.join(L_) for x in ('ATEST', '(X', 'CPU!', 'PERF OPTS')))
    oo_ = E.mem(S['g_occ_on'], 1); E.mu.mem_write(S['g_occ_on'], b'\0'); E.w32(S['OCC_pf_cull_us'], 0); L_ = opts_lines()
    check('gov12 M0 OCC line with OCCLUSION CULLING OFF: "OCC OFF MTR 0 US" and none of the culler fields', 'OCC OFF MTR 0 US' in L_ and not any(' CPU ' in l and ' MS AVG' in l for l in L_))
    E.mu.mem_write(S['g_occ_on'], oo_)
E.w32(S['g_lgt_last_t'], 0xFFFFFFFF)
E.w32(0x2FCF60, 0)
print('== task 202: the asm object-shadow module (44_shadows) is gone; task 201: the 4 sites belong to the C module (tests/emu_shadows.py)')
def _call_to(a_): b_ = E.mem(a_, 5); return a_ + 5 + struct.unpack('<i', b_[1:])[0] if b_[0] == 0xE8 else None
check('task 201: CALL @0x5B151 / 0x6AB70 / 0x6AB78 / 0x6B04B -> shd_t_walk / shd_t_blur / shd_t_texsel / shd_t_rdraw (features/shadows thunks)',
      (_call_to(0x5B151), _call_to(0x6AB70), _call_to(0x6AB78), _call_to(0x6B04B)) == (S['shd_t_walk'], S['shd_t_blur'], S['shd_t_texsel'], S['shd_t_rdraw']))
check('shadow-module symbols gone (shd_wrap st_blur shd_texsel shd_noblur st_rdraw g_shd_*, k_tclip lsc_tpl lsc_tmode); light clip kept (lgt_rdraw lgt_volume scis_n)',
      not any(k_ in S for k_ in ('shd_wrap', 'st_blur', 'shd_texsel', 'shd_noblur', 'st_rdraw', 'g_shd_cur', 'g_shd_live', 'g_shd_sc', 'g_shd_tcyc',
                                 'k_tclip', 'lsc_tpl', 'lsc_tmode', 's_po_shd'))
      and all(k_ in S for k_ in ('lgt_rdraw', 'lgt_volume', 'scis_n', 'shd_pre', 'rd_any')))
import random
VB = 0x80E60000; VBO = 0x80E78000; DESC = 0x80E79000; IDX = 0x80E7A000; LST = 0x27CBA8
dr = []
E.stubs[0x07A3D0] = ('rdraw', 3, lambda a: dr.append(a) or 0)
E.mu.mem_write(S['set_pstats'], b'\0'); E.mu.mem_write(S['g_gmark'], b'\0')
print('== A1b light receivers triangle-clipped (v2.11-perf25)')
seen = []
E.stubs[0x0544D0] = ('lights', 4, lambda a: seen.append((E.mem(S['g_lgt_cur'], 1)[0], list(sc))) or 0)
def lpass(tris, c=None, r=None, apex=None, d=None, cut=None, live=1, mask=0x7F):
    E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], bytes([mask])); E.call(S['popts_update'])
    E.mu.mem_write(S['g_lgt_live'], bytes([live])); seen.clear(); sc.clear()
    if apex is None:
        E.w32(0x2FCF60, 0); E.mu.mem_write(CEN, F(*c)); R = r
    else:
        d = entry(0, apex, d, r, cut); c, R = stock_sphere(apex, d, r, cut); E.mu.mem_write(CEN, F(*c))
    E.mu.reg_write(UC_X86_REG_EBX, CEN)
    E.call(S['lsc_544d0'], args=(0, struct.unpack('<I', F(R))[0], 0, 0))
    after = E.mem(S['g_lgt_cur'], 1)[0]
    cur = seen[0][0] if seen else None
    # the receiver draw, as the pass would issue it (state the pass left)
    verts = [v for t in tris for v in t]
    E.mu.mem_write(VB, b''.join(F(*v) + bytes(20) for v in verts))
    E.w32(VBO + 4, VB & 0x7FFFFFFF); E.mu.mem_write(DESC, struct.pack('<H', 1) + bytes(14)); E.w32(DESC + 0x10, VBO)
    E.mu.mem_write(IDX, struct.pack('<%dH' % len(verts), *range(len(verts))))
    IBH = 0x80E7C000; E.w32(IBH + 4, IDX); E.w32(0x27FBB0, IBH); E.w32(LST + 3 * 12, 0)
    E.mu.mem_write(S['g_lgt_cur'], bytes([cur or 0])); E.mu.mem_write(S['lsc_tcur'], b'\0')
    sc.clear(); dr.clear(); E.w32(S['g_clip_frame'], 0)
    E.call(S['rd_any'], eax=len(tris), args=(3, 0, DESC))
    E.mu.mem_write(S['g_lgt_cur'], b'\0')
    q = sc[0][2] if sc and sc[0][0] else None
    return cur, after, q, list(dr), E.mu.reg_read(UC_X86_REG_ESP), d
def samples(tris, inside, n=4000):
    rnd = random.Random(3); pts = []
    for t in tris:
        for _ in range(n):
            a_, b_ = rnd.random(), rnd.random()
            if a_ + b_ > 1: a_, b_ = 1 - a_, 1 - b_
            p_ = [t[0][k] + a_ * (t[1][k] - t[0][k]) + b_ * (t[2][k] - t[0][k]) for k in range(3)]
            if inside(p_) and p_[0] > 0.05:
                x_, y_ = proj(p_)
                if 0 <= x_ <= 1280 and 0 <= y_ <= 720: pts.append((x_, y_))
    return pts
def holds(q, pts): return all(q[0] - 1 <= x_ <= q[2] + 1 and q[1] - 1 <= y_ <= q[3] + 1 for x_, y_ in pts)
ground = [((2, -12, -1), (30, -12, -1), (16, 14, -1))]
# omni light, sphere r 2 at (10, 3, 0)
oc, orr = (10, 3, 0), 2.0
cur, after, q, d2, sp, _ = lpass(ground, c=oc, r=orr)
pts = samples(ground, lambda p_: sum((p_[k] - oc[k]) ** 2 for k in range(3)) <= orr * orr)
print('  omni r2 over a big ground triangle: rect', q, '(%.1f%%)' % (100 * area(q) if q else 100), 'lit samples', len(pts))
check('omni: clip active during the pass, off after; drawn; rect holds every lit sample, small', cur == 1 and after == 0 and len(d2) == 1 and q and holds(q, pts) and len(pts) > 20 and area(q) < 0.05 and sp == 0x50F000)
far_ = [((10, -9, -1), (12, -9, -1), (11, -11, -1))]
cur, after, q, d2, sp, _ = lpass(far_, c=oc, r=orr)
check('omni: triangle outside the light cube -> draw skipped (ret 0xC)', d2 == [] and q is None and sp == 0x50F000)
E.mu.mem_write(S['g_cpu_bound'], b'\1')
cur, after, q, d2, sp, _ = lpass(far_, c=oc, r=orr)
check('v2.11-perf31 CPU-bound -> no clip (outside triangle drawn, no rect)', len(d2) == 1 and q is None and sp == 0x50F000)
E.mu.mem_write(S['g_cpu_bound'], b'\0'); E.w32(S['gov_clip_budget'], 0)
cur, after, q, d2, sp, _ = lpass(far_, c=oc, r=orr)
check('clip budget used up this frame -> no clip', len(d2) == 1 and q is None)
E.w32(S['gov_clip_budget'], 0x7FFFFFFF); E.w32(S['g_clip_frame'], 0)
cur, after, q, d2, sp, _ = lpass(ground, c=oc, r=orr, live=0)
check('BACK+RIGHT off -> no light clip (straight through)', cur == 0 and len(d2) == 1 and q is None)
cur, after, q, d2, sp, _ = lpass(ground, c=oc, r=orr, mask=0x3F)
check('perf_disable 64 -> no light clip', cur == 0 and len(d2) == 1 and q is None)
# warthog headlight: cutoff exactly 90 deg, apex ahead-right, pointing forward (+x)
ap, dd = (6, -2, 0.5), (1, 0, 0)
h0 = E.r32(S['g_lsc_hemi'])
E.stubs[0x0544D0] = ('lights', 4, lambda a: drawn.append((a, E.mu.reg_read(UC_X86_REG_EBX), list(sc))) or 0)
rect_h, kh, _ = spot(ap, dd, 8, math.pi / 2, mask=0x13)
E.stubs[0x0544D0] = ('lights', 4, lambda a: seen.append((E.mem(S['g_lgt_cur'], 1)[0], list(sc))) or 0)
pts = []
print('  90-deg sphere-path rect', rect_h, 'cone', kh, 'hemi', E.r32(S['g_lsc_hemi']) - h0)
check('90-deg light: hemisphere bound used (CONE counts it; this one covers the view)', kh == 1 and E.r32(S['g_lsc_hemi']) == h0 + 1)
E.stubs[0x0544D0] = ('lights', 4, lambda a: drawn.append((a, E.mu.reg_read(UC_X86_REG_EBX), list(sc))) or 0)
rs_, _, _ = spot((20, 0, 0), (0, 1, 0), 4, math.pi / 2, mask=0x03); rh, kh2, _ = spot((20, 0, 0), (0, 1, 0), 4, math.pi / 2, mask=0x13)
print('  90-deg lamp ahead pointing left: sphere', rs_, 'hemisphere', rh)
check('90-deg lamp: hemisphere rect = left half of the sphere rect', kh2 == 1 and rh and rs_ and rh[2] <= (rs_[0] + rs_[2]) / 2 + 4 and rh[0] <= rs_[0] + 1)
E.stubs[0x0544D0] = ('lights', 4, lambda a: seen.append((E.mem(S['g_lgt_cur'], 1)[0], list(sc))) or 0)
cur, after, q, d2, sp, dv = lpass(ground, apex=ap, d=dd, r=8, cut=math.pi / 2)
lit = lambda p_: sum((p_[k] - ap[k]) ** 2 for k in range(3)) <= 64 and sum((p_[k] - ap[k]) * dv[k] for k in range(3)) >= 0
pts = samples(ground, lit)
print('  90-deg headlight: rect', q, '(%.1f%%)' % (100 * area(q) if q else 100), 'lit samples', len(pts))
check('90-deg light: clip on, rect holds every lit (front-hemisphere) sample', cur == 1 and q and holds(q, pts) and len(pts) > 50 and sp == 0x50F000)
behind = [((2, -3, -1), (4.5, -3, -1), (3, 0, -1))]
cur, after, q, d2, sp, _ = lpass(behind, apex=ap, d=dd, r=8, cut=math.pi / 2)
check('90-deg light: ground only behind the lamp -> skipped', d2 == [] and sp == 0x50F000)
# 30-deg spot
cur, after, q, d2, sp, dv = lpass(ground, apex=(4, 2, 0.5), d=(1, 0.2, -0.3), r=12, cut=math.radians(30))
ca = math.cos(math.radians(30))
def lit30(p_):
    w_ = [p_[k] - (4, 2, 0.5)[k] for k in range(3)]; n_ = math.sqrt(sum(x_ * x_ for x_ in w_))
    return n_ <= 12 and n_ > 0 and sum(w_[k] * dv[k] for k in range(3)) / n_ >= ca
pts = samples(ground, lit30)
print('  30-deg spot: rect', q, '(%.1f%%)' % (100 * area(q) if q else 100), 'lit samples', len(pts))
check('30-deg spot: rect holds every lit sample', cur == 1 and q and holds(q, pts) and len(pts) > 50)
print('== gov3 governor: levers linked to the work they reduce (src/gov.c via gov_step)')
TPU = 1400
E.w32(S['OCC_gov_tsc_us'], TPU)
E.mu.mem_write(0x2DEA24, struct.pack('<H', 0)); E.w32(S['g_loading_override'], 0)
GL = S['OCC_gov_lv']
_SPEC = [0, 0]                                       # task 009: OR of GL_SPEC (lever 3) after every governor frame, frames run
def lvs(): return tuple(E.r32(GL + 4 * i) for i in range(5))
def gframes(secs, model, fps60=1, occ=1, light=1, active=True, meters=None, phases=None, lossy=None, omni=2):
    # model(lv5) -> (cpu_ms, gpu_ms, gpu_wait_ms); meters(lv5) -> (culler_us, lightclip_us); phases(lv5) -> {GM idx: us}
    E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], bytes([0xBF if light == 2 else 0xFF if light else 0x7F])); E.call(S['popts_update'])   # (light 2: ADAPTIVE QUALITY on, light clip off)
    E.mu.mem_write(S['g_occ_on'], bytes([2 if occ else 0])); E.mu.mem_write(S['set_fps'], bytes([fps60]))
    E.mu.mem_write(0x2DEA24, struct.pack('<H', 0 if active else 2))
    seen = []
    for k in range(int(secs * 40)):
        lv = lvs()
        cpu, gpu, gw = model(lv)
        mo, ml = meters(lv) if meters else (0, 0)
        from pf_ids import qid as _qid0
        E.w32(S['OCC_pf_cyc'] + 4 * _qid0(S, 'CULL'), int(mo * TPU)); E.w32(S['g_lgt_last_us'], int(ml))   # (#339: the culler's meter is pf_cyc[CULL], read by the frame close; the asm no longer computes gov_meter[0])
        if lossy and 'OCC_gov_cyc_ip' in S:          # gov10e meters: (ip us, particle us at the current thinning, [tick-detail class us x5])
            lo_ = lossy(lv); ip_, pt_, cl_ = lo_[:3]
            if len(lo_) > 3 and 'OCC_aip_full' in S:
                for c_, us_ in enumerate(lo_[3]): E.w32(S['OCC_aip_full'] + 4 * c_, (E.r32(S['OCC_aip_full'] + 4 * c_) + int(us_ * TPU)) & 0xffffffff)
            E.w32(S['OCC_gov_cyc_ip'], (E.r32(S['OCC_gov_cyc_ip']) + int(ip_ * TPU)) & 0xffffffff)
            E.w32(S['OCC_gov_cyc_ptl'], (E.r32(S['OCC_gov_cyc_ptl']) + int(pt_ * TPU)) & 0xffffffff)
            for c_, us_ in enumerate(cl_): E.w32(S['OCC_tkd_full'] + 4 * c_, (E.r32(S['OCC_tkd_full'] + 4 * c_) + int(us_ * TPU)) & 0xffffffff)
        if 'OCC_gov_omni' in S:                                                             # task 036: omni light passes drawn (+ their area)
            E.w32(S['OCC_gov_omni'], E.r32(S['OCC_gov_omni']) + omni); E.w32(S['OCC_gov_oarea'], E.r32(S['OCC_gov_oarea']) + omni * 250)
        if phases and k % 8 == 0:
            ph = phases(lv)
            for i in range(25): E.w32(S['OCC_gov_ph'] + 4 * i, int(ph.get(i, 0)))
            E.w32(S['OCC_gov_ph_new'], 1)
        busy = max(cpu, gpu)
        per = 16.683
        frame = max(per * (1 if fps60 else 2), -(-busy // per) * per)
        if gw is None:                                # BUG-018: the CPU blocks on the GPU for what the GPU runs past
            tg_ = per * (1 if fps60 else 2)           # the CPU / the target (push buffer, flip); else the limiter waits
            gw = (frame - max(cpu, tg_)) if gpu > max(cpu, tg_) else 0
        E.w32(S['g_wait_all'], (E.r32(S['g_wait_all']) + int((frame - cpu) * 1000 * TPU)) & 0xffffffff)
        E.w32(S['g_gw_gpu'], (E.r32(S['g_gw_gpu']) + int(gw * 1000 * TPU)) & 0xffffffff)
        E.w32(S['g_gpu_fr_us'], int(gpu * 1000))
        E.call(S['gov_step'], eax=int(frame * 1000 * TPU))
        seen.append(lvs())
        _SPEC[0] |= E.r32(GL + 12); _SPEC[1] += 1
    return seen
def reset_gov():
    E.call(S['OCC_gov_reset'])
    gframes(0.2, lambda l: (5, 5, 0), active=False)
reset_gov()
s = gframes(6, lambda l: (10, 20 - 1.6 * l[2], 6))
print('  A 60 FPS GPU-bound (light radius helps):', s[-1], 'bottleneck', E.r32(S['OCC_gov_last_bn']))
check('A: GPU-bound at 60 -> light radius sheds until under 92% of 16.7 ms, culler untouched', s[-1][0] == 0 and s[-1][2] >= 3 and E.r32(S['OCC_gov_last_bn']) == 2)
check('A: radius level -> g_gov_lv + radius scale 1 - n/8', E.r32(S['g_gov_lv']) == s[-1][2] and abs(struct.unpack('<f', E.mem(S['g_gov_rs'], 4))[0] - (1 - 0.125 * s[-1][2])) < 1e-6)
reset_gov()
s = gframes(10, lambda l: (10, 20, 6))
print('  B GPU-bound, shedding does not help: levels seen', sorted(set(s)))
check('B: a shed that does not help is reverted (mostly at 0)', s[-1][2:] == (0, 0, 0) and sum(1 for x in s if any(x)) < 0.25 * len(s))
reset_gov()
s = gframes(8, lambda l: (19 - 1.2 * l[0], 12, 0), meters=lambda l: (3000 - 700 * l[0], 0))
print('  C 60 FPS CPU-bound, culler meter 3 ms (a culler shed would help):', s[-1], 'allow 0x%x' % E.r32(S['OCC_gov_allow']))
check('C: gov12 M0: the governor never sheds the culler (lever 0 = reserved GL_OCC stays 0, allow bit 0 never set)', all(x[0] == 0 for x in s) and not (E.r32(S['OCC_gov_allow']) & 1))
check('C: ... and the meter still reads the culler: pf_us[CULL] (the one value, #339) = the cycles of the frame in us (3 ms)', E.r32(S['OCC_pf_cull_us']) == 3000)
check('C: ... no visible lever while CPU-bound', s[-1][2:] == (0, 0, 0))
from pf_ids import qid as _qid1
_pc = S['OCC_pf_cyc'] + 4 * _qid1(S, 'CULL')
E.mu.mem_write(S['g_occ_on'], b'\0'); E.w32(S['OCC_occ_valid'], 0); E.w32(_pc, 0); E.w32(S['OCC_pf_cull_us'], 99)
E.call(S['OCC_occ_cull_ranges']); E.call(S['OCC_occ_draw'], args=(0x80EF0A00, 3, 0x80EF0A00, 16, 0)); E.call(S['OCC_occ_obj_rect'], args=(0x80EF0A00, 0x80EF0A00, 0x80EF0A00))   # (#339: the culler's entry points with the culler OFF: no span books)
off_cyc = E.r32(_pc)
E.call(S['gov_step'], eax=int(20000 * TPU))
check('gov12 M0: OCCLUSION CULLING OFF -> meter 0: the real entry points (occ_cull_ranges, occ_draw, occ_obj_rect) book no culler cycles, and the frame close then reads pf_us[CULL] 0 (was 99)', off_cyc == 0 and E.r32(S['OCC_pf_cull_us']) == 0)
E.mu.mem_write(S['g_occ_on'], b'\2')
reset_gov(); E.w32(GL, 3)
s = gframes(1, lambda l: (19, 12, 0), meters=lambda l: (3000, 0))
check('gov12 M0: a culler level poked into lever 0 is forced back to 0 (inert slot)', s[0][0] == 0 and all(x[0] == 0 for x in s))
E.mu.mem_write(GL, struct.pack('<5I', 0, 0, 3, 0, 0))
for k_ in ('OCC_gov_cs_lv', 'OCC_gov_cs_ptl', 'OCC_gov_tl_lv'):
    if k_ in S: E.w32(S[k_], 0)                   # (D left the gov10 CPU stage shed; E is about the gov3 levers)
if 'OCC_gov_cl_lv' in S: E.mu.mem_write(S['OCC_gov_cl_lv'], bytes(12))
s = gframes(24, lambda l: (6, 6, 0))
il = next(i for i, x in enumerate(s) if x[2] < 3)
print('  E restore (first light step):', il, s[-1], 'cs', E.r32(S['OCC_gov_cs_lv']) if 'OCC_gov_cs_lv' in S else '-')
check('E: load gone -> restored (the light radius steps back; gov12 M0: no culler part)', s[-1] == (0, 0, 0, 0, 0) and il < len(s))
reset_gov()
s = gframes(4, lambda l: (25, 25, 0), occ=0, light=2)
check('F: culling off + ADAPTIVE QUALITY GOV off -> only the light clip may move, visible levers stay 0', s[-1][0] == 0 and s[-1][2:] == (0, 0, 0))
reset_gov()
s = gframes(4, lambda l: (25, 25, 0), active=False)
check('G: main menu / loading -> frozen', s[-1] == (0, 0, 0, 0, 0))
reset_gov()
s = gframes(6, lambda l: (12, 25 - 2 * l[2], 6), fps60=0)
check('H: 30 FPS target: 25 ms GPU is fine (no shed)', s[-1] == (0, 0, 0, 0, 0) and E.r32(S['OCC_gov_last_target']) == 33333)
reset_gov()
s = gframes(12, lambda l: (55 - [0, 0.5, 6.0][l[1]], 33, 0), fps60=0, meters=lambda l: (0, 4000 - 2000 * l[1]))
print('  I stock-CPU 55 ms, light-clip step 1 ~1%, step 2 -11% (gov12 M0: re-targeted from the culler to GL_LTRI):', s[-1], 'probes', E.r32(S['OCC_gov_probes']))
check('I: gov2e shed chain: a small zero-visual-cost step goes deeper until it pays (light clip level 2)', s[-1][1] == 2 and all(x[0] == 0 for x in s))
check('I: visible levers not touched while CPU levers help', s[-1][2:] == (0, 0, 0))
reset_gov()
s = gframes(12, lambda l: (55 + [0, 0.2, 3][l[1]], 33, 0), fps60=0, meters=lambda l: (0, 4000))
print('  J light-clip levels over time:', {k: sum(1 for x in s if x[1] == k) for k in range(3)})
check('J: chain that gets worse -> back to the start level (mostly at 0)', sum(1 for x in s if x[1] == 0) > 0.7 * len(s))
reset_gov()
s = gframes(10, lambda l: (10, 21 - 1.8 * l[4], 6), phases=lambda l: {6: 1500, 7: 4000 - 900 * l[4], 9: 4000 - 900 * l[4], 10: 800})
print('  K GPU-bound, decals the biggest phase:', s[-1])
fv = next(x for x in s if x[2] or x[4])
check('K: gov3 phase link: DEC1 + DEC2 biggest -> decal LOD sheds first (task 036: the light radius may follow - lights draw)', s[-1][4] >= 2 and fv[4] == 1 and fv[2] == 0 and s[-1][3] == 0)
if 'OCC_gov_cl_lv' in S:
    CS = lambda: E.r32(S['OCC_gov_cs_lv'])
    CL = lambda: tuple(E.r32(S['OCC_gov_cl_lv'] + 4 * i) for i in range(3))
    KEEP = [1.0, 0.75, 0.5, 1 / 3, 0.25]
    DIV = [[1, 1, 1, 1, 1], [2, 1, 1, 1, 1], [3, 2, 1, 1, 1], [4, 3, 2, 2, 1], [4, 4, 3, 2, 2]]
    def lossy_model(ip_us, ptl_us, tl_us):          # tl_us: full-rate class costs; returns (lossy meters fn, CPU saved fn)
        def met(l):
            c = CL(); return (ip_us if not c[0] else 0, ptl_us * KEEP[c[1]], tl_us)
        def saved():
            c = CL(); return (ip_us if c[0] else 0) + ptl_us * (1 - KEEP[c[1]]) + sum(u * (1 - 1 / DIV[c[2]][k]) for k, u in enumerate(tl_us)) / 1000.0 * 1000
        return met, lambda: saved() / 1000.0
    reset_gov(); E.w32(S['OCC_gov_sig_def'], 5)
    met, sv = lossy_model(4000, 3000, [2000, 800, 0, 0, 0])
    trace = []
    # (task 106b: 45 -> 38 ms - 45 ms minus every lossy gain (8.4 ms) stays over 33.3: out of reach, nothing would be shed; 38 is in reach)
    def mdl(l): c = CL(); trace.append(c); return (38 - sv(), 20, 0)
    s = gframes(16, mdl, fps60=0, occ=0, light=2, lossy=met)
    print('  L lossy CPU levers, CPU-bound 38 ms at 30 (ip 4 ms, particles 3 ms, tick classes 2 / 0.8 ms):', CL(), 'est', [E.r32(S['OCC_gov_cl_est'] + 4 * i) for i in range(3)], 'sig', E.r32(S['OCC_gov_sig_last']))
    first = next(c for c in trace if any(c))
    check('L (106e): an LOD lever first (tick detail, its 1 ms estimate the largest); interpolation (4 ms metered) is NEVER shed (owner 11-16)',
          first[0] == 0 and first[2] == 1 and all(c[0] == 0 for c in trace))
    check('L: every lossy step worth >= 2% of the frame taken while CPU-bound over (particles >= 2, tick detail >= 1), interpolation 0',
          CL()[0] == 0 and CL()[1] >= 2 and CL()[2] >= 1)
    check('L: particle / tick switches follow the levels; 106e: no interpolation switch any more (gov_cs_ip gone)',
          'OCC_gov_cs_ip' not in S and E.r32(S['OCC_gov_cs_ptl']) == CL()[1] and E.r32(S['OCC_gov_tl_lv']) == CL()[2])
    check('L: no visible GPU lever while CPU-bound', s[-1][2:] == (0, 0, 0))
    lv_at = CL(); trace.clear()
    s = gframes(30, lambda l: (trace.append(CL()) or (18, 20, 0)), fps60=0, occ=0, light=2, lossy=lambda l: (300, 100, [0] * 5))
    check('L: load gone -> lossy levers restored (2 s each)', CL() == (0, 0, 0))
    # P: insignificant savings -> nothing shed, declined counted
    reset_gov(); d0 = E.r32(S['OCC_gov_declined'])
    met, sv = lossy_model(300, 200, [100, 0, 0, 0, 0])
    s = gframes(8, lambda l: (33 - sv(), 20, 0), fps60=0, occ=0, light=2, lossy=met)   # (106b: 34 -> 33 ms: 34 - 0.4 is out of reach)
    print('  P CPU-bound 33 ms, tiny lossy savings (0.3 / 0.05 / 0.05 ms): levels', CL(), 'declined', E.r32(S['OCC_gov_declined']) - d0)
    check('P: gov10e lossy steps that would not help significantly are not taken', CL() == (0, 0, 0) and E.r32(S['OCC_gov_declined']) > d0)
    # Q: the GPU is right behind: the effective gain is capped at CPU - GPU
    reset_gov()
    met, sv = lossy_model(4000, 8000, [0] * 5)          # (106e: particles 8 ms - 2 ms first step - replace the retired interpolation step)
    trace.clear()
    s = gframes(10, lambda l: (trace.append(CL()) or (36 - sv(), 35.6, 0)), fps60=0, occ=0, light=2, lossy=met)
    print('  Q CPU 36 / GPU 35.6 ms: levels', CL(), 'out of reach', E.r32(S['OCC_gov_unr']))
    check('Q: both sides over and close: the CPU step gets half credit (particles taken), the GPU limits the rest (106b: no GPU-limit evidence - the CPU '
          'never waits on the GPU - so the GPU side is not judged for reachability: in reach); interpolation never', CL()[1] >= 1 and CL()[0] == 0 and E.r32(S['OCC_gov_unr']) == 0)
    reset_gov()
    met, sv = lossy_model(4000, 8000, [0] * 5)
    s = gframes(10, lambda l: (36 - sv(), 31, 0), fps60=0, occ=0, light=2, lossy=met)
    print('  Q2 CPU 36 / GPU 31 ms (GPU over the aim, 5 ms behind): levels', CL(), 'est ptl', E.r32(S['OCC_gov_cl_est'] + 4))
    check('Q2: particles shed (2 ms a step, frame can lose 5 ms); interpolation (4 ms metered) never', CL()[1] >= 1 and CL()[0] == 0)
    # R: restore held while giving the step back would go over
    reset_gov()
    met, sv = lossy_model(0, 16000, [0] * 5)           # (106e: particles 16 ms, 4 ms per step to level 2)
    s = gframes(6, lambda l: (38 - sv(), 20, 0), fps60=0, occ=0, light=2, lossy=met)   # (106b: 42 -> 38: in reach)
    lvR = CL()[1]
    check('R: setup - particles shed to level 2 (4 ms a step)', lvR == 2)
    h0 = E.r32(S['OCC_gov_cs_held'])
    s = gframes(12, lambda l: (25, 20, 0), fps60=0, occ=0, light=2, lossy=lambda l: (0, 0, [0] * 5))
    print('  R under (25 ms of 33.3) but the step back costs 6 ms: levels', CL(), 'held windows', E.r32(S['OCC_gov_cs_held']) - h0)
    check('R: gov10e restore held while CPU + cost > 85% of the target', CL()[1] == lvR and E.r32(S['OCC_gov_cs_held']) > h0)
    s = gframes(12, lambda l: (20, 18, 0), fps60=0, occ=0, light=2, lossy=lambda l: (0, 0, [0] * 5))
    check('R: ... and given back once it fits', CL()[1] == 0)
    # S: GPU-bound (not under) with the CPU idle -> the CPU-only lossy step comes back (HW telem78)
    reset_gov()
    met, sv = lossy_model(0, 8000, [0] * 5)
    s = gframes(6, lambda l: (32.5 - sv(), 20, 0), fps60=0, occ=0, light=2, lossy=met)   # (106e: particles 2 ms -> 30.5 ms, one step)
    check('S: setup - particles shed one step', CL()[1] == 1)
    s = gframes(8, lambda l: (15, 29, 0), fps60=0, occ=0, light=2, lossy=lambda l: (0, 0, [0] * 5))
    print('  S GPU-bound 29 ms (over 80%) with the CPU at 15 ms: levels', CL())
    check('S: gov10e GPU-bound with CPU room -> the particle step given back (CPU 15 + 2 stays under the GPU)', CL()[1] == 0)
    # T: AI perception: only drawn far actors (class 3, 6 ms full rate): the first level is worth nothing -> jump to 3
    if 'OCC_aip_full' in S:
        reset_gov()
        CL4 = lambda: tuple(E.r32(S['OCC_gov_cl_lv'] + 4 * i) for i in range(4))
        def aim_(l):
            c = CL4(); return (37 - 6 * (1 - 1 / DIV[c[3]][3]), 20, 0)   # (106b: 45 -> 37 ms: in reach)
        s = gframes(6, aim_, fps60=0, occ=0, light=2, lossy=lambda l: (0, 0, [0] * 5, [0, 0, 0, 6000, 0]))
        print('  T AI perception, only drawn-far actors (6 ms at full rate): levels', CL4(), 'ai lv', E.r32(S['OCC_gov_ai_lv']))
        check('T: gov10f the lever jumps straight to the first level that is worth it (AI 3: drawn >= 40 every 2nd tick)', CL4()[3] >= 3 and E.r32(S['OCC_gov_ai_lv']) == CL4()[3])
    # U: gov10f keep the culler: shedding it would make the GPU the limit -> lossy CPU levers instead (gov12 M0: lever 0 is
    # inert now - this stays as the check that a big culler meter makes the lossy levers move, never the culler)
    reset_gov()
    met, sv = lossy_model(3000, 0, [0] * 5)
    s = gframes(8, lambda l: (40 - sv() - 1.25 * l[0], 37 + 1.0 * l[0], 0), fps60=0, occ=1, light=2, meters=lambda l: (5000 - 1250 * l[0], 0), lossy=met)
    print('  U CPU 40 / GPU 37 ms, culler costs 5 ms CPU and saves ~4 ms GPU: culler', s[-1][0], 'lossy', CL(), 'out of reach', E.r32(S['OCC_gov_unr']))
    check('U: gov10f the culler stays on (off = GPU-bound at 41 ms); 106b: GPU 37 ms > 33.3 = out of reach -> no interpolation shed either (106e: never)',
          all(x[0] == 0 for x in s) and CL()[0] == 0)
    reset_gov()
    s = gframes(16, lambda l: (30 + 1.4 * (4 - l[0]), 30 + 2.0 * l[0], 0), fps60=0, occ=1, light=2, meters=lambda l: (1400 * (4 - l[0]), 0))
    print('  U2 culler trade (CPU 30 + 1.4 per level on, GPU 30 + 2 per level off; the old balance point was level 2): levels seen', sorted(set(x[0] for x in s)))
    check('U2: gov12 M0: no culler trade any more - the culler stays fully on (lever 0 never moves; r3: the player owns OFF)', all(x[0] == 0 for x in s))
    # O: a step that makes the CPU worse is undone, retries back off
    reset_gov(); cs = []
    met, sv = lossy_model(4000, 3000, [0] * 5)
    s = gframes(20, lambda l: (cs.append(CS()) or (37 + 3 * CS(), 20, 0)), fps60=0, occ=0, light=2, lossy=met)   # (106b: 40 -> 37: in reach)
    print('  O CPU-bound 37 ms, each step makes it worse: levels', {k: sum(1 for x in cs if x == k) for k in range(6)}, 'undone', E.r32(S['OCC_gov_cs_undone']), 'kept', E.r32(S['OCC_gov_cs_kept']))
    check('O: gov10c a lossy step that makes the CPU time worse is undone, retries back off (mostly at 0)', sum(1 for x in cs if x == 0) > 0.8 * len(cs) and E.r32(S['OCC_gov_cs_kept']) == 0 and E.r32(S['OCC_gov_cs_undone']) <= 6)
    E.w32(S['OCC_gov_cs_en'], 0); reset_gov()
    s = gframes(6, lambda l: (45, 20, 0), fps60=0, occ=0, light=2, lossy=met)
    check('gov_cs_en 0: no lossy CPU lever', CS() == 0); E.w32(S['OCC_gov_cs_en'], 1)
    print('== gov10 particle thinning (ptl_new_wrap)')
    for site in (0x08A152, 0x112BE1):
        b = E.mem(site, 5); check('CALL @%06x -> ptl_new_wrap' % site, b[0] == 0xE8 and site + 5 + struct.unpack('<i', b[1:])[0] == S['ptl_new_wrap'])
    made = []
    E.stubs[0x10E8B0] = ('particle_new', 0, lambda a: made.append(1) or 0x1234)
    res = {}
    for lvp in range(5):
        E.w32(S['OCC_gov_cs_ptl'], lvp); made.clear()
        for k in range(24): E.call(S['ptl_new_wrap'])
        res[lvp] = len(made)
    E.w32(S['OCC_gov_cs_ptl'], 0); del E.stubs[0x10E8B0]
    check('particles kept of 24 at levels 0-4: 24 / 18 / 12 / 8 / 6', res == {0: 24, 1: 18, 2: 12, 3: 8, 4: 6}, )
if 'rm_lod_wrap' in S:
    print('== gov10 object detail lever (model LOD bias at the render_objects call sites)')
    for site in (0x05B3AC, 0x05B420):
        b = E.mem(site, 5); check('CALL @%06x -> rm_lod_wrap' % site, b[0] == 0xE8 and site + 5 + struct.unpack('<i', b[1:])[0] == S['rm_lod_wrap'])
    got = []
    E.stubs[0x0A26B0] = ('render_model', 0, lambda a: got.append((struct.unpack('<f', E.mem(E.mu.reg_read(UC_X86_REG_ESP) + 4, 4))[0], E.mu.reg_read(UC_X86_REG_EAX), E.mu.reg_read(UC_X86_REG_ECX), E.mu.reg_read(UC_X86_REG_EDX))) or 0)
    sizes = {}
    for lvo in range(5):
        E.w32(S['OCC_gov_odt_en'], 1); reset_gov(); E.w32(GL + 24, lvo); gframes(0.05, lambda l: (5, 5, 0))
        got.clear(); E.mu.reg_write(UC_X86_REG_EDX, 0x1234); E.call(S['rm_lod_wrap'], eax=0x5678, ecx=0x9ABC, args=(struct.unpack('<I', struct.pack('<f', 100.0))[0],))
        sizes[lvo] = got[0]
    print('   ', {k: round(v[0], 2) for k, v in sizes.items()})
    check('size x 1 / .8 / .64 / .5 / .4 by level, EAX / ECX / EDX arguments untouched', [round(sizes[k][0], 3) for k in range(5)] == [100.0, 80.0, 64.0, 50.0, 40.0] and all(v[1:] == (0x5678, 0x9ABC, 0x1234) for v in sizes.values()))
    del E.stubs[0x0A26B0]; reset_gov()
    reset_gov(); E.w32(S['OCC_gov_odt_en'], 1)
    l6 = lambda: E.r32(GL + 24)
    lt6 = lambda: 1.5 * ((8 - E.r32(GL + 8)) / 8.0) ** 2           # (106f: the radius ranks before object detail now - the lights shrink with it)
    s = gframes(10, lambda l: (10, 19.5 - 1.6 * l6() + lt6(), 6), phases=lambda l: {3: 9000 - 1600 * l6(), 6: int(1000 * lt6())})
    print('  N GPU-bound 60 FPS, objects the biggest phase, detail lever helps: lever 6 =', l6(), 'lod k', round(struct.unpack('<f', E.mem(S['OCC_gov_lod_k'], 4))[0], 2))
    check('N: object detail lever sheds (GPU-bound, OBJ phase), gov_lod_k follows, shadow LOD stays 0 (gov_shd_en 0)', l6() >= 2 and abs(struct.unpack('<f', E.mem(S['OCC_gov_lod_k'], 4))[0] - [1, .8, .64, .5, .4][l6()]) < 1e-6 and E.r32(S['OCC_gov_shd_lv']) == 0)
    E.w32(S['OCC_gov_odt_en'], 0); reset_gov()
    s = gframes(6, lambda l: (10, 21 - 1.6 * l6(), 6), phases=lambda l: {3: 9000 - 1600 * l6(), 6: 1500})
    check('gov10b: object detail off by default (gov_odt_en 0) -> lever 6 stays 0, size factor 1', l6() == 0 and struct.unpack('<f', E.mem(S['OCC_gov_lod_k'], 4))[0] == 1.0)
    reset_gov()

    print('   ', res)
reset_gov()
s = gframes(10, lambda l: (10, 21 - 1.8 * l[2], 6), phases=lambda l: {6: 6000 - 1200 * l[2], 7: 300, 9: 300, 10: 1000})
check('K2: LIGHTS biggest -> radius sheds, decals untouched', s[-1][2] >= 2 and s[-1][4] == 0)
reset_gov()
s = gframes(10, lambda l: (10, 21, 6), phases=lambda l: {6: 300, 7: 200, 9: 200, 10: 200})
print('  K3 GPU-bound, every linked phase < 3% of the target (lights 0.5 ms = 3%):', s[-1])
check('K3: the decal LOD takes no insignificant step; 106b: 21 ms of GPU at 60 with 0.5 ms of lights is out of reach -> the AQ-first radius is not '
      'shed either (task 036 shed it to 4)', all(x[2:] == (0, 0, 0) for x in s) and E.r32(S['OCC_gov_unr']) == 1)
reset_gov()
s = gframes(10, lambda l: (10, 21, 6), phases=lambda l: {6: 100, 7: 200, 9: 200, 10: 50})
check('K3b: task 036: light phases under 1% of the target (0.15 ms at 60) -> no visible step at all', all(x[2:] == (0, 0, 0) for x in s))
reset_gov()
s = gframes(10, lambda l: (10, 21 - 1.0 * l[2], 6), phases=lambda l: {6: 4000 - 800 * l[2], 7: 300, 9: 300, 10: 6000})
print('  K4 GPU-bound, specular (SPL) the biggest phase:', s[-1], 'spec levels seen', sorted(set(x[3] for x in s)))
check('K4: task 009: SPL biggest, GPU-bound -> GL_SPEC stays 0, the light radius still sheds', all(x[3] == 0 for x in s) and s[-1][2] >= 1)
reset_gov()
s = gframes(10, lambda l: (10, 19 - 0.8 * l[2], 6), phases=lambda l: {10: 3000 * ((8 - l[2]) / 8.0) ** 2})   # (106b: 21 -> 19 ms: in reach)
check('K6: task 036: the radius is linked to the SPECULAR light pass too (SPL only, LIGHTS 0) -> radius sheds', s[-1][2] >= 1 and s[-1][4] == 0)
reset_gov()
s = gframes(1, lambda l: (10, 21, 6), phases=lambda l: {6: 6000})
E.mu.mem_write(S['g_popts_mask'], b'\xfd'); E.call(S['popts_update']); E.call(S['gov_step'], eax=int(25000 * TPU))
check('K7: task 036: perf_disable 2 (light scissor off: the radius would shrink nothing) -> no radius lever (allow bit 2 clear, bit 4 kept)', not (E.r32(S['OCC_gov_allow']) & 4) and (E.r32(S['OCC_gov_allow']) & 16))
E.mu.mem_write(S['g_popts_mask'], b'\xff'); E.call(S['popts_update'])
reset_gov()
s = gframes(10, lambda l: (10, 21, 6), phases=lambda l: {6: 3000, 7: 200, 9: 200, 10: 1500}, omni=0)
print('  K8 GPU-bound, light passes 4.5 ms but no OMNI light drawn (flashlight / headlights = spot lights):', s[-1])
check('K8: task 036: light work from spot lights only -> no AQ-first radius chain (at most the normal judged 1-step probe, undone: it gains nothing)', max(x[2] for x in s) <= 1 and s[-1][2] == 0)
reset_gov(); E.w32(GL + 12, 1)
s = gframes(1, lambda l: (10, 21, 6), phases=lambda l: {10: 6000})
check('K5: task 009: a GL_SPEC level poked to 1 is forced back to 0 (allow bit 3 never set)', all(x[3] == 0 for x in s) and not (E.r32(S['OCC_gov_allow']) & 8))
reset_gov()
s = gframes(10, lambda l: (24 - 2.5 * l[1] - 1.0 * l[0], 12, 0), meters=lambda l: (2000 - 400 * l[0], 3000 - 1500 * l[1]))
print('  L CPU-bound, culler 2 ms vs light clip 3 ms:', s[-1], 'first moved', next((i for i, x in enumerate(s) if any(x)), None))
first = next(x for x in s if any(x))
check('L: CPU-bound -> the light clip goes (3 ms); gov12 M0: the culler (2 ms) never moves', first[1] == 1 and all(x[0] == 0 for x in s))
reset_gov()
E.mu.mem_write(GL, struct.pack('<5I', 0, 2, 0, 0, 0))
s = gframes(10, lambda l: (9 + 0.5 * (2 - l[1]), 20 - 1.0 * (2 - l[1]), 6), meters=lambda l: (0, 500 * (2 - l[1])))
print('  M GPU-bound with the light clip shed, CPU has room (gov12 M0: re-targeted from the culler):', s[-1])
check('M: GPU-bound -> our CPU work comes back first (light clip restored, it saves GPU)', s[-1][1] == 0 and s[-1][2:] == (0, 0, 0))
import random as _rnd
_rg = _rnd.Random(5)
reset_gov()
s = gframes(30, lambda l: (50 * (1 + 0.2 * (_rg.random() * 2 - 1)), 33, 0), fps60=0, meters=lambda l: (6000, 0))
vis_kept = sum(1 for x in s[-400:] if any(x[2:]))
print('  N stock-CPU noise +-20%, no lever helps: frames with a visible lever down', vis_kept, 'lever 0 levels', sorted(set(x[0] for x in s)))
check('N: gov6 CPU-bound + noise: no visible lever ever shed', all(x[2:] == (0, 0, 0) for x in s))
# gov8: a CPU lever step is kept unless the window after is worse beyond the noise (its work is metered: HW stock box
# noise made the old 'gain > 3% and 2 sigma' rule throw away nearly every culler step) -> under pure noise culler steps
# may stay; what must hold is that nothing visible moves (above) and a step that is clearly worse goes back (J, D)
check('N: gov8 noise: CPU-lever steps kept on the benefit of the doubt, never a visible lever; gov12 M0: never the culler', all(x[2:] == (0, 0, 0) and x[0] == 0 for x in s))
reset_gov()
E.mu.mem_write(GL, struct.pack('<5I', 0, 0, 4, 1, 4))
s = gframes(30, lambda l: (50, 25, 0), fps60=0, meters=lambda l: (500, 0))   # fix r1: the radius needs the GPU clearly (<= 85% of the target) under its limit for 4 s
print('  O CPU-bound with visible levers down (no CPU gain):', s[-1])
check('O: gov6 CPU-bound with GPU room -> visible levers given back (they do not help the CPU; the radius after the 4 s hold)', s[-1][2:] == (0, 0, 0))
reset_gov()
E.mu.mem_write(GL, struct.pack('<5I', 0, 0, 4, 0, 0))
s = gframes(30, lambda l: (50, 31, 0), fps60=0, meters=lambda l: (500, 0))
print('  O2 CPU-bound, GPU 31 ms (93% of the target: not clearly below) with the radius at 4:', s[-1])
check('O2: fix r1: no 3 <-> 4 limit cycle; 106b: CPU 50 ms at 30 is out of reach -> the radius is given back once (monotone, settled at 0)',
      s[-1][2] == 0 and all(b_[2] <= a_[2] for a_, b_ in zip(s, s[1:])))
E.mu.mem_write(S['g_gov_en'], b'\0'); E.mu.mem_write(GL, struct.pack('<5I', 2, 1, 3, 1, 2))
s = gframes(1, lambda l: (50, 30, 0), fps60=0)
check('gov6 GOV off (A/B): every lever 0', s[-1] == (0, 0, 0, 0, 0))
E.mu.mem_write(S['g_gov_en'], b'\1')
reset_gov(); E.w32(S['g_res_cur'], 3); E.w32(S['OCC_gov_shd_en'], 1)
s = gframes(16, lambda l: (12, 34 - 0.5 * E.r32(GL + 24), 0), fps60=0, phases=lambda l: {3: 19000 - 500 * E.r32(GL + 24)})
print('  V GPU 34 ms at 30, shadow LOD steps of 0.5 ms (1.5%% each): level now %d' % E.r32(GL + 24))
check('V: gov9 visible chain: small gaining steps accumulate until the 3%% pays (shadow LOD >= 2, kept)', E.r32(GL + 24) >= 2)
reset_gov()
s = gframes(16, lambda l: (12, 34 + 0.3 * E.r32(GL + 24), 0), fps60=0, phases=lambda l: {3: 19000})
check('V2: ... a visible step that gains nothing is not chained (shadow LOD 0, or 1 while probing)', E.r32(GL + 24) <= 1)
E.w32(S['OCC_gov_shd_en'], 0)
reset_gov()
print('== gov8: render resolution as a governor lever (DYNAMIC RESOLUTION mode, policies 1 model / 2 history / 3 legacy)')
dsl = []
def _dsl(a):
    h = E.mu.reg_read(UC_X86_REG_EAX); h = max(E.r32(S['g_dyn_minH']), min(E.r32(S['g_dyn_maxH']), h))
    dsl.append(h); E.w32(S['g_dyn_H'], h); return 0
E.stubs[S['dyn_set_level']] = ('dyn_set_level', 0, _dsl)
def dyn_on(H=720, maxH=720, minH=360, policy=1):
    E.w32(S['g_res_cur'], 6); E.w32(S['g_res_pending'], 0xFFFFFFFF); E.w32(S['g_dyn_test'], 0)
    E.w32(S['g_dyn_maxH'], maxH); E.w32(S['g_dyn_minH'], minH); E.w32(S['g_dyn_H'], H); E.w32(S['OCC_gov_policy'], policy)
    reset_gov(); E.w32(GL + 20, (maxH - H) // 36); del dsl[:]
def H(): return E.r32(S['g_dyn_H'])
def rg(secs, gpu_of_p, cpu=12.0, fps60=0, light=1):
    hs = []; gs = []
    def model(l):
        p = (H() / 720.0) ** 2; g = gpu_of_p(p) if callable(gpu_of_p) else gpu_of_p
        hy = (5.0 + 6.0 * p) if H() < 720 else 0.0            # gov8g: the upscale below the max size (HW-like)
        E.w32(S['OCC_gov_hy_us'], int(hy * 1000)); g += hy
        gs.append(g); return (cpu if not callable(cpu) else cpu(), g, None)   # BUG-018: realistic GPU wait
    for _ in range(int(secs * 4)):
        gframes(0.25, model, fps60=fps60, light=light, phases=lambda l: {3: 15000, 18: 8000}); hs.append(H())
    return hs, gs
for pol in (1, 2):
    dyn_on(policy=pol)
    hs, gs = rg(8, lambda p: 6 + 34 * p)
    def tot(h): p_ = (h / 720.0) ** 2; return 6 + 34 * p_ + ((5.0 + 6.0 * p_) if h < 720 else 0.0)   # incl. the upscale (gov8g)
    g_end = tot(H())
    t_in = next((i / 4.0 for i, h in enumerate(hs) if tot(h) <= 30.67), None)
    print('  R%d GPU 40 ms at 720p (6 + 34 p), 30 FPS: heights %s ... end %d (GPU %.1f ms), in band after %s s, changes %d' % (pol, hs[:6], H(), g_end, t_in, len(dsl)))
    check('R%d: GPU-bound over -> resolution drops until the GPU fits (<= 92%% of 33.3 ms) within 2 s' % pol, t_in is not None and t_in <= 2.0 and g_end <= 30.67)
    check('R%d: ... without overshooting (GPU incl. upscale >= 70%% of the target at the end)' % pol, g_end >= 23.3)
    check('R%d: ... and settles (<= 10 size changes in 8 s)' % pol, len(dsl) <= 10)
    check('R%d: discrete visible levers untouched while the resolution can move' % pol, lvs()[2:] == (0, 0, 0))
    hs, gs = rg(16, lambda p: 4 + 14 * p)
    print('  R%d load gone: end height %d' % (pol, H()))
    check('R%d: load gone -> back to 720' % pol, H() == 720)
    dyn_on(H=432, policy=pol)
    hs, gs = rg(16, lambda p: 6 + 34 * p, cpu=45.0)
    print('  R%d CPU-bound 45 ms from 432: end height %d (GPU at 720 = 40 ms < 0.9 x CPU)' % (pol, H()))
    check('R%d: CPU-bound -> back to 720 (GPU 40 ms < 0.9 x CPU there; one step down would add the upscale)' % pol, H() == 720)
    dyn_on(policy=pol)
    hs, gs = rg(4, lambda p: 6 + 18 * p)
    h0 = H(); hs, gs = rg(3, lambda p: 6 + 40 * p)
    k = next((i for i, g in enumerate(gs) if g <= 30.67 and i > 0), None)
    print('  R%d spike 24 -> 46 ms at 720p: height %d -> %d, GPU in band after %s frames' % (pol, h0, H(), k))
    check('R%d: spike -> back under 92%% within ~1 s (48 frames at 25 ms poll; gov10: a pending object-detail probe may take a window)' % pol, k is not None and k <= 48)
dyn_on(policy=1)
hs = []; ls = []
def bal(l):
    p = (H() / 720.0) ** 2; hy = (5.0 + 6.0 * p) if H() < 720 else 0.0
    E.w32(S['OCC_gov_hy_us'], int(hy * 1000))
    return (33 - 1.5 * l[1], 6 + 24 * p + 2.0 * l[1] + hy, None)
for _ in range(80):
    gframes(0.25, bal, fps60=0, meters=lambda l: (0, 3000 - 1500 * l[1]), phases=lambda l: {3: 15000}); hs.append(H()); ls.append(lvs()[1])
c, g, _ = bal(lvs())
flips = sum(1 for a, b in zip(ls, ls[1:]) if a != b)
print('  S load balance (CPU 33 ms, light clip saves 1.5 ms / costs 2 ms GPU per level, GPU 30 ms at 720p; gov12 M0: re-targeted from the culler): light clip %d, height %d, CPU %.1f GPU %.1f, changes %d' % (lvs()[1], H(), c, g, flips))
check('S (106e, owner 11-16): no GPU headroom for the light clip\'s fill (GPU 30 ms, +2 ms per 1.5 ms saved) -> the clip is not shed and no resolution '
      'cut is traded for it (the gov8 load balance is retired: the clip only CPU-bound with GPU headroom)', lvs()[1] == 0 and H() == 720 and min(ls) == 0 and max(ls) <= 1)
check('S: ... and no CPU-lever ping-pong (<= 8 changes in 20 s); the culler never moves', flips <= 8 and lvs()[0] == 0)
for pol in (1, 2):
    dyn_on(policy=pol); hs = []
    def lm(l):
        p = (H() / 720.0) ** 2; hy = (5.0 + 6.0 * p) if H() < 720 else 0.0
        E.w32(S['OCC_gov_hy_us'], int(hy * 1000))
        return (12, 6 + 22 * p + max(0.0, 6.0 - 1.5 * l[2]) + hy, None)
    for _ in range(40):
        gframes(0.25, lm, fps60=0, phases=lambda l: {6: max(0, 6000 - 1500 * l[2]), 3: 15000}); hs.append(H())
    print('  T%d GPU 34 ms at 720p (102%%), lights 6 ms (radius helps): radius %d, heights %s' % (pol, lvs()[2], sorted(set(hs))))
    check('T%d: gov8i resolution LAST: a modest overload sheds the light radius first, the size stays 720' % pol, lvs()[2] >= 1 and min(hs) == 720)
    dyn_on(policy=pol); hs = []
    for _ in range(12):
        gframes(0.25, lm and (lambda l: (12, 46.0 if H() == 720 else 6 + 34 * (H() / 720.0) ** 2 + 5 + 6 * (H() / 720.0) ** 2, None)), fps60=0, phases=lambda l: {6: 6000, 3: 15000}); hs.append(H())
    print('  T%d spike 46 ms (138%%): heights %s' % (pol, hs[:6]))
    check('T%d (106f: no spike shortcut, the size always last): a spike > 115%% of the target moves the size once the radius (constant lights: no '
          'gain, reverted) would not help - within 3 s' % pol, min(hs) < 720)
dyn_on(policy=1); hs = []; E.w32(S['OCC_gov_shd_en'], 1)
def shm(l):
    p = (H() / 720.0) ** 2; hy = (5.0 + 6.0 * p) if H() < 720 else 0.0; sl = E.r32(GL + 24)
    E.w32(S['OCC_gov_hy_us'], int(hy * 1000))
    return (12, 6 + 23 * p + max(0.0, 5.0 - 1.4 * sl) + hy, None)
for _ in range(48):
    gframes(0.25, shm, fps60=0, phases=lambda l: {3: 15000 + max(0, 5000 - 1400 * E.r32(GL + 24))}); hs.append(H())
print('  U GPU 34 ms at 720p, object shadows 5 ms: shadow LOD %d, heights %s' % (E.r32(GL + 24), sorted(set(hs))))
check('U: gov9 shadow LOD sheds before the resolution (size stays 720)', E.r32(GL + 24) >= 1 and min(hs) == 720)
E.w32(S['OCC_gov_shd_en'], 0)
for pol in (0, 3):
    dyn_on(policy=pol)
    hs, gs = rg(4, lambda p: 6 + 34 * p)
    check('policy %d: the governor leaves the size alone (dyn_tick / nothing drives it)' % pol, not dsl and H() == 720)
dyn_on(policy=1); E.w32(S['g_res_cur'], 3)
hs, gs = rg(3, lambda p: 6 + 34 * p)
check('gov8: no DYNAMIC RESOLUTION (720P mode) -> no resolution lever (steps 0, allow bit 5 clear)', not dsl and E.r32(S['OCC_gov_res_steps']) == 0 and not (E.r32(S['OCC_gov_allow']) & 32))
dyn_on(policy=1)
hs, gs = rg(4, lambda p: 6 + 34 * p, light=0); al = E.r32(S['OCC_gov_allow'])
check('gov8j: ADAPTIVE QUALITY off + DYNAMIC RESOLUTION -> the size still moves (bit 5), the visual levers do not (bits 2-4)', min(hs) < 720 and (al & 32) and not (al & 92)); print('   allow', hex(al), 'min H', min(hs))
dyn_on(policy=1, H=576); E.mu.mem_write(S['g_gov_en'], b'\0')
hs, gs = rg(1, 30)
check('gov8: GOV off (A/B) -> the governor does not touch the size', not dsl)
E.mu.mem_write(S['g_gov_en'], b'\1'); E.w32(S['g_res_cur'], 3); E.w32(S['OCC_gov_policy'], 1); del E.stubs[S['dyn_set_level']]
reset_gov(); E.mu.mem_write(S['set_fps'], b'\0')
print('  task 009: GL_SPEC over %d governor frames: max level %d' % (_SPEC[1], _SPEC[0]))
check('task 009: GL_SPEC (lever 3) never left 0 in any governor scenario above', _SPEC[0] == 0 and _SPEC[1] > 5000)
check('task 009: the specular-skip switch and its counters are gone', all(k not in S for k in ('g_gov_spec', 'g_spec_skip', 'g_spec_last')))
# omni specular pass always drawn (task 009: the GL_SPEC skip is gone) / radius at level 2 (GL_RAD)
E.w32(S['g_gov_lv'], 2); E.mu.mem_write(S['g_gov_rs'], F(0.75))
specs = []
E.stubs[0x0547A0] = ('spec', 4, lambda a: specs.append(a) or drawn.append((a, E.mu.reg_read(UC_X86_REG_EBX), list(sc))) or 0)
E.stubs[0x0544D0] = ('lights', 4, lambda a: drawn.append(('diff', a, E.mu.reg_read(UC_X86_REG_EBX), list(sc))) or 0)
E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], b'\xff'); E.call(S['popts_update'])
E.w32(0x2FCF60, 0); E.mu.mem_write(CEN, F(10, 3, 0)); E.mu.reg_write(UC_X86_REG_EBX, CEN)
drawn.clear()
E.call(S['lsc_547a0'], args=(0, struct.unpack('<I', F(2.0))[0], 0, 0)); sp1 = E.mu.reg_read(UC_X86_REG_ESP)
check('level 2: omni light specular pass drawn with the scaled radius 2.0 x 0.75 (task 009: no skip), stack balanced',
      len(specs) == 1 and abs(struct.unpack('<f', struct.pack('<I', specs[0][1]))[0] - 1.5) < 1e-6 and sp1 == 0x50F000)
E.w32(0x2FCF60, 1); E.mu.mem_write(TAB, bytes(0x34) + F(2.0) + bytes(4))   # omni entry 0 (no tag), radius 2
ent_r = []
E.stubs[0x0544D0] = ('lights', 4, lambda a: ent_r.append(struct.unpack('<f', E.mem(TAB + 0x34, 4))[0]) or drawn.append(('diff', struct.unpack('<f', struct.pack('<I', a[1]))[0])) or 0)
drawn.clear(); E.mu.reg_write(UC_X86_REG_EBX, CEN)
E.call(S['lsc_544d0'], args=(0, struct.unpack('<I', F(2.0))[0], 0, 0))
print('  level 2 omni: pass got radius', drawn, 'entry radius during pass', ent_r, 'after', struct.unpack('<f', E.mem(TAB + 0x34, 4))[0])
check('v2.11-perf32 level 2: omni diffuse drawn with radius 2.0 x 0.75 (sphere arg + entry radius -> falloff), entry restored after',
      drawn == [('diff', 1.5)] and ent_r == [1.5] and struct.unpack('<f', E.mem(TAB + 0x34, 4))[0] == 2.0 and abs(struct.unpack('<f', E.mem(S['lsc_lr'], 4))[0] - 1.5) < 1e-5 and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
E.w32(0x2FCF60, 0)
specs.clear(); spot((2, -0.5, 0), (0, -1, 0), 6, fn='lsc_547a0', idx=5, mask=0xFF)
check('level 2: spot light (flashlight) specular still drawn', len(specs) == 1)
E.w32(S['g_gov_lv'], 0); E.mu.mem_write(S['g_gov_rs'], F(1.0)); drawn.clear()
specs.clear(); E.w32(0x2FCF60, 0); E.mu.reg_write(UC_X86_REG_EBX, CEN); E.call(S['lsc_547a0'], args=(0, struct.unpack('<I', F(2.0))[0], 0, 0))
check('level 0: omni specular drawn', len(specs) == 1)
del E.stubs[0x0547A0]
E.stubs[0x0544D0] = ('lights', 4, lambda a: seen.append((E.mem(S['g_lgt_cur'], 1)[0], list(sc))) or 0)
print('== multi-rect light scissor (v2.11-perf29)')
scm = []
E.stubs[0x181D50] = ('SetScissors', 3, lambda a: scm.append((a[0], a[1], [struct.unpack('<4i', E.mem(a[2] + 16 * i, 16)) for i in range(a[0])] if a[0] else None)) or 0)
def gridtris(x0, x1, y0, y1, z, n):
    out = []
    for i in range(n):
        for j in range(n):
            xa, xb = x0 + (x1 - x0) * i / n, x0 + (x1 - x0) * (i + 1) / n
            ya, yb = y0 + (y1 - y0) * j / n, y0 + (y1 - y0) * (j + 1) / n
            out += [((xa, ya, z), (xb, ya, z), (xa, yb, z)), ((xb, ya, z), (xb, yb, z), (xa, yb, z))]
    return out
def mcase(tris, ap, dd, r, cut):
    scm.clear()
    cur, after, q, d2, sp, dv = lpass(tris, apex=ap, d=dd, r=r, cut=cut)
    calls = [c for c in scm if c[0]]
    rects = calls[-1][2] if calls else [(0, 0, 1280, 720)]
    ca = math.cos(cut)
    def lit(p_):
        w_ = [p_[k] - ap[k] for k in range(3)]; n_ = math.sqrt(sum(x_ * x_ for x_ in w_))
        return 0 < n_ <= r and sum(w_[k] * dv[k] for k in range(3)) >= ca * n_ - 1e-9
    pts = samples(tris, lit, n=200)
    miss = [p_ for p_ in pts if not any(r_[0] - 1 <= p_[0] <= r_[2] + 1 and r_[1] - 1 <= p_[1] <= r_[3] + 1 for r_ in rects)]
    return rects, pts, miss, d2, sp
ap, dd = (4, 0, -0.6), (1, 0, -0.1)
tris = gridtris(3, 20, -10, 10, -1, 12) + gridtris(10, 12, 6, 8, -0.2, 1)
E.mu.mem_write(S['g_lgt_mr'], b'\1')        # gov2c: back as A/B (BACK+RIGHT), default on
m0 = E.r32(S['g_lgt_multi'])
rects, pts, miss, d2, sp = mcase(tris, ap, dd, 9, math.pi / 2)
ua = area((min(r_[0] for r_ in rects), min(r_[1] for r_ in rects), max(r_[2] for r_ in rects), max(r_[3] for r_ in rects)))
ma = sum(area(r_) for r_ in set(rects))
print('  90-deg lamp over a 290-triangle floor: %d windows (%d distinct), summed %.1f%% vs union %.1f%%, lit samples %d' % (len(rects), len(set(rects)), 100 * ma, 100 * ua, len(pts)))
check('lamp: 8 windows, every lit sample inside one of them, drawn, stack ok', len(rects) == 8 and not miss and len(pts) > 1000 and len(d2) == 1 and sp == 0x50F000 and E.r32(S['g_lgt_multi']) == m0 + 1)
check('lamp: multi only when it beats the union (summed < 95%)', ma < 0.95 * ua)
bad = []
rnd_ = random.Random(11)
for k in range(40):
    ap_ = (rnd_.uniform(0, 8), rnd_.uniform(-4, 4), rnd_.uniform(-0.8, 2)); dd_ = (rnd_.uniform(0.2, 1), rnd_.uniform(-1, 1), rnd_.uniform(-1, 0.2))
    cut_ = rnd_.choice([math.radians(20), math.radians(45), math.pi / 2])
    scene_ = gridtris(2, 18, -9, 9, -1, 8) + gridtris(9, 9.5, -6, 6, rnd_.uniform(-1, 3), 3)
    rects, pts, miss, d2, sp = mcase(scene_, ap_, dd_, rnd_.uniform(3, 12), cut_)
    if miss or sp != 0x50F000 or (pts and not d2): bad.append((k, len(miss), len(pts)))
print('  40 random spots / lamps over floor + plate scenes: problems', bad[:4])
check('random: every lit sample inside the scissor windows, never skipped when lit', not bad)
m1 = E.r32(S['g_lgt_multi']); E.mu.mem_write(S['g_lgt_mr'], b'\0'); scm.clear(); rects, pts, miss, d2, sp = mcase(tris, ap, dd, 9, math.pi / 2)
check('MRECT off (A/B): single rect', E.r32(S['g_lgt_multi']) == m1 and not any(c[0] == 8 and c[2][0] != (0, 0, 1280, 720) for c in scm))
E.mu.mem_write(S['g_lgt_mr'], b'\1')
E.mu.mem_write(S['g_popts_on'], b'\1'); E.call(S['popts_update'])
E.mu.mem_write(S['lsc_mused'], b'\1'); scm.clear(); E.call(S['scis_n'], eax=0, edx=0)
check('after a multi-rect draw the reset rewrites all 8 windows (viewport + 1-px fillers)', scm and scm[-1][0] == 8 and scm[-1][2][0] == (0, 0, 1280, 720) and all(r_ == (0, 0, 1, 1) for r_ in scm[-1][2][1:]))
scm.clear(); E.call(S['scis_n'], eax=0, edx=0)
check('then plain resets again (count 0)', scm == [(0, 0, None)])
E.stubs[0x181D50] = ('SetScissors', 3, lambda a: sc.append((a[0], a[1], struct.unpack('<4i', E.mem(a[2], 16)) if a[0] else None)) or 0)
print('== BUG-044 overlapping point lights / scissor lifetime')
from light_scissor_cases import run as light_scissor_cases
check('BUG-044 integrated light / receiver regression', light_scissor_cases(Emu, sys.argv[1], sys.argv[2]))
print('== gov2c spot lights at the camera drawn stock (flashlight / headlights)')
TAGL = 0x80E10000; E.mu.mem_write(TAGL, bytes(0x40)); E.mu.mem_write(TAGL + 0x14, F(0.5))
camp = struct.unpack('<3f', E.mem(0x2FC6C8, 12))
def spot(origin, centre, r, nst=1):
    E.w32(0x2FCF60, 1); E.w32(0x2FCF64, TAGL); E.mu.mem_write(0x2FCF68, F(*origin))
    E.mu.mem_write(CEN, F(*centre)); E.mu.reg_write(UC_X86_REG_EBX, CEN); E.mu.mem_write(S['g_lgt_nst'], bytes([nst]))
    E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], b'\xff'); E.call(S['popts_update'])
    n0 = E.r32(S['g_lgt_near']); sc.clear(); drawn.clear()
    E.call(S['lsc_544d0'], args=(0, struct.unpack('<I', F(r))[0], 0, 0))
    return E.r32(S['g_lgt_near']) - n0, len(drawn), [c for c in sc if c[0]], E.mu.reg_read(UC_X86_REG_ESP)
E.stubs[0x0544D0] = ('lights', 4, lambda a: drawn.append((a, E.mu.reg_read(UC_X86_REG_EBX), list(sc))) or 0)
c0 = (camp[0] + 1, camp[1], camp[2]); far = (camp[0] + 40, camp[1], camp[2])
r1 = spot(c0, c0, 10.0); r2 = spot(far, (camp[0] + 30, camp[1], camp[2]), 12.0); r3 = spot(c0, c0, 10.0, nst=0)
r4 = spot((camp[0] + 3, camp[1], camp[2]), far, 5.0)
print('  camera in the sphere', r1[:3], '| far spot', r2[:2], '| A/B off', r3[:2], '| origin 3 units away', r4[:2])
check('spot light containing the camera: stock (counted, drawn, no scissor, stack ok)', r1[0] == 1 and r1[1] == 1 and r1[2] == [] and r1[3] == 0x50F000)
check('far spot light: not stock (optimized path)', r2[0] == 0)
check('FLASH STOCK off (internal switch): optimized path', r3[0] == 0)
check('spot light origin within 6 units: stock', r4[0] == 1 and r4[1] == 1)
E.w32(0x2FCF60, 0); E.mu.mem_write(S['g_lgt_nst'], b'\0')
print('== ini perf_opts')
buf = S['g_ini_buf']
E.mu.mem_write(buf, b'res_sp=3\r\nperf_disable=3\r\nvsyn3_sp=0\r\n\0')
E.call(S['ini_extra_load'])
ALLM = E.r32(S['POPT_ALL']) & 0xff if 'POPT_ALL' in S else 0x0F
check('perf_disable=3 -> mask ALL & ~3', E.mem(S['g_popts_mask'], 1)[0] == 0xFF & ~3)
E.mu.mem_write(buf, b'perf_disable=1\r\n\0'); E.call(S['ini_extra_load'])
check('perf_disable=1 -> mask ALL & ~1', E.mem(S['g_popts_mask'], 1)[0] == 0xFF & ~1)
E.mu.mem_write(buf, b'perf_disable=16\r\nvsyn3_sp=0\r\n\0'); E.call(S['ini_extra_load'])
check('perf_disable=16 (two digits) -> cone off only', E.mem(S['g_popts_mask'], 1)[0] == 0xEF and E.mem(S['g_popts_dis'], 1)[0] == 16)
E.mu.mem_write(buf, b'perf_disable=0\r\n\0'); E.call(S['ini_extra_load'])
E.mu.mem_write(buf, b'perf_opts=1\r\n\0'); E.call(S['ini_extra_load'])
check('old perf_opts=1 line ignored (mask stays ALL)', E.mem(S['g_popts_mask'], 1)[0] == 0xFF)
print('== A4 sky skip (1x1 probe)')
ev = []
E.stubs[0x064070] = ('flare_state', 1, lambda a: ev.append(('state', E.mu.reg_read(UC_X86_REG_EAX) & 0xffff, a[0])) or 0)
E.stubs[0x181C00] = ('BeginVis', 0, lambda a: ev.append(('bvis',)) or 0)
E.stubs[0x181C30] = ('EndVis', 1, lambda a: ev.append(('evis', a[0])) or 0)
E.stubs[0x1846C0] = ('Begin', 1, lambda a: ev.append(('begin', a[0])) or 0)
E.stubs[0x184580] = ('V4f', 5, lambda a: ev.append(('v',) + struct.unpack('<4f', struct.pack('<4I', *a[1:]))) or 0)
E.stubs[0x184700] = ('End', 0, lambda a: ev.append(('end',)) or 0)
vis = {}
E.stubs[0x1810F0] = ('GetVis', 3, lambda a: (E.w32(a[1], vis[a[0]]) or 0) if a[0] in vis else 1)
sc = []
E.stubs[0x181D50] = ('SetScissors', 3, lambda a: sc.append((a[0], a[1], [struct.unpack('<4i', E.mem(a[2] + 16 * i, 16)) for i in range(a[0])])) or 0)
E.mu.mem_write(0x2FC6F4, struct.pack('<4h', 0, 0, 720, 1280))   # y0 x0 y1 x1
E.mu.mem_write(DEV + 0xB00, struct.pack('<4I', 0, 0, 1280, 720))
E.mu.mem_write(0x2FC6C0, b'\0\0'); E.mu.mem_write(0x2FC6EC, b'\0'); E.mu.mem_write(0x2FEB88, b'\0\0')
E.mu.mem_write(0x2FEDC9, b'\1')                                   # Halo draws a sky in this window
E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], b'\7'); E.call(S['popts_update'])
E.mu.mem_write(S['set_pstats'], b'\0'); E.mu.mem_write(S['g_gmark'], b'\0')
ev.clear(); E.call(S['sky_probe'])
quads = [e for e in ev if e[0] == 'v']; slots = [e[1] for e in ev if e[0] == 'evis']
G = 1 << E.r32(S['SKY_GSH']) if 'SKY_GSH' in S else 1
print('  probe: %d events, %d quad vertices, slots %s' % (len(ev), len(quads), [hex(x) for x in slots[:4]]))
check('probe (1x1 grid): flare state, one full-window vis test in slot SKY_SLOT0 at z 1',
      ev[0] == ('state', 6, 1) and slots == [S['SKY_SLOT0']] and [q[1:] for q in quads] == [(0, 0, 1, 1), (1280, 0, 1, 1), (1280, 720, 1, 1), (0, 720, 1, 1)])
def decide(seen):
    vis[S['SKY_SLOT0']] = 1 if seen else 0
    E.mu.mem_write(S['g_sky_pend'], b'\1'); E.call(S['sky_decide'])
    return E.mem(S['g_sky_skip_now'], 1)[0], E.r32(S['g_sky_nrect'])
E.mu.mem_write(S['g_sky_streak'], b'\0\0\0\0')
seq = [decide(False)[0] for _ in range(4)] + [decide(True)[0]] + [decide(False)[0] for _ in range(3)]
print('  skip decisions: 4 empty, 1 visible, 3 empty ->', seq)
check('skip from the 3rd empty probe; a visible probe draws again at once', seq == [0, 0, 1, 1, 0, 0, 0, 1])
check('visible -> stock draw (no scissor)', decide(True) == (0, 0))
probes = []
for k in range(9):
    ev.clear(); E.call(S['sky_probe']); probes.append(1 if any(e[0] == 'evis' for e in ev) else 0)
print('  probes over 9 frames after a visible result:', probes)
check('sky seen -> next probe only after 7 idle frames (1 in 8)', probes == [0, 0, 0, 0, 0, 0, 0, 1, 1])
E.mu.mem_write(S['g_sky_pend'], b'\0'); decide(False)
ev.clear(); E.call(S['sky_probe']); check('no sky seen -> probe again next frame', any(e[0] == 'evis' for e in ev))
E.mu.mem_write(S['g_sky_pend'], b'\0'); E.call(S['sky_decide'])
check('frame without a probe -> stock draw, overlay keeps the last count', E.mem(S['g_sky_skip_now'], 1)[0] == 0 and E.r32(S['g_sky_tiles']) == 0)
E.mu.mem_write(S['g_sky_pend'], b'\1'); vis.clear(); E.call(S['sky_decide'])
check('results not ready -> stock draw', E.mem(S['g_sky_skip_now'], 1)[0] == 0 and E.r32(S['g_sky_nrect']) == 0)
E.mu.mem_write(0x2FEB88, struct.pack('<h', -1)); E.mu.mem_write(S['g_sky_streak'], b'\5\5\5\5'); E.call(S['sky_decide'])
check('mirror window (player -1) never skips or scissors', E.mem(S['g_sky_skip_now'], 1)[0] == 0 and E.r32(S['g_sky_nrect']) == 0)
ev.clear(); E.call(S['sky_probe']); check('mirror window: no probe', ev == [])
E.mu.mem_write(0x2FEB88, b'\0\0')
print('== report slots (BUG-012): markers / sky probe never in the lens-flare range 0x000..0x3FF')
# Halo's flares use slot = flare index 0x000..0x3FF (the retail RE notes 2e). D3D_VIS_ENTRY 0x181080 maps a slot to page slot>>8
# (16 lazily allocated 4 KB pages) + (slot & 0xFF) * 16: model it page-faithfully and check every report the mod's
# markers and sky probe issue or read (D3D path, cheap GET_REPORT path, readback, 4 player windows) lands outside
# flare pages 0..3 and outside the other registry blocks (0x700..0x7FF, gov12 0x800..0xBFF).
def vent(sl): return VISE + ((sl >> 8) & 0xF) * 0x1000 + (sl & 0xFF) * 16
def pg_of(off): return ((off & 0xFFFFFF) - (VISE & 0xFFFFFF)) >> 12      # GET_REPORT offset -> report page
mk_end, mk_ent, mk_rd, mk_pg, sk_end, sk_rd = [], [], [], [], [], []
E.stubs[0x181C30] = ('EndVis', 1, lambda a: mk_end.append(a[0]) or 0); E.stubs[0x181C00] = ('BeginVis', 0, lambda a: 0)
E.stubs[0x181080] = ('VisEntry', 1, lambda a: mk_ent.append(a[0]) or vent(a[0]))
def rd_ok(lst):
    def f(a): lst.append(a[0]); E.w32(a[1], 1); E.w32(a[2], 1000 * len(lst)); E.w32(a[2] + 4, 0); return 0
    return f
E.stubs[0x1810F0] = ('GetVis', 3, rd_ok(mk_rd))
E.mu.mem_write(S['set_pstats'], b'\1'); E.mu.mem_write(S['g_gmark'], b'\1'); E.w32(S['g_gm_sel'], 0); E.mu.mem_write(S['g_gm_kick'], b'\0')
E.stubs[0x188680] = ('MakeSpace', 2, lambda a: E.r32(0x18F800))    # (as above: gown_stamp pushes at Put)
for cheap in (0, 1):
    E.mu.mem_write(S['g_gm_cheap'], bytes([cheap]))
    for st in range(3):
        E.w32(S['g_gm_set'], st); E.w32(S['g_gm_mask'] + 4 * st, 0)
        for m in range(N):
            E.w32(0x18F800, PUSHB); E.mu.mem_write(PUSHB, bytes(16)); E.call(S['gpu_mark'], eax=m)
            w = struct.unpack('<2I', E.mem(PUSHB, 8))
            if cheap and w[0] == 0x000417D0: mk_pg.append(pg_of(w[1]))
for _ in range(3):
    for st in range(3): E.w32(S['g_gm_mask'] + 4 * st, (1 << N) - 1)
    E.call(S['gpu_frame'])
for k in range(3): E.w32(S['g_gm_mask'] + 4 * k, 0)
E.stubs[0x181C30] = ('EndVis', 1, lambda a: sk_end.append(a[0]) or 0); E.stubs[0x1810F0] = ('GetVis', 3, rd_ok(sk_rd))
for pl in range(4):
    E.mu.mem_write(0x2FEB88, struct.pack('<h', pl)); E.mu.mem_write(S['g_sky_wait'], b'\0\0\0\0')
    E.call(S['sky_probe']); E.mu.mem_write(S['g_sky_pend'], b'\1\1\1\1'); E.call(S['sky_decide'])
E.mu.mem_write(0x2FEB88, b'\0\0'); E.mu.mem_write(S['g_sky_pend'], b'\0\0\0\0'); E.mu.mem_write(S['g_sky_streak'], b'\0\0\0\0')
E.mu.mem_write(S['set_pstats'], b'\0'); E.mu.mem_write(S['g_gmark'], b'\0'); E.mu.mem_write(S['g_gm_cheap'], b'\0'); del E.stubs[0x188680]
mk = set(mk_end) | set(mk_ent) | set(mk_rd); sk = set(sk_end) | set(sk_rd)
GM0, SK0 = S['GM_SLOT0'], S['SKY_SLOT0']
print('  GM_SLOT0 %#x SKY_SLOT0 %#x | marker slots %d (%s..%s), cheap GET_REPORT pages %s | sky slots %s'
      % (GM0, SK0, len(mk), hex(min(mk)) if mk else '-', hex(max(mk)) if mk else '-', sorted(set(mk_pg)), [hex(x) for x in sorted(sk)]))
check('markers: all 3 sets x %d issued and read back, exactly GM_SLOT0 .. GM_SLOT0 + 3*%d - 1' % (N, N),
      mk == set(range(GM0, GM0 + 3 * N)) and set(mk_rd) == mk)
check('sky: players 0..3 probe and read SKY_SLOT0 + p*64 (+ tile)', sk == {SK0 + 64 * p for p in range(4)} and set(sk_rd) == sk)
flare = set(range(0x000, 0x400)); other = set(range(0x700, 0xC00))
check('no marker / sky slot in the flare range 0x000..0x3FF', not (mk | sk) & flare)
check('marker / sky slots inside the free block 0x400..0x6FF, disjoint, clear of 0x700..0xBFF',
      all(0x400 <= x <= 0x6FF for x in mk | sk) and not mk & sk and not (mk | sk) & other)
check('D3D_VIS_ENTRY mapping: report pages of every slot (and every cheap GET_REPORT offset) are not flare pages 0..3',
      all(x >> 8 >= 4 and x < 0x1000 for x in mk | sk) and len(mk_pg) == 3 * N and all(4 <= g <= 6 for g in mk_pg))
check('whole sky block (SKY_SLOT0 + 4*64) and marker block stay in 0x400..0x6FF',
      0x400 <= GM0 and GM0 + 3 * N <= 0x700 and 0x400 <= SK0 and SK0 + 4 * 64 <= 0x700 and (GM0 + 3 * N <= SK0 or SK0 + 256 <= GM0))
drew = []
E.stubs[0x0A26B0] = ('sky_model', 11, lambda a: drew.append((a, E.mu.reg_read(UC_X86_REG_ECX), list(sc))) or 0)
args = tuple(range(1, 12))
E.mu.mem_write(S['g_sky_skip_now'], b'\0'); E.w32(S['g_sky_nrect'], 0); sc.clear()
E.mu.reg_write(UC_X86_REG_ECX, 0x1234); E.call(S['sky_draw_hook'], args=args)
check('stock: model drawn, args + ECX intact, no scissor', drew and drew[0][0] == args and drew[0][1] == 0x1234 and sc == [] and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
drew.clear(); E.mu.mem_write(S['g_sky_skip_now'], b'\1'); E.call(S['sky_draw_hook'], args=args)
check('skipped: no draw, ret 0x2c balances the stack', drew == [] and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
b = E.mem(0x18014C, 5); check('CALL @0x18014C -> sky_draw_hook', b[0] == 0xE8 and 0x18014C + 5 + struct.unpack('<i', b[1:])[0] == S['sky_draw_hook'])
E.mu.mem_write(0x2DEA24, b'\0\0'); E.w32(0x2F9138, 0)
E.mu.mem_write(S['g_sky_skip_now'], b'\1')
E.mu.mem_write(S['g_wb_flag'], b'\1'); E.mu.reg_write(UC_X86_REG_EDI, 0); E.call(S['clr_hook'])
check('A3: colour clear skipped on a sky-skipped frame too (perf13)', E.mu.reg_read(UC_X86_REG_EAX) == 0x03)
E.mu.mem_write(S['g_sky_skip_now'], b'\0')
print('== Halo sky flag gating (v2.11-perf12)')
E.mu.mem_write(0x2FEDC9, b'\0'); E.mu.mem_write(S['g_sky_streak'], b'\5\5\5\5')
ev.clear(); E.call(S['sky_probe']); check('no sky in this window: no probe', ev == [])
E.mu.mem_write(S['g_sky_pend'], b'\1'); vis[S['SKY_SLOT0']] = 0; E.call(S['sky_decide'])
check('no sky: no skip, no scissor, overlay NONE (-2), streak reset', E.mem(S['g_sky_skip_now'], 1)[0] == 0 and E.r32(S['g_sky_nrect']) == 0
      and E.r32(S['g_sky_tiles']) == 0xFFFFFFFE and E.mem(S['g_sky_streak'], 1)[0] == 0 and E.mem(S['g_sky_pend'], 1)[0] == 0)
E.mu.mem_write(S['g_wb_flag'], b'\1'); E.mu.reg_write(UC_X86_REG_EDI, 0); E.call(S['clr_hook'])
check('no sky: A3 colour clear skipped', E.mu.reg_read(UC_X86_REG_EAX) == 0x03)
E.mu.mem_write(0x2FEDC9, b'\1')
def padl(back, left, i=2):
    E.mu.mem_write(PADS + i * 0x28 + 0x10, bytes(16))
    E.mu.mem_write(PADS + i * 0x28 + 0x18 + 5, bytes([back])); E.mu.mem_write(PADS + i * 0x28 + 0x18 + 2, bytes([left]))
mk = E.mem(S['g_popts_mask'], 1); E.mu.mem_write(S['g_popts_mask'], b'\0'); E.call(S['popts_update'])
ev.clear(); E.call(S['sky_probe']); E.call(S['sky_decide'])
E.mu.mem_write(S['g_popts_mask'], mk); E.call(S['popts_update'])
check('gov2b: sky always on; SKY masked off (perf_disable): no probe, no skip, no scissor', ev == [] and E.mem(S['g_sky_skip_now'], 1)[0] == 0 and E.r32(S['g_sky_nrect']) == 0)
print('== LOAD stats wrappers')
for a_, want in ((0x1882D0, 'ld_bot'), (0x181170, 'ld_vbl'), (0x012EBB, 'ld_slp')):
    b = E.mem(a_, 5); check('JMP @%x -> %s' % (a_, want), b[0] == 0xE9 and a_ + 5 + struct.unpack('<i', b[1:])[0] == S[want])
# fake the rest of each original: check the displaced instructions left the stack as the original would, then return
seen2 = []
def tail(addr, npop_regs, retn, label):
    def hk(uc, address, size, ud):
        if address != addr: return
        sp = uc.reg_read(UC_X86_REG_ESP)
        regs = struct.unpack('<%dI' % npop_regs, uc.mem_read(sp, 4 * npop_regs)) if npop_regs else ()
        sp += 4 * npop_regs
        ret = struct.unpack('<I', uc.mem_read(sp, 4))[0]
        args = struct.unpack('<2I', uc.mem_read(sp + 4, 8))
        seen2.append((label, regs, args, uc.reg_read(UC_X86_REG_ESI), uc.reg_read(UC_X86_REG_EAX)))
        uc.reg_write(UC_X86_REG_ESP, sp + 4 + retn); uc.reg_write(UC_X86_REG_EIP, ret)
    E.mu.hook_add(UC_HOOK_CODE, hk, begin=addr, end=addr)
tail(0x1882D6, 2, 8, 'bot')          # after push ebp; push esi; mov esi,[esp+0xc]
tail(0x181175, 0, 0, 'vbl')          # after mov eax,[0x192390]
tail(0x012EC1, 2, 4, 'slp')          # after push 0; push [esp+8]
E.w32(S['g_ld_gpu'], 0); E.w32(S['g_ld_vbl'], 0); E.w32(S['g_ld_slp'], 0)
E.mu.reg_write(UC_X86_REG_EBP, 0x1111); E.mu.reg_write(UC_X86_REG_ESI, 0x2222)
wr0 = E.r32(S['g_wait_run']); seen2.clear(); E.call(0x1882D0, args=(0xAAA, 0xBBB))
print('  BlockOnTime ->', [(l, [hex(x) for x in r], [hex(x) for x in g], hex(si)) for l, r, g, si, ax in seen2])
check('BlockOnTime: stock prologue state (esi = arg1), stack balanced (ret 8), wait counted',
      seen2 and seen2[0][1] == (0x2222, 0x1111) and seen2[0][2] == (0xAAA, 0xBBB) and seen2[0][3] == 0xAAA and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000 and E.r32(S['g_ld_gpu']) > 0)
check('task 016: BlockOnTime wait joins g_wait_run (phase CPU excludes it)', E.r32(S['g_wait_run']) - wr0 == E.r32(S['g_ld_gpu']))
wr0 = E.r32(S['g_wait_run']); seen2.clear(); E.call(0x181170)
check('BlockUntilVerticalBlank: eax = g_pDevice, stack balanced, wait counted', seen2 and seen2[0][4] == E.r32(0x192390) and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000 - 4 + 4 and E.r32(S['g_ld_vbl']) > 0)
check('task 016: the vsync wait joins g_wait_run (it used to be HUD CPU)', E.r32(S['g_wait_run']) - wr0 == E.r32(S['g_ld_vbl']) > 0)
wr0 = E.r32(S['g_wait_run']); seen2.clear(); E.call(0x012EBB, args=(33,))
check('Sleep: pushes (0, ms) as stock, stack balanced (ret 4), wait counted', seen2 and seen2[0][1] == (33, 0) and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000 and E.r32(S['g_ld_slp']) > 0)
check('task 016: Sleep joins g_wait_run', E.r32(S['g_wait_run']) - wr0 == E.r32(S['g_ld_slp']) > 0)
print('== task 158: Present frames-in-flight spin (W3) + push-buffer GET spin (W10) metered as WAIT GPU')
for a_, n_, want in ((0x185694, 5, 'w3_spin'), (0x188506, 5, 'w10_spin'), (0x188559, 7, 'w10_end')):
    b = E.mem(a_, n_); check('JMP @%x -> %s' % (a_, want), b[0] == 0xE9 and a_ + 5 + struct.unpack('<i', b[1:5])[0] == S[want] and b[5:] == b'\x90' * (n_ - 5))
def stop_at(addr, log):                              # a stock continuation address -> return to E.call's sentinel
    def hk(uc, address, size, ud):
        if address != addr: return
        log.append((addr, uc.reg_read(UC_X86_REG_ESI), uc.reg_read(UC_X86_REG_ECX), uc.reg_read(UC_X86_REG_ESP)))
        uc.reg_write(UC_X86_REG_EIP, EMU_RET)
    return E.mu.hook_add(UC_HOOK_CODE, hk, begin=addr, end=addr)
W3D = 0x80E80000                                      # a fake device: 2 presents queued, the flip lands after 3 wait steps
E.w32(W3D + 0x2B60, 7); E.w32(W3D + 0x2518, 5)
w3n = [0]
def w3step(a):
    w3n[0] += 1; E.vt_base += 50000
    if w3n[0] == 3: E.w32(W3D + 0x2518, 6)           # (the vblank DPC 0x18A270 completes a flip)
    return 0
E.stubs[0x187F50] = ('WaitStep', 0, w3step)
k0 = {n: E.r32(S[n]) for n in ('g_gw_w3', 'g_gw_w10', 'g_wait_all', 'g_wait_run', 'g_ld_gpu', 'g_gw_gpu')}
lg = []; h_ = stop_at(0x1856AC, lg)
E.mu.reg_write(UC_X86_REG_ESI, W3D); E.call(0x185694)
E.mu.hook_del(h_)
d = {n: E.r32(S[n]) - v for n, v in k0.items()}
print('  W3: wait steps %d, booked %s' % (w3n[0], d))
check('W3: stock loop (3 wait steps until issued - flipped < 2), resumes at 0x1856AC with ESI = device, stack as entered',
      w3n[0] == 3 and lg and lg[0][1] == W3D and lg[0][3] == 0x50F000 - 4)
check('W3: the spin is WAIT (>= 150000 TSC) in g_gw_w3 = g_wait_all = g_wait_run = WAIT GPU = gov gw',
      d['g_gw_w3'] >= 150000 and d['g_gw_w3'] == d['g_wait_all'] == d['g_wait_run'] == d['g_ld_gpu'] == d['g_gw_gpu'] and d['g_gw_w10'] == 0)
E.w32(W3D + 0x2518, 6); w3n[0] = 0; k0 = E.r32(S['g_gw_w3'])
lg = []; h_ = stop_at(0x1856AC, lg); E.mu.reg_write(UC_X86_REG_ESI, W3D); E.call(0x185694); E.mu.hook_del(h_)
check('W3: one frame in flight -> one stock wait step, no false spin', w3n[0] == 1 and lg)
del E.stubs[0x187F50]
cl = []
E.stubs[0x188030] = ('MakeSpaceTail', 0, lambda a: cl.append(E.mu.reg_read(UC_X86_REG_ECX)) or 0)
def w10loop(uc, address, size, ud):                   # the stock GET poll at 0x188510: spin 'GPU still behind', then free
    if address != 0x188510: return
    cl.append(('ecx', uc.reg_read(UC_X86_REG_ECX))); E.vt_base += 80000
    uc.reg_write(UC_X86_REG_EIP, 0x188559)
h1 = E.mu.hook_add(UC_HOOK_CODE, w10loop, begin=0x188510, end=0x188510)
k0 = {n: E.r32(S[n]) for n in ('g_gw_w3', 'g_gw_w10', 'g_wait_all', 'g_ld_gpu', 'g_gw_gpu')}
lg = []; h_ = stop_at(0x188560, lg)
E.mu.reg_write(UC_X86_REG_ESI, 0x5150); E.call(0x188506)
d = {n: E.r32(S[n]) - v for n, v in k0.items()}
check('W10: spin entered with ECX = 0x190 (displaced), exit runs the displaced call 0x188030 (ECX = ESI), resumes at 0x188560',
      cl[:2] == [('ecx', 0x190), 0x5150] and lg and lg[0][3] == 0x50F000 - 4)
check('W10: the GET spin is WAIT (>= 80000 TSC) in g_gw_w10 = g_wait_all = WAIT GPU = gov gw', d['g_gw_w10'] >= 80000 and
      d['g_gw_w10'] == d['g_wait_all'] == d['g_ld_gpu'] == d['g_gw_gpu'] and d['g_gw_w3'] == 0)
cl.clear(); w0 = E.r32(S['g_wait_all']); E.mu.reg_write(UC_X86_REG_ESI, 0x5150); E.call(0x188559)
E.mu.hook_del(h_); E.mu.hook_del(h1); del E.stubs[0x188030]
check('W10: the fence path (BlockOnFence, booked by ld_bot) reaching the shared exit books nothing more', cl == [0x5150] and E.r32(S['g_wait_all']) == w0)
if OLDP:                                            # the OLD page load line (S5c: the ptagent image has no old page)
    # overlay line with synthetic sums: 1400 TSC/us, 10 frames of 33.3 ms, GPU wait 10 ms, vsync 5 ms per frame
    E.w32(S['OCC_gov_tsc_us'], 1400); E.w32(S['g_ld_n'], 10)
    E.w32(S['g_ld_frame'], 1400 * 33333 * 10 & 0xffffffff); E.w32(S['g_ld_gpu'], 1400 * 10000 * 10); E.w32(S['g_ld_vbl'], 1400 * 5000 * 10)
    E.w32(S['g_ld_slp'], 0); E.w32(S['g_ld_slp_pg'], 0); E.w32(S['g_vw_cyc'], 0); E.w32(S['g_ovl_cyc'], 0)
    if 'OCC_dev_total' in S: E.w32(S['ld_dev_prev'], E.r32(S['OCC_dev_total']))  # this synthetic period has no dev CPU
    E.w32(S['g_gt_n'], 10); E.w32(S['g_gt_span'], 30000 * 10); E.w32(S['g_gt_nper'], 10); E.w32(S['g_gt_per'], 33333 * 10)
    E.mu.mem_write(S['set_stats'], b'\3'); E.mu.mem_write(S['set_pstats'], b'\0'); E.mu.mem_write(S['g_gmark'], b'\0')
    sv_x1 = E.r32(S['g_st_x1']); E.w32(S['g_st_x1'], 8 + 8 * 1000); E.mu.mem_write(S['set_stats'], b'\3'); E.mu.mem_write(S['set_pstats'], b'\0'); E.call(S['stats_build']); E.w32(S['g_st_x1'], sv_x1)
    line = E.mem(S['st_text'], 1200).decode('utf-16le').split('\0')[2]; print('   |', line)       # (#349: stats_load_line is C now, ov_load_line: line 3 of the FULL text)
    check('load line (task 016): CPU 55% OF FRAME, GPU EST 90%, waits GPU 10.0 / LIMIT 0.0 / VSYNC 5.0 / FLARE 0.0 of 33.3',
          line == 'CPU 55% OF FRAME  GPU EST 90%  WAIT GPU 10.0 LIMIT 0.0 VSYNC 5.0 FLARE 0.0 MS  FRAME 33.3')
print('== frame limiter wait (v2.11-perf34)')
for a_ in (0xBD983, 0xBCA56, 0x109293, 0x1093C7):
    b = E.mem(a_, 5); check('CALL @%x -> lim_wrap' % a_, b[0] == 0xE8 and a_ + 5 + struct.unpack('<i', b[1:])[0] == S['lim_wrap'])
def lim_body(a):
    E.w32(S['g_ld_slp'], E.r32(S['g_ld_slp']) + 1000)      # a Sleep(1) inside, already counted
    E.vt_base += 5 * 1400 * 1000                            # BUG-013: the limiter spends 5 ms (virtual TSC, 1400 MHz): lim_wrap must count it
    return 0
E.stubs[0x0BB060] = ('limiter', 0, lim_body)
lk = []; E.stubs[0x188180] = ('KickOff', 0, lambda a: lk.append(E.mu.reg_read(UC_X86_REG_ECX)) or 0); dp0 = E.r32(0x192390); E.w32(0x192390, 0x80F00000)
E.w32(S['g_ld_slp'], 0); w0 = E.r32(S['g_wait_all']); wr0 = E.r32(S['g_wait_run'])
E.call(S['lim_wrap'], eax=0x1234)
print('  kicks', lk, hex(E.mu.reg_read(UC_X86_REG_EAX))); check('gov6: push buffer kicked before the limiter wait (GPU finishes HUD / post meanwhile)', lk == [0x18F800])
del E.stubs[0x188180]; E.w32(0x192390, dp0)
print('  slp', E.r32(S['g_ld_slp']), 'wait diff', E.r32(S['g_wait_all']) - w0, hex(E.mu.reg_read(UC_X86_REG_EAX)), hex(E.mu.reg_read(UC_X86_REG_ESP)))
check('limiter time -> LIMIT wait + governor waits (Sleep not double-counted), stack ok',
      E.r32(S['g_ld_slp']) >= 1000 and E.r32(S['g_wait_all']) - w0 == E.r32(S['g_ld_slp']) - 1000 and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000
      and E.r32(S['g_wait_all']) - w0 > 0)
check('task 016: the limiter wait (net of its Sleep, ~5 ms) joins g_wait_run: HUD CPU no longer holds it', E.r32(S['g_wait_run']) - wr0 == E.r32(S['g_wait_all']) - w0 >= 5 * 1400 * 1000 - 5000)
del E.stubs[0x0BB060]
if OLDP:                                            # the old page clears the load sums
    check('LOAD sums restart after the line', E.r32(S['g_ld_n']) == 0 and E.r32(S['g_ld_gpu']) == 0)
print('== A2 alpha test on blended draws')
fl = []; rs = []
E.stubs[0x187330] = ('flush', 0, lambda a: fl.append(1) or 0)
E.stubs[0x1820A0] = ('rs_simple', 0, lambda a: rs.append((E.mu.reg_read(UC_X86_REG_ECX), E.mu.reg_read(UC_X86_REG_EDX))) or 0)
def state(blend=1, src=0x302, dst=0x303, op=0x8006, zw=0, st=0, at=0, af=0x207, ar=0x40):
    for adr, v in ((0x18F46C, blend), (0x18F478, src), (0x18F47C, dst), (0x18F4A8, op), (0x18F480, zw), (0x18F570, st), (0x18F470, at), (0x18F468, af), (0x18F474, ar)):
        E.w32(adr, v)
def flush(fn='at_flush'):
    fl.clear(); rs.clear(); E.call(S[fn]); return list(rs), len(fl)
E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], b'\x0f'); E.call(S['popts_update'])
E.mu.mem_write(S['g_at_forced'], b'\0')
FORCE = [(0x40300, 1), (0x4033C, 0x204), (0x40340, 0)]
state(); w, n = flush()
check('alpha blend, no Z/stencil write -> flush + alpha test GREATER 0 forced', n == 1 and w == FORCE)
state(dst=1); w, n = flush(); check('alpha-weighted additive (SRC_ALPHA, ONE) -> forced', w == FORCE)
state(blend=0, at=0, af=0x207, ar=0x40); w, n = flush()
check('next draw not blended -> Halo state restored from the cache (0, 0x207, 0x40)', w == [(0x40300, 0), (0x4033C, 0x207), (0x40340, 0x40)])
state(blend=0); w, n = flush(); check('nothing forced -> no extra state writes', w == [])
for name, kw in (('Z write on', dict(zw=1)), ('stencil on', dict(st=1)), ('ONE,ONE additive', dict(src=1, dst=1)),
                 ('multiply', dict(src=0x306, dst=0)), ('blend op not ADD', dict(op=0x800A)), ('Halo alpha test already on', dict(at=1))):
    state(**kw); w, n = flush(); check('%s -> not forced' % name, w == [] and n == 1)
state(); flush(); w, n = flush('at_restore')
check('AA-copy flush (0x184E3B) never forces, restores a forced state', n == 1 and w == [(0x40300, 0), (0x4033C, 0x207), (0x40340, 0x40)])
mk = E.mem(S['g_popts_mask'], 1); E.mu.mem_write(S['g_popts_mask'], b'\0'); E.call(S['popts_update'])
state(); w, n = flush(); check('AT masked off -> not forced', w == [] and n == 1)
E.mu.mem_write(S['g_popts_mask'], mk); E.mu.mem_write(S['g_popts_on'], b'\0'); E.call(S['popts_update'])
for a_, want in ((0x1873A8, 'at_flush'), (0x1846D2, 'at_flush'), (0x184E3B, 'at_restore')):
    b = E.mem(a_, 5); check('CALL @%x -> %s' % (a_, want), b[0] == 0xE8 and a_ + 5 + struct.unpack('<i', b[1:])[0] == S[want])
del E.stubs[0x187330], E.stubs[0x1820A0]
print('== A/B hotkeys (gov1: the perf31 reflection LOD bias experiment is removed)')
b = E.mem(0x627E2, 5); check('JMP @627e2 stock again (refl_wrap removed)', b[0] == 0xE9 and 0x627E2 + 5 + struct.unpack('<i', b[1:])[0] == 0x075C10)
padl(0, 0)
def r3(btn=11):                                # BACK + D-pad (right = byte 11, left = byte 10)
    E.mu.mem_write(PADS + 2 * 0x28 + 0x10, bytes(16)); E.mu.mem_write(PADS + 2 * 0x28 + 0x10 + 13, b'\3'); E.mu.mem_write(PADS + 2 * 0x28 + 0x10 + btn, b'\1')
    E.call(S['popts_hotkey']); E.mu.mem_write(PADS + 2 * 0x28 + 0x10, bytes(16)); E.call(S['popts_hotkey'])
ABR = S.get('OCC_seam_ctr_rb', 0)
ABL = S.get('OCC_seam_ctr_lb', S['g_gov_en'])
oo = [E.mem(S['g_occ_on'], 1)[0]]; ab = []
if ABR: E.mu.mem_write(ABR, b'\1')
E.mu.mem_write(ABL, b'\1')
for _ in range(2):
    r3(); oo.append(E.mem(S['g_occ_on'], 1)[0]); ab.append(E.mem(ABR, 1)[0] if ABR else E.r32(S['ab_slots']))
lf = []
for _ in range(2): r3(10); lf.append(E.mem(ABL, 1)[0])
if ABR: E.mu.mem_write(ABR, b'\1')
E.mu.mem_write(ABL, b'\0' if ABR else b'\1')
check('BACK+RIGHT uses GEAA in telem, unused otherwise; BACK+LEFT works; culling untouched',
      oo == [2, 2, 2] and ab == ([0, 1] if ABR else [0, 0]) and lf == [0, 1])
E.mu.mem_write(S['g_lgt_nst'], b'\0')
E.mu.mem_write(S['g_occ_on'], b'\2')
print('== PERF OPTIMIZATIONS menu row (v2.11-perf27)')
padl(0, 0)
E.mu.mem_write(S['g_popts_on'], b'\0'); E.mu.mem_write(S['g_popts_last'], b'\0'); E.mu.mem_write(S['set_popts'], b'\1'); E.call(S['popts_hotkey'])
o1 = E.mem(S['g_popts_on'], 1)[0]; e1 = E.mem(S['g_popts_eff'], 1)[0]
E.mu.mem_write(S['g_popts_on'], b'\0'); E.call(S['popts_hotkey']); o2 = E.mem(S['g_popts_on'], 1)[0]
E.mu.mem_write(S['set_popts'], b'\0'); E.call(S['popts_hotkey']); o3 = E.mem(S['g_popts_on'], 1)[0]
check('setting ON applies once (PERF OPTS on, mask in effect); a poked g_popts_on is not re-applied; OFF applies', (o1, o2, o3) == (1, 0, 0) and e1 == E.mem(S['g_popts_mask'], 1)[0])
print('== SUPERSAMPLE AA options (v2.11-perf16, task 017: + 2X SS HORIZONTAL / 4X SS / 4X SS GAUSSIAN)')
res = {}
for idx in (5, 6, 7, 8):
    for mode in (3, 0, 2, 6, 4):
        E.w32(S['g_req_msaa'], idx); E.w32(S['g_force_plain'], 0); E.call(S['res_compute'], eax=mode)
        u, v = struct.unpack('<2f', E.mem(S['g_uv_inset_u'], 8))
        res[(idx, mode)] = (E.r32(S['g_res_ms']), E.r32(S['g_res_pitchW']), round(u, 3), round(v, 3), E.r32(S['g_ir']))
        print('  idx %d mode %d: ms %04x pitchW %d inset u %.3f v %.3f (ir %d)' % ((idx, mode) + res[(idx, mode)]))
check('720P: MS 0x2012 (1x2 supersample), pitch width 1280, v inset for 2x vertical magnification', res[(5, 3)][:2] == (0x2012, 1280) and res[(5, 3)][3] == 0.45)
check('480P: MS 0x2012', res[(5, 0)][0] == 0x2012)
check('IR / hybrid mode (480W): falls back to 2X multisample', res[(5, 2)][4] != 0 and res[(5, 2)][0] == 0x1021)
check('720P: 2X SS HORIZONTAL 0x2021, pitch width 2560, u inset 0.45 (x magnified), v 0.4', res[(6, 3)][:2] == (0x2021, 2560) and res[(6, 3)][2] == 0.45 and res[(6, 3)][3] == 0.4)
check('720P: 4X SS 0x2022 / 4X SS GAUSSIAN 0x2222, pitch width 2560, both insets', res[(7, 3)][:2] == (0x2022, 2560) and res[(8, 3)][:2] == (0x2222, 2560) and res[(7, 3)][2:4] == (0.45, 0.45))
check('480P: new SS types keep their type (direct mode)', [res[(i, 0)][0] for i in (6, 7, 8)] == [0x2021, 0x2022, 0x2222])
check('480W / DYN (IR modes): every SS type falls back to 2X multisample 0x1021', all(res[(i, m)][0] == 0x1021 for i in (5, 6, 7, 8) for m in (2, 6)))
check('1080I: no AA for any type', all(res[(i, 4)][0] in (0, 0x2011) for i in (5, 6, 7, 8)))
lst = S['list_msaa']; n = E.r32(lst)
names = [E.mem(E.r32(lst + 4 + 4 * i), 40).decode('utf-16le').split('\0')[0] for i in range(n)]
P2I = list(E.mem(S['aa_p2i'], 10)); I2P = list(E.mem(S['aa_i2p'], 10))
check('menu list: 10 entries in display order (task 022: cheapest first; task 041: SEAM at position 1; task 078: SEAM ADAPTIVE removed) OFF / SEAM / 2X / 2X Q / 2X SS V / H / 4X / 4X G / 4X SS / 4X SS G; '
      'aa_p2i = ini value per position (0 9 1 3 5 6 2 4 7 8), aa_i2p its inverse; help per position = that ini value\'s',
      n == 10 and names == ['OFF', 'GEAA', '2X', '2X QUINCUNX', '2X SS VERTICAL', '2X SS HORIZONTAL', '4X', '4X GAUSSIAN', '4X SUPERSAMPLE', '4X SS GAUSSIAN'] and
      P2I == [0, 9, 1, 3, 5, 6, 2, 4, 7, 8] and all(I2P[P2I[q]] == q for q in range(10)) and
      all(E.r32(S['help_msaa'] + 4 * q) == S['h_aa%d' % P2I[q]] for q in range(10)))
print('== task 041: SEAM (AA index 9): res_compute -> g_seam_on, gm_post hook after sun glow, stats AA field')
tfo = lambda: E.mem(S['OCC_g_seam_on'], 1)[0]
res_tf = {}
for idx in range(11):
    for mode in (0, 1, 2, 3, 4, 6):
        for plain in (0, 1):
            E.w32(S['g_req_msaa'], idx); E.w32(S['g_force_plain'], plain); E.call(S['res_compute'], eax=mode)
            res_tf[(idx, mode, plain)] = (tfo(), E.r32(S['g_res_ms']), E.r32(S['g_res_msidx']))
E.w32(S['g_force_plain'], 0)
check('res_compute: g_seam_on = 1 only for SEAM (9), in every mode incl. 1080I (D3), 0 on the loading screen; the retired 10 (task 078) = OFF',
      all(res_tf[(i, m, p)][0] == (i == 9 and not p) for i in range(11) for m in (0, 1, 2, 3, 4, 6) for p in (0, 1)) and
      all(res_tf[(10, m, 0)][2] == 0 for m in (0, 1, 2, 3, 4, 6)))
check('res_compute: SEAM uses no D3D multisample type (g_res_ms as OFF in every mode: no frame-buffer reset OFF <-> SEAM, exclusive with MSAA)',
      all(res_tf[(9, m, 0)][1] == res_tf[(0, m, 0)][1] for m in (0, 1, 2, 3, 4, 6)) and res_tf[(9, 3, 0)][2] == 9 and res_tf[(9, 4, 0)][2] == 9)
for mode in (0, 1, 2, 3, 4, 6):
    E.mu.reg_write(UC_X86_REG_EBX, mode); E.call(S['aa_ok'], eax=9)
    res_tf[('ok', mode)] = E.mu.reg_read(UC_X86_REG_EAX)
check('aa_ok: SEAM offered in every mode, 1080I included', [res_tf[('ok', m)] for m in (0, 1, 2, 3, 4, 6)] == [1, 1, 1, 1, 1, 1])
# gm_post: off = one compare + not-taken branch before the stock thunk; on = sun glow, then seam_post(W, H, g_gcal, vis)
order_ = []
E.stubs[0x0606B0] = ('sun', 0, lambda a: order_.append(('sun', E.mu.reg_read(UC_X86_REG_ESP))) or 0x5A5A1234)
E.w32(S['g_res_W'], 960); E.w32(S['g_res_H'], 540); E.w32(S['g_gcal'], 1100)
gm_lo, gm_hi = S['gm_post'], S['gm_common']                 # (gm_post's code incl. .after, up to gm_common)
nins = []
h1 = E.mu.hook_add(UC_HOOK_CODE, lambda uc, a, sz, ud: nins.append(a), begin=gm_lo, end=gm_hi - 1)
SMCMP = b'\x80\x3d' + struct.pack('<I', S['OCC_g_seam_on']) + b'\x00'  # cmp byte [OCC_g_seam_on], 0
sm_cmp = [gm_lo + k for k in range(gm_hi - gm_lo) if E.mem(gm_lo + k, 7) == SMCMP]
sm_args = []
E.stubs[S['OCC_seam_post']] = ('seam', 0, lambda a: order_.append(('sm',)) or sm_args.append(struct.unpack('<4I', E.mem(E.mu.reg_read(UC_X86_REG_ESP) + 4, 16))) or 0x66)
REGS_ = dict(ebx=0x11112222, esi=0x33334444, edi=0x55556666, ebp=0x50E000)
def gm_run(on, pst, sst=0):
    E.mu.mem_write(S['OCC_g_seam_on'], bytes([on])); E.mu.mem_write(S['set_pstats'], bytes([pst])); E.mu.mem_write(S['set_stats'], bytes([sst])); nins.clear(); order_.clear(); sm_args.clear()
    for k_, v_ in REGS_.items(): E.mu.reg_write(getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_' + k_.upper()), v_)
    E.call(S['gm_post'])
    regs = {k_: E.mu.reg_read(getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_' + k_.upper())) for k_ in REGS_}
    return dict(n=len(nins), srd=sum(a in sm_cmp for a in nins), nx=E.mem(sm_cmp[0] + 7, 1)[0] if sm_cmp else None, order=list(order_), args=list(sm_args), regs=regs, eax=E.mu.reg_read(UC_X86_REG_EAX), esp=E.mu.reg_read(UC_X86_REG_ESP))
off_, on0, on1, on2, on3 = gm_run(0, 0), gm_run(1, 0, 3), gm_run(1, 1, 0), gm_run(1, 0, 2), gm_run(1, 0, 1)
E.mu.hook_del(h1); E.mu.mem_write(S['OCC_g_seam_on'], b'\0'); E.mu.mem_write(S['set_pstats'], b'\0'); E.mu.mem_write(S['set_stats'], b'\0')
del E.stubs[0x0606B0]; del E.stubs[S['OCC_seam_post']]
print('   gm_post off: %d instructions in gm_post (incl. the stock push / push / jmp), %d of them the g_seam_on compare (then jne %#x); on: %s' % (off_['n'], off_['srd'], off_['nx'] or 0, on1['order']))
rel = 'OCC_t0d_on' not in S                           # (release / playtest: no TELEM code in gm_post)
check('SEAM off: gm_post = one read of g_seam_on (compare + not-taken branch, task 041) + the stock thunk%s; sun glow entered with the caller\'s stack, seam_post never called'
      % (' (5 instructions in all)' if rel else ''),
      off_['srd'] == 1 and len(sm_cmp) == 2 and off_['nx'] in (0x75, 0x0F) and (off_['n'] == 5 or not rel) and off_['order'] == [('sun', 0x50F000 - 4)] and off_['esp'] == 0x50F000 and off_['eax'] == 0x5A5A1234 or print('    ', off_))
check('SEAM on: gm_post calls sun glow, then seam_post(g_res_W, g_res_H, g_gcal, vis = 1 at stats LIGHT / FULL or set_pstats, 0 at FPS-only stats), '
      'returns with the stack balanced, registers kept, EAX = sun glow\'s', on0['order'] == [('sun', 0x50F000 - 8), ('sm',)] and on0['args'] == [(960, 540, 1100, 1)]
      and on1['args'] == [(960, 540, 1100, 1)] and on2['args'] == [(960, 540, 1100, 1)] and on3['args'] == [(960, 540, 1100, 0)]
      and on0['esp'] == 0x50F000 and on0['regs'] == REGS_ and on0['eax'] == 0x5A5A1234 or print('    ', on0, on1, on2, on3))
if OLDP:                                            # the OLD page line 2 (GEAA CPU / GPU); the new page has them on line 4 and the detail lines
    # stats AA field (LIGHT and FULL alike: the label + SEAM's CPU / GPU ms averaged since the refresh before, then cleared)
    E.mu.mem_write(S['OCC_g_seam_on'], b'\1'); E.mu.mem_write(S['OCC_g_seam_menu'], b'\1')
    runs_ = lambda k: E.w32(S['OCC_seam_runs'], E.r32(S['OCC_seam_runs']) + k)    # seam_runs: SEAM draws since the last refresh
    sums_ = lambda: tuple(E.r32(S['OCC_' + n_]) for n_ in ('seam_cpu_us', 'seam_cpu_n', 'seam_gpu_us', 'seam_gpu_n'))
    setms = lambda c, cn, g, gn: [E.w32(S['OCC_' + n_], v_) for n_, v_ in (('seam_cpu_us', c), ('seam_cpu_n', cn), ('seam_gpu_us', g), ('seam_gpu_n', gn))]
    tier_txt(2, 0x2011)                                                           # (snapshot)
    runs_(30); setms(300 + 400 + 500, 3, 6000 + 6900 + 7350, 3)
    t2_ = tier_txt(2, 0x2011)
    n2_ = sums_()
    runs_(30); setms(300 + 400 + 500, 3, 6000 + 6900 + 7350, 3)
    t3_ = tier_txt(3, 0)
    n3_ = sums_()
    runs_(1); setms(0, 0, 0, 0); t3b = tier_txt(3, 0)                             # draws but no sample yet: '-'
    setms(900, 1, 6000, 1)
    t3s = tier_txt(3, 0)                                                          # no draw since the refresh before: SEAM SKIP (1080I, split screen, ...)
    n3s = sums_()
    t2s = tier_txt(2, 0x2011)
    runs_(1); t2m = tier_txt(2, 0x1021)
    tier_txt(3, 0); E.mu.mem_write(S['OCC_seam_part'], b'\1'); runs_(1); setms(400, 1, 3000, 1); t3p = tier_txt(3, 0); E.mu.mem_write(S['OCC_seam_part'], b'\0')   # task 042: an incremental set
    runs_(1); setms(300, 1, 6000, 1); E.w32(S['OCC_seam_sbl'], 12); t3a = tier_txt(3, 0)                                 # task 078: the budget's level 12
    t3a4 = tier_txt(3, 0)                                                                                                 # (no draw since: SEAM SKIP, the level still shown)
    E.w32(S['OCC_seam_sbl'], 0)
    E.mu.mem_write(S['OCC_g_seam_on'], b'\0'); E.mu.mem_write(S['OCC_g_seam_menu'], b'\0')
    print('   stats LIGHT:', t2_[1]); print('   stats FULL:', t3_[1]); print('   stats FULL, no draw since the last refresh:', t3s[1])
    check('stats AA field: LIGHT and FULL "GEAA CPU 0.4 GPU 6.8 MS" (averages of the second: 1200 / 3 us, 20250 / 3 us), sums cleared; no sample -> "-"; MSAA type wins',
          '  GEAA CPU 0.4 GPU 6.8 MS  ' in t2_[1] and n2_ == (0, 0, 0, 0) and '  GEAA CPU 0.4 GPU 6.8 MS  ' in t3_[1] and n3_ == (0, 0, 0, 0)
          and 'GEAA RIGID P ' in ' '.join(t3_) and 'SEAM' not in ' '.join(t3_ + t2_)
          and '  GEAA CPU - GPU - MS  ' in t3b[1] and '  MSAA 2X  ' in t2m[1] and 'GEAA' not in t2m[1])
    check('stats AA field: SEAM selected but seam_runs did not advance since the last refresh -> "GEAA SKIP" (LIGHT and FULL, no numbers, sums cleared)',
          '  GEAA SKIP  ' in t3s[1] and n3s == (0, 0, 0, 0) and '  GEAA SKIP  ' in t2s[1] and 'CPU' not in t3s[1].split('FREE')[0] + t2s[1].split('FREE')[0])
    check('stats AA field (task 042 P1): the live set is an incremental one (seam_part 1, no BSP precompute) -> "GEAA PARTIAL CPU 0.4 GPU 3.0 MS"; seam_part 0 -> no PARTIAL',
          '  GEAA PARTIAL CPU 0.4 GPU 3.0 MS  ' in t3p[1] and 'PARTIAL' not in t3_[1] + t2_[1] or print('    ', t3p[1]))
    check('stats AA field (task 078): the GEAA BUDGET shedding (seam_sbl 12) -> "GEAA B12" (was task 056 "SEAM A<step>"); "GEAA SKIP B12" without a draw; level 0 -> no B',
          ' GEAA B12 ' in t3a[1] and 'GEAA SKIP B12' in t3a4[1] and ' B1' not in t3_[1] and ' B1' not in t3s[1])
    print('   stats FULL budget:', t3a[1][:60], '|', t3a4[1][:60])
E.w32(S['g_req_msaa'], 0); E.call(S['res_compute'], eax=3)
print('== gov5: shadow timing removed (stock CALLs back; task 202: blur skip + receiver hook gone too, checked above)')
for a_, want in ((0x5B5F8, 0x05A860), (0x5B60C, S.get('shb_t_cdraw', 0x05B190))):   # task 215: 0x5B60C = the S3 batch's caster-draw thunk
    b = E.mem(a_, 5); check('CALL @%x -> %x' % (a_, want), b[0] == 0xE8 and a_ + 5 + struct.unpack('<i', b[1:])[0] == want)
E.mu.mem_write(S['set_pstats'], b'\0'); E.mu.mem_write(S['g_gmark'], b'\0')
print('== CPU occlusion culling (v2.11-perf35/36)')
import re as _re
_syms = os.path.splitext(sys.argv[2])[0] + '.syms'                 # the build's own C symbols (build.py writes it next to the .map)
if not os.path.exists(_syms): sys.exit('emu_perf: %s missing: the build\'s C symbols are required (tools/build.py writes <tag>.syms next to <tag>.map)' % _syms)
for _l in open(_syms):
    _m = _re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: S[_m.group(1)] = int(_m.group(2), 16)
for a_, want in ((0x78654, 'o2_bsp1'), (0x5B6F6, 'obj_wrap')):
    b = E.mem(a_, 5); check('CALL @%x -> %s' % (a_, want), b[0] == 0xE8 and a_ + 5 + struct.unpack('<i', b[1:])[0] == S[want])
ZB = 0x80D80000; LOGB = 0x80B00000
E.w32(S['OCC_occ_twosided'], 1)                     # v2.11-perf57: test scenes are one-sided triangles of either winding
def occ_lv0():                                      # gov12 M0: no culler level any more; a pre-M0 build (the golden-hash
    for k_ in ('g_occ_gl', 'OCC_occ_gl'):            # capture below) is put at its level 0, which is what M0 always does
        if k_ in S: E.w32(S[k_], 0)
occ_lv0(); kicks = []; E.stubs[0x188180] = ('KickOff', 0, lambda a: kicks.append(1) or 0)   # v2.11-perf41
CBUF = 0x80F00000
PCB = 0x80E50000
E.mu.mem_write(PCB, bytes(2048 * 40))
SCT = 0x80C00000
FPT = 0x80C80000
RBC = 0x82000000                                    # v2.11-perf69 range bounds cache (gov11: 408 KB, own mapping)
E.mu.mem_map(0x82000000, 0x80000)
FPC = 0x80B80000                                    # v2.11-perf71 first-person image cache
pool = [ZB, LOGB, CBUF, SCT, RBC, PCB]                 # (v2.11-perf77: no FPC / FPT pools, the dropped FP occluder)
E.w32(S['OCC_occ_tc_on'], 0)                           # (v2.11-perf78 temporal skip: own section below)
E.w32(S['OCC_occ_osk_on'], 0)                          # (v2.11-perf80 occluder skip: own section below)
E.w32(0x1D66A0, EMU_STUB + 0xF500); E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, lambda a: pool.pop(0))
E.mu.mem_write(0x2FC6C8, F(0, 0, 0, 1, 0, 0, 0, 0, 1)); E.mu.mem_write(0x2FC6EC, b'\0')
E.mu.mem_write(0x2FC7FC, b''.join(F(*c) for c in corners))
E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], b'\xff'); E.call(S['popts_update'])
E.mu.mem_write(0x2D2B80, b'\1'); E.w32(S['OCC_occ_zb'], 0); E.w32(S['OCC_occ_log'], 0); E.mu.mem_write(S['g_occ_on'], b'\1')
walk = []; coll = []
E.stubs[0x054010] = ('bsp_walk', 5, lambda a: walk.append((a, E.mu.reg_read(UC_X86_REG_ECX))) or 0)
E.stubs[0x0542F0] = ('collect', 0, lambda a: coll.append(1) or 0)
E.call(S['occ_fhook'])
b = E.mem(0x5D4F1, 5); check('v2.11-perf37 CALL @5d4f1 (BSP1 surface collection) -> bsp_collect', b[0] == 0xE8 and 0x5D4F1 + 5 + struct.unpack('<i', b[1:])[0] == S['bsp_collect'])
c1 = len(coll); E.call(S['bsp_collect']); c2 = len(coll); E.call(S['bsp_collect']); c3 = len(coll)
check('collection moved before render_objects: run by the window hook, the stock call skipped once, then stock again', (c1, c2, c3) == (1, 1, 2))
check('window start: pools allocated, camera valid, BSP1 lists walked with our callbacks (0x54010: ECX 0x38BE14, cb occ_cb)',
      E.r32(S['OCC_occ_zb']) == ZB and E.r32(S['OCC_occ_log']) == LOGB and E.r32(S['OCC_occ_valid']) == 1 and walk and walk[0][1] == 0x38BE14 and walk[0][0][2] == S['occ_cb'])
check('v2.11-perf77 pools: indexed scenery cache + range bounds + part cache, no first-person pools', pool == [] and E.r32(S['OCC_occ_sctri']) == SCT and E.r32(S['OCC_occ_rbc']) == RBC and E.r32(S['OCC_occ_pcache']) == PCB)
VB2 = 0x80E80000; VBO2 = 0x80E9F000; DESC2 = 0x80EA0000; IDX2 = 0x80EA1000; IBH2 = 0x80EA8000; SH = 0x80EA9000
st = lambda k: E.r32(S['OCC_occ_st'] + 4 * k)
def setup(tris, slot=5, base=0, vcount=None):
    verts = [v for t in tris for v in t]
    E.mu.mem_write(VB2, b''.join(F(*v) + bytes(20) for v in verts))
    E.w32(VBO2 + 4, VB2 & 0x7FFFFFFF); E.mu.mem_write(DESC2, struct.pack('<HHI', 1, 0, vcount if vcount is not None else len(verts)) + bytes(8)); E.w32(DESC2 + 0x10, VBO2)
    E.mu.mem_write(IDX2 + base * 6, struct.pack('<%dH' % len(verts), *range(len(verts))))
    E.w32(IBH2 + 4, IDX2); E.w32(0x27FBB0, IBH2); E.w32(0x27CBA8 + slot * 12, base)
def cb(tris, alpha=0, slot=5, base=0):
    setup(tris, slot, base)
    E.mu.mem_write(SH + 0x28, struct.pack('<I', alpha))
    E.call(S['occ_cb'], ecx=SH, args=(slot, 0, len(tris), DESC2)); return E.mu.reg_read(UC_X86_REG_ESP)
wall = [((10, 30, 30), (10, -30, 30), (10, -30, -30)), ((10, 30, 30), (10, -30, -30), (10, 30, -30))]
sp = cb(wall)
check('occluder callback: wall rasterized (2 tris), ret 0x10', st(1) == 2 and sp == 0x50F000)
zq = struct.unpack('<%dH' % (256 * 144), E.mem(ZB, 256 * 144 * 2))
print('  zq min max', min(zq), max(zq), sum(1 for z in zq if z == 0), sorted(set((i % 256, i // 256) for i, z in enumerate(zq) if z == 0))[:6]); check('depth ~ 0.02*65535/10 (conservative, a touch farther), whole buffer', min(zq) > 100 and max(zq) <= 131)
cb([((5, 1, 1), (5, -1, 1), (5, -1, -1))], alpha=1)
check('alpha-tested shader: not an occluder (counted)', st(3) == 1 and st(1) == 2)
# a later-pass surface range behind the wall + one in front, both "BSP1" ranges
ranges = [((20, 1, 1), (20, -1, 1), (20, -1, -1)), ((6, 1, 1), (6, -1, 1), (6, -1, -1))]
setup(ranges, slot=6, base=100)
E.mu.mem_write(SH + 0x28, b'\0\0\0\0')
E.call(S['occ_cb'], ecx=SH, args=(6, 0, 2, DESC2))
before = E.mem(IDX2 + 600, 12)
E.stubs[0x07A2F0] = ('bsp1draw', 4, lambda a: 0)
def bsp1(seq):                                    # BSP1's real draws, in the walked order
    for slot, n in seq: E.call(S['o2_bsp1'], eax=n, args=(slot, 0, DESC2, 0))
bsp1([(5, 2), (5, 1), (6, 2)])
E.call(S['occ_cull'])
after = struct.unpack('<6H', E.mem(IDX2 + 600, 12))
print('  after BSP1: indices', after, 'culled', st(9), 'of', st(8))
check('hidden triangle -> degenerate (i,i,i), visible kept', after == (0, 0, 0, 3, 4, 5) and st(9) >= 1)
# objects
D_hid, D_vis = 0x80EB2000, 0x80EB3000
E.mu.mem_write(D_hid + 0x50, F(25, 0, 0, 1.0)); E.mu.mem_write(D_vis + 0x50, F(7, 0, 0, 1.0))
od = []
E.stubs[0x05B190] = ('objdraw', 1, lambda a: od.append(a[0]) or 0)
E.mu.reg_write(UC_X86_REG_EBP, D_hid); E.call(S['obj_wrap'], args=(0x1111,)); sp1 = E.mu.reg_read(UC_X86_REG_ESP)
E.mu.reg_write(UC_X86_REG_EBP, D_vis); E.call(S['obj_wrap'], args=(0x2222,))
check('object behind the wall not drawn (ret 4), object in front drawn', od == [0x2222] and sp1 == 0x50F000 and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000 and (st(4), st(5)) == (2, 1))
# v2.11-perf41 sky tiles from the CPU buffer + GPU kick before the CPU work
check('v2.11-perf41 push buffer kicked to the GPU before the occluder raster', len(kicks) >= 1)
DEV = 0x80EC0000; E.w32(0x192390, DEV); E.mu.mem_write(DEV + 0xB00, struct.pack('<4I', 0, 0, 1280, 720))
E.mu.mem_write(S['g_occ_on'], b'\2')
skyd = []; ssc = []
E.stubs[0x0A26B0] = ('skymodel', 11, lambda a: skyd.append(list(a) + [E.mu.reg_read(UC_X86_REG_EAX), E.mu.reg_read(UC_X86_REG_ECX)]) or 0)
E.stubs[0x181D50] = ('SetScissors', 3, lambda a: ssc.append((a[0], a[1], [struct.unpack('<4i', E.mem(a[2] + 16 * i, 16)) for i in range(a[0])] if a[0] else None)) or 0)
def skyhook():
    skyd.clear(); ssc.clear()
    E.mu.reg_write(UC_X86_REG_EAX, 0x1234ABCD); E.mu.reg_write(UC_X86_REG_ECX, 0x5678EF01)
    E.call(S['sky_draw_hook'], args=tuple(range(100, 111)), eax=0x1234ABCD)
    return E.mu.reg_read(UC_X86_REG_ESP)
E.call(S['occ_fhook'])
cb([((10, 30, 30), (10, 0, 30), (10, 0, -30)), ((10, 30, 30), (10, 0, -30), (10, 30, -30))])   # left half covered
sp_ = skyhook()
print('  half wall: sky scissors', ssc[:1], 'draws', len(skyd))
ok_s = len(skyd) == 1 and skyd[0][:11] == list(range(100, 111)) and skyd[0][11:] == [0x1234ABCD, 0x5678EF01] and ssc and ssc[0][0] == 8 and ssc[0][1] == 0 and sp_ == 0x50F000
if ok_s:
    xs = [r[0] for r in ssc[0][2]]; xe = [r[2] for r in ssc[0][2]]
    ok_s = min(xs) >= 600 and max(xe) == 1280 and min(r[1] for r in ssc[0][2]) == 0 and max(r[3] for r in ssc[0][2]) == 720 and ssc[-1][0] in (0, 8)
check('sky behind a half-screen wall: drawn once, scissored to the open half (8 windows), then reset; args, EAX/ECX inputs (perf41 crash) + ret 0x2C', ok_s)
E.call(S['occ_fhook'])
cb(wall)
sp_ = skyhook()
check('view fully covered by BSP1 occluders: sky model not drawn this frame', skyd == [] and sp_ == 0x50F000)
E.call(S['occ_fhook'])
sp_ = skyhook()
check('nothing in the way: the stock / A4 path (no CPU scissor)', len(skyd) == 1 and all(c[0] != 8 for c in ssc))
E.mu.mem_write(S['g_occ_on'], b'\1'); E.call(S['occ_fhook']); cb(wall); sp_ = skyhook()
check('BACK+R3 mode 1: CPU sky tiles off', len(skyd) == 1)
E.mu.mem_write(S['g_occ_on'], b'\2')
del E.stubs[0x181D50], E.stubs[0x0A26B0]
E.call(S['occ_fhook']); cb(wall)
# v2.11-perf44 early env cull (before BSP1) + compact index lists + shadow caster cull
E.call(S['occ_fhook'])
rng3 = [((20, 1, 1), (20, -1, 1), (20, -1, -1)), ((6, 1, 1), (6, -1, 1), (6, -1, -1)), ((22, 2, 2), (22, -2, 2), (22, -2, -2))]
hid3 = [((25, 1, 1), (25, -1, 1), (25, -1, -1))]
allv = [v for t in wall + rng3 + hid3 for v in t]               # one vertex buffer, 3 slots
setup(wall + rng3 + hid3, slot=5, base=0)
for sl_, b_, k0, n_ in ((5, 0, 0, 2), (6, 100, 6, 3), (7, 200, 15, 1)):
    E.mu.mem_write(IDX2 + b_ * 6, struct.pack('<%dH' % (3 * n_), *range(k0, k0 + 3 * n_))); E.w32(0x27CBA8 + sl_ * 12, b_)
E.mu.mem_write(SH + 0x28, b'\0\0\0\0')
for sl_, n_ in ((5, 2), (6, 3), (7, 1)): E.call(S['occ_cb'], ecx=SH, args=(sl_, 0, n_, DESC2))
E.w32(S['g_occ_mm_l'], 0); E.call(S['OCC_occ_cull_early'])
i6 = struct.unpack('<9H', E.mem(IDX2 + 600, 18)); i7 = struct.unpack('<3H', E.mem(IDX2 + 1200, 6))
print('  early cull: slot 6 indices', i6, 'slot 7', i7, 'early', E.r32(S['OCC_occ_early']))
check('v2.11-perf44 before BSP1: hidden env triangles degenerate already (2 of 3 in slot 6, slot 7 whole)',
      E.r32(S['OCC_occ_early']) == 1 and i6 == (6, 6, 6, 9, 10, 11, 12, 12, 12) and i7 == (15, 15, 15))
d2 = []
def drawrec(a):
    sl = struct.unpack('<i', E.mem(0x27CBA8 + a[0] * 12, 4))[0]
    p_ = (E.r32(E.r32(0x27FBB0) + 4) + (sl + a[1]) * 6) & 0xffffffff
    n_ = E.mu.reg_read(UC_X86_REG_EAX)
    d2.append((a[0], n_, struct.unpack('<%dH' % (3 * n_), E.mem(p_, 6 * n_)) if n_ else ()))
    return 0
E.stubs[0x07A2F0] = ('bsp1draw', 4, drawrec)
for sl_, n_ in ((5, 2), (6, 3), (7, 1)): E.call(S['o2_bsp1'], eax=n_, args=(sl_, 0, DESC2, 0))
print('  BSP1 draws (slot, count, indices):', d2)
check('BSP1 draw of a partly hidden range -> its compact copy (1 visible triangle, original indices), wall drawn as is, all-hidden range skipped',
      len(d2) == 2 and d2[0] == (5, 2, (0, 1, 2, 3, 4, 5)) and d2[1] == (6, 1, (9, 10, 11)) and struct.unpack('<i', E.mem(0x27CBA8 + 6 * 12, 4))[0] == 100 and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
d2.clear()
for site in (0x663E5, 0x769BA, 0x7576F, 0x761ED):
    b = E.mem(site, 5); check('CALL @%x -> o2_sub' % site, b[0] == 0xE8 and site + 5 + struct.unpack('<i', b[1:])[0] == S['o2_sub'])
E.call(S['o2_sub'], eax=3, args=(6, 0, DESC2, 0)); E.call(S['o2_sub'], eax=2, args=(6, 1, DESC2, 0))
check('later pass: same compact copy; a draw of part of the range (first 1, 2 tris) as is (degenerates cover it)',
      d2[0] == (6, 1, (9, 10, 11)) and d2[1][:2] == (6, 2) and d2[1][2] == (9, 10, 11, 12, 12, 12))
st_ = [E.r32(S['OCC_occ_st'] + o) for o in (72, 76, 80)]
check('ENV SUB/SKIP counters: 3 redirected draws (1 skipped), 2 + 2 + 1 triangles saved', st_ == [3, 1, 5])
# v2.11-perf68 single-stream 0x7A3D0 (light receivers via rd_any; task 201: the shadow receiver site 0x6B04B chains shd_t_rdraw -> o3_sub) -> the same compact copies
d2.clear()
E.stubs[0x07A3D0] = ('litdraw', 3, drawrec)
E.mu.mem_write(S['g_lgt_cur'], b'\0')
for sl_, n_ in ((5, 2), (6, 3), (7, 1)): E.call(S['rd_any'], eax=n_, args=(sl_, 0, DESC2))
print('  0x7A3D0 draws (slot, count, indices):', d2, 'LIT SUB/SKIP/saved', [E.r32(S['OCC_occ_st'] + o) for o in (200, 204, 208)])
check('light receiver draws (0x7A3D0, via rd_any) -> compact copies, all-hidden skipped, ret 0xC; counted apart from ENV',
      d2 == [(5, 2, (0, 1, 2, 3, 4, 5)), (6, 1, (9, 10, 11))] and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000
      and [E.r32(S['OCC_occ_st'] + o) for o in (200, 204, 208)] == [2, 1, 3] and [E.r32(S['OCC_occ_st'] + o) for o in (72, 76, 80)] == [3, 1, 5]
      and struct.unpack('<i', E.mem(0x27CBA8 + 6 * 12, 4))[0] == 100)
del E.stubs[0x07A3D0]
# v2.11-perf78 temporal coherence: level triangles visible recently are not re-tested for 2-5 frames
E.stubs[0x07A2F0] = ('bsp1draw', 4, lambda a: 0)
E.w32(S['OCC_occ_tc_on'], 1)
def tc_frame(with_wall):
    E.call(S['occ_pub']); E.call(S['occ_fhook'])
    setup(wall + rng3 + hid3, slot=5, base=0)
    for sl_, b_, k0, n_ in ((5, 0, 0, 2), (6, 100, 6, 3), (7, 200, 15, 1)):
        E.mu.mem_write(IDX2 + b_ * 6, struct.pack('<%dH' % (3 * n_), *range(k0, k0 + 3 * n_))); E.w32(0x27CBA8 + sl_ * 12, b_)
    E.mu.mem_write(SH + 0x28, b'\0\0\0\0')
    for sl_, n_ in (((5, 2), (6, 3), (7, 1)) if with_wall else ((6, 3), (7, 1))): E.call(S['occ_cb'], ecx=SH, args=(sl_, 0, n_, DESC2))
    E.w32(S['g_occ_mm_l'], 0); E.call(S['OCC_occ_cull_early'])
    i6_ = struct.unpack('<9H', E.mem(IDX2 + 600, 18))
    return sum(1 for k in range(3) if i6_[3 * k] == i6_[3 * k + 1] == i6_[3 * k + 2]), st(63)
seq = [tc_frame(True), tc_frame(True), tc_frame(False)] + [tc_frame(True) for _ in range(6)]
print('  (slot 6 hidden tris, tests skipped) per frame: wall, wall, NO wall, wall x6:', seq)
check('frame 2 the visible one skipped, hidden ones re-tested (still hidden) (perf80: bytes kept from the earlier, TC-off frames)', seq[0][0] == 2 and seq[1][0] == 2 and seq[1][1] >= 1)
check('wall gone: the hidden triangles show the same frame (hidden ones are always re-tested)', seq[2][0] == 0)
check('wall back: culled again within 5 frames (visible ones re-tested after 2-5)', seq[3][0] < 2 and seq[-1][0] == 2)
E.w32(S['OCC_occ_tc_on'], 0); tc_frame(True)                 # (state as before: wall in the buffer)
# v2.11-perf83 objects visible recently are not re-tested (obj_wrap -> occ_obj_rect)
E.mu.mem_write(S['g_occ_on'], b'\2'); occ_lv0()   # (gov12 M0: the skips need no governor level any more)
DV = 0x80EB4F00; ovd = []
E.stubs[0x05B190] = ('objdraw', 1, lambda a: ovd.append(a[0]) or 0)
def vt_obj(x_):
    E.call(S['occ_pub']); E.call(S['occ_fhook']); cb(wall)
    E.mu.mem_write(DV + 0x50, F(x_, 0, 0, 1.0)); ovd.clear()
    v0_ = E.r32(S['OCC_occ_st'] + 280)
    E.mu.reg_write(UC_X86_REG_EBP, DV); E.call(S['obj_wrap'], args=(0x7777,))
    return (len(ovd), E.r32(S['OCC_occ_st'] + 280) - v0_)
vs_ = [vt_obj(7), vt_obj(7)] + [vt_obj(25) for _ in range(10)]
print('  object (drawn, test skipped) per frame: in front x2, then behind the wall x10:', vs_)
check('visible object: next frame not re-tested; moved behind the wall: culled within 8 frames, then tested every frame',
      vs_[0] == (1, 0) and vs_[1] == (1, 1) and vs_[-1] == (0, 0) and vs_[-2] == (0, 0) and sum(1 for v_ in vs_[2:] if v_[0]) <= 8)
def vt_set(v_):                                     # gov12 M0: occ_vt_on is the skip's test-only override (pre-M0 builds
    E.w32(S['OCC_occ_vt_on'], v_); E.w32(S['OCC_occ_vt_force'], v_)   # re-derived it per window from occ_vt_force)
vt_set(0); vs2 = [vt_obj(7), vt_obj(7)]
vt_set(1); vs4 = [vt_obj(7), vt_obj(7)]
print('  override 0 (re-test every frame):', vs2, ' default (skip on):', vs4)
check('gov12 M0: visible-recently skip unconditional (default on); occ_vt_on 0 re-tests every frame (test-only override)', vs2 == [(1, 0), (1, 0)] and vs4[1] == (1, 1))
E.w32(S['OCC_occ_vt_on'], 0); E.call(S['occ_pub']); E.call(S['occ_fhook']); vt_wr = E.r32(S['OCC_occ_vt_on']); cb(wall); vt_set(1)
check('gov12 M0: occ_fhook no longer writes occ_vt_on (no governor level, no occ_vt_force); occ_vt_force reads 1', vt_wr == 0 and E.r32(S['OCC_occ_vt_force']) == 1)
del E.stubs[0x05B190]
b = E.mem(0x5A98E, 5); check('CALL @5a98e -> shd_pre', b[0] == 0xE8 and 0x5A98E + 5 + struct.unpack('<i', b[1:])[0] == S['shd_pre'])
sp6 = []
E.stubs[0x06A910] = ('shdbegin', 4, lambda a: sp6.append(a) or 1)
ENT = 0x80EB8000
def shent(c_):
    E.mu.mem_write(ENT + 0x10, F(0, 1, 0, 0, 0, 1, 1, 0, 0) + F(*c_))   # u, v, w (down the x axis), centre
for c_, want in (((25, 0, 0), 0), ((7, 0, 0), 1)):
    shent(c_); sp6.clear()
    E.call(S['shd_pre'], eax=ENT + 0xC, args=(0x1234, 0, struct.unpack('<I', F(0.5))[0], ENT + 0x40))
    r_ = E.mu.reg_read(UC_X86_REG_EAX)
    check('shadow entry at x=%g: %s' % (c_[0], 'caster + receivers skipped (0x6A910 not run, returns 0)' if not want else 'set up as stock'),
          len(sp6) == want and (r_ & 0xff) == want and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
# gov9 shadow LOD (GL_SHD = gov_lv[6]): runs with the culler off too; LOD skips are not counted as occlusion
ov0 = E.r32(S['OCC_occ_valid']); E.w32(S['OCC_occ_valid'], 0)
def shd_run(x_, lv_):
    E.w32(S['OCC_gov_shd_lv'] if 'OCC_gov_shd_lv' in S else GL + 24, lv_); shent((x_, 0, 0)); sp6.clear(); n0 = E.r32(OST('shdlod')); o0 = E.r32(OST('shdocc'))
    E.call(S['shd_pre'], eax=ENT + 0xC, args=(0x1234, 0, struct.unpack('<I', F(0.5))[0], ENT + 0x40))
    return (len(sp6), E.r32(OST('shdlod')) - n0, E.r32(OST('shdocc')) - o0, E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
r_ = [shd_run(7, 0), shd_run(7, 4), shd_run(7, 1), shd_run(300, 1), shd_run(300, 0)]
print('  shadow LOD (drawn, lod skips, occl skips, stack ok): lv0 near, lv4 near, lv1 near, lv1 far, lv0 far:', r_)
check('gov9 shadow LOD: culler off + level 0 -> stock; level 4 -> every shadow skipped; level 1 -> the far small one only (counted as LOD, not occlusion)',
      r_ == [(1, 0, 0, True), (0, 1, 0, True), (1, 0, 0, True), (0, 1, 0, True), (1, 0, 0, True)])
E.w32(GL + 24, 0); E.w32(S['OCC_occ_valid'], ov0)
del E.stubs[0x06A910]
E.stubs[0x07A2F0] = ('bsp1draw', 4, lambda a: 0)
E.call(S['occ_fhook']); before = E.mem(IDX2 + 600, 12); cb(wall)
# v2.11-perf45 objects front to back (per collection group)
OT = 0x80EB9000; TB = 0x80EB9100; DT = 0x80EBA000
E.w32(0x2FC6AC, OT); E.w32(OT + 0x34, TB)
dists = [30, 5, 18, 40, 9, 12]                     # group 1: first 3, group 2: last 3
for i_, x_ in enumerate(dists):
    E.w32(TB + 8 + i_ * 12, DT + i_ * 0x100); E.mu.mem_write(DT + i_ * 0x100 + 0x50, F(x_, 0, 0, 1.0))
def build_list(a):
    for i_ in range(6): E.w32(0x2D1FDC + 4 * i_, 0xE0000000 | i_)
    E.mu.mem_write(0x2D1FD8, struct.pack('<h', 6)); E.w32(S['g_obj_n1'], 3)
    return 0
E.stubs[0x05A7B0] = ('collect_objs', 0, build_list)
b = E.mem(0x5B775, 5); check('CALL @5b775 -> obj_sortw', b[0] == 0xE8 and 0x5B775 + 5 + struct.unpack('<i', b[1:])[0] == S['obj_sortw'])
b = E.mem(0x5A824, 5); check('CALL @5a824 -> obj_grp', b[0] == 0xE8 and 0x5A824 + 5 + struct.unpack('<i', b[1:])[0] == S['obj_grp'])
E.mu.mem_write(S['g_occ_on'], b'\2'); E.call(S['obj_sortw'])
order = [E.r32(0x2D1FDC + 4 * i_) & 0xFFFF for i_ in range(6)]
print('  render list after sort (object indices):', order)
check('render list sorted front to back within each group (5, 30, 18 | 40, 9, 12 -> 1 2 0 | 4 5 3)', order == [1, 2, 0, 4, 5, 3])
E.mu.mem_write(S['g_occ_on'], b'\0'); E.call(S['obj_sortw'])
check('BACK+R3 mode 0: stock order', [E.r32(0x2D1FDC + 4 * i_) & 0xFFFF for i_ in range(6)] == [0, 1, 2, 3, 4, 5])
E.mu.mem_write(S['g_occ_on'], b'\2'); del E.stubs[0x05A7B0]
E.mu.mem_write(0x2D1FD8, b'\0\0')
# v2.11-perf46 transparent entries: measure / BACK+L3 skip experiment
b = E.mem(0x5E32E, 5); check('CALL @5e32e -> fx_wrap', b[0] == 0xE8 and 0x5E32E + 5 + struct.unpack('<i', b[1:])[0] == S['fx_wrap'])
fxd = []
E.stubs[0x066510] = ('trdraw', 0, lambda a: fxd.append((E.mu.reg_read(UC_X86_REG_ECX), E.mu.reg_read(UC_X86_REG_EDX) & 0xff)) or 0)
FE = 0x80EBB000
k0 = [E.r32(S['OCC_occ_st'] + o) for o in (88, 92, 96)]
E.w32(0x2E34B8, 0)                                    # (no transparent list: no exact spheres)
for c_, exp_, want in (((25, 0, 0), 0, 1), ((25, 0, 0), 2, 0), ((7, 0, 0), 2, 1), ((25, 0, 0), 1, 1)):
    E.mu.mem_write(FE, bytes(0xA0)); E.mu.mem_write(FE + 0x74, F(*c_)); E.mu.mem_write(S['g_fx_exp'], bytes([exp_])); fxd.clear()
    E.call(S['fx_wrap'], ecx=FE, edx=0x1200)
    check('transparent entry at x=%g, experiment %d: %s' % (c_[0], exp_, 'drawn (ECX, DL intact)' if want else 'skipped'),
          (fxd == [(FE, 0)]) if want else (fxd == []))
k1 = [E.r32(S['OCC_occ_st'] + o) for o in (88, 92, 96)]
check('FX counters: 4 entries, 3 with the point hidden, 4 callback (no shader) entries', [k1[i] - k0[i] for i in range(3)] == [4, 3, 4])
E.mu.mem_write(S['g_fx_exp'], b'\1'); del E.stubs[0x066510]
# v2.11-perf47 per-part culling
for site, want in ((0xA2963, 'mdl_ctx'), (0xA25EF, 'part_wrap')):
    b = E.mem(site, 5); check('CALL @%x -> %s' % (site, want), b[0] == 0xE8 and site + 5 + struct.unpack('<i', b[1:])[0] == S[want])
pd = []
E.stubs[0x070110] = ('partdraw', 7, lambda a: pd.append(a[2]) or 0)
MATS = 0x80E40000; CTX = 0x80E41000; PART = 0x80E42000; VPH = 0x00E43000
def mats(x):
    E.mu.mem_write(MATS, F(1, 1, 0, 0, 0, 1, 0, 0, 0, 1, x, 0, 0) + F(1, 1, 0, 0, 0, 1, 0, 0, 0, 1, x, 0, 1))
def part(nodes=(0, 3), vtype=5, ptr=PART):
    vs = b''
    for k, (px, py, pz) in enumerate(((-0.3, -0.3, 0), (0.3, 0.3, 0), (0, 0.3, 0.3), (0, -0.3, -0.3))):
        vs += F(px, py, pz) + bytes(16) + bytes([nodes[k % 2], 0xFD]) + struct.pack('<h', 32767)   # (real data: node1 -3 = none)
    E.mu.mem_write(0x80000000 | VPH, vs)
    E.mu.mem_write(ptr, bytes(0x68)); E.w32(ptr + 0x54, vtype); E.w32(ptr + 0x58, 4); E.w32(ptr + 0x60, 0x024E5880)   # (file offset: never read)
    E.w32(ptr + 0x64, ptr + 0x80); E.w32(ptr + 0x84, VPH)                           # D3D VB header, Data = phys
E.w32(CTX, MATS); E.mu.mem_write(CTX + 4, struct.pack('<h', 2)); E.mu.mem_write(CTX + 0xAC, F(25, 0, 0.5, 2.0))
E.w32(S['g_mdl_ctx'], CTX); E.mu.mem_write(S['g_occ_on'], b'\2')
def pdraw(inobj=1):
    pd.clear(); E.mu.mem_write(S['g_in_obj'], bytes([inobj]))
    E.call(S['part_wrap'], args=(0x111, 1, PART + 0x44, 0xffffffff, 0, PART + 0x54, 0xffffffff))
    E.mu.mem_write(S['g_in_obj'], b'\0'); return E.mu.reg_read(UC_X86_REG_ESP)
k0 = [E.r32(S['OCC_occ_st'] + o) for o in (100, 104, 108)]
mats(25); part(); sp_ = pdraw()
check('model part (2 nodes) behind the wall: not drawn, ret 0x1C', pd == [] and sp_ == 0x50F000)
sp_ = pdraw(0); check('outside render_objects (shadow caster, sky, first person): always drawn', pd == [PART + 0x44])
mats(7); E.mu.mem_write(CTX + 0xAC, F(7, 0, 0.5, 2.0)); part(ptr=PART); sp_ = pdraw()
check('same part in front of the wall: drawn', pd == [PART + 0x44] and sp_ == 0x50F000)
mats(25); E.mu.mem_write(CTX + 0xAC, F(25, 0, 0.5, 2.0))
part(nodes=(0, 4), ptr=PART + 0x100)
pd.clear(); E.mu.mem_write(S['g_in_obj'], b'\1')
E.call(S['part_wrap'], args=(0x111, 1, PART + 0x144, 0xffffffff, 0, PART + 0x154, 0xffffffff)); E.mu.mem_write(S['g_in_obj'], b'\0')
check('vertex node index not a multiple of 3 (unknown layout): never culled', pd == [PART + 0x144])
part(ptr=PART + 0x200); E.mu.mem_write(CTX + 0xAC, F(-25, 0, 0, 1.0))
pd.clear(); E.mu.mem_write(S['g_in_obj'], b'\1')
E.call(S['part_wrap'], args=(0x111, 1, PART + 0x244, 0xffffffff, 0, PART + 0x254, 0xffffffff)); E.mu.mem_write(S['g_in_obj'], b'\0')
check('part world sphere not inside the object sphere (wrong matrices?): never culled', pd == [PART + 0x244])
k1 = [E.r32(S['OCC_occ_st'] + o) for o in (100, 104, 108)]
print('  parts tested/culled/bad:', [k1[i] - k0[i] for i in range(3)])
check('PARTS counters: 4 tested, 1 culled, 2 without usable bounds', [k1[i] - k0[i] for i in range(3)] == [4, 1, 2])
del E.stubs[0x070110]
# v2.11-perf52 scenery occluders (cached world triangles of drawn scenery, next frames)
SD = 0x80E44000; SP = 0x80E45000; SIB = 0x80E46000; SVB = 0x80E47000; SVD = 0x00E48000; SSH = 0x80E49000; SCX = 0x80E4A000; SM = 0x80E4B000
def sc_setup(xw, typ=6, alpha=False):
    E.mu.mem_write(SD, bytes(0x100)); E.mu.mem_write(SD + 0x50, F(xw, 0, 0, 30.0)); E.mu.mem_write(SD + 0x64, bytes([typ]))
    quad = [(xw, 30, 30), (xw, -30, 30), (xw, -30, -30), (xw, 30, -30)]
    E.mu.mem_write(0x80000000 | SVD, b''.join(F(*q_) + struct.pack('<I', 0x401) + bytes(12) + bytes([0, 0xFD]) + struct.pack('<h', 32767) for q_ in quad))   # (v2.11-perf70: normal -x, towards the camera)
    E.mu.mem_write(SP, bytes(0x68)); E.mu.mem_write(SP + 0x44, struct.pack('<h', 0)); E.w32(SP + 0x48, 2); E.w32(SP + 0x50, SIB)
    E.w32(SP + 0x54, 5); E.w32(SP + 0x58, 4); E.w32(SP + 0x64, SVB); E.w32(SVB + 4, SVD)
    E.w32(SIB + 4, SIB + 0x10); E.mu.mem_write(SIB + 0x10, struct.pack('<6H', 0, 1, 2, 0, 2, 3))
    E.mu.mem_write(SSH, bytes(0x40)); E.mu.mem_write(SSH + 0x24, struct.pack('<h', 4)); E.mu.mem_write(SSH + 0x28, bytes([0x0 if alpha else 0x4]))
    E.mu.mem_write(SM, F(1, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)); E.w32(SCX, SM); E.mu.mem_write(SCX + 4, struct.pack('<h', 1))
    E.mu.mem_write(SCX + 0xAC, F(xw, 0, 0, 30.0))
def sc_frame(draw=True):
    if draw:
        E.call(S['OCC_occ_scen_begin'], args=(SD,)); E.call(S['OCC_occ_scen_part'], args=(SCX, SP, SSH)); E.call(S['OCC_occ_scen_end'])
    E.call(S['occ_pub'])
def sc_hidden_after():
    E.call(S['occ_fhook'])                                 # no BSP occluders this window
    D_t = 0x80EB4E00; E.mu.mem_write(D_t + 0x50, F(25, 0, 0, 1.0)); od.clear()
    E.stubs[0x05B190] = ('objdraw', 1, lambda a: od.append(a[0]) or 0)
    E.mu.reg_write(UC_X86_REG_EBP, D_t); E.call(S['obj_wrap'], args=(0x9999,))
    return od == []
E.mu.mem_write(S['g_occ_on'], b'\2')
sc_setup(10)
sc_frame(); sc_frame()                                     # frame 1: signature, frame 2: build
b0 = E.r32(S['OCC_occ_last'] + 128)
h1 = sc_hidden_after()
n1 = E.r32(S['OCC_occ_st'] + 120)
print('  scenery: built', b0, 'occluders used', n1)
check('v2.11-perf52 drawn scenery rock (cached on frame 2) hides an object behind it on the next frame', b0 == 1 and n1 == 1 and h1)
# v2.11-perf77 indexed scenery cache: a 30 x 30 vertex grid (1682 triangles sharing vertices) as one object
GIB = 0x80F40000; GVD = 0x00F48000; GN = 30
def sc_grid(nrm):
    vs = [(10.0, -30 + 60.0 * j / (GN - 1), -30 + 60.0 * i / (GN - 1)) for i in range(GN) for j in range(GN)]
    E.mu.mem_write(0x80000000 | GVD, b''.join(F(*q_) + struct.pack('<I', nrm) + bytes(12) + bytes([0, 0xFD]) + struct.pack('<h', 32767) for q_ in vs))
    ix = []
    for i in range(GN - 1):
        for j in range(GN - 1):
            v_ = i * GN + j; ix += [v_, v_ + 1, v_ + GN + 1, v_, v_ + GN + 1, v_ + GN]
    E.mu.mem_write(GIB + 0x10, struct.pack('<%dH' % len(ix), *ix)); E.w32(GIB + 4, GIB + 0x10)
    E.w32(SP + 0x48, len(ix) // 3); E.w32(SP + 0x50, GIB); E.w32(SP + 0x58, GN * GN); E.w32(SVB + 4, GVD)
    return len(ix) // 3
def sc_entry():
    for i in range(64):
        e_ = struct.unpack('<13I', E.mem(S['OCC_sc'] + 52 * i, 52))
        if e_[0] == SD: return e_
for nrm, facing in ((0x401, True), (0x3FF, False)):
    E.call(S['occ_pub']); E.call(S['occ_pub'])
    sc_setup(10); ntg = sc_grid(nrm); E.mu.mem_write(SD + 0x5C, F(30.5 if facing else 31.0))   # (new sphere: new entry)
    sc_frame(); sc_frame()
    e_ = sc_entry()
    ic = [0]
    def _c(uc, a_, sz, u): ic[0] += 1
    bf0 = E.r32(S['OCC_occ_bf_skip'])
    E.stubs_save = None
    hh = uc_native.counter(E.mu, S['OCC_occ_scen_raster'], S['OCC_occ_scen_raster'] + 0x2000)   # task 046: counted in C
    hid = sc_hidden_after()
    ic[0] += hh.n; hh.remove()
    bfs_ = E.r32(S['OCC_occ_bf_skip']) - bf0
    print('  grid %s: cached %d tris / %d vertices; back faces skipped %d; hides the object %s' % ('facing' if facing else 'turned away', e_[10] if e_ else -1, e_[12] if e_ else -1, bfs_, hid))
    if facing:
        print('  BENCH scenery raster instructions (grid, 1682 tris, 900 shared vertices): %d' % ic[0])
        check('indexed cache: each shared vertex stored once (900), all 1682 tris; occludes', e_ and e_[10] == ntg and e_[12] == GN * GN and hid and bfs_ == 0)
    else:
        check('grid facing away (normals +x): every triangle a back face, no occlusion', bfs_ == ntg and not hid)
sc_setup(10); E.w32(SP + 0x48, 2); E.w32(SP + 0x50, SIB); E.w32(SP + 0x58, 4); E.w32(SVB + 4, SVD)
vt_set(0); sc_setup(10); sc_frame(); sc_frame()           # (skip off: the object was just seen visible by the test above)
check('gov12 M0: scenery occluders always rasterized (no governor level-2 shed any more)', sc_hidden_after()); vt_set(1)
sc_setup(60); E.mu.mem_write(SD + 0x5C, F(0.6)); E.mu.mem_write(SCX + 0xAC, F(60, 0, 0, 0.6)); sc_frame(); sc_frame()
sm0 = E.r32(S['OCC_occ_st'] + 272); E.call(S['occ_fhook']); E.call(S['OCC_occ_scen_raster'])
check('v2.11-perf81 scenery < 4 texels radius on screen: not rasterized (counted)', E.r32(S['OCC_occ_st'] + 272) > sm0)
sc_setup(10); E.w32(SP + 0x48, 2); E.w32(SP + 0x50, SIB); E.w32(SP + 0x58, 4); E.w32(SVB + 4, SVD)
E.call(S['occ_pub']); E.call(S['occ_pub'])                 # not drawn for a frame
check('scenery not drawn last frame: not an occluder', not sc_hidden_after())
sc_setup(10, typ=1); sc_frame(); sc_frame(); sc_frame(False)
check('vehicle (type 1): never an occluder', not sc_hidden_after())
sc_setup(10, alpha=True); E.mu.mem_write(SD + 0x60, b'\1'); sc_frame(); sc_frame(); sc_frame()
check('alpha-tested scenery (foliage): never an occluder', E.r32(S['OCC_occ_last'] + 120) == 0)
# v2.11-perf53: alpha-tested flag clear (as every b30 rock) -> the DXT1 base map decides
TAGS = 0x80E4C000; BT = 0x80E4D000; BEL = 0x80E4E000; TEX = 0x80E4F000; PIX = 0x00E4F100
def sc_dxt(transparent, sh_addr):
    E.w32(0x39CE24, TAGS); E.w32(TAGS + 7 * 0x20 + 0x14, BT); E.w32(BT + 0x60, 1); E.w32(BT + 0x64, BEL)
    NMP = 0x80E4C800; E.mu.mem_write(NMP, (b'vehicles\\pelican\\bitmaps\\pelican_bay' if transparent else b'scenery\\rocks\\bitmaps\\boulder') + b'\0')
    E.w32(TAGS + 7 * 0x20 + 0x10, NMP)
    E.mu.mem_write(BEL, bytes(0x30)); E.mu.mem_write(BEL + 4, struct.pack('<HH', 8, 8)); E.mu.mem_write(BEL + 0xC, struct.pack('<H', 14))
    E.w32(BEL + 0x28, TEX); E.w32(TEX + 4, PIX)
    blk = struct.pack('<HHI', 0xF000, 0x0F00, 0)                      # c0 > c1: opaque block
    tb = struct.pack('<HHI', 0x0F00, 0xF000, 0xC0000000)              # c0 <= c1 with index 3: transparent
    E.mu.mem_write(0x80000000 | PIX, blk * 3 + (tb if transparent else blk))
    E.mu.mem_write(sh_addr, bytes(0x100)); E.mu.mem_write(sh_addr + 0x24, struct.pack('<h', 4)); E.w32(sh_addr + 0xB0, 7)
for transp, want in ((False, 1), (True, 0)):
    SSH2 = 0x80E49200 + (0x100 if transp else 0)
    sc_setup(10); sc_dxt(transp, SSH2)
    E.call(S['occ_pub'])
    for _ in range(2):
        E.call(S['OCC_occ_scen_begin'], args=(SD,)); E.call(S['OCC_occ_scen_part'], args=(SCX, SP, SSH2)); E.call(S['OCC_occ_scen_end']); E.call(S['occ_pub'])
    E.call(S['occ_fhook'])
    got = E.r32(S['OCC_occ_st'] + 120)
    check('v2.11-perf56 alpha-test flag clear, DXT1 base map %s: %s' % ('pelican_bay (keyed texels in the retail maps)' if transp else 'boulder', 'not an occluder' if not want else 'occluder'), got == want)
E.call(S['occ_fhook']); before = E.mem(IDX2 + 600, 12); cb(wall)
# v2.11-perf61 transparent model parts: sphere stored at queue time (0x6EFC0 @0xA2509), culled at draw
b = E.mem(0xA2509, 5); check('CALL @a2509 -> fx_sub', b[0] == 0xE8 and 0xA2509 + 5 + struct.unpack('<i', b[1:])[0] == S['fx_sub'])
TRB = 0x80E60000; E.w32(0x2E34B8, TRB)
q6 = []
def q6f(a):
    q6.append((list(a), E.mu.reg_read(UC_X86_REG_EAX))); return TRB + 3 * 0xA0
E.stubs[0x06EFC0] = ('queue', 8, q6f)
fxd = []
E.stubs[0x066510] = ('trdraw', 0, lambda a: fxd.append(E.mu.reg_read(UC_X86_REG_ECX)) or 0)
for x_, want in ((25, 0), (7, 1)):
    mats(x_); E.mu.mem_write(CTX + 0xAC, F(x_, 0, 0.5, 2.0)); part(ptr=PART + 0x300)
    E.w32(S['g_mdl_ctx'], CTX); E.mu.mem_write(S['g_in_obj'], b'\1'); q6.clear()
    E.call(S['fx_sub'], eax=0x5555, args=(1, 2, PART + 0x344, 0xffffffff, 4, PART + 0x354, 0xffffffff, 0x80E70000))
    E.mu.mem_write(S['g_in_obj'], b'\0'); sp_ = E.mu.reg_read(UC_X86_REG_ESP)
    ent = TRB + 3 * 0xA0; E.mu.mem_write(ent, bytes(0xA0)); E.mu.mem_write(ent + 0x74, F(x_, 0, 0)); fxd.clear()
    E.call(S['fx_wrap'], ecx=ent, edx=0)
    check('transparent model part at x=%d: queued with all 8 args + EAX (ret 0x20), %s' % (x_, 'drawn' if want else 'culled at TR draw'),
          q6 and q6[0][0][2] == PART + 0x344 and q6[0][1] == 0x5555 and sp_ == 0x50F000 and (fxd == [ent]) == bool(want))
mats(25); E.mu.mem_write(CTX + 0xAC, F(25, 0, 0.5, 2.0)); E.mu.mem_write(S['g_in_obj'], b'\1')
E.call(S['fx_sub'], eax=0, args=(1, 2, PART + 0x344, 0xffffffff, 4, PART + 0x354, 0xffffffff, 0)); E.mu.mem_write(S['g_in_obj'], b'\0')
E.call(S['occ_pub']); E.call(S['occ_fhook']); cb(wall); fxd.clear()          # next frame: same slot, a water / projectile entry
ent = TRB + 3 * 0xA0; E.mu.mem_write(ent, bytes(0xA0)); E.mu.mem_write(ent + 0x74, F(7, 0, 0)); E.call(S['fx_wrap'], ecx=ent, edx=0)
check('v2.11-perf62 next frame, other entry in the same slot (no sphere stored): drawn (perf61 reused the old sphere)', fxd == [ent])
E.mu.mem_write(S['g_fx_exp'], b'\0'); fxd.clear(); mats(25); E.mu.mem_write(CTX + 0xAC, F(25, 0, 0.5, 2.0))
E.mu.mem_write(S['g_in_obj'], b'\1'); E.call(S['fx_sub'], eax=0, args=(1, 2, PART + 0x344, 0xffffffff, 4, PART + 0x354, 0xffffffff, 0)); E.mu.mem_write(S['g_in_obj'], b'\0')
E.call(S['fx_wrap'], ecx=TRB + 3 * 0xA0, edx=0)
check('BACK+L3 mode 0: transparent culling off', fxd == [TRB + 3 * 0xA0])
E.mu.mem_write(S['g_fx_exp'], b'\1'); E.w32(0x2E34B8, 0); del E.stubs[0x06EFC0], E.stubs[0x066510]
# v2.11-perf61 near-plane clip of occluders: a floor quad from under the camera out to x = 30 covers the bottom
E.call(S['occ_fhook'])
fl_ = [((-2, 8, -1), (-2, -8, -1), (30, -8, -1)), ((-2, 8, -1), (30, -8, -1), (30, 8, -1))]
cb(fl_)
zq = struct.unpack('<%dH' % (256 * 144), E.mem(ZB, 256 * 144 * 2))
bot = sum(1 for x in range(256) if zq[143 * 256 + x]); print('  floor crossing the near plane: bottom row texels written', bot, 'of 256')
check('occluder crossing the near plane clipped and rasterized (bottom of the view covered)', bot > 200)
E.call(S['occ_fhook']); cb(wall)
# v2.11-perf63 A3 colour clear moved after the occluder pass: only the bands with no opaque occluder
clrs = []
E.stubs[0x1830A0] = ('Clear', 6, lambda a: clrs.append((a[0], [struct.unpack('<4i', E.mem(a[1] + 16 * i, 16)) for i in range(a[0])] if a[0] else None, a[2], a[3])) or 0)
DEV = 0x18F800; E.w32(0x192390, DEV); E.mu.mem_write(DEV + 0xB00, struct.pack('<4I', 0, 0, 1280, 720))
# 131d: Clear's bound attachments and scale must be valid, as on a live D3D device.
for off, data, fmt in ((0x2150, 0x03000000, 0x11212), (0x2168, 0x03400000, 0x11212), (0x219C, 0x04000000, 0x12E2A)):
    E.mu.mem_write(DEV + off, struct.pack('<6I', 0x50001, data, 0, fmt, 0x4F2CF4FF, 0))
E.w32(DEV + 0x40C, DEV + 0x2150); E.w32(DEV + 0x410, DEV + 0x219C)
E.w32(DEV + 0x500, 0x3F800000); E.w32(DEV + 0x504, 0x3F800000); E.w32(0x18F598, 0)
E.call(S['occ_fhook'])
cb([((10, 30, 30), (10, 0, 30), (10, 0, -30)), ((10, 30, 30), (10, 0, -30), (10, 30, -30))])   # left half covered
E.mu.mem_write(S['g_clr_pend'], b'\1'); E.w32(S['g_clr_color'], 0xFF102030); E.call(S['clr_fix'])
ok_c = len(clrs) == 1 and clrs[0][0] >= 1 and clrs[0][2] == 0xF0 and clrs[0][3] == 0xFF102030 and min(r[0] for r in clrs[0][1]) >= 600
check('A3: colour cleared only over the screen with no opaque occluder (open half), with the game\'s clear colour', ok_c)
clrs.clear(); E.call(S['occ_fhook']); cb(wall); E.mu.mem_write(S['g_clr_pend'], b'\1'); E.call(S['clr_fix'])
check('A3: view fully covered: no colour clear at all', clrs == [])
clrs.clear(); E.w32(S['OCC_occ_valid'], 0); E.mu.mem_write(S['g_clr_pend'], b'\1'); E.call(S['clr_fix'])
check('A3: no occluder buffer this window: the full colour clear', len(clrs) == 1 and clrs[0][:3] == (1, [(0, 0, 1280, 720)], 0xF0))
del E.stubs[0x1830A0]
# v2.11-perf63 decals: hidden / stacked
E.call(S['occ_fhook']); cb([((10, 30, 30), (10, 0, 30), (10, 0, -30)), ((10, 30, 30), (10, 0, -30), (10, 30, -30))])
DVB = 0x00450000; DVD = 0x00E81000; DEC = 0x80E82000      # v2.11-perf64: the decal VB object is in the title heap (low; task 019: 0x450000, above every cave -- 0x3F0000 is inside the telem cave since OCC_OFF moved)
E.w32(0x2E3588, DVB); E.w32(DVB + 4, DVD)
def dquad(i, c_, s_=0.5):
    x_, y_, z_ = c_
    E.mu.mem_write((0x80000000 | DVD) + 64 * i, b''.join(F(x_, y_ + dy, z_ + dz, 0) for dy, dz in ((-s_, -s_), (s_, -s_), (s_, s_), (-s_, s_))))
dd = []
E.stubs[0x184230] = ('DrawVerts', 3, lambda a: dd.append(a[1]) or 0)
E.mu.mem_write(DEC, bytes(0x38)); E.w32(DEC + 0x2C, 0xE1110001)
dquad(0, (20, 5, 0)); dquad(1, (20, -5, 0))
E.mu.mem_write(S['g_popts_on'], b'\1'); E.w32(0x2FEB84, 0x1234)
for i in range(2): E.mu.reg_write(UC_X86_REG_ESI, DEC); E.call(S['dec_wrap'], args=(8, 4 * i, 4))
check('decal behind the wall not drawn, the one in the open drawn (ret 12)', dd == [4] and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
dd.clear()
for i in range(10): dquad(2 + i, (20, -5 + 0.01 * i, 0))
for i in range(10): E.mu.reg_write(UC_X86_REG_ESI, DEC); E.call(S['dec_wrap'], args=(8, 4 * (2 + i), 4))
print('  10 blood decals on one spot: drawn', len(dd))
check('stacked decals (same tag, same spot): 2 layers max per spot (v2.11-perf65)', len(dd) == 1)
# v2.11-perf65: the layer limit is a PERF OPT: works with occlusion culling off; off with PERF OPTS off
oo = E.mem(S['g_occ_on'], 1); E.mu.mem_write(S['g_occ_on'], b'\0'); E.w32(0x2FEB84, 0x1235); dd.clear()
for i in range(12): E.mu.reg_write(UC_X86_REG_ESI, DEC); E.call(S['dec_wrap'], args=(8, 4 * i, 4))
r1 = len(dd)
E.mu.mem_write(S['g_popts_on'], b'\0'); E.w32(0x2FEB84, 0x1236); dd.clear()
for i in range(12): E.mu.reg_write(UC_X86_REG_ESI, DEC); E.call(S['dec_wrap'], args=(8, 4 * i, 4))
r2 = len(dd)
E.mu.mem_write(S['g_occ_on'], oo); E.mu.mem_write(S['g_popts_on'], b'\1')
print('  occlusion off, PERF OPTS on: drawn', r1, 'of 12 (hidden one drawn, stack limited); PERF OPTS off too:', r2)
check('decal layer limit independent of the culler, off with ADAPTIVE QUALITY off', r1 == 3 and r2 == 12)
# gov3 decal LOD (GL_DEC): 1 x 1 quad (size 1) at distance d from the camera
oo = E.mem(S['g_occ_on'], 1); E.mu.mem_write(S['g_occ_on'], b'\0'); E.mu.mem_write(S['g_popts_on'], b'\1')
cam0 = E.mem(0x2FC6C8, 12); E.mu.mem_write(0x2FC6C8, F(0, 0, 0))
def dlod(lv, dist):
    E.w32(S['OCC_gov_lv'] + 16, lv); E.w32(0x2FEB84, 0x2000 + lv * 1000 + int(dist)); dd.clear()
    dquad(40, (dist, 0, 0)); E.mu.reg_write(UC_X86_REG_ESI, DEC); E.call(S['dec_wrap'], args=(8, 160, 4))
    return len(dd)
res = [(lv, d_, dlod(lv, d_)) for lv, d_ in ((0, 400), (1, 100), (1, 400), (4, 20), (4, 40))]
print('  decal LOD (level, distance, drawn):', res)
check('gov3 decal LOD: level 0 draws all; level 1 skips a 1-unit decal at 400 (size/dist < 0.004) not at 100; level 4 at 40 not 20',
      [r[2] for r in res] == [1, 1, 0, 1, 0])
E.w32(S['OCC_gov_lv'] + 16, 0); E.mu.mem_write(0x2FC6C8, cam0); E.mu.mem_write(S['g_occ_on'], oo)
del E.stubs[0x184230]
# v2.11-perf65 particles: one wall (y 0 .. 30) for site 0 below. task 147e: the 7 other 0x59550 sites (perf65/66 measure-only
# after-the-call sprite test: occ_ptl_snap / occ_ptl_post, never culled - occ_ptl_cullmask was 0 in every build) are stock again
E.call(S['occ_fhook']); cb([((10, 30, 30), (10, 0, 30), (10, 0, -30)), ((10, 30, 30), (10, 0, -30), (10, 30, -30))])
PB = 0x80E8C000
E.mu.mem_write(0x2FEBF4, F(1, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0))     # v2.11-perf67 view matrix (identity: view = world; as before 147e)
_ps7 = (0x10C2A8, 0x110A97, 0x110C16, 0x059BD8, 0x059C72, 0x09B9DD, 0x099A11)
_ps7_ok = [E.mem(a_, 1)[0] == 0xE8 and a_ + 5 + struct.unpack('<i', E.mem(a_ + 1, 4))[0] == 0x059550 for a_ in _ps7]
check('147e: particle sites 1-7 call 0x59550 stock (no measure-only wrapper, no snap / post symbols)', all(_ps7_ok) and not any(n_ in S for n_ in ('ptl_wrap', 'OCC_occ_ptl_post', 'OCC_occ_ptl_snap', 'OCC_occ_ptl_cullmask')))
# v2.11-perf67 site 0 (particles_render): world sphere tested before the call, hidden -> not called
PPOS = 0x80E8E000; pc0 = []
E.stubs[0x059550] = ('ptl_add', 9, lambda a: pc0.append(1) or 0)
def call_s0(pos, size):
    E.mu.mem_write(PPOS, F(*pos))
    args_ = (PB, 0, PPOS, 0, 0, struct.unpack('<I', F(size))[0], 0, 0, 0)
    E.mu.mem_write(0x50F030, F(0.1))                                  # caller's radius local (caller esp 0x50F000 + 0x30)
    E.mu.mem_write(0x80E8F000, bytes(0x100)); E.mu.reg_write(UC_X86_REG_ESI, 0x80E8F000); E.mu.reg_write(UC_X86_REG_EBX, 0x80E8F080)   # datum / part tag
    E.call(S['ptl_s0'], args=args_)
    return E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000
bal = [call_s0((20, 5, 0), 0.3), call_s0((20, -5, 0), 0.3), call_s0((20, 0.3, 0), 0.6)]
print('  site 0: calls made', len(pc0), 'of 3 (one behind the wall, one in the open, one crossing the edge); stack balanced', bal)
check('particles_render sprite behind the wall not added (ret 36), visible + edge ones added', len(pc0) == 2 and all(bal))
del E.stubs[0x059550]
# (v2.11-perf63-72 first-person occluder tests removed with its code in perf86)
b_ = E.mem(0x5B785, 5); check('v2.11-perf73 CALL @5b785 is stock (0xD8C40), the FP occluder is gone (perf86)', b_[0] == 0xE8 and 0x5B785 + 5 + struct.unpack('<i', b_[1:])[0] == 0xD8C40 and 'OCC_occ_fp_part' not in S and 'g_in_fp' not in S)
E.call(S['occ_fhook']); cb(wall)
# lights
lt = []
E.stubs[0x0544D0] = ('lights', 4, lambda a: lt.append(a) or 0)
E.w32(0x2FCF60, 0)
lh0, lt0 = E.r32(OST('lhid')), E.r32(OST('ltest'))
for c_ in ((25, 0, 0), (7, 0, 0)):
    E.mu.mem_write(CEN, F(*c_)); E.mu.reg_write(UC_X86_REG_EBX, CEN)
    E.call(S['lsc_544d0'], args=(0, struct.unpack('<I', F(1.0))[0], 0, 0))
check('light sphere behind the wall: pass skipped; in front: drawn; stack ok', len(lt) == 1 and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
check('task 016 LGT hidden / tested counted in C (occ_st.lhid / ltest): 1 / 2 for the two lights; the asm counters are gone',
      (E.r32(OST('lhid')) - lh0, E.r32(OST('ltest')) - lt0) == (1, 2) and 'g_occ_lc' not in S and 'g_occ_lc_l' not in S)
check('task 016 RCV removed: the shadow receiver test C symbols stay gone', not any(k_ in S for k_ in ('g_occ_sc', 'g_occ_sc_l', 'OCC_occ_shdbox')))
# v2.11-perf39 partial occlusion: a new window, a wall over the left half of the view only
DEV = 0x80EC0000; E.w32(0x192390, DEV); E.mu.mem_write(DEV + 0xB00, struct.pack('<4I', 0, 0, 1280, 720))
E.call(S['occ_fhook'])
cb([((10, 30, 30), (10, 0, 30), (10, 0, -30)), ((10, 30, 30), (10, 0, -30), (10, 30, -30))])
sc = []
E.stubs[0x181D50] = ('SetScissors', 3, lambda a: sc.append((a[0], struct.unpack('<4i', E.mem(a[2], 16)) if a[0] else None)) or 0)
D_half = 0x80EB4000; E.mu.mem_write(D_half + 0x50, F(25, 0, 0, 2.0)); od.clear()
E.mu.mem_write(S['g_occ_on'], b'\2')
E.mu.reg_write(UC_X86_REG_EBP, D_half); E.call(S['obj_wrap'], args=(0x3333,))
print('  half-hidden object: scissors', sc)
ok_r = len(sc) == 2 and sc[0][0] == 1 and sc[1][0] == 0 and od == [0x3333]
if ok_r:
    x1, y1, x2, y2 = sc[0][1]
    ok_r = 600 <= x1 <= 650 and x2 > 660 and y1 < 340 and y2 > 380
check('object half behind a wall: drawn once inside a scissor around its visible half, then back to the viewport', ok_r and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
sc.clear(); od.clear(); E.mu.mem_write(S['g_occ_on'], b'\1')
E.mu.reg_write(UC_X86_REG_EBP, D_half); E.call(S['obj_wrap'], args=(0x4444,))
check('mode 1 (cull only): the same object drawn without a scissor', sc == [] and od == [0x4444])
D_full = 0x80EB4800; E.mu.mem_write(D_full + 0x50, F(25, -5, 0, 2.0)); sc.clear(); od.clear(); E.mu.mem_write(S['g_occ_on'], b'\2')
E.mu.reg_write(UC_X86_REG_EBP, D_full); E.call(S['obj_wrap'], args=(0x5555,))
check('object fully in the open half: no scissor', sc == [] and od == [0x5555])
D_hb = 0x80EB4C00; E.mu.mem_write(D_hb + 0x50, F(25, 5, 0, 2.0)); od.clear()
E.mu.reg_write(UC_X86_REG_EBP, D_hb); E.call(S['obj_wrap'], args=(0x6666,))
check('object fully behind the half wall: culled', od == [] and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
del E.stubs[0x181D50]
del E.stubs[0x05B190]                                  # (task 202: the 0x54430 receiver stub went with the shd_wrap check)
E.stubs[0x0544D0] = ('lights', 4, lambda a: seen.append((E.mem(S['g_lgt_cur'], 1)[0], list(sc))) or 0)
# end of frame: indices restored, counters published
E.call(S['occ_pub'])
print('  (end of frame: idx', E.mem(IDX2 + 600, 12) == before, 'ptocc', E.r32(S['OCC_occ_last'] + 36), 'log', E.r32(S['OCC_occ_log_n']), ')')
check('end of frame: degenerate triangles restored exactly, undo log empty', E.mem(IDX2 + 600, 12) == before and E.r32(S['OCC_occ_log_n']) == 0)
# random scenes: nothing visible culled
def ray_hit(o, d, tri):
    e1 = [tri[1][k] - tri[0][k] for k in range(3)]; e2 = [tri[2][k] - tri[0][k] for k in range(3)]
    p_ = [d[1] * e2[2] - d[2] * e2[1], d[2] * e2[0] - d[0] * e2[2], d[0] * e2[1] - d[1] * e2[0]]
    det = sum(e1[k] * p_[k] for k in range(3))
    if abs(det) < 1e-9: return None
    t_ = [o[k] - tri[0][k] for k in range(3)]
    u = sum(t_[k] * p_[k] for k in range(3)) / det
    if u < 0 or u > 1: return None
    q_ = [t_[1] * e1[2] - t_[2] * e1[1], t_[2] * e1[0] - t_[0] * e1[2], t_[0] * e1[1] - t_[1] * e1[0]]
    v = sum(d[k] * q_[k] for k in range(3)) / det
    if v < 0 or u + v > 1: return None
    return sum(e2[k] * q_[k] for k in range(3)) / det
rnd = random.Random(5); wrong = 0; hid_tot = 0; tests = 0
for sc_ in range(30):
    E.call(S['occ_fhook'])
    occl = []
    for k in range(6):
        cx, cy, cz = rnd.uniform(4, 15), rnd.uniform(-5, 5), rnd.uniform(-3, 3); w_ = rnd.uniform(0.5, 4)
        occl.append(((cx + rnd.uniform(-1, 1), cy - w_, cz - w_), (cx + rnd.uniform(-1, 1), cy + w_, cz - w_), (cx + rnd.uniform(-1, 1), cy, cz + w_)))
    tt = []
    for k in range(20):
        cx, cy, cz = rnd.uniform(6, 25), rnd.uniform(-4, 4), rnd.uniform(-3, 3); w_ = rnd.uniform(0.1, 1.5)
        tt.append(((cx, cy - w_, cz - w_), (cx + rnd.uniform(-.5, .5), cy + w_, cz), (cx, cy, cz + w_)))
    setup(occl + tt, slot=7, base=0)
    E.mu.mem_write(SH + 0x28, b'\0\0\0\0')
    E.call(S['occ_cb'], ecx=SH, args=(7, 0, 6, DESC2))           # occluders
    E.w32(0x27CBA8 + 8 * 12, 6)
    E.call(S['occ_cb'], ecx=SH, args=(8, 0, 20, DESC2))          # (rasterized too, as BSP1 would)
    bsp1([(7, 6), (8, 20)])
    E.call(S['occ_cull'])
    ix = struct.unpack('<%dH' % (26 * 3), E.mem(IDX2, 26 * 6))
    for k, tri in enumerate(tt):
        tests += 1
        t3 = ix[(6 + k) * 3:(6 + k) * 3 + 3]
        if not (t3[0] == t3[1] == t3[2]): continue
        hid_tot += 1
        others = occl + [t_ for m, t_ in enumerate(tt) if m != k]
        for a_ in range(12):
            for b_ in range(12 - a_):
                p_ = [tri[0][q] + (tri[1][q] - tri[0][q]) * a_ / 12 + (tri[2][q] - tri[0][q]) * b_ / 12 for q in range(3)]
                n_ = math.sqrt(sum(x_ * x_ for x_ in p_)); d_ = [x_ / n_ for x_ in p_]
                if abs(-p_[1] / p_[0]) > th or abs(p_[2] / p_[0]) > tv: continue
                if not any((lambda t_: t_ is not None and 0 < t_ < n_ - 1e-4)(ray_hit((0, 0, 0), d_, o_)) for o_ in others):
                    wrong += 1; break
            else: continue
            break
    E.call(S['occ_pub'])
print('  30 random scenes: %d test triangles, %d culled, %d of them actually visible' % (tests, hid_tot, wrong))
ok_r1 = wrong == 0
rnd = random.Random(11); wrong = 0; hid_tot = 0; tests = 0
for sc_ in range(40):
    E.call(S['occ_fhook'])
    occl = []
    for k in range(6):
        cx, cy, cz = rnd.uniform(4, 15), rnd.uniform(-5, 5), rnd.uniform(-3, 3); w_ = rnd.uniform(0.5, 4)
        occl.append(((cx + rnd.uniform(-1, 1), cy - w_, cz - w_), (cx + rnd.uniform(-1, 1), cy + w_, cz - w_), (cx + rnd.uniform(-1, 1), cy, cz + w_)))
    tt = []
    for k in range(20):
        cx, cy, cz = rnd.uniform(6, 25), rnd.uniform(-4, 4), rnd.uniform(-3, 3); L = rnd.uniform(1, 6); w_ = rnd.uniform(0.02, 0.3)
        dy, dz = rnd.uniform(-1, 1), rnd.uniform(-1, 1)
        tt.append(((cx, cy - L * dy, cz - L * dz), (cx + rnd.uniform(-.5, .5), cy + L * dy, cz + L * dz), (cx, cy + w_, cz - w_)))   # long thin
    setup(occl + tt, slot=7, base=0)
    E.mu.mem_write(SH + 0x28, b'\0\0\0\0')
    E.call(S['occ_cb'], ecx=SH, args=(7, 0, 6, DESC2))           # occluders
    E.w32(0x27CBA8 + 8 * 12, 6)
    E.call(S['occ_cb'], ecx=SH, args=(8, 0, 20, DESC2))          # (rasterized too, as BSP1 would)
    bsp1([(7, 6), (8, 20)])
    E.call(S['occ_cull'])
    ix = struct.unpack('<%dH' % (26 * 3), E.mem(IDX2, 26 * 6))
    for k, tri in enumerate(tt):
        tests += 1
        t3 = ix[(6 + k) * 3:(6 + k) * 3 + 3]
        if not (t3[0] == t3[1] == t3[2]): continue
        hid_tot += 1
        others = occl + [t_ for m, t_ in enumerate(tt) if m != k]
        for a_ in range(12):
            for b_ in range(12 - a_):
                p_ = [tri[0][q] + (tri[1][q] - tri[0][q]) * a_ / 12 + (tri[2][q] - tri[0][q]) * b_ / 12 for q in range(3)]
                n_ = math.sqrt(sum(x_ * x_ for x_ in p_)); d_ = [x_ / n_ for x_ in p_]
                if abs(-p_[1] / p_[0]) > th or abs(p_[2] / p_[0]) > tv: continue
                if not any((lambda t_: t_ is not None and 0 < t_ < n_ - 1e-4)(ray_hit((0, 0, 0), d_, o_)) for o_ in others):
                    wrong += 1; break
            else: continue
            break
    E.call(S['occ_pub'])
print('  40 random scenes of LONG THIN triangles (v2.11-perf60 exact test): %d tests, %d culled, %d of them actually visible' % (tests, hid_tot, wrong))
check('v2.11-perf60 exact triangle test: long thin triangles culled, none visible', wrong == 0 and hid_tot > 0)

# v2.11-perf39: random partly hidden objects; every sphere point a ray reaches must be inside its scissor
DEV = 0x80EC0000; E.w32(0x192390, DEV); E.mu.mem_write(DEV + 0xB00, struct.pack('<4I', 0, 0, 1280, 720))
E.mu.mem_write(S['g_occ_on'], b'\2')
sc = []; od = []
E.stubs[0x181D50] = ('SetScissors', 3, lambda a: sc.append((a[0], struct.unpack('<4i', E.mem(a[2], 16)) if a[0] else None)) or 0)
E.stubs[0x05B190] = ('objdraw', 1, lambda a: od.append(a[0]) or 0)
DO = 0x80EB6000; nobj = npart = ncull = pwrong = 0; keep_sum = 0.0
for sc_ in range(40):
    E.call(S['occ_fhook'])
    occl = []
    for k in range(8):
        cx, cy, cz = rnd.uniform(4, 12), rnd.uniform(-5, 5), rnd.uniform(-3, 3); w_ = rnd.uniform(1, 5)
        occl.append(((cx + rnd.uniform(-1, 1), cy - w_, cz - w_), (cx + rnd.uniform(-1, 1), cy + w_, cz - w_), (cx + rnd.uniform(-1, 1), cy, cz + w_)))
    setup(occl, slot=7, base=0); E.mu.mem_write(SH + 0x28, b'\0\0\0\0')
    E.call(S['occ_cb'], ecx=SH, args=(7, 0, len(occl), DESC2))
    for k in range(12):
        c_ = (rnd.uniform(8, 30), rnd.uniform(-6, 6), rnd.uniform(-4, 4)); r_ = rnd.uniform(0.3, 2.5)
        E.mu.mem_write(DO + 0x50, F(c_[0], c_[1], c_[2], r_)); sc.clear(); od.clear()
        E.mu.reg_write(UC_X86_REG_EBP, DO); E.call(S['obj_wrap'], args=(0x77,)); nobj += 1
        rect = None
        if not od: ncull += 1
        elif sc: npart += 1; rect = sc[0][1]; keep_sum += (rect[2] - rect[0]) * (rect[3] - rect[1])
        if od and not sc: continue
        for i_ in range(160):                        # points on the sphere
            zz = rnd.uniform(-1, 1); ph = rnd.uniform(0, 2 * math.pi); rr = math.sqrt(1 - zz * zz)
            p_ = [c_[0] + r_ * rr * math.cos(ph), c_[1] + r_ * rr * math.sin(ph), c_[2] + r_ * zz]
            if p_[0] <= 0.1: continue
            n_ = math.sqrt(sum(x_ * x_ for x_ in p_)); d_ = [x_ / n_ for x_ in p_]
            tx, ty = -p_[1] / p_[0], p_[2] / p_[0]
            if abs(tx) > th or abs(ty) > tv: continue
            if any((lambda t_: t_ is not None and 0 < t_ < n_ - 1e-4)(ray_hit((0, 0, 0), d_, o_)) for o_ in occl): continue
            px, py = (tx + th) / (2 * th) * 1280, (tv - ty) / (2 * tv) * 720
            if rect is None or not (rect[0] <= px <= rect[2] and rect[1] <= py <= rect[3]):
                pwrong += 1; break
    E.call(S['occ_pub'])
del E.stubs[0x181D50]
print('  %d random objects: %d culled, %d drawn with a visible-part scissor; visible points cut: %d' % (nobj, ncull, npart, pwrong))
check('partial-occlusion scissor never cuts a visible point (and culled objects have none)', pwrong == 0 and npart > 10)
check('random scenes: nothing visible is culled (conservative raster + test)', wrong == 0 and hid_tot > 20)
E.call(S['occ_fhook']); setup(tt, slot=7); E.call(S['occ_cb'], ecx=SH, args=(7, 0, 20, DESC2))
bsp1([(7, 19)]); h0 = E.r32(S['OCC_occ_st'] + 36); E.call(S['occ_cull'])
check('BSP1 drew a different range than walked (MISMATCH): env triangles left alone', E.r32(S['OCC_occ_st'] + 36) == h0 and E.r32(S['OCC_occ_mism']) >= 1)
E.call(S['occ_pub'])
del E.stubs[0x07A2F0]
E.mu.mem_write(S['g_occ_on'], b'\0'); E.call(S['occ_fhook'])
check('BACK+R3 off: no culling', E.r32(S['OCC_occ_valid']) == 0)
E.mu.mem_write(S['g_occ_on'], b'\1'); E.mu.mem_write(S['g_popts_on'], b'\0'); E.call(S['popts_update']); E.call(S['occ_fhook'])
check('v2.12 PERF OPTS off: culling still runs', E.r32(S['OCC_occ_valid']) != 0)
del E.stubs[0x054010]

print('== task 158c: real-depth flare results never wait')
b = E.mem(0x604DA, 5); check('CALL @604da -> vis_result_hook', b[0] == 0xE8 and 0x604DA + 5 + struct.unpack('<i', b[1:])[0] == S['vis_result_hook'])
gv = {'ready': False}; spin = []; gq = []
def getvis(a):
    gq.append(a[0])
    if not gv['ready']: return 0x88760828
    E.w32(a[1], 777); return 0
E.stubs[0x1810F0] = ('GetVis', 3, getvis); E.stubs[0x063460] = ('spin', 0, lambda a: spin.append(1) or 555)
E.w32(S['vis_cache'] + 4 * 9, 321)
for aq in (0, 1):
    E.mu.mem_write(S['g_popts_on'], bytes([aq])); E.call(S['popts_update'])
    gq.clear()
    for _ in range(8):
        E.mu.reg_write(UC_X86_REG_ESI, 9); E.call(S['vis_get'])
    check('AQ %s: 8 late frames, exactly one read each, cached count, no spin' % aq,
          spin == [] and gq == [9] * 8 and E.mu.reg_read(UC_X86_REG_EAX) == 321 and E.mem(S['vis_pend'] + 9, 1) == b'\1')
gv['ready'] = True; E.call(S['vis_poll'])
check('poll before re-issue collects a late result and clears pending', E.r32(S['vis_cache'] + 4 * 9) == 777 and E.mem(S['vis_pend'] + 9, 1) == b'\0')
E.mu.reg_write(UC_X86_REG_ESI, 9); E.call(S['vis_get'])
check('ready: fresh GPU count returned', E.mu.reg_read(UC_X86_REG_EAX) == 777)
# Boundary ids never index past the existing small cache (Halo's real limit is 1024).
E.w32(S['vis_cache'] + 4 * 127, 0)
for fid in (127, 128, 255, 1023):
    for ready in (False, True):
        gv['ready'] = ready; gq.clear()
        snapshot = E.mem(S['vis_cache'], 512), E.mem(S['vis_pend'], 128)
        E.mu.reg_write(UC_X86_REG_ESI, fid); E.call(S['vis_get'])
        check('id %d, ready %s: one non-blocking read, no stock spin' % (fid, ready),
              gq == [fid] and spin == [] and E.mu.reg_read(UC_X86_REG_EAX) == (777 if ready else 0))
        if fid >= 128:
            check('uncached id leaves cache / pending arrays intact', snapshot == (E.mem(S['vis_cache'], 512), E.mem(S['vis_pend'], 128)))
del E.stubs[0x1810F0], E.stubs[0x063460]
print('== GPU clock calibration (v2.11-perf38)')
tpu = E.r32(S['OCC_gov_tsc_us']) or 1400
E.w32(S['OCC_gov_tsc_us'], tpu); E.w32(S['g_gcal'], 1024); E.w32(S['gcal_c'], 0); E.w32(S['gcal_g'], 0)
for _ in range(70):                                # 70 frames of 40 ms CPU, GPU clock reads 40/1.375
    E.mu.reg_write(UC_X86_REG_EAX, int(40e6 / 1.375)); E.mu.reg_write(UC_X86_REG_ESI, 40000 * tpu); E.call(S['gcal_feed'])
cal = E.r32(S['g_gcal'])
check('scale from 2 s of Present periods = 1.375 (%d/1024)' % cal, abs(cal - 1408) <= 2)
E.mu.reg_write(UC_X86_REG_EAX, 10000000); E.call(S['gns_us'])
check('10 ms reported GPU -> 13.75 ms', abs(E.mu.reg_read(UC_X86_REG_EAX) - 13750) <= 15)
E.mu.reg_write(UC_X86_REG_EAX, int(40e6)); E.mu.reg_write(UC_X86_REG_ESI, 3000000 * tpu); E.call(S['gcal_feed'])
check('a >1 s CPU gap is ignored', E.r32(S['gcal_c']) < 2000000 and E.r32(S['g_gcal']) == cal)
E.w32(S['g_gcal'], 1024)
print('== (gov5: L2 counters removed)')
# cache model of one culler frame: every data access of occ_fhook (clear + raster of
# ~2000 occluder triangles), 300 object tests, the env-triangle cull and the sky rects
class Cache:
    def __init__(s, kb, ways, line=32):
        s.sets = kb * 1024 // (ways * line); s.ways = ways; s.sh = line.bit_length() - 1; s.t = [[] for _ in range(s.sets)]; s.miss = 0; s.acc = 0
    def touch(s, a):
        ln = a >> s.sh; st = s.t[ln % s.sets]; s.acc += 1
        if ln in st: st.remove(ln); st.append(ln); return True
        s.miss += 1; st.append(ln)
        if len(st) > s.ways: st.pop(0)
        return False
trace = []
def memhook(uc, access, address, size, value, user):
    if not (0x50E000 <= address < 0x510000): trace.append(address)       # (stack: always hot)
rnd2 = random.Random(9)
E.mu.mem_write(S['g_occ_on'], b'\2'); occ_lv0()
E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], b'\xff'); E.call(S['popts_update'])
E.mu.mem_write(0x2D2B80, b'\1'); E.mu.mem_write(0x2FC6EC, b'\0')
occl = []
for k in range(2000):
    cx, cy, cz = rnd2.uniform(5, 60), rnd2.uniform(-20, 20), rnd2.uniform(-12, 12); w_ = rnd2.uniform(0.2, 3)
    occl.append(((cx, cy - w_, cz - w_), (cx + rnd2.uniform(-1, 1), cy + w_, cz - w_), (cx, cy, cz + w_)))
_fhc = [0]
def _fhi(uc, a, sz, u): _fhc[0] += 1
_hf = uc_native.counter(E.mu, 0x3B5000, 0x444FFF)    # gov12 M0: the whole cave (asm glue + C)
E.call(S['occ_fhook'])
_fhc[0] += _hf.n; _hf.remove()
print('  BENCH occ_fhook window instructions, asm + C (pre-M0 main fc112bc release: 10948): %d' % _fhc[0])
if 'OCC_telem_on' not in S and 'OCC_pt_frame' not in S:
    check('gov12 M0: the depth-source seam: occ_fhook window == 11748 instructions (pre-M0 release 10948, -2; task 031 +6: seam_frame_begin call + its one compare (4), the range\'s alpha byte for SEAM (2); task 147e +129: proj_setup broadcasts box8\'s 13 camera terms once a window (b8k); #355: 11081 was stale, re-measured on main\'s release build, 11750 at 69e547c3 (12-01), 11748 from b8d4b704 (12-02); pinned exactly)', _fhc[0] == 11748)
h = E.mu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, memhook)
icount = [0]
prof = {}
def _ic(uc, a, sz, u):
    icount[0] += 1; prof[a] = prof.get(a, 0) + 1
h2 = E.mu.hook_add(UC_HOOK_CODE, _ic, begin=0x3CD000, end=0x444FFF)
for blk in range(0, 2000, 400):
    setup(occl[blk:blk + 400], slot=9, base=0); E.mu.mem_write(SH + 0x28, b'\0\0\0\0')
    E.call(S['occ_cb'], ecx=SH, args=(9, 0, 400, DESC2))
E.call(S['OCC_occ_hiz_build'])                          # (game order: hi-Z after all occluders)
DO2 = 0x80EB7000
for k in range(300):
    E.mu.mem_write(DO2 + 0x50, F(rnd2.uniform(8, 60), rnd2.uniform(-15, 15), rnd2.uniform(-8, 8), rnd2.uniform(0.3, 2)))
    E.mu.reg_write(UC_X86_REG_EBP, DO2); E.call(S['obj_wrap'], args=(0x77,))
E.stubs[0x0A26B0] = ('skymodel', 11, lambda a: 0); E.stubs[0x181D50] = ('SetScissors', 3, lambda a: 0)
E.call(S['sky_draw_hook'], args=tuple(range(11)))
E.mu.hook_del(h); E.mu.hook_del(h2)
print("  BENCH culler instructions (2000 occluder tris + 300 objects + sky): %d" % icount[0])
if os.environ.get('PROF'):
    syms = sorted((v, k) for k, v in S.items() if k.startswith('OCC_') or True)
    import bisect
    keys = [v for v, k in syms]
    agg = {}
    for a, n in prof.items():
        i = bisect.bisect_right(keys, a) - 1
        nm = syms[i][1] if i >= 0 else '?'
        agg[nm] = agg.get(nm, 0) + n
    for nm, n in sorted(agg.items(), key=lambda x: -x[1])[:14]: print('    PROF %-28s %8d' % (nm, n))
    if os.environ.get('PROF') == '2':
        import json; json.dump({hex(a): n for a, n in prof.items()}, open(_OUT + '/prof.json', 'w'))
del E.stubs[0x0A26B0], E.stubs[0x181D50]
print('  (valid %d, rasterized tris %d, texels %d, object tests %d)' % (E.r32(S['OCC_occ_valid']), st(1), st(2), st(4)))
# gov12 M0 (task 021) GOLDEN HASH: the BENCH frame (2000 occluder triangles through occ_cb, the hi-Z, 300 object tests, the
# sky rects) after every culler scene above, run on the M0 build must leave exactly what the pre-M0 build (main fc112bc,
# culler level 0 - which is what M0 always runs) left: the depth buffer, every occ_st counter except the TSC ones, the undo
# log. Values captured by running this file on the pre-M0 builds of each flavour (task 021 notes); occ_lv0() above puts those
# at level 0. A new expected value is only allowed with a reviewed reason in the task file.
import zlib as _zl
_ob = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src', 'occ.c')).read()
_ob = _ob[_ob.index('struct occ_stats {') + 18: _ob.index('};', _ob.index('struct occ_stats {'))]
_onm = []
for _l in _ob.split('\n'):
    _l = _l.split('/*')[0].strip()
    if _l.startswith('u32'): _onm += [x.strip() for x in _l[3:].rstrip(';').split(',')]
def gold_now(ib=None):                              # (depth buffer, occ_st without TSC fields, undo log n, log, index data)
    ost_ = struct.unpack('<%dI' % len(_onm), E.mem(S['OCC_occ_st'], 4 * len(_onm)))
    keep_ = [v for n_, v in zip(_onm, ost_) if not (n_.startswith('cyc') or n_.startswith('c_') or n_ in ('flrn', 'flrhid'))]   # (task 158 fields: appended after M0)
    lg_ = E.r32(S['OCC_occ_log_n'])
    return (_zl.crc32(E.mem(E.r32(S['OCC_occ_zb']), 256 * 144 * 2)), _zl.crc32(struct.pack('<%dI' % len(keep_), *keep_)),
            lg_, _zl.crc32(E.mem(E.r32(S['OCC_occ_log']), 12 * lg_)) if lg_ else 0, _zl.crc32(E.mem(*ib)) if ib else 0)
_flav = {(1, 1): 'ptagent', (0, 1): 'telem', (1, 0): 'playtest', (0, 0): 'release'}[('OCC_pt_frame' in S, 'OCC_telem_on' in S)]
# flavour -> (BENCH frame, env-cull frame), captured 2026-10-31 on main fc112bc (v2.15-m0base-r / t / p / pta): the same
# in every flavour
GOLD = {f_: ((0x686c5ae4, 0x85574f0e, 0, 0, 0), (0x572d3b38, 0x780811d2, 794, 0x314da958, 0x9ab80d8b))
        for f_ in ('release', 'telem', 'playtest', 'ptagent')}
GOLD_NOW = gold_now()
print('  GOLDEN %s BENCH (zb, occ_st, undo n, log, ib): (0x%08x, 0x%08x, %d, 0x%08x, 0x%08x)' % ((_flav,) + GOLD_NOW))
check('gov12 M0 golden hash (%s): BENCH frame identical to the pre-M0 build (depth buffer, counters)' % _flav, GOLD.get(_flav, (None,))[0] == GOLD_NOW)
# task 021 fix round: occ_finish is covered - occ_fhook calls occ_cull_early exactly once when g_occ_mm_l == 0 and the window
# has a depth buffer (occ_valid), and not at all when last frame's BSP1 drew other ranges (g_occ_mm_l != 0). Catches an
# occ_finish that returns early. (These windows run after the golden hash was taken: they re-fill the buffer. The BENCH window above runs with mm_l != 0,
# so its 10946 instructions do not include cull_early.)
_cec = [0]
def _cei(uc, a, sz, u): _cec[0] += 1
def _fh_ce(mm):                                     # one occ_fhook window with g_occ_mm_l = mm -> (cull_early entries, occ_valid)
    E.w32(S['g_occ_mm_l'], mm); _cec[0] = 0
    _h = E.mu.hook_add(UC_HOOK_CODE, _cei, begin=S['OCC_occ_cull_early'], end=S['OCC_occ_cull_early'])   # (end is inclusive: + 1 also hits a 1-byte first insn's successor)
    E.call(S['occ_fhook']); E.mu.hook_del(_h)
    return _cec[0], E.r32(S['OCC_occ_valid'])
BENCH_CE = _fh_ce(0)
check('gov12 M0: occ_fhook calls occ_cull_early exactly once (mm_l 0, occ_valid set): (calls, valid) %s' % (BENCH_CE,), BENCH_CE == (1, 1))
BENCH_CE1 = _fh_ce(1)
check('gov12 M0: occ_fhook does not call occ_cull_early when g_occ_mm_l != 0 (window ran: (calls, valid) %s)' % (BENCH_CE1,), BENCH_CE1 == (0, 1))
E.w32(S['g_occ_mm_l'], 0)
nacc = len(trace); lines = len(set(a >> 5 for a in trace))
res = {}
for kb in (128, 256):
    L1 = Cache(16, 4); L2 = Cache(kb, 8)
    for a in trace:
        if not L1.touch(a): L2.touch(a)
    res[kb] = (L1.miss, L2.miss)
print('  culler frame: %d data accesses, working set %d KB (%d lines of 32 B; depth buffer 72 KB)' % (nacc, lines * 32 // 1024, lines))
for kb in (128, 256):
    print('  L2 %3d KB 8-way (cold, alone): L1 misses %d -> L2 misses %d (%.1f%% of L2 requests; compulsory %d)' % (kb, res[kb][0], res[kb][1], 100.0 * res[kb][1] / max(1, res[kb][0]), lines))
check('culler working set fits a 128 KB L2 on its own (misses ~ compulsory only)', res[128][1] <= lines * 1.1)
print('== written-span clear (v2.11-perf77)')
# a dense frame (the bench's 2000 tris, whole screen written), then a sparse one (40 small tris, mostly sky):
# perf77 clears / hi-Z / sky-scans only the rows' written spans; 'full' forces every row whole (= perf76 work)
VPR = 0x80EF0000; RCR = 0x80EF0100
E.mu.mem_write(VPR, struct.pack('<4i', 0, 0, 1280, 720))
rnd3 = random.Random(77)
sparse = []
for k in range(40):
    cx, cy, cz = rnd3.uniform(15, 30), rnd3.uniform(-6, 2), rnd3.uniform(-5, 0); w_ = rnd3.uniform(0.3, 1.5)
    sparse.append(((cx, cy - w_, cz - w_), (cx, cy + w_, cz - w_), (cx, cy, cz + w_)))
for q_ in (((12, -40, -40), (12, 40, -40), (12, 40, -1)), ((12, -40, -40), (12, 40, -1), (12, -40, -1))):
    sparse += [q_, (q_[0], q_[2], q_[1])]                # (a wall over the lower part, both windings)
def occ_frame_with(tris):
    E.call(S['occ_fhook'])
    for blk in range(0, len(tris), 400):
        setup(tris[blk:blk + 400], slot=9, base=0); E.mu.mem_write(SH + 0x28, b'\0\0\0\0')
        E.call(S['occ_cb'], ecx=SH, args=(9, 0, len(tris[blk:blk + 400]), DESC2))
def span_run(full):
    occ_frame_with(occl)                                  # dense: every row written
    occ_frame_with(sparse)                                # (its clear = the dense spans; measured: the next)
    if full: E.mu.mem_write(S['OCC_zx0'], bytes(144)); E.mu.mem_write(S['OCC_zx1'], b'\xff' * 144)
    ic = [0]
    def _c(uc, a, sz, u): ic[0] += 1
    hh = uc_native.counter(E.mu, 0x3CD000, 0x444FFF)
    occ_frame_with(sparse)
    ic.append(hh.n)
    hh.remove()
    if full: E.mu.mem_write(S['OCC_zx0'], bytes(144)); E.mu.mem_write(S['OCC_zx1'], b'\xff' * 144)
    hh = uc_native.counter(E.mu, 0x3CD000, 0x444FFF)
    E.call(S['OCC_occ_hiz_build'])
    E.call(S['OCC_occ_sky_rects'], args=(VPR, RCR))
    n = E.mu.reg_read(UC_X86_REG_EAX)
    ic[0] += hh.n; hh.remove()
    n_ = n if n < 0x80000000 else n - (1 << 32)
    return (E.mem(ZB, 256 * 144 * 2), E.mem(S['OCC_hiz'], 32 * 18 * 2), E.mem(S['OCC_hizx'], 32 * 18 * 2),
            n_, E.mem(RCR, 16 * max(0, n_)), ic[1], ic[0])
full_r = span_run(True); span_r = span_run(False)
zq_s = struct.unpack('<%dH' % (256 * 144), span_r[0])
written = sum(1 for v in zq_s if v)
print('  sparse frame: %d of 36864 texels written; sky rects %d' % (written, span_r[3]))
print('  sparse frame instructions, full rows -> written spans: clear + occluders %d -> %d, hi-Z + sky %d -> %d' % (full_r[5], span_r[5], full_r[6], span_r[6]))
check('buffer after the sparse frame = full-clear result (no stale texels)', span_r[0] == full_r[0] and 0 < written < 36864 * 3 // 4)
check('hi-Z min / max tiles identical', span_r[1] == full_r[1] and span_r[2] == full_r[2])
check('sky rects identical (some bands closed: real rects)', span_r[3] == full_r[3] and span_r[4] == full_r[4] and 0 < span_r[3] < 8)
check('written spans: fewer instructions (clear, hi-Z, sky)', span_r[5] < full_r[5] and span_r[6] < full_r[6] * 0.8)
E.w32(S['OCC_zb_clr'], 0)                                # first window / new buffer -> whole clear
E.mu.mem_write(ZB + 2 * (100 * 256 + 7), b'\x34\x12')    # (garbage outside any span)
occ_frame_with(sparse)
check('new buffer (pool garbage): whole buffer cleared once', struct.unpack('<H', E.mem(ZB + 2 * (100 * 256 + 7), 2))[0] == 0 or zq_s[100 * 256 + 7] != 0)
print('== temporal coherence bench (v2.11-perf78)')
E.stubs[0x07A2F0] = ('bsp1draw', 4, lambda a: 0)
rnd4 = random.Random(78)
half = [((10, 0, 30), (10, -30, 30), (10, -30, -30)), ((10, 0, 30), (10, -30, -30), (10, 0, -30))]   # covers one half
lv = []
for k in range(1300):                                 # (<= 4224 vertices: VB2 runs into IDX2 above that)
    cx, cy, cz = rnd4.uniform(15, 60), rnd4.uniform(-25, 25), rnd4.uniform(-12, 12); w_ = rnd4.uniform(0.2, 1.5)
    lv.append(((cx, cy - w_, cz - w_), (cx, cy + w_, cz - w_), (cx, cy, cz + w_)))
lv.sort(key=lambda t: (int((t[0][1] + 25) // 6), int((t[0][2] + 12) // 6), t[0][1]))   # (spatially coherent runs, as level meshes)
def env_frame(tc, order=(0, 1, 2, 3, 4), gap=0, ch=1, osk=0):
    E.w32(S['OCC_occ_tc_on'], tc); E.w32(S['OCC_occ_ch_on'], ch); E.w32(S['OCC_occ_osk_on'], osk)
    E.call(S['occ_pub']); E.call(S['occ_fhook'])
    setup(half + lv, slot=5, base=0)
    E.w32(0x27CBA8 + 5 * 12, 0)
    for k in range(5): E.w32(0x27CBA8 + (10 + k) * 12, 2 + 260 * k)
    if order != (0, 1, 2, 3, 4) or gap:                  # (perf79: ranges re-filled elsewhere in the dynamic IB)
        ib_ = E.mem(IDX2 + 2 * 6, 1300 * 6); pos = 2 + gap
        E.mu.mem_write(IDX2 + 2 * 6, bytes(1300 * 6))
        for k in order:
            E.mu.mem_write(IDX2 + pos * 6, ib_[260 * k * 6: 260 * (k + 1) * 6]); E.w32(0x27CBA8 + (10 + k) * 12, pos); pos += 260
    E.mu.mem_write(SH + 0x28, b'\0\0\0\0')
    E.call(S['occ_cb'], ecx=SH, args=(5, 0, 2, DESC2))
    icr = [0]
    def _cr(uc, a_, sz, u): icr[0] += 1
    hr = uc_native.counter(E.mu, 0x3CD000, 0x444FFF)
    for k in range(5): E.call(S['occ_cb'], ecx=SH, args=(10 + k, 0, 260, DESC2))
    icr[0] += hr.n; hr.remove(); env_frame.rast = icr[0]
    E.call(S['OCC_occ_hiz_build'])                       # (game order: hi-Z after all occluders, then the env cull)
    E.w32(S['g_occ_mm_l'], 0)
    ic = [0]
    pf = {}
    def _c(uc, a_, sz, u):
        ic[0] += 1
        if os.environ.get('PROF'): pf[a_] = pf.get(a_, 0) + 1
    hh = E.mu.hook_add(UC_HOOK_CODE, _c, begin=0x3CD000, end=0x444FFF) if os.environ.get('PROF') else uc_native.counter(E.mu, 0x3CD000, 0x444FFF)   # (PROF: per-address histogram, in Python)
    E.call(S['OCC_occ_cull_early'])
    if pf:
        import bisect
        syms = sorted((v, k) for k, v in S.items()); keys = [v for v, k in syms]; agg = {}
        for a_, n_ in pf.items():
            nm = syms[bisect.bisect_right(keys, a_) - 1][1]; agg[nm] = agg.get(nm, 0) + n_
        print('    PROF env (tc %d):' % tc, sorted(agg.items(), key=lambda x: -x[1])[:8])
        if os.environ.get('PROF') == '3' and tc == int(os.environ.get('PROFTC', '0')):   # (PROFTC=1: a temporal frame)
            import json; json.dump({hex(k_): v_ for k_, v_ in pf.items()}, open(_OUT + '/profenv.json', 'w'))
    E.mu.hook_del(hh) if os.environ.get('PROF') else (ic.__setitem__(0, ic[0] + hh.n), hh.remove())
    if os.environ.get('ZBH'): print('    zb hash', hash(E.mem(ZB, 256 * 144 * 2)), 'rdraws/rtris', st(0), st(1), 'nrng', E.r32(S['OCC_nrng']) if 'OCC_nrng' in S else '?')
    return ic[0], st(9), st(63), st(64), st(65), st(66)
E.w32(S['OCC_occ_cht'], 32)                          # (perf79 design point; gov11's 8-triangle chunks are checked below with temporal on)
base_ = [env_frame(0, ch=0) for _ in range(3)]
off = [env_frame(0) for _ in range(4)]
print('  no chunks, no temporal (perf78 without TC) (instr, hidden, skipped, rebuilt, chunks hid, vis):', base_[-1])
print('  chunks only:', off[-1])
check('v2.11-perf79 chunk boxes: same hidden count, fewer instructions', off[-1][1] == base_[-1][1] and off[-1][0] < base_[-1][0] and off[-1][4] > 0)
on = [env_frame(1) for _ in range(8)]
print('  env cull instructions / tris hidden / tests skipped, every frame tested:', off[-1])
print('  temporal on, frames 1-8:', on)
avg_on = sum(o[0] for o in on[2:]) / len(on[2:])
print('  BENCH env cull: %d -> %d instructions a frame (avg frames 3-8, -%d%%)' % (off[-1][0], avg_on, 100 - 100 * avg_on / off[-1][0]))
check('temporal: same hidden count on a static view, fewer instructions', all(o[1] == off[-1][1] for o in on) and avg_on < off[-1][0] * 0.8)
E.w32(S['OCC_occ_cht'], 8); on8 = [env_frame(1) for _ in range(8)]
avg8 = sum(o[0] for o in on8[2:]) / len(on8[2:])
print('  gov11 8-triangle chunks, classified only when every triangle needs a test: %d -> %d instructions (chunks hidden %s -> %s)' % (avg_on, avg8, on[-1][4], on8[-1][4]))
check('gov11 8-triangle chunks (temporal on): same hidden count, instructions within 2% on random triangles (HW b30: -16%)', all(o[1] == off[-1][1] for o in on8) and avg8 <= avg_on * 1.02)
GOLD_ENV = gold_now((IDX2, 2 * 6 + 1300 * 6))           # gov12 M0 golden hash 2: the env cull (degenerate marking in place)
print('  GOLDEN %s ENV (zb, occ_st, undo n, log, ib): (0x%08x, 0x%08x, %d, 0x%08x, 0x%08x)' % ((_flav,) + GOLD_ENV))
check('gov12 M0 golden hash (%s): env-cull frame identical to the pre-M0 build (depth buffer, counters, undo log, index data)' % _flav,
      GOLD_ENV[2] > 0 and GOLD.get(_flav, (None, None))[1] == GOLD_ENV)
mv = [env_frame(1, order=o_, gap=g_) for o_, g_ in (((4, 3, 2, 1, 0), 0), ((2, 0, 4, 1, 3), 37), ((1, 2, 3, 4, 0), 300), ((0, 1, 2, 3, 4), 5))]
print('  ranges moved in the dynamic IB each frame (instr, hidden, skipped, bounds rebuilt):', mv)
print('  (same, temporal off):', [env_frame(0, order=o_, gap=g_) for o_, g_ in (((4, 3, 2, 1, 0), 0), ((2, 0, 4, 1, 3), 37), ((1, 2, 3, 4, 0), 300), ((0, 1, 2, 3, 4), 5))])
check('v2.11-perf79 moved ranges: bounds cache + temporal bytes found by content (no rebuilds, tests still skipped, same hidden)',
      all(o[3] == 0 and o[2] > 100 and o[1] == off[-1][1] for o in mv))
r0 = env_frame(1); ras0 = env_frame.rast
osk_ = [env_frame(1, osk=1) for _ in range(4)]; ras1 = env_frame.rast
print('  v2.11-perf80 occluder skip: occluder raster %d -> %d instructions (%d tris skipped); cull (instr, hidden, ...): %s -> %s' % (ras0, ras1, st(67), r0, osk_[-1]))
check('occluder skip: hidden-last-frame tris not rasterized, the same triangles hidden, raster cheaper', st(67) > 300 and osk_[-1][1] == r0[1] and ras1 < ras0 * 0.8)
E.w32(S['OCC_occ_osk_on'], 0)
# v2.11-perf82 level-like: a ground grid (row-major quads, as BSP terrain) behind a wall with a slanted top edge
lv_save = lv[:]
lv.clear()
for gi in range(18):
    for gj in range(36):
        x0_, x1_ = 14 + 2.4 * gi, 14 + 2.4 * (gi + 1); y0_, y1_ = -24 + 1.4 * gj, -24 + 1.4 * (gj + 1)
        lv.append(((x0_, y0_, -3), (x0_, y1_, -3), (x1_, y1_, -3))); lv.append(((x0_, y0_, -3), (x1_, y1_, -3), (x1_, y0_, -3)))
lv[:] = lv[:1300]
half[:] = [((10, -30, -2.6), (10, 30, -1.2), (10, 30, -30)), ((10, -30, -2.6), (10, 30, -30), (10, -30, -30))]
gr = [env_frame(0) for _ in range(3)]
print('  BENCH ground grid (1300 tris, 13%% hidden behind a slanted wall), every tri tested: (instr, hidden, ...) %s' % (gr[-1],))
gr = [env_frame(1, osk=1) for _ in range(6)]
print('  ... temporal + occluder skip, frames 1-6:', [g_[:3] for g_ in gr])
E.w32(S['OCC_occ_cht'], 32); g32 = [env_frame(1, osk=1) for _ in range(6)]
E.w32(S['OCC_occ_cht'], 8); g8 = [env_frame(1, osk=1) for _ in range(6)]
print('  gov11 ground grid, chunks 32 -> 8 (instr frames 3-6, hidden):', sum(g_[0] for g_ in g32[2:]) // 4, g32[-1][1], '->', sum(g_[0] for g_ in g8[2:]) // 4, g8[-1][1])
check('gov11 ground grid: 8-triangle chunks hide the same triangles with fewer instructions', g8[-1][1] == g32[-1][1] and sum(g_[0] for g_ in g8[2:]) < sum(g_[0] for g_ in g32[2:]))
lv[:] = lv_save
half[:] = [((10, 0, 30), (10, -30, 30), (10, -30, -30)), ((10, 0, 30), (10, -30, -30), (10, 0, -30))]
E.w32(S['OCC_occ_tc_on'], 0)
print('== occluder speed-ups (v2.11-perf57)')
E.w32(S['OCC_occ_twosided'], 0); E.mu.mem_write(S['OCC_front'], F(1.0))
E.call(S['occ_fhook'])
wall_cw = [((10, 30, 30), (10, -30, 30), (10, -30, -30)), ((10, 30, 30), (10, -30, -30), (10, 30, -30))]
wall_ccw = [(a_, c_, b_) for a_, b_, c_ in wall_cw]
def wins():
    return E.r32(S['OCC_occ_wpos']), E.r32(S['OCC_occ_wneg'])
cb(wall_cw); w1 = wins(); r1 = st(1)
cb(wall_ccw); w2 = wins()
print('  windings after cw / ccw walls:', w1, w2, 'back faces skipped', E.r32(S['OCC_occ_bf_skip']))
check('one winding rasterized, the other skipped as back faces (counted)', E.r32(S['OCC_occ_bf_skip']) == 2)
for _ in range(3):                                      # 3 frames of mostly the other winding -> flips
    E.call(S['occ_fhook']); cb(wall_ccw * 150 if False else wall_ccw); E.w32(S['OCC_occ_wneg'] if w1[0] else S['OCC_occ_wpos'], 400); E.call(S['occ_pub'])
fr = struct.unpack('<f', E.mem(S['OCC_front'], 4))[0]
check('front-face sign follows a clear 2:1 majority of level triangles (auto-detect)', fr == -1.0)
E.mu.mem_write(S['OCC_front'], F(1.0)); E.w32(S['OCC_occ_twosided'], 1)
print('== frustum rejection (v2.11-perf58)')
E.call(S['occ_fhook'])
tris = [((10, 50, 1), (10, 52, 1), (10, 51, 2)),          # far right of the view (off screen)
        ((-5, 1, 1), (-5, -1, 1), (-6, 0, -1)),           # behind the camera
        ((-1, 1, 0), (5, -1, 0), (5, 1, 0.5)),            # crosses the near plane, partly in view
        ((10, 1, 1), (10, -1, 1), (10, 0, -1))]           # in view, nothing in front
setup(tris, slot=9, base=0); E.mu.mem_write(SH + 0x28, b'\0\0\0\0')
E.w32(S['OCC_occ_twosided'], 1)
E.call(S['OCC_occ_hiz_build'])
E.call(S['occ_cb'], ecx=SH, args=(9, 0, 0, DESC2)) if False else None
r_ = []
for k in range(4):
    ixp = IDX2 + 6 * k
    E.mu.mem_write(ixp, struct.pack('<3H', 3 * k, 3 * k + 1, 3 * k + 2))
    vb_ = VB2 | 0; E.call(S['OCC_occ_cull_early']) if False else None
from_ = []
vbp = VB2
def th_(k):
    E.w32(0x1000, 0)
    return 0
# direct C test through occ_draw mode 1 (test): count hidden per triangle
hid = []
for k in range(4):
    before_ = E.r32(S['OCC_occ_st'] + 36)
    E.w32(S['OCC_occ_vcount'], 0)
    E.call(S['OCC_occ_draw'], args=(IDX2 + 6 * k, 1, VB2, 32, 1))
    hid.append(E.r32(S['OCC_occ_st'] + 36) - before_)
print('  hidden per triangle (off screen, behind, crossing near, in view):', hid)
check('triangles outside the view frustum / behind the camera culled; near-plane crossing and in-view kept', hid == [1, 1, 0, 0])
sph = []
for c_, r__ in (((-5, 0, 0), 1.0), ((10, 40, 0), 1.0), ((0.5, 0, 0), 1.0), ((10, 0, 0), 1.0)):
    E.mu.mem_write(CEN, F(*c_)); E.call(S['OCC_occ_sphere'], args=(CEN, struct.unpack('<I', F(r__))[0])); sph.append(E.mu.reg_read(UC_X86_REG_EAX) & 1)
check('spheres: behind / off screen hidden, around the camera / in view not', sph == [1, 1, 0, 0])
print('== task 158c / BUG-045: stock flare draw uses GPU coverage, independent of CPU occluders')
check('stock BeginVisibilityTest issue site restored (no culler hook)', E.mem(0x63DCC, 8) == bytes.fromhex('535557e82cde1100'))
check('release-lean: culler flare code and spin A/B removed', all(n not in S for n in ('OCC_occ_flare', 'flare_vis_test', 'g_flare_gpu', 'vis_miss', 'vis_cul')))
# Execute retail 63C00's rect, quad, Begin/End and our read hook. Model only the GPU depth samples,
# not Halo mesh rasterisation; console A/B remains necessary for compression / alpha / weapon visuals.
d3d = []; verts = []; reports = {}; depth = [1.0] * 64; samples = [1]
def vertex(a):
    d3d.append('vertex'); verts.append(struct.unpack('<4f', struct.pack('<4I', *a[1:]))); return 0
def query_end(a):
    d3d.append(('end_query', a[0]))
    z = verts[0][2]
    reports[a[0]] = sum(z <= d for d in depth) * samples[0]
    return 0
for a_, nm_, n_ in ((0x181C00, 'begin_query', 0), (0x1846C0, 'begin', 1), (0x184700, 'end', 0)):
    E.stubs[a_] = (nm_, n_, (lambda nm__: lambda a: d3d.append(nm__) or 0)(nm_))
E.stubs[0x184580] = ('vertex', 5, vertex); E.stubs[0x181C30] = ('end_query', 1, query_end)
def proj637(a):
    E.mu.mem_write(a[1], F(640.0, 360.0, 0.99)); E.mu.mem_write(a[2], F(4.0, 4.0)); return 1
E.stubs[0x0637A0] = ('flare_proj', 3, proj637)
gq = []; spin = []
E.stubs[0x1810F0] = ('GetVis', 3, lambda a: gq.append(a[0]) or (E.w32(a[1], reports[a[0]]) or 0))
E.stubs[0x63460] = ('spin', 0, lambda a: spin.append(1) or 555)
dp_ = E.r32(0x192390) or 0x80E90000; E.w32(0x192390, dp_); E.mu.mem_write(dp_ + 0xB00, struct.pack('<4I', 0, 0, 1280, 720))
mir_ = E.mem(0x2FC6EC, 1); E.mu.mem_write(0x2FC6EC, b'\0')
E.mu.mem_write(0x2D2B80, b'\1'); E.mu.mem_write(S['g_occ_on'], b'\1')
PT_ = 0x80E00100
expected_draw = ['begin_query', 'begin'] + ['vertex'] * 4 + ['end']
for label, coverage, want in (
        ('vehicle body', [0.8] * 64, 0), ('biped torso', [0.7] * 64, 0),
        ('FP weapon', [0.97] * 64, 0), ('vehicle window / open frame', [0.8] * 32 + [1.0] * 32, 32),
        ('alpha-tested holes', [0.8] * 48 + [1.0] * 16, 16),
        ('in front of geometry', [0.995] * 64, 64), ('open sky', [1.0] * 64, 64)):
    for ns in (1, 2, 4):
        E.call(S['occ_fhook'])                    # CPU buffer has no dynamic-object occluders
        depth[:] = coverage; samples[0] = ns; d3d.clear(); verts.clear(); gq.clear()
        E.w32(S['g_vis_div'], ns); E.w32(S['g_vis_force'], 0)
        E.mu.mem_write(PT_, F(25, 0, 0)); E.call(0x63C00, args=(PT_, 0x3F800000, 11))
        area_ = E.mu.reg_read(UC_X86_REG_EAX)
        E.mu.reg_write(UC_X86_REG_ESI, 11); E.call(S['vis_result_hook'], eax=area_)
        check('%s, %dx samples: GPU quad and uniformly graded count' % (label, ns),
              area_ == 64 and E.mu.reg_read(UC_X86_REG_EAX) == want and gq == [11] and spin == []
              and d3d == expected_draw + [('end_query', 11)] and len(set(v[2] for v in verts)) == 1)
# CPU culling off and mirror windows still issue the very same real-depth query.
for occ_on, mirror in ((0, 0), (1, 1)):
    E.mu.mem_write(S['g_occ_on'], bytes([occ_on])); E.mu.mem_write(0x2FC6EC, bytes([mirror])); d3d.clear(); verts.clear()
    E.call(0x63C00, args=(PT_, 0x3F800000, 12))
    check('culler %d, mirror %d: real GPU query still issued' % (occ_on, mirror), d3d == expected_draw + [('end_query', 12)])
E.w32(S['g_vis_div'], 1); E.mu.mem_write(S['g_occ_on'], b'\1'); E.mu.mem_write(0x2FC6EC, mir_)
for a_ in (0x181C00, 0x1846C0, 0x184580, 0x184700, 0x181C30, 0x0637A0, 0x1810F0, 0x63460): del E.stubs[a_]
import subprocess
print('== occlusion debug dump (v2.11-perf59)')
RECB = 0x80A00000; E.w32(S['OCC_occ_rec'], RECB); E.w32(S['OCC_occ_rec_on'], 1)
E.mu.mem_write(S['set_pstats'], b'\1')
E.call(S['occ_fhook']); cb(wall)
E.w32(S['OCC_occ_rec_on'], 1)
D_d = 0x80EB4F00
for x_ in (25, 7):
    E.mu.mem_write(D_d + 0x50, F(x_, 0, 0, 1.0)); E.mu.reg_write(UC_X86_REG_EBP, D_d)
    E.stubs[0x05B190] = ('objdraw', 1, lambda a: 0); E.call(S['obj_wrap'], args=(0x77,))
nrec = E.r32(S['OCC_occ_rec_n'])
files = {}
def fopen(a): return 0
wr = []
E.stubs[EMU_STUB + 0xF600] = ('NtWrite', 8, lambda a: wr.append(E.mem(a[5], a[6])) or E.w32(a[4] + 4, a[6]) or 0)   # task 033a: f_write checks the byte count
saved = E.r32(S['ptr_NtWriteFile']); E.w32(S['ptr_NtWriteFile'], EMU_STUB + 0xF600)
E.stubs[EMU_STUB + 0xF610] = ('NtCreate', 9, lambda a: E.w32(a[0], 0x1234) or 0)
saved2 = E.r32(S['ptr_NtCreateFile']); E.w32(S['ptr_NtCreateFile'], EMU_STUB + 0xF610)
E.stubs[EMU_STUB + 0xF620] = ('NtClose', 1, lambda a: 0); saved3 = E.r32(S['ptr_NtClose']); E.w32(S['ptr_NtClose'], EMU_STUB + 0xF620)
E.w32(S['g_shot_last'], 12)                                                      # task 033a: the dump is named from g_shot_last
E.call(S['occ_dump_write'])
E.w32(S['ptr_NtWriteFile'], saved); E.w32(S['ptr_NtCreateFile'], saved2); E.w32(S['ptr_NtClose'], saved3)
blob = b''.join(wr)
open(_OUT + '/occ0012.bin', 'wb').write(blob)
r = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools', 'occ_view.py'), _OUT + '/occ0012.bin'], capture_output=True, text=True)
print('  ' + r.stdout.strip().replace('\n', '\n  '))
check('dump written (header + buffer + %d records) and rendered by tools/occ_view.py' % nrec, len(blob) == 200 + 256 * 144 * 2 + 24 * nrec and nrec >= 2 and 'object' in r.stdout)
# task 016 (owner rule: the recorder costs something only while FULL is shown): the 384 KB pool is allocated on FULL and given
# back (ExFreePool, kernel import slot 0x1D677C) when FULL goes off; the C side stops recording first
allocs = []; freed = []; sv_ = [E.mem(S[k_], 1) for k_ in ('set_stats', 'g_gmark', 'g_gm_cheap')]; sv_sel = E.r32(S['g_gm_sel'])
E.w32(0x1D66A0, EMU_STUB + 0xF500); E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, lambda a: allocs.append(a[0]) or RECB + 0x100000 * len(allocs))
E.w32(0x1D677C, EMU_STUB + 0xF640); E.stubs[EMU_STUB + 0xF640] = ('ExFreePool', 1, lambda a: freed.append(a[0]) or 0)
E.mu.mem_write(S['set_stats'], b'\3'); E.call(S['stats_tier'])
check('task 016 FULL on: the record pool is kept, nothing freed', E.r32(S['OCC_occ_rec']) == RECB and freed == [] and E.r32(S['OCC_occ_rec_on']) == 1)
E.mu.mem_write(S['set_stats'], b'\2'); sp_ = E.mu.reg_read(UC_X86_REG_ESP); E.call(S['stats_tier'])
check('task 016 FULL off (LIGHT): ExFreePool(the pool), occ_rec and rec_on cleared, stack ok', freed == [RECB] and E.r32(S['OCC_occ_rec']) == 0 and E.r32(S['OCC_occ_rec_on']) == 0 and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)
for t_ in (2, 1, 0, 2): E.mu.mem_write(S['set_stats'], bytes([t_])); E.call(S['stats_tier'])
check('task 016 no second free while the stats stay off, no allocation either', freed == [RECB] and 393216 not in allocs)
E.mu.mem_write(S['set_stats'], b'\3'); E.call(S['stats_tier']); allocs.clear(); E.call(S['occ_fhook'])
check('task 016 FULL back: the next culler window allocates a new 384 KB pool (OCC_REC_BYTES) and records into it', allocs.count(393216) == 1 and E.r32(S['OCC_occ_rec']) != 0 and E.r32(S['OCC_occ_rec_on']) == 1)
E.mu.mem_write(S['set_stats'], b'\1'); E.call(S['stats_tier'])
check('task 016 FPS tier frees it as well', len(freed) == 2 and E.r32(S['OCC_occ_rec']) == 0)
del E.stubs[EMU_STUB + 0xF640]; E.w32(S['OCC_occ_rec_on'], 0); E.w32(S['OCC_occ_rec'], 0); E.mu.mem_write(S['set_pstats'], b'\0')
for k_, v_ in zip(('set_stats', 'g_gmark', 'g_gm_cheap'), sv_): E.mu.mem_write(S[k_], v_)
E.w32(S['g_gm_sel'], sv_sel)
print('== gov10: decal world-box cache (occ_decal)')
if 'OCC_dch_hit' in S:
    E.w32(0x1D66A0, EMU_STUB + 0xF500); E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, lambda a: 0x80E80000)
    H, BASE, VBO, PH = 0x80E40000, 0x80E41000, 0x80E50000, 0x00E60000
    E.mu.mem_write(H, bytes(0x40)); E.mu.mem_write(H + 0x20, struct.pack('<hh', 2048, 0x38)); E.w32(H + 0x34, BASE)
    E.w32(0x2FAB34, H); E.w32(0x2E3588, VBO); E.w32(VBO + 4, PH)
    E.w32(S['OCC_gov_lv'] + 16, 0)
    def dec(i, salt, pos, tag, quads):
        d = BASE + i * 0x38; E.mu.mem_write(d, bytes(0x38))
        E.mu.mem_write(d, struct.pack('<HH', salt, 2)); E.mu.mem_write(d + 8, struct.pack('<3f', *pos))
        E.w32(d + 0x2C, tag); E.mu.mem_write(d + 0x2A, struct.pack('<h', quads)); return d
    def verts(first, pts):
        for k, p_ in enumerate(pts): E.mu.mem_write(0x80000000 + PH + 16 * (first + k), struct.pack('<4f', p_[0], p_[1], p_[2], 0))
    quad = lambda x, y, z, s_: [(x, y, z), (x + s_, y, z), (x + s_, y + s_, z), (x, y + s_, z)]
    win = [100]
    def call(d, first, cnt):
        E.call(S['OCC_occ_decal'], args=(d, first, cnt, 2)); return E.mu.reg_read(UC_X86_REG_EAX)
    def newwin(): win[0] += 1; E.w32(0x2FEB84, win[0])
    h0, m0 = E.r32(S['OCC_dch_hit']), E.r32(S['OCC_dch_miss'])
    d1 = dec(3, 0x8001, (1, 2, 3), 0xE3130A01, 1); verts(40, quad(1, 2, 3, 0.2))
    newwin(); r1 = call(d1, 40, 4)
    newwin(); r2 = call(d1, 40, 4)
    check('first call computes the box (miss), the next frame reuses it (hit)', E.r32(S['OCC_dch_miss']) == m0 + 1 and E.r32(S['OCC_dch_hit']) == h0 + 1 and r1 == 0 and r2 == 0)
    # stacking still works on cached boxes: 3 decals of one tag on one spot -> the 3rd is skipped (DEC_STACK 2)
    d2 = dec(4, 0x8002, (1, 2, 3.01), 0xE3130A01, 1); verts(44, quad(1, 2, 3.01, 0.2))
    d3 = dec(5, 0x8003, (1, 2, 3.02), 0xE3130A01, 1); verts(48, quad(1, 2, 3.02, 0.2))
    rs = []
    for fr in range(2):
        newwin(); rs.append((call(d1, 40, 4), call(d2, 44, 4), call(d3, 48, 4)))
    check('stacking limit identical on computed (frame 1) and cached (frame 2) boxes', rs == [(0, 0, 1), (0, 0, 1)], )
    # a new decal in slot 3 (new salt, other position): recomputed, not the old box
    m1 = E.r32(S['OCC_dch_miss'])
    d1b = dec(3, 0x8004, (50, 60, 70), 0xE3130A01, 1); verts(40, quad(50, 60, 70, 0.2))
    newwin(); rb = (call(d1b, 40, 4), call(d2, 44, 4), call(d3, 48, 4))
    check('slot reused (salt / position changed) -> recomputed; the old spot now has 2 layers (none skipped)', E.r32(S['OCC_dch_miss']) == m1 + 1 and rb == (0, 0, 0))
    # rejected decal (300 units wide) cached as rejected
    d4 = dec(6, 0x8005, (0, 0, 0), 0xE3130A02, 1); verts(52, [(0, 0, 0), (300, 0, 0), (300, 1, 0), (0, 1, 0)])
    newwin(); call(d4, 52, 4); m2, h2 = E.r32(S['OCC_dch_miss']), E.r32(S['OCC_dch_hit'])
    newwin(); call(d4, 52, 4)
    check('a rejected decal stays rejected from the cache (no vertex pass)', E.r32(S['OCC_dch_miss']) == m2 and E.r32(S['OCC_dch_hit']) == h2 + 1)
    if 'OCC_dec_goff' in S:
        import random
        rnd = random.Random(7); tags = [0xE3130A01, 0xE3130A02, 0xE3130A03]
        ds = []
        for k in range(300):                           # clustered decals of mixed sizes / tags (some > grid sizes)
            cx, cy, cz = rnd.choice([(0, 0, 0), (3.1, -2, 1), (-7.9, 4, -0.5), (1.99, 1.99, 1.99)])
            sz_ = rnd.choice([0.1, 0.12, 0.15, 0.9, 1.0, 1.2, 1.4, 1.9, 2.5])
            px, py, pz = cx + rnd.uniform(-0.6, 0.6), cy + rnd.uniform(-0.6, 0.6), cz + rnd.uniform(-0.2, 0.2)
            first = 100 + 4 * k
            d_ = dec(10 + k, 0x9000 + k, (px, py, pz), rnd.choice(tags[:2]), 1); verts(first, quad(px, py, pz, sz_))
            ds.append((d_, first))
        res = {}
        for goff in (1, 0, 1, 0):
            E.w32(S['OCC_dec_goff'], goff); newwin()
            res.setdefault(goff, []).append([call(d_, f_, 4) for d_, f_ in ds])
        same = res[0][0] == res[1][0] and res[0][1] == res[1][1] and res[0][0] == res[0][1]
        check('stacking hash grid: same verdicts as the linear pass (300 clustered decals, %d skipped)' % sum(res[0][0]), same and 5 < sum(res[0][0]) < 280); print('    skipped linear / grid / grid:', sum(res[1][0]), sum(res[0][0]), sum(res[0][1]))
        E.w32(S['OCC_dec_goff'], 0)
    E.w32(S['OCC_dch_off'], 1); m3 = E.r32(S['OCC_dch_miss']); newwin(); call(d1b, 40, 4)
    check('dch_off 1: cache bypassed', E.r32(S['OCC_dch_miss']) == m3 + 1); E.w32(S['OCC_dch_off'], 0)
print('== task 147e: culler CPU track (golden results of the object-level tests + instruction benches)')
# Two fresh windows (the BENCH occluders: 2000 triangles; the written-span section's sparse set: 40 small triangles + a low
# wall), hi-Z built, camera at the origin looking +x. In each: random decals
# (occ_decal: the 8-corner world-box test), particle spheres (occ_ptl_pre, site 0) and object spheres with partial rects
# (occ_obj_rect), temporal skip off (every test runs). GOLD147 = CRC of every result (+ rect) and the occ_st counters the
# tests move, captured on the pre-147e build (branch base b9b63229, release): 147e's changes must leave them identical
# (bit-identical SSE box projection, no new culls). The BENCH lines are the per-test instruction counts for the task table.
import zlib as _zl7
def _ost147(n_): return S['OCC_occ_st'] + 4 * _onm.index(n_)
def _ctr147(): return [E.r32(_ost147(n_)) for n_ in ('frust', 'decn', 'decocc', 'decrej', 'ptln', 'ptlocc', 'otests', 'occl', 'ppart', 'pkeep')]
E.mu.mem_write(0x2FC6C8, F(0, 0, 0, 1, 0, 0, 0, 0, 1)); E.mu.mem_write(0x2FC6EC, b'\0')
vt_set(0); E.w32(S['g_occ_mm_l'], 1)
_c7lo, _c7hi = S['OCC_VA'], S['OCC_VA'] + S['OCC_SIZE'] - 1   # (the whole C module)
def _bench147(fn):                                     # (instructions in the C module, result of fn); PROF147=1: per function
    if os.environ.get('PROF147'):
        import bisect
        pf_ = {}
        def _c7(uc, a_, sz, u): pf_[a_] = pf_.get(a_, 0) + 1
        hk_ = E.mu.hook_add(UC_HOOK_CODE, _c7, begin=_c7lo, end=_c7hi); r_ = fn(); E.mu.hook_del(hk_)
        sy_ = sorted((v, k) for k, v in S.items() if _c7lo <= v <= _c7hi); ks_ = [v for v, k in sy_]; ag_ = {}
        for a_, n_ in pf_.items(): nm_ = sy_[bisect.bisect_right(ks_, a_) - 1][1]; ag_[nm_] = ag_.get(nm_, 0) + n_
        print('    PROF147 %s:' % fn.__name__, sorted(ag_.items(), key=lambda x: -x[1])[:8])
        return sum(pf_.values()), r_
    hh_ = uc_native.counter(E.mu, _c7lo, _c7hi); r_ = fn(); n_ = hh_.n; hh_.remove(); return n_, r_
r147 = random.Random(1470)
dq147 = []                                             # decals: 400 random quads (centres in front of, beside and behind
for k in range(400):                                   # the camera; 0.05 .. 4 units; random orientation)
    cx, cy, cz = r147.uniform(-4, 70), r147.uniform(-40, 40), r147.uniform(-16, 16); s_ = r147.uniform(0.05, 4.0)
    u_ = [r147.uniform(-1, 1) for _ in range(3)]; w_ = [r147.uniform(-1, 1) for _ in range(3)]
    pts = [tuple(c_ + s_ * (a_ * uu + b_ * ww) for c_, uu, ww in zip((cx, cy, cz), u_, w_)) for a_, b_ in ((-.5, -.5), (.5, -.5), (.5, .5), (-.5, .5))]
    first = 2000 + 4 * k
    d_ = dec(400 + k, 0xA000 + k, (cx, cy, cz), 0xE3130A07, 1); verts(first, pts)
    dq147.append((d_, first))
pq147 = [((r147.uniform(-3, 70), r147.uniform(-40, 40), r147.uniform(-16, 16)), r147.uniform(0.01, 1.5)) for _ in range(400)]
oq147 = [(r147.uniform(-3, 70), r147.uniform(-30, 30), r147.uniform(-12, 12), r147.uniform(0.2, 4)) for _ in range(300)]
PP147 = 0x80EF0400; DO147 = 0x80EF0800; RC147 = 0x80EF0900; VP147 = 0x80EF0980
E.mu.mem_write(VP147, struct.pack('<4i', 0, 0, 1280, 720)); E.mu.mem_write(DO147, bytes(0x60))
def _decals147(): return [(E.call(S['OCC_occ_decal'], args=(d_, f_, 4, 1)), E.mu.reg_read(UC_X86_REG_EAX))[1] for d_, f_ in dq147]
def _ptl147():                                         # site 0 (particles_render): world sphere before the call
    out_ = []
    for p_, sz_ in pq147:
        E.mu.mem_write(PP147, F(*p_))
        E.call(S['OCC_occ_ptl_pre'], args=(PP147, struct.unpack('<I', F(sz_))[0], struct.unpack('<I', F(0.1))[0])); out_.append(E.mu.reg_read(UC_X86_REG_EAX))
    return out_
def _obj147():                                         # object sphere + partial scissor rect
    out_ = []
    for o_ in oq147:
        E.mu.mem_write(DO147 + 0x50, F(*o_)); E.mu.mem_write(RC147, bytes(16))
        E.call(S['OCC_occ_obj_rect'], args=(DO147, VP147, RC147)); out_.append((E.mu.reg_read(UC_X86_REG_EAX), E.mem(RC147, 16)))
    return out_
G147_NOW = []
for sc_name, sc_tris in (('dense', occl), ('sparse', sparse)):
    occ_frame_with(sc_tris); E.call(S['OCC_occ_hiz_build'])
    c0_ = _ctr147()
    E.w32(S['OCC_dch_off'], 1); newwin()
    n_dm, res_d = _bench147(_decals147)               # every decal: vertex pass + box test (cache bypassed)
    E.w32(S['OCC_dch_off'], 0); newwin(); _decals147(); newwin()
    n_dh, res_dh = _bench147(_decals147)               # cached boxes (the common case: a decal's box is reused while it lives)
    n_p, res_p = _bench147(_ptl147)
    n_o, res_o = _bench147(_obj147)
    c1_ = [b_ - a_ for a_, b_ in zip(c0_, _ctr147())]
    check('147e %s scene: window valid; cached-box decal results == computed-box results' % sc_name, E.r32(S['OCC_occ_valid']) == 1 and res_dh == res_d)
    G147_NOW += [_zl7.crc32(struct.pack('<400I', *res_d)), _zl7.crc32(struct.pack('<400I', *res_p)),
                 _zl7.crc32(b''.join(struct.pack('<I', r_) + rc_ for r_, rc_ in res_o)), _zl7.crc32(struct.pack('<10I', *c1_))]
    print('  147e %s: counters moved (frust decn decocc decrej ptln ptlocc otests occl ppart pkeep): %s' % (sc_name, c1_))
    print('  147e %s: hidden decals %d / 400, particles %d / 400, objects %d hidden %d partial / 300' % (sc_name, sum(res_d), sum(res_p), sum(1 for r_, _ in res_o if r_ == 1), sum(1 for r_, _ in res_o if r_ == 2)))
    print('  BENCH147 %s instructions: decal computed box %d, cached box %d; particle sphere %d; object rect %d (per test)' % (sc_name, n_dm // 400, n_dh // 400, n_p // 400, n_o // 300))
    # #339 S2: obj_rect0 is a sampled LEAF (D-arch-93 q3): 40 objects straight ahead reach the hi-Z scan; every call is counted, call 0, 8, 16 ... is timed (two rdtsc each)
    from pf_ids import qid as _qid
    qr_ = _qid(S, 'CULL_RECT'); cn_, cy_ = S['OCC_pf_cnt'] + 4 * qr_, S['OCC_pf_cyc'] + 4 * qr_
    f_ = S['OCC_occ_obj_rect']; f_end_ = min(v_ for v_ in S.values() if v_ > f_)
    ts_ = [0]
    def _rd339(uc, a_, sz, u):
        if bytes(uc.mem_read(a_, 2)) == bytes([0x0F, 0x31]): ts_[0] += 1
    E.w32(cn_, 0); E.w32(cy_, 0); vt_set(0)
    hk_ = E.mu.hook_add(UC_HOOK_CODE, _rd339, begin=f_, end=f_end_)
    for _ in range(40):
        E.mu.mem_write(DO147 + 0x50, F(20.0, 0.0, 0.0, 1.0)); E.mu.mem_write(RC147, bytes(16))
        E.call(S['OCC_occ_obj_rect'], args=(DO147, VP147, RC147))
    E.mu.hook_del(hk_)
    check('339 S2 %s scene: obj_rect0 counts every call exactly (40 -> pf_cnt[CULL_RECT] 40) and times calls 0, 8, 16, 24, 32 only (5 timed = 10 rdtsc)' % sc_name,
          E.r32(cn_) == 40 and ts_[0] == 10 and E.r32(cy_) > 0)
    E.w32(cn_, 0); E.w32(cy_, 0)
G147_NOW = tuple(G147_NOW)
print('  GOLDEN147 (dense: decals particles objects counters, sparse: same): (%s)' % ', '.join('0x%08x' % g_ for g_ in G147_NOW))
GOLD147 = (0x130caf17, 0xeed93129, 0x78287d9b, 0xf1ced8a2, 0x26a64b60, 0xf72bed6a, 0xb991d67c, 0x065c567a)   # pre-147e b9b63229 (r and t)
check('147e golden: decal / particle / object test results + counters identical to the pre-147e build', G147_NOW == GOLD147)
E.w32(S['g_occ_mm_l'], 0)
print('== Pentium III ISA (no SSE2+) over the whole mod source')
import subprocess
import json
from build import isa_flags
try: cave_ = isa_flags(json.load(open(os.path.splitext(sys.argv[1])[0] + '.json')))
except (OSError, KeyError, ValueError): cave_ = []
r = subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), '..', 'tools', 'check_isa.py')] + cave_, capture_output=True, text=True)
print('  ' + r.stdout.strip().replace('\n', '\n  '))
isa_ = [l_ for l_ in r.stdout.split('\n') if l_.startswith('ISA check:')]
why_ = isa_[0] if isa_ else 'check_isa did not finish (not an ISA finding): ' + ' | '.join(r.stderr.strip().split('\n')[-2:])[:300]
check('only MMX/SSE1 SIMD instructions' + ('' if r.returncode == 0 else ' - ' + why_), r.returncode == 0)
print('ALL OK' if ok_all else 'SOME CHECKS FAILED')
