"""#462: hw._local maps every relative local= under this checkout (data_dir(), like mod/... through modrel()), never a new folder at the project root, and the
toolchain search in sysutil no longer names C:\\h720. The real _local, modrel and sysutil.tool run; only the agent dir and HW_DATA_DIR point at a temp project."""
import inspect
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import hw
import sysutil


class LocalPath(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup)
        s.proj = os.path.realpath(s.tmp.name); s.mod = os.path.join(s.proj, 'HaloCeHD')
        os.makedirs(s.mod); os.makedirs(os.path.join(s.proj, 'agent'))
        saved_ag = hw.AG; env = os.environ.get('HW_DATA_DIR')
        hw.AG = os.path.join(s.proj, 'agent'); os.environ['HW_DATA_DIR'] = s.mod
        def undo():
            hw.AG = saved_ag
            os.environ.pop('HW_DATA_DIR') if env is None else os.environ.__setitem__('HW_DATA_DIR', env)
        s.addCleanup(undo)

    def check(s, given, want_rel):
        rel, here = hw._local(given)
        s.assertEqual(rel, want_rel)
        s.assertEqual(os.path.realpath(here), os.path.realpath(os.path.join(s.proj, *want_rel.split('/'))))
        s.assertTrue(os.path.realpath(here).startswith(os.path.realpath(s.mod) + os.sep))

    def test_mod_unchanged(s): s.check('mod/x', 'HaloCeHD/x')
    def test_telemetry_under_checkout(s): s.check('telemetry/x', 'HaloCeHD/telemetry/x')
    def test_bare_name_under_checkout(s): s.check('x.bin', 'HaloCeHD/telemetry/x.bin')
    def test_nested_bare_path(s): s.check('scenes/a.bin', 'HaloCeHD/telemetry/scenes/a.bin')
    def test_backslashes(s): s.check('telemetry\\console\\x.flg', 'HaloCeHD/telemetry/console/x.flg')

    def test_nothing_at_project_root(s):
        for g in ('telemetry/x', 'x.bin', 'mod/x'):
            s.assertFalse(os.path.relpath(hw._local(g)[1], s.proj).startswith('telemetry'))

    def test_only_mod_or_telemetry(s):
        # bare and telemetry/ names land only inside the checkout's telemetry/ (gitignored); mod/... is the caller's explicit choice of the checkout
        for g in ('telemetry/x', 'x.bin', 'scenes/a.bin', 'a/b/c'):
            top = os.path.relpath(hw._local(g)[1], s.mod).replace(os.sep, '/').split('/')
            s.assertEqual(top[0], 'telemetry', g)
        s.assertTrue(hw._local('mod/x')[0].startswith('HaloCeHD/'))

    def test_refused(s):
        for bad in (os.path.join(s.proj, 'x.bin'), '/etc/x', 'C:/x', 'telemetry/../x', '../x', 'mod/../../x'):
            with s.assertRaises(hw.HwError, msg=bad): hw._local(bad)


class ToolchainSearch(unittest.TestCase):
    def test_no_h720_fallback(s):
        s.assertNotIn('h720', inspect.getsource(sysutil.tool).lower().replace('h720_', ''))

    def test_search_does_not_probe_h720(s):
        seen = []
        real = os.path.isfile
        def spy(p): seen.append(str(p)); return real(p)
        old_win = sysutil.WIN; os.path.isfile = spy; sysutil.WIN = True
        try: sysutil.tool('cc')
        finally: os.path.isfile = real; sysutil.WIN = old_win
        s.assertTrue(seen)  # the real search ran
        s.assertFalse([p for p in seen if p.lower().startswith('c:\\h720') or 'c:/h720' in p.lower()])


if __name__ == '__main__':
    unittest.main()
