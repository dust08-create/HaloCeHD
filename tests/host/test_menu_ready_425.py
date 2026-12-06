"""#425: hw menu_ready / menu_path against the hw Sim (the console + agent as ASSUMPTIONS says): the real menu_widget_view (a Sim BMP with / without the footer rule)
and the real presses; only the console is the Sim. Plus the fit-check estimates and the hk- set_good allowance."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
os.environ.setdefault('HW_TIME_SCALE', '0.002'); os.environ.setdefault('HW_MAILBOX_S', '0.01')
import hw
import img319_job as IJ


class Base(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.old = (hw.DRY, hw.TS, hw.MAILBOX_S, hw.MOD)
        hw.TS, hw.MAILBOX_S = 0.002, 0.01; s.old_get = hw.get; s.n = 0
        s.addCleanup(s.cleanup)

    def cleanup(s):
        hw.DRY, hw.TS, hw.MAILBOX_S, hw.MOD = s.old; hw.get = s.old_get; s.tmp.cleanup()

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
        s.assertTrue(m.widget); s.assertEqual(r['presses'], ['START', 'START']); s.assertTrue(r['widget'])

    def test_already_drawn_presses_nothing(s):
        m = s.sim(widget=True); r = hw.menu_ready()
        s.assertEqual(r['presses'], []); s.assertFalse(m.presses)

    def test_bare_background_that_no_press_draws_fails_the_job(s):
        s.sim(start_eat=None)                                            # after to_menu (load_map ui): nothing answers (#225)
        with s.assertRaises(hw.HwError) as e: hw.menu_ready()
        s.assertIn('no drawn menu', str(e.exception)); s.assertIn('START START B', str(e.exception))

    def test_in_a_level_leaves_by_the_pause_menu_and_proves_the_widget(s):
        m = s.sim('game'); r = hw.menu_ready()
        s.assertEqual(m.screen, 'menu'); s.assertTrue(m.widget); s.assertIn('left the level via the pause menu', r['notes'])

    def test_in_a_level_whose_quit_leaves_a_bare_background_fails(s):
        s.sim('game', quit_bare=True)
        with s.assertRaises(hw.HwError): hw.menu_ready()


class MenuPath(Base):
    def test_page2_walks_every_stage_verified(s):
        m = s.sim(widget=True, menu_dead_end=True); r = hw.menu_path('page2')   # (the Sim has no MOD OPTIONS menu: the last A starts nothing, the widget stays)
        s.assertEqual([x['stage'] for x in r['stages']], ['profile list', 'edit profile', 'MOD OPTIONS', 'page 2']); s.assertTrue(all(x['widget'] for x in r['stages']))
        s.assertEqual(len(m.presses), 3 + 1 + 5 + 2)

    def test_a_stage_with_no_widget_fails_the_job(s):
        m = s.sim(widget=True)
        real = m.pressed
        def drop(port, d):                                               # the menu goes bare after the profile list opens: the next look must fail
            real(port, d)
            if len(m.presses) == 3: m.widget = False
        m.pressed = drop
        with s.assertRaises(hw.HwError) as e: hw.menu_path('page1')
        s.assertIn('no menu widget after profile list', str(e.exception))

    def test_unknown_path_is_refused(s):
        s.sim(widget=True)
        with s.assertRaises(hw.HwError): hw.menu_path('nope')


class FitAndHk(unittest.TestCase):
    def test_estimates(s):
        s.assertEqual(IJ.command_s(hw, ['menu_ready']), 125.0)
        a, b = IJ.command_s(hw, ['menu_path', 'page1']), IJ.command_s(hw, ['menu_path', 'page4'])
        s.assertGreater(a, 125.0); s.assertGreater(b, a); s.assertGreater(IJ.command_s(hw, ['menu_path', 'name=page1']), 125.0)

    def test_hk_job_may_set_good_only_the_restore_fallback(s):
        s.assertEqual(hw.HK_SET_GOOD, IJ.RESTORE_GOOD)
        ok = lambda args: hw.job_ticket('hk-x', {'script': 'tools/measure/hw_cmds_job.py', 'args': args}, 't261mrpta')
        s.assertEqual(ok(['set_good', 't291cpta', ';;', 'ensure_build', 't261mrpta', ';;', 'health']), 'hk')
        for bad in (['set_good', 't261mrpta'], ['set_good', 't291cpta', 'extra'], ['set_good'], ['menu_ready']):
            with s.assertRaises(hw.NotSent): ok(bad)


if __name__ == '__main__': unittest.main()
