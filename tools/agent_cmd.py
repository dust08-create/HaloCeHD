#!/usr/bin/env python3
"""agent_cmd.py - drop one command in the xbox_agent mailbox and wait for its result (any OS: the agent runs on
the Windows PC, this can run anywhere that sees the Halo720Project folder, e.g. Claude's Linux shell).

  python3 tools/agent_cmd.py status
  python3 tools/agent_cmd.py peek addr=0x3B5000 len=16
  python3 tools/agent_cmd.py capture seconds=30
  python3 tools/agent_cmd.py deploy xbe=mod/builds/v2.15-telem10.xbe
  python3 tools/agent_cmd.py sym g_slow_pm [len=4]      (peek by .map symbol of the deployed build)
Values: numbers / true / false are parsed, the rest are strings. --timeout N (default 60; deploy 400).
"""
import json, os, sys, time, uuid
MOD = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); AG = os.path.join(os.path.dirname(MOD), 'agent')
def val(v):
    if v in ('true', 'false'): return v == 'true'
    try: return int(v, 0)
    except ValueError:
        try: return float(v)
        except ValueError: return v
def map_sym(name):
    dep = open(os.path.join(AG, 'deployed.txt')).read().split()[-1]          # mod/builds/<tag>.xbe
    try:                                                                     # #584: while a promote is pending the RUNNING build is the pending one, not the last promoted
        with open(os.path.join(AG, 'status.json')) as f: pend = ((json.load(f).get('promote') or {}).get('pending') or {}).get('tag')
        if pend: dep = 'mod/builds/%s.xbe' % pend
    except (OSError, ValueError, AttributeError): pass
    dep = dep.replace('\\', '/')
    if dep.startswith('mod/'): dep = os.path.relpath(MOD, os.path.dirname(MOD)).replace('\\', '/') + dep[3:]   # mod/ = this checkout
    mp = os.path.join(os.path.dirname(MOD), os.path.splitext(dep)[0] + '.map')
    for path in (mp, os.path.splitext(mp)[0] + '.syms'):
        for l in open(path, errors='replace'):
            w = l.split()
            if len(w) >= 2 and w[-1] in (name, 'OCC_' + name) and w[0][:1] in '0123456789ABCDEFabcdef':
                try: return int(w[0], 16)
                except ValueError: pass
            if len(w) == 3 and w[1] == 'equ' and w[0] in (name, 'OCC_' + name): return int(w[2], 16)
    raise SystemExit('symbol %s not in %s' % (name, mp))
def dump(addr, n, out):
    """read n bytes from console memory into a local file (peek in 1 KB pieces)"""
    data = b''
    while len(data) < n:
        c = {'cmd': 'peek', 'addr': hex(addr + len(data)), 'len': min(1024, n - len(data)), 'id': 'dump_%s' % uuid.uuid4().hex[:8]}
        tmp = os.path.join(AG, 'inbox', c['id'] + '.tmp'); json.dump(c, open(tmp, 'w')); os.replace(tmp, tmp[:-4] + '.json')
        res = os.path.join(AG, 'done', c['id'] + '.result.json'); t0 = time.time()
        while not os.path.exists(res):
            if time.time() - t0 > 10: raise SystemExit('peek timeout at %x' % (addr + len(data)))
            time.sleep(0.05)
        time.sleep(0.05); r = json.load(open(res))
        if not r.get('ok'): raise SystemExit(r)
        data += bytes.fromhex(r['result']['hex'])
    open(out, 'wb').write(data); return data
def main():
    args = sys.argv[1:]; timeout = 60
    if '--timeout' in args: i = args.index('--timeout'); timeout = float(args[i + 1]); del args[i:i + 2]
    if not args: sys.exit(__doc__)
    if args[0] == 'ldump':                                   # agent_cmd.py ldump 0xADDR LEN out.bin (slow: one peek per call)
        d = dump(int(args[1], 0), int(args[2], 0), args[3]); print('%d bytes -> %s' % (len(d), args[3])); return
    c = {'cmd': args[0]}
    rest = args[1:]
    if c['cmd'] == 'sym':
        c = {'cmd': 'peek', 'addr': hex(map_sym(rest[0])), 'len': 4}; rest = rest[1:]
    for kv in rest:
        k, _, v = kv.partition('='); c[k] = v if k in ('hex', 'name', 'local', 'xbe', 'map', 'file', 'tag', 'out') else val(v)
    if c['cmd'] == 'deploy' and timeout == 60: timeout = 400
    c['id'] = '%s_%s_%s' % (time.strftime('%H%M%S'), c['cmd'], uuid.uuid4().hex[:6])
    tmp = os.path.join(AG, 'inbox', c['id'] + '.tmp')
    json.dump(c, open(tmp, 'w')); os.replace(tmp, tmp[:-4] + '.json')
    res = os.path.join(AG, 'done', c['id'] + '.result.json'); t0 = time.time()
    while time.time() - t0 < timeout:
        if os.path.exists(res):
            time.sleep(0.2); r = json.load(open(res)); print(json.dumps(r, indent=1)); sys.exit(0 if r.get('ok') else 1)
        time.sleep(0.5)
    st = os.path.join(AG, 'status.json')
    age = time.time() - os.path.getmtime(st) if os.path.exists(st) else None
    sys.exit('no result after %ds (agent status.json age: %s s - is xbox_agent.py running on the PC?)' % (timeout, None if age is None else int(age)))
if __name__ == '__main__': main()
