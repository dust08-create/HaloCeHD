"""#494: a held status.json must not starve the watchdog (heartbeat + progress), a restarted agent must not launch an unverified upload, and an interrupted deploy restores the known good build.
Real tools/watchdog_rule.py, tools/xbox_agent.py (isolated agent folder) and tools/hw.py ensure_build; only os.replace (the OneDrive hold) and the console link are patched."""
import json, os, sys, tempfile, time, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools')); sys.path.insert(0, HERE)
import watchdog_rule as W
with mock.patch.dict(os.environ, {'HW_AGENT_DIR': tempfile.mkdtemp(prefix='wd494_'), 'HW_AGENT_PORT': '0'}):
    import xbox_agent as A
import deploy_safety as DS
import hw
from test_deploy_468 import Base


class Heartbeat(unittest.TestCase):
    def test_held_status_json_for_minutes_does_not_kill_a_healthy_agent(self):
        w = W.Watch(); t0 = 1000.0
        with mock.patch('os.replace', side_effect=PermissionError(5, 'held')):
            self.assertFalse(A.write_status({'x': 1}))
        for t in range(0, 600):
            age = W.beat_age(t0 + t, t0, t0 + t - 0.5)
            self.assertIsNone(w.decide(float(t), age, {'cmd': 'deploy_net', 'progress': None}), 't=%d' % t)

    def test_hung_agent_still_killed_within_the_same_bound(self):
        w = W.Watch()
        age = W.beat_age(2000.0, 1900.0, 2000.0 - W.HEARTBEAT_S - 1)
        self.assertIn('no heartbeat', w.decide(0.0, age, None))
        self.assertIsNone(w.decide(0.0, W.beat_age(2000.0, 1900.0, 2000.0 - W.HEARTBEAT_S + 5), None))
    def test_missing_files_are_a_starting_agent(self):
        self.assertEqual(W.beat_age(5.0, None, None), 0.0)

    def test_heartbeat_lives_outside_the_agent_folder_and_is_shared_with_the_supervisor(self):
        with mock.patch.dict(os.environ, {'HW_STATE_DIR': os.path.dirname(A.HEARTBEAT)}): self.assertEqual(A.HEARTBEAT, W.heartbeat_path(A.AG))       # the isolated test agent: same name rule as the supervisor's
        env = {k: v for k, v in os.environ.items() if k != 'HW_STATE_DIR'}
        env['LOCALAPPDATA'] = os.path.join(tempfile.gettempdir(), 'la494')
        with mock.patch.dict(os.environ, env, clear=True): self.assertEqual(os.path.dirname(W.heartbeat_path(A.AG)), os.path.join(env['LOCALAPPDATA'], 'halo720'))   # the live agent: not in its OneDrive folder
        self.assertNotEqual(W.heartbeat_path(A.AG), W.heartbeat_path(A.AG + 'x'))
        sup = open(os.path.join(HERE, '..', '..', 'tools', 'agent_supervisor.pyw')).read()
        self.assertIn('watchdog_rule.heartbeat_path(AG)', sup); self.assertIn('watchdog_rule.read_busy(', sup)

    def test_real_write_heartbeat_carries_busy_and_survives_a_refused_replace(self):
        A.BUSY.update(cmd='c9', since='x'); A.tick(41)
        try:
            self.assertTrue(A.write_heartbeat())
            self.assertEqual(json.load(open(A.HEARTBEAT))['busy']['progress'], 41)
            with mock.patch('os.replace', side_effect=PermissionError(5, 'held')):
                A.tick(42); self.assertTrue(A.write_heartbeat())                           # in place
            self.assertEqual(json.load(open(A.HEARTBEAT))['busy'], {'cmd': 'c9', 'since': 'x', 'progress': 42})
        finally: A.PROGRESS[0] = None; A.BUSY.update(cmd=None, since=None)
    def test_heartbeat_open_refused_falls_back_to_utime(self):
        A.write_heartbeat(); os.utime(A.HEARTBEAT, (1.0, 1.0)); real = open
        def deny(f, *a, **k):
            if str(f).startswith(A.HEARTBEAT): raise PermissionError(5, 'held')
            return real(f, *a, **k)
        with mock.patch('builtins.open', deny): self.assertTrue(A.write_heartbeat())
        self.assertGreater(os.path.getmtime(A.HEARTBEAT), 100.0)


