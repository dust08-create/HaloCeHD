#!/usr/bin/env python3
"""build_all.py - build every flavour of HEAD with the right flags / tags and print one bytes table with the delta vs main.

usage: python3 tools/build_all.py TAG [--opt O2|Os|O3] [--flavours r,p,t,s,pta] [--force] [--base main] [-j 2] [--owner-test] [--dbg-stats]
       python3 tools/build_all.py --clean-snap      (remove builds/.snap of this checkout: ~1 GB and its git worktree entry; tools/wt_setup.sh --remove DIR does it with the worktree)
--owner-test (task 215 F6): the OWNER A/B builds (build.py --owner-test: the owner pad switches compiled in): dev flavours only
(default p,t; release is refused), TAG must end in 'o' (t215co -> t215cop playtest, t215co telem); the table still compares with
the base's normal flavour.
--dbg-stats (#381, D-arch-117): build.py --dbg-stats on every chosen flavour (release included): PFDBG, the debug detail lines of the stats page; TAG
ends in 'd' (t381d -> t381dr release, t381dp playtest, t381d telem, t381ds study, t381dpta ptagent); with --owner-test the TAG ends in 'do' (t381do). The table still
compares with the base's normal flavour. Tag letters: o = owner test, d = dbg-stats; build.py refuses a tag without its letter.
Explicit --opt adds -o2/-os/-o3 after each flavour suffix and to the table filename; the base keeps its own default.

Flavour  key  build.py flags          tag
release  r    (none)                  <TAG>r
playtest p    --playtest              <TAG>p
telem    t    --telem                 <TAG>      (the HW build)
study    s    --telem --study         <TAG>s
ptagent  pta  --playtest --agent      <TAG>pta   (agent-only, never shipped; build.py requires "pta" in the tag)

--scratch (#253, mutation tests): builds the DIRTY tree with build.py --dirty, never reuses and overwrites builds/<tag>.*; the manifest says dirty, which
hw.ensure_build refuses (unless allow_dirty=True, which no job passes), so a scratch build does not reach the console through it. An empty-string argument is refused (a dropped / empty flavour used to become telem).
Builds a SNAPSHOT of HEAD (D-proc-113, #347: a persistent detached worktree builds/.snap, its own gate/target), so the working tree may
stay dirty (and be edited) during a long build; uncommitted edits are NOT in the build (a note says so). Every build.py process takes
one slot of the box-wide 6-slot CPU pool (tools/cpu_slots.py) and the slot wait is printed apart from the build time. A builds/<tag>.xbe of the same commit + flavour is reused;
one of another commit is refused unless --force. The --base ref (default main) is built once per sha into
<gate cache>/main-sizes/<sha12>/ (~/.cache/halo720-gate, $GATE_CACHE; #458; a temporary detached worktree, its own build.py defaults) and reused while that sha is unchanged;
a base flavour that does not build with its own default cave is retried with this tree's default (noted in the table).
Prints flavour, tag, cave used/size, asm part used/free (below OCC_OFF), C module used/free (to the cave end) and the
delta in used bytes vs base; writes the same table to builds/<TAG>.build_all.txt. Exit 1 if any flavour fails."""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import build                                                   # build.info(): the Rust build's tables
import deploy_safety as DS
import sysutil                                                 # #393: flock / process helpers that work on Windows too
import cpu_slots                                               # D-proc-113: the box-wide 6-slot CPU pool

FLAVOURS = [  # key, name, build.py flags, tag suffix
    ('r', 'release', [], 'r'), ('p', 'playtest', ['--playtest'], 'p'), ('t', 'telem', ['--telem'], ''),
    ('s', 'study', ['--telem', '--study'], 's'), ('pta', 'ptagent', ['--playtest', '--agent'], 'pta')]
