#!/usr/bin/env python3
"""scope_zoom_job.py - task 206 Part A: the OUTCOME check of the scope-zoom code (src/asm/50_zoom.asm -> a C port, branch task/205-leaf) and of
the texture filter option (36_tex_filter.asm -> texfilt.c) on hardware, BASE build (pre-rework) vs BRANCH build. A hw-bridge job (holds the pm lease),
built on visual_check_job's flow (two deploys, BASE first) and edgeaa_job's rig (scene load, HREC route played to an exact tick, game paused, screenshots).

  python3 tools/measure/scope_zoom_job.py BASE_BUILD BRANCH_BUILD [--states 720p,43,ana,dyn468] [--phases states|tex|all] [--scene zoom_a30] [--map a30]
        [--difficulty normal] [--make-scene] [--method auto|hrec|press] [--swap auto|yes|no] [--ticks 90] [--no-tex] [--tex-scene NAME]
        [--engage-thr 0.02] [--effect-px 200] [--mask-box x0,y0,x1,y1] [--budget 3300] [--tag NAME]
BUDGET / JOB LINES (the console slot is 55 min): one core-load pose costs ~1.6 min (1.4-1.8), a deploy ~7 min. A pose = core-load + display state + route to the exact tick + shot;
  a state needs 1 control pose + 1 pose per zoom level (the repeat shot of the frozen frame is free). The job prints at its start which phases THIS run does, which it does NOT
  (it must be queued as its own line) and the estimated time (PLAN / ESTIMATE lines), starts no phase later than budget - 600 s (deferred phases are listed, rc 1, --resume continues:
  only the roles with pending phases are deployed). Default run = job line 1 (--phases states: 720p, 43, ana, dyn468 = every zoom code path x both aspect classes), est. 43 min
  (39-46, incl. 3 min for creating the scene; +10 if the engage fallbacks swap / press are needed); job line 2 = `--phases all --states dyn720` (dyn720 + the texture filter), est. 33 min
  (31-35; 30 once the scene exists). The texture filter and dyn720 are NOT in the default run: said in the PLAN and the summary (rc-neutral). A sniper run (2 levels = 3 poses per state)
  does not fit one line with 4 states: split --states (the PLAN warns whenever a run does not fit).
  python3 tools/measure/scope_zoom_job.py --resume telemetry/scope_zoom/RUN      (continue: finished build x state phases are kept)
  python3 tools/measure/scope_zoom_job.py --analyse telemetry/scope_zoom/RUN     (re-write the comparison from the saved files, no console)

WEAPONS (--weapon, owner 11-21): pistol = second campaign level a30 (scene zoom_a30, 1 zoom level, default); sniper = third level a50 (scene zoom_a50: you spawn with the sniper rifle;
  --levels 2 = every R3 click is captured, each level must change the picture vs the previous one, and base vs branch is compared per level; phases are named sniper_<state>;
  the texture filter part runs with the pistol only); rocket = OWNER CHECK, not reachable from a job (ROCKET_REASON below): the job says so and exits 0 without a shot.
WHAT IT DOES. The second campaign level is a30 ('Halo', hw.LEVELS[1]); the player spawns there at the crash site with the pistol (owner 11-21; whether the
pistol is in hand at spawn is NOT verifiable from here: the job probes it, see --swap). The first run creates the scene --scene (zoom_a30): fresh to_game
a30, wait until the player has control (screen game, no cutscene, input not disabled, ticks advancing + --control-wait s), pause, scene-save. Every shot
then starts from that same saved core, so BASE and BRANCH see the identical world (task 164 / 167 machinery). Per build and DISPLAY STATE:
  1. the state is set by pokes + telem_apply_req (bug042_pan_job.apply_settings): set_res_sp (0 = 480P stock 4:3, 1 = 480P ANA anamorphic, 2 = 480P WIDE,
     3 = 720P), set_dyn_sp 1 + set_dyn_max / set_dyn_min (dynamic resolution PINNED: min >= max makes the level fixed at max, 33_dyn_res.asm dyn_request:
     index 0 = 720, 3 = 540, 4 = 468; set_dyn_min 5 = 720 makes min > max), set_popts 0 and g_gov_en 0 (no governor / adaptive lever moves anything);
     then g_res_cur (+ g_dyn_H, g_res_W/H/physW/physH, g_ana_ik) are READ BACK: a state not reached is a FAIL, never compared.
  2. CONTROL shot: scene core-load, the HREC route 'idle' (with the SAME weapon-swap Y press as the zoom route when a swap is in use) played to exactly --ticks ticks
     (g_b42_stop_tick), game paused, frames still rendered, shot.
  3. ZOOM shot: core-load again, the route idle / (Y) / R3 (right stick click = zoom) / idle to the same tick, paused, shot; plus a repeat shot of the same frozen
     frame (the frame-noise floor). The display state is checked (g_res_cur, g_dyn_H for the pinned states, governor / popts off) after EVERY core-load and again at the
     shot; a state that is not in force, or a dynamic scale that drifts between the control and the zoom pose, makes the phase 'not measurable'.
  ZOOM DID NOT ENGAGE = two proofs, both needed: (a) zoomed vs control of the SAME build changes >= --engage-thr of the frame, AND (b) the zoomed shot has a scope hole
  (dark overlay connected to the border, scope_geometry not None) that the control does not have (mask share +2 % of the frame at least); (b) because a weapon swap alone
  changes the picture. That state FAILS loudly; 'identical' is never reported from two un-zoomed shots. Engagement is tried in order hrec / press (R3 injected live, NOT
  tick-exact: every verdict taken with press is marked ADVISORY) and without / with a weapon swap (Y) on the FIRST state of the first build; the first that engages is
  used for everything (written to method.json). (b) is skipped with --mask-box (then the result says so).
VERDICT is ONLY branch vs base (pre-rework) IN THE SAME STATE (owner 11-21: differences BETWEEN states exist in the current code and are a known
  inconsistency to fix later: they are listed in the INFORMATION table only: scope circle radius in px and mask extent per state and build; never a failure).
  Regions of the zoomed pair (the scope mask = the dark overlay area connected to the frame border, found per build, no guessing a fixed shape; --mask-box
  overrides): INSIDE the scope circle (the zoomed / blurred image: where a convolution change shows), the mask EDGE ring (+-8 px), OUTSIDE the mask, whole
  frame (HUD masked). Per region: the EXACT nonzero pixel count (max over R, G, B of |d| > 0), the max and mean absolute difference (in 1/255 levels) and the 'visible'
  count (> 4/255). 'identical' ONLY when the exact-nonzero count of every region is within the noise of the repeat shot (zoom vs zoom_rep of the SAME build, same region;
  measured at the highest zoom level and used for all levels); otherwise 'differs (subtle)' (nonzero beyond the noise, visible count within the noise: e.g. a 1-3 level
  convolution change) or 'differs (visible)', each with the numbers. No repeat shot = noise floor 0, said in the result.
DYNAMIC RESOLUTION: compared only when BOTH builds report the SAME internal scale (g_dyn_H) at the shot, recorded in the result; a state whose scale cannot be
  read or pinned is 'not measurable: reason'. dyn720 (full scale, scope path no-op) and dyn468 (reduced scale, scaled path kx = ky = 1.538) are the defaults.
TEXTURE FILTER (AA page, option set_texf_sp: 0 DEFAULT, 1 ANISO 2X, 2 ANISO 4X; trilinear is applied inside both aniso settings, there is no separate
  trilinear entry in this build): one frozen shot per setting on --tex-scene (default: the same scene), base vs branch, plus: set_texfilt (the effective
  byte the hook reads) must equal the setting, and each setting must change the pixels of the build vs its own DEFAULT (else FAIL 'no pixel effect'); ground
  sharpness (mean gradient of the lower-left box) is reported. NOT MEASURABLE from a job: the NV2A filter words themselves (the override exists only inside
  the stock flush and is restored after it; the push buffer is not readable): gap (task 206 gap list).
OUTPUT telemetry/scope_zoom/<tag>_<time>/: job.json, method.json, base/<state>/ + branch/<state>/ (result.json, shots/), compare.json, summary.txt,
  panels/<state>_zoom.png (base | branch | diff x4: LOOK AT THESE), panels/<state>_mask.png (mask regions tinted), panels/tex_<n>.png.
EXIT 0 = ran OK, nothing flagged; 1 = flags (differs, zoom not engaged, state not reached, unmatched control, deferred); 2 = setup / usage error;
  3 = console down (power-cycle + console-up, then --resume). Every poke is restored in a finally (also when the console goes down), the lease release
  hands the virtual pad back."""
import argparse, json, os, shutil, struct, sys, time, types

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in ('tools', os.path.join('tools', 'aa_eval'), os.path.join('tools', 'measure')): sys.path.insert(0, os.path.join(MOD, _p))

