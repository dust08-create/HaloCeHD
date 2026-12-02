#!/usr/bin/env python3
"""test_ip_detect.py - #309: the per-frame node change decisions of src/interp.c (ip_begin hashes, ip_end rewrite check) are pinned.
1. Source: the node hash stays the 13-dword FNV (bit-exact on raw dwords, so -0 and NaN payloads are changes) and the #309 experiments (fold, prefetch, saved copy) are NOT in the release code: ip_h is the only hash.
2. Behaviour: tests/emu_interp.py (the real image in the emulator; its DIGEST covers the output memory, the camera, ip_pf_* / ip_w_* counters and the per-frame masks after every call; its new
   checks cover +0 -> -0, NaN, equal NaN bits and a different NaN payload) must print ALL OK and the pinned DIGEST. Needs a built release image: IP_EMU_BUILD=builds/<tag>; skipped without it.
Plain unittest."""
import os, re, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / 'src' / 'interp.c').read_text()
DIGEST = 'caa05790a4b9be0a06f41c52db34564ba7ec6085'


class Source(unittest.TestCase):
    def test_fnv_only(self):
        self.assertIn('h = (h ^ w[k]) * 0x01000193u', SRC)
        self.assertEqual(len(re.findall(r'static inline u32 ip_h\(', SRC)), 1)
        for bad in ('ip_hf', 'prefetch', 'ip_cp', 'ip_bcp', 'ip_pfdist'):
            self.assertNotIn(bad, SRC, '#309 measured these without a gain; they must not be in the release code')


@unittest.skipUnless(os.environ.get('IP_EMU_BUILD'), 'THE EMULATOR HALF DID NOT RUN: IP_EMU_BUILD=builds/<tag> (a release image built from this head) is not set; only the source check ran')
class Emulator(unittest.TestCase):
    def test_digest(self):
        b = os.environ['IP_EMU_BUILD']
        p = subprocess.run([sys.executable, str(ROOT / 'tests' / 'emu_interp.py'), b + '.xbe', b + '.map'], cwd=ROOT, env=dict(os.environ, PYTHONPATH=str(ROOT / 'tests')),
                           capture_output=True, text=True, timeout=600)
        self.assertIn('ALL OK', p.stdout, p.stdout[-2000:] + p.stderr[-500:])
        m = re.search(r'DIGEST ([0-9a-f]{40})', p.stdout)
        self.assertTrue(m, 'no DIGEST line')
        self.assertEqual(m.group(1), DIGEST)


if __name__ == '__main__':
    unittest.main()