CAVE_RE = re.compile(r'^cave 0x([0-9a-f]+)/0x([0-9a-f]+) bytes used', re.M)
PART_RE = re.compile(r'^asm part 0x([0-9a-f]+) of OCC_OFF 0x([0-9a-f]+) \((-?0x-?[0-9a-f]+) free\); C module 0x([0-9a-f]+) '
                     r'\((-?0x-?[0-9a-f]+) free', re.M)


def git(*args, cwd=ROOT):
    r = subprocess.run(['git', '-C', cwd] + list(args), capture_output=True, text=True, creationflags=DS.win_flags())
    return r.stdout.strip() if r.returncode == 0 else None


def hexint(s): return int(s.replace('0x-', '-0x'), 16) if '-' in s else int(s, 16)


def parse(out):
    """build.py stdout -> numbers dict, or None"""
    c, p = CAVE_RE.search(out), PART_RE.search(out)
    if not c or not p: return None
    return dict(cave_used=int(c.group(1), 16), cave_size=int(c.group(2), 16), asm_used=int(p.group(1), 16),
                occ_off=int(p.group(2), 16), asm_free=hexint(p.group(3)), c_used=int(p.group(4), 16), c_free=hexint(p.group(5)))


def from_manifest(js, flags):
    """numbers for a reused build of THIS tree (same commit: this tree's OCC_OFF applies)"""
    occ = build.info(*flags)['occ_off']
    return dict(cave_used=js['cave_used'], cave_size=js['cave_size'], asm_used=js['asm_used'], occ_off=occ,
                asm_free=occ - js['asm_used'], c_used=js['occ_size'], c_free=js['cave_size'] - occ - js['occ_size'])


SLOT_WAITS = []                                                # seconds each build process waited for a CPU slot (D-proc-113)


def run_build(root, tag, flags, out=None, force=False, extra=(), is_base=False):
    cmd = [sys.executable, os.path.join(root, 'tools', 'build.py'), tag] + flags + list(extra)
    if out: cmd += ['--out', out]
    if force: cmd.append('--force')
    with cpu_slots.slot('build_all %s %s' % (tag, os.path.basename(ROOT))) as sl:
        SLOT_WAITS.append(sl.waited)
        env = dict(os.environ)                                   # after the slot: it carries CPU_SLOTS_HELD, so build.py takes no second slot (#362)
        if is_base: env.pop('H720_COPT', None)                   # base uses its own default, never the experiment's level
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=root, env=env, creationflags=DS.win_flags())
    out_txt = r.stdout + r.stderr
    return (parse(out_txt) if r.returncode == 0 else None), out_txt


SNAP_TARGET_MAX = 3 << 30          # bytes: a builds/.snap/gate/target past this is dropped and reseeded from the checkout's (#362; a fresh seed is ~1 GB)


def seed_target(snap):
    """copy the checkout's warm gate/target into the snapshot (none there: the snapshot builds the gate itself)"""
    gt = os.path.join(ROOT, 'gate', 'target')                  # like tools/wt_setup.sh: a warm gate build, not 100 s of cargo
    if os.path.isdir(gt) and not os.path.exists(os.path.join(snap, 'gate', 'target')): shutil.copytree(gt, os.path.join(snap, 'gate', 'target'), symlinks=True)


def tree_bytes(path):
    n = 0                                                      # (no `du`: it is not on a plain Windows PATH)
    for d, _, files in os.walk(path):
        for f in files:
            try: n += os.lstat(os.path.join(d, f)).st_size
            except OSError: pass
    return n


