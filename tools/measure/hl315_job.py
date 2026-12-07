#!/usr/bin/env python3
"""hl315_job.py - #315 (D-proc-108): hot-loop CPU profile of the culler and the GEAA passes on hardware (a hw-bridge job; holds the pm lease).
A telem / study build made with H720_HL=1 (src/dev/hl315.c, src/dev/prof.c's fine cave histogram, and builds/<tag>.{lines,nm} (tools/measure/hl315_lines.py) on the PC mirror.

  python3 tools/measure/hl315_job.py BUILD [--scenes b30_battle,battle1] [--route pan_only] [--warmup 8] [--max-seconds 70] [--max-loads 32] [--tag NAME] [--pte]
  python3 tools/measure/hl315_job.py --analyse telemetry/hl315/RUN        (re-print the tables from the saved dumps, no console)

Per scene (agent/hw_scenes.json: b30_battle = b30, battle1 = c40): scene-load, the stock hardware profile (slow disk), the frame-rate target 60, THEN g_slow_pm 1000: the
slow-down model is OFF for the run (its PMC0 = L2_LINES_IN is taken for the event pairs; native times, the stock-CPU estimate is x g_slow_pm 1910 / 1000), the profiler
installed (stock histogram + the fine cave histogram over the C module's text), hl_cmd 1 (arm: scope overhead, event self test), the scripted pan played, after --warmup s one
recording: profiler reset + on, hl_run 1 until HL_CAP rows or --max-seconds, both off, then the dumps. The event pair rotates every frame inside this ONE recording.
--pte: the first scene's deploy goes through pte_job's page-table check: FAIL stops the job.
Every poke is restored in a finally (hl_cmd 2 puts EvtSel0 / 1 back, profiler off + clock handler back, g_slow_pm, the hardware profile).
Output: telemetry/hl315/<tag>_<time>/{<scene>.hl.bin, <scene>.chist.bin, <scene>.hist.bin, result.json, table.txt}. Exit 0 = every scene measured, 1 = a scene failed, 2 = setup error, 3 = console down."""
import argparse, json, os, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.join(MOD, 'tools', 'aa_eval')); sys.path.insert(0, os.path.join(MOD, 'tools', 'measure'))
import hl315_lib as L
import stock_profile as SP

NEED = ('hl_cmd', 'hl_run', 'hl_state', 'hl_nf', 'hl_rs', 'hl_buf', 'hl_calw', 'hl_calv', 'hl_bad', 'hl_ovf', 'hl_lcs', 'prof_chist', 'prof_ccl', 'prof_cn', 'prof_csh',
        'prof_req', 'prof_hon', 'prof_hn', 'prof_hist', 'prof_nb', 'set_fps_sp', 'set_fps', 'g_slow_pm', 'gov_tsc_us')


def jdump(o, p):
    with open(p, 'w') as f: json.dump(o, f, indent=1, default=str)


def builds_dir(): return os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'builds')


def load_attr(build):
    """nm + line table of the build (the PC mirror's builds/); None for the line table when it is missing (function-level attribution only is refused: the ticket wants file:line)"""
    b = builds_dir()
    nm = L.parse_nm(open(os.path.join(b, build + '.nm')).read())
    lp = os.path.join(b, build + '.lines')
    if not os.path.exists(lp): raise SystemExit('builds/%s.lines is missing: python3 tools/measure/hl315_lines.py %s (WSL), copy it into the PC mirror builds/' % (build, build))
    return L.Attr(nm, L.parse_lines_tsv(open(lp).read()))


def wait_u32(rig, sym, want, timeout, poll=0.5):
    t = time.time(); v = None
    while time.time() - t < timeout:
        v = rig.u32(sym)
        if v == want: return True, v
        time.sleep(poll)
    return False, v


def cave_config(at, csh=3):
    lo, hi = at.text_range(); lo &= ~((1 << csh) - 1); n = ((hi - lo) >> csh) + 1
    return lo, n, csh


