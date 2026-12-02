#!/usr/bin/env python3
"""Emulate (unicorn) the v2.2 static patcher + mod_ui_inject against real ui.map tag data,
then walk the resulting widget trees and exercise init/save/list-update fns.
usage: python3 tests/emu_menu.py builds/<tag>.xbe builds/<tag>.map re/maps/ui.dec"""
import sys, struct, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from unicorn import *; from unicorn.x86_const import *
from xbe_info import parse
from halomap import HaloMap
exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0])   # task 008: EMU_STUB / EMU_RET from the shared harness (its Emu / load_syms are not used here)
xbe, mapf, uimap = sys.argv[1:4]
D, H, S = parse(xbe)
SYM = {}
for line in open(mapf):
    p = line.split()
    if len(p) == 3:
        try: SYM[p[2]] = int(p[1], 16)
        except: pass
M = HaloMap(uimap)
mu = Uc(UC_ARCH_X86, UC_MODE_32)
mu.mem_map(0, 0x400000); mu.mem_map(0x400000, 0x100000)   # telem11: debug caves end past 0x400000
mu.mem_write(0x10000, D[:0x1000])
for s in S: mu.mem_write(s['va'], D[s['ra']:s['ra'] + s['rs']])
TAGVA = 0x803A6000; tagdata = M.d[M.idx_off:]
mu.mem_map(0x80000000, 0x2000000)
mu.mem_write(TAGVA, tagdata)
SCR = 0x81800000                             # fake contiguous alloc
STACK = 0x500000; mu.mem_map(STACK, 0x10000)
RET = EMU_RET
def w32(a, v): mu.mem_write(a, struct.pack('<I', v & 0xffffffff))
def r32(a): return struct.unpack('<I', mu.mem_read(a, 4))[0]
def r16(a): return struct.unpack('<H', mu.mem_read(a, 2))[0]
def hk(uc, addr, size, ud):
    if addr == 0x189F80:                      # D3D GetDisplayCapabilities stub
        sp = uc.reg_read(UC_X86_REG_ESP); r = struct.unpack('<I', uc.mem_read(sp, 4))[0]
        uc.reg_write(UC_X86_REG_EAX, 0); uc.reg_write(UC_X86_REG_ESP, sp + 4); uc.reg_write(UC_X86_REG_EIP, r); return
    b = bytes(uc.mem_read(addr, 3))
    if b[:2] == b'\x0f\x20': uc.reg_write(UC_X86_REG_EAX, 0x8001003b); uc.reg_write(UC_X86_REG_EIP, addr + 3)
    elif b[:2] == b'\x0f\x22': uc.reg_write(UC_X86_REG_EIP, addr + 3)
    elif b[0] in (0xfa, 0xfb): uc.reg_write(UC_X86_REG_EIP, addr + 1)
mu.hook_add(UC_HOOK_CODE, hk)
# task 098: a fake xboxkrnl export table at 0x80010000 (the layout the other suites use: e_lfanew 0x80, export dir RVA 0x1000,
# base ordinal 1, functions RVA 0x2000) - telem's C module calls kx_export (fr_load: 181 MmQueryStatistics on the save path);
# without it kx_export parsed zeros and jumped into the tag data. Export o -> 0x80040000 + 16 * o; unstubbed ones stop the run.
KX = {181: ('MmQueryStatistics', 1)}
w32(0x80010000 + 0x3C, 0x80); w32(0x80010000 + 0x80 + 0x78, 0x1000); w32(0x80011000 + 0x10, 1); w32(0x80011000 + 0x1C, 0x2000)
for _o in range(1, 400): w32(0x80012000 + 4 * (_o - 1), 0x80040000 + 16 * _o - 0x80010000)
def kx_hk(uc, addr, size, ud):
    o = (addr - 0x80040000) // 16
    if o not in KX: print('emu_menu: unstubbed kernel export %d called' % o); uc.emu_stop(); return
    sp = uc.reg_read(UC_X86_REG_ESP); r = struct.unpack('<I', uc.mem_read(sp, 4))[0]
    uc.reg_write(UC_X86_REG_EAX, 0); uc.reg_write(UC_X86_REG_ESP, sp + 4 + 4 * KX[o][1]); uc.reg_write(UC_X86_REG_EIP, r)
