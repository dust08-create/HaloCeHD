#!/usr/bin/env python3
"""s303_job.py - #303 (#218 B1): where ip_tick / ip_begin / ip_end spend their time, per stage, at the 30 and the 60 frame-rate target, on hardware (a hw-bridge job; holds the pm lease).
A ptagent / telem build with src/dev/i303.c (#303+). Rides on the #291 recorder (tools/measure/s0_291_job.py, src/dev/s291.c): same arming, same rows, plus the i303 rows.

  python3 tools/measure/s303_job.py BUILD [--scenes b30_battle,b30_elev] [--targets 60,30] [--route pan_only] [--warmup 8] [--max-seconds 40] [--max-loads 32] [--tag NAME]
  python3 tools/measure/s303_job.py --analyse telemetry/s303/RUN        (re-print the tables from the saved rows, no console)

Per scene: scene-load once, the stock hardware profile (stock_profile.py), then per target (60 first): the FRAME RATE byte poked (set_fps_sp / set_fps: 1 = 60, 0 = 30), the scripted pan
played, after --warmup s s291_run 1 -> one row per Present until 256 rows or --max-seconds -> s291_run 0, ONE dump of the buffer (S9_CAP s291 rows, then the i303 rows behind them).
Row layouts: src/dev/s291.c (S9_REC words) and src/dev/i303.c (I3_REC words). Times are NATIVE TSC cycles in us; stock = native x g_slow_pm / 1000 (the 733 MHz estimate).
Output: telemetry/s303/<tag>_<time>/{<scene>_<target>.bin, result.json, table.txt}. Exit codes as s0_291_job."""
import argparse, json, os, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.join(MOD, 'tools', 'aa_eval')); sys.path.insert(0, os.path.join(MOD, 'tools', 'measure'))
import s0_291_job as S
import stock_profile as SP

NEED = S.NEED + ('i303_buf', 'i3_en', 'i3_chk', 'i3_ab', 'ip_hdr_on')
# variants: pokes per recording. L0 / L1 = laps off (the whole-function scopes only: unperturbed) / on (the stage table); H0 / H1 = the header type test (ip_hdr_on) off / on; C = verify the
# header type byte against the datum (i3_chk: counts TCHK / TBAD, perturbs the clean time)
VARIANTS = {'A0': {'i3_en': 0, 'ip_hdr_on': 0, 'i3_chk': 0, 'i3_ab': 0}, 'A1': {'i3_en': 0, 'ip_hdr_on': 1, 'i3_chk': 0, 'i3_ab': 0},
            'S0': {'i3_en': 1, 'ip_hdr_on': 0, 'i3_chk': 0, 'i3_ab': 0}, 'S1': {'i3_en': 1, 'ip_hdr_on': 1, 'i3_chk': 0, 'i3_ab': 0}, 'C1': {'i3_en': 0, 'ip_hdr_on': 1, 'i3_chk': 1, 'i3_ab': 0},
            'AB': {'i3_en': 0, 'ip_hdr_on': 0, 'i3_chk': 0, 'i3_ab': 1},
            'M': {'i3_en': 0, 'ip_hdr_on': 1, 'i3_chk': 0, 'i3_ab': 2}, 'ML': {'i3_en': 1, 'ip_hdr_on': 1, 'i3_chk': 0, 'i3_ab': 2}}
