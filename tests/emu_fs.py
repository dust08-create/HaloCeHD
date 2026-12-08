#!/usr/bin/env python3
"""task 033 stage B: the release-side file paths on a simulated FATX volume (tests/fatx_sim.py): the ini (D:\\halo_hd.ini) and the crash /
debug log (D:\\crash.log, D:\\debug.log), plus the stage A follow-ups (BACKLOG 10). The SEAM cache on Z: was tested in emu_gpu.py (deleted, D-proc-116;
the Z: cache is proven on the console).

ini: missing -> defaults; saved in place at a fixed 4000 bytes with a crc32 trailer, never truncated (FILE_OPEN_IF, no OVERWRITE_IF);
every key bounded (a value that is not 1..9 digits is ignored: `res=abc` is not read as 0, a number cannot wrap); a file cut at every
byte offset, a 5 KB file, binary garbage, a legacy file without the trailer, a torn in-place write (bad trailer) -> a valid prefix of
keys or the defaults, never a fault; a full drive keeps the old file (no new cluster is needed), a missing file on a full drive writes
nothing and shows "SETTINGS NOT SAVED" once; a failed write leaves no file this call created.
crash log (task 077): ONE preallocated 64 KB file of 4 x 16 KB slots, each slot rewritten in place with the marker line INCOMPLETE -> OK len crc
seq, a 64-byte header at the tail of slot 0 naming the newest slot; the last 4 crashes are kept (the 5th replaces the oldest), an old
single-slot file is migrated (its crash stays in slot 0), a torn / stale header does not matter (the markers are scanned), a full drive
retains older crashes on failed writes, a cut write leaves INCOMPLETE, no file call at all when one was in flight (fx_busy), the
filter re-enters; the busy flag is balanced after every call. debug.log: the same four-slot 64 KB history.
follow-ups: crash screenshot respects the 64 MiB floor (playtest), the boot scan deletes at most 32 leftovers.
usage: emu_fs.py build.xbe build.map"""
import sys, struct, os, re, zlib
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools')); sys.path.insert(0, os.path.dirname(__file__))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
from fatx_sim import Fatx, CLUSTER
XBE, MAP = sys.argv[1], sys.argv[2]
fails = []
def check(name, ok, info=''):
    print('  %-84s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
_syms = {}
for _l in open(os.path.splitext(MAP)[0] + '.syms'):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: _syms[_m.group(1)] = int(_m.group(2), 16)
INI = '\\??\\d:\\halo_hd.ini'; CRASH = '\\??\\d:\\crash.log'; DEBUG = '\\??\\d:\\debug.log'
PT = False; TELEM = False
BODY, SIZE = 4000 - 14, 4000


class Boot:
    def __init__(s):
        s.E = E = Emu(XBE, MAP); s.S = S = E.S; S.update(_syms); mu = s.mu = E.mu
        global PT, TELEM
        PT = 'pt_snapshot' in S; TELEM = 'OCC_telem_pc_mac_ok' in S
        E.call(S['apply_static_patches']); E.call(S['res_boot_init'])
        s.fs = fs = Fatx(E); fs.hook_asm(S)
        s.pool = [0x80A00000]
        def exalloc(a): p = s.pool[0]; s.pool[0] += (a[0] + 0xFFFF) & ~0xFFFF; return p
        E.w32(0x1D66A0, EMU_STUB + 0xF500); E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, exalloc)
        E.w32(S['g_crash_buf'], 0x80D00000)
        E.w32(S['ptr_MmIsAddressValid'], EMU_STUB + 0xF730)
        E.stubs[EMU_STUB + 0xF730] = ('MmIsAddressValid', 1, lambda a: 1 if 0x80000000 <= a[0] < 0x81000000 or 0x10000 <= a[0] < 0x445000 else 0)
        s.E.w32(0x1D6680, 0x80B00000); E.w32(0x80B00000, 100000)
    def u32(s, n): return s.E.r32(s.S[n])
    def f(s, p): return bytes(s.fs.files[p][1]) if p in s.fs.files else None
    def busy(s): return s.u32('OCC_fx_busy')
    def line(s):
        return s.E.mem(s.S['g_cap_text_done'], 120).decode('utf-16le').split('\0')[0] if s.u32('g_cap_state') == 4 else None
    def val(s, n): return s.E.mem(s.S[n], 1)[0]
    def setv(s, n, v): s.E.mu.mem_write(s.S[n], bytes([v]))
    def save(s): s.E.call(s.S['ini_save'])
    def load(s): s.E.w32(s.S['g_ini_loaded'], 0); s.E.call(s.S['ini_load'])


def prefix_ok(b):                                     # every option byte in the menu's range after a load (the lists are small)
    return all(b.val(n) < 16 for n in ('set_res_menu', 'set_res_sp', 'set_res_mp', 'set_msaa_menu', 'set_msaa_sp', 'set_msaa_mp', 'set_filter', 'set_stats', 'set_shot'))


print('== ini: missing, saved in place, loaded back')
b = Boot(); fs = b.fs
b.load()
check('no ini: the defaults stay, nothing loaded, state 0, no fault', b.u32('g_ini_loaded') == 0 and b.u32('OCC_fx_ini_state') == 0 and b.busy() == 0)
b.setv('set_filter', 1); b.setv('set_stats', 2); b.setv('set_dyn_menu', 1); b.E.w32(b.S['g_dyn_test'], 1); b.save()
ini = b.f(INI)
check('first save: the file exists at the fixed size 4000, ends with "sum=XXXXXXXX\\r\\n" = crc32 of the 3986 bytes before',
      ini is not None and len(ini) == SIZE and ini[BODY:BODY + 4] == b'sum=' and ini[-2:] == b'\r\n'
      and int(ini[BODY + 4:BODY + 12], 16) == zlib.crc32(ini[:BODY]) & 0xFFFFFFFF, None if ini is None else (len(ini), ini[BODY:]))
check('the text is the same key=value lines (list indices), padded with spaces, ASCII only', ini.startswith(b'; Halo HD mod settings') and b'; GEAA contrast default: HIER (all builds)\r\n' in ini and b'wide_filter=1\r\n' in ini
      and b'; AA: 9=GEAA (Geometric Edge AA)\r\n' in ini and b'SEAM' not in ini and b'debug_stats=2\r\n' in ini and b'dyn_test=1\r\n' in ini and b'dynres_menu=1\r\n' in ini and ini[:BODY].rstrip(b' ').endswith(b'\r\n') and all(c < 128 for c in ini), ini[:60])
