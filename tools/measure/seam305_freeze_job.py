#!/usr/bin/env python3
"""seam305_freeze_job.py - #305 same-frame A/B picture (holds the pm lease). A pta build.

  python3 tools/measure/seam305_freeze_job.py --build t305fpta [--map a10] [--hold-tick 230] [--tag 305p]

START, to_game MAP via=pc fresh, poll the game tick, hw.pause() (game_speed 0; the presents keep counting, the same frame is drawn again and again) at --hold-tick,
then on that one held scene: g_seam_on 1 -> screenshot, g_seam_on 0 -> screenshot, g_seam_on 1 -> screenshot; SEAM counters (RUNS, SKNOSNAP, DRAWS, LINES) and the tick
before / after each shot are recorded (the tick must not move). Resumes at the end. Output: <data_dir>/telemetry/305/<tag>_<time>/result.json + screenshots/shotNNNN.png (PC mirror)."""
import argparse, json, os, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('HW_JOB', '1')
sys.path.insert(0, os.path.join(MOD, 'tools'))
import hw

T0 = time.time()
def log(*a): print('[%6.1f]' % (time.time() - T0), *a, flush=True)
def A(sym): return hw._resolve(sym)[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--build', default=''); ap.add_argument('--map', default='a10'); ap.add_argument('--hold-tick', type=int, default=230); ap.add_argument('--scene', default=''); ap.add_argument('--tag', default='305p')
    a = ap.parse_args()
    out_dir = os.path.join(hw.data_dir(), 'telemetry', '305', '%s_%s' % (a.tag, time.strftime('%Y%m%d-%H%M%S'))); os.makedirs(out_dir, exist_ok=True)
    tok = hw.acquire('pm', task='305 geaa freeze', ttl=900); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    top = {'map': a.map, 'out_dir': out_dir, 'args': vars(a), 'shots': []}; rc = 2
    def save(): json.dump(top, open(os.path.join(out_dir, 'result.json'), 'w'), indent=1, default=str)
    try:
        if a.build: top['ensure_build'] = hw.ensure_build(a.build, retry=True); log('ensure_build', a.build)
        sa, son = A('seam_st'), A('g_seam_on'); occ = A('occ_last')
        try: hw.press('START', 6, 30)
        except Exception as e: log('press START failed', repr(e))
        if a.scene:                                                   # a saved gameplay scene (agent/hw_scenes.json: map, difficulty, pose), camera still after the load
            top['load'] = hw.scene_prepare(a.scene, via='pc'); a.hold_tick = 0; time.sleep(4.0)
        else: top['load'] = hw.to_game(a.map, via='pc', fresh=True)
        for sym in ('set_fps_sp', 'set_fps'): hw.poke(sym, '01')
        gt = hw._u32(0x2F8CA0)
        def snap():
            r = hw._peek_many([(gt, 0x20), (sa, 64 * 4), (occ, 52), (son, 1)], batch=True)
            sm = struct.unpack('<64I', r[sa]); oc = struct.unpack('<13I', r[occ])
            return {'ticks': struct.unpack_from('<I', r[gt], 0xC)[0], 'RUNS': sm[0], 'SKNOSNAP': sm[10], 'seam': list(sm), 'windows': oc[12], 'on': r[son][0]}
        end = time.time() + 60; s = snap()
        while s['ticks'] < a.hold_tick and time.time() < end: s = snap()
        top['before_pause'] = s; log('at tick', s['ticks'], 'windows', s['windows'])
        top['pause'] = hw.pause(); log('paused', top['pause'])
        for on in (1, 0, 1):
            hw.poke('g_seam_on', '%02x' % on); hw.poke('g_seam_menu', '%02x' % on); time.sleep(1.0)
            s0 = snap(); sh = hw.screenshot(fetch=True); s1 = snap()
            top['shots'].append({'on': on, 'before': s0, 'after': s1, 'file': sh.get('file'), 'fetched': sh.get('fetched')}); log('shot', on, s0['ticks'], s1['ticks'], s0['seam'][0], s1['seam'][0], (sh.get('fetched') or {}).get('local')); save()
        try: top['resume'] = hw.resume()
        except Exception as e: top['resume'] = repr(e)
        rc = 0
    except Exception as e:
        import traceback; top['error'] = repr(e); top['tb'] = traceback.format_exc(); log('ERROR', repr(e)); print(top['tb'])
    finally:
        try: save()
        except Exception: pass
        try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
        print('out', out_dir)
    return rc


if __name__ == '__main__':
    sys.exit(main())
