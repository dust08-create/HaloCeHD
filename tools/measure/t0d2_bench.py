#!/usr/bin/env python3
"""t0d2_bench.py builds/<tag>.syms CONFIG [--rep N] [--out DIR] [--scene NAME] [--input none|hold:LX,LY,TICKS|rec:FILE]
       [--settle-ticks 90] [--window-ticks 600] [--wall-cap S] [--t0d-on 0x63] [--ticks-by-peek]
   t0d2_bench.py builds/<tag>.syms --restore DIR       (put the console back as the first run of DIR found it: settings, g_slow_pm, governor, OCC_t0d_on)
Task 015 (gov12 T0d-2), owner decision 3: ONE fixed, scripted run at the save point, one JSON. Run it under the lease, one run
per call:  python3 tools/hw.py --owner O --token T --expect 100 run -- tools/measure/t0d2_bench.py builds/<tag>.syms r720_c1_s187_v1
CONFIG = <res>_<c1|c0>_<s187|s0>_<v1|v0>: res r720aa2 (720p, MSAA 2x) | r720 (720p, no AA) | r540 (960x540: the dynamic-resolution
machinery with max = min = 540, so the height is fixed; the rendered height g_dyn_H is read before and after the window and must be 540) |
r432 (the firefight's resolution: dynamic max 468 (the lowest the menu offers), min 432; g_dyn_H must stay in 432..468 and is recorded); c1 / c0 = CPU culler on / off (set_occ); s187 / s0 = slow-down
x1.87 (a 1.4 GHz box as the stock 733 MHz one) / off; v1 / v0 = VSYNC ON / OFF; FRAME RATE 30, governor off, stats overlay off.
Steps (each timed in the JSON): the input recording is uploaded FIRST (a file operation, the game keeps running), then the scene, then
`play` at once; the window starts a fixed number of game ticks after the playback start (play_tick0 in the JSON), so every replay
is aligned to the scene. Settings = ONE poke of the changed span of the set_* block (+ OCC_telem_apply_req and a wait only
when resolution / AA / dynamic / vsync / frame rate changed), pokes (governor, slow-down, t0d), the scene (hw.scene_load NAME
(default b30_battle, scene-put before; `--scene core` = core-load of the console's current slot), the same input (a fixed
hold = an uploaded recording, or rec:FILE from mod/telemetry/), settle (game ticks), OCC_t0d_reset, a window of N game ticks,
one atomic snapshot (OCC_t0d_snap_req), the draw counters (tl_dc_*) before the reset / at the end of the wait loop, the conditions read back. Library: parse_config,
run_bench, restore (used by t0d2_matrix.py and tests/emu_t0d2tools.py, which runs it against hw.Sim)."""
import sys, os, re, json, time, struct, datetime
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import t0d_read as T

RES = {                                            # name -> setting bytes (list_res 3 = 720P; set_msaa_sp is the ini value: 1 = 2X, not menu position; list_dmax / list_dmin 3 = 960X540)
    'r720aa2': dict(set_res_sp=3, set_msaa_sp=1, set_dyn_sp=0, set_dyn_max=0, set_dyn_min=0, _h=720, _msidx=1),
    'r720':    dict(set_res_sp=3, set_msaa_sp=0, set_dyn_sp=0, set_dyn_max=0, set_dyn_min=0, _h=720, _msidx=0),
    'r540':    dict(set_res_sp=3, set_msaa_sp=0, set_dyn_sp=1, set_dyn_max=3, set_dyn_min=3, _h=None, _msidx=0, _dyn=(540, 540)),
    'r432':    dict(set_res_sp=3, set_msaa_sp=0, set_dyn_sp=1, set_dyn_max=4, set_dyn_min=1, _h=None, _msidx=0, _dyn=(432, 468)),
}
APPLY_NAMES = ('set_res_sp', 'set_msaa_sp', 'set_dyn_sp', 'set_dyn_max', 'set_dyn_min', 'set_vsync_sp', 'set_fps_sp')   # need OCC_telem_apply_req
BLOCK = ('set_res_menu', 'set_vsync')              # the set_* byte block, first .. last (29 bytes)
DC = ('tl_dc_n', 'tl_dc_idx', 'tl_dc_vn')          # 3 x 26 dwords, contiguous (telem63)
EXIT_BAD_CONDITIONS = 4


class BenchError(Exception): pass


