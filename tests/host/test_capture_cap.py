"""task #60: capture caps (tools/capture_cap.py) and the stdlib PNG path (tools/pngio.py). Real files and mtimes in a temp folder."""
import json
import os
import stat
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import capture_cap as cc
import pngio

DAY = 86400
MB = 1 << 20


def bmp32(w, h, top_down=True, seed=1):
    """a 32 bpp BI_RGB BMP like the console's (54-byte header, top-down), with non-trivial pixels; returns (bytes, expected rgb)"""
    px = bytearray(); rgb = bytearray()
    rows = []
    for y in range(h):
        row = bytearray(); r3 = bytearray()
        for x in range(w):
            r, g, b = (x * 7 + y * 3 + seed) & 255, (x * y + seed * 5) & 255, (x ^ y ^ seed) & 255
            row += bytes((b, g, r, 0xAB)); r3 += bytes((r, g, b))
        rows.append((bytes(row), bytes(r3)))
    order = rows if top_down else rows[::-1]
    for row, _ in order: px += row
    for _, r3 in rows: rgb += r3
    hdr = b'BM' + struct.pack('<IHHI', 54 + len(px), 0, 0, 54) + struct.pack('<IiiHHIIiiII', 40, w, -h if top_down else h, 1, 32, 0, len(px), 2835, 2835, 0, 0)
    return hdr + bytes(px), bytes(rgb)


class Tree(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.top = Path(s.tmp.name)
        s.mod = s.top / 'mod'; s.ag = s.top / 'agent'
        (s.ag / 'jobs').mkdir(parents=True); (s.mod / 'telemetry').mkdir(parents=True); (s.mod / 'screenshots').mkdir()
        s.now = time.time(); s.lines = []; s.min_gb = cc.MIN_GB; cc.MIN_GB = 0.0; cc._WARNED.clear()       # the tests use MB-sized caps

    def tearDown(s): cc.MIN_GB = s.min_gb; s.tmp.cleanup()

    def put(s, rel, size, age_days, ro=False):
        p = s.mod / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b'x' * size)
        t = s.now - age_days * DAY; os.utime(p, (t, t))
        if ro: os.chmod(p, stat.S_IREAD)
        return p

    def caps(s, tel_mb, shot_mb): (s.ag / 'settings.json').write_text(json.dumps({'capture_caps': {'telemetry_gb': tel_mb / 1024, 'screenshots_gb': shot_mb / 1024}}))

    def run_enforce(s): return cc.enforce(str(s.mod), str(s.ag), s.lines.append, now=s.now)

    def left(s, sub): return sorted(str(p.relative_to(s.mod)).replace(os.sep, '/') for p in (s.mod / sub).rglob('*') if p.is_file())


