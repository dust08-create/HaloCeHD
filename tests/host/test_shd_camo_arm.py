#!/usr/bin/env python3
"""test_shd_camo_arm.py - tools/measure/shd_camo_arm_job_082.py (#82) without a console: argparse (the exact job args; the 079-camoon2 run died on an unknown
--quick), --dry-run, the camo grant logic and the arm flow against a FakeConsole, the verdict rules, partial results after a failure, and the picture analysis on
synthetic images. The fake draws camo ONLY after a cm_req (a field write never gives camo, D-proc-75) and decays the amount inside waitp while the game ticks. Plain unittest."""
import io, json, os, shutil, struct, sys, tempfile, types, unittest, unittest.mock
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
JOB_ARGS = ['t086a', '--tag', 'camoarm2']        # the shape of agent/jobs/082-camoarm2.json (reps 4: the first pair is the frame-time warm-up)


class FakeConsole:
    """memory + the cm_req switch. engaged = set by a cm_req that turns the camo on, cleared by one that turns it off. Drawn (g_camo_*) = engaged and flags 0x10 and
    amount > 0.5. poke_addr (a direct field write) is recorded in field_writes and never engages. While panning waitp decays the amount."""
    PL, OB, PT, OT, UNIT = 0x400000, 0x410000, 0x420000, 0x430000, 0x440000
    def __init__(s, decay=False, never_present=False, batch_dem=0, ft_batch=10.0, unit_after=0, fail_at=None, crashes=(), ft_warm=None, dead_toggle=False, pause_fails=False, ft_windows=3, diff=5000):
        s.m = {}; s.cm_on = 0; s.engaged = False; s.cfgname = 'stock'; s.presents = 0; s.shots = []; s.log = []; s.decay = decay; s.never_present = never_present
        s.batch_dem, s.ft_batch, s.unit_after, s.fail_at, s.crashes = batch_dem, ft_batch, unit_after, fail_at, list(crashes); s.mm = [0] * 31; s.shb = [0] * 21
        s.panning = False; s.field_writes = []; s.finished = False; s.ft_warm, s.dead_toggle, s.pause_fails, s.paused, s.n_stock, s.ft_windows, s.diff = ft_warm, dead_toggle, pause_fails, False, 0, ft_windows, diff
        s.w32(J.A_PLAYERS, s.PL); s.w32(J.A_OBJECTS, s.OB); s.w32(s.PL + 0x34, s.PT); s.w32(s.OB + 0x34, s.OT); s.m[s.PT] = 1; s.w32(s.OT + 3 * 12 + 8, s.UNIT)
        s.w32(s.PT + 0x34, 0x00010003 if not unit_after else 0xFFFFFFFF)
    def w32(s, a, v): s.m.update({a + i: b for i, b in enumerate(struct.pack('<I', v))})
    def r32(s, a): return int.from_bytes(bytes(s.m.get(a + i, 0) for i in range(4)), 'little')
    def amount(s): return struct.unpack('<f', struct.pack('<I', s.r32(s.UNIT + J.U_AMOUNT)))[0]
    def setf(s, v): s.w32(s.UNIT + J.U_AMOUNT, struct.unpack('<I', struct.pack('<f', v))[0])
    def setup(s, hooks=None):
        h = hooks or {}; h['pre_pan']()
        s.panning = True; s.waitp(45); s.panning = False                            # the pan: the game ticks, a decay (if the fake has one) happens here
        h['post_pan'](); h['post_settle'](); return {'fake': True}
    def peek(s, a, n):
        if a == J.A_CAMO:
            drawn = s.engaged and bool(s.r32(s.UNIT + J.U_FLAGS) & 0x10) and s.amount() > 0.5 and not s.never_present
            return bytes([int(drawn), int(drawn), 0]) + struct.pack('<I', 1 if drawn else 0)
        return bytes(s.m.get(a + i, 0) for i in range(n))
    def peek_sym(s, sym, n): return struct.pack('<I', s.cm_on)
    def poke_addr(s, a, hx):
        s.field_writes.append(a)
        for i, b in enumerate(bytes.fromhex(hx)): s.m[a + i] = b
    def poke(s, sym, hx):
        s.log.append((sym, hx))
        if sym == 'OCC_cm_req':
            if s.r32(s.PT + 0x34) == 0xFFFFFFFF: return                              # no unit: Halo's cm_frame drops the request
            if s.dead_toggle: return
            s.cm_on ^= 1; s.engaged = bool(s.cm_on); s.w32(s.UNIT + J.U_FLAGS, 0x851 if s.cm_on else 0x841); s.setf(1.0 if s.cm_on else 0.0)
    def waitp(s, n):
        s.presents += n; b = s.cfgname == 'batch'
        if s.unit_after and s.presents >= s.unit_after: s.w32(s.PT + 0x34, 0x00010003)
        if s.decay and s.panning and s.engaged: s.setf(0.05)
        s.mm[0] += n * b; s.mm[8] += n * b; s.mm[2] += s.batch_dem * b; s.shb[0] += n * b; s.shb[1] += n * (not b); return n
    def cfg(s, kind, a): s.cfgname = kind
    def ctr(s): return {'mm': list(s.mm), 'shb': list(s.shb)}
    def pause_game(s):
        if s.pause_fails: raise RuntimeError('pause failed (fake)')
        s.paused = True; s.pause_at = len(s.shots)
    def frame_time(s, sec):
        ms = s.ft_batch if s.cfgname == 'batch' else 10.0
        if s.cfgname == 'stock' and s.ft_warm and s.n_stock == 0: ms = s.ft_warm
        s.n_stock += s.cfgname == 'stock'; return {'ms': ms if s.ft_windows >= 3 else None, 'fa_windows': s.ft_windows, 'ms_src': 'fake'}
    def shot(s, name):
        if name == s.fail_at: raise RuntimeError('shot failed (fake)')
        s.shots.append(name); return 'shots/%s.png' % name
    def diff_px(s, ra, rb, mask_top=0): return s.diff
    def finish(s, cm_wait): s.finished = True; return {'crashes': s.crashes}


