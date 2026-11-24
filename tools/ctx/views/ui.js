// Deterministic layouts and hash state; browser built-ins only, no simulation.
const V=D.views, NS='http://www.w3.org/2000/svg';
let state;
function readState(){
 const hash=location.hash.slice(1);let id;
 if(!hash)return {view:'shape',build:'release'};
 if(!hash.includes('=')){try{id=decodeURIComponent(hash)}catch(e){id='invalid'}return {view:id==='overview'?'overview':'record',id,build:'all'}}
 const params=Object.fromEntries(new URLSearchParams(hash));return {view:'calls',build:['memory','shape'].includes(params.view)?'release':'all',...params};
}
function hrefFor(change={}){
 const next={...state,...change};delete next.mode;
 if(next.id==='overview'){next.view='overview';delete next.id}
 if(next.view!=='search')delete next.search;
 const p=new URLSearchParams();for(const key of Object.keys(next).sort())if(next[key]!==''&&next[key]!==undefined)p.set(key,next[key]);
 return '#'+p.toString();
}
function routeLink(change,label){const a=E('a',label,'route');a.href=hrefFor(change);return a}
function active(badges){return state.build==='all'||(badges||[]).some(b=>state.build==='dev'?b.startsWith('dev:'):b===state.build)}
function allowed(id){return !R[id].badges||active(R[id].badges)}
function moduleOf(id){return id==='stock-game'||R[id]?.kind==='stock'?'stock-game':'module:'+R[id].module}
function title(id){return R[id]?.title||id}
function sorted(ids){return [...new Set(ids)].sort((a,b)=>title(a).localeCompare(title(b),'en')||a.localeCompare(b,'en'))}
function openSet(){return new Set((state.open||'').split('|').filter(Boolean))}
function disclosure(key,label,fill,parent=M){
 const opened=openSet(),wrap=E('div',undefined,'group'),a=routeLink({open:opened.has(key)?[...opened].filter(k=>k!==key).join('|'):[...opened,key].sort().join('|')},(opened.has(key)?'▾ ':'▸ ')+label);
 a.setAttribute('aria-expanded',String(opened.has(key)));wrap.append(a);parent.append(wrap);if(opened.has(key))fill(wrap);return wrap;
}
function controls(){
 const bar=E('div',undefined,'filters'),label=E('label','Build '),select=E('select');select.setAttribute('aria-label','Build type');
 for(const [value,text] of [['all','All builds'],['release','Release'],['playtest','Playtest'],['dev','Dev']]){const option=E('option',text);option.value=value;option.selected=state.build===value;select.append(option)}
 select.onchange=()=>{location.hash=hrefFor({build:select.value}).slice(1)};label.append(select);bar.append(label);
 if(state.view==='calls')for(const [key,text] of [['leaf','Hide leaf helpers'],['cross','Only cross-module edges']]){
  const l=E('label'),input=E('input');input.type='checkbox';input.checked=state[key]==='1';input.onchange=()=>{location.hash=hrefFor({[key]:input.checked?'1':'0'}).slice(1)};l.append(input,text);bar.append(l);
 }
 M.append(bar);
}
const leafCache=new Map();
function leafHelper(id){
 if(R[id]?.kind!=='function')return false;
 const key=state.build+'|'+id;if(leafCache.has(key))return leafCache.get(key);
 const leaf=!V.unknown.some(e=>e.symbol===id&&active(e.badges))&&!V.edges.some(e=>active(e.badges)&&(e.source===id||e.target===id&&(e.kind==='hook'||moduleOf(e.source)!==moduleOf(id))));
 leafCache.set(key,leaf);return leaf;
}
function filteredEdges(){
 return V.edges.filter(e=>active(e.badges)&&allowed(e.source)&&allowed(e.target)&&
  (state.cross!=='1'||moduleOf(e.source)!==moduleOf(e.target))&&
  (state.leaf!=='1'||!leafHelper(e.target)));
}
function svgEl(tag,attrs={},text){const e=document.createElementNS(NS,tag);for(const [key,val] of Object.entries(attrs))e.setAttribute(key,String(val));if(text!==undefined){byteText(e,text);if(e.getAttribute('title')){if(tag==='title')e.textContent+=' (exact: '+e.getAttribute('title')+')';else{const t=document.createElementNS(NS,'title');t.textContent=e.getAttribute('title');e.append(t)}}}return e}
function box(svg,id,x,y,w=184,h=56,change){
 const a=svgEl('a',{href:hrefFor(change||{view:'calls',focus:id,open:'',id:''}),'aria-label':title(id)+' · expand',tabindex:0});
 a.append(svgEl('rect',{x,y,width:w,height:h,rx:7}));
 const words=title(id),short=words.length>25?words.slice(0,23)+'…':words;
 a.append(svgEl('text',{x:x+12,y:y+25},short),svgEl('title',{},words));
 const subtitle=R[id]?.kind==='module'?'expand files / routines':R[id]?.kind==='stock'?'retail binary':'one hop · expand';
 a.append(svgEl('text',{x:x+12,y:y+43,'font-size':10},subtitle));svg.append(a);return a;
}
function graph(nodes,edges,positions,width,height,parent=M){
 const scroll=E('div',undefined,'graph-scroll');scroll.tabIndex=0;scroll.setAttribute('aria-label','Scrollable graph; use node links to expand');
 const svg=svgEl('svg',{viewBox:`0 0 ${width} ${height}`,style:`min-width:${width}px`,class:'graph',role:'img','aria-label':'Call graph, left to right. Dashed teal enters from stock; amber leaves to stock.'});
 const defs=svgEl('defs'),marker=svgEl('marker',{id:'arrow-'+document.querySelectorAll('svg.graph').length,viewBox:'0 0 10 10',refX:9,refY:5,markerWidth:6,markerHeight:6,orient:'auto-start-reverse'});
 marker.append(svgEl('path',{d:'M 0 0 L 10 5 L 0 10 z',fill:'var(--dim)'}));defs.append(marker);svg.append(defs);
 const paths=[];
 for(const [i,e] of edges.entries()){
  const a=positions[e.source],b=positions[e.target];if(!a||!b)continue;
  const forward=b[0]>a[0],x1=a[0]+(forward?184:0),x2=b[0]+(forward?0:184),y1=a[1]+28,y2=b[1]+28;
  const corridor=forward?Math.max(35,(x2-x1)*.45):45+(i%7)*8;
  const d=e.source===e.target?`M ${a[0]+140} ${a[1]} C ${a[0]+210} ${a[1]-32},${a[0]+210} ${a[1]+80},${a[0]+180} ${a[1]+45}`:
    `M ${x1} ${y1} C ${x1+(forward?corridor:-corridor)} ${y1},${x2-(forward?corridor:-corridor)} ${y2},${x2} ${y2}`;
  const path=svgEl('path',{d,class:'edge '+(e.kind==='hook'?'hook':e.kind==='stock-out'?'stock-out':''),'stroke-width':Math.min(7,1+Math.log2(e.count||1)),'marker-end':`url(#${marker.id})`,tabindex:0});
  path.append(svgEl('title',{},`${title(e.source)} → ${title(e.target)}: ${e.count||1} distinct ${e.kind==='hook'?'hook sites':'routine edges'}`));
  paths.push([path,e]);svg.append(path);
 }
 for(const id of nodes){const p=positions[id];if(!p)continue;const a=box(svg,id,...p);function highlight(){for(const [path,e] of paths){path.classList.toggle('lit',e.source===id||e.target===id);path.classList.toggle('muted',e.source!==id&&e.target!==id)}}a.onmouseenter=highlight;a.onfocus=highlight;a.onmouseleave=()=>paths.forEach(([p])=>p.classList.remove('lit','muted'));a.onblur=a.onmouseleave}
 scroll.append(svg);parent.append(scroll);return svg;
}
function aggregated(edges){
 const groups=new Map();for(const e of edges){const source=moduleOf(e.source),target=moduleOf(e.target),key=source+'|'+target+'|'+e.kind;
  if(!groups.has(key))groups.set(key,{source,target,kind:e.kind,count:0});groups.get(key).count++}
 return [...groups.values()].sort((a,b)=>(a.source+a.target+a.kind).localeCompare(b.source+b.target+b.kind,'en'));
}
function edgeText(edges,parent){
 for(const e of edges){const p=E('p',undefined,'small');p.append(routeLink({view:'calls',focus:e.source,open:''},title(e.source)),` ${e.kind==='hook'?'⇢ hook':'→'} `,routeLink({view:'calls',focus:e.target,open:''},title(e.target)),` · ${e.count} distinct ${e.kind==='hook'?'sites':'edges'}`);parent.append(p)}
}
function callView(){
 if(state.focus&&R[state.focus]){M.append(E('h2','Call graph · one hop'));controls();focusedGraph(state.focus,filteredEdges());return}
 architecturalCalls();
}

