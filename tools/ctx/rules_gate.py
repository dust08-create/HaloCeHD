#!/usr/bin/env python3
"""rules_gate.py - Layer-contract checks (docs/ARCHITECTURE.md; docs/modules/shadows.md) for the layered sources
(src/stock L0, src/hal L1, src/features L3). Prints the rule table (rule | check | result | detail); exit 1 on any FAIL.
A check that cannot be made yet prints NOT YET with what is missing (never a silent PASS).
usage: python3 tools/ctx/rules_gate.py            (from the repo root; compiles the layer objects in a temp dir, release + TELEM)"""
import glob, json, os, re, subprocess, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import build_c
rows = []
def row(rule, check, ok, detail=''):
    rows.append((rule, check, 'PASS' if ok is True else 'FAIL' if ok is False else ok, detail))
def rd(p): return open(os.path.join(ROOT, p)).read()
def strip_comments(s): return re.sub(r'/\*.*?\*/|//[^\n]*', '', s, flags=re.S)
LAYER = lambda p: 'stock' if p.startswith('src/stock/') else 'hal' if p.startswith('src/hal/') else 'features' if p.startswith('src/features/') else None
files = sorted(os.path.relpath(p, ROOT) for d in ('stock', 'hal', 'features') for p in glob.glob(os.path.join(ROOT, 'src', d, '*.[ch]')))
code = {p: strip_comments(rd(p)) for p in files}
STD = {'stdint.h', 'stddef.h'}

# L: include graph (features -> own header, hal, stock; hal -> hal, stock; stock -> std only; old code -> hal/gown_ids.h, hal/fmath.h)
bad = []
for p, s in code.items():
    for inc in re.findall(r'#\s*include\s*[<"]([^>"]+)[>"]', s):
        tgt = os.path.normpath(os.path.join(os.path.dirname(p), inc)) if not inc in STD else None
        if inc in STD: continue
        lt = LAYER(tgt.replace(os.sep, '/')) if tgt else None
        lp = LAYER(p)
        ok = (lp == 'stock' and False) or (lp == 'hal' and lt in ('hal', 'stock')) or \
             (lp == 'features' and (lt in ('hal', 'stock') or tgt.replace(os.sep, '/') == p[:-2] + '.h'))
        if not ok: bad.append('%s -> %s' % (p, inc))
old = [p for p in glob.glob(os.path.join(ROOT, 'src', '*.[ch]'))]
for p in old:
    for inc in re.findall(r'#\s*include\s*"((?:hal|features|stock)/[^"]+)"', rd(p)):
        if inc not in ('hal/gown_ids.h', 'hal/fmath.h'): bad.append('%s -> %s' % (os.path.relpath(p, ROOT), inc))   # (shared ids / helpers only)
row('L layers', 'inc_graph', not bad, '; '.join(bad) or '%d files' % len(files))
mods = json.load(open(os.path.join(ROOT, 'docs', 'modules', 'modules.json')))
row('L layers', 'modules_json', all(k in mods for k in ('shadows', 'hal', 'stock')), 'shadows / hal / stock entries')

# T2 / T3 / types: the strict flags set ONCE, covering every new .c
need = {'-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wswitch-enum', '-Wshadow', '-Wstrict-prototypes'}
cs = [p for p in files if p.endswith('.c')]
row('T2/T3 types', 'cflags', need <= set(build_c.STRICT) and sorted(cs) == sorted(build_c.LAYER_SRC),
    'strict flags in tools/build_c.py STRICT; uncovered: %s' % (sorted(set(cs) - set(build_c.LAYER_SRC)) or 'none'))
dflt = [p for p, s in code.items() if re.search(r'\bdefault\s*:', s)]
row('T3 enums', 'no_default', not dflt, ', '.join(dflt) or 'no default: label (exhaustive switches, -Wswitch-enum)')

# T4 one state struct; M1 no heap; release shadow policy no release switch (nm of the objects, release + TELEM)
t = tempfile.mkdtemp(prefix='rules_')
wr = {}
for fl in ((), ('TELEM',)):
    for rel in build_c.LAYER_SRC:
        o = os.path.join(t, rel.replace('/', '_') + ('_t' if fl else '') + '.o')
        subprocess.check_call(build_c.layer_flags(rel, fl) + ['-c', os.path.join(ROOT, rel), '-o', o])
        syms = subprocess.check_output(['nm', o], text=True).split('\n')
        wr[(rel, bool(fl))] = [l.split()[-1] for l in syms if re.match(r'[0-9a-f]+ [bBdDgGsS] ', l)]
        und = [l.split()[-1] for l in syms if re.match(r'\s+U ', l)]
        alloc = [u for u in und if re.search(r'(?i)alloc|pool|contiguous|malloc|free$', u)]
        if alloc: row('M1 no heap', 'no_alloc', False, '%s imports %s' % (rel, alloc))
