#!/usr/bin/env python3
"""#328 tooling nits, each through the real function (only the console edge is faked): hw.known_bad_refusal (the get, the record read, the swallow, the
sidecar tag), hw.ensure_build refusing a known-bad build tag, hw.set_good's job-mode deadline, hw.wait_map, img319_job.restore, wt_setup.sh's branch check."""
import io, json, os, runpy, shutil, struct, subprocess, sys, tempfile, time, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
import hw
import deploy_safety as DS
import img319_job as J


def flg(bad, cur='dev.xbe|t261mrpta'):
    return struct.pack('<II40s40sIII', DS.BG_MAGIC, 1, cur.encode(), bad.encode(), 4, 5, 5)


def put(path, data=b'x'):
    with open(path, 'wb') as f: f.write(data)


class Console:
    """hw.agent for 'get': writes the boot record where the real hw._local says (the file the real known_bad_refusal then reads)"""
    def __init__(s, rec=None, err=None): s.rec, s.err, s.calls = rec, err, []
    def __call__(s, cmd, wait=30, **kw):
        s.calls.append((cmd, kw))
        if s.err: raise s.err
        if cmd == 'get' and s.rec is not None:
            _, here = hw._local(kw['local']); os.makedirs(os.path.dirname(here), exist_ok=True)
            with open(here, 'wb') as f: f.write(s.rec)
        return {}


class Base(unittest.TestCase):
    def setUp(s):
        s.d = tempfile.mkdtemp(); s.addCleanup(shutil.rmtree, s.d, True)
        for k, v in (('PROJ', s.d), ('MOD', s.d)):
            if hasattr(hw, k): p = mock.patch.object(hw, k, v); p.start(); s.addCleanup(p.stop)
        p = mock.patch.object(hw, 'proj', lambda: s.d); p.start(); s.addCleanup(p.stop)
        p = mock.patch.object(hw, 'modrel', lambda: 'mod'); p.start(); s.addCleanup(p.stop)
        p = mock.patch.object(hw, 'data_dir', lambda: s.d); p.start(); s.addCleanup(p.stop)


class KnownBad(Base):
    def test_a_struck_out_tag_is_refused_from_the_record_the_get_wrote(s):
        c = Console(flg('dev.xbe|t315'))
        with mock.patch.object(hw, 'agent', c):
            s.assertIn('NEW tag', hw.known_bad_refusal('t315'))
            s.assertIsNone(hw.known_bad_refusal('t319f'))
        s.assertEqual(c.calls[0][0], 'get'); s.assertEqual(c.calls[0][1]['name'], DS.BOOT_FLG)

    def test_the_sidecar_tag_is_checked_against_the_same_single_read(s):   # the guard keys on BUILD_TAG t315-os, the file is t315x
        c = Console(flg('dev.xbe|t315-os'))
        with mock.patch.object(hw, 'agent', c):
            s.assertIsNone(hw.known_bad_refusal('t315x'))
            s.assertIn('t315-os', hw.known_bad_refusal('t315x', 't315-os'))
            s.assertIsNone(hw.known_bad_refusal('t315x', None, 't315x', ''))
        s.assertEqual(len(c.calls), 3)

    def test_an_unanswered_get_or_a_missing_file_is_no_refusal(s):
        with mock.patch.object(hw, 'agent', Console(err=hw.HwError('get: no reply'))): s.assertIsNone(hw.known_bad_refusal('t315'))
        with mock.patch.object(hw, 'agent', Console(rec=None)): s.assertIsNone(hw.known_bad_refusal('t315'))      # the get "succeeded" but no file: OSError swallowed
        with mock.patch.object(hw, 'agent', Console(rec=b'torn')): s.assertIsNone(hw.known_bad_refusal('t315'))


