"""Conservative view facts shared by the offline graphs, tables and validation.

No disassembly, preprocessing or runtime claims: unresolved targets, conditions,
resource identities and sizes remain explicit. IDs always refer to the registry.
"""
import csv
import re
from collections import defaultdict

import codemap
from fragcheck import Sizes


def call_sites(symbol):
    body = symbol['body']
    base = symbol.get('body_line', symbol['line'])
    if symbol['kind'] == 'label':
        for m in re.finditer(r'(?m)^\s*(?:call|j[a-z]{1,4})\s+(?:dword\s+|near\s+)?([^;\n]+)', body):
            yield m[1].strip(), base + body[:m.start(1)].count('\n'), m.start(1)
        # GM thunks pass the stock callee as an argument and tail through gm_common.
        for m in re.finditer(r'GM_THUNK\s+\w+,\s*\w+,\s*(\w+)|push\s+dword\s+(0x[0-9a-fA-F]+)\s*\n\s*push\s+dword\s+GM_\w+', body):
            yield m[1] or m[2], base + body[:m.start()].count('\n'), m.start()
        for m in re.finditer(r'FR_KCALL\s+\w+,\s*(\w+),\s*(\w+)',body):
            yield m[2],base+body[:m.start()].count('\n'),m.start()
    elif symbol['kind'] == 'func':
        for m in codemap.CALL.finditer(body):
            if m[1] not in codemap.KW:
                yield m[1], base + body[:m.start()].count('\n'), m.start()
        for m in re.finditer(r'\(\s*\*\s*(\w+)\s*\)\s*\(', body):
            yield '*'+m[1], base + body[:m.start()].count('\n'), m.start()
        for m in re.finditer(r'\b(0x[0-9a-fA-F]+)[uUlL]*\s*\)\s*\(', body):
            yield m[1], base + body[:m.start()].count('\n'), m.start()


