#!/usr/bin/env python3
"""Build a fresh, deterministic, cited context pack: pack.py ISSUE [-o FILE]."""
import argparse
import json
import ast
import math
from pathlib import Path
import re

import codemap

# Explicit repo paths / file names named in the task text (e.g. tools/hw.py, edgeaa_job.py).
MENTION = re.compile(r'(?<![\w./-])((?:[\w.-]+/)*[\w-]+\.(?:c|h|asm|py|md|json|tsv|map|sh|txt|ini))(?![\w/])')
# Tooling tasks: tools/ or tests/ paths, or job / console / hw.py / measure words.
TOOLING = re.compile(r'(?<![\w.])(?:tools|tests)/|\bhw\.py\b|\b(?:job|jobs|console|measure)\b', re.I)

STOP = set('a an and are as at be by can do for from has have how i in is it its me of on or our that the their then these this to use we what when where which with would you your need task add existing new code function functions relevant please'.split())
ALIASES = {'geaa': 'seam', 'culler': 'occ cull gocc', 'buffer': 'surface pool ring target',
           'allocation': 'alloc memory pool', 'packing': 'pack encode format', 'timing': 'timer tsc us',
           'poke': 'peek telemetry', 'reuse': 'alias memory buffer surface pool'}


def terms(text):
    words = set(re.findall(r'[A-Za-z_][A-Za-z_0-9]*', text.lower()))
    words |= {part for w in list(words) for part in w.split('_') if len(part)>2}
    return words - STOP


def query_terms(text):
    found = terms(text)
    for word in sorted(found.copy()):
        found |= set(ALIASES.get(word, '').split())
    return found


def numbered(index, s, limit=80):
    lines = index['files'][s['file']]['text'].splitlines()
    end = min(s['end'], s['line']+limit-1)
    text = '\n'.join('%d: %s' % (i+1, lines[i]) for i in range(s['line']-1, end))
    if end < s['end']: text += '\n[excerpt ends; function continues]'
    return text


def leading(text, mark):
    out = []
    for line in text.splitlines()[:40]:
        s = line.strip()
        if not s:
            if out: break
            continue
        if not s.startswith(mark): break
        out.append(s[len(mark):].strip())
    return ' '.join(out)


def file_header(rel, text, limit=420):
    """Top docstring (Python) or leading comment block (C / asm), flattened and bounded."""
    if rel.endswith('.py'):
        try: doc = ast.get_docstring(ast.parse(text)) or ''
        except SyntaxError: doc = ''
    elif rel.endswith(('.c', '.h')):
        m = re.match(r'\s*/\*(.*?)\*/', text, re.S)
        doc = m[1] if m else leading(text, '//')
    elif rel.endswith('.asm'):
        doc = leading(text, ';')
    else:
        doc = ''
    return ' '.join(doc.split())[:limit]


def read_text(root, index, rel):
    if rel in index['files']: return index['files'][rel]['text']
    return (root / rel).read_text(encoding='utf-8', errors='replace')


def file_brief(rel, text, defs, doc, score, limit=8):
    """Header plus definitions (line: signature) ranked by task-term overlap."""
    ranked = sorted(defs, key=lambda d: (-score(d[1]), d[0]))
    rows = [d for d in ranked if score(d[1]) > 0][:limit]
    note = ''
    if not rows:
        rows = sorted(defs)[:4]; note = ' (no task term matched; first definitions)'
    lines = [doc] if doc else []
    if rows:
        lines.append('definitions%s:' % note)
        lines += ['  %d: %s' % row for row in rows]
    return '\n'.join(lines)


def py_defs(text):
    return [(i, line.strip().rstrip(':')[:120]) for i, line in enumerate(text.splitlines(), 1)
            if re.match(r'(?:def|class)\s+\w+', line)]


def c_defs(index, rel):
    return [(s['line'], (s['name'] + ' ' + s['signature'])[:120]) for s in index['symbols']
            if s['file'] == rel and s['kind'] in ('func', 'label')]


def md_defs(text):
    return [(i, m[1].strip()[:120]) for i, line in enumerate(text.splitlines(), 1)
            for m in [re.match(r'#{1,3} (.+)', line)] if m]


def brief_for(rel, index, text, score):
    if rel.endswith('.md'):
        return file_brief(rel, text, md_defs(text), text.splitlines()[0][:120] if text.startswith('#') else '', score)
    if rel.endswith('.py'):
        return file_brief(rel, text, py_defs(text), file_header(rel, text), score)
    return file_brief(rel, text, c_defs(index, rel), file_header(rel, text), score)


def resolve(word, files):
    if '/' in word:
        hits = [f for f in files if f == word or f.endswith('/' + word)]
        hits.sort(key=lambda f: (f != word, f))
    else:
        hits = [f for f in files if f.rsplit('/', 1)[-1] == word]
    return hits[:2]


ARCHIVE = 'docs/design/archive/'  # legacy archive exclusion for callers supplying older trees