function focusedGraph(id,edges,parent=M,local=false){
 const isModule=R[id].kind==='module'||id==='stock-game',members=isModule?new Set(Object.keys(R).filter(k=>moduleOf(k)===id)):new Set([id]);
 if(!local)parent.append(routeLink({view:'calls',focus:'',open:'',id:''},'← All modules'),link(id,'Code wiki: '+title(id)));
 const incoming=edges.filter(e=>members.has(e.target)&&!members.has(e.source)),outgoing=edges.filter(e=>members.has(e.source)&&!members.has(e.target));
 const left=sorted(incoming.map(e=>moduleOf(e.source))),right=sorted(outgoing.map(e=>moduleOf(e.target)));
 const unknown=V.unknown.filter(r=>members.has(r.symbol)&&active(r.badges));
 // A module can be on both sides. SVG duplicates get their own drawing identity,
 // while all links still address the same real record.
 const scroll=E('div',undefined,'graph-scroll'),svg=svgEl('svg',{viewBox:`0 0 840 ${Math.max(left.length,right.length,unknown.length?3:1)*70+35}`,style:'min-width:840px',class:'graph',role:'img','aria-label':'One-hop callers on left, focus in middle, callees on right'});
 box(svg,id,325,25,184,56,isModule?{view:'record',id}:{view:'record',id});
 const side=(ids,x,isLeft)=>ids.forEach((module,i)=>{const y=20+i*70;svg.append(svgEl('path',{d:isLeft?`M 208 ${y+28} L 325 53`:`M 509 53 L 626 ${y+28}`,class:'edge lit'}));box(svg,module,x,y);});
 side(left,24,true);side(right,626,false);
 if(unknown.length){
  svg.append(svgEl('path',{d:'M 417 81 L 417 118',class:'edge lit unknown'}));
  const stub=svgEl('a',{href:hrefFor({view:'calls',focus:id,id:'',open:'unknown:'+id}),tabindex:0,'aria-label':'Expand indirect / unknown call sites'});
  stub.append(svgEl('rect',{x:315,y:118,width:204,height:42,rx:6,'stroke-dasharray':'4 4'}),svgEl('text',{x:325,y:144},'indirect / unknown · '+unknown.length));svg.append(stub);
 }
 scroll.append(svg);parent.append(scroll);
 const columns=E('div',undefined,'columns'),a=E('section'),b=E('section'),c=E('section');
 a.append(E('h3','← Callers'));b.append(E('h3',title(id)));c.append(E('h3','Callees →'));columns.append(a,b,c);parent.append(columns);
 const neighbors=(container,list,direction)=>{
  for(const module of sorted(list.map(e=>moduleOf(direction==='in'?e.source:e.target)))){
   const subset=list.filter(e=>moduleOf(direction==='in'?e.source:e.target)===module),routines=sorted(subset.map(e=>direction==='in'?e.source:e.target));
   disclosure('neighbors:'+id+':'+direction+':'+module,title(module)+` · ${routines.length} routines / ${subset.length} edges`,d=>{
    for(const routine of routines){d.append(link(routine),E('span',' '));d.append(routeLink({view:'calls',focus:routine,open:'',id:''},'expand one hop →'));}
   },container);
  }
  if(!list.length)container.append(E('p','No statically observed edges in this filter.','dim'));
 };
 neighbors(a,incoming,'in');neighbors(c,outgoing,'out');
 if(isModule){const funcs=sorted([...members].filter(k=>R[k].kind==='function'&&allowed(k)&&(state.leaf!=='1'||!leafHelper(k)))),files=sorted(funcs.map(k=>R[k].parent));
  for(const file of files)disclosure('file:'+file,title(file).split('/').pop()+' · '+funcs.filter(k=>R[k].parent===file).length+' routines',d=>{
   for(const routine of funcs.filter(k=>R[k].parent===file)){d.append(link(routine));d.append(routeLink({view:'calls',focus:routine,id:'',open:''},'expand →'));d.append(E('br'))}
  },b);
  if(id==='stock-game')for(const routine of sorted([...members].filter(k=>k!=='stock-game')))b.append(link(routine),E('br'));
 }else{b.append(desc(R[id]),link(id,'Overview, contract and source →'),routeLink({view:'flow',chart:'routine',focus:id,open:''},'Decisions and memory →'))}
 if(unknown.length)disclosure('unknown:'+id,'⇢ indirect / unknown ('+unknown.length+')',d=>{for(const row of unknown)d.append(E('p',row.text+' · '+row.file+':'+row.line,'unknown-note'))},b);
}
function localGraph(r){
 M.append(E('h3','Local call graph · one hop'));
 focusedGraph(r.id,filteredEdges(),M,true);
 const ops=V.operations.filter(o=>o.symbol===r.id&&active(o.badges));if(ops.length)memoryMarks(ops,M);
}
function memoryMarks(ops,parent){
 if(!ops.length)return;
 disclosure('touches:'+ops[0].symbol,'◆ Memory touches ('+ops.length+')',d=>{
  for(const op of ops){const p=E('div',undefined,'mem');p.append(E('span',op.action+' · '+op.file+':'+op.line));p.append(E('br'));
   p.append(E('span',op.evidence+' · ','dim'));for(const id of op.buffers)p.append(link(id));if(!op.buffers.length)p.append(E('span','buffer identity not derived','dim'));d.append(p)}
 },parent);
}
function charts(){return V.charts}
function flowScope(phases){const roots=sorted(phases.flatMap(p=>p.entries.map(e=>e.id)));return sorted(roots.flatMap(id=>[id,...V.edges.filter(e=>e.source===id&&e.kind==='call').map(e=>e.target)]))}
function flowView(){drawnFlow()}

