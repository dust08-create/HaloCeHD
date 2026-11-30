#!/usr/bin/env python3
"""Task 144: contrast freshness A/B (telem BUILD, HW bridge/pm lease).

  python3 tools/measure/ctr_fresh_job.py BUILD --seconds 6
  python3 tools/measure/ctr_fresh_job.py --analyse telemetry/ctr_fresh/RUN/result.json

Each scene/rate/mode reloads the saved core using task 127's scene preparation.
Separate cost (reference off) and disagreement (reference on) takes. The latter
saves up to 48 rotating quarter-sampled part-instance records on issue frames;
after that SAME scene's coarse grid lands, compare one penalty step from the
saved pre-update state against the actual decision. No synchronous GPU wait or
additional GPU pass. Raw (unsmoothed) disagreement is also reported. HIER refined
records are separated because their sampling density differs from coarse grids.

Task 144c: 'disagreement' (one smoothed step from the saved state) is a DECISION
metric and is structurally ~0 for settled instances (30-frame hold, 2-step
deadband): it cannot detect staleness. The staleness metrics are
raw_disagreement, weight_delta_mean (|live - fresh| weight, 0..255) and
weight_moved_fraction (|dw| >= 64, ~4.5 contrast units). Results captured before
144c lack wsum/wmov: --analyse reports those as None (raw_disagreement is there).
The sample describes issue frames, not all frames, and is bounded/order biased.

Routes are HREC fast_pan/fast_pan_180, with bounded stick calibration to observed
render-camera deg/s (90/180 targets). Actual speed, issue cadence and sample
coverage must be inspected; unsupported speeds are flagged, never assumed.
Shipping fast-turn KEEP remains enabled unless --allow-fast-updates is supplied.
Use --coarse-only to remove HIER density as a confound. All changed pokes restore
to their original values, including g_slow_pm=1910. RAW LITTLE-ENDIAN poke bytes.
Exit 0: complete usable captures; 1: incomplete/rate or sample failure; 2: setup;
3: console down. No visual-quality verdict is inferred from disagreement alone.
"""
import argparse
import json
import math
import os
import struct
import sys
import time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path[:0] = [os.path.join(MOD, 'tools'), os.path.join(MOD, 'tools', 'aa_eval'), os.path.dirname(__file__)]
import geaa_accept_job as GA

# ABI: src/seam_ctr.c CF_*: a 16-bin age histogram (15 = >=15), then task 144c's reading deltas.
FIELDS = ('frames cpu cpumax cpulast hcpu reproj reprojn uses agesum agemax rot rotmax trans transmax '
          'flips recn frozen refn diff rawdiff refhier refus refdrop refhdiff reffrozen useus').split()
FIELDS += ['age%d' % i for i in range(16)]
FIELDS += ['wsum', 'wmov']
NEW144C = ('wsum', 'wmov')                       # absent from pre-144c captures (42 words)
MODES = {'current': (2, 6, 0), 'every': (1, 45, 0),
         'every_reproject': (1, 45, 1), 'current_reproject': (2, 6, 1),
         'stale15': (15, 6, 0)}   # 144c positive control (opt-in): >= 15-frame-old data must move MORE records than 'every'
DEFAULT_MODES = 'current,every,every_reproject,current_reproject'
KNOBS = ('seam_ctrevery', 'seam_ctrrpf', 'seam_ctrreproj', 'seam_ctrmotion', 'seam_ctrref', 'seam_ctr')
POKES = [(k, 4) for k in KNOBS] + [('g_slow_pm', 4), ('seam_sbud', 4), ('seam_dbg', 4),
        ('set_popts', 1), ('g_gov_en', 1), ('set_msaa_sp', 1), ('g_seam_force', 1), ('0x2FAB50', 1)]  # shared scene-prep deathless flag


