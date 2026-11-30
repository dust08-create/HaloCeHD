#!/usr/bin/env python3
"""BUG-042 matched solid-geometry A/B captures (task 149).

Primary repro: --calm --freeze-step 5 --freeze-end 150, FULL 1280x720 frame,
strict any-colour single-pixel SPATIAL outliers, persistent in every frozen repeat.
--calm alone repeats the original frozen camera. --calm-pan reloads that same
calm core then plays the tick-exact HREC pan; compare exact relative ticks and
poses, report incomplete pairing (no nearest-frame substitutions).

New modes: baseline, interp_off (g_ip_en), dynres_native (fixed 720p, no stretch),
rtt_off (g_hy_rtt), geaa_off (AA menu 0), clr_on (only POPT_CLR masked out),
crack_magenta (dev full colour clear AFTER CPU culler/tiled clr_fix, BEFORE sky),
msaa2x (AA menu 1), upscale (480p wide -> 720p). Common: AQ/governor off,
stock CPU speed, culler on. Other baseline render settings come from the owner.
set_popts is AQ, not the clear switch. Never modify skip decisions for magenta.
The new modes use FINAL frames (after resolve/upscale/HUD); the old hook path
cannot capture MSAA and sees pre-upscale pixels. Full-frame ring holds 3 repeats.
Optional G0 remains coarse occluder depth, never a per-pixel object-ID view.

Outputs: spatial_MODE.png / magenta_MODE.png / temporal_MODE.png; per-take
*_heat.png, defects.json (pixel RGB, previous/clear signatures, optional labelled
absent/present reference classification and BSP centre/eight-neighbour ray hits),
diff_MODE.png (green removed, red added, white common). summary.json records
counts, locations on sky-band/hi-Z boundaries and exact-pair position differences.
--map-file maps/b30.map enables CPU BSP surface/material/vertex IDs + world
triangles, candidates only: models may lie in front. --references DIR accepts
same-camera labelled NPZ per frozen take name.
No-reference crack classification is UNKNOWN, not 'wrong surface colour'.
Previous-frame equality in a frozen capture proves persistence, not stale content.

Legacy dark-pop capture/analysis documentation (retained modes):
camera pans; owner 11-15, b30_battle, the hill in front of the player past the first group of rocks, during the GEAA acceptance pans). A
hw-bridge job like tools/measure/geaa_accept_job.py (it reuses that job's Rig: paused scene loads, the relaunch at the load limit, the GEAA
menu mode, pokes; and tools/aa_eval/sweep_console.HwConsole.live_run: arm a burst, play the route, trigger, fetch burst.json + hNN.raw).

  python3 tools/measure/bug042_pan_job.py BUILD [--scene b30_battle] [--modes off,cpu,f2,f1,lut_cpu] [--rx 9600] [--bursts 2] [--k 20]
                                         [--crop 512x256+384+200] [--no-g0] [--no-mask] [--mask-k 12] [--no-survey] [--max-loads 32] [--tag NAME]
  python3 tools/measure/bug042_pan_job.py --analyse telemetry/bug042/RUN      (re-score a finished capture offline, no console)
  python3 tools/measure/bug042_pan_job.py BUILD --calm --repeat 4 --modes off_spx0,off_spx1 --bursts 1

CALM (task 132): reload the same saved scene before EVERY take, keep game_speed 0 (ticks stopped, rendering continues),
capture a FIXED camera via HwConsole.still. No HREC pan/resume; --rx has no effect. --bursts is independent frozen takes per repeat.
Modes interleave per burst/repeat (A,B,A,B...), with optional line masks after the ordinary bursts. Decoded view tolerances and exact
within-take tick checks reject drift. Paired B - A stats join repeat, burst, tick relative to the frozen start and frame ordinal, with matching
camera/crop metadata; no nearest-tick substitution. --repeat N (default 1) also works with the original live route, without pairing.
Summaries report per-mode repeat-rate mean, min/max, spread (max-min), sample SD, and calm paired deltas/coverage. A calm null result
only excludes render-time flicker at this frozen view; it cannot exclude simulation- or pan-dependent effects.

MODES (each from the SAME saved scene core, AQ off (set_popts 0), governor on, seam_sbud 0, g_slow_pm 1000, GEAA = the AA menu entry + override):
  off      SEAM off: seam src 0 (the GEAA pipeline runs, no line sources: the game's own pixels)      seam_hyb 1
  cpu      forced S-CPU                       seam_hyb 1
  f2       forced S-HYB, all nodes F2 (11/11/10 packed positions + the per-line-end depth class)  seam_hyb 2, seam_hyf 0x200 (no F1)
  f1       forced S-HYB, all nodes F1         seam_hyb 2, seam_hyf 0x100
  lut_cpu  forced S-CPU with the BUG-041 LUT change reverted: seam_sigma = 0.001 (the soft LUT with a tiny sigma = the pre-101 hard LUT: no
           side-blind band, alpha not doubled; there is no exact "hard LUT" poke since task 101 made sigma 0 the band LUT)
  lut_f2   the same on forced S-HYB F2 (optional)
  off_spx0 SEAM off + the task-124 sub-pixel effects cull OFF (spx_on 0: stock decals / particles)    } the BUG-042 A/B of task 124:
  off_spx1 SEAM off + the cull ON (spx_on 3: decals + particles, the build's spx_px band)             } --modes off_spx0,off_spx1
  off_spxd / off_spxp  the cull on decals only / particles only (spx_on 1 / 2): which of the two removes the pops
           (every other mode keeps the build's own spx_on; per take capture.json records the spx counters per frame when the build has spx_cum)
ROUTE: the acceptance job's pan_only path (tools/aa_eval/examples/seam_sweep_scenes.json) SLOWER: the stick at --rx (default 9600 = ~0.55 px /
frame by the HW pan curve, vs 10200 = 1.1 px in the acceptance) and two right / left cycles: idle 20, right 150, left 150, right 150, left 150,
idle 20 ticks. Burst b (b = 0..--bursts-1) triggers at tick 60 + 150 b, 40 ticks into pan segment b (b0 right, b1 left, b2 right, b3 left; the console's
trigger latency moves them a little: burst.json's real ticks are kept). Per GEAA mode one more take with seam_dbg 1 (lines solid magenta, no
blend) at b0's trigger = the LINE MASK. A full-frame still at the start (survey/, survey_crop.png: the crop drawn on the frame) shows whether
the crop covers the hill; if not, run again with --crop WxH+X+Y (render pixels, 720P = screen; w a multiple of 16; the 12 MB ring caps k).
Bursts take src hook+g0 (per frame the culler's occ depth, 256 x 144) when the build allows it; --no-g0 or a refused arm -> hook only.

ANALYSIS (pure; numpy / cv2 imported only here, so the capture runs on the bridge's bare Python too; `--analyse` re-runs it):
  dark pop (frame i) = Y_i < T_DARK (near black) where the motion-compensated neighbours (temporal.register: ECC translation from the yaw /
           pitch prediction, temporal._warp) are LIT and AGREE: the 3x3 MINIMUM (taken before the warp) of Y_{i-1} and of Y_{i+1} (1-frame
           pop) or of Y_{i+2} (2-frame pop, Y_{i+1} dark within 1 px) > T_LIT, both > Y_i + T_DROP, |P - N| < T_AGREE. The 3x3 minimum rejects a dark edge / pixel that a
           sub-pixel misregistration moved; agreement rejects movers. Valid = inside the warp margin, off the first-person weapon.
  dim pop  = the same with only the drop (> T_DIM_DROP, Y_i < 0.5 x neighbours) and no near-black test (a softer class, reported only).
  per mode: pixels and events (8-connected components) per frame, the screen rows (720P y, 8 px bins), a heat map PNG (heat_<mode>.png: the
           pops of every burst over the first frame), on_line = the share of pops on GEAA line pixels (the mask take's magenta, frame matched
           by yaw, registered, dilated 1 px) vs the mask's own area share (enrichment), depth = the pops' occ depth class vs all valid pixels'
           (G0: z = QK / q world units; 'open' = no occluder), mask_mode_pops = dark pops in the mask take off the magenta (blend off).
  verdict per mode (one line): REPRODUCED when events / frame >= MIN_EV and >= RATIO x SEAM off's (+ a floor); else not above SEAM off.
Output: telemetry/bug042/<tag>_<time>/ capture.json (takes, pokes, restore), summary.json, summary.txt, heat_<mode>.png, rows.png,
survey_crop.png, <mode>/b0 b1 mask/ (burst folders).
Exit 0 captured + analysed (whatever the verdicts), 1 a mode's takes failed (partial), 2 setup / usage error, 3 console down (power-cycle +
console-up, then submit again). Every poke changed is restored in a finally (also on a failure)."""
import argparse, itertools, json, math, os, statistics, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.join(MOD, 'tools', 'aa_eval')); sys.path.insert(0, os.path.join(MOD, 'tools', 'measure'))
import geaa_accept_job as GA

MODES = {   # id: (label, seam_src (None = the user's), seam_hyb, seam_hyf (None = the user's), seam_sigma float (None = the user's),
            #      spx_on (None = the build's; task 124))
    'off': ('SEAM off (seam src 0)', 0, 1, None, None, None),
    'cpu': ('forced S-CPU (seam hyb 1)', None, 1, None, None, None),
    'f2': ('forced S-HYB F2 (hyb 2, hyf 0x200)', None, 2, 0x200, None, None),
    'f1': ('forced S-HYB F1 (hyb 2, hyf 0x100)', None, 2, 0x100, None, None),
    'lut_cpu': ('forced S-CPU, BUG-041 LUT reverted (sigma 0.001)', None, 1, None, 0.001, None),
    'lut_f2': ('forced S-HYB F2, BUG-041 LUT reverted (sigma 0.001)', None, 2, 0x200, 0.001, None),
    'off_spx0': ('SEAM off, sub-pixel cull OFF (spx_on 0)', 0, 1, None, None, 0),
    'off_spx1': ('SEAM off, sub-pixel cull ON (spx_on 3)', 0, 1, None, None, 3),
    'off_spxd': ('SEAM off, sub-pixel cull decals only (spx_on 1)', 0, 1, None, None, 1),
    'off_spxp': ('SEAM off, sub-pixel cull particles only (spx_on 2)', 0, 1, None, None, 2)}