mu.hook_add(UC_HOOK_CODE, kx_hk, begin=0x80040010, end=0x80040000 + 16 * 400)
def call(fn, ecx=None, args=()):
    sp = STACK + 0xF000
    for a in reversed(args): sp -= 4; w32(sp, a)
    sp -= 4; w32(sp, RET)
    mu.reg_write(UC_X86_REG_ESP, sp)
    if ecx is not None: mu.reg_write(UC_X86_REG_ECX, ecx)
    try: mu.emu_start(fn, RET, count=5_000_000)
    except UcError as e:
        eip = mu.reg_read(UC_X86_REG_EIP)
        near = max((v, k) for k, v in SYM.items() if v <= eip)
        print('FAULT', e, 'eip', hex(eip), '= %s+0x%x' % (near[1], eip - near[0]),
              {r: hex(mu.reg_read(getattr(UC_X86_REG_E, 'x', 0) or 0)) for r in []},
              'eax=%x ebx=%x ecx=%x edx=%x esi=%x edi=%x ebp=%x' % tuple(mu.reg_read(x) for x in (UC_X86_REG_EAX,UC_X86_REG_EBX,UC_X86_REG_ECX,UC_X86_REG_EDX,UC_X86_REG_ESI,UC_X86_REG_EDI,UC_X86_REG_EBP)))
        raise
    return mu.reg_read(UC_X86_REG_EAX)
# 1. static patcher
call(SYM['apply_static_patches'])
print('static mismatches:', r32(SYM['static_patch_mismatches']))
print('hook @58dd4 ->', hex(0x58dd9 + struct.unpack('<i', mu.mem_read(0x58dd5, 4))[0]), 'expect', hex(SYM['ui_map_load_hook']))
for nm, a in [('ev3', 0x20903C), ('ev4', 0x209040), ('gdi2', 0x208938)]: print(nm, hex(r32(a)))
# 2. scratch + globals as the engine leaves them after map_load
w32(SYM['g_ui_scratch'], SCR)
w32(0x2DF1C4, TAGVA); w32(0x39CE24, r32(TAGVA))
call(SYM['mod_ui_inject'])
st = r32(SYM['g_ui_inject_status']); print('inject status', st, 'count', r32(SYM['g_ui_inject_count']), 'scratch used', hex(r32(SYM['g_ui_bump']) - SCR))
assert st == 1
# 3. walk trees via NEW tag array (python reader over emulated memory)
TARR = r32(0x39CE24); CNT = r32(TAGVA + 0xC)
print('tag array', hex(TARR), 'count', CNT)
def tag(id_):
    e = TARR + (id_ & 0xffff) * 32
    assert r32(e + 0xC) == id_, 'id mismatch %x' % id_
    return e
def cstr(a):
    b = bytes(mu.mem_read(a, 128)); return b.split(b'\0')[0].decode('latin1')
def ustr(id_):
    d = r32(tag(id_) + 0x14); n = r32(d); p = r32(d + 4)
    return [bytes(mu.mem_read(r32(p + i*20 + 12), r32(p + i*20))).decode('utf-16le').rstrip('\0') for i in range(n)]
