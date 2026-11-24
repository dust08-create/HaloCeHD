"""Generated files and link checks stay in sync on the real tree (Python stdlib only)."""
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]

CHECKS = {
    'seam_gen': ['tools/seam_gen.py', '--check'],
    'refcheck': ['tools/ctx/refcheck.py'],
    'codemap': ['tools/ctx/codemap.py', '--check'],
    're_lint': ['tools/re/re.py', 'lint'],
}


class GeneratedInSync(unittest.TestCase):
    def run_check(self, name):
        script = ROOT / CHECKS[name][0]
        if not script.exists():
            self.skipTest('%s not present in this checkout' % CHECKS[name][0])
        result = subprocess.run([sys.executable] + [str(script)] + CHECKS[name][1:],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout[-3000:] + result.stderr[-3000:])

    def test_seam_tab_matches_generator(self):
        self.run_check('seam_gen')

    def test_no_dangling_links(self):
        self.run_check('refcheck')

    def test_codemap_fresh(self):
        self.run_check('codemap')

    def test_re_ledger_lint(self):
        self.run_check('re_lint')


if __name__ == '__main__':
    unittest.main()