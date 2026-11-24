"""BUG-043: compiled first-person crease draws, shader outputs and software coverage A/B.

Called by emu_gpu's seammodel suite; this is a coverage model, not an NV2A raster emulator.
The LUT and microcode are read from the XBE, positions from the actual draw's declaration.
"""
import json
import math
import os
import re
import struct


def vertex(program, constants, inputs):
    registers, outputs, address = {}, {}, 0

    def source(token):
        neg = token.startswith('-')
        match = re.fullmatch(r'(R\d+|v\d+|c\[(A0\+)?(\d+)\])(\.[xyzw]+)?', token.lstrip('-'))
        base, relative, index, swizzle = match.groups()
        value = (registers.get(base, [0.] * 4) if base[0] == 'R' else inputs[int(base[1:])]
                 if base[0] == 'v' else constants.get(int(index) + (address if relative else 0), [0.] * 4))
        swizzle = (swizzle or '.xyzw')[1:]
        value = [value['xyzw'.index(c)] for c in (swizzle + swizzle[-1] * 4)[:4]]
        return [-x for x in value] if neg else value

    for line in program:
        for instruction in line.split(' + '):
            op, _, args = instruction.partition(' ')
            args = [a.strip() for a in args.split(',')]
            if op == 'ARL':
                address = math.floor(source(args[1])[0])
                continue
            if op == 'RCC' or 'R12' in args[1:] or 'c[58]' in instruction or 'c[59]' in instruction:
                continue  # shared Halo viewport epilogue: compare homogeneous clip output
            values = [source(a) for a in args[1:]]
            if op == 'MOV': result = values[0]
            elif op == 'DPH': result = [sum(a*b for a, b in zip(values[0][:3], values[1][:3])) + values[1][3]] * 4
            elif op in ('DP3', 'DP4'):
                n = int(op[-1]); result = [sum(a*b for a, b in zip(values[0][:n], values[1][:n]))] * 4
            else:
                operation = {'MUL': lambda a, b: a*b, 'ADD': lambda a, b: a+b,
                             'MAD': lambda a, b, c: a*b+c, 'MIN': min, 'MAX': max,
                             'SGE': lambda a, b: float(a >= b), 'SLT': lambda a, b: float(a < b)}[op]
                result = [operation(*v) for v in zip(*values)]
            name, _, mask = args[0].partition('.')
            target = (registers if name[0] == 'R' else outputs).setdefault(name, [0.] * 4)
            for c in mask or 'xyzw': target['xyzw'.index(c)] = result['xyzw'.index(c)]
    return registers, outputs


