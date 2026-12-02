"""#71 (D-proc-88): the console time budget per ticket (tools/hw.py budget_*, tools/hw_bridge.py run_one) and the batched reads of
tools/hw.py batched_u32s. A fake hw_log.jsonl and agent folder in a temp dir; no console, no agent."""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hw
import hw_bridge
import test_deploy_safety as tds                     # (its fake console and agent wiring, for the #111 release test; module alias: its tests are not collected here)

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

    def test_status_is_charged_at_finish_and_the_request_stays_beside_the_log(self):
        """#253: the status's used_s was the figure BEFORE the job (0.0 for a first one). At finish it is the ticket's total, the start figure is kept, and the
        request json is copied to jobs/<job>.request.json (jobs/old is cleaned) without scan taking the copy for a new job"""
        s = self.run_job('071-a', 0.6); b = s['budget']
        self.assertEqual(b['used_before_s'], 0.0); self.assertGreaterEqual(b['job_s'], 0.5); self.assertEqual(b['used_s'], round(hw.budget_used(71), 1))
        self.assertGreaterEqual(b['used_s'], 0.5)
        req = self.ag / 'jobs' / '071-a.request.json'
        self.assertEqual(hw_bridge.read(req), {'owner': 'pm', 'script': NAP, 'args': ['0.6']})
        self.b.scan(); self.assertFalse((self.ag / 'jobs' / '071-a.request.status.json').exists())
        s2 = self.run_job('071-b', 0.1); self.assertGreaterEqual(s2['budget']['used_s'], s2['budget']['used_before_s'] + 0.1)
        self.assertGreaterEqual(s2['budget']['used_before_s'], 0.5)                       # the second job starts from what the first one was charged

    def test_empty_string_argument_is_refused(self):
        """#253: an empty argument is refused with the position, the script never runs"""
        s = self.submit('071-e', NAP, ['', '1'])
        self.assertEqual(s['state'], 'failed'); self.assertIn('empty-string argument (position 0)', s['error'])
        self.assertFalse((self.ag / 'jobs' / '071-e.log').exists())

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


class BridgeCleanLease(unittest.TestCase):
    """D-proc-97 (#145): the bridge's own release. A job that ends holding the lease (it failed, it was killed, it forgot) is released by the bridge through
    the real `hw.py release_job` into the same clean hand-back: the console (the real hw.Sim behind MiniAgent) is on the ui map with one player, the pads
    off; a console that cannot be cleaned sets status['clean_failed'] (the PM hook's field) whatever rc says. The job is a real process, the bridge is real."""
    LEAK = '/'.join(('tools', 'measure', 'leak.py'))

    def setUp(self):
        self.t = Path(tempfile.mkdtemp()); self.ag = self.t / 'agent'; self.mod = self.t / 'mod'
        for d in ('jobs', 'inbox', 'done'): (self.ag / d).mkdir(parents=True)
        (self.mod / 'tools' / 'measure').mkdir(parents=True); (self.mod / 'docs').mkdir()
        for f in ('hw.py', 'deploy_safety.py', 'pngio.py'): shutil.copy(ROOT / 'tools' / f, self.mod / 'tools' / f)
        (self.ag / 'bridge_token.txt').write_text('tok')
        from datetime import datetime
        (self.ag / hw.OPEN_FILE).write_text('# written %s\n71\n' % datetime.now().astimezone().isoformat(timespec='seconds'))
        (self.mod / 'tools' / 'measure' / 'leak.py').write_text(
            'import os, sys\nsys.path.insert(0, %r)\nimport hw\nhw.acquire("pm", "leak", ttl=600)\nprint("job: lease taken, exiting without a release", flush=True)\nsys.exit(int(sys.argv[1]))\n'
            % str(self.mod / 'tools'))
        self.p = [mock.patch.object(hw, 'AG', str(self.ag)), mock.patch.object(hw, 'BUDGET_FILE', str(self.mod / 'docs' / 'console_budget.tsv')),
                  mock.patch.object(hw, 'TS', 0.02), mock.patch.object(hw, 'MAILBOX_S', 3.0),
                  mock.patch.dict(os.environ, {'HW_TIME_SCALE': '0.02', 'HW_MAILBOX_S': '3', 'HW_SYMS': 'telem_vp=0x3F1000'})]   # (HW_SYMS: the Sim's symbol, for the release_job child)
        for p in self.p: p.start()
        self.b = hw_bridge.Bridge(self.ag, self.mod)
        self.agent = MiniAgent(str(self.ag)); self.addCleanup(setattr, self.agent, 'stop', True)

    def tearDown(self):
        self.b.close()
        for p in self.p: p.stop()

    def run_job(self, job, rc):
        hw_bridge.write(self.ag / 'jobs' / (job + '.json'), {'owner': 'pm', 'script': self.LEAK, 'args': [str(rc)]})
        self.b.scan(); self.b.run_one()
        return hw_bridge.read(self.ag / 'jobs' / (job + '.status.json'))

    def test_a_failed_job_that_kept_the_lease_is_released_clean_by_the_bridge(self):
        s = self.run_job('071-a', 1)
        self.assertEqual((s['state'], s['rc']), ('failed', 1)); self.assertNotIn('clean_failed', s, s)
        self.assertTrue(hw.lease_status()['free'])                                                 # the bridge released it
        self.assertEqual((self.agent.sim.screen, self.agent.sim.map, self.agent.sim.players), ('title', 'ui', 1))   # D-proc-102: every release cold reboots, so the console ends on the title
        self.assertNotIn('load_map', self.agent.seen); self.assertIn('release_job', (self.ag / 'jobs' / '071-a.log').read_text())

    def test_a_clean_console_costs_the_bridge_only_the_lease_check(self):
        self.agent.sim.screen = 'menu'; self.agent.sim.map = 'ui'; self.agent.sim.unspawn()
        s = self.run_job('071-b', 0)
        self.assertNotIn('clean_failed', s); self.assertTrue(hw.lease_status()['free']); self.assertNotIn('load_map', self.agent.seen)

    def test_a_console_that_cannot_be_cleaned_sets_clean_failed_even_at_rc_0(self):
        self.agent.sim.quit_refused = self.agent.sim.relaunch_refused = True                       # D-proc-102: the cold reboot does not work
        s = self.run_job('071-c', 0)
        self.assertEqual((s['state'], s['rc']), ('done', 0)); self.assertIn('CLEAN_FAILED', s['clean_failed'])
        self.assertTrue(hw.lease_status()['free']); self.assertIn('CLEAN_FAILED', (self.ag / 'jobs' / '071-c.log').read_text())
        self.assertTrue(any(l.get('CLEAN_FAILED') for l in (json.loads(x) for x in (self.ag / 'bridge.log').read_text().splitlines())))

    def stale(self, holder, state='failed'):
        """a lease taken the way hw_cmds_job takes it, inside job `holder` (status running), whose job then ended with `state` and never released"""
        hw_bridge.write(self.ag / 'jobs' / (holder + '.status.json'), {'id': holder, 'state': 'running'})
        with mock.patch.dict(os.environ, dict(HW_JOB_ID=holder, HW_JOB_END='%.3f' % (time.time() + 600))):
            hw._JOBOK.clear(); hw.acquire('pm', 'hwcmds', ttl=600)
        hw._JOBOK.clear(); hw_bridge.write(self.ag / 'jobs' / (holder + '.status.json'), {'id': holder, 'state': state})

    def test_a_finished_jobs_lease_of_another_ticket_is_released_before_the_next_job_runs(self):
        """268-a2: failed in 7 s on the lease 274-a left. The bridge releases it (the holder's own clean hand-back) and the job then runs"""
        self.stale('070-z'); self.assertFalse(hw.lease_status()['free'])
        s = self.run_job('071-d', 0)
        self.assertEqual((s['state'], s['rc']), ('done', 0), s); self.assertNotIn('clean_failed', s)
        log = (self.ag / 'jobs' / '071-d.log').read_text()
        self.assertIn('lease of the finished job 070-z', log); self.assertIn('job: lease taken', log); self.assertTrue(hw.lease_status()['free'])
        self.assertTrue(any(l.get('stale_job') == '070-z' for l in (json.loads(x) for x in (self.ag / 'bridge.log').read_text().splitlines())))
        self.assertEqual((self.agent.sim.screen, self.agent.sim.map), ('title', 'ui'))      # the holder's hand-back rebooted the console clean
        self.assertTrue((self.ag / 'hw_settle.json').exists())                                  # (case 2) the next job's first telemetry command waits for a live reply

    def test_a_running_holder_or_a_lease_outside_any_job_is_left_alone(self):
        self.stale('070-z', 'running')
        s = self.run_job('071-e', 0)                                                           # as before: the job's own acquire is refused
        self.assertEqual(s['state'], 'failed'); self.assertNotIn('lease of the finished job', (self.ag / 'jobs' / '071-e.log').read_text())
        self.assertEqual(hw.lease_status()['job'], '070-z')

    def test_a_stale_lease_is_not_released_while_a_command_is_unanswered_and_the_job_does_not_start(self):
        self.stale('070-z')
        with mock.patch.object(hw_bridge, 'STALE_WAIT_S', 0.2), mock.patch.object(hw, 'queue', lambda: ['sent: 032102_deploy_net_x (pm)']):
            s = self.run_job('071-f', 0)
        self.assertEqual(s['state'], 'failed'); self.assertIn('console commands still unanswered: sent: 032102_deploy_net_x', s['error'])
        self.assertNotIn('job: lease taken', (self.ag / 'jobs' / '071-f.log').read_text()); self.assertEqual(hw.lease_status()['job'], '070-z')    # untouched


