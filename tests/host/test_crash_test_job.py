"""#160: tools/measure/crash_test_job.py. The real poll (wait_back), the real hang verdict, the real hw latch (set_latch / latched /
console_up code in tools/hw.py on a scratch agent dir) and the real deploy_safety.parse_boot_flg run; only the console's answer (the
ping callable and the get transfer) is supplied, because there is no console here. A silent console must leave the latch SET and
never call console_up; the recovery step must write the file and parse it."""
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
import hw
import deploy_safety as DS
import crash_test_job as C


class Clock:
    def __init__(self): self.t = 0.0
    def now(self): return self.t
    def sleep(self, s): self.t += s


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='ctj_'); self.ag = os.path.join(self.d, 'agent'); os.makedirs(self.ag)
        self.mod = os.path.join(self.d, 'mod'); os.makedirs(self.mod)
        self.saved = (hw.AG, hw.OWNER, os.environ.get('HW_DATA_DIR'))
        hw.AG, hw.OWNER = self.ag, 'pm'; os.environ['HW_DATA_DIR'] = self.mod

    def tearDown(self):
        hw.AG, hw.OWNER = self.saved[0], self.saved[1]
        if self.saved[2] is None: os.environ.pop('HW_DATA_DIR', None)
        else: os.environ['HW_DATA_DIR'] = self.saved[2]

    def test_answer_returns_build(self):
        c = Clock(); n = [0]
        def ping():
            n[0] += 1
            if n[0] < 3: raise hw.HwError('ping: no reply')
            return 't160a'
        r = C.wait_back(ping, 240, 10, c.sleep, c.now)
        self.assertEqual(r['back'], 't160a'); self.assertEqual(len(r['errors']), 2)

    def test_silence_is_hang_and_latch_stays(self):
        c = Clock(); calls = []
        def ping(): calls.append(1); raise hw.HwError('ping: no reply')
        with mock.patch.object(hw, 'console_up', side_effect=AssertionError('the job must never clear the latch')) as cu:
            r = C.wait_back(ping, 240, 10, c.sleep, c.now)
            self.assertIsNone(r['back']); self.assertEqual(len(calls), 24)
            self.assertIsNone(hw.latched())
            self.assertEqual(C.hang(r), C.EXIT_HANG)               # the real verdict -> the real hw.set_latch
            cu.assert_not_called()
        rec = hw.latched()
        self.assertIsNotNone(rec); self.assertIn('hang', rec['reason'])
        with self.assertRaises(hw.ConsoleDown): hw.acquire('pm', task='x')      # and the latch really blocks the next job
        self.assertEqual(C.hang(r), C.EXIT_HANG); self.assertEqual(hw.latched()['id'], rec['id'])   # a second verdict keeps the first record

    def test_agent_latch_ends_wait_and_is_kept(self):
        c = Clock()
        with self.assertRaises(hw.ConsoleDown):
            try: hw.set_latch('agent guard: hard lock')
            except hw.ConsoleDown: raise
        rec = hw.latched()
        def ping(): hw.acquire('pm', task='p')                     # the real refusal a latched console gives
        r = C.wait_back(ping, 240, 10, c.sleep, c.now)
        self.assertTrue(r.get('latched')); self.assertLessEqual(r['seconds'], 10)
        self.assertEqual(C.hang(r), C.EXIT_HANG)
        self.assertEqual(hw.latched()['id'], rec['id']); self.assertEqual(hw.latched()['reason'], 'agent guard: hard lock')

    def test_recovery_writes_and_parses_boot_record(self):
        body = struct.pack('<II40s40sI', DS.BG_MAGIC, 3, b'dev.xbe|t160a', b'', 1)
        def get(name, local):
            self.assertEqual(name, 'h720boot.flg')
            _, here = hw._local(local); os.makedirs(os.path.dirname(here), exist_ok=True)
            with open(here, 'wb') as f: f.write(body)
        rec = C.fetch_boot_flg(get, 't160a_after_hang')
        self.assertTrue(rec['magic_ok']); self.assertEqual(rec['state'], 3); self.assertEqual(rec['strikes'], 1)
        self.assertEqual(rec['attempt'], 'dev.xbe|t160a')
        self.assertTrue(os.path.isfile(os.path.join(self.mod, 'telemetry', 'console', 't160a_after_hang.flg')))
        with self.assertRaises(ValueError): C.fetch_boot_flg(get, '../x')

    def test_recovery_reports_previous_boot_stage(self):          # #192: the 100 B record's stage / prev_stage reach the BOOT_RECORD; a 92 B record has none
        def mk(body):
            def get(name, local):
                _, here = hw._local(local); os.makedirs(os.path.dirname(here), exist_ok=True)
                with open(here, 'wb') as f: f.write(body)
            return get
        rec = C.fetch_boot_flg(mk(struct.pack('<II40s40sIII', DS.BG_MAGIC, 1, b'dev.xbe|t192a', b'', 0, 2, 4)), 't192_new')
        self.assertEqual((rec['stage'], rec['prev_stage']), (2, 4)); self.assertIn('first Present', rec['prev_stage_text'])
        rec = C.fetch_boot_flg(mk(struct.pack('<II40s40sI', DS.BG_MAGIC, 1, b'dev.xbe|t160a', b'', 1)), 't192_old')
        self.assertNotIn('prev_stage', rec); self.assertEqual(rec['strikes'], 1)

    def test_cleanup_goes_scene_then_menu(self):                  # #188: lease release needs a drawn menu after the return
        calls = []
        ok, steps = C.cleanup(lambda *c: (calls.append(c) or (0, 'ok')))
        self.assertTrue(ok); self.assertEqual(calls, [('scene-prepare', 'b30_battle'), ('to_menu',)])

    def test_cleanup_stops_at_first_failure(self):
        calls = []
        def run(*c): calls.append(c); return 1, 'boom'
        ok, steps = C.cleanup(run)
        self.assertFalse(ok); self.assertEqual(calls, [('scene-prepare', 'b30_battle')]); self.assertEqual(steps, [('scene-prepare b30_battle', 1)])

    def test_cleanup_only_after_return_never_on_hang(self):
        with mock.patch.object(C, 'wait_back', return_value={'back': None, 'seconds': 240.0, 'errors': []}), \
             mock.patch.object(C, 'clean_after_return', side_effect=AssertionError('no cleanup on hang')) as cl, \
             mock.patch.object(C, 'hang', return_value=C.EXIT_HANG), \
             mock.patch.object(hw, 'acquire', return_value={'token': 'x'}), mock.patch.object(hw, 'release'), \
             mock.patch.object(C.time, 'sleep'), \
             mock.patch.object(C.subprocess, 'run', return_value=mock.Mock(stdout='', returncode=0)):
            self.assertEqual(C.main(['0']), C.EXIT_HANG); cl.assert_not_called()

    def test_main_runs_cleanup_after_return(self):
        with mock.patch.object(C, 'wait_back', return_value={'back': 't1', 'seconds': 5.0, 'errors': []}), \
             mock.patch.object(C, 'clean_after_return', return_value=0) as cl, \
             mock.patch.object(hw, 'acquire', return_value={'token': 'x'}), mock.patch.object(hw, 'release'), \
             mock.patch.object(C.time, 'sleep'), \
             mock.patch.object(C.subprocess, 'run', return_value=mock.Mock(stdout='', returncode=0)):
            self.assertEqual(C.main(['0']), 0); cl.assert_called_once()


    def test_clean_after_return_runs_steps_then_releases_in_job_mode(self):
        order = []; envs = []
        def run(cmd, **k):
            order.append(cmd[2]); envs.append(k['env']); return mock.Mock(returncode=0, stdout='ok', stderr='')
        with mock.patch.object(hw, 'release', side_effect=lambda o, t: order.append('release')), \
             mock.patch.object(C.subprocess, 'run', side_effect=run):
            self.assertEqual(C.clean_after_return('tk'), 0)
        self.assertEqual(order, ['scene-prepare', 'to_menu', 'release'])
        for e in envs: self.assertEqual(e['HW_JOB'], '1'); self.assertEqual(e['HW_TOKEN'], 'tk')

    def _run_main(self, pings, cleanup_rc=0):
        """C.main through the real wait_back / ping_held / clean_after_return / cleanup; only the console is absent: hw.agent (the ping),
        hw.acquire / hw.release (recorded, in order) and the subprocess (hw.py steps) are supplied. -> the ordered event list"""
        ev = []; it = iter(pings); real_wait = C.wait_back
        fast = lambda ping, *a, **k: real_wait(ping, 240, 10, lambda s: None, time.time)      # the real poll loop, no real sleeping
        def agent(cmd, *a, **k):
            ev.append('ping'); r = next(it)
            if isinstance(r, Exception): raise r
            return {'build': r}
        def run(cmd, **k):
            ev.append(cmd[2]); return mock.Mock(returncode=cleanup_rc if cmd[2] in ('scene-prepare', 'to_menu') else 0, stdout='', stderr='')
        with mock.patch.object(hw, 'agent', side_effect=agent), \
             mock.patch.object(hw, 'acquire', side_effect=lambda *a, **k: ev.append('acquire') or {'token': 'tk'}), \
             mock.patch.object(hw, 'release', side_effect=lambda o, t: ev.append('release')), \
             mock.patch.object(hw, 'set_latch'), mock.patch.object(C, 'wait_back', side_effect=fast), \
             mock.patch.object(C.time, 'sleep'), mock.patch('builtins.print'), \
             mock.patch.object(C.subprocess, 'run', side_effect=run):
            code = C.main(['0'])
        return code, ev

    def test_poll_leases_do_not_release_only_final_cleanup_does(self):    # #215: a release = the clean check; once, after cleanup
        code, ev = self._run_main([hw.HwError('ping: no reply'), hw.HwError('ping: no reply'), 't215a'])
        self.assertEqual(code, 0)
        self.assertEqual(ev.count('acquire'), 1); self.assertEqual(ev.count('release'), 1)
        self.assertEqual(ev[-3:], ['scene-prepare', 'to_menu', 'release'])
        self.assertEqual(ev.count('ping'), 3)
        self.assertLess(max(i for i, e in enumerate(ev) if e == 'ping'), ev.index('scene-prepare'))
        self.assertNotIn('release', ev[:-1])

    def test_failed_cleanup_still_releases_once_at_the_end(self):
        code, ev = self._run_main(['t215a'], cleanup_rc=1)
        self.assertEqual(code, C.EXIT_CLEANUP); self.assertEqual(ev[-1], 'release'); self.assertEqual(ev.count('release'), 1)

    def test_hang_releases_once_after_the_polls(self):
        with mock.patch.object(C, 'wait_back', return_value={'back': None, 'seconds': 240.0, 'errors': []}):
            code, ev = self._run_main([])
        self.assertEqual(code, C.EXIT_HANG); self.assertEqual(ev.count('release'), 1); self.assertEqual(ev[-1], 'release')


if __name__ == '__main__': unittest.main()
