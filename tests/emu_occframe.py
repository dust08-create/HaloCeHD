#!/usr/bin/env python3
"""#196 (child of #135): occ_frame reads the camera basis (cP, cF, cU, cR) from fc_w.pv, which fc_window() filled at window start, instead of
recomputing it from 0x2FC6C8. Drives the REAL compiled window hook (occ_fhook -> occ_collect -> occ_restore_win = fc_window -> ... occ_frame)
in the emulator, for a screen window, a split-screen window (player 1) and a mirror window (mirrored camera, c40), over random cameras, then
rasterizes world triangles through the real occ_draw into occ_zb and compares the depth image (OW x OH u16) and the window setup (cP cF cU cR
tx0 ty1 sxk syk) bit for bit with the base build (--base main.xbe main.map).
 A. depth image + setup == base, per window kind (every image is checked non-empty: not a vacuous compare)
 B. (telem build) step 1, the order: at every occ_frame entry fc_w.seq == fc_wnd (fc_window ran for THIS window, window begin = OCC_mm_window,
    as gm_wb calls it), and fc_stale stays 0 over screen, split and mirror windows
 C. the test can fail: with fc_w.pv.right[0] nudged by +1e-3 at occ_frame entry (new build only) the image / setup must DIFFER from base
usage: emu_occframe.py new.xbe [new.map] --base base.xbe base.map"""
import sys, struct, os, re, random, math
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
ARGV = sys.argv[:]
BASE = None
if '--base' in ARGV:
    i_ = ARGV.index('--base'); BASE = ARGV[i_ + 1:i_ + 3]; del sys.argv[i_:i_ + 3]
if len(sys.argv) == 2: sys.argv.append(os.path.splitext(sys.argv[1])[0] + '.map')
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)

fails = []
def check(name, ok, info=''):
    print('  %-118s %s %s' % (name, 'OK' if ok else 'FAIL', info if not ok else ''))
    if not ok: fails.append(name)
    return ok
F = lambda *v: struct.pack('<%df' % len(v), *v)
f32 = lambda x: struct.unpack('<f', struct.pack('<f', x))[0]
ZB, LOGB, CBUF, SCT, RBC, PCB = 0x80D80000, 0x80B00000, 0x80F00000, 0x80C00000, 0x82000000, 0x80E50000
VBA, IXA, PLAYERS = 0x80E80000, 0x80E90000, 0x80EA0000
OW, OH = 256, 144
FCW_PV = 16                                    # struct fc_win: seq frame mirror idx ok split pad (16 B), then pv: pos fwd up right

