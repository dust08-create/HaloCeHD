#!/usr/bin/env python3
"""test_stock_profile.py - #283 (#240 slice 4, INVARIANTS.md "validate at emulated stock CPU", D-proc-101): tools/measure/stock_profile.py, the hardware profile of a job
(stock = slow disk mode 1 + g_slow_pm 1910) and the check that a result "at stock" carries it.
The code under test is the profile logic and hw_cmds_job.py's handling of it, run for real. The console is the only fake: FakeConsole implements the firmware's
side of the two knobs as src/dev/disk_sim.c dk_tick does (a request dk_req = mode + 1; off at once; stock / measure only after the arm delay; dk_c.mode / state /
err; dk_req back to 0), so every read and poke goes through the real read_state / apply / restore. The profile's behaviour on hardware is shown by the job logs of #283.
The enforceable check is `StockCheck`: a measure job that pokes g_slow_pm must import stock_profile (a baseline of the jobs that do not yet, which can only shrink), and
check_result refuses a result that claims the stock CPU without a profile record. Plain unittest."""
import io, json, os, re, runpy, struct, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
sys.path.insert(0, str(ROOT / 'tools'))
import stock_profile as SP


class FakeConsole:
    """the two knobs as the dev build keeps them. arm: reads of dk_c before a stock / measure request is carried out (DK_ARM_S); never: it is never carried out;
    fail: the hook comes up with dk_c.err set; ignore_off: a request for off is not carried out (a stuck console)"""
    def __init__(self, mode=0, pm=1000, arm=2, never=False, fail=0, ignore_off=False):
        self.mode, self.pm, self.req, self.arm, self.never, self.fail, self.ignore_off = mode, pm, 0, arm, never, fail, ignore_off
        self.hooked = bool(mode); self.err = 0; self.waiting = 0; self.pokes = []; self.requests = 0

    def _step(self):
        if not self.req: return
        r = self.req
        if r == 1:
            if self.ignore_off: return
            self.mode, self.hooked, self.req, self.err = 0, False, 0, 0; return
        if self.never: return
        self.waiting += 1
        if self.waiting > self.arm:
            self.mode, self.hooked, self.req, self.waiting, self.err = r - 1, not self.fail, 0, 0, self.fail

    def u32s(self, sym, n):
        if sym == 'dk_c':
            self._step()
            st = (1 | (2 if self.hooked else 0) | (4 if self.mode or self.hooked else 0)) if (self.mode or self.hooked or self.requests) else 0
            return [0x444B0002, st, self.err, self.mode, 3375000, 0, 0, 0, 0, 1 if self.req else 0, 0][:n]
        if sym == 'dk_req': return [self.req]
        if sym == 'g_slow_pm': return [self.pm]
        raise KeyError(sym)

    def poke32(self, sym, v):
        self.pokes.append((sym, v))
        if sym == 'g_slow_pm': self.pm = v
        elif sym == 'dk_req': self.req = v; self.requests += 1; self.waiting = 0
        else: raise KeyError(sym)


NOSLEEP = dict(sleep=lambda s: None, poll_s=0)