ROLES = ('base', 'branch')
BTN_R3, ANA_Y = 0x80, 3                                   # XINPUT_GAMEPAD_RIGHT_THUMB; the Y button is analog[3] (hw.py press: A B X Y BLACK WHITE LT RT)
THR_PX, GROW, DARK = 4.0 / 255, 8, 0.06                  # THR_PX = the 'visible' figure (4/255); the engage test and the 'visible' count use it, the verdict also counts EXACT nonzero
EXACT_EPS = 1e-6                                          # |d| > EXACT_EPS = exactly nonzero (8-bit captures: the smallest real step is 1/255 = 0.0039)
SCOPE_GAIN = 0.02                                         # the zoomed shot's scope mask must exceed the control's by this share of the frame (console guess, like --engage-thr)
PHASE_CUTOFF = 600                                        # s: no phase is STARTED later than budget - this (the restore + release need the rest)
EST_LOAD_MIN = (1.4, 1.6, 1.8)                            # min per pose (core-load + state + route + shot): calibrated on the review's 65-80 min for 36 poses + 2 deploys
EST_DEPLOY_MIN, EST_SCENE_MIN = 7.0, 3.0                  # a build deploy (ensure_build); creating the scene on the first run
# display states: pokes (u8 settings), the g_res_cur it must reach, whether the zoom code's scaled path runs (kx / ky != 1), dyn H it must report
STATES = {
    '720p': dict(label='16:9 720p', pokes={'set_res_sp': 3, 'set_dyn_sp': 0}, cur=3, path='noop'),
    '43': dict(label='4:3 (480P stock 640x480)', pokes={'set_res_sp': 0, 'set_dyn_sp': 0}, cur=0, path='noop'),
    'ana': dict(label='anamorphic 16:9 (480P ANA)', pokes={'set_res_sp': 1, 'set_dyn_sp': 0}, cur=1, path='scaled'),
    'wide': dict(label='480P WIDE (854x480 hybrid)', pokes={'set_res_sp': 2, 'set_dyn_sp': 0}, cur=2, path='noop'),
    'dyn720': dict(label='dynamic resolution pinned at 720 (full scale)', pokes={'set_res_sp': 3, 'set_dyn_sp': 1, 'set_dyn_max': 0, 'set_dyn_min': 5}, cur=6, path='noop', dyn_h=720),
    'dyn468': dict(label='dynamic resolution pinned at 468 (reduced scale)', pokes={'set_res_sp': 3, 'set_dyn_sp': 1, 'set_dyn_max': 4, 'set_dyn_min': 5}, cur=6, path='scaled', dyn_h=468),
}
DEFAULT_STATES = '720p,43,ana,dyn468'                     # job line 1; dyn720 (+ the texture filter) = job line 2, see the docstring (BUDGET)
OTHER_STATES = ('dyn720', 'wide')                         # available (--states), not in the default run
FIXED = {'set_popts': 0, 'g_gov_en': 0}                    # no adaptive lever / governor during a shot
NEED = ('telem_apply_req', 'telem_applied', 'g_res_pending', 'g_res_cur', 'g_b42_stop_tick', 'set_res_sp', 'set_dyn_sp', 'set_dyn_max', 'set_dyn_min', 'set_popts', 'g_gov_en')
FACTS = ('g_res_cur', 'g_res_W', 'g_res_H', 'g_res_physW', 'g_res_physH', 'g_ana_ik', 'g_dyn_H')
TEX_SETTINGS = ((0, 'DEFAULT'), (1, 'ANISO 2X'), (2, 'ANISO 4X'))
TEX_NEED = ('set_texf_sp', 'set_texfilt')
METHODS = (('hrec', False), ('hrec', True), ('press', False), ('press', True))      # (zoom input, weapon swap first)
ROUTE_CTRL = 'zj_ctrl.inp'
# weapon -> level (scene map), the spawn weapon, zoom levels (R3 clicks), whether a job can run it. Owner 11-21: pistol = second campaign level (a30),
# sniper rifle = third level (a50), you spawn with it; the sniper has more than one zoom level (each R3 click). Rocket launcher: see ROCKET_REASON.
WEAPONS = {'pistol': dict(map='a30', scene='zoom_a30', levels=1), 'sniper': dict(map='a50', scene='zoom_a50', levels=2), 'rocket': None}
ROCKET_REASON = ('the rocket launcher is not reachable from a job: hw.py / xbox_agent offer peek / poke, buttons and scene core save / load only: no script (hs) or console '
                 'command execution, so object_create / player_add_equipment (re/hs_functions.tsv 0x1EB670 / 0x1ED52C; the latter needs a starting profile of the scenario that '
                 'contains a rocket launcher, none is known) cannot be called; a poke of the unit weapon slot needs a rocket weapon OBJECT that does not exist near the pistol / '
                 'sniper spawn (creating one = engine call); a level with a launcher near its spawn is not known, so no recorded route is solid. OWNER CHECK, or a saved scene '
                 'with the launcher in hand (scene-save by the owner / PM, then --weapon rocket --scene NAME --map MAP)')


def jdump(o, p):
    os.makedirs(os.path.dirname(p) or '.', exist_ok=True)
    with open(p, 'w') as f: json.dump(o, f, indent=1, default=str)


def jload(p):
    with open(p) as f: return json.load(f)


# ------------------------------------------------------------------------------------------------ routes (pure)
def f32(x): return struct.unpack('<f', struct.pack('<f', x))[0]


def hrec_buttons(segments, name='scope_zoom'):
    """an HREC input recording like sweep_console.hrec but with buttons: segments [{ticks, buttons (digital mask), y (Y held), lx, ly, rx, ry}]"""
    smp, t = [], 0
    for s in segments:
        ana = bytearray(8)
        if s.get('y'): ana[ANA_Y] = 255
        pad = struct.pack('<H8s4h', int(s.get('buttons', 0)), bytes(ana), int(s.get('lx', 0)), int(s.get('ly', 0)), int(s.get('rx', 0)), int(s.get('ry', 0)))
        for _ in range(int(s['ticks'])): smp.append(struct.pack('<IH', t, 0) + pad); t += 1
    return struct.pack('<6I32s2I', 0x43455248, 1, len(smp), 24, 0, 0, name.encode()[:31], 0, 0) + b''.join(smp)


def routes_levels(ticks, swap, levels=1):
    """(control route, [route to zoom level 1 .. levels], stop tick). Click j (R3, 6 ticks) at base + 30 j, base = 5 (51 after a weapon swap: Y 6 ticks at 5);
    every route is played to the SAME stop tick (all shots are the same game tick: only the zoom level differs) + 30 ticks of slack"""
    pre = [{'ticks': 5}] if not swap else [{'ticks': 5}, {'ticks': 6, 'y': True}, {'ticks': 40}]
    base = sum(s['ticks'] for s in pre)
    stop = max(int(ticks), base + 30 * (levels - 1) + 6 + (30 if swap else 24))
    zs = []
    for k in range(1, levels + 1):
        seg, t = list(pre), base
        for j in range(k):
            seg.append({'ticks': 6, 'buttons': BTN_R3}); t += 6
            if j < k - 1: seg.append({'ticks': 24}); t += 24
        zs.append(hrec_buttons(seg + [{'ticks': stop - t + 30}], 'zj zoom%d' % k))
    # the control has the SAME pre segments (incl. the weapon swap Y press): a swap alone changes the picture and must not look like a zoom
    return hrec_buttons(list(pre) + [{'ticks': stop + 30 - base}], 'zj ctrl'), zs, stop


def routes(ticks, swap):
    """(control route, zoom route of level 1, stop tick)"""
    c, zs, stop = routes_levels(ticks, swap, 1)
    return c, zs[0], stop

def zoom_factors(cur, ik, phys_w, w, phys_h, h, dyn_mode=6):
    """kx, ky exactly as zoom_vsc computes them (float32), and whether the scaled path runs"""
    if cur == dyn_mode and w and h: kx, ky = f32(ik * f32(phys_w / float(w))), f32(phys_h / float(h))
    else: kx, ky = f32(ik), 1.0
    return kx, ky, 'noop' if (kx == 1.0 and ky == 1.0) else 'scaled'


# ------------------------------------------------------------------------------------------------ console part
def setting_bytes(rig, d): return {k: v for k, v in d.items() if rig.has(k)}


def read_facts(rig):
    f = {}
    for s in FACTS:
        if not rig.has(s): f[s] = None; continue
        v = rig.u32(s)
        f[s] = struct.unpack('<f', struct.pack('<I', v))[0] if s == 'g_ana_ik' else v
    if f['g_res_cur'] is not None and f['g_ana_ik'] is not None:
        f['kx'], f['ky'], f['path'] = zoom_factors(f['g_res_cur'], f['g_ana_ik'], f['g_res_physW'], f['g_res_W'], f['g_res_physH'], f['g_res_H'])
    return f


def wait_presents(rig, n, timeout=20.0):
    p0 = rig.con.presents(); end = time.monotonic() + timeout
    while rig.con.presents() - p0 < n:
        if time.monotonic() >= end: raise rig.SC.Fail('%d Presents not reached in %.0f s' % (n, timeout))
        time.sleep(0.1)


def orig_read(rig, extra=()):
    o = {}
    for s in list(NEED[5:]) + ['g_popts_last'] + list(extra):
        if rig.has(s): o[s] = rig.u8(s)
    return o


def put8(rig, sym, v): rig.poke(sym, '%02x' % (int(v) & 255))