class TestPrune(Tree):
    def test_oldest_first_down_to_90_percent(s):
        s.caps(100, 100)
        for i in range(12): s.put('telemetry/t%02d.bin' % i, 10 * MB, 12 - i)             # t00 oldest (12 d), 120 MB, cap 100 -> target 90
        n = s.run_enforce()['telemetry']
        s.assertEqual(n, (3, 30 * MB))                                                      # 120 -> 90: three oldest, no more
        s.assertEqual(s.left('telemetry'), ['telemetry/t%02d.bin' % i for i in range(3, 12)])
        s.assertTrue(any('telemetry pruned 3 files, %d bytes' % (30 * MB) in l for l in s.lines), s.lines)

    def test_under_cap_untouched_and_silent(s):
        s.caps(100, 100); s.put('telemetry/a.bin', 100 * MB, 5)                             # exactly at the cap: not over
        s.assertEqual(s.run_enforce()['telemetry'], (0, 0)); s.assertEqual(s.lines, [])

    def test_both_folders_own_caps(s):
        s.caps(50, 20)
        for i in range(4): s.put('telemetry/t%d.bin' % i, 20 * MB, 10 - i); s.put('screenshots/s%d.png' % i, 10 * MB, 10 - i)
        r = s.run_enforce()
        s.assertEqual(r, {'telemetry': (2, 40 * MB), 'screenshots': (3, 30 * MB)})          # 80 -> 45: two; 40 -> 18: three (10 MB steps: 10)
        s.assertEqual(s.left('screenshots'), ['screenshots/s3.png'])

    def test_protected_set(s):
        s.caps(10, 10)
        keep = [s.put('telemetry/scenes/b30/old.bin', 8 * MB, 90), s.put('telemetry/crash_20260101.txt', MB, 90),
                s.put('telemetry/fresh.bin', 3 * MB, 0.01), s.put('telemetry/x/crash_a.txt', MB, 60)]
        s.put('telemetry/old1.bin', 4 * MB, 30); s.put('telemetry/old2.bin', 4 * MB, 20)
        r = s.run_enforce()['telemetry']
        s.assertEqual(r, (2, 8 * MB))
        s.assertEqual(sorted(s.left('telemetry')), sorted(str(p.relative_to(s.mod)).replace(os.sep, '/') for p in keep))
        s.assertTrue(any('still over target' in l for l in s.lines), s.lines)               # the rest is protected: reported, not forced

    def test_running_job_outdir_protected(s):
        s.caps(10, 10)
        s.put('telemetry/light_scissor/run1_t/shots/a.png', 6 * MB, 3); s.put('telemetry/light_scissor/run1_t/result.json', MB, 3)
        s.put('telemetry/other/old.bin', 6 * MB, 30)
        (s.ag / 'jobs' / 'j1.log').write_text('out telemetry/light_scissor/run1_t/result.json written\n')
        (s.ag / 'jobs' / 'j1.status.json').write_text(json.dumps({'id': 'j1', 'state': 'running', 'log': str(s.ag / 'jobs' / 'j1.log')}))
        (s.ag / 'jobs' / 'j2.status.json').write_text(json.dumps({'id': 'j2', 'state': 'done'}))
        s.run_enforce()
        s.assertEqual(s.left('telemetry'), ['telemetry/light_scissor/run1_t/result.json', 'telemetry/light_scissor/run1_t/shots/a.png'])
        (s.ag / 'jobs' / 'j1.status.json').write_text(json.dumps({'id': 'j1', 'state': 'done'}))      # the job finished: now it can go
        s.put('telemetry/light_scissor/run1_t/shots/b.png', 6 * MB, 3); s.run_enforce()
        s.assertLess(len(s.left('telemetry')), 3)

    def test_running_job_with_unknown_outdir_keeps_the_last_hour(s):
        s.caps(10, 10)
        s.put('telemetry/mid.bin', 6 * MB, 3); s.put('telemetry/live.bin', 6 * MB, 0.02)    # ~29 min old: inside the 24 h rule too
        s.put('telemetry/tiny.bin', 6 * MB, 0.02)
        (s.ag / 'jobs' / 'j1.log').write_text('no folder named in this log\n')
        (s.ag / 'jobs' / 'j1.status.json').write_text(json.dumps({'id': 'j1', 'state': 'running'}))
        prefixes, unsure = cc.running_outdirs(str(s.mod), str(s.ag)); s.assertEqual((prefixes, unsure), (set(), True))
        s.run_enforce(); s.assertEqual(s.left('telemetry'), ['telemetry/live.bin', 'telemetry/tiny.bin'])

    def test_hard_cap_second_pass(s):
        s.caps(10, 10)
        s.put('telemetry/scenes/s.bin', 3 * MB, 90); s.put('telemetry/crash_1.txt', MB, 90)
        s.put('telemetry/day.bin', 6 * MB, 0.5)                     # 12 h old: protected by the 24 h rule, not by the 1 h rule
        s.put('telemetry/new.bin', 3 * MB, 0.01)                    # 14 min old: kept even in the second pass
        s.assertEqual(s.run_enforce()['telemetry'], (1, 6 * MB))
        s.assertEqual(s.left('telemetry'), ['telemetry/crash_1.txt', 'telemetry/new.bin', 'telemetry/scenes/s.bin'])
        s.assertTrue(any('older than 1 h too' in l for l in s.lines), s.lines)

    def test_hard_pass_not_used_when_first_pass_is_enough(s):
        s.caps(10, 10); s.put('telemetry/old.bin', 8 * MB, 5); s.put('telemetry/day.bin', 6 * MB, 0.5)
        s.run_enforce(); s.assertEqual(s.left('telemetry'), ['telemetry/day.bin']); s.assertFalse(any('older than 1 h' in l for l in s.lines))

    def test_hard_pass_keeps_running_job_folder(s):
        s.caps(10, 10)
        s.put('telemetry/job1/a.bin', 8 * MB, 0.5); s.put('telemetry/other.bin', 8 * MB, 0.5)
        (s.ag / 'jobs' / 'j1.log').write_text('out telemetry/job1/result.json\n')
        (s.ag / 'jobs' / 'j1.status.json').write_text(json.dumps({'id': 'j1', 'state': 'running'}))
        s.run_enforce(); s.assertEqual(s.left('telemetry'), ['telemetry/job1/a.bin'])

    def test_symlinked_dir_is_neither_walked_nor_deleted(s):
        out = s.top / 'OUTSIDE'; out.mkdir()
        for i in range(4): p = out / ('v%d.bin' % i); p.write_bytes(b'x' * 6 * MB); os.utime(p, (s.now - 99 * DAY,) * 2)
        s.caps(10, 10); s.put('telemetry/old.bin', 12 * MB, 30)
        try: os.symlink(str(out), str(s.mod / 'telemetry' / 'link'), target_is_directory=True)
        except (OSError, NotImplementedError): s.skipTest('no symlinks here')
        s.run_enforce(); s.assertEqual(sorted(os.listdir(out)), ['v%d.bin' % i for i in range(4)]); s.assertEqual(s.left('telemetry'), [])

    @unittest.skipUnless(sys.platform == 'win32', 'Windows directory junctions')
    def test_junction_is_neither_walked_nor_deleted(s):
        import subprocess
        out = s.top / 'OUTSIDE'; out.mkdir()
        for i in range(4): p = out / ('v%d.bin' % i); p.write_bytes(b'x' * 6 * MB); os.utime(p, (s.now - 99 * DAY,) * 2)
        s.caps(10, 10); s.put('telemetry/old.bin', 12 * MB, 30)
        r = subprocess.run(['cmd', '/c', 'mklink', '/J', str(s.mod / 'telemetry' / 'junc'), str(out)], capture_output=True, text=True)
        if r.returncode: s.skipTest('mklink /J failed: ' + r.stderr)
        s.assertTrue(cc._is_link(str(s.mod / 'telemetry' / 'junc')))
        s.run_enforce(); s.assertEqual(sorted(os.listdir(out)), ['v%d.bin' % i for i in range(4)])
        s.assertFalse((s.mod / 'telemetry' / 'old.bin').exists())

    def _root_link_case(s, make):
        out = s.top / 'OUTSIDE'; out.mkdir()
        for i in range(4): p = out / ('v%d.bin' % i); p.write_bytes(b'x' * 6 * MB); os.utime(p, (s.now - 99 * DAY,) * 2)
        s.caps(10, 10); import shutil; shutil.rmtree(s.mod / 'telemetry'); make(str(s.mod / 'telemetry'), str(out))
        s.run_enforce(); s.run_enforce()
        s.assertEqual(sorted(os.listdir(out)), ['v%d.bin' % i for i in range(4)])
        s.assertEqual(len([l for l in s.lines if 'link or resolves outside' in l]), 1, s.lines)          # logged once, not every round

    def test_symlinked_root_is_skipped(s):
        def make(link, tgt):
            try: os.symlink(tgt, link, target_is_directory=True)
            except (OSError, NotImplementedError): s.skipTest('no symlinks here')
        s._root_link_case(make)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows directory junctions')
    def test_junction_root_is_skipped(s):
        import subprocess
        def make(link, tgt):
            r = subprocess.run(['cmd', '/c', 'mklink', '/J', link, tgt], capture_output=True, text=True)
            if r.returncode: s.skipTest('mklink /J failed: ' + r.stderr)
        s._root_link_case(make)

    def test_never_deletes_outside_the_root(s):
        """belt and braces: even if the walk hands over a path that resolves outside the folder (a link it missed), it is not deleted"""
        out = s.top / 'OUTSIDE'; out.mkdir(); v = out / 'v.bin'; v.write_bytes(b'x' * 12 * MB); os.utime(v, (s.now - 99 * DAY,) * 2)
        s.caps(10, 10); tele = str(s.mod / 'telemetry'); real = os.walk
        os.walk = lambda root, followlinks=False: iter([(tele, [], [os.path.join('..', '..', 'OUTSIDE', 'v.bin')])])
        try: s.run_enforce()
        finally: os.walk = real
        s.assertTrue(v.exists()); s.assertTrue(any('cannot delete' in l and 'outside' in l for l in s.lines), s.lines)
    def test_old_status_files_are_not_read(s):
        a = s.ag / 'jobs' / 'a.status.json'; a.write_text('{"state": "running"}'); os.utime(a, (s.now - 3 * DAY,) * 2)
        b = s.ag / 'jobs' / 'b.status.json'; b.write_text('{"state": "running"}')
        s.assertEqual(cc.running_jobs(str(s.ag)), {'b.status.json'})

    def test_read_only_file_is_deleted(s):
        s.caps(10, 10); p = s.put('telemetry/ro.bin', 12 * MB, 5, ro=True)
        s.assertEqual(s.run_enforce()['telemetry'], (1, 12 * MB)); s.assertFalse(p.exists())

    def test_failure_is_logged_not_raised(s):
        s.caps(10, 10); s.put('telemetry/a.bin', 12 * MB, 5)
        real = os.remove
        def boom(p): raise OSError('locked')
        os.remove = boom
        try: r = s.run_enforce()
        finally: os.remove = real
        s.assertEqual(r['telemetry'], (0, 0)); s.assertTrue(any('cannot delete' in l for l in s.lines), s.lines)
        s.assertEqual(cc.enforce(str(s.top / 'nope'), str(s.top / 'nope-too'), s.lines.append), {'telemetry': (0, 0), 'screenshots': (0, 0)})   # no folders at all

    def test_agent_log_line_format(s):
        log = cc.agent_log_writer(str(s.ag)); log('capture_cap: hello')
        s.assertRegex((s.ag / 'agent.log').read_text(), r'^\d\d:\d\d:\d\d capture_cap: hello\n$')

    def test_running_jobs_diff(s):
        (s.ag / 'jobs' / 'a.status.json').write_text('{"state": "running"}'); (s.ag / 'jobs' / 'b.status.json').write_text('{"state": "done"}')
        (s.ag / 'jobs' / 'c.status.json').write_text('not json')
        s.assertEqual(cc.running_jobs(str(s.ag)), {'a.status.json'})