class EnsureBuild(Base):
    def build(s, file_tag, sidecar_tag):
        b = os.path.join(s.d, 'builds'); os.makedirs(b, exist_ok=True)
        for ext in ('.xbe', '.map', '.syms', '.nm'): put(os.path.join(b, file_tag + ext))
        put(os.path.join(b, file_tag + '.json'), json.dumps({'tag': sidecar_tag, 'flags': {'telem': True}}).encode())

    def run_ensure(s, rec, file_tag, sidecar_tag):
        s.build(file_tag, sidecar_tag); c = Console(rec)
        with mock.patch.multiple(hw, need=mock.DEFAULT, budget_config=lambda: ({}, None), _top=lambda: (0, None), _step_deadline=lambda *a: None,
                                 _deploys=lambda: [], _snap=lambda: {'build': 'other'}, reset_build=lambda: 'other', _last_deploy=lambda x: None, agent=c) as m:
            try: return c, hw.ensure_build(file_tag)
            except hw.NotSent as e: return c, e

    def test_a_known_bad_sidecar_tag_is_refused_before_any_deploy(s):
        c, r = s.run_ensure(flg('dev.xbe|t315x-os'), 't315x', 't315x-os')
        s.assertIsInstance(r, hw.NotSent); s.assertIn('known bad', str(r)); s.assertIn('t315x-os', str(r))
        s.assertEqual([x[0] for x in c.calls], ['get'])                             # the get only: no deploy_net

    def test_a_known_bad_file_tag_is_still_refused(s):
        c, r = s.run_ensure(flg('dev.xbe|t315'), 't315', 't315')
        s.assertIsInstance(r, hw.NotSent); s.assertEqual([x[0] for x in c.calls], ['get'])

    def test_another_tag_goes_on_to_the_deploy(s):
        s.build('t319f', 't319f'); c = Console(flg('dev.xbe|t315'))
        sent = []
        def agent(cmd, wait=30, **kw):
            if cmd == 'deploy_net': sent.append(kw); return {'steps': []}
            return c(cmd, wait, **kw)
        with mock.patch.multiple(hw, need=mock.DEFAULT, budget_config=lambda: ({}, None), _top=lambda: (0, None), _step_deadline=lambda *a: None, _deploys=lambda: [],
                                 _snap=lambda: {'build': 'other'}, reset_build=lambda: 't319f', _last_deploy=lambda x: None, agent=agent, _settle_mark=lambda *a: None, log=lambda *a, **k: None):
            hw.ensure_build('t319f')
        s.assertEqual(len(sent), 1)

    def test_a_build_running_under_its_sidecar_tag_is_not_redeployed(s):             # #328: the image reports t261mrpta-os, the file is t261mrpta
        s.build('t261mrpta', 't261mrpta-os'); calls = []
        with mock.patch.multiple(hw, need=mock.DEFAULT, budget_config=lambda: ({}, None), _top=lambda: (0, None), _step_deadline=lambda *a: None, _deploys=lambda: [],
                                 _snap=lambda: {'build': 't261mrpta-os'}, reset_build=lambda: 't261mrpta', _last_deploy=lambda x: None,
                                 agent=lambda *a, **k: calls.append(a) or {}, log=lambda *a, **k: None):
            r = hw.ensure_build('t261mrpta', require_deployed=True)
        s.assertEqual((r['build'], r['deployed'], calls), ('t261mrpta', True, []))

    def test_a_silent_console_without_a_sidecar_still_deploys(s):                         # build None, no sidecar: None in (tag, None) was True
        s.build('tz', 'tz'); os.remove(os.path.join(s.d, 'builds', 'tz.json')); calls = []
        with mock.patch.multiple(hw, need=mock.DEFAULT, budget_config=lambda: ({}, None), _top=lambda: (0, None), _step_deadline=lambda *a: None, _deploys=lambda: [],
                                 _snap=lambda: {'build': None}, reset_build=lambda: 'tz', _last_deploy=lambda x: None, log=lambda *a, **k: None):
            with mock.patch.object(hw, 'agent', lambda c, w=30, **k: calls.append(c) or (_ for _ in ()).throw(hw.HwError('stop at ' + c))):
                with s.assertRaises(hw.HwError): hw.ensure_build('tz')

    def test_the_sidecar_tag_does_not_skip_the_promote_check_or_another_build(s):
        s.build('t261mrpta', 't261mrpta-os')
        with mock.patch.multiple(hw, need=mock.DEFAULT, budget_config=lambda: ({}, None), _top=lambda: (0, None), _step_deadline=lambda *a: None, _deploys=lambda: [],
                                 _snap=lambda: {'build': 't261mrpta-os'}, reset_build=lambda: 'tother', _last_deploy=lambda x: None, log=lambda *a, **k: None) as m:
            calls = []                                                                # running = sidecar tag but dev.xbe on D: is another build: require_deployed goes on to the deploy
            with mock.patch.object(hw, 'agent', lambda c, w=30, **k: calls.append(c) or (_ for _ in ()).throw(hw.HwError('stop at ' + c))):
                with s.assertRaises(hw.HwError): hw.ensure_build('t261mrpta', require_deployed=True)
            s.assertEqual(calls[0], 'get')                                            # (the known-bad read: the deploy path was taken)
        s.assertIsNone(hw._sidecar_tag('nosuchbuild'))

    def test_an_unreadable_sidecar_means_only_the_file_tag_counts(s):
        b = os.path.join(s.d, 'builds'); os.makedirs(b); put(os.path.join(b, 'tx.json'), b'{not json')
        s.assertIsNone(hw._sidecar_tag('tx')); put(os.path.join(b, 'tx.json'), b'[1]'); s.assertIsNone(hw._sidecar_tag('tx'))


