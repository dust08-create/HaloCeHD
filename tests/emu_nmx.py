#!/usr/bin/env python3
"""gov10 node-matrix skip (tick.c nmx_pre / nmx_post + asm nmx_wrap at object_update's CALL 0x8DDF0 @0x8FC07):
skipped only when the inputs and the outputs are unchanged.   usage: emu_nmx.py build.xbe build.map"""
import sys, struct, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
import re as _re
for _l in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    _m = _re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: S[_m.group(1)] = int(_m.group(2), 16)
E.call(S['apply_static_patches'])
print('static mismatches', E.r32(S['static_patch_mismatches']))
fails = []
def check(name, ok, info=''):
    print('  %-80s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
site = E.mem(0x8FC07, 5); tgt = 0x8FC0C + struct.unpack('<i', site[1:])[0]
check('0x8FC07: CALL -> nmx_wrap (or the telem timer nm_wrap)', site[0] == 0xE8 and tgt in (S['nmx_wrap'], S.get('nm_wrap', -1)))
WRAP = S['nmx_wrap']
ARR, HDR, TAGS, OBJ = 0x80A00000, 0x80A01000, 0x80A10000, 0x80A40000
E.w32(0x2FC6AC, ARR); E.mu.mem_write(ARR, bytes(0x100)); E.mu.mem_write(ARR + 0x20, struct.pack('<H', 64)); E.w32(ARR + 0x34, HDR)
E.w32(0x39CE24, TAGS); E.mu.mem_write(TAGS, bytes(0x1000))
DEF, MDL = 0x80A20000, 0x80A21000
def settag(i, addr): E.w32(TAGS + i * 32 + 0x14, addr)
settag(1, DEF); settag(2, MDL); settag(3, 0x80A22000)
E.mu.mem_write(DEF, bytes(0x200)); E.w32(DEF + 0x34, 0x00000002); E.w32(DEF + 0x44, 0xFFFFFFFF)
E.mu.mem_write(MDL, bytes(0x200)); E.w32(MDL + 0xB8, 3)              # 3 nodes
NOFF = 0x200
def mkobj(i, salt=0x1234, parent=0xFFFFFFFF, pnode=0):
    o = OBJ + i * 0x800
    E.mu.mem_write(o, bytes(0x800)); E.w32(o, 0x00000001)
    E.mu.mem_write(o + 0x1A2, struct.pack('<H', NOFF)); E.w32(o + 0x7C, 0xFFFFFFFF)
    for k, v in ((0xC, 1.0), (0x10, 2.0), (0x14, 3.0), (0x24, 1.0), (0x38, 1.0), (0x60, 1.0)): E.mu.mem_write(o + k, struct.pack('<f', v))
    E.w32(o + 0xCC, parent); E.mu.mem_write(o + 0xD0, bytes([pnode]))
    E.mu.mem_write(HDR + i * 12, struct.pack('<HHII', salt, 0, 0, o))
    return (salt << 16) | i, o
calls = []
def node_mats(a):                                     # stand-in for 0x8DDF0: output = f(inputs)
    h = a[0]; i = h & 0xFFFF; o = struct.unpack('<I', E.mem(HDR + i * 12 + 8, 4))[0]
    calls.append(h)
    x = sum(struct.unpack('<16I', E.mem(o, 64))) & 0xFFFFFFFF
    for n in range(3 * 13): E.w32(o + NOFF + 4 * n, (x + n) & 0xFFFFFFFF)
    E.w32(o + 0x50, x)
    return 0
E.stubs[0x8DDF0] = ('node_matrices', 1, node_mats)
E.w32(0x1D66A0, EMU_STUB + 0xF500); E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, lambda a: 0x80D00000)
def upd(h):
    calls.clear(); E.call(WRAP, args=(h,))
    return len(calls) == 1, E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000
