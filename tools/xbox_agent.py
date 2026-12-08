#!/usr/bin/env python3
"""xbox_agent.py - the PC end of the closed loop (Windows, plain Python 3, no packages).

    python tools\\xbox_agent.py                 (from mod\\; leave it running)

Does three jobs at once:
  1. TELEMETRY: hellos to the console every second (limited broadcast out of every IPv4 adapter, carrying the
     console's LAN IP), receives the batches it streams (telem10+: unicast UDP 7720 -> this PC) into
     mod\\telemetry\\telem_<date>_<time>.bin, pings it for its counters, sends commands (capture, slow-down,
     A/B slots, peek / poke memory, screenshot, reboot).
  2. CONSOLE FILES: FTP to the dashboard (XBMC) for deploying an .xbe / ini and fetching screenshots / logs,
     and XBMC's web server to launch an .xbe.
  3. MAILBOX: so Claude (or a script) can drive all of it without anyone at the keyboard. A command is a
     JSON file dropped in Halo720Project\\agent\\inbox\\ ; the agent runs it and writes
     agent\\done\\<id>.result.json (and moves the command there). agent\\status.json is rewritten every second,
     agent\\agent.log has everything that happened. Commands: see COMMANDS below / README in agent\\.

Settings live in agent\\config.json (created with defaults on first run; edit, then `restart`).
Windows firewall: inbound UDP 7720 must be allowed for python. If the console's overlay shows T counting
with '*' but this agent never hears it, run once in an ADMIN prompt:
    netsh advfirewall firewall add rule name="Halo720 telemetry" dir=in action=allow protocol=UDP localport=7720
"""
import socket, struct, sys, time, os, json, threading, datetime, ftplib, urllib.request, urllib.parse, base64, traceback, glob, io, queue, zlib, re

MOD = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # this checkout (any folder name)
PROJ = os.path.dirname(MOD)                                                 # ...\Halo720Project (holds agent\)
MODREL = os.path.relpath(MOD, PROJ).replace('\\', '/')                     # this checkout's folder name under PROJ
def ppath(rel):
    """a command's PC path (relative to PROJ) -> absolute; a leading mod/ means this checkout, whatever its folder name.
    Commands come from the inbox, so an absolute path, a drive prefix (C:) or a '..' component is refused (error reply)."""
    rel = str(rel).replace('\\', '/')
    if os.path.isabs(rel) or rel.startswith('/') or any(p == '..' or ':' in p for p in rel.split('/')):
        raise ValueError('path %r: must be relative to %s (no drive or ":", no leading /, no ..)' % (rel, PROJ))
    if rel == 'mod' or rel.startswith('mod/'): rel = MODREL + rel[3:]
    out = os.path.join(PROJ, *rel.split('/'))
    if not os.path.realpath(out).startswith(os.path.realpath(PROJ) + os.sep):           # also a symlink out of PROJ
        raise ValueError('path %r: resolves outside %s' % (rel, PROJ))
    return out
AG = os.environ.get('HW_AGENT_DIR') or os.path.join(PROJ, 'agent')           # (HW_AGENT_DIR / HW_AGENT_PORT: isolated tests, tests/host/test_deploy_safety.py)
INBOX, DONE = os.path.join(AG, 'inbox'), os.path.join(AG, 'done')
TELEM_DIR = os.environ.get('HW_AGENT_TELEM') or os.path.join(MOD, 'telemetry')
for d in (AG, INBOX, DONE, TELEM_DIR): os.makedirs(d, exist_ok=True)
PORT, MAGIC = int(os.environ.get('HW_AGENT_PORT') or 7720), b'HTLM'
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deploy_safety as DS
VERSION = 'agent-29'
QUIET = '--quiet' in sys.argv or os.path.basename(sys.executable).lower().startswith('pythonw')   # no console: log file only

DEFAULT_CFG = {
    'console_ip': '192.168.12.130',     # the Xbox's LAN IP (XBMC's); also used as the console's source IP in game
    'bind': '',                         # PC adapter IP facing the console ('' = hello out of every adapter)
    'ftp_user': 'xbox', 'ftp_pass': 'xbox', 'ftp_port': 21,
    'halo_dir': '',                     # FTP path of the game folder, e.g. '/E/Games/Halo 720p'  (REQUIRED for deploy)
    'xbmc_http_port': 80, 'xbmc_http_user': '', 'xbmc_http_pass': '',
}
CFG_PATH = os.path.join(AG, 'config.json')
def load_cfg():
    c = dict(DEFAULT_CFG)
    if os.path.exists(CFG_PATH):
        try: c.update(json.load(open(CFG_PATH)))
        except Exception as e: print('config.json unreadable (%s): using defaults' % e)
    json.dump(c, open(CFG_PATH, 'w'), indent=2)
    return c
CFG = load_cfg()

LOG_LOCK = threading.Lock()
def log(*a):
    line = '%s %s' % (datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), ' '.join(str(x) for x in a))   # #544: the date too, so agent.log spans are unambiguous
    with LOG_LOCK:
        if not QUIET:
            try: print(line, flush=True)
            except Exception: pass
        try:
            with open(os.path.join(AG, 'agent.log'), 'a') as f: f.write(line + '\n')
        except OSError: pass

def ip_bytes(ip): return socket.inet_aton(ip)

# ------------------------------------------------------------------------------------------------ network
def local_ipv4s():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET): ips.add(info[4][0])
    except OSError: pass
    try:                                                    # the adapter with the route to the console
        t = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); t.connect((CFG['console_ip'], PORT)); ips.add(t.getsockname()[0]); t.close()
    except OSError: pass
    return sorted(ip for ip in ips if not ip.startswith('127.') and not ip.startswith('169.254.'))

def link_local(ip): return ip.startswith('169.254.')                     # #544: the console's own fallback source IP (telem.c) is never where to talk to it

def prefix_len(a, b):
    x = struct.unpack('!I', ip_bytes(a))[0] ^ struct.unpack('!I', ip_bytes(b))[0]
    return 32 - x.bit_length()

from fr_log import Recorder

# packet kinds the PC sends: one heard from any address but the console's is our own send looping back. 'K' is both the PC's code
# poke and the console's crash report (from the console's address); without a local IPv4 (tx key '') only this list catches the loopback.
OWN_KINDS = (b'H', b'C', b'P', b'M', b'W', b'U', b'L', b'X', b'Y', b'G', b'E', b'I', b'O', b'Q', b'Z', b'F', b'K', b'D')

BOOT_WARN_N, BOOT_WARN_S = 2, 30                 # #311: a deploy is suspect when more than this many boots answered, or the new build took longer than this (s) to come back
class BootLog:
    """#311: one row per boot the PC hears, from pong evidence: a new build tag, a changed boot id (the pong carries none yet: None), or `presents`
    going backwards. A row is logged to agent.log when it opens ("BOOT #n ..."). `flaps` counts first-packet-after-silence events (the console
    talks only when asked: a flap is NOT a reboot). The deploy takes a mark() after its launch and reads the rows since."""
    def __init__(s, emit=None, clock=time.time):
        s.rows = []; s.flaps = 0; s.fresh = True; s.emit = emit or (lambda m: None); s.clock = clock; s.lock = threading.Lock()
    def mark(s):
        with s.lock: s.fresh = True; return (len(s.rows), s.flaps)                  # (the first pong after a mark opens a row whatever came before)
    def heard(s):
        with s.lock: s.flaps += 1
    def pong(s, p, ip=''):
        t = s.clock(); b = p.get('build'); bid = p.get('boot'); pr = p.get('presents')
        with s.lock:
            cur = s.rows[-1] if s.rows else None
            new = (cur is None or s.fresh or b != cur['build'] or (bid is not None and bid != cur['boot'])
                   or (bid is None and isinstance(pr, int) and isinstance(cur['presents'], int) and pr < cur['presents']))
            if not new: cur['presents'] = pr; cur['pongs'] += 1; return None
            row = dict(n=len(s.rows) + 1, t=t, hms=time.strftime('%H:%M:%S', time.localtime(t)), ip=ip or '', build=b, boot=bid, presents=pr, pongs=1)
            s.rows.append(row); s.fresh = False
        s.emit('BOOT #%d build=%s boot=%s presents=%s at %s ip=%s' % (row['n'], b or '-', '%08X' % bid if isinstance(bid, int) else '-', pr, row['hms'], row['ip'] or '-'))
        return row
    def since(s, mk):
        with s.lock: return [dict(r) for r in s.rows[mk[0]:]], s.flaps - mk[1]

def new_build_rows(rows, tag):
    """#311: the rows from the first one of the NEW build on: an old build that never went silent after the launch (the 15 s silence wait timed out) answers after the
    mark and would count as a boot of the deploy"""
    for i, r in enumerate(rows):
        if r.get('build') == tag: return rows[i:]
    return []

def boot_summary(rows, flaps, back_after_s, warn_n=BOOT_WARN_N, warn_s=BOOT_WARN_S):
    """#311: the deploy's `boots` step: how many boots answered after the launch, when the new build was back, and a `warn` text when it looks like a loop"""
    out = {'boots': len(rows), 'back_after_s': round(back_after_s), 'flaps': flaps,
           'seen': [{k: r[k] for k in ('n', 'hms', 'build', 'boot', 'presents')} for r in rows]}
    why = []
    if len(rows) > warn_n: why.append('%d boots answered after the launch (more than %d)' % (len(rows), warn_n))
    if back_after_s > warn_s: why.append('back after %.0f s (more than %d s)' % (back_after_s, warn_s))
    if why: out['warn'] = '; '.join(why)
    return out

BOOTS = BootLog(lambda m: log(m))

class Net:
    def __init__(s):
        s.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'): s.rx.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try: s.rx.bind(('', PORT))
        except OSError as e:
            sys.exit('cannot bind UDP %d (%s): is telem_recv.py or another agent still running?' % (PORT, e))
        s.rx.settimeout(0.1)
        s.tx = {}
        s.lock = threading.Lock()
        s.st = dict(heard_from=None, last_rx=0.0, last_batch=0.0, last_pong=0.0, pong=None, batches=0, records=0, lost=0,
                    file=None, capture=False, peeks={}, tx_ips=[])
        s.fr = Recorder(os.path.join(TELEM_DIR, "fr"))
        s.f = None; s.last_seq = None
        s.waiters = []                                      # (kind, cond-fn, event, box)
        s.upq = queue.Queue()                               # upload acks ('u': op, status, value)
        s.fileq = queue.Queue()                             # task 014 scene copy replies ('f': mode, via, status, value)
        s.getq = queue.Queue()                              # file reads ('g': (offset, size, status), data)
        s.dumpq = None                                      # c_dump: bulk peeks
        s.refresh_tx()
    def refresh_tx(s):
        want = [CFG['bind']] if CFG['bind'] else (local_ipv4s() or [''])   # '' = let Windows pick
        for ip in want:
            if ip in s.tx: continue
            try:
                t = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); t.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1); t.bind((ip, 0))
                s.tx[ip] = t
            except OSError as e: log('adapter', ip, 'unusable:', e)
        s.st['tx_ips'] = sorted(ip or '0.0.0.0' for ip in s.tx)
    def best_tx(s):
        """once the console is heard, talk only out of the adapter on its subnet (no duplicate commands)"""
        if not s.tx: return []
        best = s.best_ip()
        return [s.tx[best]] if s.st['heard_from'] or prefix_len(best or '0.0.0.0', s.target_ip()) >= 16 else list(s.tx.values())
    def target_ip(s):
        """#544: the address to match an adapter against: where the console was heard, never a link-local fallback source (169.254.x), else the configured console IP"""
        h = s.st['heard_from']
        return h if h and (not link_local(h) or h == CFG['console_ip']) else CFG['console_ip']
    def best_ip(s):
        tgt = s.target_ip()
        return max(s.tx, key=lambda ip: prefix_len(ip or '0.0.0.0', tgt)) if s.tx else None
    def send(s, payload, all_adapters=False):
        if payload[:1] == b'X' or payload[:2] in (b'EB', b'EX') or (payload[:1] == b'C' and payload[1:2] == b'\x05'):
            GUARD['pause_until'] = time.time() + 150             # we asked for the silence (kexec / reboot)
        for t in (list(s.tx.values()) if all_adapters else s.best_tx()):
            try: t.sendto(MAGIC + payload, (CFG.get('bcast', '255.255.255.255'), CFG.get('console_port', PORT)))
            except OSError as e: log('send failed from', t.getsockname()[0], e)
    def send_ping(s): s.send(b'P')
    def hello(s):
        s.send(b'H' + ip_bytes(CFG['console_ip']), all_adapters=not s.st['heard_from'])
    def cmd(s, c, v): s.send(b'C' + bytes([c, 0, 0]) + struct.pack('<I', v & 0xFFFFFFFF))
    def wait(s, kind, cond, timeout):
        ev = threading.Event(); box = []
        with s.lock: s.waiters.append((kind, cond, ev, box))
        ev.wait(timeout)
        with s.lock:
            s.waiters = [w for w in s.waiters if w[2] is not ev]
        return box[0] if box else None
    def _notify(s, kind, data):
        with s.lock:
            for k, cond, ev, box in s.waiters:
                if k == kind and not ev.is_set() and cond(data): box.append(data); ev.set()
    def newfile(s):
        if s.f: s.f.close()
        name = os.path.join(TELEM_DIR, 'telem_%s.bin' % datetime.datetime.now().strftime('%Y%m%d_%H%M%S'))
        s.f = open(name, 'ab'); s.st['file'] = name; s.last_seq = None; s.st['batches'] = s.st['records'] = s.st['lost'] = 0
        log('capture ->', name)
    def check_silence(s, now):
        """silent 5 s after a packet: forget its address (hello on every adapter again) and log the evidence (#544): the last pong's counters, the age of
        the last packet and pong, and the adapter. presents moving with rx flat = Wi-Fi broadcast loss; presents flat = a console stall."""
        st = s.st
        if not st['last_rx'] or st.get('silent') or now - st['last_rx'] <= 5.0: return
        st['silent'] = True; p = st.get('pong') or {}
        f = lambda k: p.get(k, '-')
        log('console silent 5 s (was %s): since_last_pkt=%.1fs adapter=%s last_pong_age=%s pong rx=%s tx(uni+bc)=%s presents=%s sock_errors=%s build=%s: hello on all adapters'
            % (st['heard_from'] or '-', now - st['last_rx'], s.best_ip() or '-', '%.1fs' % (now - st['last_pong']) if st['last_pong'] else '-',
               f('rx'), f('tx'), f('presents'), f('sock_errors'), f('build')))
        st['heard_from'] = None
    def loop(s):
        t_hello = t_ping = t_tx = 0
        while True:
            now = time.time()
            if now - t_tx > 30: s.refresh_tx(); t_tx = now
            s.check_silence(now)
            if now - t_hello > 1.0: s.hello(); t_hello = now
            if now - t_ping > 2.0: s.send(b'P'); t_ping = now      # also before the console is heard: it only talks when asked
            try: data, frm = s.rx.recvfrom(4096)
            except socket.timeout: continue
            except OSError: continue                            # Windows: ICMP port unreachable echoes
            if data[:4] != MAGIC or len(data) < 5: continue
            k = data[4:5]
            if k in OWN_KINDS and frm[0] != CFG['console_ip']: continue   # our own broadcasts looping back
            if frm[0] in s.tx: continue
            s.st['last_rx'] = now; s.st['silent'] = False                   # any packet is proof of life, even from the fallback address
            if s.st.get('src') != frm[0]:
                log('console source IP %s -> %s%s' % (s.st.get('src') or '-', frm[0], ' (link-local fallback: not latched)' if link_local(frm[0]) and frm[0] != CFG['console_ip'] else ''))
                s.st['src'] = frm[0]
            if s.st['heard_from'] != frm[0] and not (link_local(frm[0]) and frm[0] != CFG['console_ip']):   # #544: never latch 169.254.x: hellos must keep carrying the console IP
                s.st['heard_from'] = frm[0]; BOOTS.heard(); log('console heard at %s:%d' % frm)
            if k == b'R':
                try: s.fr.append(data)
                except OSError as e: log('flight recorder write failed:', e)
                continue
            if k == b'p' and len(data) >= 25:
                st = struct.unpack_from('<4I', data, 5); fl = struct.unpack_from('<I', data, 21)[0]
                s.st['pong'] = dict(batches_sent=st[0], client=socket.inet_ntoa(struct.pack('<I', st[1])), last_err=hex(st[2]),
                                    sock_errors=st[3], capture=bool(fl & 1), slow_pm=fl >> 8)
                if len(data) >= 105:                                                   # telem11 pong
                    s.st['pong'].update(map=data[25:57].split(b'\0')[0].decode('latin-1'), map_type=struct.unpack_from('<H', data, 57)[0],
                                        net_state=struct.unpack_from('<H', data, 59)[0], build=data[61:85].split(b'\0')[0].decode('latin-1'),
                                        presents=struct.unpack_from('<I', data, 85)[0], up_got=struct.unpack_from('<I', data, 89)[0],
                                        up_size=struct.unpack_from('<I', data, 93)[0], rx=struct.unpack_from('<I', data, 97)[0],
                                        tx=struct.unpack_from('<I', data, 101)[0])
                if len(data) >= 129:                                                   # telem12 pong
                    rec_on, play_on, rec_no = struct.unpack_from('<BBH', data, 105)
                    s.st['pong'].update(rec_on=bool(rec_on), play_on=bool(play_on), last_rec=None if rec_no == 0xFFFF else 'rec%04d.inp' % rec_no,
                                        rec_n=struct.unpack_from('<I', data, 109)[0], play_idx=struct.unpack_from('<I', data, 113)[0],
                                        play_n=struct.unpack_from('<I', data, 117)[0], ticks=struct.unpack_from('<I', data, 121)[0],
                                        rec_err=hex(struct.unpack_from('<I', data, 125)[0]))
                s.st['capture'] = bool(fl & 1); s.st['last_pong'] = now
                if 'build' in s.st['pong']: BOOTS.pong(s.st['pong'], frm[0]); promo_note_pong(s.st['pong'])       # #584: the hold of a deferred promote watches every answer
                s._notify('pong', s.st['pong']); continue
            if k == b'K' and len(data) >= 8:                       # telem14 crash report from the console's crash filter
                part, parts = struct.unpack_from('<H', data, 6)[0], data[5]
                cr = s.st.setdefault('crash', {'parts': {}, 'n': parts, 't': now})
                if now - cr['t'] > 30: cr = s.st['crash'] = {'parts': {}, 'n': parts, 't': now}
                cr['parts'][part] = data[8:]
                if len(cr['parts']) == cr['n'] and not cr.get('written'):
                    from crashlog import save_reports
                    saved = save_reports(b''.join(cr['parts'][i] for i in range(cr['n'])), TELEM_DIR, 'crash')
                    fn = saved[0] if saved else None
                    cr['written'] = fn
                    log('CONSOLE CRASH REPORT ->', fn)
                continue
            if k == b'q' and len(data) >= 12:                      # telem16 port I/O reply
                s._notify('io', struct.unpack_from('<HBI', data, 5)); continue
            if k == b'e' and len(data) >= 6:                       # telem13 emergency replies (from the RX DPC)
                s._notify('emerg', data[5:]); continue
            if k == b'z' and len(data) >= 9:                       # telem23 directory listing
                s._notify('dir', (struct.unpack_from('<I', data, 5)[0], data[9:].decode('latin-1'))); continue
            if k == b'd' and len(data) >= 13:                      # #517: delete reply (status, NTSTATUS)
                s._notify('del', struct.unpack_from('<II', data, 5)); continue
            if k == b'g' and len(data) >= 17:
                s.getq.put((struct.unpack_from('<IIi', data, 5), data[17:])); continue
            if k == b'f' and len(data) >= 16:                      # task 014: scene copy reply
                s.fileq.put(struct.unpack_from('<BBxII', data, 5)); continue
            if k == b'u' and len(data) >= 16:
                s.upq.put(struct.unpack_from('<BxxII', data, 5)); continue
            if k in (b'm', b'w') and len(data) >= 9:
                addr = struct.unpack_from('<I', data, 5)[0]
                if s.dumpq is not None and k == b'm': s.dumpq.put((addr, data[9:])); continue
                s._notify('peek' if k == b'm' else 'poke', (addr, data[9:])); continue   # a 'w' (poke) reply satisfies only a poke waiter and an 'm' only a peek waiter (waiters are keyed by address: a late 'm' reply of the read before a poke must not pass as the poke's read-back)
            if k == b'k' and len(data) >= 10:                      # code poke reply: u32 addr, u8 status, bytes read back
                s._notify('cpoke', (struct.unpack_from('<I', data, 5)[0], data[9], data[10:])); continue
            if len(data) < 16: continue
            magic, ver, n, bseq, tpu = struct.unpack_from('<IHHII', data, 0)
            if ver not in (1, 2, 3, 4) or len(data) != 16 + 64 * n: log('bad batch', ver, n, len(data)); continue
            new = any(data[16 + 64 * i] == 3 and data[17 + 64 * i] == 1 for i in range(n))
            if s.f is None or new or (s.last_seq is not None and bseq < s.last_seq): s.newfile()
            if s.last_seq is not None and bseq > s.last_seq + 1: s.st['lost'] += bseq - s.last_seq - 1
            s.last_seq = bseq; s.f.write(data); s.f.flush()
            s.st['batches'] += 1; s.st['records'] += n; s.st['last_batch'] = now
            if any(data[16 + 64 * i] == 3 and data[17 + 64 * i] == 2 for i in range(n)):
                log('capture off: %d batches, %d records, %d lost' % (s.st['batches'], s.st['records'], s.st['lost']))
                s._notify('capoff', s.st['file'])
    def online(s, within=5.0): return time.time() - s.st['last_rx'] < within

