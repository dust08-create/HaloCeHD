#!/usr/bin/env python3
"""run_all.py - the emulator tier, weekly / on demand (the merge gate is `cargo run --release -p gate` in gate/,
D-proc-78 / D-proc-79): tools/check_isa.py (release + --telem) and every tests/emu_*.py suite against the build
flavour(s) it supports, in parallel, with one summary table.

usage: python3 tests/run_all.py --release v2.15-gov11b --telem v2.15-telem96 [--study v2.15-study96] [--playtest v2.15-play1] [--ptagent v2.15-pta1]
                                [-j 4] [--timeout 1200] [--suites fps,perf,...] [--log-dir DIR]
                                [--res-ref builds/old/.../v2.2-xxx.xbe] [--ui-map re/maps/ui.map]
                                [--tier full|quick] [--list]   (--tier quick: fast subset, see HEAVY; --list: print the pairs and exit)

A build is a tag (builds/<tag>.xbe + .map + .syms) or a path to an .xbe. Each run's full output goes to
<log dir>/<suite>.<flavour>.log; scratch files a suite writes (EMU_OUT) go to <suite>.<flavour>.out/.
Default log dir: telemetry/run_all/<timestamp>/ (git-ignored). Exit status 1 on any FAIL, 2 on bad arguments.

Flavours (read from each suite's header / code):
  release  = build.py <tag>                    telem = build.py <tag> --telem
  study    = build.py <tag> --telem --study    (only emu_tt; it prints 'not a tick-study build' on anything else)
  playtest = build.py <tag> --playtest         (emu_playtest; with --release too it also compares the idle frame
                                                cost against that release build, which should be the same commit)
  ptagent  = build.py <tag> --playtest --agent (task 011b: playtest + the telem agent; agent-only, never shipped): the
                                                playtest suites AND the telem suites
emu_telem / emu_xnet need a --telem build (xnet exits 0 with 'nothing to test' on a release build, so it is not
run there). emu_res needs the v2.2 static-720p reference build (--res-ref, or auto-found under builds/old/);
emu_menu needs re/maps/ui.map. Missing inputs -> SKIP with the reason, never FAIL.
--known [FILE] (task 098): compare the FAILs with tests/known_failures.txt (the box baseline): exit 1 only on NEW fails.
A tests/emu_*.py that is not in SUITES is reported as FAIL (add it with the flavours it supports).
The architecture checks (alloc, stack, hotpath; formerly tests/check_*.py) are in the Rust gate (gate/crates/archcheck).
check_isa (run here and inside emu_perf) builds the C module in its own temp dir, so all jobs can run at once."""
import json
import argparse, glob, os, re, signal, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL, TEL, STU, PT, PA = 'release', 'telem', 'study', 'playtest', 'ptagent'
# suite -> (flavours, verdict, rough seconds alone; task 046: after the hooks moved to C, tests/uc_native.py). verdict 'allok': exit 0, at least one
# verdict line, every verdict line 'ALL OK' (emu_cbsp prints one per section, and on a release build its sphere
# section runs after the only one, so check lines printing FAIL also fail the run). 'rc': exit 0 and no FAIL check
# line - emu_menu checks with assert only; emu_dbg and emu_res have no checks at all (they print values to review).
# task 011: the playtest flavour is release + bug snapshots, so the release suites run on it too (not emu_dbg: its
# crash section expects release's D:\crash.log, playtest writes D:\bugs\crash_NNNN; not emu_res: resolution only).
SUITES = {
    'perf':   ((REL, TEL, PT, PA), 'allok', 55),
    'fps':    ((REL, TEL, PT, PA), 'allok', 150),
    'nmx':    ((REL, TEL, PT, PA), 'allok', 12),
    'pbc':    ((REL, TEL, PT, PA), 'allok', 12),
    'dev': ((REL, TEL, STU, PT, PA), 'allok', 3),  # task 103: dev CPU ledger / release erasure
    'gown':   ((REL, TEL, STU, PT, PA), 'allok', 15),   # task 079: gpu_own.c (D3D ownership layer, CHECK mode, PGRAPH hook)
    'zslots': ((REL, TEL, PT, PA), 'allok', 2),         # #244: the four Z: cache slot patches (6 -> 5 slots) through the real apply_static_patches
    'arena':  ((REL, TEL, PT, PA), 'allok', 10),       # task 211: offscreen arena S2 (gpu_arena.c) on Halo's real D3D: headers, layout, memory table, knob
    'shb':    ((REL, TEL, STU, PT, PA), 'allok', 25),   # task 215: MEM v0 policy + rounds, clock, lifetime checks, the S3 batch driver on Halo's real shadow walk, real SetRenderTarget words, owner pad switch (owner-test builds)
    'shadows': ((REL, TEL, STU, PT, PA), 'allok', 40),  # task 201: features/shadows + hal/proj / scis / rt vs the recorded old module (fixture), thunks, B5 counts
    'cbsp':   ((REL, TEL, PT, PA), 'allok', 12),
    'fr':     ((TEL,), 'allok', 2),       # task 053 flight recorder
    'mem64':  ((REL, TEL, STU, PT, PA), 'allok', 30),   # task 107: stock 64 MB wall + dev accounting (FLIGHTREC); erasure elsewhere
    'prof':   ((TEL, STU), 'allok', 5),   # task 140: stock-code sampling histogram in prof_isr (FLIGHTREC builds)
    'telem':  ((TEL, PA), 'allok', 12),
    'xnet':   ((TEL, PA), 'allok', 10),
    'interp': ((REL, TEL, PT, PA), 'allok', 10),
    'dbg':    ((REL, TEL), 'rc', 5),
    'd3d_rt': ((REL, TEL, PT, PA), 'allok', 5),
    'gpu':    ((REL, TEL, STU, PT, PA), 'allok', 250),       # task 007: gpu_ctx save / restore on Halo's real D3D
    'bug042': ((TEL, STU, PA), 'rc', 3),  # exact tick stop and magenta hook contracts
    'fa':     ((REL, TEL, STU, PT, PA), 'allok', 60),   # task 106a: frame-time attribution thunks / buckets / GPU idle split / lever registry
    'gov':    ((REL, TEL, PT, PA), 'allok', 10),     # BUG-018: resolution evidence / smoothing / steps, busy estimate, dyn_tick gate
    't0d':    ((REL, TEL, PT, PA), 'allok', 3),
    'hyb':    ((REL, TEL, PT, PA), 'allok', 90),     # task 147d: culler hybrid V1 (head / slot / fallback / D-STALL on real D3D; absent in release / playtest)       # task 012: gov12 T0d points / fence probe / counters (absent unless TELEM)
    't0d2tools': ((TEL, PA), 'allok', 20),    # task 015: t0d2_bench / _matrix / _model against hw.Sim and the build's symbols
    'menu':   ((REL, TEL, PT, PA), 'rc', 5),
    'res':    ((REL, TEL), 'rc', 30),
    'tt':     ((STU,), 'allok', 3),
    'shots':  ((REL, TEL, PT, PA), 'allok', 90),     # task 033a: screenshots + bug snapshots on a simulated FATX (scan once, limits, oldest-delete, full drive, failure mid-write)
    'fs':     ((REL, TEL, PT, PA), 'allok', 40),      # task 033b: ini (in place, crc trailer, corrupt / partial / full drive), crash / debug log (one file, marker, no I/O when a file call was in flight), 033a follow-ups
    'rangekey': ((REL, TEL, PT, PA), 'allok', 110),   # BUG-029: env cull range-cache key (false hits, A/B poke, lookup cost); telem-only parts skip elsewhere
    'occsqrt': ((REL, TEL, PT, PA), 'allok', 20),     # #170: occ part-cache radius, one sqrtss vs the old 30-step Newton loop (<= 1 ulp, exact sqrt); counters vs --base when given
    'rsqrt':  ((REL, TEL, PT, PA), 'allok', 30),      # #174: sse_rsqrt (rsqrtss + one Newton step): se_plane unit normals in the emulator, the helper text on host rsqrtss, <= 2^-22
    'hybvb':  ((REL, TEL), 'allok', 120),    # #179: S-HYB conversion writes exactly the bytes it allocated (node format from the enlarged radius; emu_gpu's S-HYB world)
    'playtest': ((PT, PA), 'allok', 20),
    'ptcrash': ((PT,), 'allok', 10),       # #323: playtest kernel stop -> record in the reserved page -> D:\crashes on the next boot (pt_crash.c)
    'relcrash': ((REL,), 'allok', 5),      # #290: release kernel stop -> polled SMC reset (rc_arm patch, rc_reset ports)
    'game_helpers': ((REL, TEL, STU, PT, PA), 'rc', 3),   # task 092: retail memmove ABI + ip_copy (asserts; prints 'ALL OK: <n> cases'; task 098 added it here)
    'geaa_stress': ((TEL,), 'allok', 600),   # task 105: the GEAA pool / convert / spike class without HW (emu_gpu's S-HYB world; FAILS on main before 102)
    'trap':   ((REL, TEL, STU, PT, PA), 'allok', 5),     # task 163a: BUG-046 camera-cluster trap (FLIGHTREC; absent = stock bytes elsewhere)
    'hang':   ((TEL, STU, PT, PA), 'allok', 15),     # task 093: boot-attempt guard + heartbeat watchdog (dev flavours; release has none)     # task 011: snapshot / crash folders / #UD gate / event ring
    # task 059: emu_gpu's model sections (054 rigid, 059 skinned / first person / ADAPTIVE steps) need the fresh model-only state, so they
    # run as their own job (4th field: (script, environment)); the plain 'gpu' job never reached them
    'contrast': ((REL, TEL, STU, PT, PA), 'allok', 45, ('gpu', {'EMU_GPU_ONLY': 'seam', 'EMU_SEAM_ONLY': '068'})),  # task 110: HIER ships in every flavour
    'seambudget': ((REL, TEL, PT, PA), 'allok', 3, ('gpu', {'EMU_GPU_ONLY': 'seam', 'EMU_SEAM_ONLY': '078'})),  # task 103: cheap focused controller/counter cost check
    'seammodel': ((REL, TEL, PT, PA), 'allok', 45, ('gpu', {'EMU_GPU_ONLY': 'seam', 'EMU_SEAM_ONLY': 'model'})),
    'wcread': ((TEL,), 'allok', 330, ('gpu', {'EMU_WCREAD': '1'})),   # task 044b (#44 rule 4): emu_gpu with the eager guest-read trap on write-combined memory (the default runs install no hook)
    'wcreadshots': ((REL,), 'allok', 120, ('shots', {'EMU_WCREAD': '1'})),   # task 044b: emu_shots with the eager trap (take_screenshot reads the WC shot_gpu_copy temp: baselined)
    'seamtime': ((REL, TEL, STU, PT, PA), 'allok', 3, ('gpu', {'EMU_GPU_ONLY': 'seam', 'EMU_SEAM_ONLY': '134'})),  # tasks 134 / 185: same-frame timing, release erasure
}
# fast jobs: one run each, no build needed (the alloc / stack / hotpath checks moved to the Rust gate, task 048d)
FAST_JOBS = {'test_uc_prof64': 'tests/test_uc_prof64.py'}
FAST_JOBS['test_uc_wcread'] = 'tests/test_uc_wcread.py'      # task 044b (#44 rule 4): the guest-read trap on write-combined memory (C hook)
# --tier quick (task 048c, fast): release + telem only; a HEAVY suite (one run over ~300 s in the 048a gate logs)
# runs on HEAVY_FLAVOUR only. The default 'full' tier is the nightly matrix, unchanged.
HEAVY = {'gpu', 'contrast', 'seammodel', 'geaa_stress'}
HEAVY_FLAVOUR = TEL
TIER_TEXT = {'full': 'full (every suite on every flavour it supports; nightly)',
             'quick': 'quick (release + telem; %s on telem only; study, playtest and ptagent pairs not run)' % ', '.join(sorted(HEAVY))}