class SetGood(Base):
    def test_job_mode_gives_set_good_its_own_deadline_not_the_150_s_call_budget(s):
        b = os.path.join(s.d, 'builds'); os.makedirs(b)
        for ext in ('.xbe', '.json'): put(os.path.join(b, 'tgood' + ext))
        now = time.time(); seen = []
        def agent(cmd, wait, **kw): seen.append(hw.DEADLINE); return {'ok': True}
        with mock.patch.multiple(hw, need=mock.DEFAULT, agent=agent, log=lambda *a, **k: None, JOB=True, DEADLINE=now + 20, JOB_SOFT=now + 900):
            r = hw.set_good('tgood')
        s.assertGreater(seen[0] - now, hw.cmd_s(150)); s.assertIn('set_good: own deadline', r['deadline_note'])

    def test_it_stays_capped_by_the_job_soft_end(s):
        b = os.path.join(s.d, 'builds'); os.makedirs(b)
        for ext in ('.xbe', '.json'): put(os.path.join(b, 'tgood' + ext))
        now = time.time(); seen = []
        with mock.patch.multiple(hw, need=mock.DEFAULT, agent=lambda c, w, **k: seen.append(hw.DEADLINE) or {}, log=lambda *a, **k: None, JOB=True, DEADLINE=now + 20, JOB_SOFT=now + 60):
            hw.set_good('tgood')
        s.assertLessEqual(seen[0], now + 61)


