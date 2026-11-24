"""Lexical and AST safety checks for the comment-only tree comparison."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools/ctx'))
import commentdiff as cd


class CommentDiff(unittest.TestCase):
    def test_c_literals_and_boundaries(self):
        a = 'int/**/x = 1; char *s = "/* retained */ //"; // history\n'
        b = 'int x=1; char *s="/* retained */ //"; /* fact */\n'
        self.assertEqual(cd.source_tokens(a, '.c'), cd.source_tokens(b, '.c'))
        for a, b in [('int x;', 'intx;'), ('x + + y;', 'x ++ y;'),
                     ('"a b"', '"ab"'), ('1e+2', '1e + 2'), ('L"x"', 'L "x"')]:
            self.assertNotEqual(cd.source_tokens(a, '.c'), cd.source_tokens(b, '.c'))

    def test_c_line_splicing_and_preprocessor(self):
        self.assertEqual(cd.source_tokens('// comment\\\ncontinued\nint x;', '.c'),
                         cd.source_tokens('int x;', '.c'))
        self.assertEqual(cd.source_tokens('#define X a \\\n + b\n', '.c'),
                         cd.source_tokens('#define X a + b\n', '.c'))
        self.assertNotEqual(cd.source_tokens('#define X\nint x;', '.c'),
                            cd.source_tokens('#define X int x;', '.c'))
        self.assertEqual(cd.strip_comments('a/* multi\nline */b', '.c').count('\n'), 1)

    def test_asm_quotes_paths_and_statements(self):
        a = 'db "a;b",\'D:\\\' ; comment\nret\n'
        b = 'db "a;b",\'D:\\\'\nret ; other\n'
        self.assertEqual(cd.source_tokens(a, '.asm'), cd.source_tokens(b, '.asm'))
        self.assertNotEqual(cd.source_tokens('mov eax, 1\nret', '.asm'),
                            cd.source_tokens('mov eax, 1 ret', '.asm'))
        self.assertIn('`a;\\`b`', cd.source_tokens('db `a;\\`b` ; comment', '.asm'))

    def test_python_docstrings_only(self):
        a = '"""old"""\ndef f():\n """contract"""\n return "kept"\n'
        b = 'def f():\n # contract\n return "kept"\n'
        self.assertEqual(cd.python_ast(a), cd.python_ast(b))
        self.assertNotEqual(cd.python_ast('x="old"'), cd.python_ast('x="new"'))
        self.assertNotEqual(cd.python_ast('x=1\n"expression"'), cd.python_ast('x=1'))

    def test_tree_changes_fail_closed(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            for root in (a, b):
                (Path(root) / 'src').mkdir()
                (Path(root) / 'src/a.c').write_text('int x; /* fact */')
            self.assertEqual(cd.compare(a, b), [])
            (Path(b) / 'src/a.c').write_text('int y;')
            self.assertIn('src/a.c: non-comment difference', cd.compare(a, b))
            (Path(b) / 'src/a.c').unlink()
            self.assertEqual(cd.compare(a, b), ['src/a.c: removed'])


if __name__ == '__main__':
    unittest.main()
