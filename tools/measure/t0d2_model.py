#!/usr/bin/env python3
"""t0d2_model.py DIR [--submit-us 800] [--late-us 250] [--micro-us 100] [--removable-frac 0.47] [--refresh-us 16683] [--min-refresh 2]
                    [--json OUT] [--cell r720aa2_s187_v1] [--no-whatif]
Task 015 (gov12 T0d-2) owner decision 2, rewritten in task 020 (analysis docs/modules/culler.md §2 E1-E7, decision 5).
Reads the runs of t0d2_bench (DIR/*.json, any number of repeats per cell; a cell = resolution x slow-down x vsync, with its culler-on and
culler-off runs) and prints, per cell:
  1. MEASURED rows (the primary output): CPU, GPU busy, fps, frame period, refresh cadence, fence readiness, for culler on and off. Every number is the
     MEDIAN of the repeats with [min-max]; the measured winner (by median fps) is named, and "ranges overlap" says when it is not separable.
  2. The culling effect: Gc = gpu_off - gpu_on, and the culler's CPU cost Cc. Cc comes from the culler meter when the JSON has one (sum.culler_cpu =
     {stock_us | native_us}, per frame, culler-on runs: task 021 builds with t0d_on bit 64); else Cc = cpu_on - cpu_off and is marked CONFOUNDED (it
     also nets out the draw-submission CPU that culling saves, and moves with the frame rate; analysis E3). With the meter, c_sub = Halo's submit
     CPU per culled draw = (meter - (cpu_on - cpu_off)) / (draws_off - draws_on) (gov12 r3 decision 3: the M0 baseline; stock us per draw).
  3. The E2 check: the cadence counter (frames by refresh count) times the refresh period vs the measured frame period. A cell whose period is not on
     the refresh grid (|difference| > 0.06 refresh, dynamic-resolution cells at 540p / 468p) is NOT refresh-quantised below and is flagged.
  4. The model of the GPU path, on the measured inputs, and (unless --no-whatif) on three rescaled loads, each marked WHAT-IF with the GPU factor
     applied (the load rescales gpu_on / gpu_off so that cpu_on / gpu_on = 1.30 CPU-bound, 1.00 balanced, 0.77 GPU-bound; NOT measured).
Model per frame: a submitted frame pays submit (fence + collection) always; a ready fence then skips the part of the CPU culler's work that the GPU
path removes (S_removable), a late one falls back to the CPU raster and pays late ON TOP of the submit cost; every submit adds micro-us of GPU:
  gain = e * (pr * S_removable - submit - (1 - pr) * late)   cpu_gp = cpu_on - gain   gpu_gp = gpu_on + e * micro
  S_removable = the JSON's fh split (future field sum.culler_fh.raster_stock_us | raster_native_us) when present, else removable_frac * fh
  (fh = the whole occ_fhook span, a -> fh; design §1 puts the removable raster at ~3.0 ms of 6.4 ms stock = 0.47; flagged 'assumed').
  submit / late are STOCK-733 figures: scaled by g_slow_pm / 1870 per cell (a slow-down-off cell runs the native 1.4 GHz clock: x0.535); fh, cpu
  come from the summary already scaled by g_slow_pm. The micro-frame GPU cost is not scaled.
Frame time under VSYNC ON (cell grid): T = max(min_refresh, ceil(max(cpu, gpu) / refresh)) * refresh (FRAME RATE 30 = at least 2 refreshes); VSYNC OFF
(old runs only: the mode is gone, D-arch-77, no v0 run can be made any more) or a cadence that disagrees with the period: T = max(cpu, gpu). The saving is vs min(T_off, T_on) (the better of the two shipped choices), also vs
T_on and vs T_off. Policies: never submit (e = 0), always submit, predictor h >= 0..15 ms; the smallest T is chosen (ties -> fewer submits). The
policy figures (e, pr) are the median over the runs. Prints a table per cell; --json writes every number."""
import sys, os, json, glob, argparse, math

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import t0d_read as T

