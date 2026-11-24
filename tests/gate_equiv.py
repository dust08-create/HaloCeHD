#!/usr/bin/env python3
"""gate_equiv.py - task 046: did a test-speed change alter what a suite prints? Compares two tests/run_all.py log
directories suite by suite with everything that legitimately differs between two runs removed:
  - the log directory itself (EMU_OUT paths in 'wrote ...' lines) and the build paths / tags on the command line,
  - lines that only report wall-clock time (TIMING below; none of the suites prints one today).
Anything else must be byte-identical: a speed change that moves one digit of a suite's output is not a speed change.

usage: python3 tests/gate_equiv.py BEFORE_DIR AFTER_DIR [--suites gpu,perf] [--show 6] [--times]
       (make the directories with: python3 tests/run_all.py ... --log-dir DIR, same builds on both sides, or
        builds of the same commit under other tags: give --tags 046r=046r2,...)
Prints one line per log (same / DIFF + the first differing lines / missing) and, with --times, the seconds of both runs
from summary.txt. Exit status 1 on any difference or a log missing on one side."""
import argparse, difflib, glob, os, re, sys

TMPDIR = re.compile(r'/tmp/h720-isa-\w+')            # check_isa's build dir
NUM = re.compile(r'-?\d+(?:\.\d+)?')
TIMING = re.compile(r'^\s*(wall|elapsed|took)\b.*\d+(\.\d+)? ?s\s*$')


def norm(path, logdir, tags):
    out = []; tb = False
    for l in open(path, errors='replace').read().splitlines():
        l = l.replace(os.path.abspath(logdir), '<LOG>').replace(logdir, '<LOG>')
        for a, b in tags: l = l.replace(a, b)
        l = TMPDIR.sub('/tmp/h720-isa-X', l)
        if tb and l[:1] in ' \t': continue                 # a suite that dies: the exception line counts, not the frames
        tb = l.startswith('Traceback (most recent call last)')    # (test file line numbers move with any edit)
        if not TIMING.match(l): out.append(l)
    return out


def times(d):
    t = {}
    p = os.path.join(d, 'summary.txt')
    if os.path.exists(p):
        for l in open(p).read().splitlines()[1:]:
            f = l.split()
            if len(f) >= 4 and f[2] in ('PASS', 'FAIL'): t['%s.%s' % (f[0], f[1])] = (f[2], float(f[3]))
    return t


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('before'); ap.add_argument('after')
    ap.add_argument('--suites', help='comma list (gpu,perf,isa,...); default: every log in BEFORE_DIR')
    ap.add_argument('--show', type=int, default=6, help='differing lines to print per log')
    ap.add_argument('--times', action='store_true', help='also print seconds before / after from summary.txt')
    ap.add_argument('--numbers', action='store_true', help='report logs that differ only in numbers (same text and verdicts) separately: for suites whose BASE is not reproducible (host-clock dependent counts); they still need an explanation')
    ap.add_argument('--tags', default='', help='a=b,...: tag a (AFTER side) is the same build as b (BEFORE side)')
    a = ap.parse_args()
    tags = [tuple(x.split('=')) for x in a.tags.split(',') if x]
    want = set('check_isa' if s == 'isa' else 'emu_' + s for s in a.suites.split(',')) if a.suites else None
    tb, ta = times(a.before), times(a.after)
    bad = 0; n = 0; soft = 0; sb = sa = 0.0
    for p in sorted(glob.glob(os.path.join(a.before, '*.log'))):
        name = os.path.basename(p)[:-4]
        if want and name.split('.')[0] not in want: continue
        q = os.path.join(a.after, name + '.log'); n += 1
        tm = ''
        if a.times and name in tb and name in ta:
            tm = '  %7.1fs -> %7.1fs  x%.1f' % (tb[name][1], ta[name][1], tb[name][1] / max(ta[name][1], 0.05)); sb += tb[name][1]; sa += ta[name][1]
            if tb[name][0] != ta[name][0]: tm += '  %s -> %s' % (tb[name][0], ta[name][0])
        if not os.path.exists(q): print('missing  %s' % name); bad += 1; continue
        x, y = norm(p, a.before, []), norm(q, a.after, tags)
        if x == y: print('same     %-28s %6d lines%s' % (name, len(x), tm)); continue
        if a.numbers and len(x) == len(y) and [NUM.sub('N', l) for l in x] == [NUM.sub('N', l) for l in y]:
            k = sum(1 for l, m in zip(x, y) if l != m); soft += 1
            print('numbers  %-28s %6d lines differ only in numbers (same text, same OK / FAIL)%s' % (name, k, tm))
            for l, m in [(l, m) for l, m in zip(x, y) if l != m][:a.show]:
                print('    ' + ' | '.join('%s -> %s' % (p, q) for p, q in zip(NUM.findall(l), NUM.findall(m)) if p != q)[:200])
            continue
        bad += 1; d = [l for l in difflib.unified_diff(x, y, 'before', 'after', lineterm='', n=0) if l[:1] in '+-' and l[:3] not in ('+++', '---')]
        print('DIFF     %-28s %6d differing lines%s' % (name, len(d), tm))
        for l in d[:a.show]: print('    ' + l[:200])
    print('%d logs, %d differ%s%s' % (n, bad, (', %d differ only in numbers' % soft) if a.numbers else '', ('; suite seconds %.0f -> %.0f' % (sb, sa)) if a.times else ''))
    sys.exit(1 if bad or soft or not n else 0)


if __name__ == '__main__':
    main()