class TestSettings(Tree):
    def test_defaults(s): s.assertEqual(cc.load_caps(str(s.ag)), {'telemetry': 2 << 30, 'screenshots': 1 << 30})

    def test_bridge_json_then_settings_json_wins(s):
        (s.ag / 'bridge.json').write_text(json.dumps({'allowlist': ['1.2.3.4'], 'capture_caps': {'telemetry_gb': 3, 'screenshots_gb': 0.5}}))
        s.assertEqual(cc.load_caps(str(s.ag)), {'telemetry': 3 << 30, 'screenshots': 1 << 29})
        (s.ag / 'settings.json').write_text(json.dumps({'capture_caps': {'telemetry_gb': 1.5}}))
        s.assertEqual(cc.load_caps(str(s.ag)), {'telemetry': 3 << 29, 'screenshots': 1 << 29})

    def test_bad_values_fall_back(s):
        cc.MIN_GB = 0.1
        for bad in ({'telemetry_gb': -1, 'screenshots_gb': 'x'}, {'telemetry_gb': True, 'screenshots_gb': 0}, 'junk', None):
            (s.ag / 'settings.json').write_text(json.dumps({'capture_caps': bad})); s.assertEqual(cc.load_caps(str(s.ag)), {'telemetry': 2 << 30, 'screenshots': 1 << 30})
        (s.ag / 'settings.json').write_text('{ not json'); s.assertEqual(cc.load_caps(str(s.ag))['telemetry'], 2 << 30)

    def test_range_and_one_log_line(s):
        cc.MIN_GB = 0.1
        for bad in (0.05, 2000, float('inf'), float('nan'), 10 ** 400, 1e-12):
            (s.ag / 'settings.json').write_text('{"capture_caps": {"telemetry_gb": %s}}' % ('Infinity' if bad == float('inf') else 'NaN' if bad != bad else bad))
            s.lines.clear(); cc._WARNED.clear()
            s.assertEqual(cc.load_caps(str(s.ag), s.lines.append)['telemetry'], 2 << 30, bad)
            cc.load_caps(str(s.ag), s.lines.append); cc.load_caps(str(s.ag), s.lines.append); s.assertEqual(len(s.lines), 1, (bad, s.lines))
        (s.ag / 'settings.json').write_text('{"capture_caps": {"telemetry_gb": 0.1, "screenshots_gb": 1024}}')
        s.assertEqual(cc.load_caps(str(s.ag)), {'telemetry': int(0.1 * (1 << 30)), 'screenshots': 1024 << 30})

    def test_override_changes_what_is_pruned(s):
        s.put('telemetry/a.bin', 6 * MB, 9); s.put('telemetry/b.bin', 6 * MB, 8)
        s.assertEqual(s.run_enforce()['telemetry'], (0, 0))                                 # default 2 GB: nothing
        s.caps(10, 10); s.assertEqual(s.run_enforce()['telemetry'], (1, 6 * MB))            # 12 MB > 10 MB: target 9 MB: the older one goes, 6 MB left
        s.assertEqual(s.left('telemetry'), ['telemetry/b.bin'])