E.w32(S['OCC_nmx_on'], 2)
h1, o1 = mkobj(1)
r = [upd(h1) for _ in range(3)]
check('static object: computed once, then skipped (stack balanced)', [c for c, sp in r] == [True, False, False] and all(sp for c, sp in r), str(r))
E.mu.mem_write(o1 + 0x10, struct.pack('<f', 2.5))
check('position changed -> recomputed, then skipped again', [upd(h1)[0], upd(h1)[0]] == [True, False])
E.mu.mem_write(o1 + 0x60, struct.pack('<f', 1.5)); check('scale changed -> recomputed', upd(h1)[0])
E.w32(o1 + 0x84, 0x00050001); check('transition words changed -> recomputed', upd(h1)[0])
E.w32(S['OCC_nmx_on'], 1); x0 = E.r32(S['OCC_nmx_ext'])
E.w32(o1 + NOFF + 8, 0x12345678); upd(h1)
check('verify mode: a node-matrix write the bounds tripwire cannot see is counted (nmx_ext)', E.r32(S['OCC_nmx_ext']) == x0 + 1)
E.w32(S['OCC_nmx_on'], 2); upd(h1)
E.w32(o1 + 0x58, 0x77); check('bounds touched by someone else -> recomputed', upd(h1)[0]) if False else None
E.w32(o1 + 0x50, 0x77); check('bounds (+0x50) touched -> recomputed', upd(h1)[0])
E.w32(o1 + 0x7C, 0x00030003)
check('animated (+0x7C animation graph) -> computed every time', [upd(h1)[0] for _ in range(3)] == [True] * 3)
E.w32(o1 + 0x7C, 0xFFFFFFFF); upd(h1)
DEF2 = 0x80A23000; settag(4, DEF2); E.mu.mem_write(DEF2, bytes(0x200)); E.w32(DEF2 + 0x34, 2); E.w32(DEF2 + 0x44, 3)
hov, oov = mkobj(5); E.w32(oov, 4)
check('object whose tag has overlay functions (+0x44) -> computed every time', [upd(hov)[0] for _ in range(3)] == [True] * 3)
hp, op = mkobj(2); upd(hp); upd(hp)
hc, oc = mkobj(3, parent=hp, pnode=1)
check('attached child: computed, then skipped while the parent matrix holds', [upd(hc)[0], upd(hc)[0]] == [True, False])
E.w32(op + NOFF + 0x34 + 4, 0xABCDEF); check('parent node matrix changed -> child recomputed', upd(hc)[0])
E.mu.mem_write(HDR + 1 * 12, struct.pack('<H', 0x4321)); h1b = (0x4321 << 16) | 1
check('slot reused by a new object (salt) -> computed', upd(h1b)[0])
E.w32(S['OCC_nmx_on'], 1); b0 = E.r32(S['OCC_nmx_bad']); v0 = E.r32(S['OCC_nmx_ver'])
r = [upd(h1b)[0] for _ in range(3)]
check('mode 1 (verify): always computed, would-skips verified, 0 mismatches', r == [True] * 3 and E.r32(S['OCC_nmx_ver']) >= v0 + 2 and E.r32(S['OCC_nmx_bad']) == b0)
E.w32(S['OCC_nmx_on'], 0)
check('mode 0: stock (always computed)', [upd(h1b)[0] for _ in range(2)] == [True] * 2)
# ---- gov10e tick detail (tkd_pre / tkd_post): unseen / far animated bipeds + vehicles, pose every Nth tick
print('== tick detail')
SEEN = 0x80B00000; E.mu.mem_write(SEEN, bytes(8 << 11)); E.w32(S['OCC_ip_seen'], SEEN)
E.mu.mem_write(0x271550, struct.pack('<3f', 0, 0, 0))            # camera 0 at the origin
GT = 0x80B20000; E.w32(0x2F8CA0, GT); E.mu.mem_write(GT, bytes(0x40))
def settick(t): E.w32(GT + 0xC, t)
def mkanim(i, pos, typ=0):
    h, o = mkobj(i); E.mu.mem_write(o + 0x64, bytes([typ])); E.w32(o + 0x7C, 0x00030003)
    E.mu.mem_write(o + 0xC, struct.pack('<3f', *pos)); return h, o
E.w32(S['OCC_nmx_on'], 2); E.w32(S['OCC_gov_tl_lv'], 0)
hb, ob = mkanim(8, (100.0, 0.0, 0.0))
r = []
for t in range(4): settick(t); r.append(upd(hb)[0])
check('tick detail off: an animated far biped is computed every tick', r == [True] * 4)
E.w32(S['OCC_gov_tl_lv'], 1); f0 = E.r32(S['OCC_tkd_full'])
r = []
for t in range(4, 10): settick(t); r.append(upd(hb)[0])
print('  level 1, unseen biped 100 units away, ticks 4-9:', r)
check('level 1: unseen >= 40 units -> every 2nd tick', r.count(True) == 3 and r.count(False) == 3)
check('... the class meter counts its full-rate cost (cycles x 2)', E.r32(S['OCC_tkd_full']) > f0)
# movement on a skipped tick: the stored pose follows
t = 10
while True:
    settick(t); calls.clear(); E.call(WRAP, args=(hb,))
    if not calls: break
    t += 1
pre = list(struct.unpack('<39f', E.mem(ob + NOFF, 39 * 4))); c0 = struct.unpack('<3f', E.mem(ob + 0x50, 12))
E.mu.mem_write(ob + 0xC, struct.pack('<3f', 101.0, 2.0, -3.0))
t += 1
while True:
    settick(t); calls.clear(); E.call(WRAP, args=(hb,))
    if calls: break
    t += 1
