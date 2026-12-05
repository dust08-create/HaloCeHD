#!/usr/bin/env python3
"""shd_camo_arm_job_082.py BUILD [--scene battle1] [--tick 45] [--reps 3] [--dry-run] - issue #82 (child of #6, follows #79): the 16-bit SHADOW BATCH (shb_on = 1)
and Halo's ACTIVE-CAMO snapshot coexist on hardware. Rig = outcome_check_job's frozen pan pose (game paused, frames still drawn).
Camo (#51 recipe, D-proc-75, docs/modules/dev.md): poke cm_req = 1 -> at the next Present Halo's own cheat body 0x109A80 runs (amount 1.0, flags 0x10). It is
granted BEFORE the pan with the game PAUSED (game_speed 0: nothing ticks, so the marines stay near the player; hardware 11-29: the toggle and pictures ran ticking and most had walked off; --no-pause / --no-grant-first), TRACED (cm_on, flags + amount, g_camo_* sample) after the toggle, after the pan stop and after the
settle (result.json 'trace' shows where an amount falls), and REFRESHED right before every camo-on capture through cm_req ONLY (the unit fields are never written: a field write does not give camo): flags on and amount < 0.9 ->
grant 'decayed' (cm_req off, 12 Presents, on); fields gone -> off/on or on. camo_raw = the state BEFORE the refresh, camo_pre / camo_post = after / after the shot. If
the state after a refresh is not flag 0x10 + amount > 0.9, the grant is redone once (--no-escalate disables this). The first toggle waits for a player unit
(cm_req is dropped without one). Before the pan: pictures camo off / on; engaged = state flag 0x10 + amount > 0.9 AND >= --camo-px pixels differ, else rc 5.
CAMO IS PROVEN BY STATE + SEE-THROUGH PIXELS ONLY: g_camo_present / snapshot_done / snapshot_count (0x2E3591/92/94) stayed 0 on hardware while the weapon was visibly see-through,
so they are logged per arm ('not a draw signal') and never judged.
Arms (all on one pose; each arm: cfg -> refresh camo -> counters over 8 Presents -> frame time (Halo fa windows, >= 3) -> camo sampling -> screenshot).
PREFLIGHT (after the freeze + settle, before the arms): one shadows-off vs one stock shot below --mask-top rows must differ >= --gate-px, else rc 4 at once:
  ref_off   stock shadows, camo OFF (the see-through reference)        off       shadows OFF, camo on (the footprint base)
  stock_i   stock shadows, camo on  } i = 0 .. reps-1, interleaved      batch_i   batch (shb_on 1, shb_f1 --f1), camo on  }  (drift cancels)
Effect gate after stock_0: shadows OFF vs stock must differ >= --gate-px, else the scene is invalid (rc 4).
Verdict (rc): 0 ok | 3 exception | 4 gate (shadows off vs stock < --gate-px below --mask-top rows, or an empty footprint) | 5 camo not drawn (state not flag 0x10 + amount > 0.9, or see-through px < --camo-px for the pre-pan pair or any arm vs ref_off) | 6 batch counters
  (REQ > 0 and REQ == RND, DEM 0, DROP 0, batched windows > 0 in every batch arm) | 7 crash file | 8 footprint IoU batch-vs-stock below the stock-vs-stock control
  minus --iou-tol | 10 frame time source short (an arm with fewer than --ft-min-windows Halo fa windows; no fallback) | 9 frame time above stock (median fa_frame_us of >= 3 windows per arm, the first --ft-skip stock and batch arms dropped as warm-up, mean of the rest, tolerance max(--ft-tol, the stock spread)). rc = the first failing class; all failures are in result.json.
Output telemetry/outcome/shb082_<tag>_<time>/: result.json, shots/*, pics/{stock_camo_off,stock_camo_on,batch_camo_on,camo_mask,footprint_off_minus_stock_x4}.png.
--dry-run: parse + print the arm plan and the cited addresses, touch nothing (no console, no imports of hw / numpy). Every poke is undone in a finally."""
import argparse, glob, json, os, struct, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in ('tools', os.path.join('tools', 'aa_eval'), os.path.join('tools', 'measure')): sys.path.insert(0, os.path.join(MOD, _p))

