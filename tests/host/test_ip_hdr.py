#!/usr/bin/env python3
"""test_ip_hdr.py - #303 (#218 B1): ip_tick's header type test (the object type at header +3, ip_hdr_on) changes no interpolation output.
1. Source: interp.c reads the type from the header only through ip_blendable_t, the datum test stays behind it (a header that says blendable is still checked against the datum),
   and the A/B switch exists.
(The emulator half, tests/emu_interp with IP_HDR_ON=1 / 0, was deleted with the emulator tier, D-proc-116; behaviour is proven on the console.)
Plain unittest."""
import re, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / 'src' / 'interp.c').read_text()


class Source(unittest.TestCase):
    def test_header_type_then_datum(self):
        self.assertRegex(SRC, r'if \(ip_hdr_on && !ip_blendable_t\(h\[3\]\)\)')
        i = SRC.index('if (ip_hdr_on && !ip_blendable_t(h[3]))')
        self.assertIn('!ip_blendable(o)', SRC[i:i + 400], 'the datum type test must stay behind the header test')
        self.assertRegex(SRC, r'u32 ip_hdr_on = 1;')


if __name__ == '__main__':
    unittest.main()
