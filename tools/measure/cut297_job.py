#!/usr/bin/env python3
"""cut297_job.py - #297 cutscene parity audit, one hardware job (holds the pm lease). Any pta build with the pt_ft ring and occ_last (t261mrpta).

  python3 tools/measure/cut297_job.py [--map b30] [--intro-max 170] [--game-s 40] [--no-pass2] [--tag NAME]

Pass 1: to_game MAP via=pc (a fresh load starts at the map's intro cinematic), FRAME RATE target 60, then back-to-back samples through the intro
(one peek_many per sample: game ticks, [[0x2F9138]+9] cinematic flag, observer camera 0, ip_cam_cut / have, ip_alpha1000, ip_st, ip_cam_prev / last,
occ_last, pt_ft_n) and the frame-time ring pt_ft (frame / CPU / GPU per frame, 1024 entries) read every ~6 s; two object scans (type, centre, moved between
the scans) in the intro; the same sampling for --game-s s of gameplay after the intro. Camera cut candidates are read from the samples.
Pass 2 (camera cut pictures): reload the map, arm a burst (16 frames, 512x288, hook), poll the game tick, trigger just before the first candidate cut, fetch.
Output: telemetry/cut297/<tag>_<time>/result.json (+ ring and sample dumps). Nothing is poked except set_fps / set_fps_sp (restored)."""
import argparse, json, math, os, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('HW_JOB', '1')
sys.path.insert(0, os.path.join(MOD, 'tools'))
import hw

OCC_FIELDS = ('rdraws rtris rpix askip otests occl pdraws pdocc ptris ptocc cyc_r cyc_t windows ppart pkeep sky_tex sky_n sky_keep sdraws sskip ssaved shdocc fxn fxh fxcb '
              'ptest pocc pbad pbadm pbads sc_obj sc_tris sc_built wpos wneg bfs tiny front frust fxsub fxpart fxcull decn decocc decstack fptris fprecull decrej ptln ptlocc '
              'l3draws l3skip l3saved c_bsp c_scn c_fp c_hiz c_env rhid rvis fpreuse fpparts zclr tskip rbmiss chid cvis oskip scsmall shid vtskip ltest lhid shdlod flrn flrhid').split()
NOCC = len(OCC_FIELDS)
T0 = time.time()


def log(*a): print('[%6.1f]' % (time.time() - T0), *a, flush=True)


def A(sym): return hw._resolve(sym)[0]


