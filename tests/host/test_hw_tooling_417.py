"""#417: the hw_cmds_job fit check and restore reservation (tools/measure/img319_job.py fit_problem / restore_s, the real hw time constants), and
hw.put of halo_hd.ini (backup first, other ini and .xbe still refused). Only the console is supplied (hw.agent / hw._ls / hw.get answers)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
import hw
import img319_job as IJ


class Fit(unittest.TestCase):
    NOW = 1000.0

    def setUp(self):                                                        # #529: no measured history (the restore is priced from agent/step_wall.tsv and the hk- jobs of the real ledger): the old worst case
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        Path(tmp.name, 'hw_log.jsonl').write_text('')
        old = os.environ.get('HW_AGENT_DIR'); os.environ['HW_AGENT_DIR'] = tmp.name
        self.addCleanup(lambda: os.environ.pop('HW_AGENT_DIR') if old is None else os.environ.__setitem__('HW_AGENT_DIR', old))

    def problem(self, cmds, restore, left):
        return IJ.fit_problem(hw, [c.split() for c in cmds], restore, self.NOW + left, now=self.NOW)

    def test_a_menu_load_needs_its_own_time_and_is_refused_with_261_s_left(self):
        why = self.problem(['to_game c40'], None, 261)                      # job 411: ~612 s of menu load against 261 s of ticket
        self.assertIsNotNone(why); self.assertIn('261 s of its ticket budget', why); self.assertIn('nothing sent', why)
        self.assertIsNone(self.problem(['to_game c40'], None, 900))

    def test_restore_time_is_reserved_before_the_commands_run(self):
        # 412-c: a deploy needs ~405 s; the commands fit alone (420 s) but not with the restore (620 s) in 700 s
        self.assertIsNone(self.problem(['ensure_build t300c'], None, 700))
        why = self.problem(['ensure_build t300c'], 't261mrpta', 700)
        self.assertIsNotNone(why); self.assertIn('restore %.0f s reserved up front' % IJ.restore_s(hw), why)
        self.assertIsNone(self.problem(['ensure_build t300c'], 't261mrpta', IJ.deploy_worst_s(hw) + IJ.ATTACH_S * IJ.attach_extra(hw, IJ.deploy_worst_s(hw)) + IJ.restore_s(hw)))      # (#531: the worst case counts the readiness wait; #567: + the re-attach of a deploy above the step cap)

    def test_restore_covers_set_good_a_deploy_and_health(self):
        self.assertGreater(IJ.restore_s(hw), hw.DEPLOY_WAIT + sum(IJ.RESTORE_MAX_S[::2]))                          # #422: deploy wait + measured set_good and health maxima
        self.assertEqual(IJ.restore_s(hw), sum(IJ.RESTORE_MAX_S) + IJ.RESTORE_SLACK_S)

    def test_no_bridge_job_means_no_check_and_sleep_counts_its_seconds(self):
        self.assertIsNone(IJ.fit_problem(hw, [['to_game']], 't1', None))
        self.assertIsNone(self.problem(['sleep 100', 'health', 'keep'], None, 210))
        self.assertIsNotNone(self.problem(['sleep 100', 'health'], None, 110))

    def test_413_plan_fits_1740_s_but_three_deploys_and_a_menu_load_do_not(self):      # #422
        plan = ['ensure_build t300c'] + ['press A'] * 40 + ['peek x'] * 8 + ['poke x 01'] * 4 + ['screenshot a'] * 3 + ['health']
        self.assertIsNone(self.problem(plan, 't261mrpta', 1740))
        big = ['ensure_build a', 'ensure_build b', 'ensure_build c', 'to_game c40']
        why = self.problem(big, 't261mrpta', 1740)
        self.assertIsNotNone(why); self.assertIn('restore 620 s reserved up front', why)

    def test_flag_prefixes_are_skipped_when_naming_the_command(self):
        c = '--budget 600 to_game c40'.split()
        self.assertIsNotNone(IJ.fit_problem(hw, [c], None, self.NOW + 100, now=self.NOW, cmd_at=lambda x: 2))      # (cmd_at as hw_cmds_job passes it)
        self.assertEqual(IJ.command_s(hw, c, 2), IJ.command_s(hw, ['to_game']))


class PutIni(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='put417_'); self.ag = os.path.join(self.d, 'agent'); os.makedirs(self.ag)
        self.mod = os.path.join(self.d, 'mod'); os.makedirs(os.path.join(self.mod, 'telemetry', 'console'))
        self.saved = (hw.AG, os.environ.get('HW_DATA_DIR')); hw.AG = self.ag; os.environ['HW_DATA_DIR'] = self.mod
        self.src = os.path.join(self.mod, 'halo_hd.ini'); Path(self.src).write_bytes(b'key=1' + chr(10).encode() + b' ' * 3994)
        self.calls = []
        def agent(cmd, *a, **kw): self.calls.append(('agent', cmd)); return {'bytes': 6, 'crc32': 1, 'seconds': 0.1, 'kb_s': 1}
        def get(name, local=None, overwrite=False):
            self.calls.append(('get', name, local))
            if self.fail_get: raise hw.HwError('no reply')
            Path(hw._local(local)[1]).write_bytes(self.backup_bytes); return {}
        self.fail_get, self.backup_bytes, self.listed = False, b'vsync=2\n', [('halo_hd.ini',)]
        for n, v in (('need', lambda: None), ('agent', agent), ('get', get), ('log', lambda *a, **k: None), ('_ls', lambda *a, **k: self.listed)):
            p = mock.patch.object(hw, n, v); p.start(); self.addCleanup(p.stop)

    def tearDown(self):
        hw.AG = self.saved[0]
        if self.saved[1] is None: os.environ.pop('HW_DATA_DIR', None)
        else: os.environ['HW_DATA_DIR'] = self.saved[1]

    def test_the_console_ini_is_fetched_before_it_is_replaced(self):
        out = hw.put(self.src, 'halo_hd.ini', overwrite=True)
        self.assertEqual([c[0] for c in self.calls], ['get', 'agent']); self.assertIn('halo_hd.ini.bak_', out['backup'])
        with open(hw._local(out['backup'])[1], 'rb') as f: self.assertEqual(f.read(), b'vsync=2\n')

    def test_a_wrong_size_ini_is_refused_before_anything_is_sent(self):
        for n in (0, 6, 3999, 4001):
            Path(self.src).write_bytes(b'k' * n)
            with self.assertRaisesRegex(hw.HwError, 'exactly 4000 B'): hw.put(self.src, 'halo_hd.ini', overwrite=True)
        self.assertEqual(self.calls, [])

    def test_no_backup_no_put(self):
        self.fail_get = True
        with self.assertRaisesRegex(hw.HwError, 'backup could not be fetched'): hw.put(self.src, 'halo_hd.ini', overwrite=True)
        self.assertNotIn(('agent', 'upload'), self.calls)
        self.fail_get = False; self.backup_bytes = b''
        with self.assertRaisesRegex(hw.HwError, 'empty or missing'): hw.put(self.src, 'halo_hd.ini', overwrite=True)
        self.assertNotIn(('agent', 'upload'), self.calls)

    def test_a_listed_ini_still_needs_overwrite(self):
        with self.assertRaisesRegex(hw.HwError, 'overwrite=true'): hw.put(self.src, 'halo_hd.ini')
        self.assertEqual(self.calls, [])

    def test_a_console_without_the_ini_needs_no_backup(self):
        self.listed = []
        out = hw.put(self.src, 'halo_hd.ini'); self.assertNotIn('backup', out); self.assertEqual([c[0] for c in self.calls], ['agent'])

    def test_other_ini_and_xbe_are_still_refused(self):
        for n in ('boot.ini', 'other_halo_hd.ini', 'dev.xbe', 'halo_hd.ini.xbe'):
            with self.assertRaisesRegex(hw.HwError, 'deploy files'): hw.put(self.src, n, overwrite=True)
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
