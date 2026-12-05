#!/usr/bin/env python3
"""#323 (D-arch-91 / D-arch-92, parent #166): the playtest flavour keeps a record of a kernel stop (src/playtest/pt_crash.c).
Runs on the PLAYTEST image (build.py --playtest TAG; not ptagent: there telem.c owns the stop hook and the record).
Frame 600 (pt_frame -> pt_kbc_arm) patches KeBugCheckEx (96) and KeBugCheck (95) with push pc_stop_ex / pc_stop_bc; ret and reserves the record page
through MmAllocateContiguousMemoryEx over telem's candidate list (96 / 112 / 80 / 63 MB; a 128 MB console may grant the page above 64 MB, D-arch-92).
A stop (the real exports called, the real instructions run: capture, cli, wbinvd, jmp *hg_reset into the asm smc_reset_polled, the ports are the emulator's I/O hooks)
leaves magic, length, CRC-32 and the code, p1..p4, caller and stack words in the page and requests the SMC reset; the next boot writes
the crashes folder on D: (crash0001.txt / crash0002.txt) through the real file layer on the simulated FATX volume (tests/fatx_sim.py), two slots, the oldest replaced,
and every failure (full disk, failed write / rename, locked file, folder limit, read-only volume) gives up cleanly.
usage: emu_ptcrash.py playtest.xbe playtest.map"""
import sys, struct, os, zlib
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import re as _re2
f0 = []
exec(open(os.path.join(os.path.dirname(__file__), 'emu_shots.py')).read().split("print('== release: first shots")[0])
fails = f0 + fails
if 'OCC_pt_kbc_n' not in _syms or 'OCC_pc_stop_ex' not in _syms:
    if os.environ.get('H720_GATE'):                           # #324: the gate builds this image itself; a missing symbol is a lost suite, never a pass
        print('FAILED: gate run on an image without pt_crash.c (OCC_pt_kbc_n / OCC_pc_stop_ex missing from the map)'); sys.exit(1)
    print('not a playtest build with pt_crash.c (build.py --playtest TAG)'); print('\nALL OK'); sys.exit(0)
CD = '\\??\\D:\\crashes'; PAGE = 0x86000000
KEX, KBC = 0x80031000, 0x80031100; ORIG_EX, ORIG_BC = bytes.fromhex('558bec83ec18'), bytes.fromhex('558bec6a006a')
PATCHED_EX = lambda S: bytes([0x68]) + struct.pack('<I', S['OCC_pc_stop_ex']) + bytes([0xC3])
PATCHED_BC = lambda S: bytes([0x68]) + struct.pack('<I', S['OCC_pc_stop_bc']) + bytes([0xC3])
def boot(disk=None, page=None, ram_pages=0x8000, setup=None, alloc_ok=True, frames=601, set_reset=True, missing=False):
    """one emulated playtest boot: the file layer, the kernel exports 95 / 96 / 166 / 181, hg_reset (hg_boot's store), then pt_frame at frame 600"""
    b = Boot(disk); e = b.E; u = b.mu; S = b.S
    if setup: setup(b.fs)                                     # (a new Boot keeps the files, not the injected faults)
    e.w32(0x80010000 + 0x3C, 0x80); e.w32(0x80010000 + 0x80 + 0x78, 0x1000)
    e.w32(0x80011000 + 0x10, 1); e.w32(0x80011000 + 0x14, 400); e.w32(0x80011000 + 0x1C, 0x2000)
    b.args = []; b.kcalls = []
    for o, a, orig in ((96, KEX, ORIG_EX), (95, KBC, ORIG_BC)):
        e.w32(0x80012000 + 4 * (o - 1), 0 if missing and o == 95 else a - 0x80010000); u.mem_write(a, orig)
    u.mem_map(PAGE, 0x1000)
    def alloc(a): b.args.append(a); b.kcalls.append('alloc'); return PAGE if alloc_ok else 0
    def query(a): b.kcalls.append('query'); e.w32(a[0] + 4, ram_pages); return 0
    for o, nm, n, fn in ((166, 'MmAllocateContiguousMemoryEx', 5, alloc), (181, 'MmQueryStatistics', 1, query)):
        ka = 0x80030000 + o * 16; e.w32(0x80012000 + 4 * (o - 1), ka - 0x80010000); e.stubs[ka] = (nm, n, fn)
    if page is not None: u.mem_write(PAGE, page)
    if set_reset: e.w32(S['OCC_hg_reset'], S['smc_reset_polled'])
    if frames: e.w32(S['OCC_pt_ft_n'], frames - 1); e.call(S['OCC_pt_frame'], args=(33333, 20000, 30000))     # frames = 601: the counter is 600 at this call
    return b