def clean_snapshot(root=None):
    """remove builds/.snap of the checkout `root` (default this one): its `git worktree` entry, the directory (~1 GB of gate/target) and
    its lock file. `python3 tools/build_all.py --clean-snap`; tools/wt_setup.sh --remove DIR does it before removing the worktree."""
    root = root or ROOT; snap = os.path.join(root, 'builds', '.snap'); n = tree_bytes(snap) if os.path.isdir(snap) else 0
    os.makedirs(os.path.join(root, 'builds'), exist_ok=True)
    lk = open(os.path.join(root, 'builds', '.snap.lock'), 'a')       # the lock a running build_all holds: never delete a snapshot in use
    try: sysutil.lock_nb(lk.fileno())
    except OSError: sys.exit('build_all: builds/.snap is in use (another build_all holds builds/.snap.lock); not removed, try again when it ends')
    git('worktree', 'remove', '--force', snap, cwd=root)           # None when it is not (or no longer) a worktree: the rmtree below covers that
    shutil.rmtree(snap, ignore_errors=True); git('worktree', 'prune', cwd=root)
    try: os.remove(os.path.join(root, 'builds', '.snap.lock'))
    except OSError: pass
    lk.close()
    return n


SNAP = None                                                    # the HEAD snapshot worktree of this run (None: --scratch builds the tree itself)


def snapshot(head):
    """builds/.snap: a detached worktree at HEAD, kept between runs (its gate/target is warm); locked for the run, retargets build.py at it"""
    global SNAP
    snap = os.path.join(ROOT, 'builds', '.snap'); os.makedirs(os.path.join(ROOT, 'builds'), exist_ok=True)
    lk = open(os.path.join(ROOT, 'builds', '.snap.lock'), 'a')       # kept open (and so locked) until this process ends
    try: sysutil.lock_nb(lk.fileno())
    except OSError:
        print('build_all: waiting for another build_all of this checkout (builds/.snap.lock)', file=sys.stderr, flush=True); sysutil.lock_wait(lk.fileno())
    if os.path.exists(os.path.join(snap, '.git')):
        if git('checkout', '-q', '-f', '--detach', head, cwd=snap) is None: sys.exit('build_all: cannot update the snapshot %s' % snap)
        git('clean', '-fdq', cwd=snap)
        gt = os.path.join(snap, 'gate', 'target')                    # bounded per worktree: one snapshot, and its cache is reseeded past the cap
        src = os.path.join(ROOT, 'gate', 'target')                   # only when the source is itself under the cap: else every run would re-copy it
        if os.path.isdir(gt) and tree_bytes(gt) > SNAP_TARGET_MAX and (not os.path.isdir(src) or tree_bytes(src) <= SNAP_TARGET_MAX):
            print('build_all: %s is over %d GB; dropping and reseeding it' % (gt, SNAP_TARGET_MAX >> 30), file=sys.stderr, flush=True)
            shutil.rmtree(gt, ignore_errors=True); seed_target(snap)
    else:
        shutil.rmtree(snap, ignore_errors=True); git('worktree', 'prune', cwd=ROOT)
        if git('worktree', 'add', '--detach', '-q', snap, head, cwd=ROOT) is None: sys.exit('build_all: git worktree add %s failed' % snap)
        seed_target(snap)
    os.makedirs(os.path.join(snap, 'base'), exist_ok=True)
    link = os.path.join(snap, 'base', 'defaultHaloCE.xbe')
    if os.path.lexists(link): os.remove(link)
    sysutil.link_file(os.path.join(ROOT, 'base', 'defaultHaloCE.xbe'), link)   # (Windows without symlink rights: a hard link or a copy)
    SNAP = snap
    build.ROOT = snap                                               # build.info() / isa_flags() read the snapshot's tables, not the edited tree's
    build.CLI = build.CLI[:build.CLI.index('--manifest-path') + 1] + [os.path.join(snap, 'gate', 'Cargo.toml')] + build.CLI[build.CLI.index('--manifest-path') + 2:-1] + [snap]
    return snap