TYPES = ['container', 'text box', 'spinner', 'column list']
def dump(id_, ind=0, vo=0):
    e = tag(id_); d = r32(e + 0x14); pad = '  ' * ind
    ty = r16(d); b = struct.unpack('<4h', mu.mem_read(d + 0x24, 8))
    us = r32(d + 0xEC + 0xC); si = struct.unpack('<h', mu.mem_read(d + 0x12E, 2))[0]
    txt = ''
    if us != 0xffffffff:
        L = ustr(us); txt = repr(L[si]) if 0 <= si < len(L) else 'BADIDX %d/%d' % (si, len(L))
    print('%s%s %s v=%d bounds=%s %s  [%s]' % (pad, TYPES[ty] if ty < 4 else ty, hex(id_), vo, b, txt, cstr(r32(e + 0x10)).split('\\')[-1]))
    if ty == 2: print('%s   arrows hdr=%s ftr=%s' % (pad, struct.unpack('<4h', mu.mem_read(d + 0x174, 8)), struct.unpack('<4h', mu.mem_read(d + 0x17C, 8))))
    xd = r32(d + 0x1A4 + 0xC)
    if xd != 0xffffffff:
        hd = r32(tag(xd) + 0x14); hu = r32(hd + 0xEC + 0xC)
        print('%s   extdesc %x bounds=%s help strings:' % (pad, xd, struct.unpack('<4h', mu.mem_read(hd + 0x24, 8))))
        if hu != 0xffffffff:
          for i, h in enumerate(ustr(hu)): print('%s     [%d] %r' % (pad, i, h))
    ne, pe = r32(d + 0x54), r32(d + 0x58)
    for i in range(ne):
        q = pe + i * 72
        print('%s   ev type=%d fn=%d flags=%x widget=%x' % (pad, r16(q + 4), r16(q + 6), r32(q), r32(q + 0x14)))
    ng, pg = r32(d + 0x48), r32(d + 0x4C)
    for i in range(ng): print('%s   gdi fn=%d' % (pad, r16(pg + i * 36)))
    n, p = r32(d + 0x3E0), r32(d + 0x3E4)
    for i in range(n):
        q = p + i * 80; dump(r32(q + 0xC), ind + 1, struct.unpack('<h', mu.mem_read(q + 0x36, 2))[0])
print('\n--- profile_edit_select_list'); dump(M.find('profile_edit_select_list', 'DeLa')[0]['id'])
ps=r32(M.find('player_profile_edit_screen','DeLa')[0]['data']+0x3E4)
print('blueline ref id %x v=%d' % (r32(ps+7*80+0xC), struct.unpack('<h',mu.mem_read(ps+7*80+0x36,2))[0]))
print('descriptions:', [x[:28] for x in ustr(M.find('profile_edit_descriptions', 'ustr')[0]['id'])])
item = r32(r32(M.find('profile_edit_select_list', 'DeLa')[0]['data'] + 0x3E4) + 4*80 + 0xC)
scr = r32(r32(r32(tag(item) + 0x14) + 0x58) + 0x14)
print('\n--- mod options ROOT screen'); dump(scr)
# follow link rows (row events with a widget dep) to the sub pages
def screen_menu(scr_id):
    d = r32(tag(scr_id) + 0x14); return r32(r32(d + 0x3E4) + 0xC)
root_menu = screen_menu(scr)
md = r32(tag(root_menu) + 0x14); n, p = r32(md + 0x3E0), r32(md + 0x3E4)
subs = []
for i in range(n):
    row = r32(p + i * 80 + 0xC); rd = r32(tag(row) + 0x14)
    if r32(rd + 0x54): subs.append(r32(r32(rd + 0x58) + 0x14))
# v2.9: links on sub pages too (DYNAMIC RESOLUTION -> RESOLUTION RANGE)
k = 0
while k < len(subs):
    md2 = r32(tag(screen_menu(subs[k])) + 0x14); n2, p2 = r32(md2 + 0x3E0), r32(md2 + 0x3E4)
    for i in range(n2):
        row = r32(p2 + i * 80 + 0xC); rd = r32(tag(row) + 0x14)
        if r32(rd + 0x54):
            t = r32(r32(rd + 0x58) + 0x14)
            if t not in subs: subs.append(t); print('  link on sub page %d row %d -> screen %x' % (k, i, t))
    k += 1
for sscr in subs: print('\n--- sub page screen', hex(sscr)); dump(sscr)
# 4. init/save/help on fake instances per page
INST = 0x81C00000; pos = INST + 0x100
def inst(type_, tagid=0):
    global pos; a = pos; pos += 0x60; mu.mem_write(a, b'\0' * 0x60); w32(a, tagid); mu.mem_write(a + 0xE, struct.pack('<H', type_)); return a
