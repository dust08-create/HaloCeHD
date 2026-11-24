"""Measured whole-tree synthesis. Source evidence, never estimated runtime costs."""
import csv
import ast
import fnmatch
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path


def owner(path, modules):
    return next((m for m, patterns in modules.items() if any(fnmatch.fnmatchcase(path, p) for p in patterns)), None)


def sections(text):
    return {m[1].lower(): m[2].strip() for m in re.finditer(r'^## ([^\n]+)\n(.*?)(?=^## |\Z)', text, re.M | re.S)}


def capture(index, tag):
    """Freeze measured map/nm ranges; padding follows its preceding symbol.

    nm is address-only in this builder, so these are spans INCLUDING alignment,
    not ELF st_size. Ambiguous private names remain unattributed. No proportional
    assignment, anonymous-data guessing, or source-line byte estimates.
    """
    root = index['root']
    modules = json.loads((root/'docs/modules/modules.json').read_text())
    symbols = defaultdict(set)
    for raw in index['symbols'] + index['globals']:
        symbols[raw['name']].add(raw['file'])
    builds = {}
    for suffix in ('r', 'p', '', 's', 'pta'):
        stem = tag + suffix
        manifest = json.loads((root/('builds/'+stem+'.json')).read_text())
        manifest['flags'] = {k:v for k,v in manifest['flags'].items() if k not in ('src','out')}
        mapped = (root/('builds/'+stem+'.map')).read_text()
        off = int(re.search(r'^([0-9A-F]+)  OCC_OFF$', mapped, re.M)[1], 16)
        start = 0x3B5000
        spans = []
        def add_ranges(entries, end, domain):
            addresses = sorted(entries)
            for i, address in enumerate(addresses):
                stop = addresses[i+1] if i+1 < len(addresses) else end
                if stop <= address: continue
                names = entries[address]
                files = set()
                for name, _ in names:
                    base = re.sub(r'\.(?:constprop|isra|part|cold)\b.*', '', name)
                    if domain == 'asm': base = base.split('.')[0]
                    files.update(symbols.get(base, ()))
                # Several aliases are safe only when they agree on one file.
                file = next(iter(files)) if len(files) == 1 else None
                module = owner(file, modules) if file else None
                spans.append(dict(name=' / '.join(n for n,_ in names), address=address, bytes=stop-address,
                                  file=file, module=module or 'unattributed', domain=domain,
                                  evidence='docs/codemap/sizes.tsv',
                                  line=names[0][1]))
        entries = defaultdict(list)
        for line, text in enumerate((root/('builds/'+stem+'.nm')).read_text().splitlines(), 1):
            m = re.fullmatch(r'([0-9a-fA-F]+) [TtDdBbRr] ([\w.]+)', text)
            if m and start+off <= int(m[1],16) < start+manifest['cave_used']:
                entries[int(m[1],16)].append((m[2],line))
        add_ranges(entries, start+manifest['cave_used'], 'C')
        entries = defaultdict(list)
        in_text = False
        for line, text in enumerate(mapped.splitlines(), 1):
            if 'Section .text' in text: in_text = True
            if not in_text: continue
            m = re.fullmatch(r'\s*([0-9A-Fa-f]+)\s+([0-9A-Fa-f]+)\s+([\w.]+)',text)
            if m and start <= int(m[2],16) < start+manifest['asm_used']:
                entries[int(m[2],16)].append((m[3],line))
        add_ranges(entries, start+manifest['asm_used'], 'asm')
        assigned = sum(s['bytes'] for s in spans)
        spans.append(dict(name='alignment / reserved gap', address=start+manifest['asm_used'],
                          bytes=manifest['cave_used']-assigned, file=None,module='unattributed',domain='gap',
                          evidence='docs/codemap/sizes.tsv',line=1))
        builds[manifest['flags']['flavour']] = dict(tag=stem, used=manifest['cave_used'],capacity=manifest['cave_size'],
                            asm=manifest['asm_used'],offset=off,c=manifest['occ_size'],spans=spans,
                            evidence='docs/codemap/sizes.tsv',commit=manifest['commit'])
    result = dict(method='Address spans include inter-symbol alignment; ambiguous names and reserved gaps remain unattributed.',
                  source_sha256=source_digest(index), builds=builds)
    write_sizes(root, result)
    return read_sizes(root)


