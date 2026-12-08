#!/usr/bin/env python3
"""hwcap.py - AA competition HW capture driver (docs/modules/tooling.md section 1). PC VM only, run from mod/ under a
lease (HW_OWNER / HW_TOKEN), one chunk (~150 s) per shell call:

  python3 tools/aa_eval/hwcap.py [--budget 150] [--session NAME] run PLAN [PLAN ...]
  python3 tools/aa_eval/hwcap.py [--budget 150] p0 [RX,RX,...]          look calibration (b30, paused, resume/look/pause)
  python3 tools/aa_eval/hwcap.py status | check NAME
  python3 tools/aa_eval/hwcap.py [--budget 150] estimate PLAN [PLAN ...]    expected console time / chunk count (no hardware)
PLANs: setup | game:<scene> | load:<scene> | static:<scene> | motion:<scene> (noaa, msaa2x, ss4) | restore
       task 031 / 041 (SEAM, session aa-s1): s1static:<scene> (noaa x2, seam, seam_mask, msaa2x, ss4 + repeats) |
       s1motion:b30_battle (stop-motion: noaa, seam, seam_mask, ss4, noaa_r1 per step). Task 041: seam = the AA menu entry (set_msaa_sp 9 +
       apply, so res_compute sets g_seam_on; g_seam_force must be 0), seam_mask = the same + seam_dbg 1 (SEAM's lines solid magenta: the pixel
       mask of score.py --mask / crawl.py --mask-mode seam_mask); every other mode needs g_seam_on 0. TFAA 1X and the round-1/2 stand-ins
       are gone (task 041).
A plan is a list of items; items whose key is in state.json (or captures.jsonl) are skipped, so a chunk that stopped on
its time budget is simply run again. Any assertion failure or console error stops the chunk (exit 2 / 1): nothing is
retried (a write is never repeated). Output: one JSON object.

Session: aa-r0 for the baseline plans; the s1 plans run in the session aa-s1 (own state.json, captures, BMP names; look calibration and
original settings are copied once). --session / HWCAP_SESSION override.
Files (PC, git-ignored): telemetry/aa_eval/caps/aa-r0/<scene>/static/<tag>.png, motion/stepNN_<tag>.png, steps.json,
captures.jsonl, state.json. The BMPs stay in mod/screenshots/aa-r0_*.bmp."""
import json, os, re, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
import hw
hw.GET_KBS = 70.0           # the screenshots listing is capped at ~40 names, so get() cannot size the new file: assume 3.7 MB at 150 KB/s (wait ~74 s; 4X SS fetches take ~60 s)

SESSION = 'aa-r0'
S1_SESSION = 'aa-s1'        # task 031: the SEAM capture (s1static / s1motion)
MODES = {'noaa': 0, 'msaa2x': 1, 'ss4': 7, 'seam': 9, 'seam_mask': 9}       # task 041: set_msaa_sp per mode (9 = SEAM, the AA menu entry)
# SEAM (src/seam.c): seam_dbg per mode (g_seam_on follows the menu); every other mode needs g_seam_on 0 and seam_dbg 0. seam_mask = the debug mask
SEAM_ON = {'seam': (1, 0), 'seam_mask': (1, 1)}
SCENES = {   # map, difficulty name, expect (None = the scene record), tol
    'b30_battle': dict(map='b30', diff='normal', expect=[-59.413, 25.645, 1.847], tol=0.05, motion=True),
    'gpu2': dict(map='c20', diff='normal', expect=None, tol=30.0, motion=False),     # the known position-check error ()
    'sniper': dict(map='a50', diff='normal', expect=None, tol=0.05, motion=True),
    'int1': dict(map='d20', diff='normal', expect=None, tol=0.05, motion=False),
}
BMP_BYTES = 54 + 1280 * 720 * 4
K_STEPS = 10
SETTLE = {'noaa': 2.5, 'msaa2x': 3.5, 'ss4': 3.5}
SETTLE.update({m: 3.0 for m in SEAM_ON})          # (a first frame of a new view may still grow the edge set: seam_bst need is asserted 0)


class AssertFail(Exception): pass


def use_session(name):
    global SESSION
    SESSION = name