class BridgeCleanLeaseBudget(unittest.TestCase):
    """#225 round 3 (B2 / B3): the bridge's release window must pay for the cold reboot. relaunch() refuses up front (_room) when its command + wait
    (125 s at production scale) does not fit before the job deadline; the bridge gave release_job CLEAN_S - 10 = 80 s, so every release was refused."""
    LEAK, setUp, tearDown, run_job = BridgeCleanLease.LEAK, BridgeCleanLease.setUp, BridgeCleanLease.tearDown, BridgeCleanLease.run_job

    def test_the_bridge_window_fits_every_relaunch_of_a_release_at_production_scale(self):
        with mock.patch.object(hw, 'TS', 1.0), mock.patch.object(hw, 'MAILBOX_S', 5.0):
            self.assertEqual(round(hw.relaunch_s()), 125)                                              # 30 s command + 5 s mailbox + RELAUNCH_S 90
            soft = hw_bridge.CLEAN_S - 10.0                                                            # HW_JOB_SOFT of the bridge's release_job
            self.assertGreaterEqual(soft, hw.release_room())
            pk = hw.cmd_s(2); first = 5 * pk                                                           # where reboot 1 starts: after the preamble peeks
            per = hw.relaunch_s() + 15 + (hw.DRAWN_WAIT_S + 3) + hw.DRAWN_RECHECK_S + 2 * pk                               # one whole reboot at its worst
            for i in range(hw.RELEASE_REBOOTS):                                                        # the real _room check relaunch() makes, at the worst start of each
                with mock.patch.object(hw, 'DEADLINE', time.time() + soft - (first + i * per)):
                    hw._room(hw.cmd_s(30) + hw.RELAUNCH_S * hw.TS, 'relaunch (reboot %d of the release)' % (i + 1))
            with mock.patch.object(hw, 'DEADLINE', time.time() + 90.0 - 10.0):                         # the old CLEAN_S 90: the reboot is refused
                with self.assertRaises(hw.NotSent): hw._room(hw.cmd_s(30) + hw.RELAUNCH_S * hw.TS, 'relaunch')

    def test_the_via_menu_step_deadline_fits_menu_room_at_production_scale(self):
        """#225 round 5: to_game's job-mode step (to_game_step_s, the value the real to_game asks _step_deadline for) must cover menu_room, c40 from a menu (594 s) and
        from a level (about 650 s); the 300 s + 20 mailbox trips it had before the relaunch allowance (400 s) did not"""
        with mock.patch.object(hw, 'TS', 1.0), mock.patch.object(hw, 'MAILBOX_S', 5.0):
            pl = hw.menu_plan('c40', 0); step = hw.to_game_step_s(300, 'menu')
            self.assertGreaterEqual(step, hw.menu_room(pl)); self.assertGreaterEqual(step, hw.menu_room(pl, True))
            self.assertGreater(hw.menu_room(pl, True), 600)
            self.assertEqual(step - 300 - 20 * 5.0, hw.MENU_RELAUNCHES * hw.relaunch_s() + hw.menu_gate_allow())              # (the allowance)
            self.assertLess(300 + 20 * 5.0, hw.menu_room(pl))                                          # without it: refused
            self.assertEqual(hw.to_game_step_s(150, 'load_map'), 150 + 20 * 5.0)                       # other routes unchanged

    def test_a_release_that_cannot_fit_its_reboot_is_deferred_and_the_bridge_reboots(self):
        """#225 round 5: the job's own hw.release starts at the soft end (1 s left): relaunch() would be refused, so the release keeps the lease (`deferred`) and
        the bridge's release_job, in its own CLEAN_S window, reboots the console and frees it. Real bridge, real child processes, real Sim"""
        job_py = self.mod / 'tools' / 'measure' / 'relsoft_job.py'                                 # (a throwaway of this test's temp mod, not a repo file)
        job_py.write_text(
            'import sys, time\nsys.path.insert(0, %r)\nimport hw\nhw.acquire("pm", "soft", ttl=600)\nhw.DEADLINE = time.time() + 1.0\nprint("release:", hw.release(), flush=True)\n' % str(self.mod / 'tools'))
        os.environ['HW_SYMS'] += ',gov_gpu_busy_last=0x3FC000,gov_gi_seq=0x3FC004'
        with mock.patch.object(hw_bridge, 'CLEAN_S', hw.release_room() + 10.0):
            hw_bridge.write(self.ag / 'jobs' / '071-e.json', {'owner': 'pm', 'script': job_py.relative_to(self.mod).as_posix(), 'args': []})
            self.b.scan(); self.b.run_one(); s = hw_bridge.read(self.ag / 'jobs' / '071-e.status.json')
        log = (self.ag / 'jobs' / '071-e.log').read_text()
        self.assertIn("'deferred'", log); self.assertIn('release_job', log); self.assertNotIn('clean_failed', s, s)
        self.assertEqual(self.agent.sim.relaunches, 1); self.assertEqual((self.agent.sim.screen, self.agent.sim.map), ('title', 'ui')); self.assertTrue(hw.lease_status()['free'])   # (rebooted: the title)

    def test_menu_room_counts_the_three_relaunches_a_pass_can_make(self):
        with mock.patch.object(hw, 'TS', 1.0), mock.patch.object(hw, 'MAILBOX_S', 5.0):
            pl = hw.menu_plan('b30', 0); base = hw.menu_room(pl)
            self.assertEqual(hw.MENU_RELAUNCHES, 3)                                                    # _unsplit_menu + the release reboot + its black-screen retry
            self.assertGreater(base, 3 * hw.relaunch_s())
            with mock.patch.object(hw, 'MENU_RELAUNCHES', 1): self.assertAlmostEqual(base - hw.menu_room(pl), 2 * hw.relaunch_s())

    def test_a_release_that_needs_both_relaunches_is_not_refused_in_a_bridge_sized_window(self):
        """the real bridge, the real `hw.py release_job` child, the real Sim: the first busy read is stale (drawn), the screen then black, so the release relaunches
        twice (reboot + #157 retry). CLEAN_S is the production relation (release_room + the 10 s soft margin) at this test's scale: neither relaunch is refused"""
        os.environ['HW_SYMS'] += ',gov_gpu_busy_last=0x3FC000,gov_gi_seq=0x3FC004'                # (the release_job child needs the drawn check's symbols; setUp's patch.dict restores the env)
        self.agent.sim.stale_first = True; self.agent.sim.screen = 'menu'; self.agent.sim.map = 'ui'; self.agent.sim.unspawn()
        self.agent.sim.proj = str(self.t)                                                          # (#253: the low reading is screenshotted before it counts as black: the Sim writes the shot where hw.get reads it)
        with mock.patch.object(hw_bridge, 'CLEAN_S', hw.release_room() + 10.0):
            s = self.run_job('071-d', 0)
        log = (self.ag / 'jobs' / '071-d.log').read_text()
        self.assertNotIn('clean_failed', s, s); self.assertNotIn('not sent', log); self.assertNotIn('RELAUNCH_FAILED', log)
        self.assertEqual(self.agent.sim.relaunches, 2); self.assertTrue(hw.lease_status()['free'])