class Env:
    def __init__(s, xbe, mapf):
        s.E = E = Emu(xbe, mapf); s.S = S = E.S; s.mu = mu = E.mu
        for _l in open(os.path.splitext(mapf)[0] + '.syms'):
            _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
            if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
        s.telem = 'OCC_fc_wnd' in S
        E.call(S['apply_static_patches'])
        mu.mem_map(RBC, 0x80000); mu.mem_write(PCB, bytes(2048 * 36))
        pool = [ZB, LOGB, CBUF, SCT, RBC, PCB]
        E.w32(S['OCC_occ_tc_on'], 0); E.w32(S['OCC_occ_osk_on'], 0)
        E.w32(0x1D66A0, EMU_STUB + 0xF500); E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, lambda a: pool.pop(0))
        s.cam(0, 0, 0, (1, 0, 0), (0, 0, 1), False)
        mu.mem_write(S['g_popts_on'], b'\1'); mu.mem_write(S['g_popts_mask'], b'\xff'); E.call(S['popts_update'])
        mu.mem_write(0x2D2B80, b'\1'); E.w32(S['OCC_occ_zb'], 0); E.w32(S['OCC_occ_log'], 0); mu.mem_write(S['g_occ_on'], b'\1')
        E.w32(S['OCC_occ_twosided'], 1); E.w32(S['OCC_occ_vt_on'], 0)
        for k_ in ('g_occ_gl', 'OCC_occ_gl'):
            if k_ in S: E.w32(S[k_], 0)
        E.stubs[0x188180] = ('KickOff', 0, lambda a: 0)
        E.stubs[0x054010] = ('bsp_walk', 5, lambda a: 0); E.stubs[0x0542F0] = ('collect', 0, lambda a: 0)
        s.window(0, 0, 1)
        E.call(S['occ_fhook'])
        assert E.r32(S['OCC_occ_valid']) == 1, 'occ_valid after the first window'
        s.entry = []; s.perturb = False
        s.hook = mu.hook_add(UC_HOOK_CODE, s.at_frame, begin=S['OCC_occ_frame'], end=S['OCC_occ_frame'])
    def at_frame(s, uc, addr, size, ud):
        s.entry.append((s.E.r32(s.S['OCC_fc_w']), s.E.r32(s.S['OCC_fc_wnd'])) if s.telem else (0, 0))   # fc_w.seq, fc_wnd at occ_frame entry
        if s.perturb:                                                                # new build: nudge the shared basis (right[0])
            a = s.S['OCC_fc_w'] + FCW_PV + 36
            s.E.w32(a, struct.unpack('<I', F(struct.unpack('<f', s.E.mem(a, 4))[0] + 1e-3))[0])
    def cam(s, px, py, pz, fwd, up, mirrored):
        """camera block at 0x2FC6C8 (pos, fwd, up), the mirrored byte, a 70 degree frustum (5 world vertices), screen bounds"""
        E = s.E; fwd = list(fwd); up = list(up)
        R = [fwd[1] * up[2] - fwd[2] * up[1], fwd[2] * up[0] - fwd[0] * up[2], fwd[0] * up[1] - fwd[1] * up[0]]
        s.mu.mem_write(0x2FC6C8, F(px, py, pz, *fwd, *up)); s.mu.mem_write(0x2FC6EC, bytes([1 if mirrored else 0]))
        th = math.tan(math.radians(35)); tv = th * 720 / 1280
        vs = [(px, py, pz)]
        for a in (1, -1):
            for b in (1, -1):
                vs.append(tuple(px + 10 * fwd[k] + a * 10 * th * R[k] + b * 10 * tv * up[k] for k in range(3)))
        s.mu.mem_write(0x2FC7FC, b''.join(F(*v) for v in vs))
        s.mu.mem_write(0x2FC6F4, struct.pack('<4h', 0, 0, 720, 1280))
        s.R = R
    def window(s, mirror, idx, nplayers):
        """window params (0x2FC6C0: mirror word, 0x2FC6C2: window index), local player count, then window begin (gm_wb -> mm_window)"""
        E = s.E
        s.mu.mem_write(0x2FC6C0, struct.pack('<HH', mirror, idx))
        s.mu.mem_write(PLAYERS + 0x24, struct.pack('<H', nplayers)); E.w32(0x2FAD20, PLAYERS)
        if s.telem: E.call(s.S['OCC_mm_window'], args=(0x2FC6C0,))
    def tris(s, rg, n):
        """n random world triangles in front of the camera (camera space x right, y up, z forward), mapped with the camera basis"""
        E = s.E; pos = struct.unpack('<3f', E.mem(0x2FC6C8, 12)); fwd = struct.unpack('<3f', E.mem(0x2FC6D4, 12)); up = struct.unpack('<3f', E.mem(0x2FC6E0, 12))
        R = s.R; vs = b''; ix = b''
        for t in range(n):
            z = rg.uniform(2.5, 14.0); cx, cy = rg.uniform(-0.6, 0.6) * z, rg.uniform(-0.35, 0.35) * z; sz = rg.uniform(0.3, 3.0)
            for k in range(3):
                x, y, zz = cx + rg.uniform(-sz, sz), cy + rg.uniform(-sz, sz), z + rg.uniform(-0.5, 0.5)
                vs += F(*[pos[j] + x * R[j] + y * up[j] + zz * fwd[j] for j in range(3)])
            ix += struct.pack('<3H', 3 * t, 3 * t + 1, 3 * t + 2)
        s.mu.mem_write(VBA, vs); s.mu.mem_write(IXA, ix)
    def run(s, rg, ntri=60):
        """one window: window begin, the real hook, then the occluders through the real occ_draw; -> (depth image, setup floats, occ_valid)"""
        E = s.E; S = s.S
        E.call(S['occ_fhook'])
        s.tris(rg, ntri)
        E.call(S['OCC_occ_draw'], args=(IXA, ntri, VBA, 12, 0))
        img = E.mem(E.r32(S['OCC_occ_zb']), OW * OH * 2)
        setup = tuple(struct.unpack('<%df' % n, E.mem(S['OCC_' + nm], 4 * n)) for nm, n in (('cP', 3), ('cF', 3), ('cU', 3), ('cR', 3), ('tx0', 1), ('ty1', 1), ('sxk', 1), ('syk', 1)))
        return img, setup, E.r32(S['OCC_occ_valid'])

def rand_cam(rg):
    """a game-like camera: any yaw, pitch +-35 degrees, up in the vertical plane, position within +-4"""
    y, p = rg.uniform(0, 2 * math.pi), math.radians(rg.uniform(-35, 35))
    f = [math.cos(y) * math.cos(p), math.sin(y) * math.cos(p), math.sin(p)]
    u = [-math.sin(p) * math.cos(y), -math.sin(p) * math.sin(y), math.cos(p)]
    return [f32(rg.uniform(-4, 4)) for _ in range(3)], [f32(x) for x in f], [f32(x) for x in u]

