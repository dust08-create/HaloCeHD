#!/usr/bin/env python3
"""gate_prof.py - task 046: where does a suite's time go? Runs one tests/emu_*.py unchanged and counts every unicorn
hook callback that reaches Python, per hook (callback name, the line that registered it, hook type, bounded or not).

usage: python3 tests/gate_prof.py [--top 25] [--cprofile out.prof] tests/emu_gpu.py builds/x.xbe builds/x.map [...]
       (environment as for the suite: EMU_OUT, EMU_GPU_ONLY, ...)
The table goes to stderr at exit, so the suite's stdout is still its own log. Counting costs about one extra Python call
per callback: use the counts, not the seconds. Hooks registered by tests/uc_native.py (C) never reach Python and are
listed with the calls C counted, when it counts them."""
import atexit, os, runpy, sys, time
import unicorn

rows = {}          # key -> [calls, registrations]
_add = unicorn.Uc.hook_add
TYPES = {unicorn.UC_HOOK_CODE: 'code', unicorn.UC_HOOK_BLOCK: 'block', unicorn.UC_HOOK_INTR: 'intr',
         unicorn.UC_HOOK_MEM_READ: 'rd', unicorn.UC_HOOK_MEM_WRITE: 'wr', unicorn.UC_HOOK_INSN_INVALID: 'inval'}


def tname(t):
    return TYPES.get(t) or '+'.join(n for b, n in TYPES.items() if t & b) or hex(t)


def hook_add(self, htype, callback, user_data=None, begin=1, end=0, *aux):
    f = sys._getframe(1)
    while f.f_back and os.sep + 'unicorn' + os.sep in f.f_code.co_filename: f = f.f_back   # unicorn 2.1 wraps hook_add per arch
    co = getattr(callback, '__code__', None)
    name = '%s:%d' % (getattr(callback, '__qualname__', '?'), co.co_firstlineno) if co else repr(callback)[:40]
    key = (name, '%s:%d' % (os.path.basename(f.f_code.co_filename), f.f_lineno), tname(htype),
           'all' if begin > end else ('1 addr' if begin == end else 'range'))
    r = rows.setdefault(key, [0, 0]); r[1] += 1

    def counted(*a):
        r[0] += 1
        return callback(*a)
    return _add(self, htype, counted, user_data, begin, end, *aux)


def report(top, t0):
    tot = sum(r[0] for r in rows.values())
    w = sys.stderr.write
    w('\ngate_prof: %d Python hook callbacks, %.0f s wall (counting overhead included)\n' % (tot, time.time() - t0))
    w('%14s %6s  %-5s %-6s %-22s %s\n' % ('calls', 'share', 'type', 'scope', 'registered at', 'callback (def line); times registered'))
    for k, r in sorted(rows.items(), key=lambda kv: -kv[1][0])[:top]:
        w('%14d %5.1f%%  %-5s %-6s %-22s %s; %d\n' % (r[0], 100.0 * r[0] / max(tot, 1), k[2], k[3], k[1], k[0], r[1]))


def main():
    a = sys.argv[1:]; top = 25; prof = None
    while a and a[0].startswith('--'):
        if a[0] == '--top': top = int(a[1]); a = a[2:]
        elif a[0] == '--cprofile': prof = a[1]; a = a[2:]
        else: sys.exit(__doc__)
    if not a: sys.exit(__doc__)
    unicorn.Uc.hook_add = hook_add
    sys.argv = a; sys.path.insert(0, os.path.dirname(os.path.abspath(a[0])))
    atexit.register(report, top, time.time())
    if prof:
        import cProfile
        cProfile.run('runpy.run_path(%r, run_name="__main__")' % a[0], prof)
    else:
        runpy.run_path(a[0], run_name='__main__')


if __name__ == '__main__':
    main()