class MiniAgent:
    """the PC agent's side of the mailbox for the CLI tests: status.json and one answer per inbox command, the console being the real hw.Sim.
    `seen` lists the commands that reached the mailbox, in order."""
    def __init__(self, ag):
        self.ag, self.seen, self.stop = ag, [], False
        self.sim = hw.Sim('game', 'b30')
        for f in (self.publish, self.answer): threading.Thread(target=f, daemon=True).start()
        end = time.time() + 5
        while not os.path.exists(os.path.join(ag, 'status.json')) and time.time() < end: time.sleep(0.01)

    def publish(self):
        st = os.path.join(self.ag, 'status.json')
        while not self.stop:
            with open(st + '.tmp', 'w') as f: json.dump(dict(self.sim.status(), busy={'cmd': None}), f)
            os.replace(st + '.tmp', st); time.sleep(0.02)

    def answer(self):
        while not self.stop:
            for n in sorted(os.listdir(os.path.join(self.ag, 'inbox'))):
                if not n.endswith('.json'): continue
                with open(os.path.join(self.ag, 'inbox', n)) as f: c = json.load(f)
                self.seen.append(c['cmd']); os.replace(os.path.join(self.ag, 'inbox', n), os.path.join(self.ag, 'done', c['id'] + '.cmd.json'))
                r = self.sim.cmd(c); r['id'] = c['id']
                with open(os.path.join(self.ag, 'done', c['id'] + '.result.json'), 'w') as f: json.dump(r, f)
            time.sleep(0.01)


class JobDir(unittest.TestCase):
    """a dir that looks like the real agent dir (bridge_token.txt) with the bridge's jobs/<id>.status.json files, and the real hw.py CLI against it;
    nothing is stubbed but the lease check after the gate (need) and the clock limits"""
    def setUp(self):
        self.d = tempfile.mkdtemp()
        for sub in ('inbox', 'done', 'jobs'): os.makedirs(os.path.join(self.d, sub))
        with open(os.path.join(self.d, 'bridge_token.txt'), 'w') as f: f.write('tok')
        hw._JOBOK.clear()
        self.p = [mock.patch.object(hw, 'AG', self.d), mock.patch.object(hw, 'need', lambda *a: None), mock.patch.object(hw, 'DEADLINE', None),
                  mock.patch.object(hw, 'MAILBOX_S', 0.3), mock.patch.object(hw, 'TS', 0.01), mock.patch.object(hw, 'READ_JSON_S', 0.3),
                  mock.patch.dict(os.environ, clear=False)]
        for p in self.p: p.start()
        for k in ('HW_JOB_ID', 'HW_JOB_END'): os.environ.pop(k, None)

    def tearDown(self):
        for p in self.p: p.stop()

    def inbox(self): return os.listdir(os.path.join(self.d, 'inbox'))

    def status(self, job, state):
        with open(os.path.join(self.d, 'jobs', job + '.status.json'), 'w') as f: json.dump({'id': job, 'state': state}, f)

    def cli(self, *args, **env):
        import subprocess
        e = {k: v for k, v in os.environ.items() if k not in ('HW_JOB_ID', 'HW_JOB_END')}; e.update(env)
        r = subprocess.run([sys.executable, str(ROOT / 'tools' / 'hw.py'), '--agent-dir', self.d] + list(args), capture_output=True, text=True, env=e)
        return r.returncode, json.loads(r.stdout)


