"""#425: hw menu_ready / menu_path against the hw Sim (the console + agent as ASSUMPTIONS says): the real menu_widget_view (a Sim BMP with / without the footer rule)
and the real presses; only the console is the Sim. Plus the fit-check estimates and the hk- set_good allowance."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
import hw
import img319_job as IJ


class VirtualClock:
    """#428: hw.time as a counter: sleep advances it, every read advances it a hair (so a polling loop ends), the wall clock is never read: a scheduler stall under
    load cannot close to_menu's (TS-scaled, 80 ms real) window or move the Sim's own clock. Everything else is the real time module."""
    def __init__(s): s.t = 1.0e9
    def time(s): s.t += 0.0005; return s.t
    def sleep(s, x): s.t += max(0.0, x)
    def __getattr__(s, k): return getattr(time, k)


class Base(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.old = (hw.DRY, hw.TS, hw.MAILBOX_S, hw.MOD, hw.STALL_S, hw.time); hw.time = VirtualClock()
        hw.TS, hw.MAILBOX_S = 0.002, 0.01; hw.STALL_S = 0.05;
        s.old_get = hw.get; s.n = 0
        s.addCleanup(s.cleanup)

    def cleanup(s):
        hw.DRY, hw.TS, hw.MAILBOX_S, hw.MOD, hw.STALL_S, hw.time = s.old; hw.get = s.old_get; s.tmp.cleanup()

    def sim(s, screen='menu', widget=False, **kw):
        m = hw.Sim(screen, 'ui' if screen != 'game' else 'b30'); m.widget = widget
        for k, v in kw.items(): setattr(m, k, v)
        def get(name, local=None, overwrite=False):                  # only the file transfer is replaced: the Sim's own screenshot bytes (real BMP) land in a temp file
            s.n += 1; f = os.path.join(s.tmp.name, 'shot%d.bmp' % s.n)
            with open(f, 'wb') as fh: fh.write(m.shot_bmp())
            return {'local': f}
        hw.get = get; hw.DRY = m; return m


class MenuReady(Base):
    def test_demo_first_start_eaten_then_drawn(s):
        m = s.sim(start_eat=1)                                           # the attract video: the first START is eaten by its transition, the next draws the menu
        r = hw.menu_ready()
        s.assertTrue(m.widget); s.assertEqual(r['presses'], ['START', 'START'] + ['B'] * hw.MENU_ROOT_B); s.assertTrue(r['widget'])    # (#428: the root guard runs on every route)

    def test_found_on_a_sub_page_backs_out_to_the_main_menu(s):
        m = s.sim(widget=True, mstate='carousel'); r = hw.menu_ready()           # the footer rule is on the sub-page too: the look alone would pass
        s.assertIn(m.mstate, (None, 'main')); s.assertEqual(r['presses'], ['B'] * hw.MENU_ROOT_B); s.assertTrue(r['widget'])

    def test_the_root_guard_fails_when_the_widget_is_gone_after_the_b_presses(s):
        m = s.sim(widget=True, mstate='profile'); real = m.pressed
        def drop(port, d):
            real(port, d); m.widget = False
        m.pressed = drop
        with s.assertRaises(hw.HwError): hw.menu_ready()

    def test_the_guard_fails_when_the_b_presses_leave_it_on_a_sub_page(s):       # #428: the footer rule is still there, but it is not the main menu
        m = s.sim(widget=True, mstate='carousel'); real = m.pressed
        def stuck(port, d): real(port, d); m.mstate = 'carousel'
        m.pressed = stuck
        with s.assertRaises(hw.HwError) as e: hw.menu_ready()
        s.assertIn('main menu 0.', str(e.exception))

    def test_the_guard_fails_when_the_b_presses_land_on_a_bare_background(s):    # #428: neither a footer rule nor the main menu is drawn
        m = s.sim(widget=True, mstate='profile'); real = m.pressed
        def bare(port, d): real(port, d); m.widget = False
        m.pressed = bare
        with s.assertRaises(hw.HwError) as e: hw.menu_ready()
        s.assertIn('no drawn menu', str(e.exception))

    def test_the_main_menu_has_no_footer_rule_and_reads_as_the_root(s):          # #428: the real readings on the Sim's pictures
        m = s.sim(widget=True); v = hw.menu_widget_view()
        s.assertFalse(v['widget']); s.assertTrue(v['root']); s.assertTrue(v['drawn']); s.assertEqual(v['rule'], 0.0)
        m.mstate = 'profile'; v = hw.menu_widget_view()
        s.assertTrue(v['widget']); s.assertFalse(v['root']); s.assertTrue(v['drawn'])
        m.widget = False; v = hw.menu_widget_view()
        s.assertFalse(v['drawn']); s.assertEqual(v['main'], 0.0)

    def test_start_that_opens_a_sub_page_is_backed_out_to_the_root(s):          # #428: START drew the menu AND picked Campaign (hardware 425-b)
        m = s.sim(start_eat=0, start_opens=True); r = hw.menu_ready()
        s.assertIn(m.mstate, (None, 'main')); s.assertEqual(r['presses'], ['START'] + ['B'] * hw.MENU_ROOT_B); s.assertTrue(r['widget'])
        s.assertEqual(sum(1 for n in r['notes'] if n.startswith('root guard')), 1)

    def test_menu_path_after_a_start_that_opened_a_sub_page_walks_from_the_root(s):
        m = s.sim(start_eat=0, start_opens=True, menu_dead_end=True); r = hw.menu_path('profile')
        s.assertEqual(r['ready']['presses'], ['START'] + ['B'] * hw.MENU_ROOT_B); s.assertEqual(m.mstate, 'carousel')   # main -> profile list -> edit profile (the Sim's carousel)

    def test_the_guard_runs_once_after_to_menu(s):
        m = s.sim('game'); r = hw.menu_ready()
        s.assertEqual(r['presses'], ['B'] * hw.MENU_ROOT_B); s.assertEqual(len(r['notes']), 2)

    def test_bare_background_that_no_press_draws_fails_the_job(s):
        s.sim(start_eat=None)                                            # after to_menu (load_map ui): nothing answers (#225)
        with s.assertRaises(hw.HwError) as e: hw.menu_ready()
        s.assertIn('no drawn menu', str(e.exception)); s.assertIn('START START B', str(e.exception))

    def test_in_a_level_leaves_by_the_pause_menu_and_proves_the_widget(s):
        m = s.sim('game'); r = hw.menu_ready()
        s.assertEqual(m.screen, 'menu'); s.assertTrue(m.widget); s.assertIn('left the level via the pause menu', r['notes'])

    def test_to_menu_failed_in_a_level_presses_start_then_fails(s):
        m = s.sim('game', quit_refused=True)                             # the pause menu's quit does nothing: to_menu raises, menu_ready goes on with START
        with s.assertRaises(hw.HwError) as e: hw.menu_ready()
        s.assertIn('to_menu failed', str(e.exception)); s.assertTrue(any(p['buttons'] & 0x10 for p in m.presses))

    def test_in_a_level_whose_quit_leaves_a_bare_background_fails(s):
        s.sim('game', quit_bare=True)
        with s.assertRaises(hw.HwError): hw.menu_ready()


class MenuGate(Base):
    def test_gate_on_the_main_menu_root_passes_without_an_extra_start(s):    # #428: the root has no footer rule
        m = s.sim(widget=True); notes = []
        hw._menu_widget_gate(notes)
        s.assertEqual(m.presses, []); s.assertFalse(any('START once more' in n for n in notes))

    def test_gate_on_a_bare_background_still_fails(s):
        s.sim(widget=False)
        with s.assertRaises(hw.HwError): hw._menu_widget_gate([])


class MainMenuRule(unittest.TestCase):
    """#428: main_menu_fraction's pixel rule on synthetic 1280x720 pictures (numbers measured on hardware shots: the main menu 1806 rows lit 16..53 %, logo 15 %)"""
    W, H = 1280, 720

    def pic(s, fill=(10, 10, 20), items=(), logo=None):
        px = bytearray(bytes(fill) * (s.W * s.H))
        def box(x0, x1, y0, y1, c):
            for y in range(y0, y1):
                px[(y * s.W + x0) * 3:(y * s.W + x1) * 3] = bytes(c) * (x1 - x0)
        for (y0, y1), c in items: box(560, 720, y0 + 8, y1 - 8, c)
        if logo: box(300, 560, 200, 240, logo)
        return s.W, s.H, bytes(px)

    def frac(s, pic): return hw._main_menu(*pic)

    ITEMS = lambda s, rows=hw.MAIN_ITEM_ROWS: [(rows[0], (240, 240, 240))] + [(r, (30, 80, 130)) for r in rows[1:]]

    def test_drawn_main_menu_passes_and_bare_background_does_not(s):
        s.assertEqual(s.frac(s.pic(items=s.ITEMS(), logo=(230, 230, 240))), 1.0)
        s.assertEqual(s.frac(s.pic()), 0.0)

    def test_menu_without_the_logo_or_with_a_missing_row_fails(s):
        s.assertLess(s.frac(s.pic(items=s.ITEMS())), hw.MAIN_MENU_MIN)
        s.assertLess(s.frac(s.pic(items=s.ITEMS()[:3], logo=(230, 230, 240))), hw.MAIN_MENU_MIN)        # (a level / the Load Level page: the last row empty)

    def test_a_blue_sky_or_a_white_scene_fails(s):
        s.assertLess(s.frac(s.pic(fill=(30, 80, 130), logo=(230, 230, 240))), hw.MAIN_MENU_MIN)        # rows fully blue: over the 60 % cap
        s.assertLess(s.frac(s.pic(fill=(245, 245, 245), logo=(230, 230, 240))), hw.MAIN_MENU_MIN)      # white snow: no blue row