def decisions(symbol, sites, availability):
    """Branch evidence and possible direct calls on either arm, never guessed gates."""
    original, file = symbol['body'], symbol['file']
    body = original
    if symbol['kind']=='func':
        body = ''.join(re.sub(r'[^\n]', ' ', line) if re.match(r'\s*#',line) else line
                       for line in body.splitlines(keepends=True))
    base = symbol.get('body_line', symbol['line'])
    rows = []

    def add(line, condition, yes, no, derived=True, kind='runtime'):
        rows.append(dict(symbol=symbol['view_id'], file=file, line=line,
                         condition=condition, derived=derived, kind=kind,
                         taken=sorted(set(yes)), otherwise=sorted(set(no)),
                         badges=sorted(availability.get((file, line), ()))))

    if symbol['kind'] == 'func':
        def statement_end(start):
            while start < len(body) and body[start].isspace(): start += 1
            if start < len(body) and body[start] == '{':
                return codemap.close_at(body, start, '{', '}') + 1
            # A braceless nested if is deliberately unresolved rather than assigned
            # the first semicolon's misleading arm extent.
            if re.match(r'(?:if|for|while)\b', body[start:]): return None
            end = body.find(';', start)
            return end + 1 if end >= 0 else None

        def targets(start, end):
            lo, hi = base + body[:start].count('\n'), base + body[:end].count('\n')
            return [site[1] for site in sites if (start <= site[2] < end if len(site)>2 else lo <= site[0] <= hi)]

        for m in re.finditer(r'\b(if|switch|while)\s*\(', body):
            opening = body.find('(', m.start()); close = codemap.close_at(body, opening)
            condition = ' '.join(body[opening+1:close].split())
            end = statement_end(close+1)
            line = base + body[:m.start()].count('\n')
            if end is None or m[1] == 'switch':
                add(line, condition+' · branch condition not derived (arm mapping)', [], [], False)
                continue
            yes, no = targets(close+1, end), []
            tail = re.match(r'\s*else\b', body[end:])
            if tail:
                start_else = end+tail.end(); end_else = statement_end(start_else)
                if end_else is not None: no = targets(start_else, end_else)
            elif re.search(r'\breturn\b', body[close+1:end]):
                # Early-return guards: only the enclosing block's continuation.
                depth = body[:m.start()].count('{') - body[:m.start()].count('}')
                stop, current = len(body), depth
                for p in range(end, len(body)):
                    current += (body[p] == '{') - (body[p] == '}')
                    if current < depth: stop = p; break
                no = targets(end, stop)
            add(line, condition, yes, no)
        # Ternaries carry a real decision, but arm mapping needs a C parser.
        for m in re.finditer(r'\?', body):
            add(base+body[:m.start()].count('\n'), 'branch condition not derived (ternary)', [], [], False)
    elif symbol['kind'] == 'label':
        lines = body.splitlines()
        labels = {m[1]: i for i, text in enumerate(lines)
                  if (m := re.match(r'\s*([.\w]+):', text))}
        by_line = defaultdict(list)
        for site in sites: by_line[site[0]-base].append(site[1])

        def reachable(start):
            seen, todo, found = set(), [start], set()
            while todo:
                i = todo.pop()
                if i in seen or not 0 <= i < len(lines): continue
                seen.add(i); found.update(by_line[i])
                code = lines[i].strip()
                branch = re.match(r'(j\w+|loop\w*)\s+([.\w]+)', code)
                if branch:
                    op, target = branch.groups()
                    if target in labels: todo.append(labels[target])
                    if op != 'jmp': todo.append(i+1)
                elif not re.match(r'(?:ret\w*|iretd|ud2)\b', code): todo.append(i+1)
            return found

        for i, text in enumerate(lines):
            m = re.match(r'\s*(j(?!mp\b)\w+|loop\w*)\s+([^\s]+)', text)
            if not m: continue
            op, target = m.groups(); compare = None
            for previous in reversed(lines[max(0,i-5):i]):
                code = re.sub(r'^\s*[.\w]+:', '', previous).strip()
                if not code: continue
                if code.startswith('%'): break
                test = re.match(r'(cmp|test)\s+(.+)', code)
                if test: compare = test; break
                # MOV / LEA / PUSH / POP do not set flags; all others may.
                if not re.match(r'(mov\w*|lea|push\w*|pop\w*)\b', code): break
            condition = '%s %s → %s %s' % (compare[1], compare[2].strip(), op, target) if compare else 'branch condition not derived · '+op+' '+target
            add(base+i, condition, reachable(labels[target]) if target in labels else by_line[i],
                reachable(i+1), bool(compare))
    # Build guards include guards inside a routine, including macro-only arms.
    if symbol.get('flavour', 'all') != 'all':
        add(symbol['line'], 'build: '+symbol['flavour'], [site[1] for site in sites], [], kind='build')
    lines = original.splitlines()
    for i, text in enumerate(lines):
        m = re.match(r'\s*[#%](if\w*|elif\w*)\b\s*(.*)', text)
        if m:
            depth, arm_end, end = 0, len(lines), len(lines)
            for j in range(i+1,len(lines)):
                directive=re.match(r'\s*[#%](if\w*|elif\w*|else|endif)\b',lines[j])
                if not directive: continue
                op=directive[1]
                if op.startswith('if'): depth+=1
                elif op=='endif':
                    if depth==0: end=j; break
                    depth-=1
                elif depth==0 and arm_end==len(lines): arm_end=j
            arm_end=min(arm_end,end)
            add(base+i, 'build: '+m[1]+' '+m[2],
                [site[1] for site in sites if base+i < site[0] < base+arm_end],
                [site[1] for site in sites if base+arm_end < site[0] < base+end],kind='build')
    return rows


