"""#529 (#487 S4): the fit check prices the restore from measured walls, checks every command against its own per-call --budget, and a job deploy step is capped.
Fixture TSV / jsonl ledgers in a temp agent dir (HW_AGENT_DIR); no console, no lease."""
import json
import re
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
import hw
import img319_job as IJ


def split(text):
    cmds, cur = [], []
    for x in text.split():
        if x == ';;':
            if cur: cmds.append(cur); cur = []
        else: cur.append(x)
    if cur: cmds.append(cur)
    return cmds


def cmd_at(c):
    i = 0
    while i < len(c) - 1 and c[i].startswith('--'): i += 2 if c[i] in hw.VALUE_FLAGS else 1
    return i


class Base(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup)
        s.ag = Path(s.tmp.name) / 'agent'; s.ag.mkdir(); (s.ag / 'hw_log.jsonl').write_text('')
        old = os.environ.get('HW_AGENT_DIR'); os.environ['HW_AGENT_DIR'] = str(s.ag)
        s.addCleanup(lambda: os.environ.pop('HW_AGENT_DIR') if old is None else os.environ.__setitem__('HW_AGENT_DIR', old))


class RestorePrice(Base):
    OLD = 620.0

    def steps(s, walls, rc='0', word='restore'):
        (s.ag / 'step_wall.tsv').write_text(''.join('hk-%d\t\t3\t%s\tabc\t%s\t%.1f\t2026-12-07T10:00:00Z\n' % (i, word, rc, w) for i, w in enumerate(walls)))

    def hk(s, jobs):
        with open(s.ag / 'hw_log.jsonl', 'w') as f:
            for name, rc, sec in jobs:
                f.write(json.dumps({'t': 'x', 'kind': 'job', 'cmd': 'start', 'args': {'job': name}}) + '\n')
                f.write(json.dumps({'t': 'x', 'kind': 'job', 'cmd': 'end', 'args': {'job': name}, 'result': json.dumps({'rc': rc}), 'seconds': sec}) + '\n')

    def test_no_data_or_too_few_is_the_old_620_s(s):
        s.assertEqual(IJ.restore_s(hw), s.OLD)
        s.steps([150] * (IJ.RESTORE_MIN_N - 1)); s.assertEqual(IJ.restore_s(hw), s.OLD)
        s.assertIn('worst case', IJ.restore_wall_s(hw)[1])

    def test_step_rows_give_1_2_p90_or_the_largest_wall_with_a_floor_never_above_the_old_value(s):
        s.steps([100] * 20); s.assertEqual(IJ.restore_s(hw), 200.0)                      # 1.2 x 100 = 120: the 200 s floor
        s.steps([150] * 17 + [190] * 3); s.assertAlmostEqual(IJ.restore_s(hw), 228.0)   # 1.2 x p90 190
        s.steps([150] * 15 + [250] * 5); s.assertAlmostEqual(IJ.restore_s(hw), 300.0)
        s.steps([100] * 19 + [400]); s.assertEqual(IJ.restore_s(hw), 400.0)              # p90 is 100 s, but the slowest clean restore of the window was 400 s
        s.steps([150] * 15 + [900] * 5); s.assertEqual(IJ.restore_s(hw), s.OLD)
        s.steps([900] * 30 + [210] * 20); s.assertAlmostEqual(IJ.restore_s(hw), 252.0)   # only the last 20 count
        s.assertIn('1.2 x p90 210 s', IJ.restore_wall_s(hw)[1]); s.assertIn('largest clean wall 210 s', IJ.restore_wall_s(hw)[1])

    def test_failed_steps_and_other_words_are_ignored(s):
        s.steps([100] * 30, rc='1'); s.assertEqual(IJ.restore_s(hw), s.OLD)
        s.steps([100] * 30, word='ensure_build'); s.assertEqual(IJ.restore_s(hw), s.OLD)

    def test_hk_restore_jobs_are_the_fallback_ledger(s):
        jobs = [('hk-restore-%d' % i, 0, w) for i, w in enumerate([166, 166, 172, 172, 184, 202, 205, 207])] + [('hk-restore-x', 1, 493.0), ('hk-071-default', 0, 999.0), ('409-r5b', 0, 999.0)]
        s.hk(jobs); s.assertAlmostEqual(IJ.restore_s(hw), 248.4)                        # today's data: 1.2 x p90 (207 s) of the clean restores
        s.steps([300] * 6); s.assertAlmostEqual(IJ.restore_s(hw), 360.0)                     # step rows win when present

    def test_the_restore_is_reserved_only_with_restore(s):
        s.steps([210] * 10)
        rows, run, link, rest = IJ.fit_plan(hw, split('health'), None, cmd_at); s.assertEqual(rest, 0.0)
        rows, run, link, rest = IJ.fit_plan(hw, split('health'), 't261mrpta', cmd_at); s.assertAlmostEqual(rest, 252.0)


