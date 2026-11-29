#!/usr/bin/env python3
"""Task 087: offline synthetic-tree tests. Run python3 -m unittest discover -s tests/host -p test_ctx_tools.py."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools/ctx'))
import ask
import codemap
import codemap_html
import pack
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[2]


# Paths intentionally absent from the synthetic checkout for citation/retrieval rejection.
REFCHECK_FIXTURES = {'TASK.md', 'pack.md', 'src/gone.c', '../../escape.txt', 'tools/nope/gone.py'}


class ContextTools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.put('src/main.c', '''/* Synthetic frame render module. */
#define HIDDEN static
static unsigned char ring[16], spare[32];
static unsigned char staging[64] __attribute__((aligned(8)));
struct header { unsigned data; };
#ifdef TELEM
static int alpha(int x)
{
    static unsigned char local_cache[4] = {0,1,2,3};
    ring[0] = (unsigned char)x;
    spare[0] += ring[1];
    return beta(x);
}
#else
static int alpha(int x) { return x; }
#endif
void parent(void) { alpha(3); }
void alloc_boot(void)
{
    void *arena;
    arena = MmAllocateContiguousMemoryEx(4096 * 2, 0, 0xffff, 4096, 4);
}
static int one(int x) { return x + 1; }
static int two(int x) { return x + 1; }
static int text_a(void) { return consume("abcd"); }
static int text_b(void) { return consume("efgh"); }
HIDDEN int hidden(void) { return 0; }
#ifdef TELEM
#include "helper.c"
#endif
''')
        self.put('src/helper.c', '''/* GPU push helper module. */
#define GOR_SEAM 4
static int beta(int x) { gown_begin(GOR_SEAM); return grandchild(x); }
static int grandchild(int x) { return x * 2; }
''')
        self.put('src/other.c', 'static int beta(int x) { return x - 3; }\n')
        self.put('src/asm/40_gpu_timing.asm', '''; Frame timing and hook entries
GM_WB equ 0
GM_POST equ 22
GM_SCOPEA equ 23
GM_SCOPEB equ 24
GM_PRESENT equ 25
gm_post:
    push dword GM_POST
    mov eax, [OCC_ring]
    mov [OCC_spare], eax
    inc dword [asm_ring]
    lea ecx, [staging]
    call OCC_parent
    mov eax, [map_pool]
    ret
GM_THUNK gm_wb, GM_WB, 0x800e0
asm_ring: times 8 dd 0
asm_header:
    dd 0, 0
    dd 0, 0
bare_ring resb 128
''')
        self.put('src/asm/11_patch_table.asm', '''; Runtime hooks
    PATCH_D32 0x12345, 0, gm_post - (0x12344 + 5)
''')
        self.put('builds/test.map', '''-- Symbols
00000000 00400000 OCC_ring
00000010 00400010 OCC_parent
00000020 00400020 map_pool
''')
        self.put('docs/modules/memory.md', '''# Render target reuse

## 1. The machinery
At POST `gm_post` executes, with `alpha`, `parent` and `seam_post` before HUD.
The scene view aliases the live backbuffer. Never sum aliased memory.

## 2. The map
| id / case | globals | size | memory | written | read | valid | active |
|---|---|---|---|---|---|---|---|
| quarter | target | 320x180 | 230 KB | POST | parent | POST to HUD | all |

## 3. Reuse verdicts
Reuse quarter as contrast target only after its last reader.
''')
        self.index = codemap.build_index(self.root)

    def put(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def sym(self, name, file='src/main.c'):
        return next(s for s in self.index['symbols'] if s['name']==name and s['file']==file)

    def test_functions_bodies_locations_and_static_visibility(self):
        first = self.sym('alpha')
        self.assertEqual(first['line'], 7)
        self.assertNotIn('MmAllocate', first['body'])
        self.assertFalse(self.sym('hidden')['exported'])
        edge = (codemap.symbol_key(first),codemap.symbol_key(self.sym('beta','src/helper.c')))
        self.assertIn(edge,self.index['calls'])
        self.assertNotIn((edge[0],codemap.symbol_key(self.sym('beta','src/other.c'))),self.index['calls'])
        self.assertIn('TELEM',self.sym('beta','src/helper.c')['flavour'])

    def test_arrays_attributes_local_statics_and_struct_exclusion(self):
        globs = {g['name']:g for g in self.index['globals']}
        self.assertEqual(globs['staging']['dims'],['64'])
        self.assertEqual(globs['local_cache']['dims'],['4'])
        self.assertNotIn('header',globs)
        self.assertIn('ring',self.sym('alpha')['writes'])
        self.assertIn('spare',self.sym('alpha')['reads'])
        self.assertEqual(globs['ring']['maps'],['builds/test.map:2'])

    def test_asm_operands_data_and_map_only_symbol(self):
        gm = self.sym('gm_post','src/asm/40_gpu_timing.asm')
        self.assertIn('ring',gm['reads']); self.assertIn('spare',gm['writes'])
        self.assertIn('asm_ring',gm['reads']); self.assertIn('asm_ring',gm['writes'])
        self.assertNotIn('staging',gm['reads'])
        self.assertIn('map_pool',gm['reads'])
        glob = {g['name']:g for g in self.index['globals']}
        self.assertIn('+',glob['asm_header']['size'])
        self.assertEqual(glob['bare_ring']['dims'],['128'])
        self.assertIn('gm_wb',self.index['by_name'])

    def test_asm_numeric_imports_size_hints_and_surface_creation(self):
        self.put('src/asm/alloc.asm', """; Boot buffers