w32(0x39CE24, r32(TAGVA)); call(SYM['mod_ui_inject']); print('\nre-entry status', r32(SYM['g_ui_inject_status']))
pages = [root_menu] + [screen_menu(x) for x in subs]
PG = SYM['mod_pages']
for _pi, mid in enumerate(pages):
    _m = inst(3, mid); call(SYM['page_of_menu'], ecx=_m); pi = mu.reg_read(UC_X86_REG_EDX)
    rows_n = r32(PG + pi * 36 + 8); rows = [r32(PG + pi * 36 + 12 + 4 * j) for j in range(rows_n)]
    menu = inst(3, mid); helpbox = inst(1); w32(menu + 0x48, helpbox); prev = 0; sps = []; rinst = []
    for rv in rows:
        r = inst(0); lab = inst(1); w32(r + 0x34, lab); rinst.append(r)
        if rv & 0x8000: sps.append(None)
        else: sp = inst(2); w32(lab + 0x2C, sp); sps.append(sp)
        if prev: w32(prev + 0x2C, r)
        else: w32(menu + 0x34, r)
        prev = r
    call(SYM['mod_opts_init'], ecx=menu, args=(0,))
    init_vals = [r16(x + 0x3C) if x else '-' for x in sps]
    for x in sps:
        if x: mu.mem_write(x + 0x3C, struct.pack('<H', 1))
    call(SYM['mod_opts_save'], ecx=menu, args=(0,))
    helps = []
    for r, x in zip(rinst, sps):
        w32(menu + 0x38, r); call(SYM['gdi2_dispatch'], ecx=menu); helps.append(r16(helpbox + 0x40))
    print('page %d rows %s init %s help idx (value 1) %s' % (pi, [hex(x) for x in rows], init_vals, helps))
    print('   help_base', [r16(SYM['g_help_base'] + (pi * 6 + k) * 2) for k in range(6)], 'spin vals', [r16(x + 0x3C) if x else '-' for x in sps])
# root live apply: TB row (row 2) focused, spinner changed -> setting follows without accept
mu.mem_write(SYM['set_filter'], b'\x00')
menu = inst(3, pages[0]); hb = inst(1); w32(menu + 0x48, hb); rr = []; prev = 0
for rv in [0x8001, 0x8002, 6, 0x8003]:
    r = inst(0); lab = inst(1); w32(r + 0x34, lab); rr.append(r)
    if rv == 6: sp = inst(2); w32(lab + 0x2C, sp); mu.mem_write(sp + 0x3C, struct.pack('<H', 1))
    if prev: w32(prev + 0x2C, r)
    else: w32(menu + 0x34, r)
    prev = r
w32(menu + 0x38, rr[2]); call(SYM['gdi2_dispatch'], ecx=menu)
print('root live apply (none on root now): set_filter =', mu.mem_read(SYM['set_filter'], 1)[0], 'ini dirty', r32(SYM['g_ini_dirty']), 'help', r16(hb + 0x40))
print('settings after saving 1 everywhere:', list(mu.mem_read(SYM['set_res_menu'], 11)))
# 5. list update via dispatcher: edit list instance carries the edit list tag id
lst = inst(3, r32(SYM['g_edit_list_tag'])); ext = inst(0); dtx = inst(1); pic = inst(0)
w32(lst + 0x48, ext); w32(ext + 0x34, dtx); w32(dtx + 0x2C, pic)
kids = [inst(1) for _ in range(6)]
w32(lst + 0x34, kids[0])
for a, b in zip(kids, kids[1:]): w32(a + 0x2C, b)
res = []
for k in kids:
    w32(lst + 0x38, k); call(SYM['gdi2_dispatch'], ecx=lst); res.append((r16(dtx + 0x40), r16(pic + 0x50)))
print('list update (desc,pic) per focus:', res)

