#!/usr/bin/env python3
"""#330 rating builds (H720_RATE=<lever>, src/playtest/pt_rate.c): the REAL gov_step -> gov_frame (+ rate_apply) closed loop under a heavy GPU
and CPU load (the governor WANTS to shed every lever), the REAL present-side shb_tick with the pad bytes the asm writes (BACK + D-pad RIGHT /
LEFT clear OCC_shb_rb / OCC_shb_lb). Checks, on the build's rated lever: boot label + the pad slots taken at boot; BACK+RIGHT steps down and
BACK+LEFT up, clamped 0..max; the level the asm reads (gov_lv[] / gov_cl_lv[] / ip_on) IS the owner's step; every OTHER lever stays 0
(full quality); the label follows each change; and 20 s of overloaded governor frames afterwards (the governor ran: it counts its own
steps) leave the level where the owner put it. No call under test is stubbed (only dyn_set_level and the clocks, as emu_gov.py).
usage: emu_rate.py build.xbe build.map   (a build made with H720_RATE=<lever> ... --playtest --owner-test)"""
import sys, os, struct, math, random, re
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
_syms = os.path.splitext(sys.argv[2])[0] + '.syms'
for _l in open(_syms):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
E.call(S['apply_static_patches'])
ok_all = True
def check(name, cond, info=''):
    global ok_all
    ok_all &= bool(cond); print('  %-100s %s %s' % (name, 'OK' if cond else 'FAIL', info if not cond else ''))
if 'OCC_rate_step' not in S:
    check('this is a rating build (OCC_rate_step present)', False); print('FAILURES'); sys.exit(1)
TPU = 1400; PER = 16.683
E.w32(S['OCC_gov_tsc_us'], TPU)
E.mu.mem_write(0x2DEA24, struct.pack('<H', 0)); E.w32(S['g_loading_override'], 0)
E.mu.mem_write(S['g_gov_en'], b'\1')
def _dsl(a):
    h = E.mu.reg_read(UC_X86_REG_EAX); h = max(E.r32(S['g_dyn_minH']), min(E.r32(S['g_dyn_maxH']), h))
    E.w32(S['g_dyn_H'], h); return 0
E.stubs[S['dyn_set_level']] = ('dyn_set_level', 0, _dsl)
tsc = [0]; tick = [1000]
E.stubs[S['dyn_clock']] = ('clock', 0, lambda a: tsc[0] & 0xFFFFFFFF)
E.stubs[0x013030] = ('GetTickCount', 0, lambda a: int(tick[0]) & 0xFFFFFFFF)
# DYNAMIC RESOLUTION 720 -> 360 (10 steps), every option on (ADAPTIVE QUALITY: all levers allowed)
E.w32(S['g_res_cur'], 6); E.w32(S['g_res_pending'], 0xFFFFFFFF); E.w32(S['g_dyn_test'], 0); E.w32(S['g_dyn_force'], 0); E.w32(S['g_hy_active'], 0)
E.w32(S['g_dyn_maxH'], 720); E.w32(S['g_dyn_minH'], 360); E.w32(S['g_dyn_H'], 720); E.w32(S['OCC_gov_policy'], 1)
E.w32(S['g_dyn_fps'], 30); E.call(S['OCC_gov_reset'])
# GEAA is rated with ADAPTIVE QUALITY OFF (the lever must work without it: rate_apply sets its allow bit); every other lever with all options on
AQ = 0 if 'geaa' in os.path.basename(sys.argv[1]) else 0x7f
E.mu.mem_write(S['g_popts_on'], bytes([AQ])); E.mu.mem_write(S['g_popts_mask'], b'\x7f'); E.call(S['popts_update'])
E.mu.mem_write(S['g_occ_on'], b'\0'); E.mu.mem_write(S['set_fps'], bytes([0]))
E.w32(S['OCC_ip_on'], 1)
# the REAL asm interpolation wrapper (ip_tick_wrap: ip_on = the byte it reads): only its callees are stubbed (snapshot, xmm save / restore, tick tail)
for _n in ('OCC_ip_tick', 'occ_xsave', 'occ_xrest', 'OCC_fa_s_tick'): E.stubs[S[_n]] = (_n, 0, lambda a: 0)
def ip_wrap():
    E.w32(S['OCC_ip_on'], 0xdead); E.call(S['ip_tick_wrap']); return E.r32(S['OCC_ip_on'])