opens = [x for x in fs.log if x[0] == 'open' and x[1].lower() == INI]
check('written with FILE_OPEN_IF (3), never OVERWRITE_IF (5): the file is not truncated first', [x[2] for x in opens] == [3], opens)
check('flushed, handle closed, busy flag balanced, counters', fs.flushes >= 1 and b.busy() == 0 and b.u32('OCC_fx_ini_saves') == 1 and b.u32('OCC_fx_ini_fail') == 0 and b.line() is None)
b.setv('set_filter', 0); b.setv('set_stats', 0); b.setv('set_dyn_menu', 0); b.E.w32(b.S['g_dyn_test'], 0); b.load()
check('load: the trailer is ok (state 1), the settings are back (DYNAMIC RES (MENU) too, #514)', b.u32('OCC_fx_ini_state') == 1 and b.val('set_filter') == 1 and b.val('set_stats') == 2 and b.val('set_dyn_menu') == 1
      and b.u32('g_dyn_test') == 1, (b.u32('OCC_fx_ini_state'), b.val('set_filter'), b.val('set_stats')))
b.setv('set_filter', 0); fs.log.clear(); fs.created.clear(); b.save()
check('second save: same file, same size, no create, no OVERWRITE_IF, no new cluster', len(b.f(INI)) == SIZE and [x[2] for x in fs.log if x[0] == 'open'] == [3]
      and not fs.created, fs.created)

# task 136a: a live HW-job / PC slow-down must never become a boot setting.
if TELEM:
    print('== ini: cpu_slow is a dev-only boot override, dropped on save')
    for text, boot_pm, live_pm in ((b'wide_filter=1\r\n', 1000, 1910),
                                   (b'cpu_slow=191\r\nwide_filter=1\r\n', 1910, 2500)):
        slow = Boot(); slow.fs.put(INI, text); slow.load()
        check('136a cpu_slow: boot reads %d per mille (1000 = default off)' % boot_pm,
              slow.u32('g_slow_pm') == boot_pm, slow.u32('g_slow_pm'))
        slow.E.w32(slow.S['g_slow_pm'], live_pm); slow.save(); saved = slow.f(INI)
        check('136a cpu_slow: live %d save drops the key, including any explicit boot line' % live_pm,
              saved is not None and b'cpu_slow=' not in saved and b'wide_filter=1\r\n' in saved)
        check('136a cpu_slow: save leaves the live %d slow-down active' % live_pm,
              slow.u32('g_slow_pm') == live_pm, slow.u32('g_slow_pm'))
        reboot = Boot(); reboot.fs.put(INI, saved); reboot.load()
        check('136a cpu_slow: next boot is off after live %d, ordinary settings still load' % live_pm,
              reboot.u32('g_slow_pm') == 1000 and reboot.val('set_filter') == 1 and reboot.u32('OCC_fx_ini_state') == 1)

print('== ini: a full drive, a failure mid-write, a read-only drive')
b = Boot(); fs = b.fs
b.setv('set_stats', 2); b.save(); good = b.f(INI)
fs.set_free(0); b.setv('set_stats', 1); b.save()
check('full drive, ini present (one cluster): saved in place - the file needs no new space', b.f(INI) != good and len(b.f(INI)) == SIZE and b.u32('OCC_fx_ini_fail') == 0 and b.line() is None)
b = Boot(); fs = b.fs; fs.set_free(0)
b.setv('set_stats', 2); b.save()
check('full drive, no ini yet: nothing written, no file left, the settings stay in RAM, line "SETTINGS NOT SAVED"',
      INI not in fs.files and b.val('set_stats') == 2 and b.line() == 'SETTINGS NOT SAVED' and b.u32('OCC_fx_ini_fail') == 1 and b.busy() == 0, (INI in fs.files, b.line()))
b.E.w32(b.S['g_cap_state'], 0); b.save()
check('the notice shows once per boot (a second failure is silent)', b.line() is None and b.u32('OCC_fx_ini_fail') == 2)
b = Boot(); fs = b.fs
b.setv('set_stats', 2); b.save(); old = b.f(INI)
fs.cut['halo_hd.ini'] = 1; fs.cutn.clear(); b.setv('set_stats', 1); b.save()
check('write cut at the first write: the old ini is intact (nothing was truncated), notice shown', b.f(INI) == old and b.line() == 'SETTINGS NOT SAVED', b.line())
fs.cut.clear(); fs.cutn.clear(); fs.fail_after[INI] = 1500; b.E.w32(b.S['g_cap_state'], 0); b.setv('set_stats', 0); b.save(); torn = b.f(INI)
check('write cut at 1500 bytes (torn in place): the file is 1500 new bytes + the old tail, size unchanged', len(torn) == SIZE and torn != old and torn[1500:] == old[1500:], len(torn))
b.setv('set_stats', 2); b.setv('set_stats', 2); b.load()
check('load of the torn file: bad trailer (state 2), every key still bounded, no fault', b.u32('OCC_fx_ini_state') == 2 and prefix_ok(b) and b.busy() == 0, b.u32('OCC_fx_ini_state'))
fs.fail_after.clear()
b = Boot(); fs = b.fs; fs.ro.add('d')
b.setv('set_stats', 2); b.save()
check('read-only volume (no file): not saved, no crash, notice, RAM settings kept', INI not in fs.files and b.val('set_stats') == 2 and b.line() == 'SETTINGS NOT SAVED')

print('== ini: corrupt, partial, legacy, out-of-range')
b = Boot(); fs = b.fs
b.setv('set_filter', 1); b.setv('set_stats', 2); b.save(); full = b.f(INI)
bad = 0; worst = None
for n in list(range(0, 300, 1)) + list(range(300, len(full), 37)) + [len(full) - 1]:
    fs.put(INI, full[:n]); b.setv('set_filter', 0); b.setv('set_stats', 0)
    try: b.load()
    except Exception as e: bad += 1; worst = (n, repr(e)[:60]); break
    if not prefix_ok(b) or b.val('set_filter') not in (0, 1) or b.val('set_stats') not in (0, 2): bad += 1; worst = (n, b.val('set_filter'), b.val('set_stats'))