def tier_flavours(name, fls, tier):
    """the flavours of suite `name` that `tier` runs"""
    if tier != 'quick': return fls
    fls = [f for f in fls if f in (REL, TEL)]
    return [f for f in fls if f == HEAVY_FLAVOUR] if name in HEAVY else fls


def in_tier(name, fl, fls, tier):
    """True if pair (suite `name`, flavour fl) runs under `tier`; check_isa is 'check_isa' (its flavours are REL..PA)"""
    if tier != 'quick': return True
    if name == 'check_isa': return fl in (REL, TEL)
    return fl in tier_flavours(name, fls, tier)


def list_pairs(tier, want):
    """--list: every pair main() reports for this tier, run or 'SKIP not in quick tier' (no builds needed, nothing run)"""
    rows = []                                                         # (name, flavour, runs)
    if not want or 'isa' in want:
        rows += [('check_isa', fl, in_tier('check_isa', fl, (), tier)) for fl in (REL, TEL, STU, PT, PA)]
    rows += [(n, '-', True) for n in FAST_JOBS if not want or n in want]
    for name, spec in SUITES.items():
        if want and name not in want: continue
        rows += [('emu_' + name, fl, in_tier(name, fl, spec[0], tier)) for fl in spec[0]]
    print('tier: %s' % TIER_TEXT[tier])
    for n, fl, runs in rows: print('  %-22s %-8s %s' % (n, fl, 'run' if runs else 'SKIP not in quick tier'))
    nrun = sum(1 for _, _, r in rows if r)
    print('%d pairs: %d run, %d SKIP' % (len(rows), nrun, len(rows) - nrun))
