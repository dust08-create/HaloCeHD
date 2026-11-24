"""task 151d: S-HYB program grouping (seam_model.c sem_psched, seam_hyb.c H2 / H1 resident) on emu_gpu's real D3D push buffer.

Called by emu_gpu's seammodel suite (and EMU_SEAM_ONLY=151d) after seam114e, with 059's skinned tube (RES59) still set up.
A field of skinned tube instances (HS) and rigid lumpy spheres (H2; one large one: H1), forced S-HYB, in Halo's record order.
Per frame, from the push stream: every LoadVertexShader (0x1E9C + its 0x0B00 words: the program by its size) and Select (0x1EA0).
Per draw: the program at the selected start slot (G.runs) = the expected microcode (H2 / H1 at their own slots are never clobbered),
and the draw's EFFECT = its vertex outputs, interpreted from the build's microcode with the decoded VB inputs and the constants the
GPU model holds at the draw. A / B (telem poke seam_pgoff = the old in-order draws, same build, same frame state):
  - the multiset of draw effects is identical (same lines, same constants: the grouping changes only the order);
  - every pair of draws whose order changed has disjoint pixel boxes (their clip outputs, + 4 px for the line and the PS taps): the
    line PS reads the colour target and blends, so only disjoint draws may swap - then the framebuffer is identical;
  - loads per frame <= one per program; the budget's shed records (SEM_FL_SIL), the telem time budget (grouping off: identical order),
    151c's LOD levels (far / mid / near instances) and the line cap's cut draw the same set.
On a build without seam_pgoff (main before 151d) it only prints the load counts (the "before" measurement)."""
import math
import os
import random
import re
import struct


def _compile(lines):
    """the disassembled microcode -> a list of (op, dst, mask, srcs) for a fast float64 interpreter (as seam_coverage.vertex)"""
    prog = []
    for line in lines:
        for ins in line.split(' + '):
            op, _, args = ins.partition(' ')
            a = [x.strip() for x in args.split(',')]
            if op != 'ARL' and (op == 'RCC' or 'R12' in a[1:] or 'c[58]' in ins or 'c[59]' in ins): continue   # (Halo's viewport epilogue)
            srcs = []
            for t in a[1:]:
                neg = t.startswith('-'); m = re.fullmatch(r'(R\d+|v\d+|c\[(A0\+)?(\d+)\])(\.[xyzw]+)?', t.lstrip('-'))
                base, rel, idx, sw = m.groups(); sw = (sw or '.xyzw')[1:]; sw = [('xyzw'.index(c)) for c in (sw + sw[-1] * 4)[:4]]
                srcs.append((base[0], base if base[0] != 'c' else None, int(idx) if idx else (int(base[1:]) if base[0] == 'v' else 0), bool(rel), sw, neg))
            name, _, mask = a[0].partition('.')
            prog.append((op, name, [('xyzw'.index(c)) for c in (mask or 'xyzw')], srcs))
    return prog