def root(*a): return os.path.join(hw.proj(), *hw.modrel().split('/'), 'telemetry', 'aa_eval', 'caps', SESSION, *a)
def ensure(p):
    os.makedirs(p, exist_ok=True); return p
def jload(p, d):
    try:
        with open(p) as f: return json.load(f)
    except (OSError, ValueError): return d
def jsave(p, o):
    ensure(os.path.dirname(p)); t = p + '.tmp'
    with open(t, 'w') as f: json.dump(o, f, indent=1)
    os.replace(t, p)


def S(): return jload(root('state.json'), {})
def Ssave(s): jsave(root('state.json'), s)


_HAVE = {}
def have(sym):
    """the build has this symbol (feature detect: older builds lack some symbols)"""
    try: key = (hw.status().get('pong') or {}).get('build') or ''
    except hw.HwError: key = ''
    if (key, sym) not in _HAVE:
        try: hw._resolve(sym); _HAVE[(key, sym)] = True
        except hw.HwError: _HAVE[(key, sym)] = False
    return _HAVE[(key, sym)]


def rd(sym, n): return bytes.fromhex(hw.peek(sym, n)['hex'])
def u32(sym): return int.from_bytes(rd(sym, 4), 'little')
def pong(): return hw.status().get('pong') or {}


def sleep(s):
    time.sleep(s)


# ---------------------------------------------------------------------------------------------------------- state reads
def read_settings():
    specs = [('g_res_W', 8), ('g_res_msidx', 5), ('g_dyn_force', 4),
             ('g_gov_en', 1), ('OCC_telem_applied', 4)]
    specs += [(sym, n) for sym, n in [('g_seam_on', 1), ('g_seam_force', 1), ('seam_dbg', 4), ('seam_st', 4)] if have(sym)]
    set_syms = ('set_res_sp', 'set_msaa_sp', 'set_stats', 'set_dyn_sp', 'set_pstats')
    specs += [(sym, 1) for sym in set_syms if have(sym)]
    addrs = {sym: hw._resolve(sym)[0] for sym, _ in specs}
    got = hw._peek_many([(addrs[sym], n) for sym, n in specs], batch=True)
    data = {sym: got[addrs[sym]] for sym, _ in specs}
    v = {sym: data.get(sym, bytes(1))[0] for sym in set_syms}
    wh = data['g_res_W']; v['g_res_W'] = int.from_bytes(wh[:4], 'little'); v['g_res_H'] = int.from_bytes(wh[4:], 'little')
    for sym in ('g_res_msidx', 'g_dyn_force', 'g_gov_en', 'OCC_telem_applied', 'g_seam_on', 'g_seam_force', 'seam_dbg', 'seam_st'):
        v['seam_runs' if sym == 'seam_st' else sym] = int.from_bytes(data.get(sym, bytes(4))[:4], 'little')

    return v


def assert_state(mode, need_paused=True):
    """aa-harness 1.3. Returns the readback dict; raises AssertFail on any mismatch (the capture is aborted)."""
    ini = MODES[mode]; s = S(); v = read_settings(); bad = []
    want = dict(set_dyn_sp=0, set_res_sp=3, g_res_W=1280, g_res_H=720, g_dyn_force=0, g_gov_en=0, set_stats=0, set_pstats=0,
                set_msaa_sp=ini, g_res_msidx=ini, g_seam_force=0)
    want['g_seam_on'], want['seam_dbg'] = SEAM_ON.get(mode, (0, 0))
    for k, w in want.items():
        if v[k] != w: bad.append('%s=%s want %s' % (k, v[k], w))
    ap = s.get('apply') or {}
    if v['OCC_telem_applied'] <= ap.get('applied_before', 1 << 40): bad.append('OCC_telem_applied did not advance since the mode apply')
    p0 = pong(); now = time.time()
    if now - ap.get('t', 0) < SETTLE[mode] - 0.3: bad.append('only %.1f s since the apply' % (now - ap.get('t', 0)))
    if (p0.get('presents') or 0) - ap.get('presents', 1 << 40) < 10: bad.append('fewer than 10 Presents since the apply')
    snap = hw._snap(6.0)                              # two newer pongs: presents moving, ticks flat when paused
    v['paused'] = bool(snap['paused']); v['presents'] = snap['presents']; v['ticks'] = snap['ticks']
    if need_paused and not snap['paused']: bad.append('not paused (ticks moving or presents stalled)')
    if mode in SEAM_ON:                                # SEAM must really draw (runs advancing, no skip) a fully grown set (need 0) on the back buffer
        r0 = v['seam_runs']; sk = hw.seam_status(); v['seam'] = {k: sk['st'][k] for k in ('runs', 'lines', 'row', 'sk_wait', 'sk_nosnap', 'sk_mat')}
        v['seam']['need'] = sk['build']['need']
        if sk['st']['runs'] <= r0: bad.append('seam_st runs not advancing (%d -> %d): %s' % (r0, sk['st']['runs'], {k: x for k, x in sk['st'].items() if k.startswith('sk_') and x}))
        if sk['st']['row'] != 1: bad.append('seam_st row = %d, want 1 (direct back buffer)' % sk['st']['row'])
        if sk['build']['need']: bad.append('the SEAM edge set is still growing in this view (need %d): wait, then capture' % sk['build']['need'])
    v['mode'] = mode; v['ok'] = not bad
    if bad: raise AssertFail('%s: %s' % (mode, '; '.join(bad)) + ' | ' + json.dumps(v))
    return v


