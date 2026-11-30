"""#71 (D-proc-88): the console time budget per ticket (tools/hw.py budget_*, tools/hw_bridge.py run_one) and the batched reads of
tools/hw.py batched_u32s. A fake hw_log.jsonl and agent folder in a temp dir; no console, no agent."""
import json
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import hw
import hw_bridge

MIN = 60.0
NAP = '/'.join(('tools', 'measure', 'nap.py'))              # (a temp mod's script, built so refcheck does not read it as a tree path)


def line(cmd, job, ticket, ts, **kw):
    e = {'t': 'x', 'ts': ts, 'owner': None, 'sid': None, 'kind': 'job', 'cmd': cmd, 'args': dict({'job': job, 'ticket': ticket}, **kw.pop('args', {})), 'result': ''}
    e.update(kw); return json.dumps(e) + '\n'


class Budget(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.log = os.path.join(self.d, 'hw_log.jsonl'); self.cfg = os.path.join(self.d, 'budget.tsv')
        with open(self.cfg, 'w') as f: f.write('# c\ndefault\ttdflt\n')

    def write(self, *lines):
        with open(self.log, 'a') as f:
            f.write('{"kind": "send", "cmd": "peek", "ts": 1}\nnot json "kind": "job"\n'); f.writelines(lines)

    def test_ticket_from_job_id(self):
        self.assertEqual(hw.job_ticket('006-base'), 6)
        self.assertEqual(hw.job_ticket('071b-link'), 71)
        self.assertEqual(hw.job_ticket('220h_rest2'), 220)
        for bad in ('cut-smoke', 'ch0695_s3_mir_b', '0123456-x', 'base'):
            with self.assertRaises(hw.NotSent, msg=bad): hw.job_ticket(bad)

    def test_housekeeping_only_restores_the_default(self):
        ok = {'script': 'tools/measure/hw_cmds_job.py', 'args': ['ensure_build', 'tdflt', ';;', 'health']}
        self.assertEqual(hw.job_ticket('hk-restore', ok, 'tdflt'), 'hk')
        for args in (['ensure_build', 't006a'], ['poke', 'g_gov_en', '00'], ['ensure_build', 'tdflt', ';;', 'scene-load', 'battle1'], []):
            with self.assertRaises(hw.NotSent, msg=args): hw.job_ticket('hk-x', dict(ok, args=args), 'tdflt')
        with self.assertRaises(hw.NotSent): hw.job_ticket('hk-x', dict(ok, script=NAP), 'tdflt')
        with self.assertRaises(hw.NotSent): hw.job_ticket('hk-x', ok, None)          # no default build configured: nothing is housekeeping

    def test_slices_add_up(self):
        now = 10000.0
        self.write(line('start', '006-a', 6, 100, args={'cap': 1800}), line('end', '006-a', 6, 700, seconds=600.0),
                   line('start', '006-b', 6, 800, args={'cap': 1200}), line('end', '006-b', 6, 1400, seconds=600.0),
                   line('start', '051-x', 51, 1500, args={'cap': 1800}), line('end', '051-x', 51, 2500, seconds=1000.0))
        self.assertEqual(hw.budget_used(6, now, self.log), 1200.0)
        g = hw.budget_gate('006-c', now=now, log_path=self.log, cfg_path=self.cfg)
        self.assertEqual((g['ticket'], g['used_s'], g['cap_s']), (6, 1200.0, 600.0))      # the next slice gets only what is left
        self.write(line('start', '006-c', 6, 1500, args={'cap': 600}), line('end', '006-c', 6, 2100, seconds=600.0))
        with self.assertRaises(hw.NotSent) as c: hw.budget_gate('006-d', now=now, log_path=self.log, cfg_path=self.cfg)
        self.assertIn('used 30.0 of 30 console min', str(c.exception))
        self.assertIn('0.0 left', str(c.exception))
        self.assertEqual(hw.budget_gate('051-y', now=now, log_path=self.log, cfg_path=self.cfg)['cap_s'], 800.0)   # other tickets unaffected

    def test_waiver_lines_add(self):
        self.write(line('start', '006-a', 6, 0, args={'cap': 1800}), line('end', '006-a', 6, 1800, seconds=1800.0))
        with open(self.cfg, 'a') as f: f.write('waiver\t#6\t10\towner 11-29\nwaiver\t6\t5\towner 11-30\nwaiver\t7\t99\tnot this one\n')
        g = hw.budget_gate('006-b', now=5000, log_path=self.log, cfg_path=self.cfg)
        self.assertEqual((g['allowed_s'], g['cap_s']), (45 * MIN, 15 * MIN))

    def test_unfinished_job_counts_up_to_its_cap(self):
        self.write(line('start', '071-a', 71, 1000, args={'cap': 300}))
        self.assertEqual(hw.budget_used(71, 1100, self.log), 100.0)          # still running
        self.assertEqual(hw.budget_used(71, 9999, self.log), 300.0)          # its end line never came: charged its whole cap

    def test_housekeeping_is_free_and_large_logs_scan(self):
        with open(self.log, 'w') as f:
            pad = '{"kind": "send", "cmd": "peek", "args": {"addr": "0x1"}, "ts": 1}\n' * 300000      # > one 16 MB read block
            f.write(pad); f.write(line('start', 'hk-r', 'hk', 5, args={'cap': 900})); f.write(line('end', 'hk-r', 'hk', 900, seconds=895.0))
            f.write(pad); f.write(line('end', '071-a', 71, 9, seconds=42.5))
        self.assertEqual(hw.budget_used(71, 1000, self.log), 42.5)
        hk = {'script': 'tools/measure/hw_cmds_job.py', 'args': ['ensure_build', 'tdflt']}
        self.assertEqual(hw.budget_gate('hk-r2', hk, now=1000, log_path=self.log, cfg_path=self.cfg)['ticket'], 'hk')


class BridgeBudget(unittest.TestCase):
    """the bridge refuses, caps and charges file-front-door jobs (a temp mod with a sleeping measure script)"""
    def setUp(self):
        self.t = Path(tempfile.mkdtemp()); self.ag = self.t / 'agent'; self.mod = self.t / 'mod'
        (self.ag / 'jobs').mkdir(parents=True); (self.mod / 'tools' / 'measure').mkdir(parents=True); (self.mod / 'docs').mkdir()
        (self.ag / 'bridge_token.txt').write_text('tok')
        self.open_list([71, 72])
        (self.mod / 'tools' / 'measure' / 'nap.py').write_text('import sys, time\nprint("nap", flush=True)\ntime.sleep(float(sys.argv[1]))\n')
        self.p = [mock.patch.object(hw, 'AG', str(self.ag)), mock.patch.object(hw, 'BUDGET_FILE', str(self.mod / 'docs' / 'console_budget.tsv'))]
        for p in self.p: p.start()
        self.b = hw_bridge.Bridge(self.ag, self.mod)

    def tearDown(self):
        self.b.close()
        for p in self.p: p.stop()

    def open_list(self, nums, written=None):
        """#110 S8: agent/open_tickets.txt as the PM writes it"""
        from datetime import datetime
        w = written or datetime.now().astimezone().isoformat(timespec='seconds')
        (self.ag / hw.OPEN_FILE).write_text('# written %s\n%s' % (w, ''.join('%d\n' % n for n in nums)))

    def test_ticket_zero_unknown_stale_or_missing_list_refused(self):
        """#110 S8 through the real bridge: a job whose ticket is 0, 999 or not in the list is refused and its script never runs"""
        from datetime import datetime, timedelta
        for job, why in (('000-a', 'not an issue number'), ('999-a', '#999 is not in the open-issue list'), ('073-a', '#73 is not in the open-issue list')):
            s = self.run_job(job, 0)
            self.assertEqual((s['state'], s['budget']), ('failed', 'refused'), job); self.assertIn(why, s['error'])
            self.assertFalse((self.ag / 'jobs' / (job + '.log')).exists(), job + ': the script ran')
        self.assertEqual(self.run_job('071-a', 0)['state'], 'done')                              # an open ticket still runs
        self.open_list([71], written=(datetime.now().astimezone() - timedelta(days=3, minutes=1)).isoformat(timespec='seconds'))
        s = self.run_job('071-b', 0); self.assertEqual(s['budget'], 'refused'); self.assertIn('PM must refresh', s['error'])
        (self.ag / hw.OPEN_FILE).unlink()
        s = self.run_job('071-c', 0); self.assertEqual(s['budget'], 'refused'); self.assertIn('PM must refresh', s['error'])
        self.open_list([71], written=(datetime.now().astimezone() - timedelta(days=2, hours=23)).isoformat(timespec='seconds'))
        self.assertEqual(self.run_job('071-d', 0)['state'], 'done')                              # 3 days is the limit

    def test_hk_job_is_not_checked_against_the_list(self):
        self.assertEqual(hw.ticket_gate('hk'), None)

    def test_open_list_parsing(self):
        for text, why in (('', 'no "# written'), ('71\n', 'no "# written'), ('# written yesterday\n71\n', 'no "# written'),
                          ('# written 2999-01-01T00:00:00Z\n71\n', 'future'), ('# written %sZ\n71\nabc\n' % hw.iso(time.time())[:19], 'not an issue number'),
                          ('# written 2026-11-30T04:46:27\n71\n', 'no Z or UTC offset'), ('# written 2026-11-30\n71\n', 'no Z or UTC offset')):
            p = self.ag / 'ot.txt'; p.write_text(text)
            with self.assertRaises(hw.NotSent, msg=text) as c: hw.open_tickets(str(p))
            self.assertIn(why, str(c.exception))
        p.write_text('# written 2026-11-30T10:00:00Z\n# note\n\n71\n 72 \n')
        self.assertEqual(hw.open_tickets(str(p), now=1796040000.0), {71, 72})
        p.write_text('# written 2026-11-30T04:46:27-06:00\n71\n')                          # an offset is as good as Z
        self.assertEqual(hw.open_tickets(str(p), now=1796040000.0), {71})

    def run_job(self, job, secs):
        hw_bridge.write(self.ag / 'jobs' / (job + '.json'), {'owner': 'pm', 'script': NAP, 'args': [str(secs)]})
        self.b.scan(); self.b.run_one()
        return hw_bridge.read(self.ag / 'jobs' / (job + '.status.json'))

    def jobs_logged(self):
        with open(self.ag / 'hw_log.jsonl') as f: return [json.loads(l) for l in f if '"kind": "job"' in l]

    def test_no_ticket_refused(self):
        s = self.run_job('smoke', 0)
        self.assertEqual((s['state'], s['budget']), ('failed', 'refused'))
        self.assertIn('names no ticket', s['error'])

    def test_charged_then_capped_then_refused(self):
        s = self.run_job('071-a', 0.2)
        self.assertEqual(s['state'], 'done'); self.assertEqual(s['budget']['ticket'], 71)
        st, en = self.jobs_logged()[-2:]
        self.assertEqual((st['cmd'], en['cmd'], en['args']['ticket']), ('start', 'end', 71))
        self.assertGreater(en['seconds'], 0.1)
        with open(self.ag / 'hw_log.jsonl', 'a') as f: f.write(line('end', '071-old', 71, 1, seconds=30 * MIN - 1.0))   # 1 s left
        t0 = time.time(); s = self.run_job('071-b', 20)
        self.assertLess(time.time() - t0, 10); self.assertEqual(s['state'], 'failed')
        self.assertIn('stopped at the ticket budget', s['error'])
        s = self.run_job('071-c', 0)
        self.assertEqual(s['budget'], 'refused'); self.assertIn('#71 used 30.0 of 30', s['error'])

    def submit(self, job, script, args):
        hw_bridge.write(self.ag / 'jobs' / (job + '.json'), {'owner': 'pm', 'script': script, 'args': args})
        self.b.scan(); self.b.run_one()
        return hw_bridge.read(self.ag / 'jobs' / (job + '.status.json'))

    def test_bad_config_line_refuses_the_job_and_the_queue_goes_on(self):
        cfg = self.mod / 'docs' / 'console_budget.tsv'
        cfg.write_text('default\ttdflt\nwaiver\tabc\t10\n')
        s = self.run_job('071-a', 0)
        self.assertEqual((s['state'], s['budget']), ('failed', 'refused')); self.assertIn('line 2', s['error'])
        cfg.write_text('default\ttdflt\n')
        self.assertEqual(self.run_job('071-b', 0)['state'], 'done')

    def test_unwritable_start_line_refuses_the_job(self):
        (self.ag / 'hw_log.jsonl').mkdir()                    # S3: the append fails for real
        s = self.run_job('071-a', 0)
        self.assertEqual((s['state'], s['budget']), ('failed', 'refused')); self.assertIn('could not be written', s['error'])
        self.assertFalse((self.ag / 'jobs' / '071-a.log').exists())      # the script never ran

    def test_restart_charges_up_to_the_restart_and_the_cap(self):
        from datetime import datetime, timezone
        ago = lambda s: datetime.fromtimestamp(time.time() - s, timezone.utc).isoformat(timespec='seconds')
        for job, start, cap in (('071-long', 100, 30.0), ('071-short', 10, 1800.0)):
            hw_bridge.write(self.ag / 'jobs' / (job + '.status.json'), {'id': job, 'owner': 'pm', 'state': 'running', 'rc': None, 'started': ago(start),
                                                                       'finished': None, 'budget': {'ticket': 71, 'cap_s': cap}})
        (self.ag / 'jobs' / '071-short.log').write_text('x')        # an old log mtime must not matter
        os.utime(self.ag / 'jobs' / '071-short.log', (time.time() - 10, time.time() - 10))
        hw_bridge.Bridge(self.ag, self.mod)
        got = {e['args']['job']: e['seconds'] for e in self.jobs_logged() if e['cmd'] == 'end'}
        self.assertEqual(got['071-long'], 30.0)
        self.assertAlmostEqual(got['071-short'], 10.0, delta=2.0)
        self.assertAlmostEqual(hw.budget_used(71), got['071-long'] + got['071-short'], delta=0.01)

    def test_cap_kills_the_tree_and_holds_the_queue_until_inflight_clears(self):
        tree = '/'.join(('tools', 'measure', 'tree.py')); flag = self.t / 'grandchild_alive'
        (self.mod / 'tools' / 'measure' / 'tree.py').write_text(
            'import subprocess, sys, time\n'
            'subprocess.Popen([sys.executable, "-c", "import sys, time; time.sleep(3); open(sys.argv[1], \'w\').write(\'alive\')", sys.argv[1]])\n'
            'time.sleep(30)\n')
        with open(self.ag / 'hw_log.jsonl', 'a') as f: f.write(line('end', '071-old', 71, 1, seconds=30 * MIN - 1.5))
        s = self.submit('071-a', tree, [str(flag)])
        self.assertIn('stopped at the ticket budget', s['error'])
        (self.ag / 'inbox').mkdir(exist_ok=True); (self.ag / 'inbox' / 'x_peek_hw1.json').write_text('{}')   # a command still in the mailbox
        hw_bridge.write(self.ag / 'jobs' / 'hk-r.json', {'owner': 'pm', 'script': NAP, 'args': ['0']})
        time.sleep(4)
        self.assertFalse(flag.exists(), 'the grandchild outlived the budget kill')
        self.b.scan(); self.b.run_one()
        self.assertEqual(hw_bridge.read(self.ag / 'jobs' / 'hk-r.status.json')['state'], 'queued')      # held
        (self.ag / 'inbox' / 'x_peek_hw1.json').unlink(); self.b.run_one()
        self.assertNotEqual(hw_bridge.read(self.ag / 'jobs' / 'hk-r.status.json')['state'], 'queued')   # (refused: NAP is no housekeeping)

    def bridge_log(self):
        p = self.ag / 'bridge.log'
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def capped_nap(self, job, left=1.5):
        """a 30 s nap with `left` s of #71 budget: the bridge kills it at the cap"""
        with open(self.ag / 'hw_log.jsonl', 'a') as f: f.write(line('end', '071-old', 71, 1, seconds=30 * MIN - left))
        t0 = time.time(); s = self.run_job(job, 30)
        self.assertLess(time.time() - t0, 15, 'run_one blocked'); return s

    def test_failed_tree_kill_falls_back_to_the_job_process(self):
        """the tree kill command fails (only its return code is faked): the job process is still killed, the failure is reported"""
        import subprocess
        with mock.patch.object(hw_bridge.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)):
            s = self.capped_nap('071-a')
        self.assertEqual((s['state'], s['rc']), ('failed', None))
        self.assertIn('tree kill failed (1); killed the job process only', s['error'])
        self.assertTrue(any(e.get('killed') and 'tree kill failed' in e['error'] for e in self.bridge_log()))

    def test_stuck_kill_is_reported_and_the_queue_goes_on(self):
        """the killed job never exits (only the post-kill wait's timeout is faked): run_one returns, says so, and the next job runs"""
        import subprocess
        real = subprocess.Popen.wait
        def wait(p, timeout=None):
            if timeout == hw_bridge.KILL_WAIT_S: raise subprocess.TimeoutExpired(p.args, timeout)
            return real(p, timeout)
        with mock.patch.object(subprocess.Popen, 'wait', wait):
            s = self.capped_nap('071-a')
        self.assertIn('still running 30 s after the kill; left behind, queue continues', s['error'])
        self.assertTrue(any(e.get('killed') and 'left behind' in e['error'] for e in self.bridge_log()))
        self.assertEqual(self.run_job('072-b', 0)['state'], 'done')             # (nothing in the mailbox: the hold releases)

    def test_hold_reason_goes_to_status_and_log_then_refuses_at_the_cap(self):
        (self.ag / 'inbox').mkdir(); (self.ag / 'inbox' / 'x_peek_hw1.json').write_text('{}')
        self.b.hold = dict(since=time.monotonic(), why='the budget kill of 071-a')
        s = self.run_job('072-a', 0)
        self.assertEqual(s['state'], 'queued')
        self.assertIn('held after the budget kill of 071-a: console commands still unanswered: inbox: x_peek_hw1.json', s['held'])
        self.b.run_one()
        held = [e for e in self.bridge_log() if e.get('front') == 'hold' and e.get('job') == '072-a']
        self.assertEqual(len(held), 1); self.assertEqual(held[0]['queue'], ['inbox: x_peek_hw1.json'])   # logged once, not per poll
        self.b.hold['since'] -= hw_bridge.HOLD_MAX_S                              # ten minutes on
        self.b.run_one(); s = hw_bridge.read(self.ag / 'jobs' / '072-a.status.json')
        self.assertEqual((s['state'], s['budget']), ('failed', 'refused'))
        self.assertIn('inbox: x_peek_hw1.json', s['error']); self.assertIn('held 10 min, the cap', s['error'])
        self.assertEqual(self.run_job('072-b', 0)['budget'], 'refused')           # still unanswered: the next one too
        (self.ag / 'inbox' / 'x_peek_hw1.json').unlink()
        self.assertEqual(self.run_job('072-c', 0)['state'], 'done')
        self.assertIsNone(self.b.hold)

    def test_start_up_holds_on_a_left_over_queue(self):
        self.assertIsNone(self.b.hold)                                            # (setUp: empty mailbox)
        (self.ag / 'inbox').mkdir(); (self.ag / 'inbox' / 'x_poke_hw2.json').write_text('{}')
        b = hw_bridge.Bridge(self.ag, self.mod)
        self.assertEqual(b.hold['why'], 'bridge start-up')
        self.assertTrue(any(e.get('event') == 'start-up' and e['queue'] == ['inbox: x_poke_hw2.json'] for e in self.bridge_log()))
        hw_bridge.write(self.ag / 'jobs' / '072-a.json', {'owner': 'pm', 'script': NAP, 'args': ['0']})
        b.scan(); b.run_one()
        self.assertIn('held after bridge start-up', hw_bridge.read(self.ag / 'jobs' / '072-a.status.json')['held'])

    def test_negative_seconds_never_reduce_use(self):
        with open(self.ag / 'hw_log.jsonl', 'a') as f: f.write(line('end', '071-x', 71, 1, seconds=-500.0)); f.write(line('end', '071-y', 71, 2, seconds=60.0))
        self.assertEqual(hw.budget_used(71), 60.0)

    def test_http_job_must_name_a_ticket(self):
        with self.assertRaises(ValueError): self.b.submit({'owner': 'w1', 'script': NAP, 'args': ['0']})
        s = self.b.submit({'owner': 'w1', 'script': NAP, 'args': ['0'], 'ticket': 71})
        self.assertTrue(s['id'].startswith('071-')); self.assertEqual(hw.job_ticket(s['id']), 71)


