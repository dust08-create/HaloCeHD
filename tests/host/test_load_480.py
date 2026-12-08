"""#480: console-job fixes. Real hw.py / img319_job.py / hw_cmds_job.py / xbox_agent.py code paths; only the console reads and sends (_snap, agent(), to_game / scene_load inside scene_prepare,
the pong in status.json) are replaced, as in test_deploy_468.py. A temporary agent dir (hw.MOCK_MARK) holds status.json, hw_scenes.json, load_wall.tsv."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
with mock.patch.dict(os.environ, {'HW_AGENT_DIR': tempfile.mkdtemp(prefix='t480_'), 'HW_AGENT_PORT': '0'}):
    import xbox_agent as AGENT
import hw
import img319_job as IJ

SCENES = {'battle1': {'map': 'c40', 'difficulty': 1}, 'beach': {'map': 'b30', 'difficulty': 0}}


def pong(map_=None, **k): return {'in_game': True, 'pong_age_s': 0.5, 'busy': None, 'pong': dict({'build': 'x', 'map': map_, 'presents': 1, 'ticks': 1}, **k)}


class Base(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup)
        s.ag = Path(s.tmp.name) / 'agent'; (s.ag / 'inbox').mkdir(parents=True); (s.ag / 'done').mkdir()
        (s.ag / hw.MOCK_MARK).write_text('mock'); (s.ag / 'hw_log.jsonl').write_text('')
        (s.ag / 'hw_scenes.json').write_text(json.dumps(SCENES)); s.status(pong('ui'))
        saved = {k: getattr(hw, k) for k in ('AG', 'TS', 'DEADLINE', 'OWNER', 'TOKEN')}; env = os.environ.get('HW_AGENT_DIR')
        hw.AG, hw.TS, hw.DEADLINE = str(s.ag), 0.02, None; os.environ['HW_AGENT_DIR'] = str(s.ag)
        def undo():
            for k, v in saved.items(): setattr(hw, k, v)
            os.environ.pop('HW_AGENT_DIR') if env is None else os.environ.__setitem__('HW_AGENT_DIR', env)
        s.addCleanup(undo)
        s.lease = hw.acquire('t480', 'test', ttl=900); hw.OWNER, hw.TOKEN = 't480', s.lease['token']

    def status(s, d): (s.ag / 'status.json').write_text(json.dumps(d))

    def later(s, secs, fn):
        t = threading.Timer(secs, fn); t.start(); s.addCleanup(t.cancel)

    def rows(s):
        try: return [l.split('\t') for l in (s.ag / 'load_wall.tsv').read_text().splitlines()]
        except OSError: return []


class FitRefusesUnknownScene(Base):
    def run_job(s, *args):
        env = dict(os.environ, HW_AGENT_DIR=str(s.ag)); env.pop('HW_JOB_SOFT', None); env.pop('HW_JOB_END', None)
        return subprocess.run([sys.executable, str(ROOT / 'tools' / 'measure' / 'hw_cmds_job.py')] + list(args), capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=120)

    def test_a_map_name_is_refused_at_fit_and_the_scene_names_are_listed(s):
        p = s.run_job('--fit', '--ticket', '480', 'scene-load', 'b30')
        s.assertEqual(p.returncode, 2); s.assertIn("'b30' is not a scene", p.stderr); s.assertIn('battle1 beach', p.stderr)

    def test_the_real_run_is_refused_the_same_way_before_the_lease(s):
        p = s.run_job('scene-prepare', 'nosuch')
        s.assertEqual(p.returncode, 2); s.assertIn('is not a scene', p.stderr); s.assertNotIn('lease {', p.stdout)
        s.assertFalse((s.ag / 'hw_lease.json').exists() and 'nosuch' in (s.ag / 'hw_lease.json').read_text())

    def test_a_scene_name_passes_the_scene_check_and_is_priced(s):
        p = s.run_job('--fit', '--ticket', '480', 'scene-load', 'battle1')
        s.assertNotIn('is not a scene', p.stderr); s.assertIn('scene-load priced at', p.stdout)

    def test_the_check_sees_flags_and_no_file_means_no_verdict(s):
        s.assertIn('is not a scene', IJ.scene_problem(hw, [['--budget', '600', 'scene-load', 'c40']], cmd_at=lambda c: 2))
        (s.ag / 'hw_scenes.json').unlink()
        s.assertIsNone(IJ.scene_problem(hw, [['scene-load', 'c40']]))


class OtherJobsRefuseToo(Base):
    def test_e1b_guard_job_refuses_a_map_name_before_the_lease(s):
        env = dict(os.environ, HW_AGENT_DIR=str(s.ag))
        p = subprocess.run([sys.executable, str(ROOT / 'tools' / 'measure' / 'e1b_guard_job.py'), 'scene-load', 'b30'], capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=120)
        s.assertEqual(p.returncode, 2); s.assertIn("'b30' is not a scene", p.stderr); s.assertNotIn('lease {', p.stdout)

    def test_require_scenes_passes_a_scene_and_lists_the_names_for_a_map(s):
        IJ.require_scenes(hw, ['battle1', 'beach'])
        with s.assertRaises(SystemExit) as c: IJ.require_scenes(hw, ['c40'], '--scenes')
        s.assertEqual(c.exception.code, 2)


class SceneLoadFromMenu(Base):
    def test_scene_prepare_from_the_menu_loads_the_scenes_map_itself_then_settles_then_loads_the_scene(s):
        calls = []
        me = threading.get_ident(); real_sleep = time.sleep
        def own_sleep(t):                                                         # only this thread's naps are recorded; other threads (the later() timers) get the real sleep
            if threading.get_ident() == me: calls.append(('sleep', t))
            else: real_sleep(t)
        with mock.patch.object(hw, 'to_game', lambda m, d, **k: calls.append(('to_game', m, d, k.get('via')))), \
             mock.patch.object(hw, 'scene_load', lambda *a, **k: calls.append(('scene_load', a[0])) or {'ok': 1}), \
             mock.patch.object(hw.time, 'sleep', own_sleep):
            r = hw.scene_prepare('battle1', current_state={'screen': 'menu', 'map': 'ui'})
        s.assertEqual(calls, [('to_game', 'c40', 'normal', 'auto'), ('sleep', 6), ('scene_load', 'battle1')])
        s.assertEqual(r['map'], 'c40'); s.assertEqual(r['loads'], 2)
        (row,) = s.rows(); s.assertEqual(row[1:4], ['scene', 'c40', 'menu'])

    def test_already_in_the_map_loads_nothing(s):
        calls = []
        with mock.patch.object(hw, 'to_game', lambda *a, **k: calls.append('to_game')), mock.patch.object(hw, 'scene_load', lambda *a, **k: {'ok': 1}):
            hw.scene_prepare('battle1', current_state={'screen': 'game', 'map': 'c40'})
        s.assertEqual(calls, []); s.assertEqual(s.rows(), [])


class ToGameWaitsForTheLink(Base):
    def go(s, **kw):
        seen = []
        v = {'screen': 'game', 'map': 'a10', 'paused': False}
        def loop(m, want, dv, difficulty, fresh, end, notes, sent, started, done, players=1, seats=(0,)):
            seen.append(hw.status()['pong']['map']); return done(True, 1)
        with mock.patch.object(hw, '_snap', lambda *a, **k: v), mock.patch.object(hw, '_to_game_loop', loop):
            return hw.to_game('c40', via='pc', **kw), seen

    def test_waits_for_a_pong_with_a_map_before_it_sends(s):
        s.status(pong(None)); s.later(0.3, lambda: s.status(pong('ui')))
        t0 = time.time(); out, seen = s.go()
        s.assertEqual(seen, ['ui']); s.assertGreaterEqual(time.time() - t0, 0.25)
        (row,) = s.rows(); s.assertEqual(row[1:4], ['to_game', 'c40', 'pc'])           # the finished load is on record

    def test_no_link_in_the_bound_is_refused_with_nothing_sent(s):
        s.status(pong(None))
        with mock.patch.object(hw, '_to_game_loop') as loop, s.assertRaisesRegex(hw.HwError, 'no telemetry link'): hw.to_game('c40', via='pc')
        loop.assert_not_called(); s.assertEqual(list(os.listdir(s.ag / 'inbox')), [])

    def test_a_load_map_that_saw_no_pong_is_sent_once_more_only_when_the_map_is_still_not_loaded_and_the_console_is_on_the_menu(s):
        s.status(pong('ui')); sent = []
        def agent(cmd, *a, **k):
            sent.append(cmd)
            if len(sent) == 1: raise hw.HwError('load_map: map levels\\c40\\c40 not reported loaded (last pong map None)')
            return {}
        notes = []; v = {'screen': 'menu', 'map': 'ui', 'paused': False, 'ticks_advancing': True}
        with mock.patch.object(hw, 'agent', agent), mock.patch.object(hw, '_live_snap', lambda: v), mock.patch.object(hw, '_snap', lambda *a, **k: v), \
             mock.patch.object(hw, '_vpad'), mock.patch.object(hw, '_wait_ticking', lambda *a: v), \
             mock.patch.object(hw, '_players', lambda: (1, 0)), mock.patch.object(hw, '_difficulty', lambda: 1):
            r = hw._to_game_loop('c40', 'c40', 1, 'normal', False, time.time() + 5, notes, [], [], lambda loaded, n: {'loaded': loaded, 'attempts': n})
        s.assertEqual(sent, ['load_map', 'load_map']); s.assertEqual(r['attempts'], 1); s.assertTrue(any('link came up' in n for n in notes))


    def loop(s, agent, v):
        notes = []
        with mock.patch.object(hw, 'agent', agent), mock.patch.object(hw, '_live_snap', lambda: v), mock.patch.object(hw, '_snap', lambda *a, **k: v),              mock.patch.object(hw, '_vpad'), mock.patch.object(hw, '_wait_ticking', lambda *a: v), mock.patch.object(hw, '_players', lambda: (1, 0)), mock.patch.object(hw, '_difficulty', lambda: 1):
            r = hw._to_game_loop('c40', 'c40', 1, 'normal', False, time.time() + 5, notes, [], [], lambda loaded, n: {'loaded': loaded, 'attempts': n})
        return r, notes

    def test_a_load_that_lands_while_the_link_comes_up_is_not_sent_again(s):
        s.status(pong(None)); sent = []
        def agent(cmd, *a, **k):                                                    # the real agent sends its L packet, then waits for a pong with a map and gives up
            sent.append(cmd); s.later(0.2, lambda: s.status(pong('c40')))           # the load lands (and the link with it) a moment after the error
            raise hw.HwError('load_map: map levels\tc40\tc40 not reported loaded (last pong map None)')
        r, notes = s.loop(agent, {'screen': 'menu', 'map': 'ui', 'paused': False, 'ticks_advancing': True})
        s.assertEqual(sent, ['load_map']); s.assertEqual(r['attempts'], 1); s.assertTrue(any('had landed' in n for n in notes), notes)

    def test_a_console_mid_load_is_not_sent_a_second_load_map(s):
        s.status(pong(None)); sent = []
        def agent(cmd, *a, **k):
            sent.append(cmd); s.later(0.1, lambda: s.status(pong('a10')))            # a link, but another map, no ticks yet: still loading
            if len(sent) == 1: raise hw.HwError('load_map: x not reported loaded (last pong map None)')
            return {}
        r, notes = s.loop(agent, {'screen': 'game', 'map': 'a10', 'paused': False, 'ticks_advancing': False})
        s.assertEqual(sent[:1], ['load_map']); s.assertFalse(any('sent again' in n for n in notes), notes)

    def test_the_link_wait_is_part_of_the_step_deadline_and_of_its_price(s):
        s.assertAlmostEqual(hw.to_game_step_s(100, 'pc') - (100 * hw.TS + 20 * hw.MAILBOX_S), hw.LINK_WAIT_S * hw.TS)
        s.status(pong(None)); s.later(0.3, lambda: s.status(pong('ui'))); got = []
        v = {'screen': 'game', 'map': 'a10', 'paused': False}
        with mock.patch.object(hw, '_snap', lambda *a, **k: v), mock.patch.object(hw, '_to_game_loop', lambda *a, **k: a[9](True, 1)),              mock.patch.object(hw, '_step_deadline', lambda real_s, what: got.append(real_s)):
            hw.to_game('c40', via='pc')
        s.assertLess(got[0], hw.to_game_step_s(150, 'pc') - 0.25)                   # the 0.3 s already spent waiting is taken off


class StatusJson(Base):
    def test_the_reader_waits_out_a_torn_file(s):
        (s.ag / 'status.json').write_text('')
        s.later(0.5, lambda: s.status(pong('c40')))
        with mock.patch.object(hw, 'READ_JSON_S', 0.01): s.assertEqual(hw.status()['pong']['map'], 'c40')       # (the default 3 s window is no longer the reader's)

    def test_a_file_that_stays_torn_fails_after_the_window_with_its_size(s):
        (s.ag / 'status.json').write_text('{')
        with mock.patch.object(hw, 'STATUS_READ_S', 0.2), s.assertRaisesRegex(hw.HwError, 'unreadable for 0 s'): hw.status()

    def test_the_window_is_about_10_s(s): s.assertEqual(hw.STATUS_READ_S, 10.0)

    def test_a_leftover_or_held_tmp_is_replaced_not_an_error(s):
        with mock.patch.object(AGENT, 'AG', str(s.ag)):
            (s.ag / 'status.json.tmp').write_text('stale')
            s.assertTrue(AGENT.write_status({'n': 3})); s.assertEqual(json.loads((s.ag / 'status.json').read_text()), {'n': 3})
            real = open
            def held(f, mode='r', *a, **k):
                if str(f).endswith('.tmp') and 'w' in mode: raise PermissionError(5, 'held')
                return real(f, mode, *a, **k)
            with mock.patch('builtins.open', held): s.assertFalse(AGENT.write_status({'n': 4}))         # dropped, no exception
        s.assertEqual(json.loads((s.ag / 'status.json').read_text()), {'n': 3})

    def test_the_agent_never_writes_the_target_in_place(s):
        with mock.patch.object(AGENT, 'AG', str(s.ag)):
            good = {'n': 1}; s.assertTrue(AGENT.write_status(good)); s.assertEqual(json.loads((s.ag / 'status.json').read_text()), good)
            real = open; opened = []
            def spy(f, mode='r', *a, **k):
                if str(f).endswith('status.json') and 'w' in mode: opened.append(str(f))
                return real(f, mode, *a, **k)
            with mock.patch.object(AGENT.os, 'replace', side_effect=PermissionError(5, 'held')), mock.patch.object(AGENT.time, 'sleep'), mock.patch('builtins.open', spy):
                s.assertFalse(AGENT.write_status({'n': 2}))
        s.assertEqual(json.loads((s.ag / 'status.json').read_text()), good)                  # the last good file stays whole
        s.assertEqual([p for p in opened if not p.endswith('.tmp')], [])                       # and the target itself was never opened for writing


class LoadPrices(Base):
    def setUp(s): super().setUp(); hw.TS = 1.0                                              # (the production scale: the step deadline is ~612 s)

    def walls(s, kind, m, via, vals):
        with open(s.ag / 'load_wall.tsv', 'a') as f:
            for v in vals: f.write('2026-12-07T10:00:00\t%s\t%s\t%s\t%.1f\n' % (kind, m, via, v))

    def price(s, *cmd): return IJ.command_s(hw, list(cmd), 0)

    def test_no_data_keeps_the_step_deadline(s):
        worst = hw.to_game_step_s(100, 'menu')
        s.assertEqual(s.price('to_game', 'c40'), worst); s.assertEqual(s.price('scene-load', 'battle1'), worst + 3 * hw.cmd_s(10))
        s.walls('to_game', 'c40', 'menu', [100, 110])                                           # 2 < 3 samples
        s.assertEqual(s.price('to_game', 'c40'), worst)

    def test_to_game_is_priced_at_the_p90_of_its_map_via_the_menus(s):
        s.walls('to_game', 'c40', 'menu', [100, 110, 120, 130, 140, 150, 160, 170, 180, 190]); s.walls('to_game', 'c40', 'pc', [10] * 9); s.walls('to_game', 'a10', 'menu', [500] * 9)
        s.assertEqual(s.price('to_game', 'c40'), 180.0); s.assertEqual(IJ.command_s(hw, ['--budget', '600', 'to_game', 'c40'], 2), 180.0)

    def test_a_scene_is_priced_from_its_scenes_map_and_never_below_the_floor_or_above_the_cap(s):
        s.walls('scene', 'c40', 'menu', [20, 20, 20]); s.walls('to_game', 'c40', 'menu', [20, 20, 20]); s.assertEqual(s.price('scene-load', 'battle1'), IJ.LOAD_FLOOR_S)
        s.walls('to_game', 'a10', 'menu', [9999] * 5); s.assertEqual(s.price('to_game', 'a10'), hw.to_game_step_s(100, 'menu'))

    def test_unreadable_bytes_and_nan_inf_rows_do_not_spoil_the_price(s):
        s.walls('to_game', 'c40', 'menu', [100, 100, 100])
        with open(s.ag / 'load_wall.tsv', 'ab') as f: f.write(('x@Tto_game@Tc40@Tmenu@Tnan@N' + chr(0xff) + '@N2026@Tto_game@Tc40@Tmenu@Tinf@N2026@Tto_game@Tc40@Tmenu@T-5@N').replace('@N', chr(10)).replace('@T', chr(9)).encode('latin-1'))
        s.assertEqual(s.price('to_game', 'c40'), 100.0)

    def test_the_fit_report_says_where_the_price_came_from(s):
        s.walls('to_game', 'c40', 'menu', [100, 100, 100]); out = []
        rows, run, _, _ = IJ.fit_plan(hw, [['to_game', 'c40']], None); s.assertEqual(run, 100.0)
        IJ.fit_report(hw, [['to_game', 'c40']], None, 480, out=out.append); s.assertTrue(any(l.startswith('to_game priced at 100 s: p90') for l in out), out)


class LoadWallHighlight579(Base):
    def walls(s, m, via, vals):
        with open(s.ag / 'load_wall.tsv', 'a') as f:
            for v in vals: f.write('2026-12-07T10:00:00\tto_game\t%s\t%s\t%.1f\n' % (m, via, v))

    def test_highlight_rows_refresh_the_price_like_menu_rows_and_pc_rows_do_not(s):
        s.walls('c40', 'highlight', [200] * 3); s.walls('c40', 'pc', [900] * 9)
        s.assertEqual(IJ.load_wall_s(hw, 'to_game', 'c40', 1000.0)[0], 200.0)
        s.walls('c40', 'menu', [300] * 7); s.assertEqual(IJ.load_wall_s(hw, 'to_game', 'c40', 1000.0)[0], 300.0)       # p90 of 3 x 200 + 7 x 300


if __name__ == '__main__':
    unittest.main()
