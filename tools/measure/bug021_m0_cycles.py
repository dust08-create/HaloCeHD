#!/usr/bin/env python3
# BUG-021 verification on M0 (Cell M condition). usage: b21n.py BUDGET_S ; env HW_OWNER/HW_TOKEN. State ~/b21n_state.json, log ~/b21n_log.txt
import subprocess, sys, time, json, os
MOD=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); os.chdir(MOD)   # this checkout
sys.path.insert(0, os.path.join(MOD, 'tools')); import deploy_safety as DS
SP=os.path.expanduser('~/b21n_state.json'); LP=os.path.expanduser('~/b21n_log.txt')
IDLE,RELOAD,SAMPLE,CYCLES,TAIL=360,180,60,3,120
t_start=time.time(); budget=float(sys.argv[1])
def now(): return time.strftime('%T',time.gmtime())
def out(s):
    print(s,flush=True)
    with open(LP,'a') as f: f.write(s+'\n')
def hw(*a,to=40):
    p=subprocess.run([sys.executable,'tools/hw.py','--budget',str(to)]+list(a),capture_output=True,text=True,creationflags=DS.win_flags())
    try: j=json.loads(p.stdout)
    except Exception: j={'ok':False,'error':(p.stdout[-200:]+p.stderr[-200:])}
    return p.returncode,j
def pk(sym,n=4):
    rc,j=hw('peek',sym,str(n))
    if j.get('ok'): return bytes.fromhex(j['result']['hex'])
    return None
def u32(b,o=0): return int.from_bytes(b[o:o+4],'little') if b and len(b)>=o+4 else None
def save(s): json.dump(s,open(SP,'w'))
def lock(s,why):
    s['locked']=True; s['lock']={'t':now(),'why':why,'cycle':s.get('cycle'),'phase':s.get('phase')}; save(s)
    out('*** LOCK/DOWN %s cycle=%s phase=%s : %s'%(now(),s.get('cycle'),s.get('phase'),why)); sys.exit(3)
def health(s):
    for i in range(2):
        rc,j=hw('health',to=50)
        if rc==3: lock(s,'hw.py exit 3 CONSOLE DOWN')
        if j.get('ok') and j['result'].get('health')=='alive':
            p=j['result']['pong']; return p['presents'],p['ticks']
        if i==0: time.sleep(8)
    lock(s,'health failed twice: '+str(j)[:160])
def load(s,m):
    rc,j=hw('to_game',m,'easy',to=80)
    if rc==3: lock(s,'exit 3 on to_game '+m)
    if not (j.get('ok') and j['result'].get('loaded')):
        out('LOADFAIL %s %s'%(m,str(j)[:200])); health(s); sys.exit(5)
def sample(s,tag):
    pr,tk=health(s)
    H=u32(pk('g_dyn_H')); res=u32(pk('OCC_gov_res_changes'))
    lv=pk('OCC_gov_lv',32); lvs=','.join(str(u32(lv,i*4)) for i in range(8)) if lv else '?'
    mm=pk('st_mmstats',36); av=u32(mm,8); po=u32(mm,0x18)
    ge=(pk('g_gov_en',1) or b'?').hex(); fo=u32(pk('g_dyn_force')); oc=(pk('g_occ_on',1) or b'?').hex(); pol=(pk('OCC_gov_policy',1) or b'?').hex()
    out('%s %s p%s t%s H=%s res=%s lv=%s avail=%s pool=%s gov=%s force=%s occ=%s pol=%s'%(now(),tag,pr,tk,H,res,lvs,av,po,ge,fo,oc,pol))
s=json.load(open(SP)) if os.path.exists(SP) else {'new':True}
if s.get('locked'): out('LOCKED: %s'%s['lock']); sys.exit(3)
if s.get('done'): out('DONE'); sys.exit(0)
if s.get('new'):
    s.update(new=False,cycle=1,phase='idle'); load(s,'b30'); load(s,'a10'); s['phase_t']=time.time(); s['next_sample']=time.time()+3; s['tail_t']=None; save(s)
    out('--- %s cycle 1 load done (a10, real via b30)'%now())
while time.time()-t_start<budget:
    t=time.time(); el=t-s['phase_t']
    if s['phase']=='tail':
        if el>=TAIL: s['done']=True; save(s); out('--- %s DONE: last cycle ended + %d s sampled, no lock'%(now(),TAIL)); sys.exit(0)
    else:
        plim=IDLE if s['phase']=='idle' else RELOAD
        if el>=plim:
            if s['phase']=='idle':
                out('--- %s cycle %d idle done (+%d s), reload'%(now(),s['cycle'],el))
                load(s,'b30'); load(s,'a10'); s['phase']='reload'; s['phase_t']=time.time(); s['next_sample']=time.time()+3; save(s); continue
            out('--- %s cycle %d reload phase done (+%d s)'%(now(),s['cycle'],el))
            if s['cycle']>=CYCLES:
                s['phase']='tail'; s['phase_t']=time.time(); save(s); continue
            s['cycle']+=1; load(s,'b30'); load(s,'a10'); s['phase']='idle'; s['phase_t']=time.time(); s['next_sample']=time.time()+3; save(s)
            out('--- %s cycle %d load done (a10, real via b30)'%(now(),s['cycle'])); continue
    if t>=s['next_sample']:
        sample(s,'c%d %s +%d:%02d'%(s['cycle'],s['phase'][0],el//60,el%60)); s['next_sample']=t+SAMPLE; save(s); continue
    time.sleep(0.2)
save(s)