def pin_problem(name, f):
    """None when the facts match the state; else why the display state / dynamic scale is not what the state needs (-> 'not measurable')"""
    st = STATES[name]
    if f.get('g_res_cur') != st['cur']: return 'g_res_cur %s, wanted %s' % (f.get('g_res_cur'), st['cur'])
    if 'dyn_h' not in st: return None
    if f.get('g_dyn_H') is None: return 'g_dyn_H (the internal scale) cannot be read in this build'
    if f['g_dyn_H'] != st['dyn_h']: return 'dynamic scale not pinned: g_dyn_H %s, wanted %s' % (f['g_dyn_H'], st['dyn_h'])
    return None


def state_in_force(rig, name, f):
    """after a core-load: display state, pinned scale and the fixed pokes (governor / popts off) are still what the state needs"""
    return pin_problem(name, f) is None and all(rig.u8(k) == v for k, v in FIXED.items() if rig.has(k))


def set_state(rig, name, orig, log=print):
    """pokes + apply + read back; returns the facts, raises Fail when g_res_cur / the dynamic scale is not what the state needs"""
    st = STATES[name]; w = dict(FIXED); w.update(st['pokes'])
    for k, v in w.items():
        if rig.has(k): put8(rig, k, v)
    if rig.has('g_popts_last'): put8(rig, 'g_popts_last', 255)
    rig.apply_settings(); wait_presents(rig, 12)
    f = read_facts(rig); f['pokes'] = w
    if f['g_res_cur'] != st['cur']: raise rig.SC.Fail('state %s not reached: g_res_cur %s, wanted %s' % (name, f['g_res_cur'], st['cur']))
    log('   state %s: %s' % (name, ', '.join('%s %s' % (k, f[k]) for k in FACTS if f.get(k) is not None)))
    return f


def restore(rig, orig, extra_syms=(), log=print):
    done = {}
    for sym, v in list(orig.items()):
        if sym == 'g_popts_last': continue
        try: put8(rig, sym, v); done[sym] = v
        except Exception as e: done[sym] = 'FAILED %s' % e; log('restore %s failed: %s' % (sym, e))
    try:
        rig.poke32('g_b42_stop_tick', 0); done['g_b42_stop_tick'] = 0
    except Exception as e: done['g_b42_stop_tick'] = 'FAILED %s' % e
    if 'g_popts_last' in orig:
        try: put8(rig, 'g_popts_last', 255); rig.apply_settings(); put8(rig, 'g_popts_last', orig['g_popts_last']); done['g_popts_last'] = orig['g_popts_last']
        except Exception as e: done['apply_settings'] = 'FAILED %s' % e; log('restore apply failed: %s' % e)
    return done


def wait_control(rig, timeout, extra, log=print):
    """the player has control: in game, no cutscene, input enabled, ticks advancing; then `extra` s more"""
    hw = rig.hw; end = time.time() + timeout; last = None; ok_since = None
    while time.time() < end:
        v = rig.con._call(hw.state, True)
        t = rig.tick()
        good = v.get('screen') == 'game' and v.get('cutscene') is False and v.get('input_disabled') is False and (v.get('game_speed') or 0) > 0 and last is not None and t is not None and t > last
        last = t if t is not None else last
        if good:
            ok_since = ok_since or time.time()
            if time.time() - ok_since >= extra: return {'tick': t, 'waited_s': round(time.time() - (end - timeout), 1)}
        else: ok_since = None
        time.sleep(1.0)
    raise rig.SC.Fail('the player did not get control in %d s (cutscene %s, input_disabled %s)' % (timeout, v.get('cutscene'), v.get('input_disabled')))


def ensure_scene(rig, a, log=print):
    """the saved core of a30 with the player at spawn, with control; created on the first run (or with --make-scene)"""
    hw = rig.hw; ls = rig.con._call(hw.scene_ls)
    have = next((s for s in ls.get('scenes', []) if s['name'] == a.scene and s.get('valid')), None)
    rec = (have or {}).get('record') or {}
    if have and not a.make_scene:
        if rec.get('map') and rec['map'] != a.map: raise rig.SC.Fail('scene %s exists for map %s, not %s (--make-scene to replace)' % (a.scene, rec['map'], a.map))
        log('scene %s: present (%s)' % (a.scene, rec.get('map'))); return {'scene': a.scene, 'created': False}
    # PM 11-22: never create / overwrite a scene that is not this job's own (an owner scene such as vista1 must only ever be LOADED;
    # a truncated D:\ listing can make an existing scene look absent)
    if not a.scene.startswith('zoom_'): raise rig.SC.Fail('scene %s is not listed as present and is not a zoom_* scene: refusing to create / overwrite it' % a.scene)
    log('scene %s: creating (fresh %s %s, wait for control)' % (a.scene, a.map, a.difficulty))
    rig.con._call(hw.to_game, a.map, a.difficulty, fresh=True)
    c = wait_control(rig, a.control_timeout, a.control_wait, log)
    rig.con.pause()
    # PM 11-21: always overwrite: hw.scene_save refuses a NEW name when the D:\ listing is truncated ("cannot be ruled out"); the name is this job's own scene
    r = rig.con._call(hw.scene_save, a.scene, overwrite=True)
    log('scene %s saved (%s)' % (a.scene, r.get('file')))
    return {'scene': a.scene, 'created': True, 'control': c, 'record': r.get('record')}


def shot_to(rig, out_dir, name):
    src = rig.shot()
    if src and os.path.isfile(str(src)):
        dst = os.path.join(out_dir, 'shots', name + (os.path.splitext(src)[1] or '.bmp')); os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst); return os.path.relpath(dst, out_dir)
    return 'failed: %s' % src


def take_pose(rig, a, out_dir, orig, name, kind, method, swap, stop, ctrl_r, zoom_rs, log=print):
    """core-load, (re)assert the display state, play to the exact tick, paused, settled: the frame is ready to shoot. Returns the facts"""
    rig.goto(a.scene, a.sc, a.max_loads)
    f = read_facts(rig)
    if not state_in_force(rig, name, f): f = set_state(rig, name, orig, log)
    if method == 'hrec':
        pf = ROUTE_CTRL if kind == 'ctrl' else 'zj_zoom%d.inp' % kind
        rig.upload(pf, ctrl_r if kind == 'ctrl' else zoom_rs[kind - 1]); rig.freeze_pan(pf, stop)
    else:                                                       # live press: NOT tick-exact (the control uses the same waits and the same swap press)
        rig.con.resume_fast(); time.sleep(0.5)
        if swap: rig.con._call(rig.hw.press, 'Y', 6, 6); time.sleep(1.5)
        for _ in range(0 if kind == 'ctrl' else kind): rig.con._call(rig.hw.press, 'R3', 6, 6); time.sleep(1.0)
        time.sleep(1.5); rig.pause()
    rig.settle_frozen()
    f2 = read_facts(rig)                                        # the facts AT THE SHOT (a pinned scale / state must still hold after the core-load and the route)
    f2['pin_problem'] = pin_problem(name, f) or pin_problem(name, f2)
    return f2


def run_state(rig, a, out_dir, orig, name, method, swap, log=print):
    """control + every zoom level + a repeat of the last level of one build in one state -> result dict. shots: ctrl, zoom (level 1), zoom2 ..., zoom_rep.
    One core-load per shot (control, each zoom level): the repeat shot is the same frozen frame, no load. (The old extra probe load + set_state before the control
    was thrown away by the next core-load: removed, saves 1 of 3 loads per state and build.)"""
    levels = a.levels
    res = {'state': name, 'label': STATES[name]['label'], 'method': method, 'swap': swap, 'levels': levels, 'shots': {}, 'tick_exact': method == 'hrec'}
    ctrl_r, zoom_rs, stop = routes_levels(a.ticks, swap, levels); res['stop_tick'] = stop
    fc = take_pose(rig, a, out_dir, orig, name, 'ctrl', method, swap, stop, ctrl_r, zoom_rs, log)
    res['shots']['ctrl'] = shot_to(rig, out_dir, '%s_ctrl' % name)
    fz, probs = fc, [('ctrl', fc.get('pin_problem'))]
    for k in range(1, levels + 1):
        fz = take_pose(rig, a, out_dir, orig, name, k, method, swap, stop, ctrl_r, zoom_rs, log)
        res['shots'][zk(k)] = shot_to(rig, out_dir, '%s_%s' % (name, zk(k))); probs.append((zk(k), fz.get('pin_problem')))
    wait_presents(rig, 8); res['shots']['zoom_rep'] = shot_to(rig, out_dir, '%s_zoom_rep' % name)
    res['facts'] = {k: fz.get(k) for k in list(FACTS) + ['kx', 'ky', 'path']}
    res['facts_at_shot'] = {'ctrl': {k: fc.get(k) for k in FACTS}, 'zoom': {k: fz.get(k) for k in FACTS}}
    res['pin_problems'] = ['%s pose: %s' % (k, p) for k, p in probs if p]
    drift = {k: (fc.get(k), fz.get(k)) for k in FACTS if fc.get(k) != fz.get(k)}
    if drift: res['pin_problems'].append('internal state differs between the control and the zoom pose: %s' % drift)
    return res


def zk(k): return 'zoom' if k == 1 else 'zoom%d' % k