class MenuPath(Base):
    def test_page2_walks_every_stage_verified(s):
        m = s.sim(widget=True, menu_dead_end=True); r = hw.menu_path('page2')   # (the Sim has no MOD OPTIONS menu: the last A starts nothing, the widget stays)
        s.assertEqual([x['stage'] for x in r['stages']], ['profile list', 'edit profile', 'MOD OPTIONS', 'page 2']); s.assertTrue(all(x['widget'] for x in r['stages']))
        s.assertEqual(len(m.presses), hw.MENU_ROOT_B * 0 + 3 + 1 + 5 + 2 + hw.MENU_ROOT_B)    # (the menu was found drawn: the root guard's B presses first)

    def test_a_stage_with_no_widget_fails_the_job(s):
        m = s.sim(widget=True)
        real = m.pressed
        def drop(port, d):                                               # the menu goes bare after the profile list opens: the next look must fail
            real(port, d)
            if len(m.presses) == hw.MENU_ROOT_B + 3: m.widget = False
        m.pressed = drop
        with s.assertRaises(hw.HwError) as e: hw.menu_path('page1')
        s.assertIn('no menu widget after profile list', str(e.exception))

    def test_unknown_path_is_refused(s):
        s.sim(widget=True)
        with s.assertRaises(hw.HwError): hw.menu_path('nope')