class BudgetCheck(Base):
    def walls(s, ws, size=3200000):
        (s.ag / 'deploy_wall.tsv').write_text(''.join(('2026-12-07T10:00:%02d' + chr(9) + 't%d' + chr(9) + '%d' + chr(9) + '%.1f' + chr(10)) % (i % 60, i, size, w) for i, w in enumerate(ws)))

    def test_the_exempt_commands_are_read_from_hw_py_and_pinned(s):
        own = IJ.step_deadline_cmds(hw)
        s.assertTrue({'ensure_build', 'set_good', 'to_game', 'scene-load', 'scene-prepare', 'menu_path', 'menu_ready'} <= own, own)      # (#568: the menu walks carry their own deadline)
        s.assertFalse({'wait-map', 'health', 'screenshot', 'peek', 'poke', 'menu_value', 'get', 'put'} & own, own)
        with open(hw.__file__, encoding='utf-8') as f: text = f.read()
        s.assertIn("_step_deadline(DEPLOY_WAIT * TS + 2 * MAILBOX_S + MARGIN + deploy_ready_s(), 'ensure_build')", text)     # (the source the list is derived from)

    def test_commands_with_their_own_deadline_pass_under_the_default_budget(s):
        plan = 'ensure_build tag=t409r2pta retry=true ;; sleep 12 ;; to_game map=c40 ;; set_good t291cpta ;; scene-load battle1'
        s.assertEqual(IJ.budget_problems(hw, split(plan), cmd_at), [])
        s.assertIsNone(IJ.budget_refusal(hw, split(plan), cmd_at))

    def test_a_command_without_its_own_deadline_above_its_budget_is_refused_with_the_flag(s):
        out = IJ.budget_problems(hw, split('ensure_build tag=t409r2pta ;; wait-map 200 ;; poke addr=x hex=01 ;; screenshot fetch=true'), cmd_at)
        s.assertEqual(len(out), 1, out); s.assertIn('add --budget 900 before wait-map', out[0])
        s.assertEqual(IJ.budget_problems(hw, split('--budget 900 wait-map 200'), cmd_at), [])
        s.assertEqual(IJ.budget_problems(hw, split('--budget 100 menu_ready ;; menu_path page5'), cmd_at), [])      # #568: priced above 100 s, but they carry their own deadline
        s.assertIn('split it', IJ.budget_problems(hw, split('--budget 900 wait-map 2000'), cmd_at)[0])

    def test_budget_refusal_exempts_sleep_keep_release_profile(s):
        why = IJ.budget_refusal(hw, split('wait-map 200 ;; sleep 600 ;; keep'), cmd_at)
        s.assertIsNotNone(why); s.assertIn('per-call budget', why); s.assertIn('add --budget 900 before wait-map', why)
        s.assertIsNone(IJ.budget_refusal(hw, split('--budget 900 wait-map 200 ;; sleep 600 ;; profile status ;; release'), cmd_at))

    def test_budget_refusal_uses_the_rows_it_is_given_and_never_re_prices(s):
        rows = [('wait-map 90', 1000.0)]                                                  # a snapshot price above the budget decides, not the live price (105 s)
        s.assertIsNotNone(IJ.budget_refusal(hw, split('wait-map 90'), cmd_at, rows))
        s.assertIsNone(IJ.budget_refusal(hw, split('wait-map 90'), cmd_at))


