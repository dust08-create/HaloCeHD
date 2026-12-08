"""#507 / #517: console game-folder cleanup over the telemetry link (tools/xbox_agent.py dir_all / c_rm, tools/hw.py ls / rm).
The real agent code runs; only the edges are fake: the console (a dict of files that answers 'Z' pages and 'D' deletes) and the 'G' download (its own tests: test_deploy_*)."""
import importlib.util
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import hw

END = 0x80000006


class FakeConsole:
    """stands in for NET: 'Z' path NUL [u32 skip] -> pages of whole entries (budget bytes per page, like src/dev/telem.c tl_dir); 'D' name NUL -> (status, ntstatus) with the console's keep list.
    knobs: paging=False (an old build: the skip is ignored), nodelete=True (an old build: no reply to 'D'), refuse=NAME (status 4), stays=NAME (a delete that does not remove)."""
    def __init__(s, files, dirs=(), budget=60, **kn):
        s.files = dict(files); s.dirs = list(dirs); s.budget = budget; s.kn = kn; s.sent = []; s.q = []
    def online(s, within=5.0): return True
    def entries(s): return sorted(['%s\t%d\tf' % (n, len(b)) for n, b in s.files.items()] + ['%s\t0\td' % d for d in s.dirs])
    def send(s, data, **k):
        s.sent.append(data); k = data[:1]; body = data[1:]
        if k == b'Z':
            path, rest = body.split(b'\0', 1); skip = struct.unpack('<I', rest[:4])[0] if len(rest) >= 4 and s.kn.get('paging', True) else 0
            ents = s.entries(); out, k2, full = [], 0, False
            for e in ents[skip:]:
                if k2 + len(e) + 1 > s.budget: full = True; break
                out.append(e); k2 += len(e) + 1
            s.q.append(('dir', (0 if full else END, '\n'.join(out) + ('\n' if out else ''))))
        elif k == b'D' and not s.kn.get('nodelete'):
            nm = body.split(b'\0')[0].decode(); low = nm.lower()
            if low.startswith('default') or low in hw.RM_KEEP_FILES or low in hw.RM_KEEP_DIRS: s.q.append(('del', (2, 0)))
            elif nm not in s.files: s.q.append(('del', (3, 0xC0000034)))
            elif s.kn.get('refuse') == nm: s.q.append(('del', (4, 0xC0000022)))
            else:
                if s.kn.get('stays') != nm: del s.files[nm]
                s.q.append(('del', (0, 0)))
    def wait(s, kind, cond, timeout):
        for i, (k, d) in enumerate(s.q):
            if k == kind: del s.q[i]; return d
        return None


FILES = {'default.xbe': b'D' * 10, 'dev.xbe': b'V' * 10, 'good.xbe': b'G' * 10, 'old1.xbe': b'1' * 300, 'old2.xbe': b'2' * 40, 'stray.bin': b'S' * 5, 'halo_hd.ini': b'i'}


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

    def console(s, files=None, dirs=('maps', 'bugs'), **kn):
        a = s.ag; con = FakeConsole(FILES if files is None else files, dirs, **kn); downloads = []
        def dl(name, local, limit):
            downloads.append(name)
            if kn.get('dl_fail') == name: raise RuntimeError('stalled')
            d = con.files[name]
            with open(local, 'wb') as f: f.write(d[:-1] if kn.get('short') == name else d)
        for k, v in (('NET', con), ('need_console', lambda: None), ('download_or_release', dl)):
            p = mock.patch.object(a, k, v); p.start(); s.addCleanup(p.stop)
        shutil.rmtree(os.path.join(s.tmp, 'archive'), ignore_errors=True)
        con.downloads = downloads
        return con

    def archived(s, name): return os.path.join(s.tmp, 'archive', 'console-1207', name)


