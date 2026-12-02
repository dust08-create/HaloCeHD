#!/usr/bin/env python3
"""test_s291.py - #291 (#218 S0): the node-matrix consumer counters are dev-only and the job reads them the way the firmware writes them.
1. TELEM-only: every raw use of the counters' identifiers (s291_*, S9_*, S9X_*) outside src/helpers.h's block and src/dev/s291.c sits inside a branch that only a TELEM build
   compiles; the S291_* macros the sites use are defined empty in the #else of helpers.h; s291.c is included once, by telem.c, and nowhere else.
   (The release byte delta is the build's own number: tools/build_all.py reports 0 for release and playtest, on the ticket.)
2. Layout: the job's S9 / S9X name lists are the enums of helpers.h in the same order (the row format is S9_N scopes + S9X_N counts), s291.c's row length uses them.
3. The job's analysis (parse / stats / derived / table) runs for real over rows packed in the firmware's layout, with known values.
Plain unittest."""
import re, struct, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools' / 'measure')); sys.path.insert(0, str(ROOT / 'tools'))
import s0_291_job as J

RAW = re.compile(r'\b(s291_[a-z0-9_]+|S9X?_[A-Z0-9]+)\b')


def branches(lines):
    """yield (line_no, line, telem_only) for a C file: telem_only = an enclosing #if branch is compiled only when TELEM is defined"""
    stack = []                                      # (positive_only_in_if_branch, negative_only_in_else_branch, in_else)
    for no, line in enumerate(lines, 1):
        m = re.match(r'\s*#\s*(ifdef|ifndef|if|elif|else|endif)\b(.*)', line)
        if m:
            kw, rest = m.group(1), m.group(2).strip()
            if kw in ('if', 'ifdef', 'ifndef'):
                pos = neg = False
                if kw == 'ifdef' and rest == 'TELEM': pos = True
                elif kw == 'ifndef' and rest == 'TELEM': neg = True
                elif kw == 'if':
                    e = re.sub(r'/\*.*?\*/', '', rest).strip()
                    if '||' not in e and re.match(r'^(defined\s*\(\s*TELEM\s*\)|defined\s+TELEM)\b', e): pos = True
                    elif e in ('!defined(TELEM)', '! defined(TELEM)'): neg = True
                stack.append([pos, neg, False])
            elif kw == 'elif': stack[-1] = [False, False, True]
            elif kw == 'else': stack[-1][2] = True
            elif kw == 'endif': stack.pop()
            continue
        only = any((pos and not els) or (neg and els) for pos, neg, els in stack)
        yield no, line, only


