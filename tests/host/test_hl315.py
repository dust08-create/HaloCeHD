#!/usr/bin/env python3
"""test_hl315.py - #315 (D-proc-108): the hot-loop profile is dev-only, laid out the way the host reads it, and its analysis / attribution do what the ticket says.
1. HLPROF-only (the H720_HL=1 build of telem / study): every raw use of the region identifiers (hl_*, HL_*, HLG_*) outside src/helpers.h's block and src/dev/hl315.c sits inside a branch only an HLPROF
   build compiles, or inside the arguments of an HL_* macro (empty without FLIGHTREC); hl315.c is included once, by telem.c, under #ifdef HLPROF (so release, ptagent and the plain telem / study: 0 bytes).
2. Every region has a scope site in the sources (a region nothing opens would be a silent hole in the table), and the C constants (HL_ROW, HL_SUM0 ...) are the ones the lib lays the block out with.
3. The analysis runs for real over blocks packed in the firmware's layout with known counters: CPI, events per 1k instructions (cycle-normalised across the rotating pairs), the gated
   leaves scaled and taken out of the parent, the verdict (memory / branch / math / other) for each kind of region.
4. The attribution: nm + line table + a histogram -> function, file:line, runs of lines, class; the line parser reads real `objdump --dwarf=decodedline` output (when gcc / objdump exist).
5. The job's per-scene analysis (sampling vs timers, overhead, self test) over a synthetic phase, with no console.
Plain unittest."""
import os, re, shutil, struct, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools' / 'measure')); sys.path.insert(0, str(ROOT / 'tools'))
import hl315_lib as L
import hl315_job as J
import hl315_lines as LN

RAW = re.compile(r'\b(hl_[a-z0-9_]+|HL_[A-Z0-9_]+|HLG_[A-Z]+)\b')
MACRO = re.compile(r'\bHL_(?:SCOPE_G|SCOPE|GATE)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)')


def branches(lines, macro='HLPROF'):
    """yield (line_no, line, only): only = an enclosing #if branch is compiled only when `macro` is defined"""
    stack = []
    for no, line in enumerate(lines, 1):
        m = re.match(r'\s*#\s*(ifdef|ifndef|if|elif|else|endif)\b(.*)', line)
        if m:
            kw, rest = m.group(1), m.group(2).strip()
            if kw in ('if', 'ifdef', 'ifndef'):
                pos = neg = False
                if kw == 'ifdef' and rest == macro: pos = True
                elif kw == 'ifndef' and rest == macro: neg = True
                stack.append([pos, neg, False])
            elif kw == 'elif': stack[-1] = [False, False, True]
            elif kw == 'else': stack[-1][2] = True
            elif kw == 'endif': stack.pop()
            continue
        yield no, line, any((pos and not els) or (neg and els) for pos, neg, els in stack)


class HlprofOnly(unittest.TestCase):
    def test_raw_identifiers_only_in_hlprof_branches(self):
        bad = []
        for p in sorted((ROOT / 'src').rglob('*')):
            if p.suffix not in ('.c', '.h') or p.name in ('helpers.h', 'hl315.c'): continue
            text = p.read_text(errors='replace')
            if not RAW.search(text): continue
            for no, line, only in branches(text.splitlines()):
                code = MACRO.sub('', re.sub(r'/\*.*?\*/', '', line))
                if RAW.search(code) and not only: bad.append('%s:%d: %s' % (p.relative_to(ROOT), no, line.strip()))
        self.assertEqual(bad, [], 'raw hl_ / HL_ uses outside an HLPROF-only branch:\n' + '\n'.join(bad))

    def test_macros_are_empty_without_hlprof_and_the_file_is_included_once(self):
        h = (ROOT / 'src' / 'helpers.h').read_text()
        blk = h[h.index('#ifdef HLPROF\nenum { HL_CV0'):]
        els = blk[blk.index('#else'):blk.index('#endif')]
        for m in ('HL_SCOPE(id)', 'HL_SCOPE_G(id, g)', 'HL_GATE(g) do { } while (0)'): self.assertIn(m, els)
        self.assertNotIn('hl_push', els)
        inc = [str(p.relative_to(ROOT)) for p in (ROOT / 'src').rglob('*.c') if re.search(r'#include\s+"(?:dev/)?hl315\.c"', p.read_text(errors='replace'))]
        self.assertEqual(inc, ['src/dev/telem.c'])
        t = (ROOT / 'src' / 'dev' / 'telem.c').read_text()
        self.assertRegex(t, r'#ifdef HLPROF\n#include "hl315\.c"[^\n]*\n#endif')
        self.assertRegex(t, r'#ifdef HLPROF\n    hl_frame\(\);[^\n]*\n#endif')
        c = (ROOT / 'src' / 'occ.c').read_text()
        self.assertIn('HL_SCOPE(HL_CV0 + (c))', c)


