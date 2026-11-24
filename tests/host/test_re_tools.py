"""python3 -m unittest discover -s tests/host -p test_re_tools.py.

Default tests need no target binary/Ghidra. Set H720_RE_TEST_PROJECT to a project
directory to also exercise real Ghidra on a disposable COPY (never the source).
"""
import importlib.util
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import shutil
import hashlib
import struct
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
QUERY = ROOT / 'tools/re/re.py'
IMPORT = ROOT / 'tools/re/import_names.py'
sys.path.insert(0, str(ROOT / 'tools/re'))
import knowledge
import migrate_trust
import audit_jumptables


def run(script, *args):
    return subprocess.run([sys.executable, str(script), *map(str, args)],
                          text=True, capture_output=True)


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.export = Path(self.temp.name)
        (self.export / 'decomp').mkdir()
        self.write('functions.tsv', [
            ['entry', 'name', 'size', 'calling_convention', 'signature', 'caller_count', 'callee_count', 'namespace', 'source'],
            ['0x00010000', 'main_game', '32', '__cdecl', 'void main_game(void)', '0', '1', 'Global', 'user'],
            ['0x00010100', 'draw', '16', '__stdcall', 'void draw(void)', '1', '0', 'render', 'import'],
            ['0x00010200', 'draw_more', '16', '__cdecl', 'void draw_more(void)', '0', '0', 'render', 'analysis'],
        ])
        self.write('xrefs.tsv', [
            ['from_func', 'from_addr', 'to_func', 'to_addr', 'type'],
            ['0x00010000', '0x00010004', '0x00010100', '0x00010100', 'call'],
            ['0x00010000', '0x00010008', '0x00010100', '0x00010100', 'call'],
            ['0x00010000', '0x0001000c', '', '0x00020000', 'data'],
            ['', '0x00020020', '0x00010100', '0x00010100', 'data'],
        ])
        self.write('strings.tsv', [
            ['addr', 'length', 'text', 'referencing_funcs'],
            ['0x00020000', '20', r'"hello"\tworld\npath\\new', '0x00010000'],
        ])
        (self.export / 'meta.json').write_text(json.dumps({'functions': 3, 'strings': 1, 'ghidra_version': '12.1.4'}))
        (self.export / 'decomp/00010000.c').write_text(''.join(f'line {i}\n' for i in range(100)))
        (self.export / 'decomp/00010100.c').write_text('/* Decompilation failed: timeout */\n')

    def write(self, name, rows):
        (self.export / name).write_text('\n'.join('\t'.join(row) for row in rows) + '\n')

    def query(self, *args):
        result = run(QUERY, '--export', self.export, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_function_name_hex_and_trim(self):
        by_name = self.query('fn', 'main_game', '--lines', '2')
        self.assertEqual(by_name, self.query('fn', '10000', '--lines', '2'))
        self.assertIn('line 1\n', by_name)
        self.assertNotIn('line 2\n', by_name)
        self.assertIn('trimmed to 2', by_name)
        self.assertIn('source=user', by_name)
        self.assertIn('render', self.query('fn', 'render::draw'))

    def test_callers_callees_deduplicate_calls_only(self):
        callers = self.query('callers', 'draw').splitlines()
        callees = self.query('callees', 'main_game').splitlines()
        self.assertEqual(len(callers), 1)
        self.assertTrue(callers[0].startswith('0x00010000 main_game [trust=provisional evidence='))
        self.assertEqual(len(callees), 1)
        self.assertTrue(callees[0].startswith('0x00010100 draw [trust=provisional evidence='))
        self.assertEqual(self.query('callees', 'draw'), '')

    def test_xrefs_function_data_and_interior_address(self):
        self.assertEqual(len(self.query('xrefs', 'draw').splitlines()), 3)
        self.assertIn('data', self.query('xrefs', '20000'))
        self.assertIn('0x00010004', self.query('xrefs', '10004'))

    def test_find_names_and_escaped_strings(self):
        self.assertIn('fn 0x00010000 main_game', self.query('find', 'MAIN'))
        found = self.query('find', 'hello\tworld')
        # Text includes a quote between hello and tab, so match using the full text.
        self.assertEqual(found, '')
        found = self.query('find', 'WORLD')
        self.assertEqual(len(found.splitlines()), 1)
        self.assertIn(r'"hello"\tworld\npath\\new', found)

    def test_all_output_is_capped_and_full_unlimited(self):
        self.assertLessEqual(len(self.query('fn', 'main_game').splitlines()), 60)
        capped = self.query('fn', 'main_game', '--lines', '1000')
        self.assertEqual(len(capped.splitlines()), 60)
        self.assertIn('output capped', capped)
        self.assertGreater(len(self.query('fn', 'main_game', '--full').splitlines()), 60)
        self.write('strings.tsv', [['addr', 'length', 'text', 'referencing_funcs']] +
                   [[f'0x{0x20000+i:08x}', '2', 'match', ''] for i in range(90)])
        self.assertEqual(len(self.query('find', 'match').splitlines()), 60)
        self.assertEqual(len(self.query('find', 'match', '--full').splitlines()), 90)

    def test_stats_errors_missing_decomp(self):
        self.assertIn('ghidra_version: 12.1.4', self.query('stats'))
        self.assertIn('timeout', self.query('fn', 'draw'))
        self.assertIn('unavailable', self.query('fn', 'draw_more'))
        for target, expected in [('absent', 'no function'), ('dra', 'ambiguous')]:
            result = run(QUERY, '--export', self.export, 'fn', target)
            self.assertEqual(result.returncode, 1)
            self.assertIn(expected, result.stderr)
            self.assertNotIn('Traceback', result.stderr)
        result = run(QUERY, 'stats', '--export', self.export / 'missing')
        self.assertEqual(result.returncode, 1)
        result = run(QUERY, '--export', self.export, 'fn', 'draw', '--lines', '-1')
        self.assertEqual(result.returncode, 2)

    def test_git_provenance_overlays_stale_export_and_function_contract(self):
        source = self.export / 'knowledge'
        source.mkdir()
        knowledge.write_tsv(source/'names.tsv', knowledge.NAMES_HEADER, [dict(
            addr='0x10000', name='renamed_main', signature='int renamed_main(int n)',
            kind='func', comment='verified arguments\nkeep this note', trust='hw-verified', evidence='task 097; test fixture')])
        result = self.query('--knowledge', source, 'fn', 'renamed_main', '--lines', '2')
        for text in ('renamed_main', 'int renamed_main(int n)', 'trust=hw-verified',
                     'evidence=task 097; test fixture', r'comment: verified arguments\nkeep this note',
                     'callers: (none)', 'callees: 0x00010100 draw', 'line 1', 'decomp trust=provisional'):
            self.assertIn(text, result)
        # The pre-merge export name remains a useful lookup alias.
        self.assertEqual(result, self.query('--knowledge', source, 'fn', 'main_game', '--lines', '2'))
        self.assertIn('trust=provisional', self.query('find', 'WORLD'))
        self.assertIn('evidence=', self.query('xrefs', '20000'))
        # A reviewed function name must never upgrade the exported call edge.
        edge = self.query('--knowledge', source, 'callers', 'draw')
        self.assertIn('renamed_main [trust=hw-verified', edge)
        self.assertIn('edge trust=provisional evidence=Ghidra export: xrefs.tsv', edge)

    def test_q_suggestions_stay_provisional_and_missing_metadata_is_rejected(self):
        source = self.export/'knowledge'
        source.mkdir()
        row = dict(addr='0x10100', name='q_drawing', signature='', kind='func', comment='unchecked candidate',
                   trust='provisional', evidence='librarian q_ task 903')
        knowledge.write_tsv(source/'names.tsv', knowledge.NAMES_HEADER, [row])
        output = self.query('--knowledge', source, 'fn', 'q_drawing', '--lines', '0')
        self.assertIn('trust=provisional evidence=librarian q_', output)
        row['trust'] = ''
        knowledge.write_tsv(source/'names.tsv', knowledge.NAMES_HEADER, [row])
        result = run(QUERY, '--export', self.export, '--knowledge', source, 'fn', 'draw')
        self.assertEqual(result.returncode, 1)
        self.assertIn('invalid trust', result.stderr)


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for directory in ('tools', 'src/asm', 'builds', 're'):
            (self.root / directory).mkdir(parents=True, exist_ok=True)
        (self.root / 'RE.md').write_text('''`main_game` 0x10000; render_window 0x10100
`0x10200` hs_return; `EndVisibilityTest(slot)` 0x10300
| table_name | 0x10400 |
| 0x10500 | reverse_table |
`D3D_HELPER` 0x10b00; `mod_cave` 0x3b5000; `small_offset` 0x200
VA 0x11000; CALL 0x11100; at 0x11200; SizeOfImage 0x11300
''')
        (self.root / 'tools/halomap.py').write_text('''SYMBOLS = {"map_read": 0x10600, 0x10700: "map_write"}
TABLE = [(0x10800, "map_load"), ("map_save", 0x10900)]
CONSTANT_ADDR = 0x10a00
raise RuntimeError("must never execute")
''')
        (self.root / 'src/asm/00_header.asm').write_text('D3D_CLEAR equ 0x1830A0\n%define D3D_PRESENT 0x185670\nUI_SCRATCH_SIZE equ 0x30000\n')

    def import_names(self):
        result = run(IMPORT, '--root', self.root, '--legacy-notes', self.root/'RE.md')
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = knowledge.read_names(self.root / 're/names.tsv')
        return result, {int(row['addr'], 16): row['name'] for row in rows}

    def test_all_formats_without_executing_python(self):
        _, names = self.import_names()
        for addr, name in [(0x10000, 'main_game'), (0x10100, 'render_window'),
                           (0x10200, 'hs_return'), (0x10300, 'EndVisibilityTest'),
                           (0x10400, 'table_name'), (0x10500, 'reverse_table'),
                           (0x10b00, 'D3D_HELPER'),
                           (0x10600, 'map_read'), (0x10700, 'map_write'),
                           (0x10800, 'map_load'), (0x10900, 'map_save'),
                           (0x1830a0, 'D3D_CLEAR'), (0x185670, 'D3D_PRESENT')]:
            self.assertEqual(names[addr], name)
        self.assertNotIn(0x30000, names)
        self.assertNotIn(0x3b5000, names)
        self.assertNotIn(0x200, names)
        for addr in (0x11000, 0x11100, 0x11200, 0x11300):
            self.assertNotIn(addr, names)

    def test_newest_build_per_extension_and_stock_cutoff(self):
        old = self.root / 'builds/old.map'
        old.write_text('00000000 00012000 stale_symbol\n')
        new = self.root / 'builds/new.map'
        new.write_text('00000000 00012100 new_stock\n00000000 003b0000 excluded\n00000000 003b5000 cave\n')
        os.utime(old, ns=(100, 100))
        os.utime(new, ns=(200, 200))
        (self.root / 'builds/new.syms').write_text('stock_sym equ 0x12200\nOCC_cave equ 0x3b5000\n00012300 T nm_func\n')
        _, names = self.import_names()
        self.assertEqual(names[0x12100], 'new_stock')
        self.assertEqual(names[0x12200], 'stock_sym')
        self.assertEqual(names[0x12300], 'nm_func')
        self.assertNotIn(0x12000, names)
        self.assertTrue(all(0x10000 <= a < 0x3b0000 for a in names))

    def test_conflicts_source_priority_determinism_and_dedup(self):
        knowledge.write_tsv(self.root / 're/names.tsv', knowledge.NAMES_HEADER, [dict(
            addr='0x00010000', name='curated_main', kind='func', signature='',
            comment='authored contract', trust='reviewed', evidence='test fixture')])
        (self.root / 'builds/new.syms').write_text('build_alias equ 0x10000\n')
        result, names = self.import_names()
        self.assertEqual(names[0x10000], 'curated_main')
        self.assertIn('conflict 0x00010000', result.stderr)
        self.assertIn('build_alias', result.stderr)
        before = (self.root / 're/names.tsv').read_bytes()
        self.import_names()
        self.assertEqual(before, (self.root / 're/names.tsv').read_bytes())
        addresses = [int(line.split('\t')[0], 16) for line in before.decode().splitlines()[1:]]
        self.assertEqual(addresses, sorted(set(addresses)))

    def test_real_repo_smoke(self):
        result = run(IMPORT, '--out', self.root / 'actual.tsv')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('main_game', (self.root / 'actual.tsv').read_text())

    def test_import_preserves_authored_metadata_and_new_provisional_candidates(self):
        (self.root/'re').mkdir(exist_ok=True)
        authored = dict(addr='0x00010000', name='authored_main', signature='int authored_main(void)',
                        comment='own note', trust='hw-verified', evidence='test task 097', kind='func')
        knowledge.write_tsv(self.root/'re/names.tsv', knowledge.NAMES_HEADER, [authored])
        self.import_names()
        rows = {int(row['addr'], 16):row for row in knowledge.read_names(self.root/'re/names.tsv')}
        self.assertEqual(rows[0x10000], authored)
        self.assertEqual(rows[0x10600]['trust'], 'provisional')
        self.assertIn('tools/halomap.py', rows[0x10600]['evidence'])


class NameLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root/'re').mkdir()
        self.path = self.root/'re/names.tsv'
        self.header = self.root/'stock.h'
        self.header.write_text('#define STK_DRAW 0x185100u /* named function */\n'
                               '#define STK_OFFSET 0x040Cu /* member offset */\n')
        self.row = dict(addr='0x00185100', name='canonical_draw', signature='',
                        comment='alias: old_draw\nkeep this fact', trust='reviewed',
                        evidence='synthetic header fixture', kind='func')

    def lint(self, rows):
        knowledge.write_tsv(self.path, knowledge.NAMES_HEADER, rows)
        # Deliberately unusable export: lint must need only git knowledge.
        return run(QUERY, '--export', self.root/'absent', 'lint',
                   '--knowledge', self.root/'re', '--stock-header', self.header)

    def test_lint_valid_escaped_rows_and_stock_coverage_without_export(self):
        result = self.lint([self.row])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('1 rows; 1 named stock symbols covered', result.stdout)
        self.assertEqual(knowledge.read_names(self.path), [self.row])
        self.assertEqual(list(knowledge.stock_symbols(self.header))[0]['name'], 'STK_DRAW')

    def test_lint_rejects_each_invalid_inventory(self):
        cases = [
            ([self.row, dict(self.row, name='different_name')], 'duplicate address'),
            ([self.row, dict(self.row, addr='0x00185200')], 'used at two addresses'),
            ([dict(self.row, trust='trusted')], 'invalid trust'),
            ([dict(self.row, evidence='   ')], 'empty evidence'),
            ([dict(self.row, addr='0x185100')], '8 hex digits'),
            ([dict(self.row, addr='0x000185100')], '8 hex digits'),
            ([dict(self.row, addr='0x0018510g')], '8 hex digits'),
            ([dict(self.row, addr='185100')], '8 hex digits'),
            ([dict(self.row, kind='code')], 'kind'),
            ([dict(self.row, kind='')], 'kind'),
            ([], 'STK_DRAW=0x00185100'),
        ]
        for rows, message in cases:
            with self.subTest(message=message, rows=rows):
                result = self.lint(rows)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(message, result.stderr)
        self.path.write_text('addr\tname\tsignature\tcomment\tkind\n'
                             '0x00185100\tmissing_provenance\t\t\tfunc\n')
        with self.assertRaisesRegex(ValueError, 'invalid trust'):
            knowledge.lint_names(self.path, self.header)

    def test_checked_in_ledger_covers_all_stock_symbols(self):
        result = run(QUERY, 'lint')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('14 named stock symbols covered', result.stdout)

    def test_diagnostic_readers_use_canonical_names_and_kinds(self):
        rows = [self.row, dict(self.row, addr='0x00185200', name='interior', kind='label'),
                dict(self.row, addr='0x00200000', name='global_data', kind='data'),
                dict(self.row, addr='0x00210000', name='unclassified', kind='unknown')]
        knowledge.write_tsv(self.path, knowledge.NAMES_HEADER, rows)
        modules = {}
        for filename in ('bug040_trap', 'prof_attr'):
            spec = importlib.util.spec_from_file_location(filename, ROOT/'tools'/f'{filename}.py')
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            modules[filename] = module
        trap = modules['bug040_trap']
        with mock.patch.object(trap, 'ROOT', self.root):
            self.assertEqual(trap.symbols(None), [(0x185100, 'canonical_draw'), (0x185200, 'interior')])
        # The old profiler table overrode the ledger at this exact address.
        profiler = modules['prof_attr']
        samples = self.root/'samples.bin'
        samples.write_bytes(struct.pack('<I', 0x185100))
        syms = self.root/'build.syms'
        syms.write_text('OCC_fixture equ 0x3b5000\n')
        output = io.StringIO()
        with mock.patch.object(profiler, 'ROOT', str(self.root)), \
             mock.patch.object(profiler, 'load_xbe', return_value=[('.text', 0x185100, 32, b'\xc3'*32)]), \
             mock.patch.object(sys, 'argv', ['prof_attr.py', str(samples), '--syms', str(syms)]), \
             contextlib.redirect_stdout(output):
            profiler.main()
        self.assertIn('185100 canonical_draw', output.getvalue())