SCENARIOS = (('measured', None), ('what-if CPU-bound', 1.30), ('what-if balanced', 1.00), ('what-if GPU-bound', 0.77))
STOCK_PM = 1870                      # g_slow_pm of the stock 733 MHz box on the 1.4 GHz test box (slow-down x1.87); submit / late are stock figures
REFRESH_US = 16683.3                 # NTSC 59.94 Hz
MIN_REFRESH = 2                      # FRAME RATE 30 (fps setting 0): the bench sets it in every cell
REMOVABLE_FRAC = 0.47                # removable raster / whole fh span: design §1 ~3.0 ms of 6.4 ms stock
CADENCE_TOL = 0.06                   # |period - mean refresh count * refresh| in refreshes


def median(v):
    v = sorted(x for x in v if x is not None)
    n = len(v)
    return None if not n else v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0


def stat(v):
    """values -> dict(med, min, max, n) (None where there is nothing)"""
    v = [x for x in v if x is not None]
    return dict(med=median(v), min=min(v) if v else None, max=max(v) if v else None, n=len(v))


def load_runs(d):
    runs = []
    for p in sorted(glob.glob(os.path.join(d, '*.json'))):
        if os.path.basename(p) == 'settings0.json': continue
        try: r = json.load(open(p))
        except (OSError, ValueError): continue
        if isinstance(r, dict) and r.get('schema') == 1 and 'sum' in r: runs.append(r)
    return runs


def cell_key(c): return '%s_s%d_v%d' % (c['res'], c['slow'], c['vsync'])


# ---------------------------------------------------------------------------------------------------------------- per run
def culled_shares(r):
    """level triangles / objects / parts / decals / particles culled, %: recomputed from the run's raw counters (`st`) when it has them, because the
    summaries written before task 020 had every share off by one counter (t0d_read.culled_pcts); else the stored summary"""
    st = r.get('st')
    if st and len(st) >= T.T_CUM + 18 and st[T.T_CUM]: return T.culled_pcts(st[T.T_CUM:T.T_CUM + 18])
    c = r['sum'].get('culled') or {}
    return {k: c.get(k) for k in ('tris_pct', 'objects_pct', 'parts_pct', 'decals_pct', 'particles_pct')}


def run_pm(r): return r['sum'].get('pm') or (STOCK_PM if r['config']['slow'] else 1000)


def run_meter(r):
    """the culler's own CPU per frame, stock-equivalent us, from a future meter field; None while the build has none"""
    m = r['sum'].get('culler_cpu')
    if not isinstance(m, dict): return None
    if m.get('stock_us') is not None: return m['stock_us']
    if m.get('native_us') is not None: return m['native_us'] * run_pm(r) / 1000.0
    return None


def run_span(r):
    """the culler's wall-clock spans per frame (task 021 review: the same cost measured without the meter), stock-equivalent us"""
    m = r['sum'].get('culler_cpu')
    if not isinstance(m, dict) or m.get('span_native_us') is None: return None
    return m['span_native_us'] * run_pm(r) / 1000.0


def run_raster(r):
    """the part of the culler's CPU work the GPU path removes (stock us), from a future fh split; None while the build has none"""
    m = r['sum'].get('culler_fh') or {}
    if m.get('raster_stock_us') is not None: return m['raster_stock_us']
    if m.get('raster_native_us') is not None: return m['raster_native_us'] * run_pm(r) / 1000.0
    return None


def run_cadence(r, refresh_us=REFRESH_US):
    """E2: the cadence counter (frames by refresh count 1..4) times the refresh period vs the measured frame period"""
    g = r['sum']['g']; cad = g.get('cadence') or [0] * 5; n = sum(cad[1:5])
    if not n or not g.get('period_us'): return None
    mean_n = sum(k * cad[k] for k in range(1, 5)) / float(n)
    exp = mean_n * refresh_us; diff = g['period_us'] - exp
    return dict(mean_refreshes=round(mean_n, 3), expected_us=exp, period_us=g['period_us'], diff_us=diff, diff_refreshes=diff / refresh_us,
                implied_refresh_us=g['period_us'] / mean_n, ok=abs(diff) <= CADENCE_TOL * refresh_us, unknown=cad[0], n=n)


