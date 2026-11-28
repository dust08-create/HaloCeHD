#!/usr/bin/env python3
"""test_check_hotpath.py - unit tests for tests/check_hotpath.py (task 048c): source snippets, no emulation.
usage: python3 tests/test_check_hotpath.py     exit 1 on any failure"""
import os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_hotpath as C
REFCHECK_FIXTURES = {'tests/x.py', 'tests/a.py'}  # virtual file names of the snippets


def offenders(src, allow=None):
    """the offenders of one snippet, after the allowlist (dict 'file:function' -> reason)"""
    found, _ = C.find(src, 'tests/x.py')
    return [f for f in found if '%s:%s' % (f[0], f[1]) not in (allow or {})]


class HotPathCheck(unittest.TestCase):
    def test_unbounded_code_hook_flagged(self):
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_CODE, cb)')), 1)

    def test_bounded_code_hook_ok(self):
        self.assertEqual(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=0x1000, end=0x1010)'), [])
        self.assertEqual(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=0x1000, end=0x1000)'), [])
        self.assertEqual(offenders('mu.hook_add(UC_HOOK_CODE, cb, None, 0x1000, 0x1FFF)'), [])   # positional, 0x1000 bytes

    def test_wide_literal_range_flagged(self):
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=0x3CD000, end=0x444FFF)')), 1)
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_CODE, cb, None, 0x1000, 0x2000)')), 1)  # 0x1001 bytes

    def test_inverted_range_flagged(self):
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=0x2000, end=0x1000)')), 1)

    def test_missing_begin_or_end_flagged(self):
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=0x1000)')), 1)
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_CODE, cb, end=0x1000)')), 1)

    def test_same_name_wide_flagged(self):
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=CAVE, end=CAVE + 0x90000)')), 1)

    def test_same_name_small_ok(self):
        self.assertEqual(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=ad, end=ad + 0x20)'), [])
        self.assertEqual(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=ad, end=ad)'), [])
        self.assertEqual(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=S["x"], end=S["x"] + 3)'), [])

    def test_different_names_flagged(self):
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=CLO, end=CHI)')), 1)
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=BASE, end=BASE + PB + 0x3000)')), 1)
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_CODE, cb, begin=0x10, end=S["x"])')), 1)

    def test_allowlisted_function_ok(self):
        src = 'def f():\n    mu.hook_add(UC_HOOK_CODE, cb)\n'
        self.assertEqual(len(offenders(src)), 1)
        self.assertEqual(offenders(src, allow={'tests/x.py:f': 'reason'}), [])
        # module level is keyed '<module>'; a different function is not covered
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_CODE, cb)', allow={'tests/x.py:g': 'r'})), 1)
        self.assertEqual(offenders('mu.hook_add(UC_HOOK_CODE, cb)', allow={'tests/x.py:<module>': 'r'}), [])

    def test_uc_native_helper_ok(self):
        src = ('c = uc_native.counter(mu, 0x3CD000, 0x444FFF)\n'
               'f = uc_native.code_filter(mu, cb, {0x1000}, 0, -1)\n')
        self.assertEqual(offenders(src), [])

    def test_combined_flags_flagged(self):
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, cb)')), 1)
        self.assertEqual(len(offenders('mu.hook_add(UC_HOOK_INTR | UC_HOOK_CODE, cb)')), 1)
        self.assertEqual(offenders('mu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, cb, begin=0x10, end=0x1f)'), [])

    def test_subscript_type_flagged(self):
        self.assertEqual(len(offenders('mu.hook_add(e["UC_HOOK_CODE"], cb)')), 1)

    def test_other_hook_types_ignored(self):
        self.assertEqual(offenders('mu.hook_add(UC_HOOK_INTR, cb)'), [])
        self.assertEqual(offenders('mu.hook_add(UC_HOOK_INSN, cb, None, 1, 0, UC_X86_INS_IN)'), [])
        self.assertEqual(offenders('mu.hook_add(htype, cb)'), [])        # the type is a variable: not judged

    def test_direct_ctypes_call_not_a_hook_add(self):
        self.assertEqual(offenders('uc_native._uclib.uc_hook_add(mu._uch, h, UC_HOOK_CODE, cfn, ud, 1, 0)'), [])

    def test_allowlist_lines_need_reason(self):
        import tempfile
        with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False, encoding='utf-8') as fh:
            fh.write('# comment\n\ntests/a.py:f a real reason\ntests/b.py:g\n')
        try:
            allow, bad = C.load_allow(fh.name)
        finally:
            os.unlink(fh.name)
        self.assertEqual(allow, {'tests/a.py:f': 'a real reason'})
        self.assertEqual([n for n, _ in bad], [4])


if __name__ == '__main__':
    unittest.main(verbosity=1)
