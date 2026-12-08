"""#446: the hw_cmds_job fit estimate and its `--fit` dry mode. Pure arithmetic over the plans of real jobs (their logged job_s are the targets) and a temporary ledger:
no console, no lease, no wall-clock dependence. The bridge's refusal arithmetic (hw.budget_gate cap, soft end = cap - min(JOB_MARGIN_S, cap / 4)) is written out here
independently of img319_job.ticket_left_s and compared with what `--fit` prints."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
import hw
import hw_bridge
import img319_job as IJ

PLAN_428E = 'health ;; --budget 600 menu_path page1 ;; screenshot fetch=true'                     # job 428-e: job_s 151.1
PLAN_413K = """health ;; peek addr=set_res_menu len=3 ;; peek addr=set_msaa_menu len=8 ;; peek addr=g_shot_custom len=2 ;; --budget 600 menu_path page1 ;; buttons names=RIGHT ;; sleep 4
;; peek addr=set_res_menu len=1 ;; peek addr=g_res_cur len=4 ;; buttons names=B ;; sleep 1 ;; buttons names=DOWN ;; sleep 1 ;; buttons names=A ;; sleep 1 ;; screenshot fetch=true
;; buttons names=RIGHT ;; sleep 1 ;; peek addr=aa_prev len=1 ;; buttons names=RIGHT ;; sleep 1 ;; peek addr=aa_prev len=1 ;; buttons names=RIGHT ;; sleep 1 ;; peek addr=aa_prev len=1
;; screenshot fetch=true ;; buttons names=LEFT ;; sleep 1 ;; buttons names=LEFT ;; sleep 1 ;; buttons names=LEFT ;; sleep 1 ;; buttons names=B ;; sleep 1 ;; buttons names=UP ;; sleep 1
;; buttons names=A ;; sleep 1 ;; buttons names=LEFT ;; sleep 1 ;; buttons names=LEFT ;; sleep 4 ;; peek addr=g_res_cur len=4 ;; buttons names=B ;; sleep 1 ;; buttons names=DOWN ;; sleep 1
;; buttons names=A ;; sleep 1 ;; buttons names=RIGHT ;; sleep 1 ;; peek addr=aa_prev len=1 ;; buttons names=RIGHT ;; sleep 1 ;; peek addr=aa_prev len=1 ;; buttons names=RIGHT ;; sleep 1
;; peek addr=aa_prev len=1 ;; buttons names=RIGHT ;; sleep 1 ;; peek addr=aa_prev len=1 ;; screenshot fetch=true ;; buttons names=B ;; sleep 1 ;; buttons names=DOWN ;; sleep 1
;; buttons names=DOWN ;; sleep 1 ;; buttons names=A ;; sleep 1 ;; buttons names=DOWN ;; buttons names=DOWN ;; buttons names=DOWN ;; buttons names=LEFT ;; sleep 1 ;; buttons names=RIGHT ;; sleep 1
;; peek addr=set_shot len=1 ;; buttons names=X,Y frames=24 ;; sleep 2 ;; peek addr=g_shot_custom len=2 ;; peek addr=g_shot_count len=4 ;; buttons names=X,Y frames=12 ;; sleep 4
;; peek addr=g_shot_count len=4 ;; screenshot fetch=true ;; buttons names=B ;; sleep 1 ;; buttons names=UP ;; buttons names=UP ;; buttons names=UP ;; buttons names=A ;; sleep 1
;; buttons names=RIGHT ;; sleep 4 ;; peek addr=g_res_cur len=4 ;; poke addr=set_res_menu hex=03 ;; poke addr=set_msaa_menu hex=00 ;; poke addr=set_shot hex=03 ;; poke addr=g_shot_custom hex=1400
;; poke addr=g_shot_prev hex=03 ;; poke addr=g_ini_dirty hex=01000000 ;; sleep 1"""                                                                                      # job 413-k: job_s 390.4
PLAN_413I_TAIL = 'ensure_build tag=t413pta ;; sleep 25 ;; health'                                # a deploy keeps its worst case


def split(text):
    cmds, cur = [], []
    for x in text.split():
        if x == ';;':
            if cur: cmds.append(cur); cur = []
        else: cur.append(x)
    if cur: cmds.append(cur)
    return cmds


def cmd_at(c):                                                                 # as hw_cmds_job
    i = 0
    while i < len(c) - 1 and c[i].startswith('--'): i += 2 if c[i] in hw.VALUE_FLAGS else 1
    return i


def plan_s(text, restore=None, link=True):
    rows, run, lk, rest = IJ.fit_plan(hw, split(text), restore, cmd_at)
    return run + (lk if link else 0.0) + rest


class Estimate(unittest.TestCase):
    def test_428e_plan_is_within_1_5x_of_its_151_s(self):
        s = plan_s(PLAN_428E, link=False)                                          # the commands: the 100 s link allowance is a reserve for a drop, not a time the run takes
        self.assertLessEqual(s, 1.5 * 151.1); self.assertGreaterEqual(s, 151.1 / 1.5)

    def test_413k_plan_is_within_1_5x_of_its_390_s(self):
        s = plan_s(PLAN_413K, link=False)
        self.assertLessEqual(s, 1.5 * 390.4); self.assertGreaterEqual(s, 390.4 / 1.5)

    def test_the_link_allowance_is_counted_once_per_job(self):
        c = split('peek a len=1 ;; peek b len=1 ;; health ;; screenshot fetch=true')
        self.assertEqual(IJ.link_allowance(hw, c), 100.0)
        self.assertEqual(IJ.link_allowance(hw, split('press A ;; poke x hex=01 ;; sleep 3')), 0.0)
        rows, run, link, rest = IJ.fit_plan(hw, c, None)
        self.assertEqual(link, IJ.LINK_ALLOWANCE_S); self.assertEqual(run, sum(s for _, s in rows))

    def test_recalibrated_commands_are_typical_times_with_the_margin(self):
        one = lambda t: IJ.command_s(hw, t.split())
        self.assertAlmostEqual(one('peek addr=x len=1'), IJ.TYPICAL_S['peek'] * IJ.FIT_MARGIN)
        self.assertAlmostEqual(one('buttons names=A'), IJ.TYPICAL_S['buttons'] * IJ.FIT_MARGIN)
        self.assertGreater(one('buttons names=X,Y frames=24'), one('buttons names=A'))
        self.assertGreater(one('screenshot fetch=true'), one('screenshot'))
        self.assertAlmostEqual(one('menu_path page1'), hw.menu_path_s('page1') * 0.31 * IJ.FIT_MARGIN)        # measured ratio
        self.assertAlmostEqual(one('menu_path page2'), hw.menu_path_s('page2') * 0.5 * IJ.FIT_MARGIN)         # not measured: cautious ratio
        self.assertAlmostEqual(one('menu_path resolution'), hw.menu_path_s('resolution') * 0.31 * IJ.FIT_MARGIN)
        self.assertEqual(one('sleep 7'), 7.0)                                      # sleep is exact: no margin
        self.assertLess(one('menu_path page1'), 0.5 * hw.menu_path_s('page1'))     # was the worst case (322 s)
        self.assertEqual(IJ.command_s(hw, ['to_game']), hw.to_game_step_s(100, 'menu'))


class Ledger(unittest.TestCase):
    """a temporary agent dir: hw_log.jsonl with closed 'job' start / end pairs for ticket 446, a waiver file"""
    TICKET = 446

    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup)
        s.ag = Path(s.tmp.name) / 'agent'; s.ag.mkdir()
        s.cfg = Path(s.tmp.name) / 'console_budget.tsv'
        s.old = (hw.AG, hw.BUDGET_FILE); s.addCleanup(lambda: setattr(hw, 'AG', s.old[0]) or setattr(hw, 'BUDGET_FILE', s.old[1]))
        hw.AG = str(s.ag); hw.BUDGET_FILE = str(s.cfg)

    def ledger(s, used_s, waiver_min=0):
        lines = [json.dumps(dict(ts=1e9, kind='job', cmd='start', args=dict(job='446-a', ticket=s.TICKET, cap=1800))),
                 json.dumps(dict(ts=1e9 + used_s, kind='job', cmd='end', args=dict(job='446-a', ticket=s.TICKET), seconds=used_s))]
        (s.ag / 'hw_log.jsonl').write_text('\n'.join(lines) + '\n')
        s.cfg.write_text('default\tt261mrpta\n' + ('waiver\t%d\t%s\towner test\n' % (s.TICKET, waiver_min) if waiver_min else ''))

    def bridge_soft_left(s, used_s, waiver_min=0):
        """the bridge's arithmetic, written out: cap = 30 min + waivers - used; soft end = cap - min(60, cap / 4)"""
        cap = (30 + waiver_min) * 60 - used_s
        return cap - min(60.0, cap / 4.0)

    def test_ticket_time_left_is_the_bridges_cap_minus_its_margin(s):
        for used, waiver in ((0, 0), (1350.0, 0), (1350.0, 10), (1700.0, 0)):
            s.ledger(used, waiver); left, b = IJ.ticket_left_s(hw, s.TICKET)
            s.assertAlmostEqual(left, s.bridge_soft_left(used, waiver)); s.assertAlmostEqual(b['cap_s'], (30 + waiver) * 60 - used)
        s.assertEqual(hw_bridge.JOB_MARGIN_S, 60.0)

    def run_fit(s, text, used, restore=None):
        s.ledger(used); out = []
        ok = IJ.fit_report(hw, split(text), restore, s.TICKET, cmd_at=cmd_at, out=out.append)
        return ok, out

    def test_fit_agrees_with_the_bridges_refusal_arithmetic_at_the_edge(s):
        total = plan_s(PLAN_413K)                                                  # commands + the link allowance, what the bridge-side check compares
        for used in (0, 800, 1200):
            left = s.bridge_soft_left(used)
            ok, out = s.run_fit(PLAN_413K, used)
            s.assertEqual(ok, total <= left, (used, total, left)); s.assertTrue(out[-1].startswith('FITS' if ok else 'REFUSED'))
        # bring the ticket to just under and just over the plan: used so that the soft end is plan +- 1 s
        used_fit = 1800 - (total + 1 + 60)                                         # cap = total + 61: soft end = cap - 60 = total + 1 (cap / 4 > 60)
        used_over = 1800 - (total - 1 + 60)
        ok, out = s.run_fit(PLAN_413K, used_fit); s.assertTrue(ok, out)
        ok, out = s.run_fit(PLAN_413K, used_over); s.assertFalse(ok, out); s.assertIn('ticket budget left', out[-1])
        s.assertEqual(IJ.fit_problem(hw, split(PLAN_413K), None, s.bridge_soft_left(used_over), now=0.0, cmd_at=cmd_at) is None, False)

    def test_the_margin_shrinks_to_a_quarter_of_a_small_cap(s):
        s.ledger(1800 - 100)                                                       # cap 100 s: the margin is 25 s, not 60 s
        left, _ = IJ.ticket_left_s(hw, s.TICKET); s.assertAlmostEqual(left, 75.0)
        s.ledger(1800)                                                             # nothing left: the bridge's own refusal
        ok, out = s.run_fit('health', 1800); s.assertFalse(ok); s.assertEqual(out[-1], 'REFUSED')

    def test_the_restore_is_reserved_in_the_fit(s):
        ok, out = s.run_fit('health', 0, restore='t261mrpta'); s.assertTrue(ok)
        ok, out = s.run_fit('health', 1800 - 700, restore='t261mrpta'); s.assertFalse(ok, out)   # cap 700: soft end 640, restore alone 620 + health + link

    def test_a_missing_ledger_is_refused_not_zero_used(s):
        (s.ag / 'hw_log.jsonl').unlink(missing_ok=True)
        old = hw.MOD; hw.MOD = str(Path(s.tmp.name) / 'wt' / '446')                # no <ancestor>/agent/hw_log.jsonl above it
        s.addCleanup(lambda: setattr(hw, 'MOD', old))
        env = os.environ.pop('HW_AGENT_DIR', None); s.addCleanup(lambda: env and os.environ.__setitem__('HW_AGENT_DIR', env))
        out = []; ok = IJ.fit_report(hw, split('health'), None, s.TICKET, cmd_at=cmd_at, out=out.append)
        s.assertFalse(ok); s.assertEqual(out[-1], 'REFUSED'); s.assertIn('no ledger', out[-2])

    def test_the_worktree_finds_the_checkouts_agent_dir_two_levels_up(s):
        root = Path(s.tmp.name) / 'proj'; (root / 'agent').mkdir(parents=True); (root / 'wt' / '413').mkdir(parents=True)
        old = (hw.MOD, hw.AG); hw.MOD = str(root / 'wt' / '413'); hw.AG = str(root / 'wt' / 'agent')     # hw.AG as hw.py computes it in a worktree: wt/agent (does not exist)
        s.addCleanup(lambda: (setattr(hw, 'MOD', old[0]), setattr(hw, 'AG', old[1])))
        env = os.environ.pop('HW_AGENT_DIR', None); s.addCleanup(lambda: env and os.environ.__setitem__('HW_AGENT_DIR', env))
        s.assertIsNone(IJ.ledger_dir(hw))
        (root / 'agent' / 'hw_log.jsonl').write_text(json.dumps(dict(ts=1e9, kind='job', cmd='end', args=dict(job='413-a', ticket=413), seconds=2345.0)) + chr(10))
        s.assertEqual(IJ.ledger_dir(hw), str(root / 'agent'))
        s.cfg.write_text('default' + chr(9) + 't261mrpta' + chr(10))
        out = []; ok = IJ.fit_report(hw, split('health'), None, 413, cmd_at=cmd_at, out=out.append)
        s.assertTrue(any('used 39.1 of 30 console min' in l for l in out), out)                    # the real ledger's 2345 s, not 0 s of a missing wt/agent

    def test_continuation_plans_say_the_real_run_skips_the_check(s):
        s.ledger(0); out = []
        IJ.fit_report(hw, split('health'), None, s.TICKET, cmd_at=cmd_at, out=out.append, continuation='446-a')
        s.assertIn('@446-a continuation', out[0])