# every address here has a row in re/names.tsv (g_camo_*, players_data, object_header_data, cheat_active_camouflage_body: unit +0x1B4 flags, +0x32C amount)
A_PLAYERS, A_OBJECTS = 0x2FAD28, 0x2FC6AC
A_CAMO = 0x2E3591                       # g_camo_present (u8), +1 g_camo_snapshot_done (u8), +3 = 0x2E3594 g_camo_snapshot_count (u32)
U_FLAGS, U_AMOUNT = 0x1B4, 0x32C
RC_OK, RC_EXC, RC_GATE, RC_CAMO, RC_BATCH, RC_CRASH, RC_IOU, RC_FT, RC_FTSRC = 0, 3, 4, 5, 6, 7, 8, 9, 10
U32 = lambda b: struct.unpack('<I', bytes(b)[:4])[0]


def build_parser():
    ap = argparse.ArgumentParser(prog='shd_camo_arm_job_082.py', description=__doc__.split('\n')[0])
    ap.add_argument('build'); ap.add_argument('--scene', default='battle1', help='must show character shadows: battle1 (footprint 2,602-2,652 px at tick 45, #79 run 174938); b30_battle had 3-9 px at tick 45 (11-29); plain b30 beach has none'); ap.add_argument('--tick', type=int, default=45)
    ap.add_argument('--reps', type=int, default=4, help='stock / batch captures each; --ft-skip of them are warm-up for the frame time, >= 3 must remain')
    ap.add_argument('--ft-skip', type=int, default=1, help='first N stock and batch arms are excluded from the frame-time mean (warm-up)')
    ap.add_argument('--fp-thr', type=float, default=0.04, help='footprint = pixels darker than the shadows-off picture by more than this (0..1, median 5)')
    ap.add_argument('--no-pause', action='store_true', help='do not pause the game before the pre-pan toggle and pictures')
    ap.add_argument('--f1', type=int, default=0, help='shb_f1 mitigation for the batch arm'); ap.add_argument('--tag', default='x')
    ap.add_argument('--gate-px', type=int, default=200); ap.add_argument('--camo-px', type=int, default=5000, help='min see-through px, camo-off vs camo-on stock')
    ap.add_argument('--iou-tol', type=float, default=0.05); ap.add_argument('--ft-tol', type=float, default=0.02); ap.add_argument('--ft-sec', type=float, default=14.0, help='minimum frame-time window per arm; it runs on until >= --ft-min-windows Halo windows closed (cap --ft-max)')
    ap.add_argument('--ft-min-windows', type=int, default=3); ap.add_argument('--ft-max', type=float, default=40.0)
    ap.add_argument('--camo-n', type=int, default=20, help='g_camo_* samples per arm (logged only: NOT a draw signal, hardware 11-29)'); ap.add_argument('--cm-wait', type=int, default=12, help='Presents after a cm_req (>= 10)')
    ap.add_argument('--mask-top', type=int, default=300, help='footprint rows above this are ignored (sky / HUD)'); ap.add_argument('--no-escalate', action='store_true')
    ap.add_argument('--no-grant-first', action='store_true', help='skip the grant and the pictures before the pan (the trace then starts at after_pan)')
    ap.add_argument('--dry-run', action='store_true', help='print the plan, touch nothing')
    return ap


def plan(a):
    arms = [('ref_off', 'stock', False), ('off', 'off', True)]
    for i in range(a.reps): arms += [('stock_%d' % i, 'stock', True), ('batch_%d' % i, 'batch', True)]
    return arms


# ------------------------------------------------------------------------------------------------ camo (pure over a backend: peek / poke / waitp)
def unit_addr(be):
    try:
        pla, ola = U32(be.peek(A_PLAYERS, 4)), U32(be.peek(A_OBJECTS, 4))
        if not pla or not ola: return None
        pt, ot = U32(be.peek(pla + 0x34, 4)), U32(be.peek(ola + 0x34, 4))
        for k in range(4):
            salt = struct.unpack('<H', be.peek(pt + k * 0xD4, 2))[0]; h = U32(be.peek(pt + k * 0xD4 + 0x34, 4))
            if not salt or h == 0xFFFFFFFF: continue
            return U32(be.peek(ot + (h & 0xFFFF) * 12 + 8, 4)) or None
    except Exception as e:
        return None
    return None


