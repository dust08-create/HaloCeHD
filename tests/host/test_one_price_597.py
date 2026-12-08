"""#597: one price for a level load. The fit check (img319_job.command_s / load_price) and the run-time up-front check (_room in _to_game_highlight / _to_game_menu) call the same hw.to_game_price_s;
via=highlight is priced from its own plan; every finished to_game writes a load_wall.tsv row; in_bridge_job survives a status file that is unreadable for a moment (592-d).
Real hw.py / img319_job.py functions run; only the console edges (press, _snap, agent ...) are the scripted console of test_highlight_579, and _room is WRAPPED (recorded, then the real one runs)."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure')); sys.path.insert(0, str(ROOT / 'tests' / 'host'))
with mock.patch.dict(os.environ, {'HW_AGENT_DIR': tempfile.mkdtemp(prefix='t597_'), 'HW_AGENT_PORT': '0'}):
    import xbox_agent  # noqa: F401
import hw
import img319_job as IJ
from test_highlight_579 import Console


class Base(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup)
        s.ag = Path(s.tmp.name) / 'agent'; (s.ag / 'jobs').mkdir(parents=True)
        saved = {k: getattr(hw, k) for k in ('AG', 'TS', 'DEADLINE')}
        hw.AG, hw.TS, hw.DEADLINE = str(s.ag), 1.0, None
        def undo():
            for k, v in saved.items(): setattr(hw, k, v)
        s.addCleanup(undo)

    def walls(s, m, via, vals, kind='to_game'):
        with open(s.ag / 'load_wall.tsv', 'a') as f:
            for v in vals: f.write('2026-12-08T10:00:00\t%s\t%s\t%s\t%.1f\n' % (kind, m, via, v))

    def rows(s):
        try: return [l.split('\t') for l in (s.ag / 'load_wall.tsv').read_text().splitlines()]
        except OSError: return []


class RunTimeRoom(Base):
    """what the real run-time check asks for, recorded by a wrapper around the real _room"""
    def patch_console(s, con):
        notes_gate = lambda notes: None
        for n, v in dict(press=con.press, nap=lambda *a: None, keep=lambda: None, _vpad=lambda: None, _snap=con.snap, _live_snap=con.snap, agent=con.agent,
                         _unsplit_menu=lambda notes: False, _menu_widget_gate=notes_gate, _menu_last_set=lambda m, dv=hw._KEEP_DIFF: None,
                         _wait_map=lambda want, end: con.map == want, _wait_ticking=lambda end: con.snap(), _difficulty=lambda: con.diff, _players=lambda: (1, 0),
                         _menu_rec=lambda: {}, resume=lambda: None, to_menu=lambda: None).items():
            p = mock.patch.object(hw, n, v); p.start(); s.addCleanup(p.stop)

    def asked(s, via, m='c40', left=None):
        """the sec the real run-time check of `via` asked _room for (the real _room still ran, with `left` s in the call when given); raises what it raises"""
        asked = []; real = hw._room
        class Stop(Exception): pass
        def wrapper(sec, what): asked.append(sec); real(sec, what); raise Stop()                    # (the real check ran and did not refuse: stop here, the presses are not under test)
        s.patch_console(Console()); hw.DEADLINE = None if left is None else time.time() + left
        with mock.patch.object(hw, '_room', wrapper):
            try:
                if via == 'highlight': hw._to_game_highlight(m, m, 1, 'normal', False, time.time() + 9999, [], [], lambda loaded, a: {'loaded': loaded}, hw.LOAD_DRAWN)
                else:
                    con = Console(); con.map = 'ui'
                    hw._to_game_menu(m, m, 1, 'normal', False, time.time() + 9999, [], [], lambda loaded, a: {'loaded': loaded})
            except Stop: pass
            except hw.NotSent: raise
        return asked[0]

    def fit(s, *cmd): return IJ.command_s(hw, list(cmd), 0)

    def test_highlight_run_time_asks_exactly_what_the_fit_prices_with_data_and_never_more_without(s):
        s.assertEqual(s.asked('highlight'), hw.highlight_room())                                       # no data: the highlight plan's own worst case ...
        s.assertLessEqual(s.asked('highlight'), s.fit('to_game', 'c40', 'via=highlight'))               # ... which the fit (it also pays for the menu fall-back) never undercuts
        s.walls('c40', 'highlight', [54, 58, 60, 54, 55])
        s.assertEqual(s.asked('highlight'), s.fit('to_game', 'c40', 'via=highlight')); s.assertEqual(s.fit('to_game', 'c40', 'via=highlight'), hw.LOAD_FLOOR_S)

    def test_menu_run_time_asks_exactly_what_the_fit_prices(s):
        s.assertEqual(s.asked('menu'), s.fit('to_game', 'c40', 'via=menu'))
        s.walls('c40', 'menu', [90, 95, 100, 94]); s.assertEqual(s.asked('menu'), s.fit('to_game', 'c40', 'via=menu')); s.assertEqual(s.fit('to_game', 'c40', 'via=menu'), 100.0)

    def test_pc_is_one_price_too(s):
        s.assertEqual(hw.to_game_price_s('c40', 'pc')[0], s.fit('to_game', 'c40', 'via=pc'))

    def test_a_job_shaped_like_579_c_the_fit_passes_runs(s):
        """579-c: c40 via=highlight with 530 s left in the call; the fit said 213 s, run time wanted 625 and refused"""
        s.walls('c40', 'highlight', [54, 58, 54])
        price = s.fit('to_game', 'c40', 'via=highlight'); s.assertLess(price, 530)
        s.assertEqual(s.asked('highlight', left=530), price)                                      # not refused (no NotSent)

    def test_fit_and_run_time_agree_for_every_budget_left_in_the_call(s):
        for data in (False, True):
            if data: s.walls('c40', 'highlight', [54, 58, 54])
            price = s.fit('to_game', 'c40', 'via=highlight')
            for left in (price - 20, price + 20, 435, 530):
                try: s.asked('highlight', left=left); refused = False
                except hw.NotSent: refused = True
                if refused: s.assertGreater(price, left, (data, left, price))                         # refused at run time only when the fit price does not fit either
                if left >= price: s.assertFalse(refused, (data, left, price))                          # a job the fit passes is never refused

    def test_without_data_a_budget_below_the_highlight_room_is_refused(s):
        with s.assertRaises(hw.NotSent): s.asked('highlight', m='a30', left=hw.highlight_room() - 30)

    def test_the_fit_pays_for_the_menu_fallback_of_a_highlight(s):
        s.assertEqual(s.fit('to_game', 'c40', 'via=highlight'), hw.to_game_price_s('c40', 'menu')[0])
        s.walls('c40', 'menu', [600] * 5); s.assertEqual(s.fit('to_game', 'c40', 'via=highlight'), 600.0)


class WalkConsole(Console):
    """the ui map; a lost 2nd press makes the highlight fail, the B x 3 follows, then the menu walk (its plan) loads c40"""
    def __init__(s, plan_len): super().__init__(fail_at=1); s.plan_len, s.after_b = plan_len, 0

    def press(s, b, *a, **k):
        if s.fail_at is not None and len(s.log) == s.fail_at: s.fail_at = None; s.log.append('FAIL ' + b); raise hw.HwError('press lost')
        s.log.append(b)
        if s.log[-3:] == ['B', 'B', 'B']: s.after_b = 0; return
        if 'B' in s.log: s.after_b += 1
        if s.after_b == s.plan_len: s.map, s.diff = 'c40', 1


class HighlightFallsBackIntoTheWalk(RunTimeRoom):
    """F1: the highlight passed its own room, the presses are sent, then it fails and the REAL _to_game_menu runs inside the deadline to_game set (the highlight step): never refused half-way"""
    def run_fallback(s):
        con = WalkConsole(len(hw.menu_plan('c40', 1, hw.MENU_DIFF_START, None))); s.patch_console(con)
        hw.JOB, hw.JOB_SOFT = True, None; s.addCleanup(setattr, hw, 'JOB', False); s.addCleanup(setattr, hw, 'JOB_SOFT', None)
        t0 = time.time(); hw.DEADLINE = t0 + hw.to_game_step_s(hw.highlight_timeout_s(), 'highlight'); first = hw.DEADLINE
        notes, sent = [], []
        with mock.patch.object(hw, '_wait_game', lambda end: con.map == 'c40'), mock.patch.object(hw, '_menu_rec', lambda: {}):
            r = hw._to_game_highlight('c40', 'c40', 1, 'normal', False, t0 + hw.highlight_timeout_s(), notes, sent, lambda loaded, a: {'loaded': loaded, 'notes': notes})
        return r, notes, con, first

    def test_no_data(s):
        r, notes, con, first = s.run_fallback()
        s.assertTrue(r['loaded']); s.assertTrue(any('full menu walk' in n for n in notes)); s.assertTrue(any('highlight fall-back' in n for n in notes)); s.assertGreater(hw.DEADLINE, first)
        s.assertEqual(con.map, 'c40')

    def test_a_p90_above_the_highlight_step(s):
        s.walls('c40', 'menu', [600] * 5); s.assertGreater(hw.to_game_price_s('c40', 'menu')[0], hw.to_game_step_s(hw.highlight_timeout_s(), 'highlight'))
        r, notes, con, first = s.run_fallback()
        s.assertTrue(r['loaded']); s.assertGreater(hw.DEADLINE, first)

    def test_a_walk_with_no_presses_sent_is_still_refused_up_front(s):
        s.patch_console(Console()); hw.DEADLINE = time.time() + 100
        with s.assertRaises(hw.NotSent): hw._to_game_menu('c40', 'c40', 1, 'normal', False, time.time() + 9999, [], [], lambda l, a: {})


class OwnPlan(Base):
    def test_highlight_is_priced_from_its_plan_not_the_menu_walk(s):
        plan = sum(t for _, t in hw.highlight_plan()) + hw.MENU_LOAD_S + hw.MENU_GATE_S + hw.HIGHLIGHT_PC_S
        s.assertEqual(hw.highlight_timeout_s(), plan); s.assertEqual(hw.default_timeout_s('highlight'), plan)
        s.assertLess(hw.to_game_step_s(plan, 'highlight'), hw.to_game_step_s(300, 'menu'))
        s.assertLess(hw.to_game_price_s('c40', 'highlight')[0], 500)                                  # (was 625 and refused with 530 left)
        s.assertEqual(hw.default_timeout_s('menu'), 300); s.assertEqual(hw.default_timeout_s('pc'), 150)

    def test_the_step_deadline_covers_the_room_and_the_link_wait(s):
        s.assertGreaterEqual(hw.to_game_step_s(hw.highlight_timeout_s(), 'highlight'), hw.highlight_room() + hw.LINK_WAIT_S * hw.TS)

    def test_the_fit_function_is_hw_s(s):
        s.walls('c40', 'highlight', [100, 100, 100]); s.assertEqual(IJ.load_wall_s(hw, 'to_game', 'c40', 1000.0), hw.load_wall_s('to_game', 'c40', 1000.0))
        s.assertEqual((IJ.LOAD_LAST_N, IJ.LOAD_MIN_N, IJ.LOAD_PCT, IJ.LOAD_FLOOR_S), (hw.LOAD_LAST_N, hw.LOAD_MIN_N, hw.LOAD_PCT, hw.LOAD_FLOOR_S))

    def test_a_scene_is_never_priced_below_its_to_game(s):
        (s.ag / 'hw_scenes.json').write_text(json.dumps({'battle1': {'map': 'c40', 'difficulty': 1}}))
        s.walls('c40', 'menu', [20, 20, 20], kind='scene')                                            # scene data only: the to_game inside it is priced at its worst case
        s.assertEqual(IJ.command_s(hw, ['scene-load', 'battle1'], 0), hw.to_game_price_s('c40', 'menu')[0])
        s.walls('c40', 'menu', [20, 20, 20]); s.assertEqual(IJ.command_s(hw, ['scene-load', 'battle1'], 0), hw.LOAD_FLOOR_S)


class LoadWallRows(Base):
    def run_to_game(s, con, via='highlight'):
        patches = dict(need=lambda: None, _wait_link=lambda e: True, _step_deadline=lambda *a: None, _snap=con.snap, _live_snap=con.snap, press=con.press, nap=lambda *a: None,
                       keep=lambda: None, _vpad=lambda: None, agent=con.agent, _unsplit_menu=lambda n: False, _menu_widget_gate=lambda n: None, _menu_last_set=lambda *a, **k: None,
                       _wait_map=lambda want, end: con.map == want, _wait_ticking=lambda end: con.snap(), _difficulty=lambda: con.diff, _players=lambda: (1, 0),
                       _menu_rec=lambda: {}, resume=lambda: None, log=lambda *a, **k: None)
        for n, v in patches.items(): p = mock.patch.object(hw, n, v); p.start(); s.addCleanup(p.stop)
        return hw.to_game('c40', 'normal', via=via)

    def test_a_finished_highlight_load_writes_a_highlight_row(s):
        r = s.run_to_game(Console())
        s.assertTrue(r['loaded']); s.assertEqual([x[1:4] for x in s.rows()], [['to_game', 'c40', 'highlight']])

    def test_a_fallback_to_the_full_walk_still_writes_a_row(s):
        con = Console(fail_at=1)
        def walk(m, want, dv, difficulty, fresh, end, notes, sent, done): con.map, con.diff = 'c40', 1; return done(True, 1)
        with mock.patch.object(hw, '_to_game_menu', walk): r = s.run_to_game(con)
        s.assertTrue(r['loaded']); s.assertEqual([x[1:4] for x in s.rows()], [['to_game', 'c40', 'menu']])        # the fallback is a menu-walk sample

    def test_a_load_that_was_already_there_writes_nothing(s):
        con = Console(); con.map, con.diff = 'c40', 1; s.run_to_game(con, via='pc'); s.assertEqual(s.rows(), [])

    def test_a_locked_file_is_retried_not_lost(s):
        real = open; n = []
        def flaky(path, *a, **k):
            if str(path).endswith('load_wall.tsv') and 'a' in (a[0] if a else k.get('mode', '')) and len(n) < 2: n.append(1); raise PermissionError('locked')
            return real(path, *a, **k)
        with mock.patch('builtins.open', flaky): hw._load_wall_note('to_game', 'a10', 'highlight', 314.3)
        s.assertEqual(len(n), 2); s.assertEqual([x[1:5] for x in s.rows()], [['to_game', 'a10', 'highlight', '314.3']])


class InBridgeJob(Base):
    """592-d: a scene-load died on `agent peek touches the console outside a bridge job` after its copy was sent. The bridge rewrites jobs/<id>.status.json every 2 s; a read that fails
    for a moment must not end the job in the job's own eyes"""
    def setUp(s):
        super().setUp(); hw._JOBOK.clear(); s.addCleanup(hw._JOBOK.clear); s.t = time.time()
        s.status = s.ag / 'jobs' / '597-t.status.json'; s.status.write_text(json.dumps({'state': 'running'}))
        env = mock.patch.dict(os.environ, {'HW_JOB_ID': '597-t', 'HW_JOB_END': '%.3f' % (s.t + 1000)}); env.start(); s.addCleanup(env.stop)

    def test_a_running_job_is_seen_and_a_job_that_is_not_running_is_not(s):
        s.assertTrue(hw.in_bridge_job(s.t)); s.status.write_text(json.dumps({'state': 'failed'})); s.assertFalse(hw.in_bridge_job(s.t + 25))

    def test_a_readable_non_running_status_clears_the_grace(s):
        s.assertTrue(hw.in_bridge_job(s.t)); s.status.write_text(json.dumps({'state': 'failed'})); s.assertFalse(hw.in_bridge_job(s.t + 25, read=True))
        s.assertNotIn((hw.AG, '597-t'), hw._JOBOK)
        with mock.patch.object(hw, 'read_json', side_effect=PermissionError('locked')): s.assertFalse(hw.in_bridge_job(s.t + 26, read=True))   # the end of the job is not undone by a later unreadable read

    def test_an_unreadable_status_file_keeps_a_job_seen_running_for_reads_only(s):
        s.assertEqual(hw.JOBOK_GRACE_S, 30.0); s.assertTrue(hw.in_bridge_job(s.t)); s.status.write_text('{"state": "run')               # a truncated write
        with mock.patch.object(hw, 'read_json', side_effect=PermissionError('locked')):
            s.assertTrue(hw.in_bridge_job(s.t + 25, read=True))                                     # the cache (20 s) is over: the file is read, fails, the grace holds for a read
            s.assertFalse(hw.in_bridge_job(s.t + 25))                                               # ... never for a write
            s.assertFalse(hw.in_bridge_job(s.t + hw.JOBOK_GRACE_S + 5, read=True))                  # ... and not for ever

    def test_need_job_gives_the_grace_to_a_peek_but_not_to_a_poke(s):
        s.assertTrue(hw.in_bridge_job(s.t))
        with mock.patch.object(hw, 'read_json', side_effect=PermissionError('locked')), mock.patch.object(hw.time, 'time', lambda: s.t + 25):
            hw.need_job('agent peek'); hw.need_job('agent health')
            with s.assertRaises(hw.NotSent): hw.need_job('agent poke')
            with s.assertRaises(hw.NotSent): hw.need_job('agent load_map')

    def test_a_job_never_seen_running_is_not_a_job_when_its_file_is_unreadable(s):
        s.status.write_text('not json'); s.assertFalse(hw.in_bridge_job(s.t))

    def test_the_job_end_still_ends_it(s):
        s.assertTrue(hw.in_bridge_job(s.t)); s.assertFalse(hw.in_bridge_job(s.t + 1001))

    def test_variables_set_by_hand_are_not_enough(s):
        s.status.unlink(); s.assertFalse(hw.in_bridge_job(s.t))