# Explicit measurement programs, not acceptance suites (their headers define the contract).
# Keep them visible as SKIP; an unknown emu_*.py still fails discovery below.
MEASUREMENTS = {'occproxy': 'task 147f measurement prototype, not a gate suite; needs ui.map and emits cost/coverage data'}
VERDICT = re.compile(r'^(ALL OK|FAILED\b.*|FAILURES|SOME CHECKS FAILED)\s*$')
CHECK_FAIL = re.compile(r'^\s+\S.*\s(FAIL)(\s.*)?$')         # a check() line: '  <name padded> FAIL <info>'


def resolve(arg, what):
    if arg is None: return None
    xbe = os.path.relpath(os.path.abspath(arg), ROOT) if arg.endswith('.xbe') else os.path.join('builds', arg + '.xbe')
    mp = os.path.splitext(xbe)[0] + '.map'
    missing = [p for p in (xbe, mp, os.path.splitext(xbe)[0] + '.syms') if not os.path.exists(p)]
    if missing: print('run_all: %s build %r: missing %s (tools/build.py writes .xbe, .map and .syms)' % (what, arg, ', '.join(missing)), file=sys.stderr); sys.exit(2)
    return xbe, mp


def find_res_ref(arg):
    if arg: return arg if os.path.exists(arg) and os.path.exists(os.path.splitext(arg)[0] + '.map') else None
    c = sorted(p for p in glob.glob('builds/old/**/v2.2*.xbe', recursive=True) if os.path.exists(os.path.splitext(p)[0] + '.map'))
    return c[-1] if c else None


