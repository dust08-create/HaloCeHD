"""#439: a console link drop must not end a job on an idempotent read. hw.agent() against the hw Sim, on a virtual clock (no wall-clock dependence):
a peek and a get lost to a drop that recovers within LINK_BOUND_S are sent again (logged); a drop longer than the bound fails; a poke / press during a
drop is sent once and keeps the "outcome unknown" stop; the fit check carries the retry allowance."""
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
import hw
import img319_job as IJ
sys.path.insert(0, str(ROOT / 'tests' / 'host'))
from test_menu_ready_425 import VirtualClock


class Drop(unittest.TestCase):
    def setUp(s):
        s.old = (hw.DRY, hw.TS, hw.MAILBOX_S, hw.STALL_S, hw.time, hw.AGENT_RETRIES[:])
        hw.time = VirtualClock(); hw.TS, hw.MAILBOX_S, hw.STALL_S = 0.002, 0.01, 0.05
        del hw.AGENT_RETRIES[:]
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.cleanup)
        s.m = hw.Sim('menu', 'ui'); s.m.proj = s.tmp.name; hw.DRY = s.m
        s.m.files['big.bin'] = bytes(range(256)) * 40
        s.err = io.StringIO()

    def cleanup(s):
        hw.DRY, hw.TS, hw.MAILBOX_S, hw.STALL_S, hw.time = s.old[:5]; hw.AGENT_RETRIES[:] = s.old[5]; s.tmp.cleanup()

    def sent(s, cmd): return [c for c in s.m.log if c['cmd'] == cmd]

    def run_cmd(s, fn, *a, **k):
        with redirect_stderr(s.err): return fn(*a, **k)

    def test_peek_lost_to_a_drop_is_sent_again_when_the_link_is_back(s):
        s.m.link_drop = ('timeout', 5.0)                                   # no result: Unknown; back after 5 console s
        r = s.run_cmd(hw.agent, 'peek', 10, addr=hex(s.m.GT), len=4)
        s.assertEqual(len(r['hex']), 8); s.assertEqual(len(s.sent('peek')), 2)
        s.assertEqual([e['outcome'] for e in hw.AGENT_RETRIES], ['resent'])
        s.assertIn('link drop on peek', s.err.getvalue()); s.assertIn('sent again', s.err.getvalue())

    def test_peek_noreply_after_its_own_retries_is_sent_again(s):
        s.m.link_drop = ('noreply', 5.0)
        r = s.run_cmd(hw._peek, s.m.GT, 4)
        s.assertEqual(len(r), 4); s.assertGreater(len(s.sent('peek')), 3)    # 1 + 2 immediate retries lost, then the link resend
        s.assertEqual([e['outcome'] for e in hw.AGENT_RETRIES], ['resent'])

    def test_get_that_stopped_part_way_is_fetched_again(s):
        s.m.link_drop = ('timeout', 4.0)
        r = s.run_cmd(hw.agent, 'get', 30, name='big.bin', local='mod/telemetry/big.bin', limit=20)
        s.assertEqual(r['bytes'], 10240); s.assertEqual(len(s.sent('get')), 2)
        s.assertTrue(os.path.isfile(os.path.join(s.tmp.name, 'mod', 'telemetry', 'big.bin')))
        s.assertEqual([e['outcome'] for e in hw.AGENT_RETRIES], ['resent'])

    def test_a_drop_longer_than_the_bound_fails_and_says_so(s):
        s.m.link_drop = ('timeout', hw.LINK_BOUND_S * 3)
        with s.assertRaises(hw.Unknown): s.run_cmd(hw.agent, 'peek', 10, addr=hex(s.m.GT), len=4)
        s.assertEqual(len(s.sent('peek')), 1)                              # never sent again into a silent link
        s.assertEqual([e['outcome'] for e in hw.AGENT_RETRIES], ['still-down']); s.assertIn('NOT resent', s.err.getvalue())

    def test_a_poke_during_a_drop_is_sent_once_and_keeps_the_unknown_stop(s):
        s.m.link_drop = ('timeout', 5.0)
        with s.assertRaises(hw.Unknown) as e: s.run_cmd(hw.agent, 'poke', 10, addr=hex(s.m.GT), hex='01')
        s.assertIn('Do NOT re-run blindly', str(e.exception)); s.assertEqual(len(s.sent('poke')), 1); s.assertEqual(hw.AGENT_RETRIES, [])

    def test_a_press_during_a_drop_is_not_resent(s):
        s.m.link_drop, s.m.link_drop_on = ('timeout', 5.0), ('poke', 'cpoke')       # the drop starts under the press's pad write (the reads before it get through)
        with s.assertRaises(hw.Unknown): s.run_cmd(hw.press, 'A')
        s.assertEqual(len(s.sent('poke')) + len(s.sent('cpoke')), 1); s.assertEqual(hw.AGENT_RETRIES, [])

    def test_resends_are_bounded(s):
        s.m.link_drop = ('timeout', 0.0)
        real = s.m.cmd; n = [0]
        def lossy(c):                                                         # the link comes back at once but every reply is lost: not a drop, a dead read
            n[0] += 1; return {'ok': False, 'timeout': True, 'error': 'no result'}
        s.m.cmd = lossy
        with s.assertRaises(hw.Unknown): s.run_cmd(hw.agent, 'dir', 10, path='')
        s.assertEqual(n[0], 1 + hw.LINK_RETRIES)

    def test_the_fit_check_counts_the_retry_allowance(s):
        c = lambda *l: [x.split() for x in l]
        s.assertEqual(IJ.link_allowance(hw, c('press A', 'poke x 01', 'ensure_build t1')), 0.0)       # writes are never resent: no allowance
        s.assertEqual(IJ.link_allowance(hw, c('peek x')), IJ.LINK_ALLOWANCE_S)
        s.assertEqual(IJ.link_allowance(hw, c(*['peek x'] * 9, 'get a')), IJ.LINK_ALLOWANCE_S)      # once per job (#446: was LINK_PLAN_DROPS = 2 drops)
        s.assertEqual(IJ.link_allowance(hw, [['--budget', '600', 'menu_path', 'page1']], cmd_at=lambda x: 2), IJ.LINK_ALLOWANCE_S)
        plain = IJ.command_s(hw, ['health'])
        s.assertIsNotNone(IJ.fit_problem(hw, c('health'), None, 1000.0 + plain + 1, now=1000.0))        # fits the command alone, not with a drop allowed for
        s.assertIsNone(IJ.fit_problem(hw, c('health'), None, 1000.0 + plain + IJ.LINK_ALLOWANCE_S + 1, now=1000.0))
        s.assertGreaterEqual(hw.LINK_RETRY_S, hw.LINK_BOUND_S); s.assertIn('get', hw.LINK_SAFE); s.assertNotIn('poke', hw.LINK_SAFE)


if __name__ == '__main__':
    unittest.main()
