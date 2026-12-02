#!/usr/bin/env python3
"""test_disk_model.py - #258 (D-proc-101, D-arch-68/69): the virtual hard drive of the slow-disk simulation, src/dev/disk_model.h (the product file,
compiled as it is: it is a pure function of its inputs and the console build includes it into disk_sim.c). A tiny C driver feeds it request
sequences (arrival tick, disk byte offset, length) on stdin and prints the due tick of each; the expected figures are worked out here, independently:
by hand for the golden cases (the stock 5400 rpm / UDMA 2 profile: seek 2 ms .. 28 ms linear over 8 GiB, rotation 5.556 ms, 12 MB/s) and by a
second implementation of the formulas for random mixed read / write sequences. It is not a stub of the hook: the hook's wrapper (disk_sim.c, the
IRP queue and the thread) is proven on hardware. Plain unittest."""
import os, random, shutil, subprocess, tempfile, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DRIVER = r'''
#include <stdio.h>
typedef unsigned int u32;
#include "dev/disk_model.h"
int main(void)
{
    struct dm_cfg c; struct dm_st s = {0, 0, 0}; char op; unsigned long long a, b; unsigned int n;
    dm_stock(&c);
    printf("cfg %u %u %u %u %u %u %u\n", c.seek_min, c.seek_span, c.stroke_shift, c.rot, c.xfer_q16, c.floor, c.early);
    while (scanf(" %c", &op) == 1) {
        if (op == 'R') { if (scanf("%llu %llu %u", &a, &b, &n) != 3) return 2; printf("%llu %u\n", (unsigned long long)dm_request(&c, &s, a, b, n), dm_svc(&c, &s, b, 0)); }
        else if (op == 'Q') { if (scanf("%llu %u", &b, &n) != 2) return 2; printf("%u\n", dm_svc(&c, &s, b, n)); }
        else if (op == 'S') { if (scanf("%llu %llu", &a, &b) != 2) return 2; printf("%u\n", dm_sleep(&c, a, b)); }
        else if (op == 'Z') { s.busy = 0; s.head = 0; s.have = 0; }
        else return 3;
    }
    return 0;
}
'''
TICKS_PER_MS = 3375            # QPC 3,375,000 Hz
SEEK_MIN, SEEK_SPAN, ROT = 6750, 87750, 18751     # 2 ms, 26 ms, 5.556 ms in ticks
XQ = 18432                      # 0.28125 ticks per byte
STROKE = 1 << 33


def build():
    cc = shutil.which('gcc')
    if not cc: raise unittest.SkipTest('no gcc')
    d = tempfile.mkdtemp()
    c, exe = os.path.join(d, 'd.c'), os.path.join(d, 'd')
    with open(c, 'w') as fh: fh.write(DRIVER)
    args = [cc, '-O2', '-std=gnu11', '-Wall', '-Werror', '-I', os.path.join(ROOT, 'src'), c, '-o', exe]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode: raise AssertionError(r.stderr)
    return d, exe