def kill(j):
    try: os.killpg(j['p'].pid, signal.SIGKILL)           # the suite's whole process group (emu_perf runs check_isa, occ_view)
    except ProcessLookupError: pass
    j['p'].wait()


def judge(job, rc, out):
    if rc is None: return 'FAIL', 'timeout'
    if rc != 0: return 'FAIL', 'exit %d' % rc
    cf = [l.strip() for l in out.splitlines() if CHECK_FAIL.match(l)]
    if cf: return 'FAIL', 'check FAIL: %s' % cf[0][:50]
    if job['verdict'] == 'rc': return 'PASS', '(exit status only)'
    v = [l.strip() for l in out.splitlines() if VERDICT.match(l.strip())]
    if not v: return 'FAIL', 'no ALL OK line (%s)' % (out.strip().splitlines() or ['no output'])[-1][:50]
    if any(x != 'ALL OK' for x in v): return 'FAIL', next(x for x in v if x != 'ALL OK')[:50]
    return 'PASS', ''


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--release', help='release build tag (or .xbe path)')
    ap.add_argument('--telem', help='--telem build tag (or .xbe path)')
    ap.add_argument('--ptagent', help='--playtest --agent build tag (or .xbe path); agent-only: playtest + telem suites')
    ap.add_argument('--study', help='--telem --study build tag (or .xbe path); only emu_tt uses it')
    ap.add_argument('--playtest', help='--playtest build tag (or .xbe path); emu_playtest + check_isa --playtest')
    ap.add_argument('-j', type=int, default=4, help='parallel jobs (default 4)')
    ap.add_argument('--timeout', type=float, default=1200, help='per-suite timeout in seconds (default 1200)')
    ap.add_argument('--suites', help='comma list of suites to run (default: all), e.g. fps,perf,isa')
    ap.add_argument('--log-dir', help='default telemetry/run_all/<timestamp>')
    ap.add_argument('--res-ref', help='emu_res reference v2.2 .xbe (its .map next to it); default: builds/old/**/v2.2*.xbe')
    ap.add_argument('--ui-map', help='emu_menu input (default re/maps/ui.map)')
    ap.add_argument('--known', nargs='?', const=os.path.join(ROOT, 'tests', 'known_failures.txt'), default=None,
                    help='compare FAILs with a known-failures file (default tests/known_failures.txt): exit 1 only on NEW fails; '
                         'lists known ones that now pass')
    ap.add_argument('--tier', choices=('full', 'quick'), default='full',
                    help='full (default, nightly): every suite on every flavour it supports. quick (fast): release + telem '
                         'only, the heavy suites (%s) on telem only' % ', '.join(sorted(HEAVY)))
    ap.add_argument('--list', action='store_true', help='print the suite / flavour pairs --tier would run, then exit (no builds needed)')
    a = ap.parse_args()
    # The CPU occlusion checks live in emu_perf.py; accept the box gate's occ name.
    want = {('perf' if name == 'occ' else name) for name in a.suites.split(',')} if a.suites else None
    known = set(SUITES) | set(FAST_JOBS) | {'isa'}
    if want and want - known: ap.error('unknown suites: %s' % ', '.join(sorted(want - known)))
    if a.list: return list_pairs(a.tier, want)
    for k in ('res_ref', 'ui_map', 'log_dir', 'known'):                     # paths given relative to the caller's cwd
        if getattr(a, k): setattr(a, k, os.path.abspath(getattr(a, k)))
    builds = {}
    for fl, arg in ((REL, a.release), (TEL, a.telem), (STU, a.study), (PT, a.playtest), (PA, a.ptagent)):
        builds[fl] = os.path.abspath(arg) if arg and arg.endswith('.xbe') else arg
    os.chdir(ROOT)
    builds = {fl: resolve(arg, fl) for fl, arg in builds.items()}
    a.ui_map = a.ui_map or os.path.join('re', 'maps', 'ui.map')
    only_fast = bool(want) and want <= set(FAST_JOBS)
    if not only_fast and not builds[REL] and not builds[TEL] and not builds[PT] and not builds[PA]:
        ap.error('give --release, --telem, --playtest and/or --ptagent')
    if a.tier == 'quick' and not builds[REL] and not builds[TEL]:
        ap.error('--tier quick needs --release or --telem')
    logdir = os.path.abspath(a.log_dir or os.path.join('telemetry', 'run_all', time.strftime('%Y%m%d-%H%M%S')))
    if not a.log_dir and os.path.exists(logdir):              # two runs in the same second: don't mix their logs
        logdir += '-%d' % os.getpid()
    os.makedirs(logdir, exist_ok=True)
    res_ref = find_res_ref(a.res_ref)

    jobs = []   # dict(name, flavour, cmd, verdict, est) or a SKIP row
    def add(name, fl, cmd=None, verdict='allok', est=0, skip=None):
        jobs.append(dict(name=name, flavour=fl, cmd=cmd, verdict=verdict, est=est, skip=skip))
    for f in sorted(glob.glob(os.path.join('tests', 'emu_*.py'))):   # a new suite must be added to SUITES, never silently skipped
        name = os.path.basename(f)[4:-3]
        if name in MEASUREMENTS:
            add('emu_' + name, '-', skip=MEASUREMENTS[name])
        elif name not in SUITES:
            jobs.append(dict(name='emu_' + name, flavour='-', skip=None, result='FAIL', secs=0.0, why='not in SUITES; add it with its flavours'))
    for name, script in FAST_JOBS.items():
        if not want or name in want: add(name, '-', [sys.executable, script], 'rc', 1)
    if not want or 'isa' in want:
        sys.path.insert(0, os.path.join(ROOT, 'tools'))
        from build import isa_flags
        for fl, extra in ((REL, []), (TEL, ['--telem']), (STU, ['--telem', '--study']),
                          (PT, ['--playtest']), (PA, ['--playtest', '--agent'])):
            if a.tier == 'quick' and fl not in (REL, TEL): add('check_isa', fl, skip='not in quick tier'); continue
            if not builds[fl]: continue
            try: extra = isa_flags(json.load(open(os.path.splitext(builds[fl][0])[0] + '.json')))
            except (OSError, KeyError, ValueError, TypeError): pass
            add('check_isa', fl, [sys.executable, 'tools/check_isa.py'] + extra, 'rc', 15)
    for name, spec in SUITES.items():
        fls, verdict, est = spec[:3]; script, envx = spec[3] if len(spec) > 3 else (name, {})
        if want and name not in want: continue
        if a.tier == 'quick':
            for fl in fls:
                if not in_tier(name, fl, fls, a.tier): add('emu_' + name, fl, skip='not in quick tier')
        for fl in tier_flavours(name, fls, a.tier):
            b = builds[fl]
            if not b and a.tier == 'quick' and name in HEAVY:           # a heavy suite runs on telem only: no telem = a failure
                jobs.append(dict(name='emu_' + name, flavour=fl, skip=None, result='FAIL', secs=0.0,
                                 why='quick tier needs --telem for heavy suites'))
                continue
            if not b:
                add('emu_' + name, fl, skip='no --%s build given' % fl); continue
            cmd = [sys.executable, 'tests/emu_%s.py' % script, b[0], b[1]]
            if name == 'menu':
                if not os.path.exists(a.ui_map): add('emu_menu', fl, skip='%s missing' % a.ui_map); continue
                cmd.append(a.ui_map)
            if name == 'res':
                if not res_ref: add('emu_res', fl, skip='no v2.2 reference build (--res-ref; builds/old/)'); continue
                cmd += [res_ref, os.path.splitext(res_ref)[0] + '.map']
            if name == 'playtest' and fl == PT and builds[REL]: cmd += list(builds[REL])
            add('emu_' + name, fl, cmd, verdict, est)
            jobs[-1]['env'] = envx

    print('run_all: tier %s' % TIER_TEXT[a.tier])
    print('run_all: logs in %s' % logdir, flush=True)
    for fl in (REL, TEL, STU, PT, PA):
        if builds[fl]: print('  %-8s %s' % (fl, builds[fl][0]))
    t_start = time.time()
    todo = sorted((j for j in jobs if not j['skip'] and 'result' not in j), key=lambda j: -j['est'])   # longest first
    running = []
    try:
        loop(todo, running, logdir, a)
    except KeyboardInterrupt:
        for j in running: kill(j)
        raise
    report(jobs, t_start, logdir, a)


