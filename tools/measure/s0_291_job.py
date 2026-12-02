#!/usr/bin/env python3
"""s0_291_job.py - #291 (#218 S0): per-frame calls and time of every consumer of the node matrices, on hardware (a hw-bridge job; holds the pm lease).
A ptagent / telem build with src/dev/s291.c (#291+).

  python3 tools/measure/s0_291_job.py BUILD [--scenes b30_battle,battle1] [--route pan_only] [--warmup 8] [--max-seconds 40] [--max-loads 32] [--tag NAME]
  python3 tools/measure/s0_291_job.py --analyse telemetry/s291/RUN        (re-print the table from the saved rows, no console)

Per scene (agent/hw_scenes.json, the geaa_accept scenes: b30_battle = b30, battle1 = c40): scene-load, the stock hardware profile (stock_profile.py: slow disk +
g_slow_pm 1910, put back at the end), the FRAME RATE target 60 (set_fps_sp / set_fps = 1), s291_cmd 1 (buffer, calibration, the 0x7E530 call-site patches), the scripted
pan played, after --warmup s s291_run 1 -> one row per Present until 256 rows or --max-seconds -> s291_run 0, the rows dumped from s291_buf, s291_cmd 2 (bytes back).
Every poke is restored in a finally. Row layout and symbols: src/dev/s291.c. Times are NATIVE TSC cycles in us (raw rdtsc, no slow-down point; nmx_wrap's own region clock is divided by
g_slow_pm / 1000 when region points burn); the scope overhead (s291_cal cycles per scope, measured at arm) is subtracted in the `net` columns and the stock-CPU estimate is net x g_slow_pm / 1000.
Output: telemetry/s291/<tag>_<time>/{<scene>.bin, result.json, table.txt}. Exit 0 = every scene measured, 1 = a scene failed, 2 = setup error, 3 = console down."""
import argparse, json, os, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.join(MOD, 'tools', 'aa_eval')); sys.path.insert(0, os.path.join(MOD, 'tools', 'measure'))
import stock_profile as SP

# NOTE (#304): on a build with seam_skin.c's S304_* (t304*), the slots S7E, CAL, SITE0..4 and S7ENODES carry the face-pass split of tools/measure/s0_304_job.py, NOT 0x7E530 data:
# the 'stock 0x7E530' row and the per-call-site line below are meaningless there (read them with s0_304_job.py).
NEED = ('s291_cmd', 's291_run', 's291_state', 's291_nf', 's291_rs', 's291_buf', 's291_cal', 's291_calt', 'set_fps_sp', 'set_fps', 'g_slow_pm')
# helpers.h enums, in order (S9_N scopes / S9X_N counts); a row = [present, tsc_delta, n x S9_N, cyc x S9_N, x x S9X_N] u32
S9 = ['NMPRE', 'NMC', 'NMPOST', 'IPT', 'IPB', 'IPE', 'CVP', 'CVSQ', 'KSET', 'PROJ', 'FACEX', 'S7E', 'CAL']
S9X = ['NOGRAPH', 'NMSKIP', 'IPVIS', 'IPNODES', 'IPNG', 'IPST', 'IPSTN', 'IPCMP', 'IPBAD', 'IPALPHA', 'SDCALL', 'SDSAME', 'SDNODES', 'SDHITL', 'SDHITF', 'FACEX', 'CVSQN',
       'SITE0', 'SITE1', 'SITE2', 'SITE3', 'SITE4', 'S7ENODES', 'GOVCPU', 'GOVGPU', 'GOVTGT']
REC = 2 + 2 * len(S9) + len(S9X)
# the design's estimates (#218 12-01 comment): ms per frame on b30 (low, high); S1 culler sqrt, S2 composed-node memo, S3 interp identity skip
EST = {'S1': (0.2, 0.7), 'S2': (0.1, 0.3), 'S3': (0.1, 0.5)}
CAL_FREE = ('NMC', 'S7E')                                  # timed by their own clock (nmx_wrap / the stub), no scope overhead to subtract


def jdump(o, p, **k):
    with open(p, 'w') as f: json.dump(o, f, indent=1, default=str, **k)