def source_digest(index):
    return hashlib.sha256(''.join(p+'\0'+f['text']+'\0' for p,f in sorted(index['files'].items()) if p.startswith('src/')).encode()).hexdigest()


def controls(index, records, availability, modules):
    """Explicit knobs/settings, not all OCC exports (which include counters).

    Use indexed storage definitions plus control language on their declaration;
    preserve multi-declarators and build-specific initial values. Gate references
    are quoted source branches rather than guessed English descriptions.
    """
    uses=defaultdict(list)
    for file,src in index['files'].items():
        if not file.startswith('src/'): continue
        for line,text in enumerate(src['text'].splitlines(),1):
            if re.search(r'\b(?:if|cmp|test|ifdef|ifndef)\b',text):
                for name in set(re.findall(r'\b[A-Za-z_]\w*\b',text)):
                    uses[name].append(dict(file=file,line=line,text=text.strip()[:180]))
    rows=[]; seen=set()
    explicit_names={'nmx_on','obi_on','ip_on','ip_lazy_n','seam_src','g_occ_on','g_gov_en','g_hy_exp','g_hy_direct','seam_mbat','seam_mbud','seam_arkb','seam_pkb'}
    excluded={'lsc_cone_e','g_force_plain','m64_on','gov_res_steps','gov_res_maxH','gcs_rest','gcs_room','g_cap_state','st_sm_adv','tl_rep','g_pt_loading','fx_ini_status','set_texfilt','set_fps','set_vsync','cv0_held','gocc_cva','hyb_bva','occ_vcount','dch_hit','dch_miss','se_abud','se_dc1','se_dc2','sls_bad','sls_ph','sls_v','sem_c','gov_gpu_lim','gcs_lever','gov_unr_n','arena_act','arena_app','gov_shd_lv','gov_hy_us','g_ini_loaded','g_tl_bin','g_seam_on','g_seam_menu'}
    for raw in index['globals']:
        file=raw['file']; name=raw['name']; line=raw['line']
        if not file.startswith('src/') or raw.get('local') or raw.get('dims') and not raw.get('scalar'): continue
        if name in excluded or name in seen: continue
        text=index['files'][file]['text'].splitlines()[line-1]
        comment=re.search(r';(.*)' if file.endswith('.asm') else r'/\*(.*?)\*/|/\*(.*)|//(.*)',text)
        note=next((x for x in comment.groups() if x is not None),'').strip() if comment else ''
        code=text[:comment.start()] if comment else text
        setting=name.startswith('set_')
        explicit=bool(re.search(r'knob|poke|A/B|default|toggle|option|override|tuning|enabled|[01]\s*[=:]?\s*(?:off|on)|0\s*=|1\s*=',note,re.I))
        explicit = explicit or name in explicit_names
        if not setting and not explicit: continue
        if re.search(r'_(?:st|stat|bytes|count|fail|peak|cur|last|gen|cyc|sum|ptr|base|end|va|lv|us)$',name): continue
        if 'const' in raw.get('type','').split(): continue
        m=re.search(r'\b'+re.escape(name)+r'\s*(?::\s*d[bwdq]\s+([^;]+)|=\s*([^;,]+))',code)
        value=next((v for v in m.groups() if v is not None),'0') if m else '0 (C zero initialization)'
        gates=uses.get(name,[])+uses.get('OCC_'+name,[])
        if not gates and not setting and name not in explicit_names and not re.search(r'KNOB|poke|A/B|toggle',note,re.I): continue
        seen.add(name)
        rows.append(dict(name=name,value=value.strip(),file=file,line=line,module=owner(file,modules),gates=note or (gates[0]['text'] if gates else 'gate not derived'),uses=gates,badges=sorted(availability.get((file,line),()))))
    for file,f in index['files'].items():
        if file!='src/features/shadows.c': continue
        for line,text in enumerate(f['text'].splitlines(),1):
            m=re.match(r'#define (SHD_RCV_SCIS|SHD_RCV_SKIP|SHD_BLUR_MAX_PX)\s+(\w+)',text)
            if m: rows.append(dict(name=m[1],value=m[2],file=file,line=line,module='shadows',gates=uses[m[1]][0]['text'] if uses[m[1]] else 'padded window-pixel larger side threshold',uses=uses[m[1]],badges=sorted(availability.get((file,line),()))))
    return sorted(rows,key=lambda r:(r['module'] or '','release' not in r['badges'],r['file'],r['line'],r['name']))


