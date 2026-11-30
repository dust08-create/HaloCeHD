#!/usr/bin/env python3
"""edgeaa_job.py - frozen-camera screenshot + cost A / B of GEAA-related render modes on hardware. Three mode sets in one job:
task 156 (src/dev/ea_skin.c: hardware edge AA on far skinned characters), task 156b (src/seam_ls.c: NV2A LINE smoothing on GEAA's own lines) and
BUG-043 / QUEUE 159 (the GEAA path: forced S-CPU vs S-HYB vs S-HYB with skinned parts on S-CPU). A hw-bridge job (holds the pm lease), built
on geaa_accept_job's Rig (paced console, paused scene loads, the relaunch at the load limit, route playback) and bug042_pan_job's exact tick
stop (g_b42_stop_tick, task 149).

  python3 tools/measure/edgeaa_job.py BUILD [--mode ea|ls|path] [--scene b30_battle] [--route pan_only] [--shot-ticks 45,120,200,280]
                                     [--shot-configs A,B,..] [--time-configs A,B,..] [--diff first|all]
                                     [--seconds 16] [--warmup 6] [--slow 1000] [--max-loads 32] [--tag NAME]
  python3 tools/measure/edgeaa_job.py --analyse telemetry/edgeaa/RUN      (re-write summary.txt from result.json, no console)

CONFIGS (CONFIGS below: pokes over DEFAULTS, raw little-endian u32 bytes through Rig.poke32; every used symbol is restored to the build's
value in a finally):
  ea   (default) base | ea 1 | ea_noat 3 | ea_nogeaa 5 | ea_sort 9 | ea_full 15 | ea_all 1 @ near 0 | ea_all_nogeaa 5 @ 0   (ea_skin @ ea_near)
  ls   base | ls (geaa_ls 1: line smooth on top of the LUT alpha) | ls_nolut 3 (hardware coverage only: LUT w = geaa_lsa / 255) |
       lut_const 2 (the flat alpha without smoothing: the control) | ls_w15 / ls_nolut_w15 / ls_w2 / ls_nolut_w2 (+ LINEWIDTH 1.5 / 2.0)
  lod  task 151c (the per-part silhouette LOD tuning, telem pokes as f32 bits; 0 = the build's default 32 / 12 / 4 px): lod_off (every level off:
       full GEAA everywhere = the reference) | lod_def (the defaults) | loda48 / loda24 / loda16 (L1 under 48 / 24 / 16 px) | lodd_off (no L3) |
       lodd6 / lodd2 (L3 under 6 / 2 px) | p_cpu_def / p_hyb_def (the defaults on forced S-CPU / S-HYB). One SCENE per distance (--scene
       lod64 .. lod4: the same stationary character at ~64 / 32 / 16 / 8 / 4 px screen radius, saved with hw.py scenes); counters per config
       include the 151c LOD counters (kst lodi / lod3 / lod3r). Shots: --shot-ticks 5 (frozen before the pan turns), diffs vs lod_off.
  path p_cpu (seam_hyb 1) | p_hyb (seam_hyb 2) | p_hyk (seam_hyb 2 + seam_hyk 1: skinned parts stay on S-CPU); geaa_ls 0. Primary case
       (owner, BUG-043): b30_battle with the ASSAULT RIFLE in first person = the default scene + route (a fresh b30 load starts with the AR
       held, pan_only presses no button); the weapon box WEAPON_BOX of the diff is the lower right of the frame. 45 Presents settle per path.
SHOTS: per --shot-ticks T: scene-load, the route played to exactly T ticks (frozen: game paused, frames still rendered), then per config: pokes,
  wait >= 12 (path: 45) Presents, the per-frame counters over 8 Presents (ea wraps, geaa_ls frames / BAD, GEAA lines / draws / tested and
  drawn rigid / skinned edges / S-HYB edges and draws, the S-HYB path gauge, the GEAA GPU spans chain / rigid / hyb), a screenshot
  (shots/T<tick>_<config>.bmp; same pose across configs = pixel-matched), then pixel diffs (diffs/T<tick>_<a>_vs_<b>.png heat maps x8,
  mean |luma| diff + changed share for the whole frame (HUD masked), the first-person weapon box and the world).
TIMING: per --time-configs: scene-load, the config poked, the governor off (g_gov_en 0), g_slow_pm, the route played; after --warmup s every
  closed 106a window (fa_win) is read for --seconds (hw.fa_decode: frame / CPU / GPU busy, GPU phases, the GEAA hook) + the counter deltas
  (incl. the GEAA GPU chain span). Deltas vs base (path mode: vs p_cpu) in summary.txt.
Output: telemetry/edgeaa/<tag>_<time>/{result.json, analysis.json, summary.txt, shots/, diffs/}. Exit 0 = every phase done, 1 = a phase
failed, 2 = setup / usage error (e.g. a build without the mode's symbols), 3 = console down (power-cycle + console-up, then submit again)."""
import argparse, json, os, shutil, statistics, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in ('tools', os.path.join('tools', 'aa_eval'), os.path.join('tools', 'measure')): sys.path.insert(0, os.path.join(MOD, _p))