def drawn(sm): return bool(sm['max_count'] > 0 or sm['present'])        # the FAKE's counters; the job never judges them


def args(*extra): return J.build_parser().parse_args(JOB_ARGS + list(extra))


class Parse(unittest.TestCase):
    def test_job_args_parse(s):
        a = args(); s.assertEqual((a.build, a.tag, a.scene, a.reps, a.ft_skip, a.ft_min_windows), ('t086a', 'camoarm2', 'battle1', 4, 1, 3)); s.assertFalse(a.dry_run)
    def test_unknown_flag_is_an_error_not_a_hang(s):
        with s.assertRaises(SystemExit) as c, redirect_stdout(io.StringIO()), unittest.mock.patch('sys.stderr', io.StringIO()): J.build_parser().parse_args(['t086a', '--quick'])
        s.assertEqual(c.exception.code, 2)
    def test_dry_run_prints_the_plan_and_touches_nothing(s):
        o = io.StringIO()
        with redirect_stdout(o): rc = J.main(JOB_ARGS + ['--dry-run'])
        s.assertEqual(rc, 0); t = o.getvalue()
        for n in ('ref_off', 'stock_3', 'batch_3', 'paused', 'PREFLIGHT'): s.assertIn(n, t)
        s.assertNotIn('hw', [m for m in sys.modules if m == 'hw'])
    def test_plan_interleaves_and_has_a_camo_off_reference(s):
        p = J.plan(args()); s.assertEqual(p[0], ('ref_off', 'stock', False)); s.assertEqual([x[0] for x in p[2:4]], ['stock_0', 'batch_0']); s.assertEqual(len(p), 10)
        s.assertTrue(all(c for _, _, c in p[1:]))


class Camo(unittest.TestCase):
    def test_unit_found_and_grant_by_toggle_only(s):
        f = FakeConsole(); a = args(); s.assertEqual(J.unit_addr(f), f.UNIT); s.assertFalse(J.camo_state(f)['on'])
        how, st = J.grant(f, a); s.assertEqual(how, 'toggle_on'); s.assertTrue(st['on']); s.assertEqual(f.cm_on, 1); s.assertEqual(f.field_writes, [])
    def test_a_good_amount_is_kept(s):
        f = FakeConsole(); a = args(); J.grant(f, a); s.assertEqual(J.grant(f, a)[0], 'kept'); s.assertEqual(f.field_writes, [])
    def test_a_decayed_amount_is_flagged_and_retoggled_never_written(s):
        f = FakeConsole(decay=True); a = args(); J.grant(f, a); f.panning = True; f.waitp(5); f.panning = False      # decays inside waitp while the pan ticks: flags on, amount 0.05, not drawn
        s.assertAlmostEqual(f.amount(), 0.05, places=3); s.assertFalse(drawn(J.camo_sample(f, 2)))
        n = len(f.log); how, st = J.grant(f, a)
        s.assertEqual(how, 'decayed'); s.assertAlmostEqual(st['amount'], 1.0); s.assertEqual(f.field_writes, [])
        s.assertEqual(len([x for x in f.log[n:] if x[0] == 'OCC_cm_req']), 2); s.assertTrue(drawn(J.camo_sample(f, 2)))
    def test_a_field_write_alone_never_draws(s):
        f = FakeConsole(); f.w32(f.UNIT + J.U_FLAGS, 0x851); f.setf(1.0)
        s.assertTrue(J.camo_state(f)['on']); s.assertFalse(drawn(J.camo_sample(f, 2)))
    def test_stale_switch_with_cleared_fields_toggles_off_then_on(s):
        f = FakeConsole(); a = args(); f.cm_on = 1                                  # switch says on, the unit has no camo (a reloaded pose)
        how, st = J.grant(f, a); s.assertEqual(how, 'toggle_off_on'); s.assertTrue(st['on'])
    def test_wait_unit_waits_then_raises(s):
        f = FakeConsole(unit_after=9); J.wait_unit(f); s.assertTrue(J.camo_state(f).get('unit'))
        with s.assertRaises(RuntimeError): J.wait_unit(FakeConsole(unit_after=10 ** 9), tries=3)