SPX_CTR = ('dec_tested', 'dec_skipped', 'ptl_tested', 'ptl_skipped', 'ptl_faded', 'ptl_kept_min', 'frames')   # spx_cum (src/occ_scenery.c, telem)
SPX_BAND = (344, 376)        # BUG-042 HW 11-15: the pops' screen rows (the fight's ground line)
DEFAULT_MODES = 'baseline,interp_off,dynres_native,rtt_off,geaa_off,clr_on,crack_magenta,msaa2x'
AB_MODES = tuple(DEFAULT_MODES.split(',')) + ('upscale',)
for _mode in AB_MODES:
    MODES[_mode] = (_mode, None, 0, None, None, None)
DEFAULT_CROP = '1280x720+0+0'  # full 720p output; 3 frames fit the 12 MB ring, including G0
TRIG0, TRIG_STEP = 60, 150
# detector thresholds (luma 0..1)
T_DARK, T_LIT, T_DROP, T_AGREE, T_DIM_DROP = 0.10, 0.18, 0.12, 0.15, 0.20
MARGIN = 6
MIN_EV, RATIO, FLOOR_EV = 0.25, 3.0, 0.05     # verdict: events / frame >= MIN_EV and >= RATIO x max(SEAM off's, FLOOR_EV)
DEPTH_BINS = (10.0, 30.0, 60.0, 120.0)        # occ depth classes (world units): <10, 10-30, 30-60, 60-120, >=120, open
ROW_BIN = 8
MASK_MATCH_PX = 24.0                          # a mask frame is used for a pop frame when the yaw prediction puts it within this many px


def jload(p):
    with open(p) as f: return json.load(f)


def jdump(o, p, **k):
    with open(p, 'w') as f: json.dump(o, f, **k)


def f2u(x): return struct.unpack('<I', struct.pack('<f', float(x)))[0]


def route(rx, cycles=2):
    """the slow pan: pan_only's shape at stick rx, `cycles` right / left turns -> (segments, ticks)"""
    segs = [{'ticks': 20}] + [s for _ in range(cycles) for s in ({'ticks': 150, 'rx': rx}, {'ticks': 150, 'rx': -rx})] + [{'ticks': 20}]
    return segs, sum(s['ticks'] for s in segs)


def triggers(n): return [TRIG0 + TRIG_STEP * b for b in range(n)]


def fit_k(hw, k, crop, src):
    """the largest k <= k whose ring fits the console's 12 MB cap (hw.burst_check: the console's ARM rules)"""
    for kk in range(int(k), 0, -1):
        try: hw.burst_check(kk, crop, 1, src); return kk
        except hw.HwError as e:
            if 'ring' not in str(e): raise
    raise hw.HwError('crop %s: not even one frame fits the burst ring' % crop)


# ======================================================================================================== the console part
class Rig(GA.Rig):
    """geaa_accept_job's Rig + the burst takes (sweep_console.HwConsole.live_run / still)"""
    def __init__(self, out_rel, out_dir, build):
        GA.Rig.__init__(self, out_rel, build); self.out_rel, self.out_dir = out_rel, out_dir

    def take(self, sub, path_name, ticks, trigger, k, crop, src, lead):
        return self.con.live_run(self.out_rel + '/' + sub, path_name, ticks, trigger, k, crop, lead=lead, src=src)

    def still(self, sub, crop, k=1, src='hook'):
        return self.con.still(self.out_rel + '/' + sub, crop, k, src=src)

    def calm_pose(self): return self.con.calm_pose()

    def u32s(self, sym, n): return self.con.u32s(sym, n)

    def apply_settings(self):
        before = self.u32('telem_applied')
        self.poke('telem_apply_req', '01')
        end = time.monotonic() + 30
        while time.monotonic() < end:
            if self.u32('telem_applied') != before:
                # Application queues a render-mode switch. Wait for it as well.
                if self.u32('g_res_pending') == 0xFFFFFFFF:
                    return
            time.sleep(0.2)
        raise self.SC.Fail('render settings did not apply')

    def settle_frozen(self):
        # ip_fmax may decay after game_speed=0. Allow its 32-frame hold +
        # 1/64-per-frame decay to finish before interpreting persistent pixels.
        start = self.con.presents(); end = time.monotonic()+30
        while self.con.presents()-start < 128:
            if time.monotonic() >= end: raise self.SC.Fail('frozen render settle timed out')
            time.sleep(0.2)

    def freeze_pan(self, path, relative):
        if not self.has('g_b42_stop_tick'): raise self.SC.Fail('build lacks task-149 exact tick stop')
        start = self.tick()
        if relative == 0: return start
        target = start + relative
        self.poke32('g_b42_stop_tick', target)
        try:
            self.play(path)
            end = time.monotonic() + relative/15.0 + 30
            while time.monotonic() < end:
                tick = self.tick()
                if tick >= target:
                    self.pause()
                    if self.tick() != target: raise self.SC.Fail('exact pan stop overshot %d' % target)
                    self.poke('telem_play_on', '00')
                    return start
                time.sleep(0.2)
            raise self.SC.Fail('exact pan stop timed out')
        finally:
            self.poke32('g_b42_stop_tick', 0)



POKES = (('set_popts', 1), ('g_gov_en', 1), ('g_slow_pm', 4), ('seam_hyb', 4), ('seam_hyf', 4), ('seam_src', 4), ('seam_sigma', 4),
         ('seam_sbud', 4), ('seam_dbg', 4), ('set_msaa_sp', 1), ('spx_on', 4),
         ('g_ip_en', 1), ('g_hy_rtt', 1), ('g_popts_mask', 1), ('g_popts_eff', 1), ('g_popts_last', 1),
         ('set_res_sp', 1), ('set_dyn_sp', 1), ('set_occ', 1), ('g_seam_force', 1), ('b42_magenta', 4), ('g_b42_stop_tick', 4))


def read_orig(rig):
    o = {}
    for sym, n in POKES:
        if rig.has(sym): o[sym] = rig.u8(sym) if n == 1 else rig.u32(sym)
    return o


def apply_mode(rig, mode, orig, dbg=0):
    """the mode's pokes (+ the fixed ones); returns what was written"""
    if mode in AB_MODES:
        needed = ['g_ip_en', 'g_hy_rtt', 'g_popts_mask', 'g_popts_last', 'set_res_sp', 'set_dyn_sp', 'g_seam_force']
        if mode == 'crack_magenta': needed.append('b42_magenta')
        missing = [k for k in needed if k not in orig]
        if missing: raise rig.SC.Fail('mode %s missing controls: %s' % (mode, missing))
        w = {k: orig[k] for k in needed}
        w.update(set_popts=0, g_gov_en=0, g_slow_pm=1000, seam_dbg=0, seam_sbud=0,
                 g_ip_en=0 if mode == 'interp_off' else orig['g_ip_en'],
                 g_hy_rtt=0 if mode == 'rtt_off' else orig['g_hy_rtt'],
                 g_popts_mask=orig['g_popts_mask'] & (~1 if mode == 'clr_on' else 255),
                 g_popts_last=255, set_msaa_sp=1 if mode == 'msaa2x' else 0 if mode == 'geaa_off' else orig['set_msaa_sp'],
                 g_seam_force=0)
        if 'set_occ' in orig: w['set_occ'] = 1
        if 'b42_magenta' in orig: w['b42_magenta'] = int(mode == 'crack_magenta')
        if mode == 'dynres_native': w.update(set_res_sp=3, set_dyn_sp=0)
        if mode == 'upscale': w.update(set_res_sp=2, set_dyn_sp=0)
        sizes = dict(POKES)
        for sym, v in w.items():
            if sym in orig: rig.poke(sym, int(v).to_bytes(sizes.get(sym, 4), 'little').hex())
        rig.apply_settings()
        return w
    _, src, hyb, hyf, sig, spx = MODES[mode]
    w = {'set_popts': 0, 'g_gov_en': 1, 'g_slow_pm': 1000, 'seam_sbud': 0, 'seam_dbg': dbg, 'seam_hyb': hyb,
         'seam_src': orig['seam_src'] if src is None else src,
         'seam_hyf': orig['seam_hyf'] if hyf is None else hyf,
         'seam_sigma': orig['seam_sigma'] if sig is None else f2u(sig)}
    if 'spx_on' in orig: w['spx_on'] = orig['spx_on'] if spx is None else spx
    for sym, v in w.items():
        if sym not in orig: continue
        if sym in ('set_popts', 'g_gov_en'): rig.poke(sym, '%02x' % v)
        else: rig.poke32(sym, v)
    return {k: v for k, v in w.items() if k in orig}


def restore(rig, orig, log=print):
    """geaa_accept_job.restore (seam_hyb, g_slow_pm, seam_sbud, seam_dbg, set_popts, g_gov_en, g_seam_force, the AA menu) + this job's own
    (seam_src, seam_hyf, seam_sigma, spx_on)"""
    done = GA.restore(rig, orig, log)
    for sym in ('seam_src', 'seam_hyf', 'seam_sigma', 'spx_on'):
        if orig.get(sym) is None: continue
        try: rig.poke32(sym, orig[sym]); done[sym] = orig[sym]
        except Exception as e: done[sym] = 'FAILED %s' % e; log('restore %s failed: %s' % (sym, e))
    sizes = dict(POKES)
    for sym in ('g_b42_stop_tick', 'b42_magenta', 'g_ip_en', 'g_hy_rtt', 'g_popts_mask',
                'set_res_sp', 'set_dyn_sp', 'set_occ', 'set_msaa_sp', 'g_seam_force'):
        if sym not in orig: continue
        try:
            rig.poke(sym, int(orig[sym]).to_bytes(sizes[sym], 'little').hex()); done[sym] = orig[sym]
        except Exception as e: done[sym] = 'FAILED %s' % e
    if 'g_popts_last' in orig:
        try:
            rig.poke('g_popts_last', 'ff'); rig.apply_settings()
            rig.poke('g_popts_last', '%02x' % orig['g_popts_last'])
            done['g_popts_last'] = orig['g_popts_last']
        except Exception as e: done['apply_settings'] = 'FAILED %s' % e
    return done


def spx_reset(rig):
    """task 124: zero the cumulative spx counters before a take (telem builds with spx_cum)"""
    if rig.has('spx_cum'): rig.poke('spx_cum', bytes(4 * len(SPX_CTR)).hex())


def spx_read(rig):
    """the take's spx counters per frame ({} when the build has none); includes the route's idle frames and the reloads"""
    if not rig.has('spx_cum'): return {}
    v = rig.u32s('spx_cum', len(SPX_CTR)); fr = max(v[-1], 1)
    out = {k: round(x / float(fr), 2) for k, x in zip(SPX_CTR[:-1], v[:-1])}; out['frames'] = v[-1]
    return out


