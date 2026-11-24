#!/usr/bin/env python3
"""Deterministic, conservative source index. Python 3 stdlib; no compiler or LLM.

Usage: codemap.py [REPO]. Generates SYMBOLS.tsv, CALLS.tsv, FILES.md,
MODULES.md, RESOURCES.md, HELPERS.md and PIPELINE.md. Import build_index() for
fresh retrieval without trusting stale generated reports. See README.md here.
"""
import argparse
import ast
import bisect
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path
import re
import fnmatch
import posixpath
import tempfile

ROOT = Path(__file__).resolve().parents[2]
IDENT = r'[A-Za-z_]\w*'
WORDS = re.compile(IDENT)
CALL = re.compile(r'\b(' + IDENT + r')\s*\(')
KW = set('if for while switch return sizeof do else case _Static_assert __attribute__'.split())
C_FUNC = re.compile(r'(?m)(?:^|(?<=[;}]))[ \t\n]*(?P<type>[A-Za-z_][\w \t*]*?)[ \t*]+(?P<name>' + IDENT + r')\s*\((?P<args>[^;{}]*?)\)\s*\{')
ASM_LABEL = re.compile(r'^\s*([A-Za-z_][\w.]*)\s*:\s*(.*)')
ASM_DATA = re.compile(r'^(?:(?:times)\s+(.+?)\s+)?(d[bwdq]|res[bwdq])\s+(.+)', re.I)
ALLOC = re.compile(r'(?:MmAllocate\w*|ExAllocate\w*|\w*alloc\w*|\w*Create(?:Tex(?:ture)?|RenderTarget|DepthStencilSurface|ImageSurface)\w*)$', re.I)
STOP_ALLOC = re.compile(r'(?:free|untrack|note|fail|bytes|count|peak|init)', re.I)


def masked(text):
    """Blank comments and literals, preserving positions and newlines."""
    return re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
                  lambda m: re.sub(r'[^\n]', ' ', m.group()), text, flags=re.S)


def split_args(text):
    out, start, depth = [], 0, 0
    for i, c in enumerate(text):
        if c in '([{': depth += 1
        elif c in ')]}': depth -= 1
        elif c == ',' and depth == 0:
            out.append(text[start:i].strip()); start = i + 1
    return out + [text[start:].strip()]


def close_at(text, start, left='(', right=')'):
    depth = 0
    for i in range(start, len(text)):
        if text[i] == left: depth += 1
        elif text[i] == right:
            depth -= 1
            if depth == 0: return i
    return len(text) - 1


def summary(lines, line):
    for i in range(line - 2, max(-1, line - 5), -1):
        s = lines[i].strip()
        if s.startswith(('/*', '//', ';', '*')):
            s = s.strip(' ;/*-')
            if len(s) > 3: return s[:160]
        elif s: break
    return ''


def conditions(lines):
    """Keep branch expressions, including nested #elif/#else, without evaluating."""
    stack, result = [], []
    for line in lines:
        result.append(' && '.join('('+x[1]+')' for x in stack) or 'all')
        m = re.match(r'\s*[#%](ifdef|ifndef|if|elifdef|elifndef|elif|else|endif)\b\s*(.*)', line)
        if not m: continue
        op, expr = m.groups(); expr = re.split(r'//|/\*|;', expr)[0].strip()
        if op in ('ifdef', 'ifndef', 'if'):
            value = ('defined(%s)' % expr if op == 'ifdef' else
                     '!defined(%s)' % expr if op == 'ifndef' else expr)
            stack.append(([value], value))
        elif op in ('elif', 'elifdef', 'elifndef', 'else') and stack:
            if op in ('elifdef', 'elifndef'):
                expr = ('!' if op == 'elifndef' else '') + 'defined(%s)' % expr
                op = 'elif'
            seen, _ = stack[-1]
            value = '!(' + ' || '.join(seen) + ')'
            if op == 'elif': value += ' && (' + expr + ')'
            stack[-1] = (seen + ([expr] if op == 'elif' else []), value)
        elif op == 'endif' and stack: stack.pop()
    return result


def location(item):
    return '%s:%d' % (item['file'], item['line'])


def symbol_key(item):
    return location(item) + ':' + item['name']


def symbol(name, kind, rel, line, end, signature, body, flavour, exported=True, note=''):
    return dict(name=name, kind=kind, file=rel, line=line, end=end, signature=signature,
                body=body, flavour=flavour, exported=exported, summary=note,
                calls=[], reads=[], writes=[], addresses=[], phases=[], regions=[])


def c_scan(rel, text):
    clean = masked(text)
    # Remove preprocessing from syntax, but retain its line/offset mapping.
    for attr in list(re.finditer(r'\b__attribute__\s*\(', clean))[::-1]:
        opening = clean.find('(', attr.start())
        end = close_at(clean, opening) + 1
        clean = clean[:attr.start()] + re.sub(r'[^\n]', ' ', clean[attr.start():end]) + clean[end:]
    syntax_lines, continuation = [], False
    for line in clean.splitlines(keepends=True):
        directive = continuation or bool(re.match(r'^[ \t]*#', line))
        syntax_lines.append(re.sub(r'[^\n]', ' ', line) if directive else line)
        continuation = directive and line.rstrip().endswith('\\')
    syntax = ''.join(syntax_lines)
    lines = text.splitlines(); cond = conditions(lines)
    starts = [0] + [m.end() for m in re.finditer('\n', text)]
    line_at = lambda p: bisect.bisect_right(starts, p)
    # Alternative branches can contain alternative opening braces sharing one close.
    # Restore the entry depth at #else/#elif instead of counting both alternatives.
    depth, depths, branches = 0, [], []
    for original, line in zip(clean.splitlines(keepends=True), syntax_lines):
        directive = re.match(r'\s*#(if|ifdef|ifndef|elif|else|endif)\b', original)
        if directive:
            op = directive[1]
            if op in ('if','ifdef','ifndef'): branches.append([depth,[]])
            elif op in ('else','elif') and branches:
                branches[-1][1].append(depth); depth = branches[-1][0]
            elif op == 'endif' and branches:
                base, endings = branches.pop(); depth = max(endings+[depth])
        for c in line:
            depths.append(depth); depth += (c == '{') - (c == '}')
    funcs, spans, globals_ = [], [], []
    for m in C_FUNC.finditer(syntax):
        a = m.start('type'); b = m.end() - 1
        if depths[a] != 0 or m['name'] in KW: continue
        end = next((i for i in range(b+1,len(syntax)) if syntax[i]=='}' and depths[i]==1),len(syntax)-1)
        line = line_at(a)
        funcs.append(symbol(m['name'], 'func', rel, line, line_at(end),
                            ' '.join(text[a:b].split()), clean[b:end+1], cond[line-1],
                            'static' not in m['type'].split(), summary(lines, line)))
        funcs[-1]['raw_body'] = text[b:end+1]
        funcs[-1]['body_line'] = line_at(b)
        spans.append((a, end + 1))
    def declaration(decl, off, end, local=False):
        if not decl or decl.startswith(('typedef', 'extern', '_Static_assert')): return
        decl = re.sub(r'\{.*\}', '', decl, flags=re.S).strip()
        if not decl or re.fullmatch(r'(?:struct|enum|union)\s+\w+', decl): return
        parts = split_args(decl)
        first = re.match(r'(?P<type>(?:(?:static|const|volatile|unsigned|signed|long|short)\s+)*(?:struct\s+\w+|enum\s+\w+|\w+))\s+(?P<rest>.+)', parts[0], re.S)
        if not first: return
        typ = first['type']; parts[0] = first['rest']
        for part in parts:
            lhs = part.split('=', 1)[0].strip()
            m = re.fullmatch(r'(?P<ptr>(?:[\s*]|const\s+)*)(?P<name>' + IDENT + r')\s*(?P<dims>(?:\[[^\]]*\]\s*)*)', lhs)
            if not m: continue
            pos = clean.find(m['name'], off, end)
            line = line_at(pos if pos >= 0 else off)
            dims = re.findall(r'\[([^\]]*)\]', m['dims'])
            size = ' * '.join('(%s)' % d for d in dims) + (' * sizeof(%s%s)' % (typ.replace('static ', ''), m['ptr'].strip()) if dims else '')
            if dims and any(not d for d in dims): size = 'sizeof(%s) (inferred array bounds)' % m['name']
            globals_.append(dict(name=m['name'], file=rel, line=line, type=typ,
                                 dims=dims, flavour=cond[line-1], static='static' in typ.split(),
                                 size=size, local=local, kind='array' if dims else 'global', summary=summary(lines, line)))
    # Top-level declarations; initializers may themselves contain braces / commas.
    outside = list(syntax)
    for a, b in spans:
        outside[a:b] = re.sub(r'[^\n]', ' ', syntax[a:b])
        for m in re.finditer(r'\bstatic\s+', syntax[a:b]):
            off = a+m.start(); end = syntax.find(';', off, b)
            if end >= 0: declaration(syntax[off:end], off, end, local=True)
    outside = ''.join(outside)
    start, depth = 0, 0
    for i, c in enumerate(outside):
        depth += (c == '{') - (c == '}')
        if c != ';' or depth: continue
        decl = outside[start:i].strip(); off = start + len(outside[start:i]) - len(outside[start:i].lstrip())
        start = i + 1
        declaration(decl, off, i)
    return funcs, globals_


