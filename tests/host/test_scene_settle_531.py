"""#531 (#487 S6): the post-deploy readiness wait of ensure_build, the carousel walk of the difference, and the paused state a scene records. The real ensure_build (mock agent
folder of test_deploy_468), the real _wait_drawn / _drawn_view, the real menu_plan / _to_game_menu presses and the real scene_save / scene_load code run; only the console
(the memory reads, the deploy command, the screen snapshot, the buttons) is supplied."""
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tests' / 'host'))
import hw
from test_deploy_468 import Base, TAG


class Console:
    """the console's memory for the readiness reads: gov_gi_seq ticks `step` per read, gov_gpu_busy_last is `busy` (us)"""
    def __init__(s, step=100, busy=10 ** 9): s.seq, s.step, s.busy, s.reads, s.order = 0, step, busy, 0, []
    def resolve(s, name):
        if name not in ('gov_gpu_busy_last', 'gov_gi_seq'): raise AssertionError(name)
        return {'gov_gpu_busy_last': 0x1000, 'gov_gi_seq': 0x1004}[name], name
    def u32(s, a):
        s.reads += 1; s.order.append('read')
        if a == 0x1004: s.seq += s.step; return s.seq
        return s.busy


class Ready(Base):
    def setUp(s):
        super().setUp(); s.con = Console(); s.deploys = 0
        def deploy(cmd, *a, **k):
            s.assertEqual(cmd, 'deploy_net'); s.deploys += 1; s.con.order.append('deploy'); return {'steps': []}
        (s.ag / 'deployed.txt').write_text('2026-12-07T10:00:00 mod/builds/%s.xbe\n' % TAG)
        for n, v in (('agent', deploy), ('_resolve', lambda a: s.con.resolve(a)), ('_u32', lambda a: s.con.u32(a))):
            p = mock.patch.object(hw, n, v); p.start(); s.addCleanup(p.stop)

    def test_a_fresh_deploy_waits_for_a_ticking_drawn_console_not_a_fixed_sleep(s):
        t0 = time.time(); out = hw.ensure_build(TAG); wall = time.time() - t0
        s.assertTrue(out['deployed']); r = out['ready']
        s.assertIs(r['drawn'], True); s.assertGreater(r['frames'], 0); s.assertEqual(r['reads'], 1)       # the first view passed: one view, no more
        s.assertEqual(s.con.order[0], 'deploy'); s.assertEqual(set(s.con.order[1:]), {'read'})              # the reads come after the deploy
        s.assertLess(wall, 5.0); s.assertLess(r['waited_s'], hw.DEPLOY_READY_S)                              # (TS 0.02: a fixed 12 console s would be 0.24 s real, a 20 s window 0.4 s)

    def test_a_console_that_ticks_but_draws_black_ends_the_window_not_the_deploy(s):
        s.con.busy = 0
        out = hw.ensure_build(TAG)
        s.assertTrue(out['deployed']); s.assertIs(out['ready']['drawn'], False); s.assertGreater(out['ready']['reads'], 1)
        s.assertGreaterEqual(out['ready']['waited_s'], hw.DEPLOY_READY_S * hw.TS * 0.9)                      # it waited the whole window, then returned

    def test_a_console_whose_frame_counter_does_not_tick_is_not_ready(s):
        s.con.step = 0
        out = hw.ensure_build(TAG)
        s.assertIs(out['ready']['drawn'], False); s.assertEqual(out['ready']['frames'], 0)

    def test_a_build_without_the_symbols_cannot_tell_and_the_deploy_stands(s):
        def no_sym(a): raise hw.HwError('symbol %s not in builds/x.map/.syms' % a)
        with mock.patch.object(hw, '_resolve', no_sym):
            out = hw.ensure_build(TAG)
        s.assertTrue(out['deployed']); s.assertIsNone(out['ready']['drawn']); s.assertIn('cannot run', out['ready']['note'])

    def test_a_console_that_never_answers_marks_it_unsettled_for_the_next_command(s):
        def dead(a): raise hw.NotSent('not sent: the console gave no reply to a read for 120 s')
        with mock.patch.object(hw, '_u32', dead):
            out = hw.ensure_build(TAG)
        s.assertTrue(out['deployed']); s.assertIsNone(out['ready']['drawn']); s.assertIn('no live reply', out['ready']['note'])
        s.assertTrue(os.path.isfile(hw._settle_path()))                                                      # the next telemetry command waits for a live reply again

    def test_a_console_already_on_the_build_waits_for_nothing(s):
        with mock.patch.object(hw, '_snap', lambda *a, **k: {'build': TAG}):
            out = hw.ensure_build(TAG)
        s.assertEqual(s.deploys, 0); s.assertNotIn('ready', out); s.assertEqual(s.con.reads, 0)

    def test_a_deploy_forgets_where_the_carousel_opens(s):
        hw._menu_last_set('c20', 2)
        hw.ensure_build(TAG)
        rec = hw._menu_rec(); s.assertIsNone(rec['last']); s.assertEqual(rec['diff'], 2)                     # the level is unknown again, the chosen difficulty stays