def parse_config(name):
    m = re.fullmatch(r'(r720aa2|r720|r540|r432)_c([01])_s(187|0)_v([01])', name)
    if not m: raise BenchError('config %r: <r720aa2|r720|r540>_c<1|0>_s<187|0>_v<1|0>' % name)
    return dict(name=name, res=m.group(1), culler=int(m.group(2)), slow=int(m.group(3)), vsync=int(m.group(4)))


def wanted_settings(cfg):
    r = RES[cfg['res']]
    if not cfg['vsync']: raise BenchError('config %r: V-sync OFF no longer exists (D-arch-77); only _v1 (ON, list position 0)' % cfg['name'])
    w = {k: v for k, v in r.items() if not k.startswith('_')}
    w.update(set_vsync_sp=0, set_fps_sp=0, set_occ=cfg['culler'], set_stats=0)
    return w


# ---------------------------------------------------------------------------------------------------------------- console
class HwCon:
    """the console through the hw.py library: inside `hw.py run --` (HW_RUN: lease, budget, log as the run's holder) or in tests
    with hw.DRY set (the Sim). Every wait goes through hw.nap (scaled by hw.TS)."""
    def __init__(self, hw):
        self.hw = hw; self.t0 = time.time()
        if os.environ.get('HW_RUN'):               # prof_run / hw.run_agent's own initialisation of the run's holder
            hw.OWNER, hw.TOKEN = os.environ.get('HW_OWNER'), os.environ.get('HW_TOKEN')
            hw.AG = os.environ.get('HW_AGENT_DIR') or hw.AG; hw.LEASE = os.environ.get('HW_LEASE') or hw.LEASE
            if os.environ.get('HW_DEADLINE'): hw.DEADLINE = float(os.environ['HW_DEADLINE'])
        self.gt = None
    def left(self):                                # real s left in this call (large when there is no deadline)
        return (self.hw.DEADLINE - time.time()) if self.hw.DEADLINE else 1e9
    def sleep(self, s): self.hw.nap(s)
    def peek(self, a, n): return self.hw._peek(a, n)
    def poke(self, a, data):
        data = bytes(data)
        for i in range(0, len(data), 51):
            rb = bytes.fromhex(self.hw.agent('poke', 10, addr=hex(a + i), hex=data[i:i + 51].hex())['readback'])
            if rb[:len(data[i:i + 51])] != data[i:i + 51]: raise BenchError('poke %#x read back %s, wanted %s' % (a + i, rb.hex(), data[i:i + 51].hex()))
    def r32(self, a): return struct.unpack('<I', self.peek(a, 4))[0]
    def w32(self, a, v): self.poke(a, struct.pack('<I', v))
    def r8(self, a): return self.peek(a, 1)[0]
    def ticks(self):
        if self.gt is None: self.gt = self.r32(self.hw.GAME_TIME)
        return self.r32(self.gt + 0xC)
    def presents(self): return ((self.hw.status().get('pong') or {}).get('presents')) or 0
    def build(self): return (self.hw.status().get('pong') or {}).get('build')
    def load_scene(self, name):
        """hw.scene_load(NAME) (task 014: D:\\scene_<name>.bin into the core slot, core-load, position verified); 'core' = core-load of
        the console's current slot as it is"""
        self.gt = None
        if name == 'core': return ('core-load', self.hw.core_load())
        return ('scene-load', self.hw.scene_load(name))
    def prepare_input(self, spec):
        """upload the recording (a file operation; the game keeps running) -> dict for start_play, or None for no input"""
        hw = self.hw; kind, _, arg = spec.partition(':')
        if kind == 'none': return None
        if kind == 'hold':
            lx, ly, ticks = [int(x) for x in arg.split(',')]
            if ticks <= 0 or lx == ly == 0: return None
            name = hw.HOLD_NAME; rec = hw._hold_rec(lx, ly, 0, 0, ticks)
            rel, here = hw._local('mod/telemetry/' + name)
            if hw.DRY is not None: hw.DRY.staged = rec
            else:
                os.makedirs(os.path.dirname(here), exist_ok=True)
                with open(here, 'wb') as f: f.write(rec)
        elif kind == 'rec':
            name = re.sub(r'[^A-Za-z0-9_.-]', '_', os.path.basename(arg))[-47:]
            rel = arg if '/' in arg else 'mod/telemetry/' + arg
            rel, here = hw._local(rel)
            if hw.DRY is None and not os.path.isfile(here): raise BenchError('input recording %s not found' % here)
        else: raise BenchError('--input none | hold:LX,LY,TICKS | rec:FILE')
        hw._vpad()
        hw.agent('upload', 20, local=rel, name=name)
        return dict(kind=kind, file=name, arg=arg)
    def start_play(self, info):
        r = self.hw.agent('play', 10, file=info['file']) or self.hw.status().get('pong') or {}
        if not r.get('play_on') and not r.get('play_n'): raise BenchError('playback did not start: %s' % {k: r.get(k) for k in ('play_on', 'play_n', 'play_idx')})


