"""Targeted compiler-level, tag isolation and manifest regression tests (no hardware)."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import build
import build_all
import build_c


class BuildTests(unittest.TestCase):
    def test_default_compiler_flags_unchanged(self):
        with patch.object(build_c, 'COPT', '-O2'), patch.object(build_c, 'CEXTRA', []):
            self.assertEqual(build_c.cflags(), build_c.CFLAGS)
            self.assertEqual(build.optimization(), 'O2')
            self.assertEqual(build.opt_tag('t125', None), 't125')

    def test_explicit_level_wins_and_keeps_p3_flags(self):
        with patch.object(build_c, 'COPT', '-Os'), patch.object(build_c, 'CEXTRA', ['-O1', '-g']):
            for opt in build.OPT_LEVELS:
                flags = build_c.cflags(opt)
                self.assertEqual([f for f in flags if f.startswith('-O')], ['-' + opt])
                for flag in ('-march=pentium3', '-mtune=pentium3', '-msse', '-mno-sse2', '-g'):
                    self.assertIn(flag, flags)
                self.assertEqual(build.optimization(opt), opt)

    def test_legacy_environment_level_is_resolved(self):
        with patch.object(build_c, 'COPT', '-O3'):
            self.assertEqual(build.optimization(), 'O3')

    def test_tags_are_unique_idempotent_and_keep_pta(self):
        for opt in build.OPT_LEVELS:
            tag = build.opt_tag('t125pta', opt)
            self.assertEqual(tag, 't125pta-' + opt.lower())
            self.assertEqual(build.opt_tag(tag, opt), tag)
        for opt in (None, 'O2', 'Os'):
            with self.assertRaises(ValueError): build.opt_tag('t125-o3', opt)

    def test_caves_only_grow_at_o3_and_release_fits_checked_limit(self):
        for name, size in build.CAVE_SIZES.items():
            self.assertEqual(build.cave_size(name, 'O2'), size)
            self.assertEqual(build.cave_size(name, 'Os'), size)
            self.assertGreater(build.cave_size(name, 'O3'), size)
            self.assertEqual(build.cave_size(name, 'O3') % 4096, 0)
        self.assertLessEqual(build.ORG + build.cave_size('release', 'O3'), build.HW_IMAGE_END)

    def test_manifest_isa_flags_include_level_and_flavour(self):
        manifest = {'cave_size': 0xB1000, 'flags': {'telem': True, 'study': True, 'opt': 'O3'}}
        self.assertEqual(build.isa_flags(manifest), ['--telem', '--study', '--opt', 'O3', '--cave-size', '0xb1000'])
        self.assertEqual(build.isa_flags({'cave_size': 0x66000}), ['--opt', 'O2', '--cave-size', '0x66000'])

    def test_owner_test_flag_and_tags(self):
        # task 215 F6: the owner pad switches only in owner-test builds (a dev flavour, tag ending in 'o' before the flavour suffix)
        manifest = {'cave_size': 0x77000, 'flags': {'playtest': True, 'owner_test': True}}
        self.assertEqual(build.isa_flags(manifest), ['--playtest', '--owner-test', '--opt', 'O2', '--cave-size', '0x77000'])
        for tag in ('t215co', 't215cop', 't215cos', 't215copta', 't215co-o3'):
            self.assertTrue(build.OWNER_TAG.search(tag), tag)
        for tag in ('t215c', 't215cp', 't215cr', 't215cpta', 't215c-os', 't215cp-o2'):
            self.assertFalse(build.OWNER_TAG.search(tag), tag)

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
            with self.subTest(opt=opt), tempfile.TemporaryDirectory() as t, patch.object(build_all, 'ROOT', t), patch.object(build_c, 'COPT', '-O2'):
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
