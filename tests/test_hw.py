#!/usr/bin/env python3
"""test_hw.py - tools/hw.py against a mock xbox_agent (mailbox + status.json around hw.Sim). Plain unittest,
no console, no unicorn; measured on WSL (6 cores): ~330 s idle (#73), --quick (the lease, mount and core cases; for the PC mount) not re-measured.   python3 tests/test_hw.py [--quick] [-k pattern]
HW_TEST_DIR=<dir> puts the scratch dirs there, e.g. ../agent/hw_test on the PC mount: the lease race tests then
check O_CREAT|O_EXCL on that file system (nothing there is deleted afterwards; the VM cannot delete).
On the PC mount run it in chunks (each < ~90 s there): --quick --group lease | misc | console1 | console2 | console3 | console5 | console6 .. console15
(console4 = the tests --quick skips). The allowances scale with the measured file latency of HW_TEST_DIR. Slow-mount simulation in the cloud: HW_TEST_IODELAY=0.03 (s per file operation, hw.py and the mock), + HW_TEST_JITTER=J
(0..J s more per operation, 1 in 20 a 5 x J burst; the PC-mount reproduction: IODELAY=0.15 JITTER=0.05); with it the
full suite needs HW_TEST_TS=0.06 (the --quick groups pass at the default). The allowances (mailbox, snapshot, speed
verify, get / put file I/O) scale with the WORST measured operation and the measured s per MB. HW_TEST_TS=<scale> (default 0.02): console time per logical second; raise it if a slow mount makes tests flaky."""
import contextlib, glob, io, json, math, multiprocessing, os, random, re, shutil, signal, struct, subprocess, sys, tempfile, threading, time, unittest
if threading.current_thread() is threading.main_thread():
    signal.signal(signal.SIGINT, signal.default_int_handler)   # #73: under nohup / setsid SIGINT is inherited as ignored; the `run` tests send it to their tool
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import hw
from unittest import mock
PC_, JL_ = hw.PLAYER_COUNT, hw.JOIN_LIST

QUICK = '--quick' in sys.argv
if QUICK: sys.argv.remove('--quick')
TS = float(os.environ.get('HW_TEST_TS', 0.02))       # console time runs 50x faster (hw.TS scales hw's waits and the Sim)
HW = [sys.executable, os.path.join(ROOT, 'tools', 'hw.py')]
slow = unittest.skipIf(QUICK, '--quick: the mount-relevant core only')
IODELAY = float(os.environ.get('HW_TEST_IODELAY', 0))  # s per file operation in the scratch dirs: simulates the PC mount
JITTER = float(os.environ.get('HW_TEST_JITTER', 0))    # + uniform 0..JITTER s per operation, and 1 in 20 operations a
                                                     # burst of 5 x JITTER (the real mount is bursty: PC run of 294ad88)


def _measure_latency():
    """the scratch file system's own cost per file operation (the PC mount: ~10-50 ms, bursty), measured once as the
    WORST of 20 operations (the allowances must cover the slow ones, not the mean), and its bulk cost in s per MB"""
    d = tempfile.mkdtemp(prefix='hwt_lat_', dir=os.environ.get('HW_TEST_DIR')); worst = 0.0
    for i in range(5):
        p = os.path.join(d, 'f%d' % i)
        for op in (lambda: open(p, 'w').write('x'), lambda: os.stat(p), lambda: os.listdir(d), lambda: os.path.exists(p)):
            t = time.time(); op(); worst = max(worst, time.time() - t)
    t = time.time()
    with open(os.path.join(d, 'big'), 'wb') as f: f.write(bytes(1 << 20))
    with open(os.path.join(d, 'big'), 'rb') as f: f.read()
    per_mb = time.time() - t
    shutil.rmtree(d, ignore_errors=True)
    return worst, per_mb


_W, _PER_MB = _measure_latency()
LAT = IODELAY + JITTER * 1.5 + _W                    # s per file op, simulated + real worst: the allowances scale with it
# #73: the real-clock allowances are sized so that PC load cannot flip a result. Measured (WSL, 6 cores, 36 busy loops + 2 cargo test
# loops + 5 suites at once): sleep overshoot <= 6 ms, a process spawn p99 100 ms; and, idle or loaded alike, the whole WSL VM freezes for 4.66 s every ~82 s
# (gap probe: 01:39:28, 01:40:50, 01:42:13): every real-clock wait shorter than ~5 s that spans one expires although nothing was slow.
# A reply or a heartbeat arrives as soon as it is written (a passing case does not wait for the allowance); only the cases that expect NO
# reply pay it in full, so the floor costs wall time only there. Floors: MAILBOX 6 s (production 5 s), SNAP_IO 6 s (production 2 s): above the 4.7 s VM stall measured above.
MAILBOX_S = max(6.0, 25 * LAT)                       # hw.MAILBOX_S here (production 5 s): the mock's round trip in real s
MOUNT_S_PER_MB = 3 * _PER_MB + 0.5                   # hw.MOUNT_S_PER_MB: the mock writes / reads get / put files there
os.environ['HW_MOUNT_S_PER_MB'] = str(MOUNT_S_PER_MB)  # (CLI and `run` children too)


def _slowed(f):
    def g(p, *a, **k):
        if 'hwt_' in str(p):
            time.sleep(IODELAY + (random.uniform(0, JITTER) if random.random() > 0.05 else 5 * JITTER))
        return f(p, *a, **k)
    return g


if IODELAY or JITTER:                                # hw.py and the mock both pay it (open, listdir, stat/exists, ...)
    import builtins
    builtins.open = _slowed(builtins.open)
    for _n in ('listdir', 'replace', 'rename', 'remove', 'makedirs', 'open', 'stat', 'utime'): setattr(os, _n, _slowed(getattr(os, _n)))


@contextlib.contextmanager
def quiet():
    """#73: cases that expect NO reply / no heartbeat (a dead or hung console, a frozen agent). A host freeze only makes a wait longer, it
    cannot make an answer appear, so a short limit cannot false-fail here; the 6 s floors are for the cases that expect an answer."""
    m, n = hw.MAILBOX_S, hw.SNAP_IO_S; hw.MAILBOX_S, hw.SNAP_IO_S = 0.5, 0.3
    try: yield
    finally: hw.MAILBOX_S, hw.SNAP_IO_S = m, n


def mark_mock(ag):
    """#110: a mock agent dir carries hw.MOCK_MARK, which is how hw.py tells it from the real agent's (it refuses the mailbox outside a bridge job otherwise)"""
    os.makedirs(ag, exist_ok=True)
    with open(os.path.join(ag, hw.MOCK_MARK), 'w') as f: f.write('mock\n')
    return ag


def tmpdir(): return mark_mock(tempfile.mkdtemp(prefix='hwt_', dir=os.environ.get('HW_TEST_DIR')))


class MockAgent:
    """xbox_agent.py's mailbox and status.json, the console is a hw.Sim. Reproduces the PC mount: status.json
    rewrites look like delete + gap (+ sometimes a truncated file) + write; results are written partially first."""
    def __init__(s, ag, sim):
        s.ag, s.sim, s.stop, s.freeze, s.busy, s.pub = ag, sim, False, False, None, 0
        sim.proj = os.path.dirname(os.path.abspath(ag))                 # the agent's local= root (Halo720Project)
        mark_mock(ag)
        for d in ('inbox', 'done'): os.makedirs(os.path.join(ag, d), exist_ok=True)
        s.th = [threading.Thread(target=f, daemon=True) for f in (s.status_loop, s.mailbox)]
        for t in s.th: t.start()

    def status_loop(s):
        while not s.stop:
            if not s.freeze:
                d = json.dumps(dict(s.sim.status(), busy={'cmd': s.busy})); st = os.path.join(s.ag, 'status.json')
                try: os.remove(st)
                except (FileNotFoundError, PermissionError): pass       # (the PC mount may not allow deletes)
                time.sleep(0.003)
                if random.random() < 0.5:
                    with open(st, 'w') as f: f.write(d[:random.randrange(len(d))])
                    time.sleep(0.003)
                with open(st + '.tmp', 'w') as f: f.write(d)
                os.replace(st + '.tmp', st); s.pub += 1
            time.sleep(TS)

    def settle(s, min_s=0.0, n=2, limit=60.0):
        """#73: status.json shows the sim's present state: at least `min_s` real s (console time that must pass) AND `n` complete
        publishes after this call, however long a loaded PC takes (a fixed sleep of a few 20 ms steps raced the publisher thread)"""
        end = time.time() + limit; want = s.pub + n; time.sleep(min_s)
        while not s.freeze and s.pub < want and time.time() < end: time.sleep(0.005)

    def mailbox(s):
        while not s.stop:
            for p in sorted(glob.glob(os.path.join(s.ag, 'inbox', '*.json'))):
                try:
                    with open(p) as f: c = json.load(f)
                except (ValueError, OSError): continue                  # #73: a command file still being written (empty / partial) or already taken: next poll
                os.replace(p, os.path.join(s.ag, 'done', c['id'] + '.cmd.json'))
                s.busy = c['id']; r = s.sim.cmd(c); r['id'] = c['id']
                if c['cmd'] == 'deploy_net' and r.get('ok'):
                    with open(os.path.join(s.ag, 'deployed.txt'), 'a') as f: f.write('2026-11-18T12:00:00 %s\n' % c['xbe'])
                d, res = json.dumps(r), os.path.join(s.ag, 'done', c['id'] + '.result.json')
                with open(res, 'w') as f: f.write(d[:random.randrange(len(d))])
                time.sleep(0.003)
                with open(res, 'w') as f: f.write(d)
                s.busy = None
            time.sleep(0.002)

    def close(s):
        s.stop = True
        for t in s.th: t.join(2)


def readlog(ag):
    with open(os.path.join(ag, 'hw_log.jsonl')) as f: return [json.loads(l) for l in f]


def reset_hw(ag):
    hw.AG, hw.LEASE, hw.TS, hw.DRY, hw.DEADLINE, hw.MOD = ag, None, TS, None, None, ROOT
    hw.ALLOW_GUARDED = hw.START_PAUSE = False; hw.OWNER = hw.TOKEN = None
    # #73: BUDGET / MARGIN stay small only as lease bounds (ttl >= 2 x BUDGET lets the short-lease cases use ttl 5-20 s): the in-process
    # tests run with DEADLINE None, so BUDGET is no wall limit here; the wall limits are the MAILBOX_S / SNAP_IO_S / READ_JSON_S floors below
    hw.BUDGET, hw.MARGIN, hw.VOID_AGE, hw.PROBE_EVERY = 0.5, 0.1, 10.0, 60.0
    hw.MAILBOX_S, hw.SNAP_IO_S, hw.MOUNT_S_PER_MB = MAILBOX_S, max(6.0, 10 * LAT), MOUNT_S_PER_MB
    hw.READ_JSON_S = 12.0                            # the mock rewrites status.json as delete + gap + write; a host stall inside the gap is 4.7 s
    del hw._VPAD[:]; del hw._LCACHE[:]; hw._KEEP[0] = 0.0; hw.COMPACT = 50


def cli(*args, **env):
    r = subprocess.run(HW + list(args), capture_output=True, text=True, cwd=ROOT, env=dict(os.environ, **env))
    return r.returncode, json.loads(r.stdout)


class CrashHuntJobs(unittest.TestCase):
    def test_command_job_requires_deployed_and_stops_on_failure(s):
        import runpy
        job = os.path.join(ROOT, 'tools', 'measure', 'hw_cmds_job.py')
        args = [job, '--crash-hunt', 'ensure_build', 'candidate', ';;', 'poke', 'symbol', '00']
        with mock.patch.object(sys, 'argv', args), mock.patch.object(hw, 'acquire', return_value={'token': 'fake'}), \
             mock.patch.object(hw, 'release'), mock.patch.object(subprocess, 'call', return_value=1) as call, \
             mock.patch.dict(os.environ):
            with s.assertRaises(SystemExit) as end: runpy.run_path(job, run_name='__main__')
        s.assertEqual(end.exception.code, 1)
        s.assertEqual(call.call_count, 1)
        s.assertEqual(call.call_args.args[0][-3:], ['ensure_build', 'candidate', '--require-deployed'])


# ------------------------------------------------------------------------------------------------ lease
def _race(lease, owner, barrier, q):
    hw.LEASE = lease; barrier.wait()
    try: hw.acquire(owner, 'race'); q.put(owner)
    except hw.HwError: q.put(None)


def _slow(stall, ev, q):
    """with stall > 0: the lease record's write stalls after its O_EXCL create (and says so on `ev`); without: acquire once `ev` is set.
    #73: the second acquirer starts on the event, not after a fixed delay a loaded PC can overrun"""
    if stall:
        real = json.dumps
        def slow(o, *a, **k):
            if isinstance(o, dict) and 'nonce' in o: ev.set(); time.sleep(stall)
            return real(o, *a, **k)
        hw.json.dumps = slow
    else: ev.wait(60)
    try: hw.acquire('S%g' % stall, 't'); q.put(('S%g' % stall, True))
    except hw.HwError as e: q.put(('S%g' % stall, str(e)[:60]))


def _gate(barrier, q):
    barrier.wait()
    try: hw._probe_gate(); q.put(True)
    except hw.ConsoleDown as e: q.put(str(e)[-40:])


class Lease(unittest.TestCase):
    def setUp(s): s.ag = tmpdir(); reset_hw(s.ag)
    def tearDown(s): shutil.rmtree(s.ag, ignore_errors=True)

    def race(s, n, rounds):
        ctx = multiprocessing.get_context('fork')
        for r in range(rounds):
            lease = os.path.join(s.ag, 'race%d.json' % r); b = ctx.Barrier(n); q = ctx.Queue()
            ps = [ctx.Process(target=_race, args=(lease, 'p%d' % i, b, q)) for i in range(n)]
            for p in ps: p.start()
            for p in ps: p.join(30)
            won = [w for w in (q.get(timeout=5) for _ in ps) if w]
            s.assertEqual(len(won), 1, 'round %d: winners %s' % (r, won))
            hw.LEASE = lease; s.assertEqual(hw.lease_status()['owner'], won[0])

    def test_race_two_processes(s): s.race(2, 5 if QUICK else 25)

    @slow
    def test_race_six_processes(s): s.race(6, 5)

    def slow_writer(s, stall, void_age):
        hw.VOID_AGE = void_age; ctx = multiprocessing.get_context('fork'); q = ctx.Queue()
        ev = ctx.Event(); ps = [ctx.Process(target=_slow, args=(stall, ev, q)), ctx.Process(target=_slow, args=(0, ev, q))]
        for p in ps: p.start()
        for p in ps: p.join(30)
        return dict(q.get(timeout=5) for _ in ps)

    def test_slow_writer_no_false_acquire(s):
        r = s.slow_writer(5.0, 60.0)                       # B finds A's record still empty: waits, then sees A (#73: stall 5 s, void age 60 s: both far from a PC stall)
        s.assertEqual(r['S5'], True); s.assertIn('held by S5', r['S0'])
        s.assertEqual(hw.lease_status()['owner'], 'S5')

    def test_slow_writer_overtaken(s):
        r = s.slow_writer(8.0, 0.5)                        # A's write stalls past VOID_AGE: B wins, A finds out (#73: B has 7.5 s to arrive before A writes)
        s.assertEqual(r['S0'], True); s.assertIn('overtaken', r['S8'])
        s.assertEqual(hw.lease_status()['owner'], 'S0')

    def test_old_void_record_is_fast(s):
        hw.acquire('A', 't'); n = hw.lease_status()['n']
        p = os.path.join(os.path.splitext(hw.lease_path())[0] + '.d', '%08d.json' % (n + 1))
        open(p, 'w').close(); os.utime(p, (time.time() - 60, time.time() - 60))     # its writer died long ago
        hw.VOID_AGE = 40.0                                                                # #73: the slow path would wait this long; 20 s is far above any stall, far below it
        t0 = time.time(); s.assertEqual(hw.lease_status()['owner'], 'A'); hw.need(); s.assertLess(time.time() - t0, 20)   # not VOID_AGE
        s.assertEqual(hw.renew()['n'], n + 2)

    def test_ttl_validation(s):
        hw.BUDGET = 150
        for t in (0, -5, 299, 'x'): s.assertRaisesRegex(hw.HwError, 'ttl', hw.acquire, 'A', 't', t)
        s.assertAlmostEqual(hw.acquire('A', 't', 300)['remaining_s'], 300, delta=60)         # #73: the ttl, minus however long the call took on a loaded PC
        s.assertRaisesRegex(hw.HwError, 'ttl', hw.renew, None, None, 10)
        rc, out = cli('--owner', 'B', '--agent-dir', s.ag, 'lease', 'acquire', 'ttl=-5'); s.assertEqual(rc, 1); s.assertIn('ttl', out['error'])

    def test_wrong_owner_refused(s):
        ta = hw.acquire('A', 't')['token']
        s.assertRaisesRegex(hw.HwError, 'held by A', hw.acquire, 'B', 't')
        s.assertRaisesRegex(hw.HwError, 'held by A', hw.acquire, 'B', 't', force=True)    # force needs expiry
        s.assertRaisesRegex(hw.HwError, 'not your lease', hw.renew, 'B', 'x')
        s.assertRaisesRegex(hw.HwError, 'not your lease', hw.release, 'B', 'x')
        hw.OWNER, hw.TOKEN = 'B', 'x'
        for f in (hw.state, hw.pause, lambda: hw.poke(0x1000, '00'), lambda: hw.to_game('a10')):
            s.assertRaisesRegex(hw.HwError, 'lease not held by B', f)
        hw.release('A', ta); s.assertTrue(hw.lease_status()['free'])
        s.assertEqual(hw.acquire('B', 't2')['owner'], 'B')

    def test_token_mismatch(s):
        ta = hw.acquire('A', 't')['token']; s.assertEqual(len(ta), 16)
        hw.TOKEN = None
        s.assertRaisesRegex(hw.HwError, 'another session', hw.acquire, 'A', 't')          # same name, no token
        s.assertRaisesRegex(hw.HwError, 'no token', hw.state)
        hw.TOKEN = 'wrong'; s.assertRaisesRegex(hw.HwError, 'token mismatch', hw.state)
        s.assertRaisesRegex(hw.HwError, 'token mismatch', hw.renew)
        s.assertRaisesRegex(hw.HwError, 'token mismatch', hw.release)
        rc, out = cli('--owner', 'A', '--agent-dir', s.ag, 'state'); s.assertIn('no token', out['error'])
        rc, out = cli('--owner', 'A', '--token', 'nope', '--agent-dir', s.ag, 'state'); s.assertIn('token mismatch', out['error'])
        s.assertEqual(hw.acquire('A', 't', token=ta)['token'], ta)                        # own token: extends
        hw.TOKEN = ta; hw.need()

    def test_wrong_owner_cli(s):
        hw.acquire('A', 't')
        rc, out = cli('--owner', 'B', '--token', 'x', '--agent-dir', s.ag, 'state')
        s.assertEqual(rc, 1); s.assertFalse(out['ok']); s.assertIn('lease not held by B', out['error'])
        s.assertIn('lease not held by B', json.dumps(readlog(s.ag)))    # refusals are logged too

    def test_expiry_takeover(s):
        ttl = max(5, 40 * LAT); ta = hw.acquire('A', 't', ttl=ttl)['token']           # outlives slow lease I/O and a PC stall (#73: 5 s, was 1)
        s.assertRaisesRegex(hw.HwError, 'held by A', hw.acquire, 'B', 't')
        time.sleep(ttl + 0.2)
        s.assertRaisesRegex(hw.HwError, 'expired .* --force', hw.acquire, 'B', 't')
        hw.OWNER, hw.TOKEN = 'A', ta; s.assertRaisesRegex(hw.HwError, 'expired', hw.need)   # A's commands stop
        r = hw.acquire('B', 't', force=True)
        s.assertEqual((r['owner'], r['takeover']), ('B', 'A'))
        s.assertTrue(any(e['cmd'] == 'takeover' and 'A' in e['result'] for e in readlog(s.ag)))
        s.assertRaisesRegex(hw.HwError, 'not your lease', hw.renew, 'A', ta)

    @slow
    def test_renew_and_auto_renew(s):
        ttl = 20                                                                              # #73: > MAILBOX_S + MARGIN + a stall (9.5 s); the renew flips at ttl / 2 and only a later need() can see it
        a = hw.acquire('A', 't', ttl=ttl); time.sleep(ttl / 2 + 0.5)
        hw.need()                                                                             # < half left: renewed
        b = hw.lease_status(); s.assertGreater(b['n'], a['n']); s.assertGreaterEqual(b['remaining_s'], 1)
        s.assertAlmostEqual(hw.renew(ttl=100)['remaining_s'], 100, delta=30)                 # #73: a full new ttl, not the old lease's rest (<= 10 s)

    def test_never_deletes_or_overwrites(s):
        """the VM cannot delete on the mount: the lease must work with only exclusive creates + renames to new names"""
        def no(*a, **k): raise AssertionError('delete / replace called: %s' % (a,))
        saved = os.remove, os.unlink, os.rmdir, os.replace
        os.remove = os.unlink = os.rmdir = os.replace = no
        hw.COMPACT = 10
        try:
            for i in range(8): hw.acquire('A', 't'); hw.renew(); hw.release()     # 24 records: compacted at 20
        finally: os.remove, os.unlink, os.rmdir, os.replace = saved
        d = os.path.splitext(hw.lease_path())[0] + '.d'
        s.assertTrue(os.listdir(os.path.join(d, 'old')))                                   # compacted by rename
        s.assertLessEqual(len([f for f in os.listdir(d) if f.endswith('.json')]), 20)
        s.assertTrue(hw.lease_status()['free'])


# ------------------------------------------------------------------------------------------------ CLI parsing
class Cli(unittest.TestCase):
    def setUp(s):
        s.ag = tmpdir(); reset_hw(s.ag); s.tok = hw.acquire('A', 't')['token']
        s.sim = hw.Sim('game', 'b30'); s.mock = MockAgent(s.ag, s.sim); s.mock.settle(5 * TS)

    def tearDown(s): s.mock.close(); shutil.rmtree(s.ag, ignore_errors=True)

    def test_unknown_flags_and_args_send_nothing(s):
        base = ['--owner', 'A', '--token', s.tok, '--agent-dir', s.ag]
        for bad, why in ((['poke', '0x3B5000', 'ff', '--dryrun'], 'unknown flag --dryrun'),
                         (['poke', '0x3B5000', 'ff', 'extra'], 'too many'),
                         (['poke', '0x3B5000', 'ff', 'verify=0'], 'unknown argument verify='),
                         (['--force', 'poke', '0x3B5000', 'ff'], '--force does not apply'),
                         (['poke', '0x3B5000'], 'missing hex'), (['ensure_build'], 'missing tag'),
                         (['--assume', 'title', 'state'], 'only with --dry-run'), (['pokee', '1', '2'], 'unknown subcommand'),
                         (['--budget', '500', 'state'], 'budget')):
            rc, out = cli(*(base + bad), HW_TIME_SCALE=str(TS))
            s.assertEqual((rc, out['sent']), (1, False), bad); s.assertIn(why, out['error'])
        s.assertFalse([c for c in s.sim.log if c['cmd'] != 'ping'])
        rc, out = cli(*(base + ['move', '-8000', '0', '5', 'port=2']), HW_TIME_SCALE=str(TS), HW_SYMS='telem_vp=0x3F1000')   # negative numbers are arguments
        s.assertEqual(rc, 0, out); s.assertEqual((s.sim.presses[-1]['lx'], s.sim.presses[-1]['port']), (-8000, 2))

    @slow
    def test_assumptions_listed(s):
        rc, out = cli('assumptions'); s.assertEqual(rc, 0)
        a = out['result']; s.assertTrue({'title_req', 'title_load', 'players', 'game_speed', 'excl_create'} <= set(a))
        s.assertTrue(all(v['status'] in ('verified', 'refuted', 'unverified') for v in a.values()))
        s.assertEqual([a[k]['status'] for k in ('title_req', 'req_clears', 'split')], ['refuted'] * 3)
        s.assertTrue(all(v['how'] for v in a.values() if v['status'] != 'unverified'))


