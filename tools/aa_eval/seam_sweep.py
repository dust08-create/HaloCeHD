#!/usr/bin/env python3
"""seam_sweep.py - task 073: automated SEAM tuning sweeps on the console, scored like for like, ranked with a noise-aware margin, and a
short list + screenshot grids for the owner (who then compares against a test build; playtests decide).

  python3 tools/aa_eval/seam_sweep.py plan     MATRIX.json                       configs and items, nothing sent
  python3 tools/aa_eval/seam_sweep.py estimate MATRIX.json [--out DIR]           console time up front (measured medians of DIR if any)
  python3 tools/aa_eval/seam_sweep.py run      MATRIX.json [--out DIR] [--fake] [--budget S] [--retry-locked]
  python3 tools/aa_eval/seam_sweep.py score    DIR                               offline: every capture -> DIR/results/scores.json
  python3 tools/aa_eval/seam_sweep.py report   DIR                               offline: ranking, shortlist, results.csv, HTML grids
  python3 tools/aa_eval/seam_sweep.py status   DIR                               progress, locks, errors, loads since launch
  python3 tools/aa_eval/seam_sweep.py revalidate DIR                             offline: re-score, then per scene / stage VALID or WHY NOT (which check,
                                                                                 which epoch / items) and the items to re-run (exit 0 all valid, 6 not);
                                                                                 run ... --redo 'beach|static|*' forgets those items so they run again

run (PC VM, cwd mod/, HW_OWNER / HW_TOKEN of a held lease; a telem build with task 073's symbols) is RESUMABLE: every finished item is
recorded in DIR/state.json and never repeated. Exit codes: 0 done; 2 budget used (run again); 3 CONSOLE DOWN (BUG-040: the item that was
running is recorded as LOCK and skipped next time; the owner power-cycles, the PM runs `hw.py --owner pm console-up --note ...
--confirm-owner-reset`, then the same command again); 4 relaunch needed (the load budget per launch is used and the matrix has
"relaunch": false); 5 INCOMPLETE (a block's refs / move / upload item is locked, failed or skipped: the block cannot run; the message names it); 1 too many consecutive item failures. --fake runs the whole pipeline against sweep_console.FakeConsole (no hardware).
Default DIR: mod/telemetry/seam_sweep/<matrix name> (relative to the project root, where the agent writes fetched files).

MATRIX (JSON; tools/aa_eval/examples/seam_sweep_matrix.json):
  name, build (the telem tag the console must run; checked), scenes_file, scenes [names], base {knob: value} (written before every
  config: base alone = ref_full, the SEAM-full reference), mode "grid" | "ofat" | "lean" (OFAT; live debug masks only by default) over factors {knob: [values]}, configs [{name, knobs}]
  (explicit extras), measure {static, crawl, live (bools), repeats (live takes per config), anchor_every (a ref_full take after every
  N takes: drift and noise)}, canary {knob: value} (default seam.drop = 1 frame in 8, every source), limits {max_loads_per_launch (32),
  relaunch (true), max_hours}, weights {static, crawl, temporal}, scene_overrides {key: value} (over every scene's entry).
  Knobs: "seam.<poke>" (the telem word seam_<poke>, float bits for hw.py SM_FLOATS names: e.g. seam.lodl, seam.mbud, seam.ctr (068
  builds), seam.hoff) or "poke.<symbol>": "hex". A config whose symbols the build lacks is recorded as unsupported and skipped.
References added to every sweep: ref_full (base), ref_off (base + seam.src 0: no lines), canary_drop (base + the canary).

Per scene, one initial scene load and three blocks, each on the console paused between steps:
  static  one paused frame: 4X SS screenshot (the reference), no-AA screenshot + no-AA still (the pipeline check: the hook capture must
          equal the front buffer outside the HUD), then every config's still (a 2-frame burst of the crop: ~15 s instead of a ~50 s
          screenshot). -> score.py (FLIP in E vs SS, B damage; canaries).
  crawl   stop-motion step pan: per step look (resume / vpad look / pause), 4X SS + no-AA + every config on that SAME paused frame.
          -> crawl.py (motion; canaries).
  live    save one private core per scene/epoch; reload it before EVERY take and wait for a fresh pong on the expected map plus 60 Presents
          while paused. Loads obey max_loads_per_launch (BUG-040); relaunches retain the same saved core and epoch. Then the scene's path
          (camera turning + strafing) is played tick-exact by the console (HREC upload + `play`, port 0) from the paused start,
          a K-frame burst triggered at a fixed path tick, then paused. Takes are interleaved (ref_full anchors), repeated. -> temporal.py
          (pops / ghost lines, paired by game tick against ref_full, normalised by the forced-drop canary; noise floor = ref_full's repeats),
          burstscore crawl / flick (diagnostic), the cost ring (CPU x 1.91 stock / GPU: mean, p95, max; CHECK-off takes only) and counter rates.
Task 099 (calib2 / calib3 were invalid for structural reasons, not noise):
  - captures: pre-099 consoles skipped seam_post while a burst captured, so every still / crawl / live frame was no-AA. Checks now gate
    every stage: static / crawl seam_visible (ref_full vs ref_off stills of one paused frame differ), live seam_in_burst (seam_st sk_busy).
  - sticks: Halo's dead zone is 9000 (|v| <= 9000 does nothing). load_matrix refuses such a crawl look / path; a crawl step that leaves
    yaw and pitch unchanged fails; crawl camera_moved (warp shift >= 0.1 px) and live camera_moved (burst yaw / pitch) gate the stages.
  - timing: the take resumes with one game_speed write (hw.resume verified for up to 6 s: bursts landed at path tick 147-205, not 60) and
    sends the trigger early by the learned latency (state.json trigger_lat, median of the last 9); take.json info records sent_at and
    the burst's real burst_tick0 / burst_tick1.
  - determinism: the core reload restores game time (t0 identical in all 18 calib3 takes), but frames at one tick still differ by render
    phase (0.0005-0.025 mean |d|), so live pairing is STRICT (same tick only; a take with < 50% same-tick frames is unpaired: excluded,
    re-run) and, with measure.live_mask, each take is repeated in SEAM's debug-mask mode (seam_dbg 1): temporal.mask_metrics counts
    1-2 frame line VANISH (pop) / APPEAR (ghost) pixels of the line set, which the scene does not enter (ref_off = 0). That is then the
    live metric and validity; costs / counters come from the normal takes, whose appearance metric stays as a diagnostic.
Resume rules (task 088): a block's refs / move / upload item that was LOCKED is retried (skipping it blocked the whole block for good); an item
given up in an earlier invocation gets its tries again; an unfinished static / crawl block restarts whole in a fresh epoch (eNN dirs); each live take
records its epoch and is paired with the ref_full takes of ITS epoch, over the frames inside the path window; the run exits 5 (not 0) while a block
cannot run. `report` / `revalidate` say WHY a stage is invalid (check, epoch, items) and which items to re-run.
Traffic (BUG-040 locks cluster around heavy command traffic): sweep_console paces EVERY console command (limits.cmd_gap_s, default 0 s: M/W are request/reply)
and sleeps limits.item_gap_s (0.2 s) between items; no polling loops; counters in batched whole-struct reads before / after a take, the cost
accumulated console-side and read once; no `seam status`. Commands per item are recorded (state.json done[key].cmds, traffic per kind,
log.jsonl) and with every LOCK (cmds in the item, in the invocation, the last 10 items) so locks can be correlated with traffic. A
scene with limits.max_locks_per_scene (2) locks is skipped. A run started while the console is still latched exits 3 at once, recording nothing.
Crops: the still / burst crop sits in a 1280x720 canvas for scoring (outside = invalid), so score.py / crawl.py run unchanged with the true
camera model and HUD boxes.
Task 113: measure.missed_edges captures each static/crawl config again in seam_dbg 1 (line_mask subfolder). Coverage counts the
undilated reference edge set with no debug line within 1 px, plus regions, top component boxes and red overlays in results/html.
canary_missed (seam.drop 0xF101, all lines always dropped) must miss more pixels than ref_full; missing masks fail the stage via
the existing validity/revalidate machinery. Crawl totals are pixel-observations across steps, before camera warping. The metric
is reported separately from Q. Old sweeps need --redo 'SCENE|static|*' / 'SCENE|crawl|*' after enabling it; appearance alone cannot
recover a faint line set. Debug magenta has no edge-class labels."""
import argparse, csv, glob, hashlib, itertools, json, math, os, random, re, shutil, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sweep_console as SC

CANARY_DROP = 8 | 1 << 8 | 15 << 12          # seam_drop: period 8 frames, 1 dropped, every source (src/seam.c task 073)
TIMES = {'goto': 160, 'restore': 20, 'relaunch': 150, 'upload': 12, 'mode': 6, 'shot': 50, 'shot_ss4': 105, 'knobs': 0, 'settle': 3, 'look': 30,
         'still_base': 5, 'take_base': 32, 'counters': 3, 'kbs': 140.0, 'file_s': 0.8, 'rpc_s': 0.25}
# BUG-040's D3D ownership faults were fixed by 079. Keep a finite, overridable
# batch limit; the old 2-4-load correlation is no longer a reason to restart each take.
DEFAULT_LIMITS = {'max_loads_per_launch': SC.DEFAULT_MAX_LOADS, 'relaunch': True, 'max_hours': 0, 'max_fail_run': 3, 'cmd_gap_s': 0.0, 'item_gap_s': 0.2,
                  'max_locks_per_scene': 2}
WEIGHTS = {'static': 0.5, 'crawl': 0.5, 'temporal': 0.5}


# ====================================================================================================================== matrix
def jload(p, d=None):
    try:
        with open(p) as f: return json.load(f)
    except (OSError, ValueError): return d


def jsave(p, o):
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True); t = p + '.tmp'
    with open(t, 'w') as f: json.dump(o, f, indent=1, default=str)
    os.replace(t, p)


def cfg_id(knobs):
    return 'c' + hashlib.sha1(json.dumps(sorted(knobs.items()), default=str).encode()).hexdigest()[:8]


def knob_label(k, v):
    return '%s=%s' % (k.split('.', 1)[-1], v)


def expand(m):
    """the matrix -> [{id, name, knobs (base with the overrides), over, role}] (references first; duplicates merged). Every knob a config
    touches must have its default in base (knob writes persist on the console: a config that does not set a knob would inherit the last
    one's). "?seam.X" in base = optional: written only when the build has the symbol (e.g. 068's seam_ctr)."""
    base = dict(m.get('base') or {})
    base.setdefault('seam.src', 15); base.setdefault('seam.drop', 0)
    plain = {k.lstrip('?') for k in base}
    out, seen = [], set()
    def add(name, knobs, role, ident=None):
        miss = [k for k in knobs if k not in plain]
        if miss: raise SystemExit('config %r sets %s: give each a default in "base" (knob writes persist between configs)' % (name, miss))
        full = dict(base)
        for k, v in knobs.items(): full.pop('?' + k, None); full[k] = v
        i = ident or {'ref_full': 'ref_full', 'ref_off': 'ref_off'}.get(role) or ('canary_drop' if role == 'canary' and not out[2:] else cfg_id(full))
        key = json.dumps(sorted(full.items()), default=str)
        if key in seen and ident is None: return
        seen.add(key); out.append({'id': i, 'name': name, 'knobs': full, 'over': knobs, 'role': role})
    add('SEAM full (base)', {}, 'ref_full')
    add('SEAM off (src 0)', {'seam.src': 0}, 'ref_off')
    add('canary: forced drops', m.get('canary') or {'seam.drop': CANARY_DROP}, 'canary')
    if m.get('measure', {}).get('missed_edges'):
        # Period 1, one dropped frame, all source bits: persistent coverage canary.
        # Keep the intermittent canary_drop for the independent live-pop gate.
        add('canary: missing lines', {'seam.drop': 0xF101}, 'canary', 'canary_missed')
    fac = m.get('factors') or {}
    if fac:
        keys = sorted(fac)
        if m.get('mode', 'ofat') == 'grid':
            for vals in itertools.product(*[fac[k] for k in keys]):
                kn = dict(zip(keys, vals)); add(', '.join(knob_label(k, v) for k, v in kn.items()), kn, 'config')
        else:
            for k in keys:
                for v in fac[k]: add(knob_label(k, v), {k: v}, 'config')
    for c in m.get('configs') or []: add(c.get('name') or cfg_id(c['knobs']), c['knobs'], c.get('role', 'config'))
    return out


def load_matrix(path):
    m = jload(path)
    if not m: raise SystemExit('matrix %s: not JSON' % path)
    m.setdefault('name', os.path.splitext(os.path.basename(path))[0])
    sf = m.get('scenes_file') or os.path.join(HERE, 'examples', 'seam_sweep_scenes.json')
    if not os.path.isabs(sf) and not os.path.exists(sf): sf = os.path.join(os.path.dirname(os.path.abspath(path)), os.path.basename(sf))
    S = jload(sf)
    if not S: raise SystemExit('scenes file %s missing' % sf)
    m['_scenes'] = S
    defaults = {'static': True, 'crawl': True, 'live': True, 'repeats': 2, 'anchor_every': 4}
    if m.get('mode') == 'lean': defaults.update(crawl=False, live_mask=True, mask_only=True)
    m['measure'] = dict(defaults, **(m.get('measure') or {}))
    if m['measure'].get('mask_only') and not m['measure'].get('live_mask'):
        raise SystemExit('mask_only requires live_mask (pop detection)')
    m['limits'] = dict(DEFAULT_LIMITS, **(m.get('limits') or {}))
    if not isinstance(m['limits']['max_loads_per_launch'], int) or m['limits']['max_loads_per_launch'] < 2:
        raise SystemExit('max_loads_per_launch must be an integer >= 2 (map + core after relaunch)')
    for s in m.get('scenes') or []:
        if s not in S['scenes']: raise SystemExit('scene %s not in %s' % (s, sf))
    bad = stick_problems(m)
    if bad: raise SystemExit('matrix %s: stick values inside Halo\'s dead zone (|v| <= %d does nothing: the camera never moves; HW pan curve '
                             '9300 0.28, 9800 0.76, 10200 1.1 px / frame): %s' % (path, SC.DEADZONE, '; '.join(bad)))
    return m


def stick_problems(m):
    """task 099: every crawl look / path stick of the matrix's scenes that is non-zero but inside the dead zone (it moves nothing)"""
    out = []
    for sn in m.get('scenes') or []:
        sc = scene_cfg(m, sn)
        lk = (sc.get('crawl') or {}).get('look')
        if lk and m['measure'].get('crawl') and (sc.get('crawl') or {}).get('steps'):
            out += ['%s crawl.look %s %d' % (sn, ax, v) for _, ax, v in SC.dead_sticks([{'rx': lk[0], 'ry': lk[1]}])]
        if m['measure'].get('live'):
            out += ['%s path %s segment %d %s %d' % (sn, sc['path'], i, ax, v) for i, ax, v in SC.dead_sticks(sc['path_def']['segments'])]
    return out