#         name                         window word  idx  players  camera mirrored byte (0x2FC6EC)
KINDS = (('screen', 0, 0, 1, False), ('split p1', 0, 1, 2, False), ('mirror window', 1, 0, 1, False), ('mirrored camera', 1, 0, 1, True))
NOFRAME = ('mirrored camera',)      # occ_active.pre (45_occ_glue.asm) skips the window when CAM_MIRROR != 0: occ_frame never runs for it
def scenario(env, perturb=False):
    """KINDS x 12 random cameras, same seeds in every build -> list of (kind, img, setup, valid)"""
    out = []; env.entry.clear(); env.perturb = perturb
    for ki, (name, mir, idx, npl, mirrored) in enumerate(KINDS):
        rg = random.Random(196 + ki)
        for c in range(12):
            p, f, u = rand_cam(rg)
            env.cam(*p, f, u, mirrored); env.window(mir, idx, npl)
            n0 = len(env.entry); out.append((name,) + env.run(rg) + (len(env.entry) - n0,))
            if os.environ.get('V'): print('   ', name, c, 'valid', out[-1][3], 'nonzero', sum(1 for i in range(0, OW * OH * 2, 2) if out[-1][1][i] or out[-1][1][i + 1]), out[-1][2][4:])
    env.perturb = False
    return out

A = Env(sys.argv[1], sys.argv[2]); B = Env(*BASE) if BASE else None
print('== A: depth image + window setup (cP cF cU cR tx0 ty1 sxk syk), new build vs base, screen / split / mirror, 12 random cameras each')
RA = scenario(A)
for ki, (name, *_r) in enumerate(KINDS):
    rows = [r for r in RA if r[0] == name]
    live = sum(1 for r in rows if r[3] == 1 and any(r[1])); ent = sum(r[4] for r in rows)
    if name in NOFRAME:
        check('%s: occ_frame entered %d times in %d windows (must be 0: the glue skips a mirrored camera), occ_valid 0 on all' % (name, ent, len(rows)),
              ent == 0 and all(r[3] == 0 for r in rows))
    else:
        check('%s: occ_frame entered once per window (%d of %d), non-empty depth image on %d (not a vacuous compare)' % (name, ent, len(rows), live),
              ent == len(rows) and live >= 6)
if B:
    RB = scenario(B)
    for name, *_r in KINDS:
        ra = [r for r in RA if r[0] == name]; rb = [r for r in RB if r[0] == name]
        bi = sum(1 for x, y in zip(ra, rb) if x[1] != y[1]); bs = sum(1 for x, y in zip(ra, rb) if x[2] != y[2]); bv = sum(1 for x, y in zip(ra, rb) if x[3] != y[3])
        check('%s: depth image, setup floats and occ_valid bit-identical to base on all %d windows (image diffs %d, setup diffs %d, valid diffs %d)' % (name, len(ra), bi, bs, bv),
              bi == 0 and bs == 0 and bv == 0)
else: print('  (no --base: nothing to compare with)')
if A.telem:
    print('== B: step 1, the order (TELEM): fc_window ran before occ_frame in every window')
    # (re-run once with the hook attached: scenario() above cleared A.entry at its start, so it holds the last scenario's entries = all 36 windows)
    ent = list(A.entry)
    check('occ_frame entered %d times: screen + split + mirror window, 12 each (the mirrored-camera windows never enter)' % len(ent), len(ent) == 36, len(ent))
    check('at every occ_frame entry fc_w.seq == fc_wnd (the fill belongs to this window)', all(a == b for a, b in ent), [e for e in ent if e[0] != e[1]][:3])
    check('fc_stale == 0 after screen, split and mirror windows (FC_USE at occ_frame found a fresh fc_w every time)', A.E.r32(A.S['OCC_fc_stale']) == 0, A.E.r32(A.S['OCC_fc_stale']))
else: print('  (not a TELEM build: the order check B is skipped)')
if B:
    print('== C: the test can fail: new build with fc_w.pv.right[0] += 1e-3 at occ_frame entry vs the unperturbed base')
    RP = scenario(A, perturb=True)
    for name, *_r in KINDS:
        if name in NOFRAME: continue
        rp = [r for r in RP if r[0] == name]; rb = [r for r in RB if r[0] == name]
        di = sum(1 for x, y in zip(rp, rb) if x[1] != y[1]); ds = sum(1 for x, y in zip(rp, rb) if x[2] != y[2])
        check('%s: perturbed basis is DETECTED (depth image differs on %d of %d windows, setup on %d)' % (name, di, len(rp), ds), di >= 3 and ds >= 6)
print('ALL OK' if not fails else 'FAILURES: ' + ', '.join(fails))
sys.exit(0 if not fails else 1)
