#!/usr/bin/env python3
"""profile_analyse.py - task 140: rank STOCK functions by CPU share from the prof_isr histogram (src/prof.c, telem / study builds).

  python3 tools/measure/profile_analyse.py HIST.bin META.json [--export DIR] [--xbe base/defaultHaloCE.xbe] [--top 40] [--out result.json]

HIST.bin = the u32 histogram as dumped (prof_nb stock buckets over [tlo, thi) at 1 << hsh bytes, then 5 extra: cave, burn, kernel idle,
kernel, other); META.json = {tlo, thi, hsh, nb, hn, seconds, ticks, ...} (tools/measure/profile_job.py writes both).

Function ranges: the Ghidra export (functions.tsv; --export, default /opt/h720/re/export3 then /opt/h720/re/export then re/export) with
re/names.tsv overlaid (tools/re/re.py Database), else the call-target / padding heuristic of tools/prof_attr.py + names.tsv / xbsdb_names.tsv
names. Function i owns [start_i, start_i+1); a bucket split by a function start is divided by bytes. Every name carries its trust label:
hw-verified / reviewed / provisional (names.tsv or xbsdb), 'provisional (export)' = a Ghidra-only name, 'unnamed' = no name.

Subsystems: EXCLUSIVE = by name / XBE section rules (SUBSYS_RULES, SECTION_SUBSYS) and address seeds (SEEDS); INCLUSIVE = the static
call graph (export xrefs.tsv calls, else direct E8 calls scanned from the XBE) from the roots in ROOTS (task 106a's fa sites, whose measured
inclusive times the job also records): a function reachable from one group only belongs to it, from several = 'shared'. Indirect calls
(object-type tables, callbacks) are not followed: compare the inclusive groups against fa's measured times, which are the ground truth.
Idle = the kernel idle loop bucket + the vblank wait loop 0xBB060..0xBB160 (gov10 HW profile); burn = the slow-down spin; work = the rest."""
import argparse, bisect, json, os, re, struct, sys

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.join(MOD, 'tools', 're'))
EXTRA = ('cave', 'burn', 'kernel_idle', 'kernel', 'other')
EXPORTS = ('/opt/h720/re/export3', '/opt/h720/re/export', os.path.join(MOD, 're', 'export'))
IDLE_RANGES = ((0xBB060, 0xBB160, 'IDLE vblank wait loop (gov10 HW profile, docs/DESIGN_HISTORY.md)'),)
SECTION_SUBSYS = (('D3DX', 'render'), ('D3D', 'render'), ('DSOUND', 'sound'), ('XNET', 'net'), ('BINK', 'video'), ('XPP', 'input'))
SUBSYS_RULES = (  # (subsystem, regex on the name); first match wins
    ('pathfinding', r'path|nav_|sector'),
    ('collision', r'collision|collide|line_of_sight|raycast|sphere_test|bsp_(test|leaf|query)'),
    ('ai', r'(^|_)ai(_|$)|^actor|^prop_|encounter|squad|^ai$'),
    ('physics', r'physic|velocit|movement|havok|^biped_|^vehicle_|ballistic|integrat'),
    ('render', r'd3d|rasteriz|render|shader|texture|draw|bitmap|lightmap|visib|camera|flare|^sun_|sky|water|shadow|camo|mirror|'
               r'^environment_|cdevice|xmetal|lock2d|cminiport|present|frustum|screen_effect|window'),
    ('effects', r'particle|effect|contrail|decal|weather'),
    ('object update', r'^objects?_|^unit_|^weapon_|^item_|^device_|^projectile|^player'),
    ('sound', r'sound|dsound|audio'),
    ('scripts', r'^hs_'),
    ('ui / hud', r'^ui_|widget|^hud_|interface|^text_|menu|motion_sensor'),
    ('net', r'xnet|wsa|socket|^net_|recv|send|^halo_net'),
    ('input', r'input|gamepad'),
)
# address seeds (provisional: the gov10 HW stack profiles, docs/DESIGN_HISTORY.md 'First profile' / 'Game CPU breakdown')
SEEDS = {0x88B80: 'collision', 0x86F50: 'collision', 0x87EA0: 'collision', 0x1721B0: 'collision', 0x171AF0: 'collision', 0x172BF0: 'collision'}
# inclusive roots: task 106a fa.c sites (their measured inclusive time = fa_mean) + the collision seeds
ROOTS = {0x14A162: 'ai', 0x900E0: 'object update', 0x90950: 'object type update (movement physics + collision)', 0x108FD0: 'effects',
         0x1138B0: 'effects', 0x28320: 'sound', 0x9D980: 'net', 0x9EAE0: 'net', 0xE7140: 'scripts', 0xE2A00: 'ui / hud'}
