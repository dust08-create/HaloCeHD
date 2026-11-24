// Module matrix, weighted dependency layers, phase chart and memory pictures.
function matrixView(edges){
 const modules=['stock-game',...V.modules],groups=new Map();for(const edge of edges){const key=moduleOf(edge.source)+'|'+moduleOf(edge.target);if(!groups.has(key))groups.set(key,[]);groups.get(key).push(edge)}
 const cell=31,left=128,top=122,w=left+cell*modules.length+12,h=top+cell*modules.length+10,svg=svgEl('svg',{viewBox:`0 0 ${w} ${h}`,class:'matrix',role:'img','aria-label':'Rows call columns. Cells show distinct routine edges or hook sites.'}),max=Math.max(1,...[...groups.values()].map(a=>a.length));
 modules.forEach((id,i)=>{for(const vertical of [false,true]){const a=svgEl('a',{href:hrefFor({view:'calls',focus:id,pair:'',open:''}),tabindex:0});a.append(svgEl('text',vertical?{transform:`translate(${left+i*cell+19},${top-8}) rotate(-55)`,'font-size':12}:{x:left-8,y:top+i*cell+20,'text-anchor':'end','font-size':12},title(id)));svg.append(a)}
  modules.forEach((to,j)=>{const subset=groups.get(id+'|'+to)||[],a=svgEl('a',{href:hrefFor({view:'calls',pair:id+'|'+to,focus:'',open:''}),tabindex:0,'aria-label':`${title(id)} calls ${title(to)}: ${subset.length} edges`});
   a.append(svgEl('rect',{x:left+j*cell,y:top+i*cell,width:cell-1,height:cell-1,fill:'var(--accent)','fill-opacity':subset.length?.15+.85*Math.log1p(subset.length)/Math.log1p(max):.025}));a.append(svgEl('text',{x:left+j*cell+15,y:top+i*cell+20,'text-anchor':'middle','font-size':12,fill:'var(--ink)'},String(subset.length)));a.append(svgEl('title',{},`${title(id)} → ${title(to)} · ${subset.length} distinct edges`));svg.append(a)})});
 const wrap=E('div',undefined,'matrix-wrap');wrap.append(svg);M.append(wrap);
 if(state.pair){const list=groups.get(state.pair)||[];const [a,b]=state.pair.split('|');M.append(E('h3',`${title(a)} → ${title(b)} · ${list.length} edges`));
  const draw=(rows,p)=>{for(const e of rows){const line=E('div',undefined,'small');line.append(link(e.source),` → `,link(e.target));if(e.file)line.append(sourceLink(e.file,e.line,e.site||'call site'));p.append(line)}};
  draw(list.slice(0,12),M);if(list.length>12)compactDetails(M,'show all '+list.length+' call edges',p=>draw(list.slice(12),p));
 }
 return groups;
}
function layerView(edges){
 const cross=aggregated(edges.filter(e=>e.kind==='call'&&moduleOf(e.source)!==moduleOf(e.target))),weight=new Map(V.modules.map(id=>[id,0]));
 for(const e of cross){weight.set(e.source,(weight.get(e.source)||0)+e.count);weight.set(e.target,(weight.get(e.target)||0)-e.count)}
 const order=[...V.modules].sort((a,b)=>(weight.get(b)-weight.get(a))||a.localeCompare(b,'en')),layer=new Map(order.map((id,i)=>[id,Math.min(3,Math.floor(i*4/order.length))]));
 const ranked=[...cross].sort((a,b)=>b.count-a.count||(a.source+a.target).localeCompare(b.source+b.target,'en')),total=ranked.reduce((n,e)=>n+e.count,0);let sum=0,threshold=Infinity;
 for(const e of ranked){sum+=e.count;threshold=e.count;if(sum>=.8*total)break}
 const chosen=ranked.filter(e=>e.count>=threshold),up=cross.filter(e=>layer.get(e.source)>layer.get(e.target)),positions={};
 for(let l=0;l<4;l++)order.filter(id=>layer.get(id)===l).forEach((id,i)=>positions[id]=[16+l*225,30+i*77]);
 M.append(E('h3','Dependency layers'),E('p',`Weighted (outgoing − incoming) ordering, split into 4 layers. Threshold ≥ ${threshold} distinct edges selects ${chosen.reduce((n,e)=>n+e.count,0)} / ${total} cross-module calls (${(100*chosen.reduce((n,e)=>n+e.count,0)/Math.max(1,total)).toFixed(1)}%). Upward calls are listed separately. Same-layer calls are not assigned an internal order.`,'small'));
 graph(order,chosen.filter(e=>layer.get(e.source)<layer.get(e.target)),positions,920,370);
 compactDetails(M,'Layering violations · '+up.length+' upward module pairs',p=>{edgeText(up.slice(0,12),p);if(up.length>12)compactDetails(p,'show all '+up.length,p2=>edgeText(up.slice(12),p2))});
}
function architecturalCalls(){
 M.append(E('h2','Calls · module matrix'),E('p','Rows call columns; shade and number count distinct routine edges. Stock row = hooks into the mod; stock column = calls back to retail. Select a cell for the edges, or a label for one-hop expansion.','small'));controls();
 const edges=filteredEdges();matrixView(edges);layerView(edges);
}
function phaseBranches(phase){const scope=flowScope([phase]);return scope.flatMap(id=>(V.branches[id]||[]).filter(b=>active(b.badges))).filter(b=>{
 const yes=new Set(b.taken.map(moduleOf)),no=new Set(b.otherwise.map(moduleOf));const changes=[...yes].some(m=>!no.has(m))||[...no].some(m=>!yes.has(m));
 return (b.kind==='build'&&changes)||(/mirror|split|WINP|PLAYERS|MSTYPE|res_|g_seam|g_occ|arena_on|gpass_on|gov_allow/.test(b.condition)&&changes)||changes&&/g_|OCC_|seam_|hyb_|gov_/.test(b.condition);
})}
function drawnFlow(){
 const chart=state.chart||'frame';M.append(E('h2','Frame · passes and conditional interventions'));controls();const nav=E('nav');for(const [key,label] of [['frame','One frame'],['boot','Boot'],['mode','Mode change'],['crash','Crash / hang'],['dev','Dev services']])nav.append(routeLink({view:'flow',chart:key,focus:'',open:''},label));M.append(nav);
 if(chart==='routine'&&R[state.focus]){routineFlow(state.focus,M,false);return}
 const phases=V.charts[chart]||V.charts.frame,col=232,entries=phases.map(p=>p.entries.filter(e=>allowed(e.id))),branches=phases.map(phaseBranches),height=80+Math.max(...entries.map((a,i)=>a.length*53+Math.min(6,branches[i].length)*70))+55;
 const scroll=E('div',undefined,'graph-scroll'),svg=svgEl('svg',{viewBox:`0 0 ${phases.length*col} ${height}`,style:`min-width:${phases.length*col}px`,class:'phase-chart',role:'img','aria-label':'Frame phases left to right; boxes are entries, diamonds select pass/module paths.'});
 phases.forEach((phase,i)=>{const x=i*col+8;svg.append(svgEl('rect',{x,y:6,width:col-16,height:44,rx:6,fill:'var(--chip)',stroke:'var(--line)'}),svgEl('text',{x:x+8,y:32,'font-size':13},phase.title.slice(0,32)));if(i<phases.length-1)svg.append(svgEl('path',{d:`M ${x+col-16} 28 L ${x+col} 28`,stroke:'var(--accent)','stroke-width':2}));
  let y=67;for(const entry of entries[i]){const a=svgEl('a',{href:hrefFor({view:'flow',chart:'routine',focus:entry.id}),tabindex:0});a.append(svgEl('rect',{x:x+10,y,width:col-36,height:43,rx:4,fill:'var(--paper)',stroke:'var(--accent)'}),svgEl('text',{x:x+18,y:y+18,'font-size':12},title(entry.id).slice(0,29)),svgEl('text',{x:x+18,y:y+34,'font-size':10},entry.module+' · '+(entry.conditional?'conditional':'entry')));svg.append(a);y+=53}
  for(const branch of branches[i].slice(0,6)){const a=svgEl('a',{href:hrefFor({view:'flow',chart:'routine',focus:branch.symbol,open:'branches:'+branch.symbol}),tabindex:0});a.append(svgEl('path',{d:`M ${x+col/2-8} ${y} L ${x+col-20} ${y+25} L ${x+col/2-8} ${y+50} L ${x+4} ${y+25} Z`,fill:'var(--chip)',stroke:'var(--accent)'}));const cond=branch.condition;a.append(svgEl('text',{x:x+col/2-8,y:y+22,'text-anchor':'middle','font-size':10},cond.slice(0,31)),svgEl('text',{x:x+col/2-8,y:y+36,'text-anchor':'middle','font-size':9},cond.slice(31,62)),svgEl('title',{},cond+' · '+branch.file+':'+branch.line));svg.append(a);y+=70}
 });scroll.append(svg);M.append(scroll,E('p','Boxes within a phase are entry points, not a serial order. Diamonds select a build, pass or module; click for the actual possible branch arms and source. Mirrors / split screen can repeat windows.','small'));
 for(let i=0;i<phases.length;i++){const phase=phases[i],all=flowScope([phase]).flatMap(id=>(V.branches[id]||[]).filter(b=>active(b.badges)));disclosure('all-phase:'+phase.id,phase.title+' · all '+all.length+' branches ('+branches[i].length+' pass/module gates)',p=>{for(const entry of entries[i])routineFlow(entry.id,p,false)})}
 compactDetails(M,'Analysis notes and source order evidence',p=>{p.append(E('p',D.flow.notes));for(const phase of phases){p.append(E('p',phase.owner_text||phase.title));for(const e of phase.entries)for(const ref of e.evidence||[])evidence(ref,p)}p.append(E('p',`${V.branch_counts.derived} derived / ${V.branch_counts.not_derived} not derived across the full index. Branch reachability is conservative; macro/indirect dispatch can be unresolved.`))});
}
function memoryPictures(rows){
 const groups=[...new Set(['static in the cave','allocated at boot','persistent (lazy)','per mode change','per map','per frame','per operation','unknown',...rows.map(r=>r.lifetime)])],included=rows.filter(r=>!r.excluded&&!r.accounting.startsWith('documented')),max=Math.max(1,...groups.map(l=>included.filter(r=>r.lifetime===l).reduce((n,r)=>n+(r.bytes||0),0)));
 const wrap=E('section',undefined,'memory-picture');M.append(wrap);wrap.append(E('p','Known allocation requests by lifetime · common byte scale; hatched caps count unknown sizes. Pool slices are excluded. These sums are not a physical peak.','small'));
 for(const life of groups){const values=included.filter(r=>r.lifetime===life),known=values.reduce((n,r)=>n+(r.bytes||0),0),unknown=values.filter(r=>r.bytes===null).length,line=E('div',undefined,'memory-bar-row');
  line.append(routeLink({view:'memory',life},`${life} · ${number(known)} B + ${unknown} unknown`));const bar=E('div',undefined,'memory-bar');bar.setAttribute('style',`width:${Math.max(1,known/max*100)}%`);
  for(const module of [...new Set(values.map(r=>r.module))].sort()){const subset=values.filter(r=>r.module===module),n=subset.reduce((sum,r)=>sum+(r.bytes||0),0);if(!n)continue;const a=routeLink({view:'memory',life,open:'memory:'+module},module+' '+number(n)+' B');a.className='segment';a.setAttribute('style',`flex:${n};background:hsl(${V.modules.indexOf('module:'+module)*47%360} 25% 70%)`);a.title=module+' '+n+' bytes';bar.append(a)}
  if(unknown){const cap=routeLink({view:'memory',life},unknown+' ?');cap.className='unknown-cap';bar.append(cap)}line.append(bar);wrap.append(line);
 }
 const largest=[...included].filter(r=>r.bytes!==null).sort((a,b)=>b.bytes-a.bytes||a.id.localeCompare(b.id)).slice(0,12);wrap.append(E('h3','Largest 12 buffers / backing requests'));for(const row of largest){const line=E('div',undefined,'buffer-bar');line.append(link(row.id,`${row.name} · ${number(row.bytes)} B · ${row.lifetime}`));const bar=E('div');bar.setAttribute('style',`width:${Math.max(.2,row.bytes/(largest[0]?.bytes||1)*100)}%;height:6px;background:var(--accent)`);line.append(bar);wrap.append(line)}
 const unknown=rows.filter(r=>r.lifetime==='unknown'&&!r.excluded&&!r.accounting.startsWith('documented')).sort((a,b)=>(b.bytes||0)-(a.bytes||0)||a.id.localeCompare(b.id));wrap.append(E('h3','Unresolved lifetimes first · '+unknown.length+' rows'));
 function draw(values,p){for(const row of values){const line=E('div',undefined,'small');line.append(link(row.id,`${row.name} · ${row.bytes===null?'size unknown':number(row.bytes)+' B'}`),sourceLink(row.file,row.line));p.append(line)}}draw(unknown.slice(0,12),wrap);if(unknown.length>12)compactDetails(wrap,'show all '+unknown.length+' unresolved lifetimes',p=>draw(unknown.slice(12),p));
}
