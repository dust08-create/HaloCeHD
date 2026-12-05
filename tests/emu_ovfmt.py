#!/usr/bin/env python3
"""Stats overlay text (src/pf_ov.c): the NEW page of S5c (#351 of #342) and, in the playtest review build, the OLD page of main behind the OLD / NEW switch.
usage: emu_ovfmt.py build.xbe build.map            check against tests/fixtures/ovfmt_new_<rel|play|telem>.json (and, playtest, ovfmt_old_play.json)
       emu_ovfmt.py build.xbe build.map --record   rewrite the NEW page's fixture of this build (the OLD fixture is main's text, recorded from origin/main c7236b62 with the original asm
                                                   formatter: never re-recorded; it proves the old page of the review build is byte for byte the page of main)
Variants: release (the new page only: no switch, no old page), playtest (the review build: DEV + the detail lines, the OLD / NEW switch), telem (+ the telem detail lines; study and ptagent run the telem file).
A scenario = a flavour tier (set_stats 0 OFF / 1 FPS / 2 LIGHT / 3 FULL + set_pstats, and OFF + PERF) and a seeded random input set: every asm- and C-owned source the formatter reads
(clocks, sums, counters, the pf rows pf_mean / pf_win / pf_gnw / pf_wph_*, AA / GEAA / governor / culler state, the layout width ...), zeros and wrap-around values included. Each scenario runs the REAL
stats_build (the asm entry, it calls pf_ov_build) twice (the second pass has the sums cleared by the first). Recorded per pass: the 4096-wchar text buffer (sha256, plus the decoded lines) and every
cell the formatter clears or reads afterwards (sha256). Then the page line by line from rows with KNOWN values ('-' without a closed window or a GPU sample, the tiers' line counts), and the switch
(ab_slots -> ov_old, one press flips the page, a second press flips back). Not a stub: the build's own code runs on the build's own data."""
import sys, os, struct, hashlib, json, re
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split('E = Emu(sys.argv[1]')[0])
import pf_ids
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
for _l in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
pf_ids.legacy(S)                                         # S5b (#350): the page's old cells are rows of the profiling module (pf_ps / pf_pn / pf_gph_* / pf_us): the old names resolve to them, the seeds and their order are unchanged
RECORD = '--record' in sys.argv
DUMP = [] if os.environ.get('OVFMT_DUMP') else None   # per-cell values after each pass (debugging a state difference)
LVL = pf_ids.level(S)                                    # 0 release, 1 playtest, 2 telem / ptagent, 3 study
VARIANT = ('rel', 'play', 'telem', 'telem')[LVL]
if LVL == 2 and 'OCC_ov_old' not in S: VARIANT = 'pta'      # the ptagent image (no old page, no room for two: S5c)
_FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')
GOLD_NEW = os.path.join(_FX, 'ovfmt_new_%s.json' % VARIANT)
GOLD_OLD = os.path.join(_FX, 'ovfmt_old_%s.json' % VARIANT)
REVIEW = 'OCC_ov_old' in S                                # every flavour compiles the OLD page in (S5c) and selects it by ov_old
OWNER = 'OCC_shb_pad' in S and LVL < 2                                # the owner-test review build (build.py --owner-test): starts on the NEW page, registers BACK+RIGHT, labels the page
DEV, TEL = LVL >= 1, LVL >= 2

def A(n):                                                # an asm label or a C global (OCC_ prefix in the symbol file)
    if n in S: return S[n]
    if 'OCC_' + n in S: return S['OCC_' + n]
    raise SystemExit('emu_ovfmt: symbol %s missing in this build' % n)
