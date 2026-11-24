"""The pre-push hook refuses direct pushes to main and v1 and lets other branches through."""
import pathlib
import subprocess
import unittest

HOOK = pathlib.Path(__file__).resolve().parents[2] / 'tools/hooks/pre-push'
SHA = 'a' * 40


def run(remote_ref):
    line = f'refs/heads/work {SHA} {remote_ref} {SHA}\n'
    return subprocess.run(['sh', str(HOOK), 'origin', 'url'], input=line, text=True, capture_output=True)


class PushHook(unittest.TestCase):
    def test_refuses_main(self):
        r = run('refs/heads/main')
        self.assertEqual(r.returncode, 1)
        self.assertIn('pull request', r.stderr)

    def test_refuses_v1(self):
        self.assertEqual(run('refs/heads/v1').returncode, 1)

    def test_allows_work_branch(self):
        self.assertEqual(run('refs/heads/some-ticket').returncode, 0)

    def test_allows_branch_named_like_main(self):
        self.assertEqual(run('refs/heads/main-fix').returncode, 0)

    def test_hook_is_executable(self):
        self.assertTrue(HOOK.stat().st_mode & 0o100)


if __name__ == '__main__':
    unittest.main()
