#!/usr/bin/env python3
"""Compare source trees after removing C/NASM comments and Python docstrings.

Usage: commentdiff.py BEFORE AFTER. Paths must already reflect folder moves.
C preprocessing tokens, NASM statement boundaries and quoted literals are retained.
Python build/context tools are compared by AST. Missing/added files fail closed.
"""
import argparse
import ast
import difflib
from pathlib import Path
import re

C_PART = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|/\*.*?\*/|//[^\n]*', re.S)
ASM_PART = re.compile(r'"[^"\n]*"|\'[^\'\n]*\'|`(?:\\.|[^`\\])*`|;[^\n]*')
LITERAL = r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\''
C_TOKEN = re.compile(r'(?:u8|[LuU])?(?:' + LITERAL + r')' + r'|[A-Za-z_]\w*|(?:\d|\.\d)(?:[eEpP][+-]|[\w.])*|%:%:|>>=|<<=|\.\.\.|##|->|\+\+|--|<<|>>|<=|>=|==|!=|&&|\|\||\*=|/=|%=|\+=|-=|&=|\^=|\|=|<:|:>|<%|%>|%:|[^\s]')
ASM_TOKEN = re.compile(r'"[^"\n]*"|\'[^\'\n]*\'|`(?:\\.|[^`\\])*`|[\w.$?@]+|<<|>>|==|!=|<=|>=|&&|\|\||[^\s]')


def strip_comments(text, suffix):
    """Replace comments with spaces; keep newlines, literals and token separation."""
    pattern = ASM_PART if suffix == '.asm' else C_PART
    def replace(match):
        value = match[0]
        comment = value.startswith(';') if suffix == '.asm' else value.startswith(('/*', '//'))
        return re.sub(r'[^\n]', ' ', value) if comment else value
    return pattern.sub(replace, text)


def source_tokens(text, suffix):
    # C splices lines before recognizing comments, including continued // comments.
    if suffix != '.asm':
        text = re.sub(r'\\\r?\n', '', text)
    clean = strip_comments(text, suffix)
    result = []
    for line in clean.splitlines():
        tokens = (ASM_TOKEN if suffix == '.asm' else C_TOKEN).findall(line)
        if not tokens:
            continue
        result.extend(tokens)
        if suffix == '.asm' or tokens[0] in ('#', '%:'):
            result.append('<EOL>')
    return result


class WithoutDocstrings(ast.NodeTransformer):
    """Ignore only true module/class/function docstrings, never string expressions."""
    def visit_Module(self, node):
        self.generic_visit(node)
        if (node.body and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)):
            node.body.pop(0)
        return node

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = visit_Module


def python_ast(text):
    return ast.dump(WithoutDocstrings().visit(ast.parse(text)), include_attributes=False)


def sources(root):
    result = {p.relative_to(root) for p in (root / 'src').rglob('*')
              if p.suffix in ('.c', '.h', '.asm') and 'gen' not in p.relative_to(root).parts}
    result.update(p.relative_to(root) for p in (root / 'tools').glob('build*.py'))
    result.update(p.relative_to(root) for p in (root / 'tools/ctx').glob('*.py'))
    return result


def compare(before, after):
    """Return human-readable differences; compare every selected file in both trees."""
    before, after = Path(before), Path(after)
    left, right = sources(before), sources(after)
    differences = []
    for rel in sorted(left | right):
        if rel not in left or rel not in right:
            differences.append(str(rel) + (': added' if rel not in left else ': removed'))
            continue
        a, b = ((root / rel).read_text() for root in (before, after))
        a, b = ((python_ast(a), python_ast(b)) if rel.suffix == '.py' else
                (source_tokens(a, rel.suffix), source_tokens(b, rel.suffix)))
        if a != b:
            differences.append(str(rel) + ': non-comment difference')
            differences.extend(list(difflib.unified_diff(
                a.splitlines() if isinstance(a, str) else a,
                b.splitlines() if isinstance(b, str) else b,
                fromfile='before/' + str(rel), tofile='after/' + str(rel), lineterm=''))[:40])
    return differences


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before', type=Path)
    parser.add_argument('after', type=Path)
    args = parser.parse_args(argv)
    differences = compare(args.before, args.after)
    for line in differences:
        print(line)
    print('%d non-comment differences' % sum(': non-comment difference' in x or x.endswith((': added', ': removed')) for x in differences))
    return int(bool(differences))


if __name__ == '__main__':
    raise SystemExit(main())