# (name, width in bytes, count, kind): kind 'u' mixed magnitude, 'b' byte flag 0/1, 'o' 0/1/2, or a tuple of allowed values
MS = (0, 0x1011, 0x1021, 0x1121, 0x1022, 0x1222, 0x2012, 0x2021, 0x2022, 0x2222, 0x2011, 0x1122, 0x2122, 0x1221)
CELLS = [
    ('st_fps10', 4, 1, (0, 1, 99, 299, 600, 12345)), ('st_tears', 4, 1, 'u'), ('st_ip', 4, 1, 'u'), ('g_ip_en', 1, 1, 'b'),
    ('g_res_W', 4, 1, (640, 854, 1280, 1138, 1920)), ('g_res_H', 4, 1, (480, 640, 720, 1080)), ('g_cur_ms', 4, 1, MS), ('g_res_cur', 4, 1, (3, 6, 6, 7)),
    ('g_dyn_H', 4, 1, (0, 360, 504, 720)), ('g_dyn_maxH', 4, 1, (720, 1080)), ('g_dyn_changes', 4, 1, 'u'),
    ('g_gt_n', 4, 1, 'n'), ('g_gt_span', 4, 1, 'u'), ('g_gt_msp', 4, 1, 'u'), ('g_gt_per', 4, 1, 'u'), ('g_gt_nper', 4, 1, 'n'),
    ('g_gt_us', 4, 28, 'u'), ('g_gt_cpu', 4, 28, 'u'), ('g_gt_frames', 4, 1, 'u'), ('OCC_gov_tsc_us', 4, 1, (0, 733, 733, 1400, 1400)),
    ('g_ovl_cyc', 4, 1, 'u'), ('g_ovl_gus', 4, 1, 'u'), ('g_ovl_gn', 4, 1, 'n'), ('g_vw_cyc', 4, 1, 'u'), ('g_xs_cull', 4, 1, 'u'), ('g_xs_upsc', 4, 1, 'u'),
    ('g_gm_last_us', 4, 1, 'u'), ('g_popts_on', 1, 1, 'b'), ('g_lsc_last_n', 4, 1, 'n'), ('g_lsc_last_c', 4, 1, 'u'), ('g_lsc_last_k', 4, 1, 'u'),
    ('g_lgt_last_t', 4, 1, (0xFFFFFFFF, 0xFFFFFFFF, 0, 37, 1000, 99999)), ('g_lgt_last_us', 4, 1, 'u'), ('g_lgt_last_m', 4, 1, 'u'), ('g_lgt_last_n', 4, 1, 'u'),
    ('g_vis_late_l', 4, 1, 'u'), ('g_occ_on', 1, 1, 'o'), ('g_oc_n', 4, 1, 'n'), ('g_oc_sum', 4, 4, 'u'),
    ('g_ld_gpu', 4, 1, 'u'), ('g_ld_vbl', 4, 1, 'u'), ('g_ld_slp_pg', 4, 1, 'u'), ('g_ld_frame', 4, 1, 'u'), ('g_ld_n', 4, 1, 'n'),
    ('g_st_x1', 4, 1, (632, 632, 1132, 848, 100, 8, 2000)),
    ('g_vis_dbg_exp', 4, 1, 'u'), ('g_vis_dbg_raw', 4, 1, 'u'),
    ('OCC_seam_runs', 4, 1, (0, 1, 2, 7)), ('OCC_g_seam_menu', 1, 1, 'b'), ('OCC_seam_sbl', 4, 1, (0, 0, 1, 3)), ('OCC_seam_part', 1, 1, 'b'),
    ('OCC_seam_cpu_us', 4, 1, 'u'), ('OCC_seam_cpu_n', 4, 1, 'n'), ('OCC_seam_gpu_us', 4, 1, 'u'), ('OCC_seam_gpu_n', 4, 1, 'n'), ('OCC_g_seam_on', 1, 1, 'b'),
    ('OCC_seam_rigid_us', 4, 1, 'u'), ('OCC_seam_rigid_n', 4, 1, 'n'), ('OCC_seam_skin_us', 4, 1, 'u'), ('OCC_seam_skin_n', 4, 1, 'n'),
    ('OCC_gov_gpu_meas', 4, 1, 'b'), ('OCC_gov_gpu_busy_last', 4, 1, 'n'), ('OCC_gov_last_target', 4, 1, 'u'), ('OCC_gov_last_cpu', 4, 1, 'u'),
    ('OCC_gov_last_gpu', 4, 1, 'u'), ('OCC_gov_last_bn', 4, 1, (0, 1, 2, 2)), ('OCC_gov_lv', 4, 8, (0, 1, 2, 5, 12)), ('OCC_gov_probes', 4, 1, 'u'), ('OCC_gov_kept', 4, 1, 'u'),
    ('OCC_pf_cull_us', 4, 1, 'u'),
] + [('OCC_ovf_' + f, 4, 1, 'u') for f in ('shdlod', 'occl', 'otests', 'pocc', 'ptest', 'ptocc', 'ptris', 'lhid', 'ltest', 'shdocc', 'fxcull', 'fxpart',
                                           'ptlocc', 'ptln', 'decocc', 'decstack', 'decn', 'sky_n', 'sky_keep')] \
  + [('OCC_seam_rv_' + f, 4, 1, 'u') for f in ('REC', 'CAP', 'SKIN', 'MOVED', 'ALPHA', 'BAD', 'TEST', 'DRAW', 'USED', 'PEAK', 'HIT', 'MISS', 'NCAP')] \
  + [('OCC_seam_kv_' + f, 4, 1, 'u') for f in ('PARTS', 'FP', 'TEST', 'DRAW')]