def scene_cfg(m, name):
    """defaults <- the scene's own entry <- the matrix's scene_overrides (e.g. {"crawl": {"steps": 3}}: one value for every scene)"""
    S = m['_scenes']; d = json.loads(json.dumps(S.get('defaults') or {}))
    for src in (S['scenes'][name], m.get('scene_overrides') or {}):
        for k, v in src.items():
            if isinstance(v, dict) and isinstance(d.get(k), dict): d[k].update(v)
            else: d[k] = v
    d['path_def'] = S['paths'][d['path']]
    return d


# ====================================================================================================================== plan
def plan(m):
    """the ordered items: (key, kind, scene, payload). Blocks: per scene goto, static, crawl, live (interleaved takes)"""
    cfgs = expand(m); meas = m['measure']; items = []
    for sn in m['scenes']:
        sc = scene_cfg(m, sn)
        items.append(('%s|goto' % sn, 'goto', sn, {}))
        if meas['static']:
            items.append(('%s|static|refs' % sn, 'static_refs', sn, {}))
            for c in cfgs: items.append(('%s|static|%s' % (sn, c['id']), 'static', sn, {'cfg': c['id']}))
        if meas['crawl'] and sc.get('crawl', {}).get('steps', 0):
            for k in range(1, int(sc['crawl']['steps']) + 1):
                items.append(('%s|crawl|step%02d|move' % (sn, k), 'crawl_move', sn, {'step': k}))
                items.append(('%s|crawl|step%02d|refs' % (sn, k), 'crawl_refs', sn, {'step': k}))
                for c in cfgs: items.append(('%s|crawl|step%02d|%s' % (sn, k, c['id']), 'crawl', sn, {'step': k, 'cfg': c['id']}))
            items.append(('%s|crawl|back' % sn, 'crawl_back', sn, {}))
        if meas['live']:
            items.append(('%s|live|upload' % sn, 'upload', sn, {}))
            rnd = random.Random('%s|%s' % (m['name'], sn)); n = 0
            for r in range(int(meas['repeats'])):
                order = [c['id'] for c in cfgs if c['role'] != 'ref_full' and c['id'] != 'canary_missed']; rnd.shuffle(order)
                seq = ['ref_full']
                for cid in order:
                    seq.append(cid); n += 1
                    if meas['anchor_every'] and n % int(meas['anchor_every']) == 0: seq.append('ref_full')
                for j, cid in enumerate(seq):
                    if not meas.get('mask_only'):
                        items.append(('%s|live|r%d|%02d|%s' % (sn, r, j, cid), 'take', sn, {'cfg': cid, 'rep': r}))
                    if meas.get('live_mask'):                          # task 099: the same take in SEAM's debug-mask mode (the line-set metric)
                        items.append(('%s|live|r%d|%02d|%s|mask' % (sn, r, j, cid), 'take', sn, {'cfg': cid, 'rep': r, 'mask': True}))
    return cfgs, items


def burst_bytes(crop, k):
    w, h = (int(x) for x in re.match(r'(\d+)x(\d+)', crop).groups())
    return k * ((w * h * 4 + 0xFFF) & ~0xFFF), k


def item_seconds(kind, sc, T, m):
    st = sc.get('still') or {}; bu = sc.get('burst') or {}
    still = lambda: T['still_base'] + burst_bytes(st.get('crop', '640x360'), st.get('k', 2))[0] / 1024.0 / T['kbs'] + (st.get('k', 2) + 1) * T['file_s']
    if kind == 'goto': return T['goto']
    if kind == 'static_refs': return T['shot_ss4'] + T['shot'] + 3 * T['mode'] + still()
    if kind in ('static', 'crawl'):
        return (2 if m['measure'].get('missed_edges') else 1) * (T['knobs'] + T['settle'] + still())
    if kind == 'crawl_move': return T['look']
    if kind == 'crawl_refs': return T['shot_ss4'] + 2 * T['mode'] + still()
    if kind == 'crawl_back': return T['look']
    if kind == 'upload': return T['upload']
    if kind == 'take':
        b, k = burst_bytes(bu.get('crop', '448x256'), bu.get('k', 24))
        return T['restore'] + 2 + T['take_base'] + T['knobs'] + T['settle'] + 2 * T['counters'] + SC.path_ticks(sc['path_def']) / 30.0 + b / 1024.0 / T['kbs'] + (k + 1) * T['file_s']
    return 5


def item_cmds(kind, sc, m=None):
    """console commands an item sends (paced: limits.cmd_gap_s each; the estimate counts them, the run records the real numbers)"""
    st = sc.get('still') or {}; bu = sc.get('burst') or {}
    still = 26 + int(st.get('k', 2))                                     # arm, trigger + 1-3 status reads, json get, k gets, rm
    knobs = len(expand(m)[0]['knobs']) + bool(m['measure'].get('live_mask') or m['measure'].get('missed_edges')) if m else 6
    if m and m['measure'].get('missed_edges') and kind in ('static', 'crawl'):
        return 2 * (knobs + 2 + still) + 1
    return {'goto': 40, 'static_refs': 2 * 12 + 2 * 10 + still + 8, 'static': knobs + 2 + still, 'crawl': knobs + 2 + still, 'crawl_refs': 12 + 10 + 8 + still,
            'crawl_move': 25, 'crawl_back': 25, 'upload': 1, 'take': 40 + 3 + 3 + 3 + 14 + int(bu.get('k', 20)) + 3 + 4 + 1}.get(kind, 2)


def timings(out):
    T = dict(TIMES)
    for k, v in (jload(os.path.join(out, 'timings.json'), {}) or {}).items():
        if k in T and v: T[k] = v
    return T


def estimate(m, out=None, done=()):
    cfgs, items = plan(m); T = timings(out) if out else dict(TIMES)
    per = {}; tot = 0.0; left = 0.0
    # Simulate the same map/core accounting as Runner, including the extra map
    # load after a relaunch. Remaining work starts from an unknown map.
    def load_plan(todo):
        loads = used = restarts = 0; map_now = None
        for key, kind, sn, _ in todo:
            if kind not in ('goto', 'take'): continue
            want = scene_cfg(m, sn)['map']; required = 1 if map_now == want else 2
            if used and used + required > m['limits']['max_loads_per_launch']:
                restarts += 1; used = 0; required = 2
            used += required; loads += required; map_now = want
        return loads, restarts
    gap = float(m['limits'].get('cmd_gap_s', 0.0)); cmds = 0
    per_n = {}; breakdown = {}
    measured = jload(os.path.join(out, 'timings.json'), {}) if out else {}
    if out and (jload(os.path.join(out, 'state.json'), {}) or {}).get('fake'): measured = {}
    for key, kind, sn, p in items:
        sc = scene_cfg(m, sn); n = item_cmds(kind, sc, m); cmds += n
        s = ((measured or {}).get(kind) if (measured or {}).get(kind) is not None
             else item_seconds(kind, sc, T, m) + (T['rpc_s'] + gap) * n) + float(m['limits'].get('item_gap_s', 0.2)); tot += s
        per_n[kind] = per_n.get(kind, 0) + 1
        if kind in ('static', 'crawl'):
            b, k = burst_bytes((sc.get('still') or {}).get('crop', '640x360'), (sc.get('still') or {}).get('k', 2))
            breakdown[kind] = dict(capture=T['still_base'], transfer=round(b / 1024.0 / T['kbs'] + (k + 1) * T['file_s'], 2),
                                   settle=T['settle'], gaps=round(gap * n + float(m['limits'].get('item_gap_s', 0.2)), 2), other=round(T['knobs'] + T['rpc_s'] * n, 2))
        per[kind] = per.get(kind, 0.0) + s
        if key not in done: left += s
    loads, restarts = load_plan(items)
    _, left_restarts = load_plan(i for i in items if i[0] not in done)
    # The normal take includes an in-place restore; a restart also needs a map load.
    restart_s = T['relaunch'] + T['goto'] - T['restore']
    tot += restarts * restart_s; left += left_restarts * restart_s
    return {'configs': len(cfgs), 'scenes': len(m['scenes']), 'items': len(items), 'hours': round(tot / 3600.0, 2),
            'hours_left': round(left / 3600.0, 2), 'loads': loads, 'launches': restarts + 1, 'console_commands': cmds,
            'commands_per_min': round(cmds / max(tot / 60.0, 1e-6), 1),
            'per_item_s': {k: round(v / per_n[k], 2) for k, v in per.items()}, 'still_breakdown_s': breakdown,
            'by_kind_h': {k: round(v / 3600.0, 2) for k, v in sorted(per.items(), key=lambda x: -x[1])}, 'timings': T,
            'note': 'Planning assumptions, not HW measurements: in-place restore 20 s; 140 KiB/s transfer; still capture 5 s, settle 3 s, 0.25 s/mailbox command (in addition to transfer). Measured item medians replace defaults with --out. References cold once per position; checked cache hits on resume cost two drift batches and local copies. Live anchors remain repeated for validity.'}