class ReadyWhilePromoting(Base):
    """584-a: ensure_build's readiness wait met `agent busy ['running: deferred_promote']` (the #584 promote uploads dev.xbe, ~40 s), waited it out and warned. The real _wait_deploy_ready runs; only status() (the agent's answer) and the drawn view are scripted."""
    def setUp(s): super().setUp(); hw.TS = 0.05                                                       # (the 20 s window is 1 s)

    def run_ready(s, st, drawn, polls=None):
        """st: the status dict, or a function of the poll number (so a promote can finish); polls counts status() reads"""
        out = {}; n = []
        def status(*a, **k): n.append(1); return dict(st(len(n)) if callable(st) else st, pong_age_s=0.5)
        with mock.patch.object(hw, 'status', status), mock.patch.object(hw, '_wait_drawn', drawn), mock.patch.object(hw, 'nap', lambda *a: time.sleep(0.01)), \
             mock.patch.object(hw, '_sidecar_tag', lambda t: None), mock.patch('sys.stderr') as err:
            t0 = time.time(); hw._wait_deploy_ready(out, 't584pta'); errs = ''.join(str(c.args[0]) for c in err.write.call_args_list)
        return out['ready'], errs, time.time() - t0

    def test_a_promote_still_pending_at_the_window_end_is_alive_but_not_settled(s):
        def drawn(*a): raise AssertionError('no drawn view while the agent still promotes')
        r, errs, took = s.run_ready({'pong': {'build': 't584pta'}, 'promote': {'pending': {'tag': 't584pta'}}}, drawn)
        s.assertTrue(r['promote']); s.assertFalse(r['settled']); s.assertIn('picture was not looked at', r['note']); s.assertNotIn('WARN', errs)
        s.assertLess(took, hw.DEPLOY_READY_S * hw.TS + 1.5)                                         # bounded by the window, not by the promote

    def test_when_the_promote_finishes_the_picture_is_looked_at(s):
        seen = []
        def drawn(*a): seen.append(a); return {'drawn': True}
        st = lambda i: {'pong': {'build': 't584pta'}, 'promote': {'pending': {'tag': 't584pta'}} if i < 6 else {}}
        r, errs, _ = s.run_ready(st, drawn)
        s.assertEqual(len(seen), 1); s.assertEqual(r['drawn'], True); s.assertNotIn('promote', r); s.assertNotIn('WARN', errs)

    def test_a_busy_deferred_promote_answer_from_the_view_is_alive_too(s):
        def drawn(*a): raise hw.NotSent("not sent: the agent is busy ['running: deferred_promote']")
        r, errs, _ = s.run_ready({'pong': {'build': 't584pta'}}, drawn)
        s.assertTrue(r['promote']); s.assertNotIn('WARN', errs)

    def test_another_busy_answer_still_warns(s):
        def drawn(*a): raise hw.NotSent("not sent: the agent is busy ['running: deploy_net']")
        r, errs, _ = s.run_ready({'pong': {'build': 't584pta'}}, drawn)
        s.assertNotIn('promote', r); s.assertIn('WARN', errs)

    def test_a_promote_of_another_build_is_not_this_one(s):
        r, errs, _ = s.run_ready({'pong': {'build': 't584pta'}, 'promote': {'pending': {'tag': 'tOTHER'}}}, lambda *a: {'drawn': True})
        s.assertNotIn('promote', r); s.assertEqual(r['drawn'], True)


if __name__ == '__main__':
    unittest.main()
