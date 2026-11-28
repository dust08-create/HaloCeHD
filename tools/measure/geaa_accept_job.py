#!/usr/bin/env python3
"""geaa_accept_job.py - task 105: the GEAA (SEAM) HARDWARE ACCEPTANCE test that must pass before any playtest build goes to the owner, plus the
forced-path A/B of S-CPU vs S-HYB (the numbers to recalibrate seam_hyb.c's path-choice model). A hw-bridge job: it holds the pm lease.

  python3 tools/measure/geaa_accept_job.py BUILD [--scenes b30_battle,battle1] [--route pan_only] [--seconds 75] [--phases a,b,c,d,c_slow,d_slow,a_slow]
                                         [--thresholds tools/measure/geaa_accept_thresholds.json] [--max-loads 32] [--shots] [--tag NAME] [--slow-mode M]
  python3 tools/measure/geaa_accept_job.py --evaluate telemetry/geaa_accept/RUN/result.json [--thresholds FILE]   (re-score, no console)

Acceptance scenes (PM 11-15): b30_battle (the owner's 11-15 save mid-fight on the b30 beach landing, normal: CPU ~99 % at 733 MHz emulation, the
key stress case) and battle1 (c40 battle). Neither has a recorded route: the route is a SCRIPTED camera pan (the sweep's pan_only path of
tools/aa_eval/examples/seam_sweep_scenes.json: turn right 5 s, back 5 s, repeated to --seconds; the player stands, deathless), played tick-exact
by the console (HREC, port 0). --route takes other paths of that file (turn_strafe, walk_turn; comma = in turn). Per scene and phase, from the
SAME saved scene core (scene-load NAME, agent/hw_scenes.json; paused load):
  a       ADAPTIVE QUALITY off (set_popts 0), path auto (seam_hyb 0)          b       AQ on (set_popts 1), auto
  c       AQ off, forced S-CPU (seam_hyb 1)                                    d       AQ off, forced S-HYB (seam_hyb 2)
  c_slow / d_slow / a_slow   c / d / a at stock-CPU emulation (g_slow_pm 1910 = 733 MHz)
The first warmup_s of the route are the warm-up; then `seam cmd mode=reset` and the counters are read once (batched peeks, not `seam status`:
BUG-040 locks follow heavy command traffic) and again at the route's end -> per-frame rates. Every poke the job changes (set_popts, g_slow_pm,
seam_hyb, g_gov_en, seam_sbud, seam_dbg, the AA menu / g_seam_force) is restored in a finally, also on a failure. Loads per launch are capped
(--max-loads, default 32 after the task-079 BUG-040 fixes): phases restore in place until the limit.

Output: telemetry/geaa_accept/<tag>_<time>/result.json ({scenes: {NAME: phases (raw before / after blocks + metrics), checks, the A/B table}}) +
summary.txt. PASS = every scene passes.
Exit 0 PASS, 1 FAIL (a fail-severity check), 2 setup / usage error, 3 console down (power-cycle + console-up, then submit again).
Thresholds: tools/measure/geaa_accept_thresholds.json. The metric / check / A-B code is pure (tests/test_geaa_accept.py runs it on fixtures)."""
import argparse, json, os, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.join(MOD, 'tools', 'aa_eval'))
THRESH = os.path.join(MOD, 'tools', 'measure', 'geaa_accept_thresholds.json')
SCENES = os.path.join(MOD, 'tools', 'aa_eval', 'examples', 'seam_sweep_scenes.json')

PHASES = {   # id: (ADAPTIVE QUALITY, seam_hyb, g_slow_pm, label)
    'a': (0, 0, 1000, 'AQ off, auto path'), 'b': (1, 0, 1000, 'AQ on, auto path'),
    'c': (0, 1, 1000, 'forced S-CPU'), 'd': (0, 2, 1000, 'forced S-HYB'),
    'c_slow': (0, 1, 1910, 'forced S-CPU, stock-CPU emulation'), 'd_slow': (0, 2, 1910, 'forced S-HYB, stock-CPU emulation'),
    'a_slow': (0, 0, 1910, 'AQ off, auto path, stock-CPU emulation')}
DEFAULT_PHASES = 'a,b,c,d,c_slow,d_slow,a_slow'
# counter blocks read in one batched window set per snapshot (symbol, word count or None = from hw's name table)
OPTIONAL_U32 = ('gov_seam_path', 'gov_seam_hyw', 'gov_seam_hyf', 'gov_sb_left', 'gov_sb_steps', 'gov_last_cpu', 'gov_last_gpu', 'gov_last_target',
                'gov_tsc_us', 'gown_chk', 'seam_ctr', 'pbj_segbad',
                'semh_mine', 'semh_rneed', 'semh_rfr', 'semh_rfree', 'sem_fsum', 'sem_buildus', 'semh_brate', 'cv0_on', 'hyb_on', 'hyb_used', 'gov_occ_path', 'g_occ_on', 'gocc_stage', 'gocc_timeout_n')
# Optional telemetry blocks (listed in summary 'counter_gaps' when absent).
NEW_BLOCKS = {'seam_rbk': '102 the hook rest by cause', 'dev_overhead': '103 dev-flavour overhead',
              'seam_hmax': '134 the max-hook frame attribution', 'skt': '114k skinned per-path timing', 'wait': '185 GPU wait / compute timing',
              'culler': '185 culler CPU / wait interference'}


# ======================================================================================================== pure part (no console)
def jload(p):
    with open(p) as f: return json.load(f)


def jdump(o, p, **k):
    with open(p, 'w') as f: json.dump(o, f, **k)


def delta(a, b, k):
    """cumulative u32 counter a -> b (wraps)"""
    if a is None or b is None or a.get(k) is None or b.get(k) is None: return None
    return (b[k] - a[k]) & 0xFFFFFFFF


def per(x, n, nd=4):
    return round(float(x) / n, nd) if x is not None and n else None


