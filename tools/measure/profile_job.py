#!/usr/bin/env python3
"""profile_job.py - task 140: STOCK-CODE CPU PROFILE on hardware (a hw-bridge job; holds the pm lease). telem / study builds (task 140+).

  python3 tools/measure/profile_job.py BUILD [--scenes b30_battle,battle1] [--route pan_only] [--slow 1910] [--seconds 60] [--warmup 10]
                                      [--hsh 4] [--top 40] [--max-loads 32] [--tag NAME] [--export DIR]
  python3 tools/measure/profile_job.py --analyse telemetry/profile/RUN [--export DIR] [--top N]   (re-map a finished run, no console)

Per scene and slow-down setting (--slow: comma list of g_slow_pm per mille; 1910 = stock 733 MHz emulation, 1000 = off): scene-load NAME
(agent/hw_scenes.json, the geaa_accept scenes), g_slow_pm poked as raw little-endian bytes (Rig.poke32: 1910 -> 76070000), the profiler
installed in histogram mode (prof_hsh, the slow-down burn range telem_burn_pt..telem_frame_start from the build's map -> prof_blo /
prof_bspan, prof_req 5), the scripted pan played (geaa_accept_job.route_hrec: tools/aa_eval/examples/seam_sweep_scenes.json paths, tick
exact), after --warmup s: prof_req 6 (reset) -> prof_hon 1 -> sample to the route's end -> prof_hon 0; task 106a's measured inclusive
times (hw.fa_decode) are read while the route still plays. Then the histogram is dumped (agent 'dump', zero-filled gaps listed: the
analysis flags a histogram sum != prof_hn) and mapped to functions (tools/measure/profile_analyse.py). Every poke is restored in a finally
(prof_hon 0, prof_req 2 = the kernel's clock handler back, g_slow_pm the original value or 1000).

--slow-mode M (task 152): g_slow_mode for the whole run (1 = the pre-152 model: burn at the GPU markers / limiter only, our code meters
native; 5 = the boot default: + region points, our regions meter stock-speed time), restored in the finally; omitted = left as found.
The profiler's function shares exclude the burn (it lands in the burn range), so they are native-proportioned in either mode; per-region
stock time is the fa readout (fa_groups_us), which mode 5 slows.

Output: telemetry/profile/<tag>_<time>/<scene>_pm<N>/{hist.bin, meta.json, analysis.json, analysis.txt} + summary.txt (every ranked table).
Exit 0 = every phase profiled, 1 = a phase failed, 2 = setup / usage error, 3 = console down (power-cycle + console-up, then submit again).
Sample rate = the kernel clock (1 kHz): 50 s of route = ~50k samples (+-0.5 points at a 10 % share)."""
import argparse, json, os, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.join(MOD, 'tools', 'aa_eval')); sys.path.insert(0, os.path.join(MOD, 'tools', 'measure'))
import profile_analyse as PA
import stock_profile as SP                              # #283: the hardware profile in force goes into every phase's result

NEED = ('prof_req', 'prof_hon', 'prof_hn', 'prof_hist', 'prof_nb', 'prof_hsh', 'prof_tlo', 'prof_thi', 'prof_err', 'prof_installed', 'prof_ticks',
        'prof_blo', 'prof_bspan', 'g_slow_pm')
HX = len(PA.EXTRA)


def jdump(o, p): json.dump(o, open(p, 'w'), indent=1, default=str)


def wait_req(rig, timeout=3.0):
    """prof_req is serviced by telem_net_tick (once per Present)"""
    t = time.time()
    while time.time() - t < timeout:
        if rig.u32('prof_req') == 0: return True
        time.sleep(0.1)
    return False


def install(rig, hsh, log=print):
    """histogram mode: shift, burn range, prof_req 5 -> {'nb', 'hist', 'bytes', 'burn'}; raises rig.SC.Fail on a refusal"""
    rig.poke32('prof_hon', 0); rig.poke32('prof_hsh', hsh)
    burn = None
    if rig.has('telem_burn_pt') and rig.has('telem_frame_start'):
        lo, hi = rig.addr('telem_burn_pt'), rig.addr('telem_frame_start')
        if lo < hi: rig.poke32('prof_blo', lo); rig.poke32('prof_bspan', hi - lo); burn = [hex(lo), hex(hi)]
    rig.poke32('prof_err', 0); rig.poke32('prof_req', 5)
    if not wait_req(rig): raise rig.SC.Fail('prof_req 5 not serviced (no Presents?)')
    err, inst = rig.u32('prof_err'), rig.u32('prof_installed')
    if err or not inst: raise rig.SC.Fail('profiler install refused: prof_err %d installed %d (1 clock handler not the kernel, 2 no memory, '
                                         '3 gate type, 5 bigger than the first allocation, 6 bad shift)' % (err, inst))
    nb = rig.u32('prof_nb')
    out = {'nb': nb, 'hist': rig.u32('prof_hist'), 'bytes': 4 * (nb + HX), 'kb': round(4.0 * (nb + HX) / 1024, 1), 'burn': burn,
           'tlo': rig.u32('prof_tlo'), 'thi': rig.u32('prof_thi'), 'hsh': rig.u32('prof_hsh')}
    log('   profiler: %d buckets (%.1f KB) at %d B, burn %s' % (nb, out['kb'], 1 << out['hsh'], burn))
    return out


