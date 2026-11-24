#!/usr/bin/env python3
"""emu_geaa_stress.py - task 105: the emulator side of the GEAA acceptance gate - the pool / convert / spike class the owner hit on the first S-HYB
playtest (HW 11-15, b30: cyan "not resident" boxes, outlines flickering while parts load, new objects slow to get lines, 114K-185K failed
conversions, ~12K evictions, SEAM hook spikes to 102 ms in "rest") caught WITHOUT hardware. Task 102's fixes must pass it; main before 102 fails.
usage: emu_geaa_stress.py build.xbe build.map        (a telem build: the pool cap poke seam_pkb; run_all suite geaa_stress)

The fixture world is emu_gpu.py's (Halo's real D3D, the SEAM model path, the S-HYB section of task 100 with its virtual clock): this file runs
emu_gpu.py's S-HYB section alone (EMU_GPU_ONLY=seam EMU_SEAM_ONLY=100) and, through ONE hook line spliced in at the end of that section (before
`for h_ in h100: mu.hook_del(h_)`; emu_gpu.py itself is not edited), runs its own stress phases with that section's helpers. If the anchor
moves, this test FAILS saying so (update ANCHOR). The checks before the hook are emu_gpu's own (task 100); this file's verdict is its own.

The b30-like working set (thresholds: tools/measure/geaa_accept_thresholds.json "emu_stress"):
  - 40 rigid parts in view ~85 % of the frames each (tables age into the LRU), the pool cap set so their CPU tables fill ~85 % of it: the
    S-CPU set fits, S-CPU tables + S-HYB edge VBs together do NOT (the HW pool both kinds need exceeded the cap);
  - 400 cold part records without tables (HW: sem_all holds the map's thousands; every eviction scan walks them);
  - NEW objects appearing: 21 further parts enter the view during the phases (one every 8-12 frames, two at once at a "corner") and stay;
  - stream latency: asynchronous .smm reads held PENDING for LAT frames (FSX amode 'pend'), so a part whose table was written and evicted
    streams back late (counted; on a build whose writer commits nothing in the fixture no read is issued and the item is noted).
Phases on the virtual clock (2 cycles per instruction at 733 MHz): S-CPU (warm) -> forced S-HYB -> S-CPU again. Per phase and in total:
conversions / failed (CFAIL) / refused up front (CREF, 102) / evictions (tables + VBs) / pool refusals (PFULL), the frame's SEAM cost
(max, median), BLANK = a part that had data (a model with a table or VB) in its last drawn frame and has none now while in view (the owner's
flicker), WAIT = frames from a new part's first appearance until it has data (the no-AA / cyan time), stream reads issued / their latency."""
import json, os, re, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
EMU_GPU = os.path.join(HERE, 'emu_gpu.py')
ANCHOR = '            for h_ in h100: mu.hook_del(h_)\n'
HOOK = '            __GEAA_STRESS__(globals(), locals())\n'
TH = json.load(open(os.path.join(ROOT, 'tools', 'measure', 'geaa_accept_thresholds.json')))['emu_stress']
fails, ran = [], []


def check(name, ok, info=''):
    print('  %-84s %s %s' % (name, 'OK' if ok else 'FAIL', info), flush=True)
    if not ok: fails.append(name)
    return ok


class _Done(Exception): pass


