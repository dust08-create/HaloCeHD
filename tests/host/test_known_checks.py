#!/usr/bin/env python3
"""#343 / D-proc-112: tests/run_all.py --known judges every suite against the per-check baseline of tests/known_failures.txt. Each case is a
real suite log (the lines a tests/emu_*.py prints) judged by the real run_all code, in process (evaluate / load_known / wanted_jobs) and through
the command line (`run_all.py --from-logs DIR --known FILE`, the exit status the gate and authors rely on): a known FAIL is a named WARN and
passes; a new failing check, a crash that stops the suite mid-way, a timeout, fewer checks than the baseline and a suite with no baseline row
all fail. Nothing here stubs the judge."""
import importlib.util, os, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUN_ALL = ROOT / 'tests' / 'run_all.py'
spec = importlib.util.spec_from_file_location('run_all_under_test', RUN_ALL)
ra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ra)

HEAD = '$ python3 tests/emu_dev.py builds/x.xbe builds/x.map\n'


def line(name, ok=True, info=''):
    return '  %-40s %s %s\n' % (name, 'OK' if ok else 'FAIL', info)


GOOD = HEAD + line('alpha') + line('beta') + line('gamma') + 'ALL OK\n'
KNOWN_FAIL = HEAD + line('alpha') + line('beta with spaces', False, 'got 3 want 4') + line('gamma') + 'FAILED 1 check(s)\n'
BASELINE = ('checks\temu_dev/telem\t3\n'
            'fail\temu_dev/telem\tbeta with spaces\tred on main: fixture\n')


def known(text):
    d = tempfile.mkdtemp()
    p = os.path.join(d, 'known.txt')
    Path(p).write_text('# header\n' + text, encoding='utf-8')
    return p


def ev(out, rc, base=BASELINE, verdict='allok'):
    return ra.evaluate(verdict, rc, out, ra.load_known(known(base)).get('emu_dev/telem'))