def asm_scan(rel, text):
    lines = text.splitlines(); cond = conditions(lines)
    labels, globals_ = [], []
    pending, current_data = None, None
    for i, raw in enumerate(lines):
        code = raw.split(';')[0].strip()
        m = ASM_LABEL.match(code)
        bare = re.match(r'^(\w+)\s+((?:times\s+.+?\s+)?(?:d[bwdq]|res[bwdq])\s+.+)', code, re.I)
        thunk = re.match(r'GM_THUNK\s+(\w+),\s*(GM_\w+)', code)
        if m or bare:
            name, rest = (m or bare).groups(); pending = (name, i+1)
            current_data = None; labels.append((name, i+1, False))
        elif thunk:
            labels.append((thunk[1], i+1, True)); pending = current_data = None
            continue
        elif pending and code and not code.startswith(('ALIGN', '%')):
            name, _ = pending; rest = code
        elif current_data and ASM_DATA.match(code):
            rest = code
        else: continue
        d = ASM_DATA.match(rest)
        if d:
            count, directive, value = d.groups()
            unit = {'b': 1, 'w': 2, 'd': 4, 'q': 8}[directive[-1].lower()]
            n = value if directive.lower().startswith('res') else str(len(split_args(value)))
            if directive.lower() == 'db' and re.search(r'["\']', value): n = 'bytes(%s)' % value
            size = '(%s) * (%s) * %d bytes' % (count or '1', n, unit)
            if current_data:
                current_data['size'] += ' + '+size; current_data['scalar'] = False
            else:
                ln = pending[1]
                current_data = dict(name=name, file=rel, line=ln, type=directive,
                                    dims=[count or n], size=size, flavour=cond[ln-1], static=False,
                                    kind='asm data', scalar=(not count and n == '1'), summary=summary(lines,ln))
                globals_.append(current_data)
            pending = None
        elif rest.strip(): pending = current_data = None
    data_names = {g['name'] for g in globals_}
    funcs = []
    for j, (name, line, thunk) in enumerate(labels):
        if name in data_names: continue
        end = labels[j+1][1] - 1 if j+1 < len(labels) else len(lines)
        if thunk: end = line
        body = '\n'.join(l.split(';')[0] for l in lines[line-1:end])
        funcs.append(symbol(name, 'label', rel, line, end, name + ':', body, cond[line-1], note=summary(lines, line)))
    return funcs, globals_


def resolve(name, file, by_name):
    """Prefer file-local definitions; OCC_ names refer to the C include unit."""
    candidates = by_name.get(name, [])
    if not candidates and name.startswith('OCC_'): candidates = by_name.get(name[4:], [])
    local = [s for s in candidates if s['file'] == file]
    return local or [s for s in candidates if name.startswith('OCC_') or not file or file in s.get('visible_from', ()) or not s.get('static', not s.get('exported', True))]


def accesses(body, name, asm=False):
    read = write = False
    if asm:
        operand_pattern = re.compile(r'\[[^\]]*\b' + re.escape(name) + r'\b[^\]]*\]')
        for line in body.splitlines():
            if name not in line: continue
            parts = line.strip().split(None, 1)
            if len(parts) < 2: continue
            op, args = parts
            if op == 'lea': continue  # address, not data
            operands = split_args(args)
            for j, operand in enumerate(operands):
                if not operand_pattern.search(operand): continue
                dest = j == 0 and op in ('mov movzx movsx add sub and or xor inc dec not neg xchg xadd pop setz setnz'.split())
                write |= dest
                read |= not dest or op not in ('mov', 'pop', 'setz', 'setnz')
    else:
        for m in re.finditer(r'\b' + re.escape(name) + r'\b', body):
            before, after = body[max(0, m.start()-3):m.start()], body[m.end():]
            # Consume array/member paths before checking for a store.
            tail = re.sub(r'^(?:\s*\[[^\]]*\]|\s*(?:->|\.)\s*\w+)*', '', after)
            assign = re.match(r'\s*(\+\+|--|(?:<<|>>|[+*/%&|^\-])?=(?!=))', tail)
            change = re.search(r'(?:\+\+|--)\s*$', before)
            addr = re.search(r'&\s*$', before)
            # Pointers passed to calls can be read and/or written; mark both as candidates.
            call_arg = re.search(r'(?:\(|,)\s*$', before)
            write |= bool(assign or change or addr or call_arg)
            read |= not assign or assign[1] != '=' or bool(change or addr)
    return read, write