# ------------------------------------------------------------------------------------------------ primitives
class Console(unittest.TestCase):
    def setUp(s): s.ag = tmpdir(); reset_hw(s.ag); hw.acquire('A', 'test'); s.mock = None

    def tearDown(s):
        if s.mock: s.mock.close()
        shutil.rmtree(s.ag, ignore_errors=True)

    def start(s, *a, **k):
        s.sim = hw.Sim(*a, **k); s.mock = MockAgent(s.ag, s.sim); s.mock.settle(5 * TS); return s.sim

    def cmds(s, name=None): return [c for c in s.sim.log if name is None or c['cmd'] == name]

    def in_game(s, m):
        v = hw.state(detail=False)
        s.assertEqual((v['screen'], v['map'], v['paused'], v['ticks_advancing'], v['stale']), ('game', m, False, True, False))

    def test_to_game_from_title(s):
        s.start('title'); r = hw.to_game('b30', via='pc')                                # the PC path (opt-in since task 164)
        s.assertTrue(r['loaded']); s.assertIn('load not taken on the ui map (title screen?): START', r['notes']); s.in_game('b30')
        s.assertEqual(s.sim.vp[0], 1); s.assertEqual([(x['port'], x['buttons']) for x in s.sim.presses], [(0, 0x10)])   # mask bit 0 (port 0 auto), START once on port 0
        s.assertEqual(hw._u8(hw.REQ), 1)                                                   # W3: stays 1 in game

    def test_to_game_from_menu(s):
        s.start('menu'); r = hw.to_game('a10', 'heroic', via='pc')
        s.assertTrue(r['loaded']); s.in_game('a10'); s.assertFalse(s.sim.presses)      # (slow I/O: may note a retry)
        s.assertEqual(len(s.cmds('load_map')), 1)
        s.assertEqual(s.cmds('load_map')[0]['difficulty'], 'heroic'); s.assertEqual(s.sim.diff, 2)

    @slow
    def test_to_game_from_other_map(s):
        s.start('game', 'a30'); r = hw.to_game('b40'); s.assertTrue(r['loaded']); s.in_game('b40')

    def test_to_game_from_paused_same_map(s):
        s.start('game', 'b30', paused='speed'); r = hw.to_game('b30')
        s.assertEqual((r['loaded'], r['notes']), (False, ['resumed'])); s.assertFalse(s.cmds('load_map')); s.in_game('b30')
        s.assertFalse(s.sim.presses)

    @slow
    def test_to_game_from_paused_other_map(s):
        s.start('game', 'a50', paused='speed'); r = hw.to_game('c10')
        s.assertTrue(r['loaded']); s.assertIn('resumed', r['notes']); s.in_game('c10')

    def test_to_game_from_pause_menu_needs_flag(s):
        s.start('game', 'b30', paused='menu')
        s.assertRaisesRegex(hw.HwError, 'pause menu', hw.to_game, 'b30'); s.assertFalse(s.sim.presses)
        hw.START_PAUSE = True; r = hw.to_game('b30'); s.assertEqual(r['notes'], ['resumed']); s.in_game('b30')

    @slow
    def test_to_game_already_there_and_fresh(s):
        s.start('game', 'b30'); s.assertFalse(hw.to_game('b30')['loaded']); s.assertFalse(s.cmds('load_map'))
        s.assertTrue(hw.to_game('b30', fresh=True)['loaded'])
        s.assertTrue(hw.to_game('b30', 'legendary')['loaded'])                              # other difficulty: reload

    @slow
    def test_to_game_split_screen_reloads(s):
        s.start('menu', split=[4]); s.sim.mem[0x2E36BA] = 1                               # the old split byte: ignored
        r = hw.to_game('b40', via='pc'); s.assertIn('4 local players (split screen): reload', r['notes'])
        s.assertEqual(r['attempts'], 2); s.assertEqual(len(s.cmds('load_map')), 2); s.in_game('b40')
        s.assertEqual(hw.state()['local_players'], 1)

    @slow
    def test_to_game_gives_up(s):
        hw.TS = TS if IODELAY else TS / 5; s.start('menu', load_s=1e6)                    # (before the Sim: its clock uses it)
        s.assertRaisesRegex(hw.HwError, 'failed on attempt 1 of 3', hw.to_game, 'a10', timeout=200)       # #225: a failed menu sequence is not repeated

    def test_nothing_sent_after_the_deadline(s):
        """the safety property only: every command file hw.py writes to the inbox is written before the deadline
        (timed at the write itself), and nothing is written after it returns. Its own return time, results and
        what it reports are not checked here (file I/O; the CLI keeps 20 s between --budget and the shell limit)."""
        s.start('menu', load_s=1e6); writes = []; real = os.replace; inbox = os.path.join(s.ag, 'inbox')
        def rec(src, dst, *a, **k):
            r = real(src, dst, *a, **k)
            if os.path.dirname(str(dst)) == inbox: writes.append((time.time(), os.path.basename(str(dst))))
            return r
        os.replace = rec
        try:
            dl = hw.DEADLINE = time.time() + 1 + 3 * MAILBOX_S
            try: hw.to_game('a10')
            except hw.HwError: pass                                                           # out of budget: expected
            s.assertTrue(all(t <= dl for t, _ in writes), [(n, round(t - dl, 2)) for t, n in writes if t > dl])
            s.assertTrue(all(e['ts'] <= dl for e in readlog(s.ag) if e['kind'] == 'send'))
            n = len(writes); hw.DEADLINE = time.time() + 0.3 + MAILBOX_S / 2
            s.assertRaises(hw.NotSent, hw.press, '', 3000)                                 # would outlive the call
            s.assertRaises(hw.NotSent, hw.capture, 60)
            s.assertTrue([w for _, w in writes[n:]] == [] or (len(writes) == n + 1 and '_vpad_' in writes[n][1]))   # at most the short vpad
            n = len(writes); time.sleep(10 * TS + 4 * LAT); s.assertEqual(len(writes), n)   # nothing after returning
        finally: os.replace = real

    def test_lease_too_short_not_sent(s):
        s.start('game', 'b30'); hw.acquire('A', 't', ttl=5)                                   # #73: 5 s, was 2: below capture's need (9 s) and above a stall
        s.assertRaisesRegex(hw.NotSent, 'lease ttl', hw.agent, 'capture', 300, seconds=1); s.assertFalse(s.cmds('capture'))

    def test_unknown_outcome_is_not_pending(s):
        s.start('game', 'b30')
        with s.assertRaisesRegex(hw.Unknown, 'outcome unknown. Do NOT re-run'):
            hw.agent('hold', 5)                                                              # runs until released
        s.assertEqual([e['cmd'] for e in hw.inflight()], ['hold'])
        s.assertRaisesRegex(hw.NotSent, 'busy', hw.peek, 0x11000)                           # the agent is still on it
        s.assertFalse(s.cmds('peek'))
        s.sim.release.set()
        while hw.inflight(): time.sleep(0.05)
        time.sleep(3 * TS); hw.peek(0x11000)

    def test_deploy_attach_never_twice(s):
        mod = tmpdir(); os.makedirs(os.path.join(mod, 'builds'))
        for ext in ('.xbe', '.map', '.syms', '.nm', '.json'):
            with open(os.path.join(mod, 'builds', 'v2.15-new' + ext), 'w') as f:
                f.write('{"flags": {"telem": true}}' if ext == '.json' else '')
        hw.MOD = mod; s.start('game', 'b30'); s.sim.deploy_gate = threading.Event()             # the deploy runs until opened
        hw.DEADLINE = time.time() + 0.3
        s.assertRaisesRegex(hw.Pending, 'run ensure_build', hw.ensure_build, 'v2.15-new')
        hw.DEADLINE = None; s.assertRaisesRegex(hw.NotSent, 'busy', hw.peek, 0x11000)       # nothing else meanwhile
        hw.DEADLINE = time.time() + 0.5
        s.assertRaises(hw.Pending, hw.ensure_build, 'v2.15-new')                          # attaches, still running
        hw.DEADLINE = None; s.sim.deploy_gate.set()
        r = hw.ensure_build('v2.15-new'); s.assertEqual(r['build'], 'v2.15-new')
        s.assertTrue(r['attached'] or r['recent_deploy'], r)                               # attached, or saw it finish
        s.assertEqual(len(s.cmds('deploy_net')), 1)                                        # the property: one deploy ever
        r = hw.ensure_build('v2.15-new'); s.assertEqual((r['deployed'], len(s.cmds('deploy_net'))), (True, 1))
        s.assertIn('_deploy_net_', r['recent_deploy'])
        shutil.rmtree(mod, ignore_errors=True)

    def test_ensure_build_requires_hdd_promotion(s):
        mod = tmpdir(); s.addCleanup(shutil.rmtree, mod, True)
        os.makedirs(os.path.join(mod, 'builds'))
        for ext in ('.xbe', '.map', '.syms', '.nm', '.json'):
            with open(os.path.join(mod, 'builds', 'v2.15-telem96' + ext), 'w') as f:
                f.write('{"flags": {"telem": true}}' if ext == '.json' else '')
        hw.MOD = mod; s.start('game', 'b30')
        with open(hw.P('deployed.txt'), 'w') as f: f.write('2026-11-18T11:00:00 mod/builds/older.xbe\n')
        r = hw.ensure_build('v2.15-telem96')
        s.assertEqual((r['deployed'], r['reset_build']), (False, 'older')); s.assertFalse(s.cmds('deploy_net'))
        r = hw.ensure_build('v2.15-telem96', require_deployed=True)
        s.assertEqual((r['deployed'], r['reset_build']), (True, 'v2.15-telem96'))
        hw.ensure_build('v2.15-telem96', require_deployed=True)
        s.assertEqual(len(s.cmds('deploy_net')), 1)
        os.remove(hw.P('deployed.txt'))
        s.assertIsNone(hw.ensure_build('v2.15-telem96')['reset_build'])
        hw.ensure_build('v2.15-telem96', require_deployed=True)
        s.assertEqual(len(s.cmds('deploy_net')), 2)

    def test_ensure_build_passes_image_range_proof_to_the_deploy(s):
        """#150: through the real mailbox: the deploy_net command carries image_range_proof only when the caller gave it"""
        mod = tmpdir(); s.addCleanup(shutil.rmtree, mod, True)
        os.makedirs(os.path.join(mod, 'builds'))
        for tag in ('v2.15-plain', 'v2.15-proof'):
            for ext in ('.xbe', '.map', '.syms', '.nm', '.json'):
                with open(os.path.join(mod, 'builds', tag + ext), 'w') as f:
                    f.write('{"flags": {"telem": true}}' if ext == '.json' else '')
        hw.MOD = mod; s.start('game', 'b30')
        hw.ensure_build('v2.15-plain')
        hw.ensure_build('v2.15-proof', image_range_proof=True)
        c = {x['xbe']: x for x in s.cmds('deploy_net')}
        s.assertNotIn('image_range_proof', c['mod/builds/v2.15-plain.xbe'])
        s.assertIs(c['mod/builds/v2.15-proof.xbe'].get('image_range_proof'), True)

    def test_ensure_build_refuses_a_dirty_tree_build_and_sends_nothing(s):
        """#253: a build whose manifest says dirty (build.py --dirty, build_all --scratch) is refused by the real ensure_build before any deploy; the same build
        deploys with allow_dirty=True (nothing in a job passes it), and a clean one deploys as before"""
        mod = tmpdir(); s.addCleanup(shutil.rmtree, mod, True)
        os.makedirs(os.path.join(mod, 'builds'))
        for tag, dirty in (('v2.15-scratch', True), ('v2.15-clean', False)):
            for ext in ('.xbe', '.map', '.syms', '.nm', '.json'):
                with open(os.path.join(mod, 'builds', tag + ext), 'w') as f:
                    f.write(json.dumps({'flags': {'telem': True}, 'dirty': dirty}) if ext == '.json' else '')
        hw.MOD = mod; s.start('game', 'b30')
        with s.assertRaisesRegex(hw.HwError, 'scratch build is never deployed'): hw.ensure_build('v2.15-scratch')
        s.assertFalse(s.cmds('deploy_net'))
        hw.ensure_build('v2.15-clean'); s.assertEqual(len(s.cmds('deploy_net')), 1)
        hw.ensure_build('v2.15-scratch', allow_dirty=True); s.assertEqual(len(s.cmds('deploy_net')), 2)

    def test_ensure_build_does_not_trust_pong_or_success_without_marker(s):
        s.start('game', 'b30')
        with mock.patch.object(hw, '_deploys', return_value=[]), mock.patch.object(hw, '_last_deploy', return_value=None), \
             mock.patch.object(hw, 'agent', return_value={'ok': True}), \
             mock.patch.object(hw.os.path, 'isfile', return_value=True):
            # No manifest -> existing build-side validation accepts unknown flags.
            with s.assertRaisesRegex(hw.HwError, 'deployment not confirmed'):
                hw.ensure_build('v2.15-telem96', require_deployed=True)
        s.assertIsNone(hw.reset_build())
        with open(hw.P('deployed.txt'), 'w') as f: f.write('2026-11-18T11:00:00 mod/builds/older.xbe\npartial')
        s.assertIsNone(hw.reset_build())
        sub, args, flags = hw.parse(['ensure_build', 'tag', '--require-deployed'])
        s.assertTrue(flags['--require-deployed'])
        s.assertRaisesRegex(hw.HwError, 'does not apply', hw.parse, ['health', '--require-deployed'])

    @slow
    def test_failed_deploy_needs_retry(s):
        mod = tmpdir(); os.makedirs(os.path.join(mod, 'builds'))
        for ext in ('.xbe', '.map', '.syms', '.nm', '.json'):
            with open(os.path.join(mod, 'builds', 'v2.15-new' + ext), 'w') as f:
                f.write('{"flags": {"telem": true}}' if ext == '.json' else '')
        hw.MOD = mod; s.start('game', 'b30'); s.sim.c_deploy_net = lambda c: 1 / 0
        s.assertRaisesRegex(hw.HwError, 'ZeroDivision', hw.ensure_build, 'v2.15-new')
        s.assertRaisesRegex(hw.HwError, 'retry=true', hw.ensure_build, 'v2.15-new'); s.assertEqual(len(s.cmds('deploy_net')), 1)
        s.assertRaises(hw.HwError, hw.ensure_build, 'v2.15-new', True); s.assertEqual(len(s.cmds('deploy_net')), 2)
        shutil.rmtree(mod, ignore_errors=True)

    @slow
    def test_ensure_build_reports_boots_and_warns_on_a_loop(s):
        """#311: the agent's `boots` step comes back as `boots` / `back_after_s` in the result; a warn text prints a WARN line; --boot-strict reaches the agent"""
        mod = s._builds('v2.15-new'); hw.MOD = mod; s.start('game', 'b30')
        s.sim.deploy_boots = {'boots': 1, 'back_after_s': 9, 'flaps': 2, 'seen': []}
        err = io.StringIO()
        with contextlib.redirect_stderr(err): out = hw.ensure_build('v2.15-new')
        s.assertEqual((out['boots'], out['back_after_s']), (1, 9)); s.assertNotIn('WARN', err.getvalue()); s.assertNotIn('strict', s.cmds('deploy_net')[0])
        s.sim.deploy_boots = {'boots': 5, 'back_after_s': 69, 'flaps': 10, 'seen': [], 'warn': '5 boots answered after the launch (more than 2); back after 69 s (more than 30 s)'}
        s.sim.build = 'v2.15-old'                                                           # (the sim runs the new build now: another one is deployed again)
        with contextlib.redirect_stderr(err): out = hw.ensure_build('v2.15-new', True)
        s.assertEqual((out['boots'], out['back_after_s']), (5, 69)); s.assertIn('hw.py: WARN boot loop: 5 boots answered after the launch', err.getvalue())
        s.sim.build = 'v2.15-old'
        with s.assertRaisesRegex(hw.HwError, r'boot loop: 5 boots.*NOT promoted'): hw.ensure_build('v2.15-new', True, boot_strict=True)
        s.assertTrue(s.cmds('deploy_net')[-1].get('strict'))
        sub, args, flags = hw.parse(['ensure_build', 'tag', '--boot-strict']); s.assertTrue(flags['--boot-strict'])
        s.assertRaisesRegex(hw.HwError, 'does not apply', hw.parse, ['health', '--boot-strict'])
        shutil.rmtree(mod, ignore_errors=True)

    def _builds(s, tag, **meta):
        mod = tmpdir(); os.makedirs(os.path.join(mod, 'builds'))
        for ext in ('.xbe', '.map', '.syms', '.nm', '.json'):
            with open(os.path.join(mod, 'builds', tag + ext), 'w') as f: f.write(json.dumps(dict({'flags': {'telem': True}}, **meta)) if ext == '.json' else '')
        return mod

    @slow
    def test_failed_deploy_logs_the_console_boot_record(s):
        """#72: a failed deploy reads D:\\h720boot.flg (the boot guard's record, src/dev/hang.c bg_rec) and puts it in the error and the log"""
        mod = s._builds('v2.15-new'); hw.MOD = mod; s.start('game', 'b30'); s.sim.c_deploy_net = lambda c: 1 / 0
        s.sim.files['h720boot.flg'] = struct.pack('<II40s40s', 0x47423748, 1, b'test.xbe|v2.15-new', b'dev.xbe|t215p')
        with s.assertRaisesRegex(hw.HwError, r'ZeroDivision.*boot record: .*"attempt": "test.xbe\|v2.15-new"') as e: hw.ensure_build('v2.15-new')
        s.assertEqual(s.cmds('get')[0].get('limit'), 25)                                     # a silent console must not hold the agent for download()'s default 600 s
        s.assertRaises(hw.HwError, hw.ensure_build, 'v2.15-new', True)
        rec = [x for x in readlog(s.ag) if x.get('cmd') == 'boot_record']
        r0 = json.loads(rec[0]['result']); s.assertEqual((len(rec), r0['state'], r0['known_bad']), (2, 1, 'dev.xbe|t215p'))
        del s.sim.files['h720boot.flg']                                                      # a console that does not answer: the error says so, the deploy error stays first
        with s.assertRaisesRegex(hw.HwError, r'ZeroDivision.*boot record: \{"unreadable": ".*cannot read'): hw.ensure_build('v2.15-new', True)
        shutil.rmtree(mod, ignore_errors=True)

    def test_restoring_a_dated_default_build_is_refused_before_anything_is_sent(s):
        """#72: the standing default is a fresh build of main or the installed dev.xbe, never a dated file in builds/"""
        mod = s._builds('t_dated', commit='1' * 40, dirty=False); hw.MOD = mod; s.start('game', 'b30')
        cfg = os.path.join(mod, 'budget.tsv')
        with open(cfg, 'w') as f: f.write('default\tt_dated\n')
        with mock.patch.object(hw, 'BUDGET_FILE', cfg):
            s.assertRaisesRegex(hw.NotSent, 'restoring the default build refused: .*t_dated', hw.ensure_build, 't_dated', False, True)
            s.assertFalse(s.cmds('deploy_net'))
            with open(os.path.join(s.ag, 'deployed.txt'), 'w') as f: f.write('2026-11-29T10:00:00 mod/builds/t_dated.xbe\n')    # ...unless it is the installed dev.xbe
            hw.ensure_build('t_dated', False, True)
        shutil.rmtree(mod, ignore_errors=True)

    def test_malformed_budget_file_or_banned_tag_stops_ensure_build_before_anything_is_sent(s):
        """#72 round 2: the default-build check must not be skipped when docs/console_budget.tsv is malformed (NotSent is a HwError); a banned build is never deployed"""
        mod = s._builds('t_dated', commit='1' * 40, dirty=False); hw.MOD = mod; s.start('game', 'b30')
        cfg = os.path.join(mod, 'budget.tsv')
        with mock.patch.object(hw, 'BUDGET_FILE', cfg):
            for bad, why in (('default\tt_dated\nwaiver\tnot-a-ticket\t5\n', 'waiver'), ('default\tt215p\n', 'banned')):
                with open(cfg, 'w') as f: f.write(bad)
                with s.assertRaisesRegex(hw.NotSent, why): hw.ensure_build('t_dated')
            with open(cfg, 'w') as f: f.write('default\tt_dated\n')
            s.assertRaisesRegex(hw.NotSent, 'banned', hw.ensure_build, 't215p')
        s.assertFalse(s.cmds('deploy_net'))
        shutil.rmtree(mod, ignore_errors=True)

    def test_inflight_blocks_takeover_and_release(s):
        s.start('game', 'b30'); hw.acquire('A', 't', ttl=1)
        with open(os.path.join(s.ag, 'inbox', 'x_hold_raw.json'), 'w') as f: json.dump({'cmd': 'hold', 'id': 'x_hold_raw'}, f)
        time.sleep(1.2)                                                                       # A expired, the agent is busy
        s.assertRaisesRegex(hw.HwError, 'queued or running.*x_hold_raw', hw.acquire, 'B', 't', force=True)
        s.sim.release.set()
        while not os.path.exists(os.path.join(s.ag, 'done', 'x_hold_raw.result.json')): time.sleep(0.05)
        time.sleep(3 * TS); s.assertEqual(hw.acquire('B', 't', force=True)['takeover'], 'A')
        s.sim.release = threading.Event(); res = []
        th = threading.Thread(target=lambda: res.append(hw.agent('hold', 300))); th.start()
        while not hw.inflight(): time.sleep(0.02)
        s.assertRaisesRegex(hw.HwError, 'still in flight', hw.release, wait=0.05)
        t_open = []; threading.Timer(0.5, lambda: (t_open.append(time.time()), s.sim.release.set())).start()
        hw.release(wait=30); th.join()
        s.assertEqual(res, [{'held': True}]); s.assertGreater(time.time(), t_open[0]); s.assertTrue(hw.lease_status()['free'])

    def test_send_not_logged_is_not_sent(s):
        s.start('game', 'b30'); hw.peek(0x11000)
        lg = os.path.join(s.ag, 'hw_log.jsonl'); os.rename(lg, lg + '.x'); os.mkdir(lg)          # the log cannot be written
        n = len(s.cmds())
        s.assertRaisesRegex(hw.NotSent, 'send line could not be written', hw.peek, 0x11000)
        time.sleep(5 * TS); s.assertEqual(len(s.cmds()), n); s.assertEqual(os.listdir(os.path.join(s.ag, 'inbox')), [])

    def test_lease_cache_sees_release_by_other_process(s):
        s.start('game', 'b30'); hw.peek(0x11000); tok = hw.TOKEN; warm = list(hw._LCACHE)       # cache warm
        hw.release('A', tok); hw.acquire('B', 'other')                                        # "another process"
        hw._LCACHE[:] = warm; hw.OWNER, hw.TOKEN = 'A', tok; n = len(s.cmds())
        s.assertRaisesRegex(hw.HwError, 'lease not held by A', hw.peek, 0x11000); s.assertEqual(len(s.cmds()), n)

    def test_pause_only_from_speed_one(s):
        s.start('game', 'b30'); s.sim.speed = 0.5
        s.assertRaisesRegex(hw.HwError, 'game_speed is 0.5, not 1.0', hw.pause)
        s.assertEqual(s.sim.speed, 0.5); s.assertFalse(s.cmds('poke'))

    def test_pause_failed_verify_writes_back(s):
        s.start('game', 'b30'); s.sim.speed_ignored = True                                  # ticks do not follow the speed
        s.assertRaisesRegex(hw.HwError, 'did not follow.*1 written back', hw.pause); s.assertEqual(s.sim.speed, 1.0)
        s.sim.speed_ignored = False; hw.pause(); s.sim.speed_ignored = True; s.sim.menu = True    # paused, ticks flat anyway
        s.assertRaisesRegex(hw.HwError, 'did not follow.*0 written back', hw.resume); s.assertEqual(s.sim.speed, 0.0)

    def test_ensure_build_refuses_short_lease(s):
        ttl = int(MAILBOX_S + hw.MARGIN + 3)                                                # covers a peek, not a deploy (8 s + MAILBOX_S)
        s.start('game', 'b30'); hw.acquire('A', 't', ttl=ttl)
        s.assertRaisesRegex(hw.NotSent, 'lease ttl is %d s: lease renew ttl=' % ttl, hw.ensure_build, 'v2.15-new')
        s.assertFalse(s.cmds('deploy_net'))

    def test_capture_budget_and_cli_budget_cap(s):
        s.start('game', 'b30'); room = lambda: time.time() + (110 + 30) * TS + MAILBOX_S + 0.3 + 30 * LAT
        hw.DEADLINE = room(); s.assertRaisesRegex(hw.NotSent, 'at most ~', hw.capture, 125); s.assertFalse(s.cmds('capture'))
        hw.DEADLINE = room(); hw.capture(110); s.assertEqual([c['seconds'] for c in s.cmds('capture')], [110.0])
        for b, rc in (('161', 1), ('160', 0)):
            r, out = cli('--budget', b, 'assumptions'); s.assertEqual(r, rc, out)

    def test_pause_resume_by_game_speed(s):
        s.start('game', 'b30')
        r = hw.pause(); s.assertEqual((r['paused'], r['changed'], r['old_speed']), (True, True, 1.0)); s.assertEqual(s.sim.speed, 0)
        s.assertEqual(hw.pause()['changed'], False); v = hw.state(); s.assertTrue(v['paused']); s.assertEqual(v['game_speed'], 0)
        s.assertEqual(hw.resume()['changed'], True); s.assertEqual(hw.resume()['changed'], False); s.in_game('b30')
        s.assertFalse(s.sim.presses); s.assertFalse(s.sim.menu)                         # no START, no menu

    @slow
    def test_pause_menu_only_with_flag(s):
        s.start('game', 'b30', paused='menu')
        s.assertRaisesRegex(hw.HwError, 'pause menu', hw.resume); s.assertRaisesRegex(hw.HwError, 'not pausing', hw.pause)
        s.assertFalse(s.sim.presses)
        hw.START_PAUSE = True; s.assertEqual(hw.resume(), {'paused': False, 'presses': 1, 'via': 'start'})
        s.assertEqual(hw.pause()['presses'], 1); s.assertEqual(hw.pause()['presses'], 0)

    def test_pause_not_in_game(s):
        s.start('menu'); s.assertRaisesRegex(hw.HwError, 'not in game', hw.pause)

    def test_poke_into_read_only_data_is_refused(s):
        # .rdata 0x1D6620..0x1F1250 and DOLBY 0x3A5FA0..0x3ACD38 (XBE flags 0x6, not writable): a plain poke would fault like one into code
        s.start('game', 'b30')
        for a, hx in ((0x1D6620, '00'), (0x1D661F, '0000'), (0x1F124F, '00'), (0x1E0000, '01020304')):
            s.assertRaisesRegex(hw.HwError, 'game CODE or read-only data.*--code', hw.poke, a, hx)
        for a, hx in ((0x3A5FA0, '00'), (0x3A5F9F, '0000'), (0x3ACD37, '00')):
            s.assertRaisesRegex(hw.HwError, 'DOLBY.*covers only', hw.poke, a, hx)
            s.assertRaisesRegex(hw.HwError, 'outside the image', hw.poke, a, hx, code=True)          # nor can the code poke reach DOLBY
        s.assertRaisesRegex(hw.HwError, 'read-only', hw.poke_many, [(0x3B5000, '01'), (0x1E0000, '00')])  # all-or-nothing: nothing sent
        s.assertFalse(s.cmds('poke')); s.assertFalse(s.cmds('cpoke'))
        hw.poke(0x1D661F, '01'); hw.poke(0x1F1250, '02'); hw.poke(0x3A5F9F, '03'); hw.poke(0x3ACD38, '04')   # the bytes just outside
        s.assertEqual(len(s.cmds('poke')), 4)
        r = hw.poke(0x1E0000, 'aa', code=True); s.assertEqual(r['readback'], 'aa')                        # .rdata lies inside the code poke's range

    def test_poke_into_code_needs_the_code_flag(s):
        # HW 11-23 (0x71D00): a plain poke into the game's read-only code faults the console: refused on the PC side, nothing sent; `--code` sends the agent's code poke
        s.start('game', 'b30')
        for a, hx in ((0x64F90, 'c20400'), (0x71D00, 'c3'), (0xDA1E0, 'c20400'), (0x11000, '00'), (0x180E3F, '00'), (0x180E3F, '0000'), (0x10FFF, '0000'), (0x1AF3E0, '00')):
            s.assertRaisesRegex(hw.HwError, 'game CODE.*--code', hw.poke, a, hx)
        s.assertRaisesRegex(hw.HwError, 'game CODE', hw.poke_many, [(0x64F90, 'c20400')])
        n0 = len(s.sim.log); s.assertFalse(s.cmds('poke')); s.assertFalse(s.cmds('cpoke'))                 # refused before anything was sent
        hw.poke(0x180E40, '01'); hw.poke(0x10FFF, '02'); hw.poke(0x3B5000, '03')                          # just outside the code ranges: plain pokes still fine
        n = len(s.cmds('poke')); r = hw.poke(0x64F90, 'c20400', code=True)
        s.assertEqual((r['readback'], r['code']), ('c20400', True)); s.assertEqual(len(s.cmds('cpoke')), 1); s.assertEqual(len(s.cmds('poke')), n)
        s.assertEqual(hw.peek(0x64F90, 3)['hex'], 'c20400')
        r = hw.poke(0x71D00, 'c3' + '90' * 60, code=True); s.assertEqual(len(s.cmds('cpoke')), 3)          # 51-byte pieces
        s.assertRaisesRegex(hw.HwError, 'outside the image', hw.poke, 0x1F1260, '00', code=True); s.assertRaisesRegex(hw.HwError, 'outside the image', hw.poke, 0xFFFF, '00', code=True)
        s.assertRaisesRegex(hw.HwError, 'outside the image', hw.poke, 0x1F125F, '0000', code=True)
        hw.poke(0x181000, '90', code=True)                                                                 # D3D section code (the mod patches it too): allowed with the flag
        s.sim.c_cpoke = lambda c: {'addr': c['addr'], 'readback': '00'}
        s.assertRaisesRegex(hw.HwError, 'read back', hw.poke, 0x64F90, 'c20400', code=True)                # a read-back that differs is an error as for any poke

    def test_poke_code_flag_on_the_command_line(s):
        sub, a, fl = hw.parse(['poke', '0x64F90', 'c20400', '--code']); s.assertEqual((sub, a['addr'], a['hex'], fl.get('--code')), ('poke', '0x64F90', 'c20400', True))
        s.assertRaisesRegex(hw.HwError, '--code does not apply', hw.parse, ['peek', '0x64F90', '--code'])
        sub, a, fl = hw.parse(['poke', '0x3B5000', '01']); s.assertFalse(fl.get('--code'))
        s.assertIn('--code', hw.__doc__)

    def test_poke_guard(s):
        s.start('game', 'b30')
        for a, n in ((0x2E40C0, 1), (0x2E4100, 28), (0x2E40BF, 2), (0x2E4300, 1), (0x2E4000, 0x400)):
            s.assertRaisesRegex(hw.HwError, 'guarded', hw.poke, a, '00' * n)
        s.assertFalse(s.cmds('poke'))                                                        # refused before sending
        hw.poke(0x2E40B0, '11' * 16); hw.poke(0x2E4301, '22')                               # just outside: fine
        s.assertEqual(hw.poke(0x2E40E8 + 4, 'aabb', allow_guarded=True)['readback'], 'aabb')
        hw.ALLOW_GUARDED = True; hw.poke(0x2E4257, '01')
        s.assertEqual(len(s.cmds('poke')), 4)

    @slow
    def test_poke_verify_and_read_first(s):
        s.start('game', 'b30')
        r = hw.poke(0x3B5000, '0102030405'); s.assertEqual((r['old'], r['readback']), ('0000000000', '0102030405'))
        s.assertEqual(len(s.cmds('poke')), 1); hw.poke(0x3B6000, 'ab' * 120); s.assertEqual(len(s.cmds('poke')), 4)   # 51-byte pieces
        s.assertEqual(hw.peek(0x3B6000, 120)['hex'], 'ab' * 120)
        n = len(s.sim.log); r = hw.poke(0x3B5000, '09', verify=False)
        s.assertEqual([c['cmd'] for c in s.sim.log[n:]], ['peek', 'poke']); s.assertEqual(r['old'], '01')   # --no-verify still reads first
        s.sim.c_poke = lambda c: {'addr': c['addr'], 'readback': '00'}
        s.assertRaisesRegex(hw.HwError, 'read back', hw.poke, 0x3B5000, 'ff')

    @slow
    def test_peek_symbol(s):
        mod = tmpdir(); os.makedirs(os.path.join(mod, 'builds'))
        with open(os.path.join(mod, 'builds', 'v2.15-telem96.map'), 'w') as f: f.write('  003B5010  OCC_g_gov_en\n')
        hw.MOD = mod; s.start('game', 'b30'); s.sim.mem[0x3B5010] = 7
        s.assertEqual(hw.peek('g_gov_en', 1), {'addr': '0x3b5010', 'sym': 'g_gov_en', 'hex': '07'})
        s.assertRaisesRegex(hw.HwError, 'not in builds', hw.peek, 'nope')
        shutil.rmtree(mod, ignore_errors=True)

    @slow
    def test_stale_agent(s):
        s.start('game', 'b30'); s.assertFalse(hw.state()['stale'])
        s.mock.freeze = True; time.sleep(3 * TS)                                            # agent stops writing status.json
        with quiet():
            v = hw.state(); s.assertTrue(v['stale']); s.assertFalse(v['agent_ok'])
            s.assertEqual(hw.health()['health'], 'agent-down')

    def test_status_hazard_never_raises(s):
        """the mock deletes / truncates status.json on every rewrite: reads never fail"""
        s.start('game', 'b30')
        for _ in range(50 if QUICK else 300): s.assertIn('pong', hw.status()); time.sleep(0.001)

    @slow
    def test_status_missing_for_good(s):
        t0 = time.time(); hw.READ_JSON_S = 3.0                                              # #73: no status.json will ever appear: the production window, a stall only lengthens it
        s.assertRaisesRegex(hw.HwError, 'for 3 s: is xbox_agent.py running', hw.status); s.assertGreater(time.time() - t0, 2.9)

    def test_stale_console(s):
        s.start('game', 'b30'); s.sim.screen = 'dead'; s.mock.settle(7 * TS)
        with quiet():
            v = hw.state(); s.assertEqual((v['stale'], v['console_heard'], v['agent_ok'], v['screen']), (True, False, True, 'offline'))
            s.assertRaisesRegex(hw.ConsoleDown, '^CONSOLE DOWN: needs the owner', hw.health)

    def test_health_hung_and_recover_latches(s):
        s.start('game', 'b30'); s.assertEqual(hw.health()['health'], 'alive')
        s.sim.screen = 'hung'
        with quiet():
            s.assertEqual(hw.health()['health'], 'hung'); s.assertIsNone(hw.latched())
            s.assertRaisesRegex(hw.ConsoleDown, 'hung', hw.recover); s.assertFalse(s.cmds('ereset'))
        s.assertIn('hung', hw.latched()['reason'])

    def test_bug025_hang_test_and_where(s):
        s.start('game', 'b30')
        s.assertRaisesRegex(hw.HwError, 'confirm=true', hw.hang_test); s.assertFalse(s.cmds('ccmd'))
        hw.hang_test(True); s.assertEqual(len(s.cmds('ccmd')), 1)
        h = hw.health(); s.assertEqual(h['health'], 'hung'); s.assertEqual(h['where']['where'], 0xDEAD)
        s.assertIn('deliberate hang', h['where']['what']); s.assertEqual(h['where']['rx'], [])
        s.sim.w(s.sim.TW, struct.pack('<4I', 0x15A, 77, 9, 0))                     # TW_RX | 'Z', rxlog_i 9: slot 1 is the oldest
        s.sim.w(s.sim.TW + 0x10 + 16 * 0, struct.pack('<2I8s', 76, ord('Z') | ord('s') << 8 | 17 << 16, b'screensh'))
        w = hw.where_hung(); s.assertIn("'Z'", w['what']); s.assertEqual(w['presents_then'], 77)
        s.assertEqual(w['rx'], [{'presents': 76, 'kind': 'Z', 'sub': ord('s'), 'len': 17, 'payload': b'screensh'.hex()}])

    def test_bug025_guard_toggle(s):
        s.start('game', 'b30')
        s.assertTrue(hw.guard()['guard']); s.assertFalse(hw.guard(False)['guard']); s.assertFalse(s.sim.guard_on)
        s.assertTrue(hw.guard(True)['guard']); s.assertEqual([c.get('on') for c in s.cmds('guard')], [None, False, True])

    def test_bug025_latch_records_agent_guard_lines(s):
        s.start('game', 'b30')
        with open(os.path.join(s.ag, 'agent.log'), 'w') as f:
            f.write('12:00:00 pong\n12:00:30 GUARD game thread hung (presents stuck at 4) -> E X relaunch\n')
        s.sim.screen = 'dead'
        s.assertRaises(hw.ConsoleDown, hw.health)
        s.assertEqual(hw.latched()['evidence']['agent_guard'], ['12:00:30 GUARD game thread hung (presents stuck at 4) -> E X relaunch'])

    @slow
    def test_recover_ereset_latches(s):
        s.start('game', 'b30'); s.sim.screen = 'hung'
        s.assertRaisesRegex(hw.ConsoleDown, 'ereset sent', hw.recover, True); s.assertEqual(len(s.cmds('ereset')), 1)
        s.assertIn('dashboard', hw.latched()['reason'])

    @slow
    def test_recover_title_and_paused(s):
        s.start('title'); s.sim.req, s.sim.req_map = 1, 'a10'                              # a request waiting on the title
        v = hw.state(); s.assertEqual((v['screen'], v['ui']), ('menu', 'title or main menu'))   # REQ = 1 means nothing
        r = hw.recover(); s.assertEqual(r['actions'], []); s.assertFalse(s.sim.presses)    # the ui map is left alone
        s.sim.screen, s.sim.map, s.sim.speed = 'game', 'a10', 0.0; s.sim.spawn()
        r = hw.recover(); s.assertIn('resumed', r['actions']); s.assertEqual(r['state']['screen'], 'game')

    @slow
    def test_ensure_build_and_vpad_after_reboot(s):
        mod = tmpdir(); os.makedirs(os.path.join(mod, 'builds'))
        for ext in ('.xbe', '.map', '.syms', '.nm', '.json'):
            with open(os.path.join(mod, 'builds', 'v2.15-new' + ext), 'w') as f:
                f.write('{"flags": {"telem": true}}' if ext == '.json' else '')
        hw.MOD = mod; s.start('game', 'b30'); hw.buttons('A')
        s.assertEqual(s.sim.vp[0], 1)                                                       # port 0 auto
        s.assertEqual(hw.ensure_build('v2.15-telem96'), {'build': 'v2.15-telem96', 'deployed': False, 'reset_build': None, 'attached': None, 'recent_deploy': None}); s.assertFalse(s.cmds('deploy_net'))
        s.assertRaisesRegex(hw.HwError, 'not found', hw.ensure_build, 'v2.15-missing')
        r = hw.ensure_build('v2.15-new'); s.assertEqual((r['deployed'], r['was']), (True, 'v2.15-telem96'))
        s.assertEqual(s.cmds('deploy_net')[0]['xbe'], 'mod/builds/v2.15-new.xbe')
        s.assertEqual(s.sim.vp[0], 0)                                                       # the reboot cleared the mask
        s.assertEqual(hw.to_game('a10')['loaded'], True); s.in_game('a10')                  # from the title it lands on
        s.assertEqual(s.sim.vp[0], 1)                                                       # sent again after the deploy
        mask_writes = lambda: [c for c in s.cmds('poke') if c['addr'] == hex(s.sim.VP)]
        n = len(mask_writes()); hw.buttons('A'); hw._VPAD[1] = time.time() + 1e6             # (the 60 s refresh is tested below,
        hw.buttons('A'); hw.buttons('A'); s.assertEqual(len(mask_writes()), n)               #  not by wall time: slow mounts)
        s.sim.presents = 0; s.sim.vp[0:2] = bytes(2); s.mock.settle(4 * TS); hw.buttons('A')   # relaunch seen: the mask is sent again
        s.assertEqual(s.sim.vp[0], 1); s.assertEqual(len(mask_writes()), n + 1)
        s.sim.vp[0:2] = bytes(2); hw._VPAD[1] = time.time() - 61 * TS; hw.buttons('A')      # 60 s refresh: re-read, sent again if gone
        s.assertEqual(s.sim.vp[0], 1)
        shutil.rmtree(mod, ignore_errors=True)

    @slow
    def test_input_wrappers(s):
        s.start('game', 'b30'); hw.move(0, 32767, 30); hw.look(-8000, 0, 10); hw.buttons('A,X', 3)
        p = s.sim.presses
        s.assertEqual([(c['port'], c['n'], c['buttons'], c['ly'], c['rx']) for c in p], [(0, 30, 0, 32767, 0), (0, 10, 0, 0, -8000), (0, 3, 0, 0, 0)])
        s.assertEqual(len([c for c in s.cmds('poke') if c['addr'] == hex(s.sim.VP)]), 1)     # the mask once (port 0 auto)
        s.assertEqual(len(s.cmds('press')), 0)                                              # the agent's press is not used any more
        s.assertRaisesRegex(hw.HwError, 'unknown button', hw.buttons, 'Z')
        s.assertRaisesRegex(hw.HwError, 'outside', hw.move, 40000, 0, 5)

    def test_multiport_press_bytes(s):
        """task 023: press port=N writes the 20-byte mailbox slot of that port (n, buttons, 8 analog, 4 sticks) after
        setting only that port's mask bit; other ports' slots and mask bits stay as they were"""
        s.start('game', 'b30'); hw.vpad('0,3')
        r = hw.press('A,START', 5, 2, lx=-300, ry=7, port=3)
        s.assertEqual(r['port'], 3)
        wr = [c for c in s.cmds('poke') if c['addr'] == hex(s.sim.VP + 4 + 60)]
        s.assertEqual(len(wr), 1); s.assertEqual(wr[0]['hex'], struct.pack('<H', 5).hex() + struct.pack('<H8s4h', 0x10, bytes([255] + [0] * 7), -300, 0, 0, 7).hex())
        s.assertEqual(bytes(s.sim.vp[:2]), bytes([9, 0]))                                   # 0 and 3 from `vpad`, nothing else added
        hw.press('B', 4, port=1)
        s.assertEqual(bytes(s.sim.vp[:2]), bytes([11, 0]))                                  # port 1 added by the press (auto), others kept
        for bad in (4, -1, 'x'): s.assertRaisesRegex(hw.HwError, 'port', hw.press, 'A', 4, port=bad)
        s.assertEqual([x['port'] for x in s.sim.presses], [3, 1])
        v = hw.move(0, 20000, 6, port=2); s.assertEqual(v['port'], 2)
        hw.look(5, 5, 3, port=1); hw.buttons('X', 3, port=3)
        s.assertEqual([x['port'] for x in s.sim.presses], [3, 1, 2, 1, 3])

    def test_press_only_moves_port_zero_player(s):
        s.start('game', 'b30'); p0 = hw.player()['pos']
        hw.move(0, 32767, 30, port=2); p1 = hw.player()['pos']
        s.assertEqual(p1, p0)                                                               # port 2 is another seat: player 1 stays
        hw.move(0, 32767, 30, port=0); s.assertGreater(abs(hw.player()['pos'][1] - p0[1]) + abs(hw.player()['pos'][0] - p0[0]), 0.5)

    def test_vpad_commands_and_pads(s):
        s.start('game', 'b30')
        s.assertEqual(hw.pads()['kinds'], ['none'] * 4)
        r = hw.vpad('0,3'); s.assertEqual((r['ports'], r['exclusive']), ([0, 3], []))
        s.assertEqual(hw.pads()['kinds'], ['virtual', 'none', 'none', 'virtual'])
        s.sim.real_pads = {0, 1}                                                            # the owner plugs in pads 0 and 1: a real pad wins on a masked port
        k = hw.pads(); s.assertEqual(k['kinds'], ['real', 'real', 'none', 'virtual']); s.assertEqual((k['mask'], k['virtual']), (9, [3]))
        s.assertEqual([o['was_connected'] for o in k['ports']], [1, 1, 0, 1])
        hw.vpad('0,3', '0'); s.assertEqual(hw.pads()['kinds'], ['virtual', 'real', 'none', 'virtual'])   # exclusive: takeover of port 0
        s.assertRaisesRegex(hw.HwError, 'not in ports', hw.vpad, '3', '0'); s.assertRaisesRegex(hw.HwError, 'port numbers', hw.vpad, '5')
        s.assertRaisesRegex(hw.HwError, 'ports=', hw.vpad, '')
        o = hw.vpad('off'); s.assertEqual((o['mask'], o['exclusive']), (0, 0)); s.assertEqual(o['was']['virtual'], [0, 3])
        s.assertEqual(bytes(s.sim.vp), bytes(84)); s.assertEqual(hw.pads()['kinds'], ['real', 'real', 'none', 'none'])
        v = hw.state(); s.assertEqual(v['pads']['kinds'], ['real', 'real', 'none', 'none'])    # state carries the same field

    def test_vpad_off_warns_with_split_screen(s):
        s.start('menu', split=[2]); s.sim.real_pads = {0}; hw.vpad('1')
        hw.to_game('b30', players=2, ports='0,1', allow_unverified=True, fresh=True)
        o = hw.vpad('off'); s.assertIn('reconnect', o['warning']); s.assertEqual(s.sim.vp[0], 0)      # warns, then does it (decision 3)

    def test_release_hands_back(s):
        """lease release sends vpad off (mask, exclusive, presses); a split-screen game on a fake seat is left first"""
        s.start('game', 'b30'); hw.vpad('0,2', '2'); hw.press('A', 30, port=2)
        n0 = len(s.cmds())
        r = hw.release(); s.assertTrue(r['released']); s.assertEqual(r['vpad']['off']['mask'], 0)
        s.assertEqual(bytes(s.sim.vp), bytes(84)); s.assertFalse([c for c in s.cmds()[n0:] if c['cmd'] == 'load_map']); s.assertEqual(r['vpad']['exit'], 'cold_reboot')   # D-proc-102: every release reboots, in a game too
        s.assertEqual(s.sim.relaunches, 1)
        hw.acquire('A', 't'); r = hw.release(); s.assertEqual(r['vpad']['exit'], 'cold_reboot'); s.assertTrue(r['vpad']['clean']); s.assertEqual(s.sim.relaunches, 2)      # (even a clean menu is rebooted: no decision)

    def test_to_game_players_needs_override(s):
        s.start('menu'); s.assertRaisesRegex(hw.HwError, 'split_pc_path is unverified', hw.to_game, 'a10', players=2, ports='0,3')

    def test_release_vpad_off_runs_when_leaving_fails(s):
        s.start('game', 'b30'); hw.vpad('0'); orig = hw.agent
        def bad(cmd, *a, **k):
            if cmd == 'launch_net': raise hw.HwError('boom')                                  # (the cold reboot fails)
            return orig(cmd, *a, **k)
        hw.agent = bad
        try: r = hw.release()
        finally: hw.agent = orig
        s.assertIn('LEAVE_GAME_FAILED', r['vpad']); s.assertEqual(bytes(s.sim.vp), bytes(84))

    def test_acquire_after_takeover_hands_back(s):
        """a lease not released cleanly (expired, forced) is handed back by the next holder before it is granted"""
        s.start('menu'); s.sim.real_pads = {0}; hw.vpad('3'); b0 = hw.BUDGET; hw.BUDGET = 0.3
        try:
            hw.renew(ttl=0.7); time.sleep(1.0); tok = hw.TOKEN
            hw.OWNER, hw.TOKEN = 'B', None
            r = hw.acquire('B', 't', force=True)
        finally: hw.BUDGET = b0
        s.assertEqual(r['takeover'], 'A'); s.assertIn('off', r['vpad_handback']); s.assertEqual(bytes(s.sim.vp), bytes(84))

    def test_release_leaves_split_screen_first(s):
        s.start('menu', split=[]); s.sim.real_pads = {0}; hw.vpad('3')
        r = hw.to_game('a10', players=2, ports='0,3', allow_unverified=True); s.assertEqual(r['players'], 2); s.assertEqual(hw.state()['local_players'], 2)
        s.assertEqual(struct.unpack('<h', bytes(s.sim.mem[PC_ + i] for i in range(2)))[0], 2)
        n0 = len(s.cmds()); r = hw.release()
        after = [c['cmd'] for c in s.cmds()[n0:]]
        s.assertTrue(r['vpad']['clean'], r); s.assertEqual(r['vpad']['off']['mask'], 0)
        s.assertNotIn('load_map', after); s.assertEqual(r['vpad']['exit'], 'cold_reboot'); s.assertEqual(s.sim.relaunches, 1)      # D-proc-102: a split screen is rebooted, no load_map ui
        s.assertEqual((s.sim.screen, s.sim.players), ('title', 1)); s.assertEqual(r['vpad']['verified']['request_count'], 1)
        s.assertEqual(r['vpad']['split_globals'], {'count': 1, 'join_list': [0, -1, -1, -1]})

    def addr_i(s, after, addr):
        """index (in the commands after `after`) of the first poke of `addr`, or None"""
        for i, c in enumerate(s.cmds()[after:]):
            if c['cmd'] == 'poke' and int(c['addr'], 0) == addr: return i

    def test_release_from_a_game_without_virtual_pads_ends_on_the_menu(s):
        """D-proc-97 (#145) case 1: a lease that ends in a game with no virtual pad (a real pad, one player): the release still leaves to the ui map"""
        s.start('game', 'b30'); s.sim.real_pads = {0}; s.assertEqual(hw.pads()['virtual'], [])
        n0 = len(s.cmds()); r = hw.release(); v = r['vpad']
        s.assertTrue(r['released']); s.assertTrue(v['clean'], v); s.assertNotIn('CLEAN_FAILED', v)
        s.assertEqual((s.sim.screen, s.sim.map, s.sim.players), ('title', 'ui', 1)); s.assertEqual(len([c for c in s.cmds()[n0:] if c['cmd'] == 'load_map']), 0); s.assertEqual(v['exit'], 'cold_reboot')
        s.assertEqual((v['verified']['screen'], v['verified']['map'], v['verified']['pads_off']), ('menu', 'ui', True)); s.assertIn(v['verified']['players'], (None, 1))
        s.assertLessEqual(v['verified']['request_count'], 1)

    def test_release_after_a_split_game_on_virtual_ports_leaves_a_menu_that_is_not_split(s):
        """case 2, the 139-a sequence: a 2-player game on virtual ports, then the release. The request globals are reset BEFORE the ui load (the load reads
        the count: resetting them afterwards left the menu split), the virtual pads go off after the game is left, and the peek check passes"""
        s.start('menu', split=[]); s.sim.real_pads = {0}; hw.vpad('3')
        s.assertEqual(hw.to_game('a10', players=2, ports='0,3', allow_unverified=True)['players'], 2)
        n0 = len(s.cmds()); r = hw.release(); v = r['vpad']
        s.assertTrue(v['clean'], v); s.assertNotIn('CLEAN_FAILED', v)
        s.assertEqual(v['exit'], 'cold_reboot'); s.assertFalse([c for c in s.cmds()[n0:] if c['cmd'] == 'load_map'])                    # the reboot resets the request globals, no load_map ui (D-proc-102)
        s.assertEqual((s.sim.screen, s.sim.map, s.sim.players), ('title', 'ui', 1))                  # the title came up with ONE player
        s.assertIn(v['verified']['players'], (None, 1)); s.assertEqual(v['verified']['request_count'], 1); s.assertEqual(bytes(s.sim.vp), bytes(84))

    def test_release_rebuilds_a_menu_that_stayed_split(s):
        """the state the owner saw on the TV: the console already on the ui map but split (count 2), the lease ending there: the cold reboot (D-proc-102)"""
        s.start('menu'); hw._set_split(2, [0, 1]); s.sim.players = 2; s.sim.unspawn()
        s.assertEqual(hw._players()[0], 2); n0 = len(s.cmds()); r = hw.release(); v = r['vpad']
        s.assertTrue(v['clean'], v); s.assertEqual(len([c for c in s.cmds()[n0:] if c['cmd'] == 'load_map']), 0)      # a split menu is a cold reboot, never load_map ui
        s.assertEqual(v['exit'], 'cold_reboot'); s.assertEqual(s.sim.relaunches, 1)
        s.assertEqual((s.sim.screen, s.sim.map, s.sim.players), ('title', 'ui', 1)); s.assertIn(v['verified']['players'], (None, 1))

    def test_release_on_a_clean_menu_still_cold_reboots(s):
        """case 3 (D-proc-102): already on the clean menu, one player, no virtual pad: no decision, the release still relaunches once, no load_map, no
        screenshot (no widget check); the same again on the next release"""
        s.start('menu'); n0 = len(s.cmds()); r = hw.release(); v = r['vpad']
        s.assertEqual((v['exit'], v['clean']), ('cold_reboot', True)); s.assertEqual(v['verified']['map'], 'ui'); s.assertEqual(s.sim.relaunches, 1)
        s.assertFalse([c for c in s.cmds()[n0:] if c['cmd'] in ('load_map', 'screenshot')]); s.assertEqual(s.sim.screen, 'title')
        hw.acquire('A', 't'); r = hw.release(); s.assertEqual(r['vpad']['exit'], 'cold_reboot'); s.assertTrue(r['vpad']['clean']); s.assertEqual(s.sim.relaunches, 2)

    def test_release_with_the_console_not_heard_sends_nothing_and_does_not_claim_clean(s):
        """case 4: the console is silent (its own watchdog clears the pads): the lease is still released, no command is sent, the result says skipped"""
        s.start('game', 'b30'); s.sim.screen = 'dead'; s.mock.settle(7 * TS)
        with quiet():
            n0 = len(s.cmds()); r = hw.release()
        s.assertTrue(r['released']); s.assertIn('console not heard', r['vpad']['skipped']); s.assertNotIn('clean', r['vpad']); s.assertNotIn('CLEAN_FAILED', r['vpad'])
        s.assertEqual(len(s.cmds()), n0)

    def test_release_relaunches_when_the_player_word_sticks_on_the_menu(s):
        """HW 139: after the 2-player game the live local-player word stays 2 on the ui map (the game rewrites it, a poke does not hold): the release
        verifies it, relaunches to the title once, and the second check passes"""
        s.start('menu', split=[]); s.sim.real_pads = {0}; hw.vpad('3'); s.sim.sticky_split = 2
        hw.to_game('a10', players=2, ports='0,3', allow_unverified=True)
        n0 = len(s.cmds()); r = hw.release(); v = r['vpad']
        s.assertTrue(v['clean'], v); s.assertIn('relaunched', v['relaunch']); s.assertEqual(s.sim.relaunches, 1); s.assertEqual(s.cmds()[n0:].count(None), 0)
        s.assertEqual([c['cmd'] for c in s.cmds()[n0:]].count('load_map'), 0)                        # pause-menu exit (the word sticks), then the cold reboot; never load_map ui (D-proc-99)
        s.assertEqual((s.sim.screen, s.sim.map, s.sim.players), ('title', 'ui', 1)); s.assertNotIn('CLEAN_FAILED', v)

    def test_to_game_from_a_split_menu_relaunches_before_the_menu_plan(s):
        """HW 139: scene-load / to_game from a ui map whose player word is above 1: the menu plan went wrong 3 times; now reset, relaunch, check, then the plan"""
        s.start('menu'); s.sim.sticky_split = 2; s.sim.players = 2; s.sim.unspawn(); s.assertEqual(hw._players()[0], 2)
        r = hw.to_game('a10', 'heroic', via='menu'); s.assertTrue(r['loaded'])
        s.assertEqual(s.sim.relaunches, 1); s.assertTrue([n for n in r['notes'] if 'the menu was split' in n]); s.in_game('a10')
        s.assertEqual(s.sim.players, 1)

    def test_release_that_cannot_reach_the_menu_says_clean_failed_loudly(s):
        """the console never takes the ui load: the lease is released anyway, vpad off still ran, one CLEAN_FAILED line on stderr and in the result, CLI exit 5"""
        s.start('game', 'b30'); hw.vpad('0'); s.sim.quit_refused = s.sim.relaunch_refused = True; err = io.StringIO()      # (neither the pause-menu quit nor the cold reboot works)
        with contextlib.redirect_stderr(err): r = hw.release()
        v = r['vpad']; s.assertTrue(r['released']); s.assertFalse(v['clean']); s.assertIn('CLEAN_FAILED', v); s.assertIn('LEAVE_GAME_FAILED', v)
        s.assertEqual(bytes(s.sim.vp), bytes(84)); s.assertIn('CLEAN_FAILED: the console is not clean', err.getvalue()); s.assertEqual(s.sim.screen, 'game')
        s.assertTrue(any(e['cmd'] == 'CLEAN_FAILED' for e in hw.log_tail()))
        s.assertEqual(hw._exit5(r)['exit_code'], 5)

    def test_release_on_a_black_menu_relaunches_and_verifies_the_menu_is_drawn(s):
        """#157: the globals say menu / ui / one player but nothing is drawn (the owner's black screen: frames are presented, GPU EST 25 %). The real check reads
        the console's gov_gpu_busy_last / gov_gi_seq, relaunches dev.xbe once, reads it again: drawn, clean, no CLEAN_FAILED. Only the console (Sim) is injected."""
        s.start('menu'); s.sim.black = True; s.assertTrue(hw._is_clean(hw._clean_view())); n0 = len(s.cmds())
        r = hw.release(); v = r['vpad']
        s.assertTrue(r['released']); s.assertTrue(v['clean'], v); s.assertNotIn('CLEAN_FAILED', v)
        s.assertEqual(s.sim.relaunches, 1); s.assertNotIn('black_screen', v)                       # D-proc-102: the release's own reboot already brought the picture back
        s.assertIs(v['drawn']['drawn'], True); s.assertGreaterEqual(v['drawn']['est_pct'], hw.DRAWN_MIN_PCT)
        s.assertEqual([c['cmd'] for c in s.cmds()[n0:]].count('launch_net'), 1)

    def test_release_whose_reboot_comes_up_black_relaunches_once_more(s):
        """#157 kept: the release reboot itself comes up black (frames presented, GPU EST 25 %): one more relaunch, then drawn and clean"""
        s.start('menu'); s.sim.black = s.sim.black_sticky = True; orig = hw.agent; seen = []
        def agent(cmd, *a, **k):
            if cmd == 'launch_net' and seen: s.sim.black_sticky = False                       # (the second relaunch brings the picture)
            if cmd == 'launch_net': seen.append(1)
            return orig(cmd, *a, **k)
        hw.agent = agent
        try: v = hw.release()['vpad']
        finally: hw.agent = orig
        s.assertTrue(v['clean'], v); s.assertEqual(s.sim.relaunches, 2); s.assertIn('relaunched', v['relaunch_drawn']); s.assertIs(v['black_screen']['drawn'], False)
        s.assertLess(v['black_screen']['est_pct'], 40); s.assertGreater(v['black_screen']['frames'], 0); s.assertIs(v['drawn']['drawn'], True)

    def test_release_on_a_menu_that_stays_black_after_the_relaunch_says_clean_failed(s):
        """#157: the relaunches do not bring the picture back: the reboot and ONE more (two in all), then CLEAN_FAILED on stderr, in the result and in the log, CLI exit 5"""
        s.start('menu'); s.sim.black = s.sim.black_sticky = True; err = io.StringIO()
        with contextlib.redirect_stderr(err): r = hw.release()
        v = r['vpad']; s.assertTrue(r['released']); s.assertFalse(v['clean']); s.assertIn('CLEAN_FAILED', v); s.assertIs(v['drawn']['drawn'], False)
        s.assertEqual(s.sim.relaunches, 2); s.assertIn('CLEAN_FAILED: the console is not clean', err.getvalue()); s.assertIn('GPU EST >= 50', err.getvalue())
        s.assertTrue(any(e['cmd'] == 'CLEAN_FAILED' for e in hw.log_tail())); s.assertEqual(hw._exit5(r)['exit_code'], 5)

    def test_release_does_not_trust_one_drawn_read_that_was_a_stale_window(s):
        """#157: the first busy read is a stale drawn value, the next ones are black: one drawn read is NOT drawn (the view judges the mean), so the release relaunches"""
        s.start('menu'); s.sim.stale_first = True; r = hw.release(); v = r['vpad']
        s.assertEqual(s.sim.relaunches, 2); s.assertIs(v['black_screen']['drawn'], False); s.assertIs(v['drawn']['drawn'], True); s.assertTrue(v['clean'], v)   # (the release reboot + the #157 one)

    def test_release_on_a_drawn_menu_relaunches_once(s):
        """D-proc-102: a drawn menu is rebooted too (once, no second #157 relaunch), drawn reported"""
        s.start('menu'); n0 = len(s.cmds()); r = hw.release(); v = r['vpad']
        s.assertTrue(v['clean']); s.assertIs(v['drawn']['drawn'], True); s.assertEqual(s.sim.relaunches, 1); s.assertNotIn('black_screen', v)
        s.assertEqual([c['cmd'] for c in s.cmds()[n0:]].count('launch_net'), 1)

    def test_release_on_a_low_gpu_reading_with_a_picture_is_not_black(s):
        """#253 (owner 12-01: the menu was fine; est 11.5 % was the attract video): the GPU estimate stays low but the screenshot shows a picture: drawn, clean,
        no second relaunch, no CLEAN_FAILED. The real recheck path (nap, view, screenshot, pixels); only the console (Sim) is injected"""
        s.start('menu'); s.sim.gpu_low = True; n0 = len(s.cmds()); v = hw.release()['vpad']
        s.assertTrue(v['clean'], v); s.assertNotIn('CLEAN_FAILED', v); s.assertNotIn('black_screen', v); s.assertEqual(s.sim.relaunches, 1)
        s.assertIs(v['drawn']['drawn'], True); s.assertEqual(v['drawn']['recheck'], 'screenshot'); s.assertLess(v['drawn']['first_est_pct'], hw.DRAWN_MIN_PCT)
        s.assertGreater(v['drawn']['picture']['lit'], hw.PICTURE_MIN_LIT); s.assertEqual(len([c for c in s.cmds()[n0:] if c['cmd'] == 'screenshot']), 1)

    def test_release_on_a_low_gpu_reading_and_no_readable_screenshot_does_not_relaunch_on_that_alone(s):
        """#253: nothing to look at (the console refuses the shot): the reading alone is not black: no second relaunch, no CLEAN_FAILED, drawn None with the note"""
        s.start('menu'); s.sim.gpu_low = True; s.sim.shot_refuse = 5; v = hw.release()['vpad']
        s.assertEqual(s.sim.relaunches, 1); s.assertIs(v['drawn']['drawn'], None); s.assertNotIn('CLEAN_FAILED', v); s.assertTrue(v['clean'], v)
        s.assertIn('cannot tell', v['drawn']['note'])

    def test_a_black_picture_has_no_lit_pixels_and_a_menu_picture_does(s):
        import pngio
        s.start('menu'); p = os.path.join(s.ag, 'pic.bmp')
        with open(p, 'wb') as f: f.write(s.sim.shot_bmp())
        s.assertGreater(hw.picture_fraction(p), 0.9)
        s.sim.black = True
        with open(p, 'wb') as f: f.write(s.sim.shot_bmp())
        s.assertEqual(hw.picture_fraction(p), 0.0)

    def test_ls_reports_count_and_hash_and_a_cut_listing_loudly(s):
        """#253: the console's dir reply is cut at ~1000 B (the Sim cuts the same way): the listing says maybe_truncated / complete False, strict refuses it, and
        count + sha1 identify a listing whatever its order; a small folder is complete"""
        s.start('menu')
        for i in range(60): s.sim.files['big\\file_with_a_long_name_%03d.bin' % i] = b'x' * i
        s.sim.files['small\\a.bin'] = b'1'; s.sim.files['small\\b.bin'] = b'22'
        r = hw.ls('big'); s.assertTrue(r['maybe_truncated']); s.assertFalse(r['complete']); s.assertLess(r['count'], 60)
        with s.assertRaisesRegex(hw.HwError, 'may be cut'): hw.ls('big', strict=True)
        k = hw.ls('small', strict=True); s.assertTrue(k['complete']); s.assertEqual(k['count'], 2)
        s.assertEqual((k['count'], k['sha1']), hw.ls_digest(list(reversed(k['entries']))))
        s.sim.files['small\\c.bin'] = b'3'; s.assertNotEqual(hw.ls('small')['sha1'], k['sha1'])

    def test_an_empty_argument_is_refused_not_defaulted(s):
        """#253: PowerShell / wsl pass an empty string as nothing at all; here a lone '' or key= is an error, never the default"""
        for argv in (['ensure_build', ''], ['ensure_build', 'tag='], ['ls', ''], ['to_game', 'a10', 'difficulty=']):
            with s.assertRaisesRegex(hw.HwError, 'empty argument', msg=argv): hw.parse(argv)
        s.assertEqual(hw.parse(['ls'])[1], {'path': '', 'strict': 'false'})                    # (the default stays for an omitted one)

    def one_cold_reboot(s):
        """D-proc-102 / #225: whatever the lease leaves, the release relaunches once, never quits through the pause menu, never loads ui, never takes a
        widget screenshot, and ends clean on the title"""
        n0 = len(s.cmds()); out = hw.release()['vpad']
        s.assertEqual(out['exit'], 'cold_reboot'); s.assertTrue(out['clean'], out); s.assertEqual(s.sim.relaunches, 1)
        s.assertFalse([c for c in s.cmds()[n0:] if c['cmd'] in ('load_map', 'screenshot')]); s.assertEqual((s.sim.screen, s.sim.vp[0]), ('title', 0))
        s.assertNotIn('widget', out); s.assertNotIn('cold_reason', out)

    def test_every_release_is_a_cold_reboot_from_a_level(s): s.start('game', 'b30'); s.one_cold_reboot()
    def test_every_release_is_a_cold_reboot_from_a_bare_menu(s): s.start('menu'); s.sim.widget = False; s.one_cold_reboot()
    def test_every_release_is_a_cold_reboot_from_a_clean_menu(s): s.start('menu'); s.one_cold_reboot()
    def test_every_release_is_a_cold_reboot_from_a_busy_menu(s): s.start('menu'); hw.vpad('0'); s.one_cold_reboot()

    def test_release_without_a_live_console_is_quiet(s):
        r = hw.release(); s.assertEqual(r['released'], True); s.assertIn('skipped', r['vpad'])    # no agent: no commands, no wait

    def test_to_game_players(s):
        """task 023: players=2 on ports 0,3 sets the request globals and accepts local_players 2 (no split-screen reload);
        a later one-player to_game resets the stale count; bad arguments send nothing"""
        s.start('menu'); r = hw.to_game('a10', players=2, ports='0,3', allow_unverified=True)
        s.assertEqual((r['loaded'], r['players'], r['ports'], r['attempts']), (True, 2, [0, 3], 1)); s.assertEqual(hw.state()['local_players'], 2)
        s.assertEqual(struct.unpack('<h', bytes(s.sim.mem[PC_ + i] for i in range(2)))[0], 2)
        s.assertEqual(struct.unpack('<4h', bytes(s.sim.mem[JL_ + i] for i in range(8))), (0, 3, -1, -1))
        s.assertFalse(hw.to_game('a10', players=2, ports='0,3', allow_unverified=True)['loaded'])                  # already there with 2 players
        r = hw.to_game('b30'); s.assertTrue(r['loaded']); s.assertIn('%d local players (split screen): reload' % 2, r['notes'])
        s.assertIn('player count / join list reset to one player', r['notes']); s.assertEqual(hw.state()['local_players'], 1)
        n = len(s.cmds())
        for kw, why in (({'players': 5}, 'players 1..4'), ({'players': 2, 'ports': '0'}, 'distinct ports'), ({'players': 2, 'ports': '1,1'}, 'distinct'),
                        ({'players': 2, 'ports': '0,9'}, 'port 9'), ({'via': 'ui'}, 'via=ui')):
            s.assertRaisesRegex(hw.HwError, why, hw.to_game, 'a10', **kw)
        s.assertEqual(len(s.cmds()), n)

    def test_vpad_compat_for_bench_tools(s):
        """tools/measure/t0d2_bench.py calls hw._vpad() with no argument: port 0 auto, nothing else touched"""
        s.start('game', 'b30'); hw.vpad('2'); hw._VPAD[:] = []; hw._vpad()
        s.assertEqual(bytes(s.sim.vp[:2]), bytes([5, 0]))                                   # port 2 (set earlier, read back) + port 0

    @slow
    def test_capture_pieces(s):
        hw.TS = TS if IODELAY else TS / 5; s.start('game', 'b30'); r = hw.capture(250)                       # (console time 5x faster here)
        s.assertEqual([c['seconds'] for c in s.cmds('capture')], [110.0, 110.0, 30.0]); s.assertEqual(len(r['captures']), 3)

    def test_log_send_before_result(s):
        s.start('game', 'b30'); hw.peek(0x11000, 4)
        log = readlog(s.ag)
        s.assertTrue(all(set(e) >= {'t', 'owner', 'sid', 'kind', 'cmd', 'args', 'result'} for e in log))
        s.assertEqual([(e['kind'], e['cmd']) for e in log[-3:]], [('send', 'peek'), ('result', 'peek'), ('hw', 'peek')])
        s.assertEqual(log[-3]['id'], log[-2]['id']); s.assertNotIn(hw.TOKEN, json.dumps(log))