def phase_metrics(pid, before, after, decode):
    """one phase's metrics from the raw before / after snapshots (dicts of name -> {field: u32} blocks + 'pong' / 't' / 'ticks').
    decode: budget(words, mhz), contrast(words, ctr), hybrid(words), hook_max(words) (hw.py's decoders)."""
    B, A = before, after
    cpu_b, cpu_a = B['cpu'], A['cpu']
    fr = delta(cpu_b, cpu_a, 'frames') or 0
    secs = max(1e-3, A['t'] - B['t'])
    pres = ((A.get('pong') or {}).get('presents') or 0) - ((B.get('pong') or {}).get('presents') or 0)
    rst_b, rst_a = B['rst'], A['rst']; hb, ha = B.get('hyc'), A.get('hyc')
    d = lambda blk, k: delta(B.get(blk), A.get(blk), k)
    n = delta(cpu_b, cpu_a, 'n') or 0
    hook_sum, gat, sel = delta(cpu_b, cpu_a, 'hook'), delta(cpu_b, cpu_a, 'gather'), delta(cpu_b, cpu_a, 'select')
    m = {'phase': pid, 'seconds': round(secs, 1), 'frames': fr, 'presents': pres, 'fps': round(pres / secs, 2) if pres > 0 else None,
         'ticks': (A['ticks'] - B['ticks']) if A.get('ticks') is not None and B.get('ticks') is not None else None}
    m['cpu_us'] = {'hook_mean': per(hook_sum, fr, 1), 'gather_mean': per(gat, n, 1), 'select_mean': per(sel, n, 1),
                   'hook_max': cpu_a['hook_max'], 'gather_max': cpu_a['gather_max'], 'select_max': cpu_a['select_max'], 'rest_max': cpu_a['rest_max']}
    wb, wa = B.get('wait'), A.get('wait')
    if wa and wb and wa.get('version') == wb.get('version') == 1 and delta(wb, wa, 'frames') == fr and fr:
        wait_sum = delta(wb, wa, 'wait_sum')
        m['cpu_us'].update(hook_wait_mean=per(wait_sum, fr, 1), hook_compute_mean=per(max(0, hook_sum - wait_sum), fr, 1),
                           hook_compute_max=wa['compute_max'], hook_max_wait=wa['peak_wait'],
                           hook_max_compute=max(0, cpu_a['hook_max'] - wa['peak_wait']), hook_compute_max_wait=wa['compute_peak_wait'])
        cb, ca = B.get('culler'), A.get('culler')
        if cb and ca and cb.get('version') == ca.get('version') == 1 and delta(cb, ca, 'hooks') == fr:
            cf = delta(cb, ca, 'frames')
            inside = delta(cb, ca, 'hook_cpu_sum')
            m['culler_us'] = {'cpu_mean': per(delta(cb, ca, 'cpu_sum'), cf, 1), 'wait_mean': per(delta(cb, ca, 'wait_sum'), cf, 1),
                              'inside_cpu_mean': per(inside, fr, 1), 'inside_wait_mean': per(delta(cb, ca, 'hook_wait_sum'), fr, 1)}
            m['cpu_us'].update(hook_geaa_compute_mean=per(max(0, hook_sum - wait_sum - inside), fr, 1), hook_geaa_compute_max=ca['compute_max'])
    if m['cpu_us']['hook_mean'] is not None and n:
        m['cpu_us']['rest_mean'] = round(max(0.0, m['cpu_us']['hook_mean'] - (per(gat, fr, 1) or 0) - (per(sel, fr, 1) or 0)), 1)
    ring = A.get('ring')
    if ring and B.get('fcn') and A.get('fcn'):
        cpu_r = ring_entries(ring, B['fcn'][0], A['fcn'][0], 0); gpu_r = ring_entries(ring, B['fcn'][1], A['fcn'][1], 256)
        m['ring'] = {'cpu': stats(cpu_r), 'gpu': stats(gpu_r)}
    # pool / stream / builds (seam_rst; cleared by the reset at `before`: maxima are the phase's own)
    m['pool'] = {'evict': d('rst', 'evict'), 'refused': d('rst', 'pfull'), 'rebuilt': d('rst', 'rbld'), 'stream_hit': d('rst', 'shit'), 'stream_miss': d('rst', 'smiss'),
                 'stream_wait': d('rst', 'swait'), 'stream_kb': (d('rst', 'sbytes') or 0) >> 10, 'parts_new': d('rst', 'pnew'), 'build_wait': d('rst', 'bwait'),
                 'used_kb': rst_a['used'] >> 10, 'peak_kb': rst_a['peak'] >> 10, 'cap_kb': rst_a['pcap'] >> 10,
                 'stream_latency_frames_max': rst_a.get('alatf'), 'stream_latency_us_max': rst_a.get('alatus'), 'build_wait_frames_max': rst_a.get('bwmax'),
                 'frame_work_us_max': rst_a.get('fus'), 'build_us_max': rst_a.get('busmax')}
    m['pool']['evict_per_frame'] = per(m['pool']['evict'], fr); m['pool']['refused_per_frame'] = per(m['pool']['refused'], fr)
    cand = sum(d('rst', k) or 0 for k in ('test', 'lods', 'hskip'))
    m['rigid'] = {'candidate_edges_per_frame': per(cand, fr, 1), 'lines_per_frame': per(d('rst', 'draw'), fr, 1),
                  'select_us_per_frame': per(d('rst', 'ussel'), fr, 1), 'draw_us_per_frame': per(d('rst', 'usdraw'), fr, 1)}
    m['lines_per_frame'] = per(d('st', 'lines_sum'), d('st', 'runs'), 1)
    m['skin_lines_per_frame'] = per(d('kst', 'draw'), fr, 1) if B.get('kst') else None
    # Old fixtures already distinguish CPU selections (kst.parts) from submitted HYB records (hyc.k_records).
    # Whole-record time kst.us combines both; RK_SKIN/ussel/usdraw contains ONLY S-CPU.
    m['skinned'] = {'cpu_records_per_frame': per(d('kst', 'parts'), fr, 2),
                    'hyb_records_per_frame': per(d('hyc', 'k_records'), fr, 2),
                    'combined_us_per_frame': per(d('kst', 'us'), fr, 1),
                    'cpu_select_draw_us_per_frame': per(sum(d('kst', k) or 0 for k in ('ussel', 'usdraw')), fr, 1),
                    'built': d('hyc', 'k_conv'), 'format_refusals': d('hyc', 'k_refused'),
                    'left_cpu_last_frame': (A.get('hyc') or {}).get('k_left')}
    if A.get('skt') and B.get('skt') and A['skt']['version'] == B['skt']['version'] == 1:
        skt = A['skt']; skd = lambda k: d('skt', k)
        fields = ('cpu_records', 'hyb_records', 'cpu_us', 'hyb_us')
        m['skinned']['timing'] = {
            'mean': {k: per(skd('sum_' + k), skd('frames'), 2) for k in fields},
            'steady_frames': skd('steady_frames'),
            'steady_mean': {k: per(skd('steady_' + k), skd('steady_frames'), 2) for k in fields},
            'last_frame': {k: skt['last_' + k] for k in fields},
            'max_hook_frame': {k.removeprefix('peak_'): v for k, v in skt.items() if k.startswith('peak_')}}
    # S-HYB (seam_hyc: cumulative, not cleared by the reset)
    if ha is not None and hb is not None:
        hy = decode['hybrid']([ha[k] for k in ha['_order']])
        hyd = lambda k: delta(hb, ha, k)
        m['hybrid'] = {'path_end': hy['path'], 'pending_end': hy['pending'], 'switches': hyd('switches'), 'frames_with_hybrid': hyd('frames'),
                       'hyb_frac': per(hyd('frames'), fr, 3), 'conv': hyd('conv'), 'conv_fail': hyd('conv_fail'), 'conv_refused': hyd('conv_refused'),
                       'conv_wait': hyd('conv_wait'), 'evict': hyd('evict'), 'nodes_per_frame': per(hyd('nodes'), fr, 1), 'edges_per_frame': per(hyd('edges'), fr, 1),
                       'draws_per_frame': per(hyd('draws'), fr, 1), 'memory': hy['memory'], 'model': hy['model']}
        m['hybrid']['conv_fail_per_frame'] = per(m['hybrid']['conv_fail'], fr)
        m['hybrid']['switches_per_min'] = round(m['hybrid']['switches'] * 60.0 / secs, 2) if m['hybrid']['switches'] is not None else None
        m['pool']['evict_total_per_frame'] = per((m['pool']['evict'] or 0) + (m['hybrid']['evict'] or 0), fr)
    else:
        m['hybrid'] = None; m['pool']['evict_total_per_frame'] = m['pool']['evict_per_frame']
    if A.get('sbs') is not None:
        mhz = (A.get('u32') or {}).get('gov_tsc_us') or 733
        bd = decode['budget']([A['sbs'][k] for k in A['sbs']['_order']], mhz)
        och, obj = d('sbs', 'och'), d('sbs', 'obj')
        m['budget'] = {'level_end': bd['level'], 'level_max': bd['level_max'], 'target_us': bd['target_us'], 'mode': bd['mode'], 'frame_us_fast_avg': bd['frame_us']['fast_avg'],
                       'work_cpu_fast_us': bd['work_us']['cpu_fast'], 'work_gpu_fast_us': bd['work_us']['gpu_fast'],
                       'frames': d('sbs', 'frames'), 'frames_below_target': d('sbs', 'latef'), 'frames_shedding': d('sbs', 'shedf'),
                       'state_changes': och, 'objects_evaluated': obj, 'changes_per_object_s': round(och * 30.0 / obj, 3) if obj else None,
                       'why_now': bd['why_now'], 'governor_level': bd['lever']['governor_level']}
        fb = m['budget']['frames']
        m['budget']['late_frac'] = per(m['budget']['frames_below_target'], fb, 3); m['budget']['shed_frac'] = per(m['budget']['frames_shedding'], fb, 3)
        m['budget']['pinned_at_max'] = bool(bd['level_max'] and bd['level'] >= bd['level_max'])
    else: m['budget'] = None
    if A.get('cst') is not None:
        ct = decode['contrast']([A['cst'][k] for k in A['cst']['_order']], (A.get('u32') or {}).get('seam_ctr') or 0)
        m['contrast'] = {'service': ct['service'], 'weighting': ct['weighting'], 'reads': ct['reads'], 'records_weighted': ct['records_weighted'],
                         'records_penalised': ct['records_penalised'], 'pen_changes': ct['pen_changes']}
    else: m['contrast'] = None
    sp = A.get('spans') or {}
    m['gpu_us'] = {k: (sp[k]['mean'] if sp.get(k) else None) for k in ('chain', 'lines', 'rigid', 'state')}
    u = A.get('u32') or {}
    if 'hyb_on' in u:
        m['culler_path'] = {'hyb_on': u['hyb_on'], 'hyb_used_last': u.get('hyb_used'), 'gov_occ_path': u.get('gov_occ_path'),
                            'enabled': bool(u.get('g_occ_on', 0) & 255), 'gocc_stage': u.get('gocc_stage'), 'gocc_timeouts': u.get('gocc_timeout_n')}
    m['frame'] = {'gov_cpu_us': u.get('gov_last_cpu'), 'gov_gpu_us': u.get('gov_last_gpu'), 'gov_target_us': u.get('gov_last_target'),
                  'gov_path': ('hybrid' if u.get('gov_seam_path') else 'cpu') if u.get('gov_seam_path') is not None else None}
    m['gown_chk'] = u.get('gown_chk'); m['gown_violations'] = A.get('gown_violations')
    if A.get('seam_rbk') is not None and B.get('seam_rbk') is not None:   # task 102: rest by cause (sum, max pairs after a frame count)
        rb_a, rb_b, names = A['seam_rbk']['v'], B['seam_rbk']['v'], A['seam_rbk']['names']
        nf = (rb_a[0] - rb_b[0]) & 0xFFFFFFFF
        m['rest_by_cause'] = {nm: {'mean': per((rb_a[1 + 2 * i] - rb_b[1 + 2 * i]) & 0xFFFFFFFF, nf, 1), 'max': rb_a[2 + 2 * i]} for i, nm in enumerate(names)}
    if A.get('seam_hmax') is not None:
        m['hook_max_frame'] = decode['hook_max'](A['seam_hmax'])
        if m['hook_max_frame'] and 'error' not in m['hook_max_frame']:
            m['hook_max_frame']['before_snapshot'] = m['hook_max_frame']['frame_since_reset'] <= cpu_b['frames']
            if 'hook_compute_mean' in m['cpu_us']:
                peak = m['hook_max_frame']
                peak['wait_us'] = wa['peak_wait']; peak['compute_us'] = max(0, peak['hook_us'] - wa['peak_wait'])
                peak['wait_buckets_us'] = {
                    k.removeprefix('peak_'): v for k, v in wa.items() if k.startswith('peak_') and k != 'peak_wait'}
                if m.get('culler_us'):
                    peak['culler_cpu_us'] = ca['peak_hook_cpu']; peak['culler_wait_us'] = ca['peak_hook_wait']
    for k in NEW_BLOCKS:
        if k not in ('seam_rbk', 'seam_hmax', 'skt', 'wait', 'culler') and A.get(k) is not None: m[k] = A[k]
    return m


