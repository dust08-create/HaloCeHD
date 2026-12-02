#!/usr/bin/env python3
"""emu_t0d2tools.py - task 015 (gov12 T0d-2) PC-side tools: tools/measure/t0d2_bench.py (one scripted run -> one JSON), t0d2_matrix.py (the
resumable driver) and t0d2_model.py (the expected per-frame saving of the GPU path), against hw.py's Sim (the --dry-run console, with a
subclass that answers the telem pokes: settings apply, t0d_reset, t0d_snap_req, presents / draw counters) and the build's own .syms / .map
(every symbol the tools address exists, the draw counters are contiguous, the settings block is the 29 bytes the bench pokes).
  - bench: configs parse / reject; ONE poke of the changed span of the set_* block (a second run with the same settings pokes none), the
    apply request only when resolution / AA / dynamic / vsync / frame rate changed; governor off, slow-down 1870 / 1000, t0d on; scene via
    hw.scene_load (the input uploaded BEFORE it, played right after it); the g_dyn_H check of r540 / r432; the reset BEFORE the window; the snapshot read; conditions read
    back (a wrong one -> ok false, exit 4); the JSON (schema, summary numbers = what the Sim's counters say); restore;
  - matrix: 48 + 3 runs in order, interleaved repeats, resumable, retries (not sent once, not as configured once), stops (console down,
    two failures), the hw.py command line;
  - model: arithmetic on hand-computed numbers in all four load scenarios.
usage: emu_t0d2tools.py build.xbe build.map"""
import sys, os, re, json, struct, tempfile, shutil, subprocess
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools')); sys.path.insert(0, os.path.join(ROOT, 'tools', 'measure'))
import hw
import t0d_read as T
import t0d2_bench as B
import t0d2_matrix as M
import t0d2_model as MO

xbe, mp = sys.argv[1], sys.argv[2]
syms = os.path.splitext(mp)[0] + '.syms'
fails = []
def check(name, ok, info=''):
    print('  %-100s %s %s' % (name, 'OK' if ok else 'FAIL', info if not ok else ''))
    if not ok: fails.append(name)
    return ok

A = T.load_syms(syms)
if 't0d_snap_req' not in A:
    print('== release / playtest build: no T0d-2 symbols, nothing to check'); print('ALL OK'); sys.exit(0)

print('== symbols')
need = ['t0d_on', 't0d_reset', 't0d_margin_us', 't0d_spin_us', 't0d_pred_lat_us', 't0d_snap_req', 't0d_snap', 't0d_snap_cons', 't0d_snap_seq',
        't0d_snap_seqn', 't0d_st', 'telem_apply_req', 'telem_applied', 'telem_presents', 'tl_dc_n', 'tl_dc_idx', 'tl_dc_vn', 'g_slow_pm',
        'g_slow_mode', 'g_gov_en', 'g_occ_on', 'g_res_W', 'g_res_H', 'g_res_msidx', 'g_dyn_H', 'set_res_menu', 'set_vsync', 'set_occ', 'set_stats'] + \
       sorted({k for r in B.RES.values() for k in r if not k.startswith('_')}) + ['set_vsync_sp', 'set_fps_sp', 'set_fps']
miss = [k for k in need if k not in A]
check('every symbol the bench addresses exists in the build', not miss, miss)
check('draw counters tl_dc_n / _idx / _vn are 26 dwords apart, contiguous (the bench reads them in one 312-byte peek)',
      A['tl_dc_idx'] - A['tl_dc_n'] == 104 and A['tl_dc_vn'] - A['tl_dc_idx'] == 104, [hex(A[k]) for k in ('tl_dc_n', 'tl_dc_idx', 'tl_dc_vn')])
blk = [k for k in A if k.startswith('set_')]
check('the settings block is the 29 bytes set_res_menu .. set_vsync, every set_* the bench writes inside it',
      A['set_vsync'] - A['set_res_menu'] + 1 == 29 and all(A['set_res_menu'] <= A[k] <= A['set_vsync'] for k in
      sorted({k for r in B.RES.values() for k in r if not k.startswith('_')}) + ['set_vsync_sp', 'set_fps_sp', 'set_occ', 'set_stats']))


# ---------------------------------------------------------------------------------------------------------------- the console
BASE_GPU = {'r720aa2': 22000, 'r720': 17000, 'r540': 12000, 'r432': 9000}      # GPU busy us per frame, culler off
CPU_ON, CPU_OFF, FH, PERIOD = 14000, 15500, 1200, 33333