# ------------------------------------------------------------------------------------------------ task 010
class MenuPlan(unittest.TestCase):
    """task 044: the pure button sequence of to_game via=menu"""
    def seq(s, *a): return [b for b, _ in hw.menu_plan(*a)]

    def test_left_ten_then_right_to_the_level(s):
        """#156 (owner 11-30): the carousel does not wrap and opens on an unknown level: LEFT len(LEVELS), RIGHT index(want)"""
        s.assertEqual(len(hw.LEVELS), 10)
        s.assertEqual(s.seq('a10', 1), ['START', 'A', 'A'] + ['LEFT'] * 10 + ['A', 'A'])
        s.assertEqual(s.seq('c40', 1), ['START', 'A', 'A'] + ['LEFT'] * 10 + ['RIGHT'] * 7 + ['A', 'A'])

    def test_difficulty_wraps(s):
        for start in range(4):
            for dv in range(4):
                q = s.seq('a10', dv, start)[14:-1]; pos = start
                for b in q: pos = (pos + (1 if b == 'DOWN' else -1)) % 4
                s.assertEqual(pos, dv); s.assertLessEqual(len(q), 2)

    def test_bad_map(s):
        s.assertRaises(hw.HwError, hw.menu_plan, 'a99', 1)

    def test_every_start_level_lands_on_target(s):
        """a non-wrapping carousel (clamped at both ends), opened on ANY level, ends on the target"""
        n = len(hw.LEVELS)
        for a in range(n):
            for b in hw.LEVELS:
                q = s.seq(b, 1)[3:-2]; pos = a
                for x in q: pos = min(n - 1, max(0, pos + (1 if x == 'RIGHT' else -1)))
                s.assertEqual(hw.LEVELS[pos], b)


