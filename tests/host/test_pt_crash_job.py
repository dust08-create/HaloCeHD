#!/usr/bin/env python3
"""#323: pt_crash_job.py's pass / fail rule, restore and exit codes on a fake hw (no console). The hang verdict is crash_test_job's real hang(); exit codes are literals."""
import os, subprocess, sys, tempfile, types, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools', 'measure')); sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
import pt_crash_job as J
import crash_test_job as REAL_C

NEW = 'P323 SEQ=%08X\r\nKeBugCheckEx code=00000290 p1=00000001 p2=00000002 p3=00000003 p4=00000004 caller=00403855\r\nstack words=00000020\r\n00403855 00000290\r\n'
OLD_R = 'R290 SEQ=00000001\r\nKeBugCheckEx code=00000290 p1=00000001 p2=00000002 p3=00000003 p4=00000004 caller=004FFFF0\r\nstack words=00000006\r\n'


class Verify(unittest.TestCase):
    def test_empty_folder_one_new_report_seq_1(s):
        s.assertEqual(J.verify({}, {'crash0001.txt': NEW % 1}), (True, ''))

    def test_leftover_release_report_is_ignored_and_the_p323_one_is_the_only_new_one(s):      # the 323-b situation: crash0001 = R290 SEQ 1 left by job 321-b
        s.assertEqual(J.verify({'crash0001.txt': OLD_R}, {'crash0001.txt': OLD_R, 'crash0002.txt': NEW % 2}), (True, ''))

    def test_slot_replaced_in_place_counts_as_the_new_report(s):                                # a rerun: the oldest slot is replaced, SEQ continues from the highest
        before = {'crash0001.txt': OLD_R, 'crash0002.txt': NEW % 2}
        s.assertEqual(J.verify(before, {'crash0001.txt': NEW % 3, 'crash0002.txt': NEW % 2}), (True, ''))

    def test_323c_situation_two_new_reports_with_consecutive_seqs_pass(s):                    # a record left by the earlier run (SEQ 3) + this run's (SEQ 4); before: R290 SEQ 1 and P323 SEQ 2
        before = {'crash0001.txt': OLD_R, 'crash0002.txt': NEW % 2}
        s.assertEqual(J.verify(before, {'crash0001.txt': NEW % 3, 'crash0002.txt': NEW % 4}), (True, ''))
        s.assertEqual(J.verify(before, {'crash0001.txt': NEW % 4, 'crash0002.txt': NEW % 3}), (True, ''))   # (either slot order)

    def test_two_new_reports_with_a_gap_or_a_stale_seq_fail(s):
        before = {'crash0001.txt': OLD_R, 'crash0002.txt': NEW % 2}
        s.assertFalse(J.verify(before, {'crash0001.txt': NEW % 3, 'crash0002.txt': NEW % 5})[0]); s.assertFalse(J.verify(before, {'crash0001.txt': NEW % 2 + 'x', 'crash0002.txt': NEW % 2})[0])
        s.assertFalse(J.verify({}, {'crash0001.txt': NEW % 1, 'crash0002.txt': NEW % 2, 'crash0003.txt': NEW % 3})[0])           # three is too many

    def test_nothing_new_fails(s):
        s.assertFalse(J.verify({'crash0001.txt': OLD_R}, {'crash0001.txt': OLD_R})[0])

    def test_wrong_content_fails(s):
        for bad in (NEW.replace('code=00000290', 'code=B0400076') % 1, (NEW % 1).replace('p4=00000004', 'p4=00000000'), (NEW % 1).replace('KeBugCheckEx', 'KeBugCheck'),
                    (NEW % 1).split('stack words')[0], (NEW % 1).replace('P323', 'R290'), NEW % 5):    # (the last: SEQ 5 after an empty folder, wanted 1)
            s.assertFalse(J.verify({}, {'crash0001.txt': bad})[0], bad[:70])
        s.assertFalse(J.verify({'crash0001.txt': OLD_R}, {'crash0001.txt': OLD_R, 'crash0002.txt': NEW % 1})[0])   # SEQ must continue: 2, not 1


class Fake:
    def __init__(s, back=(True, True), before=None, after=None, boom=None):
        s.log = []; s.OWNER = s.TOKEN = None; s.back = list(back); s.boom = boom
        s.before = before if before is not None else {}; s.after = after if after is not None else {'crash0001.txt': NEW % 1}
        s.pulls = 0; s.PUT_KBS = 100.0; s.MOUNT_S_PER_MB = 1.0; s.tmp = tempfile.mkdtemp()
    def data_dir(s): return HERE
    def modrel(s): return 'mod'
    def acquire(s, *a, **k): s.log.append('acquire'); return {'token': 'T'}
    def release(s, *a): s.log.append('release')
    def agent(s, cmd, *a, **k):
        s.log.append(cmd)
        if cmd == s.boom: raise RuntimeError('boom in ' + cmd)
        return {'bytes': 1, 'crc32': 2}
    def pull_crash_reports(s, d):
        texts = s.before if s.pulls == 0 else s.after; s.pulls += 1; s.log.append('pull')
        out = []
        for n, t in texts.items():
            p = os.path.join(s.tmp, '%d_%s' % (s.pulls, n))
            with open(p, 'wb') as fh: fh.write(t.encode())
            out.append({'name': n, 'local': p, 'bytes': len(t)})
        return out


