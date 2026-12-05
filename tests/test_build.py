"""build_all reuse / level forwarding and the CLIs' level check (no hardware). The build.py and build_c.py cases are
Rust since 048h (gate/crates/build: flavour.rs, cmod.rs, cli.rs tests)."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import build_all


class BuildTests(unittest.TestCase):
    def test_reuse_refuses_different_optimization(self):
        with tempfile.TemporaryDirectory() as t, patch.object(build_all, 'ROOT', t):
            directory = Path(t) / 'builds'; directory.mkdir()
            (directory / 't125r-o3.xbe').touch()
            manifest = {'commit': 'head', 'dirty': False, 'flags': {'flavour': 'release', 'opt': 'O2'}}
            (directory / 't125r-o3.json').write_text(json.dumps(manifest))
            with patch.object(build_all, 'run_build') as run:
                nums, error = build_all.branch_flavour('r', 'release', [], 't125r-o3', 'head', False, 'O3')
                self.assertIsNone(nums)
                self.assertIn('optimization', error)
                run.assert_not_called()

    def test_reuse_accepts_same_level_and_legacy_o2(self):
        for opt in (None, 'O2', 'Os', 'O3'):
            with self.subTest(opt=opt), tempfile.TemporaryDirectory() as t, patch.object(build_all, 'ROOT', t):
                directory = Path(t) / 'builds'; directory.mkdir()
                (directory / 't125.xbe').touch()
                flags = {'flavour': 'release'}
                if opt: flags['opt'] = opt
                manifest = {'commit': 'head', 'dirty': False, 'flags': flags, 'cave_used': 1,
                            'cave_size': 0x66000, 'asm_used': 1, 'occ_size': 1}
                (directory / 't125.json').write_text(json.dumps(manifest))
                nums, note = build_all.branch_flavour('r', 'release', [], 't125', 'head', False, opt)
                self.assertEqual(note, 'reused')
                self.assertEqual(nums['cave_used'], 1)

    def test_build_all_forwards_level(self):
        with tempfile.TemporaryDirectory() as t, patch.object(build_all, 'ROOT', t):
            with patch.object(build_all, 'run_build', return_value=({'cave_used': 1}, '')) as run:
                build_all.branch_flavour('r', 'release', [], 't125r-os', 'head', False, 'Os')
                self.assertEqual(run.call_args.kwargs['extra'], ['--opt', 'Os'])

    def test_scratch_builds_dirty_never_reuses_and_overwrites(self):
        """#253: --scratch (mutation tests): an existing same-commit clean build of the tag is NOT reused, the build gets --dirty and --force"""
        with tempfile.TemporaryDirectory() as t, patch.object(build_all, 'ROOT', t):
            directory = Path(t) / 'builds'; directory.mkdir(); (directory / 't253.xbe').touch()
            manifest = {'commit': 'head', 'dirty': False, 'flags': {'flavour': 'release'}, 'cave_used': 1, 'cave_size': 2, 'asm_used': 1, 'occ_size': 1}
            (directory / 't253.json').write_text(json.dumps(manifest))
            with patch.object(build_all, 'run_build', return_value=({'cave_used': 7}, '')) as run:
                nums, note = build_all.branch_flavour('r', 'release', [], 't253', 'head', False, None, True)
                self.assertEqual(nums['cave_used'], 7); self.assertNotEqual(note, 'reused')
                self.assertTrue(run.call_args.kwargs['force']); self.assertEqual(run.call_args.kwargs['extra'], ['--dirty'])

    def test_dirty_tree_builds_the_head_snapshot_unless_scratch(self):
        """#253 / #347: build_all's own main(): a dirty tree is no longer refused (D-proc-113: it builds the snapshot of HEAD, tests/host/test_cpu_slots.py
        checks the snapshot itself); --scratch builds the dirty tree and takes no snapshot (branch_flavour gets scratch=True)"""
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / 'builds').mkdir()
            real = build_all.git
            git = lambda *a, **k: ' M tools/hw.py' if a[:1] == ('status',) else real(*a, **k)
            for scratch in (False, True):
                argv = ['build_all.py', 't253x', '--flavours', 'r'] + (['--scratch'] if scratch else [])
                with patch.object(sys, 'argv', argv), patch.object(build_all, 'ROOT', t), patch.object(build_all, 'git', git),                         patch.object(build_all, 'snapshot') as snap,                         patch.object(build_all, 'branch_flavour', return_value=(None, 'stub: the build is not the claim')) as bf,                         patch.object(build_all, 'base_numbers', return_value=({}, t)):
                    with self.assertRaises(SystemExit) as end: build_all.main()
                    self.assertEqual(end.exception.code, 1)                      # (exit 1: the stubbed build "failed"; it was asked for)
                    self.assertEqual(bf.call_args.args[-1], scratch)
                    self.assertEqual(snap.called, not scratch)

    def test_empty_string_argument_is_refused(self):
        """#253: an empty flavour list, tag or option value used to fall back to the default (telem); now it is an error before anything is built"""
        for argv in (['t253', '--flavours', ''], ['', ], ['t253', '--opt', '']):
            result = subprocess.run([sys.executable, str(ROOT / 'tools' / 'build_all.py'), *argv], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, argv); self.assertIn('empty string', result.stderr)

    def test_cli_rejects_unknown_level(self):
        for script, positional in (('build.py', ['t125']), ('build_all.py', ['t125']), ('check_isa.py', [])):
            result = subprocess.run([sys.executable, str(ROOT / 'tools' / script), *positional, '--opt', 'O4'],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('invalid choice', result.stderr)

    def test_isa_reports_offending_instruction(self):
        with tempfile.TemporaryDirectory() as t:
            source = Path(t) / 'bad.asm'
            source.write_text('bits 32\norg 0x3b5000\npshufd xmm0, xmm0, 0\n')
            result = subprocess.run([sys.executable, str(ROOT / 'tools' / 'check_isa.py'), str(source), '--opt', 'O2'],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn('NOT PENTIUM III: 0x3b5000 pshufd', result.stdout)
            self.assertIn('-> FAIL', result.stdout)


if __name__ == '__main__': unittest.main()
