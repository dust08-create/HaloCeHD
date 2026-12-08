#!/usr/bin/env python3
"""test_boot_detect_580.py - #580 (S10 of #527): after a launch ('X') the agent ends its wait on the NEW boot's first pong (tools/xbox_agent.py
await_new_boot / is_new_boot), not on 2 s of silence. A scripted pong stream goes through the real detection with a fake clock: the pong list
is the only thing replaced (it is the console), never the decision. Plain unittest, no console."""
import os, sys, tempfile, unittest
from unittest import mock
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
with mock.patch.dict(os.environ, {'HW_AGENT_DIR': tempfile.mkdtemp(prefix='bd580_'), 'HW_AGENT_PORT': '0'}):
    import xbox_agent as ag

OLD = {'build': 't1', 'boot': None, 'presents': 5000}


def pg(build, presents, boot=None):
    return {'build': build, 'presents': presents, 'boot': boot, 'map': 'ui'}


class Console:
    """a scripted console on a fake clock: script = [(t_from_launch, pong or None)], the pong a ping gets is the last entry whose time has come;
    a pong costs 0.02 s, no pong costs the whole timeout (the PC waits it out)"""
    def __init__(s, script, latency=0.02):
        s.script = sorted(script, key=lambda e: e[0]); s.t = 0.0; s.pings = []; s.latency = latency
    def clock(s): return s.t
    def sleep(s, d): s.t += d
    def ping(s): s.pings.append(s.t)
    def get_pong(s, timeout):
        cur = None
        for at, p in s.script:
            if at <= s.t: cur = p
        if cur is None: s.t += timeout; return None
        s.t += s.latency; return cur
    def run(s, base=OLD, cap=15.0):
        return ag.await_new_boot(base, cap, s.ping, s.get_pong, clock=s.clock, sleep=s.sleep)


class Detect(unittest.TestCase):
    def test_new_boot_seen_within_a_second_of_pongs_after_the_presents_reset(s):
        # old build answers, goes silent 0.5 s, the new boot answers from 7.0 s with presents back near 0
        c = Console([(0.0, pg('t1', 5100)), (0.5, None), (7.0, pg('t1', 3))])
        r = c.run()
        s.assertTrue(r['booted']); s.assertEqual(r['pong']['presents'], 3)
        s.assertLess(r['after_s'], 7.0 + 0.5); s.assertGreaterEqual(r['after_s'], 7.0)

    def test_a_pong_after_the_reset_is_taken_on_the_first_ping_that_gets_it(s):
        c = Console([(0.0, pg('t1', 20))])                                  # already restarted: presents below the pre-launch 5000
        r = c.run(); s.assertTrue(r['booted']); s.assertEqual(r['pings'], 1); s.assertLess(r['after_s'], 1.0)

    def test_a_new_build_tag_is_a_new_boot_even_with_presents_above(s):
        r = Console([(2.0, pg('t2', 9000))]).run(); s.assertTrue(r['booted']); s.assertEqual(r['pong']['build'], 't2')

    def test_a_changed_boot_id_is_a_new_boot(s):
        base = dict(OLD, boot=0xA1)
        s.assertTrue(Console([(0.0, pg('t1', 6000, boot=0xB2))]).run(base)['booted'])
        s.assertFalse(Console([(0.0, pg('t1', 6000, boot=0xA1))]).run(base, cap=2.0)['booted'])

    def test_an_old_build_still_answering_is_not_the_new_boot(s):
        # the old build never goes away: same tag, presents rising from the pre-launch value
        c = Console([(0.0, pg('t1', 5100)), (1.0, pg('t1', 5400)), (3.0, pg('t1', 5900))])
        r = c.run(cap=5.0)
        s.assertFalse(r['booted']); s.assertIsNone(r['pong'])

    def test_a_late_old_pong_then_the_new_boot(s):
        c = Console([(0.0, pg('t1', 5200)), (1.0, None), (4.0, pg('t1', 40))])
        r = c.run(); s.assertTrue(r['booted']); s.assertGreaterEqual(r['after_s'], 4.0)

    def test_no_pre_launch_pong_needs_a_missed_ping_first(s):
        base = {'build': None, 'boot': None, 'presents': None}
        s.assertFalse(Console([(0.0, pg('t1', 90))]).run(base, cap=1.0)['booted'])            # an answering console that was never silent
        r = Console([(0.0, None), (3.0, pg('t1', 90))]).run(base); s.assertTrue(r['booted'])

    def test_a_console_that_never_answers_ends_at_the_cap(s):
        c = Console([]); r = c.run(cap=15.0)
        s.assertFalse(r['booted']); s.assertGreaterEqual(r['after_s'], 15.0); s.assertLess(r['after_s'], 15.0 + 0.3)

    def test_pings_go_out_every_quarter_second(s):
        c = Console([(0.0, pg('t1', 5100)), (0.5, None), (3.0, pg('t1', 1))]); c.run()
        gaps = [round(b - a, 2) for a, b in zip(c.pings, c.pings[1:])]
        s.assertEqual(ag.BOOT_PING_S, 0.25); s.assertGreater(len(gaps), 8)
        s.assertTrue(all(abs(g - 0.25) < 0.011 for g in gaps), gaps)

    def test_pongless_dict_is_never_a_boot(s):
        s.assertFalse(ag.is_new_boot({'map': 'ui'}, OLD, True))


if __name__ == '__main__':
    unittest.main()