# t is a compute tick now; move again and use the next skip
pre = list(struct.unpack('<39f', E.mem(ob + NOFF, 39 * 4))); c0 = struct.unpack('<3f', E.mem(ob + 0x50, 12))
E.mu.mem_write(ob + 0xC, struct.pack('<3f', 102.0, 4.0, -6.0))
settick(t + 1); calls.clear(); E.call(WRAP, args=(hb,))
post = list(struct.unpack('<39f', E.mem(ob + NOFF, 39 * 4))); c1 = struct.unpack('<3f', E.mem(ob + 0x50, 12))
ok_nodes = all(abs(post[k * 13 + 10] - pre[k * 13 + 10] - 1.0) < 1e-3 and abs(post[k * 13 + 11] - pre[k * 13 + 11] - 2.0) < 1e-3 and abs(post[k * 13 + 12] - pre[k * 13 + 12] + 3.0) < 1e-3 for k in range(3))
check('skipped tick: every node position + the bounds centre moved by the object\'s step (1, 2, -3)', not calls and ok_nodes and abs(c1[0] - c0[0] - 1.0) < 1e-3 and abs(c1[2] - c0[2] + 3.0) < 1e-3)
# seen far biped: class 'drawn >= 40' -> full rate at level 1, every 2nd at level 3
hs, os_ = mkanim(9, (0.0, 100.0, 0.0))
fr = E.r32(S['OCC_ip_frame']); hh = ((os_ * 0x9E3779B1) & 0xffffffff) >> (32 - 11)
E.w32(SEEN + 8 * hh, os_); E.w32(SEEN + 8 * hh + 4, fr)
r = []
for t2 in range(40, 46): settick(t2); r.append(upd(hs)[0])
check('level 1: a drawn biped 100 units away is computed every tick', r == [True] * 6)
E.w32(S['OCC_gov_tl_lv'], 3); r = []
for t2 in range(46, 52): settick(t2); r.append(upd(hs)[0])
check('level 3: ... every 2nd tick', r.count(True) == 3)
# near (< 5 units: the player's own unit / vehicle) never
hn, on = mkanim(10, (3.0, 0.0, 0.0)); E.w32(S['OCC_gov_tl_lv'], 4); r = []
for t2 in range(60, 66): settick(t2); r.append(upd(hn)[0])
check('level 4: an unseen biped 3 units from the camera is still computed every tick', r == [True] * 6)
hsc, osc = mkanim(11, (100.0, 0.0, 0.0), typ=6); r = []
for t2 in range(70, 74): settick(t2); r.append(upd(hsc)[0])
check('level 4: animated scenery (not a biped / vehicle) every tick', r == [True] * 4)
# ---- gov10f AI perception detail (aip_wrap at the actor update's CALL 0x156770 @0x14E1D7)
if 'aip_wrap' in S:
    print('== AI perception detail')
    site = E.mem(0x14E1D7, 5); tgt = 0x14E1DC + struct.unpack('<i', site[1:])[0]
    check('0x14E1D7: CALL -> aip_wrap (or the telem thunk)', site[0] == 0xE8 and tgt in (S['aip_wrap'], S.get('ai_perception', -1)))
    AARR, ABASE = 0x80B40000, 0x80B41000
    E.w32(0x2FA244, AARR); E.mu.mem_write(AARR, bytes(0x40)); E.w32(AARR + 0x34, ABASE); E.mu.mem_write(ABASE, bytes(0x724 * 4))
    hfar, ofar = mkanim(12, (0.0, 0.0, 120.0)); hnear, onear = mkanim(13, (2.0, 0.0, 0.0))
    E.w32(ABASE + 1 * 0x724 + 0x18, hfar); E.w32(ABASE + 2 * 0x724 + 0x18, hnear)
    pc = []
    E.stubs[0x156770] = ('perception', 1, lambda a: pc.append(a[0]) or 0x55)
    def perc(actor, t):
        settick(t); pc.clear(); E.call(S['aip_wrap'], args=(actor,))
        return len(pc) == 1 and pc[0] == actor, E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000
    E.w32(S['OCC_ip_seen'], SEEN); E.w32(S['OCC_gov_ai_lv'], 0)
    check('level 0: perception every tick (actor handle passed, stack balanced)', all(perc(0x00010001, t) == (True, True) for t in range(80, 84)))
    E.w32(S['OCC_gov_ai_lv'], 2); f0 = E.r32(S['OCC_aip_full'])
    r = [perc(0x00010001, t) for t in range(84, 90)]
    print('  level 2, actor whose unit is unseen 120 units away:', [x[0] for x in r])
    check('level 2: unseen >= 40 -> perception every 3rd tick, stack balanced on skips', [x[0] for x in r].count(True) == 2 and all(x[1] for x in r))
    check('... its full-rate cost metered (aip_full class 0)', E.r32(S['OCC_aip_full']) > f0)
    check('level 2: actor whose unit is 2 units from the camera -> every tick', all(perc(0x00020002, t)[0] for t in range(90, 96)))
    E.w32(S['OCC_gov_ai_lv'], 0); del E.stubs[0x156770]