ROOTS.update(SEEDS)
CODE_LO, CODE_HI = 0x11000, 0x1D6620
SITE = re.compile(r'(_site|_ret|_call|_continue|_jle|_after)$', re.I)   # names.tsv labels of call sites / branch points, not entries


# ------------------------------------------------------------------------------------------------ inputs
def load_hist(path, meta):
    raw = open(path, 'rb').read()
    n = meta['nb'] + len(EXTRA)
    if len(raw) < 4 * n: raise ValueError('histogram %s: %d bytes, need %d' % (path, len(raw), 4 * n))
    return list(struct.unpack('<%dI' % n, raw[:4 * n]))


def _tsv(path):
    if not os.path.exists(path): return []
    with open(path, encoding='utf-8') as f:
        hdr = f.readline().rstrip('\r\n').split('\t')
        return [dict(zip(hdr, l.rstrip('\r\n').split('\t'))) for l in f if l.strip() and not l.startswith('#')]


def known_names(root=MOD):
    """{addr: (name, trust, evidence)} from re/xbsdb_names.tsv then re/names.tsv (names.tsv wins); call-site labels (UPPER_CASE) skipped"""
    out = {}
    for r in _tsv(os.path.join(root, 're', 'xbsdb_names.tsv')):
        if r.get('kind') == 'func': out[int(r['addr'], 16)] = (r['xbsdb_name'], r.get('trust') or 'reviewed', r.get('evidence', 'xbsdb_names.tsv'))
    for r in _tsv(os.path.join(root, 're', 'names.tsv')):
        nm = r.get('name', '')
        if nm and not nm.isupper(): out[int(r['addr'], 16)] = (nm, r.get('trust') or 'reviewed', r.get('evidence', 'names.tsv'))
    return out


def sections(xbe):
    import prof_attr
    return prof_attr.load_xbe(xbe)


def section_of(secs, a):
    for n, va, vs, data in secs:
        if va <= a < va + vs: return n
    return None


def functions_from_export(export, root=MOD):
    """[(start, name, trust, evidence)] from functions.tsv with names.tsv overlaid (tools/re/re.py)"""
    import importlib.util
    spec = importlib.util.spec_from_file_location('h720_re', os.path.join(root, 'tools', 're', 're.py')); R = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(R)
    db = R.Database(export, os.path.join(root, 're'))
    out = []
    for f in db.functions:
        a = R.address(f['entry'])
        if a is None or not CODE_LO <= a < CODE_HI: continue
        row = db.knowledge.get(a)
        if row: out.append((a, f['name'], row.get('trust', 'provisional'), row.get('evidence', '')))
        elif re.match(r'(FUN|thunk_FUN|LAB)_', f['name']): out.append((a, '', 'unnamed', 'Ghidra export: functions.tsv'))
        else: out.append((a, f['name'], 'provisional (export)', 'Ghidra export: functions.tsv; no git evidence'))
    return out


def functions_heuristic(secs, root=MOD):
    import prof_attr
    starts, _ = prof_attr.func_starts(secs)
    names = known_names(root)
    starts |= {a for a, v in names.items() if CODE_LO <= a < CODE_HI and v[1] != 'provisional' and not SITE.search(v[0])}   # provisional / call-site labels never create a start
    return [(a,) + (names[a] if a in names else ('', 'unnamed', 'tools/prof_attr.py start heuristic')) for a in sorted(starts) if CODE_LO <= a < CODE_HI]


