#!/usr/bin/env python3
"""task 011 / design PT1: the playtest flavour (build.py --playtest; 64_playtest.asm, src/playtest/playtest.c).
File API emulated (NtCreateFile / NtWriteFile / NtReadFile / NtClose with directories). Checks: the patch sites,
the event ring (wrap, order, names), a bug snapshot in gameplay (folder, screen.bmp, Halo's core_save request,
state.txt at the press and again at the end, core.bin copied in bounded per-frame chunks, every write checked,
state.txt fields, notice), snapshots outside gameplay / map change pending / request cleared / core_save failed
(AL = 0) / disk full, last_state.txt (asynchronous, never waits, skipped while pending), the crash path for an
access violation (XAPI filter, best-effort screenshot) and for a real #UD executed by the CPU (the IDT gate,
BUG-003: everything the kernel handler sees unchanged), state.txt with garbage game pointers (validation), the
worst-case size of the state.txt parts, the ini crash test, and the per-frame cost of the flavour
(instructions; with a release build of the same commit also the idle frame vs release).
usage: emu_playtest.py playtest.xbe playtest.map [release.xbe release.map]"""
import sys, struct, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
fails = []
def check(name, ok, info=''):
    print('  %-74s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
if 'pt_snapshot' not in S: print('not a playtest build (build.py --playtest)'); sys.exit(0)
import re as _re
_syms = os.path.splitext(sys.argv[2])[0] + '.syms'                 # the build's C symbols (build.py writes it next to the .map)
for _l in open(_syms):
    _m = _re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: S[_m.group(1)] = int(_m.group(2), 16)
TAG = os.path.splitext(os.path.basename(sys.argv[1]))[0]                  # the build tag: from build.py's manifest if present
try:
    import json; TAG = json.load(open(os.path.splitext(sys.argv[1])[0] + '.json'))['tag']
except (OSError, ValueError, KeyError): pass
try: FLAVOUR = json.load(open(os.path.splitext(sys.argv[1])[0] + '.json')).get('flags', {}).get('flavour', 'playtest')   # task 011b: 'ptagent' = playtest + telem agent
except (OSError, ValueError): FLAVOUR = 'ptagent' if 'OCC_telem_pc_mac_ok' in S else 'playtest'
mu = E.mu
# privileged instructions anywhere in the cave (the harness skips them only in the first 0x10000)
def priv(uc, addr, size, ud):
    if 0x3C5000 <= addr < 0x3B5000 + 0x70000:
        b = bytes(uc.mem_read(addr, 2))
        if b == b'\x0f\x20': uc.reg_write(UC_X86_REG_EAX, 0x8001003b); uc.reg_write(UC_X86_REG_EIP, addr + 3)
        elif b == b'\x0f\x22': uc.reg_write(UC_X86_REG_EIP, addr + 3)
# 048i: priv runs in Python only where it acts (tests/uc_native.py: the range and byte tests are done in C); same hook,
# same range (everywhere) and registration point, so the suite's output cannot change. Was 58M Python calls (~200 s).
uc_native.code_filter(mu, priv, rules=[(0x3C5000, 0x3B5000 + 0x70000, 0, b'\x0f\x20', None), (0x3C5000, 0x3B5000 + 0x70000, 0, b'\x0f\x22', None)])

E.call(S['apply_static_patches']); E.call(S['res_boot_init'])
print('== patch sites')
check('static patches: no mismatches', E.r32(S['static_patch_mismatches']) == 0)
for site, tgt in ((0x0BD5B8, 'pt_ckpt_hook'), (0x0BD536, 'pt_revert_hook'), (0x0BD5F4, 'pt_revert_hook'), (0x0BD61B, 'pt_revert_hook'),
                  (0x0BD69F, 'pt_coresave_hook'), (0x0BD6B9, 'pt_coreload_hook')):
    b = E.mem(site, 5); check('CALL @%06x -> %s' % (site, tgt), b[0] == 0xE8 and site + 5 + struct.unpack('<i', b[1:])[0] == S[tgt])

# ---- emulated kernel: file API with directories, pool, MmIsAddressValid, KeTickCount
DENY = []
files, dirs, cur, io, limits, pending, closed = {}, {'\\??\\D:'}, {}, [], {}, [], []
def ntcreate(a):
    h_ptr, acc, oa, iosb, alloc, attr, share, disp, opts = a
    ostr = E.r32(oa + 4); ln = struct.unpack('<H', E.mem(ostr, 2))[0]; name = E.mem(E.r32(ostr + 4), ln).decode()
    if any(x in name for x in DENY): return 0xC0000022                       # access denied (a test makes the crash folder impossible)
    isdir = bool(opts & 1); parent = name.rsplit('\\', 1)[0]
    exists = name in dirs if isdir else name in files
    if disp == 2 and (name in files or name in dirs): return 0xC0000035     # FILE_CREATE: collision
    if disp == 1 and not exists: return 0xC0000034                           # FILE_OPEN: not found
    if parent not in dirs: return 0xC000003A                                  # path not found
    if isdir: dirs.add(name)
    elif disp in (2, 5) or (disp == 3 and not exists): files[name] = b''
    hid = 0x100 + len(cur); cur[hid] = [name, 0, not (opts & 0x30)]; E.w32(h_ptr, hid); io.append(('open', name, opts)); return 0
def ntwrite(a):   # handle, event, apc, ctx, iosb, buf, len, offset*; limits[name] = disk full at that size
    h = cur[a[0]]; name = h[0]; data = E.mem(a[5], a[6]); f = files[name]
    off = struct.unpack('<Q', E.mem(a[7], 8))[0] if a[7] else len(f)
    if name in limits: data = data[:max(0, limits[name] - off)]
    files[name] = f[:off] + data + f[off + len(data):]; io.append(('write', name, len(data)))
    E.w32(a[4], 0); E.w32(a[4] + 4, len(data))
    if h[2]: E.w32(a[4], 0x103); pending.append(a[4]); return 0x103                # asynchronous handle: completes later
    return 0 if len(data) == a[6] else 0xC000007F                              # STATUS_DISK_FULL
def ntread(a):
    h = cur[a[0]]; data = files[h[0]][h[1]:h[1] + a[6]]; h[1] += len(data)
    io.append(('read', h[0], len(data)))
    if not data: E.w32(a[4] + 4, 0); return 0x80000011                       # STATUS_END_OF_FILE
    mu.mem_write(a[5], data); E.w32(a[4] + 4, len(data)); return 0
delmark = set()
def ntclose(a):
    io.append(('close', cur[a[0]][0] if a[0] in cur else '?')); closed.append(a[0])
    if a[0] in delmark:                                                       # task 033a: delete-on-close (FileDispositionInformation)
        delmark.discard(a[0]); nm_ = cur[a[0]][0]; files.pop(nm_, None); dirs.discard(nm_)
    return 0
for nm, addr, n, fn in [('NtCreateFile', EMU_STUB + 0xF100, 9, ntcreate), ('NtWriteFile', EMU_STUB + 0xF200, 8, ntwrite),
                        ('NtReadFile', EMU_STUB + 0xF300, 8, ntread), ('NtClose', EMU_STUB + 0xF400, 1, ntclose)]:
    E.stubs[addr] = (nm, n, fn); E.w32(S['ptr_' + nm], addr)
# task 033a: shotfs.c (screenshots / bug snapshots, every flavour) reaches the kernel through the PE export table: the same functions + the
# directory / volume / set-information calls (a small FATX: tests/fatx_sim.py has the full model, emu_shots.py the folder tests)
E.w32(0x80010000 + 0x3C, 0x80); E.w32(0x80010000 + 0x80 + 0x78, 0x1000); E.w32(0x80011000 + 0x10, 1); E.w32(0x80011000 + 0x1C, 0x2000)
qpos = {}
def ntqdir(a):
    h = cur[a[0]][0]; pfx = h.rstrip('\\') + '\\'
    ch = sorted({k[len(pfx):].split('\\')[0] for k in list(files) + list(dirs) if k.startswith(pfx) and k != h})
    if a[9]: qpos[a[0]] = 0
    i0 = qpos.get(a[0], 0); out = b''; n = 0
    while i0 + n < len(ch):
        nb = ch[i0 + n].encode(); ent = struct.pack('<IIQQQQQQII', 0, 0, 0, 0, 0, 0, 0, 0, 0x80, len(nb)) + nb; ent += b'\0' * (-len(ent) % 8)
        if len(out) + len(ent) > a[6]: break
        out += struct.pack('<I', len(ent)) + ent[4:]; n += 1
    if not n: E.w32(a[4] + 4, 0); return 0x80000006
    b_ = bytearray(out); pos = 0                                              # the last entry's NextEntryOffset = 0
    for _ in range(n - 1): pos += struct.unpack_from('<I', b_, pos)[0]
    struct.pack_into('<I', b_, pos, 0); mu.mem_write(a[5], bytes(b_)); qpos[a[0]] = i0 + n; E.w32(a[4] + 4, len(b_)); return 0
def ntqvol(a): mu.mem_write(a[2], struct.pack('<QQII', 1 << 22, 1 << 20, 32, 512)); E.w32(a[1] + 4, 24); return 0
def ntsetinfo(a):
    h = a[0]; nm_ = cur[h][0]
    if a[4] == 13:
        if mu.mem_read(a[2], 1)[0]:
            if nm_ in dirs and any(k.startswith(nm_ + '\\') for k in list(files) + list(dirs)): return 0xC0000101
            delmark.add(h)
        else: delmark.discard(h)
        return 0
    if a[4] == 10:
        l = struct.unpack('<H', E.mem(a[2] + 8, 2))[0]; dst = E.mem(E.r32(a[2] + 12), l).decode()
        if dst in files: return 0xC0000035
        files[dst] = files.pop(nm_); cur[h][0] = dst; return 0
    return 0xC0000003
for ordn, nm, n, fn in [(187, 'kNtClose', 1, ntclose), (190, 'kNtCreateFile', 9, ntcreate), (207, 'kNtQueryDirectoryFile', 10, ntqdir), (218, 'kNtQueryVolume', 5, ntqvol),
                        (219, 'kNtReadFile', 8, ntread), (226, 'kNtSetInformationFile', 5, ntsetinfo), (236, 'kNtWriteFile', 8, ntwrite),
                        (198, 'kNtFlushBuffersFile', 2, lambda a: io.append(('flush', cur[a[0]][0])) or 0)]:       # (task 033b: the C layer flushes: fsx.c fx_flush)
    ka = 0x80030000 + ordn * 16; E.w32(0x80012000 + 4 * (ordn - 1), ka - 0x80010000); E.stubs[ka] = (nm, n, fn)
pool = [0x80A00000]
def exalloc(a): p = pool[0]; pool[0] += (a[0] + 0xFFFF) & ~0xFFFF; return p
E.w32(0x1D66A0, EMU_STUB + 0xF500); E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, exalloc)
TICK = 0x80B00000; E.w32(0x1D6680, TICK); E.w32(TICK, 100000)
def valid(a): return 1 if (0x10000 <= a[0] < 0x500000 or 0x80000000 <= a[0] < 0x81000000) else 0
# boot: crash_init -> pt_boot (buffers + #UD gate). IDT with gate 6 = the 'kernel handler' (EMU_RET: stops the run)
IDT = 0x80F00000; mu.reg_write(UC_X86_REG_IDTR, (0, IDT, 0x7FF, 0))
E.w32(IDT + 6 * 8, (8 << 16) | (EMU_RET & 0xFFFF)); E.w32(IDT + 6 * 8 + 4, (EMU_RET & 0xFFFF0000) | 0x8E00)
E.call(S['crash_init'])
E.w32(S['ptr_MmIsAddressValid'], EMU_STUB + 0xF730); E.stubs[EMU_STUB + 0xF730] = ('MmIsAddressValid', 1, valid)
E.w32(S['ptr_NtFlushBuffersFile'], EMU_STUB + 0xF740); E.stubs[EMU_STUB + 0xF740] = ('NtFlushBuffersFile', 2, lambda a: io.append(('flush', cur[a[0]][0])) or 0)
gate = (E.r32(IDT + 48) & 0xFFFF) | (E.r32(IDT + 52) & 0xFFFF0000)
check('boot: #UD gate -> pt_ud_trap, kernel handler kept, gate type unchanged', gate == S['pt_ud_trap'] and E.r32(S['g_pt_ud_orig']) == EMU_RET
      and E.r32(IDT + 52) & 0xFFFF == 0x8E00 and E.r32(IDT + 48) >> 16 == 8, hex(gate))