def metrics(before, after):
    """Pure analysis; cumulative u32 deltas, maxima are lifetime gauges, not deltas."""
    d = lambda block, key: (after[block][key] - before[block][key]) & 0xffffffff
    c = {k: d('fresh', k) for k in FIELDS if k not in ('cpumax', 'cpulast', 'agemax', 'rotmax', 'transmax')
         and (k in after['fresh'] or k not in NEW144C)}
    frames, uses, refs = c['frames'], c['uses'], c['refn']
    div = lambda a, b: round(a / b, 6) if b else None
    gn, gus = d('cst', 'gpu_n'), d('cst', 'gpu_us_sum')
    hiern = d('hier', 'n'); hierus = d('hier', 'us')
    coarse_refs = refs - c['refhier']
    seconds = after['t'] - before['t']
    return dict(frames=frames, seconds=seconds, fps=div(frames, seconds),
                cpu_read_build_us_per_frame=div(c['cpu'], frames),
                cpu_read_build_max_us_lifetime=after['fresh']['cpumax'],
                cpu_hier_read_us_per_frame=div(c['hcpu'], frames),
                cpu_reproject_us_per_frame=div(c['reproj'], 16 * frames),
                cpu_age_telemetry_us_per_frame=div(c['useus'], 16 * frames),
                cpu_reference_us_per_frame=div(c['refus'], frames),
                cpu_contrast_record_us_per_frame=div(d('cst', 'query_us16'), 16 * frames),
                gpu_coarse_us_per_issue=div(gus, gn), gpu_coarse_samples=gn,
                gpu_coarse_us_per_frame=div(gus, frames),
                gpu_hier_us_per_issue=div(hierus, hiern), gpu_hier_us_per_frame=div(hierus, frames),
                issues_per_frame=div(d('cst', 'issued'), frames),
                grid_uses=uses, grid_age_mean_frames=div(c['agesum'], uses),
                grid_age_max_frames_lifetime=after['fresh']['agemax'],
                grid_age_histogram=[c['age%d' % i] for i in range(16)],
                rotation_chord_mrad_mean=div(c['rot'], uses),
                rotation_max_deg_lifetime=math.degrees(2 * math.asin(min(after['fresh']['rotmax'] / 2000, 1))),
                translation_mean_world_units=div(c['trans'], 1000 * uses),
                translation_max_world_units_lifetime=after['fresh']['transmax'] / 1000,
                measured_deg_s=div(d('cst', 'turn_sum_cdeg') / 100, seconds),
                penalty_changes_per_frame=div(c['flips'], frames), records=c['recn'],
                frozen_fraction=div(c['frozen'], c['recn']), reference_records=refs,
                reference_fraction_of_records=div(refs, c['recn']), reference_kept_records=c['reffrozen'],
                disagreement=div(c['diff'], refs), raw_disagreement=div(c['rawdiff'], refs),
                weight_delta_mean=div(c['wsum'], refs) if 'wsum' in c else None,
                weight_moved_fraction=div(c['wmov'], refs) if 'wmov' in c else None,
                coarse_disagreement=div(c['diff'] - c['refhdiff'], coarse_refs),
                coarse_reference_records=coarse_refs, hier_reference_records=c['refhier'],
                hier_disagreement=div(c['refhdiff'], c['refhier']), reference_drops=c['refdrop'])


class Rig(GA.Rig):
    def snapshot(self):
        con = self.con
        # Live captures need a build with task 144c (44 words); older captures are only re-analysed offline.
        blocks = [('fresh', 'seam_cfresh', FIELDS), ('cst', 'seam_cst', self.hw.SM_CST),
                  ('hier', 'seam_cgm', ['%d' % i for i in range(24)])]
        data = con._call(self.hw._peek_many, [(con.addr(s), len(names) * 4) for _, s, names in blocks])
        out = {'t': time.monotonic()}
        for key, sym, names in blocks:
            out[key] = dict(zip(names, struct.unpack('<%dI' % len(names), data[con.addr(sym)])))
        out['hier'] = dict(n=out['hier']['15'], us=out['hier']['16'])
        # hw.py names are deliberately resolved here; the pure fixture ABI stays compact.
        cs = out['cst']
        out['cst'] = dict(issued=cs['iss'], gpu_n=cs['gn'], gpu_us_sum=cs['gus'], turn_sum_cdeg=cs['turnsum'], query_us16=cs['qcy'])
        return out

    def stop(self):
        self.con._call(self.hw.agent, 'play', 10, on=False)
        self.pause()


def take(rig, seconds, warmup=1.0):
    """Long route stays in motion throughout both batched snapshots, then stops."""
    try:
        rig.play('cf_route.inp')
        time.sleep(warmup)
        before = rig.snapshot()
        time.sleep(seconds)
        after = rig.snapshot()
        return dict(before=before, after=after, metrics=metrics(before, after))
    finally:
        rig.stop()


