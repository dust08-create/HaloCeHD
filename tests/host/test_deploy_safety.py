"""#72: console deploy safety. tools/xbox_agent.py (the real upload / deploy_net / good_tag / set_good code) runs against a
fake console that speaks the console's real UDP wire format (src/dev/telem.c: 'U' 'O' / 'D' / 'C' upload, 'G' reads, 'F' 'G' rename,
'X' launch, 'P' pong with the upload counters) on loopback. Nothing in tools/ is stubbed: a console that lies or truncates must
make the agent refuse BEFORE the 'X' launch; a fallback that is the same, unknown or banned build must refuse BEFORE the upload."""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import deploy_safety as DS

MAGIC = b'HTLM'


SIZES = {'t300c': 41000}                                  # one build of a size of its own (the size alone names it); the others share 40000


def xbe(tag, size=None):
    """a stand-in build: the first line names its tag (what the fake console reports after launching it), the rest is tag-specific filler"""
    size = size or SIZES.get(tag, 40000); head = b'TAG:' + tag.encode() + b'\n'
    return head + hashlib.sha256(tag.encode()).digest() * ((size - len(head)) // 32 + 1)


def write_sidecar(builds, tag, **kw):
    meta = {'tag': tag, 'image_end': 0x400000, 'hw_checked_image_end': 0x425000}; meta.update(kw)       # #150: inside the checked range unless a test says otherwise
    with open(os.path.join(builds, tag + '.json'), 'w') as f: json.dump(meta, f)


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p


class Fake(threading.Thread):
    """the console: telem.c's upload rules (sequential chunks, status 2 + next offset when out of order, size then CRC at close), 'G' reads,
    'F' 'G' rename over good.xbe, 'X' = launch a file (silent 3 s, then the pong carries that file's tag), the pong's upload counters.
    Knobs make it an older / broken console: drop_tail (acks the last chunk, stores nothing of it), lie_status (close says ok whatever it holds),
    lie_crc (close says ok and echoes the PC's crc), no_counters (a pong without the upload counters),
    loops=N (#311: after the launch the build boots, answers twice with rising `presents` and dies N more times: a boot loop), disk_short=N (the file on D: is N B shorter than the data the counters and the crc cover), corrupt_mid=NAME (that upload is stored with one
    middle byte changed), g_dead=(lo, hi) ('G' requests at offsets lo <= off < hi are lost), size_unknown ('G' says 0xFFFFFFFF), rename_fail='delete_then_fail' ('F' 'G': good.xbe deleted, the rename then fails: status 7 via 1)."""
    def __init__(s, port, pc_port, files, tag='t100a', sock=None, **knobs):
        super().__init__(daemon=True)
        # #189: the class holds the console's port socket for all its tests (Wire.csock), so no other process can take the just-freed port between two
        # tests (a bind error out of console(), seen once under gate load); a Fake made without one binds its own and closes it in stop()
        s.shared = sock is not None
        if s.shared: s.sock = sock
        else: s.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.sock.bind(('127.0.0.2', port))
        s.sock.settimeout(0.05)
        s.pc, s.files, s.tag, s.knobs = ('127.0.0.1', pc_port), dict(files), tag, knobs
        s.ops, s.up, s.last_up, s.silent_until, s.run_ok, s.gh = [], None, None, 0.0, True, None; s.booting = False
        s.presents, s.loops_left, s.kick, s.die, s.old_at, s.old_tag = 100, 0, 0.0, 0.0, 0.0, ''   # gh: the name tl_gh has open for reading (None = no handle)

    def send(s, b): s.sock.sendto(MAGIC + b, s.pc)

    def pong(s, tag=None):
        u = s.up or s.last_up or {}
        rep = b'p' + struct.pack('<4I', 0, 0x0100007F, 0, 0) + struct.pack('<I', 1000 << 8)
        rep += b'levels\\ui\\ui'.ljust(32, b'\0') + struct.pack('<HH', 2, 3) + (tag or s.tag).encode().ljust(24, b'\0')
        if 'loops' in s.knobs: s.presents += 10                                          # #311: presents rise within a boot and restart with the next one
        rep += struct.pack('<5I', s.presents, len(u.get('data', b'')), u.get('size', 0), 0, 0) + struct.pack('<BBHIIIII', 0, 0, 0, 0, 0, 0, 0, 0)
        s.send(rep[:60] if s.knobs.get('no_counters') else rep)

    def stop(s):
        s.run_ok = False; s.join(2)
        if not s.shared: s.sock.close()
        else:
            try:                                                                        # drain what the stopped fake left queued, so the next one starts clean
                s.sock.settimeout(0)
                while True: s.sock.recvfrom(4096)
            except OSError: pass

    def run(s):
        while s.run_ok:
            now = time.time()
            if s.old_at and now >= s.old_at: s.old_at = 0.0; s.pong(s.old_tag)                  # #311 (old_pong): the OLD build answers once after the launch
            if s.kick and now >= s.kick: s.kick = 0.0; s.pong()                             # #311: the second answer of this boot
            if s.die and now >= s.die: s.die = 0.0; s.loops_left -= 1; s.presents = 0; s.silent_until = now + 0.4; s.booting = True     # #311: the boot dies, the next one starts
            if s.booting and now >= s.silent_until:
                s.booting = False; s.pong()                                                 # #127: the launched build says hello as it comes up (the agent's next 1 s hello tick is not waited for)
                if s.loops_left > 0: s.kick, s.die = now + 0.1, now + 0.25
            try: d, frm = s.sock.recvfrom(4096)
            except socket.timeout: continue
            except OSError: return
            if time.time() < s.silent_until or d[:4] != MAGIC or len(d) < 5: continue
            k = d[4:5]
            if k in (b'P', b'H'): s.pong()
            elif k == b'U': s.upload(d)
            elif k == b'G':
                off = struct.unpack_from('<I', d, 5)[0]; nm = d[9:].split(b'\0')[0].decode(); f = s.files.get(nm)
                lo, hi, *only = s.knobs.get('g_dead', (1, 0))                           # requests for offsets lo <= off < hi (of the file `only`, if given) never arrive
                if lo <= off < hi and (not only or only[0] == nm): continue
                s.ops.append('G %s %d' % (nm, off))
                # telem.c tl_get: ONE read handle (tl_gh), kept open after a full chunk, closed by a read of < 1024 B (EOF, a short chunk) or a read of another name
                if s.gh is not None and s.gh != nm: s.gh = None
                if s.gh is None and f is not None: s.gh = nm
                if s.gh is None: s.send(b'g' + struct.pack('<IIi', off, 0, -1)); continue
                got = f[off:off + 1024] if off < len(f) else b''
                if len(got) < 1024: s.gh = None                                         # (before the reply: a test reads s.gh as soon as the PC has the answer)
                s.send(b'g' + struct.pack('<IIi', off, 0xFFFFFFFF if s.knobs.get('size_unknown') else len(f), 0) + got)
            elif k == b'F' and d[5:6] == b'G':
                s.gh = None                                                             # tl_scene closes tl_gh first
                s.ops.append('FG ' + d[6:].split(b'\0')[0].decode()); nm = d[6:].split(b'\0')[0].decode()
                ok = nm in s.files; via = 0
                if ok and s.knobs.get('rename_fail') == 'delete_then_fail': s.files.pop('good.xbe', None); ok, via = False, 1
                elif ok: s.files['good.xbe'] = s.files.pop(nm)
                s.send(b'f' + struct.pack('<BBxII', ord('G'), via, 0 if ok else 7, 0))
            elif k == b'X':
                nm = d[5:].split(b'\0')[0].decode(); s.ops.append('X ' + nm); f = s.files.get(nm, b'')
                s.tag = f[4:f.index(b'\n')].decode() if f.startswith(b'TAG:') else 'unknown'; s.silent_until = time.time() + 0.4; s.booting = True
                s.loops_left = s.knobs.get('loops', 0); s.presents = 0
                if s.knobs.get('old_pong'): s.old_tag = s.knobs['old_pong']; s.old_at = time.time() + 0.15     # (the console's silent 3 s, shortened with BOOT_SILENCE: #127)

    def upload(s, d):
        op = d[5:6]; s.ops.append('U' + op.decode())
        rep = lambda st, val: s.send(b'u' + op + b'\0\0' + struct.pack('<II', st, val))
        if op == b'O':
            size, crc = struct.unpack_from('<II', d, 6); nm = d[14:].split(b'\0')[0].decode()
            if s.gh == nm: s.up = None; return rep(1, 0xC0000043)                       # telem.c does not close tl_gh: the write open meets the share-read handle (sharing violation)
            s.up = dict(name=nm, size=size, crc=crc, data=bytearray()); rep(0, 0)
        elif op == b'D':
            u = s.up
            if not u: return rep(5, 0)
            off = struct.unpack_from('<I', d, 6)[0]
            if off != len(u['data']) + u.get('hole', 0): return rep(2, len(u['data']) + u.get('hole', 0))
            if s.knobs.get('drop_tail') and off + len(d) - 10 >= u['size']: u['hole'] = len(d) - 10     # acked, never stored
            else: u['data'] += d[10:]
            rep(0, len(u['data']) + u.get('hole', 0))
        elif op == b'C':
            u = s.up
            if not u: return rep(5, 0)
            crc = zlib.crc32(bytes(u['data'])) & 0xFFFFFFFF
            st = 4 if len(u['data']) != u['size'] else 3 if crc != u['crc'] else 0
            if s.knobs.get('lie_status'): st = 0
            if s.knobs.get('lie_crc'): st, crc = 0, u['crc']
            data = bytes(u['data'])
            if s.knobs.get('disk_short'): data = data[:-s.knobs['disk_short']]          # (telem.c's write path ignores a short NtWriteFile count)
            if s.knobs.get('corrupt_mid') == u['name']: m = len(data) // 2; data = data[:m] + bytes([data[m] ^ 0xFF]) + data[m + 1:]
            s.files[u['name']] = data                                                   # (telem.c writes what it got whatever it then says)
            s.last_up, s.up = u, None; rep(st, crc)


class Wire(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='ds72_'); cls.addClassCleanup(shutil.rmtree, cls.tmp, True); cls.pc = free_port()
        cls.csock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); cls.csock.bind(('127.0.0.2', 0)); cls.cport = cls.csock.getsockname()[1]; cls.addClassCleanup(cls.csock.close)
        ag = os.path.join(cls.tmp, 'agent'); os.makedirs(ag)
        with open(os.path.join(ag, 'config.json'), 'w') as f:
            json.dump({'console_ip': '127.0.0.2', 'bcast': '127.0.0.2', 'console_port': cls.cport, 'bind': '127.0.0.1'}, f)
        with mock.patch.dict(os.environ, {'HW_AGENT_DIR': ag, 'HW_AGENT_PORT': str(cls.pc), 'HW_AGENT_TELEM': os.path.join(cls.tmp, 'telemetry')}):
            spec = importlib.util.spec_from_file_location('xbox_agent_ds72', str(ROOT / 'tools' / 'xbox_agent.py'))
            cls.ag = importlib.util.module_from_spec(spec); spec.loader.exec_module(cls.ag)
        a = cls.ag; a.PROJ, a.MOD, a.MODREL = cls.tmp, os.path.join(cls.tmp, 'mod'), 'mod'
        cls.builds = os.path.join(a.MOD, 'builds'); os.makedirs(cls.builds)
        a.NET = a.Net(); a.QUIET = True
        threading.Thread(target=a.NET.loop, daemon=True).start()
        # #127: c_deploy_net's pacing, the same code with shorter waits (production: 2 s of silence = offline, 1 s boot poll, 3 s hold poll). The fake's
        # silence after an 'X' (Fake.run, 0.4 s) must outlast BOOT_SILENCE or the agent never sees the console go away. Nothing here is a limit a pause can flip:
        # wait_boot stays 20 s and a longer silence only delays the 'back' poll.
        cls.addClassCleanup(setattr, a, 'BOOT_SILENCE', a.BOOT_SILENCE); cls.addClassCleanup(setattr, a, 'BOOT_POLL', a.BOOT_POLL); cls.addClassCleanup(setattr, a, 'HOLD_POLL', a.HOLD_POLL)
        a.BOOT_SILENCE, a.BOOT_POLL, a.HOLD_POLL = 0.2, 0.05, 0.05

    def setUp(self):
        for t in ('t100a', 't200b', 't215p', 't300c'): self.build(t)
        self.fake = None
        try: os.remove(os.path.join(self.ag.AG, 'deployed.txt'))                       # a fresh mirror: the PC-local text file knows nothing
        except OSError: pass

    def tearDown(self):
        if self.fake: self.fake.stop()
        for n in os.listdir(self.builds): os.remove(os.path.join(self.builds, n))

    def copy_build(self, tag, of):
        shutil.copy(os.path.join(self.builds, of + '.xbe'), os.path.join(self.builds, tag + '.xbe'))
        write_sidecar(self.builds, tag)

    def build(self, tag, **kw):
        with open(os.path.join(self.builds, tag + '.xbe'), 'wb') as f: f.write(xbe(tag))
        write_sidecar(self.builds, tag, **kw)

    # ---- #150: an image past the hardware-checked range is not deployed unless the caller says it is getting the proof ----------
    def test_image_past_the_hw_checked_end_is_refused_before_anything_is_sent(self):
        self.build('t140b', image_end=0x46A000)                                         # 11-30: t140b, 0x46A000 over the checked 0x465000
        self.console(xbe('t100a'))
        with self.assertRaisesRegex(DS.Unsafe, r'image_end 0x46a000 is 20480 B past the hardware-checked end 0x465000'): self.deploy('t140b')
        self.assertEqual([o for o in self.fake.ops if o[0] in 'UX'], [], 'something was uploaded or launched')

    def test_known_good_builds_ending_at_0x465000_deploy_even_with_an_old_sidecar_limit(self):
        """t139hw / t086a / t071m end at 0x465000 and carry hw_checked_image_end 0x425000 from before the raise: not refused"""
        self.build('t139h', image_end=0x465000)
        self.console(xbe('t100a'))
        r = self.deploy('t139h'); self.assertTrue([o for o in self.fake.ops if o[0] == 'X']); self.assertEqual(r['steps'][0][0], 'fallback')

    def test_set_good_applies_the_same_image_range_check(self):
        self.build('t140b', image_end=0x46A000); self.build('t139h', image_end=0x465000)
        self.console(xbe('t100a'))
        with self.assertRaisesRegex(DS.Unsafe, r'set_good of t140b refused.*20480 B past'): self.ag.c_set_good({'xbe': 'mod/builds/t140b.xbe'})
        self.assertEqual([o for o in self.fake.ops if o[0] == 'U'], [], 'something was uploaded')
        self.assertEqual(self.ag.c_set_good({'xbe': 'mod/builds/t139h.xbe'})['good.xbe'], 't139h')
        self.assertEqual(self.ag.c_set_good({'xbe': 'mod/builds/t140b.xbe', 'image_range_proof': True})['good.xbe'], 't140b')

    def test_hw_image_end_floor_equals_the_build_tool_constant(self):
        src = (ROOT / 'gate' / 'crates' / 'build' / 'src' / 'flavour.rs').read_text()
        m = re.search(r'HW_IMAGE_END: i64 = (0x[0-9A-Fa-f_]+)', src); self.assertTrue(m)
        self.assertEqual(int(m.group(1).replace('_', ''), 16), DS.HW_IMAGE_END_FLOOR)

    def test_image_past_the_end_deploys_with_the_explicit_proof_flag(self):
        self.build('t140b', image_end=0x46A000)
        self.console(xbe('t100a'))
        r = self.ag.c_deploy_net({'xbe': 'mod/builds/t140b.xbe', 'wait_boot': 20, 'promote_after': 0.05, 'image_range_proof': True})
        self.assertTrue([o for o in self.fake.ops if o[0] == 'X']); self.assertEqual(r['steps'][0][0], 'fallback')

    def test_sidecar_without_the_range_fields_is_refused_too(self):
        self.build('t140c'); write_sidecar(self.builds, 't140c', image_end=None)
        self.console(xbe('t100a'))
        with self.assertRaisesRegex(DS.Unsafe, 'cannot tell'): self.deploy('t140c')
        self.assertEqual([o for o in self.fake.ops if o[0] in 'UX'], [])

    def console(self, good, dev='t100a', **knobs):
        files = {'dev.xbe': xbe(dev) if dev else b''}
        if good is not None: files['good.xbe'] = good
        if not dev: del files['dev.xbe']
        self.fake = Fake(self.cport, self.pc, files, tag=dev or 'none', sock=self.csock, **knobs)
        self.csock.settimeout(0)                                                        # #189: the agent's hellos and retries queued in the shared socket between tests are not this test's
        try:
            while True: self.csock.recvfrom(4096)
        except OSError: pass
        self.csock.settimeout(0.05); self.fake.start()
        self.ag.NET.hello()                                                             # #127: the real hello, now, not at the loop's next 1 s tick
        t0 = time.time()
        while not self.ag.NET.online(2) and time.time() - t0 < 8: time.sleep(0.01)
        self.assertTrue(self.ag.NET.online(2), 'the fake console is not heard')

    def deploy(self, tag='t200b'):
        return self.ag.c_deploy_net({'xbe': 'mod/builds/%s.xbe' % tag, 'wait_boot': 20, 'promote_after': 0.05})

    # ---- 1: the console must confirm the bytes before the launch -------------------------------------------------
    def test_full_upload_is_confirmed_by_the_console_and_launches(self):
        self.console(xbe('t300c'))
        out = self.deploy()
        self.assertEqual([s[0] if isinstance(s, tuple) else s for s in out['steps']][:2], ['fallback', 'upload'])
        up = out['steps'][1][1]; self.assertIn('size on D:', up['verified']); self.assertEqual(up['bytes'], len(xbe('t200b')))
        self.assertIn('X test.xbe', self.fake.ops); self.assertEqual(self.fake.files['dev.xbe'], xbe('t200b'))
        self.assertEqual(self.fake.files['good.xbe'], xbe('t100a'))                     # the old dev.xbe became the fallback

    # ---- #311: every boot after the launch is counted, logged (BOOT lines in agent.log) and judged ------------------------------
    def agent_log(self):
        with open(os.path.join(self.ag.AG, 'agent.log')) as f: return f.read()

    def test_a_clean_deploy_reports_one_boot_and_no_warning(self):
        self.console(xbe('t300c'))
        n0 = len(self.agent_log().splitlines())
        out = self.deploy()
        bs = [x[1] for x in out['steps'] if isinstance(x, tuple) and x[0] == 'boots']
        self.assertEqual(len(bs), 1); self.assertEqual(bs[0]['boots'], 1); self.assertNotIn('warn', bs[0]); self.assertLessEqual(bs[0]['back_after_s'], 30)
        self.assertEqual(bs[0]['seen'][0]['build'], 't200b')
        new = self.agent_log().splitlines()[n0:]
        self.assertEqual(len([l for l in new if ' BOOT #' in l and 'build=t200b' in l]), 1); self.assertFalse([l for l in new if 'WARN boot loop' in l])

    def test_an_old_build_that_never_went_silent_is_not_counted_as_a_boot(self):
        """the console is still heard after the launch (the silence wait timed out: here wait_until returns at once) and the OLD build answers once after the mark"""
        self.console(xbe('t300c'), old_pong='t100a')
        with mock.patch.object(self.ag, 'wait_until', lambda *a, **k: True):
            out = self.deploy()
        bs = [x[1] for x in out['steps'] if isinstance(x, tuple) and x[0] == 'boots'][0]
        self.assertEqual(bs['boots'], 1); self.assertEqual(bs['seen'][0]['build'], 't200b'); self.assertNotIn('warn', bs)
        self.assertTrue([l for l in self.agent_log().splitlines() if ' BOOT #' in l and 'build=t100a' in l], 'the old build answer was not even logged: the test did not exercise the case')

    def test_a_boot_loop_is_counted_logged_and_warned(self):
        self.console(xbe('t300c'), loops=3)
        n0 = len(self.agent_log().splitlines())
        out = self.ag.c_deploy_net({'xbe': 'mod/builds/t200b.xbe', 'wait_boot': 20, 'promote_after': 3})          # (the hold must outlast the three reboots: ~1.5 s)
        bs = [x[1] for x in out['steps'] if isinstance(x, tuple) and x[0] == 'boots'][0]
        self.assertEqual(bs['boots'], 4); self.assertIn('4 boots answered', bs['warn'])
        new = self.agent_log().splitlines()[n0:]
        self.assertEqual(len([l for l in new if ' BOOT #' in l and 'build=t200b' in l]), 4)
        self.assertTrue([l for l in new if 'WARN boot loop: 4 boots' in l])
        self.assertIn('promote dev.xbe', [x[0] for x in out['steps'] if isinstance(x, tuple)])      # not strict: the deploy still completes

    def test_strict_fails_a_boot_loop_before_the_promote(self):
        self.console(xbe('t300c'), loops=3)
        with self.assertRaisesRegex(RuntimeError, r'boot loop: 4 boots answered.*NOT promoted, dev.xbe unchanged'):
            self.ag.c_deploy_net({'xbe': 'mod/builds/t200b.xbe', 'wait_boot': 20, 'promote_after': 3, 'strict': True})
        self.assertEqual(self.fake.files['dev.xbe'], xbe('t100a'))                         # dev.xbe (the autoboot) was never replaced
        self.assertNotIn('FG dev.xbe', self.fake.ops)

    def refused_before_launch(self, **knobs):
        self.console(xbe('t300c'), **knobs)
        with self.assertRaises(DS.Unsafe) as e: self.deploy()
        self.assertIn('UC', self.fake.ops); self.assertFalse([o for o in self.fake.ops if o.startswith('X')], 'the console was told to launch')
        return str(e.exception)

    def test_older_console_that_acks_a_short_file_and_says_ok_is_not_launched(self):
        m = self.refused_before_launch(drop_tail=True, lie_status=True)               # status 0, but its crc is of the short file
        self.assertRegex(m, "console's crc 0x[0-9a-f]+ is not the PC's")

    def test_console_that_echoes_the_pc_crc_but_counts_a_short_file_is_not_launched(self):
        m = self.refused_before_launch(drop_tail=True, lie_crc=True)                  # only the pong's byte counters tell
        self.assertRegex(m, r'counts \d+ of \d+ B')
        self.assertLess(int(m.split('counts ')[1].split(' of')[0]), len(xbe('t200b')))

    def test_console_that_cannot_report_its_upload_counters_is_not_launched(self):
        self.assertIn('no upload counters', self.refused_before_launch(no_counters=True))

    def test_honest_console_short_file_is_refused_by_its_own_size_check(self):
        self.console(xbe('t300c'), drop_tail=True)
        with self.assertRaisesRegex(RuntimeError, 'upload close: status 4'): self.deploy()
        self.assertFalse([o for o in self.fake.ops if o.startswith('X')])

    def test_file_short_on_disk_while_the_console_counts_and_crc_say_ok_is_not_launched(self):
        """#72 round 2: the counters and the close crc mirror what was received, not what reached D:; the 11-29 file was 7,168 B short"""
        m = self.refused_before_launch(disk_short=7168)
        self.assertIn('holds %d B on the console, the PC sent %d (7168 short)' % (len(xbe('t200b')) - 7168, len(xbe('t200b'))), m)

    def test_console_that_cannot_give_a_size_gets_the_whole_file_read_back(self):
        self.console(xbe('t300c'), size_unknown=True)
        self.assertIn('whole file crc', self.deploy()['steps'][1][1]['verified'])
        self.fake.stop(); self.console(xbe('t300c'), size_unknown=True, disk_short=1024)
        with self.assertRaises(DS.Unsafe) as e: self.deploy()
        self.assertFalse([o for o in self.fake.ops if o.startswith('X')]); self.assertIn('crc', str(e.exception))

    def test_final_dev_xbe_is_read_back_whole(self):
        self.console(xbe('t300c'), corrupt_mid='dev.xbe')                               # the promote upload lands with a wrong middle byte
        with self.assertRaisesRegex(DS.Unsafe, 'read back has crc'): self.deploy()

    def test_get_takes_a_limit_so_a_silent_console_does_not_hold_the_agent(self):
        self.console(xbe('t300c')); self.fake.silent_until = time.time() + 30
        t0 = time.time()
        with self.assertRaisesRegex(RuntimeError, 'incomplete'): self.ag.c_get({'name': 'h720boot.flg', 'local': 'mod/telemetry/x.flg', 'limit': 0.5})
        self.assertLess(time.time() - t0, 8)

    # ---- 2: a different, known-good fallback ---------------------------------------------------------------------
    def refused_before_upload(self, good, pattern, tag='t200b', **kw):
        self.console(good, **kw)
        with self.assertRaisesRegex(DS.Unsafe, pattern): self.deploy(tag)
        self.assertEqual([o for o in self.fake.ops if o[0] in 'UX'], [], 'something was uploaded or launched')

    def test_same_build_as_fallback_is_refused_before_anything_is_sent(self):
        self.refused_before_upload(xbe('t200b'), 'holds t200b, the build being deployed')       # the 11-29 incident

    def test_unknown_fallback_is_refused(self):
        self.refused_before_upload(b'not any build of ours' * 500, 'not any known build')

    def test_missing_fallback_is_refused(self):
        self.refused_before_upload(None, 'unreadable on the console')

    def test_banned_fallback_is_refused(self):
        self.refused_before_upload(xbe('t215p'), 'banned build')

    def test_same_bytes_under_another_tag_is_the_same_build(self):
        """#72 round 2: compare crcs, not tag names (a build copied to a new tag, or the first tag by name, is still the same file)"""
        self.copy_build('t200b2', 't200b')
        self.refused_before_upload(xbe('t200b'), 'holds the same bytes|holds t200b2', 't200b2')

    def test_banned_bytes_under_another_tag_stay_banned(self):
        self.copy_build('t0copy', 't215p')                                              # sorts before t215p: it is the tag a crc lookup would name
        self.refused_before_upload(xbe('t215p'), 'banned build')

    def test_fallback_known_by_size_alone_reads_two_chunks_not_the_file(self):
        self.console(xbe('t300c')); out = self.deploy()                                 # t300c is the only build of its size
        self.assertEqual(out['steps'][0][1]['good.xbe'], 't300c')
        self.assertEqual([o for o in self.fake.ops if o.startswith('G good.xbe')], ['G good.xbe 0', 'G good.xbe %d' % ((len(xbe('t300c')) - 1) // 1024 * 1024)])

    def test_fallback_of_the_new_builds_size_is_read_back_whole(self):
        self.console(xbe('t100a')); out = self.deploy()                                 # same size as t200b, t215p...: only the crc can say (t100a, a different build)
        self.assertEqual(out['steps'][0][1]['good.xbe'], 't100a')
        self.assertGreater(len([o for o in self.fake.ops if o.startswith('G good.xbe')]), 30)

    def test_old_dev_xbe_that_is_banned_or_unknown_is_not_kept_as_the_fallback(self):
        for old in (xbe('t215p'), b'some other build' * 3000):
            self.console(xbe('t300c'), dev=None); self.fake.files['dev.xbe'] = old
            out = self.deploy()
            self.assertNotIn('FG dev.xbe', self.fake.ops); self.assertEqual(self.fake.files['good.xbe'], xbe('t300c'))
            self.assertTrue(any(isinstance(s, str) and s.startswith('kept good.xbe: not replaced') for s in out['steps']), out['steps'])
            self.fake.stop()

    def test_dev_xbe_is_kept_as_the_fallback_on_a_fresh_mirror_without_deployed_txt(self):
        self.console(xbe('t300c')); self.assertFalse(os.path.exists(os.path.join(self.ag.AG, 'deployed.txt')))
        self.deploy(); self.assertIn('FG dev.xbe', self.fake.ops); self.assertEqual(self.fake.files['good.xbe'], xbe('t100a'))

    def test_direct_dev_xbe_deploy_is_refused_unless_unguarded(self):
        self.console(xbe('t300c'))
        with self.assertRaisesRegex(DS.Unsafe, 'unguarded=true'): self.ag.c_deploy_net({'xbe': 'mod/builds/t200b.xbe', 'name': 'dev.xbe', 'wait_boot': 20})
        self.assertEqual([o for o in self.fake.ops if o[0] in 'UXF'], [])
        self.ag.c_deploy_net({'xbe': 'mod/builds/t200b.xbe', 'name': 'dev.xbe', 'wait_boot': 20, 'unguarded': True})
        self.assertIn('X dev.xbe', self.fake.ops)

    def test_set_good_after_the_console_deleted_good_xbe_and_failed_the_rename_says_so_and_recovers(self):
        self.console(xbe('t100a'), rename_fail='delete_then_fail')
        with self.assertRaisesRegex(RuntimeError, r'good\.xbe may be MISSING.*good_new\.xbe is the complete.*run set_good again') as e: self.ag.c_set_good({'xbe': 'mod/builds/t300c.xbe'})
        self.assertNotIn('good.xbe', self.fake.files); self.assertEqual(self.fake.files['good_new.xbe'], xbe('t300c'))
        self.fake.knobs.pop('rename_fail')
        self.assertEqual(self.ag.c_set_good({'xbe': 'mod/builds/t300c.xbe'})['good.xbe'], 't300c')
        self.assertEqual(self.fake.files['good.xbe'], xbe('t300c'))

    def test_redeploying_the_installed_dev_build_keeps_the_fallback(self):
        self.console(xbe('t300c'))
        out = self.deploy('t100a')                                                      # dev.xbe already is t100a: copying it over good.xbe would make them the same
        self.assertNotIn('FG dev.xbe', self.fake.ops); self.assertEqual(self.fake.files['good.xbe'], xbe('t300c'))
        self.assertTrue(any(isinstance(s, str) and s.startswith('kept good.xbe') for s in out['steps']))

    def test_good_tag_reads_the_console_file_and_set_good_repairs_a_refusal(self):
        self.console(xbe('t215p'))
        self.assertEqual(self.ag.c_good_tag({})['tag'], 't215p')
        with self.assertRaisesRegex(DS.Unsafe, 'banned'): self.deploy()
        with self.assertRaisesRegex(DS.Unsafe, 'banned'): self.ag.c_set_good({'xbe': 'mod/builds/t215p.xbe'})
        out = self.ag.c_set_good({'xbe': 'mod/builds/t300c.xbe'}); self.assertEqual(out['good.xbe'], 't300c')
        self.assertEqual(self.ag.c_good_tag({})['tag'], 't300c')
        self.assertEqual(self.deploy()['steps'][0][1]['good.xbe'], 't300c')


    # ---- #86: the console's one 'G' read handle (tl_gh) must not stay open on an error path ------------------------------------
    def put(self, name, size, **kw):
        self.console(xbe('t300c'), **kw); self.fake.files[name] = bytes((i * 7 + 3) & 0xFF for i in range(size))

    def assert_name_free(self, name):
        """no read handle on the console, and an upload of `name` is accepted (what telem.c refuses while tl_gh holds the file)"""
        self.assertIsNone(self.fake.gh, 'a read handle is open; console ops %s' % self.fake.ops[-6:])
        for k in ('g_dead', 'size_unknown'): self.fake.knobs.pop(k, None)               # (the upload's own read-back must work)
        p = os.path.join(self.tmp, 'free.bin')
        with open(p, 'wb') as f: f.write(b'x' * 2048)
        self.ag.upload(p, name)

    def test_the_fake_blocks_an_upload_while_a_read_handle_is_open(self):
        self.put('x.bin', 3072); self.ag.console_get1('x.bin', 0)                        # a full chunk: the handle stays open, as in telem.c
        self.assertEqual(self.fake.gh, 'x.bin')
        with self.assertRaisesRegex(RuntimeError, 'upload open failed: status 1 value 0xc0000043'): self.ag.upload(os.path.join(self.builds, 't100a.xbe'), 'x.bin')
        self.ag.console_release('x.bin'); self.assert_name_free('x.bin')

    def test_probe_leaves_no_read_handle_for_any_file_size(self):
        for size in (1, 500, 1023, 1024, 1025, 2048, 3000, 3072):
            self.put('x.bin', size); self.addCleanup(self.fake.stop)
            self.assertEqual(self.ag.console_probe('x.bin')[0], size, size); self.assert_name_free('x.bin'); self.fake.stop()

    def test_probe_without_an_answer_to_the_last_chunk_leaves_no_read_handle(self):
        self.put('x.bin', 3000, g_dead=(2048, 4096))                                     # the read at 0 opens the handle; the last chunk's request is lost
        with mock.patch.object(self.ag, 'GET1_TIMEOUT', 0.15), self.assertRaisesRegex(RuntimeError, 'last chunk'): self.ag.console_probe('x.bin')
        self.assert_name_free('x.bin')

    def test_probe_whose_closing_read_fails_checks_it_and_leaves_no_read_handle(self):
        self.put('x.bin', 3072, g_dead=(3072, 3073))                                     # a full last chunk: the read at the end (which closes the handle) is lost
        with mock.patch.object(self.ag, 'GET1_TIMEOUT', 0.15), self.assertRaisesRegex(RuntimeError, 'closing read'): self.ag.console_probe('x.bin')
        self.assert_name_free('x.bin')

    def test_probe_of_a_file_the_console_cannot_read_leaves_no_read_handle(self):
        self.console(xbe('t300c'))
        with self.assertRaisesRegex(RuntimeError, 'cannot read'): self.ag.console_probe('nothing.bin')
        self.assert_name_free('nothing.bin')

    def test_unknown_size_then_a_failed_whole_read_leaves_no_read_handle(self):
        """size 0xFFFFFFFF: the probe leaves the handle for the whole-file read, which then fails partway"""
        self.put('x.bin', 6000, size_unknown=True, g_dead=(2048, 0xFFFF0000, 'x.bin'))
        with mock.patch.object(self.ag, 'READBACK_LIMIT', 0.5):
            crc, tag, why = self.ag.console_identity('x.bin'); self.assertIsNone(crc); self.assertIn('unreadable on the console', why)
        self.assert_name_free('x.bin')

    def test_deploy_whose_readback_fails_leaves_no_read_handle_on_the_uploaded_name(self):
        self.console(xbe('t300c'), size_unknown=True, g_dead=(2048, 0xFFFF0000, 'test.xbe'))
        with mock.patch.object(self.ag, 'READBACK_LIMIT', 0.5), self.assertRaisesRegex(DS.Unsafe, 'cannot be read back whole'): self.deploy()
        self.assertFalse([o for o in self.fake.ops if o.startswith('X')]); self.assert_name_free('test.xbe')

    # same size, different bytes: a size alone does not make a known build
    def test_same_size_fallback_with_a_different_last_chunk_is_not_known(self):
        good = xbe('t300c'); self.console(good[:-1] + bytes([good[-1] ^ 0xFF]))            # t300c is the only build of 41000 B; its last byte differs
        self.assertEqual(self.ag.console_identity('good.xbe', DS.crc32_file(os.path.join(self.builds, 't200b.xbe')))[1], None)
        self.assertGreater(len([o for o in self.fake.ops if o.startswith('G good.xbe')]), 30)   # the size and the tail disagreed: the whole file was read to say
        self.assertIsNone(self.fake.gh); self.fake.ops.clear()
        with self.assertRaisesRegex(DS.Unsafe, 'not any known build'): self.deploy()
        self.assertEqual([o for o in self.fake.ops if o[0] in 'UX'], [], 'something was uploaded or launched'); self.assertIsNone(self.fake.gh)

    def test_same_size_fallback_that_matches_in_the_last_chunk_is_known_by_two_chunks(self):
        self.console(xbe('t300c'))
        crc, tag, why = self.ag.console_identity('good.xbe', 1); self.assertEqual((tag, why), ('t300c', None))
        self.assertEqual(len([o for o in self.fake.ops if o.startswith('G good.xbe')]), 2)

    # ---- #86 hardware arm 2: the fault hook ------------------------------------------------------------------------------------
    def test_deliberately_bad_uploads_are_refused_before_any_launch(self):
        self.console(xbe('t300c'))
        for fault, pat, missing in (('tail', 'last bytes of D:.*not the PC', 0), ('short', r'counts \d+ of \d+ B', 7168), ('tail', 'last bytes', 0)):     # (the same name three times: no handle is left behind)
            r = self.ag.c_deploy_fault({'xbe': 'mod/builds/t200b.xbe', 'fault': fault})
            self.assertTrue(r['refused']); self.assertFalse(r['launched']); self.assertRegex(r['refusal'], pat); self.assertEqual(r['intact_bytes'] - r['damaged_bytes'], missing)
            self.assertIsNone(self.fake.gh)
        self.assertFalse([o for o in self.fake.ops if o.startswith('X')], 'a launch was sent')
        self.assertEqual(self.fake.files['dev.xbe'], xbe('t100a')); self.assertEqual(self.fake.files['good.xbe'], xbe('t300c'))      # the boot path files were not touched
        self.assertEqual(self.fake.files['fault_test.xbe'][-1], xbe('t200b')[-1] ^ 0xFF)

    def test_fault_hook_refuses_unknown_faults_and_files_outside_builds(self):
        self.console(xbe('t300c'))
        with self.assertRaises(ValueError): self.ag.c_deploy_fault({'xbe': 'mod/builds/t200b.xbe', 'fault': 'x'})
        with self.assertRaises(ValueError): self.ag.c_deploy_fault({'xbe': '/'.join(('mod', 'tools', 'xbox_agent.py')), 'fault': 'tail'})   # (not built as one literal: refcheck reads tree paths)
        self.assertEqual([o for o in self.fake.ops if o[0] in 'UXF'], [])

    def test_fault_hook_that_the_check_does_not_catch_is_an_error(self):
        self.console(xbe('t300c'))
        with mock.patch.object(self.ag, 'verify_upload', return_value='checked nothing'), self.assertRaisesRegex(RuntimeError, 'FAULT NOT CAUGHT'):
            self.ag.c_deploy_fault({'xbe': 'mod/builds/t200b.xbe', 'fault': 'tail'})

    def test_hw_sends_the_fault_hook_only_from_a_job(self):
        import hw
        with mock.patch.object(hw, 'JOB', False), self.assertRaisesRegex(hw.NotSent, 'only from a hw-bridge job'): hw.deploy_fault('t200b')


class Pure(unittest.TestCase):
    def test_fallback_problem(self):
        ban = {7: 't215p'}
        self.assertIsNone(DS.fallback_problem(2, 1, ban))
        for good, why, pat in ((2, None, 'build being deployed'), (7, None, 'banned'), (None, 'unreadable', 'known build'), (9, 'not any known build', 'known build')):
            self.assertRegex(DS.fallback_problem(2, good, ban, why), pat)

    def test_boot_record_parse(self):
        b = struct.pack('<II40s40s', DS.BG_MAGIC, 1, b'test.xbe|t215p', b'dev.xbe|t215p')
        self.assertEqual(DS.parse_boot_flg(b), {'magic_ok': True, 'state': 1, 'state_text': DS.BG_STATES[1], 'attempt': 'test.xbe|t215p', 'known_bad': 'dev.xbe|t215p'})
        self.assertIn('torn', DS.parse_boot_flg(b[:30])['note']); self.assertFalse(DS.parse_boot_flg(b'\0' * 88)['magic_ok'])
        self.assertEqual(DS.parse_boot_flg(b + struct.pack('<I', 1))['strikes'], 1)         # #150: the 92 B record (src/dev/hang.c strikes)

    def test_known_bad_problem_319(self):
        """#319: the guard's known-bad record names dev.xbe|<tag>: a redeploy of that tag boots good.xbe at once (319-d)"""
        rec = DS.parse_boot_flg(struct.pack('<II40s40sIII', DS.BG_MAGIC, 1, b'dev.xbe|t261mrpta', b'dev.xbe|t315', 4, 5, 5))
        self.assertIn('NEW tag', DS.known_bad_problem(rec, 't315'))
        self.assertIsNone(DS.known_bad_problem(rec, 't319f')); self.assertIsNone(DS.known_bad_problem(rec, 't3150'))
        self.assertIsNone(DS.known_bad_problem(DS.parse_boot_flg(bytes(100)), 't315')); self.assertIsNone(DS.known_bad_problem({'note': 'torn'}, 't315'))

    def test_pte_job_refuses_an_unchecked_build_before_touching_the_console(self):
        """#150: the PTE job's first step deploys the build; an image past the checked end needs --image-range-proof, and the refusal comes before hw is imported"""
        d = tempfile.mkdtemp(prefix='ds150p_'); self.addCleanup(shutil.rmtree, d, True); os.makedirs(os.path.join(d, 'builds'))
        for tag, end in (('t140b', 0x46A000), ('t140a', 0x400000)):
            with open(os.path.join(d, 'builds', tag + '.json'), 'w') as f: json.dump({'image_end': end, 'hw_checked_image_end': 0x425000}, f)
        spec = importlib.util.spec_from_file_location('pte_job_150', str(ROOT / 'tools' / 'measure' / 'pte_job.py')); pj = importlib.util.module_from_spec(spec); spec.loader.exec_module(pj)
        b = os.path.join(d, 'builds')
        self.assertIn('--image-range-proof', pj.range_refusal(b, 't140b', False)[0]); self.assertEqual(pj.range_refusal(b, 't140b', True), (None, True))
        self.assertEqual(pj.range_refusal(b, 't140a', False), (None, False))
        with mock.patch.dict(os.environ, {'HW_DATA_DIR': d}), mock.patch.dict(sys.modules, {'hw': None}):       # hw = None: importing it would raise
            self.assertEqual(pj.main(['t140b']), 2)

    def test_image_range_problem(self):
        d = tempfile.mkdtemp(prefix='ds150_'); self.addCleanup(shutil.rmtree, d, True)
        def put(tag, **kw):
            with open(os.path.join(d, tag + '.json'), 'w') as f: json.dump(kw, f)
            return os.path.join(d, tag + '.xbe')
        self.assertIsNone(DS.image_range_problem(put('in', image_end=0x425000, hw_checked_image_end=0x425000)))
        self.assertIsNone(DS.image_range_problem(put('hexstr', image_end='0x400000', hw_checked_image_end='0x425000')))
        self.assertIsNone(DS.image_range_problem(put('floor', image_end=0x465000, hw_checked_image_end=0x425000)))      # #150: the raised end applies to old sidecars
        self.assertIn('4096 B past', DS.image_range_problem(put('out', image_end=0x466000, hw_checked_image_end=0x425000)))
        self.assertIn('4096 B past', DS.image_range_problem(put('out2', image_end=0x486000, hw_checked_image_end=0x485000)))   # a sidecar limit above the floor still rules
        self.assertIn('cannot tell', DS.image_range_problem(put('nolim', image_end=0x400000)))
        self.assertIn('cannot tell', DS.image_range_problem(os.path.join(d, 'nofile.xbe')))

    def test_default_build_is_a_fresh_build_of_main_or_the_installed_one(self):
        d = tempfile.mkdtemp(prefix='ds72g_'); self.addCleanup(shutil.rmtree, d, True)
        git = lambda *a: subprocess.run(('git', '-c', 'user.name=t', '-c', 'user.email=t@t') + a, cwd=d, check=True, capture_output=True, text=True).stdout.strip()
        git('init', '-q', '-b', 'main'); open(os.path.join(d, 'a'), 'w').write('1'); git('add', 'a'); git('commit', '-qm', 'one'); on_main = git('rev-parse', 'HEAD')
        git('update-ref', 'refs/remotes/origin/main', on_main)
        git('checkout', '-qb', 'side'); open(os.path.join(d, 'a'), 'w').write('2'); git('commit', '-qam', 'two'); off_main = git('rev-parse', 'HEAD')
        os.makedirs(os.path.join(d, 'builds'))
        def side(tag, **kw):
            with open(os.path.join(d, 'builds', tag + '.json'), 'w') as f: json.dump(kw, f)
        side('fresh', commit=on_main, dirty=False); side('dated', commit=off_main, dirty=False); side('dirty', commit=on_main, dirty=True); side('nocommit', dirty=False)
        p = lambda tag, dev=None: DS.default_build_problem(tag, os.path.join(d, 'builds'), d, dev)
        self.assertIsNone(p('fresh'))
        self.assertIn('not on origin/main', p('dated')); self.assertIn('dirty', p('dirty')); self.assertIn('no commit', p('nocommit'))
        self.assertIn('missing', p('nosidecar')); self.assertIn('banned', p('t215p', 't215p'))
        self.assertIsNone(p('dated', 'dated'))                                         # the build now installed as dev.xbe is a valid restore
        self.assertIn('not on origin/main', DS.default_build_problem('dated', os.path.join(d, 'builds'), d, 'fresh'))   # ...but only that one

    def test_default_build_check_runs_git_through_wsl_when_the_pc_has_no_git(self):
        """#146: the PC has wsl.exe and no git.exe. With git off PATH the check must go through `wsl.exe -d <distro> --exec git -C <repo>` (the helper hw_bridge
        shares), not refuse with 'git cannot be run'. wsl.exe is a shim that logs its arguments and execs the real git; nothing in default_build_problem is stubbed."""
        d = tempfile.mkdtemp(prefix='ds146_'); self.addCleanup(shutil.rmtree, d, True)
        git = lambda *a: subprocess.run(('git', '-c', 'user.name=t', '-c', 'user.email=t@t') + a, cwd=d, check=True, capture_output=True, text=True).stdout.strip()
        git('init', '-q', '-b', 'main'); open(os.path.join(d, 'a'), 'w').write('1'); git('add', 'a'); git('commit', '-qm', 'one'); on_main = git('rev-parse', 'HEAD')
        git('update-ref', 'refs/remotes/origin/main', on_main)
        git('checkout', '-qb', 'side'); open(os.path.join(d, 'a'), 'w').write('2'); git('commit', '-qam', 'two'); off_main = git('rev-parse', 'HEAD')
        os.makedirs(os.path.join(d, 'builds'))
        for tag, c in (('fresh', on_main), ('dated', off_main)):
            with open(os.path.join(d, 'builds', tag + '.json'), 'w') as f: json.dump({'commit': c, 'dirty': False}, f)
        log = os.path.join(d, 'wsl_calls.log'); shim = os.path.join(d, 'wsl.exe')
        with open(shim, 'w', newline='\n') as f: f.write('#!/bin/bash\necho "$@" >> %s\n[ "$1 $2 $3 $4" = "-d %s --exec git" ] || exit 97\nshift 3\nexec "$@"\n' % (log, DS.WSL_DISTRO))
        os.chmod(shim, 0o755)
        p = lambda tag: DS.default_build_problem(tag, os.path.join(d, 'builds'), d)
        with mock.patch('shutil.which', lambda n, *a, **k: shim if n == 'wsl.exe' else None):          # no git on PATH, only wsl.exe
            self.assertIsNone(p('fresh')); self.assertIn('not on origin/main', p('dated'))
        calls = open(log).read().splitlines()
        self.assertEqual(len(calls), 2, calls)
        self.assertTrue(all(c.startswith('-d %s --exec git -C %s merge-base --is-ancestor ' % (DS.WSL_DISTRO, d)) for c in calls), calls)
        with mock.patch('shutil.which', lambda *a, **k: None):                                         # neither: refused, naming the cause
            self.assertIn('git cannot be run here', p('fresh'))
        import hw_bridge
        self.assertIs(hw_bridge.git_argv, DS.git_argv)                                                 # one helper, not a copy


if __name__ == '__main__':
    unittest.main()