class Carousel(unittest.TestCase):
    def count(s, plan, b): return sum(1 for x, _ in plan if x == b)

    def test_the_difference_only_when_the_last_level_is_known(s):
        p = hw.menu_plan('c40', 1, 1, last='c10')                       # c10 -> c40: two RIGHT
        s.assertEqual((s.count(p, 'LEFT'), s.count(p, 'RIGHT')), (0, 2))
        p = hw.menu_plan('a30', 1, 1, last='c40')                       # c40 -> a30: six LEFT
        s.assertEqual((s.count(p, 'LEFT'), s.count(p, 'RIGHT')), (6, 0))
        p = hw.menu_plan('c40', 1, 1, last='c40')                       # the same level: no move
        s.assertEqual((s.count(p, 'LEFT'), s.count(p, 'RIGHT')), (0, 0))
        s.assertEqual([b for b, _ in p[:3]], ['START', 'A', 'A']); s.assertEqual(p[3][0], 'A')

    def test_unknown_last_is_the_full_walk(s):
        for last in (None, 'zz'):
            p = hw.menu_plan('c40', 1, 1, last=last)
            s.assertEqual((s.count(p, 'LEFT'), s.count(p, 'RIGHT')), (len(hw.LEVELS), hw.LEVELS.index('c40')))
        s.assertEqual(hw.menu_plan('c40', 1), hw.menu_plan('c40', 1, 1, None))

    def test_the_difference_never_has_more_presses_than_the_full_walk(s):
        for w in hw.LEVELS:
            full = len(hw.menu_plan(w, 1)); s.assertEqual(hw.menu_plan(w, 1, 1, w)[:3], hw.menu_plan(w, 1)[:3])
            for l in hw.LEVELS: s.assertLessEqual(len(hw.menu_plan(w, 1, 1, l)), full)


class MenuWalk(unittest.TestCase):
    """the real _to_game_menu: which buttons go to the console for a recorded / unknown last level"""
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup); s.old = (hw.AG, hw.DRY, hw.DEADLINE); hw.AG = s.tmp.name; hw.DRY = None; hw.DEADLINE = None
        s.addCleanup(lambda: (setattr(hw, 'AG', s.old[0]), setattr(hw, 'DRY', s.old[1]), setattr(hw, 'DEADLINE', s.old[2])))
        s.pressed = []
        for n, v in (('keep', lambda *a, **k: None), ('_live_snap', lambda *a, **k: {'screen': 'menu', 'map': 'ui'}), ('_snap', lambda *a, **k: {'screen': 'menu'}),
                     ('_vpad', lambda *a, **k: None), ('_unsplit_menu', lambda notes: False), ('_menu_widget_gate', lambda notes: None), ('nap', lambda t: None),
                     ('press', lambda b, *a, **k: s.pressed.append(b)), ('_wait_game', lambda end: False), ('_room', lambda *a, **k: None),
                     ('screenshot', lambda *a, **k: (_ for _ in ()).throw(hw.HwError('no shot')))):
            p = mock.patch.object(hw, n, v); p.start(); s.addCleanup(p.stop)

    def walk(s):
        notes, sent = [], []
        with s.assertRaises(hw.HwError): hw._to_game_menu('c40', 'c40', 1, 'normal', False, time.time() + 60, notes, sent, lambda *a: None)
        return list(s.pressed)

    def test_the_first_attempt_presses_only_the_difference_from_the_recorded_level(s):
        hw._menu_last_set('c10', 1)
        pr = s.walk()
        s.assertEqual(pr.count('RIGHT'), 2); s.assertEqual(pr.count('LEFT'), 0)

    def test_an_unknown_level_walks_all_the_way_left_first(s):
        pr = s.walk()
        s.assertEqual(pr.count('LEFT'), len(hw.LEVELS)); s.assertEqual(pr.count('RIGHT'), hw.LEVELS.index('c40'))

    def test_after_a_reboot_mark_the_walk_is_the_full_one(s):
        hw._menu_last_set('c20', 1); hw._settle_mark('release reboot')
        pr = s.walk()
        s.assertEqual(pr.count('LEFT'), len(hw.LEVELS))


