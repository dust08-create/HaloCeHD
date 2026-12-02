#!/usr/bin/env python3
"""test_ip_hdr.py - #303 (#218 B1): ip_tick's header type test (the object type at header +3, ip_hdr_on) changes no interpolation output.
1. Source: interp.c reads the type from the header only through ip_blendable_t, the datum test stays behind it (a header that says blendable is still checked against the datum),
   and the A/B switch exists.
2. Behaviour: tests/emu_interp.py (the real image in the emulator: the 60 fps blend, big rotations, the #260 sub-tick / seen-only / lazy / shed sections, restore safety) is run
   with IP_HDR_ON=1 and IP_HDR_ON=0; both must pass every check and print the same DIGEST (every value the render stub saw plus the object / camera memory after each tick and
   render call). Needs a built release image: IP_EMU_BUILD=builds/<tag> (the .xbe and .map next to it); skipped without it or without unicorn.
Plain unittest."""
import os, re, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / 'src' / 'interp.c').read_text()


class Source(unittest.TestCase):
    def test_header_type_then_datum(self):
        self.assertRegex(SRC, r'if \(ip_hdr_on && !ip_blendable_t\(h\[3\]\)\)')
        i = SRC.index('if (ip_hdr_on && !ip_blendable_t(h[3]))')
        self.assertIn('!ip_blendable(o)', SRC[i:i + 400], 'the datum type test must stay behind the header test')
        self.assertRegex(SRC, r'u32 ip_hdr_on = 1;')


@unittest.skipUnless(os.environ.get('IP_EMU_BUILD'), 'THE EMULATOR HALF DID NOT RUN: IP_EMU_BUILD=builds/<tag> (a release image built from this head) is not set; only the source check ran')
class Emulator(unittest.TestCase):
    def test_image_has_the_switch(self):
        """an image older than the header test has no ip_hdr_on: the A/B would pass vacuously (its DIGEST is the same code twice)"""
        syms = {l.split()[-1] for l in Path(os.environ['IP_EMU_BUILD'] + '.map').read_text().splitlines() if l.split()}
        self.assertIn('OCC_ip_hdr_on', syms, 'the image has no OCC_ip_hdr_on: not built from a head with the header type test')

    def run_emu(self, on):
        b = os.environ['IP_EMU_BUILD']
        p = subprocess.run([sys.executable, str(ROOT / 'tests' / 'emu_interp.py'), b + '.xbe', b + '.map'], cwd=ROOT, env=dict(os.environ, IP_HDR_ON=str(on)),
                           capture_output=True, text=True, timeout=600)
        self.assertIn('ALL OK', p.stdout, p.stdout[-2000:] + p.stderr[-500:])
        m = re.search(r'DIGEST ([0-9a-f]{40})', p.stdout)
        self.assertTrue(m, 'no DIGEST line')
        return m.group(1)

    def test_on_equals_off(self):
        self.assertEqual(self.run_emu(1), self.run_emu(0))


if __name__ == '__main__':
    unittest.main()