boot_alloc:
    mov esi, POOL_BYTES
    push 4
    push esi
    FR_KCALL call, 0x1D66A0, fr_pool_alloc
    mov [OCC_ring], eax
    ret
surface_alloc:
    push 0x12
    push 1
    push 1
    mov eax, [max_h]
    shr eax, 1
    push eax
    mov eax, [max_w]
    shr eax, 1
    push eax
    call D3D_CREATETEX
    ret
""")
        ix = codemap.build_index(self.root)
        alloc = next(r for r in ix['resources'] if r['name']=='OCC_ring')
        self.assertEqual(alloc['size'],'POOL_BYTES')
        self.assertTrue(any('gm_post' in reader for reader in alloc['readers']))
        surface = next(r for r in ix['resources'] if r['kind']=='allocation via D3D_CREATETEX')
        self.assertIn('[max_w] >> 1',surface['size'])
        self.assertIn('[max_h] >> 1',surface['size'])

    def test_preprocessor_continuations_alternative_braces_and_same_line_functions(self):
        self.put('src/macros.c', '/* Macro parser */\n#define FLOW(x) do { \\\n x; \\\n} while (0)\n'
                 'int before(void) { return 0; } int same_line(void) { return before(); }\n'
                 'int branch(int x) {\n#ifdef TELEM\n if (x) {\n#else\n if (!x) {\n#endif\n x++; } return x; }\n'
                 'int after(void) { return branch(1); }\n')
        ix = codemap.build_index(self.root)
        names = {s['name'] for s in ix['symbols'] if s['file']=='src/macros.c'}
        self.assertEqual(names,{'before','same_line','branch','after'})
        ss = {s['name']:s for s in ix['symbols'] if s['file']=='src/macros.c'}
        self.assertIn((codemap.symbol_key(ss['same_line']),codemap.symbol_key(ss['before'])),ix['calls'])
        self.assertIn((codemap.symbol_key(ss['after']),codemap.symbol_key(ss['branch'])),ix['calls'])

    def test_allocation_document_resources_and_accesses(self):
        alloc = next(r for r in self.index['resources'] if r['kind'].startswith('allocation'))
        self.assertEqual(alloc['name'],'arena')
        self.assertEqual(alloc['size'],'4096 * 2')
        line = (self.root/alloc['file']).read_text().splitlines()[alloc['line']-1]
        self.assertIn('MmAllocateContiguous',line)
        quarter = next(r for r in self.index['resources'] if r['name']=='quarter')
        self.assertIn('230 KB',quarter['size'])
        ring = next(r for r in self.index['resources'] if r['name']=='ring')
        spare = next(r for r in self.index['resources'] if r['name']=='spare')
        self.assertTrue(any('gm_post' in r for r in ring['readers']))
        self.assertFalse(any('gm_post' in r for r in spare['readers']))

    def test_phase_and_region_are_separate(self):
        beta = self.sym('beta','src/helper.c')
        self.assertIn('GM_POST',beta['phases'])
        self.assertEqual(beta['regions'],['GOR_SEAM'])
        self.assertEqual(self.index['hooks'][0]['site'],'0x12345')

    def test_pack_budget_citations_and_one_hop(self):
        text = pack.build_pack('alpha', self.root,6000,index=self.index)
        for expected in ('## code','## helpers','## modules','src/main.c:7','## resources','## design'):
            self.assertIn(expected,text)
        self.assertIn('return grandchild(x)',text)  # beta body included as one-hop callee
        self.assertNotIn('static int grandchild(int x)',text)  # second hop not expanded
        for budget in (1,8,100,500,6000):
            result = pack.build_pack('alpha '+('word '*1000),self.root,budget,index=self.index)
            self.assertLessEqual(len(result),4*budget)
        self.assertEqual(text,pack.build_pack('alpha',self.root,6000,index=self.index))
        self.assertIn('Not found',pack.build_pack('zzzz_unfindable',self.root,index=self.index))

    def test_archive_docs_are_never_indexed_but_live_docs_are(self):
        self.put('docs/modules/geaa.md', '# GEAA: current design\n## Purpose\nlive text\n')
        self.put('docs/design/archive/geaa/old-proposal.md', '# Old GEAA proposal\n## Heading\narchived text\n')
        files = pack.repo_files(self.root, self.index)
        self.assertIn('docs/modules/geaa.md', files)
        self.assertFalse([f for f in files if f.startswith('docs/design/archive/')])
        text = pack.build_pack('archived proposal heading', self.root, 6000, index=self.index)
        self.assertNotIn('archived text', text)
        self.assertNotIn('docs/design/archive', text)

    def test_cli_output_file(self):
        task = self.root/'TASK.md'; task.write_text('alpha')
        output = self.root/'pack.md'
        pack.main([str(task),'--repo',str(self.root),'--max-tokens','500','-o',str(output)])
        self.assertTrue(output.exists()); self.assertLessEqual(output.stat().st_size,2100)

    def test_validate_good_bad_missing_symbol_range_and_traversal(self):
        self.assertEqual(ask.validate('`alpha at src/main.c:7`',self.root),[])
        self.assertEqual(ask.validate('alpha at src/main.c:12',self.root),[])
        warnings = ask.validate('wrong at src/main.c:7; alpha at src/main.c:900; x at src/gone.c:1; src/main.c:7',self.root)
        self.assertEqual(len(warnings),4)
        self.assertIn('outside',ask.validate('x at ../../escape.txt:1',self.root)[0])
        self.assertTrue(ask.validate('A confident unsupported answer.',self.root))
        self.assertEqual(ask.validate('not found',self.root),[])

    def test_ssh_payload_and_host_validation_offline(self):
        response=dict(choices=[dict(message=dict(content='not found'))],model='Qwen-test')
        fake=mock.Mock(stdout=json.dumps(response))
        with mock.patch.object(subprocess,'run',return_value=fake) as run:
            answer,model=ask.query_box('test context','user@worker')
        self.assertEqual(answer,'not found'); self.assertEqual(model,'Qwen-test')
        args,kwargs=run.call_args
        self.assertEqual(args[0][0],'ssh')
        payload=json.loads(kwargs['input'])
        self.assertEqual(payload['temperature'],.2)
        self.assertFalse(payload['chat_template_kwargs']['enable_thinking'])
        self.assertNotIn('test context',args[0][-1])
        with self.assertRaises(ValueError): ask.query_box('test','-oProxyCommand=evil')

    def test_ask_audit_answer_warnings_error_and_haiku_no_network(self):
        log=self.root/'builds/librarian-audit.md'
        with mock.patch.object(ask,'query_box',return_value=('wrong at src/main.c:7','model')), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ask.main(['question\ncontinued','--repo',str(self.root)]),0)
        self.assertIn('Citation warnings',out.getvalue())
        record=json.loads(log.read_text().splitlines()[0])
        self.assertEqual(record['question'],'question\ncontinued')
        self.assertEqual(record['verdict'],'UNVERIFIABLE')
        with mock.patch.object(ask,'query_box',side_effect=AssertionError('network forbidden')), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ask.main(['alpha','--repo',str(self.root),'--haiku']),0)
        self.assertIn(ask.SYSTEM,out.getvalue())
        with mock.patch.object(ask,'query_box',side_effect=subprocess.TimeoutExpired('ssh',1)), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ask.main(['alpha','--repo',str(self.root)]),1)
        records=[json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(len(records),3); self.assertEqual(records[-1]['verdict'],'ERROR')

    def test_mentions_tooling_and_operations_sections_synthetic(self):
        self.put('tools/measure/edgeaa_job.py', '"""Frozen-camera screenshot job for the console."""\n'
                 'def pdiff(a, b):\n    return a - b\n\ndef shot_point(rig):\n    return rig\n')
        self.put('tools/hw.py', '# hw bridge: one console for many agents\ndef lease_acquire(owner):\n    return owner\n')
        self.put('docs/ARCHITECTURE.md', '# OPS\n\n## GEAA acceptance\nRun edgeaa_job.py on the console.\n\n## Unrelated\nNothing.\n')
        ix = codemap.build_index(self.root)
        task = 'Extend tools/measure/edgeaa_job.py and docs/ARCHITECTURE.md; the console job uses hw.py.'
        text = pack.build_pack(task, self.root, 6000, index=ix)
        self.assertIn('## mention — tools/measure/edgeaa_job.py:1', text)
        self.assertIn('Frozen-camera screenshot job', text)
        self.assertIn('definitions', text)
        self.assertIn('## mention — docs/ARCHITECTURE.md:1', text)
        self.assertIn('## mention — tools/hw.py:1', text)  # bare hw.py resolves as a named file
        self.assertIn('## ops — docs/ARCHITECTURE.md:3', text)
        self.assertIn('GEAA acceptance', text)
        self.assertLessEqual(len(text), 4*6000)
        self.assertEqual(text, pack.build_pack(task, self.root, 6000, index=ix))
        missing = pack.build_pack('see tools/nope/gone.py', self.root, 6000, index=ix)
        self.assertIn('Not in repo: tools/nope/gone.py', missing)


class RealRepoPack(unittest.TestCase):
    """Sample tasks in this checkout: tooling task 167 and C task 151d."""
    @classmethod
    def setUpClass(cls):
        cls.root = codemap.ROOT
        cls.index = codemap.build_index(cls.root)

    def test_tooling_pack_includes_present_tool_and_architecture(self):
        text = pack.build_pack('Inspect tools/ctx/pack.py and docs/ARCHITECTURE.md for console job context.',
                               self.root, 6000, index=self.index)
        self.assertIn('## mention — tools/ctx/pack.py:1', text)
        self.assertIn('## ops — docs/ARCHITECTURE.md:', text)
        self.assertLessEqual(len(text), 4*6000)

    def test_module_pack_keeps_cards_and_invariants_without_legacy_excerpts(self):
        text=pack.build_pack('Review shadows.',module_names=['shadows','shadows'])
        self.assertIn((ROOT/'docs/INVARIANTS.md').read_text(),text)
        self.assertIn((ROOT/'docs/codemap/cards/shadows.md').read_text(),text)
        self.assertEqual(text.count('# shadows\n'),1)
        self.assertNotIn('HELPERS /',text)
        with self.assertRaisesRegex(ValueError,'budget'):
            pack.build_pack('Review shadows.',max_tokens=20,module_names=['shadows'])
    def test_c_pack_keeps_c_helpers_and_module_design(self):
        text = pack.build_pack('Explain sem_psched grouping of disjoint screen boxes in src/seam_model.c.',
                               self.root, 6000, index=self.index)
        self.assertIn('## helpers — ', text)
        self.assertIn('## code — ', text)
        self.assertIn('docs/modules/geaa.md:', text)
        self.assertLessEqual(len(text), 4*6000)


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
        cls.index=codemap.build_index(include_maps=False)

    def test_actual_artifact_links_and_embedded_code(self):
        self.assertGreater(codemap_html.verify_html(self.page, self.source_js, self.page_js), len(self.data['records']))
        for row in self.data['records'].values():
            if row['kind'] == 'function':
                lines = self.sources[row['file']].splitlines()
                self.assertTrue(lines[row['line'] - 1:row['end']], row['id'])

    def test_overview_length_boundary_and_symbol_links(self):
        self.assertNotIn('>OVERVIEW</button>', self.page)
        self.assertNotIn('>CONTRACT</button>', self.page)
        self.assertIn("E('h3','Contract')", self.page)
        self.assertIn('h.append(link(id,r.title))', self.page)
        self.assertNotIn('Read this routine', self.page)

    def test_external_payload_is_local_and_digest_checked(self):
        page=codemap_html.render(self.index)
        parser=codemap_html.MapParser();parser.feed(page)
        self.assertLess(len(page.encode()),1_000_000)
        self.assertEqual(json.loads(parser.blob)['external'],'map-data.js')
        with self.assertRaisesRegex(ValueError,'digest'):
            codemap_html.read_data(parser.blob,'window.CODEMAP_DATA={};\n')

    def test_source_serialization_is_independent_of_directory_order(self):
        original=Path.glob
        def reverse(path,pattern): return iter(reversed(list(original(path,pattern))))
        expected=codemap_html.source_script(self.index)
        with patch.object(Path,'glob',reverse):
            self.assertEqual(codemap_html.source_script(self.index),expected)

if __name__ == '__main__':
    unittest.main()
