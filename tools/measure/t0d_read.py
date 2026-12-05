#!/usr/bin/env python3
"""t0d_read.py builds/<tag>.syms [seconds] [--clock] [--live] : task 012 / 015 gov12 T0d / T0d-2 counters (src/dev/t0d.c) for ONE
scene window: pokes OCC_t0d_reset = 1 (the console clears every result at the next frame end: sums, minima, maxima,
histograms, consumers), waits <seconds>, takes ONE consistent copy (OCC_t0d_snap_req: the console copies every result at a
frame end; --live reads the live arrays like task 012 did, and builds without OCC_t0d_snap do that anyway) and prints per
frame. --clock also asks for one clock-bound check (OCC_t0d_clk_req; run it with the game paused or in a menu so the GPU is
idle). Run from mod/, through `hw.py run -- tools/measure/t0d_read.py ...` under a lease. Layout of OCC_t0d_st = the
APPEND-ONLY enum in src/dev/t0d.c (tests/emu_t0d.py checks it). Pokes (hw.py): OCC_t0d_on bits: any = points + slack, 1 consumers
+ cumulative counts (+ obj -> cull_ranges slack), 2 probe (a), 4 probe (b), 8 upside, 16 transform, 32 end-of-frame probes,
64 (task 021, gov12 M0) the culler meter pf_us[PQ_CULL] vs the wall spans of occ_fhook / occ_cull / occ_pub's restore (T_M block);
OCC_t0d_spin_us = W; OCC_t0d_margin_us (default 100); OCC_t0d_pred_lat_us (default 1000).
Stock = scaled by g_slow_pm / 1000 (busy time only for the slack; 'stock' everywhere else = native x pm / 1000).
Library (tools/measure/t0d2_bench.py, t0d2_model.py): load_syms, read_window, summarize, report."""
import sys, os, time, re, struct
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

NST = 1102                                         # task 021: + the M block (T_M = 1090, 12 words); builds before it have 1090
NST_OLD = 1090
T_SA_HIST, T_SB_HIST, T_PA, T_PB, T_UP, T_CUM, T_XF, T_LAST = 13, 29, 45, 76, 107, 127, 145, 153
T_SDA, T_SDB, T_STK, T_UP2, T_CLK, T_COL = 161, 193, 225, 229, 235, 240
T_QA, T_QB, T_EA, T_OC, T_G = 266, 266 + 228, 266 + 456, 266 + 456 + 248, 266 + 456 + 248 + 21
Q_N, E_N, OC_SZ, G_SZ = 228, 124, 21, 99
(Q_HR, Q_RF, Q_TR, Q_PRED, Q_PPH, Q_PH, Q_PP_N, Q_PP_SUM, Q_PP_MAX, Q_NV, Q_NOEST, Q_PLAT_NA) = (0, 80, 90, 94, 158, 190, 222, 223, 224, 225, 226, 227)
E_LAT_HIST, E_A1HR = 12, 44
OC_HIST = 5
G_CAD, G_BUSY_HIST, G_CPU_HIST = 14, 19, 59
T_M, M_SZ = T_G + G_SZ, 12                         # task 021: M_FRAMES M_RUN M_MTR M_GOV M_FH M_CL M_PUB M_IN M_MAX M_OFF M_COL (spare)
CONS = {1: 'occ_frame', 2: 'bsp_range', 3: 'scen_raster', 4: 'hiz_build', 5: 'cull_early', 6: 'sky_rects', 7: 'light',
        8: 'shdbox (removed task 016)', 9: 'shadow_gate', 10: 'obj_rect', 11: 'part', 12: 'decal', 13: 'fx', 14: 'ptl_pre',
        15: 'cull_ranges', 16: 'sub', 24: '<b>', 25: '<wb>', 26: '<a>', 27: '<fh>', 28: '<obj>'}