class Rig:
    def __init__(self):
        self.a = {k: A(k) for k in ('ip_cam_cut', 'ip_alpha1000', 'ip_st', 'ip_cam_prev', 'ip_cam_last', 'occ_last', 'pt_ft', 'pt_ft_n', 'seam_st', 'g_seam_on', 'gov_lv', 'gov_tl_lv', 'tkd_skips', 'tkd_moves')}
        self.gt = self.cine = 0

    def bind(self):
        self.gt = hw._u32(0x2F8CA0); self.cine = hw._u32(0x2F9138)
        log('bound gt %#x cine %#x' % (self.gt, self.cine))

    def sample(self):
        a = self.a
        reqs = [(self.gt, 0x20), (self.cine, 0x10), (0x271550, 0x40), (a['ip_cam_cut'], 8), (a['ip_alpha1000'], 4), (a['ip_st'], 16),
                (a['ip_cam_prev'], 52), (a['ip_cam_last'], 52), (a['occ_last'], NOCC * 4), (a['pt_ft_n'], 4), (a['seam_st'], 64 * 4), (a['g_seam_on'], 1), (a['gov_lv'], 32), (a['gov_tl_lv'], 4), (a['tkd_skips'], 4), (a['tkd_moves'], 4)]
        t = time.time(); r = hw._peek_many(reqs, batch=True)
        gt, ci, cam = r[self.gt], r[self.cine], struct.unpack('<16f', r[0x271550])
        cut, have = struct.unpack('<2I', r[a['ip_cam_cut']])
        occ = struct.unpack('<%dI' % NOCC, r[a['occ_last']])
        return {'t': round(t - T0, 3), 'dt': round(time.time() - t, 3), 'ticks': struct.unpack_from('<I', gt, 0xC)[0], 'frac': struct.unpack_from('<f', gt, 0x1C)[0],
                'speed': struct.unpack_from('<f', gt, 0x18)[0], 'paused': gt[2], 'cine': ci[9], 'letter': struct.unpack_from('<f', ci, 0)[0], 'show_letter': ci[8],
                'cam': [round(x, 3) for x in cam[:3]], 'fwd': [round(x, 4) for x in cam[8:11]], 'fov': round(cam[14], 4),
                'cut': cut, 'have': have, 'alpha': struct.unpack('<I', r[a['ip_alpha1000']])[0], 'ip_st': struct.unpack('<4I', r[a['ip_st']]),
                'prev': [round(x, 3) for x in struct.unpack('<13f', r[a['ip_cam_prev']])[:6]], 'last': [round(x, 3) for x in struct.unpack('<13f', r[a['ip_cam_last']])[:6]],
                'occ': {k: v for k, v in zip(OCC_FIELDS, occ) if k in ('windows', 'rdraws', 'rtris', 'otests', 'occl', 'ptest', 'pocc', 'pbad', 'sc_obj', 'sc_tris', 'sc_built',
                                                                    'tskip', 'oskip', 'vtskip', 'rhid', 'rvis', 'chid', 'cvis', 'zclr', 'shdocc', 'fxn', 'fxcull', 'sdraws', 'sskip', 'rbmiss', 'scsmall')},
                'presents': struct.unpack('<I', r[a['pt_ft_n']])[0],
                'seam': list(struct.unpack('<64I', r[a['seam_st']])), 'seam_on': r[a['g_seam_on']][0],
                'gov_lv': list(struct.unpack('<8I', r[a['gov_lv']])), 'tl_lv': struct.unpack('<I', r[a['gov_tl_lv']])[0],
                'tkd_skips': struct.unpack('<I', r[a['tkd_skips']])[0], 'tkd_moves': struct.unpack('<I', r[a['tkd_moves']])[0]}

    def ring(self):
        n0 = hw._u32(self.a['pt_ft_n']); raw = hw._peek(self.a['pt_ft'], 1024 * 6); n1 = hw._u32(self.a['pt_ft_n'])
        return {'t': round(time.time() - T0, 3), 'n0': n0, 'n1': n1, 'hex': raw.hex()}

    def scan(self):
        """object table: [(index, tag handle, type, x, y, z, radius)]"""
        arr = hw._u32(0x2FC6AC); hdr = hw._u32(arr + 0x34); mx = hw._u16(arr + 0x20)
        reads = [(hdr + o, min(1024, mx * 12 - o)) for o in range(0, mx * 12, 1024)]
        r = hw._peek_many(reads, batch=True); tab = b''.join(r[hdr + o] for o in range(0, mx * 12, 1024))
        ents = []
        for i in range(mx):
            salt, = struct.unpack_from('<H', tab, i * 12); dp, = struct.unpack_from('<I', tab, i * 12 + 8)
            if salt and dp >= 0x10000: ents.append((i, dp))
        out = []
        for k in range(0, len(ents), 100):
            ch = ents[k:k + 100]
            rr = hw._peek_many([(dp, 0x68) for _, dp in ch], batch=True)
            for i, dp in ch:
                d = rr[dp]; x, y, z, rad = struct.unpack_from('<4f', d, 0x50)
                out.append((i, struct.unpack_from('<I', d, 0)[0], d[0x64] & 0x1F, round(x, 3), round(y, 3), round(z, 3), round(rad, 3)))
        return out

    def names(self, handles):
        tags = hw._u32(0x39CE24); res = {}
        ents = {h: tags + (h & 0xFFFF) * 32 for h in handles}
        rr = hw._peek_many([(e, 0x20) for e in ents.values()], batch=True)
        ptrs = {h: struct.unpack_from('<I', rr[e], 0x10)[0] for h, e in ents.items()}
        nn = hw._peek_many([(p, 64) for p in ptrs.values() if p >= 0x10000], batch=True)
        for h, p in ptrs.items():
            b = nn.get(p, b''); res[h] = b.split(b'\0')[0].decode('latin1')
        return res