def take_plan(modes, a, k, mk):
    """Interleave A,B,A,B for each frozen window; keep the original live order by default."""
    for rep in range(a.repeat):
        normal = ([('f%04d' % t, t, k, True) for t in range(0, a.freeze_end+1, a.freeze_step)]
                  if getattr(a, 'freeze_step', 0) else [('b%d' % b, t, k, True) for b, t in enumerate(triggers(a.bursts))])
        masks = [(m, ('mask', TRIG0, mk, False)) for m in modes if not a.no_mask and MODES[m][1] != 0 and m not in AB_MODES]
        items = ([(m, p) for p in normal for m in modes] + masks if a.calm else
                 [(m, p) for m in modes for p in normal + [p for mm, p in masks if mm == m]])
        for mode, (name, trig, kk, g0) in items:
            sub = '%s/%s' % (mode, name)
            if a.repeat > 1: sub = 'r%03d/%s' % (rep, sub)
            yield rep, mode, name, trig, kk, g0, sub


# Absolute per-component tolerances, no relative tolerance (large world coordinates
# must not buy more drift). Position: float32 + hw.player's 6-decimal rounding,
# <= 0.000174 units in 3D, ~0.014 px at 10 units with f=806 px. Angular/FOV:
# 1e-5 rad ~0.008 px; forward/up component error <=1e-5 is also subpixel.
# These absorb representation noise, not visible smoothing or a simulation step.
VIEW_TOL = dict(camera=1e-4, player=1e-4, yaw=1e-5, pitch=1e-5,
                forward=1e-5, up=1e-5, fov=1e-5)
BURST_TOL = dict(yaw=1e-5, pitch=1e-5)


def view_differences(reference, reload, burst=False, across_load=False):
    """Return all differences (including tolerated/ignored ones), never raw-dict equality.
    Ticks are exact within a take. Across loads their epoch and timer words are
    diagnostic only: a paused capture has no route; live HREC timing is unchanged.
    """
    tolerances = BURST_TOL if burst else VIEW_TOL
    exact = ('tick', 'x', 'y', 'rw', 'rh') if burst else ('map', 'build', 'bsp', 'tick')
    diffs = []
    def compare(field, a, b, tol, ignored=False, angle=False):
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == len(b):
            for i, (av, bv) in enumerate(zip(a, b)): compare('%s.%d' % (field, i), av, bv, tol, ignored)
            return
        valid = a is not None and b is not None
        if tol or field in ('tick', 'bsp', 'x', 'y', 'rw', 'rh'):
            valid = valid and isinstance(a, (int, float)) and isinstance(b, (int, float))
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            valid = valid and math.isfinite(a) and math.isfinite(b)
            delta = b - a if valid else None
            if angle and valid: delta = (delta + math.pi) % (2 * math.pi) - math.pi
        else: delta = None
        accepted = valid and (abs(delta) <= tol if delta is not None else a == b)
        if a != b or not valid:
            diffs.append(dict(field=field, reference=a, reload=b, delta=delta,
                              tolerance=tol, policy='diagnostic only' if ignored else 'compare',
                              accepted=(valid if field == 'tick' else True) if ignored else accepted))
    for field in tuple(tolerances) + exact:
        a, b = reference.get(field), reload.get(field)
        tol = tolerances.get(field, 0)
        ignored = across_load and field == 'tick'
        if field in ('camera', 'player', 'forward', 'up'):
            if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)) or len(a) != 3 or len(b) != 3:
                diffs.append(dict(field=field, reference=a, reload=b, delta=None, tolerance=tol,
                                  policy='compare', accepted=False)); continue
            for i, (av, bv) in enumerate(zip(a, b)): compare('%s.%s' % (field, 'xyz'[i]), av, bv, tol)
        else: compare(field, a, b, tol, ignored, angle=field == 'yaw')
    if not burst:
        # Do not accidentally turn new mod bookkeeping into an equality guard.
        for field in sorted((reference.keys() | reload.keys()) - (tolerances.keys() | set(exact))):
            compare(field, reference.get(field), reload.get(field), 0, ignored=True)
    return diffs


def frozen_take(rig, sub, k, crop, src, reference, checks=None, log=print):
    """Sample every take at the same point: after goto's 60-Present wait, before arm.
    Establish the reference only after a complete, validated capture. Preserve
    failed checks too so capture.json / offline summary explain each rejection.
    """
    checks = checks if checks is not None else []
    def check(phase, ref, actual, **kw):
        diffs = view_differences(ref, actual, **kw)
        ok = all(d['accepted'] for d in diffs)
        checks.append(dict(phase=phase, ok=ok, reference=ref, reload=actual, differences=diffs))
        if diffs: log('   calm %s: %s' % (phase, json.dumps(diffs, sort_keys=True)))
        if not ok: raise rig.SC.Fail('calm core/pose drift %s: %s' % (phase, json.dumps(diffs, sort_keys=True)))
    before = rig.calm_pose()
    check('reload' if reference is not None else 'reference', reference if reference is not None else before,
          before, across_load=True)
    d = rig.still(sub, crop, k, src=src)
    check('during capture', before, rig.calm_pose())
    j = jload(os.path.join(d, 'burst.json'))
    frames = j['frames']
    fields = ('tick', 'yaw', 'pitch', 'x', 'y', 'rw', 'rh')
    if len(frames) != k or any(any(f.get(s) is None for s in fields) for f in frames):
        raise rig.SC.Fail('calm burst incomplete or missing tick/camera metadata')
    pose = {s: frames[0][s] for s in fields}
    # Burst yaw/pitch are rounded to 6 decimals by the console's JSON writer.
    check('burst start', dict(pose, **{s: before[s] for s in ('tick', 'yaw', 'pitch')}), pose, burst=True)
    for i, frame in enumerate(frames):
        check('within burst frame %d' % i, pose, {s: frame[s] for s in fields}, burst=True)
    return d, {'frozen': True, 'pose': pose, 'reference': before,
               'sample_phase': 'post_load_60_presents_pre_arm'}, reference if reference is not None else before