class Profiles(unittest.TestCase):
    def test_stock_puts_both_knobs_in_force_and_restore_puts_both_back(self):
        c = FakeConsole()
        rec = SP.apply(c, 'stock', **NOSLEEP)
        self.assertEqual((c.mode, c.pm, c.req), (1, 1910, 0))
        self.assertEqual(rec['hw_profile'], 'stock'); self.assertTrue(rec['in_force'])
        self.assertEqual((rec['before']['disk_slow'], rec['before']['g_slow_pm']), (0, 1000))
        self.assertEqual((rec['after']['disk_slow'], rec['after']['g_slow_pm']), (1, 1910))
        self.assertEqual(SP.stamp(c)['hw_profile'], 'stock')
        back = SP.restore(c, rec['before'], **NOSLEEP)
        self.assertEqual((c.mode, c.pm, c.req, c.hooked), (0, 1000, 0, False)); self.assertEqual(back['g_slow_pm'], 1000)
        self.assertEqual(SP.stamp(c)['hw_profile'], 'owner')

    def test_owner_profile_from_a_stock_console_and_back(self):
        c = FakeConsole(mode=1, pm=1910)
        found = SP.read_state(c); self.assertEqual(SP.classify(found), 'stock')
        rec = SP.apply(c, 'owner', **NOSLEEP)
        self.assertEqual((c.mode, c.pm), (0, 1000))
        SP.restore(c, rec['before'], **NOSLEEP)
        self.assertEqual((c.mode, c.pm, c.hooked), (1, 1910, True))

    def test_an_unchanged_healthy_mode_is_not_requested_again(self):
        """a request clears the statistics and the drive clock: a console already in stock mode only gets the CPU knob"""
        c = FakeConsole(mode=1, pm=1000)
        SP.apply(c, 'stock', **NOSLEEP)
        self.assertEqual([p[0] for p in c.pokes], ['g_slow_pm'])

    def test_a_request_that_is_never_carried_out_fails_and_leaves_the_console_as_found(self):
        c = FakeConsole(never=True)
        with self.assertRaises(SP.ProfileError) as e: SP.apply(c, 'stock', wait_s=0.0, **NOSLEEP)
        self.assertIn('not in force', str(e.exception))
        self.assertEqual((c.mode, c.pm, c.req), (0, 1000, 0))

    def test_a_hook_that_comes_up_with_an_error_is_not_a_profile(self):
        c = FakeConsole(fail=0x50003, arm=0)
        with self.assertRaises(SP.ProfileError) as e: SP.apply(c, 'stock', wait_s=0.0, **NOSLEEP)
        self.assertIn('dk_err 0x50003', str(e.exception))
        self.assertEqual((c.mode, c.pm), (0, 1000))

    def test_unknown_profile_and_missing_symbols_are_errors_not_silence(self):
        with self.assertRaises(SP.ProfileError): SP.apply(FakeConsole(), 'fast', **NOSLEEP)
        class NoDisk(FakeConsole):
            def u32s(self, sym, n): raise RuntimeError('symbol dk_c not in builds/x.syms')
        with self.assertRaises(SP.ProfileError) as e: SP.apply(NoDisk(), 'stock', **NOSLEEP)
        self.assertIn('dk_c', str(e.exception))

    def test_applied_restores_on_every_exit_the_failure_of_the_body_included(self):
        c = FakeConsole(mode=2, pm=1234)
        with self.assertRaises(ZeroDivisionError):
            with SP.Applied(c, 'stock', **NOSLEEP) as rec:
                self.assertEqual((c.mode, c.pm), (1, 1910)); 1 / 0
        self.assertEqual((c.mode, c.pm, c.req), (2, 1234, 0)); self.assertNotIn('restore_failed', rec)
        with SP.Applied(c, 'owner', **NOSLEEP) as rec: pass
        self.assertEqual((c.mode, c.pm), (2, 1234)); self.assertEqual(rec['restored']['disk_slow'], 2)

    def test_a_restore_that_fails_is_loud(self):
        c = FakeConsole(arm=0); w = dict(NOSLEEP, wait_s=0.0)
        with self.assertRaises(SP.ProfileError) as e:
            with SP.Applied(c, 'stock', **w) as rec: c.ignore_off = True
        self.assertIn('restore', str(e.exception).lower()); self.assertIn('restore_failed', rec)

    def test_stamp_names_what_is_live(self):
        for mode, pm, want in ((0, 1000, 'owner'), (1, 1910, 'stock'), (0, 1910, 'stock_cpu'), (2, 1910, 'custom'), (1, 1000, 'custom')):
            self.assertEqual(SP.stamp(FakeConsole(mode=mode, pm=pm))['hw_profile'], want, (mode, pm))