def camo_state(be):
    u = unit_addr(be)
    if not u: return {'error': 'no player unit', 'on': False, 'amount': 0.0}
    fl = U32(be.peek(u + U_FLAGS, 4)); am = struct.unpack('<f', be.peek(u + U_AMOUNT, 4))[0]
    return {'unit': hex(u), 'flags': hex(fl), 'amount': am, 'on': bool(fl & 0x10) and am > 0, 'good': bool(fl & 0x10) and am > 0.9}


SAMPLE_NAP = 0.03


def camo_sample(be, n=20, nap=None):
    """g_camo_present / done / snapshot count: LOGGED ONLY. On hardware 11-29 they stayed 0 while the weapon was visibly see-through: not a draw signal"""
    nap = SAMPLE_NAP if nap is None else nap; mx, pres, done = 0, 0, 0
    for _ in range(n):
        b = bytes(be.peek(A_CAMO, 8)); pres |= b[0]; done |= b[1]; mx = max(mx, U32(b[3:7])); time.sleep(nap)
    return {'max_count': mx, 'present': pres, 'done': done}


def toggle(be, a): be.poke('OCC_cm_req', '01000000'); be.waitp(a.cm_wait)


def wait_unit(be, tries=40):
    """cm_req is dropped while no player has a unit (src/dev/camo.c cm_frame): wait for the unit before the first toggle"""
    for _ in range(tries):
        if camo_state(be).get('unit'): return
        be.waitp(3)
    raise RuntimeError('no player unit after %d tries: cm_req would be dropped' % tries)


def grant(be, a, force=False):
    """make the camo ON through cm_req ONLY (Halo's cheat body 0x109A80); the unit fields are never written (a field write does not give camo, D-proc-75).
    Returns (method, state): kept | decayed (flags on, amount < 0.9: off, then on) | toggle_off_on | toggle_on"""
    st = camo_state(be)
    if not force and st['good']: return 'kept', st
    on = U32(be.peek_sym('OCC_cm_on', 4))
    if on: toggle(be, a); toggle(be, a); how = 'decayed' if (st['on'] and not force) else 'toggle_off_on'
    else: toggle(be, a); how = 'toggle_on'
    return how, camo_state(be)


def ensure_camo_off(be, a):
    if U32(be.peek_sym('OCC_cm_on', 4)): toggle(be, a)
    return camo_state(be)


# ------------------------------------------------------------------------------------------------ the arms
def preflight(be, a, top, log=print):
    """right after the freeze + settle, before any arm: ONE shadows-off shot vs ONE stock shot, below --mask-top rows; under --gate-px -> rc 4 now (console minutes are scarce)"""
    pf = top['preflight'] = {}
    for name, cfg in (('pre_off', 'off'), ('pre_stock', 'stock')):
        pf[name] = {'cfg': cfg}; be.cfg(cfg, a); be.waitp(14); pf[name]['shot'] = be.shot(name)
    top['preflight_px'] = px = be.diff_px(pf['pre_off'], pf['pre_stock'], a.mask_top)
    log('PREFLIGHT shadows off vs stock px (rows >= %d)' % a.mask_top, px, flush=True)
    if px is None or px < a.gate_px:
        log('PREFLIGHT FAIL: %s px < %d: too few shadows in this pose, stopping before the arms (try --tick / --scene)' % (px, a.gate_px), flush=True); return RC_GATE
    return RC_OK


def counters_delta(c0, c1):
    d = lambda k, i: (c1[k][i] - c0[k][i]) & 0xFFFFFFFF
    return {'mm_req': d('mm', 0), 'mm_kept': d('mm', 1), 'mm_dem': d('mm', 2), 'mm_drop': d('mm', 3), 'mm_rnd': d('mm', 8), 'rndmax': c1['mm'][9], 'H': c1['mm'][7],
            'shb_win': d('shb', 0), 'shb_stock_win': d('shb', 1), 'shb_probed': d('shb', 4)}