class Hw2(unittest.TestCase):
    """task 010: retries, player, core slot, files, hold + sample, pause drain, run. The agent dir sits in its own
    root here (the agent's local= paths resolve against its parent)."""
    def setUp(s):
        s.root = tmpdir(); s.ag = mark_mock(os.path.join(s.root, 'agent')); reset_hw(s.ag)
        hw.acquire('A', 'test'); s.mock = None

    def tearDown(s):
        if s.mock: s.mock.close()
        shutil.rmtree(s.root, ignore_errors=True)

    start, cmds, in_game = Console.start, Console.cmds, Console.in_game

    def test_read_retry_write_never(s):
        s.start('game', 'b30'); s.sim.mem[0x3B5000] = 9; s.sim.noreply = 2
        s.assertEqual(hw.peek(0x3B5000, 1)['hex'], '09'); s.assertEqual(len(s.cmds('peek')), 3)
        s.assertEqual(len([e for e in readlog(s.ag) if e['cmd'] == 'retry']), 2)
        s.sim.noreply = 3; s.assertRaisesRegex(hw.NoReply, 'no reply', hw.peek, 0x3B5000, 1)
        s.sim.noreply_poke = 1; n = len(s.cmds('poke'))                                     # #266: lost reply, applied: the default raises, resend=True succeeds by peek, no re-send
        s.assertRaisesRegex(hw.HwError, 'no reply', hw.poke, 0x3B5000, '07'); s.assertEqual(len(s.cmds('poke')), n + 1)   # (default: not recovered)
        s.sim.mem[0x3B5000] = 9; s.sim.noreply_poke = 1; n = len(s.cmds('poke'))
        s.assertEqual(hw.poke(0x3B5000, '07', resend=True)['readback'], '07'); s.assertEqual(len(s.cmds('poke')), n + 1); s.assertEqual(s.sim.mem[0x3B5000], 7)
        s.assertRaisesRegex(hw.HwError, 'not read-only', hw.agent, 'poke', 10, retries=1, addr='0x3b5000', hex='00')
        real, calls = hw._agent1, []                                                        # a retry out of budget: the original error
        def fake(cmd, *a, **k):
            calls.append(cmd)
            if len(calls) == 1: raise hw.NoReply('peek: RuntimeError: no reply')
            raise hw.NotSent('not sent: no budget')
        hw._agent1 = fake
        try: s.assertRaisesRegex(hw.NoReply, r'no reply \(retry 1 not sent: not sent: no budget', hw.peek, 0x3B5000, 1)
        finally: hw._agent1 = real
        s.assertEqual(calls, ['peek', 'peek'])

    def test_peek_bounded_and_low_address(s):
        """#81 (job 079-camoon: a peek of 0 looped 12 min): the real agent answers ok with an empty hex for an unreadable address"""
        s.start('game', 'b30'); n = len(s.cmds('peek'))
        for a in (0, 4, 0xFFFF):                                                            # below 0x10000: refused before it is sent
            s.assertRaisesRegex(hw.NotSent, 'null page', hw.peek, a, 4)
            s.assertRaisesRegex(hw.NotSent, 'null page', hw._peek, a, 2048)
        s.assertEqual(len(s.cmds('peek')), n)
        s.sim.mem[0x10000] = 7; s.assertEqual(hw.peek(0x10000, 1)['hex'], '07')              # the first allowed address
        n = len(s.cmds('peek')); s.sim.unreadable = {0x3B5000}                              # an empty reply: one send, then an error
        s.assertRaisesRegex(hw.HwError, 'returned 0 bytes', hw.peek, 0x3B5000, 4); s.assertEqual(len(s.cmds('peek')), n + 1)
        n = len(s.cmds('peek')); s.sim.unreadable = {0x3B5400}                              # the 2nd 1024-B piece of 3000 bytes
        s.assertRaisesRegex(hw.HwError, 'returned 0 bytes', hw._peek, 0x3B5000, 3000); s.assertEqual(len(s.cmds('peek')), n + 2)
        n = len(s.cmds('peek')); s.sim.unreadable = set(); s.sim.noreply = 99               # no reply at all: 1 + 2 retries, then NoReply
        s.assertRaisesRegex(hw.NoReply, 'no reply', hw.peek, 0x3B5000, 4); s.assertEqual(len(s.cmds('peek')), n + 3)

    def test_poke_reply_lost_266(s):
        s.start('game', 'b30'); A = 0x3B5000; s.sim.mem[A] = 9
        def pokes(): return len(s.cmds('poke'))
        def lost(): return [e for e in readlog(s.ag) if e.get('cmd') == 'poke_lost']
        s.sim.noreply_poke = 1; n = pokes()                                                  # reply lost, write applied: peek proves it, one send
        s.assertEqual(hw.poke(A, '07', resend=True)['readback'], '07'); s.assertEqual((pokes() - n, s.sim.mem[A]), (1, 7))
        s.assertEqual(len(lost()), 1); s.assertIn('verified by peek', json.dumps(lost()[0]))
        s.sim.mem[A] = 9; s.sim.noreply_lost = 1; n = pokes()                                # not applied: re-sent once and verified
        s.assertEqual(hw.poke(A, '07', resend=True)['readback'], '07'); s.assertEqual((pokes() - n, s.sim.mem[A]), (2, 7))
        s.assertEqual(len(lost()), 2); s.assertIn('sent once more', json.dumps(lost()[1]))
        s.sim.mem[A] = 9; s.sim.noreply_lost = 2; n = pokes()                                # two losses in a row: the error, not a third send
        s.assertRaisesRegex(hw.HwError, 'no reply', hw.poke, A, '07', resend=True); s.assertEqual((pokes() - n, s.sim.mem[A]), (2, 9))
        s.sim.noreply_lost = 0; s.sim.mem[A] = 5; s.sim.noreply_lost = 1; n = pokes()        # neither old nor intended (the game moved it): the error
        s.sim.mem[A] = 9; real = hw._peek
        with mock.patch.object(hw, '_peek', lambda a, k: (s.sim.mem.__setitem__(A, 5), real(a, k))[1] if a == A and s.sim.noreply_lost == 0 else real(a, k)):
            s.assertRaisesRegex(hw.HwError, 'no reply', hw.poke, A, '07', resend=True)
        s.assertEqual(pokes() - n, 1)
        s.sim.noreply_lost = 0; s.sim.mem[A] = 9; s.sim.noreply_poke = 1; n = pokes()        # verify off (even opted in) and the default (command pokes): never recovered
        s.assertRaisesRegex(hw.HwError, 'no reply', hw.poke, A, '07', False, resend=True); s.assertEqual(pokes() - n, 1)
        s.sim.noreply_poke = 1; n = pokes()
        s.assertRaisesRegex(hw.HwError, 'no reply', hw.poke, A, '08'); s.assertEqual(pokes() - n, 1)
        s.sim.noreply_poke = 1; n = len(s.cmds('cpoke'))                                     # code=True: never recovered (cpoke is not the stubbed 'poke')
        real_c = s.sim.c_cpoke
        def cp(c): raise RuntimeError('no reply')
        with mock.patch.object(s.sim, 'c_cpoke', cp): s.assertRaisesRegex(hw.HwError, 'no reply', hw.poke, 0x20000, '90', code=True, resend=True)
        s.assertEqual(len(s.cmds('cpoke')) - n, 1)
        s.sim.noreply_poke = 1; n = pokes()                                                  # guarded (allowed by the caller): never recovered
        s.assertRaisesRegex(hw.HwError, 'no reply', hw.poke, hw.GUARD[0], '01', allow_guarded=True, resend=True); s.assertEqual(pokes() - n, 1)
        s.sim.mem[A] = 9; s.sim.noreply_poke = 1; n = pokes()                                # the default is fail closed: the lost reply raises, no peek, no re-send
        s.assertRaises(hw.NoReply, hw.poke, A, '07'); s.assertEqual(pokes() - n, 1)
        for k in range(60): s.sim.mem[A + k] = 1                                             # multi-piece (60 B = 51 + 9): the lost piece is recovered alone
        s.sim.noreply_lost = 1; n = pokes(); r = hw.poke(A, '02' * 60, resend=True)
        s.assertEqual((pokes() - n, r['readback']), (3, '02' * 60)); s.assertEqual(bytes(s.sim.mem[A + k] for k in range(60)), bytes([2]) * 60)
        s.sim.mem[A] = 7; s.sim.noreply_lost = 1; n = pokes()                                # old == new: nothing to prove, success without a re-send
        s.assertEqual(hw.poke(A, '07', resend=True)['readback'], '07'); s.assertEqual(pokes() - n, 1)

    def test_player_and_state_detail(s):
        s.start('game', 'b30'); p = hw.player()
        for a, b in zip(p['pos'] + [p['yaw']], [-61.4443, 38.9186, 0.7921, 5.3339]): s.assertAlmostEqual(a, b, 4)
        s.assertEqual((p['chain']['salt_ok'], p['chain']['object_type'], p['parent'], p['local_players']), (True, 'biped', None, 1))
        s.assertAlmostEqual(p['camera'][2] - p['pos'][2], 0.62, 4); s.assertEqual((p['health'], p['shield'], p['bsp']), (1.0, 1.0, 0))
        s.assertAlmostEqual(math.atan2(p['aim'][1], p['aim'][0]) % (2 * math.pi), p['yaw'], 4)
        v = hw.state(); s.assertEqual((v['local_players'], v['cutscene'], v['input_disabled'], v['game_speed']), (1, False, False, 1.0))
        s.sim.in_vehicle = True; s.mock.settle(3 * TS); s.assertEqual(hw.player()['parent']['type'], 'vehicle')
        s.sim.w(s.sim.PD, struct.pack('<H', 0x1234))                                       # stale player datum
        s.assertRaisesRegex(hw.HwError, 'salt 0x1234', hw.player)
        s.sim.screen, s.sim.map = 'menu', 'ui'; s.sim.unspawn(); s.mock.settle(5 * TS)
        s.assertRaisesRegex(hw.HwError, 'not in game', hw.player)

    def test_core_save_load(s):
        s.start('game', 'b30'); s.sim.core_stuck = True; s.sim.mem[hw.CORE_LOAD] = 1
        s.assertRaisesRegex(hw.HwError, 'already 1', hw.core_load); s.sim.mem[hw.CORE_LOAD] = 0; s.sim.core_stuck = False
        r = hw.core_save(); s.assertEqual((r['saved'], r['size'], r['map']), (True, hw.CORE_SIZE, 'b30'))
        s.assertEqual(hw.core_slot()['pos'], r['pos'])
        hw.move(0, 32767, 60)
        L = hw.core_load(expect=','.join(map(str, r['pos'])))
        s.assertEqual(L['after']['pos'], r['pos']); s.assertGreater(L['moved'], 4); s.assertEqual(L['error_to_expect'], 0)

    def test_core_expect_and_stuck(s):
        s.start('game', 'b30'); hw.core_save()
        s.assertRaisesRegex(hw.HwError, 'from the expected', hw.core_load, '1,2,3')
        s.sim.core_stuck = True
        s.assertRaisesRegex(hw.HwError, 'not consumed.*written back to 0', hw.core_save); s.assertEqual(s.sim.mem[hw.CORE_SAVE], 0)

    def test_writes_reserve_and_write_back(s):
        s.start('game', 'b30'); s.sim.core_stuck = True; n = len(s.cmds('poke'))
        hw.DEADLINE = time.time() + 2 * hw.cmd_s()                                         # room for the poke, not the write-back
        s.assertRaisesRegex(hw.NotSent, 'including its write-back', hw._core_request, hw.CORE_SAVE, 'core_save')
        hw.DEADLINE = time.time() + 2 * hw.cmd_s()
        s.assertRaisesRegex(hw.NotSent, 'including its write-back', hw._set_speed, 0.0, 1.0, 'paused')
        s.assertEqual(len(s.cmds('poke')), n); s.assertEqual(s.sim.speed, 1.0)
        hw.DEADLINE = None; real = hw._u8; calls = []
        def u8(a):                                                                         # the budget runs out after the write
            calls.append(a)
            if len(calls) > 1: raise hw.NotSent('not sent: no budget')
            return real(a)
        hw._u8 = u8
        try:
            with s.assertRaisesRegex(hw.Unknown, 'after the write.*NotSent.*written back'): hw.core_save()
        finally: hw._u8 = real
        s.assertEqual(s.sim.mem[hw.CORE_SAVE], 0); s.assertEqual([c['hex'] for c in s.cmds('poke')[-2:]], ['01', '00'])
        real_tf = hw._ticks_follow
        def tf(flat, budget=None): raise hw.NoReply('peek: no reply')
        hw._ticks_follow = tf
        try: s.assertRaisesRegex(hw.Unknown, 'game_speed 0.*written back', hw.pause)
        finally: hw._ticks_follow = real_tf
        s.assertEqual(s.sim.speed, 1.0)
        s.sim.core_stuck = False; real_ls = hw._ls                                          # post-write reads out of budget
        def ls(*a, **k): raise hw.NotSent('not sent: no budget')
        hw._ls = ls
        try: s.assertRaisesRegex(hw.Unknown, 'core_save \\(consumed\\): a write was already sent', hw.core_save)
        finally: hw._ls = real_ls

    def test_speed_verify_needs_a_flat_window(s):
        """M5: ticks that stall for less than FLAT_S between steps (a bursty drain) are not 'paused'"""
        real_status, real_ts = hw.status, hw.TS; hw.TS = 0.2; t0 = time.time(); k = [0]
        def stairs():
            k[0] += 1; return {'pong': {'presents': k[0], 'ticks': 100 + 10 * int((time.time() - t0) / (0.25 * hw.FLAT_S * hw.TS))}}
        def flat():
            k[0] += 1; return {'pong': {'presents': k[0], 'ticks': 100}}
        try:
            hw.status = stairs; s.assertFalse(hw._ticks_follow(True, budget=2))
            hw.status = flat; s.assertTrue(hw._ticks_follow(True, budget=2))
        finally: hw.status, hw.TS = real_status, real_ts

    def test_to_game_presses_start_once(s):
        """M3: a title whose load never comes: START once in the whole to_game, not per attempt"""
        s.start('title', load_s=1e6)
        s.assertRaisesRegex(hw.HwError, 'failed after 3 attempts', hw.to_game, 'a10', timeout=300, via='pc')
        s.assertEqual(len([x for x in s.sim.presses if x['buttons'] & 0x10]), 1)
        s.assertEqual(len(s.cmds('load_map')), 3)

    def test_screenshot_names_from_g_shot_last_and_shots_prune(s):
        """task 033a: screenshot() names the file from g_shot_last (no listing race), reports a refused shot (ss_err), `shots prune keep=N`"""
        s.start('game', 'b30')
        for _ in range(4): r = hw.screenshot()
        s.assertEqual((r['file'], r['shot']), ('screenshots\\shot0004.bmp', 4))
        s.sim.shot_refuse = 1; r = hw.screenshot()
        s.assertIsNone(r['file']); s.assertEqual(r['ss_err'], 1); s.assertIn('disk full', r['note']); s.sim.shot_refuse = 0
        st = hw.shots('status'); s.assertEqual((st['g_shot_count'], st['g_shot_last']), (4, 4))
        r = hw.shots('prune', '1'); s.assertEqual((r['pruned'], r['keep']), (3, 1))
        s.assertEqual([e[0] for e in hw.ls('screenshots')['entries']], ['shot0004.bmp'])
        s.assertRaisesRegex(hw.HwError, 'keep=N', hw.shots, 'prune', None)
        s.assertRaisesRegex(hw.HwError, 'status | shots prune', hw.shots, 'nope')
        rc, out = cli('--dry-run', '--assume', 'game:b30', '--agent-dir', s.ag, 'shots', 'status'); s.assertEqual(rc, 0, out)

    def test_core_other_map(s):
        s.start('game', 'a10'); s.sim.core = ('b30', dict(s.sim.pl, pos=[1.0, 2.0, 3.0]))     # the slot holds a b30 scene
        with open(hw.slot_path(), 'w') as f: json.dump({'map': 'b30', 'pos': [1.0, 2.0, 3.0], 't': 'earlier'}, f)
        L = hw.core_load()                                                                  # another map: skipped by the game
        s.assertEqual((L['moved'], L['expect']), (0, None)); s.assertIn('the game skips a core of another map', L['notes'][0])
        s.sim.screen, s.sim.map = 'menu', 'ui'; s.mock.settle(5 * TS); s.assertRaisesRegex(hw.HwError, 'not in game', hw.core_save)

    def test_files_get_put_ls_screenshot(s):
        s.start('game', 'b30'); r = hw.screenshot(fetch=True)
        s.assertEqual(r['file'], 'screenshots\\shot0001.bmp'); s.assertTrue(os.path.isfile(os.path.join(s.root, 'mod', 'screenshots', 'shot0001.png')))   # (a readable BMP is stored as PNG, task #60)
        s.assertEqual([e[0] for e in hw.ls('screenshots')['entries']], ['shot0001.bmp'])
        hw.core_save(); g = hw.get('d:/core/core.bin')
        s.assertEqual((g['bytes'], g['local']), (hw.CORE_SIZE, os.path.join(s.root, 'mod', 'telemetry', 'console', 'core.bin')))
        with open(g['meta']) as f: s.assertEqual(json.load(f)['slot_record']['map'], 'b30')
        s.assertRaisesRegex(hw.HwError, 'exists: overwrite=true', hw.get, 'core\\core.bin')
        hw.get('core\\core.bin', 'mod/telemetry/scenes/b30.bin'); hw.get('core\\core.bin', overwrite=True)
        s.assertRaisesRegex(hw.HwError, 'not on the console', hw.get, 'core\\nope.bin')
        s.assertRaisesRegex(hw.HwError, 'relative to', hw.get, 'core\\core.bin', '../x.bin')
        n = len(s.sim.log)
        for bad, why in (('core\\core.bin', 'no folders'), ('dev.xbe', 'deploy files'), ('a' * 48, 'no folders')):
            s.assertRaisesRegex(hw.HwError, why, hw.put, g['local'], bad)
        s.assertRaisesRegex(hw.HwError, 'outside', hw.put, __file__, 'x.bin'); s.assertEqual(len(s.sim.log), n)   # nothing sent
        p = hw.put(g['local'], 'b30_beach.bin'); s.assertEqual((p['bytes'], len(s.sim.files['b30_beach.bin'])), (hw.CORE_SIZE, hw.CORE_SIZE))
        s.assertRaisesRegex(hw.HwError, 'exists on the console', hw.put, g['local'], 'b30_beach.bin')
        hw.put(g['local'], 'b30_beach.bin', overwrite=True)
        rc, out = cli('--owner', 'A', '--token', hw.TOKEN, '--agent-dir', s.ag, 'get', 'screenshots/shot0001.bmp', HW_TIME_SCALE=str(TS))
        s.assertEqual(rc, 1); s.assertIn('exists', out['error'])

    def test_pull_crash_reports_copies_the_playtest_report_folder(s):
        """#323: D:\\crashes\\crash0001.txt / crash0002.txt are copied into telemetry; a stray crash0000.tmp and foreign files are not; a console without the folder gives []"""
        s.start('menu')
        s.assertEqual(hw.pull_crash_reports(), [])
        s.sim.files['crashes\\crash0001.txt'] = b'P323 SEQ=00000001\r\nKeBugCheckEx code=00000290\r\n'
        s.sim.files['crashes\\crash0002.txt'] = b'P323 SEQ=00000002\r\n'
        s.sim.files['crashes\\crash0000.tmp'] = b'half'; s.sim.files['crashes\\foreign.bin'] = b'x'
        r = hw.pull_crash_reports('mod/telemetry/323')
        s.assertEqual([g['name'] for g in r], ['crash0001.txt', 'crash0002.txt'])
        for g in r:
            s.assertEqual(g['local'], os.path.join(s.root, 'mod', 'telemetry', '323', g['name']))
            with open(g['local'], 'rb') as f: s.assertEqual(f.read(), s.sim.files['crashes\\' + g['name']])
        s.assertEqual(sorted(os.listdir(os.path.join(s.root, 'mod', 'telemetry', '323'))), ['crash0001.txt', 'crash0002.txt'])
        s.sim.files['crashes\\crash0001.txt'] = b'P323 SEQ=00000003\r\n'                    # a later boot replaced the slot: pulled again, overwritten
        hw.pull_crash_reports('mod/telemetry/323')
        with open(os.path.join(s.root, 'mod', 'telemetry', '323', 'crash0001.txt'), 'rb') as f: s.assertEqual(f.read(), b'P323 SEQ=00000003\r\n')
        rc, out = cli('--owner', 'A', '--token', hw.TOKEN, '--agent-dir', s.ag, 'pull-crashes', 'local=mod/telemetry/323b', HW_TIME_SCALE=str(TS))
        s.assertEqual(rc, 0, out); s.assertEqual([g['name'] for g in out['result']['reports']] if 'result' in out else [g['name'] for g in out['reports']], ['crash0001.txt', 'crash0002.txt'])

    def test_get_screenshot_is_stored_as_png(s):
        """task #60: a real BMP from the console is stored as a lossless PNG (stdlib), the BMP removed; 'bytes' stays the transfer size"""
        import struct, pngio
        s.start('game', 'b30'); w, h = 8, 4
        px = b''.join(bytes((x * 30, y * 60, 200 - x, 7)) for y in range(h) for x in range(w))
        bmp = b'BM' + struct.pack('<IHHI', 54 + len(px), 0, 0, 54) + struct.pack('<IiiHHIIiiII', 40, w, -h, 1, 32, 0, len(px), 0, 0, 0, 0) + px
        s.sim.files['screenshots\\shot0042.bmp'] = bmp
        g = hw.get('screenshots\\shot0042.bmp')
        s.assertEqual((g['bytes'], g['local']), (len(bmp), os.path.join(s.root, 'mod', 'screenshots', 'shot0042.png')))
        s.assertFalse(os.path.exists(os.path.join(s.root, 'mod', 'screenshots', 'shot0042.bmp')))
        s.assertEqual(pngio.read_rgb(g['local']), pngio.decode_bmp(bmp)); s.assertEqual(g['png_bytes'], os.path.getsize(g['local']))
        s.assertRaisesRegex(hw.HwError, 'exists: overwrite=true', hw.get, 'screenshots\\shot0042.bmp')       # the PNG counts as the existing copy
        s.assertEqual(hw.get('screenshots\\shot0042.bmp', overwrite=True)['local'], g['local'])

    def test_move_sample_hold(s):
        hw.TS = max(TS, 0.06); s.start('game', 'b30')                                       # (before the Sim: its clock uses it)
        r = hw.move_sample(0, 32767, 3000, 3)                                               # 100 s console time: >= 6 s here
        s.assertGreaterEqual(len(r['samples']), 1); s.assertAlmostEqual(r['displacement'], 3000 * 0.079, 0)
        s.assertTrue(any(x['speed'] > 0.07 for x in r['samples']), r['samples'])             # read DURING the hold
        s.assertEqual(r['end']['vel'], [0.0, 0.0, 0.0])
        s.assertEqual([c['cmd'] for c in s.cmds() if c['cmd'] in ('upload', 'play', 'press')], ['upload', 'play'])
        s.assertEqual(s.cmds('upload')[0]['name'], 'hwhold.inp')
        hw.pause(); s.assertRaisesRegex(hw.HwError, 'paused', hw.move_sample, 0, 32767, 30, 2)

    def test_pause_waits_for_the_drain(s):
        s.start('game', 'b30'); s.sim.drain = 2.0                                           # HW 003: ~60 ticks after the write
        r = hw.pause(); s.assertEqual((r['paused'], r['changed']), (True, True)); s.assertEqual(s.sim.speed, 0.0)
        v = hw.state(detail=False); s.assertTrue(v['paused'])
        s.assertEqual(hw.resume()['changed'], True); s.in_game('b30')
        s.sim.drain = 1e4                                                                   # longer than the verify window
        s.assertRaisesRegex(hw.HwError, 'did not follow in 6 s.*1 written back', hw.pause); s.assertEqual(s.sim.speed, 1.0)

    def test_run_tool_under_the_lease(s):
        s.start('game', 'b30'); hw.DEADLINE = time.time() + 60
        r = hw.run_tool(['tests/hw_run_fixture.py', '0x3B5000'])
        s.assertEqual(r['exit'], 0); s.assertIn('read 0x1234', r['output']); s.assertIn('restored', r['output'])
        L = readlog(s.ag); run = [e for e in L if e['kind'] == 'run']; s.assertEqual([e['cmd'] for e in run], ['start', 'end'])
        sends = [e for e in L if e['kind'] == 'send' and e['ts'] >= run[0]['ts']]
        s.assertTrue(sends and all(e['owner'] == 'A' for e in sends)); s.assertIn('poke', [e['cmd'] for e in sends])
        s.assertRaisesRegex(hw.HwError, 'exit 3', hw.run_tool, ['tests/hw_run_fixture.py', '0x3B5000', '0', '3'])
        s.assertRaisesRegex(hw.NotSent, 'split it into chunks', hw.run_tool, ['tests/hw_run_fixture.py', '0x3B5000'], 200)
        s.assertRaisesRegex(hw.HwError, 'not a .py under', hw.run_tool, ['/etc/passwd'])
        s.stopped_run('1000')                                                               # SIGINT while it sleeps
        tok = hw.TOKEN; hw.release(); hw.acquire('B', 'other'); hw.OWNER, hw.TOKEN = 'A', tok; hw.DEADLINE = time.time() + 60
        s.assertRaisesRegex(hw.HwError, 'lease not held by A', hw.run_tool, ['tests/hw_run_fixture.py', '0x3B5000'])
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'tests', 'hw_run_fixture.py'), '0x3B5000'], capture_output=True, text=True,
                           cwd=ROOT, env={k: v for k, v in os.environ.items() if k not in ('HW_RUN', 'HW_DIRECT')})
        s.assertNotEqual(r.returncode, 0); s.assertIn('hw.py run --', r.stderr)                 # no lease path: refused

    def stopped_run(s, mode):
        """production ratios: the tool gets two commands' worth, then SIGINT; its finally restore must land"""
        STARVED = ('left in this call', 'outcome unknown', 'agent is busy')         # what a host stall (the VM freezes ~4.7 s; a gate runs 12 shards at once) leaves in the tool's output
        for attempt in range(3):
            hw.DEADLINE = time.time() + hw.run_stop_s() + 2 * hw.cmd_s() + 3
            try: hw.run_tool(['tests/hw_run_fixture.py', '0x3B5000', mode]); s.fail('the tool was not stopped at the call budget')
            except hw.HwError as e: msg, out = str(e), (e.result['output'] if getattr(e, 'result', None) else str(e))      # (a tool that died before the SIGINT has no result: its message)
            if 'stopped at the call budget' not in msg and not any(m in msg + out for m in STARVED): s.fail('not stopped at the call budget: ' + msg[-1500:])
            ok = 'restored' in out and s.sim.mem[0x3B5000] == 0
            # #278-5: the real race (a SIGINT between the send line and the inbox file) is fixed in hw._agent1 and has its own test; what is left is the wall clock: the budget
            # is real seconds, so a stall of the host makes the restore poke "may take 6 s, 5 s left". That is not a fault of the code under test, so the case runs again, twice
            # at most (a restore that really breaks fails all three, as before)
            if not ok and attempt < 2 and any(m in msg + out for m in STARVED):
                t_end = time.time() + 15
                while hw.inflight() and time.time() < t_end: time.sleep(0.05)
                print('stopped_run: attempt %d looked like a host stall, running it again: %s' % (attempt + 1, [m for m in STARVED if m in msg + out]), file=sys.stderr, flush=True)
                s.sim.mem[0x3B5000] = 0; continue
            break
        s.assertIn('restored', out)                                                         # (the whole output, not the tail)
        s.assertEqual(s.sim.mem[0x3B5000], 0, out[-2000:])
        while hw.inflight(): time.sleep(0.05)

    def test_own_queue_wait_only_for_own(s):
        """M12: under `run`, only this session's own in-flight command is waited for; another owner's command or an
        earlier session of the same owner (other token) in the queue -> refused at once"""
        s.start('game', 'b30'); hw.DEADLINE = time.time() + 60; s.mock.stop = True; s.mock.close()   # nothing answers
        os.environ['HW_RUN'] = 'test'
        try:
            for owner, tok in (('B', 'tokB'), ('A', 'an-older-token')):
                saved = hw.OWNER, hw.TOKEN; hw.OWNER, hw.TOKEN = owner, tok
                hw.log('send', 'peek', {}, '', id='x_peek_%s_%s' % (owner, tok), wait=10)       # their command, unanswered
                with open(os.path.join(s.ag, 'inbox', 'x_peek_%s_%s.json' % (owner, tok)), 'w') as f: json.dump({'cmd': 'peek'}, f)
                hw.OWNER, hw.TOKEN = saved; t0 = time.time()
                s.assertRaisesRegex(hw.NotSent, 'busy .*x_peek_%s' % owner, hw.agent, 'poke', 10, addr='0x3b5000', hex='00')
                s.assertLess(time.time() - t0, hw.MAILBOX_S)                                     # at once, not after a wait (6 s: above the 4.7 s host stall)
                # #73: "at once, not after a wait" is the decision (NotSent: nothing written, so no wait for a reply that never comes), not an elapsed time
                os.rename(os.path.join(s.ag, 'inbox', 'x_peek_%s_%s.json' % (owner, tok)), os.path.join(s.ag, 'x_%s.json' % tok))
                with open(os.path.join(s.ag, 'done', 'x_peek_%s_%s.result.json' % (owner, tok)), 'w') as f: json.dump({'ok': True}, f)
            s.assertEqual(hw.inflight('A', hw.TOKEN), [])
        finally: del os.environ['HW_RUN']; s.mock = None

    def test_wait_window_survives_a_host_stall(s):
        """#107: a TS-scaled wait window is extended by a host stall (a gap of more than STALL_S between two polls) and by nothing else; at TS 1 it is plain"""
        saved = hw.TS
        try:
            hw.TS = 0.02; w = hw._Win(time.time() + 0.5); w.t -= 5.0; s.assertTrue(w.open()); s.assertGreater(w.end, time.time() + 4)   # 5 s stall: still open
            w = hw._Win(time.time() - 0.1); s.assertFalse(w.open())                                                             # a window that really ran out
            hw.DEADLINE = time.time() + 1; w = hw._Win(time.time() + 0.5); w.t -= 5.0; w.open(); s.assertLessEqual(w.end, hw.DEADLINE)   # never past the call's deadline
            hw.DEADLINE = None; hw.TS = 1.0; w = hw._Win(time.time() + 0.5); w.t -= 5.0; w.open(); s.assertLess(w.end, time.time() + 1)  # production: unchanged
        finally: hw.TS = saved; hw.DEADLINE = None

    def test_run_restore_mid_command(s):
        """B1 (r2 review): SIGINT lands while a peek of the tool is in flight; the restore poke waits for it"""
        s.start('game', 'b30')
        for i in range(3): s.stopped_run('loop')

    def test_interrupt_between_the_send_line_and_the_inbox_file_leaves_no_phantom_command(s):
        """#278-5: the flake of test_run_restore_mid_command (1 run in 3): the SIGINT landed after the 'send' log line and before the inbox file was written; the line
        had no result and no file ever came, so queue() showed a command nobody would answer and the tool's restore poke was refused ('busy' / 'may take ... left').
        The interrupt is injected at the write (the one fault); everything else is the real agent(), log, inflight() and queue()"""
        s.start('game', 'b30')
        with mock.patch.object(hw, '_write_inbox', side_effect=KeyboardInterrupt):
            with s.assertRaises(KeyboardInterrupt): hw.agent('peek', 10, addr='0x3b5000', len='4')
        s.assertEqual(hw.inflight(), []); s.assertEqual(hw.queue(), [])
        s.assertTrue([e for e in readlog(s.ag) if e['kind'] == 'result' and 'not written: KeyboardInterrupt' in str(e.get('result'))])
        hw.agent('poke', 10, addr='0x3b5000', hex='00000000')                                 # the restore goes through at once
        s.assertEqual(s.sim.mem[0x3B5000], 0)

    def test_cli_parse_new(s):
        base = ['--owner', 'A', '--token', hw.TOKEN, '--agent-dir', s.ag]
        for bad, why in ((['run'], 'only with run'), (['peek', '0x10', '--', 'x.py'], 'only with run'), (['--sample', '3', 'look', '1', '1', '1'], '--sample does not apply'),
                         (['--expect', '9', 'state'], '--expect does not apply'), (['get'], 'missing name'), (['put', 'x'], 'missing name')):
            rc, out = cli(*(base + bad), HW_TIME_SCALE=str(TS)); s.assertEqual((rc, out['sent']), (1, False), bad); s.assertIn(why, out['error'])


    # ---- task 014: scenes (D:\\scene_<name>.bin fixtures <-> the single core slot, through the console op) ----
    def _fixture(s, name='b30_battle', pos=(-59.413, 25.645, 1.847), map_='b30'):
        d = os.path.join(s.root, 'mod', 'telemetry', 'scenes'); os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name + '.bin'), 'wb') as f:
            f.write(hw.sim_core_bytes(map_, dict(pos=list(pos), vel=[0.0] * 3, yaw=4.823, pitch=0.0, health=1.0, shield=1.0)))
        return os.path.join(d, name + '.bin')

    def _slot_state(s): return hw.core_slot()

    def test_scene_put_load_save_get_roundtrip(s):
        s.start('game', 'b30'); fx = s._fixture(); P = (-59.413, 25.645, 1.847)
        r = hw.scene_put('b30_battle'); s.assertEqual((r['name'], r['bytes'], r['scene']), ('D:\\scene_b30_battle.bin', hw.CORE_SIZE, 'b30_battle'))
        s.assertEqual(len(s.sim.files['scene_b30_battle.bin']), hw.CORE_SIZE); s.assertEqual(s.cmds('upload')[0]['name'], 'scene_b30_battle.bin')
        s.assertRaisesRegex(hw.HwError, 'exists on the console', hw.scene_put, 'b30_battle')
        hw.move(0, 32767, 60); p0 = hw.player()['pos']; s.assertGreater(abs(p0[1] - P[1]), 1.0)
        L = hw.scene_load('b30_battle', expect=','.join(map(str, P)))
        s.assertTrue(L['loaded'] and L['verified']); s.assertEqual((L['scene'], L['copy']['via'], L['copy']['bytes']), ('b30_battle', 0, hw.CORE_SIZE))
        for a, b in zip(L['after']['pos'], P): s.assertAlmostEqual(a, b, 3)
        s.assertEqual(s.sim.files['core\\core.bin'], s.sim.files['scene_b30_battle.bin'])
        sl = hw.core_slot(); s.assertEqual((sl['scene'], sl['map']), ('b30_battle', 'b30')); s.assertAlmostEqual(sl['pos'][1], P[1], 3)
        c = s.cmds(); s.assertEqual([x['cmd'] for x in c if x['cmd'] == 'scene_copy'], ['scene_copy'])      # one copy, never retried
        s.assertEqual((s.cmds('scene_copy')[0]['op'], s.cmds('scene_copy')[0]['name']), ('load', 'b30_battle'))
        hw.core_load(); s.assertAlmostEqual(hw.player()['pos'][1], P[1], 3)                          # the slot now holds the scene
        hw.move(-32767, 0, 40)
        w = hw.scene_save('before'); s.assertEqual((w['scene'], w['size'], w['replaced'], w['copy']['via']), ('before', hw.CORE_SIZE, False, 0))
        s.assertEqual(s.sim.files['scene_before.bin'], s.sim.files['core\\core.bin']); s.assertEqual(hw._scenes()['before']['map'], 'b30')
        s.assertEqual((s.cmds('scene_copy')[-1]['op'], len(s.cmds('scene_copy'))), ('save', 2))
        s.assertRaisesRegex(hw.HwError, 'overwrite=true to replace', hw.scene_save, 'before')
        w2 = hw.scene_save('before', overwrite=True); s.assertTrue(w2['replaced'])
        g = hw.scene_get('before'); s.assertEqual((g['bytes'], g['valid']), (hw.CORE_SIZE, True))
        s.assertEqual(g['local'], os.path.join(s.root, 'mod', 'telemetry', 'scenes', 'before.bin'))
        with open(g['meta']) as f: s.assertEqual(json.load(f)['record']['map'], 'b30')
        with open(g['local'], 'rb') as f: s.assertEqual(f.read(), s.sim.files['scene_before.bin'])
        s.assertRaisesRegex(hw.HwError, 'exists: overwrite=true', hw.scene_get, 'before')
        hw.scene_put('before', overwrite=True); s.assertNotIn('before', hw._scenes())                  # the content was replaced: the record is dropped
        hw.move(0, 32767, 60)
        L2 = hw.scene_load('before'); s.assertFalse(L2['verified']); s.assertIsNone(hw.core_slot()['map'])   # no record, no expect: position not verified
        sc = hw.scene_ls(); s.assertEqual(sorted(x['name'] for x in sc['scenes']), ['b30_battle', 'before']); s.assertTrue(all(x['valid'] for x in sc['scenes']))
        s.assertEqual((sc['leftover_temp'], sc['maybe_truncated']), ([], False))

    def test_scene_load_default_expect_and_map_guard(s):
        s.start('game', 'b30'); P0 = hw.player()['pos']; hw.scene_save('spot'); hw.move(0, 32767, 60)
        L = hw.scene_load('spot'); s.assertTrue(L['verified']); s.assertTrue(any('recorded' in n for n in L['notes']))
        for a, b in zip(L['after']['pos'], P0): s.assertAlmostEqual(a, b, 3)
        n = len(s.cmds('scene_copy')); hw._scenes_set('spot', dict(hw._scenes()['spot'], map='a10'))
        s.assertRaisesRegex(hw.HwError, 'saved in a10 but the game is in b30.*to_game a10', hw.scene_load, 'spot'); s.assertEqual(len(s.cmds('scene_copy')), n)

    def test_scene_refusals_send_nothing(s):
        s.start('game', 'b30'); fx = s._fixture(); n = len(s.sim.log)
        for bad in ('', 'a b', 'a.bin', 'x' * 33, '..\\x', 'a/b'):
            s.assertRaisesRegex(hw.HwError, 'scene name', hw.scene_load, bad); s.assertRaisesRegex(hw.HwError, 'scene name', hw.scene_put, bad)
            s.assertRaisesRegex(hw.HwError, 'scene name', hw.scene_save, bad)
        s.assertRaisesRegex(hw.HwError, 'no file', hw.scene_put, 'nosuch')
        with open(os.path.join(s.root, 'short.bin'), 'wb') as f: f.write(bytes(1000))
        s.assertRaisesRegex(hw.HwError, 'exactly 3428352', hw.scene_put, 'short', 'short.bin')
        s.assertRaisesRegex(hw.HwError, 'relative to', hw.scene_put, 'x', '../x.bin')
        s.assertRaisesRegex(hw.HwError, 'not on the console', hw.scene_load, 'b30_battle')
        s.sim.files['scene_small.bin'] = bytes(1000); s.assertRaisesRegex(hw.HwError, 'is 1000 B, not 0x345000', hw.scene_load, 'small')
        s.sim.files['scene_exists.bin'] = bytes(hw.CORE_SIZE); s.sim.mem[hw.CORE_LOAD] = 1; s.sim.core_stuck = True
        s.assertRaisesRegex(hw.HwError, 'core request byte is pending', hw.scene_load, 'exists')
        s.assertRaisesRegex(hw.HwError, 'core request byte is pending', hw.scene_save, 'fresh', True)
        s.sim.mem[hw.CORE_LOAD] = 0; s.sim.core_stuck = False
        s.assertRaisesRegex(hw.HwError, 'overwrite=true', hw.scene_save, 'exists')
        s.assertEqual([c['cmd'] for c in s.sim.log[n:] if c['cmd'] in ('scene_copy', 'upload', 'poke')], [])      # nothing was written
        s.sim.screen, s.sim.map = 'menu', 'ui'; s.mock.settle(5 * TS)
        for f in (hw.scene_load, hw.scene_save): s.assertRaisesRegex(hw.HwError, 'not in game', f, 'exists')

    def test_scene_console_refusal_changes_nothing_but_says_so(s):
        s.start('game', 'b30'); s._fixture(); hw.scene_put('b30_battle'); hw.core_save(); slot = hw.core_slot(); core = s.sim.files['core\\core.bin']
        s.sim.scene_status = 4
        with s.assertRaisesRegex(hw.HwError, 'refused by the console: source is not exactly 0x345000 B: nothing was changed'): hw.scene_load('b30_battle')
        s.assertEqual((hw.core_slot(), s.sim.files['core\\core.bin']), (slot, core))                  # no core-load poke either
        s.assertEqual(len(s.cmds('scene_copy')), 1)
        with s.assertRaisesRegex(hw.HwError, 'core-save ok .*but the copy to D:\\\\scene_new.bin failed'): hw.scene_save('new')
        s.assertNotIn('new', hw._scenes()); s.assertNotIn('scene_new.bin', s.sim.files)
        s.sim.scene_status = 0; s.sim.scene_lie = True                                                  # the console says ok, the listing disagrees
        with s.assertRaisesRegex(hw.HwError, 'reported the copy done, but D:\\\\scene_liar.bin is missing in the listing'): hw.scene_save('liar')
        s.assertNotIn('liar', hw._scenes()); s.sim.scene_lie = False
        s.sim.scene_status = 7; s.sim.scene_via = 1
        with s.assertRaisesRegex(hw.HwError, 'old destination was deleted and the temp file kept .*core.tmp'): hw.scene_load('b30_battle')
        s.assertEqual(hw.core_slot()['state'], 'unknown')

    def test_scene_no_reply_is_outcome_unknown(s):
        s.start('game', 'b30'); s._fixture(); hw.scene_put('b30_battle'); core = s.sim.files['core\\core.bin'] if 'core\\core.bin' in s.sim.files else None
        for mode in ('applied', 'lost'):
            s.sim.scene_noreply = mode; n = len(s.cmds('scene_copy'))
            with s.assertRaisesRegex(hw.Unknown, 'did not answer.*outcome unknown.*atomic'): hw.scene_load('b30_battle')
            s.assertEqual(len(s.cmds('scene_copy')), n + 1); s.assertEqual(hw.core_slot()['state'], 'unknown')       # never retried
            s.assertEqual(s.sim.mem.get(hw.CORE_LOAD, 0), 0)                                                       # and no core-load after an unknown copy
        s.sim.scene_noreply = 'applied'
        with s.assertRaisesRegex(hw.Unknown, 'did not answer'): hw.scene_save('lostreply')
        s.assertIn('scene_lostreply.bin', s.sim.files)                                                             # (it did land)
        rc, out = cli('--owner', 'A', '--token', hw.TOKEN, '--agent-dir', s.ag, 'scene-load', 'b30_battle', HW_TIME_SCALE=str(TS))
        s.assertEqual((rc, out.get('sent'), out.get('outcome')), (1, True, 'unknown'), out)

    def test_scene_save_split_fits_budget(s):
        s.start('game', 'b30'); s._fixture()
        fit = hw.cmd_s(hw.COPY_WAIT) + 3 * hw.cmd_s() + 2
        hw.DEADLINE = time.time() + fit; n = len(s.cmds('scene_copy'))
        with s.assertRaisesRegex(hw.NotSent, 'split it: `core-save`, then `scene-save two from_slot=true`'): hw.scene_save('two')
        s.assertEqual(len(s.cmds('scene_copy')), n)
        hw.DEADLINE = None; hw.core_save(); hw.DEADLINE = time.time() + fit + 20
        w = hw.scene_save('two', from_slot=True)
        s.assertEqual((w['scene'], w['size'], w['record']['map']), ('two', hw.CORE_SIZE, 'b30'))
        hw.DEADLINE = time.time() + 1; s.assertRaises(hw.NotSent, hw.scene_save, 'three', False, True); hw.DEADLINE = None

    def test_scene_budget_and_post_copy_failures(s):
        s.start('game', 'b30'); s._fixture(); hw.scene_put('b30_battle'); n = len(s.cmds('scene_copy'))
        hw.DEADLINE = time.time() + 0.01; s.assertRaises(hw.NotSent, hw._ls, '', True)               # a budget stop is not "no such folder" (missing_ok)
        hw.DEADLINE = time.time() + 2 * MAILBOX_S + 1
        s.assertRaisesRegex(hw.NotSent, 'including its write-back|not sent', hw.scene_load, 'b30_battle'); s.assertEqual(len(s.cmds('scene_copy')), n)
        s.assertRaisesRegex(hw.NotSent, 'including its write-back|not sent', hw.scene_save, 'b', True); s.assertEqual(len(s.cmds('scene_copy')), n)
        real_cs = hw.core_save                                                       # the checks before the first write all pass, the reserve for
        def no_write(*a, **k): raise AssertionError('core_save ran: scene-save did not reserve the budget for the copy after it')   # the whole sequence does not
        hw.core_save = no_write; hw.DEADLINE = time.time() + 3 + 10 * MAILBOX_S
        try: s.assertRaisesRegex(hw.NotSent, 'scene-save .* needs .*including its write-back', hw.scene_save, 'b', True)
        finally: hw.core_save = real_cs
        hw.DEADLINE = time.time() + 1 + 5 * MAILBOX_S; s.assertRaisesRegex(hw.NotSent, 'scene-load .* needs .*including its write-back', hw.scene_load, 'b30_battle')
        s.assertEqual(len(s.cmds('scene_copy')), n)
        hw.DEADLINE = None; real = hw.core_load
        def stop(*a, **k): raise hw.NotSent('not sent: out of budget')
        hw.core_load = stop
        try: s.assertRaisesRegex(hw.Unknown, 'scene b30_battle copied into the core slot.*a write was already sent', hw.scene_load, 'b30_battle')
        finally: hw.core_load = real
        def bad(*a, **k): raise hw.HwError('byte 0x2E36B6 not consumed in 10 s')
        hw.core_load = bad
        try: s.assertRaisesRegex(hw.HwError, 'scene b30_battle IS in the core slot \\(copy ok\\), but core-load failed: byte', hw.scene_load, 'b30_battle')
        finally: hw.core_load = real
        s.assertEqual(len(s.cmds('scene_copy')), n + 2)

    def test_burst_g0_source_and_press_nowait(s):
        """task 027: burst src hook+g0 / both+g0 (bit 4 = the camera + occ_zb dump): one poke with src 5 / 7, the ring cap counts the G0 blocks (0x13000 each),
        the files gNN.raw are fetched with the rest; press(wait=False) returns at the mailbox write"""
        s.start('game', 'b30')
        a = hw.burst_arm(2, '64x32', 1, 'hook+g0')
        s.assertEqual((a['state_name'], a['bytes']), ('armed', 2 * 0x2000 + 2 * 0x13000))
        pk = [c for c in s.cmds('poke') if int(c['addr'], 16) == s.sim.BCFG]
        s.assertEqual(struct.unpack('<8I', bytes.fromhex(pk[-1]['hex'])), (2, 0xFFFFFFFF, 0xFFFFFFFF, 64, 32, 1, 5, 1))
        t = hw.burst_trigger(); s.assertEqual(t['state_name'], 'done')
        f = hw.burst_fetch(); s.assertTrue(f['complete']); s.assertEqual(sorted(x.split('\\')[-1] for x in f['fetched']), ['burst.json', 'g00.raw', 'g01.raw', 'h00.raw', 'h01.raw'])
        with open(os.path.join(s.root, 'mod', 'telemetry', 'burst', '0000', 'burst.json')) as fh: s.assertEqual([x.get('g0') for x in json.load(fh)['frames']], ['g00.raw', 'g01.raw'])
        s.assertEqual(hw.burst_check(3, '1280x720', 1, 'final+g0')[6], 6)
        a = hw.burst_arm(2, '64x32', 1, 'both+g0'); s.assertEqual(a['bytes'], 2 * 2 * 0x2000 + 2 * 0x13000)
        hw.burst_cancel()
        a = hw.burst_arm(2, '64x32', 1, 'g0'); s.assertEqual(a['state_name'], 'armed'); hw.burst_cancel()        # (alias of hook+g0)
        hw.burst_arm(13, '640x360', 1, 'hook'); hw.burst_cancel()                                    # 13 x 0xE1000 = 11.8 MB fits ...
        s.assertRaisesRegex(hw.HwError, '13 G0 blocks.*12 MB cap', hw.burst_arm, 13, '640x360', 1, 'hook+g0')   # ... the G0 blocks do not
        n = len(s.cmds()); s.assertRaisesRegex(hw.HwError, 'src=', hw.burst_arm, 2, '64x32', 1, 'g1'); s.assertEqual(len(s.cmds()), n)
        waits = []; real = hw._hold_wait
        hw._hold_wait = lambda secs: waits.append(secs); s.addCleanup(lambda: setattr(hw, '_hold_wait', real))
        hw.vpad('0'); hw.press('', 30, 6, lx=100, wait=False); s.assertEqual(waits, [])
        hw.press('', 30, 6, lx=100); s.assertEqual(len(waits), 1)

    def test_seam_pokes_status_fetch(s):
        """task 031: seam on / off = one byte poke of g_seam_on; set / cmd / phase = one u32 poke each at the seam_* symbols (floats as bits,
        cmd ORs into the pending bits); status decodes counters / build / spans / CPU / vchk / the 0x183FB5 bytes; SM_ST / SM_BST = the enums of
        src/seam.c in order; fetch writes probe / sweep JSON the offline verdicts (tools/aa_eval/seam_eval.py) read"""
        s.start('game', 'b30')
        base = 0x3F6000
        saved = dict(hw.SYMS); s.addCleanup(lambda: (hw.SYMS.clear(), hw.SYMS.update(saved)))
        for i, n in enumerate(hw.SM_POKES): hw.SYMS['seam_' + n] = base + 4 * (len(hw.SM_POKES) - 1 - i)     # (scattered, as the linker may)
        for n, o in (('rst', 0x600), ('kst', 0x680), ('st', 0x100), ('bst', 0x200), ('sp', 0x400), ('cpu', 0x460), ('fv', 0x490), ('res', 0x4F0)): hw.SYMS['seam_' + n] = base + o
        hw.SYMS['g_seam_on'] = base + 0x4F4; hw.SYMS['g_seam_force'] = base + 0x4F5
        RES = 0x80700000
        s.sim.w(base + 0x4F0, struct.pack('<I', RES))
        u32 = lambda a: struct.unpack('<I', bytes(s.sim.mem.get(a + i, 0) for i in range(4)))[0]
        src = open(os.path.join(os.path.dirname(hw.__file__), '..', 'src', 'seam.c')).read()
        cen = lambda pre, first: re.findall(pre + r'_(\w+)', re.search(r'enum \{ ' + pre + '_' + first + r'(.*?)' + pre + '_NST', src, re.S).group(0).replace(pre + '_NST', ''))
        CST = {'SKWIN': 'sk_window', 'LSUM': 'lines_sum', 'LMAX': 'lines_max', 'CANDOV': 'cand_over', 'BADIDX': 'bad_idx', 'PRN': 'probe_n',
               'PRCAND': 'probe_cand', 'VSOK': 'vs_ok', 'VSRESET': 'vs_reset', 'VSBAD': 'vs_bad', 'D3DVSBAD': 'd3dvs_bad', 'LW': 'linewidth', 'EAA': 'edgeaa'}
        cst = [CST.get(n, ('sk_' + n[2:].lower()) if n.startswith('SK') else n.lower()) for n in cen('SM', 'RUNS')]
        CBS = {'BADV': 'bad_v', 'FTO': 'fence_to', 'FARMFAIL': 'fence_arm_fail', 'H': 'H'}
        cbs = [CBS.get(n, n.lower()) for n in cen('SB', 'VERTS')]
        s.assertEqual(list(hw.SM_ST), cst); s.assertEqual(list(hw.SM_BST), cbs)
        ms = open(os.path.join(os.path.dirname(hw.__file__), '..', 'src', 'seam_model.c')).read()
        rst_enum = re.search(r'enum \{ SR_REC(.*?)SR_NST', ms, re.S).group(0).replace('SR_NST', '')
        # Task 114c appends four counters only in TELEM. SM_RST describes the
        # common prefix; parsing unpreprocessed C must distinguish the layouts.
        rst_common = re.sub(r'#ifdef TELEM\b.*?#endif', '', rst_enum, flags=re.S)
        s.assertEqual(list(hw.SM_RST), [n.lower() for n in re.findall(r'SR_(\w+)', rst_common)])
        s.assertEqual(list(hw.SM_RST) + ['chit', 'cmiss', 'cshr', 'cbad'],
                      [n.lower() for n in re.findall(r'SR_(\w+)', rst_enum)])
        s.assertEqual(list(hw.SM_KST), [n.lower() for n in re.findall(r'SK_(\w+)', re.search(r'enum \{ SK_REC(.*?)SK_NST', ms, re.S).group(0).replace('SK_NST', ''))])   # task 059
        for mask, value in [('bsp', 1), ('rigid', 2), ('bsp+rigid', 3), ('none', 0), ('skin', 4), ('fp', 8), ('all', 15), ('models', 14)]:
            s.assertEqual(hw.seam('set', 'src', mask), {'src': value})
        s.assertRaises(hw.HwError, hw.seam_set, 'src', '16')
        rst = list(range(len(hw.SM_RST))); rst[8] = 240; rst[10] = 4
        s.sim.w(hw.SYMS['seam_rst'], struct.pack('<%dI' % len(rst), *rst))
        s.assertEqual(hw.seam('on'), {'on': 1}); s.assertEqual((s.sim.mem.get(base + 0x4F4), s.sim.mem.get(base + 0x4F5)), (1, 1))   # task 041: + the override
        s.assertEqual(hw.seam('off'), {'on': 0}); s.assertEqual((s.sim.mem.get(base + 0x4F4), s.sim.mem.get(base + 0x4F5)), (0, 2))
        hw.seam('cmd', 'rebuild'); hw.seam('cmd', 'probe'); s.assertEqual(u32(hw.SYMS['seam_cmd']), 3)     # ORed: both pending
        hw.seam('cmd', 'reload'); s.assertEqual(u32(hw.SYMS['seam_cmd']), 35)
        hw.seam('phase', x='-0.125', y='0.25')
        s.assertEqual((u32(hw.SYMS['seam_px']), u32(hw.SYMS['seam_py'])), (struct.unpack('<I', struct.pack('<f', -0.125))[0], struct.unpack('<I', struct.pack('<f', 0.25))[0]))
        hw.seam('set', 'dbg', '1'); s.assertEqual(u32(hw.SYMS['seam_dbg']), 1)
        hw.seam('set', 'bud', '4096'); s.assertEqual(u32(hw.SYMS['seam_bud']), 4096)
        hw.seam('set', 'pre', '0'); s.assertEqual(u32(hw.SYMS['seam_pre']), 0); hw.seam('set', 'arkb', '2048'); s.assertEqual(u32(hw.SYMS['seam_arkb']), 2048)   # task 042 P1
        hw.seam('set', 'sigma', '0.05'); s.assertAlmostEqual(struct.unpack('<f', struct.pack('<I', u32(hw.SYMS['seam_sigma'])))[0], 0.05, 6)
        for bad in (lambda: hw.seam('sel', 'bsp'), lambda: hw.seam('cmd', 'boom'), lambda: hw.seam('set', 'cmd', '1'), lambda: hw.seam('set', 'px', '1'),
                    lambda: hw.seam('phase', x='1'), lambda: hw.seam('set', 'cap', 'abc'), lambda: hw.seam('fetch', 's3')):
            s.assertRaises(hw.HwError, bad)
        st = list(range(len(hw.SM_ST))); st[hw.SM_ST.index('probe')] = 2; st[hw.SM_ST.index('probe_n')] = 2; st[hw.SM_ST.index('runs')] = 10
        st[hw.SM_ST.index('sweep')] = 2; st[hw.SM_ST.index('linewidth')] = struct.unpack('<I', struct.pack('<f', 1.0))[0]; st[hw.SM_ST.index('lines_sum')] = 15000
        s.sim.w(base + 0x100, struct.pack('<%dI' % len(st), *st))
        bs = list(range(len(hw.SM_BST))); bs[hw.SM_BST.index('H')] = 0xFFFFFFFF; bs[hw.SM_BST.index('vote')] = 0xFFFFFFF0
        s.sim.w(base + 0x200, struct.pack('<%dI' % len(bs), *bs))
        s.sim.w(hw.SYMS['seam_sp'], struct.pack('<20I', 10, 3000, 250, 400, 0, 0, 0, 0, 0, 0, 0, 0, 10, 500, 40, 60, 10, 9000, 800, 1000))
        s.sim.w(hw.SYMS['seam_cpu'], struct.pack('<9I', 10, 2000, 900, 600, 350, 10, 120, 80, 40))
        s.sim.w(hw.SYMS['seam_fv'], struct.pack('<20f', *([1e-6, 2e-6, 1.0001, -0.0625] + [float(i) for i in range(16)])))
        r = hw.seam('status')
        s.assertEqual((r['st']['probe_n'], r['probe_state'], r['build']['H'], r['build']['vote'], r['linewidth'], r['lines_mean'], r['on']), (2, 'done', -1, -16, 1.0, 1500.0, 0))
        s.assertEqual(sorted(r['spans']), ['chain', 'lines', 'state'])
        s.assertEqual(r['spans']['chain'], {'n': 10, 'sum': 9000, 'min': 800, 'max': 1000, 'mean': 900.0})
        s.assertEqual(r['cpu_us'], {'frames': 10, 'hook_mean': 200.0, 'gather_mean': 90.0, 'select_mean': 60.0, 'hook_max': 350, 'n': 10, 'gather_max': 120, 'select_max': 80, 'rest_max': 40})
        s.assertEqual((r['px'], r['py'], r['rows'][1][0], r['sigma']), (-0.125, 0.25, 4.0, 0.05))
        sc = open(os.path.join(os.path.dirname(hw.__file__), '..', 'src', 'seam_ctr.c')).read()   # task 068: SM_CST = seam_ctr.c's SC_* enum in order
        en = re.search(r'enum \{ SC_ISS(.*?)SC_NST', sc, re.S).group(0)
        s.assertEqual(list(hw.SM_CST[:hw.SM_CST.index('h0')]), [n.lower() for n in re.findall(r'SC_(\w+)', en.split('SC_H0')[0])]); s.assertIn('SC_IHIT = SC_H0 + 8, SC_IEVC, SC_ITHR, SC_NST', sc)
        self_c = hw.seam_contrast_decode(list(range(1, len(hw.SM_CST) + 1)), 0x301)
        s.assertEqual((self_c['weighting'], self_c['service'], self_c['pmax'], self_c['issued'], self_c['gpu_us'], self_c['histogram'][0]),
                      ('off', 'on', 3, 1, {'n': 9, 'mean': round(10 / 9, 1), 'max': 11}, hw.SM_CST.index('h0') + 1))
        s.assertEqual(self_c['cpu_read_us'], {'mean_per_read': round(6 / 2, 1), 'max_copy_frame': 7, 'max_build_frame': 23})
        s.assertEqual(self_c['cpu_query_us'], {'n': 12, 'mean': round(13 / 16 / 12, 2), 'sum': 0})
        s.assertEqual(hw.seam_contrast_decode([0] * len(hw.SM_CST))['weighting'], 'on')
        s.assertEqual(hw.seam_contrast_decode([0] * len(hw.SM_CST))['mode'], 'hier')
        s.assertEqual([hw.seam_contrast_mode(c) for c in (5 << 24, 0, 2 << 24, 4 << 24, 1, 3 << 24, 7 << 24, 8)],
                      ['hier', 'cheap', 'medium', 'quality4', 'OFF', 'cheap', 'cheap', 'quality'])
        cv = [0] * len(hw.SM_CST); cv[hw.SM_CST.index('rd')] = 1
        s.assertEqual(hw.seam_contrast_decode(cv)['grid'], '40x21 (HIER coarse)')

        sm_ = open(os.path.join(os.path.dirname(hw.__file__), '..', 'src', 'seam_model.c')).read()   # task 078: SM_SBS = seam_model.c's SBS_* enum in order
        en_ = re.search(r'enum \{ SBS_LV(.*?)SBS_N \}', sm_, re.S).group(0)
        s.assertEqual(list(hw.SM_SBS), [n.lower() for n in re.findall(r'SBS_(\w+)', en_)[:-1]])
        for n in ('sbud', 'sbp', 'sbw', 'sbd', 'sbe', 'sbn', 'sbb', 'sbi', 'sbh', 'sbr', 'sbt', 'sbq', 'sbu', 'sbm'): s.assertIn(n, hw.SM_POKES)   # task 078 r1
        for n in ('sbk', 'sbgs', 'sbgu', 'sbgr', 'sbgl', 'sbgo', 'sbgx'): s.assertIn(n, hw.SM_SBPOKES)   # task 078c
        sc_ = open(os.path.join(os.path.dirname(hw.__file__), '..', 'src', 'seam.c')).read(); gc_ = open(os.path.join(os.path.dirname(hw.__file__), '..', 'src', 'gov.c')).read()
        dl_ = re.search(r'u32 (seam_sbp,[^;]*);', sc_).group(1) + ',' + re.search(r'u32 (seam_sbk,[^;]*);', sc_).group(1) + ',' + re.search(r'u32 (seam_sbgl,[^;]*);', gc_).group(1)
        s.assertEqual(['seam_' + n for n in hw.SM_SBPOKES], [x.strip() for x in dl_.split(',')])   # (the pokes, declared in seam.c (telem) / gov.c (every flavour) in this order)
        v_ = [0] * len(hw.SM_SBS); B_ = hw.SM_SBS.index
        v_[B_('lv')] = 26; v_[B_('frames')] = 300; v_[B_('obj')] = 3000; v_[B_('och')] = 20; v_[B_('oshedsum')] = 600; v_[B_('bintsum')] = 1500; v_[B_('cyo')] = 733 * 300 * 4
        v_[B_('cyf')] = 733 * 300; v_[B_('tgt')] = 33333; v_[B_('why')] = 1 | 8 | 16; v_[B_('whyup')] = 1; v_[B_('floor')] = 7; v_[B_('elig')] = 12; v_[B_('kmin')] = 1000 + 18
        b_ = hw.seam_budget_decode(v_, 733)
        s.assertEqual((b_['level'], b_['target_us'], b_['shed_per_frame']['object'], b_['shed_per_frame']['bsp_interior'], b_['objects']['changes_per_object_s'],
                       b_['logic_cost_us']['sb_obj_per_frame'], b_['logic_cost_us']['sb_frame_per_frame'], b_['why_now'], b_['why_last_raise'], b_['floor_hits'],
                       b_['eligible_last_frame']['objects'], b_['next_drop_last_frame']),
                      (26, 33333, 2.0, 5.0, 0.2, 4.0, 1.0, ['below_target', 'bsp_stage', 'gpu_bound'], ['below_target'], 7, 12, 18))
        v_[B_('kmin')] = 0xFFFFFFFF; s.assertIsNone(hw.seam_budget_decode(v_, 733)['next_drop_last_frame'])
        v_[B_('evsum')] = 900; v_[B_('rbsum')] = 1500; v_[B_('rba')] = 4000; v_[B_('memok')] = 11; v_[B_('mode')] = 17; v_[B_('glv')] = 2; v_[B_('gt')] = 30; v_[B_('bcpu')] = 1; v_[B_('boff')] = 22
        v_[B_('why')] = 32 | 64 | 2
        m_ = hw.seam_budget_decode(v_, 733)   # task 078c: memory pressure, lever mode, the CPU-bound BSP join
        s.assertEqual((m_['memory']['evictions_per_frame'], m_['memory']['rebuild_attributable_us_per_frame'], m_['memory']['rebuild_attributable_us_last_frame'],
                       m_['memory']['frames_pressure_no_cost'], m_['mode'], m_['lever'], m_['bsp_join'], m_['why_now']),
                      (3.0, 5.0, 4000, 11, 'lever', {'governor_level': 2, 'band_target': 30, 'governor_steps': 0}, {'offset': 22, 'cpu_bound_joins': 1},
                       ['memory', 'lever_mode', 'bsp_after_objects']))
        s.assertNotIn('adaptive', r); s.assertIn('budget', r)
        for n in hw.SM_BST:   # every cache / hook / sweep word survives the status decode
            s.assertEqual(r['build'][n], hw._s32(bs[hw.SM_BST.index(n)]) if n in ('H', 'vote') else bs[hw.SM_BST.index(n)])
        s.assertIn('patch_183fb5', r)
        s.assertEqual(r['rigid']['cpu_mean_us'], 60.0)
        for i, n in enumerate(hw.SM_RST): s.assertEqual(r['rigid'][n], rst[i])
        R = hw.SM_RST.index   # task 063: the pool / stream / smm summary is the same counters
        s.assertEqual((r['pool']['used_kb'], r['pool']['cap_kb'], r['pool']['evict'], r['pool']['stream']['hit'], r['pool']['stream']['us_max'], r['pool']['smm']['wfail']),
                      (rst[R('used')] >> 10, rst[R('pcap')] >> 10, rst[R('evict')], rst[R('shit')], rst[R('smax')], rst[R('wfail')]))
        hw.seam('set', 'pkb', '1024'); s.assertEqual(u32(hw.SYMS['seam_pkb']), 1024); hw.seam('set', 'pkb', '0')
        hw.seam('set', 'mbud', '1500'); s.assertEqual(u32(hw.SYMS['seam_mbud']), 1500); hw.seam('set', 'mbud', '0')   # task 064: the model CPU budget, us
        hw.seam('set', 'tcoff', '1'); s.assertEqual(u32(hw.SYMS['seam_tcoff']), 1); hw.seam('set', 'tcoff', '0')
        hw.seam('set', 'tca', '0.25'); s.assertEqual(u32(hw.SYMS['seam_tca']), 0x3E800000); hw.seam('set', 'tca', '0')
        s.assertEqual(hw.SM_RST[-2:], ('ndrec', 'bnewp')); s.assertEqual(hw.SM_RST[-58:-42], ('shed', 'shedf', 'bq', 'tchit', 'tcrec', 'tcskip', 'ussel', 'usdraw', 'tcsmall', 'tccool', 'tcin', 'tcfull', 'batl', 'batf', 'kept', 'offs')); s.assertEqual(hw.SM_RST[-26:-17], ('bnew', 'bevun', 'bhash', 'bamap', 'bsf', 'bempty', 'bfail', 'pnew', 'pbind')); s.assertEqual(hw.SM_RST[-17:-2], ('wusb', 'wusw', 'wusf', 'wush', 'wplay', 'wplayus', 'baged', 'bwmax', 'bwnow', 'hcl', 'hfront', 'hback', 'hout', 'hskip', 'hface'))   # task 066: + 6 writer counters
        # task 071: `seam gpu` decode: a source's cost = the chain span with every source minus the chain span without it
        g = hw.seam_gpu_decode({'all': (100, 150000, 1400, 80000, 30000, 10000, 100), 'bsp': (100, 90000, 850, 0, 30000, 10000, 100),
                                'rigid': (100, 120000, 1100, 80000, 10000, 10000, 100), 'skinned': (0, 0, 0, 0, 0, 0, 0), 'first_person': (50, 70000, 1350, 80000, 29000, 9000, 50)})
        s.assertEqual(g['all']['gpu_us_mean'], 1500.0); s.assertEqual(g['sources']['bsp'], {'gpu_us': 600.0, 'gpu_us_min_based': 550, 'lines_per_frame': 800.0, 'gpu_us_per_1k_lines': 750.0, 'share': 0.4})
        s.assertEqual(g['sources']['rigid']['gpu_us_per_1k_lines'], 1000.0); s.assertIsNone(g['sources']['skinned']); s.assertEqual(g['sources']['first_person']['gpu_us'], 100.0)
        s.assertEqual(hw.seam_gpu_decode({}), {'all': None, 'sources': {}})
        # task 066: the spike explainer's decode (seam_hst: histograms, worst frame, ring, deltas); no symbol (release) -> None
        s.assertIsNone(r['spike'])
        nr_, nk_ = len(hw.SM_RST), len(hw.SM_KST); hh = [0] * (128 + nr_ + nk_)
        hh[0:7] = [90, 5, 3, 1, 0, 1, 0]; hh[14 + 5] = 1; hh[28] = 100; hh[29] = 1; hh[30] = 1; hh[31] = 8000
        hh[32:32 + len(hw.SM_HW)] = [777, 21000, 20000, 1000, 100, 50, 0, 900, 18000, 200, 500, 300, 40, 17500, 2 | 256, 321, 88, 140, 37, 1 | 15 << 8, 1, 4096, 300, 900, 1234]
        hh[64:72] = [777, 20000, 1000, 17500, 2 | 256 | 321 << 16, 1600, 18300, 150]
        hh[128 + hw.SM_RST.index('test')] = 4000; hh[128 + nr_ + hw.SM_KST.index('parts')] = 12
        sp = hw.seam_spike(hh)
        s.assertEqual((sp['frames'], sp['spikes'], sp['hist']['rigid']['16-32'], sp['hist']['models']['16-32'], sp['worst']['us'], sp['worst']['other_us']), (100, 1, 1, 1, 21000, 950))
        s.assertEqual(sp['worst']['longest_section'], {'us': 17500, 'kind': 'rigid_draw', 'push_wrapped': 1, 'edges': 321, 'px': 88})
        s.assertEqual((sp['worst']['rigid']['test'], sp['worst']['skin']['parts'], sp['worst']['gov_step'], sp['worst']['srcmask'], sp['worst']['push_kb']), (4000, 12, 1, 15, 4.0))
        s.assertEqual(sp['recent'], [{'frame': 777, 'rigid_us': 20000, 'skin_us': 1000, 'seg_us': 17500, 'seg_kind': 'rigid_draw', 'push_wrapped': 1, 'seg_edges': 321,
                                      'select_us': 1600, 'draw_us': 18300, 'record_queue_growth_us': 150}])
        s.assertEqual(len(hw.SM_HW), len(re.findall(r'SW_\w+', re.search(r'enum \{ SW_FRAME(.*?)SW_N \}', ms, re.S).group(1))) + 1)
        s.assertEqual((r['pool']['smm']['writer_play_steps'], r['pool']['smm']['writer_us_max']['begin']), (rst[R('wplay')], rst[R('wusb')]))   # task 067: + 25 telem-only counters; s.assertEqual(hw.SM_KST[-3:], ('facex', 'ussel', 'usdraw'))
        kst = list(range(len(hw.SM_KST))); kst[hw.SM_KST.index('us')] = 300; kst[hw.SM_KST.index('frames')] = 6   # task 059
        s.sim.w(hw.SYMS['seam_kst'], struct.pack('<%dI' % len(kst), *kst)); r = hw.seam('status')
        s.assertEqual((r['skin']['cpu_mean_us'], r['skin']['slots'], r['skin']['fp'], r['skin']['draw']), (50.0, [39, 57], kst[1], kst[hw.SM_KST.index('draw')]))
        rec = lambda A, B, I, L, O, c, ln: struct.pack('<6I4f f I', A, B, I, L, O, c | ln << 8, 1.0, 2.0, 3.0, 4.0, 5.0, 7)
        s.sim.w(RES, rec(3, 1, 40, 80, 0, 0, 80) + rec(2, 0, 30, 60, 0, 3, 60))
        s.sim.w(RES + 0x2600, struct.pack('<16I', *([1000, 400, 700, 850, 900, 910, 912, 0] + [struct.unpack('<I', struct.pack('<f', k))[0] for k in (0, 0, .002, .004, .008, .016, .03)] + [0])))
        d = tmpdir()
        f1 = hw.seam('fetch', 'probe', local=os.path.join(d, 'p.json')); j = json.load(open(f1['local']))
        s.assertEqual((f1['n'], j['records'][1]['cls'], j['records'][1]['len'], j['records'][0]['A'], j['records'][0]['x1']), (2, 3, 60, 3, 3.0))
        j = json.load(open(hw.seam('fetch', 'sweep', local=os.path.join(d, 'w.json'))['local']))
        s.assertEqual((j['all'], j['counts'][-1], j['k'][-1]), (1000, 912, 0.03))
        sys.path.insert(0, os.path.join(os.path.dirname(hw.__file__), 'aa_eval')); import seam_eval as SE
        self_ = SE.selftest(); s.assertTrue(all(v for _, v in self_), [n for n, v in self_ if not v])
        s.assertEqual(SE.s5(json.load(open(os.path.join(d, 'w.json'))))['verdict'], 'PASS')
        st[hw.SM_ST.index('probe')] = 1; s.sim.w(base + 0x100, struct.pack('<%dI' % len(st), *st))
        s.assertRaisesRegex(hw.HwError, 'probe state pending', hw.seam, 'fetch', 'probe')
        s.assertEqual(hw.parse(['seam', 'on'])[:2], ('seam', {'op': 'on', 'mode': None, 'v': None, 'x': None, 'y': None, 'local': None}))

    def test_occ_ab_pokes(s):
        """BUG-029: occ cls on|off = one u32 poke of occ_cls_off (1 = no range / chunk classification), occ key sid|fp|old|full = occ_rk_mode 3 / 0 / 1 / 2,
        reset zeroes rk_look / rk_hit / rk_false / rk_fallback, status decodes them; the symbols are src/occ_level.c's TELEM globals"""
        s.start('game', 'b30')
        saved = dict(hw.SYMS); s.addCleanup(lambda: (hw.SYMS.clear(), hw.SYMS.update(saved)))
        base = 0x3F6800
        for i, n in enumerate(('rk_false', 'occ_rk_mode', 'rk_hit', 'occ_cls_off', 'rk_look', 'rk_fallback')): hw.SYMS[n] = base + 0x20 + 4 * i      # (scattered)
        u32 = lambda a: struct.unpack('<I', bytes(s.sim.mem.get(a + i, 0) for i in range(4)))[0]
        src = open(os.path.join(os.path.dirname(hw.__file__), '..', 'src', 'occ_level.c')).read()
        for n in ('occ_cls_off', 'occ_rk_mode', 'rk_look', 'rk_hit', 'rk_false', 'rk_fallback'): s.assertRegex(src, r'\b' + n + r'\b')     # the console symbols exist
        s.assertEqual(hw.occ('cls', 'off'), {'cls_off': 1}); s.assertEqual(u32(hw.SYMS['occ_cls_off']), 1)
        s.assertEqual(hw.occ('cls', 'on'), {'cls_off': 0}); s.assertEqual(u32(hw.SYMS['occ_cls_off']), 0)
        s.assertEqual(hw.occ('key', 'old')['key'], 1); s.assertEqual(u32(hw.SYMS['occ_rk_mode']), 1)
        s.assertEqual(hw.occ('key', 'sid')['key'], 3); s.assertEqual(hw.occ('key', 'full')['key'], 2); s.assertEqual(hw.occ('key', 'fp')['key'], 0)
        for a_, v_ in (('rk_look', 700), ('rk_hit', 650), ('rk_false', 9), ('rk_fallback', 30)): s.sim.w(hw.SYMS[a_], struct.pack('<I', v_))
        s.assertEqual(hw.occ('status'), {'cls_off': 0, 'key': 0, 'key_name': 'fp', 'rk_look': 700, 'rk_hit': 650, 'rk_false': 9, 'rk_fallback': 30})
        hw.occ('reset'); s.assertEqual([u32(hw.SYMS[n]) for n in ('rk_look', 'rk_hit', 'rk_false', 'rk_fallback')], [0, 0, 0, 0])
        for bad in (lambda: hw.occ('cls', 'maybe'), lambda: hw.occ('cls'), lambda: hw.occ('key', 'x'), lambda: hw.occ('boom'), lambda: hw.occ('status', '1')):
            n_ = len(s.cmds()); s.assertRaises(hw.HwError, bad); s.assertEqual(len(s.cmds()), n_)         # nothing sent
        s.assertEqual(hw.parse(['occ', 'cls', 'off'])[:2], ('occ', {'op': 'cls', 'v': 'off'}))
        s.assertEqual(hw.run(*hw.parse(['occ', 'status']))['key_name'], 'fp')

    def test_vsm_status(s):
        """task 030: vsm reads g_vsm / g_vsm_win (8 rows each), g_vsm_inf {z0, z1, mirror | window << 16, calls} and the D3D shadow hw 0..7
        (0x1904C0), and compares them bit for bit; seam status carries the same summary"""
        s.start('game', 'b30')
        saved = dict(hw.SYMS); s.addCleanup(lambda: (hw.SYMS.clear(), hw.SYMS.update(saved)))
        base = 0x3F7000; hw.SYMS.update(g_vsm=base, g_vsm_win=base + 0x80, g_vsm_inf=base + 0x100)
        rows = [float(k) + 0.5 for k in range(32)]
        s.sim.w(base, struct.pack('<32f', *rows[::-1])); s.sim.w(base + 0x80, struct.pack('<32f', *rows))
        s.sim.w(base + 0x100, struct.pack('<2f2I', 0.01171875, 1024.0, 0x00010000, 77))
        r = hw.vsm_status()
        s.assertEqual((r['rows'][0], r['win_rows'][7], r['z0'], r['z1'], r['mirror'], r['window'], r['calls']),
                      ([31.5, 30.5, 29.5, 28.5], [28.5, 29.5, 30.5, 31.5], 0.0117188, 1024.0, 0, 1, 77))
        s.assertEqual((r['shadow_live'], r['win_eq_shadow'], r['last_eq_shadow'], r['win_nonzero']), (False, False, False, True))
        s.sim.w(hw.VSM_SHADOW, struct.pack('<32f', *rows))                 # (telem: the patched shadow = window begin's rows)
        r = hw.vsm_status()
        s.assertEqual((r['shadow_live'], r['win_eq_shadow'], r['last_eq_shadow']), (True, True, False))
        s.assertEqual(hw.parse(['vsm'])[:2], ('vsm', {}))
        s.assertRaises(hw.HwError, hw.parse, ['vsm', 'x=1'])

    def test_burst_arm_trigger_fetch(s):
        """task 024: arm = ONE poke of burst_cfg (config + cmd 1), trigger = the cmd word, fetch resumable into mod/telemetry/burst/NNNN"""
        s.start('game', 'b30')
        s.assertEqual(hw.burst_status()['state_name'], 'idle')
        a = hw.burst_arm(4, '64x32', 1, 'both')
        s.assertEqual((a['state_name'], a['bytes'], a['crop']), ('armed', 2 * 4 * 0x2000, [64, 32, None, None]))
        pk = [c for c in s.cmds('poke') if int(c['addr'], 16) == s.sim.BCFG]
        s.assertEqual(len(pk), 1); s.assertEqual(struct.unpack('<8I', bytes.fromhex(pk[0]['hex'])), (4, 0xFFFFFFFF, 0xFFFFFFFF, 64, 32, 1, 3, 1))
        t = hw.burst_trigger()
        s.assertEqual((t['state_name'], t['n'], t['dir'], t['bytes'], t['span_max_us']), ('done', 4, 0, 0, 320))
        s.assertEqual(s.cmds('poke')[-1]['addr'], hex(s.sim.BCFG + 28)); s.assertEqual(s.cmds('poke')[-1]['hex'], '02000000')
        f = hw.burst_fetch()
        s.assertTrue(f['complete']); s.assertEqual(f['fetched'][0], 'burst\\0000\\burst.json'); s.assertEqual(len(f['fetched']), 9)
        here = os.path.join(s.root, 'mod', 'telemetry', 'burst', '0000')
        with open(os.path.join(here, 'h03.raw'), 'rb') as fh: s.assertEqual(fh.read(), s.sim.files['burst\\0000\\h03.raw'])
        with open(os.path.join(here, 'burst.json')) as fh: s.assertEqual(json.load(fh)['k'], 4)
        f2 = hw.burst_fetch(0); s.assertEqual((f2['fetched'], len(f2['skipped'])), ([], 9))       # resumable: nothing twice
        hw.burst_arm(2, '256x144+0+0'); t = hw.burst_trigger(); s.assertEqual(t['dir'], 1)
        s.assertEqual(sorted(k for k in s.sim.files if k.startswith('burst\\0001')), ['burst\\0001\\burst.json', 'burst\\0001\\h00.raw', 'burst\\0001\\h01.raw'])

    def test_full_frame_final_g0_fits_ring_and_fetches(s):
        s.start('game', 'b30')
        arm = hw.burst_arm(3, '1280x720+0+0', 1, 'final+g0')
        s.assertEqual(arm['bytes'], 3 * (3686400 + hw.BURST_G0_BLK))
        s.assertEqual(arm['bytes'], 11292672)
        s.assertLess(arm['bytes'], hw.BURST_MAXB)
        s.assertRaisesRegex(hw.HwError, '12 MB cap', hw.burst_check, 4, '1280x720+0+0', 1, 'final+g0')
        hw.burst_trigger()
        f = hw.burst_fetch(0)
        s.assertTrue(f['complete'])
        s.assertEqual(sorted(n.rsplit('\\', 1)[-1] for n in f['fetched']),
                      ['burst.json', 'f00.raw', 'f01.raw', 'f02.raw', 'g00.raw', 'g01.raw', 'g02.raw'])
        s.assertEqual(os.path.getsize(os.path.join(f['local'], 'f02.raw')), 3686400)
        s.assertEqual(os.path.getsize(os.path.join(f['local'], 'g02.raw')), 73888)

    def test_burst_fetch_survives_truncated_listing(s):
        """review F8: the console cuts a dir listing at ~1000 B; fetch completes from burst.json's frame list, not only from the listing"""
        s.start('game', 'b30'); hw.burst_arm(4, '64x32', 1, 'both'); hw.burst_trigger()
        real = hw._ls
        def cut(d, *a, **k):
            r = real(d, *a, **k)
            return [e for e in r if e[0] == 'burst.json'] + [e for e in r if e[0] != 'burst.json'][:2] + [('sub%03d' % i + 'x' * 20, '0', 'd') for i in range(40)] if str(d).lower().startswith('burst\\0000') else r
        hw._ls = cut
        try: f = hw.burst_fetch(0)
        finally: hw._ls = real
        s.assertTrue(f['complete']); s.assertEqual(len(f['fetched']), 9)
        s.assertTrue(os.path.exists(os.path.join(s.root, 'mod', 'telemetry', 'burst', '0000', 'f03.raw')))

    def test_burst_arm_stale_state(s):
        """task 024 fix round: arm must not read the previous arm's state (the console takes the command a few Presents later)"""
        s.start('game', 'b30')
        hw.burst_arm(2, '64x32'); s.assertEqual(hw.burst_status()['state_name'], 'armed')       # a stale 'armed' stays behind
        s.sim.burst_lag = 3; s.sim.burst_fail = 2
        s.assertRaisesRegex(hw.HwError, 'refused by the console: no memory', hw.burst_arm, 4, '512x288')
        s.sim.burst_lag = 3
        a = hw.burst_arm(2, '64x32'); s.assertEqual(a['state_name'], 'armed')                   # and a good arm reports its own state
        s.sim.burst_lag = 0
        hw.burst_cancel()

    def test_burst_rm_and_latest_fetch(s):
        """task 024 fix round: burst rm n= (console-side delete), burst fetch with no n = the most recent folder"""
        s.start('game', 'b30')
        for _ in range(3): hw.burst_arm(2, '64x32'); hw.burst_trigger()
        s.sim.bst[3] = s.sim.bst[4] = 0                                                        # as after a console restart: burst_st forgot the folder
        f = hw.burst_fetch(); s.assertEqual(f['fetched'][0], 'burst\\0002\\burst.json')
        s.assertRaisesRegex(hw.HwError, 'folder number', hw.burst_rm, None)
        r = hw.burst_rm(2); s.assertEqual((r['state_name'], r['left']), ('idle', []))
        s.assertEqual(sorted({k.split('\\')[1] for k in s.sim.files if k.startswith('burst\\')}), ['0000', '0001'])
        f = hw.burst_fetch(); s.assertEqual(f['fetched'][0], 'burst\\0001\\burst.json')
        rc, out = cli('--dry-run', '--assume', 'game:b30', '--agent-dir', s.ag, 'burst', 'rm', 'n=1'); s.assertEqual(rc, 0, out)

    def test_burst_refusals(s):
        s.start('game', 'b30'); n = len(s.cmds())
        for args, why in (((0, '512x288'), 'k=0'), ((33, '512x288'), 'k=33'), ((4, '500x288'), 'multiple of 16'), ((4, '512'), 'crop='),
                          ((16, '640x360', 1, 'both'), '12 MB cap'), ((4, '512x288', 0), 'stride'), ((4, '512x288', 1, 'all'), 'src=')):
            s.assertRaisesRegex(hw.HwError, why, hw.burst_arm, *args)
        s.assertEqual(len(s.cmds()), n)                                            # refused before anything was sent
        s.assertRaisesRegex(hw.HwError, 'not armed', hw.burst_trigger)
        s.sim.burst_fail = 2
        s.assertRaisesRegex(hw.HwError, 'refused by the console: no memory', hw.burst_arm, 4, '512x288')
        hw.burst_arm(2, '256x144'); c = hw.burst_cancel(); s.assertEqual((c['state_name'], c['bytes']), ('idle', 0))
        rc, out = cli('--owner', 'A', '--token', 'x', '--agent-dir', s.ag, 'burst', 'arm', 'q=1'); s.assertEqual((rc, out['sent']), (1, False))
        rc, out = cli('--dry-run', '--assume', 'game:b30', '--agent-dir', s.ag, 'burst', 'arm', 'k=8', 'crop=640x360')
        s.assertEqual(rc, 0, out); s.assertEqual(out['result']['state_name'], 'armed')

    def test_scene_cli_parse_and_dry_run(s):
        for args, why in ((('scene-load',), 'missing name'), (('scene-load', 'a', 'b', 'c', 'd', 'e'), 'too many'), (('scene-put', 'a', 'x=1'), 'unknown argument'),
                          (('scene-ls', 'x'), 'too many'), (('scene-save', 'a', 'local=x'), 'unknown argument'), (('scene-get', 'a', 'tol=1'), 'unknown argument')):
            rc, out = cli('--owner', 'A', '--token', 'x', '--agent-dir', s.ag, *args); s.assertEqual((rc, out['sent']), (1, False), (args, out)); s.assertIn(why.split()[0], out['error'] + why)
        rc, out = cli('--owner', 'A', '--token', hw.TOKEN, '--agent-dir', s.ag, 'scene-load', 'bad name'); s.assertEqual(rc, 1); s.assertIn('scene name', out['error'])
        rc, out = cli('--dry-run', '--assume', 'game:b30', '--agent-dir', s.ag, 'scene-save', 'dry1')
        s.assertEqual(rc, 0, out); calls = out['dry_run_calls']
        s.assertTrue(any('scene_copy op=save name=dry1' in c for c in calls), calls); s.assertEqual(out['result']['size'], hw.CORE_SIZE)
        s.assertFalse(os.path.exists(hw.scenes_path()))                                               # a dry run records nothing