def repo_files(root, index):
    files = set(index['files'])
    for pattern in ('tools/**/*.py', 'tests/**/*.py', 'docs/**/*.md'):
        files.update(p.relative_to(root).as_posix() for p in root.glob(pattern) if p.is_file())
    return sorted(f for f in files if not f.startswith(ARCHIVE))


def ops_sections(root):
    """docs/ARCHITECTURE.md split at ## / ### headings: (line, heading, block_text)."""
    path = root / 'docs/ARCHITECTURE.md'
    if not path.is_file(): return []
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    starts = [i for i, line in enumerate(lines) if re.match(r'#{2,3} ', line)]
    out = []
    for k, start in enumerate(starts):
        end = starts[k+1] if k+1 < len(starts) else len(lines)
        block = lines[start:end]
        out.append((start+1, block[0].lstrip('# ').strip(), '\n'.join(block)))
    return out


def build_pack(task, root=codemap.ROOT, max_tokens=6000, index=None, module_names=None):
    """Budget includes headers and query; <=4*max_tokens characters, no side effects."""
    if max_tokens < 1: raise ValueError('max_tokens must be positive')
    if module_names:
        root = Path(root).resolve()
        known = json.loads((root/'docs/modules/modules.json').read_text())
        selected = list(dict.fromkeys(module_names))
        unknown = set(selected)-set(known)
        if unknown: raise ValueError('unknown modules: '+', '.join(sorted(unknown)))
        result = '# Context pack\nTask:\n'+task.strip()+'\n\n'
        result += (root/'docs/INVARIANTS.md').read_text()+'\n'
        for module in selected:
            result += '\n'+(root/('docs/codemap/cards/'+module+'.md')).read_text()
        if len(result)>max_tokens*4:
            raise ValueError('module cards and invariants exceed budget; increase --max-tokens')
        return result
    index = index or codemap.build_index(root)
    query = query_terms(task); exact = terms(task)
    candidates = []
    funcs = [s for s in index['symbols'] if s['kind'] in ('func', 'label')]
    texts = [s['name']+' '+s['signature']+' '+s['summary'] for s in funcs]
    counts = {t: sum(t in terms(v) for v in texts) for t in query}
    weights = {t: 1+math.log((len(texts)+1)/(1+counts[t])) for t in query}

    def score(text):
        return sum(weights[t] for t in terms(text) & query)

    ranked = []
    for s in funcs:
        value = score(s['name']+' '+s['signature']+' '+s['summary']+' '+codemap.category(s)+' '+s['file'])
        if s['name'].lower() in exact: value += 100
        if value: ranked.append((value, s))
    ranked.sort(key=lambda item: (-item[0], codemap.location(item[1])))
    seeds = ranked[:8]
    selected = {codemap.symbol_key(s): (value, s, 'task match') for value, s in seeds}
    by_loc = {codemap.symbol_key(s): s for s in funcs}
    seed_locs = set(selected)
    for a, b in index['calls']:
        if a not in seed_locs and b not in seed_locs: continue
        neighbour = b if a in seed_locs else a
        if neighbour in selected or neighbour not in by_loc: continue
        selected[neighbour] = (max(selected[x][0] for x in (a,b) if x in seed_locs)*0.45,
                               by_loc[neighbour], 'one-level caller/callee')
    chosen = sorted(selected.values(), key=lambda item: (-item[0], codemap.location(item[1])))[:24]
    modules = {s['file'] for _,s,_ in chosen}

    def add(kind, value, loc, text, key):
        if value>0: candidates.append(dict(kind=kind, score=value, loc=loc, text=text, key=key))

    # 1. Explicit mentions: header plus the most relevant definitions of each named file.
    root_dir = index['root']
    files = repo_files(root_dir, index)
    mentioned = []
    words = list(dict.fromkeys(MENTION.findall(task)))[:6]
    for word in words:
        hits = resolve(word, files)
        if not hits:
            add('mention', 1000, word, 'MENTION (named in task)\nNot in repo: %s. Missing evidence means not found.' % word, 'missing:'+word)
        for rel in hits:
            if rel not in mentioned: mentioned.append(rel)
    for rel in mentioned:
        text = read_text(root_dir, index, rel)
        add('mention', 1000, rel+':1', 'MENTION (named in task)\n'+brief_for(rel, index, text, score), rel)

    # 2. Tooling tasks: ranked tools/*.py and tools/measure/*.py files, and architecture sections.
    # tooling only when tool signals outnumber product-code signals (PM 11-17: 151d, a C task, tripped the bare search via tests/ + 'measure')
    tooling = len(TOOLING.findall(task)) > len(re.findall(r'(?<![\w.])src/|\.(?:c|h|asm)\b', task))
    if tooling:
        exact_stems = exact
        tool_rels = sorted({p.relative_to(root_dir).as_posix() for pattern in ('tools/*.py', 'tools/measure/*.py')
                            for p in root_dir.glob(pattern) if p.is_file()})
        ranked_tools = []
        for rel in tool_rels:
            if rel in mentioned: continue
            stem = rel.rsplit('/', 1)[-1][:-3]
            text = read_text(root_dir, index, rel)
            doc = file_header(rel, text)
            defs = py_defs(text)
            value = score(stem+' '+doc+' '+' '.join(sig for _, sig in defs))
            if stem in exact_stems: value += 100
            if value>0: ranked_tools.append((value, rel, text, doc, defs))
        ranked_tools.sort(key=lambda item: (-item[0], item[1]))
        for value, rel, text, doc, defs in ranked_tools[:8]:
            add('tooling', value, rel+':1', 'TOOLING (ranked by task-term overlap)\n'+brief_for(rel, index, text, score), rel)
        for line, heading, block in ops_sections(root_dir):
            value = score(heading)*3 + score(block)
            add('ops', value, 'docs/ARCHITECTURE.md:%d' % line, block, str(line))

    for value, s, why in chosen:
        loc = codemap.location(s)
        add('code', value, loc, s['signature']+'; '+why+'\n'+numbered(index,s), loc)
        add('helpers', value, loc, 'HELPERS / '+codemap.category(s)+'\n'+s['signature']+'\n'+s['summary'], loc)
    for rel in sorted(modules):
        value = max(v for v,s,_ in chosen if s['file']==rel)
        # Compact module facts; full neighbour diagram remains in MODULES.md.
        entry = codemap.module_entry(index,rel).split('```mermaid')[0]
        add('modules', value, rel+':1', 'MODULES\n'+entry, rel)
    for i, r in enumerate(index['resources']):
        value = score(r['name']+' '+r['size']+' '+r.get('summary','')+' '+r['owner']+' '+' '.join(r['readers']+r['writers']))
        if r['name'].lower() in exact: value += 100
        if value:
            add('resources', value, codemap.location(r), 'RESOURCES\n'+codemap.resource_entry(r), str(i))
    for i, d in enumerate(index['docs']):
        value = score(d['name'])*3 + score(d['text'])
        if value: add('design', value, codemap.location(d), d['text'], str(i))
    header = '# Context pack\nReuse existing helpers, buffers and passes before adding. Static candidates need source review.\n'
    header += 'Cite SYMBOL at file:line. Missing evidence means not found.\n\nTask:\n'+task.strip()+'\n'
    cap = max_tokens*4
    if len(header)>min(cap//3,2400):
        header = header[:min(cap//3,2400)]+'\n[task text truncated]\n'
    if len(header)>cap: return header[:cap]
    output = header
    used = set()
    # Reserve space for each evidence kind; then fill unused capacity by relevance.
    # Tooling tasks trade C helper space for tooling / architecture sections; named files get a mention slice.
    if tooling:
        fractions = [('mention',.14),('tooling',.20),('ops',.14),('helpers',.08),('resources',.12),('modules',.08),('design',.10),('code',.14)]
    elif mentioned or len(words) > len(mentioned):
        fractions = [('mention',.10),('helpers',.10),('resources',.20),('modules',.15),('design',.23),('code',.22)]
    else:
        fractions = [('helpers',.10),('resources',.20),('modules',.15),('design',.23),('code',.32)]

    def emit(c, available):
        nonlocal output
        heading = '\n## %s — %s\n' % (c['kind'],c['loc'])
        available = min(available, cap-len(output))
        if available < len(heading)+100: return False
        body = c['text']; room = available-len(heading)
        if len(body)>room:
            marker='\n[excerpt trimmed to budget]\n'
            body = body[:max(0,room-len(marker))].rsplit('\n',1)[0]+marker
        output += heading+body+'\n'
        if len(output)>cap: output=output[:cap]
        used.add((c['kind'],c['key']))
        return True

    remaining = cap-len(output)
    for kind, fraction in fractions:
        allowance = int(remaining*fraction)
        start = len(output)
        for c in sorted((c for c in candidates if c['kind']==kind), key=lambda c:(-c['score'],c['loc'],c['key'])):
            room = allowance-(len(output)-start)
            if room<180: break
            emit(c,min(room,3200 if kind=='code' else 1800))
    for c in sorted(candidates,key=lambda c:(-c['score'],c['kind'],c['loc'],c['key'])):
        if (c['kind'],c['key']) not in used: emit(c, min(cap-len(output),3200))
    if not candidates:
        note='\nNot found: no indexed evidence matches this task.\n'
        output += note[:max(0,cap-len(output))]
    return output


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('task',type=Path)
    p.add_argument('--max-tokens',type=int,default=6000)
    p.add_argument('--repo',type=Path,default=codemap.ROOT,help='source tree (default: this checkout)')
    p.add_argument('-o','--output',type=Path)
    p.add_argument('--module', action='append', nargs='+', default=[], metavar='M', help='include module cards plus INVARIANTS instead of legacy excerpts')
    args=p.parse_args(argv)
    if args.max_tokens<1: p.error('--max-tokens must be positive')
    result=build_pack(args.task.read_text(encoding='utf-8'),args.repo,args.max_tokens,module_names=[m for group in args.module for m in group])
    if args.output: codemap.write_utf8(args.output,result)
    else: print(result,end='')


if __name__=='__main__':
    main()
