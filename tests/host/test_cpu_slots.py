#!/usr/bin/env python3
"""D-proc-113 (#347): the box-wide CPU slot pool, on real processes. Two concurrent tests/run_all.py invocations (the real run_all.py
and tools/cpu_slots.py, copied into a scratch tree with sleeping fast jobs; nothing stubs the pool or the runner) share a pool of 2 slots
(CPU_SLOTS_N=2, the same code path as the box's 6): the jobs of both runs together never exceed the pool, both runs print their slot
wait apart from the wall, and the slot a finished or killed holder had is free again. The default pool is 6 slots."""
import os, re, shutil, signal, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOB = '''import fcntl, os, sys, time
c = os.path.join(os.environ['CPU_SLOTS_DIR'], 'count')
def bump(d):
    fd = os.open(c, os.O_RDWR | os.O_CREAT); fcntl.flock(fd, fcntl.LOCK_EX)
    v = (int(os.read(fd, 20) or 0) + d); os.lseek(fd, 0, 0); os.ftruncate(fd, 0); os.write(fd, b'%d' % v)
    if d > 0:
        with open(c + '.max', 'a') as m: m.write('%d\\n' % v)
    os.close(fd)
bump(1); time.sleep(float(os.environ.get('JOB_SECS', '1.5'))); bump(-1)
'''


def env_for(d, n=2):
    e = dict(os.environ, CPU_SLOTS_DIR=str(d / 'slots'), CPU_SLOTS_N=str(n), JOB_SECS='1.5')
    e.pop('CPU_SLOTS_HELD', None)
    return e