# ---- gov10g tick-detail attachments (att_wrap at object_update's CALL 0x8D760 @0x8FC46, EAX object, stdcall 2)
if 'att_wrap' in S:
    print('== attachments detail')
    site = E.mem(0x8FC46, 5); tgt = 0x8FC4B + struct.unpack('<i', site[1:])[0]
    check('0x8FC46: CALL -> att_wrap (or the telem timer nm_rwrap)', site[0] == 0xE8 and tgt in (S['att_wrap'], S.get('nm_rwrap', -1)))
    ac = []
    E.stubs[0x8D760] = ('attachments', 2, lambda a: ac.append((E.mu.reg_read(UC_X86_REG_EAX), a[0], a[1])) or 0)
    def att(h, t):
        settick(t); ac.clear(); E.call(S['att_wrap'], eax=h, args=(1, 1))
        return len(ac) == 1 and ac[0] == (h, 1, 1), E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000
    E.w32(S['OCC_ip_seen'], SEEN); E.w32(S['OCC_gov_tl_lv'], 0)
    check('level 0: every tick (EAX handle + both args passed, stack balanced)', all(att(hb, t) == (True, True) for t in range(100, 104)))
    E.w32(S['OCC_gov_tl_lv'], 2); f0 = E.r32(S['OCC_att_full'])
    r = [att(hb, t) for t in range(104, 110)]
    print('  level 2, unseen biped 100+ units away:', [x[0] for x in r])
    check('level 2: unseen >= 40 -> every 3rd tick, stack balanced on skips', [x[0] for x in r].count(True) == 2 and all(x[1] for x in r))
    check('... same ticks as its pose (phase (tick + index) % div)', [x[0] for x in r] == [((t + (hb & 0xFFFF)) % 3) == 0 for t in range(104, 110)])
    check('... its full-rate cost metered (att_full class 0)', E.r32(S['OCC_att_full']) > f0)
    check('level 2: object 3 units from the camera -> every tick', all(att(hn, t)[0] for t in range(110, 116)))
    hp, op = mkanim(14, (0.0, 0.0, 150.0), typ=5); E.mu.mem_write(op + 0x18, struct.pack('<3f', 1.0, 0.0, 0.0))
    check('level 2: a moving projectile (velocity 1 unit/tick) -> every tick', all(att(hp, t)[0] for t in range(120, 126)))
    E.mu.mem_write(op + 0x18, bytes(12))
    check('... at rest -> every 3rd tick', [att(hp, t)[0] for t in range(126, 132)].count(True) == 2)
    E.mu.mem_write(ob + 0x18, struct.pack('<3f', 0.5, 0.0, 0.0))
    check('a moving UNSEEN far biped still skips (only drawn / projectiles need rest)', [att(hb, t)[0] for t in range(132, 138)].count(True) == 2)
    E.mu.mem_write(os_ + 0x18, struct.pack('<3f', 0.5, 0.0, 0.0)); E.w32(S['OCC_gov_tl_lv'], 4)
    fr = E.r32(S['OCC_ip_frame']); E.w32(SEEN + 8 * hh + 4, fr)
    check('a moving DRAWN far biped at level 4 -> every tick', all(att(hs, t)[0] for t in range(140, 146)))
    E.mu.mem_write(os_ + 0x18, bytes(12))
    check('... at rest -> skipped like its pose (every 2nd)', [att(hs, t)[0] for t in range(146, 152)].count(True) == 3)
    E.w32(S['OCC_ip_seen'], 0)
    check('no visibility data yet (ip_seen 0) -> every tick', all(att(hb, t)[0] for t in range(116, 120)))
    del E.stubs[0x8D760]