BASE_NEED = ('g_b42_stop_tick', 'fa_win', 'g_gov_en', 'g_slow_pm')
# every config = pokes over DEFAULTS (raw LE u32 through Rig.poke32); a symbol in OPTIONAL missing from the build drops the configs that use it
# (logged in result.json 'skipped'), any other missing symbol refuses the build (rc 2)
DEFAULTS = {'ea_skin': 0, 'ea_near': 300, 'geaa_ls': 0, 'geaa_lsw': 0, 'geaa_lsa': 128, 'seam_hyb': None, 'seam_hyk': 0,   # None = the build's value
            'seam_loda': 0, 'seam_lodb': 0, 'seam_lodd': 0}   # task 151c: 0 = the build's default thresholds
CONFIGS = {'base': {},
           # task 156 (src/dev/ea_skin.c): edge AA on far bipeds' base pass
           'ea': {'ea_skin': 1}, 'ea_noat': {'ea_skin': 3}, 'ea_nogeaa': {'ea_skin': 5}, 'ea_sort': {'ea_skin': 9}, 'ea_full': {'ea_skin': 15},
           'ea_all': {'ea_skin': 1, 'ea_near': 0}, 'ea_all_nogeaa': {'ea_skin': 5, 'ea_near': 0},
           # task 156b (src/seam_ls.c): NV097 0x320 line smoothing around GEAA's line draws (1 ON, 2 NOLUT, 4 WIDTH)
           'ls': {'geaa_ls': 1}, 'ls_nolut': {'geaa_ls': 3}, 'lut_const': {'geaa_ls': 2},
           'ls_w15': {'geaa_ls': 5, 'geaa_lsw': 0x3FC00000}, 'ls_nolut_w15': {'geaa_ls': 7, 'geaa_lsw': 0x3FC00000},
           'ls_w2': {'geaa_ls': 5, 'geaa_lsw': 0x40000000}, 'ls_nolut_w2': {'geaa_ls': 7, 'geaa_lsw': 0x40000000},
           # BUG-043 (QUEUE 159): GEAA path, geaa_ls 0 (seam_hyb 1 S-CPU / 2 S-HYB; seam_hyk 1 = skinned parts stay on S-CPU)
           'p_cpu': {'seam_hyb': 1}, 'p_hyb': {'seam_hyb': 2}, 'p_hyk': {'seam_hyb': 2, 'seam_hyk': 1},
           # task 151c: the per-part silhouette LOD thresholds (f32 bits; 1e-9 px = that level off)
           'lod_off': {'seam_loda': 0x3089705F, 'seam_lodb': 0x3089705F, 'seam_lodd': 0x3089705F}, 'lod_def': {},
           'loda48': {'seam_loda': 0x42400000}, 'loda24': {'seam_loda': 0x41C00000}, 'loda16': {'seam_loda': 0x41800000},
           'lodd_off': {'seam_lodd': 0x3089705F}, 'lodd6': {'seam_lodd': 0x40C00000}, 'lodd2': {'seam_lodd': 0x40000000},
           'p_cpu_def': {'seam_hyb': 1}, 'p_hyb_def': {'seam_hyb': 2}}
OPTIONAL = ('seam_hyk',)
MODES = {'ea': dict(shots='base,ea,ea_noat,ea_nogeaa,ea_full,ea_all', time='base,ea,ea_nogeaa,ea_full,ea_all', diff='first'),
         'ls': dict(shots='base,ls,ls_nolut,lut_const,ls_w15,ls_nolut_w15', time='base,ls,ls_nolut,ls_w15', diff='first'),
         'path': dict(shots='p_cpu,p_hyb,p_hyk', time='p_cpu,p_hyb,p_hyk', diff='all'),
         'lod': dict(shots='lod_off,lod_def,loda48,loda24,loda16,lodd_off,lodd6,lodd2,p_cpu_def,p_hyb_def', time='lod_off,lod_def', diff='first')}
