#!/usr/bin/env python3
"""Task 053 --telem flight recorder. Uses the shared VT_CPI=2 emulator profile.
usage: emu_fr.py build.xbe build.map
"""
import os
import re
import struct
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
exec(Path(__file__).with_name('emu_res.py').read_text().split('E = Emu(sys.argv[1]')[0])
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
for l in Path(sys.argv[2]).with_suffix('.syms').read_text().splitlines():
    m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', l)
    if m: S[m[1]] = int(m[2],16)
if 'OCC_fr_frame' not in S:
    raise SystemExit('flight recorder needs --telem')
from fr_view import decode
from fr_log import SIZES
LSIZE=SIZES[ord('L')]
ok = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import uc_wcread
WCR = uc_wcread.for_suite(E.mu, S, 'emu_fr'); WCR.finish()      # task 044b (#44 rule 4): the CPU never reads write-combined memory; one verdict line at exit

def check(name, cond, info=''):
    global ok
    ok &= bool(cond)
    print('  %-68s %s %s' % (name, 'OK' if cond else 'FAIL', info))

def call(name, *args): E.call(S['OCC_'+name], args=args)
def rd(name): return E.r32(S['OCC_'+name])
def wr(name,v): E.w32(S['OCC_'+name],v)

E.mu.mem_map(0x600000,0x100000); E.mu.mem_map(0x700000,0x10000)
E.w32(0x262A78,0x700000)
E.mu.mem_write(0x7001C0,bytes.fromhex('0050f2c0ffee'))
E.w32(0x1D66B8,EMU_STUB+0xD000); E.stubs[EMU_STUB+0xD000]=('raise',0,lambda a:0)
E.w32(0x1D66B4,EMU_STUB+0xD010); E.stubs[EMU_STUB+0xD010]=('lower',0,None)
E.w32(0x1D66A0,EMU_STUB+0xD020)
E.stubs[EMU_STUB+0xD020]=('alloc',1,lambda a:0x600000)
sent=[]; held=[]; hold=False

def tx(args):
    pkt=args[0]; ip=E.r32(pkt); n=struct.unpack('<H',E.mem(pkt+4,2))[0]
    data=E.mem(ip+28,n-28)
    if data[:5]==b'HTLMR':sent.append(decode(data))
    if hold: held.append(pkt)
    else: E.mu.mem_write(pkt-4,b'\0')
E.stubs[0x1B3FE9]=('tx',2,tx)
# The PC was discovered by the existing RX/hello path.
E.mu.mem_write(S['OCC_tl_client'],b'\x02\0')
if 'OCC_fr_guard_step' in S:
    wr('fr_asm_guards',S['fr_asm_guards']);wr('fr_asm_guards_end',S['fr_asm_guards_end'])
E.w32(0x2F8CA0,0x700800); E.w32(0x70080C,123)
E.w32(0x18FC04,0x700000)  # dev+0x404 MMIO fixture
E.w32(0x703244,0x1000); E.w32(0x703240,0x2000); E.w32(0x18F800,0x80002000)
E.w32(0x18FCC8,0x704000) # dev+0x48c + page15*4
E.mu.mem_write(0x704EF0,struct.pack('<4I',100,2,3,0))
for i in range(4):
    wr('telem_presents',i+1);call('fr_frame')
check('heartbeat once per Present, capture off',len(sent)==4 and all(p['kind']=='H' for p in sent))
check('sane seq, presents, game ticks, GPU registers and report',
      [p['seq'] for p in sent]==list(range(4)) and sent[-1]['presents']==4 and sent[-1]['ticks']==123 and
      sent[-1]['extra'][:3]==(0x1000,0x2000,0x80002000) and sent[-1]['extra'][4:8]==(100,2,3,0))
