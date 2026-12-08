"""#507: console game-folder cleanup over the dashboard FTP (tools/xbox_agent.py dash_ls / dash_rm, tools/hw.py ftp-ls / ftp-rm).
The real agent code runs; only the edges are fake: an FTP server (a dict of paths), the telemetry link (NET) and the XBMC launch call."""
import time, ftplib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import hw

GAME = '/E/Games/Halo'


class FakeFtp:
    """paths -> bytes (a file) or None (a folder); knobs: short=NAME (RETR gives one byte less), fail_delete=NAME, fail_retr=NAME"""
    def __init__(s, tree, **kn): s.t = dict(tree); s.kn = kn; s.deleted = []; s.cwdp = '/'; s.quit_called = False; s.log = []
    def _kids(s, p):
        p = p.rstrip('/') + '/'
        return sorted(k[len(p):] for k in s.t if k.startswith(p) and '/' not in k[len(p):] and k != p.rstrip('/'))
    def nlst(s, p='/'):
        if p != '/' and p.rstrip('/') not in s.t and p.rstrip('/') != '': raise ftplib.error_perm('550 no such folder')
        return [p.rstrip('/') + '/' + k for k in s._kids(p)]
    def cwd(s, p):
        if p != '/' and s.t.get(p.rstrip('/'), 0) is not None: raise ftplib.error_perm('550 not a folder')
        s.cwdp = p
    def size(s, p):
        if s.kn.get('size_fail') == p.split('/')[-1]: raise ftplib.error_perm('550 SIZE not allowed')
        if p not in s.t or s.t[p] is None: raise ftplib.error_perm('550 no such file')
        return len(s.t[p])
    def retrbinary(s, cmd, cb):
        p = cmd.split(' ', 1)[1]; s.log.append(('RETR', p))
        if s.kn.get('fail_retr') == p.split('/')[-1]: raise ftplib.error_temp('426 connection closed')
        d = s.t[p]; cb(d[:-1] if s.kn.get('short') == p.split('/')[-1] else d)
    def delete(s, p):
        s.log.append(('DELE', p))
        if s.kn.get('fail_delete') == p.split('/')[-1]: raise ftplib.error_perm('550 delete failed')
        del s.t[p]; s.deleted.append(p)
    def quit(s): s.quit_called = True


class FakeNet:
    def __init__(s, online=True): s.on = online; s.cmds = []
    def online(s, within=5.0): return s.on
    def cmd(s, *a): s.cmds.append(a); s.on = False; s.came_back = True


TREE = {'/E': None, '/E/Games': None, GAME: None, '/E/Apps': None, '/E/Apps/x.txt': b'x',
        GAME + '/default.xbe': b'D' * 10, GAME + '/dev.xbe': b'V' * 10, GAME + '/good.xbe': b'G' * 10,
        GAME + '/old1.xbe': b'1' * 300, GAME + '/old2.xbe': b'2' * 40, GAME + '/stray.bin': b'S' * 5, GAME + '/maps': None, GAME + '/maps/a.map': b'm', GAME + '/bugs': None}


class AgentCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='rm507_'); cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        ag = os.path.join(cls.tmp, 'agent'); os.makedirs(ag)
        with open(os.path.join(ag, 'config.json'), 'w') as f: json.dump({'console_ip': '127.0.0.2', 'bind': '127.0.0.1'}, f)
        with mock.patch.dict(os.environ, {'HW_AGENT_DIR': ag, 'HW_AGENT_PORT': '0', 'HW_AGENT_TELEM': os.path.join(cls.tmp, 'telemetry')}):
            spec = importlib.util.spec_from_file_location('xbox_agent_rm507', str(ROOT / 'tools' / 'xbox_agent.py'))
            cls.ag = importlib.util.module_from_spec(spec); spec.loader.exec_module(cls.ag)
        a = cls.ag; a.PROJ, a.MOD, a.MODREL = cls.tmp, os.path.join(cls.tmp, 'mod'), 'mod'; a.QUIET = True

    def session(s, tree=None, halo_dir='', net_online=True, **kn):
        """patches the edges: the FTP server, the telemetry link, the XBMC call that starts dev.xbe; returns (fake ftp, launched list, net)"""
        a = s.ag; ftp = FakeFtp(tree or TREE, **kn); launched = []; net = FakeNet(net_online)
        def http(cmd, par=''): launched.append(par); net.on = True; return 'ok'
        for k, v in (('ftp', lambda timeout=10: ftp), ('ftp_up', lambda timeout=3: True), ('NET', net), ('xbmc_http', http)):
            p = mock.patch.object(a, k, v); p.start(); s.addCleanup(p.stop)
        p = mock.patch.dict(a.CFG, {'halo_dir': halo_dir}); p.start(); s.addCleanup(p.stop)
        shutil.rmtree(os.path.join(s.tmp, 'archive'), ignore_errors=True)
        try: os.remove(os.path.join(s.ag.AG, 'dash_dir.txt'))
        except OSError: pass
        return ftp, launched, net

    def archived(s, name): return os.path.join(s.tmp, 'archive', 'console-1207', name)


class DashLs(AgentCase):
    def test_finds_the_game_folder_lists_everything_and_relaunches_dev_xbe(s):
        ftp, launched, net = s.session()
        r = s.ag.c_dash_ls({'wait_game': 1})
        s.assertEqual(r['dir'], GAME); s.assertFalse(r['halo_dir_set'])
        s.assertEqual({e[0]: (e[1], e[2]) for e in r['entries']}['old1.xbe'], (300, 'f')); s.assertEqual({e[0]: e[2] for e in r['entries']}['maps'], 'd')
        s.assertEqual(r['count'], 8); s.assertEqual(net.cmds, [(5, 0)])               # one reboot
        s.assertEqual(len(launched), 1); s.assertIn('dev.xbe', launched[0]); s.assertIn('E:', launched[0]); s.assertIn('telemetry back', r['steps'])

    def test_a_listing_error_still_relaunches(s):
        ftp, launched, net = s.session()
        with mock.patch.object(s.ag, 'dash_entries', side_effect=ftplib.error_temp('421 lost')):
            with s.assertRaisesRegex(RuntimeError, '421 lost'): s.ag.c_dash_ls({'wait_game': 1})
        s.assertEqual(len(launched), 1); s.assertTrue(ftp.quit_called)

    def test_no_game_folder_found_says_so_loudly_and_does_not_guess_a_launch(s):
        ftp, launched, net = s.session({'/E': None, '/E/a.txt': b'x'})
        with s.assertRaisesRegex(RuntimeError, 'halo_dir not found.*CONSOLE LEFT AT THE DASHBOARD.*by hand'): s.ag.c_dash_ls({'wait_game': 1})
        s.assertEqual(launched, [])

    def test_two_candidate_folders_are_an_error_not_a_guess(s):
        t = dict(TREE); t.update({'/E/Old': None, '/E/Old/dev.xbe': b'x', '/E/Old/good.xbe': b'y'})
        ftp, launched, net = s.session(t)
        with s.assertRaisesRegex(RuntimeError, 'ambiguous.*/E/Old.*/E/Games/Halo'): s.ag.c_dash_ls({'wait_game': 1})
        s.assertEqual(launched, [])

    def test_ftp_never_up_still_tries_the_relaunch_of_the_known_folder(s):
        ftp, launched, net = s.session(halo_dir=GAME)
        with mock.patch.object(s.ag, 'ftp_up', lambda timeout=3: False), s.assertRaisesRegex(RuntimeError, 'never came up'): s.ag.c_dash_ls({'wait_ftp': 0.1, 'wait_game': 1})
        s.assertEqual(len(launched), 1); s.assertIn('dev.xbe', launched[0])

    def test_back_in_the_game_after_the_reboot_fails_fast_with_the_true_reason_and_does_not_relaunch(s):      # #517 (job 507-b: the cold reboot booted the game, FTP never came up for 120 s)
        ftp, launched, net = s.session(halo_dir=GAME)
        def cmd(*a): net.cmds.append(a); net.on = False
        net.cmd = cmd
        calls = {'n': 0}
        def up(timeout=3): return False
        def online(within=5.0):
            calls['n'] += 1; return calls['n'] != 2                                    # online, silent once (the wait_until), then the game answers again
        net.online = online
        t0 = time.time()
        with mock.patch.object(s.ag, 'ftp_up', up), mock.patch.object(s.ag.time, 'sleep', lambda x: None), s.assertRaisesRegex(RuntimeError, 'back in the game, not at the dashboard.*no relaunch: the game is already running'):
            s.ag.c_dash_ls({'wait_ftp': 120, 'wait_game': 1})
        s.assertEqual(launched, []); s.assertEqual(net.cmds, [(5, 0)]); s.assertLess(time.time() - t0, 10)

    def test_a_connect_failure_still_relaunches_and_the_found_folder_is_remembered_for_the_next_time(s):
        ftp, launched, net = s.session()
        s.ag.c_dash_ls({'wait_game': 1})                                               # finds the folder, writes agent/dash_dir.txt
        with open(os.path.join(s.ag.AG, 'dash_dir.txt')) as fh: s.assertEqual(fh.read().strip(), GAME)
        del launched[:]; net.on = True
        def refuse(timeout=10): raise ConnectionRefusedError('ftp refused')
        with mock.patch.object(s.ag, 'ftp', refuse), mock.patch.object(s.ag, 'dash_find_dir', side_effect=AssertionError('searched')):
            with s.assertRaisesRegex(RuntimeError, 'ftp refused'): s.ag.c_dash_ls({'wait_game': 1})
        s.assertEqual(len(launched), 1); s.assertIn('Halo', launched[0])

    def test_a_dir_with_dotdot_is_refused_before_the_reboot(s):
        ftp, launched, net = s.session()
        with s.assertRaises(ValueError): s.ag.c_dash_ls({'dir': '/E/../C'})
        with s.assertRaises(ValueError): s.ag.c_dash_rm({'names': ['old1.xbe'], 'dir': '/E/Games/../x'})
        with s.assertRaises(ValueError): s.ag.c_dash_ls({'path': '/E/../C'})
        s.assertEqual(net.cmds, [])

    def test_a_size_error_marks_that_entry_unknown_and_the_listing_goes_on(s):
        ftp, launched, net = s.session(size_fail='old2.xbe')
        r = s.ag.c_dash_ls({'wait_game': 1}); e = {x[0]: x for x in r['entries']}
        s.assertIsNone(e['old2.xbe'][1]); s.assertEqual(e['old1.xbe'][1], 300)
        r = s.ag.c_dash_rm({'names': ['old2.xbe'], 'wait_game': 1}); s.assertFalse(r['files'][0]['deleted']); s.assertIn('SIZE failed', r['files'][0]['skipped'])


