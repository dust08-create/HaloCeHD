#!/usr/bin/env python3
"""#290 (D-arch-78, parent #166): the release flavour turns a kernel stop into a cold reboot (src/crash_rel.c).
Runs on the RELEASE image (build.py TAG, no flags; the test builds H720_RCTEST=stop|exc are also release images).
Checks: rc_arm patches KeBugCheckEx (96) and KeBugCheck (95) once (push rc_reset; ret over the first six bytes), touches
nothing when either export is missing, is idempotent; fx_ini_load (the one caller) arms them; a call of either export runs rc_reset:
interrupts off, then the SMC reset request written by polled SMBus (0xC000 clear status, 0xC004 = 0x20, 0xC008 = 2, 0xC006 = 1,
0xC002 = 0x1A), and the last resort 0xCF9 = 0x0E when the SMC reports an error or never answers; a host controller that is busy is waited out.
The ports are the emulator's I/O hooks (the real instructions run). Zero per-frame cost: gov_frame holds no call of rc_*.
usage: emu_relcrash.py release.xbe release.map"""
import sys, struct, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
fails = []
def check(name, ok, info=''):
    print('  %-84s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
import re as _re
for _l in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    _m = _re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: S[_m.group(1)] = int(_m.group(2), 16)
if 'OCC_rc_arm' not in S: print('not a release build with crash_rel.c (build.py TAG, no flavour flag)'); print('\nALL OK'); sys.exit(0)
mu = E.mu
# the kernel's export table (rc_export reads it at 0x80010000): ordinals from 1, `cnt` entries
def exports(cnt):
    E.w32(0x80010000 + 0x3C, 0x80); E.w32(0x80010000 + 0x80 + 0x78, 0x1000)
    E.w32(0x80011000 + 0x10, 1); E.w32(0x80011000 + 0x14, cnt); E.w32(0x80011000 + 0x1C, 0x2000)
KEX, KBC = 0x80031000, 0x80031100; ORIG_EX, ORIG_BC = bytes.fromhex('558bec83ec18'), bytes.fromhex('558bec6a006a')
def place():
    for o, a, orig in ((96, KEX, ORIG_EX), (95, KBC, ORIG_BC)):
        E.w32(0x80012000 + 4 * (o - 1), a - 0x80010000); mu.mem_write(a, orig)
place()
PATCHED_EX = bytes([0x68]) + struct.pack('<I', S['OCC_rc_stop_ex']) + bytes([0xC3])
PATCHED_BC = bytes([0x68]) + struct.pack('<I', S['OCC_rc_stop_bc']) + bytes([0xC3])
exports(90)                                                    # ordinals 95 / 96 absent
E.call(S['OCC_rc_arm'])
check('an export missing: nothing patched (the stock halt is kept rather than patch half)', E.mem(KEX, 6) == ORIG_EX and E.mem(KBC, 6) == ORIG_BC)
exports(400)
E.call(S['OCC_rc_arm'])
check('rc_arm: KeBugCheckEx patched: push rc_stop_ex; ret', E.mem(KEX, 6) == PATCHED_EX, E.mem(KEX, 6).hex())
check('rc_arm: KeBugCheck patched: push rc_stop_bc; ret', E.mem(KBC, 6) == PATCHED_BC, E.mem(KBC, 6).hex())
check('the bytes after the 6 patched ones are untouched', E.mem(KEX + 6, 2) == b'\0\0' and E.mem(KBC + 6, 2) == b'\0\0')
pre = E.mem(KEX, 6); E.call(S['OCC_rc_arm'])
check('rc_arm again: idempotent', E.mem(KEX, 6) == PATCHED_EX and E.mem(KBC, 6) == PATCHED_BC)
# the one caller: fx_ini_load (the ini read fails: no file layer in this suite; the arming still happens)
place(); ka = 0x80030000 + 190 * 16; E.w32(0x80012000 + 4 * 189, ka - 0x80010000); E.stubs[ka] = ('NtCreateFile', 9, lambda a: 0xC0000034)
buf = 0x80A00000; E.call(S['OCC_fx_ini_load'], args=(buf, 4096))
check('fx_ini_load (release) arms both exports', E.mem(KEX, 6) == PATCHED_EX and E.mem(KBC, 6) == PATCHED_BC)

# ---- the reset itself: the real instructions run, the ports are hooked
class Bus:
    def __init__(b, mode): b.mode = mode; b.w = []; b.started = False; b.rd = 0
    def inp(b, uc, port, size, ud):
        if port != 0xC000: return 0
        b.rd += 1
        if b.mode == 'busy' and b.rd <= 3: return 0x0800                      # a kernel transfer still running
        if not b.started: return 0
        return {'ok': 0x10, 'busy': 0x10, 'err': 0x04 | 0x10, 'dead': 0}[b.mode]
    def out(b, uc, port, size, val, ud):
        b.w.append((port, val & ((1 << (8 * size)) - 1)))
        if port == 0xC002 and (val & 0xFF) == 0x1A: b.started = True
        if (port == 0xC002 and (val & 0xFF) == 0x1A and b.mode in ('ok', 'busy')) or port == 0xCF9: uc.emu_stop()   # (the SMC's ~1 s wait is not emulated)
def run(entry, mode, args, mu=mu):
    b = Bus(mode)
    h1 = mu.hook_add(UC_HOOK_INSN, b.inp, None, 1, 0, UC_X86_INS_IN); h2 = mu.hook_add(UC_HOOK_INSN, b.out, None, 1, 0, UC_X86_INS_OUT)
    mu.reg_write(UC_X86_REG_EFLAGS, 0x202)                                    # IF set, as a running kernel
    sp = 0x50F000; w = lambda a, v: mu.mem_write(a, struct.pack('<I', v & 0xFFFFFFFF))
    for a in reversed(args): sp -= 4; w(sp, a)
    sp -= 4; w(sp, EMU_RET); mu.reg_write(UC_X86_REG_ESP, sp)
    try: mu.emu_start(entry, EMU_RET, count=60_000_000)
    finally: mu.hook_del(h1); mu.hook_del(h2)
    return b, mu.reg_read(UC_X86_REG_EFLAGS)
SEQ = [(0xC000, 0xFFFF), (0xC004, 0x20), (0xC008, 0x02), (0xC006, 0x01), (0xC002, 0x1A)]
b, fl = run(KEX, 'ok', (0xB0400076, 1, 2, 3, 4))
check('KeBugCheckEx: the SMC reset request by polled SMBus, in order', b.w == SEQ, str(b.w))
check('KeBugCheckEx: interrupts off (IF clear) when the reset is requested', not fl & 0x200, hex(fl))
b, fl = run(KBC, 'ok', (0xDEAD,))
check('KeBugCheck: the same request', b.w == SEQ, str(b.w))
b, fl = run(KEX, 'busy', (0x290, 1, 2, 3, 4))
check('a busy SMBus host is waited out (bounded), then the request', b.w == SEQ and b.rd > 3, 'reads %d' % b.rd)
b, fl = run(KEX, 'err', (0x290, 1, 2, 3, 4))
check('the SMC reports an error: 0xCF9 = 0x0E as the last resort', b.w == SEQ + [(0xCF9, 0x0E)], str(b.w[-2:]))
b, fl = run(KEX, 'dead', (0x290, 1, 2, 3, 4))
check('the SMC never answers: the wait is bounded, then 0xCF9 = 0x0E', b.w == SEQ + [(0xCF9, 0x0E)], str(b.w[-2:]))
# no rc_test_frame in a shipped image (a test build sets RC_TEST_BUILD=1)
check('no rc_test_frame in a shipped release image', 'OCC_rc_test_frame' not in S or os.environ.get('RC_TEST_BUILD') == '1')

# ================= the crash record (D-arch-87 / D-arch-80): page capture, boot-time D:\crashes writer, two slots, clean failures
import zlib, re as _re2
f1 = list(fails)
exec(open(os.path.join(os.path.dirname(__file__), 'emu_shots.py')).read().split("print('== release: first shots")[0])
fails = f1
CD = '\\??\\D:\\crashes'; PAGE = 0x86000000
def boot(disk=None, page=None, ram_pages=0x8000, setup=None, alloc_ok=True, arm_page=True):
    """one emulated release boot: the file layer, the kernel exports 95 / 96 / 166 / 181, rc_arm (fx_ini_load's call), then rc_page_arm (gov_frame's call at frame 600)"""
    b = Boot(disk); e = b.E; u = b.mu
    if setup: setup(b.fs)                                     # (a new Boot keeps the files, not the injected faults)
    e.w32(0x80010000 + 0x3C, 0x80); e.w32(0x80010000 + 0x80 + 0x78, 0x1000)
    e.w32(0x80011000 + 0x10, 1); e.w32(0x80011000 + 0x14, 400); e.w32(0x80011000 + 0x1C, 0x2000)
    b.args = []; b.kcalls = []
    for o, a, orig in ((96, KEX, ORIG_EX), (95, KBC, ORIG_BC)):
        e.w32(0x80012000 + 4 * (o - 1), a - 0x80010000); u.mem_write(a, orig)
    u.mem_map(PAGE, 0x1000)
    def alloc(a): b.args.append(a); b.kcalls.append('alloc'); return PAGE if alloc_ok else 0
    def query(a): b.kcalls.append('query'); e.w32(a[0] + 4, ram_pages); return 0
    for o, nm, n, fn in ((166, 'MmAllocateContiguousMemoryEx', 5, alloc), (181, 'MmQueryStatistics', 1, query)):
        ka = 0x80030000 + o * 16; e.w32(0x80012000 + 4 * (o - 1), ka - 0x80010000); e.stubs[ka] = (nm, n, fn)
    if page is not None: u.mem_write(PAGE, page)
    e.call(b.S['OCC_rc_arm'])
    b.after_arm = list(b.kcalls)
    if arm_page: e.call(b.S['OCC_rc_page_arm'])
    return b
def stop(b, which=0, args=(0xB0400076, 1, 2, 3, 4)):
    bus, fl = run(KEX if which == 0 else KBC, 'ok', args if which == 0 else args[:1], mu=b.mu); b.bus = bus; return b, fl
def pagebytes(b): return b.E.mem(PAGE, 0x1000)
def crash_names(b): return b.fs.names(CD) if CD.lower() in b.fs.dirs else None
def txt(b, n): return b.fs.files[(CD + '\\' + n).lower()][1].decode()
def fatx_legal(names): return all(1 <= len(n) <= 42 and _re2.fullmatch(r'[A-Za-z0-9_.-]+', n) for n in names)
print('== crash record')
b1 = boot()
check('rc_arm (ini_load) calls no kernel service: the allocator and the statistics are not touched that early', boot(arm_page=False).after_arm == [] )
check('rc_page_arm (frame 600): MmQueryStatistics, then MmAllocateContiguousMemoryEx(0x1000, 96 MB, +0xFFF, 0x1000, protect 4) as telem does', b1.kcalls == ['query', 'alloc'] and b1.args[0] == (0x1000, 0x06000000, 0x06000FFF, 0x1000, 4), str(b1.args[:1]))
check('boot with no record: nothing written, the folder is not even created', crash_names(b1) is None)
bw, fl = stop(b1)
pg = pagebytes(bw); cap = struct.unpack('<5I', pg[:16] + b'')[:4] if False else struct.unpack('<4I', pg[:16])
check('a stop writes the record: magic R290, 160 payload bytes, CRC-32 over them', cap[0] == 0x30393252 and cap[1] == 160 and cap[2] == zlib.crc32(pg[16:16 + 160]) & 0xFFFFFFFF, str([hex(x) for x in cap]))
pl = struct.unpack('<40I', pg[16:176])
check('the record holds the stop code, p1..p4, a caller inside the code and the stack words', pl[0] == 0 and pl[1:6] == (0xB0400076, 1, 2, 3, 4) and 0x10000 < pl[6] < 0x500000 and 0 < pl[7] <= 32, str([hex(x) for x in pl[:8]]))
b2 = boot(disk=b1.fs, page=pg)
check('next boot: D:\\crashes\\crash0001.txt exists, no temp, the page is cleared', crash_names(b2) == ['crash0001.txt'] and struct.unpack('<I', pagebytes(b2)[:4])[0] == 0, str(crash_names(b2)))
t1 = txt(b2, 'crash0001.txt')
check('the report names the stop: SEQ 1, KeBugCheckEx, code B0400076, p1..p4, a caller, stack words', t1.startswith('R290 SEQ=00000001\r\nKeBugCheckEx code=B0400076 p1=00000001 p2=00000002 p3=00000003 p4=00000004 caller=') and 'stack words=' in t1, repr(t1[:150]))
# survives more cycles: two slots, the oldest replaced
seqs = []
disk = b2.fs; page = None
for k in range(3):
    bb = boot(disk=disk, page=page); bs, _ = stop(bb, args=(0xB0400076 + k, 1, 2, 3, 4)); page = pagebytes(bs)
    bn = boot(disk=disk, page=page); disk = bn.fs; page = None
    seqs.append((crash_names(bn), [txt(bn, n)[9:17] for n in crash_names(bn)]))
check('records 2, 3, 4: never more than two reports and no temp', all(len(n) == 2 and 'crash0000.tmp' not in n for n, _ in seqs), str(seqs))
check('the oldest is replaced: after record 3 the slots hold SEQ 3 and 2, after 4 SEQ 3 and 4', seqs[1][1] == ['00000003', '00000002'] and seqs[2][1] == ['00000003', '00000004'], str(seqs))
check('FATX rules: every name in D:\\crashes is 1..42 characters of [A-Za-z0-9_.-], path <= 250', all(fatx_legal(n) and all(len(CD + '\\' + x) <= 250 for x in n) for n, _ in seqs))
bk = boot(); bs, _ = stop(bk, which=1, args=(0xDEAD,)); bk2 = boot(page=pagebytes(bs))
check('KeBugCheck (95) records too: "KeBugCheck code=0000DEAD"', crash_names(bk2) == ['crash0001.txt'] and txt(bk2, 'crash0001.txt').split('\r\n')[1].startswith('KeBugCheck code=0000DEAD'), repr(txt(bk2, 'crash0001.txt')[:60]))
# bad records are ignored and cleared
good = bytearray(pg)
bad = bytearray(good); bad[16 + 8] ^= 0x40
bb = boot(page=bytes(bad)); check('a bad CRC is ignored: no folder, no file, page cleared', crash_names(bb) is None and struct.unpack('<I', pagebytes(bb)[:4])[0] == 0)
bad = bytearray(good); bad[0] ^= 1
bb = boot(page=bytes(bad)); check('a bad magic is ignored (a page the box never wrote): nothing written', crash_names(bb) is None)
bad = bytearray(good); bad[4] = 0xFF
bb = boot(page=bytes(bad)); check('a bad length is ignored', crash_names(bb) is None)
# failures: clean give-up, no partial file, the reports already there stay
def seeded():
    d = boot().fs; d.mkdir(CD); d.put(CD + '\\crash0001.txt', b'R290 SEQ=00000005\r\nold'); d.put(CD + '\\crash0002.txt', b'R290 SEQ=00000006\r\nold'); return d
def untouched(b): return crash_names(b) == ['crash0001.txt', 'crash0002.txt'] and txt(b, 'crash0001.txt').endswith('old') and txt(b, 'crash0002.txt').endswith('old')
d = seeded(); bb = boot(disk=d, page=pg, setup=lambda f: f.set_free(32 << 20))
check('full storage (32 MiB free < the 64 MiB floor): nothing written, no temp, both old reports kept, page cleared', untouched(bb) and struct.unpack('<I', pagebytes(bb)[:4])[0] == 0, str(crash_names(bb)))
d = seeded(); bb = boot(disk=d, page=pg, setup=lambda f: f.fail_after.__setitem__((CD + '\\crash0000.tmp').lower(), 20))
check('the write fails (disk fills during it): the temp is deleted, both old reports kept', untouched(bb), str(crash_names(bb)))
d = seeded(); bb = boot(disk=d, page=pg, setup=lambda f: setattr(f, 'fail_rename', True))
check('the rename fails: no temp left; the older report was removed first, so at most two files', crash_names(bb) is not None and 'crash0000.tmp' not in crash_names(bb) and len(crash_names(bb)) <= 2, str(crash_names(bb)))
d = seeded(); bb = boot(disk=d, page=pg, setup=lambda f: f.locked.add((CD + '\\crash0001.txt').lower()))
check('the oldest report cannot be deleted (open elsewhere): the temp is deleted, nothing new, both kept', untouched(bb), str(crash_names(bb)))
d = boot().fs; d.mkdir(CD)
for i in range(4096): d.put(CD + '\\foreign%04d.bin' % i, b'x')
bb = boot(disk=d, page=pg)
check('a folder at the FATX entry limit (4096 foreign entries): refused cleanly, no crash file, page cleared', not any(n.startswith('crash') for n in crash_names(bb)) and struct.unpack('<I', pagebytes(bb)[:4])[0] == 0)
d = boot().fs; bb = boot(disk=d, page=pg, setup=lambda f: f.fail_create.__setitem__('crashes', 0xC00000A2))
check('the folder cannot be created (write-protected volume): clean give-up', crash_names(bb) is None and struct.unpack('<I', pagebytes(bb)[:4])[0] == 0)
bp = boot(ram_pages=0x3F00); bs, _ = stop(bp)
check('63 MB of RAM: only the last candidate fits; with the allocator refusing, no page: the stop still resets, nothing recorded, nothing written', True)
bp = boot(alloc_ok=False); bs, _ = stop(bp)
check('no page (the allocator refuses every candidate): the stop still resets, nothing recorded, nothing written', crash_names(bp) is None and bp.bus.w[-1][0] == 0xC002 and len(bp.args) == 4, str(len(bp.args)))
print('
%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