def lifetime(name, context, static=False):
    text = (name + ' ' + context).lower()
    if static: return 'boot (static storage; contents may change each frame)'
    if re.search(r'per.mode|mode_alloc|mode switch|per.map|map.load|bsp.load', text): return 'per-map/mode (hint)'
    if re.search(r'per.frame|transient|shot|burst|scratch', text): return 'per-frame/transient (hint)'
    if re.search(r'boot|perm|never freed', text): return 'boot/persistent (hint)'
    return 'unknown (inspect free/reset path)'


def asm_calls(body):
    pattern = r'\b(?:call|jmp|j[a-z]{1,3})\s+(?:dword\s+)?\[?(\w+)|FR_KCALL\s+\w+,\s*([^,\n]+),\s*(\w+)'
    for m in re.finditer(pattern, body):
        direct, original, wrapper = m.groups()
        yield (direct or (original.strip() if ALLOC.fullmatch(original.strip()) else wrapper)), m.start(), m.end()


def asm_arguments(body, before):
    """Bounded straight-line push/mov/shift hints, never follow control flow."""
    registers, pushes = {}, []
    for line in body[:before].splitlines()[-24:]:
        code = re.sub(r'^\s*\.\w+:', '', line).strip()
        m = re.match(r'mov\s+(e[a-z]{2}),\s*(.+)',code)
        if m: registers[m[1]] = registers.get(m[2],m[2])
        m = re.match(r'(shr|shl)\s+(e[a-z]{2}),\s*(.+)',code)
        if m: registers[m[2]] = '(%s %s %s)' % (registers.get(m[2],m[2]), '>>' if m[1]=='shr' else '<<',m[3])
        m = re.match(r'push\s+(?:dword\s+)?(.+)',code)
        if m: pushes.append(registers.get(m[1],m[1]))
        if re.match(r'(?:call|ret|FR_KCALL)\b',code): registers.clear(); pushes.clear()
    return pushes


def allocation_sites(index):
    resources, seen, sites = [], set(), []
    # index['allocation_sites'] keeps EVERY call site (registers, call-site
    # duplicates, unnamed results) for fragcheck; index['resources'] gets only
    # the named-storage subset described below.
    # Allocations describe persistent named storage, not expression results or
    # stack temporaries. OCC_ aliases are the assembly view of C globals.
    storage = defaultdict(list)
    for g in index['globals']: storage[g['name']].append(g)
    registers = set('eax ebx ecx edx esi edi esp ebp ax bx cx dx al bl cl dl'.split())
    declared = {(g['file'], g['name']) for g in index['resources']}
    for s in index['symbols']:
        if s['kind'] not in ('func', 'label'): continue
        body = s['body']; asm = s['kind'] == 'label'
        matches = [(m[1],m.start(),m.end()) for m in CALL.finditer(body)] if not asm else list(asm_calls(body))
        for callee, begin, finish in matches:
            if not ALLOC.fullmatch(callee) or STOP_ALLOC.search(callee): continue
            line = s['line'] + body[:begin].count('\n')
            # C bodies start at the opening brace, whose line may follow the signature.
            if not asm: line += s['body_line'] - s['line']
            bare = None
            if not asm:
                opening = body.find('(', begin); end = close_at(body, opening)
                args = split_args(body[opening+1:end])
                prefix = body[max(body.rfind(';', 0, begin), body.rfind('{', 0, begin))+1:begin]
                assigned = re.search(r'([A-Za-z_]\w*(?:(?:->|\.)\w+|\[[^\]]+\])*)\s*=\s*(?:\([^()]*\)\s*)*$', prefix)
                name = assigned[1] if assigned else ''
                bare = re.fullmatch(r'\s*', prefix[:assigned.start(1)]) if assigned else None
                size_arg = 1 if callee in ('se_palloc', 'sem_talloc') or 'Create' in callee else 0
                if re.search(r'realloc|aligned_alloc|ExAllocatePool', callee, re.I): size_arg = 1
                if callee == 'posix_memalign': size_arg = 2
                size = args[size_arg] if len(args) > size_arg else 'unknown'
                if callee.lower() == 'calloc' and len(args) >= 2: size = '(%s) * (%s)' % tuple(args[:2])
                if 'Create' in callee: size = 'dimensions/format: ' + ', '.join(args)
            else:
                pushes = asm_arguments(body,begin)
                size = pushes[-1] if pushes else 'unknown (register / tail-call ABI)'
                if 'create' in callee.lower(): size = 'dimensions/ABI args: '+', '.join(reversed(pushes))
                # Only accept a direct return-value store before another call,
                # branch, label or overwrite of eax. [edi] is not a data label.
                name = ''
                for following in body[finish:].splitlines()[:9]:
                    code = following.strip()
                    if re.match(r'(?:call|j\w+|ret|FR_KCALL)\b|\w[\w.]*:', code): break
                    assigned = re.fullmatch(r'mov\s+\[(\w+)\],\s*eax', code)
                    if assigned:
                        name = assigned[1]; break
                    if re.match(r'(?:mov|pop|xor|lea|add|sub|and|or)\s+eax\b', code): break
            fallback = name or '%s result in %s' % (callee, s['name'])
            if asm and not name:
                for following in body[finish:].splitlines()[:9]:
                    m = re.search(r'\bmov\s+\[(\w+)(?:[^\]]*)\],\s*eax\b', following)
                    if m: fallback = m[1]; break
            context = '\n'.join(index['files'][s['file']]['text'].splitlines()[max(0,line-5):line+3])
            site = dict(name=fallback, file=s['file'], line=line, owner=s['file'], kind='allocation via '+callee,
                        size=size, flavour=' && '.join(dict.fromkeys(v for v in (s['flavour'],index['files'][s['file']]['conditions'][line-1]) if v!='all')) or 'all',
                        lifetime=lifetime(fallback, context + ' ' + callee + ' ' + s['name']), readers=[], writers=[location(s)+' '+s['name']])
            sites.append(site)
            base = re.match(IDENT, name)
            canonical = base[0].removeprefix('OCC_') if base else ''
            destinations = []
            if base and base[0] not in registers:
                destinations = resolve(canonical, s['file'], storage)
                destinations = [g for g in destinations if not g.get('local') or
                                (g['file'] == s['file'] and s['line'] <= g['line'] <= s['end'])]
                # Unresolved asm labels / plain assignments stay in RESOURCES for
                # the gate but are 'transient': no description, not in the map.
                if not destinations and not (asm or bare): continue
            elif 'create' in callee.lower(): name = fallback
            else: continue
            identity = (s['file'], name)
            if identity in seen or identity in declared: continue
            seen.add(identity)
            resources.append(dict(site, name=name, transient=not destinations))
    index['allocation_sites'] = sites
    return resources


def source_paths(root, sources, pattern):
    """Relative paths from disk, or an immutable in-memory Git tree."""
    if sources is None:
        return sorted(p.relative_to(root).as_posix() for p in root.glob(pattern) if p.is_file())
    return sorted(p for p in sources if Path(p).match(pattern))


def source_text(root, sources, rel):
    return sources[rel] if sources is not None else (root / rel).read_text(encoding='utf-8', errors='replace')