function routineFlow(id,parent,callee){
 const r=R[id],wrap=E('article',undefined,'group');wrap.append(link(id,r.title+' → source / contract'));
 const hooks=V.edges.filter(e=>e.kind==='hook'&&e.target===id&&active(e.badges));
 if(hooks.length)for(const h of hooks)wrap.append(E('span',`${h.site} → ${r.title} · ${h.file}:${h.line}`,'chartmark'));
 else wrap.append(E('span','No direct patch-table hook; reached by caller / callback.','count'));
 const ops=V.operations.filter(o=>o.symbol===id&&active(o.badges));memoryMarks(ops,wrap);
 const rows=(V.branches[id]||[]).filter(b=>active(b.badges));
 disclosure('branches:'+id,rows.length+' decisions',d=>{
  if(!rows.length)d.append(E('p','No mechanically visible decision in this routine.','dim'));
  for(const row of rows){const decision=E('div',undefined,'decision');decision.append(E('strong','◇ '+row.condition),E('p',row.file+':'+row.line,'count'));
   const arrow=svgEl('svg',{viewBox:'0 0 360 44',width:'100%',height:44,'aria-label':'Decision splits into taken and otherwise paths',role:'img'});
   arrow.append(svgEl('path',{d:'M 180 0 L 180 14 L 70 14 L 70 40 M 180 14 L 290 14 L 290 40',fill:'none',stroke:'var(--accent)'}));decision.append(arrow);
   const arms=E('div',undefined,'arms');for(const [key,label] of [['taken',row.kind==='build'?'Enabled build arm':'Taken / true · may call'],['otherwise',row.kind==='build'?'Other builds · skip':'Fall-through / false · may call']]){
    const arm=E('div',undefined,'arm');arm.append(E('strong',label));const targets=row[key].filter(allowed);
    if(!row.derived)arm.append(E('p','branch condition not derived; inspect source','unknown-note'));
    else if(!targets.length)arm.append(E('p','No mapped direct routine on this arm; may skip, return, or update state.','dim small'));
    for(const target of targets){arm.append(E('br'),link(target));arm.append(routeLink({view:'flow',chart:'routine',focus:target,open:'lane:routine:'+moduleOf(target)+'|branches:'+target,id:''},'expand →'))}arms.append(arm);
   }decision.append(arms);d.append(decision);
  }
 },wrap);
 if(!callee){
  const children=sorted(V.edges.filter(e=>e.source===id&&e.kind==='call'&&active(e.badges)).map(e=>e.target));
  if(children.length)disclosure('direct:'+id,'Direct callees ('+children.length+')',d=>{
   for(const module of sorted(children.map(moduleOf)))disclosure('flowgroup:'+id+':'+module,title(module),group=>{
    for(const target of children.filter(k=>moduleOf(k)===module))routineFlow(target,group,true);
   },d);
  },wrap);
 }else wrap.append(routeLink({view:'flow',chart:'routine',focus:id,open:'lane:routine:'+moduleOf(id),id:''},'Expand next level →'));
 parent.append(wrap);
}
function memoryView(){
 M.append(E('h2','Memory · buffers and allocation sites'));controls();
 const rows=V.memory.filter(r=>active(r.badges)&&(!state.life||r.lifetime===state.life)),sort=state.sort||'module',reverse=state.dir==='desc'?-1:1;
 rows.sort((a,b)=>reverse*(sort==='size'?((a.bytes===null?Number.MAX_SAFE_INTEGER:a.bytes)-(b.bytes===null?Number.MAX_SAFE_INTEGER:b.bytes)):a.module.localeCompare(b.module,'en'))||a.name.localeCompare(b.name,'en')||a.id.localeCompare(b.id,'en'));
 memoryPictures(rows);
 compactDetails(M,'Accounting / inference notes',p=>p.append(E('p','Static rows are indexed declarations, a subset of cave data. Allocation requests can alias/reallocate and are not peak occupancy. Pool slices and helper results are excluded from totals; unknown expressions stay unknown. Lifetimes with a source refinement have explicit anchors; other reachability labels remain cadence hints.')));
 M.append(E('p','Expand a module below. Size sorting orders modules by their known row sum, then orders rows within each module. Module headers also show release totals.','small'));
 const scroll=E('div',undefined,'table-scroll'),table=E('table'),head=E('thead'),tr=E('tr');
 for(const label of ['Name','Owner module','Size','Lifetime','Allocated / declared','Freed','Readers / writers','Build types']){const th=E('th');
  if(label==='Owner module'||label==='Size'){const key=label==='Size'?'size':'module';th.append(routeLink({sort:key,dir:state.sort===key&&state.dir!=='desc'?'desc':'asc'},label+' ↕'))}else th.textContent=label;tr.append(th)}head.append(tr);table.append(head);
 const body=E('tbody'),modules=[...new Set(rows.map(r=>r.module))],opened=openSet();
 modules.sort((a,b)=>reverse*(sort==='size'?(rows.filter(r=>r.module===a).reduce((n,r)=>n+(r.bytes||0),0)-rows.filter(r=>r.module===b).reduce((n,r)=>n+(r.bytes||0),0)):a.localeCompare(b,'en'))||a.localeCompare(b,'en'));
 for(const module of modules){
  const key='memory:'+module,subset=rows.filter(r=>r.module===module),header=E('tr'),cell=E('th');cell.setAttribute('colspan','8');
  const toggle=routeLink({open:opened.has(key)?[...opened].filter(k=>k!==key).join('|'):[...opened,key].sort().join('|')},(opened.has(key)?'▾ ':'▸ ')+module+' · '+subset.length+' rows');toggle.setAttribute('aria-expanded',String(opened.has(key)));cell.append(toggle);
  const release=V.totals.module[module];if(release)cell.append(E('span',`Release: ${release.bytes.toLocaleString('en')} B known · ${release.unknown} unknown`,'count'));header.append(cell);body.append(header);
  if(!opened.has(key))continue;
  for(const row of subset.slice(0,state.allrows==='1'?subset.length:12)){const tr=E('tr'),name=E('td');name.append(link(row.id,row.name),E('p',row.accounting,'count'));tr.append(name);
  const mod=E('td');mod.append(link('module:'+row.module,row.module));tr.append(mod);
  tr.append(E('td',(row.bytes===null?'unknown · expression not evaluated':row.bytes.toLocaleString('en')+' B')+'\n'+row.size),E('td',row.lifetime+' · '+row.lifetime_evidence));
  for(const key of ['allocated','freed']){const cell=E('td');if(!row[key].length)cell.append(E('span',key==='allocated'?'declaration / documented: '+row.file+':'+row.line:'unknown / no indexed free'));
   for(const site of row[key]){cell.append(link(site.symbol,site.file+':'+site.line));cell.append(E('br'))}tr.append(cell)}
  tr.append(E('td',`${row.readers} / ${row.writers}`),E('td',row.badges.join(', ')||'compiled out / no active build'));body.append(tr);
 }if(subset.length>12&&state.allrows!=='1'){const tr=E('tr'),td=E('td');td.setAttribute('colspan','8');td.append(routeLink({allrows:'1'},'show all '+subset.length+' '+module+' rows'));tr.append(td);body.append(tr)}
 }table.append(body);scroll.append(table);M.append(scroll);
}
