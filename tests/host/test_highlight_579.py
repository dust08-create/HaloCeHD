"""#579: to_game via=highlight (START, A, A, A, A, then a PC load_map). The real _to_game_highlight / _to_game_loop / highlight_plan / highlight_ready / to_game_step_s run;
only the console edges are replaced by a small scripted console (press, _snap, agent, the difficulty / players peeks, _menu_widget_gate's screenshot)."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
with mock.patch.dict(os.environ, {'HW_AGENT_DIR': tempfile.mkdtemp(prefix='t579_'), 'HW_AGENT_PORT': '0'}):
    import xbox_agent  # noqa: F401
import hw


class Console:
    """a scripted console: the ui map until the 4th press after START (the level pick), then `first` (map, difficulty) loads; a PC load_map switches to the asked map"""
    def __init__(s, first=('a10', 1), tick_after=1, fail_at=None, never_leaves=False):
        s.map, s.diff, s.first, s.tick_after = 'ui', 1, first, tick_after
        s.log, s.snaps_in_level, s.fail_at, s.never_leaves = [], 0, fail_at, never_leaves

    def press(s, b, *a, **k):
        if s.fail_at is not None and len(s.log) == s.fail_at: s.log.append('FAIL ' + b); raise hw.HwError('press lost')
        s.log.append(b)
        if s.map == 'ui' and s.log[-5:] == ['START', 'A', 'A', 'A', 'A'] and not s.never_leaves: s.map, s.diff = s.first

    def snap(s, *a, **k):
        if s.map == 'ui': return dict(screen='menu', map='ui', paused=False, ticks_advancing=False)
        s.snaps_in_level += 1
        return dict(screen='game', map=s.map, paused=False, ticks_advancing=s.snaps_in_level > s.tick_after)

    def agent(s, cmd, *a, **k):
        s.log.append('agent:%s:%s:%s' % (cmd, k.get('map'), k.get('difficulty')))
        if cmd == 'load_map': s.map, s.diff = k['map'], hw.DIFFS.index(k['difficulty'])
        return {}


class Highlight(unittest.TestCase):
    def run_it(s, con, want='c40', dv=1, policy=hw.LOAD_DRAWN, fresh=False, rec=None, gate=lambda notes: None):
        notes, sent, last = [], [], []
        def done(loaded, attempt): return dict(loaded=loaded or bool(sent), attempts=attempt, map=con.map, notes=notes)
        patches = [mock.patch.object(hw, n, v) for n, v in dict(
            press=con.press, nap=lambda *a: None, keep=lambda: None, _vpad=lambda: None, _snap=con.snap, _live_snap=con.snap, agent=con.agent,
            _unsplit_menu=lambda notes: False, _menu_widget_gate=gate, _menu_last_set=lambda m, dv=hw._KEEP_DIFF: last.append((m, dv)),
            _wait_map=lambda want, end: con.map == want, _wait_ticking=lambda end: con.snap(), _difficulty=lambda: con.diff, _players=lambda: (1, 0),
            _menu_rec=lambda: rec or {}, resume=lambda: None, to_menu=lambda: None).items()]
        for p in patches: p.start(); s.addCleanup(p.stop)
        s.last = last
        return hw._to_game_highlight('c40' if want == 'c40' else want, want, dv, hw.DIFFS[dv], fresh, time.time() + 30, notes, sent, done, policy), notes

    def test_the_plan_is_exactly_five_presses_and_no_walk(s):
        s.assertEqual([b for b, _ in hw.highlight_plan()], ['START', 'A', 'A', 'A', 'A'])
        s.assertEqual([t for _, t in hw.highlight_plan()], [hw.MENU_NAP[b] for b in ('START', 'A', 'A', 'A', 'A')])

    def test_five_presses_then_the_load_map_and_nothing_else(s):
        con = Console(); r, notes = s.run_it(con)
        s.assertEqual(con.log, ['START', 'A', 'A', 'A', 'A', 'agent:load_map:c40:normal']); s.assertEqual(con.map, 'c40'); s.assertTrue(r['loaded'])
        s.assertNotIn('LEFT', con.log); s.assertNotIn('UP', con.log); s.assertNotIn('DOWN', con.log)

    def test_the_default_policy_waits_until_the_first_level_ticks(s):
        s.assertEqual(hw.HIGHLIGHT_LOAD_AFTER, hw.LOAD_DRAWN)
        con = Console(tick_after=4); s.run_it(con)
        s.assertGreaterEqual(con.snaps_in_level, 5)                      # polled until ticks advanced, before any load_map
        s.assertLess(con.log.index('A'), con.log.index('agent:load_map:c40:normal'))

    def test_the_early_policy_loads_while_the_level_is_not_ticking_yet(s):
        con = Console(tick_after=99); s.run_it(con, policy=hw.LOAD_EARLY)
        s.assertEqual(con.log[-1], 'agent:load_map:c40:normal'); s.assertLessEqual(con.snaps_in_level, 3)

    def test_ready_points(s):
        v = lambda scr, t: dict(screen=scr, ticks_advancing=t)
        s.assertFalse(hw.highlight_ready(hw.LOAD_EARLY, v('menu', False))); s.assertTrue(hw.highlight_ready(hw.LOAD_EARLY, v('game', False)))
        s.assertFalse(hw.highlight_ready(hw.LOAD_DRAWN, v('game', False))); s.assertTrue(hw.highlight_ready(hw.LOAD_DRAWN, v('game', True)))

    def test_a_highlighted_level_that_is_already_wanted_sends_no_load_map(s):
        con = Console(first=('c40', 1)); r, notes = s.run_it(con)
        s.assertEqual(con.log, ['START', 'A', 'A', 'A', 'A']); s.assertTrue(r['loaded'])           # the menu did load it: reported loaded, nothing sent by the PC

    def test_same_map_other_difficulty_is_loaded(s):
        con = Console(first=('c40', 0)); s.run_it(con)
        s.assertEqual(con.log[-1], 'agent:load_map:c40:normal')

    def test_a_failed_press_on_the_ui_map_backs_out_and_walks_the_full_menu(s):
        con = Console(fail_at=2); called = []
        with mock.patch.object(hw, '_to_game_menu', lambda *a, **k: called.append(a[1]) or 'walked'):
            r, notes = s.run_it(con)
        s.assertEqual(r, 'walked'); s.assertEqual(called, ['c40']); s.assertEqual(con.log[-3:], ['B', 'B', 'B']); s.assertTrue(any('full menu walk' in n for n in notes))

    def test_no_level_after_the_presses_falls_back(s):
        con = Console(never_leaves=True); called = []
        with mock.patch.object(hw, '_to_game_menu', lambda *a, **k: called.append(1) or 'walked'), mock.patch.object(hw, 'MENU_LOAD_S', 0.05), mock.patch.object(hw, 'TS', 0.02):
            r, notes = s.run_it(con)
        s.assertEqual(r, 'walked'); s.assertEqual(called, [1])

    def test_not_on_the_ui_map_goes_straight_to_the_menu_path(s):
        con = Console(); con.map = 'a10'; called = []
        with mock.patch.object(hw, '_to_game_menu', lambda *a, **k: called.append(1) or 'walked'):
            r, notes = s.run_it(con)
        s.assertEqual(called, [1]); s.assertEqual(con.log, [])                                      # not one press from the highlight path

    def test_the_menu_records_the_level_and_under_drawn_also_the_difficulty(s):
        con = Console(first=('a10', 2)); s.run_it(con); s.assertEqual(s.last[0], ('a10', 2))          # what the menu chose, read once the level ticks
        con = Console(first=('a10', 2)); s.run_it(con, policy=hw.LOAD_EARLY); s.assertEqual(s.last[0], ('a10', hw._KEEP_DIFF))   # early: the difficulty is not read mid-load

    def test_a_lost_first_press_falls_back(s):
        con = Console(fail_at=0); called = []
        with mock.patch.object(hw, '_to_game_menu', lambda *a, **k: called.append(1) or 'walked'): r, notes = s.run_it(con)
        s.assertEqual((r, called, con.log[-3:]), ('walked', [1], ['B', 'B', 'B']))

    def test_a_failed_widget_gate_falls_back(s):
        def gate(notes): raise hw.HwError('no menu widget on screen after START')
        con = Console(); called = []
        with mock.patch.object(hw, '_to_game_menu', lambda *a, **k: called.append(1) or 'walked'): r, notes = s.run_it(con, gate=gate)
        s.assertEqual((r, called, con.log), ('walked', [1], ['START', 'B', 'B', 'B']))

    def test_a_timeout_while_the_level_is_already_up_goes_on_to_the_pc_load(s):
        con = Console(tick_after=10 ** 6); called = []
        with mock.patch.object(hw, '_to_game_menu', lambda *a, **k: called.append(1)), mock.patch.object(hw, 'MENU_LOAD_S', 0.05), mock.patch.object(hw, 'TS', 0.02):
            r, notes = s.run_it(con)
        s.assertEqual(called, []); s.assertEqual(con.log, ['START', 'A', 'A', 'A', 'A', 'agent:load_map:c40:normal']); s.assertEqual(s.last[0], ('a10', hw._KEEP_DIFF))

    def test_an_unreadable_console_does_not_mask_the_original_error_nor_press_blind(s):
        con = Console(never_leaves=True); real = con.snap; n = []
        def snap(*a, **k):
            n.append(1)
            if len(n) > 1: raise hw.HwError('status unreadable')
            return real()
        con.snap = snap
        with mock.patch.object(hw, '_to_game_menu', lambda *a, **k: 'walked'), mock.patch.object(hw, 'MENU_LOAD_S', 0.05), mock.patch.object(hw, 'TS', 0.02), \
             s.assertRaises(hw.HwError):
            s.run_it(con)
        s.assertNotIn('B', con.log)

    def test_fresh_reloads_a_matching_level(s):
        con = Console(first=('c40', 1)); s.run_it(con, fresh=True)
        s.assertEqual(con.log[-1], 'agent:load_map:c40:normal')

    def test_auto_from_the_ui_map_picks_highlight_and_pc_stays_pc(s):
        got = []
        base = [mock.patch.object(hw, n, v) for n, v in dict(need=lambda: None, _wait_link=lambda e: True, _snap=lambda *a, **k: dict(screen='menu'),
                _step_deadline=lambda *a: None, _to_game_highlight=lambda *a, **k: got.append(('highlight', a[-1])) or {},
                _to_game_loop=lambda *a, **k: got.append(('pc',)) or {}).items()]
        for p in base: p.start(); s.addCleanup(p.stop)
        hw.to_game('c40'); hw.to_game('c40', via='pc'); hw.to_game('c40', load_after='early')
        s.assertEqual(got, [('highlight', hw.LOAD_DRAWN), ('pc',), ('highlight', hw.LOAD_EARLY)])
        with s.assertRaisesRegex(hw.HwError, 'load_after'): hw.to_game('c40', load_after='soon')

    def test_pricing_covers_the_menu_fallback_and_is_dearer_than_pc(s):
        s.assertLess(hw.to_game_step_s(hw.highlight_timeout_s(), 'highlight'), hw.to_game_step_s(300, 'menu'))      # #597: its own plan, not the walk with three relaunches
        s.assertGreater(hw.to_game_step_s(hw.highlight_timeout_s(), 'highlight'), hw.to_game_step_s(150, 'pc'))
        s.assertLess(hw.highlight_room(), hw.menu_room(hw.menu_plan('c40', 1, 1)))                 # five presses are cheaper than the walk to c40


if __name__ == '__main__':
    unittest.main()
