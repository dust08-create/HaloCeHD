#!/usr/bin/env node
// Execute the actual shipped scripts in a small headless DOM, with no packages.
// This verifies navigation and event handlers; it is not a browser paint test.
'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),path=require('node:path');
const root=path.resolve(__dirname,'../../..'),file=process.argv[2]?path.join(process.argv[2],'map.html'):path.join(root,'docs/codemap/map.html'),page=fs.readFileSync(file,'utf8');
const blob=page.match(/<script type="application\/json" id="map-data">([\s\S]*?)<\/script>/)[1],manifest=JSON.parse(blob),data=JSON.parse(fs.readFileSync(path.join(path.dirname(file),'map-data.js'),'utf8').slice('window.CODEMAP_DATA='.length,-2));
class Element{
 constructor(tag){this.tagName=tag;this.children=[];this.attrs={};this.dataset={};this.listeners={};this._text='';this.className='';this.classList={toggle:()=>{},remove:()=>{}}}
 append(...items){for(const item of items)if(item instanceof Element){this.children.push(item);item.parent=this}else this.children.push(String(item))}
 replaceChildren(...items){this.children=[];this._text='';this.append(...items)}
 set textContent(text){this._text=String(text);this.children=[]}
 get textContent(){return this._text+this.children.map(c=>typeof c==='string'?c:c.textContent).join('')}
 set innerHTML(value){this.children=[];this._text=String(value)}
 get innerHTML(){return this._text}
 setAttribute(key,val){this.attrs[key]=String(val);if(key==='id')this.id=String(val);if(key==='class')this.className=String(val);if(key==='href')this.href=String(val);if(key.startsWith('data-'))this.dataset[key.slice(5)]=val}
 getAttribute(key){return key==='href'?this.href:this.attrs[key]}
 addEventListener(key,fn){this.listeners[key]=fn}
 querySelectorAll(selector){return descend(this).filter(e=>selector==='a'?e.tagName==='a':selector==='svg.graph'?e.tagName==='svg'&&e.className==='graph':selector==='select'?e.tagName==='select':selector==='input'?e.tagName==='input':selector.startsWith('[data-')?e.attrs[selector.slice(1,-1)]!==undefined:false)}
}
function descend(element){return element.children.flatMap(c=>c instanceof Element?[c,...descend(c)]:[])}
const document={createElement:t=>new Element(t),createElementNS:(_,t)=>new Element(t),body:new Element('body'),elements:{},getElementById(id){return this.elements[id]},querySelectorAll(selector){return selector==='header .toolbar a'?toolbar:document.body.querySelectorAll(selector)}};
for(const id of ['main','q','owner','agent','map-data']){const e=new Element(id==='main'?'main':'div');e.id=id;document.elements[id]=e;document.body.append(e)}
document.elements['map-data'].textContent=blob;
const toolbar=['calls','flow','memory','overview'].map(view=>{const a=new Element('a');a.href='#view='+view;document.body.append(a);return a});
const events={},context=vm.createContext({document,URLSearchParams,location:{hash:''},history:{back(){context.backCount++}},backCount:0,localStorage:{getItem:()=>null,setItem:()=>{}},setTimeout:fn=>{fn();return 1},clearTimeout:()=>{},console});
context.window=context;context.addEventListener=(name,fn)=>events[name]=fn;context.scrollTo=()=>{};
vm.runInContext(fs.readFileSync(path.join(path.dirname(file),'source-data.js'),'utf8'),context);
vm.runInContext(fs.readFileSync(path.join(path.dirname(file),'map-data.js'),'utf8'),context);
const script=[...page.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)].map(m=>m[1]).filter(t=>t.startsWith('\n\'use strict\';'));
assert.equal(script.length,1);vm.runInContext(script[0],context,{filename:'map.html'});
assert.equal(vm.runInContext('humanBytes(44564480)',context),'42.5 MB');
assert.equal(vm.runInContext('humanBytes(-140288)',context),'-137 KB');
assert.equal(vm.runInContext("E('p','140,288 B').getAttribute('title')",context),'140288 bytes');
assert.equal(vm.runInContext("E('p','140,288 B').textContent",context),'137 KB');
assert.equal(vm.runInContext("E('p',permanentText({permanent:{boot:{bytes:1048576,conditional_bytes:16384,unknown:0}}})).textContent",context),'boot: 1 MB (incl. 16 KB conditional)');
let states=0,links=0,eventsRun=0,graphLinks=0,checked=new Set();
function resolve(href){
 assert(href.startsWith('#'),'nonlocal href '+href);const hash=href.slice(1);if(!hash.includes('=')){const id=decodeURIComponent(hash);assert(id==='overview'||data.records[id],'missing '+id);return}
 const p=new URLSearchParams(hash);assert(['shape','brief','source','controls','attribution','calls','flow','memory','record','overview','search'].includes(p.get('view')),'bad view '+href);
 if(p.get('view')==='source')assert(context.CODEMAP_SOURCES[p.get('file')],'missing evidence file '+p.get('file'));
 for(const key of ['id','focus'])if(p.get(key))assert(data.records[p.get(key)],'missing '+key+' '+p.get(key));
}
function render(hash){
 context.location.hash=hash.startsWith('#')?hash:'#'+hash;vm.runInContext('render()',context);states++;
 const elements=descend(document.elements.main);
 for(const e of elements)if(e.tagName==='a'){resolve(e.href);links++;checked.add(e.href);if(e.parent?.tagName==='svg')graphLinks++}
 return elements;
}
function route(params){return '#'+new URLSearchParams(params)}
render('');
for(const module of Object.keys(data.shape.modules))render(route({view:'brief',module}));
render(route({view:'controls'}));render(route({view:'attribution'}));
for(const pair of ['stock-game|module:shadows','module:culler|module:geaa','module:memory|module:gpu'])render(route({view:'calls',pair}));
for(const file of ['src/features/shadows.c','docs/codemap/sizes.tsv'])render(route({view:'source',file,line:'1'}));
// Exercise every build/filter combination, and invoke the actual controls.
for(const build of ['all','release','playtest','dev'])for(const leaf of ['0','1'])for(const cross of ['0','1']){
 const elements=render(route({view:'calls',build,leaf,cross}));
 const select=elements.find(e=>e.tagName==='select');select.value=build;select.onchange();eventsRun++;resolve('#'+context.location.hash.replace(/^#/,''));
 for(const input of elements.filter(e=>e.tagName==='input')){input.checked=!input.checked;input.onchange();eventsRun++}
}
for(const id of ['stock-game',...data.views.modules]){
 render(route({view:'calls',focus:id}));
 const members=Object.values(data.records).filter(r=>r.kind==='function'&&'module:'+r.module===id),files=[...new Set(members.map(r=>r.parent))];
 render(route({view:'calls',focus:id,open:files.map(f=>'file:'+f).join('|')}));
}
// Routine/local-graph/stock/buffer/file links are all visited, including source.
for(const id of Object.keys(data.records))render(route({view:'record',id}));
for(const chart of ['frame','boot','mode','crash','dev'])for(const build of ['all','release','playtest','dev']){
 const elements=render(route({view:'flow',chart,build}));
 for(const e of elements.filter(e=>e.attrs['aria-expanded']==='false'))render(e.href);
}
// Every branch node and both arms are rendered, as well as every direct callee.
for(const [id,rows] of Object.entries(data.views.branches))if(rows.length){
 const children=data.views.edges.filter(e=>e.source===id&&e.kind==='call').map(e=>e.target),modules=[...new Set(children.map(k=>'module:'+data.records[k].module))];
 render(route({view:'flow',chart:'routine',focus:id,open:['lane:routine:module:'+data.records[id].module,'branches:'+id,'direct:'+id,...modules.map(m=>'flowgroup:'+id+':'+m)].join('|')}));
}
for(const build of ['all','release','playtest','dev'])for(const sort of ['size','module'])for(const dir of ['asc','desc']){
 render(route({view:'memory',build,sort,dir}));
 render(route({view:'memory',build,sort,dir,open:[...new Set(data.views.memory.map(r=>'memory:'+r.module))].join('|')}));
}
// Follow every generated graph-node href once, even if it was already covered by
// a broader view. Resolve all remaining link states without an exponential crawl.
const graphStates=[...checked].filter(h=>{const p=new URLSearchParams(h.slice(1));return p.get('focus')&&(p.get('view')==='calls'||p.get('view')==='flow'&&p.get('chart')==='routine')});
for(const href of graphStates)render(href);

document.elements.q.oninput({target:{value:'shadows'}});eventsRun++;render('#'+context.location.hash.replace(/^#/,''));
events.keydown({key:'Escape',preventDefault(){}});assert.equal(context.backCount,1);eventsRun++;
console.log(JSON.stringify({states,links,uniqueLinkStates:checked.size,graphNodeLinks:graphLinks,controlEvents:eventsRun,records:Object.keys(data.records).length},null,2));
