#!/usr/bin/env python3
"""shd_batch_pic_job_220h.py BUILD - task 220h: battle1 frozen T45 pose (outcome_check_job's rig), pictures OFF / stock / batch f1 0,1,2 / stock.
Effect gate first: shadows OFF vs ON must differ by >= --gate-px pixels (HUD masked), else the scene is invalid and the job stops (rc 4).
Writes shots + diffs (x4 PNG) + result.json under telemetry/outcome/shb220h_*. Restores every poke in a finally."""
import argparse, glob, json, os, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in ('tools', os.path.join('tools', 'aa_eval'), os.path.join('tools', 'measure')): sys.path.insert(0, os.path.join(MOD, _p))
import outcome_check_job as O
import numpy as np
from PIL import Image
import common as C


def stats(out, ra, rb, thr=O.THR_PX):
    r = O.load_diff(out, ra, rb, thr)
    if r is None: return None
    A, B, d, valid, m = r
    mx = float((d * valid).max()) * 255
    return {'px': int(m.sum()), 'max_delta': round(mx, 1), 'px_gt_16': int(((d > 16 / 255) & valid).sum()), 'blobs': [b for b in O.blobs(m)][:6]}


def savediff(out, ra, rb, name):
    r = O.load_diff(out, ra, rb)
    if r is None: return
    d = r[2]; im = Image.fromarray((np.clip(d * 4, 0, 1) * 255).astype(np.uint8)); im.save(os.path.join(out, 'shots', name + '.png'))


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('build'); ap.add_argument('--tick', type=int, default=45); ap.add_argument('--scene', default='battle1')
    ap.add_argument('--gate-px', type=int, default=200); a = ap.parse_args()
    import geaa_accept_job as GA, hw
    out = os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'telemetry', 'outcome', 'shb220h_%s' % time.strftime('%Y%m%d-%H%M%S')); os.makedirs(out, exist_ok=True)
    rel = 'mod/telemetry/outcome/%s' % os.path.basename(out)
    tok = hw.acquire('pm', task='220h pictures', ttl=3600); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    top = {'build': a.build, 'rows': {}}; rc = 0; t_start = time.time(); orig = {}; extra = []
    print('ensure_build', hw.ensure_build(a.build), flush=True)
    rig = O.JobRig(rel, out, a.build)
    def pk(sym, hx): O.poke_addr(rig, sym, hx)
    def pe(sym, n): return O.peek(rig, hw._resolve(sym)[0], n)
    try:
        sc_all = O.jload(GA.SCENES); sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(a.scene) or {}))
        rd, _ = GA.route_hrec(sc_all['paths'], 'pan_only'.split(','), a.tick / 30.0 + 1.0)
        top['orig'] = orig; O.base_pokes(rig, orig)
        sw = O.shadow_switches(rig); top['switches'] = {k: {'addr': v[0], 'value': v[1], 'note': v[-1]} for k, v in sw.items()}
        top['pre'] = {'g_res_cur': pe('g_res_cur', 4).hex() if hasattr(pe('g_res_cur', 4), 'hex') else str(pe('g_res_cur', 4)), 'arena_on': list(pe('OCC_arena_on', 1))}
        pk('OCC_arena_on', '01'); pk('g_res_pending', '03000000'); time.sleep(8)
        rig.goto(a.scene, sc, 32); rig.upload('oc206.inp', rd); O.base_pokes(rig, orig)
        pk('OCC_arena_on', '01'); pk('g_res_pending', '03000000')
        start = rig.freeze_pan('oc206.inp', a.tick); rig.settle_frozen(); top['start_tick'] = start
        pk('OCC_shb_rmax', '04'); pk('OCC_shb_rmax_m', '03'); pk('OCC_shb_f1', '00'); pk('OCC_shb_on', '00')
        O.wait_presents(rig, 30)
        top['arena_st'] = list(pe('OCC_arena_st', 0x20))
        cfgs = [('off', None), ('stock_a', 0), ('b_f1_0', 1), ('b_f1_1', 1), ('b_f1_2', 1), ('stock_b', 0)]
        def setcfg(name):
            if name == 'off': O.apply_cfg(rig, argparse.Namespace(module='shadows'), 'off', orig, sw, extra); pk('OCC_shb_on', '00')
            else:
                O.apply_cfg(rig, argparse.Namespace(module='shadows'), 'normal', orig, sw, extra)
                if name.startswith('b_f1_'): pk('OCC_shb_f1', '%02x' % int(name[-1]))
                pk('OCC_shb_on', '01' if name.startswith('b_') else '00')
        for name, _ in cfgs:
            setcfg(name); O.wait_presents(rig, 14)
            s0 = O.shd_read(rig); b0 = pe('OCC_shb_st', 0x54); n = O.wait_presents(rig, 8); s1 = O.shd_read(rig); b1 = pe('OCC_shb_st', 0x54)
            w = lambda b: int.from_bytes(bytes(b)[:4], 'little'); w4 = lambda b: int.from_bytes(bytes(b)[16:20], 'little')
            row = {'presents': n, 'per_frame': O.shd_delta(s0, s1, n), 'shb_windows_delta': w(b1) - w(b0), 'shb_probed_delta': w4(b1) - w4(b0)}
            row['shot'] = O.shot_copy(rig, out, name); top['rows'][name] = row; print(name, row, flush=True)
            if name == 'stock_a':
                g = stats(out, top['rows']['off'], row); top['gate'] = g; print('GATE off vs stock', g, flush=True)
                savediff(out, top['rows']['off'], row, 'diff_off_vs_stock_x4')
                if g is None or g['px'] < a.gate_px: print('GATE FAIL: shadows OFF vs ON differ by %s px (< %d): scene invalid, stopping' % (g and g['px'], a.gate_px), flush=True); rc = 4; break
        if rc == 0:
            R = top['rows']; top['stats'] = {}
            for x, y in (('stock_a', 'stock_b'), ('stock_a', 'b_f1_0'), ('stock_a', 'b_f1_1'), ('stock_a', 'b_f1_2'), ('stock_b', 'b_f1_0'), ('stock_b', 'b_f1_1'), ('stock_b', 'b_f1_2')):
                top['stats']['%s__%s' % (x, y)] = stats(out, R[x], R[y]); savediff(out, R[x], R[y], 'diff_%s_vs_%s_x4' % (x, y))
            print(json.dumps(top['stats'], indent=1, default=str), flush=True)
    except Exception as e:
        import traceback; traceback.print_exc(); top['error'] = repr(e); rc = 3
    finally:
        for s, h in (('OCC_shb_on', '00'), ('OCC_shb_f1', '00'), ('OCC_shb_rmax', '04'), ('OCC_shb_rmax_m', '03'), ('OCC_gown_chk', '00000000'), ('OCC_arena_on', '00'), ('g_res_pending', '03000000')):
            try: pk(s, h)
            except Exception as e: print('restore', s, 'failed', e, flush=True)
        try: top['restore'] = O.restore(rig, orig, extra, print)
        except Exception as e: print('restore failed', e, flush=True)
        top['crashes'] = [os.path.basename(c) for c in glob.glob(os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'telemetry', 'crash_*.txt')) if os.path.getmtime(c) > t_start]
        print('crashes', top['crashes'], flush=True)
        try: time.sleep(8); print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    O.jdump(top, os.path.join(out, 'result.json')); print('out', out)
    return rc


sys.exit(main())