SETTLE = {'p_': 45}                              # Presents before the counters / shot (a path switch converts tables over frames); else 12
EA_NAMES = ('seen', 'near', 'wrap', 'skipg', 'rest', 'blend', 'at', 'bad', 'nest', 'sortn') + tuple('d%s' % b for b in ('<2', '2-4', '4-8', '8-16', '16-32', '32-64', '64-128', '>=128'))
EA_N = len(EA_NAMES)                             # = src/dev/ea_skin.c EA_N (18)
LS_NAMES = ('fr', 'rest', 'bad', 'lut')          # = src/seam_ls.c SLS_N
# GEAA counters (hw.py names; cumulative, deltas per Present): per-mode edge / line counts (BUG-043) and the GPU spans (seam_sp {n, sum, min, max} x 5)
SEAM_BLOCKS = (('st', 'seam_st', 'SM_ST'), ('rst', 'seam_rst', 'SM_RST'), ('kst', 'seam_kst', 'SM_KST'), ('hyc', 'seam_hyc', 'SM_HYC'))
SEAM_SHOW = (('lines', 'st', 'lines_sum'), ('draws', 'st', 'draws'), ('r_test', 'rst', 'test'), ('r_draw', 'rst', 'draw'), ('k_test', 'kst', 'test'),
             ('k_draw', 'kst', 'draw'), ('h_edges', 'hyc', 'edges'), ('h_draws', 'hyc', 'draws'), ('h_k_edges', 'hyc', 'k_edges'),
             ('k_lodi', 'kst', 'lodi'), ('k_lod3', 'kst', 'lod3'), ('r_lod3', 'kst', 'lod3r'))   # (task 151c)
GAUGES = {('hyc', 'path'), ('hyc', 'pending'), ('st', 'lines'), ('st', 'linewidth'), ('st', 'edgeaa'), ('st', 'w'), ('st', 'h')}
SPAN_NAMES = ('lines', 'rigid', 'hyb', 'state', 'chain')   # = hw.SM_SPANS
WEAPON_BOX = (0.45, 0.50, 1.0, 1.0)              # first-person weapon (held right of centre, lower half), fractions x0, y0, x1, y1; the rest = world


def jdump(o, p): json.dump(o, open(p, 'w'), indent=1, default=str)


def cfg_syms(cfgs): return sorted({k for c in cfgs for k in CONFIGS[c]} | ({'ea_skin', 'ea_near'} if any(k.startswith('ea') for c in cfgs for k in CONFIGS[c]) else set()))


def ctr_read(rig):
    """every counter block the build has: {'ea': {...}, 'ls': {...}, 'st': {...}, ..., 'sp': [20]}"""
    out = {}
    if rig.has('ea_st'): out['ea'] = dict(zip(EA_NAMES, rig.con.u32s('ea_st', EA_N)))
    if rig.has('geaa_lsst'): out['ls'] = dict(zip(LS_NAMES, rig.con.u32s('geaa_lsst', len(LS_NAMES))))
    for key, sym, names in SEAM_BLOCKS:
        nm = getattr(rig.hw, names, None)
        if nm and rig.has(sym): out[key] = dict(zip(nm, rig.con.u32s(sym, len(nm))))
    if rig.has('seam_sp'): out['sp'] = list(rig.con.u32s('seam_sp', 20))
    return out


def ctr_delta(a, b, n):
    """per-Present deltas of the cumulative counters (gauges: the value at the end), GEAA GPU span means over the window"""
    d = {}
    for k, blk in b.items():
        if k == 'sp' or k not in a: continue
        d[k] = {f: (v if (k, f) in GAUGES else round(((v - a[k][f]) & 0xFFFFFFFF) / float(n), 2) if n else None) for f, v in blk.items()}
    if 'sp' in a and 'sp' in b:
        sp = {}
        for i, nm in enumerate(SPAN_NAMES):
            dn, ds = (b['sp'][4 * i] - a['sp'][4 * i]) & 0xFFFFFFFF, (b['sp'][4 * i + 1] - a['sp'][4 * i + 1]) & 0xFFFFFFFF
            sp[nm] = round(ds / float(dn), 1) if dn else None
        d['gpu_span_us'] = sp
    return d


def ea_delta(a, b): return {k: (b[k] - a[k]) & 0xFFFFFFFF for k in a}


def set_cfg(rig, name, orig, syms):
    """ea_skin / geaa_ls off first (nothing half-applied), then every used symbol to the config's value or the default"""
    want = dict(DEFAULTS, **{k: v for k, v in orig.items() if k in DEFAULTS and DEFAULTS[k] is None}); want.update(CONFIGS[name])
    for s in ('ea_skin', 'geaa_ls'):
        if s in syms: rig.poke32(s, 0)
    for s in syms:
        if s not in ('ea_skin', 'geaa_ls'): rig.poke32(s, want[s])
    for s in ('ea_skin', 'geaa_ls'):
        if s in syms and want[s]: rig.poke32(s, want[s])


def wait_presents(rig, n, timeout=20.0):
    p0 = rig.con.presents(); end = time.monotonic() + timeout
    while rig.con.presents() - p0 < n:
        if time.monotonic() >= end: raise rig.SC.Fail('%d Presents not reached in %.0f s' % (n, timeout))
        time.sleep(0.1)
    return rig.con.presents() - p0