def phase(rig, a, scene, sc, pfile, out_dir, rel_dir, at, log=print):
    import profile_job as PJ
    res = {'scene': scene}
    con = SP.RigConsole(rig)
    rig.goto(scene, sc, a.max_loads); rig.upload(pfile, rig.route_data)
    try: res['hw_profile_apply'] = SP.apply(con, 'stock')
    except SP.ProfileError as e: raise rig.SC.Fail('hw_profile stock: %s' % e)
    rig.poke('set_fps_sp', '01'); rig.poke('set_fps', '01')                      # FRAME RATE target 60
    rig.poke32('g_slow_pm', 1000)                                                # the slow-down model OFF: PMC0 / PMC1 belong to the event pairs
    res['hw_profile'] = SP.stamp(con); res['slow_pm'] = rig.u32('g_slow_pm'); res['set_fps'] = rig.con.read_raw('set_fps', 1)
    lo, n, csh = cave_config(at)
    for sym, v in (('prof_ccl', lo), ('prof_cn', n), ('prof_csh', csh)): rig.poke32(sym, v)
    res['profiler'] = cfg = PJ.install(rig, a.hsh, log); res['cave_hist'] = {'lo': lo, 'n': n, 'csh': csh, 'addr': rig.u32('prof_chist')}
    if not res['cave_hist']['addr']: raise rig.SC.Fail('prof_chist not allocated')
    if rig.has('s291_state') and rig.u32('s291_state') == 1: rig.poke32('s291_cmd', 2)          # one counter programmer: #291's arm writes EvtSel1 too
    if rig.has('seam_pmc') and rig.u32('seam_pmc'): rig.poke32('seam_pmc', 0)                 # ... and SEAM's pmc mode (sem_pmframe)
    rig.poke32('hl_cmd', 1)
    ok, st = wait_u32(rig, 'hl_state', 1, 10.0)
    if not ok: raise rig.SC.Fail('hl_state %#x after hl_cmd 1 (0xE.. = no memory)' % st)
    res['calw'], res['calv'] = rig.u32('hl_calw'), rig.u32('hl_calv')
    t0 = rig.tick(); rig.play(pfile); tw = time.time()
    time.sleep(a.warmup)
    rig.poke32('prof_req', 6)
    if not PJ.wait_req(rig): raise rig.SC.Fail('prof_req 6 (reset) not serviced')
    k0 = rig.u32('prof_ticks'); rig.poke32('prof_hon', 1); rig.poke32('hl_run', 1); ts = time.time()
    done, rs = wait_u32(rig, 'hl_rs', 2, a.max_seconds)
    rig.poke32('prof_hon', 0); rig.poke32('hl_run', 0); te = time.time(); k1 = rig.u32('prof_ticks')
    nf = rig.u32('hl_nf'); res.update(nf=nf, rs=rs, seconds=round(te - ts, 2), bad=rig.u32('hl_bad'), ovf=rig.u32('hl_ovf'), hn=rig.u32('prof_hn'),
                                       ticks=(k1 - k0) & 0xFFFFFFFF, tsc_per_us=rig.u32('gov_tsc_us') or 733, gmask=rig.con.u32s('hl_gmask', len(L.HLG_NAMES)))
    res['clock_hz'] = round(res['ticks'] / max(1e-3, te - ts), 1)
    res['lcs'] = [list(rig.con.u32s('hl_lcs', 8 * (L.NREG + 1))[i * (L.NREG + 1):(i + 1) * (L.NREG + 1)]) for i in range(8)]
    rig.pause(); res['ticks_played'] = (rig.tick() - t0) if t0 is not None else None
    if nf < 100: raise rig.SC.Fail('only %d rows recorded (rs %s)' % (nf, rs))
    base = rig.u32('hl_buf'); nbytes = L.WORDS * 4
    res['dump_hl'] = rig.dump(base, nbytes, rel_dir + '/%s.hl.bin' % scene)
    res['dump_chist'] = rig.dump(res['cave_hist']['addr'], 4 * n, rel_dir + '/%s.chist.bin' % scene)
    res['dump_hist'] = rig.dump(cfg['hist'], cfg['bytes'], rel_dir + '/%s.hist.bin' % scene)
    res['nb'] = cfg['nb']
    for k in ('dump_hl', 'dump_chist', 'dump_hist'):
        if res[k].get('n_missing'): log('   WARNING %s: %s missing chunks' % (k, res[k]['n_missing']))
    return res


