#!/usr/bin/env python3
"""#278 tooling nits, each through the real tool: hw.py / hw_bridge.py / hw_cmds_job.py import clean (6), --help takes no lease (7), a reused
bridge job id is answered (8), `hw.py log job=ID` slices one job out of hw_log.jsonl (2)."""
import datetime, glob, json, os, re, subprocess, sys, tempfile, unittest, warnings
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import hw
import hw_bridge

CMDS_JOB = str(ROOT / 'tools' / 'measure' / 'hw_cmds_job.py')


class CleanSource(unittest.TestCase):
    def test_hw_tools_compile_without_a_warning(self):
        """#278-6: 'D:\\good.xbe' had an invalid escape: every import printed a SyntaxWarning and `python -W error` could not parse hw.py"""
        files = sorted(glob.glob(str(ROOT / 'tools' / 'hw*.py')) + glob.glob(str(ROOT / 'tools' / 'measure' / 'hw_*.py')))
        self.assertIn(str(ROOT / 'tools' / 'hw.py'), files)
        for p in files:
            with warnings.catch_warnings():
                warnings.simplefilter('error')
                compile(Path(p).read_text(encoding='utf-8'), p, 'exec')

    def test_the_ensure_build_refusal_names_the_file_with_its_backslash(self):
        src = (ROOT / 'tools' / 'hw.py').read_text(encoding='utf-8')
        self.assertIn("D:\\\\good.xbe holds", src)


class CmdsJobArgs(unittest.TestCase):
    def run_job(self, *args):
        d = tempfile.mkdtemp()
        p = subprocess.run([sys.executable, CMDS_JOB, *args], capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, HW_AGENT_DIR=d, HW_OWNER='', HW_TOKEN='', HW_JOB=''))
        return p, os.listdir(d)

    def test_help_prints_usage_and_never_takes_the_lease(self):
        """#278-7: --help ran as a command AFTER the lease was taken (and released with a vpad skip). Now: usage, rc 0, the agent dir untouched"""
        for flag in ('--help', '-h'):
            p, left = self.run_job(flag)
            self.assertEqual(p.returncode, 0, p.stderr); self.assertIn('Commands are separated by', p.stdout)
            self.assertEqual(left, [], flag + ' touched the agent dir (a lease or a log)')

    def test_nothing_to_run_takes_no_lease(self):
        for args in ((), ('--crash-hunt',), (';;',)):
            p, left = self.run_job(*args)
            self.assertEqual(p.returncode, 2, (args, p.stdout, p.stderr)); self.assertEqual(left, [], args)


class DuplicateId(unittest.TestCase):
    """#278-8: the bridge keeps a reused job id's request in jobs/old, and now answers the submitter with a status file"""
    def setUp(self):
        self.t = Path(tempfile.mkdtemp()); self.ag = self.t / 'agent'; self.mod = self.t / 'mod'
        (self.ag / 'jobs').mkdir(parents=True); (self.mod / 'tools' / 'measure').mkdir(parents=True); (self.mod / 'docs').mkdir()
        (self.ag / 'bridge_token.txt').write_text('tok')
        (self.mod / 'tools' / 'measure' / 'nap.py').write_text('print("nap")\n')
        self.p = [mock.patch.object(hw, 'AG', str(self.ag)), mock.patch.object(hw, 'BUDGET_FILE', str(self.mod / 'docs' / 'console_budget.tsv'))]
        for p in self.p: p.start()
        self.b = hw_bridge.Bridge(self.ag, self.mod)

    def tearDown(self):
        self.b.close()
        for p in self.p: p.stop()

    def submit(self, job):
        hw_bridge.write(self.ag / 'jobs' / (job + '.json'), {'owner': 'pm', 'script': '/'.join(('tools', 'measure', 'nap.py')), 'args': []})
        self.b.scan()

    def test_a_reused_id_gets_a_failed_status_and_leaves_the_original_alone(self):
        self.submit('071-a')
        first = hw_bridge.read(self.ag / 'jobs' / '071-a.status.json')
        self.submit('071-a')
        self.assertFalse((self.ag / 'jobs' / '071-a.json').exists(), 'the duplicate request must be taken off the queue')
        answers = sorted((self.ag / 'jobs').glob('071-a.duplicate-*.status.json'))
        self.assertEqual(len(answers), 1, 'one refused status beside the job')
        s = hw_bridge.read(answers[0])
        self.assertEqual((s['state'], s['duplicate_of'], s['id'], s['rc']), ('failed', '071-a', answers[0].name[:-len('.status.json')], 2)); self.assertIn('duplicate id', s['error'])
        self.assertEqual(hw_bridge.read(self.ag / 'jobs' / '071-a.status.json'), first, 'the original job status is never overwritten')
        self.assertTrue(list((self.ag / 'jobs' / 'old').glob('071-a.duplicate-*.json')), 'the duplicate request is kept')
        log = [json.loads(l) for l in (self.ag / 'bridge.log').read_text().splitlines() if '"accepted": false' in l and 'duplicate' in l]
        self.assertEqual(len(log), 1); self.assertEqual(log[0]['status'], answers[0].name)
        self.b.scan(); self.b.run_one()                                                     # (the answer is no job: neither scan nor run_one takes it)
        self.assertEqual(len(list((self.ag / 'jobs').glob('071-a.duplicate-*.status.json'))), 1)