# ---------------------------------------------------------------------------------------------------------- mode switch
def switch(mode, settle=True):
    """set_msaa_sp + OCC_telem_apply_req 01, wait until OCC_telem_applied advanced, then settle. No-op when already there
    (state.json says the last apply was this mode and the pokes read back the same)."""
    s = S(); ini = MODES[mode]
    cur = read_settings()
    son, sdbg = SEAM_ON.get(mode, (0, 0))
    if (cur['set_msaa_sp'] == ini and cur['g_res_msidx'] == ini and cur['g_seam_force'] == 0
            and (cur['g_seam_on'], cur['seam_dbg']) == (son, sdbg) and s.get('apply', {}).get('mode') == mode): return False
    hw.poke('set_msaa_sp', '%02x' % ini)
    if have('g_seam_on'):                          # task 041: SEAM is the menu entry (set_msaa_sp 9 -> res_compute); only the debug mask and the override are poked
        hw.poke('seam_dbg', '%02x000000' % sdbg)
        if have('g_seam_force'): hw.poke('g_seam_force', '00')
    elif son: raise AssertFail('this build has no SEAM (g_seam_on): ensure_build a task-041 telem build')
    before = u32('OCC_telem_applied')
    hw.poke('OCC_telem_apply_req', '01')
    t0 = time.time()
    while time.time() - t0 < 15:
        if u32('OCC_telem_applied') > before: break
        sleep(0.4)
    else: raise AssertFail('OCC_telem_applied did not advance within 15 s after the apply request (%s)' % mode)
    p = pong()
    s['apply'] = dict(mode=mode, t=time.time(), applied_before=before, presents=p.get('presents') or 0)
    Ssave(s)
    if settle: sleep(SETTLE[mode])
    return True


