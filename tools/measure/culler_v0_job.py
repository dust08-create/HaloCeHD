#!/usr/bin/env python3
"""culler_v0_job.py - task 147b: CULLER V2 STAGE V0 on hardware (docs/modules/culler.md, stage V0; a hw-bridge job, holds the pm
lease). telem / study / ptagent builds with src/dev/cv0.c (task 147b+).

  python3 tools/measure/culler_v0_job.py BUILD [--scenes b30_battle,battle1] [--slow 1000,1910] [--reps 3] [--seconds 20] [--warmup 8]
                                         [--route pan_only] [--max-loads 32] [--tag NAME]
  python3 tools/measure/culler_v0_job.py --analyse telemetry/culler_v0/RUN     (re-write summary.txt from result.json, no console)

Per scene x g_slow_pm (1000 = native, 1910 = stock 733 MHz emulation; poked as raw little-endian bytes through Rig.poke32: 1910 -> 76070000,
1000 -> e8030000) x rep: scene-load NAME (agent/hw_scenes.json, the geaa_accept scenes), cv0_on 3 (cost split + GPU at E), the scripted pan
(geaa_accept_job.route_hrec: tools/aa_eval/examples/seam_sweep_scenes.json paths, tick exact) played; after --warmup s: cv0_reset 1 -> --seconds
of measuring -> cv0_hold 1 (wait for cv0_held: one consistent window frozen at a frame end) -> cv0_st read (hw.cv0_decode) + task 106a's frame
attribution (hw.fa_decode: GPU phases, tick buckets) -> cv0_hold 0. Every poke is restored in a finally (cv0_hold 0, cv0_on 0, g_slow_pm).

D-STALL (decision D2) is NOT switched on the console: RE-2 / RE-3 are open; the "with D-STALL" latency is the
estimate max(0, stamp before N's Present - E submit) from the same frames.

Output: telemetry/culler_v0/<tag>_<time>/{result.json, summary.txt}. summary.txt: the cost split (native us / frame and x1.91 stock
estimates: owner 147c D12, g_slow_pm burns only at the limiter / markers, mod code runs at native speed), the GPU-at-E histogram per load
class, fence latencies now and with D-STALL, readiness at the first cull_ranges, the CPU stage timeline (owner 147c D8), and the D11 verdict
(raster share of the culler cost > or < 25 %, judged on b30_battle at 1910, else the first scene measured).
Exit 0 = every phase measured, 1 = a phase failed, 2 = setup / usage error, 3 = console down (power-cycle + console-up, then submit again)."""
import argparse, json, os, statistics, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in ('tools', os.path.join('tools', 'aa_eval'), os.path.join('tools', 'measure')): sys.path.insert(0, os.path.join(MOD, _p))

NEED = ('cv0_on', 'cv0_reset', 'cv0_hold', 'cv0_held', 'cv0_st', 'g_slow_pm')
STOCK = 1.91                                     # owner 147c D12: x1.91 estimate for native mod-region costs (733 MHz)
D11_PCT = 25.0
GATE_DSTALL_READY = 90.0                         # §13 V0 gate: E-readiness with D-STALL >= 90 % at cull_ranges in CPU-bound frames
GATE_V5_BAL = 20.0                               # D3 / V5: >= 20 % of frames balanced with GET before gm_post at E


def jdump(o, p): json.dump(o, open(p, 'w'), indent=1, default=str)


def le_hex(v): return struct.pack('<I', v).hex()


def wait_held(rig, timeout=3.0):
    t = time.time()
    while time.time() - t < timeout:
        if rig.u32('cv0_held') == 1: return True
        time.sleep(0.05)
    return False


def read_window(rig):
    """one frozen window -> {'cv0': decode, 'fa': groups / gpu phases or error}"""
    rd = lambda sym, n: rig.con.u32s(sym, n)
    out = {'cv0': rig.hw.cv0_decode(rd)}
    try:
        d = rig.hw.fa_decode(rd)
        out['fa'] = {'groups_us': d.get('groups_us'), 'gpu_phases_us': (d.get('gpu') or {}).get('phases_us'), 'window': d.get('window')}
    except rig.SC.Down: raise
    except Exception as e: out['fa'] = {'error': str(e)[:200]}
    return out


