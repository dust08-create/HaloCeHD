#!/usr/bin/env python3
"""test_code_poke.py - the PC side of the console agent's CODE POKE (tools/xbox_agent.py c_cpoke, the strict 'w' / 'k' reply routing) and the console
source guards (src/dev/telem.c tl_codepoke exists only inside the TELEM block, with the write-protect recipe of the mod's own patches). Plain unittest, stdlib + the repo's tools.
(hw.py's `poke --code` and the refusal without it: tests/test_hw.py test_poke_into_code_needs_the_code_flag; the console handler itself: tests/emu_telem.py.)"""
import os, re, struct, sys, unittest
from unittest.mock import Mock, patch
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import xbox_agent as agent


class PcAgent(unittest.TestCase):
    def net(s, reply, kind='cpoke'):
        n = Mock(); sent = []
        n.send.side_effect = lambda d: sent.append(d)
        def wait(k, pred, timeout):
            s.assertEqual(k, kind); a = struct.unpack('<I', sent[-1][1:5])[0]; s.assertTrue(pred((a,) + tuple(reply[1:]) if kind == 'cpoke' else (a, reply[1]))); return reply
        n.wait.side_effect = wait
        return n, sent

    def test_cpoke_sends_K_and_returns_the_readback(s):
        n, sent = s.net((0x64F90, 0, bytes.fromhex('c20400')))
        with patch.object(agent, 'NET', n): r = agent.c_cpoke({'addr': '0x64F90', 'hex': 'c20400'})
        s.assertEqual(r, {'addr': '0x64f90', 'readback': 'c20400'}); s.assertEqual(sent[0], b'K' + struct.pack('<II', 0x64F90, 3) + bytes.fromhex('c20400'))

    def test_cpoke_statuses_raise_with_a_name(s):
        for st, word in ((1, 'outside the image'), (2, 'page not present'), (3, 'bad length'), (4, 'read-back differs')):
            n, _ = s.net((0x64F90, st, b''))
            with patch.object(agent, 'NET', n):
                with s.assertRaisesRegex(RuntimeError, word): agent.c_cpoke({'addr': '0x64F90', 'hex': 'c20400'})

    def test_cpoke_no_reply_names_the_missing_build_support(s):
        n = Mock(); n.wait.return_value = None
        with patch.object(agent, 'NET', n):
            with s.assertRaisesRegex(RuntimeError, 'K packet'): agent.c_cpoke({'addr': '0x64F90', 'hex': 'c20400'})

    def test_cpoke_length(s):
        with patch.object(agent, 'NET', Mock()):
            for hx in ('', '00' * 52):
                with s.assertRaises(ValueError): agent.c_cpoke({'addr': '0x64F90', 'hex': hx})

    def test_poke_waits_for_a_poke_reply_not_a_peek_reply(s):
        # 'm' (peek) and 'w' (poke) replies used ONE waiter kind keyed by address: a late 'm' reply could pass as a poke's read-back
        n = Mock(); n.wait.return_value = (0x3B5000, b'\x01')
        with patch.object(agent, 'NET', n): agent.c_poke({'addr': '0x3B5000', 'hex': '01'}); agent.poke_bytes(0x3B5000, b'\x01'); agent.peek_bytes(0x3B5000, 1); agent.c_peek({'addr': '0x3B5000'})
        s.assertEqual([c.args[0] for c in n.wait.call_args_list], ['poke', 'poke', 'peek', 'peek'])

    def feed(s, datagrams, waiters):
        """push REAL datagrams (MAGIC + kind + payload) through Net.loop (the receive path); waiters = [(kind, cond)] -> list of (kind, boxed data or None)"""
        return s._run(datagrams, waiters, (agent.CFG['console_ip'], agent.PORT))[0]

    def feed_st(s, datagrams, frm):
        """the same receive path from address frm, no waiters, no local IPv4 (tx empty) -> the Net's state dict"""
        return s._run(datagrams, [], frm)[1]

    def _run(s, datagrams, waiters, frm):
        import threading
        class Stop(Exception): pass
        net = object.__new__(agent.Net); net.lock = threading.Lock(); net.tx = {}; net.fr = None; net.f = None; net.last_seq = None; net.dumpq = None
        net.st = dict(heard_from=None, last_rx=0.0, last_batch=0.0, last_pong=0.0, pong=None, batches=0, records=0, lost=0, file=None, capture=False, peeks={}, tx_ips=[])
        net.refresh_tx = lambda: None; net.hello = lambda: None; net.send = lambda *a, **k: None
        ws = [(k, c, threading.Event(), []) for k, c in waiters]; net.waiters = list(ws)
        q = list(datagrams)
        class Rx:
            def settimeout(self, t): pass
            def recvfrom(self, n):
                if not q: raise Stop()
                return q.pop(0), frm
        net.rx = Rx()
        with s.assertRaises(Stop): net.loop()
        return [(k, b[0] if b else None) for k, c, ev, b in ws], net.st

    def test_real_datagrams_m_w_k_each_satisfy_only_their_own_waiter(s):
        A, B = 0x64F90, 0x65000
        dg = lambda kind, payload: agent.MAGIC + kind + payload
        any_ = lambda a: (lambda d: d[0] == a)
        W = [('peek', any_(A)), ('poke', any_(A)), ('cpoke', any_(A))]
        old = bytes.fromhex('83ec50'); new = bytes.fromhex('c20400')
        m, w, k = (dg(b'm', struct.pack('<I', A) + old), dg(b'w', struct.pack('<I', A) + new), dg(b'k', struct.pack('<IB', A, 0) + new))
        # a late 'm' reply (old bytes) for the same address: satisfies the peek waiter ONLY (the failure mode that made a poke look "unchanged")
        r = dict(s.feed([m], W)); s.assertEqual(r['peek'], (A, old)); s.assertIsNone(r['poke']); s.assertIsNone(r['cpoke'])
        r = dict(s.feed([w], W)); s.assertEqual(r['poke'], (A, new)); s.assertIsNone(r['peek']); s.assertIsNone(r['cpoke'])
        r = dict(s.feed([k], W)); s.assertEqual(r['cpoke'], (A, 0, new)); s.assertIsNone(r['peek']); s.assertIsNone(r['poke'])
        # all three in a row, 'm' first: the poke waiter still holds out for the 'w' with the new bytes
        r = dict(s.feed([m, w, k], W)); s.assertEqual((r['peek'], r['poke'], r['cpoke']), ((A, old), (A, new), (A, 0, new)))
        r = dict(s.feed([m], [('poke', any_(A))])); s.assertIsNone(r['poke'])
        # another address does not satisfy the waiter, and the peek / poke waiter pair with a different address
        r = dict(s.feed([dg(b'w', struct.pack('<I', B) + new)], W)); s.assertEqual((r['peek'], r['poke'], r['cpoke']), (None, None, None))

    def test_own_K_looping_back_is_not_a_crash_report(s):
        # 'K' is the PC's code poke AND the console's crash report. Without a local IPv4 (no tx key) only OWN_KINDS stops our own K
        crash = agent.MAGIC + b'K' + bytes([2]) + struct.pack('<H', 0) + b'part0'         # u8 parts 2, u16 part 0: recorded, nothing written yet
        own = agent.MAGIC + b'K' + struct.pack('<II', 0x64F90, 3) + bytes.fromhex('c20400')
        st = s.feed_st([own], ('192.168.200.7', agent.PORT)); s.assertNotIn('crash', st); s.assertIsNone(st['heard_from'])
        st = s.feed_st([crash], (agent.CFG['console_ip'], agent.PORT)); s.assertEqual(st['crash']['parts'], {0: b'part0'})


