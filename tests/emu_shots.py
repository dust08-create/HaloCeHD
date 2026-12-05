#!/usr/bin/env python3
"""task 033 stage A: screenshots (every flavour) and playtest bug snapshots (playtest flavours) on a simulated FATX volume
(tests/fatx_sim.py): the folder is scanned once per boot, numbers continue across reboots and wrap, no probing, the count limit
(shot_max) and the 700-entry cap delete the oldest shot with its occ dump, a full drive deletes oldest shots until the shot fits
(64 MiB floor) and otherwise refuses cleanly (no .tmp, no short file, a 2 s on-screen line), a write that fails midway leaves no
.bmp and no .tmp and does not advance the counter, name collisions move to the next number, a refused delete (open elsewhere) moves
on to the next oldest, the scan is bounded at 4096 entries, the first shot of a boot costs O(entries / 50) kernel calls, the ini keys.
Playtest: bug snapshots with bug_max, oldest-delete of snapshots only (crash folders never), refusal on a full drive, a crash folder
needs only a name, the crash screenshot is skipped when the free space is short.
usage: emu_shots.py build.xbe build.map"""
import sys, struct, os, re
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools')); sys.path.insert(0, os.path.dirname(__file__))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
from fatx_sim import Fatx, CLUSTER
import uc_wcread
WCTRAPS = []                  # task 044b: one Trap per emulated boot; the single verdict line is printed at exit (EMU_WCREAD=1 only)
if os.environ.get('EMU_WCREAD') == '1': uc_wcread.finish_all(WCTRAPS)
XBE, MAP = sys.argv[1], sys.argv[2]
fails = []
def check(name, ok, info=''):
    print('  %-78s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
_syms = {}
for _l in open(os.path.splitext(MAP)[0] + '.syms'):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: _syms[_m.group(1)] = int(_m.group(2), 16)

SD = '\\??\\D:\\screenshots'; BD = '\\??\\D:\\bugs'
BMP = 54 + 1280 * 720 * 4
FLOOR = 64 << 20
PT = False


class Boot:
    """one emulated boot: a fresh Emu, the kernel on a fresh volume (or the given one's files: a reboot keeps the disk)"""
    def __init__(s, disk=None):
        s.E = E = Emu(XBE, MAP); s.S = S = E.S; S.update(_syms); mu = s.mu = E.mu
        s.WCR = WCR = uc_wcread.for_suite(mu, S, 'emu_shots')        # task 044b: before any guest code runs
        if isinstance(WCR, uc_wcread.Trap): WCTRAPS.append(WCR)
        global PT
        PT = 'pt_snapshot' in S
        pc = {}
        def priv(uc, addr, size, ud):                       # privileged CR moves anywhere in the cave (the harness skips them only below 0x3C5000)
            if size != 3 or addr < 0x3C5000 or addr >= 0x3B5000 + 0x70000: return
            r = pc.get(addr)
            if r is None: r = pc[addr] = bytes(uc.mem_read(addr, 2))
            if r == b'\x0f\x20': uc.reg_write(UC_X86_REG_EAX, 0x8001003b); uc.reg_write(UC_X86_REG_EIP, addr + 3)
            elif r == b'\x0f\x22': uc.reg_write(UC_X86_REG_EIP, addr + 3)
        if 'pt_snapshot' in S: mu.hook_add(UC_HOOK_CODE, priv)
        E.call(S['apply_static_patches']); E.call(S['res_boot_init'])
        s.fs = fs = Fatx(E); fs.hook_asm(S)
        if disk is not None: fs.files, fs.dirs, fs.cap = disk.files, disk.dirs, disk.cap
        s.pool = [0x80A00000]
        def exalloc(a): p = s.pool[0]; s.pool[0] += (a[0] + 0xFFFF) & ~0xFFFF; return p
        E.w32(0x1D66A0, EMU_STUB + 0xF500); E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, exalloc)
        mu.mem_map(0xF0600000, 0x400000); E.w32(S['g_res_physW'], 1280); E.w32(S['g_res_physH'], 720)
        s.FB = 0xF0600000
        for y in range(0, 720, 60): mu.mem_write(s.FB + y * 5120, struct.pack('<I', 0xFF000000 | y))
        SURF = 0x80200800; E.w32(SURF, 0x00040001); E.w32(SURF + 4, 0x00600000); E.w32(SURF + 0xC, 0x11229); E.w32(SURF + 0x10, 0x4F2CF4FF)
        E.stubs[0x181520] = ('GetBackBuffer', 3, lambda a: E.w32(a[2], SURF) or 0)
        for addr, nm, n in [(0x188180, 'KickOff', 0), (0x187F50, 'WaitStep', 0), (0x1849D0, 'Release', 1)]: E.stubs[addr] = (nm, n, None)
        E.w32(0x18F800 + 0x2304, 0x80100000); E.w32(0x80100044, 0x55); E.w32(0x18F800, 0x55)
        s.TMP = 0x80C00000
        E.w32(S['ptr_MmAllocateContiguous'], EMU_STUB + 0xF700); E.w32(0x1D6728, EMU_STUB + 0xF700); E.stubs[EMU_STUB + 0xF700] = ('MmAllocContig', 5, lambda a: WCR.alloc(s.TMP, a[0], a[4], 'MmAllocateContiguousMemoryEx (fb_pool_alloc: screenshot temp)'))
        E.w32(0x1D66DC, EMU_STUB + 0xF710); E.stubs[EMU_STUB + 0xF710] = ('MmFreeContig', 1, lambda a: WCR.free(a[0]))
        for addr, nm, n, fn in [(0x184E50, 'save', 1, None), (0x184D80, 'setup', 4, None), (0x188660, 'startpush', 1, lambda a: 0x80500000),
                                (0x185100, 'quad', 4, lambda a: 0x55), (0x184FE0, 'restore', 1, None)]: E.stubs[addr] = (nm, n, fn)
        E.w32(0x1D6680, 0x80B00000); E.w32(0x80B00000, 100000)           # KeTickCount
        if PT:
            IDT = 0x80F00000; mu.reg_write(UC_X86_REG_IDTR, (0, IDT, 0x7FF, 0))
            E.w32(IDT + 6 * 8, (8 << 16) | (EMU_RET & 0xFFFF)); E.w32(IDT + 6 * 8 + 4, (EMU_RET & 0xFFFF0000) | 0x8E00)
            E.call(S['crash_init'])
            E.w32(S['ptr_MmIsAddressValid'], EMU_STUB + 0xF730)
            E.stubs[EMU_STUB + 0xF730] = ('MmIsAddressValid', 1, lambda a: 1 if (0x10000 <= a[0] < 0x500000 or 0x80000000 <= a[0] < 0x81000000) else 0)
            E.w32(S['ptr_NtFlushBuffersFile'], EMU_STUB + 0xF740); E.stubs[EMU_STUB + 0xF740] = ('NtFlushBuffersFile', 2, None)
            E.w32(S['OCC_gov_tsc_us'], 733)
    def u32(s, name): return s.E.r32(s.S[name])
    def shoot(s):
        n0 = s.u32('g_shot_count'); s.E.call(s.S['take_screenshot']); return s.u32('g_shot_count') > n0
    def shots(s): return sorted(n for n in s.fs.names(SD))
    def line(s):       # the on-screen failure line (state 4)
        return s.E.mem(s.S['g_cap_text_done'], 120).decode('utf-16le').split('\0')[0] if s.u32('g_cap_state') == 4 else None
    def err(s): return s.E.r32(s.S['OCC_ss_err'])
    def put_shots(s, nums, occ=True, size=0):
        s.fs.mkdir(SD)
        for n in nums:
            s.fs.put(SD + '\\shot%04d.bmp' % n, b'x' * size)
            if occ: s.fs.put(SD + '\\occ%04d.bin' % n, b'o')
    def set_ini(s, val): s.E.w32(s.S['OCC_ss_shot_max'], val)