def settle_n(cfg): return next((v for p, v in SETTLE.items() if cfg.startswith(p)), 12)


# ------------------------------------------------------------------------------------------------ pixel diff (aa_eval/common: numpy + PIL, on the PC)
def pdiff(pa, pb, out_png=None, box=WEAPON_BOX, thr=4.0 / 255):
    """two pixel-matched shots: mean |luma| diff and the share of pixels changed > thr, whole frame (HUD boxes masked) and split into the
    first-person weapon box / the world; optional heat map (x8). None when numpy / PIL are missing (summary says so)."""
    try:
        import numpy as np, common as C
    except ImportError as e: return {'error': 'no numpy / PIL on this host: %s' % e}
    a, b = C.load(pa), C.load(pb)
    if a.shape != b.shape: return {'error': 'sizes differ %s vs %s' % (a.shape, b.shape)}
    h, w = a.shape[:2]; d = np.abs(C.luma(a) - C.luma(b))
    valid = ~C.hud_mask((h, w)) if hasattr(C, 'hud_mask') else np.ones((h, w), bool)
    wb = np.zeros((h, w), bool); wb[int(box[1] * h):int(box[3] * h), int(box[0] * w):int(box[2] * w)] = True
    def part(m):
        m = m & valid; n = int(m.sum())
        return {'px': n, 'mean_luma_diff': round(float(d[m].mean()), 5) if n else None, 'changed_frac': round(float((d[m] > thr).mean()), 5) if n else None}
    out = {'all': part(np.ones((h, w), bool)), 'weapon': part(wb), 'world': part(~wb)}
    ys, xs = np.nonzero((d > thr) & valid)
    out['bbox'] = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())] if len(xs) else None
    if out_png:
        os.makedirs(os.path.dirname(out_png), exist_ok=True); C.save(out_png, np.repeat(np.clip(d * 8.0, 0, 1)[..., None], 3, axis=2)); out['heat'] = out_png
    return out


def diff_pairs(cfgs, how):
    if how == 'all': return [(cfgs[i], cfgs[j]) for i in range(len(cfgs)) for j in range(i + 1, len(cfgs))]
    return [(cfgs[0], c) for c in cfgs[1:]]


def shot_point(rig, a, tick, pfile, sc, out_dir, orig, syms, log=print):
    """one frozen pose: every shot config's counters + screenshot, then the pixel diffs between the configs"""
    res = {'tick': tick, 'configs': {}}
    rig.goto(a.scene, sc, a.max_loads); rig.upload(pfile, rig.route_data)
    set_cfg(rig, 'base', orig, syms)
    start = rig.freeze_pan(pfile, tick); res['start_tick'] = start; res['frozen_tick'] = rig.tick()
    rig.settle_frozen()
    for cfg in a.shot_configs:
        set_cfg(rig, cfg, orig, syms); wait_presents(rig, settle_n(cfg))
        c0 = ctr_read(rig); n = wait_presents(rig, 8); c1 = ctr_read(rig); cd = ctr_delta(c0, c1, n)
        per = cd.get('ea', {})
        src = rig.shot(); dst = None
        if src and os.path.isfile(str(src)):
            dst = os.path.join(out_dir, 'shots', 'T%d_%s%s' % (tick, cfg, os.path.splitext(src)[1] or '.bmp'))
            os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copyfile(src, dst)
        res['configs'][cfg] = {'per_frame': per, 'counters': cd, 'presents': n, 'shot': os.path.relpath(dst, out_dir) if dst else str(src)}
        log('   T%d %s: %s, shot %s' % (tick, cfg, ctr_line(cd), res['configs'][cfg]['shot']))
    set_cfg(rig, 'base', orig, syms)
    res['diffs'] = {}
    for x, y in diff_pairs([c for c in a.shot_configs if c in res['configs']], getattr(a, 'diff', 'first')):
        px, py = (os.path.join(out_dir, res['configs'][c]['shot']) for c in (x, y))
        if not (os.path.isfile(px) and os.path.isfile(py)): continue
        res['diffs']['%s_vs_%s' % (x, y)] = pdiff(px, py, os.path.join(out_dir, 'diffs', 'T%d_%s_vs_%s.png' % (tick, x, y)))
    return res