def build_views(index, items, records, availability, flow):
    """Join indexed calls, patch hooks, ledger names, source branches and storage."""
    sizes = Sizes(index)
    ids = {codemap.symbol_key(item['raw']): key for key,item in items.items() if item['kind']=='function'}
    by_name = index['by_name']
    with (index['root']/'re/names.tsv').open() as stream:
        ledger = list(csv.DictReader(stream, delimiter='\t'))
    stock = {int(r['addr'],16): r for r in ledger}
    aliases = defaultdict(set)
    # Function-pointer macros have type syntax the integer evaluator cannot read.
    for file,f in index['files'].items():
        for text in f['text'].splitlines():
            m = re.match(r'\s*(?:[#%]define\s+(\w+)|([A-Za-z_]\w*)\s+equ)\s+(.+)', text)
            if not m: continue
            name, value = m[1] or m[2], m[3].split(';')[0]
            n = sizes.value(value, file)
            if n is None and ('*' in value or 'GC_STD' in value):
                literals = re.findall(r'0x[\da-fA-F]+', value)
                if len(literals)==1: n = int(literals[0],16)
            if n in stock: aliases[name].add(n)
    edges, unknown, branches, operations = [], [], {}, []
    sites_by_id = defaultdict(list)

    def badges(file, line): return sorted(availability.get((file,line), ()))

    def stock_id(address, fallback=''):
        key = 'stock:%08x' % address
        if key not in records:
            entry = stock.get(address, {})
            records[key] = dict(id=key, kind='stock', module='stock game',
                title=entry.get('name', fallback or 'unnamed stock address')+' · 0x%08X' % address,
                owner_text=entry.get('comment','No ledger description; direct address in source.'),
                agent_text=entry.get('signature','') or 'Stock ABI not established by this view.',
                children=[], callers=[], callees=[], badges=['release','playtest','dev:telem','dev:study','dev:ptagent'])
        return key

    for a,b in index['calls']:
        source, target = ids[a],ids[b]
        # Call-site availability is refined below; the index remains authoritative
        # for internal resolution, including same-name static definitions.
        edges.append(dict(source=source,target=target,kind='call',badges=[]))
    internal = {(e['source'],e['target']):e for e in edges}
    for symbol in index['symbols']:
        source = ids[codemap.symbol_key(symbol)]
        symbol = dict(symbol, view_id=source)
        for name,line,offset in call_sites(symbol):
            clean = name.strip('[] ')
            targets=codemap.resolve(clean, symbol['file'], by_name)
            if not targets and '.' in clean and not clean.startswith('.'):
                targets=codemap.resolve(clean.split('.')[0],symbol['file'],by_name)
            resolved = [ids[codemap.symbol_key(s)] for s in targets
                        if codemap.symbol_key(s) in ids and (source,ids[codemap.symbol_key(s)]) in internal]
            if resolved:
                for target in resolved:
                    edge = internal[source,target]
                    edge['badges'] = sorted(set(edge['badges']) | set(badges(symbol['file'],line)))
                    sites_by_id[source].append((line,target,offset))
                continue
            values = aliases.get(clean,set())
            literal = sizes.value(clean, symbol['file'])
            if literal is not None and literal >= 0x10000: values = {literal}
            if len(values)==1:
                target = stock_id(next(iter(values)), clean)
                edge = dict(source=source,target=target,kind='stock-out',file=symbol['file'],line=line,
                            badges=badges(symbol['file'],line))
                edges.append(edge); sites_by_id[source].append((line,target,offset))
                records[target]['callers'].append(source)
                if target not in records[source]['callees']: records[source]['callees'].append(target)
            elif not clean.startswith('.') and clean not in codemap.KW:
                # Unknown calls include import pointers, register calls, callback
                # expressions and unresolved macros; no fabricated destination.
                unknown.append(dict(symbol=source,file=symbol['file'],line=line,
                                    text='indirect / unknown: '+name,badges=badges(symbol['file'],line)))
        if symbol['kind']=='func':
            # Catch member callbacks and explicit pointer expressions missed by CALL.
            for m in re.finditer(r'(?:->|\.)\w+\s*\(|\)\s*\(', symbol['body']):
                line = symbol.get('body_line',symbol['line'])+symbol['body'][:m.start()].count('\n')
                unknown.append(dict(symbol=source,file=symbol['file'],line=line,
                                    text='indirect / unknown: callback or cast expression',badges=badges(symbol['file'],line)))
        branches[source] = decisions(symbol,sites_by_id[source],availability)
    for edge in edges:
        if edge['kind']=='call' and not edge['badges']:
            edge['badges'] = sorted(set(records[edge['source']].get('badges',())) & set(records[edge['target']].get('badges',())))
    hooks = list(index['hooks'])
    kernel = next((s for s in index['symbols'] if s['name']=='kernel_init'),None)
    if kernel:
        hooks.append(dict(site='0x15CB1',file=kernel['file'],line=kernel['line'],target=codemap.symbol_key(kernel)))
    for hook in hooks:
        target = ids[hook['target']]
        edges.append(dict(source='stock-game',target=target,kind='hook',site=hook['site'],file=hook['file'],line=hook['line'],
                          badges=badges(hook['file'],hook['line'])))

    # Unique routine edges count once; hooks count distinct patch sites.
    merged = {}
    for edge in edges:
        key = (edge['source'],edge['target'],edge['kind'],edge.get('site',''))
        if key not in merged: merged[key]=edge
        else: merged[key]['badges']=sorted(set(merged[key]['badges'])|set(edge['badges']))
    edges = sorted(merged.values(),key=lambda e:(e['source'],e['target'],e['kind'],e.get('site','')))
    memory = memory_rows(index,items,records,sizes,availability,sites_by_id)
    buffer_names = defaultdict(set)
    for row in memory:
        base = re.match(r'\w+',row['name'])
        if base: buffer_names[base[0].removeprefix('OCC_')].add(row['id'])
    op_pattern = re.compile(r'alloc|CreateTexture|Create.*Surface|CreateRenderTarget|SetRenderTarget|setrt|Clear|clrfix|CopyRects|copyrect|free|release|gsurf_bind|rt_bind|rt_set|SetTexture|memset',re.I)
    for source, sites in sites_by_id.items():
        raw = items[source]['raw']
        candidates=[(line,target,offset,records[target]['title']) for line,target,offset in sites]
        resolved_offsets={offset for _,_,offset in sites}
        candidates += [(line,source,offset,name+' (unresolved call target)')
                       for name,line,offset in call_sites(raw) if offset not in resolved_offsets]
        for line,target,_,name in candidates:
            if not op_pattern.search(name): continue
            nearby = '\n'.join(index['files'][raw['file']]['text'].splitlines()[max(raw['line']-1,line-7):min(raw['end'],line+3)])
            buffers = sorted({k for token in re.findall(r'\b\w+\b',nearby)
                              for k in buffer_names.get(token.removeprefix('OCC_'),())
                              if records[k].get('file')==raw['file'] or len(buffer_names[token.removeprefix('OCC_')])==1})
            operations.append(dict(symbol=source,target=target,file=raw['file'],line=line,
                                   action=name,buffers=buffers,badges=badges(raw['file'],line),
                                   evidence='call name + nearby buffer identifiers (candidates)'))
    for row in memory:
        for site in row['allocated']:
            operations.append(dict(symbol=site['symbol'],target=site['symbol'],file=site['file'],line=site['line'],
                                   action='allocate '+row['name'],buffers=[row['id']],badges=site['badges'],evidence='indexed allocation site'))
    modules = sorted(k for k,r in records.items() if r['kind']=='module')
    derived = sum(b['derived'] for values in branches.values() for b in values)
    total = sum(len(values) for values in branches.values())
    phases={p['id']:p for p in flow['phases']}
    charts=dict(frame=[p for p in flow['phases'] if p['id'] not in ('setup','diagnostics')],
        boot=[dict(id='boot',title='Boot / install hooks',entries=[e for e in phases['setup']['entries'] if e['symbol']!='res_switch'])],
        mode=[dict(id='mode',title='Mode change · after Present',entries=[e for e in phases['setup']['entries'] if e['symbol']=='res_switch'])],
        crash=[dict(id='crash',title='Crash / hang callbacks · asynchronous',entries=[dict(id=key,module=records[key]['module'])
            for key,item in items.items() if item['kind']=='function' and item['raw']['name'] in
            ('crash_filter','hg_boot','hg_dpc_entry','gown_dpc_hook')])],
        dev=[dict(id='dev',title='Dev / playtest service callbacks',entries=[e for e in phases['diagnostics']['entries'] if e['module']!='crash'])])
    scopes={}
    for chart,lanes in charts.items():
        roots={e['id'] for p in lanes for e in p['entries']}
        scope=roots|{e['target'] for e in edges if e['source'] in roots and e['kind']=='call'}
        values=[b for key in scope for b in branches.get(key,[])]
        scopes[chart]=dict(derived=sum(b['derived'] for b in values),not_derived=sum(not b['derived'] for b in values),routines=len(scope))
    return dict(modules=modules,edges=edges,unknown=unknown,branches=branches,memory=memory,operations=operations,
                charts=charts,branch_scopes=scopes,branch_counts=dict(derived=derived,not_derived=total-derived),totals=memory_totals(memory))