def run_window(r):
    """the window the run's counters cover: frames x period (the T0d window ends at the snapshot) vs the bench's recorded ticks"""
    w = r.get('window') or {}; g = r['sum']['g']
    s = r['sum']['frames'] * g['period_us'] / 1e6 if g.get('period_us') else None
    return dict(t0d_s=s, t0d_ticks=None if s is None else s * 30.0, ticks=w.get('ticks'), loop_ticks=w.get('loop_ticks'), wall_s=w.get('wall_s'),
                window_ticks=w.get('window_ticks'))


def run_policies(r):
    q = r['sum'].get('q_a') or {}
    return options(q.get('predictor'))


# ---------------------------------------------------------------------------------------------------------------- predictor policies
def merge_predictor(runs):
    """sum the (a) predictor joint counts of the runs -> [{h_ms, yr, yl, nr, nl}] or None (counts, kept for the pooled view)"""
    acc = None
    for r in runs:
        q = r['sum'].get('q_a') or {}
        if not q.get('predictor'): continue
        if acc is None: acc = [dict(h_ms=p['h_ms'], yr=0, yl=0, nr=0, nl=0) for p in q['predictor']]
        for a, p in zip(acc, q['predictor']):
            a['yr'] += p['yes_ready']; a['yl'] += p['yes_late']; a['nr'] += p['no_ready']; a['nl'] += p['no_late']
    return acc


def options(pred):
    """the submit policies one predictor table offers -> [dict(name, h_ms, e, pr, n)]: 'none' (never submit), 'always' (every frame with a verdict,
    no predictor), and the predictor "previous latency < pred_lat and headroom >= h ms" for h = 0..15. Accepts the summary form (yes_ready ..) and
    the merged form (yr ..). e = share of the frames that submit, pr = ready share of the submitted."""
    out = [dict(name='none', h_ms=None, e=0.0, pr=0.0, n=0)]
    if not pred: return out
    rows = []
    for p in pred:
        if 'yes_ready' in p: rows.append(dict(h_ms=p['h_ms'], yr=p['yes_ready'], yl=p['yes_late'], nr=p['no_ready'], nl=p['no_late']))
        else: rows.append(p)
    p0 = rows[0]; tot = p0['yr'] + p0['yl'] + p0['nr'] + p0['nl']      # every cell, whatever h: all frames with a verdict
    if tot: out.append(dict(name='always', h_ms=None, e=1.0, pr=(p0['yr'] + p0['nr']) / float(tot), n=tot))
    for p in rows:
        t = p['yr'] + p['yl'] + p['nr'] + p['nl']; sub = p['yr'] + p['yl']
        if t and sub: out.append(dict(name='h>=%d' % p['h_ms'], h_ms=p['h_ms'], e=sub / float(t), pr=p['yr'] / float(sub), n=t))
    return out


def merge_options(runs):
    """per policy name: the median e and pr over the runs that have it -> [dict(name, h_ms, e, pr, pr_min, pr_max, n)] (order of the first run's table)"""
    per = [run_policies(r) for r in runs]; per = [p for p in per if len(p) > 1] or per
    names = []
    for p in per:
        for o in p:
            if o['name'] not in names: names.append(o['name'])
    out = []
    for nm in names:
        os_ = [o for p in per for o in p if o['name'] == nm]
        pr = [o['pr'] for o in os_]
        out.append(dict(name=nm, h_ms=os_[0]['h_ms'], e=median([o['e'] for o in os_]), pr=median(pr), pr_min=min(pr), pr_max=max(pr), n=sum(o['n'] for o in os_)))
    return out


