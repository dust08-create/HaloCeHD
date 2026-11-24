#!/usr/bin/env python3
"""telem_parse.py - read a console telemetry capture (the former telemetry receiver stream file or D:\\telemNNNN.bin
from the console's fallback: same batch format) and print a summary; optionally write CSVs.

  python3 tools/telem_parse.py capture.bin [--csv PREFIX] [--events] [--windows]

Record formats: src/dev/telem.c (struct tl_frame / tl_win / tl_ev, 64 bytes each; batches of 16 behind a
16-byte header: magic 'HTLM', u16 ver, u16 n, u32 batch seq, u32 tsc_per_us)."""
import struct, sys, argparse, collections, math

LV = ['occ', 'ltri', 'rad', 'spec', 'dec', 'res', 'odt', 'seam']   # (lever 6: gov9 shadow LOD -> gov10 object detail;
                                                             #  lever 3 'spec': reserved since task 009, always 0 in new captures;
                                                             #  lever 0 'occ': the culler level, reserved since gov12 M0 (task 021),
                                                             #  always 0 in new captures; culler_us = met0 stays the culler meter;
                                                             #  lever 7 'seam': SEAM ADAPTIVE until task 078, the GEAA budget lever's band since task 078c)
PH = ['WB', 'SKY', 'PREP', 'OBJ', 'BSP1', 'FLR', 'LGT', 'DC1', 'SHD', 'DC2', 'SPL', 'P1', 'P2', 'P3', 'P4', 'TRS', 'P6', 'FXP', 'TR1', 'WAT', 'TR2', 'FOG', 'POST', 'SCPA', 'SCPB']
STATE = {0: 'idle', 1: 'kept', 2: 'reverted', 3: 'shed', 4: 'over/nothing left', 5: 'restore', 6: 'chain', 7: 'cpu back (gpu-bound)', 8: 'visible back (cpu-bound)',
         9: 'res down', 10: 'res up', 11: 'res up undone', 12: 'cpu shed + res down', 13: 'lossy cpu shed', 14: 'lossy cpu back', 15: 'lossy cpu undone', 16: 'lossy back held (no room)', 17: 'path switch pending', 18: 'geaa re-verify',
         19: 'out of reach: give back', 20: 'out of reach: settled'}
POLICY = {0: 'none', 1: 'model', 2: 'history', 3: 'legacy'}
EV = {1: 'capture on', 2: 'capture off', 3: 'client', 4: 'slow set', 5: 'ab toggle', 6: 'socket', 7: 'boot', 8: 'rec', 9: 'play'}