class SceneRecord(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup); s.old = (hw.AG, hw.DRY, hw.DEADLINE); hw.AG = s.tmp.name; hw.DRY = None; hw.DEADLINE = None
        s.addCleanup(lambda: (setattr(hw, 'AG', s.old[0]), setattr(hw, 'DRY', s.old[1]), setattr(hw, 'DEADLINE', s.old[2])))
        s.paused = True; s.listed = []; s.snaps = 0
        core = {'map': 'c40', 'build': 'b1', 'difficulty': 1, 'pos': [1.0, 2.0, 3.0], 'yaw': 0.5, 'pitch': 0.0}
        def snap(*a, **k): s.snaps += 1; return {'paused': s.paused}
        def root_ls(): return (list(s.listed), False)
        def copy(op, name): s.listed[:] = [(hw.scene_file(name), str(hw.CORE_SIZE))]; return {'seconds': 1.0, 'value': hw.CORE_SIZE, 'via': 'test'}
        for n, v in (('need', lambda: None), ('log', lambda *a, **k: None), ('_room', lambda *a, **k: None), ('_u8', lambda a: 0), ('_root_ls', root_ls),
                     ('_in_game', lambda: {'screen': 'game', 'map': 'c40', 'build': 'b1', 'paused': s.paused}), ('core_save', lambda: core),
                     ('_scene_copy', copy), ('_slot_put', lambda r: None), ('set_deathless', lambda on=True: {'on': on}), ('status', lambda: {}),
                     ('_view', lambda *a, **k: {'screen': 'game'}), ('_snap', snap),
                     ('core_load', lambda expect=None, tol=0.01: {'after': {'pos': [1.0, 2.0, 3.0], 'yaw': 0.5, 'pitch': 0.0}, 'error_to_expect': 0.0, 'notes': []})):
            p = mock.patch.object(hw, n, v); p.start(); s.addCleanup(p.stop)

    def test_scene_save_records_the_paused_state_and_scene_load_reports_a_difference(s):
        out = hw.scene_save('t531'); s.assertIs(out['record']['paused'], True)
        s.assertIs(hw._scenes()['t531']['paused'], True)                       # in agent/hw_scenes.json, next to the map and the position
        s.paused = False
        L = hw.scene_load('t531', deathless=False)
        s.assertTrue(any('saved paused but the game is running' in n for n in L['notes']), L['notes'])
        s.paused = True
        L = hw.scene_load('t531', deathless=False)
        s.assertFalse(any('saved' in n for n in L['notes']), L['notes'])

    def test_an_old_record_without_the_field_is_not_checked(s):
        hw._scenes_set('old531', {'map': 'c40', 'build': 'b1', 'difficulty': 1, 'pos': [1.0, 2.0, 3.0]}); s.listed.append((hw.scene_file('old531'), str(hw.CORE_SIZE)))
        s.snaps = 0; L = hw.scene_load('old531', deathless=False)
        s.assertEqual(s.snaps, 0); s.assertFalse(any('saved' in n for n in L['notes']))


if __name__ == '__main__':
    unittest.main()