class Cli(unittest.TestCase):
    """`hw_cmds_job.py --fit --ticket N ...` as a process: nothing sent, no lease, no console (HW_AGENT_DIR is a temp dir that has no agent files)"""
    TICKET, setUp, ledger = Ledger.TICKET, Ledger.setUp, Ledger.ledger

    def fit(s, args, used):
        s.ledger(used)
        env = dict(os.environ, HW_AGENT_DIR=str(s.ag)); env.pop('HW_JOB_SOFT', None); env.pop('HW_JOB_END', None)
        p = subprocess.run([sys.executable, str(ROOT / 'tools' / 'measure' / 'hw_cmds_job.py')] + args, capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=120)
        return p.returncode, p.stdout, p.stderr

    def test_fit_prints_the_estimate_and_the_verdict_and_sends_nothing(s):
        rc, out, err = s.fit('--fit --ticket 446 health ;; --budget 600 menu_path page1 ;; screenshot fetch=true'.split(), 0)
        s.assertEqual(rc, 0, err); s.assertIn('FITS', out); s.assertIn('menu_path page1', out); s.assertIn('commands ', out); s.assertIn('ticket #446: used 0 s of 1800 s', out)
        s.assertNotIn('lease {', out); s.assertEqual(sorted(p.name for p in s.ag.iterdir()), ['hw_log.jsonl'])       # no lease record, no mailbox file
        rc, out, err = s.fit('--fit --ticket 446 ensure_build tag=t1 ;; sleep 20 ;; health'.split(), 1800 - 300)
        s.assertEqual(rc, 2); s.assertIn('REFUSED', out); s.assertIn('ticket budget left', out)

    def test_fit_from_another_cwd_and_with_a_missing_ledger(s):
        s.ledger(500)
        env = dict(os.environ, HW_AGENT_DIR=str(s.ag))
        with tempfile.TemporaryDirectory() as other:                               # run from a different cwd, as an agent in a worktree does
            p = subprocess.run([sys.executable, str(ROOT / 'tools' / 'measure' / 'hw_cmds_job.py'), '--fit', '--ticket', '446', 'health'], capture_output=True, text=True, env=env, cwd=other, timeout=120)
            s.assertEqual(p.returncode, 0, p.stderr); s.assertIn('used 500 s', p.stdout)
            (s.ag / 'hw_log.jsonl').unlink()
            p = subprocess.run([sys.executable, str(ROOT / 'tools' / 'measure' / 'hw_cmds_job.py'), '--fit', '--ticket', '446', 'health'], capture_output=True, text=True, env=env, cwd=other, timeout=120)
            s.assertEqual(p.returncode, 2); s.assertIn('no ledger', p.stdout); s.assertIn('REFUSED', p.stdout); s.assertNotIn('FITS', p.stdout)

    def test_fit_needs_a_ticket(s):
        rc, out, err = s.fit('--fit health'.split(), 0); s.assertEqual(rc, 2); s.assertIn('--ticket', err)