def loop(todo, running, logdir, a):
    while todo or running:
        while todo and len(running) < max(1, a.j):
            nxt = todo.pop(0)
            base = os.path.join(logdir, '%s.%s' % (nxt['name'], nxt['flavour']))
            env = dict(os.environ, EMU_OUT=base + '.out', PYTHONUNBUFFERED='1', **nxt.get('env', {}))
            nxt['log'] = base + '.log'; nxt['fh'] = open(nxt['log'], 'w')
            nxt['fh'].write('$ %s\n' % ' '.join(nxt['cmd'])); nxt['fh'].flush()
            nxt['t0'] = time.time()
            nxt['p'] = subprocess.Popen(nxt['cmd'], stdout=nxt['fh'], stderr=subprocess.STDOUT, env=env, cwd=ROOT,
                                        start_new_session=True)
            running.append(nxt)
        time.sleep(0.2)
        for j in list(running):
            rc = j['p'].poll()
            if rc is None and time.time() - j['t0'] > a.timeout:
                kill(j); rc = None; j['timed_out'] = True
            elif rc is None:
                continue
            j['secs'] = time.time() - j['t0']; j['fh'].close(); running.remove(j)
            out = open(j['log'], errors='replace').read()
            j['result'], j['why'] = judge(j, None if j.get('timed_out') else rc, out)
            print('  %-4s %-10s %-8s %6.1fs' % (j['result'], j['name'], j['flavour'], j['secs']), flush=True)