# ---------------------------------------------------------------------------------------------------------------- one cell
def cell_inputs(on, off, refresh_us=REFRESH_US, min_refresh=MIN_REFRESH, removable_frac=REMOVABLE_FRAC):
    """measured inputs of one cell from its culler-on and culler-off runs (lists of run dicts): medians with [min-max] -> dict (None where missing)"""
    S = lambda runs, f: stat([f(r) for r in runs])
    g = lambda k: (lambda r: r['sum']['g'].get(k))
    st = dict(cpu_on=S(on, g('cpu_stock_us')), cpu_off=S(off, g('cpu_stock_us')), gpu_on=S(on, g('busy_us')), gpu_off=S(off, g('busy_us')),
              fps_on=S(on, g('fps')), fps_off=S(off, g('fps')), period_on=S(on, g('period_us')), period_off=S(off, g('period_us')),
              fh=S(on, lambda r: r['sum']['culler_fh'].get('stock_us')),
              draws_on=S(on, lambda r: (r.get('dc') or {}).get('draws_per_frame')), draws_off=S(off, lambda r: (r.get('dc') or {}).get('draws_per_frame')),
              ready_a=S(on, lambda r: r['sum']['probe_a'].get('vready_pct')), ready_a_col=S(on, lambda r: r['sum']['probe_a'].get('vready_pct_col')),
              direct_a=S(on, lambda r: r['sum']['probe_a'].get('direct_pct')),
              a1_k0=S(on, lambda r: r['sum']['eof'][0].get('a1_pct') if r['sum'].get('eof') else None),
              a1_k1=S(on, lambda r: r['sum']['eof'][1].get('a1_pct') if r['sum'].get('eof') else None),
              tris_culled=S(on, lambda r: culled_shares(r).get('tris_pct')), objects_culled=S(on, lambda r: culled_shares(r).get('objects_pct')))
    c = dict(n_on=len(on), n_off=len(off), stats=st, refresh_us=refresh_us, min_refresh=min_refresh)
    for k, v in st.items(): c[k] = v['med']
    pms = [run_pm(r) for r in on + off]; c['pm'] = median(pms) if pms else None
    c['vsync'] = (on + off)[0]['config']['vsync'] if on + off else 1
    if c['gpu_on'] is not None and c['gpu_off'] is not None:
        c['gpu_saving_us'] = c['gpu_off'] - c['gpu_on']
        c['gpu_saving_range'] = (st['gpu_off']['min'] - st['gpu_on']['max'], st['gpu_off']['max'] - st['gpu_on']['min'])
    # the culler's CPU cost: the meter when the runs have one, else on - off (confounded, E3)
    meters = [run_meter(r) for r in on]
    if on and all(m is not None for m in meters):
        c.update(cpu_cost_us=median(meters), cpu_cost_source='meter', cpu_cost_confounded=False)
    elif c['cpu_on'] is not None and c['cpu_off'] is not None:
        c.update(cpu_cost_us=c['cpu_on'] - c['cpu_off'], cpu_cost_source='on-off', cpu_cost_confounded=True)
    c['c_sub_us'] = None                             # task 021 (r3 decision 3): Halo's submit CPU per culled draw, from the meter
    if c.get('cpu_cost_source') == 'meter' and None not in (c['cpu_on'], c['cpu_off'], c['draws_on'], c['draws_off']) and c['draws_off'] > c['draws_on']:
        c['c_sub_us'] = (c['cpu_cost_us'] - (c['cpu_on'] - c['cpu_off'])) / (c['draws_off'] - c['draws_on'])
    c['c_sub_span_us'] = None                        # the same from the wall spans (span_native_us) instead of the meter, printed next to it
    spans = [run_span(r) for r in on]
    if on and all(m is not None for m in spans) and None not in (c['cpu_on'], c['cpu_off'], c['draws_on'], c['draws_off']) and c['draws_off'] > c['draws_on']:
        c['c_sub_span_us'] = (median(spans) - (c['cpu_on'] - c['cpu_off'])) / (c['draws_off'] - c['draws_on'])
    # the CPU work the GPU path removes: the fh split when the runs have one, else a fraction of the whole fh span (E4)
    rast = [run_raster(r) for r in on]
    if on and all(m is not None for m in rast): c.update(removable_us=median(rast), removable_source='fh split')
    elif c['fh'] is not None: c.update(removable_us=c['fh'] * removable_frac, removable_source='assumed %.0f%% of fh' % (100 * removable_frac))
    c['predictor'] = merge_options(on) if on and any(len(run_policies(r)) > 1 for r in on) else None
    # E2: the cadence check; the refresh grid is used only when VSYNC is on and on / off runs agree with it
    cads = [run_cadence(r, refresh_us) for r in on + off]
    cads_ok = [x for x in cads if x]
    c['cadence'] = dict(on=[run_cadence(r, refresh_us) for r in on], off=[run_cadence(r, refresh_us) for r in off],
                        diff_refreshes=median([x['diff_refreshes'] for x in cads_ok]) if cads_ok else None,
                        ok=bool(cads_ok) and all(x['ok'] for x in cads_ok) and len(cads_ok) == len(on) + len(off))
    c['grid'] = bool(c['vsync']) and c['cadence']['ok']
    c['windows'] = [run_window(r) for r in on + off]
    return c