class Launch164(unittest.TestCase):
    """task 164: the launch path. via=auto by default (menus from the ui map / title, PC load_map inside a level), the attract
    timer, the menu difficulty bookkeeping, deathless in scene-load (restored on release), job-mode step deadlines, relaunch."""
    def setUp(s):
        s.root = tmpdir(); s.ag = mark_mock(os.path.join(s.root, 'agent')); reset_hw(s.ag); hw.JOB = False
        hw.acquire('A', 'test'); s.mock = None

    def tearDown(s):
        hw.JOB = False
        if s.mock: s.mock.close()
        shutil.rmtree(s.root, ignore_errors=True)

    start, cmds, in_game = Console.start, Console.cmds, Console.in_game

    def scene(s, name='b30_battle', map_='b30', diff=0, pos=(-59.413, 25.645, 1.847)):
        s.sim.files['scene_%s.bin' % name] = hw.sim_core_bytes(map_, dict(pos=list(pos), vel=[0.0] * 3, yaw=4.823, pitch=0.0, health=1.0, shield=1.0))
        hw._scenes_set(name, {'map': map_, 'difficulty': diff, 'pos': list(pos)})

    def menu_rec(s):
        with open(os.path.join(s.ag, 'hw_menu_last.json')) as f: return json.load(f)

    def test_auto_is_the_default_menus_from_title_and_menu(s):
        """library default (scene_prepare's to_game too): the real menus from the ui map, no PC load_map there"""
        for screen in ('title', 'menu'):
            with s.subTest(screen=screen):
                if s.mock: s.mock.close()
                s.start(screen); r = hw.to_game('b30', 'normal')
                s.assertEqual((r['via'], r['loaded']), ('menu', True)); s.in_game('b30'); s.assertEqual(s.sim.diff, 1)
                s.assertFalse(s.cmds('load_map'))                                                   # never a PC load from the ui map
                s.assertEqual(s.menu_rec()['diff'], 1)

    def test_menu_start_ignores_the_remembered_level_and_the_carousel_opening(s):
        """#156: the carousel opens on a level that is not the remembered one (stale record, non-wrapping mock): every target is reached with no PC fix-up"""
        hw.TS = max(TS, 0.1)
        for opened in ('d40', 'a10', 'c20'):
            for want in ('c40', 'a10', 'd40'):
                with s.subTest(opened=opened, want=want):
                    if s.mock: s.mock.close()
                    s.start('menu'); s.sim.car_start = opened
                    with open(os.path.join(s.ag, 'hw_menu_last.json'), 'w') as f: json.dump({'last': 'b30', 'diff': 1}, f)   # stale
                    r = hw.to_game(want, 'normal', via='menu'); s.in_game(want)
                    s.assertFalse(s.cmds('load_map')); s.assertFalse(any('PC load_map inside' in n for n in r['notes']), r['notes'])

    def test_auto_inside_a_level_is_a_pc_load(s):
        s.start('game', 'a30'); r = hw.to_game('c40', 'heroic')
        s.assertEqual(r['via'], 'pc'); s.in_game('c40'); s.assertEqual(len(s.cmds('load_map')), 1); s.assertEqual(s.sim.diff, 2)
        s.assertFalse([p for p in s.sim.presses if p['n']])                                        # no menu presses
        s.assertEqual(s.menu_rec()['last'], 'c40')                                                  # the carousel follows any load

    def test_attract_timer_bounces_pc_load_from_ui_not_menu_start(s):
        """task 044 / BUG-046 suspicion: a PC load_map from the ui map leaves the attract timer armed (the Sim bounces the level
        back to the menu after attract_s); a menu start and a PC load inside a level do not"""
        s.start('menu'); s.sim.attract_s = 40
        hw.to_game('b30', via='pc'); s.mock.settle(60 * TS); v = hw.state(False)
        s.assertEqual((s.sim.bounces, v['screen']), (1, 'menu'))
        r = hw.to_game('b30'); s.assertEqual(r['via'], 'menu'); s.mock.settle(60 * TS)
        s.assertEqual(s.sim.bounces, 1); s.in_game('b30')
        r = hw.to_game('c40'); s.assertEqual(r['via'], 'pc'); s.mock.settle(60 * TS)                  # inside a level: no timer
        s.assertEqual(s.sim.bounces, 1); s.in_game('c40')

    def test_auto_non_campaign_map_from_ui_is_noted(s):
        s.start('menu'); r = hw.to_game('beavercreek')
        s.assertEqual(r['via'], 'pc'); s.assertTrue(any('attract timer' in n for n in r['notes']), r['notes'])

    def test_menu_difficulty_follows_the_menu_not_pc_loads(s):
        """HW 11-11..11-17: the difficulty list opens on the last difficulty CHOSEN IN THE MENUS; a PC fix-up load must not
        overwrite it. One wrong guess self-corrects; the next menu start (c40, from inside a level) is exact."""
        hw.TS = max(TS, 0.1); s.start('menu'); s.sim.mdiff = 3                                     # #73: to_menu's window is 40 x TS from its first press; 4 s, not 0.8 (before the Sim: its clock uses TS)
        with open(os.path.join(s.ag, 'hw_menu_last.json'), 'w') as f: json.dump({'last': 'b30', 'diff': 2}, f)   # a stale guess
        r = hw.to_game('a10', 'easy'); s.in_game('a10'); s.assertEqual(s.sim.diff, 0)
        s.assertTrue(any('PC load_map inside the level' in n for n in r['notes']), r['notes'])     # menu gave legendary + 2 = normal
        s.assertEqual(s.menu_rec(), dict(s.menu_rec(), last='a10', diff=1))                        # what the MENU chose, not easy
        r = hw.to_game('c40', 'heroic', via='menu')
        s.in_game('c40'); s.assertEqual(s.sim.diff, 2); s.assertIn('left the level via the pause menu', r['notes'])
        s.assertFalse(any('PC load_map inside' in n for n in r['notes']), r['notes']); s.assertFalse(s.cmds('load_map')[1:])
        s.assertEqual(s.menu_rec()['diff'], 2)

    def test_menu_refused_up_front_when_it_cannot_fit(s):
        """interactive call: the whole sequence is checked before the first press: NotSent, nothing pressed (trap163 11-17
        ran out half-way: outcome unknown)"""
        s.start('title'); hw.DEADLINE = time.time() + hw.menu_room(hw.menu_plan('c40', 0)) / 3
        s.assertRaisesRegex(hw.NotSent, 'via menu', hw.to_game, 'c40')
        s.assertFalse([p for p in s.sim.presses if p['n']]); s.assertFalse(s.cmds('load_map'))

    def test_scene_prepare_menu_deathless_and_release_restores(s):
        s.start('title'); s.scene(); s.sim.mem[hw.DEATHLESS] = 0
        r = hw.scene_prepare('b30_battle')
        s.assertEqual(r['map'], 'b30'); s.assertEqual(s.sim.mem.get(hw.DEATHLESS), 1); s.assertFalse(s.cmds('load_map'))
        s.assertEqual((r['load']['deathless']['on'], r['load']['deathless']['was']), (True, '00'))
        hw.scene_load('b30_battle'); s.assertEqual(hw.read_json(hw.deathless_path())['was'], '00')   # a second set keeps the first old value
        out = hw.release(); s.assertEqual(out['deathless'], {'on': False, 'restored': '00'}); s.assertEqual(s.sim.mem.get(hw.DEATHLESS), 0)   # D-proc-97: the release left the level first, so it is restored on the menu

    def test_scene_load_deathless_opt_out_and_owner_value_kept(s):
        s.start('game', 'b30'); s.scene(); s.sim.mem[hw.DEATHLESS] = 1                             # already on (someone's poke)
        r = hw.scene_load('b30_battle', deathless=False); s.assertNotIn('deathless', r)
        hw.scene_load('b30_battle'); hw.release(); s.assertEqual(s.sim.mem.get(hw.DEATHLESS), 1)  # restored to ITS old value

    def test_takeover_restores_deathless(s):
        s.start('game', 'b30'); s.scene(); s.sim.mem[hw.DEATHLESS] = 0; hw.scene_load('b30_battle')
        n, cur = hw._top(); hw._change(lambda c, now: dict(c, expires=now - 1))                  # the holder died without releasing
        out = hw.acquire('B', 'next', force=True)
        s.assertEqual(out['deathless_handback'], {'on': False, 'restored': '00'})                  # D-proc-97 (#145): the takeover's clean hand-back left the level first, so the flag is restored on the menu
        s.assertEqual((s.sim.screen, s.sim.map), ('title', 'ui')); s.assertEqual(s.sim.mem.get(hw.DEATHLESS), 0)      # (D-proc-102: the takeover's hand-back reboots to the title)

    def test_deathless_stays_on_when_the_level_cannot_be_left(s):
        """owner 11-17: a level the clean hand-back could not leave keeps deathless on (the player died in a loop); the record stays for the next release"""
        s.start('game', 'b30'); s.scene(); s.sim.mem[hw.DEATHLESS] = 0; hw.scene_load('b30_battle'); s.sim.quit_refused = s.sim.relaunch_refused = True
        hw._change(lambda c, now: dict(c, expires=now - 1)); err = io.StringIO()
        with contextlib.redirect_stderr(err): out = hw.acquire('B', 'next', force=True)
        s.assertIn('kept', out['deathless_handback']); s.assertEqual(s.sim.mem.get(hw.DEATHLESS), 1); s.assertIn('CLEAN_FAILED', out['vpad_handback'])

    def test_job_mode_steps_carry_their_own_deadline(s):
        """hw_cmds_job 11-17 (h46c/d): scene-prepare after other commands: 'needs 130 s, 102 s left'. Job mode: each step
        (to_game via the menus, scene-load) gets its own deadline; outside job mode it is still refused before any write."""
        s.start('title'); s.scene()
        room = hw.menu_room(hw.menu_plan('b30', 0)); s.assertGreater(room, 4.0)               # (test time scale)
        half = room / 2                                                                           # #73: half of what the step needs, not a fixed 3 s (the need scales with MAILBOX_S)
        hw.DEADLINE = time.time() + half
        s.assertRaisesRegex(hw.NotSent, 'via menu', hw.scene_prepare, 'b30_battle'); s.assertFalse([p for p in s.sim.presses if p['n']])
        hw.JOB = True; hw.DEADLINE = time.time() + half; real_tg = hw.to_game
        def spend(*a, **k):                                                                       # the real to_game, then the call's budget is nearly gone (the h46c/d case)
            r = real_tg(*a, **k); hw.DEADLINE = time.time() + 0.5; return r
        with mock.patch.object(hw, 'to_game', spend): r = hw.scene_prepare('b30_battle')
        s.assertEqual(r['map'], 'b30'); s.assertEqual(s.sim.mem.get(hw.DEATHLESS), 1)
        s.assertTrue(any('own deadline' in n for n in r['load']['notes']), r['load']['notes'])
        hw.JOB = False; d = hw.DEADLINE = time.time() + 0.2; s.assertIsNone(hw._step_deadline(100, 'x')); s.assertEqual(hw.DEADLINE, d)
        hw.JOB = True; hw.DEADLINE = None; s.assertIsNone(hw._step_deadline(100, 'x')); s.assertIsNone(hw.DEADLINE)   # library: unbounded stays


    def test_via_menu_step_deadline_covers_menu_room(s):
        """#225 round 5: the job-mode step deadline the real to_game asks for (via menu) is at least what its own menu_room check needs (it counts the three relaunches a
        pass can make); without them in the step the step refused itself. The real to_game runs on the sim; only the size of the step it asks for is recorded"""
        s.start('menu'); hw.JOB = True; hw.DEADLINE = time.time() + 1000; asked = []; real = hw._step_deadline
        def spy(real_s, what): asked.append((what, real_s)); return real(real_s, what)
        try:
            with mock.patch.object(hw, '_step_deadline', spy): hw.to_game('c40', 'normal', via='menu')
        finally: hw.JOB = False
        step = [r for w, r in asked if w == 'to_game']; s.assertEqual(len(step), 1, asked)
        pl = hw.menu_plan('c40', 0); s.assertGreaterEqual(step[0], hw.menu_room(pl))                   # (the leave-a-level case: the production-scale host test)
        s.assertLess(step[0] - hw.MENU_RELAUNCHES * hw.relaunch_s(), hw.menu_room(pl))            # (and the allowance is what makes it fit)

    def test_menu_entry_from_a_bare_menu_stops_after_start(s):
        """#225 (216-h7/h9): a bare menu background answers no button. The widget gate after START raises with the picture, after ONE press, not 3 attempts"""
        s.start('menu'); s.sim.widget = False
        with s.assertRaisesRegex(hw.HwError, 'no menu widget on screen after START') as cm: hw.to_game('c40', 'normal', via='menu')
        s.assertNotIn('after 3 attempts', str(cm.exception)); s.assertEqual(len([p for p in s.sim.presses if p['n']]), 2, 'START and the one retry START, nothing else'); s.assertFalse(s.cmds('load_map'))
        s.assertIn('START was pressed twice', str(cm.exception))

    def test_menu_gate_presses_start_once_more_when_the_first_one_was_eaten(s):
        """#253 (249-p2 / p3 / p5: 'no menu widget after START' while the menu was drawn): the first START is eaten by the attract transition, the retry START brings
        the widget up, and the plan goes on to the level. Real gate, real screenshots; only the console (Sim) is injected"""
        s.start('menu'); s.sim.widget = False; s.sim.start_eat = 1
        r = hw.to_game('c40', 'normal', via='menu'); s.assertTrue(r['loaded']); s.in_game('c40')
        s.assertTrue([n for n in r['notes'] if 'START once more' in n], r['notes']); s.assertEqual(len(s.cmds('load_map')), 0)

    def test_menu_sequence_that_starts_no_level_is_not_repeated(s):
        """#225: a plan that runs to the end and loads nothing fails after one attempt (it was three, ~6 min)"""
        s.start('menu'); s.sim.menu_dead_end = True; plan = hw.menu_plan('c40', 1)
        with s.assertRaisesRegex(hw.HwError, 'failed on attempt 1 of 3: the menu sequence loaded no level'): hw.to_game('c40', 'normal', via='menu')
        s.assertEqual(len([p for p in s.sim.presses if p['n']]), len(plan))

    def test_widget_fraction_reads_the_footer_rule(s):
        """the pixel check on real bitmaps (the Sim draws the rule only while the widget is up) and on a PNG of it"""
        import pngio
        s.start('menu'); p = os.path.join(s.ag, 'w.bmp')
        with open(p, 'wb') as f: f.write(s.sim.shot_bmp())
        s.assertGreaterEqual(hw.widget_fraction(p), 0.9)
        s.sim.widget = False
        with open(p, 'wb') as f: f.write(s.sim.shot_bmp())
        s.assertEqual(hw.widget_fraction(p), 0.0)
        w, h, rgb = pngio.read_rgb(p); q = os.path.join(s.ag, 'w.png')
        with open(q, 'wb') as f: f.write(pngio.encode_png(w, h, rgb))
        s.assertEqual(hw.widget_fraction(q), 0.0)

    def test_relaunch_then_auto_uses_the_menus(s):
        """task 164 mode relaunch (KBC relaunch -> ui -> next scene): after the kexec relaunch the console is on the title;
        the next to_game goes through the menus (auto), never a PC load from the ui map"""
        s.start('game', 'b30'); time.sleep(20 * TS); s.sim.mem[hw.DEATHLESS] = 1
        r = hw.relaunch(); s.assertEqual((r['map'], s.sim.screen), ('ui', 'title')); s.assertIsNone(s.sim.mem.get(hw.DEATHLESS))
        n = len(s.cmds('load_map')); r = hw.to_game('c40', 'easy'); s.assertEqual(r['via'], 'menu'); s.in_game('c40')
        s.assertEqual(len(s.cmds('load_map')), n + (1 if any('PC load_map inside' in x for x in r['notes']) else 0))

    def fault_build(s, tag='t111'):
        """a data dir with builds/<tag>.xbe + .json (the local-only files deploy_fault needs); the mock console answers deploy_fault like the agent's c_deploy_fault"""
        data = tmpdir(); os.makedirs(os.path.join(data, 'builds'))
        for ext in ('.xbe', '.json'):
            with open(os.path.join(data, 'builds', tag + ext), 'wb') as f: f.write(b'x')
        s.start('game', 'b30'); s.sim.c_deploy_fault = lambda c: {'fault': c['fault'], 'refused': True, 'launched': False, 'xbe': c['xbe']}
        s.addCleanup(shutil.rmtree, data, True); return data

    def test_deploy_fault_carries_its_own_job_deadline(s):
        """#111 item 3: deploy_fault waits up to 150 console s (155 s with the mailbox), more than the default 150 s call budget: in job mode the step
        gets its own deadline (_step_deadline); an interactive call is still refused up front, before anything is written"""
        data = s.fault_build(); hw.MOD = data
        hw.JOB = True; hw.DEADLINE = time.time() + 1.0                                         # (far less than the step needs: 150 x TS + MAILBOX_S)
        r = hw.deploy_fault('t111')
        s.assertTrue(r['refused']); s.assertIn('own deadline (job mode)', r['deadline_note']); s.assertEqual(len(s.cmds('deploy_fault')), 1)
        hw.JOB = True; hw.JOB_SOFT = time.time() + 1.0; hw.DEADLINE = time.time() + 1.0         # the soft end of the job still caps it: not sent
        try: s.assertRaisesRegex(hw.NotSent, 'may take', hw.deploy_fault, 't111')
        finally: hw.JOB_SOFT = None
        s.assertEqual(len(s.cmds('deploy_fault')), 1)

    def test_cli_deploy_fault_runs_without_budget_in_a_job(s):
        """#111 item 3, the real CLI: no --budget (the default 150 s call budget), time scale 1: the 155 s the command may take no longer refuses it"""
        data = s.fault_build(); tok = hw.TOKEN
        r, out = cli('--owner', 'A', '--token', tok, '--agent-dir', s.ag, 'deploy_fault', 't111', HW_JOB='1', HW_DATA_DIR=data, HW_TIME_SCALE='1', HW_MAILBOX_S=str(MAILBOX_S))
        s.assertEqual(r, 0, out); s.assertTrue(out['result']['refused']); s.assertIn('own deadline (job mode)', out['result']['deadline_note'])
        r, out = cli('--owner', 'A', '--token', tok, '--agent-dir', s.ag, 'deploy_fault', 't111', HW_TIME_SCALE='1', HW_MAILBOX_S=str(MAILBOX_S))   # not a job: refused
        s.assertEqual((r, out['sent']), (1, False)); s.assertIn('only from a hw-bridge job', out['error'])
        s.assertEqual(len(s.cmds('deploy_fault')), 1)

    def test_default_local_paths_land_in_the_mirror_for_a_ref_job(s):
        """#111 review 1: a ref job's code is a scratch worktree the bridge deletes after the job; `mod/...` (every default local=: get, burst, scene-put,
        seam fetch, screenshots) must keep meaning the PC mirror, which HW_DATA_DIR names"""
        mirror = os.path.join(s.root, 'mod'); wt = os.path.join(s.ag, 'wt', '071-x'); os.makedirs(mirror); os.makedirs(wt)
        hw.MOD = wt
        s.assertEqual(hw._local('mod/telemetry/console/a.bin')[0], os.path.relpath(wt, s.root).replace(os.sep, '/') + '/telemetry/console/a.bin')   # no data dir: next to the code, as before
        with mock.patch.dict(os.environ, HW_DATA_DIR=mirror):
            rel, here = hw._local('mod/telemetry/console/a.bin')
            s.assertEqual((rel, here), ('mod/telemetry/console/a.bin', os.path.join(mirror, 'telemetry', 'console', 'a.bin')))
            s.assertEqual(hw.modrel(), 'mod'); s.assertEqual(hw.data_dir(), mirror)

    def test_cli_budget_cap_job_mode(s):
        r, out = cli('--budget', '300', 'assumptions'); s.assertEqual(r, 1); s.assertIn('HW_JOB=1', out['error'])
        r, out = cli('--budget', '300', 'assumptions', HW_JOB='1'); s.assertEqual(r, 0, out)
        r, out = cli('--budget', '901', 'assumptions', HW_JOB='1'); s.assertEqual(r, 1)
        sub, a, _ = hw.parse(['scene-prepare', 'x', 'via=pc', 'deathless=false']); s.assertEqual((a['via'], a['deathless']), ('pc', 'false'))
        sub, a, _ = hw.parse(['relaunch']); s.assertEqual(a['name'], 'dev.xbe')