# ---------------------------------------------------------------------------------------------------------------- one run
def settings_block(con, A):
    a0, a1 = A[BLOCK[0]], A[BLOCK[1]]
    return a0, bytearray(con.peek(a0, a1 - a0 + 1))


def apply_settings(con, A, want, log):
    """one poke of the changed span; the apply request (and a wait for it and for the mode switch) only when needed"""
    a0, cur = settings_block(con, A); new = bytearray(cur); need_apply = False
    for k, v in want.items():
        i = A[k] - a0
        if new[i] != v:
            new[i] = v; need_apply = need_apply or k in APPLY_NAMES
    diff = [i for i in range(len(cur)) if cur[i] != new[i]]
    if diff:
        lo, hi = min(diff), max(diff)
        con.poke(a0 + lo, new[lo:hi + 1])
    applied = None
    if need_apply:
        n0 = con.r32(A['telem_applied']); con.poke(A['telem_apply_req'], b'\x01')
        end = time.time() + 25 * con.hw.TS
        while time.time() < end and con.r32(A['telem_applied']) == n0: con.sleep(0.5)
        if con.r32(A['telem_applied']) == n0: raise BenchError('telem_apply_req not consumed in 25 s (menu / loading?)')
        con.sleep(4.0)                              # the mode switch (res_switch at the next Present) and the first frames
        applied = True
    log('settings', dict(changed=[hex(a0 + i) for i in diff], applied=bool(applied)))
    return cur, bytes(new), bool(applied)


def effective_fix(con, A, want, log):
    """the per-map-type bytes (set_*_sp) are copied to the effective ones (set_vsync / set_fps) by the apply path: check, poke if not"""
    fixed = []
    for sp, eff in (('set_vsync_sp', 'set_vsync'), ('set_fps_sp', 'set_fps')):
        if con.r8(A[eff]) != want[sp]: con.poke(A[eff], bytes([want[sp]])); fixed.append(eff)
    if fixed: log('effective settings poked', dict(names=fixed))