def parse(path):
    d = open(path, 'rb').read(); o = 0; frames = []; wins = []; evs = []; batches = 0; tpu = 0; lost = 0; last = None; cpus = {}
    def hdr(o): return struct.unpack_from('<IHHII', d, o) if o + 16 <= len(d) else (0, 0, 0, 0, 0)
    while o + 16 <= len(d):
        magic, ver, n, bseq, tpu_ = hdr(o)
        if magic != 0x4D4C5448 or ver not in (1, 2, 3, 4, 5) or n > 16:
            o += 1; continue                                 # resync (a cut stream)
        tpu = tpu_
        if last is not None and bseq > last + 1: lost += bseq - last - 1
        last = bseq; batches += 1
        for i in range(n):
            r = d[o + 16 + 64 * i: o + 16 + 64 * (i + 1)]
            if len(r) < 64: break
            t = r[0]
            if t == 1:
                if ver >= 5: _, pace_n, late, flags, seq, frame_us, cpu_us, gw_us, gpu_us, wait_us, lim_us, pb_pm, pb_ema, target_us = struct.unpack_from('<4BI6I3H', r, 0)   # (task 056: target_us is a u16 after pb_ema)
                else: _, pace_n, late, flags, seq, frame_us, cpu_us, gw_us, gpu_us, target_us, wait_us, lim_us, pb_pm, pb_ema = struct.unpack_from('<4BI7I2H', r, 0)
                if ver >= 5: lv = list(r[38:46]); allow, mapt, slow8 = r[46], late >> 6, 8; late &= 0x3F   # v5: GL_N 8 (+ seam); allow bit 0 = GL_SEAM allowed
                elif ver == 1: lv = list(r[40:45]) + [0, 0]; allow, slow8, mapt = r[45], r[46], r[47]
                elif ver == 2: lv = list(r[40:46]) + [0]; allow, mapt, slow8 = r[46], r[47], 8
                else: lv = list(r[40:47]) + [0]; allow, mapt, slow8 = r[47], late >> 6, 8; late &= 0x3F   # (v3, v4)
                met0, met1 = struct.unpack_from('<HH', r, 48); cam = struct.unpack_from('<3f', r, 52)
                frames.append(dict(seq=seq, pace_n=pace_n, late=late, active=flags & 1, cpu_bound=(flags >> 1) & 1, bn=(flags >> 2) & 3, occ=(flags >> 4) & 1,
                                   slk=(flags >> 5) & 1, pace_en=(flags >> 6) & 1, gov_en=(flags >> 7) & 1, frame_us=frame_us, cpu_us=cpu_us, gw_us=gw_us,
                                   gpu_us=gpu_us, target_us=target_us, wait_us=wait_us, lim_us=lim_us, pb_pm=pb_pm, pb_ema_us=pb_ema, lv=lv, allow=allow,
                                   slow=slow8 / 8.0, map=mapt, culler_us=met0, lclip_us=met1, cam=cam, batch=bseq))
            elif t == 2:
                _, bn, state, lever, seq, cpu, gpu, lim, tgt, se, base = struct.unpack_from('<4BI6I', r, 0)
                if ver == 1:
                    lv = list(r[32:37]) + [0, 0]; pshed, pok, under = r[37], r[38], r[39]; met = struct.unpack_from('<5H', r, 40); ph = struct.unpack_from('<4H', r, 50); probes, kept = struct.unpack_from('<HH', r, 58)
                    pol, res_h, res_f, res_n, cs = 0, 0, 0, 0, 0
                elif ver == 2:
                    cs = 0
                    lv = list(r[32:38]) + [0]; pshed, pok, under, pol = r[38], r[39], r[40], r[41]; met = struct.unpack_from('<2H', r, 42); ph = struct.unpack_from('<4H', r, 46)
                    probes, kept, res_h, res_f, res_n = struct.unpack_from('<5H', r, 54)
                else:                                        # gov9 TL_VER 3 / 4: 7 levers, probe = shed | judged << 4 (TL_VER 5: + the seam step in bits 1-3)
                    lv = list(r[32:39]); pshed, pok, under, pol = r[39] & 1, r[39] >> 4, r[40], r[41]; lv.append((r[39] >> 1) & 7 if ver >= 5 else 0); cs = pol >> 4; pol &= 15; met = struct.unpack_from('<2H', r, 42); ph = struct.unpack_from('<4H', r, 46)
                    probes, kept, res_h, res_f, res_n = struct.unpack_from('<5H', r, 54)
                wins.append(dict(policy=pol, cs=cs, res_h=res_h, res_f=res_f / 1000.0, res_n=res_n, seq=seq, bn=bn, state=state, lever=lever, cpu_us=cpu, gpu_us=gpu, lim_us=lim, target_us=tgt, se_us=se, base_us=base, lv=lv,
                                 probe_shed=pshed, probe_ok=pok, under_s=under / 2.0, met=met, ph_lgt=ph[0], ph_dec=ph[1], ph_spl=ph[2], ph_all=ph[3], probes=probes, kept=kept))
            elif t == 4:
                seq = struct.unpack_from('<I', r, 4)[0]; ph = list(struct.unpack_from('<25H', r, 8)); sp, bz, meas = struct.unpack_from('<3H', r, 58)
                if wins and wins[-1]['seq'] == seq: wins[-1]['ph'] = ph; wins[-1]['span_last'] = sp; wins[-1]['busy_last'] = bz; wins[-1]['meas'] = meas; wins[-1]['hy_ms'] = r[1] / 10.0; wins[-1]['pp_ms'] = r[2] / 10.0
            elif t == 5:                                     # telem13 TLR_CPU: the previous complete frame's CPU
                _, pts, mode, slow8, seq, tick, busy, burn, l2, bo, memcyc, spm, ktpu, cost = struct.unpack_from('<4B10I', r, 0)
                cpus[seq] = dict(tick=tick, cpu_busy_us=busy, burn_us=burn, l2=l2, bo=bo, pts=pts, mode=mode, memcyc=memcyc, slow_pm=spm, tl_cost_us=cost, dev_overhead_us=cost)
                if ver >= 4: cpus[seq]['map_s'] = r[44:48].split(b'\0')[0].decode('latin1'); cpus[seq]['fwd'] = struct.unpack_from('<3f', r, 48); cpus[seq]['fov'] = struct.unpack_from('<f', r, 60)[0]
            elif t == 3:
                _, ev, a, b, seq, v0, v1 = struct.unpack_from('<4BI2I', r, 0)
                evs.append(dict(seq=seq, ev=ev, a=a, b=b, v0=v0, v1=v1, text=r[16:64].split(b'\0')[0].decode('latin1')))
        # the console's file fallback stores whole 1040-byte batches (a partial last batch is padded)
        o = o + 1040 if hdr(o + 1040)[0] == 0x4D4C5448 or (n < 16 and o + 1040 >= len(d)) else o + 16 + 64 * n
    for f in frames:                                         # TLR_CPU carries the frame before (seq - 1)
        c = cpus.get(f['seq'] + 1)
        if c:
            f.update(c)
            if c.get('slow_pm'): f['slow'] = c['slow_pm'] / 1000.0
    return dict(frames=frames, wins=wins, evs=evs, batches=batches, tpu=tpu, lost=lost, cpus=cpus)

