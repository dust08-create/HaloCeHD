#!/usr/bin/env python3
"""hl315_lib.py - #315 hot-loop profile: everything the host does with the firmware's data (src/dev/hl315.c, src/dev/prof.c), no console.

  region table      names / ids from src/helpers.h (HL_* enum) and src/occ.c (CV_* categories), file:line of each scope from the sources
  block layout      rows / per-pair sums / frames per pair / event self test, as hl315.c lays them out (the constants are read from the C source)
  analysis          per region: calls, ms per frame (mean, p50, p99), the gated leaves scaled and taken out of their parents, CPI, events per 1k instructions
                    from the rotating event pairs, a verdict (memory / math / branch / other)
  attribution       the fine cave histogram (prof_chist) -> function and file:line through the build's nm and the -g1 line table (tools/measure/hl315_lines.py)
Pure python (the job runs on the PC)."""
import bisect, collections, os, re, struct

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CAVE = 0x3B5000


def _strip(c): return re.sub(r'/\*.*?\*/', '', c, flags=re.S)


def _enum(text, first, end_name):
    """{name: value} of the C enum that starts with `first` and ends with end_name (inclusive); values continue, '= N' sets one"""
    m = re.search(r'enum \{\s*(' + first + r'\b.*?)\b' + end_name + r'\b', text, re.S)
    if not m: raise ValueError('enum %s not found' % end_name)
    body = _strip(m.group(1) + end_name).replace('\n', ' ')
    out, v = {}, 0
    for tok in body.split(','):
        tok = tok.strip()
        if not tok: continue
        if '=' in tok:
            n, e = [x.strip() for x in tok.split('=')]; v = int(e, 0)
        else: n = tok
        out[n] = v; v += 1
    return out


def read(path): return open(os.path.join(ROOT, path)).read()


def hl_enum(): return _enum(read('src/helpers.h'), 'HL_CV0', 'HL_N')


def cv_enum():
    d = _enum(read('src/occ.c'), 'CV_OUT', 'CV_NCAT')
    return {k: v for k, v in d.items() if k.startswith('CV_')}


def c_const(text, name):
    """the numeric value of `#define NAME (expr)` evaluated with HL_N / HLG_N known"""
    m = re.search(r'#define %s\s+(.+)' % name, text)
    if not m: raise ValueError(name)
    e = re.sub(r'/\*.*?\*/', '', m.group(1)).strip()
    e = re.sub(r'(0x[0-9a-fA-F]+|\d+)[uU]\b', r'\1', e)
    env = {'HL_N': HL['HL_N'], 'HLG_N': len(HLG_NAMES)}
    for n in ('HL_DEP', 'HL_NP', 'HL_CAP', 'HL_SW', 'HL_ROW', 'HL_SUM0', 'HL_PF0', 'HL_ST0'):
        if n in CONST: env[n] = CONST[n]
    return eval(e, {'__builtins__': {}}, env)


HL = hl_enum()
HLG_NAMES = [k for k in _enum(read('src/helpers.h'), 'HLG_TRI', 'HLG_N') if k != 'HLG_N']
CV = cv_enum()
CONST = {}
_C = read('src/dev/hl315.c')
for _n in ('HL_DEP', 'HL_NP', 'HL_CAP', 'HL_SW', 'HL_ROW', 'HL_SUM0', 'HL_PF0', 'HL_ST0', 'HL_WORDS'):
    CONST[_n] = c_const(_C, _n)
NP, CAP, SW, ROWW, SUM0, PF0, ST0, WORDS = [CONST[k] for k in ('HL_NP', 'HL_CAP', 'HL_SW', 'HL_ROW', 'HL_SUM0', 'HL_PF0', 'HL_ST0', 'HL_WORDS')]
NG = len(HLG_NAMES)
NREG = HL['HL_N']


def region_names():
    """id -> source name (CV_* for 0 .. 23, HL_* for the rest); unused ids are absent"""
    out = {}
    for k, v in CV.items():
        if k != 'CV_NCAT': out[HL['HL_CV0'] + v] = k
    for k, v in HL.items():
        if k not in ('HL_CV0', 'HL_N'): out[v] = k
    return out