class OutsideJob(JobDir):
    """#110 S2: console commands only inside a bridge job. Real paths: the real hw.agent mailbox write and the real hw.py CLI against a dir that
    looks like the real agent dir (bridge_token.txt); nothing is stubbed but the lease check after the gate (need) and the clock limits"""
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
        """#111 (the #110 round-1 nit): not only 'no refusal text': the command is answered and its mailbox files were written"""
        self.status('071-x', 'running'); env = dict(HW_JOB_ID='071-x', HW_JOB_END='%.3f' % (time.time() + 600), HW_MAILBOX_S='2', HW_TIME_SCALE='0.02')
        with mock.patch.object(hw, 'AG', self.d), mock.patch.object(hw, 'DEADLINE', None): tok = hw.acquire('A', 't')['token']
        self.agent = MiniAgent(self.d); self.addCleanup(setattr, self.agent, 'stop', True)
        for args, cmd in ((('state',), 'peek'), (('health',), 'ping')):
            n = len(self.agent.seen)
            rc, out = self.cli('--owner', 'A', '--token', tok, *args, **env)
            self.assertEqual((rc, out['ok']), (0, True), (args, out)); self.assertNotIn('outside a bridge job', json.dumps(out), args)
            self.assertIn(cmd, self.agent.seen[n:], args)                          # the mailbox file was written (and the agent answered it)
        self.assertEqual(self.inbox(), [])                                         # (all answered)

    def test_cli_passes_the_gate_inside_a_running_job(self):
        self.status('071-x', 'running')
        rc, out = self.cli('--owner', 'A', '--token', 'x', 'peek', '0x11000', HW_JOB_ID='071-x', HW_JOB_END='%.3f' % (time.time() + 600))
        self.assertNotIn('outside a bridge job', json.dumps(out))                # (it goes on to the lease check and fails there: no lease in this dir)


class ReleaseStale(JobDir):
    """#111 item 2: `hw.py release_stale`, the bridge job that frees a stale lease of the SAME ticket without its token. The real CLI against the
    agent-dir shape above; the lease is taken the real way (hw.acquire inside a running job), only the holder's job then ends"""
    def env(self, job):
        self.status(job, 'running'); return dict(HW_JOB_ID=job, HW_JOB_END='%.3f' % (time.time() + 600))

    def take(self, job, owner='pm'):
        """hw.acquire as a job's own hw_cmds_job does it (records the job and its ticket); the job then ends without releasing (a killed job, a `keep`)"""
        with mock.patch.dict(os.environ, self.env(job)):
            hw._JOBOK.clear(); r = hw.acquire(owner, 'hwcmds', ttl=600)
        hw._JOBOK.clear(); return r

    def free(self): return hw.lease_status()['free']

    def test_the_same_ticket_releases_a_stale_lease(self):
        self.take('071-a'); self.assertEqual((hw.lease_status()['job'], hw.lease_status()['ticket']), ('071-a', 71))
        self.status('071-a', 'done')
        rc, out = self.cli('release_stale', **self.env('071-b'))
        self.assertEqual((rc, out['ok']), (0, True), out); self.assertTrue(out['result']['released'])
        self.assertEqual(out['result']['stale'], {'holder': 'pm', 'job': '071-a', 'ticket': 71, 'released_by_job': '071-b'})
        self.assertTrue(self.free()); self.assertEqual(hw.lease_status()['n'], 2)
        self.assertTrue(any(e['cmd'] == 'release_stale' for e in hw.log_tail()))      # logged
        rc, out = self.cli('release_stale', **self.env('071-c')); self.assertEqual(out['result']['released'], False)    # nothing to release now

    def test_another_tickets_lease_is_refused(self):
        self.take('071-a'); self.status('071-a', 'failed')
        rc, out = self.cli('release_stale', **self.env('072-a'))
        self.assertEqual((rc, out['sent']), (1, False)); self.assertIn('belongs to ticket #71, this job is #72', out['error'])
        s = hw.lease_status(); self.assertEqual((s['free'], s['owner'], s['n']), (False, 'pm', 1))      # untouched

    def test_a_lease_that_is_not_provably_stale_or_not_the_tickets_is_refused(self):
        self.take('071-a')
        rc, out = self.cli('release_stale', **self.env('071-b'))                              # its job still runs
        self.assertIn('still runs', out['error']); self.assertFalse(self.free())
        rc, out = self.cli('release_stale', **self.env('071-a'))                              # the holder job itself
        self.assertIn('use release', out['error']); self.assertFalse(self.free())
        rc, out = self.cli('release_stale', **self.env('hk-r'))                               # an hk job has no ticket
        self.assertIn('ticket number', out['error']); self.assertFalse(self.free())
        rc, out = self.cli('release_stale'); self.assertIn('outside a bridge job', out['error']); self.assertFalse(self.free())
        os.environ.pop('HW_JOB_ID', None); self.status('071-a', 'done')
        rc, out = self.cli('release_stale', HW_JOB_ID='071-z', HW_JOB_END='%.3f' % (time.time() + 600))     # forged job env: no running status file
        self.assertIn('outside a bridge job', out['error']); self.assertFalse(self.free())

    def test_a_lease_taken_outside_a_job_records_no_ticket_and_is_refused(self):
        hw._JOBOK.clear(); hw.acquire('pm', 'by hand', ttl=600)                               # (no job env: the CLI's lease acquire, a person's)
        self.assertIsNone(hw.lease_status()['ticket'])
        rc, out = self.cli('release_stale', **self.env('071-b'))
        self.assertEqual((rc, out['sent']), (1, False)); self.assertIn('records no ticket', out['error']); self.assertFalse(self.free())

    def test_an_expired_stale_lease_is_released_too(self):
        self.take('071-a'); self.status('071-a', 'done'); hw._change(lambda c, now: dict(c, expires=now - 5))
        self.assertTrue(hw.lease_status()['expired'])
        rc, out = self.cli('release_stale', **self.env('071-b'))
        self.assertEqual((rc, out['ok']), (0, True), out); self.assertTrue(self.free())