# ------------------------------------------------------------------------------------------------ console files
def ftp(timeout=10):
    f = ftplib.FTP(); f.connect(CFG['console_ip'], CFG['ftp_port'], timeout=timeout); f.login(CFG['ftp_user'], CFG['ftp_pass'])
    return f
def ftp_up(timeout=3):
    try:
        f = ftp(timeout); f.quit(); return True
    except Exception: return False
def xbmc_path(ftp_path):                    # '/E/Games/Halo 720p/default.xbe' -> 'E:\Games\Halo 720p\default.xbe'
    p = ftp_path.strip('/').split('/')
    return p[0] + ':\\' + '\\'.join(p[1:])
def xbmc_http(command, parameter=''):
    url = 'http://%s:%d/xbmcCmds/xbmcHttp?command=%s' % (CFG['console_ip'], CFG['xbmc_http_port'], urllib.parse.quote(command))
    if parameter: url += '&parameter=' + urllib.parse.quote(parameter)
    req = urllib.request.Request(url)
    if CFG['xbmc_http_user']:
        req.add_header('Authorization', 'Basic ' + base64.b64encode(('%s:%s' % (CFG['xbmc_http_user'], CFG['xbmc_http_pass'])).encode()).decode())
    return urllib.request.urlopen(req, timeout=8).read().decode('latin-1', 'replace')

def wait_until(fn, timeout, step=1.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if fn(): return True
        time.sleep(step)
    return False

# ------------------------------------------------------------------------------------------------ commands
NET = None
def need_console():
    if not NET.online(6): raise RuntimeError('console not heard in game (no datagram for 6 s)')

def c_status(a): return status_dict()
def c_ping(a):
    NET.send(b'P'); r = NET.wait('pong', lambda d: True, a.get('timeout', 3))
    if r is None: raise RuntimeError('no pong')
    return r
def c_peek(a):
    addr = int(str(a['addr']), 0); n = int(a.get('len', 4))
    NET.send(b'M' + struct.pack('<II', addr, n))
    r = NET.wait('peek', lambda d: d[0] == addr, a.get('timeout', 3))
    if r is None: raise RuntimeError('no reply')
    return {'addr': hex(addr), 'hex': r[1].hex()}
def c_peek_many(a):
    """One mailbox request, sequential existing M/reply exchanges; no console change or UDP flood."""
    reqs = [(int(str(q['addr']), 0), int(q['len'])) for q in a['reads']]
    if not 1 <= len(reqs) <= 128: raise ValueError('peek_many: 1..128 reads')
    if any(not 0x10000 <= addr <= 0xFFFFFFFF or not 1 <= n <= 1024 or addr + n > 0x100000000 for addr, n in reqs):
        raise ValueError('peek_many: valid addresses and 1..1024 bytes per read')
    # #71: pipelined, `window` M requests in flight (the console answers <= 8 datagrams per Present, telem.c tl_poll): one Present
    # for a whole small batch instead of one Present per read. A read without a reply is sent again (read only), twice at most.
    timeout, win = float(a.get('timeout', 3)), max(1, min(6, int(a.get('window', 6))))
    got, fly, nxt = {}, {}, 0
    def arm(i):
        addr, n = reqs[i]; ev = threading.Event(); box = []
        with NET.lock: NET.waiters.append(('peek', lambda d, addr=addr, n=n: d[0] == addr and len(d[1]) == n, ev, box))
        NET.send(b'M' + struct.pack('<II', addr, n)); return ev, box
    def unarm(ev):
        with NET.lock: NET.waiters = [w for w in NET.waiters if w[2] is not ev]
    try:
        while len(got) < len(reqs):
            while nxt < len(reqs) and len(fly) < win: fly[nxt] = list(arm(nxt)) + [time.time(), 1]; nxt += 1
            first = min(fly); fly[first][0].wait(0.05)
            for i, w in list(fly.items()):
                if w[0].is_set(): got[i] = w[1][0][1]; unarm(w[0]); del fly[i]
                elif time.time() - w[2] > timeout:
                    unarm(w[0]); del fly[i]
                    if w[3] >= 3: raise RuntimeError('no reply to the peek at %x (3 tries)' % reqs[i][0])
                    fly[i] = list(arm(i)) + [time.time(), w[3] + 1]
    finally:
        for w in fly.values(): unarm(w[0])
    return {'reads': [{'addr': hex(addr), 'hex': got[i].hex()} for i, (addr, n) in enumerate(reqs)]}

def c_poke(a):
    addr = int(str(a['addr']), 0); data = bytes.fromhex(a['hex'])
    if len(data) > 51: raise ValueError('poke <= 51 bytes')
    NET.send(b'W' + struct.pack('<II', addr, len(data)) + data)
    r = NET.wait('poke', lambda d: d[0] == addr, a.get('timeout', 3))
    if r is None: raise RuntimeError('no reply')
    return {'addr': hex(addr), 'readback': r[1].hex()}
CPOKE_STATUS = {1: 'outside the image range 0x10000..0x1F1260', 2: 'page not present (MmIsAddressValid)', 3: 'bad length (1..51 bytes)', 4: 'read-back differs from the written bytes'}
def c_cpoke(a):
    """write GAME CODE (CR0.WP cleared, interrupts off, on the console: src/dev/telem.c tl_codepoke; telem / study / ptagent builds only).
    {'addr', 'hex' (<= 51 bytes)} -> {'addr', 'readback'}; a status other than 0 raises with its name (nothing is written for 1 / 2 / 3)"""
    addr = int(str(a['addr']), 0); data = bytes.fromhex(a['hex'])
    if not 1 <= len(data) <= 51: raise ValueError('cpoke 1..51 bytes')
    NET.send(b'K' + struct.pack('<II', addr, len(data)) + data)
    r = NET.wait('cpoke', lambda d: d[0] == addr, a.get('timeout', 3))
    if r is None: raise RuntimeError('no reply (a console build without the code poke ignores the K packet: needs a telem / study / ptagent build with the code poke)')
    if r[1]: raise RuntimeError('code poke %#x refused by the console: status %d %s' % (addr, r[1], CPOKE_STATUS.get(r[1], '?')))
    return {'addr': hex(addr), 'readback': r[2].hex()}
def c_slow(a):
    """{'percent': 191, 'mode': 0..7 (bit0 burn at every marker, bit1 minus L2-miss stalls, bit2 burn at every metered region's
    entry / exit = task 152, boot default 5; 1 = the pre-152 model), 'memcyc': cycles/miss}"""
    NET.cmd(1, int(float(a['percent']) * 10))
    if 'mode' in a: NET.cmd(10, int(a['mode']))
    if 'memcyc' in a: NET.cmd(11, int(a['memcyc']))
    return {'sent': True}
def c_ab(a): NET.cmd(4, int(a['slot']) | (1 if a['on'] else 0) << 8); return {'sent': True}
def c_screenshot(a): need_console(); NET.cmd(6, 0); return {'sent': True, 'note': 'D:\\screenshots on the console (fetch from the dashboard: fetch_shots)'}
def c_capture(a):
    """capture for `seconds` (default 20); returns the file. on/off alone with {'on': true|false}."""
    need_console()
    if 'on' in a and 'seconds' not in a: NET.cmd(3, 1 if a['on'] else 0); return {'sent': True}
    NET.cmd(3, 1); t0 = time.time()
    time.sleep(float(a.get('seconds', 20)))
    NET.cmd(3, 0)
    f = NET.wait('capoff', lambda d: True, 5)
    st = NET.st
    return {'file': f or st['file'], 'batches': st['batches'], 'records': st['records'], 'lost': st['lost'], 'seconds': round(time.time() - t0, 1)}
def c_reboot(a):
    need_console(); NET.cmd(5, 0)
    ok = wait_until(lambda: not NET.online(3), 15, 0.5)
    return {'console_silent': ok}
def c_wait(a):
    what, to = a.get('for', 'console'), float(a.get('timeout', 120))
    fn = {'console': lambda: NET.online(3), 'ftp': ftp_up, 'offline': lambda: not NET.online(3) and not ftp_up(2)}[what]
    t0 = time.time(); ok = wait_until(fn, to, 2.0)
    return {'ok': ok, 'waited': round(time.time() - t0, 1)}
def c_ftp_ls(a):
    f = ftp(); out = []
    f.retrlines('LIST ' + a.get('remote', '/'), out.append); f.quit(); return {'list': out}
def c_ftp_get(a):
    f = ftp(); local = ppath(a['local']); os.makedirs(os.path.dirname(local), exist_ok=True)
    with open(local, 'wb') as o: f.retrbinary('RETR ' + a['remote'], o.write)
    f.quit(); return {'local': local, 'bytes': os.path.getsize(local)}
def c_ftp_put(a):
    f = ftp(30); local = ppath(a['local'])
    with open(local, 'rb') as i: f.storbinary('STOR ' + a['remote'], i)
    size = f.size(a['remote']) if a.get('verify', True) else None
    f.quit(); return {'remote': a['remote'], 'bytes': os.path.getsize(local), 'remote_size': size}
def c_launch(a):
    xbe = a.get('xbe') or (CFG['halo_dir'].rstrip('/') + '/default.xbe')
    p = xbmc_path(xbe) if xbe.startswith('/') else xbe
    r = xbmc_http('ExecBuiltIn', 'XBMC.RunXBE(%s)' % p)
    return {'launched': p, 'xbmc': r.strip()[:200]}
def c_fetch_shots(a):
    if not CFG['halo_dir']: raise RuntimeError('config.json halo_dir not set')
    f = ftp(); rd = CFG['halo_dir'].rstrip('/') + '/screenshots'; names = []
    try: names = [n.split('/')[-1] for n in f.nlst(rd)]
    except ftplib.error_perm: pass
    out = os.path.join(MOD, 'screenshots'); os.makedirs(out, exist_ok=True); got = []                  # the capped folder (task #60)
    for n in names:
        if not n.lower().endswith(('.bmp', '.bin')) or os.path.exists(os.path.join(out, n)): continue
        if n.lower().endswith('.bmp') and os.path.exists(os.path.join(out, os.path.splitext(n)[0] + '.png')): continue
        with open(os.path.join(out, n), 'wb') as o: f.retrbinary('RETR %s/%s' % (rd, n), o.write)
        if n.lower().endswith('.bmp'):                                      # task #60: stored as lossless PNG (stdlib), the BMP removed
            import pngio; n = os.path.basename(pngio.shot_to_png(os.path.join(out, n))[0])
        got.append(n)
    f.quit(); return {'fetched': got, 'dir': out}
# ---- #517: the game folder over the telemetry link: a paged listing, an archive of each file, then a delete (the console boots straight into dev.xbe: there is no dashboard FTP) ----
RM_KEEP_FILES = ('default.xbe', 'dev.xbe', 'good.xbe', 'test.xbe', 'halo_hd.ini', 'h720boot.flg', 'crash.log', 'default.tbn', 'fanart.jpg', 'icon.png')    # never removed (hw.py and src/dev/telem.c tl_rm keep the same: tests/host/test_rm_507.py)
RM_KEEP_DIRS = ('maps', 'bink', 'xdemos', '_resources')                         # the game's own folders (a directory is also refused by the console)
RM_ARCHIVE = 'archive/console-1207'                                             # under the project folder: local only, never on GitHub
def rm_refusal(name):
    """why D:\\<name> may not be removed (None when it may): a bare file name only, none of the kept files, not a game folder"""
    if not isinstance(name, str) or not name.strip(): return 'empty name'
    if any(c in name for c in '/\\:*?"<>|') or name.startswith('.') or '..' in name or len(name) > 45 or not name.isascii() or name[-1] in '. ': return '%r: a bare file name in the game folder only (no trailing dot or space)' % name
    low = name.lower().rstrip('. ')
    if low.startswith('default'): return '%s starts with "default" (owner 12-07: anything with default stays)' % name
    if low in RM_KEEP_FILES: return '%s is a kept file (boot chain / config / the game\'s own)' % name
    if low in RM_KEEP_DIRS: return '%s is a game folder' % name
    return None
def dir_all(path='', timeout=4, pages=200):
    """every entry [name, size, 'f'|'d'] of a console folder, as many 'Z' pages as it takes (#517: the console sends whole entries from `skip` on; status 0 = the reply was full, 0x80000006 = the end).
    A console build without the skip count answers the first page again: that is an error here, never an endless loop. Returns (entries, last status, pages)."""
    ents, seen, st = [], set(), 0
    for pg in range(pages):
        got = None
        for _ in range(2):                                                    # a lost datagram: ask once more
            NET.send(b'Z' + path.encode('latin-1') + b'\0' + struct.pack('<I', len(ents)))
            got = NET.wait('dir', lambda d: True, timeout)
            if got is not None: break
        if got is None: raise RuntimeError('no reply to the listing of %r (after %d entries)' % (path, len(ents)))
        st, txt = got; lines = [l.split('\t') for l in txt.split('\n') if l]
        if any(l[0] in seen for l in lines if len(l) == 3): raise RuntimeError('the console lists the same entries again: its build has no listing offset (#517): deploy a build with it')
        for l in lines:
            if len(l) == 3: seen.add(l[0]); ents.append(l)
        if st not in (0, 0x80000006): raise RuntimeError('listing of %r failed after %d entries: console status 0x%08X' % (path, len(ents), st))      # a mid-listing error is no end
        if st or not lines: return ents, st, pg + 1
    raise RuntimeError('listing of %r not finished after %d pages' % (path, pages))
def c_rm(a):
    """{'names': [bare names]}: for each name in the console's game folder: its size from the listing, download over 'G' into RM_ARCHIVE (project folder), the local size must equal the listed
    size, only then the console's 'D' delete, then the listing again must not show it. A refused name (rm_refusal) stops everything before anything is sent; a directory, a missing or empty
    file or a size mismatch is left alone and says why. No reboot."""
    names = a.get('names') or []
    if isinstance(names, str): names = [x for x in names.split(',') if x]
    if not names or len(names) > 60: raise ValueError('names: 1..60 bare file names')
    for n in names:
        why = rm_refusal(n)
        if why: raise ValueError('refused, nothing sent: ' + why)
    need_console(); adir = ppath(RM_ARCHIVE); ents = dir_all('')[0]; have = {e[0].lower(): e for e in ents}; out = {'files': []}
    if 'dev.xbe' not in have or 'good.xbe' not in have: raise RuntimeError('the listing has no dev.xbe and good.xbe: not the game folder, nothing deleted')
    for n in names:
        r = {'name': n, 'deleted': False}; out['files'].append(r); e = have.get(n.lower())
        if not e: r['skipped'] = 'not in the folder'; continue
        if e[2] != 'f': r['skipped'] = 'a directory'; continue
        real = e[0]; size = int(e[1]); r['listed_size'] = size
        if not size: r['skipped'] = 'size 0: not archived, not deleted'; continue
        os.makedirs(adir, exist_ok=True); part = os.path.join(adir, real + '.part')
        try: download_or_release(real, part, 600)
        except Exception as ex: r['skipped'] = 'archive download failed: %s: not deleted' % ex; continue
        got = os.path.getsize(part); r['archived_bytes'] = got
        if got != size: r['skipped'] = 'archive size %d != listed size %d: not deleted' % (got, size); continue
        dest, k = os.path.join(adir, real), 0
        with open(part, 'rb') as fh: new = fh.read()
        def same(p):
            with open(p, 'rb') as fh: return fh.read() == new
        while os.path.exists(dest) and not same(dest): k += 1; dest = os.path.join(adir, '%s.%d' % (real, k))      # an existing archive file is never overwritten: other content (same size or not) gets a numeric suffix
        if os.path.exists(dest): os.remove(part)                                                                       # identical copy already archived
        else: os.replace(part, dest)
        r['archive'] = RM_ARCHIVE + '/' + os.path.basename(dest)
        NET.send(b'D' + real.encode('latin-1') + b'\0'); rep = NET.wait('del', lambda d: True, 5)
        if rep is None: r['skipped'] = 'no reply to the delete (this console build has no delete (#517)?): archived, not known deleted'; continue
        if rep[0]: r['skipped'] = 'the console refused the delete: status %d (1 bad name, 2 kept, 3 open failed, 4 delete refused), NTSTATUS 0x%08X' % (rep[0], rep[1]); continue
        r['deleted'] = True
    out['remaining'] = [e[0] for e in dir_all('')[0]]
    for r in out['files']:
        if r['deleted'] and r['name'].lower() in {x.lower() for x in out['remaining']}: r['deleted'] = False; r['skipped'] = 'still listed after the delete'
    out['count'] = len(out['remaining'])
    bad = [r['name'] for r in out['files'] if not r['deleted']]
    if bad: out['not_deleted'] = bad
    return out
def c_restart(a):
    log('restart requested'); time.sleep(0.5)
    if os.environ.get('HALO720_SUPERVISED'): os._exit(3)               # agent_supervisor.pyw starts it again (new code)
    os.execv(sys.executable, [sys.executable] + sys.argv)
def c_reload_config(a):
    global CFG
    CFG = load_cfg(); NET.tx.clear(); NET.refresh_tx(); return CFG


# ---- telem11: everything over the telemetry link (no dashboard) ----
# #71 (HW 11-29, t006a on the ui map, job 071-link2): KB in flight sets the rate (the console answers in tl_poll, once or twice a Present):
# upload 1 MB window 4 / 8 / 12 = 108 / 180 / 230 KB/s, screenshot 3.6 MB window 8 / 16 / 24 = 179 / 219 / 254 KB/s, no loss. An upload
# window stays under the console's 16 KB socket receive buffer (XNet default cfgSockDefaultRecvBufsizeInK); 'G' requests are ~40 B each.
UP_WINDOW, GET_WINDOW = 12, 24
PROGRESS = [None]                           # #453: a transfer loop bumps it (chunks / bytes done); None = this command does not report progress. The supervisor kills on no change (tools/watchdog_rule.py)
def tick(n): PROGRESS[0] = n
def progress_scope(fn):
    """a transfer loop owns PROGRESS only while it runs: cleared on every exit, so a later wait (deploy_net boot wait) is not judged as 'no progress'"""
    def run(*a, **k):
        try: return fn(*a, **k)
        finally: PROGRESS[0] = None
    run.__name__ = fn.__name__; run.__doc__ = fn.__doc__
    return run
import watchdog_rule as WR
if os.environ.get('HW_AGENT_DIR') and not os.environ.get('HW_STATE_DIR'): os.environ['HW_STATE_DIR'] = AG      # an isolated test agent keeps its state in its own folder, never in the live one's
UPSTATE = WR.state_path(AG, 'upload_state')       # #494: {name: {'crc', 'verified'}}: set unverified BEFORE the first byte of an upload, verified only when verify_upload passed. Outside OneDrive (tmp + replace works there); survives an agent restart
HEARTBEAT = WR.heartbeat_path(AG)                 # #494: the watchdog's liveness + busy signal (supervisor reads it), same path as the supervisor's (watchdog_rule.heartbeat_path)
def upload_state():
    """the record of every upload, {} when there is none yet, or None = UNKNOWN (the file is missing, torn or not an object: nothing can be said about any upload)"""
    try:
        with open(UPSTATE) as f: d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError): return None