def fa_groups(rig):
    """task 106a's last governor window (us / frame): {group: us} + the decode, or None (not a telem fa build / layout mismatch)"""
    try:
        d = rig.hw.fa_decode(lambda sym, n: rig.con.u32s(sym, n))
        return {'groups_us': d.get('groups_us'), 'window': d.get('window'),
                'buckets_us': {k: v['mean_us'] for k, v in (d.get('buckets') or {}).items()}}
    except rig.SC.Down: raise
    except Exception as e:                         # (an fa layout change must not lose the profile)
        return {'error': str(e)[:200]}


def phase(rig, a, scene, sc, pm, pfile, route_ticks, out_dir, rel_dir, log=print):
    """one (scene, g_slow_pm) profile -> result dict (raises rig.SC.Down / Fail)"""
    res = {'scene': scene, 'g_slow_pm': pm}
    con = SP.RigConsole(rig)
    if rig.loaded_scene != scene or a.reload:
        rig.goto(scene, sc, a.max_loads); rig.loaded_scene = scene; rig.upload(pfile, rig.route_data)
    if getattr(a, 'hw_profile', None):                  # (a relaunch inside goto puts the build's defaults back: apply again, a healthy profile is left alone)
        try: res['hw_profile_apply'] = SP.apply(con, a.hw_profile)
        except SP.ProfileError as e: raise rig.SC.Fail('hw_profile %s: %s' % (a.hw_profile, e))
    rig.poke32('g_slow_pm', pm)
    res['hw_profile'] = SP.stamp(con)                   # what is live for this phase (a result claiming g_slow_pm 1910 carries it: the retired test_stock_profile (#379))
    res['profiler'] = cfg = install(rig, a.hsh, log)
    t0 = rig.tick(); rig.play(pfile); tw = time.time()
    time.sleep(a.warmup)
    rig.poke32('prof_req', 6)
    if not wait_req(rig): raise rig.SC.Fail('prof_req 6 (reset) not serviced')
    k0 = rig.u32('prof_ticks'); rig.poke32('prof_hon', 1); ts = time.time()
    stop_at = tw + route_ticks / 30.0 - 0.5
    fa_at = max(ts, stop_at - 1.5)                      # fa: the governor window just before the route ends (still playing)
    time.sleep(max(0.0, fa_at - time.time())); res['fa'] = fa_groups(rig)
    time.sleep(max(0.0, stop_at - time.time()))
    rig.poke32('prof_hon', 0); te = time.time(); k1 = rig.u32('prof_ticks')
    rig.pause(); res['ticks_played'] = (rig.tick() - t0) if t0 is not None else None
    hn = rig.u32('prof_hn')
    dump = rig.dump(cfg['hist'], cfg['bytes'], rel_dir + '/hist.bin')
    res['dump'] = dump
    meta = {'tlo': cfg['tlo'], 'thi': cfg['thi'], 'hsh': cfg['hsh'], 'nb': cfg['nb'], 'hn': hn, 'seconds': round(te - ts, 2),
            'ticks': (k1 - k0) & 0xFFFFFFFF, 'clock_hz': round(((k1 - k0) & 0xFFFFFFFF) / max(1e-3, te - ts), 1), 'build': a.build,
            'scene': scene, 'g_slow_pm': pm, 'route': a.route, 'warmup_s': a.warmup, 'burn': cfg['burn'], 'kb': cfg['kb'],
            'dump_missing': dump.get('n_missing'), 'fa_groups_us': (res['fa'] or {}).get('groups_us'), 'g_slow_mode': getattr(a, 'slow_mode', None)}
    jdump(meta, os.path.join(out_dir, 'meta.json')); res['meta'] = meta
    res['analysis_txt'] = analyse_dir(out_dir, a.export, a.top)
    log(res['analysis_txt'])
    return res


