#!/usr/bin/env python3
"""BUG-018: governor resolution eligibility, smoothing, bounded / symmetric steps, the GPU busy estimate (limiter point +
Present-side time) and the legacy dyn_tick gate. Game-time closed loop: every frame the model gives the CPU busy time and
the true GPU time at the current render height; the harness derives the vsync-quantised frame, the CPU's wait on the
GPU (BlockOnTime) and the limiter / vblank slack, and feeds gov_step (+ dyn_tick for the legacy controller) like the
console does. The GPU ESTIMATE the governor sees is the true time x a per-window error (HW 10-26: consecutive 0.5 s
windows 15 -> 36 ms at one size). Deterministic: seeded RNG + the emulator's virtual TSC.
usage: emu_gov.py build.xbe build.map"""
import sys, os, struct, math, random, re, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
_syms = os.path.splitext(sys.argv[2])[0] + '.syms'
if not os.path.exists(_syms): sys.exit('emu_gov: %s missing (tools/build.py writes <tag>.syms next to <tag>.map)' % _syms)
for _l in open(_syms):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
for _l in open(sys.argv[2]):
    _m = re.match(r'\s*([0-9A-Fa-f]{8})\s+(\w+_SLOT0)\s*$', _l)
    if _m: S.setdefault(_m.group(2), int(_m.group(1), 16))
E.call(S['apply_static_patches'])
ok_all = True
def check(name, cond, info=''):
    global ok_all
    ok_all &= bool(cond); print('  %-92s %s %s' % (name, 'OK' if cond else 'FAIL', info))
if 'OCC_gov_gpu_lim' not in S:
    print('  (no BUG-018 governor in this build)'); check('BUG-018 symbols present (gov_gpu_lim)', False); print('FAILURES'); sys.exit(1)

TPU = 1400                                           # TSC per us (1.4 GHz)
PER = 16.683                                         # ms per refresh (vsync)
E.w32(S['OCC_gov_tsc_us'], TPU)
E.mu.mem_write(0x2DEA24, struct.pack('<H', 0)); E.w32(S['g_loading_override'], 0)
E.mu.mem_write(S['g_gov_en'], b'\1')
dsl = []
def _dsl(a):
    h = E.mu.reg_read(UC_X86_REG_EAX); h = max(E.r32(S['g_dyn_minH']), min(E.r32(S['g_dyn_maxH']), h))
    dsl.append(h); E.w32(S['g_dyn_H'], h); return 0
