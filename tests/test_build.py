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