# ---------------------------------------------------------------------------------------------------------- screenshot
def shoot(scene, tag, sub, meter=None):
    """one screenshot of the front buffer -> BMP on the PC -> lossless PNG under caps/<scene>/<sub>/<tag>.png"""
    try: from PIL import Image                      # (no PIL on the hw bridge's Windows Python: keep the BMP bytes under the .png
    except ImportError: Image = None                 #  name - cv2.imread / common.load decode by content - and skip the size check)
    start = time.monotonic(); gap0 = meter.seconds['gaps'] if meter else 0.0
    hw.need()
    slow = tag.startswith('ss4') or '_ss4' in tag
    hw.GET_KBS = 70.0 if slow else 140.0          # planning rate only: 4X SS frames (11 fps) fetch at ~50 KB/s, the others ~150 KB/s
    if hw.DEADLINE and hw.DEADLINE - time.time() < (100 if slow else 66): raise hw.NotSent('not enough budget left for shot + fetch (before the shot)')
    c0 = u32('g_shot_count')                          # task 033a: g_shot_count advances only for a shot that was written whole
    hw.agent('screenshot', 15)
    t0 = time.time()
    while u32('g_shot_count') == c0:
        if time.time() - t0 > 14: raise hw.HwError('g_shot_count did not advance after the screenshot request (ss_err %s: 1 disk full, 2 folder limit, 3 create / rename, 4 write)' % u32('ss_err'))
        sleep(0.5)
    n = u32('g_shot_last'); name = 'screenshots\\shot%04d.bmp' % n
    sleep(3.0)
    loc = 'mod/screenshots/%s_%s_%s.bmp' % (SESSION, scene, tag.replace('/', '_'))
    transfer = time.monotonic()
    if meter: meter.seconds['capture'] += max(0.0, transfer - start - (meter.seconds['gaps'] - gap0))
    gap0 = meter.seconds['gaps'] if meter else 0.0
    r = hw.get(name, local=loc, overwrite=True)
    if r.get('bytes') != BMP_BYTES:
        sleep(3.0); r = hw.get(name, local=loc, overwrite=True)          # a read: the file was still being written
        if r.get('bytes') != BMP_BYTES: raise hw.HwError('%s: %s bytes, want %d' % (name, r.get('bytes'), BMP_BYTES))
    out = ensure(root(scene, sub)); png = os.path.join(out, tag + '.png')
    src = os.path.join(hw.proj(), *loc.split('/'))
    if r.get('local') and os.path.isfile(r['local']): src = r['local']        # task #60: hw.get stores a screenshot as a PNG (stdlib) and removes the BMP
    if src.lower().endswith('.png'):
        import pngio, shutil
        w, h, _ = pngio.read_rgb(src)
        if (w, h) != (1280, 720): raise hw.HwError('%s is %dx%d, want 1280x720' % (name, w, h))
        shutil.copyfile(src, png)
    elif Image is None:
        import shutil; shutil.copyfile(src, png)
    else:
        im = Image.open(src).convert('RGB')
        if im.size != (1280, 720): raise hw.HwError('%s is %s, want 1280x720' % (name, im.size))
        im.save(png)
    if meter: meter.seconds['transfer'] += max(0.0, time.monotonic() - transfer - (meter.seconds['gaps'] - gap0))
    return dict(bmp=name, local=os.path.relpath(src, hw.proj()).replace(os.sep, '/'), png=os.path.relpath(png, root()), bytes=r['bytes'], seconds=r.get('seconds'))


def log_capture(rec):
    ensure(root())
    with open(root('captures.jsonl'), 'a') as f: f.write(json.dumps(rec) + '\n')


def done_keys():
    ks = set(S().get('done', []))
    try:
        with open(root('captures.jsonl')) as f:
            for l in f:
                try: r = json.loads(l)
                except ValueError: continue
                if r.get('ok'): ks.add(r['key'])
    except OSError: pass
    return ks


def mark(key):
    s = S(); s.setdefault('done', []).append(key); Ssave(s)


# ---------------------------------------------------------------------------------------------------------- items
def it_setup():
    s = S(); cur = read_settings()
    if 'orig' not in s: s['orig'] = {k: cur[k] for k in ('set_res_sp', 'set_msaa_sp', 'set_stats', 'set_dyn_sp', 'set_pstats', 'g_dyn_force', 'g_gov_en')}
    s['orig']['slow_pm_read'] = u32('g_slow_pm'); Ssave(s)
    for sym, hx in (('g_gov_en', '00'), ('set_dyn_sp', '00'), ('set_res_sp', '03'), ('set_msaa_sp', '00'), ('set_stats', '00'),
                    ('set_pstats', '00')):
        hw.poke(sym, hx)
    if cur['g_dyn_force'] != 0: raise AssertFail('g_dyn_force = %d, not 0 (never pin, C1; not poking it)' % cur['g_dyn_force'])
    before = u32('OCC_telem_applied'); hw.poke('OCC_telem_apply_req', '01'); t0 = time.time()
    while u32('OCC_telem_applied') <= before:
        if time.time() - t0 > 15: raise AssertFail('apply did not advance')
        sleep(0.4)
    p = pong(); s = S(); s['apply'] = dict(mode='noaa', t=time.time(), applied_before=before, presents=p.get('presents') or 0); Ssave(s)
    sleep(3.0)
    return dict(orig=s['orig'], now=read_settings())


def it_game(scene):
    sc = SCENES[scene]; st = hw.state(False)
    if st.get('screen') == 'game' and st.get('map') == sc['map']: return dict(already=True, map=st['map'])
    return hw.to_game(sc['map'], sc['diff'])


