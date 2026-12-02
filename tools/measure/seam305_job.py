#!/usr/bin/env python3
"""seam305_job.py - #305 hardware job (holds the pm lease): GEAA on the BSP-less opening shots of a10. A pta build with the pt_ft ring (t305apta).

  python3 tools/measure/seam305_job.py --build t305apta [--map a10] [--t0 260] [--t1 1300] [--epoch 90] [--burst-tick 270] [--tag 305a] [--no-off-burst]

One recording, SEAM on the whole time except the OFF epochs:
  1. ensure_build, to_game MAP via=pc fresh, FRAME RATE 60, a burst armed (16 frames, 512x288, hook), triggered at tick --burst-tick (SEAM on).
  2. back-to-back samples (one peek_many: game ticks, cinematic flag, occ_last.windows, seam_st[64], g_seam_on, pt_ft_n); between ticks --t0 and --t1 the epochs
     (--epoch ticks each) alternate SEAM ON / OFF (poke g_seam_on; nothing else) so the same shot is measured with and without GEAA inside one recording:
     per epoch the pt_ft ring frames (frame / CPU / GPU per frame, 10 us units; the first / last 8 frames of an epoch dropped) and the seam_st deltas.
  3. the burst is fetched. Then (unless --no-off-burst) the map is reloaded, g_seam_on poked to 0 and a second burst taken at the same tick (the picture without GEAA).
Output: <data_dir>/telemetry/305/<tag>_<time>/result.json (+ summary.txt). Pokes: g_seam_on (restored to 1), set_fps / set_fps_sp."""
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


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--build', default=''); ap.add_argument('--map', default='a10'); ap.add_argument('--t0', type=int, default=260); ap.add_argument('--t1', type=int, default=1300)
    ap.add_argument('--epoch', type=int, default=90); ap.add_argument('--burst-tick', type=int, default=270); ap.add_argument('--tag', default='305a'); ap.add_argument('--no-off-burst', action='store_true')
    ap.add_argument('--nframes', type=int, default=16)
    a = ap.parse_args()
    out_dir = os.path.join(hw.data_dir(), 'telemetry', '305', '%s_%s' % (a.tag, time.strftime('%Y%m%d-%H%M%S'))); os.makedirs(out_dir, exist_ok=True)
    tok = hw.acquire('pm', task='305 geaa nosnap', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    top = {'map': a.map, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'out_dir': out_dir, 'args': vars(a), 'names': NAMES}; rc = 2
    def save(): json.dump(top, open(os.path.join(out_dir, 'result.json'), 'w'), indent=1, default=str)
    try:
        if a.build: top['ensure_build'] = hw.ensure_build(a.build, retry=True); log('ensure_build', a.build)
        rig = Rig(); epochs = []; samples = []
        log('to_game', a.map); top['load1'] = hw.to_game(a.map, via='pc', fresh=True); fps60(); rig.bind()
        top['build'] = (hw.status().get('pong') or {}).get('build')
        b = {'arm': hw.burst_arm(a.nframes, '512x288', 1, 'hook')}; top['burst_on'] = b; log('burst armed')
        cur = None; ep_start = None; trig = False; end = time.time() + 150
        while time.time() < end:
            s = rig.sample(); samples.append(s); tk = s['ticks']
            if not trig and tk >= a.burst_tick:
                trig = True; b['trigger_tick'] = tk; b['trigger'] = hw.burst_trigger(True); b['dir'] = hw._burst_st().get('dir'); log('burst triggered at', tk); continue
            if trig and a.t0 <= tk <= a.t1:
                e = (tk - a.t0) // a.epoch; mode = 1 if e % 2 == 0 else 0
                if cur is None or mode != cur[0]:
                    if cur is not None:                                    # close the epoch that just ended (attributed to its mode)
                        n0, n1, raw = rig.ring(); epochs.append({'on': cur[0], 'tick0': cur[1]['ticks'], 'tick1': tk, 'n0': cur[1]['n'], 'n1': s['n'], 'seam': delta(cur[1], s),
                                                                 'windows0': sum(1 for x in samples if x['n'] >= cur[1]['n'] and x['windows'] == 0), 'raw': raw.hex(), 'nr': n1})
                    rig.seam_on(mode); s2 = rig.sample(); samples.append(s2); cur = (mode, s2); log('epoch', e, 'seam', mode, 'tick', tk)
            if tk > a.t1 + 20: break
        top['samples'] = samples
        if cur is not None:
            n0, n1, raw = rig.ring(); s = rig.sample(); epochs.append({'on': cur[0], 'tick0': cur[1]['ticks'], 'tick1': s['ticks'], 'n0': cur[1]['n'], 'n1': s['n'], 'seam': delta(cur[1], s), 'raw': raw.hex(), 'nr': n1})
        rig.seam_on(1); top['epochs_raw'] = epochs; save()
        # per-epoch frame statistics (ring attributed to the epoch, edges trimmed)
        summ = []
        for ep in epochs:
            raw = bytes.fromhex(ep.pop('raw')); fr = rig.frames(raw, ep['n0'], min(ep['n1'], ep['nr']))[8:-8]
            summ.append({'on': ep['on'], 'ticks': [ep['tick0'], ep['tick1']], 'frames': len(fr), 'frame_ms': stat(fr, 0), 'cpu_ms': stat(fr, 1), 'gpu_ms': stat(fr, 2), 'seam_delta': ep['seam']})
        top['epochs'] = summ
        top['samples_summary'] = {'n': len(samples), 'windowless_samples': sum(1 for x in samples if x['windows'] == 0), 'first': samples[0]['ticks'], 'last': samples[-1]['ticks']}
        if trig and b.get('dir') is not None:
            try: b['fetch'] = hw.burst_fetch(b['dir']); log('burst fetched', b['fetch'])
            except Exception as e: b['fetch'] = repr(e); log('fetch failed', repr(e))
        save()
        if not a.no_off_burst:
            log('pass 2: SEAM off burst'); hw.to_game(a.map, via='pc', fresh=True); fps60(); rig.bind(); rig.seam_on(0)
            b2 = {'arm': hw.burst_arm(a.nframes, '512x288', 1, 'hook')}; top['burst_off'] = b2; end = time.time() + 100
            while time.time() < end:
                s = rig.sample()
                if s['ticks'] >= a.burst_tick: b2['trigger_tick'] = s['ticks']; b2['seam_on'] = s['on']; b2['trigger'] = hw.burst_trigger(True); b2['dir'] = hw._burst_st().get('dir'); break
            if b2.get('dir') is not None:
                try: b2['fetch'] = hw.burst_fetch(b2['dir'])
                except Exception as e: b2['fetch'] = repr(e)
            rig.seam_on(1)
        save(); rc = 0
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
