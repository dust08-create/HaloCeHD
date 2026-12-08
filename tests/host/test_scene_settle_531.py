"""#531 (#487 S6): the post-deploy readiness wait of ensure_build, the carousel walk of the difference, and the paused state a scene records. The real ensure_build (mock agent
folder of test_deploy_468), the real _wait_deploy_ready / _wait_drawn / _drawn_view / _settle, the real menu_plan / _to_game_menu presses and the real scene_save / scene_load code run;
only the console (the memory reads, the deploy command, the pong in status.json, the screen snapshot, the buttons) is supplied."""
import io
import json
import os
import struct
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tests' / 'host'))
import hw
from test_deploy_468 import Base, TAG


class Console:
    """the console's memory for the readiness reads. A view reads gov_gi_seq at its start and end and gov_gpu_busy_last 6 times between: view k (1 based) is read number 2k-1 / 2k of the
    seq. Until view `drawn_at` the console shows no frames and no busy picture; from it on, frames tick and the busy estimate is a drawn picture."""
    def __init__(s, drawn_at=1, pong=None): s.seq, s.seq_reads, s.drawn_at, s.reads, s.order, s.pong = 0, 0, drawn_at, 0, [], pong
    def view(s): return max(1, (s.seq_reads + 1) // 2)
    def resolve(s, name):
        if name not in ('gov_gpu_busy_last', 'gov_gi_seq'): raise AssertionError(name)
        if s.pong and not s.pong(): raise AssertionError('symbols resolved before the new build answered')       # (the old build's addresses on the new image)
        return {'gov_gpu_busy_last': 0x201000, 'gov_gi_seq': 0x201004}[name], name
    def u32(s, a):
        s.reads += 1; s.order.append('read')
        if a == 0x201004:
            s.seq_reads += 1
            if s.view() >= s.drawn_at: s.seq += 100
            return s.seq
        return 10 ** 9 if s.view() >= s.drawn_at else 0


class Ready(Base):
    def pong(s, build, age=1.0):
        (s.ag / 'status.json').write_text(json.dumps({'in_game': True, 'pong_age_s': age, 'busy': None, 'pong': {'build': build} if build else {}}))

    def named(s):
        p = json.loads((s.ag / 'status.json').read_text()); return p['pong'].get('build') == TAG and p['pong_age_s'] < 6

    def setUp(s):
        super().setUp(); s.con = Console(pong=s.named); s.deploys = 0; s.pong(TAG)
        def deploy(cmd, *a, **k):
            s.assertEqual(cmd, 'deploy_net'); s.deploys += 1; s.con.order.append('deploy'); return {'steps': []}
        (s.ag / 'deployed.txt').write_text('2026-12-07T10:00:00 mod/builds/%s.xbe\n' % TAG)
        s.agent = deploy
        for n, v in (('agent', lambda *a, **k: s.agent(*a, **k)), ('_resolve', lambda a: s.con.resolve(a)), ('_u32', lambda a: s.con.u32(a))):
            p = mock.patch.object(hw, n, v); p.start(); s.addCleanup(p.stop)

    def run_ensure(s):
        err = io.StringIO()
        with redirect_stderr(err): out = hw.ensure_build(TAG)
        return out, err.getvalue()

    def test_the_wait_ends_on_the_drawn_signal_after_exactly_n_views(s):
        s.con.drawn_at = 3
        out, err = s.run_ensure(); r = out['ready']
        s.assertTrue(out['deployed']); s.assertIs(r['drawn'], True); s.assertEqual(r['reads'], 3)        # views 1 and 2 showed a black, frozen console: the third ended it
        s.assertEqual(s.con.view(), 3); s.assertGreater(r['frames'], 0)
        s.assertEqual(s.con.reads, 3 * 8)                                                               # 8 reads a view: 2 frame-counter reads + 6 busy reads; no view after the passing one
        s.assertEqual(s.con.order[0], 'deploy'); s.assertEqual(set(s.con.order[1:]), {'read'})           # the reads come after the deploy
        s.assertNotIn('WARN', err)

    def test_a_console_that_draws_at_once_costs_one_view(s):
        out, err = s.run_ensure(); s.assertEqual(out['ready']['reads'], 1); s.assertIs(out['ready']['drawn'], True)

    def test_a_console_that_ticks_but_never_draws_waits_the_window_warns_and_the_deploy_stands(s):
        s.con.drawn_at = 10 ** 6
        out, err = s.run_ensure()
        s.assertTrue(out['deployed']); s.assertIs(out['ready']['drawn'], False); s.assertGreater(out['ready']['reads'], 1)
        s.assertGreaterEqual(out['ready']['waited_s'], hw.DEPLOY_READY_S * hw.TS * 0.9); s.assertIn('WARN deploy of %s' % TAG, err)

    def test_no_pong_tag_is_not_ready_yet_not_cannot_tell(s):
        s.pong(None)
        out, err = s.run_ensure(); r = out['ready']
        s.assertTrue(out['deployed']); s.assertIsNone(r['drawn']); s.assertIn('no fresh pong naming build %s' % TAG, r['note'])
        s.assertEqual(s.con.reads, 0); s.assertGreaterEqual(r['waited_s'], hw.DEPLOY_READY_S * hw.TS * 0.9)   # it kept looking for the whole window, and read nothing
        s.assertIn('WARN', err)

    def test_the_old_builds_stale_pong_is_never_used_to_peek_the_new_image(s):
        s.pong('t_old_build'); s.con.pong = None                       # (no tripwire in the symbol lookup: the wait itself must not get there)
        out, err = s.run_ensure()
        s.assertIsNone(out['ready']['drawn']); s.assertEqual(s.con.reads, 0)
        s.pong(TAG, age=30.0)                                           # the right tag, but a pong 30 s old: the same build that was running before the deploy
        out, err = s.run_ensure(); s.assertIsNone(out['ready']['drawn']); s.assertEqual(s.con.reads, 0)

    def test_the_new_build_answering_late_ends_the_wait_and_only_then_are_symbols_read(s):
        s.pong('t_old_build')
        naps = []
        def nap(t):                                                    # the new image answers after the third poll of the wait (counted, not timed: a loaded host cannot move it)
            naps.append(t)
            if naps.count(1.0) == 3: s.pong(TAG)
        with mock.patch.object(hw, 'nap', nap): out, err = s.run_ensure()
        r = out['ready']                                               # (the console's tripwire raises if a symbol is resolved before the pong names TAG)
        s.assertIs(r['drawn'], True); s.assertEqual(naps.count(1.0), 3); s.assertEqual(r['reads'], 1)       # 3 one-second polls for the pong; the view's own gap naps (0.4) come after

    def test_a_console_that_never_answers_runs_the_real_settle_once_and_leaves_no_marker(s):
        def deploy_then_silence(cmd, wait=30, resumable=False, retries=0, io_s=0.0, **a):
            if cmd == 'deploy_net': return {'steps': []}
            if cmd in hw.SETTLE_CMDS: hw._settle()                    # _agent1's own order: the settle wait first, then the mailbox
            raise hw.NoReply('no reply')
        s.agent = deploy_then_silence
        with mock.patch.object(hw, '_u32', lambda a: struct.unpack('<I', hw._peek(a, 4))[0]):             # (the real _u32: through _peek and the mailbox command)
            real_settle = hw._settle; settles = []
            def counted_settle(*a, **k):                                # every telemetry command calls _settle; a WAIT is a call that finds the marker and is not already inside one
                if not hw._SETTLING[0] and os.path.exists(hw._settle_path()): settles.append(1)
                return real_settle(*a, **k)                              # the real wait still runs; it is counted, not timed (a loaded host cannot move a count)
            with mock.patch.object(hw, '_settle', counted_settle): out, err = s.run_ensure()
        s.assertTrue(out['deployed']); s.assertIsNone(out['ready']['drawn']); s.assertIn('no live reply', out['ready']['note'])
        s.assertFalse(os.path.exists(hw._settle_path()))               # one wait per marker: the readiness wait must not mark the console unsettled again (a second 120 s for the next command)
        s.assertEqual(len(settles), 1)                                 # one settle wait, not two

    def test_a_console_already_on_the_build_waits_for_nothing(s):
        with mock.patch.object(hw, '_snap', lambda *a, **k: {'build': TAG}):
            out = hw.ensure_build(TAG)
        s.assertEqual(s.deploys, 0); s.assertNotIn('ready', out); s.assertEqual(s.con.reads, 0)

    def test_a_deploy_forgets_where_the_carousel_opens(s):
        hw._menu_last_set('c20', 2)
        hw.ensure_build(TAG)
        rec = hw._menu_rec(); s.assertIsNone(rec['last']); s.assertEqual(rec['diff'], 2)                     # the level is unknown again, the chosen difficulty stays

    def test_the_price_and_the_step_deadline_count_the_wait(s):
        import img319_job as IJ
        s.assertEqual(hw.deploy_ready_s(), hw.DEPLOY_READY_S * hw.TS + hw.READY_VIEW_S)
        s.assertEqual(IJ.deploy_worst_s(hw), hw.DEPLOY_WAIT * hw.TS + 2 * hw.MAILBOX_S + hw.MARGIN + hw.deploy_ready_s())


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