class Main(unittest.TestCase):
    def run_job(s, fake, restore_rc=(0, 0, 0), argv=('t323zp',), hang=None):
        back = iter(fake.back)
        C = types.SimpleNamespace(ping_held=lambda: 't261mrpta', hang=hang or REAL_C.hang, EXIT_HANG=REAL_C.EXIT_HANG,
                                  wait_back=lambda f: {'back': 't261mrpta' if next(back) else None, 'errors': [], 'seconds': 240.0, 'latched': True},
                                  clean_after_return=lambda t: (fake.log.append('clean') or 0))
        steps = []; rcs = iter(restore_rc)
        def fake_run(cmd, **k):
            steps.append(cmd[2:]); s.assertIn('timeout', k); r = next(rcs)
            if r == 'timeout': raise subprocess.TimeoutExpired(cmd, k['timeout'])
            return types.SimpleNamespace(returncode=r, stdout='', stderr='')
        with mock.patch.object(J.os.path, 'isfile', return_value=True), mock.patch.object(J.os.path, 'getsize', return_value=1000), \
             mock.patch.object(J.subprocess, 'run', side_effect=fake_run), mock.patch.object(J.time, 'sleep'):
            rc = J.main(list(argv), hw=fake, C=C)
        return rc, steps

    RESTORE = [['--budget', '120', 'set_good', 't291cpta'], ['--budget', '300', 'ensure_build', 'tag=t261mrpta', 'retry=true'], ['--budget', '60', 'health']]

    def test_pass_exit_0_literal_restore_then_cleanup(s):
        f = Fake(); rc, steps = s.run_job(f)
        s.assertEqual(rc, 0); s.assertEqual(f.log.count('launch_net'), 2); s.assertEqual(steps, s.RESTORE); s.assertEqual(f.log[-1], 'clean')

    def test_323b_situation_passes_with_an_old_report_on_the_console(s):
        f = Fake(before={'crash0001.txt': OLD_R}, after={'crash0001.txt': OLD_R, 'crash0002.txt': NEW % 2}); rc, steps = s.run_job(f); s.assertEqual(rc, 0)

    def test_wrong_report_exit_5_and_the_restore_still_runs_all_three(s):
        rc, steps = s.run_job(Fake(after={'crash0001.txt': 'x'})); s.assertEqual(rc, 5); s.assertEqual(steps, s.RESTORE)

    def test_failed_set_good_still_runs_ensure_build_and_health_exit_6(s):
        rc, steps = s.run_job(Fake(), restore_rc=(1, 0, 0)); s.assertEqual(rc, 6); s.assertEqual(steps, s.RESTORE)

    def test_a_restore_step_that_times_out_is_bounded_and_the_next_one_runs(s):
        rc, steps = s.run_job(Fake(), restore_rc=('timeout', 0, 0)); s.assertEqual(rc, 6); s.assertEqual(len(steps), 3)

    def test_silence_after_launch_1_is_exit_3_the_real_hang_verdict_no_restore_lease_released(s):
        f = Fake(back=(False,)); rc, steps = s.run_job(f); s.assertEqual(rc, 3); s.assertEqual(steps, []); s.assertEqual(f.log.count('launch_net'), 1)
        s.assertEqual(f.log[-1], 'release'); s.assertNotIn('clean', f.log)

    def test_hang_verdict_that_raises_is_still_the_hang_path_exit_3(s):
        f = Fake(back=(False,))
        with mock.patch.object(REAL_C, 'hang', side_effect=RuntimeError('latch write failed')):
            C_hang = REAL_C.hang
            rc, steps = s.run_job(f, hang=C_hang)
        s.assertEqual(rc, 3); s.assertEqual(steps, []); s.assertEqual(f.log[-1], 'release'); s.assertNotIn('clean', f.log)

    def test_exception_at_launch_1_restores_and_releases_exit_7(s):
        f = Fake(boom='launch_net'); rc, steps = s.run_job(f); s.assertEqual(rc, 7); s.assertEqual(steps, s.RESTORE); s.assertEqual(f.log[-1], 'clean')

    def test_exception_before_anything_was_sent_releases_the_lease_without_restore_exit_7(s):
        f = Fake(); f.pull_crash_reports = lambda d: (_ for _ in ()).throw(RuntimeError('agent down'))
        rc, steps = s.run_job(f); s.assertEqual(rc, 7); s.assertEqual(steps, []); s.assertEqual(f.log, ['acquire', 'release'])

    def test_the_documented_worst_case_and_bounds(s):
        s.assertIn('about 27 min', J.__doc__)
        s.assertEqual([c[1] for c in J.RESTORE], ['120', '300', '60'])
        restore_s = sum(float(c[1]) + 30 for c in J.RESTORE); worst_s = 120 + 2 * (30 + 240) + 60 + restore_s + 300      # before-pull + upload, 2 launches, pull, restore, cleanup
        s.assertEqual(restore_s, 570); s.assertLess(worst_s, 1800)


if __name__ == '__main__': unittest.main()