call('fr_enter',0x1234);call('fr_enter',0x5678)
check('nested breadcrumb current/depth',rd('fr_current')==0x5678 and rd('fr_depth')==2)
call('fr_exit',0x5678);call('fr_exit',0x1234)
check('exits restore caller then clear current; ring records exits',rd('fr_current')==0 and rd('fr_depth')==0 and rd('fr_errors')==0 and E.r32(S['OCC_fr_ids']+12)==0x80001234)
# Conditional tail, register + flags + XMM preservation on a real mod hook.
E.stubs[0x10E8B0]=('particle original',0,lambda a:0x1234)
E.mu.mem_write(S['g_popts_eff'],b'\0')
E.mu.reg_write(UC_X86_REG_XMM0,0x1234567890)
E.call(S['ptl_new_wrap'],eax=0x999)
check('conditional hook tail balances breadcrumbs and preserves XMM',rd('fr_depth')==0 and rd('fr_errors')==0 and E.mu.reg_read(UC_X86_REG_XMM0)==0x1234567890)

# Wait hooks return through a private .o trampoline; it is not a hook exit.
for name,continuation,body,args in [
    ('ld_bot',0x1882D6,b'\x5e\x5d\xc2\x08\x00',(0,0)),
    ('ld_vbl',0x181175,b'\xc3',()),
    ('ld_slp',0x12EC1,b'\x83\xc4\x08\xc2\x04\x00',(0,))]:
    E.mu.mem_write(continuation,body)
    before=rd('fr_errors');E.call(S[name],args=args)
    check(name+' private continuation preserves hook nesting',rd('fr_depth')==0 and rd('fr_errors')==before)
# Scope convolution likewise calls its displaced body and returns into the hook.
E.stubs[S['gpu_mark']]=('gpu mark',0,None)
E.mu.mem_write(0x6C467,b'\x83\xc4\x70\xc2\x04\x00')
before=rd('fr_errors');E.call(S['scope_wrap'],args=(0,))
check('scope trampoline keeps its breadcrumb until the outer return',rd('fr_depth')==0 and rd('fr_errors')==before)
# Incremental per-hook overhead against the task's pre-change binary, when available.
baseline=os.environ.get('FR_BASELINE_XBE')
if baseline:
    B=Emu(baseline,str(Path(baseline).with_suffix('.map')))
    B.stubs[0x10E8B0]=('original',0,lambda a:0)
    B.mu.mem_write(B.S['g_popts_eff'],b'\0')
    nb=B.vt_n;B.call(B.S['ptl_new_wrap']);base_cycles=(B.vt_n-nb)*VT_CPI
    ne=E.vt_n;E.call(S['ptl_new_wrap']);hook_cycles=(E.vt_n-ne)*VT_CPI-base_cycles
    print('  hook entry+exit incremental cost: %.3f us (%d cycles) at 733MHz'%(hook_cycles/733,hook_cycles))
# Never occupy more than two slots when completions stop.
hold=True
for i in range(10):call('fr_frame')
check('stalled TX: at most two occupied slots, drops counted',len(held)==2 and rd('fr_drops')==8)
for pkt in held:E.mu.mem_write(pkt-4,b'\0')
hold=False
n0=E.vt_n;call('fr_frame');cycles=(E.vt_n-n0)*VT_CPI
check('heartbeat cost <20us at stock 733MHz (instruction profile)',cycles/733<20,'%.3f us (%d cycles)'%(cycles/733,cycles))

# Per-load snapshot independently of SEAM being enabled, and all MM fields retained.
def mm(a):
    E.mu.mem_write(a[0], struct.pack('<9I',36,32768,4000,11,12,13,14,15,16)); return 0
