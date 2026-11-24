#!/usr/bin/env python3
"""Offline gate integration tests; all commits and worktrees are synthetic."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'tools/ctx/fragcheck.py'
sys.path.insert(0, str(SCRIPT.parent))
import codemap


class FragmentationGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'repo'
        self.root.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Synthetic test')
        self.git('config', 'commit.gpgsign', 'false')
        self.source = ('static unsigned char spare[2048], small[128];\n'
                       'static int old_clamp(int x) { return x < 0 ? 0 : x; }\n'
                       'static int old_plus(int x) { return x + 1; }\n')
        self.put('src/core.c', self.source)
        self.put('src/gpu_own.c', '#define GOR_TEST 1u\n')
        self.put('docs/RESOURCES.md', '# Resource notes\nFuture cache is reserved.\n')
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], stderr=subprocess.PIPE).decode().strip()

    def put(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'Synthetic fixture', '--allow-empty')
        return self.git('rev-parse', 'HEAD')

    def run_gate(self, head=None, text=False, base=None, cwd=None):
        args = [sys.executable, str(SCRIPT), base or self.base]
        if head is not None: args.append(head)
        if not text: args.append('--json')
        proc = subprocess.run(args, cwd=cwd or self.root, text=True, capture_output=True)
        self.assertEqual(proc.stderr, '')
        if text: return proc.returncode, proc.stdout
        result = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, result['exit_code'])
        return result

    def change(self, code):
        self.put('src/core.c', self.source + code)
        return self.commit()

    def findings(self, result, rule):
        return [f for f in result['findings'] if f['rule'] == rule]

    def test_unchanged_and_dirty_worktree_are_ignored_and_no_files_written(self):
        self.put('src/core.c', self.source + 'static char huge[999999];\n')
        before = {p.relative_to(self.root) for p in self.root.rglob('*') if '.git' not in p.parts}
        self.assertEqual(self.run_gate()['status'], 'OK')
        after = {p.relative_to(self.root) for p in self.root.rglob('*') if '.git' not in p.parts}
        self.assertEqual(before, after)

    def test_duplicate_comments_spacing_and_long_bodies_fail(self):
        long = ' '.join('x += %d;' % i for i in range(150))
        self.source += 'int old_long(int x) { ' + long + ' return x; }\n'
        self.put('src/core.c', self.source)
        self.base = self.commit()
        self.change('int new_plus(int x) { /* copy */ return x+1; }\n'
                    'int new_long(int x) { ' + long + ' return x; }\n')
        r = self.run_gate()
        self.assertEqual(r['exit_code'], 2)
        found = self.findings(r, 'exact_duplicate')
        self.assertEqual({f['name'] for f in found}, {'new_plus', 'new_long'})
        self.assertTrue(all(len(f['body_hash']) == 64 for f in found))

    def test_changed_existing_function_can_introduce_a_duplicate(self):
        self.put('src/core.c', self.source.replace('x < 0 ? 0 : x', 'x + 1'))
        self.commit()
        self.assertTrue(self.findings(self.run_gate(), 'exact_duplicate'))

    def test_new_pair_duplicates_and_literals_remain_distinct(self):
        self.change('int first(void) { return consume("hello world"); }\n'
                    'int second(void) { return consume("helloworld"); }\n')
        self.assertEqual(self.run_gate()['status'], 'OK')
        self.change('int first(void) { return consume("hello world"); }\n'
                    'int second(void) { return consume("hello world"); }\n')
        self.assertEqual(self.run_gate()['exit_code'], 2)

    def test_old_duplicates_and_line_shifts_are_not_repeated(self):
        self.source += 'int copied(int x) { return x + 1; }\n'
        self.put('src/core.c', self.source)
        self.base = self.commit()
        self.put('src/core.c', '\n\n/* Shift only. */\n' + self.source)
        self.commit()
        self.assertEqual(self.run_gate()['status'], 'OK')

    def test_name_stem_and_purpose_suggest_existing_helpers(self):
        self.change('int new_clamp(int x) { return x < 5 ? 5 : x; }\n'
                    'float new_sqrt(float x) { return x * x; }\n')
        r = self.run_gate()
        self.assertEqual(r['status'], 'WARN')
        f = self.findings(r, 'helper_reimplementation')
        self.assertEqual(len(f), 2)
        self.assertTrue(all(x['existing']['name'] == 'old_clamp' for x in f))

    def test_small_resource_nearest_by_bytes_and_boundary(self):
        self.change('static char scratch[1800], boundary[65536];\n')
        r = self.run_gate()
        self.assertEqual(r['exit_code'], 1)
        found = {f['name']: f for f in self.findings(r, 'new_resource')}
        self.assertEqual(found['scratch']['size_bytes'], 1800)
        self.assertEqual(found['scratch']['existing']['name'], 'spare')
        self.assertEqual(found['boundary']['level'], 'WARN')

    def test_large_static_local_and_allocation_and_added_notes(self):
        self.change('#define BIG (17u * 4096u)\n'
                    'void fresh(void) { static char local_cache[BIG]; void *p = malloc(BIG); }\n')
        r = self.run_gate()
        found = self.findings(r, 'new_resource')
        self.assertEqual(len(found), 2)
        self.assertTrue(all(f['level'] == 'FAIL' and f['size_bytes'] == 69632 for f in found))
        self.put('docs/RESOURCES.md', '# Resource notes\nlocal_cache and p: 68 KiB each; spare cannot be reused.\n')
        self.commit()
        found = self.findings(self.run_gate(), 'new_resource')
        self.assertTrue(all(f['level'] == 'WARN' and f['note'] for f in found))

    def test_existing_or_unrelated_documentation_does_not_excuse_large_resource(self):
        self.change('static char cache[70000];\n')
        self.put('docs/RESOURCES.md', '# Resource notes\nFuture cache is reserved.\nUnrelated scratch notes.\n')
        self.commit()
        self.assertEqual(self.run_gate()['exit_code'], 2)

    def test_second_identical_allocation_is_new(self):
        self.source += 'void boot(void) { malloc(4096); }\n'
        self.put('src/core.c', self.source)
        self.base = self.commit()
        self.put('src/core.c', self.source.replace('malloc(4096);', 'malloc(4096); malloc(4096);'))
        self.commit()
        found = self.findings(self.run_gate(), 'new_resource')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['size_bytes'], 4096)

    def test_unknown_sizes_warn_without_guessing(self):
        self.change('static struct mystery unknown[123456];\nvoid boot(void) { malloc(runtime_bytes()); }\n')
        r = self.run_gate()
        found = self.findings(r, 'new_resource')
        self.assertEqual(len(found), 2)
        self.assertTrue(all(f['size_bytes'] is None and f['level'] == 'WARN' for f in found))

    def test_calloc_and_pool_size_arguments(self):
        self.change('void boot(void) { calloc(1024, 128); ExAllocatePool(0, 70000); realloc(0, 80000); }\n')
        found = self.findings(self.run_gate(), 'new_resource')
        self.assertEqual({f['size_bytes'] for f in found}, {131072, 70000, 80000})
        self.assertTrue(all(f['level'] == 'FAIL' for f in found))

    def test_macro_size_growth_is_checked_and_reductions_are_ignored(self):
        self.source += '#define COUNT 100000\nstatic char cache[COUNT];\n'
        self.put('src/core.c', self.source)
        self.base = self.commit()
        self.put('src/core.c', self.source.replace('100000', '200000'))
        self.commit()
        self.assertEqual(self.findings(self.run_gate(), 'new_resource')[0]['size_bytes'], 200000)
        self.put('src/core.c', self.source.replace('100000', '50000'))
        self.commit()
        self.assertEqual(self.run_gate()['status'], 'OK')

    def test_fresh_smaller_allocation_is_still_an_addition(self):
        self.source += 'void boot(void) { malloc(4096); }\n'
        self.put('src/core.c', self.source)
        self.base = self.commit()
        self.put('src/core.c', self.source.replace('malloc(4096);', 'malloc(4096); malloc(1024);'))
        self.commit()
        found = self.findings(self.run_gate(), 'new_resource')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['size_bytes'], 1024)

    def test_asm_buffers_and_allocations(self):
        self.put('src/asm/new.asm', 'cache: times 70000 db 0\nboot:\n push dword 8192\n call MmAllocateContiguousMemory\n ret\n')
        self.commit()
        found = self.findings(self.run_gate(), 'new_resource')
        self.assertEqual({f['size_bytes'] for f in found}, {70000, 8192})
        self.assertEqual(self.run_gate()['exit_code'], 2)

    def test_inferred_c_strings_and_asm_strings_with_parentheses(self):
        self.change('static char cache[] = "' + 'x' * 70000 + '";\n')
        self.put('src/asm/strings.asm', "message: db 'status(0=opened)', 0\n")
        self.commit()
        found = {f['name']: f for f in self.findings(self.run_gate(), 'new_resource')}
        self.assertEqual(found['cache']['size_bytes'], 70001)
        self.assertEqual(found['cache']['level'], 'FAIL')
        self.assertEqual(found['message']['size_bytes'], 17)

    def test_surface_creation_and_documented_target(self):
        self.change('void target(void) { CreateRenderTarget(256, 256, D3DFMT_A8R8G8B8, 0); }\n')
        self.put('docs/modules/memory.md', '# Targets\n| id / case | globals | size | memory | written | read | valid | active |\n'
                 '| quarter | q | 256x256 | 256 KB | post | post | frame | all |\n')
        self.commit()
        found = self.findings(self.run_gate(), 'new_resource')
        self.assertEqual(len(found), 2)
        self.assertEqual(next(f['size_bytes'] for f in found if f['name'] != 'quarter'), 262144)
        self.assertTrue(all(f['resource_kind'] == 'render target' for f in found))

    def test_gpu_sites_outside_and_inside_known_regions(self):
        self.change('void draw(void) { push_begin(2); PUSH_HDR(0x123, 1); PUSH_EMIT(0); push_end(); }\n')
        self.assertEqual(len(self.findings(self.run_gate(), 'gpu_own')), 4)
        self.change('void draw(void) { gown_begin(GOR_TEST); push_begin(2); PUSH_HDR(0x123, 1); PUSH_EMIT(0); push_end(); gown_end(GOR_TEST, GO_PB); }\n')
        self.assertFalse(self.findings(self.run_gate(), 'gpu_own'))

    def test_region_mention_or_unmatched_or_unknown_region_does_not_authorize_push(self):
        for body in ('use(GOR_TEST); push_begin(2);',
                     'gown_begin(GOR_TEST); push_begin(2);',
                     'gown_begin(GOR_FAKE); push_begin(2); gown_end(GOR_FAKE, 0);'):
            self.change('void draw(void) { ' + body + ' }\n')
            self.assertEqual(len(self.findings(self.run_gate(), 'gpu_own')), 1)

    def test_raw_reports_must_use_gown_report_even_in_region(self):
        self.change('#define RAW_ENTRY ((unsigned (*)(unsigned))0x181080u)\n'
                    'void draw(void) { gown_begin(GOR_TEST); RAW_ENTRY(0); gown_end(GOR_TEST, 0); }\n')
        r = self.run_gate()
        self.assertEqual(r['exit_code'], 2)
        self.assertIn('raw report', self.findings(r, 'gpu_own')[0]['message'])

    def test_gpu_macro_bodies_and_literal_report_calls(self):
        self.change('#define EMIT_COMMAND(v) PUSH_EMIT(v)\n'
                    'void report(void) { ((unsigned (*)(unsigned))0x181080u)(0); }\n')
        found = self.findings(self.run_gate(), 'gpu_own')
        self.assertEqual({f['name'] for f in found}, {'PUSH_EMIT', '0x181080'})

    def test_gown_report_still_requires_region(self):
        self.change('void mark(void) { gown_report(0); }\n')
        self.assertEqual(self.run_gate()['exit_code'], 2)
        self.change('void mark(void) { gown_begin(GOR_TEST); gown_report(0); gown_end(GOR_TEST, 0); }\n')
        self.assertFalse(self.findings(self.run_gate(), 'gpu_own'))

    def test_asm_gpu_region_and_ownership_file(self):
        self.put('src/asm/draw.asm', 'draw:\n push GOR_TEST\n call OCC_gown_begin\n push 2\n call OCC_push_begin\n push 0\n push GOR_TEST\n call OCC_gown_end\n ret\n')
        self.put('src/gpu_own.c', '#define GOR_TEST 1u\nvoid own(void) { push_begin(1); }\n')
        self.commit()
        self.assertFalse(self.findings(self.run_gate(), 'gpu_own'))

    def test_old_gpu_violation_is_not_repeated_but_removing_ownership_is(self):
        body = 'void draw(void) { gown_begin(GOR_TEST); push_begin(2); gown_end(GOR_TEST, 0); }\n'
        self.source += body + 'void bad(void) { push_end(); }\n'
        self.put('src/core.c', self.source)
        self.base = self.commit()
        self.put('src/core.c', '\n' + self.source)
        self.commit()
        self.assertEqual(self.run_gate()['status'], 'OK')
        self.put('src/core.c', self.source.replace('gown_begin(GOR_TEST);', ''))
        self.commit()
        self.assertEqual(len(self.findings(self.run_gate(), 'gpu_own')), 1)

    def test_capped_text_complete_json_and_invalid_ref(self):
        self.change(''.join('static char buf_%d[1];\n' % i for i in range(50)))
        code, text = self.run_gate(text=True)
        self.assertEqual(code, 1)
        self.assertLessEqual(len(text.splitlines()), 40)
        self.assertIn('more findings', text)
        self.assertEqual(len(self.run_gate()['findings']), 50)
        self.assertEqual(self.run_gate(base='does-not-exist')['exit_code'], 2)

    def test_explicit_refs_and_linked_worktree(self):
        head = self.change('static char recent[20];\n')
        self.assertEqual(self.run_gate(head=self.base)['status'], 'OK')
        linked = Path(self.tmp.name) / 'linked'
        self.git('worktree', 'add', '--detach', str(linked), head)
        self.assertEqual(self.run_gate(cwd=linked)['status'], 'WARN')

    def test_living_doc_stale_only_for_modules_with_a_doc_that_did_not_change(self):
        self.put('docs/modules/modules.json', '{"geaa": ["src/seam*.c"], "culler": ["src/occ*.c"]}\n')
        self.put('docs/modules/geaa.md', '# GEAA: current design\n')
        self.put('src/seam_x.c', 'int seam_x(void) { return 1; }\n')
        self.put('src/occ_a.c', 'int occ_a(int x) { return x * 7; }\n')
        base = self.commit()
        self.put('src/seam_x.c', 'int seam_x(void) { return 2; }\n')
        self.put('src/occ_a.c', 'int occ_a(int x) { return x * 9; }\n')
        head = self.commit()
        result = self.run_gate(head=head, base=base)
        stale = self.findings(result, 'living_doc_stale')
        # culler has no doc yet, so only geaa can warn
        self.assertEqual([(f['name'], f['level'], f['file']) for f in stale], [('geaa', 'WARN', 'src/seam_x.c')])
        self.assertEqual((result['status'], result['exit_code']), ('WARN', 1))
        self.put('src/seam_x.c', 'int seam_x(void) { return 3; }\n')
        self.put('docs/modules/geaa.md', '# GEAA: current design, updated\n')
        head2 = self.commit()
        self.assertEqual(self.findings(self.run_gate(head=head2, base=base), 'living_doc_stale'), [])
        text = self.run_gate(head=head, base=base, text=True)[1]
        self.assertIn('WARN living_doc_stale src/seam_x.c:1 geaa:', text)

    def test_in_memory_codemap_matches_disk_scan(self):
        disk = codemap.build_index(self.root)
        sources = {p.relative_to(self.root).as_posix(): p.read_text() for p in self.root.rglob('*')
                   if p.is_file() and '.git' not in p.parts}
        memory = codemap.build_index(self.root, sources=sources)
        for key in ('symbols', 'resources', 'calls', 'docs', 'files'):
            self.assertEqual(disk[key], memory[key])


if __name__ == '__main__':
    unittest.main()
