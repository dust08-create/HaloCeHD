#!/usr/bin/env python3
"""#323: pt_crash_job.py's pass / fail rule and exit codes, on a fake hw (no console): the report check, the restore order, the hang path."""
import os, sys, types, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'tools', 'measure'))
import pt_crash_job as J

OK1 = 'P323 SEQ=00000001\r\nKeBugCheckEx code=00000290 p1=00000001 p2=00000002 p3=00000003 p4=00000004 caller=004FFFF0\r\nstack words=00000006\r\n'
OK2 = OK1.replace('SEQ=00000001', 'SEQ=00000002')


class Verify(unittest.TestCase):
    def test_two_launches_want_report_one_only(s):
        s.assertEqual(J.verify({'crash0001.txt': OK1}, 2), (True, ''))
        s.assertFalse(J.verify({}, 2)[0]); s.assertFalse(J.verify({'crash0001.txt': OK1, 'crash0002.txt': OK2}, 2)[0])

    def test_three_launches_want_both_slots(s):
        s.assertEqual(J.verify({'crash0001.txt': OK1, 'crash0002.txt': OK2}, 3), (True, ''))
        s.assertFalse(J.verify({'crash0001.txt': OK1}, 3)[0])

    def test_wrong_content_fails(s):
        for bad in (OK1.replace('code=00000290', 'code=B0400076'), OK1.replace('p4=00000004', 'p4=00000000'), OK1.replace('SEQ=00000001', 'SEQ=00000002'),
                    OK1.replace('KeBugCheckEx', 'KeBugCheck'), OK1.split('stack words')[0], 'R290 ' + OK1[5:]):
            s.assertFalse(J.verify({'crash0001.txt': bad}, 2)[0], bad[:60])


class Fake:
    def __init__(s, back=True, texts=None):
        s.log = []; s.OWNER = s.TOKEN = None; s.back = back; s.texts = texts if texts is not None else {'crash0001.txt': OK1}
        s.PUT_KBS = 100.0; s.MOUNT_S_PER_MB = 1.0
    def data_dir(s): return os.path.dirname(os.path.abspath(__file__))
    def modrel(s): return 'mod'
    def acquire(s, *a, **k): return {'token': 'T'}
    def release(s, *a): s.log.append('release')
    def agent(s, cmd, *a, **k): s.log.append(cmd); return {'bytes': 1, 'crc32': 2}
    def pull_crash_reports(s, d):
        out = []
        for n, t in s.texts.items():
            p = os.path.join(os.environ['PTJ_TMP'], n); open(p, 'wb').write(t.encode()); out.append({'name': n, 'local': p, 'bytes': len(t)})
        return out


class Main(unittest.TestCase):
    def run_job(s, fake, argv=('t323zp',), restore_ok=True):
        import tempfile
        d = tempfile.mkdtemp(); os.environ['PTJ_TMP'] = d
        C = types.SimpleNamespace(ping_held=lambda: 't261mrpta', wait_back=lambda f: {'back': 't261mrpta' if fake.back else None, 'errors': []},
                                  hang=lambda res: 3, clean_after_return=lambda t: (fake.log.append('clean') or 0))
        steps = []
        def fake_run(cmd, **k):
            steps.append(cmd[2:]); return types.SimpleNamespace(returncode=0 if restore_ok else 1, stdout='', stderr='')
        with mock.patch.object(J.os.path, 'isfile', return_value=True), mock.patch.object(J.os.path, 'getsize', return_value=1000), \
             mock.patch.object(J.subprocess, 'run', side_effect=fake_run), mock.patch.object(J.time, 'sleep'):
            rc = J.main(list(argv), hw=fake, C=C)
        return rc, steps

    def test_pass_runs_the_standing_restore_in_order_then_cleans(s):
        f = Fake(); rc, steps = s.run_job(f)
        s.assertEqual(rc, 0); s.assertEqual(f.log.count('launch_net'), 2)
        s.assertEqual(steps, [list(c) for c in J.RESTORE]); s.assertEqual(J.RESTORE[0][-2:], ('set_good', 't291cpta')); s.assertEqual(f.log[-1], 'clean')

    def test_wrong_report_is_exit_5_but_still_restores(s):
        rc, steps = s.run_job(Fake(texts={'crash0001.txt': 'x'})); s.assertEqual(rc, 5); s.assertEqual(len(steps), 3)

    def test_failed_restore_is_exit_6(s):
        rc, steps = s.run_job(Fake(), restore_ok=False); s.assertEqual(rc, 6); s.assertEqual(len(steps), 1)

    def test_silence_is_a_hang_exit_3_with_no_restore(s):
        f = Fake(back=False); rc, steps = s.run_job(f); s.assertEqual(rc, 3); s.assertEqual(steps, []); s.assertIn('release', f.log); s.assertNotIn('clean', f.log)


if __name__ == '__main__': unittest.main()
