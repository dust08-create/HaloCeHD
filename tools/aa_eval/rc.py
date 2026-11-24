"""aa_eval/rc.py - NV2A register-combiner encoder + vectorised simulator for the AA competition harness.

The SAME 60-word D3DPIXELSHADERDEF the console runs (the baseline TFAA implementation `struct tfps`, 0xF0 bytes) is the unit of truth:
  encode(spec)  symbolic combiner spec (docs/modules/tooling.md) -> 60 words (paste into an aa1t0-style stand-in);
  evaluate(words, tex) per-pixel evaluation of those words on N pixels at once (numpy), same semantics as the
  reference implementation tests/emu_gpu.py `ps_eval` (input mappings, dot / mul, output shift / bias, [-1, 1] clamp,
  final combiner A*B + (1-A)*C + D), extended with what emu_gpu does not model: MUX (r0.a MSB / LSB), AB / CD
  BLUE_TO_ALPHA, the final combiner's EF_PROD / V1R0_SUM registers and COMPLEMENT flags, SAME_C0 / SAME_C1.
Word layout (index): ain 0-7, fabcd 8, fefg 9, c0 10-17, c1 18-25, aout 26-33, rin 34-41, cmp 42, fc0 43, fc1 44,
rout 45-52, cnt 53, tmodes 54, dmap 55, itex 56, c0m 57, c1m 58, fcc 59.
Not modelled (screen.py refuses them): texture modes other than PROJECT2D / NONE (dependent reads, BUMPENVMAP, DOT_*),
fog (0), vertex colours v0 / v1 (0: the quads carry no diffuse), the 9-bit internal precision (option quant=True
rounds every register write to 1/256 steps; default off, as emu_gpu)."""
import numpy as np

REG = {'zero': 0x0, 'c0': 0x1, 'c1': 0x2, 'fog': 0x3, 'v0': 0x4, 'v1': 0x5, 't0': 0x8, 't1': 0x9, 't2': 0xA, 't3': 0xB,
       'r0': 0xC, 'r1': 0xD, 'v1r0': 0xE, 'ef': 0xF}
DST = {'discard': 0x0, 'v0': 0x4, 'v1': 0x5, 't0': 0x8, 't1': 0x9, 't2': 0xA, 't3': 0xB, 'r0': 0xC, 'r1': 0xD}
MAP = {'unsigned': 0x00, 'inv': 0x20, 'expn': 0x40, 'expneg': 0x60, 'hbn': 0x80, 'hbneg': 0xA0, 'signed': 0xC0, 'signedneg': 0xE0}
SCALE = {'none': 0x00, 'bias': 0x08, 'x2': 0x10, 'x2bias': 0x18, 'x4': 0x20, 'half': 0x30}
ALIAS = {'one': 'zero|inv', 'half': 'zero|hbneg', '-half': 'zero|hbn', '-one': 'zero|expn'}
F_DOTAB, F_DOTCD, F_MUX, F_AB_B2A, F_CD_B2A = 0x02, 0x01, 0x04, 0x80, 0x40
CNT_MUX_MSB, CNT_UNIQUE_C0, CNT_UNIQUE_C1 = 0x100, 0x1000, 0x10000
FC_CLAMP, FC_COMP_V1, FC_COMP_R0 = 0x80, 0x40, 0x20
TM_PROJECT2D = 1
NW = 60
I_AIN, I_FABCD, I_FEFG, I_C0, I_C1, I_AOUT, I_RIN, I_CMP, I_FC0, I_FC1, I_ROUT, I_CNT, I_TM = 0, 8, 9, 10, 18, 26, 34, 42, 43, 44, 45, 53, 54


class SpecError(ValueError): pass


def _u32(v):
    return int(v, 0) if isinstance(v, str) else int(v)


def enc_input(s, alpha=False):
    """'t0|hbn', 'r1.a|expn', 'one', 'c0.b' -> the 8-bit input byte. rgb portion: '.a' = alpha replicated; alpha
    portion: default alpha, '.b' = blue"""
    s = ALIAS.get(s.strip(), s.strip())
    reg, _, mp = s.partition('|'); reg, _, ch = reg.partition('.')
    if reg not in REG: raise SpecError('input %r: register %r (have %s)' % (s, reg, ' '.join(REG)))
    if mp and mp not in MAP: raise SpecError('input %r: mapping %r (have %s)' % (s, mp, ' '.join(MAP)))
    if alpha: chb = 0x00 if ch == 'b' else 0x10
    else:
        if ch not in ('', 'rgb', 'a'): raise SpecError('rgb input %r: channel .%s (rgb or a)' % (s, ch))
        chb = 0x10 if ch == 'a' else 0x00
    if alpha and ch not in ('', 'a', 'b'): raise SpecError('alpha input %r: channel .%s (a or b)' % (s, ch))
    return REG[reg] | chb | MAP[mp or 'unsigned']