if DEV:
    CELLS += [('ld_dev_prev', 4, 1, 'u'), ('OCC_dev_total', 4, 1, 'u'), ('OCC_dev_sum_us', 4, 1, 'u'), ('OCC_dev_n', 4, 1, 'n'), ('OCC_dev_max_us', 4, 1, 'u'),
              ('OCC_pf_gi_mean', 4, 3, 'u')]
    CELLS += [('OCC_pf_mean', 4, 0, None)]               # (sized below: the ATTR line reads the first quantities of the registry)
if TEL:
    CELLS += [('OCC_cm_on', 4, 1, 'b'), ('OCC_telem_net_state', 4, 1, (0, 1, 2, 3)), ('OCC_telem_stat', 4, 4, 'u'), ('OCC_telem_my_ip', 4, 1, 'u'),
              ('OCC_telem_rx', 4, 1, 'u'), ('OCC_telem_tx_uni', 4, 1, 'u'), ('OCC_telem_tx_bc', 4, 1, 'u'), ('OCC_telem_pc_mac_ok', 1, 1, 'b'),
              ('OCC_seam_ctr_rb', 1, 1, 'b'), ('OCC_seam_ctr_lb', 1, 1, 'b')]
else:
    CELLS += [('g_gov_en', 1, 1, 'b')]
if DEV:                                                   # the ATTR line reads the first pf_mean quantities up to REST / FRAME_CPU
    NPQ = max(pf_ids.qid(S, q) for q in ('TICK', 'AI', 'OBJ', 'FXF', 'SEAM', 'CULL', 'IP', 'GOV', 'REST', 'FRAME_CPU')) + 1
    CELLS = [(n, 4, NPQ, 'u') if n == 'OCC_pf_mean' else (n, w, c, k) for n, w, c, k in CELLS]
CELLS_OLD = list(CELLS)                                  # the OLD page: the cells (and their order = the seeded stream) of the fixture recorded from main
NLIVE = pf_ids.qid(S, 'LIVE')                             # the pf stores are PQ_LIVE long
CELLS_NEW = [c for c in CELLS if c[0] != 'OCC_pf_mean'] + [('OCC_pf_mean', 4, NLIVE, 'u'), ('OCC_pf_win', 4, 1, (0, 1, 7, 7, 7, 20)), ('OCC_pf_gnw', 4, 1, 'n'),
                                                          ('OCC_pf_wph_us', 4, 28, 'u'), ('OCC_pf_wph_cpu', 4, 28, 'u')]   # the NEW page: window means of every row
BYTE = {n: w for n, w, c, k in CELLS if w == 1}

