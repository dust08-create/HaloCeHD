#!/usr/bin/env python3
"""test_deploy_boots.py - #311: the boot counting of a deploy (tools/xbox_agent.py BootLog / boot_summary) and its reading in tools/hw.py (deploy_boots).
Plain unittest, no console. The real deploy_net against a fake console that boot-loops is in tests/host/test_deploy_safety.py (test_a_boot_loop_*);
here the pure parts, fed with the numbers of the 12-02 incident (job 305-k: 'back as t261mrpta after 69 s', 6 IN GAME / 10 silent events in agent.log)."""
import os, re, sys, tempfile, unittest
from unittest import mock
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
with mock.patch.dict(os.environ, {'HW_AGENT_DIR': tempfile.mkdtemp(prefix='db311_'), 'HW_AGENT_PORT': '0'}):
    import xbox_agent as ag
import hw


def pong(build, presents, boot=None):
    p = {'build': build, 'presents': presents, 'map': 'ui'}
    if boot is not None: p['boot'] = boot
    return p


class Rows(unittest.TestCase):
    def mk(s):
        lines = []; t = [100.0]
        def clock(): t[0] += 1.0; return t[0]
        return ag.BootLog(lines.append, clock), lines

    def test_presents_going_backwards_is_a_new_boot_and_a_line_names_it(s):
        b, lines = s.mk(); mk = b.mark()
        for pr in (10, 70, 130): b.pong(pong('t261mrpta', pr), '169.254.77.20')     # one boot answering three times: one row
        for pr in (12, 64): b.pong(pong('t261mrpta', pr), '169.254.77.20')          # restarted: second row
        b.pong(pong('t261mrpta', 5), '192.168.12.130')                             # and a third
        rows, flaps = b.since(mk)
        s.assertEqual([(r['n'], r['presents'], r['pongs']) for r in rows], [(1, 130, 3), (2, 64, 2), (3, 5, 1)])
        s.assertEqual(len(lines), 3); s.assertRegex(lines[0], r'^BOOT #1 build=t261mrpta boot=- presents=10 at \d\d:\d\d:\d\d ip=169\.254\.77\.20$')
        s.assertRegex(lines[2], r'^BOOT #3 build=t261mrpta boot=- presents=5 at \d\d:\d\d:\d\d ip=192\.168\.12\.130$')

    def test_a_boot_id_decides_when_the_pong_has_one(s):
        b, lines = s.mk(); b.mark()
        b.pong(pong('t1', 500, boot=0xA1), 'x'); b.pong(pong('t1', 900, boot=0xA1), 'x')       # same id, presents rising
        b.pong(pong('t1', 950, boot=0xB2), 'x')                                                # another id although presents did not fall
        s.assertEqual(len(b.rows), 2); s.assertIn('boot=000000B2', lines[1])

    def test_a_new_build_is_a_new_boot_and_a_mark_opens_a_row_whatever_came_before(s):
        b, _ = s.mk(); b.mark(); b.pong(pong('t305fpta', 3000), 'x')
        mk = b.mark(); b.pong(pong('t305fpta', 3100), 'x')                                    # same build, presents up: still the first pong after the launch mark
        b.pong(pong('t261mrpta', 40), 'x')
        rows, _ = b.since(mk); s.assertEqual([r['build'] for r in rows], ['t305fpta', 't261mrpta'])

    def test_flaps_are_counted_apart_from_boots(s):
        b, _ = s.mk(); mk = b.mark()
        for _ in range(10): b.heard()                                                         # 10 'console silent 5 s' / 'heard' events
        b.pong(pong('t261mrpta', 10), 'x'); rows, flaps = b.since(mk); s.assertEqual((len(rows), flaps), (1, 10))


class Summary(unittest.TestCase):
    def rows(s, n): return [{'n': i + 1, 'hms': '14:59:%02d' % i, 'build': 't261mrpta', 'boot': None, 'presents': 10} for i in range(n)]

    def test_the_incident_warns_on_both_counts(s):
        r = ag.boot_summary(s.rows(6), 10, 69.4)
        s.assertEqual((r['boots'], r['back_after_s'], r['flaps']), (6, 69, 10)); s.assertIn('6 boots answered after the launch (more than 2)', r['warn']); s.assertIn('back after 69 s (more than 30 s)', r['warn'])

    def test_a_normal_restore_does_not_warn(s):
        for n, t in ((1, 9.0), (2, 30.0)):                                                    # 0-9 s normally; the limits are exclusive: 2 boots and 30 s pass
            s.assertNotIn('warn', ag.boot_summary(s.rows(n), 2, t))
        s.assertIn('warn', ag.boot_summary(s.rows(3), 0, 9.0)); s.assertIn('warn', ag.boot_summary(s.rows(1), 0, 30.5))

    def test_hw_reads_the_boots_step_back(s):
        r = ag.boot_summary(s.rows(6), 10, 69.4)
        steps = [['fallback', {}], ['upload', {}], 'launch test.xbe', 'back as t261mrpta after 69 s (map ui)', ['boots', r]]      # a JSON round trip makes the tuple a list
        s.assertEqual(hw.deploy_boots(steps), r)
        s.assertIsNone(hw.deploy_boots(['sim deploy', ['promote dev.xbe', {}]])); s.assertIsNone(hw.deploy_boots(None))
        s.assertIsNone(hw.deploy_boots([['boots', 'not a dict']]))                           # an older or odd agent: no boots, no crash


if __name__ == '__main__': unittest.main()
