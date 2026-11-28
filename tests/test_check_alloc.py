#!/usr/bin/env python3
"""test_check_alloc.py - tests for tests/check_alloc.py (task 044a): in-process snippets and temp trees, plus the script
run as a subprocess (exit code and output) on temp trees and on the real tree. No build, no emulation.
usage: python3 tests/test_check_alloc.py     exit 1 on any failure"""
import json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_alloc as A
REFCHECK_FIXTURES = {'src/mem64.c', 'src/hang.c', 'src/a.c', 'src/asm/a.asm'}  # virtual files of the temp trees

SCRIPT = os.path.join(HERE, 'check_alloc.py')


def sites(src, asm=False):
    return [(func, kind, tok) for _, func, kind, tok in A.sites_in(src, asm)]


def write_tree(root, files, modules=None):
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as fh: fh.write(text)
    os.makedirs(os.path.join(root, 'docs', 'modules'), exist_ok=True)
    with open(os.path.join(root, 'docs', 'modules', 'modules.json'), 'w') as fh:
        json.dump(modules or {'memory': ['src/mem64.c', 'src/seam_model_cache.c']}, fh)


def run_tree(files, baseline=None, modules=None):
    """copy the script and an empty baseline into a temp repo, add the files, run the check: (rc, stdout)"""
    root = tempfile.mkdtemp()
    try:
        os.makedirs(os.path.join(root, 'tests'))
        shutil.copy(SCRIPT, os.path.join(root, 'tests', 'check_alloc.py'))
        with open(os.path.join(root, 'tests', 'alloc_baseline.txt'), 'w') as fh: fh.write(baseline or '')
        write_tree(root, files, modules)
        r = subprocess.run([sys.executable, os.path.join(root, 'tests', 'check_alloc.py')], capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr
    finally:
        shutil.rmtree(root, ignore_errors=True)


class Strip(unittest.TestCase):
    def test_comments_and_strings_blanked_lines_kept(self):
        out = A.strip('a /* MmAllocateContiguousMemory\n */ b // XPhysicalAlloc\n"MmAllocateContiguousMemory" c', False)
        self.assertNotIn('MmAllocate', out); self.assertNotIn('XPhysical', out)
        self.assertEqual(out.count('\n'), 2)

    def test_asm_comment_is_semicolon(self):
        self.assertEqual(sites('mov eax, 1 ; MmAllocateContiguousMemory\n', asm=True), [])


class Sites(unittest.TestCase):
    def test_c_direct_call_is_a_site_in_its_function(self):
        src = 'static void *grab(void) {\n    return MmAllocateContiguousMemoryEx(4096, 0, 0, 4096, 4);\n}\n'
        self.assertEqual(sites(src), [('grab', 'name', 'MmAllocateContiguousMemoryEx')])

    def test_comment_only_mention_is_not_a_site(self):
        self.assertEqual(sites('/* XPhysicalAlloc(4096) is a comment only */\nint x;\n'), [])

    def test_wrapper_names_are_primitives(self):
        for name in ('se_kalloc', 'GS_KALLOC', 'gsurf_perm_alloc', 'gsurf_fbp_alloc', 'gsurf_mode_alloc',
                     'fr_contig_alloc', 'fb_pool_alloc'):
            self.assertEqual(len(sites('void f(void) { %s(4096, 4); }\n' % name)), 1, name)

    def test_wrapper_definition_is_its_own_function(self):
        src = 'u32 se_kalloc(u32 n, u32 prot)\n{\n    return gsurf_perm_alloc(n, prot);\n}\n'
        self.assertEqual(sites(src), [('se_kalloc', 'name', 'se_kalloc'), ('se_kalloc', 'name', 'gsurf_perm_alloc')])

    def test_prototype_is_file_scope(self):
        self.assertEqual(sites('u32 fr_contig_alloc(u32 n);\n'), [('<top>', 'name', 'fr_contig_alloc')])

    def test_xphysical_and_d3d_names(self):
        src = 'void f(void) { XPhysicalAlloc(1); D3D_AllocContiguousMemory(2); }\n'
        self.assertEqual([t for _, _, t in sites(src)], ['XPhysicalAlloc', 'D3D_AllocContiguousMemory'])

    def test_identifier_prefix_is_not_a_call(self):
        self.assertEqual(sites('%define ORDINAL_MmAllocateContiguous 0xA6\n', asm=True), [])

    def test_asm_pointer_prefix_is_a_site(self):
        src = 'resolve:\n    mov [ptr_MmAllocateContiguous], eax\n    ret\n'
        self.assertEqual(sites(src, asm=True), [('resolve', 'name', 'MmAllocateContiguous')])

    def test_asm_site_named_by_nearest_label(self):
        src = 'alpha:\n    ret\nbeta:\n    FR_KCALL call, ptr_MmAllocateContiguous, x\n.local:\n    ret\n'
        self.assertEqual(sites(src, asm=True), [('beta', 'name', 'MmAllocateContiguous')])

    def test_slot_spellings_normalised(self):
        for tok in ('0x1D6728', '0x001D6728', '0x1d6728', str(0x1D6728), '1D6728h', '0x1D66D4', str(0x1D66D4),
                    '0x0001D66D4'):
            self.assertEqual(len(sites('p = %s;\n' % tok)), 1, tok)

    def test_slot_call_encoding_spellings(self):
        self.assertEqual(len(sites('PATCH_D32 0x188B46, 0x1D672815, x\n', asm=True)), 1)
        self.assertEqual(len(sites('PATCH_D32 0x188B46, %d, x\n' % (0x1D6728 << 8 | 0x15), asm=True)), 1)

    def test_free_slot_and_neighbours_are_not_sites(self):
        self.assertEqual(sites('q = 0x1D66DC;\n'), [])
        self.assertEqual(sites('x = 0x1D67280;\n'), [])
        self.assertEqual(sites('x = %d;\n' % (0x1D6728 + 1)), [])

    def test_kernel_ordinals_165_166_any_spelling(self):
        for tok in ('165', '0xA5', '0x0A5', '166', '0xA6', '0x00A6'):
            self.assertEqual(len(sites('f = kx_export(%s);\n' % tok)), 1, tok)
        self.assertEqual(sites('f = kx_export(164);\n'), [])
        self.assertEqual(sites('f = kx_export(wr ? 236 : 219);\n'), [])


class Judge(unittest.TestCase):
    def _tree(self, files, modules=None):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        write_tree(root, files, modules or {'memory': ['src/mem64.c']})
        return root

    def test_deliberate_violation_fails(self):
        root = self._tree({'src/hang.c': 'void f(void) { MmAllocateContiguousMemory(4096); }\n'})
        offenders, allowed, stale = A.judge(A.scan(root), {}, set())
        self.assertEqual((offenders[0]['path'], offenders[0]['func']), ('src/hang.c', 'f'))

    def test_memory_module_is_exempt(self):
        root = self._tree({'src/mem64.c': 'void f(void) { MmAllocateContiguousMemory(4096); }\n'})
        self.assertEqual(A.judge(A.scan(root), {}, A.memory_files(root))[0], [])

    def test_baselined_function_passes_other_function_fails(self):
        root = self._tree({'src/a.c': 'void f(void) { XPhysicalAlloc(1); }\nvoid g(void) { XPhysicalAlloc(2); }\n'})
        offenders, allowed, stale = A.judge(A.scan(root), {'src/a.c:f': 'reason'}, set())
        self.assertEqual([(o['path'], o['func']) for o in offenders], [('src/a.c', 'g')])
        self.assertEqual(allowed, 1)

    def test_stale_baseline_reported(self):
        root = self._tree({'src/a.c': 'int x;\n'})
        self.assertEqual(A.judge(A.scan(root), {'src/a.c:gone': 'old'}, set())[2], ['src/a.c:gone'])

    def test_baseline_line_needs_reason(self):
        root = self._tree({})
        path = os.path.join(root, 'b.txt')
        with open(path, 'w') as fh: fh.write('# header\nsrc/a.c:f\nsrc/a.c:g why it is here\n')
        allow, bad = A.load_allow(path)
        self.assertEqual(allow, {'src/a.c:g': 'why it is here'})
        self.assertEqual([n for n, _ in bad], [2])

    def test_current_tree_is_clean_against_the_baseline(self):
        allow, bad = A.load_allow(A.BASELINE)
        self.assertEqual(bad, [])
        offenders, allowed, stale = A.judge(A.scan(A.ROOT), allow, A.memory_files(A.ROOT))
        self.assertEqual(offenders, [], offenders)
        self.assertEqual(stale, [])


class CliExit(unittest.TestCase):
    """the script itself: exit status and the offending path in the output, on temp trees"""
    VIOLATIONS = {
        'wrapper call': 'src/hang.c',
        'leading-zero slot': 'src/hang.c',
        'decimal slot': 'src/hang.c',
        'ordinal 0x0A5': 'src/hang.c',
    }

    def test_wrapper_call_fails(self):
        rc, out = run_tree({'src/hang.c': 'void f(void) { se_kalloc(4096, 4); }\n'})
        self.assertEqual(rc, 1); self.assertIn('FAIL src/hang.c:1 in f', out)

    def test_leading_zero_slot_fails(self):
        rc, out = run_tree({'src/hang.c': 'void f(void) { p = (void *)0x001D66D4; }\n'})
        self.assertEqual(rc, 1); self.assertIn('src/hang.c', out)

    def test_decimal_slot_fails(self):
        rc, out = run_tree({'src/hang.c': 'u32 p = %d;\n' % 0x1D6728})
        self.assertEqual(rc, 1); self.assertIn('src/hang.c', out)

    def test_ordinal_spelling_fails(self):
        rc, out = run_tree({'src/hang.c': 'void f(void) { kx_export(0x0A5); }\n'})
        self.assertEqual(rc, 1); self.assertIn('src/hang.c', out)

    def test_clean_tree_exits_zero(self):
        rc, out = run_tree({'src/hang.c': '/* se_kalloc(4096) in a comment */\nint x;\n',
                            'src/asm/a.asm': '%define ORDINAL_MmAllocateContiguous 0xA6\n'})
        self.assertEqual(rc, 0, out); self.assertIn('alloc:', out)

    def test_memory_module_exits_zero(self):
        rc, out = run_tree({'src/mem64.c': 'void f(void) { se_kalloc(4096, 4); }\n'})
        self.assertEqual(rc, 0, out)

    def test_baseline_allows_the_site(self):
        rc, out = run_tree({'src/hang.c': 'void f(void) { se_kalloc(4096, 4); }\n'}, baseline='src/hang.c:f reason\n')
        self.assertEqual(rc, 0, out)

    def test_stale_baseline_is_a_note(self):
        rc, out = run_tree({'src/hang.c': 'int x;\n'}, baseline='src/hang.c:gone reason\n')
        self.assertEqual(rc, 0, out); self.assertIn('note:', out)

    def test_baseline_without_reason_fails(self):
        rc, out = run_tree({'src/hang.c': 'int x;\n'}, baseline='src/hang.c:f\n')
        self.assertEqual(rc, 1, out)

    def test_real_tree_exits_zero(self):
        r = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main()