def route(paths, rate, rx):
    import sweep_console as SC
    name = 'fast_pan' if rate == 90 else 'fast_pan_180'
    segments = [dict(s, rx=(rx if s.get('rx', 0) > 0 else -rx)) if s.get('rx') else dict(s)
                for s in paths[name]['segments']]
    segments *= 30  # ample room for command latency; explicitly stopped by take()
    if SC.dead_sticks(segments): raise ValueError('fast pan in dead zone')
    return SC.hrec(segments, 'ctr_fresh %d deg/s target' % rate)


def calibrate(rig, paths, rate):
    """Five bounded trials; retain closest measured rate even if target is unreachable."""
    low, high, best, trials = 9001, 32767, None, []
    rx = 20000 if rate == 90 else high
    for _ in range(5):
        rig.upload('cf_route.inp', route(paths, rate, rx))
        trial = take(rig, 1.5)['metrics']
        speed = trial['measured_deg_s'] or 0
        trials.append(dict(rx=rx, measured_deg_s=speed))
        if best is None or abs(speed - rate) < abs(best['measured_deg_s'] - rate): best = trials[-1]
        if abs(speed - rate) <= rate * .10: break
        if speed < rate: low = rx + 1
        else: high = rx - 1
        if low > high: break
        rx = (low + high) // 2
    return dict(best, target_deg_s=rate, target_met=abs(best['measured_deg_s'] - rate) <= rate * .20, trials=trials)


def apply(rig, mode, a, reference):
    every, rows, reproj = MODES[mode]
    values = dict(seam_ctrevery=every, seam_ctrrpf=rows, seam_ctrreproj=reproj,
                  seam_ctrmotion=int(a.allow_fast_updates), seam_ctrref=int(reference),
                  seam_ctr=0 if a.coarse_only else 5 << 24, g_slow_pm=a.slow_pm,
                  seam_sbud=0, seam_dbg=0)
    for sym, val in values.items(): rig.poke32(sym, val)
    rig.poke('set_popts', '00'); rig.poke('g_gov_en', '01')
    return values


def restore(rig, original):
    done = {}
    for sym, n in reversed(POKES):
        if sym not in original: continue
        try:
            rig.poke(sym, struct.pack('<I', original[sym]).hex() if n == 4 else '%02x' % original[sym])
            done[sym] = original[sym]
            if sym == 'set_msaa_sp': rig.poke('OCC_telem_apply_req', '01')
        except Exception as exc: done[sym] = 'FAILED: %s' % exc
    return done


def usable(take_, reference, target):
    m = take_['metrics']
    return (m['frames'] >= 10 and m['measured_deg_s'] is not None
            and abs(m['measured_deg_s'] - target) <= target * .25
            and (m['reference_records'] > 0 if reference else m['gpu_coarse_samples'] > 0))