# M / ML (#309): the node change test cycles through ip_cmp_mode i3_knob 0..3 every 32 renders inside ONE recording (i3_ab 2); M = scopes only (clean), ML = with the stage laps      # AB: the header test flips every render inside ONE recording (same scene state), rows split by the state the frame's ticks ran with
DEFAULT_PLAN = 'b30_battle:60:AB;b30_battle:30:AB;b30_elev:60:AB'   # #309: 'b30_battle:60:M,M,ML;b30_battle:30:M,M,ML'
# src/interp.c enums, in order (I3_N stages / I3X_N counts); a row = [present, n x I3_N, cyc x I3_N, L2 lines x I3_N, L1 lines x I3_N, x x I3X_N] u32
I3 = ['TE', 'TB', 'TS', 'TN', 'TR', 'BP', 'BC', 'BS', 'BK', 'BN', 'BX', 'BH', 'BM', 'BJ', 'BB', 'EC', 'EH', 'ER']
I3X = ['HASHN', 'BLENDN', 'NODEN', 'SEENN', 'TCHK', 'TBAD', 'HDR', 'CMP']
I3_REC = 1 + 4 * len(I3) + len(I3X)
NAMES = {'TE': 'tick: slot empty', 'TB': 'tick: datum null / not blendable', 'TS': 'tick: ip_was_seen', 'TN': 'tick: ip_nodes (3 tag lookups)', 'TR': 'tick: record + node copy',
         'BP': 'begin: alpha + prologue', 'BC': 'begin: ip_cams', 'BS': 'begin: loop set-up', 'BK': 'begin: slot without record', 'BN': 'begin: ip_nodes',
         'BX': 'begin: #291 counting block', 'BH': 'begin: per-frame node hashes', 'BM': 'begin: centre jump + node compare', 'BJ': 'begin: per-node jump test',
         'BB': 'begin: save + blend + follow + hash', 'EC': 'end: handle check', 'EH': 'end: rewrite hash', 'ER': 'end: restore copies'}
GROUP = {'T': 'ip_tick', 'B': 'ip_begin', 'E': 'ip_end'}


def parse(blob, nf):
    s9 = S.REC * 4 * S.S9_CAP if hasattr(S, 'S9_CAP') else 256 * S.REC * 4
    rows3 = []
    for i in range(nf):
        w = struct.unpack_from('<%dI' % I3_REC, blob, s9 + i * I3_REC * 4); k = len(I3)
        rows3.append({'present': w[0], 'n': dict(zip(I3, w[1:1 + k])), 'c': dict(zip(I3, w[1 + k:1 + 2 * k])), 'm0': dict(zip(I3, w[1 + 2 * k:1 + 3 * k])),
                      'm1': dict(zip(I3, w[1 + 3 * k:1 + 4 * k])), 'x': dict(zip(I3X, w[1 + 4 * k:]))})
    return S.parse(blob, nf), rows3


def mean(xs): return sum(xs) / float(len(xs)) if xs else 0.0


def analyse(res, blob):
    pm = res.get('slow_pm') or 1000; f = pm / 1000.0 if pm > 1000 else 1.0; tpu = float(res['tsc_per_us'])
    r291, r3 = parse(blob, res['nf']); st = S.stats(r291, tpu, res.get('cal', 0), f, 1.0)
    out = {'frames': len(r3), 'f': f, 'stages': {}, 'frame_us_p50': st['frame_us']['p50'], 'gov_tgt': st['x_GOVTGT']['p50'], 'alpha_p50': st['x_IPALPHA']['p50'],
           'alpha_mean': st['x_IPALPHA']['mean'], 'ticks_mean': st['IPT']['calls_mean'], 'objects_mean': st['x_IPVIS']['mean'], 'nodes_mean': st['x_IPNODES']['mean'],
           'scope': {k: {'native_us_mean': st[k]['us_mean'], 'stock_us_mean': st[k]['us_mean'] * f, 'stock_us_p50': st[k]['us_p50'] * f, 'calls_mean': st[k]['calls_mean']} for k in ('IPT', 'IPB', 'IPE')}}
    for k in I3:
        us = [r['c'][k] / tpu for r in r3]
        out['stages'][k] = {'laps': mean([r['n'][k] for r in r3]), 'us_mean': mean(us), 'stock_us_mean': mean(us) * f, 'stock_us_p50': S.pct(us, 50) * f,
                            'l2': mean([r['m0'][k] for r in r3]), 'l1': mean([r['m1'][k] for r in r3])}
    for k in I3X: out['x_' + k] = mean([r['x'][k] for r in r3])
    return out


