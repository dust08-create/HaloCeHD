// Whole-tree talk slides. Evidence routes work under file:// without a server.
const S=D.shape;
function number(n){return Number(n).toLocaleString('en')}
function sourceLink(file,line,label){return routeLink({view:'source',file,line:String(line||1),id:'',focus:''},label||file+':'+line)}
function evidence(ref,parent,label){parent.append(sourceLink(ref.file,ref.line,label||ref.symbol||ref.file+':'+ref.line))}
function sourceView(){
 const file=state.file,line=Math.max(1,Number(state.line)||1),text=D.sources[file];M.append(routeLink({view:'shape',file:'',line:''},'← Shape'),E('h2',file+':'+line));
 if(text===undefined){M.append(E('p','Source not present in this bundle.'));return}
 const pre=E('pre');pre.textContent=text.split('\n').slice(Math.max(0,line-6),line+90).map((s,i)=>String(Math.max(1,line-5)+i).padStart(5)+' '+s).join('\n');M.append(pre);
 const all=E('details');all.append(E('summary','Complete evidence file'),E('pre',text));M.append(all);
}
function compactDetails(parent,label,fill){const d=E('details'),summary=E('summary',label);d.append(summary);fill(d);parent.append(d);return d}
function permanentText(m){const values=Object.entries(m.permanent);return values.length?values.map(([life,v])=>`${life}: ${number(v.bytes)} B${v.conditional_bytes?' (incl. '+number(v.conditional_bytes)+' B conditional)':''}${v.unknown?' + '+v.unknown+' unknown':''}`).join('; '):'0 B external allocation sites'}
function compactMemory(m){
 const labels={'allocated at boot':'boot','persistent (lazy)':'lazy','per mode change':'mode','per map':'map','per frame':'frame','unknown':'lifetime?'};
 const values=Object.entries(m.permanent).map(([life,v])=>(labels[life]||life)+' '+(v.bytes?number(v.bytes)+' B'+(v.unknown?'+?'+v.unknown:''):v.unknown?'?'+v.unknown:'0 B')+(v.conditional_bytes?' (optional '+number(v.conditional_bytes)+' B)':''));
 return (values.length?values.join(' · '):'0 B external')+' · '+m.verification;
}