def stress(G, L):
    """the stress phases, with emu_gpu's S-HYB section scope (G its globals, L seam064's locals at the end of the task 100 block)"""
    ran.append(1)
    N = dict(G); N.update(L)
    mu, r, w, mem, SMS, NM32, scall, S, TEL = (N[k] for k in ('mu', 'r', 'w', 'mem', 'SMS', 'NM32', 'scall', 'S', 'TEL'))
    mesh, CAM0, mats, ctx, sh, f32, fr100, setpath, vt100, VT32 = (N[k] for k in ('mesh', 'CAM0', 'mats', 'ctx', 'sh', 'f32', 'fr100', 'setpath', 'vt100', 'VT32'))
    shc, SHN, sr, FSX, MOD = N['shc'], N['SHN'], N['sr'], N['FSX'], N['MOD']
    print('---- task 105: GEAA stress field (b30-like working set over the pool cap, new objects, stream latency)', flush=True)
    if not TEL or 'OCC_seam_pkb' not in S:
        check('105 stress: a telem build (the pool cap poke seam_pkb)', False, 'not a telem build'); raise _Done()
    import random
    rq = random.Random(105)
    hc = lambda k: shc(k) if k in SHN else 0
    # the field: 40 steady parts (mesh slots 64..103, the upper map: only task 072's big meshes use it, not run here), 21 new ones (104..124)
    steady, arrive = [], []
    for k in range(64, 125):
        m = mesh(k, 8 + (k * 5) % 13, 6 + (k * 3) % 7, amp=0.08)
        d = 6.0 + 18.0 * rq.random(); sc = 0.6 + 0.8 * rq.random()
        pos = [CAM0[0][0] + d, CAM0[0][1] + d * rq.uniform(-0.4, 0.4), CAM0[0][2] + d * rq.uniform(-0.2, 0.15)]
        (steady if k < 104 else arrive).append((m['part'], sc, pos))
    tiny = mesh(63, 4, 3, amp=0.0)                                   # (slot 63; cold record headers in the free slots 125..126, 0x80 apart)
    COLD = MOD + 0x7E0000; NCOLD = min(int(TH.get('cold_records', 400)), 0x20000 // 0x80)
    hdr = mem(tiny['part'], 0x68)
    COLDA = [COLD + 0x80 * j for j in range(NCOLD)]
    for a_ in COLDA: mu.mem_write(a_, hdr)
    def put(part, sc, pos, k):
        mu.mem_write(mats, struct.pack('<13f', *[f32(x) for x in [sc, 1, 0, 0, 0, 1, 0, 0, 0, 1] + pos]))
        mu.mem_write(ctx + 0xAC, struct.pack('<4f', *pos, 1.15 * sc)); w(SMS('g_sem_datum'), MOD + 0x3000 + 0x1A4 * (k % 2000))
        scall(SMS('occ_scen_part'), ctx, part, sh)
    def field(vis, new, cold=None):
        def f():
            for i, (p, sc, pos) in enumerate(steady):
                if vis[i]: put(p, sc, pos, i)
            for i, (p, sc, pos) in enumerate(new): put(p, sc, pos, 200 + i)
            if cold is not None:
                for j in range(cold, min(NCOLD, cold + 100)): put(COLDA[j], 0.3, [CAM0[0][0] + 30.0, CAM0[0][1], CAM0[0][2]], 400 + j)
        return f
    setpath(1); scall(NM32['sem_reset']); w(SMS('seam_pkb'), 0); vbb0 = hc('VBB')   # (VBB is a gauge sem_reset does not zero: deltas)
    ALL = [1] * len(steady)
    for c in range(0, NCOLD, 100): fr100(field(ALL, [], cold=c))     # the cold records (seen once, no table: tiny parts far away)
    for _ in range(4): fr100(field(ALL, []))
    live = r(SMS('sem_live')); tblk = r(SMS('sem_tblk'))
    cap = max(tblk, (live * 100 // int(TH.get('cpu_set_pct_of_cap', 85)) + 0xFFFF) & ~0xFFFF)
    w(SMS('seam_pkb'), cap >> 10)
    print('  105 field: %d steady parts, %d new to come, %d cold records (%d records in all); S-CPU working set %d KB live, pool cap %d KB'
          % (len(steady), len(arrive), NCOLD, r(SMS('sem_count')), live >> 10, cap >> 10), flush=True)
    # stream latency: asynchronous reads held pending LAT frames
    LAT = int(TH.get('stream_latency_frames', 6)); amode0 = FSX.amode; FSX.amode = 'pend'; ages = []
    def io_tick():
        ages[:] = [a + 1 for a in ages] + [0] * (len(FSX.pending) - len(ages))
        n = sum(1 for a in ages if a >= LAT)
        if n: FSX.complete(n); del ages[:n]
    seen, blank_log = {}, []
    st_all = {'arrived': 0}
    synchronous = 'OCC_seam_skip' in S
    skip_errors, pending_builds, skipped_frames = [], [], []
    def phase(name, path, nfr, arrivals_at):
        setpath(path)
        b = dict(conv=hc('CONV'), cfail=hc('CFAIL'), cref=hc('CREF'), hev=hc('EVICT'), ev=sr('EVICT'), pf=sr('PFULL'), aiss=sr('AISS'), build=sr('BUILD'))
        us, blank, nores, prev = [], 0, 0, {}
        for fi in range(nfr):
            while arrivals_at and arrivals_at[0] <= fi:
                arrivals_at.pop(0)
                if st_all['arrived'] < len(arrive): st_all['arrived'] += 1
            new = arrive[:st_all['arrived']]
            vis = [1 if rq.random() < 0.85 else 0 for _ in steady]
            shed0 = sr('SHED')
            vt100(lambda: fr100(field(vis, new))); us.append(VT32['n'] * 2 / 733.0); io_tick()
            fb = r(SMS('sem_frame')); cur = {}; missing = 0
            for i in range(r(fb)):
                base = fb + 12 + 48 * i; model = r(base + 24); cur[r(base)] = model != 0
                missing += not model
                if model and r(model + 40) == 6: pending_builds.append((name, fi, model))
            if synchronous:
                skipped = r(SMS('seam_skip')); skipped_frames.append(skipped)
                expected = missing + sr('SHED') - shed0
                if skipped != expected: skip_errors.append((name, fi, skipped, expected))
                if r(SMS('sem_bqn')): pending_builds.append((name, fi, 'queue'))
            fno = seen.setdefault('_f', 0); seen['_f'] = fno + 1
            for pa, ok in cur.items():
                if not ok and prev.get(pa): blank += 1; blank_log.append((name, fi, hex(pa)))
                if not ok: nores += 1
                e = seen.setdefault(pa, {'first': fno, 'data': None})
                if ok and e['data'] is None: e['data'] = fno
            prev = cur
        s_us = sorted(us)
        o = dict(frames=nfr, conv=hc('CONV') - b['conv'], cfail=hc('CFAIL') - b['cfail'], cref=hc('CREF') - b['cref'],
                 evict=(sr('EVICT') - b['ev']) + (hc('EVICT') - b['hev']), pfull=sr('PFULL') - b['pf'], builds=sr('BUILD') - b['build'],
                 streams=sr('AISS') - b['aiss'], max_us=round(s_us[-1]), median_us=round(s_us[len(s_us) // 2]), blank=blank, nores=nores, used_kb=r(SMS('sem_live')) >> 10,
                 vb_kb=(hc('VBB') - vbb0) >> 10)
        print('  105 %-7s %s' % (name, ' '.join('%s %s' % kv for kv in o.items())), flush=True)
        return o
    try:
        A = phase('S-CPU', 1, int(TH.get('frames_cpu', 40)), [10, 22])
        Bp = phase('S-HYB', 2, int(TH.get('frames_hyb', 90)), [5, 15, 25, 25, 37, 48, 60, 70, 81])
        Cp = phase('S-CPU2', 1, int(TH.get('frames_cpu', 40)), [6, 16, 28])
        D = phase('S-HYB2', 2, int(TH.get('frames_hyb2', 40)), [5, 5, 15, 22, 30, 36, 38])
    finally:
        FSX.complete(); FSX.amode = amode0
    new_parts = [p for p, _, _ in arrive[:st_all['arrived']]]
    waits = [((seen[p]['data'] if seen[p]['data'] is not None else seen['_f']) - seen[p]['first']) for p in new_parts if p in seen]
    never = sum(1 for p in new_parts if p in seen and seen[p]['data'] is None)          # (still waiting at the end: its wait so far is in waits)
    print('  105 new parts: %d arrived, frames until data (lines) %s, never got data %d; blank events %s' % (len(new_parts), waits, never, blank_log[:8]), flush=True)
    T = TH
    hyb = [Bp, D]; allp = [A, Bp, Cp, D]
    check('105 stress valid: S-HYB conversions happened under pressure and the cap was below what both kinds need',
          sum(p['conv'] for p in hyb) > 0 and cap < live + (len(steady) + len(arrive)) * 4096, [(p['conv'], p['vb_kb']) for p in hyb])
    check('105 no failure storm: failed conversions <= %s per frame in the S-HYB phases (refusals up front are cheap and fine)' % T['conv_fail_per_frame_max'],
          all(p['cfail'] <= T['conv_fail_per_frame_max'] * p['frames'] for p in hyb), [p['cfail'] for p in hyb])
    check('105 no pool-refusal storm: PFULL <= %s per frame in every phase' % T['pool_refused_per_frame_max'],
          all(p['pfull'] <= T['pool_refused_per_frame_max'] * p['frames'] for p in allp), [p['pfull'] for p in allp])
    check('105 bounded evictions: tables + edge VBs evicted <= %s per frame in the S-HYB phases and the switch back (the unused kind), <= %s in the warm S-CPU phase (its set fits)'
          % (T['evict_per_frame_hyb_max'], T['evict_per_frame_cpu_max']),
          all(p['evict'] <= T['evict_per_frame_hyb_max'] * p['frames'] for p in (Bp, Cp, D)) and A['evict'] <= T['evict_per_frame_cpu_max'] * A['frames'],
          [p['evict'] for p in allp])
    check('105 never blank: a part that had its data keeps it while in view (no flicker / cyan box after lines), every phase',
          all(p['blank'] == 0 for p in allp), ([p['blank'] for p in allp], blank_log[:4]))
    if synchronous:
        # Owner 11-16 / task 114gc: a whole build fits now, or this frame skips AA; there is no future completion deadline.
        # Preserve wait diagnostics above, but verify the explicit skip and no-partial-build contract instead of eventual admission.
        check('105 new objects obey same-frame admission: skipped records counted every frame, no partial build or queue survives',
              bool(waits) and sum(skipped_frames) > 0 and not skip_errors and not pending_builds
              and not any(n in NM32 for n in ('sem_bjrun', 'sem_bstep', 'sems_bstep', 'sem_bjs')),
              (sum(skipped_frames), skip_errors[:4], pending_builds[:4], 'budget-skipped new parts: %d' % never))
    else:
        check('105 new objects get lines fast: every new part has data within %d frames of appearing' % T['new_part_wait_frames_max'],
              bool(waits) and max(waits) <= T['new_part_wait_frames_max'], (waits, 'still waiting at the end: %d' % never))
    spk = [p['max_us'] - p['median_us'] for p in allp]
    check('105 no housekeeping spike: in every S-HYB / switch-back phase the worst frame over the phase median <= the warm S-CPU phase\'s (%d us, its own builds) + %d us'
          % (spk[0], T['spike_over_ref_us_max']), max(spk[1:]) <= spk[0] + T['spike_over_ref_us_max'], ('max - median per phase', spk))
    check('105 switching back is cheap: S-CPU2 rebuilds / restreams at most the new parts + %d' % T['switch_back_builds_slack'],
          Cp['builds'] + Cp['streams'] <= 3 + T['switch_back_builds_slack'], (Cp['builds'], Cp['streams']))
    if sum(p['streams'] for p in allp) == 0: print('  105 note: no .smm stream read was issued in the fixture (the writer committed nothing): stream latency not exercised on this build')
    # Task 185: exercise the REAL hook around a D3D draw, with the same
    # cumulative counter updates as w10_end -> gw_book (no new wait hook).
    check('185 wait telemetry is present in TELEM', 'OCC_seam_wait' in S)
    if 'OCC_seam_wait' in S:
        setpath(1)
        for _ in range(4): fr100(field(ALL, []))
        ptr = SMS('gpu_wait_src'); oldptr = r(ptr); w(ptr, S['g_gw_gpu'])
        oldcv = r(SMS('cv0_on')); w(SMS('cv0_on'), 1)
        def reset185():
            w(SMS('seam_cmd'), r(SMS('seam_cmd')) | 8); scall(SMS('seam_frame'))
        read185 = lambda: struct.unpack('<41I', mem(SMS('seam_wait'), 41 * 4))
        ht, cpi = N['_HT'], N['HOST_CPI']
        # Exact integer microseconds at 733 ticks/us AND whole host-clock steps.
        cycles = cpi * 733 * 5; wait_us = cpi * 5
        hit = []; culler185 = [False]
        def wait185(uc, ad, sz, ud):
            if hit: return
            hit.append(ad)
            wc = cycles // 2 if culler185[0] else cycles
            w(S['g_gw_w10'], r(S['g_gw_w10']) + wc)
            w(S['g_gw_gpu'], r(S['g_gw_gpu']) + wc)
            if culler185[0]:
                w(SMS('cull_time'), r(SMS('cull_time')) + cycles)
                w(SMS('cull_time') + 4, r(SMS('cull_time') + 4) + wc)
            # Match both fixture clocks: unpatched rdtsc and se_tsc's INT 80.
            ht.n += cycles // cpi; VT32['base'] += cycles
        try:
            reset185(); vt100(lambda: fr100(field(ALL, []))); base185 = read185()
            reset185()
            # Wrap the cumulative source during this wait; unrelated prior waits
            # are outside the hook and must not be charged to it.
            w(S['g_gw_gpu'], 0xFFFFFF00); w(S['g_gw_w10'], 0xFFFFFF00)
            hook185 = mu.hook_add(N['UC_HOOK_CODE'], wait185, begin=0x1842D0, end=0x1842D0)
            try: vt100(lambda: fr100(field(ALL, [])))
            finally: mu.hook_del(hook185)
            got185 = read185()
            check('185 simulated W10 inside the GEAA draw lands once in wait, with u32 wrap and unrelated prior waits excluded',
                  len(hit) == 1 and got185[0:3] == (1, 1, wait_us) and got185[5] == got185[6] == wait_us,
                  (hit, wait_us, got185[:9]))
            check('185 hook compute excludes the injected wait; same-frame wait buckets attribute it to rigid draw',
                  got185[3] == got185[4] - got185[5] and abs(got185[3] - base185[3]) < 1000
                  and got185[9 + 16 + 2 + 10] == wait_us,
                  (base185[:9], got185[:9], got185[25:]))
            check('185 culler work outside the hook is not subtracted from GEAA; no culler wait overlaps this draw',
                  r(SMS('seam_culler') + 9 * 4) == r(SMS('seam_culler') + 10 * 4) == 0
                  and r(SMS('seam_culler') + 12 * 4) == got185[3])
            # Model a completed nested culler scope: half CPU, half the SAME
            # GPU wait already in the hook. Only CPU leaves compute a second time.
            reset185(); hit.clear(); culler185[0] = True
            hook185 = mu.hook_add(N['UC_HOOK_CODE'], wait185, begin=0x1842D0, end=0x1842D0)
            try: vt100(lambda: fr100(field(ALL, [])))
            finally: mu.hook_del(hook185)
            net185 = struct.unpack('<15I', mem(SMS('seam_culler'), 60))
            got185 = read185()
            check('185 simulated nested culler CPU and wait are separate; net GEAA compute subtracts CPU once and never double-subtracts wait',
                  len(hit) == 1 and net185[9:11] == (wait_us // 2, wait_us // 2)
                  and got185[5] == wait_us // 2 and net185[12] == got185[3] - net185[9]
                  and abs(net185[12] - base185[3]) < 1000, (base185[:9], got185[:9], net185))
            reset185()
            check('185 reset clears the wait / compute and correlated bucket block', not any(read185()))
        finally:
            w(ptr, oldptr); w(SMS('cv0_on'), oldcv)
    w(SMS('seam_pkb'), 0); setpath(1); scall(NM32['sem_reset'])
    raise _Done()


def main():
    if len(sys.argv) < 3: sys.exit(__doc__)
    src = open(EMU_GPU).read()
    if src.count(ANCHOR) != 1:
        check('105 the hook anchor is in tests/emu_gpu.py once (%r)' % ANCHOR.strip(), False, 'found %d: update ANCHOR in tests/emu_geaa_stress.py' % src.count(ANCHOR))
        print('FAILED: %d' % len(fails)); sys.exit(1)
    src = src.replace(ANCHOR, HOOK + ANCHOR)
    os.environ['EMU_GPU_ONLY'] = 'seam'; os.environ['EMU_SEAM_ONLY'] = '100'
    sys.argv = [EMU_GPU] + sys.argv[1:3]; sys.path.insert(0, HERE)
    ns = {'__name__': '__main__', '__file__': EMU_GPU, '__GEAA_STRESS__': stress}
    try: exec(compile(src, EMU_GPU, 'exec'), ns)
    except _Done: pass
    except SystemExit as e:
        if not ran: check('105 the stress hook ran (emu_gpu reached the end of its S-HYB section)', False, 'emu_gpu exited %s first (no S-HYB symbols? a FAIL above)' % e.code)
    if not ran and not fails: check('105 the stress hook ran', False, 'emu_gpu ended without reaching it')
    pre = ns.get('fails') or []
    if pre: print('  (emu_gpu\'s own S-HYB checks before the hook: %d FAIL: %s)' % (len(pre), pre[:3]))
    allf = fails + list(pre)
    print('ALL OK' if not allf else 'FAILED: %d' % len(allf))
    sys.exit(1 if allf else 0)


main()