class DashRm(AgentCase):
    def test_archives_then_deletes_in_that_order_and_one_reboot_for_the_list(s):
        ftp, launched, net = s.session()
        r = s.ag.c_dash_rm({'names': ['old1.xbe', 'stray.bin'], 'wait_game': 1})
        s.assertEqual([x['deleted'] for x in r['files']], [True, True]); s.assertEqual(net.cmds, [(5, 0)])
        s.assertEqual([k for k, _ in ftp.log], ['RETR', 'DELE', 'RETR', 'DELE'])      # each file is archived before it is deleted
        with open(s.archived('old1.xbe'), 'rb') as f: s.assertEqual(f.read(), b'1' * 300)
        s.assertNotIn('old1.xbe', r['remaining']); s.assertIn('old2.xbe', r['remaining']); s.assertEqual(len(launched), 1)

    def test_a_size_mismatch_is_not_deleted(s):
        ftp, launched, net = s.session(short='old1.xbe')
        r = s.ag.c_dash_rm({'names': 'old1.xbe,old2.xbe', 'wait_game': 1})
        s.assertFalse(r['files'][0]['deleted']); s.assertIn('!=', r['files'][0]['skipped']); s.assertTrue(r['files'][1]['deleted'])
        s.assertIn(GAME + '/old1.xbe', ftp.t); s.assertFalse(os.path.exists(s.archived('old1.xbe')))      # no archive copy under the real name either

    def test_a_download_error_deletes_nothing_and_still_relaunches(s):
        ftp, launched, net = s.session(fail_retr='old1.xbe')
        with s.assertRaisesRegex(RuntimeError, '426'): s.ag.c_dash_rm({'names': ['old1.xbe', 'old2.xbe'], 'wait_game': 1})
        s.assertEqual(ftp.deleted, []); s.assertEqual(len(launched), 1); s.assertTrue(ftp.quit_called)

    def test_a_delete_error_after_the_archive_relaunches_and_reports_what_was_done(s):
        ftp, launched, net = s.session(fail_delete='old2.xbe')
        with s.assertRaisesRegex(RuntimeError, 'old1.xbe.*deleted.*true'): s.ag.c_dash_rm({'names': ['old1.xbe', 'old2.xbe'], 'wait_game': 1})
        s.assertEqual(len(launched), 1); s.assertTrue(os.path.exists(s.archived('old2.xbe')))

    def test_refusals_come_before_the_reboot(s):
        ftp, launched, net = s.session()
        for n in ('default.xbe', 'DEV.XBE', 'good.xbe', 'test.xbe', 'halo_hd.ini', 'h720boot.flg', 'crash.log', 'default.tbn', 'fanart.jpg', 'icon.png', 'maps', 'bink', 'XDemos', '_resources',
                  'maps/a.map', '..\\x', 'a:b', ''):
            with s.assertRaises(ValueError, msg=n): s.ag.c_dash_rm({'names': ['old1.xbe', n]})
        for n in ('defaultv1.xbe', 'DefaultNewCavev2.xbe', 'default_hdd_patched.xbe', 'default.xbe_orig'):       # owner 12-07: anything with default stays
            with s.assertRaisesRegex(ValueError, 'default', msg=n): s.ag.c_dash_rm({'names': [n]})
            s.assertIn('default', hw.ftp_refusal(n))
        s.assertEqual(net.cmds, []); s.assertEqual(ftp.log, []); s.assertEqual(launched, [])

    def test_a_directory_and_a_missing_file_are_skipped_not_deleted(s):
        ftp, launched, net = s.session()
        r = s.ag.c_dash_rm({'names': ['bugs', 'nothere.bin', 'old2.xbe'], 'wait_game': 1})
        s.assertEqual([bool(x['deleted']) for x in r['files']], [False, False, True]); s.assertEqual(r['files'][0]['skipped'], 'a directory'); s.assertIn('bugs', r['remaining'])

    def test_a_folder_that_is_not_the_game_folder_is_never_deleted_in(s):
        ftp, launched, net = s.session()
        with s.assertRaisesRegex(RuntimeError, 'not the game folder'): s.ag.c_dash_rm({'names': ['x.txt'], 'dir': '/E/Apps', 'wait_game': 1})
        s.assertEqual(ftp.deleted, []); s.assertEqual([k for k, _ in ftp.log], [])

    def test_an_older_archive_of_another_size_is_kept_and_the_new_one_gets_a_suffix(s):
        ftp, launched, net = s.session()
        os.makedirs(os.path.dirname(s.archived('x')), exist_ok=True)
        with open(s.archived('old1.xbe'), 'wb') as f: f.write(b'older')
        r = s.ag.c_dash_rm({'names': ['old1.xbe'], 'wait_game': 1}); s.assertTrue(r['files'][0]['deleted']); s.assertEqual(r['files'][0]['archive'], 'archive/console-1207/old1.xbe.1')
        with open(s.archived('old1.xbe'), 'rb') as f: s.assertEqual(f.read(), b'older')
        with open(s.archived('old1.xbe.1'), 'rb') as f: s.assertEqual(f.read(), b'1' * 300)

    def test_the_configured_halo_dir_is_used_without_a_search(s):
        ftp, launched, net = s.session(halo_dir=GAME)
        with mock.patch.object(s.ag, 'dash_find_dir', side_effect=AssertionError('searched')): r = s.ag.c_dash_rm({'names': ['old2.xbe'], 'wait_game': 1})
        s.assertTrue(r['halo_dir_set'])