def enc_portion(p, alpha):
    if not p: return 0, 0
    ins = 0
    for k, sh in (('a', 24), ('b', 16), ('c', 8), ('d', 0)):
        ins |= enc_input(p.get(k, 'zero'), alpha) << sh
    fl = SCALE[p.get('scale', 'none')]
    if p.get('ab_op', 'mul') == 'dot':
        if alpha: raise SpecError('alpha portion cannot dot')
        fl |= F_DOTAB
    if p.get('cd_op', 'mul') == 'dot':
        if alpha: raise SpecError('alpha portion cannot dot')
        fl |= F_DOTCD
    if p.get('mux'): fl |= F_MUX
    if p.get('ab_blue_to_alpha'): fl |= F_AB_B2A
    if p.get('cd_blue_to_alpha'): fl |= F_CD_B2A
    for k in ('ab', 'cd', 'sum'):
        if p.get(k, 'discard') not in DST: raise SpecError('output %s=%r (have %s)' % (k, p.get(k), ' '.join(DST)))
    out = fl << 12 | DST[p.get('sum', 'discard')] << 8 | DST[p.get('ab', 'discard')] << 4 | DST[p.get('cd', 'discard')]
    return ins, out


def encode(spec):
    """symbolic pixel-shader spec -> 60 words. spec = {'combiners': [{'rgb': {...}, 'alpha': {...}, 'c0': hex, 'c1': hex}
    x <= 8], 'final': {'a','b','c','d','e','f','g', 'clamp_sum', 'complement_v1', 'complement_r0', 'c0', 'c1'},
    'mux_msb': bool, 'texmodes': ['project2d' | 'none'] x 4}. 'words' instead: the 60 words given raw."""
    if 'words' in spec:
        w = [_u32(x) for x in spec['words']]
        if len(w) != NW: raise SpecError('words: %d, want 60' % len(w))
        return w
    w = [0] * NW; cs = spec.get('combiners', [])
    if not 1 <= len(cs) <= 8: raise SpecError('combiners: 1..8 stages, got %d' % len(cs))
    for k, c in enumerate(cs):
        w[I_RIN + k], w[I_ROUT + k] = enc_portion(c.get('rgb'), False)
        w[I_AIN + k], w[I_AOUT + k] = enc_portion(c.get('alpha'), True)
        w[I_C0 + k] = _u32(c.get('c0', 0)); w[I_C1 + k] = _u32(c.get('c1', 0))
    f = spec.get('final') or {}
    fab = 0
    for k, sh in (('a', 24), ('b', 16), ('c', 8), ('d', 0)):
        b = enc_input(f.get(k, 'zero'))
        if b & 0xC0: raise SpecError('final %s=%r: the final combiner takes only unsigned / inv mappings' % (k, f.get(k)))
        fab |= b << sh
    efg = 0
    for k, sh in (('e', 24), ('f', 16)):
        b = enc_input(f.get(k, 'zero'))
        if b & 0xC0: raise SpecError('final %s: unsigned / inv only' % k)
        efg |= b << sh
    g = enc_input(f.get('g', 'zero'), alpha=True)
    if g & 0xC0: raise SpecError('final g: unsigned / inv only')
    efg |= g << 8
    efg |= (FC_CLAMP if f.get('clamp_sum', True) else 0) | (FC_COMP_V1 if f.get('complement_v1') else 0) | (FC_COMP_R0 if f.get('complement_r0') else 0)
    w[I_FABCD], w[I_FEFG] = fab, efg
    w[I_FC0], w[I_FC1] = _u32(f.get('c0', 0)), _u32(f.get('c1', 0))
    w[I_CNT] = len(cs) | CNT_UNIQUE_C0 | CNT_UNIQUE_C1 | (CNT_MUX_MSB if spec.get('mux_msb', True) else 0)
    tm = spec.get('texmodes', ['project2d'] * spec.get('nstages', 4))
    tmw = 0
    for s, m in enumerate(tm):
        if m not in ('project2d', 'none'): raise SpecError('texmode %r: the screening simulator models project2d / none only' % m)
        tmw |= (TM_PROJECT2D if m == 'project2d' else 0) << (5 * s)
    w[I_TM] = tmw
    return w


def as_c(words, name='ps'):
    """the 60 words as a C initializer for a stand-in (`static u32 name[60]`; cast to struct tfps)"""
    rows = ['    ' + ', '.join('0x%08Xu' % x for x in words[i:i + 6]) + ',' for i in range(0, NW, 6)]
    return 'static u32 %s[60] = {   /* D3DPIXELSHADERDEF, generated by tools/aa_eval/rc.py */\n%s\n};' % (name, '\n'.join(rows))