class Listing(AgentCase):
    def test_a_big_folder_is_listed_whole_over_several_pages(s):
        con = s.console()
        ents, st, pages = s.ag.dir_all('')
        s.assertEqual(len(ents), len(FILES) + 2); s.assertGreater(pages, 2); s.assertEqual(st, END)
        s.assertEqual({e[0]: (e[1], e[2]) for e in ents}['old1.xbe'], ('300', 'f')); s.assertEqual({e[0]: e[2] for e in ents}['maps'], 'd')
        s.assertEqual(len({e[0] for e in ents}), len(ents))                      # no entry twice, none cut
        skips = [struct.unpack('<I', d.split(b'\0', 1)[1])[0] for d in con.sent]
        s.assertEqual(skips[0], 0); s.assertEqual(skips, sorted(skips))        # each page asks from the entries already held

    def test_an_old_console_without_the_skip_is_an_error_not_an_endless_loop(s):
        s.console(paging=False)
        with s.assertRaisesRegex(RuntimeError, 'no listing offset'): s.ag.dir_all('')

    def test_c_dir_all_returns_the_whole_listing_and_one_page_without_it(s):
        s.console(); r = s.ag.c_dir({'all': True}); s.assertEqual(len(r['entries']), len(FILES) + 2); s.assertEqual(r['status'], hex(END))
        r = s.ag.c_dir({}); s.assertLess(len(r['entries']), len(FILES) + 2)


