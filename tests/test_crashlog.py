"""Host tests for slot parsing and PC archival; no console access."""
import os
from pathlib import Path
import subprocess
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from crashlog import SLOT, read_reports, save_reports, render_report, CAPTURE_MAGIC


def history(seqs=(5, 2, 3, 4), kind='CRASH'):
    data = bytearray(b' ' * (4 * SLOT))
    for i, seq in enumerate(seqs):
        body = ('HALO HD %s LOG (%d)\n' % (kind, seq)).encode()
        mark = ('H720 %s OK len=%08X crc=%08X seq=%08X' % (kind, len(body), zlib.crc32(body), seq)).encode().ljust(62) + b'\r\n'
        data[i * SLOT:i * SLOT + 64] = mark
        data[i * SLOT + 64:i * SLOT + 64 + len(body)] = body
    return data


class CrashlogTests(unittest.TestCase):
    def test_all_slots_and_bad_header(self):
        for kind in ('CRASH', 'DEBUG'):
            d = history(kind=kind)
            for header in (b'bad header', b'H720 CRASH LOG v2 newest=1 seq=00000002'):
                d[SLOT - 64:SLOT] = header.ljust(64)
                self.assertEqual([r['seq'] for r in read_reports(d)], [5, 4, 3, 2])

    def test_incomplete_crc_length_and_truncation(self):
        d = history()
        d[:64] = b'H720 CRASH INCOMPLETE'.ljust(64)
        d[SLOT + 65] ^= 1
        d[2 * SLOT + 18:2 * SLOT + 26] = b'FFFFFFFF'
        self.assertEqual([r['seq'] for r in read_reports(d)], [4])
        self.assertEqual(read_reports(d[:3 * SLOT + 70]), [])
        self.assertEqual(read_reports(b'H720 CRASH INCOMPLETE'), [])

    def test_sequence_wrap(self):
        self.assertEqual([r['seq'] for r in read_reports(history((0, 0xFFFFFFFD, 0xFFFFFFFE, 0xFFFFFFFF)))],
                         [0, 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD])

    def test_legacy_plain_and_marked(self):
        for kind, size in (('DEBUG', 4096), ('CRASH', SLOT)):
            d = history(kind=kind)[:size]
            d[39:62] = b' ' * 23
            self.assertEqual(len(read_reports(d)), 1)
        self.assertEqual(read_reports(b'HALO HD CRASH LOG (old)\n')[0]['body'], b'HALO HD CRASH LOG (old)\n')
        self.assertEqual(read_reports(bytes(SLOT * 4)), [])

    def test_archive_newest_first_no_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            a = save_reports(history(), td)
            b = save_reports(history(), td)
            self.assertEqual(len(set(a + b)), 8)
            self.assertEqual(sorted(a, key=os.path.getmtime, reverse=True), a)
            self.assertTrue(all(Path(p).name.startswith('crash_') and p.endswith('.txt') for p in a + b))
            self.assertEqual([Path(p).read_bytes() for p in a], [r['body'] for r in read_reports(history())])

    def test_trap_tool_reads_all_slots(self):
        d = history()
        for i in range(4):
            body = ('BUG040 HRTF TRAP build test routine=%d\nstack from 00500000\n 0000000a\n' % i).encode()
            mark = ('H720 CRASH OK len=%08X crc=%08X seq=%08X' % (len(body), zlib.crc32(body), i + 1)).encode().ljust(62) + b'\r\n'
            d[i * SLOT:i * SLOT + 64] = mark
            d[i * SLOT + 64:i * SLOT + 64 + len(body)] = body
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / 'crash.log'; raw.write_bytes(d)
            tool = Path(__file__).resolve().parents[1] / 'tools' / 'bug040_trap.py'
            result = subprocess.run([sys.executable, str(tool), str(raw)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.count('BUG040 HRTF TRAP'), 4)
            self.assertLess(result.stdout.index('routine=3'), result.stdout.index('routine=0'))

    def test_binary_capture_archive_and_annotation(self):
        b = bytearray(256)
        b[:16] = CAPTURE_MAGIC
        struct.pack_into('<8I', b, 16, 0xD0020CA8, 0xD00A2DF0, 256, 0xD0020CC8, 0x1002B, 1, 0xD0020F00, 16)
        regs = (1, 2, 3, 4, 5, 6, 7, 0x18A760, 8, 0x202, 0xD0020F00, 0x10)
        struct.pack_into('<12I', b, 48, *regs)
        struct.pack_into('<16I', b, 160, *range(16))
        fatal = [0x4F574E47, 0x100000, 0x10, 0x1017D0, 0xDEADBEEF] + [0] * 19
        body = bytes(b) + b'BUG040 KBC (task 076) build test code=0000001e\n'
        body += b'gown fatal-candidate' + b''.join(b' %08x' % v for v in fatal) + b'\nstack from d0020ca8\n 800221c3\n'
        rendered = render_report(body)
        self.assertIn(b'eip=0018a760', rendered)
        self.assertIn(b'esp=d0020f00', rendered)
        self.assertIn(b'nsource=00000010 trapped_addr=001017d0 data_lo=deadbeef', rendered)
        self.assertIn(b'method=17d0 channel=1 subchannel=0', rendered)
        self.assertNotIn(b'\0', rendered)
        with tempfile.TemporaryDirectory() as td:
            paths = save_reports(body, td)
            self.assertEqual(Path(paths[0]).read_bytes(), rendered)
            raw = Path(td) / 'capture.bin'; raw.write_bytes(body)
            tool = Path(__file__).resolve().parents[1] / 'tools' / 'bug040_trap.py'
            result = subprocess.run([sys.executable, str(tool), str(raw)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('eip=0018a760', result.stdout)
            self.assertIn('kernel+121c3', result.stdout)
            self.assertIn('stack base d0020ca8, 1 dwords', result.stdout)

    def test_capture_invalid_bounds_and_unavailable(self):
        b = bytearray(256); b[:16] = CAPTURE_MAGIC
        body = b'BUG040 KBC build test\n'
        self.assertIn(b'registers unavailable', render_report(bytes(b) + body))
        struct.pack_into('<I', b, 44, 17)
        self.assertIn(b'invalid bounds', render_report(bytes(b) + body))
        self.assertIn(b'truncated', render_report(CAPTURE_MAGIC + bytes(8)))

    def test_hw_get_archives_slots(self):
        import hw
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / 'crash.log'
            def fetch(*args, **kwargs):
                raw.write_bytes(history())
                return dict(bytes=4 * SLOT, seconds=1)
            with patch.multiple(hw, MOD=td, DRY=None), patch.object(hw, 'need'), patch.object(hw, '_local', return_value=('mod/crash.log', str(raw))), patch.object(hw, '_ls', return_value=[('crash.log', str(4 * SLOT))]), patch.object(hw, 'agent', side_effect=fetch), patch.object(hw, 'log'):
                result = hw.get('crash.log')
            self.assertEqual(len(result['reports']), 4)
            self.assertEqual([Path(p).read_bytes() for p in result['reports']], [r['body'] for r in read_reports(history())])


if __name__ == '__main__':
    unittest.main()