def parse(blob, nf):
    """rows -> list of dicts {t (tsc cycles), n{}, c{}, x{}}"""
    out = []
    for i in range(nf):
        w = struct.unpack_from('<%dI' % REC, blob, i * REC * 4)
        n = dict(zip(S9, w[2:2 + len(S9)])); c = dict(zip(S9, w[2 + len(S9):2 + 2 * len(S9)])); x = dict(zip(S9X, w[2 + 2 * len(S9):]))
        out.append({'present': w[0], 't': w[1], 'n': n, 'c': c, 'x': x})
    return out


def pct(xs, p):
    xs = sorted(xs)
    if not xs: return None
    k = (len(xs) - 1) * p / 100.0; lo = int(k); hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def stats(rows, tpu, cal, f=1.0, nmc_div=1.0):
    """per consumer: calls/frame p50 / p99, NATIVE us/frame raw p50 / p99, net (scope overhead n x cal removed) p50 / p99 / mean, and the stock-CPU estimate = net x f
    (f = g_slow_pm / 1000; nmc_div = f when nmx_wrap's region clock already carries the slow-down burn, so NMC is brought back to native first)"""
    def series(f_): return [f_(r) for r in rows]
    res = {'frames': len(rows), 'tsc_per_us': tpu, 'cal_cycles': cal, 'f': f, 'nmc_div': nmc_div}
    for k in S9:
        if k == 'CAL': continue
        dv = nmc_div if k == 'NMC' else 1.0
        ns = series(lambda r: r['n'][k]); raw = series(lambda r: r['c'][k] / dv / tpu)
        net = series(lambda r: max(0.0, r['c'][k] / dv - (0 if k in CAL_FREE else r['n'][k] * cal)) / tpu)
        res[k] = {'calls_p50': pct(ns, 50), 'calls_p99': pct(ns, 99), 'calls_mean': sum(ns) / float(len(ns)), 'us_p50': pct(raw, 50), 'us_p99': pct(raw, 99), 'us_mean': sum(raw) / len(raw),
                  'net_p50': pct(net, 50), 'net_p99': pct(net, 99), 'net_mean': sum(net) / len(net)}
        for q in ('p50', 'p99', 'mean'): res[k]['stock_' + q] = res[k]['net_' + q] * f
    for k in S9X:
        v = series(lambda r: r['x'][k]); res['x_' + k] = {'p50': pct(v, 50), 'p99': pct(v, 99), 'mean': sum(v) / float(len(v)), 'sum': sum(v)}
    ft = series(lambda r: r['t'] / tpu); res['frame_us'] = {'p50': pct(ft, 50), 'p99': pct(ft, 99), 'mean': sum(ft) / len(ft)}
    return res


def derived(st):
    """NM total (pre + compute + post), the shares for A2 / A3, and the S1-S3 saving bounds in ms per frame, each next to the design's [E]"""
    d = {}
    nm = {q: sum(st[k][q] for k in ('NMPRE', 'NMC', 'NMPOST')) for q in ('net_p50', 'net_p99', 'net_mean', 'us_p50', 'us_p99', 'us_mean', 'stock_p50', 'stock_p99', 'stock_mean')}
    nm['calls_p50'] = st['NMPRE']['calls_p50']; nm['calls_p99'] = st['NMPRE']['calls_p99']; nm['calls_mean'] = st['NMPRE']['calls_mean']
    d['NM'] = nm
    nodes = st['x_IPNODES']['sum']; ips = st['x_IPSTN']['sum']
    d['a3_static_node_share'] = ips / float(nodes) if nodes else None
    d['a3_static_obj_share'] = st['x_IPST']['sum'] / float(st['x_IPVIS']['sum']) if st['x_IPVIS']['sum'] else None
    d['a3_nograph_obj_share'] = st['x_IPNG']['sum'] / float(st['x_IPVIS']['sum']) if st['x_IPVIS']['sum'] else None
    d['a3_pred_wrong'] = (st['x_IPBAD']['sum'], st['x_IPCMP']['sum'])
    sd = st['x_SDNODES']['sum']
    d['a2_hit_full'] = st['x_SDHITF']['sum'] / float(sd) if sd else None
    d['a2_hit_last'] = st['x_SDHITL']['sum'] / float(sd) if sd else None
    d['a2_same_key'] = st['x_SDSAME']['sum'] / float(st['x_SDCALL']['sum']) if st['x_SDCALL']['sum'] else None
    # saving bounds (mean ms / frame at the stock CPU = native net x g_slow_pm / 1000): S1 the whole Newton loop (the replacement costs ~k sqrtss); S2 the setup time x hit share (an upper bound:
    # the setup also holds the face pass); S3 ip_tick + ip_begin x the static node share (upper bound: ip_begin's per-object loop work is per node)
    d['S1_ms'] = st['CVSQ']['stock_mean'] / 1000.0
    d['S2_ms'] = (st['KSET']['stock_mean'] * (d['a2_hit_full'] or 0.0)) / 1000.0
    d['S3_ms'] = ((st['IPT']['stock_mean'] + st['IPB']['stock_mean']) * (d['a3_static_node_share'] or 0.0)) / 1000.0
    d['verdict'] = {k: ('confirmed' if EST[k[:2]][0] <= d[k + '_ms'] <= EST[k[:2]][1] else 'smaller' if d[k + '_ms'] < EST[k[:2]][0] else 'larger') for k in ('S1', 'S2', 'S3')}
    return d