class Flow(unittest.TestCase):
    def run_flow(s, **kw):
        f = FakeConsole(**kw); a = args(); top, rc = J.run_arms(f, a, log=lambda *x, **k: None); return f, a, top, rc
    def test_clean_run_passes_the_verdict(s):
        f, a, top, rc = s.run_flow(); s.assertEqual(rc, 0); s.assertEqual(len(top['rows']), 10)
        s.assertEqual(J.verdict(top, a), []); s.assertEqual(top['rows']['batch_0']['d']['mm_req'], top['rows']['batch_0']['d']['mm_rnd']); s.assertGreater(top['rows']['batch_0']['d']['mm_req'], 0)
        s.assertFalse(top['rows']['ref_off']['camo_pre']['on']); s.assertEqual(f.field_writes, [])
        for r in top['rows'].values(): s.assertIn('camo_raw', r)
    def test_g_camo_counters_are_logged_not_judged(s):
        f, a, top, rc = s.run_flow(never_present=True)                                  # hardware 11-29: counters 0 while the weapon was see-through
        s.assertEqual(top['rows']['stock_0']['camo_sample']['max_count'], 0); s.assertEqual(J.verdict(top, a), [])
    def test_toggle_that_never_engages_is_rc5_after_one_escalation(s):
        f, a, top, rc = s.run_flow(dead_toggle=True); r = J.verdict(top, a); s.assertEqual(r[0][0], J.RC_CAMO); s.assertIn('escalated', top['rows']['stock_0']['grant'])
    def test_demoted_batch_is_rc6(s):
        f, a, top, rc = s.run_flow(batch_dem=1); s.assertEqual(J.verdict(top, a)[0][0], J.RC_BATCH)
    def test_warm_up_pair_is_excluded_from_the_frame_time(s):
        f, a, top, rc = s.run_flow(ft_warm=60.0); s.assertEqual(J.verdict(top, a), []); s.assertEqual(top['ft_summary']['skipped_warmup'], 1); s.assertEqual(len(top['ft_summary']['stock_used']), 3)
    def test_an_arm_with_too_few_fa_windows_fails_loudly_with_its_own_rc(s):
        f, a, top, rc = s.run_flow(ft_windows=2); r = J.verdict(top, a); s.assertEqual([c for c, _ in r], [J.RC_FTSRC]); s.assertIn('no fallback', r[0][1]); s.assertIn('note', top['ft_summary'])
    def test_empty_footprint_is_its_own_failure_not_a_silent_iou_zero(s):
        f, a, top, rc = s.run_flow(); top['fp_px'] = {'stock_0': 3, 'stock_1': 0, 'batch_0': 0}; top['iou'] = {'control': 0.0, 'test': 0.0}
        r = J.verdict(top, a); s.assertEqual([c for c, _ in r], [J.RC_GATE]); s.assertIn('footprint empty', r[0][1])
    def test_slower_batch_is_rc9(s):
        f, a, top, rc = s.run_flow(ft_batch=12.0); s.assertEqual([c for c, _ in J.verdict(top, a)], [J.RC_FT]); s.assertGreater(top['ft_summary']['batch_ms'], top['ft_summary']['stock_ms'])
    def test_gate_stops_early(s):
        f = FakeConsole(); f.diff_px = lambda ra, rb, m=0: 10; top, rc = J.run_arms(f, args(), log=lambda *x, **k: None); s.assertEqual(rc, J.RC_GATE); s.assertNotIn('batch_0', top['rows'])
    def test_crash_is_rc7(s):
        f, a, top, rc = s.run_flow(); s.assertEqual(J.verdict(top, a, ['crash_1.txt'])[0][0], J.RC_CRASH)
    def test_per_arm_see_through_below_the_floor_is_rc5(s):
        f, a, top, rc = s.run_flow(); top['camo_px_arm'] = {'stock_0': 9000, 'batch_1': 10}; r = J.verdict(top, a); s.assertEqual([c for c, _ in r], [J.RC_CAMO]); s.assertIn('batch_1', r[0][1])
    def test_pre_pan_not_engaged_is_rc5(s):
        f, a, top, rc = s.run_flow(); top['pre_pan_engaged'] = False; s.assertEqual(J.verdict(top, a)[0][0], J.RC_CAMO)
        top['pre_pan_engaged'] = True; top['pre_pan_camo_px'] = 3; s.assertEqual(J.verdict(top, a)[0][0], J.RC_CAMO)


