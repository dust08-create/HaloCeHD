#!/usr/bin/env python3
"""shd_camo_round_job_220h.py BUILD [--camo] [--hmax N] [--ref SHOT] - battle1 frozen T45 pose (outcome_check_job rig), shadow batch vs stock.
  --camo   gives the player active camo through the TELEM test switch (poke cm_req = 1: src/dev/camo.c calls Halo's cheat body 0x109A80 at the
           next Present; docs/modules/dev.md) while the game still ticks, before the freeze. Verified by cm_on = 1 (the job stops with rc 5 when
           it is not) and by the camo-on pictures; the switch is turned off again in the finally. A direct write of the unit fields does not give camo.
  --ref    a camo-OFF stock picture of the same pose (a run without --camo: shots/stock_a.bmp); with --camo it gives the camo mask (camo-on vs off).
  --hmax N poke mm_hmax (atlas height cap; capacity = H / 32 units per round) to force >= 2 rounds; rounds read from mm_st RND / REQ / RNDMAX.
Arms: off, stock_a, b_f1_0, b_f1_1, b_f1_2, stock_b. Per arm: counters over 8 Presents (mm_st, shb_st per frame: binds, binds back, blurs), the frame
rate over --rate-s seconds of wall time, the frame attribution window (frame / CPU / GPU wait us, GPU phase SHD), a screenshot.
Effect gate: shadows OFF vs ON >= --gate-px (rc 4). Restores every poke in a finally."""
import argparse, glob, json, os, struct, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in ('tools', os.path.join('tools', 'aa_eval'), os.path.join('tools', 'measure')): sys.path.insert(0, os.path.join(MOD, _p))
import outcome_check_job as O
import numpy as np
from PIL import Image, ImageFilter
import common as C
U32 = lambda b: struct.unpack('<I', bytes(b)[:4])[0]
SHB_NPROBE, SHB_BINDS, SHB_BACK, SHB_BLUR, SHB_STOCK = 4, 11, 12, 13, 1     # src/shd_batch.c shb_st enum


