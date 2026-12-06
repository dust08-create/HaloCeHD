"""#419: re.py asm disassembles the local base xbe (skipped when base/ is absent; no game bytes in the repo)."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
XBE = ROOT / 'base' / 'defaultHaloCE.xbe'
HEADER = '\t'.join(['entry', 'name', 'size', 'calling_convention', 'signature', 'caller_count', 'callee_count', 'namespace', 'source']) + '\n'
ROW = '\t'.join(['0x000cbd20', 'synthetic_fn', '32', 'unknown', 'void synthetic_fn(void)', '0', '0', 'Global', 'user']) + '\n'
TMP = tempfile.TemporaryDirectory(prefix='h720-reasm-')
EXPORT = Path(TMP.name) / 'export'
EXPORT.mkdir()
(EXPORT / 'functions.tsv').write_text(HEADER + ROW, encoding='utf-8', newline='')


def run(*args):
    return subprocess.run([sys.executable, str(ROOT / 'tools' / 're' / 're.py'), '--export', str(EXPORT), '--knowledge', str(EXPORT), *args],
                          capture_output=True, text=True)


def listing(out):
    return [l for l in out.splitlines() if not l.startswith(';')]


@unittest.skipUnless(XBE.is_file(), 'base/defaultHaloCE.xbe not present')
class AsmCommand(unittest.TestCase):
    def test_ui_event_dispatcher(self):
        r = run('asm', '0xCBD20', '8')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('call dword ptr [eax*4 + 0x209030]', r.stdout)
        self.assertEqual(len(listing(r.stdout)), 8)

    def test_names_containing_function(self):
        r = run('asm', '0xCBD2E', '2')
        head = r.stdout.splitlines()[0]
        self.assertIn('synthetic_fn', head)
        self.assertIn('+0xe', head)

    def test_default_count(self):
        r = run('asm', '0xCBD20')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(listing(r.stdout)), 24)

    def test_bad_address(self):
        self.assertNotEqual(run('asm', '0x7FFFFFFF').returncode, 0)


if __name__ == '__main__':
    unittest.main()
