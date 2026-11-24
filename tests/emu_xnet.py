#!/usr/bin/env python3
"""v2.15-telem10 NETWORK test: runs Halo's REAL XNet code (not Winsock stubs) around the telemetry hooks.
usage: emu_xnet.py builds/<tag>.xbe builds/<tag>.map      (a --telem build)

TX: a UDP datagram as XNet's udp output builds it goes through 0x1B2C25 (IP header + ip_output) -> tl_ipout ->
0x1B3FE9 (TX queue) -> the TX DPC 0x1B40D4 -> the NIC driver 0x1B376F, which writes a TX descriptor; the test
reads the frame the NIC would put on the wire and checks it the way Windows will (ethernet, IPv4 checksum,
UDP ports, payload). RX: a frame as the PC sends it goes through IP input 0x1B2A40 -> udp_input -> tl_udpin
-> socket delivery (0x1B68F9, stubbed). Only kernel imports and the socket delivery are stubbed.
telem1-9 shipped with Winsock stubs only: the frame on the wire was never checked, and it was XNet's
encrypted system-link broadcast (0.0.0.1:3074) - this test is the guard against that class of bug."""
import sys, struct, os, re
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
_syms = os.path.splitext(sys.argv[2])[0] + '.syms'
for _l in open(_syms):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
if 'OCC_telem_my_ip' not in S:
    print('not a telem10+ build: nothing to test'); sys.exit(0)
ok_all = True
def check(name, cond, info=''):
    global ok_all
    ok_all &= bool(cond); print('  %-66s %s %s' % (name, 'OK' if cond else 'FAIL', info))
E.call(S['apply_static_patches'])
check('static patches applied, no mismatches', E.r32(S['static_patch_mismatches']) == 0)