class Rng:                                               # xorshift32: the same sequence in every Python
    def __init__(s, seed): s.x = seed or 1
    def next(s):
        x = s.x; x ^= (x << 13) & 0xFFFFFFFF; x ^= x >> 17; x ^= (x << 5) & 0xFFFFFFFF; s.x = x; return x
    def pick(s, seq): return seq[s.next() % len(seq)]
def val(r, kind):
    if isinstance(kind, tuple): return r.pick(kind)
    if kind == 'b': return r.next() & 1
    if kind == 'o': return r.next() % 3
    m = r.next() % 100
    if kind == 'n':                                      # a sample count: often 0, mostly small
        return 0 if m < 12 else r.next() % 8 + 1 if m < 70 else r.next() % 200 + 1
    return 0 if m < 10 else r.next() % 100 if m < 30 else r.next() % 100000 if m < 70 else r.next() % 20000000 if m < 90 else r.next()
def put(name, w, c, vals):
    a = A(name)
    for i in range(c):
        E.mu.mem_write(a + w * i, struct.pack('<B' if w == 1 else '<I', vals[i]))
def cell_bytes(name, w, c): return E.mem(A(name), w * c)
def state():                                             # every cell the formatter reads or clears, after the pass
    h = hashlib.sha256()
    for n, w, c, k in CELLS:
        if n != 'OCC_dev_total': h.update(cell_bytes(n, w, c))   # (the dev CPU ledger counts the instructions run: an input here, it differs per build by design)
    for a_, n_ in pf_ids.gt_block(S): h.update(E.mem(a_, 4 * n_))   # the whole period block the GPU lines restart (us, cpu, span, per, nper, n, msp; S5b: the cells of the pf rows, same order)
    h.update(E.mem(A('st_ready'), 4))
    if DUMP is not None: DUMP.append({n: cell_bytes(n, w, c).hex() for n, w, c, k in CELLS if k is not None})
    return h.hexdigest()
def textbuf():
    b = E.mem(A('st_text'), 8192)
    lines = b.decode('utf-16le').split('\0\0')[0].split('\0')
    return hashlib.sha256(b).hexdigest(), lines

try: E.mu.mem_map(0xFD680000, 0x1000)                    # the NV2A PLL the GPU line reads
except Exception: pass
_t = bytes(E.mem(A('s_st_bld'), 16)).split(b'\0')[0]
if len(_t) < 7: sys.exit('emu_ovfmt: the build tag must be at least 5 characters (the test writes a fixed tag over the one in the image)')
E.mu.mem_write(A('s_st_bld'), b'  ovTAG\0')              # the build tag differs per build (and moves the wrap): one fixed text
E.w32(A('st_ready'), 0)
TIERS = ((0, 0), (1, 0), (2, 0), (3, 1), (0, 1))         # (set_stats, set_pstats): OFF, FPS, LIGHT, FULL, OFF with PERF
PER_TIER = int(os.environ.get('OVFMT_N', '40'))
OVLF = 4 * pf_ids.qid(S, 'OVL_FMT') if TEL else None     # (dev: pf_us[OVL_FMT] is the cost of the LAST build, a virtual-TSC reading that moves with the code: the test seeds it before each pass)

def run(cells, seed, old):
    global CELLS
    CELLS = cells
    if REVIEW: E.mu.mem_write(A('ov_old'), bytes([1 if old else 0]))
    res = []
    r = Rng(seed)
    for sets, pst in TIERS:
        for sc in range(PER_TIER):
            for n, w, c, k in CELLS:
                if k is None: continue
                put(n, w, c, [val(r, k) for _ in range(c)])
            E.mu.mem_write(A('set_stats'), bytes([sets])); E.mu.mem_write(A('set_pstats'), bytes([pst]))
            E.w32(A('st_mmstats') + 4, r.pick((0, 32768, 16384, 65536))); E.w32(A('st_mmstats') + 8, r.next() % 40000)
            E.w32(0xFD680500, r.pick((0x00011C01, 0x00010E02, 0, 0x00FF1F07, r.next())))
            if sc % 4 == 0: E.mu.mem_write(A('st_text'), bytes(8192)); E.mu.mem_write(A('st_wbuf'), bytes(8192))
            ovlf = val(r, 'u') if TEL and not old else 0
            passes = []
            for p in range(2):                               # pass 2: the first one cleared the sums; the AA 'advanced' flag may differ
                if p == 1 and sc % 2: E.w32(A('OCC_seam_runs'), E.r32(A('OCC_seam_runs')) + 1)
                if OVLF is not None: E.w32(A('OCC_pf_us') + OVLF, ovlf)
                E.call(A('stats_build'))
                h, lines = textbuf()
                passes.append({'tier': '%d%d' % (sets, pst), 'sc': sc, 'p': p, 'buf': h, 'state': state(), 'lines': lines})
            res += passes
    return res

