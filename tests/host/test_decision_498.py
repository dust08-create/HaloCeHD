"""#498: tools/decision.py prints the issue and comment lines of one decision, exact ID match, from a gh JSON fixture (no network).
The tool runs for real as a process on the fixture file."""
import json, os, subprocess, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, '..', '..', 'tools', 'decision.py')
sys.path.insert(0, os.path.dirname(TOOL))
import decision as D

ISSUES = [
    {'number': 1, 'title': 'one', 'url': 'u1', 'body': 'plain\nOwner: D-arch-160 grow the cave → now — done.\nmore', 'comments': [
        {'url': 'c1', 'body': 'see D-arch-1600 (different)'}, {'url': 'c2', 'body': 'again D-arch-160, and (D-arch-160).'}]},
    {'number': 2, 'title': 'two', 'url': 'u2', 'body': 'D-arch-16 and D-arch-160-b only', 'comments': None},
]


class Decision(unittest.TestCase):
    def test_exact_id_over_bodies_and_comments(self):
        got = D.find(ISSUES, 'D-arch-160')
        self.assertEqual(len(got), 2, got)
        self.assertIn('#1 one (body u1): Owner: D-arch-160 grow the cave → now — done.', got[0])
        self.assertIn('comment c2', got[1])
        self.assertEqual(len(D.find(ISSUES, 'D-arch-16')), 1)
        self.assertEqual(D.find(ISSUES, 'D-arch-9'), [])

    def test_the_tool_prints_the_lines_and_exits_by_result(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'issues.json')
            with open(p, 'w', encoding='utf-8') as f:
                json.dump(ISSUES, f)
            env = dict(os.environ, PYTHONIOENCODING='cp1252')   # the Windows console: stdout must still not raise
            r = subprocess.run([sys.executable, TOOL, 'D-arch-160', '--json', p], capture_output=True, text=True, encoding='utf-8', env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('→', r.stdout)
            self.assertEqual(len(r.stdout.strip().splitlines()), 2, r.stdout)
            r = subprocess.run([sys.executable, TOOL, 'D-arch-7', '--json', p], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            r = subprocess.run([sys.executable, TOOL, 'D-arch-7', '--json'], capture_output=True, text=True)
            self.assertEqual((r.returncode, 'Traceback' in r.stderr), (2, False), r.stderr)


if __name__ == '__main__':
    unittest.main()