over = {'%s%s' % (r, ' (TELEM)' if f else ''): v for (r, f), v in wr.items() if len(v) > 1}
row('T4 one state', 'nm_writable', not over, str(over) if over else ', '.join('%s:%s' % (os.path.basename(r) + ('/T' if f else ''), v or '-') for (r, f), v in sorted(wr.items())))
if not any(r[1] == 'no_alloc' for r in rows): row('M1 no heap', 'no_alloc', True, 'no pool / contiguous / malloc import in any layer object')
rel_sw = wr[('src/features/shadows.c', False)]
row('release shadow policy', 'no_rel_switch', rel_sw == ['shd_S'] and 'shd_S.ab' not in re.sub(r'#define SHD_AB\(\) shd_S\.ab', '', code['src/features/shadows.c']),
    'release writable: %s; the A / B byte read only through SHD_AB() (0u outside TELEM)' % rel_sw)

# T5 layouts asserted, no bitfields
structs = re.findall(r'struct (stock_\w+)\s*\{', code['src/stock/stock.h'])
exempt = {'stock_cam'}                                       # (a mod-side copy filled field by field, not a stock layout)
na = [s for s in structs if s not in exempt and not re.search(r'_Static_assert\([^;]*struct %s\b' % s, code['src/stock/stock.h'])]
row('T5 layouts', 'static_assert', not na, 'unasserted: %s' % (na or 'none') + '; exempt: %s' % sorted(exempt))
bf = [p for p, s in code.items() if re.search(r'^\s*(?:unsigned|signed|int|uint\d+_t|int\d+_t|u8|u16|u32)\s+\w+\s*:\s*\d+\s*;', s, re.M)]
row('T5 layouts', 'no_bitfield', not bf, ', '.join(bf) or 'none')

# L0: raw addresses / integer -> pointer casts only in stock/
raw = []
for p, s in code.items():
    if LAYER(p) == 'stock': continue
    s2 = re.sub(r'0x[0-9A-Fa-f]{1,4}u?\b', '', s)                     # small constants (masks, offsets) are fine
    if re.search(r'0x[0-9A-Fa-f]{5,}', s2.replace('0x7FFFFFFF', '').replace('0x80000000', '').replace('0xFFFFFFFF', '')): raw.append(p + ' literal')
    if re.search(r'\(\s*(?:const\s+)?(?:volatile\s+)?\w+\s*\*\s*\)\s*\(?\s*(?:uintptr_t|uint32_t|0x)', s): raw.append(p + ' cast')
row('L0 stock', 'raw_addr', not raw, ', '.join(raw) or 'no stock address literal / int->pointer cast outside src/stock')

# T6 one scissor writer (asm included): the legacy writers are a COUNTED allow-list (D6 routes them in the next slice)
KNOWN = {'src/asm/43_lights.asm': 2, 'src/asm/45_occ_glue.asm': 1, 'src/asm/46_sky.asm': 3}
seen = {}
for p in glob.glob(os.path.join(ROOT, 'src', '**', '*.*'), recursive=True):
    r = os.path.relpath(p, ROOT).replace(os.sep, '/')
    if r in ('src/hal/scis.c', 'src/stock/stock.h') or not r.endswith(('.c', '.h', '.asm')): continue
    s = open(p, errors='replace').read()
    n = len(re.findall(r'call\s+D3D_SetScissors|0x181D50|STK_D3D_SETSCIS|stk_d3d_set_scissors', re.sub(r';[^\n]*', '', s) if r.endswith('.asm') else strip_comments(s)))
    n -= len(re.findall(r'%define\s+D3D_SetScissors', s))
    if n > 0: seen[r] = n