def run(exe, lines):
    r = subprocess.run([exe], input='\n'.join(lines) + '\n', capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.split('\n')[:-1]


def ref_model(reqs):
    """a second, plain implementation: [(now, off, len)] -> [due]"""
    busy, head, have, out = 0, 0, False, []
    for now, off, n in reqs:
        x = n * XQ >> 16
        if have and off == head: svc = x
        else:
            d = min(abs(off - (head if have else 0)), STROKE)
            svc = x + SEEK_MIN + (d * SEEK_SPAN >> 33) + ROT
        due = max(now, busy) + svc
        busy, head, have = due, off + n, True
        out.append(due)
    return out


class DiskModel(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.dir, cls.exe = build()

    @classmethod
    def tearDownClass(cls): shutil.rmtree(cls.dir, ignore_errors=True)

    def due(self, reqs):
        out = run(self.exe, ['R %d %d %d' % r for r in reqs])[1:]
        return [int(l.split()[0]) for l in out]

    def test_stock_profile_constants(self):
        self.assertEqual(run(self.exe, [])[0], 'cfg %d %d 33 %d %d %d %d' % (SEEK_MIN, SEEK_SPAN, ROT, XQ, 2 * TICKS_PER_MS, TICKS_PER_MS))
        self.assertEqual(ROT, 5556 * 27 // 8)
        self.assertEqual(XQ * 12_000_000 // 65536, 3_375_000)     # 12 MB/s exactly

    def test_sequential_megabyte_is_the_transfer_time_only(self):
        # the first request seeks from 0 (offset 0: distance 0) and pays rotation; the next one continues where it ended
        d = self.due([(0, 0, 1 << 20), (0, 1 << 20, 1 << 20)])
        xfer = (1 << 20) * 9 // 32                                 # 12 MB/s: 9/32 tick per byte
        self.assertEqual(d[0], SEEK_MIN + ROT + xfer)
        self.assertEqual(d[1] - d[0], xfer)
        self.assertAlmostEqual(xfer / TICKS_PER_MS, 87.4, delta=0.1)   # ~87 ms per MiB

    def test_random_4k_costs_seek_plus_rotation_plus_transfer(self):
        far = STROKE + 4096                                        # a full stroke from where the first request ended
        d = self.due([(0, 0, 4096), (10_000_000, far, 4096)])
        full_seek = SEEK_MIN + SEEK_SPAN
        self.assertAlmostEqual(full_seek / TICKS_PER_MS, 28.0, delta=0.01)
        self.assertEqual(d[1] - 10_000_000, full_seek + ROT + 4096 * 9 // 32)
        # a track-to-track hop: the next 4 KiB a little further on (not contiguous)
        d = self.due([(0, 0, 4096), (1_000_000, 4096 + 512, 4096)])
        hop = d[1] - 1_000_000
        self.assertAlmostEqual(hop / TICKS_PER_MS, 2.0 + 5.556 + 0.34, delta=0.02)
        self.assertAlmostEqual(self.due([(0, 100, 4096)])[0] / TICKS_PER_MS, 2.0 + 5.556 + 0.34, delta=0.02)

    def test_beyond_the_stroke_counts_as_full_stroke(self):
        a = self.due([(0, 0, 512), (10**9, STROKE + 512, 512)])[1] - 10**9
        b = self.due([(0, 0, 512), (10**9, STROKE * 5, 512)])[1] - 10**9
        self.assertEqual(a, b)

    def test_busy_drive_queues_and_idle_drive_starts_at_now(self):
        n = 4096
        one = (n * 9 // 32) + SEEK_MIN + ROT                       # a short random hop, as the second request below
        d = self.due([(0, 0, n), (0, 10 * n, n), (0, 20 * n, n)])  # three requests at the same instant: serviced one after the other
        self.assertTrue(d[0] < d[1] < d[2])
        self.assertEqual(d[1] - d[0], one + (10 * n - n) * SEEK_SPAN // STROKE)
        late = d[2] + 10 * TICKS_PER_MS * 1000                     # long after the drive went idle: starts at now, the backlog is gone
        d2 = self.due([(0, 0, n), (late, 5 * n, n)])
        self.assertEqual(d2[1] - late, one - 0 + (5 * n - n) * SEEK_SPAN // STROKE)

    def test_reads_and_writes_share_one_clock_and_one_head(self):
        # the model does not know the direction: a write continuing a read is sequential, and delays the request queued behind it
        n = 65536
        d = self.due([(0, 0, n), (0, n, n), (0, 2 * n, n)])
        x = n * 9 // 32
        self.assertEqual(d[1] - d[0], x)
        self.assertEqual(d[2] - d[1], x)

    def test_matches_a_second_implementation_on_random_mixed_sequences(self):
        rnd = random.Random(258)
        for trial in range(20):
            reqs, now, pos = [], 0, 0
            for _ in range(300):
                now += rnd.choice([0, 0, 1, 50, 3375, 100_000, 5_000_000])
                kind = rnd.random()
                off = pos if kind < 0.4 else rnd.randrange(0, STROKE + 2**30) if kind < 0.8 else max(0, pos + rnd.randrange(-2**20, 2**20))
                n = rnd.choice([512, 4096, 4096, 32768, 65536, 262144, 1 << 20, 4 << 20])
                reqs.append((now, off, n)); pos = off + n
            self.assertEqual(self.due(reqs), ref_model(reqs), 'trial %d' % trial)

    def test_due_times_never_go_backwards_and_never_precede_arrival(self):
        rnd = random.Random(7)
        reqs, now = [], 0
        for _ in range(2000):
            now += rnd.randrange(0, 200_000)
            reqs.append((now, rnd.randrange(0, STROKE), rnd.choice([512, 4096, 65536])))
        d = self.due(reqs)
        for i, (arr, _, _) in enumerate(reqs):
            self.assertGreater(d[i], arr)
            if i: self.assertGreater(d[i], d[i - 1])

    def test_average_random_seek_is_about_ten_and_a_half_ms(self):
        rnd = random.Random(1)
        # random pairs: head at a random place, then a random place; the per-pair seek is due difference minus rotation and transfer
        k = 3000
        cmds = []
        for _ in range(k): cmds += ['Z', 'R 0 %d 512' % rnd.randrange(0, STROKE), 'R 0 %d 512' % rnd.randrange(0, STROKE)]
        out = run(self.exe, cmds)[1:]
        tot = 0
        for i in range(k):
            d0, d1 = (int(l.split()[0]) for l in out[2 * i:2 * i + 2])
            tot += d1 - d0 - ROT - 512 * 9 // 32
        avg_ms = tot / k / TICKS_PER_MS
        self.assertAlmostEqual(avg_ms, 2.0 + 26.0 / 3.0, delta=0.4)    # uniform distance average D/3 -> 10.7 ms (XDK: 10 ms average)
        self.assertTrue(10.0 <= avg_ms <= 11.5)

    def test_timer_floor_and_early_arm(self):
        f, e = 2 * TICKS_PER_MS, TICKS_PER_MS
        out = run(self.exe, ['S %d 0' % (f // 2), 'S %d 0' % f, 'S %d 0' % (f + 1), 'S %d 0' % (50 * TICKS_PER_MS), 'S 0 %d' % (10 * TICKS_PER_MS)])[1:]
        self.assertEqual(out[0], '0')                     # due within the floor: forward at once
        self.assertEqual(out[1], '0')                     # exactly at the floor: still at once
        self.assertEqual(out[2], str(f + 1 - e))          # just past it: sleep, armed one clock tick short
        self.assertEqual(out[3], str(50 * TICKS_PER_MS - e))
        self.assertEqual(out[4], '0')                     # already due


class BenchReport(unittest.TestCase):
    """#274: tools/measure/dkb_report.py turns the bench's raw words (ticks, bytes, ops) into us per op and MB/s. The figures here are worked out by hand:
    32 x 256 KiB in 8 MiB / 12 MB/s = 699,051 us = 2,359,296 ticks; 64 random 4 KiB reads at 15.9 ms."""
    @staticmethod
    def log(mode, rows):
        import struct
        c = struct.pack('<8I', 0x444B0003, 2, 6, 0, 0, 0, mode, 5120).hex()
        r = b''.join(struct.pack('<8I', *x) for x in rows).hex()
        return '>> peek dkb_c 32\n{"sym": "dkb_c",\n "hex": "%s"}\n>> peek dkb_r 192\n{"sym": "dkb_r",\n "hex": "%s"}\n' % (c, r)

    def test_us_per_op_and_mb_per_s(self):
        import importlib.util
        sp = importlib.util.spec_from_file_location('dkb_report', os.path.join(ROOT, 'tools', 'measure', 'dkb_report.py'))
        m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m)
        z = (0,) * 8
        stock = [(32, 8 << 20, 2359296, 0, 0, 700000, 650000, 32), (64, 64 * 4096, 64 * 53662, 0, 0, 1000000, 900000, 64)] + [z] * 4
        meas = [(32, 8 << 20, 400000, 0, 0, 700000, 0, 32), (64, 64 * 4096, 64 * 6750, 0, 0, 1000000, 0, 64)] + [z] * 4
        runs = m.runs(self.log(1, stock) + self.log(2, meas))
        self.assertEqual([x[0] for x in runs], [1, 2])
        t = runs[0][1]['tests']
        self.assertAlmostEqual(t[0]['mbs'], 12.0, delta=0.01)
        self.assertAlmostEqual(t[0]['us_op'], 699051 / 32, delta=1)
        self.assertAlmostEqual(t[1]['us_op'], 15900, delta=10)
        self.assertEqual(m.judge(1, t[1]), 'PASS')
        self.assertEqual(m.judge(0, t[0]), 'PASS')
        self.assertEqual(m.judge(1, dict(us_op=9000.0)), 'FAIL')
        self.assertIn('stock vs measure', m.report(self.log(1, stock) + self.log(2, meas)))


    def report_mod(self):
        import importlib.util
        sp = importlib.util.spec_from_file_location('dkb_report', os.path.join(ROOT, 'tools', 'measure', 'dkb_report.py'))
        m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m); return m

    FULL = [(32, 8 << 20, 2359296, 0, 0, 700000, 650000, 32), (64, 64 * 4096, 64 * 53662, 0, 0, 1000000, 900000, 64), (64, 64 * 512, 64 * 100, 0, 0, 1, 1, 64),
            (64, 16 << 20, 8 << 20, 0, 0, 1, 1, 64), (256, 1 << 20, 1000, 0, 0, 1, 1, 256), (64, 64 * 4096, 1000, 0, 0, 1, 1, 64)]

    def log_state(self, mode, rows, state):
        import struct
        c = struct.pack('<8I', 0x444B0003, state, 6, 0, 0, 0, mode, 5120).hex()
        r = b''.join(struct.pack('<8I', *x) for x in rows).hex()
        return '>> peek dkb_c 32\n{"sym": "dkb_c",\n "hex": "%s"}\n>> peek dkb_r 192\n{"sym": "dkb_r",\n "hex": "%s"}\n' % (c, r)

    def test_a_partial_run_is_marked_and_never_judged(self):
        """#283 (#274 review low): an aborted run (state 3), one ended by a mode change (state 4), one peeked mid-run (state 1) or a test short of its ops"""
        m = self.report_mod(); z = (0,) * 8
        cut = list(self.FULL[:3]) + [z] * 3                                     # the first three tests done, the write tests never ran
        for state in (1, 3, 4):
            txt = m.report(self.log_state(1, cut, state))
            self.assertIn('PARTIAL RUN', txt); self.assertIn(m.STATES[state], txt)
        self.assertNotIn('PARTIAL', m.report(self.log_state(1, self.FULL, 2)))
        short = [(16,) + self.FULL[0][1:]] + list(self.FULL[1:])               # state 2 but test 0 stopped at 16 of 32 ops
        self.assertIn('PARTIAL RUN', m.report(self.log_state(1, short, 2)))
        self.assertEqual(m.judge(1, dict(us_op=15900.0, ops=64), complete=False), 'PARTIAL')
        self.assertEqual(m.judge(1, dict(us_op=15900.0, ops=10)), 'PARTIAL')
        both = m.report(self.log_state(1, cut, 4) + self.log_state(2, self.FULL, 2))
        self.assertIn('target PARTIAL', both); self.assertNotIn('target FAIL', both)

    def test_a_complete_run_is_not_replaced_by_a_later_partial_peek(self):
        m = self.report_mod(); z = (0,) * 8
        txt = m.report(self.log_state(1, self.FULL, 2) + self.log_state(1, list(self.FULL[:2]) + [z] * 4, 1))
        self.assertNotIn('PARTIAL', txt)

    def test_extra_requests_beyond_the_tests_own_ops_are_shown(self):
        """#283: hardware 12-02 (job 283-b): the 256 KiB write test of 64 ops met 225 requests (the file system's metadata), the read tests none or one"""
        m = self.report_mod(); rows = list(self.FULL); rows[3] = (64, 16 << 20, 8 << 20, 0, 0, 1, 1, 225)
        txt = m.report(self.log_state(1, rows, 2)); lines = {l.split('  ')[0]: l for l in txt.splitlines()}
        self.assertIn('extra', txt)
        self.assertTrue(lines['seq write 256K'].rstrip().endswith('161'), lines['seq write 256K'])
        self.assertTrue(lines['seq read 256K'].rstrip().endswith('0'), lines['seq read 256K'])

    def test_the_profile_line_of_the_job_log_is_shown(self):
        m = self.report_mod()
        self.assertIn('hw_profile: not recorded', m.report(self.log_state(1, self.FULL, 2)))
        line = 'profile {"after": {"disk_slow": 1, "g_slow_pm": 1910}, "hw_profile": "stock", "in_force": true}\n'
        self.assertIn('hw_profile: stock (disk_slow 1, g_slow_pm 1910, in force True)', m.report(line + self.log_state(1, self.FULL, 2)))


STALE_DRIVER = r'''
#include <stdio.h>
typedef unsigned int u32;
#include "dev/disk_model.h"
int main(void)
{
    u32 g0, g, m0, m;
    while (scanf("%u %u %u %u", &g0, &g, &m0, &m) == 4) printf("%u\n", dkb_stale(g0, g, m0, m));
    return 0;
}
'''


class BenchGuard(unittest.TestCase):
    """#283 (#274 review low): the bench ends as aborted when the disk mode changes during a run. The decision is `dkb_stale` in the product header, compiled as it
    is; dk_set_mode counts every carried-out request in dk_gen (even a request for the same mode: it clears the statistics), dkb_tick compares at every op."""
    def test_a_request_a_mode_change_or_a_hook_failure_makes_the_run_stale(self):
        cc = shutil.which('gcc')
        if not cc: self.skipTest('no gcc')
        d = tempfile.mkdtemp()
        try:
            c, exe = os.path.join(d, 's.c'), os.path.join(d, 's')
            with open(c, 'w') as fh: fh.write(STALE_DRIVER)
            r = subprocess.run([cc, '-O2', '-std=gnu11', '-Wall', '-Werror', '-Wno-unused-function', '-I', os.path.join(ROOT, 'src'), c, '-o', exe], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            cases = [((5, 5, 1, 1), 0),      # nothing happened
                     ((5, 6, 1, 2), 1),      # stock -> measure requested and carried out
                     ((5, 6, 1, 1), 1),      # the same mode requested again (statistics cleared)
                     ((5, 5, 1, 0), 1),      # dk_fail / dk_watch took the hook out (no request)
                     ((5, 5, 0, 0), 0),      # an off-mode bench with nothing happening
                     ((5, 7, 0, 0), 1)]      # off, then two requests that ended in off again
            p = subprocess.run([exe], input='\n'.join(' '.join(map(str, c)) for c, _ in cases) + '\n', capture_output=True, text=True)
            self.assertEqual([int(x) for x in p.stdout.split()], [w for _, w in cases])
        finally: shutil.rmtree(d, ignore_errors=True)

    def test_the_bench_and_the_reboot_path_use_it(self):
        """the wiring is kernel code (proven on hardware); this only pins that the three places named in #283 still exist"""
        with open(os.path.join(ROOT, 'src', 'dev', 'disk_sim.c'), encoding='utf-8') as fh: src = fh.read()
        self.assertIn('dk_gen++', src)
        self.assertIn('dkb_stale(dkb_gen0, dk_gen, dkb_mode0, dk_mode)', src)
        stop = src[src.index('void dk_stop(void)'):]
        self.assertIn('dkb_end(3u)', stop[:stop.index('dk_quit = 1')])


if __name__ == '__main__':
    unittest.main()
