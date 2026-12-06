"""The pre-push hook refuses direct pushes to main and v1 and lets other branches through."""
import os
import pathlib
import shutil
import subprocess
import unittest

HOOK = pathlib.Path(__file__).resolve().parents[2] / 'tools/hooks/pre-push'
SHA = 'a' * 40


def find_sh():
    """a POSIX shell: `sh` on PATH where there is one; on Windows Git for Windows' bash.exe (never System32's WSL launcher)"""
    if os.name != 'nt':
        return shutil.which('sh') or 'sh'
    cands = [os.environ.get('H720_BASH')]
    git = shutil.which('git')
    if git:
        root = os.path.dirname(os.path.dirname(os.path.realpath(git)))
        cands += [os.path.join(root, 'bin', 'bash.exe'), os.path.join(os.path.dirname(root), 'bin', 'bash.exe')]
    cands += [os.path.join(os.environ.get(v, ''), 'Git', 'bin', 'bash.exe') for v in ('ProgramFiles', 'ProgramW6432')]
    bad = os.path.normcase(os.path.join(os.environ.get('SystemRoot', 'C:/Windows'), 'System32'))   # System32/bash.exe is the WSL launcher
    for c in cands:
        if c and os.path.isfile(c) and not os.path.normcase(os.path.realpath(c)).startswith(bad + os.sep):
            return c
    raise unittest.SkipTest('no Git for Windows bash found (set H720_BASH)')


def run(remote_ref):
    line = f'refs/heads/work {SHA} {remote_ref} {SHA}\n'
    return subprocess.run([find_sh(), HOOK.as_posix(), 'origin', 'url'], input=line, text=True, capture_output=True)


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

    def test_refuses_delete_of_main(self):
        line = f'(delete) {"0" * 40} refs/heads/main {SHA}\n'
        r = subprocess.run([find_sh(), HOOK.as_posix(), 'origin', 'url'], input=line, text=True, capture_output=True)
        self.assertEqual(r.returncode, 1)

    def test_hook_is_executable_in_git(self):
        r = subprocess.run(['git', 'ls-files', '-s', 'tools/hooks/pre-push'], cwd=HOOK.parents[2],
                           text=True, capture_output=True)
        self.assertTrue(r.stdout.startswith('100755 '), r.stdout)


if __name__ == '__main__':
    unittest.main()