def overlay_names(funcs, root=MOD):
    """git names win over export names at the same entry (xbsdb rows are not in the export overlay)"""
    names = known_names(root); out = []
    for a, nm, tr, ev in funcs:
        if a in names and (tr in ('unnamed', 'provisional (export)')): nm, tr, ev = names[a]
        out.append((a, nm, tr, ev))
    return out


def call_edges_export(export):
    out = set()
    for r in _tsv(os.path.join(export, 'xrefs.tsv')):
        if r.get('type') != 'call': continue
        try: out.add((int(r['from_func'], 16), int(r['to_func'], 16)))
        except (ValueError, KeyError): pass
    return out


def call_edges_xbe(secs, starts):
    """direct E8 rel32 calls inside stock code: (caller function start, callee) where the callee is a function start"""
    ss = sorted(starts); sset = set(ss); out = set()
    for n, va, vs, dt in secs:
        if not (CODE_LO <= va < CODE_HI): continue
        for i in range(len(dt) - 5):
            if dt[i] != 0xE8: continue
            t = (va + i + 5 + struct.unpack_from('<i', dt, i + 1)[0]) & 0xFFFFFFFF
            if t in sset:
                k = bisect.bisect_right(ss, va + i) - 1
                if k >= 0: out.add((ss[k], t))
    return out


# ------------------------------------------------------------------------------------------------ analysis (pure)
def attribute(hist, meta, funcs):
    """-> ({start: samples (float)}, idle_vblank samples). funcs: sorted [(start, ...)]; bucket b covers [tlo + (b << hsh), +1 << hsh)"""
    starts = [f[0] for f in funcs]; tlo, sh = meta['tlo'], meta['hsh']; w = 1 << sh
    per, idle = {}, 0.0
    for b in range(meta['nb']):
        c = hist[b]
        if not c: continue
        lo = tlo + (b << sh); hi = min(lo + w, meta.get('thi', lo + w))
        span = hi - lo
        # idle ranges carved out first
        rest = [(lo, hi)]
        for il, ih, _ in IDLE_RANGES:
            ov = max(0, min(hi, ih) - max(lo, il))
            if ov: idle += c * ov / float(span); rest = [(x, y) for x0, y0 in rest for x, y in ((x0, min(y0, il)), (max(x0, ih), y0)) if y > x]
        for x, y in rest:
            k = bisect.bisect_right(starts, x) - 1         # owner of x (-1 = before the first function)
            while x < y:
                end = starts[k + 1] if k + 1 < len(starts) else 1 << 32
                seg = min(y, end) - x; key = starts[k] if k >= 0 else None
                per[key] = per.get(key, 0.0) + c * seg / float(span)
                x += seg; k += 1
    return per, idle


def subsystem(name, sec, addr):
    if addr in SEEDS: return SEEDS[addr], 'seed'
    if name:
        nm = re.sub(r'^q_', '', name)                  # (librarian suggestions: provisional q_ names)
        for sub, rx in SUBSYS_RULES:
            if re.search(rx, nm, re.I): return sub, 'name'
    for pre, sub in SECTION_SUBSYS:
        if sec and sec.startswith(pre): return sub, 'section'
    return 'unclassified', ''


def inclusive_groups(edges, roots=ROOTS):
    """{function: group} by reachability over direct calls from the roots, not entering another group's root; several groups = 'shared'"""
    callees = {}
    for a, b in edges: callees.setdefault(a, set()).add(b)
    reach = {}
    for g in sorted(set(roots.values())):
        mine = [r for r, gg in roots.items() if gg == g]
        todo, seen = list(mine), set(mine)
        while todo:
            f = todo.pop()
            for c in callees.get(f, ()):
                if c in seen or (c in roots and roots[c] != g): continue
                seen.add(c); todo.append(c)
        for f in seen: reach.setdefault(f, set()).add(g)
    out = {}
    for f, gs in reach.items():
        out[f] = roots[f] if f in roots else (next(iter(gs)) if len(gs) == 1 else 'shared: ' + ' + '.join(sorted(gs)) if len(gs) == 2 else 'shared helpers (3+ groups)')
    return out