class ReleaseOrphan(JobDir):
    """#275 case 3: `hw.py release_orphan HOLDER`, the bridge's release of the lease a FINISHED job of any ticket left behind (268-a2 failed in 7 s on the lease of
    274-a, whose release_job had found a deploy still in flight). The real CLI against the agent-dir shape above."""
    env, take, free = ReleaseStale.env, ReleaseStale.take, ReleaseStale.free

    def test_another_tickets_finished_job_is_released(self):
        self.take('274-a'); self.status('274-a', 'failed')
        rc, out = self.cli('release_orphan', '274-a', **self.env('268-a'))
        self.assertEqual((rc, out['ok']), (0, True), out); self.assertTrue(out['result']['released'])
        self.assertEqual(out['result']['orphan'], {'holder': 'pm', 'job': '274-a', 'ticket': 274, 'released_by_job': '268-a'})
        self.assertTrue(self.free()); self.assertTrue(any(e['cmd'] == 'release_orphan' for e in hw.log_tail()))

    def test_an_expired_lease_is_released_too(self):
        self.take('274-a'); self.status('274-a', 'failed'); hw._change(lambda c, now: dict(c, expires=now - 5))
        rc, out = self.cli('release_orphan', '274-a', **self.env('268-a')); self.assertEqual((rc, out['ok']), (0, True), out); self.assertTrue(self.free())

    def test_nothing_is_released_that_may_still_be_in_use(self):
        self.take('274-a')
        for why, args, env, want in (('holder job still running', ('274-a',), self.env('268-a'), 'still runs'),
                                     ('another job than the holder', ('274-b',), self.env('268-a'), 'records job 274-a, not 274-b'),
                                     ('naming itself', ('268-a',), self.env('268-a'), 'not another job'),
                                     ('not in a job', ('274-a',), {}, 'outside a bridge job'), ('a bad id', ('../x',), self.env('268-a'), 'not another job')):
            self.status('268-a', 'running')
            if why != 'holder job still running': self.status('274-a', 'failed')
            else: self.status('274-a', 'running')
            rc, out = self.cli('release_orphan', *args, **env)
            self.assertEqual((rc, out['ok'], why), (1, False, why), out); self.assertIn(want, out['error']); self.assertFalse(self.free(), why)
        self.status('274-a', 'failed')
        with open(os.path.join(self.d, 'inbox', 'x.json'), 'w') as f: f.write('{}')               # a console command still queued: not while anything touches the console
        rc, out = self.cli('release_orphan', '274-a', **self.env('268-a'))
        self.assertEqual((rc, out['sent']), (1, False)); self.assertIn('still has work queued', out['error']); self.assertFalse(self.free())

    def test_a_lease_taken_outside_a_job_is_never_matched(self):
        hw._JOBOK.clear(); hw.acquire('pm', 'by hand', ttl=600); self.status('274-a', 'failed')
        rc, out = self.cli('release_orphan', '274-a', **self.env('268-a'))
        self.assertEqual((rc, out['ok']), (1, False)); self.assertIn('records job None', out['error']); self.assertFalse(self.free())


class RefFetchUrl(unittest.TestCase):
    """#275 case 5: the ref fetch names the public https URL (one constant), never the `origin` remote (an ssh alias only WSL resolves; the bridge restarted with
    Windows git on its PATH and every ref job was refused). The private refs/jobs/<job> target and the branch-name check stay. No other bridge or hw.py path
    fetches: deploy_safety only asks the local origin/main ref (merge-base), which needs no network."""
    def test_fetch_argv_uses_the_https_url_and_the_private_ref(self):
        self.assertEqual(hw_bridge.REF_URL, 'https://github.com/dust08-create/HaloCeHD.git')
        b = hw_bridge.Bridge.__new__(hw_bridge.Bridge); calls = []
        b.git = lambda *a: (calls.append(a), mock.Mock(returncode=1, stderr='stop', stdout=''))[1]
        with self.assertRaises(ValueError): b.make_worktree('071-x', 'task/ref-a')
        self.assertEqual(calls, [('fetch', '--no-tags', hw_bridge.REF_URL, '+refs/heads/task/ref-a:refs/jobs/071-x')])
        self.assertNotIn('origin', calls[0])
        for bad in ('HEAD', 'a..b', '-x', 'refs/tags/v1 ', 'x.lock'): self.assertRaises(ValueError, hw_bridge.check_ref, bad)

    def test_no_other_tool_fetches_from_the_origin_remote(self):
        import re
        for f in ('hw_bridge.py', 'hw.py', 'deploy_safety.py'):
            src = (ROOT / 'tools' / f).read_text(encoding='utf8')
            self.assertIsNone(re.search(r"""['"](fetch|pull|ls-remote)['"],.*['"]origin['"]""", src), f)


