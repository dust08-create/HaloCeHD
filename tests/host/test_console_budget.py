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
        with open(self.cfg, 'w') as f: f.write('# c\ndefault\tt215p\n')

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
        ok = {'script': 'tools/measure/hw_cmds_job.py', 'args': ['ensure_build', 't215p', ';;', 'health']}
        self.assertEqual(hw.job_ticket('hk-restore', ok, 't215p'), 'hk')
        for args in (['ensure_build', 't006a'], ['poke', 'g_gov_en', '00'], ['ensure_build', 't215p', ';;', 'scene-load', 'battle1'], []):
            with self.assertRaises(hw.NotSent, msg=args): hw.job_ticket('hk-x', dict(ok, args=args), 't215p')
        with self.assertRaises(hw.NotSent): hw.job_ticket('hk-x', dict(ok, script=NAP), 't215p')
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
        hk = {'script': 'tools/measure/hw_cmds_job.py', 'args': ['ensure_build', 't215p']}
        self.assertEqual(hw.budget_gate('hk-r2', hk, now=1000, log_path=self.log, cfg_path=self.cfg)['ticket'], 'hk')


class BridgeBudget(unittest.TestCase):
    """the bridge refuses, caps and charges file-front-door jobs (a temp mod with a sleeping measure script)"""
    def setUp(self):
        self.t = Path(tempfile.mkdtemp()); self.ag = self.t / 'agent'; self.mod = self.t / 'mod'
        (self.ag / 'jobs').mkdir(parents=True); (self.mod / 'tools' / 'measure').mkdir(parents=True); (self.mod / 'docs').mkdir()
        (self.ag / 'bridge_token.txt').write_text('tok')
        (self.mod / 'tools' / 'measure' / 'nap.py').write_text('import sys, time\nprint("nap", flush=True)\ntime.sleep(float(sys.argv[1]))\n')
        self.p = [mock.patch.object(hw, 'AG', str(self.ag)), mock.patch.object(hw, 'BUDGET_FILE', str(self.mod / 'docs' / 'console_budget.tsv'))]
        for p in self.p: p.start()
        self.b = hw_bridge.Bridge(self.ag, self.mod)

    def tearDown(self):
        self.b.close()
        for p in self.p: p.stop()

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

    def test_http_job_must_name_a_ticket(self):
        with self.assertRaises(ValueError): self.b.submit({'owner': 'w1', 'script': NAP, 'args': ['0']})
        s = self.b.submit({'owner': 'w1', 'script': NAP, 'args': ['0'], 'ticket': 71})
        self.assertTrue(s['id'].startswith('071-')); self.assertEqual(hw.job_ticket(s['id']), 71)


class JobEnd(unittest.TestCase):
    def test_step_deadline_never_passes_the_job_end(self):
        now = time.time()
        with mock.patch.object(hw, 'JOB', True), mock.patch.object(hw, 'JOB_END', now + 50), mock.patch.object(hw, 'DEADLINE', now + 10):
            hw._step_deadline(600, 'to_game'); self.assertAlmostEqual(hw.DEADLINE, now + 50, delta=0.01)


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