def analyse_ab(res, blob):
    """rows split by ip_hdr_on during the frame's ticks (x HDR > 0: on); per group the clean scope times, per call too, and the object / node counts that confound a plain A/B"""
    pm = res.get('slow_pm') or 1000; f = pm / 1000.0 if pm > 1000 else 1.0; tpu = float(res['tsc_per_us'])
    r291, r3 = parse(blob, res['nf']); out = {'f': f, 'groups': {}}
    for name, on in (('off', False), ('on', True)):
        idx = [i for i, r in enumerate(r3) if (r['x']['HDR'] > 0) == on and r291[i]['n']['IPT'] > 0]
        if not idx: continue
        def m(fn): return mean([fn(i) for i in idx])
        g = {'frames': len(idx), 'ipt_us': m(lambda i: r291[i]['c']['IPT'] / tpu * f), 'ipt_calls': m(lambda i: r291[i]['n']['IPT']), 'ipb_us': m(lambda i: r291[i]['c']['IPB'] / tpu * f),
             'ipe_us': m(lambda i: r291[i]['c']['IPE'] / tpu * f), 'objects': m(lambda i: r291[i]['x']['IPVIS']), 'nodes': m(lambda i: r291[i]['x']['IPNODES']),
             'frame_us': m(lambda i: r291[i]['t'] / tpu), 'ipt_us_p50': S.pct([r291[i]['c']['IPT'] / tpu * f for i in idx], 50)}
        g['ipt_per_call'] = g['ipt_us'] / g['ipt_calls'] if g['ipt_calls'] else 0.0
        out['groups'][name] = g
    gs = out['groups']
    if 'on' in gs and 'off' in gs and gs['off']['ipt_per_call']:
        out['saving_ipt_per_call'] = gs['off']['ipt_per_call'] - gs['on']['ipt_per_call']
        out['saving_ipt_per_frame'] = out['saving_ipt_per_call'] * gs['on']['ipt_calls']
        out['saving_pct'] = 100.0 * out['saving_ipt_per_call'] / gs['off']['ipt_per_call']
    return out


CMPNAME = {0: 'k0', 1: 'k1', 2: 'k2', 3: 'k3'}   # i3_knob 0..3 (#309: the prefetch-distance A/B; the knob has no reader on main)


def analyse_cmp(res, blob):
    """#309: rows split by the ip_cmp_mode of the frame's ip_begin (x CMP = mode + 1); the first row after a mode change is dropped (its change detection restarts, no previous state);
    per mode the clean ip_begin / ip_end scope times, the nodes they saw, and the BH / EH / BB stage means (ML only)"""
    pm = res.get('slow_pm') or 1000; f = pm / 1000.0 if pm > 1000 else 1.0; tpu = float(res['tsc_per_us'])
    r291, r3 = parse(blob, res['nf']); out = {'f': f, 'groups': {}}
    mode = [r['x']['CMP'] for r in r3]
    for m in (0, 1, 2, 3):
        idx = [i for i in range(1, len(r3)) if mode[i] == m + 1 and mode[i - 1] == m + 1 and r291[i]['n']['IPB'] > 0]
        if not idx: continue
        def mn(fn): return mean([fn(i) for i in idx])
        g = {'frames': len(idx), 'ipb_us': mn(lambda i: r291[i]['c']['IPB'] / tpu * f), 'ipe_us': mn(lambda i: r291[i]['c']['IPE'] / tpu * f),
             'objects': mn(lambda i: r291[i]['x']['IPVIS']), 'nodes': mn(lambda i: r291[i]['x']['IPNODES']), 'frame_us': mn(lambda i: r291[i]['t'] / tpu),
             'ipb_p50': S.pct([r291[i]['c']['IPB'] / tpu * f for i in idx], 50), 'ipe_p50': S.pct([r291[i]['c']['IPE'] / tpu * f for i in idx], 50),
             'hashn': mn(lambda i: r3[i]['x']['HASHN']), 'blendn': mn(lambda i: r3[i]['x']['BLENDN'])}
        g['sum_us'] = g['ipb_us'] + g['ipe_us']
        for k in ('BH', 'EH', 'BB'): g['st_' + k] = mn(lambda i, k=k: r3[i]['c'][k] / tpu * f)
        out['groups'][CMPNAME[m]] = g
    gs = out['groups']
    for k in ('k1', 'k2', 'k3'):
        if k in gs and 'k0' in gs:
            out['saving_' + k] = gs['k0']['sum_us'] - gs[k]['sum_us']; out['saving_pct_' + k] = 100.0 * out['saving_' + k] / gs['k0']['sum_us'] if gs['k0']['sum_us'] else 0.0
    return out