def ctr_line(cd):
    """one line: wraps / smoothing frames / GEAA lines, draws and tested / drawn edges per frame, S-HYB path, GEAA GPU chain span"""
    p = []
    if 'ea' in cd: p.append('ea wraps %s' % cd['ea'].get('wrap'))
    if 'ls' in cd: p.append('ls frames %s bad %s' % (cd['ls'].get('fr'), cd['ls'].get('bad')))
    p.append(' '.join('%s %s' % (nm, cd.get(b, {}).get(f)) for nm, b, f in SEAM_SHOW if b in cd))
    if 'hyc' in cd: p.append('path %s' % cd['hyc'].get('path'))
    if 'gpu_span_us' in cd: p.append('gpu chain %s rigid %s hyb %s us' % tuple(cd['gpu_span_us'].get(k) for k in ('chain', 'rigid', 'hyb')))
    return ', '.join(x for x in p if x)


def time_phase(rig, a, cfg, pfile, sc, route_ticks, orig, syms, log=print):
    res = {'config': cfg, 'pokes': CONFIGS[cfg], 'windows': []}
    rig.goto(a.scene, sc, a.max_loads); rig.upload(pfile, rig.route_data)
    rig.poke32('g_slow_pm', a.slow); rig.poke('g_gov_en', '00')
    set_cfg(rig, cfg, orig, syms)
    t0 = rig.tick(); rig.play(pfile); tw = time.time()
    time.sleep(a.warmup)
    c0 = ctr_read(rig); p0 = rig.con.presents(); last = rig.u32('fa_win'); end = time.time() + a.seconds
    rd = lambda sym, n: rig.con.u32s(sym, n)
    while time.time() < end:
        time.sleep(0.25)
        wn = rig.u32('fa_win')
        if wn == last: continue
        last = wn
        d = rig.hw.fa_decode(rd)
        res['windows'].append({'window': d['window'], 'groups_us': d['groups_us'], 'gpu_busy_us': d['gpu']['busy_us'],
                               'gpu_phases_us': d['gpu']['phases_us'], 'geaa': d.get('geaa')})
    n = rig.con.presents() - p0; c1 = ctr_read(rig); cd = ctr_delta(c0, c1, n)
    res['presents'] = n; res['counters'] = cd
    if 'ea' in c0: res['ea'] = ea_delta(c0['ea'], c1['ea']); res['ea_per_frame'] = cd['ea']
    if 'ls' in c0: res['ls'] = ea_delta(c0['ls'], c1['ls'])
    set_cfg(rig, 'base', orig, syms)
    left = tw + route_ticks / 30.0 - time.time()
    if left > 0 and a.finish_route: time.sleep(left)
    rig.pause(); res['ticks_played'] = (rig.tick() - t0) if t0 is not None else None
    reason = timing_reason(res); res.update(valid=reason is None, reason=reason)
    if reason: log('INVALID: ' + json.dumps({'timing': cfg, 'reason': reason}))
    log('   %s: %d windows, %s' % (cfg, len(res['windows']), ctr_line(cd)))
    return res


def restore(rig, orig, syms=(), log=print):
    """ea_skin / geaa_ls 0 first, then every other used symbol to the build's value read at the start; g_slow_pm, g_b42_stop_tick 0, g_gov_en"""
    order = [x for x in ('ea_skin', 'geaa_ls') if x in syms] + [x for x in syms if x not in ('ea_skin', 'geaa_ls')]
    vals = [(x, 0 if x in ('ea_skin', 'geaa_ls') else orig.get(x, DEFAULTS.get(x) or 0)) for x in order]
    done = {}
    for sym, v in vals + [('g_slow_pm', orig.get('g_slow_pm') or 1000), ('g_b42_stop_tick', 0)]:
        try: rig.poke32(sym, v); done[sym] = v
        except Exception as e: done[sym] = 'FAILED %s' % e; log('restore %s failed: %s' % (sym, e))
    try: rig.poke('g_gov_en', '%02x' % (orig.get('g_gov_en', 1) & 255)); done['g_gov_en'] = orig.get('g_gov_en', 1)
    except Exception as e: done['g_gov_en'] = 'FAILED %s' % e
    return done