check('boot: text + copy buffers allocated, distinct', E.r32(S['g_pt_buf']) and E.r32(S['g_pt_cbuf']) and E.r32(S['g_pt_buf']) != E.r32(S['g_pt_cbuf']))
check('boot: XAPI top-level filter = crash_filter', E.r32(0x2F9B5C) == S['crash_filter'])
# #261 (#166 slice 3): a kernel stop must end in a reset in the playtest build too (no telem.c here): pt_boot stores the entry, frame 600 patches
# KeBugCheckEx / KeBugCheck (push entry; ret), a call of either runs pt_kbc_reset -> the polled SMC reset, never back into the kernel.
if 'OCC_pt_kbc_n' in S:
    E.w32(0x80011000 + 0x14, 400)
    def kexp(o, a, orig): E.w32(0x80012000 + 4 * (o - 1), a - 0x80010000); E.mu.mem_write(a, orig)
    KEX, KBC = 0x80031000, 0x80031100; ORIG_EX, ORIG_BC = bytes.fromhex('558bec83ec18'), bytes.fromhex('558bec6a006a')
    kexp(96, KEX, ORIG_EX); kexp(95, KBC, ORIG_BC)
    E.w32(S['OCC_hg_reset'], S['smc_reset_polled'])                     # (hg_boot stores it at ini_load; not run here)
    for _ in range(600): E.call(S['OCC_pt_frame'], args=(33333, 20000, 30000))
    check('#261 frame 599: not armed, exports untouched', E.mem(KEX, 6) == ORIG_EX and E.mem(KBC, 6) == ORIG_BC)
    _tr=[]
    _h=E.mu.hook_add(UC_HOOK_CODE, lambda uc,a,sz,ud: _tr.append((hex(a),hex(uc.reg_read(UC_X86_REG_EAX)),hex(uc.reg_read(UC_X86_REG_ESP)))) if a in (0x403321,0x403344,0x40335d,0x403360) else None)
    E.call(S['OCC_pt_frame'], args=(33333, 20000, 30000))
    E.mu.hook_del(_h); print('MEM', E.mem(0x407f18,8).hex()); print('TRACE', _tr)
    check('#261 frame 600: KeBugCheckEx and KeBugCheck patched (push pt_kbc_reset; ret) in the playtest image',
          E.mem(KEX, 6) == bytes([0x68]) + struct.pack('<I', S['OCC_pt_kbc_reset']) + bytes([0xC3]) and E.mem(KBC, 6) == bytes([0x68]) + struct.pack('<I', S['OCC_pt_kbc_reset']) + bytes([0xC3]))
    pre = E.mem(KEX, 6); E.call(S['OCC_pt_frame'], args=(33333, 20000, 30000))
    check('#261 armed once', E.mem(KEX, 6) == pre)
    rst = []; E.stubs[S['smc_reset_polled']] = ('smc_reset_polled', 0, lambda a: (rst.append(1), E.mu.emu_stop()) and 0)   # (never returns on HW)
    E.call(KEX, args=(0xB0400076, 1, 2, 3, 4))
    check('#261 KeBugCheckEx lands in the polled SMC reset (interrupts off, caches written back first)', rst == [1])
    rst[:] = []; E.call(KBC, args=(0xDEAD,))
    check('#261 KeBugCheck lands in the polled SMC reset', rst == [1])
    E.w32(S['OCC_pt_ft_n'], 0)                                       # (the frame ring checks below start from an empty ring)

print('== event ring')
for i in range(45):
    mu.reg_write(UC_X86_REG_EDX, 1000 + i); mu.reg_write(UC_X86_REG_ECX, i); E.w32(0x1F8C70, 500 + i)
    E.call(S['bc_add'], eax=[3, 1, 2, 7, 9, 10, 11][i % 7])