class Main(unittest.TestCase):
    def go(s, *extra, **kw):
        f = FakeConsole(**kw)
        with redirect_stdout(io.StringIO()) as o: rc = J.main(JOB_ARGS + ['--tag', 'unittest'] + list(extra), console=f, do_analyse=False)
        out = [l for l in o.getvalue().splitlines() if l.startswith('out ')][0][4:]
        s.addCleanup(shutil.rmtree, out, True)
        with open(os.path.join(out, 'result.json'), encoding='utf-8') as fh: return f, rc, json.load(fh)
    def test_decay_during_the_pan_is_traced_and_the_arms_refresh_by_toggle(s):
        f, rc, r = s.go(decay=True)
        s.assertEqual(rc, 0, r.get('failures')); s.assertEqual([t['label'] for t in r['trace']], ['before_toggle', 'after_toggle', 'after_pan', 'after_settle'])
        s.assertTrue(r['pre_pan_engaged']); s.assertEqual(f.shots[:2], ['pre_pan_camo_off', 'pre_pan_camo_on'])
        s.assertAlmostEqual(r['trace'][1]['state']['amount'], 1.0, places=3); s.assertLess(r['trace'][2]['state']['amount'], 0.1)      # the fake decays during the pan: the trace shows where
        s.assertEqual(f.field_writes, []); s.assertTrue(all(row['camo_pre']['on'] for row in r['rows'].values() if row['camo']))
    def test_a_failure_mid_run_keeps_the_rows_and_the_result_file(s):
        f, rc, r = s.go(fail_at='batch_0')
        s.assertEqual(rc, J.RC_EXC); s.assertIn('stock_0', r['rows']); s.assertIn('batch_0', r['rows']); s.assertTrue(f.finished); s.assertIn('error', r)
    def test_failure_plus_a_crash_file_does_not_lose_the_result(s):
        f, rc, r = s.go(fail_at='ref_off', crashes=['crash_9.txt'])
        s.assertEqual(rc, J.RC_EXC); s.assertEqual(r['crashes'], ['crash_9.txt']); s.assertIn('ref_off', r['rows']); s.assertNotIn('verdict_error', r)
    def test_preflight_stops_before_any_arm_when_the_pose_has_no_shadows(s):
        f, rc, r = s.go(diff=10); s.assertEqual(rc, J.RC_GATE); s.assertEqual(r['rows'], {}); s.assertEqual(r['preflight_px'], 10)
        s.assertEqual(f.shots, ['pre_pan_camo_off', 'pre_pan_camo_on', 'pre_off', 'pre_stock']); s.assertTrue(f.finished)
    def test_preflight_passes_into_the_arms(s):
        f, rc, r = s.go(); s.assertEqual(rc, 0, r.get('failures')); s.assertEqual(r['preflight_px'], 5000); s.assertEqual(f.shots[2:4], ['pre_off', 'pre_stock']); s.assertEqual(f.shots[4], 'ref_off')
    def test_the_game_is_paused_before_the_first_picture(s):
        f, rc, r = s.go(); s.assertEqual(rc, 0, r.get('failures')); s.assertTrue(f.paused); s.assertEqual(f.pause_at, 0); s.assertIs(r['pre_pan_paused'], True)
    def test_a_failed_pause_is_recorded_and_the_run_goes_on(s):
        f, rc, r = s.go(pause_fails=True); s.assertTrue(str(r['pre_pan_paused']).startswith('FAILED')); s.assertEqual(rc, 0, r.get('failures'))
    def test_a_raising_verdict_is_rc3(s):
        with unittest.mock.patch.object(J, 'verdict', side_effect=ValueError('boom')): f, rc, r = s.go()
        s.assertEqual(rc, J.RC_EXC); s.assertIn('verdict_error', r)
    def test_late_unit_is_waited_for_before_the_first_toggle(s):
        f, rc, r = s.go(unit_after=6); s.assertEqual(rc, 0, r.get('failures')); s.assertTrue(r['pre_pan_engaged'])


