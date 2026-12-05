"""pf_ids.py - the quantity ids of src/pf_q.h for one build (the emulator tests index pf_cyc / pf_cnt / pf_us by them; #339).
Ids are dense per flavour: the rows at or below the build's tier (REL 0, PLAY 1, DEV 2, STUDY 3), counted from 1 in list order."""
import os, re
_Q = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src', 'pf_q.h')


def level(S):
    """the tier of a build from its symbols (S: the map's symbol table)"""
    return 3 if 'tt_tab' in S else 2 if 'tl_ipout' in S else 1 if 'dev_boot' in S else 0


def qid(S, name):
    ids, n, lvl = {}, 0, level(S)
    for m in re.finditer(r'^\s*X\((\w+),\s*(\w+),', open(_Q).read(), re.M):
        if {'REL': 0, 'PLAY': 1, 'DEV': 2, 'STUDY': 3}[m.group(2)] <= lvl:
            n += 1
            ids[m.group(1)] = n
    return ids[name]


def legacy(S, mapf=None):
    """S5b (#350): the stats page's old asm cells (g_gt_us, g_ld_slp, g_tear_cnt ...) are rows of the profiling module now (src/pf.c pf_ps / pf_pn / pf_cyc / pf_cnt / pf_us /
    pf_gph_*). Add the old names to S as the addresses of the cells that took over their meaning, so a test that seeds or reads a cell keeps its text:
      page sums (what the formatter reads and clears): g_gt_span g_gt_n g_gt_msp g_gt_per g_gt_nper g_gt_us g_gt_cpu g_ovl_cyc g_ovl_gus g_ovl_gn g_ld_slp_pg g_gm_last_us
      hook side (what the asm adds to): g_ld_slp (cycles of this frame), g_tear_cnt (events of this frame)
    mapf: the build's .map; its .syms (C globals as OCC_<name>) is read into S when missing."""
    if mapf:
        for _l in open(os.path.splitext(mapf)[0] + '.syms'):
            _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
            if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
    if 'g_gt_us' in S:                                   # a build from before S5b still has the asm cells under their old names (one cell is both the hook's and the page's)
        S.setdefault('g_ld_slp_pg', S['g_ld_slp']); S.setdefault('OCC_pf_gi_mean', S.get('OCC_fa_gi_mean', 0)); return S
    a = lambda n: S[n] if n in S else S['OCC_' + n]
    q = lambda n: 4 * qid(S, n)
    ps, pn, cy, us, cn = a('pf_ps'), a('pf_pn'), a('pf_cyc'), a('pf_us'), a('pf_cnt')
    S.update({'g_gt_us': a('pf_gph_us'), 'g_gt_cpu': a('pf_gph_cpu'), 'g_gt_span': ps + q('GPU_BUSY'), 'g_gt_n': pn + q('GPU_BUSY'), 'g_gt_msp': ps + q('GPU_SPAN'),
              'g_gt_per': ps + q('GPU_PERIOD'), 'g_gt_nper': pn + q('GPU_PERIOD'), 'g_ovl_cyc': ps + q('OVL_CPU'), 'g_ovl_gus': ps + q('OVL_GPU'), 'g_ovl_gn': pn + q('OVL_GPU'),
              'g_gm_last_us': us + q('MK'), 'g_ld_slp': cy + q('PACE_WAIT'), 'g_ld_slp_pg': ps + q('PACE_WAIT'), 'g_ld_vbl': ps + q('VBL_WAIT'), 'g_vw_cyc': ps + q('FLARE_WAIT'), 'g_tear_cnt': cn + q('TEAR'),
              'OCC_pf_gi_mean': a('pf_mean') + q('GPU_STARVE')})
    return S


def gt_block(S):
    """the cells the GPU lines restart, in the order of the old g_gt_us block (us[28], cpu[28], span, per, nper, n, msp): (address, dwords) pairs"""
    return [(S['g_gt_us'], 28), (S['g_gt_cpu'], 28), (S['g_gt_span'], 1), (S['g_gt_per'], 1), (S['g_gt_nper'], 1), (S['g_gt_n'], 1), (S['g_gt_msp'], 1)]