class ConSim(hw.Sim):
    """hw.Sim + the telem module's answers to the pokes the bench makes (memory is s.mem; peeks of the counters are computed)"""
    def __init__(s, **kw):
        super().__init__('game', 'a10', build='v2.15-t015b', **kw)
        s.pokes, s.applies, s.resets, s.snaps, s.order = [], 0, 0, 0, []
        s.m(A['set_res_menu'], bytes([1, 2, 0, 0, 0, 1, 0, 0, 0, 0, 1] + [0] * 18))       # an arbitrary current block (res 720 off, etc.)
        s.m(A['set_vsync_sp'], b'\x00'); s.m(A['set_vsync'], b'\x00'); s.m(A['set_fps'], b'\x01'); s.m(A['set_fps_sp'], b'\x01')
        s.w32(A['g_res_W'], 640); s.w32(A['g_res_H'], 480); s.w32(A['g_res_msidx'], 0); s.w32(A['g_slow_pm'], 1000); s.w32(A['g_slow_mode'], 0)
        s.m(A['g_gov_en'], b'\x01'); s.m(A['g_occ_on'], b'\x00'); s.t_reset = None; s.pres_reset = 0
    def m(s, a, b): s.w(a, bytes(b))
    def w32(s, a, v): s.w(a, struct.pack('<I', v))
    def g32(s, a): return struct.unpack('<I', bytes(s.mem.get(a + i, 0) for i in range(4)))[0]
    def g8(s, a): return s.mem.get(a, 0)
    def cfg(s):
        sp = lambda k: s.g8(A[k])
        res = ('r432' if sp('set_dyn_min') == 1 else 'r540') if sp('set_dyn_sp') else 'r720aa2' if sp('set_msaa_sp') else 'r720'
        return dict(res=res, culler=s.g8(A['set_occ']), slow=s.g32(A['g_slow_pm']) > 1000)
    def c_poke(s, c):
        a = int(str(c['addr']), 0); d = bytes.fromhex(str(c['hex'])); r = super().c_poke(c)
        s.pokes.append((a, d.hex()))
        hit = lambda k: a <= A[k] < a + len(d)
        if hit('telem_apply_req') and d[A['telem_apply_req'] - a]:
            s.applies += 1; s.order.append('apply'); s.w32(A['telem_applied'], s.g32(A['telem_applied']) + 1); s.m(A['telem_apply_req'], b'\0')
            r_ = s.cfg()['res']; s.w32(A['g_res_W'], 960 if r_ == 'r540' else 1280); s.w32(A['g_res_H'], 540 if r_ == 'r540' else 720)
            s.w32(A['g_res_msidx'], 1 if r_ == 'r720aa2' else 0); s.w32(A['g_dyn_H'], {'r540': 540, 'r432': 468}.get(r_, 0))
            s.m(A['set_vsync'], bytes([s.g8(A['set_vsync_sp'])])) if not s.no_eff else None
            s.m(A['set_fps'], bytes([s.g8(A['set_fps_sp'])])) if not s.no_eff else None
        if hit('set_occ'): s.m(A['g_occ_on'], bytes([2 if s.g8(A['set_occ']) else 0]))
        if hit('t0d_reset') and s.g32(A['t0d_reset']):
            s.resets += 1; s.order.append('reset'); s.w32(A['t0d_reset'], 0); s.pres_reset = int(s.presents)
            s.dc0 = None
        if hit('t0d_snap_req') and s.g32(A['t0d_snap_req']):
            s.snaps += 1; s.order.append('snap'); s.w32(A['t0d_snap_req'], 0); s.snapshot()
        return r
    no_eff = False
    def frames(s): return max(int(s.presents) - s.pres_reset, 0)
    def snapshot(s):
        c = s.cfg(); n = s.frames(); pm = s.g32(A['g_slow_pm']); f = pm / 1000.0
        busy = BASE_GPU[c['res']] * (0.85 if c['culler'] else 1.0)
        cpu = (CPU_ON if c['culler'] else CPU_OFF) * (f if c['slow'] else 1.0)
        d = [0] * T.NST; d[0] = n; d[6] = int(FH / f) * n if c['culler'] else 0; d[5] = int(FH) * n if c['culler'] else 0      # d[6] native, d[5] wall (already slowed)
        g = T.T_G; d[g] = n; d[g + 1] = n; d[g + 2] = int(busy) * n; d[g + 3] = int(busy) * n; d[g + 6] = n; d[g + 7] = PERIOD * n
        d[g + 8] = n; d[g + 9] = int(cpu) * n; d[g + 10] = int(cpu / f) * n
        cu = T.T_CUM
        if c['culler']: d[cu:cu + 6] = [n, n, 1000 * n, 100 * n, 50 * n, 10 * n]       # frames, windows, ptris, ptocc, otests, occl
        if s.g32(A['t0d_on']) & 64:                  # task 021: the M block (meter = the fh span, all of it inside the span)
            mt_ = int(FH / f) * n if c['culler'] else 0
            d[T.T_M:T.T_M + 8] = [n, n if c['culler'] else 0, mt_, mt_, mt_, 0, 0, mt_]
        q = T.T_QA; d[q + T.Q_NV] = n
        for h in range(16): d[q + T.Q_PRED + 4 * h:q + T.Q_PRED + 4 * h + 4] = [max(60 - 4 * h, 0), 5, 10, 25]
        s.w(A['t0d_snap'], struct.pack('<%dI' % T.NST, *d)); s.w(A['t0d_snap_cons'], struct.pack('<128I', *([0] * 128)))
        s.w32(A['t0d_snap_seqn'], 0)
    def c_peek(s, c):
        a = int(str(c['addr']), 0); n = int(c.get('len', 4)); P = int(s.presents); dr = 700 if s.cfg()['culler'] else 1000
        s.w32(A['telem_presents'], P)
        if a <= A['tl_dc_n'] < a + n or a == A['tl_dc_n']:                            # draws/frame by phase 3 = dr (cumulative)
            s.w(A['tl_dc_n'], struct.pack('<26I', *([0] * 3 + [dr * P] + [0] * 22)))
            s.w(A['tl_dc_idx'], struct.pack('<26I', *([0] * 3 + [dr * 30 * P] + [0] * 22))); s.w(A['tl_dc_vn'], struct.pack('<26I', *([0] * 26)))
        return super().c_peek(c)


def _scene_stub(name, expect=None, tol=0.01):
    hw.DRY.log.append(dict(cmd='SCENE', name=name, _t=__import__('time').time()))
    return dict(hw.core_load(), scene=name)
hw.scene_load = _scene_stub                                      # (the real one needs the console's scene files: tests/test_hw.py covers it)


def new_sim():
    sim = ConSim(); hw.DRY = sim; hw.TS = 0.01; hw.CALLS[:] = []; hw.DEADLINE = None
    return sim


def bench(sim, name, rep=0, out=None, window=120, settle=30, **kw):
    con = B.HwCon(hw)
    return B.run_bench(con, A, B.parse_config(name), rep, kw.pop('scene', 'b30_battle'), kw.pop('input_spec', 'hold:0,32767,300'), settle, window,
                       wall_cap=20.0, out_dir=out, **kw)