def med(path): return np.asarray(Image.open(path).convert('L').filter(ImageFilter.MedianFilter(5))).astype(float) / 255


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('build'); ap.add_argument('--tick', type=int, default=45); ap.add_argument('--scene', default='battle1')
    ap.add_argument('--gate-px', type=int, default=200); ap.add_argument('--camo', action='store_true'); ap.add_argument('--hmax', type=int, default=0)
    ap.add_argument('--rate-s', type=float, default=5.0)
    ap.add_argument('--tag', default='x'); ap.add_argument('--ref', default=''); a = ap.parse_args()
    import geaa_accept_job as GA, hw
    out = os.path.join(MOD, 'telemetry', 'outcome', 'shb_%s_%s' % (a.tag, time.strftime('%Y%m%d-%H%M%S'))); os.makedirs(out, exist_ok=True)
    rel = 'mod/telemetry/outcome/%s' % os.path.basename(out)
    tok = hw.acquire('pm', task='shadow hw %s' % a.tag, ttl=3600); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    top = {'build': a.build, 'args': vars(a), 'rows': {}}; rc = 0; t_start = time.time(); orig = {}; extra = []; camo_given = False; hm_orig = None
    print('ensure_build', hw.ensure_build(a.build), flush=True)
    rig = O.JobRig(rel, out, a.build)
    def pk(sym, hx): O.poke_addr(rig, sym, hx)
    def pe(sym, n): return bytes(O.peek(rig, hw._resolve(sym)[0], n))
    def pa(addr, n): return bytes(O.peek(rig, addr, n))
    def cm(): return {'cm_on': U32(pe('cm_on', 4)), 'cm_n_on': U32(pe('cm_n_on', 4)), 'cm_n_off': U32(pe('cm_n_off', 4))}
    def cm_toggle(want, n=60):
        """poke cm_req = 1 (the switch toggles at the next Present; a request within 10 Presents of the last one is dropped) until cm_on == want"""
        for attempt in range(3):
            if cm()['cm_on'] == want: return True
            O.wait_presents(rig, 12); pk('cm_req', '01000000')
            p0 = rig.con.presents()
            while rig.con.presents() - p0 < n:
                if cm()['cm_on'] == want: return True
                time.sleep(0.1)
        return cm()['cm_on'] == want
    def unit():
        pla, ola = U32(pa(0x2FAD28, 4)), U32(pa(0x2FC6AC, 4))
        if not pla or not ola: return None
        pt, ot = U32(pa(pla + 0x34, 4)), U32(pa(ola + 0x34, 4))
        for k in range(4):
            salt = struct.unpack('<H', pa(pt + k * 0xD4, 2))[0]; h = U32(pa(pt + k * 0xD4 + 0x34, 4))
            if not salt or h == 0xFFFFFFFF: continue
            return U32(pa(ot + (h & 0xFFFF) * 12 + 8, 4))
        return None
    def camo_state():                                       # read only: the unit fields the cheat sets (diagnostic next to cm_on)
        u = unit()
        if not u: return {'error': 'no player unit'}
        fl = U32(pa(u + 0x1B4, 4)); am = struct.unpack('<f', pa(u + 0x32C, 4))[0]
        return dict(cm(), unit=hex(u), flags_1b4=hex(fl), amount=round(am, 3))
    def ctr():
        return {'mm': [int.from_bytes(pe('OCC_mm_st', 0x7C)[i:i + 4], 'little') for i in range(0, 0x7C, 4)], 'shb': [int.from_bytes(pe('OCC_shb_st', 0x54)[i:i + 4], 'little') for i in range(0, 0x54, 4)],
                'gown': [int.from_bytes(pe('OCC_gown_ck', 0x60)[i:i + 4], 'little') for i in range(0, 0x60, 4)]}
    def timing():
        r = {}
        p0, t0 = rig.con.presents(), time.monotonic(); time.sleep(a.rate_s); p1, t1 = rig.con.presents(), time.monotonic()
        r['fps'] = round((p1 - p0) / (t1 - t0), 2); r['ms_per_frame'] = round(1000.0 * (t1 - t0) / max(1, p1 - p0), 2)
        try:
            fa = rig.con._call(rig.hw.frame, 'attribution'); w = fa['window']; g = fa['gpu']
            r['fa'] = {'frames': w['frames'], 'frame_us': w['frame_us'], 'cpu_us': w['cpu_us'], 'gpu_wait_us': w['gpu_wait_us'], 'windows_closed': w['windows_closed'],
                       'gpu_busy_us': g['busy_us'], 'gpu_SHD_us': (g['phases_us'] or {}).get('SHD'), 'gpu_phases_us': g['phases_us']}
        except Exception as e: r['fa_err'] = repr(e)[:200]
        return r
    try:
        sc_all = O.jload(GA.SCENES); sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(a.scene) or {}))
        rd, _ = GA.route_hrec(sc_all['paths'], 'pan_only'.split(','), a.tick / 30.0 + 1.0)
        top['orig'] = orig; O.base_pokes(rig, orig)
        sw = O.shadow_switches(rig); top['switches'] = {k: {'addr': v[0], 'value': v[1], 'note': v[-1]} for k, v in sw.items()}
        hm_orig = int.from_bytes(pe('OCC_mm_hmax', 2), 'little'); top['hmax_orig'] = hm_orig
        top['pre'] = {'g_res_cur': pe('g_res_cur', 4).hex(), 'arena_on': pe('OCC_arena_on', 1).hex()}
        pk('OCC_arena_on', '01'); pk('g_res_pending', '03000000'); time.sleep(8)
        rig.goto(a.scene, sc, 32); rig.upload('oc206.inp', rd); O.base_pokes(rig, orig)
        pk('OCC_arena_on', '01'); pk('g_res_pending', '03000000')
        if a.camo:                                              # grant through the test switch while the game can still tick, then the route + freeze
            top['camo_pre'] = camo_state()
            ok = cm_toggle(1); camo_given = ok or camo_given; top['camo_granted'] = camo_state(); print('CAMO switch on:', ok, top['camo_granted'], flush=True)
            if not ok: print('CAMO GATE FAIL: cm_on did not read 1 after cm_req = 1', flush=True); rc = 5
        if rc == 0:
            start = rig.freeze_pan('oc206.inp', a.tick); rig.settle_frozen(); top['start_tick'] = start
            pk('OCC_shb_rmax', '04'); pk('OCC_shb_rmax_m', '03'); pk('OCC_shb_f1', '00'); pk('OCC_shb_on', '00')
            if a.hmax: pk('OCC_mm_hmax', struct.pack('<H', a.hmax).hex())
            O.wait_presents(rig, 30)
            top['arena_st'] = list(pe('OCC_arena_st', 0x20)); top['camo_frozen'] = camo_state() if a.camo else None
            if a.camo and top['camo_frozen'].get('cm_on') != 1: print('CAMO GATE FAIL: cm_on is 0 in the frozen pose', top['camo_frozen'], flush=True); rc = 5
        cfgs = ['off', 'stock_a', 'b_f1_0', 'b_f1_1', 'b_f1_2', 'stock_b'] if rc == 0 else []
        def setcfg(name):
            if name == 'off': O.apply_cfg(rig, argparse.Namespace(module='shadows'), 'off', orig, sw, extra); pk('OCC_shb_on', '00')
            else:
                O.apply_cfg(rig, argparse.Namespace(module='shadows'), 'normal', orig, sw, extra)
                if name.startswith('b_f1_'): pk('OCC_shb_f1', '%02x' % int(name[-1]))
                pk('OCC_shb_on', '01' if name.startswith('b_') else '00')
        for name in cfgs:
            setcfg(name); O.wait_presents(rig, 14)
            c0 = ctr(); n = O.wait_presents(rig, 8); c1 = ctr()
            row = {'presents': n, 'c0': c0, 'c1': c1, 'camo': camo_state() if a.camo else None}
            d = lambda k, i: c1[k][i] - c0[k][i]
            pf = lambda k, i: round(d(k, i) / float(n), 2)
            row['d'] = {'mm_req': d('mm', 0), 'mm_kept': d('mm', 1), 'mm_dem': d('mm', 2), 'mm_drop': d('mm', 3), 'mm_rnd': d('mm', 8), 'rndmax': c1['mm'][9], 'H': c1['mm'][7], 'shb_win': d('shb', 0), 'shb_probed': d('shb', SHB_NPROBE),
                        'mm_I': [c1['mm'][i] for i in (20, 21, 22)], 'gown_67': [c1['gown'][6], c1['gown'][7]]}
            row['per_frame'] = {'rounds': pf('mm', 8), 'req': pf('mm', 0), 'shb_binds': pf('shb', SHB_BINDS), 'shb_back': pf('shb', SHB_BACK), 'shb_blur': pf('shb', SHB_BLUR),
                                'shb_stock_walks': pf('shb', SHB_STOCK)}
            row['timing'] = timing()
            row['shot'] = O.shot_copy(rig, out, name); top['rows'][name] = row; print(name, row['d'], row['per_frame'], row['timing'].get('fps'), row['timing'].get('fa'), row['camo'], flush=True)
            if name == 'stock_a':
                R = top['rows']; g = O.load_diff(out, R['off'], row)
                top['gate_px'] = int(g[4].sum()) if g else None; print('GATE off vs stock px', top['gate_px'], flush=True)
                if g is None or top['gate_px'] < a.gate_px: print('GATE FAIL: shadows OFF vs ON differ by %s px: scene invalid, stopping' % top['gate_px'], flush=True); rc = 4; break
        if rc == 0:
            R = top['rows']; S = lambda n: os.path.join(out, R[n]['shot']); im = {n: med(S(n)) for n in R}; off = im['off']
            fp = {}
            for n in R:
                if n == 'off': continue
                m = (off - im[n]) > 0.06; m[:300] = False; fp[n] = m
            iou = lambda x, y: float((x & y).sum()) / max(1, int((x | y).sum()))
            top['fp_px'] = {n: int(m.sum()) for n, m in fp.items()}; top['iou'] = {}; top['meddiff'] = {}; top['full'] = {}
            camo_mask = None
            if a.camo and a.ref:
                dm = np.abs(med(a.ref if os.path.isabs(a.ref) else os.path.join(MOD, a.ref)) - im['stock_a']); camo_mask = dm > 0.06; camo_mask[:300] = False
                top['camo_mask_px'] = int(camo_mask.sum())
            for x, y in (('stock_a', 'stock_b'), ('stock_a', 'b_f1_0'), ('stock_a', 'b_f1_1'), ('stock_a', 'b_f1_2'), ('stock_b', 'b_f1_0'), ('stock_b', 'b_f1_1'), ('stock_b', 'b_f1_2')):
                k = '%s__%s' % (x, y); top['iou'][k] = round(iou(fp[x], fp[y]), 3)
                dd = np.abs(im[x] - im[y]); top['meddiff'][k] = {'px_gt_8': int((dd[300:] > 8 / 255).sum()), 'max': round(float(dd[300:].max()) * 255, 1)}
                if camo_mask is not None: top['meddiff'][k]['in_camo_px_gt_8'] = int(((dd > 8 / 255) & camo_mask).sum()); top['meddiff'][k]['in_camo_max'] = round(float((dd * camo_mask).max()) * 255, 1)
                r = O.load_diff(out, R[x], R[y]); top['full'][k] = {'px': int(r[4].sum()), 'max': round(float((r[2] * r[3]).max()) * 255, 1)} if r else None
                Image.fromarray((np.clip(dd * 8, 0, 1) * 255).astype('uint8')).save(os.path.join(out, 'shots', 'meddiff_%s_x8.png' % k))
            dd = np.clip(off - im['stock_a'], 0, 1); Image.fromarray((np.clip(dd * 4, 0, 1) * 255).astype('uint8')).save(os.path.join(out, 'shots', 'footprint_off_minus_stock_x4.png'))
            if camo_mask is not None:
                Image.fromarray((camo_mask * 255).astype('uint8')).save(os.path.join(out, 'shots', 'camo_mask.png'))
            print(json.dumps({k: top[k] for k in ('fp_px', 'iou', 'meddiff', 'full', 'camo_mask_px') if k in top}, indent=1), flush=True)
    except Exception as e:
        import traceback; traceback.print_exc(); top['error'] = repr(e); rc = 3
    finally:
        try:
            if a.camo and (camo_given or cm()['cm_on']):
                top['camo_off'] = cm_toggle(0); top['camo_restored'] = camo_state(); print('CAMO switch off:', top['camo_off'], top['camo_restored'], flush=True)
        except Exception as e: print('camo restore failed', e, flush=True)
        for s, h in (('OCC_shb_on', '00'), ('OCC_shb_f1', '00'), ('OCC_shb_rmax', '04'), ('OCC_shb_rmax_m', '03'), ('OCC_gown_chk', '00000000'), ('OCC_arena_on', '00'), ('g_res_pending', '03000000')) + ((('OCC_mm_hmax', struct.pack('<H', hm_orig).hex()),) if hm_orig else ()):
            try: pk(s, h)
            except Exception as e: print('restore', s, 'failed', e, flush=True)
        try: top['restore'] = O.restore(rig, orig, extra, print)
        except Exception as e: print('restore failed', e, flush=True)
        top['crashes'] = [os.path.basename(c) for c in glob.glob(os.path.join(MOD, 'telemetry', 'crash_*.txt')) if os.path.getmtime(c) > t_start]
        print('crashes', top['crashes'], flush=True)
        try: time.sleep(8); print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    O.jdump(top, os.path.join(out, 'result.json')); print('out', out)
    return rc


sys.exit(main())