class WaitMap(unittest.TestCase):
    def st(s, m, heard=True): return {'in_game': heard, 'pong_age_s': 1, 'pong': {'map': m, 'map_type': 2 if m == 'ui' else 1, 'build': 'tx', 'presents': 1}}

    def test_returns_when_the_map_leaves_ui(s):
        seq = [s.st('levels\\ui\\ui')] * 4 + [s.st('levels\\test\\bloodgulch\\bloodgulch')] * 10
        with mock.patch.multiple(hw, need=mock.DEFAULT, keep=mock.DEFAULT, nap=lambda x: None, log=lambda *a, **k: None, status=lambda: seq.pop(0), DEADLINE=None):
            r = hw.wait_map(60)
        s.assertEqual(r['map'], 'bloodgulch')

    def test_times_out_while_the_menu_stays_up_and_says_so(s):
        with mock.patch.multiple(hw, need=mock.DEFAULT, keep=mock.DEFAULT, TS=0.01, status=lambda: s.st('ui'), DEADLINE=None):
            with s.assertRaises(hw.HwError) as e: hw.wait_map(2)
        s.assertIn('still reports ui', str(e.exception))

    def test_status_is_read_once_per_poll(s):                                            # #328-5 (it was read twice per poll)
        seq = [s.st('levels\\ui\\ui')] * 3 + [s.st('levels\\test\\bloodgulch\\bloodgulch')] * 5; n = [0]
        def status(): n[0] += 1; return seq.pop(0)
        with mock.patch.multiple(hw, need=mock.DEFAULT, keep=mock.DEFAULT, nap=lambda x: None, log=lambda *a, **k: None, status=status, DEADLINE=None):
            hw.wait_map(60)
        s.assertEqual(n[0], 4)                                                          # 3 polls on the menu + the poll that saw the map
        n[0] = 0; seq[:] = [s.st('levels\\test\\bloodgulch\\bloodgulch', True)] * 3
        with mock.patch.multiple(hw, keep=mock.DEFAULT, nap=lambda x: None, status=status, DEADLINE=None):
            s.assertTrue(hw._wait_map('bloodgulch', time.time() + 5))
        s.assertEqual(n[0], 1)

    def test_a_bad_timeout_is_not_sent(s):
        for t in (0, -1, 601, True, 'x'):
            with s.assertRaises(hw.NotSent): hw.wait_map(t)

    def test_cli_knows_wait_map(s):
        sub, a, flags = hw.parse(['wait-map', 'timeout=30']); s.assertEqual((sub, a['timeout']), ('wait-map', '30'))
        s.assertEqual(hw.parse(['wait-map'])[1]['timeout'], '60')


class SceneLoadWaits(unittest.TestCase):
    """#328-3: scene-load right after to_game (the level still loading) waits for it instead of getting no answer in 30 s. The real scene_load and the real wait_map run;
    the console is status.json (a sequence) and the first thing past the wait (_in_game) is where the test stops the call."""
    def st(s, m): return {'in_game': True, 'pong_age_s': 1, 'pong': {'map': m, 'map_type': 2 if m == 'ui' else 1, 'build': 'tx', 'presents': 1}}

    def run_load(s, seq):
        stopped = []
        def in_game(): stopped.append(len(seq)); raise hw.HwError('REACHED _in_game')
        with mock.patch.multiple(hw, need=mock.DEFAULT, keep=mock.DEFAULT, nap=lambda x: None, log=lambda *a, **k: None, status=lambda: seq.pop(0) if len(seq) > 1 else seq[0],
                                 _in_game=in_game, DEADLINE=None, TS=0.001, _scene_name=lambda n: n, scene_file=lambda n: n + '.bin'):
            try: hw.scene_load('x')
            except hw.HwError as e: return str(e), stopped
        return None, stopped

    def test_it_waits_out_the_loading_menu_screen_and_then_goes_on(s):
        seq = [s.st('levels\\ui\\ui')] * 5 + [s.st('levels\\test\\bloodgulch\\bloodgulch')]
        msg, stopped = s.run_load(seq); s.assertEqual(msg, 'REACHED _in_game'); s.assertEqual(len(stopped), 1)
        s.assertEqual(seq[0]['pong']['map'], 'levels\\test\\bloodgulch\\bloodgulch')            # every menu poll was consumed before the call went on

    def test_a_console_already_in_the_level_does_not_wait(s):
        seq = [s.st('levels\\test\\bloodgulch\\bloodgulch')] * 3
        msg, stopped = s.run_load(seq); s.assertEqual(msg, 'REACHED _in_game'); s.assertEqual(len(seq), 2)   # exactly one status read (the screen check)

    def test_a_level_that_never_loads_says_not_in_game_and_waited(s):
        msg, stopped = s.run_load([s.st('levels\\ui\\ui')])
        s.assertIn('not in game', msg); s.assertIn('still reports ui', msg); s.assertEqual(stopped, [])