class CpuSlots(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix='cpuslots-'))
        (self.d / 'slots').mkdir()
        (self.d / 'tools').mkdir(); (self.d / 'tests').mkdir()
        shutil.copy(ROOT / 'tools' / 'cpu_slots.py', self.d / 'tools')
        shutil.copy(ROOT / 'tests' / 'run_all.py', self.d / 'tests')
        for n in ('test_uc_prof64.py', 'test_uc_wcread.py'): (self.d / 'tests' / n).write_text(JOB)   # the two FAST_JOBS of run_all.py
        self.addCleanup(shutil.rmtree, self.d, True)

    def run_all(self, tag, n=2):
        return subprocess.Popen([sys.executable, str(self.d / 'tests' / 'run_all.py'), '--suites', 'test_uc_prof64,test_uc_wcread', '-j', '2',
                                 '--log-dir', str(self.d / ('log' + tag))], env=env_for(self.d, n), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_two_runs_never_exceed_the_pool(self):
        a, b = self.run_all('a'), self.run_all('b')              # 4 jobs asking for 2 slots
        (oa, _), (ob, _) = a.communicate(timeout=120), b.communicate(timeout=120)
        self.assertEqual((a.returncode, b.returncode), (0, 0), oa + ob)
        peaks = [int(x) for x in (self.d / 'slots' / 'count.max').read_text().split()]
        self.assertEqual(len(peaks), 4, peaks)
        self.assertEqual(max(peaks), 2, 'jobs running together: %s (pool 2)' % peaks)   # the pool is used fully and never exceeded
        # the run's own total is the summary line ('; slot wait Ns (inside the wall'); the per-job lines also say 'slot wait Ns' (#346)
        self.assertTrue(all(re.search(r'; slot wait \d+s \(inside', o) for o in (oa, ob)), oa + ob)
        waits = [float(re.search(r'; slot wait (\d+)s \(inside', o).group(1)) for o in (oa, ob)]
        self.assertGreaterEqual(max(waits), 1.0, 'a run with 2 of 4 jobs waiting for a slot must report it: %s\n%s%s' % (waits, oa, ob))
        self.assertIn('waiting for a free CPU slot', oa + ob)

    def test_one_run_alone_does_not_wait(self):
        a = self.run_all('a', 2)
        out, _ = a.communicate(timeout=120)
        self.assertEqual(a.returncode, 0, out)
        self.assertIn('slot wait 0s', out)

    def test_a_killed_holder_frees_its_slot(self):
        holder = subprocess.Popen([sys.executable, str(ROOT / 'tools' / 'cpu_slots.py'), 'run', '--', 'sleep', '60'], env=env_for(self.d, 1),
                                  stderr=subprocess.DEVNULL, start_new_session=True)
        t0 = time.time()
        while 'busy' not in subprocess.run([sys.executable, str(ROOT / 'tools' / 'cpu_slots.py'), 'status'], env=env_for(self.d, 1),
                                           capture_output=True, text=True).stdout:
            self.assertLess(time.time() - t0, 20, 'the holder never took the slot')
            time.sleep(0.1)
        waiter = subprocess.Popen([sys.executable, str(ROOT / 'tools' / 'cpu_slots.py'), 'run', '--', 'true'], env=env_for(self.d, 1),
                                  stderr=subprocess.PIPE, text=True)
        time.sleep(1.0)
        self.assertIsNone(waiter.poll(), 'the waiter ran while the only slot was held')
        holder.send_signal(signal.SIGKILL)                       # the flock dies with its holder (its sleep child does not keep it: close-on-exec)
        err = waiter.communicate(timeout=30)[1]
        os.killpg(holder.pid, signal.SIGKILL); holder.wait()     # the orphaned sleep
        self.assertEqual(waiter.returncode, 0, err)
        self.assertRegex(err, r'slot wait [1-9]')

    def test_build_all_builds_the_head_snapshot_not_the_dirty_tree(self):
        """a dirty working tree no longer blocks build_all: it builds builds/.snap, a worktree at HEAD (real git), and points build.py at it"""
        sys.path.insert(0, str(ROOT / 'tools'))
        import build, build_all
        repo = self.d / 'repo'
        g = lambda *a: subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-C', str(repo)] + list(a), check=True, capture_output=True, text=True)
        repo.mkdir(); g('init', '-q'); (repo / 'f.txt').write_text('head\n'); (repo / 'base').mkdir(); (repo / 'base' / 'defaultHaloCE.xbe').write_text('x')
        g('add', 'f.txt'); g('commit', '-qm', 'one'); (repo / 'f.txt').write_text('dirty edit\n')
        head = g('rev-parse', 'HEAD').stdout.strip()
        saved = (build.ROOT, list(build.CLI), build_all.ROOT, build_all.SNAP)
        try:
            build_all.ROOT = str(repo)
            snap = build_all.snapshot(head)
            self.assertEqual((Path(snap) / 'f.txt').read_text(), 'head\n')       # the snapshot is HEAD, the tree keeps its edit
            self.assertEqual((repo / 'f.txt').read_text(), 'dirty edit\n')
            self.assertEqual(build.CLI[-1], snap); self.assertIn(snap, build.CLI[build.CLI.index('--manifest-path') + 1])
            (repo / 'f.txt').write_text('head\n'); (repo / 'g.txt').write_text('two\n'); g('add', 'g.txt'); g('commit', '-qm', 'two')
            head2 = g('rev-parse', 'HEAD').stdout.strip()
            self.assertEqual(build_all.snapshot(head2), snap)                       # the next run updates the same worktree
            self.assertEqual((Path(snap) / 'g.txt').read_text(), 'two\n')
        finally:
            build.ROOT, build.CLI[:], build_all.ROOT, build_all.SNAP = saved[0], saved[1], saved[2], saved[3]
            build.CLI[:] = saved[1]

    def test_the_default_pool_is_six_slots(self):
        e = {k: v for k, v in os.environ.items() if not k.startswith('CPU_SLOTS')}
        r = subprocess.run([sys.executable, '-c', 'import sys; sys.path.insert(0, %r); import cpu_slots; print(cpu_slots.pool_size())' % str(ROOT / 'tools')],
                           env=e, capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), '6', r.stderr)

    def test_a_process_under_a_full_holder_takes_no_slot(self):
        # the gate holds every slot and tells its jobs so (CPU_SLOTS_HELD=<live ancestor pid>:<dir>): they must not wait on it
        hold = ['import os,subprocess,sys; sys.path.insert(0,%r); import cpu_slots' % str(ROOT / 'tools'),
                'e=dict(os.environ,CPU_SLOTS_HELD="%d:%s" % (os.getpid(), cpu_slots.pool_dir()))',
                'sys.exit(subprocess.call([sys.executable,%r,"run","--","true"],env=e))' % str(ROOT / 'tools' / 'cpu_slots.py')]
        full = subprocess.Popen([sys.executable, str(ROOT / 'tools' / 'cpu_slots.py'), 'run', '--', sys.executable, '-c', '; '.join(hold)],
                                env=env_for(self.d, 1), stderr=subprocess.PIPE, text=True)
        err = full.communicate(timeout=30)[1]
        self.assertEqual(full.returncode, 0, err)                # it would wait forever on its own ancestor's only slot otherwise

    def test_a_slot_holder_marks_its_children_and_they_take_no_second_slot(self):
        """#362: the holder of one slot exports CPU_SLOTS_HELD=<pid>:<dir>; a cpu_slots run under it (as build.py is under build_all) takes none,
        so a pool of ONE slot does not deadlock; and the marker is gone again once the slot is released"""
        cs = str(ROOT / 'tools' / 'cpu_slots.py')
        r = subprocess.run([sys.executable, cs, 'run', '--', sys.executable, cs, 'run', '--', sys.executable, '-c',
                            'import os; print(os.environ["CPU_SLOTS_HELD"])'], env=env_for(self.d, 1), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout.strip(), r'^\d+:%s$' % re.escape(str(self.d / 'slots')))
        code = ('import os,sys; sys.path.insert(0,%r); import cpu_slots as c; a=os.environ.get("CPU_SLOTS_HELD"); '
                's1=c.try_acquire("x"); m1=os.environ.get("CPU_SLOTS_HELD"); s2=c.try_acquire("y"); s1.release(); m2=os.environ.get("CPU_SLOTS_HELD"); s2.release(); '
                'print(a, m1 is not None, m2 is not None, os.environ.get("CPU_SLOTS_HELD"))' % str(ROOT / 'tools'))
        r = subprocess.run([sys.executable, '-c', code], env=env_for(self.d, 2), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), 'None True True None', r.stderr)     # counted: kept until the last slot of the process goes

    def test_build_py_is_pooled_by_wrapping_it_and_takes_no_second_slot(self):
        """#362: build.py is not pooled itself (it is the build pipeline archcheck pins as product; docs/modules/tooling.md): a direct build is wrapped,
        `cpu_slots.py run -- python3 tools/build.py ...`, which holds the one slot while the build runs (a fake `cargo` that reports the pool stands for
        the build, not for the slot), and build.py under that slot takes none: a pool of ONE slot does not deadlock"""
        (self.d / 'bin').mkdir()
        shutil.copy(ROOT / 'tools' / 'build.py', self.d / 'tools')
        cargo = self.d / 'bin' / 'cargo'
        cargo.write_text('#!/bin/sh\n%s %s status\n' % (sys.executable, self.d / 'tools' / 'cpu_slots.py')); cargo.chmod(0o755)
        e = dict(env_for(self.d, 1), PATH='%s:%s' % (self.d / 'bin', os.environ['PATH']))
        r = subprocess.run([sys.executable, str(self.d / 'tools' / 'cpu_slots.py'), 'run', '--who', 'wrapper', '--', sys.executable,
                            str(self.d / 'tools' / 'build.py'), 't1'], env=e, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('slot0 busy: wrapper', r.stdout)

    def _repo(self):
        repo = self.d / 'repo'
        g = lambda *a: subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-C', str(repo)] + list(a), check=True, capture_output=True, text=True)
        repo.mkdir(); g('init', '-q'); (repo / 'f.txt').write_text('head\n'); (repo / 'base').mkdir(); (repo / 'base' / 'defaultHaloCE.xbe').write_text('x')
        (repo / '.gitignore').write_text('gate/target/\nbuilds/\n')               # as the real repo: the cache is ignored, so `git clean` leaves it
        g('add', 'f.txt', '.gitignore'); g('commit', '-qm', 'one')
        return repo, g, g('rev-parse', 'HEAD').stdout.strip()

    def test_the_snapshot_is_bounded_and_cleaned_with_its_worktree_entry(self):
        """#362: builds/.snap is one worktree per checkout whose gate/target is dropped and reseeded past SNAP_TARGET_MAX; clean_snapshot removes
        the directory, the `git worktree` entry and the lock"""
        sys.path.insert(0, str(ROOT / 'tools'))
        import build, build_all
        repo, g, head = self._repo()
        (repo / 'gate' / 'target').mkdir(parents=True); (repo / 'gate' / 'target' / 'warm').write_text('w')
        saved = (build.ROOT, list(build.CLI), build_all.ROOT, build_all.SNAP, build_all.SNAP_TARGET_MAX)
        try:
            build_all.ROOT = str(repo)
            snap = Path(build_all.snapshot(head))
            self.assertEqual((snap / 'gate' / 'target' / 'warm').read_text(), 'w')
            (snap / 'gate' / 'target' / 'bloat').write_text('b' * 5000)
            build_all.snapshot(head); self.assertTrue((snap / 'gate' / 'target' / 'bloat').exists())   # under the cap: kept warm
            build_all.SNAP_TARGET_MAX = 1000
            build_all.snapshot(head)
            self.assertFalse((snap / 'gate' / 'target' / 'bloat').exists())        # over the cap: dropped
            self.assertEqual((snap / 'gate' / 'target' / 'warm').read_text(), 'w')  # and reseeded
            self.assertIn(str(snap), g('worktree', 'list').stdout)
            self.assertGreater(build_all.clean_snapshot(str(repo)), 0)
            self.assertFalse(snap.exists()); self.assertFalse((repo / 'builds' / '.snap.lock').exists())
            self.assertNotIn('.snap', g('worktree', 'list').stdout)                # no git worktree entry left
        finally:
            build.ROOT, build_all.ROOT, build_all.SNAP, build_all.SNAP_TARGET_MAX = saved[0], saved[2], saved[3], saved[4]
            build.CLI[:] = saved[1]

    def test_wt_setup_remove_takes_the_snapshot_and_the_worktree_away(self):
        """#362: tools/wt_setup.sh --remove DIR removes DIR's builds/.snap worktree entry and DIR itself, keeps the branch, refuses the main checkout"""
        repo, g, head = self._repo()
        wt = self.d / 'wt'
        g('worktree', 'add', '-q', '-b', 'task/x', str(wt))
        (wt / 'builds').mkdir(); subprocess.run(['git', '-C', str(wt), 'worktree', 'add', '--detach', '-q', str(wt / 'builds' / '.snap')], check=True)
        (wt / 'builds' / '.snap' / 'junk').write_text('j')
        sh = str(ROOT / 'tools' / 'wt_setup.sh')
        r = subprocess.run(['bash', sh, '--remove', str(repo)], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0); self.assertTrue(repo.exists())     # the main checkout is never removed
        r = subprocess.run(['bash', sh, '--remove', str(wt)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(wt.exists())
        out = g('worktree', 'list').stdout
        self.assertNotIn('.snap', out); self.assertNotIn(str(wt), out)
        self.assertIn('task/x', g('branch').stdout)

    def test_a_snapshot_in_use_is_never_removed(self):
        """#362 review: builds/.snap.lock held by a running build_all (a real flock in another process) makes clean_snapshot and wt_setup --remove refuse"""
        sys.path.insert(0, str(ROOT / 'tools'))
        import build_all
        repo, g, head = self._repo()
        wt = self.d / 'wt2'
        g('worktree', 'add', '-q', '-b', 'task/y', str(wt))
        (wt / 'builds').mkdir(); subprocess.run(['git', '-C', str(wt), 'worktree', 'add', '--detach', '-q', str(wt / 'builds' / '.snap')], check=True)
        holder = subprocess.Popen([sys.executable, '-c', 'import fcntl,sys,time; f=open(sys.argv[1],"a"); fcntl.flock(f,fcntl.LOCK_EX); print("held",flush=True); time.sleep(60)',
                                   str(wt / 'builds' / '.snap.lock')], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), 'held')
            r = subprocess.run(['bash', str(ROOT / 'tools' / 'wt_setup.sh'), '--remove', str(wt)], capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0); self.assertIn('in use', r.stderr)
            self.assertTrue((wt / 'builds' / '.snap').is_dir())
            with self.assertRaises(SystemExit) as cm: build_all.clean_snapshot(str(wt))
            self.assertIn('in use', str(cm.exception)); self.assertTrue((wt / 'builds' / '.snap').is_dir())
        finally:
            holder.kill(); holder.wait()
        r = subprocess.run(['bash', str(ROOT / 'tools' / 'wt_setup.sh'), '--remove', str(wt)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr); self.assertFalse(wt.exists())

    def test_no_reseed_when_the_source_cache_is_itself_over_the_cap(self):
        """#362 review: an over-cap checkout gate/target is not re-copied on every run"""
        sys.path.insert(0, str(ROOT / 'tools'))
        import build, build_all
        repo, g, head = self._repo()
        (repo / 'gate' / 'target').mkdir(parents=True); (repo / 'gate' / 'target' / 'big').write_text('b' * 5000)
        saved = (build.ROOT, list(build.CLI), build_all.ROOT, build_all.SNAP, build_all.SNAP_TARGET_MAX)
        try:
            build_all.ROOT = str(repo)
            snap = Path(build_all.snapshot(head))
            (snap / 'gate' / 'target' / 'marker').write_text('m')
            build_all.SNAP_TARGET_MAX = 1000                                   # both caches are over it
            build_all.snapshot(head)
            self.assertTrue((snap / 'gate' / 'target' / 'marker').exists())     # kept, not dropped and re-copied
        finally:
            build.ROOT, build_all.ROOT, build_all.SNAP, build_all.SNAP_TARGET_MAX = saved[0], saved[2], saved[3], saved[4]
            build.CLI[:] = saved[1]


if __name__ == '__main__':
    unittest.main()