class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root/'re').mkdir()

    def test_migration_legacy_trust_evidence_preserved_and_idempotent(self):
        (self.root/'RE.md').write_text('`live_fact` 0x10000 HW-confirmed\n`static_fact` 0x10100 H static\n')
        (self.root/'re/names.tsv').write_text('addr\tname\tsignature\tcomment\n0x10000\tlive_fact\tint live_fact(void)\tline\\nnext\n0x10100\tstatic_fact\t\t\n0x10200\tq_guess\t\t\n')
        (self.root/'re/xbsdb_names.tsv').write_text('addr\txbsdb_name\tghidra_name\tkind\n0x10300\tSDK_name\tname\tfunc\n')
        counts = migrate_trust.migrate(self.root, self.root/'RE.md')
        self.assertEqual(counts['names.tsv'], {'hw-verified': 1, 'reviewed': 1, 'provisional': 1})
        rows = knowledge.read_names(self.root/'re/names.tsv')
        self.assertEqual(rows[0]['signature'], 'int live_fact(void)')
        self.assertEqual(rows[0]['comment'], 'line\nnext')
        self.assertIn('librarian q_', rows[2]['evidence'])
        self.assertEqual(rows[0]['kind'], 'func')
        self.assertEqual(rows[1]['kind'], 'unknown')
        self.assertEqual(counts['xbsdb_names.tsv'], {'reviewed': 1})
        before = {p:p.read_bytes() for p in (self.root/'re').glob('*.tsv')}
        migrate_trust.migrate(self.root, self.root/'RE.md')
        self.assertEqual(before, {p:p.read_bytes() for p in before})

    def test_names_legacy_and_invalid_metadata(self):
        path = self.root/'re/names.tsv'
        path.write_text('10000\told_name\n')
        self.assertEqual(knowledge.read_names(path)[0]['trust'], 'reviewed')
        for trust in ('', 'trusted', 'reviewed'):
            path.write_text('addr\tname\tsignature\tcomment\ttrust\tevidence\n10000\tq_guess\t\t\t'+trust+'\ttest\n')
            with self.assertRaises(ValueError): knowledge.read_names(path)
        path.write_text('addr\tname\tsignature\tcomment\ttrust\tevidence\n10000\told_name\t\t\treviewed\n')
        with self.assertRaises(ValueError): knowledge.read_names(path)

    def test_real_types_with_fake_data_type_parser(self):
        class FakeParser:
            def __init__(self): self.seen = []
            def parse(self, declaration):
                self.seen.append(declaration)
                if 'typedef' not in declaration or not declaration.endswith(';'):
                    raise ValueError('bad declaration')
                return declaration.rsplit('}', 1)[-1].strip(' ;')
        parser = FakeParser()
        parsed = knowledge.parse_types(ROOT/'re/types.h', parser)
        self.assertEqual(len(parsed), len(parser.seen))
        self.assertGreater(len(parsed), 10)
        for row, name in parsed:
            self.assertEqual(row['name'], name)
            self.assertIn(row['trust'], knowledge.TRUST)
            self.assertIn('RE.md', row['evidence'])
        path = self.root/'types.h'
        path.write_text('// RE_TYPE q_guess\tprovisional\tlibrarian q_\ntypedef int q_guess;\n')
        self.assertEqual(knowledge.parse_types(path, parser), [])
        path.write_text('// RE_TYPE bad\treviewed\t\ntypedef int bad;\n')
        with self.assertRaises(ValueError): knowledge.parse_types(path, parser)

    def test_jumptables_fixed_todo_duplicate_and_bounds(self):
        rows = knowledge.read_jumptables(ROOT/'re/jumptables.tsv')
        self.assertEqual(sum(r['status'] == 'fixed' for r in rows), 11)
        self.assertEqual(sum(r['status'] == 'TODO' for r in rows), 31)
        self.assertEqual(next(r for r in rows if int(r['addr'], 16) == 0x103900)['trust'], 'provisional')
        path = self.root/'jumps.tsv'
        fixed = dict(next(r for r in rows if r['status'] == 'fixed'))
        for changes in ({'case_count':'0'}, {'case_count':'4097'}, {'table_addr':''}, {'trust':'provisional'}, {'evidence':''}):
            knowledge.write_tsv(path, knowledge.JUMPS_HEADER, [dict(fixed, **changes)])
            with self.assertRaises(ValueError): knowledge.read_jumptables(path)
        knowledge.write_tsv(path, knowledge.JUMPS_HEADER, [fixed, fixed])
        with self.assertRaises(ValueError): knowledge.read_jumptables(path)

    def test_checked_in_metadata_and_migration_are_lossless(self):
        for source in (ROOT/'re').glob('*.tsv'):
            rows = knowledge.read_tsv(source)
            self.assertTrue(rows, source)
            for row in rows:
                self.assertIn(row['trust'], knowledge.TRUST, source)
                self.assertTrue(row['evidence'], source)
        for row in knowledge.read_names(ROOT/'re/names.tsv'):
            self.assertIn(row['trust'], knowledge.TRUST)

    def test_migration_q_rows_in_curated_sources_and_new_provenance(self):
        (self.root/'RE.md').write_text('0x10000 HW-confirmed; 0x10100 not HW-confirmed\n')
        (self.root/'re/names.tsv').write_text('10000\tq_candidate\n10100\tstatic_fact\n')
        migrate_trust.migrate(self.root, self.root/'RE.md')
        for path in (self.root/'re').glob('*.tsv'):
            rows = knowledge.read_tsv(path)
            self.assertEqual(rows[0]['trust'], 'provisional')
            self.assertIn('librarian q_', rows[0]['evidence'])
        self.assertEqual(knowledge.read_names(self.root/'re/names.tsv')[1]['trust'], 'reviewed')

    def test_jump_audit_section_mapping_deduplication_and_review_boundary(self):
        # Later XBE sections do NOT share .text's VA-minus-0x10000 raw mapping.
        entry, jump, table = 0x1b0000, 0x1b0002, 0x1b0008
        data = bytes(0x80) + b'\xaa'*8 + struct.pack('<II', entry, entry+4) + b'\x90'*16
        section = dict(va=entry, ra=0x80, rs=len(data)-0x80)
        export = self.root/'export'
        (export/'decomp').mkdir(parents=True)
        for addr in (entry, entry+0x10):
            (export/'decomp'/f'{addr:08x}.c').write_text(f'/* Could not recover jumptable at 0x{jump:08x}. Too many branches */\n')

        class Decoder:
            def disasm(inner, code, addr):
                self.assertEqual(code[0], 0xaa)
                if addr == jump:
                    yield SimpleNamespace(mnemonic='jmp', op_str=f'dword ptr [eax*4 + 0x{table:x}]')
                else:
                    for offset in (0, 2, 4, 6): yield SimpleNamespace(address=entry+offset)

        fake_capstone = SimpleNamespace(Cs=lambda *args: Decoder(), CS_ARCH_X86=0, CS_MODE_32=0)
        with mock.patch.dict(sys.modules, capstone=fake_capstone), \
             mock.patch.object(audit_jumptables, 'parse_xbe', return_value=(data, {}, [section])), \
             mock.patch.object(audit_jumptables, 'STOCK_SHA', hashlib.sha256(data).hexdigest()):
            count, rows = audit_jumptables.audit(self.root, export)
            self.assertEqual(count, 2)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['table_addr'], f'0x{table:08x}')
            self.assertEqual(rows[0]['case_count'], '2')
            self.assertEqual(rows[0]['status'], 'TODO')
            self.assertEqual(rows[0]['trust'], 'provisional')
            self.assertIn('001b0010.c', rows[0]['evidence'])
            reviewed = dict(rows[0], trust='reviewed', status='fixed')
            knowledge.write_tsv(self.root/'re/jumptables.tsv', knowledge.JUMPS_HEADER, [reviewed])
            self.assertEqual(audit_jumptables.audit(self.root, export)[1][0]['status'], 'fixed')
            with self.assertRaisesRegex(ValueError, 'no decomp files'):
                audit_jumptables.audit(self.root, self.root/'absent')


