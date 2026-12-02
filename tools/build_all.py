#!/usr/bin/env python3
"""build_all.py - build every flavour of HEAD with the right flags / tags and print one bytes table with the delta vs main.

usage: python3 tools/build_all.py TAG [--opt O2|Os|O3] [--flavours r,p,t,s,pta] [--force] [--base main] [-j 2] [--owner-test]
--owner-test (task 215 F6): the OWNER A/B builds (build.py --owner-test: the owner pad switches compiled in): dev flavours only
(default p,t; release is refused), TAG must end in 'o' (t215co -> t215cop playtest, t215co telem); the table still compares with
the base's normal flavour.
Explicit --opt adds -o2/-os/-o3 after each flavour suffix and to the table filename; the base keeps its own default.

Flavour  key  build.py flags          tag
release  r    (none)                  <TAG>r
playtest p    --playtest              <TAG>p
telem    t    --telem                 <TAG>      (the HW build)
study    s    --telem --study         <TAG>s
ptagent  pta  --playtest --agent      <TAG>pta   (agent-only, never shipped; build.py requires "pta" in the tag)

--scratch (#253, mutation tests): builds the DIRTY tree with build.py --dirty, never reuses and overwrites builds/<tag>.*; the manifest says dirty, which
hw.ensure_build refuses (unless allow_dirty=True, which no job passes), so a scratch build does not reach the console through it. An empty-string argument is refused (a dropped / empty flavour used to become telem).
Refuses a dirty tree (like build.py, without --scratch) before building anything. A builds/<tag>.xbe of the same commit + flavour is reused;
one of another commit is refused unless --force. The --base ref (default main) is built once per sha into
builds/.main_<sha12>/ (a temporary detached worktree, its own build.py defaults) and reused while that sha is unchanged;
a base flavour that does not build with its own default cave is retried with this tree's default (noted in the table).
Prints flavour, tag, cave used/size, asm part used/free (below OCC_OFF), C module used/free (to the cave end) and the
delta in used bytes vs base; writes the same table to builds/<TAG>.build_all.txt. Exit 1 if any flavour fails."""
import argparse, json, os, re, shutil, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import build                                                   # build.info(): the Rust build's tables

FLAVOURS = [  # key, name, build.py flags, tag suffix
    ('r', 'release', [], 'r'), ('p', 'playtest', ['--playtest'], 'p'), ('t', 'telem', ['--telem'], ''),
    ('s', 'study', ['--telem', '--study'], 's'), ('pta', 'ptagent', ['--playtest', '--agent'], 'pta')]
CAVE_RE = re.compile(r'^cave 0x([0-9a-f]+)/0x([0-9a-f]+) bytes used', re.M)
PART_RE = re.compile(r'^asm part 0x([0-9a-f]+) of OCC_OFF 0x([0-9a-f]+) \((-?0x-?[0-9a-f]+) free\); C module 0x([0-9a-f]+) '
                     r'\((-?0x-?[0-9a-f]+) free', re.M)


def git(*args, cwd=ROOT):
    r = subprocess.run(['git', '-C', cwd] + list(args), capture_output=True, text=True)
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


def run_build(root, tag, flags, out=None, force=False, extra=()):
    cmd = [sys.executable, os.path.join(root, 'tools', 'build.py'), tag] + flags + list(extra)
    if out: cmd += ['--out', out]
    if force: cmd.append('--force')
    env = dict(os.environ)
    if root != ROOT: env.pop('H720_COPT', None)                  # base uses its own default, never the experiment's level
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=root, env=env)
    out_txt = r.stdout + r.stderr
    return (parse(out_txt) if r.returncode == 0 else None), out_txt


def branch_flavour(key, name, flags, tag, head, force, opt=None, scratch=False):
    js_path = os.path.join(ROOT, 'builds', tag + '.json')
    if scratch: force = True                                        # a mutation build is never reused (the tree under it changed) and may overwrite its tag
    if os.path.exists(os.path.join(ROOT, 'builds', tag + '.xbe')) and os.path.exists(js_path) and not force:
        with open(js_path) as stream: js = json.load(stream)
        if (js.get('commit') == head and not js.get('dirty') and js.get('flags', {}).get('flavour') == name
                and js.get('flags', {}).get('opt', 'O2') == build.info(*(['--opt', opt] if opt else []))['opt']
                and bool(js.get('flags', {}).get('owner_test')) == ('--owner-test' in flags)):
            return from_manifest(js, flags), 'reused'
        return None, 'builds/%s.xbe has different commit / flavour / optimization (new TAG or --force)' % tag
    nums, out = run_build(ROOT, tag, flags, force=force, extra=(['--opt', opt] if opt else []) + (['--dirty'] if scratch else []))
    return nums, ('' if nums else last_err(out))


def last_err(out):
    lines = [l for l in out.strip().splitlines() if l.strip() and not l.startswith(('ld: warning', 'cc1: note'))]
    return (lines or ['no output'])[-1][:90]


def base_tag(sha, tag):
    """a base tag as long as TAG (BUILD_TAG is in the asm part, so a longer tag would show up as a byte delta)"""
    return ('m' + sha + 'x' * len(tag))[:len(tag)]