def table(scene, st, d, meta):
    L = ['== %s: %d frames, frame p50 %.0f us p99 %.0f us (target %s us), gov CPU p50 %s us, fps_target %s, %s' % (
        scene, st['frames'], st['frame_us']['p50'], st['frame_us']['p99'], st['x_GOVTGT']['p50'], st['x_GOVCPU']['p50'], meta.get('set_fps'), meta.get('hw_profile'))]
    L.append('   ticks/frame mean %.2f, alpha p50 %s, TSC %.1f cycles/us, scope overhead %d cycles inside / %d cycles in all (S291_SCOPE pair, measured at arm)' % (
        st['IPT']['calls_mean'], st['x_IPALPHA']['p50'], st['tsc_per_us'], meta.get('cal', 0), meta.get('calt', 0)))
    o = meta.get('occ') or {}
    if o.get('n'): L.append('   culler (occ_last, %d samples, sums): ptest %d pocc %d pbad %d pbadm %d pbads %d; per sample ptest %.1f pocc %.2f pbad %.3f pbads %.3f' % (
        o['n'], o['ptest'], o['pocc'], o['pbad'], o['pbadm'], o['pbads'], o['ptest'] / o['n'], o['pocc'] / o['n'], o['pbad'] / o['n'], o['pbads'] / o['n']))
    L.append('   us = native (the console runs 1000 per mille); stock = native x %.2f (g_slow_pm / 1000, the 733 MHz estimate); net = the scope overhead removed' % st['f'])
    L.append('   %-32s %9s %9s %10s %10s %10s %10s %10s' % ('consumer [M]', 'calls p50', 'calls p99', 'us p50 net', 'us p99 net', 'stock p50', 'stock p99', 'raw p50'))
    rows = [('nm_wrap total (pre+compute+post)', d['NM']), ('  nmx_pre (every object)', st['NMPRE']), ('  0x8DDF0 computed', st['NMC']), ('  nmx_post', st['NMPOST']),
            ('ip_tick', st['IPT']), ('ip_begin', st['IPB']), ('ip_end', st['IPE']), ('culler occ_part (CV_PART)', st['CVP']), ('  its Newton sqrt loop', st['CVSQ']),
            ('GEAA SW_KSET (sems_draw setup)', st['KSET']), ('GEAA SK_PROJ (sems_projx)', st['PROJ']), ('GEAA SK_FACEX path (sems_exact)', st['FACEX']), ('stock 0x7E530', st['S7E'])]
    for name, v in rows:
        L.append('   %-32s %9.1f %9.1f %10.1f %10.1f %10.1f %10.1f %10.1f' % (name, v['calls_p50'], v['calls_p99'], v['net_p50'], v['net_p99'], v['stock_p50'], v['stock_p99'], v['us_p50']))
    def xs(k): return '%s p50 %s p99 %s mean %.1f' % (k, st['x_' + k]['p50'], st['x_' + k]['p99'], st['x_' + k]['mean'])
    L.append('   counts/frame: ' + '; '.join(xs(k) for k in ('NOGRAPH', 'NMSKIP', 'IPVIS', 'IPNODES', 'IPNG', 'IPST', 'IPSTN', 'FACEX', 'CVSQN', 'S7ENODES')))
    L.append('   (a #304 build reuses the stock 0x7E530 row and these per-site counts for the face-pass split: ignore them there, see s0_304_job.py)')
    L.append('   0x7E530 per call site (666D1 66856 6F7C0 74CCB A2918): ' + ' '.join('%.1f' % st['x_SITE%d' % i]['mean'] for i in range(5)))
    L.append('   A3 (ip_begin): objects without an animation graph %.1f %% of the objects it looks at; nodes 0x8DDF0 did not rewrite since the last render: %.1f %% of the nodes, %.1f %% of the objects; '
             'predicted static but changed: %d of %d compared' % (100 * (d['a3_nograph_obj_share'] or 0), 100 * (d['a3_static_node_share'] or 0), 100 * (d['a3_static_obj_share'] or 0), *d['a3_pred_wrong']))
    L.append('   A2 (sems_draw): node block + window memo hit %.1f %% of the composed nodes (last-key memo %.1f %%); %.1f %% of the part draws repeat the previous key' % (
        100 * (d['a2_hit_full'] or 0), 100 * (d['a2_hit_last'] or 0), 100 * (d['a2_same_key'] or 0)))
    L.append('   SAVING BOUNDS [M] ms/frame (stock-CPU estimate, mean) vs design [E]: S1 %.2f (E %.1f-%.1f: %s); S2 %.2f (E %.1f-%.1f: %s); S3 %.2f (E %.1f-%.1f: %s)' % (
        d['S1_ms'], *EST['S1'], d['verdict']['S1'], d['S2_ms'], *EST['S2'], d['verdict']['S2'], d['S3_ms'], *EST['S3'], d['verdict']['S3']))
    return '\n'.join(L) + '\n'