class Trap163Job(unittest.TestCase):
    """task 164 item 4: trap force forces an OUT-OF-RANGE cluster; trap163_job runs every hw.py in job mode, via=auto, and
    mode relaunch replays last night's sequence (relaunch -> ui -> the next scene) with the trap re-armed."""
    def test_trap_force_pokes_an_out_of_range_cluster(s):
        ag = tmpdir(); reset_hw(ag); hw.acquire('A', 'test'); sim = hw.Sim('game', 'b30'); mock_ = MockAgent(ag, sim); mock_.settle(5 * TS)
        try:
            for i, n in enumerate(('t163_on', 't163_force', 't163_force_cl')): hw.SYMS[n] = 0x3FA000 + 4 * i
            sim.w(0x3FA000, struct.pack('<I', 1))                                                   # armed
            r = hw.trap('force', '1'); s.assertEqual(r, {'t163_force': 1, 't163_force_cl': hw.T163_FORCE_OOR})
            s.assertGreater(hw.T163_FORCE_OOR, 56 * 100)                                              # b30 has 56 clusters; none has thousands
            u = lambda a: struct.unpack('<I', bytes(sim.mem.get(a + k, 0) for k in range(4)))[0]
            s.assertEqual((u(0x3FA004), u(0x3FA008)), (1, hw.T163_FORCE_OOR))
            hw.trap('force', '2', '11'); s.assertEqual(u(0x3FA008), 11)                              # an explicit cluster still possible
            s.assertRaisesRegex(hw.HwError, 'force only', hw.trap, 'reset', None, '5')
        finally:
            for n in ('t163_on', 't163_force', 't163_force_cl'): hw.SYMS.pop(n, None)
            mock_.close(); shutil.rmtree(ag, ignore_errors=True)

    def run_job(s, *args):
        """trap163_job.py against a fake hw.py: every call recorded with its env; trap status reports a forced OOR capture"""
        import runpy
        calls, caps, flags = [], {'n': 0}, []
        WF = 0x08000000                                                                          # win_flags() is 0 on POSIX: patch it to a non-zero marker so a dropped kwarg cannot pass
        def fake(cmd, cwd=None, env=None, capture_output=True, text=True, creationflags=None):  # #151: trap163_job passes creationflags=hw.DS.win_flags()
            flags.append(creationflags)                                                          # None = the caller dropped it (#167)
            c = cmd[cmd.index('--budget') + 2:]; calls.append((c, env.get('HW_JOB')))
            res = {}
            if c[:2] == ['trap', 'force']: caps['n'] += 1
            if c[:2] == ['trap', 'reset'] or c[:1] == ['relaunch']: caps['n'] = 0                     # (the console's counters)
            if c[:2] == ['trap', 'status']:
                cap = {'n': 0, 'kinds': ['OOR', 'CLUSTER_CHANGED'], 'clamped': 1, 'cl_site': 'forced (t163_force)'}
                res = {'captures_total': caps['n'], 'captures': [cap] if caps['n'] else [],
                       'st': {k: 0 for k in ('windows', 'clamped', 'mirror_windows', 'loads', 'loads_in_render', 'writer_logs', 'armed_renders')}}
            if c[:1] == ['health']: res = {'pong': {'map': 'c40'}}
            return subprocess.CompletedProcess(cmd, 0, json.dumps({'ok': True, 'result': res}), '')
        job = os.path.join(ROOT, 'tools', 'measure', 'trap163_job.py')
        with mock.patch.object(hw, 'acquire', return_value={'token': 'fake'}), mock.patch.object(hw, 'release'), \
             mock.patch.object(hw.DS, 'win_flags', return_value=WF), \
             mock.patch('subprocess.run', side_effect=fake), mock.patch('time.sleep'), mock.patch('sys.stdout'), \
             mock.patch('sys.argv', ['trap163_job.py', 'v-test'] + list(args)):
            sp = os.path.join(ROOT, 'telemetry', 'trap163_state.json'); bak = sp + '.t164bak'
            # #73: the job's state file is one path in the checkout: a second test_hw run (another agent, a load run) must wait for this one
            import fcntl, hashlib
            with open(os.path.join(tempfile.gettempdir(), 'hwt_trap163_%s.lock' % hashlib.sha1(ROOT.encode()).hexdigest()[:10]), 'w') as lk:
                fcntl.flock(lk, fcntl.LOCK_EX)
                if os.path.exists(sp): os.replace(sp, bak)
                try:
                    try: runpy.run_path(job, run_name='__main__'); rc = 0
                    except SystemExit as e: rc = e.code
                    with open(sp) as f: st = json.load(f)
                finally:
                    if os.path.exists(sp): os.remove(sp)
                    if os.path.exists(bak): os.replace(bak, sp)
        s.assertTrue(flags, 'the job spawned nothing')
        s.assertEqual(set(flags), {WF}, 'every hw.py spawn must pass creationflags=hw.DS.win_flags() (#151)')
        return rc, calls, st

    def test_selftest_oor_and_relaunch_mode(s):
        rc, calls, st = s.run_job('cycles=2', 'mode=relaunch', 'map=c40')
        s.assertEqual(rc, 0, calls); s.assertTrue(st['selftest']); s.assertEqual(st['done'], 2)
        s.assertTrue(all(j == '1' for _, j in calls))                                                # job mode everywhere
        cs = [' '.join(c) for c, _ in calls]
        s.assertIn('to_game c40 via=auto', cs); s.assertIn('trap force v=1', cs)
        k = cs.index('relaunch')
        s.assertEqual(cs[k:k + 3], ['relaunch', 'trap arm', 'to_game c40 via=pc'])                  # last night: relaunch -> ui -> PC load
        s.assertEqual(cs.count('relaunch'), 2); s.assertGreaterEqual(cs.count('trap status'), 3)     # status every relaunch cycle

    def test_relaunch_mode_scene_and_direct_uses_auto(s):
        rc, calls, st = s.run_job('cycles=1', 'mode=relaunch', 'scene=battle1', 'next_via=auto', 'selftest=0')
        cs = [' '.join(c) for c, _ in calls]; s.assertIn('scene-prepare battle1 via=auto', cs); s.assertNotIn('to_game', ' '.join(cs))
        rc, calls, st = s.run_job('cycles=1', 'mode=direct', 'selftest=0')
        cs = [' '.join(c) for c, _ in calls]; s.assertEqual(cs[cs.index('trap loadui') - 1], 'to_game b30 via=auto')