def csum(b):
    if len(b) % 2: b += b'\0'
    s = sum(struct.unpack('!%dH' % (len(b) // 2), b))
    while s >> 16: s = (s & 0xFFFF) + (s >> 16)
    return s
ip4 = lambda a: bytes(int(x) for x in a.split('.'))

# ---- kernel imports (slots hold stub addresses) ----
dpcs = []; delivered = []; secure_in = []; secure_out = []; done = []
def imp(slot, name, nargs, fn=None):
    stub = EMU_STUB + 0xE000 + (slot & 0xFFF); E.w32(slot, stub); E.stubs[stub] = (name, nargs, fn)
imp(0x1D66B8, 'KfRaiseIrql', 0, lambda a: 0)
imp(0x1D66B4, 'KfLowerIrql', 0)
imp(0x1D67B4, 'KeInsertQueueDpc', 3, lambda a: dpcs.append(a) or 1)
imp(0x1D67AC, 'MmGetPhysicalAddress', 1, lambda a: a[0])
imp(0x1D67B0, 'MmLockUnlockBufferPages', 3)
E.stubs[0x1B68F9] = ('udp_deliver', 4, lambda a: delivered.append(E.mem(a[2] + 8, E.mem(a[2] + 4, 2)[0] * 256 + E.mem(a[2] + 5, 1)[0] - 8)))
E.stubs[0x1B30F3] = ('secure_input_3074', 4, lambda a: secure_in.append(a))
E.stubs[0x1B25E1] = ('secure_broadcast_wrap', 3, lambda a: secure_out.append(a))
E.stubs[EMU_STUB + 0xD000] = ('pkt_done', 1, lambda a: done.append(a[0]))
# xboxkrnl export table for kx_export: MmIsAddressValid (174), used by peeks (telem19)
E.w32(0x80010000 + 0x3C, 0x80); E.w32(0x80010000 + 0x80 + 0x78, 0x1000); E.w32(0x80011000 + 0x10, 1); E.w32(0x80011000 + 0x1C, 0x2000)
E.w32(0x80012000 + 4 * 173, 0x80030AE0 - 0x80010000)
E.stubs[0x80030AE0] = ('MmIsAddressValid', 1, lambda a: 1 if (0x10000 <= a[0] < 0x445000 or 0x80000000 <= a[0] < 0x81000000) else 0)

# ---- an XNet instance with just what the TX / RX path reads ----
INST, RING = 0x700000, 0x720000
E.mu.mem_map(INST, 0x100000); E.mu.mem_map(0xFEF00000, 0x1000)
XMAC = bytes.fromhex('0050f2c0ffee')
E.mu.mem_write(INST + 0x1C0, XMAC)
E.w32(INST + 0x200, 8); E.w32(INST + 0x204, RING); E.w32(INST + 0x208, RING + 7 * 8); E.w32(INST + 0x210, RING)

PKT, BUF = 0x730000, 0x731000
def send(payload, dst='255.255.255.255', sport=7720, dport=7720, flags=0):
    """what udp output 0x1B65xx hands 0x1B2C25: pkt {data -> IP header, len, flags}, UDP header filled, csum 0"""
    E.mu.mem_write(BUF, b'\xAA' * 0x800)
    iph = BUF + 0x40
    E.mu.mem_write(iph + 20, struct.pack('!HHHH', sport, dport, 8 + len(payload), 0) + payload)
    E.mu.mem_write(PKT, struct.pack('<IHHII', iph, 20 + 8 + len(payload), flags, 0, EMU_STUB + 0xD000))
    dpcs.clear(); secure_out.clear()
    E.call(0x1B2C25, ecx=INST, args=(PKT, struct.unpack('<I', ip4(dst))[0], 17, 0))
    if not dpcs: return None
    used = E.r32(INST + 0x1FC)
    E.call(0x1B40D4, ecx=INST)                   # the TX DPC
    if E.r32(INST + 0x1FC) != used + 1: return None
    E.w32(INST + 0x1FC, used)                    # the NIC completes it (TX interrupt)
    d = E.r32(INST + 0x210) - 8 if E.r32(INST + 0x210) != RING else RING + 7 * 8
    addr, fl = E.r32(d), E.r32(d + 4)
    return E.mem(addr, (fl & 0xFFFF) + 1), fl

def parse(fr):
    eth_dst, eth_src, et = fr[:6], fr[6:12], struct.unpack('!H', fr[12:14])[0]
    ip = fr[14:34]; ihl = (ip[0] & 15) * 4
    tl = struct.unpack('!H', ip[2:4])[0]
    udp = fr[14 + ihl: 14 + ihl + 8]
    sp, dp, ul, uc = struct.unpack('!HHHH', udp)
    return dict(eth_dst=eth_dst, eth_src=eth_src, et=et, ver=ip[0] >> 4, ihl=ihl, tl=tl, ttl=ip[8], proto=ip[9],
                ipsum_ok=csum(ip) == 0xFFFF, frag=struct.unpack('!H', ip[6:8])[0], src='.'.join(map(str, ip[12:16])),
                dst='.'.join(map(str, ip[16:20])), sp=sp, dp=dp, ul=ul, uc=uc, payload=fr[14 + ihl + 8: 14 + tl], flen=len(fr))

print('== TX before any hello (no console IP, no PC MAC): broadcast')
pl = b'HTLMp' + bytes(range(40))
r = send(pl)
check('datagram reached the NIC TX descriptor (OWN | LASTPACKET)', r and r[1] & 0x80010000 == 0x80010000)
f = parse(r[0])
print('   frame: %s -> %s  %s:%d -> %s:%d  len %d' % (f['eth_src'].hex(':'), f['eth_dst'].hex(':'), f['src'], f['sp'], f['dst'], f['dp'], f['flen']))
check('ethernet: broadcast MAC, source = XNet MAC, type IPv4', f['eth_dst'] == b'\xff' * 6 and f['eth_src'] == XMAC and f['et'] == 0x0800)
check('IPv4: ver 4, IHL 20, TTL 64, no fragment, proto UDP, header checksum valid', f['ver'] == 4 and f['ihl'] == 20 and f['ttl'] == 64 and f['frag'] == 0 and f['proto'] == 17 and f['ipsum_ok'])
check('IP 169.254.77.20 -> 255.255.255.255 (default source until the PC sends one)', f['src'] == '169.254.77.20' and f['dst'] == '255.255.255.255')
check('UDP 7720 -> 7720 (NOT 3074), length, checksum 0, payload intact', f['sp'] == 7720 and f['dp'] == 7720 and f['ul'] == 8 + len(pl) and f['uc'] == 0 and f['payload'] == pl)
check('frame length = 14 + IP total length', f['flen'] == 14 + f['tl'])
check('not routed into the secure system-link wrapper', not secure_out)
check('broadcast counter 1, unicast 0', E.r32(S['OCC_telem_tx_bc']) == 1 and E.r32(S['OCC_telem_tx_uni']) == 0)

print('== RX: the PC hello (what telem_recv / xbox_agent send: limited broadcast from the PC adapter)')
PCMAC = bytes.fromhex('a4c3f0123456'); PCIP = '192.168.12.196'
RXB = 0x740000
def rx(payload, src=PCIP, dst='255.255.255.255', sport=58854, dport=7720, eth_dst=b'\xff' * 6, flags=0x601):
    udp = struct.pack('!HHHH', sport, dport, 8 + len(payload), 0) + payload
    iph = bytearray(struct.pack('!BBHHHBBH4s4s', 0x45, 0, 20 + len(udp), 0x1234, 0, 128, 17, 0, ip4(src), ip4(dst)))
    iph[10:12] = struct.pack('!H', 0xFFFF - csum(bytes(iph)))
    frame = eth_dst + PCMAC + b'\x08\x00' + bytes(iph) + udp
    E.mu.mem_write(RXB, frame)
    sp = 0x50E000; E.mu.mem_write(sp, struct.pack('<IHH', RXB + 14, len(frame) - 14, flags))
    delivered.clear(); secure_in.clear()
    E.call(0x1B2A40, ecx=INST, args=(sp,))
hello = b'HTLMH' + ip4('192.168.12.130')
rx(hello)
check('hello delivered to the socket (stock XNet drops plain UDP)', delivered == [hello])
check('PC IP + MAC learned (tl_udpin)', E.mem(S['OCC_telem_pc_ip'], 4) == ip4(PCIP) and E.mem(S['OCC_telem_pc_mac'], 6) == PCMAC and E.mem(S['OCC_telem_pc_mac_ok'], 1) == b'\x01')
rx(b'hello', dport=9999)
check('plain UDP to another port: stock path (dropped)', not delivered)
rx(b'x' * 40, dport=3074, sport=3074)
check('port 3074 (system link): stock secure input path', len(secure_in) == 1 and not delivered)
E.mu.mem_write(S['OCC_telem_pc_mac_ok'], b'\0')
rx(b'XXXXH', dport=7720)
check('non-HTLM datagram to 7720: delivered but nothing learned', len(delivered) == 1 and E.mem(S['OCC_telem_pc_mac_ok'], 1) == b'\x00')
rx(hello)

print('== TX after the hello: unicast to the PC')
E.mu.mem_write(S['OCC_telem_my_ip'], ip4('192.168.12.130'))     # tl_poll does this from the hello payload
pl = b'HTLM' + struct.pack('<HHII', 1, 16, 7, 1400) + bytes(16 * 64)
r = send(pl)
f = parse(r[0])
print('   frame: %s -> %s  %s:%d -> %s:%d  len %d' % (f['eth_src'].hex(':'), f['eth_dst'].hex(':'), f['src'], f['sp'], f['dst'], f['dp'], f['flen']))
check('ethernet: to the PC MAC from the XNet MAC, type IPv4', f['eth_dst'] == PCMAC and f['eth_src'] == XMAC and f['et'] == 0x0800)
check('IP 192.168.12.130 -> 192.168.12.196, checksum valid, TTL 64', f['src'] == '192.168.12.130' and f['dst'] == PCIP and f['ipsum_ok'] and f['ttl'] == 64)
check('UDP 7720 -> 7720, full 1040-byte batch intact (1082-byte frame)', f['sp'] == 7720 and f['dp'] == 7720 and f['payload'] == pl and f['flen'] == 14 + 20 + 8 + 1040)
check('unicast counter 1', E.r32(S['OCC_telem_tx_uni']) == 1)
for k in range(10): r = send(b'HTLMp' + bytes([k]) * 20)
check('10 more datagrams through the 8-entry TX ring (wraps)', r and parse(r[0])['payload'] == b'HTLMp' + bytes([9]) * 20 and E.r32(INST + 0x210) == RING + 8 * (12 % 8), hex(E.r32(INST + 0x210)))

print('== other traffic stays on stock code')
E.w32(INST + 0x1FC, 0); E.w32(INST + 0x210, RING)
n0 = E.r32(S['OCC_telem_tx_uni']) + E.r32(S['OCC_telem_tx_bc'])
r = send(b'x' * 30, sport=3074, dport=3074, flags=0x100)      # secure (pkt flag bit 0 of byte 7)
check('UDP from port 3074 (system link): not touched by tl_ipout', E.r32(S['OCC_telem_tx_uni']) + E.r32(S['OCC_telem_tx_bc']) == n0)
check('... and it takes the stock secure broadcast path', len(secure_out) == 1)

print('== telem11 raw send: a pong through telem_net_tick -> XNet TX queue -> NIC (no sendto)')
if 'OCC_telem_net_tick' in S:
    E.w32(0x262A78, INST); E.mu.mem_write(0x2F93C4, b'\1')
    E.mu.mem_map(0x900000, 0x100000); heap = [0x900000]
    def exalloc(a):
        r = heap[0]; heap[0] += (a[0] + 0xFFF) & ~0xFFF; return r
    E.w32(0x1D66A0, EMU_STUB + 0xE6A0); E.stubs[EMU_STUB + 0xE6A0] = ('ExAllocatePool', 1, exalloc)
    E.stubs[0x1B102C] = ('socket', 3, lambda a: 0x80E3A000); E.stubs[0x1B0D13] = ('bind', 3, lambda a: 0)
    E.stubs[0x1B01B9] = ('ioctlsocket', 3, lambda a: 0); E.stubs[0x1AF688] = ('GetLastError', 0, lambda a: 10035)
    sends = []; E.stubs[0x1B158C] = ('sendto', 6, lambda a: sends.append(a) or a[2])
    rxq = []
    def recvfrom(a):
        if not rxq: return 0xFFFFFFFF
        d = rxq.pop(0); E.mu.mem_write(a[1], d); E.mu.mem_write(a[4], struct.pack('<HH4s8x', 2, 0xE6E5, ip4(PCIP))); E.w32(a[5], 16); return len(d)
    E.stubs[0x1B157D] = ('recvfrom', 6, recvfrom)
    E.w32(INST + 0x1FC, 0); E.w32(INST + 0x210, RING); dpcs.clear()
    E.call(S['OCC_telem_net_tick'])                                  # opens the socket
    rxq.append(b'HTLMP'); E.call(S['OCC_telem_net_tick'])
    check('pong queued on the TX queue (DPC requested), sendto never called', dpcs and not sends)
    E.call(0x1B40D4, ecx=INST)
    d = E.r32(INST + 0x210) - 8; addr, fl = E.r32(d), E.r32(d + 4); fr = E.mem(addr, (fl & 0xFFFF) + 1); f = parse(fr)
    print('   frame: %s -> %s  %s:%d -> %s:%d  len %d' % (f['eth_src'].hex(':'), f['eth_dst'].hex(':'), f['src'], f['sp'], f['dst'], f['dp'], f['flen']))
    check('raw pong: unicast to the PC MAC/IP from 192.168.12.130:7720, IP checksum ok', f['eth_dst'] == PCMAC and f['eth_src'] == XMAC and f['src'] == '192.168.12.130'
          and f['dst'] == PCIP and f['sp'] == 7720 and f['dp'] == 7720 and f['ipsum_ok'] and f['proto'] == 17 and f['ttl'] == 64)
    check('payload = pong (HTLMp, >= 105 bytes)', f['payload'][:5] == b'HTLMp' and len(f['payload']) >= 105 and f['flen'] == 14 + 20 + 8 + len(f['payload']))
    pkt = addr - 32 + 4                                                # frame at slot+32, pkt struct at slot+4
    done = E.r32(pkt + 12)
    check('slot busy until XNet completes it', E.mem(pkt - 4, 1) == b'\1')
    E.call(done, ecx=INST, args=(pkt,))
    check('completion callback frees the slot', E.mem(pkt - 4, 1) == b'\0')
    for k in range(20): rxq.append(b'HTLMP')
    E.call(S['OCC_telem_net_tick']); E.call(S['OCC_telem_net_tick']); E.call(S['OCC_telem_net_tick'])
    check('16 frames in flight max, the rest dropped and counted', E.r32(S['OCC_telem_tx_drop']) >= 1, E.r32(S['OCC_telem_tx_drop']))

print('== telem13 emergency channel (answered in the RX DPC: works with a hung game thread)')
if 'OCC_telem_dpc_cmd' in S:
    E.w32(INST + 0x1FC, 0); E.w32(INST + 0x210, RING); dpcs.clear(); delivered.clear()
    E.mu.mem_write(S['OCC_telem_pc_mac_ok'], b'\1')
    txb = E.r32(S['OCC_tl_tx'])
    for k in range(16): E.mu.mem_write(txb + k * 1536, b'\0')     # (the previous section left every slot in flight)
    rx(b'HTLMEP')
    check("'EP' consumed in udp_input (not delivered to the socket), reply queued", not delivered and dpcs)
    E.call(0x1B40D4, ecx=INST)
    d = E.r32(INST + 0x210) - 8; addr, fl = E.r32(d), E.r32(d + 4); f = parse(E.mem(addr, (fl & 0xFFFF) + 1))
    check("'eP' liveness reply to the PC (presents, ticks, frame counter, map)", f['payload'][:6] == b'HTLMeP' and len(f['payload']) == 50 and f['dst'] == PCIP, f['payload'][:6])
    E.call(E.r32(addr - 32 + 4 + 12), ecx=INST, args=(addr - 28,))
    E.w32(0x2DE9E4, 0x30316130)
    rx(b'HTLMEM' + struct.pack('<II', 0x2DE9E4, 4))
    E.call(0x1B40D4, ecx=INST)
    d = E.r32(INST + 0x210) - 8; addr, fl = E.r32(d), E.r32(d + 4); f = parse(E.mem(addr, (fl & 0xFFFF) + 1))
    check("'EM' peek from the DPC", f['payload'] == b'HTLMeM' + struct.pack('<I', 0x2DE9E4) + struct.pack('<I', 0x30316130), f['payload'])
print('ALL OK' if ok_all else 'FAILURES'); sys.exit(0 if ok_all else 1)