def scope_share(luma):
    """(mask share, geometry) of the border-connected dark overlay of one frame; (0.0, None) when there is none"""
    m = border_dark(luma)
    geo = scope_geometry(m, m.shape) if m.mean() >= 0.005 else None
    return (float(m.mean()) if geo else 0.0), geo


def engage_eval(cx, zx, thr, use_scope=True):
    """the two engage proofs for zoomed (zx) vs control (cx) of the SAME build (HxWx3 floats): (a) share of changed pixels >= thr, (b) the zoomed frame has a scope hole
    the control has not (mask share higher by SCOPE_GAIN). {'share', 'scope_ctrl', 'scope_zoom', 'scope_ok' (None = not checked), 'engaged'}"""
    import numpy as np, common as C
    d = np.abs(C.luma(cx) - C.luma(zx)); v = ~C.hud_mask(d.shape)
    share = float((d[v] > THR_PX).mean()); out = {'share': share, 'scope_ctrl': None, 'scope_zoom': None, 'scope_ok': None}
    if use_scope:
        sc, _ = scope_share(C.luma(cx)); sz, gz = scope_share(C.luma(zx))
        out.update(scope_ctrl=round(sc, 4), scope_zoom=round(sz, 4), scope_ok=bool(gz is not None and sz - sc >= SCOPE_GAIN))
    out['engaged'] = share >= thr and out['scope_ok'] is not False
    return out


def engaged_in(out_dir, res, thr, use_scope=True):
    """engage_eval of the control / zoom shots of a result; None when a shot is missing / sizes differ / numpy missing"""
    try:
        a, b = (os.path.join(out_dir, res['shots'][k]) for k in ('ctrl', 'zoom'))
        if not (os.path.isfile(a) and os.path.isfile(b)): return None
        import common as C
        x, y = C.load(a), C.load(b)
        if x.shape != y.shape: return None
        return engage_eval(x, y, thr, use_scope)
    except ImportError: return None


def phase_of(a, state): return state if a.weapon == 'pistol' else '%s_%s' % (a.weapon, state)


def state_of(a, ph): return ph if a.weapon == 'pistol' else ph[len(a.weapon) + 1:]


def phase_ok(d):
    try: top = jload(os.path.join(d, 'result.json'))
    except (OSError, ValueError): return None
    return top if top.get('status') in ('ran', 'not_measurable') else None


def phase_names(a):
    """the phases THIS run does, in order: the states (unless --phases tex) then the texture filter (unless off)"""
    return ([] if a.no_states else [phase_of(a, s) for s in a.states]) + ([] if a.no_tex else ['tex'])


def lift_deadline(state_box, rig):
    """the hw.py job deadline (hw.DEADLINE = budget + 900) makes every later hw call refuse: lift it before the restore pokes and the lease release"""
    for h in ((state_box or {}).get('hw'), getattr(rig, 'hw', None)):
        if h is not None and getattr(h, 'DEADLINE', None) is not None:
            try: h.DEADLINE = None
            except Exception: pass


def run_build(role, build, a, out_dir, make_rig, log=print, deadline=None, state_box=None, deploy=None):
    """every state (+ the texture filter) of one build: {phase: status}; a finished phase is kept (resume). The build is deployed LAZILY (before its first phase that
    really runs: a role whose phases are all kept or deferred costs no deploy). No phase is STARTED after deadline - PHASE_CUTOFF s."""
    st, rig, orig, errs = {}, None, {}, 0
    phases = phase_names(a); cutoff = deadline - PHASE_CUTOFF if deadline else None

    def fail_rest(i, kind, msg):
        for p in phases[i:]:
            d = os.path.join(out_dir, role, p)
            if phase_ok(d): st[p] = 'kept'; continue
            st[p] = kind; jdump({'status': kind, 'error': msg, 'role': role}, os.path.join(d, 'result.json'))
    try:
        for i, ph in enumerate(phases):
            d = os.path.join(out_dir, role, ph)
            if phase_ok(d): st[ph] = 'kept'; log('== %s %s: kept (resume)' % (role, ph)); continue
            if cutoff and time.time() > cutoff: st[ph] = 'deferred'; log('== %s %s: not started (budget: %d s before the deadline), deferred (--resume)' % (role, ph, PHASE_CUTOFF)); continue
            os.makedirs(d, exist_ok=True)
            if rig is None:
                try:
                    if deploy: deploy(role, build)
                except Exception as e:
                    log('deploy %s failed: %s' % (build, e)); fail_rest(i, 'down' if 'down' in str(e).lower() else 'error', 'deploy of %s failed: %s' % (build, e))
                    if state_box is not None: state_box['abort'] = True
                    break
                rig = make_rig(role, build)
                miss = [s for s in NEED if not rig.has(s)]
                if miss: fail_rest(i, 'error', 'build %s has no %s (not a telem build)' % (build, ', '.join(miss))); break
                orig = orig_read(rig, extra=('set_texf_sp',) if rig.has('set_texf_sp') else ())
                if state_box is not None and state_box.get('scene_done') is None:
                    try: state_box['scene_done'] = ensure_scene(rig, a, log); jdump(state_box['scene_done'], os.path.join(out_dir, 'scene.json'))
                    except Exception as e:                       # a summary + rc 2 / 3, never a traceback (review 4)
                        down = isinstance(e, rig.SC.Down); log('scene %s: %s: %s' % (a.scene, 'console down' if down else 'setup failed', e))
                        fail_rest(i, 'down' if down else 'error', 'scene %s: %s' % (a.scene, e))
                        if state_box is not None: state_box['abort'] = True
                        break
            t0 = time.time()
            try:
                if ph == 'tex': res = run_tex(rig, a, d, orig, log)
                else: res = run_one(rig, a, d, out_dir, orig, state_of(a, ph), role, state_box, log)
                res['role'], res['build'], res['seconds'] = role, build, round(time.time() - t0, 1); jdump(res, os.path.join(d, 'result.json'))
                st[ph] = res['status']; errs = 0
            except rig.SC.Down as e:
                st[ph] = 'down'; jdump({'status': 'down', 'error': str(e)}, os.path.join(d, 'result.json')); log('console down: %s' % e); break
            except rig.SC.Fail as e:
                st[ph] = 'error'; jdump({'status': 'error', 'error': str(e), 'role': role}, os.path.join(d, 'result.json')); log('%s %s failed: %s' % (role, ph, e)); errs += 1
                if errs >= 2: break
    finally:
        lift_deadline(state_box, rig)
        if rig is not None and orig:
            try: restore(rig, orig, log=log)
            except Exception as e: log('restore failed: %s' % e)
    for ph in phases: st.setdefault(ph, 'skipped')
    return st


def run_one(rig, a, d, out_dir, orig, name, role, state_box, log):
    chosen = (state_box or {}).get('method')
    cands = [chosen] if chosen else [m for m in METHODS if (a.method in ('auto', m[0])) and (a.swap == 'auto' or (a.swap == 'yes') == m[1])]
    res, ev, use_scope = None, None, not a.mask_box
    for method, swap in cands:
        log('== %s %s (%s%s)' % (role, name, method, ' + weapon swap' if swap else ''))
        res = run_state(rig, a, d, orig, name, method, swap, log); ev = engaged_in(d, res, a.engage_thr, use_scope)
        res['engage'] = ev; res['engaged_share'] = ev['share'] if ev else None
        if chosen or (ev is not None and ev['engaged']): break
        log('   zoom did not engage with %s%s (%s)' % (method, '+swap' if swap else '', ev))
    res['status'] = 'ran'
    if state_box is not None and not chosen and ev is not None and ev['engaged']:
        state_box['method'] = (res['method'], res['swap']); jdump({'method': res['method'], 'swap': res['swap']}, os.path.join(out_dir, 'method.json'))
    if res.get('pin_problems'):
        res['status'] = 'not_measurable'; res['reason'] = '; '.join(res['pin_problems'])
    return res


def run_tex(rig, a, d, orig, log):
    res = {'status': 'ran', 'settings': {}, 'scene': a.tex_scene or a.scene}
    miss = [s for s in TEX_NEED if not rig.has(s)]
    if miss: return {'status': 'not_measurable', 'reason': 'build has no %s' % ', '.join(miss)}
    ctrl_r, _, stop = routes(a.ticks, False); sc = a.sc if not a.tex_scene else {'map': a.map}
    scene = a.tex_scene or a.scene
    for v, label in TEX_SETTINGS:
        log('== tex %s' % label)
        rig.goto(scene, sc, a.max_loads)
        for k, x in dict(FIXED, set_res_sp=3, set_dyn_sp=0).items(): put8(rig, k, x)
        put8(rig, 'set_texf_sp', v)
        if rig.has('g_popts_last'): put8(rig, 'g_popts_last', 255)
        rig.apply_settings(); wait_presents(rig, 12)
        eff = rig.u8('set_texfilt')
        rig.upload(ROUTE_CTRL, ctrl_r); rig.freeze_pan(ROUTE_CTRL, stop); rig.settle_frozen()
        res['settings'][str(v)] = {'label': label, 'effective': eff, 'shot': shot_to(rig, d, 'tex_%d' % v)}
    return res