check('the saved ini cut at every byte offset (0..300) and every 37th after: never a fault, only valid values (own or default)', not bad, worst)
fs.put(INI, full[:1300]); b.setv('set_filter', 0); b.load()
check('a cut inside the padding (all keys present): the keys are read, state 2 (no trailer)', b.val('set_filter') == 1 and b.u32('OCC_fx_ini_state') == 2)
fs.put(INI, b'; legacy\r\nwide_filter=1\r\ndebug_stats=2'); b.setv('set_filter', 0); b.setv('set_stats', 0); b.setv('set_dyn_menu', 0); b.load()
check('legacy / hand-edited file (no trailer, last line without a newline): parsed key by key; no dynres_menu key = OFF (#514)', b.val('set_filter') == 1 and b.val('set_stats') == 2 and b.val('set_dyn_menu') == 0 and b.u32('OCC_fx_ini_state') == 2)
b.setv('set_filter', 0); b.setv('set_stats', 2); b.save(); sv = b.f(INI)
fs.put(INI, sv + b'wide_filter=1\r\n' + b'; stale\r\n' * 5); b.setv('set_filter', 1); b.load()
check('review F1: a valid trailer ends the text: stale bytes after 4000 (an older, longer file) never override the saved value', b.u32('OCC_fx_ini_state') == 1 and b.val('set_filter') == 0 and b.val('set_stats') == 2, (b.u32('OCC_fx_ini_state'), b.val('set_filter')))
big = (b'wide_filter=1\r\n' + b'; pad\r\n' * 1000)
fs.put(INI, big); b.setv('set_filter', 0); b.load()
check('a 7 KB file: the first 4095 bytes are read, no overrun', b.val('set_filter') == 1 and len(big) > 4095)
fs.put(INI, b'wide_filter=1\r\n' + b'debug_stats=1\r\n' * 600 + b'dyn_test=1\r\n')
b.E.w32(b.S['g_dyn_test'], 0); b.load()
check('a key beyond the 4095-byte limit is not read (dyn_test=1 after 5 KB of lines)', b.u32('g_dyn_test') == 0)
rnd = bytes((i * 131 + (i >> 3) * 7 + 13) & 0xFF for i in range(5000))
fs.put(INI, rnd); b.setv('set_filter', 1); b.setv('set_stats', 2); b.load()
check('5000 bytes of binary garbage: no fault, the settings unchanged', prefix_ok(b) and b.val('set_filter') == 1 and b.val('set_stats') == 2)
fs.put(INI, b'\0' * 4000); b.load()
check('4000 NUL bytes: nothing parsed, no fault', prefix_ok(b) and b.val('set_filter') == 1)
for txt, what in ((b'debug_stats=abc\r\n', 'a word is not 0'), (b'debug_stats=\r\n', 'an empty value'), (b'debug_stats=99999999999\r\n', '11 digits cannot wrap'),
                  (b'debug_stats=4294967298\r\n', '10 digits (would wrap to 2)'), (b'debug_stats=2x\r\n', 'trailing junk'), (b'=2\r\n', 'no key'), (b'debug_stats 2\r\n', 'no ='),
                  (b'debug_stats=-1\r\n', 'a sign'), (b'debug_stats=9\r\n', 'out of the list (4 entries)'), (b'DEBUG_STATS=2\r\n', 'wrong case (keys are exact)')):
    fs.put(INI, txt); b.setv('set_stats', 1); b.load()
    check('value check: %s -> the setting stays 1' % what, b.val('set_stats') == 1, b.val('set_stats'))
fs.put(INI, b'debug_stats=2 ; comment\r\n'); b.setv('set_stats', 1); b.load()
check('value followed by a space and a comment is read', b.val('set_stats') == 2)
fs.put(INI, b'frame_pacing=1\r\nframe_pacing=0\r\nvsyn3_menu=2\r\nfps_menu=1\r\n')
b.load(); b.save(); saved154 = b.f(INI)
check('154: obsolete pacing ini lines ignored and not saved; vsync/fps settings still round-trip',
      b.val('set_vsync_menu') == 2 and b.val('set_fps_menu') == 1 and b'frame_pacing=' not in saved154
      and b'vsyn3_menu=2\r\n' in saved154 and b'fps_menu=1\r\n' in saved154)
# #288 / D-arch-77: no V-sync OFF. An older ini's vsync_* line (0 OFF 1 ON 2 SOFT 3 ADAPTIVE) goes through the real fx_ini_load + the asm ini_load:
# OFF loads as ON, the rest keep their choice (list positions 0 ON / 1 SOFT / 2 ADAPTIVE); the next save writes the vsyn3_* keys only.
fs.put(INI, b'vsync_menu=0\r\nvsync_sp=3\r\nvsync_mp=2\r\n')
for k in ('set_vsync_menu', 'set_vsync_sp', 'set_vsync_mp'): b.setv(k, 1)
b.load(); b.save(); saved288 = b.f(INI)
got288 = (b.val('set_vsync_menu'), b.val('set_vsync_sp'), b.val('set_vsync_mp'))
check('288: an old ini vsync_menu=0 (OFF) loads as ON; vsync_sp=3 (ADAPTIVE) as 2; vsync_mp=2 (SOFT) as 1', got288 == (0, 2, 1), got288)
check('288: the save writes vsyn3_* and no vsync_* line',
      b'vsyn3_menu=0\r\n' in saved288 and b'vsyn3_sp=2\r\n' in saved288 and b'vsyn3_mp=1\r\n' in saved288 and b'vsync_' not in saved288)
fs.put(INI, b'vsync_sp=4\r\n'); b.setv('set_vsync_sp', 0); b.load()
check('288: an old value past ADAPTIVE (4) is dropped by the list clamp: the row stays as it was', b.val('set_vsync_sp') == 0)
fs.put(INI, b'debug_log=1\r\nshot_max=7\r\n'); b.E.w32(b.S['g_debug_log'], 0); b.E.w32(b.S['OCC_ss_shot_max'], 250); b.load()
check('the ini-only keys (debug_log, shot_max) still read', b.u32('g_debug_log') == 1 and b.u32('OCC_ss_shot_max') == 7)
fs.put(INI, b'shot_max=99999999999\r\n'); b.load()
check('shot_max with 11 digits is ignored (no wrap)', b.u32('OCC_ss_shot_max') == 7)
# task 145: retired ini keys are ignored; saving migrates old files by dropping them.
fs.put(INI, b'spx=7\r\nspx_px=150\r\nshot_max=9\r\n'); b.load()
check('145 legacy effects keys ignored, following shot_max still read', b.u32('OCC_ss_shot_max') == 9)
b.save(); saved = b.f(INI)
check('145 save drops retired effects keys', b'spx=' not in saved and b'spx_px=' not in saved)
# task 112: exercise the actual ini load/save path, including the legacy SEAM key.
if PT:
    dbg = Boot()
    for key in ('seam_debug', 'geaa_debug'):
        for value in range(4):
            dbg.E.w32(dbg.S['OCC_seam_dbg'], 0xFC)
            dbg.fs.put(INI, ('%s=%d\r\n' % (key, value)).encode())
            dbg.load()
            check('112 ini: %s=%d loads debug colours' % (key, value), dbg.u32('OCC_seam_dbg') == value << 2)
            dbg.save(); saved = dbg.f(INI)
            check('112 ini: save migrates %s=%d to geaa_debug only' % (key, value),
                  ('geaa_debug=%d\r\n' % value).encode() in saved and b'seam_debug=' not in saved)
            dbg.E.w32(dbg.S['OCC_seam_dbg'], 0xFC); dbg.load()
            check('112 ini: saved GEAA debug colours round trip', dbg.u32('OCC_seam_dbg') == value << 2)
    for text in (b'xseam_debug=1\n', b'xgeaa_debug=1\n', b'seam_debug=4\n', b'geaa_debug=\n'):
        dbg.E.w32(dbg.S['OCC_seam_dbg'], 8); dbg.fs.put(INI, text); dbg.load()
        check('112 ini: unrelated or out-of-range debug key ignored %r' % text, dbg.u32('OCC_seam_dbg') == 8)
    dbg.fs.put(INI, b'seam_debug=1\ngeaa_debug=2\n'); dbg.load()
    check('112 ini: duplicate aliases follow file order', dbg.u32('OCC_seam_dbg') == 8)