# ------------------------------------------------------------------------------------------------ evaluation
def _col(c):
    return np.array([((c >> 16) & 255) / 255.0, ((c >> 8) & 255) / 255.0, (c & 255) / 255.0, ((c >> 24) & 255) / 255.0], np.float32)


def _map(x, mp):
    p = np.maximum(x, 0.0)
    if mp == 0x00: return p
    if mp == 0x20: return 1.0 - np.minimum(p, 1.0)
    if mp == 0x40: return 2 * p - 1
    if mp == 0x60: return 1 - 2 * p
    if mp == 0x80: return p - 0.5
    if mp == 0xA0: return 0.5 - p
    if mp == 0xC0: return x
    return -x


def _scale(x, om):
    return {0x00: x, 0x08: x - 0.5, 0x10: 2 * x, 0x18: 2 * x - 1, 0x20: 4 * x, 0x30: x / 2}.get(om, x)


def evaluate(w, tex, quant=False):
    """w = 60 words, tex = list of 4 arrays (N, 4) rgba in [0, 1] (unused stages: zeros).
    Returns (rgb (N, 3), alpha (N,)) of the final combiner, clamped to [0, 1]."""
    n = tex[0].shape[0]; z = np.zeros((n, 4), np.float32)
    R = {0: z, 3: z, 4: z, 5: z, 8: tex[0].astype(np.float32), 9: tex[1].astype(np.float32), 10: tex[2].astype(np.float32),
         11: tex[3].astype(np.float32), 12: np.concatenate([np.zeros((n, 3), np.float32), tex[0][:, 3:4]], 1), 13: z}
    cnt = w[I_CNT]; nst = cnt & 0xFF
    if nst > 8: raise SpecError('combiner count %d > 8' % nst)
    q = (lambda x: np.round(x * 256.0) / 256.0) if quant else (lambda x: x)
    for k in range(nst):
        c0 = _col(w[I_C0 + (k if cnt & CNT_UNIQUE_C0 else 0)]); c1 = _col(w[I_C1 + (k if cnt & CNT_UNIQUE_C1 else 0)])
        regs = dict(R); regs[1] = np.broadcast_to(c0, (n, 4)); regs[2] = np.broadcast_to(c1, (n, 4))
        r0a = regs[12][:, 3]
        sel = (r0a >= 0.5) if cnt & CNT_MUX_MSB else ((np.round(np.clip(r0a, 0, 1) * 255).astype(np.int32) & 1) == 1)
        writes = {}
        for alpha in (False, True):
            iw, ow = (w[I_AIN + k], w[I_AOUT + k]) if alpha else (w[I_RIN + k], w[I_ROUT + k])
            if not ow & 0xFFF: continue
            ins = []
            for sh in (24, 16, 8, 0):
                b = (iw >> sh) & 0xFF; v = regs[b & 0xF]; ch = b & 0x10
                if alpha: ins.append(_map((v[:, 3] if ch else v[:, 2])[:, None], b & 0xE0))
                else: ins.append(_map(np.repeat(v[:, 3:4], 3, 1) if ch else v[:, :3], b & 0xE0))
            fl = ow >> 12; A, B, Cc, D = ins
            ab = np.repeat((A * B).sum(1, keepdims=True), 3, 1) if (fl & F_DOTAB) and not alpha else A * B
            cd = np.repeat((Cc * D).sum(1, keepdims=True), 3, 1) if (fl & F_DOTCD) and not alpha else Cc * D
            sm = np.where(sel[:, None], cd, ab) if fl & F_MUX else ab + cd
            om = fl & 0x38
            for dst, val in (((ow >> 4) & 0xF, ab), (ow & 0xF, cd), ((ow >> 8) & 0xF, sm)):
                if dst: writes.setdefault(dst, {})[alpha] = q(np.clip(_scale(val, om), -1.0, 1.0))
            if not alpha:
                for flag, dst, val in ((F_AB_B2A, (ow >> 4) & 0xF, ab), (F_CD_B2A, ow & 0xF, cd)):
                    if fl & flag and dst: writes.setdefault(dst, {})['b2a'] = q(np.clip(_scale(val, om), -1.0, 1.0))[:, 2:3]
        for dst, pv in writes.items():
            o = R.get(dst, z).copy()
            if False in pv: o[:, :3] = pv[False]
            if True in pv: o[:, 3:4] = pv[True]
            if 'b2a' in pv: o[:, 3:4] = pv['b2a']
            R[dst] = o
    fr = dict(R); fr[1] = np.broadcast_to(_col(w[I_FC0]), (n, 4)); fr[2] = np.broadcast_to(_col(w[I_FC1]), (n, 4))
    efg = w[I_FEFG]
    v1 = 1 - np.clip(fr[5], 0, 1) if efg & FC_COMP_V1 else fr[5]
    r0 = 1 - np.clip(fr[12], 0, 1) if efg & FC_COMP_R0 else fr[12]
    s = v1 + r0
    fr[14] = np.clip(s, 0, 1) if efg & FC_CLAMP else s

    def fin(b, alpha=False):
        v = fr[b & 0xF]; ch = b & 0x10
        if alpha: return _map(v[:, 3] if ch else v[:, 2], b & 0xE0)
        return _map(np.repeat(v[:, 3:4], 3, 1) if ch else v[:, :3], b & 0xE0)
    E_, F_ = fin((efg >> 24) & 0xFF), fin((efg >> 16) & 0xFF)
    fr[15] = np.concatenate([E_ * F_, np.zeros((n, 1), np.float32)], 1)
    fab = w[I_FABCD]
    A, B, Cc, D = (fin((fab >> sh) & 0xFF) for sh in (24, 16, 8, 0))
    rgb = np.clip(A * B + (1 - A) * Cc + D, 0.0, 1.0)
    return rgb, np.clip(fin((efg >> 8) & 0xFF, True), 0.0, 1.0)


