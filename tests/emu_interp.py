#!/usr/bin/env python3
"""v2.12 INTERPOLATION tests (src/interp.c + ip_tick_wrap / ip_render_wrap).
usage: emu_interp.py build.xbe build.map

Synthetic object table / tags / game time / observer in emulator memory; the tick (0x109760)
and the render (0xBCB30) are stubs; ExAllocatePool is a bump allocator."""
import sys, struct, os, math
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from unicorn import *; from unicorn.x86_const import *
from xbe_info import parse
exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0])   # task 008: EMU_STUB / EMU_RET from the shared harness (its Emu / load_syms are not used here)

def load_syms(p):
    S = {}
    for line in open(p):
        q = line.split()
        if len(q) in (2, 3):
            try: S[q[-1]] = int(q[-2], 16)
            except ValueError: pass
    return S

class Emu:
    def __init__(s, xbe, mapf):
        D, H, secs = parse(xbe); s.S = load_syms(mapf)
        s.mu = mu = Uc(UC_ARCH_X86, UC_MODE_32)
        mu.mem_map(0, 0x400000); mu.mem_map(0x400000, 0x100000); mu.mem_map(0x500000, 0x10000); mu.mem_map(0x600000, 0x400000)
        mu.mem_write(0x10000, D[:0x1000])
        for x in secs: mu.mem_write(x['va'], D[x['ra']:x['ra'] + x['rs']])
        # task 046: hk runs in Python only at a stub address or at MOV from / to CR0, CLI, STI in the mod (uc_native: tested in C)
        s.hkf = uc_native.code_filter(mu, s.hk, rules=[(0x3B5000, 0x3F1000, 0, b'\x0f\x20', None), (0x3B5000, 0x3F1000, 0, b'\x0f\x22', None),
                                                        (0x3B5000, 0x3F1000, 0, b'\xfa', b'\xfe')])
        s.stubs = uc_native.WatchDict().bind(s.hkf)
    def hk(s, uc, addr, size, ud):
        if addr in s.stubs:
            nargs, fn = s.stubs[addr]
            sp = uc.reg_read(UC_X86_REG_ESP)
            args = struct.unpack('<%dI' % nargs, uc.mem_read(sp + 4, 4 * nargs)) if nargs else ()
            r = fn(args) if fn else 0
            uc.reg_write(UC_X86_REG_EAX, (r or 0) & 0xffffffff)
            ret = struct.unpack('<I', uc.mem_read(sp, 4))[0]
            uc.reg_write(UC_X86_REG_ESP, sp + 4 + 4 * nargs); uc.reg_write(UC_X86_REG_EIP, ret); return
        if 0x3B5000 <= addr < 0x3F1000:
            b = bytes(uc.mem_read(addr, 2))
            if b == b'\x0f\x20': uc.reg_write(UC_X86_REG_EAX, 0x8001003b); uc.reg_write(UC_X86_REG_EIP, addr + 3)
            elif b == b'\x0f\x22': uc.reg_write(UC_X86_REG_EIP, addr + 3)
            elif b[0] in (0xfa, 0xfb): uc.reg_write(UC_X86_REG_EIP, addr + 1)
    def w32(s, a, v): s.mu.mem_write(a, struct.pack('<I', v & 0xffffffff))
    def r32(s, a): return struct.unpack('<I', s.mu.mem_read(a, 4))[0]
    def w16(s, a, v): s.mu.mem_write(a, struct.pack('<H', v & 0xffff))
    def w8(s, a, v): s.mu.mem_write(a, bytes([v]))
    def wf(s, a, *v): s.mu.mem_write(a, struct.pack('<%df' % len(v), *v))
    def rf(s, a, n=1):
        v = struct.unpack('<%df' % n, s.mu.mem_read(a, 4 * n)); return v if n > 1 else v[0]
    def call(s, fn, args=()):
        sp = 0x50F000
        for a in reversed(args): sp -= 4; s.w32(sp, a)
        sp -= 4; s.w32(sp, EMU_RET); s.mu.reg_write(UC_X86_REG_ESP, sp)
        s.mu.emu_start(fn, EMU_RET, count=50_000_000)
        assert s.mu.reg_read(UC_X86_REG_ESP) == 0x50F000 + 4 * 0, 'stack'