def run(rig, a, out_dir, log=print):
    import geaa_accept_job as GA
    top = {'build': a.build, 'scene': a.scene, 'route': a.route, 'mode': getattr(a, 'mode', 'ea'), 'time': time.strftime('%Y-%m-%d %H:%M:%S'),
           'shots': [], 'timing': {}, 'skipped': {}}
    with open(GA.SCENES) as f_: sc_all = json.load(f_)
    sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(a.scene) or {}))
    span = max([a.warmup + a.seconds + 2.0] + [t / 30.0 + 1.0 for t in a.shot_ticks])
    rig.route_data, ticks = GA.route_hrec(sc_all['paths'], a.route.split(','), span); top['route_ticks'] = ticks
    pfile = 'ea_route.inp'; orig = {}; syms = []
    try:
        for c in list(dict.fromkeys(a.shot_configs + a.time_configs)):
            gone = [x for x in OPTIONAL if x in CONFIGS[c] and not rig.has(x)]
            if gone: top['skipped'][c] = 'build has no %s' % ', '.join(gone); log('   %s skipped: %s' % (c, top['skipped'][c]))
        a.shot_configs = [c for c in a.shot_configs if c not in top['skipped']]; a.time_configs = [c for c in a.time_configs if c not in top['skipped']]
        syms = cfg_syms(a.shot_configs + a.time_configs)
        missing = [x for x in list(BASE_NEED) + syms + (['ea_st'] if 'ea_skin' in syms else []) + (['geaa_lsst'] if 'geaa_ls' in syms else []) if not rig.has(x)]
        if missing: top['error'] = 'build %s has no %s (not a task-156 / 156b telem / study / ptagent build)' % (a.build, ', '.join(missing)); return top
        orig = {x: rig.u32(x) for x in syms if x not in ('ea_skin', 'geaa_ls')}
        orig.update({'g_slow_pm': rig.u32('g_slow_pm'), 'g_gov_en': rig.u8('g_gov_en')}); top['orig'] = orig
        try: top['shots_status_before'] = rig.hw.shots('status')
        except Exception as e: top['shots_status_before'] = 'n/a: %s' % e
        for t in a.shot_ticks:
            log('==== shots at tick %d' % t)
            try: top['shots'].append(shot_point(rig, a, t, pfile, sc, out_dir, orig, syms, log))
            except rig.SC.Down: raise
            except rig.SC.Fail as e:
                top['shots'].append({'tick': t, 'error': str(e)}); log('   T%d failed: %s' % (t, e))
                try: set_cfg(rig, 'base', orig, syms); rig.poke32('g_b42_stop_tick', 0); rig.pause()
                except Exception: pass
        for cfg in a.time_configs:
            log('==== timing %s' % cfg)
            try: top['timing'][cfg] = time_phase(rig, a, cfg, pfile, sc, ticks, orig, syms, log)
            except rig.SC.Down: raise
            except rig.SC.Fail as e:
                reason = str(e).strip() or 'timing command failed without an error message'
                top['timing'][cfg] = {'config': cfg, 'error': reason, 'valid': False, 'reason': reason}
                log('INVALID: ' + json.dumps({'timing': cfg, 'reason': reason}))
                try: set_cfg(rig, 'base', orig, syms); rig.pause()
                except Exception: pass
    except rig.SC.Down as e: top['aborted'] = 'console down: %s' % e; log(top['aborted'])
    except rig.SC.Fail as e: top['error'] = str(e); log('setup failed: %s' % e)
    finally:
        top['restore'] = restore(rig, orig, syms, log) if orig else {}
    return top


# ------------------------------------------------------------------------------------------------ analysis (host-tested)
def _med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def timing_reason(ph):
    """Explain every rejected timing, including older results whose invalid reason was null."""
    explicit = ph.get('reason') or ph.get('error')
    if explicit and str(explicit).strip(): return str(explicit).strip()
    if not ph.get('windows'): return 'no timing windows collected'
    if not any((w.get('window') or {}).get('frames', 0) > 0 for w in ph['windows']):
        return 'timing windows contain no frames'
    if 'presents' in ph and ph['presents'] <= 0: return 'present counter did not advance during timing'
    if ph.get('valid') is False: return 'timing marked invalid; no reason recorded'
    return None


def timing_stats(ph):
    if timing_reason(ph): return None
    ws = [w for w in ph.get('windows', []) if (w.get('window') or {}).get('frames')]
    if not ws: return None
    gp = lambda k: _med((w.get('gpu_phases_us') or {}).get(k) for w in ws)
    geaa = [w['geaa']['hook_mean_us'] for w in ws if w.get('geaa')]
    cd = ph.get('counters') or {}
    return {'windows': len(ws), 'frame_us': _med(w['window']['frame_us'] for w in ws), 'cpu_us': _med(w['window']['cpu_us'] for w in ws),
            'gpu_busy_us': _med(w.get('gpu_busy_us') for w in ws), 'gpu_obj_us': gp('OBJ'), 'gpu_wait_us': _med(w['window']['gpu_wait_us'] for w in ws),
            'geaa_hook_us': _med(geaa) if geaa else None, 'geaa_gpu_us': (cd.get('gpu_span_us') or {}).get('chain'),
            'groups_us': {g: _med(w['groups_us'].get(g) for w in ws) for g in (ws[0].get('groups_us') or {})},
            'ea_per_frame': ph.get('ea_per_frame', {}), 'counters': cd}


DELTA_M = ('frame_us', 'cpu_us', 'gpu_busy_us', 'gpu_obj_us', 'geaa_hook_us', 'geaa_gpu_us')


