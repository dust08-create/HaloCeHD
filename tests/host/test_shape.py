"""Shape gates protect measured evidence and authored technique anchors."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tools/ctx'))
import codemap
import codemap_html
from views.shape import attribution_errors, validate_figures, read_sizes


class ShapeEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index=codemap.build_index(include_maps=False)
        cls.modules=json.loads((ROOT/'docs/modules/modules.json').read_text())
        cls.measured=read_sizes(ROOT)
        cls.figures={m:json.loads((ROOT/('docs/codemap/figures/'+m+'.json')).read_text()) for m in cls.modules}

    def test_measured_partition_and_coverage(self):
        self.assertEqual(attribution_errors(self.measured,self.modules),[])
        b=self.measured['builds']['release']
        self.assertEqual(sum(s['bytes'] for s in b['spans']),439520)
        self.assertEqual(b['capacity'],442368)
        self.assertTrue(all((ROOT/s['evidence']).is_file() for s in b['spans']))

    def test_coverage_gate_fails_below_ninety_percent(self):
        measured=copy.deepcopy(self.measured)
        for span in measured['builds']['release']['spans']:
            if span['module']=='culler':span['module']='unattributed'
        self.assertIn('release attribution coverage below 90%',attribution_errors(measured,self.modules))

    def test_overlapping_or_missing_bytes_fail(self):
        measured=copy.deepcopy(self.measured)
        measured['builds']['release']['spans'][0]['bytes']+=1
        self.assertTrue(any('partition' in e for e in attribution_errors(measured,self.modules)))

    def test_all_figure_claims_have_current_source_anchors(self):
        self.assertEqual(validate_figures(self.index,self.figures),[])
        for module,spec in self.figures.items():
            if spec.get('skip'):
                self.assertIn(module,('stock','hal'))
            else:
                self.assertTrue(any(f['kind']=='pipeline' for f in spec['figures']),module)
                self.assertTrue(any(f['kind']=='comparison' for f in spec['figures']),module)

    def test_deleted_symbol_or_address_in_a_figure_fails(self):
        for key,value in [('symbol','not_a_real_shape_symbol'),('address','0xDEADBEEF')]:
            figures=copy.deepcopy(self.figures)
            figures['shadows']['figures'][0]['nodes'][0]['citations'][0][key]=value
            with self.subTest(key=key):self.assertTrue(validate_figures(self.index,figures))

    def test_changed_caption_evidence_fails(self):
        figures=copy.deepcopy(self.figures)
        figures['memory']['figures'][0]['citations'][0]['text']='a deleted source line'
        self.assertTrue(validate_figures(self.index,figures))

    def test_external_payload_is_local_and_digest_checked(self):
        page=codemap_html.render(self.index)
        parser=codemap_html.MapParser();parser.feed(page)
        self.assertLess(len(page.encode()),1_000_000)
        self.assertEqual(json.loads(parser.blob)['external'],'map-data.js')
        with self.assertRaisesRegex(ValueError,'digest'):
            codemap_html.read_data(parser.blob,'window.CODEMAP_DATA={};\n')

    def page_js(self):
        return codemap_html.data_script(codemap_html.page_data(self.index, codemap.description_inventory(self.index), codemap.read_descriptions(ROOT), json.loads((ROOT/'docs/codemap/flow.json').read_text())))

    def test_missing_module_shape_fails(self):
        page=codemap_html.render(self.index)
        parser=codemap_html.MapParser();parser.feed(page)
        data=codemap_html.read_data(parser.blob, self.page_js())
        data['shape']['modules'].pop('shadows')
        altered=page.replace(parser.blob,json.dumps(data).replace('<','\\u003c'))
        with self.assertRaisesRegex(ValueError,'no shape data'):
            codemap_html.verify_html(altered, codemap_html.source_script(self.index), self.page_js())


if __name__=='__main__':unittest.main()