def validate_figures(index, figures):
    errors=[]
    for module, spec in figures.items():
        extra=spec.get('state',{}).get('citations',[])+[c for cost in spec.get('costs',[]) if isinstance(cost,dict) for c in cost.get('citations',[])]
        for ref in extra:
            path=index['root']/ref.get('file',''); lines=path.read_text().splitlines() if path.is_file() else []
            if not 1<=ref.get('line',0)<=len(lines) or ref.get('text','') not in lines[ref['line']-1]:
                errors.append('stale shape evidence: '+module+' '+str(ref))
        if spec.get('skip'):
            if not spec.get('reason'): errors.append('figure skip lacks reason: '+module)
            continue
        if not spec.get('figures'): errors.append('missing technique figure: '+module)
        for fig in spec.get('figures',[]):
            ids={n['id'] for n in fig['nodes']}
            if not fig.get('caption') or not fig.get('citations'): errors.append('figure missing caption/citation: '+module)
            for node in fig['nodes']:
                if not node.get('citations'): errors.append('figure stage lacks citation: '+module+'/'+node['id'])
            for edge in fig.get('edges',[]):
                if edge['from'] not in ids or edge['to'] not in ids: errors.append('figure dead edge: '+module)
            refs=fig.get('citations',[])+[c for n in fig['nodes'] for c in n.get('citations',[])]+[c for e in fig.get('edges',[]) for c in e.get('citations',[])]
            for ref in refs:
                path=ref.get('file',''); lines=(index['root']/path).read_text().splitlines() if (index['root']/path).is_file() else []
                ln=ref.get('line',0)
                if not 1<=ln<=len(lines) or ref.get('text','') not in lines[ln-1]: errors.append('stale figure citation: '+module+' '+str(ref))
                if ref.get('symbol') and not any(s['file']==path for s in index['by_name'].get(ref['symbol'],[])):
                    # Data labels and constants must still have a source definition.
                    name=ref['symbol']; pattern=r'(?:^\s*[#%]define\s+'+re.escape(name)+r'\b|^\s*'+re.escape(name)+r'\s+(?:equ|=)|\b'+re.escape(name)+r'\s*[:;=\[])'
                    if not re.search(pattern,'\n'.join(lines),re.M): errors.append('missing figure symbol: '+ref['symbol'])
                if ref.get('address') and not re.search(r'0x0*'+format(int(ref['address'],16),'x')+r'\b','\n'.join(lines),re.I): errors.append('missing figure address: '+ref['address'])
    return errors


def attribution_errors(measured, modules):
    errors=[]
    release=measured['builds']['release']
    known=sum(s['bytes'] for s in release['spans'] if s['module'] in modules)
    if 100*known/release['used']<90: errors.append('release attribution coverage below 90%')
    for build,data in measured['builds'].items():
        spans=sorted((s for s in data['spans'] if s['bytes']),key=lambda s:s['address'])
        cursor=0x3B5000
        for span in spans:
            if span['address']!=cursor or span['bytes']<0: errors.append('non-partitioning measured spans: '+build); break
            cursor+=span['bytes']
            if span['module'] not in modules and span['module']!='unattributed': errors.append('unknown measured module: '+span['module'])
        if cursor!=0x3B5000+data['used']: errors.append('cave total mismatch: '+build)
    return errors