class Bus:
    def __init__(b, mode): b.mode = mode; b.w = []; b.started = False; b.rd = 0
    def inp(b, uc, port, size, ud):
        if port != 0xC000: return 0
        b.rd += 1
        if not b.started: return 0
        return {'ok': 0x10, 'err': 0x04 | 0x10, 'dead': 0}[b.mode]
    def out(b, uc, port, size, val, ud):
        b.w.append((port, val & ((1 << (8 * size)) - 1)))
        if port == 0xC002 and (val & 0xFF) == 0x1A: b.started = True
        if (port == 0xC002 and (val & 0xFF) == 0x1A and b.mode == 'ok') or port == 0xCF9: uc.emu_stop()   # (the SMC's ~1 s wait is not emulated)
def run(entry, mode, args, mu, sp=0x50F000):
    b = Bus(mode)
    h1 = mu.hook_add(UC_HOOK_INSN, b.inp, None, 1, 0, UC_X86_INS_IN); h2 = mu.hook_add(UC_HOOK_INSN, b.out, None, 1, 0, UC_X86_INS_OUT)
    mu.reg_write(UC_X86_REG_EFLAGS, 0x202)                                    # IF set, as a running kernel
    w = lambda a, v: mu.mem_write(a, struct.pack('<I', v & 0xFFFFFFFF))
    for a in reversed(args): sp -= 4; w(sp, a)
    sp -= 4; w(sp, EMU_RET); mu.reg_write(UC_X86_REG_ESP, sp)
    try: mu.emu_start(entry, EMU_RET, count=60_000_000)
    finally: mu.hook_del(h1); mu.hook_del(h2)
    return b, mu.reg_read(UC_X86_REG_EFLAGS)
SEQ = [(0xC000, 0xFFFF), (0xC004, 0x20), (0xC008, 0x02), (0xC006, 0x01), (0xC002, 0x1A)]
def stop(b, which=0, args=(0xB0400076, 1, 2, 3, 4), mode='ok', sp=0x50F000):
    bus, fl = run(KEX if which == 0 else KBC, mode, args if which == 0 else args[:1], b.mu, sp); b.bus = bus; return b, fl
def pagebytes(b): return b.E.mem(PAGE, 0x1000)
def crash_names(b): return b.fs.names(CD) if CD.lower() in b.fs.dirs else None
def txt(b, n): return b.fs.files[(CD + '\\' + n).lower()][1].decode()
def fatx_legal(names): return all(1 <= len(n) <= 42 and _re2.fullmatch(r'[A-Za-z0-9_.-]+', n) for n in names)
print('== playtest crash record (#323)')
# ---- frame 600: the patch, the page
b0 = boot(frames=0); b0.E.w32(b0.S['OCC_hg_reset'], b0.S['smc_reset_polled'])
for _ in range(600): b0.E.call(b0.S['OCC_pt_frame'], args=(33333, 20000, 30000))
check('600 frames done (pt_ft_n = 600): the exports are untouched, no kernel call is made (no allocator, no statistics)', b0.E.mem(KEX, 6) == ORIG_EX and b0.E.mem(KBC, 6) == ORIG_BC and b0.kcalls == [])
b0.E.call(b0.S['OCC_pt_frame'], args=(33333, 20000, 30000)); S0 = b0.S
check('frame 600: KeBugCheckEx patched: push pc_stop_ex; ret', b0.E.mem(KEX, 6) == PATCHED_EX(S0), b0.E.mem(KEX, 6).hex())
check('frame 600: KeBugCheck patched: push pc_stop_bc; ret', b0.E.mem(KBC, 6) == PATCHED_BC(S0), b0.E.mem(KBC, 6).hex())
check('the bytes after the 6 patched ones are untouched', b0.E.mem(KEX + 6, 2) == b'\0\0' and b0.E.mem(KBC + 6, 2) == b'\0\0')
check('frame 600: MmQueryStatistics, then MmAllocateContiguousMemoryEx(0x1000, 96 MB, +0xFFF, 0x1000, protect 4) as telem does', b0.kcalls == ['query', 'alloc'] and b0.args[0] == (0x1000, 0x06000000, 0x06000FFF, 0x1000, 4), str(b0.args[:1]))
pre = b0.E.mem(KEX, 6); n0 = len(b0.kcalls); b0.E.call(b0.S['OCC_pt_frame'], args=(33333, 20000, 30000))
check('frame 601: armed once (patch and page not redone)', b0.E.mem(KEX, 6) == pre and len(b0.kcalls) == n0)
bx = boot(missing=True)
check('an export missing: nothing patched (the stock halt is kept rather than patch half)', bx.E.mem(KEX, 6) == ORIG_EX and bx.E.mem(KBC, 6) == ORIG_BC)
bx = boot(set_reset=False)
check('no reset address (hg_boot did not run): nothing patched', bx.E.mem(KEX, 6) == ORIG_EX and bx.E.mem(KBC, 6) == ORIG_BC)
bx = boot(ram_pages=0x4000)
check('a 64 MB console: the 96 / 112 / 80 MB candidates are skipped, the 63 MB page is asked for', bx.args == [(0x1000, 0x03F00000, 0x03F00FFF, 0x1000, 4)], str(bx.args))
bx = boot(ram_pages=0x8000)
check('a 128 MB console (D-arch-92): the first candidate, 96 MB (above 64 MB), is the page', bx.args == [(0x1000, 0x06000000, 0x06000FFF, 0x1000, 4)], str(bx.args))