def bc_lines(text):
    t = text.split('recent mod events (frame code v1 v2):\r\n')[1]
    return [l for l in t.split('\r\n') if l and l[:8].strip() and all(c in '0123456789ABCDEF' for c in l[:8])]

# ---- game state (the retail RE notes 2d)
GT, GG, PG, PA, PD, OT, OH, OBJ, PC = 0x80E40000, 0x80E41000, 0x80E42000, 0x80E43000, 0x80E44000, 0x80E45000, 0x80E46000, 0x80E47000, 0x80E48000
E.w32(0x2F8CA0, GT); mu.mem_write(GT, bytes([1, 1, 0])); E.w32(GT + 0xC, 4242); mu.mem_write(GT + 0x18, struct.pack('<f', 1.0))
mu.mem_write(0x2E36CC, b'\x01')   # BUG-016: a by-name load leaves it 1 for the whole run
mu.mem_write(0x2DE9E4, b'levels\\b30\\b30\0'); mu.mem_write(0x2DEA24, b'\0\0'); mu.mem_write(0x1F845C, struct.pack('<h', 1))
E.w32(0x27629C, GG); mu.mem_write(GG + 0xE, struct.pack('<H', 2))
E.w32(0x2FAD20, PG); E.w32(PG + 4, 0x12340002); E.w32(0x2FAD28, PA); E.w32(PA + 0x34, PD)
mu.mem_write(PD + 2 * 0xD4, struct.pack('<H', 0x1234)); E.w32(PD + 2 * 0xD4 + 0x34, 0xABCD0005)
E.w32(0x2FC6AC, OT); E.w32(OT + 0x34, OH); E.w32(OH + 5 * 0xC + 8, OBJ)
mu.mem_write(OBJ + 0xC, struct.pack('<3f', 1.5, -2.25, 3.0)); mu.mem_write(OBJ + 0x24, struct.pack('<3f', 0.0, 1.0, 0.0))
mu.mem_write(OBJ + 0x90, struct.pack('<2f', 1.0, 0.5)); E.w32(OBJ + 0xCC, 0xFFFFFFFF)
E.w32(0x276794, PC); mu.mem_write(PC + 0x1C, struct.pack('<2f', 1.5708, -0.25))
mu.mem_write(0x271550, struct.pack('<3f', 1.5, -2.25, 3.6))
E.w32(S['OCC_gov_lv'] + 8, 3); E.w32(S['OCC_gov_allow'], 0x7F)
for i in range(700): E.call(S['OCC_pt_frame'], args=(33333, 20000 + i, 30000))
E.call(S['OCC_pt_frame'], args=(1234567, 5, 70000))       # a big frame saturates at 655.35 ms
E.w32(S['g_tsc_per_us'], 733)
# BUG-013: the shared harness's RDTSC is virtual (it advances only with executed instructions), so one emulated frame
# would take microseconds and the 10 s frame-time window of state.txt would hold ~1000 frames. A real playtest frame
# is 16.7 ms (the 60 fps cap, 733 MHz): advance the virtual clock that much per dbg_present_tick.
_call0 = E.call
def _call(fn, *a, **k):
    if fn == S['dbg_present_tick']: E.vt_base += 12_240_000      # 16.7 ms * 733 MHz
    return _call0(fn, *a, **k)
E.call = _call

# ---- screenshot environment (as emu_dbg)
E.mu.mem_map(0xF0600000, 0x400000); FB = 0xF0600000; E.w32(S['g_res_physW'], 1280); E.w32(S['g_res_physH'], 720)
SURF = 0x80200800; E.w32(SURF, 0x00040001); E.w32(SURF + 4, 0x00600000); E.w32(SURF + 0xC, 0x11229); E.w32(SURF + 0x10, 0x4F2CF4FF)
E.stubs[0x181520] = ('GetBackBuffer', 3, lambda a: E.w32(a[2], SURF) or 0)
for addr, nm, n in [(0x188180, 'KickOff', 0), (0x187F50, 'WaitStep', 0), (0x1849D0, 'Release', 1)]: E.stubs[addr] = (nm, n, None)
E.w32(0x18F800 + 0x2304, 0x80100000); E.w32(0x80100044, 0x55); E.w32(0x18F800, 0x55)
TMP = 0x80C00000
E.w32(S['ptr_MmAllocateContiguous'], EMU_STUB + 0xF700); E.stubs[EMU_STUB + 0xF700] = ('MmAllocContig', 5, lambda a: TMP)
E.w32(0x1D66DC, EMU_STUB + 0xF710); E.stubs[EMU_STUB + 0xF710] = ('MmFreeContig', 1, None)
for addr, nm, n, fn in [(0x184E50, 'save', 1, None), (0x184D80, 'setup', 4, None), (0x188660, 'startpush', 1, lambda a: 0x80500000),
                        (0x185100, 'quad', 4, lambda a: 0x55), (0x184FE0, 'restore', 1, None)]: E.stubs[addr] = (nm, n, fn)
PAD = 0x276A5C + 0x28 * 2
def press():   # default combo BACK+BLACK on pad 3: BLACK held, BACK pressed this frame
    mu.mem_write(PAD + 0x14, b'\x05'); mu.mem_write(PAD + 0x1D, b'\x01')
def release(): mu.mem_write(PAD + 0x10, b'\x00' * 16)
CORE = bytes((i * 7 + (i >> 9)) & 0xFF for i in range(0x345000))
def core_save(a):   # Halo 0x31160: stdcall(name, base), EDI = size -> d:\core\core.bin
    seen_cs.append((E.mem(a[0], 16).split(b'\0')[0], hex(a[1]), mu.reg_read(UC_X86_REG_EDI)))
    if cs_fail: return 0                                                     # Halo: CreateFile / WriteFile failed, AL = 0
    dirs.add('\\??\\D:\\core'); files['\\??\\D:\\core\\core.bin'] = CORE[:mu.reg_read(UC_X86_REG_EDI)]; return 1
cs_fail = False
seen_cs = []
E.stubs[0x031160] = ('core_save', 2, core_save)
mu.mem_write(0x207A34, b'core\\core.bin\0')
def main_loop_core_save():   # main loop 0xBD685 with our hook in the CALL
    if mu.mem_read(0x2E36B5, 1)[0]:
        E.mu.reg_write(UC_X86_REG_EDI, 0x345000); E.call(S['pt_coresave_hook'], args=(0x207A34, 0x80061000))
        check('core_save hook: stack balanced (ret 8), args passed through', E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000 and seen_cs[-1][:2] == (b'core\\core.bin', '0x80061000'))
        mu.mem_write(0x2E36B5, b'\0')

print('== bug snapshot in gameplay')
B = '\\??\\D:\\bugs\\'
press(); io.clear(); E.call(S['dbg_present_tick']); release()
check('folder D:\\bugs\\0000 created', B + '0000' in dirs)
check('screen.bmp in the folder (1280x720, 32 bpp)', len(files.get(B + '0000\\screen.bmp', b'')) == 54 + 1280 * 720 * 4)
check('no plain screenshot written', not any('shot0' in k for k in files))
st0 = files.get(B + '0000\\state.txt', b'').decode(errors='replace')
check('state.txt written at the press (provisional line last)', st0.startswith('HALO HD STATE (') and st0.endswith('it never finished)\r\n'))
check('core_save requested (0x2E36B5 = 1), state 1', mu.mem_read(0x2E36B5, 1)[0] == 1 and E.r32(S['g_pt_state']) == 1)
nt = E.mem(S['g_pt_ntext'], 128).decode('utf-16le').split('\0')[0]
check('notice while saving', nt == 'BUG SNAPSHOT 0000 SAVING...', repr(nt))
E.call(S['dbg_present_tick'])
check('core_save not yet served: still waiting', E.r32(S['g_pt_state']) == 1)
main_loop_core_save()
frames, reads_per_frame, maxread, cio = 0, [], 0, []
while E.r32(S['g_pt_state']) and frames < 200:
    io.clear(); E.call(S['dbg_present_tick']); frames += 1; cio += io
    r = [x for x in io if x[0] == 'read']; reads_per_frame.append(len(r)); maxread = max([maxread] + [x[2] for x in r])
