"""Control-flow evidence must survive uncertainty rather than fabricate gates."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools/ctx'))
import codemap
from fragcheck import Sizes
from views.model import call_sites, decisions, memory_rows, memory_totals

REFCHECK_FIXTURES = {'src/a.c','src/b.c'}


class ViewEvidence(unittest.TestCase):
    def branch(self, body, kind='label', sites=()):
        symbol = dict(view_id='routine', file='fixture', line=10, body_line=10,
                      body=body, kind=kind, flavour='all')
        return decisions(symbol, sites, {})

    def test_asm_flag_clobber_is_unknown_and_paths_follow_jump(self):
        body = 'entry:\n cmp dword [g_mode], 0\n je .off\n call work\n jmp .done\n.off:\n call skip\n.done:\n ret'
        branch = self.branch(body, sites=[(13,'work'),(16,'skip')])[0]
        self.assertTrue(branch['derived'])
        self.assertEqual(branch['taken'], ['skip'])
        self.assertEqual(branch['otherwise'], ['work'])
        self.assertIn('g_mode', branch['condition'])
        clobbered = body.replace(' je .off', ' add eax, 1\n je .off')
        self.assertFalse(self.branch(clobbered)[0]['derived'])

    def test_only_thunk_protocol_pushes_are_stock_callees(self):
        raw=dict(body='push dword 0x404\ncall alloc\npush dword 0x0800E0\npush dword GM_WB\njmp gm_common',
                 kind='label',line=1)
        names=[name for name,_,_ in call_sites(raw)]
        self.assertNotIn('0x404',names)
        self.assertIn('0x0800E0',names)
        raw['body']='push dword 0x80000000\ncall alloc'
        self.assertNotIn('0x80000000',[name for name,_,_ in call_sites(raw)])

    def test_conditional_tail_transfer_keeps_its_taken_routine(self):
        body='entry:\n cmp byte [g_cpu], 0\n jne cpu_path\n call gpu_path\n ret'
        raw=dict(body=body,kind='label',line=10)
        sites=[(line,name,offset) for name,line,offset in call_sites(raw)]
        row=self.branch(body,sites=sites)[0]
        self.assertEqual(row['taken'],['cpu_path'])
        self.assertEqual(row['otherwise'],['gpu_path'])

    def test_c_nested_arm_and_ternary_are_explicit_unknowns(self):
        rows = self.branch('{ if (g_on) if (mode) work(); return paused ? a : b; }', 'func')
        self.assertFalse(rows[0]['derived'])
        self.assertIn('g_on',rows[0]['condition'])
        self.assertIn('ternary',rows[-1]['condition'])

    def test_c_early_return_has_continuation(self):
        rows = self.branch('{\n if (!OCC_on) return;\n work();\n}', 'func', [(12,'work')])
        self.assertTrue(rows[0]['derived'])
        self.assertEqual(rows[0]['taken'], [])
        self.assertEqual(rows[0]['otherwise'], ['work'])

    def test_same_line_calls_are_assigned_by_offset(self):
        body = '{ if (g_mode) yes(); else no(); after(); }'
        sites = [(10,name,body.index(name+'(')) for name in ('yes','no','after')]
        row=self.branch(body,'func',sites)[0]
        self.assertEqual(row['taken'],['yes'])
        self.assertEqual(row['otherwise'],['no'])

    def test_preprocessor_if_is_only_a_build_branch(self):
        body='{\n#if (FEATURE)\n yes();\n#else\n no();\n#endif\n}'
        rows=self.branch(body,'func',[(12,'yes'),(14,'no')])
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['kind'],'build')
        self.assertEqual(rows[0]['taken'],['yes'])
        self.assertEqual(rows[0]['otherwise'],['no'])

    def test_totals_do_not_silently_count_unknown_or_documented_alias(self):
        row = dict(module='gpu', lifetime='per frame', badges=['release'], accounting='storage', bytes=64)
        totals = memory_totals([row, dict(row, bytes=None), dict(row,bytes=999,accounting='documented alias')])
        self.assertEqual(totals['lifetime']['per frame'],dict(bytes=64,unknown=1,rows=2))

    def test_same_named_private_storage_does_not_borrow_another_files_free(self):
        index=codemap.build_index(sources={
            'src/a.c':'static u8 buf[8];\nvoid drop(void) { free(buf); }',
            'src/b.c':'static u8 buf[32];'},include_maps=False)
        items={}
        for raw in index['symbols']:
            key='function:'+raw['file']+':'+raw['name']
            items[key]=dict(kind='function',raw=raw,module='gpu')
        for raw in index['resources']:
            key='buffer:'+raw['file']+':'+raw['name']
            items[key]=dict(kind='buffer',raw=raw,module='gpu')
        records={key:dict(badges=['release']) for key in items}
        rows=memory_rows(index,items,records,Sizes(index),{}, {})
        self.assertEqual(len(next(r for r in rows if r['file']=='src/a.c')['freed']),1)
        self.assertEqual(next(r for r in rows if r['file']=='src/b.c')['freed'],[])


if __name__ == '__main__':
    unittest.main()