def analyse(top):
    t = {k: timing_stats(v) for k, v in top.get('timing', {}).items()}
    ref = 'base' if 'base' in t else next(iter(t), None)          # (path mode: p_cpu is the reference)
    base = t.get(ref) if ref else None
    delta = {}
    for k, v in t.items():
        if k == ref or not v or not base: continue
        delta[k] = {m: (None if v[m] is None or base[m] is None else round(v[m] - base[m], 1)) for m in DELTA_M}
    cs = [c for s in top.get('shots', []) for c in (s.get('configs') or {}).values()]
    bad = sum((p.get('ea') or {}).get('bad', 0) + (p.get('ls') or {}).get('bad', 0) for p in top.get('timing', {}).values()) + \
          sum(c['per_frame'].get('bad', 0) + ((c.get('counters') or {}).get('ls') or {}).get('bad', 0) for c in cs)
    wrapped = any((p.get('ea_per_frame') or {}).get('wrap') for k, p in top.get('timing', {}).items() if k != 'base')
    shots = {s['tick']: {c: v['shot'] for c, v in (s.get('configs') or {}).items()} for s in top.get('shots', []) if 'configs' in s}
    diffs = {s['tick']: s.get('diffs') or {} for s in top.get('shots', []) if 'configs' in s}
    return {'timing': t, 'invalid_timing': {k: why for k, ph in top.get('timing', {}).items() if (why := timing_reason(ph))}, 'reference': ref, 'delta_vs_base': delta, 'restore_bad': bad, 'any_wrapped': wrapped, 'shots': shots, 'diffs': diffs}


def _dl(d):
    if not d or d.get('error'): return 'n/a (%s)' % (d or {}).get('error')
    f = lambda p: '%s / %s' % (d[p]['mean_luma_diff'], d[p]['changed_frac'])
    return 'all %s, weapon %s, world %s (mean |dY| / changed share)' % (f('all'), f('weapon'), f('world'))


def summary(top, an=None):
    an = an or analyse(top)
    L = ['EDGE AA (task 156 / 156b / BUG-043 paths) build %s mode %s scene %s route %s (%s)' % (top.get('build'), top.get('mode'), top.get('scene'), top.get('route'), top.get('time'))]
    if top.get('error'): L.append('ERROR: %s' % top['error'])
    if top.get('aborted'): L.append('ABORTED: %s' % top['aborted'])
    for c, why in (top.get('skipped') or {}).items(): L.append('SKIPPED %s: %s' % (c, why))
    L.append('timing (median of the 106a windows, us / frame; governor off; deltas vs %s; geaa gpu = the GEAA chain GPU span mean):' % an.get('reference'))
    for k, v in an['timing'].items():
        if not v:
            reason = (an.get('invalid_timing') or {}).get(k) or timing_reason(top['timing'][k]) or 'timing statistics unavailable'
            L.append('  %-14s INVALID: %s' % (k, reason)); continue
        d = an['delta_vs_base'].get(k) or {}
        L.append('  %-14s frame %s cpu %s gpu busy %s gpu OBJ %s geaa hook %s geaa gpu %s | d: frame %s cpu %s gpu %s OBJ %s geaa %s geaa gpu %s' % (
            k, v['frame_us'], v['cpu_us'], v['gpu_busy_us'], v['gpu_obj_us'], v['geaa_hook_us'], v['geaa_gpu_us'],
            d.get('frame_us'), d.get('cpu_us'), d.get('gpu_busy_us'), d.get('gpu_obj_us'), d.get('geaa_hook_us'), d.get('geaa_gpu_us')))
        L.append('  %-14s per frame: %s' % ('', ctr_line(v['counters'])))
    L.append('shots (pixel-matched per tick; per config the per-frame counters):')
    for s in top.get('shots', []):
        if 'error' in s: L.append('  T%s: FAILED %s' % (s.get('tick'), s['error'])); continue
        L.append('  T%d (frozen at %s):' % (s['tick'], s.get('frozen_tick')))
        for c, v in s['configs'].items():
            L.append('    %-13s %s | %s%s' % (c, v['shot'], ctr_line(v.get('counters') or {}),
                     (' | dist bins ' + '/'.join(str(v['per_frame'].get(n, 0)) for n in EA_NAMES[10:])) if v['per_frame'] else ''))
        for pr, d in (s.get('diffs') or {}).items(): L.append('    diff %-22s %s' % (pr, _dl(d)))
    L.append('restore check: BAD %d (must be 0); ea wrapped anything: %s' % (an['restore_bad'], an['any_wrapped']))
    L.append('restore: %s' % json.dumps(top.get('restore')))
    return '\n'.join(L) + '\n'