# ------------------------------------------------------------------------------------------------ TFAA 1X
# the baseline TFAA implementation tf_ps1 in the symbolic form (tests check encode() of it == the macro-built words below)
TFAA1X_PS = {
    'combiners': [
        {'rgb': {'a': 't0|hbn', 'b': 'one', 'c': 't1|inv', 'd': 'one', 'sum': 'r0'}},                        # gy = .5 + t0 - t1
        {'rgb': {'a': 't2|hbn', 'b': 'one', 'c': 't3|inv', 'd': 'one', 'sum': 'r1'}},                        # gx
        {'rgb': {'a': 'r0', 'b': 'c0', 'c': 'r1', 'd': 'c0', 'ab': 'r0', 'cd': 'r1', 'ab_op': 'dot', 'cd_op': 'dot'},
         'c0': '0x004D961C'},                                                                               # luma dots
        {'rgb': {'a': 't0', 'b': 'half', 'c': 't1', 'd': 'half', 'sum': 't0'},
         'alpha': {'a': 'r1.b|expn', 'b': 'r1.b|expn', 'c': 'r0.b|expn', 'd': 'r0.b|expn', 'sum': 'r0', 'scale': 'x4'}},
        {'rgb': {'a': 't2', 'b': 'half', 'c': 't3', 'd': 'half', 'sum': 't2'}}],
    'final': {'a': 'c0', 'b': 't0', 'c': 't2', 'd': 'zero', 'g': 'r0.a', 'c0': '0x80808080'},
    'mux_msb': False}


def tfaa1x_words_from_macros():
    """tf_ps1 rebuilt with tfaa.c's own macro values (independent of encode())"""
    T0, T1, T2, T3, R0, R1, C0, ZERO = 0x8, 0x9, 0xA, 0xB, 0xC, 0xD, 0x1, 0x0
    INV, EXPN, HBN = 0x20, 0x40, 0x80; ONE, HALF = ZERO | INV, ZERO | 0xA0
    IN = lambda a, b, c, d: a << 24 | b << 16 | c << 8 | d
    OUT = lambda ab, cd, s, f: f << 12 | s << 8 | ab << 4 | cd
    w = [0] * NW
    w[I_RIN:I_RIN + 5] = [IN(T0 | HBN, ONE, T1 | INV, ONE), IN(T2 | HBN, ONE, T3 | INV, ONE), IN(R0, C0, R1, C0), IN(T0, HALF, T1, HALF), IN(T2, HALF, T3, HALF)]
    w[I_ROUT:I_ROUT + 5] = [OUT(0, 0, R0, 0), OUT(0, 0, R1, 0), OUT(R0, R1, 0, 0x02 | 0x01), OUT(0, 0, T0, 0), OUT(0, 0, T2, 0)]
    w[I_AIN + 3] = IN(R1 | EXPN, R1 | EXPN, R0 | EXPN, R0 | EXPN); w[I_AOUT + 3] = OUT(0, 0, R0, 0x20)
    w[I_C0 + 2] = 0x004D961C
    w[I_FABCD] = IN(C0, T0, T2, ZERO); w[I_FEFG] = 0x00001C80; w[I_FC0] = 0x80808080
    w[I_CNT] = 5 | 0x11000; w[I_TM] = 0x8421
    return w