class Layout(unittest.TestCase):
    def test_every_region_has_a_site(self):
        sites = L.scope_sites(); names = L.region_names()
        missing = [n for i, n in sorted(names.items()) if n not in sites and n not in ('HL_CAL', 'HL_DEV', 'CV_NCAT', 'CV_HYB')]
        self.assertEqual(missing, [], 'regions no HL_SCOPE / CV_SCOPE opens: %s' % missing)
        for must in ('HL_TRIEX', 'HL_TRIEXR', 'HL_TRIPRE', 'HL_RAS', 'HL_G_RSEL', 'HL_G_SEXACT', 'CV_RANGES', 'CV_PART', 'CV_HIZ', 'CV_BSP'):
            self.assertTrue(sites.get(must), must)

    def test_constants_and_tables(self):
        self.assertEqual(L.ROWW, 3 + 2 * L.NG + 2 * L.NREG)
        self.assertEqual(L.WORDS, L.CAP * L.ROWW + L.NP * L.NREG * L.SW + L.NP + 4 * L.NP)
        self.assertEqual(len(L.events()), L.NP)
        self.assertEqual(len(L.gmask_default()), L.NG)
        self.assertTrue(all(e in L.EVNAME for pair in L.events() for e in pair), 'an event code the host cannot name')
        self.assertIn(0xC0, [p[1] for p in L.events()]); self.assertEqual(L.events()[5][0], 0xC1, 'FLOPS must be on PMC0 (counter 0 only)')
        self.assertEqual([i for _, i in L.leaves()], list(range(len(L.leaves()))))
        self.assertLess(L.CONST['HL_CAP'] * L.CONST['HL_ROW'] * 4, 1 << 20)
        h = (ROOT / 'src' / 'helpers.h').read_text()
        self.assertIn('hl_push(HL_DEV)', h); self.assertIn('if (s->t & 1u) hl_pop();', h); self.assertIn('struct dev_scope { u32 t, wait; };', h)      # (the struct stays 8 B: the gown DPC stub reserves it in asm)           # the ledger opens / closes its region
        self.assertLess(h.index('hl_push(u32 id);'), h.index('DEV_GR void dev_begin'))        # (declared before the ledger uses it)
        self.assertEqual(L.region_class('HL_DEV'), 'dev'); self.assertEqual(L.sample_class('helpers.h', 'dev_end'), 'dev'); self.assertEqual(L.sample_class('hl315.c', 'hl_push'), 'hl')
        self.assertEqual(L.CV['CV_NCAT'], 22); self.assertLessEqual(L.CV['CV_NCAT'], L.HL['HL_TRIPRE'])

    def test_block_roundtrip(self):
        rows = [{'present': i, 't': 1000 + i, 'pair': i % L.NP, 'gc': [i, 2, 3, 4], 'gs': [1, 1, 1, 0], 'n': [(i + k) % 7 for k in range(L.NREG)], 'c': [i * 10 + k for k in range(L.NREG)]} for i in range(5)]
        sums = [[{'n': q + r, 'c': (q << 33) + r, 'p0': 5 * q + r, 'p1': (1 << 34) + q} for r in range(L.NREG)] for q in range(L.NP)]
        st = [[q, q + 1, q + 2, q + 3] for q in range(L.NP)]; pf = list(range(L.NP))
        r2, s2, pf2, st2 = L.parse_block(L.pack_block(rows, sums, pf, st), 5)
        self.assertEqual(r2, rows); self.assertEqual(s2, sums); self.assertEqual(pf2, pf); self.assertEqual(st2, st)


