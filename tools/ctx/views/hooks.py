"""Retail boundary facts only. Never open or copy decompiled/disassembled code."""
import ast
import bisect
from collections import Counter, defaultdict, deque
import csv
import io
import json
import re

FIELDS = ['hook_address','patch_kind','stock_function','stock_name','description','stock_path',
          'phase','entry','preserves','callbacks','trust','module','source']


def read_hooks(root):
    path=root/'docs/codemap/hooks.tsv'
    if not path.exists(): return []
    with path.open(encoding='utf-8', newline='') as stream:
        reader=csv.DictReader(stream,delimiter='\t')
        if reader.fieldnames!=FIELDS: raise ValueError('invalid hooks.tsv header')
        return list(reader)


def table(rows):
    stream=io.StringIO()
    writer=csv.DictWriter(stream,FIELDS,delimiter='\t',lineterminator='\n')
    writer.writeheader(); writer.writerows(rows)
    return stream.getvalue()


def clause(text):
    return re.split(r'\\n|[;\n]|\. ',text)[0].strip() or 'description not established'


def derive(index, data, use_export=False):
    """Refresh tree facts; export-derived containment/paths survive offline runs.

    Only functions.tsv entry/size and call xrefs are read, never decomp/. Roots
    are named frame/window drivers in the ledger; paths contain at most 4 nodes.
    Callbacks are conservative reachable direct calls, not an execution trace.
    """
    from fragcheck import Sizes
    sizes=Sizes(index); root=index['root']; records=data['records']; views=data['views']
    old={(r['hook_address'],r['entry']):r for r in read_hooks(root)}
    with (root/'re/names.tsv').open(encoding='utf-8') as stream:
        ledger={int(r['addr'],16):r for r in csv.DictReader(stream,delimiter='\t')}
    def label(addr): return '0x%08X %s'%(addr,ledger.get(addr,{}).get('name','unnamed'))
    export=root/'re/export'; functions=[]; callers=defaultdict(set)
    if use_export and (export/'functions.tsv').is_file():
        with (export/'functions.tsv').open(encoding='utf-8') as stream:
            for r in csv.DictReader(stream,delimiter='\t'):
                functions.append((int(r['entry'],16),int(r['size'],0)))
        functions.sort()
        with (export/'xrefs.tsv').open(encoding='utf-8') as stream:
            for r in csv.DictReader(stream,delimiter='\t'):
                if r['type']=='call' and re.fullmatch(r'0x[0-9a-fA-F]+',r['from_func']) and re.fullmatch(r'0x[0-9a-fA-F]+',r['to_func']):
                    callers[int(r['to_func'],16)].add(int(r['from_func'],16))
    addresses=[a for a,_ in functions]
    roots={a for a,r in ledger.items() if r['name'] in ('q_main_loop','render_frame_windows','q_render_frame_windows',
        'q_render_frame_nogame','render_player_window','render_window')}
    def path_to(target):
        queue=deque([[target]]); seen={target}
        while queue:
            path=queue.popleft()
            if path[-1] in roots: return ' -> '.join(label(a) for a in reversed(path))
            if len(path)>=4: continue
            for parent in sorted(callers[path[-1]]):
                if parent not in seen:
                    seen.add(parent); queue.append(path+[parent])
        return ''
    adjacency=defaultdict(set); callbacks=defaultdict(set)
    for e in views['edges']:
        if e['kind']=='call': adjacency[e['source']].add(e['target'])
        elif e['kind']=='stock-out': callbacks[e['source']].add(e['target'])
    def reachable(start):
        found=set(); todo=[start]
        while todo:
            key=todo.pop()
            if key in found: continue
            found.add(key); todo.extend(adjacency[key]-found)
        return found
    phase_reach={p['id']:set().union(*(reachable(e['id']) for e in p['entries'])) for p in data['flow']['phases']}
    import codemap
    from views.shape import owner
    modules=json.loads((root/'docs/modules/modules.json').read_text())
    items=codemap.description_inventory(index)
    by_name=defaultdict(list)
    for key,item in items.items():
        if item['kind']=='function': by_name[item['raw']['name']].append(key)
    macros={}
    for f,v in index['files'].items():
        for macro in re.finditer(r'(?ms)^%macro\s+(\w+)\s+\d+[^\n]*\n(.*?)^%endmacro',v['text']):
            macros[macro[1]]=macro[2]
    file='src/asm/11_patch_table.asm'; rows=[]
    for line,raw in enumerate(index['files'][file]['text'].splitlines(),1):
        text=raw.split(';')[0].strip()
        m=re.match(r'PATCH_D32\s+(.+?),\s*(.+?),\s*(\w+)\s*(.*)$',text)
        if not m: continue
        site,original,entry,tail=m.groups()
        # Numeric replacements are ordinary data patches, not boundary hooks.
        if not re.fullmatch(r'[A-Za-z_]\w*',entry): continue
        address=sizes.value(site,file)
        if address is None: raise ValueError('unresolved hook address: '+site)
        relative=re.search(r'-\s*\((.+?)\s*\+\s*5\)',tail)
        instruction=sizes.value(relative[1],file) if relative else address
        kind='call' if relative else 'data'
        # A preceding opcode patch explicitly changes a CALL to a JMP.
        for prior in index['files'][file]['text'].splitlines()[max(0,line-4):line-1]:
            op=re.match(r'\s*PATCH\s+([^,]+),\s*\{[^}]+\},\s*\{0x(E8|E9)\}',prior,re.I)
            if op and sizes.value(op[1],file)==instruction: kind='jmp' if op[2].upper()=='E9' else 'call'
        source='%s:%d'%(file,line); previous=old.get(('0x%08X'%instruction,entry),{})
        containing=previous.get('stock_function',''); path=previous.get('stock_path','')
        if functions:
            pos=bisect.bisect_right(addresses,instruction)-1
            containing=''
            if pos>=0 and instruction<functions[pos][0]+functions[pos][1]: containing='0x%08X'%functions[pos][0]
            path=path_to(int(containing,16)) if containing and kind!='data' else ''
        info=ledger.get(int(containing,16),{}) if containing else {}
        keys=by_name[entry] or by_name[entry.removeprefix('OCC_')]
        definition_files=[] if keys else [f for f,v in index['files'].items() if f.startswith('src/') and f!=file and re.search(r'(?m)^\s*(?:'+re.escape(entry)+r'\s*[:;]|[A-Z][A-Z_0-9]*\s+'+re.escape(entry)+r'\s*,|[A-Z][A-Z_0-9]*\(\s*'+re.escape(entry.removeprefix('OCC_'))+r'\s*,)',v['text'])]
        module=records[keys[0]]['module'] if keys else next((owner(f,modules) for f in definition_files if owner(f,modules)),next((r['module'] for r in views['memory'] if r['name']==entry),'build'))
        phases=sorted(p for p,reach in phase_reach.items() if any(k in reach for k in keys))
        saved=set(); stack=[]; outgoing=set(); extra_bodies=[]; extra_callbacks=set()
        if not keys:
            for f,v in index['files'].items():
                if not f.startswith('src/') or f==file: continue
                for call in re.finditer(r'(?m)^\s*(\w+)\s+('+re.escape(entry)+r'\s*,[^;\n]+)',v['text']):
                    if call[1] not in macros: continue
                    args=[a.strip() for a in call[2].split(',')]
                    expanded=re.sub(r'%(\d+)',lambda m:args[int(m[1])-1] if int(m[1])<=len(args) else m[0],macros[call[1]])
                    extra_bodies.append(expanded)
                    for target in re.findall(r'\bcall\s+(0x[0-9a-fA-F]+)',expanded):extra_callbacks.add(int(target,16))
        if not keys:
            for f in definition_files:
                text=index['files'][f]['text']
                sites=list(re.finditer(r'FA_SITE\(\s*'+re.escape(entry.removeprefix('OCC_'))+r'\s*,[^,]+,\s*(0x[0-9a-fA-F]+)\s*\)',text))
                if not sites: continue
                extra_callbacks.update(int(m[1],16) for m in sites)
                # Decode our own inline-assembly string literals only.
                asm=''.join(ast.literal_eval(m[0]) for m in re.finditer(r'"(?:\\.|[^"\\])*"',text))
                if 'pushfl' in asm and 'popfl' in asm: saved.add('EFLAGS (inline thunk)')
                for reg,spill in re.findall(r'\bmovl\s+%(e[abcd]x|e[sd]i|ebp),\s*(\w+(?:\+\d+)?)',asm):
                    if re.search(r'\bmovl\s+'+re.escape(spill)+r',\s*%'+reg+r'\b',asm): saved.add(reg.upper()+' (inline thunk spill)')
        for body in extra_bodies:
            if 'pushad' in body and 'popad' in body:saved.add('integer registers (pushad/popad)')
            if 'pushfd' in body and 'popfd' in body:saved.add('EFLAGS')
            for reg in re.findall(r'\bmov\s+\[[^\]]+\],\s*(e[abcd]x|e[sd]i|ebp)\b',body):
                if re.search(r'\bmov\s+'+reg+r',\s*\[',body):saved.add(reg.upper()+' (macro spill)')
            if 'pop     dword' in body:stack.append('return address parked by macro')
        for key in keys:
            body=items[key]['raw']['body']; scope=reachable(key)
            # Include explicit assembly save helpers, e.g. shd_ccall's XMM frame.
            helper_bodies=[items[k]['raw']['body'] for k in scope if k in items and records[k].get('file')==records[key].get('file')]
            save_body='\n'.join(helper_bodies)
            if re.search(r'\bpushad\b',body) and re.search(r'\bpopad\b',body): saved.add('integer registers (pushad/popad)')
            if re.search(r'\bpushfd\b',body) and re.search(r'\bpopfd\b',body): saved.add('EFLAGS')
            for reg in re.findall(r'(?m)^\s*push\s+(e[abcd]x|e[sd]i|ebp)\b',body):
                if re.search(r'\bpop\s+'+reg+r'\b',body): saved.add(reg.upper())
            for reg in sorted(set(re.findall(r'\b(?:movups|movaps|movdqu)\s+\[esp[^\]]*\],\s*(xmm\d)',save_body))):
                saved.add(reg.upper()+' (save helper)')
            if re.search(r'\b(?:fxsave|fnsave)\b',body): saved.add('FP/SSE state')
            cleanup=sorted(set(re.findall(r'\bret\s+(\d+)\b',body)))
            if cleanup: stack.append('return discards '+','.join(cleanup)+' B')
            for k in scope:
                outgoing.update(callbacks[k])
        callback_text='; '.join(label(a) for a in sorted({int(k.split(':')[1],16) for k in outgoing}|extra_callbacks))
        rows.append(dict(zip(FIELDS,[('0x%08X'%instruction),kind,containing,info.get('name','unnamed'),clause(info.get('comment','')),
            path,', '.join(phases) or 'not established',entry,'; '.join(sorted(saved)+stack) or ('data pointer' if kind=='data' else 'no explicit saves found; inspect entry'),
            callback_text,info.get('trust','unknown'),module,source])))
    return sorted(rows,key=lambda r:(int(r['hook_address'],16),r['entry'],r['source']))


def summary(rows):
    named=sum(r['stock_name']!='unnamed' for r in rows); paths=sum(bool(r['stock_path']) for r in rows)
    todo=Counter(r['stock_function'] or 'containment unknown' for r in rows if r['stock_name']=='unnamed')
    return '\n'.join(['Hooks: %d; containing function named %d / unnamed %d; path found %d / not found %d.'%(len(rows),named,len(rows)-named,paths,len(rows)-paths),
        'Unnamed containing functions (hooks descending):']+['- %s: %d'%(a,n) for a,n in sorted(todo.items(),key=lambda x:(-x[1],x[0]))])