def ring_entries(words16, n_before, n_after, off=0):
    k = min((n_after - n_before) & 0xFFFFFFFF, 256)
    return [words16[off + ((n_after - k + j) & 255)] for j in range(k)]


def stats(v):
    if not v: return None
    s = sorted(v); return {'n': len(s), 'mean': round(sum(s) / float(len(s)), 1), 'p95': s[min(len(s) - 1, int(0.95 * len(s)))], 'max': s[-1]}


def applies(spec, pid):
    ph = spec.get('phases', '*')
    return ph == '*' or pid in [p.strip() for p in ph.split(',')]


def evaluate(res, th):
    """-> list of checks {name, phase, ok (True / False / None = not measurable), severity, value, limit, why}"""
    C = th['checks']; out = []; P = res['phases']
    if res.get('error'):
        out.append({'name': 'scene_ran', 'phase': '', 'ok': False, 'severity': 'fail', 'value': res['error'], 'limit': None, 'why': 'scene setup failed'})
    def add(name, pid, ok, value, limit, why='', severity=None):
        out.append({'name': name, 'phase': pid, 'ok': ok, 'severity': severity or C.get(name, {}).get('severity', 'fail'), 'value': value, 'limit': limit, 'why': why})
    for pid, ph in P.items():
        m = ph.get('metrics')
        if not m:
            if ph.get('error'): out.append({'name': 'phase_ran', 'phase': pid, 'ok': False, 'severity': 'fail', 'value': ph['error'][:200], 'limit': None, 'why': 'the phase did not complete'})
            continue
        hy = m.get('hybrid') or {}; pool = m['pool']; bd = m.get('budget')
        for name, val, key in (('conv_fail_per_frame', hy.get('conv_fail_per_frame'), 'max'), ('pool_refused_per_frame', pool.get('refused_per_frame'), 'max'),
                               ('evict_per_frame', pool.get('evict_total_per_frame'), 'max'), ('hook_max_us', m['cpu_us']['hook_max'], 'max')):
            if name in C and applies(C[name], pid):
                add(name, pid, None if val is None else val <= C[name][key], val, C[name][key])
        cu = m['cpu_us']                                                 # task 121: spikes (max - mean, must pass) apart from the steady model-path cost (task 114)
        pm = ph.get('g_slow_pm') or 1000                                 # task 152: with region points (g_slow_mode bit 2) a slow phase's hook us are
        kn = 1000.0 / pm if pm > 1000 and (res.get('slow_mode') or 0) & 4 else 1.0   # stock-speed: the thresholds stay NATIVE us (x 1000 / pm)
        nat = lambda v: None if v is None else round(v * kn, 1)
        sfx = (' (native-equivalent: stock %s us x 1000 / %d)' % ('%s', pm)) if kn != 1.0 else ''
        has_wait = 'hook_compute_mean' in cu
        if 'hook_spike_us' in C and applies(C['hook_spike_us'], pid):
            sp = round(cu['hook_max'] - cu['hook_mean'], 1) if cu.get('hook_max') is not None and cu.get('hook_mean') is not None else None
            add('hook_spike_us', pid, None if sp is None else nat(sp) <= C['hook_spike_us']['max'], nat(sp), C['hook_spike_us']['max'],
                'hook max - hook mean (us); includes GPU waits' + (sfx % sp if sfx else ''), severity='info' if has_wait else 'fail')
        compute_spec = C.get('hook_compute_spike_us', C.get('hook_spike_us'))
        if has_wait and compute_spec and applies(compute_spec, pid):
            sp = round(cu.get('hook_geaa_compute_max', cu['hook_compute_max']) - cu.get('hook_geaa_compute_mean', cu['hook_compute_mean']), 1)
            limit = C.get('hook_spike_us', compute_spec)['max']
            add('hook_compute_spike_us', pid, nat(sp) <= limit, nat(sp), limit,
                'max(compute) - mean(compute), GPU waits and measured in-hook culler CPU excluded' + (sfx % sp if sfx else ''), severity='fail')
        if 'hook_model_path_us' in C and applies(C['hook_model_path_us'], pid):
            v = cu.get('hook_geaa_compute_mean', cu.get('hook_compute_mean', cu.get('hook_mean'))); tk = C['hook_model_path_us'].get('task')
            add('hook_model_path_us', pid, None if v is None else nat(v) <= C['hook_model_path_us']['max'], nat(v), C['hook_model_path_us']['max'],
                'hook %s mean (us): the model-path cost%s' % ('compute' if has_wait else 'total', (', task %s' % tk) if tk else '') + (sfx % v if sfx else ''))
        if 'new_part_wait_frames_max' in C and applies(C['new_part_wait_frames_max'], pid):
            v = [x for x in (pool.get('build_wait_frames_max'), pool.get('stream_latency_frames_max')) if x is not None]
            add('new_part_wait_frames_max', pid, (max(v) <= C['new_part_wait_frames_max']['max']) if v else None, max(v) if v else None, C['new_part_wait_frames_max']['max'],
                'max(build wait frames, stream latency frames)')
        if 'shed_changes_per_object_s' in C and applies(C['shed_changes_per_object_s'], pid) and bd:
            v = bd.get('changes_per_object_s'); add('shed_changes_per_object_s', pid, None if v is None else v <= C['shed_changes_per_object_s']['max'], v, C['shed_changes_per_object_s']['max'])
        if 'shed_pinned_without_gain' in C and applies(C['shed_pinned_without_gain'], pid) and bd:
            base = (P.get('a') or {}).get('metrics') or {}; bb = base.get('budget') or {}
            gain = (bb.get('frame_us_fast_avg') - bd['frame_us_fast_avg']) if bb.get('frame_us_fast_avg') is not None and bd.get('frame_us_fast_avg') is not None else None
            late = (bd.get('late_frac') or 0) > 0.2
            if not bd['pinned_at_max'] or not late: ok = True
            else: ok = None if gain is None else gain >= C['shed_pinned_without_gain']['min_gain_us']
            add('shed_pinned_without_gain', pid, ok, {'level': bd['level_end'], 'level_max': bd['level_max'], 'late_frac': bd.get('late_frac'), 'gain_us_vs_a': gain},
                C['shed_pinned_without_gain']['min_gain_us'], 'pinned at max while late needs a measured frame-time gain vs phase a')
        if 'path_switches_per_min' in C and applies(C['path_switches_per_min'], pid) and hy:
            v = hy.get('switches_per_min'); add('path_switches_per_min', pid, None if v is None else v <= C['path_switches_per_min']['max'], v, C['path_switches_per_min']['max'])
        if 'contrast_penalised_min' in C and applies(C['contrast_penalised_min'], pid):
            sc = C['contrast_penalised_min'].get('scenes'); dec = (th.get('scene_contrast') or {}).get(res.get('scene'))
            if (not sc or res.get('scene') in sc) and dec != 'high':            # (task 121: a scene declared high contrast never needs a penalty)
                ct = m.get('contrast'); v = ct.get('records_penalised') if ct else None
                add('contrast_penalised_min', pid, None if v is None else v >= C['contrast_penalised_min']['min'], v, C['contrast_penalised_min']['min'])
        if 'gown_check_clean' in C and applies(C['gown_check_clean'], pid) and m.get('gown_chk'):
            v = m.get('gown_violations'); add('gown_check_clean', pid, None if v is None else not v, v, 'no violations', 'CHECK on (gown_chk %d)' % m['gown_chk'])
        if 'forced_path_taken' in C and applies(C['forced_path_taken'], pid) and hy:
            want = PHASES.get(pid, (0, 0))[1]; f = hy.get('hyb_frac') or 0.0
            ok = (f >= C['forced_path_taken']['min_hyb_frac']) if want == 2 else (f == 0.0) if want == 1 else True
            add('forced_path_taken', pid, ok, f, C['forced_path_taken']['min_hyb_frac'] if want == 2 else 0.0, 'fraction of frames drawn with S-HYB parts')
        if 'seam_drew' in C and applies(C['seam_drew'], pid):
            ok = m['frames'] >= C['seam_drew']['min_frames'] and (m.get('lines_per_frame') or 0) > 0
            add('seam_drew', pid, ok, {'frames': m['frames'], 'lines_per_frame': m.get('lines_per_frame')}, C['seam_drew']['min_frames'])
    ab = res.get('ab') or {}
    if 'stock_auto_picks_hyb' in C and 'a_slow' in P and (P['a_slow'].get('metrics') or {}).get('hybrid'):
        st = ab.get('stock') or {}; gain = st.get('frame_gain_us')
        end = P['a_slow']['metrics']['hybrid']['path_end']
        ok = None if gain is None else (end == 'hybrid') if gain > 0 else True
        add('stock_auto_picks_hyb', 'a_slow', ok, {'path_end': end, 'measured_frame_gain_us': gain}, 'S-HYB when it measured a gain')
    if 'model_gain_error_us' in C:
        for pid, key in (('a', 'native'), ('a_slow', 'stock')):
            hy = ((P.get(pid) or {}).get('metrics') or {}).get('hybrid')
            g = (ab.get(key) or {}).get('frame_gain_us')
            if not hy or g is None: continue
            mg = hy['model']['gain_us']; go = g if hy.get('path_end') != 'hybrid' else -g   # (task 121: the measured gain of the OTHER path than the one it ended on)
            err = abs(mg - go)
            add('model_gain_error_us', pid, err <= C['model_gain_error_us']['max'], {'model_gain_us': mg, 'measured_other_path_gain_us': go, 'path_end': hy.get('path_end'),
                'measured_hyb_gain_us': g, 'error_us': round(err)}, C['model_gain_error_us']['max'],
                'positive = switching to the other path than path_end predicted / measured faster')
    return out