def branch_flavour(key, name, flags, tag, head, force, opt=None, scratch=False):
    js_path = os.path.join(ROOT, 'builds', tag + '.json')
    if scratch: force = True                                        # a mutation build is never reused (the tree under it changed) and may overwrite its tag
    if os.path.exists(os.path.join(ROOT, 'builds', tag + '.xbe')) and os.path.exists(js_path) and not force:
        with open(js_path) as stream: js = json.load(stream)
        if (js.get('commit') == head and not js.get('dirty') and js.get('flags', {}).get('flavour') == name
                and js.get('flags', {}).get('opt', 'O2') == build.info(*(['--opt', opt] if opt else []))['opt']
                and bool(js.get('flags', {}).get('owner_test')) == ('--owner-test' in flags)
                and bool(js.get('flags', {}).get('dbg_stats')) == ('--dbg-stats' in flags)):
            return from_manifest(js, flags), 'reused'
        return None, 'builds/%s.xbe has different commit / flavour / optimization (new TAG or --force)' % tag
    nums, out = (run_build(ROOT, tag, flags, force=force, extra=(['--opt', opt] if opt else []) + ['--dirty']) if scratch else
                 run_build(SNAP, tag, flags, out=os.path.join(ROOT, 'builds', tag + '.xbe'), force=force, extra=(['--opt', opt] if opt else [])))
    return nums, ('' if nums else last_err(out))


def last_err(out):
    lines = [l for l in out.strip().splitlines() if l.strip() and not l.startswith(('ld: warning', 'cc1: note'))]
    return (lines or ['no output'])[-1][:90]


def base_tag(sha, tag):
    """a base tag as long as TAG (BUILD_TAG is in the asm part, so a longer tag would show up as a byte delta)"""
    return ('m' + sha + 'x' * len(tag))[:len(tag)]


