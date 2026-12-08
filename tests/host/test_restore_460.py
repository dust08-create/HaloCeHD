"""#460: restoring the standing default build when D:\\good.xbe already holds it. The real hw.py lease, ensure_build, _fallback_for, set_good and job_ticket run; only the console is
replaced: `hw.agent` is a fake console agent that keeps good.xbe / deployed.txt and refuses a deploy exactly as the boot guard does (deploy_safety.fallback_problem, the real
function), and _snap / _last_deploy / default_build_problem (reads of the console, the log and the git tree) are patched, as tests/host/test_deploy_468.py does."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
import hw
import deploy_safety as DS

DEFAULT, OTHER = 'td', 'tx'


class Restore(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup)
        root = Path(s.tmp.name); s.ag = root / 'agent'; s.mod = root / 'mod'
        for d in ('inbox', 'done'): (s.ag / d).mkdir(parents=True)
        (s.ag / hw.MOCK_MARK).write_text('mock'); (s.ag / 'hw_log.jsonl').write_text(''); (s.ag / 'status.json').write_text(json.dumps({'in_game': True, 'pong_age_s': 1.0, 'busy': None, 'pong': {'build': 'other'}}))
        b = s.mod / 'builds'; b.mkdir(parents=True)
        for t in (DEFAULT, OTHER, hw.HK_SET_GOOD):
            b.joinpath(t + '.xbe').write_bytes(b'x' * 3000)
            for e in ('.map', '.syms', '.nm'): b.joinpath(t + e).write_text('')
            b.joinpath(t + '.json').write_text(json.dumps({'tag': t, 'flags': {'telem': True}}))
        s.budget = root / 'console_budget.tsv'; s.budget.write_text('default\t%s\n' % DEFAULT)
        saved = {k: getattr(hw, k) for k in ('AG', 'TS', 'DEADLINE', 'OWNER', 'TOKEN', 'BUDGET_FILE')}; env = os.environ.get('HW_DATA_DIR')
        hw.AG, hw.TS, hw.DEADLINE, hw.BUDGET_FILE = str(s.ag), 0.02, None, str(s.budget); os.environ['HW_DATA_DIR'] = str(s.mod)
        def undo():
            for k, v in saved.items(): setattr(hw, k, v)
            os.environ.pop('HW_DATA_DIR') if env is None else os.environ.__setitem__('HW_DATA_DIR', env)
        s.addCleanup(undo)
        s.lease = hw.acquire('t460', 'test', ttl=900); hw.OWNER, hw.TOKEN = 't460', s.lease['token']
        s.good, s.calls, s.last, s.dev, s.promote_old = 'unset', [], None, None, False; s.drawn_calls = []
        for n, v in (('_snap', lambda *a, **k: {'build': 'other'}), ('known_bad_refusal', lambda *a, **k: None), ('agent', s.console),
                     ('_last_deploy', lambda xbe: s.last), ('_pong_names', lambda tag: True), ('_wait_drawn', lambda secs: s.drawn_calls.append(secs) or {'drawn': None, 'note': 'this fake console answers deploy / set_good only (the readiness wait is #531\'s test)'})):
            p = mock.patch.object(hw, n, v); p.start(); s.addCleanup(p.stop)
        s.dbp = mock.Mock(return_value=None)                                                                              # the git-tree check of a fresh default build: recorded, not run
        p = mock.patch.object(DS, 'default_build_problem', s.dbp); p.start(); s.addCleanup(p.stop)

    def console(s, cmd, wait=30, resumable=False, retries=0, io_s=0.0, **a):
        """the console agent: set_good installs a build as good.xbe; deploy_net refuses (the boot guard) when good.xbe holds the very build, else promotes it to dev.xbe and keeps the old dev.xbe as good.xbe"""
        tag = os.path.basename(a['xbe'])[:-4]; s.calls.append((cmd, tag))
        if cmd == 'set_good': s.good = tag; return {'ok': True}
        if cmd == 'deploy_net':
            why = DS.fallback_problem(tag, s.good, {}, new_tag=tag)
            if why: raise hw.HwError('deploy refused: ' + why)
            old = s.dev; s.dev = tag; (s.ag / 'deployed.txt').write_text('2026-12-07T10:00:00 mod/builds/%s.xbe\n' % tag)
            if s.promote_old and old: s.good = old                                    # a real deploy keeps the old dev.xbe as good.xbe
            return {'steps': []}
        raise AssertionError(cmd)

    def sets(s): return [t for c, t in s.calls if c == 'set_good']

    def test_good_equal_to_the_default_then_restore_succeeds_through_the_standing_fallback(s):
        s.good = DEFAULT
        out = hw.ensure_build(DEFAULT, require_deployed=True)
        s.assertEqual([c.args[0] for c in s.dbp.call_args_list], [DEFAULT])                                                 # checked once, for the default, never for the fallback
        s.assertTrue(out['deployed']); s.assertEqual(s.sets(), [hw.HK_SET_GOOD]); s.assertEqual(s.good, hw.HK_SET_GOOD)       # good.xbe ends as the OTHER known-good build
        s.assertEqual([c for c, t in s.calls], ['deploy_net', 'set_good', 'deploy_net'])                                     # the first deploy was refused, nothing uploaded

    def test_a_restore_after_a_failed_deploy_needs_no_retry_flag(s):
        s.last = ('cid', {'ok': False, 'error': 'x'}); s.good = hw.HK_SET_GOOD
        out = hw.ensure_build(DEFAULT, require_deployed=True); s.assertTrue(out['deployed'])
        s.assertEqual(len(s.drawn_calls), 1); s.assertIn('fake console', out['ready']['note'])          # #531: the real _wait_deploy_ready ran after the restore deploy (only the console's reads are faked)
        with s.assertRaisesRegex(hw.HwError, 'retry=true'): hw.ensure_build(OTHER)                                           # any other build still needs retry

    def test_a_failed_last_deploy_while_good_equals_the_default_restores_and_says_so(s):
        s.good = DEFAULT; s.last = ('cid', {'ok': False, 'error': 'boom'})
        with mock.patch('sys.stderr') as err: out = hw.ensure_build(DEFAULT, require_deployed=True)
        s.assertTrue(out['deployed']); s.assertEqual(s.sets(), [hw.HK_SET_GOOD])
        s.assertIn('boom', ''.join(c.args[0] for c in err.write.call_args_list))                                            # the earlier failure is visible

    def test_nothing_is_deployed_when_the_fallback_cannot_be_installed(s):
        s.good = DEFAULT
        os.remove(s.mod / 'builds' / (hw.HK_SET_GOOD + '.json'))                                                          # its files are missing locally
        with s.assertRaisesRegex(hw.HwError, 'cannot be replaced'): hw.ensure_build(DEFAULT)
        s.assertEqual([c for c, t in s.calls], ['deploy_net'])                                                            # only the refused deploy: no set_good, no promote
        (s.mod / 'builds' / (hw.HK_SET_GOOD + '.json')).write_text(json.dumps({'tag': hw.HK_SET_GOOD, 'flags': {'telem': True}}))
        s.calls[:] = []; real = s.console
        def bad(cmd, *a, **k):
            if cmd == 'set_good': raise hw.HwError('set_good failed')
            return real(cmd, *a, **k)
        with mock.patch.object(hw, 'agent', bad), s.assertRaisesRegex(hw.HwError, 'set_good failed'): hw.ensure_build(DEFAULT)
        s.assertEqual(s.dev, None); s.assertEqual(s.good, DEFAULT)                                                        # no second deploy, good.xbe unchanged

    def test_a_second_restore_after_the_old_dev_became_good_does_not_loop(s):
        s.promote_old = True; s.good = DEFAULT; s.dev = OTHER
        hw.ensure_build(DEFAULT, require_deployed=True); s.assertEqual(s.dev, DEFAULT); s.assertEqual(s.good, OTHER)
        s.dev = OTHER; s.good = DEFAULT; s.calls[:] = []                                                                  # a test image ran, then dev became good again
        hw.ensure_build(DEFAULT, require_deployed=True)
        s.assertEqual([c for c, t in s.calls], ['deploy_net', 'set_good', 'deploy_net']); s.assertEqual(s.dev, DEFAULT)

    def test_the_hk_job_may_run_the_restore_and_is_charged_to_nobody(s):
        d = {'script': 'tools/measure/hw_cmds_job.py', 'args': ['ensure_build', DEFAULT, '--require-deployed']}
        s.assertEqual(hw.job_ticket('hk-restore', d, DEFAULT), 'hk')
        with s.assertRaises(hw.NotSent): hw.job_ticket('hk-restore', dict(d, args=['ensure_build', OTHER, '--require-deployed']), DEFAULT)

    def test_the_boot_guard_still_refuses_a_deploy_whose_fallback_is_the_build(s):
        s.budget.write_text('default\t%s\n' % hw.HK_SET_GOOD); s.good = hw.HK_SET_GOOD    # the fallback is the default itself: no different known-good exists
        with s.assertRaisesRegex(hw.HwError, 'cannot be replaced'): hw.ensure_build(hw.HK_SET_GOOD)
        s.assertEqual(s.sets(), [])                                                       # no set_good, no promote
        s.assertIsNotNone(DS.fallback_problem('a', 'a', {})); s.assertIsNone(DS.fallback_problem('a', 'b', {}))
        s.good = OTHER; s.budget.write_text('default\t%s\n' % DEFAULT)                    # a banned fallback is never installed
        with mock.patch.object(hw, 'BANNED_DEFAULTS', {hw.HK_SET_GOOD}), s.assertRaises(hw.NotSent): hw.set_good(hw.HK_SET_GOOD)


if __name__ == '__main__':
    unittest.main()