def ab_table(res):
    """forced-path A/B per CPU speed: S-CPU (c / c_slow) vs S-HYB (d / d_slow) -> CPU saved vs GPU added + measured model rates"""
    P = res['phases']; out = {}
    for key, (pc, ph, pm) in (('native', ('c', 'd', 1000)), ('stock', ('c_slow', 'd_slow', 1910))):
        mc = (P.get(pc) or {}).get('metrics'); mh = (P.get(ph) or {}).get('metrics')
        if not mc or not mh: continue
        def row(m):
            hy = m.get('hybrid') or {}; fr = m['frame']
            return {'hook_us': m['cpu_us'].get('hook_geaa_compute_mean', m['cpu_us'].get('hook_compute_mean', m['cpu_us']['hook_mean'])),
                    'hook_basis': 'GEAA compute' if 'hook_geaa_compute_mean' in m['cpu_us'] else 'compute' if 'hook_compute_mean' in m['cpu_us'] else 'raw total',
                    'select_us': m['cpu_us']['select_mean'], 'rest_us': m['cpu_us'].get('rest_mean'),
                    'rigid_select_us': m['rigid']['select_us_per_frame'], 'rigid_draw_us': m['rigid']['draw_us_per_frame'],
                    'candidate_edges': m['rigid']['candidate_edges_per_frame'], 'rigid_lines': m['rigid']['lines_per_frame'],
                    'hyb_nodes': hy.get('nodes_per_frame'), 'hyb_edges': hy.get('edges_per_frame'), 'lines_per_frame': m.get('lines_per_frame'),
                    'gpu_chain_us': m['gpu_us']['chain'], 'gpu_rigid_us': m['gpu_us']['rigid'],
                    'frame_cpu_us': fr['gov_cpu_us'], 'frame_gpu_us': fr['gov_gpu_us'], 'fps': m['fps'],
                    'pool_tables_kb': m['pool']['used_kb'], 'pool_hyb_vb_kb': (hy.get('memory') or {}).get('vb_kb'), 'pool_hyb_hdr_kb': (hy.get('memory') or {}).get('hdr_kb'),
                    'learned_kc_us_per_kedge': (hy.get('model') or {}).get('cpu_us_per_kedge'), 'learned_kn_us_per_knode': (hy.get('model') or {}).get('hyb_us_per_knode')}
        rc, rh = row(mc), row(mh)
        sub = lambda a, b: round(a - b, 1) if a is not None and b is not None else None
        lim = lambda r: max(r['frame_cpu_us'] or 0, r['frame_gpu_us'] or 0) or None
        e = {'g_slow_pm': pm, 's_cpu': rc, 's_hyb': rh,
             'cpu_saved_us': sub(rc['hook_us'], rh['hook_us']), 'gpu_added_us': sub(rh['gpu_chain_us'], rc['gpu_chain_us']),
             'frame_cpu_saved_us': sub(rc['frame_cpu_us'], rh['frame_cpu_us']), 'frame_gpu_added_us': sub(rh['frame_gpu_us'], rc['frame_gpu_us']),
             'frame_gain_us': sub(lim(rc), lim(rh))}
        # measured model rates (seam_hyb.c priors: semh_kc S-CPU us per candidate edge, semh_kn S-HYB us per node, SEMH_KV GPU us per vertex,
        # 2 vertices per S-HYB edge, S-CPU GPU 0.104 us per drawn line): the recalibration numbers
        ce = rc['candidate_edges']; hn = rh['hyb_nodes']; he = rh['hyb_edges']
        rig_c = (rc['rigid_select_us'] or 0) + (rc['rigid_draw_us'] or 0)
        e['measured'] = {'cpu_us_per_kedge': round(1000.0 * rig_c / ce, 1) if ce else None,
                         'hyb_us_per_knode': round(1000.0 * ((rh['hook_us'] or 0) - ((rc['hook_us'] or 0) - rig_c)) / hn, 1) if hn else None,
                         'hyv_us_per_10k_vertices': round(((rh['gpu_chain_us'] or 0) - (rc['gpu_chain_us'] or 0) + 0.104 * (rc['rigid_lines'] or 0)) * 10000.0 / (2.0 * he), 1)
                                                    if he and rh['gpu_chain_us'] is not None and rc['gpu_chain_us'] is not None else None,
                         '_doc': 'kedge: S-CPU rigid select+draw us / candidate edges; knode: S-HYB hook minus the non-rigid part of the S-CPU hook, per node; '
                                 'hyv: the GPU added + the S-CPU rigid lines it no longer draws (0.104 us each), per 10k S-HYB vertices (2 per edge). '
                                 + ('At g_slow_pm 1910 with region points (g_slow_mode bit 2, task 152) the TSC us are already stock-speed'
                                    if (res.get('slow_mode') or 0) & 4 else
                                    'At g_slow_pm 1910 the TSC us are native unless the build runs task 152 region points (g_slow_mode bit 2, '
                                    'boot default 5; pass --slow-mode to record it): native rates x pm / 1000 for stock')}
        out[key] = e
    return out