def write_log(path, entries):
    with open(path, 'w') as f:
        for e in entries: f.write((e if isinstance(e, str) else json.dumps(e)) + '\n')


def ent(ts, kind, cmd, **args):
    return {'t': datetime.datetime.fromtimestamp(ts - 6 * 3600).strftime('%Y-%m-%dT%H:%M:%S'), 'ts': ts, 'kind': kind, 'cmd': cmd, 'args': args, 'result': 'r%d' % ts}


class JobLog(unittest.TestCase):
    """#278-2: one job's lines of a big hw_log.jsonl, utc next to the local t, read in blocks"""
    def setUp(self):
        self.d = Path(tempfile.mkdtemp()); self.log = self.d / 'hw_log.jsonl'; T = 1796200000
        self.rows = ([ent(T + i, 'hw', 'noise', i=i) for i in range(50)] + [ent(T + 50, 'job', 'start', job='275-i', ticket=275)]
                     + [ent(T + 51 + i, 'send', 'peek', n=i) for i in range(5)] + [ent(T + 56, 'job', 'end', job='275-i', ticket=275)]
                     + [ent(T + 57, 'job', 'start', job='276-run', ticket=276)] + [ent(T + 58 + i, 'send', 'poke', n=i) for i in range(3)]
                     + [ent(T + 70 + i, 'hw', 'later', i=i) for i in range(20)])
        self.rows.insert(10, 'not json "job": "275-i"')                                     # (a broken line that names the id is skipped)
        write_log(self.log, self.rows); self.T = T

    def test_the_slice_runs_from_start_to_end_with_utc(self):
        for block in (16, 100, 1 << 20):                                                     # (blocks smaller than a line, and one that holds the file)
            r = hw.job_log('275-i', path=str(self.log), block=block)
            self.assertTrue(r['found'], block); self.assertEqual([e['cmd'] for e in r['lines']], ['start'] + ['peek'] * 5 + ['end'], block)
            self.assertEqual(r['lines'][0]['utc'], datetime.datetime.fromtimestamp(self.T + 50, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z'))
            self.assertNotEqual(r['lines'][0]['utc'][:19], r['lines'][0]['t'], 'utc and the local t differ')
            self.assertEqual((r['start_utc'], r['end_utc'] is not None, r['truncated']), (r['lines'][0]['utc'], True, False))

    def test_a_job_without_an_end_runs_to_the_end_of_the_file_and_a_limit_truncates(self):
        r = hw.job_log('276-run', path=str(self.log), block=64)
        self.assertEqual((r['lines'][0]['cmd'], len(r['lines']), r['end_utc']), ('start', 1 + 3 + 20, None))
        r = hw.job_log('276-run', limit=4, path=str(self.log)); self.assertEqual((len(r['lines']), r['truncated']), (4, True))
        self.assertEqual(hw.job_log('nope', path=str(self.log)), {'job': 'nope', 'found': False, 'lines': []})

    def test_the_cli_prints_it(self):
        p = subprocess.run([sys.executable, str(ROOT / 'tools' / 'hw.py'), '--agent-dir', str(self.d), 'log', 'job=275-i'], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = json.loads(p.stdout)['result']; self.assertEqual(out['job'], '275-i'); self.assertEqual(len(out['lines']), 7)


class Shards(unittest.TestCase):
    """#278-3 / 4: the gate runs test_console_budget and tests/test_hw.py as parallel shards (gate/crates/gate/src/main.rs names how many); the shards together are the
    whole module, each test once"""
    GATE = (ROOT / 'gate' / 'crates' / 'gate' / 'src' / 'main.rs').read_text(encoding='utf-8')

    def check(self, n, ids_of, everything):
        parts = [ids_of(k) for k in range(n)]
        flat = [i for p in parts for i in p]
        self.assertEqual(len(flat), len(set(flat)), 'a test is in two shards')
        self.assertEqual(sorted(flat), sorted(everything), 'a test is in no shard')
        self.assertTrue(all(parts), 'an empty shard is a wasted gate job')
        return parts

    def test_console_budget_shards_cover_the_module_once(self):
        n = int(re.search(r'\("test_console_budget",\s*(\d+)\)', self.GATE).group(1))
        sys.path.insert(0, str(ROOT / 'tests' / 'host'))
        import test_console_budget as m
        tests = list(m._flat(unittest.TestLoader().loadTestsFromModule(m)))
        self.assertGreater(len(tests), 80)
        self.check(n, lambda k: [t.id() for t in m.shard_tests(tests, k, n)], [t.id() for t in tests])
        os.environ['H720_SHARD'] = '1/%d' % n                                              # (and through load_tests, the way the gate's job reaches it)
        try: got = [t.id() for t in m._flat(unittest.TestLoader().loadTestsFromModule(m))]
        finally: del os.environ['H720_SHARD']
        self.assertEqual(got, [t.id() for t in m.shard_tests(tests, 1, n)])

    def test_hw_shards_cover_test_hw_once(self):
        n = int(re.search(r'HW_SHARDS: usize = (\d+)', self.GATE).group(1))
        sys.path.insert(0, str(ROOT / 'tests'))
        import test_hw as m
        tests = list(m._flat(unittest.TestLoader().loadTestsFromModule(m)))
        self.assertGreater(len(tests), 200)
        self.check(n, lambda k: [t.id() for t in m.shard(tests, k, n)], [t.id() for t in tests])


if __name__ == '__main__':
    unittest.main()