# task 078: the AA value 10 (SEAM ADAPTIVE, retired) loads as SEAM (9) on all three AA rows; the next save writes 9; 11 and other lists unchanged
for k_ in ('set_msaa_menu', 'set_msaa_sp', 'set_msaa_mp'): b.setv(k_, 0)
fs.put(INI, b'msaa_menu=10\r\nmsaa_sp=10\r\nmsaa_mp=10\r\ndebug_stats=2\r\n'); b.setv('set_stats', 0); b.load()
check('task 078: msaa_menu / msaa_sp / msaa_mp = 10 (the retired SEAM ADAPTIVE) load as 9 (SEAM)',
      [b.val(k_) for k_ in ('set_msaa_menu', 'set_msaa_sp', 'set_msaa_mp')] == [9, 9, 9] and b.val('set_stats') == 2,
      [b.val(k_) for k_ in ('set_msaa_menu', 'set_msaa_sp', 'set_msaa_mp')])
b.save(); sv78 = b.f(INI)
check('task 078: the next save writes msaa_*=9 (the migration sticks)', b'msaa_sp=9\r\n' in sv78 and b'msaa_menu=9\r\n' in sv78 and b'msaa_mp=9\r\n' in sv78 and b'=10\r\n' not in sv78)
for k_ in ('set_msaa_menu', 'set_msaa_sp', 'set_msaa_mp'): b.setv(k_, 1)
fs.put(INI, b'msaa_sp=11\r\nmsaa_menu=9\r\nscreenshot_keys=10\r\n'); b.setv('set_shot', 2); b.load()
check('task 078: msaa_sp=11 (out of the 10 entries) is ignored, 9 reads as 9, a non-AA key with 10 is not migrated (out of its list)',
      b.val('set_msaa_sp') == 1 and b.val('set_msaa_menu') == 9 and b.val('set_shot') == 2, (b.val('set_msaa_sp'), b.val('set_msaa_menu'), b.val('set_shot')))
for k_ in ('set_msaa_menu', 'set_msaa_sp', 'set_msaa_mp'): b.setv(k_, 0)