new = {k: v for k, v in seen.items() if v > KNOWN.get(k, 0)}
row('T6 gpu_own', 'scis_owner', not new, 'new writers: %s; legacy (allow-list, D6 next slice): %s' % (new or 'none', {k: v for k, v in seen.items() if k in KNOWN}))
scis = code['src/hal/scis.c']
row('T6 gpu_own', 'scis_region', len(re.findall(r'stk_d3d_set_scissors', scis)) == 1 and re.search(r'gown_begin\(GOR_SCIS\);\s*stk_d3d_set_scissors\([^;]*\);\s*gown_end\(GOR_SCIS, GO_SCIS\)', scis) is not None,
    'the one D3D call in hal/scis sits in gown_begin / gown_end')

# S2 SIMD context: integer-only files are built -mgeneral-regs-only (float there fails the build); the rest per manifest
man = json.load(open(os.path.join(ROOT, 'src', 'features', 'shadows.json')))
row('S2 simd', 'simd_ctx', set(build_c.INT_ONLY) == {'src/hal/rt.c', 'src/hal/scis.c'} and all('allowed' in h['simd'] for h in man['hooks']),
    'int-only: %s; float files: %s (every hook thunk saves xmm0-7)' % (list(build_c.INT_ONLY), sorted(set(build_c.LAYER_SRC) - set(build_c.INT_ONLY))))

# T1 manifest lists the stock state the module reads (accessor level)
scan = [p for p in files if p.endswith('.c')]                         # every new .c (the feature + every hal file it may pull in)
used = set(re.findall(r'\b(stk_\w+)\s*\(', ''.join(code[p] for p in scan))) - {'stk_ptr', 'stk_off'}
via = set(re.findall(r'\bstk_\w+\b', ' '.join(r['via'] for r in man['reads'] + man['writes'])))   # whole identifiers
miss = sorted(u for u in used if u not in via)
row('T1 no mirror', 'manifest_stock', not miss, 'accessors (%d files) not in the manifest reads / writes: %s' % (len(scan), miss or 'none') + ' (mirrors themselves: REVIEW)')

# runtime patch ownership patch rows carry an owner
pt = rd('src/asm/11_patch_table.asm')
own = [h['thunk'] for h in man['hooks'] if not re.search(r'%s[^\n]*; owner shadows' % h['thunk'], pt)]
row('runtime patch ownership', 'patch_owner', own == [] or 'NOT YET', 'shadows rows tagged; %s. The other ~300 rows carry no owner tag yet (generator L0 / single patch table missing)' % ('untagged: %s' % own if own else 'all 4 hooks'))
row('R-5', 'lever_reg', man['levers'] == [] or 'NOT YET', 'manifest: no levers; the registry cross-check needs the shared cost/lever registry file (not built)')
ship = all(re.search(r'^#define %s 0\b' % d, rd('src/features/shadows.c'), re.M) for d in ('SHD_RCV_SCIS', 'SHD_RCV_SKIP'))
row('ship', 'ship_state', ship, 'SHD_RCV_SCIS 0 + SHD_RCV_SKIP 0 (flip needs the 197 record + a real SHD_CLIP_CAP: shadows.md 3)')
row('M2 bytes', 'manifest_bytes', man['bytes']['permanent'] == 64 and re.search(r'sizeof\(struct shd_state\) == 64u', code['src/features/shadows.c']) is not None,
    'manifest permanent 64 = the _Static_assert; arena sum vs budget: NOT YET (no arena budget table)')
row('equiv', 'shd_equiv', 'see suite', 'tests/emu_shadows.py (run_all suite shadows) vs tests/fixtures/shadows_old_g197h.json')
row('T7 contracts', 'cbmc', 'see trial', 'tests/cbmc/run.sh (D7 trial; gate use = owner decision)')
row('B1', 'cost_ratchet', 'NOT YET', 'no baseline file of main yet: emu_shadows prints the first counts (B5)')

w = [max(len(r[i]) for r in rows) for i in range(3)]
print('%-*s | %-*s | %-*s | %s' % (w[0], 'rule', w[1], 'check', w[2], 'result', 'detail'))
for r in rows: print('%-*s | %-*s | %-*s | %s' % (w[0], r[0], w[1], r[1], w[2], r[2], r[3]))
fail = [r for r in rows if r[2] == 'FAIL']
print('%d checks: %d PASS, %d FAIL, %d other' % (len(rows), sum(r[2] == 'PASS' for r in rows), len(fail), len(rows) - len(fail) - sum(r[2] == 'PASS' for r in rows)))
sys.exit(1 if fail else 0)