def events():
    """the firmware's event pairs: [(pmc0 code, pmc1 code)] (parsed from hl_ev in hl315.c)"""
    m = re.search(r'hl_ev\[HL_NP\]\[2\] = \{(.*?)\};', _C, re.S)
    nums = [int(x, 16) for x in re.findall(r'0x([0-9A-Fa-f]+)', m.group(1))]
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums), 2)]


def leaves():
    """[(region name, hl_lcs row)] from hl_leaf in hl315.c"""
    m = re.search(r'hl_leaf\[HL_N\] = \{(.*?)\};', _C, re.S)
    return sorted(((n, int(i) - 1) for n, i in re.findall(r'\[(HL_\w+)\] = (\d+)', m.group(1))), key=lambda x: x[1])


def gmask_default():
    m = re.search(r'hl_gmask\[HLG_N\] = \{([^}]*)\}', _C)
    return [int(x.strip().rstrip('uU')) for x in m.group(1).split(',')]


EVNAME = {0x45: 'DCU_LINES_IN', 0x24: 'L2_LINES_IN', 0x60: 'BUS_REQ_OUTSTANDING', 0xA2: 'RESOURCE_STALLS', 0xC5: 'BR_MISS_PRED_RETIRED', 0xC4: 'BR_INST_RETIRED',
          0xC1: 'FLOPS', 0xD8: 'EMON_KNI_INST_RETIRED', 0xCE: 'MMX_INSTR_RET', 0x05: 'MISALIGN_MEM_REF', 0x43: 'DATA_MEM_REFS', 0x48: 'DCU_MISS_OUTSTANDING',
          0xC2: 'UOPS_RETIRED', 0x81: 'IFU_IFETCH_MISS', 0x79: 'CPU_CLK_UNHALTED', 0xC0: 'INST_RETIRED'}
# the self test's expectation per event: (workload A lo, hi, workload B lo, hi); A = 1000 x {fmul, addps, paddw + emms, a load across an 8 B boundary, loop branch}, B = 16384 line reads
EXPECT = {0xC0: (8000, 40000, None, None), 0xC1: (900, 1100, None, None), 0xD8: (900, 1100, None, None), 0xCE: (900, 2200, None, None), 0x05: (900, 1100, None, None),
          0x43: (900, 4000, 16000, 20000), 0xC4: (400, 2200, 16000, 20000), 0x45: (None, None, 14000, 18000), 0x24: (None, None, 2500, 18000),
          0x60: (None, None, 1000, None), 0xC2: (9000, 80000, None, None), 0x79: (4000, 100000, None, None)}
CULLER_FILES = ('occ', 'rt.c', 'scis.c', 'proj.c', 'proj_tri.c', 'fctx.c')
GEAA_FILES = ('seam',)


DEV_FUNCS = ('dev_begin', 'dev_end', 'dev_clock', 'dev_frame', 'fr_lock', 'fr_unlock')


def sample_class(fname, fn=None):
    if fn in DEV_FUNCS: return 'dev'
    b = os.path.basename(fname or '')
    if b == 'hl315.c' or (fn or '').startswith('hl_'): return 'hl'
    if b.startswith('seam'): return 'geaa'
    if b.startswith('occ') or b in CULLER_FILES: return 'culler'
    return 'other'


def region_class(name):
    return 'dev' if name == 'HL_DEV' else 'geaa' if name.startswith('HL_G_') else 'culler'


# ---------------------------------------------------------------- region source locations
def scope_sites(root=ROOT):
    """{region name: [file:line, ...]} of every HL_SCOPE / HL_SCOPE_G / CV_SCOPE use in src/ (a CV_SCOPE(cond ? CV_A : CV_B) names both)"""
    out = collections.defaultdict(list)
    for dp, _, fs in os.walk(os.path.join(root, 'src')):
        for f in sorted(fs):
            if not f.endswith(('.c', '.h')): continue
            p = os.path.join(dp, f); rel = os.path.relpath(p, root).replace(os.sep, '/')
            if rel in ('src/helpers.h',): continue
            with open(p, errors='replace') as fh: lines = fh.read().split('\n')
            for no, ln in enumerate(lines, 1):
                code = ln.split('/*')[0]
                for m in re.finditer(r'\b(HL_SCOPE(?:_G)?|CV_SCOPE)\(([^;]*)', code):
                    arg = m.group(2)
                    names = re.findall(r'\bHL_[A-Z_0-9]+\b', arg)[:1] if m.group(1) != 'CV_SCOPE' else re.findall(r'\bCV_[A-Z0-9]+\b', arg)
                    for n in names: out[n].append('%s:%d' % (rel, no))
    return dict(out)


