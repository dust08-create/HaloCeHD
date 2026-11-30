#!/usr/bin/env python3
"""BUG-044 hardware A/B; reuses bug042_pan_job.Rig and edgeaa_job's Present wait.
python3 tools/measure/light_scissor_job.py BUILD --scene battle1 --shot-ticks 45,90,120,150,200,280
Same frozen fight/camera for L1 on, off, on again, then all light scissors off.
L1 off uses PERF OPTS bit 0x40 (equivalent to GL_LTRI=2); 0x02 alone is the
sphere/cone scissor and is tested separately. Governor + AQ held off, radius
full, resolution fixed at 720p. Captures are evidence for visual review, not an
automatic claim that a frame contains Covenant fire or that the bug is fixed.
Output telemetry/light_scissor/<tag>_<time>/result.json + shots/*.bmp. Exit
0 captures complete, 1 capture/pose failure, 2 setup, 3 console down. Holds pm lease.
"""
import argparse
import json
import os
import shutil
import sys
import time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in ('tools', 'tools/measure', 'tools/aa_eval'): sys.path.insert(0, os.path.join(MOD, p))
import bug042_pan_job as B
import edgeaa_job as EJ
import geaa_accept_job as GA

CONFIGS = ('on', 'off', 'on_again', 'scissors_off')


def signed32(v): return v - 0x100000000 if v & 0x80000000 else v


def configure(rig, orig, config):
    # gov glue derives mr/live from zero levels each frame; perf mask persists.
    mask = orig['g_popts_mask'] | 0x42
    if config == 'off': mask &= ~0x40
    if config == 'scissors_off': mask &= ~0x42
    for sym, value in (('g_gov_en', 0), ('set_popts', 0), ('set_res_sp', 3), ('set_dyn_sp', 0),
                       ('g_popts_mask', mask), ('g_popts_last', 255)):
        rig.poke(sym, '%02x' % value)
    rig.poke32('g_slow_pm', 1000)
    rig.apply_settings()
    EJ.wait_presents(rig, 12)
    if rig.u8('g_popts_eff') & 0x42 != mask & 0x42 or rig.u32('g_gov_lv'):
        raise rig.SC.Fail('light clip mask / full radius did not settle')
    return mask


def capture(rig, a, out_dir, log=print):
    top = {'build': a.build, 'scene': a.scene, 'route': a.route, 'shots': []}; orig = {}
    try:
        need = ('g_popts_mask', 'g_popts_eff', 'g_popts_last', 'g_gov_en', 'set_popts', 'set_res_sp', 'set_dyn_sp',
                'g_b42_stop_tick', 'g_slow_pm', 'g_gov_lv', 'g_lgt_last_m', 'g_lgt_last_t', 'g_lsc_last_n')
        missing = [s for s in need if not rig.has(s)]
        if missing: raise rig.SC.Fail('missing telem controls: %s' % missing)
        orig = B.read_orig(rig); top['orig'] = orig
        scenes = B.jload(GA.SCENES)
        sc = dict(scenes.get('defaults', {}), **scenes['scenes'][a.scene])
        route_data, _ = GA.route_hrec(scenes['paths'], a.route.split(','), max(a.shot_ticks) / 30.0 + 1)
        for tick in a.shot_ticks:
            rig.goto(a.scene, sc, a.max_loads)
            configure(rig, orig, 'on'); rig.upload('lsc161.inp', route_data)
            start = rig.freeze_pan('lsc161.inp', tick); rig.settle_frozen()
            pose = rig.calm_pose(); row = {'tick': tick, 'start_tick': start, 'pose': pose, 'configs': {}}
            top['shots'].append(row)
            for config in CONFIGS:
                mask = configure(rig, orig, config)
                src = rig.shot()
                if not src or not os.path.isfile(str(src)): raise rig.SC.Fail('screenshot failed: %s' % src)
                dst = os.path.join(out_dir, 'shots', 'T%d_%s%s' % (tick, config, os.path.splitext(src)[1]))
                os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copyfile(src, dst)
                actual = rig.calm_pose(); differences = B.view_differences(pose, actual)
                row['configs'][config] = {'mask': mask, 'effective': rig.u8('g_popts_eff'), 'pose': actual,
                    'pose_differences': differences, 'shot': os.path.relpath(dst, out_dir),
                    'light_passes': rig.u32('g_lsc_last_n'), 'multi_draws': rig.u32('g_lgt_last_m'),
                    'triangle_per_mille': signed32(rig.u32('g_lgt_last_t'))}
                if any(not d['accepted'] for d in differences): raise rig.SC.Fail('frozen pose drift: %s' % differences)
                log('T%d %s: %s' % (tick, config, row['configs'][config]))
    except rig.SC.Down as e: top['aborted'] = str(e)
    except rig.SC.Fail as e: top['error'] = str(e)
    finally:
        top['restore'] = B.restore(rig, orig, log) if orig else {}
    return top


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build'); ap.add_argument('--scene', default='battle1'); ap.add_argument('--route', default='pan_only')
    ap.add_argument('--shot-ticks', default='45,90,120,150,200,280'); ap.add_argument('--max-loads', type=int, default=32)
    ap.add_argument('--tag'); a = ap.parse_args(argv)
    try: a.shot_ticks = [int(t) for t in a.shot_ticks.split(',')]
    except ValueError: ap.error('--shot-ticks: comma-separated integers')
    if not a.shot_ticks or any(t < 1 or t > 3000 for t in a.shot_ticks): ap.error('--shot-ticks: 1..3000')
    scenes = B.jload(GA.SCENES)
    if a.scene not in scenes['scenes']: ap.error('unknown scene: %s' % a.scene)
    if any(p not in scenes['paths'] for p in a.route.split(',')): ap.error('unknown route: %s' % a.route)
    import hw
    rel = 'mod/telemetry/light_scissor/%s_%s' % (a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))
    out = os.path.join((os.environ.get('HW_DATA_DIR') or MOD), *rel.split('/')[1:]); os.makedirs(out, exist_ok=True)
    tok = hw.acquire('pm', task='161 light scissor', ttl=3600); token = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', token; hw.OWNER, hw.TOKEN = 'pm', token
    try:
        print('ensure_build', hw.ensure_build(a.build), flush=True)
        top = capture(B.Rig(rel, out, a.build), a, out, log=lambda s: print(s, flush=True))
        B.jdump(top, os.path.join(out, 'result.json')); print('out', out, flush=True)
        if top.get('aborted'): return 3
        if top.get('error') or any(str(v).startswith('FAILED') for v in top['restore'].values()): return 1
        return 0
    finally:
        hw.OWNER, hw.TOKEN = 'pm', token; print('release', hw.release('pm', token), flush=True)


if __name__ == '__main__': sys.exit(main())