def synth(per_region, nf=220, tpu=733.0, scale_gate=None):
    """a block where every frame calls region i `n` times for `c` cycles; per_region = {name: dict(n, c, rates={event: per cycle}, leaf_parent=(parent name, cycles))}.
    The event pairs rotate over the frames; each pair's sums carry rate x cycles for its two events (INST from the PMC1 of the pairs that have it)."""
    ev = L.events(); ids = {k: v for k, v in L.HL.items()}
    ids.update({k: L.HL['HL_CV0'] + v for k, v in L.CV.items()})
    rows = []; sums = [[{'n': 0, 'c': 0, 'p0': 0, 'p1': 0} for _ in range(L.NREG)] for _ in range(L.NP)]; pf = [0] * L.NP
    for f in range(nf):
        q = f % L.NP; row = {'present': f, 't': int(16667 * tpu), 'pair': q, 'gc': [0] * L.NG, 'gs': [0] * L.NG, 'n': [0] * L.NREG, 'c': [0] * L.NREG}
        if scale_gate:
            for g, (gc, gs) in scale_gate.items(): row['gc'][g] = gc; row['gs'][g] = gs
        pf[q] += 1
        for name, d in per_region.items():
            i = ids[name]; row['n'][i] = d['n']; row['c'][i] = d['c']
            s = sums[q][i]; s['n'] += d['n']; s['c'] += d['c']
            s['p0'] += int(d['rates'].get(ev[q][0], 0.0) * d['c']); s['p1'] += int(d['rates'].get(ev[q][1], 0.0) * d['c'])
        rows.append(row)
    return rows, sums, pf


INST, DCU, L2, BUS, STALL, BRM, BRI, FLOPS, KNI, MMX, MIS, DMR, DMO = 0xC0, 0x45, 0x24, 0x60, 0xA2, 0xC5, 0xC4, 0xC1, 0xD8, 0xCE, 0x05, 0x43, 0x48


class Analysis(unittest.TestCase):
    def run_one(self, rates, name='CV_PART', c=733 * 1000, n=10):
        rows, sums, pf = synth({name: {'n': n, 'c': c, 'rates': rates}})
        lcs = [[0] * (L.NREG + 1) for _ in range(8)]
        A = L.analyse(rows, sums, pf, lcs, 733.0)
        return A, A['regions'][L.HL['HL_CV0'] + L.CV[name]] if name.startswith('CV_') else A['regions'][L.HL[name]]

    def test_cpi_per1k_and_ms(self):
        A, d = self.run_one({INST: 0.5, DCU: 0.01, L2: 0.002, BUS: 0.05, BRM: 0.001, FLOPS: 0.05, DMO: 0.1, STALL: 0.2})
        self.assertAlmostEqual(d['ms_mean'], 1.0, places=3)                  # 733000 cycles at 733 cycles / us = 1 ms
        self.assertAlmostEqual(d['calls_pf'], 10.0)
        self.assertAlmostEqual(d['cpi'], 2.0, places=2)
        self.assertAlmostEqual(d['per1k'][DCU], 20.0, delta=0.3)             # 0.01 / 0.5 x 1000
        self.assertAlmostEqual(d['per1k'][L2], 4.0, delta=0.1)
        self.assertAlmostEqual(d['per1k'][BRM], 2.0, delta=0.1)
        self.assertAlmostEqual(A['class_ms']['culler'], 1.0, places=3); self.assertEqual(A['class_ms']['geaa'], 0.0)

    def test_verdicts(self):
        base = {INST: 0.5, STALL: 0.2}
        _, d = self.run_one({**base, DMO: 0.6, BRM: 0.0005}); self.assertEqual(d['verdict'], 'memory', d['why'])
        _, d = self.run_one({**base, DMO: 0.05, BRM: 0.02}); self.assertEqual(d['verdict'], 'branch', d['why'])
        _, d = self.run_one({**base, DMO: 0.05, BRM: 0.001, FLOPS: 0.2, KNI: 0.05}); self.assertEqual(d['verdict'], 'math', d['why'])
        _, d = self.run_one({**base, DMO: 0.05, BRM: 0.001, FLOPS: 0.01}); self.assertEqual(d['verdict'], 'other', d['why'])
        _, d = self.run_one({DCU: 0.01}); self.assertEqual(d['verdict'], 'n/a')

    def test_geaa_class(self):
        A, d = self.run_one({INST: 0.5}, name='HL_G_RSEL', c=733 * 500)
        self.assertEqual(d['class'], 'geaa'); self.assertAlmostEqual(A['class_ms']['geaa'], 0.5, places=3)

    def test_gated_leaf_scaled_and_taken_out_of_the_parent(self):
        # CV_RANGES holds 1.0 ms of which the 1-in-8 measured TRIPRE calls were 0.05 ms (their time is NOT in the parent's cycles: they paused it) and the 7 unmeasured
        # calls took 7 x 0.05 ms = 0.35 ms that sit inside the parent: after the correction TRIPRE = 0.4 ms, CV_RANGES = 1.0 - 0.35 = 0.65 ms
        ranges = {'n': 1, 'c': 733 * 1000 - 733 * 50 * 0 , 'rates': {INST: 0.5}}
        pre = {'n': 3, 'c': 733 * 50, 'rates': {INST: 0.5}}
        rows, sums, pf = synth({'CV_RANGES': ranges, 'HL_TRIPRE': pre}, scale_gate={0: (24, 3)})
        idx = [i for n, i in L.leaves() if n == 'HL_TRIPRE'][0]
        lcs = [[0] * (L.NREG + 1) for _ in range(8)]; lcs[idx][L.HL['HL_CV0'] + L.CV['CV_RANGES']] = 733 * 50 * len(rows)
        A = L.analyse(rows, sums, pf, lcs, 733.0)
        self.assertAlmostEqual(A['scale'][0], 8.0)
        self.assertAlmostEqual(A['regions'][L.HL['HL_TRIPRE']]['ms_mean'], 0.4, places=3)
        self.assertAlmostEqual(A['regions'][L.HL['HL_CV0'] + L.CV['CV_RANGES']]['ms_mean'], 1.0 - 0.35, places=3)


