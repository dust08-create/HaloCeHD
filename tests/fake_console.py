#!/usr/bin/env python3
"""fake_console.py - a stand-in for the console's telemetry side (src/dev/telem.c protocol) on loopback, so
the external console agent can be tested end to end without the Xbox. Same packet formats and upload rules as telem.c
(sequential chunks, status 2 + next offset when out of order, CRC-32 at close); drops a share of incoming
datagrams to exercise the agent's retransmits. After 'X' it goes silent for a few seconds and comes back
reporting the build tag of the uploaded file's name given with --next-tag; 'L' changes the reported map.

  python3 tests/fake_console.py --ip 127.0.0.2 --port 7721 --pc 127.0.0.1:7720 --drop 0.05 --next-tag v2.15-telem11
(agent config.json: console_ip / bcast 127.0.0.2, console_port 7721, bind 127.0.0.1)
"""
import socket, struct, time, random, argparse, zlib
ap = argparse.ArgumentParser()
ap.add_argument('--ip', default='127.0.0.2'); ap.add_argument('--port', type=int, default=7721)
ap.add_argument('--pc', default='127.0.0.1:7720'); ap.add_argument('--drop', type=float, default=0.05)
ap.add_argument('--tag', default='v2.15-telem10'); ap.add_argument('--next-tag', default='v2.15-telem11')
ap.add_argument('--seconds', type=float, default=120)
a = ap.parse_args()
PC = (a.pc.split(':')[0], int(a.pc.split(':')[1]))
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind((a.ip, a.port)); s.settimeout(0.016)
st = dict(play_until=0, play_n=0, cap=False, bseq=0, tag=a.tag, map='levels\\ui\\ui', client=False, files={}, up=None, silent_until=0, map_at=None, map_next=None, rx=0, tx=0, presents=0)
def send(b): st['tx'] += 1; s.sendto(b'HTLM' + b, PC)
def pong():
    rep = b'p' + struct.pack('<4I', st['tx'], 0x0100007F, 0, 0) + struct.pack('<I', 1000 << 8)
    rep += st['map'].encode().ljust(32, b'\0')[:32] + struct.pack('<HH', 2, 3) + st['tag'].encode().ljust(24, b'\0')[:24]
    up = st['up'] or {}
    rep += struct.pack('<5I', st['presents'], up.get('got', 0), up.get('size', 0), st['rx'], st['tx'])
    rep += struct.pack('<BBHIIIII', 0, time.time() < st['play_until'], 0, 0, 0, st['play_n'], st['presents'] // 2, 0)
    send(rep)
def batch(ev=None):
    recs = b''
    for i in range(16):
        r = bytearray(64); r[0] = 1
        if ev and i == 0: r[0] = 3; r[1] = ev
        recs += bytes(r)
    send(b'\x01\x00' + struct.pack('<HII', 16, st['bseq'], 1400) + recs); st['bseq'] += 1
t_end = time.time() + a.seconds
while time.time() < t_end:
    st['presents'] += 1
    if st['map_at'] and time.time() > st['map_at']: st['map'] = st['map_next']; st['map_at'] = None
    if st['cap'] and st['presents'] % 8 == 0: batch()
    try: d, frm = s.recvfrom(2048)
    except socket.timeout: continue
    if time.time() < st['silent_until']: continue                      # rebooting
    if random.random() < a.drop: continue                              # lost on the way
    st['rx'] += 1
    if d[:4] != b'HTLM' or len(d) < 5: continue
    k = d[4:5]
    if k in (b'P', b'H'): pong()                                  # (hello: the real console just learns the PC)
    elif k == b'C' and d[5] == 3:
        on = struct.unpack_from('<I', d, 8)[0]
        if on and not st['cap']: st['cap'] = True; batch(1)
        elif not on and st['cap']: st['cap'] = False; batch(2)
    elif k == b'Y':
        nm = d[5:].split(b'\0')[0].decode()
        if nm in st['files']: st['play_until'] = time.time() + 4; st['play_n'] = (len(st['files'][nm]) - 64) // 24
    elif k == b'G':
        off = struct.unpack_from('<I', d, 5)[0]; nm = d[9:].split(b'\0')[0].decode(); f = st['files'].get(nm)
        if f is None: send(b'g' + struct.pack('<IIi', off, 0, -1))
        else: send(b'g' + struct.pack('<IIi', off, len(f), 0) + f[off:off + 1024])
    elif k == b'L': st['map_next'] = d[5:].split(b'\0')[0].decode(); st['map_at'] = time.time() + 2
    elif k == b'X':
        st['silent_until'] = time.time() + 4; st['tag'] = a.next_tag; st['map'] = 'levels\\ui\\ui'; st['up'] = None
    elif k == b'U':
        op = d[5:6]
        def rep(stt, val): send(b'u' + op + b'\0\0' + struct.pack('<II', stt, val))
        if op == b'O':
            size, crc = struct.unpack_from('<II', d, 6); name = d[14:].split(b'\0')[0].decode()
            st['up'] = dict(name=name, size=size, crc=crc, got=0, data=bytearray()); rep(0, 0)
        elif op == b'D':
            u = st['up']
            if not u: rep(5, 0); continue
            off = struct.unpack_from('<I', d, 6)[0]
            if off != u['got']: rep(2, u['got']); continue
            u['data'] += d[10:]; u['got'] += len(d) - 10; rep(0, u['got'])
        elif op == b'C':
            u = st['up']
            if not u: rep(5, 0); continue
            c = zlib.crc32(bytes(u['data'])) & 0xFFFFFFFF
            stt = 4 if u['got'] != u['size'] else 3 if c != u['crc'] else 0
            st['files'][u['name']] = bytes(u['data']); rep(stt, c)
            print('fake console: %s %d bytes status %d' % (u['name'], u['got'], stt), flush=True)