def base_numbers(ref, sha, want, jobs, tag):
    """{flavour name: (numbers, note)} for ref, cached in builds/.main_<sha12>/summary.json"""
    cdir = os.path.join(ROOT, 'builds', '.main_' + sha[:12]); summ = os.path.join(cdir, 'summary.json')
    have = json.load(open(summ)) if os.path.exists(summ) else {}
    ck = lambda f: '%s:%d' % (f[1], len(tag))                  # cache key: flavour + tag length
    todo = [f for f in want if ck(f) not in have]
    if todo:
        os.makedirs(cdir, exist_ok=True)
        for old in os.listdir(os.path.join(ROOT, 'builds')):     # one base cache at a time
            if old.startswith('.main_') and old != os.path.basename(cdir): shutil.rmtree(os.path.join(ROOT, 'builds', old), ignore_errors=True)
        wt = tempfile.mkdtemp(prefix='h720-base-'); os.rmdir(wt)
        if git('worktree', 'add', '--detach', '-q', wt, sha) is None: sys.exit('build_all: git worktree add %s failed' % sha[:12])
        try:
            os.makedirs(os.path.join(wt, 'base'), exist_ok=True)
            os.symlink(os.path.join(ROOT, 'base', 'defaultHaloCE.xbe'), os.path.join(wt, 'base', 'defaultHaloCE.xbe'))
            def one(f):
                key, name, flags, suf = f; btag = base_tag(sha, tag) + suf
                out = os.path.join(cdir, btag + '.xbe')
                nums, txt = run_build(wt, btag, flags, out=out, force=True)
                if nums: return ck(f), nums, ''
                cs = build.info()['cave_sizes'][name]          # e.g. main's stale ptagent default: use this tree's
                nums, txt2 = run_build(wt, btag, flags, out=out, force=True, extra=['--cave-size', hex(cs)])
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
    ap.add_argument('--flavours', default=None, help='default r,p,t,s,pta (--owner-test: p,t)')
    ap.add_argument('--owner-test', action='store_true', help='OWNER A/B builds (build.py --owner-test): dev flavours only, TAG ends in "o"')
    ap.add_argument('--opt', choices=build.OPT_LEVELS, help='C optimization; appends level after each flavour suffix')
    ap.add_argument('--force', action='store_true', help='rebuild / overwrite existing builds/<tag>.* of this TAG')
    ap.add_argument('--base', default='main', help='ref to compare against (default main)')
    ap.add_argument('-j', type=int, default=2, help='parallel builds (default 2)')
    a = ap.parse_args()
    try:
        I = build.info('--tag', a.tag, *(['--opt', a.opt] if a.opt else []))
        opt, table_tag = I['opt'], I['tag']
        tagged_opt = opt if a.opt is not None or opt != 'O2' else None
        # Accept an already suffixed TAG, but put the flavour before that suffix.
        tag_root = a.tag[:-len('-' + opt.lower())] if tagged_opt and a.tag.endswith('-' + opt.lower()) else a.tag
    except ValueError as e: ap.error(str(e))
    keys = (a.flavours if a.flavours is not None else ('p,t' if a.owner_test else 'r,p,t,s,pta')).split(',')
    bad = [k for k in keys if k not in [f[0] for f in FLAVOURS]]
    if bad: ap.error('unknown flavours %s (use r,p,t,s,pta)' % ','.join(bad))
    if a.owner_test and 'r' in keys: ap.error('--owner-test: release is never built with the owner switches')
    if a.owner_test and not tag_root.endswith('o'): ap.error('--owner-test: TAG must end in "o" (e.g. t215co)')
    if 'pta' in a.tag: ap.error('TAG must not contain "pta" (build_all appends it for the ptagent flavour only)')
    want = [f for f in FLAVOURS if f[0] in keys]
    status = git('status', '--porcelain')
    if status is None: sys.exit('build_all: not a git tree')
    if status and not a.scratch: sys.exit('refusing to build: working tree is dirty:\n' + status + '\ncommit first, or --scratch for a throw-away mutation build (never deployed)')
    if a.scratch and status: print('build_all --scratch: building the DIRTY tree (builds/*.json say dirty; hw.ensure_build refuses to deploy them):\n' + status, file=sys.stderr)
    head = git('rev-parse', 'HEAD'); sha = git('rev-parse', a.base + '^{commit}')
    if not sha: sys.exit('build_all: unknown --base %s' % a.base)
    os.makedirs(os.path.join(ROOT, 'builds'), exist_ok=True)

    with ThreadPoolExecutor(max(1, a.j)) as ex:
        futs = []
        for f in want:
            tag = build.info('--tag', tag_root + f[3], *(['--opt', tagged_opt] if tagged_opt else []))['tag']
            flags = f[2] + (['--owner-test'] if a.owner_test else [])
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
        end = I['org'] + nums['cave_size']; hw = I['hw_image_end']
        notes.append('%s image end 0x%x vs HW-checked 0x%x (%+d bytes)%s' %
                     (name, end, hw, end - hw, '; WARNING: task-008 page-table check required' if end > hw else ''))
    rows += notes + ['%d flavour(s) built, %d failed' % (len(res) - failed, failed)]
    table = '\n'.join(rows)
    print(table)
    open(os.path.join(ROOT, 'builds', table_tag + '.build_all.txt'), 'w').write(table + '\n')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
