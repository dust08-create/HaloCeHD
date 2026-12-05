#!/usr/bin/env python3
"""cpu_slots.py - the box-wide CPU slot pool (D-proc-113, #347): 6 slots, one per busy core, shared by every agent's
test runs (tests/run_all.py), builds (tools/build_all.py) and the gate (gate/crates/gate/src/pool.rs).

A slot is an exclusive flock on <dir>/slot<i>. A process that burns a core (an emulator suite, a build.py) takes one slot
for its life and releases it when done; a run that finds none free waits and reports the wait apart from its wall, so a
wall figure measures the work and not the neighbours. The lock dies with its holder (a killed run frees its slot), and
Python opens descriptors close-on-exec, so a leftover child never keeps a slot.

The gate keeps its whole-run lock (#74) and takes ALL slots after it, so a gate wall is measured on an idle box (its jobs
are multi-threaded cargo and test runs: one slot per job would hide the load); a process started by a holder of all the
slots (CPU_SLOTS_HELD=<pid>:<dir> of a live ancestor) takes none, so a host test run inside the gate cannot deadlock. A process that holds ONE slot exports the same marker for its
children (#362): they take none (build.py under build_all), and a full gate / `gate with-lock` / `--fix-codemap` started under it
refuses at once with a message (the gate needs all slots, one is its ancestor's); the marker is cooperative, a cleared one is not caught.

Environment: CPU_SLOTS_DIR (default /home/claude/.cache/cpu-slots, else ~/.cache/cpu-slots), CPU_SLOTS_N (default 6).

usage as a library:  with cpu_slots.slot('what') as s: ...   (s.waited = seconds waited)
usage as a command:  python3 tools/cpu_slots.py run [--who TEXT] -- CMD ARGS...   (one slot for CMD)
                     python3 tools/cpu_slots.py status                            (who holds which slot)"""
import fcntl, os, subprocess, sys, threading, time

N_DEFAULT = 6
POLL = 0.2
REPORT_EVERY = 30.0
HELD_ENV = 'CPU_SLOTS_HELD'


def pool_dir():
    d = os.environ.get('CPU_SLOTS_DIR')
    if d: return d
    return '/home/claude/.cache/cpu-slots' if os.path.isdir('/home/claude') else os.path.expanduser('~/.cache/cpu-slots')


def pool_size():
    try: return max(1, int(os.environ.get('CPU_SLOTS_N', N_DEFAULT)))
    except ValueError: return N_DEFAULT


def _parent(pid):
    try:
        with open('/proc/%d/stat' % pid) as f: return int(f.read().rsplit(')', 1)[1].split()[1])
    except (OSError, ValueError, IndexError): return 0


def inherited():
    """True when a live ancestor holds every slot of this pool (CPU_SLOTS_HELD=<pid>:<dir>), as the gate does for its jobs"""
    v = os.environ.get(HELD_ENV, '')
    pid, _, d = v.partition(':')
    try: pid = int(pid)
    except ValueError: return False
    if pid <= 1 or os.path.realpath(d) != os.path.realpath(pool_dir()): return False
    cur = os.getpid()
    for _ in range(4096):
        cur = _parent(cur)
        if cur <= 0: return False
        if cur == pid: return True
    return False


_mark_lock = threading.Lock(); _marks = 0; _mark_prev = None


def _mark(delta):
    """While this process holds a slot, CPU_SLOTS_HELD=<pid>:<dir> is in its environment (#362), so everything it starts rides on that slot: a
    build.py under a build_all slot takes no second one, and a full gate / `gate with-lock` refuses instead of waiting for all slots forever.
    Counted: a run_all with several job slots keeps the marker until the last is released; the previous value comes back then."""
    global _marks, _mark_prev
    with _mark_lock:
        if delta > 0 and _marks == 0: _mark_prev = os.environ.get(HELD_ENV)
        _marks += delta
        if _marks > 0: os.environ[HELD_ENV] = '%d:%s' % (os.getpid(), pool_dir())
        elif _mark_prev is None: os.environ.pop(HELD_ENV, None)
        else: os.environ[HELD_ENV] = _mark_prev


class Slot:
    def __init__(self, fd, index, waited):
        self.fd, self.index, self.waited = fd, index, waited
        if fd is not None: _mark(+1)

    def release(self):
        if self.fd is not None:
            try: os.close(self.fd)                      # closing drops the flock
            except OSError: pass
            self.fd = None
            _mark(-1)

    def __enter__(self): return self
    def __exit__(self, *exc): self.release()


def _note(fd, who):
    try:
        os.ftruncate(fd, 0); os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, ('%s, pid %d, since unix %d' % (who, os.getpid(), time.time())).encode())
    except OSError: pass


def try_acquire(who, waited=0.0):
    """a free slot or None (never blocks)"""
    if inherited(): return Slot(None, -1, 0.0)
    d = pool_dir(); os.makedirs(d, exist_ok=True)
    for i in range(pool_size()):
        fd = os.open(os.path.join(d, 'slot%d' % i), os.O_RDWR | os.O_CREAT, 0o666)
        try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd); continue
        _note(fd, who)
        return Slot(fd, i, waited)
    return None


def holder(i):
    try:
        with open(os.path.join(pool_dir(), 'slot%d' % i)) as f: return f.read().strip()
    except OSError: return ''


def acquire(who, say=None):
    """a slot, waiting for one; say(line) gets a line when the wait starts and every 30 s. Slot.waited = seconds waited"""
    t0 = time.time(); last = None
    while True:
        s = try_acquire(who, time.time() - t0)
        if s: return s
        if say and (last is None or time.time() - last >= REPORT_EVERY):
            who_now = '; '.join(sorted({h for h in (holder(i) for i in range(pool_size())) if h})[:3])
            say('waiting for a free CPU slot (all %d busy: %s); waited %.0f s so far' % (pool_size(), who_now or 'holders unknown', time.time() - t0))
            last = time.time()
        time.sleep(POLL)


def slot(who, say=None): return acquire(who, say or (lambda l: print('cpu_slots: ' + l, file=sys.stderr, flush=True)))


def main(argv):
    if argv[:1] == ['status']:
        os.makedirs(pool_dir(), exist_ok=True)
        for i in range(pool_size()):
            fd = os.open(os.path.join(pool_dir(), 'slot%d' % i), os.O_RDWR | os.O_CREAT, 0o666)
            try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); print('slot%d free' % i)
            except OSError: print('slot%d busy: %s' % (i, holder(i)))
            os.close(fd)
        return 0
    if argv[:1] == ['run']:
        a = argv[1:]; who = 'cpu_slots run'
        if a[:1] == ['--who'] and len(a) > 1: who, a = a[1], a[2:]
        if a[:1] == ['--']: a = a[1:]
        if not a: print(__doc__.split('\n\n')[-1], file=sys.stderr); return 2
        with slot(who) as s:
            print('cpu_slots: slot wait %.1f s' % s.waited, file=sys.stderr, flush=True)
            return subprocess.call(a)
    print(__doc__.split('\n\n')[-1], file=sys.stderr); return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