def synthesize(index, items, records, availability, flow, views):
    from fragcheck import Sizes
    evaluator=Sizes(index)
    root=index['root']; modules=json.loads((root/'docs/modules/modules.json').read_text())
    measured=read_sizes(root)
    figures={m:json.loads((root/('docs/codemap/figures/'+m+'.json')).read_text()) for m in modules}
    overview=json.loads((root/'docs/codemap/overview.json').read_text())
    errors=validate_figures(index,dict(figures,overview=overview))+attribution_errors(measured,modules)
    builder=ast.parse((root/'tools/build.py').read_text())
    capacities=next(ast.literal_eval(node.value) for node in builder.body if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='CAVE_SIZES' for t in node.targets))
    for build,b in measured['builds'].items():
        if b['capacity']!=capacities[build]: errors.append('measured cave capacity disagrees with tools/build.py: '+build)
    if measured['source_sha256']!=source_digest(index): errors.append('size evidence source digest changed; rebuild and capture sizes')
    release=measured['builds']['release']
    attributed=sum(s['bytes'] for s in release['spans'] if s['module']!='unattributed')
    coverage=100*attributed/release['used']
    if coverage<90: errors.append('release attribution coverage below 90%: %.2f'%coverage)
    knobs=controls(index,records,availability,modules)
    with (root/'re/names.tsv').open() as stream: ledger={int(r['addr'],16):r['name'] for r in csv.DictReader(stream,delimiter='\t')}
    adjacency=defaultdict(set)
    for edge in views['edges']:
        if edge['kind']=='call': adjacency[edge['source']].add(edge['target'])
    phase_modules={}
    for phase in flow['phases']:
        seen=set(); todo=[e['id'] for e in phase['entries']]
        while todo:
            key=todo.pop()
            if key in seen: continue
            seen.add(key); todo.extend(adjacency[key]-seen)
        phase_modules[phase['id']]={records[key]['module'] for key in seen}
    for node in overview['figures'][0]['nodes']:
        for action in node['interventions']: phase_modules.setdefault(node['id'],set()).add(action['module'])
    from views.hooks import read_hooks
    hook_facts=read_hooks(root)
    result={}
    for module in modules:
        doc=(root/('docs/modules/'+module+'.md')).read_text(); parts=sections(doc)
        functions=[(k,i['raw']) for k,i in items.items() if i['kind']=='function' and i['module']==module]
        hooks=[]
        for edge in views['edges']:
            if edge['kind']!='hook' or records[edge['target']]['module']!=module: continue
            site=evaluator.value(edge['site'],edge['file'])
            text=index['files'][edge['file']]['text'].splitlines()[edge['line']-1]
            patch=re.search(r'PATCH_D32\s+[^,]+,\s*(0x[0-9a-fA-F]+)\s*-\s*\((0x[0-9a-fA-F]+)\s*\+\s*5\)',text)
            callee=int(patch[1],16) if patch else None
            instruction=patch[2] if patch else edge['site']
            name=ledger.get(site) or (ledger.get(callee)+' at 0x%X'%callee if callee in ledger else 'unnamed stock symbol')
            hooks.append(dict(edge,name=name,instruction=instruction,stock_target=callee))
        ids={k for k,_ in functions}
        incoming=[e for e in views['edges'] if e['kind']=='call' and e['target'] in ids and e['source'] not in ids]
        outgoing=[e for e in views['edges'] if e['kind']=='call' and e['source'] in ids and e['target'] not in ids]
        fan=Counter(e['target'] for e in incoming)
        sizes={k:sum(s['bytes'] for s in release['spans'] if s['file']==raw['file'] and raw['name'] in re.split(r' / |\.(?:constprop|isra|part)\.',s['name'])) for k,raw in functions}
        entry={e['target'] for e in hooks}
        ordered=sorted(functions,key=lambda p:('release' not in records[p[0]]['badges'],p[0] not in entry,-fan[p[0]],-sizes[p[0]],p[0]))
        selected=ordered[:5]
        buffers=[r for r in views['memory'] if r['module']==module]
        state_buffers=[]
        for raw in index['globals']:
            if owner(raw['file'], modules)!=module or raw.get('dims'): continue
            typ=raw['type'].replace('static ', '').replace('const ', '').strip()
            text=index['files'][raw['file']]['text']
            match=re.search(r'sizeof\(\s*(?:'+re.escape(typ)+'|'+re.escape(raw['name'])+r')\s*\)\s*==\s*(\d+)[uU]?',text)
            if match:
                state_buffers.append(dict(name=raw['name'],bytes=int(match[1]),lifetime='static in the cave',file=raw['file'],line=raw['line']))
        alloc=[r for r in buffers if r['lifetime']!='static in the cave' and not r.get('excluded') and not r['accounting'].startswith('documented') and 'release' in r['badges']]
        permanent={life:dict(bytes=sum(r['bytes'] or 0 for r in alloc if r['lifetime']==life),unknown=sum(r['bytes'] is None for r in alloc if r['lifetime']==life),conditional_bytes=sum(r['bytes'] or 0 for r in alloc if r['lifetime']==life and r.get('optional')),ids=[r['id'] for r in alloc if r['lifetime']==life]) for life in sorted({r['lifetime'] for r in alloc})}
        built=sorted({b for k,_ in functions for b in records[k]['badges']})
        shared={'geaa':{'set_msaa_sp','set_msaa_mp','set_msaa_menu'},'culler':{'set_occ'},'frame':{'set_interp'}}
        own_knobs=[k for k in knobs if k['module']==module or k['name'] in shared.get(module,set())]
        evidence=figures[module].get('state',{})
        if 'release' not in built:
            state='playtest-only' if 'playtest' in built else 'dev-only' if any(b.startswith('dev:') for b in built) else 'header-only · inlined into release callers' if module=='stock' else 'host-only'
        else: state=evidence.get('label','default-on in release')
        verification='verification not recorded'
        for phrase in ('hardware-verified','emulator only'):
            if re.search(r'(?<!not )\b'+phrase+r'\b',doc,re.I): verification=phrase
        rules=[l.removeprefix('- ') for l in parts.get('rules','').splitlines() if l.startswith('- ')]
        flags=[]
        longest=sorted(functions,key=lambda p:-(p[1]['end']-p[1]['line']))[:3]
        branched=sorted(functions,key=lambda p:-len(views['branches'].get(p[0],[])))[:3]
        flagged={k:raw for k,raw in longest+branched}
        for k,raw in flagged.items():
            branches=len(views['branches'].get(k,[])); lines=raw['end']-raw['line']+1
            if lines>120 or branches>20: flags.append(dict(text='%s: %d lines, %d branches (threshold 120 lines / 20 branches)'%(raw['name'],lines,branches),id=k))
        unknown=[r for r in buffers if r['bytes'] is None]
        if unknown: flags.append(dict(text='%d buffers with unknown size'%len(unknown),ids=[r['id'] for r in unknown]))
        unnamed=[h for h in hook_facts if h['module']==module and h['stock_name']=='unnamed']
        if unnamed: flags.append(dict(text='%d hooks without named containing stock functions'%len(unnamed),file='docs/codemap/hooks.tsv',line=2))
        unchecked=[r for r in rules if '[no check yet]' in r or '[check:' not in r]
        if unchecked: flags.append(dict(text='%d rules with no check'%len(unchecked),file='docs/modules/'+module+'.md',line=doc.splitlines().index('## Rules')+1))
        phase_ids={phase for phase,members in phase_modules.items() if module in members}
        costs=figures[module].get('costs',['GPU work: not derived. CPU iteration domain: not derived.'])
        result[module]=dict(name=module,purpose=(parts.get('purpose','').splitlines()[0].rstrip('.')+'. '+ '; '.join(l.rstrip('.') for l in parts.get('purpose','').splitlines()[1:] if l.strip())+'.'),
            routines=[dict(id=k,bytes=sizes[k],fanin=fan[k],clause=records[k]['owner_text'].split('. ')[0].split(';')[0].rstrip('.')) for k,_ in selected],helpers=[k for k,_ in ordered[5:]],
            stock_paths=[dict(h,line=ln) for ln,h in enumerate(hook_facts,2) if h['module']==module], state_buffers=state_buffers,
            hooks=hooks,release_hooks=sum('release' in h['badges'] for h in hooks),permanent=permanent,buffers=[r['id'] for r in buffers],knobs=own_knobs,
            built=built,state=state,state_evidence=evidence,verification=verification,
            rules=rules,questions=parts.get('open questions',''),flags=flags,
            incoming=dict(count=len(incoming),top=Counter(records[e['source']]['module'] for e in incoming).most_common(3)),
            outgoing=dict(count=len(outgoing),top=Counter(records[e['target']]['module'] for e in outgoing).most_common(3)),
            touches=figures[module].get('touches','Render targets / D3D state: not derived.'),costs=costs,phases=sorted(phase_ids),
            bytes={build:sum(s['bytes'] for s in data['spans'] if s['module']==module) for build,data in measured['builds'].items()},figures=figures[module])
    if errors: raise ValueError('; '.join(errors))
    return dict(modules=result,overview=overview,measured=measured,coverage=coverage,knob_count=len(knobs),hook_count=len([e for e in views['edges'] if e['kind']=='hook' and 'release' in e['badges']]),all_hook_count=len([e for e in views['edges'] if e['kind']=='hook']),
                unattributed=sorted([s for s in release['spans'] if s['module']=='unattributed'],key=lambda s:-s['bytes']))