def bmp_ok(d): return len(d) == BMP and d[:2] == b'BM' and struct.unpack('<ii', d[18:26]) == (1280, -720) and struct.unpack('<I', d[2:6])[0] == BMP


print('== release: first shots in an empty folder')
b = Boot(); fs = b.fs
ok1 = b.shoot(); ok2 = b.shoot()
nm = b.shots()
check('two shots: shot0000.bmp + shot0001.bmp, valid BMPs, no .tmp', ok1 and ok2 and nm == ['shot0000.bmp', 'shot0001.bmp']
      and all(bmp_ok(fs.files[(SD + '\\' + n).lower()][1]) for n in nm), nm)
check('g_shot_last = 1, g_shot_next = 2, g_shot_count = 2', (b.u32('g_shot_last'), b.u32('g_shot_next'), b.u32('g_shot_count')) == (1, 2, 2))
check('folder scanned once (D:\\screenshots created by the scan)', b.E.r32(S_ := b.S['OCC_ss_scans']) == 1 and SD.lower() in fs.dirs)
check('every shot went through .tmp + rename', [r[1].rsplit('\\', 1)[1] for r in fs.renamed] == ['shot0000.bmp', 'shot0001.bmp'], str(fs.renamed))
check('no refusal line, no error', b.line() is None and b.err() == 0)
import re as _re_fatx
def fatx_ok(fs_):                                     # D-arch-80 / #290: every name the layer creates is a legal FATX name: 1..42 characters from a conservative set, whole path <= 250
    bad = [n for d in [SD] for n in fs_.names(d) if not (1 <= len(n) <= 42 and _re_fatx.fullmatch(r'[A-Za-z0-9_.-]+', n) and len(d + chr(92) + n) <= 250)]
    return not bad, bad