if not PT and TELEM:
    print('== crash log: one file, four-slot history')
    REC, CTX, PTRS, STK = 0x80E00000, 0x80E00100, 0x80E00400, 0x80E10000

    def crash(b, eax=0x66, eip=0x3B6123, bcs=(), busy=0, reenter=0):
        E = b.E
        for c, v1, v2 in bcs:
            E.mu.reg_write(UC_X86_REG_ECX, v2); E.mu.reg_write(UC_X86_REG_EDX, v1); E.call(b.S['bc_add'], eax=c)
        E.w32(REC, 0xC0000005); E.w32(REC + 0xC, eip); E.w32(REC + 0x14, 0); E.w32(REC + 0x18, 0xDEAD0000)
        regs = [0x11, 0x22, 0x33, 0x44, 0x55, eax, 0x77, eip, 0x8, 0x10246, STK, 0x10]
        for i, r_ in enumerate(regs): E.w32(CTX + 0x208 + 4 * i, r_)
        for i in range(96): E.w32(STK + 4 * i, 0xAB000000 + i)
        E.w32(PTRS, REC); E.w32(PTRS + 4, CTX)
        E.w32(b.S['g_in_crash'], reenter); E.w32(b.S['OCC_fx_busy'], busy)
        E.call(b.S['crash_filter'], args=(PTRS,))
        E.w32(b.S['g_in_crash'], 0); E.w32(b.S['OCC_fx_busy'], 0)

    SLOT = 0x4000
    def poke(fs, off, data):                              # overwrite bytes of crash.log in the simulated volume (the sim keeps bytes)
        d = bytearray(fs.files[CRASH][1]); d[off:off + len(data)] = data; fs.files[CRASH][1] = bytes(d)
    def marker(d, k=0):                                  # (len, crc, seq) of the OK marker of slot k, else None
        m = re.match(rb'H720 CRASH OK len=([0-9A-F]{8}) crc=([0-9A-F]{8}) seq=([0-9A-F]{8}) *\r\n', d[k * SLOT:k * SLOT + 64])
        return m and (int(m.group(1), 16), int(m.group(2), 16), int(m.group(3), 16))
    def slot_body(d, k):
        m = marker(d, k); return d[k * SLOT + 64:k * SLOT + 64 + m[0]] if m else b''
    def header(d):                                       # (newest slot, seq) from the header at the tail of slot 0, else None
        m = re.match(rb'H720 CRASH LOG v2 newest=([0-3]) seq=([0-9A-F]{8}) *\r\n', d[SLOT - 64:SLOT])
        return m and (int(m.group(1)), int(m.group(2), 16))
    b = Boot(); fs = b.fs
    crash(b, eax=0x66, bcs=[(1, 3, 0x1021), (2, 3, 0)]); L1 = b.f(CRASH)
    mk = marker(L1) if L1 else None
    check('crash 1: crash.log is preallocated at 64 KB (4 x 16 KB slots), slot 0 has the marker "H720 CRASH OK len= crc= seq=" first', L1 is not None and len(L1) == 4 * SLOT and mk and mk[2] == 1, None if L1 is None else (len(L1), L1[:64]))
    body = slot_body(L1, 0)
    check('the crc is the crc32 of the body, the body is the report (HALO HD CRASH LOG ...), the rest of the slot is padding', mk and mk[1] == zlib.crc32(body) & 0xFFFFFFFF
          and body.startswith(b'HALO HD CRASH LOG (') and b'exception=C0000005 address=003B6123' in body and L1[64 + mk[0]:SLOT - 64].strip(b' ') == b'', mk)
    check('the header at the tail of slot 0 names the newest slot (0, seq 1); the other slots are space-filled (no marker)', header(L1) == (0, 1)
          and all(marker(L1, k) is None and L1[k * SLOT:(k + 1) * SLOT].strip(b' ') == b'' for k in (1, 2, 3)), header(L1))
    check('the report keeps the breadcrumb ring, the file was opened with FILE_OPEN_IF, no OVERWRITE_IF anywhere', b'SWITCH_BEGIN' in body
          and [x[2] for x in fs.log if x[0] == 'open' and x[1].lower() == CRASH] == [3], [x for x in fs.log if x[0] == 'open'])
    crash(b, eax=0x99); L2 = b.f(CRASH)
    check('crash 2 goes to slot 1 (crash 1 stays in slot 0): same single file, same size, header (1, seq 2)',
          L2 is not None and len(L2) == 4 * SLOT and marker(L2, 1) and marker(L2, 1)[2] == 2 and b'eax=00000099' in slot_body(L2, 1)
          and b'eax=00000066' in slot_body(L2, 0) and header(L2) == (1, 2) and [n for n in fs.files if 'crash' in n] == [CRASH], header(L2))
    check('only crash.log: no other file written next to it', sorted(fs.names('\\??\\D:')) == ['crash.log'], fs.names('\\??\\D:'))
    check('busy flag balanced', b.busy() == 0)
    for e_ in (0xA3, 0xA4): crash(b, eax=e_)
    L4 = b.f(CRASH)
    check('crashes 3 and 4 fill slots 2 and 3: four crashes kept, header (3, seq 4), no growth',
          len(L4) == 4 * SLOT and [b'eax=%08X' % e_ in slot_body(L4, k) for k, e_ in enumerate((0x66 - 0x66 + 0x66, 0x99, 0xA3, 0xA4))] == [True] * 4 and header(L4) == (3, 4), header(L4))
    crash(b, eax=0xA5); L5 = b.f(CRASH)
    check('crash 5 replaces the OLDEST (slot 0, seq 5); slots 1-3 untouched; header (0, seq 5)', len(L5) == 4 * SLOT and b'eax=000000A5' in slot_body(L5, 0) and marker(L5, 0)[2] == 5
          and b'eax=00000066' not in L5 and L5[SLOT:SLOT + 3 * SLOT] == L4[SLOT:SLOT + 3 * SLOT] and header(L5) == (0, 5), header(L5))
    crash(b, eax=0xA6); L6 = b.f(CRASH)
    check('crash 6 goes to slot 1 (the order wraps 0 1 2 3 0 1), header (1, seq 6)', b'eax=000000A6' in slot_body(L6, 1) and header(L6) == (1, 6) and marker(L6, 0)[2] == 5)
    poke(fs, SLOT - 64, b'\xFF' * 64)          # torn header
    crash(b, eax=0xA7); L7 = b.f(CRASH)
    check('a torn header does not matter: the markers are scanned, crash 7 goes to slot 2 (after seq 6 in slot 1), header repaired', b'eax=000000A7' in slot_body(L7, 2) and marker(L7, 2)[2] == 7 and header(L7) == (2, 7), header(L7))
    poke(fs, SLOT - 64, b'H720 CRASH LOG v2 newest=0 seq=00000001'.ljust(62) + b'\r\n')          # stale header (names an old slot)
    crash(b, eax=0xA8); L8 = b.f(CRASH)
    check('a stale header does not matter either: crash 8 goes to slot 3, nothing newer is overwritten', b'eax=000000A8' in slot_body(L8, 3) and marker(L8, 3)[2] == 8 and header(L8) == (3, 8)
          and slot_body(L8, 2) == slot_body(L7, 2) and slot_body(L8, 1) == slot_body(L7, 1))
    check('busy flag balanced after the rotation', b.busy() == 0)

    print('== crash log: old single-slot file, full drive, cut write, read-only')
    b = Boot(); fs = b.fs
    crash(b, eax=1); old1 = b.f(CRASH)[:SLOT]
    fs.files[CRASH][1] = bytes(old1[:SLOT - 64].replace(b' seq=00000001', b'             ') + b' ' * 64)      # what a pre-077 build left: 16 KB, marker without seq, no header
    check('(the fixture looks like an old file: 16 KB, marker OK without seq)', len(b.f(CRASH)) == SLOT and re.match(rb'H720 CRASH OK len=[0-9A-F]{8} crc=[0-9A-F]{8} *\r\n', b.f(CRASH)[:64]))
    old_body = b.f(CRASH)[64:SLOT - 64]
    crash(b, eax=2); L = b.f(CRASH)
    check('an old single-slot crash.log is migrated: its crash stays in slot 0 (as it was), the new crash is slot 1 (seq 1), the file grows to 64 KB, header (1, 1)',
          len(L) == 4 * SLOT and L[64:SLOT - 64] == old_body and b'eax=00000002' in L[SLOT:2 * SLOT] and header(L) == (1, 1) and marker(L, 1) and marker(L, 1)[2] == 1, (len(L), header(L)))
    b = Boot(); fs = b.fs
    crash(b, eax=1); fs.set_free(0); crash(b, eax=2)
    L = b.f(CRASH)
    check('a full drive with an existing (preallocated) crash.log: the next crash is still written (clusters reused), slot 1, marker ok', marker(L, 1) and b'eax=00000002' in slot_body(L, 1) and len(L) == 4 * SLOT and header(L) == (1, 2), (marker(L, 1), len(L)))
    b = Boot(); fs = b.fs; fs.put('\\??\\D:\\crash.log', b'old crash log of an older build ' * 150); fs.set_free(0)
    crash(b, eax=3); L = b.f(CRASH)
    check('a full drive with an old 4.8 KB crash.log (one cluster, no marker): rewritten in place, slot 0, marker ok (no room to preallocate: harmless)', marker(L, 0) and b'eax=00000003' in slot_body(L, 0) and len(L) == SLOT, (marker(L), len(L)))
    b = Boot(); fs = b.fs; fs.put('\\??\\D:\\crash.log', b'old crash log of an older build ' * 150); fs.set_free(0)
    fs.files[CRASH][1] = bytes(fs.files[CRASH][1]) + bytes(SLOT - len(fs.files[CRASH][1]))
    poke(fs, 0, b'H720 CRASH OK len=00000010 crc=00000000'.ljust(62) + b'\r\n')
    crash(b, eax=4); L = b.f(CRASH)
    check('full drive, legacy single slot: failed growth preserves the previous crash', b'eax=00000004' not in L and L.startswith(b'H720 CRASH OK len=00000010') and len(L) == SLOT, (marker(L), len(L)))
    from crashlog import read_reports
    for filled in (1, 4):
        for k in range(1, 6):
            b = Boot(); fs = b.fs
            for n in range(filled): crash(b, eax=n + 1)
            old = b.f(CRASH); newest = (filled - 1) * SLOT
            fs.cut['crash.log'] = k; fs.cutn.clear()
            crash(b, eax=0x99); L = b.f(CRASH)
            check('cut write %d after %d crashes: previous newest survives; header stays put' % (k, filled),
                  L[newest:newest + SLOT] == old[newest:newest + SLOT] and header(L) == header(old))
            rs = read_reports(L)
            check('PC reads every surviving committed slot after cut %d/%d' % (filled, k),
                  len(rs) == (filled if k == 1 else (filled - (filled == 4)) if k < 5 else min(4, filled + 1)))
            # No cross-slot fallback, including when slot 0 is the next target.
            check('cut %d/%d: previous newest body is still readable' % (filled, k),
                  any(b'eax=%08X' % filled in r['body'] for r in rs))
            fs.cut.clear(); crash(b, eax=0x55)
            check('retry after %d/%d: complete report is newest' % (filled, k), b'eax=00000055' in read_reports(b.f(CRASH))[0]['body'])
    b = Boot(); fs = b.fs; crash(b, eax=1); old = b.f(CRASH)
    fs.fail_flush = True; crash(b, eax=2)
    check('failed body flush: no OK marker or header promotion; older crash kept', header(b.f(CRASH)) == header(old)
          and b.f(CRASH)[:SLOT] == old[:SLOT] and len(read_reports(b.f(CRASH))) == 1)
    b = Boot(); fs = b.fs
    for n in range(6): crash(b, eax=n + 1)
    check('PC parser reads all four actual emulator slots newest first', [r['seq'] for r in read_reports(b.f(CRASH))] == [6, 5, 4, 3])
    for cut_at in range(1, 6):
        b = Boot(); fs = b.fs
        for n in range(4): crash(b, eax=n + 1)
        old = b.f(CRASH); writes = [0]; original_write = fs.nt_write
        def torn_write(a):
            writes[0] += 1
            if writes[0] == cut_at:
                a = list(a); a[6] = min(31, a[6]); original_write(a)
                b.E.w32(a[4], 0xC0000185)
                return 0xC0000185
            if writes[0] > cut_at:
                b.E.w32(a[4] + 4, 0); return 0xC0000185
            return original_write(a)
        b.E.stubs[fs.addr['NtWriteFile']] = ('NtWriteFile', 8, torn_write)
        crash(b, eax=0x99)
        check('torn write %d at slot-0 wrap: slots 1-3 survive, previous newest readable' % cut_at,
              b.f(CRASH)[SLOT:] == old[SLOT:] and any(b'eax=00000004' in r['body'] for r in read_reports(b.f(CRASH))))
    # Observe actual write/flush order, including the OK flush before header promotion.
    b = Boot(); fs = b.fs; crash(b); fs.log.clear(); crash(b)
    order = [x[0] for x in fs.log if x[0] in ('write', 'flush')]
    check('commit order: incomplete, body, padding, flush, OK, flush, header, flush',
          order == ['write', 'write', 'write', 'flush', 'write', 'flush', 'write', 'flush'], order)
    b = Boot(); fs = b.fs; fs.ro.add('d')
    crash(b, eax=7)
    check('read-only volume: no file, the filter returns (no hang, no fault)', CRASH not in fs.files and b.busy() == 0)
    b = Boot(); fs = b.fs; fs.fail_create['crash.log'] = 0xC00000A2
    crash(b, eax=7)
    check('a refused create: no file, the filter returns', CRASH not in fs.files)

    print('== crash log: no file call when one may hold the volume lock')
    b = Boot(); fs = b.fs; n0 = len(fs.log)
    crash(b, busy=1); crumbs = [(b.E.r32(b.S['g_bc'] + 16 * i + 4), b.E.r32(b.S['g_bc'] + 16 * i + 8), b.E.r32(b.S['g_bc'] + 16 * i + 12)) for i in range(b.u32('g_bc_next'))]
    check('a mod file call in flight (fx_busy): no file call at all, a FILE_IO_SKIPPED crumb in the ring (eip, busy)', len(fs.log) == n0 and not fs.files.keys() - {'\\??\\d:', }
          and CRASH not in fs.files and crumbs and crumbs[-1][0] == 7 and crumbs[-1][1] == 0x3B6123 and crumbs[-1][2] == 1, (len(fs.log) - n0, crumbs))
    crash(b, eip=0x80012345)
    check('fix r2: the fault is in the kernel image (eip 80012345), nothing in flight: crash.log still written (as before 033b), no skip crumb',
          CRASH in fs.files and marker(b.f(CRASH)) and b.u32('OCC_fx_logskip') == 1)
    fs.files.pop(CRASH, None)
    n0 = len(fs.log); crash(b, reenter=1)
    check('re-entry (g_in_crash already set): nothing', len(fs.log) == n0 and CRASH not in fs.files)
    crash(b, eax=9)
    check('then a normal crash is written', CRASH in fs.files and marker(b.f(CRASH)))
    check('fx_logskip counts only the busy skip; the kernel-eip and the normal crash are written (fx_logs)', b.u32('OCC_fx_logskip') == 1 and b.u32('OCC_fx_logs') == 2, (b.u32('OCC_fx_logskip'), b.u32('OCC_fx_logs')))

    print('== debug.log: same four-slot history')
    b = Boot(); fs = b.fs
    b.E.w32(b.S['g_debug_log'], 1)
    for i in range(6):
        b.E.mu.reg_write(UC_X86_REG_ECX, i); b.E.mu.reg_write(UC_X86_REG_EDX, 1); b.E.call(b.S['bc_add'], eax=5)
    D = b.f(DEBUG); rs = read_reports(D)
    check('six events: 64 KB, four CRC-valid debug reports newest first', len(D) == 4 * SLOT
          and [r['seq'] for r in rs] == [6, 5, 4, 3] and all(r['body'].startswith(b'HALO HD DEBUG LOG') for r in rs))
    check('debug header names newest slot 1 seq 6', D[SLOT - 64:SLOT].startswith(b'H720 DEBUG LOG v2 newest=1 seq=00000006'))
    fs.set_free(0)
    b.E.mu.reg_write(UC_X86_REG_ECX, 9); b.E.mu.reg_write(UC_X86_REG_EDX, 1); b.E.call(b.S['bc_add'], eax=5)
    check('full drive: debug rotates in place, busy balanced', len(b.f(DEBUG)) == 4 * SLOT
          and [r['seq'] for r in read_reports(b.f(DEBUG))] == [7, 6, 5, 4] and b.busy() == 0)
    old = b.f(DEBUG); fs.cut['debug.log'] = 2; fs.cutn.clear()
    b.E.call(b.S['bc_add'], eax=5)
    check('debug mid-write: previous newest and header survive', b.f(DEBUG)[2 * SLOT:3 * SLOT] == old[2 * SLOT:3 * SLOT]
          and b.f(DEBUG)[SLOT - 64:SLOT] == old[SLOT - 64:SLOT])