def slow_restore_note(res):
    pm = (res.get('restore') or {}).get('g_slow_pm')
    return ('NOTE: restored g_slow_pm %d to its starting value (owner ini cpu_slow active).' % pm
            if isinstance(pm, int) and pm != 1000 else None)


def summary_text(res, checks):
    L = ['GEAA acceptance %s  build %s  scene %s  route %s  %s' % ('PASS' if res['pass'] else 'FAIL', res.get('build'), res.get('scene'), res.get('route'), res.get('time'))]
    fails = [c for c in checks if c['ok'] is False and c['severity'] == 'fail']; warns = [c for c in checks if c['ok'] is False and c['severity'] not in ('fail', 'known', 'info')]
    infos = [c for c in checks if c['ok'] is False and c['severity'] == 'info']
    known = [c for c in checks if c['ok'] is False and c['severity'] == 'known']
    unk = [c for c in checks if c['ok'] is None]
    L.append('checks: %d, failed %d, warnings %d, known (expected, not failing) %d, not measurable %d' % (len(checks), len(fails), len(warns), len(known), len(unk)))
    for c in fails + warns + known + infos + unk:
        L.append('  %-5s %-26s %-7s value %s  limit %s %s' % ('FAIL' if c in fails else 'WARN' if c in warns else 'KNOWN' if c in known else 'INFO' if c in infos else 'N/A', c['name'], c['phase'],
                 json.dumps(c['value']), c['limit'], ('(' + c['why'] + ')') if c.get('why') else ''))
    note = slow_restore_note(res)
    if note: L.append(note)
    L.append('phase    frames  fps    hook mean/max us (compute+wait when available)  conv_fail/f  evict/f  refused/f  level/max  chg/obj/s  pen   path  sw/min  gpu chain us')
    for pid, ph in res['phases'].items():
        m = ph.get('metrics')
        if not m: L.append('%-8s %s' % (pid, ph.get('error', 'not run'))); continue
        hy = m.get('hybrid') or {}; bd = m.get('budget') or {}; ct = m.get('contrast') or {}
        cu = m['cpu_us']
        hm, hx = cu['hook_mean'], cu['hook_max']
        if 'hook_compute_mean' in cu:
            hm = '%s+%s' % (cu['hook_compute_mean'], cu['hook_wait_mean'])
            hx = '%s+%s' % (cu['hook_max_compute'], cu['hook_max_wait'])
        L.append('%-8s %6d  %5s  %7s/%-7s  %10s  %7s  %9s  %4s/%-4s  %9s  %4s  %-5s %6s  %s' % (pid, m['frames'], m['fps'], hm, hx,
                 hy.get('conv_fail_per_frame'), m['pool']['evict_total_per_frame'], m['pool']['refused_per_frame'], bd.get('level_end'), bd.get('level_max'),
                 bd.get('changes_per_object_s'), ct.get('records_penalised'), hy.get('path_end'), hy.get('switches_per_min'), m['gpu_us']['chain']))
        if 'hook_compute_mean' in cu:
            L.append('         independent compute max %s us (+%s us wait on that frame); displayed hook max is the raw-max frame'
                     % (cu['hook_compute_max'], cu['hook_compute_max_wait']))
        if m.get('culler_us'):
            cr = m['culler_us']
            L.append('         culler CPU/wait %s/%s us per Present; inside hook %s/%s us; hook compute %s - culler CPU %s = GEAA compute %s us (max %s)'
                     % (cr['cpu_mean'], cr['wait_mean'], cr['inside_cpu_mean'], cr['inside_wait_mean'], cu['hook_compute_mean'],
                        cr['inside_cpu_mean'], cu['hook_geaa_compute_mean'], cu['hook_geaa_compute_max']))
        if m.get('culler_path'): L.append('         culler path: ' + json.dumps(m['culler_path'], sort_keys=True))
        peak = m.get('hook_max_frame')
        if peak and 'error' not in peak:
            L.append('         max-hook frame %d since reset%s: hook %d us; largest %s %d us; gather/select/rest %d/%d/%d us'
                     % (peak['frame_since_reset'], ' (before baseline snapshot)' if peak['before_snapshot'] else '', peak['hook_us'],
                        peak['largest_bucket'], peak['buckets_us'][peak['largest_bucket']], peak['gather_us'], peak['select_us'], peak['rest_us']))
            L.append('         same-frame buckets us: ' + ', '.join('%s=%d' % kv for kv in peak['buckets_us'].items())
                     + '; accounting excess=%d us' % peak['accounting_excess_us'])
            if 'wait_us' in peak:
                L.append('         max-hook compute+wait %s+%s us; same-frame wait buckets us: %s' %
                         (peak['compute_us'], peak['wait_us'], ', '.join('%s=%d' % kv for kv in peak['wait_buckets_us'].items())))
        else:
            L.append('         max-hook frame: %s' % (peak['error'] if peak else 'unavailable (no sample or older build)'))
        sk = m.get('skinned') or {}
        if sk:
            L.append('         skinned: S-CPU %s / S-HYB %s records/frame; S-CPU select+draw %s us/frame; combined %s us/frame; built %s, format refusals %s, left CPU last %s'
                     % tuple(sk.get(k) for k in ('cpu_records_per_frame', 'hyb_records_per_frame', 'cpu_select_draw_us_per_frame', 'combined_us_per_frame', 'built', 'format_refusals', 'left_cpu_last_frame')))
        if sk.get('timing'):
            L.append('         skinned whole-record CPU timing: ' + json.dumps(sk['timing'], sort_keys=True))
    for key, e in (res.get('ab') or {}).items():
        L.append('A/B %s (g_slow_pm %d): CPU saved %s us (hook compute when available), GPU added %s us (chain span); frame CPU saved %s us, GPU added %s us, frame gain %s us'
                 % (key, e['g_slow_pm'], e['cpu_saved_us'], e['gpu_added_us'], e['frame_cpu_saved_us'], e['frame_gpu_added_us'], e['frame_gain_us']))
        L.append('    S-CPU hook %s us, %s cand edges, %s lines | S-HYB hook %s us, %s nodes, %s edges | pool KB tables %s / %s, hyb VB %s / %s'
                 % (e['s_cpu']['hook_us'], e['s_cpu']['candidate_edges'], e['s_cpu']['lines_per_frame'], e['s_hyb']['hook_us'], e['s_hyb']['hyb_nodes'], e['s_hyb']['hyb_edges'],
                    e['s_cpu']['pool_tables_kb'], e['s_hyb']['pool_tables_kb'], e['s_cpu']['pool_hyb_vb_kb'], e['s_hyb']['pool_hyb_vb_kb']))
        ms = e['measured']
        L.append('    model priors measured: cpu_us_per_kedge %s (learned %s), hyb_us_per_knode %s (learned %s), hyv %s us / 10k vertices'
                 % (ms['cpu_us_per_kedge'], e['s_cpu']['learned_kc_us_per_kedge'], ms['hyb_us_per_knode'], e['s_hyb']['learned_kn_us_per_knode'], ms['hyv_us_per_10k_vertices']))
    if res.get('counter_gaps'): L.append('counter gaps (optional telemetry): ' + '; '.join(res['counter_gaps']))
    if res.get('restore'): L.append('restored: %s' % json.dumps(res['restore']))
    return '\n'.join(L) + '\n'