def table_cmp(name, o):
    L = ['== %s (change test A/B inside one recording; stock us = native x %.2f; frame after a mode switch dropped)' % (name, o['f'])]
    L.append('   %-6s %7s %9s %9s %10s %9s %9s %9s %9s %9s %9s %9s' % ('mode', 'frames', 'IPB us', 'IPE us', 'IPB+IPE', 'IPB p50', 'IPE p50', 'objects', 'nodes', 'BH', 'EH', 'BB'))
    for k in ('k0', 'k1', 'k2', 'k3'):
        g = o['groups'].get(k)
        if g: L.append('   %-6s %7d %9.1f %9.1f %10.1f %9.1f %9.1f %9.1f %9.1f %9.1f %9.1f %9.1f' % (k, g['frames'], g['ipb_us'], g['ipe_us'], g['sum_us'], g['ipb_p50'], g['ipe_p50'], g['objects'], g['nodes'], g['st_BH'], g['st_EH'], g['st_BB']))
    for k in ('k1', 'k2', 'k3'):
        if 'saving_' + k in o: L.append('   %s vs k0: saves %.1f us per frame (stock), %.1f %% of ip_begin + ip_end' % (k, o['saving_' + k], o['saving_pct_' + k]))
    return '\n'.join(L) + '\n'


def table_ab(name, o):
    L = ['== %s (A/B inside one recording; stock us = native x %.2f)' % (name, o['f'])]
    L.append('   %-8s %7s %10s %10s %12s %10s %10s %9s %9s %10s' % ('hdr test', 'frames', 'IPT us', 'IPT calls', 'IPT us/call', 'IPT p50', 'IPB us', 'objects', 'nodes', 'frame us'))
    for k in ('off', 'on'):
        g = o['groups'].get(k)
        if g: L.append('   %-8s %7d %10.1f %10.2f %12.1f %10.1f %10.1f %9.1f %9.1f %10.0f' % (k, g['frames'], g['ipt_us'], g['ipt_calls'], g['ipt_per_call'], g['ipt_us_p50'], g['ipb_us'], g['objects'], g['nodes'], g['frame_us']))
    if 'saving_ipt_per_call' in o:
        L.append('   ip_tick saving: %.1f us per call, %.1f us per frame (stock), %.1f %% of ip_tick' % (o['saving_ipt_per_call'], o['saving_ipt_per_frame'], o['saving_pct']))
    return '\n'.join(L) + '\n'


def table(name, o):
    L = ['== %s: %d frames, frame p50 %.0f us (gov target %s us), ticks/frame %.2f, alpha p50 %s mean %.0f, objects %.1f nodes %.1f per frame, stock factor %.2f' % (
        name, o['frames'], o['frame_us_p50'], o['gov_tgt'], o['ticks_mean'], o['alpha_p50'], o['alpha_mean'], o['objects_mean'], o['nodes_mean'], o['f'])]
    L.append('   whole-function scopes (stock us/frame mean, calls/frame): ' + '; '.join('%s %.0f us (%.1f)' % (k, o['scope'][k]['stock_us_mean'], o['scope'][k]['calls_mean']) for k in ('IPT', 'IPB', 'IPE')))
    L.append('   header type check: %.0f slots checked, %.0f differ from the datum +0x64' % (o['x_TCHK'], o['x_TBAD']))
    if not any(v['laps'] for v in o['stages'].values()): return '\n'.join(L) + '\n'
    L.append('   %-38s %9s %10s %10s %9s %9s %9s' % ('stage (per frame)', 'laps', 'stock us', 'stock p50', 'L2 in', 'L1 in', 'us/lap'))
    for g in 'TBE':
        tot = 0.0
        for k in I3:
            if k[0] != g: continue
            v = o['stages'][k]; tot += v['stock_us_mean']
            L.append('   %-38s %9.1f %10.1f %10.1f %9.1f %9.1f %9.3f' % (NAMES[k], v['laps'], v['stock_us_mean'], v['stock_us_p50'], v['l2'], v['l1'], v['stock_us_mean'] / v['laps'] if v['laps'] else 0))
        L.append('   %-38s %9s %10.1f   (scope %.1f: the rest is the laps themselves)' % (GROUP[g] + ' sum of stages', '', tot, o['scope']['IP' + g]['stock_us_mean']))
    L.append('   counts/frame: nodes hashed %.1f, nodes blended %.1f, nodes copied by ip_tick %.1f, ip_was_seen calls %.1f' % (o['x_HASHN'], o['x_BLENDN'], o['x_NODEN'], o['x_SEENN']))
    return '\n'.join(L) + '\n'