function moduleEvidence(module,build='release',parent=M){
 const rows=S.measured.builds[build].spans.filter(s=>s.module===module);let list=rows.slice(0,12);
 const draw=(subset,p)=>{for(const s of subset){const line=E('div',undefined,'small');line.append(sourceLink(s.evidence,s.line,`${s.name} · ${number(s.bytes)} B`));if(s.file)line.append(' · ',sourceLink(s.file,1,s.file));p.append(line)}};
 draw(list,parent);if(rows.length>12)compactDetails(parent,'Show all '+rows.length+' measured spans',p=>draw(rows.slice(12),p));
}
function figureSVG(fig){
 const nodes=fig.nodes,layout=fig.kind==='layout',comparison=fig.kind==='comparison',w=layout||comparison?500:1000,h=layout?144:comparison?126:126,svg=svgEl('svg',{viewBox:`0 0 ${w} ${h}`,class:'technique',role:'img','aria-label':fig.title});
 const positions={};
 nodes.forEach((node,i)=>{const lane=node.lane||0,x=layout?12+(node.offset||0)/90112*(w-24):12+i*((w-24)/nodes.length),y=layout?8+lane*43:28,bw=layout?node.bytes/90112*(w-24):(w-24)/nodes.length-18,bh=layout?34:78;positions[node.id]=[x,y,bw,bh]});
 for(const edge of fig.edges){const a=positions[edge.from],b=positions[edge.to];svg.append(svgEl('path',{d:`M ${a[0]+a[2]} ${a[1]+a[3]/2} L ${b[0]} ${b[1]+b[3]/2}`,stroke:'var(--accent)',fill:'none','stroke-width':2}));if(edge.label)svg.append(svgEl('text',{x:(a[0]+a[2]+b[0])/2,y:19,'text-anchor':'middle','font-size':12},edge.label))}
 for(const node of nodes){const [x,y,bw,bh]=positions[node.id],ref=node.citations[0],a=svgEl('a',{href:hrefFor({view:'source',file:ref.file,line:String(ref.line),id:''}),tabindex:0});
  a.append(svgEl('rect',{x,y,width:bw,height:bh,rx:5,fill:node.highlight?'var(--chip)':'var(--paper)',stroke:node.highlight?'var(--accent)':'var(--line)'}));
  const words=node.label.split(' '),lines=[];let line='';const cap=Math.max(13,Math.floor(bw/(layout?6:comparison?7:8)));
  for(const word of words){if((line+' '+word).trim().length>cap&&line){lines.push(line);line=word}else line=(line+' '+word).trim()}if(line)lines.push(line);
  lines.forEach((line,j)=>a.append(svgEl('text',{x:x+8,y:y+17+j*(layout?13:17),'font-size':layout?13:comparison?14:17,fill:'var(--ink)'},line)));
  a.append(svgEl('title',{},node.label+' · '+ref.file+':'+ref.line));svg.append(a);
 }
 return svg;
}
function renderFigure(fig,parent){const wrap=E('figure');wrap.append(E('strong',fig.title),figureSVG(fig));const caption=E('figcaption',fig.caption+' ');for(const ref of fig.citations)evidence(ref,caption);wrap.append(caption);parent.append(wrap)}
function framePicture(parent,detail=false){
 const phases=D.flow.phases.filter(p=>!['setup','diagnostics'].includes(p.id)),strip=E('div',undefined,'pass-strip');
 for(const phase of phases){const cell=E('section');cell.dataset.phase=phase.id;const fact=S.overview.figures[0].nodes.find(n=>n.id===phase.id);cell.append(routeLink({view:'flow',chart:'frame',phase:phase.id},fact?.label||phase.title));
  const interventions=fact?fact.interventions.map(e=>({module:e.module,label:e.label,citation:e.citation})):phase.entries.map(e=>({module:e.module,id:e.id,gate:e.gate}));
  for(const entry of interventions.slice(0,detail?12:3)){const p=E('div');p.append(routeLink({view:'brief',module:entry.module,id:''},entry.module),entry.citation?sourceLink(entry.citation.file,entry.citation.line,entry.label):sourceLink(R[entry.id].file,R[entry.id].line,R[entry.id].title));cell.append(p)}
  if(interventions.length>3&&!detail)cell.append(E('small','+'+(interventions.length-3)+' entries · expand phase'));
  const names=[...new Set(Object.values(S.modules).flatMap(m=>m.stock_paths||[]).filter(h=>h.phase.split(', ').includes(phase.id)).map(h=>h.stock_name))];if(names.length)cell.append(E('small','Stock: '+names.join(', ')));cell.title=phase.owner_text;strip.append(cell);
 }parent.append(strip);const note=E('div',undefined,'small');note.append('Retail pass order + mod interventions · mirrors / split screen repeat windows. ',sourceLink('docs/codemap/flow.json',1,'flow evidence'),routeLink({view:'flow',chart:'boot'},'Boot'),routeLink({view:'flow',chart:'mode'},'Mode change'));parent.append(note);
}
function shapeView(){
 M.className='shape-home';M.append(E('h2','The mod at a glance'));
 const totals=E('div',undefined,'shape-totals');for(const [build,b] of Object.entries(S.measured.builds))totals.append(sourceLink(b.evidence,b.line,`${build} ${number(b.used)} B / ${number(b.capacity)} B`));
 totals.append(routeLink({view:'calls'},`${S.hook_count} hook sites`),routeLink({view:'controls'},`${S.knob_count} explicit controls`));M.append(totals);
 framePicture(M);
 const body=E('div',undefined,'shape-body'),plot=E('div',undefined,'size-map'),legend=E('div',undefined,'size-legend');body.append(plot,legend);M.append(body);
 const rows=Object.values(S.modules).map(m=>({name:m.name,bytes:m.bytes.release,module:m}));rows.push({name:'unattributed',bytes:S.unattributed.reduce((n,r)=>n+r.bytes,0)});
 // Binary treemap: exact area ratios including reserved/unattributed ranges.
 const svg=svgEl('svg',{viewBox:'0 0 700 420',class:'treemap',role:'img','aria-label':'Release cave byte area by module. Small and zero-byte modules have facts in the adjacent legend.'});
 function split(values,x,y,w,h){if(!values.length)return;if(values.length===1){const r=values[0],a=svgEl('a',{href:hrefFor(r.module?{view:'brief',module:r.name,id:''}:{view:'attribution'}),tabindex:0});
   a.append(svgEl('rect',{x,y,width:w,height:h,fill:r.module?`hsl(${Object.keys(S.modules).indexOf(r.name)*47%360} 24% 86%)`:'var(--bg)',stroke:'var(--paper)','stroke-width':2}));
   if(w>70&&h>24){a.append(svgEl('text',{x:x+7,y:y+18,fill:'var(--ink)','font-size':14},r.name));if(h>45)a.append(svgEl('text',{x:x+7,y:y+36,fill:'var(--dim)','font-size':12},number(r.bytes)+' B'))}
   a.append(svgEl('title',{},r.name+' · '+number(r.bytes)+' B'+(r.module?' · '+permanentText(r.module)+' · '+r.module.state:'')));svg.append(a);return}
  const total=values.reduce((n,r)=>n+r.bytes,0);let sum=0,k=0;while(k<values.length-1&&sum<total/2){sum+=values[k].bytes;k++}const ratio=sum/total;
  if(w>=h){split(values.slice(0,k),x,y,w*ratio,h);split(values.slice(k),x+w*ratio,y,w*(1-ratio),h)}else{split(values.slice(0,k),x,y,w,h*ratio);split(values.slice(k),x,y+h*ratio,w,h*(1-ratio))}}
 split(rows.filter(r=>r.bytes>0).sort((a,b)=>b.bytes-a.bytes||a.name.localeCompare(b.name)),0,0,700,420);plot.append(svg,E('p','? counts unknown allocation sizes; optional rows are included in known requests. Area = release cave bytes. Alignment follows preceding symbols; grey = unassigned spans / gap. Zero-byte modules appear in the facts legend.','small'));
 for(const row of rows){const m=row.module,line=E('div',undefined,'legend-row');if(!m){line.append(routeLink({view:'attribution'},'unattributed'),sourceLink(S.measured.builds.release.evidence,S.measured.builds.release.line,number(row.bytes)+' B'));legend.append(line);continue}
  line.append(routeLink({view:'brief',module:m.name,id:''},m.name),routeLink({view:'attribution',module:m.name,sizebuild:'release'},number(m.bytes.release)+' B'),routeLink({view:'attribution',module:m.name,sizebuild:'playtest'},`p Δ${number(m.bytes.playtest-m.bytes.release)} B / dev Δ${number(Math.max(m.bytes.telem,m.bytes.study,m.bytes.ptagent)-m.bytes.release)} B`));
  line.append(routeLink({view:'brief',module:m.name,section:'touches'},m.release_hooks+' hooks'),routeLink({view:'memory',open:'memory:'+m.name},compactMemory(m)),E('span',m.state,'state-badge'),E('span',m.verification,'verification'));
  const phases=E('span',undefined,'phase-links');for(const phase of m.phases)phases.append(routeLink({view:'flow',phase,chart:phase==='setup'?'boot':phase==='diagnostics'?'dev':'frame'},phase));line.append(phases);line.title=m.name+' · '+m.state+' · '+m.verification+' · '+permanentText(m);line.onmouseenter=()=>{for(const p of document.querySelectorAll('.pass-strip section'))p.classList.toggle('intervention-active',m.phases.includes(p.dataset.phase))};line.onfocusin=line.onmouseenter;line.onmouseleave=()=>{for(const p of document.querySelectorAll('.pass-strip section'))p.classList.remove('intervention-active')};line.onfocusout=line.onmouseleave;legend.append(line);
 }
 const foot=E('div',undefined,'shape-foot');foot.append(routeLink({view:'attribution'},S.coverage.toFixed(2)+'% release attribution'),E('span','External allocations by lifetime (known requests; excludes pool slices): '));
 for(const [life,v] of Object.entries(V.totals.lifetime).filter(([l])=>l!=='static in the cave'))foot.append(routeLink({view:'memory',life},`${life} ${number(v.bytes)} B + ${v.unknown} unknown`));M.append(foot);
}
function controlsView(){M.append(E('h2','Explicit controls · definitions and gates'));for(const m of Object.values(S.modules)){const wrap=E('section');wrap.append(E('h3',m.name));knobRows(m.knobs,wrap);M.append(wrap)}}
function knobRows(rows,parent){for(const k of rows){const p=E('div',undefined,'small');p.append(sourceLink(k.file,k.line,k.name+' = '+k.value),' · '+k.gates+' · '+k.badges.join('/'));parent.append(p)}}
function attributionView(){M.append(E('h2','Measured cave attribution'),E('p',S.measured.method));
 const b=S.measured.builds.release;M.append(sourceLink(b.evidence,b.line,`${number(b.used)} B used · ${S.coverage.toFixed(2)}% attributed`));
 const modules=state.module?[state.module]:[...Object.keys(S.modules),'unattributed'];for(const module of modules){M.append(E('h3',module));moduleEvidence(module,state.sizebuild||'release')}
}
function briefView(module){
 M.className='module-brief';const m=S.modules[module];if(!m){M.append(E('p','Module shape data missing.'));return}
 const heading=E('div',undefined,'brief-heading');heading.append(routeLink({view:'shape',module:'',id:''},'← Shape'),E('h2',module),E('span',m.state,'state-badge'),E('small',m.verification),sourceLink('docs/modules/'+module+'.md',1,'Module evidence'));M.append(heading);
 const figures=E('div',undefined,'brief-figures');if(m.figures.skip)figures.append(E('p',m.figures.reason,'small'));else for(const fig of m.figures.figures)renderFigure(fig,figures);M.append(figures);
 stockPaths(m);
 const grid=E('div',undefined,'brief-grid');M.append(grid);
 function section(title){const s=E('section');s.append(E('h3',title));grid.append(s);return s}
 let s=section('1 · WHAT and WHY');s.append(E('p',m.purpose));
 s=section('2 · HOW it is built');for(const routine of m.routines){const p=E('div');p.append(link(routine.id),` · ${routine.clause}`);s.append(p)}compactDetails(s,'plus '+m.helpers.length+' helpers',p=>{for(const id of m.helpers)p.append(link(id),E('br'))});
 s=section('3 · TOUCHES');s.id='brief-touches';s.append(E('p',m.touches));
 const hookRows=m.hooks.map(h=>{const p=E('div');p.append(sourceLink(h.file,h.line,h.instruction+' · '+h.name+' (patch '+h.site+')'),link(h.target));return p});hookRows.slice(0,6).forEach(p=>s.append(p));if(hookRows.length>6)compactDetails(s,'show all '+hookRows.length+' hooks',p=>hookRows.slice(6).forEach(x=>p.append(x)));
 for(const [label,data] of [['Calls',m.outgoing],['Called by',m.incoming]]){const p=E('p');p.append(routeLink({view:'calls',focus:'module:'+module},`${label}: ${data.count} cross-module routine edges`),' · '+data.top.map(([name,n])=>name+' '+n).join(', '));s.append(p)}
 s=section('4 · COSTS');s.append(routeLink({view:'attribution',module},number(m.bytes.release)+' B release'),E('span',` · playtest Δ ${number(m.bytes.playtest-m.bytes.release)} B · dev max Δ ${number(Math.max(m.bytes.telem,m.bytes.study,m.bytes.ptagent)-m.bytes.release)} B`));
 for(const b of m.state_buffers||[])s.append(sourceLink(b.file,b.line,b.name+' · '+b.bytes+' B · '+b.lifetime));
 const pm=E('p');pm.append(routeLink({view:'memory',open:'memory:'+module},permanentText(m)));s.append(pm);for(const cost of m.costs){const p=E('p',typeof cost==='string'?cost:cost.text);for(const ref of cost.citations||[])evidence(ref,p);s.append(p)}
 compactDetails(s,'Buffers / allocations · '+m.buffers.length,p=>{const rows=m.buffers.map(id=>V.memory.find(r=>r.id===id)).sort((a,b)=>(b.bytes||0)-(a.bytes||0));for(const row of rows.slice(0,12)){const p2=E('div');p2.append(link(row.id,`${row.name}: ${row.bytes===null?'size unknown':number(row.bytes)+' B'} · ${row.lifetime}`));p.append(p2)}if(rows.length>12)compactDetails(p,'show all '+rows.length,p2=>{for(const row of rows.slice(12))p2.append(link(row.id,`${row.name} · ${row.bytes===null?'unknown':number(row.bytes)+' B'} · ${row.lifetime}`),E('br'))})});
 s=section('5 · CONTROLS');s.append(E('p',m.built.join(' · ')));knobRows(m.knobs.slice(0,3),s);if(m.knobs.length>3)compactDetails(s,'show all '+m.knobs.length+' controls',p=>knobRows(m.knobs.slice(3),p));if(!m.knobs.length)s.append(E('p','No explicit knobs derived; '+m.state));if(m.state_evidence?.citations)for(const ref of m.state_evidence.citations)evidence(ref,s);
 s=section('6 · RULES and OPEN QUESTIONS');for(const rule of m.rules.slice(0,2))s.append(sourceLink('docs/modules/'+module+'.md',1,rule));if(m.rules.length>2)compactDetails(s,'show all '+m.rules.length+' rules',p=>m.rules.slice(2).forEach(r=>p.append(E('p',r))));s.append(E('p',m.questions));
 s=section('7 · mechanical flags');for(const flag of m.flags){const p=E('p');if(flag.id)p.append(link(flag.id,flag.text));else if(flag.file)p.append(sourceLink(flag.file,flag.line,flag.text));else if(flag.ids)p.append(routeLink({view:'memory',open:'memory:'+module},flag.text));else p.append(sourceLink(flag.hooks[0].file,flag.hooks[0].line,flag.text));s.append(p)}
 if(!m.flags.length)s.append(E('p','No >120-line / >20-branch routine, unknown buffer size, unnamed hook or unchecked rule found.'));
}

function stockPaths(m){
 const wrap=E('figure',undefined,'stock-paths');wrap.append(E('h3','Paths to stock'),E('p','Static caller candidates, up to four stock levels; callbacks are reachable direct-call candidates. Missing paths remain unresolved.','small'));
 const draw=(rows,parent)=>{for(const h of rows){const line=E('div',undefined,'stock-path');const path=h.stock_path||((h.stock_function||'?')+' '+h.stock_name+' (root path unknown)');line.append(E('p',path+' → '+h.entry+' → '+(h.callbacks||'no mapped stock callbacks')),E('small',h.hook_address+' · '+h.patch_kind+' · '+h.phase+' · '+h.trust+' · saves: '+h.preserves),sourceLink('docs/codemap/hooks.tsv',h.line,'Hook fact row'));parent.append(line)}};draw((m.stock_paths||[]).slice(0,6),wrap);if(m.stock_paths?.length>6)compactDetails(wrap,'All '+m.stock_paths.length+' paths',p=>draw(m.stock_paths.slice(6),p));
 if(!m.stock_paths?.length)wrap.append(E('p','No patch-table boundary for this module.'));M.append(wrap);
}