class OutsideJob(unittest.TestCase):
    """#110 S2: console commands only inside a bridge job. Real paths: the real hw.agent mailbox write and the real hw.py CLI against a dir that
    looks like the real agent dir (bridge_token.txt); nothing is stubbed but the lease check after the gate (need) and the clock limits"""
    def setUp(self):
        self.d = tempfile.mkdtemp()
        for sub in ('inbox', 'done', 'jobs'): os.makedirs(os.path.join(self.d, sub))
        with open(os.path.join(self.d, 'bridge_token.txt'), 'w') as f: f.write('tok')
        hw._JOBOK.clear()
        self.p = [mock.patch.object(hw, 'AG', self.d), mock.patch.object(hw, 'need', lambda *a: None), mock.patch.object(hw, 'DEADLINE', None),
                  mock.patch.object(hw, 'MAILBOX_S', 0.3), mock.patch.object(hw, 'TS', 0.01), mock.patch.dict(os.environ, clear=False)]
        for p in self.p: p.start()
        for k in ('HW_JOB_ID', 'HW_JOB_END'): os.environ.pop(k, None)

    def tearDown(self):
        for p in self.p: p.stop()

    def inbox(self): return os.listdir(os.path.join(self.d, 'inbox'))

    def status(self, job, state):
        with open(os.path.join(self.d, 'jobs', job + '.status.json'), 'w') as f: json.dump({'id': job, 'state': state}, f)

    def peek(self): return hw.agent('peek', 1, addr='0x11000', len=4)

    def test_direct_mailbox_write_outside_a_job_is_refused(self):
        with self.assertRaises(hw.NotSent) as c: self.peek()
        self.assertIn('outside a bridge job', str(c.exception)); self.assertEqual(self.inbox(), [])

    def test_forged_job_env_is_not_a_job(self):
        far = '%.3f' % (time.time() + 600)
        os.environ.update(HW_JOB_ID='071-x', HW_JOB_END=far)
        with self.assertRaises(hw.NotSent): self.peek()                          # no status file
        self.status('071-x', 'queued')
        with self.assertRaises(hw.NotSent): self.peek()                          # the bridge has not started it
        self.status('071-x', 'done')
        with self.assertRaises(hw.NotSent): self.peek()                          # it is over
        self.status('071-x', 'running'); os.environ['HW_JOB_END'] = '%.3f' % (time.time() - 1)
        with self.assertRaises(hw.NotSent): self.peek()                          # its end has passed
        os.environ.update(HW_JOB_ID='../071-x', HW_JOB_END=far)
        with self.assertRaises(hw.NotSent): self.peek()                          # not an id
        self.assertEqual(self.inbox(), [])

    def test_running_job_reaches_the_mailbox(self):
        self.status('071-x', 'running'); os.environ.update(HW_JOB_ID='071-x', HW_JOB_END='%.3f' % (time.time() + 600))
        with self.assertRaises(hw.Unknown): self.peek()                          # sent (nobody answers in this dir)
        self.assertEqual(len(self.inbox()), 1)

    def test_a_marker_in_the_real_dir_is_no_bypass(self):
        open(os.path.join(self.d, hw.MOCK_MARK), 'w').close()                    # bridge_token.txt is there: it is the real dir
        self.assertFalse(hw.mock_agent_dir())
        with self.assertRaises(hw.NotSent): self.peek()
        os.remove(os.path.join(self.d, 'bridge_token.txt'))                      # a made-up dir with the marker is a mock
        self.assertTrue(hw.mock_agent_dir())
        with self.assertRaises(hw.Unknown): self.peek()
        self.assertEqual(len(self.inbox()), 1)

    def cli(self, *args, **env):
        import subprocess
        e = {k: v for k, v in os.environ.items() if k not in ('HW_JOB_ID', 'HW_JOB_END')}; e.update(env)
        r = subprocess.run([sys.executable, str(ROOT / 'tools' / 'hw.py'), '--agent-dir', self.d] + list(args), capture_output=True, text=True, env=e)
        return r.returncode, json.loads(r.stdout)

    def test_cli_refuses_console_commands_but_not_status_ones(self):
        for args in (('peek', '0x11000'), ('poke', '0x11000', '00'), ('screenshot',), ('to_menu',), ('run', '--', 'tools/measure/hw_cmds_job.py', 'state')):
            rc, out = self.cli('--owner', 'A', '--token', 'x', *args)
            self.assertEqual((rc, out['sent']), (1, False), args); self.assertIn('outside a bridge job', out['error'], args)
        self.assertEqual(self.inbox(), [])
        for args in (('assumptions',), ('lease', 'status'), ('inflight',), ('log', '3')):
            rc, out = self.cli(*args); self.assertEqual(rc, 0, (args, out))
        rc, out = self.cli('--dry-run', '--assume', 'game:b30', 'pause'); self.assertEqual(rc, 0, out)      # the simulator touches no console

    def test_cli_refuses_state_and_health_outside_a_job(self):
        """they send mailbox commands (peek / ping), so they are job-only: refused up front, never a fake 'agent-busy'"""
        for args in (('state',), ('health',)):
            rc, out = self.cli(*args)
            self.assertEqual((rc, out['sent']), (1, False), args); self.assertIn('outside a bridge job', out['error'], args)
            self.assertNotIn('agent-busy', json.dumps(out), args)
        self.assertEqual(self.inbox(), [])
        self.assertNotIn('state', hw.OUTSIDE_OK); self.assertNotIn('health', hw.OUTSIDE_OK)

    def test_cli_state_and_health_are_not_refused_inside_a_running_job(self):
        self.status('071-x', 'running'); env = dict(HW_JOB_ID='071-x', HW_JOB_END='%.3f' % (time.time() + 600))
        for args in (('state',), ('health',)):
            rc, out = self.cli(*args, **env)
            self.assertNotIn('outside a bridge job', json.dumps(out), args)

    def test_cli_passes_the_gate_inside_a_running_job(self):
        self.status('071-x', 'running')
        rc, out = self.cli('--owner', 'A', '--token', 'x', 'peek', '0x11000', HW_JOB_ID='071-x', HW_JOB_END='%.3f' % (time.time() + 600))
        self.assertNotIn('outside a bridge job', json.dumps(out))                # (it goes on to the lease check and fails there: no lease in this dir)


