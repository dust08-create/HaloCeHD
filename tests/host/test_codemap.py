"""Offline map integrity and navigation regression checks (Python stdlib only)."""
import copy
import json
from pathlib import Path
import subprocess
import shutil
import sys
import unittest
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools/ctx'))
import codemap
import codemap_html

REFCHECK_FIXTURES = {'src/map_fixture.c', 'src/map_fixture.asm', 'src/map_other.c'}


class CodeMap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        index = codemap.build_index(include_maps=False)
        cls.page = codemap_html.render(index)
        cls.source_js = codemap_html.source_script(index)
        cls.page_js = codemap_html.data_script(codemap_html.page_data(index, codemap.description_inventory(index), codemap.read_descriptions(ROOT), json.loads((ROOT/'docs/codemap/flow.json').read_text())))
        parser = codemap_html.MapParser()
        parser.feed(cls.page)
        cls.data = codemap_html.read_data(parser.blob, cls.page_js)
        cls.sources = json.loads(cls.source_js[len('window.CODEMAP_SOURCES='):-2])
        cls.bundle = tempfile.TemporaryDirectory(prefix='codemap-test-')
        cls.addClassCleanup(cls.bundle.cleanup)
        for name, text in [('map.html',cls.page),('source-data.js',cls.source_js),('map-data.js',cls.page_js)]:
            (Path(cls.bundle.name)/name).write_text(text)

    def test_fresh_complete_map(self):
        result = subprocess.run([sys.executable, str(ROOT / 'tools/ctx/codemap.py'), '--check'],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('codemap OK:', result.stdout)

    def test_actual_artifact_links_and_embedded_code(self):
        self.assertGreater(codemap_html.verify_html(self.page, self.source_js, self.page_js), len(self.data['records']))
        for row in self.data['records'].values():
            if row['kind'] == 'function':
                lines = self.sources[row['file']].splitlines()
                self.assertTrue(lines[row['line'] - 1:row['end']], row['id'])

    def altered_page(self, data):
        start = self.page.index('<script type="application/json" id="map-data">')
        start = self.page.index('>', start) + 1
        end = self.page.index('</script>', start)
        return self.page[:start] + json.dumps(data).replace('<', '\\u003c') + self.page[end:]

    def test_dead_data_arrow_is_rejected(self):
        data = copy.deepcopy(self.data)
        data['flow']['edges'][0]['to'] = 'missing-phase'
        with self.assertRaisesRegex(ValueError, 'dead map links'):
            codemap_html.verify_html(self.altered_page(data), self.source_js, self.page_js)

    def test_each_view_rejects_missing_symbols_even_when_collapsed(self):
        for kind in ('call','branch','memory','operation','unknown','chart'):
            data = copy.deepcopy(self.data)
            views = data['views']
            if kind == 'call': views['edges'][0]['target'] = 'missing-symbol'
            elif kind == 'branch':
                next(rows for rows in views['branches'].values() if rows)[0]['taken'].append('missing-symbol')
            elif kind == 'memory': views['memory'][0]['allocated'].append(dict(symbol='missing-symbol'))
            elif kind == 'operation': views['operations'][0]['buffers'].append('missing-symbol')
            elif kind=='unknown': views['unknown'][0]['symbol'] = 'missing-symbol'
            else: views['charts']['frame'][0]['entries'][0]['id']='missing-symbol'
            with self.subTest(view=kind), self.assertRaisesRegex(ValueError, 'dead map links.*missing-symbol'):
                codemap_html.verify_html(self.altered_page(data), self.source_js, self.page_js)

    @unittest.skipUnless(shutil.which('node'), 'Node not installed; static link check still runs')
    def test_headless_offline_navigation_and_controls(self):
        result = subprocess.run(['node', str(ROOT/'tools/ctx/views/verify.js'), self.bundle.name],
                                cwd=ROOT, capture_output=True, text=True, timeout=180)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        counts=json.loads(result.stdout)
        self.assertGreater(counts['states'],len(self.data['records']))
        self.assertGreater(counts['graphNodeLinks'],1000)
        print('codemap headless: '+json.dumps(counts,sort_keys=True))

    def test_truncated_function_source_is_rejected(self):
        data = copy.deepcopy(self.data)
        routine = next(r for r in data['records'].values() if r['kind'] == 'function')
        routine['end'] = len(self.sources[routine['file']].splitlines()) + 1
        with self.assertRaisesRegex(ValueError, 'missing/truncated source'):
            codemap_html.verify_html(self.altered_page(data), self.source_js, self.page_js)

    def test_build_guard_alternatives(self):
        self.assertTrue(codemap_html.expression('defined(TELEM) && !defined(PLAYTEST)', {'TELEM': 1}))
        self.assertFalse(codemap_html.expression('defined(TELEM) && !defined(PLAYTEST)', {'PLAYTEST': 1}))
        self.assertFalse(codemap_html.expression('SHD_RCV_SCIS || SHD_RCV_SKIP',
                                                {'SHD_RCV_SCIS': 0, 'SHD_RCV_SKIP': 0}))

    def test_description_placeholders_and_repeated_prose_are_rejected(self):
        row = dict(kind='buffer', owner_text='Keeps the latest picture for capture.',
                   agent_text='Storage: capture pointer; written after the copy completes.')
        self.assertEqual(codemap.description_errors({'sample': row}), [])
        placeholders = (
            'The specific effect and calling restrictions of this routine are not established.',
            'The meaning and update timing of this stored value or allocation are not established.',
        )
        for field in ('owner_text', 'agent_text'):
            for sentence in placeholders:
                with self.subTest(field=field, sentence=sentence):
                    bad = dict(row, **{field: 'unclear: '+sentence})
                    self.assertTrue(any('placeholder' in e for e in codemap.description_errors({'sample': bad})))
        for agent in (row['owner_text'], 'Contract: '+row['owner_text']+' Requires a live target.',
                      'contract: '+row['owner_text'].upper().replace(' ', '  ')):
            with self.subTest(agent=agent):
                bad = dict(row, agent_text=agent)
                self.assertTrue(any('repeats owner' in e for e in codemap.description_errors({'sample': bad})))

    def test_overview_length_boundary_and_symbol_links(self):
        row = dict(kind='buffer', owner_text='x' * 320, agent_text='Storage: test allocation.')
        self.assertEqual(codemap.description_errors({'sample': row}), [])
        row['owner_text'] += 'x'
        self.assertTrue(any('exceeds 320' in e for e in codemap.description_errors({'sample': row})))
        self.assertNotIn('>OVERVIEW</button>', self.page)
        self.assertNotIn('>CONTRACT</button>', self.page)
        self.assertIn("E('h3','Contract')", self.page)
        self.assertIn('h.append(link(id,r.title))', self.page)
        self.assertNotIn('Read this routine', self.page)

    def test_unclear_function_limit_is_three_percent_and_counts_rows_once(self):
        rows = {str(i): dict(kind='function', owner_text='Draws the current picture.',
                             agent_text='Entry: draw(target); writes the supplied target.') for i in range(100)}
        for i in range(3):
            rows[str(i)].update(owner_text='unclear: target selected through an absent runtime table.',
                                agent_text='unclear: caller data for that table is not in this fixture.')
        rows['buffer'] = dict(kind='buffer', owner_text='unclear: external layout absent.',
                              agent_text='Storage: external memory; no declaration in fixture.')
        self.assertEqual(codemap.description_errors(rows), [])
        rows['3']['agent_text'] = 'unclear: destination supplied by unavailable runtime configuration.'
        self.assertTrue(any('exceed 3%' in e for e in codemap.description_errors(rows)))

    def test_buffers_are_named_storage_not_registers_temporaries_or_calls(self):
        sources = {
            'src/map_fixture.c': '''static void *saved;
static void *buffer_ptr;
void allocate(void) {
    void *temporary = malloc(16);
    malloc(32);
    saved = malloc(64);
    saved = malloc(128);
    buffer_ptr = malloc(256);
}
void other_scope(void) { void *scratch = malloc(8); }
''',
            'src/map_other.c': '''void unrelated(void) {
    static char scratch[16];
}
''',
            'src/map_fixture.asm': '''named: dd 0
start:
    call salloc
    mov edi, eax
    call salloc
    mov [edi], eax
    call salloc
    mov [named], eax
    call salloc
    mov [named], eax
    ret
''',
        }
        index = codemap.build_index(ROOT, sources=sources, include_maps=False)
        resources = [(r['file'], r['name']) for r in index['resources']]
        self.assertEqual(set(resources), {('src/map_fixture.c', 'saved'),
                                         ('src/map_fixture.c', 'buffer_ptr'),
                                         ('src/map_other.c', 'scratch'),
                                         ('src/map_fixture.asm', 'named')})
        self.assertEqual(len(resources), len(set(resources)))
        allocations = [r for r in index['resources'] if r['kind'].startswith('allocation')]
        self.assertEqual(sorted(r['name'] for r in allocations), ['named', 'saved'])

    def test_allocation_result_cannot_cross_call_branch_or_return_register_overwrite(self):
        declarations = 'static void *saved;\n'
        for barrier in ('call unrelated', 'jmp elsewhere', 'mov eax, 0', 'ret'):
            with self.subTest(barrier=barrier):
                sources = {'src/map_fixture.c': declarations,
                           'src/map_fixture.asm': 'start:\n    call salloc\n    '+barrier+'\n    mov [OCC_saved], eax\n'}
                index = codemap.build_index(ROOT, sources=sources, include_maps=False)
                self.assertFalse([r for r in index['resources'] if r['kind'].startswith('allocation')])


if __name__ == '__main__':
    unittest.main()