def run_bench(con, A, cfg, rep=0, scene='b30_battle', input_spec='none', settle_ticks=90, window_ticks=600, wall_cap=45.0, t0d_on=0x63,
              out_dir=None, log=None, margin=100, pred_lat=1000):
    """-> the run dict (also written to out_dir/<config>_r<rep>.json when out_dir is given)"""
    steps = []; t_run = time.time()
    def L(what, info=None):
        steps.append(dict(step=what, t=round(time.time() - t_run, 1), **({'info': info} if info is not None else {})))
        if log: log('%6.1f s  %s %s' % (time.time() - t_run, what, '' if info is None else json.dumps(info, default=str)))
    want = wanted_settings(cfg)
    need_s = settle_ticks / 30.0 + min(wall_cap, window_ticks / 30.0 * 1.5) + 45
    if con.left() < need_s * con.hw.TS: raise BenchError('not enough time in this call: %.0f s left, a run needs ~%.0f s (use --budget 160, one run per call)' % (con.left(), need_s))
    # 1. settings
    cur, new, applied = apply_settings(con, A, want, L)
    settings0 = cur.hex()
    # 2. governor, slow-down, t0d
    pm = 1870 if cfg['slow'] else 1000
    gov0, pm0, t0d0 = con.r8(A['g_gov_en']), con.r32(A['g_slow_pm']), con.r32(A['t0d_on'])      # as found, for --restore
    con.poke(A['g_gov_en'], b'\x00')
    mode0 = con.r32(A['g_slow_mode'])
    if out_dir:                                     # what the console looked like before the session's first change (restore reads it)
        os.makedirs(out_dir, exist_ok=True); s0 = os.path.join(out_dir, 'settings0.json')
        if not os.path.exists(s0):
            with open(s0, 'w') as f: json.dump(dict(settings=settings0, block=hex(A[BLOCK[0]]), slow_mode=mode0, gov_en=gov0, slow_pm=pm0, t0d_on=t0d0, time=datetime.datetime.now().isoformat(timespec='seconds')), f)
    if mode0 != 1: con.w32(A['g_slow_mode'], 1)
    con.w32(A['g_slow_pm'], pm)
    con.w32(A['t0d_margin_us'], margin); con.w32(A['t0d_spin_us'], 0)
    if 't0d_pred_lat_us' in A: con.w32(A['t0d_pred_lat_us'], pred_lat)
    con.w32(A['t0d_on'], t0d_on)
    L('pokes', dict(g_slow_pm=pm, g_slow_mode0=mode0, t0d_on=t0d_on))
    # 3. effective settings, the input file (uploaded BEFORE the scene: the replay starts at the scene's first tick), the scene
    effective_fix(con, A, want, L)
    inp = con.prepare_input(input_spec); L('input uploaded', inp)
    how, info = con.load_scene(scene)
    L('scene', dict(via=how, name=scene, seconds=(info or {}).get('seconds') if isinstance(info, dict) else None))
    # 4. play at once, settle: the window starts settle_ticks after the playback start (aligned across runs)
    t_load = con.ticks()
    if inp: con.start_play(inp)
    play_tick0 = con.ticks(); L('play', dict(load_tick=t_load, play_tick0=play_tick0, delay_ticks=play_tick0 - t_load))
    end = time.time() + (settle_ticks / 30.0 * 2 + 5) * con.hw.TS
    while con.ticks() < play_tick0 + settle_ticks:
        if time.time() > end: raise BenchError('game ticks not advancing after the load (paused? cutscene?): %d -> %d' % (play_tick0, con.ticks()))
        con.sleep(0.5)
    # 5. the reads that need no window first (every console read costs ~1 s: task 020 found that doing them AFTER the reset put ~4.5 s of the
    #    T0d window before the tick count started, so the counters covered ~745 ticks while the loop waited 600), then reset, window.
    #    The window still ends at the snapshot, which is requested right after the loop; the tick at its acknowledgement is recorded.
    dynH0 = con.r32(A['g_dyn_H'])
    dc0 = list(struct.unpack('<78I', con.peek(A[DC[0]], 312))); pres0 = con.r32(A['telem_presents'])
    con.w32(A['t0d_reset'], 1)
    for _ in range(20):
        if con.r32(A['t0d_reset']) == 0: break
        con.sleep(0.25)
    else: raise BenchError('t0d_reset not consumed (t0d_on = %d? a menu over the game?)' % con.r32(A['t0d_on']))
    tk0 = con.ticks(); w0 = time.time()
    cap = min(wall_cap * con.hw.TS, max(5.0, con.left() - 25 * con.hw.TS))
    while con.ticks() < tk0 + window_ticks and time.time() - w0 < cap: con.sleep(1.0)
    tkl = con.ticks(); wl = time.time()                                   # the end of the wait loop
    # 6. the snapshot is requested at once; at its acknowledgement (= the end of the T0d window) the tick count, the draw counters and the presents
    #    are read (3 reads, ~2-3 s after the ack, the nearest a PC-side read can get), then the bulk reads, which are outside the counters' window
    ack = {}
    def at_ack():
        ack['tk'] = con.ticks(); ack['w'] = time.time()
        ack['dc1'] = list(struct.unpack('<78I', con.peek(A[DC[0]], 312))); ack['pres1'] = con.r32(A['telem_presents'])
    w = T.read_window(con, A, None, snap=True, sleep=con.sleep, on_snap=at_ack)
    if not ack: at_ack()                                                  # no snapshot support (old build): read now
    dc1, pres1 = ack['dc1'], ack['pres1']
    tk1 = con.ticks(); w1 = time.time()
    L('window', dict(ticks=tk1 - tk0, loop_ticks=tkl - tk0, snap_ticks=ack['tk'] - tk0, frames=w['d'][0], seconds=round((w1 - w0) / con.hw.TS, 1), loop_seconds=round((wl - w0) / con.hw.TS, 1)))
    # 7. conditions
    cond = conditions(con, A, cfg, want, dynH0)
    L('conditions', dict(ok=cond['ok'], problems=cond['problems']))
    nfr = max(pres1 - pres0, 1)
    dcd = [b - a for a, b in zip(dc0, dc1)]
    dcs = dict(presents=pres1 - pres0, draws_per_frame=round(sum(dcd[0:26]) / float(nfr), 2), indices_per_frame=round(sum(dcd[26:52]) / float(nfr), 1),
               drawvertices_per_frame=round(sum(dcd[52:78]) / float(nfr), 2),
               by_phase={T.DC_PH[i]: dict(draws=round(dcd[i] / float(nfr), 2), indices=round(dcd[26 + i] / float(nfr), 1)) for i in range(26) if dcd[i] or dcd[26 + i]})
    run = dict(schema=1, id='%s_r%d' % (cfg['name'], rep), config=cfg, rep=rep, scene=scene, scene_via=how, input=input_spec,
               tag=con.build(), time=datetime.datetime.now().isoformat(timespec='seconds'),
               window=dict(play_tick0=play_tick0, settle_ticks=settle_ticks, window_ticks=window_ticks, ticks=tk1 - tk0, loop_ticks=tkl - tk0, snap_ticks=ack['tk'] - tk0, loop_wall_s=round((wl - w0) / con.hw.TS, 1),
                           tick0=tk0, tick1=tk1, load_tick=t_load,
                           presents=pres1 - pres0, wall_s=round((w1 - w0) / con.hw.TS, 1)),
               conditions=cond, settings0=settings0, settings=new.hex(), steps=steps, dc=dcs,
               st=w['d'], cons=w['cons'], seq=w['seq'], sum=T.summarize(w))
    run['ok'] = cond['ok']
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        p = os.path.join(out_dir, run['id'] + '.json'); tmp = p + '.tmp'
        with open(tmp, 'w') as f: json.dump(run, f)
        os.replace(tmp, p); run['path'] = p
    return run