def frame_time(c, cpu, gpu):
    """the frame time of a (cpu, gpu) pair in this cell: refresh-quantised on the cell's grid, else max()"""
    t = max(cpu, gpu)
    if not c.get('grid'):                                  # off the grid (VSYNC off, or a cadence that disagrees with the period): max(), but under VSYNC ON never below the FRAME RATE 30 floor
        return max(t, c.get('min_refresh', MIN_REFRESH) * c['refresh_us']) if c.get('vsync') else t
    return max(c.get('min_refresh', MIN_REFRESH), math.ceil(t / c['refresh_us'] - 1e-9)) * c['refresh_us']


def gain_us(o, removable, submit_us, late_us):
    """expected CPU saving per frame of a policy. A submitted frame pays submit_us (fence + micro-frame set-up + collection) whether the fence is
    ready or late; a ready one then skips the removable part of the CPU raster; a late one falls back to the CPU raster (nothing saved) and pays
    late_us ON TOP of the submit cost (the wait / wasted collection)"""
    return o['e'] * (o['pr'] * removable - submit_us - (1 - o['pr']) * late_us)


def estimate(c, submit_us=800.0, late_us=250.0, micro_us=100.0, ratio=None):
    """one scenario of one cell -> dict of the model's numbers (None when the inputs are missing). ratio None = the measured inputs; else the GPU is
    rescaled (a WHAT-IF). submit_us / late_us are stock-733 figures, scaled here by the cell's g_slow_pm. Every policy is evaluated (none, always,
    h >= 0..15 ms); the chosen one has the smallest frame time, ties -> fewer submits"""
    need = ('cpu_on', 'cpu_off', 'gpu_on', 'gpu_off', 'removable_us')
    if any(c.get(k) is None for k in need) or not c.get('predictor'): return None
    k = 1.0 if ratio is None else c['cpu_on'] / (ratio * c['gpu_on']) if c['gpu_on'] > 0 else 1.0
    gon, goff = c['gpu_on'] * k, c['gpu_off'] * k
    sc = (c.get('pm') or STOCK_PM) / float(STOCK_PM); sub, late = submit_us * sc, late_us * sc
    t_off, t_on = frame_time(c, c['cpu_off'], goff), frame_time(c, c['cpu_on'], gon)
    base = min(t_off, t_on)
    rows = []
    for o in c['predictor']:
        g = gain_us(o, c['removable_us'], sub, late)
        cpu_gp = c['cpu_on'] - g; gpu_gp = gon + o['e'] * micro_us
        t = base if o['name'] == 'none' else frame_time(c, cpu_gp, gpu_gp)           # never submit = the better shipped choice
        rows.append(dict(o, cpu_gain_us=g, cpu_gp=cpu_gp, gpu_gp=gpu_gp, t_gp=t, saving_us=base - t, saving_vs_on_us=t_on - t, saving_vs_off_us=t_off - t))
    best = min(rows, key=lambda r: (round(r['t_gp'], 6), r['e']))
    return dict(best, scale=round(k, 3), whatif=ratio is not None, cpu_on=c['cpu_on'], cpu_off=c['cpu_off'], gpu_on=gon, gpu_off=goff,
                removable_us=c['removable_us'], submit_us=sub, late_us=late, choice=best['name'], t_off=t_off, t_on=t_on,
                best_shipped=('off' if t_off <= t_on else 'on'), policies=rows, grid=bool(c.get('grid')),
                bound=('CPU' if c['cpu_on'] > gon * 1.1 else 'GPU' if gon > c['cpu_on'] * 1.1 else 'balanced'))