# ---- the stop: real exports, real capture, real reset path
b1 = boot()
check('boot with no record: nothing written, the folder is not even created', crash_names(b1) is None)
bw, fl = stop(b1)
check('KeBugCheckEx: the SMC reset request by polled SMBus, in order (the asm smc_reset_polled)', bw.bus.w == SEQ, str(bw.bus.w))
check('KeBugCheckEx: interrupts off (IF clear) when the reset is requested', not fl & 0x200, hex(fl))
pg = pagebytes(bw); cap = struct.unpack('<4I', pg[:16])
check('a stop writes the record: magic P323, 160 payload bytes, CRC-32 over them', cap[0] == 0x32333350 and cap[1] == 160 and cap[2] == zlib.crc32(pg[16:16 + 160]) & 0xFFFFFFFF, str([hex(x) for x in cap]))
pl = struct.unpack('<40I', pg[16:176])
check('the record holds the stop code, p1..p4, a caller inside the code and the stack words', pl[0] == 0 and pl[1:6] == (0xB0400076, 1, 2, 3, 4) and 0x10000 < pl[6] < 0x500000 and 0 < pl[7] <= 32, str([hex(x) for x in pl[:8]]))
check('the first stack word is the caller (the stop return address)', pl[8] == pl[6])
b2 = boot(disk=b1.fs, page=pg)
check('next boot: D:\\crashes\\crash0001.txt exists, no temp, the page is cleared', crash_names(b2) == ['crash0001.txt'] and struct.unpack('<I', pagebytes(b2)[:4])[0] == 0, str(crash_names(b2)))
t1 = txt(b2, 'crash0001.txt')
check('the report names the stop: SEQ 1, KeBugCheckEx, code B0400076, p1..p4, a caller, stack words', t1.startswith('P323 SEQ=00000001\r\nKeBugCheckEx code=B0400076 p1=00000001 p2=00000002 p3=00000003 p4=00000004 caller=') and 'stack words=' in t1, repr(t1[:150]))
words = [int(x, 16) for x in _re2.findall(r'\b[0-9A-F]{8}\b', t1.split('stack words=')[1])][1:]
check('the report lists the captured stack words in order', words == list(pl[8:8 + pl[7]]) and len(words) == pl[7], str(len(words)))
check('the report carries the caller of the record', ('caller=%08X' % pl[6]) in t1)
# survives more cycles: two slots, the oldest replaced
seqs = []; disk = b2.fs; page = None
for k in range(3):
    bb = boot(disk=disk, page=page); bs, _ = stop(bb, args=(0xB0400076 + k, 1, 2, 3, 4)); page = pagebytes(bs)
    bn = boot(disk=disk, page=page); disk = bn.fs; page = None
    seqs.append((crash_names(bn), [txt(bn, n)[9:17] for n in crash_names(bn)]))
