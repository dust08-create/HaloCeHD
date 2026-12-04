#!/usr/bin/env python3
"""#319: img319_job.py outcome rule on a fake hw (no console): clean, loop (no response), tag mismatch (alive, other tag: no power cycle), PTE fail."""
import json, os, sys, tempfile, types, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools', 'measure')); sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
import img319_job as J


class HwError(Exception): pass


def fake(relaunch=None, alive=True, build='t319a', die_after_menu=False):
    hw = types.SimpleNamespace(HwError=HwError)
    st = {'n': 0, 'pres': 0, 'dead': False}
    def relaunch_():
        st['n'] += 1; st['dead'] = False
        if relaunch and st['n'] == relaunch: raise HwError('relaunch dev.xbe: the console did not come back on the title within 90 s')
        return {'relaunched': 'dev.xbe'}
    def health():
        if not alive or st['dead']: return {'health': 'silent'}
        st['pres'] += 100
        return {'health': 'alive', 'pong': {'build': build, 'presents': st['pres']}}
    hw.relaunch, hw.health = relaunch_, health
    hw._pongs_advance = lambda a, b: b['presents'] > a['presents']
    if die_after_menu:                                              # alive for the first probe pair, then silent
        base = health; c = {'n': 0}
        def h2():
            c['n'] += 1
            return base() if c['n'] <= 2 else {'health': 'silent'}
        hw.health = h2
    return hw


class PTE:
    def __init__(s, rc=0): s.rc = rc
    @staticmethod
    def image_end(m): return int(m['image_end'])
    def run(s, hw, tag, end, proof=False): return s.rc


class T(unittest.TestCase):
    def setUp(s, tag='t319a'):
        d = tempfile.mkdtemp(); os.makedirs(os.path.join(d, 'builds'))
        with open(os.path.join(d, 'builds', 't319a.json'), 'w') as f: json.dump({'tag': 't319a', 'image_end': 0x46F000}, f)
        with open(os.path.join(d, 'builds', 't319x.json'), 'w') as f: json.dump({'tag': 't319x-os', 'image_end': 0x46F000}, f)
        p = mock.patch.dict(os.environ, {'HW_DATA_DIR': d}); p.start(); s.addCleanup(p.stop)
        q = mock.patch.object(J.time, 'sleep'); q.start(); s.addCleanup(q.stop)
        clk = iter(range(0, 10**6, 5)); m = mock.patch.object(J.time, 'monotonic', lambda: next(clk)); m.start(); s.addCleanup(m.stop)   # fake clock: a silent probe times out at once

    def run_(s, hw, tag='t319a', n=3, pte=None): return J.one_image(hw, pte or PTE(), tag, n, lambda m: None)

    def test_clean(s):
        s.assertEqual(s.run_(fake()), (3, None, None))
        s.assertEqual(J.outcome('t319a', 3, 3), 'OUTCOME t319a CLEAN 3/3 cold relaunches')

    def test_no_response_at_second_relaunch_is_a_loop_with_power_cycle(s):
        done, why, kind = s.run_(fake(relaunch=2))
        s.assertEqual((done, kind), (1, 'loop'))
        o = J.outcome('t319a', 3, done, why, kind); s.assertIn('relaunch 2 of 3', o); s.assertIn('OWNER POWER CYCLE NEEDED', o)

    def test_silent_after_the_menu_is_a_loop(s):
        done, why, kind = s.run_(fake(die_after_menu=True), n=2)
        s.assertEqual((done, kind), (0, 'loop')); s.assertIn('no pong', why)

    def test_319a_os_false_alarm_is_a_tag_mismatch_not_a_loop(s):      # the console reported 't319a-os' with presents 3230 on the menu
        done, why, kind = s.run_(fake(build='t319a-os'))
        s.assertEqual((done, kind), (0, 'mismatch'))
        o = J.outcome('t319a', 3, done, why, kind)
        s.assertIn('TAG MISMATCH', o); s.assertNotIn('POWER CYCLE NEEDED', o.replace('NO power cycle needed', '')); s.assertIn("'t319a-os'", o)

    def test_deploy_wait_failure_on_an_alive_other_tag_is_a_mismatch(s):
        class P(PTE):
            def run(s2, hw, tag, end, proof=False): raise HwError('no healthy advancing pong from t319a within 180 s')
        done, why, kind = s.run_(fake(build='t319a-os'), pte=P()); s.assertEqual(kind, 'mismatch')
        done, why, kind = s.run_(fake(alive=False), pte=P()); s.assertEqual(kind, 'loop')

    def test_sidecar_tag_that_is_not_the_name_is_refused_before_the_console(s):
        done, why, kind = s.run_(fake(), tag='t319x'); s.assertEqual((done, kind), (0, 'mismatch')); s.assertIn('t319x-os', why)

    def test_pte_failure_is_not_a_power_cycle(s):
        done, why, kind = s.run_(fake(), pte=PTE(1)); s.assertEqual((done, kind), (0, 'pte'))
        s.assertNotIn('OWNER POWER CYCLE NEEDED **', J.outcome('t319a', 3, done, why, kind))


if __name__ == '__main__': unittest.main()
