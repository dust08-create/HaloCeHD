#!/usr/bin/env python3
"""test_shd_camo_arm.py - tools/measure/shd_camo_arm_job_082.py (#82) without a console: argparse (the exact job args; the 079-camoon2 run died on an unknown
--quick), --dry-run, the camo grant / refresh logic and the arm flow against a FakeConsole whose memory holds a player table, a unit and the g_camo_* bytes,
the verdict rules, and the picture analysis on synthetic images. Plain unittest."""
import io, json, os, struct, sys, tempfile, unittest, unittest.mock
from contextlib import redirect_stdout
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'measure'))
import shd_camo_arm_job_082 as J

try:
    import numpy as np
    from PIL import Image
except ImportError:
    np = None
J.SAMPLE_NAP = 0
JOB_ARGS =['t086a', '--tag', 'camoarm', '--scene', 'b30_battle', '--reps', '3']        # the shape of agent/jobs/082-*.json


class FakeConsole:
    """memory + the cm_req switch; stock arms and batch arms both 'draw' camo while the unit fields are set and the amount is > 0"""
    PL, OB, PT, OT, UNIT = 0x400000, 0x410000, 0x420000, 0x430000, 0x440000
    def __init__(s, decay=False, never_present=False, batch_dem=0, ft_batch=10.0):
        s.m = {}; s.cm_on = 0; s.cfgname = 'stock'; s.presents = 0; s.shots = []; s.log = []; s.decay = decay; s.never_present = never_present
        s.batch_dem, s.ft_batch = batch_dem, ft_batch; s.mm = [0] * 31; s.shb = [0] * 21; s.stale_on = False
        s.w32(s.PL, 0); s.w32(s.PL, s.PT); s.w32(s.OB, s.OT)
        s.w32(J.A_PLAYERS, s.PL); s.w32(J.A_OBJECTS, s.OB); s.w32(s.PL + 0x34, s.PT); s.w32(s.OB + 0x34, s.OT)
        s.m[s.PT] = 1; s.w32(s.PT + 0x34, 0x00010003); s.w32(s.OT + 3 * 12 + 8, s.UNIT)
    def w32(s, a, v): s.m.update({a + i: b for i, b in enumerate(struct.pack('<I', v))})
    def setup(s, hooks=None):
        h = hooks or {}; h['pre_pan']()
        if s.decay and s.cm_on: s.poke_addr(s.UNIT + J.U_AMOUNT, struct.pack('<f', 0.05).hex())          # what #79 saw across the pan
        h['post_pan'](); h['post_settle'](); return {'fake': True}
    def peek(s, a, n):
        if a == J.A_CAMO: return s.camo_bytes()
        return bytes(s.m.get(a + i, 0) for i in range(n))
    def camo_bytes(s):
        fl = int.from_bytes(bytes(s.m.get(s.UNIT + J.U_FLAGS + i, 0) for i in range(4)), 'little'); am = struct.unpack('<f', bytes(s.m.get(s.UNIT + J.U_AMOUNT + i, 0) for i in range(4)))[0]
        drawn = bool(fl & 0x10) and am > 0.5 and not s.never_present
        return bytes([int(drawn), int(drawn), 0]) + struct.pack('<I', 1 if drawn else 0)
    def peek_sym(s, sym, n): return struct.pack('<I', s.cm_on)
    def poke_addr(s, a, hx):
        for i, b in enumerate(bytes.fromhex(hx)): s.m[a + i] = b
    def poke(s, sym, hx):
        s.log.append((sym, hx))
        if sym == 'OCC_cm_req':
            s.cm_on ^= 1; s.w32(s.UNIT + J.U_FLAGS, 0x851 if s.cm_on else 0x841); s.poke_addr(s.UNIT + J.U_AMOUNT, struct.pack('<f', 1.0 if s.cm_on else 0.0).hex())
            if s.stale_on and False: pass
    def waitp(s, n):
        s.presents += n; b = s.cfgname == 'batch'
        s.mm[0] += n * b; s.mm[8] += n * b; s.mm[2] += s.batch_dem * b; s.shb[0] += n * b; s.shb[1] += n * (not b); return n
    def cfg(s, kind, a): s.cfgname = kind
    def ctr(s): return {'mm': list(s.mm), 'shb': list(s.shb)}
    def frame_time(s, sec): ms = s.ft_batch if s.cfgname == 'batch' else 10.0; return {'ms': ms, 'ms_per_present': ms, 'ms_src': 'fake'}
    def shot(s, name): s.shots.append(name); return 'shots/%s.png' % name
    def diff_px(s, ra, rb): return 5000
    def finish(s, cm_wait): return {'crashes': []}