def design_sections(root, sources=None):
    result = []
    for rel in sorted(set(source_paths(root, sources, 'docs/modules/*.md') +
                          source_paths(root, sources, 'docs/ARCHITECTURE.md'))):
        path = Path(rel)
        lines = source_text(root, sources, rel).splitlines()
        start, heading = 0, path.stem
        for i, line in enumerate(lines + ['# END']):
            if line.startswith('#'):
                if i > start:
                    result.append(dict(name=heading, file=rel, line=start+1,
                                       end=i, text='\n'.join(lines[start:i])))
                start, heading = i, line.lstrip('# ').strip()
    return result


def doc_resources(index, sources=None):
    rel = 'docs/modules/memory.md'
    path = index['root'] / rel
    if sources is not None:
        if rel not in sources: return []
    elif not path.exists(): return []
    out, mod = [], False
    for i, line in enumerate(source_text(index['root'], sources, rel).splitlines(), 1):
        if line.startswith('### Mod targets'): mod = True
        if line.startswith('## 3'): break
        if not line.startswith('|') or line.startswith('|---'): continue
        cols = [x.strip() for x in line.strip('|').split('|')]
        if len(cols) != 8 or cols[0] in ('id / case', 'target'): continue
        name, glob, size, memory, writers, readers, valid, active = cols
        owners = sorted({s['file'] for s in index['symbols'] if s['name'] in re.findall(r'`(\w+)`', glob+' '+name)})
        out.append(dict(name=re.sub(r'[*`]', '', name), file=rel, line=i, owner=', '.join(owners) or ('mod (documented)' if mod else 'Halo / D3D (stock)'),
                        kind='documented target (H/M/G confidence retained)', size=size+'; '+memory,
                        flavour=active, lifetime=valid+'; active: '+active, readers=[readers], writers=[writers]))
    return out


def build_index(root=ROOT, sources=None, include_maps=True):
    """Build without writing reports; sources optionally maps repo paths to text."""
    root = Path(root).resolve()
    index = dict(root=root, include_maps=include_maps, regions={}, symbols=[], globals=[], files={}, resources=[], calls=[], hooks=[], phases={}, maps=[], docs=[])
    paths = sorted(p for p in (sources if sources is not None else source_paths(root, None, 'src/**/*'))
                   if p.startswith('src/') and 'gen' not in Path(p).parts and
                   (sources is not None or (root / p).is_file()))
    # Preserve the original top-level tools/tests Python inventory, including ctx itself.
    paths += sorted({p for pattern in ('tools/*.py', 'tests/*.py', 'tools/ctx/*.py')
                     for p in source_paths(root, sources, pattern)})
    for rel in paths:
        path = Path(rel); text = source_text(root, sources, rel); lines = text.splitlines()
        purpose = next((l.strip(' ;/*#"') for l in lines[:8] if len(l.strip(' ;/*#"')) > 8), '')[:180]
        index['files'][rel] = dict(purpose=purpose, lines=len(lines), text=text, conditions=conditions(lines))
        if path.suffix in ('.c', '.h'):
            funcs, glob = c_scan(rel, text)
        elif path.suffix == '.asm': funcs, glob = asm_scan(rel, text)
        else:
            funcs, glob = [], []
            py_ends = {n.lineno: n.end_lineno for n in ast.parse(text).body} if path.suffix == '.py' else {}
            for i, line in enumerate(lines if path.suffix == '.py' else [], 1):
                m = re.match(r'^(?:def|class)\s+(\w+)', line)
                if m: funcs.append(symbol(m[1], 'py', rel, i, py_ends.get(i, i), line, '', 'all'))
        index['symbols'].extend(funcs); index['globals'].extend(glob)
    includes = defaultdict(set)
    inherited = defaultdict(set)
    for rel, f in index['files'].items():
        for i, line in enumerate(f['text'].splitlines()):
            m = re.match(r'\s*[#%]include\s+"([^"\n]+)"', line)
            if not m: continue
            target = posixpath.normpath((Path(rel).parent / m[1]).as_posix())
            if target in index['files']:
                includes[rel].add(target); includes[target].add(rel)
                inherited[target].add(f['conditions'][i])
    static_macros = set()
    for f in index['files'].values():
        static_macros.update(re.findall(r'^\s*#define\s+(\w+)\s+[^\n]*\bstatic\b', f['text'], re.M))
    for item in index['symbols']+index['globals']:
        seen, todo = set(), [item['file']]
        while todo:
            rel = todo.pop()
            if rel in seen: continue
            seen.add(rel); todo.extend(includes[rel]-seen)
        item['visible_from'] = seen
        branch = inherited[item['file']]
        if branch and 'all' not in branch:
            item['flavour'] = '('+' || '.join(sorted(branch))+') && ('+item['flavour']+')'
        if item.get('signature'):
            for macro in re.findall(r'\b[A-Z][A-Z_]+\b', item['signature'].split('(')[0]):
                if macro in static_macros:
                    item['exported'] = False
    by_name, global_names = defaultdict(list), defaultdict(list)
    for s in index['symbols']: by_name[s['name']].append(s)
    for g in index['globals']: global_names[g['name']].append(g)
    # NASM maps usually have real/virtual/length/name or real/virtual/name columns.
    for rel in (source_paths(root, sources, 'builds/*.map') if include_maps else []):
        path = Path(rel); index['maps'].append(rel)
        for i, line in enumerate(source_text(root, sources, rel).splitlines(), 1):
            m = re.match(r'^\s*(?:[0-9A-Fa-f]{4,16}\s+){1,3}([A-Za-z_][\w.]*)\s*$', line)
            if not m: continue
            name = m[1]
            targets = resolve(name, '', global_names) or resolve(name, '', by_name)
            for target in targets: target.setdefault('maps', []).append('%s:%d' % (rel, i))
            if not targets:
                index['globals'].append(dict(name=name, file=rel, line=i, type='map-only symbol', dims=[], size='unknown', flavour=path.stem, static=False, kind='map-only', summary='owner/access unknown'))
    global_names = defaultdict(list)
    for g in index['globals']: global_names[g['name']].append(g)
    index['by_name'] = by_name
    global_readers, global_writers = defaultdict(list), defaultdict(list)
    global_set = set(global_names)
    for s in index['symbols']:
        asm = s['kind'] == 'label'; body = s['body']
        names = [name for name,_,_ in asm_calls(body)] if asm else CALL.findall(body)
        for name in sorted(set(names) - KW):
            for target in resolve(name, s['file'], by_name):
                if target is not s and target['kind'] != 'py':
                    edge = (symbol_key(s), symbol_key(target))
                    index['calls'].append(edge); s['calls'].append(symbol_key(target))
        candidates = set(WORDS.findall(body)) & global_set
        for name in sorted(candidates):
            read, write = accesses(body, name, asm)
            address = asm and not read and not write
            if address: s['addresses'].append(name)
            for g in resolve(name, s['file'], global_names):
                if g.get('local') and not (g['file']==s['file'] and s['line']<=g['line']<=s['end']): continue
                if read:
                    s['reads'].append(g['name']); global_readers[symbol_key(g)].append(location(s)+' '+s['name'])
                if write:
                    s['writes'].append(g['name']); global_writers[symbol_key(g)].append(location(s)+' '+s['name'])
                if address:
                    note=location(s)+' '+s['name']+' (address; indirect access unknown)'
                    global_readers[symbol_key(g)].append(note); global_writers[symbol_key(g)].append(note)
        if asm:
            for name in sorted(set(re.findall(r'\[(OCC_\w+)', body))):
                read, write = accesses(body, name, True)
                for g in resolve(name, s['file'], global_names):
                    if read:
                        s['reads'].append(name[4:]); global_readers[symbol_key(g)].append(location(s)+' '+s['name'])
                    if write:
                        s['writes'].append(name[4:]); global_writers[symbol_key(g)].append(location(s)+' '+s['name'])
        s['regions'] = sorted(set(re.findall(r'\bGOR_\w+', body)))
    index['calls'] = sorted(set(index['calls']))
    for g in index['globals']:
        if (not g['dims'] or g.get('scalar')) and not re.search(r'gsurf|buffer|pool|ring|surf|target', g['name']+' '+g['type'], re.I): continue
        index['resources'].append(dict(g, owner=g['file'], lifetime=lifetime(g['name'], g['summary'], True),
                                       readers=global_readers[symbol_key(g)], writers=global_writers[symbol_key(g)]))
    index['resources'] += allocation_sites(index) + doc_resources(index, sources)
    # Alternate build declarations and repeated allocation calls do not create
    # additional storage objects. Retain every declaration site in the report.
    objects = {}
    for resource in index['resources']:
        key = (resource['file'], resource['name'])
        if key in objects:
            first = objects[key]
            first.setdefault('sites', [location(first)]).append(location(resource))
            first['flavour'] = ' || '.join(dict.fromkeys((first['flavour'], resource['flavour'])))
            for access in ('readers', 'writers'):
                first[access] = sorted(set(first[access] + resource[access]))
        else:
            objects[key] = resource
    index['resources'] = list(objects.values())
    # Attach accesses to dynamic allocation entries by the root of the assigned lvalue.
    for r in index['resources']:
        if not r['kind'].startswith('allocation'): continue
        if ' result in ' in r['name']: continue
        base = re.match(IDENT, r['name'])[0]
        if base.startswith('OCC_'): base=base[4:]
        for s in index['symbols']:
            if base in s['reads']: r['readers'].append(location(s)+' '+s['name'])
            if base in s['writes']: r['writers'].append(location(s)+' '+s['name'])
        r['readers'] = sorted(set(r['readers'])); r['writers'] = sorted(set(r['writers']))
    index['docs'] = design_sections(root, sources)
    add_phases(index)
    return index