LEV_IP = os.path.basename(sys.argv[1]).startswith('r330ip')
GL = {'RAD': 2, 'DEC': 4, 'RES': 5, 'SHD': 6, 'GEAA': 7}; CL = {'PTL': 1, 'TL': 2, 'AI': 3}
def levels():
    d = {n: E.r32(S['OCC_gov_lv'] + 4 * i) for n, i in GL.items()}
    d.update({n: E.r32(S['OCC_gov_cl_lv'] + 4 * i) for n, i in CL.items()})
    d['IP'] = (1 - ip_wrap()) if LEV_IP else 0    # ip_on as the real asm wrapper sets it (1 = full quality)
    d['LTRI'] = E.r32(S['OCC_gov_lv'] + 4)
    return d
ABS = 0x80E1D000; orig = [0x1111, 0x2222, 0x3333, 0x4444]
E.mu.mem_write(ABS, struct.pack('<4I', *orig))
def label():
    t = E.mem(S['OCC_shb_ltext'], 160); return ''.join(chr(c) for c in struct.unpack('<80H', t)).split('\0')[0]
def pad(which):                                       # BACK + D-pad: the asm clears the slot byte at the press; the next present_hook runs shb_tick
    E.mu.mem_write(S[which], b'\0'); E.call(S['OCC_shb_tick'], args=(ABS,))

def dynH(): return E.r32(S['g_dyn_H'])
def frame_model(h, t): return (24.0, 8 + 40 * (h / 720.0) ** 2)      # CPU 24 ms, GPU 48 ms at 720: over a 30 fps target on both sides
rng = random.Random(3); t_now = [0.0]
def run(secs, ticks=True):
    end = t_now[0] + secs * 1000.0
    while t_now[0] < end:
        h = E.r32(S['g_dyn_H']); cpu, g = frame_model(h, t_now[0] / 1000.0)
        frame = max(PER * 2, math.ceil(max(cpu, g) / PER - 1e-9) * PER); gw = max(0.0, min(frame - max(cpu, PER * 2), frame - cpu))
        E.w32(S['g_wait_all'], (E.r32(S['g_wait_all']) + int((frame - cpu) * 1000 * TPU)) & 0xffffffff)
        E.w32(S['g_gw_gpu'], (E.r32(S['g_gw_gpu']) + int(gw * 1000 * TPU)) & 0xffffffff)
        E.w32(S['g_gpu_fr_us'], int(g * (1.0 + 0.05 * (rng.random() * 2 - 1)) * 1000))
        E.call(S['gov_step'], eax=int(frame * 1000 * TPU))
        if ticks: E.call(S['OCC_shb_tick'], args=(ABS,))      # present_hook calls it once per frame, after the governor
        t_now[0] += frame
def acted(): return E.r32(S['OCC_gov_probes']) + E.r32(S['OCC_gov_cs_changes']) + E.r32(S['OCC_gov_res_changes'])

E.call(S['OCC_shb_tick'], args=(ABS,))
lab = label(); m = re.match(r'RATE (\w+) step (\d+)/(\d+)', lab)
check('boot: the label "RATE <lever> step n/max" is up at once (nothing pressed)', m is not None and m.group(2) == '0', lab)
LEV = m.group(1) if m else '?'
check('boot: the pad slots are taken (BACK+RIGHT / BACK+LEFT = our bytes), D-proc-26 boot-active',
      struct.unpack('<4I', E.mem(ABS, 16)) == (S['OCC_shb_rb'], S['OCC_shb_rlbl'], S['OCC_shb_lb'], S['OCC_shb_llbl']))