# ---- gov10h inert objects (obi_wrap at the objects loop's CALL 0x8FB70 @0x90294, ECX handle)
if 'obi_wrap' in S:
    print('== inert objects')
    site = E.mem(0x90294, 5); tgt = 0x90299 + struct.unpack('<i', site[1:])[0]
    check('0x90294: CALL -> obi_wrap', site[0] == 0xE8 and tgt == S['obi_wrap'])
    E.w32(S['OCC_gov_tl_lv'], 0)
    DEF2 = 0x80A23000; settag(4, DEF2); E.mu.mem_write(DEF2, bytes(0x200))
    E.w32(DEF2 + 0x34, 0xFFFFFFFF); E.w32(DEF2 + 0x44, 0xFFFFFFFF); E.w32(DEF2 + 0x7C, 0xFFFFFFFF)
    hi, oi = mkobj(20); E.w32(oi, 0x00000004); E.mu.mem_write(oi + 0x64, bytes([6])); E.w32(oi + 0xC8, 0xFFFFFFFF)
    E.w32(oi + 0xCC, 0xFFFFFFFF)
    ou = []
    E.stubs[0x8FB70] = ('object_update', 0, lambda a: ou.append(E.mu.reg_read(UC_X86_REG_ECX)) or 1)
    def obi(h):
        ou.clear(); E.call(S['obi_wrap'], ecx=h)
        return len(ou) == 1 and ou[0] == h, E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000
    print('  (register the node matrices:', [upd(hi)[0] for _ in range(2)], ')')
    E.w32(S['OCC_obi_on'], 2); s0 = E.r32(S['OCC_obi_skip'])
    check('inert scenery with unchanged node matrices: update skipped whole (stack balanced)', obi(hi) == (False, True) and E.r32(S['OCC_obi_skip']) == s0 + 1)
    def cond(name, setf, undo):
        setf(); r = obi(hi)[0]; undo()
        check('... %s -> updated' % name, r)
    cond('scenery animating (+0x1A4 bit 0)', lambda: E.mu.mem_write(oi + 0x1A4, b'\x01'), lambda: E.mu.mem_write(oi + 0x1A4, b'\x00'))
    cond('lights (flag 0x2000)', lambda: E.w32(oi + 4, 0x2000), lambda: E.w32(oi + 4, 0))
    cond('counter flag 0x10000', lambda: E.w32(oi + 4, 0x10000), lambda: E.w32(oi + 4, 0))
    cond('transition (+0x86)', lambda: E.mu.mem_write(oi + 0x86, b'\x02\x00'), lambda: E.mu.mem_write(oi + 0x86, b'\x00\x00'))
    cond('a child (+0xC8)', lambda: E.w32(oi + 0xC8, 0x00010001), lambda: E.w32(oi + 0xC8, 0xFFFFFFFF))
    E.w32(DEF2 + 0x7C, 7); E.w32(oi + 0xB0, 0xFFFFFFFF); E.w32(oi + 0xAC, 0xFFFFFFFF)
    check('damage info (tag +0x7C) but idle (timers -1, no shield, flags clear) -> skipped', obi(hi) == (False, True))
    cond('... shield 1.0', lambda: E.mu.mem_write(oi + 0x8C, struct.pack('<f', 1.0)), lambda: E.w32(oi + 0x8C, 0))
    E.mu.mem_write(oi + 0x8C, struct.pack('<f', 1.0)); E.mu.mem_write(oi + 0xB6, b'\x04\x00')
    check('... shield 1.0 with flag 4 (shield path off) -> skipped', obi(hi) == (False, True))
    E.w32(oi + 0x8C, 0); E.mu.mem_write(oi + 0xB6, b'\x00\x00')
    E.mu.mem_write(oi + 0x8C, struct.pack('<f', -1.0)); r = obi(hi); E.w32(oi + 0x8C, 0)
    check('... shield -1.0 -> skipped', r == (False, True))
    cond('... flag 0x1000 (+0xB7 bit 0x10 would be cleared)', lambda: E.mu.mem_write(oi + 0xB6, b'\x00\x10'), lambda: E.mu.mem_write(oi + 0xB6, b'\x00\x00'))
    cond('... flag 0x40', lambda: E.mu.mem_write(oi + 0xB6, b'\x40\x00'), lambda: E.mu.mem_write(oi + 0xB6, b'\x00\x00'))
    cond('... shield timer +0xB0 running', lambda: E.w32(oi + 0xB0, 5), lambda: E.w32(oi + 0xB0, 0xFFFFFFFF))
    cond('... body timer +0xAC running', lambda: E.w32(oi + 0xAC, 5), lambda: E.w32(oi + 0xAC, 0xFFFFFFFF))
    E.w32(DEF2 + 0x7C, 0xFFFFFFFF)
    cond('object functions (tag +0x108)', lambda: E.mu.mem_write(DEF2 + 0x10A, b'\x03\x00'), lambda: E.mu.mem_write(DEF2 + 0x10A, b'\x00\x00'))
    cond('periodic functions (tag +0x158)', lambda: E.w32(DEF2 + 0x158, 1), lambda: E.w32(DEF2 + 0x158, 0))
    cond('color changes (tag +0x24 bit 0, +0x164)', lambda: (E.mu.mem_write(DEF2 + 0x24, b'\x01'), E.w32(DEF2 + 0x164, 2)), lambda: (E.mu.mem_write(DEF2 + 0x24, b'\x00'), E.w32(DEF2 + 0x164, 0)))
    cond('overlay (tag +0x34 and +0x44)', lambda: (E.w32(DEF2 + 0x34, 1), E.w32(DEF2 + 0x44, 1)), lambda: (E.w32(DEF2 + 0x34, 0xFFFFFFFF), E.w32(DEF2 + 0x44, 0xFFFFFFFF)))
    E.mu.mem_write(oi + 0x64, bytes([2])); r = obi(hi)[0]; E.mu.mem_write(oi + 0x64, bytes([6]))
    check('... a weapon (not scenery / placeholder / sound scenery) -> updated', r)
    check('still inert after the undo -> skipped', obi(hi) == (False, True))
    E.mu.mem_write(oi + 0xC, struct.pack('<f', 7.0))
    check('moved (node-matrix inputs changed) -> updated', obi(hi)[0])
    E.w32(S['OCC_obi_on'], 1); check('obi_on 1 (count only) -> updated', obi(hi)[0]); E.w32(S['OCC_obi_on'], 2)
    print('  (re-register:', [upd(hi)[0] for _ in range(2)], ')')
    E.w32(S['OCC_obi_on'], 3); v0, b0 = E.r32(S['OCC_obi_ver']), E.r32(S['OCC_obi_bad'])
    check('obi_on 3 (verify): would-skip runs the update, no change -> 0 bad', obi(hi) == (True, True) and E.r32(S['OCC_obi_ver']) == v0 + 1 and E.r32(S['OCC_obi_bad']) == b0)
    E.stubs[0x8FB70] = ('object_update', 0, lambda a: ou.append(E.mu.reg_read(UC_X86_REG_ECX)) or E.w32(oi + 0x94, 0x3F800000) or 1)
    check('... an update that writes +0x94 -> counted bad at offset 0x94', obi(hi)[0] and E.r32(S['OCC_obi_bad']) == b0 + 1 and E.r32(S['OCC_obi_bad_off']) == 0x94)
    E.w32(S['OCC_obi_on'], 2)
    del E.stubs[0x8FB70]