class TicketLevel(unittest.TestCase):
    """the r4b / r5b-style plan at the 3000 s ticket level (30 min + a 20 min waiver), with a restore priced from measured walls"""
    PLAN = ('ensure_build tag=t409r2pta retry=true ;; sleep 12 ;; to_game map=c40 ;; wait-map 90 ;; sleep 6 ;; poke addr=set_res_sp hex=02 ;; poke addr=telem_apply_req hex=01 ;; sleep 20 ;; health '
            ';; screenshot fetch=true ;; health ;; peek addr=g_rtt_count ;; screenshot fetch=true ;; health ;; screenshot fetch=true ;; health')

    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup)
        s.ag = Path(s.tmp.name) / 'agent'; s.ag.mkdir(); s.cfg = Path(s.tmp.name) / 'console_budget.tsv'
        old = (hw.AG, hw.BUDGET_FILE, os.environ.get('HW_AGENT_DIR'))
        def undo():
            hw.AG, hw.BUDGET_FILE = old[0], old[1]
            os.environ.pop('HW_AGENT_DIR') if old[2] is None else os.environ.__setitem__('HW_AGENT_DIR', old[2])
        s.addCleanup(undo); hw.AG = str(s.ag); hw.BUDGET_FILE = str(s.cfg); os.environ['HW_AGENT_DIR'] = str(s.ag)
        (s.ag / 'hw_log.jsonl').write_text(''); s.cfg.write_text('default\tt261mrpta\nwaiver\t409\t20\towner test\n')
        (s.ag / 'step_wall.tsv').write_text(''.join('hk-%d\t\t3\trestore\tabc\t0\t%.1f\t2026-12-07T10:00:00Z\n' % (i, w) for i, w in enumerate([166, 166, 172, 172, 184, 202, 205, 207])))

    def fit(s, text, restore=None):
        out = []; ok = IJ.fit_report(hw, split(text), restore, 409, cmd_at=cmd_at, out=out.append); return ok, out

    def test_fits_at_3000_s_with_the_restore_priced_from_history(s):
        ok, out = s.fit('--budget 900 ' + s.PLAN.replace(';; to_game', ';; --budget 900 to_game'), restore='t261mrpta')
        s.assertTrue(ok, out); s.assertTrue(out[-1].startswith('FITS'), out)
        s.assertFalse([x for x in out if 'REFUSED' in x], out)
        s.assertTrue(any(x.startswith('restore reserved at 248 s: max(1.2 x p90 207 s') for x in out), out)

    def test_r5b_plan_is_refused_for_its_150_s_budget_with_the_flag_to_add(s):
        ok, out = s.fit('--budget 150 ' + s.PLAN.replace('wait-map 90', 'wait-map 200'))
        s.assertFalse(ok, out); s.assertTrue(out[-1].startswith('REFUSED: per-call budget'), out)
        s.assertIn('add --budget 900 before wait-map', out[-1]); s.assertNotIn('before ensure_build', out[-1]); s.assertNotIn('before to_game', out[-1])
        s.assertTrue(any(x.startswith('REFUSED per-call budget') for x in out[:-1]), out)
        s.assertAlmostEqual(IJ.restore_s(hw), 248.4)

    def test_the_verdict_matches_the_printed_total_even_when_status_changes_between_reads(s):
        """status.json flips between reads (the console runs the tag, then not): one snapshot per report, so total and verdict agree"""
        plan = '--budget 900 ensure_build tag=t409r2pta ;; --budget 900 ensure_build tag=t409r2pta ;; health'
        for first in ((None), ('t409r2pta', 't409r2pta')):
            calls = []
            def flip(h, first=first, calls=calls):
                calls.append(1); return first if len(calls) % 2 else (('t409r2pta', 't409r2pta') if first is None else None)
            with mock.patch.object(IJ, 'deployed_state', flip):
                for used in range(0, 1800, 150):
                    (s.ag / 'hw_log.jsonl').write_text(json.dumps(dict(ts=1e9, kind='job', cmd='start', args=dict(job='409-a', ticket=409, cap=1800))) + '\n'
                                                       + json.dumps(dict(ts=1e9 + used, kind='job', cmd='end', args=dict(job='409-a', ticket=409), seconds=used)) + '\n')
                    ok, out = s.fit(plan)
                    m = re.search(r'= (\d+) s \(the lease', ' '.join(out)); total = float(m.group(1))
                    f = re.match(r'FITS \((\d+) s of (\d+) s\)', out[-1])
                    s.assertEqual(ok, f is not None, out)
                    if f: s.assertLessEqual(float(f.group(1)), float(f.group(2)) + 1); s.assertAlmostEqual(float(f.group(1)), total, delta=1)
                    else: s.assertTrue(out[-1].startswith('REFUSED'), out)


