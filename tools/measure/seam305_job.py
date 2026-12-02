#!/usr/bin/env python3
"""seam305_job.py - #305 hardware job (holds the pm lease): GEAA on the BSP-less opening shot of a10. A pta build with the pt_ft ring (t305epta).

  python3 tools/measure/seam305_job.py --build t305epta [--map a10] [--burst-tick 240] [--shot-tick 0 = none (a screenshot costs ~8 s of cinematic)] [--ring-tick 355] [--bin 20] [--tag 305b]

Two passes of the same deterministic cinematic, SEAM ON then SEAM OFF (g_seam_on poked to 0 right after the load): the A/B is per game tick, not per time.
Each pass: ensure_build (first), to_game MAP via=pc fresh, FRAME RATE 60, a burst armed (16 frames, 512x288, hook) and triggered at --burst-tick, back-to-back samples
(one peek_many: game ticks, occ_last.windows, seam_st[64], g_seam_on, pt_ft_n), then at --ring-tick the pt_ft ring (frame / CPU / GPU per frame, 10 us units, 1024 frames)
is read in one piece and each frame is given its game tick from the (ticks, pt_ft_n) pairs of the samples; the burst is fetched at the end.
Analysis: per --bin ticks, the GPU / CPU / frame ms median of ON vs OFF, the SEAM counters (RUNS, SKNOSNAP, DRAWS, LINES) over the windowless samples of the ON pass.
Output: <data_dir>/telemetry/305/<tag>_<time>/result.json. Pokes: g_seam_on (restored to 1), set_fps / set_fps_sp."""
import argparse, json, os, re, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('HW_JOB', '1')
sys.path.insert(0, os.path.join(MOD, 'tools'))
import hw

T0 = time.time()
def log(*a): print('[%6.1f]' % (time.time() - T0), *a, flush=True)
def A(sym): return hw._resolve(sym)[0]

def sm_names():
    try:
        s = open(os.path.join(MOD, 'src', 'seam.c'), encoding='utf-8').read()
        m = re.search(r'enum \{\s*(SM_RUNS.*?)\};', s, re.S)
        return [x.strip().split('=')[0].strip()[3:] for x in m.group(1).replace('\n', ' ').split(',') if x.strip().startswith('SM_')]
    except Exception: return []
NAMES = sm_names()
NOCC = 13                                         # occ_last: ... windows is field 12 (OCC_FIELDS of cut297_job.py)


class Rig:
    def __init__(self):
        self.a = {k: A(k) for k in ('occ_last', 'pt_ft', 'pt_ft_n', 'seam_st', 'g_seam_on', 'g_seam_menu')}
        self.gt = self.cine = 0
    def bind(self): self.gt = hw._u32(0x2F8CA0); self.cine = hw._u32(0x2F9138)
    def sample(self):
        a = self.a; t = time.time()
        r = hw._peek_many([(self.gt, 0x20), (self.cine, 0x10), (a['occ_last'], NOCC * 4), (a['pt_ft_n'], 4), (a['seam_st'], 64 * 4), (a['g_seam_on'], 1)], batch=True)
        occ = struct.unpack('<%dI' % NOCC, r[a['occ_last']])
        return {'t': round(t - T0, 3), 'ticks': struct.unpack_from('<I', r[self.gt], 0xC)[0], 'cine': r[self.cine][9], 'windows': occ[12],
                'n': struct.unpack('<I', r[a['pt_ft_n']])[0], 'seam': list(struct.unpack('<64I', r[a['seam_st']])), 'on': r[a['g_seam_on']][0]}
    def ring(self):
        n0 = hw._u32(self.a['pt_ft_n']); raw = hw._peek(self.a['pt_ft'], 1024 * 6); n1 = hw._u32(self.a['pt_ft_n'])
        return n0, n1, raw
    def frames(self, raw, n_a, n_b):
        """ring entries n_a..n_b-1 -> [(frame, cpu, gpu)] (10 us units); only what is still in the ring"""
        lo = max(n_a, n_b - 1024); out = []
        for i in range(lo, n_b): out.append(struct.unpack_from('<3H', raw, (i & 1023) * 6))
        return out
    def seam_on(self, v):
        hw.poke('g_seam_on', '%02x' % v)
        if 'g_seam_menu' in self.a: hw.poke('g_seam_menu', '%02x' % v)