# ---- BUG-027: attachment groups share one rate; the visible / unseen decision follows the camera (no lag)
print('== BUG-027 attachment groups + camera-following visibility')
CAM = (-58.0, 35.0, 2.0)                                           # b30-like world position (objects in seats keep LOCAL +0xC)
def setcam(fwd, pos=CAM, fov=1.2217):
    E.mu.mem_write(0x271550, struct.pack('<3f', *pos)); E.mu.mem_write(0x271550 + 0x20, struct.pack('<3f', *fwd))
    E.mu.mem_write(0x271550 + 0x38, struct.pack('<f', fov))
def npos(o, k=0): return struct.unpack('<3f', E.mem(o + NOFF + k * 0x34 + 40, 12))
def node_mats_w(a):                                   # 0x8DDF0 stand-in: world pose = parent node 0 (current) + local +0xC
    h = a[0]; i = h & 0xFFFF; o = struct.unpack('<I', E.mem(HDR + i * 12 + 8, 4))[0]
    calls.append(h)
    p = struct.unpack('<3f', E.mem(o + 0xC, 12)); ph = E.r32(o + 0xCC)
    if ph != 0xFFFFFFFF:
        po = struct.unpack('<I', E.mem(HDR + (ph & 0xFFFF) * 12 + 8, 4))[0]; q = npos(po); p = (p[0] + q[0], p[1] + q[1], p[2] + q[2])
    for k in range(3): E.mu.mem_write(o + NOFF + k * 0x34 + 40, struct.pack('<3f', p[0] + k, p[1], p[2]))
    E.mu.mem_write(o + 0x50, struct.pack('<4f', p[0], p[1], p[2], 1.0))
    return 0
E.stubs[0x8DDF0] = ('node_matrices', 1, node_mats_w)
E.mu.mem_write(SEEN, bytes(8 << 11)); E.w32(S['OCC_ip_seen'], SEEN)   # nothing drawn yet (the renderer marks it a frame later)
def mkgrp(i, typ, parent=0xFFFFFFFF, pos=(0.0, 0.0, 0.0)):
    h, o = mkobj(i, parent=parent); E.mu.mem_write(o + 0x64, bytes([typ])); E.w32(o + 0x7C, 0x00030003)
    E.mu.mem_write(o + 0xC, struct.pack('<3f', *pos)); return h, o
def link(ph, po, ch):                                  # parent +0xC8 first child, child +0xC4 next sibling
    E.w32(po + 0xC8, ch)
def run_grp(objs, t0, n, step=(0.5, 0.0, 0.0), cam=None):
    """objs: [(h, o, local offset or None for the root)] root first (Halo: object_update recurses parent -> children).
    The root moves 'step' per tick. -> per tick: (computed flags, max separation of each child from root + local)"""
    out = []
    for t in range(t0, t0 + n):
        settick(t)
        if cam: cam(t)
        h0, o0, _ = objs[0]
        p = struct.unpack('<3f', E.mem(o0 + 0xC, 12)); E.mu.mem_write(o0 + 0xC, struct.pack('<3f', p[0] + step[0], p[1] + step[1], p[2] + step[2]))
        fl = []
        for h, o, loc in objs:
            calls.clear(); E.call(WRAP, args=(h,)); fl.append(bool(calls))
        sep = 0.0
        r = npos(o0)
        for h, o, loc in objs[1:]:
            c = npos(o); sep = max(sep, max(abs(c[j] - r[j] - loc[j]) for j in range(3)))
        out.append((fl, sep))
    return out