def model(runs, submit_us=800.0, late_us=250.0, micro_us=100.0, only=None, refresh_us=REFRESH_US, min_refresh=MIN_REFRESH,
          removable_frac=REMOVABLE_FRAC, whatif=True):
    cells = {}
    for r in runs:
        cfg = r['config']; k = cell_key(cfg)
        if only and only != k: continue
        cells.setdefault(k, dict(on=[], off=[]))['on' if cfg['culler'] else 'off'].append(r)
    out = {}
    for k in sorted(cells):
        c = cell_inputs(cells[k]['on'], cells[k]['off'], refresh_us, min_refresh, removable_frac)
        out[k] = dict(inputs=c, scenarios={n: estimate(c, submit_us, late_us, micro_us, ratio) for n, ratio in SCENARIOS if whatif or ratio is None})
    return out


# ---------------------------------------------------------------------------------------------------------------- report
def fmt(v, f='%.0f'): return '-' if v is None else f % v


def rng(s, scale=1e-3, f='%.1f'):
    """stat dict -> 'med [min-max]' (ms by default)"""
    if s is None or s['med'] is None: return '-'
    return (f + ' [' + f + '-' + f + ']') % (s['med'] * scale, s['min'] * scale, s['max'] * scale)


def measured_rows(m, out=print):
    """the primary table: one line per cell and culler state"""
    out('MEASURED (median [min-max] of the repeats; CPU = stock-equivalent busy + burn, GPU = busy; ready = same-frame fence ready at probe (a), virtual at the margin;')
    out('  ready@col = the same counted at collection (incl. the 0x542F0 slack), A1 = end-of-frame fence landed by the next frame\'s (a); fps and period as presented)')
    out('%-16s %-3s %2s | %-20s %-20s %-18s %-20s %5s | %-14s %-14s %-12s' %
        ('cell', 'cul', 'n', 'CPU ms', 'GPU ms', 'fps', 'period ms', 'refr', 'ready(a) %', 'ready@col %', 'A1 k0 %'))
    for k, cell in m.items():
        c = cell['inputs']; st = c['stats']
        for side in ('on', 'off'):
            cad = c['cadence'][side]; mr = median([x['mean_refreshes'] for x in cad if x])
            on = side == 'on'
            out('%-16s %-3s %2d | %-20s %-20s %-18s %-20s %5s | %-14s %-14s %-12s' % (
                k, side, c['n_' + side], rng(st['cpu_' + side]), rng(st['gpu_' + side]), rng(st['fps_' + side], 1, '%.1f'), rng(st['period_' + side]),
                fmt(mr, '%.2f'), rng(st['ready_a'], 1, '%.0f') if on else '-', rng(st['ready_a_col'], 1, '%.0f') if on else '-', rng(st['a1_k0'], 1, '%.0f') if on else '-'))


def effect_rows(m, out=print):
    out('CULLING EFFECT (differences of medians; Gc range = min_off - max_on .. max_off - min_on)')
    out('%-16s | %-30s | %-34s | %-9s %-22s %s' % ('cell', 'Gc = GPU off - on (ms)', 'Cc = culler CPU (ms)', 'fps on', 'fps off', 'measured faster'))
    for k, cell in m.items():
        c = cell['inputs']; st = c['stats']
        gr = c.get('gpu_saving_range')
        gc = '-' if gr is None else '%.1f [%.1f-%.1f]' % (c['gpu_saving_us'] / 1e3, gr[0] / 1e3, gr[1] / 1e3)
        cc = '-' if c.get('cpu_cost_us') is None else '%.1f from %s%s' % (c['cpu_cost_us'] / 1e3, c['cpu_cost_source'], ' (CONFOUNDED)' if c['cpu_cost_confounded'] else '')
        if c.get('c_sub_us') is not None: cc += ' c_sub %.1f us/draw' % c['c_sub_us']
        if c.get('c_sub_span_us') is not None: cc += ' (spans: %.1f)' % c['c_sub_span_us']
        fo, ff = st['fps_on'], st['fps_off']; win = '-'
        if fo['med'] is not None and ff['med'] is not None:
            win = 'on' if fo['med'] > ff['med'] else 'off' if ff['med'] > fo['med'] else 'tie'
            win += ' by %.1f fps%s' % (abs(fo['med'] - ff['med']), ', ranges overlap' if fo['min'] <= ff['max'] and ff['min'] <= fo['max'] else '')
        out('%-16s | %-30s | %-34s | %-9s %-22s %s' % (k, gc, cc, fmt(fo['med'], '%.1f'), fmt(ff['med'], '%.1f'), win))