def base_numbers(ref, sha, want, jobs, tag):
    """{flavour name: (numbers, note)} for ref, cached in <gate cache>/main-sizes/<sha12>/summary.json (#458: the gate's one shared cache folder; the last 3 shas are kept)"""
    sizes = os.path.join(os.environ.get('GATE_CACHE') or os.path.expanduser('~/.cache/halo720-gate'), 'main-sizes')
    cdir = os.path.join(sizes, sha[:12]); summ = os.path.join(cdir, 'summary.json')
    have = json.load(open(summ)) if os.path.exists(summ) else {}
    if os.path.isdir(cdir): os.utime(cdir)                      # a hit counts as a use: the order of the last 3 is last USED
    ck = lambda f: '%s:%d' % (f[1], len(tag))                  # cache key: flavour + tag length
    todo = [f for f in want if ck(f) not in have]
    if todo:
        if sysutil.WIN and not os.environ.get('H720_TOOLCHAIN'):   # #328: the base tree in %TEMP% is outside the project, so pass this tree's toolchain
            cc = sysutil.tool('cc')
            if os.path.isabs(cc): os.environ['H720_TOOLCHAIN'] = os.path.dirname(cc)
        os.makedirs(cdir, exist_ok=True)
        olds = sorted((d for d in os.listdir(sizes) if os.path.join(sizes, d) != cdir), key=lambda d: os.path.getmtime(os.path.join(sizes, d)), reverse=True)
        for old in olds[2:]:   # keep the last 3 USED shas (this one and 2 more); one used in the last 15 min may be in a run's hands (no lock here): kept
            if time.time() - os.path.getmtime(os.path.join(sizes, old)) > 15 * 60: shutil.rmtree(os.path.join(sizes, old), ignore_errors=True)
        wt = tempfile.mkdtemp(prefix='h720-base-'); os.rmdir(wt)
        if git('worktree', 'add', '--detach', '-q', wt, sha) is None: sys.exit('build_all: git worktree add %s failed' % sha[:12])
        try:
            os.makedirs(os.path.join(wt, 'base'), exist_ok=True)
            sysutil.link_file(os.path.join(ROOT, 'base', 'defaultHaloCE.xbe'), os.path.join(wt, 'base', 'defaultHaloCE.xbe'))
            def one(f):
                key, name, flags, suf = f; btag = base_tag(sha, tag) + suf
                out = os.path.join(cdir, btag + '.xbe')
                nums, txt = run_build(wt, btag, flags, out=out, force=True, is_base=True)
                if nums: return ck(f), nums, ''
                cs = build.info()['cave_sizes'][name]          # e.g. main's stale ptagent default: use this tree's
                nums, txt2 = run_build(wt, btag, flags, out=out, force=True, extra=['--cave-size', hex(cs)], is_base=True)
                return ck(f), nums, ('base default failed (%s); built with --cave-size 0x%x' % (last_err(txt), cs) if nums else last_err(txt2))
            with ThreadPoolExecutor(jobs) as ex:
                for name, nums, note in ex.map(one, todo): have[name] = [nums, note]
        finally:
            git('worktree', 'remove', '--force', wt)
        json.dump(have, open(summ, 'w'), indent=1)
    return have, cdir


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    empty = [i for i, x in enumerate(sys.argv[1:], 1) if not x.strip()]
    if empty: ap.error('argument %d is an empty string: PowerShell / wsl drop or default it (an empty flavour used to become telem); name it or leave it out' % empty[0])
    ap.add_argument('tag');
    ap.add_argument('--scratch', action='store_true', help='mutation tests: build the DIRTY tree (build.py --dirty), always rebuild and overwrite builds/<tag>.* (no reuse); the manifest says dirty, which hw.ensure_build refuses to deploy')
    ap.add_argument('--flavours', default=None, help='default r,p,t,s,pta (--owner-test: p; the S5c stats page switch is playtest only)')
    ap.add_argument('--owner-test', action='store_true', help='OWNER A/B builds (build.py --owner-test): dev flavours only, TAG ends in "o"')
    ap.add_argument('--dbg-stats', action='store_true', help='PFDBG on every chosen flavour (build.py --dbg-stats): the debug detail lines of the stats page; TAG ends in "d" ("do" with --owner-test)')
    ap.add_argument('--opt', choices=build.OPT_LEVELS, help='C optimization; appends level after each flavour suffix')
    ap.add_argument('--force', action='store_true', help='rebuild / overwrite existing builds/<tag>.* of this TAG')
    ap.add_argument('--base', default='main', help='ref to compare against (default main)')
    ap.add_argument('-j', type=int, default=2, help='parallel builds (default 2)')
    a = ap.parse_args()
    head = git('rev-parse', 'HEAD')
    if head is None: sys.exit('build_all: not a git tree')
    if not a.scratch: snapshot(head)
    try:
        I = build.info('--tag', a.tag, *(['--opt', a.opt] if a.opt else []))
        opt, table_tag = I['opt'], I['tag']
        tagged_opt = opt if a.opt is not None or opt != 'O2' else None
        # Accept an already suffixed TAG, but put the flavour before that suffix.
        tag_root = a.tag[:-len('-' + opt.lower())] if tagged_opt and a.tag.endswith('-' + opt.lower()) else a.tag
    except ValueError as e: ap.error(str(e))
    keys = (a.flavours if a.flavours is not None else ('p' if a.owner_test else 'r,p,t,s,pta')).split(',')
    bad = [k for k in keys if k not in [f[0] for f in FLAVOURS]]
    if bad: ap.error('unknown flavours %s (use r,p,t,s,pta)' % ','.join(bad))
    if a.owner_test and 'r' in keys: ap.error('--owner-test: release is never built with the owner switches')
    if a.owner_test and not tag_root.endswith('o'): ap.error('--owner-test: TAG must end in "o" (e.g. t215co)')
    if a.dbg_stats and not (tag_root.endswith('d') or (a.owner_test and tag_root.endswith('do'))): ap.error('--dbg-stats: TAG must end in "d" ("do" with --owner-test), e.g. t381d')
    if 'pta' in a.tag: ap.error('TAG must not contain "pta" (build_all appends it for the ptagent flavour only)')
    if a.dbg_stats and 'pta' in keys:
        print('build_all: --dbg-stats is not supported on ptagent (it has no room in its cave for the debug lines): the pta flavour is dropped', file=sys.stderr); keys = [k for k in keys if k != 'pta']
    want = [f for f in FLAVOURS if f[0] in keys]
    status = git('status', '--porcelain')
    if status is None: sys.exit('build_all: not a git tree')
    if status and not a.scratch: print('build_all: the working tree is dirty; building the snapshot of HEAD %s without these edits (--scratch builds the dirty tree):\n%s' % (head[:8], status), file=sys.stderr)
    if a.scratch and status: print('build_all --scratch: building the DIRTY tree (builds/*.json say dirty; hw.ensure_build refuses to deploy them):\n' + status, file=sys.stderr)
    sha = git('rev-parse', a.base + '^{commit}')
    if not sha: sys.exit('build_all: unknown --base %s' % a.base)
    os.makedirs(os.path.join(ROOT, 'builds'), exist_ok=True)

    with ThreadPoolExecutor(max(1, a.j)) as ex:
        futs = []
        for f in want:
            tag = build.info('--tag', tag_root + f[3], *(['--opt', tagged_opt] if tagged_opt else []))['tag']
            flags = f[2] + (['--owner-test'] if a.owner_test else []) + (['--dbg-stats'] if a.dbg_stats else [])
            futs.append((f, tag, ex.submit(branch_flavour, f[0], f[1], flags, tag, head, a.force, tagged_opt, a.scratch)))
        res = [(f, tag, *fu.result()) for f, tag, fu in futs]
    base, cdir = base_numbers(a.base, sha, want, max(1, a.j), table_tag)

    hdr = '%-8s %-18s %-17s %-17s %-17s %8s %8s %8s  %s' % ('flavour', 'tag', 'cave used/size', 'asm used/free', 'C used/free',
                                                         'd cave', 'd asm', 'd C', 'note')
    rows = ['HEAD %s (-%s) vs %s %s (base default; cache %s)' % (head[:8], opt, a.base, sha[:8], os.path.relpath(cdir, ROOT)), hdr]
    failed = 0; notes = []
    for (key, name, flags, suf), tag, nums, note in res:
        bn, bnote = (base.get('%s:%d' % (name, len(table_tag))) or [None, 'not built'])
        if bnote: notes.append('base %s: %s' % (name, bnote))
        if not nums:
            failed += 1; rows.append('%-8s %-18s FAILED: %s' % (name, tag, note)); continue
        d = lambda k: ('%+d' % (nums[k] - bn[k])) if bn else '-'
        rows.append('%-8s %-18s %-17s %-17s %-17s %8s %8s %8s  %s' % (
            name, tag, '0x%x/0x%x' % (nums['cave_used'], nums['cave_size']), '0x%x/0x%x' % (nums['asm_used'], nums['asm_free']),
            '0x%x/0x%x' % (nums['c_used'], nums['c_free']), d('cave_used'), d('asm_used'), d('c_used'), note))
        if name == 'release' and bn and nums['cave_used'] > bn['cave_used']:
            notes.append('RELEASE GREW by %d bytes vs %s (release must stay as tight as possible: justify or fix)' % (nums['cave_used'] - bn['cave_used'], a.base))
        notes.append('%s image end 0x%x' % (name, I['org'] + nums['cave_size']))
    if SLOT_WAITS: notes.append('slot wait (box-wide CPU pool, D-proc-113; not in the build time): longest %.0f s, sum %.0f s over %d build process(es)' % (max(SLOT_WAITS), sum(SLOT_WAITS), len(SLOT_WAITS)))
    rows += notes + ['%d flavour(s) built, %d failed' % (len(res) - failed, failed)]
    table = '\n'.join(rows)
    print(table)
    open(os.path.join(ROOT, 'builds', table_tag + '.build_all.txt'), 'w').write(table + '\n')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
