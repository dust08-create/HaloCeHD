#!/usr/bin/env python3
"""ctx_usage.py [transcript.jsonl] : the PM session's current context size (tokens read by its last turn).
Default transcript: the newest *.jsonl under ~/.claude/projects/. Prints the last turn's input + cache read + cache write,
and the handoff threshold from docs/PROCESS.md "Context handoff" (passed with --limit N, default 300000)."""
import json, sys, glob, os
args = [a for a in sys.argv[1:] if not a.startswith('--')]
lim = int(next((a.split('=')[1] for a in sys.argv[1:] if a.startswith('--limit=')), 300000))
f = args[0] if args else max(glob.glob(os.path.expanduser('~/.claude/projects/*/*.jsonl')), key=os.path.getmtime)
u = None
for l in open(f):
    try: d = json.loads(l)
    except ValueError: continue
    m = d.get('message')
    if isinstance(m, dict) and m.get('usage') and not d.get('isSidechain'): u = m['usage']
if not u: sys.exit('no usage records in %s' % f)
ctx = u.get('input_tokens', 0) + u.get('cache_read_input_tokens', 0) + u.get('cache_creation_input_tokens', 0)
print('context %d tokens (limit %d): %s' % (ctx, lim, 'HANDOFF DUE' if ctx >= lim else 'ok'))