def cadence_rows(m, out=print):
    out('CADENCE vs PERIOD (E2): refresh count x %.1f us vs the measured period; "grid" = VSYNC on and every run within %.2f refresh -> T is refresh-quantised'
        % (next(iter(m.values()))['inputs']['refresh_us'], CADENCE_TOL))
    out('%-16s | %-9s %-9s %-10s %-9s %-9s | %s' % ('cell', 'mean refr', 'exp ms', 'period ms', 'diff refr', 'max |d|', 'verdict'))
    for k, cell in m.items():
        c = cell['inputs']; xs = [x for x in c['cadence']['on'] + c['cadence']['off'] if x]
        if not xs: out('%-16s | no cadence data' % k); continue
        md = lambda f: median([f(x) for x in xs])
        v = ('grid: T quantised' if c['grid'] else 'MISMATCH: not on the refresh grid, T = max(cpu, gpu), not quantised' if c['vsync'] else 'VSYNC off: T = max(cpu, gpu)')
        out('%-16s | %-9.2f %-9.1f %-10.1f %+-9.2f %-9.2f | %s' % (k, md(lambda x: x['mean_refreshes']), md(lambda x: x['expected_us']) / 1e3, md(lambda x: x['period_us']) / 1e3,
                                                                  md(lambda x: x['diff_refreshes']), max(abs(x['diff_refreshes']) for x in xs), v))


def model_rows(m, out=print):
    out('MODEL of the GPU path (ms; T = frame time, quantised where the cell is on the grid; saving vs the better shipped choice, + = the GPU path wins)')
    out('%-16s %-18s %-8s %4s %5s | %6s %6s %6s | %6s %6s %5s | %7s %7s %7s' % ('cell', 'load', 'policy', 'e%', 'prec%', 'T off', 'T on', 'T gp', 'cpu gp', 'gpu gp', 'best', 'save', 'vs on', 'vs off'))
    for k, cell in m.items():
        c = cell['inputs']
        flags = []
        if c.get('removable_source'): flags.append('S_removable %.1f ms (%s)' % (c['removable_us'] / 1e3, c['removable_source']))
        s1 = next((s for s in cell['scenarios'].values() if s), None)
        if s1: flags.append('submit %.2f / late %.2f ms at pm %s' % (s1['submit_us'] / 1e3, s1['late_us'] / 1e3, fmt(c['pm'])))
        flags.append('T quantised' if c['grid'] else 'T not quantised')
        out('== %s: %s' % (k, '; '.join(flags)))
        for n, s in cell['scenarios'].items():
            lab = n if not s or not s['whatif'] else '%s x%.2f' % (n, s['scale'])
            if s is None: out('%-16s %-18s (inputs missing)' % ('', lab)); continue
            out('%-16s %-18s %-8s %4.0f %5.0f | %6.1f %6.1f %6.1f | %6.1f %6.1f %5s | %+7.1f %+7.1f %+7.1f'
                % ('', lab, s['choice'], 100 * s['e'], 100 * s['pr'], s['t_off'] / 1e3, s['t_on'] / 1e3, s['t_gp'] / 1e3, s['cpu_gp'] / 1e3, s['gpu_gp'] / 1e3, s['best_shipped'],
                   s['saving_us'] / 1e3, s['saving_vs_on_us'] / 1e3, s['saving_vs_off_us'] / 1e3))
            if n == 'measured':
                gaps = [(side, c.get('period_' + side), s['t_' + side]) for side in ('on', 'off')]
                txt = '; '.join('%s: model T %.1f vs measured period %.1f ms%s' % (side, t / 1e3, per / 1e3, ' (GAP %+.1f ms > 0.25 refresh: frames straddle refresh boundaries, T of the median is not the mean period)' % ((t - per) / 1e3)
                                if abs(t - per) > 0.25 * c['refresh_us'] else '') for side, per, t in gaps if per is not None)
                out('%-16s %-18s %s' % ('', '', txt))
            al = [r for r in s['policies'] if r['name'] == 'always']
            if al: out('%-16s %-18s %-8s %4.0f %5.0f | %6s %6s %6.1f | %6.1f %6.1f %5s | %+7.1f %+7.1f %+7.1f   (always submit)'
                       % ('', '', 'always', 100 * al[0]['e'], 100 * al[0]['pr'], '', '', al[0]['t_gp'] / 1e3, al[0]['cpu_gp'] / 1e3, al[0]['gpu_gp'] / 1e3, '',
                          al[0]['saving_us'] / 1e3, al[0]['saving_vs_on_us'] / 1e3, al[0]['saving_vs_off_us'] / 1e3))
        if any(s and s['whatif'] for s in cell['scenarios'].values()):
            out('%-16s (rows marked "what-if" rescale the measured GPU by the factor shown; they are not measurements)' % '')