class BridgeRef(unittest.TestCase):
    """#111 item 1: a job's "ref" (a branch on origin) runs the job from a scratch worktree. Real git: a bare origin, a mirror cloned from it (the
    bridge's mod), a branch with a script the mirror does not have; the real bridge runs the job"""
    def git(self, cwd, *a):
        r = subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t'] + list(a), cwd=str(cwd), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, (a, r.stderr)); return r.stdout.strip()

    def setUp(self):
        self.t = Path(tempfile.mkdtemp()); self.ag = self.t / 'agent'; self.mod = self.t / 'mod'; origin = self.t / 'origin.git'; seed = self.t / 'seed'
        (self.ag / 'jobs').mkdir(parents=True); (self.ag / 'bridge_token.txt').write_text('tok')
        self.git(self.t, 'init', '-q', '--bare', '-b', 'main', str(origin)); self.git(self.t, 'init', '-q', '-b', 'main', str(seed))
        (seed / 'tools' / 'measure').mkdir(parents=True); (seed / 'docs').mkdir()
        (seed / 'tools' / 'measure' / 'nap.py').write_text('print("nap")\n'); (seed / 'docs' / 'x.txt').write_text('main\n')
        self.git(seed, 'add', '-A'); self.git(seed, 'commit', '-q', '-m', 'main'); self.git(seed, 'remote', 'add', 'origin', str(origin)); self.git(seed, 'push', '-q', 'origin', 'main')
        self.git(seed, 'checkout', '-q', '-b', 'task/ref-a')
        (seed / 'tools' / 'measure' / 'refonly.py').write_text(
            'import os, sys\nprint("REFONLY", os.getcwd(), os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), os.environ.get("HW_DATA_DIR"), flush=True)\n'
            'sys.exit(int(sys.argv[1]) if len(sys.argv) > 1 else 0)\n')
        self.git(seed, 'add', '-A'); self.git(seed, 'commit', '-q', '-m', 'branch'); self.git(seed, 'push', '-q', 'origin', 'task/ref-a')
        self.sha = self.git(seed, 'rev-parse', 'HEAD'); self.git(seed, 'tag', 'v1'); self.git(seed, 'push', '-q', 'origin', 'v1')
        self.git(self.t, 'clone', '-q', str(origin), str(self.mod)); self.git(self.mod, 'branch', 'only-here')       # (the mirror: on main, has no task/ref-a yet)
        (self.ag / hw.OPEN_FILE).write_text('# written %s\n71\n' % __import__('datetime').datetime.now().astimezone().isoformat(timespec='seconds'))
        self.p = [mock.patch.object(hw, 'AG', str(self.ag)), mock.patch.object(hw, 'BUDGET_FILE', str(self.mod / 'docs' / 'console_budget.tsv')),
                  mock.patch.object(hw_bridge, 'REF_URL', str(origin))] + self.extra_patches()      # (#275: the real URL is https; the test's origin is a local bare repo)
        for p in self.p: p.start()
        self.b = hw_bridge.Bridge(self.ag, self.mod)

    def extra_patches(self): return []

    def tearDown(self):
        self.b.close()
        for p in self.p: p.stop()

    def mirror(self):
        """everything that makes the PC mirror what it is: HEAD, the branch list, git's view of the files, and the bytes of every file in the tree"""
        import hashlib
        h = hashlib.sha256()
        for root, dirs, files in os.walk(self.mod):
            dirs[:] = sorted(d for d in dirs if d != '.git')
            for n in sorted(files): h.update(os.path.join(root, n).encode()); h.update((Path(root) / n).read_bytes())
        return (self.git(self.mod, 'rev-parse', 'HEAD'), self.git(self.mod, 'symbolic-ref', 'HEAD'), self.git(self.mod, 'status', '--porcelain'),
                self.git(self.mod, 'for-each-ref'), h.hexdigest())          # (every ref: branches, origin/*, tags, and anything else)

    def run_job(self, job, script, ref, *args):
        data = {'owner': 'pm', 'script': script, 'args': list(args)}
        if ref is not None: data['ref'] = ref
        hw_bridge.write(self.ag / 'jobs' / (job + '.json'), data)
        self.b.scan(); self.b.run_one()
        return hw_bridge.read(self.ag / 'jobs' / (job + '.status.json'))

    def log(self, job): return (self.ag / 'jobs' / (job + '.log')).read_text()

    def worktrees(self): return [l for l in self.git(self.mod, 'worktree', 'list').splitlines() if l]

    REFONLY = '/'.join(('tools', 'measure', 'refonly.py'))

    def test_a_branch_script_runs_from_a_worktree_and_the_mirror_does_not_change(self):
        before = self.mirror(); self.assertFalse((self.mod / self.REFONLY).exists())
        s = self.run_job('071-ref', self.REFONLY, 'task/ref-a')
        self.assertEqual((s['state'], s['rc']), ('done', 0), s)
        line = [l for l in self.log('071-ref').splitlines() if l.startswith('REFONLY')][0].split()
        wt = self.ag / 'wt' / '071-ref'
        self.assertEqual((line[1], line[2], line[3]), (str(wt), str(wt), str(self.mod)))       # cwd and code root = the worktree, data = the mirror
        self.assertEqual(s['budget']['ticket'], 71)                                          # charged to the job's own ticket
        self.assertEqual([e['cmd'] for e in self.jobs_logged()][-2:], ['start', 'end'])
        self.assertFalse(wt.exists()); self.assertEqual(len(self.worktrees()), 1)               # removed after the job, git forgot it too
        self.assertEqual(self.mirror(), before)                                                # HEAD, status, branches, every file: as they were
        self.assertFalse((self.mod / self.REFONLY).exists())

    def jobs_logged(self):
        with open(self.ag / 'hw_log.jsonl') as f: return [json.loads(l) for l in f if '"kind": "job"' in l]

    def test_a_failing_branch_job_and_a_stale_worktree_are_cleaned_up(self):
        s = self.run_job('071-bad', self.REFONLY, 'task/ref-a', '3')
        self.assertEqual((s['state'], s['rc']), ('failed', 3)); self.assertFalse((self.ag / 'wt' / '071-bad').exists()); self.assertEqual(len(self.worktrees()), 1)
        self.git(self.mod, 'worktree', 'add', '--detach', str(self.ag / 'wt' / '071-left'), 'origin/main')       # a dead bridge's leftover
        self.assertEqual(len(self.worktrees()), 2)
        hw_bridge.Bridge(self.ag, self.mod)
        self.assertFalse((self.ag / 'wt' / '071-left').exists()); self.assertEqual(len(self.worktrees()), 1)

    def test_only_an_existing_origin_branch_is_accepted(self):
        before = self.mirror()
        for n, (ref, why) in enumerate((('v1', 'no such branch on origin'), (self.sha, 'no such branch on origin'), ('no-such-branch', 'no such branch on origin'),
                                        ('only-here', 'no such branch on origin'), ('main^{commit}', 'must be the name of a branch'), ('../x', 'must be the name of a branch'),
                                        ('-x', 'must be the name of a branch'), ('task/ref-a/', 'must be the name of a branch'), ('', 'must be the name of a branch'),
                                        ('HEAD', 'must be the name of a branch'))):
            s = self.run_job('071-r%d' % n, self.REFONLY, ref)
            self.assertEqual(s['state'], 'failed', ref); self.assertIn(why, s['error'], ref)
            self.assertFalse((self.ag / 'jobs' / ('071-r%d.log' % n)).exists(), ref + ': the script ran')
            self.assertFalse((self.ag / 'wt' / ('071-r%d' % n)).exists())
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(self.mirror(), before)                                                 # not even a ref is left
        self.assertEqual(self.run_job('071-ok', self.REFONLY, 'task/ref-a')['state'], 'done')
        self.assertEqual(self.mirror(), before)

    def test_ref_is_refused_over_http(self):
        """no owner decision lets an agent run branch code on the PC: only the PM's job file may carry a ref"""
        with self.assertRaisesRegex(ValueError, 'file-front-door only'):
            self.b.submit({'owner': 'w1', 'script': self.REFONLY, 'args': [], 'ticket': 71, 'ref': 'task/ref-a'})
        self.assertEqual(list((self.ag / 'jobs').glob('071-*')), [])                            # nothing queued
        self.assertEqual(self.b.submit({'owner': 'w1', 'script': '/'.join(('tools', 'measure', 'nap.py')), 'args': [], 'ticket': 71})['state'], 'queued')

    def test_start_up_deletes_leftover_job_refs(self):
        self.git(self.mod, 'update-ref', 'refs/jobs/071-old', 'origin/main'); self.git(self.mod, 'update-ref', 'refs/jobs/072-old', 'origin/main')
        hw_bridge.Bridge(self.ag, self.mod)
        self.assertEqual(self.git(self.mod, 'for-each-ref', 'refs/jobs'), '')

    def test_prune_at_start_forgets_a_worktree_whose_directory_is_gone(self):
        wt = self.ag / 'wt' / '071-gone'; self.git(self.mod, 'worktree', 'add', '--detach', str(wt), 'origin/main')
        shutil.rmtree(wt); self.assertEqual(len(self.worktrees()), 2)                           # (the dir deleted by hand: git still lists it)
        hw_bridge.Bridge(self.ag, self.mod); self.assertEqual(len(self.worktrees()), 1)

    def test_the_branch_script_must_exist_and_be_allowlisted_there(self):
        s = self.run_job('071-m', '/'.join(('tools', 'measure', 'nothere.py')), 'task/ref-a')
        self.assertEqual((s['state'], s['budget']), ('failed', 'refused')); self.assertIn('script not allowed', s['error']); self.assertEqual(len(self.worktrees()), 1)
        s = self.run_job('071-e', '/'.join(('tools', 'evil.py')), 'task/ref-a'); self.assertIn('script not allowed', s['error'])
        self.assertFalse((self.ag / 'wt' / '071-m').exists())

    def test_a_ref_job_still_pays_the_ticket_gate_first(self):
        s = self.run_job('073-ref', self.REFONLY, 'task/ref-a')                                 # #73 is not an open issue
        self.assertEqual((s['state'], s['budget']), ('failed', 'refused')); self.assertIn('not in the open-issue list', s['error'])
        self.assertFalse((self.ag / 'wt' / '073-ref').exists())

    def test_a_job_without_ref_runs_from_the_mirror_as_before(self):
        s = self.run_job('071-plain', '/'.join(('tools', 'measure', 'nap.py')), None)
        self.assertEqual(s['state'], 'done'); self.assertFalse((self.ag / 'wt').exists() and list((self.ag / 'wt').iterdir()))