# 6. task 017: the ANTI-ALIASING rows skip AA types the row's resolution mode can't use (aa_ok), in both directions.
# task 022 fix round: spinner values are DISPLAY positions (cheapest -> most expensive); aa_p2i / aa_i2p map them to the
# ini value (= ms_types index), which aa_ok / res_compute / the setting bytes use.
print('\n== task 017 / 022: AA spinner (display order) skips invalid entries per resolution mode')
NAA = r32(SYM['list_msaa'])
assert NAA == 10, NAA                               # task 022: + ini value 9 (TFAA 1X; task 041: SEAM); task 056: + 10 (SEAM ADAPTIVE), retired by task 078
P2I = list(mu.mem_read(SYM['aa_p2i'], NAA)); I2P = list(mu.mem_read(SYM['aa_i2p'], NAA))
assert P2I == [0, 9, 1, 3, 5, 6, 2, 4, 7, 8], P2I                 # OFF, SEAM, 2X, 2X Q, 2X SS V/H, 4X, 4X G, 4X SS, 4X SS G (task 078: no SEAM ADAPTIVE)
assert sorted(P2I) == list(range(NAA)) and all(I2P[P2I[q]] == q for q in range(NAA)), (P2I, I2P)
def u16s(a): return bytes(mu.mem_read(a, 80)).decode('utf-16le').split('\0')[0]
want_names = ['OFF', 'GEAA', '2X', '2X QUINCUNX', '2X SS VERTICAL', '2X SS HORIZONTAL', '4X', '4X GAUSSIAN', '4X SUPERSAMPLE', '4X SS GAUSSIAN']
got_names = [u16s(r32(SYM['list_msaa'] + 4 + 4 * q)) for q in range(NAA)]
assert got_names == want_names, got_names
assert all(r32(SYM['help_msaa'] + 4 * q) == SYM['h_aa%d' % P2I[q]] for q in range(NAA))   # help per position = that ini value's
print('   display order:', got_names)
aa_pi = next(i for i in range(len(pages)) if r32(PG + i * 36 + 12) == 3)               # page whose first row is O_MSAA_MENU
aa_rows = [r32(PG + aa_pi * 36 + 12 + 4 * j) for j in range(r32(PG + aa_pi * 36 + 8))]
def aa_page(res_idx, dyn_on):
    for k in ('set_res_menu', 'set_res_sp', 'set_res_mp'): mu.mem_write(SYM[k], bytes([res_idx]))
    mu.mem_write(SYM['set_dyn_sp'], bytes([dyn_on])); mu.mem_write(SYM['set_dyn_mp'], bytes([dyn_on]))
    mu.mem_write(SYM['aa_prev'], b'\xff\xff\xff\xff')
    menu = inst(3, pages[aa_pi]); hb = inst(1); w32(menu + 0x48, hb); prev = 0; rinst = []; sps = []
    for rv in aa_rows:
        r = inst(0); lab = inst(1); w32(r + 0x34, lab); rinst.append(r)
        sp = inst(2); w32(lab + 0x2C, sp); sps.append(sp)
        if prev: w32(prev + 0x2C, r)
        else: w32(menu + 0x34, r)
        prev = r
    return menu, rinst, sps, hb
def eff_valid(res_idx, dyn_on, idx):                # idx = ini value
    mode = 6 if dyn_on else {0: 0, 1: 1, 2: 2, 3: 3, 4: 4}[res_idx]
    mu.reg_write(UC_X86_REG_EAX, idx); mu.reg_write(UC_X86_REG_EBX, mode)
    call(SYM['aa_ok'], ecx=None); return mu.reg_read(UC_X86_REG_EAX)
# init / save map: set_msaa_* (ini value) -> spinner position -> back, every value, all three rows
rt_bad = []
for v in range(NAA):
    menu, rinst, sps, hb = aa_page(3, 0)
    for k in ('set_msaa_menu', 'set_msaa_sp', 'set_msaa_mp'): mu.mem_write(SYM[k], bytes([v]))
    call(SYM['mod_opts_init'], ecx=menu, args=(0,))
    shown = [r16(x + 0x3C) for x in sps[:3]]
    for k in ('set_msaa_menu', 'set_msaa_sp', 'set_msaa_mp'): mu.mem_write(SYM[k], b'\xee')
    call(SYM['mod_opts_save'], ecx=menu, args=(0,))
    back = [mu.mem_read(SYM[k], 1)[0] for k in ('set_msaa_menu', 'set_msaa_sp', 'set_msaa_mp')]
    if shown != [I2P[v]] * 3 or back != [v] * 3: rt_bad.append((v, shown, back))