# ------------------------------------------------------------------------------------------------ analysis (host)
def _dil(m, n=1):
    import numpy as np
    for _ in range(n):
        o = m.copy(); o[1:] |= m[:-1]; o[:-1] |= m[1:]; o[:, 1:] |= m[:, :-1]; o[:, :-1] |= m[:, 1:]; m = o
    return m


def border_dark(luma, dark=DARK, blk=4):
    """the dark overlay area connected to the frame border (4-neighbour, on a blk x blk block grid: a block is dark when all its pixels are) -> bool HxW"""
    import numpy as np
    h, w = luma.shape; H, W = h // blk, w // blk
    g = (luma[:H * blk, :W * blk] < dark).reshape(H, blk, W, blk).all(axis=(1, 3))
    cur = np.zeros_like(g); cur[0] |= g[0]; cur[-1] |= g[-1]; cur[:, 0] |= g[:, 0]; cur[:, -1] |= g[:, -1]
    while True:
        nxt = _dil(cur) & g
        if (nxt == cur).all(): break
        cur = nxt
    m = np.zeros((h, w), bool); m[:H * blk, :W * blk] = np.repeat(np.repeat(cur, blk, 0), blk, 1)
    return m


def scope_geometry(m, valid_shape):
    """the scope circle from the border-connected dark mask m: the hole = everything not in m; radius from its area (r = sqrt(area / pi)), bbox of the hole"""
    import numpy as np
    hole = ~m; n = int(hole.sum()); h, w = m.shape
    if not m.any() or n == 0: return None
    ys, xs = np.nonzero(hole)
    return {'mask_share': round(float(m.mean()), 4), 'hole_px': n, 'radius_px': round(float(np.sqrt(n / np.pi)), 1), 'hole_bbox': [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())],
            'hole_w': int(xs.max() - xs.min() + 1), 'hole_h': int(ys.max() - ys.min() + 1), 'frame': [w, h]}


def regions_from(m, grow=GROW):
    """inside = the scope circle interior (zoomed / blurred image), edge = +-grow px ring on the mask boundary, outside = the mask beyond the ring"""
    ring = _dil(m, grow) & ~(~_dil(~m, grow))                  # dilate(m) minus erode(m) = the ring around the boundary
    return {'inside': ~m & ~ring, 'edge': ring, 'outside': m & ~ring}


def adiff(x, y):
    """per-pixel absolute difference of two HxWx3 captures: the max over R, G, B (so a chroma-only change counts too), floats in [0, 1]"""
    import numpy as np
    return np.abs(x - y).max(axis=2)


def stat(d, valid, sel, thr=THR_PX):
    """the numbers of one region of a difference image d: px, EXACT nonzero count (d > EXACT_EPS), max / mean absolute difference in 1/255 levels, the visible count
    (d > thr = 4/255) and its share, bbox of the nonzero pixels"""
    import numpy as np
    s = sel & valid; n = int(s.sum()); nz = (d > EXACT_EPS) & s; vis = (d > thr) & s
    out = {'px': n, 'nonzero_px': int(nz.sum()), 'max_abs_diff': round(float(d[s].max()) * 255, 3) if n else 0.0, 'mean_abs_diff': round(float(d[s].mean()) * 255, 5) if n else 0.0,
           'visible_px': int(vis.sum())}
    out['visible_frac'] = round(out['visible_px'] / n, 5) if n else None
    ys, xs = np.nonzero(nz)
    out['bbox'] = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())] if len(xs) else None
    return out


RANK = {'identical': 0, 'differs (subtle)': 1, 'differs (visible)': 2}


def region_verdict(s, noise):
    """identical only when the exact-nonzero count is within the repeat-shot noise; visible when the visible count is beyond the noise, else subtle"""
    if s['nonzero_px'] <= noise['nonzero_px']: return 'identical'
    return 'differs (visible)' if s['visible_px'] > noise['visible_px'] else 'differs (subtle)'


def verdict_text(stats, noise):
    """(verdict word, full text) over regions {name: stat}; the worst region decides. noise = {name: {nonzero_px, visible_px}} ('all' is the fallback)"""
    vs = {r: region_verdict(s, noise.get(r) or noise['all']) for r, s in stats.items()}
    worst = max(vs.values(), key=lambda v: RANK[v])
    if worst == 'identical':
        nz = max(s['nonzero_px'] for s in stats.values())
        return worst, 'identical' + (' (exact-nonzero %d px, within the repeat-shot noise of %d px)' % (nz, max(noise.get(r, noise['all'])['nonzero_px'] for r in stats)) if nz else '')
    num = ' | '.join('%s %s: nonzero %d px, max %.2f/255, mean %.4f/255, visible(>4/255) %d px (noise: nonzero %d, visible %d)' % (r, vs[r].replace('differs ', ''), s['nonzero_px'], s['max_abs_diff'], s['mean_abs_diff'],
                     s['visible_px'], (noise.get(r) or noise['all'])['nonzero_px'], (noise.get(r) or noise['all'])['visible_px']) for r, s in stats.items())
    return worst, '%s: %s' % (worst, num)


def box_mask(box, shape):
    import numpy as np
    h, w = shape; m = np.zeros(shape, bool); m[int(box[1] * h):int(box[3] * h), int(box[0] * w):int(box[2] * w)] = True; return m


def write_panel(path, a, b, d, gain=None):
    """base | branch | diff; the diff is amplified so its maximum shows at 80 % (gain 4..255: a 1-3 level change is visible), returns the gain used"""
    import numpy as np, common as C
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if gain is None: gain = float(np.clip(0.8 / max(float(d.max()), 1e-6), 4.0, 255.0))
    gap = np.ones((a.shape[0], 2, 3), np.float32)
    C.save(path, np.concatenate([a, gap, b, gap, np.repeat(np.clip(d * gain, 0, 1)[..., None], 3, axis=2)], axis=1))
    return round(gain, 1)


def write_mask_view(path, img, regs):
    import numpy as np, common as C
    o = img.copy()
    for k, col in (('inside', (0.0, 0.5, 0.0)), ('edge', (0.8, 0.0, 0.0)), ('outside', (0.0, 0.0, 0.6))):
        o[regs[k]] = 0.6 * o[regs[k]] + 0.4 * np.array(col, np.float32)
    os.makedirs(os.path.dirname(path), exist_ok=True); C.save(path, o)


def _load(out_dir, role, ph, kind):
    import common as C
    try: top = jload(os.path.join(out_dir, role, ph, 'result.json'))
    except (OSError, ValueError): return None, None
    p = (top.get('shots') or {}).get(kind) if kind in (top.get('shots') or {}) else None
    f = os.path.join(out_dir, role, ph, p) if p and not str(p).startswith('failed') else None
    return top, (C.load(f) if f and os.path.isfile(f) else None)


