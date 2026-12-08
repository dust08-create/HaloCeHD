"""#532 (#487 S7): the agent publishes its command list; a ref job whose code calls a command the live agent lacks is refused by the real Bridge.run_one
with rc 2 and 0 console seconds (no start line, no lease); a missing commands.json allows; hw gives a one-line error for a wrong agent dir.
Real xbox_agent.publish_commands, real Bridge.run_one (only the git worktree creation is replaced by a prepared directory)."""
import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
with mock.patch.dict(os.environ, {'HW_AGENT_DIR': tempfile.mkdtemp(prefix='t532_'), 'HW_AGENT_PORT': '0', 'HW_AGENT_TELEM': tempfile.mkdtemp(prefix='t532t_')}):
    import xbox_agent as A
import hw, hw_bridge

JOB = "print('ran')\n"


class FailFast(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name); self.agent = root / 'agent'; self.mod = root / 'mod'; self.ref = root / 'refwt'
        for d in (self.mod / 'tools', self.ref / 'tools' / 'measure', self.agent / 'jobs'): d.mkdir(parents=True)
        (self.agent / 'bridge_token.txt').write_text('tok', encoding='utf-8')
        (self.agent / 'open_tickets.txt').write_text('# written %s\n532\n' % time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime()), encoding='utf-8')
        self.cfg = root / 'console_budget.tsv'; self.cfg.write_text('default\tt261mrpta\n', encoding='utf-8')
        (self.mod / 'tools' / 'hw.py').write_text("agent('ping', 10)\n", encoding='utf-8')
        (self.ref / 'tools' / 'hw.py').write_text("agent('ping', 10)\nr = agent('brand_new', 5)\n", encoding='utf-8')
        (self.ref / 'tools' / 'measure' / 'fake_job.py').write_text(JOB, encoding='utf-8')
        old = (hw.AG, hw.BUDGET_FILE, hw.LEASE, dict(hw._JOBOK))
        def restore():
            hw.AG, hw.BUDGET_FILE, hw.LEASE = old[:3]; hw._JOBOK.clear(); hw._JOBOK.update(old[3])
        self.addCleanup(restore)
        hw.AG = str(self.agent); hw.BUDGET_FILE = str(self.cfg); hw.LEASE = None; hw._JOBOK.clear()
        self.b = hw_bridge.Bridge(self.agent, mod=self.mod)

    def queue_ref_job(self, job):
        data = dict(owner='tester', script='/'.join(('tools', 'measure', 'fake_job' + '.py')), args=[], ref='task/532-x')
        (self.b.old / (job + '.json')).write_text(json.dumps(data), encoding='utf-8')
        hw_bridge.write(self.b.status_path(job), self.b.queued(job, 'tester'))

    def run_ref(self, job):
        self.queue_ref_job(job)
        with mock.patch.object(self.b, 'make_worktree', return_value=self.ref), mock.patch.object(self.b, 'drop_worktree'):
            self.b.run_one()
        return hw_bridge.read(self.b.status_path(job))

    def test_agent_publishes_its_real_command_table(self):
        out = Path(self.tmp.name) / 'commands.json'
        self.assertTrue(A.publish_commands(str(out)))
        d = json.loads(out.read_text(encoding='utf-8'))
        self.assertEqual(d['commands'], sorted(A.COMMANDS)); self.assertIn('ping', d['commands']); self.assertEqual(d['agent'], A.VERSION)
        self.assertFalse(Path(str(out) + '.tmp').exists())

    def test_job_calling_a_missing_command_is_refused_with_rc_2_and_no_start(self):
        A.publish_commands(str(self.agent / 'commands.json'))        # the real agent's list: it has no 'brand_new'
        st = self.run_ref('532-lack')
        self.assertEqual((st['state'], st['rc'], st['budget']), ('failed', 2, 'refused'), st)
        self.assertIn('brand_new', st['error']); self.assertNotIn('ping', st['error']); self.assertIsNone(st.get('started'))
        self.assertFalse((self.agent / 'hw_lease.json').exists())

    def test_job_whose_commands_all_exist_runs(self):
        (self.ref / 'tools' / 'hw.py').write_text("agent('ping', 10)\n", encoding='utf-8')
        A.publish_commands(str(self.agent / 'commands.json'))
        st = self.run_ref('532-ok')
        self.assertEqual((st['state'], st['rc']), ('done', 0), st)

    def test_missing_commands_json_means_unknown_and_allows(self):
        st = self.run_ref('532-old')
        self.assertEqual((st['state'], st['rc']), ('done', 0), st)

    def test_command_the_mirror_already_calls_is_not_this_branchs_fault(self):
        (self.agent / 'commands.json').write_text(json.dumps({'commands': ['ping']}), encoding='utf-8')
        (self.mod / 'tools' / 'hw.py').write_text("agent('ping', 10)\nagent('brand_new', 5)\n", encoding='utf-8')
        st = self.run_ref('532-stale')
        self.assertEqual(st['state'], 'done', st)

    def test_comment_and_docstring_mentions_are_not_calls_577(self):
        (self.ref / 'tools' / 'hw.py').write_text('"""use agent(\'doc_only\', 5) here"""\n# agent(\'comment_only\', 5)\nagent(\'ping\', 10)\nx = "agent(\'str_only\'"\n', encoding='utf-8')
        A.publish_commands(str(self.agent / 'commands.json'))
        st = self.run_ref('532-text')
        self.assertEqual((st['state'], st['rc']), ('done', 0), st)

    def test_attribute_call_is_counted_and_refused_577(self):
        (self.ref / 'tools' / 'hw.py').write_text("import hw\nhw.agent('attr_new', 5)\n", encoding='utf-8')
        A.publish_commands(str(self.agent / 'commands.json'))
        st = self.run_ref('532-attr')
        self.assertEqual((st['state'], st['rc'], st['budget']), ('failed', 2, 'refused'), st)
        self.assertIn('attr_new', st['error'])

    def test_scan_paths_ast_and_regex_fallback_577(self):
        good = self.ref / 'good.py'; good.write_text("# agent('c1', 1)\nagent('c2', 1)\nagent(cmd, 1)\n", encoding='utf-8')
        bad = self.ref / 'bad.py'; bad.write_text("def (:\n# agent('c3', 1)\n'''agent('c4', 1)'''\nagent('c5', 1)\n", encoding='utf-8')
        paths = {}
        self.assertEqual(hw_bridge.agent_calls(good, bad, paths=paths), {'c2', 'c5'})
        self.assertEqual(paths, {str(good): 'ast', str(bad): 'regex'})

    def test_ternary_command_names_both_arms_and_is_refused_577(self):
        (self.ref / 'tools' / 'hw.py').write_text("agent('ping', 10)\nagent('tern_a' if code else ('tern_b' if x else 'ping'), 5)\n", encoding='utf-8')
        A.publish_commands(str(self.agent / 'commands.json'))
        st = self.run_ref('532-tern')
        self.assertEqual((st['state'], st['rc'], st['budget']), ('failed', 2, 'refused'), st)
        self.assertIn('tern_a', st['error']); self.assertIn('tern_b', st['error'])

    def test_scan_cache_rescans_a_changed_file_577(self):
        f = self.ref / 'c.py'; f.write_text("agent('one', 1)\n", encoding='utf-8')
        self.assertEqual(hw_bridge.agent_calls(f), {'one'})
        with mock.patch.object(hw_bridge, 'scan_agent_calls', wraps=hw_bridge.scan_agent_calls) as m:
            self.assertEqual(hw_bridge.agent_calls(f), {'one'}); self.assertEqual(m.call_count, 0)    # unchanged: cached
            f.write_text("agent('two', 1)\nagent('three', 1)\n", encoding='utf-8')
            self.assertEqual(hw_bridge.agent_calls(f), {'two', 'three'}); self.assertEqual(m.call_count, 1)

    def test_wrong_agent_dir_is_one_clear_line(self):
        hw.AG = str(Path(self.tmp.name) / 'nowhere' / 'agent')
        with self.assertRaises(hw.HwError) as c: hw.need()
        self.assertIn('HW_AGENT_DIR', str(c.exception)); self.assertIn('--agent-dir', str(c.exception)); self.assertNotIn('\n', str(c.exception))


if __name__ == '__main__':
    unittest.main()