class CmdsJob(unittest.TestCase):
    """hw_cmds_job.py run for real (runpy, as the bridge runs it): the lease, the commands' subprocess and the console calls of the restore are the edge that is faked;
    the command loop, the wait-map check and img319_job.restore are the real ones."""
    JOB = str(ROOT / 'tools' / 'measure' / 'hw_cmds_job.py')

    def run_job(s, args, rcs=(), restore_fail=None, dev=None):
        calls, ran, acq = [], [], []; codes = iter(rcs)
        def step(n, r=None):
            def f(*a, **k):
                calls.append((n, a, k))
                if restore_fail == n: raise hw.HwError('boom ' + n)
                return r or {'ok': n}
            return f
        buf = io.StringIO()
        with mock.patch.object(sys, 'argv', [s.JOB] + list(args)), mock.patch.object(hw, 'acquire', side_effect=lambda *a, **k: acq.append(1) or {'token': 'tok'}), \
             mock.patch.object(hw, 'release', return_value={'released': True}), mock.patch.object(hw, 'set_good', step('set_good')), \
             mock.patch.object(hw, 'ensure_build', step('ensure_build')), mock.patch.object(hw, 'health', step('health', {'health': 'alive'})), \
             mock.patch.object(hw, 'reset_build', lambda: dev or 't261mrpta'), mock.patch.object(subprocess, 'call', side_effect=lambda cmd, **k: ran.append(cmd[2:]) or next(codes)), \
             mock.patch.dict(os.environ), mock.patch('time.sleep'), redirect_stdout(buf), mock.patch('sys.stderr', io.StringIO()) as err:
            with s.assertRaises(SystemExit) as end: runpy.run_path(s.JOB, run_name='__main__')
        return end.exception.code, buf.getvalue(), err.getvalue(), [c[0] for c in calls], dict((c[0], c[2]) for c in calls), ran, acq

    def test_restore_runs_after_a_failed_command_and_the_rc_stays_the_failure(s):
        rc, out, err, calls, kw, ran, acq = s.run_job(['--restore', 't261mrpta', 'ensure_build', 'tx', ';;', 'peek', 'a', ';;', 'peek', 'b'], rcs=[0, 7])
        s.assertEqual(rc, 7); s.assertEqual(len(ran), 2)                                # the job stopped at the failing command
        s.assertEqual(calls, ['set_good', 'ensure_build', 'health'])
        s.assertTrue(kw['ensure_build']['require_deployed'] and kw['ensure_build']['retry'])
        s.assertIn('restore ensure_build', out); s.assertNotIn('RESTORE FAILED', out); s.assertIn('release', out)

    def test_restore_also_runs_on_success_and_after_an_exception_in_the_loop(s):
        rc, out, err, calls, kw, ran, acq = s.run_job(['--restore', 't261mrpta', 'peek', 'a'], rcs=[0]); s.assertEqual((rc, calls), (0, ['set_good', 'ensure_build', 'health']))
        rc, out, err, calls, kw, ran, acq = s.run_job(['--restore', 't261mrpta', 'sleep', 'abc'])
        s.assertEqual(rc, 1); s.assertIn('job error', out); s.assertEqual(calls, ['set_good', 'ensure_build', 'health'])

    def test_a_restore_that_fails_turns_a_clean_job_into_rc_3_and_says_so(s):
        rc, out, err, calls, kw, ran, acq = s.run_job(['--restore', 't261mrpta', 'peek', 'a'], rcs=[0], dev='t999')
        s.assertEqual(rc, 3); s.assertIn('RESTORE FAILED', out); s.assertNotIn('health', calls)
        rc, out, err, calls, kw, ran, acq = s.run_job(['--restore', 't261mrpta', 'peek', 'a'], rcs=[2], restore_fail='set_good')
        s.assertEqual(rc, 2); s.assertIn('RESTORE FAILED', out)                        # the command's failure still wins

    def test_no_restore_flag_changes_nothing(s):
        rc, out, err, calls, kw, ran, acq = s.run_job(['peek', 'a'], rcs=[1]); s.assertEqual((rc, calls), (1, []))

    def test_restore_without_a_tag_is_refused_before_the_lease(s):
        for args in (['--restore'], ['--restore', ';;', 'peek', 'a'], ['--restore', '--crash-hunt', 'peek', 'a']):
            rc, out, err, calls, kw, ran, acq = s.run_job(args); s.assertEqual((rc, acq, ran), (2, [], []), args); s.assertIn('--restore needs a build TAG', err)

    def test_wait_map_at_the_menu_is_refused_before_the_lease(s):
        for args in (['ensure_build', 'tx', ';;', 'wait-map'], ['wait-map', '30'], ['relaunch', ';;', 'wait-map', ';;', 'scene-load', 'a'], ['ensure_build', 'tx', ';;', 'wait-map', ';;', 'to_game', 'a10']):
            rc, out, err, calls, kw, ran, acq = s.run_job(args); s.assertEqual((rc, acq, ran), (2, [], []), args)
            s.assertIn('refused', err); s.assertIn('wait-map', err); s.assertIn('to_game / scene-load / scene-prepare', err)

    def test_budget_flag_prefixes_do_not_hide_the_command(s):                         # real job 329-b: `--budget 600 to_game c40 ;; wait-map`
        rc, out, err, calls, kw, ran, acq = s.run_job(['--budget', '600', 'to_game', 'c40', ';;', 'wait-map'], rcs=[0, 0]); s.assertEqual((rc, len(ran)), (0, 2))
        rc, out, err, calls, kw, ran, acq = s.run_job(['--budget', '600', 'scene-load', 'X', ';;', 'wait-map'], rcs=[0, 0])
        s.assertEqual(ran[0], ['--budget', '600', 'scene-prepare', 'X'])               # the scene-load rewrite sees through the prefix too
        rc, out, err, calls, kw, ran, acq = s.run_job(['--budget', '600', 'ensure_build', 'tx', ';;', '--budget', '60', 'wait-map'])
        s.assertEqual((rc, ran), (2, []))

    def test_the_real_wait_map_jobs_of_the_mirror(s):                                  # 349-a refused, the others allowed
        d = Path(os.environ.get('H720_JOBS_OLD') or ROOT.parent / 'agent' / 'jobs' / 'old')       # the PC mirror's agent/jobs/old (local only)
        if not d.is_dir(): s.skipTest('no agent/jobs/old next to the checkout')
        want = {'349-a': True, '329-b': False, '327-a': False, '329-a': False, '339-a': False, '341-a': False, '349-b': False, '349-c': False, '349-d': False}
        for job, refused in want.items():
            f = d / (job + '.json')
            if not f.is_file(): continue
            args = json.load(open(f)).get('args') or []; cmds, cur = [], []
            for a in args + [';;']:
                if a == ';;':
                    if cur: cmds.append(cur); cur = []
                else: cur.append(a)
            if not any('wait-map' in c for c in cmds): continue
            rc, out, err, calls, kw, ran, acq = s.run_job(args, rcs=[0] * 40)
            s.assertEqual(rc == 2 and 'refused' in err, refused, job)

    def test_wait_map_after_a_load_runs(s):
        for load in (['to_game', 'a10'], ['scene-load', 'a'], ['scene-prepare', 'a']):
            rc, out, err, calls, kw, ran, acq = s.run_job(['ensure_build', 'tx', ';;', *load, ';;', 'wait-map', '30'], rcs=[0, 0, 0])
            s.assertEqual((rc, len(acq), len(ran)), (0, 1, 3), load); s.assertEqual(ran[-1], ['wait-map', '30'])

    def test_the_usage_text_says_so(s):
        t = open(s.JOB, encoding='utf-8').read()
        s.assertIn('REFUSES', t); s.assertIn('--restore TAG', t); s.assertNotIn('put it after an ensure_build / relaunch', t)