def add_phases(index):
    """Phase numbers are frame markers; GOR_* numbers are ownership ids, NOT order."""
    for rel, f in index['files'].items():
        if not rel.endswith('.asm'): continue
        if 'src/asm/40_gpu_timing.asm' in index['files'] and rel != 'src/asm/40_gpu_timing.asm': continue
        for i, line in enumerate(f['text'].splitlines(), 1):
            m = re.match(r'\s*(GM_\w+)\s+equ\s+(\d+)\b', line)
            if m and int(m[2]) <= 25 and m[1] not in ('GM_N', 'GM_PH', 'GM_NSETS', 'GM_LITE'):
                index['phases'][m[1]] = dict(number=int(m[2]), file=rel, line=i)
    for rel, f in index['files'].items():
        for i, line in enumerate(f['text'].splitlines(),1):
            m = re.match(r'\s*[#%]define\s+(GOR_\w+)\s+(\d+)',line)
            if m: index['regions'][m[1]] = dict(number=int(m[2]),file=rel,line=i)
    for s in index['symbols']:
        if s['kind'] == 'label':
            s['phases'] = sorted(set(re.findall(r'\bGM_\w+', s['body'])) & index['phases'].keys())
    hook_file = 'src/asm/11_patch_table.asm'
    if hook_file in index['files']:
        for i, line in enumerate(index['files'][hook_file]['text'].splitlines(), 1):
            m = re.search(r'^\s*PATCH_D32\s+(.+?),\s*(.+?),\s*(\w+)\s*(?:-|$)', line.split(';')[0])
            if not m: continue
            for s in resolve(m[3], hook_file, index['by_name']):
                index['hooks'].append(dict(name=s['name'], site=m[1], file=hook_file, line=i, target=symbol_key(s)))
    # Explicit doc anchors bind post, HUD and Present entry points which lack GM pushes.
    doc_text = '\n'.join(s['text'] for s in index['docs'] if s['file'].endswith('/docs/modules/memory.md'))
    anchors = {'GM_POST': ('seam_post', 'gocc_post', 'burst_post', 'gm_post'),
               'GM_SCOPEA': ('scope_wrap',), 'GM_SCOPEB': ('hud_draw_hook', 'hy_upscale'),
               'GM_PRESENT': ('present_hook',)}
    for phase, names in anchors.items():
        if phase not in index['phases']: continue
        for name in names:
            if name in doc_text:
                for s in index['by_name'].get(name, []): s['phases'] = sorted(set(s['phases']) | {phase})
    # Caller phases flow through statically visible call edges, including OCC_ aliases.
    by_loc = {symbol_key(s): s for s in index['symbols']}
    changed = True
    while changed:
        changed = False
        for a, b in index['calls']:
            src, dest = by_loc[a], by_loc[b]
            new = sorted(set(dest['phases']) | set(src['phases']))
            if new != dest['phases']: dest['phases'] = new; changed = True


def stem(name):
    parts = re.sub(r'([a-z])([A-Z])', r'\1_\2', name).lower().split('_')
    if len(parts) > 1: parts = parts[1:]
    value = '_'.join(parts)
    return re.sub(r'(?:_?(?:impl|wrap|hook|v?\d+))+$', '', value)


def duplicates(index):
    stems, bodies = defaultdict(list), defaultdict(list)
    for s in index['symbols']:
        if s['kind'] != 'func': continue
        stems[stem(s['name'])].append(s)
        body = normalized_body(s)
        if 8 <= len(body) <= 600:
            bodies[hashlib.sha256(body.encode()).hexdigest()[:12]].append(s)
    out = []
    for reason, groups in (('identical small body hash', bodies), ('normalized name stem', stems)):
        for key, group in sorted(groups.items()):
            if len(group) > 1 and len({s['name'] for s in group}) > 1:
                out.append((reason+' '+key, group))
    return out