def capture_arm(be, a, name, cfg, camo, log=print, row=None):
    row = {} if row is None else row; row.update(cfg=cfg, camo=camo)
    be.cfg(cfg, a); be.waitp(14)
    row['camo_raw'] = camo_state(be)                                                      # BEFORE the refresh: what the game left us
    if camo:
        how, st = grant(be, a); row['grant'] = how
    else: st = ensure_camo_off(be, a)
    row['camo_pre'] = st
    c0 = be.ctr(); row['presents'] = be.waitp(8); c1 = be.ctr(); row['d'] = counters_delta(c0, c1)
    row['ft'] = be.frame_time(a.ft_sec)
    if camo:
        if not st['good'] and not a.no_escalate:                                  # the toggle did not leave flag 0x10 + amount > 0.9: redo it once
            how, st = grant(be, a, force=True); row['grant'] = how + '+escalated'; row['camo_pre'] = st; be.waitp(8)
        row['camo_sample'] = camo_sample(be, a.camo_n)                            # logged only, not a draw signal
    row['shot'] = be.shot(name)
    row['camo_post'] = camo_state(be)
    log(name, json.dumps({k: row[k] for k in ('grant', 'camo_pre', 'camo_sample', 'd') if k in row}, default=str), 'ft_ms', row['ft'].get('ms'), 'windows', row['ft'].get('fa_windows'), flush=True)
    return row


def run_arms(be, a, log=print, top=None):
    top = {} if top is None else top; top.setdefault('rows', {}); rc = RC_OK
    for name, cfg, camo in plan(a):
        row = top['rows'][name] = {}; capture_arm(be, a, name, cfg, camo, log, row)        # the row is in top BEFORE it is filled: an exception keeps what was read
        if name == 'stock_0':
            top['gate_px'] = be.diff_px(top['rows']['off'], row, a.mask_top); log('GATE shadows off vs stock px', top['gate_px'], flush=True)
            if top['gate_px'] is None or top['gate_px'] < a.gate_px:
                log('GATE FAIL: shadows OFF vs ON differ by %s px (< %d): scene invalid, stopping' % (top['gate_px'], a.gate_px), flush=True); return top, RC_GATE
    return top, rc


# ------------------------------------------------------------------------------------------------ verdict (pure)
def mean(xs): xs = list(xs); return sum(xs) / len(xs) if xs else None


def verdict(top, a, crashes=()):
    """list of (rc, text) failures from the rows (+ top['iou'], top['camo_px'] from analyse); empty = pass"""
    R, f = top.get('rows', {}), []
    camo_rows = [n for n, r in R.items() if r['camo']]
    if top.get('pre_pan_engaged') is False: f.append((RC_CAMO, 'camo never engaged before the pan: state %s' % top.get('pre_pan_camo_state')))
    if top.get('pre_pan_camo_px') is not None and top['pre_pan_camo_px'] < a.camo_px: f.append((RC_CAMO, 'pre-pan picture camo off vs on differs by only %d px (< %d)' % (top['pre_pan_camo_px'], a.camo_px)))
    for n in camo_rows:
        r = R[n]
        if 'camo_post' not in r: continue                                                  # arm cut short by an exception: rc 3 already says so
        for k in ('camo_pre', 'camo_post'):
            if not r[k].get('good'): f.append((RC_CAMO, '%s: %s camo state not on with amount > 0.9: %s' % (n, k, r[k])))     # state + see-through pixels prove camo; g_camo_* do not
    for n, px in (top.get('camo_px_arm') or {}).items():
        if px < a.camo_px: f.append((RC_CAMO, '%s: see-through only %d px vs the camo-off picture (< %d)' % (n, px, a.camo_px)))
    for n, r in R.items():
        if not n.startswith('batch_') or 'd' not in r: continue
        d = r['d']
        if not (d['mm_req'] > 0 and d['mm_req'] == d['mm_rnd'] and d['mm_dem'] == 0 and d['mm_drop'] == 0 and d['shb_win'] > 0):
            f.append((RC_BATCH, '%s: REQ %d RND %d DEM %d DROP %d batched windows %d' % (n, d['mm_req'], d['mm_rnd'], d['mm_dem'], d['mm_drop'], d['shb_win'])))
    if crashes: f.append((RC_CRASH, 'crash files: %s' % list(crashes)))
    iou, fpx = top.get('iou'), top.get('fp_px')
    sfp = [v for n, v in (fpx or {}).items() if n.startswith('stock_')]
    if sfp and max(sfp) < a.gate_px: f.append((RC_GATE, 'footprint empty: stock shadows darken only %s px vs shadows off (< %d): too few shadows in frame, IoU not judged' % (sorted(sfp), a.gate_px)))
    elif iou and iou.get('control') is not None and iou.get('test') is not None and iou['test'] < iou['control'] - a.iou_tol:
        f.append((RC_IOU, 'footprint IoU batch-vs-stock %.3f below the stock-vs-stock control %.3f - %.2f' % (iou['test'], iou['control'], a.iou_tol)))
    short = [n for n, r in R.items() if n.startswith(('stock_', 'batch_')) and 'ft' in r and (r['ft'].get('ms') is None or r['ft'].get('fa_windows', a.ft_min_windows) < a.ft_min_windows)]
    if short: f.append((RC_FTSRC, 'frame time: fewer than %d Halo fa windows (no fallback) in %s: %s' % (a.ft_min_windows, short, {n: R[n]['ft'].get('fa_windows') for n in short})))
    st = [R[n]['ft'].get('ms') for n in R if n.startswith('stock_') and 'ft' in R[n]][a.ft_skip:]; bt = [R[n]['ft'].get('ms') for n in R if n.startswith('batch_') and 'ft' in R[n]][a.ft_skip:]
    if short: top['ft_summary'] = {'note': 'frame time not judged: arms without enough windows', 'short': short}
    elif None not in st + bt and len(st) >= 3 and len(bt) >= 3:
        ms, mb = mean(st), mean(bt); tol = max(a.ft_tol, (max(st) - min(st)) / ms)
        top['ft_summary'] = {'stock_ms': round(ms, 3), 'batch_ms': round(mb, 3), 'tol': round(tol, 4), 'stock_used': st, 'batch_used': bt, 'skipped_warmup': a.ft_skip}
        if mb > ms * (1 + tol): f.append((RC_FT, 'frame time batch %.2f ms > stock %.2f ms (tol %.1f %%)' % (mb, ms, tol * 100)))
    elif len(st) < 3: top['ft_summary'] = {'note': 'fewer than 3 captures after the warm-up skip, frame time not judged'}
    return f