class ConsoleSource(unittest.TestCase):
    def setUp(s): s.src = open(os.path.join(ROOT, 'src', 'dev', 'telem.c')).read()

    def test_code_poke_only_in_the_telem_block(s):
        i = s.src.index('static void tl_codepoke'); head = s.src[:i]
        s.assertEqual(len(re.findall(r'^#ifdef TELEM\b', head, re.M)), 1); s.assertIn('#ifdef TELEM', head[:2000])
        depth = 0
        for ln in head.splitlines():                                       # the function lies inside the file-wide #ifdef TELEM (no #endif closes it before)
            if re.match(r'#\s*if', ln): depth += 1
            elif re.match(r'#\s*endif', ln): depth -= 1
        s.assertGreaterEqual(depth, 1)
        for root, _, files in os.walk(os.path.join(ROOT, 'src')):
            for f in files:
                if f != 'telem.c' and f.endswith(('.c', '.h', '.asm')): s.assertNotIn('tl_codepoke', open(os.path.join(root, f), errors='replace').read(), f)

    def test_write_protect_recipe_and_never_faults(s):
        i = s.src.index('static void tl_codepoke'); fn = s.src[i:s.src.index('static void tl_poll', i)]
        s.assertIn('cli; movl %%cr0', fn); s.assertIn('cr0 & ~0x10000u', fn); s.assertIn('popfl', fn)           # interrupts off, CR0.WP cleared, CR0 + EFLAGS back
        s.assertLess(fn.index('tl_readable(addr, len)'), fn.index('cli; movl'))                                  # the page check comes BEFORE the write window
        s.assertLess(fn.index('addr < TL_CODE_LO'), fn.index('cli; movl'))                                       # so does the range check
        s.assertIn('len > TL_CODE_HI - addr', fn); s.assertNotIn('addr + len', fn)                               # the end is computed without 32-bit overflow
        w = s.src[s.src.index("u32 ro = buf[4] == 'W' && tl_ro(addr, wl);"):][:400]; s.assertIn('!ro &&', w)   # a plain 'W' into a read-only section is refused, never stored
        s.assertEqual(re.findall(r'#define TL_TEXT_(?:LO|HI) (0x[0-9A-F]+)u', s.src), ['0x11000', '0x180E40'])
        import hw                                                          # the PC's table and the console's constants agree
        s.assertEqual(int(re.search(r'#define TL_CODE_HI (0x[0-9A-Fa-f]+)u', s.src).group(1), 16), hw.CODE_MAX)
        ro = s.src[s.src.index('static u32 tl_ro('):]; ro = ro[:ro.index('\n}')]
        names = re.findall(r'tl_overlaps\(a, l, TL_(\w+)_LO, TL_\1_HI\)', ro)
        s.assertEqual(names, ['TEXT', 'LIB', 'RDATA', 'DOLBY'])
        val = lambda nm: int(re.search(r'#define TL_%s (0x[0-9A-Fa-f]+)u' % nm, s.src).group(1), 16)
        s.assertEqual([(val(n + '_LO'), val(n + '_HI')) for n in names], list(hw.CODE_RANGES))

    def test_read_only_ranges_match_the_xbe_section_table(s):
        # every non-writable section of the stock image that a poke can reach is in CODE_RANGES (merged where sections touch), and nothing else
        p = os.path.join(ROOT, 'base', 'defaultHaloCE.xbe')
        if not os.path.exists(p): s.skipTest('base/defaultHaloCE.xbe is local-only')
        with open(p, 'rb') as f: d = f.read()
        base = struct.unpack_from('<I', d, 0x104)[0]; n, hdr = struct.unpack_from('<II', d, 0x11C)
        secs = []
        for i in range(n):
            fl, va, vs = struct.unpack_from('<III', d, hdr - base + 56 * i)
            if fl & 0x2 or fl & 0x4: secs.append((va, va + vs, bool(fl & 1)))     # preloaded or executable: mapped at run time ($$XT / $$XS images are neither)
        import hw
        for lo, hi, writable in secs:
            inside = any(a <= lo and hi <= b for a, b in hw.CODE_RANGES)
            s.assertEqual(inside, not writable, (hex(lo), hex(hi), writable))
        for a, b in hw.CODE_RANGES:                                         # each range starts and ends on read-only section bounds
            s.assertIn(a, [lo for lo, _, w in secs if not w]); s.assertTrue(any(b in (hi, nlo) for (_, hi, w), (nlo, _, _) in zip(secs, secs[1:] + [(0, 0, 0)]) if not w), hex(b))


if __name__ == '__main__':
    unittest.main()