def it_load(scene, motion=False):
    sc = SCENES[scene]
    r = hw.scene_load(scene, expect=sc['expect'], tol=sc['tol'])
    sleep(2.0)
    pz = hw.pause(); sleep(3.0)
    pl = hw.player()
    ss = S(); ss.setdefault('player', {})[scene] = {k: pl.get(k) for k in ('pos', 'yaw', 'pitch', 'health', 'shield', 'dead', 'ticks')}
    if motion:                                       # a (re)load restarts the step sequence
        ss.setdefault('step0_health', {})[scene] = pl.get('health')
        ss.setdefault('steps', {})[scene] = {'0': dict(step=0, yaw=pl['yaw'], pitch=pl['pitch'])}
        jsave(root(scene, 'motion', 'steps.json'), [ss['steps'][scene]['0']])
    Ssave(ss)
    return dict(load={k: r.get(k) for k in ('error_to_expect', 'after', 'verified', 'seconds')}, pause=pz.get('paused'), player=ss['player'][scene])


def cap(scene, step, tag, mode, sub):
    """one capture: switch (if needed) -> assert_state -> screenshot -> log. step None for the static set."""
    key = '%s|%s|%s' % (scene, 'static' if step is None else 'step%02d' % step, tag)
    sw = switch(mode)
    a = assert_state(mode)
    t0 = time.time()
    fn = tag if step is None else 'step%02d_%s' % (step, tag)
    sh = shoot(scene, fn, sub)
    ss = S(); pl = (ss.get('player') or {}).get(scene)
    rec = dict(key=key, ok=True, scene=scene, step=step, tag=tag, mode=mode, ini=MODES[mode], switched=sw, shot=sh, assert_state=a,
               player=pl, presents_after=pong().get('presents'), ticks_after=pong().get('ticks'),
               t=time.strftime('%Y-%m-%dT%H:%M:%S'), seconds=round(time.time() - t0, 1))
    log_capture(rec)
    return dict(tag=tag, png=sh['png'], switched=sw)


STATIC_ORDER = [('noaa', 'noaa'), ('noaa_r1', 'noaa'), ('msaa2x', 'msaa2x'), ('ss4', 'ss4'), ('ss4_r1', 'ss4'), ('noaa_r2', 'noaa')]
# b30 runs the SS round trip (probe V1) first: noaa, noaa_r1, ss4, noaa_r2, then the rest of the set on the same frame
B30_ORDER = [('noaa', 'noaa'), ('noaa_r1', 'noaa'), ('ss4', 'ss4'), ('noaa_r2', 'noaa'), ('msaa2x', 'msaa2x'), ('ss4_r1', 'ss4')]


def it_step(scene, k):
    """motion step k (>= 1): noaa, resume, look, pause, player, safety. Step 0 is the static frame (no look)."""
    ps = S().get('p0') or {}
    if not ps: raise AssertFail('no P0 choice in state.json (run p0, then set it: hwcap.py setp0 RX RY FRAMES)')
    skip = os.environ.get('HWCAP_SKIPLOOK') == '1'          # recovery: the look of this step already happened, only pause + read
    if not skip and hw.DEADLINE and hw.DEADLINE - time.time() < 115: raise hw.NotSent('not enough budget for resume + look + pause (never leave the game running)')
    sw = switch('noaa')
    pl0 = (S().get('player') or {}).get(scene) or {}
    if not skip:
        hw.resume(); sleep(0.5)
        hw.look(ps['rx'], ps['ry'], ps['frames'])
    hw.pause(); sleep(1.0)
    pl = hw.player(); stt = hw.state(True)
    rec = {k2: pl.get(k2) for k2 in ('pos', 'yaw', 'pitch', 'health', 'shield', 'dead', 'ticks')}
    rec.update(cutscene=stt.get('cutscene'), input_disabled=stt.get('input_disabled'))
    ss = S(); ss.setdefault('player', {})[scene] = rec
    ss.setdefault('steps', {}).setdefault(scene, {})[str(k)] = dict(step=k, yaw=pl['yaw'], pitch=pl['pitch'])
    Ssave(ss)
    steps = [ss['steps'][scene][x] for x in sorted(ss['steps'][scene], key=int)]
    jsave(root(scene, 'motion', 'steps.json'), steps)
    first = (ss.get('step0_health') or {}).get(scene)
    if rec['dead'] or rec['cutscene'] or rec['input_disabled'] or (first and rec['health'] is not None and rec['health'] < 0.5 * first):
        raise AssertFail('motion run aborted at step %d: %s (reload the scene and restart the sequence)' % (k, json.dumps(rec, default=str)))
    return dict(step=k, yaw=pl['yaw'], pitch=pl['pitch'], health=rec['health'], switched=sw)