def analyse_dir(d, export=None, top=40):
    meta = json.load(open(os.path.join(d, 'meta.json'))); hist = PA.load_hist(os.path.join(d, 'hist.bin'), meta)
    funcs, secs, edges, src = PA.load_map(None, export)
    res = PA.analyse(hist, meta, funcs, secs, edges, top); res['map_source'] = src
    if meta.get('fa_groups_us'): res['fa'] = meta['fa_groups_us']
    txt = '== %s pm %s: %s s, %s ticks (%s Hz clock)%s\nfunction map: %s\n' % (meta.get('scene'), meta.get('g_slow_pm'), meta.get('seconds'), meta.get('ticks'),
          meta.get('clock_hz'), (' DUMP MISSING %s KB' % meta['dump_missing']) if meta.get('dump_missing') else '', src) + PA.table(res, top)
    jdump(res, os.path.join(d, 'analysis.json')); open(os.path.join(d, 'analysis.txt'), 'w').write(txt)
    return txt


def restore(rig, orig, log=print):
    done = {}
    for step in (('prof_hon', 0), ('prof_req', 2)):
        try: rig.poke32(*step); done[step[0]] = step[1]
        except Exception as e: done[step[0]] = 'FAILED %s' % e; log('restore %s failed: %s' % (step[0], e))
    try: done['uninstalled'] = wait_req(rig) and rig.u32('prof_installed') == 0
    except Exception as e: done['uninstalled'] = 'FAILED %s' % e
    pm = orig.get('g_slow_pm') or 1000                  # (1000 when the original was unreadable / 0)
    try: rig.poke32('g_slow_pm', pm); done['g_slow_pm'] = pm
    except Exception as e: done['g_slow_pm'] = 'FAILED %s' % e; log('restore g_slow_pm failed: %s' % e)
    if orig.get('g_slow_mode') is not None:             # task 152: only when --slow-mode changed it
        try: rig.poke32('g_slow_mode', orig['g_slow_mode']); done['g_slow_mode'] = orig['g_slow_mode']
        except Exception as e: done['g_slow_mode'] = 'FAILED %s' % e; log('restore g_slow_mode failed: %s' % e)
    return done


def run(rig, a, out_root, rel_root, log=print):
    """every scene x slow-down phase; returns the top result (restores in a finally)"""
    import geaa_accept_job as GA
    top = {'build': a.build, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'phases': {}, 'route': a.route}
    GA.retry_result(rig, top)
    sc_all = json.load(open(GA.SCENES)); paths = sc_all['paths']
    rig.route_data, ticks = GA.route_hrec(paths, a.route.split(','), a.warmup + a.seconds + 1.0); top['route_ticks'] = ticks
    pfile = 'prof_route.inp'; orig = {}; rig.loaded_scene = None
    try:
        missing = [s for s in NEED if not rig.has(s)]
        if missing: top['error'] = 'build %s has no %s (not a task-140 telem / study build)' % (a.build, ', '.join(missing)); return top
        orig['g_slow_pm'] = rig.u32('g_slow_pm'); top['orig'] = orig
        if getattr(a, 'hw_profile', None):               # #283: the disk and CPU knobs as found, put back in the finally
            try: orig['hw_state'] = SP.read_state(SP.RigConsole(rig))
            except SP.ProfileError as e: top['error'] = str(e); return top
            top['hw_profile'] = a.hw_profile
        if getattr(a, 'slow_mode', None) is not None:     # task 152: old (1) vs new (5) stock-CPU emulation
            if not rig.has('g_slow_mode'): top['error'] = 'build %s has no g_slow_mode' % a.build; return top
            orig['g_slow_mode'] = rig.u32('g_slow_mode'); rig.poke32('g_slow_mode', a.slow_mode); top['slow_mode'] = a.slow_mode
        for scene in [s.strip() for s in a.scenes.split(',') if s.strip()]:
            sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(scene) or {}))
            for pm in [int(x) for x in str(a.slow).split(',') if x.strip()]:
                key = '%s_pm%d' % (scene, pm); log('==== %s (g_slow_pm %d)' % (scene, pm))
                d = os.path.join(out_root, key); os.makedirs(d, exist_ok=True)
                try: top['phases'][key] = GA.run_phase(rig, key, lambda attempt: phase(rig, a, scene, sc, pm, pfile, ticks, d, rel_root + '/' + key, log), log)
                except rig.SC.Down: raise
                except rig.SC.Fail as e:
                    top['phases'][key] = {'error': str(e)}; log('   %s failed: %s' % (key, e))
                    try: rig.poke32('prof_hon', 0); rig.pause()
                    except Exception: pass
    except rig.SC.Down as e:
        top['aborted'] = 'console down: %s' % e; log(top['aborted'])
    except rig.SC.Fail as e:
        top['error'] = str(e); log('setup failed: %s' % e)
    finally:
        top['restore'] = restore(rig, orig, log) if orig else {}
        if orig.get('hw_state'):
            try: top['restore']['hw_profile'] = SP.restore(SP.RigConsole(rig), orig['hw_state'])
            except Exception as e: top['restore']['hw_profile'] = 'FAILED %s' % e; log('restore hw_profile failed: %s' % e)
    return top