class TestPng(unittest.TestCase):
    def test_bmp_png_roundtrip_is_pixel_identical(s):
        for top_down in (True, False):
            bmp, rgb = bmp32(37, 11, top_down)
            w, h, got = pngio.decode_bmp(bmp); s.assertEqual((w, h, got), (37, 11, rgb))
            png = pngio.encode_png(w, h, got); s.assertEqual(pngio.decode_png(png), (37, 11, rgb))
            s.assertTrue(png.startswith(b'\x89PNG'))

    def test_24bit_bmp_with_row_padding(s):
        w, h = 5, 3; stride = (w * 3 + 3) // 4 * 4; rows = []; rgb = bytearray()
        for y in range(h):
            r = bytearray()
            for x in range(w): r += bytes((x * 9, y * 40, x + y)); rgb += bytes((x + y, y * 40, x * 9))
            rows.append(bytes(r) + b'\0' * (stride - w * 3))
        data = b''.join(rows[::-1])
        bmp = b'BM' + struct.pack('<IHHI', 54 + len(data), 0, 0, 54) + struct.pack('<IiiHHIIiiII', 40, w, h, 1, 24, 0, len(data), 0, 0, 0, 0) + data
        s.assertEqual(pngio.decode_bmp(bmp), (w, h, bytes(rgb)))

    def test_matches_pillow_when_present(s):
        try: from PIL import Image
        except ImportError: s.skipTest('Pillow not installed')
        import io
        bmp, rgb = bmp32(64, 48, True, 3)
        with Image.open(io.BytesIO(bmp)) as im: pil = im.convert('RGB').tobytes()
        s.assertEqual(pil, rgb)                                                         # our BMP decode == Pillow's
        png = pngio.encode_png(64, 48, rgb)
        with Image.open(io.BytesIO(png)) as im: s.assertEqual(im.convert('RGB').tobytes(), rgb)            # Pillow reads our PNG
        for opt in (False, True):                                                       # our PNG reader reads Pillow's (all filter types with optimize)
            buf = io.BytesIO(); Image.frombytes('RGB', (64, 48), rgb).save(buf, 'PNG', optimize=opt)
            s.assertEqual(pngio.decode_png(buf.getvalue()), (64, 48, rgb))
        buf = io.BytesIO(); Image.frombytes('RGB', (64, 48), rgb).convert('RGBA').save(buf, 'PNG'); s.assertEqual(pngio.decode_png(buf.getvalue()), (64, 48, rgb))

    def test_failed_write_leaves_bmp_and_no_tmp(s):
        with tempfile.TemporaryDirectory() as d:
            bmp, _ = bmp32(16, 8); p = os.path.join(d, 'a.bmp'); Path(p).write_bytes(bmp)
            real = pngio.decode_png
            pngio.decode_png = lambda b: (1, 1, b'\0\0\0')                       # the read-back does not match the source
            try: s.assertEqual(pngio.shot_to_png(p), (p, None))
            finally: pngio.decode_png = real
            s.assertEqual(os.listdir(d), ['a.bmp'])
            real_open = open
            def deny(path, mode='r', *a, **k):
                if str(path).endswith('.tmp') and 'w' in mode: raise OSError('disk full')
                return real_open(path, mode, *a, **k)
            import builtins; builtins.open = deny
            try: s.assertEqual(pngio.shot_to_png(p), (p, None))
            finally: builtins.open = real_open
            s.assertEqual(os.listdir(d), ['a.bmp'])

    def test_shot_to_png_file(s):
        with tempfile.TemporaryDirectory() as d:
            bmp, rgb = bmp32(40, 20); p = os.path.join(d, 'shot0001.bmp'); Path(p).write_bytes(bmp); os.chmod(p, stat.S_IREAD)
            png, n = pngio.shot_to_png(p)
            s.assertEqual((png, os.path.exists(p)), (os.path.join(d, 'shot0001.png'), False)); s.assertEqual(os.path.getsize(png), n)
            s.assertEqual(pngio.read_rgb(png), (40, 20, rgb)); s.assertEqual(os.listdir(d), ['shot0001.png'])
            s.assertEqual(pngio.read_rgb(png), pngio.decode_bmp(bmp))
            bad = os.path.join(d, 'junk.bmp'); Path(bad).write_bytes(b'BM' + bytes(4000))              # not a BMP we can read: left alone
            s.assertEqual(pngio.shot_to_png(bad), (bad, None)); s.assertTrue(os.path.exists(bad))
            q = os.path.join(d, 'inplace.png'); Path(q).write_bytes(bmp)                               # BMP bytes under a .png name: rewritten in place
            s.assertEqual(pngio.shot_to_png(q)[0], q); s.assertEqual(pngio.read_rgb(q), (40, 20, rgb))
            s.assertEqual(pngio.read_rgb(os.path.join(d, 'shot0001.png')), pngio.read_rgb(q))

    def test_png_is_smaller_for_a_screenshot_like_frame(s):
        w, h = 320, 180; rgb = bytes((x // 8 * 3 & 255) if c == 0 else (y // 6 * 5 & 255) if c == 1 else 90 for y in range(h) for x in range(w) for c in range(3))
        s.assertLess(len(pngio.encode_png(w, h, rgb)), len(rgb) // 3)


if __name__ == '__main__': unittest.main()