class HostSide(unittest.TestCase):
    def test_the_host_and_the_agent_keep_the_same_files(s):
        spec = importlib.util.spec_from_file_location('xbox_agent_rm507_b', str(ROOT / 'tools' / 'xbox_agent.py'))
        with mock.patch.dict(os.environ, {'HW_AGENT_DIR': tempfile.mkdtemp(prefix='rm507h_'), 'HW_AGENT_PORT': '0'}):
            ag = importlib.util.module_from_spec(spec); spec.loader.exec_module(ag)
        s.assertEqual(ag.DASH_KEEP_FILES, hw.FTP_KEEP_FILES); s.assertEqual(ag.DASH_KEEP_DIRS, hw.FTP_KEEP_DIRS)
        for n in ('old.xbe', 'default.xbe', 'maps', 'a/b', 'x'): s.assertEqual(bool(ag.dash_refusal(n)), bool(hw.ftp_refusal(n)), n)

    def test_ftp_rm_refuses_outside_a_job_and_refuses_names_before_sending(s):
        calls = []
        with mock.patch.object(hw, 'agent', lambda *a, **k: calls.append(a) or {}), mock.patch.object(hw, 'need', lambda: None), mock.patch.object(hw, 'log', lambda *a, **k: None):
            with mock.patch.object(hw, 'JOB', False), s.assertRaisesRegex(hw.NotSent, 'only from a hw-bridge job'): hw.ftp_rm('old1.xbe')
            with mock.patch.object(hw, 'JOB', True):
                for bad in ('default.xbe', 'old1.xbe,good.xbe', 'maps', 'x/y', ''):
                    with s.assertRaises(hw.NotSent, msg=bad): hw.ftp_rm(bad)
                hw.ftp_rm('old1.xbe,old2.xbe')
        s.assertEqual([c[0] for c in calls], ['dash_rm']); s.assertEqual(calls[0][1], hw.ftp_job_wait(2))
        with mock.patch.object(hw, 'JOB', True), s.assertRaises(hw.NotSent): hw.ftp_rm('old1.xbe', dir='/E/../C')
        with mock.patch.object(hw, 'JOB', True), s.assertRaisesRegex(hw.NotSent, 'split the list'): hw.ftp_rm(','.join('f%d.bin' % i for i in range(40)))

    def test_ftp_ls_is_job_only(s):
        with mock.patch.object(hw, 'JOB', False), s.assertRaises(hw.NotSent): hw.ftp_ls()

    def test_the_cli_knows_both_and_the_price_is_a_reboot_and_a_relaunch(s):
        s.assertIn('ftp-ls', hw.SUBS); s.assertEqual(hw.parse(['ftp-rm', 'a.bin,b.bin'])[1]['names'], 'a.bin,b.bin')
        sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
        import img319_job as IJ
        for c in ('ftp-ls', 'ftp-rm'): s.assertEqual(IJ.command_s(hw, [c]), hw.ftp_job_s())
        s.assertEqual(IJ.command_s(hw, ['ftp-rm', 'a.bin,b.bin,c.bin']), hw.ftp_job_s(3)); s.assertGreater(hw.ftp_job_s(3), hw.ftp_job_s())
        s.assertGreaterEqual(hw.ftp_job_wait(), 120 + 180)                      # the agent's own FTP and telemetry waits fit inside the budget

    def test_ls_truncation_points_to_ftp_ls(s):
        ents = [['file%03d.bin' % i, '123456', 'f'] for i in range(60)]
        with mock.patch.object(hw, 'need', lambda: None), mock.patch.object(hw, '_ls', lambda p='', missing_ok=False: ents):
            r = hw.ls(); s.assertFalse(r['complete']); s.assertIn('ftp-ls', r['hint'])
            with s.assertRaisesRegex(hw.HwError, 'ftp-ls'): hw.ls(strict=True)


if __name__ == '__main__':
    unittest.main()