def capture(rig, a, out_dir, log=print):
    """every mode's takes on the console -> the capture record (capture.json). Restores every poke in a finally."""
    cap = {'build': a.build, 'scene': a.scene, 'modes': a.modes, 'rx': a.rx, 'crop': a.crop, 'time': time.strftime('%Y-%m-%d %H:%M:%S'),
           'calm': a.calm, 'calm_pan': getattr(a, 'calm_pan', False), 'freeze_step': getattr(a, 'freeze_step', 0),
           'map_file': getattr(a, 'map_file', None), 'references': getattr(a, 'references', None), 'repeat': a.repeat, 'takes': [], 'errors': []}
    if a.calm: cap['calm_policy'] = dict(view_tolerances=VIEW_TOL, burst_tolerances=BURST_TOL,
                                      sample_phase='post_load_60_presents_pre_arm',
                                      tick='exact within take; relative to frozen start for pairing; diagnostic across loads')
    GA.retry_result(rig, cap)
    sc_all = GA.jload(GA.SCENES); sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(a.scene) or {}))
    segs, ticks = route(a.rx)
    import sweep_console as SC
    data = None; pfile = 'b42_route.inp'
    if not a.calm or getattr(a, 'freeze_step', 0):
        bad = SC.dead_sticks(segs)
        if bad: raise SystemExit('route: sticks inside the dead zone %s' % bad[:3])
        data = SC.hrec(segs, 'bug042 slow pan rx %d' % a.rx)
    cap['route'] = None if a.calm and not getattr(a, 'freeze_step', 0) else {'segments': segs, 'ticks': ticks, 'triggers': triggers(a.bursts)}
    modes = [m.strip() for m in a.modes.split(',') if m.strip()]
    orig = {}; lead = []; use_g0 = not a.no_g0; reference = None; references = {}
    try:
        rig.goto(a.scene, sc, a.max_loads)
        orig = read_orig(rig); cap['orig'] = orig
        missing = [s for s in ('seam_hyb', 'seam_hyf', 'seam_src', 'seam_dbg', 'g_slow_pm') if s not in orig]
        if missing: raise SystemExit('build %s lacks %s (not a task-100+ telem build)' % (a.build, ', '.join(missing)))
        if 'seam_sigma' not in orig and any(MODES[m][4] is not None for m in modes):
            cap['errors'].append('no seam_sigma on this build: the lut_* modes are skipped'); modes = [m for m in modes if MODES[m][4] is None]
        if 'spx_on' not in orig and any(MODES[m][5] is not None for m in modes):
            cap['errors'].append('no spx_on on this build (pre task 124): the off_spx* modes are skipped'); modes = [m for m in modes if MODES[m][5] is None]
        if not modes: raise SystemExit('build supports none of the requested modes')
        cap['supported_modes'] = modes
        if not a.calm or getattr(a, 'freeze_step', 0): rig.upload(pfile, data)
        if not any(m in AB_MODES for m in modes): rig.seam_mode()
        hw = rig.hw
        image_src = 'final' if any(m in AB_MODES for m in modes) else 'hook'
        k = fit_k(hw, a.k, a.crop, image_src+'+g0' if use_g0 else image_src)
        if k < a.k: cap['errors'].append('k %d -> %d (the 12 MB burst ring at crop %s%s)' % (a.k, k, a.crop, ' + G0' if use_g0 else ''))
        if k < 2: raise SystemExit('crop leaves fewer than 2 frozen repeats in the ring')
        cap['k'] = k; mk = min(a.mask_k, fit_k(hw, a.mask_k, a.crop, 'hook'))
        if not a.no_survey:
            try:
                apply_mode(rig, modes[0], orig); rig.still('survey', '1280x720', 1, src=image_src); cap['survey'] = 'survey'
            except rig.SC.Fail as e: cap['errors'].append('survey still failed: %s' % e)
        for rep, mode, name, trig, kk, g0, sub in take_plan(modes, a, k, mk):
            rec = {'mode': mode, 'take': name, 'repeat': rep, 'dir': sub, 'trigger': None if a.calm else trig, 'k': kk}
            log('== repeat %d %s %s (%s, k %d)' % (rep, mode, name, 'frozen' if a.calm else 'trigger %d' % trig, kk))
            try:
                def take_phase(attempt):
                    nonlocal use_g0, reference
                    rec.clear(); rec.update(mode=mode, take=name, repeat=rep, dir=sub, trigger=None if a.calm else trig, k=kk)
                    if rig.has('g_b42_stop_tick'): rig.poke32('g_b42_stop_tick', 0)
                    rig.goto(a.scene, sc, a.max_loads)
                    if rig.has('g_b42_stop_tick'): rig.poke32('g_b42_stop_tick', 0)
                    if mode not in AB_MODES: rig.seam_mode()
                    rec['pokes'] = apply_mode(rig, 'baseline' if getattr(a, 'freeze_step', 0) else mode, orig, dbg=1 if name == 'mask' else 0)
                    start_pose = rig.calm_pose() if getattr(a, 'calm_pan', False) or getattr(a, 'freeze_step', 0) else None
                    if start_pose is not None:
                        diffs = view_differences(cap.setdefault('start_reference', start_pose), start_pose, across_load=True)
                        if not all(d['accepted'] for d in diffs): raise rig.SC.Fail('pan start pose drift: %s' % diffs)
                        rec['start_tick'] = start_pose['tick']
                    if getattr(a, 'freeze_step', 0):
                        # All modes run the SAME baseline simulation/input route; A/B only at the frozen pose.
                        apply_mode(rig, 'baseline', orig)
                        rec['start_tick'] = rig.freeze_pan(pfile, trig)
                        rec['pokes'] = apply_mode(rig, mode, orig)
                        rec['relative_tick'] = trig
                    spx_reset(rig)
                    ld = sorted(lead)[len(lead) // 2] if lead else 0.0
                    src = image_src+'+g0' if g0 and use_g0 else image_src
                    def run_take():
                        nonlocal reference
                        if a.calm:
                            if mode in AB_MODES: rig.settle_frozen()
                            d, info, ref = frozen_take(rig, sub, kk, a.crop, src, references.get(trig) if getattr(a, 'freeze_step', 0) else reference,
                                                            rec.setdefault('calm_checks', []), log)
                            if getattr(a, 'freeze_step', 0): references[trig] = ref
                            else: reference = ref
                            return d, info
                        return rig.take(sub, pfile, ticks, trig, kk, a.crop, src, ld)
                    try: d, info = run_take()
                    except rig.SC.Fail as e:
                        if '+g0' not in src or 'arm' not in str(e): raise
                        use_g0 = False; cap['errors'].append('G0 burst refused (%s): image only from here' % e); src = image_src
                        rig.goto(a.scene, sc, a.max_loads)
                        if rig.has('g_b42_stop_tick'): rig.poke32('g_b42_stop_tick', 0)
                        if mode not in AB_MODES: rig.seam_mode()
                        if getattr(a, 'freeze_step', 0):
                            apply_mode(rig, 'baseline', orig); rec['start_tick'] = rig.freeze_pan(pfile, trig)
                        apply_mode(rig, mode, orig, dbg=1 if name == 'mask' else 0)
                        spx_reset(rig); d, info = run_take()
                    rec.update(src=src, info=info)
                    rec['effective'] = {sym: rig.u32(sym) for sym in
                                        ('g_res_cur', 'g_res_W', 'g_res_H', 'g_ir', 'g_res_msidx', 'g_clr_color', 'g_res_last_hr', 'occ_sky_res', 'ovf_sky_n', 'ovf_sky_keep') if rig.has(sym)}
                    rec['effective'].update({sym: rig.u8(sym) for sym in
                                             ('g_rtt_on', 'g_hy_rtt', 'g_ip_en', 'g_popts_eff', 'g_occ_on', 'g_sky_skip_now') if rig.has(sym)})
                    if mode == 'rtt_off' and not rec['effective'].get('g_ir', 0): rec['note'] = 'RTT inactive at native size; repeat from an owner upscale/dynamic baseline'
                    if mode == 'dynres_native' and any(rec['effective'].get(k) != v for k, v in [('g_ir', 0), ('g_res_W', 1280), ('g_res_H', 720), ('g_res_cur', 3)]):
                        raise rig.SC.Fail('native mode still stretches: %s' % rec['effective'])
                    sp = spx_read(rig)
                    if sp: rec['spx'] = sp
                    if info.get('burst_tick0') is not None and info.get('sent_at') is not None: lead.append(info['burst_tick0'] - info['sent_at'])
                GA.run_phase(rig, sub, take_phase, log)
            except rig.SC.Down: raise
            except rig.SC.Fail as e:
                rec['error'] = str(e); cap['errors'].append('%s %s: %s' % (mode, name, e)); log('   failed: %s' % e)
                try: rig.pause()
                except Exception: pass
            cap['takes'].append(rec); jdump(cap, os.path.join(out_dir, 'capture.json'), indent=1, default=str)
    except rig.SC.Down as e:
        cap['aborted'] = 'console down: %s' % e; log(cap['aborted'])
    except rig.SC.Fail as e:
        cap['error'] = str(e); log('setup failed: %s' % e)
    finally:
        cap['restore'] = restore(rig, orig, log) if orig else {}
        jdump(cap, os.path.join(out_dir, 'capture.json'), indent=1, default=str)
    return cap


# ======================================================================================================== the analysis (numpy / cv2)
def _np():
    import numpy as np, cv2, common as C, temporal as TP, burstscore as BS
    return np, cv2, C, TP, BS


def load_take(d):
    """(frames float HxWx3 RGB, burst.json, [G0 dict or None per frame])"""
    np, cv2, C, TP, BS = _np()
    j = jload(os.path.join(d, 'burst.json'))
    if j['frames'] and 'hook' not in j['frames'][0]:
        fr = []
        for f in j['frames']:
            b = np.fromfile(os.path.join(d, f['final']), np.uint8).reshape(j['h'], j['pitch']//4, 4)
            fr.append(b[:, :j['w'], :3][..., ::-1].astype(np.float32)/255.)
    else: fr, j = BS.load_burst(d)
    g0 = []
    for f in j['frames']:
        p = os.path.join(d, f['g0']) if f.get('g0') else None
        if p and os.path.exists(p):
            import g0_register as G
            try: g0.append(G.read_g0(p)); continue
            except ValueError: pass
        g0.append(None)
    return fr, j, g0


def detect(frames, meta=None, crop_c=None, weapon=None, exclude=None):
    """the dark-pop maps of one burst: {i: {'dark': bool map, 'dim': bool map, 'valid': bool map}} for i = 1..K-2, + info (registration).
    exclude: optional per-frame bool maps not scored (the mask take's magenta)"""
    np, cv2, C, TP, BS = _np()
    K = len(frames); ys = [C.luma(f).astype(np.float32) for f in frames]; h, w = ys[0].shape
    crop_c = crop_c or (w / 2.0, h / 2.0)
    k3 = np.ones((3, 3), np.uint8); Hs = {}; info = {'reg_fail': 0, 'shift_px': []}
    def H(j, i):
        if (j, i) not in Hs:
            Hs[(j, i)] = TP.register(frames[j], frames[i], TP.predict(meta, j, i, crop_c))
            if Hs[(j, i)] is None: info['reg_fail'] += 1
            elif j == i - 1: info['shift_px'].append(float(np.hypot(*TP._t_of(Hs[(j, i)]))))
        return Hs[(j, i)]
    ers = [cv2.erode(y, k3) for y in ys]                 # (3x3 minimum BEFORE the warp: a black pixel of a neighbour stays black within 1 px)
    def onto(j, i):
        Hm = H(j, i)
        return None if Hm is None else (TP._warp(ys[j], Hm, lin=True), Hm, TP._warp(ers[j], Hm, lin=True))
    inner = np.zeros((h, w), bool); inner[MARGIN:h - MARGIN, MARGIN:w - MARGIN] = True
    scope = ~weapon if weapon is not None else np.ones((h, w), bool)
    out = {}
    for i in range(1, K - 1):
        a = onto(i - 1, i)
        if a is None: continue
        P, Ha, Pm = a; y = ys[i]
        dark = np.zeros((h, w), bool); dim = np.zeros((h, w), bool); valid = None
        for g in (1, 2):
            if i + g >= K: continue
            b = onto(i + g, i)
            if b is None: continue
            N, Hb, Nm = b
            sh = max(np.abs(TP._t_of(Ha)).max(), np.abs(TP._t_of(Hb)).max())
            bd = np.zeros((h, w), bool); m_ = int(np.ceil(sh)) + MARGIN; bd[m_:h - m_, m_:w - m_] = True
            v = inner & bd & scope
            if exclude is not None: v &= ~C.dilate(exclude[i], 1)
            agree = np.abs(P - N) < T_AGREE
            lo = np.minimum(Pm, Nm)
            hit = (y < T_DARK) & (Pm > T_LIT) & (Nm > T_LIT) & (lo > y + T_DROP) & agree & v
            dhit = (lo > y + T_DIM_DROP) & (y < 0.5 * lo) & agree & v
            if g == 2:                                   # a 2-frame pop: frame i + 1 dark at the same place too (counted at its first frame)
                n1 = onto(i + 1, i)
                if n1 is None: continue
                hit &= n1[2] < T_DARK; dhit &= n1[2] < 0.5 * lo
            dark |= hit; dim |= dhit; valid = v if valid is None else (valid | v)
        if valid is not None: out[i] = {'dark': dark, 'dim': dim, 'valid': valid}
    info['frames'] = K; info['scored'] = len(out)
    info['shift_px_mean'] = round(float(np.mean(info['shift_px'])), 3) if info['shift_px'] else None; del info['shift_px']
    return out, info


def _events(m):
    np, cv2, C, TP, BS = _np()
    if not m.any(): return 0
    return int(cv2.connectedComponents(m.astype(np.uint8), connectivity=8)[0] - 1)


def mask_for(frame, meta_i, mask_take, crop_c):
    """the GEAA line mask on `frame`: the mask take's frame nearest in yaw (within MASK_MATCH_PX by the prediction), registered onto it,
    its magenta dilated 1 px; None when no mask frame is near enough / registration fails"""
    np, cv2, C, TP, BS = _np()
    mfr, mj = mask_take[0], mask_take[1]
    best = None
    for j, mm in enumerate(mj['frames']):
        if mm.get('yaw') is None or meta_i.get('yaw') is None: d = abs((mm.get('tick') or 0) - (meta_i.get('tick') or 0)) * 0.6
        else:
            dy = (mm['yaw'] - meta_i['yaw'] + np.pi) % (2 * np.pi) - np.pi
            d = float(np.hypot(dy, (mm.get('pitch') or 0) - (meta_i.get('pitch') or 0))) * TP.F_PX
        if best is None or d < best[0]: best = (d, j)
    if best is None or best[0] > MASK_MATCH_PX: return None
    j = best[1]
    Hm = TP.register(mfr[j], frame, TP.predict([mj['frames'][j], meta_i], 0, 1, crop_c))
    if Hm is None: return None
    mg = C.magenta(mfr[j]).astype(np.float32)
    return C.dilate(TP._warp(mg, Hm, lin=True) > 0.5, 1)


def depth_class(z):
    if z is None: return 'open'
    for k, b in enumerate(DEPTH_BINS):
        if z < b: return '<%g' % b if k == 0 else '%g-%g' % (DEPTH_BINS[k - 1], b)
    return '>=%g' % DEPTH_BINS[-1]


DEPTH_NAMES = ['<%g' % DEPTH_BINS[0]] + ['%g-%g' % (DEPTH_BINS[k - 1], DEPTH_BINS[k]) for k in range(1, len(DEPTH_BINS))] + ['>=%g' % DEPTH_BINS[-1], 'open']


def depth_hist(g, ys, xs, ox, oy, rw, rh):
    """occ depth classes of the pixels (ys, xs) of a crop at (ox, oy) in a rw x rh render target -> {class: n}"""
    np = _np()[0]
    occ = g['occ']; qk = g['qk']; W = g.get('W') or rw; Hh = g.get('H') or rh
    tx = np.clip(((xs + ox) * 256.0 / W).astype(int), 0, 255); ty = np.clip(((ys + oy) * 144.0 / Hh).astype(int), 0, 143)
    q = occ[ty, tx].astype(np.float64)
    out = dict.fromkeys(DEPTH_NAMES, 0)
    z = np.where(q > 0, qk / np.maximum(q, 1), np.inf)
    out['open'] = int((q == 0).sum())
    for k, name in enumerate(DEPTH_NAMES[:-1]):
        lo = DEPTH_BINS[k - 1] if k else 0.0; hi = DEPTH_BINS[k] if k < len(DEPTH_BINS) else np.inf
        out[name] = int(((z >= lo) & (z < hi) & (q > 0)).sum())
    return out


def analyse_mode(takes, mask_take=None):
    """takes: [(frames, burst.json, g0 list)] of one mode -> the mode's metrics + its heat map (crop-sized counts) + the first frame"""
    np, cv2, C, TP, BS = _np()
    h, w = takes[0][0][0].shape[:2]
    heat = np.zeros((h, w), np.float32); rows = {}; dark_px = dim_px = events = frames = 0
    on_line = with_mask = mask_area = mask_valid = 0; dep = dict.fromkeys(DEPTH_NAMES, 0); dep_all = dict.fromkeys(DEPTH_NAMES, 0)
    infos = []; per_frame = []
    for take_index, (fr, j, g0) in enumerate(takes):
        meta, cc, wm = TP.burst_args(j, fr[0].shape)
        f0 = j['frames'][0]; ox, oy = f0.get('x', 0), f0.get('y', 0); rw, rh = f0.get('rw', 1280), f0.get('rh', 720)
        maps, info = detect(fr, meta, cc, wm); infos.append(info)
        for i, m in sorted(maps.items()):
            d = m['dark']; n = int(d.sum()); ev = _events(d)
            dark_px += n; dim_px += int(m['dim'].sum()); events += ev; frames += 1; heat += d
            per_frame.append({'tick': meta[i].get('tick'), 'take_index': take_index, 'frame_index': i,
                              'pose': {s: meta[i].get(s) for s in ('yaw', 'pitch', 'x', 'y', 'rw', 'rh')},
                              'dark_px': n, 'events': ev, 'dim_px': int(m['dim'].sum())})
            ys_, xs_ = np.nonzero(d)
            for yy in ys_: b = int((yy + oy) // ROW_BIN * ROW_BIN); rows[b] = rows.get(b, 0) + 1
            if mask_take is not None:
                lm = mask_for(fr[i], meta[i], mask_take, cc)
                if lm is not None:
                    with_mask += n; on_line += int((d & lm).sum()); mask_area += int((lm & m['valid']).sum()); mask_valid += int(m['valid'].sum())
            g = g0[i] if i < len(g0) else None
            if g is not None and g.get('valid', 1):
                for k_, v in depth_hist(g, ys_, xs_, ox, oy, rw, rh).items(): dep[k_] += v
                vy, vx = np.nonzero(m['valid'][::4, ::4])
                for k_, v in depth_hist(g, vy * 4, vx * 4, ox, oy, rw, rh).items(): dep_all[k_] += v
    r = {'frames_scored': frames, 'dark_px': dark_px, 'dark_events': events, 'dim_px': dim_px,
         'events_per_frame': round(events / float(frames), 3) if frames else None,
         'dark_px_per_frame': round(dark_px / float(frames), 2) if frames else None,
         'dim_px_per_frame': round(dim_px / float(frames), 2) if frames else None,
         'rows': {str(k): v for k, v in sorted(rows.items())}, 'per_frame': per_frame, 'registration': infos}
    if rows:
        allr = sorted(y for y, v in rows.items() for _ in range(v)); r['row_p10_p50_p90'] = [allr[int(q * (len(allr) - 1))] for q in (0.1, 0.5, 0.9)]
    if mask_take is not None:
        r['line'] = {'pops_with_mask': with_mask, 'on_line': on_line, 'on_line_frac': round(on_line / float(with_mask), 3) if with_mask else None,
                     'mask_area_frac': round(mask_area / float(mask_valid), 4) if mask_valid else None}
        lf = r['line']; lf['enrichment'] = round(lf['on_line_frac'] / lf['mask_area_frac'], 1) if lf['on_line_frac'] is not None and lf['mask_area_frac'] else None
        mm, mi = detect(mask_take[0], TP.burst_args(mask_take[1], mask_take[0][0].shape)[0], TP.burst_args(mask_take[1], mask_take[0][0].shape)[1],
                        TP.burst_args(mask_take[1], mask_take[0][0].shape)[2], exclude=[C.magenta(f) for f in mask_take[0]])
        r['mask_mode'] = {'frames_scored': len(mm), 'events_per_frame': round(sum(_events(v['dark']) for v in mm.values()) / float(len(mm)), 3) if mm else None,
                          'mask_px_mean': round(float(np.mean([C.magenta(f).sum() for f in mask_take[0]])), 1)}
    if sum(dep_all.values()):
        tot, tall = float(sum(dep.values())) or 1.0, float(sum(dep_all.values()))
        r['depth'] = {'pops': {k: round(v / tot, 3) for k, v in dep.items()}, 'all_valid': {k: round(v / tall, 3) for k, v in dep_all.items()}, 'pops_n': sum(dep.values()),
                      '_doc': 'the culler occ depth (G0, 256 x 144, coarse: occluders only) at each pop vs at every valid pixel; z world units'}
    return r, heat, takes[0][0][0]


def band_px(r):
    """dark pop pixels per scored frame inside the BUG-042 band (screen rows SPX_BAND, 8-row bins)"""
    if not r.get('frames_scored'): return None
    n = sum(v for k, v in (r.get('rows') or {}).items() if SPX_BAND[0] <= int(k) + ROW_BIN - 1 and int(k) <= SPX_BAND[1])
    return round(n / float(r['frames_scored']), 2)


def verdicts(res):
    """one line per mode + the attribution hints"""
    M = res['modes']; base = (M.get('off') or {}).get('events_per_frame')
    out = {}
    for mode, r in M.items():
        if r.get('error') and r.get('events_per_frame') is None: out[mode] = '%s: NOT MEASURED (%s)' % (mode, r['error']); continue
        e = r.get('events_per_frame')
        if e is None: out[mode] = '%s: NOT MEASURED (no scored frames)' % mode; continue
        txt = '%s: %.2f dark pops / frame (%s px / frame, %d frames)' % (mode, e, r['dark_px_per_frame'], r['frames_scored'])
        ln = r.get('line') or {}
        if ln.get('on_line_frac') is not None: txt += ', %d %% on GEAA lines (lines cover %.1f %%, x%s)' % (100 * ln['on_line_frac'], 100 * (ln['mask_area_frac'] or 0), ln.get('enrichment'))
        dp = (r.get('depth') or {}).get('pops')
        if dp and r['depth']['pops_n']:
            far = lambda q: round(100 * (q.get('60-120', 0) + q.get('>=120', 0) + q.get('open', 0)))
            txt += ', far (occ z >= 60 / open) %d %% (of all valid pixels %d %%)' % (far(dp), far(r['depth']['all_valid']))
        if r.get('row_p10_p50_p90'): txt += ', rows %d..%d (median %d)' % (r['row_p10_p50_p90'][0], r['row_p10_p50_p90'][2], r['row_p10_p50_p90'][1])
        if mode == 'off': r['reproduced'] = e >= MIN_EV; tag = 'PRESENT WITH SEAM OFF (not GEAA: the game / texture)' if r['reproduced'] else 'baseline'
        elif mode in AB_MODES: tag = 'legacy dark-pop diagnostic; use PRIMARY spatial / magenta evidence'
        elif mode.startswith('off_spx'): r['band_px_per_frame'] = band_px(r); tag = 'A/B (sub-pixel cull %s), band rows %d..%d: %s px / frame' % (
            {'off_spx0': 'off', 'off_spx1': 'on', 'off_spxd': 'decals only', 'off_spxp': 'particles only'}[mode], SPX_BAND[0], SPX_BAND[1], r['band_px_per_frame'])
        else:
            ref = max(base if base is not None else 0.0, FLOOR_EV)
            r['reproduced'] = e >= MIN_EV and e >= RATIO * ref
            r['vs_off'] = round(e / ref, 1)
            tag = ('REPRODUCED (%.1f x SEAM off)' % r['vs_off']) if r['reproduced'] else 'not above SEAM off (%.1f x)' % r['vs_off']
        out[mode] = '%s -> %s' % (txt, tag)
    rep = [m for m, r in M.items() if r.get('reproduced') and m != 'off']
    hints = []
    a0, a1 = M.get('off_spx0') or {}, M.get('off_spx1') or {}
    if a0.get('events_per_frame') is not None and a1.get('events_per_frame') is not None:
        e0, e1 = a0['events_per_frame'], a1['events_per_frame']; b0, b1 = a0.get('band_px_per_frame'), a1.get('band_px_per_frame')
        drop = lambda x, y: ('%+d %%' % round(100.0 * (y - x) / x)) if x else 'n/a'
        res_ = 'the cull REMOVES the pops (BUG-042 = sub-pixel effects)' if e1 <= 0.5 * e0 and e0 >= MIN_EV else \
               'pops not reduced: NOT (only) sub-pixel decals / particles' if e0 >= MIN_EV else 'too few pops with the cull off to judge'
        hints.append('task 124 A/B (SEAM off): %.2f -> %.2f dark pops / frame (%s); band %s -> %s px / frame (%s): %s' % (
            e0, e1, drop(e0, e1), b0, b1, drop(b0 or 0, b1 or 0), res_))
        for m_, what in (('off_spxd', 'decals'), ('off_spxp', 'particles')):
            if (M.get(m_) or {}).get('events_per_frame') is not None:
                hints.append('task 124 %s only: %.2f dark pops / frame (%s vs cull off)' % (what, M[m_]['events_per_frame'], drop(e0, M[m_]['events_per_frame'])))
    if (M.get('off') or {}).get('reproduced'): hints.append('pops with SEAM off: not (only) GEAA')
    if rep:
        if 'f2' in rep and 'f1' in M and 'f1' not in rep: hints.append('F2 only (not F1): the F2 11/11/10 packed positions / per-line-end depth class')
        if 'cpu' in rep and 'f2' in rep: hints.append('both S-CPU and S-HYB: the common line path (depth pull / LUT / blend fetch)')
        if 'cpu' in rep and 'f2' in M and 'f2' not in rep: hints.append('S-CPU only')
        for lut, path in (('lut_cpu', 'cpu'), ('lut_f2', 'f2')):
            if path in rep and lut in M and lut not in rep: hints.append('%s gone with the BUG-041 LUT reverted (%s): the 101 LUT band' % (path, lut))
            if path in rep and lut in rep: hints.append('%s stays with the LUT reverted: not the BUG-041 LUT change' % path)
        lines = [m for m in rep if ((M[m].get('line') or {}).get('enrichment') or 0) >= 3]
        if lines: hints.append('on GEAA line pixels (enrichment >= 3): %s' % ','.join(lines))
    elif not any(m in AB_MODES for m in M) and not (M.get('off') or {}).get('reproduced'): hints.append('NOT REPRODUCED in any mode: check survey_crop.png covers the hill; try --crop / --rx / more --bursts')
    return out, hints


def spread(values):
    """Mean, range and sample standard deviation; empty is explicitly unmeasured."""
    v = list(values)
    return {'n': len(v), 'mean': statistics.mean(v) if v else None,
            'min': min(v) if v else None, 'max': max(v) if v else None,
            'spread': max(v) - min(v) if v else None,
            'stdev': statistics.stdev(v) if len(v) > 1 else None}


def repeat_stats(rows, metrics=('events', 'dark_px', 'dim_px')):
    """Each repetition contributes one rate, weighted by its scored frames across bursts."""
    by = {}
    for f in rows: by.setdefault(f['repeat'], []).append(f)
    rates = [{'repeat': rep, 'frames': len(fs),
              **{s: statistics.mean(f[s] for f in fs) for s in metrics}} for rep, fs in sorted(by.items())]
    return {'rates': rates, **{s: spread(r[s] for r in rates) for s in metrics}}


def paired_stats(modes, moving=False, metrics=('events', 'dark_px', 'dim_px')):
    """B minus A, exact (repeat, take, relative frozen tick, ordinal) join; never nearest-frame matching.
    Paused ticks repeat across Presents, so the ordinal distinguishes samples. Reject ambiguous
    duplicates, unknown metadata and camera/crop mismatches; report missing coverage explicitly.
    """
    def index(rows):
        out = {}; rejected = 0; ordinals = {}; identities = {}
        for f in rows:
            pose = f.get('pose') or {}
            if f.get('tick') is None or len(pose) != 6 or any(v is None for v in pose.values()):
                rejected += 1; continue
            start = f.get('start_tick', 0)
            if not all(isinstance(v, int) for v in (f['tick'], start, f.get('frame_index'))):
                rejected += 1; continue
            tick = f['tick'] - start
            identity = (f['repeat'], f['take'], tick, f['frame_index'])
            if moving and identity in identities:
                key = identities[identity]
                rejected += 1 + (out[key] is not None); out[key] = None
                continue
            prefix = (f['repeat'], f['take'], tick)
            ordinal = ordinals.get(prefix, 0) if moving else f['frame_index']
            ordinals[prefix] = ordinal + 1
            key = prefix + (ordinal,)
            identities[identity] = key
            if key in out:
                rejected += 1 + (out[key] is not None); out[key] = None
            else: out[key] = f
        return {k: f for k, f in out.items() if f is not None}, rejected
    out = []
    for a, b in itertools.combinations(modes, 2):
        A, ra = index(modes[a].get('per_frame', [])); B, rb = index(modes[b].get('per_frame', []))
        keys = sorted(k for k in A.keys() & B.keys()
                      if all(d['accepted'] for d in view_differences(dict(A[k]['pose'], tick=0), dict(B[k]['pose'], tick=0), burst=True)))
        deltas = [{'repeat': k[0], 'take': k[1], 'tick': k[2], 'frame_index': k[3],
                   'absolute_tick_a': A[k]['tick'], 'absolute_tick_b': B[k]['tick'],
                   **{s: B[k][s] - A[k][s] for s in metrics}} for k in keys]
        out.append({'a': a, 'b': b, 'difference': 'B - A', 'pairs': len(keys),
                    'unmatched_a': len(A) - len(keys), 'unmatched_b': len(B) - len(keys),
                    'rejected_a': ra, 'rejected_b': rb, 'per_frame': deltas,
                    'repeats': repeat_stats(deltas, metrics),
                    **{s: spread(f[s] for f in deltas) for s in metrics}})
    return out


def spatial_diagnostics(out_dir, cap):
    """Primary full-frame frozen repro, per-defect evidence, position A/Bs."""
    np, cv2, C, TP, BS = _np()
    import bug042_pixels as P
    out = dict(threshold=P.SPATIAL, colour_tolerance=P.MATCH, modes={}, paired=[],
               caveat='Spatial candidates include texture detail. Previous-frame matches in frozen repeats prove persistence, not stale content. '
                      'G0 is coarse occluder depth, not per-pixel depth or object ID. BSP rays are candidates; models may be in front.')
    meshes = {}; indexed = {}; mode_heats = {}; motion_rows = {}
    for take in cap['takes']:
        if take.get('error') or take['take'] == 'mask': continue
        fr, j, g0 = load_take(os.path.join(out_dir, take['dir']))
        if not fr: continue
        mode = take['mode']; frozen = bool((take.get('info') or {}).get('frozen'))
        pose = ((take.get('info') or {}).get('reference') or cap.get('start_reference') or {})
        frames = j['frames']; f0 = frames[0]
        ox, oy, rw, rh = [f0.get(k, d) for k, d in [('x', 0), ('y', 0), ('rw', 1280), ('rh', 720)]]
        stable = P.persistent(fr) if frozen else np.zeros(fr[0].shape[:2], bool)
        pops = P.temporal(fr)
        clear_word = (take.get('effective') or {}).get('g_clr_color')
        clear = [(clear_word >> shift & 255)/255. for shift in (16, 8, 0)] if clear_word is not None else None
        refs = {}
        if cap.get('references') and frozen:
            path = os.path.join(cap['references'], take['take']+'.npz')
            if os.path.exists(path):
                with np.load(path, allow_pickle=False) as z:
                    if not all(k in z and np.allclose(z[k], pose[k], rtol=0, atol=VIEW_TOL.get(k, 0))
                               for k in ('camera', 'forward', 'up', 'fov')):
                        raise ValueError('reference camera mismatch: '+path)
                    refs = {k: z[k].copy() for k in ('background', 'surface', 'background_valid', 'surface_valid')}
                    if refs['background'].shape != fr[0].shape or refs['surface'].shape != fr[0].shape:
                        raise ValueError('reference crop shape mismatch: '+path)
                    if not all(int(z[k]) == int(v) for k, v in [('x', ox), ('y', oy), ('rw', rw), ('rh', rh)]):
                        raise ValueError('reference crop metadata mismatch: '+path)
        report = dict(dir=take['dir'], repeat=take.get('repeat', 0), take=take['take'],
                      relative_tick=take.get('relative_tick', 0), frozen=frozen,
                      persistent_pixels=int(stable.sum()), persistent_positions=np.argwhere(stable).tolist(),
                      frames=[], full_frame=(ox == oy == 0 and fr[0].shape[:2] == (rh, rw)))
        spatial_heat = np.zeros(stable.shape, np.float32); mag_heat = spatial_heat.copy(); temporal_heat = spatial_heat.copy()
        for i, frame in enumerate(fr):
            single = P.spatial(frame)
            # Exact-ish magenta, all pixels (including larger holes), independent of isolation.
            mag = np.max(np.abs(frame-np.array([1., 0., 1.])), axis=2) <= P.MATCH
            bad = (stable if frozen else single) | (mag if mode == 'crack_magenta' else False)
            cls = P.classify(frame, bad, previous=fr[i-1] if i and frames[i].get('present') == frames[i-1].get('present', -2)+1 else None,
                             clear=[1., 0., 1.] if mode == 'crack_magenta' else clear, **refs)
            metadata = frames[i]
            for defect in cls['defects']:
                defect['x'] += ox; defect['y'] += oy
                defect['surface_source'] = 'unknown (no per-pixel object-id readback)'
                if cap.get('map_file') and pose and (frozen or (i < len(g0) and g0[i] is not None and g0[i].get('valid'))):
                    bsp = pose['bsp']
                    if bsp not in meshes: meshes[bsp] = P.bsp_mesh(cap['map_file'], bsp)
                    projection = None
                    if i < len(g0) and g0[i] is not None and g0[i].get('valid'):
                        import g0_register as G
                        projection = G.camera(g0[i], W=rw, H=rh)
                    defect['bsp_candidates'] = P.ray_surfaces(meshes[bsp], pose, defect['x'], defect['y'], rw, rh, projection=projection)
                    defect['projection'] = 'G0 rendered frustum' if projection is not None else 'observer horizontal FOV approximation'
                    defect['surface_source'] = 'CPU BSP rays; object visibility unknown'
                    distances = [r['edge_distance_px'] for r in defect['bsp_candidates'] if r.get('edge_distance_px') is not None]
                    defect['geometry_edge_distance_px'] = min(distances) if distances else None
            distances = [d['geometry_edge_distance_px'] for d in cls['defects'] if d.get('geometry_edge_distance_px') is not None]
            edge = dict(comparable=len(distances), near_pixels=sum(d <= 1.5 for d in distances),
                        fraction=sum(d <= 1.5 for d in distances)/len(distances) if distances else None,
                        tolerance_px=1.5)
            if cap.get('calm_pan') and i in pops:
                motion_rows.setdefault(mode, dict(per_frame=[]))['per_frame'].append(dict(
                    repeat=take.get('repeat', 0), take=take['take'], tick=metadata.get('tick'),
                    start_tick=(take.get('info') or {}).get('t0', take.get('start_tick', 0)), frame_index=i,
                    pose={k: metadata.get(k) for k in ('yaw', 'pitch', 'x', 'y', 'rw', 'rh')},
                    spatial_px=int(single.sum()), magenta_px=int(mag.sum()), temporal_px=int(pops[i].sum())))
            report['frames'].append(dict(index=i, tick=metadata.get('tick'), geometry_edges=edge,
                                          spatial_pixels=int(single.sum()), magenta_pixels=int(mag.sum()),
                                          temporal_pixels=int(pops.get(i, np.zeros_like(stable)).sum()),
                                          locations=P.locations(bad, ox, oy, rw, rh), classifier=cls))
            spatial_heat += stable if frozen else single
            mag_heat += mag
            if i in pops: temporal_heat += pops[i]
        group = mode_heats.setdefault(mode, {k: np.zeros(stable.shape, np.float32) for k in ('spatial', 'magenta', 'temporal')})
        for name, heat in [('spatial', spatial_heat), ('magenta', mag_heat), ('temporal', temporal_heat)]:
            if group[name].shape == heat.shape: group[name] += heat
        dest = os.path.join(out_dir, take['dir'])
        for name, heat in [('spatial', spatial_heat), ('magenta', mag_heat), ('temporal', temporal_heat)]:
            cv2.imwrite(os.path.join(dest, name+'_heat.png'), np.clip(heat/max(1, len(fr))*255, 0, 255).astype(np.uint8))
        jdump(report, os.path.join(dest, 'defects.json'), indent=1)
        r = out['modes'].setdefault(mode, dict(persistent_pixels=0, magenta_pixels=0, temporal_pixels=0, takes=[]))
        r['persistent_pixels'] += report['persistent_pixels']
        r['magenta_pixels'] += sum(f['magenta_pixels'] for f in report['frames'])
        r['temporal_pixels'] += sum(f['temporal_pixels'] for f in report['frames'])
        counts = r.setdefault('classifier_counts', {})
        for frame_report in report['frames']:
            cls = frame_report['classifier']
            for key, value in cls['counts'].items(): counts[key] = counts.get(key, 0)+value
        denominator = sum(counts.values())
        r['classifier_fractions'] = {k: v/denominator if denominator else None for k, v in counts.items()}
        location_totals = r.setdefault('location_totals', {k: dict(pixels=0, samples=0, area_sum=0., frames=0) for k in ('sky_band', 'hiz_tile')})
        edges = r.setdefault('geometry_edges', dict(comparable=0, near_pixels=0))
        for f in report['frames']:
            for key, loc in f['locations'].items():
                totals = location_totals[key]
                totals['pixels'] += loc['pixels']; totals['samples'] += f['classifier']['pixels']
                totals['area_sum'] += loc['area_fraction']; totals['frames'] += 1
                totals['fraction'] = totals['pixels']/totals['samples'] if totals['samples'] else None
                totals['area_fraction'] = totals['area_sum']/totals['frames']
                totals['enrichment'] = totals['fraction']/totals['area_fraction'] if totals['fraction'] is not None and totals['area_fraction'] else None
            for key in ('comparable', 'near_pixels'): edges[key] += f['geometry_edges'][key]
        edges['fraction'] = edges['near_pixels']/edges['comparable'] if edges['comparable'] else None
        r['takes'].append({k: v for k, v in report.items() if k != 'frames'})
        if frozen:
            key = (take.get('repeat', 0), take['take'], take.get('relative_tick', 0))
            indexed.setdefault(key, {})[mode] = (stable, pose, take['dir'], (ox, oy, rw, rh), mag_heat == len(fr))
    for key, modes in indexed.items():
        for a, b in itertools.combinations(modes, 2):
            A, pa, da, ca, ma = modes[a]; B, pb, db, cb, mb = modes[b]
            diffs = view_differences(pa, pb, across_load=True)
            if A.shape != B.shape or ca != cb or not all(d['accepted'] for d in diffs):
                out['paired'].append(dict(a=a, b=b, key=key, rejected=True, differences=diffs)); continue
            lost = A & ~B; gained = B & ~A
            out['paired'].append(dict(a=a, b=b, key=key, common=int((A & B).sum()),
                                      removed_in_b=np.argwhere(lost).tolist(), added_in_b=np.argwhere(gained).tolist(),
                                      persistent_magenta_added_in_b=int((mb & ~ma).sum()),
                                      persistent_magenta_added_in_a=int((ma & ~mb).sum())))
            img = np.zeros((*A.shape, 3), np.uint8)
            img[A & B] = (255, 255, 255); img[lost] = (0, 255, 0); img[gained] = (0, 0, 255)
            cv2.imwrite(os.path.join(out_dir, db, 'diff_'+a+'.png'), img)
    out['motion_paired'] = paired_stats(motion_rows, moving=True, metrics=('spatial_px', 'magenta_px', 'temporal_px')) if cap.get('calm_pan') else []
    for mode, heats in mode_heats.items():
        for name, heat in heats.items():
            cv2.imwrite(os.path.join(out_dir, name+'_'+mode+'.png'),
                        np.clip(heat/max(1., float(heat.max()))*255, 0, 255).astype(np.uint8))
    return out


def analyse(out_dir, log=print, map_file=None, references=None):
    """the capture folder -> summary.json / summary.txt / PNGs; returns the summary"""
    np, cv2, C, TP, BS = _np()
    cap = jload(os.path.join(out_dir, 'capture.json'))
    if map_file: cap['map_file'] = map_file
    if references: cap['references'] = references
    by = {m: [] for m in cap.get('supported_modes', [])}
    for t in cap['takes']: by.setdefault(t['mode'], []).append(t)
    res = {'build': cap.get('build'), 'scene': cap.get('scene'), 'time': cap.get('time'), 'crop': cap.get('crop'), 'rx': cap.get('rx'),
           'thresholds': {'T_DARK': T_DARK, 'T_LIT': T_LIT, 'T_DROP': T_DROP, 'T_AGREE': T_AGREE, 'T_DIM_DROP': T_DIM_DROP, 'MIN_EV': MIN_EV, 'RATIO': RATIO,
                          'FLOOR_EV': FLOOR_EV}, 'modes': {}, 'capture_errors': cap.get('errors', []) + ([cap['error']] if cap.get('error') else []),
           'calm': cap.get('calm', False), 'repeat': cap.get('repeat', 1),
           'calm_policy': cap.get('calm_policy'),
           'calm_checks': [dict(mode=t['mode'], repeat=t.get('repeat', 0), take=t['take'], dir=t['dir'], checks=t['calm_checks'])
                           for t in cap['takes'] if 'calm_checks' in t],
           'aborted': cap.get('aborted'), 'restore': cap.get('restore')}
    heats = {}
    for mode, ts in by.items():
        burst = [t for t in ts if t['take'] != 'mask' and not t.get('error')]
        mk = [t for t in ts if t['take'] == 'mask' and not t.get('error')]
        errs = [t['error'] for t in ts if t.get('error')]
        if not burst: res['modes'][mode] = {'label': MODES.get(mode, ('?',))[0], 'error': '; '.join(errs) or 'no takes'}; continue
        loaded = [load_take(os.path.join(out_dir, t['dir'])) for t in burst]
        mt = load_take(os.path.join(out_dir, mk[0]['dir'])) if mk else None
        r, heat, f0 = analyse_mode(loaded, mt)
        for f in r['per_frame']:
            t = burst[f['take_index']]
            f.update(repeat=t.get('repeat', 0), take=t['take'])
            if res['calm']:
                # New captures validate this exact tick throughout the take. Old
                # folders retain their former absolute-tick pairing semantics.
                start = ((t.get('info') or {}).get('reference') or {}).get('tick')
                if start is not None: f['start_tick'] = start
            elif cap.get('calm_pan'): f['start_tick'] = (t.get('info') or {}).get('t0', t.get('start_tick', 0))
        r['repeats'] = repeat_stats(r['per_frame'])
        r['label'] = MODES.get(mode, ('?',))[0]; r['takes'] = [t['take'] for t in burst] + (['mask'] if mt else [])
        if errs: r['error'] = '; '.join(errs)
        r['burst_ticks'] = [[(t.get('info') or {}).get('burst_tick0'), (t.get('info') or {}).get('burst_tick1')] for t in burst]
        res['modes'][mode] = r; heats[mode] = (heat, f0, r); log('   %s: %s events / frame' % (mode, r['events_per_frame']))
    res['paired'] = paired_stats(res['modes'], moving=cap.get('calm_pan', False)) if res['calm'] or cap.get('calm_pan') else []
    res['spatial'] = spatial_diagnostics(out_dir, cap)
    v, hints = verdicts(res); res['verdicts'] = v; res['hints'] = hints
    if res['calm']:
        res['hints'] = ['calm: simulation frozen; persistent spatial outliers are the primary repro; temporal dark-pop zero cannot exclude still defects. '
                        'Texture detail is also a spatial candidate; use matched A/B and magenta coverage.']
        for p in res['paired']:
            if not p['pairs'] or any(p[s] for s in ('unmatched_a', 'unmatched_b', 'rejected_a', 'rejected_b')):
                res['hints'].append('INCOMPLETE pairing %s/%s: see paired coverage; do not infer an A/B result from unpaired means' % (p['a'], p['b']))
    pngs(out_dir, heats, cap, res)
    jdump(res, os.path.join(out_dir, 'summary.json'), indent=1, default=str)
    txt = summary_text(res)
    with open(os.path.join(out_dir, 'summary.txt'), 'w') as f: f.write(txt)
    return res


def summary_text(res):
    L = ['BUG-042 repro  build %s  scene %s  crop %s  rx %s  %s' % (res.get('build'), res.get('scene'), res.get('crop'), res.get('rx'), res.get('time'))]
    for m, r in (res.get('spatial') or {}).get('modes', {}).items():
        L.append('  %s PRIMARY: %d persistent spatial pixels over %d frozen takes; %d magenta pixel samples; %d any-colour temporal pops' %
                 (m, r['persistent_pixels'], len(r['takes']), r['magenta_pixels'], r['temporal_pixels']))
        locations = r['location_totals']
        L.append('    border enrichment sky-band/hi-Z: %s/%s; within 1.5 px of BSP triangle edges: %s (%d comparable samples)' %
                 (locations['sky_band']['enrichment'], locations['hiz_tile']['enrichment'],
                  r['geometry_edges']['fraction'], r['geometry_edges']['comparable']))
    for p in (res.get('spatial') or {}).get('motion_paired', []):
        L.append('  motion %s - %s: %d relative-tick/pose pairs; any-colour temporal delta %s, magenta delta %s; unmatched A/B %d/%d' %
                 (p['b'], p['a'], p['pairs'], p['temporal_px']['mean'], p['magenta_px']['mean'], p['unmatched_a'], p['unmatched_b']))
    for m in res['modes']: L.append('  ' + res['verdicts'][m])
    for m, r in res['modes'].items():
        s = (r.get('repeats') or {}).get('events')
        if s and s['n']:
            L.append('  %s repeat rates: mean %.3f, min..max %.3f..%.3f, spread %.3f, sample sd %s (%d repeats)' %
                     (m, s['mean'], s['min'], s['max'], s['spread'], s['stdev'], s['n']))
    for p in res.get('paired', []):
        s = p['events']; ds = p['dark_px']
        L.append('paired %s - %s: %d %s frames, mean %s dark pops/frame, spread %s, sample sd %s; '
                 'mean %s dark px/frame; unmatched A/B %d/%d, rejected A/B %d/%d' %
                 (p['b'], p['a'], p['pairs'], 'same frozen-relative-tick' if res.get('calm_policy') else 'same-tick',
                  s['mean'], s['spread'], s['stdev'], ds['mean'],
                  p['unmatched_a'], p['unmatched_b'], p['rejected_a'], p['rejected_b']))
        r = p['repeats']['events']
        L.append('    paired repeat rates: mean %s, min..max %s..%s, spread %s, sample sd %s (%d repeats)' %
                 (r['mean'], r['min'], r['max'], r['spread'], r['stdev'], r['n']))
    if res['hints']: L.append('hints: ' + '; '.join(res['hints']))
    for e in res.get('capture_errors') or []: L.append('capture: ' + str(e))
    if res.get('aborted'): L.append('ABORTED: ' + res['aborted'])
    if res.get('restore'): L.append('restored: %s' % json.dumps(res['restore']))
    note = GA.slow_restore_note(res)
    if note: L.append(note)
    return '\n'.join(L) + '\n'


def pngs(out_dir, heats, cap, res):
    np, cv2, C, TP, BS = _np()
    for mode, (heat, f0, r) in heats.items():
        g = (C.luma(f0) * 0.6 * 255).astype(np.uint8); img = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
        hm = cv2.dilate(heat, np.ones((3, 3), np.uint8)); hv = np.clip(hm / max(1.0, float(hm.max())), 0, 1)
        on = hm > 0
        img[on] = (np.stack([0 * hv, 80 * hv, 155 + 100 * hv], -1)[on]).astype(np.uint8)
        img = cv2.resize(img, (img.shape[1] * 2, img.shape[0] * 2), interpolation=cv2.INTER_NEAREST)
        cv2.putText(img, '%s  %s ev/frame' % (mode, r['events_per_frame']), (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 1, cv2.LINE_AA)
        cv2.imwrite(os.path.join(out_dir, 'heat_%s.png' % mode), img)
    if heats:                                                          # rows.png: per mode a bar profile over the screen rows of the crop
        y0 = min(min(int(k) for k in r['rows']) for _, _, r in heats.values() if r['rows']) if any(r['rows'] for _, _, r in heats.values()) else 0
        y1 = max([int(k) + ROW_BIN for _, _, r in heats.values() for k in r['rows']] + [y0 + ROW_BIN])
        nb = (y1 - y0) // ROW_BIN; cw, rh_ = 160, 6
        img = np.full((nb * rh_ + 30, cw * len(heats)), 255, np.uint8); img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        mx = max([v for _, _, r in heats.values() for v in r['rows'].values()] + [1])
        for c, (mode, (_, _, r)) in enumerate(heats.items()):
            cv2.putText(img, mode, (c * cw + 4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 1, cv2.LINE_AA)
            for k, v in r['rows'].items():
                b = (int(k) - y0) // ROW_BIN; L = int((cw - 50) * v / float(mx))
                cv2.rectangle(img, (c * cw + 40, 30 + b * rh_), (c * cw + 40 + L, 30 + b * rh_ + rh_ - 2), (40, 40, 200), -1)
            for b in range(0, nb, 4): cv2.putText(img, str(y0 + b * ROW_BIN), (c * cw + 2, 30 + b * rh_ + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.28, (90, 90, 90), 1)
        cv2.imwrite(os.path.join(out_dir, 'rows.png'), img)
    sv = cap.get('survey')
    if sv and os.path.exists(os.path.join(out_dir, sv, 'burst.json')):
        fr, j, _ = load_take(os.path.join(out_dir, sv))
        img = (np.clip(fr[0][..., ::-1], 0, 1) * 255).astype(np.uint8).copy()
        import re
        m = re.fullmatch(r'(\d+)x(\d+)(?:\+(\d+)\+(\d+))?', str(cap.get('crop')))
        if m:
            w, h = int(m.group(1)), int(m.group(2)); x = int(m.group(3)) if m.group(3) else (img.shape[1] - w) // 2; y = int(m.group(4)) if m.group(4) else (img.shape[0] - h) // 2
            cv2.rectangle(img, (x, y), (x + w - 1, y + h - 1), (0, 255, 255), 2)
        cv2.imwrite(os.path.join(out_dir, 'survey_crop.png'), img)


# ======================================================================================================== main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--scene', default='b30_battle'); ap.add_argument('--modes', default=DEFAULT_MODES)
    ap.add_argument('--rx', type=int, default=9600); ap.add_argument('--bursts', type=int, default=2); ap.add_argument('--k', type=int, default=20)
    ap.add_argument('--crop', default=DEFAULT_CROP); ap.add_argument('--no-g0', action='store_true'); ap.add_argument('--no-mask', action='store_true')
    ap.add_argument('--mask-k', type=int, default=12); ap.add_argument('--no-survey', action='store_true')
    ap.add_argument('--calm', action='store_true', help='reload and capture a frozen fight at a fixed camera; interleave modes and pair exact frames')
    ap.add_argument('--calm-pan', action='store_true', help='same calm core start + scripted pan; pair relative ticks and exact poses')
    ap.add_argument('--freeze-step', type=int, default=0, help='freeze at every N route ticks (e.g. 5); implies --calm')
    ap.add_argument('--freeze-end', type=int, default=150, help='last sampled route tick (default 150)')
    ap.add_argument('--map-file', help='Xbox map for offline BSP surface/triangle candidates at frozen defects')
    ap.add_argument('--references', help='NPZ labelled same-camera background/surface RGB + validity masks; see task 149')
    ap.add_argument('--repeat', type=int, default=1, metavar='N', help='repetitions of all modes (default 1)')
    from sweep_console import DEFAULT_MAX_LOADS
    ap.add_argument('--max-loads', type=int, default=DEFAULT_MAX_LOADS); ap.add_argument('--tag'); ap.add_argument('--analyse', metavar='RUN_DIR')
    a = ap.parse_args(argv)
    if a.analyse:
        res = analyse(a.analyse, log=lambda s: None, map_file=a.map_file, references=a.references); print(summary_text(res), end=''); return 0
    if a.calm and a.calm_pan: ap.error('--calm and --calm-pan are exclusive')
    if a.freeze_step < 0 or not 0 <= a.freeze_end <= 630: ap.error('--freeze-step >= 0; --freeze-end 0..630')
    if a.freeze_step:
        if a.calm_pan: ap.error('--freeze-step and --calm-pan are exclusive')
        a.calm = True
    if not a.build: ap.error('BUILD (or --analyse RUN_DIR)')
    modes = [m.strip() for m in a.modes.split(',') if m.strip()]
    if not modes or len(modes) != len(set(modes)): ap.error('--modes needs distinct, nonempty modes')
    a.modes = ','.join(modes)
    bad = [m for m in a.modes.split(',') if m.strip() and m.strip() not in MODES]
    if bad: ap.error('unknown modes %s (%s)' % (bad, ', '.join(MODES)))
    if not 1 <= a.bursts <= 4: ap.error('--bursts 1..4 (the route has 4 pan segments)')
    if a.repeat < 1: ap.error('--repeat must be >= 1')
    if not 3 <= a.k <= 32 or not 3 <= a.mask_k <= 32: ap.error('--k and --mask-k must be 3..32')
    if a.max_loads < 2: ap.error('--max-loads must be >= 2 (map + core after relaunch)')
    import hw
    try: hw.burst_check(1, a.crop, 1, 'hook')
    except hw.HwError as e: ap.error('--crop: %s' % e)
    rel = 'mod/telemetry/bug042/%s_%s' % (a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))
    out_dir = os.path.join((os.environ.get('HW_DATA_DIR') or MOD), *rel.split('/')[1:]); os.makedirs(out_dir, exist_ok=True)
    tok = hw.acquire('pm', task='149 bug042 render modes', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    rc = 2
    try:
        print('ensure_build', hw.ensure_build(a.build), flush=True)
        rig = Rig(rel, out_dir, a.build)
        try: cap = capture(rig, a, out_dir, log=lambda s: print(s, flush=True))
        except SystemExit as e: print('setup error: %s' % e, flush=True); return 2
        if cap.get('error') and not cap['takes']: print('setup error: %s' % cap['error'], flush=True); return 2
        if any(not tk.get('error') for tk in cap['takes']):
            try: res = analyse(out_dir, log=lambda s: print(s, flush=True)); print(summary_text(res), end='', flush=True)
            except ImportError as e: print('analysis needs numpy / cv2 (%s): run --analyse %s where they are installed' % (e, out_dir), flush=True)
        print('out', out_dir)
        rc = 3 if cap.get('aborted') else 1 if any(tk.get('error') for tk in cap['takes']) or cap.get('error') else 0
    finally:
        try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