def moved(s1, s2):
    d1 = {e[0]: e for e in s1}; out = []
    for e in s2:
        p = d1.get(e[0])
        if p and p[1] == e[1] and (abs(p[3] - e[3]) + abs(p[4] - e[4]) + abs(p[5] - e[5])) > 0.0005: out.append(e)
    return out


def type_hist(s):
    h = {}
    for e in s: h[e[2]] = h.get(e[2], 0) + 1
    return h


def run_phase(rig, label, seconds, stop=None, res=None, scan_at=(), shot_at=()):
    """back-to-back samples for `seconds` (or until stop(samples) is true); ring every 6 s"""
    S, R, scans, shots = [], [], [], []
    t0 = time.time(); lastring = 0.0; scan_at = list(scan_at); shot_at = list(shot_at)
    while time.time() - t0 < seconds:
        S.append(rig.sample())
        el = time.time() - t0
        if el - lastring >= 6.0: R.append(rig.ring()); lastring = el
        if scan_at and el >= scan_at[0]:
            scan_at.pop(0)
            try:
                a = rig.scan(); time.sleep(1.0); b = rig.scan(); mv = moved(a, b)
                nm = rig.names({e[1] for e in mv if e[2] != 6} | {e[1] for e in mv if e[2] == 6})
                scans.append({'el': round(el, 1), 'ticks': S[-1]['ticks'], 'n': len(b), 'types': type_hist(b), 'moved_types': type_hist(mv),
                              'moved': [list(e) + [nm.get(e[1])] for e in mv][:80]})
                log(label, 'scan', scans[-1]['n'], scans[-1]['types'], 'moved', scans[-1]['moved_types'])
            except Exception as e: log('scan failed', repr(e)); scans.append({'error': repr(e)})
        if shot_at and el >= shot_at[0]:
            shot_at.pop(0)
            try: sh = hw.screenshot(fetch=True); shots.append({'el': round(el, 1), 'ticks': S[-1]['ticks'], 'file': sh.get('file'), 'fetched': sh.get('fetched'), 'note': sh.get('note')}); log(label, 'shot', shots[-1])
            except Exception as e: log('shot failed', repr(e)); shots.append({'error': repr(e)})
        if stop and stop(S): break
    R.append(rig.ring())
    log(label, '%d samples in %.1f s, ticks %s..%s' % (len(S), time.time() - t0, S[0]['ticks'], S[-1]['ticks']))
    return {'samples': S, 'rings': R, 'scans': scans, 'shots': shots}


def candidates(S):
    """camera cut candidates between consecutive cinematic samples (gap <= 12 ticks)"""
    out = []
    for a, b in zip(S, S[1:]):
        if not (a['cine'] and b['cine']): continue
        d = math.dist(a['cam'], b['cam']); dot = sum(x * y for x, y in zip(a['fwd'], b['fwd'])); gap = b['ticks'] - a['ticks']
        if gap < 0 or gap > 12: continue
        if d > 6.0 + 1.0 * gap or dot < 0.7 or (b['cut'] & 1 and not a['cut'] & 1):
            out.append({'t0': a['ticks'], 't1': b['ticks'], 'gap': gap, 'dist': round(d, 2), 'dot': round(dot, 3), 'cut_flag': b['cut'] & 1,
                        'cam0': a['cam'], 'cam1': b['cam']})
    return out


