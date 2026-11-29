#!/usr/bin/env python3
"""Render the offline overview/contract map from the existing codemap index and authored data."""
import ast
import argparse
import html
import hashlib
from html.parser import HTMLParser
import json
import re
import posixpath
import sys
from collections import defaultdict
from pathlib import Path

import codemap
from views.model import build_views, view_references
from views.shape import synthesize, validate_figures

ROOT = codemap.ROOT


def expression(expr, macros):
    """Evaluate only the integer/boolean subset used by source build guards."""
    expr = re.sub(r'defined\((\w+)\)', lambda m: str(int(m[1] in macros)), expr)
    expr = re.sub(r'\b[A-Za-z_]\w*\b', lambda m: str(macros.get(m[0], 0)), expr)
    expr = expr.replace('&&', ' and ').replace('||', ' or ')
    expr = re.sub(r'!(?!=)', ' not ', expr).strip()
    node = ast.parse(expr, mode='eval')
    allowed = (ast.Expression, ast.Constant, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp,
               ast.Not, ast.USub, ast.UAdd, ast.BinOp, ast.BitAnd, ast.BitOr, ast.LShift,
               ast.RShift, ast.Compare, ast.Eq, ast.NotEq, ast.Gt, ast.Lt, ast.GtE, ast.LtE,
               ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Div, ast.Mod, ast.BitXor, ast.Invert)
    if any(not isinstance(n, allowed) for n in ast.walk(node)):
        raise ValueError('unsupported build guard: '+expr)
    return bool(eval(compile(node, '<build guard>', 'eval'), {'__builtins__': {}}, {}))