class Restore(unittest.TestCase):
    def fake(s, build_ok=True, dev=None, fail_at=None):
        calls = []
        class E(Exception): pass
        def step(n, r=None):
            def f(*a, **k):
                calls.append((n, k))
                if fail_at == n: raise E('boom ' + n)
                return r or {'ok': n}
            return f
        hw_ = mock.Mock(); hw_.HwError = E
        hw_.set_good = step('set_good'); hw_.ensure_build = step('ensure_build'); hw_.health = step('health', {'health': 'alive'})
        hw_.reset_build = lambda: dev or J.RESTORE_BUILD
        return hw_, calls

    def test_all_three_steps_run_and_ensure_build_must_confirm_the_promote(s):
        hw_, calls = s.fake(); out = []
        s.assertEqual(J.restore(hw_, out.append), 0)
        s.assertEqual([c[0] for c in calls], ['set_good', 'ensure_build', 'health'])
        s.assertTrue(dict(calls)['ensure_build']['require_deployed']); s.assertTrue(dict(calls)['ensure_build']['retry'])

    def test_dev_xbe_that_is_not_the_restore_build_fails_the_restore_with_rc_3(s):
        hw_, calls = s.fake(dev='t999'); out = []
        s.assertEqual(J.restore(hw_, out.append), 3)
        s.assertIn('restore ensure_build FAILED', out[-1]); s.assertIn('t999', out[-1]); s.assertNotIn('health', [c[0] for c in calls])

    def test_a_failed_step_is_reported_and_rc_3(s):
        hw_, calls = s.fake(fail_at='set_good'); out = []
        s.assertEqual(J.restore(hw_, out.append), 3); s.assertIn('restore set_good FAILED', out[0])

    def test_another_build_can_be_the_restore_target(s):                                # #328: hw_cmds_job --restore TAG
        hw_, calls = s.fake(dev='tother'); out = []
        s.assertEqual(J.restore(hw_, out.append, build='tother'), 0); s.assertEqual(dict(calls)['ensure_build'], {'retry': True, 'require_deployed': True})


