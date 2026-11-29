"""Reference checking against temporary authored trees, including failing CLI status."""
import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools/ctx'))
import refcheck

# All are virtual paths used to test resolution and intentional absence.
REFCHECK_FIXTURES = {
    'docs/guide.md', 'docs/missing.md', 'src/missing.c', 'src/ok.c', 'src/parts/ok.h',
    'parts/ok.h', 'decoder.md', 'docs/sub/note.md', '../guide.md', 'missing.md',
    'docs/codemap/snapshot.md', 'tools/sample.py', 'fixtures/made.md',
    'docs/not-a-fixture.md', 'src/absent.c', 'odd/nested/missing.md',
    'codemap/map-typo.html', 'codemap/map.html',
}


class ReferenceCheck(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_resolution_and_missing_locations(self):
        self.put('src/ok.c', '#include "parts/ok.h"\n')
        self.put('src/parts/ok.h', '/* interface */\n')
        self.put('docs/guide.md', '# Guide\n')
        self.put('docs/sub/note.md', '[Guide](../guide.md#section) and `src/ok.c:1`.\n')
        self.put('README.md', '`docs/guide.md`\n`docs/missing.md` and src/missing.c:7\n')
        self.assertEqual(refcheck.check(self.root), [
            ('README.md', 2, 'docs/missing.md'), ('README.md', 2, 'src/missing.c')])
        self.put('docs/missing.md', '# Found\n')
        self.put('src/missing.c', '/* found */\n')
        self.assertEqual(refcheck.check(self.root), [])

    def test_unfamiliar_nested_path_and_bare_document(self):
        self.put('README.md', 'odd/nested/missing.md and missing.md\n')
        self.assertEqual(refcheck.check(self.root), [
            ('README.md', 1, 'missing.md'), ('README.md', 1, 'odd/nested/missing.md')])

    def test_explicit_non_repository_references(self):
        self.put('README.md', '\n'.join([
            'https://example.invalid/docs/missing.md',
            '/opt/local/docs/missing.md',
            'C:\\local\\missing.md',
            '`builds/output.json`, `telemetry/output.json`, `docs/modules/*.md`',
            '[section](#section)',
        ]))
        self.put('docs/codemap/snapshot.md', '`src/absent.c`\n')
        self.assertEqual(refcheck.check(self.root), [])

    def test_fixtures_do_not_hide_unrelated_missing_references(self):
        self.put('tools/sample.py', "self.put('fixtures/made.md', '# Fixture\\n')\n"
                 "reference = 'fixtures/made.md'\n"
                 "reference = 'docs/not-a-fixture.md'\n"
                 "(root / 'README.md').write_text('src/absent.c')\n")
        self.assertEqual(refcheck.check(self.root), [
            ('tools/sample.py', 3, 'docs/not-a-fixture.md'),
            ('tools/sample.py', 4, 'src/absent.c')])

    def test_python_attributes_are_not_filenames_and_cli_exit_status(self):
        self.put('tools/sample.py', 'decoder.md = None\n')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(refcheck.main([str(self.root)]), 0)
        self.assertEqual(output.getvalue(), '0 dangling references\n')
        self.put('README.md', '[missing](docs/missing.md)\n')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(refcheck.main([str(self.root)]), 1)
        self.assertIn('README.md:1: docs/missing.md', output.getvalue())
        self.assertTrue(output.getvalue().endswith('1 dangling references\n'))

    def test_refcheck_allows_only_the_known_generated_bundle(self):
        # moved from the retired test_codemap_agents.py: the git-ignored offline map bundle is the one allowance
        (self.root/'docs').mkdir()
        (self.root/'docs/guide.md').write_text('[map](codemap/map.html)\n[typo](codemap/map-typo.html)\n')
        self.assertEqual(refcheck.check(self.root), [('docs/guide.md', 2, 'codemap/map-typo.html')])


if __name__ == '__main__':
    unittest.main()
