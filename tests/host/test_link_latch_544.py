"""#544: the agent never latches heard_from on the console's link-local fallback source (169.254.x), keeps its hellos on the console's subnet adapter,
and logs the last pong's counters at each 5 s silence. Drives the real Net.loop() with a fake receive socket and fake transmit sockets on a virtual clock."""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
with mock.patch.dict(os.environ, {'HW_AGENT_DIR': tempfile.mkdtemp(prefix='t544_'), 'HW_AGENT_PORT': '0', 'HW_AGENT_TELEM': tempfile.mkdtemp(prefix='t544t_')}):
    import xbox_agent as A

CON, FALL, SUBNET, OTHER = '192.168.12.130', '169.254.77.20', '192.168.12.50', '10.0.0.5'


class Stop(Exception): pass


class Clock:
    def __init__(s): s.t = 1.0e9
    def time(s): return s.t
    def __getattr__(s, k): return getattr(__import__('time'), k)


class FakeTx:
    def __init__(s, ip): s.ip = ip; s.sent = []
    def sendto(s, data, to): s.sent.append(data)
    def getsockname(s): return (s.ip, 0)


class FakeRx:
    """a script of (seconds to advance, packet or None); each recvfrom advances the clock, returns the packet (or times out), Stop at the end"""
    def __init__(s, clock, script): s.c = clock; s.script = list(script)
    def recvfrom(s, n):
        if not s.script: raise Stop()
        dt, pkt = s.script.pop(0); s.c.t += dt
        if pkt is None: raise A.socket.timeout()
        return pkt


def pong105(rx, tx, presents, errs=0):
    d = bytearray(105); d[0:4] = A.MAGIC; d[4:5] = b'p'
    struct.pack_into('<4I', d, 5, 1, 0, 0, errs); d[61:66] = b'tbuil'
    struct.pack_into('<III', d, 85, presents, 0, 0); struct.pack_into('<II', d, 97, rx, tx)
    return (bytes(d), (CON, 7720))


class Latch(unittest.TestCase):
    def setUp(s):
        s.clock = Clock(); s.lines = []
        p = [mock.patch.object(A, 'time', s.clock), mock.patch.object(A, 'log', lambda *a: s.lines.append(' '.join(str(x) for x in a))),
             mock.patch.object(A, 'BOOTS', A.BootLog())]
        for x in p: x.start(); s.addCleanup(x.stop)
        s.n = A.Net(); s.addCleanup(s.n.rx.close)
        for t in s.n.tx.values(): t.close()
        s.sub, s.oth = FakeTx(SUBNET), FakeTx(OTHER); s.n.tx = {SUBNET: s.sub, OTHER: s.oth}
        s.n.refresh_tx = lambda: None

    def run_loop(s, script):
        s.n.rx = FakeRx(s.clock, script)
        with s.assertRaises(Stop): s.n.loop()

    def hellos(s, tx): return [d for d in tx.sent if d[4:5] == b'H']

    def test_link_local_packet_is_life_but_not_latched(s):
        s.run_loop([(0.2, pong105(1, 1, 1)[0:1] + ((FALL, 7720),))])
        s.assertIsNone(s.n.st['heard_from']); s.assertGreater(s.n.st['last_rx'], 0)
        s.assertEqual(s.n.target_ip(), CON); s.assertEqual(s.n.best_ip(), SUBNET)
        s.assertTrue(any(FALL in l and 'not latched' in l for l in s.lines)); s.assertFalse(any('console heard at' in l for l in s.lines))

    def test_hellos_keep_reaching_the_subnet_adapter_while_only_the_fallback_answers(s):
        pk = pong105(1, 1, 1)[0]
        s.run_loop([(0.5, (pk, (FALL, 7720)))] + [(0.5, None)] * 8)          # 4.5 s of silence after the fallback packet: still inside the 5 s rule
        s.assertGreaterEqual(len(s.hellos(s.sub)), 4); s.assertIsNone(s.n.st['heard_from'])
        s.assertEqual(s.hellos(s.sub)[-1][5:9], A.ip_bytes(CON))
        s.assertGreaterEqual(len(s.hellos(s.oth)), 4)                         # heard_from unset: hello goes on every adapter, never only a dead one

    def test_best_tx_ignores_a_link_local_heard_from(s):
        s.n.st['heard_from'] = FALL                                           # even if something set it
        s.assertEqual(s.n.target_ip(), CON); s.assertEqual(s.n.best_ip(), SUBNET)

    def test_the_console_ip_latches_as_before_and_talks_on_one_adapter(s):
        s.run_loop([(0.2, (pong105(1, 1, 1)[0], (FALL, 7720))), (0.2, pong105(2, 2, 2))])
        s.assertEqual(s.n.st['heard_from'], CON); s.assertEqual(s.n.best_tx(), [s.sub])
        s.assertTrue(any('console source IP %s -> %s' % (FALL, CON) in l for l in s.lines)); s.assertTrue(any('console heard at %s' % CON in l for l in s.lines))
        n = len(s.oth.sent); s.n.hello(); s.assertEqual(len(s.oth.sent), n)

    def test_silence_logs_the_last_pong_and_adapter(s):
        s.run_loop([(0.2, pong105(1234, 99, 777, 3))] + [(0.5, None)] * 14)
        s.assertIsNone(s.n.st['heard_from'])
        l = [x for x in s.lines if x.startswith('console silent 5 s')]
        s.assertEqual(len(l), 1); s.assertIn('was %s' % CON, l[0]); s.assertIn('adapter=%s' % SUBNET, l[0])
        for w in ('rx=1234', 'tx(uni+bc)=99', 'presents=777', 'sock_errors=3', 'since_last_pkt=5.', 'last_pong_age=5.', 'build=tbuil'): s.assertIn(w, l[0])

    def test_silence_after_fallback_only_traffic_is_logged_once(s):
        s.run_loop([(0.2, (pong105(1, 1, 1)[0], (FALL, 7720)))] + [(0.5, None)] * 16)
        l = [x for x in s.lines if x.startswith('console silent 5 s')]
        s.assertEqual(len(l), 1); s.assertIn('was -', l[0]); s.assertIn('presents=1', l[0])

    def test_link_up_needs_only_a_fresh_rx_not_a_latched_address(s):
        import hw
        s.assertTrue(hw._link_up({'console_heard_from': None, 'rx_age_s': 0.5}))            # alive, answering from 169.254.x only
        s.assertFalse(hw._link_up({'console_heard_from': None, 'rx_age_s': hw.LINK_FRESH_S + 1}))
        s.assertFalse(hw._link_up({'console_heard_from': CON, 'rx_age_s': None}))

    def test_log_line_carries_the_date(s):
        import re
        mock.patch.stopall(); A.QUIET = True
        A.log('probe 544')
        last = open(os.path.join(A.AG, 'agent.log')).read().splitlines()[-1]
        s.assertRegex(last, r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d probe 544$')


if __name__ == '__main__':
    unittest.main()