# task 031: the SEAM frame sets. A scene reload does NOT reproduce a frame, so every frame set (the static frame, and each stop-motion step)
# carries its OWN no-AA bracket and its OWN same-frame 4X SS reference.
S1_ORDER = [('noaa', 'noaa'), ('noaa_r1', 'noaa'), ('seam', 'seam'), ('seam_mask', 'seam_mask'), ('msaa2x', 'msaa2x'),
            ('ss4', 'ss4'), ('noaa_r2', 'noaa'), ('ss4_r1', 'ss4'), ('seam_r1', 'seam')]
S1_FRAME = [('noaa', 'noaa'), ('seam', 'seam'), ('seam_mask', 'seam_mask'), ('ss4', 'ss4'), ('noaa_r1', 'noaa')]


# TYPICAL seconds (estimates from the code's own timings, not yet measured on r1: switch + settle 3-6 s, assert_state ~7 s, shot ~8 s, fetch 3.7 MB at
# ~140 KB/s = 27 s, at ~50 KB/s for 4X SS = 74 s)
EST_SHOT, EST_SS4, EST_MOVE = 60, 100, 115
TYPICAL = {'shot': 45, 'ss4': 95, 'move': 35, 'load': 100, 'setup': 25, 'take': 45, 'bfetch': 75, 'brm': 10}      # (bursts: unmeasured, screening: ~2 min a take)


def _est(tag): return EST_SS4 if tag.startswith('ss4') else EST_SHOT


def plan_static(scene, s1=False):
    items = [('setup', 60, it_setup)] if s1 else []  # (s1: a session of its own: needs its own 'orig' / 'apply')
    items.append(('%s|load' % scene, 135, lambda: it_load(scene)))
    order = S1_ORDER if s1 else B30_ORDER if scene == 'b30_battle' else STATIC_ORDER
    for tag, mode in order:
        items.append(('%s|static|%s' % (scene, tag), _est(tag), (lambda t=tag, m=mode: cap(scene, None, t, m, 'static'))))
    return items


def plan_motion(scene, s1=False):
    # step 0 = the static frame of the motion run. Baseline: noaa, msaa2x, ss4 (+ noaa_r1); s1: S1_FRAME. Every step k >= 1 repeats the set after its own look.
    items = [('setup', 60, it_setup)] if s1 else []
    items.append(('%s|load_motion' % scene, 135, lambda: it_load(scene, True)))
    def mk(k, tag, mode):
        return ('%s|step%02d|%s' % (scene, k, tag), _est(tag), lambda: cap(scene, k, tag, mode, 'motion'))
    ms = tuple(S1_FRAME) if s1 else (('noaa', 'noaa'), ('msaa2x', 'msaa2x'), ('ss4', 'ss4'))
    for tag, mode in ms:
        items.append(mk(0, tag, mode))
    if not s1: items.append(mk(0, 'noaa_r1', 'noaa'))
    for k in range(1, K_STEPS + 1):
        items.append(('%s|stepmove%02d' % (scene, k), EST_MOVE, (lambda kk=k: it_step(scene, kk))))
        for tag, mode in ms:
            items.append(mk(k, tag, mode))
        if not s1 and k in (4, 8):
            items.append(mk(k, 'noaa_r1', 'noaa'))
            items.append(mk(k, 'ss4_r1', 'ss4'))
    return items


def typical_s(key):
    if key == 'setup': return TYPICAL['setup']
    if key.endswith('|load') or key.endswith('|load_motion'): return TYPICAL['load']
    if '|stepmove' in key: return TYPICAL['move']
    return TYPICAL['ss4'] if re.search(r'\|ss4(_r\d)?$', key) else TYPICAL['shot']