# ====================================================================================================================== run
class Runner:
    def __init__(self, m, out, con, budget=0.0, retry_locked=False):
        self.m, self.out, self.con = m, out, con
        self.cfgs, self.items = plan(m); self.byid = {c['id']: c for c in self.cfgs}
        self.st = jload(os.path.join(out, 'state.json'), {}) or {}
        for k, v in (('done', {}), ('locks', []), ('errors', {}), ('unsupported', {}), ('loads_since_launch', 0), ('epoch', {}), ('scene_now', None)):
            self.st.setdefault(k, v)
        self.budget = budget; self.t0 = time.time(); self.retry_locked = retry_locked
        self.tim = jload(os.path.join(out, 'timings_raw.json'), {}) or {}

    def save(self): jsave(os.path.join(self.out, 'state.json'), self.st)

    def redo(self, patterns):
        """--redo PATTERN (fnmatch on item keys, e.g. 'beach|static|*'): forget those items' done / lock / error records so they run again
        (a block that is not whole restarts together in a fresh epoch). Returns the keys forgotten."""
        import fnmatch
        hit = [k for k, *_ in self.items if any(fnmatch.fnmatchcase(k, p) for p in patterns)]
        for k in hit:
            self.st['done'].pop(k, None); self.st['errors'].pop(k, None)
        # An explicit redo also requests fresh refs; an ordinary resume may reuse checked refs.
        for sn in {k.split('|')[0] for k in hit if '|static|' in k or '|crawl|' in k}:
            shutil.rmtree(self.path(sn, '_references'), ignore_errors=True)
        gone = [l for l in self.st['locks'] if l['key'] in hit]
        if gone: self.st.setdefault('lock_history', []).extend(gone)
        self.st['locks'] = [l for l in self.st['locks'] if l['key'] not in hit]
        self.save(); return hit

    def log(self, rec):
        rec['t'] = time.strftime('%Y-%m-%dT%H:%M:%S')
        with open(os.path.join(self.out, 'log.jsonl'), 'a') as f: f.write(json.dumps(rec, default=str) + '\n')

    def timed(self, kind, s):
        self.tim.setdefault(kind, []).append(round(s, 1)); self.tim[kind] = self.tim[kind][-50:]
        jsave(os.path.join(self.out, 'timings_raw.json'), self.tim)
        med = {}
        for k, v in self.tim.items():
            if v: med[k] = sorted(v)[len(v) // 2]
        jsave(os.path.join(self.out, 'timings.json'), med)

    def path(self, *a): return os.path.join(self.out, *a)
    def rel(self, *a): return self.con.local(*a)

    # ---- the items --------------------------------------------------------------------------------------------------
    def knobs(self, cid, dbg=0):
        c = self.byid[cid]; knobs = dict(c['knobs'])
        if self.m['measure'].get('live_mask') or self.m['measure'].get('missed_edges'):
            if not self.con.has('seam_dbg'): return ['seam_dbg']
            knobs['poke.seam_dbg'] = '%02x000000' % dbg
        miss = self.con.set_knobs(knobs)
        if miss: return miss
        self.con.settle(lines=c['knobs'].get('seam.src') != 0); return []

    def cached_reference(self, sn, position, target, capture):
        """Run-local refs survive epochs only after an exact paused camera/BSP/tick/build check.
        Live ref_full anchors are intentionally never cached: they establish pairing and the noise floor."""
        pose = self.con.reference_pose()
        signature = {'pose': pose, 'scene': scene_cfg(self.m, sn), 'base': self.m.get('base'), 'position': position,
                     'missed_edges': bool(self.m['measure'].get('missed_edges'))}
        cache = self.path(sn, '_references', position); meta = jload(cache + '.json')
        files = lambda d: {os.path.relpath(os.path.join(p, n), d): os.path.getsize(os.path.join(p, n))
                           for p, _, names in os.walk(d) for n in names}
        if meta and meta['signature'] == signature and meta['files'] and files(cache) == meta['files']:
            shutil.copytree(cache, target, dirs_exist_ok=True)
            return {'cached': True, 'reference': cache, 'pose': pose}
        result = capture()
        if result and result.get('unsupported'): return result
        # Check again after mode switches: never publish a reference captured during a camera/tick change.
        if self.con.reference_pose() != pose: raise SC.Fail('reference drift during capture: %s' % position)
        shutil.rmtree(cache, ignore_errors=True); shutil.copytree(target, cache)
        jsave(cache + '.json', {'signature': signature, 'files': files(cache)})
        return dict(result or {}, cached=False, reference=cache, drift=bool(meta))

    def load_budget(self, required=1):
        """A same-map restore costs ONE load, not a map load plus a core load."""
        lim = self.m['limits']
        if self.st['loads_since_launch'] + required > lim['max_loads_per_launch'] and self.st['loads_since_launch'] > 0:
            if not lim.get('relaunch', True): raise Relaunch('load budget per launch used (%d)' % self.st['loads_since_launch'])
            t = time.time(); self.con.relaunch(self.m.get('build') or self.con.build())
            self.st['launch_id'] = self.st.get('launch_id', 0) + 1
            self.st['loads_since_launch'] = 0; self.st['relaunches'] = self.st.get('relaunches', 0) + 1; self.save()
            self.timed('relaunch', time.time() - t)

    def restore_scene(self, name, sc, live=False):
        required = self.con.scene_loads(name, sc)
        launch = self.st.get('launch_id', 0)
        self.load_budget(required)
        if launch != self.st.get('launch_id', 0): required = self.con.scene_loads(name, sc)
        # Failed/unknown requests remain charged; successful loads report their count.
        self.st['loads_since_launch'] += required; self.save()
        info, loads = (self.con.load_scene if live else self.con.goto_scene)(name, sc)
        self.st['loads_since_launch'] += loads - required
        return info

    def do_goto(self, sn, p):
        info = self.restore_scene(sn, scene_cfg(self.m, sn))
        self.st['epoch'][sn] = self.st['epoch'].get(sn, 0) + 1; self.st['scene_now'] = sn
        self.st.setdefault('scene_info', {})[sn] = info; self.st['start_pose'] = info.get('player'); self.save()
        if self.st.get('setup_done') != self.st.get('launch_id', 0):
            self.st['setup'] = self.con.setup(); self.st['setup_done'] = self.st.get('launch_id', 0); self.save()
        self.con.mode('seam')
        return info

    def ep(self, sn): return 'e%d' % self.st['epoch'].get(sn, 0)

    def do_static_refs(self, sn, p):
        d = self.path(sn, self.ep(sn), 'static')
        return self.cached_reference(sn, 'static_refs', d, lambda: self.capture_static_refs(sn, p))

    def capture_static_refs(self, sn, p):
        sc = scene_cfg(self.m, sn); st = sc.get('still') or {}; d = self.path(sn, self.ep(sn), 'static'); os.makedirs(d, exist_ok=True)
        self.con.mode('ss4'); shutil.copy(self.con.shot(sn, 'ss4'), os.path.join(d, 'ss4.png'))
        self.con.mode('noaa'); shutil.copy(self.con.shot(sn, 'noaa_shot'), os.path.join(d, 'noaa_shot.png'))
        self.con.still(self.rel(sn, self.ep(sn), 'static', 'noaa'), st.get('crop', '640x360'), st.get('k', 2))
        self.con.mode('seam')
        return {'dir': d}

    def do_static(self, sn, p):
        if p['cfg'] in ('ref_full', 'ref_off'):
            d = self.path(sn, self.ep(sn), 'static', p['cfg'])
            return self.cached_reference(sn, 'static_' + p['cfg'], d, lambda: self.capture_static(sn, p))
        return self.capture_static(sn, p)

    def capture_static(self, sn, p):
        sc = scene_cfg(self.m, sn); st = sc.get('still') or {}
        miss = self.knobs(p['cfg'])
        if miss: self.st['unsupported'][p['cfg']] = miss; return {'unsupported': miss}
        self.con.still(self.rel(sn, self.ep(sn), 'static', p['cfg']), st.get('crop', '640x360'), st.get('k', 2))
        self.capture_line_mask(sn, 'static', p['cfg'], p['cfg'], st)
        return {}

    def capture_line_mask(self, sn, block, name, cid, st):
        if not self.m['measure'].get('missed_edges'): return
        pose = self.con.reference_pose()
        try:
            miss = self.knobs(cid, 1)
            if miss: raise SC.Fail('missed-edge mask unavailable: %s' % miss)
            self.con.still(self.rel(sn, self.ep(sn), block, name, 'line_mask'), st.get('crop', '640x360'), st.get('k', 2))
        finally:
            self.con.write_raw('seam_dbg', '00000000')
        if self.con.reference_pose() != pose: raise SC.Fail('missed-edge mask pose/tick changed')

    def do_crawl_move(self, sn, p):
        sc = scene_cfg(self.m, sn); rx, ry, fr = sc['crawl']['look']
        before = self.con.player()
        pl = self.con.look(rx, ry, fr)
        if before.get('yaw') is not None and pl.get('yaw') is not None and \
                abs(pl['yaw'] - before['yaw']) < 1e-6 and abs((pl.get('pitch') or 0) - (before.get('pitch') or 0)) < 1e-6:
            # task 099 (calib3: yaw 5.08451 at every step, warp shift 0.0 px): a step that does not move is not a crawl step
            raise SC.Fail('crawl look %s %s %s did not move the camera (yaw %.6f, pitch %.6f unchanged; dead zone %d)'
                          % (rx, ry, fr, pl['yaw'], pl.get('pitch') or 0, SC.DEADZONE))
        f = self.path(sn, self.ep(sn), 'crawl', 'steps.json'); steps = jload(f, []) or []
        if not steps:
            s0 = self.st['scene_info'][sn]['player']; steps.append({'step': 0, 'yaw': s0['yaw'], 'pitch': s0['pitch']})
        steps = [s for s in steps if s['step'] != p['step']] + [{'step': p['step'], 'yaw': pl['yaw'], 'pitch': pl['pitch']}]
        jsave(f, sorted(steps, key=lambda s: s['step']))
        return {'yaw': pl['yaw'], 'pitch': pl['pitch']}

    def do_crawl_refs(self, sn, p):
        # Only this step's files, not other steps/configs, belong to its cache.
        d = self.path(sn, self.ep(sn), 'crawl')
        pos = 'crawl%02d_refs' % p['step']
        scratch = self.path(sn, '_ref_work', pos)
        def capture():
            self.capture_crawl_refs(sn, p)
            shutil.rmtree(scratch, ignore_errors=True); os.makedirs(scratch)
            for name in ('step%02d_ss4_full.png' % p['step'], 'step%02d_noaa' % p['step']):
                src = os.path.join(d, name); dst = os.path.join(scratch, name)
                if os.path.isdir(src): shutil.copytree(src, dst)
                else: shutil.copy2(src, dst)
            return {}
        result = self.cached_reference(sn, pos, scratch, capture)
        shutil.copytree(scratch, d, dirs_exist_ok=True)
        return result

    def capture_crawl_refs(self, sn, p):
        sc = scene_cfg(self.m, sn); st = sc.get('still') or {}; d = self.path(sn, self.ep(sn), 'crawl'); os.makedirs(d, exist_ok=True)
        self.con.mode('ss4'); shutil.copy(self.con.shot(sn, 'crawl%02d_ss4' % p['step']), os.path.join(d, 'step%02d_ss4_full.png' % p['step']))
        self.con.mode('seam'); self.con.seam_lines(False)
        try: self.con.still(self.rel(sn, self.ep(sn), 'crawl', 'step%02d_noaa' % p['step']), st.get('crop', '640x360'), st.get('k', 2))
        finally: self.con.seam_lines(True)
        return {}

    def do_crawl(self, sn, p):
        if p['cfg'] in ('ref_full', 'ref_off'):
            d = self.path(sn, self.ep(sn), 'crawl', 'step%02d_%s' % (p['step'], p['cfg']))
            pos = 'crawl%02d_%s' % (p['step'], p['cfg'])
            return self.cached_reference(sn, pos, d, lambda: self.capture_crawl(sn, p))
        return self.capture_crawl(sn, p)

    def capture_crawl(self, sn, p):
        sc = scene_cfg(self.m, sn); st = sc.get('still') or {}
        miss = self.knobs(p['cfg'])
        if miss: self.st['unsupported'][p['cfg']] = miss; return {'unsupported': miss}
        self.con.still(self.rel(sn, self.ep(sn), 'crawl', 'step%02d_%s' % (p['step'], p['cfg'])), st.get('crop', '640x360'), st.get('k', 2))
        self.capture_line_mask(sn, 'crawl', 'step%02d_%s' % (p['step'], p['cfg']), p['cfg'], st)
        return {}

    def do_crawl_back(self, sn, p):
        sc = scene_cfg(self.m, sn); rx, ry, fr = sc['crawl']['look']; n = int(sc['crawl']['steps'])
        return {'player': self.con.look(-rx, -ry, fr * n)}

    def do_upload(self, sn, p):
        sc = scene_cfg(self.m, sn)
        r = self.con.upload_path(path_file(sn), SC.hrec(sc['path_def']['segments'], 'sweep %s' % sn))
        self.__dict__.setdefault('_uploaded', {})[sn] = True
        return r

    def do_take(self, sn, p):
        sc = scene_cfg(self.m, sn); bu = sc.get('burst') or {}; pd = sc['path_def']; key = p['_key']
        cores = self.__dict__.setdefault('_live_cores', {})
        ep = self.st['epoch'].get(sn)
        if (sn, ep) not in cores:
            # Private name: never overwrite the owner's original benchmark scene.
            name = 'sw_' + hashlib.sha1(('%s|%s|%s' % (os.path.abspath(self.out), sn, ep)).encode()).hexdigest()[:24]
            self.con.pause()
            self.con.save_scene(name)
            cores[sn, ep] = name
        name = cores[sn, ep]
        info = self.restore_scene(name, dict(sc, expect=None), live=True)
        if self.st.get('setup_done') != self.st.get('launch_id', 0):
            self.st['setup'] = self.con.setup(); self.st['setup_done'] = self.st.get('launch_id', 0)
        self.con.mode('seam')
        self.st['start_pose'] = info.get('player'); self.save()
        miss = self.knobs(p['cfg'], 1 if p.get('mask') else 0)
        if miss: self.st['unsupported'][p['cfg']] = miss; return {'unsupported': miss}
        # The config's single settle also supplies the load's 60 Presents. The guard still
        # rejects stale/wrong-map pongs and a stalled renderer before any playback.
        with self.con.meter.phase('settle'): settled = self.con.wait_scene_loaded(info['map'])
        tick = self.con.tick()
        ticks = self.__dict__.setdefault('_live_t0', {})
        if tick is None: raise SC.Fail('live core-load: game tick t0 is unknown')
        expected_tick = ticks.setdefault((sn, ep), tick)
        if tick != expected_tick:
            raise SC.Fail('live core-load: game tick t0 %s differs from saved core tick %s' % (tick, expected_tick))
        if not getattr(self, '_uploaded', {}).get(sn):                     # the path file must be on D: in THIS invocation (the upload item
            self.do_upload(sn, {})                                          # can fail on its goto, or ran before a power cycle)
        a = self.con.counters(); t = time.time()
        rel = self.rel(sn, 'live', key.split('|', 2)[2].replace('|', '_'))
        lead = self.trigger_lead()
        try:
            d, info = self.con.live_run(rel, path_file(sn), SC.path_ticks(pd), int(pd.get('trigger', 60)), int(bu.get('k', 24)), bu.get('crop', '448x256'),
                                        lead=lead)
        finally:
            if p.get('mask'): self.con.write_raw('seam_dbg', '00000000')
        if info.get('burst_tick0') is not None and info.get('sent_at') is not None:   # task 099: learn the trigger's latency (ticks)
            lat = self.st.setdefault('trigger_lat', []); lat.append(round(info['burst_tick0'] - info['sent_at'], 1)); del lat[:-9]
        secs = time.time() - t
        b = self.con.counters()
        pl = self.con.player() if p['cfg'] == 'ref_full' else {}           # (drift check on the anchors only: ~12 peeks)
        take = {'cfg': p['cfg'], 'rep': p['rep'], 'scene': sn, 'info': info, 'cmds': self.con.cmds - p.get('_cmds0', self.con.cmds), 'counters_before': a, 'counters_after': b, 'player_after': pl,
                'start_pose': self.st.get('start_pose'), 'path': sc['path'], 'path_ticks': SC.path_ticks(pd), 'window': pd.get('window'),
                'epoch': self.st['epoch'].get(sn), 'launch_id': self.st.get('launch_id', 0), 'core_scene': name, 'load_settle': settled,
                'mask': bool(p.get('mask'))}
        take['cost_skip_reason'] = cost_skip_reason(take)
        ring = None if take['cost_skip_reason'] else self.con.cost_ring()
        if ring and a.get('fcn') and b.get('fcn'):
            take['cpu_us'] = ring_entries(ring, a['fcn'][0], b['fcn'][0], 0)       # (= temporal.ring_entries; inline: the run path stays numpy-free)
            take['gpu_us'] = ring_entries(ring, a['fcn'][1], b['fcn'][1], 256)
        jsave(os.path.join(d, 'take.json'), take)
        sp = self.st.get('start_pose') or {}
        if sp.get('pos') and pl.get('pos'):                                 # (anchor takes only)
            drift = math.dist(sp['pos'], pl['pos'])
            take['drift'] = drift
            # Every take reloads the saved core, including after path drift/death.
        return {'dir': d, 'trigger_at': info.get('trigger_at'), 'burst_ticks': [info.get('burst_tick0'), info.get('burst_tick1')], 'lead': lead,
                'drift': take.get('drift')}

    def trigger_lead(self):
        """ticks to send the burst trigger early: the median latency (burst's first frame - send) of the last takes, 0..120 (task 099)"""
        lat = sorted(self.st.get('trigger_lat') or [])
        return 0.0 if not lat else max(0.0, min(120.0, float(lat[len(lat) // 2])))

    # ---- the loop ---------------------------------------------------------------------------------------------------
    def run(self):
        con = self.con; done = self.st['done']; locked = {l['key'] for l in self.st['locks']}
        if self.m.get('build') and con.kind == 'hw' and con.build() != self.m['build']:
            raise SystemExit('the console runs %s, the matrix wants %s (hw.py ensure_build %s first)' % (con.build(), self.m['build'], self.m['build']))
        if con.kind == 'hw':                                                # a relaunch / power cycle since the last run: the load count starts again
            pr = con.presents()
            if pr < (self.st.get('last_presents') or 0): self.st['loads_since_launch'] = 0; self.st['launch_id'] = self.st.get('launch_id', 0) + 1
        self.st['setup_done'] = None                                        # setup (stats / governor off ...) once per INVOCATION: the
                                                                            # presents-based launch detection misses a relaunch that ran longer
        if con.latched():                                                   # (still latched: nothing is sent, nothing is recorded as a lock)
            return self.finish(3, 'console still latched DOWN: owner power-cycle, then hw.py --owner pm console-up --note ... --confirm-owner-reset')
        lim = self.m['limits']
        if hasattr(con, 'gap'): con.gap = float(lim.get('cmd_gap_s', 0.0))
        fails = 0; current = None; did = 0
        self.blocked = {}; self.fail_inv = {}
        for k in [k for k, v in done.items() if not v.get('ok')]:           # an item given up in an EARLIER invocation gets its tries again (the cause
            done.pop(k)                                                      # is usually fixed between invocations: upload, a menu, a power cycle)
        nlock = {}
        for l in self.st['locks']: nlock[l['scene']] = nlock.get(l['scene'], 0) + 1
        for key, kind, sn, p in self.items:
            if kind == 'goto' or key in done: continue
            if key in locked and not self.retry_locked and kind not in HEAD_KINDS: continue   # (a locked refs / move / upload item is retried: skipping it
                                                                                           #  would block its whole block for good, 11-12 calib2)
            if p.get('cfg') in self.st['unsupported']: continue
            if nlock.get(sn, 0) >= lim.get('max_locks_per_scene', 2) and not self.retry_locked:
                self.st.setdefault('skipped_scenes', {})[sn] = '%d locks' % nlock[sn]
                if kind in HEAD_KINDS: self.blocked[key] = 'scene skipped: %d locks' % nlock[sn]
                continue
            item_gap = 0.0
            if did and con.kind == 'hw':
                tg = time.monotonic(); time.sleep(float(lim.get('item_gap_s', 0.2))); item_gap = time.monotonic() - tg
            if self.budget and time.time() - self.t0 > self.budget: return self.finish(2, 'budget: %d s used' % (time.time() - self.t0))
            mh = self.m['limits'].get('max_hours') or 0
            if mh and time.time() - self.t0 > mh * 3600: return self.finish(2, 'max_hours %g used' % mh)
            p = dict(p, _key=key, _cmds0=con.cmds); c0 = con.cmds
            try:
                if current != sn or self.st.get('reanchor') == sn:
                    # ONE load per scene and invocation (BUG-040); a reload starts a new epoch: unfinished paused-frame blocks restart
                    t = time.time(); self.do_goto(sn, {}); self.timed('goto', time.time() - t)
                    current = sn; self.st['reanchor'] = None; self.restart_blocks(sn); self.save()
                if not self.block_ready(sn, kind, key):                      # (its frame's references failed: retried next invocation)
                    self.blocked['|'.join(key.split('|')[:3 if kind == 'crawl' else 2])] = 'references of epoch e%s not done (locked / failed / skipped)' % self.st['epoch'].get(sn)
                    continue
                t = time.time()
                c0 = con.cmds; phases0 = dict(con.meter.seconds)
                r = getattr(self, 'do_' + kind)(sn, p)
                dt = time.time() - t; self.timed(kind, dt)
                phases = {k: max(0.0, v - phases0[k]) for k, v in con.meter.seconds.items()}
                phases['other'] = max(0.0, dt - sum(phases.values()))
                phases['gaps'] += item_gap; phases['total'] = dt + item_gap
                phases = {k: round(v, 4) for k, v in phases.items()}
                nc = con.cmds - c0
                done[key] = {'ok': True, 's': round(dt, 1), 'epoch': self.st['epoch'].get(sn), 'cmds': nc, 'timing': phases, 'r': r}
                tr = self.st.setdefault('traffic', {}).setdefault(kind, [0, 0, 0.0]); tr[0] += 1; tr[1] += nc; tr[2] += dt
                self.st['recent'] = (self.st.get('recent') or [])[-9:] + [[key, nc, round(dt, 1)]]
                self.save(); self.log({'key': key, 'ok': True, 's': round(dt, 1), 'cmds': nc}); fails = 0; did += 1
            except SC.Down as e:
                self.st['locks'].append({'key': key, 'scene': sn, 'cfg': p.get('cfg'), 'kind': kind, 'error': str(e)[:300], 't': time.strftime('%Y-%m-%dT%H:%M:%S'),
                                         'loads_since_launch': self.st['loads_since_launch'], 'cmds_in_item': con.cmds - c0,
                                         'cmds_this_invocation': con.cmds, 'minutes_this_invocation': round((time.time() - self.t0) / 60, 1),
                                         'recent_items': self.st.get('recent')})
                self.st['loads_since_launch'] = 0; self.st['launch_id'] = self.st.get('launch_id', 0) + 1
                self.log({'key': key, 'lock': str(e)[:300]}); self.save()
                return self.finish(3, 'CONSOLE DOWN at %s: %s. The item is recorded as LOCK and will be skipped. Owner power-cycles; '
                                      'PM: hw.py --owner pm console-up --note "..." --confirm-owner-reset; then run the same command again.' % (key, str(e)[:200]))
            except Relaunch as e:
                self.save(); return self.finish(4, 'RELAUNCH NEEDED: %s (relaunch the game, then run again)' % e)
            except SC.Fail as e:
                fails += 1; n = self.fail_inv.get(key, 0) + 1; self.fail_inv[key] = n
                self.st['errors'][key] = {'error': str(e)[:300], 'n': self.st['errors'].get(key, {}).get('n', 0) + 1, 'epoch': self.st['epoch'].get(sn)}
                if n >= 2:                                                   # (twice in this invocation: given up until the next one)
                    done[key] = {'ok': False, 'error': str(e)[:300], 'epoch': self.st['epoch'].get(sn)}
                    if kind in HEAD_KINDS: self.blocked[key] = 'failed twice: %s' % str(e)[:120]
                self.log({'key': key, 'fail': str(e)[:300]}); self.save()
                if fails >= self.m['limits']['max_fail_run']: return self.finish(1, '%d consecutive failures (last %s: %s)' % (fails, key, str(e)[:200]))
            if con.kind == 'hw':
                try: self.st['last_presents'] = con.presents()
                except Exception: pass
        try:
            if did: con.restore({})
        except (SC.Fail, SC.Down): pass
        if self.blocked:                                                    # never "all done" while a block head (refs / move / upload) is missing
            return self.finish(5, 'INCOMPLETE: %d block(s) cannot run: %s. Fix the cause, run again (or: seam_sweep.py revalidate DIR).'
                               % (len(self.blocked), '; '.join('%s (%s)' % kv for kv in list(self.blocked.items())[:6])))
        return self.finish(0, 'all items done')

    def blk(self, kind): return 'static' if kind.startswith('static') else 'crawl'

    def restart_blocks(self, sn):
        """a new load = a new frame: unfinished paused-frame blocks of this scene start again (their captures belong to the old frame)"""
        done = self.st['done']
        for b in ('static', 'crawl'):
            keys = [k for k, _, s, _ in self.items if s == sn and (k.startswith('%s|%s|' % (sn, b)))]
            if keys and not all(k in done and done[k].get('ok') for k in keys):
                for k in keys: done.pop(k, None); self.st['errors'].pop(k, None)
        jsave(os.path.join(self.out, 'state.json'), self.st)

    def block_ready(self, sn, kind, key):
        """paused-frame blocks: the refs of THIS epoch must exist before a config capture (a resume never mixes frames)"""
        ep = self.st['epoch'].get(sn); done = self.st['done']
        if kind == 'static':
            r = done.get('%s|static|refs' % sn); return bool(r and r.get('ok') and r.get('epoch') == ep)
        if kind == 'crawl':
            k = int(key.split('|')[2][4:]); r = done.get('%s|crawl|step%02d|refs' % (sn, k)); return bool(r and r.get('ok') and r.get('epoch') == ep)
        return True

    def finish(self, code, msg):
        self.st['last_exit'] = {'code': code, 'msg': msg, 't': time.strftime('%Y-%m-%dT%H:%M:%S')}; self.save()
        self.log({'exit': code, 'msg': msg})
        if code != 3 and self.con.kind == 'hw':                             # leave the console in the SEAM mode, not a reference mode
            try: self.con.mode('seam')
            except Exception as e: self.log({'exit_mode_restore_failed': str(e)[:200]})
        summary = {}
        for key, record in self.st['done'].items():
            if not record.get('ok') or not record.get('timing'): continue
            kind = next((kind for k, kind, _, _ in self.items if k == key), 'other')
            group = summary.setdefault(kind, {'items': 0, 'cmds': 0, 'seconds': {}})
            group['items'] += 1; group['cmds'] += record.get('cmds', 0)
            for name, value in record['timing'].items(): group['seconds'][name] = group['seconds'].get(name, 0.0) + value
        for group in summary.values():
            group['per_item_s'] = {k: round(v / group['items'], 3) for k, v in group.pop('seconds').items()}
            group['cmds_per_item'] = round(group.pop('cmds') / group['items'], 1)
        self.st['time_breakdown'] = summary; self.save()
        print('TIME PER ITEM (seconds; fake runs measure host work only): ' + json.dumps(summary, sort_keys=True), flush=True)
        return code, msg


class Relaunch(Exception): pass


HEAD_KINDS = ('static_refs', 'crawl_move', 'crawl_refs', 'upload')          # items a block cannot run without


def path_file(sn): return ('sw_%s.inp' % re.sub(r'[^A-Za-z0-9_-]', '', sn))[:47]


# ====================================================================================================================== scoring
HUD_720 = None


def canvas(img, x0, y0, fill=0.5):
    """a crop placed at its screen position in a 1280x720 canvas (outside: flat grey, excluded through the HUD boxes)"""
    import numpy as np
    c = np.full((720, 1280, 3), fill, np.float32); h, w = img.shape[:2]; c[y0:y0 + h, x0:x0 + w] = img; return c


def crop_boxes(x0, y0, w, h, hud=True):
    """the 720p 'HUD' boxes that make everything outside the crop invalid, plus the real HUD boxes (common.HUD_720)"""
    import common as C
    b = [(0, 0, 1280, y0), (0, y0 + h, 1280, 720), (0, 0, x0, 720), (x0 + w, 0, 1280, 720)]
    b = [x for x in b if x[2] > x[0] and x[3] > x[1]]
    return b + (list(C.HUD_720) if hud else [])


def ring_entries(words16, n_before, n_after, off=0):
    """the newest min(n_after - n_before, 256) entries of one 256-entry u16 ring (seam_fcr half at `off`) in time order"""
    k = min((n_after - n_before) & 0xFFFFFFFF, 256)
    return [words16[off + ((n_after - k + j) & 255)] for j in range(k)]


def load_still(d):
    """a still folder (burst.json + hNN.raw) -> (frames, (x0, y0, w, h))"""
    import burstscore as BS
    fr, j = BS.load_burst(d); f = j['frames'][0]
    return fr, (int(f.get('x', 0)), int(f.get('y', 0)), j['w'], j['h'])


def score_static(sd, cids, fake=False, missed_edges=False):
    import numpy as np, common as C, score as S
    if not os.path.exists(os.path.join(sd, 'ss4.png')) or not os.path.isdir(os.path.join(sd, 'noaa')): return None
    ss = C.load(os.path.join(sd, 'ss4.png'))
    nf, (x0, y0, w, h) = load_still(os.path.join(sd, 'noaa'))
    full = ss.shape[:2] == (720, 1280)
    put = (lambda im: canvas(im, x0, y0)) if full else (lambda im: im)
    ref = ss if full else ss[y0:y0 + h, x0:x0 + w]
    check = None
    if os.path.exists(os.path.join(sd, 'noaa_shot.png')):
        sh = C.load(os.path.join(sd, 'noaa_shot.png'))
        shc = sh[y0:y0 + h, x0:x0 + w] if sh.shape[:2] == (720, 1280) else sh
        hm = C.hud_mask((720, 1280))[y0:y0 + h, x0:x0 + w] if full else np.zeros(nf[0].shape[:2], bool)
        d = np.abs(shc - nf[0]).max(axis=2)[~hm]
        check = {'mean_abs': float(d.mean()), 'p99': float(np.percentile(d, 99)), 'ok': bool(d.mean() < 2.0 / 255 and np.percentile(d, 99) < 12.0 / 255)}
    cands = {}; raw = {}; masks = {}
    for cid in cids:
        p = os.path.join(sd, cid)
        if os.path.isdir(p):
            fr, _ = load_still(p); cands[cid] = (put(fr[0]), [put(x) for x in fr[1:2]]); raw[cid] = fr[0]
            mp = os.path.join(p, 'line_mask')
            if missed_edges and os.path.isdir(mp):
                mf, mcrop = load_still(mp)
                if mcrop != (x0, y0, w, h): raise ValueError('line-mask crop differs from no-AA')
                masks[cid] = put(mf[0])
    hudf = os.path.join(sd, 'hud_boxes.json'); jsave(hudf, crop_boxes(x0, y0, w, h, hud=not fake) if full else [])
    res, (valid, E, B) = S.score(put(ref) if not full else ref, put(nf[0]), cands, noaa_rep=[put(x) for x in nf[1:2]], hud=hudf,
                                 with_canaries=True, ref_shift=None if fake else C.SS_PHASE, line_masks=masks)
    res['pipeline_check'] = check; res['crop'] = [x0, y0, w, h]
    if missed_edges:
        aligned = C.align_ref(ref, None if fake else C.SS_PHASE)
        core = C.edge_band(put(nf[0]), aligned, r=0, valid=valid)
        for cid, mask in masks.items():
            _, missed = C.missed_edges(core, C.seam_mask(mask, put(nf[0])) & valid)
            overlay = C.missed_overlay(cands[cid][0], missed)
            if full: overlay = overlay[y0:y0 + h, x0:x0 + w]
            _png(os.path.join(sd, '_missed', cid + '.png'), overlay)
        missed_gate(res, cids)
    gate(res, seam_visible(raw))
    return res


SEAM_VISIBLE_PX = 50      # task 099: ref_full and ref_off stills of the SAME paused frame must differ in at least this many pixels


def seam_visible(raw):
    """task 099: SEAM's lines are in the captured frames: the ref_full and ref_off (src 0) stills of the same paused frame differ.
    Pre-099 consoles skipped seam_post while a burst captured, so every still / crawl / live capture was the no-AA image.
    raw: {cid: frame} (or {cid: [frames]}: summed). None when either is missing."""
    import numpy as np
    a, b = raw.get('ref_full'), raw.get('ref_off')
    if a is None or b is None: return None
    a = a if isinstance(a, list) else [a]; b = b if isinstance(b, list) else [b]
    n = sum(int((np.abs(x - y).max(axis=2) > 1.5 / 255).sum()) for x, y in zip(a, b))
    return {'ref_full_vs_ref_off_px': n, 'frames': min(len(a), len(b)), 'ok': n >= SEAM_VISIBLE_PX}


def gate(res, sv, moved=None):
    """fold the capture self-checks into the stage's canary check (valid only if SEAM is visible and, for crawl, the camera moved)"""
    cc = res.setdefault('canary_check', {})
    if sv is not None:
        res['seam_visible'] = sv; cc['seam_visible'] = sv['ok']
    if moved is not None:
        res['camera_motion'] = moved; cc['camera_moved'] = moved['ok']
    cc['valid'] = bool(cc.get('valid')) and cc.get('seam_visible') is not False and cc.get('camera_moved') is not False


def missed_gate(res, cids):
    import common as C
    entries = res.get('entries', {})
    check = C.missed_canary(entries)
    check['missing_masks'] = [c for c in cids if 'missed_edges' not in entries.get(c, {})]
    check['valid'] &= not check['missing_masks']
    res['missed_edge_check'] = check
    cc = res.setdefault('canary_check', {})
    cc['missed_edges'] = check['valid']
    cc['valid'] = bool(cc.get('valid')) and check['valid']


def score_crawl(cd, cids, fake=False, missed_edges=False):
    import numpy as np, common as C, crawl as CR
    stf = os.path.join(cd, 'steps.json')
    if not os.path.exists(stf): return None
    tmp = os.path.join(cd, '_frames')
    shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
    crop = None
    for d in sorted(glob.glob(os.path.join(cd, 'step*_*'))):
        nm = os.path.basename(d)
        if not os.path.isdir(d) or nm == '_frames': continue
        m = re.match(r'step(\d+)_(.+)$', nm)
        if not m: continue
        fr, crop = load_still(d)
        for i, f in enumerate(fr[:2]):
            C.save(os.path.join(tmp, 'step%s_%s%s.png' % (m.group(1), m.group(2), '_r1' if i else '')), canvas(f, crop[0], crop[1]) if not fake else f)
        mp = os.path.join(d, 'line_mask')
        if missed_edges and os.path.isdir(mp):
            mf, mcrop = load_still(mp)
            if mcrop != crop: raise ValueError('line-mask crop differs from appearance')
            C.save(os.path.join(tmp, 'step%s_%s_mask.png' % (m.group(1), m.group(2))),
                   canvas(mf[0], crop[0], crop[1]) if not fake else mf[0])
    if crop is None: return None
    for f in glob.glob(os.path.join(cd, 'step*_ss4_full.png')):
        k = re.match(r'step(\d+)_', os.path.basename(f)).group(1); im = C.load(f)
        if fake: im = im[crop[1]:crop[1] + crop[3], crop[0]:crop[0] + crop[2]]
        C.save(os.path.join(tmp, 'step%s_ss4.png' % k), im)
    hudf = os.path.join(cd, 'hud_boxes.json'); jsave(hudf, crop_boxes(*crop, hud=not fake) if not fake else [])
    steps = CR.load_dir(tmp)
    steps = {k: v for k, v in steps.items() if 'ss4' in v and 'noaa' in v}
    if len(steps) < 2: return None
    yp = None if fake else {int(e['step']): (e['yaw'], e['pitch']) for e in jload(stf, [])}
    modes = [c for c in cids if all(c in steps[k] for k in steps)]
    try:
        r, frames = CR.evaluate(steps, 'ss4', 'noaa', modes, True, hudf, yp, None if fake else C.SS_PHASE,
                                line_masks={c: c + '_mask' for c in modes} if missed_edges else None)
    except SystemExit as e:
        return {'error': str(e)}
    r['crop'] = list(crop)
    if missed_edges:
        for k, (fr, valid, _) in frames.items():
            core = fr['_edge_core']; valid = fr['_edge_valid']
            for cid in modes:
                tag = cid + '_mask'
                if tag not in steps[k]: continue
                _, missed = C.missed_edges(core, C.seam_mask(steps[k][tag][0], fr['noaa']) & valid)
                overlay = C.missed_overlay(fr[cid], missed)
                if not fake: overlay = overlay[crop[1]:crop[1] + crop[3], crop[0]:crop[0] + crop[2]]
                _png(os.path.join(cd, '_missed', 'step%02d_%s.png' % (k, cid)), overlay)
        missed_gate(r, cids)
    sv = {'ref_full': [steps[k]['ref_full'][0] for k in sorted(steps) if 'ref_full' in steps[k] and 'ref_off' in steps[k]],
          'ref_off': [steps[k]['ref_off'][0] for k in sorted(steps) if 'ref_full' in steps[k] and 'ref_off' in steps[k]]}
    gate(r, seam_visible(sv) if sv['ref_full'] else None, camera_motion(r, jload(stf, [])))
    return r


CAMERA_MIN_PX = 0.1       # task 099: a crawl pair / live burst whose view moved less than this did not move (stick inside the dead zone)


def camera_motion(r, steps):
    """task 099: did the stop-motion steps move the camera? From the fitted warps (px) and steps.json (yaw / pitch, rad)"""
    import math as M
    sh = [M.hypot(*p['shift_px']) for p in r.get('pairs') or [] if p.get('shift_px')]
    yp = [(e['yaw'], e['pitch']) for e in sorted(steps or [], key=lambda e: e['step'])]
    dyp = [max(abs(a[0] - b[0]), abs(a[1] - b[1])) for a, b in zip(yp, yp[1:])]
    ok = bool(sh and max(sh) >= CAMERA_MIN_PX) if sh else bool(dyp and max(dyp) > 1e-6)
    return {'pair_shift_px': [round(x, 3) for x in sh], 'step_dyawpitch_rad': [round(x, 6) for x in dyp], 'ok': ok}


def scene_path(m, sn):
    """the scene's path definition from the run's own matrix.json (None for a matrix without the scenes block)"""
    try: return scene_cfg(m, sn)['path_def']
    except (KeyError, TypeError): return None


def score_takes(ld, fake=False, epochs=None):
    """every live take folder -> its temporal metrics (cached in take_score.json next to it)"""
    import numpy as np, temporal as TP, burstscore as BS
    out = {}
    for d in sorted(glob.glob(os.path.join(ld, '*'))):
        tj = jload(os.path.join(d, 'take.json'))
        if not tj or not os.path.exists(os.path.join(d, 'burst.json')): continue
        cache = os.path.join(d, 'take_score.json'); r = jload(cache)
        if tj.get('mask'):                                                  # task 099: the line-set metric of a debug-mask take
            if r is None or r.get('_v') != 'm1':
                fr, j = BS.load_burst(d); meta, cc, wm = TP.burst_args(j, fr[0].shape)
                t0 = (tj.get('info') or {}).get('t0')
                meta = [dict(f, tick=(f['tick'] - t0) if (t0 is not None and f.get('tick') is not None) else f.get('tick')) for f in meta]
                r = TP.mask_metrics(fr, meta, cc, None if fake else wm); r['_v'] = 'm1'; jsave(cache, r)
        elif r is None or r.get('_v') != 2:
            fr, j = BS.load_burst(d); meta, cc, wm = TP.burst_args(j, fr[0].shape)
            t0 = (tj.get('info') or {}).get('t0')
            meta = [dict(f, tick=(f['tick'] - t0) if (t0 is not None and f.get('tick') is not None) else f.get('tick')) for f in meta]
            r = TP.run_metrics(fr, meta, cc, None if fake else wm)
            win = tj.get('window')
            if win and meta and meta[0].get('tick') is not None:
                r['in_window'] = bool(win[0] <= meta[0]['tick'] and meta[-1]['tick'] < win[1])
            r['_v'] = 2; jsave(cache, r)
        if tj.get('epoch') is None and epochs and os.path.basename(d) in epochs: tj['epoch'] = epochs[os.path.basename(d)]   # (older runs: from state.json)
        r = dict(r, **take_facts(d, tj))
        r['take'] = tj; out[os.path.basename(d)] = r
    return out


def take_facts(d, tj):
    """task 099 self-checks of one live take (not cached: burst.json + take.json only): view_span = the largest yaw / pitch change (rad)
    over the burst; burst_ticks = its first / last frame (path ticks); seam_skipped = burst-time SEAM skips (seam_st sk_busy delta: pre-099
    consoles skipped seam_post on every burst frame); burst_frames"""
    out = {}
    try: fr = json.load(open(os.path.join(d, 'burst.json')))['frames']
    except (OSError, ValueError, KeyError): fr = []
    yp = [(f['yaw'], f['pitch']) for f in fr if f.get('yaw') is not None and f.get('pitch') is not None]
    if yp: out['view_span'] = max(max(abs(y - yp[0][0]), abs(p - yp[0][1])) for y, p in yp)
    t0 = (tj.get('info') or {}).get('t0'); tk = [f['tick'] for f in fr if f.get('tick') is not None]
    if tk and t0 is not None: out['burst_ticks'] = [tk[0] - t0, tk[-1] - t0]
    out['burst_frames'] = len(fr)
    a = ((tj.get('counters_before') or {}).get('st') or {}).get('sk_busy'); b = ((tj.get('counters_after') or {}).get('st') or {}).get('sk_busy')
    if a is not None and b is not None: out['seam_skipped'] = (b - a) & 0xFFFFFFFF
    return out


def path_turns(path_def):
    """the path asks for a camera turn (any look stick): its bursts must show the view moving"""
    return bool(path_def) and any(int(sg.get('rx', 0)) or int(sg.get('ry', 0)) for sg in path_def.get('segments') or [])


MASK_MIN_PX = 20         # task 099: a ref_full debug-mask take must show at least this many magenta px per frame (median)
MIN_PAIRED = 0.5          # task 099: a take counts only if >= this fraction of its in-window frames has a same-epoch ref_full frame of the SAME tick


def in_window_frames(r):
    """the take with only the frames inside its path's steady-motion window (take.window, ticks from the path start); None when none are"""
    w = r['take'].get('window'); ser = r.get('series') or []
    if not w: return r
    s2 = [f for f in ser if f.get('tick') is None or w[0] <= f['tick'] < w[1]]
    return dict(r, series=s2, frames_total=len(ser)) if s2 else None


def cost_skip_reason(take):
    """Only a take with CHECK known off at both ends can supply timing samples (including old captures); never a debug-mask take."""
    if take.get('mask'): return 'debug-mask take (seam_dbg 1: other shading)'
    checks = [(take.get(k) or {}).get('gown_chk') for k in ('counters_before', 'counters_after')]
    if any(c is not None and c != 0 for c in checks): return 'CHECK on (gown_chk != 0)'
    if any(c is None for c in checks): return 'CHECK state unknown (gown_chk missing)'
    return None


def live_scene(tk, cfgs, path_def=None):
    """task 099: with debug-mask takes the LINE-SET metric (temporal.mask_metrics) is the live result and its check the live validity;
    costs, counters and live crawl come from the normal takes, whose appearance metric stays as a diagnostic ('appearance').
    Without mask takes: the appearance summary as before."""
    mk = {n: r for n, r in tk.items() if r['take'].get('mask')}; ap = {n: r for n, r in tk.items() if not r['take'].get('mask')}
    app = live_summary(ap, cfgs, path_def) if ap else None
    if not mk: return app
    lm = live_summary(mk, cfgs, path_def); lm['metric'] = 'line_mask'
    for cid, e in lm['entries'].items():
        a = (app or {}).get('entries', {}).get(cid) or {}
        for k in ('cost', 'cost_takes', 'cost_skipped', 'counters', 'crawl_live', 'flick_live', 'crawl_live_rel'): e[k] = a.get(k)
    lm['cost_skipped'] = (app or {}).get('cost_skipped', {})
    lm['appearance'] = None if not app else {'check': app['check'], 'canary_units': app.get('canary_units'),
                                            'entries': {c: {k: e.get(k) for k in ('temporal', 'pop_excess', 'ghost_excess', 'temporal_flag')} for c, e in app['entries'].items()}}
    return lm


def live_summary(takes, cfgs, path_def=None):
    """per config: paired temporal excess vs ref_full (positive part), the canary normalisation, the noise floor from ref_full's repeats,
    live crawl / flick (diagnostic), cost (ring) and counter rates. Only frames inside the path's window count, and a take is paired only
    with ref_full takes of the SAME epoch (a scene reload = different weapon / AI state; a cross-epoch pair is the fallback, noted)."""
    import numpy as np, temporal as TP
    by = {}; dropped = {}
    for nm, r0 in takes.items():
        r = in_window_frames(r0)
        if r is None: dropped[nm] = r0['take'].get('cfg'); continue
        r['_name'] = nm; by.setdefault(r['take']['cfg'], []).append(r)
    ref = by.get('ref_full') or []
    refby = {}
    for r in ref: refby.setdefault(r['take'].get('epoch'), []).append(r)
    # task 099: strict pairing. Frames are only compared at the SAME game tick (the core reload restores game time; pixels at one tick still
    # differ by render phase, so the old fallback to the reference's all-frames mean added content noise). A take whose frames mostly
    # have no same-tick reference frame is excluded (listed in unpaired, re-run) instead of being compared with a mean.
    unpaired = {}
    def cover(r, others):
        tk = {f['tick'] for o in others for f in o['series'] if f.get('tick') is not None}
        fs = r['series']
        return sum(1 for f in fs if f.get('tick') in tk) / float(len(fs)) if fs else 0.0
    for cid in list(by):
        keep = []
        for r in by[cid]:
            others = [o for o in refby.get(r['take'].get('epoch'), []) if o is not r] or ([o for o in ref if o is not r] if cid != 'ref_full' else [])
            c = cover(r, others) if others else 0.0
            if c < MIN_PAIRED and (cid != 'ref_full' or len(refby.get(r['take'].get('epoch'), [])) > 1):
                unpaired[r['_name']] = {'cfg': cid, 'covered': round(c, 2), 'burst_ticks': r.get('burst_ticks')}; continue
            keep.append(r)
        if keep: by[cid] = keep
        else: del by[cid]                                                   # (no entry: a config with no paired take has no result, not 0.0)
    ref = by.get('ref_full') or []
    refby = {}
    for r in ref: refby.setdefault(r['take'].get('epoch'), []).append(r)
    res = {'noise': {}, 'canary': {}, 'entries': {}, 'dropped_out_of_window': dropped, 'unpaired': unpaired,
           'cost_skipped': {nm: cost_skip_reason(r['take']) for nm, r in takes.items() if cost_skip_reason(r['take'])}}
    cross = []                                                              # takes whose own epoch had no ref_full take: paired with all
    def pe(rs, k):
        """paired excess of takes rs vs the same-epoch ref_full takes, weighted by frames -> (value, paired)"""
        tot = n = 0.0; paired = True; groups = {}
        for r in rs: groups.setdefault(r['take'].get('epoch'), []).append(r)
        for e, g in groups.items():
            rr = refby.get(e)
            if not rr:
                rr = ref; cross.extend(r['_name'] for r in g)
            ex, p = TP.paired_excess(g, rr, k, strict=True) if rr else (None, False)
            if ex is None: continue
            nf = sum(len(r['series']) for r in g); tot += ex * nf; n += nf; paired = paired and p
        return (tot / n if n else None), paired
    loo = {'pop': [], 'ghost': []}
    for e, grp in refby.items():
        for i, r in enumerate(grp):
            others = grp[:i] + grp[i + 1:]
            if not others: continue
            for k in loo: loo[k].append(TP.paired_excess([r], others, k, strict=True)[0])
    for k in loo:                                                   # the reference against itself: the positive-part bias and its spread
        v = [x for x in loo[k] if x is not None]
        res['noise'][k] = {'loo': v, 'bias': float(np.mean(v)) if v else 0.0, 'floor': 2 * float(np.std(v)) if len(v) >= 2 else None}
    bias = {k: res['noise'][k]['bias'] for k in loo}
    can = by.get('canary_drop') or []
    for k in ('pop', 'ghost'):
        ex = pe(can, k)[0] if can and ref else None
        res['canary'][k] = None if ex is None else max(0.0, ex - bias[k])
    cn = (res['canary'].get('pop') or 0.0) + (res['canary'].get('ghost') or 0.0)
    fl = (res['noise']['pop']['floor'] or 0.0) + (res['noise']['ghost']['floor'] or 0.0)
    res['canary_units'] = cn
    off = by.get('ref_off') or []
    off_crawl = np.mean([r['crawl_live'] for r in off if r.get('crawl_live')]) if off else None
    for cid, rs in by.items():
        e = {'takes': len(rs)}
        for k in ('pop', 'ghost'):
            if cid == 'ref_full': e[k + '_excess'] = 0.0; e['paired'] = True           # (the reference by definition; its spread is the floor)
            else:
                ex, e['paired'] = pe(rs, k) if ref else (None, False)
                e[k + '_excess'] = None if ex is None else max(0.0, ex - bias[k])
        tot = (e.get('pop_excess') or 0.0) + (e.get('ghost_excess') or 0.0)
        e['temporal'] = tot / cn if cn > 0 else None                            # drop-equivalents (1.0 = the canary)
        e['temporal_floor'] = fl / cn if cn > 0 else None
        e['temporal_flag'] = bool(cn > 0 and cid != 'ref_full' and tot > max(fl, 0.05 * cn))
        cr = [r['crawl_live'] for r in rs if r.get('crawl_live')]; fk = [r['flick_live'] for r in rs if r.get('flick_live')]
        e['crawl_live'] = float(np.mean(cr)) if cr else None; e['flick_live'] = float(np.mean(fk)) if fk else None
        e['crawl_live_rel'] = e['crawl_live'] / off_crawl if e['crawl_live'] and off_crawl else None
        cost_takes = [r for r in rs if not cost_skip_reason(r['take'])]
        e['cost_takes'] = len(cost_takes); e['cost_skipped'] = len(rs) - len(cost_takes)
        cpu = [x for r in cost_takes for x in (r['take'].get('cpu_us') or [])]; gpu = [x for r in cost_takes for x in (r['take'].get('gpu_us') or [])]
        e['cost'] = TP.cost_stats(cpu, gpu) if cpu or gpu else None
        rates = [TP.counter_rates(r['take']['counters_before'], r['take']['counters_after'], r['take'].get('path_ticks', 300) / 30.0)
                 for r in rs if r['take'].get('counters_before') and r['take'].get('counters_after')]
        if rates:
            agg = {}
            for k in rates[0]:
                v = [x[k] for x in rates if isinstance(x.get(k), (int, float))]
                if v: agg[k] = round(float(np.mean(v)), 4)
            e['counters'] = agg
        e['in_window'] = sum(1 for r in rs if r.get('in_window') is not False)
        e['strongest_event'] = max(((r['events'][0], nm_) for nm_, r in takes.items() if r['take']['cfg'] == cid and r.get('events')),
                                   key=lambda x: x[0]['lum'], default=(None, None))
        res['entries'][cid] = e
    repeats = min(len([x for x in res['noise'][k]['loo'] if x is not None]) for k in loo)
    chk = {'canary_detected': bool(cn > 0 and cn > 3 * fl), 'ref_repeats': repeats >= 3, 'off_no_cost': True}
    # task 099 capture self-checks: SEAM must be in the burst frames, and a turning path must turn the view
    on = [r0 for nm, r0 in takes.items() if r0['take'].get('cfg') != 'ref_off' and r0.get('seam_skipped') is not None and r0.get('burst_frames')]
    skipped = [r0['seam_skipped'] / float(r0['burst_frames']) for r0 in on]
    chk['seam_in_burst'] = not (skipped and sorted(skipped)[len(skipped) // 2] >= 0.5)
    spans = [r0['view_span'] for r0 in takes.values() if r0.get('view_span') is not None]
    turning = path_turns(path_def)
    if turning and spans: chk['camera_moved'] = max(spans) >= CAMERA_MIN_PX / TP.F_PX
    mpx = [r0['mask_px_mean'] for r0 in takes.values() if r0['take'].get('cfg') == 'ref_full' and r0.get('mask_px_mean') is not None]
    if mpx: chk['mask_seen'] = sorted(mpx)[len(mpx) // 2] >= MASK_MIN_PX
    oc = (res['entries'].get('ref_off') or {}).get('cost')
    fc = (res['entries'].get('ref_full') or {}).get('cost')
    if oc and fc and oc['cpu_us']['mean'] is not None and fc['cpu_us']['mean']:
        chk['off_no_cost'] = oc['cpu_us']['mean'] < 0.5 * fc['cpu_us']['mean']
    chk['valid'] = chk['canary_detected'] and chk['ref_repeats'] and chk['seam_in_burst'] and chk.get('camera_moved') is not False \
        and chk.get('mask_seen') is not False
    ncan = len(can)
    chk['detail'] = {'canary_units': cn, 'noise_floor_units': fl, 'noise_to_canary': fl / cn if cn > 0 else None,
                     'need_canary_over': 3 * fl, 'ref_full_takes': len(ref), 'ref_full_repeated_takes': repeats, 'canary_takes': ncan,
                     'ref_full_epochs': {str(e): len(g) for e, g in refby.items()}, 'dropped_out_of_window': dropped,
                     'cross_epoch_pairs': sorted(set(cross)), 'unpaired': unpaired,
                     'seam_skipped_frac_median': sorted(skipped)[len(skipped) // 2] if skipped else None,
                     'view_span_rad_max': max(spans) if spans else None, 'path_turns': turning,
                     'burst_ticks': {nm: r0.get('burst_ticks') for nm, r0 in takes.items()}}
    why = []
    if not chk['seam_in_burst']:
        why.append('seam_in_burst: SEAM skipped %.2f x the burst\'s frames per take (seam_st sk_busy delta / burst frames, median over SEAM-on takes): the bursts captured the '
                   'no-AA image, so no config, canary or reference differs. Console: pre-099 builds skip seam_post while a burst captures; '
                   're-run on a 099+ build (re-running on this build cannot help)' % sorted(skipped)[len(skipped) // 2])
    if chk.get('mask_seen') is False:
        why.append('mask_seen: the ref_full debug-mask takes show %.0f magenta px per frame (median; need %d): seam_dbg 1 was not drawn into the bursts'
                   % (sorted(mpx)[len(mpx) // 2], MASK_MIN_PX))
    if chk.get('camera_moved') is False:
        why.append('camera_moved: the path turns the camera but no burst frame moved (largest yaw / pitch change %.2g rad): look sticks at or '
                   'below the dead zone (%d) do nothing; fix the path (rx / ry > %d, e.g. 10200 = ~1.1 px / frame) and re-run'
                   % (max(spans), SC.DEADZONE, SC.DEADZONE))
    if repeats < 3: why.append('ref_repeats: %d ref_full takes with same-epoch repeats inside the path window (need 3; %d takes total; %d dropped for no in-window frame)' % (repeats, len(ref), sum(1 for v in dropped.values() if v == 'ref_full')))
    if not ncan: why.append('canary_detected: no canary_drop take inside the window')
    elif not chk['canary_detected']:
        why.append('canary_detected: canary %.1f units vs noise floor %.1f (needs > 3x = %.1f): the ref_full takes differ from each other (pop floor %s, ghost floor %s)'
                   % (cn, fl, 3 * fl, res['noise']['pop']['floor'], res['noise']['ghost']['floor']))
    if len(refby) > 1: why.append('ref_full takes from epochs %s (%s): pairing is within an epoch' % (sorted(map(str, refby)), {str(e): len(g) for e, g in refby.items()}))
    if cross: why.append('takes paired with another epoch\'s ref_full (no same-epoch reference): %s' % sorted(set(cross)))
    chk['why'] = why
    res['check'] = chk
    return res


def score_dir(out, fake=None):
    st = jload(os.path.join(out, 'state.json'), {}) or {}; m = jload(os.path.join(out, 'matrix.json'))
    if not m: raise SystemExit('%s: no matrix.json (run first)' % out)
    fake = st.get('fake') if fake is None else fake
    cfgs = jload(os.path.join(out, 'configs.json')) or []
    cids = [c['id'] for c in cfgs]
    scores = {'scenes': {}, 'configs': cfgs, 'live_version': 3, 'missed_version': 1}
    for sn in m['scenes']:
        ep = 'e%d' % (st.get('epoch') or {}).get(sn, 0)
        sres = {}
        # the newest epoch that has each block
        for blk, fn in (('static', score_static), ('crawl', score_crawl)):
            eps = [e for e in glob.glob(os.path.join(out, sn, 'e*')) if os.path.isdir(os.path.join(e, blk))]
            eps.sort(key=lambda e: (-len(glob.glob(os.path.join(e, blk, '*' if blk == 'static' else 'step*_*'))), -int(os.path.basename(e)[1:])))
            for e in eps:                                                   # the most complete block (newest on a tie)
                r = fn(os.path.join(e, blk), cids, fake, m['measure'].get('missed_edges', False))
                if r: r['epoch'] = os.path.basename(e); sres[blk] = r; break
        ld = os.path.join(out, sn, 'live')
        if os.path.isdir(ld):
            tk = score_takes(ld, fake, {k.split('|', 2)[2].replace('|', '_'): v.get('epoch') for k, v in (st.get('done') or {}).items()
                                        if '|live|' in k and k.startswith(sn + '|') and v.get('ok')}); sres['live'] = live_scene(tk, cfgs, scene_path(m, sn)) if tk else None
        scores['scenes'][sn] = sres
        print('scored %s: %s' % (sn, ', '.join(k for k, v in sres.items() if v)))
    jsave(os.path.join(out, 'results', 'scores.json'), scores)
    return scores


# ====================================================================================================================== why invalid / revalidate
def _key_state(st, key):
    """(ok?, text) of one item from state.json"""
    d = (st.get('done') or {}).get(key)
    if d: return bool(d.get('ok')), ('ok (epoch e%s)' % d.get('epoch')) if d.get('ok') else 'FAILED twice: %s' % str(d.get('error'))[:100]
    for l in st.get('locks') or []:
        if l['key'] == key: return False, 'LOCKED at %s (console hang; a refs / move / upload item is retried, others need --retry-locked)' % l.get('t')
    e = (st.get('errors') or {}).get(key)
    if e: return False, 'failed (%d tries): %s' % (e.get('n', 1), str(e.get('error'))[:100])
    return False, 'never ran (blocked by an earlier item, or the run stopped first)'


def _fails(chk):
    return sorted(k for k, v in (chk or {}).items() if k not in ('valid', 'reported', 'detail', 'why') and v is False)


def diagnose(out, scores=None):
    """WHY each stage of each scene is valid / invalid, and which items to re-run to make it valid:
    {scene: {stage: {valid, reasons [str], rerun [{key, why}], redo (fnmatch pattern for run --redo), items_ok, items}}}"""
    st = jload(os.path.join(out, 'state.json'), {}) or {}; m = jload(os.path.join(out, 'matrix.json'))
    scores = scores or jload(os.path.join(out, 'results', 'scores.json')) or {'scenes': {}, 'configs': []}
    cfgs, items = plan(m); res = {}
    for sn in m['scenes']:
        sres = scores['scenes'].get(sn) or {}; res[sn] = {}
        for stage in ('static', 'crawl', 'live'):
            if not m['measure'].get(stage): continue
            keys = [i[0] for i in items if i[2] == sn and i[0].startswith('%s|%s|' % (sn, stage))]
            if not keys: continue
            sts = {k: _key_state(st, k) for k in keys}; bad = [k for k in keys if not sts[k][0]]
            r = sres.get(stage); why = []; rerun = []
            valid = False
            epdirs = sorted(glob.glob(os.path.join(out, sn, 'e*')))
            if stage in ('static', 'crawl'):
                if not r:
                    why.append('no %s result: no epoch directory holds a complete reference set (epoch dirs with %s: %s)' % (stage, stage, [os.path.basename(e) for e in epdirs if os.path.isdir(os.path.join(e, stage))] or 'none'))
                    heads = [k for k in keys if k.endswith('|refs') or k.endswith('|move')]
                    for k in heads:
                        if not sts[k][0]: why.append('%s: %s' % (k, sts[k][1]))
                elif r.get('error'): why.append('scoring error (epoch %s): %s' % (r.get('epoch'), r['error']))
                else:
                    cc = r.get('canary_check') or {}; valid = bool(cc.get('valid'))
                    if cc.get('seam_visible') is False:
                        why.append('seam_visible false (epoch %s): the ref_full and ref_off captures are identical (%d px differ, need %d): SEAM is not in '
                                   'the captured frames, so every config scores as no-AA. Console: pre-099 builds skip seam_post while a burst captures; '
                                   're-run on a 099+ build (re-running on this build cannot help)' % (r.get('epoch'), r['seam_visible']['ref_full_vs_ref_off_px'], SEAM_VISIBLE_PX))
                    if cc.get('camera_moved') is False:
                        cm = r.get('camera_motion') or {}
                        why.append('camera_moved false (epoch %s): the crawl steps did not move the camera (pair shifts %s px, step yaw / pitch changes %s rad): '
                                   'crawl.look sticks at or below the dead zone (%d) do nothing; use e.g. [9300, -9300, 1] (HW: 0.43 / 0.21 px per step)'
                                   % (r.get('epoch'), cm.get('pair_shift_px'), cm.get('step_dyawpitch_rad'), SC.DEADZONE))
                    if cc.get('missed_edges') is False:
                        why.append('missed_edges false: persistent-drop canary must miss more reference pixels than ref_full, with same-frame masks for every config: %s' % r.get('missed_edge_check'))
                    rest = [f for f in _fails(cc) if f not in ('seam_visible', 'camera_moved', 'missed_edges')]
                    if not valid and rest:
                        if stage == 'static':
                            why.append('canary check failed (epoch %s): %s false; ref and no-AA frames of this epoch do not agree (pipeline_check %s, ref phase %s)' % (
                                r.get('epoch'), rest, (r.get('pipeline_check') or {}).get('ok'), (r.get('ref_phase') or {}).get('suspect')))
                        else:                                       # (crawl has no pipeline check: its own pair facts)
                            why.append('canary check failed (epoch %s): %s false (pairs used %s, rejected %s, edge band %.4f of the frame per pair, order %s)' % (
                                r.get('epoch'), rest, r.get('pairs_used'), r.get('pairs_rejected'), r.get('E_frac_per_pair') or 0, (r.get('order') or [])[:4]))
                    miss = [c['id'] for c in cfgs if c['id'] not in (r.get('entries') or {}) and c['id'] not in (st.get('unsupported') or {})]
                    if miss and valid: why.append('valid, but without configs %s (their items never completed in epoch %s)' % (miss, r.get('epoch')))
                eps = {str(sts[k][1]) for k in keys if sts[k][0]}
                if len({e for e in re.findall(r'epoch (e\d+)', ' '.join(eps))}) > 1: why.append('items finished in several epochs: %s' % sorted(eps))
                for k in bad: rerun.append({'key': k, 'why': sts[k][1]})
                if not valid and not bad: rerun = [{'key': k, 'why': 'all items finished but the check failed: re-measure the whole block in one fresh epoch'} for k in keys]
                elif not valid and bad: why.append('the block restarts as a whole in a fresh epoch at the next run (its references and configs must share one frame)')
            else:
                if not r: why.append('no live takes scored (takes done: %d of %d)' % (sum(1 for k in keys if sts[k][0] and '|upload' not in k), sum(1 for k in keys if '|upload' not in k)))
                else:
                    chk = r['check']; valid = bool(chk.get('valid')); why += chk.get('why') or ([] if valid else ['check failed: %s' % _fails(chk)])
                for k in bad: rerun.append({'key': k, 'why': sts[k][1]})
                if r and not valid:
                    d = (r['check'].get('detail') or {}).get('dropped_out_of_window') or {}
                    fold = {k.split('|', 2)[2].replace('|', '_'): k for k in keys}
                    for nm in d:
                        if fold.get(nm) and not any(x['key'] == fold[nm] for x in rerun): rerun.append({'key': fold[nm], 'why': 'burst outside the path window (%s)' % d[nm]})
                    for nm, u in ((r['check'].get('detail') or {}).get('unpaired') or {}).items():   # task 099: strict same-tick pairing
                        if fold.get(nm) and not any(x['key'] == fold[nm] for x in rerun):
                            rerun.append({'key': fold[nm], 'why': 'burst outside the path window (%s: only %d%% of its frames share a tick with a ref_full take; burst ticks %s)'
                                          % (u['cfg'], 100 * u['covered'], u.get('burst_ticks'))})
                    if not rerun:
                        rerun = [{'key': k, 'why': 'every take is done but the canary / noise check failed: more ref_full + canary repeats'} for k in keys if k.endswith('ref_full') or k.endswith('canary_drop')]
            if valid: rerun = []                                              # (a valid stage needs nothing; state.json may no longer list its items)
            res[sn][stage] = {'valid': valid, 'reasons': why, 'rerun': rerun, 'redo': '%s|%s|*' % (sn, stage), 'items': len(keys), 'items_ok': len(keys) - len(bad)}
    return res


def format_why(dg, out=None, matrix=None):
    L = []
    for sn, stages in dg.items():
        for stage, d in stages.items():
            L.append('%s %s: %s (%d / %d items ok)' % (sn, stage, 'VALID' if d['valid'] else 'INVALID', d['items_ok'], d['items']))
            for w in d['reasons']: L.append('    why: %s' % w)
            for x in d['rerun'][:40]: L.append('    re-run %s  <- %s' % (x['key'], x['why']))
            if len(d['rerun']) > 40: L.append('    ... %d more' % (len(d['rerun']) - 40))
            if not d['valid'] and out:
                rk = [x['key'] for x in d['rerun'] if x['why'].startswith(('all items', 'every take', 'burst outside'))]
                redo = ("--redo '%s'" % d['redo']) if rk and len(rk) >= d['items'] - 1 else ' '.join("--redo '%s'" % k for k in rk)
                L.append('    command: python3 tools/aa_eval/seam_sweep.py run %s --out %s%s%s' % (matrix or 'MATRIX.json', out, ' ' + redo if redo else '',
                                                                                                 ' --retry-locked' if any('LOCKED' in x['why'] for x in d['rerun']) else ''))
    return '\n'.join(L)


# ====================================================================================================================== ranking / report
def rank(scores, m):
    import numpy as np, rank as RK
    W = dict(WEIGHTS, **(m.get('weights') or {}))
    cfgs = {c['id']: c for c in scores['configs']}
    rows, valid = {}, {}
    for sn, s in scores['scenes'].items():
        st, cr, lv = s.get('static'), s.get('crawl'), s.get('live')
        v = {'static': bool(st and (st.get('canary_check') or {}).get('valid')), 'crawl': bool(cr and (cr.get('canary_check') or {}).get('valid')),
             'live': bool(lv and lv['check']['valid'])}
        if st and cr and not cr.get('error'):
            st2 = dict(st, scene=sn); cr2 = dict(cr, scene=sn)
            cc = RK.combined_canaries([st2], [cr2]).get(sn)
            v['combined'] = bool(cc and cc['valid']); v['combined_detail'] = cc
        if st and st.get('pipeline_check'): v['pipeline'] = st['pipeline_check']['ok']
        valid[sn] = v
        mg = {'static': (st or {}).get('noise_floor', {}).get('static_margin', 0.02) if st else None, 'crawl': 0.03,
              'temporal': ((lv or {}).get('entries', {}).get('ref_full', {}) or {}).get('temporal_floor')}
        for cid in cfgs:
            r = rows.setdefault(cid, {'id': cid, 'name': cfgs[cid]['name'], 'role': cfgs[cid]['role'], 'scenes': {}})
            e = {}
            if v['static'] and st and cid in st['entries']: e['static'] = st['entries'][cid]['static']; e['edge'] = st['entries'][cid]['edge']; e['b_change'] = st['entries'][cid]['b_change']; e['b_hf'] = st['entries'][cid]['b_hf']
            if v['crawl'] and cr and cid in cr.get('entries', {}): e['crawl'] = cr['entries'][cid]['motion']
            for stage, result in (('static', st), ('crawl', cr)):
                me = ((result or {}).get('entries', {}).get(cid) or {}).get('missed_edges')
                if me is not None: e[stage + '_missed'] = me
            if lv and cid in lv['entries']:
                le = lv['entries'][cid]
                if v['live'] and le.get('temporal') is not None: e['temporal'] = le['temporal']
                e['temporal_flag'] = le.get('temporal_flag'); e['cost'] = le.get('cost'); e['counters'] = le.get('counters')
                e['crawl_live_rel'] = le.get('crawl_live_rel')
            e['Q'] = None
            sw = [(W[k], e[k]) for k in ('static', 'crawl') if e.get(k) is not None]
            if sw or e.get('temporal') is not None:                         # Q = (w_s static + w_c crawl) / (w_s + w_c) + w_t temporal
                e['Q'] = (sum(a * b for a, b in sw) / sum(a for a, _ in sw) if sw else 1.0) + W['temporal'] * (e.get('temporal') or 0.0)
                ws = sum(a for a, _ in sw) or 1.0
                nz = [(W[k] / ws * (mg.get(k) or 0.0)) ** 2 for k in ('static', 'crawl') if e.get(k) is not None]
                if e.get('temporal') is not None: nz.append((W['temporal'] * (mg.get('temporal') or 0.0)) ** 2)
                e['Q_noise'] = math.sqrt(sum(nz))
            r['scenes'][sn] = e
    for cid, r in rows.items():
        qs = [e['Q'] for e in r['scenes'].values() if e.get('Q') is not None]
        r['Q'] = float(np.mean(qs)) if qs else None
        r['Q_noise'] = math.sqrt(sum(e.get('Q_noise', 0) ** 2 for e in r['scenes'].values())) / max(len(qs), 1) if qs else None
        r['n_scenes'] = len(qs)
        r['temporal_flag'] = any(e.get('temporal_flag') for e in r['scenes'].values())
        c95 = [((e.get('cost') or {}).get('cpu_stock_us') or {}).get('p95') for e in r['scenes'].values()]
        g95 = [((e.get('cost') or {}).get('gpu_us') or {}).get('p95') for e in r['scenes'].values()]
        mx = [((e.get('cost') or {}).get('total_stock_us') or {}).get('max') for e in r['scenes'].values()]
        c95 = [x for x in c95 if x is not None]; g95 = [x for x in g95 if x is not None]; mx = [x for x in mx if x is not None]
        r['cpu_stock_p95'] = max(c95) if c95 else None; r['gpu_p95'] = max(g95) if g95 else None; r['worst_frame_stock'] = max(mx) if mx else None
        r['cost_p95'] = (r['cpu_stock_p95'] or 0) + (r['gpu_p95'] or 0) if (c95 or g95) else None
    cand = [r for r in rows.values() if r['role'] in ('config', 'ref_full') and r['Q'] is not None]
    order = sorted(cand, key=lambda r: r['Q'])
    best = order[0] if order else None
    margin = None; short = []; alts = []
    if best:
        margin = max(0.03, 0.05 * abs(best['Q']), 2 * (best['Q_noise'] or 0.0))
        short = [r['id'] for r in order if r['Q'] <= best['Q'] + margin]
        # cheaper alternatives: within 2 margins of the best and cheaper (p95 stock CPU + GPU) than every config ranked above them
        cheapest = float('inf')
        for r in order:
            if r['Q'] > best['Q'] + 2 * margin: break
            if r['cost_p95'] is not None and r['cost_p95'] < cheapest:
                if r['id'] not in short: alts.append(r['id'])
                cheapest = r['cost_p95']
    return {'weights': W, 'validity': valid, 'order': [r['id'] for r in order], 'rows': rows, 'best': best and best['id'],
            'margin': margin, 'shortlist': short, 'cheaper_alternatives': alts,
            'flags': {r['id']: 'temporal artifacts above the noise floor (pops / ghost lines): check by eye' for r in rows.values() if r['temporal_flag'] and r['role'] == 'config'}}


def write_csv(path, rk):
    rows = rk['rows']; scenes = sorted({s for r in rows.values() for s in r['scenes']})
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['rank', 'id', 'name', 'role', 'Q', 'Q_noise', 'cpu_stock_p95_us', 'gpu_p95_us', 'worst_frame_stock_us', 'temporal_flag'] +
                   ['%s:%s' % (s, k) for s in scenes for k in ('static', 'crawl', 'temporal', 'Q', 'cpu_stock_mean', 'pen_changes_per_object_s',
                                                            'static_missed_px', 'static_missed_frac', 'crawl_missed_px', 'crawl_missed_frac')])
        order = rk['order'] + [i for i in rows if i not in rk['order']]
        for n, i in enumerate(order):
            r = rows[i]; line = [n + 1 if i in rk['order'] else '', i, r['name'], r['role'], r['Q'], r['Q_noise'], r['cpu_stock_p95'], r['gpu_p95'], r['worst_frame_stock'], r['temporal_flag']]
            for s in scenes:
                e = r['scenes'].get(s, {})
                line += [e.get('static'), e.get('crawl'), e.get('temporal'), e.get('Q'), ((e.get('cost') or {}).get('cpu_stock_us') or {}).get('mean'),
                         (e.get('counters') or {}).get('pen_changes_per_object_s')]
                line += [(e.get(stage + '_missed') or {}).get(k) for stage in ('static', 'crawl') for k in ('missed_px', 'missed_frac')]
            w.writerow(line)


def _png(path, img, zoom=1):
    import numpy as np
    from PIL import Image
    im = Image.fromarray(np.clip(img * 255 + 0.5, 0, 255).astype(np.uint8))
    if zoom != 1: im = im.resize((im.width * zoom, im.height * zoom), Image.NEAREST)
    os.makedirs(os.path.dirname(path), exist_ok=True); im.save(path)
    return path


def worst_windows(ref, imgs, base, valid, n=3, win=(64, 40)):
    """the windows where any config departs most from the reference beyond what base (ref_full) does (FLIP / SSIM error maps) -> [(x, y)]"""
    import numpy as np, cv2, common as C
    eb, _ = C.flip_map(ref, base)
    acc = np.zeros(ref.shape[:2], np.float32)
    for im in imgs.values():
        e, _ = C.flip_map(ref, im); acc = np.maximum(acc, np.abs(e - eb))
    acc[~valid] = 0
    k = np.ones((win[1], win[0]), np.float32)
    s = cv2.filter2D(acc, -1, k, anchor=(0, 0), borderType=cv2.BORDER_CONSTANT)
    h, w = acc.shape; out = []
    for _ in range(n):
        y, x = np.unravel_index(np.argmax(s), s.shape)
        if s[y, x] <= 0: break
        x, y = min(x, w - win[0]), min(y, h - win[1]); out.append((int(x), int(y)))
        s[max(0, y - win[1]):y + win[1], max(0, x - win[0]):x + win[0]] = 0
    return out


def html_scene(out, sn, sres, rk, cfgs):
    """the like-for-like grid of one scene: the same crop / frame for every config, plus the same zoomed worst windows, plus each config's
    strongest live pop (frames i-1, i, i+1) -> results/html/<scene>.html"""
    import numpy as np, common as C, burstscore as BS
    hd = os.path.join(out, 'results', 'html'); im_d = os.path.join(hd, sn); os.makedirs(im_d, exist_ok=True)
    byid = {c['id']: c for c in cfgs}
    order = list(rk['order']) + [i for i in byid if i not in rk['order']]
    st = sres.get('static'); L = []
    L.append('<h2>%s</h2><p>%s</p>' % (sn, rk['validity'].get(sn)))
    if st:
        sd = glob.glob(os.path.join(out, sn, st['epoch'], 'static'))[0]
        nf, (x0, y0, w, h) = load_still(os.path.join(sd, 'noaa'))
        ss = C.load(os.path.join(sd, 'ss4.png')); ref = ss[y0:y0 + h, x0:x0 + w] if ss.shape[:2] == (720, 1280) else ss
        imgs = {}
        for cid in order:
            p = os.path.join(sd, cid)
            if os.path.isdir(p): imgs[cid] = load_still(p)[0][0]
        valid = np.ones(ref.shape[:2], bool)
        if ss.shape[:2] == (720, 1280): valid &= ~C.hud_mask((720, 1280))[y0:y0 + h, x0:x0 + w]
        wins = worst_windows(ref, {k: v for k, v in imgs.items() if byid[k]['role'] in ('config', 'ref_full')}, imgs.get('ref_full', nf[0]), valid) if imgs else []
        cols = [('4X SS (ref)', ref), ('no-AA', nf[0])] + [(byid[c]['name'], imgs[c]) for c in order if c in imgs]
        L.append('<h3>Static: one paused frame, same crop</h3><table><tr>')
        for nm, im in cols:
            f = _png(os.path.join(im_d, 'static_%s.png' % re.sub(r'\W', '_', nm)[:40]), im)
            L.append('<td><div class="c">%s</div><img src="%s/%s" width="%d"></td>' % (nm, sn, os.path.basename(f), min(w, 480)))
        L.append('</tr>')
        for wi, (x, y) in enumerate(wins):
            L.append('<tr>')
            for nm, im in cols:
                f = _png(os.path.join(im_d, 'win%d_%s.png' % (wi, re.sub(r'\W', '_', nm)[:40])), im[y:y + 40, x:x + 64], 4)
                L.append('<td><img src="%s/%s"></td>' % (sn, os.path.basename(f)))
            L.append('</tr>')
        L.append('</table><p>Rows 2+: the windows (64 x 40 px, x4) where a config departs most from the 4X SS reference beyond SEAM full.</p>')
    for stage in ('static', 'crawl'):
        result = sres.get(stage) or {}
        entries = result.get('entries', {})
        if not any(e.get('missed_edges') for e in entries.values()): continue
        L.append('<h3>%s missed edges (red)</h3><p>Undilated coherent reference steps; no debug line within a 1 px square neighbourhood. '
                 'Counts are reference pixels%s. Regions use a 3 x 3 grid of the scored frame; clusters are [x, y, width, height] in screen pixels. '
                 'Magenta masks do not encode silhouette / crease / alpha classes. Canary: %s</p><table>' %
                 (stage.title(), ' summed over crawl steps' if stage == 'crawl' else '', result.get('missed_edge_check')))
        for cid in order:
            me = entries.get(cid, {}).get('missed_edges')
            if me is None: continue
            L.append('<tr><td>%s<br>missed %d / %d px (%s)<br>Regions: %s<br>Top clusters: %s</td>' %
                     (byid[cid]['name'], me['missed_px'], me['ref_px'],
                      '%.2f%%' % (100 * me['missed_frac']) if me['missed_frac'] is not None else 'no reference edges',
                      me['regions'], me['clusters']))
            files = glob.glob(os.path.join(out, sn, result['epoch'], stage, '_missed',
                                           cid + '.png' if stage == 'static' else 'step*_' + cid + '.png'))
            # One crawl frame per config for a readable page; every step remains linked.
            worst = next(iter(me.get('clusters', [])), {}).get('step')
            files.sort(key=lambda p: (not os.path.basename(p).startswith('step%02d_' % worst) if worst is not None else False, p))
            for i, source in enumerate(files):
                name = stage + '_' + os.path.basename(source)
                shutil.copy2(source, os.path.join(im_d, name))
                link = sn + '/' + name
                L.append('<td>%s</td>' % ('<img src="%s" width="480">' % link if i == 0 else '<a href="%s">%s</a>' % (link, name)))
            L.append('</tr>')
        L.append('</table>')
    lv = sres.get('live')
    if lv:
        L.append('<h3>Live: strongest pop / ghost event per config (frames i-1, i, i+1; x3)</h3><table>')
        for cid in order:
            e = (lv['entries'].get(cid) or {}); ev, take = e.get('strongest_event') or (None, None)
            if not ev: continue
            d = os.path.join(out, sn, 'live', take)
            try: fr, _ = BS.load_burst(d)
            except (OSError, ValueError, KeyError): continue
            x, y, bw, bh = ev['bbox']; pad = 12
            x0_, y0_ = max(0, x - pad), max(0, y - pad); x1_, y1_ = min(fr[0].shape[1], x + bw + pad), min(fr[0].shape[0], y + bh + pad)
            i = ev['frame']; L.append('<tr><td>%s<br>%s %s, %d px, lum %.1f</td>' % (byid.get(cid, {}).get('name', cid), ev['kind'], ev['part'], ev['px'], ev['lum']))
            for j in (i - 1, i, i + 1):
                if 0 <= j < len(fr):
                    f = _png(os.path.join(im_d, 'ev_%s_%d.png' % (cid, j)), fr[j][y0_:y1_, x0_:x1_], 3)
                    L.append('<td><img src="%s/%s"></td>' % (sn, os.path.basename(f)))
            L.append('</tr>')
        L.append('</table>')
    page = '<html><head><meta charset="utf-8"><style>body{font-family:sans-serif}td{vertical-align:top;padding:2px}.c{font-size:11px;max-width:480px}</style></head><body>%s</body></html>' % ''.join(L)
    with open(os.path.join(hd, '%s.html' % sn), 'w') as f: f.write(page)
    return os.path.join(hd, '%s.html' % sn)


def report(out):
    scores = jload(os.path.join(out, 'results', 'scores.json')) or score_dir(out)
    if scores.get('live_version') != 3 or scores.get('missed_version') != 1: scores = score_dir(out)
    m = jload(os.path.join(out, 'matrix.json'))
    rk = rank(scores, m)
    dg = diagnose(out, scores); rk['validity_why'] = dg
    jsave(os.path.join(out, 'results', 'ranking.json'), rk)
    write_csv(os.path.join(out, 'results', 'results.csv'), rk)
    cfgs = scores['configs']; byid = {c['id']: c for c in cfgs}
    pages = [html_scene(out, sn, s, rk, cfgs) for sn, s in scores['scenes'].items()]
    f = lambda v, p=3: '-' if v is None else ('%.*f' % (p, v) if isinstance(v, float) else str(v))
    live_checks = {sn: s['live']['check']['detail'] for sn, s in scores['scenes'].items() if s.get('live')}
    cost_skipped = {sn: s['live']['cost_skipped'] for sn, s in scores['scenes'].items() if s.get('live')}
    L = ['<html><head><meta charset="utf-8"><style>body{font-family:sans-serif}td,th{padding:2px 6px;font-size:13px}</style></head><body>',
         '<h1>SEAM sweep %s</h1>' % m['name'],
         '<p>Lower is better. Q per scene = (w_s static + w_c crawl) / (w_s + w_c) + w_t temporal (weights %s); static / crawl: no-AA = 1.0, 4X SS = 0; '
         'temporal: pops + ghost lines beyond SEAM full, in canary units (1.0 = every line dropped 1 frame in 8). Cost: stock 733 MHz CPU (x1.91) + GPU, p95 / '
         'worst frame. Margin %s: configs within it of the best are a tie for the owner. Playtests decide.</p>' % (rk['weights'], f(rk['margin'])),
         '<h2>Short list</h2><ol>%s</ol>' % ''.join('<li><b>%s</b> (%s) Q %s</li>' % (byid[i]['name'], i, f(rk['rows'][i]['Q'])) for i in rk['shortlist']),
         '<p>Cheaper alternatives (within 2 margins, each cheaper than everything above it): %s</p>' % ', '.join('%s (%s)' % (byid[i]['name'], i) for i in rk['cheaper_alternatives']) or 'none',
         '<p>Flags: %s</p>' % ('; '.join('%s: %s' % (byid[k]['name'], v) for k, v in rk['flags'].items()) or 'none'),
         '<h2>Metric validity per scene</h2><ul>%s</ul>' % ''.join('<li>%s: %s</li>' % (s, {k: v for k, v in v_.items() if k != 'combined_detail'}) for s, v_ in rk['validity'].items()),
         '<h2>Live ref_full take-to-take noise</h2><ul>%s</ul>' % ''.join(
             '<li>%s: noise floor %s, canary %s units (noise/canary %s; need canary &gt; 3x noise).</li>' %
             (sn, f(d['noise_floor_units']), f(d['canary_units']), f(d['noise_to_canary'])) for sn, d in live_checks.items()),
         '<p>Costs use only takes with CHECK off (gown_chk 0 at both ends). CHECK-on and unknown takes are excluded: %s</p>' % cost_skipped,
         '<h2>Why a stage is invalid</h2><pre>%s</pre>' % (format_why({sn: {st_: d for st_, d in x.items() if not d['valid']} for sn, x in dg.items()}, out) or 'every stage valid'),
         '<h2>All configs</h2><table border=1><tr><th>#</th><th>config</th><th>Q</th><th>+-</th><th>CPU p95 stock us</th><th>GPU p95 us</th><th>worst frame us</th>%s</tr>'
         % ''.join('<th>%s</th>' % s for s in scores['scenes'])]
    order = rk['order'] + [i for i in rk['rows'] if i not in rk['order']]
    for n, i in enumerate(order):
        r = rk['rows'][i]
        cells = []
        for s in scores['scenes']:
            e = r['scenes'].get(s, {})
            cell = ' / '.join(f(e.get(k)) for k in ('static', 'crawl', 'temporal'))
            for stage in ('static', 'crawl'):
                me = e.get(stage + '_missed')
                if me:
                    cell += '<br>%s missed: %d / %d px (%s)' % (stage, me['missed_px'], me['ref_px'],
                              '%.2f%%' % (100 * me['missed_frac']) if me['missed_frac'] is not None else 'no edges')
            cells.append('<td>%s</td>' % cell)
        cells = ''.join(cells)
        L.append('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>%s</tr>' % (
            n + 1 if i in rk['order'] else '', byid[i]['name'], f(r['Q']), f(r['Q_noise']), f(r['cpu_stock_p95'], 0), f(r['gpu_p95'], 0), f(r['worst_frame_stock'], 0), cells))
    L.append('</table><p>Per scene: static / crawl / temporal.</p><h2>Scenes</h2><ul>%s</ul></body></html>' % ''.join('<li><a href="html/%s">%s</a></li>' % (os.path.basename(p), os.path.basename(p)[:-5]) for p in pages))
    with open(os.path.join(out, 'results', 'index.html'), 'w') as fh: fh.write(''.join(L))
    print(json.dumps({'best': rk['best'], 'margin': rk['margin'], 'shortlist': rk['shortlist'], 'cheaper_alternatives': rk['cheaper_alternatives'],
                      'flags': rk['flags'], 'live_ref_noise': live_checks, 'cost_skipped': cost_skipped,
                      'cost_policy': 'Only CHECK-off takes (gown_chk 0 at both ends); CHECK-on and unknown takes excluded',
                      'validity': {s: {k: v for k, v in x.items() if k != 'combined_detail'} for s, x in rk['validity'].items()},
                      'why_invalid': {sn: {st_: d['reasons'] for st_, d in x.items() if not d['valid']} for sn, x in dg.items()},
                      'index': os.path.join(out, 'results', 'index.html')}, indent=1))
    bad = {sn: {st_: d for st_, d in x.items() if not d['valid']} for sn, x in dg.items()}
    if any(bad.values()): print('INVALID STAGES (why / what to re-run; `seam_sweep.py revalidate DIR` lists it again):\n' + format_why(bad, out))
    return rk


# ====================================================================================================================== CLI
def default_out(m, fake):
    if fake: return os.path.join('/tmp', 'seam_sweep_fake', m['name'])
    sys.path.insert(0, os.path.join(HERE, '..')); import hw
    return os.path.join(hw.proj(), *hw.modrel().split('/'), 'telemetry', 'seam_sweep', m['name'])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('cmd', choices=('plan', 'estimate', 'run', 'score', 'report', 'status', 'revalidate'))
    ap.add_argument('target'); ap.add_argument('--out'); ap.add_argument('--fake', action='store_true')
    ap.add_argument('--budget', type=float, default=0.0); ap.add_argument('--retry-locked', action='store_true')
    ap.add_argument('--fake-lock-after', type=int)
    ap.add_argument('--redo', action='append', default=[], metavar='PATTERN', help="forget done / lock / error records of items matching (fnmatch, e.g. 'beach|static|*') so they run again")
    a = ap.parse_args(argv)
    if a.cmd in ('score', 'report', 'status', 'revalidate'):
        if a.cmd == 'revalidate':
            sc = score_dir(a.target); dg = diagnose(a.target, sc)
            jsave(os.path.join(a.target, 'results', 'revalidate.json'), dg)
            print(format_why(dg, a.target)); return 0 if all(d['valid'] for x in dg.values() for d in x.values()) else 6
        if a.cmd == 'score': score_dir(a.target); return 0
        if a.cmd == 'report': report(a.target); return 0
        st = jload(os.path.join(a.target, 'state.json'), {}) or {}; m = jload(os.path.join(a.target, 'matrix.json'))
        cfgs, items = plan(dict(m, _scenes=m['_scenes'])) if m else ([], [])
        print(json.dumps({'done': sum(1 for k in st.get('done', {}) if st['done'][k].get('ok')), 'items': sum(1 for i in items if i[1] != 'goto'), 'locks': st.get('locks'),
                          'traffic_per_item': {k: {'items': v[0], 'cmds_per_item': round(v[1] / max(v[0], 1), 1), 'cmds_per_min': round(60 * v[1] / max(v[2], 1), 1)}
                                               for k, v in (st.get('traffic') or {}).items()}, 'skipped_scenes': st.get('skipped_scenes'),
                          'errors': len(st.get('errors', {})), 'unsupported': st.get('unsupported'), 'loads_since_launch': st.get('loads_since_launch'),
                          'last_exit': st.get('last_exit'), 'estimate_left': estimate(dict(m, _scenes=m['_scenes']), a.target, st.get('done', {})) if m else None}, indent=1, default=str))
        return 0
    m = load_matrix(a.target)
    if a.cmd == 'plan':
        cfgs, items = plan(m)
        print(json.dumps({'configs': [{k: c[k] for k in ('id', 'name', 'role', 'over')} for c in cfgs], 'items': sum(1 for i in items if i[1] != 'goto'),
                          'first_items': [i[0] for i in items[:12]]}, indent=1, default=str)); return 0
    if a.cmd == 'estimate':
        print(json.dumps(estimate(m, a.out), indent=1)); return 0
    out = a.out or default_out(m, a.fake)
    os.makedirs(out, exist_ok=True)
    jsave(os.path.join(out, 'matrix.json'), m); cfgs, _ = plan(m); jsave(os.path.join(out, 'configs.json'), cfgs)
    est = estimate(m, out, (jload(os.path.join(out, 'state.json'), {}) or {}).get('done', {}))
    print('ESTIMATE: %d configs x %d scenes, %d items: %.1f h total, %.1f h left, %d loads, %d launches' % (est['configs'], est['scenes'], est['items'], est['hours'], est['hours_left'], est['loads'], est['launches']), flush=True)
    if a.fake: con = SC.FakeConsole(out, lock_after=a.fake_lock_after)
    else:
        sys.path.insert(0, os.path.join(HERE, '..')); import hw
        rel = os.path.relpath(os.path.abspath(out), hw.proj())
        if rel.startswith('..'): raise SystemExit('--out %s: must be inside %s (the agent writes the fetched files there)' % (out, hw.proj()))
        con = SC.HwConsole('sweep-' + m['name'], rel.replace(os.sep, '/'))
    r = Runner(m, out, con, a.budget, a.retry_locked)
    if a.fake: r.st['fake'] = True; r.save()
    if a.redo: print('REDO: %d items forgotten' % len(r.redo(a.redo)), flush=True)
    code, msg = r.run()
    print('EXIT %d: %s' % (code, msg), flush=True)
    return code


if __name__ == '__main__':
    sys.exit(main())