def pct(xs, p):
    if not xs: return 0
    xs = sorted(xs); k = min(len(xs) - 1, int(math.ceil(p / 100.0 * len(xs))) - 1); return xs[max(k, 0)]

def summary(T):
    F = [f for f in T['frames'] if f['active']]; W = T['wins']
    print('batches %d (lost %d), frames %d (%d active), windows %d, events %d, TSC %d/us' % (T['batches'], T['lost'], len(T['frames']), len(F), len(W), len(T['evs']), T['tpu']))
    if not F: return
    secs = sum(f['frame_us'] for f in F) / 1e6
    print('active time %.1f s, mean %.1f fps' % (secs, len(F) / secs if secs else 0))
    for k, lab in (('frame_us', 'frame'), ('cpu_us', 'cpu busy'), ('gpu_us', 'gpu span'), ('gw_us', 'cpu wait on gpu'), ('wait_us', 'all waits'), ('lim_us', 'limiter wait')):
        xs = [f[k] for f in F]
        print('  %-16s mean %6.1f  p50 %6.1f  p90 %6.1f  p99 %6.1f  max %6.1f ms' % (lab, sum(xs) / len(xs) / 1e3, pct(xs, 50) / 1e3, pct(xs, 90) / 1e3, pct(xs, 99) / 1e3, max(xs) / 1e3))
    cad = collections.Counter(f['pace_n'] for f in F)
    print('  refreshes/frame (CAD): ' + '  '.join('%d: %d (%.0f%%)' % (n, c, 100.0 * c / len(F)) for n, c in sorted(cad.items())))
    print('  late frames %d (%.1f%%), slack frames %d, cpu-bound %d (%.0f%%), bottleneck gpu %d (%.0f%%)' % (
        sum(f['late'] for f in F), 100.0 * sum(f['late'] for f in F) / len(F), sum(f['slk'] for f in F),
        sum(f['cpu_bound'] for f in F), 100.0 * sum(f['cpu_bound'] for f in F) / len(F), sum(1 for f in F if f['bn'] == 2), 100.0 * sum(1 for f in F if f['bn'] == 2) / len(F)))
    pm = [f['pb_pm'] for f in F]
    print('  pacing margin: mean %.3f  min %.3f  max %.3f;  busy EMA mean %.1f ms' % (sum(pm) / len(pm) / 1e3, min(pm) / 1e3, max(pm) / 1e3, sum(f['pb_ema_us'] for f in F) / len(F) / 1e3))
    for i, name in enumerate(LV):
        xs = [f['lv'][i] for f in F]; c = collections.Counter(xs)
        print('  lever %-5s time at each level: %s' % (name, '  '.join('%d: %.0f%%' % (l, 100.0 * n / len(F)) for l, n in sorted(c.items()))))
    print('  culler cpu mean %.2f ms (when on), light clip mean %.2f ms, slow-down x%.2f' % (
        (sum(f['culler_us'] for f in F if f['occ']) / max(1, sum(1 for f in F if f['occ']))) / 1e3, sum(f['lclip_us'] for f in F) / len(F) / 1e3, sum(f['slow'] for f in F) / len(F)))
    C = [f for f in F if 'cpu_busy_us' in f]
    if C:
        n = len(C)
        print('  telem13 CPU: native busy mean %.2f ms (p90 %.2f), burnt mean %.2f ms, L2 misses/frame %.0f, bus-outstanding/frame %.0f, model mode %d, %d cycles/miss' % (
            sum(f['cpu_busy_us'] for f in C) / n / 1e3, pct([f['cpu_busy_us'] for f in C], 90) / 1e3, sum(f['burn_us'] for f in C) / n / 1e3,
            sum(f['l2'] for f in C) / n, sum(f['bo'] for f in C) / n, C[-1]['mode'], C[-1]['memcyc']))
        print('  game ticks %d..%d, dev_overhead_us mean %.1f max %d (booked as wait; task 103+)' % (C[0]['tick'], C[-1]['tick'], sum(f.get('dev_overhead_us', 0) for f in C) / n, max(f.get('dev_overhead_us', 0) for f in C)))
    if W:
        st = collections.Counter(w['state'] for w in W)
        print('  governor windows by outcome: ' + ', '.join('%s %d' % (STATE.get(k, k), v) for k, v in sorted(st.items())))
        judged = [w for w in W if w['probe_ok']]
        print('  probes judged %d: kept %d, reverted %d, chained %d' % (len(judged), sum(1 for w in judged if w['probe_ok'] == 2), sum(1 for w in judged if w['probe_ok'] == 1), sum(1 for w in judged if w['probe_ok'] == 3)))