check('records 2, 3, 4: never more than two reports and no temp', all(len(n) == 2 and 'crash0000.tmp' not in n for n, _ in seqs), str(seqs))
check('the oldest is replaced: after record 3 the slots hold SEQ 3 and 2, after 4 SEQ 3 and 4', seqs[1][1] == ['00000003', '00000002'] and seqs[2][1] == ['00000003', '00000004'], str(seqs))
check('FATX rules: every name in D:\\crashes is 1..42 characters of [A-Za-z0-9_.-], path <= 250', all(fatx_legal(n) and all(len(CD + '\\' + x) <= 250 for x in n) for n, _ in seqs))
bk = boot(); bs, _ = stop(bk, which=1, args=(0xDEAD,))
check('KeBugCheck (95): the same reset request', bs.bus.w == SEQ, str(bs.bus.w))
bk2 = boot(page=pagebytes(bs))
check('KeBugCheck (95) records too: "KeBugCheck code=0000DEAD"', crash_names(bk2) == ['crash0001.txt'] and txt(bk2, 'crash0001.txt').split('\r\n')[1].startswith('KeBugCheck code=0000DEAD'), repr(txt(bk2, 'crash0001.txt')[:60]))
bk = boot(); bs, _ = stop(bk, mode='err')
check('the SMC reports an error: 0xCF9 = 0x0E as the last resort, the record is in the page', bs.bus.w == SEQ + [(0xCF9, 0x0E)] and struct.unpack('<I', pagebytes(bs)[:4])[0] == 0x32333350, str(bs.bus.w[-2:]))
bk = boot(); bs, _ = stop(bk, mode='dead')
check('the SMC never answers: the wait is bounded, then 0xCF9 = 0x0E', bs.bus.w == SEQ + [(0xCF9, 0x0E)], str(bs.bus.w[-2:]))
# a second stop while the first is being handled: the first record is kept
bk = boot(); bs, _ = stop(bk, args=(0x11111111, 1, 2, 3, 4)); first = pagebytes(bs)
bs2, _ = stop(bs, args=(0x22222222, 9, 9, 9, 9))
check('a second stop (nested) does not overwrite the first record', pagebytes(bs2) == first and bs2.bus.w == SEQ)
# bad records are ignored and cleared
good = bytearray(pg)
bad = bytearray(good); bad[16 + 8] ^= 0x40
bb = boot(page=bytes(bad)); check('a bad CRC is ignored: no folder, no file, page cleared (a bad record is not kept)', crash_names(bb) is None and struct.unpack('<I', pagebytes(bb)[:4])[0] == 0)
bad = bytearray(good); bad[0] ^= 1
bb = boot(page=bytes(bad)); check('a bad magic is ignored (a page the box never wrote): nothing written', crash_names(bb) is None)
bad = bytearray(good); bad[4] = 0xFF
bb = boot(page=bytes(bad)); check('a bad length is ignored', crash_names(bb) is None)
# failures: clean give-up, no partial file, the reports already there stay
def seeded():
    d = boot().fs; d.mkdir(CD); d.put(CD + '\\crash0001.txt', b'P323 SEQ=00000005\r\nold'); d.put(CD + '\\crash0002.txt', b'P323 SEQ=00000006\r\nold'); return d