check('FATX rules: every name in the screenshots folder is 1..42 characters of [A-Za-z0-9_.-], path <= 250 (D-arch-80)', fatx_ok(fs)[0], fatx_ok(fs)[1])

print('== release: counter across reboots, wrap, collisions')
b = Boot(); b.put_shots(range(0, 5)); b.shoot()
check('five shots from an earlier boot (0..4): the new one is 0005 (does not restart at 0)', 'shot0005.bmp' in b.shots() and b.u32('g_shot_last') == 5, b.u32('g_shot_last'))
creates = [x for x in b.fs.log if x[0] == 'open' and x[2] == 2]
check('first shot of a boot: one FILE_CREATE (the .tmp), no probing of the existing names', len(creates) == 1, str(creates[:3]))
b = Boot(); b.put_shots([9998, 9999]); b.shoot()
check('9998, 9999 present: the next shot wraps to 0000', 'shot0000.bmp' in b.shots() and b.u32('g_shot_last') == 0 and b.u32('g_shot_next') == 1)
check('after the counter wrap the names are still legal FATX names (D-arch-80)', fatx_ok(b.fs)[0], fatx_ok(b.fs)[1])
b = Boot(); b.put_shots([9997, 9998, 9999, 0, 1]); b.shoot()
check('window 9997..0001: next is 0002 (gap after the newest)', b.u32('g_shot_last') == 2, b.u32('g_shot_last'))
b = Boot(); b.put_shots([0, 1, 2, 3, 5], occ=False); b.shoot()
check('a foreign shot0005.bmp beside 0..3: next 0006 (largest gap)', b.u32('g_shot_last') == 6, b.u32('g_shot_last'))
b = Boot(); b.put_shots([0, 1]); b.shoot()                                 # scan done, next = 2
b.fs.put(SD + '\\shot0003.tmp', b'foreign'); b.fs.put(SD + '\\shot0002.tmp', b'foreign')    # appear after the scan: FILE_CREATE collides
b.shoot()
check('a name taken after the scan (collision on .tmp): the next free number is used, the foreign files stay', b.u32('g_shot_last') == 4
      and b.fs.files[(SD + '\\shot0002.tmp').lower()][1] == b'foreign', b.u32('g_shot_last'))
b = Boot(); b.shoot(); n0 = b.u32('g_shot_next'); b.fs.put(SD + '\\shot0001.bmp', b'foreign')    # appears after the scan: the rename collides
r = b.shoot()
check('rename collision: no shot, no .tmp left, the foreign file untouched, error 3 + line', not r and b.err() == 3 and not any(n.endswith('.tmp') for n in b.shots())
      and b.fs.files[(SD + '\\shot0001.bmp').lower()][1] == b'foreign' and b.line() == 'SCREENSHOT FAILED: CANNOT CREATE FILE', (b.err(), b.line()))
r = b.shoot()
check('... and the next press lands on the next number', r and b.u32('g_shot_last') == 2, b.u32('g_shot_last'))
b = Boot(); b.put_shots([0, 1]); fs0 = b.fs
fs0.put(SD + '\\shot0002.tmp', b'cut'); fs0.put(SD + '\\occ0007.bin', b'orphan'); b.shoot()
check('leftovers of an earlier boot (a .tmp, an occ dump without its shot) are deleted at the scan', not any('0002.tmp' in n or 'occ0007' in n for n in b.shots()) and 'shot0002.bmp' in b.shots(), b.shots())

