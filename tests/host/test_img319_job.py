#!/usr/bin/env python3
"""#319: img319_job.py outcome rule on a fake hw (no console): clean, loop at a relaunch, death after the menu, PTE fail."""
import json, os, sys, tempfile, types, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools', 'measure')); sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
import img319_job as J


class HwError(Exception): pass


def fake(relaunch=None, alive=True, build='t319a'):
    hw = types.SimpleNamespace(HwError=HwError)
    calls = {'n': 0}
    def relaunch_():
        calls['n'] += 1
        if relaunch and calls['n'] == relaunch: raise HwError('relaunch dev.xbe: the console did not come back on the title within 90 s')
        return {'relaunched': 'dev.xbe'}
    hw.relaunch = relaunch_
    hw.health = lambda: {'health': 'alive' if alive else 'silent', 'pong': {'build': build, 'presents': 1}}
    return hw


class PTE:
    def __init__(s, rc=0): s.rc = rc
    @staticmethod
    def image_end(m): return int(m['image_end'])
    def run(s, hw, tag, end, proof=False): return s.rc
    @staticmethod
    def wait_healthy(hw, tag, timeout=0): return {}


class T(unittest.TestCase):
    def setUp(s):
        d = tempfile.mkdtemp(); os.makedirs(os.path.join(d, 'builds'))
        with open(os.path.join(d, 'builds', 't319a.json'), 'w') as f: json.dump({'image_end': 0x46F000}, f)
        p = mock.patch.dict(os.environ, {'HW_DATA_DIR': d}); p.start(); s.addCleanup(p.stop)
        q = mock.patch.object(J.time, 'sleep'); q.start(); s.addCleanup(q.stop)

    def test_clean(s):
        s.assertEqual(J.one_image(fake(), PTE(), 't319a', 3, lambda m: None), (3, None))
        s.assertEqual(J.outcome('t319a', 3, 3), 'OUTCOME t319a CLEAN 3/3 cold relaunches')

    def test_loop_at_second_relaunch_warns_power_cycle(s):
        done, why = J.one_image(fake(relaunch=2), PTE(), 't319a', 3, lambda m: None)
        s.assertEqual(done, 1); s.assertIn('did not come back', why)
        o = J.outcome('t319a', 3, done, why); s.assertIn('relaunch 2 of 3', o); s.assertIn('OWNER POWER CYCLE NEEDED', o)

    def test_death_after_the_menu_is_a_loop(s):
        done, why = J.one_image(fake(alive=False), PTE(), 't319a', 2, lambda m: None)
        s.assertEqual(done, 0); s.assertIn('not alive', why)

    def test_wrong_build_after_the_menu_is_a_loop(s):
        s.assertEqual(J.one_image(fake(build='good'), PTE(), 't319a', 1, lambda m: None)[0], 0)

    def test_pte_failure_stops_before_any_relaunch(s):
        s.assertEqual(J.one_image(fake(), PTE(1), 't319a', 3, lambda m: None)[0], 0)


if __name__ == '__main__': unittest.main()
