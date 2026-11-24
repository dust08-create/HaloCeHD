#!/usr/bin/env python3
"""Optional offline browser paint proof. Python stdlib; supply a local Chrome.

Does not install a browser or modify the bundle. Writes a temporary instrumented
copy, screenshots and metrics to --out. Tall drill-down views can scroll; slides
must fit 1400x900, and phone pages must not overflow sideways.
"""
import argparse
import html
import json
from pathlib import Path
import re
import subprocess

ROOT=Path(__file__).resolve().parents[3]
PROBE=r'''<script>window.addEventListener('load',()=>setTimeout(()=>{
 const main=document.querySelector('main'),q=s=>[...document.querySelectorAll(s)];
 document.body.dataset.probe=JSON.stringify({width:innerWidth,height:innerHeight,
 scrollWidth:document.documentElement.scrollWidth,scrollHeight:document.documentElement.scrollHeight,
 main:main.getBoundingClientRect().toJSON(),heading:main.querySelector('h2')?.textContent,
 figures:q('figure').map(s=>({title:s.querySelector('strong').textContent,height:s.offsetHeight})),
 errors:window.paintErrors||[]});},500));</script>'''


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser',required=True,type=Path)
    parser.add_argument('--out',required=True,type=Path)
    args=parser.parse_args(); dest=args.out.resolve();dest.mkdir(parents=True,exist_ok=True)
    source=ROOT/'docs/codemap'
    for name in ('map-data.js','source-data.js'):
        target=dest/name
        if not target.exists():target.symlink_to(source/name)
    page=(source/'map.html').read_text()
    page=page.replace('<head>','<head><script>window.paintErrors=[];window.addEventListener("error",e=>window.paintErrors.push(e.message));</script>')
    (dest/'map.html').write_text(page.replace('</body>',PROBE+'</body>'))
    modules=json.loads((ROOT/'docs/modules/modules.json').read_text())
    cases=[('shape','',1400,900,True)]
    cases += [(m,'#view=brief&module='+m,1400,900,True) for m in modules]
    cases += [('phone','#view=shape',390,844,False)]
    cases += [('view-'+v,'#view='+v,1400,900,False) for v in ('calls','flow','memory')]
    result={};failed=[]
    for name,hash,width,height,slide in cases:
        command=[str(args.browser.resolve()),'--headless','--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--disable-background-networking','--hide-scrollbars',
                 '--allow-file-access-from-files','--virtual-time-budget=1500',
                 '--window-size=%d,%d'%(width,height),'--dump-dom',
                 '--screenshot='+str(dest/(name+'.png')),(dest/'map.html').as_uri()+hash]
        run=subprocess.run(command,capture_output=True,text=True,timeout=60)
        match=re.search(r'data-probe="([^"]+)"',run.stdout)
        metrics=json.loads(html.unescape(match[1])) if match else dict(errors=[run.stderr[-1000:]])
        result[name]=metrics
        if metrics.get('errors') or metrics.get('scrollWidth',width+1)>width or slide and metrics.get('scrollHeight',height+1)>height:
            failed.append(name)
        print('%s: %s × %s; errors=%d'%(name,metrics.get('scrollWidth','?'),metrics.get('scrollHeight','?'),len(metrics.get('errors',[]))),flush=True)
    (dest/'paint-metrics.json').write_text(json.dumps(result,indent=2)+'\n')
    if failed:parser.exit(1,'Paint/fit failures: '+', '.join(failed)+'\n')
    print('All %d offline painted views passed.'%len(cases))


if __name__=='__main__':main()
