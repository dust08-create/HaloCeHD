"""BUG-044: real light/receiver wrappers, synthetic additive point-light scene.
Invoked by emu_perf; can run alone: python3 tests/light_scissor_cases.py XBE MAP.
D3D's eight inclusive windows are modelled as persistent registers. Reference
samples come from world triangles, independently of the assembly clip boxes.
"""
import math
import os
import random
import struct
import sys
from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_EBX, UC_X86_REG_ESP, UC_X86_REG_ESI


def run(Emu, xbe, mapfile):
    e = Emu(xbe, mapfile); s = e.S
    f = lambda *v: struct.pack('<%df' % len(v), *v)
    dev, cen, vb, vbo, desc, idx, ib, obs = [0x80E00000 + i * 0x10000 for i in range(8)]
    viewport = [0, 0, 1280, 720]; windows = [tuple(viewport)] + [(0, 0, 1, 1)] * 7
    traces = []; draws = []; at_entry = []; checks = []
    th = math.tan(math.radians(35)); tv = th * 720 / 1280
    def check(name, ok):
        checks.append(bool(ok)); print('  BUG044 %-66s %s' % (name, 'OK' if ok else 'FAIL'))
    def view(vp):
        viewport[:] = vp
        e.mu.mem_write(dev + 0xB00, struct.pack('<4I', *vp))
        e.mu.mem_write(0x2FC6C8, f(0, 0, 0, 1, 0, 0, 0, 0, 1))
        e.mu.mem_write(0x2FC7FC, b''.join(f(*p) for p in [(0, 0, 0)] + [(10, a * 10 * th, b * 10 * tv) for a in (-1, 1) for b in (-1, 1)]))
        windows[:] = [(vp[0], vp[1], vp[0] + vp[2], vp[1] + vp[3])] + [(0, 0, 1, 1)] * 7
    def scissors(a):
        n, exclusive, p = a
        assert not exclusive
        rects = [struct.unpack('<4i', e.mem(p + 16 * i, 16)) for i in range(n)]
        if n: windows[:n] = rects
        else: windows[0] = (viewport[0], viewport[1], viewport[0] + viewport[2], viewport[1] + viewport[3])
        traces.append((n, list(windows))); return 0
    e.stubs[0x181D50] = ('SetScissors', 3, scissors)
    e.stubs[0x7A3D0] = ('receiver', 3, lambda a: draws.append(list(windows)) or 0)
    e.w32(0x192390, dev); e.w32(0x2FCF60, 0)
    e.w32(vbo + 4, vb & 0x7FFFFFFF); e.mu.mem_write(desc, struct.pack('<H', 1) + bytes(14)); e.w32(desc + 0x10, vbo)
    e.w32(ib + 4, idx); e.w32(0x27FBB0, ib); e.w32(0x27CBA8 + 3 * 12, 0)
    e.mu.mem_write(s['g_popts_on'], b'\1'); e.mu.mem_write(s['g_popts_mask'], b'\x7f'); e.call(s['popts_update'])
    e.w32(s['gov_clip_budget'], 0x7FFFFFFF)
    def project(p):
        return (viewport[0] + viewport[2] * (0.5 - p[1] / p[0] / th / 2),
                viewport[1] + viewport[3] * (0.5 - p[2] / p[0] / tv / 2))
    def covered(rects, pts):
        for p in pts:
            if p[0] < 0.05: continue
            x, y = project(p)
            if not (viewport[0] <= x < viewport[0] + viewport[2] and viewport[1] <= y < viewport[1] + viewport[3]): continue
            if not any(l <= x < r and t <= y < b for l, t, r, b in rects): return False
        return True
    # Receiver islands leave large holes: multi-rect is profitable. More than 8
    # triangles force merges; overlapping copies exercise negative merge growth.
    islands = []
    for y in (-1.7, 1.7):
        for z in (-0.9, 0.9):
            islands.append(((10, y, z), (10, y + .14, z), (10, y, z + .14)))
    islands *= 3
    wide = [((9, -1.8, -.8), (11, -1.8, -.8), (10, -1.5, -.5))]
    def pass_(c, r, tris=(), bypass=None, live=1, spec=False):
        draws.clear(); traces.clear(); at_entry.clear()
        e.mu.mem_write(cen, f(*c)); e.mu.reg_write(UC_X86_REG_EBX, cen)
        e.mu.mem_write(s['g_lgt_live'], bytes([live])); e.mu.mem_write(s['g_lgt_mr'], b'\1')
        e.mu.mem_write(s['g_cpu_bound'], b'\0'); e.w32(s['g_clip_frame'], 0); e.w32(s['gov_clip_budget'], 0x7FFFFFFF)
        verts = [v for t in tris for v in t]
        if verts:
            e.mu.mem_write(vb, b''.join(f(*v) + bytes(20) for v in verts))
            e.mu.mem_write(idx, struct.pack('<%dH' % len(verts), *range(len(verts))))
        e.stubs[obs] = ('entry', 0, lambda a: at_entry.append(list(windows)) or 0)
        def change(a):
            if bypass == 'budget': e.w32(s['gov_clip_budget'], 0)
            if bypass == 'cpu': e.mu.mem_write(s['g_cpu_bound'], b'\1')
            return 0
        e.stubs[obs + 16] = ('bypass', 0, change)
        # Execute receiver hooks INSIDE the real pass wrapper. No recursive Emu.call.
        target = 0x547A0 if spec else 0x544D0; code = bytearray()
        def call(addr): code.extend(b'\xe8' + struct.pack('<I', (addr - (target + len(code) + 5)) & 0xFFFFFFFF))
        def recv(first, n):
            code.extend(b'\x68' + struct.pack('<I', desc) + b'\x68' + struct.pack('<I', first) + b'\x6a\x03\xb8' + struct.pack('<I', n))
            call(s['rd_any'])
        call(obs)
        if tris:
            if bypass:
                recv(0, len(islands)); call(obs + 16); recv(len(islands), len(wide))
            else: recv(0, len(tris))
        code.extend(b'\xb8\x78\x56\x34\x12\xc2\x10\x00'); e.mu.mem_write(target, bytes(code)); e.mu.ctl_remove_cache(target, target + len(code))
        e.call(s['lsc_547a0' if spec else 'lsc_544d0'], args=(0, struct.unpack('<I', f(r))[0], 7, 8))
        return (e.mu.reg_read(UC_X86_REG_ESP) == 0x50F000 and e.mu.reg_read(UC_X86_REG_EAX) == 0x12345678 and not e.mem(s['g_lsc_active'], 1)[0]
                and not e.mem(s['g_lgt_cur'], 1)[0] and windows[1:] == [(0, 0, 1, 1)] * 7 and windows[0] == (viewport[0], viewport[1], viewport[0] + viewport[2], viewport[1] + viewport[3]))
    view((0, 0, 1280, 720))
    # Multiple overlapping plasma light spheres; next light's first receiver may
    # be unclipppable, so test its ENTRY windows as well as its receiver windows.
    state_ok = True; lit_ok = True; multi = False
    for c, r, live, spec in [((10, 0, 0), 3, 1, False), ((10, -.5, 0), 3, 0, True),
                            ((.1, 0, 0), 2, 1, False), ((-.5, 0, 0), 2, 1, True), ((-4, 0, 0), 1, 1, False)]:
        state_ok &= pass_(c, r, islands if live and c[0] == 10 else (), live=live, spec=spec)
        if draws:
            multi |= any(n == 8 and len(set(ws)) > 2 for n, ws in traces)
            lit_ok &= covered(draws[0], [p for t in islands for p in t])
        if c[0] == 10: lit_ok &= covered(at_entry[0], [(10, -1.8, 0), (10, 1.8, 0)])
        else: lit_ok &= at_entry[0][0] == (0, 0, 1280, 720)
    check('overlapping omni / spec passes, near + behind camera, entry coverage', lit_ok)
    check('multi-rect exercised; every pass resets all hardware windows + stack', multi and state_ok)
    for bypass in ('budget', 'cpu'):
        ok = pass_((10, 0, 0), 3, islands + wide, bypass=bypass)
        check('%s bypass after multi-rect restores volume before next receiver' % bypass,
              ok and len(draws) == 2 and covered(draws[-1], [p for t in wide for p in t]))
    saved_islands, saved_wide = islands, wide
    islands = [tuple((1, y + dy, z + dz) for dy, dz in ((0,0),(.01,0),(0,.01)))
               for y in (-.25,.25) for z in (-.12,.12)] * 3
    wide = [((1, -.03, -.03), (1, .03, -.03), (1, 0, .03))]
    no_volume = True
    for bypass in ('budget', 'cpu'):
        no_volume &= pass_((-.1, 0, 0), 2, islands + wide, bypass=bypass)
        no_volume &= len(draws) == 2 and covered(draws[-1], [p for t in wide for p in t])
    check('near/behind-eye unscissored volume restored after budget / CPU bypass', no_volume)
    islands, wide = saved_islands, saved_wide
    # The helper is shared with shadow volumes and gets live viewport dimensions
    # every draw. Seed real light boxes before each mode/window transition.
    all_modes = True
    for vp in ((0, 0, 640, 480), (0, 0, 960, 540), (17, 23, 640, 360), (0, 0, 1920, 1080), (0, 0, 1280, 720)):
        view(vp); all_modes &= pass_((10, 0, 0), 3, islands)
        # shadow OBB after light receiver boxes: same .ncn path, no triangle clip
        sb = obs + 0x100
        e.mu.mem_write(sb, bytes(0x44)); e.mu.mem_write(sb + 0x10, f(0,1,0, 0,0,1, 1,0,0, 10,0,0, 1))
        e.mu.mem_write(s['lsc_box'], b'\2')
        e.mu.reg_write(UC_X86_REG_ESI, sb); e.call(s['sphere_scissor'], eax=0)
        all_modes &= covered(windows, [(10, -1, 0), (10, 1, 0), (10, 0, -1), (10, 0, 1)])
        e.mu.mem_write(s['lsc_box'], b'\0'); e.call(s['scis_n'], eax=0); e.mu.mem_write(s['g_lsc_active'], b'\0')
        all_modes &= pass_((10, -.5, 0), 3, live=0) and covered(at_entry[0], [(10, -1.8, 0), (10, 1.8, 0)])
    check('shadow / next light bounds rebuilt across resolution + offset windows', all_modes)
    # Deterministic independent world samples stress merging, overlap, rounding.
    rng = random.Random(161); sampled = True
    view((0, 0, 1280, 720))
    for k in range(24):
        tris = []
        for j in range(30):
            x, y, z = rng.uniform(9, 11), rng.uniform(-1.5, 1.5), rng.uniform(-1, 1)
            tris.append(((x,y,z), (x,y+.12,z), (x,y,z+.12)))
        case_ok = pass_((10, 0, 0), 3, tris) and len(draws) == 1 and covered(draws[0], [p for t in tris for p in t])
        sampled &= case_ok
    check('720 random overlapping receiver triangles: every lit vertex covered', sampled)
    return all(checks)


if __name__ == '__main__':
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
    ns = {'__file__': __file__}; exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split('E = Emu(sys.argv[1]')[0], ns)
    sys.exit(0 if run(ns['Emu'], sys.argv[1], sys.argv[2]) else 1)