def pct(v, p):
    v = sorted(v); return v[min(len(v) - 1, int(len(v) * p))] if v else None
def stat(fr, k):
    v = [f[k] * 10 / 1000.0 for f in fr]          # ms
    return {'n': len(v), 'p50': round(pct(v, .5), 2) if v else None, 'p90': round(pct(v, .9), 2) if v else None, 'mean': round(sum(v) / len(v), 2) if v else None}
def delta(s0, s1):
    return {(NAMES[i] if i < len(NAMES) else 'i%d' % i): s1['seam'][i] - s0['seam'][i] for i in range(64) if s1['seam'][i] != s0['seam'][i]}
def fps60():
    for sym in ('set_fps_sp', 'set_fps'): hw.poke(sym, '01')


def one_pass(rig, a, on, top):
    """load, optional SEAM off, burst, samples to --ring-tick, the ring; -> dict"""
    res = {'on': on}
    for attempt in range(3):                                          # (job 305-d: a load that left the console on the menu's attract video: ticks run, no 3D window, gm_post never)
        try: hw.press('START', 6, 30)                                 # (the idle menu's attract video: START ends it and re-arms its timer, which a PC load from the ui map does not do (hw.to_game notes))
        except Exception as e: log('press START failed', repr(e))
        res['load%d' % attempt] = hw.to_game(a.map, via='pc', fresh=True); fps60(); rig.bind()
        pong = hw.status().get('pong') or {}; res['pong%d' % attempt] = {k: pong.get(k) for k in ('map', 'build', 'in_game', 'screen') if k in pong} or str(pong)[:200]
        s0 = rig.sample(); time.sleep(2.0); s1 = rig.sample()
        res['probe%d' % attempt] = {'t0': s0['ticks'], 't1': s1['ticks'], 'seam0': s0['seam'][:12], 'seam1': s1['seam'][:12], 'windows': s1['windows'], 'n': [s0['n'], s1['n']]}
        log('probe', attempt, res['load%d' % attempt].get('loaded'), res['pong%d' % attempt], res['probe%d' % attempt])
        if s1['seam'][0] + s1['seam'][10] > s0['seam'][0] + s0['seam'][10] or s1['windows']: break   # seam_post ran (RUNS or SKNOSNAP rose), or a window: the game renders
    if not on: rig.seam_on(0)
    b = {'arm': hw.burst_arm(a.nframes, '512x288', 1, 'hook')}; res['burst'] = b
    samples = []; trig = False; shot = False; end = time.time() + 150
    while time.time() < end:
        s = rig.sample(); samples.append(s); tk = s['ticks']
        if a.shot_tick and not shot and tk >= a.shot_tick:
            shot = True; t_a = tk
            try:
                sh = hw.screenshot(fetch=True); res['shot'] = {'tick_before': t_a, 'file': sh.get('file'), 'fetched': sh.get('fetched'), 'note': sh.get('note'), 'tick_after': rig.sample()['ticks']}; log('shot', res['shot'])
            except Exception as e: res['shot'] = {'error': repr(e)}; log('shot failed', repr(e))
            continue
        if not trig and tk >= a.burst_tick:
            trig = True; b['trigger_tick'] = tk; b['seam_on'] = s['on']
            try: b['trigger'] = hw.burst_trigger(True); b['dir'] = hw._burst_st().get('dir'); log('on' if on else 'off', 'burst triggered at', tk)
            except Exception as e:
                b['error'] = repr(e)
                try: b['state'] = hw._burst_st()
                except Exception as e2: b['state'] = repr(e2)
                log('burst failed', repr(e)); b['dir'] = None
            continue
        if tk >= a.ring_tick and trig: break
    n0, n1, raw = rig.ring(); res['ring'] = {'n0': n0, 'n1': n1, 'tick': samples[-1]['ticks'], 'hex': raw.hex()}; res['samples'] = samples
    log('on' if on else 'off', 'ring read, samples', len(samples), 'ticks', samples[0]['ticks'], samples[-1]['ticks'])
    if b.get('dir') is not None:
        try: b['fetch'] = hw.burst_fetch(b['dir']); log('burst fetched', b['dir'])
        except Exception as e: b['fetch'] = repr(e); log('fetch failed', repr(e))
    return res