class JobEnd(unittest.TestCase):
    def test_step_deadline_never_passes_the_soft_end(self):
        now = time.time()
        with mock.patch.object(hw, 'JOB', True), mock.patch.object(hw, 'JOB_SOFT', now + 50), mock.patch.object(hw, 'DEADLINE', now + 10):
            hw._step_deadline(600, 'to_game'); self.assertAlmostEqual(hw.DEADLINE, now + 50, delta=0.01)

    def test_hard_end_holds_whatever_a_script_did_to_deadline(self):
        """S6: probe_job / scope_zoom_job set hw.DEADLINE = None for their restores; a command that cannot finish by HW_JOB_END is still not sent"""
        d = tempfile.mkdtemp(); os.makedirs(os.path.join(d, 'inbox')); open(os.path.join(d, hw.MOCK_MARK), 'w').close()
        with mock.patch.object(hw, 'AG', d), mock.patch.object(hw, 'DEADLINE', None), mock.patch.object(hw, 'JOB_END', time.time() + 3), \
                mock.patch.object(hw, 'need', lambda *a: None):
            with self.assertRaises(hw.NotSent) as c: hw.agent('peek', 10, addr='0x2f8ca0', len=4)
            self.assertIn('ticket budget', str(c.exception))
            self.assertEqual(os.listdir(os.path.join(d, 'inbox')), [])        # nothing written to the mailbox
            with mock.patch.object(hw, 'JOB_END', time.time() - 1):
                with self.assertRaises(hw.HwError): hw.keep()

    def test_job_env_sets_hard_and_soft_ends(self):
        """the real import path: a job's hw.py reads HW_JOB_END / HW_JOB_SOFT and starts with DEADLINE at the soft end"""
        import subprocess
        env = dict(os.environ, HW_JOB_END='2000000000.5', HW_JOB_SOFT='1999999940.5')
        out = subprocess.run([sys.executable, '-c', 'import hw; print(hw.JOB_END, hw.JOB_SOFT, hw.DEADLINE)'], cwd=str(ROOT / 'tools'), env=env,
                             capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual([float(x) for x in out], [2000000000.5, 1999999940.5, 1999999940.5])

    def test_measure_scripts_clamp_their_deadline_extension(self):
        for f in ('probe_job.py', 'scope_zoom_job.py', 'visual_check_job.py'):
            src = (ROOT / 'tools' / 'measure' / f).read_text(encoding='utf-8')
            self.assertNotIn('hw.DEADLINE = deadline + 900\n', src, f)
            self.assertIn('hw.DEADLINE = min(deadline + 900, hw.JOB_SOFT or 1e18)', src, f)


class Config(unittest.TestCase):
    """M1 / S4: docs/console_budget.tsv as the bridge reads it"""
    def cfg(self, text):
        p = os.path.join(tempfile.mkdtemp(), 'console_budget.tsv')
        with open(p, 'w') as f: f.write(text)
        return p

    def test_banned_default_refused(self):
        with self.assertRaises(hw.NotSent) as c: hw.budget_config(self.cfg('default\tt215p\n'))
        self.assertIn('banned', str(c.exception))
        hk = {'script': 'tools/measure/hw_cmds_job.py', 'args': ['ensure_build', 't215p']}
        with self.assertRaises(hw.NotSent): hw.budget_gate('hk-x', hk, log_path=os.devnull, cfg_path=self.cfg('default\tt215p\n'))

    def test_bad_line_is_a_refusal_naming_it(self):
        for bad in ('waiver\tabc\t10\n', 'waiver\t6\tten\n', 'waiver\t6\t-5\n', 'defualt\ttdflt\n'):
            with self.assertRaises(hw.NotSent, msg=bad) as c: hw.budget_config(self.cfg('# ok\ndefault\ttdflt\n' + bad))
            self.assertIn('line 3', str(c.exception))

    def test_the_committed_file(self):
        """the REAL docs/console_budget.tsv: it parses, its default is not banned, and (where builds/ exists, i.e. the PC) the build is there"""
        w, default = hw.budget_config(str(ROOT / 'docs' / 'console_budget.tsv'))
        self.assertTrue(default); self.assertNotIn(default, hw.BANNED_DEFAULTS)
        # #73: builds/ is gitignored, so a fresh worktree has none, or only what the gate just built (not the default build):
        # the .xbe check needs the file itself, which only the PC mirror holds
        xbe = ROOT / 'builds' / (default + '.xbe')
        if not xbe.is_file(): self.skipTest('builds/%s.xbe is not in this checkout (gitignored; the PC mirror has it): the .xbe check runs there' % default)


class Batched(unittest.TestCase):
    """batched_u32s: data-dependent sizes take a few peek_many rounds, not a peek per read"""
    def test_rounds(self):
        mem = {0x1000: [3], 0x2000: [10, 20, 30], 0x3000: [7, 8]}
        syms = {'n': 0x1000, 'tab': 0x2000, 'pair': 0x3000}
        calls = []
        def peek_many(reqs, span=1024, batch=False):
            calls.append(sorted(reqs)); self.assertTrue(batch)
            return {a: struct.pack('<%dI' % (n // 4), *mem[a][:n // 4]) for a, n in reqs}
        def resolve(s):
            if s not in syms: raise hw.HwError('symbol %s not in builds' % s)
            return syms[s], s
        def decode(rd):
            n = rd('n', 1)[0]; t = rd('tab', n); p = rd('pair', 2)
            try: rd('missing', 4); m = 'there'
            except hw.HwError: m = 'absent'
            if n and len(t) != n: raise IndexError
            return (n, list(t), list(p), m)
        with mock.patch.object(hw, '_peek_many', peek_many), mock.patch.object(hw, '_resolve', resolve):
            self.assertEqual(hw.batched_u32s(decode), (3, [10, 20, 30], [7, 8], 'absent'))
        self.assertEqual(len(calls), 2)                       # round 1: n + pair, round 2: tab (sized by n)

    def test_peek_error_propagates(self):
        def boom(reqs, span=1024, batch=False): raise hw.NoReply('peek_many: no reply')
        with mock.patch.object(hw, '_peek_many', boom), mock.patch.object(hw, '_resolve', lambda s: (0x1000, s)):
            with self.assertRaises(hw.NoReply): hw.batched_u32s(lambda rd: rd('x', 1))


if __name__ == '__main__':
    unittest.main()