E.stubs[S['dyn_set_level']] = ('dyn_set_level', 0, _dsl)
tsc = [0]; tick = [1000]
E.stubs[S['dyn_clock']] = ('clock', 0, lambda a: tsc[0] & 0xFFFFFFFF)
E.stubs[0x013030] = ('GetTickCount', 0, lambda a: int(tick[0]) & 0xFFFFFFFF)
def H(): return E.r32(S['g_dyn_H'])
def dyn_on(H0=720, maxH=720, minH=360, policy=1, fps60=0):
    E.w32(S['OCC_gov_tsc_us'], TPU)
    E.w32(S['g_res_cur'], 6); E.w32(S['g_res_pending'], 0xFFFFFFFF); E.w32(S['g_dyn_test'], 0); E.w32(S['g_dyn_force'], 0)
    E.w32(S['g_hy_active'], 0)
    E.w32(S['g_dyn_maxH'], maxH); E.w32(S['g_dyn_minH'], minH); E.w32(S['g_dyn_H'], H0); E.w32(S['OCC_gov_policy'], policy)
    E.w32(S['g_dyn_fps'], 60 if fps60 else 30); E.w32(S['g_dyn_up_wait'], 2); E.w32(S['g_dyn_good'], 0); E.w32(S['g_dyn_probe'], 0)
    E.w32(S['g_dyn_n'], 0); E.w32(S['g_dyn_sum'], 0); E.w32(S['g_dyn_skip'], 0); E.mu.mem_write(S['g_dyn_valid'], b'\0')
    E.call(S['OCC_gov_reset']); E.w32(S['OCC_gov_lv'] + 20, (maxH - H0) // 36); del dsl[:]
    E.mu.mem_write(S['g_popts_on'], b'\0'); E.mu.mem_write(S['g_popts_mask'], b'\x7f'); E.call(S['popts_update'])   # AQ off: only the size moves (gov8j)
    E.mu.mem_write(S['g_occ_on'], b'\0'); E.mu.mem_write(S['set_fps'], bytes([fps60]))
def hy_of(h): p = (h / 720.0) ** 2; return (5.0 + 6.0 * p) if h < 720 else 0.0   # the two-pass upscale below the max (HW-like)

def run(secs, model, fps60=0, legacy=False, seed=1, est_err=None, log=None, hook=None):
    """model(h, t) -> (cpu_ms, gpu_true_ms incl. upscale); est_err(rng) -> per-window factor on the estimate.
    Returns per-frame records (t, H, frame_ms)."""
    rng = random.Random(seed); t = 0.0; recs = []; f_w = 1.0; next_w = 0.0
    tgt = PER * (1 if fps60 else 2)
    while t < secs * 1000.0:
        h = H(); cpu, g = model(h, t / 1000.0)
        if t >= next_w: f_w = est_err(rng) if est_err else 1.0; next_w = t + 500.0
        frame = max(tgt, math.ceil(max(cpu, g) / PER - 1e-9) * PER)
        if g > max(cpu, tgt): gw = frame - max(cpu, tgt)                # the CPU blocks on the GPU (push buffer / flip)
        else: gw = rng.random() * 1.9                                    # pipelined waits (HW: 0-1.9 ms at the cap)
        gw = min(gw, frame - cpu)
        est = g * f_w * (1.0 + 0.06 * (rng.random() * 2 - 1))
        E.w32(S['OCC_gov_hy_us'], int(hy_of(h) * 1000))
        E.w32(S['g_wait_all'], (E.r32(S['g_wait_all']) + int((frame - cpu) * 1000 * TPU)) & 0xffffffff)
        E.w32(S['g_gw_gpu'], (E.r32(S['g_gw_gpu']) + int(gw * 1000 * TPU)) & 0xffffffff)
        E.w32(S['g_gpu_fr_us'], int(est * 1000))
        if hook: hook(len(recs))                                         # task 036: per-frame extra inputs (GPU phases)
        E.call(S['gov_step'], eax=int(frame * 1000 * TPU))
        if legacy:
            tsc[0] += int(frame * 1000 * TPU); tick[0] += frame; E.call(S['dyn_tick'])
        t += frame; recs.append((t / 1000.0, h, frame))
    return recs
def changes(recs): return sum(1 for a, b in zip(recs, recs[1:]) if a[1] != b[1])
def steps(recs): return [abs(a[1] - b[1]) // 36 for a, b in zip(recs, recs[1:]) if a[1] != b[1]]
def gaps(recs):               # game seconds between consecutive size changes
    ts = [b[0] for a, b in zip(recs, recs[1:]) if a[1] != b[1]]
    return [y - x for x, y in zip(ts, ts[1:])]
def bounded(recs, top=720):   # gov.c GR_MAXSTEP 3 per decision; GR_MAXOFF 6 for a move off / onto the max (no upscale there)
    return all(abs(a[1] - b[1]) // 36 <= (6 if top in (a[1], b[1]) else 3) for a, b in zip(recs, recs[1:]))
def fps(recs): return len(recs) / (recs[-1][0] - recs[0][0] + recs[0][2] / 1000.0)
def windows_lim(): return E.r32(S['OCC_gov_gpu_lim']), E.r32(S['OCC_gov_gpu_why'])

# ---- HW-like noise (b30 pta2, 10-26): window estimate swings 15 -> 36 ms at one size
hw_err = lambda r: r.choice([0.65, 0.8, 0.9, 1.0, 1.0, 1.05, 1.15, 1.3, 1.45])

print('== BUG-018 1: FRAME RATE 30, capped with limiter slack, noisy GPU estimate (HW b30 pta2 shape)')
dyn_on()
b30 = lambda h, t: (10.8, 2.5 + 19.5 * (h / 720.0) ** 2 + hy_of(h))   # true GPU 22 ms at 720 (fits 33.3), CPU 10.8
recs = run(120, b30, est_err=hw_err)
lim, why = windows_lim()
print('  120 s: size changes %d (%.1f / min), min H %d, fps %.1f, last window slack %.1f ms why %d, med %.1f ms'
      % (changes(recs), changes(recs) / 2.0, min(r[1] for r in recs), fps(recs), E.r32(S['OCC_gov_slack_us']) / 1000.0, why, E.r32(S['OCC_gov_gpu_med']) / 1000.0))
check('1: capped at 30 with limiter slack: no resolution cut in 120 s (H stays 720)', min(r[1] for r in recs) == 720 and changes(recs) == 0)
check('1: evidence = capped (GE_CAPPED), not GPU-limited', lim == 0 and why == 4)
dyn_on(H0=432)
recs = run(60, b30, est_err=hw_err)
ups = steps(recs)
print('  from 432 (where HW sat): heights %s, steps %s' % (sorted(set(r[1] for r in recs)), ups))
check('1b: from 432 the size climbs back to 720 (no cut on the way), bounded steps (3; 6 onto the max)', H() == 720 and all(r2[1] >= r1[1] for r1, r2 in zip(recs, recs[1:])) and bounded(recs))
t720 = next(r[0] for r in recs if r[1] == 720)
check('1b: ... within 5 s (3 steps per decision, not one per 1-8 s)', t720 <= 5.0, '(%.1f s)' % t720)

print('== BUG-018 2: genuinely GPU-bound at 30 (40 ms at 720p) -> cuts and settles')
dyn_on()
gb = lambda h, t: (12.0, 6 + 34 * (h / 720.0) ** 2 + hy_of(h))
recs = run(60, gb, est_err=lambda r: r.uniform(0.92, 1.08))
g_end = gb(H(), 0)[1]; st = steps(recs)
t_in = next((r[0] for r in recs if gb(r[1], 0)[1] <= 30.67), None)
late = [r for r in recs if r[0] > 30]; ch_late = changes(late)
print('  heights %s, steps %s, in band after %s s, end %d (GPU %.1f ms), changes after 30 s %d, fps last 30 s %.1f'
      % (sorted(set(r[1] for r in recs), reverse=True), st, t_in, H(), g_end, ch_late, fps(late)))
check('2: GPU-bound over with the CPU waiting on the GPU -> the size drops until the GPU fits (<= 92% of 33.3)', t_in is not None and g_end <= 30.67)
check('2: ... within 4 s, bounded steps (3 per decision; 6 off the max)', t_in <= 4.0 and bounded(recs))
check('2: ... not overshooting (GPU >= 70% of the target at the end) and settled (no change after 30 s, 30 fps)', g_end >= 23.3 and ch_late == 0 and fps(late) > 29.5)
recs = run(30, gb, est_err=hw_err, seed=7)
print('  same load, HW-like estimate noise: changes %d in 30 s, heights %s' % (changes(recs), sorted(set(r[1] for r in recs))))
check('2b: with the HW estimate noise (+-45%% windows) it stays near the fitting size (<= 10 changes / 30 s, never < 396)', changes(recs) <= 10 and min(r[1] for r in recs) >= 396)

print('== BUG-018 3: recovery after a transient (GPU spike 46 ms at 720 for 6 s, then 22 ms)')
dyn_on()
tr = lambda h, t: (11.0, (6 + 40 * (h / 720.0) ** 2 if 2 <= t < 8 else 2.5 + 19.5 * (h / 720.0) ** 2) + hy_of(h))
recs = run(30, tr, est_err=lambda r: r.uniform(0.92, 1.08))
dn = [abs(a[1] - b[1]) // 36 for a, b in zip(recs, recs[1:]) if b[1] < a[1]]
up = [abs(a[1] - b[1]) // 36 for a, b in zip(recs, recs[1:]) if b[1] > a[1]]
lo = min(r[1] for r in recs); t_lo = next(r[0] for r in recs if r[1] == lo)
t_back = next((r[0] for r in recs if r[0] > 8 and r[1] == 720), None)
print('  down steps %s, up steps %s, low %d at %.1f s, back at 720 at %s s' % (dn, up, lo, t_lo, t_back))
check('3: the spike cuts (bounded: 3 per decision, 6 off the max) ...', lo < 720 and bounded(recs))
check('3: ... and recovers to 720 after it at the same pace (within 6 s of the end)', t_back is not None and t_back <= 14.0)
g3 = gaps(recs)
check('3: every move waits GR_CONF = 2 windows at the size (>= ~1 s between size changes, both ways)', g3 and min(g3) >= 0.95, '(min %.2f s)' % min(g3))
check('3: ... with no cut after the spike ended (symmetric, no oscillation)', all(not (b[1] < a[1] and b[0] > 9.0) for a, b in zip(recs, recs[1:])))

print('== BUG-018 4: FRAME RATE 60, CPU-caused misses (CPU 14 ms, every 3rd frame 20 ms), GPU ~14.5 ms (noisy, often > 92%)')
for legacy in (False, True):
    dyn_on(policy=3 if legacy else 1, fps60=1)
    k = [0]
    def c60(h, t):
        k[0] += 1; return (20.0 if k[0] % 3 == 0 else 14.0, 2.0 + 12.5 * (h / 720.0) ** 2 + hy_of(h))
    recs = run(60, c60, fps60=1, legacy=legacy, est_err=lambda r: r.uniform(0.95, 1.15))
    lim, why = windows_lim()
    print('  %s: heights %s, changes %d, fps %.1f, evidence %d why %d' % ('legacy dyn_tick (policy 3)' if legacy else 'policy 1', sorted(set(r[1] for r in recs)), changes(recs), fps(recs), lim, why))
    check('4%s: no resolution collapse: the size never moves (missed vblanks are slack, the CPU does not wait on the GPU)' % ('b legacy dyn_tick' if legacy else ' policy 1'), changes(recs) == 0 and H() == 720 and lim == 0)

print('== BUG-018 5: legacy dyn_tick, genuinely GPU-bound at 60 (GPU 22 ms at 720) -> cuts, steps from the GPU estimate')
for legacy in (True,):
    dyn_on(policy=3 if legacy else 1, fps60=1)
    g60 = lambda h, t: (8.0, 4.0 + 18.0 * (h / 720.0) ** 2 + hy_of(h))
    recs = run(30, g60, fps60=1, legacy=legacy, est_err=lambda r: r.uniform(0.95, 1.05))
    st = steps(recs)
    print('  %s: heights %s, steps %s, end %d, fps last 10 s %.1f' % ('legacy' if legacy else 'policy 1', sorted(set(r[1] for r in recs), reverse=True), st, H(), fps([r for r in recs if r[0] > 20])))
    check('5%s: GPU-bound at 60 -> the size drops (<= 3 steps per decision)' % ('b legacy dyn_tick' if legacy else ' policy 1'), H() < 720 and st and max(st) <= 3)

print('== BUG-018 6: legacy dyn_tick at FRAME RATE 30 capped with slack (window 110% only from vsync jitter) -> no step')
dyn_on(policy=3)
k = [0]
def jit(h, t):
    k[0] += 1; return (10.8, 22.0 + (14.0 if k[0] % 4 == 0 else 0.0))    # every 4th frame a GPU hitch -> 50 ms frame
recs = run(30, jit, legacy=True)
print('  heights %s, changes %d, fps %.1f' % (sorted(set(r[1] for r in recs)), changes(recs), fps(recs)))
check('6: legacy: hitches that the CPU absorbs in the limiter (slack) do not step the size', changes(recs) == 0)

print('== BUG-018 6b: legacy dyn_tick (policy 3), GPU-bound at 30 (40 ms at 720): each cut on a post-cut estimate')
dyn_on(policy=3)
recs = run(40, gb, legacy=True, est_err=lambda r: r.uniform(0.95, 1.05))
mv6 = [(b[0], a[1], b[1]) for a, b in zip(recs, recs[1:]) if b[1] != a[1]]
dn6 = [m for k_, m in enumerate(mv6) if m[2] < m[1] and not (k_ and mv6[k_ - 1][2] > mv6[k_ - 1][1])]   # cuts (not a failed probe's undo)
g6 = [y[0] - x[0] for x, y in zip(dn6, dn6[1:])]
print('  cuts (t, from, to) %s, end %d (GPU %.1f ms), gov_gpu_med %.1f ms' % ([(round(t, 2), f, t_) for t, f, t_ in dn6][:8], H(), gb(H(), 0)[1], E.r32(S['OCC_gov_gpu_med']) / 1000.0))
check('6b: legacy cuts at least 2 governor windows apart (gov_res_cut_ok: the estimate re-measured at the new size)', len(dn6) >= 1 and all(x >= 0.95 for x in g6), [round(x, 2) for x in g6])
check('6b: ... and settles in band without overshooting below the size that fits (GPU <= 33.3, >= 70%% of it)', gb(H(), 0)[1] <= 33.37 and gb(H(), 0)[1] >= 23.3, H())
print('== BUG-018 6c: policy 2 (frame history) capped at 30 with slack + HW-like noise -> no cut')
dyn_on(policy=2)
recs = run(60, b30, est_err=hw_err)
print('  heights %s, changes %d' % (sorted(set(r[1] for r in recs)), changes(recs)))
check('6c: policy 2 cuts are gated by the same evidence (no cut while capped with slack)', min(r[1] for r in recs) == 720)
print('== task 036: ADAPTIVE QUALITY first - the light radius goes before the size (with / without DYNAMIC RESOLUTION)')
RAD = lambda: E.r32(S['OCC_gov_lv'] + 8)
def aq_on():                                         # ADAPTIVE QUALITY on (menu), every PERF OPT in the mask
    E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], b'\xff'); E.call(S['popts_update'])
def lights(dyn_ms, spec_ms):                         # the light passes at radius level r cost x ((8 - r) / 8)^2 (area)
    return lambda: (dyn_ms + spec_ms) * ((8 - RAD()) / 8.0) ** 2
def phase_feed(dyn_ms, spec_ms, obj_ms=9.0, omni=2, oa=250, sa=0):  # a full-marker sample every 8th frame (gov3): LIGHTS (6), SPL (10), OBJ (3)
    def f(k):                                        # (+ per frame: omni passes drawn, their screen area (1024 = viewport) oa each x the
        a0 = ((8 - RAD()) / 8.0) ** 2                #  radius area factor, and the spot passes' area sa: the radius scales omni lights only)
        if 'OCC_gov_omni' in S:
            E.w32(S['OCC_gov_omni'], E.r32(S['OCC_gov_omni']) + omni)
            E.w32(S['OCC_gov_oarea'], E.r32(S['OCC_gov_oarea']) + int(omni * oa * a0)); E.w32(S['OCC_gov_sarea'], E.r32(S['OCC_gov_sarea']) + sa)
        if k % 8: return
        a = ((8 - RAD()) / 8.0) ** 2
        for i in range(25): E.w32(S['OCC_gov_ph'] + 4 * i, 0)
        E.w32(S['OCC_gov_ph'] + 4 * 6, int(dyn_ms * a * 1000)); E.w32(S['OCC_gov_ph'] + 4 * 10, int(spec_ms * a * 1000))
        E.w32(S['OCC_gov_ph'] + 4 * 3, int(obj_ms * 1000)); E.w32(S['OCC_gov_ph_new'], 1)
    return f
def run_aq(secs, model, feed, **kw):                 # per-frame (t, H, frame, radius level)
    out = []
    def hk(k):
        feed(k); out.append(RAD())
    recs = run(secs, model, hook=hk, **kw)
    return [r + (out[i],) for i, r in enumerate(recs)]
L36 = lights(1.2, 0.6)                               # 1.8 ms of light passes at 720 (the radius step's estimate ~0.4 ms:
                                                     # below the gov10e significance 0.67 ms - before task 036 it never moved)
gl36 = lambda h, t: (12.0, 6 + 30 * (h / 720.0) ** 2 + hy_of(h) + L36())       # 37.8 ms at 720 (113%: no panic)
dyn_on(); aq_on()
recs = run_aq(30, gl36, phase_feed(1.2, 0.6), est_err=lambda r: r.uniform(0.95, 1.05))
cut = next((r for r in recs if r[1] < 720), None)
t4 = next((r[0] for r in recs if r[3] == 4), None)
print('  dyn on, GPU-bound 37.8 ms at 720 with 1.8 ms of lights: radius 4 at %s s, first size cut at %s s (radius then %s), end H %d radius %d'
      % (t4 and round(t4, 2), cut and round(cut[0], 2), cut and cut[3], H(), RAD()))
check('36-1: the light radius sheds although each step is below the significance threshold (lights draw >= 1% of the target)', t4 is not None)
check('36-1: ... ALL the way (radius x 0.5) BEFORE the first resolution cut', cut is not None and cut[3] == 4 and t4 is not None and t4 <= cut[0])
check('36-1: ... in <= 3 s (one radius step per window), and the size still fits the GPU afterwards (<= 92%)', t4 is not None and t4 <= 3.0 and gl36(H(), 0)[1] <= 30.67)
check('36-1: the radius is kept while the size moves (never back below 4 while over)', t4 is not None and all(r[3] == 4 for r in recs if r[0] >= t4))
print('  restore: the load drops (GPU 22 ms at 720 + lights)')
lo36 = lambda h, t: (12.0, 2.5 + 17.5 * (h / 720.0) ** 2 + hy_of(h) + L36())
recs2 = run_aq(40, lo36, phase_feed(1.2, 0.6), est_err=lambda r: r.uniform(0.95, 1.05))
fr = next((r for r in recs2 if r[3] < 4), None)
print('  size back at 720 at %s s, first radius step back at %s s (H then %s), end H %d radius %d'
      % (next((round(r[0], 2) for r in recs2 if r[1] == 720), None), fr and round(fr[0], 2), fr and fr[1], H(), RAD()))
check('36-2: restore order: the size returns to the max FIRST, the radius only at the max size (AQ: first to go, last back)', fr is not None and fr[1] == 720 and all(r[3] == 4 for r in recs2 if r[1] < 720))
check('36-2: ... and the radius is fully restored once the load is gone', RAD() == 0 and H() == 720)

dyn_on(); aq_on()
recs = run_aq(30, gl36, phase_feed(1.2, 0.6), est_err=hw_err, seed=5)
cut = next((r for r in recs if r[1] < 720), None)
print('  same scene, HW-like estimate noise (+-45%% windows): first cut at %s s with radius %s, radius levels after it %s'
      % (cut and round(cut[0], 2), cut and cut[3], sorted(set(r[3] for r in recs if cut and r[0] >= cut[0]))))
check('36-1b: with the HW window noise the radius is still at its max before the first size cut, and stays there', cut is not None and cut[3] == 4 and all(r[3] == 4 for r in recs if r[0] >= cut[0]))

dyn_on(); aq_on(); E.w32(S['g_res_cur'], 2)         # DYNAMIC RESOLUTION off (a fixed mode): no resolution lever
recs = run_aq(20, lambda h, t: (12.0, 32.7 + L36()), phase_feed(1.2, 0.6), est_err=lambda r: r.uniform(0.95, 1.05))   # (106b: 37.8 -> 34.5 ms: in
t4 = next((r[0] for r in recs if r[3] == 4), None)                                    #  reach - 34.5 - 1.7 ms of radius gain < 33.3; 37.8 is not: 36-3b)
print('  dyn OFF, GPU-bound 34.5 ms with 1.8 ms of lights: radius 4 at %s s, allow 0x%x, end radius %d' % (t4 and round(t4, 2), E.r32(S['OCC_gov_allow']), RAD()))
check('36-3: without DYNAMIC RESOLUTION the light radius sheds too (to x 0.5 within 3 s) and stays (kept)', t4 is not None and t4 <= 3.0 and RAD() == 4 and all(r[3] == 4 for r in recs if r[0] >= t4) and not (E.r32(S['OCC_gov_allow']) & 32))
dyn_on(); aq_on(); E.w32(S['g_res_cur'], 2)
recs = run_aq(20, lambda h, t: (12.0, 36.0 + L36()), phase_feed(1.2, 0.6), est_err=lambda r: r.uniform(0.95, 1.05))
print('  dyn OFF, GPU-bound 37.8 ms with 1.8 ms of lights (best reachable ~36 ms > 33.3): radius levels %s, out of reach %d, reach %.1f ms'
      % (sorted(set(r[3] for r in recs)), E.r32(S['OCC_gov_unr']), E.r32(S['OCC_gov_reach']) / 1000.0))
check('36-3b (106b): the same without the size and 37.8 ms: the target is out of reach -> the radius is not shed (or given back), settled '
      '(no change in the last 10 s), end 0', E.r32(S['OCC_gov_unr']) == 1 and RAD() == 0 and all(r[3] == 0 for r in recs if r[0] >= 10.0))

dyn_on(); aq_on()
recs = run_aq(30, gb, phase_feed(0.0, 0.0), est_err=lambda r: r.uniform(0.92, 1.08))
t_in = next((r[0] for r in recs if gb(r[1], 0)[1] <= 30.67), None)
print('  dyn on, no dynamic lights (scene 2 with AQ on): radius levels %s, in band after %s s' % (sorted(set(r[3] for r in recs)), t_in and round(t_in, 2)))
check('36-4: no light work -> the radius never moves and the size drops as before (in band within 4 s: no added delay)', all(r[3] == 0 for r in recs) and t_in is not None and t_in <= 4.0)

dyn_on(); aq_on()
gp36 = lambda h, t: (12.0, 8 + 36 * (h / 720.0) ** 2 + hy_of(h) + L36())       # 45.8 ms at 720 (137%: panic)
recs = run_aq(20, gp36, phase_feed(1.2, 0.6), est_err=lambda r: r.uniform(0.95, 1.05))
cut = next((r for r in recs if r[1] < 720), None); r4 = next((r for r in recs if r[3] == 4), None)
print('  dyn on, spike 45.8 ms (> 115%%): radius 4 at %s s, first cut at %s s (radius then %s)' % (r4 and round(r4[0], 2), cut and round(cut[0], 2), cut and cut[3]))
check('36-5 (106f: no spike shortcut, owner 11-16 20:38 the size always last): a spike over 115% keeps the GPU order - the radius reaches its max '
      'BEFORE the first size cut, the cut follows within 3.5 s', r4 is not None and cut is not None and cut[3] == 4 and r4[0] <= cut[0] and cut[0] <= 3.5)
check('36-5 (106g fast lane): ... the radius at its max and the size cut within 1 s of the spike (window path alone: ~3 s)', cut is not None and cut[0] <= 1.0, cut and cut[0])
dyn_on(); aq_on(); E.w32(S['OCC_gov_fast'], 0)                                  # the window path alone (pre-106g pace)
recs = run_aq(20, gp36, phase_feed(1.2, 0.6), est_err=lambda r: r.uniform(0.95, 1.05))
E.w32(S['OCC_gov_fast'], 1)
check('36-5 (window path, gov_fast 0): ... the radius walks one step per window (levels 1 / 2 / 3 seen: no jump to the max)', all(any(r[3] == v_ for r in recs) for v_ in (1, 2, 3)))

dyn_on(); aq_on()
recs = run_aq(30, gl36, phase_feed(1.2, 0.6, omni=0, sa=600), est_err=lambda r: r.uniform(0.95, 1.05))
cut = next((r for r in recs if r[1] < 720), None)
print('  dyn on, same 1.8 ms of light passes but SPOT lights only (flashlight): radius levels %s, first cut at %s s'
      % (sorted(set(r[3] for r in recs)), cut and round(cut[0], 2)))
check('36-6: spot-light work only (the radius cannot shrink a spot light) -> no radius step, the size takes the load as before', all(r[3] == 0 for r in recs) and cut is not None)
E.w32(S['g_res_cur'], 6)

# review r0 F2: a flashlight scene (big spot area) with ONE tiny omni pass (a muzzle flash): the radius has nothing to give
dyn_on(); aq_on()
recs_a = run_aq(30, gl36, phase_feed(1.2, 0.6, omni=1, oa=8, sa=500), est_err=lambda r: r.uniform(0.95, 1.05))
dyn_on(); aq_on()
recs_b = run_aq(30, gl36, phase_feed(1.2, 0.6, omni=0, sa=500), est_err=lambda r: r.uniform(0.95, 1.05))
ca = next((r[0] for r in recs_a if r[1] < 720), None); cb = next((r[0] for r in recs_b if r[1] < 720), None)
print('  flashlight + 1 tiny omni pass: radius levels %s, first cut %s s (no omni at all: %s s)' % (sorted(set(r[3] for r in recs_a)), ca and round(ca, 2), cb and round(cb, 2)))
check('36-7: spot-dominated light cost with a tiny omni pass -> the radius stays 0 and the size cuts as with no omni light', all(r[3] == 0 for r in recs_a) and ca is not None and cb is not None and abs(ca - cb) <= 0.3)
dyn_on(); aq_on()
recs_c = run_aq(30, gl36, phase_feed(1.2, 0.6, omni=2, oa=250, sa=100), est_err=lambda r: r.uniform(0.95, 1.05))
print('  omni-dominated (+ a little spot area): radius levels %s' % sorted(set(r[3] for r in recs_c)))
check('36-7: omni-dominated light cost (spot area a minor part) still sheds the radius to its max first', max(r[3] for r in recs_c) == 4)

# review r0 F1: CPU ~ GPU (stock-box b30 shape: CPU 31.5-33 ms, GPU ~32.6 ms at 720 incl. 1.8 ms of omni lights), HW window noise
print('== task 036 fix r1: no radius limit cycle when CPU ~ GPU (hysteresis on the CPU-bound give-back)')
def rad_changes(recs): return sum(1 for a, b in zip(recs, recs[1:]) if a[3] != b[3])
nb = lambda h, t: (32.25 + 0.75 * math.sin(t * 3.1), 6 + 24.8 * (h / 720.0) ** 2 + hy_of(h) + L36())
for _dyn in (True, False):
    tot = []; late = []
    for _seed in (1, 2, 3):
        dyn_on(); aq_on()
        if not _dyn: E.w32(S['g_res_cur'], 2)
        recs = run_aq(60, nb, phase_feed(1.2, 0.6), est_err=hw_err, seed=_seed)
        tot.append(rad_changes(recs)); late.append(rad_changes([r for r in recs if r[0] >= 10.0]))
    print('  dyn %s: radius changes per 60 s (seeds 1-3): %s, after the first 10 s: %s' % ('on' if _dyn else 'off', tot, late))
    check('F1: near-balanced CPU ~ GPU with HW noise, dyn %s: <= 4 radius changes per minute (the initial 0 -> 4 walk; before the fix 14-25) and none after 10 s' % ('on' if _dyn else 'off'), max(tot) <= 4 and max(late) == 0, (tot, late))
E.w32(S['g_res_cur'], 6)

print('== task 078c: the GEAA BUDGET is governor lever 7 (GL_SEAM): ADAPTIVE QUALITY only, its place in the order, the hybrid hook')
SEAML = lambda: E.r32(S['OCC_gov_lv'] + 28)
LV78 = lambda: [E.r32(S['OCC_gov_lv'] + 4 * i) for i in range(8)]
CLIP = lambda: E.r32(S['OCC_gov_cl_lv'])               # CL_IP (interpolation below 30 FPS off)
check('78-1: SEAM ADAPTIVE\'s symbols are gone (g_seam_adapt, seam_gov_cpu_us / gpu_us / gpu_n)',
      not any(k_ in S for k_ in ('OCC_g_seam_adapt', 'OCC_seam_gov_cpu_us', 'OCC_seam_gov_gpu_us', 'OCC_seam_gov_gpu_n')))
def seam_feed(left=1, mem=False, ip_ms=0.0, inner=None, cpu_ms=None, gpu_ms=None):
    """the budget's side every frame (seam_model.c sb_frame in the console): SEAM drew last frame (gov_sb_fn), something left to drop,
    memory pressure frames; optional gov10e interpolation meter (us of ip work per frame). Task 106b: the GEAA lever's OWN buckets - the hook's
    CPU (pf.c PQ_SEAM: pf_cyc[8], TSC) cpu_ms(level) and its AA span on the GPU (phase POST, 22, in the full-marker samples) gpu_ms(level) - as
    the console measures them; None = not fed (GEAA then has nothing to act on: the governor does not step it)"""
    def f(k):
        E.w32(S['OCC_gov_sb_fn'], E.r32(S['OCC_gov_pf_n'])); E.w32(S['OCC_gov_sb_left'], left)
        if mem: E.w32(S['OCC_gov_sb_memn'], E.r32(S['OCC_gov_sb_memn']) + 1)
        if ip_ms and CLIP() == 0: E.w32(S['OCC_gov_cyc_ip'], (E.r32(S['OCC_gov_cyc_ip']) + int(ip_ms * 1000 * TPU)) & 0xffffffff)
        if inner: inner(k)
        if cpu_ms: E.w32(S['OCC_pf_cyc'] + 32, (E.r32(S['OCC_pf_cyc'] + 32) + int(cpu_ms(SEAML()) * 1000 * E.r32(S['OCC_gov_tsc_us']))) & 0xffffffff)
        if gpu_ms and k % 8 == 0:
            if not inner:
                for i_ in range(25): E.w32(S['OCC_gov_ph'] + 4 * i_, 0)
            E.w32(S['OCC_gov_ph'] + 4 * 22, int(gpu_ms(SEAML()) * 1000)); E.w32(S['OCC_gov_ph_new'], 1)
    return f
G2 = lambda L: 2.0 * (7 - L)                           # (task 106b: a GEAA level saving 2 ms: the bucket shrinks 2 ms per level)
def seam_run(secs, model, feed, **kw):                 # per frame (t, H, frame, radius level, GEAA level, CL_IP level)
    out = []
    def hk(k):
        feed(k); out.append((RAD(), SEAML(), CLIP()))
    recs = run(secs, model, hook=hk, **kw)
    return [r + out[i] for i, r in enumerate(recs)]
def first(recs, i, v=1): return next((r[0] for r in recs if r[i] >= v), None)
E.w32(S['OCC_seam_sbud'], 0); E.mu.mem_write(S['OCC_g_seam_menu'], b'\1'); E.mu.mem_write(S['OCC_g_seam_on'], b'\1')
NOISE = lambda r: r.uniform(0.98, 1.02)
# 1. ADAPTIVE QUALITY off: never allowed, a poked step forced back to 0 (no visual shedding), both bottlenecks
for aq_ in (False, True):
    dyn_on(); E.w32(S['g_res_cur'], 2)
    if aq_: aq_on()
    E.w32(S['OCC_gov_lv'] + 28, 3)
    recs = seam_run(15, lambda h, t: (12.0, 40.0 - 2.0 * SEAML()), seam_feed(gpu_ms=G2), est_err=NOISE)
    g_ = (E.r32(S['OCC_gov_allow']) & 0x100, max(r[4] for r in recs[5:]), recs[-1][4])
    recs = seam_run(15, lambda h, t: (42.0 - 2.0 * SEAML(), 12.0), seam_feed(cpu_ms=G2), est_err=NOISE)
    c_ = (E.r32(S['OCC_gov_allow']) & 0x100, max(r[4] for r in recs[5:]), recs[-1][4])
    print('  AQ %s: GPU-bound (allow bit, max GEAA level, end) %s, CPU-bound %s' % ('on' if aq_ else 'off', g_, c_))
    if not aq_:
        check('78c-1: ADAPTIVE QUALITY off: lever 7 never allowed (bit 0x100 clear), a poked step forced back to 0, GPU- and CPU-bound late frames shed no GEAA',
              g_ == (0, 0, 0) and c_ == (0, 0, 0), (g_, c_))
    else:
        check('78c-2: ADAPTIVE QUALITY on (lever mode, seam_sbud 0): bit 0x100 set, late frames step the GEAA lever (GPU-bound %d, CPU-bound %d) and keep it '
              '(each step gains 2 ms)' % (g_[2], c_[2]), g_[0] and c_[0] and g_[2] >= 2 and c_[2] >= 2, (g_, c_))
# 2. standalone mode (seam_sbud 1..999999: the budget's own controller) and OFF: the governor leaves the lever alone
for v_ in (25000, 0xFFFFFFFF):
    dyn_on(); E.w32(S['g_res_cur'], 2); aq_on(); E.w32(S['OCC_seam_sbud'], v_)
    recs = seam_run(10, lambda h, t: (42.0, 12.0), seam_feed(), est_err=NOISE)
    check('78c-3: seam_sbud %s: lever 7 not allowed even with ADAPTIVE QUALITY on (level %d)' % ('25000 (standalone)' if v_ == 25000 else 'OFF', recs[-1][4]),
          not (E.r32(S['OCC_gov_allow']) & 0x100) and max(r[4] for r in recs) == 0)
E.w32(S['OCC_seam_sbud'], 0)
# 3. only BELOW the target: a GPU-bound frame over 92% that still makes 30 FPS (32 ms -> vsync 33.4 ms, < 105%) never sheds GEAA; no SEAM
# drawing (the budget's stamp stale) or nothing left to drop (the floor): no step either
dyn_on(); E.w32(S['g_res_cur'], 2); aq_on()
r3a = seam_run(12, lambda h, t: (12.0, 32.0), seam_feed(), est_err=NOISE)
dyn_on(); E.w32(S['g_res_cur'], 2); aq_on()
r3b = seam_run(12, lambda h, t: (12.0, 40.0), lambda k: None, est_err=NOISE)
dyn_on(); E.w32(S['g_res_cur'], 2); aq_on()
r3c = seam_run(12, lambda h, t: (12.0, 40.0), seam_feed(left=0), est_err=NOISE)
check('78c-4: GEAA sheds only below the target: over 92%% but at 30 FPS -> level %d; SEAM not drawing -> %d; nothing left (floor) -> %d (allow %#x)'
      % (max(r[4] for r in r3a), max(r[4] for r in r3b), max(r[4] for r in r3c), E.r32(S['OCC_gov_allow'])),
      max(r[4] for r in r3a) == 0 and max(r[4] for r in r3b) == 0 and max(r[4] for r in r3c) == 0 and E.r32(S['OCC_gov_allow']) & 0x100)
# 4. ORDER, GPU-bound (task 106e, owner 11-16): GEAA (rank 1) BEFORE the light radius (rank 2), the resolution last (dyn on: the size waits
#    while a discrete lever can step)
dyn_on(); aq_on()
g4 = lambda h, t: (12.0, 6 + 30 * (h / 720.0) ** 2 + hy_of(h) + L36() - 0.6 * SEAML())
r4 = seam_run(40, g4, seam_feed(inner=phase_feed(1.2, 0.6), gpu_ms=lambda L: 0.6 * (7 - L)), est_err=NOISE)
tr1, tr, tg, tc = first(r4, 3, 1), first(r4, 3, 4), first(r4, 4, 1), next((r[0] for r in r4 if r[1] < 720), None)
print('  GPU-bound + lights + GEAA, dyn on: GEAA step 1 at %s s, radius step 1 at %s s, radius 4 at %s s, first size cut at %s s; levels at the cut %s, end H %d GEAA %d'
      % (tg and round(tg, 2), tr1 and round(tr1, 2), tr and round(tr, 2), tc and round(tc, 2), next((r[3:] for r in r4 if r[1] < 720), None), H(), SEAML()))
check('78c-5 (106e order): GPU-bound: the first GEAA step BEFORE the first light-radius step (owner 11-16), both BEFORE the first resolution cut',
      tr1 is not None and tg is not None and tc is not None and tg < tr1 < tc, (tg, tr1, tr, tc))
# 5. ORDER, CPU-bound (task 106b: GEAA before interpolation; task 106e: interpolation is never shed at all - owner 11-16: dropping it in and
# out feels very bad - its 3 ms stay metered). 42 ms: in reach on GEAA alone (42 - 9 = 33 ms)
dyn_on(); E.w32(S['g_res_cur'], 2); aq_on()
c5 = lambda h, t: (42.0 - (3.0 if CLIP() else 0.0) - 1.5 * SEAML(), 12.0)
G15 = lambda L: 1.5 * (7 - L)
r5 = seam_run(30, c5, seam_feed(ip_ms=3.0, cpu_ms=G15), est_err=NOISE)
ti, tg = first(r5, 5, 1), first(r5, 4, 1)
print('  CPU-bound 42 ms, interpolation metered 3 ms, GEAA 1.5 ms / level: GEAA step 1 at %s s, interpolation off at %s s, end GEAA %d' % (tg and round(tg, 2), ti and round(ti, 2), SEAML()))
check('78c-6 (106e): CPU-bound: GEAA steps (its own bucket FA_SEAM); interpolation (3 ms metered) is NEVER shed', tg is not None and ti is None, (tg, ti))
# 6. memory pressure (the budget: rebuilds cost frame time) moves GEAA first: before the interpolation lever
dyn_on(); E.w32(S['g_res_cur'], 2); aq_on()
r6 = seam_run(30, c5, seam_feed(ip_ms=3.0, mem=True, cpu_ms=G15), est_err=NOISE)
ti, tg = first(r6, 5, 1), first(r6, 4, 1)
print('  same + memory pressure: GEAA step 1 at %s s, interpolation off at %s s' % (tg and round(tg, 2), ti and round(ti, 2)))
check('78c-7: memory pressure frames (gov_sb_memn on >= half the window) move GEAA FIRST; interpolation never shed (106e)', tg is not None and ti is None, (tg, ti))
# 7. a GEAA step that gains nothing is reverted (the probe judge) and held: no step-walk
dyn_on(); E.w32(S['g_res_cur'], 2); aq_on()
r7 = seam_run(20, lambda h, t: (12.0, 40.0), seam_feed(gpu_ms=lambda L: 14.0))   # (106b: a 14 ms AA span that no level shrinks: the prior says
                                                                                     #  in reach, the measured step says no gain)
lv7 = [r[4] for r in r7]; ups = sum(1 for a_, b_ in zip(lv7, lv7[1:]) if b_ > 0 == a_); print("  no-gain GEAA: level changes (s, level) %s" % [(round(r7[i_][0], 1), lv7[i_]) for i_ in range(1, len(lv7)) if lv7[i_] != lv7[i_ - 1]])
z7 = sum(1 for v_ in lv7 if v_ == 0) / float(len(lv7))
check('78c-8: a GEAA step with no gain is reverted by the judge (level 0 for %d%% of the frames, end %d); 106b: its measured gain 0 then puts the '
      'target out of reach (40 ms, nothing else left): %d probe(s) in 20 s (078c: 2-4 with the doubling hold)' % (100 * z7, lv7[-1], ups),
      z7 >= 0.8 and 1 <= ups <= 4 and lv7[-1] == 0, (ups, z7))
# 8. restore: the load drops -> GEAA back to 0 (UNDER 2 s, the gain it bought fits)
dyn_on(); E.w32(S['g_res_cur'], 2); aq_on()
seam_run(15, lambda h, t: (42.0 - 2.0 * SEAML(), 12.0), seam_feed(cpu_ms=G2), est_err=NOISE); lv8 = SEAML()
r8 = seam_run(30, lambda h, t: (18.0 - 0.5 * SEAML(), 12.0), seam_feed(), est_err=NOISE)
check('78c-9: restore: from GEAA %d the load drops (CPU 18 ms) -> back to 0 (%s)' % (lv8, sorted(set(r[4] for r in r8))), lv8 >= 2 and SEAML() == 0)
# 8b. task 102 (HW 11-15 AQ on, b30: GEAA level 28 = its max, governor level 6, GPU-bound 21 ms at a 16.7 ms target for minutes): a GEAA step
# that buys nothing must not RATCHET up on noise. GPU-bound ~21 ms with a drifting scene (+-2.5 ms over ~7 s) and per-window estimate
# noise; GEAA saves ~nothing (0.05 ms per step). Before 102 every step a noisy window made look like a 3 % gain was kept and never judged
# again while the frames stayed over (no UNDER, no restore): the level walked to the max.
import random as _rnd102
_j102 = _rnd102.Random(102)
dyn_on(policy=0, fps60=1); E.w32(S['g_res_cur'], 2); aq_on()   # (policy 0: no governor resolution lever - the size stays: HW at max size)
r8b = seam_run(90, lambda h, t: (11.0, 21.0 + 2.5 * math.sin(0.9 * t) + _j102.uniform(-1.5, 1.5) - 0.05 * SEAML()), seam_feed(), fps60=1, est_err=lambda r: r.uniform(0.92, 1.08))
lv8b = [r_[4] for r_ in r8b]
hi8b = sum(1 for v_ in lv8b[len(lv8b) // 3:] if v_ >= 3) / float(len(lv8b) - len(lv8b) // 3)
print('  102 no-gain GEAA under noise (90 s, GPU-bound ~21 ms at 16.7): level max %d, end %d, frames at level >= 3 after 30 s %.0f%%, changes %d'
      % (max(lv8b), lv8b[-1], 100 * hi8b, sum(1 for a_, b_ in zip(lv8b, lv8b[1:]) if a_ != b_)))
check('102-gov: GEAA steps are kept only for a measured gain: no ratchet under noise / scene drift (after 30 s level >= 3 on <= 15%% of frames, end <= 2)',
      hi8b <= 0.15 and lv8b[-1] <= 2, (max(lv8b), lv8b[-1], hi8b))
# 9. the hybrid hook: ADAPTIVE QUALITY off, CPU-bound and over while SEAM draws -> gov_seam_hyw, frames counted; never with AQ on / GPU-bound / no SEAM
def hyb(aq_, model, feed):
    dyn_on(); E.w32(S['g_res_cur'], 2)
    if aq_: aq_on()
    f0 = E.r32(S['OCC_gov_seam_hyf']); recs = seam_run(6, model, feed, est_err=NOISE)
    return E.r32(S['OCC_gov_seam_hyf']) - f0, len(recs), E.r32(S['OCC_gov_seam_path'])
h1 = hyb(False, lambda h, t: (42.0, 12.0), seam_feed()); h2 = hyb(True, lambda h, t: (42.0, 12.0), seam_feed())
h3 = hyb(False, lambda h, t: (12.0, 42.0), seam_feed()); h4 = hyb(False, lambda h, t: (42.0, 12.0), lambda k: None); h5 = hyb(False, lambda h, t: (20.0, 12.0), seam_feed())
print('  hybrid hook (frames counted / frames run / path): AQ off CPU-bound %s, AQ on %s, GPU-bound %s, no SEAM %s, under the target %s' % (h1, h2, h3, h4, h5))
check('78c-10: hybrid hook: AQ off + CPU-bound + over + SEAM drawing counts the frames that would use S-HYB (all but the first window); AQ on / GPU-bound / '
      'no SEAM / under the target count 0 (task 100: the path itself is seam_hyb_path\'s, section 100 below)',
      h1[1] - 20 <= h1[0] <= h1[1] and h2[0] == 0 and h3[0] == 0 and h4[0] == 0 and h5[0] == 0, (h1, h2, h3, h4, h5))
# ---- task 100: S-HYB path choice (seam_hyb.c seam_hyb_path, per governor window). The SEAM side is fed every frame as sem_draw's meters would be
# (semh_ec = EMA x 16 of: S-CPU us, candidate edges, S-CPU lines, S-HYB us, nodes, edges; semh_fn = SEAM drew rigid parts this frame). The model:
# S-CPU costs 2.1 ms CPU + 0.16 ms GPU (6500 candidate edges, 1500 lines), S-HYB 0.2 ms CPU + 0.98 ms GPU (150 nodes, 13000 vertices) ----
if 'OCC_semh_ec' in S:
    print('== task 100: S-HYB path choice (AQ off: CPU-bound -> S-HYB, GPU-bound -> S-CPU; AQ on: design 4.3 before any GEAA shed)')
    PATH = lambda: E.r32(S['OCC_gov_seam_path'])
    def hyfeed(left=0, inner=None):
        def f(k):
            E.w32(S['OCC_semh_fn'], E.r32(S['OCC_gov_pf_n']))
            v = [2100, 6500, 1500, 0, 0, 0, 150] if not PATH() else [0, 0, 0, 200, 150, 6500, 0]   # (task 121: + S-CPU nodes, semh_ec[6])
            E.mu.mem_write(S['OCC_semh_ec'], struct.pack('<7I', *[16 * x for x in v]))
            E.w32(S['OCC_gov_sb_fn'], E.r32(S['OCC_gov_pf_n'])); E.w32(S['OCC_gov_sb_left'], 1)
            if inner: inner(k)
        return f
    def hrun(secs, cpu0, gpu0, aq=False, start=0, force=0, geaa=False):
        dyn_on(); E.w32(S['g_res_cur'], 2)
        if aq: aq_on()
        E.w32(S['OCC_semh_want'], start); E.w32(S['OCC_semh_hold'], 0); E.w32(S['OCC_semh_lock'], 0); E.w32(S['OCC_seam_hyb'], force)
        sw0 = E.r32(S['OCC_seam_hyc'] + 4 * 10)
        mdl = lambda h, t: (cpu0 - (1.9 if PATH() else 0.0) - (1.5 * SEAML() if geaa else 0.0), gpu0 + (0.82 if PATH() else 0.0))
        recs = seam_run(secs, mdl, hyfeed(), est_err=NOISE)
        paths = []
        def ph(k): paths.append(PATH())
        return recs, E.r32(S['OCC_seam_hyc'] + 4 * 10) - sw0
    def tpath(recs, v=1): return next((r[0] for r in recs if r[6] == v), None) if recs and len(recs[0]) > 6 else None
    _sr = seam_run
    def seam_run2(secs, model, feed, **kw):
        out = []
        def hk(k): feed(k); out.append((RAD(), SEAML(), CLIP(), PATH()))
        recs = run(secs, model, hook=hk, **kw)
        return [r + out[i] for i, r in enumerate(recs)]
    seam_run = seam_run2
    a1, s1 = hrun(8, 40.0, 12.0)                       # AQ off, CPU-bound
    a2, s2 = hrun(8, 12.0, 40.0)                       # AQ off, GPU-bound, from S-CPU
    a3, s3 = hrun(8, 12.0, 39.0, start=1)              # AQ off, GPU-bound while on S-HYB
    a4, s4 = hrun(8, 40.0, 39.9)                       # AQ off, CPU-bound but S-HYB would make the GPU the slower side (task 121: 39.6 -> 39.9 ms - the
                                                       # GPU span now gains back SEAM's CPU saving too, so 0.4 ms behind is a tie, inside the 1 % noise floor)
    a5, s5 = hrun(4, 12.0, 40.0, force=2); a6, s6 = hrun(4, 40.0, 12.0, start=1, force=1)
    a7, s7 = hrun(10, 15.0, 12.0, start=1)             # under the target on S-HYB, S-CPU fits: back (less pool)
    t1 = tpath(a1); f1 = sum(1 for r in a1 if r[6] != a1[-1][6] and r[0] > (t1 or 0))
    print('  AQ off: CPU-bound 40/12 ms -> S-HYB at %s s (switches %d, end %d); GPU-bound 12/40 -> end %d (%d); on S-HYB GPU-bound -> end %d (%d); '
          'CPU-bound but GPU 39.9 -> end %d (%d); forced 2 -> %d, forced 1 -> %d; under on S-HYB -> end %d (%d)'
          % (t1 and round(t1, 2), s1, a1[-1][6], a2[-1][6], s2, a3[-1][6], s3, a4[-1][6], s4, a5[-1][6], a6[-1][6], a7[-1][6], s7))
    check('100-1: AQ off, CPU-bound over the target -> S-HYB after the two-window hold, one switch, kept (two-window dwell, then still CPU-bound '
          'on the CPU side: no flapping)', t1 is not None and t1 <= 2.6 and s1 == 1 and a1[-1][6] == 1, (t1, s1))
    check('100-2: AQ off, GPU-bound: S-CPU stays (no switch); on S-HYB -> back to S-CPU (its vertex work is on the bottleneck); CPU-bound but the GPU 0.1 ms '
          'behind: S-HYB would make the frame slower -> no switch', a2[-1][6] == 0 and s2 == 0 and a3[-1][6] == 0 and s3 == 1 and a4[-1][6] == 0 and s4 == 0,
          (s2, s3, s4))
    check('100-3: poke seam_hyb 2 / 1 forces S-HYB / S-CPU at the next window whatever the bottleneck; under the target on S-HYB with S-CPU fitting (<= 85 %%) '
          '-> back to S-CPU (memory tie-break)', a5[-1][6] == 1 and a6[-1][6] == 0 and a7[-1][6] == 0 and s7 == 1, (a5[-1][6], a6[-1][6], s7))
    # AQ on: the same CPU-bound load + GEAA (each step 1.5 ms): the path switch (no visual change) comes BEFORE the first GEAA step
    b1, t_ = hrun(20, 42.0, 12.0, aq=True, geaa=True)
    tp = tpath(b1); tg = first(b1, 4, 1)
    print('  AQ on, CPU-bound 42/12 + GEAA: S-HYB at %s s, first GEAA step at %s s, end path %d GEAA %d' % (tp and round(tp, 2), tg and round(tg, 2), b1[-1][6], SEAML()))
    check('100-4: AQ on (design 4.3: gain 1.9 ms > 0.5 ms): S-HYB is chosen BEFORE any GEAA shed (no lever steps while the switch is pending), GEAA after it',
          tp is not None and (tg is None or tp < tg) and b1[-1][6] == 1, (tp, tg))
    b2, t2_ = hrun(8, 33.0, 31.0, aq=True)              # AQ on, a small predicted gain (CPU 33 -> 31.1, GPU 31 -> 31.8: 1.2 ms) below... and one below 0.5 ms
    b3, t3_ = hrun(8, 33.0, 32.6, aq=True)
    check('100-5: AQ on hysteresis: a predicted gain over 0.5 ms switches (%d), one under 0.5 ms does not (%d: GPU 32.6 -> 33.4 ms)' % (b2[-1][6], b3[-1][6]),
          b2[-1][6] == 1 and b3[-1][6] == 0 and t3_ == 0, (t2_, t3_))
    # ---- task 121: the path model on the HW 120 A/B (geaa_accept v2.15-g102b; ). Fed per frame with the forced phases'
    # meters (semh_ec: S-CPU us, candidate edges, lines, S-HYB us, nodes, edges, S-CPU nodes) and, once a path is taken, the frame the forced
    # A/B measured on that path. battle1 native: governor CPU 57.8 / GPU 80.7 ms on S-CPU ('GPU-bound'), 54.0 / 72.9 on S-HYB (the GPU time
    # fell 7.8 ms: it waited for SEAM's CPU); stock 733: 108.4 / 83.2 -> 101.8 / 83.9. Main predicted -0.8 / -3.5 ms and kept S-CPU ----
    if 'OCC_semh_kn' in S:
        kn0, kc0 = bytes(E.mu.mem_read(S['OCC_semh_kn'], 4)), bytes(E.mu.mem_read(S['OCC_semh_kc'], 4))
        def hrun121(secs, cpu0, gpu0, vc, vh, dcpu, dgpu, aq=False, start=0, kn=6.404, kc=0.343):
            dyn_on(); E.w32(S['g_res_cur'], 2)
            if aq: aq_on()
            E.mu.mem_write(S['OCC_semh_kn'], struct.pack('<f', kn)); E.mu.mem_write(S['OCC_semh_kc'], struct.pack('<f', kc))
            E.w32(S['OCC_semh_want'], start); E.w32(S['OCC_semh_hold'], 0); E.w32(S['OCC_semh_lock'], 0); E.w32(S['OCC_seam_hyb'], 0)
            sw0 = E.r32(S['OCC_seam_hyc'] + 4 * 10); gains = []
            def feed(k):
                E.w32(S['OCC_semh_fn'], E.r32(S['OCC_gov_pf_n']))
                E.mu.mem_write(S['OCC_semh_ec'], struct.pack('<7I', *[int(16 * x) for x in (vh if PATH() else vc)]))
                E.w32(S['OCC_gov_sb_fn'], E.r32(S['OCC_gov_pf_n'])); E.w32(S['OCC_gov_sb_left'], 1)
                g_ = E.r32(S['OCC_seam_hyc'] + 4 * 23)
                if not PATH(): gains.append(g_ - (1 << 32) if g_ & 0x80000000 else g_)   # (the gain the S-CPU windows predicted for S-HYB)
            mdl = lambda h, t: (cpu0 + (dcpu if PATH() else 0.0), gpu0 + (dgpu if PATH() else 0.0))
            recs = seam_run(secs, mdl, feed, est_err=NOISE)
            E.w32(S['OCC_seam_hyc'] + 4 * 23, 0)
            return recs[-1][6], E.r32(S['OCC_seam_hyc'] + 4 * 10) - sw0, gains[-1] if gains else 0, tpath(recs)
        B1C, B1H = (2320, 5470, 2148, 0, 0, 0, 61), (0, 0, 0, 406, 60.9, 6002, 0)
        B1CS, B1HS = (2405, 5428, 2146, 0, 0, 0, 56), (0, 0, 0, 326, 56, 5815, 0)
        r121 = {'native battle1 (AQ off)': (hrun121(10, 57.8, 80.7, B1C, B1H, -3.87, -7.78), 1),
                'stock 733 battle1 (AQ off)': (hrun121(10, 108.4, 83.2, B1CS, B1HS, -6.56, 0.61), 1),
                'native battle1 (AQ on)': (hrun121(10, 57.8, 80.7, B1C, B1H, -3.87, -7.78, aq=True), 1),
                'native battle1, priors only': (hrun121(10, 57.8, 80.7, B1C, B1H, -3.87, -7.78, kn=8.335, kc=0.424), 1),
                'GPU far ahead (22 / 42 ms, dev box shape)': (hrun121(8, 22.0, 42.0, (1100, 3200, 900, 0, 0, 0, 40), (0, 0, 0, 260, 40, 3200, 0), -0.8, 0.75), 0)}
        for k_, ((end_, sw_, g_, t_), ex_) in r121.items():
            print('  121 %-42s predicted gain (S-CPU) %6d us, S-HYB at %s s, switches %d, end path %d (expected %d)' % (k_, g_, t_ and round(t_, 2), sw_, end_, ex_))
        check('121-1: HW 120 battle1 (native and stock, AQ off / on, learned rates or the new priors): the model predicts a gain and picks S-HYB once, kept on the '
              'measured S-HYB frame (no flapping); main predicted -0.8 / -3.5 ms and kept S-CPU',
              all(v_[0] == ex_ and v_[1] == ex_ and v_[2] > 0 for v_, ex_ in [r121[k_] for k_ in r121 if 'battle1' in k_]), r121)
        check('121-2: a GPU far ahead of the CPU (SEAM\'s CPU hidden under the GPU\'s scene work): S-CPU stays (S-HYB\'s vertex work would be on the bottleneck)',
              r121['GPU far ahead (22 / 42 ms, dev box shape)'][0][0] == 0 and r121['GPU far ahead (22 / 42 ms, dev box shape)'][0][1] == 0, r121)
        E.mu.mem_write(S['OCC_semh_kn'], kn0); E.mu.mem_write(S['OCC_semh_kc'], kc0); E.mu.mem_write(S['OCC_semh_ec'], bytes(28))
    # Task 126: a near-crossover rigid load under a battle-sized frame. Slow scene drift changes the
    # true saving by +/-450 us every 16 s, with seeded per-frame cost noise (+/-100 us). Feed the
    # same 1/8 EMA as semh_frame and consistent learned rates: isolate the switching rule, not a
    # deliberately wrong model. The old 333 us floor / frame-count hold repeatedly chase the drift.
    rates126 = {name: bytes(E.mu.mem_read(S['OCC_semh_' + name], 4)) for name in ('kc', 'kn')}
    def hrun126(secs, start=0, gain=None, cpu=80.0, aq=False, locked=False):
        dyn_on(); E.w32(S['g_res_cur'], 2)
        if aq: aq_on()
        for name, value in (('want', start), ('hold', 0), ('lock', 2 if locked else 0)):
            E.w32(S['OCC_semh_' + name], value)
        E.w32(S['OCC_gov_seam_path'], start)
        E.w32(S['OCC_seam_hyb'], 0)
        sw0 = E.r32(S['OCC_seam_hyc'] + 4 * 10)
        rng126 = random.Random(126); clock126 = [0.0]; ema126 = [0] * 7
        def saving(t): return gain if gain is not None else (450 if int(t / 16) % 2 == 0 else -450)
        def feed126(k):
            g = saving(clock126[0]) + rng126.uniform(-100, 100)
            v = [4000 + g, 6000, 2000, 0, 0, 0, 60] if not PATH() else [0, 0, 0, 4000, 60, 6000, 0]
            for i, x in enumerate(v): ema126[i] = ema126[i] - (ema126[i] >> 3) + 2 * int(x)
            E.mu.mem_write(S['OCC_semh_ec'], struct.pack('<7I', *ema126))
            E.mu.mem_write(S['OCC_semh_kc'], struct.pack('<f', (4000 + g) / 6000))
            E.mu.mem_write(S['OCC_semh_kn'], struct.pack('<f', 4000 / 60))
            E.w32(S['OCC_semh_fn'], E.r32(S['OCC_gov_pf_n']))
            E.w32(S['OCC_gov_sb_fn'], E.r32(S['OCC_gov_pf_n'])); E.w32(S['OCC_gov_sb_left'], 1)
        def model126(h, t):
            clock126[0] = t
            return cpu - (saving(t) / 1000 if PATH() else 0), cpu - 10
        recs = seam_run(secs, model126, feed126)
        changes126 = E.r32(S['OCC_seam_hyc'] + 4 * 10) - sw0
        switched126 = next((r[0] for r in recs if r[6] != start), None)
        return changes126 * 60 / secs, switched126, recs[-1][6]
    for start126 in (0, 1):
        noisy126 = hrun126(120, start=start126)
        print('  126 noisy crossover, start %d: %.2f switches/min, first switch %s s, end %d' % (start126, *noisy126))
        check('126-1: noisy crossover <= 1 switch/min (start %d)' % start126, noisy126[0] <= 1, noisy126)
        for aq126 in (False, True):
            sustained126 = hrun126(5, start=start126, gain=-3000 if start126 else 3000, aq=aq126, locked=True)
            check('126-2: sustained 3 ms gain switches within 2 s, including dwell, and stays (start %d, AQ %s)' % (start126, aq126),
                  sustained126[1] is not None and sustained126[1] <= 2 and sustained126[0] == 12 and sustained126[2] != start126, sustained126)
        slow126 = hrun126(20, start=start126, gain=-700 if start126 else 700, cpu=160)
        check('126-3: 0.7 ms at a 160 ms frame stays inside the frame-relative noise floor (start %d)' % start126,
              slow126[0] == 0 and slow126[2] == start126, slow126)
    # Task 126b: HW acc126 battle1, native AQ-off. Unlike 126's consistent 80/70
    # CPU-bound fixture, the GPU estimate straddles task 121's coupled-span boundary
    # (CPU 60 ms, GPU 85..100 ms). A 5 s pan half-cycle + seeded frame noise is
    # illustrative: the capture has endpoint counters, not a timestamped path trace.
    # Use its ~5.5K edges / 56 nodes, 2.3 ms CPU / .34 ms hybrid and learned .338 / 6.143.
    # Include the 16-frame return and the real 1/8 EMA (only five frames/window).
    with open(os.path.join(os.path.dirname(__file__), 'fixtures/hw/acc126_result.json')) as hw126b_file:
        hw126b = json.load(hw126b_file)['scenes']['battle1']['phases']
    cpu126b = hw126b['c']['metrics']['rigid']
    hyb126b = hw126b['d']['metrics']['hybrid']
    kc126b = hw126b['a']['after']['hyc']['kc_ns_edge'] / 1000
    kn126b = hw126b['a']['after']['hyc']['kn_ns_node'] / 1000
    def hrun126b(start, kind='mix', aq=False):
        dyn_on(); E.w32(S['g_res_cur'], 2)
        if aq: aq_on()
        for name, value in (('want', start), ('hold', 0), ('lock', 0)):
            E.w32(S['OCC_semh_' + name], value)
        E.w32(S['OCC_gov_seam_path'], start); E.w32(S['OCC_seam_hyb'], 0)
        sw0 = E.r32(S['OCC_seam_hyc'] + 4 * 10)
        rng = random.Random(126); frac = [float(start)]; ema = [0] * 7
        ce = cpu126b['candidate_edges_per_frame']; lines = cpu126b['lines_per_frame']
        cu = cpu126b['select_us_per_frame'] + cpu126b['draw_us_per_frame']
        hn = hyb126b['nodes_per_frame']; he = hyb126b['edges_per_frame']
        if kind == 'large': he = 20000  # a real ~4.5 ms GPU saving must still reverse promptly
        hu = kn126b * hn
        def feed(k):
            frac[0] = min(1.0, frac[0] + 1/16) if PATH() else max(0.0, frac[0] - 1/16)
            f = frac[0]; noise = rng.uniform(.95, 1.05)
            v = [cu * (1-f) * noise, ce * (1-f), lines * (1-f),
                 hu * f * noise, hn * f, he * f, hn * (1-f)]
            for i, x in enumerate(v): ema[i] = ema[i] - (ema[i] >> 3) + 2 * int(x)
            E.mu.mem_write(S['OCC_semh_ec'], struct.pack('<7I', *ema))
            for name, val in (('kc', kc126b), ('kn', kn126b), ('lr', lines/ce)):
                E.mu.mem_write(S['OCC_semh_' + name], struct.pack('<f', val))
            E.w32(S['OCC_semh_fn'], E.r32(S['OCC_gov_pf_n']))
            E.w32(S['OCC_gov_sb_fn'], E.r32(S['OCC_gov_pf_n'])); E.w32(S['OCC_gov_sb_left'], 1)
        def model(h, t):
            cpu, gpu = (60, 85 if int(t / 5) % 2 == 0 else 100)
            if kind in ('far', 'large'): cpu, gpu = (30 if kind == 'far' else 60), 100
            if kind == 'b30': cpu, gpu = 40, 26
            return cpu - (cu-hu)/1000 * frac[0], gpu + (2*.117*he-.104*lines)/1000 * frac[0]
        secs = 120 if kind == 'mix' else 10
        recs = seam_run(secs, model, feed, est_err=lambda r: 1.0, seed=126)
        rate = (E.r32(S['OCC_seam_hyc'] + 4 * 10) - sw0) * 60 / secs
        return rate, recs[-1][6], fps(recs), next((r[0] for r in recs if r[6] != start), None)
    rates126b = {name: bytes(E.mu.mem_read(S['OCC_semh_' + name], 4)) for name in ('lr',)}
    for start126b in (0, 1):
        result126b = hrun126b(start126b)
        print('  126b HW battle mix, start %d: rate/end/fps/first %s' % (start126b, result126b))
        check('126b-1: 10 fps battle mix <= 4 switches/min (start %d)' % start126b, result126b[0] <= 4, result126b)
    for kind126b in ('far', 'large', 'b30'):
        for aq126b in (False, True):
            result126b = hrun126b(0 if kind126b == 'b30' else 1, kind126b, aq126b)
            check('126b-2: %s sustained gain switches once within 2 s (AQ %s)' % (kind126b, aq126b),
                  result126b[0] == 6 and result126b[1] == (1 if kind126b == 'b30' else 0)
                  and result126b[3] is not None and result126b[3] <= 2, result126b)
    for name, value in rates126b.items(): E.mu.mem_write(S['OCC_semh_' + name], value)
    # gov_reset deliberately preserves scene learning; synthetic scenes must restore their rates.
    for name, value in rates126.items(): E.mu.mem_write(S['OCC_semh_' + name], value)
    seam_run = _sr
    E.w32(S['OCC_seam_hyb'], 0); E.w32(S['OCC_semh_want'], 0); E.w32(S['OCC_semh_fn'], 0)
E.mu.mem_write(S['OCC_g_seam_on'], b'\0'); E.mu.mem_write(S['OCC_g_seam_menu'], b'\0')
dyn_on(); E.mu.mem_write(S['g_popts_on'], b'\0')
# ---- task 106b: measured-gain judge, resource-aware rank walk, reachability () ----------------------------------------
print('== task 106b: governor rework core (measured gains, lever order by bound resource, out-of-reach give-back, no flapping)')
import random as _r106
LVS = lambda: tuple(E.r32(S['OCC_gov_lv'] + 4 * i) for i in range(8)) + tuple(E.r32(S['OCC_gov_cl_lv'] + 4 * i) for i in range(4))
VIS = lambda v: v[2] + v[4] + v[5] + v[6] + v[7] + v[8] + v[9] + v[10] + v[11]       # every visual level (radius, decals, size, detail, GEAA, lossy)
def run106(secs, model, feed, seed=1, **kw):            # per frame (t, H, frame, levels, out of reach, state)
    out = []
    def hk(k): feed(k); out.append((LVS(), E.r32(S['OCC_gov_unr']), E.r32(S['OCC_gov_last_state'])))
    recs = run(secs, model, hook=hk, seed=seed, **kw)
    return [r + out[i] for i, r in enumerate(recs)]
def nchg(recs, t0=0.0, f=lambda v: v): return sum(1 for a_, b_ in zip(recs, recs[1:]) if b_[0] >= t0 and f(a_[3]) != f(b_[3]))
def feeds(*fs):
    def f(k):
        for g_ in fs:
            if g_: g_(k)
    return f
def phases(ph, noise=0.0, rng=None):                    # ph(levels) -> {phase: ms}; a full-marker sample every 8th frame
    def f(k):
        if k % 8: return
        for i_ in range(25): E.w32(S['OCC_gov_ph'] + 4 * i_, 0)
        for i_, v_ in ph(LVS()).items(): E.w32(S['OCC_gov_ph'] + 4 * i_, int(v_ * 1000 * (1.0 + (noise * (rng.random() * 2 - 1) if rng else 0.0))))
        E.w32(S['OCC_gov_ph_new'], 1)
    return f
def omni(k):
    E.w32(S['OCC_gov_omni'], E.r32(S['OCC_gov_omni']) + 2); E.w32(S['OCC_gov_oarea'], E.r32(S['OCC_gov_oarea']) + 500)
def ipmeter(ms):
    def f(k):
        if not E.r32(S['OCC_gov_cl_lv']): E.w32(S['OCC_gov_cyc_ip'], (E.r32(S['OCC_gov_cyc_ip']) + int(ms * 1000 * TPU)) & 0xffffffff)
    return f
# 1. CPU-bound OUT OF REACH (HW 11-15 b30_battle 733 MHz: CPU 45-53 ms vs GPU 20 ms at 33.3): AQ on, the size on; visual steps already shed
#    (radius 2, decals 2, GEAA 4, particles 2, AI 3 - as an earlier window left them); every lever's gain is small next to the 15 ms deficit
rng1 = _r106.Random(30)
dyn_on(); aq_on(); E.w32(S['OCC_gov_lv'] + 8, 2); E.w32(S['OCC_gov_lv'] + 16, 2); E.w32(S['OCC_gov_lv'] + 28, 4)
E.w32(S['OCC_gov_cl_lv'] + 4, 2); E.w32(S['OCC_gov_cl_lv'] + 12, 3)
b30 = lambda h, t: (49.0 + 4.0 * math.sin(t * 0.7) + rng1.uniform(-3.0, 3.0) - 0.3 * SEAML(), 20.0 - 0.2 * RAD())
r1 = run106(40, b30, feeds(seam_feed(cpu_ms=lambda L: 2.0 + 0.3 * (6 - L), gpu_ms=lambda L: 0.8), ipmeter(1.5), omni,
                            phases(lambda v: {6: 1.0 * ((8 - v[2]) / 8.0) ** 2, 7: 1.0 - 0.2 * v[4], 9: 0.5, 22: 0.8})), est_err=hw_err)
tu = next((r[0] for r in r1 if r[4]), None); v_end = r1[-1][3]
shed_after = [r for a_, r in zip(r1, r1[1:]) if r[0] > 1.0 and VIS(r[3]) > VIS(a_[3])]
print('  b30-like CPU 45-53 / GPU 20 ms at 33.3: out of reach at %s s (reach %.1f ms), visual levels start %s end %s, visual sheds after 1 s: %d, '
      'changes in the last 20 s: %d' % (tu and round(tu, 2), E.r32(S['OCC_gov_reach']) / 1000.0, VIS(r1[0][3]), VIS(v_end), len(shed_after), nchg(r1, 20.0)))
check('106b-1: CPU-bound, target out of reach (b30_battle-like): detected within 3 s, NO visual step shed, every visual step given back, settled '
      '(no change in the last 20 s)', tu is not None and tu <= 3.0 and not shed_after and VIS(v_end) == 0 and nchg(r1, 20.0) == 0,
      (tu, len(shed_after), v_end))
ring19 = None
if 'OCC_gov_whyr' in S:                                  # telem: the why ring right after the out-of-reach scenario holds its give-backs
    ring19 = [struct.unpack('<4B2Hh3H', bytes(E.mu.mem_read(S['OCC_gov_whyr'] + 16 * i_, 16))) for i_ in range(32)]
E.w32(S['OCC_gov_cl_lv'] + 4, 0); E.w32(S['OCC_gov_cl_lv'] + 12, 0)
# 2. GPU-bound IN REACH: the decal LOD has a real gain (DC1 + DC2 8 ms, 25 % per step on the GPU) -> shed, kept by its measured phase drop
dyn_on(); aq_on(); E.w32(S['g_res_cur'], 2)
DEC = lambda: E.r32(S['OCC_gov_lv'] + 16)
dc = lambda: 8.0 * (0.75 ** DEC())
r2 = run106(20, lambda h, t: (12.0, 30.0 + dc()), phases(lambda v: {3: 6.0, 7: dc() / 2, 9: dc() / 2}), est_err=lambda r: r.uniform(0.95, 1.05))
g2 = struct.unpack('<6h2H', bytes(E.mu.mem_read(S['OCC_lr_gain'] + 16 * 2, 16)))
print('  GPU-bound 38 ms, decals 8 ms (25 %% / step): decal level end %d, frames GPU %.1f ms, measured gain / step (last, EMA) %d / %d us, '
      'resource %d verdict %d, changes after 8 s %d' % (DEC(), 30.0 + dc(), g2[2], g2[5], g2[7] & 3, g2[7] >> 4, nchg(r2, 8.0)))
check('106b-2: GPU-bound in reach: the GPU lever with a real gain is shed and KEPT (its own phases dropped beyond the band), the frame reaches '
      'the target, no change after 8 s', DEC() >= 2 and 30.0 + dc() <= 33.4 and g2[5] > 500 and g2[7] == (2 | 1 << 4) and nchg(r2, 8.0) == 0, g2)
# 3. a lever with ZERO gain is reverted: decal phases 8 ms that no step shrinks (the prior says in reach)
dyn_on(); aq_on(); E.w32(S['g_res_cur'], 2)
r3 = run106(20, lambda h, t: (12.0, 36.0), phases(lambda v: {3: 6.0, 7: 4.0, 9: 4.0}), est_err=lambda r: r.uniform(0.95, 1.05))
d3 = [r[3][4] for r in r3]; p3 = sum(1 for a_, b_ in zip(d3, d3[1:]) if b_ > a_)
g3 = struct.unpack('<6h2H', bytes(E.mu.mem_read(S['OCC_lr_gain'] + 16 * 2, 16)))
print('  GPU-bound 36 ms, decals 8 ms that a step does not shrink: probes %d, frames at level 0 %.0f%%, measured gain EMA %d us verdict %d, '
      'out of reach %d' % (p3, 100.0 * d3.count(0) / len(d3), g3[5], g3[7] >> 4, E.r32(S['OCC_gov_unr'])))
check('106b-3: a step with no measured gain is reverted (verdict none, level 0 >= 85% of the frames, end 0), at most 3 probes in 20 s; its '
      'measured 0 then counts in the reach estimate (out of reach: no further probe)', DEC() == 0 and p3 <= 3 and d3.count(0) >= 0.85 * len(d3)
      and g3[7] >> 4 == 0 and abs(g3[5]) < 300, (p3, g3))
# 4. noisy frames do not cause flapping: GPU-bound in reach with the radius (real gain) and HW-like window noise on the estimate (+-45 %) and
#    +-20 % per-sample noise on the phases; and CPU-bound with the interpolation bucket +-20 % per frame
rng4 = _r106.Random(4)
for seed_ in (1, 2, 3):
    dyn_on(); aq_on(); E.w32(S['g_res_cur'], 2)
    lt = lambda: 3.0 * ((8 - RAD()) / 8.0) ** 2
    r4 = run106(60, lambda h, t: (14.0, 29.5 + lt()), feeds(omni, phases(lambda v: {6: lt() * 0.7, 10: lt() * 0.3, 3: 9.0}, 0.2, rng4)),
                seed=seed_, est_err=hw_err)
    c4 = nchg(r4); c4l = nchg(r4, 10.0)
    print('  noise seed %d: GPU-bound 32.5 ms, radius 3 ms of lights: radius levels %s, lever changes in 60 s %d (after 10 s %d), end radius %d'
          % (seed_, sorted(set(r[3][2] for r in r4)), c4, c4l, RAD()))
    check('106b-4: noisy frames (GPU estimate +-45 %% per window, phases +-20 %%), seed %d: no flapping - <= 8 lever changes in 60 s (the 0 -> 4 walk + retries) and <= 2 after '
          '10 s (<= 0.2 / s of GEAA objects under the 121 change budget needs the governor level near-still)' % seed_, c4 <= 8 and c4l <= 2, (c4, c4l))
dyn_on(); aq_on(); E.w32(S['g_res_cur'], 2)
def ipn(k):
    if not E.r32(S['OCC_gov_cl_lv']): E.w32(S['OCC_gov_cyc_ip'], (E.r32(S['OCC_gov_cyc_ip']) + int(3000 * rng4.uniform(0.8, 1.2) * TPU)) & 0xffffffff)
r4c = run106(60, lambda h, t: (36.0 - (3.0 if CLIP() else 0.0) + rng4.uniform(-2.5, 2.5), 14.0), ipn)
print('  noise CPU-bound 36 ms +-2.5 ms per frame, interpolation 3 ms +-20 %%: changes %d (after 10 s %d), interpolation max %d' % (nchg(r4c), nchg(r4c, 10.0), max(r[3][8] for r in r4c)))
check('106b-4b (106e): CPU-bound noisy frames with a 3 ms interpolation bucket: interpolation is NEVER shed (owner 11-16), no lever change',
      all(r[3][8] == 0 for r in r4c) and nchg(r4c) == 0, (nchg(r4c), nchg(r4c, 10.0)))
# 5. CPU-bound: the zero-visual levers first - the S-HYB path (no visual change) before any visual step (GEAA, lossy)
if 'OCC_semh_ec' in S:
    dyn_on(); E.w32(S['g_res_cur'], 2); aq_on(); E.mu.mem_write(S['OCC_g_seam_menu'], b'\1'); E.mu.mem_write(S['OCC_g_seam_on'], b'\1')
    E.w32(S['OCC_semh_want'], 0); E.w32(S['OCC_semh_hold'], 0); E.w32(S['OCC_semh_lock'], 0); E.w32(S['OCC_seam_hyb'], 0)
    # Task 106c: match the learned model to this fixture's 2.1 / 0.2 ms rigid costs. Task 126's
    # 4 ms / 60-node scene leaked kn = 66.7 us/node here: 150 nodes predicted 10 ms, not 0.2 ms.
    # The 1.9 ms gain beats task 126's max(500 us, 0.5% * 38 ms) floor; keep that floor intact.
    rates5 = {name: bytes(E.mu.mem_read(S['OCC_semh_' + name], 4)) for name in ('kc', 'kn')}
    for name, value in (('kc', 2100 / 6500), ('kn', 200 / 150)):
        E.mu.mem_write(S['OCC_semh_' + name], struct.pack('<f', value))
    PATH5 = lambda: E.r32(S['OCC_gov_seam_path'])
    def hy5(k):
        E.w32(S['OCC_semh_fn'], E.r32(S['OCC_gov_pf_n']))
        v = [2100, 6500, 1500, 0, 0, 0, 150] if not PATH5() else [0, 0, 0, 200, 150, 6500, 0]
        E.mu.mem_write(S['OCC_semh_ec'], struct.pack('<7I', *[16 * x for x in v]))
    p5 = []; confirming5 = []
    def confirm5(k):
        p5.append(PATH5())
        if E.r32(S['OCC_semh_hold']): confirming5.append((VIS(LVS()), E.r32(S['OCC_gov_last_state'])))
    r5 = run106(15, lambda h, t: (38.0 - (1.9 if PATH5() else 0.0) - 1.5 * SEAML() - (3.0 if CLIP() else 0.0), 12.0 + (0.82 if PATH5() else 0.0)),
                feeds(hy5, seam_feed(cpu_ms=lambda L: 1.5 * (7 - L)), ipmeter(3.0), confirm5), est_err=NOISE)
    tp5 = next((r5[i_][0] for i_ in range(len(r5)) if p5[i_]), None); tv5 = next((r[0] for r in r5 if VIS(r[3])), None)
    print('  CPU-bound 38 ms (AQ on): S-HYB at %s s, first visual step at %s s, end path %d, visual levels %d' % (tp5 and round(tp5, 2), tv5 and round(tv5, 2), PATH5(), VIS(r5[-1][3])))
    check('106b-5: CPU-bound: the S-HYB path (zero visual cost) is chosen within 2 s and BEFORE any visual step',
          tp5 is not None and tp5 <= 2 and (tv5 is None or tp5 < tv5) and PATH5() == 1, (tp5, tv5))
    check('106c-1: S-HYB confirmation holds visual levels at zero (governor state 17)',
          confirming5 and all(v == 0 and st == 17 for v, st in confirming5), confirming5)
    for name, value in rates5.items(): E.mu.mem_write(S['OCC_semh_' + name], value)
    E.w32(S['OCC_seam_hyb'], 0); E.w32(S['OCC_semh_want'], 0); E.w32(S['OCC_semh_fn'], 0); E.mu.mem_write(S['OCC_semh_ec'], bytes(28))
    E.mu.mem_write(S['OCC_g_seam_on'], b'\0'); E.mu.mem_write(S['OCC_g_seam_menu'], b'\0')
# 6. the readout + the order table
ordv = bytes(E.mu.mem_read(S['OCC_lr_ord'], 12))
print('  lever order table (rank, id):', [(b_ >> 4, b_ & 15) for b_ in ordv], 'last judge: lever %d own %d band %d gain %d verdict %d'
      % tuple(E.r32(S['OCC_gov_jg_' + k_]) for k_ in ('lever', 'own', 'band', 'gain', 'vd')))
rk_ = {b_ & 15: b_ >> 4 for b_ in ordv if b_ & 15 < 12}
check('106b-6 (106e owner ranking): lr_ord = 11 levers + 1 unused row, NO interpolation (6); rank 0 = paths + light clip; GEAA (5) ranks before '
      'the light radius (1); the resolution (3) last; the judge readout is filled', sorted(rk_) == [i_ for i_ in range(12) if i_ != 6]
      and all(rk_[i_] == 0 for i_ in (0, 10, 11)) and rk_[5] < rk_[1] and rk_[3] == max(rk_.values()) and sum(1 for b_ in ordv if b_ & 15 >= 12) == 1
      and E.r32(S['OCC_gov_jg_lever']) < 12, rk_)
if 'OCC_gov_whyr' in S:
    n_ = E.r32(S['OCC_gov_whyn']); w_ = [struct.unpack('<4B2Hh3H', bytes(E.mu.mem_read(S['OCC_gov_whyr'] + 16 * i_, 16))) for i_ in range(min(n_, 32))]
    check('106b-6b (telem): the why ring holds the steps (%d records; states %s; after 106b-1: %s)' % (n_, sorted(set(x_[0] for x_ in w_)), sorted(set(x_[0] for x_ in ring19))),
          n_ > 0 and all(x_[0] for x_ in w_) and any(x_[0] == 19 and x_[2] & 4 for x_ in ring19))   # (the 106b-1 give-backs: state 19, out-of-reach bit)
dyn_on(); E.mu.mem_write(S['g_popts_on'], b'\0')
# ---- task 106e: the light per-draw clip (L1) only CPU-bound with GPU headroom (owner 11-16: it saves OUR CPU and adds GPU light fill) ------
print('== task 106e: light clip only CPU-bound with GPU headroom, never GPU-bound, no resolution traded for it')
LTR = lambda: E.r32(S['OCC_gov_lv'] + 4)
def clip_run(secs, cpu0, gpu0, fill_per_ms=0.5, meter_ms=4.0, px=False):
    """the clip's meter (g_lgt_last_us -> gov_meter[1]) is meter_ms at level 0, half at 1, 0 at 2 (each level saves meter_ms / 2 of CPU and
    adds fill_per_ms x that on the GPU); dyn on + AQ on (policy 1: the size could be cut)"""
    dyn_on(); aq_on()
    sv = lambda: meter_ms * min(LTR(), 2) / 2.0
    def hk(k): E.w32(S['g_lgt_last_us'], int((meter_ms - sv()) * 1000))
    return run106(secs, lambda h, t: (cpu0 - sv(), gpu0 * ((h / 720.0) ** 2 if px else 1.0) + fill_per_ms * sv() + hy_of(h)), hk, est_err=NOISE)
e1 = clip_run(12, 40.0, 20.0)
print('  CPU-bound 40 / GPU 20 ms (headroom), clip 4 ms: clip levels %s, end %d, end H %d' % (sorted(set(r[3][1] for r in e1)), LTR(), H()))
check('106e-1: CPU-bound with GPU headroom: the light clip is shed (zero visual cost) and kept, the size untouched', LTR() >= 1 and H() == 720
      and e1[-1][3][1] == LTR(), (LTR(), H()))
e2 = clip_run(12, 36.0, 32.0, fill_per_ms=1.0)
print('  CPU-bound 36 / GPU 32 ms (no headroom: 1 ms fill per ms saved), clip 4 ms: clip max %d, end %d, size min %d, lever changes %d'
      % (max(r[3][1] for r in e2), LTR(), min(r[1] for r in e2), nchg(e2)))
check('106e-2: CPU-bound WITHOUT GPU headroom (the fill would make the GPU the limit): the light clip is not kept (end 0, at most one judged probe), '
      'and no resolution cut is traded for it (size stays 720: the gov8 load balance is gone)', LTR() == 0 and min(r[1] for r in e2) == 720
      and sum(1 for a_, b_ in zip(e2, e2[1:]) if b_[3][1] > a_[3][1]) <= 1, (LTR(), nchg(e2)))
e3 = clip_run(12, 22.0, 40.0, px=True)                 # (106f: the GPU time scales with the pixels - a cut that cannot help is now reverted)
print('  GPU-bound 22 / 40 ms, clip 4 ms: clip max %d, size end %d' % (max(r[3][1] for r in e3), H()))
check('106e-3: GPU-bound: the light clip is NEVER shed (it adds GPU work), the size takes the GPU load', all(r[3][1] == 0 for r in e3) and H() < 720, H())
E.w32(S['g_lgt_last_us'], 0)
dyn_on(); E.mu.mem_write(S['g_popts_on'], b'\0')
# ---- task 106f: the owner's GPU shed order (11-16 20:38) + PREDICTED, THEN PROVEN savings (skip what would not help, revert what did not) ----
print('== task 106f: GPU order GEAA > decals > particles > radius > object detail > size; skip small buckets; revert unproven steps; size last')
PTL = lambda: E.r32(S['OCC_gov_cl_lv'] + 4)
def ptl_cpu(ms):                                        # the particle update meter (gov_cyc_ptl) at full creation: ms x the kept share
    def f(k): E.w32(S['OCC_gov_cyc_ptl'], (E.r32(S['OCC_gov_cyc_ptl']) + int(ms * (1000, 750, 500, 333, 250)[PTL()] * E.r32(S['OCC_gov_tsc_us']))) & 0xffffffff)
    return f
KEEP = lambda v: (1.0, 0.75, 0.5, 0.333, 0.25)[v[9]]
def ph106f(dc=8.0, fx=6.0, lt=3.0, ob=12.0, aa=2.8, fx_thin=True):   # phases (ms) of each GPU lever's bucket at the current levels
    return lambda v: {22: aa / 7.0 * (7 - v[7]), 7: dc * 0.75 ** v[4] / 2, 9: dc * 0.75 ** v[4] / 2, 17: fx * (KEEP(v) if fx_thin else 1.0),
                      6: lt * 0.7 * ((8 - v[2]) / 8.0) ** 2, 10: lt * 0.3 * ((8 - v[2]) / 8.0) ** 2, 3: ob * (1.0 - 0.1 * v[6])}
def gpu106f(base, ph):                                  # true GPU: the scene part scales with the pixels, + the lever buckets, + the upscale
    return lambda h, t: (12.0, base * (h / 720.0) ** 2 + sum(ph(LVS()).values()) + hy_of(h))
def first106(recs, pick, v=1): return next((r[0] for r in recs if pick(r) >= v), None)
def seam106(on):
    E.w32(S['OCC_seam_sbud'], 0); E.mu.mem_write(S['OCC_g_seam_menu'], bytes([on])); E.mu.mem_write(S['OCC_g_seam_on'], bytes([on]))
check('106f-0: lr_ord GPU order: GEAA (5) < decals (2) < particles (7) < radius (1) < object detail (4) < size (3, last); AI (9) / tick (8) '
      'share the particles\' rank (106e CPU order); ranks 1 (FX layer) and 6 (camo / reflection) reserved: empty', [rk_[i_] for i_ in (5, 2, 7, 1, 4, 3)]
      == sorted(rk_[i_] for i_ in (5, 2, 7, 1, 4, 3)) and len({rk_[i_] for i_ in (5, 2, 7, 1, 4, 3)}) == 6 and rk_[9] == rk_[8] == rk_[7]
      and not {1, 6} & set(rk_.values()) and rk_[3] == max(rk_.values()), rk_)
# 1. GPU-bound ORDER WALK: every GPU lever has a real bucket; the first step of each comes in the owner's order, the size last
dyn_on(); aq_on(); seam106(1); E.w32(S['OCC_gov_odt_en'], 1); E.w32(S['OCC_gov_fast'], 0)   # (106g: the WINDOW path's walk; the fast lane: 106g-1)
p1 = ph106f()
f1 = run106(90, gpu106f(24.0, p1), feeds(seam_feed(), omni, phases(p1)), est_err=NOISE)
E.w32(S['OCC_gov_fast'], 1)
t1 = [first106(f1, lambda r: r[3][7]), first106(f1, lambda r: r[3][4]), first106(f1, lambda r: r[3][9]), first106(f1, lambda r: r[3][2]),
      first106(f1, lambda r: r[3][6]), next((r[0] for r in f1 if r[1] < 720), None)]
cut1 = next((r for r in f1 if r[1] < 720), None)
print('  GPU-bound 55.8 ms (scene 24 + GEAA 2.8 + decals 8 + particles 6 + lights 3 + objects 12): first step GEAA / decals / particles / radius / '
      'object detail / size at %s s; levels at the first cut %s; end %s H %d' % ([x_ and round(x_, 2) for x_ in t1], cut1 and cut1[3], f1[-1][3], H()))
check('106f-1 (window path, gov_fast 0): GPU-bound: the first step of each lever in the owner order - GEAA < decals < particles < light radius < object detail < the size',
      None not in t1 and all(a_ < b_ for a_, b_ in zip(t1, t1[1:])), t1)
check('106f-1: ... the size only after decals / particles / radius are spent (at their max, or the next step not worth it) and no CPU-only lever moved (AI, tick)',
      cut1 is not None and cut1[3][4] == 4 and cut1[3][9] >= 3 and cut1[3][2] == 4 and all(r[3][10] == 0 and r[3][11] == 0 for r in f1), cut1 and cut1[3])
#     (particles 3 -> 4 saves 6 ms x (1/3 - 1/4) = 0.5 ms < 2 % of the target: not worth a step, so the size may go with particles at 3)
# 2. CPU-bound ORDER WALK (106e ranking kept): GEAA (its CPU bucket) before the particles (CPU meter), the GPU-only levers never, even with phases
dyn_on(); aq_on(); seam106(1)
c2 = lambda h, t: (40.0 - 0.5 * SEAML() - 6.0 * (1.0 - (1.0, 0.75, 0.5, 0.333, 0.25)[PTL()]), 14.0)
f2 = run106(40, c2, feeds(seam_feed(cpu_ms=lambda L: 0.5 * (7 - L)), ptl_cpu(6.0), omni, phases(ph106f(aa=0.5))), est_err=NOISE)
tg2, tp2 = first106(f2, lambda r: r[3][7]), first106(f2, lambda r: r[3][9])
print('  CPU-bound 40 ms (GEAA 3.5 ms CPU, particles 6 ms CPU) with GPU phases fed: GEAA step 1 at %s s, particles at %s s, GPU-only levels max %s'
      % (tg2 and round(tg2, 2), tp2 and round(tp2, 2), max(r[3][2] + r[3][4] + r[3][6] for r in f2)))
check('106f-2: CPU-bound: GEAA before the particles (106e order unchanged); decals / radius / object detail / size never step (GPU-only levers)',
      tg2 is not None and tp2 is not None and tg2 < tp2 and all(r[3][2] == r[3][4] == r[3][6] == 0 and r[1] == 720 for r in f2), (tg2, tp2))
# 3. SKIP a lever whose bucket is small: decals cost 0.3 ms on screen (its rank comes first) -> never stepped, the particles (6 ms) go instead
dyn_on(); aq_on(); seam106(0); E.w32(S['g_res_cur'], 2)
p3 = ph106f(dc=0.3, lt=0.0, ob=0.0)
f3 = run106(20, gpu106f(30.0, p3), phases(p3), est_err=NOISE)
print('  GPU-bound 36.3 ms, decals 0.3 ms, particles 6 ms: decal levels %s, particle level end %d, first particle step %s s'
      % (sorted(set(r[3][4] for r in f3)), PTL(), first106(f3, lambda r: r[3][9])))
check('106f-3: a lever whose bucket is not costing much (decals 0.3 ms) is skipped in the walk; the next lever that helps (particles) steps and is kept',
      all(r[3][4] == 0 for r in f3) and PTL() >= 1 and first106(f3, lambda r: r[3][9]) is not None and first106(f3, lambda r: r[3][9]) <= 2.0, PTL())
# 4. REVERT a step whose proven gain is ~0: thinning the particles does not shrink their 6 ms phase -> reverted, held (doubling), few probes
dyn_on(); aq_on(); seam106(0); E.w32(S['g_res_cur'], 2)
p4 = ph106f(dc=0.0, lt=0.0, ob=0.0, fx_thin=False)
f4 = run106(30, gpu106f(30.0, p4), phases(p4), est_err=NOISE)
l4 = [r[3][9] for r in f4]; n4 = sum(1 for a_, b_ in zip(l4, l4[1:]) if b_ > a_)
g4 = struct.unpack('<6h2H', bytes(E.mu.mem_read(S['OCC_lr_gain'] + 16 * 7, 16)))
print('  GPU-bound 36 ms, particles 6 ms that thinning does not shrink: probes %d in 30 s, level 0 on %.0f%% of the frames, end %d, proven gain %d us '
      'resource %d verdict %d' % (n4, 100.0 * l4.count(0) / len(l4), l4[-1], g4[5], g4[7] & 3, g4[7] >> 4))
check('106f-4: a step that proved ~0 gain is reverted (verdict none, end 0, level 0 on >= 85% of the frames) and held off (<= 3 probes in 30 s)',
      l4[-1] == 0 and 1 <= n4 <= 3 and l4.count(0) >= 0.85 * len(l4) and g4[7] == 2 and abs(g4[5]) < 300, (n4, g4))
# 5. the size ONLY when nothing else helps: every other bucket small -> the size cuts at once (no wait for levers that would not help)
dyn_on(); aq_on(); seam106(0)
p5 = ph106f(dc=0.3, fx=0.3, lt=0.0, ob=0.5)
f5 = run106(15, gpu106f(36.0, p5), phases(p5), est_err=NOISE)
c5 = next((r for r in f5 if r[1] < 720), None)
print('  GPU-bound 37.1 ms, every lever bucket small: first size cut at %s s, other levels max %s, end H %d' % (c5 and round(c5[0], 2), max(VIS(r[3]) - r[3][5] for r in f5), H()))
check('106f-5: nothing else would help -> the size goes (first cut <= 3 s) and no other lever steps', c5 is not None and c5[0] <= 3.0
      and all(VIS(r[3]) == r[3][5] for r in f5), c5 and c5[0])
# ---- task 106g: the FAST LANE (owner 11-16 23:07: react within a frame or two on real-time / frame-late data; docs/modules/governor.md) ----
print('== task 106g: fast lane - per-frame spike plans in the owner order, proportional jumps, per-step judge + revert, no oscillation')
SP = [0.0]                                              # load scale of the lever buckets (the spike), set by the model from game time
def phases_lag(ph, lag=2):                              # a phase sample EVERY frame (cheap markers, release) of the frame rendered `lag` frames ago
    q = []
    def f(k):                                           # (the GPU busy estimate comes from the same readback: lagged the same)
        q.append((LVS(), SP[0], E.r32(S['g_gpu_fr_us'])))
        lv_, sc_, ge_ = q[max(0, len(q) - 1 - lag)]
        E.w32(S['g_gpu_fr_us'], ge_)
        for i_ in range(25): E.w32(S['OCC_gov_ph'] + 4 * i_, 0)
        for i_, v_ in ph(lv_).items(): E.w32(S['OCC_gov_ph'] + 4 * i_, int(v_ * sc_ * 1000))
        E.w32(S['OCC_gov_ph_new'], 1)
    return f
def gpu106g(base, ph, t0=3.0, pre=0.3, scene0=10.0):    # fits before t0 (scene0 + buckets x pre), then the 106f-1 spike (base + every bucket)
    def m(h, t):
        SP[0] = 1.0 if t >= t0 else pre
        sc_ = base if t >= t0 else scene0
        return (12.0, sc_ * (h / 720.0) ** 2 + SP[0] * sum(ph(LVS()).values()) + hy_of(h))
    return m
GFI = lambda: (E.r32(S['OCC_gov_gf_plans']), E.r32(S['OCC_gov_gf_n']), bytes(E.mu.mem_read(S['OCC_gov_gf_ord'], 8)))
def plan_log(log):                                      # every new plan: (frame, LR ids in the order applied)
    def f(k):
        n_, c_, o_ = GFI()
        if not log or log[-1][0] != n_: log.append((n_, k, list(o_[:c_])))
    return f
RK = lambda id_: rk_[id_]
TGT = 2 * PER
# 1. SPIKE RESPONSE: the 106f-1 load (55.8 ms, every GPU bucket live) arrives at t = 3 s on a scene that fitted; window path vs fast lane
res106g = {}; ic106g = {}
for fast_ in (0, 1):
    dyn_on(); aq_on(); seam106(1); E.w32(S['OCC_gov_odt_en'], 1); E.w32(S['OCC_gov_fast'], fast_)
    p1g = ph106f(); lg_ = []; ic_ = []
    r_ = run106(40 if fast_ else 60, gpu106g(24.0, p1g), feeds(seam_feed(), omni, phases_lag(p1g), plan_log(lg_), lambda k: ic_.append(E.vt_n)), est_err=NOISE)
    di_ = [b_ - a_ for a_, b_ in zip(ic_, ic_[1:])]; ic106g[fast_] = (sorted(di_[30:85])[27], max(di_[85:]))   # (median before the spike from 1 s; max after it)
    sp_ = [x_ for x_ in r_ if x_[0] >= 3.0]
    cut_ = next((x_ for x_ in sp_ if x_[1] < 720), None)
    inb_ = next((i_ for i_, x_ in enumerate(sp_) if x_[2] <= TGT + 0.01 and all(y_[2] <= TGT + 0.01 for y_ in sp_[i_:i_ + 30])), None)
    res106g[fast_] = (cut_, inb_, sp_, lg_, r_)
E.w32(S['OCC_gov_fast'], 1)
(cw, iw, sw, _, _), (cf, inf, sf, lgf, rf) = res106g[0], res106g[1]
print('  spike 55.8 ms at 3 s: WINDOW path first size cut +%s s, at the target after %s frames; FAST lane first cut +%s s (%s frames), at the target after %s frames '
      '(%s s); plans %s' % (cw and round(cw[0] - 3.0, 2), iw, cf and round(cf[0] - 3.0, 2), cf and sf.index(cf), inf, inf is not None and round(sf[inf][0] - 3.0, 2),
      [(k_, [LR for LR in o_]) for _, k_, o_ in lgf[1:]]))
check('106g-1: a GPU-bound spike reaches the needed reduction (frames at the 30 FPS target, held for 30 frames) within 45 frames (1.5 s) of its start '
      '(window path: the size alone came after ~20 s)', inf is not None and inf <= 45 and cw is not None and cw[0] - 3.0 > 10.0, (inf, cw and cw[0]))
print('  gov_step instructions per frame (emulator count): steady before the spike %d (fast lane off) / %d (on): +%d; worst frame after the spike %d (off) / %d (on)'
      % (ic106g[0][0], ic106g[1][0], ic106g[1][0] - ic106g[0][0], ic106g[0][1], ic106g[1][1]))
check('106g-1: ... fast-lane cost: <= 400 instructions per steady frame, worst (plan) frame <= 60000 instructions', ic106g[1][0] - ic106g[0][0] <= 400 and ic106g[1][1] <= 60000,
      (ic106g[1][0] - ic106g[0][0], ic106g[1][1]))
check('106g-1: ... every plan applies its levers in the owner order (ranks non-decreasing), the size (rank 8) only as a plan\'s last step',
      len(lgf) > 1 and all(all(RK(a_) <= RK(b_) for a_, b_ in zip(o_, o_[1:])) and (3 not in o_ or o_[-1] == 3) for _, _, o_ in lgf[1:]), lgf[1:])
check('106g-1: ... the size only once decals / particles / radius / object detail are spent (max or not worth a step), no CPU-only lever moved (AI, tick)',
      cf is not None and cf[3][4] == 4 and cf[3][9] >= 3 and cf[3][2] == 4 and cf[3][6] == 4 and all(r_[3][10] == 0 and r_[3][11] == 0 for r_ in rf), cf and cf[3])
# 2. NO OSCILLATION on a steady load: GPU-bound 40 ms (120 %: one plan, then it holds), and 35 ms (105 %: under the trigger - the window path alone)
for g_, want_ in ((44.0, 'one'), (35.0, 'none')):
    dyn_on(); aq_on(); seam106(0); SP[0] = 1.0
    p2g = ph106f(dc=8.0, fx=6.0, lt=3.0, ob=0.0, aa=0.0)
    n0_ = E.r32(S['OCC_gov_gf_plans'])
    r2_ = run106(30, lambda h, t, b_=g_ - 17.0: (12.0, b_ * (h / 720.0) ** 2 + sum(p2g(LVS()).values()) + hy_of(h)), feeds(omni, phases_lag(p2g)), est_err=NOISE)
    np_ = E.r32(S['OCC_gov_gf_plans']) - n0_; ch_ = nchg(r2_, 5.0); hs_ = sorted(set(r_[1] for r_ in r2_ if r_[0] >= 5.0))
    chl_ = [(round(b_[0], 2), a_[3], b_[3]) for a_, b_ in zip(r2_, r2_[1:]) if b_[0] >= 3.0 and a_[3] != b_[3]]
    print('  steady GPU-bound %.0f ms (%.0f %%): fast plans %d, level changes after 5 s %d, sizes after 5 s %s, end %s; changes after 3 s %s' % (g_, 100 * g_ / TGT, np_, ch_, hs_, r2_[-1][3], chl_))
    if want_ == 'one':
        check('106g-2: steady 132 % load: the fast lane plans (<= 3 plans: + follow-ups), then NO level change after 5 s (no oscillation), at the target', 1 <= np_ <= 3 and ch_ == 0
              and all(r_[2] <= TGT + 0.01 for r_ in r2_ if r_[0] >= 5.0), (np_, ch_))
    else:
        check('106g-2: steady 105 % load (under the 115 % trigger, +-6 % frame noise): no fast plan (the window path trims it as before)', np_ == 0, np_)
# 3. NO-GAIN steps reverted: particle thinning that does not shrink its phase, and decals whose phase does not shrink, in a 120 % spike
dyn_on(); aq_on(); seam106(0); SP[0] = 1.0
p3g = lambda v: {7: 3.0, 9: 3.0, 17: 6.0}                # decal + particle phases that no step shrinks
rv0 = E.r32(S['OCC_gov_gf_rev'])
r3_ = run106(20, lambda h, t: (12.0, 28.0 * (h / 720.0) ** 2 + 12.0 + hy_of(h)), phases_lag(p3g), est_err=NOISE)
l3d = [r_[3][4] for r_ in r3_]; l3p = [r_[3][9] for r_ in r3_]
gd_ = struct.unpack('<6h2H', bytes(E.mu.mem_read(S['OCC_lr_gain'] + 16 * 2, 16))); gp_ = struct.unpack('<6h2H', bytes(E.mu.mem_read(S['OCC_lr_gain'] + 16 * 7, 16)))
print('  spike 40 ms, decals / particles that do not shrink their phases: fast reverts %d, decal levels %s (end %d), particle levels %s (end %d), verdicts %d / %d, '
      'end H %d' % (E.r32(S['OCC_gov_gf_rev']) - rv0, sorted(set(l3d)), l3d[-1], sorted(set(l3p)), l3p[-1], gd_[7] >> 4, gp_[7] >> 4, H()))
check('106g-3: steps that did not relieve their own phases are reverted (verdict none) and held: decals / particles end at 0, at 0 on >= 90% of the frames; '
      'the size takes the load', E.r32(S['OCC_gov_gf_rev']) - rv0 >= 2 and l3d[-1] == 0 and l3p[-1] == 0 and l3d.count(0) >= 0.9 * len(l3d)
      and l3p.count(0) >= 0.9 * len(l3p) and gd_[7] >> 4 == 0 and gp_[7] >> 4 == 0 and H() < 720, (l3d[-1], l3p[-1], H()))
check('106g-3: ... the unproven decal step was a single probe step (no jump without a proven gain)', max(l3d) == 1, max(l3d))
# 4. CPU-bound spikes are not the fast lane's (stage 1): no plan
dyn_on(); aq_on(); seam106(0)
n4_ = E.r32(S['OCC_gov_gf_plans'])
run106(8, lambda h, t: (45.0, 14.0), phases_lag(lambda v: {17: 2.0}), est_err=NOISE)
check('106g-4: a CPU-bound spike (45 ms CPU, GPU 14) starts no fast plan (stage 1 is GPU-bound only)', E.r32(S['OCC_gov_gf_plans']) == n4_)
E.w32(S['OCC_gov_odt_en'], 0); seam106(0); E.w32(S['g_res_cur'], 6)
dyn_on(); E.mu.mem_write(S['g_popts_on'], b'\0')
print('== BUG-018 7: the evidence signal (gov_gpu_evidence: frame, cpu, gpu wait, gpu, target in us)')
ev = lambda *a: E.call(S['OCC_gov_gpu_evidence'], args=a) or E.mu.reg_read(UC_X86_REG_EAX)
cases = [((33400, 10800, 900, 31000, 33333), 4, 'HW b30: capped, LIMIT 21 ms, GPU wait 0.9, estimate 31 -> capped'),
         ((50000, 12000, 16700, 40000, 33333), 1, 'GPU 40 at 30: frames 50, CPU waits 16.7 on the GPU -> GPU wait'),
         ((36000, 12000, 23500, 35000, 33333), 3, 'late, little slack, big GPU wait -> GPU wait + late'),
         ((36000, 34000, 1000, 35000, 33333), 2, 'late, slack 3% of the target, little GPU wait, estimate > CPU -> late'),
         ((33400, 19000, 1000, 16000, 16667), 0, 'FRAME RATE 60, CPU 19: missed vblank = slack, no GPU wait -> 0'),
         ((45000, 40000, 5000, 32000, 33333), 0, 'gov9: CPU-bound 40 with pipelined waits 11% (GPU 32 < 95% CPU) -> 0'),
         ((33400, 12000, 4000, 30000, 33333), 4, 'capped with slack and some GPU wait -> still capped (veto first)'),
         ((33400, 12000, 20800, 32500, 33333), 1, 'at the target, NO slack (0.6 ms), CPU waits 20.8 on the GPU -> GPU wait (not capped)')]
for a, want, name in cases:
    got = ev(*a); check('7: %s' % name, got == want, '(got %d)' % got)

print('== BUG-018 8: busy estimate: limiter point + Present-side GPU time (gov_gpu_busy)')
GMN = 26
def busy(gc, lm=None, pp=0, ovl=0):
    for k_, (g_, c_) in enumerate(gc):
        E.w32(S['OCC_gov_gm_g'] + 4 * k_, int(g_ * 1000)); E.w32(S['OCC_gov_gm_c'] + 4 * k_, int(c_ * 1000))
    E.w32(S['OCC_gov_lm_ok'], 1 if lm else 0)
    if lm: E.w32(S['OCC_gov_lm_g'], int(lm[0] * 1000)); E.w32(S['OCC_gov_lm_c'], int(lm[1] * 1000))
    E.w32(S['OCC_gov_pp_us'], int(pp * 1000)); E.w32(S['OCC_gov_ovl_us'], int(ovl * 1000))
    E.call(S['OCC_gov_gpu_busy']); return E.r32(S['OCC_gov_gpu_busy_last']) / 1000.0
# capped frame at 432 (HW sample shape): CPU issues phases 1..22 over 0..10 ms, the GPU keeps ~1 ms behind and does
# 0.5 ms per phase (11 ms scene); phase 22 -> limiter (glow / HUD / upscale) issued 10..11 ms = 6 ms of GPU work
# (upscale 4.8) done by 18; limiter 11 -> 30 ms; SCOPE A/B + PRESENT issued at 30, executed at 30.2
gc = [(0.0, 0.0)] + [(1.0 + 0.5 * k_, 10.0 * k_ / 22.0) for k_ in range(1, 23)] + [(30.2, 30.0)] * 3
real = 12.0 + 6.0
b_old = busy(gc); b_new = busy(gc, lm=(18.0, 11.0)); b_pp = busy(gc, lm=(18.0, 11.0), pp=0.9, ovl=0.3)
print('  without the limiter point %.1f ms, with it %.1f ms, + Present side (0.9 - overlay 0.3) %.1f ms (GPU work %.1f + 0.6)' % (b_old, b_new, b_pp, real))
check('8: without the limiter point the last phase (HUD / upscale, 6 ms) is dropped at a 30 cap', abs(b_old - (real - 6.0)) < 1.0)
check('8: limiter point: the last phase counted (within 10% of the work)', abs(b_new - real) <= 0.1 * real)
check('8: Present-side GPU time added minus our overlay (+0.6 ms), gov_busy_pp = 600', abs(b_pp - b_new - 0.6) < 0.01 and E.r32(S['OCC_gov_busy_pp']) == 600)
# GPU-bound frame (no limiter wait): the limiter point changes nothing
gc2 = [(0.0, 0.0)] + [(2.0 + 1.3 * k_, 9.0 * k_ / 22.0) for k_ in range(1, 23)] + [(33.0, 9.6)] * 3
b2a = busy(gc2); b2b = busy(gc2, lm=(31.0, 9.5))
check('8: GPU-bound frame (the GPU behind all frame): same estimate with or without the limiter point', abs(b2a - b2b) < 0.05, '(%.2f / %.2f)' % (b2a, b2b))
check('8: Present side capped at 4 ms (a flip stall is not render work)', abs(busy(gc, lm=(18.0, 11.0), pp=20.0) - b_new - 4.0) < 0.01)
E.w32(S['OCC_gov_lm_ok'], 0); E.w32(S['OCC_gov_pp_us'], 0); E.w32(S['OCC_gov_ovl_us'], 0)

print('== BUG-018 9: lm_gmark (lim_wrap) -> gpu_frame -> gov_lm_*')
b = E.mem(0x0BD983, 5); check('lim_wrap still at 0xBD983', b[0] == 0xE8 and 0x0BD983 + 5 + struct.unpack('<i', b[1:])[0] == S['lim_wrap'])
ends = []; kicks = []
E.stubs[0x181C30] = ('EndVis', 1, lambda a: ends.append(('end', a[0])) or 0); E.stubs[0x181C00] = ('BeginVis', 0, lambda a: 0)
E.stubs[0x188180] = ('KickOff', 0, lambda a: ends.append(('kick',)) or 0)
E.stubs[0x0BB060] = ('limiter', 0, lambda a: 0)
dp0 = E.r32(0x192390); E.w32(0x192390, 0x80F00000)
E.mu.mem_write(S['g_gmark'], b'\1'); E.w32(S['g_gm_set'], 2); E.w32(S['g_gm_mask'] + 8, 1)   # set 2: WB issued
E.mu.mem_write(S['g_lm_iss'], b'\0\0\0\0')
E.vt_base = 7000000; E.call(S['lim_wrap']); E.call(S['lim_wrap'])
LM0 = S.get('LM_SLOT0', 0x44E)
print('  calls', ends, 'iss', list(E.mem(S['g_lm_iss'], 3)))
check('lim_wrap: one LM report (slot LM_SLOT0 + set) BEFORE the kick, first limiter call of the frame only', ends[:2] == [('end', LM0 + 2), ('kick',)] and ends.count(('end', LM0 + 2)) == 1 and E.mem(S['g_lm_iss'], 3) == b'\0\0\1')
check('LM slot in the registry block 0x44E..0x450, clear of the marker block (0x400 + 3 x 26) and flares', LM0 == 0x44E and S['GM_SLOT0'] + 3 * GMN <= LM0 and LM0 + 2 < 0x500)
lm_tsc = E.r32(S['g_lm_tsc'] + 8)
# gpu_frame for set 2 (frame-2): every marker issued, GPU ns = 1000 us x k, CPU TSC = WB + k * 0.5 ms; LM at 30 ms GPU
for k_ in range(GMN): E.w32(S['g_gm_tsc'] + 4 * (2 * GMN + k_), (lm_tsc - 12 * 1000 * TPU + int(k_ * 500 * TPU)) & 0xffffffff)
E.w32(S['g_gm_mask'] + 8, (1 << GMN) - 1); E.w32(S['g_gm_set'], 1)
def gv(a):
    sl, pc, pts = a
    E.w32(pc, 1)
    E.w32(pts, (30000000 if sl == LM0 + 2 else (sl - S['GM_SLOT0'] - 2 * GMN) * 1000000) & 0xffffffff); E.w32(pts + 4, 0); return 0
E.stubs[0x1810F0] = ('GetVis', 3, gv)
E.w32(S['g_gcal'], 1024); E.w32(S['OCC_gov_tsc_us'], TPU)   # (the legacy runs' tsc_calibrate may have left 1399 / 1401)
E.call(S['gpu_frame'])
print('  gov_lm_ok %d g %d us c %d us' % (E.r32(S['OCC_gov_lm_ok']), E.r32(S['OCC_gov_lm_g']), E.r32(S['OCC_gov_lm_c'])))
check('gpu_frame: limiter point read for that set: GPU 30000 us, CPU 12000 us after window begin, ok = 1, iss cleared',
      E.r32(S['OCC_gov_lm_ok']) == 1 and E.r32(S['OCC_gov_lm_g']) == 30000 and abs(E.r32(S['OCC_gov_lm_c']) - 12000) <= 1 and E.mem(S['g_lm_iss'], 3)[2] == 0)
E.w32(0x192390, dp0); E.mu.mem_write(S['g_gmark'], b'\0')
for a_ in (0x181C30, 0x181C00, 0x188180, 0x0BB060, 0x1810F0): E.stubs.pop(a_, None)
print('ALL OK' if ok_all else 'FAILURES')
sys.exit(0 if ok_all else 1)