def phase(rig, a, scene, sc, pm, rep, pfile, route_ticks, log=print):
    res = {'scene': scene, 'g_slow_pm': pm, 'rep': rep}
    if rig.loaded_scene != scene or a.reload:
        rig.goto(scene, sc, a.max_loads); rig.loaded_scene = scene; rig.upload(pfile, rig.route_data)
    rig.poke32('g_slow_pm', pm)                                      # raw LE bytes (1910 -> 76070000)
    rig.poke32('cv0_hold', 0); rig.poke32('cv0_on', 3)
    t0 = rig.tick(); rig.play(pfile); tw = time.time()
    time.sleep(a.warmup)
    rig.poke32('cv0_reset', 1)
    time.sleep(a.seconds)
    rig.poke32('cv0_hold', 1)
    if not wait_held(rig): raise rig.SC.Fail('cv0_hold not taken (no frame ends?)')
    res.update(read_window(rig))
    rig.poke32('cv0_hold', 0)
    left = tw + route_ticks / 30.0 - time.time()
    if left > 0 and a.finish_route: time.sleep(left)
    rig.pause(); res['ticks_played'] = (rig.tick() - t0) if t0 is not None else None
    sp = res['cv0']['split']
    log('   %s pm %d rep %d: %s frames, culler %s us (raster %s %%)' % (scene, pm, rep, sp['frames'], sp['total_us'], sp['raster_share_pct']))
    return res


def restore(rig, orig, log=print):
    done = {}
    for sym, v in (('cv0_hold', 0), ('cv0_on', 0), ('g_slow_pm', orig.get('g_slow_pm') or 1000)):
        try: rig.poke32(sym, v); done[sym] = v
        except Exception as e: done[sym] = 'FAILED %s' % e; log('restore %s failed: %s' % (sym, e))
    return done


def run(rig, a, log=print):
    import geaa_accept_job as GA
    top = {'build': a.build, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'route': a.route, 'phases': {}}
    GA.retry_result(rig, top)
    with open(GA.SCENES) as f_: sc_all = json.load(f_)
    paths = sc_all['paths']
    rig.route_data, ticks = GA.route_hrec(paths, a.route.split(','), a.warmup + a.seconds + 2.0); top['route_ticks'] = ticks
    pfile = 'cv0_route.inp'; orig = {}; rig.loaded_scene = None
    try:
        missing = [s for s in NEED if not rig.has(s)]
        if missing: top['error'] = 'build %s has no %s (not a task-147b telem / study / ptagent build)' % (a.build, ', '.join(missing)); return top
        orig['g_slow_pm'] = rig.u32('g_slow_pm'); top['orig'] = orig
        for scene in [s.strip() for s in a.scenes.split(',') if s.strip()]:
            sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(scene) or {}))
            for pm in [int(x) for x in str(a.slow).split(',') if x.strip()]:
                for rep in range(a.reps):
                    key = '%s_pm%d_r%d' % (scene, pm, rep); log('==== %s' % key)
                    try: top['phases'][key] = GA.run_phase(rig, key, lambda attempt: phase(rig, a, scene, sc, pm, rep, pfile, ticks, log), log)
                    except rig.SC.Down: raise
                    except rig.SC.Fail as e:
                        top['phases'][key] = {'scene': scene, 'g_slow_pm': pm, 'rep': rep, 'error': str(e)}; log('   %s failed: %s' % (key, e))
                        try: rig.poke32('cv0_hold', 0); rig.pause()
                        except Exception: pass
    except rig.SC.Down as e: top['aborted'] = 'console down: %s' % e; log(top['aborted'])
    except rig.SC.Fail as e: top['error'] = str(e); log('setup failed: %s' % e)
    finally:
        top['restore'] = restore(rig, orig, log) if orig else {}
    return top


# ------------------------------------------------------------------------------------------------ analysis (host-tested)
def _med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def _stock(v): return None if v is None else round(v * STOCK, 1)