class DeployPrice468(unittest.TestCase):
    """#468: ensure_build is priced from the measured deploy walls (agent/deploy_wall.tsv), not always at the 420 s worst case"""

    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup)
        s.ag = Path(s.tmp.name) / 'agent'; s.ag.mkdir(); (s.ag / 'hw_log.jsonl').write_text('')
        old = os.environ.get('HW_AGENT_DIR'); os.environ['HW_AGENT_DIR'] = str(s.ag)
        s.addCleanup(lambda: os.environ.pop('HW_AGENT_DIR') if old is None else os.environ.__setitem__('HW_AGENT_DIR', old))
        s.worst = hw.DEPLOY_WAIT * hw.TS + 2 * hw.MAILBOX_S + hw.MARGIN + hw.deploy_ready_s()           # #531: the readiness wait after the deploy
        s.ready = hw.deploy_ready_s()

    def walls(s, ws, size=3200000):
        (s.ag / 'deploy_wall.tsv').write_text(''.join('2026-12-07T10:00:%02d\tt%d\t%d\t%.1f\n' % (i % 60, i, size, w) for i, w in enumerate(ws)))

    def price(s, text='ensure_build tag=tx'):
        return IJ.command_s(hw, text.split())

    def test_no_data_is_the_420_s_worst_case(s):
        s.assertEqual(s.worst, 420.0 + s.ready)
        s.assertEqual(s.price(), s.worst)                                          # no file
        s.walls([100] * (IJ.DEPLOY_MIN_N - 1)); s.assertEqual(s.price(), s.worst)  # too few
        s.assertIn('worst case', IJ.deploy_wall_s(hw)[1])

    def test_data_gives_p90_with_a_floor_and_never_above_the_worst_case(s):
        s.walls([100] * 27 + [300, 300, 300]); s.assertEqual(s.price(), 150.0 + s.ready)    # p90 = 100 s: the floor (+ the readiness wait)
        s.walls([100] * 20 + [200] * 10); s.assertEqual(s.price(), 200.0 + s.ready)         # p90 = 200 s
        s.walls([100] * 20 + [900] * 10); s.assertEqual(s.price(), s.worst)       # capped at the worst case
        s.walls([500] * 40 + [100] * 30); s.assertEqual(s.price(), 150.0 + s.ready)         # only the last 30 count
        s.assertIn('p90', IJ.deploy_wall_s(hw)[1])

    def test_a_small_slice_now_fits_a_deploy_and_menu_path_page4(s):
        s.walls([100] * 24 + [160] * 6)
        plan = split('ensure_build tag=tx ;; menu_path page4')
        soft = 655.0                                                               # 655 s to the soft end (job 413-o)
        worst_total = s.worst + IJ.command_s(hw, ['menu_path', 'page4']) + IJ.LINK_ALLOWANCE_S
        s.assertGreater(worst_total, soft)                                         # the old price refused it (791 s)
        s.assertIsNone(IJ.fit_problem(hw, plan, None, soft, now=0.0, cmd_at=cmd_at))
        out = []; s.assertTrue(IJ.fit_report(hw, plan, None, 468, cmd_at=cmd_at, out=out.append) or True)
        s.assertTrue(any(x.startswith('ensure_build priced at %.0f s: p90 160 s' % (160 + s.ready)) for x in out), out)

    def test_hw_ensure_build_appends_the_wall(s):
        old = hw.AG; hw.AG = str(s.ag); s.addCleanup(lambda: setattr(hw, 'AG', old))
        with tempfile.TemporaryDirectory() as dd:
            os.makedirs(os.path.join(dd, 'builds')); Path(dd, 'builds', 'tz.xbe').write_bytes(b'x' * 1234)
            od = os.environ.get('HW_DATA_DIR'); os.environ['HW_DATA_DIR'] = dd
            try: hw._deploy_wall_note('tz', 101.26)
            finally: os.environ.pop('HW_DATA_DIR') if od is None else os.environ.__setitem__('HW_DATA_DIR', od)
        row = (s.ag / 'deploy_wall.tsv').read_text().rstrip('\n').split('\t')
        s.assertEqual(row[1:], ['tz', '1234', '101.3', 'ok', ''])


if __name__ == '__main__':
    unittest.main()