E.stubs[EMU_STUB+0xD030]=('MmQueryStatistics',1,mm)
E.w32(0x8001003C,0x80); E.w32(0x80010080+0x78,0x1000)
E.w32(0x80011010,1); E.w32(0x80011014,400); E.w32(0x8001101C,0x2000)
E.w32(0x80012000+4*180,EMU_STUB+0xD030-0x80010000)
E.w32(0x1F845C,3);E.mu.mem_write(0x2DE9E4,b'levels\\a10\\a10\0')
E.mu.mem_write(S['OCC_g_seam_on'],b'\0')
n=len(sent); E.call(S['seam_bsp_stub'],eax=1)
check('BSP load hook emits snapshot with SEAM off; MM all 9 fields', len(sent)==n+1 and sent[-1]['kind']=='L' and sent[-1]['extra'][0]==2 and sent[-1]['extra'][5:14]==(36,32768,4000,11,12,13,14,15,16))
for i in range(18):call('fr_load',1)
check('snapshot ring wraps at 16; peekable monotonically counted loads',rd('fr_load_i')==19 and rd('fr_load_no')==18 and E.r32(S['OCC_fr_loads']+2*LSIZE+116)==18)

# Loads taken before discovery stay in the ring and are sent once the PC arrives.
E.mu.mem_write(S['OCC_tl_client'],b'\0\0');n=len(sent);call('fr_load',1)
E.mu.mem_write(S['OCC_tl_client'],b'\x02\0');call('fr_frame')
check('load snapshot before discovery replayed without waiting for a new load',any(p['kind']=='L' for p in sent[n:]) and rd('fr_load_sent')==rd('fr_load_i'))

# Real timer ABI: initialize once; negative relative due-time and 100ms period.
imports=[]; timer_calls=[]
def imp(ordinal,offset,nargs,fn=None):
    stub=EMU_STUB+offset; E.w32(0x80012000+4*(ordinal-1),stub-0x80010000)
    E.stubs[stub]=('kernel_%d'%ordinal,nargs,fn)