def analyse(res, a):
    """per-bin medians of the ring frames by game tick; counters"""
    S = res['samples']; r = res['ring']; raw = bytes.fromhex(r['hex']); pts = sorted({(x['n'], x['ticks']) for x in S})
    def tick_of(n):
        lo = None
        for (n0, t0), (n1, t1) in zip(pts, pts[1:]):
            if n0 <= n <= n1 and n1 > n0: return t0 + (t1 - t0) * (n - n0) / (n1 - n0)
        return None
    bins = {}
    for i in range(max(pts[0][0], r['n1'] - 1024), min(r['n1'], pts[-1][0] + 1)):
        t = tick_of(i)
        if t is None: continue
        f = struct.unpack_from('<3H', raw, (i & 1023) * 6); bins.setdefault(int(t // a.bin) * a.bin, []).append(f)
    out = {}
    for bt in sorted(bins):
        fr = bins[bt]; out[bt] = {'n': len(fr), 'gpu_ms': stat(fr, 2), 'cpu_ms': stat(fr, 1), 'frame_ms': stat(fr, 0)}
    k = NAMES.index('SKNOSNAP') if 'SKNOSNAP' in NAMES else 10
    wl = [x for x in S if x['windows'] == 0]
    cnt = {'samples': len(S), 'windowless_samples': len(wl), 'RUNS': S[-1]['seam'][0] - S[0]['seam'][0], 'SKNOSNAP': S[-1]['seam'][k] - S[0]['seam'][k], 'seam_final': {(NAMES[i] if i < len(NAMES) else 'i%d' % i): v for i, v in enumerate(S[-1]['seam']) if v and i < len(NAMES) and NAMES[i].startswith('SK')}}
    tot = rise = dk = 0
    for x, y in zip(S, S[1:]):
        if x['windows'] == 0 and y['windows'] == 0 and x['on'] and y['on'] and y['n'] > x['n']: tot += y['n'] - x['n']; rise += y['seam'][0] - x['seam'][0]; dk += y['seam'][k] - x['seam'][k]
    cnt['windowless_on'] = {'presents': tot, 'RUNS': rise, 'SKNOSNAP': dk}
    return {'bins': out, 'counters': cnt}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--build', default=''); ap.add_argument('--map', default='a10'); ap.add_argument('--burst-tick', type=int, default=240); ap.add_argument('--shot-tick', type=int, default=0); ap.add_argument('--ring-tick', type=int, default=355)
    ap.add_argument('--bin', type=int, default=20); ap.add_argument('--tag', default='305b'); ap.add_argument('--nframes', type=int, default=16)
    a = ap.parse_args()
    out_dir = os.path.join(hw.data_dir(), 'telemetry', '305', '%s_%s' % (a.tag, time.strftime('%Y%m%d-%H%M%S'))); os.makedirs(out_dir, exist_ok=True)
    tok = hw.acquire('pm', task='305 geaa nosnap', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    top = {'map': a.map, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'out_dir': out_dir, 'args': vars(a), 'names': NAMES}; rc = 2
    def save(): json.dump(top, open(os.path.join(out_dir, 'result.json'), 'w'), indent=1, default=str)
    try:
        if a.build: top['ensure_build'] = hw.ensure_build(a.build, retry=True); log('ensure_build', a.build)
        rig = Rig()
        for on in (1, 0):
            res = one_pass(rig, a, on, top); top['on' if on else 'off'] = res; res['analysis'] = analyse(res, a); save()
            log('pass', on, json.dumps(res['analysis']['counters']))
        rig.seam_on(1); top['build'] = (hw.status().get('pong') or {}).get('build')
        rows = []
        for bt in sorted(set(top['on']['analysis']['bins']) & set(top['off']['analysis']['bins'])):
            x, y = top['on']['analysis']['bins'][bt], top['off']['analysis']['bins'][bt]
            rows.append({'tick': bt, 'on': x, 'off': y})
        top['ab'] = rows; save(); rc = 0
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