PHASE = ['before b', 'b -> a', 'a -> obj', 'after obj']
CUM_NAMES = 'windows ptris ptocc otests occl ptest pocc decn decocc ptln ptlocc fxcull shdocc rhid chid tskip vtskip'.split()
DC_PH = ['WB', 'SKY', 'PREP', 'OBJ', 'BSP1', 'FLR', 'LGT', 'DC1', 'SHD', 'DC2', 'SPL', 'P1', 'P2', 'P3', 'P4', 'TRS', 'P6', 'FXP',
         'TR1', 'WAT', 'TR2', 'FOG', 'POST', 'SCPA', 'SCPB', 'PRES']


def load_syms(p):
    """name -> address: the C module's OCC_<name> (as <name>) from the .syms, every asm symbol of the .map (g_*, set_*, tl_dc_*);
    the C names win a clash"""
    A = {}
    mp = os.path.splitext(p)[0] + '.map'
    if os.path.exists(mp):
        for l in open(mp):
            m = re.match(r'\s+([0-9A-Fa-f]+)\s+([0-9A-Fa-f]+)\s+(\w+)$', l)
            if m: A[m.group(3)] = int(m.group(2), 16)
    for l in open(p):
        m = re.match(r'OCC_(\w+)\s+equ\s+0x([0-9a-f]+)', l)
        if m: A[m.group(1)] = int(m.group(2), 16)
    return A


syms = load_syms


class PRIO:
    """console access through prof_run (hw.py run --): peek in 1 KB pieces, u32 read / write"""
    def __init__(s):
        import prof_run as PR
        s.PR = PR
    def peek(s, a, n):
        out = b''
        while len(out) < n:
            k = min(1024, n - len(out)); out += s.PR.peek(a + len(out), k)
        return out
    def r32(s, a): return struct.unpack('<I', s.peek(a, 4))[0]
    def w32(s, a, v): s.PR.w32(a, v)


def pct(a, b): return round(100.0 * a / b, 2) if b else None
def fmt_d(a, b): return None if a is None or b is None else round(a - b, 2)
def avg(a, b): return round(float(a) / b, 2) if b else None


def read_window(io, A, secs=None, clock=False, snap=True, sleep=time.sleep, on_snap=None):
    """(optional reset + wait) then ONE consistent read: dict(d = t0d_st words, cons, seq, on, spin, margin, pred, pm)"""
    if secs is not None:
        io.w32(A['t0d_reset'], 1)
        if clock: io.w32(A['t0d_clk_req'], 1)
        sleep(secs)
    snapped = False
    if snap and 't0d_snap' in A:
        io.w32(A['t0d_snap_req'], 1)
        for _ in range(40):                         # served at the next frame end (a menu / loading screen may take longer)
            if io.r32(A['t0d_snap_req']) == 0: snapped = True; break
            sleep(0.25)
        if not snapped: snap = False
        elif on_snap: on_snap()                      # called right after the snapshot's acknowledgement (before the bulk reads)
    nm = 't0d_snap' if snapped else 't0d_st'
    nst = NST if 't0d_msp_begin' in A else NST_OLD    # (the M block only exists from task 021)
    d = list(struct.unpack('<%dI' % nst, io.peek(A[nm], 4 * nst)))
    cons = list(struct.unpack('<128I', io.peek(A[nm + '_cons' if snapped else 't0d_cons'], 512)))
    n_seq = io.r32(A['t0d_snap_seqn' if snapped else 't0d_seqn'])
    seq = list(struct.unpack('<32I', io.peek(A['t0d_snap_seq' if snapped else 't0d_seq'], 128)))[:n_seq]
    return dict(d=d, cons=cons, seq=seq, snapped=snapped, on=io.r32(A['t0d_on']), spin=io.r32(A['t0d_spin_us']),
                margin=io.r32(A['t0d_margin_us']), pred=io.r32(A['t0d_pred_lat_us']) if 't0d_pred_lat_us' in A else None,
                pm=io.r32(A['g_slow_pm']) if 'g_slow_pm' in A else 1000)


def hist(h, n):
    return ' '.join('%d' % (100.0 * x / n + 0.5) if n else '-' for x in h)