def dump_windows(T):
    print('\nwindows: seq | bn | state | lever | cpu gpu lim / target | se | probe (base -> lim) | levels | meters occ/ltri | GPU lgt/dec/spl/all | top phases (ms)')
    for w in T['wins']:
        top = ''
        if 'ph' in w:
            top = '  ' + ' '.join('%s %.1f' % (PH[i], v / 1e3) for i, v in sorted(enumerate(w['ph']), key=lambda x: -x[1])[:4] if v)
        pr = '' if not w['probe_ok'] else '%s %d->%d (%+.1f%%, noise %d)' % ('shed' if w['probe_shed'] else 'rest', w['base_us'], w['lim_us'], 100.0 * (w['lim_us'] - w['base_us']) / max(1, w['base_us']), w['se_us'])
        print('%7d | %s | %-24s | %-4s | %5.1f %5.1f %5.1f / %5.1f | %4d | %-34s | %s | %4d %4d | %4d %4d %4d %5d' % (
            w['seq'], 'CPU' if w['bn'] == 1 else 'GPU', STATE.get(w['state'], w['state']), LV[w['lever']] if w['lever'] < len(LV) else '-', w['cpu_us'] / 1e3, w['gpu_us'] / 1e3, w['lim_us'] / 1e3, w['target_us'] / 1e3,
            w['se_us'], pr, w['lv'], w['met'][0], w['met'][1], w['ph_lgt'], w['ph_dec'], w['ph_spl'], w['ph_all']) + (' | H %d F %.2f %s' % (w['res_h'], w['res_f'], POLICY.get(w['policy'], w['policy'])) if w['res_h'] else '') + (' | CS %d' % w['cs'] if w.get('cs') else '') + top)