run(8)                                                  # the governor runs under overload before any press
MAX = E.r32(S['OCC_rate_n'])
print('  rated lever %s, max %d, governor acted (probes + cpu steps + res changes) %d in 8 s, levels %s' % (LEV, MAX, acted(), levels()))
check('the governor is live and WANTS to shed (it counted its own steps under the overload)', acted() > 0)
check('before any press: the rated lever is 0 and so is every other (full quality; the governor cannot move them)',
      all(v == 0 for v in levels().values()), levels())
check('the label follows (step 0/max)', label() == 'RATE %s step 0/%d' % (LEV, MAX), label())
check('max is the lever\'s own range (>= 1)', MAX >= 1, MAX)
seq = []
for k in range(MAX + 2):                                 # BACK + RIGHT: one reduction step down each, clamped at max
    pad('OCC_shb_rb'); run(1)
    seq.append((E.r32(S['OCC_rate_step']), levels()[LEV], label()))
want = [min(k + 1, MAX) for k in range(MAX + 2)]
check('BACK+RIGHT x %d: steps 1..max then clamped at max; the level the asm reads is the step each time' % (MAX + 2),
      [s[0] for s in seq] == want and [s[1] for s in seq] == want, seq)
check('label "RATE %s step n/%d" updated on each change' % (LEV, MAX), [s[2] for s in seq] == ['RATE %s step %d/%d' % (LEV, w, MAX) for w in want], [s[2] for s in seq])
check('every OTHER lever stayed 0 while the rated one moved', all(v == 0 for n, v in levels().items() if n != LEV), levels())
if LEV == 'GEAA':
    check('GEAA: at step %d > 0 the allow bit GBIT(GL_SEAM) = 0x100 is set in gov_allow with ADAPTIVE QUALITY off (the lever works without it)' % E.r32(S['OCC_rate_step']),
          E.r32(S['OCC_rate_step']) > 0 and E.r32(S['OCC_gov_allow']) & 0x100, hex(E.r32(S['OCC_gov_allow'])))
pad('OCC_shb_lb'); run(1)
if LEV == 'RES': check('RES: at max the height the asm applied (g_dyn_H via dyn_set_level) is maxH - 36 * max', dynH() == 720 - 36 * (MAX - 1), dynH())
check('BACK+LEFT: one step up (max-1), level + label follow', E.r32(S['OCC_rate_step']) == MAX - 1 and levels()[LEV] == MAX - 1 and label() == 'RATE %s step %d/%d' % (LEV, MAX - 1, MAX), (levels(), label()))
for _ in range(MAX + 2): pad('OCC_shb_lb')
run(1)
check('BACK+LEFT clamps at 0 (full quality)', E.r32(S['OCC_rate_step']) == 0 and levels()[LEV] == 0)
if LEV == 'RES': check('RES: back at step 0 the height is restored to maxH (dyn_set_level)', dynH() == 720, dynH())
if LEV == 'IP':
    check('IP: asm ip_tick_wrap leaves ip_on == 1 at step 0', ip_wrap() == 1)
    pad('OCC_shb_rb'); run(1); check('IP: asm ip_tick_wrap leaves ip_on == 0 at step 1 (interpolation off)', ip_wrap() == 0)
    pad('OCC_shb_lb'); run(1); check('IP: back to step 0: ip_on == 1', ip_wrap() == 1)
if LEV == 'GEAA': check('GEAA: ADAPTIVE QUALITY is OFF in this check (g_popts_on == 0)', E.mu.mem_read(S['g_popts_on'], 1)[0] == 0)
for _ in range(2): pad('OCC_shb_rb')
a0 = acted(); STEP = E.r32(S['OCC_rate_step']); run(20)
print('  held at step %d for 20 s of overloaded frames: governor acted %d more times, level now %d' % (STEP, acted() - a0, levels()[LEV]))
check('20 s overloaded after the owner set step %d: the governor (still acting) never moves the lever, nothing else moves either' % STEP,
      acted() > a0 and levels()[LEV] == STEP and E.r32(S['OCC_rate_step']) == STEP and all(v == 0 for n, v in levels().items() if n != LEV), levels())
print('OK' if ok_all else 'FAILURES'); sys.exit(0 if ok_all else 1)