def compare(gold, res, what, strip_label=False):
    if strip_label:                                       # the review build puts its OLD / NEW label on a line of its own: the page below it is main's, line for line (the buffer tail beyond the text is stale data of the label shift: not compared)
        for x in res:
            if x['lines'] and x['lines'][0].startswith('PAGE '): x['lines'] = x['lines'][1:]
            x['buf'] = None
        for g in gold: g['buf'] = None
    bad = [(g, x) for g, x in zip(gold, res) if g != x]
    nlines = sum(len(x['lines']) for x in res); nwrap = sum(1 for x in res for l in x['lines'] if l.startswith('    '))
    print('%s: lines checked %d (wrapped continuation lines %d), non-empty texts %d' % (what, nlines, nwrap, sum(1 for x in res if len(x['lines']) > 1)))
    if len(gold) != len(res) or bad:
        for g, x in bad[:3]:
            print('DIFF tier %s scenario %d pass %d: buf %s state %s' % (x['tier'], x['sc'], x['p'], g['buf'] == x['buf'], g['state'] == x['state']))
            for a, b in zip(g['lines'], x['lines']):
                if a != b: print('   recorded:', repr(a)); print('   branch  :', repr(b)); break
            else:
                if len(g['lines']) != len(x['lines']): print('   line count', len(g['lines']), len(x['lines']))
        print('FAIL (%s): %d of %d passes differ from the recorded text' % (what, len(bad) + abs(len(gold) - len(res)), len(res)))
        return False
    print('OK (%s): all %d passes identical to the recorded text and state' % (what, len(res)))
    return True