def _run(prog, C, V):
    R, O, A0 = {}, {}, 0
    def src(s):
        kind, base, idx, rel, sw, neg = s
        v = R.get(base, (0.0,) * 4) if kind == 'R' else V[idx] if kind == 'v' else C.get(idx + (A0 if rel else 0), (0.0,) * 4)
        v = [v[i] for i in sw]
        return [-x for x in v] if neg else v
    for op, dst, mask, srcs in prog:
        if op == 'ARL': A0 = math.floor(src(srcs[0])[0]); continue
        s = [src(x) for x in srcs]
        if op == 'MOV': res = s[0]
        elif op == 'MUL': res = [p * q for p, q in zip(s[0], s[1])]
        elif op == 'ADD': res = [p + q for p, q in zip(s[0], s[1])]
        elif op == 'MAD': res = [p * q + t for p, q, t in zip(s[0], s[1], s[2])]
        elif op == 'MAX': res = [max(p, q) for p, q in zip(s[0], s[1])]
        elif op == 'MIN': res = [min(p, q) for p, q in zip(s[0], s[1])]
        elif op == 'SGE': res = [1.0 if p >= q else 0.0 for p, q in zip(s[0], s[1])]
        elif op == 'SLT': res = [1.0 if p < q else 0.0 for p, q in zip(s[0], s[1])]
        elif op == 'DP3': res = [sum(p * q for p, q in zip(s[0][:3], s[1][:3]))] * 4
        elif op == 'DP4': res = [sum(p * q for p, q in zip(s[0], s[1]))] * 4
        elif op == 'DPH': res = [sum(p * q for p, q in zip(s[0][:3], s[1][:3])) + s[1][3]] * 4
        elif op == 'RCP': res = [1.0 / s[0][0] if s[0][0] else float('inf')] * 4
        elif op == 'RSQ': res = [1.0 / math.sqrt(abs(s[0][0])) if s[0][0] else float('inf')] * 4
        elif op == 'EXP' or op == 'LOG' or op == 'LIT' or op == 'EXPP' or op == 'LOGP' or op == 'DST': raise AssertionError('151d interpreter: %s' % op)
        else: raise AssertionError('151d interpreter: %s' % op)
        tgt = R.setdefault(dst, [0.0] * 4) if dst[0] == 'R' else O.setdefault(dst, [0.0] * 4)
        if isinstance(tgt, tuple): tgt = list(tgt)
        for i in mask: tgt[i] = res[i]
        (R if dst[0] == 'R' else O)[dst] = tgt
    return O