def summary(top):
    L = ['STOCK CPU PROFILE build %s route %s' % (top.get('build'), top.get('route'))]
    if top.get('error'): L.append('ERROR: %s' % top['error'])
    if top.get('aborted'): L.append('ABORTED: %s' % top['aborted'])
    for k, ph in top.get('phases', {}).items():
        L.append(ph.get('analysis_txt') or '== %s: FAILED %s\n' % (k, ph.get('error')))
    L.append('restore: %s' % json.dumps(top.get('restore')))
    return '\n'.join(L) + '\n'


def rc_of(top):
    if top.get('aborted'): return 3
    if top.get('error'): return 2
    return 1 if not top['phases'] or any('error' in p for p in top['phases'].values()) else 0


class JobRig:
    """geaa_accept_job.Rig (paced console, scene loads, route playback) + the two calls this job adds"""
    def __init__(self, rel, build):
        import geaa_accept_job as GA
        self._r = GA.Rig(rel, build); self.hw, self.SC, self.con = self._r.hw, self._r.SC, self._r.con
        self.rel = rel

    def __getattr__(self, k): return getattr(self._r, k)

    def addr(self, sym): return self.con.addr(sym)

    def dump(self, addr, n, rel_out):
        r = self.con._call(self.hw.agent, 'dump', 300, addr=hex(addr), len=hex(n), out=rel_out, timeout=250)
        return {'bytes': r.get('bytes'), 'n_missing': r.get('n_missing'), 'missing': r.get('missing'), 'seconds': r.get('seconds')}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--scenes', default='b30_battle,battle1'); ap.add_argument('--route', default='pan_only')
    ap.add_argument('--slow', default='1910', help='g_slow_pm values, comma list (1910 = stock 733 MHz, 1000 = off)')
    ap.add_argument('--slow-mode', type=int, choices=range(8), help='g_slow_mode for the run (task 152: 1 = old model, 5 = region points); default: as found')
    ap.add_argument('--hw-profile', choices=sorted(SP.PROFILES), help='#283: run as a stock Xbox (stock = slow disk + g_slow_pm 1910) or as the owner console; both knobs are put back at the end')
    ap.add_argument('--seconds', type=float, default=60.0, help='sampled seconds per phase'); ap.add_argument('--warmup', type=float, default=10.0)
    ap.add_argument('--hsh', type=int, default=4, help='bucket = 1 << hsh bytes (4: 453 KB, 5: 227 KB)'); ap.add_argument('--top', type=int, default=40)
    ap.add_argument('--max-loads', type=int, default=32); ap.add_argument('--no-reload', dest='reload', action='store_false', help='keep the loaded scene between slow-down phases (default: scene-load before every phase, as geaa_accept)')
    ap.add_argument('--tag'); ap.add_argument('--export'); ap.add_argument('--analyse', metavar='RUN_DIR')
    a = ap.parse_args(argv)
    if a.analyse:
        for k in sorted(os.listdir(a.analyse)):
            if os.path.exists(os.path.join(a.analyse, k, 'meta.json')): print(analyse_dir(os.path.join(a.analyse, k), a.export, a.top), end='')
        return 0
    if not a.build: ap.error('BUILD (or --analyse RUN_DIR)')
    if not 2 <= a.hsh <= 12: ap.error('--hsh 2..12')
    bad = [x for x in str(a.slow).split(',') if x.strip() and not (x.strip().isdigit() and 1000 <= int(x) <= 4000)]
    if bad: ap.error('--slow: per mille values 1000..4000 (%s)' % bad)
    if a.hw_profile and any(int(x) != SP.PROFILES[a.hw_profile]['g_slow_pm'] for x in str(a.slow).split(',') if x.strip()):
        ap.error('--hw-profile %s sets g_slow_pm %d: --slow must be that value only' % (a.hw_profile, SP.PROFILES[a.hw_profile]['g_slow_pm']))
    import hw
    rel = 'mod/telemetry/profile/%s_%s' % (a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))
    out_dir = os.path.join((os.environ.get('HW_DATA_DIR') or MOD), *rel.split('/')[1:]); os.makedirs(out_dir, exist_ok=True)
    tok = hw.acquire('pm', task='140 profile', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    rc = 2
    try:
        print('ensure_build', hw.ensure_build(a.build), flush=True)
        top = run(JobRig(rel, a.build), a, out_dir, rel, log=lambda s: print(s, flush=True))
        jdump(top, os.path.join(out_dir, 'result.json'))
        txt = summary(top); open(os.path.join(out_dir, 'summary.txt'), 'w').write(txt); print(txt, end=''); print('out', out_dir)
        rc = rc_of(top)
    finally:
        try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