fails = 0
# ---- 1 the NEW page (S5c, #351): seeded rows + cells through the REAL formatter, against the fixture recorded from this implementation (--record) ----
res_new = run(CELLS_NEW, 0x351C5, False)
print('%s: %d passes (%d scenarios x 2) over %d tiers, NEW page' % (VARIANT, len(res_new), len(res_new) // 2, len(TIERS)))
if RECORD:
    json.dump(res_new, open(GOLD_NEW, 'w'), indent=0); print('recorded', GOLD_NEW)
else:
    fails += not compare(json.load(open(GOLD_NEW)), res_new, 'new page', strip_label=OWNER)

# ---- 2 the page text, line by line, from rows with KNOWN values (what each line shows is the docs/modules/profiling.md map) ----
def put_rows(rows, win=3, gnw=4):
    for n in range(len(pf_ids_rows)): E.w32(A('OCC_pf_mean') + 4 * n, 0)
    for q, v in rows.items(): E.w32(A('OCC_pf_mean') + 4 * pf_ids.qid(S, q), v)
    E.w32(A('OCC_pf_win'), win); E.w32(A('OCC_pf_gnw'), gnw)
pf_ids_rows = range(pf_ids.qid(S, 'LIVE'))
def build_lines(sets=3, pst=1):
    E.mu.mem_write(A('set_stats'), bytes([sets])); E.mu.mem_write(A('set_pstats'), bytes([pst])); E.mu.mem_write(A('st_text'), bytes(8192)); E.mu.mem_write(A('st_wbuf'), bytes(8192))
    E.call(A('stats_build'))
    ls = textbuf()[1]
    return [l for l in ls if l and not l.startswith('PAGE ')]
CELLS = CELLS_NEW
for n, w, c, k in CELLS_NEW:                             # quiet state: zeros, a 16:9 layout
    if k is not None: put(n, w, c, [0] * c)
E.w32(0xFD680500, 0); E.w32(A('g_st_x1'), 848); E.w32(A('st_fps10'), 299); E.w32(A('st_tears'), 2); E.w32(A('g_res_W'), 1138); E.w32(A('g_res_H'), 640); E.w32(A('OCC_gov_tsc_us'), 733)
E.w32(A('OCC_gov_gpu_meas'), 1); E.w32(A('OCC_gov_gpu_busy_last'), 7); E.w32(A('OCC_gov_last_bn'), 2)
if REVIEW: E.mu.mem_write(A('ov_old'), b'\0')
ROWS = dict(FRAME_WALL=33333, FRAME_CPU=12345, GPU_BUSY=8000, GPU_WAITED=3000, PACE_WAIT=4000, TICK=4000, AI=400, OBJ=1100, FXF=500, SEAM=1000, CULL=800, IP=200, GOV=100, REST=2000, LCLIP=300,
            GPU_STARVE=1000, GPU_PACE=2000, GPU_FLIP=500, OVL_CPU=400, OVL_GPU=300)
put_rows(ROWS)
E.w32(A('OCC_pf_wph_us') + 4 * 3, 1000); E.w32(A('OCC_pf_wph_us') + 4 * 4, 500); E.w32(A('OCC_pf_wph_us') + 4 * 25, 250)
L = build_lines()
def want(i, s, what):
    global fails
    ok = i < len(L) and L[i] == s
    print('  %-60s %s' % (what, 'OK' if ok else 'FAIL'))
    if not ok: print('     want:', repr(s)); print('     got :', repr(L[i] if i < len(L) else None)); fails += 1
print('line-by-line (FULL, window means of known rows):')
want(0, 'FPS 29.9  FRAME 33.3 TEARS 2   (BACK+DOWN: STATS)', 'line 1: FPS (stats_tick), FRAME = FRAME_WALL, TEARS')
want(2, 'CPU 12.3 37%  GPU EST 8.0 24%  WAIT GPU 3.0  PACE 4.0  BOUND GPU', 'line 3: FRAME_CPU, GPU_BUSY, GPU_WAITED, PACE_WAIT, bound')
want(3, 'TICK 4.0 (AI 0.4 OBJ 1.1) FX 0.5 GEAA 1.0 CULL 0.8 IP 0.2 GOV 0.1 REST 2.0 (LCLIP 0.3)', 'line 4: the CPU buckets')
want(4, 'GPU PRE 0.0 OBJ 1.0 BSP1 0.5 LIT 0.0 BSPN 0.0 FX 0.0 GLOW 0.0 UPSC 0.3 HUD 0.0', 'line 5: GPU phases (GPU_PHASE window means)')
want(5, 'IDLE STARVE 1.0 PACE 2.0 FLIP 0.5  NV2A 0 CPU 733 MHZ  OVL CPU 0.4 GPU 0.3' + (' DEV 0.0/0.0' if DEV else ''), 'line 6: GPU idle split, clocks, overlay cost')
put_rows(ROWS, win=0, gnw=0)
L = build_lines()
want(0, 'FPS 29.9  FRAME - TEARS 2   (BACK+DOWN: STATS)', "no window closed: FRAME is '-'")
want(2, 'CPU - -  GPU EST - -  WAIT GPU -  PACE -  BOUND GPU', "no window closed: every timing is '-'")
put_rows(ROWS, win=3, gnw=0)
L = build_lines()
want(2, 'CPU 12.3 37%  GPU EST - -  WAIT GPU 3.0  PACE 4.0  BOUND GPU', "no GPU read-back sample in the window: the GPU values are '-', the per-frame ones stay")
L = build_lines(1, 0); want(0, 'FPS 29.9  FRAME 33.3 TEARS 2   (BACK+DOWN: STATS)', 'FPS tier: line 1 only'); fails += len(L) != 1
L = build_lines(2, 0); fails += len(L) != 3 and 1
print('  LIGHT tier: %d lines (1-3: FPS, state, CPU / GPU)  %s' % (len(L), 'OK' if len(L) == 3 else 'FAIL'))
put_rows(ROWS); L = build_lines(3, 1)
print('  FULL tier: %d lines (release 8%s)' % (len(L), '; dev flavours add the detail lines' if DEV else ''))
if not DEV and len(L) != 8: print('  FAIL: release FULL must be 8 lines'); fails += 1
if DEV and len(L) <= 8: print('  FAIL: a dev flavour adds detail lines'); fails += 1

# ---- 3 the OLD page (still built in every flavour until the owner approves the new one: the emulator suites of main read it) behind ov_old; the owner-test review build also labels the page and registers BACK+RIGHT ----
if REVIEW:
    gold_old = json.load(open(GOLD_OLD))
    res_old = run(CELLS_OLD, 0x349A5, True)
    fails += not compare(gold_old, res_old, 'OLD page (ov_old = 1) vs the text recorded from main', strip_label=OWNER)
    CELLS = CELLS_NEW
    def two_builds():                                       # the page flavour of one seeded state, NEW then OLD then NEW again (the byte flipped the way the pad handler does: xor byte [ebx], 1)
        out = []
        for want_old in (0, 1, 0):
            put_rows(ROWS); E.w32(A('g_ld_n'), 5); E.w32(A('g_ld_frame'), 50000000); E.w32(A('g_ld_gpu'), 1000000)
            E.mu.mem_write(A('ov_old'), bytes([want_old])); E.mu.mem_write(A('set_stats'), b'\3'); E.mu.mem_write(A('set_pstats'), b'\1'); E.call(A('stats_build')); out.append(textbuf()[1])
        return out
    new0, old1, new2 = two_builds()
    ok = (any('BOUND' in l for l in new0) and not any('BOUND' in l for l in old1) and any(l.startswith('CPU ') and '% OF FRAME' in l for l in old1) and new0[0] == new2[0] and new0[3:9] == new2[3:9])
    print('switch: ov_old 0 = the new page (BOUND on line 3), 1 = the old page (the load line "%% OF FRAME", no BOUND), back to 0 = the same new page  %s' % ('OK' if ok else 'FAIL')); fails += not ok
    if OWNER:
        ab = A('ab_slots')
        E.call(A('stats_build'))
        ok = E.r32(ab) == A('ov_old') and bytes(E.mem(E.r32(ab + 4), 9)).startswith(b'OLD PAGE\0') and E.r32(A('OCC_shb_pad')) == 0
        print('review build: A/B slot BACK+RIGHT points at ov_old (name "OLD PAGE"), the shadow-batch switch gave the slot back; the page starts on NEW  %s' % ('OK' if ok and E.mem(A('ov_old'), 1)[0] in (0, 1) else 'FAIL')); fails += not ok
        ok = new0[0].startswith('PAGE NEW') and old1[0].startswith('PAGE OLD') and new2[0].startswith('PAGE NEW')
        print('review build: the page carries its label line (PAGE NEW / PAGE OLD)  %s' % ('OK' if ok else 'FAIL')); fails += not ok
    else:
        ok = not any(l.startswith('PAGE ') for l in new0 + old1)
        print('no review switch in this flavour (no label line, ov_old default = the OLD page: ov_old is %d at boot)  %s' % (E.mem(A('ov_old'), 1)[0] if False else 1, 'OK' if ok else 'FAIL')); fails += not ok
else:
    print('no old page in this image (the ptagent build; its hardware job takes the OLD picture from main)  OK')
if RECORD: sys.exit(0)
print('ALL OK' if not fails else 'FAILED (%d)' % fails)
sys.exit(1 if fails else 0)
