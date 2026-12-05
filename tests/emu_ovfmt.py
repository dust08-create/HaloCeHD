#!/usr/bin/env python3
"""Stats overlay text: the formatter moved from 61_stats.asm to src/pf_ov.c (#349, S5a of #342) must produce the SAME text, byte for byte.
usage: emu_ovfmt.py build.xbe build.map            check against tests/fixtures/ovfmt_<variant>.json
       emu_ovfmt.py build.xbe build.map --record   write that file (run it on the ORIGINAL formatter: origin/main c7236b62, one build per variant)
The variants (one text each): release, playtest (HANGG: DEV + ATTR), telem (+ the debug tags; study and ptagent run the telem file).
A scenario = a flavour tier (set_stats 0 OFF / 1 FPS / 2 LIGHT / 3 FULL + set_pstats, and OFF + PERF) and a seeded random input set: every asm- and C-owned
source the formatter reads (clocks, sums, counters, AA / GEAA / governor / culler state, the layout width ...), zeros and wrap-around values included. Each
scenario runs the REAL stats_build (the asm entry; in the C formatter build it calls pf_ov_build) twice (the second pass has the sums cleared by the first,
and seam_runs may not have advanced). Recorded per pass: the whole 4096-wchar text buffer (sha256, plus the decoded lines up to the end for a readable diff)
and every cell the formatter clears or reads afterwards (sha256). Not a stub: the build's own code runs on the build's own data."""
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
GOLD = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'ovfmt_%s.json' % VARIANT)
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
    ('g_gt_us', 4, 28, 'u'), ('g_gt_cpu', 4, 28, 'u'), ('g_gt_frames', 4, 1, 'u'), ('g_tsc_per_us', 4, 1, (0, 733, 733, 1400, 1400)),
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
res = []
r = Rng(0x349A5)
for sets, pst in TIERS:
    for sc in range(PER_TIER):
        for n, w, c, k in CELLS:
            if k is None: continue
            put(n, w, c, [val(r, k) for _ in range(c)])
        E.mu.mem_write(A('set_stats'), bytes([sets])); E.mu.mem_write(A('set_pstats'), bytes([pst]))
        E.w32(A('st_mmstats') + 4, r.pick((0, 32768, 16384, 65536))); E.w32(A('st_mmstats') + 8, r.next() % 40000)
        E.w32(0xFD680500, r.pick((0x00011C01, 0x00010E02, 0, 0x00FF1F07, r.next())))
        if sc % 4 == 0: E.mu.mem_write(A('st_text'), bytes(8192)); E.mu.mem_write(A('st_wbuf'), bytes(8192))
        passes = []
        for p in range(2):                               # pass 2: the first one cleared the sums; the AA 'advanced' flag may differ
            if p == 1 and sc % 2: E.w32(A('OCC_seam_runs'), E.r32(A('OCC_seam_runs')) + 1)
            E.call(A('stats_build'))
            h, lines = textbuf()
            passes.append({'tier': '%d%d' % (sets, pst), 'sc': sc, 'p': p, 'buf': h, 'state': state(), 'lines': lines})
        res += passes
if DUMP is not None: json.dump(DUMP, open(os.environ.get('OVFMT_DUMP'), 'w'))
print('%s: %d passes (%d scenarios x 2) over %d tiers' % (VARIANT, len(res), len(res) // 2, len(TIERS)))
if RECORD:
    json.dump(res, open(GOLD, 'w'), indent=0); print('recorded', GOLD); sys.exit(0)
gold = json.load(open(GOLD))
bad = [(g, x) for g, x in zip(gold, res) if g != x]
nlines = sum(len(x['lines']) for x in res); nwrap = sum(1 for x in res for l in x['lines'] if l.startswith('    '))
print('lines checked %d (wrapped continuation lines %d), non-empty texts %d' % (nlines, nwrap, sum(1 for x in res if len(x['lines']) > 1)))
if len(gold) != len(res) or bad:
    for g, x in bad[:3]:
        print('DIFF tier %s scenario %d pass %d: buf %s state %s' % (x['tier'], x['sc'], x['p'], g['buf'] == x['buf'], g['state'] == x['state']))
        for a, b in zip(g['lines'], x['lines']):
            if a != b: print('   main  :', repr(a)); print('   branch:', repr(b)); break
        else:
            if len(g['lines']) != len(x['lines']): print('   line count', len(g['lines']), len(x['lines']))
    print('FAIL: %d of %d passes differ from the recorded text of main' % (len(bad) + abs(len(gold) - len(res)), len(res))); sys.exit(1)
print('OK: all %d passes byte-identical to the text and state recorded from the original formatter' % len(res))
print('ALL OK')