assert not rt_bad, rt_bad
for k in ('set_msaa_menu', 'set_msaa_sp', 'set_msaa_mp'): mu.mem_write(SYM[k], b'\0')
print('   init / save: ini value -> display position -> the same ini value, every value, MENU / SP / MP rows')
fail_menu = []
for res_idx, dyn_on in [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0), (3, 1)]:
    for row in (0, 1, 2):                              # MENU / SP / MP (the menu row ignores dynamic resolution)
        dyn_eff = dyn_on and row != 0
        valid = [q for q in range(NAA) if eff_valid(res_idx, dyn_eff, P2I[q])]      # positions
        for step in (+1, -1):
            menu, rinst, sps, hb = aa_page(res_idx, dyn_on)
            w32(menu + 0x38, rinst[row]); sp = sps[row]
            mu.mem_write(sp + 0x3C, struct.pack('<H', 0)); call(SYM['gdi2_dispatch'], ecx=menu)
            seen = [0]
            for _ in range(2 * NAA + 1):
                v = r16(sp + 0x3C); nv = (v + step) % NAA                 # the native spinner: +-1 with wrap
                mu.mem_write(sp + 0x3C, struct.pack('<H', nv)); call(SYM['gdi2_dispatch'], ecx=menu)
                seen.append(r16(sp + 0x3C))
            good = all(x in valid for x in seen) and set(seen) == set(valid)
            # order: each press moves to the next valid entry (display order) in the turning direction, wrapping
            order = valid if step > 0 else valid[::-1]
            seq_ok = all(seen[i + 1] == order[(order.index(seen[i]) + 1) % len(order)] for i in range(len(seen) - 1))
            if not (good and seq_ok): fail_menu.append((res_idx, dyn_on, row, step, valid, seen))
        if row == 1:
            print('   res %d dyn %d row SP: offered %s' % (res_idx, dyn_on, [want_names[q] for q in valid]))
# a stored value that is invalid for the mode (ini written for another mode) is moved on when the row gets focus
menu, rinst, sps, hb = aa_page(4, 0); mu.mem_write(sps[1] + 0x3C, struct.pack('<H', I2P[7])); w32(menu + 0x38, rinst[1]); call(SYM['gdi2_dispatch'], ecx=menu)
v1080 = P2I[r16(sps[1] + 0x3C)]
menu, rinst, sps, hb = aa_page(2, 0); mu.mem_write(sps[2] + 0x3C, struct.pack('<H', I2P[8])); w32(menu + 0x38, rinst[2]); call(SYM['gdi2_dispatch'], ecx=menu)
vwide = P2I[r16(sps[2] + 0x3C)]
print('   stored 4X SUPERSAMPLE at 1080I -> plays %d; stored 4X SS GAUSSIAN at 480P WIDE -> plays %d (res_compute plays 2X = 1)' % (v1080, vwide))
assert not fail_menu, fail_menu[:3]
assert v1080 == 0 and vwide == 1, (v1080, vwide)
# task 041: SEAM (ini 9, was TFAA 1X) is offered in every mode, 1080I included (owner D3); stored at 1080I -> stays
for ini_ in (9,):                                    # (task 056's SEAM ADAPTIVE, 10, is retired: task 078)
    assert [eff_valid(ri, dy, ini_) for ri, dy in ((0, 0), (1, 0), (2, 0), (3, 0), (4, 0), (3, 1))] == [1, 1, 1, 1, 1, 1]
    menu, rinst, sps, hb = aa_page(4, 0); mu.mem_write(sps[1] + 0x3C, struct.pack('<H', I2P[ini_])); w32(menu + 0x38, rinst[1]); call(SYM['gdi2_dispatch'], ecx=menu)
    assert r16(sps[1] + 0x3C) == I2P[ini_], r16(sps[1] + 0x3C)