def write(top, directory):
    GA.jdump(top, os.path.join(directory, 'result.json'), indent=1)
    lines = ['Contrast freshness: %s, build %s' % ('CAPTURED' if top.get('complete') else 'INCOMPLETE', top['build'])]
    for key, item in top['takes'].items():
        if 'metrics' not in item: lines.append('%s: %s' % (key, item.get('error'))); continue
        m = item['metrics']
        lines.append('%s: %.1f deg/s, CPU read/build %s us/f, GPU %s us/f (%s us/issue), record CPU %s us/f (reproject %s), age %s f, '
                     'STALENESS raw %s |dw| %s moved %s, decision(1-step) %s (%d refs), frozen %s'
                     % (key, m['measured_deg_s'] or 0, m['cpu_read_build_us_per_frame'], m['gpu_coarse_us_per_frame'],
                        m['gpu_coarse_us_per_issue'], m['cpu_contrast_record_us_per_frame'], m['cpu_reproject_us_per_frame'], m['grid_age_mean_frames'],
                        m['raw_disagreement'], m.get('weight_delta_mean'), m.get('weight_moved_fraction'), m['disagreement'], m['reference_records'], m['frozen_fraction']))
    lines.append('Restore-to-start: %s (g_slow_pm 1910 is the owner ini value, not a job default).' % top.get('restore'))
    txt = '\n'.join(lines) + '\n'
    with open(os.path.join(directory, 'summary.txt'), 'w') as stream: stream.write(txt)
    return txt


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('build', nargs='?'); ap.add_argument('--analyse')
    ap.add_argument('--scenes', default='b30_battle,battle1'); ap.add_argument('--modes', default=DEFAULT_MODES)
    ap.add_argument('--rates', default='90,180'); ap.add_argument('--seconds', type=float, default=6)
    ap.add_argument('--allow-fast-updates', action='store_true'); ap.add_argument('--coarse-only', action='store_true')
    ap.add_argument('--slow-pm', type=int, default=1000); ap.add_argument('--max-loads', type=int, default=32); ap.add_argument('--tag')
    a = ap.parse_args(argv)
    if a.analyse:
        top = GA.jload(a.analyse)
        for item in top['takes'].values():
            if 'before' in item: item['metrics'] = metrics(item['before'], item['after'])
        print(write(top, os.path.dirname(os.path.abspath(a.analyse))), end=''); return 0
    if not a.build: ap.error('BUILD or --analyse required')
    modes, scenes, rates = a.modes.split(','), a.scenes.split(','), [int(x) for x in a.rates.split(',')]
    if (a.seconds < 2 or a.max_loads < 2 or not 1000 <= a.slow_pm <= 10000 or not modes
            or any(m not in MODES for m in modes) or any(r not in (90, 180) for r in rates)):
        ap.error('invalid modes/rates/duration/load limit/slow-pm')
    config = GA.jload(GA.SCENES)
    if any(s not in config['scenes'] for s in scenes): ap.error('unknown scene')
    import hw
    rel = 'mod/telemetry/ctr_fresh/%s_%s' % (a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))
    directory = os.path.join((os.environ.get('HW_DATA_DIR') or MOD), *rel.split('/')[1:]); os.makedirs(directory, exist_ok=True)
    top = dict(build=a.build, options=vars(a), takes={}, calibration={}, complete=False)
    token = hw.acquire('pm', task='144 contrast freshness', ttl=3600)
    token = token['token'] if isinstance(token, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', token; hw.OWNER, hw.TOKEN = 'pm', token
    original, rig, rc = {}, None, 2
    try:
        hw.ensure_build(a.build)
        rig = Rig(rel, a.build)
        GA.retry_result(rig, top)
        if not all(rig.has(s) for s in KNOBS + ('seam_cfresh', 'seam_cst', 'seam_cgm')):
            raise ValueError('task-144 telem build and all sidecars required')
        for sym, n in POKES: original[sym] = rig.u32(sym) if n == 4 else rig.u8(sym)
        for scene in scenes:
            sc = dict(config['defaults'], **config['scenes'][scene])
            for rate in rates:
                def calibration_phase(attempt):
                    rig.goto(scene, sc, a.max_loads); rig.seam_mode(); apply(rig, 'current', a, False)
                    return calibrate(rig, config['paths'], rate)
                cal = GA.run_phase(rig, '%s/%d/calibration' % (scene, rate), calibration_phase)
                top['calibration']['%s/%d' % (scene, rate)] = cal
                for mode in modes:
                    for reference in (False, True):
                        key = '%s/%d/%s/%s' % (scene, rate, mode, 'reference' if reference else 'cost')
                        def take_phase(attempt):
                            rig.goto(scene, sc, a.max_loads); rig.seam_mode()
                            pokes = apply(rig, mode, a, reference)
                            rig.upload('cf_route.inp', route(config['paths'], rate, cal['rx']))
                            item = take(rig, a.seconds)
                            item.update(pokes=pokes, usable=usable(item, reference, rate))
                            return item
                        item = GA.run_phase(rig, key, take_phase)
                        top['takes'][key] = item
                        print(key, json.dumps(item['metrics']), flush=True); write(top, directory)
        top['complete'] = bool(top['takes']) and all(v['usable'] for v in top['takes'].values())
        rc = 0 if top['complete'] else 1
    except Exception as exc:
        top['error'] = '%s: %s' % (type(exc).__name__, exc)
        rc = 3 if rig is not None and isinstance(exc, rig.SC.Down) else 2
    finally:
        if rig is not None: top['restore'] = restore(rig, original)
        if any(isinstance(v, str) and v.startswith('FAILED') for v in top.get('restore', {}).values()): rc = 1; top['complete'] = False
        print(write(top, directory), end='', flush=True)
        try: hw.release('pm', token)
        except Exception as exc: print('lease release failed:', exc, flush=True)
    return rc


if __name__ == '__main__': sys.exit(main())