def estimate(plans, budget=150.0):
    """expected console time and chunk count of plans (greedy, as run(): an item starts only when its guard fits in the budget left)"""
    items = [it for p in plans for it in expand(p)]
    chunks, left, total, per = 1, budget, 0.0, {}
    for key, est, _ in items:
        t = typical_s(key)
        if left < est: chunks += 1; left = budget
        left -= t; total += t
        m = re.search(r'\|step(?:move)?(\d\d)', key)
        if m: per['step' + m.group(1)] = per.get('step' + m.group(1), 0.0) + t
    return dict(items=len(items), typical_s=round(total), chunks=chunks, budget=budget, per_step_s={k: round(v) for k, v in per.items()})


def it_restore():
    s = S(); o = s.get('orig') or {}
    for sym in ('set_stats', 'set_pstats'): hw.poke(sym, '00')
    if have('g_seam_on'): hw.poke('seam_dbg', '00000000')
    if have('g_seam_force'): hw.poke('g_seam_force', '00')
    hw.poke('set_msaa_sp', '%02x' % o.get('set_msaa_sp', 0))
    if o.get('set_dyn_sp') is not None: hw.poke('set_dyn_sp', '%02x' % o['set_dyn_sp'])
    if o.get('set_res_sp') is not None: hw.poke('set_res_sp', '%02x' % o['set_res_sp'])
    before = u32('OCC_telem_applied'); hw.poke('OCC_telem_apply_req', '01'); t0 = time.time()
    while u32('OCC_telem_applied') <= before:
        if time.time() - t0 > 15: raise AssertFail('apply did not advance')
        sleep(0.4)
    return read_settings()



PLANS = {'static': plan_static, 'motion': plan_motion,
         's1static': lambda sc: plan_static(sc, s1=True), 's1motion': lambda sc: plan_motion(sc, s1=True)}


def expand(name):
    if name == 'setup': return [('setup', 60, it_setup)]
    if name == 'tonoaa': return [('tonoaa|%s' % time.time(), 30, lambda: switch('noaa'))]
    if name == 'restore': return [('restore|%s' % time.time(), 40, it_restore)]
    kind, _, arg = name.partition(':')
    if kind == 'game': return [('%s|game' % arg, 60, lambda: it_game(arg))]
    if kind == 'load': return [('%s|load|%s' % (arg, time.time()), 150, lambda: it_load(arg))]
    if kind in PLANS: return PLANS[kind](arg)
    raise SystemExit('unknown plan %r' % name)


def run(plans, budget):
    hw.DEADLINE = time.time() + budget
    items = [it for p in plans for it in expand(p)]
    done = done_keys(); out = dict(ok=True, did=[], stopped=None, remaining=0)
    for i, (key, est, fn) in enumerate(items):
        if key in done: continue
        left = hw.DEADLINE - time.time()
        if left < est:
            out['stopped'] = 'budget: %.0f s left, next %s needs ~%d s' % (left, key, est); out['remaining'] = len([x for x in items[i:] if x[0] not in done]); break
        t0 = time.time()
        try: r = fn()
        except AssertFail as e:
            out.update(ok=False, failed=key, error='AssertFail: %s' % e); return out, 2
        except hw.NotSent as e:
            out['stopped'] = 'budget (NotSent before any write): %s' % e; out['remaining'] = len([x for x in items[i:] if x[0] not in done]); break
        except hw.ConsoleDown as e:
            out.update(ok=False, failed=key, error='CONSOLE DOWN: %s' % e); return out, 3
        except (hw.HwError, OSError, ValueError, KeyError) as e:
            out.update(ok=False, failed=key, error='%s: %s' % (type(e).__name__, e)); return out, 1
        if not re.search(r'\|(static|step\d\d)\|', key): mark(key)      # captures are marked by captures.jsonl
        out['did'].append(dict(key=key, s=round(time.time() - t0, 1), r=r))
    return out, 0


