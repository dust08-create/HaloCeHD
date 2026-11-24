"""Small Markdown rendering of the same facts as the human map."""
from collections import Counter
import re
from .units import size, prose


def markdown_card(data, module, routine=None, _routine_budget=2200):
    records=data['records']; views=data['views']; m=data['shape']['modules'][module]
    def loc(r): return '%s:%s'%(r['file'],r['line'])
    def row(k): return records[k]
    def name(k): return row(k)['title']
    def compact(text): return re.sub(r'\s+', ' ',text).strip().replace('|','/')
    base='../../..'
    def ref(path,label=None): return '[%s](%s/%s)'%(label or path,base,path)
    lines=['# '+module,'',prose(m['purpose']),'',
        'State: '+prose(m['state'])+'. '+m['verification']+'.',
        'Release cave: '+size(m['bytes']['release'])+' (includes alignment).','',
        '## Routines','']
    routines=['- `%s` — %s (%s)'%(name(r['id']),prose(r['clause']),loc(row(r['id']))) for r in m['routines']]
    lines+=routines
    used=sum(map(len,routines))
    remaining=[]
    for key in m['helpers']:
        r=row(key); text='- `%s` — %s (%s)'%(r['title'],prose(r['owner_text'].split('. ')[0].split(';')[0].rstrip('.')),loc(r))
        if used+len(text)>_routine_budget: remaining.append(key); continue
        lines.append(text); used+=len(text)
    if remaining: lines+=['- %d more supporting routines; request `--card %s --routine NAME` for a contract.'%(len(remaining),module)]
    lines+=['','## Hooks','', '| Stock site / function | Our entry | Stock work at this boundary |','|---|---|---|']
    hooks=['| %s / %s %s | `%s` | %s |'%(h['hook_address'],h['stock_function'] or '?',h['stock_name'],h['entry'],prose(compact(h['description']))) for h in m['stock_paths']]
    if not hooks: hooks=['| none in patch table | — | — |']
    sections=[]
    sections.append((hooks, 1300, ref('docs/codemap/hooks.tsv','All hook facts, saves, paths and callbacks')))
    calls=[]
    for label,end,other in [('Calls','source','target'),('Called by','target','source')]:
        counts=Counter(records[e[other]]['module'] for e in views['edges'] if e['kind']=='call' and records[e[end]].get('module')==module and records[e[other]].get('module')!=module)
        calls.append(label+': '+(', '.join('%s (%d)'%(k,n) for k,n in sorted(counts.items())) or 'no observed cross-module calls')+'.')
    sections.append((['','## Neighbours','']+calls,600,''))
    buffers=[r for r in views['memory'] if r['id'] in m['buffers']]
    state_rows=['- `%s`: %s; %s (%s)'%(r['name'],size(r['bytes']),r['lifetime'],loc(r)) for r in m['state_buffers']]
    buffer_rows=state_rows+['- `%s`: %s; %s%s'%(r['name'],size(r['bytes']) if r['bytes'] is not None else 'size unknown',r['lifetime'],'; excluded from totals' if r.get('excluded') else '') for r in sorted(buffers,key=lambda r:(r['bytes'] is None,-(r['bytes'] or 0),r['name']))]
    sections.append((['','## Buffers and lifetime','']+(buffer_rows or ['No indexed buffers.']),950,ref('docs/codemap/RESOURCES.md','Full resource inventory')))
    knobs=['- `%s=%s` (%s)'%(k['name'],compact(k['value']),loc(k)) for k in m['knobs']]
    sections.append((['','## Knobs (source defaults)','']+(knobs or ['No explicit knobs derived.']),650,ref('docs/modules/'+module+'.md','Module controls and context')))
    sections.append((['','## Rules and check status','']+['- '+prose(compact(r)) for r in m['rules']],850,ref('docs/modules/'+module+'.md','All module rules')))
    sections.append((['','## Mechanical flags','']+(['- '+prose(f['text']) for f in m['flags']] or ['None at the recorded thresholds.']),450,''))
    pipeline=[]
    for fig in m['figures'].get('figures',[]):
        if fig['kind']!='pipeline': continue
        pipeline += ['  '+compact(n['label']) for n in fig['nodes']]
    sections.append((['','## Technique','', '```text']+(pipeline or ['  Shared helpers; no independent pipeline.'])+['```'],850,ref('docs/codemap/figures/'+module+'.json','Full technique figure')))
    for rows,budget,overflow in sections:
        selected=[]; used=0
        for line in rows:
            if used+len(line)+1>budget and overflow:
                selected.append('More: '+overflow+'.'); break
            selected.append(line); used+=len(line)+1
        # Keep fences balanced if a long technique needs its evidence link.
        if selected.count('```text') and selected[-1]!='```': selected.insert(-1,'```')
        lines+=selected
    lines+=['','Facts are conservative static candidates; unknown means unresolved.']
    if routine:
        matches=[r for r in records.values() if r['kind']=='function' and r.get('module')==module and r['title']==routine]
        if not matches: raise ValueError('routine not found in '+module+': '+routine)
        for r in matches:
            lines+=['','## Contract: '+routine+' ('+loc(r)+')','',prose(r['agent_text']),
                '- Guard: `'+r['guard']+'`', '- Callers: '+(', '.join(name(k)+' ('+loc(row(k))+')' for k in r['callers']) or 'none observed'),
                '- Callees: '+(', '.join(name(k)+' ('+(loc(row(k)) if row(k).get('file') else 'stock ledger')+')' for k in r['callees']) or 'none observed')]
    result='\n'.join(lines)+'\n'
    if not routine and len(result)>=6000 and _routine_budget>0:
        return markdown_card(data,module,_routine_budget=max(0,_routine_budget-(len(result)-5900)))
    return result


def write_cards(root, data):
    directory=root/'docs/codemap/cards';directory.mkdir(exist_ok=True)
    for module in data['shape']['modules']:
        (directory/(module+'.md')).write_text(markdown_card(data,module),encoding='utf-8')