cl = [x[1] for x in cio if x[0] == 'close']
check('copy done: both core.bin handles closed (source and the copy)', '\\??\\D:\\core\\core.bin' in cl and B + '0000\\core.bin' in cl, str(cl))
check('core.bin copied byte-exact into the folder', files.get(B + '0000\\core.bin') == CORE, '%d bytes' % len(files.get(B + '0000\\core.bin', b'')))
check('copy bounded: <= 1 read of <= 64 KB per frame', max(reads_per_frame) <= 1 and maxread <= 0x10000, 'frames %d' % frames)
check('copy took 1 open frame + 53 chunk frames', frames == 54, str(frames))
st = files.get(B + '0000\\state.txt', b'').decode(errors='replace')
L = st.split('\r\n')
check('state.txt: header with the build tag', L[0] == 'HALO HD STATE (%s)' % TAG, L[0])
check('state.txt: map / BSP / difficulty', 'map=levels\\b30\\b30 type=0 bsp=1 difficulty=2 heroic' in L, L[1])
check('state.txt: game time', any(l.startswith('game: initialized=1 active=1 paused=0 ticks=4242 speed=1.000') for l in L))
check('state.txt: player 0 handle / unit / position', 'player0: handle=12340002 unit=ABCD0005' in L and '  pos=1.500 -2.250 3.000' in L)
check('state.txt: health / shield / no vehicle', any(l.startswith('  health=1.000 shield=0.500 vehicle=FFFFFFFF') for l in L))
check('state.txt: facing (yaw / pitch)', '  yaw=1.571 pitch=-0.250 (radians)' in L)
check('state.txt: camera', any(l.startswith('camera0: pos=1.500 -2.250 3.600') for l in L))
check('state.txt: lever levels', any(l.startswith('levers: occ=0 ltri=0 rad=3 rsv3=0 dec=0 res=0 detail=0 geaa=0 allow=0000007F') for l in L))
ring = [(3333, (20000 + i) // 10, 3000) for i in range(700)] + [(65535, 0, 7000)]   # what pt_frame stored (10 us units)
k = sm = 0
while sm < 1000000: sm += ring[-1 - k][0]; k += 1
ms = lambda u: '%d.%d' % (u // 100, u // 10 % 10)
ft = [l for l in L if l.startswith('frame times')]
check('state.txt: frame times = newest frames covering 10 s', bool(ft) and ft[0].startswith('frame times (last %d frames, %s ms' % (k, ms(sm))), ft and ft[0])
i0 = L.index(ft[0]) if ft else 0
want = [' '.join(ms(v) for v in e) for e in ring[-k:]]
check('state.txt: frame lines oldest first, newest = the saturated 655 ms frame', L[i0 + 1:i0 + 1 + k] == want and want[-1] == '655.3 0.0 70.0', '%r .. %r' % (L[i0 + 1], L[i0 + k]))
check('state.txt: mod settings', any(l.startswith('settings: ') and 'res_sp=' in l for l in L) and any('screenshot_custom=' in l and 'perf_disable=' in l for l in L))
check('state.txt: mod state section', 'mod state:' in L)
ev = bc_lines(st)
check('event ring: 32 newest, oldest first (45 + snapshot + its screenshot = 47: wrapped)', len(ev) == 32 and ev[0].startswith('00000203')
      and [l.split()[1] for l in ev[-2:]] == ['BUG_SNAPSHOT', 'SCREENSHOT'] and ev[-2].split()[2:4] == ['n', '00000000'], '%s .. %s' % (ev[0][:30], ev[-1][:40]))
check('event ring: names for the playtest events', any('CHECKPOINT' in l for l in ev) and any('CORE_SAVE' in l for l in ev) and any('CORE_LOAD' in l for l in ev))
check('state.txt: core.bin status (bytes written, read)', 'core.bin: copied 3428352 bytes written (3428352 read; a full core is 3428352) in 53 frames, slowest chunk' in st
      and 'INCOMPLETE' not in st and 'snapshot in progress' not in st)
check('state.txt: snapshot line with screen.bmp bytes written', 'snapshot 0000: screen.bmp capture=2, 3686454 of 3686454 bytes written' in L)
nt = E.mem(S['g_pt_ntext'], 128).decode('utf-16le').split('\0')[0]
E.call(S['pt_overlay_flags']); f1 = mu.reg_read(UC_X86_REG_EAX)
E.w32(TICK, 100000 + 2001); E.call(S['pt_overlay_flags']); f2 = mu.reg_read(UC_X86_REG_EAX)
check('notice "SAVED" shown for 2 s', nt == 'BUG SNAPSHOT 0000 SAVED' and f1 == 1 and f2 == 0, '%r %d %d' % (nt, f1, f2))
print('   state.txt: %d bytes, %d lines' % (len(st), len(L)))
for l in L[:12]: print('   |', l[:110])

print('== snapshot outside gameplay / request cleared')
mu.mem_write(0x2DEA24, b'\x02\x00'); press(); E.call(S['dbg_present_tick']); release()
st1 = files.get(B + '0001\\state.txt', b'').decode(errors='replace')
check('UI map: folder 0001, no core_save request, finished at once', B + '0001\\screen.bmp' in files and mu.mem_read(0x2E36B5, 1)[0] == 0 and E.r32(S['g_pt_state']) == 0)
check('UI map: state.txt says why there is no core.bin', 'core.bin: not saved (not in gameplay' in st1 and B + '0001\\core.bin' not in files)
mu.mem_write(0x2DEA24, b'\x00\x00'); E.w32(TICK, 200000)
mu.mem_write(S['g_pt_loading'], b'\x01'); press(); E.call(S['dbg_present_tick']); release(); mu.mem_write(S['g_pt_loading'], b'\0')
check('loading frame: no core_save request', mu.mem_read(0x2E36B5, 1)[0] == 0 and 'not in gameplay' in files.get(B + '0002\\state.txt', b'').decode())
press(); E.call(S['dbg_present_tick']); release()
mu.mem_write(0x2E36B5, b'\0'); E.call(S['dbg_present_tick'])       # a map start cleared the request
check('request cleared without core_save: reported, idle', E.r32(S['g_pt_state']) == 0 and 'request cleared' in files.get(B + '0003\\state.txt', b'').decode())
press(); E.call(S['dbg_present_tick']); E.call(S['dbg_present_tick']); release()
check('second press while busy: ignored', E.r32(S['g_pt_num']) == 4 and B + '0005' not in dirs)
for i in range(600): E.call(S['dbg_present_tick'])
check('never served: gives up after 600 frames and clears the request', E.r32(S['g_pt_state']) == 0 and mu.mem_read(0x2E36B5, 1)[0] == 0
      and 'did not run core_save' in files.get(B + '0004\\state.txt', b'').decode())

def nxt(): return B + '%04d' % E.r32(S['g_pt_next'])
def snap_at(label_state):   # press at the current fake game state; returns (folder, core_save requested, state.txt)
    d = nxt(); mu.mem_write(0x2E36B5, b'\0'); press(); E.call(S['dbg_present_tick']); release()
    req = mu.mem_read(0x2E36B5, 1)[0] == 1 and E.r32(S['g_pt_state']) == 1
    if req: mu.mem_write(0x2E36B5, b'\0'); E.call(S['dbg_present_tick'])       # let it finish (request cleared)
    return d, req, files.get(d + '\\state.txt', b'').decode(errors='replace')
print('== BUG-016: pt_in_gameplay signals (0x2E36CC stays 1 after a by-name load; pause menu; pending request 0x2E369D)')
mu.mem_write(0x2E36CC, b'\x01')                                   # main_map_change sets it for any by-name load, nothing clears it
d, req, stx = snap_at('by-name load')
check('level after a by-name load (0x2E36CC = 1): core_save requested (state 1, 0x2E36B5 = 1 at the press)', req)
mu.mem_write(GT, bytes([1, 0, 1]))                                  # pause menu: active = 0, paused = 1
d, req, stx = snap_at('paused')
check('pause menu (active 0, paused 1): core_save requested (state 1, 0x2E36B5 = 1 at the press)', req)
mu.mem_write(GT, bytes([1, 0, 0]))                                  # initialized but neither running nor paused
d, req, stx = snap_at('idle')
check('game time initialized but not active / paused: not requested', not req and 'not in gameplay' in stx)
mu.mem_write(GT, bytes([0, 1, 0]))
d, req, stx = snap_at('uninit')
check('game time not initialized: not requested', not req and 'not in gameplay' in stx)
mu.mem_write(GT, bytes([1, 1, 0]))
mu.mem_write(0x2E369D, b'\x01')
d, req, stx = snap_at('map change pending')
check('map change pending (0x2E369D = 1): not requested, state.txt says why', not req and 'not in gameplay' in stx)
mu.mem_write(0x2E369D, b'\0')
mu.mem_write(GT, bytes([1, 0, 1])); mu.mem_write(0x2E369C, b'\x01')   # map_reset request held off while paused
d, req, stx = snap_at('map reset pending')
check('map reset pending (0x2E369C = 1, paused): not requested, state.txt says why', not req and 'not in gameplay' in stx)
mu.mem_write(0x2E369C, b'\0'); mu.mem_write(GT, bytes([1, 1, 0]))
mu.mem_write(0x2DEA24, b'\x02\x00')
d, req, stx = snap_at('ui')
check('main menu (ui map) with 0x2E36CC = 1: not requested', not req and 'not in gameplay' in stx)
mu.mem_write(0x2DEA24, b'\x00\x00')
mu.mem_write(S['g_pt_loading'], b'\x01')
d, req, stx = snap_at('loading')
check('loading frame: not requested', not req and 'not in gameplay' in stx)
mu.mem_write(S['g_pt_loading'], b'\0')
mu.mem_write(0x2E36CC, b'\0')
d, req, stx = snap_at('plain')
check('level with 0x2E36CC = 0: core_save requested', req)
print('== core_save failed (AL = 0) with an old core.bin on D:')
files['\\??\\D:\\core\\core.bin'] = b'OLD' * 1000; cs_fail = True
d = nxt(); press(); E.call(S['dbg_present_tick']); release(); main_loop_core_save(); E.call(S['dbg_present_tick']); cs_fail = False
stf = files.get(d + '\\state.txt', b'').decode()
check('core_save failed: the old core.bin is not copied, state.txt says so', d + '\\core.bin' not in files and "core.bin: not copied (Halo's core_save failed" in stf
      and E.r32(S['g_pt_state']) == 0, stf.splitlines()[-1][:80])
print('== disk full during the copy')
d = nxt(); limits[d + '\\core.bin'] = 0x100000
press(); E.call(S['dbg_present_tick']); release(); main_loop_core_save()
for i in range(80):
    if not E.r32(S['g_pt_state']): break
    E.call(S['dbg_present_tick'])
stf = files.get(d + '\\state.txt', b'').decode(); nt = E.mem(S['g_pt_ntext'], 128).decode('utf-16le').split('\0')[0]
check('disk full: reports the bytes actually written, flags it, stops', 'core.bin: copied 1048576 bytes written (1114112 read' in stf and 'INCOMPLETE: short or failed write' in stf
      and len(files[d + '\\core.bin']) == 0x100000, [l for l in stf.splitlines() if l.startswith('core.bin')])
check('disk full: notice says WRITE FAILED', nt.endswith('WRITE FAILED (DISK FULL?)'), repr(nt))
d = nxt(); limits[d + '\\state.txt'] = 100
press(); E.call(S['dbg_present_tick']); release(); mu.mem_write(0x2E36B5, b'\0'); E.call(S['dbg_present_tick'])
nt = E.mem(S['g_pt_ntext'], 128).decode('utf-16le').split('\0')[0]
check('state.txt itself cut short: notice WRITE FAILED', nt.endswith('WRITE FAILED (DISK FULL?)') and len(files[d + '\\state.txt']) == 100, repr(nt))

print('== last_state.txt (opened at a map load, asynchronous; checkpoints queue a write, never wait)')
E.stubs[0x031250] = ('checkpoint', 0, lambda a: 1); E.stubs[0x031A10] = ('core_load', 0, lambda a: 1); E.stubs[0x031AA0] = ('revert', 0, None)
E.call(S['pt_ckpt_hook'])
check('checkpoint before any map load: AL passed back, event logged, no file opened', mu.reg_read(UC_X86_REG_EAX) & 0xFF == 1
      and E.r32(S['g_bc'] + ((E.r32(S['g_bc_next']) - 1) & 31) * 16 + 4) == 7 and B + 'last_state.txt' not in files)
io.clear(); E.call(S['pt_last_state'], eax=1)
op = [x for x in io if x[0] == 'open' and x[1].endswith('last_state.txt')]
check('map load: opened without FILE_SYNCHRONOUS_IO (asynchronous), one write queued', len(op) == 1 and not op[0][2] & 0x30 and len(pending) == 1
      and E.r32(S['pt_ls_iosb']) == 0x103)
ls = files.get(B + 'last_state.txt', b'')
check('fixed 32 KB: state text, spaces, CR LF last', len(ls) == 0x8000 and ls.startswith(b'HALO HD STATE (') and ls.endswith(b'  \r\n') and b'player0:' in ls)
n0 = E.r32(S['g_pt_ls_skip']); io.clear(); E.call(S['pt_ckpt_hook'])
check('checkpoint while the write is pending: skipped, no file I/O', E.r32(S['g_pt_ls_skip']) == n0 + 1 and not io)
E.w32(pending[-1], 0)                                                    # the I/O manager completes it
cnt = [0]
def count(uc, addr, size, ud): cnt[0] += 1
h = mu.hook_add(UC_HOOK_CODE, count); io.clear(); E.call(S['pt_ckpt_hook']); mu.hook_del(h)
ck = cnt[0]; ls = files[B + 'last_state.txt'].decode()
check('checkpoint: one queued write, no open, no close, no wait', [x[0] for x in io] == ['write'] and len(pending) == 2 and 'CHECKPOINT' in ls
      and 'last_state.txt write: worst ' in ls, '%d instructions on the game thread (~%.2f ms at 733 MHz, 1 IPC)' % (ck, ck / 733000.0))
check('checkpoint refresh CPU cost < 0.5 ms at 733 MHz (formatting only)', ck < 366000, str(ck))
E.w32(pending[-1], 0)
E.call(S['pt_coreload_hook']); E.call(S['pt_revert_hook'])
k = [E.r32(S['g_bc'] + ((E.r32(S['g_bc_next']) - j) & 31) * 16 + 4) for j in (2, 1)]
check('core load + revert events', k == [10, 8], str(k))

print('== crash: access violation (XAPI filter)')
REC, CTX, PTRS, STK = 0x80E00000, 0x80E00100, 0x80E00400, 0x80E10000
E.w32(REC, 0xC0000005); E.w32(REC + 0xC, 0x3B6123); E.w32(REC + 0x14, 0); E.w32(REC + 0x18, 0xDEAD0000)
for i, r in enumerate([0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x3B6123, 0x8, 0x10246, STK, 0x10]): E.w32(CTX + 0x208 + 4 * i, r)
E.w32(PTRS, REC); E.w32(PTRS + 4, CTX)
E.mu.mem_write(S['OCC_g_seam_on'], b'\1'); E.w32(S['g_cur_ms'], 0)          # task 041: the crash state line's seam= key
n0 = set(dirs); want = B + 'crash_%04d' % E.r32(S['g_pt_next']); io.clear(); E.call(S['crash_filter'], args=(PTRS,))
E.mu.mem_write(S['OCC_g_seam_on'], b'\0')
seq = [(x[0], x[1].rsplit('\\', 1)[-1]) for x in io if x[0] in ('flush', 'close', 'open') and x[1].startswith(want + '\\')]
new = sorted(d for d in dirs - n0); CR = new[0] if new else '?'
cr = files.get(CR + '\\crash.txt', b'').decode()
check('folder crash_NNNN (shared counter), crash.txt + state.txt', new == [want] and CR + '\\state.txt' in files, str(new))
check('crash.txt: tag, code, address, mod/game, registers', cr.startswith('HALO HD CRASH LOG (%s)' % TAG) and 'exception=C0000005 address=003B6123' in cr
      and 'in MOD code' in cr and 'eip=003B6123' in cr)
check('crash.txt state line: ms= then seam= (g_seam_on, task 041) then bb=', ' ms=00000000 geaa=00000001 bb=' in cr, [l for l in cr.splitlines() if 'ms=' in l][:1])
check('no D:\\crash.log (the folder replaces it)', '\\??\\D:\\crash.log' not in files)
check('crash state.txt has the player position', '  pos=1.500 -2.250 3.000' in files[CR + '\\state.txt'].decode())
check('fault in mod code, interrupts on: best-effort last-frame screen.bmp (after the text files)', len(files.get(CR + '\\screen.bmp', b'')) == 54 + 1280 * 720 * 4
      and [k for k in files if k.startswith(CR)][-1].endswith('screen.bmp'))
check('crash.txt and state.txt flushed (and closed) before the screenshot is opened', seq[:6] == [('open', 'crash.txt'), ('flush', 'crash.txt'), ('close', 'crash.txt'),
      ('open', 'state.txt'), ('flush', 'state.txt'), ('close', 'state.txt')] and seq[6:7] == [('open', 'screen.bmp')], str(seq))
def crash_case(eip, efl, hang=False):   # -> (folder, screen.bmp written, crash_filter returned)
    E.w32(S['g_in_crash'], 0); E.w32(REC + 0xC, eip); E.w32(CTX + 0x208 + 4 * 7, eip); E.w32(CTX + 0x208 + 4 * 9, efl)
    if hang: E.w32(0x18F800, 0x56)                                       # the GPU never reaches the fence
    n0 = set(dirs); E.call(S['crash_filter'], args=(PTRS,)); ret = mu.reg_read(UC_X86_REG_EIP) == EMU_RET
    E.w32(0x18F800, 0x55); E.w32(REC + 0xC, 0x3B6123); E.w32(CTX + 0x208 + 4 * 7, 0x3B6123); E.w32(CTX + 0x208 + 4 * 9, 0x10246)
    new = sorted(dirs - n0); d = new[0] if new else '?'
    return d, d + '\\screen.bmp' in files, ret, d + '\\state.txt' in files
d_, shot, ret, st_ = crash_case(0x185000, 0x10246)
check('fault inside D3D (0x185000): crash files, no screenshot', st_ and not shot, d_)
d_, shot, ret, st_ = crash_case(0x3B6123, 0x10046)
check('fault with interrupts off (IF=0): crash files, no screenshot', st_ and not shot, d_)
tsc = [0]
def rdtsc_hook(uc, addr, size, ud):   # deterministic TSC: +1 ms (733 MHz) per read
    if size == 2 and bytes(uc.mem_read(addr, 2)) == b'\x0f\x31':
        tsc[0] += 733000; uc.reg_write(UC_X86_REG_EAX, tsc[0] & 0xFFFFFFFF); uc.reg_write(UC_X86_REG_EDX, 0); uc.reg_write(UC_X86_REG_EIP, addr + 2)
hk = mu.hook_add(UC_HOOK_CODE, rdtsc_hook)
d_, shot, ret, st_ = crash_case(0x3B6123, 0x10246, hang=True)
mu.hook_del(hk)
check('GPU never idle: the crash-path wait gives up (0.5 s), filter returns, no screenshot', ret and st_ and not shot and E.r32(S['g_pt_idle_to']) == 1, d_)
check('XAPI filter returns EXCEPTION_CONTINUE_SEARCH', mu.reg_read(UC_X86_REG_EAX) == 0)

print('== crash: #UD executed by the CPU (BUG-003)')
E.w32(S['g_in_crash'], 0)
UD = 0x80F10000
mu.mem_write(UD, bytes.fromhex('b811111111' 'bb22222222' 'b933333333' 'ba44444444' 'be55555555' 'bf66666666' 'bd77777777' 'fd' '0f0b' '90'))   # regs; std; ud2
UDI = UD + 36
REGS = [UC_X86_REG_EAX, UC_X86_REG_EBX, UC_X86_REG_ECX, UC_X86_REG_EDX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP, UC_X86_REG_ESP,
        UC_X86_REG_EFLAGS, UC_X86_REG_CS, UC_X86_REG_DS, UC_X86_REG_ES, UC_X86_REG_FS, UC_X86_REG_GS, UC_X86_REG_SS]
trap, at = [], {}
def invalid(uc, ud):   # the CPU: #UD -> IDT gate 6 (interrupt gate: frame EIP CS EFLAGS, then IF cleared)
    eip = uc.reg_read(UC_X86_REG_EIP); base = uc.reg_read(UC_X86_REG_IDTR)[1]
    g0, g1 = struct.unpack('<II', uc.mem_read(base + 48, 8)); h = (g0 & 0xFFFF) | (g1 & 0xFFFF0000)
    fl = uc.reg_read(UC_X86_REG_EFLAGS) | 0x200
    sp = uc.reg_read(UC_X86_REG_ESP) - 12; uc.mem_write(sp, struct.pack('<III', eip, 8, fl))
    uc.reg_write(UC_X86_REG_ESP, sp); uc.reg_write(UC_X86_REG_EFLAGS, fl & ~0x200); uc.reg_write(UC_X86_REG_EIP, h); trap.append((hex(eip), hex(h))); return True
def entry(uc, addr, size, ud):
    if addr == S['pt_ud_trap'] and not at: at['regs'] = [uc.reg_read(r) for r in REGS]; at['frame'] = bytes(uc.mem_read(uc.reg_read(UC_X86_REG_ESP), 12))
hid = mu.hook_add(UC_HOOK_INSN_INVALID, invalid); hid2 = mu.hook_add(UC_HOOK_CODE, entry)
sk0 = E.r32(S['g_pt_crshot_skip'])
mu.reg_write(UC_X86_REG_ESP, 0x50F000); n0 = set(dirs); want = B + 'crash_%04d' % E.r32(S['g_pt_next'])
mu.emu_start(UD, EMU_RET, count=5_000_000)
mu.hook_del(hid); mu.hook_del(hid2)
out = [mu.reg_read(r) for r in REGS]; frame = bytes(mu.mem_read(mu.reg_read(UC_X86_REG_ESP), 12))
mu.reg_write(UC_X86_REG_EFLAGS, 0x2)                                       # (the kernel would; DF must not leak into later calls)
FL = struct.unpack('<III', at['frame'])[2] if at else 0
new = sorted(d for d in dirs - n0); CR = new[0] if new else '?'
cr = files.get(CR + '\\crash.txt', b'').decode()
check('the CPU fault reached pt_ud_trap', trap == [(hex(UDI), hex(S['pt_ud_trap']))], str(trap))
check('crash_NNNN: crash.txt + state.txt', new == [want] and CR + '\\state.txt' in files, str(new))
check('crash.txt: STATUS_ILLEGAL_INSTRUCTION at the ud2', 'exception=C000001D address=%08X' % UDI in cr and 'in GAME/kernel code' in cr)
check('crash.txt: registers / flags of the faulting code (DF, IF set)', all(x in cr for x in ('eax=11111111', 'ebx=22222222', 'ecx=33333333', 'edx=44444444',
      'esi=55555555', 'edi=66666666', 'ebp=77777777', 'eip=%08X' % UDI, 'efl=%08X' % FL, 'esp=0050F000')) and FL & 0x600 == 0x600)
check('crash.txt: code bytes at eip (std; ud2)', 'FD777777 00900B0F' in cr)
names = ['eax', 'ebx', 'ecx', 'edx', 'esi', 'edi', 'ebp', 'esp', 'eflags', 'cs', 'ds', 'es', 'fs', 'gs', 'ss']
diff = [(names[i], hex(a), hex(b)) for i, (a, b) in enumerate(zip(at.get('regs', []), out)) if a != b]
check('kernel #UD handler reached with every GPR, EFLAGS (DF set, IF clear), segment unchanged', mu.reg_read(UC_X86_REG_EIP) == EMU_RET and bool(at) and not diff, str(diff))
check('... and the trap frame (EIP CS EFLAGS) unchanged on its stack', frame == at.get('frame') and frame[:8] == struct.pack('<II', UDI, 8), frame.hex())
check('fault in the kernel range: no crash screenshot attempted', CR + '\\screen.bmp' not in files and E.r32(S['g_pt_crshot_skip']) == sk0 + 1)
n0 = set(dirs); E.call(S['crash_filter'], args=(PTRS,))
check('a second crash (XAPI filter after the gate) adds nothing', dirs == n0)
# task 033b fix r2: a mod file call in flight (fx_busy) re-enters the file system: no folder at all (a kernel-range fault alone still writes the text files, above)
E.w32(S['OCC_fx_busy'], 1); d_, shot, ret, st_ = crash_case(0x3B6123, 0x10246); E.w32(S['OCC_fx_busy'], 0)
check('crash with a mod file call in flight (fx_busy): no crash folder, no screenshot, the filter returns', d_ == '?' and not shot and not st_ and ret, d_)
d_, shot, ret, st_ = crash_case(0x80012345, 0x10246)
check('kernel-range fault (filter path), fx_busy clear: crash.txt + state.txt written, no screenshot', st_ and not shot and ret and d_ + '\\crash.txt' in files, d_)

if FLAVOUR == 'ptagent':
    print('== PTAGENT (task 011b): crash evidence first, then the relaunch; the #UD entry restored across it')
    HRTF = 0x80050000; mu.mem_write(HRTF, bytes.fromhex('558bec8b4508')); E.w32(S['ptr_HalReturnToFirmware'], HRTF)
    mu.mem_write(S['g_hrtf_orig'], bytes.fromhex('558bec8b4508'))
    ev = []
    def folder_state():
        nw = sorted(x for x in dirs - n_base if 'crash_' in x); d = nw[0] if nw else None
        return (d is not None and d + '\\crash.txt' in files and d + '\\state.txt' in files, d is not None and d + '\\screen.bmp' in files, '\\??\\D:\\crash.log' in files)
    def idt_gate(): return (E.r32(IDT + 48) & 0xFFFF) | (E.r32(IDT + 52) & 0xFFFF0000)
    def stop(): E.w32(mu.reg_read(UC_X86_REG_ESP), EMU_RET)
    E.stubs[S['OCC_telem_crash_send']] = ('crash_send', 0, lambda a: ev.append(('send', folder_state()[0], E.r32(mu.reg_read(UC_X86_REG_ESP) + 8) > 0)))   # cdecl: the caller pops the args
    E.stubs[S['OCC_telem_relaunch_arm']] = ('relaunch_arm', 0, lambda a: ev.append(('arm', folder_state())) or 1)
    E.stubs[HRTF] = ('HalReturnToFirmware', 1, lambda a: ev.append(('kexec', folder_state(), idt_gate(), a[0])))
    E.stubs[S['cold_boot_handler']] = ('cold_boot_handler', 0, lambda a: stop())
    E.w32(S['OCC_telem_pc_mac_ok'] & ~3, E.r32(S['OCC_telem_pc_mac_ok'] & ~3)); mu.mem_write(S['OCC_telem_pc_mac_ok'], b'\x01')   # hw.py connected
    E.w32(S['OCC_telem_presents'], 5000); orig = E.r32(S['g_pt_ud_orig'])
    def agent_crash(kind):
        global n_base
        ev.clear(); n_base = set(dirs); E.w32(S['g_in_crash'], 0); mu.reg_write(UC_X86_REG_ESP, 0x50F000)
        if kind == 'av': E.call(S['crash_filter'], args=(PTRS,))
        else:
            h = mu.hook_add(UC_HOOK_INSN_INVALID, invalid); mu.reg_write(UC_X86_REG_ESP, 0x50F000)
            mu.emu_start(UD, EMU_RET, count=5_000_000); mu.hook_del(h); mu.reg_write(UC_X86_REG_EFLAGS, 0x2)
        return list(ev)
    r = agent_crash('av'); k = [e[0] for e in r]
    check('access violation, PC connected: send -> arm -> kexec, each once, in that order', k == ['send', 'arm', 'kexec'], str(k))
    check('... the report went out BEFORE the folder exists, the relaunch only AFTER crash.txt + state.txt + screen.bmp',
          r[0][1] is False and r[1][1][:2] == (True, True) and r[2][1][:2] == (True, True), str(r))
    check('... no D:\\crash.log (the folder replaced it); kexec with ReturnFirmwareQuickReboot (2)', r[2][1][2] is False and r[2][3] == 2)
    check('kexec restored the kernel #UD entry (gate = original handler, type unchanged), g_pt_ud_orig cleared',
          r[2][2] == orig and E.r32(IDT + 52) & 0xFFFF == 0x8E00 and E.r32(S['g_pt_ud_orig']) == 0, hex(r[2][2]))
    mu.mem_write(S['g_hrtf_orig'], bytes.fromhex('558bec8b4508'))
    E.w32(S['g_pt_ud_orig'], 0); E.call(S['pt_idt_hook'])      # the relaunched image's boot: hooks the (restored) entry
    check('relaunched boot: gate -> pt_ud_trap, kernel handler recorded correctly (not pt_ud_trap)', idt_gate() == S['pt_ud_trap'] and E.r32(S['g_pt_ud_orig']) == orig)
    E.w32(S['g_pt_ud_orig'], 0); E.call(S['pt_idt_hook'])      # IDT entry still ours (restore failed / not run): refuse
    check('pt_idt_hook refuses when the entry already is pt_ud_trap (no self-chain)', idt_gate() == S['pt_ud_trap'] and E.r32(S['g_pt_ud_orig']) == 0)
    E.w32(S['g_pt_ud_orig'], orig)
    mu.mem_write(UD, bytes.fromhex('b811111111' 'bb22222222' 'b933333333' 'ba44444444' 'be55555555' 'bf66666666' 'bd77777777' 'fd' '0f0b' '90'))
    r = agent_crash('ud'); k = [e[0] for e in r]
    check('#UD, PC connected: send -> arm -> kexec, in that order', k == ['send', 'arm', 'kexec'], str(k))
    check('... crash.txt + state.txt written before the relaunch (kernel-range fault: no screenshot)',
          r[0][1] is False and r[1][1] == (True, False, False) and r[2][1] == (True, False, False), str(r))
    check('... the #UD entry is the kernel original again at the kexec', r[2][2] == orig, hex(r[2][2]))
    E.w32(S['g_pt_ud_orig'], 0); E.call(S['pt_idt_hook'])      # re-arm for the rest of the run
    # no folder possible (D: not writable for the folder): crash.log fallback, then still the relaunch
    DENY.append('crash_'); r = agent_crash('av'); DENY.clear(); k = [e[0] for e in r]
    check('no crash folder possible: D:\\crash.log is written, then arm -> kexec', k == ['send', 'arm', 'kexec'] and r[1][1][2] is True and r[2][1][2] is True, str(r))
    files.pop('\\??\\D:\\crash.log', None)
    mu.mem_write(S['OCC_telem_pc_mac_ok'], b'\0'); r = agent_crash('av'); k = [e[0] for e in r]
    check('PC not connected: folder first, then arm -> kexec (the console still recovers)', k == ['send', 'arm', 'kexec'] and r[1][1][:2] == (True, True), str(r))
    for a in (S['OCC_telem_crash_send'], S['OCC_telem_relaunch_arm'], HRTF, S['cold_boot_handler']): del E.stubs[a]
    E.w32(S['g_in_crash'], 0); E.w32(S['OCC_telem_presents'], 0)
    E.w32(S['g_pt_ud_orig'], 0); E.call(S['pt_idt_hook'])      # kexec put the kernel entry back: hook it again for the rest

print('== crash with garbage game pointers (pointer validation in the C formatter)')
E.w32(S['g_in_crash'], 0); sv = [(a_, E.r32(a_)) for a_ in (0x2FAD28, 0x2F8CA0, 0x27629C, 0x276794, 0x2FC6AC)]
E.w32(0x2FAD28, 0x90000000); E.w32(0x2F8CA0, 0x90001000); E.w32(0x27629C, 0x90002000); E.w32(0x276794, 0x90003000)
n0 = set(dirs)
try:
    E.call(S['crash_filter'], args=(PTRS,)); ok = True; err = ''
except UcError as e: ok = False; err = str(e)
new = sorted(d for d in dirs - n0); stg = files.get((new[0] if new else '?') + '\\state.txt', b'').decode()
check('no fault while formatting; unreadable chain reported, not read', ok and 'player0: handle=12340002 unit=FFFFFFFF (no unit)' in stg and 'game: no game time' in stg
      and 'difficulty=?' in stg, err or [l for l in stg.splitlines() if l.startswith(('player0', 'game'))])
for a_, v_ in sv: E.w32(a_, v_)

print('== no writable D: (DVD): snapshot fails cleanly')
dirs.discard(B[:-1]); dirs.discard('\\??\\D:'); E.w32(S['g_in_crash'], 0)
press(); E.call(S['dbg_present_tick']); release()
nt = E.mem(S['g_pt_ntext'], 128).decode('utf-16le').split('\0')[0]
check('notice "FAILED", nothing requested, idle', nt.startswith('BUG SNAPSHOT FAILED') and E.r32(S['g_pt_state']) == 0 and mu.mem_read(0x2E36B5, 1)[0] == 0, repr(nt))
dirs.add('\\??\\D:')

print('== per-frame cost (includes task 103 dev accounting; <200 instructions for PT sites)')
cnt = [0]
def count(uc, addr, size, ud): cnt[0] += 1
def cost(fn, **kw):
    h = mu.hook_add(UC_HOOK_CODE, count); cnt[0] = 0; E.call(S[fn], **kw); mu.hook_del(h); return cnt[0]
mu.mem_write(GT + 2, b'\0'); E.w32(TICK, 900000)    # no notice, not paused
c_tick = cost('pt_tick'); c_ovl = cost('pt_overlay_flags'); c_fr = cost('OCC_pt_frame', args=(33333, 20000, 30000))
total = c_tick + c_ovl + c_fr + 4 + 3     # + the call sites (pt_tick, pt_overlay_flags) + the loading flag copy
check('idle per-frame work: pt_tick %d + overlay test %d + pt_frame %d (+7) instructions' % (c_tick, c_ovl, c_fr), total < 200,
      '= %d instructions ~ %.2f us at 733 MHz (1 IPC worst case)' % (total, total / 733.0))
mu.mem_write(GT + 2, b'\x01'); E.call(S['pt_overlay_flags'])
check('paused in a level: build tag shown (flag 2)', mu.reg_read(UC_X86_REG_EAX) == 2)
tt = E.mem(S['g_pt_tagtext'], 120).decode('utf-16le').split('\0')[0]
check('tag text', tt == ('PLAYTEST+AGENT (NOT FOR TESTERS) ' if 'ptagent' in FLAVOUR else 'PLAYTEST BUILD ') + TAG, repr(tt))
print('== ini pt_test_crash (HW checklist 3)')
files['\\??\\D:\\halo_hd.ini'] = b'res_sp=3\r\npt_test_crash=2\r\n'
E.call(S['ini_load'])
check('ini pt_test_crash=2 read', E.r32(S['g_pt_test_crash']) == 2)
E.w32(S['g_in_crash'], 0); n0 = set(dirs); trap.clear()
hid = mu.hook_add(UC_HOOK_INSN_INVALID, invalid)
press(); mu.reg_write(UC_X86_REG_ESP, 0x50F000 - 4); E.w32(0x50F000 - 4, EMU_RET); mu.emu_start(S['dbg_present_tick'], EMU_RET, count=5_000_000); release()
mu.hook_del(hid)
cr = [d + "\\crash.txt" for d in dirs - n0 if "crash_" in d]
check('mode 2: the button runs ud2 -> crash folder via the gate', len(trap) == 1 and trap[0][1] == hex(S['pt_ud_trap']) and len(cr) == 1
      and 'exception=C000001D' in files[cr[0]].decode(), str(cr))
E.w32(S['g_in_crash'], 0); E.w32(S['g_pt_test_crash'], 3); E.w32(S['g_pt_state'], 0)
press(); E.call(S['dbg_present_tick']); release()
last = [E.r32(S['g_bc'] + ((E.r32(S['g_bc_next']) - j) & 31) * 16 + 4) for j in (3, 2, 1)]
check('mode 3 (SSE2 movd; the emulator CPU has SSE2): returns, TEST_CRASH logged, snapshot follows', last == [12, 11, 6] and E.r32(S['g_pt_state']) == 1, str(last))
E.w32(S['g_pt_test_crash'], 0); mu.mem_write(0x2E36B5, b'\0'); E.call(S['dbg_present_tick'])

print('== state.txt parts: worst case fits (PT_C_MAX / PT_ASM_MAX)')
for i in range(40):
    mu.reg_write(UC_X86_REG_EDX, 0xFFFFFFFF); mu.reg_write(UC_X86_REG_ECX, 0xFFFFFFFF); E.w32(0x1F8C70, 0xFFFFFFFF); E.call(S['bc_add'], eax=12)
E.w32(S['g_shot_custom'], 0xFFFF); mu.mem_write(S['g_popts_dis'], b'\xff')
for i in range(1024): E.call(S['OCC_pt_frame'], args=(9765, 6553500, 6553500))   # 1024 frames < 10 s: every line listed
WB = 0x80D80000; mu.reg_write(UC_X86_REG_EDI, WB); E.call(S['pt_state_build']); end = mu.reg_read(UC_X86_REG_EDI)
txt = E.mem(WB, end - WB).decode(errors='replace'); cpart = txt.index('settings: ') - txt.index('\r\n') - 2
apart = len(txt) - cpart
check('C part %d <= PT_C_MAX %d (1024 frame lines, not truncated)' % (cpart, E.r32(S['pt_c_max_v'])), cpart <= E.r32(S['pt_c_max_v']) and txt.count('\r\n9.7 655.3 655.3') == 1024)
check('asm part (header, settings, mod state, 32 longest events) %d <= PT_ASM_MAX %d' % (apart, E.r32(S['pt_asm_max_v'])), apart <= E.r32(S['pt_asm_max_v']) and E.r32(S['g_pt_capped']) == 0)

if len(sys.argv) >= 5:
    print('== idle frame vs release (including dev accounting: <1 us at 733 MHz / 1 IPC)')
    def frame_cost(Em, St):
        tsc = [0]
        def rd(uc, addr, size, ud):
            if size == 2 and bytes(uc.mem_read(addr, 2)) == b'\x0f\x31':
                tsc[0] += 1000; uc.reg_write(UC_X86_REG_EAX, tsc[0] & 0xFFFFFFFF); uc.reg_write(UC_X86_REG_EDX, 0); uc.reg_write(UC_X86_REG_EIP, addr + 2)
        Em.mu.hook_add(UC_HOOK_CODE, rd)
        Em.call(St['apply_static_patches']); Em.call(St['res_boot_init'])
        if 'dev_boot' in St: Em.call(St['dev_boot'])
        Em.w32(St['g_tsc_per_us'], 733); Em.w32(0x1D6680, 0x80B00000); Em.w32(0x80B00000, 5000)
        Em.w32(0x2F8CA0, 0x80E40000); Em.mu.mem_write(0x80E40000, bytes([1, 1, 0])); Em.mu.mem_write(0x2DEA24, b'\0\0')
        n = [0]
        def cnt(uc, addr, size, ud): n[0] += 1
        out = []
        for f in range(40):
            tsc[0] += 24_442_000                    # 33.3 ms at 733 MHz between frames
            h = Em.mu.hook_add(UC_HOOK_CODE, cnt) if f >= 20 else None; n[0] = 0
            Em.call(St['dbg_overlay_late']); Em.call(St['dbg_present_tick'])
            if h: Em.mu.hook_del(h); out.append(n[0])
        return out
    R = Emu(sys.argv[3], sys.argv[4]); RS = R.S
    P2 = Emu(sys.argv[1], sys.argv[2])                  # fresh, as R
    cp, cr_ = frame_cost(P2, P2.S), frame_cost(R, RS)
    d = sum(cp) / len(cp) - sum(cr_) / len(cr_)
    check('idle frame (overlay + present tick, gov_frame incl.): playtest %d vs release %d instructions' % (sum(cp) // len(cp), sum(cr_) // len(cr_)),
          0 <= d < 733, '+%.0f instructions/frame ~ %.2f us at 733 MHz' % (d, d / 733.0))
print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