class WtSetup(unittest.TestCase):
    def test_a_sha_or_a_bad_name_is_refused_and_creates_no_branch(s):
        if not shutil.which('bash') or not shutil.which('git'): s.skipTest('no bash / git')
        t = tempfile.mkdtemp(); s.addCleanup(shutil.rmtree, t, True)
        repo = os.path.join(t, 'r'); os.makedirs(os.path.join(repo, 'tools'))
        shutil.copy(ROOT / 'tools' / 'wt_setup.sh', os.path.join(repo, 'tools', 'wt_setup.sh'))
        g = lambda *a: subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *a], capture_output=True, text=True)
        g('init', '-q', '-b', 'main'); g('add', '-A'); g('commit', '-q', '-m', 'x')
        sha = g('rev-parse', 'HEAD').stdout.strip(); s.assertEqual(len(sha), 40)
        for bad in (sha, 'a..b', 'x y', '-dash'):
            p = subprocess.run(['bash', os.path.join(repo, 'tools', 'wt_setup.sh'), bad, os.path.join(t, 'wt')], capture_output=True, text=True)
            s.assertEqual(p.returncode, 2, (bad, p.stdout, p.stderr)); s.assertIn('not a valid branch name', p.stderr)
            s.assertFalse(os.path.exists(os.path.join(t, 'wt')), bad)
        s.assertEqual(g('branch', '--list').stdout.split(), ['*', 'main'])


if __name__ == '__main__': unittest.main()