def phase(rig, a, scene, tgt, var, pfile, out_dir, rel_dir, log=print):
    res = {'scene': scene, 'target': tgt, 'variant': var}
    for sym, v in VARIANTS[var].items(): rig.poke32(sym, v)
    rig.poke('set_fps_sp', '01' if tgt == 60 else '00'); rig.poke('set_fps', '01' if tgt == 60 else '00')
    res['set_fps'] = rig.con.read_raw('set_fps', 1)
    rig.poke32('s291_cmd', 1)
    ok, st = S.wait_u32(rig, 's291_state', 1, 8.0)
    res['s7e_state'] = st; res['s7e_armed'] = ok
    res['cal'], res['calt'] = rig.u32('s291_cal'), rig.u32('s291_calt')
    t0 = rig.tick(); rig.play(pfile); time.sleep(a.warmup)
    ts = time.time()
    rig.poke32('s291_run', 1)
    done, rs = S.wait_u32(rig, 's291_rs', 2, a.max_seconds)
    nf = rig.u32('s291_nf'); res['nf'] = nf; res['rs'] = rs; res['seconds'] = round(time.time() - ts, 1)
    rig.poke32('s291_run', 0)
    pong = rig.hw.status().get('pong') or {}
    res['tsc_per_us'] = pong.get('tsc_per_us') or (rig.u32('gov_tsc_us') if rig.has('gov_tsc_us') else 733); res['map'] = pong.get('map')
    res['slow_pm'] = rig.u32('g_slow_pm')
    rig.pause(); res['ticks_played'] = (rig.tick() - t0) if t0 is not None else None
    if nf < 20: raise rig.SC.Fail('only %d rows recorded (rs %s)' % (nf, rs))
    base = rig.u32('s291_buf'); n = (256 * S.REC + nf * I3_REC) * 4
    res['dump'] = rig.dump(base, n, rel_dir + '/%s_%d_%s.bin' % (scene, tgt, var))
    blob = open(os.path.join(out_dir, '%s_%d_%s.bin' % (scene, tgt, var)), 'rb').read()
    if len(blob) < n: raise rig.SC.Fail('dump short: %d of %d bytes (%s)' % (len(blob), n, res['dump']))
    return res, blob