OCC_N, OCC_PTEST, OCC_POCC, OCC_PBAD, OCC_PBADM, OCC_PBADS = 30, 25, 26, 27, 28, 29    # u32 index in struct occ_stats (src/occ.c); occ_last = the last finished frame


def occ_sampler(rig, acc):
    """#292: the culler's per-part result (ptest / pocc / pbad / pbadm / pbads of occ_last) read once per poll while the rows are recorded; summed into acc"""
    def one():
        w = rig.con.u32s('occ_last', OCC_N)
        acc['n'] += 1
        for k, i in (('ptest', OCC_PTEST), ('pocc', OCC_POCC), ('pbad', OCC_PBAD), ('pbadm', OCC_PBADM), ('pbads', OCC_PBADS)): acc[k] += w[i]
    return one


def wait_u32(rig, sym, want, timeout, poll=0.5, each=None):
    t = time.time(); v = None
    while time.time() - t < timeout:
        v = rig.u32(sym)
        if each:
            try: each()
            except Exception: pass                                 # a sample is optional: the rows are the measurement
        if v == want: return True, v
        time.sleep(poll)
    return False, v


def phase(rig, a, scene, sc, pfile, out_dir, rel_dir, log=print):
    res = {'scene': scene}
    con = SP.RigConsole(rig)
    rig.goto(scene, sc, a.max_loads); rig.upload(pfile, rig.route_data)
    try: res['hw_profile_apply'] = SP.apply(con, 'stock')
    except SP.ProfileError as e: raise rig.SC.Fail('hw_profile stock: %s' % e)
    res['hw_profile'] = SP.stamp(con)
    rig.poke('set_fps_sp', '01'); rig.poke('set_fps', '01')                    # FRAME RATE target 60 (effective byte too: the apply path copies the _sp byte at the next map load)
    rig.poke32('s291_cmd', 1)
    ok, st = wait_u32(rig, 's291_state', 1, 8.0)
    res['s7e_state'] = st; res['s7e_armed'] = ok
    if not ok: log('   0x7E530 patch NOT armed (s291_state %#x): the other counters still run' % st)
    cal, calt = rig.u32('s291_cal'), rig.u32('s291_calt'); res['cal'], res['calt'] = cal, calt
    res['set_fps'] = rig.con.read_raw('set_fps', 1)
    t0 = rig.tick(); rig.play(pfile); tw = time.time()
    time.sleep(a.warmup)
    ts = time.time()
    rig.poke32('s291_run', 1)
    occ = res['occ'] = {'n': 0, 'ptest': 0, 'pocc': 0, 'pbad': 0, 'pbadm': 0, 'pbads': 0}
    done, rs = wait_u32(rig, 's291_rs', 2, a.max_seconds, each=occ_sampler(rig, occ) if rig.has('occ_last') else None)
    nf = rig.u32('s291_nf'); res['nf'] = nf; res['rs'] = rs; res['seconds'] = round(time.time() - ts, 1)
    rig.poke32('s291_run', 0)
    pong = rig.hw.status().get('pong') or {}
    res['tsc_per_us'] = pong.get('tsc_per_us'); res['map'] = pong.get('map')
    res['slow_pm'] = rig.u32('g_slow_pm'); res['slow_mode'] = rig.u32('g_slow_mode') & 0xFF if rig.has('g_slow_mode') else None
    rig.pause(); res['ticks_played'] = (rig.tick() - t0) if t0 is not None else None
    if not res['tsc_per_us']: res['tsc_per_us'] = rig.u32('gov_tsc_us') if rig.has('gov_tsc_us') else 733
    if nf < 20: raise rig.SC.Fail('only %d rows recorded (rs %s)' % (nf, rs))
    base = rig.u32('s291_buf')
    dump = rig.dump(base, nf * REC * 4, rel_dir + '/%s.bin' % scene); res['dump'] = dump
    blob = open(os.path.join(out_dir, '%s.bin' % scene), 'rb').read()
    if len(blob) < nf * REC * 4: raise rig.SC.Fail('dump short: %d of %d bytes (%s)' % (len(blob), nf * REC * 4, dump))
    return res, blob