class FitAndHk(unittest.TestCase):
    def test_estimates(s):
        k = IJ.MENU_TYPICAL * IJ.FIT_MARGIN                                           # #446: typical x margin of the worst-case model
        s.assertAlmostEqual(IJ.command_s(hw, ['menu_ready']), hw.MENU_READY_S * k); s.assertNotIn('menu_ready', IJ.PLAIN_S); s.assertEqual(hw.MENU_LOOK_S, 22.0)
        a, b = IJ.command_s(hw, ['menu_path', 'page1']), IJ.command_s(hw, ['menu_path', 'page4'])
        s.assertGreater(a, IJ.command_s(hw, ['menu_ready'])); s.assertGreater(b, a); s.assertGreater(IJ.command_s(hw, ['menu_path', 'name=page1']), IJ.command_s(hw, ['menu_ready']))

    def test_hk_job_may_set_good_only_the_restore_fallback(s):
        s.assertEqual(hw.HK_SET_GOOD, IJ.RESTORE_GOOD)
        ok = lambda args: hw.job_ticket('hk-x', {'script': 'tools/measure/hw_cmds_job.py', 'args': args}, 't261mrpta')
        s.assertEqual(ok(['set_good', 't291cpta', ';;', 'ensure_build', 't261mrpta', ';;', 'health']), 'hk')
        for bad in (['set_good', 't261mrpta'], ['set_good', 't291cpta', 'extra'], ['set_good'], ['menu_ready']):
            with s.assertRaises(hw.NotSent): ok(bad)


if __name__ == '__main__': unittest.main()