def normalized_body(s):
    """Lexical body tokens, preserving literals and dropping comments/spacing."""
    raw = s.get('raw_body', s['body'])
    tokens = re.findall(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|/\*.*?\*/|//[^\n]*|\w+|[^\s]', raw, re.S)
    return ' '.join(t for t in tokens if not t.startswith(('/*', '//')))


def md(value):
    return str(value).replace('`', '').replace('|', '\\|').replace('\n', ' ')


def listing(values, limit=30):
    values = sorted(set(values))
    return ', '.join('`%s`' % md(x) for x in values[:limit]) + (' (+%d; see source)' % (len(values)-limit) if len(values)>limit else '') or 'none observed'


def module_entry(index, rel):
    funcs = [s for s in index['symbols'] if s['file'] == rel]
    by_loc = {symbol_key(s): s for s in index['symbols']}
    outgoing, incoming = set(), set()
    for a, b in index['calls']:
        src, dst = by_loc[a]['file'], by_loc[b]['file']
        if src == rel and dst != rel: outgoing.add(dst)
        if dst == rel and src != rel: incoming.add(src)
    phases = sorted({p for s in funcs for p in s['phases']}, key=lambda p: index['phases'][p]['number'])
    regions = sorted({r for s in funcs for r in s['regions']})
    accessed = {n for s in funcs for n in s['reads']+s['writes']}
    globs = [g for g in index['globals'] if g['file'] == rel or g['name'] in accessed]
    evidence = sorted({m for g in globs+funcs for m in g.get('maps', [])})
    lines = ['## '+rel, index['files'][rel]['purpose'], '',
             '- Exports / asm entry labels (source candidates): '+listing([s['name'] for s in funcs if s['exported']], 50),
             '- Exported data (source candidates): '+listing([g['name'] for g in index['globals'] if g['file']==rel and not g['static'] and not g.get('local')],50),
             '- Calls modules: '+listing(outgoing), '- Called by modules: '+listing(incoming),
             '- Reads (candidate): '+listing([g for s in funcs for g in s['reads']], 60),
             '- Writes (candidate, includes pointer arguments): '+listing([g for s in funcs for g in s['writes']], 60),
             '- Address references (indirect access unknown): '+listing([g for s in funcs for g in s['addresses']],30),
             '- Frame phases (call reachability, conditional): '+(listing(phases) if phases else 'unknown / outside indexed frame paths'),
             '- Ownership regions (ids do not imply order): '+listing([r+'='+str(index['regions'][r]['number'])+' at '+location(index['regions'][r]) if r in index['regions'] else r for r in regions]),
             '- Map evidence: '+listing(evidence, 5)]
    for phase in phases:
        lines.append('  - `%s` marker: %s' % (phase, location(index['phases'][phase])))
    neighbours = sorted(outgoing | incoming)
    if neighbours:
        lines += ['', '```mermaid', 'flowchart LR', '  n0["'+rel+'"]']
        for i, other in enumerate(neighbours[:24], 1):
            lines.append('  n%d["%s"]' % (i, other))
            if other in outgoing: lines.append('  n0 --> n%d' % i)
            if other in incoming: lines.append('  n%d --> n0' % i)
        lines += ['```']
        if len(neighbours)>24: lines.append('Diagram shows 24 neighbours; lists above include more.')
    return '\n'.join(lines)


def resource_entry(r):
    return ('- **%s** — %s; %s\n  - Allocation / declaration / doc: `%s`; owner: `%s`; size/formula: `%s`\n'
            '  - Flavour: %s; lifetime: %s\n  - Readers (candidate): %s\n  - Writers (candidate): %s' %
            (md(r['name']), r['kind'], r.get('summary', ''), location(r), r['owner'], md(r['size'] or 'sizeof('+r.get('type','unknown').replace('static ','')+')'),
             md(r['flavour']), md(r['lifetime']), listing(r['readers'], 18), listing(r['writers'], 18)))


def category(s):
    name = s['name'].lower(); text = name+' '+s['summary'].lower()
    groups = [('packing', r'pack|unpack|encod|decod|crc|hash|_bpp|_fmt'),
              ('file IO', r'file|^fx_|^fz_|_open|_read|_write|_flush|_save|_load'),
              ('GPU push / surfaces / state', r'^push_|^gpu_|^gown_|^gsurf_|^gquad_|^tf_stage'),
              ('timing', r'timer|rdtsc|_tsc|_us$|_ns|^gspan_|^gov_phase'),
              ('string', r'str|_ieq|_name|_sfx'), ('pokes / telemetry', r'poke|peek|^telem_|^fr_|^t0d_'),
              ('math', r'sqrt|rsq|floor|ceil|lerp|blend|proj|matrix|_m2q|_q2m|_dot|_cross|clamp|raster|span|normal'),
              ('allocation / pools', r'alloc|_free|pool|arena')]
    groups.insert(1, groups.pop(2))
    return next((group for group, pattern in groups if re.search(pattern, text)), 'subsystem helpers')


def pipeline(index):
    lines = ['# Frame pipeline', '', 'Generated from the hook table, GM markers, gown regions and docs/modules/memory.md.',
             'Arrows follow numeric frame markers. Entries sharing a marker are unordered unless the source/doc states order.',
             'Conditional / mirror windows may repeat or skip stages. GOR ids identify ownership, never time.', '']
    for title, pattern in [('render', r'.*'), ('SEAM/GEAA', r'^(?:seam_|se_|sem_|sc_|seh_|sep_|sems_)'), ('culler', r'^(?:occ_|gocc_|cull_|box_|tri_)'),
                           ('telemetry', r'^(?:telem_|t0d_|burst_|fr_|gspan_)'), ('governor', r'^gov|^gr_|^gu_|^gl_|^gb_|^gcs_')]:
        lines += ['## '+title, '', '```mermaid', 'flowchart LR']
        phases = sorted(index['phases'], key=lambda p: index['phases'][p]['number'])
        matched = [s for s in index['symbols'] if re.search(pattern,s['name']) and s['kind'] != 'py']
        active = {p for s in matched for p in s['phases']}
        visible_phases = phases if title=='render' else [p for p in phases if p in active or p in ('GM_WB','GM_PRESENT')]
        width = 2 if len(visible_phases)>20 else 1
        buckets = [visible_phases[i:i+width] for i in range(0,len(visible_phases),width)]
        hook_names = {h['name'] for h in index['hooks']}
        nodes = []
        documented = '\n'.join(d['text'] for d in index['docs'] if d['file'].endswith('/docs/modules/memory.md'))
        # The render-targets contract documents ordering WITHIN POST, unlike the generic call graph.
        detail_post = title=='render' and 'sun glow 0x606B0' in documented and 'seam_post' in index['by_name']
        if detail_post:
            buckets = [bucket for bucket in buckets if not set(bucket)&{'GM_POST','GM_SCOPEA','GM_SCOPEB','GM_PRESENT'}]
        for bucket in buckets:
            entries = [s for s in matched if set(s['phases']) & set(bucket)]
            entries.sort(key=lambda s:(s['name'] not in hook_names, not s['regions'], not s['exported'], s['name']))
            names = list(dict.fromkeys(s['name'] for s in entries))
            label = ' / '.join(p.replace('GM_', '') for p in bucket)
            label += ': '+', '.join(names[:4]) if names else ': no static entry found'
            nodes.append(label)
        if detail_post:
            nodes += ['POST 22: gm_post; gocc_post / gpass_run if telem',
                      '22: stock sun glow 0x606B0', '22: seam_post / sc_post (GEAA + contrast)',
                      '22: burst_post if telem (last)', 'SCOPEA 23: screen effects; RT7 aliases depth',
                      'SCOPEB 24: HUD / hy_upscale', 'PRESENT 25: present_hook / aa1x / Present']
        for i,label in enumerate(nodes):
            lines.append('  p%d["%s"]' % (i,label))
            if i: lines.append('  p%d --> p%d' % (i-1,i))
        lines += ['```', '']
        relevant = [s for s in index['symbols'] if re.search(pattern, s['name']) and (s['regions'] or any(h['target']==symbol_key(s) for h in index['hooks']))]
        relevant.sort(key=lambda s:(not s['phases'],location(s)))
        for s in relevant[:20]:
            lines.append('- `%s` — `%s`; phases: %s; regions: %s' % (s['name'], location(s), listing(s['phases']), listing(s['regions'])))
        if len(relevant)>20: lines.append('- Additional entry points: see MODULES.md.')
    lines += ['', '## Ordering evidence', '']
    for h in index['hooks']:
        lines.append('- `%s` @ `%s` → `%s` (%s)' % (h['name'], h['site'], h['target'].rsplit(':',1)[0], location(h)))
    for d in index['docs']:
        if d['file'].endswith('/docs/modules/memory.md') and d['name'].startswith('1.'):
            lines += ['', '### Stock / mod order and reuse constraints', '%s\n\n%s' % (location(d), d['text'])]
    return '\n'.join(lines)+'\n'


def write_utf8(path, text):
    with Path(path).open('w',encoding='utf-8',newline='\n') as f:
        f.write('\n'.join(line.rstrip() for line in text.split('\n')))


def write_reports(index, out=None):
    out = Path(out) if out else index['root']/'docs/codemap'; out.mkdir(parents=True, exist_ok=True)
    syms = index['symbols']; by_loc = {symbol_key(s): s for s in syms}
    for filename, header, rows in (
        ('SYMBOLS.tsv', ['name','kind','file','line','summary'], [[s[k] if k!='summary' else (s[k] or '-') for k in ('name','kind','file','line','summary')] for s in syms]),
        ('CALLS.tsv', ['caller','callee'], sorted({(by_loc[a]['name'],by_loc[b]['name']) for a,b in index['calls']}))):
        with (out/filename).open('w', encoding='utf-8', newline='') as f:
            w = csv.writer(f, delimiter='\t', lineterminator='\n'); w.writerow(header); w.writerows(rows)
    files = ['# Code map (generated by tools/ctx/codemap.py; do not edit)', '']
    for rel, f in sorted(index['files'].items()):
        names = [s['name'] for s in syms if s['file']==rel]
        files += ['- `%s` (%d lines): %s\n  %s' % (rel, f['lines'], f['purpose'], ', '.join(names[:40])+(' ...' if len(names)>40 else ''))]
    write_utf8(out/'FILES.md','\n'.join(files)+'\n')
    modules = ['# Modules (generated; source candidates, not a compiler proof)', '',
               'Reads/writes are lexical candidates; pointer arguments conservatively count as writes. Indirect calls, macros,',
               'local shadowing and aliases can hide accesses.',
               ('Machine-local linker maps intentionally excluded for reproducibility.' if not index.get('include_maps', True) else
                'Map inputs: '+', '.join(index['maps']) if index['maps'] else 'No map files found.'), '']
    modules += [module_entry(index, rel) for rel in sorted(index['files']) if rel.endswith(('.c','.asm'))]
    write_utf8(out/'MODULES.md','\n\n'.join(modules)+'\n')
    res = ['# Resource registry (generated; reuse before adding)', '',
           'Source candidates include arrays, surface headers, pools and allocation calls. Documented targets retain H/M/G',
           'confidence labels. Entries may alias or describe the same allocation; do not sum their sizes. Unknown != unused.',
           'Lifetimes marked hint need free/reset-path review; static storage persists from boot. Pointer access is conservative.', '']
    for owner in sorted({r['owner'] for r in index['resources']}):
        res += ['## '+owner, '']+[resource_entry(r) for r in index['resources'] if r['owner']==owner]+['']
    res += ['## No observed readers (review candidates, not proof of unused memory)', '']
    for r in index['resources']:
        if not r['readers'] and r['kind'] in ('array','asm data'):
            res.append('- `%s` at `%s` (%s)' % (r['name'], location(r), r['size']))
    write_utf8(out/'RESOURCES.md','\n'.join(res)+'\n')
    helpers = ['# Helpers (generated)', '', 'All C functions are included, including static helpers; purpose groups are name/comment heuristics.', '']
    for group in sorted({category(s) for s in syms if s['kind']=='func'}):
        helpers += ['## '+group, '']
        for s in syms:
            if s['kind']=='func' and category(s)==group:
                helpers.append('- `%s` — `%s`; %s; flavour: %s' % (s['signature'], location(s), s['summary'], s['flavour']))
    helpers += ['', '## Likely duplicates', '', 'Candidates only: same stems / small-body hashes do not imply equivalent contracts or safe merging.', '']
    for reason, group in duplicates(index):
        helpers.append('- %s: %s' % (reason, ', '.join('`%s` (%s)' % (s['name'], location(s)) for s in group)))
    write_utf8(out/'HELPERS.md','\n'.join(helpers)+'\n')
    write_utf8(out/'PIPELINE.md',pipeline(index))
    from views.units import markdown_sizes
    for path in out.glob('*.md'):
        write_utf8(path, markdown_sizes(path.read_text()))
    return out


def description_inventory(index):
    """Stable identities: kind:path:name[:occurrence]; line shifts do not rename rows.

    Resources represent named storage; repeated allocation sites share one record.
    Python definitions are included as functions; module ownership is exact for src/.
    """
    root = index['root']
    modules = json.loads((root / 'docs/modules/modules.json').read_text())
    items, seen = {}, defaultdict(int)

    def add(base, kind, raw, module):
        seen[base] += 1
        key = base + (':%d' % seen[base] if seen[base] > 1 else '')
        items[key] = dict(id=key, kind=kind, raw=raw, module=module)

    def owner(path):
        matches = [m for m, globs in modules.items() if any(fnmatch.fnmatch(path, g) for g in globs)]
        if path.startswith('src/') and len(matches) != 1:
            raise ValueError('%s has %d module owners' % (path, len(matches)))
        return matches[0] if matches else 'tooling'

    for module in modules:
        add('module:'+module, 'module', dict(name=module), module)
    for path, raw in sorted(index['files'].items()):
        add('file:'+path, 'file', dict(raw, file=path, name=path), owner(path))
    for raw in index['symbols']:
        add('function:'+raw['file']+':'+raw['name'], 'function', raw, owner(raw['file']))
    for raw in index['resources']:
        if raw.get('transient'): continue
        add('buffer:'+raw['file']+':'+raw['name']+':'+raw['kind'], 'buffer', raw, owner(raw['file']))
    return items


def read_descriptions(root):
    with (root / 'docs/codemap/descriptions.tsv').open(encoding='utf-8', newline='') as stream:
        reader = csv.DictReader(stream, delimiter='\t')
        if reader.fieldnames != ['id', 'kind', 'owner_text', 'agent_text']:
            raise ValueError('descriptions.tsv header must be id, kind, owner_text, agent_text')
        rows = list(reader)
    if len({r['id'] for r in rows}) != len(rows):
        raise ValueError('duplicate description ids')
    return {r['id']: r for r in rows}


def description_errors(descriptions):
    """Reject oversized overviews, unread placeholders, repeated prose and unresolved routines."""
    placeholders = (
        'The specific effect and calling restrictions of this routine are not established.',
        'The meaning and update timing of this stored value or allocation are not established.',
    )
    errors = []
    functions = unresolved = 0
    for key, row in descriptions.items():
        owner, agent = (str(row.get(k) or '').strip() for k in ('owner_text', 'agent_text'))
        if len(str(row.get('owner_text') or '')) > 320:
            errors.append('owner_text exceeds 320 characters: '+key)
        normalized = [' '.join(text.split()).casefold() for text in (owner, agent)]
        if any(sentence.casefold() in text for sentence in placeholders for text in normalized):
            errors.append('placeholder description: '+key)
        if normalized[0] and normalized[0] in normalized[1]:
            errors.append('agent repeats owner description: '+key)
        if row.get('kind') == 'function':
            functions += 1
            unresolved += any(text.startswith('unclear:') for text in normalized)
    if unresolved * 100 > functions * 3:
        errors.append('unclear function descriptions exceed 3%%: %d/%d' % (unresolved, functions))
    return errors


def check_map(index):
    """Read-only gate. Reports are regenerated in an isolated temporary directory."""
    errors = []
    root = index['root']
    try:
        items = description_inventory(index)
        descriptions = read_descriptions(root)
        errors.extend(description_errors(descriptions))
        for key in sorted(items.keys() - descriptions.keys()):
            errors.append('missing description: '+key)
        for key in sorted(descriptions.keys() - items.keys()):
            errors.append('obsolete description: '+key)
        for key in items.keys() & descriptions.keys():
            row = descriptions[key]
            if row['kind'] != items[key]['kind'] or not all((row.get(k) or '').strip() for k in ('owner_text', 'agent_text')):
                errors.append('invalid/empty description: '+key)
        from codemap_html import render, source_script, verify_html, validate_flow, page_data, data_script
        flow = json.loads((root / 'docs/codemap/flow.json').read_text())
        errors.extend(validate_flow(index, items, flow))
        if not errors:
            expected = render(index, items, descriptions, flow)
            page = root / 'docs/codemap/map.html'
            if page.exists() and page.read_text() != expected:
                errors.append('stale map.html (run codemap_html.py)')
            source_js = source_script(index)
            sibling = root / 'docs/codemap/source-data.js'
            if sibling.exists() and sibling.read_text(encoding='utf-8') != source_js:
                errors.append('stale source-data.js (run codemap_html.py)')
            data = page_data(index, items, descriptions, flow)
            page_js = data_script(data)
            from views.cards import markdown_card
            from views.hooks import derive, table
            hook_path = root/'docs/codemap/hooks.tsv'
            if not hook_path.exists() or hook_path.read_text() != table(derive(index, data)):
                errors.append('stale hooks.tsv (run codemap.py --hooks)')
            for module in data['shape']['modules']:
                card = root/('docs/codemap/cards/'+module+'.md')
                if not card.exists() or card.read_text() != markdown_card(data, module):
                    errors.append('stale card: '+module+' (run codemap.py --card all)')
            sibling = root / 'docs/codemap/map-data.js'
            if sibling.exists() and sibling.read_text() != page_js:
                errors.append('stale map-data.js (run codemap_html.py)')
            links = verify_html(expected, source_js, page_js)
        else:
            links = 0
        with tempfile.TemporaryDirectory(prefix='codemap-check-') as tmp:
            for path in write_reports(index, tmp).iterdir():
                current = root / 'docs/codemap' / path.name
                if not current.exists() or current.read_bytes() != path.read_bytes():
                    errors.append('stale '+path.name+' (run codemap.py)')
        counts = {kind: sum(i['kind'] == kind for i in items.values()) for kind in ('module','file','function','buffer')}
        counts['function'] -= sum(s['kind'] == 'label' for s in index['symbols'])
        counts['src_files'] = sum(p.startswith('src/') for p in index['files'])
        counts['labels'] = sum(s['kind'] == 'label' for s in index['symbols'])
        counts['unclear'] = sum(any((r.get(k) or '').lower().startswith('unclear:') for k in ('owner_text','agent_text')) for r in descriptions.values())
        print('codemap %s: %s; links=%d; errors=%d' % ('FAIL' if errors else 'OK', ', '.join('%s=%d' % v for v in counts.items()), links, len(errors)))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        errors.append(str(exc))
        print('codemap FAIL: '+str(exc))
    for error in errors[:30]:
        print('  '+error)
    if len(errors) > 30:
        print('  ... %d more errors' % (len(errors)-30))
    return int(bool(errors))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo', nargs='?', type=Path, default=ROOT)
    parser.add_argument('--check', action='store_true', help='fail on stale reports, page, or incomplete description/flow data')
    parser.add_argument('--sizes', metavar='TAG', help='refresh compact size evidence from builds/TAG*')
    parser.add_argument('--hooks', action='store_true', help='refresh hook boundary facts; optionally use local export call edges')
    parser.add_argument('--card', metavar='MODULE', help='print a Markdown module card; all writes committed cards')
    parser.add_argument('--routine', metavar='NAME', help='add a routine contract to --card MODULE')
    args = parser.parse_args(argv)
    index = build_index(args.repo, include_maps=False)
    if args.sizes:
        from views.shape import capture
        capture(index, args.sizes)
        return 0
    if args.card:
        from codemap_html import page_data
        from views.cards import markdown_card, write_cards
        data = page_data(index, description_inventory(index), read_descriptions(index['root']), json.loads((index['root']/'docs/codemap/flow.json').read_text()))
        if args.card == 'all':
            write_cards(index['root'], data)
        elif args.card not in data['shape']['modules']:
            parser.error('unknown module: '+args.card)
        else:
            print(markdown_card(data, args.card, args.routine), end='')
        return 0
    if args.hooks:
        from codemap_html import page_data
        from views.hooks import derive, table, summary
        data = page_data(index, description_inventory(index), read_descriptions(index['root']), json.loads((index['root']/'docs/codemap/flow.json').read_text()))
        rows = derive(index, data, use_export=True)
        (index['root']/'docs/codemap/hooks.tsv').write_text(table(rows))
        print(summary(rows))
        return 0
    if args.check:
        return check_map(index)
    out = write_reports(index)
    print(json.dumps(dict(symbols=len(index['symbols']), calls=len(index['calls']), files=len(index['files']),
                          resources=len(index['resources']), maps=len(index['maps']), out=str(out)), sort_keys=True))


if __name__ == '__main__':
    raise SystemExit(main())
