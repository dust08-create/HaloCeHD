#!/usr/bin/env python3
"""run_all.py - the emulator tier, weekly / on demand (the merge gate is `cargo run --release -p gate` in gate/,
D-proc-78 / D-proc-79): tools/check_isa.py (release + --telem) and every tests/emu_*.py suite against the build
flavour(s) it supports, in parallel, with one summary table.

usage: python3 tests/run_all.py --release v2.15-gov11b --telem v2.15-telem96 [--study v2.15-study96] [--playtest v2.15-play1] [--ptagent v2.15-pta1]
                                [-j 4] [--timeout 1200] [--suites fps,perf,...] [--log-dir DIR]
                                [--res-ref builds/old/.../v2.2-xxx.xbe] [--ui-map re/maps/ui.map]
                                [--tier full|quick] [--list]   (--tier quick: fast subset, see HEAVY; --list: print the pairs and exit)
       python3 tests/run_all.py --touched origin/main --release R --telem T [--study S] [--playtest P] [--ptagent A]   (D-proc-112)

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
--known [FILE] (task 098, per check since #343 / D-proc-112): compare each suite with the per-check baseline of known main FAILs in
tests/known_failures.txt (its header documents the format). Exit 1 on a NEW failing check, a crash / early exit / timeout (no verdict
line, exit status with no failing check), fewer checks than the baseline recorded, or a suite / flavour with checks but no baseline row.
A known FAIL passes as a named WARN; a known row that now passes is listed (drop it). Per suite it prints the checks run, the known
FAILs and the NEW fails.
--touched BASE (#343, D-proc-112): run only the suites the diff BASE...HEAD touches (the suite's own file, a helper it loads, or a
module it names in gate/emu_suites.toml, derived by `gate emu-touched`; check_isa and the fast jobs by their own rule), with --known
on (--no-known to switch it off). This is the one command an author runs, plus the gate; never a full main-vs-branch rerun.
--write-known [FILE] --reason TEXT: after a run, rewrite the baseline rows of the suites that ran (new FAIL rows need --reason).
--from-logs DIR: judge the logs of an earlier run (the exit status is the `# exit N` last line of a log, or DIR/summary.txt of an older
run) instead of running anything; with --known / --write-known. Needs no builds.
Walls (D-proc-113, #346): a suite running past 2 x its SUITES estimate (counted from its CPU slot being acquired, never the slot wait; at
least WALL_FLOOR s so the 1 s fast jobs are not killed at 2 s) is killed and FAILs "over its wall: N s > 2 x est M s", whatever the baseline
says; --touched prints its total wall against 600 s and FAILs past it.
A tests/emu_*.py that is not in SUITES is reported as FAIL (add it with the flavours it supports).
The architecture checks (alloc, stack, hotpath; formerly tests/check_*.py) are in the Rust gate (gate/crates/archcheck).
check_isa (run here and inside emu_perf) builds the C module in its own temp dir, so all jobs can run at once."""
import json
import argparse, glob, os, re, signal, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import cpu_slots                                                # D-proc-113: the box-wide 6-slot CPU pool
REL, TEL, STU, PT, PA = 'release', 'telem', 'study', 'playtest', 'ptagent'
# suite -> (flavours, verdict, rough seconds alone; task 046: after the hooks moved to C, tests/uc_native.py). verdict 'allok': exit 0, at least one
# verdict line, every verdict line 'ALL OK' (emu_cbsp prints one per section, and on a release build its sphere
# section runs after the only one, so check lines printing FAIL also fail the run). 'rc': exit 0 and no FAIL check
# line - emu_menu checks with assert only; emu_dbg and emu_res have no checks at all (they print values to review).
# task 011: the playtest flavour is release + bug snapshots, so the release suites run on it too (not emu_dbg: its
# crash section expects release's D:\crash.log, playtest writes D:\bugs\crash_NNNN; not emu_res: resolution only).
SUITES = {
    'perf':   ((REL, TEL, PT, PA), 'allok', 55),                  # (#351: the ptagent image has no room for the old stats page these checks read until the owner approves the new one; the same code runs on the others)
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
    'fz':      ((REL, TEL, PT, PA), 'allok', 2),         # #250: the Z: cache budget (fz_mbegin / fz_admit / fz_mok / fz_note), a KEEP suite of the gate; added to the table in #343
    'hl315':   ((TEL, STU), 'rc', 5),                   # #315: hot-loop regions; prints 'nothing to test' (no verdict line) on a build without H720_HL=1, so exit status only
    'occframe': ((REL, TEL, PT, PA), 'allok', 10),      # #196: occ_frame's camera basis from fc_w (no --base given: the comparison is skipped; the order check B is telem only)
    'ovfmt':   ((REL, TEL, PT, PA), 'allok', 20),      # #349 / #351: the stats overlay text of pf_ov.c: the new page against its fixture, line by line from known rows, and in the playtest review build the OLD page byte for byte against main's recorded text behind the OLD / NEW switch (tests/fixtures/ovfmt_*.json)
    'seamsnap': ((TEL, PA), 'allok', 20),               # #305: GEAA window snapshot (no --base: the negative control is skipped)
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
MEASUREMENTS = {'rate': '#330 needs a --playtest --owner-test build made with H720_RATE=<lever>; run by hand (a plain playtest build fails its first check)',
                'occproxy': 'task 147f measurement prototype, not a gate suite; needs ui.map and emits cost/coverage data'}
VERDICT = re.compile(r'^(ALL OK|FAILED\b.*|FAILURES|SOME CHECKS FAILED)\s*$')
CHECK_FAIL = re.compile(r'^\s+\S.*\s(FAIL)(\s.*)?$')         # a check() line: '  <name padded> FAIL <info>'
CHECK_LINE = re.compile(r'^\s+(\S.*?)\s+(OK|FAIL)(?:\s+(.*))?$')   # the same line, either result: name = text before the first OK / FAIL word
TMP_DIR = re.compile(r'/tmp/[\w.\-]+')
BIG_NUM = re.compile(r'\d{5,}')                         # a measured value in a check name (a 6-9 digit us count) is not part of its identity
KNOWN_DEFAULT =os.path.join(ROOT, 'tests', 'known_failures.txt')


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


WALL_X, WALL_FLOOR, TOUCHED_WALL = 2.0, 10.0, 600.0     # D-proc-113 (#346): a suite's wall is WALL_X x its est (never under WALL_FLOOR s: the est-1 fast jobs); --touched: 600 s in all


def suite_wall(j):
    """seconds a job may run, from its slot being acquired (t0 is set after the slot): WALL_X x est, at least WALL_FLOOR; 0 = no est, no wall"""
    return max(WALL_X * j['est'], WALL_FLOOR) if j.get('est') else 0.0


def kill(j):
    try: os.killpg(j['p'].pid, signal.SIGKILL)           # the suite's whole process group (emu_perf runs check_isa, occ_view)
    except ProcessLookupError: pass
    return j['p'].wait()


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


def parse_checks(out):
    """[(name, ok)] of every check line of a suite's output, in order; a repeated name gets ' #2', ' #3' ... so rows stay unique"""
    seen, res = {}, []
    for l in out.splitlines():
        m = CHECK_LINE.match(l)
        if not m: continue
        n = BIG_NUM.sub('#', TMP_DIR.sub('/tmp/*', m.group(1).strip()))[:200]          # a check named with its scratch dir (emu_perf's check_isa text) stays one row
        seen[n] = seen.get(n, 0) + 1
        res.append((n if seen[n] == 1 else '%s #%d' % (n, seen[n]), m.group(2) == 'OK'))
    return res


TRACEBACK = re.compile(r'^Traceback \(most recent call last\)')


def traceback_after_checks(out):
    """True when a Python `Traceback` line comes after the last check line of the log (or there is no check line): the run died there (#359 F2)"""
    lines = out.splitlines()
    last = max([i for i, l in enumerate(lines) if CHECK_LINE.match(l)], default=-1)
    return any(TRACEBACK.match(l) for l in lines[last + 1:])


def evaluate(verdict, rc, out, kn):
    """judge one run against its baseline row `kn` (load_known's dict for the suite/flavour, or None). Returns a dict:
    result PASS / WARN (only known FAILs) / FAIL, why, n (checks run), failing, struct (crash / early exit / timeout text or None),
    new (what fails the run), known (named known FAILs), fixed (baseline rows that now pass: drop them), more (checks beyond the baseline).
    A crash is: a timeout, an 'allok' suite with no verdict line, or an exit status no failing check explains."""
    kn = kn or {}
    kfails, kjob, kcount, ksig = kn.get('fails', {}), kn.get('job'), kn.get('count'), kn.get('sig')
    checks = parse_checks(out)
    failing = [n for n, ok in checks if not ok]
    vl = [l.strip() for l in out.splitlines() if VERDICT.match(l.strip())]
    struct = None
    if rc is None: struct = 'timeout'
    elif verdict == 'allok' and not vl: struct = 'no verdict line (crash or early exit)'
    elif rc != 0 and traceback_after_checks(out): struct = 'exit %d with a Traceback after the last check (crash)' % rc    # #359 F2: known FAILs do not explain a crash
    elif rc != 0 and not failing: struct = 'exit %d with no failing check' % rc
    elif verdict == 'allok' and not failing and any(x != 'ALL OK' for x in vl): struct = next(x for x in vl if x != 'ALL OK')[:50]
    new, known = [], []
    for n in failing: (known if n in kfails else new).append(n if n in kfails else 'FAIL ' + n)
    if struct and kjob and ksig and ksig not in out:        # #359 F1: a `job` row with a signature excuses only the crash that prints it
        new.append('CRASH %s, not the known one (log lacks %r)' % (struct, ksig))
    elif struct: (known if kjob else new).append(struct if kjob else 'CRASH ' + struct)
    if kcount is None:
        if checks: new.append('no baseline row for this suite/flavour (%d checks): add `checks` / `fail` rows to the known file' % len(checks))
    elif len(checks) < kcount:
        new.append('FEWER checks than the baseline: %d < %d' % (len(checks), kcount))
    elif len(checks) > kcount:      # #359 F3: an added check could mask a vanished one; the count grows only by --write-known (a reviewed row change)
        new.append('MORE checks than the baseline: %d > %d (a vanished check could hide behind them; record the new count with --write-known)' % (len(checks), kcount))
    okset = {n for n, ok in checks if ok}
    fixed = ['fail ' + n for n in kfails if n in okset] + ['fail ' + n + ' (check no longer printed)' for n in kfails if n not in okset and n not in failing and not struct]
    if kjob and not struct: fixed.append('job (no crash any more)')
    more = 0
    result = 'FAIL' if new else 'WARN' if known else 'PASS'
    why = new[0][:70] if new else '%d known FAIL' % len(known) if known else '%d checks' % len(checks)
    return dict(result=result, why=why, n=len(checks), failing=failing, struct=struct, new=new, known=known, fixed=fixed, more=more)


def judge_job(job, rc, out, known):
    """(result, why, evaluation or None): the plain judge() without a baseline, evaluate() with one. A suite killed for running past
    its wall (D-proc-113) is a FAIL whatever the baseline says: a known row never excuses a slow suite."""
    if job.get('over_wall'):
        job['rc'], job['out'] = rc, out
        return 'FAIL', job['over_wall'], dict(result='FAIL', why=job['over_wall'], n=len(parse_checks(out)), failing=[], struct='timeout',
                                              new=[job['over_wall']], known=[], fixed=[], more=0)
    ev = evaluate(job['verdict'], rc, out, None if known is None else known.get('%s/%s' % (job['name'], job['flavour'])))
    job['rc'], job['out'] = rc, out                                       # --write-known re-evaluates them
    return judge(job, rc, out) + (ev,) if known is None else (ev['result'], ev['why'], ev)


def script_of(name):
    """the tests/emu_<script>.py file a SUITES job runs (the focused gpu / shots jobs run emu_gpu / emu_shots)"""
    spec = SUITES[name]
    return spec[3][0] if len(spec) > 3 else name


def wanted_jobs(touched, changed):
    """--touched: the `--suites` set for the suite scripts `touched` (names `gate emu-touched` printed) and the changed files `changed`
    (git diff --name-only BASE...HEAD): every SUITES job whose script is touched, check_isa when src/ or the isa / build tools changed,
    the fast jobs when src/ or a uc_ helper changed"""
    want = {n for n in SUITES if script_of(n) in touched}
    if any(f.startswith('src/') or f == 'tools/check_isa.py' or re.match(r'tools/build[\w.]*$', f) for f in changed): want.add('isa')
    for n, script in FAST_JOBS.items():
        if any(f.startswith('src/') or f == script or re.match(r'tests/(test_)?uc_\w+\.py$', f) for f in changed): want.add(n)
    return want


def run_gate_touched(base):
    """{suite script: why} from `gate emu-touched --base BASE` (the gate's own module / helper derivation, one source)"""
    cmd = ['cargo', 'run', '--release', '-q', '-p', 'gate', '--manifest-path', 'gate/Cargo.toml', '--', 'emu-touched', '--base', base, '--root', ROOT]
    with cpu_slots.slot('run_all --touched (cargo) %s' % os.path.basename(ROOT), lambda l: print('run_all: ' + l, flush=True)) as sl:   # a cargo build burns cores too
        if sl.waited >= 1: print('run_all: slot wait %.0fs (the cargo run below)' % sl.waited, flush=True)
        try: r = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        except OSError as e: sys.exit('run_all: --touched needs cargo on PATH (~/.cargo/bin): %s' % e)
    if r.returncode: sys.exit('run_all: gate emu-touched failed (exit %d):\n%s%s' % (r.returncode, r.stdout, r.stderr))
    if r.stderr.strip(): print(r.stderr.rstrip(), flush=True)
    return dict(l.split('\t', 1) for l in r.stdout.splitlines() if '\t' in l)


def changed_files(base):
    r = subprocess.run(['git', 'diff', '--name-only', '--no-renames', '%s...HEAD' % base], cwd=ROOT, stdout=subprocess.PIPE, universal_newlines=True)
    if r.returncode: sys.exit('run_all: git diff %s...HEAD failed' % base)
    return [l for l in r.stdout.splitlines() if l]


def log_jobs(logdir):
    """--from-logs: one finished job per <name>.<flavour>.log of an earlier run, with the exit status it recorded"""
    summ = {}
    sp = os.path.join(logdir, 'summary.txt')
    if os.path.exists(sp):
        for l in open(sp, errors='replace'):
            m = re.match(r'^(\S+)\s+(\S+)\s+(PASS|FAIL|SKIP)\s+\S+\s*(.*)$', l)
            if m: summ[(m.group(1), m.group(2))] = m.group(4).strip()
    jobs = []
    for f in sorted(glob.glob(os.path.join(logdir, '*.log'))):
        name, fl = os.path.basename(f)[:-4].rsplit('.', 1)
        out = open(f, errors='replace').read()
        m = re.search(r'^# exit (\S+)\s*\Z', out, re.M)
        if m: rc = None if m.group(1) == 'timeout' else int(m.group(1))
        else:                                                  # an older run: the summary says 'exit N' / 'timeout', else the exit was 0
            note = summ.get((name, fl), '')
            rc = None if note.startswith('timeout') else int(note.split()[1]) if re.match(r'exit \d+$', note) else 0
        verdict = SUITES[name[4:]][1] if name.startswith('emu_') and name[4:] in SUITES else 'rc'
        jobs.append(dict(name=name, flavour=fl, skip=None, verdict=verdict, est=0, secs=0.0, log=f, rc=rc, out=out))
    return jobs


def main():
    t_begin = time.time()
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--release', help='release build tag (or .xbe path)')
    ap.add_argument('--telem', help='--telem build tag (or .xbe path)')
    ap.add_argument('--ptagent', help='--playtest --agent build tag (or .xbe path); agent-only: playtest + telem suites')
    ap.add_argument('--study', help='--telem --study build tag (or .xbe path); only emu_tt uses it')
    ap.add_argument('--playtest', help='--playtest build tag (or .xbe path); emu_playtest + check_isa --playtest')
    ap.add_argument('-j', type=int, default=4, help='parallel jobs (default 4)')
    ap.add_argument('--timeout', type=float, default=1200, help='global per-suite timeout in seconds (default 1200); each suite also has its own wall, 2 x its est (D-proc-113)')
    ap.add_argument('--suites', help='comma list of suites to run (default: all), e.g. fps,perf,isa')
    ap.add_argument('--log-dir', help='default telemetry/run_all/<timestamp>')
    ap.add_argument('--res-ref', help='emu_res reference v2.2 .xbe (its .map next to it); default: builds/old/**/v2.2*.xbe')
    ap.add_argument('--ui-map', help='emu_menu input (default re/maps/ui.map)')
    ap.add_argument('--known', nargs='?', const=KNOWN_DEFAULT, default=None,
                    help='compare each suite with the per-check baseline (default tests/known_failures.txt): exit 1 on a NEW failing check, '
                         'a crash / early exit / timeout or fewer checks than recorded; known FAILs are named WARNs; lists rows that now pass')
    ap.add_argument('--no-known', action='store_true', help='with --touched: do not compare with the baseline')
    ap.add_argument('--touched', metavar='BASE', help='run only the suites the diff BASE...HEAD touches (uses `gate emu-touched`), --known on')
    ap.add_argument('--from-logs', metavar='DIR', help='judge the logs of an earlier run instead of running (no builds needed)')
    ap.add_argument('--write-known', nargs='?', const=KNOWN_DEFAULT, default=None, metavar='FILE',
                    help='after the run rewrite the baseline rows of the suites that ran (default tests/known_failures.txt)')
    ap.add_argument('--sig', help='with --write-known and a NEW crash row: the log substring that identifies the crash (#359); later crashes must print it')
    ap.add_argument('--reason', help='the reason line a NEW known FAIL / crash row needs with --write-known')
    ap.add_argument('--tier', choices=('full', 'quick'), default='full',
                    help='full (default, nightly): every suite on every flavour it supports. quick (fast): release + telem '
                         'only, the heavy suites (%s) on telem only' % ', '.join(sorted(HEAVY)))
    ap.add_argument('--list', action='store_true', help='print the suite / flavour pairs --tier would run, then exit (no builds needed)')
    a = ap.parse_args()
    a.t_begin = t_begin
    # The CPU occlusion checks live in emu_perf.py; accept the box gate's occ name.
    want = {('perf' if name == 'occ' else name) for name in a.suites.split(',')} if a.suites else None
    known = set(SUITES) | set(FAST_JOBS) | {'isa'}
    if want and want - known: ap.error('unknown suites: %s' % ', '.join(sorted(want - known)))
    if a.list: return list_pairs(a.tier, want)
    for k in ('res_ref', 'ui_map', 'log_dir', 'known', 'write_known', 'from_logs'):   # paths given relative to the caller's cwd
        if getattr(a, k): setattr(a, k, os.path.abspath(getattr(a, k)))
    if a.touched:
        if a.suites: ap.error('--touched and --suites both choose the suites')
        if a.from_logs: ap.error('--touched selects what to run; --from-logs runs nothing')
        if a.known is None and not a.no_known: a.known = KNOWN_DEFAULT
        touched = run_gate_touched(a.touched)
        want = wanted_jobs(set(touched), changed_files(a.touched))
        print('run_all: --touched %s: %s' % (a.touched, ', '.join('%s (%s)' % (k, v) for k, v in sorted(touched.items())) or 'no suite'), flush=True)
        print('run_all: jobs: %s' % (', '.join(sorted(want)) or 'none'), flush=True)
        if not want:
            print('run_all: nothing the diff touches; 0 FAIL')
            return
    if a.from_logs:
        jobs = log_jobs(a.from_logs)
        kd = load_known(a.known) if a.known else None
        for j in jobs:
            if want and ('isa' if j['name'] == 'check_isa' else j['name'].replace('emu_', '', 1)) not in want: j['skip'] = 'not selected'
            else: j['result'], j['why'], j['ev'] = judge_job(j, j['rc'], j['out'], kd)
        return report(jobs, time.time(), a.from_logs, a, write=False)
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
    plan = sorted((j for j in jobs if not j['skip'] and 'result' not in j), key=lambda j: -j['est'])
    print('run_all: planned %d jobs (est %d s of work, -j %d; each is killed at 2 x est, D-proc-113): %s' % (
        len(plan), sum(j['est'] for j in plan), a.j, ', '.join('%s x %s (est %ds)' % (j['name'], j['flavour'], j['est']) for j in plan) or 'none'), flush=True)
    t_start = time.time()
    todo = sorted((j for j in jobs if not j['skip'] and 'result' not in j), key=lambda j: -j['est'])   # longest first
    running = []
    a.known_data = load_known(a.known) if a.known else None
    try:
        loop(todo, running, logdir, a)
    except KeyboardInterrupt:
        for j in running: kill(j)
        raise
    report(jobs, t_start, logdir, a)


def loop(todo, running, logdir, a):
    a.slot_wait = 0.0; blocked = None; said = None           # D-proc-113: seconds with a job ready and no free box-wide CPU slot
    while todo or running:
        while todo and len(running) < max(1, a.j):
            slot = cpu_slots.try_acquire('run_all %s' % os.path.basename(ROOT))
            if slot is None:
                now = time.time()
                if blocked is None: blocked = now
                if said is None or now - said >= 30:
                    print('run_all: waiting for a free CPU slot (all %d busy; %d of my jobs running; waited %.0f s so far in this run)' %
                          (cpu_slots.pool_size(), len(running), a.slot_wait + now - blocked), flush=True)
                    said = now
                break
            nxt_wait = 0.0
            if blocked is not None: nxt_wait = time.time() - blocked; a.slot_wait += nxt_wait; blocked = None
            nxt = todo.pop(0); nxt['slot'] = slot; nxt['slot_wait'] = nxt_wait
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
            el, wall = time.time() - j['t0'], suite_wall(j)
            if rc is None and wall and wall <= a.timeout and el > wall:                # D-proc-113: past 2 x est (slot wait is not in el)
                j['over_wall'] = ('over its wall: %.0f s > %g x est %g s' % (el, WALL_X, j['est']) if WALL_X * j['est'] >= WALL_FLOOR
                                  else 'over its wall: %.0f s > %.0f s floor (est %g s, 2 x est is under the floor)' % (el, WALL_FLOOR, j['est']))
                rc = kill(j)
                if rc == -signal.SIGKILL: rc = None; j['timed_out'] = True     # our kill ended it
                else: j.pop('over_wall')                                       # it exited on its own just before the kill: judge it normally
            elif rc is None and el > a.timeout:
                kill(j); rc = None; j['timed_out'] = True
            elif rc is None:
                continue
            j['secs'] = time.time() - j['t0']; running.remove(j); j['slot'].release()
            rc = None if j.get('timed_out') else rc
            if j.get('over_wall'): j['fh'].write('\n# %s\n' % j['over_wall'])
            j['fh'].write('\n# exit %s\n' % ('timeout' if rc is None else rc)); j['fh'].close()   # --from-logs reads it back
            with open(j['log'], errors='replace') as lf: out = lf.read()
            j['result'], j['why'], j['ev'] = judge_job(j, rc, out, a.known_data)
            print('  %-4s %-10s %-8s %6.1fs wall (est %ds), slot wait %.0fs  %s' % (j['result'], j['name'], j['flavour'], j['secs'], j['est'],
                                                                                 j.get('slot_wait', 0.0), j['why'] if j['result'] != 'PASS' else ''), flush=True)


def report(jobs, t_start, logdir, a, write=True):
    wall = time.time() - t_start
    rows = ['tier: %s' % TIER_TEXT[a.tier], '%-10s %-8s %-6s %8s  %s' % ('suite', 'flavour', 'result', 'seconds', 'note')]
    for j in jobs:
        if j['skip']: rows.append('%-10s %-8s %-6s %8s  %s' % (j['name'], j['flavour'], 'SKIP', '-', j['skip']))
        else: rows.append('%-10s %-8s %-6s %8.1f  %s' % (j['name'], j['flavour'], j['result'], j['secs'], j['why']))
    nf = sum(1 for j in jobs if j.get('result') == 'FAIL')
    nw = sum(1 for j in jobs if j.get('result') == 'WARN')
    np_ = sum(1 for j in jobs if j.get('result') == 'PASS'); ns = sum(1 for j in jobs if j['skip'])
    touched_row = None
    if getattr(a, 'touched', None) and getattr(a, 't_begin', None):          # D-proc-113 (#346): --touched is one 10 minute step
        total = time.time() - a.t_begin
        if total > TOUCHED_WALL: nf += 1
        touched_row = ('--touched total wall %.0f s > %.0f s: FAIL, over the --touched wall' % (total, TOUCHED_WALL) if total > TOUCHED_WALL else
                       '--touched total wall %.0f s <= %.0f s (cargo emu-touched step and slot waits included)' % (total, TOUCHED_WALL))
    rows.append('%d PASS, %d WARN, %d FAIL, %d SKIP; wall %.0fs (-j %d); slot wait %.0fs (inside the wall: a job was ready and all %d box-wide CPU slots were busy; the job seconds above start after the slot)'
                % (np_, nw, nf, ns, wall, a.j, getattr(a, 'slot_wait', 0.0), cpu_slots.pool_size()))
    if touched_row: rows.append(touched_row)
    if a.known:                                                # D-proc-112: the per-check baseline
        kd = a.known_data if getattr(a, 'known_data', None) is not None else load_known(a.known)
        rows.append('known baseline %s: per suite, checks run (baseline), known FAILs, NEW fails' % os.path.relpath(a.known, ROOT))
        for j in jobs:
            ev = j.get('ev')
            if j['skip'] or not ev: continue
            kn = kd.get('%s/%s' % (j['name'], j['flavour'])) or {}
            if ev['result'] == 'PASS' and not ev['fixed']: continue
            rows.append('  %-22s %s: %d checks (baseline %s), %d known FAIL, %d NEW' % (
                '%s/%s' % (j['name'], j['flavour']), ev['result'], ev['n'], kn.get('count', '-'), len(ev['known']), len(ev['new'])))
            rows += ['    WARN known: %s  [%s]' % (k, kn.get('fails', {}).get(k, kn.get('job', ''))) for k in ev['known']]
            rows += ['    FAIL NEW: %s' % n for n in ev['new']]
            rows += ['    now passing, drop the row: %s' % f for f in ev['fixed']]
    table = '\n'.join(rows)
    print('\n' + table); print('logs: %s' % logdir)
    if write:
        if a.write_known: write_known(a.write_known, jobs, a.reason, a.sig)
        open(os.path.join(logdir, 'summary.txt'), 'w').write(table + '\n')
    elif a.write_known: write_known(a.write_known, jobs, a.reason, a.sig)
    sys.exit(1 if nf else 0)


KNOWN_FORMAT = ('''# Known failures: the per-check baseline of what is red on main (D-proc-112, #343). Tab-separated rows, one per line; `#` lines are comments.
#   checks <TAB> <suite>/<flavour> <TAB> <N>                      the suite printed N check lines (OK or FAIL) on main; fewer is a FAIL
#   fail   <TAB> <suite>/<flavour> <TAB> <check name> <TAB> <why>  that check FAILs on main (the text of its check line before OK / FAIL)
#   job    <TAB> <suite>/<flavour> <TAB> <why> [<TAB> <signature>] the suite as a whole is known to crash / time out / exit non-zero; with a
#          signature (a substring of the crash text in the log, e.g. `occ_frame refused the camera`) only a crash printing it is known, any
#          other crash FAILs (#359); a row without one accepts any crash (old rows)
# <suite> is the run_all job name (emu_gpu, emu_perf, check_isa ...). A suite / flavour with check lines needs a `checks` row. The rows only
# shrink: a fix deletes its row (tests/run_all.py --known lists rows that now pass); a row is added only by a PR whose body says why
# (`--write-known FILE --reason TEXT` writes it). run_all --known exits 1 on a NEW failing check, a crash / missing verdict line / timeout,
# a Traceback after the last check with exit != 0, more or fewer checks than recorded (the count changes only by --write-known), or checks
# with no row; known FAILs pass as named WARN lines. Only real product issues belong here; stale expectations and harness gaps get fixed
# instead. A check line is `  <name> OK|FAIL ...` with leading blanks: a zero-indent line (emu_ovfmt prints some) or a bare
# OK / FAIL word inside a name is not parsed (it fails closed: a FAIL there ends in a FAILED verdict line or a non-zero exit, a crash FAIL).''')


def load_known(path):
    """tests/known_failures.txt -> {'suite/flavour': {'count': N or None, 'fails': {check: why}, 'job': why or None}} (format: KNOWN_FORMAT)"""
    out = {}
    with open(path, encoding='utf-8') as fh: lines = fh.read().splitlines()
    for no, l in enumerate(lines, 1):
        if not l.strip() or l.lstrip().startswith('#'): continue
        f = l.split('\t')
        e = out.setdefault(f[1], dict(count=None, fails={}, job=None, sig=None)) if len(f) > 1 else None
        if f[0] == 'checks' and len(f) == 3 and f[2].isdigit(): e['count'] = int(f[2])
        elif f[0] == 'fail' and len(f) == 4 and f[2] and f[3].strip(): e['fails'][f[2]] = f[3].strip()
        elif f[0] == 'job' and len(f) in (3, 4) and f[2].strip() and (len(f) == 3 or f[3].strip()):
            e['job'] = f[2].strip(); e['sig'] = f[3].strip() if len(f) == 4 else None
        else: sys.exit('run_all: %s:%d: not a `checks` / `fail` / `job` row with tab-separated fields and a reason: %r' % (path, no, l[:80]))
    return out


def write_known(path, jobs, reason, sig=None):
    """rewrite the rows of the suite/flavours that ran (this run's checks, FAILs, crash) and keep every other row; a NEW fail / job row needs `reason`"""
    old = load_known(path) if os.path.exists(path) else {}
    head = open(path, encoding='utf-8').read().splitlines() if os.path.exists(path) else []
    head = [l for l in head if l.startswith('#')] if head else KNOWN_FORMAT.split('\n')
    for j in jobs:
        ev = j.get('ev')
        if j['skip'] or not ev: continue
        if j.get('over_wall'): continue          # D-proc-113: over its wall is never baselined; the old rows stay
        key = '%s/%s' % (j['name'], j['flavour']); o = old.get(key, {})
        e = dict(count=ev['n'] or None, fails={}, job=None, sig=None)
        for n in ev['failing']:
            why = o.get('fails', {}).get(n) or reason
            if not why: sys.exit('run_all: --write-known: %s: new FAIL %r needs --reason TEXT' % (key, n))
            e['fails'][n] = why
        if ev['struct']:
            e['job'] = o.get('job') or reason
            e['sig'] = o.get('sig') or sig
            if not e['job']: sys.exit('run_all: --write-known: %s: %s needs --reason TEXT' % (key, ev['struct']))
        old[key] = e
    rows = []
    for key in sorted(old):
        e = old[key]
        if e['count'] is not None: rows.append('checks\t%s\t%d' % (key, e['count']))
        rows += ['fail\t%s\t%s\t%s' % (key, n, w) for n, w in e['fails'].items()]
        if e['job']: rows.append('job\t%s\t%s' % (key, e['job']) + ('\t' + e['sig'] if e.get('sig') else ''))
    with open(path, 'w', encoding='utf-8', newline='\n') as fh: fh.write('\n'.join(head + rows) + '\n')
    print('run_all: wrote %d baseline row(s) to %s' % (len(rows), os.path.relpath(path, ROOT)))


if __name__ == '__main__':
    main()