class Judge(unittest.TestCase):
    def test_green_suite_with_its_checks_passes(self):
        e = ev(GOOD, 0, 'checks\temu_dev/telem\t3\n')
        self.assertEqual((e['result'], e['n'], e['new']), ('PASS', 3, []))

    def test_known_fail_is_a_named_warn(self):
        e = ev(KNOWN_FAIL, 1)
        self.assertEqual((e['result'], e['known'], e['new']), ('WARN', ['beta with spaces'], []))

    def test_new_failing_check_fails(self):
        out = KNOWN_FAIL.replace(line('gamma'), line('gamma', False))
        e = ev(out, 1)
        self.assertEqual(e['result'], 'FAIL')
        self.assertEqual(e['new'], ['FAIL gamma'])
        self.assertEqual(e['known'], ['beta with spaces'])

    def test_a_crash_that_stops_the_suite_midway_fails(self):
        """the #339 case: a deleted symbol raised after the main-identical FAILs, the later checks never ran, and the exit was non-zero"""
        out = HEAD + line('alpha') + line('beta with spaces', False) + 'Traceback (most recent call last):\n  File "x.py", line 9\nKeyError: occ_gone\n'
        e = ev(out, 1)
        self.assertEqual(e['result'], 'FAIL')
        self.assertTrue(any(n.startswith('CRASH') for n in e['new']), e['new'])
        self.assertTrue(any('FEWER checks' in n for n in e['new']), e['new'])

    def test_fewer_checks_than_the_baseline_fails_even_when_green(self):
        out = HEAD + line('alpha') + line('beta') + 'ALL OK\n'
        e = ev(out, 0, 'checks\temu_dev/telem\t3\n')
        self.assertEqual(e['result'], 'FAIL')
        self.assertEqual(e['new'], ['FEWER checks than the baseline: 2 < 3'])

    def test_a_missing_verdict_line_or_a_timeout_fails(self):
        out = HEAD + line('alpha') + line('beta') + line('gamma')
        self.assertEqual(ev(out, 0, 'checks\temu_dev/telem\t3\n')['result'], 'FAIL')
        e = ev(GOOD, None, 'checks\temu_dev/telem\t3\n')
        self.assertEqual((e['result'], e['struct']), ('FAIL', 'timeout'))

    def test_exit_status_with_no_failing_check_fails_an_rc_suite(self):
        e = ra.evaluate('rc', 1, HEAD + line('alpha'), {'count': 1, 'fails': {}, 'job': None})
        self.assertEqual(e['result'], 'FAIL')
        self.assertEqual(ra.evaluate('rc', 0, HEAD + line('alpha'), {'count': 1, 'fails': {}, 'job': None})['result'], 'PASS')

    def test_checks_with_no_baseline_row_fail(self):
        e = ev(GOOD, 0, 'checks\temu_other/telem\t1\n')
        self.assertEqual(e['result'], 'FAIL')
        self.assertIn('no baseline row', e['new'][0])
        self.assertEqual(ra.evaluate('rc', 0, HEAD, None)['result'], 'PASS', 'a suite that prints no checks needs no row')

    def test_a_fixed_known_check_is_listed_for_removal(self):
        fixed = HEAD + line('alpha') + line('beta with spaces') + line('gamma') + 'ALL OK\n'
        e = ev(fixed, 0, BASELINE)
        self.assertEqual((e['result'], e['fixed'], e['new']), ('PASS', ['fail beta with spaces'], []))

    def test_a_known_crash_row_tolerates_that_crash_at_the_same_point_only(self):
        base = 'checks\temu_dev/telem\t2\njob\temu_dev/telem\tcrashes on main: fixture\n'
        crash = HEAD + line('alpha') + line('beta') + 'Traceback (most recent call last):\nKeyError: x\n'
        self.assertEqual(ev(crash, 1, base)['result'], 'WARN')
        earlier = HEAD + line('alpha') + 'Traceback (most recent call last):\nKeyError: x\n'
        self.assertEqual(ev(earlier, 1, base)['result'], 'FAIL')

    def test_repeated_check_names_stay_distinct(self):
        self.assertEqual(ra.parse_checks(line('same') + line('same', False)), [('same', True), ('same #2', False)])

    def test_a_scratch_dir_in_a_check_name_does_not_make_a_new_row(self):
        a = ra.parse_checks(line("check_isa did not finish: nasm -I /tmp/h720-isa-abc123/ -o /tmp/h720-isa-abc123/o.bin", False))
        b = ra.parse_checks(line("check_isa did not finish: nasm -I /tmp/h720-isa-zzz999/ -o /tmp/h720-isa-zzz999/o.bin", False))
        self.assertEqual(a, b)

    def test_a_measured_value_in_a_check_name_does_not_make_a_new_row(self):
        a = ra.parse_checks(line('066 spike explainer: the frame is the worst (648920 us, bucket 16-32 ms)', False))
        b = ra.parse_checks(line('066 spike explainer: the frame is the worst (269099158 us, bucket 16-32 ms)', False))
        self.assertEqual(a, b)

    def test_a_malformed_row_is_refused(self):
        with self.assertRaises(SystemExit):
            ra.load_known(known('fail\temu_dev/telem\tbeta\n'))                       # no reason
        with self.assertRaises(SystemExit):
            ra.load_known(known('emu_geaa_stress/telem  an old suite-level row\n'))   # the pre-#343 format


HYB_TB = ('Traceback (most recent call last):\n  File "/work/tests/emu_hyb.py", line 138, in window\n'
          "    ok = call(S['OCC_occ_frame']); assert ok, 'occ_frame refused the camera'\nAssertionError: occ_frame refused the camera\n")
SIG_BASE = 'checks\temu_dev/telem\t2\njob\temu_dev/telem\tcrashes on main: fixture\toccframe refused the camera\n'.replace('occframe', 'occ_frame')


