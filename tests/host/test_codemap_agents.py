"""Agent rendering, compact evidence and offline boundary regression tests."""
import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tools/ctx'))
import codemap
import codemap_html
import pack
import refcheck

REFCHECK_FIXTURES = {'src/fixture.c', 'docs/guide.md', 'codemap/map-typo.html', 'codemap/map.html'}
from views.cards import markdown_card
from views.hooks import derive, read_hooks, table
from views.shape import capture, read_sizes, write_sizes
from views.units import human, size


class AgentFacts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index=codemap.build_index(include_maps=False)
        cls.data=codemap_html.page_data(cls.index,codemap.description_inventory(cls.index),codemap.read_descriptions(ROOT),json.loads((ROOT/'docs/codemap/flow.json').read_text()))

    def test_binary_units_and_exact_titles(self):
        for n,expected in [(725,'725 B'),(140288,'137 KB'),(44564480,'42.5 MB'),(-140288,'-137 KB'),(0,'0 B')]:
            self.assertEqual(human(n),expected)
            self.assertIn('title="%d bytes"'%n,size(n))

    def test_size_table_round_trip_keeps_partitions_and_row_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'docs/codemap').mkdir(parents=True)
            measured=read_sizes(ROOT);write_sizes(root,measured)
            again=read_sizes(root)
            self.assertEqual(measured,again)
            evidence=(root/'docs/codemap/sizes.tsv').read_text().splitlines()
            for b in again['builds'].values():
                self.assertEqual(sum(s['bytes'] for s in b['spans']),b['used'])
                for span in b['spans']:
                    line=evidence[span['line']-1]
                    self.assertIn(span['name'],line)

    def test_capture_reads_builds_and_writes_only_compact_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for d in ('builds','docs/modules','docs/codemap'): (root/d).mkdir(parents=True)
            (root/'docs/modules/modules.json').write_text(json.dumps({'fixture':['src/fixture.*']}))
            idx=dict(root=root, symbols=[dict(name='unit',file='src/fixture.c')],globals=[],files={'src/fixture.c':dict(text='void unit(void) {}')})
            for suffix,flavour in [('r','release'),('p','playtest'),('','telem'),('s','study'),('pta','ptagent')]:
                stem=root/('builds/test'+suffix)
                stem.with_suffix('.json').write_text(json.dumps(dict(flags={'flavour':flavour},cave_used=32,cave_size=64,asm_used=8,occ_size=16,commit='fixture')))
                stem.with_suffix('.map').write_text('00000010  OCC_OFF\nSection .text\n00000000 003B5000 unit\n')
                stem.with_suffix('.nm').write_text('003b5010 T unit\n')
            capture(idx,'test')
            measured=read_sizes(root)
            self.assertEqual(set(measured['builds']),{'release','playtest','telem','study','ptagent'})
            self.assertEqual(list((root/'docs/codemap').iterdir()),[root/'docs/codemap/sizes.tsv'])
            self.assertEqual(sum(s['bytes'] for s in measured['builds']['release']['spans']),32)

    def test_cards_are_small_complete_renderings_and_can_add_contract(self):
        for module in self.data['shape']['modules']:
            text=markdown_card(self.data,module)
            self.assertLess(len(text),6000,module)
            self.assertEqual(text,(ROOT/('docs/codemap/cards/'+module+'.md')).read_text())
        text=markdown_card(self.data,'shadows','shd_walk_begin')
        for marker in ('## Contract: shd_walk_begin','- Callers:','- Callees:','shd_S','64 B'):
            self.assertIn(marker,text)
        self.assertNotEqual(text,markdown_card(self.data,'shadows'))

    def test_offline_hooks_keep_paths_and_detect_tree_change(self):
        rows=read_hooks(ROOT)
        # The check must not even try to open the local export.
        original=Path.open
        def restricted(path,*args,**kwargs):
            self.assertNotIn('re/export',str(path))
            return original(path,*args,**kwargs)
        with patch.object(Path,'open',restricted):
            self.assertEqual(table(derive(self.index,self.data)),table(rows))
        changed=json.loads(json.dumps(self.data))
        changed['flow']['phases'][0]['id']='new-setup'
        self.assertNotEqual(table(derive(self.index,changed)),table(rows))
        self.assertTrue(any(r['stock_path'] for r in rows))
        self.assertTrue(all(len(r['stock_path'].split(' -> '))<=4 for r in rows))
        self.assertEqual(len([r for r in rows if r['module']=='shadows']),4)

    def test_module_pack_keeps_cards_and_invariants_without_legacy_excerpts(self):
        text=pack.build_pack('Review shadows.',module_names=['shadows','shadows'])
        self.assertIn((ROOT/'docs/INVARIANTS.md').read_text(),text)
        self.assertIn((ROOT/'docs/codemap/cards/shadows.md').read_text(),text)
        self.assertEqual(text.count('# shadows\n'),1)
        self.assertNotIn('HELPERS /',text)
        with self.assertRaisesRegex(ValueError,'budget'):
            pack.build_pack('Review shadows.',max_tokens=20,module_names=['shadows'])

    def test_refcheck_allows_only_the_known_generated_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'docs').mkdir()
            (root/'docs/guide.md').write_text('[map](codemap/map.html)\n[typo](codemap/map-typo.html)\n')
            self.assertEqual(refcheck.check(root),[('docs/guide.md',2,'codemap/map-typo.html')])

    def test_source_serialization_is_independent_of_directory_order(self):
        original=Path.glob
        def reverse(path,pattern): return iter(reversed(list(original(path,pattern))))
        expected=codemap_html.source_script(self.index)
        with patch.object(Path,'glob',reverse):
            self.assertEqual(codemap_html.source_script(self.index),expected)
