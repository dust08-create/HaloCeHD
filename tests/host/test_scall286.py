#!/usr/bin/env python3
"""test_scall286.py - #286: tools/measure/scall286_job.py against src/dev/scall.c and the RE ledger. Nothing is stubbed that the test claims to verify: the job module is imported
for real (its recording builder and float helpers run), and the C source and re/names.tsv are read as text.
 - rec_bytes: the HREC header and one 24-byte sample per tick, the stick / button values of each segment at the right tick;
 - every symbol the job pokes or peeks (sc_*) is a global defined in src/dev/scall.c (a rename in the C would break the job on hardware, not here);
 - every game address #defined in scall.c is in re/names.tsv (the RE ledger rule), and the call sites in telem.c are in place.
Plain unittest."""
import json, os, re, struct, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
sys.path.insert(0, str(ROOT / 'tools'))
import scall286_job as J
import scall286_read as RD

C = (ROOT / 'src' / 'dev' / 'scall.c').read_text()
JOB = (ROOT / 'tools' / 'measure' / 'scall286_job.py').read_text()
NAMES = {l.split('\t')[0].lower() for l in (ROOT / 're' / 'names.tsv').read_text().splitlines()[1:]}


class RecBytes(unittest.TestCase):
    def test_header_and_samples(self):
        b = J.rec_bytes(J.ELEV_SEGS, 'x')
        self.assertEqual(len(b), 64 + 24 * J.P.TICKS)
        magic, ver, ticks, size = struct.unpack_from('<4I', b, 0)
        self.assertEqual((magic, ver, ticks, size), (0x43455248, 1, J.P.TICKS, 24))

    def test_segments(self):
        b = J.rec_bytes(J.ELEV_SEGS, 'x')
        def sample(t):
            o = 64 + 24 * t
            tick, _sub = struct.unpack_from('<IH', b, o)
            btn, analog, lx, ly, rx, ry = struct.unpack_from('<H8s4h', b, o + 6)
            return tick, analog[0], lx, ly
        self.assertEqual(sample(89), (89, 0, 0, 0))
        self.assertEqual(sample(90), (90, 255, 0, 0))              # jump 1: A for ticks 90..92
        self.assertEqual(sample(92)[1], 255)
        self.assertEqual(sample(93)[1], 0)
        self.assertEqual(sample(240)[1], 255)
        s = J.rec_bytes(J.STAIR_SEGS, 'y')
        o = 64 + 24 * 100
        self.assertEqual(struct.unpack_from('<4h', s, o + 6 + 2 + 8)[:2], (0, 32767))      # forward stick
        o = 64 + 24 * 10
        self.assertEqual(struct.unpack_from('<4h', s, o + 6 + 2 + 8)[:2], (0, 0))

    def test_float_bits(self):
        for x in (0.0, 1.0, 0.5, -2.25):
            self.assertEqual(J.u2f(J.f2u(x)), x)
        self.assertEqual(J.f2u(1.0), 0x3F800000)


class SymbolsAndLedger(unittest.TestCase):
    def test_job_symbols_are_defined(self):
        defined = {n for l in C.splitlines() if re.match(r'(u32|s32)\s', l) for n in re.findall(r'(sc_\w+)', l)}
        used = set(re.findall(r"'(sc_[a-z]+)'", JOB)) | set(re.findall(r"\bsc_[a-z]+(?=['\"])", JOB))
        used = {u for u in used if u not in ('sc_do', 'sc_set', 'sc_read')}
        self.assertTrue(used >= {'sc_cmd', 'sc_arg', 'sc_val', 'sc_state'}, used)
        for u in used:
            self.assertIn(u, defined, '%s is used by the job but not defined in scall.c' % u)

    def test_addresses_in_ledger(self):
        addrs = re.findall(r'^#define\s+SC_\w+\s+(0x[0-9A-Fa-f]{5,})u', C, re.M)
        self.assertGreaterEqual(len(addrs), 6)
        for a in addrs:
            self.assertIn('0x%08x' % int(a, 16), NAMES, 'scall.c address %s is not in re/names.tsv' % a)

    def test_group_bound_and_nan(self):
        self.assertIn('g >= (u32)*(volatile u16 *)(ga + 0x20u)', C)        # the group must be below the array's max count
        self.assertIn('(sc_val & 0x7F800000u) == 0x7F800000u', C)         # NaN / Inf value refused

    def test_hooked_in_telem(self):
        t = (ROOT / 'src' / 'dev' / 'telem.c').read_text()
        self.assertIn('#include "psub.c"', t)
        self.assertIn('if (sc_cmd) sc_service();', t)
        self.assertIn('#include "scall.c"', (ROOT / 'src' / 'dev' / 'psub.c').read_text())


class ReadDumps(unittest.TestCase):
    """scall286_read.py over a dump written in the real format (psub_read.load reads it back)"""
    def dump(self, d, mode, zs, cyc=7330, tn=None):
        rows = b''.join(struct.pack('<I3fIIfI', 100 + i, 1.0 + 0.1 * i, 2.0, z, cyc + i, 0, 0.0, 0) for i, z in enumerate(zs))
        open(os.path.join(d, 't_s_%s.bin' % mode), 'wb').write(bytes(12 * RD.R.HB) + rows)
        json.dump({'tn': len(zs) if tn is None else tn, 'tsc_per_us': 733.33, 'nj_jv_nc': [0, 0, 2]}, open(os.path.join(d, 't_s_%s.json' % mode), 'w'))

    def test_stats_and_compare(self):
        with tempfile.TemporaryDirectory() as d:
            self.dump(d, 'stock', [0.0, 0.1, 0.2, 0.3]); self.dump(d, 'splitj', [0.0, 0.1, 0.2 + 0.0005, 0.3])
            a = RD.stats(RD.R.load(d, 't', 's', 'stock')[2]); b = RD.stats(RD.R.load(d, 't', 's', 'splitj')[2])
            self.assertEqual((a['n'], round(a['zmin'], 3), round(a['zmax'], 3)), (4, 0.0, 0.3))
            self.assertAlmostEqual(a['path'], 0.3, places=5)
            self.assertAlmostEqual(a['p50'], 10.0, delta=0.1)                         # 7330 cycles / 733.33 = 10 us
            c = RD.compare(a, b)
            self.assertEqual((c['common'], c['first_diff']), (4, 2))
            self.assertAlmostEqual(c['dz'], 0.0005, places=6)
            self.assertAlmostEqual(c['dxy'], 0.0, places=6)

    def test_empty_trace(self):
        self.assertIsNone(RD.stats([]))


if __name__ == '__main__':
    unittest.main()
