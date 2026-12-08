"""#530 (#487 S5): hw.screenshot(fetch=True) / hw.get on a 033a build: no folder listing, the size checked against the BMP's own header,
a bounded console folder (a prune poke every SHOT_PRUNE_EVERY shots). The real screenshot() / get() / _shot_prune code runs; only the console
(hw.agent, the symbol reads, poke) is supplied, and a listing (hw._ls) fails the test."""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import hw


def bmp(w=2, h=2):
    px = w * h * 4
    return b'BM' + struct.pack('<IIIIiiHHIIiiII', 54 + px, 0, 54, 40, w, -h, 1, 32, 0, px, 2835, 2835, 0, 0) + bytes([7, 8, 9, 255]) * (w * h)


class ShotFetch(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='shot530_'); self.mod = os.path.join(self.d, 'mod'); os.makedirs(os.path.join(self.mod, 'screenshots'))
        self.saved = (hw.AG, os.environ.get('HW_DATA_DIR')); hw.AG = os.path.join(self.d, 'agent'); os.makedirs(hw.AG); os.environ['HW_DATA_DIR'] = self.mod
        self.calls, self.mem, self.pokes = [], {'g_shot_count': 5, 'g_shot_last': 4}, []
        self.truncate = 0; self.next_n = 4
        def agent(cmd, wait=30, resumable=False, retries=0, io_s=0.0, **a):
            self.calls.append(cmd)
            if cmd == 'screenshot':
                self.next_n += 1; self.mem['g_shot_count'] += 1; self.mem['g_shot_last'] = self.next_n; return {}
            if cmd == 'get':
                data = bmp()[:len(bmp()) - self.truncate]; Path(hw._local(a['local'])[1]).write_bytes(data)
                return {'bytes': len(data), 'seconds': 1.0}
            raise AssertionError('unexpected agent command ' + cmd)
        def ls(*a, **k): raise AssertionError('a folder listing was issued (hw._ls)')
        self.mem['ss_prune_keep'] = 0xFFFFFFFF; self.addr = {'g_shot_count': 0x2000, 'g_shot_last': 0x2004, 'ss_prune_keep': 0x1000}
        self.mbox_reads, self.sym_reads, self.peeks, self.naps = 0, [], [], []
        def poke(addr, hx, verify=True, **k): self.pokes.append((addr, hx)); self.mem['ss_prune_keep'] = struct.unpack('<I', bytes.fromhex(hx))[0]      # pending until the console runs it
        def u32(a):
            self.assertEqual(a, 0x1000); self.mbox_reads += 1; return self.mem['ss_prune_keep']
        def peek(a, n): self.peeks.append((a, n)); return struct.pack('<2I', self.mem['g_shot_count'], self.mem['g_shot_last'])
        def sym(name): self.sym_reads.append(name); return self.mem.get(name)
        for n, v in (('need', lambda: None), ('agent', agent), ('_ls', ls), ('log', lambda *a, **k: None), ('nap', lambda s: self.naps.append(s)),
                     ('_sym_u32', sym), ('_resolve', lambda a: (self.addr[a], 4)), ('poke', poke), ('_u32', u32), ('_peek', peek)):
            p = mock.patch.object(hw, n, v); p.start(); self.addCleanup(p.stop)

    def tearDown(self):
        hw.AG = self.saved[0]
        if self.saved[1] is None: os.environ.pop('HW_DATA_DIR', None)
        else: os.environ['HW_DATA_DIR'] = self.saved[1]

    def test_a_fetched_shot_issues_no_listing_and_names_the_file_from_g_shot_last(self):
        out = hw.screenshot(fetch=True)
        self.assertEqual(self.calls, ['screenshot', 'get']); self.assertEqual(out['file'], 'screenshots\\shot0005.bmp')
        self.assertEqual(out['fetched']['bytes'], len(bmp())); self.assertTrue(os.path.isfile(out['fetched']['local']))
        self.assertEqual(self.pokes, [])                                             # shot 5: no prune yet

    def test_a_short_transfer_is_caught_by_the_bmp_header_and_nothing_is_kept(self):
        self.truncate = 100
        with self.assertRaisesRegex(hw.HwError, 'short transfer'): hw.screenshot(fetch=True)
        self.assertEqual(os.listdir(os.path.join(self.mod, 'screenshots')), [])
        self.truncate = 0; self.mem['g_shot_count'] += 0
        out = hw.screenshot(fetch=True); self.assertEqual(out['fetched']['bytes'], len(bmp()))      # the next shot is fetched fine

    def test_a_reply_byte_count_that_disagrees_with_the_header_is_refused(self):
        real = hw.agent
        def lying(cmd, *a, **k):
            r = real(cmd, *a, **k)
            if cmd == 'get': r['bytes'] -= 4
            return r
        with mock.patch.object(hw, 'agent', lying):
            with self.assertRaisesRegex(hw.HwError, 'short transfer'): hw.screenshot(fetch=True)

    def test_a_non_bmp_file_is_refused(self):
        with mock.patch.object(hw, 'agent', lambda cmd, *a, **k: ({'bytes': 3, 'seconds': 1} if cmd == 'get' and not Path(hw._local(k['local'])[1]).write_bytes(b'xyz') else
                                                                  (self.mem.__setitem__('g_shot_count', 9) or {}))):
            with self.assertRaisesRegex(hw.HwError, 'short transfer'): hw.screenshot(fetch=True)

    def test_the_console_folder_is_pruned_to_the_newest_keep_every_nth_fetched_shot(self):
        self.next_n = 19                                                              # the next shot is number 20
        out = hw.screenshot(fetch=True)
        self.assertEqual(out['file'], 'screenshots\\shot0020.bmp'); self.assertIs(out['prune_queued'], True)
        self.assertEqual(self.pokes, [(0x1000, struct.pack('<I', hw.SHOT_PRUNE_KEEP).hex())])
        self.assertEqual(self.calls, ['screenshot', 'get'])                           # the prune is a poke, no extra agent command, no listing
        self.assertEqual(self.mbox_reads, 1)                                           # one read of the mailbox, no poll loop
        self.assertEqual(self.naps, [0.5])                                             # only the shot wait slept; the prune never waits (a paused game would cost 30 s)

    def test_a_pending_mailbox_is_not_poked_twice(self):
        self.next_n = 19; hw.screenshot(fetch=True); self.assertEqual(len(self.pokes), 1)       # the console has not run it (paused game): still pending
        self.next_n = 39; out = hw.screenshot(fetch=True)
        self.assertEqual(len(self.pokes), 1); self.assertIs(out['prune_queued'], False); self.assertTrue(os.path.isfile(out['fetched']['local']))
        self.mem['ss_prune_keep'] = 0xFFFFFFFF                                          # the console finished it
        self.next_n = 59; out = hw.screenshot(fetch=True); self.assertEqual(len(self.pokes), 2); self.assertIs(out['prune_queued'], True)

    def test_a_failed_prune_poke_does_not_lose_the_fetched_shot(self):
        self.next_n = 39
        def bad(*a, **k): raise hw.HwError('poke failed')
        with mock.patch.object(hw, 'poke', bad): out = hw.screenshot(fetch=True)
        self.assertIn('poke failed', out['prune_error']); self.assertTrue(os.path.isfile(out['fetched']['local']))

    def test_count_and_last_are_read_with_one_8_byte_peek_per_poll(self):
        hw.screenshot(fetch=False)
        self.assertEqual(self.peeks, [(0x2000, 8)]); self.assertEqual(self.sym_reads, ['g_shot_count'])     # (the initial count only)

    def test_symbols_not_4_apart_fall_back_to_two_reads(self):
        self.addr['g_shot_last'] = 0x3000
        out = hw.screenshot(fetch=False)
        self.assertEqual(self.peeks, []); self.assertEqual(self.sym_reads, ['g_shot_count', 'g_shot_count', 'g_shot_last']); self.assertEqual(out['file'], 'screenshots\\shot0005.bmp')

    def test_a_transfer_cut_inside_the_first_6_bytes_is_refused(self):
        self.truncate = len(bmp()) - 3
        with self.assertRaisesRegex(hw.HwError, 'short transfer'): hw.screenshot(fetch=True)
        self.assertEqual(os.listdir(os.path.join(self.mod, 'screenshots')), [])

    def test_no_prune_without_a_fetch(self):
        self.next_n = 19; hw.screenshot(fetch=False); self.assertEqual(self.pokes, [])


if __name__ == '__main__':
    unittest.main()