def score(res, th):
    res['ab'] = ab_table(res)
    checks = evaluate(res, th)
    res['checks'] = checks; res['thresholds'] = th
    res['pass'] = bool(res['phases']) and not any(c['ok'] is False and c['severity'] == 'fail' for c in checks) and not res.get('aborted')
    return res, checks


def route_hrec(paths, names, seconds):
    """the route: the named sweep paths in turn, repeated to >= seconds (30 ticks / s); refuses sticks inside Halo's dead zone"""
    import sweep_console as SC
    segs = []
    while sum(int(s['ticks']) for s in segs) < seconds * 30:
        for nm in names: segs += paths[nm]['segments']
    bad = SC.dead_sticks(segs)
    if bad: raise SystemExit('route %s: sticks inside the dead zone %s' % (names, bad[:3]))
    return SC.hrec(segs, 'geaa_accept ' + '+'.join(names)), sum(int(s['ticks']) for s in segs)


# ======================================================================================================== the console part
def retry_result(rig, result):
    """One journal per job/scene, including setup, successful recovery and restore occurrences."""
    rig.hw.AGENT_RETRIES = result.setdefault('agent_retries', [])


def run_phase(rig, name, fn, log=print):
    """Restart a phase once only for the typed, heard-console preflight failure.
    Never replay an Unknown/Pending outcome, even if its cause was a stale preflight.
    fn(attempt) must reload/reset its phase and return only the completed attempt.
    """
    previous = rig.hw.AGENT_PHASE
    rig.hw.AGENT_PHASE = name
    try:
        for attempt in range(2):
            try: return fn(attempt)
            except rig.SC.Fail as error:
                e = error
                while e is not None:
                    if isinstance(e, (rig.hw.Unknown, rig.hw.Pending, rig.hw.ConsoleDown)): raise error
                    if isinstance(e, rig.hw.AgentUnavailable): break
                    e = e.__cause__
                if e is None or attempt: raise
                event = {'kind': 'phase-retry', 'phase': name, 'attempt': 2, 'error': str(error),
                         'state': e.state, 'last_command': e.last_command}
                rig.hw.AGENT_RETRIES.append(event)
                log('   retry phase %s once: %s' % (name, error))
                # Profile/culler --no-reload must also begin again from the saved scene.
                rig.loaded_scene = None
                if hasattr(rig, 'con'):
                    rig.con._prepared_scene = None; rig.con._gt = None
    finally:
        rig.hw.AGENT_PHASE = previous