class Attribution(unittest.TestCase):
    NM = '003d2000 t fa_pre\n003d2100 T occ_cull_ranges\n003d2400 t tri_exact\n003d2800 T sem_select\n'
    LINES = ('003d2000 occ.c 10\n003d2100 occ_cull.c 200\n003d2110 occ_cull.c 201\n003d2120 helpers.h 33\n003d2130 occ_cull.c 202\n003d2400 occ_cull.c 90\n'
             '003d2410 occ_cull.c 140\n003d2420 occ_cull.c 141\n003d2800 seam_model.c 2000\n003d2810 seam_model.c 2001\n003d2830 seam_model.c 2100\n')

    def at(self): return L.Attr(L.parse_nm(self.NM), L.parse_lines_tsv(self.LINES))

    def test_function_line_run_and_class(self):
        at = self.at(); lo, hi = at.text_range()
        self.assertEqual(lo, 0x3D2000); self.assertEqual(at.func(0x3D2415), 'tri_exact'); self.assertEqual(at.line(0x3D2415), ('occ_cull.c', 140))
        self.assertEqual(at.ffile['occ_cull_ranges'], 'occ_cull.c')                    # a header line (helpers.h) does not make the function a helpers.h one
        hist = [0] * (0x900 >> 3)
        for a, n in ((0x3D2415, 50), (0x3D2421, 30), (0x3D2105, 5), (0x3D2812, 20), (0x3D2840, 7)): hist[(a - 0x3D2000) >> 3] += n
        r = L.attribute(hist, 0x3D2000, 3, at)
        self.assertEqual(r['total'], 112)
        self.assertEqual(r['by_class'], {'culler': 85, 'geaa': 27})
        g = r['groups'][0]; self.assertEqual((g['func'], g['file'], g['lo'], g['hi'], g['n']), ('tri_exact', 'occ_cull.c', 140, 141, 80))   # the two lines are one run
        self.assertEqual(r['by_func']['sem_select'], 27); self.assertEqual(r['by_line']['occ_cull.c:140'], 50)

    def test_objdump_output_is_parsed(self):
        gcc, od = shutil.which('gcc'), shutil.which('objdump')
        if not (gcc and od): self.skipTest('gcc / objdump missing')
        d = tempfile.mkdtemp(prefix='hl315t-')
        try:
            src = Path(d) / 'a.c'; src.write_text('int f(int *p, int n)\n{\n    int s = 0, i;\n    for (i = 0; i < n; i++)\n        s += p[i];\n    return s;\n}\n')
            o = str(Path(d) / 'a.o')
            r = subprocess.run([gcc, '-m32', '-ffreestanding', '-O1', '-g1', '-c', str(src), '-o', o], capture_output=True, text=True)
            if r.returncode: self.skipTest('no 32-bit compile: ' + r.stderr[:100])
            dump = subprocess.run([od, '--dwarf=decodedline', o], capture_output=True, text=True).stdout
        finally: shutil.rmtree(d, ignore_errors=True)
        rows = L.parse_lines(dump)
        self.assertTrue(rows and all(f == 'a.c' for _, f, _ in rows), rows[:3])
        self.assertIn(5, [l for _, _, l in rows])
        tsv = LN.lines_tsv(dump); self.assertEqual(L.parse_lines_tsv(tsv), rows)

    def test_lines_tool_pieces(self):
        self.assertEqual(LN.defines_of({'flags': {'flavour': 'telem'}}), ['TELEM', 'FLIGHTREC'])
        os.environ['H720_HL'] = '1'
        try:
            self.assertEqual(LN.defines_of({'flags': {'flavour': 'telem'}}), ['TELEM', 'FLIGHTREC', 'HLPROF'])
            self.assertEqual(LN.defines_of({'flags': {'flavour': 'ptagent'}}), ['TELEM', 'PLAYTEST', 'PTAGENT'])
        finally: del os.environ['H720_HL']
        self.assertEqual(LN.defines_of({'flags': {'flavour': 'study', 'guard': True}}), ['TELEM', 'FLIGHTREC', 'TICKSTUDY', 'GUARD'])
        self.assertEqual(LN.nm_rows(self.NM)[1], ('003d2100', 'occ_cull_ranges'))
        from_build = {'telem': ['TELEM', 'FLIGHTREC'], 'study': ['TELEM', 'FLIGHTREC', 'TICKSTUDY'], 'ptagent': ['TELEM', 'PLAYTEST', 'PTAGENT'], 'playtest': ['PLAYTEST'], 'release': []}
        self.assertEqual(LN.DEFS, from_build)                                          # = flavour.rs c_defines
        rs = (ROOT / 'gate' / 'crates' / 'build' / 'src' / 'flavour.rs').read_text()
        self.assertIn('vec!["TELEM", "FLIGHTREC"]', rs); self.assertIn('vec!["TELEM", "PLAYTEST", "PTAGENT"]', rs)
        self.assertIn('H720_HL', rs); self.assertIn('d.push("HLPROF".into())', rs); self.assertIn('("telem", 0xB_A000), ("study", 0xB_C000)', rs)   # opt-in: the default caves are main's