assert [eff_valid(ri, dy, 10) for ri, dy in ((0, 0), (3, 0), (4, 0), (3, 1))] == [0, 0, 0, 0], 'task 078: ini 10 (retired) is not a valid AA type'
print('   SEAM: offered in every mode incl. 1080I (stored there -> stays); 10 (retired SEAM ADAPTIVE) never')
# task 041: the menu shows SEAM at position 1 (right after OFF), ini 9 -> g_seam_on through res_compute in every mode (1080I included),
# no D3D multisample type (exclusive with MSAA), every other entry -> g_seam_on 0; the loading override plays plain
assert got_names[1] == 'GEAA' and P2I[1] == 9 and 'SEAM ADAPTIVE' not in got_names and 'GEAA ADAPTIVE' not in got_names and 10 not in P2I and 'TFAA 1X' not in got_names
SEAMON = None; SEAMFRC = None; SEAMAD = None; SEAMMENU = None   # (SEAMAD: task 056's g_seam_adapt - must be GONE since task 078)
for l_ in open(os.path.splitext(mapf)[0] + '.syms'):                 # (the C module's symbols are in the .syms, not in the asm map)
    q_ = l_.split()
    if len(q_) == 3 and q_[0] == 'OCC_g_seam_on' and q_[1] == 'equ': SEAMON = int(q_[2], 16)
    if len(q_) == 3 and q_[0] == 'OCC_g_seam_force' and q_[1] == 'equ': SEAMFRC = int(q_[2], 16)
    if len(q_) == 3 and q_[0] == 'OCC_g_seam_adapt' and q_[1] == 'equ': SEAMAD = int(q_[2], 16)
    if len(q_) == 3 and q_[0] == 'OCC_g_seam_menu' and q_[1] == 'equ': SEAMMENU = int(q_[2], 16)
assert SEAMON and SEAMMENU and not SEAMAD, 'OCC_g_seam_on / g_seam_menu not in the .syms, or g_seam_adapt still is (task 078)'
sm_res = {}
for mode in (0, 1, 2, 3, 4, 6):
    for ini in range(NAA + 1):                       # (task 078: + the retired 10, which res_compute must treat as out of range = OFF)
        w32(SYM['g_force_plain'], 0); w32(SYM['g_req_msaa'], ini); mu.mem_write(SEAMON, b'\x01' if ini != 9 else b'\x00'); mu.mem_write(SEAMMENU, b'\x05')
        mu.reg_write(UC_X86_REG_EAX, mode); call(SYM['res_compute'])
        sm_res[(mode, ini)] = (mu.mem_read(SEAMON, 1)[0], r32(SYM['g_res_msidx']), r32(SYM['ms_types'] + 4 * r32(SYM['g_res_msidx'])), 0, mu.mem_read(SEAMMENU, 1)[0])
bad_sm = [(k, v) for k, v in sm_res.items() if v[0] != (1 if k[1] == 9 else 0)]
assert not bad_sm, bad_sm[:4]
bad_ad = [(k, v) for k, v in sm_res.items() if v[4] != v[0]]   # g_seam_menu = g_seam_on out of res_compute
assert not bad_ad, bad_ad[:4]
assert all(sm_res[(m, 9)][1] == 9 for m in (0, 1, 2, 3, 4, 6)), 'SEAM stays selected in every mode incl. 1080I (mode 4)'
assert all(sm_res[(m, 9)][2] == 0 for m in (0, 1, 2, 3, 4, 6)), 'SEAM requests no D3D multisample type'
assert all(sm_res[(m, 10)][:3] == (0, 0, 0) for m in (0, 1, 2, 3, 4, 6)), 'task 078: the retired 10 plays as OFF in res_compute (the ini load maps it to 9 before)'
w32(SYM['g_force_plain'], 1); w32(SYM['g_req_msaa'], 9); mu.mem_write(SEAMON, b'\x01'); mu.reg_write(UC_X86_REG_EAX, 3); call(SYM['res_compute'])
assert mu.mem_read(SEAMON, 1)[0] == 0 and mu.mem_read(SEAMMENU, 1)[0] == 0, 'loading override: plain'
w32(SYM['g_force_plain'], 0)
# review fix: the telem override (hw.py seam on / off) survives res_compute; release / playtest have no such byte (the AA menu is the only switch)
if SEAMFRC:
    ov = {}
    for frc in (0, 1, 2):
        for ini in (0, 1, 9):
            for mode in (0, 3, 4, 6):
                w32(SYM['g_force_plain'], 0); w32(SYM['g_req_msaa'], ini); mu.mem_write(SEAMFRC, bytes([frc])); mu.mem_write(SEAMON, b'\x07')
                mu.reg_write(UC_X86_REG_EAX, mode); call(SYM['res_compute'])
                ov[(frc, ini, mode)] = mu.mem_read(SEAMON, 1)[0]
    mu.mem_write(SEAMFRC, b'\x00')
    bad_ov = [(k, v) for k, v in ov.items() if v != (1 if k[0] == 1 else 0 if k[0] == 2 else (1 if k[1] == 9 else 0))]
    assert not bad_ov, bad_ov[:4]
    print('   telem override: force-on with AA OFF stays on, force-off with SEAM selected stays off, 0 follows the menu (res switch / dyn step / map load)')