def args(*extra): return J.build_parser().parse_args(JOB_ARGS + list(extra))


class Parse(unittest.TestCase):
    def test_job_args_parse(s):
        a = args(); s.assertEqual((a.build, a.tag, a.scene, a.reps), ('t086a', 'camoarm', 'b30_battle', 3)); s.assertFalse(a.dry_run)
    def test_unknown_flag_is_an_error_not_a_hang(s):
        with s.assertRaises(SystemExit) as c, redirect_stdout(io.StringIO()), unittest.mock.patch('sys.stderr', io.StringIO()): J.build_parser().parse_args(['t086a', '--quick'])
        s.assertEqual(c.exception.code, 2)
    def test_dry_run_prints_the_plan_and_touches_nothing(s):
        o = io.StringIO()
        with redirect_stdout(o): rc = J.main(JOB_ARGS + ['--dry-run'])
        s.assertEqual(rc, 0); t = o.getvalue()
        for n in ('ref_off', 'stock_2', 'batch_2'): s.assertIn(n, t)
        s.assertNotIn('hw', [m for m in sys.modules if m == 'hw'])
    def test_plan_interleaves_and_has_a_camo_off_reference(s):
        p = J.plan(args()); s.assertEqual(p[0], ('ref_off', 'stock', False)); s.assertEqual([x[0] for x in p[2:]], ['stock_0', 'batch_0', 'stock_1', 'batch_1', 'stock_2', 'batch_2'])
        s.assertTrue(all(c for _, _, c in p[1:]))


class Camo(unittest.TestCase):
    def test_unit_found_and_grant_by_toggle(s):
        f = FakeConsole(); a = args(); s.assertEqual(J.unit_addr(f), f.UNIT); s.assertFalse(J.camo_state(f)['on'])
        how, st = J.grant(f, a); s.assertEqual(how, 'toggle_on'); s.assertTrue(st['on']); s.assertEqual(f.cm_on, 1)
    def test_refresh_rewrites_a_decayed_amount_and_keeps_a_good_one(s):
        f = FakeConsole(); a = args(); J.grant(f, a); s.assertEqual(J.grant(f, a)[0], 'kept')
        f.poke_addr(f.UNIT + J.U_AMOUNT, struct.pack('<f', 0.05).hex()); how, st = J.grant(f, a); s.assertEqual(how, 'amount'); s.assertAlmostEqual(st['amount'], 1.0)
    def test_stale_switch_with_cleared_fields_toggles_off_then_on(s):
        f = FakeConsole(); a = args(); f.cm_on = 1                                  # switch says on, the unit has no camo (a reloaded pose)
        how, st = J.grant(f, a); s.assertEqual(how, 'toggle_off_on'); s.assertTrue(st['on'])
    def test_sample_sees_the_draw(s):
        f = FakeConsole(); J.grant(f, args()); sm = J.camo_sample(f, 3, 0); s.assertTrue(J.camo_seen(sm)); s.assertEqual(sm['max_count'], 1)