# ------------------------------------------------------------------------------------------------ pictures
def analyse(out, top, a):
    import numpy as np
    from PIL import Image, ImageFilter
    R = top['rows']
    def med(n): return np.asarray(Image.open(os.path.join(out, R[n]['shot'])).convert('L').filter(ImageFilter.MedianFilter(5))).astype(float) / 255
    im = {n: med(n) for n in R}; pics = os.path.join(out, 'pics'); os.makedirs(pics, exist_ok=True)
    fp = {}
    for n in R:
        if n in ('off', 'ref_off'): continue
        m = (im['off'] - im[n]) > a.fp_thr; m[:a.mask_top] = False; fp[n] = m
    iou = lambda x, y: float((x & y).sum()) / max(1, int((x | y).sum()))
    stocks = [n for n in fp if n.startswith('stock_')]; batches = [n for n in fp if n.startswith('batch_')]
    ctl = {'%s__%s' % (x, y): round(iou(fp[x], fp[y]), 3) for i, x in enumerate(stocks) for y in stocks[i + 1:]}
    tst = {'%s__%s' % (x, y): round(iou(fp[x], fp[y]), 3) for x in stocks for y in batches}
    top['iou'] = {'control_pairs': ctl, 'test_pairs': tst, 'control': min(ctl.values()) if ctl else None, 'test': min(tst.values()) if tst else None}
    top['fp_px'] = {n: int(m.sum()) for n, m in fp.items()}
    cm = np.abs(im['ref_off'] - im['stock_0']) > 0.06; cm[:a.mask_top] = False; top['camo_px'] = int(cm.sum())
    top['camo_px_arm'] = {}
    for n in R:
        if n.startswith(('stock_', 'batch_')): d = np.abs(im['ref_off'] - im[n]) > 0.06; d[:a.mask_top] = False; top['camo_px_arm'][n] = int(d.sum())
    pa, pb = top.get('pre_pan_shot_off'), top.get('pre_pan_shot_on')
    if pa and pb and os.path.isfile(os.path.join(out, pa)) and os.path.isfile(os.path.join(out, pb)):
        ld = lambda q: np.asarray(Image.open(os.path.join(out, q)).convert('L').filter(ImageFilter.MedianFilter(5))).astype(float) / 255
        d = np.abs(ld(pa) - ld(pb)) > 0.06; d[:a.mask_top] = False; top['pre_pan_camo_px'] = int(d.sum())
    png = lambda arr, n: Image.fromarray(arr).save(os.path.join(pics, n))
    for src, dst in (('ref_off', 'stock_camo_off'), ('stock_0', 'stock_camo_on'), ('batch_0', 'batch_camo_on')):
        if src in R: Image.open(os.path.join(out, R[src]['shot'])).convert('RGB').save(os.path.join(pics, dst + '.png'))
    png((cm * 255).astype('uint8'), 'camo_mask.png'); png((np.clip(np.clip(im['off'] - im['stock_0'], 0, 1) * 4, 0, 1) * 255).astype('uint8'), 'footprint_off_minus_stock_x4.png')
    return top