class DeployStepCap(unittest.TestCase):
    def test_constant_is_300_and_inside_the_deploy_wait(s):
        s.assertEqual(hw.DEPLOY_STEP_CAP_S, 300.0); s.assertLess(hw.DEPLOY_STEP_CAP_S, hw.DEPLOY_WAIT)

    def test_a_job_deploy_wait_ends_pending_at_the_cap(s):
        """the real hw._agent1 with a mailbox that never answers: the wait is cut at the cap (shrunk through TS) and ends as Pending naming the attach path"""
        seen = []
        saved = {k: getattr(hw, k) for k in ('JOB', 'DRY', 'wait_result', 'need_job', 'need', '_own_queue_wait', '_write_inbox', 'log', 'DEADLINE', 'JOB_END', 'TS', 'MAILBOX_S', 'DEPLOY_STEP_CAP_S')}
        def wr(cid, end): seen.append(end - time.time()); raise hw._Timeout()
        try:
            hw.JOB, hw.DRY, hw.DEADLINE, hw.JOB_END, hw.TS, hw.MAILBOX_S = True, None, None, None, 1.0, 5.0
            hw.wait_result, hw.need_job, hw.need, hw._own_queue_wait, hw._write_inbox, hw.log = wr, lambda *a, **k: None, lambda *a, **k: None, lambda *a, **k: None, lambda *a, **k: None, lambda *a, **k: None
            with s.assertRaises(hw.Pending) as cm: hw._agent1('deploy_net', hw.DEPLOY_WAIT, resumable=True, xbe='mod/builds/x.xbe')
            s.assertIn('ensure_build again to attach', str(cm.exception)); s.assertIn('300 s step cap', str(cm.exception))
            s.assertAlmostEqual(seen[0], 300.0, delta=2.0)                                # cut at the cap, not at the 405 s wait
            hw.JOB = False; del seen[:]                                                   # outside a job: unchanged
            with s.assertRaises(hw.Pending) as cm: hw._agent1('deploy_net', hw.DEPLOY_WAIT, resumable=True, xbe='mod/builds/x.xbe')
            s.assertAlmostEqual(seen[0], hw.DEPLOY_WAIT + 5.0, delta=2.0); s.assertNotIn('step cap', str(cm.exception))
        finally:
            for k, v in saved.items(): setattr(hw, k, v)


class OtherDeployInFlight(unittest.TestCase):
    """review MED-2: a deploy of X left in flight (cut at the step cap) must not make the next ensure_build / set_good of Y raise: they wait for it, then run"""
    XBE = 'mod/builds/tx.xbe'

    def patched(s, **kw):
        names = ('need', '_deploys', 'wait_result', '_top', '_step_deadline', '_settle_mark', '_snap', 'agent', 'log', 'DRY', 'JOB', 'DEADLINE', 'budget_config')
        saved = {k: getattr(hw, k) for k in names}
        def undo():
            for k, v in saved.items(): setattr(hw, k, v)
        s.addCleanup(undo)
        for k, v in dict(need=lambda *a, **k: None, _top=lambda: (0, None), _step_deadline=lambda *a, **k: None, _settle_mark=lambda *a, **k: None, log=lambda *a, **k: None,
                         DRY=None, JOB=True, DEADLINE=None, budget_config=lambda: ({}, None)).items(): setattr(hw, k, v)
        for k, v in kw.items(): setattr(hw, k, v)

    def test_ensure_build_of_another_tag_waits_for_the_deploy_then_goes_on(s):
        waited = []; live = [[('cX', s.XBE)]]
        class Stop(Exception): pass
        def deploys(): return live[0]
        def wr(cid, end): waited.append(cid); live[0] = []; return {'ok': True}
        def snap(*a, **k): raise Stop()                                              # the deploy of Y itself starts after this point: reaching it is the proof
        s.patched(_deploys=deploys, wait_result=wr, _snap=snap)
        with s.assertRaises(Stop): hw.ensure_build('ty')
        s.assertEqual(waited, ['cX'])

    def test_ensure_build_of_another_tag_is_pending_when_the_deploy_outlasts_the_wait(s):
        def wr(cid, end): raise hw._Timeout()
        s.patched(_deploys=lambda: [('cX', s.XBE)], wait_result=wr)
        with s.assertRaises(hw.Pending) as cm: hw.ensure_build('ty')
        s.assertIn('still deploying', str(cm.exception)); s.assertIn('ensure_build ty again', str(cm.exception))

    def test_set_good_waits_for_the_deploy_before_it_sends(s):
        order = []; saved_isfile = os.path.isfile
        s.patched(_deploys=lambda: [('cX', s.XBE)], wait_result=lambda cid, end: order.append('wait') or {'ok': True}, agent=lambda *a, **k: order.append('send') or {'ok': 1})
        os.path.isfile = lambda p: True; s.addCleanup(lambda: setattr(os.path, 'isfile', saved_isfile))
        hw.set_good('tgood'); s.assertEqual(order, ['wait', 'send'])


if __name__ == '__main__':
    unittest.main()