class TelemOnly(unittest.TestCase):
    def test_raw_identifiers_only_in_telem_branches(self):
        bad = []
        for p in sorted((ROOT / 'src').rglob('*')):
            if p.suffix not in ('.c', '.h') or p.name in ('helpers.h', 's291.c'): continue
            text = p.read_text(errors='replace')
            if not RAW.search(text): continue
            for no, line, only in branches(text.splitlines()):
                code = re.sub(r'S291_[A-Z0-9]+\([^()]*\)', '', re.sub(r'/\*.*?\*/', '', line))   # (the macros are empty without TELEM: their arguments vanish)
                if RAW.search(code) and not only: bad.append('%s:%d: %s' % (p.relative_to(ROOT), no, line.strip()))
        self.assertEqual(bad, [], 'raw s291_ / S9_ uses outside a TELEM-only branch:\n' + '\n'.join(bad))

    def test_sites_exist(self):
        """the sites are really instrumented (a test that passes on an empty change proves nothing)"""
        want = {'src/interp.c': ('S9_IPT', 'S9_IPB', 'S9_IPE'), 'src/tick.c': ('S9_NMPRE', 'S9_NMPOST'), 'src/occ_objects.c': ('S9_CVP', 'S9_CVSQ'),
                'src/seam_skin.c': ('S9_KSET', 'S9_PROJ', 'S9_FACEX')}
        for f, ids in want.items():
            t = (ROOT / f).read_text()
            for i in ids: self.assertIn(i, t, '%s lacks %s' % (f, i))

    def test_helpers_block_is_telem_only_with_empty_fallbacks(self):
        h = (ROOT / 'src/helpers.h').read_text().splitlines()
        defs = {}                                   # macro -> telem_only
        for no, line, only in branches(h):
            m = re.match(r'\s*#\s*define\s+(S291_[A-Z0-9]+)\b', line)
            if m: defs.setdefault(m.group(1), []).append(only)
            if re.match(r'^(u32|u8|struct|enum)\b.*\b(s291_|S9_)', line.strip()) and not only: self.fail('helpers.h:%d defines a counter outside the TELEM branch: %s' % (no, line.strip()))
        for name, flags in defs.items():
            self.assertEqual(sorted(flags), [False, True], '%s must be defined once for TELEM and once empty for the others' % name)
        for line in h:
            m = re.match(r'#define (S291_[A-Z0-9]+)\(.*\)\s*(.*)$', line)
        empties = [l for l in h if re.match(r'#define S291_[A-Z0-9]+\([^)]*\)\s*(do \{ (\(void\)\(t0\); )?\} while \(0\))?$', l.strip()) or re.match(r'#define S291_T0\(\) 0u', l.strip())]
        self.assertGreaterEqual(len(empties), 6)

    def test_one_include_from_telem_c(self):
        users = [str(p.relative_to(ROOT)) for p in (ROOT / 'src').rglob('*') if p.suffix in ('.c', '.h', '.asm') and re.search(r'#\s*include\s+"([^"]*/)?s291\.c"', p.read_text(errors='replace'))]
        self.assertEqual(users, ['src/dev/telem.c'])
        self.assertTrue((ROOT / 'src/dev/telem.c').read_text().lstrip().split('\n', 20)[0:20] and '#ifdef TELEM' in (ROOT / 'src/dev/telem.c').read_text()[:4000])


def enum_names(text, first):
    m = re.search(r'enum \{\s*(%s\b.*?)\};' % first, text, re.S)
    return [re.match(r'(\w+)', x.strip()).group(1) for x in m.group(1).split(',') if x.strip() and not x.strip().startswith('/*')]


class Layout(unittest.TestCase):
    def test_job_lists_are_the_enums(self):
        h = (ROOT / 'src/helpers.h').read_text()
        s9 = [n[3:] for n in enum_names(h, 'S9_NMPRE') if n != 'S9_N']; s9x = [n[4:] for n in enum_names(h, 'S9X_NOGRAPH') if n != 'S9X_N']
        self.assertEqual(J.S9, s9); self.assertEqual(J.S9X, s9x)
        c = (ROOT / 'src/dev/s291.c').read_text()
        self.assertIn('#define S9_REC (2u + 2u * S9_N + S9X_N)', c)
        self.assertEqual(J.REC, 2 + 2 * len(s9) + len(s9x))


def pack(frames):
    """frames: list of (present, tsc, {S9 name: (n, cyc)}, {S9X name: v}) -> the firmware's rows"""
    out = b''
    for pres, tsc, sc, xs in frames:
        w = [pres, tsc] + [sc.get(k, (0, 0))[0] for k in J.S9] + [sc.get(k, (0, 0))[1] for k in J.S9] + [xs.get(k, 0) for k in J.S9X]
        out += struct.pack('<%dI' % J.REC, *w)
    return out