def conditions(con, A, cfg, want, dynH0=None):
    """the applied conditions read back (decision 4: recorded with every run); ok = what was asked is what runs"""
    r = RES[cfg['res']]; a0, blk = settings_block(con, A)
    got = {k: blk[A[k] - a0] for k in list(want) + ['set_vsync', 'set_fps']}
    c = dict(res_w=con.r32(A['g_res_W']), res_h=con.r32(A['g_res_H']), msaa_index=con.r32(A['g_res_msidx']),
             slow_pm=con.r32(A['g_slow_pm']), slow_mode=con.r32(A['g_slow_mode']), gov_en=con.r8(A['g_gov_en']), occ_on=con.r8(A['g_occ_on']),
             t0d_on=con.r32(A['t0d_on']), settings=got, applied=con.r32(A['telem_applied']), dyn_H0=dynH0, dyn_H1=con.r32(A['g_dyn_H']))
    p = []
    for k, v in want.items():
        if got[k] != v: p.append('%s = %d, wanted %d' % (k, got[k], v))
    if got['set_vsync'] != want['set_vsync_sp']: p.append('effective set_vsync = %d, wanted %d' % (got['set_vsync'], want['set_vsync_sp']))
    if got['set_fps'] != want['set_fps_sp']: p.append('effective set_fps = %d, wanted %d' % (got['set_fps'], want['set_fps_sp']))
    if c['msaa_index'] != r['_msidx']: p.append('g_res_msidx = %d, wanted %d' % (c['msaa_index'], r['_msidx']))
    if r['_h'] and c['res_h'] != r['_h']: p.append('g_res_H = %d, wanted %d' % (c['res_h'], r['_h']))
    if r.get('_dyn'):                               # the dynamic-resolution height, read before and after the window
        lo, hi = r['_dyn']
        for k in ('dyn_H0', 'dyn_H1'):
            if c[k] is None or not lo <= c[k] <= hi: p.append('g_dyn_H (%s) = %s, wanted %d..%d' % (k, c[k], lo, hi))
    if c['slow_pm'] != (1870 if cfg['slow'] else 1000): p.append('g_slow_pm = %d' % c['slow_pm'])
    if c['gov_en']: p.append('governor on')
    if bool(c['occ_on']) != bool(cfg['culler']): p.append('g_occ_on = %d, culler wanted %d' % (c['occ_on'], cfg['culler']))
    c['ok'] = not p; c['problems'] = p
    return c