def set_upload_state(name, crc, verified):
    d = upload_state() or {}; d[name] = {'crc': '0x%08x' % crc, 'verified': bool(verified)}
    tmp = UPSTATE + '.tmp'
    for i in range(5):
        try:
            with open(tmp, 'w') as f: json.dump(d, f, indent=1)
            os.replace(tmp, UPSTATE); return
        except OSError: time.sleep(0.1 * (i + 1))
    if not verified: raise DS.Unsafe('upload %s: the upload record %s cannot be written, so an interrupted upload could not be told from a good one: nothing uploaded' % (name, UPSTATE))
    log('upload record of %s not written (%s): it stays unverified, so it will not be launched' % (name, UPSTATE))
def launch_problem(name):
    """#494: why launching D:/name is refused, or None. A file whose upload began and was not verified to the end (an agent restart, a failed upload) is never launched. The deploy
    target dev.xbe also needs a VERIFIED record: with the record file missing or unreadable (UNKNOWN) it is refused too. Other names (good.xbe ...) launch unless recorded unverified."""
    d = upload_state(); r = (d or {}).get(name)
    if r is not None and not r.get('verified'):
        return 'D:/%s was being uploaded (crc %s) and that upload was never verified (interrupted by an agent restart, or failed): treat the deploy as failed, not launching it; restore the known good build' % (name, r.get('crc'))
    if name.lower() == 'dev.xbe' and not (r and r.get('verified')):
        return 'D:/dev.xbe has no verified upload record (%s): not launching an unknown build; deploy a known good build first' % ('record file missing or unreadable' if d is None else 'no entry')
    return None