def report(jobs, t_start, logdir, a):
    wall = time.time() - t_start
    rows = ['tier: %s' % TIER_TEXT[a.tier], '%-10s %-8s %-6s %8s  %s' % ('suite', 'flavour', 'result', 'seconds', 'note')]
    for j in jobs:
        if j['skip']: rows.append('%-10s %-8s %-6s %8s  %s' % (j['name'], j['flavour'], 'SKIP', '-', j['skip']))
        else: rows.append('%-10s %-8s %-6s %8.1f  %s' % (j['name'], j['flavour'], j['result'], j['secs'], j['why']))
    nf = sum(1 for j in jobs if j.get('result') == 'FAIL')
    np_ = sum(1 for j in jobs if j.get('result') == 'PASS'); ns = sum(1 for j in jobs if j['skip'])
    rows.append('%d PASS, %d FAIL, %d SKIP; wall %.0fs (-j %d)' % (np_, nf, ns, wall, a.j))
    if a.known:                                                # task 098: one-step compare with the baseline fails
        known = load_known(a.known)
        ran = {'%s/%s' % (j['name'], j['flavour']): j.get('result') for j in jobs if not j['skip']}
        new = sorted(k for k, r in ran.items() if r == 'FAIL' and k not in known)
        still = sorted(k for k, r in ran.items() if r == 'FAIL' and k in known)
        fixed = sorted(k for k, r in ran.items() if r == 'PASS' and k in known)
        rows.append('known (%s): %d NEW fail(s)%s; %d known still failing%s; %d known now PASS%s' % (
            os.path.relpath(a.known, ROOT), len(new), (': ' + ' '.join(new)) if new else '', len(still),
            (': ' + ' '.join(still)) if still else '', len(fixed), (' (drop them from the file): ' + ' '.join(fixed)) if fixed else ''))
        nf = len(new)
    table = '\n'.join(rows)
    print('\n' + table); print('logs: %s' % logdir)
    open(os.path.join(logdir, 'summary.txt'), 'w').write(table + '\n')
    sys.exit(1 if nf else 0)


def load_known(path):
    """tests/known_failures.txt: 'suite/flavour  reason' per line (# comments; the box fails.base format = the first word)"""
    out = {}
    for l in open(path):
        l = l.split('#', 1)[0].strip()
        if l: k, _, why = l.partition(' '); out[k] = why.strip()
    return out


if __name__ == '__main__':
    main()