class WholeFileRelease(unittest.TestCase):
    """#111 item 4 (the #86 review's should-item 2): after a whole-file download the console's read handle is closed AGAIN, so a late duplicate 'G' of a
    full chunk (a retransmit that arrives after the download ended) cannot leave tl_gh open on the file. The real xbox_agent over UDP against the
    test_deploy_safety fake console (telem.c's one 'G' handle); only the late duplicate is injected, right after the real download returns."""
    setUpClass = classmethod(lambda cls: tds.Wire.setUpClass.__func__(cls))
    setUp, tearDown, console, build, put, assert_name_free = (tds.Wire.setUp, tds.Wire.tearDown, tds.Wire.console, tds.Wire.build, tds.Wire.put,
                                                              tds.Wire.assert_name_free)

    def late_duplicate(self, at):
        """the real download_or_release, then a duplicate of its read at offset `at` (a full chunk) reaches the console: tl_gh opens again"""
        real = self.ag.download_or_release
        def download(name, local, limit):
            r = real(name, local, limit); self.assertIsNone(self.fake.gh); self.ag.console_get1(name, at)
            self.assertEqual(self.fake.gh, name, 'the duplicate did not reopen the handle: the test proves nothing'); return r
        return mock.patch.object(self.ag, 'download_or_release', download)

    def test_console_identity_closes_the_handle_after_the_whole_file_read(self):
        self.put('x.bin', 6000, size_unknown=True)                                          # size unknown: the whole file is read back
        with self.late_duplicate(1024): crc, tag, why = self.ag.console_identity('x.bin')
        self.assertEqual(why, 'not any known build (crc 0x%08x)' % crc)
        self.assertIsNone(self.fake.gh, 'console ops %s' % self.fake.ops[-4:]); self.assertEqual(self.fake.ops[-1], 'G x.bin %d' % self.ag.RELEASE_OFF)
        self.assert_name_free('x.bin')

    def test_verify_upload_closes_the_handle_after_the_whole_file_read(self):
        self.console(tds.xbe('t300c'))
        with self.late_duplicate(2048): up = self.ag.upload(os.path.join(self.builds, 't100a.xbe'), 'dev.xbe')       # dev.xbe is read back whole
        self.assertIn('whole file crc', up['verified'])
        self.assertIsNone(self.fake.gh, 'console ops %s' % self.fake.ops[-4:]); self.assertEqual(self.fake.ops[-1], 'G dev.xbe %d' % self.ag.RELEASE_OFF)
        self.assert_name_free('dev.xbe')