class SceneAnalysis(unittest.TestCase):
    def test_job_tables_over_a_synthetic_phase(self):
        at = Attribution().at()
        # timers: culler 2.0 ms/frame (CV_PART), geaa 1.0 ms/frame (sem_select), 60 frames per second of 16.667 ms
        rows, sums, pf = synth({'CV_PART': {'n': 100, 'c': 733 * 2000, 'rates': {INST: 0.5, DMO: 0.1}}, 'HL_G_RSEL': {'n': 200, 'c': 733 * 1000, 'rates': {INST: 0.4, DMO: 0.5}}})
        hl = L.pack_block(rows, sums, pf, [[1000, 1000, 16384, 100]] * L.NP)
        # samples: 1 kHz for 10 s; culler 20 % (=2.0 ms x 60 / s ... 120 ms/s = 12 %), here: culler 12 %, geaa 6 % of the samples, the rest stock
        hn = 10000; ch = [0] * 288
        ch[(0x3D2415 - 0x3D2000) >> 3] = int(hn * 0.12); ch[(0x3D2812 - 0x3D2000) >> 3] = int(hn * 0.06)
        nb = 100; hist = [0] * (nb + 5); hist[nb] = int(hn * 0.18); hist[nb + 2] = int(hn * 0.3)
        res = {'nf': len(rows), 'tsc_per_us': 733.0, 'lcs': [[0] * (L.NREG + 1) for _ in range(8)], 'cave_hist': {'lo': 0x3D2000, 'csh': 3}, 'nb': nb, 'hn': hn, 'gmask': [7, 7, 7, 0],
               'calw': 250, 'calv': 120, 'bad': 0, 'ovf': 0, 'clock_hz': 1000.0, 'seconds': 10.0}
        txt, ex = J.analyse_scene('t', res, hl, struct.pack('<%dI' % len(ch), *ch), struct.pack('<%dI' % len(hist), *hist), at)
        self.assertAlmostEqual(ex['class_ms']['culler'], 2.0, places=2); self.assertAlmostEqual(ex['class_ms']['geaa'], 1.0, places=2)
        a = ex['agree']
        self.assertAlmostEqual(a['culler']['s_ms_per_s'], 120.0, places=0)
        self.assertAlmostEqual(a['culler']['timer_ms_per_s'], 2.0 * len(rows) / (len(rows) * 16667 / 1e6), delta=2.0)     # ~120 ms per second
        self.assertTrue(0.95 < a['both']['ratio'] < 1.05, a['both'])
        self.assertIn('the 15 % rule (culler + GEAA): MET', txt); self.assertIn('CV_PART', txt); self.assertIn('HL_G_RSEL', txt)
        self.assertIn('occ_cull.c:140-140', txt); self.assertIn('tri_exact', txt)
        self.assertIn('timer overhead: 250 cycles per scope pair', txt)
        self.assertIn('pair  0  DCU_LINES_IN', txt)
        self.assertEqual(ex['sampling']['cave_c'], int(hn * 0.18))


if __name__ == '__main__':
    unittest.main()