E.w32(S['OCC_nmx_on'], 2); E.w32(S['OCC_gov_tl_lv'], 4)
# (1) a Pelican carrying a Warthog, far (100 units) and unseen: reduced, but the pair on the SAME ticks and never apart
setcam((1.0, 0.0, 0.0))
PEL = (CAM[0] - 100.0, CAM[1], CAM[2] + 10.0)
hpel, opel = mkgrp(30, 1, pos=PEL); WLOC = (0.0, 0.0, -2.0)
hwh, owh = mkgrp(37, 1, parent=hpel, pos=WLOC); link(hpel, opel, hwh)
r = run_grp([(hpel, opel, None), (hwh, owh, WLOC)], 200, 12)
print('  Pelican + Warthog, unseen 100 units, level 4:', [f for f, s in r], 'max sep %.3f' % max(s for f, s in r))
check('carried vehicle: Pelican and Warthog computed on the same ticks', all(f[0] == f[1] for f, s in r))
check('... still reduced (genuinely far / unseen: every 4th tick at level 4)', sum(f[0] for f, s in r[-8:]) == 2)
check('... the Warthog never separates from the Pelican (skipped ticks move it with the group)', max(s for f, s in r) < 1e-3)
# (2) seated biped on a moving vehicle 20 units BEHIND the camera; the camera turns back toward it
VEH = (CAM[0] - 20.0, CAM[1], CAM[2])
hveh, oveh = mkgrp(40, 1, pos=VEH); BLOC = (0.519, 0.617, -0.591)
hsb, osb = mkgrp(47, 0, parent=hveh, pos=BLOC); link(hveh, oveh, hsb)
grp = [(hveh, oveh, None), (hsb, osb, BLOC)]
r = run_grp(grp, 300, 12, step=(0.0, 0.25, 0.0))       # (sideways: stays 20 units away)
print('  vehicle + seated biped, unseen 20 units behind, level 4:', [f for f, s in r], 'max sep %.3f' % max(s for f, s in r))
check('seated biped: the same ticks as its vehicle', all(f[0] == f[1] for f, s in r))
check('... reduced while behind the camera (unseen 15-40: every 4th tick)', sum(f[0] for f, s in r[-8:]) == 2)
check('... the biped never leaves its seat (no separation on skipped ticks)', max(s for f, s in r) < 1e-3)
TURN = 316
r = run_grp(grp, 312, 10, step=(0.0, 0.25, 0.0), cam=lambda t: setcam((-1.0, 0.0, 0.0) if t >= TURN else (1.0, 0.0, 0.0)))
print('  camera turns back toward it at tick %d:' % TURN, [f for f, s in r])
check('camera turns toward the group -> both full rate on that SAME tick (and after)', all(f == [True, True] for f, s in r[TURN - 312:]))
check('... no separation through the turn', max(s for f, s in r) < 1e-3)
# (3) margin: just outside the view (16:9 diagonal half-angle 42 deg at fov 70) -> full rate; well behind (130 deg) -> reduced
import math
def bearing():                                         # the group's direction from the camera (degrees, xy plane)
    q = struct.unpack('<3f', E.mem(oveh + 0xC, 12)); return math.degrees(math.atan2(q[1] - CAM[1], q[0] - CAM[0]))