E = Emu(sys.argv[1], sys.argv[2]); S = E.S
E.call(S['apply_static_patches'])
print('static mismatches', E.r32(S['static_patch_mismatches']))
fails = []
def check(name, ok, info=''):
    print('  %-62s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)

# --- stubs: ExAllocatePool (bump), tick, render
heap = [0x600000]
def alloc(a):
    p = heap[0]; heap[0] += (a[0] + 15) & ~15; return p
E.w32(0x1D66A0, EMU_STUB + 0xFF00); E.stubs[EMU_STUB + 0xFF00] = (1, alloc)
seen = {}
DIGEST = []                                    # #303: every value the render stub saw + the memory after each render / tick call (A/B: IP_HDR_ON=1 vs 0 must print the same DIGEST)
_call = E.call
def call_dig(fn, args=()):
    _call(fn, args)
    if fn in (S['ip_render_wrap'], S['ip_tick_wrap']): DIGEST.append(bytes(E.mu.mem_read(0x720000, 0x3000)) + bytes(E.mu.mem_read(0x271550, 0x29C * 4)))
    if fn == S['ip_render_wrap']:                # #309: the change decisions too: per-frame node counts, rewritten-while-drawing counts, the per-frame masks and their ageing
        pfm, pfd = E.r32(S['OCC_ip_pfm']), E.r32(S['OCC_ip_pfd'])
        DIGEST.append(repr([E.r32(S['OCC_' + n]) for n in ('ip_pf_obj', 'ip_pf_nodes', 'ip_w_obj', 'ip_w_nodes', 'ip_pf_obj_pk', 'ip_pf_nodes_pk', 'ip_w_obj_pk', 'ip_w_nodes_pk')]))
        if pfm and pfd: DIGEST.append(bytes(E.mu.mem_read(pfm, 2048 * 16)) + bytes(E.mu.mem_read(pfd, 2048)))
E.call = call_dig
def render(a):
    DIGEST.append(repr((E.rf(OBJ + 0x50, 3), E.rf(OBJ + 0x200, 13), E.rf(OBJ3 + 0x50, 3), E.rf(0x271550, 3), E.rf(0x271550 + 0x20, 3))))
    seen['c'] = E.rf(OBJ + 0x50, 3); seen['n0'] = E.rf(OBJ + NOFF, 13)
    seen['cam'] = E.rf(0x271550, 3); seen['fwd'] = E.rf(0x271550 + 0x20, 3)
E.stubs[0xBCB30] = (2, render)                 # stdcall double
E.stubs[0x109760] = (0, None)

check('CALL @0xFAB11 -> ip_tick_wrap', 0xFAB16 + struct.unpack('<i', E.mu.mem_read(0xFAB12, 4))[0] == S['ip_tick_wrap'])
check('CALL @0xBD977 -> ip_render_wrap', 0xBD97C + struct.unpack('<i', E.mu.mem_read(0xBD978, 4))[0] == S['ip_render_wrap'])

# --- synthetic world
TAGS = 0x700000; E.w32(0x39CE24, TAGS)
DEF, MDL = 0x701000, 0x702000
def tag(i, data): E.w32(TAGS + i * 32 + 0x14, data)
tag(1, DEF); tag(2, MDL)
E.w32(DEF + 0x34, 0x00010002)                  # model handle -> tag 2
NN = 3; E.w32(MDL + 0xB8, NN)
ARR, HDR = 0x710000, 0x711000
E.w32(0x2FC6AC, ARR); E.w32(ARR + 0x34, HDR); E.w16(ARR + 0x20, 4)
OBJ, OBJ2, OBJ3 = 0x720000, 0x721000, 0x722000
NOFF = 0x200
def mkobj(slot, addr, salt, typ):
    E.w16(HDR + slot * 12, salt); E.w8(HDR + slot * 12 + 3, typ); E.w32(HDR + slot * 12 + 8, addr)    # +3: the header's object type (#303)
    E.w32(addr, 0x00010001); E.w8(addr + 0x64, typ); E.w16(addr + 0x1A2, NOFF); E.w32(addr + 0xCC, 0xFFFFFFFF)
def node(o, k, scale, fwd, left, up, pos): E.wf(o + NOFF + k * 52, scale, *fwd, *left, *up, *pos)
def setobj(o, x, yaw):
    c, s_ = math.cos(yaw), math.sin(yaw)
    E.wf(o + 0x50, x, 0.0, 0.0)
    for k in range(NN): node(o, k, 1.0, (c, s_, 0), (-s_, c, 0), (0, 0, 1), (x + k, 0, 0))
mkobj(0, OBJ, 0x1111, 0)                       # biped
mkobj(1, OBJ2, 0x2222, 6)                      # scenery (skipped)
mkobj(2, OBJ3, 0x3333, 2)                      # weapon (static)
setobj(OBJ, 0.0, 0.0); setobj(OBJ2, 5.0, 0.0); setobj(OBJ3, 7.0, 0.3)
GT = 0x730000; E.w32(0x2F8CA0, GT)
E.mu.mem_write(GT, bytes([1, 1, 0]))
def gtime(rem_ticks, dt_s, speed=1.0):
    E.wf(GT + 0x18, speed); E.wf(GT + 0x1C, rem_ticks / 30.0); E.wf(0x2E3680, dt_s); E.w8(0x2E36BE, 1)
OBS = 0x271550
def cam(x, yaw):
    E.wf(OBS, x, 0, 1); E.wf(OBS + 0x20, math.cos(yaw), math.sin(yaw), 0); E.wf(OBS + 0x2C, 0, 0, 1); E.wf(OBS + 0x38, 1.2)

def render_frame():
    seen.clear(); E.call(S['ip_render_wrap'], (0, 0)); return seen

E.w8(S['g_ip_en'], 1)
HDR_ON = int(os.environ.get('IP_HDR_ON', '1'))
if 'OCC_ip_hdr_on' in S: E.w32(S['OCC_ip_hdr_on'], HDR_ON)
CMP = int(os.environ.get('IP_CMP', '2'))          # #309: 0 = the node hashes, 1 = integer compare, 2 = MMX compare (the change decisions must not differ)
E.w32(S['OCC_ip_cmp_mode'], CMP)
E.w8(S['g_ip_low'], 0); E.w8(S['g_pffix'], 0)       # v2.12 alpha rule for the first sections
LAZY = 'OCC_ip_lazy_n' in S
if LAZY: E.w32(S['OCC_ip_lazy_n'], 0)             # gov10 lazy mode: own section at the end
SEEN = 'OCC_ip_seen_on' in S
if SEEN: E.w32(S['OCC_ip_seen_on'], 0)            # gov10 seen-only snapshots: own section at the end
print('== interpolation at 60 fps (alpha 0.5 then 1)')
cam(0.0, 0.0); gtime(0.0, 1 / 30.0); render_frame()   # a frame before the tick: raw camera C0
E.call(S['ip_tick_wrap'])                       # snapshot (prev = x 0, yaw 0)
setobj(OBJ, 1.0, 0.4); cam(1.0, 0.4)            # the tick moves the biped and the camera
gtime(0.0, 1 / 60.0)                            # remainder 0 + half a tick of frame time
f = render_frame()
check('alpha 0.5 computed', abs(E.rf(S['OCC_ip_alpha']) - 0.5) < 1e-4, E.rf(S['OCC_ip_alpha']))
check('object centre blended (x 0.5)', abs(f['c'][0] - 0.5) < 1e-4, f['c'])
n0 = f['n0']
check('node position blended (x 0.5)', abs(n0[10] - 0.5) < 1e-4, n0[10:13])
check('node forward = normalized mid rotation (yaw 0.2)', abs(n0[1] - math.cos(0.2)) < 2e-3 and abs(n0[2] - math.sin(0.2)) < 2e-3, n0[1:4])
check('camera position blended (x 0.5)', abs(f['cam'][0] - 0.5) < 1e-4, f['cam'])
check('camera forward blended (yaw 0.2)', abs(f['fwd'][0] - math.cos(0.2)) < 2e-3, f['fwd'])
check('after render: object restored', abs(E.rf(OBJ + 0x50) - 1.0) < 1e-6 and abs(E.rf(OBJ + NOFF + 40) - 1.0) < 1e-6)
check('after render: camera restored', abs(E.rf(OBS) - 1.0) < 1e-6)
check('blended: 1 object (scenery / static weapon skipped)', E.r32(S['OCC_ip_st']) == 1, E.r32(S['OCC_ip_st']))
gtime(0.5, 1 / 60.0)                            # second frame, no tick: alpha 1
f = render_frame()
check('next frame alpha 1 -> current state', abs(f['c'][0] - 1.0) < 1e-6 and abs(f['cam'][0] - 1.0) < 1e-6, (f['c'][0], f['cam'][0]))

print('== 30 fps / off / teleport / new object')
E.call(S['ip_tick_wrap']); setobj(OBJ, 2.0, 0.4); cam(2.0, 0.4)
gtime(0.0, 1 / 30.0); f = render_frame()
check('30 fps: alpha 1, no blending', abs(f['c'][0] - 2.0) < 1e-6 and E.r32(S['OCC_ip_st']) == 0)
E.call(S['ip_tick_wrap']); setobj(OBJ, 9.0, 0.4); cam(2.5, 0.4)
gtime(0.0, 1 / 60.0); f = render_frame()
check('teleport (7 units in a tick): drawn at the new spot', abs(f['c'][0] - 9.0) < 1e-6, f['c'])
check('camera still blended (0.5 units)', abs(f['cam'][0] - 2.25) < 1e-4, f['cam'])
E.call(S['ip_tick_wrap']); E.w16(HDR, 0x1112); setobj(OBJ, 9.5, 0.4)
f = render_frame()
check('slot reused by a new object (salt): not blended', abs(f['c'][0] - 9.5) < 1e-6, f['c'])
E.w16(HDR, 0x1111)
E.call(S['ip_tick_wrap']); setobj(OBJ, 10.0, 0.4); cam(30.0, 0.4)
f = render_frame()
check('camera cut (27 units): not blended', abs(f['cam'][0] - 30.0) < 1e-6, f['cam'])
E.w8(S['g_ip_en'], 0)
E.call(S['ip_tick_wrap']); setobj(OBJ, 11.0, 0.4); cam(31, 0.4)
f = render_frame()
check('INTERPOLATION OFF: current state', abs(f['c'][0] - 11.0) < 1e-6 and abs(f['cam'][0] - 31) < 1e-6)
E.w8(S['g_ip_en'], 1)
E.mu.mem_write(GT, bytes([1, 1, 1]))            # paused
E.call(S['ip_tick_wrap']); setobj(OBJ, 12.0, 0.4)
f = render_frame()
check('paused: current state', abs(f['c'][0] - 12.0) < 1e-6)
E.mu.mem_write(GT, bytes([1, 1, 0]))

print('== v2.13-pace3 constant lag (CLAG): drawn time evenly spaced at any cadence')
E.w8(S['g_ip_low'], 1); E.wf(S['OCC_ip_fmax'], 0.0)
# 24 FPS 2/3 cadence: game time = planned flip (vblanks 0,2,5,7,10..) -> frac 0,0,.5,.5,0..
g = 0.0; drawn = []
seq = [2, 3] * 12
for k, d in enumerate(seq):
    g_new = g + d / 2.0
    for j in range(int(g) + 1, int(g_new) + 1):
        E.call(S['ip_tick_wrap']); setobj(OBJ, float(j), 0.4)          # x = tick number
    g = g_new
    gtime(g - int(g), d / 60.0); f = render_frame()
    drawn.append((g, f['c'][0]))
lags = [round(gg - x, 4) for gg, x in drawn[6:]]
check('24 FPS (2/3 refreshes): constant lag behind game time (0.5 tick)', max(lags) - min(lags) < 1e-3 and abs(lags[0] - 0.5) < 1e-3, lags[:6])
# 60 FPS: frac 0 / .5 -> alpha .5 / 1 (as v2.12)
for k in range(8):
    if k % 2 == 0: E.call(S['ip_tick_wrap']); setobj(OBJ, 30.0 + k / 2, 0.4)
    gtime(0.0 if k % 2 == 0 else 0.5, 1 / 60.0); render_frame()
    if k >= 6: last = E.rf(S['OCC_ip_alpha'])
check('60 FPS unchanged: alpha 1 on the frame before a tick', abs(last - 1.0) < 1e-4, last)
# 30 FPS for a while: lag decays to 0 (alpha 1 = stock)
for k in range(80):
    E.call(S['ip_tick_wrap']); setobj(OBJ, 40.0 + k, 0.4); gtime(0.0, 1 / 30.0); render_frame()
check('30 FPS: lag decays to 0 (alpha 1)', abs(E.rf(S['OCC_ip_alpha']) - 1.0) < 1e-4, E.rf(S['OCC_ip_alpha']))
E.w8(S['g_ip_low'], 0)
gtime(0.0, 3 / 60.0); render_frame()
check('CLAG off (A/B): v2.12 rule (alpha 1 below 30 FPS)', abs(E.rf(S['OCC_ip_alpha']) - 1.0) < 1e-6)

print('== v2.13-pace4 camera on 2-tick frames (< 30 FPS): same drawn time as the objects')
E.w8(S['g_ip_low'], 1); E.w8(S['g_pffix'], 0)
E.call(S['ip_tick_wrap']); cam(100.0, 0.4); setobj(OBJ, 100.0, 0.4); gtime(0.5, 1 / 30.0); render_frame()      # last frame before the ticks
E.call(S['ip_tick_wrap']); setobj(OBJ, 101.0, 0.4); E.call(S['ip_tick_wrap']); setobj(OBJ, 102.0, 0.4)
cam(102.0, 0.4)                                                            # camera follows the object (2 ticks)
E.wf(S['OCC_ip_fmax'], 0.5); gtime(0.0, 3 / 60.0); f = render_frame()
check('2 ticks in a frame: camera x == object x (both 101.5)', abs(f['cam'][0] - f['c'][0]) < 1e-4 and abs(f['c'][0] - 101.5) < 1e-4, (f['cam'][0], f['c'][0]))
E.w8(S['g_ip_low'], 0)

print('== v2.13-pace3 per-frame nodes (wheels): detected, ride on the blended root')
E.w8(S['g_ip_low'], 0); E.w8(S['g_pffix'], 1)
def wheel(o, x, spin):   # node 0 chassis at x, node 2 'wheel' 1 unit ahead of the chassis
    setobj(o, x, 0.0)
    c, s_ = math.cos(spin), math.sin(spin)
    node(o, 2, 1.0, (c, 0, -s_), (0, 1, 0), (s_, 0, c), (x + 1.0, 0, 0))
E.call(S['ip_tick_wrap']); wheel(OBJ, 50.0, 0.0)
E.call(S['ip_tick_wrap']); wheel(OBJ, 51.0, 0.0)
gtime(0.0, 1 / 60.0); render_frame()                      # tick frame: hashes stored
wheel(OBJ, 51.0, 0.3); E.mu.mem_write(OBJ + NOFF + 2 * 52 + 40, struct.pack('<f', 52.0))   # per-frame: wheel moved, chassis not
gtime(0.5, 1 / 60.0); f = render_frame()
check('frame without a tick: wheel change detected (F 1 object / 1 node)', E.r32(S['OCC_ip_pf_obj']) == 1 and E.r32(S['OCC_ip_pf_nodes']) == 1, (E.r32(S['OCC_ip_pf_obj']), E.r32(S['OCC_ip_pf_nodes'])))
E.call(S['ip_tick_wrap']); wheel(OBJ, 52.0, 0.6); E.mu.mem_write(OBJ + NOFF + 2 * 52 + 40, struct.pack('<f', 53.0))
gtime(0.0, 1 / 60.0)
seen2 = {}
def render2(a):
    render(a); seen2['w'] = E.rf(OBJ + NOFF + 2 * 52, 13)
E.stubs[0xBCB30] = (2, render2); f = render_frame()
w = seen2['w']; root = f['n0']
check('PFFIX: wheel keeps its offset to the blended chassis (+1 from 51.5)', abs(root[10] - 51.5) < 1e-4 and abs(w[10] - (root[10] + 1.0)) < 1e-4, (root[10], w[10]))
check('PFFIX: wheel keeps its current spin (0.6 rad)', abs(math.atan2(-w[3], w[1]) - 0.6) < 1e-4)
def render3(a):
    render(a); E.mu.mem_write(OBJ + NOFF + 52 + 40, struct.pack('<f', 99.0))   # render rewrites node 1
E.stubs[0xBCB30] = (2, render3)
E.call(S['ip_tick_wrap']); wheel(OBJ, 53.0, 0.6); gtime(0.0, 1 / 60.0); render_frame()
check('node rewritten while drawing: W 1 object / 1 node', E.r32(S['OCC_ip_w_obj']) == 1 and E.r32(S['OCC_ip_w_nodes']) == 1, (E.r32(S['OCC_ip_w_obj']), E.r32(S['OCC_ip_w_nodes'])))
E.stubs[0xBCB30] = (2, render)
E.call(S['ip_tick_wrap']); wheel(OBJ, 54.0, 0.6); gtime(0.0, 1 / 60.0); render_frame()      # #309: bit-exact change test: -0.0 vs +0.0 and a NaN are decided on the bits, not the float compare
def pfcount(): return (E.r32(S['OCC_ip_pf_obj']), E.r32(S['OCC_ip_pf_nodes']))
E.mu.mem_write(OBJ + NOFF + 2 * 52 + 48, struct.pack('<I', 0x80000000)); gtime(0.5, 1 / 60.0); render_frame()
check('+0.0 -> -0.0 (a float compare says equal): detected as a change', pfcount() == (1, 1), pfcount())
E.mu.mem_write(OBJ + NOFF + 2 * 52 + 48, struct.pack('<I', 0x7FC00000)); gtime(0.5, 1 / 60.0); render_frame()
check('-0.0 -> NaN: detected', pfcount() == (1, 1), pfcount())
gtime(0.5, 1 / 60.0); render_frame()
check('the same NaN bits again (a float compare says changed): NOT a change', pfcount() == (0, 0), pfcount())
E.mu.mem_write(OBJ + NOFF + 2 * 52 + 48, struct.pack('<I', 0x7FC00001)); gtime(0.5, 1 / 60.0); render_frame()
check('NaN payload differs: detected', pfcount() == (1, 1), pfcount())
E.w8(S['g_pffix'], 0)
E.mu.mem_write(S['OCC_ip_pfm'] and E.r32(S['OCC_ip_pfm']) or 0x700, bytes(2048 * 16))   # forget per-frame masks

print('== big rotation (143 degrees in one tick): v2.13 blended along the shortest arc')
E.call(S['ip_tick_wrap']); setobj(OBJ, 12.0, 0.4); gtime(0.0, 1 / 60.0); render_frame()
E.call(S['ip_tick_wrap']); setobj(OBJ, 12.5, 0.4 + 2.5); cam(31.2, 0.4)
gtime(0.0, 1 / 60.0); f = render_frame()
check('node forward = mid rotation (yaw 1.65)', abs(f['n0'][1] - math.cos(1.65)) < 1e-3 and abs(f['n0'][2] - math.sin(1.65)) < 1e-3, f['n0'][1:4])
print('== v2.13 quaternion rotation (spinning wheel 120 degrees per tick, about the left axis)')
def setwheel(o, x, ang):
    c, s_ = math.cos(ang), math.sin(ang)
    E.wf(o + 0x50, x, 0.0, 0.0)
    for k in range(NN): node(o, k, 1.0, (c, 0, -s_), (0, 1, 0), (s_, 0, c), (x, 0, 0))
E.call(S['ip_tick_wrap']); setwheel(OBJ, 15.0, 0.0); E.call(S['ip_tick_wrap']); setwheel(OBJ, 15.1, math.radians(120))
gtime(0.0, 1 / 60.0); f = render_frame()
n0 = f['n0']; ang = math.degrees(math.atan2(-n0[3], n0[1]))
check('QROT: drawn at 60 degrees (mid), axes orthonormal', abs(ang - 60) < 0.5 and abs(n0[1] * n0[7] + n0[2] * n0[8] + n0[3] * n0[9]) < 1e-4, '%.2f deg' % ang)
check('QROT: counted as a > 90 degree node', E.r32(S['OCC_ip_big']) == 3, E.r32(S['OCC_ip_big']))
for deg in (30.0, 89.0, 170.0):
    E.call(S['ip_tick_wrap']); setwheel(OBJ, 15.3, 0.0); E.call(S['ip_tick_wrap']); setwheel(OBJ, 15.4, math.radians(deg))
    f = render_frame(); n0 = f['n0']; ang = math.degrees(math.atan2(-n0[3], n0[1]))
    check('QROT %d degrees per tick -> half %.1f' % (deg, deg / 2), abs(ang - deg / 2) < 0.5, '%.2f' % ang)

print('== BUG-010 restore safety (handle re-check) / per-node teleport guard')
E.w8(S['g_ip_low'], 0); E.w8(S['g_pffix'], 0)
def kill(how):
    def r(a):
        render(a); E.wf(OBJ + 0x50, 777.0); E.wf(OBJ + NOFF + 40, 777.0)    # the slot's memory after the 'delete'
        if how == 'deleted': E.w16(HDR, 0)
        elif how == 'recycled': E.w16(HDR, 0x1199)
        elif how == 'moved': E.w32(HDR + 8, OBJ2)                         # same salt, other datum
    return r
for how in ('deleted', 'recycled', 'moved'):
    E.call(S['ip_tick_wrap']); setobj(OBJ, 600.0, 0.4); E.call(S['ip_tick_wrap']); setobj(OBJ, 601.0, 0.4)
    E.stubs[0xBCB30] = (2, kill(how)); gtime(0.0, 1 / 60.0); f = render_frame()
    check('object %s while rendering: blended (600.5), then NO restore write' % how,
          abs(f['c'][0] - 600.5) < 1e-4 and E.rf(OBJ + 0x50) == 777.0 and E.rf(OBJ + NOFF + 40) == 777.0, (f['c'][0], E.rf(OBJ + 0x50)))
    E.stubs[0xBCB30] = (2, render); E.w16(HDR, 0x1111); E.w32(HDR + 8, OBJ); setobj(OBJ2, 5.0, 0.0)
E.call(S['ip_tick_wrap']); setobj(OBJ, 602.0, 0.4); E.call(S['ip_tick_wrap']); setobj(OBJ, 603.0, 0.4)
f = render_frame()
check('object alive: restored to the current tick (603)', abs(f['c'][0] - 602.5) < 1e-4 and E.rf(OBJ + 0x50) == 603.0 and E.rf(OBJ + NOFF + 40) == 603.0)
seen5 = {}
def render5(a): render(a); seen5['n1'] = E.rf(OBJ + NOFF + 52, 13); seen5['n2'] = E.rf(OBJ + NOFF + 104, 13)
E.stubs[0xBCB30] = (2, render5)
E.call(S['ip_tick_wrap']); setobj(OBJ, 610.0, 0.4); E.call(S['ip_tick_wrap']); setobj(OBJ, 611.0, 0.4)
E.wf(OBJ + NOFF + 52 + 40, 611.0 + 1.0 + 5.0, 0.0, 0.0)                  # node 1 jumps 6 units in the tick, the centre 1
f = render_frame()
check('node jump (6 units vs the centre\'s 1): whole object drawn current, not lerped',
      abs(seen5['n1'][10] - 617.0) < 1e-4 and abs(f['n0'][10] - 611.0) < 1e-4 and abs(seen5['n2'][10] - 613.0) < 1e-4 and abs(f['c'][0] - 611.0) < 1e-4,
      (f['c'][0], f['n0'][10], seen5['n1'][10], seen5['n2'][10]))
check('node jump: restored to the current tick after render', E.rf(OBJ + 0x50) == 611.0 and E.rf(OBJ + NOFF + 52 + 40) == 617.0)
E.call(S['ip_tick_wrap']); setobj(OBJ, 610.0, 0.4); E.call(S['ip_tick_wrap']); setobj(OBJ, 613.5, 0.4)   # fast mover: 3.5 units per tick, nodes with it
f = render_frame()
check('fast object (3.5 units / tick): every node blended with it (611.75)', abs(seen5['n1'][10] - 612.75) < 1e-4 and abs(seen5['n2'][10] - 613.75) < 1e-4 and abs(f['c'][0] - 611.75) < 1e-4, (seen5['n1'][10], f['c'][0]))
E.call(S['ip_tick_wrap']); setobj(OBJ, 620.0, 0.4); E.call(S['ip_tick_wrap']); setobj(OBJ, 623.5, 0.4)
E.wf(OBJ + NOFF + 52 + 40, 623.5 + 1.0 + 1.0, 0.0, 0.0)                  # centre 3.5, node 1 4.5 absolute = 1.0 relative
f = render_frame()
check('centre 3.5 / node 4.5 units a tick (1.0 relative to the centre): guard is centre-relative -> blended (621.75)',
      abs(f['c'][0] - 621.75) < 1e-4 and abs(seen5['n1'][10] - 623.25) < 1e-4, (f['c'][0], seen5['n1'][10]))
E.stubs[0xBCB30] = (2, render)

if LAZY:
    print('== gov10 lazy interpolation (steady 30 FPS: no snapshots / hashing)')
    E.w32(S['OCC_ip_lazy_n'], 5); E.w8(S['g_ip_low'], 0)
    for k in range(8):
        E.call(S['ip_tick_wrap']); setobj(OBJ, 200.0 + k, 0.4); gtime(0.0, 1 / 30.0); render_frame()
    check('8 frames at 30 FPS (1 tick each, alpha 1) -> lazy', E.r32(S['OCC_ip_lazy']) == 1 and E.r32(S['OCC_ip_lazy_frames']) >= 3)
    E.call(S['ip_tick_wrap'])
    check('lazy: the tick takes no snapshot', E.r32(S['OCC_ip_ready']) == 0)
    setobj(OBJ, 210.0, 0.4); gtime(0.0, 1 / 60.0); f = render_frame()
    check('first 60 FPS frame: newest tick unblended (stock), lazy off', abs(f['c'][0] - 210.0) < 1e-6 and E.r32(S['OCC_ip_lazy']) == 0, f['c'])
    gtime(0.5, 1 / 60.0); render_frame()
    E.call(S['ip_tick_wrap']); setobj(OBJ, 211.0, 0.4); gtime(0.0, 1 / 60.0); f = render_frame()
    check('next tick: snapshots back, blended again (x 210.5)', abs(f['c'][0] - 210.5) < 1e-4, f['c'])
    E.w32(S['OCC_ip_lazy_n'], 0)
if 'OCC_gov_cs_ip' in S:
    print('== gov10 CPU stage: below-30 interpolation shed')
    E.w8(S['g_ip_low'], 1); E.wf(S['OCC_ip_fmax'], 0.5); E.w32(S['OCC_gov_cs_ip'], 1)
    E.call(S['ip_tick_wrap']); setobj(OBJ, 400.0, 0.4); E.call(S['ip_tick_wrap']); setobj(OBJ, 401.0, 0.4)
    gtime(0.0, 3 / 60.0); f = render_frame()
    check('shed: a 20 FPS frame shows the newest tick (alpha 1, as stock)', abs(E.rf(S['OCC_ip_alpha']) - 1.0) < 1e-6 and abs(f['c'][0] - 401.0) < 1e-6, f['c'])
    E.w32(S['OCC_gov_cs_ip'], 0); E.call(S['ip_tick_wrap']); setobj(OBJ, 402.0, 0.4); gtime(0.0, 3 / 60.0); E.wf(S['OCC_ip_fmax'], 0.5); render_frame()
    check('back on: the same frame is blended again (alpha < 1)', E.rf(S['OCC_ip_alpha']) < 0.99, E.rf(S['OCC_ip_alpha']))
    E.w8(S['g_ip_low'], 0)
check('pools allocated once (4, + the 2 compare copies of #309 when on)', heap[0] - 0x600000 == 2048 * 24 + 65536 * 4 * 2 + 2048 * 16 + ((65536 // 13 + 1) * 8 + 2048 * 21 + 15) // 16 * 16 +
      (2 * (((65536 // 13 + 1) * 52 + 15) // 16 * 16) if CMP else 0), hex(heap[0]))

if SEEN:
    print('== gov10 seen-only snapshots (objects in the last renders + their attachments)')
    E.w32(S['OCC_ip_seen_on'], 1); E.w8(S['g_ip_low'], 0)
    def mark(o):
        E.mu.reg_write(UC_X86_REG_EBP, o); E.call(S['ip_mark'])
    E.call(S['ip_tick_wrap']); setobj(OBJ, 300.0, 0.4); gtime(0.0, 1 / 30.0); render_frame()   # (allocates the table)
    for k in range(3): gtime(0.0, 1 / 30.0); E.call(S['ip_tick_wrap']); setobj(OBJ, 301.0 + k, 0.4); render_frame()
    E.call(S['ip_tick_wrap']); setobj(OBJ, 305.0, 0.4); gtime(0.0, 1 / 60.0); f = render_frame()
    check('object not drawn lately: no snapshot -> newest tick (x 305)', abs(f['c'][0] - 305.0) < 1e-6 and E.r32(S['OCC_ip_unseen']) == 0 and E.r32(S['OCC_ip_unseen_pk']) >= 1, f['c'])
    mark(OBJ); gtime(0.5, 1 / 60.0); render_frame()
    E.call(S['ip_tick_wrap']); setobj(OBJ, 306.0, 0.4); gtime(0.0, 1 / 60.0); f = render_frame()
    check('drawn in the last render: snapshotted and blended (x 305.5)', abs(f['c'][0] - 305.5) < 1e-4, f['c'])
    # attachment: OBJ3 (weapon, moving) parented to OBJ; only OBJ is marked
    E.w32(OBJ3 + 0xCC, (0x1111 << 16) | 0)
    mark(OBJ); E.call(S['ip_tick_wrap']); setobj(OBJ3, 50.0, 0.3); setobj(OBJ, 307.0, 0.4); gtime(0.0, 1 / 30.0); render_frame()
    seen3 = {}
    def render4(a): render(a); seen3['c'] = E.rf(OBJ3 + 0x50, 3)
    E.stubs[0xBCB30] = (2, render4)
    mark(OBJ); E.call(S['ip_tick_wrap']); setobj(OBJ3, 51.0, 0.3); setobj(OBJ, 308.0, 0.4); gtime(0.0, 1 / 60.0); render_frame()
    check('attachment of a drawn object (parent chain +0xCC): blended (x 50.5)', abs(seen3['c'][0] - 50.5) < 1e-4, seen3['c'])
    E.stubs[0xBCB30] = (2, render)
    E.w32(OBJ3 + 0xCC, 0xFFFFFFFF); E.w32(S['OCC_ip_seen_on'], 0)
import hashlib
print('DIGEST %s (hdr_on %d, cmp %d)' % (hashlib.sha1(b''.join(d if isinstance(d, bytes) else d.encode() for d in DIGEST)).hexdigest(), HDR_ON, CMP))
print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