class BridgeRefWsl(BridgeRef):
    """#123: the PC has no git.exe, only wsl.exe. Every BridgeRef case again with no git on PATH: the bridge must run all its git calls through
    `wsl.exe -d <distro> -- git ...`. wsl.exe here is a shim that logs its arguments and execs git (the real one is the same program in the distro)"""
    def extra_patches(self):
        shim = self.t / 'wsl.exe'; self.wsl_log = self.t / 'wsl_calls.log'
        shim.write_text('#!/bin/bash\necho "$@" >> %s\n[ "$1 $2 $3 $4" = "-d %s --exec git" ] || exit 97\nshift 3\nexec "$@"\n' % (self.wsl_log, hw_bridge.WSL_DISTRO)); shim.chmod(0o755)
        return [mock.patch('shutil.which', lambda n, *a, **k: str(shim) if n == 'wsl.exe' else None)]

    def test_every_git_call_went_through_wsl(self):
        s = self.run_job('071-w', self.REFONLY, 'task/ref-a'); self.assertEqual(s['state'], 'done', s)
        calls = self.wsl_log.read_text().splitlines()
        for verb in ('fetch', 'worktree add', 'worktree remove', 'worktree prune', 'update-ref -d refs/jobs/071-w', 'for-each-ref'):
            self.assertTrue(any(verb in c for c in calls), (verb, calls))
        self.assertTrue(all(c.startswith('-d %s --exec git -C ' % hw_bridge.WSL_DISTRO) and 'safe.directory' not in c for c in calls), calls)
        self.assertFalse((self.ag / 'wt' / '071-w').exists())

    def test_a_worktree_path_with_a_space_and_a_semicolon_reaches_git_literally(self):
        """`wsl.exe -- cmd` runs the command through the shell ($HOME expands, `;` splits); --exec passes every argument as it is"""
        self.b.git('update-ref', 'refs/jobs/x', 'origin/main')
        odd = self.t / 'a b;c $HOME'
        r = self.b.git('worktree', 'add', '--detach', str(odd), 'refs/jobs/x'); self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((odd / 'docs' / 'x.txt').exists()); self.assertFalse((self.t / 'a b').exists())
        self.b.drop_worktree(odd); self.assertFalse(odd.exists())

    def test_the_wsl_translate_noise_is_not_in_the_refusal_text(self):
        r = subprocess.CompletedProcess([], 128, '', "wsl: Failed to translate 'E:\\New folder\\folder\\bin'\nfatal: couldn't find remote ref refs/heads/nope\n")
        self.assertEqual(hw_bridge.git_err(r), "fatal: couldn't find remote ref refs/heads/nope")

    def test_no_git_and_no_wsl_refuses_the_ref_job_with_the_reason(self):
        with mock.patch('shutil.which', lambda *a, **k: None):
            s = self.run_job('071-n', self.REFONLY, 'task/ref-a')
        self.assertEqual((s['state'], s['budget']), ('failed', 'refused')); self.assertIn('no git and no wsl.exe', s['error'])

    def test_path_conversion_and_a_windows_worktree_path_reaches_git_as_a_mnt_path(self):
        self.assertEqual(hw_bridge.to_wsl('C:\\Users\\w\\Halo720Project\\agent\\wt\\123-smoke'), '/mnt/c/Users/w/Halo720Project/agent/wt/123-smoke')
        self.assertEqual(hw_bridge.to_wsl('D:/x'), '/mnt/d/x')
        for p in ('task/111-job-tooling', '/tmp/x', 'refs/jobs/123-smoke', '--detach', 'rel\\path'): self.assertEqual(hw_bridge.to_wsl(p), p)
        self.assertEqual(hw_bridge.from_wsl('/mnt/c/Users/w/x'), 'C:\\Users\\w\\x'); self.assertEqual(hw_bridge.from_wsl('/mnt/c'), 'C:\\')
        self.assertEqual(hw_bridge.from_wsl(hw_bridge.to_wsl('E:\\a b\\c')), 'E:\\a b\\c'); self.assertEqual(hw_bridge.from_wsl('/tmp/x'), '/tmp/x')
        self.b.git('rev-parse', 'C:\\no\\such\\path')                                          # (git fails; the shim logged what it was handed)
        self.assertIn('/mnt/c/no/such/path', self.wsl_log.read_text())
        self.assertEqual(hw.job_ticket('123-smoke'), 123)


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


# ---- #278-4: the gate runs this module as parallel jobs (HOST_SHARDS in gate/crates/gate/src/main.rs) (it was 113 s alone, the slowest gate row). H720_SHARD=K/N keeps the K-th of N
# balanced parts of its tests; without it every test runs. Weights: seconds measured alone (a test not listed counts 1, so a new test lands somewhere).
SLOW = {
    'test_hold_reason_goes_to_status_and_log_then_refuses_at_the_cap': 15, 'test_cap_kills_the_tree_and_holds_the_queue_until_inflight_clears': 12,
    'test_start_up_holds_on_a_left_over_queue': 6, 'test_a_finished_jobs_lease_of_another_ticket_is_released_before_the_next_job_runs': 6,
    'test_a_release_that_needs_both_relaunches_is_not_refused_in_a_bridge_sized_window': 6,
    'test_a_stale_lease_is_not_released_while_a_command_is_unanswered_and_the_job_does_not_start': 5,
    'test_a_release_that_cannot_fit_its_reboot_is_deferred_and_the_bridge_reboots': 5, 'test_a_console_that_cannot_be_cleaned_sets_clean_failed_even_at_rc_0': 4,
    'test_a_clean_console_costs_the_bridge_only_the_lease_check': 4, 'test_a_failed_job_that_kept_the_lease_is_released_clean_by_the_bridge': 4,
    'test_an_expired_lease_is_released_too': 4, 'test_another_tickets_finished_job_is_released': 4, 'test_cli_refuses_console_commands_but_not_status_ones': 4,
    'test_nothing_is_released_that_may_still_be_in_use': 4, 'test_a_running_holder_or_a_lease_outside_any_job_is_left_alone': 3,
    'test_the_via_menu_step_deadline_fits_menu_room_at_production_scale': 3, 'test_the_bridge_window_fits_every_relaunch_of_a_release_at_production_scale': 3,
    'test_menu_room_counts_the_three_relaunches_a_pass_can_make': 3, 'test_stuck_kill_is_reported_and_the_queue_goes_on': 2,
    'test_failed_tree_kill_falls_back_to_the_job_process': 2,
}


def _flat(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite): yield from _flat(t)
        else: yield t


def shard_tests(tests, k, n):
    """the k-th of n parts (0 <= k < n): longest first into the lightest part (ties by id), so the parts are about equal and every test is in exactly one"""
    load, parts = [0] * n, [[] for _ in range(n)]
    for t in sorted(tests, key=lambda t: (-SLOW.get(t._testMethodName, 1), t.id())):
        i = load.index(min(load)); parts[i].append(t); load[i] += SLOW.get(t._testMethodName, 1)
    return parts[k]


def load_tests(loader, tests, pattern):
    spec = os.environ.get('H720_SHARD')
    if not spec: return tests
    k, _, n = spec.partition('/')
    if not (k.isdigit() and n.isdigit() and int(k) < int(n)): raise ValueError('H720_SHARD=%r: want K/N with 0 <= K < N' % spec)
    return unittest.TestSuite(shard_tests(list(_flat(tests)), int(k), int(n)))


if __name__ == '__main__':
    unittest.main()