def analyse(hist, meta, funcs, secs=None, edges=None, top=40):
    funcs = sorted(funcs); fmap = {f[0]: f for f in funcs}
    nb = meta['nb']; ex = dict(zip(EXTRA, hist[nb:nb + len(EXTRA)]))
    total = sum(hist[:nb + len(EXTRA)])
    per, idle_vbl = attribute(hist, meta, funcs)
    idle = ex['kernel_idle'] + idle_vbl; burn = ex['burn']; work = total - idle - burn
    pct = lambda v, d: round(100.0 * v / d, 2) if d else None
    incl = inclusive_groups(edges) if edges is not None else {}
    rows = []
    for a, s in per.items():
        if a is None:
            rows.append({'addr': None, 'name': '(before the first function)', 'trust': 'unnamed', 'samples': s}); continue
        _, nm, tr, ev = fmap[a]; sec = section_of(secs, a) if secs else None
        sub, why = subsystem(nm, sec, a)
        rows.append({'addr': '0x%06X' % a, 'name': nm or ('sub_%06X' % a), 'trust': tr, 'evidence': ev, 'section': sec, 'samples': round(s, 2),
                     'pct_all': pct(s, total), 'pct_work': pct(s, work), 'subsystem': sub, 'subsystem_by': why,
                     'group': incl.get(a, 'not reached from a root') if edges is not None else None})
    rows.sort(key=lambda r: -r['samples'])
    excl, grp = {}, {}
    for r in rows:
        excl[r.get('subsystem') or 'unclassified'] = excl.get(r.get('subsystem') or 'unclassified', 0.0) + r['samples']
        if r.get('group'): grp[r['group']] = grp.get(r['group'], 0.0) + r['samples']
    stock = sum(per.values())
    res = {'meta': meta, 'total_samples': total, 'hn': meta.get('hn'), 'sum_matches_hn': meta.get('hn') is None or meta.get('hn') == total,
           'summary': {'stock_work': round(stock, 1), 'idle': round(idle, 1), 'idle_vblank': round(idle_vbl, 1), 'burn': burn, 'cave': ex['cave'],
                       'kernel': ex['kernel'], 'kernel_idle': ex['kernel_idle'], 'other': ex['other'], 'work': round(work, 1),
                       'pct': {k: pct(v, total) for k, v in (('stock_work', stock), ('idle', idle), ('burn', burn), ('cave', ex['cave']),
                                                              ('kernel', ex['kernel']), ('other', ex['other']))},
                       'stock_pct_of_work': pct(stock, work)},
           'rate_hz': round(total / meta['seconds'], 1) if meta.get('seconds') else None,
           'functions': rows, 'subsystems_exclusive': {k: {'samples': round(v, 1), 'pct_work': pct(v, work)} for k, v in sorted(excl.items(), key=lambda x: -x[1])},
           'groups_inclusive': ({k: {'samples': round(v, 1), 'pct_work': pct(v, work)} for k, v in sorted(grp.items(), key=lambda x: -x[1])} if edges is not None else None),
           'notes': ['% all = share of every sample (wall CPU time incl. idle / burn); % work = share of CPU work (all minus idle minus the slow-down burn)',
                     'inclusive groups follow direct calls only (static graph): indirect calls (object-type tables, callbacks) are missed; fa_mean (task 106a) '
                     'is the measured inclusive truth for its sites', 'names marked provisional must be checked before relying on them (CLAUDE.md RE rule)']}
    res['top'] = rows[:top]
    return res