print('   ini 9 -> g_seam_on 1 (g_seam_menu = g_seam_on) in every mode incl. 1080I (no multisample type); every other value (incl. the retired 10) -> 0; loading override plain')
# finding A: first focus = res_compute's clamp target for EVERY invalid stored value (display == play == save)
bad_clamp = []
for res_idx, dyn_on in [(0, 0), (2, 0), (3, 0), (3, 1), (4, 0)]:
    for stored in range(NAA):
        menu, rinst, sps, hb = aa_page(res_idx, dyn_on); mu.mem_write(sps[1] + 0x3C, struct.pack('<H', I2P[stored])); w32(menu + 0x38, rinst[1])
        call(SYM['gdi2_dispatch'], ecx=menu); shown = P2I[r16(sps[1] + 0x3C)]
        for k in ('g_force_plain',): w32(SYM[k], 0)
        w32(SYM['g_req_msaa'], stored)
        mode = 6 if dyn_on else res_idx
        mu.reg_write(UC_X86_REG_EAX, mode); call(SYM['res_compute'])
        played = r32(SYM['g_res_msidx'])
        if shown != played: bad_clamp.append((res_idx, dyn_on, stored, shown, played))
assert not bad_clamp, bad_clamp[:4]
print('   first focus: shown == played for every stored value x mode')
# non-AA rows and the root page are untouched
menu, rinst, sps, hb = aa_page(3, 0); w32(menu + 0x38, rinst[1]); mu.mem_write(sps[1] + 0x3C, struct.pack('<H', I2P[8])); call(SYM['gdi2_dispatch'], ecx=menu)
assert r16(sps[1] + 0x3C) == I2P[8]
print("   OK: every valid entry reachable in both directions (display order, wrap), invalid ones skipped, 10 entries listed (task 078: SEAM ADAPTIVE removed)")

# #288 / D-arch-77: no uncapped mode, so V-sync OFF is not in the list. The stored value is the list position: 0 ON / 1 SOFT / 2 ADAPTIVE.
# (an old ini's `vsync_* = 0 / 1 / 2 / 3` is rewritten to `vsyn3_* = 0 / 0 / 1 / 2` by fsx.c fx_ini_clean: tests/host/test_ini_vsync.py)
print('\n== #288: VSYNC list = ON / SOFT / ADAPTIVE (no OFF)')
NV = r32(SYM['list_vsync'])
vs_names = [u16s(r32(SYM['list_vsync'] + 4 + 4 * q)) for q in range(NV)]
assert NV == 3 and vs_names == ['ON', 'SOFT', 'ADAPTIVE'], (NV, vs_names)
assert [r32(SYM['help_vsync'] + 4 * q) for q in range(3)] == [SYM['h_vs1'], SYM['h_vs3'], SYM['h_vs2']] and 'h_vs0' not in SYM
assert all(mu.mem_read(SYM[k], 1)[0] == 0 for k in ('set_vsync_menu', 'set_vsync_sp', 'set_vsync_mp', 'set_vsync')), 'every VSYNC row defaults to ON (position 0)'
def cstr(a): return bytes(mu.mem_read(a, 16)).split(b'\0')[0].decode()
assert [cstr(SYM[k]) for k in ('k_vsync_menu', 'k_vsync_sp', 'k_vsync_mp')] == ['vsyn3_menu', 'vsyn3_sp', 'vsyn3_mp']
print('   OK: 3 entries ON / SOFT / ADAPTIVE, help in step, defaults ON, keys vsyn3_*')