def compare_state(out_dir, name, a, flags, ph=None):
    ph = ph or name
    import numpy as np, common as C
    st = {'label': STATES[name]['label'], 'verdict': None}
    tops, im = {}, {}
    for r in ROLES:
        tops[r], im[r] = None, {}
        top, _ = _load(out_dir, r, ph, 'ctrl'); tops[r] = top
        lv = int((top or {}).get('levels') or 1)
        for k in ['ctrl', 'zoom_rep'] + [zk(x) for x in range(1, lv + 1)]: im[r][k] = _load(out_dir, r, ph, k)[1]
    for r in ROLES:
        t = tops[r]
        if not t: st['verdict'] = 'NO RESULT for %s' % r; flags.append('%s: no result for %s' % (ph, r)); return st
        if t.get('status') == 'error': st['verdict'] = 'FAIL: %s %s' % (r, t.get('error')); flags.append('%s %s: %s' % (ph, r, t.get('error'))); return st
        if t.get('status') == 'down': st['verdict'] = 'FAIL: console down (%s)' % r; flags.append('%s %s: console down' % (ph, r)); return st
    st['facts'] = {r: tops[r].get('facts') for r in ROLES}
    nm = [tops[r].get('reason') for r in ROLES if tops[r].get('status') == 'not_measurable']
    if nm: st['verdict'] = 'not measurable: ' + '; '.join(nm); return st
    fb, fr = (tops[r]['facts'] for r in ROLES)
    keys = ('g_res_cur', 'g_res_W', 'g_res_H', 'g_res_physW', 'g_res_physH', 'g_dyn_H', 'g_ana_ik')
    if [fb.get(k) for k in keys] != [fr.get(k) for k in keys]:
        st['verdict'] = 'not measurable: the builds ran at different internal state (%s)' % {k: (fb.get(k), fr.get(k)) for k in keys if fb.get(k) != fr.get(k)}
        flags.append('%s: %s' % (ph, st['verdict'])); return st
    st['scale'] = {k: fb.get(k) for k in keys}; st['zoom_path'] = fb.get('path'); st['kx_ky'] = [fb.get('kx'), fb.get('ky')]
    if fb.get('path') is not None and fb['path'] != STATES[name]['path']:
        flags.append('%s: zoom path %s, expected %s (kx %s ky %s): state not what the job assumes' % (ph, fb['path'], STATES[name]['path'], fb.get('kx'), fb.get('ky')))
    Lv = int(tops['base'].get('levels') or 1); st['levels_n'] = Lv
    need = ['ctrl'] + [zk(k) for k in range(1, Lv + 1)]
    if any(im[r].get(k) is None for r in ROLES for k in need):
        st['verdict'] = 'FAIL: a shot is missing'; flags.append('%s: shot missing' % ph); return st
    if any(im['base'][k].shape != im['branch'][k].shape for k in need):
        st['verdict'] = 'FAIL: shot sizes differ'; flags.append('%s: shot sizes differ' % ph); return st
    h, w = im['base']['ctrl'].shape[:2]; valid = ~C.hud_mask((h, w))
    L = lambda x: C.luma(x)
    st['engaged'] = {}; st['engaged_levels'] = {}; st['engage_proof'] = {}; use_scope = not a.mask_box
    for r in ROLES:
        prev = 'ctrl'; st['engaged_levels'][r] = []
        for k in range(1, Lv + 1):
            if k == 1:                                          # (a) the picture changes AND (b) a scope hole appears that the control (same weapon swap) has not
                ev = engage_eval(im[r]['ctrl'], im[r][zk(1)], a.engage_thr, use_scope); share, ok = ev['share'], ev['engaged']; st['engage_proof'][r] = ev
            else:
                d = np.abs(L(im[r][zk(k)]) - L(im[r][prev])); share = float((d[valid] > THR_PX).mean()); ok = share >= a.engage_thr
            st['engaged_levels'][r].append(round(share, 5))
            if k == 1: st['engaged'][r] = round(share, 5)
            if not ok:
                why = ('changed %.2f %% < %.2f %%' % (100 * share, 100 * a.engage_thr)) if share < a.engage_thr else \
                      ('the picture changed %.2f %% but the zoomed shot has no scope hole the control lacks (scope mask share zoom %s vs control %s, needs +%.0f %%): a weapon swap alone changes the picture' % (100 * share, ev['scope_zoom'], ev['scope_ctrl'], 100 * SCOPE_GAIN))
                st['verdict'] = 'FAIL: ZOOM DID NOT ENGAGE on %s%s (%s vs %s: %s)' % (r, ' at level %d' % k if Lv > 1 else '', zk(k), prev, why)
                flags.append('%s: %s' % (ph, st['verdict'])); return st
            prev = zk(k)
    # one set of masks / regions per level, then the repeat-shot noise per region (measured at the highest level), then the verdicts
    top_k = zk(Lv); full = np.ones((h, w), bool); geos, regss, masks_l = {}, {}, {}
    for k in range(1, Lv + 1):
        masks, geo = {}, {}
        for r in ROLES:
            masks[r] = ~box_mask(a.mask_box, (h, w)) if a.mask_box else border_dark(L(im[r][zk(k)]))
            geo[r] = scope_geometry(masks[r], (h, w)) if masks[r].mean() >= 0.005 else None
        base_m = masks['base'] if geo['base'] else (masks['branch'] if geo['branch'] else None)
        geos[k], masks_l[k] = geo, masks
        regss[k] = regions_from(base_m | masks['branch'] if geo['branch'] else base_m) if base_m is not None else None
    dcn = adiff(im['base']['ctrl'], im['branch']['ctrl']); cs = stat(dcn, valid, full); st['control'] = cs
    st['control_nonzero_px'], st['control_visible_px'] = cs['nonzero_px'], cs['visible_px']
    reps = [r for r in ROLES if im[r]['zoom_rep'] is not None and im[r]['zoom_rep'].shape == im[r][top_k].shape]
    noise = {}
    for name, sel in dict([('all', full)] + list((regss[Lv] or {}).items())).items():
        nz = vis = 0
        for r in reps:
            s = stat(adiff(im[r][top_k], im[r]['zoom_rep']), valid, sel); nz, vis = max(nz, s['nonzero_px']), max(vis, s['visible_px'])
        noise[name] = {'nonzero_px': nz, 'visible_px': vis}
    st['noise'] = noise; st['noise_px'] = noise['all']['visible_px']; st['noise_nonzero_px'] = noise['all']['nonzero_px']
    st['noise_note'] = 'repeat shots of %s (zoom vs zoom_rep, level %d)' % (' + '.join(reps), Lv) if reps else 'NO repeat shot: the noise floor is assumed 0 (an identical verdict then needs exactly 0 nonzero px)'
    if cs['visible_px'] > noise['all']['visible_px'] + a.effect_px // 10:
        flags.append('%s: UNMATCHED CONTROL: un-zoomed base vs branch differ by %d px visible (>4/255), %d px nonzero (noise %d): the zoom comparison is not like for like (ticks / world differ)' % (ph, cs['visible_px'], cs['nonzero_px'], noise['all']['visible_px']))
    st['levels'] = {}; verdicts = []
    for k in range(1, Lv + 1):
        zb, zr = im['base'][zk(k)], im['branch'][zk(k)]; sub = {'scope': geos[k]}
        d = adiff(zb, zr); stats = {'all': stat(d, valid, full)}; sub['all'] = stats['all']; regs = regss[k]
        if regs is not None:
            sub['regions'] = {x: stat(d, valid, sel) for x, sel in regs.items()}; stats.update(sub['regions'])
            write_mask_view(os.path.join(out_dir, 'panels', '%s_mask%s.png' % (ph, '' if k == 1 else k)), zb, regs)
        else: sub['regions'] = None
        sub['panel_gain'] = write_panel(os.path.join(out_dir, 'panels', '%s_%s.png' % (ph, zk(k))), zb, zr, d)
        word, text = verdict_text(stats, noise); sub['verdict_word'], sub['verdict'] = word, text
        if regs is None: text += ' [scope mask not found (no dark overlay area): whole frame only]'; sub['verdict'] = text
        if word != 'identical':
            sub['verdict'] = text + ' | bbox of the nonzero px %s' % (stats['all']['bbox'],)
            flags.append('%s%s: %s' % (ph, ' level %d' % k if Lv > 1 else '', sub['verdict']))
        st['levels'][k] = sub; verdicts.append(sub['verdict'])
        if k == 1: st['scope'], st['all'], st['regions'] = sub['scope'], sub['all'], sub['regions']
    st['verdict_word'] = max((s['verdict_word'] for s in st['levels'].values()), key=lambda v: RANK[v])
    st['verdict'] = verdicts[0] if Lv == 1 else '; '.join('L%d %s' % (k + 1, v) for k, v in enumerate(verdicts))
    adv = [r for r in ROLES if tops[r].get('tick_exact') is False]
    st['tick_exact'] = not adv
    if adv: st['verdict'] += ' [ADVISORY: the zoom input was a live press (method press), NOT tick-exact: base and branch shots may be at different world ticks]'
    return st

def sharp(img, box):
    import numpy as np, common as C
    l = C.luma(img); h, w = l.shape; b = l[int(box[1] * h):int(box[3] * h), int(box[0] * w):int(box[2] * w)]
    return round(float(np.abs(np.diff(b, axis=0)).mean() + np.abs(np.diff(b, axis=1)).mean()), 5)


def compare_tex(out_dir, a, flags):
    import numpy as np, common as C
    t = {'settings': {}, 'verdict': None}; ims = {}; tops = {}
    for r in ROLES:
        try: tops[r] = jload(os.path.join(out_dir, r, 'tex', 'result.json'))
        except (OSError, ValueError): tops[r] = None
    if not all(tops.values()): t['verdict'] = 'NO RESULT'; flags.append('tex: no result for %s' % ', '.join(r for r in ROLES if not tops[r])); return t
    nm = [tops[r]['reason'] for r in ROLES if tops[r].get('status') == 'not_measurable']
    bad = [tops[r].get('error') for r in ROLES if tops[r].get('status') in ('error', 'down')]
    if nm: t['verdict'] = 'not measurable: ' + '; '.join(nm); return t
    if bad: t['verdict'] = 'FAIL: ' + '; '.join(map(str, bad)); flags.append('tex: ' + t['verdict']); return t
    box = a.ground_box
    for v, label in TEX_SETTINGS:
        row = {'label': label}
        for r in ROLES:
            s = tops[r]['settings'].get(str(v)); p = s and os.path.join(out_dir, r, 'tex', s['shot'])
            ims[(r, v)] = C.load(p) if p and os.path.isfile(p) else None
            row[r] = {'set_texfilt_effective': (s or {}).get('effective'), 'ground_sharpness': sharp(ims[(r, v)], box) if ims[(r, v)] is not None else None}
            if s and s.get('effective') != v: flags.append('tex %s %s: set_texfilt reads %s after the setting %d: the option did not reach the module' % (label, r, s.get('effective'), v))
        t['settings'][str(v)] = row
    h, w = (ims[('base', 0)] if ims[('base', 0)] is not None else ims[('branch', 0)]).shape[:2]; valid = ~C.hud_mask((h, w))
    for v, label in TEX_SETTINGS:
        row = t['settings'][str(v)]
        if any(ims[(r, v)] is None for r in ROLES): row['verdict'] = 'FAIL: shot missing'; flags.append('tex %s: shot missing' % label); continue
        for r in ROLES:
            if v and ims[(r, 0)] is not None:
                dd = np.abs(C.luma(ims[(r, v)]) - C.luma(ims[(r, 0)])); n = int((dd[valid] > THR_PX).sum()); row[r]['changed_vs_default_px'] = n
                if n < a.effect_px: flags.append('tex %s %s: NO PIXEL EFFECT vs DEFAULT (%d px < %d): the filter did not reach the hardware or the scene has no eligible ground texture' % (label, r, n, a.effect_px)); row[r]['no_effect'] = True
        d = adiff(ims[('base', v)], ims[('branch', v)]); bb = stat(d, valid, np.ones((h, w), bool)); row['base_vs_branch'] = bb
        # exact: 'identical' only at 0 nonzero px (the texture phase takes no repeat shot, so there is no noise floor to allow for)
        row['verdict'] = 'identical' if bb['nonzero_px'] == 0 else '%s: nonzero %d px, max %.2f/255, mean %.4f/255, visible(>4/255) %d px, bbox %s' % (
            'differs (visible)' if bb['visible_px'] else 'differs (subtle)', bb['nonzero_px'], bb['max_abs_diff'], bb['mean_abs_diff'], bb['visible_px'], bb['bbox'])
        if bb['nonzero_px']: flags.append('tex %s: %s' % (label, row['verdict']))
        write_panel(os.path.join(out_dir, 'panels', 'tex_%d.png' % v), ims[('base', v)], ims[('branch', v)], d)
    t['verdict'] = 'see settings'
    return t