# ---------------------------------------------------------------------------------------------------------------- summary
def probe_sum(d, o, vp, margin):
    p = d[o:o + 31]; coll = p[2] + p[3] + p[5]
    return dict(issued=p[0], skipped=p[1], uncollected=p[8], ready=p[2], spun=p[3], late=p[5], landed=p[6], never=p[7], clock=p[14],
                direct_pct=pct(p[2], coll), lat_n=p[9], lat_avg_us=avg(p[10], p[9]), lat_max_us=p[11],
                vready=p[12], vlate=p[13], vready_pct=pct(p[12], p[12] + p[13]), vready_pct_col=pct(vp[0], vp[0] + vp[1]))


def culled_pcts(cu):
    """culled share, % (hidden / tested), from the T_CUM block cu = [frames, windows, ptris, ptocc, otests, occl, ptest, pocc, decn, decocc, ptln, ptlocc ..]:
    level triangles ptocc / ptris, objects occl / otests, parts pocc / ptest, decals decocc / decn, particles ptlocc / ptln. Before task 020 every pair was
    shifted one counter down (tris = ptris / windows = 309400 %, objects = otests / ptocc = 8 %): JSONs of that time are recomputed from their raw `st`."""
    return dict(tris_pct=pct(cu[3], cu[2]), objects_pct=pct(cu[5], cu[4]), parts_pct=pct(cu[7], cu[6]), decals_pct=pct(cu[9], cu[8]),
                particles_pct=pct(cu[11], cu[10]))


def q_sum(d, o):
    q = d[o:o + Q_N]; out = dict(nv=q[Q_NV], noest=q[Q_NOEST], plat_na=q[Q_PLAT_NA])
    if not q[Q_NV]: return out
    R, L = q[Q_HR:Q_HR + 40], q[Q_HR + 40:Q_HR + 80]
    out['headroom'] = [dict(ms=b, n=R[b] + L[b], ready=R[b], late=L[b], ready_pct=pct(R[b], R[b] + L[b])) for b in range(40) if R[b] + L[b]]
    out['refresh'] = {n: dict(ready=q[Q_RF + n], late=q[Q_RF + 5 + n], ready_pct=pct(q[Q_RF + n], q[Q_RF + n] + q[Q_RF + 5 + n]))
                      for n in range(5) if q[Q_RF + n] + q[Q_RF + 5 + n]}
    rr, rl, lr, ll = q[Q_TR:Q_TR + 4]
    out['transitions'] = dict(RR=rr, RL=rl, LR=lr, LL=ll, p_ready_after_ready=pct(rr, rr + rl), p_ready_after_late=pct(lr, lr + ll))
    pred = []
    for h in range(16):
        yr, yl, nr, nl = q[Q_PRED + 4 * h:Q_PRED + 4 * h + 4]; tot = yr + yl + nr + nl
        pred.append(dict(h_ms=h, yes_ready=yr, yes_late=yl, no_ready=nr, no_late=nl, submit_pct=pct(yr + yl, tot),
                         precision_pct=pct(yr, yr + yl), hit_pct=pct(yr + nl, tot), recall_pct=pct(yr, yr + nr), n=tot))
    out['predictor'] = pred
    out['pp'] = dict(avg_us=avg(q[Q_PP_SUM], q[Q_PP_N]), max_us=q[Q_PP_MAX],
                     ready_pct_by_bin=[pct(q[Q_PPH + b], q[Q_PPH + b] + q[Q_PPH + 16 + b]) for b in range(16)],
                     n_by_bin=[q[Q_PPH + b] + q[Q_PPH + 16 + b] for b in range(16)])
    out['phase'] = dict(ready_pct_by_bin=[pct(q[Q_PH + b], q[Q_PH + b] + q[Q_PH + 16 + b]) for b in range(16)],
                        n_by_bin=[q[Q_PH + b] + q[Q_PH + 16 + b] for b in range(16)])
    return out