def cell_stats(reps):
    """the reps of one (scene, pm) -> medians of the split, the GPU-at-E block per class, the timeline"""
    ok = [r for r in reps if 'cv0' in r and r['cv0']['split']['frames']]
    out = {'reps': len(reps), 'reps_ok': len(ok), 'reps_failed': [r.get('error') for r in reps if 'error' in r]}
    if not ok: return out
    sp = [r['cv0']['split'] for r in ok]
    cats = sorted({k for s in sp for k in s['categories_us']})
    out['split'] = {'total_us': _med(s['total_us'] for s in sp), 'raster_share_pct': _med(s['raster_share_pct'] for s in sp),
                    'raster_share_min_pct': min(s['raster_share_pct'] for s in sp), 'raster_share_max_pct': max(s['raster_share_pct'] for s in sp),
                    'groups_us': {g: _med(s['groups_us'].get(g) for s in sp) for g in sp[0]['groups_us']},
                    'categories_us': {c: _med(s['categories_us'].get(c) for s in sp) for c in cats},
                    'raster_inner_us': _med(s['raster_inner_us'] for s in sp), 'meter_us': _med(s['meter_us'] for s in sp),
                    'total_p90_us': _med(s['total_p90_us'] for s in sp), 'frames': sum(s['frames'] for s in sp)}
    cls = {}
    for r in ok:
        for cn, g in (r['cv0'].get('gpu_at_e') or {}).items(): cls.setdefault(cn, []).append(g)
    gpu = {}
    for cn, gs in cls.items():
        pos = {}
        for g in gs:
            for k, v in g['position_pct'].items(): pos.setdefault(k, []).append(v)
        gpu[cn] = {'e_points': sum(g['e_points'] for g in gs), 'resolved': sum(g['resolved'] for g in gs), 'never': sum(g['never_landed'] for g in gs),
                   'idle_pct': _med(g['idle_at_e_pct'] for g in gs), 'before_flip_pct': _med(g['gpu_before_flip_at_e_pct'] for g in gs),
                   'lat_p50': _med(g['latency_us']['p50'] for g in gs), 'lat_p90': _med(g['latency_us']['p90'] for g in gs),
                   'lnd_p50': _med(g['latency_dstall_est_us']['p50'] for g in gs), 'lnd_p90': _med(g['latency_dstall_est_us']['p90'] for g in gs),
                   'slack_mean': _med(g['slack_e_to_cull_ranges_us']['mean'] for g in gs),
                   'ready_pct': _med(g['ready_at_cull_ranges_pct'] for g in gs), 'ready_dstall_pct': _med(g['ready_at_cull_ranges_dstall_pct'] for g in gs),
                   'tail_us': _med(g['tail_after_gm_post_us'] for g in gs), 'stall_us': _med(g['flip_stall_us'] for g in gs),
                   'before_gm_post_pct': _med(g['before_gm_post_pct'] for g in gs), 'order_faults': sum(g['order_faults'] for g in gs),
                   'position_pct': {k: _med(v) for k, v in sorted(pos.items(), key=lambda x: -sum(x[1]))}}
    out['gpu_at_e'] = gpu
    ne = {}
    for r in ok:
        for cn, g in (r['cv0'].get('gpu_at_e') or {}).items(): ne[cn] = ne.get(cn, 0) + g['e_points']
    tot = sum(ne.values())
    out['class_share_pct'] = {cn: round(100.0 * v / tot, 1) for cn, v in ne.items()} if tot else {}
    tl = {}
    for r in ok:
        for k, v in (r['cv0'].get('timeline_us') or {}).items(): tl.setdefault(k, []).append(v)
    out['timeline_us'] = dict(sorted(((k, _med(v)) for k, v in tl.items()), key=lambda x: x[1]))
    out['fa_groups_us'] = next((r['fa'].get('groups_us') for r in ok if (r.get('fa') or {}).get('groups_us')), None)
    out['gpu_phases_us'] = next((r['fa'].get('gpu_phases_us') for r in ok if (r.get('fa') or {}).get('gpu_phases_us')), None)
    return out