@unittest.skipIf(np is None, 'numpy / Pillow missing')
class Pics(unittest.TestCase):
    def test_diff_px_ignores_the_rows_above_mask_top(s):
        m = np.zeros((720, 1280), bool); m[10:100] = True; m[400:410] = True                    # telemetry text rows + a real change
        c = J.Console.__new__(J.Console); c.out = ''; c.O = types.SimpleNamespace(load_diff=lambda out, ra, rb: (None, None, None, None, m))
        s.assertEqual(c.diff_px({}, {}, 300), 10 * 1280); s.assertEqual(c.diff_px({}, {}, 0), 90 * 1280 + 10 * 1280)
    def test_fp_thr_decides_the_footprint_and_an_empty_one_is_rc4(s):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'shots')); rows = {}
            def img(name, dark):
                x = np.full((100, 100), 200, 'uint8'); x[40:60, 20:40] = 200 - dark
                Image.fromarray(x).save(os.path.join(d, 'shots', name + '.png')); rows[name] = {'shot': 'shots/%s.png' % name, 'camo': True}
            img('ref_off', 0); rows['ref_off']['camo'] = False; img('off', 0)
            for i in range(2): img('stock_%d' % i, 8); img('batch_%d' % i, 8)                    # shadows darken by 8 / 255 = 0.031
            a = args('--mask-top', '10', '--gate-px', '100'); top = J.analyse(d, {'rows': dict(rows)}, a)
            s.assertEqual(top['fp_px']['stock_0'], 0); r = J.verdict(top, a); s.assertIn(J.RC_GATE, [c for c, _ in r]); s.assertIn('footprint empty', ' '.join(w for _, w in r))
            a = args('--mask-top', '10', '--gate-px', '100', '--fp-thr', '0.02'); top = J.analyse(d, {'rows': dict(rows)}, a)
            s.assertGreater(top['fp_px']['stock_0'], 300); s.assertNotIn(J.RC_GATE, [c for c, _ in J.verdict(top, a)])
    def test_analyse_iou_camo_mask_per_arm_and_pre_pan(s):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'shots')); a = args('--mask-top', '10'); rows = {}
            def img(name, shadow=None, camo=False, row=True):
                x = np.full((100, 100), 200, 'uint8')
                if shadow: x[40:60, shadow:shadow + 20] = 100
                if camo: x[70:100, 0:50] = 30
                Image.fromarray(x).save(os.path.join(d, 'shots', name + '.png'))
                if row: rows[name] = {'shot': 'shots/%s.png' % name, 'camo': True}
            img('ref_off'); rows['ref_off']['camo'] = False; img('off', None, True)
            for i in range(3): img('stock_%d' % i, 20, True); img('batch_%d' % i, 20, True)
            img('pre_pan_camo_off', row=False); img('pre_pan_camo_on', camo=True, row=False)
            t = {'rows': rows, 'pre_pan_shot_off': 'shots/pre_pan_camo_off.png', 'pre_pan_shot_on': 'shots/pre_pan_camo_on.png'}
            top = J.analyse(d, t, a)
            s.assertEqual(top['iou']['control'], 1.0); s.assertEqual(top['iou']['test'], 1.0); s.assertGreater(top['camo_px'], 1000); s.assertGreater(top['pre_pan_camo_px'], 1000)
            s.assertEqual(sorted(top['camo_px_arm']), ['batch_0', 'batch_1', 'batch_2', 'stock_0', 'stock_1', 'stock_2']); s.assertTrue(all(v > 1000 for v in top['camo_px_arm'].values()))
            s.assertTrue(os.path.isfile(os.path.join(d, 'pics', 'batch_camo_on.png')))
            img('batch_1', 60, True); top = J.analyse(d, t, a); s.assertLess(top['iou']['test'], 0.5)
            img('batch_2', 20, False); top = J.analyse(d, t, a); s.assertLess(top['camo_px_arm']['batch_2'], 1000)


if __name__ == '__main__': unittest.main()
