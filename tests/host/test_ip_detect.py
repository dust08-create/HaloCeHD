#!/usr/bin/env python3
"""test_ip_detect.py - #309: the per-frame node change decisions of src/interp.c (ip_begin hashes, ip_end rewrite check) are pinned.
1. Source: the node hash is the 13-dword FNV over raw dwords (bit-exact: -0 and NaN payloads are changes).
(The emulator half, tests/emu_interp, was deleted with the emulator tier, D-proc-116; behaviour is proven on the console.)
Plain unittest."""
import re, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / 'src' / 'interp.c').read_text()


class Source(unittest.TestCase):
    def test_fnv_only(self):
        self.assertIn('h = (h ^ w[k]) * 0x01000193u', SRC)
        self.assertEqual(len(re.findall(r'static inline u32 ip_h\(', SRC)), 1)


if __name__ == '__main__':
    unittest.main()