def run159(e):
    from nv2a_vsh.disassemble import disassemble
    from seam_step import lut_texels
    from PIL import Image, ImageChops
    mu, r, w, mem, SMS, scall = (e[k] for k in ('mu', 'r', 'w', 'mem', 'SMS', 'scall'))
    check, NM, ROWS = e['check'], e['NM32'], e['ROWS']
    print('---- task 159 / BUG-043: first-person interior crease, actual draws -> images / coverage')
    base = 0x82000000
    mu.mem_map(base, 0x10000)
    ctx, mats, shader, part, vb, ib, data, indices = [base + n for n in (0, 0x100, 0x200, 0x400, 0x500, 0x600, 0x1000, 0x2000)]
    # Two front-facing triangles with a shared interior crease at weapon distance.
    positions = [(0.631, -0.1413, -0.0461), (0.631, 0.1397, 0.0473),
                 (0.723, 0., -0.181), (0.723, 0., 0.179)]
    positions = [struct.unpack('<3f', struct.pack('<3f', *p)) for p in positions]
    mu.mem_write(data, b''.join(struct.pack('<3fI12xBBh', *p, 0, 0, 0xFD, 32767) for p in positions))
    mu.mem_write(indices, struct.pack('<6H', 0, 1, 2, 1, 0, 3))
    w(ctx, mats); mu.mem_write(ctx + 4, struct.pack('<H', 1))
    mu.mem_write(mats, struct.pack('<13f', 1, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0))
    mu.mem_write(ctx + 0xAC, struct.pack('<4f', 0.677, 0, 0, 0.3))
    mu.mem_write(shader + 0x24, struct.pack('<H', 4)); mu.mem_write(shader + 0x28, b'\x04')
    w(part + 0x48, 2); w(part + 0x50, ib); w(part + 0x54, 5); w(part + 0x58, 4); w(part + 0x64, vb)
    w(vb, 0x100); w(vb + 4, data & 0x7FFFFFFF); w(ib + 4, indices)
    saved_rows = ROWS[0]
    draws = []

    def capture(uc, at, size, _):
        sp = uc.reg_read(e['UC_X86_REG_ESP'])
        if not e['TS']['on'] or not e['CLO'] <= r(sp) < e['CHI']: return
        e['G'].scan()
        header = r(0x18F5C8)
        draws.append(dict(kind='h' if at == 0x184230 else 'c', first=r(sp + 8), count=r(sp + 12),
                          idx=None if at == 0x184230 else struct.unpack('<%dH' % r(sp + 8), mem(r(sp + 12), 2*r(sp + 8))),
                          header=header, data=r(header + 4) if header else 0, stride=r(0x18F5C0),
                          constants={k: struct.unpack('<4f', struct.pack('<4I', *(e['G'].const.get(k) or [0]*4))) for k in range(39, 58)}))

    hooks = [mu.hook_add(e['UC_HOOK_CODE'], capture, begin=a, end=a) for a in (0x184230, 0x1842D0)]
    programs = {}
    for name in ('se_vs_lvr', 'se_vs_h2', 'se_vs_h1'):
        a = SMS(name); n = r(a) >> 16
        words = struct.unpack('<%dI' % (4*n), mem(a + 4, 16*n))
        programs[name] = disassemble([list(words[4*i:4*i+4]) for i in range(n)], explain=False)

    def path(p):
        w(SMS('seam_hyb'), p); scall(NM['seam_hyb_path'], 0, 1, 0, 30000, 10000, 33333, 15)

    def record():
        mu.mem_write(SMS('g_vsm'), b''.join(struct.pack('<4f', *row) for row in fp))
        scall(SMS('seam_rec_fp'), ctx, part, shader, 1)

    def frame():
        draws.clear()
        e['se_frame'](extra=record, **({'src': 8} if e['TEL'] else {}))
        e['gpu_done'](); w(e['USER'] + 0x44, r(e['DEV']) & 0x7FFFFFFF)
        return list(draws)

    def np3(word):
        def signed(shift, bits): return (((word >> shift) & ((1 << bits)-1)) ^ (1 << (bits-1))) - (1 << (bits-1))
        return [signed(0, 11)/1023, signed(11, 11)/1023, signed(22, 10)/511, 1.]

    def hybrid(d):
        # Decode the compiled declaration, so the same regression can run against the old packed XBE.
        decl = SMS('semh_decl2'); kind = (r(decl + 4) >> 16) & 255
        vertices = []
        for i in range(d['first'], d['first'] + d['count']):
            raw = mem((d['data'] | 0x80000000) + i*d['stride'], d['stride'])
            if kind == 0x16: q, offset = np3(struct.unpack_from('<I', raw)[0]), 4
            elif kind == 0x32: q, offset = list(struct.unpack_from('<3f', raw)) + [1.], 12
            else: raise AssertionError('unexpected F2 position declaration %x' % kind)
            n1, n2 = struct.unpack_from('<2I', raw, offset); dist = struct.unpack_from('<2h', raw, offset + 8)
            vertices.append({0: q, 1: np3(n1), 2: np3(n2), 3: [dist[0]/32767, dist[1]/32767, 0., 1.]})
        return vertices

    def crease(dv, cpu):
        result = []
        for d in dv:
            if cpu:
                if d['kind'] != 'c' or d['header'] != vb: continue
                for i in range(0, len(d['idx']), 2):
                    if set(d['idx'][i:i+2]) == {0, 1}:
                        result.append([vertex(programs['se_vs_lvr'], d['constants'], {0: list(positions[v]) + [1.]})[1]
                                       for v in d['idx'][i:i+2]])
            elif d['kind'] == 'h':
                vs = hybrid(d)
                for i in range(0, len(vs), 2):
                    outs = [vertex(programs['se_vs_h2'], d['constants'], v)[1] for v in vs[i:i+2]]
                    if all(o['oPos'][3] > 0 for o in outs):
                        result.append(outs)
        if not cpu:
            # Identify the same edge from its endpoints, allowing the old packed error.
            targets = sorted(screen(o) for o in cpu_line)
            result = [line for line in result if max(math.dist(p, q) for p, q in
                      zip(targets, sorted(screen(o) for o in line))) < 1.]
        check('159 exactly one %s draw of the interior edge' % ('CPU' if cpu else 'hybrid'), len(result) == 1, len(result))
        return result[0] if len(result) == 1 else []

    def screen(o):
        p = o['oPos']; return (640*p[0]/p[3]+640.5, -360*p[1]/p[3]+360.5)

    try:
        scall(NM['sem_reset']); path(1)
        ROWS[0] = e['cam_rows']((0, 0, 0), 0, 0)
        fp = [list(row) for row in ROWS[0]]
        fp[2] = [x*0.25 for x in fp[2]]; fp[2][3] += 0.001
        for _ in range(4): dc = frame()
        cpu = cpu_line = crease(dc, True)
        path(2)
        for _ in range(24): dh = frame()
        hyb = crease(dh, False)
        check('159 CPU and hybrid both draw the first-person interior crease', len(cpu) == len(hyb) == 2, (len(cpu), len(hyb)))
        if not cpu or not hyb: return
        csort, hsort = [sorted(line, key=screen) for line in (cpu, hyb)]
        depth_error = max(abs(c['oPos'][2]/c['oPos'][3] - h['oPos'][2]/h['oPos'][3]) for c, h in zip(csort, hsort))
        texture_error = max(abs(c[key][j]/c[key][3] - h[key][j]/h[key][3])
                            for c, h in zip(csort, hsort) for key in ('oT0', 'oT1', 'oT2') for j in (0, 1))
        world_z = sum(ROWS[0][2][j]*positions[0][j] for j in range(3)) + ROWS[0][2][3]
        check('159 FP depth differs from world; both paths use the same FP projection / pull',
              abs(world_z/cpu[0]['oPos'][3] - cpu[0]['oPos'][2]/cpu[0]['oPos'][3]) > .1 and depth_error < 1e-7, depth_error)
        check('159 LUT coordinates and sample side agree (<0.001 px)', texture_error < .001, texture_error)
        lut = lut_texels(struct.unpack('<4096I', mem(r(SMS('se_mlut')), 16384)))
        outdir = os.path.join(os.environ.get('EMU_OUT', 'telemetry/task159'), 'coverage159')
        os.makedirs(outdir, exist_ok=True)
        # Render one selected line, using its actual oT0/oT1/oT2 at the perpendicular foot (the existing BUG-041 model).
        a, b = sorted([screen(o) for o in cpu]); slope = (b[1]-a[1])/(b[0]-a[0]); intercept = a[1]-slope*a[0]
        box = (int(a[0])+2, int(min(a[1], b[1]))-3, int(b[0])-2, int(max(a[1], b[1]))+4)
        def scene(x, y): return 48 if y+0.5 < slope*(x+0.5)+intercept else 224
        def render(line):
            line = sorted(line, key=lambda o: screen(o)[0]); p, q = [screen(o) for o in line]
            dx, dy = q[0]-p[0], q[1]-p[1]; l2 = dx*dx+dy*dy
            rgb, alphas = [], []
            for y in range(box[1], box[3]):
                for x in range(box[0], box[2]):
                    t = ((x+0.5-p[0])*dx+(y+0.5-p[1])*dy)/l2
                    foot = (p[0]+t*dx, p[1]+t*dy); alpha = 0.; c = scene(x, y)
                    if 0 < t < 1 and math.hypot(foot[0]-x-0.5, foot[1]-y-0.5) < 0.5:
                        tex = [[(1-t)*line[0][key][j]/line[0][key][3] + t*line[1][key][j]/line[1][key][3] for j in (0, 1)] for key in ('oT0', 'oT1', 'oT2')]
                        alpha, beta = lut[math.floor((tex[0][1] % 1)*64)][math.floor((tex[0][0] % 1)*64)]
                        taps = [scene(math.floor(u), math.floor(v)) for u, v in tex[1:]]
                        c = c*(1-alpha)+alpha*(taps[0]*beta+taps[1]*(1-beta))
                    rgb.append(round(c)); alphas.append(round(alpha*255))
            image = Image.new('L', (box[2]-box[0], box[3]-box[1])); image.putdata(rgb)
            return image, alphas
        ci, ca = render(cpu); hi, ha = render(hyb)
        ci.save(os.path.join(outdir, 'cpu.png')); hi.save(os.path.join(outdir, 'hyb.png'))
        ImageChops.difference(ci, hi).save(os.path.join(outdir, 'diff.png'))
        endpoints = sorted([screen(o) for o in hyb])
        error = max(math.dist(p, q) for p, q in zip((a, b), endpoints))
        changed = sum(x != y for x, y in zip(ci.getdata(), hi.getdata()))
        image_error = ImageChops.difference(ci, hi).getextrema()[1]
        alpha_error = max(abs(x-y) for x, y in zip(ca, ha))
        metric = dict(endpoint_px=error, texture_px=texture_error, depth_ndc=depth_error, max_image_byte=image_error, changed_pixels=changed, max_alpha_byte=alpha_error,
                      cpu_pixels=sum(x > 0 for x in ca), hyb_pixels=sum(x > 0 for x in ha), cpu=[a,b], hyb=endpoints)
        json.dump(metric, open(os.path.join(outdir, 'metrics.json'), 'w'), indent=2)
        print('  159 coverage:', metric)
        check('159 first-person crease matches CPU position (<0.001 px), coverage alpha and blended image',
              error < 0.001 and alpha_error <= 2 and changed <= 1 and image_error <= 2 and sum(x > 0 for x in ca) == sum(x > 0 for x in ha), metric)
    finally:
        path(1); w(SMS('seam_hyb'), 0); scall(NM['sem_reset'])
        ROWS[0] = saved_rows
        for h in hooks: mu.hook_del(h)
        mu.mem_unmap(base, 0x10000)