# ------------------------------------------------------------------------------------------------ the console (real backend; the tests use a fake with the same methods)
class Console:
    def __init__(s, a, out):
        import geaa_accept_job as GA, hw, outcome_check_job as O
        s.GA, s.hw, s.O, s.out, s.a = GA, hw, O, out, a; s.orig, s.extra, s.hm = {}, [], None; s.t0 = time.time()
        s.rel = 'mod/telemetry/outcome/%s' % os.path.basename(out)
        tok = hw.acquire('pm', task='082 %s' % a.tag, ttl=3600); s.tok = tok['token'] if isinstance(tok, dict) else hw.TOKEN
        os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', s.tok; hw.OWNER, hw.TOKEN = 'pm', s.tok
        s.rig = None
    def setup(s, hooks=None, log=print):
        h = dict({'pre_pan': lambda: None, 'post_pan': lambda: None, 'post_settle': lambda: None}, **(hooks or {}))
        a, GA, O, hw = s.a, s.GA, s.O, s.hw
        log('ensure_build', hw.ensure_build(a.build), flush=True)
        s.rig = rig = O.JobRig(s.rel, s.out, a.build)
        sc_all = O.jload(GA.SCENES); sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(a.scene) or {}))
        rd, _ = GA.route_hrec(sc_all['paths'], 'pan_only'.split(','), a.tick / 30.0 + 1.0)
        O.base_pokes(rig, s.orig); s.sw = O.shadow_switches(rig)
        s.poke('OCC_arena_on', '01'); s.poke('g_res_pending', '03000000'); time.sleep(8)
        rig.goto(a.scene, sc, 32); rig.upload('oc206.inp', rd); O.base_pokes(rig, s.orig)
        s.poke('OCC_arena_on', '01'); s.poke('g_res_pending', '03000000')
        h['pre_pan'](); start = rig.freeze_pan('oc206.inp', a.tick); h['post_pan'](); rig.settle_frozen(); h['post_settle']()
        for k, v in (('OCC_shb_rmax', '04'), ('OCC_shb_rmax_m', '03'), ('OCC_shb_f1', '00'), ('OCC_shb_on', '00')): s.poke(k, v)
        O.wait_presents(rig, 30)
        return {'start_tick': start, 'switches': {k: {'addr': v[0], 'value': v[1], 'note': v[-1]} for k, v in s.sw.items()}, 'orig': s.orig}
    def peek(s, addr, n): return bytes(s.O.peek(s.rig, addr, n))
    def peek_sym(s, sym, n): return s.peek(s.hw._resolve(sym)[0], n)
    def poke(s, sym, hx): return s.O.poke_addr(s.rig, sym, hx)
    def poke_addr(s, addr, hx): return s.O.poke_addr(s.rig, addr, hx)
    def waitp(s, n): return s.O.wait_presents(s.rig, n)
    def cfg(s, kind, a):
        O, ns = s.O, argparse.Namespace(module='shadows')
        if kind == 'off': O.apply_cfg(s.rig, ns, 'off', s.orig, s.sw, s.extra); s.poke('OCC_shb_on', '00')
        else:
            O.apply_cfg(s.rig, ns, 'normal', s.orig, s.sw, s.extra)
            s.poke('OCC_shb_f1', '%02x' % (a.f1 if kind == 'batch' else 0)); s.poke('OCC_shb_on', '01' if kind == 'batch' else '00')
    def ctr(s):
        r = [(k, s.hw._resolve(sy)[0], n) for k, sy, n in (('mm', 'OCC_mm_st', 0x7C), ('shb', 'OCC_shb_st', 0x54))]      # ONE batched read (#71)
        g = s.rig.con._call(s.rig.hw._peek_many, [(ad, n) for _, ad, n in r], 1024, True)
        return {k: list(struct.unpack('<%dI' % (n // 4), g[ad])) for k, ad, n in r}
    def frame_time(s, sec):
        """Halo-side frame time: the fa window counters (hw.fa_decode, as edgeaa_job.time_phase). Polls for --ft-sec and on until --ft-min-windows windows closed (cap --ft-max).
        ms = median window frame_us / 1000, None when too few windows (the verdict fails loudly, no fallback). Presents / wall is LOGGED ONLY: the console is paced (~38 ms)
        against a 27.5 ms Halo frame, so it hides cost."""
        rig, a, p0, t0, ws, err = s.rig, s.a, s.rig.con.presents(), time.monotonic(), [], None
        try: last = rig.u32('pf_win')
        except Exception as e: last, err = None, repr(e)
        while True:
            el = time.monotonic() - t0
            if el >= a.ft_max or (el >= sec and len(ws) >= a.ft_min_windows) or (last is None and el >= sec): break
            time.sleep(0.25)
            if last is None: continue
            try:
                wn = rig.u32('pf_win')
                if wn != last: last = wn; ws.append(rig.hw.fa_decode(lambda sym, n: rig.con.u32s(sym, n))['window']['frame_us'])
            except Exception as e: err = repr(e); last = None
        n, wall = rig.con.presents() - p0, time.monotonic() - t0
        r = {'presents': n, 'wall_s': round(wall, 3), 'ms_per_present_logged_only': round(1000 * wall / n, 3) if n else None, 'fa_frame_us': ws, 'fa_windows': len(ws), 'fa_err': err}
        w = sorted(x for x in ws if x)
        r['ms'] = round(w[len(w) // 2] / 1000.0, 3) if len(w) >= a.ft_min_windows else None; r['ms_src'] = 'fa_frame_us median'
        return r
    def shot(s, name): return s.O.shot_copy(s.rig, s.out, name)
    def diff_px(s, ra, rb, mask_top=0):
        g = s.O.load_diff(s.out, ra, rb); return int(g[4][mask_top:].sum()) if g else None          # rows above mask_top are the telemetry text (it changes every frame)
    def pause_game(s): return s.rig.pause()
    def finish(s, cm_wait, log=print):
        rig, O, top = s.rig, s.O, {}
        if s.hw.JOB_END: s.hw.DEADLINE = s.hw.JOB_END            # a failed step may have used the soft deadline up: restore and release must still be sent
        try:
            if U32(s.peek_sym('OCC_cm_on', 4)): O.wait_presents(rig, cm_wait); s.poke('OCC_cm_req', '01000000'); O.wait_presents(rig, cm_wait); top['cm_on_restored'] = U32(s.peek_sym('OCC_cm_on', 4))
        except Exception as e: log('camo restore failed', e, flush=True)
        for sy, h in (('OCC_shb_on', '00'), ('OCC_shb_f1', '00'), ('OCC_shb_rmax', '04'), ('OCC_shb_rmax_m', '03'), ('OCC_gown_chk', '00000000'), ('OCC_arena_on', '00'), ('g_res_pending', '03000000')):
            try: s.poke(sy, h)
            except Exception as e: log('restore', sy, 'failed', e, flush=True)
        try: top['restore'] = O.restore(rig, s.orig, s.extra, log)
        except Exception as e: log('restore failed', e, flush=True)
        try: time.sleep(8); log('release', s.hw.release('pm', s.tok), flush=True)
        except Exception as e: log('release failed', e, flush=True)
        top['crashes'] = [os.path.basename(c) for c in glob.glob(os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'telemetry', 'crash_*.txt')) if os.path.getmtime(c) > s.t0]
        return top


def main(argv=None, console=None, do_analyse=True):
    a = build_parser().parse_args(argv)
    if a.dry_run:
        print('DRY RUN (no console): build %s scene %s tick %d reps %d' % (a.build, a.scene, a.tick, a.reps))
        for n, cfg, camo in plan(a): print('  arm %-8s shadows=%-5s camo=%s' % (n, cfg, 'on (refreshed before capture)' if camo else 'off'))
        print('  then PREFLIGHT: shadows off vs stock below row %d must differ >= %d px, else rc 4 before any arm' % (a.mask_top, a.gate_px))
        print('  first step (unless --no-grant-first): game paused (unless --no-pause), picture camo off, toggle, camo field + g_camo_* trace (logged only), picture camo on, BEFORE the pan / freeze')
        print('  addresses: players %#x objects %#x g_camo_present %#x (+1 done, +3 count); unit +%#x flags +%#x amount; symbols OCC_cm_req OCC_cm_on OCC_mm_st OCC_shb_st OCC_shb_on OCC_shb_f1' % (A_PLAYERS, A_OBJECTS, A_CAMO, U_FLAGS, U_AMOUNT))
        return 0
    out = os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'telemetry', 'outcome', 'shb082_%s_%s' % (a.tag, time.strftime('%Y%m%d-%H%M%S'))); os.makedirs(out, exist_ok=True)
    be = console or Console(a, out); top = {'build': a.build, 'args': vars(a), 'rows': {}}; rc = RC_OK; fin = {}
    try:
        top['trace'] = trace = []
        def snap(label): trace.append({'label': label, 'cm_on': U32(be.peek_sym('OCC_cm_on', 4)), 'state': camo_state(be), 'sample': camo_sample(be, a.camo_n)}); print('TRACE', trace[-1], flush=True)
        def pre_pan():
            if a.no_grant_first: return
            if not a.no_pause:                                                           # nothing may tick during the toggle and the pictures: the marines would walk off
                try: be.pause_game(); top['pre_pan_paused'] = True
                except Exception as e: top['pre_pan_paused'] = 'FAILED %r' % e; print('pause failed', e, flush=True)
            wait_unit(be); snap('before_toggle'); top['pre_pan_shot_off'] = be.shot('pre_pan_camo_off')          # owner 11-29: the very first evidence, before any pan / freeze
            top['grant_first'] = grant(be, a)[0]; be.waitp(8); snap('after_toggle'); top['pre_pan_shot_on'] = be.shot('pre_pan_camo_on')
            top['pre_pan_camo_state'] = trace[-1]['state']; top['pre_pan_engaged'] = bool(trace[-1]['state'].get('good'))
            print('PRE-PAN camo engaged:', top['pre_pan_engaged'], flush=True)                # the game is paused here; the trace then shows where the amount falls (pan -> settle -> each arm)
        top['setup'] = be.setup({'pre_pan': pre_pan, 'post_pan': lambda: snap('after_pan'), 'post_settle': lambda: snap('after_settle')}); rc = preflight(be, a, top)
        if rc == RC_OK: _, rc = run_arms(be, a, top=top)
    except Exception as e:
        import traceback; traceback.print_exc(); top['error'] = repr(e); rc = RC_EXC
    finally:
        try: fin = be.finish(a.cm_wait)
        except Exception as e: print('finish failed', e, flush=True); fin = {'finish_error': repr(e)}
    top.update(fin)
    if rc == RC_OK and do_analyse:
        try: analyse(out, top, a)
        except Exception as e:
            import traceback; traceback.print_exc(); top['analyse_error'] = repr(e); rc = RC_EXC
    if rc == RC_OK or fin.get('crashes'):
        try: fails = verdict(top, a, fin.get('crashes', ()))
        except Exception as e: fails = []; top['verdict_error'] = repr(e); rc = RC_EXC
        top['failures'] = [{'rc': c, 'why': w} for c, w in fails]
        if fails and rc == RC_OK: rc = fails[0][0]
    top['rc'] = rc
    with open(os.path.join(out, 'result.json'), 'w') as fh: json.dump(top, fh, indent=1, default=str)
    print(json.dumps({k: top.get(k) for k in ('gate_px', 'camo_px', 'iou', 'ft_summary', 'failures', 'crashes', 'rc')}, indent=1, default=str)); print('out', out)
    return rc


if __name__ == '__main__': sys.exit(main())