def restore(con, A, out_dir, log=print):
    """the console as the first run of out_dir found it (task 020: settings0.json now records the governor, g_slow_pm and OCC_t0d_on as found, and
    this puts each back; a settings0.json from before that has no such field and the governor is then LEFT as it is, never forced on): the set_*
    block (+ apply), g_slow_pm (1000 when not recorded), g_gov_en (only when recorded), OCC_t0d_on (0 when not recorded), the slow-down mode"""
    p = os.path.join(out_dir, 'settings0.json')
    if not os.path.exists(p): raise BenchError('%s missing: no run of that directory started' % p)
    s0 = json.load(open(p)); a0, cur = settings_block(con, A); old = bytes.fromhex(s0['settings'])
    if len(old) != len(cur): raise BenchError('settings0 has %d bytes, this build\'s block %d' % (len(old), len(cur)))
    diff = [i for i in range(len(cur)) if cur[i] != old[i]]
    if diff:
        lo, hi = min(diff), max(diff); con.poke(a0 + lo, old[lo:hi + 1])
    if diff and any(a0 + i in [A[k] for k in APPLY_NAMES] for i in diff):
        n0 = con.r32(A['telem_applied']); con.poke(A['telem_apply_req'], b'\x01')
        end = time.time() + 25 * con.hw.TS
        while time.time() < end and con.r32(A['telem_applied']) == n0: con.sleep(0.5)
    pm = s0.get('slow_pm', 1000); t0d = s0.get('t0d_on', 0); gov = s0.get('gov_en')
    con.w32(A['g_slow_pm'], pm); con.w32(A['t0d_on'], t0d)
    if gov is not None: con.poke(A['g_gov_en'], bytes([gov]))
    if s0.get('slow_mode') is not None: con.w32(A['g_slow_mode'], s0['slow_mode'])
    log('restored: settings (%d bytes changed), g_slow_pm %d, governor %s, OCC_t0d_on %d' % (len(diff), pm, ('as found (%d)' % gov) if gov is not None else 'left alone (not recorded)', t0d))
    return dict(changed=len(diff), slow_pm=pm, gov_en=gov, t0d_on=t0d)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('syms'); ap.add_argument('config', nargs='?')
    ap.add_argument('--rep', type=int, default=0); ap.add_argument('--out', default='telemetry/t0d2')
    ap.add_argument('--scene', default='b30_battle'); ap.add_argument('--input', default='none')
    ap.add_argument('--settle-ticks', type=int, default=90); ap.add_argument('--window-ticks', type=int, default=600)
    ap.add_argument('--wall-cap', type=float, default=45.0); ap.add_argument('--t0d-on', default='0x63')   # task 021: + bit 64, the culler meter (sum.culler_cpu; ignored by older builds)
    ap.add_argument('--restore', metavar='DIR')
    a = ap.parse_args(argv)
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import hw
    con = HwCon(hw); A = T.load_syms(a.syms)
    for k in ('t0d_on', 'set_res_sp', 'g_slow_pm', 'tl_dc_n', 'telem_apply_req', 'g_dyn_H'):
        if k not in A: print('%s not in %s: not a telem build of this branch?' % (k, a.syms)); return 1
    try:
        if a.restore: restore(con, A, a.restore); return 0
        if not a.config: ap.error('CONFIG')
        run = run_bench(con, A, parse_config(a.config), a.rep, a.scene, a.input, a.settle_ticks, a.window_ticks, a.wall_cap, int(a.t0d_on, 0),
                        a.out, log=lambda s: print(s, flush=True))
    except (BenchError, hw.HwError) as e:
        print('t0d2_bench: %s' % e); return 1
    s = run['sum']
    print('%s: %s frames, window %d ticks / %.1f s | GPU busy %s us, CPU %s us, %s fps | culled tris %s%% objects %s%% | A1 %s%% / %s%% | conditions %s -> %s'
          % (run['id'], s['frames'], run['window']['ticks'], run['window']['wall_s'], s['g']['busy_us'], s['g']['cpu_stock_us'], s['g']['fps'],
             s['culled']['tris_pct'], s['culled']['objects_pct'], s['eof'][0]['a1_pct'], s['eof'][1]['a1_pct'],
             'ok' if run['ok'] else 'NOT AS CONFIGURED %s' % run['conditions']['problems'], run['path']))
    return 0 if run['ok'] else EXIT_BAD_CONDITIONS


if __name__ == '__main__':
    sys.exit(main())
