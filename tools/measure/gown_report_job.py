#!/usr/bin/env python3
"""gown_report_job.py - read + DECODE the gpu_own CHECK counters (11-15 recipe: no hand decoding). Peeks gown_chk, gown_ck[GOK_N],
gown_first[8], pbj_segbad and prints them by name (GOK_* parsed from src/gpu_own.c). Run as a hw-bridge job (it holds the pm lease)."""
import os, re, struct, subprocess, sys, json
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); import hw
src = open(os.path.join(MOD, 'src', 'gpu_own.c')).read()
gok = {int(v): n for n, v in re.findall(r'#define\s+GOK_(\w+)\s+(\d+)u', src)}
gor = {int(v): n for n, v in re.findall(r'#define\s+GOR_(\w+)\s+(\d+)u', src)}
nk = max(k for k, n in gok.items() if n != 'N') + 1 if gok else 24
tok = hw.acquire('pm', task='gown_report', ttl=600); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
env = dict(os.environ, HW_OWNER='pm', HW_TOKEN=t)
def peek(sym, n):
    o = subprocess.run([sys.executable, os.path.join(MOD, 'tools', 'hw.py'), 'peek', sym, str(n)], cwd=MOD, env=env, capture_output=True, text=True, creationflags=hw.DS.win_flags()).stdout
    m = re.search(r'"hex":\s*"([0-9a-f]+)"', o); return bytes.fromhex(m.group(1)) if m else None
try:
    chk = peek('gown_chk', 4); ck = peek('gown_ck', 4 * nk); first = peek('gown_first', 32); seg = peek('pbj_segbad', 4)
    out = {'gown_chk': chk[0] if chk else None}
    if ck:
        v = struct.unpack('<%dI' % (len(ck) // 4), ck)
        out['counters'] = {gok.get(i, str(i)): x for i, x in enumerate(v) if x}
        info = {'SCANS', 'WORDS', 'FRAMES', 'REPLAYS'}
        out['violations'] = {k: x for k, x in out['counters'].items() if k not in info}
    if first:
        f = struct.unpack('<8I', first)
        out['first'] = dict(zip(('kind', 'region', 'method', 'value', 'expected', 'address', 'frame', 'total'), f))
        out['first']['kind'] = gok.get(f[0], f[0]); out['first']['region'] = gor.get(f[1], f[1])
        for k in ('method', 'value', 'expected', 'address'): out['first'][k] = '0x%08x' % out['first'][k]
    out['pbj_segbad'] = struct.unpack('<I', seg)[0] if seg else None
    print(json.dumps(out, indent=1)); print('CLEAN' if out.get('violations') == {} and not out['pbj_segbad'] else 'VIOLATIONS')
finally:
    hw.OWNER, hw.TOKEN = 'pm', t; hw.release('pm', t)