def dirdeg(a): return (math.cos(math.radians(a)), math.sin(math.radians(a)), 0.0)
B0 = bearing(); print('  group bearing %.1f deg, %.1f units' % (B0, math.hypot(*[struct.unpack('<3f', E.mem(oveh + 0xC, 12))[j] - CAM[j] for j in (0, 1)])))
setcam(dirdeg(B0 - 47.0))
r = run_grp(grp, 340, 12, step=(0.0, 0.0, 0.0))
check('margin: a group 47 deg off the view axis (just outside the drawn 42 deg diagonal) is full rate', all(f == [True, True] for f, s in r[-6:]))
setcam(dirdeg(B0 - 130.0))
r = run_grp(grp, 360, 16, step=(0.0, 0.0, 0.0))
print('  130 deg off:', [f for f, s in r])
check('a group 130 deg off the view direction keeps the reduction (steady camera)', sum(f[0] for f, s in r[-8:]) == 2 and all(f[0] == f[1] for f, s in r))
# (3b) the margin grows with the camera's turn: 66 deg off axis is reduced with a still camera, full rate while turning
# toward it at 6 deg per tick (a fast stick turn, 180 deg/s)
setcam(dirdeg(B0 - 66.0)); r = run_grp(grp, 420, 16, step=(0.0, 0.0, 0.0))
check('66 deg off axis, still camera: reduced', sum(f[0] for f, s in r[-8:]) == 2)
setcam(dirdeg(B0 - 72.0)); r = run_grp(grp, 436, 8, step=(0.0, 0.0, 0.0))
print('  72 deg off:', [f[0] for f, s in r]); check('72 deg off axis, still camera: reduced (the 6 deg step itself may cost one full-rate tick)', sum(f[0] for f, s in r[-4:]) == 1)
r = run_grp(grp, 445, 4, step=(0.0, 0.0, 0.0), cam=lambda t: setcam(dirdeg(B0 - 66.0 + 6.0 * (t - 445))))
print('  turning toward it at 6 deg/tick, first tick at 66 deg off:', [f for f, s in r])
check('... turning toward it at 6 deg/tick: full rate from the first fast-turn tick', all(f == [True, True] for f, s in r))
# (5) full-rate -> reduced: the stored root position must not stay stale from before the full-rate phase (review r0 finding 1)
def poserr(o):
    q = struct.unpack('<3f', E.mem(o + 0xC, 12)); n0 = npos(o); return max(abs(n0[j] - q[j]) for j in range(3))
def fr_case(idx, start, camfar, camnear):
    hh, oo = mkgrp(idx, 1, pos=start); g = [(hh, oo, None)]
    t0 = 500 + idx * 100
    run_grp(g, t0, 8, step=(0.0, 0.5, 0.0), cam=lambda t: camfar(oo))             # reduced (warm-up)
    run_grp(g, t0 + 8, 21, step=(0.0, 0.5, 0.0), cam=lambda t: camnear(oo))      # full rate (near the camera)
    worst = 0.0
    for t in range(t0 + 29, t0 + 37):                                              # back to reduced: pose must follow the object
        run_grp(g, t, 1, step=(0.0, 0.5, 0.0), cam=lambda t: camfar(oo)); worst = max(worst, poserr(oo))
    return worst
def cam_at(o, d=(0.0, 0.0, 0.0), fwd=(1.0, 0.0, 0.0)):
    q = struct.unpack('<3f', E.mem(o + 0xC, 12)); setcam(fwd, pos=(q[0] + d[0], q[1] + d[1], q[2] + d[2]))
w = fr_case(50, (CAM[0] - 100.0, CAM[1], CAM[2]), lambda o: setcam((1.0, 0.0, 0.0)), lambda o: cam_at(o, (-1.0, 0.0, 0.0)))
print('  full rate -> reduced, unseen (behind the camera): worst pose error %.2f' % w)
check('full rate -> reduced (behind the camera): no pose jump from the stale reference', w < 1e-3)
w = fr_case(52, (CAM[0] + 50.0, CAM[1], CAM[2]), lambda o: setcam((1.0, 0.0, 0.0)), lambda o: cam_at(o, (-1.0, 0.0, 0.0)))
print('  full rate -> reduced, visible (in view, 50 units): worst pose error %.2f' % w)
check('full rate -> reduced (in view): no pose jump from the stale reference', w < 1e-3)
# (4) a member drawn / near puts the whole group at full rate: the seated biped is near the camera (its seat), vehicle far
E.mu.mem_write(oveh + 0xC, struct.pack('<3f', *VEH)); setcam((1.0, 0.0, 0.0), pos=(VEH[0] + 0.5, VEH[1] + 0.6, VEH[2] - 0.6))
E.mu.mem_write(oveh + 0x5C, struct.pack('<f', 1.0))
r = run_grp(grp, 380, 8, step=(0.0, 0.0, 0.0))
check('camera at the seated biped (the player in the Pelican): whole group full rate', all(f == [True, True] for f, s in r))
if 'att_wrap' in S:
    ac = []
    E.stubs[0x8D760] = ('attachments', 2, lambda a: ac.append(E.mu.reg_read(UC_X86_REG_EAX)) or 0)
    setcam((1.0, 0.0, 0.0)); E.mu.mem_write(opel + 0x18, bytes(12)); E.mu.mem_write(owh + 0x18, bytes(12))
    ra = []
    for t in range(400, 412):
        settick(t); fl = []
        for h in (hpel, hwh):
            ac.clear(); E.call(S['att_wrap'], eax=h, args=(1, 1)); fl.append(bool(ac))
        ra.append(fl)
    check('attachments of a carried vehicle: same ticks as its carrier (far, unseen: reduced)', all(a == b for a, b in ra) and sum(a for a, b in ra[-8:]) == 2)
    del E.stubs[0x8D760]
E.stubs[0x8DDF0] = ('node_matrices', 1, node_mats)
E.w32(S['OCC_gov_tl_lv'], 0); E.w32(S['OCC_ip_seen'], 0)
print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
