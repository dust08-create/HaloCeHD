"""#611: tools/measure/rsurv_job.py decoding. The result file layout is the one src/dev/rsurv.c rs_compare writes (512 B header + 2 bits per page); the real parse, run-length
and report code runs on a hand-built file (there is no console here)."""
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
import rsurv_job as J


def build(states, path=2, img=(0x10000, 0x40000), win=(64, 16384), stage=0, marks=()):
    h = [0] * 128
    h[0] = J.RMAGIC; h[1] = 1; h[2] = path; h[3] = len(states); h[4] = 77; h[5] = 1000; h[6] = 1500; h[7] = 1
    h[8], h[9], h[10], h[11] = img[0], img[1], img[0], img[1]
    for s in states: h[14 + s] += 1
    h[19] = len(marks); h[20] = 733_000_000; h[22] = 366_500_000; h[24], h[25], h[26] = win[0], win[1], stage
    for i, (pa, n, ok, z, o) in enumerate(marks): h[32 + 5 * i: 37 + 5 * i] = [pa, n, ok, z, o]
    words = [0] * ((len(states) + 15) // 16)
    for i, s in enumerate(states): words[i >> 4] |= s << ((i & 15) * 2)
    return struct.pack('<128I', *h) + struct.pack('<%dI' % len(words), *words)


class T(unittest.TestCase):
    def test_states_roundtrip_and_runs(self):
        st = [1] * 40 + [0] * 20 + [3] * 5 + [2] * 3 + [1] * 2        # 70 pages: crosses the 16-page word edges
        r = J.parse_result(build(st))
        self.assertEqual(r['states'], st)
        self.assertEqual(r['counts'], [20, 42, 3, 5])
        self.assertEqual(J.runs(st), [(1, 0, 40), (0, 40, 20), (3, 60, 5), (2, 65, 3), (1, 68, 2)])
        self.assertEqual(J.runs(st, {0: 'X', 1: 'S', 2: 'X', 3: 'S'}), [('S', 0, 40), ('X', 40, 20), ('S', 60, 5), ('X', 65, 3), ('S', 68, 2)])

    def test_report_names_ranges_markers_and_speed(self):
        st = [1] * 64 + [0] * 64
        r = J.parse_result(build(st, marks=[(0x06000000, 16, 16, 0, 0), (0x00100000, 16, 0, 16, 0)]))
        t = J.report(r, min_pages=16)
        self.assertIn('S 0x00000000-0x00040000', t)
        self.assertIn('X 0x00040000-0x00080000', t)
        self.assertIn('intact 16, zero 0, other 0', t)
        self.assertIn('intact 0, zero 16', t)
        self.assertIn('MB/s', t)
        self.assertIn('changed inside the image extent', t)

    def test_rejects_bad_files(self):
        with self.assertRaises(ValueError): J.parse_result(b'\0' * 100)
        with self.assertRaises(ValueError): J.parse_result(b'\0' * 512)
        with self.assertRaises(ValueError): J.parse_result(build([1] * 64)[:-4])

    def test_table_stage(self):
        h = [0] * 16; h[0] = J.TMAGIC; h[2] = 4; h[3] = 32768; h[7] = 0x105; h[14] = 64; h[15] = 8192
        self.assertEqual(J.table_stage(struct.pack('<16I', *h))['stage'], 0x105)
        h[0] = 0                                                       # a spent table (magic cleared by the next boot)
        self.assertIsNone(J.table_stage(struct.pack('<16I', *h)))


if __name__ == '__main__': unittest.main()