def build_badges(index):
    """Use the builder's five -D sets and guarded textual includes; no compiler required.

    Header guards are local to their first inclusion. This is availability, not
    linker reachability: an unreferenced/disabled function can still be in source.
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location('codemap_builder', index['root']/'tools/build.py')
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    variants = [('release', (False,)), ('playtest', (False, True)),
                ('dev:telem', (True,)), ('dev:study', (True, False, False, True)),
                ('dev:ptagent', (False, True, True))]
    active = defaultdict(set)
    texts = index['files']
    for badge, args in variants:
        macros = {n: 1 for n in builder.c_defines(*args)}
        macros['all'] = 1
        # Track defines that introduce named feature guards (OCC_HYB, SC_FRESH,
        # HANGG, etc.) in source order, recursively following local includes.
        def walk(path, env, trail=()):
            if path not in texts or path in trail:
                return
            f = texts[path]
            active[path].add(badge)
            stack = []
            on = True
            for ln, line in enumerate(f['text'].splitlines(), 1):
                directive = re.match(r'\s*[#%](ifdef|ifndef|if|elifdef|elifndef|elif|else|endif)\b\s*(.*)', line)
                if directive:
                    op, guard = directive.groups()
                    guard = re.split(r'//|/\*|;', guard)[0].strip()
                    if op in ('ifdef','ifndef','elifdef','elifndef'):
                        guard = ('!' if op in ('ifndef','elifndef') else '')+'defined('+guard+')'
                    if op in ('if','ifdef','ifndef'):
                        chosen = expression(guard, env) if on else False
                        stack.append([on, chosen])
                        on = on and chosen
                    elif op in ('elif','elifdef','elifndef','else') and stack:
                        parent, taken = stack[-1]
                        chosen = parent and not taken and (op == 'else' or expression(guard, env))
                        stack[-1][1] |= chosen
                        on = chosen
                    elif op == 'endif' and stack:
                        on = stack.pop()[0]
                    continue
                if not on:
                    continue
                active[(path, ln)].add(badge)
                inc = re.match(r'\s*[#%]include\s+"([^"]+)"', line)
                if inc:
                    target = posixpath.normpath((Path(path).parent / inc[1]).as_posix())
                    if target in texts:
                        walk(target, env, trail+(path,))
                define = re.match(r'\s*[#%]define\s+(\w+)(?!\w|\()\s*(.*)', line)
                if define:
                    val = re.split(r'//|/\*|;', define[2])[0].strip()
                    try:
                        env[define[1]] = int(val.rstrip('uUlL'), 0) if val else 1
                    except ValueError:
                        env[define[1]] = 1
                undef = re.match(r'\s*[#%]undef\s+(\w+)', line)
                if undef:
                    env.pop(undef[1], None)
        walk('src/occ.c', dict(macros))
        # NASM gets TELEM/PLAYTEST/TICKSTUDY from build.py, FLIGHTREC/HANGG
        # are introduced by 00_header.asm, not guessed from file names.
        asm_env = {n: v for n, v in macros.items() if n != 'FLIGHTREC'}
        walk('src/halo720.asm', asm_env)
        # Strict standalone C objects are listed by the existing C builder.
        build_c_path = str(index['root']/'tools')
        if build_c_path not in sys.path:
            sys.path.insert(0, build_c_path)
        import build_c
        for source in build_c.LAYER_SRC:
            walk(source, dict(macros))
        # Headers/manifests describe source shared by the variants, even if the
        # current shipping caller does not include them.
        for path in texts:
            if path.startswith('src/') and badge not in active[path] and Path(path).suffix in ('.h', '.json'):
                walk(path, dict(macros))
    return active


def validate_flow(index, items, flow):
    errors = []
    phases = flow.get('phases', [])
    phase_ids = [p['id'] for p in phases]
    if not phases or len(set(phase_ids)) != len(phase_ids):
        errors.append('flow phases empty or duplicate')
    for phase in phases:
        if len(phase.get('owner_text', '')) > 320:
            errors.append('flow owner_text exceeds 320 characters: '+phase['id'])
        if not phase.get('owner_text') or not phase.get('agent_text') or not phase.get('entries'):
            errors.append('flow phase lacks text/entries: '+phase['id'])
        for entry in phase.get('entries', []):
            key = entry['id']
            if not isinstance(entry.get('conditional'), bool) or not entry.get('gate'):
                errors.append('flow entry lacks gate: '+key)
            if key not in items or items[key]['kind'] != 'function':
                errors.append('flow missing symbol: '+key)
                continue
            raw = items[key]['raw']
            if entry['symbol'] != raw['name'] or entry['module'] != items[key]['module']:
                errors.append('flow symbol/module mismatch: '+key)
            if not entry.get('evidence'):
                errors.append('flow missing evidence: '+key)
            for evidence in entry.get('evidence', []):
                path, line = evidence['file'], evidence['line']
                lines = (index['root']/path).read_text().splitlines()
                if line < 1 or line > len(lines) or evidence['text'] not in lines[line-1]:
                    errors.append('stale flow evidence: %s:%d' % (path, line))
            for parent, child in zip(entry.get('call_path', []), entry.get('call_path', [])[1:]):
                if parent not in items or child not in items or (codemap.symbol_key(items[parent]['raw']), codemap.symbol_key(items[child]['raw'])) not in index['calls']:
                    errors.append('missing flow call edge: '+parent+' -> '+child)
    for edge in flow.get('edges', []):
        if edge['from'] not in phase_ids or edge['to'] not in phase_ids or not isinstance(edge.get('conditional'), bool) or not edge.get('owner_text') or not edge.get('agent_text'):
            errors.append('invalid flow edge: '+str(edge))
    return errors


def source_script(index):
    return 'window.CODEMAP_SOURCES=' + json.dumps(
        {**{p: f['text'] for p, f in index['files'].items()},
         **{p.relative_to(index['root']).as_posix():p.read_text() for pattern in ('docs/modules/*.md', 'docs/codemap/sizes.tsv', 'docs/codemap/hooks.tsv', 'docs/codemap/figures/*.json', 'docs/codemap/flow.json', 'docs/codemap/overview.json', 're/names.tsv') for p in sorted(index['root'].glob(pattern))}},
        ensure_ascii=False, sort_keys=True, separators=(',', ':')).replace('<', '\\u003c') + ';\n'


def page_data(index, items, descriptions, flow):
    records, links = {}, []
    by_symbol = {codemap.symbol_key(i['raw']): key for key, i in items.items() if i['kind'] == 'function'}
    badges = build_badges(index)
    order = ['release','playtest','dev:telem','dev:study','dev:ptagent']
    for key, item in items.items():
        raw, kind = item['raw'], item['kind']
        row = dict(id=key, kind=kind, module=item['module'], title=raw['name'],
                   owner_text=descriptions[key]['owner_text'], agent_text=descriptions[key]['agent_text'],
                   children=[], callers=[], callees=[])
        if kind != 'module':
            path = raw['file']
            row['parent'] = 'module:'+item['module'] if kind == 'file' else 'file:'+path
            if row['parent'] not in items:  # documented stock targets live in the memory doc
                row['parent'] = 'module:memory'
            row['file'] = path
            row['line'] = raw.get('line', 1)
            row['end'] = raw.get('end', row['line']) if kind != 'file' else raw['lines']
            row['badges'] = [b for b in order if b in badges.get((path,row['line']) if kind != 'file' else path, set())] if path.startswith('src/') else ['host']
            row['guard'] = raw.get('flavour', 'all')
            if kind == 'function':
                row['addresses'] = sorted(set(re.findall(r'0x[0-9A-Fa-f]+', raw['body'])))
                row['hooks'] = [dict(site=h['site'], file=h['file'], line=h['line']) for h in index['hooks'] if h['target'] == codemap.symbol_key(raw)]
                row['facts'] = {k:raw[k] for k in ('signature','phases','regions','reads','writes','addresses')}
            if kind == 'buffer':
                row['facts'] = {k:raw.get(k, '') for k in ('size','lifetime','flavour','readers','writers','owner')}
        records[key] = row
    for key, row in records.items():
        if row.get('parent'):
            records[row['parent']]['children'].append(key)
    for a, b in index['calls']:
        a, b = by_symbol[a], by_symbol[b]
        records[a]['callees'].append(b)
        records[b]['callers'].append(a)
    for phase in flow['phases']:
        key = 'phase:'+phase['id']
        entries = [e['id'] for e in phase['entries']]
        records[key] = dict(id=key, kind='phase', title=phase['title'], owner_text=phase['owner_text'],
                            agent_text=phase['agent_text'], entries=phase['entries'], children=entries,
                            callers=[], callees=[])
        links.append(['overview',key])
        links.extend([key,e] for e in entries)
        links.extend([key,'module:'+e['module']] for e in phase['entries'])
    links.extend(['phase:'+e['from'], 'phase:'+e['to']] for e in flow.get('edges', []))
    links.extend(['overview',k] for k in records if records[k]['kind'] == 'module')
    records['stock-game'] = dict(id='stock-game',kind='stock',module='stock game',title='stock game',
        owner_text='Retail binary: patch hooks enter the mod; named retail calls leave it.',
        agent_text='Incoming hooks and outgoing stock calls have distinct edge styles. Only statically observed interactions appear.',
        children=[],callers=[],callees=[])
    views = build_views(index, items, records, badges, flow)
    links.extend(['overview', key] for key in records if records[key]['kind'] in ('stock','allocation'))
    shape = synthesize(index, items, records, badges, flow, views)
    return dict(records=records, links=links, flow=flow, views=views, shape=shape,
                source_sha256=hashlib.sha256(source_script(index).encode('utf-8')).hexdigest(),
                stats=dict(unclear=sum(any(descriptions[k][field].lower().startswith('unclear:') for field in ('owner_text','agent_text')) for k in descriptions), files=len(index['files']), functions=sum(s['kind']=='func' for s in index['symbols']),
                           labels=sum(s['kind']=='label' for s in index['symbols']), resources=len(index['resources'])))


def render(index=None, items=None, descriptions=None, flow=None):
    index = index if index is not None else codemap.build_index(include_maps=False)
    items = items if items is not None else codemap.description_inventory(index)
    descriptions = descriptions if descriptions is not None else codemap.read_descriptions(index['root'])
    flow = flow if flow is not None else json.loads((index['root']/'docs/codemap/flow.json').read_text())
    errors = validate_flow(index, items, flow)
    if errors:
        raise ValueError('; '.join(errors))
    data = page_data(index, items, descriptions, flow)
    diagram = ''.join('<a class="box" href="#%s"><strong>%s</strong><span class="description" data-description="%s">%s</span></a>' %
                      ('phase:'+p['id'], html.escape(p['title']), 'phase:'+p['id'], html.escape(p['owner_text'])) for p in flow['phases'])
    diagram += '<div class="arrows" aria-label="Connections">' + ''.join(
        '<p><a href="#phase:%s">%s</a> %s <a href="#phase:%s">%s</a><span class="description" data-owner="%s" data-agent="%s"> · %s</span></p>' %
        (e['from'], html.escape(next(p['title'] for p in flow['phases'] if p['id']==e['from'])),
         '⇢ conditional' if e['conditional'] else '→', e['to'],
         html.escape(next(p['title'] for p in flow['phases'] if p['id']==e['to'])),
         html.escape(e['owner_text'], quote=True), html.escape(e['agent_text'], quote=True), html.escape(e['owner_text']))
        for e in flow.get('edges', [])) + '</div>'
    nav = ''.join('<a href="#%s">%s</a>' % ('module:'+m, html.escape(m)) for m in json.loads((index['root']/'docs/modules/modules.json').read_text()))
    blob = json.dumps(dict(external='map-data.js', sha256=hashlib.sha256(data_script(data).encode()).hexdigest()))
    return PAGE.replace('/*SHAPE_CSS*/', (ROOT/'tools/ctx/views/shape.css').read_text()).replace('<!--DIAGRAM-->', diagram).replace('<!--NAV-->', nav).replace('/*DATA*/', blob).replace(
        '/*VIEWS_JS*/', (ROOT/'tools/ctx/views/ui.js').read_text() + '\n' + (ROOT/'tools/ctx/views/shape.js').read_text() + '\n' + (ROOT/'tools/ctx/views/architecture.js').read_text())


class MapParser(HTMLParser):
    """Parse the actual artifact, including the registry used by dynamic lists."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids, self.hrefs, self.blob = set(), [], ''
        self.in_data = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get('id'):
            if attrs['id'] in self.ids:
                raise ValueError('duplicate HTML id: '+attrs['id'])
            self.ids.add(attrs['id'])
        if tag == 'a':
            if not attrs.get('href', '').startswith('#'):
                raise ValueError('map links must be local hash links')
            self.hrefs.append(attrs['href'][1:])
        if tag == 'script' and attrs.get('id') == 'map-data':
            self.in_data = True
        if tag in ('script','link','img','iframe') and (attrs.get('src') or attrs.get('href')):
            if tag != 'script' or attrs.get('src') not in ('source-data.js','map-data.js'):
                raise ValueError('external dependency in offline map')

    def handle_endtag(self, tag):
        if tag == 'script':
            self.in_data = False

    def handle_data(self, text):
        if self.in_data:
            self.blob += text