def fps60(): 
    for sym in ('set_fps_sp', 'set_fps'): hw.poke(sym, '01')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--map', default='a10'); ap.add_argument('--game-map', default='b30'); ap.add_argument('--intro-max', type=float, default=200.0); ap.add_argument('--game-s', type=float, default=40.0)
    ap.add_argument('--ncut', type=int, default=2); ap.add_argument('--build', default=''); ap.add_argument('--cuts', default=''); ap.add_argument('--lead', type=int, default=18); ap.add_argument('--tag', default='297b'); ap.add_argument('--no-game', action='store_true')
    a = ap.parse_args()
    out_dir = os.path.join(hw.data_dir(), 'telemetry', 'cut297', '%s_%s' % (a.tag, time.strftime('%Y%m%d-%H%M%S'))); os.makedirs(out_dir, exist_ok=True)
    tok = hw.acquire('pm', task='297 cutscene', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    top = {'map': a.map, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'out_dir': out_dir}; rc = 2
    def save(): json.dump(top, open(os.path.join(out_dir, 'result.json'), 'w'), indent=1, default=str)
    try:
        rig = Rig()
        seen = {'cine': False}
        def intro_done(S):
            if S[-1]['cine']: seen['cine'] = True
            return seen['cine'] and len(S) > 12 and not any(s['cine'] for s in S[-12:])
        if a.build: top['ensure_build'] = hw.ensure_build(a.build); log('ensure_build', a.build)
        if a.cuts:
            cands = [{'t0': int(x.split(':')[0]), 't1': int(x.split(':')[1]), 'gap': 5, 'dist': 0, 'dot': 0, 'cut_flag': 0} for x in a.cuts.split(',')]
            top['cut_candidates'] = []
            top['build'] = (hw.status().get('pong') or {}).get('build')
        else:
            log('to_game', a.map); top['load1'] = hw.to_game(a.map, via='pc', fresh=True); fps60(); rig.bind(); top['fps_target'] = 60
            top['build'] = (hw.status().get('pong') or {}).get('build')
            try: top['player_intro'] = hw.player()
            except Exception as e: top['player_intro'] = repr(e)
            p1 = run_phase(rig, 'intro', a.intro_max, stop=intro_done)
            top['intro'] = p1; top['saw_cinematic'] = seen['cine']; top['cut_candidates'] = candidates(p1['samples']); save()
            log('candidates', [(c['t0'], c['t1'], c['dist'], c['dot']) for c in top['cut_candidates']])
            cands = [c for c in top['cut_candidates'] if c['t0'] > 330 and c['gap'] <= 12]
            cands.sort(key=lambda c: (-(c['dist'] > 30 or c['dot'] < 0.3), c['t0']))
            cands = sorted(cands[:a.ncut], key=lambda c: c['t0'])
        if cands:
            top['pass2'] = {'cands': cands, 'bursts': []}
            log('pass2 load', [(c['t0'], c['t1']) for c in cands])
            hw.to_game(a.map, via='pc', fresh=True); fps60(); rig.bind()
            for c in cands:
                if hw._u32(rig.gt + 0xC) > c['t0'] - 40: top['pass2']['bursts'].append({'cand': c, 'missed': 'too late'}); continue
                tk = hw._u32(rig.gt + 0xC)
                while tk < c['t0'] - 450 - a.lead and time.time() < T0 + 3000:      # an armed burst is freed after ~2 min: arm 15 s before the cut
                    time.sleep(min(5.0, (c['t0'] - 450 - tk) / 30.0 * 0.5 + 0.2)); tk = hw._u32(rig.gt + 0xC)
                b = {'cand': c, 'arm': hw.burst_arm(20, '512x288', 1, 'hook')}
                want = c['t0'] - a.lead; n = 0; end = time.time() + 100
                while time.time() < end:
                    tk = hw._u32(rig.gt + 0xC); n += 1
                    if tk >= want: break
                    if want - tk > 90: time.sleep(1.0)
                b['trigger_tick'] = tk; b['polls'] = n; log('trigger at tick', tk, 'want', want)
                if tk <= c['t0']:
                    b['trigger'] = hw.burst_trigger(True); b['dir'] = hw._burst_st().get('dir'); b['after'] = rig.sample()
                else: b['missed'] = 'tick %d past %d' % (tk, c['t1'])
                top['pass2']['bursts'].append(b); save()
            for b in top['pass2']['bursts']:
                if b.get('trigger'):
                    try: b['fetch'] = hw.burst_fetch(b['dir'])
                    except Exception as e: b['fetch'] = repr(e); log('fetch failed', repr(e))
                    save()
        if not a.no_game:
            log('game map', a.game_map); hw.to_game(a.game_map, via='pc', fresh=True); fps60(); rig.bind()
            seen['cine'] = False
            run_phase(rig, 'wait-intro', 60, stop=intro_done)
            try: top['player_game'] = hw.player()
            except Exception as e: top['player_game'] = repr(e)
            try: hw.press('', 2400, 6, lx=0, ly=30000, rx=3000, wait=False)
            except Exception as e: log('press', repr(e))
            top['game'] = run_phase(rig, 'game', a.game_s, shot_at=(a.game_s * 0.7,)); save()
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
