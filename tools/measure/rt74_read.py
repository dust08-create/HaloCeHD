#!/usr/bin/env python3
"""rt74_read.py builds/<tag>.map [frames=60] | --file <dump.bin> [builds/<tag>.map] : task 074 render-target map probe (telem builds from
v2.15-rt74a; src/asm/62_telem.asm rt74_*; docs/design/render-targets.md section 6).
Console traffic: ONE poke (arm N frames) and, after a sleep, ONE 1 KB peek (no polling, BUG-040). Run from mod/ under the
lease: python3 tools/hw.py run -- tools/measure/rt74_read.py builds/<tag>.map 60
The raw block is saved to telemetry/rt74_<time>.bin; --file decodes a saved block offline (no console)."""
import sys, os, time, re, struct
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # libs (prof_run, ...) stay in tools/

PHASES = ['WB', 'SKY', 'PREP', 'OBJ', 'BSP1', 'FLR', 'LGT', 'DC1', 'SHD', 'DC2', 'SPL', 'P1', 'P2', 'P3', 'P4', 'TRS', 'P6',
          'FXP', 'TR1', 'WAT', 'TR2', 'FOG', 'POST', 'SCOPEA', 'SCOPEB', 'PRESENT']
# callers (return addresses) of 0x7E8A0 / 0x7E790 in the stock xbe -> owner (render-targets.md section 2)
CALLERS = {0x5B178: 'object shadow end (5AE60)', 0x622E3: 'BSP pass cb 0x622C0 -> screen', 0x64F79: 'water ripple gen end (64A20)',
           0x6544F: 'water draw: tex 6 (64F90)', 0x686D5: 'glass dynamic mirror: tex 1 (66510 group)', 0x6A5F3: 'shadow helper -> screen (6A5D0)',
           0x6A64D: 'shadow blur: tex 2 (6A630)', 0x6A88B: 'shadow blur -> RT 3 (6A630)', 0x6AAD7: 'shadow caster -> RT 2 (6A910)',
           0x6AB82: 'shadow receivers: tex 3 (6AB50)', 0x6B023: 'shadow receivers -> screen (6AB50)', 0x6C546: 'screen fx: tex (video)',
           0x6C726: 'screen fx: tex 0 / 7', 0x6C801: 'screen fx -> RT 7 / 0', 0x6D006: 'screen fx -> screen', 0x6E390: 'sensor composite -> screen',
           0x6E39E: 'sensor composite: tex 4', 0x6E685: 'sensor composite -> screen (2)', 0x6E901: 'motion sensor -> RT 4',
           0x7184A: 'sun blur: tex 4 / 5', 0x718A9: 'sun blur -> RT 4 / 5', 0x7196C: 'sun blur -> screen', 0x719C2: 'sun downsample: tex 0',
           0x71C62: 'sun downsample -> RT 4 / 5', 0x71CF1: 'sun downsample -> screen', 0x722EF: 'sun glow rays: tex 4',
           0x763B5: 'BSP dynamic mirror: tex 1 (76200)', 0x7D23E: 'camo snapshot: tex 0 (7D220)', 0x7D3A8: 'camo snapshot -> RT 1 (7D220)',
           0x7D463: 'camo snapshot -> screen', 0x7D869: 'camo draw: tex 1 (7D490)', 0x801B8: 'window begin (800E0)',
           0x7E91E: 'rasterizer_set_render_target', 0x184DEA: 'D3D AA copy setup (184D80)', 0x184FFA: 'D3D state restore (184FE0)',
           0x182062: 'SetRenderState_MultiSampleType', 0x64E4D: 'water ripple gen: RT 6 level (64A20)'}
TEXN = ['alias0 [0x2E359C]', 'alias1 [0x2E35A0]', 'quarter tex [0x2E35AC]', 'RT2 tex [0x2E35BC]', 'RT3 tex [0x2E35C4]', 'RT4 tex [0x2E35CC]',
        'RT5 tex [0x2E35D4]', 'RT6 tex [0x2E35DC]', 'depth alias tex7 [0x2E35F0]']
FMT = {0x05: 'R5G6B5 swz', 0x06: 'A8R8G8B8 swz', 0x07: 'X8R8G8B8 swz', 0x11: 'LIN_R5G6B5', 0x12: 'LIN_A8R8G8B8', 0x1E: 'LIN_X8R8G8B8',
       0x2A: 'D24S8 swz', 0x2E: 'LIN_D24S8', 0x2F: 'LIN_F24S8', 0x30: 'LIN_D16'}


MAPSYMS = []                                                # (address, label) from the build's .map: names the mod's own callers


def who(ret):
    if ret in CALLERS: return CALLERS[ret]
    best = None
    for a, nm in MAPSYMS:
        if a <= ret and (best is None or a > best[0]): best = (a, nm)
    return '%s+0x%x' % (best[1], ret - best[0]) if best and ret - best[0] < 0x2000 else '?'