@progress_scope
def upload(local, name, window=UP_WINDOW, chunk=1024, log_every=512 * 1024):
    with open(local, 'rb') as f: data = f.read()
    crc = zlib.crc32(data) & 0xFFFFFFFF
    def ack(op, timeout):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try: r = NET.upq.get(timeout=max(0.01, timeout - (time.time() - t0)))
            except queue.Empty: return None
            if r[0] == ord(op): return r
        return None
    set_upload_state(name, crc, False)                      # #494: before the console sees anything
    while not NET.upq.empty(): NET.upq.get_nowait()
    r = None
    for _ in range(5):
        NET.send(b'UO' + struct.pack('<II', len(data), crc) + name.encode() + b'\0'); r = ack('O', 2.0)
        if r: break
    if not r: raise RuntimeError('upload open: no answer')
    if r[1]: raise RuntimeError('upload open failed: status %d value 0x%x' % (r[1], r[2]))
    acked = sent = 0; t0 = time.time(); stalls = 0; nlog = log_every; rewind = (-1, 0.0)
    while acked < len(data):
        while sent < len(data) and sent - acked < window * chunk:
            NET.send(b'UD' + struct.pack('<I', sent) + data[sent:sent + chunk]); sent += chunk
        r = ack('D', 0.6)
        if r is None:                                       # lost datagram(s): go back to the last ack
            stalls += 1; sent = acked
            if stalls > 40: raise RuntimeError('upload stalled at %d / %d' % (acked, len(data)))
            continue
        stalls = 0
        if r[1] == 0: acked = max(acked, r[2]); tick(acked)
        elif r[1] == 2:                                     # out of order: the console wants r[2]; rewind once per gap
            acked = max(acked, r[2])
            if r[2] != rewind[0] or time.time() - rewind[1] > 0.5: sent = acked; rewind = (r[2], time.time())
        else: raise RuntimeError('upload data failed: status %d at %d' % (r[1], r[2]))
        if acked >= nlog: log('  upload %s: %d / %d KB' % (name, acked // 1024, len(data) // 1024)); nlog += log_every
    for _ in range(5):
        NET.send(b'UC'); r = ack('C', 3.0)
        if r: break
    if not r: raise RuntimeError('upload close: no answer')
    if r[1]: raise RuntimeError('upload close: status %d (3 CRC, 4 size, 6 write) crc 0x%x want 0x%x' % (r[1], r[2], crc))
    how = verify_upload(name, data, crc, r[2])
    set_upload_state(name, crc, True)
    dt = time.time() - t0
    return {'name': name, 'bytes': len(data), 'crc32': hex(crc), 'seconds': round(dt, 1), 'kb_s': round(len(data) / 1024 / max(dt, 0.01)), 'verified': how}
def verify_upload(name, data, crc, closed_crc):
    """#72: never trust the close status alone (11-29: a build 7,168 B short was launched). The console's own counters (the crc it computed at
    close, the pong's telem_up_got / telem_up_size) only mirror what it received, not what reached D:, and its write path ignores a short
    write. So the file on D: is asked for: its size ('G' at 0, the size field of the reply) must be len(data) and its last chunk must be the
    PC's last bytes; the final dev.xbe (and a console that cannot give a size) is read back whole and its crc compared. Returns what was checked."""
    size = len(data)
    if closed_crc != crc: raise DS.Unsafe('upload %s: the console\'s crc 0x%x is not the PC\'s 0x%x: not launching' % (name, closed_crc, crc))
    seen = None
    for _ in range(3):
        p = pong(3)
        if p and p.get('up_got') is not None:
            seen = (p['up_got'], p['up_size'])
            if seen == (size, size): break
        time.sleep(0.3)
    else: raise DS.Unsafe('upload %s: the console counts %s of %d B (got / size): %s; not launching' % (name, seen[0] if seen else '?', size, 'size differs' if seen else 'its pong has no upload counters'))
    try: sz, off, tail = console_probe(name)
    except RuntimeError as e: raise DS.Unsafe('upload %s: D:\\%s cannot be read back to check its size (%s); not launching' % (name, name, e))
    full = name.lower() == 'dev.xbe' or sz == UNKNOWN_SIZE
    if sz != UNKNOWN_SIZE:
        if sz != size: raise DS.Unsafe('upload %s: D:\\%s holds %d B on the console, the PC sent %d (%d short): not launching' % (name, name, sz, size, size - sz))
        if tail != data[off:]: raise DS.Unsafe('upload %s: the last bytes of D:\\%s (from %d) are not the PC\'s: not launching' % (name, name, off))
    if full:
        local = os.path.join(AG, 'upload_probe.bin')
        try:
            for attempt in (1, 2):                           # #402: the same one retry as console_identity (the console already checked the upload's crc)
                try: download_or_release(name, local, READBACK_LIMIT); break
                except RuntimeError as e:
                    if attempt == 2 or 'cannot read' in str(e): raise DS.Unsafe('upload %s: D:\\%s cannot be read back whole (%s); not launching' % (name, name, e))
                    log('verify_upload: read back of %s failed (%s): once more' % (name, e))
            console_release(name)                            # #111: a late duplicate 'G' of a full last chunk would reopen tl_gh on the file after the download ended it
            with open(local, 'rb') as f: got = zlib.crc32(f.read()) & 0xFFFFFFFF
        finally:
            try: os.remove(local)
            except OSError: pass
        if got != crc: raise DS.Unsafe('upload %s: D:\\%s read back has crc 0x%08x, the PC\'s is 0x%08x: not launching' % (name, name, got, crc))
    return 'console crc + byte count + size on D:%s' % (' + whole file crc' if full else ' + last chunk')
UNKNOWN_SIZE = 0xFFFFFFFF
READBACK_LIMIT = 300                                        # s (hard cap; download() also stops after GET_STALL_S without a new chunk): a whole-file read back of a file on D: (verify_upload, console_identity)
GET1_TIMEOUT, GET1_TRIES = 3.0, 3                           # one 'G' read: seconds per try, tries
RELEASE_OFF = 0xFFFFFF00                                    # a read this far past any end of file
def console_release(name):
    """#86: close the console's 'G' read handle on `name`. telem.c tl_get keeps the file it last read open (share-read) until a read that
    returns under 1024 B, and an upload open of that name (FILE_OVERWRITE_IF) is then refused. A read at an offset past the end returns
    0 B, which closes it (tl_get: `got < 1024`); with no handle open it opens the file and closes it again. Best effort, never raises."""
    try: console_get1(name, RELEASE_OFF, tries=2)
    except Exception: pass
def download_or_release(name, local, limit):
    """download() that closes the console's read handle when it fails (a read that stops partway leaves the file open on the console)"""
    try: return download(name, local, limit=limit)
    except BaseException:
        console_release(name); raise
def console_get1(name, off, timeout=None, tries=None):
    """one 'G' read: (size field, status, bytes) or None (no answer). Asked again when it is lost."""
    timeout = GET1_TIMEOUT if timeout is None else timeout
    for _ in range(GET1_TRIES if tries is None else tries):
        while not NET.getq.empty(): NET.getq.get_nowait()
        NET.send(b'G' + struct.pack('<I', off) + name.encode() + b'\0'); t0 = time.time()
        while time.time() - t0 < timeout:
            try: (o, sz, st), d = NET.getq.get(timeout=0.3)
            except queue.Empty: continue
            if o == off: return sz, st, d
    return None
def console_probe(name):
    """(size, offset of the last chunk, the last chunk) of D:\\name from the console's own file size; two 'G' reads, however large. The last
    read also makes the console close its read handle (telem.c tl_get keeps a file open after a full chunk), which would block a later
    write of that name. Size UNKNOWN_SIZE (the console cannot say) has no chunk and leaves the handle for the whole-file read that follows
    (callers use download_or_release). Raises RuntimeError when it cannot be read; #86: whatever fails, the handle is closed first."""
    ok = False
    try:
        r = console_get1(name, 0)
        if r is None: raise RuntimeError('no answer to a read of %s' % name)
        sz, st, d = r
        if st < 0 or sz == 0: raise RuntimeError('console cannot read %s (status 0x%x)' % (name, st & 0xFFFFFFFF))
        if sz == UNKNOWN_SIZE: ok = True; return sz, 0, None
        off = (sz - 1) // 1024 * 1024
        if off:
            r = console_get1(name, off)
            if r is None: raise RuntimeError('no answer to a read of the last chunk of %s' % name)
            d = r[2]
        if sz % 1024 == 0 and console_get1(name, sz) is None:      # a full last chunk leaves the handle open: a read at the end closes it
            raise RuntimeError('no answer to the closing read of %s' % name)
        ok = True; return sz, off, d
    finally:
        if not ok: console_release(name)
def c_upload(a):
    need_console(); return upload(ppath(a['local']), a['name'], int(a.get('window', UP_WINDOW)))
def c_scene_copy(a):
    """task 014 (telem / pta builds): {'op': 'load'|'save', 'name': 'b30_battle'} - the console copies D:\\scene_<name>.bin ->
    d:\\core\\core.bin (load) or d:\\core\\core.bin -> D:\\scene_<name>.bin (save) through a temp file + size check + rename
    (src/dev/telem.c tl_scene). Sent ONCE (a copy is a write: the PC never retries it). Returns the console's {status, value, via}
    (status 0 ok; hw.py explains the others) or {reply: false} when the console never answered: outcome unknown."""
    need_console(); op = a.get('op'); name = str(a.get('name', ''))
    if op not in ('load', 'save'): raise ValueError("op: 'load' or 'save'")
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', name): raise ValueError('name: [A-Za-z0-9_-]{1,32}')
    while not NET.fileq.empty(): NET.fileq.get_nowait()
    mode = b'L' if op == 'load' else b'S'
    NET.send(b'F' + mode + name.encode() + b'\0')
    try: m, via, st, val = NET.fileq.get(timeout=float(a.get('timeout', 30)))
    except queue.Empty: return {'reply': False, 'op': op, 'name': name}
    return {'reply': True, 'op': op, 'name': name, 'mode': chr(m), 'status': st, 'value': val, 'via': via}
def keep_good(name, timeout=30):
    """task 093: console renames D:\\<name> over D:\\good.xbe (telem.c tl_scene mode 'G'). Sent once; {status, value, via} or {reply: False}"""
    while not NET.fileq.empty(): NET.fileq.get_nowait()
    NET.send(b'FG' + name.encode() + b'\0')
    try: m, via, st, val = NET.fileq.get(timeout=timeout)
    except queue.Empty: return {'reply': False}
    return {'reply': True, 'status': st, 'value': '0x%x' % val, 'via': via}
def seed_dev_record(name):
    """#494: dev.xbe has no upload record (fresh state folder, first run after this change, an unreadable record file). Not trusted: the console's own file is identified (console_identity: size + last
    chunk, else the whole-file crc) and recorded VERIFIED only when it is byte-identical to a known, not banned build (builds/<tag>.xbe + .json). Returns None when seeded, else the refusal text.
    A dev.xbe whose upload was cut off (the 12-07 17:28 incident) matches no known build and stays refused. Once per agent life in practice: the record then exists."""
    crc, tag, why = console_identity(name, whole=True)         # dev.xbe is the one file read back whole (#86): a cut-off or damaged middle has the right size and last chunk
    if crc is None or not tag:
        return 'D:/%s has no upload record and is not any known build (%s): not launching; deploy a known good build (ensure_build) first' % (name, why or 'unknown')
    banned = DS.banned_crcs(os.path.join(MOD, 'builds'))
    if crc in banned: return 'D:/%s has no upload record and is the banned build %s: not launching; deploy a known good build first' % (name, banned[crc])
    set_upload_state(name, crc, True); log('upload record of %s seeded from the console: build %s (crc 0x%08x)' % (name, tag, crc)); return None
def c_launch_net(a):
    need_console(); promo_settle('launch_net'); name = a.get('name', 'dev.xbe'); bad = launch_problem(name)       # #584: a pending promote is settled before anything else boots
    if bad and name.lower() == 'dev.xbe' and (upload_state() or {}).get(name) is None: bad = seed_dev_record(name)     # no record at all (first run after the update, a lost record file): ask the console
    if bad: raise DS.Unsafe(bad)
    base = boot_base(); NET.send(b'X' + a.get('name', 'dev.xbe').encode() + b'\0')
    r = await_new_boot(base, float(a.get('boot_wait', BOOT_WAIT_S)), NET.send_ping, pong_wait)
    gone = r['booted'] or not NET.online(BOOT_SILENCE)                            # #580: the new boot answered = the console went away and came back; on the cap, the old silence check
    return {'console_went_silent': gone, 'boot_seen': r['booted'], 'boot_after_s': r['after_s']}
BOOT_WAIT_S = 15                                   # #580: the cap on the wait for the new boot after a launch (the old silence wait's 15 s); a module constant so tests/host can shorten it
BOOT_PING_S = 0.25                                # #580: the ping cadence while a launch waits for the new boot (the agent loop's own ping is every 2 s)
def boot_base():
    """#580: what the console last said before a launch (build, boot id, presents): the new boot is told apart from the old one by these"""
    p = NET.st.get('pong') or {}
    return {'build': p.get('build'), 'boot': p.get('boot'), 'presents': p.get('presents')}
def is_new_boot(p, base, missed=False):
    """#580: does this pong come from a boot other than the one in `base`? A different build tag, a different boot id, or `presents` below the pre-launch value
    (it only rises within a boot). With no pre-launch pong to compare (base has no build) the first pong after a missed ping counts. An old build still answering
    (same tag, same boot id, presents not lower) is NOT a new boot."""
    b = p.get('build'); bid = p.get('boot'); pr = p.get('presents')
    if b is None: return False
    if base.get('build') is None: return missed
    if b != base['build']: return True
    if bid is not None and base.get('boot') is not None and bid != base['boot']: return True
    return isinstance(pr, int) and isinstance(base.get('presents'), int) and pr < base['presents']
def pong_wait(timeout):
    return NET.wait('pong', lambda d: True, timeout)
def await_new_boot(base, cap, ping, get_pong, step=BOOT_PING_S, clock=time.time, sleep=time.sleep):
    """#580: ping every `step` s until a pong from a NEW boot (is_new_boot) or `cap` s: replaces the 15 s wait for 2 s of silence after a launch ('X'), which ran
    out in 4 of 6 relaunches. get_pong(timeout) -> the pong dict or None. -> {'booted', 'after_s', 'pings', 'pong'}; booted False = the cap ran out (a console that never answers)."""
    t0 = clock(); missed = False; n = 0
    while clock() - t0 < cap:
        t = clock(); ping(); n += 1; p = get_pong(step)
        if p:
            if is_new_boot(p, base, missed): return {'booted': True, 'after_s': round(clock() - t0, 2), 'pings': n, 'pong': p}
        else: missed = True
        rest = step - (clock() - t)
        if rest > 0: sleep(rest)
    return {'booted': False, 'after_s': round(clock() - t0, 2), 'pings': n, 'pong': None}
def pong(timeout=3):
    NET.send(b'P'); return NET.wait('pong', lambda d: True, timeout)
def console_identity(name, new_crc=None, whole=False):
    """(crc, tag, why): what D:\\name on the console holds, matched to the known builds. By size first (two 'G' reads, any file size): one
    known build of that size and it is not the build being deployed = that build. The whole file is read back (~20 s) only when the size
    cannot say: several known builds of that size, the new build among them, or a console that cannot report a size. why = None when known.
    whole=True never takes the size shortcut: the file is read back whole and matched by crc (#86: size + last chunk cannot see a wrong middle)."""
    builds = os.path.join(MOD, 'builds')
    try: sz, off, tail = console_probe(name)
    except RuntimeError as e: return None, None, 'unreadable on the console (%s)' % e
    if sz != UNKNOWN_SIZE:
        cand = DS.known_crcs(builds, sz)
        if not cand: return None, None, 'not any known build (%d B)' % sz
        if len(cand) == 1 and new_crc not in cand and not whole:
            crc, tag = next(iter(cand.items()))
            try:
                with open(os.path.join(builds, tag + '.xbe'), 'rb') as f: known = f.read()
            except OSError: known = None
            if known is not None and known[off:] == tail: return crc, tag, None      # #86: the size AND the last chunk (already read) agree; else the whole file says
    local = os.path.join(AG, 'good_probe.xbe')
    try:
        for attempt in (1, 2):                               # #402: one more whole read when the first came up short (a flapping link); the refusal names the last
            try: download_or_release(name, local, READBACK_LIMIT); break
            except RuntimeError as e:
                if attempt == 2 or 'cannot read' in str(e): return None, None, 'unreadable on the console (%s)' % e
                log('console_identity: read of %s failed (%s): once more' % (name, e))
        console_release(name)                                # #111: same late-duplicate 'G' guard as verify_upload
        crc = DS.crc32_file(local)
    finally:
        try: os.remove(local)
        except OSError: pass
    tag = DS.known_crcs(builds).get(crc)
    return crc, tag, None if tag else 'not any known build (crc 0x%08x)' % crc
def check_fallback(tag, new_crc):
    """#72: a deploy of `tag` needs a DIFFERENT, known-good build as D:\\good.xbe, or the boot guard has nothing to fall back to (compared by crc)"""
    crc, good, why = console_identity('good.xbe', new_crc)
    bad = DS.fallback_problem(new_crc, crc, DS.banned_crcs(os.path.join(MOD, 'builds')), why, good, tag)
    if bad: raise DS.Unsafe('deploy of %s refused, nothing uploaded: %s' % (tag, bad))
    return {'good.xbe': good, 'crc32': hex(crc)}
def c_good_tag(a):
    """what D:\\good.xbe is: {tag (None = unknown), crc32, why}"""
    need_console(); crc, tag, why = console_identity('good.xbe'); return {'tag': tag, 'crc32': hex(crc) if crc is not None else None, 'why': why}
def c_set_good(a):
    """{'xbe': 'mod/builds/<tag>.xbe'}: install a known build as
    D:\\good.xbe (upload verified, then renamed over it by the console). The repair when a deploy was refused for its fallback."""
    need_console(); xbe = a['xbe']; tag = os.path.splitext(os.path.basename(xbe))[0]
    if tag in DS.BANNED_BUILDS: raise DS.Unsafe('%s is banned as a fallback' % tag)
    promo_settle('set_good')                                # #584: the promote's keep_good renames over good.xbe too: settle it first, never interleave
    if tag not in DS.known_crcs(os.path.join(MOD, 'builds')).values(): raise DS.Unsafe('%s is not a known build (builds/%s.xbe with its .json)' % (tag, tag))
    up = upload(ppath(xbe), 'good_new.xbe'); r = keep_good('good_new.xbe')
    if r.get('reply') and r.get('status') == 7 and r.get('via') == 1:           # telem.c tl_rename_over: the replace was refused, the old good.xbe deleted, then the rename failed
        raise RuntimeError('set_good: the console deleted the old D:\\good.xbe and then could not rename good_new.xbe to it (%s): good.xbe may be MISSING; '
                           'D:\\good_new.xbe is the complete, verified copy; run set_good again to recover (it uploads and renames again)' % r)
    if not (r.get('reply') and r.get('status') == 0): raise RuntimeError('set_good: the console did not rename good_new.xbe over good.xbe: %s' % r)
    return {'good.xbe': tag, 'upload': up, 'rename': r}
FAULT_NAME = 'fault_test.xbe'                               # never dev.xbe / test.xbe / good.xbe: nothing here can reach the boot path
def c_deploy_fault(a):
    """#86 hardware arm: {'xbe': 'mod/builds/<tag>.xbe', 'fault': 'short' | 'tail'}. A deliberately bad upload that verify_upload must refuse.
    The build is uploaded as D:\\fault_test.xbe the way a deploy does it, except that the console is left holding a DAMAGED copy under that
    name (short: 7,168 B missing, the 11-29 incident; tail: same size, the last byte flipped), and verify_upload is then asked to vouch
    for the INTACT file. It must raise DS.Unsafe; this command never sends 'X' (no launch exists in it), and returns the refusal text.
    If verify_upload accepts the damaged file this raises RuntimeError. hw.py only sends it from a job (hw.py deploy_fault)."""
    need_console(); fault = a.get('fault', 'tail')
    if fault not in ('short', 'tail'): raise ValueError("fault: 'short' or 'tail'")
    src = ppath(a['xbe'])
    if not os.path.normcase(os.path.abspath(src)).startswith(os.path.normcase(os.path.abspath(os.path.join(MOD, 'builds'))) + os.sep): raise ValueError('xbe: a file in mod/builds')
    with open(src, 'rb') as f: data = f.read()
    crc = zlib.crc32(data) & 0xFFFFFFFF
    bad = data[:-7168] if fault == 'short' else data[:-1] + bytes([data[-1] ^ 0xFF])
    alt = os.path.join(AG, 'fault_alt.xbe')
    with open(alt, 'wb') as f: f.write(bad)
    try:
        up = upload(alt, FAULT_NAME)                        # the damaged copy goes up and is, by itself, a clean upload of what it is
        try: how = verify_upload(FAULT_NAME, data, crc, crc)    # ...but the PC meant to send `data`
        except DS.Unsafe as e: return {'fault': fault, 'refused': True, 'launched': False, 'refusal': str(e), 'damaged_upload': up, 'intact_bytes': len(data), 'damaged_bytes': len(bad)}
    finally:
        try: os.remove(alt)
        except OSError: pass
    raise RuntimeError('FAULT NOT CAUGHT: verify_upload accepted a %s upload of %s (%s)' % (fault, FAULT_NAME, how))
BOOT_SILENCE, BOOT_POLL, HOLD_POLL = 2, 1, 3      # #127: c_deploy_net's pacing (s); module constants only so tests/host can shorten the waits, production values as ever
def c_deploy_net(a):
    """{'xbe': 'mod/builds/<tag>.xbe', 'name': 'dev.xbe', 'map': optional, 'strict': true to fail before the promote when the boots WARN fires (#311)} upload over the link -> kexec ->
    wait for the new build to answer (pong build tag == <tag>) -> optional map load"""
    need_console()
    # 11-14 boot-loop guard: a new build uploads as test.xbe and launches from there; dev.xbe (the autoboot) is
    # overwritten only after the new build answered and stayed up 'promote_after' s. A build that hangs at launch
    # leaves dev.xbe = the last good build, so a power cycle comes back. 'name': 'dev.xbe' = the old direct path.
    xbe = a['xbe']; tag = os.path.splitext(os.path.basename(xbe))[0]; name = a.get('name', 'test.xbe'); steps = []
    guarded = name.lower() != 'dev.xbe'
    if not guarded and not a.get('unguarded'): raise DS.Unsafe("name='dev.xbe' overwrites the autoboot with no guard and no fallback check (a bad upload boot-loops the console); pass unguarded=true to do it anyway")
    promo_settle('deploy_net')                                                   # #584: an earlier deploy's pending promote is settled (promoted or refused) before this one touches D:
    new_crc = DS.crc32_file(ppath(xbe))
    if guarded: steps.append(('fallback', check_fallback(tag, new_crc)))       # #72: before anything is uploaded or launched
    steps.append(('upload', upload(ppath(xbe), name, int(a.get('window', UP_WINDOW)))))
    base = boot_base(); mk = BOOTS.mark(); t0 = time.time(); p = None               # #311: every boot that answers from here on is a BOOT line in agent.log (#580: the mark and t0 are the launch's)
    NET.send(b'X' + name.encode() + b'\0'); steps.append('launch ' + name)
    await_new_boot(base, BOOT_WAIT_S, NET.send_ping, pong_wait)                              # #580: the new boot's first pong ends the wait (was: 15 s for 2 s of silence)
    while time.time() - t0 < float(a.get('wait_boot', 120)):
        if NET.online(BOOT_SILENCE):
            p = pong(2)
            if p and p.get('build') == tag: break
        time.sleep(BOOT_POLL)
    back_s = time.time() - t0
    if not p or p.get('build') != tag:
        rows, flaps = BOOTS.since(mk); raise RuntimeError('new build did not come back (last pong %s); boots heard %d, flaps %d; steps %s' % (p, len(rows), flaps, steps))
    steps.append('back as %s after %.0f s (map %s)' % (tag, back_s, p.get('map')))
    hold = float(a.get('promote_after', 30)); defer = guarded and bool(a.get('defer_promote'))
    if guarded and not defer:
        t1 = time.time()
        while time.time() - t1 < hold:
            time.sleep(HOLD_POLL)
            q = pong(3)
            if not q or q.get('build') != tag: raise RuntimeError('new build stopped answering %.0f s after boot: NOT promoted, dev.xbe unchanged; steps %s' % (time.time() - t1, steps))
    rows, flaps = BOOTS.since(mk); rep = boot_summary(new_build_rows(rows, tag), flaps, back_s)             # #311: the whole window, launch to just before the promote
    steps.append(('boots', rep)); log('BOOTS ' + json.dumps(rep))
    if rep.get('warn'):
        log('WARN boot loop: ' + rep['warn'])
        if a.get('strict'): raise RuntimeError('boot loop: %s; NOT promoted, dev.xbe unchanged; steps %s' % (rep['warn'], steps))
    out = {}
    if defer:
        # #584: the deploy returns on the first answer. dev.xbe is NOT touched and deployed.txt is NOT written: the promote is pending (persisted) and runs from the
        # mailbox loop once the build has stayed up `promote_after` s (promo_tick), or at the next command that would boot something else (promo_settle).
        pend = promo_begin(tag, xbe, new_crc, hold, bool(a.get('strict')), int(a.get('window', UP_WINDOW)), {'build': tag, 'boot': p.get('boot'), 'presents': p.get('presents')}, mk, back_s)
        steps.append(('promote pending', promo_view(pend))); out['promote'] = 'pending'
    else:
        if guarded: promote_dev(xbe, new_crc, tag, int(a.get('window', UP_WINDOW)), steps)
        record_deployed(xbe)
    if a.get('map'): steps.append(('map', c_load_map({'map': a['map']})))
    out['steps'] = steps
    return out
def promote_dev(xbe, new_crc, tag, window, steps):
    """the promote of a guarded deploy (sync, or #584 deferred): the old dev.xbe becomes good.xbe, then the tested build is uploaded as dev.xbe (verified like every upload)"""
    # task 093: the old dev.xbe (the last build that ran as the autoboot) becomes good.xbe, the console boot guard's fallback
    # (src/dev/hang.c). A rename on the console ('F' 'G', tl_scene): no third upload; the fallback is a DIFFERENT build from the new
    # dev.xbe (a copy of the new build would hang the same way). Missing dev.xbe / an older build without 'G': logged, not fatal.
    # #72: the old dev.xbe is identified on the console (size / crc), not from the PC's deployed.txt: it only becomes the fallback when it is
    # a known, not banned build that differs from the new one.
    crc, old, why = console_identity('dev.xbe', new_crc)
    bad = DS.fallback_problem(new_crc, crc, DS.banned_crcs(os.path.join(MOD, 'builds')), why, old, tag, who='the old dev.xbe')
    if bad: steps.append('kept good.xbe: not replaced by the old dev.xbe (#72): %s' % bad); log('keep_good skipped: ' + bad)
    else: steps.append(('keep old dev.xbe as good.xbe', keep_good('dev.xbe')))
    steps.append(('promote dev.xbe', upload(ppath(xbe), 'dev.xbe', window)))
def record_deployed(xbe):
    """agent\\deployed.txt = the last completed promotion of dev.xbe (hw.reset_build reads it): written when dev.xbe holds the build, never earlier"""
    with open(os.path.join(AG, 'deployed.txt'), 'a') as f: f.write('%s %s\n' % (datetime.datetime.now().isoformat(), xbe))

# ---- #584: the deferred promote ----
# c_deploy_net(defer_promote=true) returns on the first answer of the new build; dev.xbe (the autoboot) stays the OLD build until the hold is over. The rules (#72 / #86 / #494 stay as they were):
#  - PENDING is one record (PROMO['pend']) persisted to PROMO_STATE (tmp + replace) so it survives an agent restart; a restart restarts the hold on the agent's own watch.
#  - the hold watch (promo_note_pong) sees EVERY pong: another build, a reboot (is_new_boot: boot id / presents back) = never promoted. A silence is not a refusal; nothing answering at the promote time is.
#  - it is settled (promoted when due and healthy, else refused) by promo_tick (mailbox idle), and BEFORE any command that boots something else (promo_settle): never carried across a relaunch.
#  - a refusal / result is a note, drained into the result of the next command (promote_notes) and logged as PROMOTE lines.
PROMO_STATE = WR.state_path(AG, 'promote_pending')
HOLD_GAP_S = 30                                    # only the restart rule: a saved record whose last answer is older than this is refused (a reboot in the gap cannot be ruled out). A silence in the hold itself is NOT a refusal (a level load is silent for 10-20 s)
FINAL_PONG_S = 20                                  # the promote waits up to this long for the build to answer (a level load may still be running at the due time)
PROMO_SAVE_S = 5                                   # the watch rewrites its base (boot id / presents) this often, so a restarted agent can tell a reboot from the same boot
PROMO = {'pend': None, 'notes': [], 'w': None, 'mk': None}
PLOCK = threading.RLock()
SAVE_LOCK = threading.Lock()
BOOT_UPLOAD_NAMES = ('dev.xbe', 'test.xbe', 'good.xbe')
def boots_something(a):
    """does command `a` (re)boot, replace or rename a boot file? Then a pending promote must be settled before it runs"""
    c = a.get('cmd')
    if c in ('launch_net', 'deploy_net', 'set_good', 'reboot', 'erelaunch', 'ereset', 'crashtest', 'launch'): return True
    if c == 'upload': return str(a.get('name', '')).lower() in BOOT_UPLOAD_NAMES
    if c == 'ccmd':
        try: return int(str(a.get('n')), 0) in (5, 16)          # the raw reboot / crash commands (c_reboot, c_crashtest)
        except ValueError: return False
    return False
def promo_save():
    with PLOCK: d = {'pend': PROMO['pend'], 'notes': list(PROMO['notes'])}
    tmp = PROMO_STATE + '.tmp'
    with SAVE_LOCK:                                                     # L1: the link thread (note_pong) and the mailbox thread both save: one tmp file at a time
        for i in range(5):
            try:
                with open(tmp, 'w') as f: json.dump(d, f, indent=1)
                os.replace(tmp, PROMO_STATE); return True
            except OSError: time.sleep(0.1 * (i + 1))
    log('PROMOTE record %s not written: a pending promote would not survive an agent restart (it is then simply never promoted)' % PROMO_STATE); return False
def promo_view(pend):
    """what `status` and the deploy result show: {tag, since, due, due_in_s}"""
    if not pend: return None
    now = time.time()
    return {'tag': pend['tag'], 'since': pend['since_iso'], 'due': datetime.datetime.fromtimestamp(pend['due']).isoformat(timespec='seconds'),
            'due_in_s': round(max(0.0, pend['due'] - now), 1), 'strict': pend['strict'], 'restored': bool(pend.get('restored'))}
def promo_status():
    with PLOCK: return {'pending': promo_view(PROMO['pend']), 'notes': list(PROMO['notes'])[-3:]}
def promo_note(msg):
    with PLOCK: PROMO['notes'].append('%s %s' % (time.strftime('%H:%M:%S'), msg)); del PROMO['notes'][:-20]
    log('PROMOTE ' + msg); promo_save()
def promo_take_notes():
    with PLOCK: n, PROMO['notes'] = PROMO['notes'], []
    if n: promo_save()
    return n
def promo_begin(tag, xbe, crc, hold, strict, window, base, mk, back_s):
    now = time.time()
    pend = {'tag': tag, 'xbe': xbe, 'crc': '0x%08x' % crc, 'name': 'test.xbe', 'since': now, 'since_iso': datetime.datetime.now().isoformat(timespec='seconds'),
            'due': now + hold, 'hold': hold, 'strict': strict, 'window': window, 'back_s': back_s, 'base': dict(base), 'seen_at': now, 'restored': False}
    with PLOCK:
        if PROMO['pend'] is not None: raise RuntimeError('a promote of %s is still pending' % PROMO['pend']['tag'])        # (c_deploy_net settles first: never)
        PROMO['pend'], PROMO['mk'], PROMO['w'] = pend, mk, {'last': now, 'max_gap': 0.0, 'bad': None, 'base': dict(base), 'saved': now}
    promo_save(); log('PROMOTE pending: %s due in %.0f s' % (tag, hold)); return pend
def promo_clear():
    with PLOCK: PROMO['pend'] = PROMO['mk'] = PROMO['w'] = None
    promo_save()
def promo_note_pong(p):
    """called for every pong (the link thread): the hold's evidence. Cheap when nothing is pending."""
    if PROMO['pend'] is None: return
    now = time.time(); save = False
    with PLOCK:
        w, pend = PROMO['w'], PROMO['pend']
        if w is None or pend is None: return
        w['max_gap'] = max(w['max_gap'], now - w['last']); w['last'] = now
        if w['bad']: return
        if p.get('build') != pend['tag']: w['bad'] = 'another build answered (%s)' % p.get('build')
        elif is_new_boot(p, w['base']): w['bad'] = 'the build rebooted (boot id %s, presents %s after %s)' % (p.get('boot'), p.get('presents'), w['base'].get('presents'))
        else:
            if isinstance(p.get('presents'), int): w['base']['presents'] = p['presents']
            if p.get('boot') is not None: w['base']['boot'] = p['boot']
            if now - w['saved'] >= PROMO_SAVE_S: w['saved'] = now; pend['base'] = dict(w['base']); pend['seen_at'] = now; save = True
    if save: promo_save()
def promo_problem(final):
    """why the pending build must NOT be promoted, or None. Always: another build answered, it rebooted, it was silent over HOLD_GAP_S. final (at the promote): it answers now as the tag,
    the PC file is still the tested bytes, and the boots since the launch (#311) do not make a loop when strict."""
    with PLOCK: pend, w, mk = PROMO['pend'], dict(PROMO['w'] or {}), PROMO['mk']
    now = time.time()
    if w.get('bad'): return w['bad']
    if not final: return None                                           # a silence (a level load) is not a refusal: only what answers afterwards is judged (note_pong), and the live pong below
    t_end = time.time() + FINAL_PONG_S; q = pong(3)
    while not q and time.time() < t_end: q = pong(3)
    if not q or q.get('build') != pend['tag']: return 'the build does not answer as %s at the promote (last pong %s)' % (pend['tag'], q and q.get('build'))
    with PLOCK: w = PROMO['w']
    if w and w['bad']: return w['bad']
    why = presents_stuck(pend['tag'], q, t_end)                         # M2: the network side can answer while the game thread is frozen (guard_loop's "presents stuck" rule)
    if why: return why
    if DS.crc32_file(ppath(pend['xbe'])) != int(pend['crc'], 16): return 'the PC file %s changed since it was tested' % pend['xbe']
    if mk is not None:                                                  # (a restored promote has no boot rows: its own watch above is the evidence)
        rows, flaps = BOOTS.since(mk); nb = new_build_rows(rows, pend['tag'])
        other = sorted({str(r.get('build')) for r in nb if r.get('build') != pend['tag']})
        if other: return 'another build answered after the launch (%s)' % ', '.join(other)
        rep = boot_summary(nb, flaps, pend['back_s'])
        if rep.get('warn'):
            log('WARN boot loop: ' + rep['warn'])
            if pend['strict']: return 'boot loop: %s' % rep['warn']
    return None
PRESENT_GAP_S = 1.0                                # two pongs this far apart must show `presents` rising (a module constant so tests/host can shorten it)
def presents_stuck(tag, q1, t_end):
    """why the game thread looks frozen at the promote, or None: between two pongs >= PRESENT_GAP_S apart (same tag, same boot id) `presents` must rise, like guard_loop's rule
    (presents stuck = hung). A level load stalls presents for a while: pairs are tried until t_end. A pong without presents (an older build) cannot be judged: not refused."""
    while True:
        if not isinstance(q1.get('presents'), int): return None
        time.sleep(PRESENT_GAP_S); q2 = pong(3)
        if q2 and q2.get('build') == tag and isinstance(q2.get('presents'), int):
            b1, b2 = q1.get('boot'), q2.get('boot')
            if b1 is not None and b2 is not None and b1 != b2: return 'the build rebooted at the promote (boot id %s -> %s)' % (b1, b2)
            if q2['presents'] < q1['presents']: return 'the build rebooted at the promote (presents %d -> %d)' % (q1['presents'], q2['presents'])
            if q2['presents'] > q1['presents']: return None
            q1 = q2
        elif q2 and q2.get('build') != tag: return 'another build answered at the promote (%s)' % q2.get('build')
        if time.time() >= t_end: return 'presents are stuck at %s for %.0f s: the game thread is frozen though the network still answers' % (q1.get('presents'), PRESENT_GAP_S)
def promo_refuse(why):
    with PLOCK: pend = PROMO['pend']
    promo_clear()
    if pend: promo_note('NOT promoted %s: %s; dev.xbe unchanged (still the old build)' % (pend['tag'], why))
def promo_finish():
    """the hold is over: promote when the evidence holds, else refuse. Either way nothing stays pending."""
    with PLOCK: pend = PROMO['pend']
    why = promo_problem(True)
    if why: return promo_refuse(why)
    steps = []
    try: promote_dev(pend['xbe'], int(pend['crc'], 16), pend['tag'], pend['window'], steps); record_deployed(pend['xbe'])
    except Exception as e:                                              # an upload that fails leaves dev.xbe's record unverified (#494: never launched); the failure is reported, not retried
        promo_clear(); return promo_note('promote of %s FAILED (%s: %s); dev.xbe is not trusted until a verified deploy; steps %s' % (pend['tag'], type(e).__name__, e, steps))
    promo_clear(); promo_note('promoted %s to dev.xbe after %.0f s up' % (pend['tag'], time.time() - pend['since']))
def promo_settle(why='a command that boots something else'):
    """before a relaunch / deploy / set_good / reboot: waits out the rest of the hold, then promotes when healthy, refuses when not (other build, reboot, loop, changed file, no answer). Never leaves a pending behind."""
    with PLOCK: pend = PROMO['pend']
    if pend is None: return
    t_end = pend['due']                                                 # D-proc-136: the promote is always before a relaunch: wait out the rest of the hold (at most `hold`), watching for a bad build
    while time.time() < t_end:
        with PLOCK:
            w = PROMO['w']; bad = w and w['bad']
        if bad: return promo_refuse(bad)
        time.sleep(min(0.2, max(0.0, t_end - time.time())))
    promo_finish()
def promo_tick():
    """the mailbox loop when idle: refuse early a build that stopped / rebooted, promote when the hold is over"""
    with PLOCK: pend = PROMO['pend']
    if pend is None: return
    if time.time() >= pend['due']: return promo_finish()
    why = promo_problem(False)
    if why: promo_refuse(why)
def promo_idle():
    with PLOCK: pend = PROMO['pend']
    if pend is None: return
    due = time.time() >= pend['due']
    if due: BUSY.update(cmd='deferred_promote', since=datetime.datetime.now().isoformat(timespec='seconds')); PROGRESS[0] = None
    try: promo_tick()
    except Exception as e: log('PROMOTE tick error', type(e).__name__, e)
    finally:
        if due: BUSY.update(cmd=None, since=None); PROGRESS[0] = None
def promo_restore():
    """agent start: a pending promote on disk is kept, with the hold starting again on this agent's own watch. Not kept when the last answer the old agent saw is older than HOLD_GAP_S
    (a reboot in that time could not be told from the same boot)."""
    try:
        with open(PROMO_STATE) as f: d = json.load(f)
    except (OSError, ValueError): return
    if not isinstance(d, dict): return
    pend = d.get('pend'); now = time.time()
    with PLOCK: PROMO['notes'] = [n for n in (d.get('notes') or []) if isinstance(n, str)][-20:]
    if not (isinstance(pend, dict) and all(k in pend for k in ('tag', 'xbe', 'crc', 'due', 'hold', 'base', 'since_iso', 'strict', 'window'))):
        if pend is not None: log('PROMOTE record unreadable: dropped')
        promo_clear(); return
    if now - float(pend.get('seen_at', 0)) > HOLD_GAP_S:
        with PLOCK: PROMO['pend'] = pend
        return promo_refuse('the agent was down %.0f s: a reboot in that time cannot be ruled out' % (now - float(pend.get('seen_at', 0))))
    pend['restored'] = True; pend['due'] = now + float(pend['hold'])
    with PLOCK: PROMO['pend'], PROMO['mk'], PROMO['w'] = pend, None, {'last': now, 'max_gap': 0.0, 'bad': None, 'base': dict(pend['base']), 'saved': now}
    promo_note('agent restarted: promote of %s kept, the hold starts again (due in %.0f s)' % (pend['tag'], pend['hold']))
def run_cmd(cid, a):
    """one mailbox command -> its result dict. #584: a command that boots something else settles a pending promote first; the notes of every promote event since the last result ride on it"""
    try:
        fn = COMMANDS.get(a.get('cmd'))
        if not fn: raise ValueError('unknown cmd %r (have: %s)' % (a.get('cmd'), ', '.join(sorted(COMMANDS))))
        if boots_something(a): promo_settle(str(a.get('cmd')))
        res = {'id': cid, 'ok': True, 'result': fn(a)}
    except Exception as e:
        res = {'id': cid, 'ok': False, 'error': '%s: %s' % (type(e).__name__, e), 'trace': traceback.format_exc()[-1500:]}
    n = promo_take_notes()
    if n: res['promote_notes'] = n
    return res
CAMPAIGN = {'a10', 'a30', 'a50', 'b30', 'b40', 'c10', 'c20', 'c40', 'd20', 'd40'}
DIFF = ['easy', 'normal', 'heroic', 'legendary']
def c_load_map(a):
    """{'map': 'a10' | 'bloodgulch' | 'levels\\a10\\a10' | 'ui', 'difficulty': 'easy' (optional)} -> Halo's map_name; waits until the pong reports it"""
    need_console(); m = a['map']
    if '\\' not in m:
        m = 'levels\\%s\\%s' % (m, m) if (m in CAMPAIGN or m == 'ui') else 'levels\\test\\%s\\%s' % (m, m)
    short = m.split('\\')[-1]
    if 'difficulty' in a:                   # gov9f: 0x2076FC = the new game's difficulty (0x31F93 copies it into game_globals+0xE)
        dv = a['difficulty']; dv = DIFF.index(str(dv).lower()) if str(dv).lower() in DIFF else int(dv)
        poke_bytes(0x2076FC, struct.pack('<H', dv))
    if 'invert' in a:                       # gov9f: 0x2E4257 = player 1 invert look (profile 'Invert', HW diff 10-24)
        poke_bytes(0x2E4257, bytes([1 if str(a['invert']).lower() in ('1', 'true', 'on', 'yes') else 0]))
    NET.send(b'L' + m.encode() + b'\0')
    t0 = time.time(); p = None
    while time.time() - t0 < float(a.get('timeout', 90)):
        time.sleep(1)
        if NET.online(2):
            p = pong(2)
            if p and p.get('map', '').lower().endswith(short.lower()): return {'map': p['map'], 'seconds': round(time.time() - t0, 1)}
    raise RuntimeError('map %s not reported loaded (last pong map %s)' % (m, p and p.get('map')))

# ---- telem12: input recording / playback, file download ----
def c_record(a):
    """{'on': true|false} controller-1 recording (= BACK+LEFT); off saves D:\\recNNNN.inp"""
    need_console(); NET.cmd(8, 1 if a.get('on', True) else 0); time.sleep(0.5); return pong(2)
def c_play(a):
    """{'file': 'rec0003.inp'} play a recording file ({} = the last recording; {'on': false} stops)"""
    need_console()
    if a.get('on', True) is False: NET.cmd(9, 0)
    elif a.get('file'): NET.send(b'Y' + a['file'].encode() + b'\0')
    else: NET.cmd(9, 1)
    time.sleep(0.5); return pong(2)
GET_RESEND_S, GET_STALL_S = 1.5, 30.0                       # #402: a chunk asked and not answered this long is asked again; no new chunk for GET_STALL_S ends the read
@progress_scope
def download(name, local, window=GET_WINDOW, limit=600, stall=GET_STALL_S):
    """console file -> PC. telem17: size may be unknown (0xFFFFFFFF): the end is the first chunk shorter than 1 KB.
    #402: replies carry no file name, so a late reply of an earlier read (a boot flag file read just before: its past-the-end chunks answer
    with that file's size and 0 B) must not set the size or fill a chunk: such replies are dropped. Chunks lost on a flapping link are
    asked again after GET_RESEND_S each (not only when the whole queue is idle), and the read gives up when no new chunk came for `stall`
    s (or at `limit`), with the counts in the error so a refusal says how far it got."""
    while not NET.getq.empty(): NET.getq.get_nowait()
    size = None; got = {}; sent = {}; errs = set(); t0 = time.time(); top = [0]; last = [t0]; seen = [0]
    def req(off): sent[off] = time.time(); top[0] = max(top[0], off); NET.send(b'G' + struct.pack('<I', off) + name.encode() + b'\0')
    def missing(): return [o for o in range(0, size if size is not None else top[0] + 1024, 1024) if o not in got]
    def resend():
        now = time.time(); late = sorted(o for o, t in sent.items() if now - t > GET_RESEND_S)
        for o in late[:window]: req(o)
    for o in range(0, 1024 * window, 1024): req(o)
    while time.time() - t0 < limit and time.time() - last[0] < stall:
        try: (off, sz, st), d = NET.getq.get(timeout=0.5)
        except queue.Empty: resend(); continue
        seen[0] += 1
        if st < 0 or sz == 0:                                                 # #417 (c): an error reply of an earlier read (no file name in it) must not end this one:
            if off not in sent: continue                                      # one we did not ask for is dropped; the console answers every request of the first window
            errs.add(off)                                                     # alike, so a real refusal shows as two different offsets (or the only chunk asked)
            if len(errs) >= 2 or len(sent) <= 1: raise RuntimeError('console cannot read %s (status 0x%x)' % (name, st & 0xFFFFFFFF))
            continue
        if sz != 0xFFFFFFFF and (off >= sz or (size is not None and sz != size) or len(d) != min(1024, sz - off)): continue     # a late reply of another file, or a damaged one
        if sz != 0xFFFFFFFF:
            if size is None: size = sz
        elif len(d) < 1024 and (size is None or off + len(d) < size): size = off + len(d)
        if size is not None:
            for o in [o for o in sent if o >= size]: del sent[o]              # asked past the end before the size was known
        if off not in got: got[off] = d; last[0] = time.time(); tick(len(got))
        sent.pop(off, None)                                                   # sent = asked and not answered (#71: no O(n^2) scan per reply)
        if size is not None and len(got) >= -(-size // 1024) and not missing(): break     # (the full scan only once every chunk could be in)
        inflight = len(sent)
        nxt = top[0] + 1024
        while inflight < window and (size is None or nxt < size):
            req(nxt); nxt += 1024; inflight += 1
        resend()
    if size is None or missing():
        raise RuntimeError('download %s incomplete (%d of %s chunks in %.0f s, %d replies, %s)' % (
            name, len(got), -(-size // 1024) if size is not None else '?', time.time() - t0, seen[0],
            'no new chunk for %.0f s' % (time.time() - last[0]) if time.time() - last[0] >= stall else 'time limit'))
    data = b''.join(got[o] for o in range(0, size, 1024))[:size]
    os.makedirs(os.path.dirname(local), exist_ok=True)
    with open(local, 'wb') as f: f.write(data)
    dt = time.time() - t0
    return {'name': name, 'local': local, 'bytes': len(data), 'seconds': round(dt, 1), 'kb_s': round(len(data) / 1024 / max(dt, 0.01)), 'window': window}
def c_dir(a):
    """{'path': '\\Device\\Harddisk0\\Partition1\\Games'} (or relative to the game folder): directory listing; 'all': true pages through the whole folder (#517; one page is ~1000 B, 'skip' starts later)"""
    need_console()
    if a.get('all'):
        ents, st, pages = dir_all(a.get('path', ''), a.get('timeout', 4)); return {'status': hex(st), 'entries': ents, 'pages': pages}
    NET.send(b'Z' + a.get('path', '').encode('latin-1') + b'\0' + (struct.pack('<I', int(a['skip'])) if a.get('skip') else b''))
    r = NET.wait('dir', lambda d: True, a.get('timeout', 4))
    if r is None: raise RuntimeError('no reply')
    st, txt = r
    return {'status': hex(st & 0xFFFFFFFF), 'entries': [l.split('\t') for l in txt.split('\n') if l]}
def c_get(a):
    """{'name': 'rec0000.inp', 'local': 'mod/recordings/rec0000.inp'} file from the console's game folder"""
    need_console(); return download(a['name'], ppath(a.get('local', 'mod/telemetry/' + a['name'])), int(a.get('window', GET_WINDOW)), float(a.get('limit', 600)))
def c_bench(a):
    """{'map': 'a10', 'rec': 'rec0000.inp', 'max_seconds': 600, 'settle': 3}: load the map, start a capture,
    play the recording, stop the capture when the playback ends -> capture file"""
    need_console(); out = {}
    if a.get('vpad', True): NET.cmd(13, 1); time.sleep(0.5)          # no physical controller needed (telem16+)
    if a.get('map'): out['map'] = c_load_map({'map': a['map'], 'difficulty': a.get('difficulty', 'easy'), 'invert': a.get('invert', CFG.get('invert', 1))}); time.sleep(float(a.get('settle', 0.5)))   # gov9f: benches on EASY, the recording's invert look
    NET.cmd(3, 1); t0 = time.time()
    # abs (default): the console waits for the recording's own game tick (recordings made after a cutscene)
    NET.send(b'Y' + (b'@' if a.get('abs', True) else b'') + a['rec'].encode() + b'\0'); time.sleep(1.5)
    p = pong(2)
    if not p or not p.get('play_on'): NET.cmd(3, 0); raise RuntimeError('playback did not start: %s' % p)
    out['play_n'] = p.get('play_n')
    while time.time() - t0 < float(a.get('max_seconds', 600)):
        time.sleep(2); p = pong(2)
        if p and not p.get('play_on'): break
    NET.cmd(3, 0); f = NET.wait('capoff', lambda d: True, 5)
    if a.get('vpad', True): NET.cmd(13, 0)
    out.update(capture=f or NET.st['file'], seconds=round(time.time() - t0, 1), batches=NET.st['batches'], lost=NET.st['lost'], last_pong=p)
    return out

def c_sweep(a):
    """{'maps': ['a10', ...] (default: the 10 campaign levels), 'seconds': 30, 'slow': percent (optional, e.g. 191),
    'settle': 0.5, 'tag': 'label'}: for each map: load it, capture `seconds` from the load (the intro cutscenes are
    real-time and scripted = repeatable GPU benchmarks). Returns the capture file per map; sweep.json beside them."""
    need_console()
    maps = a.get('maps') or ['a10', 'a30', 'a50', 'b30', 'b40', 'c10', 'c20', 'c40', 'd20', 'd40']
    if isinstance(maps, str): maps = maps.split(',')
    if 'slow' in a: NET.cmd(1, int(float(a['slow']) * 10)); time.sleep(0.5)
    if 'mode' in a: NET.cmd(10, int(a['mode'])); time.sleep(0.3)             # telem13: burn model bits
    if 'memcyc' in a: NET.cmd(11, int(a['memcyc'])); time.sleep(0.3)
    res = []
    for m in maps:
        r = {'map': m}
        try:
            r['load'] = c_load_map({'map': m, 'timeout': a.get('load_timeout', 120)})
            time.sleep(float(a.get('settle', 0.5)))
            r['capture'] = c_capture({'seconds': a.get('seconds', 30)})
        except Exception as e:
            r['error'] = '%s: %s' % (type(e).__name__, e)
        log('sweep', m, r.get('error') or os.path.basename(r['capture']['file'] or '?'))
        res.append(r)
    if 'slow' in a: NET.cmd(1, 1000)
    if 'mode' in a: NET.cmd(10, 5)                                             # (the boot default since task 152)
    out = {'tag': a.get('tag', ''), 'build': (NET.st.get('pong') or {}).get('build'), 'slow': a.get('slow', 100), 'mode': a.get('mode'), 'memcyc': a.get('memcyc'), 'maps': res}
    fn = os.path.join(TELEM_DIR, 'sweep_%s_%s.json' % (datetime.datetime.now().strftime('%Y%m%d_%H%M%S'), a.get('tag', 'x')))
    json.dump(out, open(fn, 'w'), indent=1); out['file'] = fn
    return out

# ---- telem13 emergency channel: answered in the console's network DPC, works while the game thread is hung ----
def c_eping(a):
    """liveness from the DPC: {presents, ticks, frame counter, map}; call twice to see if the game thread moves"""
    NET.send(b'EP'); r = NET.wait('emerg', lambda d: d[:1] == b'P', a.get('timeout', 2))
    if r is None: raise RuntimeError('no emergency reply (console off, hard-locked, or a pre-telem13 build)')
    pr, tk, fc = struct.unpack_from('<III', r, 1)
    return {'presents': pr, 'ticks': tk, 'halo_frame': fc, 'map': r[13:45].split(b'\0')[0].decode('latin-1')}
def c_epeek(a):
    addr = int(str(a['addr']), 0); n = int(a.get('len', 4))
    NET.send(b'EM' + struct.pack('<II', addr, n)); r = NET.wait('emerg', lambda d: d[:1] == b'M' and struct.unpack_from('<I', d, 1)[0] == addr, a.get('timeout', 2))
    if r is None: raise RuntimeError('no emergency reply')
    return {'addr': hex(addr), 'hex': r[5:].hex()}
def c_ereset(a):
    """PCI reset from the DPC (cold reboot -> dashboard): recovers a hung game remotely"""
    NET.send(b'EB'); ok = wait_until(lambda: not NET.online(2), 10, 0.5); return {'went_silent': ok}

# ---- telem16: virtual controller 1, rumble, input from the PC ----
def c_vpad(a):
    """{'on': true}: port 1 becomes a virtual pad (no reconnect prompt; neutral + playback / press input)"""
    NET.cmd(13, 1 if a.get('on', True) else 0); return {'sent': True}
def c_rumble(a):
    """{'on': false}: rumble off (debug-build default) / on"""
    NET.cmd(12, 0 if a.get('on', False) else 1); return {'sent': True}
BTN_D = {'UP': 1, 'DOWN': 2, 'LEFT': 4, 'RIGHT': 8, 'START': 0x10, 'BACK': 0x20, 'L3': 0x40, 'R3': 0x80}
BTN_A = {'A': 0, 'B': 1, 'X': 2, 'Y': 3, 'BLACK': 4, 'WHITE': 5, 'LT': 6, 'RT': 7}
def c_press(a):
    """{'buttons': 'A' | 'START,A', 'frames': 6, 'lx': 0, 'ly': 0, 'rx': 0, 'ry': 0, 'release': 6}: hold for `frames`
    controller reads, then neutral for `release` (so the next press is a new press). Port 1 (real or virtual)."""
    names = [b.strip().upper() for b in str(a.get('buttons', '')).replace('+', ',').split(',') if b.strip()]
    dig = 0; ana = bytearray(8)
    for b in names:
        if b in BTN_D: dig |= BTN_D[b]
        elif b in BTN_A: ana[BTN_A[b]] = 255
        else: raise ValueError('unknown button %s (have %s)' % (b, ', '.join(list(BTN_D) + list(BTN_A))))
    pad = struct.pack('<H8s4h', dig, bytes(ana), int(a.get('lx', 0)), int(a.get('ly', 0)), int(a.get('rx', 0)), int(a.get('ry', 0)))
    fr = int(a.get('frames', 6)); NET.send(b'I' + pad + struct.pack('<H', fr))
    time.sleep(fr / 30.0 + 0.1)
    rel = int(a.get('release', 6))
    if rel: NET.send(b'I' + bytes(18) + struct.pack('<H', rel)); time.sleep(rel / 30.0 + 0.1)
    return {'pressed': names, 'frames': fr}

def c_io(a):
    """{'port': 0x8010, 'size': 1|2|4, 'val': optional (write first)}: x86 port I/O on the console, returns the read-back.
    (e.g. ACPI P_CNT 0x8010: CPU clock throttling)"""
    port = int(str(a['port']), 0); sz = int(a.get('size', 4))
    if 'val' in a: NET.send(b'O' + struct.pack('<HBI', port, sz, int(str(a['val']), 0) & 0xFFFFFFFF))
    else: NET.send(b'Q' + struct.pack('<HB', port, sz))
    r = NET.wait('io', lambda d: d[0] == port, a.get('timeout', 2))
    if r is None: raise RuntimeError('no reply')
    return {'port': hex(port), 'size': sz, 'value': hex(r[2])}

def c_install_task(a):
    """(Windows) re-register the keep-alive scheduled task 'Halo720 Agent' from XML: every minute + at logon,
    also on battery, no time limit (schtasks /create /sc minute defaults to AC power only)."""
    import subprocess, getpass
    sup = os.path.join(MOD, 'tools', 'agent_supervisor.pyw')
    exe = sys.executable
    if os.path.basename(exe).lower() == 'python.exe' and os.path.exists(os.path.join(os.path.dirname(exe), 'pythonw.exe')):
        exe = os.path.join(os.path.dirname(exe), 'pythonw.exe')
    start = datetime.datetime.now().strftime('%Y-%m-%dT%H:%M:00')
    xml = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <TimeTrigger><StartBoundary>%s</StartBoundary><Enabled>true</Enabled>
      <Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition></TimeTrigger>
    <LogonTrigger><Enabled>true</Enabled></LogonTrigger>
  </Triggers>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Enabled>true</Enabled>
  </Settings>
  <Actions><Exec><Command>%s</Command><Arguments>"%s"</Arguments><WorkingDirectory>%s</WorkingDirectory></Exec></Actions>
</Task>""" % (start, exe, sup, MOD)
    fn = os.path.join(AG, 'halo720_task.xml')
    open(fn, 'w', encoding='utf-16').write(xml)
    r = subprocess.run(['schtasks', '/create', '/f', '/tn', 'Halo720 Agent', '/xml', fn], capture_output=True, text=True, creationflags=0x08000000)
    ps = None
    if r.returncode:                                   # existing task (Access denied to overwrite): change its settings
        cmd = ("$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0 "
               "-MultipleInstances IgnoreNew; Set-ScheduledTask -TaskName 'Halo720 Agent' -Settings $s | Out-String")
        p = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', cmd], capture_output=True, text=True, creationflags=0x08000000)
        ps = {'rc': p.returncode, 'out': (p.stdout + p.stderr).strip()[:400]}
    q = subprocess.run(['schtasks', '/query', '/tn', 'Halo720 Agent', '/v', '/fo', 'list'], capture_output=True, text=True, creationflags=0x08000000)
    keep = [l for l in q.stdout.splitlines() if any(k in l for k in ('Status', 'Next Run', 'Last Run', 'Last Result', 'Power', 'Repeat: Every', 'Task To Run'))]
    return {'create_rc': r.returncode, 'create_out': (r.stdout + r.stderr).strip()[:400], 'powershell': ps, 'query': keep}

def c_dump(a):
    """{'addr': 0x80061000, 'len': 0x300000, 'out': 'mod/telemetry/x.bin', 'window': 16}: bulk console memory read
    (windowed 1 KB peeks; unreadable / missing pieces are zero-filled and listed)"""
    addr = int(str(a['addr']), 0); n = int(str(a['len']), 0); win = int(a.get('window', 16))
    out = ppath(a.get('out', 'mod/telemetry/dump_%x.bin' % addr))
    NET.dumpq = queue.Queue(); got = {}; t0 = time.time(); offs = list(range(0, n, 1024)); i = 0; sent = {}
    try:
        while len(got) < len(offs) and time.time() - t0 < float(a.get('timeout', 300)):
            while i < len(offs) and len(sent) - len([o for o in sent if o in got]) < win:
                o = offs[i]; NET.send(b'M' + struct.pack('<II', addr + o, min(1024, n - o))); sent[o] = time.time(); i += 1
            try: ad, d = NET.dumpq.get(timeout=0.3)
            except queue.Empty:
                for o, t in list(sent.items()):
                    if o not in got and time.time() - t > 1.0: NET.send(b'M' + struct.pack('<II', addr + o, min(1024, n - o))); sent[o] = time.time()
                continue
            got[ad - addr] = d
    finally:
        NET.dumpq = None
    missing = [hex(addr + o) for o in offs if o not in got]
    data = b''.join(got.get(o, bytes(min(1024, n - o))) for o in offs)
    os.makedirs(os.path.dirname(out), exist_ok=True); open(out, 'wb').write(data)
    return {'out': out, 'bytes': len(data), 'missing': missing[:20], 'n_missing': len(missing), 'seconds': round(time.time() - t0, 1)}

# ---- telem20: mod settings from the PC (resolution / AA / dynamic resolution / frame rate ...) ----
_SYMS = {}
def build_syms():
    """symbols of the build the console reports (pong build tag -> mod/builds/<tag>.map)"""
    tag = ((NET.st.get('pong') or {}).get('build') or '').strip()
    if not tag: raise RuntimeError('no pong yet (build tag unknown)')
    if tag not in _SYMS:
        d = {}
        for l in open(os.path.join(MOD, 'builds', tag + '.map'), errors='replace'):
            w = l.split()
            if len(w) >= 2:
                try: d.setdefault(w[-1], int(w[0], 16))
                except ValueError: pass
        _SYMS[tag] = d
    return _SYMS[tag]
def sym_addr(name):
    S = build_syms()
    for n in (name, 'OCC_' + name):
        if n in S: return S[n]
    raise KeyError('symbol %s not in the deployed build' % name)
def peek_bytes(addr, n, timeout=3):
    NET.send(b'M' + struct.pack('<II', addr, n)); r = NET.wait('peek', lambda d: d[0] == addr, timeout)
    if r is None: raise RuntimeError('no peek reply at %x' % addr)
    return r[1]
def poke_bytes(addr, data, timeout=3):
    NET.send(b'W' + struct.pack('<II', addr, len(data)) + data); r = NET.wait('poke', lambda d: d[0] == addr, timeout)
    if r is None: raise RuntimeError('no poke reply at %x' % addr)
    return r[1]
_RES = ['480p', '480ana', '480wide', '720p', '1080i']
_AA = ['off', '2x', '4x', '2xq', '4xg', '2xss', '2xssh', '4xss', '4xssg', 'seam']   # index = ini value (ms_types order, 30_res_modes.asm); 10 (seam_adaptive) retired by task 078; the menu shows them in display order (aa_p2i, task 022)
_OO = ['off', 'on']
# ini key -> (setting byte symbol, value names); the same keys as halo_hd.ini / the MOD OPTIONS menu (20_menu.asm)
SETTINGS = {
    'res_menu': ('set_res_menu', _RES), 'res_sp': ('set_res_sp', _RES), 'res_mp': ('set_res_mp', _RES),
    'msaa_menu': ('set_msaa_menu', _AA), 'msaa_sp': ('set_msaa_sp', _AA), 'msaa_mp': ('set_msaa_mp', _AA),
    'wide_filter': ('set_filter', ['linear', 'gauss']), 'debug_stats': ('set_stats', ['off', 'fps', 'detailed', 'dev']),
    'vsyn3_menu': ('set_vsync_menu', ['on', 'soft', 'adaptive']), 'vsyn3_sp': ('set_vsync_sp', ['on', 'soft', 'adaptive']),
    'vsyn3_mp': ('set_vsync_mp', ['on', 'soft', 'adaptive']),
    'fps_menu': ('set_fps_menu', ['30', '60']), 'fps_sp': ('set_fps_sp', ['30', '60']), 'fps_mp': ('set_fps_mp', ['30', '60']),
    'dynres_menu': ('set_dyn_menu', _OO), 'dynres_sp': ('set_dyn_sp', _OO), 'dynres_mp': ('set_dyn_mp', _OO),
    'dynres_max': ('set_dyn_max', ['720', '648', '576', '540', '468']), 'dynres_min': ('set_dyn_min', ['360', '432', '468', '540', '576', '720', '324', '288', '252']),
    'texture_filter_menu': ('set_texf_menu', ['default', 'aniso2', 'aniso4']), 'texture_filter_sp': ('set_texf_sp', ['default', 'aniso2', 'aniso4']),
    'texture_filter_mp': ('set_texf_mp', ['default', 'aniso2', 'aniso4']),
    'adaptive_quality': ('set_popts', _OO), 'occlusion_culling': ('set_occ', _OO),
    # A/B bytes (live, no apply needed)
    'gov': ('g_gov_en', _OO),
}
# telem20 / gov8: governor knobs (u32 in the C module; live, no apply needed)
GOVKNOBS = {'gov_policy': 'gov_policy', 'res_aim': 'gov_res_aim', 'hist_head': 'gov_hist_head', 'gpu_meas': 'gov_gpu_meas'}
def c_settings(a):
    """{'res_sp': '720p', 'msaa_sp': '2x', 'dynres_sp': 'on', 'dynres_min': 432, ...}: set mod options (names or
    list indexes; keys as in halo_hd.ini) and apply them like the menu's Accept (a resolution / AA change switches the
    frame buffers at the next Present). No keys: read them all. 'gov' is the live governor A/B byte."""
    want = {k: v for k, v in a.items() if k in SETTINGS}
    unknown = [k for k in a if k not in SETTINGS and k not in GOVKNOBS and k not in ('cmd', 'id', 'timeout', 'apply')]
    for k in [k for k in a if k in GOVKNOBS]:
        poke_bytes(sym_addr(GOVKNOBS[k]), struct.pack('<I', int(str(a[k]), 0)))
    if unknown: raise ValueError('unknown setting(s) %s (have %s)' % (unknown, ', '.join(SETTINGS)))
    for k, v in want.items():
        names = SETTINGS[k][1]; v = str(v).lower()
        i = names.index(v) if v in names else int(v)
        if not 0 <= i < len(names): raise ValueError('%s: %s out of range (%s)' % (k, v, names))
        poke_bytes(sym_addr(SETTINGS[k][0]), bytes([i]))
    out = {}
    if want and a.get('apply', True):
        ap = sym_addr('telem_applied'); n0 = struct.unpack('<I', peek_bytes(ap, 4))[0]
        NET.cmd(14, 0)
        ok = wait_until(lambda: struct.unpack('<I', peek_bytes(ap, 4))[0] != n0, float(a.get('timeout', 8)), 0.25)
        out['applied'] = ok
        time.sleep(1.0)                                         # the switch happens at the next Present
    for k, (sym, names) in SETTINGS.items():
        b = peek_bytes(sym_addr(sym), 1)
        out[k] = names[b[0]] if b and b[0] < len(names) else (b[0] if b else None)
    for k, sym in GOVKNOBS.items():
        try: out[k] = struct.unpack('<I', peek_bytes(sym_addr(sym), 4))[0]
        except Exception: pass
    try:
        cur = peek_bytes(sym_addr('g_res_cur'), 4); out['_res_mode_now'] = struct.unpack('<I', cur)[0]
        out['_dyn_H'] = struct.unpack('<I', peek_bytes(sym_addr('g_dyn_H'), 4))[0]
        out['_msaa_now'] = struct.unpack('<I', peek_bytes(sym_addr('g_cur_ms'), 4))[0]
    except Exception as e: out['_err'] = str(e)
    return out

# ---- telem21: GUARD - unattended recovery. Console silent > 25 s: eping (answered from XNet's DPC). Game thread not
# moving -> 'E' 'X' (the console quick-reboots into its own .xbe); a crash relaunches by itself (crash_filter).
# No emergency reply = hard lock / powered off: logged once (needs the user). config 'guard': false turns it off.
GUARD = {'pause_until': 0, 'events': [], 'state': 'idle', 'last_alarm': 0}
def guard_event(*w):
    m = ' '.join(str(x) for x in w); log('GUARD', m)
    GUARD['events'].append(datetime.datetime.now().strftime('%H:%M:%S ') + m); del GUARD['events'][:-20]
def guard_eping(timeout=2):
    NET.send(b'EP'); r = NET.wait('emerg', lambda d: d[:1] == b'P', timeout)
    return struct.unpack_from('<I', r, 1)[0] if r else None
def guard_loop():
    seen = False
    while True:
        time.sleep(2)
        try:
            if not CFG.get('guard', True): GUARD['state'] = 'off'; continue
            if NET.online(5): seen = True; GUARD['state'] = 'ok'; continue
            if not seen or time.time() < GUARD['pause_until']: continue
            if time.time() - NET.st['last_rx'] < 25: continue
            p0 = guard_eping() or guard_eping()
            if p0 is None:
                if GUARD['state'] != 'dead': guard_event('console silent, no emergency reply: hard lock or powered off (needs a power cycle)')
                GUARD['state'] = 'dead'; continue
            time.sleep(5); p1 = guard_eping() or guard_eping()
            if p1 is None or p1 != p0:
                GUARD['state'] = 'net?'; continue                 # game thread moving (only our link is down)
            guard_event('game thread hung (presents stuck at %d) -> E X relaunch' % p0)
            promo_refuse('the guard relaunched a hung console')                  # #584 (no-op without a pending promote)
            NET.send(b'EX'); GUARD['state'] = 'relaunching'
            if wait_until(lambda: NET.online(3), 120, 1): guard_event('console back after relaunch'); seen = True
            else: guard_event('no pong 120 s after the relaunch'); GUARD['pause_until'] = time.time() + 300
        except Exception as e: log('guard error', e)
def c_guard(a):
    """{'on': true|false}: unattended recovery on / off (config 'guard'); returns the state + last events"""
    if 'on' in a: CFG['guard'] = bool(a['on'])
    return {'guard': CFG.get('guard', True), 'state': GUARD['state'], 'events': GUARD['events']}
def c_autorecover(a):
    """{'on': true}: console relaunches itself after a crash (telem21 default on)"""
    NET.cmd(15, 1 if a.get('on', True) else 0); return {'sent': True}
def c_crashtest(a):
    """deliberate access violation on the game thread (tests crash report + self relaunch)"""
    NET.cmd(16, 0xC0FFEE); return {'sent': True}
def c_erelaunch(a):
    """quick reboot into the running .xbe from XNet's DPC (a hung game thread)"""
    NET.send(b'EX'); ok = wait_until(lambda: not NET.online(2), 15, 0.5); return {'went_silent': ok}

def c_ccmd(a):
    """{'n': cmd number, 'val': u32}: raw 'C' command (telem builds)"""
    NET.cmd(int(str(a['n']), 0), int(str(a.get('val', 0)), 0)); return {'sent': True}
def c_mbench(a):
    """gov9: {'va': address or 'sym', 'off': n, 'deref': 1 (va -> the dword there + 'add')}: CPU read speed of 72 KB there (telem41+): cycles cold / again / prefetched-cold"""
    va = a['va']; va = (sym_addr(va) if not str(va)[:1].isdigit() else int(str(va), 0)) + int(str(a.get('off', 0)), 0)
    if a.get('deref'): va = struct.unpack('<I', peek_bytes(va, 4))[0] + int(str(a.get('add', 0)), 0)
    n0 = struct.unpack('<I', peek_bytes(sym_addr('telem_mbench') + 16, 4))[0]
    NET.cmd(17, va)
    if not wait_until(lambda: struct.unpack('<I', peek_bytes(sym_addr('telem_mbench') + 16, 4))[0] != n0, 5, 0.3): return {'va': hex(va), 'error': 'no run'}
    r = struct.unpack('<5I', peek_bytes(sym_addr('telem_mbench'), 20))
    return {'va': hex(va), 'cold': r[0], 'again': r[1], 'prefetch_cold': r[2], 'bytes': r[3]}

# ---- gov8i: SETTINGS MATRIX - every user-reachable combination against the governor, one capture each ----
def _summ(fn):
    sys.path.insert(0, os.path.join(MOD, 'tools')); import telem_parse as tp
    T = tp.parse(fn); F = [f for f in T['frames'] if f['active']]; W = [w for w in T['wins'] if 'span_last' in w]
    if not F: return {'frames': 0}
    secs = sum(f['frame_us'] for f in F) / 1e6; tgt = F[-1]['target_us'] or 33333
    fr = sorted(f['frame_us'] for f in F)
    out = {'frames': len(F), 'fps': round(len(F) / secs, 2), 'target_ms': round(tgt / 1e3, 1),
           'at_target': round(100.0 * sum(1 for f in F if f['frame_us'] <= tgt * 1.035) / len(F), 1),
           'p90_ms': round(fr[int(0.9 * (len(fr) - 1))] / 1e3, 1), 'cpu_ms': round(sum(f['cpu_us'] for f in F) / len(F) / 1e3, 1),
           'gpu_ms': round(sum(f['gpu_us'] for f in F) / len(F) / 1e3, 1),
           'levers_mean': [round(sum(f['lv'][i] for f in F) / len(F), 2) for i in range(len(F[0]['lv']))],
           'res_changes': W[-1]['res_n'] - W[0]['res_n'] if W else 0}
    if W:
        out['busy_ms'] = round(sum(w['busy_last'] for w in W) / len(W) / 1e3, 1)
        out['upscale_ms'] = round(sum(w.get('hy_ms', 0) for w in W) / len(W), 1)
        out['present_ms'] = round(sum(w.get('pp_ms', 0) for w in W) / len(W), 1)
        hs = [w['res_h'] for w in W if w['res_h']]; out['mean_h'] = round(sum(hs) / len(hs)) if hs else None
    return out
def c_matrix(a):
    """{'combos': [{'label': 'x', <settings keys>..., 'pokes': {'sym': 'hex'}}], 'map': 'b30', 'seconds': 30}:
    for each combo: settings + pokes, (re)load the map, capture, summarize. Survives console crashes (waits for the
    relaunch). Results -> mod/telemetry/matrix_<time>.json (written after every combo)."""
    combos = a['combos']; m = a.get('map', 'b30'); res = []
    if 'slow' in a: NET.cmd(1, int(float(a['slow']) * 10)); time.sleep(0.5)   # e.g. 187 + mode 1 = stock 733 MHz
    if 'mode' in a: NET.cmd(10, int(a['mode'])); time.sleep(0.3)
    fn = os.path.join(TELEM_DIR, 'matrix_%s_%s.json' % (datetime.datetime.now().strftime('%Y%m%d_%H%M%S'), a.get('tag', 'x')))
    for c in combos:
        r = {'label': c.get('label', ''), 'settings': {k: v for k, v in c.items() if k not in ('label', 'pokes')}}
        try:
            if not NET.online(6) and not wait_until(lambda: NET.online(3), 150, 2): raise RuntimeError('console not back')
            time.sleep(1)
            st = {k: v for k, v in c.items() if k not in ('label', 'pokes')}
            if st: c_settings(dict(st, timeout=10))
            for sym, hx in (c.get('pokes') or {}).items(): poke_bytes(sym_addr(sym), bytes.fromhex(hx))
            c_load_map({'map': m, 'timeout': 120}); time.sleep(float(a.get('settle', 0.5)))
            cap = c_capture({'seconds': a.get('seconds', 30)})
            r['file'] = cap['file']; r.update(_summ(cap['file']) if cap['file'] else {'error': 'no capture'})
        except Exception as e:
            r['error'] = '%s: %s' % (type(e).__name__, e)
        log('matrix', r['label'], r.get('error') or ('%s fps %s%%' % (r.get('fps'), r.get('at_target'))))
        if 'slow' in a and r.get('error'): NET.cmd(1, int(float(a['slow']) * 10)); NET.cmd(10, int(a.get('mode', 5)))   # (a relaunch resets it; 5 = boot default, task 152)
        res.append(r); json.dump({'build': (NET.st.get('pong') or {}).get('build'), 'map': m, 'slow': a.get('slow'), 'results': res}, open(fn, 'w'), indent=1)
    if 'slow' in a: NET.cmd(1, 1000)
    return {'file': fn, 'n': len(res)}

COMMANDS = {k[2:]: v for k, v in globals().items() if k.startswith('c_')}

def publish_commands(path=None):
    """#532: write the live command table to agent/commands.json ({agent, commands: sorted names, time}) so the bridge can refuse, before the lease,
    a branch job that calls a command this agent lacks. Written to a temp name and replaced (a reader never sees half a file). Never raises: False on failure."""
    path = path or os.path.join(AG, 'commands.json')
    try:
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'agent': VERSION, 'commands': sorted(COMMANDS), 'time': datetime.datetime.now().isoformat(timespec='seconds')}, f)
        os.replace(tmp, path); return True
    except Exception as e:
        log('commands.json not written:', e); return False

def status_dict():
    st = NET.st; now = time.time()
    return {'agent': VERSION, 'time': datetime.datetime.now().isoformat(timespec='seconds'), 'console_heard_from': st['heard_from'],
            'in_game': NET.online(5), 'rx_age_s': round(now - st['last_rx'], 1) if st['last_rx'] else None,
            'pong': st['pong'], 'pong_age_s': round(now - st['last_pong'], 1) if st['last_pong'] else None,
            'capture_file': st['file'], 'batches': st['batches'], 'records': st['records'], 'lost': st['lost'],
            'adapters': st['tx_ips'], 'config': CFG, 'guard': {'state': GUARD['state'], 'events': GUARD['events'][-5:]},
            'promote': promo_status()}                                           # #584: {pending: {tag, since, due, due_in_s, ...} | None, notes}

BUSY = {'cmd': None, 'since': None}
DONE_DAYS = 1                               # agent\done: command / result files older than this deleted (task 197q: was 7; a soak writes ~2 files per peek)
DONE_PRUNE_MAX = 5000                       # task 197q: at most this many deletions per housekeeping pass (bounded, os.scandir, no glob + getmtime of the whole folder)
def housekeeping():
    """cheap rotation: logs 4 MB / 1 MB (one .1 kept), telemetry captures capped, old mailbox files pruned"""
    for name, cap in (('agent.log', 4 << 20), ('supervisor.log', 1 << 20)):
        lp = os.path.join(AG, name)
        try:
            if os.path.getsize(lp) > cap: os.replace(lp, lp + '.1')
        except OSError: pass
    # telemetry / screenshots size caps: task #60, tools/capture_cap.py run by agent_supervisor.pyw (the old 1 GB telem_*.bin rule is gone)
    old = time.time() - DONE_DAYS * 86400; n = 0
    try:
        with os.scandir(DONE) as it:
            for e in it:
                if n >= DONE_PRUNE_MAX: break
                try:
                    if e.name.endswith('.json') and e.stat().st_mtime < old: os.remove(e.path); n += 1
                except OSError: pass
    except OSError: pass
HK = [0.0]
def housekeeping_loop():                    # task 197q: OWN thread. It ran inside status_loop: on a done\ folder of ~10^5..10^6 files (OneDrive) one pass took
    while True:                             # > 60 s, status.json went stale, the supervisor killed the agent, the new agent ran housekeeping FIRST again ... (ch033)
        try: housekeeping()
        except Exception as e: log('housekeeping failed', e)
        time.sleep(600)
WS_FAIL = [-1e9]                            # monotonic time of the last logged write_status failure
def write_status(d):
    """status.json via tmp + replace; OneDrive / AV can hold the target for a moment (WinError 5): retry. #480: NEVER write the target in place (a reader saw it empty or torn: job 409-r2d,
    'Expecting value'): when the replace stays refused the last good file stays and this snapshot is dropped (the next one, a second later, tries again). Returns True when written."""
    tgt = os.path.join(AG, 'status.json'); tmp = tgt + '.tmp'
    for k in range(2):                                      # a leftover tmp of a failed round is replaced; one held by OneDrive / AV is removed and rewritten once, else this snapshot is dropped
        try:
            with open(tmp, 'w') as f: json.dump(d, f, indent=1)
            break
        except OSError:
            if k: return False
            try: os.remove(tmp)
            except OSError: return False
    for i in range(8):
        try: os.replace(tmp, tgt); return True
        except PermissionError: time.sleep(0.05 * (i + 1))
    return False
import faulthandler
FAULT = [None]                              # the open %TEMP% file for faulthandler (set in __main__)
def busy_status():
    """the status.json 'busy' field: the running command + its progress counter (None unless a transfer loop is running)"""
    return dict(BUSY, progress=PROGRESS[0])
def write_heartbeat(busy=None):
    """one tick of the heartbeat {pid, t, busy: {cmd, since, progress}}; never raises. tmp + replace (outside OneDrive, so it works), else in place, else a utime touch (moves the mtime only);
    nothing landing = no beat (the watchdog then kills after HEARTBEAT_S as for a hung agent). The supervisor treats a torn read as unknown"""
    body = json.dumps({'pid': os.getpid(), 't': round(time.time(), 1), 'busy': busy if busy is not None else busy_status()})
    tmp = HEARTBEAT + '.tmp'
    try:
        with open(tmp, 'w') as f: f.write(body)
        os.replace(tmp, HEARTBEAT); return True
    except OSError: pass
    try:
        with open(HEARTBEAT, 'w') as f: f.write(body)
        return True
    except OSError:
        try: os.utime(HEARTBEAT, None); return True
        except OSError: return False
HB_LOG = os.path.join(os.environ.get('TEMP') or os.path.expanduser('~'), 'halo720_agent_hb.log')   # outside OneDrive: agent.log stalls with it (#453)
def hb_log(msg):
    try:
        with open(HB_LOG, 'a') as f: f.write('%s %s\n' % (datetime.datetime.now().isoformat(timespec='seconds'), msg))
    except OSError: pass
def status_loop():                          # own thread: a long command (sweep, deploy) must not stall it (watchdog)
    last = time.monotonic()
    while True:
        t0 = time.monotonic()
        if t0 - last > 5.0: hb_log('status loop gap %.1f s' % (t0 - last))
        last = t0
        if FAULT[0]:
            try: faulthandler.dump_traceback_later(30, repeat=True, file=FAULT[0])
            except Exception: FAULT[0] = None
        if os.path.exists(os.path.join(AG, 'stop.flag')): log('stop.flag: exiting'); os._exit(0)
        write_heartbeat()                                   # #494: first, and independent of status.json
        try:
            d = status_dict(); d['busy'] = busy_status()
            if not write_status(d) and time.monotonic() - WS_FAIL[0] > 60.0:      # #480: the last good status.json stays; one line a minute
                WS_FAIL[0] = time.monotonic(); log('status.json not replaced (held by OneDrive / AV?): the last good file stays')
        except Exception as e: log('status write failed', e)
        dt = time.monotonic() - t0
        if dt > 5.0: hb_log('status write took %.1f s' % dt)
        time.sleep(1.0)
INFLIGHT = os.path.join(AG, 'inflight.json')     # task 197q: the command being run (one at a time)
def fail_inflight():
    """at start: a command the previous agent was running when it died (supervisor watchdog kill) gets a FAILED result at once, so hw.py does not wait on it /
    refuse new commands as 'agent busy' (the ch033 'not sent: the agent is busy [peek]' incidents)"""
    try: a = json.load(open(INFLIGHT))
    except (OSError, ValueError): return
    cid = a.get('id')
    if cid and not os.path.exists(os.path.join(DONE, cid + '.result.json')):
        json.dump({'id': cid, 'ok': False, 'error': 'AgentRestarted: the agent was restarted while this command ran (since %s); nothing is known about its effect' % a.get('since'),
                   'seconds': None}, open(os.path.join(DONE, cid + '.result.json'), 'w'), indent=1)
        log('in-flight command %s (%s) failed: the agent restarted while it ran' % (cid, a.get('cmd')))
    try: os.remove(INFLIGHT)
    except OSError: pass
def mailbox():
    while True:
        for p in sorted(glob.glob(os.path.join(INBOX, '*.json'))):
            a = None
            for i in range(20):                      # #71: writers rename a finished .tmp in; a parse retry (<= 1 s) replaces the fixed 0.2 s read delay
                try:
                    with open(p) as f: a = json.load(f)
                    break
                except Exception as e:
                    if i == 19: log('bad command file', p, e)
                    time.sleep(0.05)
            cid = (a or {}).get('id') or os.path.splitext(os.path.basename(p))[0]
            try: os.replace(p, os.path.join(DONE, cid + '.cmd.json'))
            except OSError: pass
            if a is None: continue
            log('cmd', cid, json.dumps(a)[:200])
            t0 = time.time(); BUSY.update(cmd=cid, since=datetime.datetime.now().isoformat(timespec='seconds')); PROGRESS[0] = None
            try: json.dump({'id': cid, 'cmd': a.get('cmd'), 'since': BUSY['since']}, open(INFLIGHT, 'w'))     # task 197q: a restart answers it (fail_inflight)
            except OSError as e: log('inflight write failed', e)
            if a.get('cmd') == 'restart':                                   # answer first, then go
                json.dump({'id': cid, 'ok': True, 'result': 'restarting'}, open(os.path.join(DONE, cid + '.result.json'), 'w'))
            res = run_cmd(cid, a)
            res['seconds'] = round(time.time() - t0, 2); BUSY.update(cmd=None, since=None); PROGRESS[0] = None
            json.dump(res, open(os.path.join(DONE, cid + '.result.json'), 'w'), indent=1)
            try: os.remove(INFLIGHT)
            except OSError: pass
            log('done', cid, 'ok' if res['ok'] else res['error'])
        promo_idle()                                 # #584: no command waiting: a pending promote is refused early or, when its hold is over, run now
        time.sleep(0.03)                             # #71: was 0.5 s (with the read delay ~0.7 s of every peek, 16 of 006-base's 29 min)

def keys():
    """typed commands for a human: c (capture on/off) | ping | shot | reboot | slow <pct> | ab <slot> <0|1> | status |
    map <a10|bloodgulch|...> | deploy mod/builds/<tag>.xbe | q"""
    for line in sys.stdin:
        w = line.split()
        if not w: continue
        try:
            if w[0] == 'q': os._exit(0)
            elif w[0] == 'c': NET.cmd(3, 0 if NET.st['capture'] else 1); NET.st['capture'] = not NET.st['capture']
            elif w[0] == 'ping': print(c_ping({}))
            elif w[0] == 'shot': NET.cmd(6, 0)
            elif w[0] == 'reboot': NET.cmd(5, 0)
            elif w[0] == 'slow': c_slow({'percent': w[1]})
            elif w[0] == 'ab': c_ab({'slot': w[1], 'on': w[2] == '1'})
            elif w[0] == 'status': print(json.dumps(status_dict(), indent=1))
            elif w[0] == 'map': print(c_load_map({'map': w[1]}))
            elif w[0] == 'deploy': print(c_deploy_net({'xbe': w[1]}))
            else: print(keys.__doc__)
        except Exception as e: print('error:', e)

if __name__ == '__main__':
    NET = Net()
    log('%s up. console %s, adapters %s, mailbox %s' % (VERSION, CFG['console_ip'], NET.st['tx_ips'], INBOX))
    publish_commands()
    if not CFG['halo_dir']: log('NOTE: set "halo_dir" in', CFG_PATH, '(FTP path of the game folder) for deploy / fetch_shots')
    try:                                                               # #453: a stall shows the blocked thread in %TEMP%, not in OneDrive (pythonw has no stderr: a real file)
        FH = open(os.path.join(os.path.dirname(HB_LOG), 'halo720_agent_fault.log'), 'a')
        FAULT[0] = FH                                                  # status_loop re-arms the 30 s timer every second: it fires only when that loop stalls
    except Exception as e: log('faulthandler off:', e)
    threading.Thread(target=status_loop, daemon=True).start()
    fail_inflight()                                                   # task 197q: before the mailbox takes the next command
    promo_restore()                                                   # #584: a pending promote survives the restart (its hold starts again)
    threading.Thread(target=housekeeping_loop, daemon=True).start()   # task 197q: never in the status thread
    threading.Thread(target=mailbox, daemon=True).start()
    if not QUIET and sys.stdin and sys.stdin.isatty(): threading.Thread(target=keys, daemon=True).start()
    def heartbeat():
        was = None
        while True:
            on = NET.online(5)
            if on != was:
                log('console', 'IN GAME (telemetry link up)' if on else 'not heard')
                was = on
            time.sleep(1)
    threading.Thread(target=heartbeat, daemon=True).start()
    threading.Thread(target=guard_loop, daemon=True).start()
    try: NET.loop()
    except KeyboardInterrupt: pass