tmp = tempfile.mkdtemp(prefix='t0d2tools_')
try:
    print('== config names')
    c = B.parse_config('r720aa2_c1_s187_v1')
    check('parse: resolution, culler, slow, vsync', c == dict(name='r720aa2_c1_s187_v1', res='r720aa2', culler=1, slow=187, vsync=1), c)
    bad = []
    for n in ('r1080_c1_s0_v1', 'r720_c2_s0_v1', 'r720_c1_s100_v1', 'r720_c1_s0_v2', 'r720_c1_s0', 'x'):
        try: B.parse_config(n); bad.append(n)
        except B.BenchError: pass
    check('parse: unknown names rejected', not bad, bad)
    w = B.wanted_settings(c)
    check('wanted: 720p MSAA 2x, dynamic resolution off, FRAME RATE 30, VSYNC ON (list position 0), culler on, overlay off',
          w == dict(set_res_sp=3, set_msaa_sp=1, set_dyn_sp=0, set_dyn_max=0, set_dyn_min=0, set_vsync_sp=0, set_fps_sp=0, set_occ=1, set_stats=0), w)
    try: B.wanted_settings(B.parse_config('r720_c1_s187_v0')); off_ok = True
    except B.BenchError: off_ok = False
    check('wanted: a V-sync OFF config is refused (no OFF mode, D-arch-77)', not off_ok)
    w = B.wanted_settings(B.parse_config('r540_c0_s0_v1'))
    check('wanted: 540p = dynamic resolution fixed at 960X540 (max = min = 3)', w['set_dyn_sp'] == 1 and w['set_dyn_max'] == w['set_dyn_min'] == 3, w)

    print('== one run (dry-run console)')
    sim = new_sim(); out = os.path.join(tmp, 'a')
    run = bench(sim, 'r720aa2_c1_s187_v1', 0, out)
    cfgd = sim.cfg()
    check('settings: ONE poke of the block span, ONE apply request (resolution changed), one reset, one snapshot, in that order',
          sim.applies == 1 and sim.resets == 1 and sim.snaps == 1 and sim.order == ['apply', 'reset', 'snap'], (sim.order, sim.applies))
    sp = [p for p in sim.pokes if A['set_res_menu'] <= p[0] <= A['set_vsync']]
    check('the set_* block is poked once, as one span (< 29 bytes)', len(sp) == 1 and len(sp[0][1]) // 2 <= 29, sp)
    check('governor off, g_slow_pm 1870 and mode 1, t0d on 0x63 (task 021: + bit 64 meter), margin 100, spin 0',
          sim.g8(A['g_gov_en']) == 0 and sim.g32(A['g_slow_pm']) == 1870 and sim.g32(A['g_slow_mode']) == 1 and sim.g32(A['t0d_on']) == 0x63 and
          sim.g32(A['t0d_margin_us']) == 100 and sim.g32(A['t0d_spin_us']) == 0)
    check('conditions read back as configured (720p, MSAA index 1, culler on, slow 1870)', run['ok'] and run['conditions']['ok'] and
          run['conditions']['res_h'] == 720 and run['conditions']['msaa_index'] == 1 and run['conditions']['occ_on'] == 2, run['conditions'])
    check('the effective set_vsync / set_fps follow the _sp bytes', run['conditions']['settings']['set_vsync'] == 0 and run['conditions']['settings']['set_fps'] == 0)
    check('input: uploaded BEFORE the scene-load, played right after it (aligned replay); play_tick0 recorded', run['scene_via'] == 'scene-load' and run['scene'] == 'b30_battle' and
          [c_['cmd'] for c_ in sim.log if c_['cmd'] in ('upload', 'SCENE', 'play')] == ['upload', 'SCENE', 'play'] and run['window']['play_tick0'] > 0, [c_['cmd'] for c_ in sim.log][-8:])
    s = run['sum']
    check('summary = the Sim\'s counters: GPU busy %d us, CPU %d us, fps, frames' % (BASE_GPU['r720aa2'] * 0.85, CPU_ON * 1.87),
          s['g']['busy_us'] == int(BASE_GPU['r720aa2'] * 0.85) and abs(s['g']['cpu_stock_us'] - int(CPU_ON * 1.87)) < 1 and s['frames'] == run['st'][0] > 0 and
          abs(s['g']['fps'] - 30.0) < 0.1 and s['snapped'], (s['g']['busy_us'], s['g']['cpu_stock_us'], s['frames']))
    check('culled shares and the CPU culler\'s raster (a -> fh stock) from the snapshot', s['culled']['tris_pct'] == 10.0 and s['culled']['objects_pct'] == 20.0 and
          abs(s['culler_fh']['stock_us'] - int(FH / 1.87) * 1.87) < 1, (s['culled'], s['culler_fh']))
    check('draw counters: draws per frame over the window (culler on: 700)', abs(run['dc']['draws_per_frame'] - 700) < 40, run['dc'])
    check('task 021: the culler meter (bit 64) in the summary: sum.culler_cpu native = the fh span, stock x1.87, 100% of the spans',
          s.get('culler_cpu') and s['culler_cpu']['native_us'] == int(FH / 1.87) and abs(s['culler_cpu']['stock_us'] - int(FH / 1.87) * 1.87) < 1
          and s['culler_cpu']['meter_vs_span_pct'] == 100.0, s.get('culler_cpu'))
    check('JSON written, and settings0.json holds the block before the first run', os.path.exists(os.path.join(out, 'r720aa2_c1_s187_v1_r0.json')) and
          os.path.exists(os.path.join(out, 'settings0.json')) and json.load(open(os.path.join(out, 'settings0.json')))['settings'][:6] == '010200000001'[:6])
    j = json.load(open(os.path.join(out, 'r720aa2_c1_s187_v1_r0.json')))
    check('JSON: schema 1, config, window ticks, steps timed', j['schema'] == 1 and j['config']['res'] == 'r720aa2' and j['window']['ticks'] > 0 and len(j['steps']) >= 6)

    print('== a second run with the same settings, then a culler flip')
    n0 = len(sim.pokes); sim.order.clear(); a0 = sim.applies
    run2 = bench(sim, 'r720aa2_c1_s187_v1', 1, out)
    check('same settings: no block poke, no apply request', not [p for p in sim.pokes[n0:] if A['set_res_menu'] <= p[0] <= A['set_vsync']] and sim.applies == a0, sim.pokes[n0:][:3])
    n0 = len(sim.pokes)
    run3 = bench(sim, 'r720aa2_c0_s0_v1', 0, out)
    check('culler off + slow off: one block poke (set_occ only), NO apply request, g_occ_on follows, slow 1000',
          sim.applies == a0 and len([p for p in sim.pokes[n0:] if A['set_res_menu'] <= p[0] <= A['set_vsync']]) == 1 and sim.g8(A['g_occ_on']) == 0 and
          sim.g32(A['g_slow_pm']) == 1000 and run3['ok'], (sim.applies, a0))
    check('culler off: GPU busy %d, CPU %d (no slow-down), culled counters empty' % (BASE_GPU['r720aa2'], CPU_OFF),
          run3['sum']['g']['busy_us'] == BASE_GPU['r720aa2'] and abs(run3['sum']['g']['cpu_stock_us'] - CPU_OFF) < 1 and run3['sum']['culled']['frames'] == 0)

    print('== conditions not as configured')
    sim.no_eff = True; sim.m(A['set_vsync'], b'\x00')
    run4 = bench(sim, 'r540_c1_s0_v1', 0, out)
    check('effective VSYNC byte not following: the bench pokes it, the run is ok', run4['ok'] and run4['conditions']['settings']['set_vsync'] == 0, run4['conditions']['problems'])
    sim.no_eff = False
    orig = ConSim.cfg
    bad = {'on': False}
    # a console that ignores the resolution switch (g_res_H stays): ok false
    class Stuck(ConSim):
        def c_poke(s, c):
            r = super().c_poke(c); s.w32(A['g_res_H'], 480); return r
    sim2 = Stuck(); hw.DRY = sim2; hw.TS = 0.01
    run5 = bench(sim2, 'r720aa2_c1_s0_v1', 0, os.path.join(tmp, 'b'))
    check('a switch that did not happen: ok false, the problem named', (not run5['ok']) and any('g_res_H' in p for p in run5['conditions']['problems']), run5['conditions']['problems'])

    run6 = bench(new_sim(), 'r432_c1_s0_v1', 0, os.path.join(tmp, 'b2'))
    check('r432 (dynamic max 468, min 432): ok, g_dyn_H 468 read before and after the window and recorded', run6['ok'] and run6['conditions']['dyn_H0'] == 468 and run6['conditions']['dyn_H1'] == 468, run6['conditions'])
    class WrongH(ConSim):
        def c_poke(s, c):
            r = super().c_poke(c); s.w32(A['g_dyn_H'], 720) if s.cfg()['res'] == 'r540' else None; return r
    sim3 = WrongH(); hw.DRY = sim3; hw.TS = 0.01
    run7 = bench(sim3, 'r540_c1_s0_v1', 0, os.path.join(tmp, 'b3'))
    check('r540 with g_dyn_H 720 (the dynamic height not fixed at 540): ok false, g_dyn_H named', (not run7['ok']) and any('g_dyn_H' in p_ for p_ in run7['conditions']['problems']), run7['conditions']['problems'])

    print('== restore')
    sim = new_sim(); out = os.path.join(tmp, 'c'); blk0 = bytes(sim.g8(A['set_res_menu'] + i) for i in range(29))
    bench(sim, 'r720aa2_c1_s187_v1', 0, out)
    B.restore(B.HwCon(hw), A, out, log=lambda s_: None)
    blk1 = bytes(sim.g8(A['set_res_menu'] + i) for i in range(29))
    check('restore: the settings block as the first run found it, slow-down 1000, governor on, t0d off', blk1 == blk0 and sim.g32(A['g_slow_pm']) == 1000 and
          sim.g8(A['g_gov_en']) == 1 and sim.g32(A['t0d_on']) == 0, (blk0.hex(), blk1.hex()))

    print('== time budget')
    sim = new_sim(); hw.DEADLINE = __import__('time').time() + 5 * hw.TS
    try: bench(sim, 'r720_c1_s0_v1', 0, None); ok = False
    except B.BenchError as e: ok = 'not enough time' in str(e)
    check('a call with too little budget left: refused before touching the console', ok and not sim.pokes)
    hw.DEADLINE = None

    print('== matrix plan and driver')
    pl = M.plan(3)
    check('plan: 48 runs = 4 resolutions (720p MSAA 2x, 720p, 540p, 432p) x 2 culler x 2 slow x 3 repeats, VSYNC ON', len(pl) == 48 and len(set(pl)) == 48 and all(n.endswith('_v1') for n, _ in pl))
    check('plan: resolution blocks in order, repeats interleaved over the four cells', [n for n, _ in pl[:5]] ==
          ['r720aa2_c1_s187_v1', 'r720aa2_c1_s0_v1', 'r720aa2_c0_s187_v1', 'r720aa2_c0_s0_v1', 'r720aa2_c1_s187_v1'] and pl[12][0].startswith('r720_c1') and pl[24][0].startswith('r540_c1') and pl[36][0].startswith('r432_c1'), pl[:6])
    check('estimate: 48 runs at ~70 s = 56 min, ', 50 <= len(pl) * M.EST_S / 60.0 <= 62, len(pl) * M.EST_S / 60.0)

    od = os.path.join(tmp, 'd'); calls = []
    def mk(ok=True, fail=None):
        def runner(name, rep):
            calls.append((name, rep)); k = len(calls)
            if fail and fail(k, name, rep): return fail(k, name, rep)
            os.makedirs(od, exist_ok=True)
            json.dump(dict(ok=ok), open(os.path.join(od, M.run_id(name, rep) + '.json'), 'w')); return 0, {'ok': True}, 'fine'
        return runner
    quiet = lambda s_: None
    r = M.drive(mk(), od, 3, log=quiet, pause=lambda s_: None)
    check('driver: all 48 run in plan order, none failed', len(r['ran']) == 48 and calls == pl and not r['failed'] and not r['stopped'], (len(r['ran']), r['stopped']))
    calls.clear(); r = M.drive(mk(), od, 3, log=quiet, pause=lambda s_: None)
    check('driver: resumable - a second pass skips all 48, calls nothing', len(r['skipped']) == 48 and not calls)
    os.remove(os.path.join(od, 'r540_c0_s0_v1_r2.json')); calls.clear(); r = M.drive(mk(), od, 3, log=quiet, pause=lambda s_: None)
    check('driver: one missing JSON is the only run repeated', calls == [('r540_c0_s0_v1', 2)] and len(r['skipped']) == 47, calls)
    shutil.rmtree(od); calls.clear()
    r = M.drive(mk(fail=lambda k, n, rp: (1, {'ok': False, 'sent': False, 'error': 'agent busy'}, 'x') if k == 2 else None), od, 1, log=quiet, pause=lambda s_: None)
    check('driver: a call that was not sent is sent once more', calls[1] == calls[2] and len(r['ran']) == 16 and not r['failed'], calls[:4])
    shutil.rmtree(od); calls.clear()
    r = M.drive(mk(fail=lambda k, n, rp: (3, {'ok': False, 'console_down': True, 'error': 'down'}, 'x') if k == 3 else None), od, 1, log=quiet, pause=lambda s_: None)
    check('driver: console down stops at once', r['stopped'] and 'console down' in r['stopped'] and len(calls) == 3 and len(r['ran']) == 2, (r['stopped'], len(calls)))
    shutil.rmtree(od); calls.clear()
    r = M.drive(mk(fail=lambda k, n, rp: (1, {'ok': False, 'error': 'boom'}, 'x') if k in (4, 5) else None), od, 1, log=quiet, pause=lambda s_: None)
    check('driver: two failures in a row stop it, one does not', r['stopped'] and len(r['failed']) == 2, (r['failed'], r['stopped']))
    shutil.rmtree(od); calls.clear()
    r = M.drive(mk(fail=lambda k, n, rp: (1, {'ok': False, 'error': 'boom'}, 'x') if k == 4 else None), od, 1, log=quiet, pause=lambda s_: None)
    check('driver: a single failure is logged and the matrix goes on', not r['stopped'] and len(r['failed']) == 1 and len(r['ran']) == 15)
    for nm, fn in (('done', None), ('console down', lambda k_, n, rp: (3, {'ok': False, 'console_down': True, 'error': 'down'}, 'x') if k_ == 2 else None)):
        shutil.rmtree(od, ignore_errors=True); calls.clear(); rest = []
        r = M.drive(mk(fail=fn), od, 1, log=quiet, pause=lambda s_: None, only='r720aa2', restore=lambda: rest.append(1) or 'restored')
        check('driver: restore called once at the end (%s)' % nm, rest == [1] and r.get('restore') == 'restored', rest)
    shutil.rmtree(od, ignore_errors=True); calls.clear(); rest = []
    def boom(name, rep): raise KeyboardInterrupt()
    try: M.drive(boom, od, 1, log=quiet, restore=lambda: rest.append(1) or 'x')
    except KeyboardInterrupt: pass
    check('driver: Ctrl-C before any result: nothing ran, so no restore call', rest == [])
    calls.clear(); rest = []; ex = []
    def run_then_boom(name, rep):
        if calls: raise KeyboardInterrupt()
        return mk()(name, rep)
    try: M.drive(run_then_boom, od, 1, log=quiet, restore=lambda: rest.append(1) or 'x')
    except KeyboardInterrupt: ex.append(1)
    check('driver: Ctrl-C after a run: the exception goes on, the console is restored first (try / finally)', ex == [1] and rest == [1])
    shutil.rmtree(od); calls.clear()
    r = M.drive(mk(ok=False), od, 1, log=quiet, pause=lambda s_: None, only='r540_c1_s187')
    check('driver: NOT AS CONFIGURED is repeated once, then kept and listed', len(r['notmet']) == 1 and len(calls) == 2, (calls, r['notmet']))
    check('driver: --only filters by run id', r['planned'] == 1)
    cap = {}
    real = subprocess.run
    def fake_run(cmd, **kw):
        cap['cmd'] = cmd; return subprocess.CompletedProcess(cmd, 0, '{"ok": true}', '')
    subprocess.run = fake_run
    try: rc, j, _ = M.hw_runner('/x/hw.py', 'OWN', 'TOK', 'builds/t.syms', '/o', 'firefight', 'hold:0,32767,300', [])('r720_c1_s187_v1', 2)
    finally: subprocess.run = real
    cm = cap['cmd']
    check('hw.py command line: one run -- t0d2_bench.py call, budget 160, --expect, config, rep, out, input, scene',
          cm[2:4] == ['--owner', 'OWN'] and '--budget' in cm and cm[cm.index('run') + 1] == '--' and 't0d2_bench.py' in cm[cm.index('run') + 2] and
          cm[cm.index('run') + 4] == 'r720_c1_s187_v1' and cm[cm.index('--rep') + 1] == '2' and cm[cm.index('--scene') + 1] == 'firefight' and j == {'ok': True}, cm)

    print('== matrix of real bench runs against the Sim (every cell of the VSYNC ON matrix incl. 540p and 432p, 1 repeat)')
    sim = new_sim(); od = os.path.join(tmp, 'e')
    def real_runner(name, rep):
        try:
            run = B.run_bench(B.HwCon(hw), A, B.parse_config(name), rep, 'b30_battle', 'hold:0,32767,120', 20, 40, wall_cap=10.0, out_dir=od)
            return (0 if run['ok'] else 4), {}, ''
        except B.BenchError as e: return 1, {'ok': False, 'error': str(e)}, str(e)
    r = M.drive(real_runner, od, 1, log=quiet, pause=lambda s_: None)
    check('16 cells run, none failed, all as configured', len(r['ran']) == 16 and not r['failed'] and not r['notmet'] and not r['stopped'], r)
    res_changes = sim.applies
    check('apply requests: only at the resolution / AA changes (4 blocks, a first apply each; the culler and slow-down flips need none)', res_changes <= 4, res_changes)

    print('== culled shares (task 020: every share was off by one counter)')
    cu = [1, 3, 4000, 1700, 50, 20, 60, 11, 9, 2, 400, 77, 5, 6, 7, 8, 900, 33]          # the layout emu_t0d checks: frames, windows, ptris, ptocc, otests, occl, ptest, pocc, decn, decocc, ptln, ptlocc ..
    cp = T.culled_pcts(cu)
    check('culled_pcts: level triangles ptocc / ptris 42.5, objects occl / otests 40, parts pocc / ptest 18.33, decals decocc / decn 22.22, particles ptlocc / ptln 19.25',
          cp == dict(tris_pct=42.5, objects_pct=40.0, parts_pct=18.33, decals_pct=22.22, particles_pct=19.25), cp)
    dd = [0] * T.NST; dd[T.T_CUM:T.T_CUM + 18] = cu
    old = {'schema': 1, 'st': dd, 'sum': {'culled': dict(tris_pct=309400.0, objects_pct=7.99)}}
    check('an old JSON (summary written with the shifted counters) is recomputed from its raw st: 42.5 / 40, not 309400 / 7.99',
          MO.culled_shares(old)['tris_pct'] == 42.5 and MO.culled_shares(old)['objects_pct'] == 40.0, MO.culled_shares(old))
    check('a JSON without raw st keeps its stored shares', MO.culled_shares({'sum': {'culled': dict(tris_pct=5.0)}})['tris_pct'] == 5.0)

    print('== restore keeps the console as found (task 020)')
    class Found(ConSim):
        def __init__(s):
            super().__init__(); s.m(A['g_gov_en'], b'\x00'); s.w32(A['g_slow_pm'], 1300); s.w32(A['t0d_on'], 5); s.w32(A['g_slow_mode'], 2)
    sim = Found(); hw.DRY = sim; hw.TS = 0.01; out = os.path.join(tmp, 'f')
    bench(sim, 'r720aa2_c1_s187_v1', 0, out)
    s0 = json.load(open(os.path.join(out, 'settings0.json')))
    check('settings0.json records the governor, g_slow_pm and OCC_t0d_on as found', s0.get('gov_en') == 0 and s0.get('slow_pm') == 1300 and s0.get('t0d_on') == 5 and s0.get('slow_mode') == 2, s0)
    check('during the run: governor off, slow 1870, t0d 0x63', sim.g8(A['g_gov_en']) == 0 and sim.g32(A['g_slow_pm']) == 1870 and sim.g32(A['t0d_on']) == 0x63)
    sim.m(A['g_gov_en'], b'\x01')                                                       # something (a menu, the game) turned it on in between
    r_ = B.restore(B.HwCon(hw), A, out, log=lambda s_: None)
    check('restore: g_gov_en back to 0 as found (NOT forced to 1), g_slow_pm 1300, OCC_t0d_on 5, slow mode 2',
          sim.g8(A['g_gov_en']) == 0 and sim.g32(A['g_slow_pm']) == 1300 and sim.g32(A['t0d_on']) == 5 and sim.g32(A['g_slow_mode']) == 2 and r_['gov_en'] == 0, r_)
    for k in ('gov_en', 'slow_pm', 't0d_on'): s0.pop(k)
    json.dump(s0, open(os.path.join(out, 'settings0.json'), 'w'))
    sim.m(A['g_gov_en'], b'\x01'); n0 = len(sim.pokes)
    r_ = B.restore(B.HwCon(hw), A, out, log=lambda s_: None)
    check('an old settings0.json (no governor field): the governor is left as it is, g_slow_pm 1000, t0d 0',
          sim.g8(A['g_gov_en']) == 1 and not [p_ for p_ in sim.pokes[n0:] if p_[0] == A['g_gov_en']] and sim.g32(A['g_slow_pm']) == 1000 and sim.g32(A['t0d_on']) == 0 and r_['gov_en'] is None, r_)
    sim = new_sim(); run = bench(sim, 'r720_c1_s0_v1', 0, None)
    check('window: loop_ticks (reset ack to the end of the wait loop) is recorded and is not longer than the ticks through the snapshot reads',
          run['window']['loop_ticks'] is not None and 0 < run['window']['loop_ticks'] <= run['window']['snap_ticks'] <= run['window']['ticks'] and 'loop_wall_s' in run['window'], run['window'])

    print('== model arithmetic (hand-computed)')
    MOM = lambda runs, **kw: MO.model(runs, min_refresh=0, **kw)         # the arithmetic below is unquantised and without the FRAME RATE 30 floor
    def mkrun(res, culler, cpu, gpu, fh=0, pred=None, draws=1000, slow=187, vsync=1, cad=None, period=None, raster=None, meter=None, nmeter=None, ready=60.0):
        g = dict(valid=600, frames=600, busy_us=gpu, cpu_stock_us=cpu, fps=30.0, period_us=period or max(cpu, gpu))
        if cad: g['cadence'] = cad
        fhd = dict(stock_us=fh)
        if raster is not None: fhd['raster_stock_us'] = raster
        s_ = dict(frames=600, pm=1870 if slow else 1000, g=g, culler_fh=fhd, culled=dict(frames=600 if culler else 0, tris_pct=10.0, objects_pct=20.0),
                  probe_a=dict(vready_pct=ready, vready_pct_col=ready + 2, vready=60, vlate=40, direct_pct=50.0, ready=50, late=50, spun=0),
                  eof=[dict(a1_pct=90.0), dict(a1_pct=80.0)], q_a=dict(predictor=pred or []))
        if meter is not None: s_['culler_cpu'] = dict(stock_us=meter)
        if nmeter is not None: s_['culler_cpu'] = dict(native_us=nmeter)
        return dict(schema=1, config=dict(res=res, culler=culler, slow=slow, vsync=vsync), sum=s_, dc=dict(draws_per_frame=draws), window=dict(ticks=1000))
    pred = [dict(h_ms=0, yes_ready=50, yes_late=50, no_ready=0, no_late=0), dict(h_ms=1, yes_ready=40, yes_late=10, no_ready=10, no_late=40),
            dict(h_ms=2, yes_ready=20, yes_late=0, no_ready=30, no_late=50)]
    runs = [mkrun('r720', 1, 20000, 15000, 1500, pred, 700, raster=1500), mkrun('r720', 1, 20000, 15000, 1500, pred, 700, raster=1500),
            mkrun('r720', 1, 26000, 15000, 1500, pred, 700, raster=1500), mkrun('r720', 0, 22000, 19000, 0, None, 1000)]
    m = MOM(runs)['r720_s187_v1']; sc = m['scenarios']
    ci = m['inputs']
    check('medians with min / max: CPU on 20000 [20000-26000] (the 26000 outlier does not move it), off 22000, GPU saving 4000 (range 4000..4000), draws, n', ci['cpu_on'] == 20000 and ci['stats']['cpu_on']['max'] == 26000 and
          ci['stats']['cpu_on']['min'] == 20000 and ci['cpu_off'] == 22000 and ci['gpu_saving_us'] == 4000 and ci['gpu_saving_range'] == (4000, 4000) and ci['draws_on'] == 700 and ci['draws_off'] == 1000 and
          ci['n_on'] == 3 and ci['n_off'] == 1, ci['stats']['cpu_on'])
    check('a median of an even number of runs is the mean of the middle two; of one run, that run', MO.median([1, 3]) == 2 and MO.median([5]) == 5 and MO.median([]) is None and MO.median([9, 1, 5]) == 5)
    check('readiness stats: probe (a) 60 and at-collection 62 are separate columns; A1 k0 90', ci['stats']['ready_a']['med'] == 60.0 and ci['stats']['ready_a_col']['med'] == 62.0 and ci['stats']['a1_k0']['med'] == 90.0)
    check('Cc without a meter = cpu_on - cpu_off = -2000, marked CONFOUNDED (source on-off)', ci['cpu_cost_us'] == -2000 and ci['cpu_cost_confounded'] and ci['cpu_cost_source'] == 'on-off', ci.get('cpu_cost_source'))
    mt = [mkrun('r720', 1, 20000, 15000, 1500, pred, 700, raster=1500, meter=1800)] * 2 + [mkrun('r720', 0, 22000, 19000)]
    cm = MOM(mt)['r720_s187_v1']['inputs']
    check('Cc from a culler meter field when every culler-on run has one: 1800, source meter, not confounded', cm['cpu_cost_us'] == 1800 and cm['cpu_cost_source'] == 'meter' and not cm['cpu_cost_confounded'], cm.get('cpu_cost_source'))
    check('task 021: c_sub = (meter - (cpu_on - cpu_off)) / (draws_off - draws_on) = (1800 + 2000) / 300 = 12.67 us per culled draw; none without a meter',
          abs(cm['c_sub_us'] - 3800 / 300.0) < 1e-6 and ci['c_sub_us'] is None, (cm.get('c_sub_us'), ci.get('c_sub_us')))
    cn = MOM([mkrun('r720', 1, 20000, 15000, 1500, pred, nmeter=1000), mkrun('r720', 0, 22000, 19000)])['r720_s187_v1']['inputs']
    check('a native meter (native_us 1000) is scaled by g_slow_pm / 1000 = 1870 us', abs(cn['cpu_cost_us'] - 1870) < 1e-6 and cn['cpu_cost_source'] == 'meter', cn.get('cpu_cost_us'))
    cp_ = MOM([mkrun('r720', 1, 20000, 15000, 1500, pred, meter=1800), mkrun('r720', 1, 20000, 15000, 1500, pred), mkrun('r720', 0, 22000, 19000)])['r720_s187_v1']['inputs']
    check('a meter in only some of the runs is not used: back to on - off, confounded', cp_['cpu_cost_confounded'] and cp_['cpu_cost_source'] == 'on-off')
    check('S: the fh split when the runs have it (1500, "fh split")', ci['removable_us'] == 1500 and ci['removable_source'] == 'fh split', ci['removable_source'])
    cs = MOM([mkrun('r720', 1, 20000, 15000, 1500, pred), mkrun('r720', 0, 22000, 19000)])['r720_s187_v1']['inputs']
    check('S without a split: removable_frac x fh = 0.47 x 1500 = 705, flagged "assumed"', abs(cs['removable_us'] - 705) < 1e-6 and cs['removable_source'].startswith('assumed 47%'), (cs['removable_us'], cs['removable_source']))
    cs2 = MOM([mkrun('r720', 1, 20000, 15000, 1500, pred), mkrun('r720', 0, 22000, 19000)], removable_frac=0.5)['r720_s187_v1']['inputs']
    check('--removable-frac 0.5: 750', abs(cs2['removable_us'] - 750) < 1e-6)
    ops = {o['name']: o for o in MO.merge_options(runs[:3])}
    check('policies (median over the runs): none, always, h>=0..; h>=1 e 0.5 precision 0.8, always precision 0.5', list(ops)[:3] == ['none', 'always', 'h>=0'] and abs(ops['h>=1']['e'] - .5) < 1e-9 and
          abs(ops['h>=1']['pr'] - .8) < 1e-9 and abs(ops['always']['pr'] - .5) < 1e-9, {k: (v['e'], v['pr']) for k, v in ops.items()})
    g = {n: MO.gain_us(o, 1500, 800, 250) for n, o in ops.items()}
    check('gain = e (pr S - submit - (1-pr) late): none 0, always -175, h>=1 +175, h>=2 +140', abs(g['none']) < 1e-9 and abs(g['always'] + 175) < 1e-6 and abs(g['h>=1'] - 175) < 1e-6 and abs(g['h>=2'] - 140) < 1e-6, g)
    pr_ = lambda yr, yl: [dict(h_ms=0, yes_ready=yr, yes_late=yl, no_ready=0, no_late=0)]
    mo = MO.merge_options([mkrun('r720', 1, 1, 1, pred=pr_(40, 60)), mkrun('r720', 1, 1, 1, pred=pr_(80, 20)), mkrun('r720', 1, 1, 1, pred=pr_(60, 40))])
    h0 = [o for o in mo if o['name'] == 'h>=0'][0]
    check('precision of a policy = the median of the runs\' precisions (0.4, 0.8, 0.6 -> 0.6, range 0.4..0.8), not the pooled counts', abs(h0['pr'] - .6) < 1e-9 and h0['pr_min'] == .4 and h0['pr_max'] == .8, h0)
    s_ = sc['measured']
    check('measured load (CPU-bound 20000 vs 15000, no cadence data -> T = max): choice h>=1, cpu_gp 19825, gpu_gp 15050, saving 175 vs the better shipped choice (on, 20000); not a what-if, scale 1',
          s_['choice'] == 'h>=1' and abs(s_['cpu_gp'] - 19825) < 1e-6 and abs(s_['gpu_gp'] - 15050) < 1e-6 and abs(s_['t_gp'] - 19825) < 1e-6 and s_['best_shipped'] == 'on' and abs(s_['saving_us'] - 175) < 1e-6 and
          s_['bound'] == 'CPU' and not s_['whatif'] and s_['scale'] == 1.0 and not s_['grid'], s_)
    check('the rescaled scenarios are named what-if and flagged', [n for n in sc] == ['measured', 'what-if CPU-bound', 'what-if balanced', 'what-if GPU-bound'] and all(sc[n]['whatif'] for n in sc if n != 'measured'))
    s_ = sc['what-if CPU-bound']
    check('what-if CPU-bound 1.30: GPU scaled x1.0256, saving still 175', abs(s_['scale'] - 1.026) < 1e-3 and abs(s_['saving_us'] - 175) < 1e-6, s_)
    s_ = sc['what-if balanced']
    al = [r for r in s_['policies'] if r['name'] == 'always'][0]
    check('what-if balanced 1.00: GPU 20000; every submit makes GPU > CPU, so "never submit" wins (saving 0, not -50); always submit loses 175 (cpu 20175, gpu 20100)',
          s_['choice'] == 'none' and abs(s_['saving_us']) < 1e-6 and abs(s_['t_off'] - 25333.33) < 0.5 and abs(al['saving_us'] + 175) < 1e-6 and abs(al['cpu_gp'] - 20175) < 1e-6 and abs(al['gpu_gp'] - 20100) < 1e-6, (s_['choice'], s_['saving_us'], al))
    s_ = sc['what-if GPU-bound']
    check('what-if GPU-bound 0.77: T_on 25974, never submit (saving 0), bound GPU', abs(s_['t_on'] - 25974) < 1 and s_['choice'] == 'none' and abs(s_['saving_us']) < 1e-6 and s_['bound'] == 'GPU', s_)
    check('--no-whatif: only the measured scenario', list(MOM(runs, whatif=False)['r720_s187_v1']['scenarios']) == ['measured'])
    rr = [mkrun('r540', 1, 20000, 10000, 1500, pred, 700, raster=1500), mkrun('r540', 0, 15000, 10000, 0, None, 1000)]
    s3 = MOM(rr)['r540_s187_v1']['scenarios']['measured']
    h1 = [r for r in s3['policies'] if r['name'] == 'h>=1'][0]
    check('culler on costs CPU (20000 vs 15000): the better shipped choice is OFF (15000); h>=1 would save 15000 - 19825 = -4825 vs it (+175 vs on); never submit = 0',
          s3['best_shipped'] == 'off' and s3['choice'] == 'none' and abs(h1['saving_us'] + 4825) < 1e-6 and abs(h1['saving_vs_on_us'] - 175) < 1e-6 and abs(h1['saving_vs_off_us'] + 4825) < 1e-6, (s3['choice'], h1))
    check('model: a cell without the off runs / predictor gives None, not a crash', MO.estimate(MO.cell_inputs([], [])) is None)
    s2 = MOM(runs, micro_us=0.0)['r720_s187_v1']['scenarios']['what-if balanced']
    check('--micro-us 0: what-if balanced, h>=1 gives max(19825, 20000) = T_on: saving 0', abs(s2['saving_us']) < 1e-6, s2)

    print('== submit cost scaled by g_slow_pm')
    r0 = [mkrun('r720', 1, 10000, 8000, 800, pred, slow=0, raster=1500), mkrun('r720', 0, 11000, 9000, 0, None, slow=0)]
    s0_ = MOM(r0)['r720_s0_v1']['scenarios']['measured']
    check('slow-down off (pm 1000, the native 1.4 GHz clock): submit 800 x 1000 / 1870 = 427.8, late 133.7; stock-sim cell keeps 800 / 250', abs(s0_['submit_us'] - 427.807) < 0.01 and abs(s0_['late_us'] - 133.69) < 0.01 and
          abs(sc['measured']['submit_us'] - 800) < 1e-9 and abs(sc['measured']['late_us'] - 250) < 1e-9, (s0_['submit_us'], s0_['late_us']))
    h1 = [r for r in s0_['policies'] if r['name'] == 'h>=1'][0]
    check('so h>=1 at pm 1000: gain 0.5 (0.8 x 1500 - 427.8 - 0.2 x 133.7) = 372.8 (not the stock 175)', abs(h1['cpu_gain_us'] - 0.5 * (0.8 * 1500 - 427.807 - 0.2 * 133.690)) < 0.01 and abs(h1['cpu_gain_us'] - 372.8) < 0.1, h1['cpu_gain_us'])

    print('== refresh-quantised frame time under VSYNC ON, and the cadence check (E2)')
    R = 16683.3
    cad2, cad3 = [0, 0, 600, 0, 0], [0, 0, 0, 600, 0]
    q_on = mkrun('r720', 1, 33500, 15000, 1500, pred, raster=1500, cad=cad2, period=2 * R)
    q_off = mkrun('r720', 0, 36000, 19000, 0, None, cad=cad3, period=3 * R)
    cq = MO.model([q_on, q_off])['r720_s187_v1']; ci = cq['inputs']; sq = cq['scenarios']['measured']
    check('cadence consistent with the period (2 refreshes x 16683 = 33367 vs 33367; 3 x R): the cell is on the grid', ci['grid'] and ci['cadence']['ok'], ci['cadence'])
    check('T quantised: T_on = ceil(33500 / 16683) = 3 refreshes = 50050 (not 33500), T_off = 3 refreshes = 50050', abs(sq['t_on'] - 3 * R) < 1e-6 and abs(sq['t_off'] - 3 * R) < 1e-6 and sq['grid'], (sq['t_on'], sq['t_off']))
    check('h>=1 (cpu 33325) and h>=2 (33360) both get under 2 refreshes = 33367: T_gp = 2 refreshes, saving 16683 (a few hundred us of CPU buy a whole refresh); the tie goes to the policy that submits less (h>=2)',
          sq['choice'] == 'h>=2' and abs(sq['t_gp'] - 2 * R) < 1e-6 and abs(sq['saving_us'] - R) < 1e-6, (sq['choice'], sq['t_gp'], sq['saving_us']))
    q2 = mkrun('r720', 1, 20000, 15000, 1500, pred, raster=1500, cad=cad2, period=2 * R); q2o = mkrun('r720', 0, 22000, 19000, 0, None, cad=cad2, period=2 * R)
    s_ = MO.model([q2, q2o])['r720_s187_v1']['scenarios']['measured']
    check('a saving that stays inside one refresh buys nothing: 20000 -> 19825 is 2 refreshes both ways, saving 0, never submit', abs(s_['saving_us']) < 1e-6 and s_['choice'] == 'none' and abs(s_['t_on'] - 2 * R) < 1e-6, s_)
    mm_ = MO.model([mkrun('r540', 1, 33500, 15000, 1500, pred, raster=1500, cad=cad2, period=41000), mkrun('r540', 0, 36000, 19000, 0, None, cad=cad2, period=36700)])['r540_s187_v1']
    check('E2 mismatch: the cadence counter says 2 refreshes (33367) but the period is 41000 (+0.46 refresh): not on the grid, T = max(cpu, gpu) but not below the 2-refresh floor (saving 33500 - 33367 = 133, not 175), flagged', not mm_['inputs']['grid'] and not mm_['inputs']['cadence']['ok'] and
          abs(mm_['scenarios']['measured']['t_on'] - 33500) < 1e-6 and abs(mm_['scenarios']['measured']['saving_us'] - (33500 - 2 * R)) < 1e-6, (mm_['inputs']['grid'], mm_['scenarios']['measured']['t_on']))
    # (v0 = a historic VSYNC OFF run: the mode is gone, D-arch-77, so no new v0 run exists; the model still reads old ones)
    v0 = MO.model([mkrun('r720', 1, 33500, 15000, 1500, pred, raster=1500, vsync=0, cad=cad2, period=2 * R), mkrun('r720', 0, 36000, 19000, 0, None, vsync=0, cad=cad3, period=3 * R)])['r720_s187_v0']
    fl = MO.model([mkrun('r540', 1, 20000, 15000, 1500, pred, raster=1500, cad=cad2, period=41000), mkrun('r540', 0, 30000, 19000, 0, None, cad=cad2, period=36700)])['r540_s187_v1']['scenarios']['measured']
    check('E2 mismatch cell under VSYNC ON keeps the FRAME RATE 30 floor: T_off = max(30000, 19000) would be 30.0 ms but a 30 fps cap cannot present faster than 2 refreshes = 33367; T_on likewise', abs(fl['t_off'] - 2 * R) < 1e-6 and abs(fl['t_on'] - 2 * R) < 1e-6 and not fl['grid'], (fl['t_off'], fl['t_on']))
    chk = MO.model([mkrun('r720', 1, 33500, 15000, 1500, pred, raster=1500, cad=[0, 0, 600, 0, 0], period=2 * R + 0.08 * R), mkrun('r720', 0, 36000, 19000, 0, None, cad=cad3, period=3 * R)])['r720_s187_v1']['inputs']
    check('cadence tolerance 0.06 refresh: a run +0.08 refresh off the grid (the dyn-res signature) is a MISMATCH, +0.04 is not', not chk['grid'] and
          MO.run_cadence(mkrun('r720', 1, 1, 1, cad=cad2, period=2 * R + 0.04 * R))['ok'], chk['grid'])
    check('VSYNC OFF: never on the grid even when the cadence is consistent; T = max()', not v0['inputs']['grid'] and abs(v0['scenarios']['measured']['t_on'] - 33500) < 1e-6)
    cd = MO.run_cadence(q_on)
    check('run_cadence: mean refresh count, expected period, difference in refreshes', abs(cd['mean_refreshes'] - 2.0) < 1e-9 and abs(cd['diff_refreshes']) < 1e-3 and cd['ok'] and MO.run_cadence(mkrun('r720', 1, 1, 1)) is None, cd)
    lines = []; MO.report(MO.model([q_on, q_off, q2, q2o, mkrun('r540', 1, 33500, 15000, 1500, pred, raster=1500, cad=cad2, period=41000), mkrun('r540', 0, 36000, 19000, 0, None, cad=cad2, period=36700)]), lines.append)
    txt = '\n'.join(lines)
    check('report: measured table first, then the effect (CONFOUNDED), cadence MISMATCH verdict, the model with what-if rows',
          txt.index('MEASURED') < txt.index('CULLING EFFECT') < txt.index('CADENCE vs PERIOD') < txt.index('MODEL of the GPU path') and 'CONFOUNDED' in txt and 'MISMATCH' in txt and 'what-if' in txt, txt[:200])
    lines = []; MO.report(MO.model([mkrun('r720', 1, 20000, 15000, 1500, pred, raster=1500, cad=cad2, period=2 * R), mkrun('r720', 0, 36000, 19000, 0, None, cad=cad2, period=2 * R)]), lines.append)
    check('report: the model T of the measured scenario is printed next to the measured period, and a big gap (T_off 50.0 vs period 33.4) is flagged GAP',
          'measured period 33.4' in '\n'.join(lines) and 'GAP' in '\n'.join(lines), '\n'.join(lines)[-400:])
    lines = []; MO.report(MO.model(mt), lines.append)
    check('report with a meter: no CONFOUNDED mark, "from meter"', 'CONFOUNDED' not in '\n'.join(lines) and 'from meter' in '\n'.join(lines))
    rw = mkrun('r720', 1, 20000, 15000); rw['window'] = dict(ticks=1020, loop_ticks=600, window_ticks=600)
    w_ = MO.run_window(rw)
    check('window check: counters cover frames x period (600 x 20000 us = 12 s = 360 ticks here), ticks 1020, loop 600', abs(w_['t0d_s'] - 12.0) < 1e-9 and abs(w_['t0d_ticks'] - 360) < 1e-6 and w_['ticks'] == 1020 and w_['loop_ticks'] == 600, w_)
    p = os.path.join(tmp, 'o.json'); rc = MO.main([od, '--json', p, '--cell', 'r720aa2_s187_v1'])
    check('t0d2_model.py on the bench\'s own JSON directory: runs, prints, writes the JSON', rc in (0, 1) and (rc == 1 or os.path.exists(p)))
    if rc == 0: json.load(open(p))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print('ALL OK' if not fails else 'FAILURES: %s' % fails)
sys.exit(0 if not fails else 1)
