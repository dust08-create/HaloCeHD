#!/usr/bin/env python3
"""dkb_report.py LOG... - #274 (#240 slice 3): the slow-disk bench table from hw job logs (tools/measure/hw_cmds_job.py output that peeked `dkb_c 32` and
`dkb_r 192` after a bench run; src/dev/disk_sim.c holds the layout). One table per mode found (dkb_c word 6: 0 off, 1 stock, 2 measure), the last peek of each
mode wins: per test the ops, us per op, MB/s, errors, the model's service time per request, then for stock the added time against measure and the
check against the D-arch-69 figures (random 4 KiB read about 16 ms, sequential about 12 MB/s, both +-30 %). Ticks are QPC 3,375,000 Hz.
The sequential targets apply to the 256 KiB tests (0 and 3): 4 KiB sequential writes are shown, not judged (a 4 KiB op is under the 2 ms timer floor).
#283: a run that is not complete (dkb_c state not 2: still running when peeked, aborted, or the disk mode changed during it (state 4), or a test short of its ops) is marked
PARTIAL in its header and its rows are never judged; a complete run of a mode wins over a later partial one. `extra` = requests the hook saw during the test beyond its own ops (the file system's metadata, or someone else's IO: #283 found both, see docs/modules/filesystem.md). The hw_profile line of the job (`profile {json}`, hw_cmds_job.py
`profile stock`, tools/measure/stock_profile.py) is shown above the tables, or "not recorded" when the log has none."""
import json, re, struct, sys
HZ = 3375000.0
TESTS = ['seq read 256K', 'rand read 4K', 'same sector 512', 'seq write 256K', 'seq write 4K', 'rand write 4K']
MODES = {0: 'off', 1: 'stock', 2: 'measure'}
EXPECT = [32, 64, 64, 64, 256, 64]                   # ops per test (src/dev/disk_sim.c dkb_tick)
STATES = {0: 'idle', 1: 'still running when peeked', 2: 'done', 3: 'aborted', 4: 'aborted: the disk mode changed during the run'}
PROF = re.compile(r'^profile (\{.*\})\s*$', re.M)
PEEK = re.compile(r'"sym":\s*"(\w+)",\s*"hex":\s*"([0-9a-fA-F]+)"')


def words(h): return list(struct.unpack('<%dI' % (len(h) // 8), bytes.fromhex(h[:len(h) // 8 * 8])))


def runs(text):
    """[(mode, {state, rng_mib, tests: [dict]})] in log order, from each dkb_c peek followed by its dkb_r peek"""
    out, ctl = [], None
    for sym, hx in PEEK.findall(text):
        if sym == 'dkb_c': ctl = words(hx)
        elif sym == 'dkb_r' and ctl:
            w = words(hx); t = []
            for i in range(min(6, len(w) // 8)):
                ops, nb, tk, er, e1, svc, add, nreq = w[i * 8:i * 8 + 8]
                t.append(dict(ops=ops, bytes=nb, ticks=tk, err=er, err1=e1, svc_us=svc, add_us=add, nreq=nreq,
                              us_op=tk * 1e6 / HZ / ops if ops else 0.0, mbs=nb * HZ / tk / 1e6 if tk else 0.0))
            short = [i for i in range(len(EXPECT)) if i >= len(t) or t[i]['ops'] < EXPECT[i]]
            out.append((ctl[6], dict(state=ctl[1], rng_mib=ctl[7], tests=t, short=short, complete=ctl[1] == 2 and not short))); ctl = None
    return out


def judge(i, v, complete=True):
    """ticket targets for the stock run: 1 random read 16 ms, 0 / 3 sequential 12 MB/s, both +-30 %; a test of a partial run is not judged"""
    if not complete or ('ops' in v and v['ops'] < EXPECT[i]): return 'PARTIAL'
    if i == 1: return 'PASS' if 11200 <= v['us_op'] <= 20800 else 'FAIL'
    if i in (0, 3): return 'PASS' if 8.4 <= v['mbs'] <= 15.6 else 'FAIL'
    return '-'


def profile_line(text):
    """the hw_profile the job log carries: the last `profile {json}` line (stock_profile.JobProfile), else a note that none was recorded"""
    recs = []
    for m in PROF.findall(text):
        try: recs.append(json.loads(m))
        except ValueError: pass
    recs = [r for r in recs if 'hw_profile' in r]
    if not recs: return 'hw_profile: not recorded in the log (a result "at stock" needs `profile stock`)'
    r = recs[-1]; a = r.get('after') or r
    return 'hw_profile: %s (disk_slow %s, g_slow_pm %s, in force %s)' % (r['hw_profile'], a.get('disk_slow'), a.get('g_slow_pm'), r.get('in_force', 'stamp'))


def report(text):
    last = {}
    for m, r in runs(text):
        if r['complete'] or m not in last or not last[m]['complete']: last[m] = r      # (a complete run is not replaced by a partial one)
    lines = [profile_line(text), '']
    for m in (2, 0, 1):
        if m not in last: continue
        r = last[m]
        lines.append('mode %s (state %d, random range %d MiB)%s' % (MODES.get(m, m), r['state'], r['rng_mib'], '' if r['complete'] else
                     '  ** PARTIAL RUN: %s; tests short of their ops: %s **' % (STATES.get(r['state'], 'state %d' % r['state']), ', '.join(TESTS[i] for i in r['short']) or 'none')))
        lines.append('%-16s %4s %10s %8s %4s %12s %12s %7s' % ('test', 'ops', 'us/op', 'MB/s', 'err', 'model us/req', 'applied us', 'extra'))
        for i, v in enumerate(r['tests']):
            lines.append('%-16s %4d %10.0f %8.2f %4d %12.0f %12.0f %7d' % (TESTS[i], v['ops'], v['us_op'], v['mbs'], v['err'],
                         v['svc_us'] / v['nreq'] if v['nreq'] else 0, v['add_us'] / v['nreq'] if v['nreq'] else 0, max(0, v['nreq'] - v['ops']) if v['ops'] >= EXPECT[i] else 0))
        lines.append('')
    if 1 in last and 2 in last:
        lines.append('stock vs measure: added us/op, the model us/req (stock run), the ticket target')
        for i, (a, b) in enumerate(zip(last[1]['tests'], last[2]['tests'])):
            mod = a['svc_us'] / a['nreq'] if a['nreq'] else 0
            lines.append('%-16s added %8.0f us/op   model %8.0f   stock %8.0f us/op %6.2f MB/s   target %s' % (
                TESTS[i], a['us_op'] - b['us_op'], mod, a['us_op'], a['mbs'], judge(i, a, last[1]['complete'] and last[2]['complete'])))
    return '\n'.join(lines)


if __name__ == '__main__':
    print(report('\n'.join(open(p, errors='replace').read() for p in sys.argv[1:])))