def load_map(path):
    for l in open(path, errors='replace'):
        w = l.split()
        if len(w) == 3 and re.fullmatch(r'[0-9A-Fa-f]{6,8}', w[0]) and w[0] == w[1] and int(w[0], 16) >= 0x300000:
            MAPSYMS.append((int(w[0], 16), w[2]))


def fmt_desc(fmt, size):
    code = (fmt >> 8) & 0xFF
    if size: w, h, p = (size & 0xFFF) + 1, ((size >> 12) & 0xFFF) + 1, ((size >> 24) + 1) * 64
    else: w, h, p = 1 << ((fmt >> 20) & 0xF), 1 << ((fmt >> 24) & 0xF), 0     # swizzled: log2 dims in Format
    lv = (fmt >> 16) & 0xF
    return '%dx%d %s%s levels %d' % (w, h, FMT.get(code, hex(code)), (' pitch %d' % p) if p else '', lv)


def decode(b):
    if b[:4] != b'RT74': return {'error': 'no RT74 magic'}
    arm, left, frames, nsite, nsurf, drops, fc = struct.unpack_from('<7I', b, 4)
    out = {'frames': frames, 'left': left, 'armed_pending': arm, 'drops': drops, 'frame_count_end': fc, 'sites': [], 'surfaces': [], 'tex': []}
    f = max(frames, 1)
    for i in range(min(nsite, 48)):
        ret, key, n = struct.unpack_from('<3I', b, 0x20 + 12 * i)
        ph, case, sd, kind = key & 0xFF, (key >> 8) & 0xFF, (key >> 16) & 0xFF, key >> 24
        out['sites'].append({'kind': 'RT' if kind == 0 else 'TEX', 'case': case, ('stage' if kind else 'depth'): sd,
                             'phase': PHASES[ph] if ph < len(PHASES) else ph, 'caller': hex(ret), 'who': who(ret),
                             'per_frame': round(n / f, 3)})
    for i in range(min(nsurf, 12)):
        s, data, size, fmt, zeta, ret, pcn = struct.unpack_from('<7I', b, 0x260 + 28 * i)
        ph = pcn & 0xFF
        out['surfaces'].append({'surface': hex(s), 'data': hex(data), 'desc': fmt_desc(fmt, size), 'zeta': hex(zeta),
                                'phase': PHASES[ph] if ph < len(PHASES) else ph, 'caller': hex(ret), 'who': who(ret),
                                'data_rotates': bool(pcn & 0x100), 'per_frame': round((pcn >> 16) / f, 3)})
    for i, nm in enumerate(TEXN):
        fmt, size = struct.unpack_from('<2I', b, 0x3B0 + 8 * i)
        out['tex'].append({'name': nm, 'desc': fmt_desc(fmt, size) if fmt else 'null'})
    return out


def show(o):
    if 'error' in o: print(o['error']); return
    print('frames %(frames)d (left %(left)d, drops %(drops)d, g_frame_count %(frame_count_end)d)' % o)
    print('-- target calls per frame (caller order of first use)')
    for s in o['sites']:
        print('  %-3s case %d %-8s %-7s %-9s %6.2f  %s' % (s['kind'], s['case'], ('stage %d' % s['stage']) if 'stage' in s else ('depth %d' % s['depth']),
                                                     s['phase'], s['caller'], s['per_frame'], s['who']))
    print('-- SetRenderTarget surfaces per frame')
    for s in o['surfaces']:
        print('  %s data %s%s %-40s zeta %s %-7s %6.2f  via %s %s' % (s['surface'], s['data'], ' (rotates)' if s['data_rotates'] else '', s['desc'],
                                                                 s['zeta'], s['phase'], s['per_frame'], s['caller'], s['who']))
    print('-- Halo texture-target headers at the end of the window')
    for t in o['tex']: print('  %-30s %s' % (t['name'], t['desc']))


def main():
    a = sys.argv[1:]
    if a[:1] == ['--file']:
        if len(a) > 2: load_map(a[2])
        show(decode(open(a[1], 'rb').read())); return
    import prof_run as PR
    load_map(a[0])
    blk = None
    for l in open(a[0]):
        w = l.split()
        if w and w[-1] == 'rt74_blk': blk = int(w[0], 16)
    if blk is None: sys.exit('rt74_blk not in %s (needs a telem build from v2.15-rt74a)' % a[0])
    n = int(a[1]) if len(a) > 1 else 60
    PR.w32(blk + 4, n)                                      # arm: taken at the next Present mark
    time.sleep(n / 30.0 * 1.5 + 1.0)                        # >= n frames even at 20 fps; no polling
    b = PR.peek(blk, 1024)
    os.makedirs('telemetry', exist_ok=True)
    p = os.path.join('telemetry', 'rt74_%s.bin' % time.strftime('%Y%m%d-%H%M%S')); open(p, 'wb').write(b)
    print('raw block ->', p)
    show(decode(b))


if __name__ == '__main__':
    main()