def p0(rxs, budget):
    """look calibration (aa-harness P0). Needs the paused b30 scene and vpad on. 3 repeats per RX, RY = -0.4 RX, FRAMES 2."""
    import math
    hw.DEADLINE = time.time() + budget
    s = S(); res = s.get('p0_runs') or {}; last_pl = None
    for spec in rxs:
        rx, ry, fr = (spec if isinstance(spec, tuple) else (spec, int(-0.4 * spec), 2))
        for rep in range(3):
            key = '%d/%d/%d#%d' % (rx, ry, fr, rep) if isinstance(spec, tuple) else '%d/%d' % (rx, rep)
            if key in res: continue
            if hw.DEADLINE - time.time() < 82: s = S(); s['p0_runs'] = res; Ssave(s); return dict(partial=True, runs=res)
            a = last_pl or hw.player(); hw.resume(); sleep(0.3); hw.look(rx, ry, fr); hw.pause(); sleep(0.5); b = hw.player()
            dy = (b['yaw'] - a['yaw'] + math.pi) % (2 * math.pi) - math.pi; dp = b['pitch'] - a['pitch']
            last_pl = b; res[key] = dict(rx=rx, ry=ry, frames=fr, dyaw=dy, dpitch=dp, px_x=914 * dy, px_y=914 * dp, health=b.get('health'), dead=b.get('dead'))
            s = S(); s['p0_runs'] = res; Ssave(s)
    return dict(partial=False, runs=res)


def pick_session(argv, explicit):
    """--session NAME / HWCAP_SESSION, else aa-s1 when every plan of `run` is an s1 plan, else aa-r0 (a mix is refused)"""
    if explicit: return explicit
    if os.environ.get('HWCAP_SESSION'): return os.environ['HWCAP_SESSION']
    if argv and argv[0] == 'run':
        s1 = [p.startswith('s1') for p in argv[1:]]
        if s1 and all(s1): return S1_SESSION
        if any(s1): raise SystemExit('s1 plans (SEAM) run in the %s session, the others in aa-r0: run them in separate calls' % S1_SESSION)
    return 'aa-r0'


def seed_session(prev='aa-r0'):
    """a new session starts with the physical calibration of the old one (look P0, first-frame health) and the original settings (so
    `restore` puts the user's values back, not whatever the last run left); item keys and captures are NOT copied"""
    s = S()
    if SESSION == prev: return
    old = jload(os.path.join(hw.proj(), *hw.modrel().split('/'), 'telemetry', 'aa_eval', 'caps', prev, 'state.json'), {})
    ch = False
    for k in ('p0', 'step0_health', 'orig'):
        if k not in s and k in old: s[k] = old[k]; ch = True
    if ch: Ssave(s)


def main(argv):
    budget = 150.0; session = None
    while argv and argv[0] in ('--budget', '--session'):
        if argv[0] == '--budget': budget = float(argv[1])
        else: session = argv[1]
        argv = argv[2:]
    use_session(pick_session(argv, session)); seed_session()
    hw.OWNER = os.environ.get('HW_OWNER'); hw.TOKEN = os.environ.get('HW_TOKEN')
    if not argv: raise SystemExit(__doc__)
    cmd = argv[0]
    if cmd == 'status': print(json.dumps(dict(state=S(), captures=sum(1 for _ in open(root('captures.jsonl'))) if os.path.exists(root('captures.jsonl')) else 0), indent=1, default=str)); return 0
    if cmd == 'estimate': print(json.dumps(estimate(argv[1:], budget), indent=1)); return 0
    if cmd == 'setp0':
        s = S(); s['p0'] = dict(rx=int(argv[1]), ry=int(argv[2]), frames=int(argv[3])); Ssave(s); print(json.dumps(s['p0'])); return 0
    if cmd == 'step0health':
        s = S(); s.setdefault('step0_health', {})[argv[1]] = float(argv[2]); Ssave(s); return 0
    if cmd == 'p0':
        rxs = [(tuple(int(y) for y in x.split(':')) if ':' in x else int(x)) for x in argv[1].split(',')] if len(argv) > 1 else [2500, 4000, 6000, 9000]
        try: out = dict(ok=True, **p0(rxs, budget))
        except (hw.HwError, OSError, KeyError) as e: out = dict(ok=False, error='%s: %s' % (type(e).__name__, e)); print(json.dumps(out, indent=1, default=str)); return 1
        print(json.dumps(out, indent=1, default=str)); return 0
    if cmd == 'run':
        out, rc = run(argv[1:], budget)
        print(json.dumps(out, indent=1, default=str)); return rc
    raise SystemExit(__doc__)


if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