def e_sum(d, k):
    e = d[T_EA + k * E_N:T_EA + (k + 1) * E_N]
    out = dict(name=('gm_post', 'after Present')[k], issued=e[0], skipped=e[1], a1_n=e[2], a1_ready=e[3], c1_n=e[4], c1_ready=e[5],
               c2_n=e[6], c2_ready=e[7], never=e[8], a1_pct=pct(e[3], e[2]), c1_pct=pct(e[5], e[4]), c2_pct=pct(e[7], e[6]),
               lat_n=e[9], lat_avg_us=avg(e[10], e[9]), lat_max_us=e[11], lat_hist=list(e[E_LAT_HIST:E_LAT_HIST + 32]))
    R, L = e[E_A1HR:E_A1HR + 40], e[E_A1HR + 40:E_A1HR + 80]
    out['a1_headroom'] = [dict(ms=b, n=R[b] + L[b], ready_pct=pct(R[b], R[b] + L[b])) for b in range(40) if R[b] + L[b]]
    return out


def summarize(w):
    """derived numbers of one window (JSON-able): what t0d2_bench writes into every run and t0d2_model reads"""
    d, pm = w['d'], max(w['pm'], 1000); f = pm / 1000.0; n, nb = d[0], d[1]
    c = d[T_COL:T_COL + 26]; g = d[T_G:T_G + G_SZ]; cu = d[T_CUM:T_CUM + 18]; o = d[T_OC:T_OC + OC_SZ]
    s = dict(frames=n, frames_b=nb, pm=pm, margin_us=w['margin'], spin_us=w['spin'], pred_lat_us=w['pred'], t0d_on=w['on'], snapped=w['snapped'])
    s['slack_a'] = dict(native_us=avg(d[8], n), wall_us=avg(d[7], n), stock_us=avg(d[T_STK], n), min_us=d[11],
                        plus_collect_stock_us=avg(c[3], c[0]))
    s['culler_fh'] = dict(native_us=avg(d[6], n), stock_us=avg(d[6] * f, n))        # a -> fh: the culler's CPU raster at occ_fhook (d[6] = T_FH_N native us; d[5] = T_FH_W is wall, already slowed)
    s['probe_a'] = probe_sum(d, T_PA, c[6:8], w['margin'])
    s['probe_b'] = probe_sum(d, T_PB, c[8:10], w['margin'])
    s['q_a'] = q_sum(d, T_QA); s['q_b'] = q_sum(d, T_QB)
    s['eof'] = [e_sum(d, 0), e_sum(d, 1)]
    s['obj_to_cull_ranges'] = dict(n=o[0], native_us=avg(o[2], o[0]), stock_us=avg(o[3], o[0]), wall_us=avg(o[1], o[0]), min_us=o[4],
                                   hist=list(o[OC_HIST:OC_HIST + 16]))
    gv = g[1]; gc = g[11] + g[12] + g[13]
    s['g'] = dict(frames=g[0], valid=gv, busy_us=avg(g[2], gv), span_us=avg(g[3], gv), pp_us=avg(g[4], gv), hy_us=avg(g[5], gv),
                  period_us=avg(g[7], g[6]), fps=round(1e6 * g[6] / g[7], 2) if g[7] else None,
                  cpu_stock_us=avg(g[9], g[8]), cpu_native_us=avg(g[10], g[8]),
                  cpu_bound_pct=pct(g[11], gc), gpu_bound_pct=pct(g[12], gc), balanced_pct=pct(g[13], gc),
                  cadence=list(g[G_CAD:G_CAD + 5]), busy_hist=list(g[G_BUSY_HIST:G_BUSY_HIST + 40]), cpu_hist=list(g[G_CPU_HIST:G_CPU_HIST + 40]))
    cf = cu[0]
    s['culled'] = dict(frames=cf, per_frame={k: avg(v, cf) for k, v in zip(CUM_NAMES, cu[1:])}, **culled_pcts(cu))
    m = d[T_M:T_M + M_SZ] if len(d) >= T_M + M_SZ else None
    if m and m[0]:                                   # task 021: the culler meter (t0d_on bit 64); t0d2_model reads sum.culler_cpu
        mf = m[0]; span = m[4] + m[5] + m[6] + m[2] - m[7]
        s['culler_cpu'] = dict(frames=mf, run_frames=m[1], native_us=avg(m[2], mf), stock_us=avg(m[2] * f, mf), gov_native_us=avg(m[3], mf),
                               max_native_us=m[8], span_native_us=avg(span, mf), fh_us=avg(m[4], mf), cull_us=avg(m[5], mf), pub_us=avg(m[6], mf),
                               inside_us=avg(m[7], mf), collection_us=avg(m[10], mf), meter_vs_span_pct=pct(m[2], span), off_frames_nonzero=m[9])
    return s