print('== release: the count limit (shot_max) and the entry cap')
b = Boot(); b.set_ini(5)
res = [b.shoot() for i in range(8)]
check('shot_max=5: 8 shots -> 5 files, the oldest 3 deleted, all valid', all(res) and b.shots() == ['shot%04d.bmp' % i for i in range(3, 8)]
      and all(bmp_ok(b.fs.files[(SD + '\\' + n).lower()][1]) for n in b.shots()), b.shots())
check('deletions counted (ss_del = 3), no line', b.u32('OCC_ss_del') == 3 and b.line() is None)
b = Boot(); b.set_ini(5); b.put_shots(range(10, 15)); b.shoot()
check('five shots + occ dumps at the limit: shot 0010 and its occ0010.bin go, the new shot lands', b.shots() == ['occ%04d.bin' % i for i in range(11, 15)] + ['shot%04d.bmp' % i for i in range(11, 16)], b.shots())
b = Boot(); b.set_ini(5); b.put_shots(range(0, 12)); b.shoot()
check('12 shots, limit 5 (changed down): at most 4 deleted per shot, the shot still lands', 'shot0012.bmp' in b.shots() and len([n for n in b.shots() if n.startswith('shot')]) == 9, len([n for n in b.shots() if n.startswith('shot')]))
b = Boot(); b.set_ini(1000); b.put_shots(range(0, 349)); b.fs.put(SD + '\\readme.txt', b'x')
check('349 shots + 349 occ + 1 foreign = 699 entries before', len(b.fs.names(SD)) == 699)
r = b.shoot(); n = len(b.fs.names(SD))
check('699 entries: one shot + occ deleted (the oldest), then the shot lands: 698 entries (+ .bmp)', r and 'shot0000.bmp' not in b.shots() and 'occ0000.bin' not in b.shots() and n == 698, n)
b = Boot(); b.set_ini(1000); b.fs.mkdir(SD)
for i in range(700): b.fs.put(SD + '\\f%04d.dat' % i)
r = b.shoot()
check('700 foreign entries, nothing of ours to delete: refused (limit), no file, no .tmp, line FOLDER LIMIT', not r and b.err() == 2 and len(b.fs.names(SD)) == 700 and b.line() == 'SCREENSHOT FAILED: FOLDER LIMIT', (b.err(), b.line()))
b = Boot(); b.set_ini(1000); b.fs.mkdir(SD)
for i in range(5000 if False else 4096): b.fs.put(SD + '\\f%04d.dat' % i)
b.fs.files.update({k: v for k, v in list(b.fs.files.items())})
r = b.shoot()
check('4096 entries (the FATX limit): scan bounded (<= 12 directory calls of a 64 KB buffer), refused cleanly', not r and b.err() == 2 and b.fs.qdir_calls <= 12 and b.E.r32(b.S['OCC_ss_nent0']) <= 4101, (b.fs.qdir_calls, b.E.r32(b.S['OCC_ss_nent0'])))
b = Boot(); b.put_shots(range(0, 300), size=0)
b.set_ini(1000); b.fs.names(SD)
for i in range(300, 340): b.fs.put(SD + '\\z%04d.dat' % i)
q0 = b.fs.qdir_calls; n_ent = len(b.fs.names(SD)); b.shoot()
check('first shot of a boot in a %d-entry folder: %d directory calls (<= entries / 50 + 10), 1 FILE_CREATE' % (n_ent, b.fs.qdir_calls - q0),
      b.fs.qdir_calls - q0 <= n_ent // 50 + 10 and len([x for x in b.fs.log if x[0] == 'open' and x[2] == 2]) == 1)
q1 = b.fs.qdir_calls; b.shoot(); b.shoot()
check('later shots do not scan again (0 directory calls)', b.fs.qdir_calls == q1 and b.E.r32(b.S['OCC_ss_scans']) == 1)

print('== release: refused delete (open elsewhere), full drive')
b = Boot(); b.set_ini(3); b.put_shots([0, 1, 2]); b.fs.locked.add((SD + '\\shot0000.bmp').lower()); r = b.shoot()
check('limit reached and the oldest is open elsewhere: the next oldest (0001) is deleted, the shot lands', r and 'shot0000.bmp' in b.shots() and 'shot0001.bmp' not in b.shots(), b.shots())
b = Boot(); b.put_shots([0, 1, 2], size=BMP); b.fs.set_free(FLOOR + BMP + 0x20000 - CLUSTER * 3)    # short by a little: one shot must go
r = b.shoot()
check('drive short by a few clusters: the oldest shot (+ occ) is deleted, the shot lands, floor kept', r and 'shot0000.bmp' not in b.shots() and 'shot0001.bmp' in b.shots() and b.fs.free() >= FLOOR - 0x20000, (b.shots(), b.fs.free() >> 20))
b = Boot(); b.put_shots(range(0, 6), size=BMP); per = (BMP + CLUSTER - 1) // CLUSTER * CLUSTER + CLUSTER      # a shot + its occ dump on disk
b.fs.set_free(FLOOR + BMP + 0x20000 - 2 * per - 1)                                                       # short by two shots and a byte: three go
r = b.shoot(); left = [n for n in b.shots() if n.startswith('shot')]
check('drive short by 2 shots + 1 byte: the 3 oldest are deleted one by one, then it fits', r and left == ['shot%04d.bmp' % i for i in (3, 4, 5, 6)], left)
b = Boot(); b.put_shots([0, 1], size=BMP); b.fs.put('\\??\\D:\\bigfile.bin', b'x' * 1024); b.fs.set_free(0)
r = b.shoot()
check('full drive, shots deleted but still no room: no .bmp, no .tmp, ss_err 1 (FULL), line DISK FULL', not r and b.err() == 1 and not any(n.endswith('.tmp') for n in b.shots())
      and b.line() == 'SCREENSHOT FAILED: DISK FULL', (b.err(), b.line(), b.shots()))
b = Boot(); b.fs.mkdir(SD); b.fs.set_free(0); r = b.shoot()
check('full drive, nothing to delete: refused with DISK FULL, no file', not r and b.err() == 1 and b.shots() == [] and b.line() == 'SCREENSHOT FAILED: DISK FULL')
check('breadcrumb: BC_SHOT v2 = 0x11 (0x10 + disk full)', any(b.E.r32(b.S['g_bc'] + i * 16 + 4) == 6 and b.E.r32(b.S['g_bc'] + i * 16 + 12) == 0x11 for i in range(32)))
b.fs.set_free(1 << 30); b.E.w32(b.S['g_cap_state'], 0); r = b.shoot()
check('space back: the next press works (and the 3.7 MB is within the free space)', r and len(b.shots()) == 1)

print('== release: failure mid-write')
b = Boot(); b.shoot(); b.shoot()
b.fs.fail_after[(SD + '\\shot0002.tmp').lower()] = int(BMP * 0.6); c0, nx0 = b.u32('g_shot_count'), b.u32('g_shot_next')
r = b.shoot()
check('write fails at 60%: no shot, no .bmp, no .tmp left, counter unchanged', not r and b.shots() == ['shot0000.bmp', 'shot0001.bmp'] and b.u32('g_shot_next') == nx0 and b.u32('g_shot_count') == c0 and b.err() == 4, (b.shots(), b.err()))
check('... on-screen line WRITE ERROR, 2 s (60 ticks), input not swallowed', b.line() == 'SCREENSHOT FAILED: WRITE ERROR' and b.u32('g_cap_timeout') == 60)
check('... the folder entry count is back (no leaked entry)', b.E.r32(b.S['OCC_ss_nent0']) == 2 * 1 + 0 or b.E.r32(b.S['OCC_ss_nent0']) == 2, b.E.r32(b.S['OCC_ss_nent0']))
b.fs.fail_after.clear(); b.E.w32(b.S['g_cap_state'], 0); r = b.shoot()
check('failure cleared: the next shot reuses number 0002 and is complete', r and b.u32('g_shot_last') == 2 and bmp_ok(b.fs.files[(SD + '\\shot0002.bmp').lower()][1]))
b = Boot(); b.shoot(); b.fs.fail_rename = True; r = b.shoot()
check('rename fails: no shot, the .tmp is deleted', not r and b.err() == 3 and b.shots() == ['shot0000.bmp'], b.shots())
b = Boot(); b.fs.fail_create['.tmp'] = 0xC000007F; r = b.shoot()
check('creating the .tmp fails (disk full / entry limit status): refused cleanly', not r and b.err() == 3 and b.shots() == [])
print('   line while a key capture is shown stays: ', end='')
b = Boot(); b.E.w32(b.S['g_cap_state'], 3); b.fs.mkdir(SD); b.fs.set_free(0); b.shoot(); print(b.u32('g_cap_state'))

print('== release: the failure line is a 2 s notice that swallows no input')
b = Boot(); b.fs.mkdir(SD); b.fs.set_free(0); b.shoot()
P = 0x276A5C + 0x28 * 2
b.mu.mem_write(P, b'\x00' * 0x28); b.mu.mem_write(P + 0x10, b'\x07'); b.E.stubs[0x0E3750] = ('input_update', 0, None)
b.E.call(b.S['input_update_hook'])
check('state 4: Halo pad state left as is while the line shows', b.mu.mem_read(P + 0x10, 1)[0] == 7 and b.u32('g_cap_state') == 4)
for i in range(59): b.E.call(b.S['input_update_hook'])
check('line over after 60 ticks (state 0)', b.u32('g_cap_state') == 0)
b.fs.set_free(1 << 30)
b.mu.mem_write(P + 0x14, b'\x05'); b.mu.mem_write(P + 0x1D, b'\x01'); b.E.call(b.S['dbg_present_tick'])
check('combo pressed after the line: the shot is taken', b.u32('g_shot_count') == 1)

print('== release: zero cost per frame')
b = Boot(); ss_calls = []
fn = [b.S[k] for k in ('OCC_ss_shot_begin', 'OCC_ss_shot_end', 'OCC_ss_occ_note', 'OCC_ss_unlink', 'OCC_ss_space') + (('OCC_ss_bug_new', 'OCC_ss_boot') if PT else ())]
b.mu.hook_add(UC_HOOK_CODE, lambda uc, addr, size, ud: ss_calls.append(addr) if addr in fn else None)
cnt = [0]; b.mu.hook_add(UC_HOOK_CODE, lambda uc, addr, size, ud: cnt.__setitem__(0, cnt[0] + 1))
for i in range(5): b.E.call(b.S['dbg_present_tick'])
check('idle frames (no press): no call into the screenshot / snapshot code (%d instructions per frame, hooks included)' % (cnt[0] // 5), not ss_calls)

print('== release: ini keys shot_max / bug_max')
b = Boot(); b.fs.mkdir('\\??\\D:\\x'); ini = '\\??\\D:\\halo_hd.ini'
b.fs.put(ini, b'res_menu=4\r\nshot_max=7\r\nscreenshot_custom=0\r\n')
b.E.call(b.S['ini_load']); a = b.u32('OCC_ss_shot_max')
b.fs.put(ini, b'shot_max=0\r\n'); b.E.w32(b.S['OCC_ss_shot_max'], 250); b.E.call(b.S['ini_load']); z = b.u32('OCC_ss_shot_max')
b.fs.put(ini, b'shot_max=123456\r\n'); b.E.call(b.S['ini_load']); big = b.u32('OCC_ss_shot_max')
b.fs.put(ini, b'shot_max=abc\r\n'); b.E.call(b.S['ini_load']); abc = b.u32('OCC_ss_shot_max')
check('shot_max=7 read; 0, 123456 and text rejected (default 250 kept)', (a, z, big, abc) == (7, 250, 250, 250), (a, z, big, abc))
b.E.w32(b.S['OCC_ss_shot_max'], 321); b.E.w32(b.S['g_ini_dirty'], 1); b.E.call(b.S['dbg_present_tick'])
txt = b.fs.files[ini.lower()][1].decode()
check('ini_save keeps it (shot_max=321 written)', 'shot_max=321' in txt, [l for l in txt.splitlines() if 'max' in l])
if PT:
    b.fs.put(ini, b'bug_max=9\r\n'); b.E.call(b.S['ini_load'])
    check('playtest: bug_max=9 read and saved', b.u32('OCC_ss_bug_max') == 9 and 'bug_max=9' in (b.E.w32(b.S['g_ini_dirty'], 1) or b.E.call(b.S['dbg_present_tick']) or b.fs.files[ini.lower()][1].decode()))

print('== release: occ dump next to the shot (FULL stats)')
b = Boot(); b.E.w32(b.S['OCC_occ_rec_on'], 1); b.E.w32(b.S['OCC_occ_zb'], 0x80C80000)
b.shoot()
od = b.fs.files.get((SD + '\\occ0000.bin').lower())
check('occ0000.bin written with the shot (named from g_shot_last), counted in the entries', od is not None and len(od[1]) >= 200 + 256 * 144 * 2 and b.E.r32(b.S['OCC_ss_nent0']) == 2, (od and len(od[1]), b.E.r32(b.S['OCC_ss_nent0'])))
b.fs.fail_after[(SD + '\\occ0001.bin').lower()] = 1000; b.shoot()
check('occ write fails: the partial occ0001.bin is deleted, the shot stays', 'occ0001.bin' not in b.shots() and 'shot0001.bmp' in b.shots() and b.E.r32(b.S['OCC_ss_nent0']) == 3, (b.shots(), b.E.r32(b.S['OCC_ss_nent0'])))

if 'OCC_ss_poll' in _syms:
    print('== telem: the hw.py `shots prune keep=N` mailbox (ss_prune_keep)')
    b = Boot(); b.put_shots(range(0, 12)); b.E.call(b.S['OCC_ss_poll'])
    check('idle (0xFFFFFFFF): nothing happens, no scan', b.u32('OCC_ss_scans') == 0 and b.u32('OCC_ss_prune_done') == 0)
    b.E.w32(b.S['OCC_ss_prune_keep'], 3); n = 0
    while b.u32('OCC_ss_prune_keep') != 0xFFFFFFFF and n < 10: b.E.call(b.S['OCC_ss_poll']); n += 1
    left = [x for x in b.shots() if x.startswith('shot')]
    check('prune keep=3: the oldest 9 shots and their occ dumps deleted, a few per Present (8 + 1), done flag, mailbox idle again',
          left == ['shot0009.bmp', 'shot0010.bmp', 'shot0011.bmp'] and [x for x in b.shots() if x.startswith('occ')] == ['occ0009.bin', 'occ0010.bin', 'occ0011.bin'] and n == 2 and b.u32('OCC_ss_prune_done') == 1, (left, n))
    b.E.w32(b.S['OCC_ss_prune_keep'], 50); b.E.call(b.S['OCC_ss_poll'])
    check('keep above the count: nothing deleted, completes at once', len([x for x in b.shots() if x.startswith('shot')]) == 3 and b.u32('OCC_ss_prune_keep') == 0xFFFFFFFF)

if PT:
    print('== playtest: bug snapshots (D:\\bugs)')
    def snap(b): b.E.call(b.S['pt_snapshot']); return b.u32('g_pt_num')
    def folders(b): return sorted(n for n, d, _ in b.fs.children(BD) if d)
    def notice(b): return b.E.mem(b.S['g_pt_ntext'], 160).decode('utf-16le').split('\0')[0]
    b = Boot(); n1 = snap(b); n2 = snap(b)
    check('two snapshots: folders 0000, 0001 with screen.bmp + state.txt (not in gameplay: no core.bin), counter continues',
          (n1, n2) == (0, 1) and folders(b) == ['0000', '0001'] and bmp_ok(b.fs.files[(BD + '\\0000\\screen.bmp').lower()][1]) and b.u32('g_pt_next') == 2, folders(b))
    check('folder D:\\bugs scanned once', b.E.r32(b.S['OCC_ss_scans']) == 1 and not any(x[0] == 'open' and x[2] == 2 and x[1].endswith('.bmp') for x in b.fs.log))
    b = Boot(); b.fs.mkdir(BD)
    for i in (3, 4): b.fs.mkdir(BD + '\\%04d' % i); b.fs.put(BD + '\\%04d\\state.txt' % i, b'old')
    b.fs.mkdir(BD + '\\crash_0005'); b.fs.put(BD + '\\crash_0005\\crash.txt', b'crash'); b.fs.put(BD + '\\last_state.txt', b'x')
    check('reboot: numbers continue after 0003, 0004, crash_0005 (0006)', snap(b) == 6, b.u32('g_pt_num'))
    b = Boot(); b.fs.mkdir(BD); b.E.w32(b.S['OCC_ss_bug_max'], 2)
    b.fs.mkdir(BD + '\\crash_0000'); b.fs.put(BD + '\\crash_0000\\crash.txt', b'crash')
    for i in (1, 2): b.fs.mkdir(BD + '\\%04d' % i); b.fs.put(BD + '\\%04d\\screen.bmp' % i, b'x'); b.fs.put(BD + '\\%04d\\core.bin' % i, b'y'); b.fs.put(BD + '\\%04d\\state.txt' % i, b'z')
    n = snap(b)
    check('bug_max=2 at the limit: the oldest snapshot (0001, all three files) deleted, crash_0000 kept, 0003 saved', n == 3 and folders(b) == ['0002', '0003', 'crash_0000'] and
          (BD + '\\crash_0000\\crash.txt').lower() in b.fs.files, folders(b))
    check('notice says the oldest was deleted', 'OLDEST DELETED' in notice(b), notice(b))
    n = snap(b)
    check('again: 0002 deleted, 0004 saved; the crash folder still there', n == 4 and folders(b) == ['0003', '0004', 'crash_0000'], folders(b))
    b = Boot(); b.fs.mkdir(BD); b.E.w32(b.S['OCC_ss_bug_max'], 1)
    b.fs.mkdir(BD + '\\crash_0000'); b.fs.put(BD + '\\crash_0000\\crash.txt', b'crash')
    n = snap(b); n2 = snap(b)
    check('only crash folders + bug_max=1: snapshots replace each other, the crash folder is never deleted', folders(b) == ['0002', 'crash_0000'] and (n, n2) == (1, 2), folders(b))
    b = Boot(); b.fs.mkdir(BD); b.fs.put('\\??\\D:\\ballast.bin', b'x' * 1024); b.fs.set_free(0)
    n = snap(b)
    check('full drive, nothing to delete: no folder, refused (disk full), notice BUG SNAPSHOT FAILED: DISK FULL, no state', n == 0xFFFFFFFF or b.u32('g_pt_num') == 0xFFFFFFFF and folders(b) == []
          and notice(b) == 'BUG SNAPSHOT FAILED: DISK FULL' and b.err() == 1, (folders(b), notice(b), b.err()))
    b = Boot(); b.fs.mkdir(BD)
    for i in range(3): b.fs.mkdir(BD + '\\%04d' % i); b.fs.put(BD + '\\%04d\\screen.bmp' % i, b'x' * BMP); b.fs.put(BD + '\\%04d\\core.bin' % i, b'y' * 0x345000)
    b.fs.set_free(FLOOR + BMP + 0x345000 + 0x10054 - 2 * CLUSTER)
    n = snap(b)
    check('drive short by two clusters: the oldest snapshot deleted for room, the new one saved', n == 3 and '0000' not in folders(b) and '0001' in folders(b), folders(b))
    b = Boot(); b.fs.mkdir(BD)
    for i in range(700): b.fs.put(BD + '\\j%04d.txt' % i)
    snap(b)
    check('700 entries and nothing of ours: refused (folder limit)', b.u32('g_pt_num') == 0xFFFFFFFF and notice(b) == 'BUG SNAPSHOT FAILED: FOLDER LIMIT', notice(b))
    # crash folder: needs only a name, shares the counter, is created even on a full drive
    REC, CTX, PTRS, STK = 0x80E00000, 0x80E00100, 0x80E00400, 0x80E10000
    def crash(b):
        E = b.E
        E.w32(REC, 0xC0000005); E.w32(REC + 0xC, 0x3B6123); E.w32(REC + 0x14, 0); E.w32(REC + 0x18, 0xDEAD0000)
        for i, r in enumerate([0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x3B6123, 0x8, 0x10246, STK, 0x10]): E.w32(CTX + 0x208 + 4 * i, r)
        E.w32(PTRS, REC); E.w32(PTRS + 4, CTX); E.call(b.S['crash_filter'], args=(PTRS,))
    b = Boot(); b.fs.mkdir(BD); snap(b); crash(b)
    cf = [n for n in folders(b) if n.startswith('crash_')]
    check('crash after snapshot 0000: crash_0001 with crash.txt + state.txt + the screenshot', cf == ['crash_0001'] and b.fs.names(BD + '\\crash_0001') == ['crash.txt', 'screen.bmp', 'state.txt'], (cf, b.fs.names(BD + '\\crash_0001') if cf else None))
    b = Boot(); b.fs.mkdir(BD); b.fs.set_free(2 << 20); crash(b)
    check('crash with 2 MiB free: crash.txt + state.txt written, only the screenshot skipped', b.fs.names(BD + '\\crash_0000') == ['crash.txt', 'state.txt'] and b.u32('g_pt_crshot_skip') >= 1, b.fs.names(BD + '\\crash_0000'))
    b = Boot(); b.fs.mkdir(BD); b.fs.put('\\??\\D:\\ballast.bin', b'x' * 1024); b.fs.set_free(0); crash(b)
    check('crash on a completely full drive: the filter returns (no hang, no exception)', True)

print()
print('ALL OK' if not fails else 'FAILED: %s' % ', '.join(fails))
sys.exit(1 if fails else 0)