class Rig:
    """the console steps of the job (tools/aa_eval/sweep_console.HwConsole: paced commands, paused scene loads, playback; batched counter reads)"""
    def __init__(self, out_rel, build):
        import hw, sweep_console as SC
        self.hw, self.SC = hw, SC
        self.con = SC.HwConsole('geaa_accept', out_rel); self.build = build; self.loads = 0

    def has(self, sym): return self.con.has(sym)

    def u8(self, sym): return self.con._call(self.hw._peek, self.con.addr(sym), 1)[0]

    def u32(self, sym): return self.con.u32s(sym, 1)[0]

    def poke(self, sym, hx): self.con.write_raw(sym, hx)

    def poke32(self, sym, v): self.poke(sym, struct.pack('<I', v).hex())

    def goto(self, scene, sc, max_loads):
        required = self.con.scene_loads(scene, sc)
        if self.loads and self.loads + required > max_loads:
            self.con.relaunch(self.build); self.loads = 0
            required = self.con.scene_loads(scene, sc)
        self.loads += required                       # unknown/failed loads consume budget too
        info, n = self.con.load_scene(scene, sc); self.loads += n - required
        self.con.wait_scene_loaded(info['map'])
        return info

    def seam_mode(self): self.con.mode('seam')

    def upload(self, name, data): return self.con.upload_path(name, data)

    def reset(self):
        hw = self.hw; self.poke32('seam_cmd', self.u32('seam_cmd') | hw.SM_CMD['reset'])

    def play(self, name):
        hw = self.hw
        self.con._call(hw._vpad, 0)
        r = self.con._call(hw.agent, 'play', 10, file=name); tp = time.time()
        while not (r or {}).get('play_on') and not (r or {}).get('play_n') and time.time() - tp < 3.0:
            time.sleep(0.4); r = hw.status().get('pong') or {}
        if not (r or {}).get('play_on') and not (r or {}).get('play_n'): raise self.SC.Fail('playback did not start (%s on D:?)' % name)
        self.con.resume_fast()

    def pause(self): self.con.pause()

    def tick(self): return self.con.tick()

    def shot(self):
        try: return (self.con._call(self.hw.screenshot, True).get('fetched') or {}).get('local')
        except self.SC.Fail as e: return 'failed: %s' % e

    def snapshot(self, ring=False):
        """every counter block in batched windows (~6 agent calls, not seam status's ~60)"""
        hw = self.hw; con = self.con
        blocks = [('st', 'seam_st', hw.SM_ST), ('rst', 'seam_rst', hw.SM_RST), ('kst', 'seam_kst', hw.SM_KST),
                  ('cpu', 'seam_cpu', ('frames', 'hook', 'gather', 'select', 'hook_max', 'n', 'gather_max', 'select_max', 'rest_max')),
                  ('sp', 'seam_sp', tuple('%s%d' % (f, k) for k in range(5) for f in ('n', 'sum', 'min', 'max'))),
                  ('hyc', 'seam_hyc', hw.SM_HYC), ('sbs', 'seam_sbs', hw.SM_SBS), ('cst', 'seam_cst', hw.SM_CST)]
        blocks.append(('skt', 'seam_skt', hw.SM_SKT))
        blocks.append(('wait', 'seam_wait', hw.SM_WAIT))
        blocks.append(('culler', 'seam_culler', hw.SM_CULLER))
        blocks = [b for b in blocks if con.has(b[1])]
        extra = []
        if con.has('seam_rbk') and getattr(hw, 'SM_RBK', None): extra.append(('seam_rbk', 4 * (1 + 2 * len(hw.SM_RBK))))
        if con.has('seam_hmax'): extra.append(('seam_hmax', 4 * len(hw.SM_HMAX)))
        if con.has('seam_fcn'): extra.append(('seam_fcn', 8))
        if ring and con.has('seam_fcr'): extra.append(('seam_fcr', 1024))
        u32s = [s for s in OPTIONAL_U32 if con.has(s)]
        reqs = [(con.addr(s), 4 * len(nm)) for _, s, nm in blocks] + [(con.addr(s), n) for s, n in extra] + [(con.addr(s), 4) for s in u32s]
        got = con._call(hw._peek_many, reqs)
        snap = {'t': time.time(), 'pong': {k: (hw.status().get('pong') or {}).get(k) for k in ('presents', 'map', 'build')}, 'ticks': self.tick()}
        for nm, sym, names in blocks:
            v = struct.unpack('<%dI' % len(names), got[con.addr(sym)]); snap[nm] = dict(zip(names, v)); snap[nm]['_order'] = list(names)
        if 'sp' in snap:
            sp = snap['sp']; snap['spans'] = {}
            for k, nm in hw.SM_SPANS.items():
                n_ = sp['n%d' % k]
                if n_: snap['spans'][nm] = {'n': n_, 'sum': sp['sum%d' % k], 'max': sp['max%d' % k], 'mean': round(sp['sum%d' % k] / float(n_), 1)}
        snap['u32'] = {s: struct.unpack('<I', got[con.addr(s)])[0] for s in u32s}
        if 'seam_rbk' in dict(extra):
            snap['seam_rbk'] = {'names': list(hw.SM_RBK), 'v': list(struct.unpack('<%dI' % (1 + 2 * len(hw.SM_RBK)), got[con.addr('seam_rbk')]))}
        if 'seam_hmax' in dict(extra):
            snap['seam_hmax'] = list(struct.unpack('<%dI' % len(hw.SM_HMAX), got[con.addr('seam_hmax')]))
        if con.has('seam_fcn'): snap['fcn'] = list(struct.unpack('<2I', got[con.addr('seam_fcn')]))
        if ring and con.has('seam_fcr'): snap['ring'] = list(struct.unpack('<512H', got[con.addr('seam_fcr')]))
        if snap['u32'].get('gown_chk'): snap['gown_violations'] = self.gown_violations()
        return snap

    def gown_violations(self):
        """gpu_own CHECK counters by name (tools/measure/gown_report_job.py's decode), informational kinds excluded"""
        import re
        with open(os.path.join(MOD, 'src', 'gpu_own.c')) as f: src = f.read()
        gok = {int(v): n for n, v in re.findall(r'#define\s+GOK_(\w+)\s+(\d+)u', src)}
        nk = max(k for k, n in gok.items() if n != 'N') + 1 if gok else 24
        v = self.con.u32s('gown_ck', nk); info = {'SCANS', 'WORDS', 'FRAMES', 'REPLAYS'}
        return {gok.get(i, str(i)): x for i, x in enumerate(v) if x and gok.get(i, str(i)) not in info}


def run(rig, a, scene, th, out_dir, log=print):
    """one scene's phases on the console; returns its result dict (unscored). Restores every changed poke in a finally."""
    log('==== scene %s' % scene)
    res = {'build': a.build, 'scene': scene, 'route': a.route, 'seconds': a.seconds, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'phases': {}, 'counter_gaps': []}
    retry_result(rig, res)
    sc_all = jload(SCENES); paths = sc_all['paths']; sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(scene) or {}))
    names = a.route.split(',')
    data, ticks = route_hrec(paths, names, a.seconds); res['route_ticks'] = ticks
    pfile = 'ga_route.inp'
    warm = float(th.get('warmup_s', 12))
    orig = {}
    pids = [p.strip() for p in a.phases.split(',') if p.strip()]
    try:
        rig.goto(scene, sc, a.max_loads)
        # the user's values (restored at the end)
        orig['set_popts'] = rig.u8('set_popts')
        orig['g_gov_en'] = rig.u8('g_gov_en')
        orig['g_slow_pm'] = rig.u32('g_slow_pm') if rig.has('g_slow_pm') else None
        orig['seam_hyb'] = rig.u32('seam_hyb') if rig.has('seam_hyb') else None
        orig['seam_sbud'] = rig.u32('seam_sbud') if rig.has('seam_sbud') else None
        orig['seam_dbg'] = rig.u32('seam_dbg') if rig.has('seam_dbg') else None
        orig['set_msaa_sp'] = rig.u8('set_msaa_sp')
        for sym in ('cv0_on', 'hyb_on'):
            if rig.has(sym): orig[sym] = rig.u32(sym)
        culler = getattr(a, 'culler', None)
        if culler == 'off': raise rig.SC.Fail('--culler off is unavailable: GEAA forces the culler walk on (41_clear.asm); no stable off knob')
        if culler and 'hyb_on' not in orig: raise rig.SC.Fail('--culler requires the hyb_on knob')
        res['culler_requested'] = culler or 'as found'
        if getattr(a, 'slow_mode', None) is not None:     # task 152: old (1) vs new (5) stock-CPU emulation for the whole scene
            orig['g_slow_mode'] = rig.u32('g_slow_mode'); rig.poke32('g_slow_mode', a.slow_mode); res['slow_mode'] = a.slow_mode
        elif rig.has('g_slow_mode'): res['slow_mode'] = rig.u32('g_slow_mode')   # (recorded: bit 2 = the slow phases' TSC us are stock-speed)
        res['orig'] = orig
        for s, why in NEW_BLOCKS.items():
            if not rig.has({'skt': 'seam_skt', 'wait': 'seam_wait', 'culler': 'seam_culler'}.get(s, s)): res['counter_gaps'].append('%s missing (%s)' % (s, why))
        res['counter_gaps'] += ['no per-record "drawn without data" (not resident / cyan) frame counter: the no-AA check uses build-wait / stream-latency maxima (102)',
                                'no per-frame SEAM GPU span for S-HYB draws alone (the rigid span covers both paths) (102)']
        if orig['g_slow_pm'] is None or orig['seam_hyb'] is None: raise SystemExit('build %s has no g_slow_pm / seam_hyb (not a task-100 telem build)' % a.build)
        rig.upload(pfile, data); rig.seam_mode()
        for i, pid in enumerate(pids):
            aq, hyb, pm, label = PHASES[pid]
            log('== phase %s: %s' % (pid, label))
            ph = res['phases'][pid] = {'label': label, 'aq': aq, 'seam_hyb': hyb, 'g_slow_pm': pm}
            try:
                def take_phase(attempt):
                    ph.clear(); ph.update(label=label, aq=aq, seam_hyb=hyb, g_slow_pm=pm)
                    if i or attempt: rig.goto(scene, sc, a.max_loads); rig.seam_mode()
                    rig.poke('set_popts', '%02x' % aq); rig.poke('g_gov_en', '01')
                    if orig['seam_sbud'] is not None: rig.poke32('seam_sbud', 0)
                    if orig['seam_dbg'] is not None: rig.poke32('seam_dbg', 0)
                    rig.poke32('g_slow_pm', pm); rig.poke32('seam_hyb', hyb)
                    if 'cv0_on' in orig and rig.has('seam_culler'): rig.poke32('cv0_on', orig['cv0_on'] | 1)
                    if culler: rig.poke32('hyb_on', 0 if culler == 'cpu' else 3)
                    t0 = rig.tick(); rig.play(pfile); tw = time.time()
                    time.sleep(warm)
                    rig.reset(); time.sleep(0.5); before = rig.snapshot(ring=False)
                    time.sleep(max(0.0, ticks / 30.0 + 0.5 - (time.time() - tw)))
                    after = rig.snapshot(ring=True)
                    rig.pause()
                    if a.shots: ph['shot'] = rig.shot()
                    ph['before'], ph['after'] = before, after
                    ph['ticks_played'] = (rig.tick() - t0) if t0 is not None else None
                    ph['metrics'] = phase_metrics(pid, before, after, decoders(rig.hw))
                    jdump(ph, os.path.join(out_dir, 'phase_%s.json' % pid), indent=1)
                    log('   %s' % json.dumps({k: ph['metrics'][k] for k in ('frames', 'fps', 'cpu_us')}))
                run_phase(rig, pid, take_phase, log)
            except rig.SC.Down: raise
            except rig.SC.Fail as e:
                ph['error'] = str(e); log('   phase %s failed: %s' % (pid, e))
                try: rig.pause()
                except Exception: pass
    except rig.SC.Down as e:
        res['aborted'] = 'console down: %s' % e; log(res['aborted'])
    except rig.SC.Fail as e:
        res['error'] = str(e); log('scene %s failed: %s' % (scene, e))
    finally:
        res['restore'] = restore(rig, orig, log)
    return res