def dump_events(T):
    print('\nevents:')
    for e in T['evs']:
        print('%7d  %-12s a=%d b=%d v0=%d (0x%x) v1=%d  %s' % (e['seq'], EV.get(e['ev'], e['ev']), e['a'], e['b'], e['v0'], e['v0'], e['v1'], e['text']))

def jsummary(T):
    F = [f for f in T['frames'] if f['active']]
    if not F: return {}
    def st(k): xs = [f[k] for f in F if k in f]; return dict(mean=sum(xs) / len(xs), p50=pct(xs, 50), p90=pct(xs, 90), p99=pct(xs, 99)) if xs else None
    secs = sum(f['frame_us'] for f in F) / 1e6
    return dict(frames=len(F), fps=len(F) / secs if secs else 0, frame=st('frame_us'), cpu=st('cpu_us'), gpu=st('gpu_us'), busy=st('cpu_busy_us'),
                burn=st('burn_us'), l2=st('l2'), tl_cost=st('tl_cost_us'), dev_overhead_us=st('dev_overhead_us'), cpu_bound=sum(f['cpu_bound'] for f in F) / len(F), late=sum(f['late'] for f in F) / len(F),
                ticks=[F[0].get('tick'), F[-1].get('tick')])

def csv(T, prefix):
    import csv as _csv
    with open(prefix + '_frames.csv', 'w', newline='') as f:
        w = _csv.writer(f); keys = ['seq', 'frame_us', 'cpu_us', 'gpu_us', 'gw_us', 'wait_us', 'lim_us', 'pace_n', 'late', 'slk', 'active', 'cpu_bound', 'bn', 'pb_pm', 'pb_ema_us', 'target_us', 'occ', 'pace_en', 'gov_en', 'allow', 'slow', 'map', 'culler_us', 'lclip_us']
        ck = ['tick', 'cpu_busy_us', 'burn_us', 'l2', 'bo', 'pts', 'mode', 'memcyc']
        w.writerow(keys + LV + ['cam_x', 'cam_y', 'cam_z'] + ck)
        for r in T['frames']: w.writerow([r[k] for k in keys] + r['lv'] + list(r['cam']) + [r.get(k, '') for k in ck])
    with open(prefix + '_windows.csv', 'w', newline='') as f:
        w = _csv.writer(f); keys = ['seq', 'bn', 'state', 'lever', 'cpu_us', 'gpu_us', 'lim_us', 'target_us', 'se_us', 'base_us', 'probe_shed', 'probe_ok', 'under_s', 'ph_lgt', 'ph_dec', 'ph_spl', 'ph_all', 'probes', 'kept']
        w.writerow(keys + ['lv_' + x for x in LV] + ['met_' + x for x in LV])
        for r in T['wins']: w.writerow([r[k] for k in keys] + r['lv'] + list(r['met']))
    print('wrote', prefix + '_frames.csv', prefix + '_windows.csv')

if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('file'); ap.add_argument('--csv'); ap.add_argument('--events', action='store_true'); ap.add_argument('--windows', action='store_true')
    ap.add_argument('--json', action='store_true', help='one-line JSON summary only')
    a = ap.parse_args(); T = parse(a.file)
    if a.json:
        import json; print(json.dumps(jsummary(T))); sys.exit(0)
    summary(T)
    if a.windows: dump_windows(T)
    if a.events: dump_events(T)
    if a.csv: csv(T, a.csv)