def compare(out_dir, a):
    cmp = {'base': a.base, 'branch': a.branch, 'weapon': a.weapon, 'states': {}, 'flags': [], 'tex': None, 'phases': a.phases, 'not_in_this_run': not_in_run(a)}
    try: import numpy, common   # noqa
    except ImportError as e: cmp['flags'].append('numpy / PIL missing: %s' % e); return cmp
    if not a.no_states:
        for name in a.states: cmp['states'][phase_of(a, name)] = compare_state(out_dir, name, a, cmp['flags'], phase_of(a, name))
    if not a.no_tex: cmp['tex'] = compare_tex(out_dir, a, cmp['flags'])
    return cmp


def not_in_run(a):
    """what this run does NOT cover (said in the PLAN and the summary: coverage is never dropped silently)"""
    out = []
    if not a.no_states:
        left = [s for s in STATES if s not in a.states and (s in OTHER_STATES or s in DEFAULT_STATES.split(','))]
        if left: out.append('states %s (--states)' % ', '.join(left))
    elif a.weapon == 'pistol': out.append('the zoom states (--phases states or all)')
    if a.no_tex and a.weapon == 'pistol': out.append('the texture filter (--phases tex or all)')
    return out


def phase_loads(a, ph):
    """core-load poses of a phase: a state = 1 control + 1 per zoom level; the texture filter = one per setting"""
    return len(TEX_SETTINGS) if ph == 'tex' else 1 + a.levels


def estimate(a, out_dir=None, scene_new=True, fallbacks=False):
    """(plan dict) estimated minutes (low, mid, high) of this run with the finished phases of out_dir kept: per role a deploy only when a phase is pending; the phase start
    times show whether the PHASE_CUTOFF would defer the last phases; 'extra' = the engage fallback tries (3 more state runs on the first state) when hrec alone does not engage"""
    phases = phase_names(a); res = {'roles': {}, 'minutes': [], 'last_start': [], 'kept': {}}
    for i, lm in enumerate(EST_LOAD_MIN):
        t = EST_SCENE_MIN if scene_new else 0.0; last = 0.0; first = True
        for role in ROLES:
            pend = [p for p in phases if not (out_dir and phase_ok(os.path.join(out_dir, role, p)))]
            if i == 0: res['roles'][role] = pend; res['kept'][role] = [p for p in phases if p not in pend]
            if not pend: continue
            t += EST_DEPLOY_MIN
            for p in pend:
                last = t; t += phase_loads(a, p) * lm
                if first and fallbacks and p != 'tex': t += 3 * phase_loads(a, p) * lm
                first = False
        res['minutes'].append(round(t, 1)); res['last_start'].append(round(last, 1))
    return res


def plan_text(a, out_dir=None):
    e = estimate(a, out_dir); budget = a.budget / 60.0; cut = (a.budget - PHASE_CUTOFF) / 60.0
    L = ['PLAN weapon %s, phases %s, levels %d, scene %s (map %s)' % (a.weapon, a.phases, a.levels, a.scene, a.map)]
    for role in ROLES:
        L.append('   %-6s %s: %s%s' % (role, getattr(a, role), ', '.join(e['roles'][role]) or 'nothing to run (all kept)', ('  [kept: %s]' % ', '.join(e['kept'][role])) if e['kept'][role] else ''))
    if not_in_run(a): L.append('   NOT in this run: %s -> queue them as their own job line' % '; '.join(not_in_run(a)))
    lo, mid, hi = e['minutes']; ls = e['last_start'][2]
    loads = sum(phase_loads(a, p) for r in ROLES for p in e['roles'][r]); dep = sum(1 for r in ROLES if e['roles'][r])
    L.append('ESTIMATE %.0f min (%.0f-%.0f): %d deploy x %.0f min + %d core-load poses x %.1f min (%.1f-%.1f) + scene %.0f min if it must be created; +%.0f min if the engage fallbacks (weapon swap / press) are needed; '
             'budget %.0f min, no phase is started after %.0f min (the last one would start at ~%.0f min)' % (mid, lo, hi, dep, EST_DEPLOY_MIN, loads, EST_LOAD_MIN[1], EST_LOAD_MIN[0], EST_LOAD_MIN[2], EST_SCENE_MIN,
             estimate(a, out_dir, fallbacks=True)['minutes'][1] - mid, budget, cut, ls))
    if hi > budget or ls > cut: L.append('WARNING: this run may not fit the budget: expect rc 1 with deferred phases; --resume RUN_DIR continues (only roles with pending phases are deployed)')
    return '\n'.join(L), e


def summary(cmp, status=None):
    L = ['SCOPE ZOOM + TEXTURE FILTER outcome check (task 206 A, weapon %s): BASE (pre-rework) %s vs BRANCH %s; verdict = branch vs base in the SAME state' % (cmp.get('weapon'), cmp['base'], cmp['branch'])]
    L.append('PHASES of this run: %s%s' % (cmp.get('phases'), ('; NOT in this run: ' + '; '.join(cmp['not_in_this_run'])) if cmp.get('not_in_this_run') else ''))
    for r, st in (status or {}).items(): L.append('%s phases: %s' % (r, ', '.join('%s %s' % kv for kv in st.items())))
    for n, s in cmp['states'].items():
        L.append('STATE %s (%s): %s' % (n, s.get('label'), s['verdict']))
        if s.get('scale'): L.append('   internal state (both builds): %s; zoom path %s (kx %s ky %s)' % (s['scale'], s.get('zoom_path'), *(s.get('kx_ky') or (None, None))))
        if s.get('engaged'):
            L.append('   zoom engaged (changed share zoom vs control): %s; scope hole proof %s; control base vs branch: nonzero %s px, visible %s px; repeat-shot noise (whole frame): nonzero %s px, visible %s px (%s)' % (
                s['engaged'], {r: (p or {}).get('scope_ok') for r, p in (s.get('engage_proof') or {}).items()}, s.get('control_nonzero_px'), s.get('control_visible_px'), s.get('noise_nonzero_px'), s.get('noise_px'), s.get('noise_note')))
        if s.get('tick_exact') is False: L.append('   ADVISORY: the zoom input was a live press (not tick-exact): the verdict above is not like for like in ticks')
        for k, sub in (s.get('levels') or {}).items():
            if sub.get('regions'): L.append('   level %s regions of the pair (nonzero px / max / mean abs diff in 1/255 / visible px): ' % k + ' | '.join(
                '%s %d / %.2f / %.4f / %d' % (x, v['nonzero_px'], v['max_abs_diff'], v['mean_abs_diff'], v['visible_px']) for x, v in sub['regions'].items()) + '; diff panel gain x%s' % sub.get('panel_gain'))
    L.append('INFORMATION (not a verdict; differences between states are a known inconsistency, owner 11-21): scope circle per state')
    for n, s in cmp['states'].items():
        for lk, sub in (s.get('levels') or {}).items():
         for r, g in (sub.get('scope') or {}).items():
            L.append('   %-14s L%s %-6s %s' % (n, lk, r, 'radius %s px, hole %sx%s px, mask %s of frame, frame %s' % (g['radius_px'], g['hole_w'], g['hole_h'], g['mask_share'], g['frame']) if g else 'scope mask not found'))
    if not cmp.get('tex'): L.append('TEXTURE FILTER: not run in this job (--phases tex or all)')
    if cmp.get('tex'):
        t = cmp['tex']; L.append('TEXTURE FILTER: %s' % t['verdict'])
        for v, row in t['settings'].items():
            L.append('   %-9s %s | sharpness base %s branch %s | set_texfilt base %s branch %s | vs default px base %s branch %s' % (row['label'], row.get('verdict'), row['base']['ground_sharpness'], row['branch']['ground_sharpness'],
                     row['base']['set_texfilt_effective'], row['branch']['set_texfilt_effective'], row['base'].get('changed_vs_default_px'), row['branch'].get('changed_vs_default_px')))
        L.append('   NOT MEASURABLE: the NV2A filter words (override lives only inside the stock flush; no job can read the push buffer)')
    L.append('FLAGS (%d)%s' % (len(cmp['flags']), ':' if cmp['flags'] else ': none')); L += ['  ' + f for f in cmp['flags']]
    L.append('look at panels/*_zoom.png (base | branch | diff x4) and *_mask.png')
    return '\n'.join(L) + '\n'