elif not PT:
    # D-arch-64 (#249): a release build writes no crash.log and no debug.log (D: is for the screenshots and the ini only); the filter still runs
    print('== release: no crash.log, no debug.log, no file call from the crash filter')
    REC, CTX, PTRS, STK = 0x80E00000, 0x80E00100, 0x80E00400, 0x80E10000
    b = Boot(); fs = b.fs; E = b.E; n0 = len(fs.log)
    E.w32(REC, 0xC0000005); E.w32(REC + 0xC, 0x3B6123); E.w32(REC + 0x14, 0); E.w32(REC + 0x18, 0xDEAD0000)
    for i, r_ in enumerate([0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x3B6123, 0x8, 0x10246, STK, 0x10]): E.w32(CTX + 0x208 + 4 * i, r_)
    for i in range(96): E.w32(STK + 4 * i, 0xAB000000 + i)
    E.w32(PTRS, REC); E.w32(PTRS + 4, CTX)
    E.mu.reg_write(UC_X86_REG_ECX, 1); E.mu.reg_write(UC_X86_REG_EDX, 3); E.call(b.S['bc_add'], eax=1)
    E.call(b.S['crash_filter'], args=(PTRS,))
    check('a crash in a release build: no file call at all, no crash.log, the filter returns (crash recovery is unchanged)', len(fs.log) == n0 and CRASH not in fs.files and not fs.files.keys() - {'\\??\\d:'}, len(fs.log) - n0)
    b.E.w32(b.S['g_debug_log'], 1)
    for i in range(3):
        b.E.mu.reg_write(UC_X86_REG_ECX, i); b.E.mu.reg_write(UC_X86_REG_EDX, 1); b.E.call(b.S['bc_add'], eax=5)
    check('debug_log=1 in the ini (release): the ring is filled, no debug.log is written', DEBUG not in fs.files and len(fs.log) == n0 and b.u32('g_bc_next') >= 4, (len(fs.log) - n0, b.u32('g_bc_next')))
    check('no D: path of a log in a release build: the two names the filter passes are empty, the counters of the writer do not exist',
          'OCC_fx_crash_path' in b.S and b.E.mem(b.S['OCC_fx_crash_path'], 1) == b'\0' and b.E.mem(b.S['OCC_fx_debug_path'], 1) == b'\0' and 'OCC_fx_logs' not in b.S)