@unittest.skipUnless(sys.platform.startswith('linux'), 'worker publication uses Linux renameat2')
class BoxJobTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.output = self.root/'output'
        self.live = self.output/'export'
        self.live.mkdir(parents=True)
        (self.live/'old.txt').write_text('previous snapshot')
        # No Ghidra project opens in these tests. The fixture speaks only the
        # headless command/completion contract and writes synthetic export files.
        self.headless = self.root/'headless'
        self.headless.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
script = args[args.index('-postScript')+1]
with open(os.environ['FIXTURE_CALLS'], 'a') as f: f.write(script+'\\n')
if script == 'GhidraApplyKnowledge.java':
    failure = os.environ.get('FIXTURE_FAILURE')
    if failure == 'knowledge_incomplete': sys.exit(0)  # headless masks script failures
    if failure == 'already_applied':
        print('OK already-applied jump line 21: 00046c22 table=00046d4c')
    elif failure == 'row_problem':
        print('ROW_PROBLEM jump line 21: cannot recover function body (row rolled back)')
    elif failure.startswith('knowledge_conflict_'):
        print('CONFLICT jump line 21: '+failure.removeprefix('knowledge_conflict_'))
    print('Knowledge saved: 1 accepted rows, 0 provisional/TODO skipped, '+
          str(int(failure == 'already_applied'))+' already-applied, '+
          str(int(failure == 'row_problem'))+' row problems (rolled back), '+
          str(int(failure.startswith('knowledge_conflict_')))+' conflicts')