class Remove(AgentCase):
    def test_archives_then_deletes_and_lists_again(s):
        con = s.console()
        r = s.ag.c_rm({'names': ['old1.xbe', 'old2.xbe']})
        s.assertEqual([f['deleted'] for f in r['files']], [True, True]); s.assertEqual(r['files'][0]['archive'], 'archive/console-1207/old1.xbe')
        with open(s.archived('old1.xbe'), 'rb') as f: s.assertEqual(f.read(), b'1' * 300)
        s.assertNotIn('old1.xbe', con.files); s.assertNotIn('old1.xbe', r['remaining']); s.assertIn('stray.bin', r['remaining'])
        order = [d[:1] for d in con.sent if d[:1] in (b'D',)]; s.assertEqual(order, [b'D', b'D'])
        s.assertNotIn('not_deleted', r)

    def test_the_archive_comes_first_a_failed_or_short_download_deletes_nothing(s):
        con = s.console(dl_fail='old1.xbe')
        r = s.ag.c_rm({'names': ['old1.xbe']}); s.assertFalse(r['files'][0]['deleted']); s.assertIn('download failed', r['files'][0]['skipped']); s.assertIn('old1.xbe', con.files)
        con = s.console(short='old2.xbe')
        r = s.ag.c_rm({'names': ['old2.xbe']}); s.assertFalse(r['files'][0]['deleted']); s.assertIn('!= listed size', r['files'][0]['skipped']); s.assertIn('old2.xbe', con.files)
        s.assertEqual([d for d in con.sent if d[:1] == b'D'], [])

    def test_refusals_come_before_anything_is_sent(s):
        con = s.console()
        for n in ('default.xbe', 'DEFAULT.tbn', 'dev.xbe', 'good.xbe', 'test.xbe', 'halo_hd.ini', 'h720boot.flg', 'crash.log', 'maps', 'XDemos', '../x', 'a/b', 'a\\b', '.hidden', '', 'x' * 50, 'dev.xbe.', 'dev.xbe ', 'old1.xbe.', 'good.xbe. .'):
            with s.assertRaises(ValueError, msg=n): s.ag.c_rm({'names': ['old1.xbe', n]})
        s.assertEqual(con.sent, [])

    def test_a_directory_and_a_missing_file_are_skipped_not_deleted(s):
        con = s.console(dirs=('maps', 'bugs'))
        r = s.ag.c_rm({'names': ['bugs', 'nothere.bin', 'old2.xbe']}); f = {x['name']: x for x in r['files']}
        s.assertEqual(f['bugs']['skipped'], 'a directory'); s.assertEqual(f['nothere.bin']['skipped'], 'not in the folder'); s.assertTrue(f['old2.xbe']['deleted'])
        s.assertEqual(r['not_deleted'], ['bugs', 'nothere.bin'])

    def test_a_console_without_delete_says_so_and_a_refusal_is_reported(s):
        con = s.console(nodelete=True)
        r = s.ag.c_rm({'names': ['old1.xbe']}); s.assertFalse(r['files'][0]['deleted']); s.assertIn('no delete', r['files'][0]['skipped']); s.assertIn('old1.xbe', con.files)
        con = s.console(refuse='old1.xbe')
        r = s.ag.c_rm({'names': ['old1.xbe']}); s.assertIn('status 4', r['files'][0]['skipped'])

    def test_a_delete_that_did_not_remove_the_file_is_not_reported_as_done(s):
        s.console(stays='old1.xbe')
        r = s.ag.c_rm({'names': ['old1.xbe']}); s.assertFalse(r['files'][0]['deleted']); s.assertEqual(r['files'][0]['skipped'], 'still listed after the delete')

    def test_a_folder_that_is_not_the_game_folder_is_never_deleted_in(s):
        con = s.console(files={'x.txt': b'x'})
        with s.assertRaisesRegex(RuntimeError, 'not the game folder'): s.ag.c_rm({'names': ['x.txt']})
        s.assertEqual([d for d in con.sent if d[:1] == b'D'], [])

    def test_an_archive_of_the_same_size_but_other_content_is_never_overwritten(s):
        s.console(); os.makedirs(os.path.dirname(s.archived('x')), exist_ok=True)
        with open(s.archived('old2.xbe'), 'wb') as f: f.write(b'X' * 40)
        r = s.ag.c_rm({'names': ['old2.xbe']}); s.assertEqual(r['files'][0]['archive'], 'archive/console-1207/old2.xbe.1')
        with open(s.archived('old2.xbe'), 'rb') as f: s.assertEqual(f.read(), b'X' * 40)
        with open(s.archived('old2.xbe.1'), 'rb') as f: s.assertEqual(f.read(), b'2' * 40)

    def test_an_identical_archive_is_reused_not_duplicated(s):
        s.console(); os.makedirs(os.path.dirname(s.archived('x')), exist_ok=True)
        with open(s.archived('old2.xbe'), 'wb') as f: f.write(b'2' * 40)
        r = s.ag.c_rm({'names': ['old2.xbe']}); s.assertTrue(r['files'][0]['deleted']); s.assertEqual(r['files'][0]['archive'], 'archive/console-1207/old2.xbe')
        s.assertFalse(os.path.exists(s.archived('old2.xbe.1'))); s.assertFalse(os.path.exists(s.archived('old2.xbe.part')))

    def test_an_error_status_mid_listing_is_an_error_not_the_end(s):
        con = s.console(); real = con.send
        def send(data, **k):
            real(data, **k)
            if data[:1] == b'Z' and struct.unpack('<I', data[-4:])[0] > 0: con.q[-1] = ('dir', (0xC0000001, ''))
        con.send = send
        with s.assertRaisesRegex(RuntimeError, 'status 0xC0000001'): s.ag.dir_all('')

    def test_an_older_archive_of_another_size_is_kept_and_the_new_one_gets_a_suffix(s):
        s.console(); os.makedirs(os.path.dirname(s.archived('x')), exist_ok=True)
        with open(s.archived('old1.xbe'), 'wb') as f: f.write(b'older')
        r = s.ag.c_rm({'names': ['old1.xbe']}); s.assertEqual(r['files'][0]['archive'], 'archive/console-1207/old1.xbe.1')
        with open(s.archived('old1.xbe'), 'rb') as f: s.assertEqual(f.read(), b'older')
        with open(s.archived('old1.xbe.1'), 'rb') as f: s.assertEqual(f.read(), b'1' * 300)