class Latch(unittest.TestCase):
    def setUp(s):
        s.ag = tmpdir(); s.mod = tmpdir(); reset_hw(s.ag); hw.MOD = s.mod; s.tok = hw.acquire('A', 'test')['token']
        os.makedirs(os.path.join(s.mod, 'telemetry'))
        with open(os.path.join(s.mod, 'telemetry', 'crash_20261025_120000.txt'), 'w') as f: f.write('EXCEPTION c0000005 at 0x196E8')
        s.sim = hw.Sim('game', 'b30'); s.mock = MockAgent(s.ag, s.sim); s.mock.settle(5 * TS)
        s.sim.screen = 'dead'; s.mock.settle(7 * TS)

    def tearDown(s): s.mock.close(); shutil.rmtree(s.ag, ignore_errors=True); shutil.rmtree(s.mod, ignore_errors=True)

    def down(s):
        with quiet(), s.assertRaisesRegex(hw.ConsoleDown, '^CONSOLE DOWN: needs the owner'): hw.health()

    def test_latch_set_on_hard_lock(s):
        s.down(); rec = hw.latched()
        s.assertIn('no-network', rec['reason']); s.assertEqual(rec['owner'], 'A')
        ev = rec['evidence']; s.assertIn('no emergency reply', ev['eping']); s.assertEqual(ev['pong']['map'], 'b30')
        s.assertTrue(any(e.get('cmd') in ('eping', 'ping') for e in ev['last_log'])); s.assertIn('c0000005', ev['crash']['text'])

    def test_everything_refused_while_latched(s):
        s.down(); s.sim.screen = 'game'; n = len(s.sim.log)
        for f in (lambda: hw.peek(0x11000), lambda: hw.poke(0x3B5000, '00'), lambda: hw.to_game('a10'), hw.pause, hw.resume,
                  lambda: hw.buttons('A'), lambda: hw.ensure_build('x'), hw.screenshot, lambda: hw.capture(5),
                  hw.recover, lambda: hw.agent('ping'), hw.state, hw.health, lambda: hw.acquire('B', 't'),
                  lambda: hw.acquire('B', 't', force=True)):
            s.assertRaisesRegex(hw.ConsoleDown, '^CONSOLE DOWN', f)
        rc, out = cli('--owner', 'A', '--token', s.tok, '--agent-dir', s.ag, 'peek', '0x11000'); s.assertEqual(rc, 3); s.assertTrue(out['console_down'])
        rc, out = cli('--owner', 'B', '--agent-dir', s.ag, 'lease', 'acquire'); s.assertEqual(rc, 3)
        time.sleep(0.2); s.assertEqual(len(s.sim.log), n)                                    # nothing reached the agent
        s.assertTrue(hw.lease_status()['owner'])                                             # lease commands still work

    def age_latch(s, sec):                                  # pretend the latch was set `sec` s ago (test only)
        with open(hw.latch_path()) as f: rec = json.load(f)
        rec['ts'] -= sec
        with open(hw.latch_path(), 'w') as f: json.dump(rec, f)

    def test_probe_rate_limit(s):
        s.down(); s.sim.screen = 'game'; s.mock.settle(4 * TS)
        s.assertRaisesRegex(hw.ConsoleDown, 'next probe allowed', hw.state)                # latched just now
        s.age_latch(120); hw.OWNER = hw.TOKEN = None                                        # probes need no lease
        v = hw.state(); s.assertEqual(v['screen'], 'game'); s.assertIn('CONSOLE DOWN', v['console_down'])
        for f in (hw.health, hw.state):
            with s.assertRaisesRegex(hw.ConsoleDown, r'next probe allowed in (\d+) s') as cm: f()
            s.assertTrue(1 <= int(re.search(r'allowed in (\d+) s', str(cm.exception)).group(1)) <= 60)
        rc, out = cli('--agent-dir', s.ag, 'state', HW_TIME_SCALE=str(TS)); s.assertEqual(rc, 3)
        s.assertEqual(hw.probes(hw.latched()), 1); s.assertIsNotNone(hw.latched())         # a good probe does not clear it
        n = len(s.sim.log); s.age_latch(0); s.assertRaises(hw.ConsoleDown, hw.health); s.assertEqual(len(s.sim.log), n)

    def test_probe_race(s):
        s.down(); s.age_latch(120); ctx = multiprocessing.get_context('fork')
        for r in range(3 if QUICK else 10):
            b = ctx.Barrier(4); q = ctx.Queue()
            ps = [ctx.Process(target=_gate, args=(b, q)) for _ in range(4)]
            for p in ps: p.start()
            for p in ps: p.join(30)
            got = [q.get(timeout=5) for _ in ps]
            s.assertEqual(got.count(True), 1 if r == 0 else 0, got)                         # one probe per 60 s window
        s.assertEqual(hw.probes(hw.latched()), 1)

    def test_console_up_pm_only(s):
        s.down()
        rc, out = cli('--owner', 'agent7', '--agent-dir', s.ag, 'console-up', '--note', 'x', '--confirm-owner-reset')
        s.assertEqual(rc, 1); s.assertIn('PM only', out['error']); s.assertIsNotNone(hw.latched())
        with s.assertRaisesRegex(hw.ConsoleDown, 'the PM clears this after the owner power-cycles it'): hw.peek(0x11000)

    def test_console_up_needs_flag_and_moves_record(s):
        s.down()
        rc, out = cli('--owner', 'pm', '--agent-dir', s.ag, 'console-up', '--note', 'power cycled'); s.assertEqual(rc, 1)
        s.assertIn('--confirm-owner-reset', out['error']); s.assertIsNotNone(hw.latched())
        rc, out = cli('--owner', 'pm', '--agent-dir', s.ag, '--confirm-owner-reset', 'state'); s.assertIn('does not apply', out['error'])
        rc, out = cli('--owner', 'pm', '--agent-dir', s.ag, 'console-up', '--note', 'power cycled 12:40', '--confirm-owner-reset')
        s.assertEqual(rc, 0, out); s.assertIsNone(hw.latched())
        moved = glob.glob(os.path.join(s.ag, 'old', 'hw_console_down_*.json')); s.assertEqual(len(moved), 1)
        with open(moved[0]) as f: rec = json.load(f)
        s.assertEqual(rec['cleared']['note'], 'power cycled 12:40'); s.assertIn('no-network', rec['reason'])
        s.sim.screen = 'game'; s.mock.settle(4 * TS); hw.peek(0x11000)                          # works again

    # ---- 194b / 194c: console-up --self-recovered = live proof + BOOT ID (the simulated console runs the real code)
    GAP = 30.0                                              # console s since the last answer in these tests
    B_OLD, B_NEW = 0x0A0B0C01, 0x0A0B0C02                   # boot ids: the one the latch last heard / the one running after a reboot
    OLD_BUILD = 'v2.15-old'

    def base(s, build=None, presents=None, boot=B_OLD, gap=None):
        """rewrite the latch's last-answer baseline (the console's last pong before it went silent); boot None = a latch from a
        console whose ping has no boot id (every build before task 198)"""
        with open(hw.latch_path()) as f: rec = json.load(f)
        t0 = time.time() - (gap or s.GAP) * TS
        rec['evidence']['last_answer'] = {'t': t0, 'build': build or s.sim.build, 'presents': presents, 'ticks': 5, 'map': 'b30'}
        if boot is not None: rec['evidence']['last_answer']['boot'] = boot
        with open(hw.latch_path(), 'w') as f: json.dump(rec, f)

    def crash(s, boot=B_OLD, build=OLD_BUILD, name='crash_20261118_150000.txt', future=True, boot_line=True, build_line=True, extra=''):
        """a crash record in mod/telemetry; its content names the boot + build (or not); its mtime is NOW (newer than anything)"""
        p = os.path.join(s.mod, 'telemetry', name)
        with open(p, 'w') as f:
            f.write('EXCEPTION c0000005 at 0x1234\n' + ('build %s\n' % build if build_line else '') + ('boot %08X\n' % boot if boot_line else '') + extra)
        if future: os.utime(p, (time.time() + 5, time.time() + 5))
        return p

    def reboot_latch(s):                                    # latch heard boot B_OLD in another build; the console now runs boot B_NEW
        s.down(); s.alive(); s.sim.boot = s.B_NEW; s.base(build=s.OLD_BUILD, presents=900000, boot=s.B_OLD); s.sim.presents = 500

    def alive(s):
        s.sim.screen = 'game'; s.mock.settle(4 * TS); s.sim.update(); return int(s.sim.presents)

    def up(s, *flags, budget='100'):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf): rc = hw.main(['--owner', 'pm', '--agent-dir', s.ag, '--budget', budget, 'console-up', '--note', 'back'] + list(flags))
        return rc, json.loads(buf.getvalue())

    def audit(s):
        p = os.path.join(s.ag, hw.AUDIT)
        if not os.path.exists(p): return []
        with open(p) as f: return [json.loads(l) for l in f if l.strip()]

    def refused(s, pattern, *flags):
        rc, out = s.up(*(flags or ('--self-recovered',))); s.assertEqual(rc, 1, out); s.assertRegex(out['error'], pattern)
        s.assertIsNotNone(hw.latched()); s.assertEqual(s.audit(), []); return out

    def test_boot_id_parsing(s):
        s.assertEqual([hw._boot_id(v) for v in (7, 0xffffffff, '0000ABCD', '0x1f', ' 1F ')], [7, 0xffffffff, 0xABCD, 0x1f, 0x1f])
        s.assertEqual([hw._boot_id(v) for v in (None, True, -1, 1 << 32, 'zz', '', '123456789', 1.5, [1])], [None] * 9)

    def test_latch_records_the_boot_of_the_last_answer(s):
        s.sim.screen = 'game'; s.mock.settle(4 * TS); s.sim.boot = s.B_OLD; s.mock.settle(3 * TS); s.sim.update(); s.sim.screen = 'dead'; s.mock.settle(7 * TS)
        s.down(); s.assertEqual(hw.latched()['evidence']['last_answer']['boot'], s.B_OLD)

    def test_self_recovered_link_gap_same_boot_clears(s):
        s.down(); now = s.alive(); s.sim.boot = s.B_OLD; s.base(presents=now - int(60 * s.GAP))
        s.assertIsNotNone(hw.latched())
        rc, out = s.up('--self-recovered'); r = out['result']
        s.assertEqual(rc, 0, out); s.assertTrue(r['cleared']); s.assertEqual(r['class'], 'link-gap'); s.assertTrue(r['event'].startswith('self-recovered: link gap '))
        s.assertIsNone(hw.latched()); hw.OWNER, hw.TOKEN = 'A', s.tok; hw.peek(0x11000)      # commands work again
        a = s.audit(); s.assertEqual(len(a), 1); s.assertEqual((a[0]['class'], a[0]['boot_before'], a[0]['boot_now']), ('link-gap', s.B_OLD, s.B_OLD)); s.assertIsNone(a[0]['crash_file'])
        ev = [e for e in readlog(s.ag) if e.get('cmd') == 'console_up']; s.assertTrue(ev[-1]['result'].startswith('self-recovered: link gap'))
        with open(glob.glob(os.path.join(s.ag, 'old', 'hw_console_down_*.json'))[0]) as f: s.assertEqual(json.load(f)['cleared']['method'], 'self-recovered:link-gap')

    def test_self_recovered_same_boot_presents_contradiction_refused(s):
        s.down(); now = s.alive(); s.sim.boot = s.B_OLD
        s.base(presents=now + 5000000)                                                       # same boot, but the counter is behind its last answer
        s.refused('contradictory')
        s.base(build='v2.15-other', presents=now - 100)                                      # same boot, another build
        s.refused('contradictory')

    def test_self_recovered_other_boot_with_record_naming_it_clears_exit_4(s):
        s.reboot_latch(); crash = s.crash(); older = s.crash(boot=0x77, name='crash_20261001_000000.txt')   # (another boot's record does not matter)
        rc, out = s.up('--self-recovered'); r = out['result']
        s.assertEqual(rc, 4, out); s.assertEqual(rc, hw.EXIT_SELF_CRASHED); s.assertTrue(r['cleared']); s.assertEqual(r['class'], 'crash-reboot')
        s.assertEqual(r['crash_file'], crash); s.assertTrue(os.path.exists(r['crash_copy'])); s.assertEqual(r['crashed_in'], s.OLD_BUILD); s.assertEqual(r['build_now'], s.sim.build)
        s.assertIn('CRASHED and rebooted, crash file ' + crash, r['event']); s.assertIn('stays failed', r['warning'])
        s.assertIsNone(hw.latched()); a = s.audit(); s.assertEqual((a[0]['class'], a[0]['crash_file'], a[0]['build_before'], a[0]['boot_now']), ('crash-reboot', crash, s.OLD_BUILD, s.B_NEW))

    def test_self_recovered_other_boot_without_a_record_naming_it_refused(s):
        s.reboot_latch()
        o = s.refused('REBOOTED'); s.assertIn('--confirm-owner-reset', o['error'])           # no record (only the old, boot-less setUp file)
        for kw in (dict(boot=s.B_NEW),                                                       # names the NEW boot
                   dict(boot=0x1234),                                                        # another boot
                   dict(build='v2.16-x'),                                                    # right boot, another build
                   dict(boot_line=False),                                                    # no boot field at all
                   dict(build_line=False),                                                   # no build field
                   dict(extra='boot %08X\n' % s.B_NEW)):                                     # names two boots
            p = s.crash(**kw); s.refused('REBOOTED'); os.remove(p)                           # (the file's mtime is newer than anything)
        s.assertRaises(hw.ConsoleDown, hw.peek, 0x11000)
        rc, out = s.up('--confirm-owner-reset'); s.assertEqual(rc, 0, out); s.assertIsNone(hw.latched())    # the owner path is unchanged
        s.assertEqual(s.audit(), [])                                                         # (and is not a self-clear)

    def test_self_recovered_touched_old_crash_file_does_not_authorize(s):
        s.reboot_latch()
        for p in glob.glob(os.path.join(s.mod, 'telemetry', 'crash_*.txt')): os.utime(p, (time.time() + 60, time.time() + 60))   # OneDrive / checkout touched it
        s.refused('REBOOTED')
        s.crash(boot=0x1234, name='crash_20261117_090000.txt'); s.refused('REBOOTED')

    def test_self_recovered_pulled_crash_log_retry_never_authorizes_without_boot_field(s):
        s.reboot_latch(); calls = []
        def pull(name, local, overwrite=False):                                              # what get() does: save_reports() into telemetry/ with mtime = now
            calls.append(name); p = os.path.join(s.mod, 'telemetry', 'crash_20261118_%06d.txt' % len(calls))
            with open(p, 'w') as f: f.write('EXCEPTION c0000005 at 0x1\nbuild %s\n' % s.OLD_BUILD)   # an older crash: no boot field
            return {'reports': [p]}
        with mock.patch.object(hw, 'get', side_effect=pull):
            s.refused('REBOOTED'); s.refused('REBOOTED'); s.refused('REBOOTED')              # the retries see the kept pulled file: still refused
        s.assertEqual(len(calls), 3); s.assertEqual(len(glob.glob(os.path.join(s.mod, 'telemetry', 'crash_20261118_00000?.txt'))), 3)

    def test_self_recovered_pulled_crash_log_naming_the_boot_clears(s):
        s.reboot_latch()
        def pull(name, local, overwrite=False):
            return {'reports': [s.crash(future=False, name='crash_20261118_160000.txt')]}
        with mock.patch.object(hw, 'get', side_effect=pull):
            rc, out = s.up('--self-recovered')
        s.assertEqual(rc, 4, out); s.assertEqual(out['result']['class'], 'crash-reboot'); s.assertIsNone(hw.latched())

    def test_self_recovered_pull_failure_refuses(s):
        s.reboot_latch()
        with mock.patch.object(hw, 'get', side_effect=hw.HwError('no crash.log')):
            o = s.refused('REBOOTED'); s.assertIn('failed', o['error'])

    def test_self_recovered_needs_a_boot_id(s):
        s.down(); now = s.alive(); s.sim.boot = s.B_OLD
        s.base(presents=now - int(60 * s.GAP), boot=None)                                   # latch from a console without a boot id
        s.refused('needs a boot id: task 198')
        s.base(presents=now - int(60 * s.GAP)); s.sim.boot = None                           # latch has one, the ping does not (every build now)
        s.refused('needs a boot id: task 198')
        s.sim.boot = s.B_NEW; s.sim.screen = 'game'
        s.refused('REBOOTED')                                                                # (with both it is decided by the boot)
        with open(hw.latch_path()) as f: rec = json.load(f)
        del rec['evidence']['last_answer']
        with open(hw.latch_path(), 'w') as f: json.dump(rec, f)                              # a latch from before 194b: no baseline
        s.refused('no last answer')

    def test_self_recovered_dead_console_stays_latched_despite_forged_files(s):
        s.assertEqual(s.sim.screen, 'dead'); s.down(); s.age_latch(120); rec = hw.latched()
        s.base(presents=1000)
        d = os.path.join(s.ag, 'hw_console_down.probes'); os.makedirs(d, exist_ok=True)
        pong = {'build': 'x', 'presents': 1}; forged = {'latch_id': rec['id'], 'probe': 1, 'ts': time.time(), 'health': 'recovered', 'pongs': [pong, dict(pong, presents=99)]}
        for k in (1, 2):                                                                      # what 194 accepted: unsigned result files (fresh and stale)
            with open(os.path.join(d, '%s_%06d.result.json' % (rec['id'], k)), 'w') as f: json.dump(forged, f)
        old = os.path.join(d, '%s_000002.result.json' % rec['id']); os.utime(old, (1, 1))
        s.refused('no live proof')
        s.assertRaises(hw.ConsoleDown, hw.peek, 0x11000)

    def test_self_recovered_forged_file_cannot_turn_a_reboot_into_a_clear(s):
        s.reboot_latch(); rec = hw.latched()
        d = os.path.join(s.ag, 'hw_console_down.probes'); os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, '%s_%06d.result.json' % (rec['id'], 1)), 'w') as f: json.dump({'latch_id': rec['id'], 'probe': 1, 'health': 'recovered'}, f)
        s.refused('REBOOTED')

    def test_self_recovered_exception_does_not_clear(s):
        s.down(); now = s.alive(); s.sim.boot = s.B_OLD; s.base(presents=now - int(60 * s.GAP))
        with mock.patch.object(hw, 'agent', side_effect=ValueError('boom')):
            s.assertRaisesRegex(hw.HwError, 'not cleared: unexpected ValueError', hw.console_up, 'pm', 'x', self_recovered=True)
        s.sim.boot = s.B_NEW
        with mock.patch.object(hw, '_crash_record', side_effect=OSError('disk')):
            s.assertRaisesRegex(hw.HwError, 'not cleared: unexpected OSError', hw.console_up, 'pm', 'x', self_recovered=True)
        s.sim.boot = s.B_OLD
        with mock.patch.object(hw.os, 'rename', side_effect=OSError('rename')):              # a failure of the clear itself: no audit line, latch stays
            s.assertRaises(OSError, hw.console_up, 'pm', 'x', self_recovered=True)
        s.assertIsNotNone(hw.latched()); s.assertEqual(s.audit(), [])

    def test_self_recovered_audit_line_only_after_the_clear(s):
        s.down(); now = s.alive(); s.sim.boot = s.B_OLD; s.base(presents=now - int(60 * s.GAP))
        os.mkdir(os.path.join(s.ag, hw.AUDIT))                                               # audit log unwritable: the clear stands, says so
        r = hw.console_up('pm', 'x', self_recovered=True); s.assertTrue(r['cleared']); s.assertIn('audit log is not writable', r['audit_error']); s.assertIsNone(hw.latched())

    def test_self_recovered_pm_only_and_flags(s):
        s.down()
        rc, out = cli('--owner', 'worker', '--agent-dir', s.ag, 'console-up', '--note', 'x', '--self-recovered'); s.assertEqual(rc, 1); s.assertIn('PM only', out['error'])
        s.assertRaisesRegex(hw.HwError, 'choose', hw.console_up, 'pm', 'both', True, True); s.assertIsNotNone(hw.latched())

    def test_health_recovered_is_advisory_and_writes_no_result_file(s):
        s.down(); s.age_latch(120); s.sim.screen = 'game'; s.mock.settle(4 * TS)
        with open(hw.latch_path()) as f: original = f.read()
        h = hw.health(); s.assertEqual(h['health'], 'recovered'); s.assertTrue(hw._pongs_advance(*h['pongs']))
        s.assertEqual(glob.glob(os.path.join(s.ag, 'hw_console_down.probes', '*.result.json')), [])
        with open(hw.latch_path()) as f: s.assertEqual(f.read(), original)
        s.assertRaises(hw.ConsoleDown, hw.peek, 0x11000)
        p = {'build': 'same', 'presents': 200}
        s.assertFalse(hw._pongs_advance(p, dict(p, build='other', presents=300))); s.assertFalse(hw._pongs_advance(p, dict(p, presents=1)))
        s.assertFalse(hw._pongs_advance(p, {'build': 'same'})); s.assertTrue(hw._pongs_advance(dict(p, presents=0xffffffff), dict(p, presents=10)))