def rc_of(status, cmp):
    allst = [v for st in status.values() for v in st.values()]
    if 'down' in allst: return 3
    if 'error' in allst: return 2 if all(v == 'error' for v in allst) else 1
    return 1 if cmp['flags'] or any(v in ('deferred', 'skipped') for v in allst) else 0


# ------------------------------------------------------------------------------------------------ main
def main(argv=None, make_rig=None, hw_mod=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('base', nargs='?'); ap.add_argument('branch', nargs='?'); ap.add_argument('--states', default=DEFAULT_STATES)
    ap.add_argument('--weapon', choices=sorted(WEAPONS), default='pistol', help='pistol (a30, 1 zoom level) | sniper (a50, spawn weapon, --levels 2) | rocket (owner check unless --scene NAME --map MAP holds the launcher)')
    ap.add_argument('--levels', type=int, help='zoom levels to capture (R3 clicks; default 1 pistol / 2 sniper)')
    ap.add_argument('--scene'); ap.add_argument('--map'); ap.add_argument('--difficulty', default='normal')
    ap.add_argument('--make-scene', action='store_true', help='re-create the scene (spawn, wait for control, scene-save overwrite)')
    ap.add_argument('--control-timeout', type=float, default=180.0); ap.add_argument('--control-wait', type=float, default=5.0)
    ap.add_argument('--method', choices=('auto', 'hrec', 'press'), default='auto'); ap.add_argument('--swap', choices=('auto', 'yes', 'no'), default='auto')
    ap.add_argument('--ticks', type=int, default=90); ap.add_argument('--max-loads', type=int, default=32)
    ap.add_argument('--phases', choices=('states', 'tex', 'all'), default='states', help='states = the zoom states only (job line 1, default); tex = the texture filter only; all = both (the time estimate is printed first)')
    ap.add_argument('--no-tex', action='store_true', help='same as --phases states'); ap.add_argument('--tex-scene', help='a saved scene with ground at a grazing angle (default: --scene)')
    ap.add_argument('--ground-box', default='0.05,0.6,0.45,0.95', help='fractions x0,y0,x1,y1 of the ground area for the sharpness number')
    ap.add_argument('--engage-thr', type=float, default=0.02, help='the zoomed shot must differ from the control of the same build in at least this share of the frame (and show a scope hole)')
    ap.add_argument('--effect-px', type=int, default=200); ap.add_argument('--capture-only', action='store_true', help='allow a run where numpy / PIL are missing (fixed --method / --swap; --analyse later)')
    ap.add_argument('--mask-box', help='override the detected scope circle: fractions x0,y0,x1,y1 of the INSIDE (everything else = mask)')
    ap.add_argument('--budget', type=float, default=3300.0); ap.add_argument('--tag'); ap.add_argument('--resume', metavar='RUN_DIR'); ap.add_argument('--analyse', metavar='RUN_DIR')
    a = ap.parse_args(argv)
    run_dir = a.resume or a.analyse
    if run_dir:
        for k, v in jload(os.path.join(run_dir, 'job.json')).items(): setattr(a, k, v)
        out_dir = run_dir
        a.make_scene = False                # a resume must never re-create the scene: the kept phases were shot from the OLD core, the rest would branch from a new one
    else:
        if not (a.base and a.branch): ap.error('BASE_BUILD BRANCH_BUILD (or --resume / --analyse RUN_DIR)')
        out_dir = None
    wd = WEAPONS[a.weapon] or {}
    a.scene = a.scene or wd.get('scene') or ('zoom_%s' % a.weapon); a.map = a.map or wd.get('map'); a.levels = a.levels or wd.get('levels') or 1
    a.no_tex = bool(a.no_tex) or a.phases == 'states' or a.weapon != 'pistol'; a.no_states = a.phases == 'tex'
    if a.no_tex and a.no_states: ap.error('--phases tex needs --weapon pistol (the texture filter runs with the pistol scene only)')
    if not 1 <= a.levels <= 4: ap.error('--levels 1..4')
    a.states = [s.strip() for s in (a.states.split(',') if isinstance(a.states, str) else a.states) if s.strip()]
    bad = [s for s in a.states if s not in STATES]
    if bad: ap.error('unknown state %s (%s)' % (bad, ', '.join(STATES)))
    for k in ('mask_box',):
        v = getattr(a, k)
        if isinstance(v, str): setattr(a, k, tuple(float(x) for x in v.split(',')))
    if isinstance(a.ground_box, str): a.ground_box = tuple(float(x) for x in a.ground_box.split(','))
    if not 30 <= a.ticks <= 3000: ap.error('--ticks 30..3000')
    try: import numpy, common    # noqa
    except ImportError as e:
        # PM 11-21: the PC's Python has no numpy / PIL (no install on the Windows side without the owner). --capture-only shoots without the in-run engage check
        # (one FIXED method: with numpy missing no method can be chosen) and the comparison is written afterwards with --analyse RUN where numpy exists (WSL).
        if not getattr(a, 'capture_only', False): print('setup: numpy / PIL missing (%s); --capture-only --method hrec|press --swap yes|no shoots without analysis' % e); return 2
        if a.method == 'auto' or a.swap == 'auto': print('setup: --capture-only without numpy needs a fixed --method and --swap'); return 2
        print('capture-only: numpy / PIL missing, NO engage check in this run; run --analyse %s afterwards' % (out_dir or 'RUN_DIR'))
    if out_dir is None: out_dir = os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'telemetry', 'scope_zoom', '%s_%s' % (a.tag or '%s_vs_%s' % (a.base, a.branch), time.strftime('%Y%m%d-%H%M%S')))
    os.makedirs(out_dir, exist_ok=True)
    if a.weapon == 'rocket' and not (a.map and a.scene != 'zoom_rocket'):
        print('ROCKET LAUNCHER: owner check (not reachable from a job): %s' % ROCKET_REASON)
        jdump({'weapon': 'rocket', 'status': 'owner_check', 'reason': ROCKET_REASON}, os.path.join(out_dir, 'result.json')); return 0
    keys = ('weapon', 'levels', 'base', 'branch', 'states', 'scene', 'map', 'difficulty', 'make_scene', 'control_timeout', 'control_wait', 'method', 'swap', 'ticks', 'max_loads', 'no_tex', 'phases', 'tex_scene',
            'ground_box', 'engage_thr', 'effect_px', 'mask_box', 'budget', 'tag')
    jdump({k: getattr(a, k) for k in keys}, os.path.join(out_dir, 'job.json'))
    a.sc = {'map': a.map, 'difficulty': a.difficulty, 'deathless': True}
    status = {}
    if not a.analyse:
        print(plan_text(a, out_dir if a.resume else None)[0], flush=True)       # which phases this run does / does not do, and the estimated time
        hw = hw_mod or __import__('hw'); rel = 'mod/telemetry/scope_zoom/%s' % os.path.basename(out_dir)
        if make_rig is None:
            import edgeaa_job as EJ
            def make_rig(role, build): return EJ.JobRig(rel, out_dir, build)
        tok = hw.acquire('pm', task='206 scope zoom check', ttl=7200); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
        os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
        deadline = time.time() + a.budget
        if getattr(hw, 'JOB', False): hw.DEADLINE = min(deadline + 900, hw.JOB_SOFT or 1e18)
        box = {'hw': hw}
        try: box.update(method=tuple(jload(os.path.join(out_dir, 'method.json')).values()) if os.path.isfile(os.path.join(out_dir, 'method.json')) else None, scene_done=None)
        except (OSError, ValueError): box.update(method=None, scene_done=None)
        if box.get('method'): box['method'] = (box['method'][0], bool(box['method'][1]))

        def deploy(role, build): print('ensure_build', role, hw.ensure_build(build), flush=True)       # lazy: only for a role that has a phase to run

        try:
            for role in ROLES:
                status[role] = run_build(role, getattr(a, role), a, out_dir, make_rig, log=lambda s: print(s, flush=True), deadline=deadline, state_box=box, deploy=deploy)
                if 'down' in status[role].values() or box.get('abort'): break
        finally:
            try: hw.DEADLINE = None                 # the job deadline would make the release call refuse
            except Exception: pass
            try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
            except Exception as e: print('release failed', e, flush=True)
    cmp = compare(out_dir, a); jdump(cmp, os.path.join(out_dir, 'compare.json'))
    txt = summary(cmp, status)
    with open(os.path.join(out_dir, 'summary.txt'), 'w') as f: f.write(txt)
    print(txt, end=''); print('out', out_dir)
    return (1 if cmp['flags'] else 0) if (a.analyse or not status) else rc_of(status, cmp)


if __name__ == '__main__':
    sys.exit(main())
