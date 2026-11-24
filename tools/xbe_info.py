import struct,sys
def parse(path):
    d=open(path,'rb').read()
    u=lambda o:struct.unpack_from('<I',d,o)[0]
    base=u(0x104); hdr_size=u(0x108); img_size=u(0x10C); img_hdr_size=u(0x110)
    ns=u(0x11C); sh=u(0x120)-base
    secs=[]
    for i in range(ns):
        o=sh+i*0x38
        flags,va,vs,ra,rs,nameaddr=struct.unpack_from('<6I',d,o)
        no=nameaddr-base; name=d[no:d.index(b'\0',no)].decode()
        secs.append(dict(i=i,name=name,flags=flags,va=va,vs=vs,ra=ra,rs=rs,hdr=o,
            refcnt=u(o+0x18),headref=u(o+0x1C),tailref=u(o+0x20),digest=d[o+0x24:o+0x38].hex()))
    return d,dict(base=base,hdr_size=hdr_size,img_size=img_size,img_hdr_size=img_hdr_size,ns=ns,sh=sh,
        entry=u(0x128),tls=u(0x118),kthunk=u(0x158),cert=u(0x118)),secs
if __name__=='__main__':
    for p in sys.argv[1:]:
        d,h,s=parse(p); print(p,{k:hex(v) for k,v in h.items()})
        for x in s: print('  %2d %-10s fl=%08x va=%08x vs=%08x ra=%08x rs=%08x hdr@%x'%(x['i'],x['name'],x['flags'],x['va'],x['vs'],x['ra'],x['rs'],x['hdr']))