class Progress(unittest.TestCase):
    """the supervisor's loop body with real files: status.json frozen (held), heartbeat live. Time is simulated by passing it in."""
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='wdp494_'); self.sf = os.path.join(self.d, 'status.json'); self.hb = os.path.join(self.d, 'hb.json')
        json.dump({'busy': {'cmd': 'up1', 'progress': 5}}, open(self.sf, 'w'))                  # the last good status.json, never replaced again
    def beat(self, progress, cmd='up1'): json.dump({'pid': 1, 'busy': {'cmd': cmd, 'since': 'x', 'progress': progress}}, open(self.hb, 'w'))
    def run_sim(self, secs, progress_at):
        w = W.Watch(); busy = None
        for t in range(secs):
            self.beat(progress_at(t)); busy = W.read_busy(self.hb, self.sf, busy)
            why = w.decide(float(t), W.beat_age(float(t), -1e9, float(t)), busy)                 # status.json mtime ancient, heartbeat fresh
            if why: return t, why
        return None
    def test_frozen_status_json_live_heartbeat_advancing_counter_never_killed(self):
        self.assertIsNone(self.run_sim(900, lambda t: t // 5))
    def test_a_stuck_counter_is_killed_after_the_progress_bound(self):
        t, why = self.run_sim(900, lambda t: 7)
        self.assertIn('no progress', why); self.assertAlmostEqual(t, W.PROGRESS_S, delta=2)
    def test_a_torn_heartbeat_is_unknown_not_a_stall_nor_a_reset(self):
        self.beat(3); b = W.read_busy(self.hb, self.sf, None)
        open(self.hb, 'w').write('{"pid": 1, "bu')                                              # torn
        self.assertEqual(W.read_busy(self.hb, self.sf, b), b)
        open(self.hb, 'w').write(''); self.assertEqual(W.read_busy(self.hb, self.sf, b), b)
    def test_no_heartbeat_file_falls_back_to_status_json(self):
        self.assertEqual(W.read_busy(os.path.join(self.d, 'none.json'), self.sf, None), {'cmd': 'up1', 'progress': 5})


class LaunchGuard(unittest.TestCase):
    def setUp(self):
        for p in (A.UPSTATE, A.UPSTATE + '.tmp'):
            try: os.remove(p)
            except OSError: pass
        import queue
        self.sent = []; sent = self.sent
        class Net:
            upq = queue.Queue(); send = staticmethod(sent.append); online = staticmethod(lambda *a: False)
            st = {}; send_ping = staticmethod(lambda: None); wait = staticmethod(lambda *a: None)      # (#580: a launch now pings and waits for the new boot's pong; this console never answers, the cap is shortened below)
        self.net = Net
        self.p = [mock.patch.object(A, 'need_console'), mock.patch.object(A, 'NET', Net), mock.patch.object(A, 'BOOT_WAIT_S', 0.3)]
        for p in self.p: p.start()
        self.addCleanup(lambda: [p.stop() for p in self.p])

    def test_interrupted_upload_is_never_launched_after_a_restart(self):
        A.set_upload_state('dev.xbe', 0xABCD1234, False)
        with self.assertRaises(DS.Unsafe) as c: A.c_launch_net({'name': 'dev.xbe'})
        self.assertIn('never verified', str(c.exception)); self.assertEqual(self.sent, [])

    def test_verified_dev_xbe_and_untracked_good_xbe_launch(self):
        A.set_upload_state('dev.xbe', 1, False); A.set_upload_state('dev.xbe', 1, True)
        A.c_launch_net({'name': 'dev.xbe'}); A.c_launch_net({'name': 'good.xbe'})
        self.assertEqual(len(self.sent), 2)

    def console_with(self, files):
        """a console holding D:\<name> = bytes: only the 'G' read (console_get1) is replaced; console_identity / console_probe / the known-build match are the real ones"""
        def get1(name, off, timeout=None, tries=None):
            b = files.get(name)
            return None if b is None else (len(b), 0, b[off:off + 1024])
        def download(name, local, limit=None):
            with open(local, 'wb') as f: f.write(files[name])
        self.reads = []
        def counted(name, local, limit=None): self.reads.append(name); return download(name, local, limit)
        class Patches:
            def __enter__(s_): s_.ps = [mock.patch.object(A, 'console_get1', get1), mock.patch.object(A, 'download_or_release', counted), mock.patch.object(A, 'console_release')]; [p.start() for p in s_.ps]
            def __exit__(s_, *e): [p.stop() for p in s_.ps]
        return Patches()

    def builds(self, tags=('tgood',), sizes=None):
        d = tempfile.mkdtemp(prefix='b494_'); os.makedirs(os.path.join(d, 'builds'))
        for t in tags:
            data = (t.encode() * 3000)[:3000 + len(t)]
            open(os.path.join(d, 'builds', t + '.xbe'), 'wb').write(data); json.dump({'tag': t}, open(os.path.join(d, 'builds', t + '.json'), 'w'))
        return d
    def xbe(self, t): return (t.encode() * 3000)[:3000 + len(t)]

    def test_no_record_dev_xbe_is_seeded_only_from_a_known_build_on_the_console(self):
        mod = self.builds(('tgood', 'tother'))
        for label, content in (('missing', None), ('empty', ''), ('torn', '{"dev.xbe": {"crc": "0x1", "verif'), ('not an object', '[1]')):
            with self.subTest(label), mock.patch.object(A, 'MOD', mod):
                try: os.remove(A.UPSTATE)
                except OSError: pass
                if content is not None: open(A.UPSTATE, 'w').write(content)
                self.assertIsNone(A.upload_state()) if content is not None else None
                del self.sent[:]
                with self.console_with({'dev.xbe': self.xbe('tgood')}): A.c_launch_net({'name': 'dev.xbe'})          # byte-identical to a known build: launches, and is recorded
                self.assertEqual(len(self.sent), 1); self.assertTrue(A.upload_state()['dev.xbe']['verified'])
                with self.console_with({}): A.c_launch_net({'name': 'dev.xbe'})                                          # the record now stands: no console read needed
                self.assertEqual(len(self.sent), 2)

    def test_a_cut_off_or_unknown_dev_xbe_with_no_record_is_refused_naming_the_fix(self):
        mod = self.builds(('tgood',))
        for label, held in (('upload cut off (shorter)', self.xbe('tgood')[:-1000]), ('same size, other bytes', b'z' * len(self.xbe('tgood'))), ('unreadable', None)):
            with self.subTest(label), mock.patch.object(A, 'MOD', mod):
                try: os.remove(A.UPSTATE)
                except OSError: pass
                del self.sent[:]
                with self.console_with({} if held is None else {'dev.xbe': held}), mock.patch.object(A, 'download_or_release', side_effect=RuntimeError('cannot read')):
                    with self.assertRaises(DS.Unsafe) as c: A.c_launch_net({'name': 'dev.xbe'})
                self.assertIn('deploy a known good build', str(c.exception)); self.assertEqual(self.sent, []); self.assertFalse(os.path.exists(A.UPSTATE))

    def test_a_damaged_middle_with_the_right_size_and_last_chunk_is_refused_and_the_whole_file_was_read(self):
        mod = self.builds(('tgood',)); good = self.xbe('tgood'); bad = bytearray(good); bad[1500] ^= 0xFF; bad = bytes(bad)
        self.assertEqual((len(bad), bad[-1024:]), (len(good), good[-1024:]))
        try: os.remove(A.UPSTATE)
        except OSError: pass
        with mock.patch.object(A, 'MOD', mod), self.console_with({'dev.xbe': bad}):
            with self.assertRaises(DS.Unsafe) as c: A.c_launch_net({'name': 'dev.xbe'})
            self.assertEqual(self.reads, ['dev.xbe'])
        self.assertIn('deploy a known good build', str(c.exception)); self.assertEqual(self.sent, []); self.assertFalse(os.path.exists(A.UPSTATE))

    def test_a_banned_build_on_the_console_is_not_seeded(self):
        mod = self.builds(tuple(DS.BANNED_BUILDS))
        with mock.patch.object(A, 'MOD', mod), self.console_with({'dev.xbe': self.xbe(next(iter(DS.BANNED_BUILDS)))}):
            with self.assertRaises(DS.Unsafe) as c: A.c_launch_net({'name': 'dev.xbe'})
        self.assertIn('banned', str(c.exception)); self.assertEqual(self.sent, [])

    def test_an_unverified_record_is_not_overridden_by_the_console_check(self):
        mod = self.builds(('tgood',)); A.set_upload_state('dev.xbe', 1, False)
        with mock.patch.object(A, 'MOD', mod), self.console_with({'dev.xbe': self.xbe('tgood')}):
            with self.assertRaises(DS.Unsafe) as c: A.c_launch_net({'name': 'dev.xbe'})
        self.assertIn('never verified', str(c.exception))

    def test_good_xbe_without_a_record_launches(self):
        A.c_launch_net({'name': 'good.xbe'}); self.assertEqual(len(self.sent), 1)

    def test_record_written_by_tmp_and_replace(self):
        with mock.patch('os.replace', wraps=os.replace) as rp: A.set_upload_state('dev.xbe', 1, True)
        rp.assert_called_once(); self.assertEqual(rp.call_args[0][1], A.UPSTATE); self.assertFalse(os.path.exists(A.UPSTATE + '.tmp'))

    def test_real_upload_marks_unverified_before_the_first_byte(self):
        f = os.path.join(A.AG, 'img.bin')
        with open(f, 'wb') as fh: fh.write(b'x' * 100)
        seen = []
        def first_send(m):
            seen.append(A.upload_state().get('dev.xbe')); raise RuntimeError('link down')
        with mock.patch.object(self.net, 'send', staticmethod(first_send)):
            with self.assertRaises(RuntimeError): A.upload(f, 'dev.xbe')
        self.assertFalse(seen[0]['verified']); self.assertIn('never verified', A.launch_problem('dev.xbe'))


class RestoreAfterInterrupted(Base):
    """the real hw.ensure_build; the agent (console) is the only thing replaced"""
    DEF = 'tdef'
    def setUp(s):
        Base.setUp(s)
        b = s.mod / 'builds'; b.joinpath(s.DEF + '.xbe').write_bytes(b'y' * 3000)
        for e in ('.map', '.syms', '.nm'): b.joinpath(s.DEF + e).write_text('')
        b.joinpath(s.DEF + '.json').write_text(json.dumps({'tag': s.DEF, 'flags': {'telem': True}}))
        for p in (mock.patch.object(hw, 'budget_config', lambda *a, **k: ({}, s.DEF)), mock.patch.object(hw.DS, 'default_build_problem', lambda *a, **k: None)):
            p.start(); s.addCleanup(p.stop)
        s.calls = []

    def fake_agent(s, first_error):
        """deploy_net #1 fails with first_error, later ones succeed; the boot-record read (get) has no console"""
        def ag(cmd, *a, **k):
            if cmd != 'deploy_net': raise hw.HwError('no console')
            s.calls.append(k.get('xbe'))
            if len(s.calls) == 1: raise hw.HwError(first_error)
            return {'steps': []}
        return ag
    def test_an_agent_restart_mid_deploy_restores_the_default_build(s):
        ag = s.fake_agent('AgentRestarted: the agent was restarted while this command ran')
        with mock.patch.object(hw, 'agent', ag):
            with s.assertRaises(hw.HwError) as c: hw.ensure_build('tz')
        s.assertEqual(s.calls, ['mod/builds/tz.xbe', 'mod/builds/%s.xbe' % s.DEF])
        s.assertIn('AgentRestarted', str(c.exception)); s.assertIn('restored the known good build tdef', str(c.exception))

    def test_an_unsafe_upload_refusal_restores_too_and_a_plain_failure_does_not(s):
        for err, restored in (('upload test.xbe: D:\\test.xbe holds 10 B: not launching', True), ('some other failure', False)):
            s.calls = []; ag = s.fake_agent(err)
            with mock.patch.object(hw, 'agent', ag):
                with s.assertRaises(hw.HwError): hw.ensure_build('tz', retry=True)
            s.assertEqual(len(s.calls), 2 if restored else 1, err)

    def test_a_failed_restore_is_named_not_hidden(s):
        def ag(cmd, *a, **k):
            if cmd != 'deploy_net': raise hw.HwError('no console')
            s.calls.append(1); raise hw.HwError('AgentRestarted: x' if len(s.calls) == 1 else 'boom')
        with mock.patch.object(hw, 'agent', ag):
            with s.assertRaises(hw.HwError) as c: hw.ensure_build('tz')
        s.assertIn('RESTORE of tdef FAILED', str(c.exception)); s.assertFalse(hw.RESTORING[0])


if __name__ == '__main__': unittest.main()