def run151d(e):
    from nv2a_vsh.disassemble import disassemble
    mu, r, w, mem, SMS, scall = (e[k] for k in ('mu', 'r', 'w', 'mem', 'SMS', 'scall'))
    check, NM, TEL, G, DEV, USER, S = e['check'], e['NM32'], e['TEL'], e['G'], e['DEV'], e['USER'], e['S']
    RES59 = e['RES59']; f32a, f2u = e['f32a'], e['f2u']
    print('---- task 151d: S-HYB program grouping (loads / selects per frame, draw effects, swapped pairs disjoint, budget / LOD / cap)')
    if 'semk_build' not in NM or 'semh_build' not in NM or not RES59:
        check('151d build has S-HYB rigid + skinned and 059\'s tube', False); return
    GRP = 'OCC_seam_pgoff' in S                                          # (the A / B poke: telem builds with 151d)
    HAS = 'sem_psched' in NM                                             # (main before 151d: the measurement only)
    ctx59, part59, sh59, pose = (RES59[k] for k in ('ctx', 'part', 'sh', 'pose'))
    base = 0x85000000
    try: mu.mem_map(base, 0x400000)
    except Exception: pass
    rctx, rmats = base, base + 0x1000
    mu.mem_write(rctx, bytes(0xC4)); w(rctx, rmats); mu.mem_write(rctx + 4, struct.pack('<H', 1))
    rnd = random.Random(151)
    f32 = lambda x: struct.unpack('<f', struct.pack('<f', x))[0]
    def pnorm(v):
        l = math.sqrt(sum(c * c for c in v)); x, y, z = (c / l for c in v)
        return (int(round(x * 1023)) & 0x7FF) | (int(round(y * 1023)) & 0x7FF) << 11 | (int(round(z * 511)) & 0x3FF) << 22
    def mesh(k, NA, NB, rad=1.0, amp=0.1):
        b = base + 0x20000 + 0x10000 * k; part, vb, ib, data, idx = b, b + 0x200, b + 0x300, b + 0x1000, b + 0x8000
        V = [(0.0, 0.0, rad)]
        for j in range(1, NB):
            th = math.pi * j / NB
            for i in range(NA):
                ph = 2 * math.pi * (i + 0.37 * j) / NA; rr = rad * (1.0 + amp * rnd.uniform(-1, 1))
                V.append((rr * math.sin(th) * math.cos(ph), rr * math.sin(th) * math.sin(ph), rr * math.cos(th)))
        V.append((0.0, 0.0, -rad)); S_ = len(V) - 1
        ring = lambda j, i: 1 + (j - 1) * NA + (i % NA)
        tris = [(0, ring(1, i), ring(1, i + 1)) for i in range(NA)]
        for j in range(1, NB - 1):
            for i in range(NA): tris += [(ring(j, i), ring(j + 1, i), ring(j + 1, i + 1)), (ring(j, i), ring(j + 1, i + 1), ring(j, i + 1))]
        tris += [(S_, ring(NB - 1, i + 1), ring(NB - 1, i)) for i in range(NA)]
        V = [tuple(f32(c) for c in v) for v in V]
        mu.mem_write(data, b''.join(struct.pack('<3fI12xBBh', *v, pnorm(v), 0, 0xFD, 32767) for v in V))
        mu.mem_write(idx, b''.join(struct.pack('<3H', *t) for t in tris))
        mu.mem_write(part, bytes(0x68)); w(part + 0x48, len(tris)); w(part + 0x50, ib)
        w(part + 0x54, 5); w(part + 0x58, len(V)); w(part + 0x64, vb); w(vb, 0x100); w(vb + 4, data & 0x7FFFFFFF); w(vb + 8, 0); w(ib + 4, idx)
        return part
    RM = [mesh(0, 10, 7), mesh(1, 7, 5), mesh(2, 8, 6)]
    BIG = mesh(3, 12, 8, rad=6.0, amp=0.05)                              # (node size class 5: F1 / H1)
    M0 = pose(0.0)                                                       # the tube in bind pose (nodes at T0 = 6, 0, 1.5; x 6 .. 11)
    # ---- programs (the build's words) and their sizes ----
    def words(name):
        a = SMS(name); n = r(a) >> 16
        return n, struct.unpack('<%dI' % (4 * n), mem(a + 4, 16 * n))
    PRG = {}
    for name, tag in (('se_vs_lvr', 'LV-R'), ('se_vs_lvs', 'LV-S'), ('se_vs_h2', 'H2'), ('se_vs_h1', 'H1'), ('se_vs_hs', 'HS')):
        n, wd = words(name)
        PRG[tag] = dict(n=n, raw=[struct.pack('<4I', *wd[4 * i:4 * i + 4]) for i in range(n)],
                        code=_compile(disassemble([list(wd[4 * i:4 * i + 4]) for i in range(n)], explain=False)))
    BYN = {v['n']: k for k, v in PRG.items()}
    print('  151d program sizes: %s (slots 136; H2 + H1 + LV-R = %d)' % ({k: v['n'] for k, v in PRG.items()}, PRG['H2']['n'] + PRG['H1']['n'] + PRG['LV-R']['n']))
    if GRP:
        check('151d slot layout: H1 at 16.., H2 at 68.. fit above LV-R (0..15) and below 136, without overlapping',
              PRG['LV-R']['n'] <= 16 and 16 + PRG['H1']['n'] <= 68 and 68 + PRG['H2']['n'] <= 136, {k: v['n'] for k, v in PRG.items()})
    # ---- draws: the program at the start slot, the decoded inputs, the constants ----
    DR = []
    def _dv(uc, ad, sz, ud):
        esp = uc.reg_read(e['UC_X86_REG_ESP'])
        if not (e['TS']['on'] and e['CLO'] <= r(esp) < e['CHI']): return
        G.scan(); vbh = r(0x18F5C8)
        d = dict(kind='v' if ad == 0x184230 else 'i', type=r(esp + 4), vsh=r(DEV + 0x474), start=G.start, prog=G.runs(), stride=r(0x18F5C0),
                 data=r(vbh + 4) if vbh else 0, const={k: struct.unpack('<4f', struct.pack('<4I', *(x or 0 for x in v))) for k, v in G.const.items()})
        if ad == 0x184230: d.update(first=r(esp + 8), count=r(esp + 12))
        else: d.update(idx=struct.unpack('<%dH' % r(esp + 8), mem(r(esp + 12), 2 * r(esp + 8))))
        DR.append(d)
    hooks = [mu.hook_add(e['UC_HOOK_CODE'], _dv, begin=a, end=a) for a in (0x184230, 0x1842D0)]
    def path(v):
        w(SMS('seam_hyb'), v); scall(NM['seam_hyb_path'], 0, 1, 0, 30000, 10000, 33333, 15)
    # ---- the field: ('K', dx, dy, dz) tube instances / ('H', mesh, scale, x, y, z) rigid instances, in Halo's order ----
    def submit(field, flags=None):
        def go():
            for k, it in enumerate(field):
                w(SMS('g_sem_datum'), base + 0x3000 + 0x1A4 * k)
                if it[0] == 'K':
                    _, dx, dy, dz = it
                    mats = r(ctx59)
                    for n in range(14):
                        m = list(M0[n]); m[10] += dx; m[11] += dy; m[12] += dz
                        mu.mem_write(mats + 52 * n, struct.pack('<13f', *m))
                    mu.mem_write(ctx59 + 0xAC, struct.pack('<4f', 8.5 + dx, dy, 1.5 + dz, 2.7))
                    mu.reg_write(e['UC_X86_REG_ESI'], ctx59); scall(0x7E530); scall(SMS('occ_scen_part'), ctx59, part59, sh59)
                else:
                    _, part, sc, x, y, z = it
                    mu.mem_write(rmats, struct.pack('<13f', *[f32(v) for v in (sc, 1, 0, 0, 0, 1, 0, 0, 0, 1, x, y, z)]))
                    mu.mem_write(rctx + 0xAC, struct.pack('<4f', x, y, z, (6.6 if part == BIG else 1.15) * sc))
                    scall(SMS('occ_scen_part'), rctx, part, sh59)
            if flags:                                                    # (the budget's per-record decisions: SEM_FL_SIL on the listed records)
                fb = r(SMS('sem_frame'))
                for i in flags: w(fb + 12 + 48 * i + 28, r(fb + 12 + 48 * i + 28) | 8)
        return go
    def frame(field, flags=None, src=6):
        del DR[:]
        g = e['se_frame'](extra=submit(field, flags), **({'src': src} if TEL else {}))
        e['gpu_done'](); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
        ev, cur = [], None                                               # the push stream's program loads / selects, in order
        pk, _, err = e['walk'](g['p0'], g['p1'])
        for _, m, ni, data in pk:
            for k, v in enumerate(data):
                mm = m if ni else m + 4 * k
                if mm == 0x1E9C: cur = ['L', v, 0]; ev.append(cur)
                elif 0x0B00 <= mm < 0x0B80 and cur is not None: cur[2] += 1
                elif mm == 0x1EA0: ev.append(['S', v]); cur = None
        loads = [BYN.get(x[2] // 4, 'other%d' % (x[2] // 4)) for x in ev if x[0] == 'L']
        return dict(g=g, draws=list(DR), ev=ev, loads=loads, err=err)
    # ---- a draw's effect: its vertex outputs (interpreted), and its pixel box ----
    hv = lambda: struct.unpack('<3I', mem(SMS('semh_vs'), 12))
    def np3(u):
        s = lambda sh, b: (((u >> sh) & ((1 << b) - 1)) ^ (1 << (b - 1))) - (1 << (b - 1))
        return (s(0, 11) / 1023.0, s(11, 11) / 1023.0, s(22, 10) / 511.0, 1.0)
    nsh = lambda u: ((u & 0xFFFF) ^ 0x8000) - 0x8000
    def inputs(tag, raw):
        if tag == 'H2':
            q = struct.unpack_from('<3f', raw); n1, n2 = struct.unpack_from('<2I', raw, 12); d = struct.unpack_from('<2h', raw, 20)
            return {0: q + (1.0,), 1: np3(n1), 2: np3(n2), 3: (d[0] / 32767.0, d[1] / 32767.0, 0.0, 1.0)}
        if tag == 'H1':
            a = struct.unpack_from('<4f', raw); b = struct.unpack_from('<3f', raw, 16); n1, n2 = struct.unpack_from('<2I', raw, 28)
            return {0: a, 1: b + (1.0,), 2: np3(n1), 3: np3(n2)}
        wv = struct.unpack('<8I', raw)
        return {0: struct.unpack('<3f', raw[:12]) + (1.0,), 1: np3(wv[3]), 2: np3(wv[4]),
                3: (nsh(wv[5]) / 32767.0, nsh(wv[5] >> 16) / 32767.0, nsh(wv[6]) / 32767.0, nsh(wv[6] >> 16) / 32767.0),
                4: tuple(((wv[7] >> (8 * j)) & 255) / 255.0 for j in range(4))}
    memo = {}
    def effect(d):
        """(program, every vertex's outputs rounded) and the pixel box {x0, y0, x1, y1} of its kept lines (None = everywhere)"""
        h = hv(); tag = {h[0]: 'H2', h[1]: 'H1', h[2]: 'HS'}.get(d['vsh'])
        if d['kind'] != 'v' or tag is None: return ('other', d['vsh'], d.get('idx'), d['data']), None, tag
        st = d['stride']; raw = mem((d['data'] | 0x80000000) + st * d['first'], st * d['count'])
        outs, box = [], [1e30, 1e30, -1e30, -1e30]
        for v in range(0, d['count'], 2):
            ends = []
            for k in (0, 1):
                rw = raw[st * (v + k):st * (v + k + 1)]
                O = _run(PRG[tag]['code'], d['const'], inputs(tag, rw))
                ends.append(tuple(round(x, 4) for nm in sorted(O) for x in O[nm]))
                ends.append(O['oPos'])
            p0, p1 = ends[1], ends[3]
            outs.append((ends[0], ends[2]))
            if p0[3] <= 0 and p1[3] <= 0: continue                       # (behind the eye: clipped away - the program's discard)
            if p0[3] <= 1e-6 or p1[3] <= 1e-6: box = None; continue
            if box is None: continue
            for p in (p0, p1):
                x, y = 640.0 + 640.0 * p[0] / p[3], 360.0 - 360.0 * p[1] / p[3]
                box = [min(box[0], x), min(box[1], y), max(box[2], x), max(box[3], y)]
        return (tag, d['data'], d['first'], d['count'], tuple(outs)), box, tag
    def sphbox(c, rad):
        """the pixel box of a world sphere (float64, the window rows ROWS[0]: exact bound by sampling the silhouette cone densely + 2 px)"""
        R = e['ROWS'][0]; xs, ys = [], []
        for i in range(24):
            for j in range(12):
                th, ph = math.pi * (j + 0.5) / 12, 2 * math.pi * i / 24
                p = [c[0] + rad * math.sin(th) * math.cos(ph), c[1] + rad * math.sin(th) * math.sin(ph), c[2] + rad * math.cos(th)]
                q = [sum(R[k][t] * p[t] for t in range(3)) + R[k][3] for k in range(4)]
                if q[3] <= 1e-6: return None
                xs.append(640.0 + 640.0 * q[0] / q[3]); ys.append(360.0 - 360.0 * q[1] / q[3])
        return [min(xs) - 2, min(ys) - 2, max(xs) + 2, max(ys) + 2]
    def cpu_boxes(field, draws, E):
        """S-CPU (LV-S) draws have no interpreted box: each run of them belongs to the next tube instance of the field (Halo's order)"""
        ks = [it for it in field if it[0] == 'K']; run, prev = -1, False
        out = list(E)
        for i, d in enumerate(draws):
            cpu = d['kind'] == 'i' and E[i][2] is None
            if cpu and not prev: run += 1
            prev = cpu
            if cpu and 0 <= run < len(ks):
                _, dx, dy, dz = ks[run]; out[i] = (E[i][0], sphbox((8.5 + dx, dy, 1.5 + dz), 2.6), E[i][2])
        return out
    def disjoint(a, b, m=4.0):
        if a is None or b is None: return False
        if a[0] > a[2] or b[0] > b[2]: return True                       # (no kept line)
        return a[2] + m < b[0] - m or b[2] + m < a[0] - m or a[3] + m < b[1] - m or b[3] + m < a[1] - m
    def ins(lo_hi=()):
        """instructions executed in the next frame (all, or inside [lo, hi))"""
        c = e['vt_count'](*lo_hi); e['VT32'].update(on=True, base=e['VT32']['t'], n=0)
        return c
    def ins_end(c):
        n = e['VT32']['n']; e['vt_uncount'](c); e['VT32']['on'] = False; return n
    def symrange(*names):
        out = []
        for nm in names:
            a = NM[nm]; out.append((a, min(x for x in NM.values() if x > a)))
        return out
    def cpu(field, label):
        """instructions of one frame (seam_post + recording, D3D's program copies included) grouped vs in order, and sem_psched's own"""
        res = {1: [], 0: []}
        for _ in range(3):                                               # (alternating, the minimum: a frame with housekeeping in it is not the order's cost)
            for off in (1, 0):
                w(SMS('seam_pgoff'), off)
                for _ in range(2): frame(field)
                c = ins(); frame(field); res[off].append(ins_end(c))
        res = {k: min(v) for k, v in res.items()}
        own, part = 0, []
        for lo, hi in symrange('sem_psched'):
            for _ in range(2): frame(field)
            c = ins((lo, hi)); frame(field); n_ = ins_end(c); own += n_; part.append(n_)
        w(SMS('seam_pgoff'), 0)
        print('  151d %-12s CPU (instructions per frame, seam_post + recording): in order %d, grouped %d (%+d), of which sem_psched %d %s (%d records)'
              % (label, res[1], res[0], res[0] - res[1], own, part, r(r(SMS('sem_frame')))))
        return res, own
    def ab(field, label, flags=None, src=6, pre=None):
        """the same frame state drawn grouped (seam_pgoff 0) and in order (1): (on, off, their effects)"""
        out = {}
        for off in ((1, 0) if GRP else (0,)):
            if GRP: w(SMS('seam_pgoff'), off)
            if pre: pre()
            for _ in range(3): frame(field, flags, src)                  # (conversions, LOD hysteresis, path settle)
            out[off] = frame(field, flags, src)
        if GRP: w(SMS('seam_pgoff'), 0)
        return out
    def report(label, out):
        res = {}
        for off, f_ in out.items():
            cnt = {}
            for t in f_['loads']: cnt[t] = cnt.get(t, 0) + 1
            nsel = sum(1 for x in f_['ev'] if x[0] == 'S')
            pw = sum(x[2] for x in f_['ev'] if x[0] == 'L')
            res[off] = dict(loads=cnt, sel=nsel, words=pw, draws=len(f_['draws']))
            if os.environ.get('EMU_151D_SEQ'):
                h = hv(); print('    seq', ''.join({h[0]: '2', h[1]: '1', h[2]: 'K'}.get(d['vsh'], 'c') for d in f_['draws']), [x[0] + (str(x[1]) if x[0] == 'S' else '%d@%d' % (x[2] // 4, x[1])) for x in f_['ev']])
            print('  151d %-12s %s: draws %3d, loads %s (%d program words, %d B), selects %d%s'
                  % (label, 'in order ' if off else 'grouped  ', len(f_['draws']), cnt, pw, 4 * pw, nsel, ' ERR %s' % f_['err'] if f_['err'] else ''))
        return res
    def compare(label, out, expect_swaps=None, field=None):
        on, off = out[0], out[1]
        E0 = [effect(d) for d in on['draws']]; E1 = [effect(d) for d in off['draws']]
        if field: E0 = cpu_boxes(field, on['draws'], E0)
        s0 = sorted(repr(x[0]) for x in E0); s1 = sorted(repr(x[0]) for x in E1)
        slot_ok = all(d['prog'] == PRG[t]['raw'] for d, (_, _, t) in zip(on['draws'] + off['draws'], E0 + E1) if t in ('H2', 'H1', 'HS'))
        pos1 = {}
        for i, x in enumerate(E1): pos1.setdefault(repr(x[0]), []).append(i)
        seen, perm = {}, []
        for x in E0:
            k = repr(x[0]); j = seen.get(k, 0); seen[k] = j + 1
            perm.append(pos1[k][j] if k in pos1 and j < len(pos1[k]) else None)
        bad, swaps = [], 0
        if None not in perm:
            for a in range(len(perm)):
                for b in range(a + 1, len(perm)):
                    if perm[a] > perm[b]:
                        swaps += 1
                        if not disjoint(E0[a][1], E0[b][1]): bad.append((a, b, E0[a][2], E0[b][2], E0[a][1], E0[b][1]))
        nh = sum(1 for x in E0 if x[2] in ('H2', 'H1', 'HS'))
        check('151d %s: grouped and in-order frames draw the same %d draws (%d S-HYB: same program, VB range and interpreted vertex outputs - the '
              'grouping changes only the order); the program at every S-HYB draw\'s start slot is its microcode' % (label, len(E0), nh),
              s0 == s1 and slot_ok and len(E0) > 0, (len(s0), len(s1), slot_ok))
        check('151d %s: every pair of draws that changed order has disjoint pixel boxes (clip outputs + 4 px each): the blended lines '
              'that read the colour target cannot see each other -> the same framebuffer (%d pairs swapped)' % (label, swaps),
              not bad and (expect_swaps is None or (swaps > 0) == expect_swaps), (bad[:3], swaps))
        return swaps
    try:
        path(2)
        # (a) disjoint field: 8 objects, skinned and rigid alternating in Halo's order, apart on screen (d ~ 25: ~100 px each)
        FA = []
        for k, (y, z) in enumerate([(y, z) for z in (-1.5, 4.5) for y in (-12.0, -4.0, 4.0, 12.0)]):
            FA.append(('K', 17.0, y, z - 1.5) if k % 2 == 0 else ('H', RM[k % 3], 1.0, 25.0, y, z))
        FA.insert(4, ('H', BIG, 0.3, 60.0, 0.0, 25.0))                    # (one large rigid part far up, between the others: F1 nodes, H1)
        oa = ab(FA, 'disjoint'); ra = report('disjoint', oa)
        # (b) overlapping objects: a rigid part inside each tube instance (both orders), and one pair in front of the other
        FB = []
        for k, y in enumerate((-8.0, 0.0, 8.0)):
            t = ('K', 17.0, y, 0.0); h = ('H', RM[k], 0.8, 25.5, y, 1.5)
            FB += [t, h] if k != 1 else [h, t]
        FB += [('H', RM[0], 1.0, 20.0, -4.0, 1.0), ('K', 17.0, -4.0, 0.0)]
        ob = ab(FB, 'overlap'); rb = report('overlap', ob)
        # (c) 151c LOD: the same objects far (L1 / L2 / L3) and near (L0), interleaved
        FC = [('K', 2.0, -2.0, 0.0), ('H', RM[0], 1.0, 9.0, 3.0, 1.5), ('K', 60.0, 10.0, 0.0), ('H', RM[1], 0.5, 120.0, -20.0, 1.5),
              ('K', 110.0, -30.0, 0.0), ('H', RM[2], 0.6, 300.0, 40.0, 1.5), ('K', 30.0, 8.0, 3.0), ('H', RM[0], 0.4, 400.0, -60.0, 1.5)]
        oc = ab(FC, 'lod'); rc = report('lod', oc)
        if not GRP:
            if HAS:                                                      # (release / playtest: grouped, no A / B poke)
                check('151d disjoint (no A / B poke in this flavour): every S-HYB program loads at most once per frame (%s); the overlap / lod '
                      'scenes keep the order of their overlapping objects' % ra[0]['loads'], all(ra[0]['loads'].get(t, 0) <= 1 for t in ('H2', 'H1', 'HS')))
                compare1 = [effect(d) for d in oa[0]['draws']]
                check('151d disjoint (no A / B poke): the program at every S-HYB draw\'s start slot is its microcode',
                      all(d['prog'] == PRG[t]['raw'] for d, (_, _, t) in zip(oa[0]['draws'], compare1) if t in ('H2', 'H1', 'HS')) and compare1)
            else: print('  151d (main before 151d: the measurement only)')
            return
        sh = lambda res, k: sum(res[k]['loads'].get(t, 0) for t in ('H2', 'H1', 'HS'))
        check('151d disjoint: grouped, every S-HYB program loads at most once per frame (%s), in order it loads more (%s)'
              % (ra[0]['loads'], ra[1]['loads']), all(ra[0]['loads'].get(t, 0) <= 1 for t in ('H2', 'H1', 'HS')) and sh(ra, 1) > sh(ra, 0))
        check('151d lod: grouped loads <= in order (near objects overlap: those keep their order) (%s vs %s)' % (rc[0]['loads'], rc[1]['loads']), sh(rc, 0) <= sh(rc, 1))
        check('151d disjoint: H1 and H2 both drawn and switched select-only (both loaded once, more selects than loads)',
              ra[0]['loads'].get('H1') == 1 and ra[0]['loads'].get('H2') == 1 and ra[0]['sel'] > sum(ra[0]['loads'].values()), ra[0])
        compare('disjoint', oa, expect_swaps=True)
        if 'vt_count' in e: cpu(FA, 'disjoint'); cpu(FB, 'overlap')
        compare('overlap', ob)
        check('151d overlap: loads grouped <= in order (the overlapping pairs keep their order; the others still group)',
              sum(rb[0]['loads'].get(t, 0) for t in ('H2', 'H1', 'HS')) <= sum(rb[1]['loads'].get(t, 0) for t in ('H2', 'H1', 'HS')), rb)
        compare('lod', oc)
        lv = sorted(set(x[0] for x in (effect(d) for d in oc[0]['draws'])), key=repr)
        # (d) the GEAA budget's per-record decisions (here: the interior shed SEM_FL_SIL on every third record) draw the same set
        od = ab(FA, 'shed', flags=list(range(0, len(FA), 3))); report('shed', od); compare('shed', od)
        check('151d shed: the flagged records really drew less (silhouette-only ranges) than without the flags',
              len(od[0]['draws']) < len(oa[0]['draws']), (len(od[0]['draws']), len(oa[0]['draws'])))
        # (e) the telem time budget (seam_mbud, rank order + a CPU cut): grouping is off there - the same draws in the same order
        if 'OCC_seam_mbud' in S:
            w(SMS('seam_mbud'), 999999); oe = ab(FA, 'mbud'); w(SMS('seam_mbud'), 0)
            ke = [repr(effect(d)[0]) for d in oe[0]['draws']]; ke1 = [repr(effect(d)[0]) for d in oe[1]['draws']]
            check('151d time budget (seam_mbud, telem): no grouping under it - the same draws in the same order', ke == ke1 and ke, (len(ke), len(ke1)))
        # (f) mixed paths: skinned on S-CPU (seam_hyk 1: LV-S), rigid on S-HYB; then the line cap cutting Halo's order mid-way
        if 'OCC_seam_hyk' in S:
            w(SMS('seam_hyk'), 1)
            of = ab(FA, 'mixed'); rf = report('mixed', of); compare('mixed', of, field=FA)
            nl = sum(len(d['idx']) // 2 for d in of[1]['draws'] if d['kind'] == 'i')
            cap0 = r(SMS('seam_cap')); w(SMS('seam_cap'), max(8, nl // 3))
            og = ab(FA, 'cap'); report('cap', og); compare('cap', og, field=FA)
            ng = sum(len(d['idx']) // 2 for d in og[1]['draws'] if d['kind'] == 'i')
            check('151d cap: the line cap cut the S-CPU lines (%d of %d) - the same set drawn grouped and in order' % (ng, nl), 0 < ng < nl, (ng, nl))
            w(SMS('seam_cap'), cap0); w(SMS('seam_hyk'), 0)
    finally:
        for h in hooks: mu.hook_del(h)
        if GRP: w(SMS('seam_pgoff'), 0)
        path(1); scall(NM['sem_reset'])