elif script == 'GhidraApplyNames.java':
    if os.environ.get('FIXTURE_FAILURE') == 'conflict': print('CONFLICT line 2: incompatible name')
    print('Names saved: 1 accepted rows, 0 conflicts')
else:
    out = pathlib.Path(args[-1]); out.mkdir(); (out/'decomp').mkdir()
    (out/'functions.tsv').write_text('entry\\tname\\n')
    if os.environ.get('FIXTURE_FAILURE') != 'incomplete':
        (out/'meta.json').write_text(json.dumps({'functions':0,'ghidra_version':'fixture'}))
''')
        self.headless.chmod(0o755)

    def job(self, failure=''):
        env = dict(os.environ, TASK_REPO=str(ROOT), TASK_RE_ROOT=str(self.output),
                   TASK_HEADLESS=str(self.headless), FIXTURE_FAILURE=failure,
                   FIXTURE_CALLS=str(self.root/'calls'))
        return subprocess.run(['sh', str(ROOT/'tools/re/box_apply_export.sh')],
                              env=env, capture_output=True, text=True)

    def test_publish_keeps_previous_generation_and_runs_in_order(self):
        result = self.job()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.live/'meta.json').exists())
        self.assertFalse((self.output/'export_new').exists())
        previous = list(self.output.glob('export_previous_*'))
        self.assertEqual(len(previous), 1)
        self.assertEqual((previous[0]/'old.txt').read_text(), 'previous snapshot')
        self.assertEqual((self.live/'knowledge_commit.txt').read_text().strip(),
                         subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip())
        self.assertEqual((self.root/'calls').read_text().splitlines(),
                         ['GhidraApplyKnowledge.java', 'GhidraApplyNames.java', 'GhidraExport.java'])
        self.assertFalse((self.output/'apply.lock').exists())
        # Initial publication uses the same complete export contract.
        shutil.rmtree(self.live)
        self.assertEqual(self.job().returncode, 0)

    def test_conflict_and_incomplete_exports_do_not_replace_live(self):
        for failure in ('conflict', 'incomplete'):
            with self.subTest(failure=failure):
                result = self.job(failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((self.live/'old.txt').read_text(), 'previous snapshot')
                self.assertFalse((self.output/'apply.lock').exists())
        # An incomplete generation is kept for inspection, and blocks reruns.
        result = self.job()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('stale', result.stderr)

    def test_already_applied_and_row_problem_allow_names_and_export(self):
        for outcome, marker in (('already_applied', 'OK already-applied'),
                                ('row_problem', 'ROW_PROBLEM')):
            with self.subTest(outcome=outcome):
                result = self.job(outcome)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((self.live/'meta.json').exists())
                self.assertIn(marker, (self.output/'apply-export.log').read_text())
                self.assertEqual((self.root/'calls').read_text().splitlines()[-3:],
                                 ['GhidraApplyKnowledge.java', 'GhidraApplyNames.java', 'GhidraExport.java'])

    def test_knowledge_errors_block_names_and_publication(self):
        for outcome in ('knowledge_incomplete', 'knowledge_conflict_parse error',
                        'knowledge_conflict_case outside executable code',
                        'knowledge_conflict_different existing switch override'):
            with self.subTest(outcome=outcome):
                (self.root/'calls').write_text('')
                result = self.job(outcome)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((self.root/'calls').read_text().splitlines(),
                                 ['GhidraApplyKnowledge.java'])
                self.assertEqual((self.live/'old.txt').read_text(), 'previous snapshot')
                self.assertFalse((self.output/'export_new').exists())
                self.assertFalse((self.output/'apply.lock').exists())

    def test_lock_and_symlink_protect_existing_paths(self):
        (self.output/'apply.lock').mkdir()
        self.assertNotEqual(self.job().returncode, 0)
        (self.output/'apply.lock').rmdir()
        (self.output/'export_new').symlink_to(self.live)
        self.assertNotEqual(self.job().returncode, 0)
        self.assertTrue((self.live/'old.txt').exists())


@unittest.skipUnless(os.environ.get('H720_RE_TEST_PROJECT'), 'optional real-Ghidra project-copy test')
class GhidraKnowledgeTests(unittest.TestCase):
    def test_recovery_reapply_conflicts_and_row_rollback(self):
        with tempfile.TemporaryDirectory(prefix='h720-re-test-') as temp:
            root = Path(temp)
            project = root/'project'
            shutil.copytree(os.environ['H720_RE_TEST_PROJECT'], project)
            types = root/'types.h'
            types.write_text('// RE_TYPE re_apply_test_type\treviewed\tsynthetic regression fixture\n'
                             'typedef struct { int value; } re_apply_test_type;\n')
            jumps = root/'jumps.tsv'
            rows = ['malformed row']
            for slot in (1, 6, 2, 3, 0):
                addr = 0x70000000 + slot*0x100
                rows.append(f'{addr:08x}\t{addr+0x80:08x}\t{3 if slot == 0 else 2}\tfixed\treviewed\tsynthetic fixture\ttest row')
            jumps.write_text('\n'.join(rows)+'\n')
            names = root/'names.tsv'
            names.write_text('addr\tname\tsignature\tcomment\ttrust\tevidence\tkind\n'
                             '70000400\tre_apply_scoped_name\t\t\treviewed\tsynthetic scoped-name fixture\tfunc\n'
                             '70000500\tre_apply_wrong\t\t\treviewed\tsynthetic conflicting-name fixture\tfunc\n')
            headless = os.environ.get('H720_RE_TEST_HEADLESS', '/opt/ghidra/current/support/analyzeHeadless')
            command = [headless, str(project), os.environ.get('H720_RE_TEST_NAME', 'halo'),
                       '-process', 'defaultHaloCE.xbe', '-noanalysis', '-scriptPath',
                       str(ROOT/'tools/re')+';'+str(ROOT/'tests/host')]

            def apply(setup=False):
                scripts = (['-preScript', 'ReApplyFixture.java', 'setup'] if setup else [])
                result = subprocess.run(command + scripts +
                                        ['-postScript', 'GhidraApplyKnowledge.java', str(types), str(jumps),
                                         '-postScript', 'GhidraApplyNames.java', str(names),
                                         '-postScript', 'ReApplyFixture.java', 'verify'],
                                        capture_output=True, text=True, timeout=180)
                log = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, log)
                self.assertIn('RE fixture verify complete', log, log)
                self.assertIn('CONFLICT jump line 1: expected 7 jump columns', log)
                self.assertIn('case outside executable code 70002000', log)
                self.assertIn('different existing switch override', log)
                self.assertIn('ROW_PROBLEM jump line 2: cannot disassemble case 70000110', log)
                self.assertIn('ROW_PROBLEM jump line 3: cannot recover function body', log)
                self.assertIn('Names saved: 1 accepted rows, 1 conflicts', log)
                self.assertIn('user name at 70000500 is re_apply_manual', log)
                return log

            first = apply(setup=True)
            self.assertIn('Knowledge saved: 2 accepted rows, 0 provisional/TODO skipped, 0 already-applied, '
                          '2 row problems (rolled back), 3 conflicts', first)
            second = apply()
            self.assertIn('OK already-applied jump line 6: 70000000 table=70000080', second)
            self.assertIn('Knowledge saved: 1 accepted rows, 0 provisional/TODO skipped, 1 already-applied, '
                          '2 row problems (rolled back), 3 conflicts', second)
            # A different table with identical ordered targets is still a real
            # conflict once the source table's identity has been recorded.
            rows[-1] = rows[-1].replace('70000080', '70000090')
            jumps.write_text('\n'.join(rows)+'\n')
            changed = apply()
            self.assertIn('different previously applied table/targets', changed)
            self.assertIn('0 already-applied, 2 row problems (rolled back), 4 conflicts', changed)


if __name__ == '__main__':
    unittest.main()