class ResultCheck(unittest.TestCase):
    def test_a_stock_cpu_claim_without_a_profile_is_refused(self):
        res = {'phases': {'ui_pm1910': {'scene': 'ui', 'g_slow_pm': 1910}, 'ui_pm1000': {'scene': 'ui', 'g_slow_pm': 1000}}}
        bad = SP.check_result(res)
        self.assertEqual(len(bad), 1); self.assertIn('ui_pm1910', bad[0])      # the native-CPU phase claims nothing
        res['hw_profile'] = {'hw_profile': 'stock', 'g_slow_pm': 1910, 'disk_slow': 1}
        self.assertEqual(SP.check_result(res), [])                              # a record in an ancestor covers its phases
        res['hw_profile']['g_slow_pm'] = 1000
        self.assertIn('says 1000', SP.check_result(res)[0])

    def test_a_record_in_the_phase_itself_is_enough(self):
        ph = {'g_slow_pm': 1910, 'hw_profile': SP.stamp(FakeConsole(mode=1, pm=1910))}
        self.assertEqual(SP.check_result({'phases': {'a': ph}}), [])

    def test_the_cli_checks_a_result_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'r.json'); Path(p).write_text(json.dumps({'g_slow_pm': 1910}))
            r = subprocess.run([sys.executable, str(ROOT / 'tools' / 'measure' / 'stock_profile.py'), 'check', p], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1); self.assertIn('no hw_profile', r.stdout)
            Path(p).write_text(json.dumps({'g_slow_pm': 1910, 'hw_profile': {'hw_profile': 'stock'}}))
            r = subprocess.run([sys.executable, str(ROOT / 'tools' / 'measure' / 'stock_profile.py'), 'check', p], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout)


class JobCommands(unittest.TestCase):
    def test_profile_commands_print_one_json_line_and_restore_all_puts_back(self):
        c = FakeConsole(); out = []
        jp = SP.JobProfile(c, out=out.append, **NOSLEEP)
        self.assertEqual(jp.command(['stock', '30']), 0)
        line = [o for o in out if o.startswith('profile {')][0]
        rec = json.loads(line[len('profile '):])
        self.assertEqual((rec['hw_profile'], rec['in_force'], rec['after']['g_slow_pm']), ('stock', True, 1910))
        self.assertEqual(jp.command(['status']), 0); self.assertEqual(json.loads(out[-1][len('profile '):])['hw_profile'], 'stock')
        self.assertEqual(jp.restore_all(), 0)
        self.assertEqual((c.mode, c.pm), (0, 1000)); self.assertTrue(out[-1].startswith('profile restored {'))
        self.assertEqual(jp.restore_all(), 0)                                  # nothing left to restore: no pokes
        self.assertEqual(len([p for p in c.pokes if p[0] == 'dk_req']), 2)

    def test_two_applies_restore_what_the_first_found(self):
        c = FakeConsole(mode=2, pm=1500); jp = SP.JobProfile(c, out=lambda m: None, **NOSLEEP)
        self.assertEqual(jp.command(['stock']), 0); self.assertEqual(jp.command(['owner']), 0); self.assertEqual((c.mode, c.pm), (0, 1000))
        self.assertEqual(jp.restore_all(), 0); self.assertEqual((c.mode, c.pm), (2, 1500))

    def test_failures_return_nonzero_and_a_console_error_is_caught(self):
        out = []; jp = SP.JobProfile(FakeConsole(never=True), out=out.append, wait_s=0.0, **NOSLEEP)
        self.assertEqual(jp.command(['stock']), 1); self.assertIn('FAILED', out[-1])
        self.assertEqual(jp.command([]), 2); self.assertEqual(jp.command(['stock', 'x']), 2)
        class Down(FakeConsole):
            def poke32(self, sym, v): raise OSError('console down')
        out = []; jp = SP.JobProfile(Down(), out=out.append, **NOSLEEP)
        self.assertEqual(jp.command(['stock']), 1); self.assertIn('console down', out[-1])