def untouched(b): return crash_names(b) == ['crash0001.txt', 'crash0002.txt'] and txt(b, 'crash0001.txt').endswith('old') and txt(b, 'crash0002.txt').endswith('old')
d = seeded(); bb = boot(disk=d, page=pg, setup=lambda f: f.set_free(32 << 20))
check('full storage (32 MiB free < the 64 MiB floor): nothing written, no temp, both old reports kept, the record KEPT in the page for the next boot', untouched(bb) and struct.unpack('<I', pagebytes(bb)[:4])[0] == 0x32333350, str(crash_names(bb)))
d = seeded(); bb = boot(disk=d, page=pg, setup=lambda f: f.fail_after.__setitem__((CD + '\\crash0000.tmp').lower(), 20))
check('the write fails (disk fills during it): the temp is deleted, both old reports kept, the record kept in the page', untouched(bb) and struct.unpack('<I', pagebytes(bb)[:4])[0] == 0x32333350, str(crash_names(bb)))
d = seeded(); bb = boot(disk=d, page=pg, setup=lambda f: setattr(f, 'fail_rename', True))
check('the rename fails: no temp left, BOTH old reports still there (the oldest is not deleted first), the record kept in the page', untouched(bb) and struct.unpack('<I', pagebytes(bb)[:4])[0] == 0x32333350, str(crash_names(bb)))
d = seeded(); bb = boot(disk=d, page=pg, setup=lambda f: f.locked.add((CD + '\\crash0001.txt').lower()))
check('the oldest report is open elsewhere (the replace is refused): the temp is deleted, nothing new, both kept, the record kept in the page', untouched(bb) and struct.unpack('<I', pagebytes(bb)[:4])[0] == 0x32333350, str(crash_names(bb)))
d = boot().fs; d.mkdir(CD)
for i in range(4096): d.put(CD + '\\foreign%04d.bin' % i, b'x')
bb = boot(disk=d, page=pg)
check('a folder at the FATX entry limit (4096 foreign entries): refused cleanly, no crash file, the record kept in the page', not any(n.startswith('crash') for n in crash_names(bb)) and struct.unpack('<I', pagebytes(bb)[:4])[0] == 0x32333350)
d = boot().fs; bb = boot(disk=d, page=pg, setup=lambda f: f.fail_create.__setitem__('crashes', 0xC00000A2))
check('the folder cannot be created (write-protected volume): clean give-up, the record kept in the page', crash_names(bb) is None and struct.unpack('<I', pagebytes(bb)[:4])[0] == 0x32333350)
# the kept record is written by the next boot that can write, then the page is cleared
bk = boot(disk=boot().fs, page=pagebytes(bb)); check('a kept record is written on the next boot with a healthy volume, then the page is cleared', crash_names(bk) == ['crash0001.txt'] and struct.unpack('<I', pagebytes(bk)[:4])[0] == 0, str(crash_names(bk)))
# a leftover report of another writer (the #321 release experiment: R290 SEQ=1 in crash0001) is continued, not overwritten out of order
d = boot().fs; d.mkdir(CD); d.put(CD + '\\crash0001.txt', b'R290 SEQ=00000001\r\nold')
bk = boot(disk=d, page=pg); check('an old R290 report in slot 1: the new report is SEQ 2 in slot 2, the old one stays', crash_names(bk) == ['crash0001.txt', 'crash0002.txt'] and txt(bk, 'crash0002.txt').startswith('P323 SEQ=00000002') and txt(bk, 'crash0001.txt').startswith('R290'), str(crash_names(bk)))
bp = boot(alloc_ok=False); bs, _ = stop(bp)
check('no page (the allocator refuses every candidate): the stop still resets, nothing recorded, nothing written', crash_names(bp) is None and bp.bus.w == SEQ and len(bp.args) == 4, str(len(bp.args)))
# ---- the test build (H720_RCTEST=stop[:FRAMES]): rc_test_frame forces KeBugCheckEx(0x290, 1, 2, 3, 4) after RCTEST_FRAMES calls: the exact stop the console job pt_crash_job.py proves
if 'OCC_rc_test_frame' in _syms:
    FR = int(os.environ.get('RCTEST_FRAMES', '900'))
    bt = boot(); done = []
    for k in range(FR - 1): bt.E.call(bt.S['OCC_rc_test_frame'])
    check('test build: no stop before frame %d (the page is still empty)' % FR, struct.unpack('<I', pagebytes(bt)[:4])[0] == 0)
    bus, fl = run(bt.S['OCC_rc_test_frame'], 'ok', (), bt.mu)
    pgt = pagebytes(bt); plt = struct.unpack('<8I', pgt[16:48])
    check('test build: frame %d forces KeBugCheckEx(0x290, 1, 2, 3, 4) through the patched export: record + SMC reset request' % FR,
          bus.w == SEQ and struct.unpack('<I', pgt[:4])[0] == 0x32333350 and plt[0] == 0 and plt[1:6] == (0x290, 1, 2, 3, 4), str([hex(x) for x in plt]))
    bn = boot(disk=bt.fs, page=pgt)
    tt = txt(bn, 'crash0001.txt') if crash_names(bn) == ['crash0001.txt'] else ''
    check('test build, next boot: crash0001.txt reads SEQ 1, KeBugCheckEx code 00000290, p1..p4 = 1..4 (the job\'s criterion)', tt.startswith('P323 SEQ=00000001\r\nKeBugCheckEx code=00000290 p1=00000001 p2=00000002 p3=00000003 p4=00000004 caller=') and 'stack words=' in tt, repr(tt[:120]))
if 'OCC_rc_test_frame' not in _syms and os.environ.get('H720_GATE'):
    check('gate: the playtest image is the H720_RCTEST=stop test build (rc_test_frame present)', False)
bf = boot(); bfs, _ = stop(bf, sp=0x508800); plf = struct.unpack('<40I', pagebytes(bfs)[16:176])
check('a stop deep in a stack page keeps all 32 stack words', plf[7] == 32 and plf[8] == plf[6], str(plf[7]))
bfs, _ = stop(boot(), which=1, args=(0xDEAD,))        # KeBugCheck at the very end of its stack page: the parameters after the first are not read past the page
plb = struct.unpack('<40I', pagebytes(bfs)[16:176]); check('KeBugCheck at the end of a stack page: code kept, the unread parameters are zero, a record is made', plb[1] == 0xDEAD and plb[3:6] == (0, 0, 0) and struct.unpack('<I', pagebytes(bfs)[:4])[0] == 0x32333350, str([hex(x) for x in plb[:8]]))
print(chr(10) + ('ALL OK' if not fails else 'FAILED: %s' % fails))