else:
    print('== crash log: playtest writes D:\\bugs\\crash_NNNN (the playtest suites are deleted, D-proc-116); the single D:\\crash.log is the release / telem path: not run here')

print('== busy flag around the asm file wrappers')
b = Boot(); fs = b.fs
seen = []
orig_create = fs.nt_create
def _spy(a): seen.append(b.E.r32(b.S['OCC_fx_busy'])); return orig_create(a)
b.E.stubs[fs.addr['NtCreateFile']] = ('NtCreateFile', 9, _spy)
b.setv('set_filter', 1); b.save(); b.load()
check('NtCreateFile is reached with fx_busy > 0 from the C layer (ini save / load), 0 again after', seen and all(x > 0 for x in seen) and b.busy() == 0, seen)
seen.clear()
ptr = b.E.r32(b.S['ptr_NtCreateFile']); b.E.stubs[ptr] = ('NtCreateFile', 9, _spy)
esi = 0x80D08000; b.E.mu.mem_write(esi, b'\\??\\D:\\x.bin\0')
b.E.mu.reg_write(UC_X86_REG_ESI, esi); b.E.mu.reg_write(UC_X86_REG_EBX, 0x80)
b.E.call(b.S['f_open'], eax=0x40100000, ecx=2, edx=0x60)
check('asm f_open: fx_busy is raised during the kernel call and balanced after (f_open / f_write / f_close)', seen and seen[-1] == 1 and b.busy() == 0, (seen, b.busy()))

print('== stage A follow-ups (BACKLOG 10)')
# 1. the boot scan deletes at most 32 leftovers (.tmp / orphan occ dumps); the rest are harmless
b = Boot(); fs = b.fs; fs.mkdir('\\??\\D:\\screenshots')
for n in range(60): fs.put('\\??\\D:\\screenshots\\occ%04d.bin' % n, b'o')
for n in range(60, 70): fs.put('\\??\\D:\\screenshots\\shot%04d.tmp' % n, b'x')
fs.put('\\??\\D:\\screenshots\\shot0100.bmp', b'x')
E_ = b.E
E_.mu.mem_map(0xF0600000, 0x400000); E_.w32(b.S['g_res_physW'], 1280); E_.w32(b.S['g_res_physH'], 720)
SURF = 0x80200800; E_.w32(SURF, 0x00040001); E_.w32(SURF + 4, 0x00600000); E_.w32(SURF + 0xC, 0x11229); E_.w32(SURF + 0x10, 0x4F2CF4FF)
E_.stubs[0x181520] = ('GetBackBuffer', 3, lambda a: E_.w32(a[2], SURF) or 0)
for addr, nm, n in [(0x188180, 'KickOff', 0), (0x187F50, 'WaitStep', 0), (0x1849D0, 'Release', 1)]: E_.stubs[addr] = (nm, n, None)
E_.w32(0x18F800 + 0x2304, 0x80100000); E_.w32(0x80100044, 0x55); E_.w32(0x18F800, 0x55)
E_.w32(b.S['ptr_MmAllocateContiguous'], EMU_STUB + 0xF700); E_.w32(0x1D6728, EMU_STUB + 0xF700); E_.stubs[EMU_STUB + 0xF700] = ('MmAllocContig', 5, lambda a: 0x80C00000)
E_.w32(0x1D66DC, EMU_STUB + 0xF710); E_.stubs[EMU_STUB + 0xF710] = ('MmFreeContig', 1, None)
for addr, nm, n, fn in [(0x184E50, 'save', 1, None), (0x184D80, 'setup', 4, None), (0x188660, 'startpush', 1, lambda a: 0x80500000),
                        (0x185100, 'quad', 4, lambda a: 0x55), (0x184FE0, 'restore', 1, None)]: E_.stubs[addr] = (nm, n, fn)
E_.w32(0x1D6680, 0x80B00000); E_.w32(0x80B00000, 100000)
E_.call(b.S['take_screenshot'])
left = [n for n in fs.names('\\??\\D:\\screenshots') if n.startswith('occ') or n.endswith('.tmp')]
check('boot scan with 60 orphan occ dumps + 10 .tmp: at most 32 deleted, the shot still lands', len(fs.deleted) <= 32 and len(left) >= 70 - 32 and b.u32('g_shot_count') == 1
      and 'shot0101.bmp' in fs.names('\\??\\D:\\screenshots'), (len(fs.deleted), len(left)))