class Hardening(unittest.TestCase):
    """#359 (#343 review F1-F4): each case runs evaluate() on real log text"""

    def test_f1_the_known_crash_passes_a_different_crash_on_the_same_job_row_fails(self):
        known_crash = HEAD + line('alpha') + line('beta') + HYB_TB
        e = ev(known_crash, 1, SIG_BASE)
        self.assertEqual((e['result'], e['new']), ('WARN', []))
        other = known_crash.replace('occ_frame refused the camera', 'illegal instruction pcmpeqd (SSE2)')
        e = ev(other, 1, SIG_BASE)
        self.assertEqual(e['result'], 'FAIL')
        self.assertIn('not the known one', e['new'][0])
        self.assertEqual(ev(other, 1, 'checks\temu_dev/telem\t2\njob\temu_dev/telem\told row without a signature\n')['result'], 'WARN')   # backward compatible

    def test_f1_a_signature_row_loads_and_write_known_keeps_it(self):
        kd = ra.load_known(known(SIG_BASE))['emu_dev/telem']
        self.assertEqual(kd['sig'], 'occ_frame refused the camera')
        d = tempfile.mkdtemp()
        Path(d, 'emu_dev.telem.log').write_text(HEAD + line('alpha') + line('beta') + HYB_TB + '\n# exit 1\n', encoding='utf-8')
        out = os.path.join(d, 'k.txt')
        subprocess.run([sys.executable, str(RUN_ALL), '--from-logs', d, '--write-known', out, '--reason', 'fixture', '--sig', 'occ_frame refused the camera'],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(ra.load_known(out)['emu_dev/telem']['sig'], 'occ_frame refused the camera')
        with self.assertRaises(SystemExit):
            ra.load_known(known('job\temu_dev/telem\twhy\t\n'))                      # an empty signature field is refused

    def test_f2_a_traceback_after_the_last_check_is_a_crash_even_with_known_fails(self):
        base = 'checks\temu_dev/telem\t3\nfail\temu_dev/telem\tbeta with spaces\tred on main: fixture\n'
        crash = HEAD + line('alpha') + line('beta with spaces', False) + line('gamma') + 'Traceback (most recent call last):\nKeyError: x\n'
        e = ev(crash, 1, base, verdict='rc')                                           # same count, rc != 0 (the known FAIL alone would explain it)
        self.assertEqual(e['result'], 'FAIL')
        self.assertIn('Traceback after the last check', e['new'][0])
        self.assertEqual(ev(KNOWN_FAIL, 1, base, verdict='rc')['result'], 'WARN')       # no traceback: still a named WARN
        printed_then_continued = HEAD + line('alpha') + 'Traceback (most recent call last):\nKeyError: x\n' + line('beta with spaces', False) + line('gamma')
        self.assertEqual(ev(printed_then_continued, 1, base, verdict='rc')['result'], 'WARN')   # a traceback BEFORE the last check is not a crash

    def test_f3_an_added_check_cannot_mask_a_vanished_one(self):
        masked = HEAD + line('alpha') + line('beta') + line('delta') + 'ALL OK\n'        # gamma vanished, delta is new: same count
        base = 'checks\temu_dev/telem\t3\n'
        self.assertEqual(ev(masked, 0, base)['result'], 'PASS', 'same count is all the baseline can see')
        more = HEAD + line('alpha') + line('beta') + line('gamma') + line('delta') + 'ALL OK\n'
        e = ev(more, 0, base)
        self.assertEqual(e['result'], 'FAIL')
        self.assertIn('MORE checks than the baseline: 4 > 3', e['new'][0])
        self.assertEqual(ev(more, 0, 'checks\temu_dev/telem\t4\n')['result'], 'PASS')      # after --write-known records 4
        # a vanished known-FAIL check is named
        gone = HEAD + line('alpha') + line('gamma') + line('delta') + 'ALL OK\n'
        e = ev(gone, 0, BASELINE)
        self.assertEqual(e['fixed'], ['fail beta with spaces (check no longer printed)'])

    def test_f4_zero_indent_and_bare_word_lines_are_not_parsed_and_fail_closed(self):
        self.assertEqual(ra.parse_checks('switch: the page flips  OK\n'), [])                        # zero indent: not a check line
        self.assertEqual(ra.parse_checks('  the OK page is shown  FAIL\n'), [('the', True)])         # name ends at the first bare OK / FAIL word
        out = HEAD + line('alpha') + 'switch: the page flips  FAIL\nFAILED (1)\n'                   # emu_ovfmt style: the FAIL is on a zero-indent line
        e = ra.evaluate('allok', 1, out, {'count': 1, 'fails': {}, 'job': None})
        self.assertEqual(e['result'], 'FAIL')
        self.assertTrue(e['new'][0].startswith('CRASH exit 1 with no failing check'), e['new'])


class CommandLine(unittest.TestCase):
    """the exit status of `run_all.py --from-logs DIR --known FILE`: 0 for PASS / WARN, 1 for a FAIL"""

    def run_logs(self, log, base, exit_line):
        d = tempfile.mkdtemp()
        Path(d, 'emu_dev.telem.log').write_text(log + exit_line, encoding='utf-8')
        r = subprocess.run([sys.executable, str(RUN_ALL), '--from-logs', d, '--known', known(base)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
        return r.returncode, r.stdout

    def test_exit_codes(self):
        rc, out = self.run_logs(KNOWN_FAIL, BASELINE, '\n# exit 1\n')
        self.assertEqual(rc, 0, out)
        self.assertIn('WARN known: beta with spaces  [red on main: fixture]', out)
        self.assertIn('3 checks (baseline 3), 1 known FAIL, 0 NEW', out)
        crash = HEAD + line('alpha') + 'Traceback (most recent call last):\nKeyError: occ_gone\n'
        rc, out = self.run_logs(crash, BASELINE, '\n# exit 1\n')
        self.assertEqual(rc, 1, out)
        self.assertIn('CRASH no verdict line', out)
        rc, out = self.run_logs(GOOD, BASELINE, '\n# exit timeout\n')
        self.assertEqual(rc, 1, out)
        rc, out = self.run_logs(GOOD, 'checks\temu_dev/telem\t4\n', '\n# exit 0\n')
        self.assertEqual(rc, 1, out)
        self.assertIn('FEWER checks than the baseline: 3 < 4', out)

    def test_an_older_run_has_its_exit_in_summary_txt(self):
        d = tempfile.mkdtemp()
        Path(d, 'emu_dev.telem.log').write_text(KNOWN_FAIL, encoding='utf-8')
        Path(d, 'summary.txt').write_text('suite      flavour  result    seconds  note\nemu_dev    telem    FAIL          1.0  exit 1\n', encoding='utf-8')
        r = subprocess.run([sys.executable, str(RUN_ALL), '--from-logs', d, '--known', known(BASELINE)], stdout=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_write_known_records_the_run_and_demands_a_reason_for_a_new_fail(self):
        d = tempfile.mkdtemp()
        Path(d, 'emu_dev.telem.log').write_text(KNOWN_FAIL + '\n# exit 1\n', encoding='utf-8')
        out = os.path.join(d, 'k.txt')
        cmd = [sys.executable, str(RUN_ALL), '--from-logs', d, '--write-known', out]
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('needs --reason', r.stdout)
        r = subprocess.run(cmd + ['--reason', 'fixture red'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertEqual(r.returncode, 1, r.stdout)                     # the suite FAILs (no --known): the file is still written
        self.assertEqual(ra.load_known(out), {'emu_dev/telem': {'count': 3, 'fails': {'beta with spaces': 'fixture red'}, 'job': None, 'sig': None}})
        r = subprocess.run([sys.executable, str(RUN_ALL), '--from-logs', d, '--known', out], stdout=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(r.returncode, 0, r.stdout)


class Baseline(unittest.TestCase):
    def test_the_checked_in_file_parses_and_names_real_jobs(self):
        kd = ra.load_known(str(ROOT / 'tests' / 'known_failures.txt'))
        jobs = {'check_isa'} | set(ra.FAST_JOBS) | {'emu_' + n for n in ra.SUITES}
        for key, e in kd.items():
            name, _, fl = key.partition('/')
            self.assertIn(name, jobs, key)
            self.assertIn(fl, (ra.REL, ra.TEL, ra.STU, ra.PT, ra.PA, '-'), key)
            self.assertTrue(e['count'] or e['job'], '%s: a failing row needs the suite\'s checks row' % key)


class Touched(unittest.TestCase):
    def test_a_touched_script_selects_every_job_that_runs_it(self):
        self.assertEqual(ra.script_of('contrast'), 'gpu')
        w = ra.wanted_jobs({'gpu'}, [])
        self.assertTrue({'gpu', 'contrast', 'seambudget', 'seammodel', 'wcread', 'seamtime'} <= w, w)
        self.assertNotIn('shots', w)
        self.assertIn('wcreadshots', ra.wanted_jobs({'shots'}, []))
        self.assertEqual(ra.wanted_jobs(set(), ['docs/PROCESS.md', 'tests/run_all.py']), set())

    def test_isa_and_the_fast_jobs_follow_product_and_their_own_files(self):
        self.assertEqual(ra.wanted_jobs(set(), ['src/gov.c']), {'isa', 'test_uc_prof64', 'test_uc_wcread'})
        self.assertEqual(ra.wanted_jobs(set(), ['tests/uc_prof64.py']), {'test_uc_prof64', 'test_uc_wcread'})
        self.assertEqual(ra.wanted_jobs(set(), ['tools/check_isa.py']), {'isa'})


if __name__ == '__main__':
    unittest.main()
