#!/usr/bin/env python3
"""#328 tooling nits, each through the real function (only the console edge is faked): hw.known_bad_refusal (the get, the record read, the swallow, the
sidecar tag), hw.ensure_build refusing a known-bad build tag, hw.set_good's job-mode deadline, hw.wait_map, img319_job.restore, wt_setup.sh's branch check."""
import json, os, shutil, struct, subprocess, sys, tempfile, time, unittest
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

    def test_a_bad_timeout_is_not_sent(s):
        for t in (0, -1, 601, True, 'x'):
            with s.assertRaises(hw.NotSent): hw.wait_map(t)

    def test_cli_knows_wait_map(s):
        sub, a, flags = hw.parse(['wait-map', 'timeout=30']); s.assertEqual((sub, a['timeout']), ('wait-map', '30'))
        s.assertEqual(hw.parse(['wait-map'])[1]['timeout'], '60')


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