class Flow(unittest.TestCase):
    def run_flow(s, **kw):
        f = FakeConsole(**kw); a = args(); top, rc = J.run_arms(f, a, log=lambda *x, **k: None); return f, a, top, rc
    def test_clean_run_passes_the_verdict(s):
        f, a, top, rc = s.run_flow(); s.assertEqual(rc, 0); s.assertEqual(len(top['rows']), 8)
        s.assertEqual(J.verdict(top, a), []); s.assertEqual(top['rows']['batch_0']['d']['mm_req'], top['rows']['batch_0']['d']['mm_rnd']); s.assertGreater(top['rows']['batch_0']['d']['mm_req'], 0)
        s.assertFalse(top['rows']['ref_off']['camo_pre']['on'])
    def test_camo_never_queued_is_rc5_even_after_escalation(s):
        f, a, top, rc = s.run_flow(never_present=True); s.assertIn(J.RC_CAMO, [c for c, _ in J.verdict(top, a)]); s.assertIn('escalated', top['rows']['stock_0']['grant'])
    def test_demoted_batch_is_rc6(s):
        f, a, top, rc = s.run_flow(batch_dem=1); s.assertEqual(J.verdict(top, a)[0][0], J.RC_BATCH)
    def test_slower_batch_is_rc9(s):
        f, a, top, rc = s.run_flow(ft_batch=12.0); s.assertEqual([c for c, _ in J.verdict(top, a)], [J.RC_FT]); s.assertGreater(top['ft_summary']['batch_ms'], top['ft_summary']['stock_ms'])
    def test_gate_stops_early(s):
        f = FakeConsole(); f.diff_px = lambda ra, rb: 10; top, rc = J.run_arms(f, args(), log=lambda *x, **k: None); s.assertEqual(rc, J.RC_GATE); s.assertNotIn('batch_0', top['rows'])
    def test_crash_is_rc7(s):
        f, a, top, rc = s.run_flow(); s.assertEqual(J.verdict(top, a, ['crash_1.txt'])[0][0], J.RC_CRASH)
    def test_main_traces_the_amount_through_toggle_pan_settle_and_passes(s):
        import shutil
        f = FakeConsole(decay=True)
        with redirect_stdout(io.StringIO()) as o: rc = J.main(JOB_ARGS + ['--tag', 'unittest'], console=f, do_analyse=False)
        out = [l for l in o.getvalue().splitlines() if l.startswith('out ')][0][4:]
        try:
            r = json.load(open(os.path.join(out, 'result.json'), encoding='utf-8'))
            s.assertEqual(rc, 0, r.get('failures')); s.assertEqual([t['label'] for t in r['trace']], ['before_toggle', 'after_toggle', 'after_pan', 'after_settle'])
            s.assertTrue(r['pre_pan_engaged']); s.assertEqual(f.shots[:2], ['pre_pan_camo_off', 'pre_pan_camo_on'])
            s.assertAlmostEqual(r['trace'][1]['state']['amount'], 1.0); s.assertLess(r['trace'][2]['state']['amount'], 0.1)     # the fake decays during the pan: the trace shows where
            s.assertTrue(all(row['camo_pre']['on'] for n, row in r['rows'].items() if row['camo']))
        finally: shutil.rmtree(out, ignore_errors=True)
    def test_decay_with_the_grant_refreshed_still_draws(s):
        f, a, top, rc = s.run_flow(decay=True); s.assertEqual(J.verdict(top, a), [])


@unittest.skipIf(np is None, 'numpy / Pillow missing')
class Pics(unittest.TestCase):
    def test_analyse_iou_and_camo_mask(s):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'shots')); a = args('--mask-top', '10'); rows = {}
            def img(name, shadow=None, camo=False):
                x = np.full((100, 100), 200, 'uint8')
                if shadow: x[40:60, shadow:shadow + 20] = 100
                if camo: x[70:100, 0:50] = 30
                Image.fromarray(x).save(os.path.join(d, 'shots', name + '.png')); rows[name] = {'shot': 'shots/%s.png' % name, 'camo': True}
            img('ref_off'); rows['ref_off']['camo'] = False; img('off', None, True)
            for i in range(3): img('stock_%d' % i, 20, True); img('batch_%d' % i, 20, True)
            top = J.analyse(d, {'rows': rows}, a)
            s.assertEqual(top['iou']['control'], 1.0); s.assertEqual(top['iou']['test'], 1.0); s.assertGreater(top['camo_px'], 1000)
            s.assertTrue(os.path.isfile(os.path.join(d, 'pics', 'batch_camo_on.png')))
            img('batch_1', 60, True); top = J.analyse(d, {'rows': rows}, a); s.assertLess(top['iou']['test'], 0.5)


if __name__ == '__main__': unittest.main()