def memory_rows(index, items, records, sizes, availability, sites):
    rows, named = [], defaultdict(list)
    functions = [(key,item['raw']) for key,item in items.items() if item['kind']=='function']
    root_names={'allocated at boot':{'kernel_init','fb_pool_init','mod_menu_boot_init','createdevice_hook'},
                'per mode change':{'res_switch'},'per map':{'seam_bsp_stub','occ_level'},
                'per frame':{'present_hook','gm_wb','gm_sky','occ_frame','seam_post','shot_gpu_copy'}}
    roots={codemap.symbol_key(raw):life for _,raw in functions for life,names in root_names.items() if raw['name'] in names}
    adjacent=defaultdict(set)
    for a,b in index['calls']: adjacent[a].add(b)
    contexts=defaultdict(set)
    for root,life in roots.items():
        seen,todo=set(),[root]
        while todo:
            key=todo.pop()
            if key in seen or (key in roots and roots[key]!=life): continue
            seen.add(key); contexts[key].add(life);todo.extend(adjacent[key]-seen)
    for key,item in items.items():
        if item['kind']!='buffer': continue
        raw = item['raw']
        row = dict(id=key,name=raw['name'],module=item['module'],file=raw['file'],line=raw['line'],
                   size=raw.get('size') or 'unknown',bytes=None,lifetime='unknown',lifetime_evidence='',
                   allocated=[],freed=[],readers=len(raw.get('readers',[])),writers=len(raw.get('writers',[])),
                   badges=records[key].get('badges',[]),accounting='storage')
        if raw['kind'].startswith('documented'):
            row.update(accounting='documented alias (excluded from totals)',badges=['release','playtest','dev:telem','dev:study','dev:ptagent'])
        elif not raw['kind'].startswith('allocation'):
            row.update(bytes=sizes.resource(raw),lifetime='static in the cave',lifetime_evidence='indexed static storage declaration')
        rows.append(row); named[raw['name'].removeprefix('OCC_')].append(row)
    for i,site in enumerate(index['allocation_sites']):
        owner = next(((k,s) for k,s in functions if s['file']==site['file'] and s['line']<=site['line']<=s['end']),None)
        if not owner: continue
        source,raw = owner
        candidates = named.get(site['name'].removeprefix('OCC_'),[])
        # The allocation is backing memory, distinct from its pointer/header.
        key = 'allocation:%s:%d:%d' % (site['file'],site['line'],i)
        linked = next((r for r in candidates if r['file']==site['file'] and r['accounting']=='storage'),None)
        if linked and items[linked['id']]['raw']['kind'].startswith('allocation'):
            row = linked
            row.update(size=site['size'] or 'unknown',accounting='allocation site (may alias/reallocate)')
        else:
            row = dict(id=key,name=site['name'],module=records[source]['module'],file=site['file'],line=site['line'],
                       size=site['size'] or 'unknown',bytes=None,lifetime='unknown',lifetime_evidence='',allocated=[],freed=[],
                       readers=sum(r['readers'] for r in candidates),writers=sum(r['writers'] for r in candidates),
                       badges=[],accounting='allocation site (may alias/reallocate)')
            rows.append(row)
            records[key] = dict(id=key,kind='allocation',title=site['name'],module=row['module'],parent=source,
                                file=site['file'],line=site['line'],end=site['line'],children=[],callers=[],callees=[],
                                owner_text='Allocation call: '+site['kind'].removeprefix('allocation via ')+'. Size: '+row['size'],
                                agent_text='Call-site storage identity may alias another row. Inspect the allocating routine for ownership.',badges=[])
        row['bytes'] = sizes.resource(site) if not site['size'].startswith('dimensions/') else None
        row['badges'] = sorted(set(row['badges']) | set(availability.get((site['file'],site['line']),())))
        context = raw['name'].lower();reachable=contexts[codemap.symbol_key(raw)]
        # An allocator reachable during rendering may lazily create persistent
        # storage. Frame reachability alone says nothing about its lifetime.
        life = (next(iter(reachable)) if len(reachable)==1 and 'per frame' not in reachable else
                'per mode change' if re.search(r'mode|res_switch|hybrid_alloc|resolve_alloc',context) else
                'per map' if re.search(r'bsp|map_|level_',context) else
                'allocated at boot' if re.search(r'boot|init|install',context) else
                'unknown')
        evidence=('call reachability: '+', '.join(sorted(reachable)) if len(reachable)==1 and life!='unknown' else 'allocator routine name: '+raw['name'])
        row.update(lifetime=life,lifetime_evidence=evidence+' (cadence hint; not a proven free window)')
        row['allocated'].append(dict(symbol=source,file=site['file'],line=site['line'],badges=row['badges']))
        records[row['id']]['badges']=row['badges']
    # Lexical free evidence requires a resource identifier in that call's arguments
    # or bounded straight-line asm argument setup. Never infer a free from name alone.
    name_files=defaultdict(set)
    for row in rows: name_files[row['name'].removeprefix('OCC_')].add(row['file'])
    for key,raw in functions:
        if raw['kind'] not in ('func','label'): continue
        for name,line,offset in call_sites(raw):
            if not re.search(r'free|release',name,re.I): continue
            text = index['files'][raw['file']]['text'].splitlines()
            if raw['kind']=='func':
                opening=raw['body'].find('(',offset)
                end=codemap.close_at(raw['body'],opening) if opening>=0 else offset
                evidence=raw['body'][opening+1:end]
            else:
                evidence='\n'.join(text[max(raw['line']-1,line-5):line])
                # Stop at a preceding call/branch so argument hints do not leak
                # from an earlier free in a different straight-line block.
                setup=evidence.splitlines()[:-1]
                start=next((i+1 for i in range(len(setup)-1,-1,-1)
                            if re.search(r'\b(?:call|j\w+|ret)\b',setup[i])),0)
                evidence='\n'.join(setup[start:])
            for row in rows:
                if row['file']!=raw['file'] and len(name_files[row['name'].removeprefix('OCC_')])!=1:
                    continue
                if re.search(r'\b(?:OCC_)?'+re.escape(row['name'].removeprefix('OCC_'))+r'\b',evidence):
                    row['freed'].append(dict(symbol=key,file=raw['file'],line=line,badges=sorted(availability.get((raw['file'],line),()))))
    for row in rows:
        if row['lifetime']!='unknown': continue
        if any(a['symbol']==f['symbol'] and a['line']<f['line'] and
               'per frame' in contexts[codemap.symbol_key(items[a['symbol']]['raw'])]
               for a in row['allocated'] for f in row['freed']):
            row.update(lifetime='per frame',lifetime_evidence='same-routine allocate/free in frame-reachable code (hint; conditional paths may retain it)')
    from views.memory_facts import refine
    refine(index, rows, records, items)
    return sorted(rows,key=lambda r:(r['module'],r['name'],r['id']))