def analyse_scene(scene, res, blob):
    pm = res.get('slow_pm') or 1000; f = pm / 1000.0 if pm > 1000 else 1.0
    nmc_div = f if (res.get('slow_mode') or 0) & 4 and pm > 1000 else 1.0         # g_slow_mode bit 2: the region points burn, nmx_wrap's clock reads stock-speed time
    rows = parse(blob, res['nf']); st = stats(rows, float(res['tsc_per_us']), res.get('cal', 0), f, nmc_div); d = derived(st)
    return table(scene, st, d, res), st, d


def restore(rig, orig, log=print):
    done = {}
    for sym, v in (('s291_run', 0), ('s291_cmd', 2)):
        try: rig.poke32(sym, v); done[sym] = v
        except Exception as e: done[sym] = 'FAILED %s' % e; log('restore %s failed: %s' % (sym, e))
    try: done['patch_off'] = wait_u32(rig, 's291_state', 0, 6.0)[0]
    except Exception as e: done['patch_off'] = 'FAILED %s' % e
    try: rig.poke32('g_slow_pm', orig.get('g_slow_pm') or 1000); done['g_slow_pm'] = orig.get('g_slow_pm')
    except Exception as e: done['g_slow_pm'] = 'FAILED %s' % e
    return done


def run(rig, a, out_dir, rel_root, log=print):
    import geaa_accept_job as GA
    top = {'build': a.build, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'route': a.route, 'phases': {}, 'tables': {}}
    GA.retry_result(rig, top)
    with open(GA.SCENES) as f_: sc_all = json.load(f_)
    rig.route_data, ticks = GA.route_hrec(sc_all['paths'], a.route.split(','), a.warmup + a.max_seconds + 4.0); top['route_ticks'] = ticks
    pfile = 's291_route.inp'; orig = {}
    try:
        missing = [s for s in NEED if not rig.has(s)]
        if missing: top['error'] = 'build %s has no %s (not a #291 telem / ptagent build)' % (a.build, ', '.join(missing)); return top
        orig['g_slow_pm'] = rig.u32('g_slow_pm'); top['orig'] = orig
        try: orig['hw_state'] = SP.read_state(SP.RigConsole(rig))
        except SP.ProfileError as e: top['error'] = str(e); return top
        for scene in [s.strip() for s in a.scenes.split(',') if s.strip()]:
            sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(scene) or {}))
            log('==== %s' % scene)
            def one(attempt, scene=scene, sc=sc):
                res, blob = phase(rig, a, scene, sc, pfile, out_dir, rel_root, log)
                txt, st, d = analyse_scene(scene, res, blob); res['stats'] = st; res['derived'] = d; res['table'] = txt
                return res
            try:
                top['phases'][scene] = GA.run_phase(rig, scene, one, log); top['tables'][scene] = top['phases'][scene].get('table'); log(top['tables'][scene] or '')
            except rig.SC.Down: raise
            except rig.SC.Fail as e:
                top['phases'][scene] = {'error': str(e)}; log('   %s failed: %s' % (scene, e))
                try: rig.poke32('s291_run', 0); rig.pause()
                except Exception: pass
            try: rig.poke32('s291_cmd', 2)                                     # the next scene load may relaunch; the bytes go back first either way
            except Exception: pass
    except rig.SC.Down as e: top['aborted'] = 'console down: %s' % e; log(top['aborted'])
    except rig.SC.Fail as e: top['error'] = str(e); log('setup failed: %s' % e)
    finally:
        top['restore'] = restore(rig, orig, log) if orig else {}
        if orig.get('hw_state'):
            try: top['restore']['hw_profile'] = SP.restore(SP.RigConsole(rig), orig['hw_state'])
            except Exception as e: top['restore']['hw_profile'] = 'FAILED %s' % e; log('restore hw_profile failed: %s' % e)
    return top


