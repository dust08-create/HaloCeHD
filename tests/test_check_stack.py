#!/usr/bin/env python3
"""test_check_stack.py - tests for tests/check_stack.py (task 044a) and the C frame flag: in-process snippets, the script
as a subprocess on temp trees (exit code and output) and on the real tree, and the C flag on a compiled snippet.
usage: python3 tests/test_check_stack.py     exit 1 on any failure"""
import os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.append(os.path.join(os.path.dirname(HERE), 'tools'))     # append, not insert: tools/re/ would shadow `re`
import check_alloc as A
import check_stack as S
import build_c as B
REFCHECK_FIXTURES = {'src/asm/a.asm', 'src/a.c'}  # virtual files of the temp trees

SCRIPT = os.path.join(HERE, 'check_stack.py')


def run_tree(asm, baseline=''):
    """a temp repo with the script, the alloc helper it imports, an asm file and a baseline: (rc, stdout)"""
    root = tempfile.mkdtemp()
    try:
        os.makedirs(os.path.join(root, 'tests')); os.makedirs(os.path.join(root, 'src', 'asm'))
        for name in ('check_stack.py', 'check_alloc.py'):
            shutil.copy(os.path.join(HERE, name), os.path.join(root, 'tests', name))
        with open(os.path.join(root, 'tests', 'stack_baseline.txt'), 'w') as fh: fh.write(baseline)
        with open(os.path.join(root, 'src', 'asm', 'a.asm'), 'w') as fh: fh.write(asm)
        r = subprocess.run([sys.executable, os.path.join(root, 'tests', 'check_stack.py')], capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr
    finally:
        shutil.rmtree(root, ignore_errors=True)


class Literals(unittest.TestCase):
    def test_spellings(self):
        self.assertEqual(S.literal('4096'), 4096)
        self.assertEqual(S.literal('0x1000'), 4096)
        self.assertEqual(S.literal('1000h'), 4096)
        self.assertEqual(S.literal('0C0h'), 0xC0)
        self.assertEqual(S.literal('dword 9000'), 9000)
        self.assertEqual(S.literal('-9000'), -9000)

    def test_constant_arithmetic(self):
        self.assertEqual(S.literal('4096+8'), 4104)
        self.assertEqual(S.literal('0x1000*2'), 8192)
        self.assertEqual(S.literal('(0x800 << 1) | 4'), 0x1004)

    def test_not_constant(self):
        for s in ('FRAME', 'eax', '[ebp+8]', '__import__("os")', '1<<100', '9**9', ''):
            self.assertIsNone(S.literal(s), s)


class Reservations(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(S.reservation('sub', '9000'), 9000)
        self.assertEqual(S.reservation('add', '-9000'), 9000)
        self.assertEqual(S.reservation('add', '9000'), 0)          # positive add releases
        self.assertEqual(S.reservation('lea', '9000'), 9000)
        self.assertIsNone(S.reservation('sub', 'FRAME'))


class Scan(unittest.TestCase):
    def test_deliberate_violation_found(self):
        off, judged, biggest = S.scan(_tree({'src/asm/a.asm': 'big:\n    sub esp, 4097\n    ret\n'}))
        self.assertEqual([(o['path'], o['func'], o['n']) for o in off], [('src/asm/a.asm', 'big', 4097)])

    def test_each_hole_is_an_offender(self):
        for line in ('add esp,-9000', 'sub esp, dword 9000', 'lea esp, [esp-9000]', 'sub esp, 4096+8',
                     'sub esp, 0x1000*2', 'sub esp, FRAME', 'sub esp, [ebp+8]', 'add esp, FRAME'):
            off, _, _ = S.scan(_tree({'src/asm/a.asm': 'f:\n    %s\n    ret\n' % line}))
            self.assertEqual(len(off), 1, line)

    def test_clean_forms_pass(self):
        off, judged, biggest = S.scan(_tree({'src/asm/a.asm':
            'f:\n    sub esp, 528 ; sub esp, 9999\n    sub esp, 0x34\n    add esp, 9000\n    sub esp, 0x800*2\n    ret\n'}))
        self.assertEqual(off, [])
        self.assertEqual(judged, 4)

    def test_comment_ignored(self):
        self.assertEqual(S.scan(_tree({'src/asm/a.asm': 'f:\n    ret ; sub esp, 9000\n'}))[0], [])

    def test_c_files_not_scanned_by_this_check(self):
        self.assertEqual(S.scan(_tree({'src/a.c': 'void f(void) { char b[9000]; (void)b; }\n'}))[0], [])

    def test_judge_baseline_and_stale(self):
        off, _, _ = S.scan(_tree({'src/asm/a.asm': 'f:\n    sub esp, FRAME\n    ret\n'}))
        self.assertEqual(S.judge(off, {'src/asm/a.asm:f': 'reason'}), ([], []))
        self.assertEqual(S.judge([], {'src/asm/a.asm:old': 'r'})[1], ['src/asm/a.asm:old'])

    def test_current_tree_passes(self):
        off, _, _ = S.scan(S.ROOT)
        allow, bad = A.load_allow(S.BASELINE)
        self.assertEqual(bad, [])
        self.assertEqual(S.judge(off, allow), ([], []))


def _tree(files):
    root = tempfile.mkdtemp()
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as fh: fh.write(text)
    return root


class CliExit(unittest.TestCase):
    def test_holes_fail_with_path(self):
        for line in ('add esp,-9000', 'sub esp, dword 9000', 'lea esp, [esp-9000]', 'sub esp, 4096+8',
                     'sub esp, 0x1000*2', 'sub esp, 8192'):
            rc, out = run_tree('f:\n    %s\n    ret\n' % line)
            self.assertEqual(rc, 1, line + '\n' + out)
            self.assertIn('src/asm/a.asm:2 in f', out, line)

    def test_symbolic_operand_fails_as_not_constant(self):
        rc, out = run_tree('f:\n    sub esp, FRAME\n    ret\n')
        self.assertEqual(rc, 1); self.assertIn('not a constant', out); self.assertIn('src/asm/a.asm', out)

    def test_clean_exits_zero(self):
        rc, out = run_tree('f:\n    sub esp, 0x800*2\n    add esp, 9000\n    ret\n')
        self.assertEqual(rc, 0, out); self.assertIn('stack:', out)

    def test_baselined_symbol_exits_zero(self):
        rc, out = run_tree('f:\n    sub esp, FRAME\n    ret\n', baseline='src/asm/a.asm:f symbolic frame, reviewed\n')
        self.assertEqual(rc, 0, out)

    def test_stale_is_a_note(self):
        rc, out = run_tree('f:\n    ret\n', baseline='src/asm/a.asm:gone reason\n')
        self.assertEqual(rc, 0, out); self.assertIn('note:', out)

    def test_baseline_without_reason_fails(self):
        rc, out = run_tree('f:\n    ret\n', baseline='src/asm/a.asm:f\n')
        self.assertEqual(rc, 1, out)

    def test_real_tree_exits_zero(self):
        r = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


@unittest.skipUnless(shutil.which(B.CC), 'no ' + B.CC)
class CFrameFlag(unittest.TestCase):
    """the frame error is in the real C flags (tools/build_c.py) in every flavour and fires on a big local array"""
    def _compile(self, body, flags):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        src = os.path.join(d, 'f.c')
        with open(src, 'w') as fh: fh.write(body)
        return subprocess.run([B.CC] + flags + ['-c', src, '-o', os.path.join(d, 'f.o')], capture_output=True, text=True)

    BIG = 'int f(void) { volatile char buf[5000]; buf[0] = 1; return buf[4999]; }\n'
    SMALL = 'int f(void) { volatile char buf[64]; buf[0] = 1; return buf[63]; }\n'

    def test_flag_is_in_the_real_flags(self):
        self.assertIn('-Werror=frame-larger-than=4096', B.CFLAGS)
        self.assertIn('-Werror=frame-larger-than=4096', B.cflags())

    def test_big_frame_is_an_error_in_release_flags(self):
        r = self._compile(self.BIG, B.cflags())
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('larger than 4096', r.stderr)

    def test_big_frame_fails_the_strict_build(self):
        self.assertNotEqual(self._compile(self.BIG, B.cflags() + B.STRICT).returncode, 0)

    def test_small_frame_is_clean(self):
        r = self._compile(self.SMALL, B.cflags() + B.STRICT)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == '__main__':
    unittest.main()