def analyse(top):
    """result.json -> {'cells': {(scene_pm): stats}, 'verdict': {...}}"""
    groups = {}
    for k, ph in top.get('phases', {}).items():
        groups.setdefault('%s_pm%d' % (ph.get('scene'), ph.get('g_slow_pm', 0)), []).append(ph)
    cells = {k: cell_stats(v) for k, v in sorted(groups.items())}
    judge = 'b30_battle_pm1910' if cells.get('b30_battle_pm1910', {}).get('split') else next((k for k, c in cells.items() if c.get('split')), None)
    v = {'judged_on': judge}
    if judge:
        c = cells[judge]; sh = c['split']['raster_share_pct']
        v['raster_share_pct'] = sh
        v['d11'] = ('raster > %d %% of the culler cost: HYBRID (V1..V4) worth pursuing' % D11_PCT if sh > D11_PCT else
                    'raster <= %d %% of the culler cost: shift the effort to the CPU-optimisation track (a) before V1' % D11_PCT)
        v['hybrid_saving_stock_us'] = _stock(c['split']['groups_us'].get('raster'))
        cpu = c.get('gpu_at_e', {}).get('cpu_bound')
        v['dstall_ready_cpu_bound_pct'] = cpu and cpu['ready_dstall_pct']
        v['gate_dstall_ready'] = None if not cpu or cpu['ready_dstall_pct'] is None else cpu['ready_dstall_pct'] >= GATE_DSTALL_READY
        bal = c.get('gpu_at_e', {}).get('balanced'); bs = c.get('class_share_pct', {}).get('balanced', 0.0)
        v['v5_balanced_share_pct'] = bs
        v['v5_balanced_before_gm_post_pct'] = bal and bal['before_gm_post_pct']
        v['gate_v5'] = bool(bal and bal['before_gm_post_pct'] is not None and bs * bal['before_gm_post_pct'] / 100.0 >= GATE_V5_BAL)
    else: v['d11'] = 'no measured phase: no verdict'
    return {'cells': cells, 'verdict': v}


def summary(top, an=None):
    an = an or analyse(top)
    L = ['CULLER V2 V0 build %s route %s (%s)' % (top.get('build'), top.get('route'), top.get('time'))]
    if top.get('error'): L.append('ERROR: %s' % top['error'])
    if top.get('aborted'): L.append('ABORTED: %s' % top['aborted'])
    L.append('costs: native us / frame (mod code runs native even at g_slow_pm 1910; owner 147c D12) and "stock" = x%.2f estimate' % STOCK)
    for k, c in an['cells'].items():
        L.append('')
        L.append('== %s: %d/%d reps ok%s' % (k, c['reps_ok'], c['reps'], ('; failed: %s' % c['reps_failed']) if c['reps_failed'] else ''))
        if not c.get('split'): continue
        s = c['split']
        L.append('  culler cost split (median of reps, %d frames): total %s us (stock ~%s), p90 %s; meter (pf_us[PQ_CULL] / 106a CULL) %s us' % (
            s['frames'], s['total_us'], _stock(s['total_us']), s['total_p90_us'], s['meter_us']))
        L.append('  RASTER SHARE %s %% (reps %s..%s): raster (bsp + scn) %s us, of which raster() %s us' % (
            s['raster_share_pct'], s['raster_share_min_pct'], s['raster_share_max_pct'], s['groups_us'].get('raster'), s['raster_inner_us']))
        L.append('  groups us: ' + ', '.join('%s %s (stock ~%s)' % (g, v, _stock(v)) for g, v in s['groups_us'].items()))
        L.append('  categories us: ' + ', '.join('%s %s' % (n, v) for n, v in sorted(s['categories_us'].items(), key=lambda x: -(x[1] or 0)) if v))
        L.append('  load classes at E: ' + ', '.join('%s %s %%' % kv for kv in c['class_share_pct'].items()))
        for cn, g in c.get('gpu_at_e', {}).items():
            L.append('  [%s] E %d, resolved %d, never %d, order faults %d | GPU idle at E %s %%, before N\'s flip %s %%, before gm_post %s %%' % (
                cn, g['e_points'], g['resolved'], g['never'], g['order_faults'], g['idle_pct'], g['before_flip_pct'], g['before_gm_post_pct']))
            L.append('     fence latency at E p50 / p90: today %s / %s us, with D-STALL (est.) %s / %s us; slack E -> cull_ranges %s us; ready '
                     'today %s %%, with D-STALL %s %%; N\'s tail after gm_post %s us, flip + stall %s us' % (
                         g['lat_p50'], g['lat_p90'], g['lnd_p50'], g['lnd_p90'], g['slack_mean'], g['ready_pct'], g['ready_dstall_pct'],
                         g['tail_us'], g['stall_us']))
            L.append('     GPU position at E: ' + ', '.join('%s %s %%' % kv for kv in list(g['position_pct'].items())[:8]))
        if c.get('timeline_us'):
            L.append('  CPU timeline (us since the previous Present, wall): ' + ', '.join('%s %s' % kv for kv in c['timeline_us'].items()))
        if c.get('gpu_phases_us'):
            L.append('  GPU phases us (106a): ' + ', '.join('%s %s' % (k, v) for k, v in c['gpu_phases_us'].items() if v))
    v = an['verdict']
    L.append('')
    L.append('D11 VERDICT (%s): %s' % (v.get('judged_on'), v.get('d11')))
    if v.get('judged_on'):
        L.append('  HYBRID saving (raster removed) ~%s us stock per frame; D-STALL readiness in CPU-bound frames %s %% (gate >= %d %%: %s); '
                 'V5 slot gate (balanced frames with GET before gm_post >= %d %% of frames): %s (balanced %s %%, of which before gm_post %s %%)' % (
                     v['hybrid_saving_stock_us'], v['dstall_ready_cpu_bound_pct'], GATE_DSTALL_READY, v['gate_dstall_ready'], GATE_V5_BAL,
                     v['gate_v5'], v['v5_balanced_share_pct'], v['v5_balanced_before_gm_post_pct']))
    L.append('restore: %s' % json.dumps(top.get('restore')))
    return '\n'.join(L) + '\n'


