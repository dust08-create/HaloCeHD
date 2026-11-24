#!/usr/bin/env python3
"""Check authored repository file references (stdlib only).

Scan src, tools, tests, docs and root Markdown. Generated codemap snapshots are
immutable inputs to a later regeneration job, so they are not authored references.
Check rooted repository paths, Markdown links, quoted includes and bare filenames.
Resolve relative to the referring file, repository root, then an existing suffix.
URLs, absolute machine/console paths, globs, placeholders and ignored build/capture
outputs are not claims that a source file exists. Test fixture paths explicitly
created in the same test file are local virtual files, not repository references.
Print each dangling reference as file:line: target; exit 1 if any remain.
"""
import argparse
import ast
import io
import posixpath
import tokenize
from pathlib import Path
import re
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
EXT = r'(?:md|c|h|asm|py|pyw|json|tsv|txt|sh|java|html|css|js|inc)'
TOKEN = re.compile(r'(?<![\w./\\:-])(?:\.\.?/)?(?:[\w.-]+/)+[\w.-]+\.' + EXT + r'(?![\w/])', re.I)
BARE = re.compile(r'(?<![\w./-])(?:[\w-]+\.md)(?![\w/])|`([\w-]+\.(?:c|h|asm|py|sh|json|tsv|txt))`')
LINK = re.compile(r'\]\(([^)]+)\)')
URL = re.compile(r'(?<![\w./])(?:https?://|[A-Za-z]:[\\/]|/[\w.-]+/)[^\s`\'"<>]*')
# Generated includes are supplied by the compiler/host-harness setup, not tracked source.
GENERATED_INCLUDES = {'fr_imports.h', 'fut.inc'}
GENERATED_OUTPUTS = {'docs/codemap/map.html', 'docs/codemap/map-data.js', 'docs/codemap/source-data.js'}
OUTPUT_ROOTS = ('builds/', 'telemetry/', 'screenshots/', 'captures/', 'src/gen/', 're/export/', 're/maps/', 'base/', '../agent/', 'agent/', 'gen/', 'hw_lease.d/')


def authored_files(root):
    paths = set(root.glob('*.md'))
    for directory in ('src', 'tools', 'tests', 'docs'):
        paths.update(p for p in (root / directory).rglob('*') if p.is_file())
    return sorted(p for p in paths if p.is_file() and p.suffix.lower() in
                  {'.md', '.c', '.h', '.asm', '.py', '.pyw', '.json', '.tsv', '.txt', '.sh', '.java', '.html'}
                  and not p.relative_to(root).as_posix().startswith(('docs/codemap/', 'src/gen/'))
                  and '__pycache__' not in p.parts)


def fixture_paths(text, suffix):
    """Only literal destinations of fixture-writing calls, never all test strings."""
    if suffix != '.py': return set()
    try: tree = ast.parse(text)
    except SyntaxError: return set()
    result = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args: continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else ''
        if name in ('put', 'write'):
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and '\n' not in arg.value:
                result.add(arg.value)
        if name in ('write_text', 'write_bytes', 'mkdir') and isinstance(func, ast.Attribute):
            for part in ast.walk(func.value):
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    result.add(part.value)
        if isinstance(node, ast.Call) and name == 'task' and node.args:
            value = node.args[0]
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                result.add(value.value)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'REFCHECK_FIXTURES' for t in node.targets):
            try: result.update(ast.literal_eval(node.value))
            except (ValueError, TypeError): pass
    return result


def prose_text(text, suffix):
    """Bare filenames are prose, not Python attributes such as decoder attributes."""
    if suffix != '.py': return text
    lines = text.splitlines(keepends=True)
    result = [list(re.sub(r'[^\n]', ' ', line)) for line in lines]
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type not in (tokenize.COMMENT, tokenize.STRING): continue
            (a, b), (c, d) = tok.start, tok.end
            for row in range(a-1, c):
                left, right = (b if row == a-1 else 0), (d if row == c-1 else len(lines[row]))
                result[row][left:right] = lines[row][left:right]
    except (tokenize.TokenError, IndentationError): pass
    return ''.join(''.join(line) for line in result)


def references(text, suffix='.md'):
    prose = prose_text(text, suffix).splitlines()
    for number, line in enumerate(text.splitlines(), 1):
        # Mask only external paths, retaining positions for deterministic reporting.
        masked = URL.sub(lambda m: ' ' * len(m[0]), line)
        found = [(m.start(), m[0]) for m in TOKEN.finditer(masked)]
        found += [(m.start(1), m[1]) for m in re.finditer(r'^\s*[#%]include\s+"([^"]+)"', masked)]
        found += [(m.start(), m[1] or m[0]) for m in BARE.finditer(URL.sub(lambda m: ' ' * len(m[0]), prose[number-1]))]
        for m in LINK.finditer(masked) if suffix == '.md' else ():
            target = m[1].split(' ', 1)[0].strip('<>')
            if target and not target.startswith('#'):
                found.append((m.start(1), target))
        seen = set()
        for pos, target in sorted(found):
            target = unquote(target.split('#', 1)[0])
            target = re.sub(r':\d+(?::\d+)?$', '', target)
            # A wildcard / template path names a set or an output, not a literal file.
            prefix = masked[max(0, pos-2):pos]
            if any(c in target for c in '*?{}<>$') or prefix.endswith(('*', '<', '{', '$')): continue
            if target not in seen:
                seen.add(target)
                yield number, target


def check(root):
    root = Path(root).resolve()
    files = authored_files(root)
    basenames = {}
    for p in root.rglob('*'):
        if (p.is_file() and not any(part in ('.git', '_inputs', '__pycache__') for part in p.relative_to(root).parts)
                and not p.relative_to(root).as_posix().startswith(OUTPUT_ROOTS)):
            basenames.setdefault(p.name, []).append(p)
    findings = []
    for source in files:
        text = source.read_text(encoding='utf-8', errors='replace')
        fixtures = fixture_paths(text, source.suffix)
        for line, target in references(text, source.suffix):
            if target in fixtures or any(f.endswith('/' + target) for f in fixtures) or target.startswith(OUTPUT_ROOTS): continue
            generated = {posixpath.normpath(target), posixpath.normpath((source.relative_to(root).parent/target).as_posix())}
            if generated & GENERATED_OUTPUTS: continue
            if target in GENERATED_INCLUDES: continue
            if '/' in target and re.fullmatch(r'[A-Z][A-Z_]*', target.split('/')[0]): continue
            if (source.parent / target).exists() or (root / target).exists(): continue
            if any(p.as_posix().endswith('/' + target) for p in basenames.get(Path(target).name, [])): continue
            findings.append((source.relative_to(root).as_posix(), line, target))
    return sorted(set(findings))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo', nargs='?', type=Path, default=ROOT)
    args = parser.parse_args(argv)
    findings = check(args.repo)
    for source, line, target in findings:
        print(f'{source}:{line}: {target}')
    print(f'{len(findings)} dangling references')
    return bool(findings)


if __name__ == '__main__':
    raise SystemExit(main())