class Analysis(unittest.TestCase):
    TPU = 1000.0                                    # cycles per us

    def frames(self):
        fr = []
        for i in range(100):                        # 100 frames: constant but for one slow frame
            slow = 5 if i == 99 else 1
            sc = {'NMPRE': (50, 50 * 200 * slow + 50 * 30), 'NMC': (10, 10 * 1000), 'NMPOST': (10, 10 * 100), 'IPT': (1, 20000), 'IPB': (1, 60000),
                  'CVSQ': (4, 8000), 'KSET': (6, 90000), 'S7E': (3, 15000)}
            xs = {'IPNODES': 400, 'IPSTN': 300, 'IPVIS': 40, 'IPST': 25, 'IPNG': 30, 'IPCMP': 40, 'IPBAD': 0, 'SDNODES': 100, 'SDHITF': 50, 'SDHITL': 20, 'SDCALL': 6, 'SDSAME': 3, 'CVSQN': 12}
            fr.append((i, 16_000_000, sc, xs))
        return fr

    def test_parse_roundtrip(self):
        rows = J.parse(pack(self.frames()), 100)
        self.assertEqual(len(rows), 100); self.assertEqual(rows[3]['n']['NMPRE'], 50); self.assertEqual(rows[3]['c']['KSET'], 90000); self.assertEqual(rows[3]['x']['IPSTN'], 300)
        self.assertEqual(rows[99]['c']['NMPRE'], 50 * 200 * 5 + 50 * 30)

    def test_stats_and_derived(self):
        rows = J.parse(pack(self.frames()), 100); st = J.stats(rows, self.TPU, cal=40)
        self.assertEqual(st['KSET']['calls_p50'], 6); self.assertAlmostEqual(st['KSET']['us_p50'], 90.0)
        self.assertAlmostEqual(st['KSET']['net_p50'], (90000 - 6 * 40) / 1000.0)          # scope overhead removed
        self.assertAlmostEqual(st['NMC']['net_p50'], 10.0)                                 # the asm-timed computation: nothing to subtract
        self.assertGreater(st['NMPRE']['us_p99'], st['NMPRE']['us_p50'])                   # the slow frame shows in p99 only
        self.assertAlmostEqual(st['frame_us']['p50'], 16000.0)
        d = J.derived(st)
        self.assertAlmostEqual(d['a3_static_node_share'], 0.75); self.assertAlmostEqual(d['a2_hit_full'], 0.5); self.assertAlmostEqual(d['a2_hit_last'], 0.2); self.assertAlmostEqual(d['a2_same_key'], 0.5)
        self.assertAlmostEqual(d['S3_ms'], (20.0 - 40 / 1000.0 + 60.0 - 40 / 1000.0) * 0.75 / 1000.0, places=6)
        self.assertEqual(d['verdict']['S3'], 'smaller')                                    # 0.06 ms < 0.1 ms
        self.assertEqual(d['verdict']['S1'], 'smaller')

    def test_stock_factor_and_region_clock(self):
        rows = J.parse(pack(self.frames()), 100); st = J.stats(rows, self.TPU, cal=0, f=1.91, nmc_div=1.91)
        self.assertAlmostEqual(st['NMC']['net_p50'], 10.0 / 1.91)                         # nmx_wrap's clock carried the burn: back to native
        self.assertAlmostEqual(st['NMC']['stock_p50'], 10.0)                              # ... and the stock estimate is the clock's own reading
        self.assertAlmostEqual(st['KSET']['stock_p50'], 90.0 * 1.91)
        self.assertAlmostEqual(st['KSET']['net_p50'], 90.0)

    def test_verdict_bands(self):
        rows = J.parse(pack([(i, 16_000_000, {'CVSQ': (1, 400_000), 'KSET': (1, 1_000_000), 'IPT': (1, 300_000), 'IPB': (1, 300_000)},
                             {'IPNODES': 10, 'IPSTN': 10, 'SDNODES': 10, 'SDHITF': 10}) for i in range(30)]), 30)
        st = J.stats(rows, self.TPU, cal=0); d = J.derived(st)
        self.assertEqual((d['verdict']['S1'], d['verdict']['S2'], d['verdict']['S3']), ('confirmed', 'larger', 'larger'))   # 0.4 / 1.0 / 0.6 ms vs E 0.2-0.7 / 0.1-0.3 / 0.1-0.5

    def test_table_prints(self):
        rows = J.parse(pack(self.frames()), 100); st = J.stats(rows, self.TPU, cal=40)
        txt = J.table('b30_battle', st, J.derived(st), {'cal': 40, 'calt': 90, 'set_fps': '01', 'hw_profile': {'hw_profile': 'stock'}})
        for needle in ('nm_wrap total', 'ip_tick', 'occ_part', 'SW_KSET', 'SK_PROJ', 'SK_FACEX', '0x7E530', 'A3', 'A2', 'SAVING BOUNDS'): self.assertIn(needle, txt)


if __name__ == '__main__':
    unittest.main()