def table(res, top=40):
    s = res['summary']; L = []
    L.append('samples %d (%s Hz)%s | work %.0f (%.1f%%) idle %.0f (%.1f%%) burn %d (%.1f%%) cave %d kernel %d other %d | stock = %.1f%% of work' % (
        res['total_samples'], res['rate_hz'], '' if res['sum_matches_hn'] else ' [SUM != prof_hn %s: dump incomplete?]' % res['hn'],
        s['work'], 100.0 * s['work'] / max(1, res['total_samples']), s['idle'], s['pct']['idle'] or 0, s['burn'], s['pct']['burn'] or 0,
        s['cave'], s['kernel'], s['other'], s['stock_pct_of_work'] or 0))
    L.append('%4s %-9s %-44s %7s %7s %8s  %-22s %-14s %s' % ('#', 'addr', 'function', '%all', '%work', 'samples', 'trust', 'subsystem', 'inclusive group'))
    for i, r in enumerate(res['functions'][:top]):
        L.append('%4d %-9s %-44s %7.2f %7.2f %8.1f  %-22s %-14s %s' % (i + 1, r['addr'] or '-', (r['name'] or '')[:44], r.get('pct_all') or 0, r.get('pct_work') or 0,
                 r['samples'], r['trust'], (r.get('subsystem') or '') + ('*' if r.get('subsystem_by') == 'seed' else ''), r.get('group') or ''))
    L.append('exclusive by subsystem (% of work): ' + ', '.join('%s %.1f' % (k, v['pct_work'] or 0) for k, v in res['subsystems_exclusive'].items()))
    L.append('* = subsystem from a provisional address seed (gov10 HW stack profile, docs/DESIGN_HISTORY.md), not from a name')
    if res.get('groups_inclusive'):
        L.append('inclusive by root group (static calls, % of work): ' + ', '.join('%s %.1f' % (k, v['pct_work'] or 0) for k, v in res['groups_inclusive'].items()))
    if res.get('fa'): L.append('fa (task 106a, measured inclusive us/frame): ' + ', '.join('%s %s' % (k, v) for k, v in res['fa'].items()))
    return '\n'.join(L) + '\n'


def load_map(xbe=None, export=None, root=MOD):
    """-> (funcs, secs, edges, source)"""
    xbe = xbe or os.path.join(root, 'base', 'defaultHaloCE.xbe')
    secs = sections(xbe) if os.path.exists(xbe) else None
    if export is None: export = next((e for e in EXPORTS if os.path.exists(os.path.join(e, 'functions.tsv'))), None)
    if export:
        funcs = overlay_names(functions_from_export(export, root), root); edges = call_edges_export(export)
        if secs and not edges: edges = call_edges_xbe(secs, [f[0] for f in funcs])
        return funcs, secs, edges, 'export %s' % export
    if not secs: raise SystemExit('no Ghidra export and no %s: cannot map buckets to functions' % xbe)
    funcs = functions_heuristic(secs, root)
    return funcs, secs, call_edges_xbe(secs, [f[0] for f in funcs]), 'heuristic starts (tools/prof_attr.py) + re/ names; no export'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('hist'); ap.add_argument('meta'); ap.add_argument('--export'); ap.add_argument('--xbe')
    ap.add_argument('--top', type=int, default=40); ap.add_argument('--out')
    a = ap.parse_args(argv)
    meta = json.load(open(a.meta)); hist = load_hist(a.hist, meta)
    funcs, secs, edges, src = load_map(a.xbe, a.export)
    res = analyse(hist, meta, funcs, secs, edges, a.top); res['map_source'] = src
    if meta.get('fa_groups_us'): res['fa'] = meta['fa_groups_us']
    txt = 'function map: %s\n' % src + table(res, a.top)
    print(txt, end='')
    if a.out:
        json.dump(res, open(a.out, 'w'), indent=1)
        open(os.path.splitext(a.out)[0] + '.txt', 'w').write(txt)
    return 0


if __name__ == '__main__':
    sys.exit(main())