def run(rig, a, out_dir, rel_root, log=print):
    import geaa_accept_job as GA
    top = {'build': a.build, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'route': a.route, 'phases': {}, 'tables': {}}
    GA.retry_result(rig, top)
    with open(GA.SCENES) as f_: sc_all = json.load(f_)
    rig.route_data, ticks = GA.route_hrec(sc_all['paths'], a.route.split(','), a.warmup + a.max_seconds + 4.0); top['route_ticks'] = ticks
    pfile = 's303_route.inp'; orig = {}
    try:
        missing = [s for s in NEED if not rig.has(s)]
        if missing: top['error'] = 'build %s has no %s' % (a.build, ', '.join(missing)); return top
        orig['g_slow_pm'] = rig.u32('g_slow_pm'); orig['fps'] = rig.con.read_raw('set_fps_sp', 1); top['orig'] = orig
        try: orig['hw_state'] = SP.read_state(SP.RigConsole(rig))
        except SP.ProfileError as e: top['error'] = str(e); return top
        plan = {}
        for ent in a.plan.split(';'):
            sc_name, tgt_s, vs = ent.split(':'); plan.setdefault(sc_name, []).append((int(tgt_s), vs.split(',')))
        for scene, runs in plan.items():
            sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(scene) or {}))
            log('==== %s' % scene)
            try:
                def load(attempt, scene=scene, sc=sc):
                    con = SP.RigConsole(rig); rig.goto(scene, sc, a.max_loads); rig.upload(pfile, rig.route_data)
                    try: SP.apply(con, 'stock')
                    except SP.ProfileError as e: raise rig.SC.Fail('hw_profile stock: %s' % e)
                    return {'hw_profile': SP.stamp(con)}
                top['phases']['%s_load' % scene] = GA.run_phase(rig, scene, load, log)
            except rig.SC.Down: raise
            except rig.SC.Fail as e:
                top['phases']['%s_load' % scene] = {'error': str(e)}; log('   %s load failed: %s' % (scene, e)); continue
            for tgt, vars_ in runs:
                for var in vars_:
                    key = '%s_%d_%s' % (scene, tgt, var)
                    try:
                        res, blob = phase(rig, a, scene, tgt, var, pfile, out_dir, rel_root, log)
                        o = (analyse_cmp if var in ('M', 'ML') else analyse_ab if var == 'AB' else analyse)(res, blob); res['analysis'] = o; res['table'] = (table_cmp if var in ('M', 'ML') else table_ab if var == 'AB' else table)(key, o)
                        top['phases'][key] = res; top['tables'][key] = res['table']; log(res['table'])
                    except rig.SC.Down: raise
                    except rig.SC.Fail as e:
                        top['phases'][key] = {'error': str(e)}; log('   %s failed: %s' % (key, e))
                        try: rig.poke32('s291_run', 0); rig.pause()
                        except Exception: pass
                    try: rig.poke32('s291_cmd', 2)
                    except Exception: pass
    except rig.SC.Down as e: top['aborted'] = 'console down: %s' % e; log(top['aborted'])
    except rig.SC.Fail as e: top['error'] = str(e); log('setup failed: %s' % e)
    finally:
        for sym, v in (('i3_en', 1), ('ip_hdr_on', 1), ('i3_chk', 0), ('i3_ab', 0)):
            try: rig.poke32(sym, v)
            except Exception: pass
        top['restore'] = S.restore(rig, orig, log) if orig else {}
        if orig.get('hw_state'):
            try: top['restore']['hw_profile'] = SP.restore(SP.RigConsole(rig), orig['hw_state'])
            except Exception as e: top['restore']['hw_profile'] = 'FAILED %s' % e; log('restore hw_profile failed: %s' % e)
    return top


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--plan', default=DEFAULT_PLAN, help='scene:target:VARIANT,VARIANT;... (variants: %s)' % ','.join(VARIANTS)); ap.add_argument('--route', default='pan_only')
    ap.add_argument('--warmup', type=float, default=8.0); ap.add_argument('--max-seconds', type=float, default=40.0)
    ap.add_argument('--max-loads', type=int, default=32); ap.add_argument('--tag'); ap.add_argument('--analyse', metavar='RUN_DIR')
    a = ap.parse_args(argv)
    if a.analyse:
        top = json.load(open(os.path.join(a.analyse, 'result.json')))
        for key, ph in top['phases'].items():
            if 'error' in ph: print('== %s FAILED %s' % (key, ph['error'])); continue
            if 'nf' not in ph: continue
            blob = open(os.path.join(a.analyse, '%s.bin' % key), 'rb').read()
            v = ph.get('variant')
            print((table_cmp(key, analyse_cmp(ph, blob)) if v in ('M', 'ML') else table_ab(key, analyse_ab(ph, blob)) if v == 'AB' else table(key, analyse(ph, blob))), end='')
        return 0
    if not a.build: ap.error('BUILD (or --analyse RUN_DIR)')
    import hw
    rel = 'mod/telemetry/s303/%s_%s' % (a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))
    out_dir = os.path.join((os.environ.get('HW_DATA_DIR') or MOD), *rel.split('/')[1:]); os.makedirs(out_dir, exist_ok=True)
    tok = hw.acquire('pm', task='303 / 309 stage split', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    rc = 2
    try:
        print('ensure_build', hw.ensure_build(a.build), flush=True)
        top = run(S.JobRig(rel, a.build), a, out_dir, rel, log=lambda s: print(s, flush=True))
        S.jdump(top, os.path.join(out_dir, 'result.json'))
        txt = ''.join((top['tables'].get(k) or '== %s FAILED %s\n' % (k, p.get('error'))) for k, p in top['phases'].items() if 'nf' in p or 'error' in p)
        open(os.path.join(out_dir, 'table.txt'), 'w').write(txt); print(txt, end=''); print('restore', json.dumps(top.get('restore'))); print('out', out_dir)
        rc = S.rc_of(top)
    finally:
        try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