def rc_of(top, require_timing=False):
    """0 ok / 1 a command or shot failed / 2 setup / 3 console down. An INVALID timing (no windows, no frames, presents not
    advancing: a measurement that gave no data, not a failed command) keeps rc 0, its reason is printed in the log and summary,
    so one empty scene does not stop an unattended queue (194b, review finding 6). require_timing (--require-timing) makes it rc 1."""
    if top.get('aborted'): return 3
    if top.get('error'): return 2
    ph = list(top.get('timing', {}).values()) + top.get('shots', [])
    shot_failed = any(str(c.get('shot', '')).startswith('failed') for s in top.get('shots', []) for c in (s.get('configs') or {}).values())
    invalid = require_timing and any(timing_reason(p) for p in top.get('timing', {}).values())
    return 1 if not ph or shot_failed or any('error' in p for p in ph) or invalid else 0


class JobRig:
    """bug042_pan_job.Rig (geaa_accept_job.Rig + freeze_pan / settle_frozen) + hw for the decoders"""
    def __init__(self, rel, out_dir, build):
        import bug042_pan_job as B
        self._r = B.Rig(rel, out_dir, build); self.hw, self.SC, self.con = self._r.hw, self._r.SC, self._r.con

    def __getattr__(self, k): return getattr(self._r, k)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--scene', default='b30_battle'); ap.add_argument('--route', default='pan_only')
    ap.add_argument('--mode', choices=sorted(MODES), default='ea', help='default config sets: ea (task 156), ls (156b line smoothing), path (BUG-043), lod (151c)')
    ap.add_argument('--shot-ticks', default='45,120,200,280'); ap.add_argument('--shot-configs'); ap.add_argument('--time-configs')
    ap.add_argument('--diff', choices=('first', 'all'), help='pixel diffs per tick: every config vs the first (ea / ls) or all pairs (path)')
    ap.add_argument('--seconds', type=float, default=16.0); ap.add_argument('--warmup', type=float, default=6.0)
    ap.add_argument('--slow', type=int, default=1000, help='g_slow_pm (1000 native, 1910 stock 733 MHz emulation)')
    ap.add_argument('--max-loads', type=int, default=32)
    ap.add_argument('--no-finish-route', dest='finish_route', action='store_false')
    ap.add_argument('--tag'); ap.add_argument('--analyse', metavar='RUN_DIR')
    ap.add_argument('--crash-hunt', action='store_true', help='require this build as the recorded HDD reset default')
    ap.add_argument('--require-timing', action='store_true', help='rc 1 when any timing phase is INVALID (default: rc 0, the reason is printed)')
    a = ap.parse_args(argv)
    if a.analyse:
        top = json.load(open(os.path.join(a.analyse, 'result.json'))); txt = summary(top)
        open(os.path.join(a.analyse, 'summary.txt'), 'w').write(txt); print(txt, end=''); return 0
    if not a.build: ap.error('BUILD (or --analyse RUN_DIR)')
    md = MODES[a.mode]; a.shot_configs = a.shot_configs or md['shots']; a.time_configs = a.time_configs or md['time']; a.diff = a.diff or md['diff']
    a.shot_ticks = [int(x) for x in a.shot_ticks.split(',') if x.strip()]
    a.shot_configs = [x.strip() for x in a.shot_configs.split(',') if x.strip()]
    a.time_configs = [x.strip() for x in a.time_configs.split(',') if x.strip()]
    bad = [c for c in a.shot_configs + a.time_configs if c not in CONFIGS]
    if bad: ap.error('unknown config %s (%s)' % (bad, ', '.join(CONFIGS)))
    if any(t <= 0 or t > 3000 for t in a.shot_ticks): ap.error('--shot-ticks 1..3000')
    if not 1000 <= a.slow <= 4000: ap.error('--slow: per mille 1000..4000')
    import hw
    rel = 'mod/telemetry/edgeaa/%s_%s' % (a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))
    out_dir = os.path.join((os.environ.get('HW_DATA_DIR') or MOD), *rel.split('/')[1:]); os.makedirs(out_dir, exist_ok=True)
    tok = hw.acquire('pm', task='156 edge aa (%s)' % a.mode, ttl=3600); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    rc = 2
    try:
        print('ensure_build', hw.ensure_build(a.build, require_deployed=a.crash_hunt), flush=True)
        top = run(JobRig(rel, out_dir, a.build), a, out_dir, log=lambda s: print(s, flush=True))
        jdump(top, os.path.join(out_dir, 'result.json'))
        an = analyse(top); jdump(an, os.path.join(out_dir, 'analysis.json'))
        txt = summary(top, an); open(os.path.join(out_dir, 'summary.txt'), 'w').write(txt); print(txt, end=''); print('out', out_dir)
        rc = rc_of(top, a.require_timing)
        inv = an.get('invalid_timing') or {}
        if inv and not a.require_timing: print('INVALID timings (rc 0 kept; --require-timing makes this rc 1): %s' % json.dumps(inv), flush=True)
    finally:
        try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
