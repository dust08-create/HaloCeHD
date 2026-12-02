#!/usr/bin/env python3
"""dkb_report.py LOG... - #274 (#240 slice 3): the slow-disk bench table from hw job logs (tools/measure/hw_cmds_job.py output that peeked `dkb_c 32` and
`dkb_r 192` after a bench run; src/dev/disk_sim.c holds the layout). One table per mode found (dkb_c word 6: 0 off, 1 stock, 2 measure), the last peek of each
mode wins: per test the ops, us per op, MB/s, errors, the model's service time per request, then for stock the added time against measure and the
check against the D-arch-69 figures (random 4 KiB read about 16 ms, sequential about 12 MB/s, both +-30 %). Ticks are QPC 3,375,000 Hz.
The sequential targets apply to the 256 KiB tests (0 and 3): 4 KiB sequential writes are shown, not judged (a 4 KiB op is under the 2 ms timer floor)."""
import re, struct, sys
HZ = 3375000.0
TESTS = ['seq read 256K', 'rand read 4K', 'same sector 512', 'seq write 256K', 'seq write 4K', 'rand write 4K']
MODES = {0: 'off', 1: 'stock', 2: 'measure'}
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
            out.append((ctl[6], dict(state=ctl[1], rng_mib=ctl[7], tests=t))); ctl = None
    return out


def judge(i, v):
    """ticket targets for the stock run: 1 random read 16 ms, 0 / 3 sequential 12 MB/s, both +-30 %"""
    if i == 1: return 'PASS' if 11200 <= v['us_op'] <= 20800 else 'FAIL'
    if i in (0, 3): return 'PASS' if 8.4 <= v['mbs'] <= 15.6 else 'FAIL'
    return '-'


def report(text):
    last = {}
    for m, r in runs(text): last[m] = r
    lines = []
    for m in (2, 0, 1):
        if m not in last: continue
        r = last[m]
        lines.append('mode %s (state %d, random range %d MiB)' % (MODES.get(m, m), r['state'], r['rng_mib']))
        lines.append('%-16s %4s %10s %8s %4s %12s %12s' % ('test', 'ops', 'us/op', 'MB/s', 'err', 'model us/req', 'applied us'))
        for i, v in enumerate(r['tests']):
            lines.append('%-16s %4d %10.0f %8.2f %4d %12.0f %12.0f' % (TESTS[i], v['ops'], v['us_op'], v['mbs'], v['err'],
                         v['svc_us'] / v['nreq'] if v['nreq'] else 0, v['add_us'] / v['nreq'] if v['nreq'] else 0))
        lines.append('')
    if 1 in last and 2 in last:
        lines.append('stock vs measure: added us/op, the model us/req (stock run), the ticket target')
        for i, (a, b) in enumerate(zip(last[1]['tests'], last[2]['tests'])):
            mod = a['svc_us'] / a['nreq'] if a['nreq'] else 0
            lines.append('%-16s added %8.0f us/op   model %8.0f   stock %8.0f us/op %6.2f MB/s   target %s' % (
                TESTS[i], a['us_op'] - b['us_op'], mod, a['us_op'], a['mbs'], judge(i, a)))
    return '\n'.join(lines)


if __name__ == '__main__':
    print(report('\n'.join(open(p, errors='replace').read() for p in sys.argv[1:])))
