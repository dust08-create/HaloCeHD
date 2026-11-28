"""220e command accounting fixture, invoked by SHB_GPU_AUDIT=1 emu_shb.py.

Executes retail target/viewport/clear/copy, render states, PS, texture state flush,
constants and immediate blur vertices. Object/receiver meshes, bitmap lookup and
resident VS program selection remain the emu_shb fixture. Counts describe this
fixture, not a hardware frame or the unmodelled mesh/VS/bitmap commands.
"""
from collections import Counter
PB=0x80100000
E.w32(0x192390,DEV)
E.w32(DEV,PB); E.w32(DEV+4,PB+0x100000)
BB,Z=DEV+0x2150,DEV+0x219C
for at,data in ((BB,0x5520000),(Z,0x58A4000)):
    E.mu.mem_write(at,struct.pack('<6I',0x010D0001,data,0,0,79<<24|719<<12|1279,0))
E.w32(DEV+0x40C,BB); E.w32(DEV+0x410,Z)
E.w32(DEV+0x214C,3); E.w32(DEV+0x2B64,0)
E.w32(0x2E35A4,BB); E.w32(0x2E35A8,Z)
E.mu.mem_write(0x2FC6F4,struct.pack('<4H',0,0,720,1280))
for addr,nargs,fn in ((0x188660,1,lambda a:E.r32(DEV)),(0x188680,2,lambda a:E.r32(DEV)),
                      (0x189780,2,lambda a:E.r32(DEV)),(0x182AD0,0,lambda a:reg(UC_X86_REG_EDX)),
                      (0x183DB0,0,None),(0x184870,1,None)):
    E.stubs[addr]=('push/lifetime helper',nargs,fn)
# Remove every D3D setter/quad stub and PS/stencil/RT wrappers. VS selection
# needs runtime shader handles unavailable in this object fixture and stays logged.
for addr in (0x7E8A0,0x1812C0,0x1817F0,0x181560,0x1830A0,0x1820A0,0x182150,
             0x182230,0x182D50,0x182440,0x183F90,0x181950,0x7E5D0,0x7F210,
             0x1846C0,0x1845E0,0x184540,0x184700): E.stubs.pop(addr,None)
counts=Counter(); active=False
entries={0x1812C0:'bind',0x1817F0:'vp',0x1830A0:'clear',0x181560:'copy',0x6A630:'blur',
         0x1820A0:'simple',0x182150:'tss',0x182230:'cull',0x182D50:'z',0x182440:'zbias',
         0x183F90:'vsc',0x181950:'texture',0x7E5D0:'ps',0x658D0:'vs_model',
         0x7F210:'stencil',0x804D0:'bitmap_model',0x6A910:'setup',0x5B190:'caster'}
def observe(uc,addr,size,ud):
    if active: counts[entries[addr]]+=1
hh=uc_native.code_filter(E.mu,observe,addrs=entries)
# Count payload writes (method,value), preserving subchannel in a separate field.
# Header words count separately in the raw word total. Reject malformed packets.
def packets(p0,p1):
    words=struct.unpack('<%dI'%((p1-p0)//4),E.mem(p0,p1-p0)); out=[]; i=0
    while i<len(words):
        hd=words[i]; n=hd>>18&0x7FF
        if hd==0: i+=1; continue  # NV pushbuffer NOP/padding word
        assert n and i+1+n<=len(words), (i,hex(hd),len(words))
        for k in range(n): out.append(((hd>>13)&7,(hd&0x1FFC)+(0 if hd&0x40000000 else 4*k),words[i+1+k]))
        i+=n+1
    return words,out
# Capture pristine device/cache/header state once, restore it for each row.
snapshot=[(a,E.mem(a,n)) for a,n in ((0,0x510000),(0x80000000,0x1000000))]
def restore():
    for a,data in snapshot: E.mu.mem_write(a,data)
for n in (1,4,11):
    for batch_mode in ((0,1) if 'OCC_shb_on' in S else (0,)):
        restore(); OBJ_CUR=world(n); CULL.clear(); mirror(0)
        if 'OCC_shb_on' in S:
            knob(batch_mode); put('OCC_shb_f1',0); put('OCC_mm_hmax',2048,2); put('OCC_shb_rmax',4)
        E.w32(DEV,PB); E.log.clear(); counts.clear(); active=True
        frame_walk()
        active=False
        words,methods=packets(PB,E.r32(DEV))
        assert counts['caster']==counts['blur']==n
        assert counts['bind']==(2 if batch_mode else 3*n)
        assert counts['clear']==(1 if batch_mode else n)
        assert counts['copy']==(n if batch_mode else 0)
        assert counts['vp']==(n+3 if batch_mode else 6*n)
        blits=[v for sub,m,v in methods if sub==3 and m==0x308]
        print('GPU_AUDIT N=%d mode=%s words=%d methods=%d calls=%s blit_extent=%s remaining_stubs=%s'%
              (n,'batch' if batch_mode else 'stock',len(words),len(methods),dict(sorted(counts.items())),
               [hex(v) for v in blits],sorted({v[0] for a,v in E.stubs.items() if any(x[0]==v[0] for x in E.log)})))
        # Preserve complete emitted command lists for independent arithmetic/review.
        outdir=os.environ.get('SHB_GPU_AUDIT_OUT')
        if outdir:
            import json
            os.makedirs(outdir,exist_ok=True)
            name=os.path.basename(sys.argv[1]).replace('.xbe','')
            with open(os.path.join(outdir,'%s-%d-%s.json'%(name,n,'batch' if batch_mode else 'stock')),'w') as f:
                json.dump(dict(words=list(words),methods=methods,calls=dict(counts)),f,indent=1)
print('GPU_AUDIT COMPLETE (mesh draws / bitmap lookup / VS selection modelled)')