def data_script(data):
    return 'window.CODEMAP_DATA=' + json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':')).replace('<', '\\u003c') + ';\n'


def read_data(blob, page_js=None):
    data = json.loads(blob)
    if 'external' not in data: return data
    page_js = page_js if page_js is not None else (ROOT/'docs/codemap/map-data.js').read_text()
    if not page_js.startswith('window.CODEMAP_DATA=') or not page_js.endswith(';\n'):
        raise ValueError('invalid map-data.js wrapper')
    if hashlib.sha256(page_js.encode()).hexdigest() != data['sha256']:
        raise ValueError('stale map-data.js digest')
    return json.loads(page_js[len('window.CODEMAP_DATA='):-2])


def verify_html(page, source_js=None, page_js=None):
    from urllib.parse import unquote, parse_qs
    parser = MapParser()
    parser.feed(page)
    parser.close()
    data = read_data(parser.blob, page_js)
    if source_js is None:
        source_js = (ROOT/'docs/codemap/source-data.js').read_text(encoding='utf-8')
    if not source_js.startswith('window.CODEMAP_SOURCES=') or not source_js.endswith(';\n'):
        raise ValueError('invalid source-data.js wrapper')
    if hashlib.sha256(source_js.encode('utf-8')).hexdigest() != data['source_sha256']:
        raise ValueError('stale source-data.js digest')
    sources = json.loads(source_js[len('window.CODEMAP_SOURCES='):-2])
    expected_modules={r['module'] for r in data['records'].values() if r['kind']=='module'}
    if expected_modules != set(data['shape']['modules']): raise ValueError('module has no shape data')
    for module,brief in data['shape']['modules'].items():
        if not brief.get('purpose') or not brief.get('figures'):
            raise ValueError('missing shape data: '+module)
        for routine in brief['routines']:
            if routine['id'] not in data['records']: raise ValueError('dead shape routine: '+routine['id'])
        for knob in brief['knobs']:
            if knob['file'] not in sources or knob['name'] not in sources[knob['file']].splitlines()[knob['line']-1]:
                raise ValueError('stale control definition: '+knob['name'])
    from views.shape import attribution_errors
    errors=attribution_errors(data['shape']['measured'],data['shape']['modules'])
    if errors: raise ValueError('; '.join(errors))
    targets = parser.ids | set(data['records']) | {'overview'}
    links = parser.hrefs + [target for pair in data['links'] for target in pair]
    links.extend('phase:'+e[end] for e in data['flow'].get('edges', []) for end in ('from','to'))
    links.extend(view_references(data['views']))
    for row in data['records'].values():
        links.extend(row.get('children', [])+row.get('callers', [])+row.get('callees', []))
        if row.get('parent'):
            links.append(row['parent'])
        if row.get('file') and row['kind'] == 'function':
            if row['file'] not in sources or not (1 <= row['line'] <= row['end'] <= len(sources[row['file']].splitlines())):
                raise ValueError('missing/truncated source: '+row['id'])
    resolved = set()
    for target in links:
        value = unquote(target)
        if value not in targets and '=' in target:
            params = parse_qs(target)
            view = params.get('view', [''])[0]
            if view not in ('shape','brief','source','controls','attribution','calls','flow','memory','record','search','overview'):
                resolved.add('invalid view: '+view)
            for key in ('id','focus'):
                resolved.update(params.get(key, []))
        else:
            resolved.add(value)
    missing = sorted(resolved - targets)
    if missing:
        raise ValueError('dead map links: '+', '.join(missing))
    adjacent = defaultdict(set)
    for a, b in data['links']:
        adjacent[a].add(b)
    for key, row in data['records'].items():
        adjacent[key].update(row.get('children', []) + row.get('callers', []) + row.get('callees', []))
        if row.get('parent'):
            adjacent[key].add(row['parent'])
    reached, todo = set(), ['overview']
    while todo:
        key = todo.pop()
        if key not in reached:
            reached.add(key)
            todo.extend(adjacent[key] - reached)
    if set(data['records']) - reached:
        raise ValueError('unreachable map records')
    return len(links)


PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Halo720 · the code map</title><style>
:root{color-scheme:light dark;--bg:#f3f5f4;--paper:#fff;--ink:#172b32;--dim:#52646c;--line:#c7d5d7;--accent:#006c78;--chip:#e4eff0}
@media(prefers-color-scheme:dark){:root{--bg:#101b20;--paper:#19292f;--ink:#e3eded;--dim:#abc1c8;--line:#3d5961;--accent:#76d8da;--chip:#263e46}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 system-ui,sans-serif}header,main{max-width:1180px;margin:auto;padding:22px}header{border-bottom:1px solid var(--line)}h1{font-size:1.8rem;margin:0}h2{font-size:1.35rem;overflow-wrap:anywhere}h3{font-size:1.1rem}a{color:var(--accent);overflow-wrap:anywhere}button,input{font:inherit;color:var(--ink);background:var(--paper);border:1px solid var(--line);border-radius:6px;padding:8px}button{cursor:pointer}button[aria-pressed=true]{background:var(--accent);color:var(--bg)}#q{width:min(100%,580px);margin:12px 0}.toolbar,nav{display:flex;flex-wrap:wrap;gap:10px;align-items:center}nav a{padding:4px 9px}.arrows{flex-basis:100%;font-size:.9rem}.arrows p{margin:6px 0}.flow{display:flex;flex-wrap:wrap;gap:12px}.box{flex:1 1 230px;padding:16px;background:var(--paper);border:1px solid var(--line);border-top:4px solid var(--accent);border-radius:8px;text-decoration:none}.box span{display:block;margin-top:8px;color:var(--ink)}.card{background:var(--paper);padding:16px;margin:12px 0;border:1px solid var(--line);border-radius:8px}.card h3{margin:0 0 5px}.dim{color:var(--dim)}.badge{display:inline-block;font-size:.78rem;background:var(--chip);padding:1px 8px;margin:2px;border-radius:10px}.agent{display:none}body.agent-view .agent{display:block}details{margin:15px 0}summary{cursor:pointer;color:var(--accent)}pre{white-space:pre;overflow:auto;padding:15px;background:var(--bg);font:13px/1.6 ui-monospace,monospace;max-height:75vh}.doc{white-space:pre-wrap;max-height:none;overflow-wrap:anywhere}code{overflow-wrap:anywhere}#notice{padding:8px;border-left:3px solid var(--accent)}:focus-visible{outline:3px solid var(--accent);outline-offset:3px}@media(max-width:600px){header,main{padding:15px}.box{flex-basis:100%}h1{font-size:1.4rem}pre{font-size:12px}.card{padding:12px}}

select{font:inherit;padding:8px;background:var(--paper);color:var(--ink);border:1px solid var(--line);border-radius:6px}.filters{display:flex;flex-wrap:wrap;gap:12px;padding:12px;background:var(--paper);border:1px solid var(--line);border-radius:8px;margin:12px 0}.filters label{display:flex;gap:6px;align-items:center}.graph-scroll,.table-scroll{overflow:auto;max-width:100%;border:1px solid var(--line);border-radius:8px}.graph{display:block;min-width:780px;width:100%;background:var(--paper);font:13px system-ui,sans-serif}.graph text{fill:var(--ink);pointer-events:none}.graph rect{fill:var(--paper);stroke:var(--line);stroke-width:1.5}.graph a:hover rect,.graph a:focus rect{stroke:var(--accent);stroke-width:3}.graph .edge{fill:none;stroke:var(--dim);opacity:.2}.graph .hook{stroke:var(--accent);stroke-dasharray:8 4;opacity:.6}.graph .stock-out{stroke:#c67835;opacity:.6}.graph .unknown{stroke-dasharray:4 4}.graph .lit{opacity:1;stroke:var(--accent)}.graph .muted{opacity:.04}.graph .weight{fill:var(--accent);font-size:12px}.columns{display:grid;grid-template-columns:1fr 1.2fr 1fr;gap:12px}.group{padding:10px;border:1px solid var(--line);border-radius:8px;margin:10px 0;background:var(--paper)}.group h3{margin:0}.lane{border-left:3px solid var(--accent);padding:4px 14px;margin:16px 0}.lane header{padding:0;border:0}.decision{border-left:3px solid var(--dim);padding:8px 12px;margin:10px 0;background:var(--paper)}.arms{display:grid;grid-template-columns:1fr 1fr;gap:12px}.arm{padding:8px;border-top:1px solid var(--line)}.unknown-note{border:1px dashed var(--dim);padding:8px;border-radius:6px}.mem{font-size:.88rem;border:1px solid var(--line);border-radius:6px;padding:5px 8px;margin:6px 0}.mem a{display:inline-block;margin-right:8px}table{border-collapse:collapse;width:100%;font-size:.88rem}th,td{padding:9px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}th{background:var(--chip)}td{min-width:90px}td:first-child{max-width:280px;overflow-wrap:anywhere}th button{border:0;padding:0;background:transparent;text-align:left}.small{font-size:.88rem}.route{display:inline-block;padding:4px 0;margin-right:12px}.flowjump{font-size:.9rem;margin:4px 0}.count{color:var(--dim);font-size:.88rem}.chartmark{display:block;font:13px/1.4 ui-monospace,monospace;overflow-wrap:anywhere}@media(max-width:700px){.columns{grid-template-columns:1fr}.arms{grid-template-columns:1fr}.lane{padding-left:10px}.graph{min-width:780px}.filters{gap:8px}.filters label{font-size:.88rem}}
/*SHAPE_CSS*/
</style></head><body><header><h1>Halo720 · shape</h1>
<div class="toolbar"><a href="#view=shape">Shape</a><a href="#view=calls">Call graph</a><a href="#view=flow">Frame flow</a><a href="#view=memory">Memory</a><a href="#overview">Code wiki</a></div>
<details class="wiki-search"><summary>Search source / code wiki</summary><label for="q">Names and explanations</label><input type="search" id="q" placeholder="RT 2, gm_post, a symbol"><nav aria-label="Modules"><!--NAV--></nav></details></header>
<main id="main"><section id="overview"><h2>One frame, through the mod’s hooks</h2><p>Read the numbered stages in order. Some stages contain several hooks; split screen and mirrors can repeat them. Setup and diagnostic paths are marked separately. A conditional arrow means a setting or build can skip that work.</p><div class="flow"><!--DIAGRAM--></div></section></main>
<noscript><p>This offline map needs JavaScript enabled to navigate its embedded code and descriptions.</p></noscript>
<script type="application/json" id="map-data">/*DATA*/</script><script src="map-data.js"></script><script src="source-data.js"></script><script>
'use strict';
const D=window.CODEMAP_DATA,R=D.records,M=document.getElementById('main'),home=M.innerHTML;
D.sources=window.CODEMAP_SOURCES;if(!D.sources)throw Error('Keep source-data.js beside map.html for offline code navigation.');
const mode='owner';
function humanBytes(n){const a=Math.abs(n),scale=a>=1048576?1048576:a>=1024?1024:1;return Number((n/scale).toPrecision(3))+' '+(scale===1048576?'MB':scale===1024?'KB':'B')}
function byteText(e,text){
 const exact=[];const result=String(text).replace(/(?<![\w.])(-?[\d,]+(?:\.\d+)?)\s*(bytes|KiB|MiB|KB|MB|B)\b/g,(_,n,u)=>{const value=Number(n.replace(/,/g,''))*({B:1,bytes:1,KB:1024,KiB:1024,MB:1048576,MiB:1048576}[u]);exact.push(value+' bytes');return humanBytes(value)});
 e.textContent=result;if(exact.length)e.setAttribute('title',exact.join('; '));return e;
}
const E=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined){if((tag==='pre'&&cls!=='doc')||tag==='code')e.textContent=text;else byteText(e,text)}if(cls)e.className=cls;return e};
function link(id,label){if(id!=='overview'&&!R[id])throw Error('Missing map target: '+id);const a=E('a',label||R[id]?.title||'Frame flow');a.href=hrefFor({view:'record',id});return a}
function desc(r){return E('p',r[mode+'_text'])}
function badges(r){const e=E('div');for(const b of r.badges||[])e.append(E('span',b,'badge'));if(r.badges&&r.badges.length===0)e.append(E('span','compiled out / no active build','badge'));return e}
function card(id){const r=R[id],c=E('article',undefined,'card'),h=E('h3');h.append(link(id,r.title));c.append(h,desc(r));c.append(badges(r));return c}
function refs(title,ids){if(!ids?.length)return;M.append(E('h2',title));for(const id of ids)M.append(card(id))}
function code(r){if(!D.sources[r.file])return;const lines=D.sources[r.file].split('\n'),p=E('pre');p.tabIndex=0;p.setAttribute('aria-label','Source code');p.textContent=lines.slice(r.line-1,r.end).map((s,i)=>String(r.line+i).padStart(5)+'  '+s).join('\n');M.append(E('h2','Source · '+r.file+':'+r.line),p)}
function details(title,fill,open=false){const d=E('details'),s=E('summary',title);d.append(s);d.open=open;let filled=false;function run(){if(filled)return;filled=true;fill(d)}d.addEventListener('toggle',()=>{if(d.open)run()});if(open)run();M.append(d)}
function view(r){const trail=E('p');trail.append(link('overview'));if(r.module&&R['module:'+r.module])trail.append(' → ',link('module:'+r.module));if(r.parent&&r.parent!=='module:'+r.module)trail.append(' → ',link(r.parent));M.append(trail,E('h2',r.title),desc(r),badges(r));
 if(r.kind==='module'){M.append(routeLink({view:'calls',focus:r.id},'Open module call graph →'));
 const files=r.children.filter(k=>R[k].kind==='file');refs('Files — choose one to look inside',files);const bs=r.children.filter(k=>R[k].kind==='buffer');if(bs.length)details('Documented image buffers and tables',d=>bs.forEach(k=>d.append(card(k))),mode==='agent');details('Module contract, budgets and rules',d=>d.append(E('pre',D.sources['docs/modules/'+r.module+'.md'],'doc')),mode==='agent')}
 if(r.kind==='file'){const funcs=r.children.filter(k=>R[k].kind==='function'),bs=r.children.filter(k=>R[k].kind==='buffer');refs('Routines — choose one to read its code',funcs);if(bs.length)details('Buffers and tables ('+bs.length+')',d=>bs.forEach(k=>d.append(card(k))),mode==='agent');details('Complete file with line numbers',d=>{const p=E('pre',D.sources[r.file].split('\n').map((s,i)=>(i+1)+'  '+s).join('\n'));d.append(p)})}
 if(r.kind==='function')localGraph(r);
 if(r.kind==='stock'){refs('Mod callers',r.callers)}
 if(r.kind==='allocation'){M.append(E('p',r.agent_text));code(r)}
 if(r.kind==='function'||r.kind==='buffer'){if(r.kind==='function'){M.append(E('h3','Contract'),E('p',r.agent_text),E('pre',JSON.stringify({guard:r.guard,hooks:r.hooks,addresses:r.addresses,...r.facts},null,2),'doc'));refs('Called by (static candidates)',r.callers);refs('Calls (static candidates)',r.callees)}code(r)}
 if(r.kind==='phase'){for(const entry of r.entries){const p=E('p');p.append(link('module:'+entry.module,'Open '+entry.module+' module →'));if(entry.conditional)p.append(E('span','conditional: '+entry.gate,'badge'));M.append(p,card(entry.id));if(mode==='agent')M.append(E('pre',JSON.stringify(entry,null,2),'doc'))}const edges=D.flow.edges.filter(e=>e.from===r.id.slice(6));for(const edge of edges){const p=E('p');p.append(edge.conditional?'Conditional → ':'Next → ',link('phase:'+edge.to),E('span',' · '+edge[mode+'_text']));M.append(p)}}
}
function overview(){M.innerHTML=home;M.append(E('p',D.stats.unclear+' descriptions are marked unclear. Those entries identify an unresolved explanation; follow their source to investigate.','dim'));for(const e of M.querySelectorAll('[data-description]'))e.textContent=R[e.dataset.description][mode+'_text'];for(const e of M.querySelectorAll('[data-owner]'))e.textContent=' · '+e.dataset[mode];M.append(E('h2','Modules'));for(const r of Object.values(R).filter(r=>r.kind==='module'))M.append(card(r.id));M.append(E('p','Build badges show guarded source availability: release, playtest, dev:telem, dev:study and dev:ptagent. Call/resource edges are lexical candidates; Routine pages include contracts, guards and hook evidence.','dim'))}
function render(){
 state=readState();
 M.replaceChildren();M.className='';const q=state.search;document.getElementById('q').value=q||'';
 if(q){const needle=q.toLocaleLowerCase(),hits=Object.values(R).filter(r=>(r.title+' '+r.owner_text+' '+r.agent_text).toLocaleLowerCase().includes(needle));M.append(E('h2',hits.length+' matches'));for(const r of hits)M.append(card(r.id))}
 else if(state.view==='shape')shapeView();else if(state.view==='controls')controlsView();else if(state.view==='attribution')attributionView();else if(state.view==='brief')briefView(state.module);else if(state.view==='source')sourceView();else if(state.view==='calls')callView();else if(state.view==='flow')flowView();else if(state.view==='memory')memoryView();
 else if(state.id&&R[state.id]){if(R[state.id].kind==='module')briefView(R[state.id].module);else view(R[state.id])}else if(state.view==='overview')overview();
 else{M.append(E('p','This saved link does not name an item in this map.'));M.append(link('overview'))}
 for(const a of document.querySelectorAll('header .toolbar a')){const hash=a.getAttribute('href').slice(1);a.href=hrefFor(hash==='overview'?{view:'overview',id:''}:{view:new URLSearchParams(hash).get('view'),id:'',focus:''})}
}
/*VIEWS_JS*/
let timer;document.getElementById('q').oninput=e=>{clearTimeout(timer);const q=e.target.value;timer=setTimeout(()=>{location.hash=hrefFor({search:q,view:q?'search':'shape',id:''}).slice(1)},200)};
window.addEventListener('keydown',e=>{if(e.key==='Escape'){e.preventDefault();history.back()}});
window.addEventListener('hashchange',()=>{const next=readState(),same=['view','id','focus','chart'].every(k=>next[k]===state[k]);render();if(state.view==='flow'&&state.phase)document.getElementById('lane-'+state.phase)?.scrollIntoView?.();else if(!same)window.scrollTo(0,0)});render();
</script></body></html>
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture-sizes', metavar='TAG', help='capture the five completed local build variants before rendering')
    args = parser.parse_args()
    import subprocess
    # The reports, cards, hooks.tsv and sizes.tsv are the gate's (gate/crates/codemap, D-proc-79); this page reads them.
    gate = ['cargo', 'run', '--release', '-q', '--manifest-path', str(ROOT/'gate/Cargo.toml'), '-p', 'gate', '--', 'codemap', '--root', str(ROOT)]
    if args.capture_sizes: subprocess.run(gate+['--sizes', args.capture_sizes], check=True)
    subprocess.run(gate+['--write'], check=True)
    index = codemap.build_index(include_maps=False)
    page = render(index)
    source_js = source_script(index)
    data = page_data(index, codemap.description_inventory(index), codemap.read_descriptions(index['root']), json.loads((ROOT/'docs/codemap/flow.json').read_text()))
    page_js = data_script(data)
    links = verify_html(page, source_js, page_js)
    (ROOT/'docs/codemap/map-data.js').write_text(page_js, encoding='utf-8')
    sibling = ROOT/'docs/codemap/source-data.js'
    sibling.write_text(source_js, encoding='utf-8')
    target = ROOT/'docs/codemap/map.html'
    target.write_text(page, encoding='utf-8')
    from views.units import human
    for path in (target, ROOT/'docs/codemap/map-data.js', sibling):
        print('%s: %s' % (path.name, human(path.stat().st_size)))
    print('%d internal links checked; offline relative source data' % links)


if __name__ == '__main__':
    main()
