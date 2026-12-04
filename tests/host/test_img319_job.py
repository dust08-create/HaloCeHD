#!/usr/bin/env python3
"""#319: img319_job.py outcome rule on a fake hw (no console): clean, loop (no response), tag mismatch (alive, other tag: no power cycle), PTE fail."""
import json, os, sys, tempfile, types, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools', 'measure')); sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
import img319_job as J
import deploy_safety as DS
import struct


def flg(cur, bad, state=1):                                    # the 100 B record src/dev/hang.c writes; 12-02 17:17: cur dev.xbe|t261mrpta state 1, bad dev.xbe|t315
    return struct.pack('<II40s40sIII', DS.BG_MAGIC, state, cur.encode(), bad.encode(), 4, 5, 5)


class HwError(Exception): pass


def fake(relaunch=None, alive=True, build=None, die_after_menu=False, dev='t261mrpta', running=None, promote=True, rec=None):
    rec = rec or flg('dev.xbe|t261mrpta', 'dev.xbe|t183pta')
    hw = types.SimpleNamespace(HwError=HwError, DEPLOY_WAIT=1, _VPAD=[], deploys=[])
    st = {'n': 0, 'pres': 0, 'dead': False, 'dev': dev, 'run': running or dev}
    hw.st = st
    def agent(cmd, wait, **kw):                                   # the console: deploy_net uploads, launches and (promote=True) writes dev.xbe
        hw.deploys.append((cmd, kw)); tag = os.path.basename(kw['xbe'])[:-4]
        st['run'] = tag
        if promote: st['dev'] = tag
        return {'steps': ['upload', 'launch test.xbe', 'promote dev.xbe']}
    hw.agent = agent; hw.reset_build = lambda: st['dev']
    hw.known_bad_refusal = lambda tag: DS.known_bad_problem(DS.parse_boot_flg(rec), tag)     # the console's record file; the verdict is the real deploy_safety's
    def relaunch_():
        st['n'] += 1; st['dead'] = False; st['run'] = st['dev']   # a relaunch boots whatever dev.xbe is
        if relaunch and st['n'] == relaunch: raise HwError('relaunch dev.xbe: the console did not come back on the title within 90 s')
        return {'relaunched': 'dev.xbe'}
    def health():
        if not alive or st['dead']: return {'health': 'silent'}
        st['pres'] += 100
        return {'health': 'alive', 'pong': {'build': build or st['run'], 'presents': st['pres']}}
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
        for t in ('t315', 't319f'):
            with open(os.path.join(d, 'builds', t + '.json'), 'w') as f: json.dump({'tag': t, 'image_end': 0x472000}, f)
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

    def test_319b_already_running_test_image_is_still_deployed_and_promoted_so_relaunch_boots_it(s):
        hw = fake(running='t319a', dev='t261mrpta')               # 319-b: the tag runs as RAM test.xbe, dev.xbe on D: is the default
        s.assertEqual(s.run_(hw), (3, None, None))
        s.assertEqual([c for c, _ in hw.deploys], ['deploy_net']); s.assertTrue(hw.deploys[0][1]['image_range_proof']); s.assertEqual(hw.deploys[0][1]['xbe'], 'mod/builds/t319a.xbe')
        s.assertEqual(hw.st['dev'], 't319a')

    def test_unpromoted_deploy_stops_before_any_relaunch_without_a_power_cycle_warning(s):
        hw = fake(promote=False)
        done, why, kind = s.run_(hw); s.assertEqual((done, kind, hw.st['n']), (0, 'pte', 0)); s.assertIn('NOT PROMOTED', why)
        s.assertNotIn('POWER CYCLE NEEDED **', J.outcome('t319a', 3, done, why, kind))

    def test_319d_redeploy_of_a_struck_out_tag_is_refused_before_the_upload(s):     # 12-02: dev.xbe|t315 struck out; 12-04 t315 deployed again, dev.xbe fell back to good.xbe
        hw = fake(rec=flg('dev.xbe|t261mrpta', 'dev.xbe|t315'))
        done, why, kind = s.run_(hw, tag='t315'); s.assertEqual((done, kind, hw.deploys, hw.st['n']), (0, 'pte', [], 0)); s.assertIn('known bad', why); s.assertIn('NEW tag', why)
        s.assertEqual(s.run_(hw, tag='t319f')[0], 3)                                # another tag: deployed, 3 relaunches

    def test_pte_failure_is_not_a_power_cycle(s):
        done, why, kind = s.run_(fake(), pte=PTE(1)); s.assertEqual((done, kind), (0, 'pte'))
        s.assertNotIn('OWNER POWER CYCLE NEEDED **', J.outcome('t319a', 3, done, why, kind))


if __name__ == '__main__': unittest.main()