# 2. the playtest crash screenshot respects the 64 MiB floor
if PT:
    FLOOR = 64 << 20; need = 1280 * 720 * 4 + 0x1000
    def crash_shot_taken(free):
        bb = Boot(); bb.fs.mkdir('\\??\\D:\\bugs'); bb.fs.set_free(free)
        bb.E.w32(bb.S['g_res_physW'], 1280); bb.E.w32(bb.S['g_res_physH'], 720)
        bb.E.w32(bb.S['g_pt_crshot_skip'], 0)
        rec = 0x80E00000; ctx = 0x80E00100
        bb.E.w32(rec + 0xC, 0x3B6123); bb.E.w32(bb.S['g_cr_rec'], rec); bb.E.w32(bb.S['g_cr_ctx'], ctx)
        for i in range(12): bb.E.w32(ctx + 0x208 + 4 * i, 0)
        bb.E.w32(ctx + 0x208 + 36, 0x200)
        bb.E.call(bb.S['pt_crash_shot'])
        return bb.E.r32(bb.S['g_pt_crshot_skip']) == 0
    check('playtest crash screenshot: free = need + floor - 1 -> skipped', not crash_shot_taken(need + FLOOR - CLUSTER))
    check('playtest crash screenshot: free = need + floor + 1 cluster -> taken', crash_shot_taken(need + FLOOR + CLUSTER))

# ---- task 084: D: after a direct boot (autoboot into the XBE): D: still points at the empty DVD drive -> every D: open fails 0xC0000013
print('\n== D: remap (task 084)')
def dmap_boot(mode, img_path=b'\\Device\\Harddisk0\\Partition1\\Apps\\Halo720\\default.xbe', create_st=0):
    bb = Boot(); E_ = bb.E; fsb = bb.fs; st = {'mapped': mode != 'cdrom', 'calls': [], 'target': None}
    def astr(p): ln = struct.unpack('<H', E_.mem(p, 2))[0]; return E_.mem(E_.r32(p + 4), ln).decode()
    real = fsb.nt_create
    def create(a):
        low = fsb._path(a[2]).lower()
        if low.startswith('\\??\\d:') and not st['mapped']: st['calls'].append(('open', low)); return 0xC0000013       # STATUS_NO_MEDIA_IN_DEVICE
        return real(a)
    def mklink(a):
        st['calls'].append(('create', astr(a[0]), astr(a[1])))
        if create_st: return create_st
        st['mapped'] = True; st['target'] = astr(a[1]); return 0
    def rmlink(a): st['calls'].append(('delete', astr(a[0]))); return 0
    E_.stubs[fsb.addr['NtCreateFile']] = ('NtCreateFile', 9, create)
    def kx(o, name, n, fn): a = 0x80040000 + o * 16; E_.w32(0x80012000 + 4 * (o - 1), a - 0x80010000); E_.stubs[a] = (name, n, fn)
    kx(67, 'IoCreateSymbolicLink', 2, mklink); kx(69, 'IoDeleteSymbolicLink', 1, rmlink)
    E_.mu.mem_write(0x80041000, img_path + b'\0')
    E_.mu.mem_write(0x80040F00, struct.pack('<HHI', len(img_path), len(img_path) + 1, 0x80041000))
    E_.w32(0x80012000 + 4 * 325, 0x80040F00 - 0x80010000)                         # export 326 = the XeImageFileName variable itself
    return bb, st
def crumbs(bb):
    n = bb.u32('g_bc_next'); base = bb.S['g_bc']
    return [(bb.E.r32(base + 16 * (i & 31) + 4), bb.E.r32(base + 16 * (i & 31) + 8), bb.E.r32(base + 16 * (i & 31) + 12)) for i in range(max(0, n - 32), n)]
BC_DMAP, BC_INI = (14, 15) if PT else (8, 9)
b0 = Boot(); b0.setv('set_filter', 1); b0.setv('set_stats', 2); b0.save(); INI_BYTES = b0.f(INI)
bb, st = dmap_boot('cdrom'); bb.fs.put(INI, INI_BYTES)
bb.setv('set_filter', 0); bb.setv('set_stats', 0)
bb.load()
check('D: = empty DVD (open 0xC0000013): remapped (state 2), status kept', bb.u32('OCC_fx_dmap_state') == 2 and bb.u32('OCC_fx_dmap_status') == 0xC0000013, (bb.u32('OCC_fx_dmap_state'), hex(bb.u32('OCC_fx_dmap_status'))))
check('the old link is deleted, then \\??\\D: -> the folder of XeImageFileName without the file name',
      [c[0] for c in st['calls'] if c[0] != 'open'] == ['delete', 'create'] and st['calls'][-1][1:] == ('\\??\\D:', '\\Device\\Harddisk0\\Partition1\\Apps\\Halo720') and st['calls'][-2] == ('delete', '\\??\\D:'), st['calls'])
check('and the ini is then read from it (settings applied, state 1, open status 0)', bb.val('set_filter') == 1 and bb.val('set_stats') == 2 and bb.u32('OCC_fx_ini_state') == 1 and bb.u32('OCC_fx_ini_status') == 0 and bb.busy() == 0)
cr = crumbs(bb)
check('breadcrumbs: D_MAP (2, 0xC0000013) then INI_LOAD (1, 0)', (BC_DMAP, 2, 0xC0000013) in cr and (BC_INI, 1, 0) in cr and cr.index((BC_DMAP, 2, 0xC0000013)) < cr.index((BC_INI, 1, 0)), cr)
bb.setv('set_stats', 5); bb.save()
check('after the remap the ini is written back (D: works for saves too)', bb.f(INI) != INI_BYTES and bb.u32('OCC_fx_ini_saves') == 1)
bb, st = dmap_boot('ok'); bb.fs.put(INI, INI_BYTES); bb.setv('set_filter', 0); bb.load()
check('D: already fine (dashboard launch): untouched, no link call, ini read', bb.u32('OCC_fx_dmap_state') == 1 and not [c for c in st['calls'] if c[0] != 'open'] and bb.val('set_filter') == 1 and (BC_DMAP, 1, 0) in crumbs(bb))
bb, st = dmap_boot('cdrom', create_st=0xC0000035); bb.fs.put(INI, INI_BYTES); bb.setv('set_filter', 0); bb.load()
check('remap fails: state 3, defaults kept, no fault, and both breadcrumbs say why',
      bb.u32('OCC_fx_dmap_state') == 3 and bb.val('set_filter') == 0 and bb.u32('OCC_fx_ini_state') == 0 and bb.u32('OCC_fx_ini_status') == 0xC0000013
      and (BC_DMAP, 3, 0xC0000013) in crumbs(bb) and (BC_INI, 0, 0xC0000013) in crumbs(bb) and bb.busy() == 0, (bb.u32('OCC_fx_dmap_state'), crumbs(bb)))
bb, st = dmap_boot('cdrom', img_path=b'default.xbe'); bb.load()
check('XeImageFileName without a folder: no link call, state 3', bb.u32('OCC_fx_dmap_state') == 3 and not [c for c in st['calls'] if c[0] != 'open'])

print('\nALL OK' if not fails else 'FAILED: %d (%s)' % (len(fails), '; '.join(fails)))
sys.exit(1 if fails else 0)