def memory_totals(rows):
    totals = {group:{} for group in ('module','lifetime')}
    totals['lifetime']={key:dict(bytes=0,unknown=0,rows=0) for key in
                        ('static in the cave','allocated at boot','per mode change','per map','per frame','unknown')}
    for row in rows:
        if 'release' not in row['badges'] or row.get('excluded') or row['accounting'].startswith('documented'): continue
        for group in totals:
            value = totals[group].setdefault(row[group],dict(bytes=0,unknown=0,rows=0))
            value['rows']+=1
            if row['bytes'] is None: value['unknown']+=1
            else: value['bytes']+=row['bytes']
    return totals


def view_references(views):
    """Every ID in every view, including unused/collapsed branches, is checked."""
    refs = list(views['modules'])
    for lanes in views['charts'].values():
        for phase in lanes:
            refs.extend(e['id'] for e in phase['entries'])
    for edge in views['edges']: refs.extend([edge['source'],edge['target']])
    for row in views['unknown']: refs.append(row['symbol'])
    for source,rows in views['branches'].items():
        refs.append(source)
        for row in rows: refs.extend([row['symbol']]+row['taken']+row['otherwise'])
    for row in views['operations']: refs.extend([row['symbol'],row['target']]+row['buffers'])
    for row in views['memory']:
        refs.append(row['id'])
        for site in row['allocated']+row['freed']: refs.append(site['symbol'])
    return refs
