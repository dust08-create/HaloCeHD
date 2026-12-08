"""#568: the menu tools against the hw Sim (the console + agent as test_menu_ready_425 does): the real menu_widget_view on the Sim's pictures and the real presses.
(1) menu_ready / menu_path carry their own job-mode deadline; (2) menu_path page5 (DYNAMIC RESOLUTION); (3) the focus reset before the root walk, verified by a look, never blind;
(4) menu_value ROW, a peek of the row's set_* symbol; (5) the #567 review LOWs: the readiness marker file."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure')); sys.path.insert(0, str(ROOT / 'tests' / 'host'))
import hw
import img319_job as IJ
from test_menu_ready_425 import Base


class JobBase(Base):
    def setUp(s):
        Base.setUp(s)
        s.old_job = (hw.JOB, hw.DEADLINE, hw.JOB_SOFT, dict(hw.SYMS), hw.AG)
        s.addCleanup(s.restore_job)

    def restore_job(s):
        hw.JOB, hw.DEADLINE, hw.JOB_SOFT, hw.AG = s.old_job[0], s.old_job[1], s.old_job[2], s.old_job[4]
        hw.SYMS.clear(); hw.SYMS.update(s.old_job[3])


class OwnDeadline(JobBase):
    def test_menu_ready_moves_the_call_deadline_out_in_job_mode(s):
        hw.JOB, hw.JOB_SOFT = True, None; s.sim(widget=True); t0 = hw.time.time(); hw.DEADLINE = t0 + 1.0     # a call budget far too small for the looks (job 515-c)
        hw.menu_ready()
        s.assertGreater(hw.DEADLINE, t0 + 0.9 * hw.MENU_READY_S)

    def test_menu_path_moves_it_out_to_the_fit_price(s):
        hw.JOB, hw.JOB_SOFT = True, None; s.sim(widget=True, menu_dead_end=True); t0 = hw.time.time(); hw.DEADLINE = t0 + 1.0
        hw.menu_path('page5')
        s.assertGreater(hw.DEADLINE, t0 + 0.9 * hw.menu_path_s('page5'))

    def test_outside_job_mode_the_deadline_stays_and_the_step_is_not_pushed_out(s):
        hw.JOB, hw.JOB_SOFT = False, None; s.sim(widget=True); hw.DEADLINE = hw.time.time() + 1.0; d = hw.DEADLINE
        hw.menu_ready()
        s.assertEqual(hw.DEADLINE, d)

    def test_the_job_soft_end_still_caps_it(s):
        hw.JOB = True; s.sim(widget=True); t0 = hw.time.time(); hw.JOB_SOFT = t0 + 5.0; hw.DEADLINE = t0 + 1.0
        hw.menu_ready()
        s.assertLessEqual(hw.DEADLINE, t0 + 5.0)

    def test_the_fit_exempts_both_from_the_per_call_budget(s):
        s.assertTrue({'menu_ready', 'menu_path'} <= IJ.step_deadline_cmds(hw))
        s.assertEqual(IJ.budget_problems(hw, [['menu_path', 'page5']], lambda c: 0), [])
        s.assertEqual(IJ.budget_problems(hw, [['menu_ready']], lambda c: 0), [])


class Page5(JobBase):
    def test_page5_is_the_fifth_root_link_after_mod_options(s):
        st = hw.MENU_PATHS['page5']
        s.assertEqual(st[:3], hw.MENU_PATHS['mod_options']); s.assertEqual(st[3], (('DOWN',) * 4 + ('A',), 'page 5'))
        for n in (1, 2, 3, 4): s.assertEqual(hw.MENU_PATHS['page%d' % n][3][0], ('DOWN',) * (n - 1) + ('A',))
        s.assertGreater(hw.menu_path_s('page5'), hw.menu_path_s('page4'))

    def test_the_source_has_five_root_links_and_a_page_5(s):                     # the route matches src/ui_opts.c (UI_ROOT_N 5, six pages)
        text = (ROOT / 'src' / 'ui_opts.c').read_text(encoding='utf-8')
        s.assertIn('#define UI_ROOT_N       5u', text); s.assertIn('s_pg_dyn', text)

    def test_menu_path_page5_walks_every_stage_and_looks_after_each(s):
        m = s.sim(widget=True, menu_dead_end=True); r = hw.menu_path('page5')
        s.assertEqual([x['stage'] for x in r['stages']], ['profile list', 'edit profile', 'MOD OPTIONS', 'page 5']); s.assertTrue(all(x['widget'] for x in r['stages']))
        s.assertEqual(m.mstate, 'diff')                                       # the Sim's last menu page (its menus end at the difficulty list)

    def test_an_unknown_path_names_page5(s):
        with s.assertRaises(hw.HwError) as e: hw.menu_path('page6')
        s.assertIn('page5', str(e.exception))


class FocusReset(JobBase):
    def test_a_main_menu_that_kept_its_focus_is_reset_to_campaign_before_the_walk(s):
        m = s.sim(widget=True, mfocus=1)                                      # MULTIPLAYER: DOWN DOWN A blind would land on GAME DEMOS (job 515-e)
        r = hw.menu_path('profile')
        s.assertEqual(r['ready']['focus_reset'], {'from': 1, 'ups': 1, 'looks': 1}); s.assertEqual(r['ready']['focus'], 1)
        s.assertEqual(m.mstate, 'carousel'); s.assertEqual(m.mfocus, 2)       # main -> profile list (SETTINGS) -> edit profile; never GAME DEMOS

    def test_every_focus_reaches_the_profile_list(s):
        for f in (0, 1, 2, 3):
            m = s.sim(widget=True, mfocus=f); r = hw.menu_path('profile')
            s.assertEqual(r['ready']['focus_reset']['ups'], f); s.assertEqual(m.mstate, 'carousel', f)

    def test_focus_on_campaign_costs_no_press_and_no_extra_look(s):
        m = s.sim(widget=True, menu_dead_end=True); shots = []; real = hw.menu_widget_view
        def counted(): shots.append(1); return real()
        hw.menu_widget_view = counted; s.addCleanup(setattr, hw, 'menu_widget_view', real)
        r = hw.menu_path('profile')
        s.assertEqual(r['ready']['focus_reset'], {'from': 0, 'ups': 0, 'looks': 0}); s.assertEqual(len(shots), 1 + 1 + 2)      # menu_ready: found + root guard; then one per stage

    def test_lost_up_presses_fail_the_job_before_any_walk_press(s):
        m = s.sim(widget=True, mfocus=2, focus_stuck=True)
        with s.assertRaises(hw.HwError) as e: hw.menu_path('profile')
        s.assertIn('not CAMPAIGN', str(e.exception)); s.assertIn('2 looks', str(e.exception))
        s.assertIn(m.mstate, (None, 'main'))                                  # no A was pressed on the wrong item

    def test_a_focus_no_look_can_read_fails_instead_of_assuming_campaign(s):
        m = s.sim(widget=True, mfocus=None)                                   # the main menu is drawn, no item is highlighted
        with s.assertRaises(hw.HwError) as e: hw.menu_path('profile')
        s.assertIn('cannot read which main-menu item', str(e.exception)); s.assertIn(m.mstate, (None, 'main'))

    def test_the_picture_reads_the_focus(s):
        m = s.sim(widget=True)
        for f in (0, 1, 2, 3): m.mfocus = f; s.assertEqual(hw.menu_widget_view()['focus'], f)
        m.mfocus = None; s.assertIsNone(hw.menu_widget_view()['focus'])
        m.mfocus = 1; m.mstate = 'profile'; s.assertIsNone(hw.menu_widget_view()['focus'])        # a sub-page has no main-menu focus

    def test_menu_ready_reports_the_focus_it_saw(s):
        s.sim(widget=True, mfocus=3); s.assertEqual(hw.menu_ready()['focus'], 3)


class MenuValue(JobBase):
    def test_reads_the_set_byte_of_a_row_by_ini_key_symbol_or_index(s):
        m = s.sim(widget=True); hw.SYMS['set_dyn_menu'] = 0x300000; m.w(0x300000, b'\x01')
        for key in ('dynres_menu', 'set_dyn_menu', 'dyn_menu'):
            r = hw.menu_value(key); s.assertEqual((r['value'], r['sym'], r['row']), (1, 'set_dyn_menu', 'dynres_menu'), key)
        m.w(0x300000, b'\x00'); s.assertEqual(hw.menu_value('dynres_menu')['value'], 0)             # it follows the console, not a cache

    def build(s, m, commit, dirty=False):
        """the deployed build the Sim reports (its pong tag) with a sidecar in a temp data dir"""
        import json
        tag = hw.status()['pong']['build']
        d = Path(s.tmp.name) / 'data' / 'builds'; d.mkdir(parents=True, exist_ok=True)
        (d / (tag + '.json')).write_text(json.dumps({'tag': tag, 'commit': commit, 'dirty': dirty}))
        old = os.environ.get('HW_DATA_DIR'); os.environ['HW_DATA_DIR'] = str(Path(s.tmp.name) / 'data')
        s.addCleanup(lambda: os.environ.pop('HW_DATA_DIR', None) if old is None else os.environ.__setitem__('HW_DATA_DIR', old))

    def head(s):
        import subprocess
        return subprocess.run(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()

    def test_a_clean_build_whose_commit_is_here_gives_index_and_position_from_its_own_source(s):
        m = s.sim(widget=True); hw.SYMS['set_msaa_menu'] = 0x300010; m.w(0x300010, b'\x06'); s.build(m, s.head())
        r = hw.menu_value('msaa_menu'); s.assertEqual((r['source'], r['value'], r['position'], r['index']), ('build', 6, 5, 3))
        s.assertNotIn('position_from_checkout', r)
        s.assertEqual(hw.menu_value('3')['row'], 'msaa_menu')                                      # the row index is allowed: it is the build's own table

    def test_a_dirty_build_or_an_unknown_commit_falls_back_and_labels_the_checkout(s):
        for commit, dirty in ((s.head(), True), ('1' * 40, False), ('', False)):
            m = s.sim(widget=True); hw.SYMS['set_msaa_menu'] = 0x300010; m.w(0x300010, b'\x06'); s.build(m, commit, dirty)
            r = hw.menu_value('msaa_menu')
            s.assertTrue(r['source'].startswith('checkout: '), (commit, dirty, r)); s.assertEqual(r['position_from_checkout'], 5); s.assertNotIn('position', r); s.assertIsNone(r['index'])
            with s.assertRaises(hw.NotSent) as e: hw.menu_value('3')
            s.assertIn('use the ini key', str(e.exception))

    def test_a_build_with_no_sidecar_falls_back_the_same_way(s):
        m = s.sim(widget=True); hw.SYMS['set_msaa_menu'] = 0x300010; m.w(0x300010, b'\x06')
        os.environ['HW_DATA_DIR'] = s.tmp.name; s.addCleanup(os.environ.pop, 'HW_DATA_DIR', None)
        s.assertIn('position_from_checkout', hw.menu_value('msaa_menu'))

    def test_an_aa_row_also_gives_the_spinner_position(s):
        m = s.sim(widget=True); hw.SYMS['set_msaa_menu'] = 0x300010; m.w(0x300010, b'\x06')
        r = hw.menu_value('msaa_menu'); s.assertEqual((r['value'], r['position_from_checkout']), (6, 5))        # ini value 6 shows at spinner position 5 (aa_i2p); no matched build here

    def test_the_table_covers_every_row_of_the_source(s):
        rows, i2p = hw._opt_rows(); s.assertEqual(len(rows), 25); s.assertEqual(len(i2p), 10); s.assertEqual(rows[-1], ('set_dyn_menu', 1, 'dynres_menu'))

    def test_an_unknown_row_is_refused_before_anything_is_sent(s):
        s.sim(widget=True)
        with s.assertRaises(hw.NotSent) as e: hw.menu_value('nope')
        s.assertIn('dynres_menu', str(e.exception))

    def test_a_row_the_build_has_no_symbol_for_fails(s):
        s.sim(widget=True); hw.SYMS.pop('set_dyn_menu', None)
        with s.assertRaises(hw.HwError): hw.menu_value('dynres_menu')

    def test_it_is_a_hw_py_command_priced_like_a_peek(s):
        s.assertAlmostEqual(IJ.command_s(hw, ['menu_value', 'dynres_menu']), IJ.TYPICAL_S['menu_value'] * IJ.FIT_MARGIN)
        s.assertNotIn('menu_value', IJ.step_deadline_cmds(hw))


class ReadyMarker(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup); s.old = hw.AG; hw.AG = s.tmp.name; s.addCleanup(setattr, hw, 'AG', s.old)
        s.path = os.path.join(s.tmp.name, hw.READY_FILE)

    def test_the_file_keeps_the_last_200_lines(s):
        for i in range(hw.READY_KEEP + 30): hw._ready_mark('d%d' % i)
        with open(s.path) as f: lines = f.read().split()
        s.assertEqual(len(lines), hw.READY_KEEP); s.assertEqual(lines[-1], 'd%d' % (hw.READY_KEEP + 29)); s.assertEqual(lines[0], 'd30')
        s.assertTrue(hw._ready_seen('d229')); s.assertFalse(hw._ready_seen('d29'))
        s.assertFalse(os.path.exists(s.path + '.tmp'))

    def test_a_corrupt_file_reads_as_not_seen_and_is_replaced_by_the_next_mark(s):
        with open(s.path, 'wb') as f: f.write(b'\xff\xfe\x00bad\n\xc3\x28')
        s.assertFalse(hw._ready_seen('x'))                                    # (ValueError from the decode: not an exception)
        hw._ready_mark('x'); s.assertTrue(hw._ready_seen('x'))

    def test_a_missing_file_is_created(s):
        s.assertFalse(hw._ready_seen('a')); hw._ready_mark('a'); s.assertTrue(hw._ready_seen('a'))


if __name__ == '__main__':
    unittest.main()