class NonetGrace(unittest.TestCase):
    """Fake time: test the full 180 s policy without waiting or talking to a console."""
    def setUp(s):
        s.ag = tmpdir(); reset_hw(s.ag); s.addCleanup(shutil.rmtree, s.ag, True)
        s.clock = 1000.0; s.answer_at = float('inf'); s.pings = []
        patches = [mock.patch.object(hw.time, 'time', side_effect=lambda: s.clock),
                   mock.patch.object(hw, 'nap', side_effect=s.advance),
                   mock.patch.object(hw, 'need'), mock.patch.object(hw, '_snap', return_value={'agent_ok': True}),
                   mock.patch.object(hw, 'agent', side_effect=s.agent), mock.patch.object(hw, 'log'),
                   mock.patch.object(hw, '_evidence', return_value={}), mock.patch.object(hw, 'TS', 1),
                   mock.patch.object(hw, 'NONET_GRACE', 180)]
        for p in patches: p.start(); s.addCleanup(p.stop)
    def advance(s, seconds): s.clock += seconds
    def agent(s, cmd, *args, **kwargs):
        if cmd == 'ping':
            s.pings.append(s.clock)
            if s.clock >= s.answer_at: return {'build': 'boot', 'presents': 100, 'ticks': 50}
        raise hw.HwError('no reply')
    def test_sixty_seconds_silent_then_answering_does_not_latch(s):
        s.answer_at = 1060
        h = hw.health()
        s.assertEqual(h['health'], 'alive'); s.assertIn('not latched', h['note'])
        s.assertIn('silent for 60 s', h['note']); s.assertIn('booting / link gap', h['note']); s.assertIsNone(hw.latched())
        s.assertEqual(s.clock, 1060); s.assertGreaterEqual(len(s.pings), 7)
    def test_silent_past_grace_latches_after_repeated_pings(s):
        s.answer_at = 1181
        s.assertRaises(hw.ConsoleDown, hw.health)
        s.assertEqual(s.clock, 1180); s.assertEqual(len(s.pings), 19)
        s.assertIn('no-network', hw.latched()['reason'])

    def test_dead_console_latches_inside_every_call_cap(s):           # 194c: the grace ends before the call does
        for mode, cap in (('shell', 150), ('bridge', 160), ('job', 900)):
            if hw.latched(): os.remove(hw.latch_path())
            s.clock = 1000.0; s.pings = []; end = s.clock + cap
            with mock.patch.object(hw, 'DEADLINE', end):
                s.assertRaises(hw.ConsoleDown, hw.health)
            s.assertIsNotNone(hw.latched(), mode); s.assertLess(s.clock, end, mode)
            s.assertGreaterEqual(s.clock - 1000, hw.NONET_MIN, mode)                                   # still a real grace (>= 60 s of pings)
            if mode == 'job': s.assertEqual(s.clock, 1180)                                              # the full 180 s where the call allows it
            else: s.assertLess(s.clock, 1180, mode)

    def test_slow_boot_inside_the_capped_grace_does_not_latch(s):
        s.answer_at = 1090                                                                              # booting for ~90 s: answers inside the shell cap's grace
        with mock.patch.object(hw, 'DEADLINE', 1150.0): h = hw.health()
        s.assertEqual(h['health'], 'alive'); s.assertIsNone(hw.latched())

    def test_too_little_budget_for_a_grace_is_not_sent_never_latched(s):
        with mock.patch.object(hw, 'DEADLINE', 1060.0): s.assertRaises(hw.NotSent, hw.health)
        s.assertIsNone(hw.latched()); s.assertEqual(s.clock, 1000)


class AgentRetry(unittest.TestCase):
    """A fake clock/status source: no wall waits, network or mailbox writes."""
    def setUp(self):
        self.clock = 100.0
        self.stale = dict(stale=True, agent_ok=False, console_heard=True, screen='game',
                          presents=123, rx_age_s=0.0, busy='peek_many')
        self.alive = dict(self.stale, stale=False, agent_ok=True, presents=130)
        self.patches = mock.patch.multiple(hw, _snap=mock.DEFAULT, need=mock.DEFAULT, log=mock.DEFAULT,
                                           health=mock.DEFAULT, AGENT_RETRIES=[], TS=1, DEADLINE=None,
                                           LAST_COMMAND={'cmd': 'peek_many'}, AGENT_PHASE='a_slow')
        self.ops = self.patches.start(); self.addCleanup(self.patches.stop)
        for name, fn in (('time', lambda: self.clock), ('sleep', self.sleep)):
            p = mock.patch.object(hw.time, name, side_effect=fn); p.start(); self.addCleanup(p.stop)
    def sleep(self, seconds): self.clock += seconds

    def test_agent_retry_recovers_before_request(self):
        self.ops['_snap'].side_effect = [self.stale, self.stale, self.alive]
        self.alive['ticks_advancing'] = True
        with mock.patch.object(hw, '_speed', return_value=1), mock.patch.object(hw, '_set_speed') as sent:
            self.assertTrue(hw.pause(menu=False)['changed'])
        sent.assert_called_once_with(0.0, 1.0, 'paused'); self.assertEqual(self.clock, 103)
        event, = hw.AGENT_RETRIES
        self.assertEqual(event['outcome'], 'recovered'); self.assertEqual(event['phase'], 'a_slow')
        self.assertEqual([v['presents'] for v in event['checks']], [123, 123, 130])
        self.assertEqual(event['last_command']['cmd'], 'peek_many')
        self.assertEqual(event['checks'][0]['rx_age_s'], 0.0)

    def test_agent_retry_exhaustion_is_bounded_and_typed(self):
        self.ops['_snap'].return_value = self.stale
        with self.assertRaises(hw.AgentUnavailable) as error: hw._in_game()
        self.assertEqual(self.clock, 120); self.assertLessEqual(self.ops['_snap'].call_count, 8)
        self.assertEqual(error.exception.state['presents'], 123)
        self.assertEqual(hw.AGENT_RETRIES[0]['outcome'], 'exhausted')

    def test_agent_retry_stops_at_call_deadline(self):
        self.ops['_snap'].return_value = self.stale
        with mock.patch.object(hw, 'DEADLINE', 102.5), self.assertRaises(hw.AgentUnavailable): hw._in_game()
        self.assertEqual(self.clock, 102.5)

    def test_agent_retry_silent_console_is_never_retried(self):
        self.ops['_snap'].return_value = dict(self.stale, console_heard=False)
        self.ops['health'].side_effect = hw.ConsoleDown('CONSOLE DOWN')
        with self.assertRaises(hw.ConsoleDown): hw._in_game()
        self.assertEqual(self.clock, 100); self.ops['_snap'].assert_called_once()
        self.assertEqual(hw.AGENT_RETRIES, [])

    def test_agent_retry_stops_when_console_disappears(self):
        self.ops['_snap'].side_effect = [self.stale, dict(self.stale, console_heard=False)]
        self.ops['health'].side_effect = hw.ConsoleDown('CONSOLE DOWN')
        with self.assertRaises(hw.ConsoleDown): hw._in_game()
        self.assertEqual(self.clock, 101); self.assertEqual(hw.AGENT_RETRIES[0]['outcome'], 'console-unheard')

    def test_agent_retry_confirmed_hang_latches_without_retry(self):
        self.ops['_snap'].return_value = dict(self.stale, console_heard=False, agent_ok=True)
        self.ops['health'].return_value = {'health': 'hung'}
        with mock.patch.object(hw, 'set_latch', side_effect=hw.ConsoleDown('CONSOLE DOWN')) as latch:
            with self.assertRaises(hw.ConsoleDown): hw._in_game()
        latch.assert_called_once(); self.assertEqual(self.clock, 100)
        self.assertEqual(hw.AGENT_RETRIES, [])

    def test_agent_retry_does_not_retry_frozen_presents_or_lease_failure(self):
        self.ops['_snap'].return_value = dict(self.stale, agent_ok=True)
        with self.assertRaises(hw.HwError): hw._in_game()
        self.assertEqual(hw.AGENT_RETRIES, []); self.assertEqual(self.clock, 100)
        self.ops['_snap'].return_value = self.stale
        self.ops['need'].side_effect = hw.ConsoleDown('latched')
        with self.assertRaises(hw.ConsoleDown): hw._in_game()
        self.assertEqual(self.clock, 100)


class DryRun(unittest.TestCase):
    def test_dry_run_prints_calls_writes_nothing(s):
        ag = tmpdir()
        rc, out = cli('--dry-run', '--assume', 'title', '--agent-dir', ag, 'to_game', 'a10', 'via=pc')   # task 044: the CLI default is auto (menu from the ui map)
        s.assertEqual(rc, 0, out); calls = out['dry_run_calls']
        s.assertTrue([c for c in calls if 'load_map map=a10 difficulty=easy' in c])
        s.assertTrue(any('poke addr=0x3f1000 hex=0100' in c for c in calls))                  # the mask: port 0 auto
        s.assertTrue(any('poke addr=0x3f1004 hex=04001000' in c for c in calls))              # START: n = 4 reads on port 0
        s.assertEqual(os.listdir(ag), [hw.MOCK_MARK])                                              # no inbox, lease or log
        rc, out = cli('--dry-run', '--assume', 'game:b30', '--agent-dir', ag, 'pause')
        s.assertEqual(rc, 0, out); s.assertTrue(any('poke addr=0x80400018 hex=00000000' in c for c in out['dry_run_calls']))
        shutil.rmtree(ag, ignore_errors=True)


C1 = ('to_game_from_menu', 'to_game_from_title', 'pause_resume_by',
      'to_game_from_other_map', 'to_game_from_paused_other_map', 'to_game_already_there', 'pause_menu_only')
C2 = ('deploy_attach', 'inflight_blocks', 'lease_too_short', 'log_send_before', 'failed_deploy', 'ensure_build_and_vpad',
      'to_game_from_pause_menu', 'pause_not_in_game', 'to_game_from_paused_same_map')
C3 = ('nothing_sent_after', 'health_hung', 'poke_guard', 'stale_console', 'status_hazard', 'unknown_outcome', 'recover_ereset',
      'recover_title', 'stale_agent', 'poke_verify')
C5 = ('send_not_logged', 'lease_cache_sees', 'ensure_build_refuses', 'pause_failed_verify', 'pause_only_from', 'capture_budget')
C6 = ('read_retry', 'player_and', 'cli_parse_new'); C7 = ('files_get', 'run_tool'); C8 = ('move_sample',)
C9 = ('core_save_load',); C10 = ('core_expect',); C11 = ('core_other_map', 'pause_waits'); C12 = ('writes_reserve', 'speed_verify_needs', 'to_game_presses_start_once'); C13 = ('run_restore_mid', 'own_queue_wait'); C14 = ('scene_put_load', 'scene_load_default', 'scene_cli'); C15 = ('scene_refusals', 'scene_console', 'scene_no_reply', 'scene_save_split_fits_budget', 'scene_budget')
class Tool275(unittest.TestCase):
    """#275: console tooling that failed jobs for reasons that have nothing to do with the code under test. Case 1: a job's ensure_build waits out a pending
    deploy. Case 2: the first telemetry command after a deploy / reboot waits for a live reply. Case 4: a deploy of the build good.xbe holds sets another
    fallback first. 268-b2: a press whose reply is lost is settled by a peek. (Case 3, the stale lease, is in tests/host/test_console_budget.py.)"""
    def setUp(s):
        s.root = tmpdir(); s.ag = mark_mock(os.path.join(s.root, 'agent')); reset_hw(s.ag)
        hw.acquire('A', 'test'); s.mock = None; s.save = (hw.JOB, hw.JOB_SOFT)

    def tearDown(s):
        hw.JOB, hw.JOB_SOFT = s.save
        if s.mock: s.mock.close()
        shutil.rmtree(s.root, ignore_errors=True)

    start, cmds = Console.start, Console.cmds

    def builds(s, *tags, **meta):
        mod = tmpdir(); os.makedirs(os.path.join(mod, 'builds'))
        for t in tags:
            for ext in ('.xbe', '.map', '.syms', '.nm', '.json'):
                with open(os.path.join(mod, 'builds', t + ext), 'w') as f: f.write(json.dumps(dict({'flags': {'telem': True}}, **meta)) if ext == '.json' else '')
        hw.MOD = mod; s.addCleanup(shutil.rmtree, mod, True); return mod

    def settle_logs(s): return [e for e in readlog(s.ag) if e['cmd'] == 'settle']

    def test_job_ensure_build_waits_out_a_pending_deploy(s):
        """274-a: the CLI's 150 s call budget ended ensure_build with Pending while deploy_net (~220 s) ran, and the job died. In job mode the step has its own deadline"""
        s.builds('v2.15-new', 'v2.15-new2'); s.start('game', 'b30'); s.sim.deploy_gate = threading.Event()
        hw.DEADLINE = time.time() + 0.3                                                      # (the interactive call: Pending, as before)
        s.assertRaisesRegex(hw.Pending, 'run ensure_build', hw.ensure_build, 'v2.15-new')
        threading.Timer(1.0 + 30 * TS, s.sim.deploy_gate.set).start()
        hw.JOB = True; hw.DEADLINE = time.time() + 0.3                                       # job mode: the deploy is attached to and waited for
        r = hw.ensure_build('v2.15-new'); s.assertEqual((r['build'], bool(r['attached'])), ('v2.15-new', True)); s.assertEqual(len(s.cmds('deploy_net')), 1)
        s.sim.deploy_gate = threading.Event(); hw.JOB_SOFT = time.time() + 0.4; hw.DEADLINE = time.time() + 0.3     # the job's soft end still bounds the wait
        s.assertRaisesRegex(hw.Pending, 'still running', hw.ensure_build, 'v2.15-new2')
        hw.JOB_SOFT = None; hw.DEADLINE = None; s.sim.deploy_gate.set(); s.assertEqual(hw.ensure_build('v2.15-new2')['build'], 'v2.15-new2')
        s.assertEqual(len(s.cmds('deploy_net')), 2)

    def test_first_command_after_a_deploy_waits_for_a_live_reply(s):
        """274-b: the first poke after the console came back got no reply and killed the job. A deploy / relaunch / release leaves a marker; the next telemetry
        command first reads until the console answers (bounded), then the marker is gone and later commands pay nothing"""
        s.builds('v2.15-new'); s.start('game', 'b30'); hw.ensure_build('v2.15-new')
        s.assertTrue(os.path.exists(hw._settle_path()))
        s.sim.noreply = 4; hw.poke(0x3B5000, '07'); s.assertEqual(s.sim.mem[0x3B5000], 7)  # 3 + 1 lost reads, then it answers
        s.assertFalse(os.path.exists(hw._settle_path())); s.assertEqual(len(s.settle_logs()), 1)
        n = len(s.cmds('peek')); hw.poke(0x3B5000, '08'); s.assertEqual(len(s.cmds('peek')), n + 1)    # (only the poke's own read of the old byte)
        hw.relaunch(); s.assertTrue(os.path.exists(hw._settle_path()))

    def test_a_console_that_never_answers_gets_no_poke(s):
        s.start('game', 'b30'); hw._settle_mark('release reboot'); s.sim.noreply = 10 ** 6
        with mock.patch.object(hw, 'SETTLE_S', 5.0), s.assertRaisesRegex(hw.NotSent, 'not live yet; nothing was written'): hw.poke(0x3B5000, '07')
        s.assertFalse(s.cmds('poke')); s.assertFalse(os.path.exists(hw._settle_path()))          # (one wait per marker)
        s.sim.noreply = 0; hw.poke(0x3B5000, '07'); s.assertEqual(s.sim.mem[0x3B5000], 7)

    def test_an_old_marker_and_a_deploy_command_cost_nothing(s):
        s.start('game', 'b30')
        with open(hw._settle_path(), 'w') as f: json.dump({'t': time.time() - hw.SETTLE_MAX_AGE - 5, 'why': 'old'}, f)
        n = len(s.cmds('peek')); hw.poke(0x3B5000, '07'); s.assertEqual(len(s.cmds('peek')), n + 1); s.assertFalse(os.path.exists(hw._settle_path()))
        hw._settle_mark('x'); s.sim.noreply = 10 ** 6; s.assertEqual(len(s.cmds('launch_net')), 0)       # a launch_net / deploy_net is no telemetry command: no wait
        hw.agent('launch_net', 30, name='dev.xbe'); s.assertTrue(os.path.exists(hw._settle_path()))

    def default_is(s, tag, bad=None):
        """the standing default build of docs/console_budget.tsv and its #72 check (a fresh build of main), as the tests need them"""
        for p in (mock.patch.object(hw, 'budget_config', lambda *a: ({}, tag)), mock.patch.object(hw.DS, 'default_build_problem', lambda *a: bad)):
            p.start(); s.addCleanup(p.stop)

    def test_ensure_build_replaces_a_fallback_that_is_the_build_being_deployed(s):
        """274-c: good.xbe held t274apta, the console ran another author's build, the deploy was refused. The standing default build becomes good.xbe, then it deploys"""
        s.builds('v2.15-new', 'v2.15-dflt', 'v2.15-telem96'); s.default_is('v2.15-dflt'); s.start('game', 'b30'); s.sim.good, s.sim.good_guard = 'v2.15-new', True
        r = hw.ensure_build('v2.15-new'); s.assertEqual((r['build'], r['was']), ('v2.15-new', 'v2.15-telem96'))
        s.assertEqual([c['xbe'] for c in s.cmds('set_good')], ['mod/builds/v2.15-dflt.xbe']); s.assertEqual(s.sim.good, 'v2.15-dflt')       # (never the running build)
        s.assertEqual(len(s.cmds('deploy_net')), 2)                                           # (refused once with nothing uploaded, then done)

    def test_only_a_checked_standing_default_may_become_the_fallback(s):
        s.builds('v2.15-new', 'v2.15-dflt', 'v2.15-telem96'); s.start('game', 'b30'); s.sim.good, s.sim.good_guard = 'v2.15-new', True
        for why, tag, bad, want in (('no default', None, None, 'no standing default'), ('default is the tag', 'v2.15-new', None, 'itself'),
                                    ('default fails its check', 'v2.15-dflt', 'not on origin/main', 'fails its check'),
                                    ('default has no files', 'v2.15-gone', None, 'missing')):
            for p in (mock.patch.object(hw, 'budget_config', lambda *a, t=tag: ({}, t)), mock.patch.object(hw.DS, 'default_build_problem', lambda *a, b=bad: b)): p.start(); s.addCleanup(p.stop)
            with s.assertRaisesRegex(hw.HwError, want, msg=why): hw.ensure_build('v2.15-new', retry=True)
            s.assertFalse(s.cmds('set_good'), why)                                              # the running build (v2.15-telem96, with files) is never a candidate
        s.builds('v2.15-new', 'v2.15-dflt'); s.default_is('v2.15-dflt')
        with open(os.path.join(hw.MOD, 'builds', 'v2.15-dflt.json'), 'w') as f: json.dump({'flags': {'telem': True}, 'dirty': True}, f)     # a scratch default is no fallback either
        with s.assertRaisesRegex(hw.HwError, 'dirty'): hw.ensure_build('v2.15-new', retry=True)
        s.assertFalse(s.cmds('set_good'))

    def test_a_peek_that_gets_no_result_is_not_an_answer_settle(s):
        """review of #275: Unknown (sent, no result in time) is an HwError but no answer: the first command waits, and goes only after a real read of the console"""
        s.start('game', 'b30'); hw._settle_mark('release reboot'); real = hw._agent1; probes = []
        def flaky(cmd, *a, **k):
            if cmd == 'peek' and int(str(k.get('addr')), 0) == hw.DEATHLESS:                      # the settle probe: the agent sent it, no result came
                probes.append(1)
                if len(probes) <= 2: raise hw.Unknown('peek sent as x, no result in 1 s: outcome unknown')
            return real(cmd, *a, **k)
        n = len(s.cmds('poke'))
        with mock.patch.object(hw, '_agent1', flaky): hw.poke(0x3B5000, '07')
        s.assertEqual(len(probes), 3); s.assertEqual(s.sim.mem[0x3B5000], 7); s.assertEqual(len(s.cmds('poke')), n + 1); s.assertFalse(os.path.exists(hw._settle_path()))
        hw._settle_mark('release reboot'); n = len(s.cmds('poke'))
        def never(cmd, *a, **k):
            if cmd == 'peek' and int(str(k.get('addr')), 0) == hw.DEATHLESS: raise hw.Unknown('peek sent as x, no result in 1 s: outcome unknown')
            return real(cmd, *a, **k)
        with mock.patch.object(hw, 'SETTLE_S', 5.0), mock.patch.object(hw, '_agent1', never), s.assertRaisesRegex(hw.NotSent, 'not live yet; nothing was written'): hw.poke(0x3B5000, '08')
        s.assertEqual(len(s.cmds('poke')), n); s.assertEqual(s.sim.mem[0x3B5000], 7)                # no poke before an answer

    def test_a_press_whose_reply_is_lost_is_settled_by_a_peek_268b2(s):
        """268-b2: scene-prepare's press lost its reply while the level loaded. Applied (the slot is in use with the pad sent): success; not applied (the old pad
        bytes still there): sent once more; the same pad as the last press and the count back at 0 cannot be told apart: the error stands, never a double input"""
        s.start('game', 'b30'); hw.press('B'); time.sleep(0.5 * TS)
        def presses(): return len([c for c in s.cmds('poke') if len(c.get('hex', '')) == 40])
        s.sim.noreply_poke = 1; n = presses(); hw.press('A'); s.assertEqual(presses(), n + 1)       # written, reply lost: seen by the peek, no second press
        time.sleep(0.5 * TS); s.sim.vp[4:6] = bytes(2)                                              # (used up)
        s.sim.noreply_lost = 1; n = presses(); hw.press('X'); s.assertEqual(presses(), n + 2)       # never arrived: sent once more
        time.sleep(0.5 * TS); s.sim.vp[4:6] = bytes(2)
        s.sim.noreply_lost = 1; n = presses()                                                       # same pad as the last press, slot idle: ambiguous
        with s.assertRaisesRegex(hw.NoReply, 'no reply'): hw.press('X')
        s.assertEqual(presses(), n + 1)
        s.assertTrue([e for e in readlog(s.ag) if e['cmd'] == 'poke_lost'])


def _in(t, names): return any(t._testMethodName.startswith('test_' + n) for n in names)
GROUPS = {   # chunks that each fit one ~170 s shell call on the PC mount (~6.5x slower than the cloud)
    'lease': lambda t: isinstance(t, Lease), 'misc': lambda t: isinstance(t, (Cli, DryRun, Latch, NonetGrace, CrashHuntJobs, Tool275)),
    'console1': lambda t: isinstance(t, Console) and _in(t, C1), 'console2': lambda t: isinstance(t, Console) and _in(t, C2),
    'console3': lambda t: isinstance(t, Console) and _in(t, C3),
    'console5': lambda t: isinstance(t, Console) and _in(t, C5),
    'console4': lambda t: isinstance(t, Console) and not _in(t, C1 + C2 + C3 + C5),
    'console6': lambda t: isinstance(t, Hw2) and _in(t, C6), 'console7': lambda t: isinstance(t, Hw2) and _in(t, C7),
    'console8': lambda t: isinstance(t, Hw2) and _in(t, C8), 'console9': lambda t: isinstance(t, Hw2) and _in(t, C9),
    'console10': lambda t: isinstance(t, Hw2) and _in(t, C10), 'console11': lambda t: isinstance(t, Hw2) and _in(t, C11),
    'console12': lambda t: isinstance(t, Hw2) and _in(t, C12), 'console13': lambda t: isinstance(t, Hw2) and _in(t, C13), 'console14': lambda t: isinstance(t, Hw2) and _in(t, C14), 'console15': lambda t: isinstance(t, Hw2) and _in(t, C15),
}


def _flat(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite): yield from _flat(t)
        else: yield t


SLOW = {   # seconds alone (measured on the 6-core WSL, #278): the tests worth placing first; any other test counts 2
    'test_menu_start_ignores_the_remembered_level_and_the_carousel_opening': 72, 'test_run_restore_mid_command': 30, 'test_menu_difficulty_follows_the_menu_not_pc_loads': 19,
    'test_run_tool_under_the_lease': 16, 'test_pause_failed_verify_writes_back': 13, 'test_scene_prepare_menu_deathless_and_release_restores': 12, 'test_renew_and_auto_renew': 10,
    'test_bug025_latch_records_agent_guard_lines': 10, 'test_job_mode_steps_carry_their_own_deadline': 10, 'test_slow_writer_overtaken': 8,
    'test_attract_timer_bounces_pc_load_from_ui_not_menu_start': 8, 'test_move_sample_hold': 8, 'test_pause_waits_for_the_drain': 7,
}


def shard(tests, k, n):
    """#278-3: the gate's split of the whole suite into n parts (0 <= k < n): longest first into the lightest part (ties by id). Every test is in exactly one part (no list to
    keep in step with the classes: a new test lands in the lightest one)"""
    load, parts = [0] * n, [[] for _ in range(n)]
    for t in sorted(tests, key=lambda t: (-SLOW.get(t._testMethodName, 2), t.id())):
        i = load.index(min(load)); parts[i].append(t); load[i] += SLOW.get(t._testMethodName, 2)
    return parts[k]


if __name__ == '__main__':
    if '--shard' in sys.argv:                      # python3 tests/test_hw.py --shard 3/12   (the gate's rows; add --list to print the ids only)
        i = sys.argv.index('--shard'); k, _, n = sys.argv[i + 1].partition('/'); del sys.argv[i:i + 2]
        k, n = int(k), int(n); lst = '--list' in sys.argv
        if lst: sys.argv.remove('--list')
        if not 0 <= k < n or len(sys.argv) != 1: sys.exit('usage: test_hw.py --shard K/N [--list] (0 <= K < N)')
        tests = shard(_flat(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])), k, n)
        if lst: sys.exit(print('\n'.join(t.id() for t in tests)))
        res = unittest.TextTestRunner(verbosity=2, durations=6).run(unittest.TestSuite(tests))      # (the slowest six: what to spread next)
        bad = [t for t, _ in res.failures + res.errors]
        if bad and len(bad) <= 3:                  # #278: the real clock of these tests (6 s windows) meets a host that stalls ~5 s, and the gate runs a dozen shards at once:
            print('\n--shard: %d test(s) failed; running them once more alone (a stalled host passes, a broken test fails again): %s' % (len(bad), ', '.join(t.id() for t in bad)))
            res = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(bad))
            print('SHARD RERAN %d test(s): %s; %s' % (len(bad), ', '.join(t.id() for t in bad), 'they passed the second time' if res.wasSuccessful() else 'STILL FAILING'), flush=True)
        sys.exit(not res.wasSuccessful())
    if '--group' in sys.argv:                      # python3 tests/test_hw.py --quick --group console1
        i = sys.argv.index('--group'); g = sys.argv[i + 1]; del sys.argv[i:i + 2]
        if g not in GROUPS: sys.exit('groups: %s' % ' '.join(GROUPS))
        ks = [sys.argv[j + 1] for j, x in enumerate(sys.argv[:-1]) if x == '-k']     # -k works with --group too
        if len(sys.argv) != 1 + 2 * len(ks): sys.exit('with --group only -k PATTERN may follow: %s' % sys.argv[1:])
        tests = [t for t in _flat(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
                 if GROUPS[g](t) and (not ks or any(k in t.id() for k in ks))]
        sys.exit(not unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(tests)).wasSuccessful())
    unittest.main(verbosity=2)
