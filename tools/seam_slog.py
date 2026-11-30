#!/usr/bin/env python3
"""seam_slog.py [--owner X --token T] [clear] - print SEAM's skip log (telem builds, task 059 HW tuning): the last 64 DISTINCT model parts
SEAM skipped, with the reason, shader type / flags, object type and the base map's tag name + format. Task 061: a thin printer over
`hw.py seam slog [clear]` (the batched peeks live there; this tool used to peek per entry and was too slow).
Run from mod/ under a held lease (env HW_OWNER / HW_TOKEN or --owner / --token)."""
import json, os, subprocess, sys
import deploy_safety as DS
args = [a for a in sys.argv[1:] if a != 'clear']
p = subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), 'hw.py')] + args + ['seam', 'slog'] + (['clear'] if 'clear' in sys.argv[1:] else []),
                   capture_output=True, text=True, creationflags=DS.win_flags())
j = json.loads(p.stdout)
if not j.get('ok'): raise SystemExit(j.get('error'))
res = j['result']
if 'rows' not in res: print(res); sys.exit(0)
print('log entries written %d, distinct shown %d' % (res['n'], res['entries']))
for r in res['rows']:
    m = r.get('map', {})
    print('%-26s shader=%-14s flags=%s obj=%-10s fmt=%-8s %4sx%-4s %s  part=%s' % (r['why'], r['shader'], r['flags'], r['obj'], m.get('fmt', '-'),
          m.get('w', ''), m.get('h', ''), m.get('name', '-'), r['part']))