def write_sizes(root, measured):
    """One compact, exact table; metadata rows share the six-column schema."""
    path = root/'docs/codemap/sizes.tsv'
    with path.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream, delimiter='\t', lineterminator='\n')
        writer.writerow(['build', 'symbol', 'start', 'bytes', 'file', 'module'])
        writer.writerow(['meta', 'source_sha256', '', '', measured['source_sha256'], ''])
        for build, data in measured['builds'].items():
            for key in ('used', 'capacity', 'asm', 'offset', 'c'):
                writer.writerow([build, '@'+key, '', data[key], '', ''])
            for key in ('tag', 'commit'):
                writer.writerow([build, '@'+key, '', '', data[key], ''])
            for span in sorted(data['spans'], key=lambda s:(s['address'], s['name'])):
                writer.writerow([build, span['name'], '0x%08X'%span['address'], span['bytes'], span['file'] or '', span['module']])


def read_sizes(root):
    """Reconstruct the measured partition using committed inputs alone."""
    result = dict(source_sha256='', builds={})
    with (root/'docs/codemap/sizes.tsv').open(encoding='utf-8', newline='') as stream:
        reader = csv.DictReader(stream, delimiter='\t')
        if reader.fieldnames != ['build','symbol','start','bytes','file','module']:
            raise ValueError('invalid sizes.tsv header')
        for line, row in enumerate(reader, 2):
            if row['build']=='meta':
                result[row['symbol']]=row['file']; continue
            data=result['builds'].setdefault(row['build'],dict(spans=[],evidence='docs/codemap/sizes.tsv',line=line))
            if row['symbol'].startswith('@'):
                key=row['symbol'][1:]
                data[key]=int(row['bytes']) if row['bytes'] else row['file']
            else:
                data['spans'].append(dict(name=row['symbol'],address=int(row['start'],16),bytes=int(row['bytes']),
                    file=row['file'] or None,module=row['module'],evidence='docs/codemap/sizes.tsv',line=line))
    return result