imp(107,0xD100,3,lambda a:imports.append(('dpc',a)))
imp(113,0xD110,2,lambda a:imports.append(('timer',a)))
imp(150,0xD120,5,lambda a:timer_calls.append(a))
imp(97,0xD130,1,lambda a:imports.append(('cancel',a)))
imp(137,0xD140,1,lambda a:imports.append(('remove',a)))
def ps(a): E.mu.mem_write(a[0],struct.pack('<3I',12,7,42)); return 0
imp(256,0xD150,1,ps)
wr('fr_timer_entry',S['fr_timer_dpc'])
call('fr_frame');call('fr_frame')
check('timer imports initialized once with correct 64bit due-time/period',len(timer_calls)==1 and timer_calls[0][1:4]==(0xfff0bdc0,0xffffffff,100) and imports[0][0]=='timer' and imports[1][0]=='dpc')
presents=rd('telem_presents');n=len(sent)
E.mu.reg_write(UC_X86_REG_XMM3,0x1122334455667788)
for i in range(3): E.call(S['fr_timer_dpc'],args=(S['OCC_fr_dpc'],0,0,0))
check('DPC beacon continues without frames, preserves FP and stdcall stack',len(sent)==n+3 and all(p['kind']=='D' and p['presents']==presents for p in sent[n:]) and [p['extra'][0] for p in sent[n:]]==[1,2,3] and E.mu.reg_read(UC_X86_REG_XMM3)==0x1122334455667788)
call('fr_load',1)
check('PsQueryStatistics handle count captured when available',sent[-1]['extra'][33]==42)
call('fr_timer_stop');n=len(sent);E.call(S['fr_timer_dpc'],args=(0,0,0,0))
check('relaunch cancels timer and removes queued DPC; stale callback inert',rd('fr_timer_armed')==0 and [k for k,_ in imports[-2:]]==['cancel','remove'] and len(sent)==n)
# Guard failures are evidence, not an exception or halt.
if 'OCC_fr_guard_step' in S:
    ng=(S['OCC_fr_guard_end']-S['OCC_fr_guard_table'])//12+(S['fr_asm_guards_end']-S['fr_asm_guards'])//12
    n=len(sent)
    for i in range((ng+255)//8+2):call('fr_guard_step')
    check('all C globals + dynamic guards initially intact',not any(p['kind']=='A' for p in sent[n:]))
    pre=E.r32(S['OCC_fr_guard_table']);E.w32(pre,0xBADCAFE)
    for i in range((ng+7)//8+1):call('fr_guard_step')
    check('corrupt global canary emits ASSERT with address/value and continues',any(p['kind']=='A' and p['extra'][1:]==(pre,0xBADCAFE) for p in sent[n:]))
    E.w32(pre,0xF17ECAFE)
    asm_pre=S['occ_xmm_fr_pre'];E.w32(asm_pre,0xAABBCCDD);n=len(sent)
    for i in range((ng+7)//8+1):call('fr_guard_step')
    check('ASM buffer canary included in incremental sweep',any(p['kind']=='A' and p['extra'][1:]==(asm_pre,0xAABBCCDD) for p in sent[n:]))
    E.w32(asm_pre,0xF17ECAFE)
    # A separately allocated guarded buffer; free returns the original kernel base.
    frees=[]
    E.stubs[EMU_STUB+0xD020]=('alloc_guard_test',1,lambda a:0x610000)
    E.w32(0x1D677C,EMU_STUB+0xD160);E.stubs[EMU_STUB+0xD160]=('free',1,lambda a:frees.append(a[0]))
    call('fr_pool_alloc',100);va=E.mu.reg_read(UC_X86_REG_EAX)
    check('pool allocation guards both boundaries without reducing payload',va==0x610020 and E.r32(va-4)==0xF17ECAFE and E.r32(va+100)==0xF17ECAFE)
    E.w32(va+100,0x11223344);n=len(sent);call('fr_pool_free',va)
    check('free checks guard, poisons payload and frees original base',frees==[0x610000] and E.mem(va,100)==bytes([0xDD])*100 and any(p['kind']=='A' and p['extra'][1:]==(va+100,0x11223344) for p in sent[n:]))
    # Contiguous redzones preserve GPU page/tile alignment and the kernel free base.
    contig=[]
    E.w32(0x1D6728,EMU_STUB+0xD170);E.stubs[EMU_STUB+0xD170]=('contig',5,lambda a:WCR.alloc(0x640000,a[0],a[4],'MmAllocateContiguousMemoryEx'))
    E.w32(0x1D66DC,EMU_STUB+0xD180);E.stubs[EMU_STUB+0xD180]=('contig_free',1,lambda a:contig.append(a[0]) or WCR.free(a[0]))
    call('fr_contig_alloc',8192,0,0x7ffafff,0x4000,0x404);cv=E.mu.reg_read(UC_X86_REG_EAX)
    call('fr_contig_free',cv)
    check('GPU contiguous guards preserve 16KiB alignment and free base',cv==0x644000 and contig==[0x640000] and E.mem(cv,8192)==bytes([0xDD])*8192)
    # Bump arena suballocation free is poisoned after the existing GPU retirement gate.
    E.w32(S['g_fbpool_base'],0x620000);E.w32(S['g_fbpool_bump'],0x620000);E.w32(S['g_fbpool_end'],0x630000)
    E.w32(S['g_fbpool_live'],0)
    WCR.fixed('fb pool block (g_fbpool_base..end)',0x620000,0x10000)      # task 044b: the pool is one 0x404 kernel block, set up here by hand
    E.call(S['fb_pool_alloc'],args=(4096,0,0x7ffafff,0x4000,0x404));fv=E.mu.reg_read(UC_X86_REG_EAX)
    E.call(S['fb_pool_free'],args=(fv,))
    check('framebuffer bump allocator poisons freed payload',fv==0x620000 and E.mem(fv,4096)==bytes([0xDD])*4096 and E.r32(S['g_fbpool_live'])==0)
    n=len(sent);call('fr_exit',0xBADD)
    check('hook nesting failure emits ASSERT then continues',len(sent)==n+1 and sent[-1]['kind']=='A' and sent[-1]['extra'][0]==0xBADD)
print('ALL OK' if ok else 'FAILURES')
sys.exit(0 if ok else 1)