# ---------------------------------------------------------------- the block
def parse_block(blob, nf):
    """the dump of hl_buf (rows are the first nf of CAP) -> (rows, sums, pf, selftest); sums[q][r] = dict(n, c, p0, p1)"""
    need = 4 * WORDS
    if len(blob) < 4 * (nf * ROWW) or len(blob) < 4 * ST0 + 16: raise ValueError('block too short: %d bytes' % len(blob))
    w = struct.unpack_from('<%dI' % min(WORDS, len(blob) // 4), blob)
    rows = []
    for i in range(nf):
        r = w[i * ROWW:(i + 1) * ROWW]
        rows.append({'present': r[0], 't': r[1], 'pair': r[2], 'gc': list(r[3:3 + NG]), 'gs': list(r[3 + NG:3 + 2 * NG]),
                     'n': list(r[3 + 2 * NG:3 + 2 * NG + NREG]), 'c': list(r[3 + 2 * NG + NREG:3 + 2 * NG + 2 * NREG])})
    sums = []
    for q in range(NP):
        per = []
        for r in range(NREG):
            o = SUM0 + (q * NREG + r) * SW
            s = w[o:o + SW] if o + SW <= len(w) else (0,) * SW
            per.append({'n': s[0], 'c': s[1] | s[2] << 32, 'p0': s[3] | s[4] << 32, 'p1': s[5] | s[6] << 32})
        sums.append(per)
    pf = list(w[PF0:PF0 + NP]) if len(w) >= PF0 + NP else [0] * NP
    st = [list(w[ST0 + 4 * q:ST0 + 4 * q + 4]) for q in range(NP)] if len(w) >= ST0 + 4 * NP else [[0] * 4 for _ in range(NP)]
    return rows, sums, pf, st


def pack_block(rows, sums, pf, st):
    """the inverse (tests, and fake consoles): the words hl_buf holds"""
    w = [0] * WORDS
    for i, r in enumerate(rows):
        base = i * ROWW
        w[base:base + 3] = [r['present'], r['t'], r['pair']]
        w[base + 3:base + 3 + NG] = r['gc']; w[base + 3 + NG:base + 3 + 2 * NG] = r['gs']
        w[base + 3 + 2 * NG:base + 3 + 2 * NG + NREG] = r['n']; w[base + 3 + 2 * NG + NREG:base + 3 + 2 * NG + 2 * NREG] = r['c']
    for q in range(NP):
        for r in range(NREG):
            s = sums[q][r]; o = SUM0 + (q * NREG + r) * SW
            w[o:o + SW] = [s['n'], s['c'] & 0xFFFFFFFF, s['c'] >> 32, s['p0'] & 0xFFFFFFFF, s['p0'] >> 32, s['p1'] & 0xFFFFFFFF, s['p1'] >> 32]
    w[PF0:PF0 + NP] = pf
    for q in range(NP): w[ST0 + 4 * q:ST0 + 4 * q + 4] = st[q]
    return struct.pack('<%dI' % WORDS, *w)


def pct(xs, p):
    xs = sorted(xs)
    if not xs: return 0.0
    k = (len(xs) - 1) * p / 100.0; lo = int(k); hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def selftest_table(st):
    """[(pair, ev0, ev1, A0, A1, B0, B1, status)] with status 'ok' / 'CHECK <what>' against EXPECT"""
    out = []
    for q, (e0, e1) in enumerate(events()):
        a0, a1, b0, b1 = st[q]; bad = []
        for e, a, b in ((e0, a0, b0), (e1, a1, b1)):
            x = EXPECT.get(e)
            if not x: continue
            for v, lo, hi, w in ((a, x[0], x[1], 'A'), (b, x[2], x[3], 'B')):
                if lo is not None and v < lo: bad.append('%s %s %d < %d' % (EVNAME.get(e, hex(e)), w, v, lo))
                if hi is not None and v > hi: bad.append('%s %s %d > %d' % (EVNAME.get(e, hex(e)), w, v, hi))
        out.append((q, e0, e1, a0, a1, b0, b1, 'ok' if not bad else 'CHECK ' + '; '.join(bad)))
    return out


# ---------------------------------------------------------------- analysis
THRESH = {'mem': 0.30, 'br': 0.12, 'simd': 0.25, 'brpen': 13.0}   # verdict: share of cycles with an L1 miss outstanding; mispredicts x 13 cycles / cycles; (FLOPS + SSE + MMX) / instructions


def analyse(rows, sums, pf, lcs, tsc_per_us, gmask=None):
    """-> {'frames', 'seconds', 'regions': {id: {...}}, 'scale': [per gate], 'total_ms'}.
    Per region (exclusive time): calls and ms per frame (mean / p50 / p99 over the frames), the gated leaves scaled by gate calls / measured calls and
    that time taken out of the parent that held it (lcs), and from the event pairs: cpi, events per 1k instructions, shares of cycles."""
    nf = len(rows); names = region_names(); ev = events()
    tot = [sum(r[k][g] for r in rows) for k in ('gc', 'gs') for g in range(NG)]
    gc, gs = tot[:NG], tot[NG:]
    scale = [(gc[g] / float(gs[g])) if gs[g] else 1.0 for g in range(NG)]
    leaf_gate = {'HL_TRIPRE': 0, 'HL_TRIEX': 0, 'HL_TRIEXR': 0, 'HL_RAS': 1, 'HL_G_SPROJ': 2}
    lf = leaves()
    c_raw = [sum(r['c'][i] for r in rows) for i in range(NREG)]
    n_raw = [sum(r['n'][i] for r in rows) for i in range(NREG)]
    f = [1.0] * NREG                                 # per-region factor on the cycle series: leaves x scale, parents (c - leaf share x (scale - 1)) / c
    for name, idx in lf:
        i = HL[name]; f[i] = scale[leaf_gate[name]]
    take = [0.0] * NREG
    for name, idx in lf:
        i = HL[name]; s = scale[leaf_gate[name]]
        for p in range(NREG):
            if p == i or (p in [HL[n] for n, _ in lf] and leaf_gate.get(names.get(p)) == leaf_gate[name]): continue    # in-family parents are sampled with it
            if lcs and idx < len(lcs) and p < len(lcs[idx]): take[p] += lcs[idx][p] * (s - 1.0)
    for p in range(NREG):
        if take[p] and c_raw[p] > 0: f[p] = max(0.0, (c_raw[p] - take[p]) / c_raw[p])
    seconds = sum(r['t'] for r in rows) / (tsc_per_us * 1e6)
    reg = {}
    for i in range(NREG):
        if i not in names or (not c_raw[i] and not n_raw[i]): continue
        ser = [r['c'][i] * f[i] / tsc_per_us / 1000.0 for r in rows]               # ms per frame
        d = {'id': i, 'name': names[i], 'class': region_class(names[i]), 'meas_pf': n_raw[i] / max(1, nf), 'calls_pf': n_raw[i] * (f[i] if names[i] in [n for n, _ in lf] else 1.0) / max(1, nf),
             'ms_mean': sum(ser) / max(1, nf), 'ms_p50': pct(ser, 50), 'ms_p99': pct(ser, 99), 'cycles': c_raw[i] * f[i], 'factor': f[i]}
        # counters: per event, events per cycle inside the frames of its pair (cycle-normalised: every pair sees the region in different frames)
        cyc_i = inst = 0.0; rate = {}
        for q, (e0, e1) in enumerate(ev):
            s = sums[q][i]
            if s['c'] <= 0: continue
            for e, v in ((e0, s['p0']), (e1, s['p1'])):
                a = rate.setdefault(e, [0.0, 0.0]); a[0] += v; a[1] += s['c']
        d['rate'] = {e: v / c for e, (v, c) in rate.items() if c > 0}
        d['frames_pair'] = pf
        ipc = d['rate'].get(0xC0)
        d['ipc'] = ipc; d['cpi'] = 1.0 / ipc if ipc else None
        d['per1k'] = {e: (r / ipc * 1000.0 if ipc else None) for e, r in d['rate'].items()}
        reg[i] = d
    total = sum(d['ms_mean'] for d in reg.values() if d['class'] != 'dev')                  # the shares are of the culler + GEAA time (the dev ledger is reported beside)
    for d in reg.values():
        d['share'] = d['ms_mean'] / total if total else 0.0
        d.update(verdict(d))
    cls = {k: sum(d['ms_mean'] for d in reg.values() if d['class'] == k) for k in ('culler', 'geaa', 'dev')}
    return {'frames': nf, 'seconds': seconds, 'regions': reg, 'scale': scale, 'gate_calls': gc, 'gate_measured': gs, 'total_ms': total, 'class_ms': cls,
            'cal_note': 'overhead per scope pair is hl_calw'}


def verdict(d):
    """memory / math / branch / other from the region's rates (per cycle): L1 miss outstanding share, mispredicts x 13 / cycles, (FLOPS + SSE + MMX) / instruction"""
    r, k = d['rate'], d['per1k']
    if not r.get(0xC0): return {'verdict': 'n/a', 'why': 'no INST_RETIRED sample', 'mem_share': None, 'br_share': None, 'simd_share': None}
    mem = r.get(0x48); mem = min(1.0, mem) if mem is not None else None
    bus = r.get(0x60)
    br = r.get(0xC5) * THRESH['brpen'] if r.get(0xC5) is not None else None
    ipc = r[0xC0]
    simd = ((r.get(0xC1, 0.0) + r.get(0xD8, 0.0) + r.get(0xCE, 0.0)) / ipc) if ipc else 0.0
    stall = r.get(0xA2)
    if mem is not None and mem >= THRESH['mem']: v, why = 'memory', 'L1 miss outstanding %.0f %% of cycles' % (100 * mem)
    elif br is not None and br >= THRESH['br']: v, why = 'branch', 'mispredicts cost ~%.0f %% of cycles' % (100 * br)
    elif simd >= THRESH['simd']: v, why = 'math', 'FP + SSE + MMX are %.0f %% of the instructions, CPI %.2f' % (100 * simd, 1 / ipc)
    elif stall is not None and stall >= 0.5: v, why = 'other', 'resource stalls %.0f %% of cycles (dependency chains / issue), few misses' % (100 * stall)
    else: v, why = 'other', 'integer / control code, CPI %.2f, memory %.0f %%, branch %.0f %%' % (1 / ipc, 100 * (mem or 0), 100 * (br or 0))
    return {'verdict': v, 'why': why, 'mem_share': mem, 'bus_share': bus, 'br_share': br, 'simd_share': simd, 'stall_share': stall}


def fmt(x, f='%.2f', na='-'): return na if x is None else f % x


def table(res, sites, scene, calw=None, min_ms=0.01, title=''):
    """the per-region table (text)"""
    L = ['== %s: %d frames, %.1f s, culler %.3f ms/frame + GEAA %.3f ms/frame = %.3f ms/frame (exclusive regions, native clock; the dev ledger, %.3f ms/frame, is its own region HL_DEV and in neither; scope overhead %s cycles per pair)%s' % (
        scene, res['frames'], res['seconds'], res['class_ms']['culler'], res['class_ms']['geaa'], res['total_ms'], res['class_ms']['dev'], calw, title)]
    L.append('   %-14s %-22s %-34s %7s %6s %6s %6s %5s %6s %6s %5s %5s %5s %5s  %-8s' % (
        'class', 'region', 'file:line', 'ms/f', 'p99', 'calls', 'share', 'CPI', 'L1/1k', 'L2/1k', 'bus%', 'brm/1k', 'fp+s%', 'mmx%', 'verdict'))
    rest = [0.0, 0]
    for d in sorted(res['regions'].values(), key=lambda x: -x['ms_mean']):
        if d['ms_mean'] < min_ms: rest[0] += d['ms_mean']; rest[1] += 1; continue
        k = d['per1k']; r = d['rate']; ipc = d['ipc']
        mmx = (r.get(0xCE, 0) / ipc * 100) if ipc and 0xCE in r else None
        fps = ((r.get(0xC1, 0) + r.get(0xD8, 0)) / ipc * 100) if ipc and (0xC1 in r or 0xD8 in r) else None
        L.append('   %-14s %-22s %-34s %7.3f %6.3f %6.1f %5.1f%% %5s %6s %6s %5s %6s %5s %5s  %-8s' % (
            d['class'], d['name'], (sites.get(d['name']) or ['-'])[0], d['ms_mean'], d['ms_p99'], d['calls_pf'], 100 * d['share'], fmt(d['cpi']),
            fmt(k.get(0x45), '%.1f'), fmt(k.get(0x24), '%.2f'), fmt(r.get(0x60) and 100 * r[0x60], '%.0f'), fmt(k.get(0xC5), '%.2f'), fmt(fps, '%.0f'), fmt(mmx, '%.0f'), d['verdict']))
    if rest[1]: L.append('   (%d regions under %.2f ms/frame together %.3f ms/frame)' % (rest[1], min_ms, rest[0]))
    return '\n'.join(L) + '\n'


# ---------------------------------------------------------------- sampling attribution
def parse_nm(text):
    """nm -n -> sorted [(addr, name)]"""
    out = []
    for ln in text.splitlines():
        p = ln.split()
        if len(p) == 3 and p[1] in 'tTwW': out.append((int(p[0], 16), p[2]))
    out.sort(); return out


def parse_lines(text):
    """`objdump --dwarf=decodedline` -> sorted [(addr, file, line)] (one row per address, the last one wins); end_sequence rows are ignored"""
    rows = {}
    for ln in text.splitlines():
        m = re.match(r'^(\S+)\s+(\d+)\s+0x([0-9a-fA-F]+)\b', ln)
        if m: rows[int(m.group(3), 16)] = (m.group(1), int(m.group(2)))
    return sorted((a, f, l) for a, (f, l) in rows.items())


def parse_lines_tsv(text):
    """builds/TAG.lines ('hexaddr file line' per row, tools/measure/hl315_lines.py) -> sorted [(addr, file, line)]"""
    out = []
    for ln in text.splitlines():
        p = ln.split()
        if len(p) == 3: out.append((int(p[0], 16), p[1], int(p[2])))
    out.sort(); return out


class Attr:
    """address -> function, file:line. lines: sorted [(addr, file, line)], nm: sorted [(addr, name)]"""
    def __init__(self, nm, lines):
        self.nm = nm; self.na = [a for a, _ in nm]; self.lines = lines; self.la = [a for a, _, _ in lines]
        self.ffile = {}
        cnt = collections.defaultdict(collections.Counter)
        for i, (a, f, l) in enumerate(lines):
            fn = self.func(a)
            if fn and not f.endswith('.h'): cnt[fn][f] += (lines[i + 1][0] - a) if i + 1 < len(lines) else 1
        for fn, c in cnt.items(): self.ffile[fn] = c.most_common(1)[0][0]

    def func(self, a):
        i = bisect.bisect_right(self.na, a) - 1
        return self.nm[i][1] if i >= 0 else None

    def line(self, a):
        i = bisect.bisect_right(self.la, a) - 1
        return (self.lines[i][1], self.lines[i][2]) if i >= 0 else (None, 0)

    def text_range(self):
        return (self.la[0], self.la[-1] + 16) if self.la else (0, 0)


def attribute(hist, ccl, csh, at, top=40):
    """hist = the u32 buckets (prof_chist), bucket i = [ccl + (i << csh), +1 << csh). -> dict(total, by_func, by_line, by_class, groups)
    by_line / by_func: Counter keyed 'file:line' / function; groups: runs of lines of one function with the samples between them (a hot loop shows as one run)"""
    by_f, by_l, by_c = collections.Counter(), collections.Counter(), collections.Counter()
    per_line = collections.defaultdict(collections.Counter)
    total = 0
    for i, v in enumerate(hist):
        if not v: continue
        a = ccl + (i << csh)
        fn = at.func(a); fl, ln = at.line(a)
        total += v; by_f[fn] += v; by_l['%s:%d' % (fl, ln)] += v
        by_c[sample_class(at.ffile.get(fn) or fl, fn)] += v
        per_line[fn][(fl, ln)] += v
    groups = []
    for fn, c in per_line.items():
        lines = sorted(c.items(), key=lambda x: x[0][1])            # run: consecutive lines at most 3 apart in one file
        run = None
        for (fl, ln), v in lines:
            if run and fl == run['file'] and ln - run['hi'] <= 3: run['hi'] = ln; run['n'] += v
            else:
                if run: groups.append(run)
                run = {'func': fn, 'file': fl, 'lo': ln, 'hi': ln, 'n': v}
        if run: groups.append(run)
    groups.sort(key=lambda g: -g['n'])
    return {'total': total, 'by_func': by_f, 'by_line': by_l, 'by_class': by_c, 'groups': groups[:top]}