def rc_of(top):
    if top.get('aborted'): return 3
    if top.get('error'): return 2
    return 1 if not top['phases'] or any('error' in p for p in top['phases'].values()) else 0


class JobRig:
    """geaa_accept_job.Rig (paced console, scene loads, route playback) + hw for the decoders"""
    def __init__(self, rel, build):
        import geaa_accept_job as GA
        self._r = GA.Rig(rel, build); self.hw, self.SC, self.con = self._r.hw, self._r.SC, self._r.con

    def __getattr__(self, k): return getattr(self._r, k)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--scenes', default='b30_battle,battle1'); ap.add_argument('--route', default='pan_only')
    ap.add_argument('--slow', default='1000,1910', help='g_slow_pm values (1000 native, 1910 stock 733 MHz emulation)')
    ap.add_argument('--reps', type=int, default=3); ap.add_argument('--seconds', type=float, default=20.0); ap.add_argument('--warmup', type=float, default=8.0)
    ap.add_argument('--max-loads', type=int, default=32)
    ap.add_argument('--no-reload', dest='reload', action='store_false', help='keep the loaded scene between phases (default: scene-load before each)')
    ap.add_argument('--no-finish-route', dest='finish_route', action='store_false', help='pause right after the read instead of at the route end')
    ap.add_argument('--tag'); ap.add_argument('--analyse', metavar='RUN_DIR')
    a = ap.parse_args(argv)
    if a.analyse:
        top = json.load(open(os.path.join(a.analyse, 'result.json'))); txt = summary(top)
        open(os.path.join(a.analyse, 'summary.txt'), 'w').write(txt); print(txt, end=''); return 0
    if not a.build: ap.error('BUILD (or --analyse RUN_DIR)')
    bad = [x for x in str(a.slow).split(',') if x.strip() and not (x.strip().isdigit() and 1000 <= int(x) <= 4000)]
    if bad: ap.error('--slow: per mille values 1000..4000 (%s)' % bad)
    if not 1 <= a.reps <= 10: ap.error('--reps 1..10')
    import hw
    rel = 'mod/telemetry/culler_v0/%s_%s' % (a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))
    out_dir = os.path.join((os.environ.get('HW_DATA_DIR') or MOD), *rel.split('/')[1:]); os.makedirs(out_dir, exist_ok=True)
    import img319_job as IJ; IJ.require_scenes(hw, [x.strip() for x in a.scenes.split(',') if x.strip()], '--scenes')   # #480: a name that is no scene is refused before the lease
    tok = hw.acquire('pm', task='147b culler v0', ttl=3600); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    rc = 2
    try:
        print('ensure_build', hw.ensure_build(a.build), flush=True)
        top = run(JobRig(rel, a.build), a, log=lambda s: print(s, flush=True))
        jdump(top, os.path.join(out_dir, 'result.json'))
        an = analyse(top); jdump(an, os.path.join(out_dir, 'analysis.json'))
        txt = summary(top, an); open(os.path.join(out_dir, 'summary.txt'), 'w').write(txt); print(txt, end=''); print('out', out_dir)
        rc = rc_of(top)
    finally:
        try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