def window_rows(m, out=print):
    ws = [w for cell in m.values() for w in cell['inputs']['windows'] if w['t0d_s']]
    if not ws: return
    mm = lambda f: (min(f(w) for w in ws if f(w) is not None), max(f(w) for w in ws if f(w) is not None)) if any(f(w) is not None for w in ws) else None
    t, tk, lp = mm(lambda w: w['t0d_s']), mm(lambda w: w['ticks']), mm(lambda w: w['loop_ticks'])
    out('WINDOW (%d runs): the counters cover frames x period = %.1f-%.1f s (%.0f-%.0f ticks); the bench-recorded ticks field is %s%s; the loop was asked for %s ticks'
        % (len(ws), t[0], t[1], t[0] * 30, t[1] * 30, '%d-%d' % tk if tk else '-', ('; loop ticks (window start to the end of the wait loop) %d-%d' % lp) if lp else '',
           ws[0]['window_ticks'] if ws[0]['window_ticks'] else 600))


def report(m, out=print):
    if not m: return
    measured_rows(m, out); out('')
    effect_rows(m, out); out('')
    cadence_rows(m, out); out('')
    model_rows(m, out); out('')
    window_rows(m, out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('dir'); ap.add_argument('--submit-us', type=float, default=800.0); ap.add_argument('--late-us', type=float, default=250.0)
    ap.add_argument('--micro-us', type=float, default=100.0); ap.add_argument('--removable-frac', type=float, default=REMOVABLE_FRAC)
    ap.add_argument('--refresh-us', type=float, default=REFRESH_US); ap.add_argument('--min-refresh', type=int, default=MIN_REFRESH)
    ap.add_argument('--no-whatif', action='store_true'); ap.add_argument('--json'); ap.add_argument('--cell')
    a = ap.parse_args(argv)
    runs = load_runs(a.dir)
    if not runs: print('no run JSON in %s' % a.dir); return 1
    m = model(runs, a.submit_us, a.late_us, a.micro_us, a.cell, a.refresh_us, a.min_refresh, a.removable_frac, not a.no_whatif)
    report(m)
    if a.json:
        with open(a.json, 'w') as f:
            json.dump(dict(params=dict(submit_us=a.submit_us, late_us=a.late_us, micro_us=a.micro_us, removable_frac=a.removable_frac, refresh_us=a.refresh_us,
                                       min_refresh=a.min_refresh, stock_pm=STOCK_PM), cells=m), f, indent=1, default=str)
    return 0


if __name__ == '__main__':
    sys.exit(main())
