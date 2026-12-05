"""#355: tools/check_isa.py proves the console code is Pentium III only (MMX + SSE1). Real nasm, real objdump, real capstone, no stub:
- a scratch asm with one SSE2 instruction (movdqa on xmm, paddq on mm) must FAIL it, an SSE1 one (movaps) must pass;
- the nasm defines it assembles with are the build's own (h720-build --info asm_defines), so the real module assembles standalone."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
from build import info

ISA = str(ROOT / 'tools' / 'check_isa.py')


def run_isa(body, *flags):
    """check_isa.py on a scratch asm holding `body` (after `bits 32`); (exit code, output)"""
    with tempfile.TemporaryDirectory(prefix='h720-isa-test-') as d:
        src = os.path.join(d, 'scratch.asm')
        with open(src, 'w') as f:
            f.write('bits 32\n' + body + '\n')
        r = subprocess.run([sys.executable, ISA, src, *flags], capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr


class CheckIsa(unittest.TestCase):
    def test_sse1_passes(self):
        rc, out = run_isa('movaps xmm0, xmm1\npaddw mm0, mm1')
        self.assertEqual(rc, 0, out)
        self.assertIn('-> OK', out)

    def test_sse2_xmm_fails(self):
        rc, out = run_isa('movdqa xmm0, xmm1')
        self.assertNotEqual(rc, 0, out)
        self.assertIn('NOT PENTIUM III', out)
        self.assertIn('movdqa', out)
        self.assertIn('FAIL', out)

    def test_sse2_mm_form_fails(self):
        rc, out = run_isa('paddq mm0, mm1')
        self.assertNotEqual(rc, 0, out)
        self.assertIn('paddq', out)

    def test_defines_are_the_builds(self):
        for flags in ([], ['--telem'], ['--telem', '--study'], ['--playtest'], ['--playtest', '--agent']):
            d = info(*flags)['asm_defines']
            self.assertIn('%define IP_EN_SRC ', d, flags)
            self.assertEqual(('PTAGENT' in d), ('--agent' in flags), flags)

    def test_dbg_stats_is_a_flag_and_defines_pfdbg(self):
        self.assertEqual(info('--dbg-stats')['c_defines'], ['PFDBG'])
        self.assertEqual(info('--telem', '--dbg-stats')['c_defines'], ['TELEM', 'FLIGHTREC', 'PFDBG'])
        rc, out = run_isa('movaps xmm0, xmm1', '--dbg-stats')       # the real check_isa accepts the flag and builds the C module with PFDBG
        self.assertEqual(rc, 0, out)
        self.assertIn('-> OK', out)


if __name__ == '__main__':
    unittest.main()