class CmdsJob(unittest.TestCase):
    """hw_cmds_job.py itself, run as the bridge runs it: the console transport (hw.peek / hw.poke, the lease, the other hw.py commands) is faked, the job's command loop and
    its restore are the real ones. A command after `profile stock` fails: the profile still goes back."""
    JOB = str(ROOT / 'tools' / 'measure' / 'hw_cmds_job.py')

    def run_job(self, console, args, call_rc):
        import hw
        def peek(sym, n=4): return {'hex': struct.pack('<%dI' % (n // 4), *console.u32s(sym, n // 4)).hex()}
        def poke(sym, hx, verify=True, **k): console.poke32(sym, struct.unpack('<I', bytes.fromhex(hx))[0]); return {}
        buf = io.StringIO(); codes = iter(call_rc)
        with mock.patch.object(sys, 'argv', [self.JOB] + args), mock.patch.object(hw, 'acquire', return_value={'token': 'tok'}), \
             mock.patch.object(hw, 'release', return_value={'released': True}), mock.patch.object(hw, 'peek', peek), mock.patch.object(hw, 'poke', poke), \
             mock.patch.object(subprocess, 'call', side_effect=lambda *a, **k: next(codes)), mock.patch.object(SP, 'POLL_S', 0), \
             mock.patch.dict(os.environ), redirect_stdout(buf):
            with self.assertRaises(SystemExit) as end: runpy.run_path(self.JOB, run_name='__main__')
        return end.exception.code, buf.getvalue()

    def test_profile_in_force_for_the_commands_after_it_and_restored_after_a_failure(self):
        c = FakeConsole()
        seen = []
        orig = c.poke32
        rc, out = self.run_job(c, ['profile', 'stock', ';;', 'peek', 'dkb_c', ';;', 'peek', 'dkb_r'], [0, 1])
        self.assertEqual(rc, 1)                                                   # the failing command's code
        self.assertIn('profile {', out); self.assertIn('profile restored {', out)
        self.assertEqual((c.mode, c.pm, c.req), (0, 1000, 0))
        self.assertEqual([p for p in c.pokes if p[0] == 'g_slow_pm'], [('g_slow_pm', 1910), ('g_slow_pm', 1000)])

    def test_an_exception_mid_loop_still_restores_and_keeps_a_failed_rc(self):
        """review LOW: a bad sleep argument (ValueError) or an OSError from subprocess.call skipped restore_all()"""
        for args, calls in ((['profile', 'stock', ';;', 'sleep', 'abc'], []), (['profile', 'stock', ';;', 'peek', 'dkb_c'], [OSError('no python')])):
            c = FakeConsole()
            rc, out = self.run_job(c, args, []) if not calls else self.run_job_exc(c, args, calls[0])
            self.assertEqual(rc, 1, args); self.assertIn('job error', out); self.assertIn('profile restored {', out)
            self.assertEqual((c.mode, c.pm, c.req), (0, 1000, 0), args)

    def run_job_exc(self, console, args, exc):
        import hw
        def peek(sym, n=4): return {'hex': struct.pack('<%dI' % (n // 4), *console.u32s(sym, n // 4)).hex()}
        def poke(sym, hx, verify=True, **k): console.poke32(sym, struct.unpack('<I', bytes.fromhex(hx))[0]); return {}
        buf = io.StringIO()
        with mock.patch.object(sys, 'argv', [self.JOB] + args), mock.patch.object(hw, 'acquire', return_value={'token': 'tok'}),              mock.patch.object(hw, 'release', return_value={'released': True}), mock.patch.object(hw, 'peek', peek), mock.patch.object(hw, 'poke', poke),              mock.patch.object(subprocess, 'call', side_effect=exc), mock.patch.object(SP, 'POLL_S', 0), mock.patch.dict(os.environ), redirect_stdout(buf):
            with self.assertRaises(SystemExit) as end: runpy.run_path(self.JOB, run_name='__main__')
        return end.exception.code, buf.getvalue()

    def test_no_profile_command_touches_nothing(self):
        c = FakeConsole(mode=1, pm=1910)
        rc, out = self.run_job(c, ['peek', 'dkb_c'], [0])
        self.assertEqual(rc, 0); self.assertEqual(c.pokes, []); self.assertNotIn('profile', out.replace('>> peek', ''))

    def test_a_failed_apply_fails_the_job_and_leaves_the_console_as_found(self):
        c = FakeConsole(never=True)
        with mock.patch.object(SP, 'WAIT_S', 0.0):
            rc, out = self.run_job(c, ['profile', 'stock', 'wait', ';;', 'peek', 'dkb_c'], [0])
        self.assertEqual(rc, 2)                                                   # (a bad WAIT_S argument is a usage error, nothing was changed)
        self.assertEqual(c.pokes, [])
        rc, out = self.run_job(c, ['profile', 'stock', '0', ';;', 'peek', 'dkb_c'], [0])
        self.assertEqual(rc, 1); self.assertIn('profile FAILED', out); self.assertEqual((c.mode, c.pm, c.req), (0, 1000, 0))


# ------------------------------------------------------------------------------------------------ the check
LEGACY = {      # measure jobs that poke g_slow_pm and do not yet record a hw_profile (#283: this list only shrinks; a job that adopts stock_profile leaves it)
    'ctr_fresh_job.py', 'culler_v0_job.py', 'edgeaa_job.py', 'geaa_accept_job.py', 'light_scissor_job.py', 't0d2_bench.py',
}


class StockCheck(unittest.TestCase):
    """INVARIANTS.md: a result "at stock" carries the hardware profile. Every tools/measure job that pokes g_slow_pm must import stock_profile (and so can stamp its
    results); the ones that do not yet are LEGACY, and the list is pinned both ways: a new job that skips the profile fails, a job that adopts it must leave the list."""
    def pokers(self):
        out = set()
        for p in sorted((ROOT / 'tools' / 'measure').glob('*.py')):
            t = p.read_text(encoding='utf-8')
            if p.name == 'stock_profile.py' or 'g_slow_pm' not in t: continue
            if re.search(r"poke32?\(\s*['\"]g_slow_pm['\"]|con\.w32\(A\['g_slow_pm'\]|g_slow_pm.{0,40}poke", t):
                out.add((p.name, bool(re.search(r'^\s*(import|from)\s+stock_profile\b', t, re.M))))
        return out

    def test_every_job_that_sets_the_stock_cpu_records_a_profile_or_is_listed(self):
        found = self.pokers()
        self.assertTrue(found, 'the scan found no job that pokes g_slow_pm: the pattern is stale')
        missing = {n for n, imp in found if not imp}
        self.assertEqual(missing - LEGACY, set(), 'a job that sets g_slow_pm must `import stock_profile` and stamp its results (#283), not join LEGACY')
        self.assertEqual(LEGACY - missing, set(), 'these jobs now use stock_profile (or no longer poke g_slow_pm): remove them from LEGACY')

    def test_profile_job_records_the_profile_in_its_result(self):
        t = (ROOT / 'tools' / 'measure' / 'profile_job.py').read_text(encoding='utf-8')
        self.assertIn('import stock_profile', t); self.assertIn("'hw_profile'", t)

    def test_the_invariant_names_this_check(self):
        t = (ROOT / 'docs' / 'INVARIANTS.md').read_text(encoding='utf-8')
        line = [l for l in t.splitlines() if 'emulated stock CPU' in l][0]
        self.assertIn('[check: tests/host/test_stock_profile.py]', line)


if __name__ == '__main__':
    unittest.main()
