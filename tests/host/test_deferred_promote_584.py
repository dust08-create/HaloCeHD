"""#584 (S15 of #527): the deferred promote of a guarded deploy. The REAL tools/xbox_agent.py (c_deploy_net, the pong hook, promo_tick / promo_settle,
run_cmd, c_status) runs against the fake console of test_deploy_safety.py (the console's real UDP wire format on loopback). Nothing the tests claim to verify is stubbed:
a build that falls silent, reboots, is replaced or is changed on the PC must leave dev.xbe the OLD build; one that stays up is promoted, before any command that boots
something else. Safety review: #72 (verified upload, different known fallback), #86 (size + crc read-back, never launch an unverified file), #494 (upload record, restart)."""
import os
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parents[1] / 'tools')); sys.path.insert(0, str(HERE.parents[1] / 'tools' / 'measure'))
import test_deploy_safety as T

DS = T.DS


class AdvFake(T.Fake):
    """the fake console whose game thread runs: `presents` rises with every answer (a real console presents ~60 / s), unless `frozen` (the network side still answers)"""
    frozen = False

    def pong(s, tag=None):
        if not s.frozen and 'loops' not in s.knobs: s.presents += 10
        super().pong(tag)


class Deferred(T.Wire):
    HOLD = 0.8                                   # promote_after of these tests (s); production 30
    GAP = 3.0                                    # HOLD_GAP_S of these tests (s): the agent's hello is every 1 s, so a live fake never gaps this long

    def setUp(self):
        super().setUp()
        a = self.ag
        self.addCleanup(setattr, a, 'HOLD_GAP_S', a.HOLD_GAP_S); a.HOLD_GAP_S = self.GAP
        self.addCleanup(setattr, a, 'FINAL_PONG_S', a.FINAL_PONG_S); a.FINAL_PONG_S = 1.5
        self.addCleanup(setattr, a, 'PRESENT_GAP_S', a.PRESENT_GAP_S); a.PRESENT_GAP_S = 0.3
        self.addCleanup(setattr, T, 'Fake', T.Fake); T.Fake = AdvFake
        a.PROMO.update(pend=None, w=None, mk=None, notes=[])
        for p in (a.PROMO_STATE, a.PROMO_STATE + '.tmp'):
            try: os.remove(p)
            except OSError: pass

    def defer(self, tag='t200b', hold=None, **kw):
        a = {'xbe': 'mod/builds/%s.xbe' % tag, 'wait_boot': 20, 'promote_after': self.HOLD if hold is None else hold, 'defer_promote': True}; a.update(kw)
        return self.ag.c_deploy_net(a)

    def pend(self): return self.ag.PROMO['pend']

    def wait_due(self):
        while time.time() < self.pend()['due'] + 0.05: time.sleep(0.05)

    def cmd(self, c, **kw): return self.ag.run_cmd('t', dict(kw, cmd=c))

    def dev_untouched(self):
        self.assertEqual(self.fake.files['dev.xbe'], T.xbe('t100a'), 'dev.xbe is not the old build')
        self.assertFalse(os.path.exists(os.path.join(self.ag.AG, 'deployed.txt')), 'deployed.txt says a promotion happened')

    # ---- 1: the deploy returns on the first answer; the promote is pending, persisted, restart-safe ----
    def test_deploy_returns_with_the_promote_pending_and_touches_nothing_on_dev(self):
        self.console(T.xbe('t300c'))
        t0 = time.time(); out = self.defer(hold=30); dt = time.time() - t0
        self.assertEqual(out['promote'], 'pending'); self.assertLess(dt, 15, 'the deploy waited out the hold')
        names = [s[0] if isinstance(s, tuple) else s for s in out['steps']]
        self.assertIn('promote pending', names); self.assertNotIn('promote dev.xbe', names); self.assertNotIn('keep old dev.xbe as good.xbe', names)
        self.assertIn('boots', names); self.assertIn('X test.xbe', self.fake.ops)
        self.dev_untouched(); self.assertEqual(self.fake.files['good.xbe'], T.xbe('t300c'))
        self.assertNotIn('FG dev.xbe', self.fake.ops); self.assertEqual(self.pend()['tag'], 't200b')
        self.assertTrue(os.path.exists(self.ag.PROMO_STATE))

    def test_without_the_flag_the_deploy_still_promotes_inline(self):
        self.console(T.xbe('t300c'))
        out = self.ag.c_deploy_net({'xbe': 'mod/builds/t200b.xbe', 'wait_boot': 20, 'promote_after': 0.05})
        self.assertNotIn('promote', out); self.assertIsNone(self.pend()); self.assertEqual(self.fake.files['dev.xbe'], T.xbe('t200b'))

    def test_a_pending_promote_survives_an_agent_restart_and_is_promoted_after_a_new_hold(self):
        self.console(T.xbe('t300c')); self.defer(hold=1.5)
        a = self.ag; first_due = self.pend()['due']
        a.PROMO.update(pend=None, w=None, mk=None, notes=[])                          # a fresh process: nothing in memory
        a.promo_restore()
        p = self.pend(); self.assertIsNotNone(p); self.assertEqual(p['tag'], 't200b'); self.assertTrue(p['restored']); self.assertGreater(p['due'], first_due - 0.01)
        self.assertEqual(a.c_status({})['promote']['pending']['tag'], 't200b')
        a.promo_tick(); self.assertIsNotNone(self.pend(), 'promoted before its (restarted) hold ended'); self.dev_untouched()
        self.wait_due(); a.promo_tick()
        self.assertIsNone(self.pend()); self.assertEqual(self.fake.files['dev.xbe'], T.xbe('t200b')); self.assertEqual(self.fake.files['good.xbe'], T.xbe('t100a'))

    def test_a_record_older_than_the_gap_is_refused_on_restart(self):
        self.console(T.xbe('t300c')); self.defer(hold=30); a = self.ag
        a.PROMO['pend']['seen_at'] -= 100; a.promo_save()
        a.PROMO.update(pend=None, w=None, mk=None, notes=[]); a.promo_restore()
        self.assertIsNone(self.pend()); self.dev_untouched()
        self.assertRegex(' '.join(a.promo_take_notes()), r'NOT promoted t200b: the agent was down')

    def test_a_torn_record_is_dropped_not_promoted(self):
        self.console(T.xbe('t300c')); a = self.ag
        with open(a.PROMO_STATE, 'w') as f: f.write('{"pend": {"tag": "t200b"')
        a.promo_restore(); self.assertIsNone(self.pend())

    # ---- 2: promote after the hold, always settled before a relaunch ----
    def test_promote_runs_once_the_build_has_stayed_up_the_hold(self):
        self.console(T.xbe('t300c')); self.defer(); a = self.ag
        a.promo_tick(); self.assertIsNotNone(self.pend()); self.dev_untouched()      # not due: nothing happens
        self.wait_due(); a.promo_tick()
        self.assertIsNone(self.pend()); self.assertEqual(self.fake.files['dev.xbe'], T.xbe('t200b')); self.assertEqual(self.fake.files['good.xbe'], T.xbe('t100a'))
        self.assertTrue(open(os.path.join(a.AG, 'deployed.txt')).read().strip().endswith('mod/builds/t200b.xbe'))
        self.assertTrue(a.upload_state()['dev.xbe']['verified'])                      # #494: the record of the promote upload is verified
        r = self.cmd('status'); self.assertTrue(r['ok']); self.assertRegex(' '.join(r['promote_notes']), 'promoted t200b to dev.xbe')

    def test_a_relaunch_during_the_hold_waits_out_the_hold_then_promotes_then_launches(self):
        """D-proc-136: the promote is always before a relaunch, not refused because the relaunch came early (a deploy followed by a relaunch is the normal job)"""
        self.console(T.xbe('t300c')); self.defer(hold=2.5)
        t0 = time.time(); r = self.cmd('launch_net', name='good.xbe'); dt = time.time() - t0
        self.assertTrue(r['ok'], r); self.assertGreater(dt, 1.5, 'the relaunch did not wait for the hold'); self.assertIsNone(self.pend())
        self.assertEqual(self.fake.files['dev.xbe'], T.xbe('t200b')); self.assertRegex(' '.join(r['promote_notes']), 'promoted t200b to dev.xbe')
        ops = self.fake.ops; self.assertLess(ops.index('FG dev.xbe'), ops.index('X good.xbe')); self.assertLess(max(i for i, o in enumerate(ops) if o == 'UC'), ops.index('X good.xbe'))
        self.assertIsNone(self.cmd('status').get('promote_notes'))                    # reported once

    def test_a_relaunch_during_the_hold_of_an_unhealthy_build_is_not_promoted_but_still_runs(self):
        self.console(T.xbe('t300c'), loops=3); self.defer(hold=2.5)
        r = self.cmd('launch_net', name='good.xbe'); self.assertTrue(r['ok'], r)
        self.assertIsNone(self.pend()); self.dev_untouched(); self.assertRegex(' '.join(r['promote_notes']), 'NOT promoted t200b: the build rebooted')
        self.assertIn('X good.xbe', self.fake.ops); self.assertNotIn('FG dev.xbe', self.fake.ops)

    def test_every_boot_command_settles_first(self):
        for c in ({'cmd': 'launch_net'}, {'cmd': 'deploy_net'}, {'cmd': 'set_good'}, {'cmd': 'reboot'}, {'cmd': 'erelaunch'}, {'cmd': 'ereset'}, {'cmd': 'crashtest'}, {'cmd': 'launch'},
                  {'cmd': 'upload', 'name': 'dev.xbe'}, {'cmd': 'upload', 'name': 'test.xbe'}, {'cmd': 'upload', 'name': 'good.xbe'}, {'cmd': 'ccmd', 'n': '5'}, {'cmd': 'ccmd', 'n': '0x10'}):
            self.assertTrue(self.ag.boots_something(c), c)
        for c in ({'cmd': 'status'}, {'cmd': 'peek'}, {'cmd': 'load_map'}, {'cmd': 'upload', 'name': 'x.bin'}, {'cmd': 'ccmd', 'n': '8'}, {'cmd': 'get'}):
            self.assertFalse(self.ag.boots_something(c), c)

    def test_a_relaunch_after_the_hold_promotes_first_then_boots(self):
        self.console(T.xbe('t300c')); self.defer(); self.wait_due()
        r = self.cmd('launch_net', name='good.xbe'); self.assertTrue(r['ok'], r)
        self.assertEqual(self.fake.files['dev.xbe'], T.xbe('t200b'))
        ops = self.fake.ops; self.assertLess(ops.index('FG dev.xbe'), len(ops) - 1 - ops[::-1].index('X good.xbe'))     # the promote's rename and upload came before the launch
        self.assertLess(max(i for i, o in enumerate(ops) if o == 'UC'), max(i for i, o in enumerate(ops) if o == 'X good.xbe'))
        self.assertRegex(' '.join(r['promote_notes']), 'promoted t200b')

    def test_a_new_deploy_settles_the_old_one_first(self):
        self.build('t400d'); self.console(T.xbe('t300c')); self.defer(hold=1.5)
        out = self.ag.run_cmd('t', {'cmd': 'deploy_net', 'xbe': 'mod/builds/t400d.xbe', 'wait_boot': 20, 'promote_after': 30, 'defer_promote': True})
        self.assertTrue(out['ok'], out); self.assertEqual(self.pend()['tag'], 't400d')
        self.assertRegex(' '.join(out['promote_notes']), 'promoted t200b'); self.assertEqual(self.fake.files['dev.xbe'], T.xbe('t200b'))
        self.assertEqual(self.fake.files['good.xbe'], T.xbe('t100a'))                  # the new deploy's fallback check saw the settled state

    def test_set_good_settles_first(self):
        self.console(T.xbe('t300c')); self.defer(hold=1.0)
        r = self.cmd('set_good', xbe='mod/builds/t100a.xbe'); self.assertTrue(r['ok'], r)
        self.assertIsNone(self.pend()); self.assertRegex(' '.join(r['promote_notes']), 'promoted t200b')
        self.assertEqual(self.fake.files['dev.xbe'], T.xbe('t200b')); self.assertEqual(self.fake.files['good.xbe'], T.xbe('t100a'))

    # ---- 3: a build that stops, reboots, is replaced or changed is NEVER promoted ----
    def test_a_build_that_stops_answering_is_never_promoted(self):
        self.console(T.xbe('t300c')); self.defer(hold=1.0)
        self.fake.silent_until = time.time() + 1000                                    # hung
        self.ag.promo_tick(); self.assertIsNotNone(self.pend(), 'a silence alone is not a refusal before the due time')
        self.wait_due(); self.ag.promo_tick()
        self.assertIsNone(self.pend()); self.dev_untouched(); self.assertNotIn('FG dev.xbe', self.fake.ops)
        self.assertRegex(' '.join(self.ag.promo_take_notes()), r'NOT promoted t200b: the build does not answer as t200b')

    def test_a_silence_of_a_level_load_with_the_same_boot_returning_still_promotes(self):
        """the common job shape: load_map right after the deploy. The console is silent longer than the old gap, then the same boot answers again"""
        self.console(T.xbe('t300c')); self.defer(hold=1.0)
        self.fake.silent_until = time.time() + self.GAP + 1.0; time.sleep(self.GAP + 1.5)           # silent past HOLD_GAP_S, then back (no reboot: same presents counter)
        t0 = time.time()
        while not self.ag.NET.online(2) and time.time() - t0 < 10: time.sleep(0.1)
        self.assertTrue(self.ag.NET.online(2), 'the fake did not come back'); self.wait_due(); self.ag.promo_tick()
        self.assertIsNone(self.pend()); self.assertEqual(self.fake.files['dev.xbe'], T.xbe('t200b')); self.assertRegex(' '.join(self.ag.promo_take_notes()), 'promoted t200b')

    def test_a_relaunch_on_a_hung_build_is_refused_its_promote_still_runs_and_its_result_carries_the_note(self):
        """(c) the console hangs after the deploy; the relaunch arrives during the hold: it waits, the promote is refused (nothing answers), the relaunch itself runs (the console is back by then)"""
        self.console(T.xbe('t300c')); self.defer(hold=1.5)
        self.fake.silent_until = time.time() + 5.0                                     # hung through the hold and the promote's own 3 s wait for an answer
        r = self.cmd('launch_net', name='good.xbe', boot_wait=1.0)                    # (the real need_console: the console was silent < 6 s)
        self.assertTrue(r['ok'], r); self.assertIsNone(self.pend()); self.dev_untouched(); self.assertNotIn('FG dev.xbe', self.fake.ops)
        self.assertRegex(' '.join(r['promote_notes']), 'NOT promoted t200b: the build does not answer'); self.assertIn('boot_after_s', r['result'])             # the relaunch itself ran to its end

    def test_pongs_that_keep_coming_with_presents_stuck_are_not_promoted(self):
        """(d) M2: the network side answers, the game thread is frozen"""
        self.console(T.xbe('t300c')); self.defer(hold=0.8); self.fake.frozen = True
        self.wait_due(); self.ag.promo_tick()
        self.assertIsNone(self.pend()); self.dev_untouched(); self.assertRegex(' '.join(self.ag.promo_take_notes()), r'NOT promoted t200b: presents are stuck at')

    def test_an_agent_restart_during_a_freeze_is_refused(self):
        """(a)"""
        self.console(T.xbe('t300c')); self.defer(hold=1.0); a = self.ag; self.fake.frozen = True
        a.PROMO.update(pend=None, w=None, mk=None, notes=[]); a.promo_restore(); self.assertTrue(self.pend()['restored'])
        self.wait_due(); a.promo_tick()
        self.assertIsNone(self.pend()); self.dev_untouched(); self.assertRegex(' '.join(a.promo_take_notes()), r'NOT promoted t200b: presents are stuck')

    def test_an_agent_restart_then_a_power_cycle_into_the_old_build_is_refused(self):
        """(b) the restart loses the boot rows; the console then comes back as the OLD build (dev.xbe) with a new boot: the restored watch sees another build"""
        self.console(T.xbe('t300c')); self.defer(hold=1.5); a = self.ag
        a.PROMO.update(pend=None, w=None, mk=None, notes=[]); a.promo_restore()
        self.fake.tag = 't100a'; self.fake.presents = 0                                # power cycle: the old build, a fresh boot
        t0 = time.time()
        while (a.NET.st.get('pong') or {}).get('build') != 't100a' and time.time() - t0 < 8: time.sleep(0.1)
        self.wait_due(); a.promo_tick()
        self.assertIsNone(self.pend()); self.dev_untouched(); self.assertNotIn('FG dev.xbe', self.fake.ops)
        self.assertRegex(' '.join(a.promo_take_notes()), r'NOT promoted t200b: another build answered \(t100a\)')

    def test_concurrent_saves_do_not_collide(self):
        self.console(T.xbe('t300c')); self.defer(hold=30); a = self.ag; errs = []
        def hammer():
            try:
                for _ in range(40): a.promo_save()
            except Exception as e: errs.append(e)
        import threading
        ts = [threading.Thread(target=hammer) for _ in range(4)]; [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(errs, []); import json; self.assertEqual(json.load(open(a.PROMO_STATE))['pend']['tag'], 't200b')

    def test_a_build_that_reboots_after_its_first_answer_is_never_promoted(self):
        self.console(T.xbe('t300c'), loops=3); self.defer(hold=1.0)
        time.sleep(2.5); self.ag.promo_tick()
        self.assertIsNone(self.pend()); self.dev_untouched()
        self.assertRegex(' '.join(self.ag.promo_take_notes()), r'NOT promoted t200b: the build rebooted')

    def test_another_build_answering_in_the_hold_is_never_promoted(self):
        self.console(T.xbe('t300c')); self.defer(hold=1.0)
        self.fake.tag = 't100a'; time.sleep(1.5); self.ag.promo_tick()                  # the console is somewhere else (a relaunch from outside the agent)
        self.assertIsNone(self.pend()); self.dev_untouched(); self.assertRegex(' '.join(self.ag.promo_take_notes()), r'another build answered \(t100a\)')

    def test_a_strict_boot_loop_in_the_launch_window_is_refused_at_the_promote(self):
        self.console(T.xbe('t300c')); self.defer(hold=0.5, strict=True); a = self.ag
        for i in range(3): a.BOOTS.pong({'build': 't200b', 'presents': 5, 'boot': 0x100 + i}, 'x')    # three more boots heard since the launch (a new boot id each)
        self.wait_due(); a.promo_tick()
        self.assertIsNone(self.pend()); self.dev_untouched(); self.assertRegex(' '.join(a.promo_take_notes()), r'NOT promoted t200b: boot loop: \d boots answered')

    def test_a_changed_pc_file_is_not_promoted(self):
        self.console(T.xbe('t300c')); self.defer(hold=0.4)
        with open(os.path.join(self.builds, 't200b.xbe'), 'ab') as f: f.write(b'x')   # rebuilt under the same tag after it was tested
        self.wait_due(); self.ag.promo_tick()
        self.assertIsNone(self.pend()); self.dev_untouched(); self.assertRegex(' '.join(self.ag.promo_take_notes()), 'changed since it was tested')

    def test_a_strict_loop_in_the_deploy_window_fails_the_deploy_itself(self):
        self.console(T.xbe('t300c'), loops=3)
        with mock.patch.object(self.ag, 'BOOT_WARN_N', 0), mock.patch.object(self.ag.boot_summary, '__defaults__', (0, 30)):
            with self.assertRaisesRegex(RuntimeError, r'boot loop: .*NOT promoted, dev.xbe unchanged'): self.defer(hold=30, strict=True)
        self.assertIsNone(self.pend()); self.dev_untouched()

    # ---- 4: the #72 / #86 / #494 guarantees of the promote itself ----
    def test_a_promote_upload_that_does_not_verify_leaves_dev_unlaunchable(self):
        """#86 / #494: the promote upload is read back like any upload; a damaged D:\\dev.xbe is reported and its record stays unverified (launch_problem refuses it)"""
        self.console(T.xbe('t300c'), corrupt_mid='dev.xbe'); self.defer(hold=0.4); self.wait_due(); self.ag.promo_tick()
        self.assertIsNone(self.pend()); self.assertRegex(' '.join(self.ag.promo_take_notes()), r'promote of t200b FAILED')
        self.assertIn('never verified', self.ag.launch_problem('dev.xbe'))
    def test_a_banned_or_same_fallback_still_refuses_before_anything_is_uploaded(self):
        """#72: the fallback check runs at the deploy (nothing uploaded, nothing pending) exactly as before"""
        self.console(T.xbe('t200b'))                                                    # good.xbe already IS the build being deployed
        with self.assertRaises(DS.Unsafe): self.defer()
        self.assertIsNone(self.pend()); self.assertFalse([o for o in self.fake.ops if o.startswith('U') or o.startswith('X')])

    def test_the_old_dev_becomes_the_fallback_only_when_it_differs_and_is_known(self):
        """#72 at the promote: dev.xbe (t100a) -> good.xbe by the console's rename, identified by crc on the console, not by deployed.txt"""
        self.console(T.xbe('t300c')); self.defer(hold=0.3); self.wait_due(); self.ag.promo_tick()
        self.assertEqual(self.fake.files['good.xbe'], T.xbe('t100a')); self.assertEqual(self.fake.files['dev.xbe'], T.xbe('t200b'))

    def test_the_test_upload_is_verified_before_the_launch_exactly_as_before(self):
        """#86: a damaged test.xbe is refused before 'X' even in deferred mode (nothing pending)"""
        self.console(T.xbe('t300c'), disk_short=7168)
        with self.assertRaises(DS.Unsafe): self.defer()
        self.assertIsNone(self.pend()); self.assertFalse([o for o in self.fake.ops if o.startswith('X')]); self.dev_untouched()

    # ---- 6: hw.ensure_build over a pending promote (the real hw code and the real agent code; only hw's reads of a live lease / log are faked, as test_restore_460 does) ----
    def hw_env(self, hold=3.0):
        import json
        import hw
        a = self.ag; root = Path(a.PROJ)
        for d in ('inbox', 'done'): os.makedirs(os.path.join(a.AG, d), exist_ok=True)
        for n, txt in ((hw.MOCK_MARK, 'mock'), ('hw_log.jsonl', '')):
            with open(os.path.join(a.AG, n), 'w') as f: f.write(txt)
        for t in ('t100a', 't200b'):
            self.build(t, flags={'telem': True})
            for e in ('.map', '.syms', '.nm'):
                with open(os.path.join(self.builds, t + e), 'w') as f: f.write('')
        bud = root / 'console_budget.tsv'; bud.write_text('default\tt100a\n')
        saved = {k: getattr(hw, k) for k in ('AG', 'TS', 'DEADLINE', 'OWNER', 'TOKEN', 'BUDGET_FILE')}; env = os.environ.get('HW_DATA_DIR')
        hw.AG, hw.TS, hw.DEADLINE, hw.BUDGET_FILE = a.AG, 0.02, None, str(bud); os.environ['HW_DATA_DIR'] = a.MOD
        def undo():
            for k, v in saved.items(): setattr(hw, k, v)
            os.environ.pop('HW_DATA_DIR') if env is None else os.environ.__setitem__('HW_DATA_DIR', env)
        self.addCleanup(undo)
        for f in os.listdir(a.AG):                                                       # a lease left by an earlier test of this class (one agent folder)
            if 'lease' in f.lower(): shutil.rmtree(os.path.join(a.AG, f), True) if os.path.isdir(os.path.join(a.AG, f)) else os.remove(os.path.join(a.AG, f))
        lease = hw.acquire('t584', 'test', ttl=900); hw.OWNER, hw.TOKEN = 't584', lease['token']
        sent = []
        def agent(cmd, wait=30, resumable=False, retries=0, io_s=0.0, **kw):
            sent.append((cmd, dict(kw)))
            if cmd != 'deploy_net': raise AssertionError(cmd)
            return self.ag.c_deploy_net(dict(kw, wait_boot=20, promote_after=hold))       # the REAL deploy; only the hold is shortened (production 30 s)
        for n, v in (('agent', agent), ('status', lambda: self.ag.status_dict()), ('_snap', lambda *x, **k: {'build': (self.ag.NET.st.get('pong') or {}).get('build')}),
                     ('known_bad_refusal', lambda *x, **k: None), ('_last_deploy', lambda xbe: None), ('_pong_names', lambda tag: True),
                     ('_wait_drawn', lambda secs: {'drawn': None, 'note': 'fake'})):
            p = mock.patch.object(hw, n, v); p.start(); self.addCleanup(p.stop)
        return hw, sent

    def test_hw_ensure_build_returns_with_the_promote_pending_and_counts_it_as_deployed(self):
        self.console(T.xbe('t300c')); hw, sent = self.hw_env(hold=20.0)
        t0 = time.time(); out = hw.ensure_build('t200b', require_deployed=True); dt = time.time() - t0
        self.assertEqual([c for c, k in sent], ['deploy_net']); self.assertTrue(sent[0][1]['defer_promote'])                      # hw asks for the deferral by default
        self.assertTrue(out['deployed']); self.assertEqual(out['promote'], 'pending'); self.assertEqual(out['reset_build'], 't200b')
        self.assertLess(dt, 19.0, 'ensure_build waited out the 20 s hold'); self.dev_untouched()
        self.assertEqual(hw.pending_promote(), 't200b'); self.assertIsNone(hw.reset_build())                                      # dev.xbe's record is still the old one: nothing promoted yet
        again = hw.ensure_build('t200b', require_deployed=True)                                                                  # the build runs and its promote is pending: nothing to deploy
        self.assertTrue(again['deployed']); self.assertEqual([c for c, k in sent], ['deploy_net'])
        self.pend()['due'] = time.time(); self.wait_due(); self.ag.promo_tick(); self.assertEqual(hw.reset_build(), 't200b'); self.assertIsNone(hw.pending_promote())

    def test_hw_learns_of_a_later_refusal_and_does_not_call_the_build_deployed(self):
        """M3: a refusal comes back on a later command's result; hw logs it, and ensure_build (require_deployed) deploys again instead of trusting the earlier deployed: true"""
        self.console(T.xbe('t300c')); hw, sent = self.hw_env()
        self.assertTrue(hw.ensure_build('t200b', require_deployed=True)['deployed'])
        self.fake.frozen = True                                                        # the game thread freezes inside the hold
        r = self.cmd('launch_net', name='good.xbe', boot_wait=0.5)                    # the next command's result carries the refusal
        self.assertRegex(' '.join(r['promote_notes']), 'NOT promoted t200b: presents are stuck')
        with mock.patch('sys.stderr') as err: hw._promote_notes('launch_net', r)
        self.assertIn('NOT promoted t200b', ''.join(c.args[0] for c in err.write.call_args_list))
        self.fake.frozen = False; self.assertIsNone(hw.reset_build())
        out = hw.ensure_build('t200b', require_deployed=True)
        self.assertEqual([c for c, k in sent], ['deploy_net', 'deploy_net'], 'the refused build was not deployed again'); self.assertTrue(out['deployed'])

    def test_agent_cmd_map_sym_follows_the_pending_tag(self):
        import json
        import agent_cmd
        self.console(T.xbe('t300c')); self.defer(hold=30)
        with open(os.path.join(self.ag.AG, 'deployed.txt'), 'w') as f: f.write('2026-12-08T10:00:00 mod/builds/t100a.xbe\n')
        with open(os.path.join(self.ag.AG, 'status.json'), 'w') as f: json.dump(self.ag.status_dict(), f)
        for t, sym in (('t100a', 0x111), ('t200b', 0x222)):
            with open(os.path.join(self.builds, t + '.map'), 'w') as f: f.write('%08X g_sym\n' % sym)
        with mock.patch.object(agent_cmd, 'AG', self.ag.AG), mock.patch.object(agent_cmd, 'MOD', self.ag.PROJ + os.sep + 'mod'):
            self.assertEqual(agent_cmd.map_sym('g_sym'), 0x222)

    # ---- 5: status shows the pending promote ----
    def test_status_shows_the_pending_promote(self):
        self.console(T.xbe('t300c')); self.assertIsNone(self.ag.c_status({})['promote']['pending'])
        self.defer(hold=30); st = self.ag.c_status({})['promote']['pending']
        self.assertEqual(st['tag'], 't200b'); self.assertTrue(st['since']); self.assertTrue(st['due']); self.assertGreater(st['due_in_s'], 20); self.assertLessEqual(st['due_in_s'], 30)


for _n in dir(T.Wire):                          # the inherited tests of test_deploy_safety run there, not again here
    if _n.startswith('test_'): setattr(Deferred, _n, None)
if __name__ == '__main__': unittest.main()