def load_phase(out_dir, scene, res):
    hl = open(os.path.join(out_dir, '%s.hl.bin' % scene), 'rb').read()
    ch = open(os.path.join(out_dir, '%s.chist.bin' % scene), 'rb').read()
    hist = open(os.path.join(out_dir, '%s.hist.bin' % scene), 'rb').read()
    return hl, ch, hist


def analyse_scene(scene, res, hl, ch, hist, at):
    tpu = float(res['tsc_per_us'])
    rows, sums, pf, st = L.parse_block(hl, res['nf'])
    A = L.analyse(rows, sums, pf, res['lcs'], tpu)
    sites = L.scope_sites()
    words = struct.unpack('<%dI' % (len(ch) // 4), ch)
    att = L.attribute(words, res['cave_hist']['lo'], res['cave_hist']['csh'], at)
    nb = res['nb']; hw = struct.unpack('<%dI' % (len(hist) // 4), hist)
    ex = hw[nb:nb + 5] if len(hw) >= nb + 5 else (0,) * 5
    hn = max(1, res['hn']); stock = hn - sum(ex)
    # sampling vs timers: ms of culler / GEAA code per wall second
    fsec = A['seconds'] or 1.0; frames = A['frames']
    agree = {}
    for k in ('culler', 'geaa', 'dev'):
        t_ms_s = A['class_ms'][k] * frames / fsec
        s_ms_s = att['by_class'].get(k, 0) * 1000.0 / hn
        agree[k] = {'timer_ms_per_s': t_ms_s, 's_ms_per_s': s_ms_s, 'ratio': (t_ms_s / s_ms_s) if s_ms_s else None}
    t = agree['culler']['timer_ms_per_s'] + agree['geaa']['timer_ms_per_s']; s = agree['culler']['s_ms_per_s'] + agree['geaa']['s_ms_per_s']
    agree['both'] = {'timer_ms_per_s': t, 's_ms_per_s': s, 'ratio': (t / s) if s else None}
    t2 = t + agree['dev']['timer_ms_per_s']; s2 = s + agree['dev']['s_ms_per_s']
    agree['with_dev'] = {'timer_ms_per_s': t2, 's_ms_per_s': s2, 'ratio': (t2 / s2) if s2 else None}
    n_scopes = sum(d['meas_pf'] for d in A['regions'].values())             # scope pairs actually measured per frame (the gated leaves 1 in 8; HL_DEV = the dev scopes)
    ovh_ms = n_scopes * (res.get('calw') or 0) / tpu / 1000.0
    L_ = [L.table(A, sites, scene, res.get('calw'), title=', event pairs rotate per frame (%s frames per pair)' % '/'.join(str(x) for x in pf))]
    L_.append('   timer overhead: %d cycles per scope pair (wall, %d visible in the regions) x %.0f scope pairs per frame = %.3f ms per frame, %.1f %% of the culler + GEAA time (the frame is %.1f ms long)' % (
        res.get('calw') or 0, res.get('calv') or 0, n_scopes, ovh_ms, 100 * ovh_ms / A['total_ms'] if A['total_ms'] else 0, fsec / max(1, frames) * 1000.0))
    L_.append('   gates (hl_gmask %s): tri_hidden %d of %d measured, raster %d of %d, projx %d of %d; hl_bad %d (scope open at a Present) hl_ovf %d (too deep)' % (
        res['gmask'], A['gate_measured'][0], A['gate_calls'][0], A['gate_measured'][1], A['gate_calls'][1], A['gate_measured'][2], A['gate_calls'][2], res['bad'], res['ovf']))
    L_.append('   sampling (%d samples at %.0f Hz over %.1f s): stock code %.1f %%, our cave C code %.1f %% (culler %.1f %%, GEAA %.1f %%, dev ledger %.1f %%, hl timers %.1f %%, other %.1f %%), cave asm / other %.1f %%, kernel idle %.1f %%, kernel other %.1f %%' % (
        hn, res['clock_hz'], res['seconds'], 100.0 * stock / hn, 100.0 * att['total'] / hn, 100.0 * att['by_class'].get('culler', 0) / hn, 100.0 * att['by_class'].get('geaa', 0) / hn,
        100.0 * att['by_class'].get('dev', 0) / hn, 100.0 * att['by_class'].get('hl', 0) / hn, 100.0 * att['by_class'].get('other', 0) / hn, 100.0 * max(0, ex[0] - att['total']) / hn, 100.0 * ex[2] / hn, 100.0 * (ex[3] + ex[4]) / hn))
    L_.append('   SAMPLING vs TIMERS (ms per wall second): culler timers %.1f / samples %.1f (x%s), GEAA timers %.1f / samples %.1f (x%s), both %.1f / %.1f (x%s); with the dev ledger %.1f / %.1f (x%s); the 15 %% rule (culler + GEAA): %s' % (
        agree['culler']['timer_ms_per_s'], agree['culler']['s_ms_per_s'], L.fmt(agree['culler']['ratio']), agree['geaa']['timer_ms_per_s'], agree['geaa']['s_ms_per_s'],
        L.fmt(agree['geaa']['ratio']), agree['both']['timer_ms_per_s'], agree['both']['s_ms_per_s'], L.fmt(agree['both']['ratio']),
        agree['with_dev']['timer_ms_per_s'], agree['with_dev']['s_ms_per_s'], L.fmt(agree['with_dev']['ratio']), 'MET' if agree['both']['ratio'] and abs(agree['both']['ratio'] - 1.0) <= 0.15 else 'NOT MET'))
    L_.append('   hot loops by samples (file:line run, function, share of all samples; ms per frame = share x frame time):')
    fms = (fsec / frames * 1000.0) if frames else 0
    for g in att['groups'][:14]:
        L_.append('     %-28s %-26s %5.2f %%  (~%.3f ms/frame)' % ('%s:%d-%d' % (g['file'], g['lo'], g['hi']), g['func'], 100.0 * g['n'] / hn, g['n'] / float(hn) * fms))
    L_.append('   selftest of the event codes (workload A = 1000 x {fmul, addps, paddw, misaligned load, branch}; B = 16384 line reads):')
    for q, e0, e1, a0, a1, b0, b1, status in L.selftest_table(st):
        L_.append('     pair %2d  %-22s A %7d B %7d | %-22s A %7d B %7d  %s' % (q, L.EVNAME.get(e0, hex(e0)), a0, b0, L.EVNAME.get(e1, hex(e1)), a1, b1, status))
    return '\n'.join(L_) + '\n', {'agree': agree, 'overhead_ms': ovh_ms, 'class_ms': A['class_ms'], 'total_ms': A['total_ms'], 'frames': frames, 'sampling': {
        'hn': hn, 'stock': stock, 'cave_total': ex[0], 'cave_c': att['total'], 'by_class': dict(att['by_class'])}, 'groups': att['groups'][:30],
        'regions': {d['name']: {k: v for k, v in d.items() if k not in ('frames_pair',)} for d in A['regions'].values()}}


def restore(rig, orig, log=print):
    done = {}
    for sym, v in (('hl_run', 0), ('prof_hon', 0), ('hl_cmd', 2), ('prof_req', 2)):
        try: rig.poke32(sym, v); done[sym] = v
        except Exception as e: done[sym] = 'FAILED %s' % e; log('restore %s failed: %s' % (sym, e))
    try: done['events_back'] = wait_u32(rig, 'hl_state', 0, 6.0)[0]
    except Exception as e: done['events_back'] = 'FAILED %s' % e
    try: rig.poke32('g_slow_pm', orig.get('g_slow_pm') or 1000); done['g_slow_pm'] = orig.get('g_slow_pm')
    except Exception as e: done['g_slow_pm'] = 'FAILED %s' % e
    return done


def run(rig, a, out_dir, rel_root, at, log=print):
    import geaa_accept_job as GA
    top = {'build': a.build, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'route': a.route, 'phases': {}, 'tables': {}, 'results': {}}
    GA.retry_result(rig, top)
    with open(GA.SCENES) as f_: sc_all = json.load(f_)
    rig.route_data, ticks = GA.route_hrec(sc_all['paths'], a.route.split(','), a.warmup + a.max_seconds + 6.0); top['route_ticks'] = ticks
    pfile = 'hl315_route.inp'; orig = {}
    try:
        missing = [s for s in NEED if not rig.has(s)]
        if missing: top['error'] = 'build %s has no %s (not a #315 telem build)' % (a.build, ', '.join(missing)); return top
        orig['g_slow_pm'] = rig.u32('g_slow_pm'); top['orig'] = orig
        try: orig['hw_state'] = SP.read_state(SP.RigConsole(rig))
        except SP.ProfileError as e: top['error'] = str(e); return top
        for scene in [s.strip() for s in a.scenes.split(',') if s.strip()]:
            sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(scene) or {}))
            log('==== %s' % scene)
            def one(attempt, scene=scene, sc=sc):
                res = phase(rig, a, scene, sc, pfile, out_dir, rel_root, at, log)
                hl, ch, hist = load_phase(out_dir, scene, res)
                txt, extra = analyse_scene(scene, res, hl, ch, hist, at); res['table'] = txt; res['summary'] = extra
                return res
            try:
                top['phases'][scene] = GA.run_phase(rig, scene, one, log); top['tables'][scene] = top['phases'][scene].get('table'); log(top['tables'][scene] or '')
            except rig.SC.Down: raise
            except rig.SC.Fail as e:
                top['phases'][scene] = {'error': str(e)}; log('   %s failed: %s' % (scene, e))
                try: rig.poke32('hl_run', 0); rig.poke32('prof_hon', 0); rig.pause()
                except Exception: pass
            try: rig.poke32('hl_cmd', 2)                                         # the next scene load may relaunch; the event selectors go back first either way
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
    """profile_job.JobRig (paced console, scene loads, route playback, dump, addr)"""
    def __init__(self, rel, build):
        import profile_job as PJ
        self._r = PJ.JobRig(rel, build); self.hw, self.SC, self.con = self._r.hw, self._r.SC, self._r.con

    def __getattr__(self, k): return getattr(self._r, k)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--scenes', default='b30_battle,battle1'); ap.add_argument('--route', default='pan_only')
    ap.add_argument('--warmup', type=float, default=8.0); ap.add_argument('--max-seconds', type=float, default=70.0); ap.add_argument('--hsh', type=int, default=5)
    ap.add_argument('--max-loads', type=int, default=32); ap.add_argument('--tag'); ap.add_argument('--analyse', metavar='RUN_DIR'); ap.add_argument('--pte', action='store_true')
    a = ap.parse_args(argv)
    if a.analyse:
        top = json.load(open(os.path.join(a.analyse, 'result.json'))); at = load_attr(top['build'])
        for scene, ph in top['phases'].items():
            if 'error' in ph: print('== %s FAILED %s' % (scene, ph['error'])); continue
            hl, ch, hist = load_phase(a.analyse, scene, ph)
            print(analyse_scene(scene, ph, hl, ch, hist, at)[0], end='')
        return 0
    if not a.build: ap.error('BUILD (or --analyse RUN_DIR)')
    at = load_attr(a.build)
    import hw
    rel = 'mod/telemetry/hl315/%s_%s' % (a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))
    out_dir = os.path.join((os.environ.get('HW_DATA_DIR') or MOD), *rel.split('/')[1:]); os.makedirs(out_dir, exist_ok=True)
    import img319_job as IJ; IJ.require_scenes(hw, [x.strip() for x in a.scenes.split(',') if x.strip()], '--scenes')   # #480: a name that is no scene is refused before the lease
    tok = hw.acquire('pm', task='315 hot loops', ttl=2400); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    rc = 2
    try:
        if a.pte:
            import pte_job as PTE
            man = json.load(open(os.path.join(builds_dir(), a.build + '.json')))
            if PTE.run(hw, a.build, PTE.image_end(man)): print('PTE check FAILED: not measuring'); return 2
        else: print('ensure_build', hw.ensure_build(a.build), flush=True)
        top = run(JobRig(rel, a.build), a, out_dir, rel, at, log=lambda s: print(s, flush=True))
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