class HostSide(unittest.TestCase):
    def test_the_host_the_agent_and_the_console_keep_the_same_files(s):
        spec = importlib.util.spec_from_file_location('xbox_agent_rm507_b', str(ROOT / 'tools' / 'xbox_agent.py'))
        with mock.patch.dict(os.environ, {'HW_AGENT_DIR': tempfile.mkdtemp(prefix='rm507h_'), 'HW_AGENT_PORT': '0'}):
            ag = importlib.util.module_from_spec(spec); spec.loader.exec_module(ag)
        s.assertEqual(ag.RM_KEEP_FILES, hw.RM_KEEP_FILES); s.assertEqual(ag.RM_KEEP_DIRS, hw.RM_KEEP_DIRS)
        for n in ('old.xbe', 'default.xbe', 'maps', 'a/b', 'x', 'x' * 50, 'dev.xbe.', 'old.xbe ', 'maps.'): s.assertEqual(bool(ag.rm_refusal(n)), bool(hw.rm_refusal(n)), n)
        c = (ROOT / 'src' / 'dev' / 'telem.c').read_text(encoding='latin-1'); body = c[c.index('static void tl_rm(u8 *buf, s32 n, struct ws_sockaddr_in *to)' + chr(10) + '{'):]; body = body[:body.index(chr(10) + '}' + chr(10))]
        for n in hw.RM_KEEP_FILES + hw.RM_KEEP_DIRS:                             # every kept name that does not start with "default" is in the console's own list
            if not n.startswith('default'): s.assertIn('"%s"' % n, body, n)
        s.assertIn('"default"', body)

    def test_rm_refuses_outside_a_job_and_refuses_names_before_sending(s):
        calls = []
        with mock.patch.object(hw, 'agent', lambda *a, **k: calls.append(a) or {}), mock.patch.object(hw, 'need', lambda: None), mock.patch.object(hw, 'log', lambda *a, **k: None):
            with mock.patch.object(hw, 'JOB', False), s.assertRaisesRegex(hw.NotSent, 'only from a hw-bridge job'): hw.rm('old1.xbe')
            with mock.patch.object(hw, 'JOB', True):
                for bad in ('default.xbe', 'old1.xbe,good.xbe', 'maps', 'x/y', ''):
                    with s.assertRaises(hw.NotSent, msg=bad): hw.rm(bad)
                hw.rm('old1.xbe,old2.xbe')
        s.assertEqual([c[0] for c in calls], ['rm']); s.assertEqual(calls[0][1], hw.rm_job_wait(2))
        with mock.patch.object(hw, 'JOB', True), s.assertRaisesRegex(hw.NotSent, 'split the list'): hw.rm(','.join('f%d.bin' % i for i in range(40)))

    def test_the_cli_knows_rm_and_the_price_has_no_reboot(s):
        s.assertIn('rm', hw.SUBS); s.assertNotIn('ftp-ls', hw.SUBS); s.assertNotIn('ftp-rm', hw.SUBS); s.assertEqual(hw.parse(['rm', 'a.bin,b.bin'])[1]['names'], 'a.bin,b.bin')
        sys.path.insert(0, str(ROOT / 'tools' / 'measure'))
        import img319_job as IJ
        s.assertEqual(IJ.command_s(hw, ['rm', 'a.bin,b.bin,c.bin']), hw.rm_job_s(3)); s.assertGreater(hw.rm_job_s(3), hw.rm_job_s(1))
        s.assertLess(hw.rm_job_wait(), 120)                                      # no reboot, no FTP wait any more

    def test_ls_is_never_cut_now_and_asks_the_console_for_every_page(s):
        ents = [['file%03d.bin' % i, '123456', 'f'] for i in range(60)]
        with mock.patch.object(hw, 'need', lambda: None), mock.patch.object(hw, '_ls', lambda p='', missing_ok=False: ents):
            r = hw.ls(); s.assertTrue(r['complete']); s.assertFalse(r['maybe_truncated']); s.assertEqual(r['count'], 60)
        calls = []
        with mock.patch.object(hw, 'agent', lambda *a, **k: calls.append((a, k)) or {'status': '0x80000006', 'entries': []}):
            hw._ls('')
        s.assertTrue(calls[0][1]['all'])


if __name__ == '__main__':
    unittest.main()