def restore(rig, orig, log=print):
    done = {}
    for sym, kind in (('cv0_on', 4), ('hyb_on', 4), ('seam_hyb', 4), ('g_slow_pm', 4), ('g_slow_mode', 4), ('seam_sbud', 4), ('seam_dbg', 4), ('set_popts', 1), ('g_gov_en', 1)):
        v = orig.get(sym)
        if sym == 'g_slow_pm' and not v: v = 1000 if 'g_slow_pm' in orig else None   # (reset 1000 when the original was unreadable / 0)
        if v is None: continue
        try:
            rig.poke(sym, struct.pack('<I', v).hex() if kind == 4 else '%02x' % v); done[sym] = v
        except Exception as e: done[sym] = 'FAILED %s' % e; log('restore %s failed: %s' % (sym, e))
    try:
        if rig.has('g_seam_force'): rig.poke('g_seam_force', '00'); done['g_seam_force'] = 0
        if orig.get('set_msaa_sp') is not None:
            rig.poke('set_msaa_sp', '%02x' % orig['set_msaa_sp']); rig.poke('OCC_telem_apply_req', '01'); done['set_msaa_sp'] = orig['set_msaa_sp']
    except Exception as e: done['menu'] = 'FAILED %s' % e
    return done


def decoders(hw):
    return {'budget': hw.seam_budget_decode, 'contrast': hw.seam_contrast_decode, 'hybrid': hw.seam_hyb_decode,
            'hook_max': hw.seam_hook_max_decode}


def score_all(top, th):
    """score every scene of a run; top['pass'] = every scene passed (and at least one ran)"""
    for res in top['scenes'].values(): score(res, th)
    top['pass'] = bool(top['scenes']) and all(r['pass'] for r in top['scenes'].values())
    return top


def write_all(top, out_dir):
    jdump(top, os.path.join(out_dir, 'result.json'), indent=1, default=str)
    txt = 'GEAA acceptance %s  build %s  scenes %s\n' % ('PASS' if top['pass'] else 'FAIL', top.get('build'), ', '.join(top['scenes']))
    txt += ''.join(summary_text(r, r['checks']) for r in top['scenes'].values())
    with open(os.path.join(out_dir, 'summary.txt'), 'w') as f: f.write(txt)
    return txt


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--scenes', default='b30_battle,battle1'); ap.add_argument('--route', default='pan_only')
    ap.add_argument('--seconds', type=float, default=75.0); ap.add_argument('--phases', default=DEFAULT_PHASES)
    ap.add_argument('--slow-mode', type=int, choices=range(8), help='g_slow_mode for the run (task 152: 1 = old model, 5 = region points); default: as found')
    ap.add_argument('--culler', choices=('cpu', 'hybrid', 'off'), help='pin hyb_on to CPU (0) or eligible forced hybrid (3), restored afterwards; off is unavailable while GEAA forces its culler walk')
    from sweep_console import DEFAULT_MAX_LOADS
    ap.add_argument('--thresholds', default=THRESH); ap.add_argument('--max-loads', type=int, default=DEFAULT_MAX_LOADS); ap.add_argument('--shots', action='store_true')
    ap.add_argument('--tag'); ap.add_argument('--evaluate', metavar='RESULT_JSON')
    ap.add_argument('--crash-hunt', action='store_true', help='require this build as the recorded HDD reset default')
    a = ap.parse_args(argv)
    th = jload(a.thresholds)
    if a.evaluate:
        top = jload(a.evaluate); score_all(top, th)
        txt = write_all(top, os.path.dirname(os.path.abspath(a.evaluate))); print(txt, end=''); return 0 if top['pass'] else 1
    if not a.build: ap.error('BUILD (or --evaluate RESULT_JSON)')
    if a.max_loads < 2: ap.error('--max-loads must be >= 2 (map + core after relaunch)')
    bad = [p for p in a.phases.split(',') if p.strip() and p.strip() not in PHASES]
    if bad: ap.error('unknown phases %s (%s)' % (bad, ', '.join(PHASES)))
    import hw
    rel = 'mod/telemetry/geaa_accept/%s_%s' % (a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))
    out_dir = os.path.join(MOD, *rel.split('/')[1:]); os.makedirs(out_dir, exist_ok=True)
    tok = hw.acquire('pm', task='105 geaa_accept', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    rc = 2
    try:
        print('ensure_build', hw.ensure_build(a.build, require_deployed=a.crash_hunt), flush=True)
        rig = Rig(rel, a.build); top = {'build': a.build, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'scenes': {}}
        try:
            for scene in [x.strip() for x in a.scenes.split(',') if x.strip()]:
                sd = os.path.join(out_dir, scene); os.makedirs(sd, exist_ok=True)
                top['scenes'][scene] = res = run(rig, a, scene, th, sd, log=lambda s: print(s, flush=True))
                score_all(top, th); write_all(top, out_dir)   # summary + A/B survive later failures
                if res.get('aborted'): break
        finally:
            score_all(top, th)
            print(write_all(top, out_dir), end='', flush=True); print('out', out_dir)
        rc = 3 if any(r.get('aborted') for r in top['scenes'].values()) else 0 if top['pass'] else 1
    finally:
        try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
