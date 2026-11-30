"""#155: every tracked tools/*.sh keeps git mode 100755 (an edit from the Windows side silently drops the bit)."""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ShellExecBit(unittest.TestCase):
    def test_tools_scripts_are_executable(self):
        out = subprocess.run(["git", "ls-files", "-s", "--", "tools/*.sh"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        modes = {line.split("\t")[1]: line.split()[0] for line in out.splitlines()}
        self.assertTrue(modes, "no tools/*.sh tracked")
        self.assertEqual({p: m for p, m in modes.items() if m != "100755"}, {})


if __name__ == "__main__":
    unittest.main()