def rc_of(top):
    if top.get('aborted'): return 3
    if top.get('error'): return 2
    return 1 if not top['phases'] or any('error' in p for p in top['phases'].values()) else 0


class JobRig:
    """geaa_accept_job.Rig (paced console, scene loads, route playback) + the dump call"""
    def __init__(self, rel, build):
        import geaa_accept_job as GA
        self._r = GA.Rig(rel, build); self.hw, self.SC, self.con = self._r.hw, self._r.SC, self._r.con

    def __getattr__(self, k): return getattr(self._r, k)

    def dump(self, addr, n, rel_out):
        r = self.con._call(self.hw.agent, 'dump', 300, addr=hex(addr), len=hex(n), out=rel_out, timeout=250)
        return {'bytes': r.get('bytes'), 'n_missing': r.get('n_missing'), 'missing': r.get('missing'), 'seconds': r.get('seconds')}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--scenes', default='b30_battle,battle1'); ap.add_argument('--route', default='pan_only')
    ap.add_argument('--warmup', type=float, default=8.0); ap.add_argument('--max-seconds', type=float, default=40.0)
    ap.add_argument('--max-loads', type=int, default=32); ap.add_argument('--tag'); ap.add_argument('--analyse', metavar='RUN_DIR')
    a = ap.parse_args(argv)
    if a.analyse:
        top = json.load(open(os.path.join(a.analyse, 'result.json')))
        for scene, ph in top['phases'].items():
            if 'error' in ph: print('== %s FAILED %s' % (scene, ph['error'])); continue
            print(analyse_scene(scene, ph, open(os.path.join(a.analyse, '%s.bin' % scene), 'rb').read())[0], end='')
        return 0
    if not a.build: ap.error('BUILD (or --analyse RUN_DIR)')
    import hw
    rel = 'mod/telemetry/s291/%s_%s' % (a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))
    out_dir = os.path.join((os.environ.get('HW_DATA_DIR') or MOD), *rel.split('/')[1:]); os.makedirs(out_dir, exist_ok=True)
    tok = hw.acquire('pm', task='291 s0', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    rc = 2
    try:
        print('ensure_build', hw.ensure_build(a.build), flush=True)
        top = run(JobRig(rel, a.build), a, out_dir, rel, log=lambda s: print(s, flush=True))
        jdump(top, os.path.join(out_dir, 'result.json'))
        txt = ''.join((top['tables'].get(s) or '== %s FAILED %s\n' % (s, p.get('error'))) for s, p in top['phases'].items())
        open(os.path.join(out_dir, 'table.txt'), 'w').write(txt); print(txt, end=''); print('restore', json.dumps(top.get('restore'))); print('out', out_dir)
        rc = rc_of(top)
    finally:
        try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