# ---------------------------------------------------------------------------------------------------------------- report
def report(w, secs=None, out=print):
    d, pm = w['d'], w['pm']; f = max(pm, 1000) / 1000.0
    n, nb = d[0], d[1]
    cons, seq = w['cons'], w['seq']
    pf = lambda v, m=None: v / float(m if m is not None else n) if (m if m is not None else n) else 0.0
    P = out
    P('t0d_on 0x%x  W %d us  margin %d us  slow %d pm (x%.2f)  %s: %d frames (first window), %d with b%s'
      % (w['on'], w['spin'], w['margin'], pm, f, ('%.0f s window' % secs) if secs is not None else 'window', n, nb,
         '  (snapshot)' if w['snapped'] else '  (live read)'))
    P('slack (a)       native %6.0f us  wall %6.0f us  stock %6.0f us (busy x%.2f + waits %.0f)  min %d us'
      % (pf(d[8]), pf(d[7]), pf(d[T_STK]), f, pf(d[T_STK + 2]), d[11]))
    c = d[T_COL:T_COL + 26]
    P('slack (a)+0x542F0 native %6.0f us  stock %6.0f us  min %d us (Halo collection %.0f us/frame counted as slack)'
      % (pf(c[2], c[0]), pf(c[3], c[0]), c[4], pf(c[1], c[0])))
    P('slack (b)       native %6.0f us  wall %6.0f us  stock %6.0f us (waits b->a %.0f)  min %d us; +0x542F0 stock %.0f'
      % (pf(d[10], nb), pf(d[9], nb), pf(d[T_STK + 1], nb), pf(d[T_STK + 3], nb), d[12], pf(c[5], nb)))
    P('b -> a native %5.0f wall %5.0f us | wb -> a wall %5.0f us | culler a -> fh native %5.0f wall %5.0f us'
      % (pf(d[3], nb), pf(d[2], nb), pf(d[4]), pf(d[6]), pf(d[5])))
    P('hist %% (128 us bins, native)  a: %s' % hist(d[T_SA_HIST:T_SA_HIST + 16], n))
    P('                     a+0x542F0: %s' % hist(c[10:26], c[0]))
    P('                              b: %s' % hist(d[T_SB_HIST:T_SB_HIST + 16], nb))
    margin, spin = w['margin'], w['spin']
    for nm, o, sd, vp, qo in (('(a) 0x732', T_PA, T_SDA, c[6:8], T_QA), ('(b) 0x733', T_PB, T_SDB, c[8:10], T_QB)):
        p = d[o:o + 31]; coll = p[2] + p[3] + p[5]
        if not p[0] and not p[1]: continue
        P('probe %s: issued %d skipped %d uncollected %d | at collection: ready %d (%.1f%%) spun-ready %d (avg %.0f us) late %d '
          '(landed by Present %d, never %d) | clock check %d' % (nm, p[0], p[1], p[8], p[2], pf(100.0 * p[2], coll), p[3],
          pf(p[4], p[3]), p[5], p[6], p[7], p[14]))
        P('          latency avg %.0f us max %d us | VIRTUAL ready (margin %d, W %d) %.1f%% (%d / %d); with 0x542F0 %.1f%%' % (
          pf(p[10], p[9]), p[11], margin, spin, pf(100.0 * p[12], p[12] + p[13]), p[12], p[12] + p[13],
          pf(100.0 * vp[0], vp[0] + vp[1])))
        h = d[sd:sd + 32]; tot = sum(h)
        P('          stock slack + W - latency, 64 us bins from -1024 (bin 0 incl. never): %s' % hist(h, tot))
        P('          ready rate by margin: ' + '  '.join('%d us %.1f%%' % (m, 100.0 * sum(h[(m + 1024 + 63) // 64:]) / tot if tot else 0)
                                                     for m in (0, 50, 100, 150, 200, 300)))
        P('          latency hist %% (128 us): %s' % hist(p[15:31], p[9]))
        report_q(d, qo, P)
    u, u2 = d[T_UP:T_UP + 20], d[T_UP2:T_UP2 + 6]
    if any(u):
        P('upside chunks/frame: tested %.1f all-hidden %.1f (%.0f tris) | us in all-hidden %.1f (stock %.1f) of %.1f tested | '
          'frustum-only all-hidden %.1f (%.1f us, excluded) | rdtsc overhead %d cyc subtracted'
          % (pf(u[0]), pf(u[1]), pf(u[2]), pf(u[3]), pf(u[3]) * f, pf(u[4]), pf(u2[0]), pf(u2[1]), u2[5]))
        for k, nm in enumerate(('objects', 'parts', 'decals')):
            v = u[5 + 5 * k:10 + 5 * k]
            P('  %-8s/frame: tested %.1f hidden %.1f (frustum %.1f, %.1f us excluded) | us hidden %.1f (stock %.1f) of %.1f'
              % (nm, pf(v[0]), pf(v[1]), pf(v[2]), pf(u2[2 + k]), pf(v[3]), pf(v[3]) * f, pf(v[4])))
        tot = pf(u[3]) + sum(pf(u[8 + 5 * k]) for k in range(3))
        P('  M4 upside total %.0f us native = %.0f us stock (gate >= 300)' % (tot, tot * f))
    cu = d[T_CUM:T_CUM + 18]
    if cu[0]:
        P('culled per frame (%d published): ' % cu[0] + ' '.join('%s %.1f' % (k, v / float(cu[0])) for k, v in zip(CUM_NAMES, cu[1:])))
        P('  culled share: level triangles %s%% objects %s%% parts %s%% decals %s%% particles %s%%'
          % tuple(summarize(w)['culled'][k] for k in ('tris_pct', 'objects_pct', 'parts_pct', 'decals_pct', 'particles_pct')))
    x = d[T_XF:T_XF + 8]
    if x[0]:
        P('transform/frame: ranges %.1f tris %.0f idx %.0f verts bsp %.0f scen %.0f | %.0f us native = %.0f us stock (max %d native)'
          % tuple([pf(v, x[0]) for v in x[1:7]] + [pf(x[6], x[0]) * f, x[7]]))
    k = d[T_CLK:T_CLK + 5]
    if k[0] or k[4]:
        s32 = lambda v: v - (1 << 32) if v >= 1 << 31 else v
        P('clock bound: runs %d inside %d timeouts %d | last ts - g0 %d, g1 - ts %d ticks (both >= 0: reports use PTIMER)'
          % (k[0], k[1], k[4], s32(k[2]), s32(k[3])))
    P('last frame us: pre %d culler %d slack a %d b %d | latency a %d b %d | transform %d | tsc/us %d' % tuple(d[T_LAST:T_LAST + 8]))
    for e in summarize(w)['eof']:
        if e['issued'] or e['skipped']:
            P('end-of-frame probe %s: issued %d skipped %d | ready at (a) of the next frame %s%% (%d / %d), at its collection %s%% (%d / %d), '
              'two frames later %s%% (%d / %d), never %d | latency avg %s max %s us'
              % (e['name'], e['issued'], e['skipped'], e['a1_pct'], e['a1_ready'], e['a1_n'], e['c1_pct'], e['c1_ready'], e['c1_n'],
                 e['c2_pct'], e['c2_ready'], e['c2_n'], e['never'], e['lat_avg_us'], e['lat_max_us']))
            P('    latency hist (1 ms bins) %%: %s' % hist(e['lat_hist'][:16], e['lat_n']))
            if e['a1_headroom']:
                P('    ready at (a) by headroom (ms: n, %%): ' + ' '.join('%d:%d/%s' % (r['ms'], r['n'], r['ready_pct']) for r in e['a1_headroom']))
    oc = summarize(w)['obj_to_cull_ranges']
    if oc['n']:
        P('slack obj -> first cull_ranges: %d frames, native %.0f us, stock %.0f us, wall %.0f us, min %d us (of %d collection frames); hist %% (128 us): %s'
          % (oc['n'], oc['native_us'], oc['stock_us'], oc['wall_us'], oc['min_us'], n, hist(oc['hist'], oc['n'])))
    mc = summarize(w).get('culler_cpu')
    if mc:
        P('culler meter (bit 64, %d frames, %d with a culler window): meter %s us/frame native (stock %s; max %d), pf_us[PQ_CULL] %s | spans: fhook %s '
          '(minus 0x542F0 %s) + cull %s + undo %s + tests elsewhere %s = %s us -> meter = %s%% of the spans (M0 gate: 95-105) | OFF frames with a meter: %d'
          % (mc['frames'], mc['run_frames'], mc['native_us'], mc['stock_us'], mc['max_native_us'], mc['gov_native_us'], mc['fh_us'], mc['collection_us'],
             mc['cull_us'], mc['pub_us'], fmt_d(mc['native_us'], mc['inside_us']), mc['span_native_us'], mc['meter_vs_span_pct'], mc['off_frames_nonzero']))
    gs = summarize(w)['g']
    if gs['frames']:
        P('per frame: GPU busy %s us (span %s, pp %s, upscale %s; %d / %d frames with an estimate) | CPU (busy + burn) %s us (native %s) | period %s us = %s fps'
          % (gs['busy_us'], gs['span_us'], gs['pp_us'], gs['hy_us'], gs['valid'], gs['frames'], gs['cpu_stock_us'], gs['cpu_native_us'],
             gs['period_us'], gs['fps']))
        P('   class: CPU-bound %s%% GPU-bound %s%% balanced %s%% | cadence frames by refresh count (?, 1, 2, 3, 4): %s'
          % (gs['cpu_bound_pct'], gs['gpu_bound_pct'], gs['balanced_pct'], gs['cadence']))
    rows = [(i, [cons[p * 32 + i] for p in range(4)]) for i in sorted(CONS) if any(cons[p * 32 + i] for p in range(4))]
    if rows:
        P('consumers: frames seen per phase (%s)' % ' / '.join(PHASE))
        for i, v in rows: P('  %2d %-12s %s' % (i, CONS[i], ' '.join('%6d' % x for x in v)))
        P('last frame order: ' + ' '.join('%s@%d' % (CONS.get(s & 31, s & 31), s >> 8) for s in seq))


def report_q(d, qo, P):
    q = q_sum(d, qo)
    if not q.get('headroom'):
        if q['nv']: P('          joint: %d verdict frames, none with a GPU busy estimate' % q['nv'])
        return
    P('          verdict frames %d (no estimate %d, no previous latency %d)' % (q['nv'], q['noest'], q['plat_na']))
    P('          ready by GPU headroom at submit (ms: n / %%): ' + ' '.join('%d:%d/%s' % (r['ms'], r['n'], r['ready_pct']) for r in q['headroom']))
    P('          ready by the frame\'s refresh count (n: frames / %%): ' + ' '.join('%d:%d/%s' % (n_, r['ready'] + r['late'], r['ready_pct']) for n_, r in sorted(q['refresh'].items())))
    t = q['transitions']
    P('          transitions R->R %d R->L %d L->R %d L->L %d | P(ready | previous ready) %s%%, P(ready | previous late) %s%%'
      % (t['RR'], t['RL'], t['LR'], t['LL'], t['p_ready_after_ready'], t['p_ready_after_late']))
    P('          pp_us avg %s max %d | ready%% by vblank phase (1/16 refresh): %s' % (q['pp']['avg_us'], q['pp']['max_us'],
      ' '.join('-' if v is None else '%d' % v for v in q['phase']['ready_pct_by_bin'])))
    P('          predictor (previous latency < pred_lat, headroom >= h ms): h: submit%% precision%% hit%%')
    P('            ' + ' | '.join('%d: %s %s %s' % (r['h_ms'], r['submit_pct'], r['precision_pct'], r['hit_pct']) for r in q['predictor'][::3]))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    A = load_syms(args[0]); secs = float(args[1]) if len(args) > 1 else 30
    w = read_window(PRIO(), A, secs, clock='--clock' in sys.argv, snap='--live' not in sys.argv)
    report(w, secs)


if __name__ == '__main__':
    main()
