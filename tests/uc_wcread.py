#!/usr/bin/env python3
"""uc_wcread.py - task 044b (#44 rule 4): the CPU never reads write-combined memory.

Write-combined (WC) memory (protect 0x404 = PAGE_READWRITE | PAGE_WRITECOMBINE) is for the CPU to WRITE and the GPU to read; an
uncached CPU read of it is slow on hardware (every read is a bus round trip). The emulators do not model that, so this helper
turns it into a check: it knows the WC ranges and counts every GUEST (emulated x86) data read that lands in one.

  wc = uc_wcread.Trap(mu, symbols, 'emu_gpu')      symbols = {name: address} (the suite's map; OCC_ prefix is dropped)
  wc.alloc(base, size, protect, owner)             the emulated allocator handed out a block: a WC range when protect & 0x400
  wc.free(base)                                    ... and took it back
  wc.fixed(owner, base, size)                      a WC range the suite declares (fb pool, back-buffer alias)
  wc.finish()                                      print the verdict line; K > 0 fails the suite (at interpreter exit)

What counts: unicorn memory-READ hooks on the guest's data reads (UC_HOOK_MEM_READ). What does not: instruction fetches, guest
WRITES, and anything the host Python does with mu.mem_read / mu.mem_write (the push-buffer decode, the GPU model, the checks).
The hooks are C functions (the same way as tests/uc_cache64.py, built by uc_native.build_so), bounded to the clusters the WC
ranges lie in, so reads elsewhere cost nothing; inside a cluster C finds the exact range by binary search. EMU_NATIVE=0 or no C
compiler: the same logic as a Python hook on the same bounds (slow, same results); Trap.native tells which one is in use.

Each offender is reported as (function symbol, EIP, first address, range owner, count). tests/wcread_baseline.txt lists today's
real offenders: `symbol reason` per line (# comments). A read by a function that is not listed is NEW and fails the suite.

  python3 tests/uc_wcread.py     self test of the pieces that need no emulator (baseline parser, symbol lookup, clustering)
"""
import atexit, bisect, ctypes, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import uc_native
from unicorn import UC_HOOK_MEM_READ
from unicorn.x86_const import UC_X86_REG_EIP

HERE = os.path.dirname(os.path.abspath(__file__))
BASELINE = os.path.join(HERE, 'wcread_baseline.txt')
WC_BIT = 0x400                      # PAGE_WRITECOMBINE
CLUSTER_GAP = 0x1000000             # WC ranges closer than this share one unicorn hook (the exact test is done in C)
# SENTINEL: an unmapped 4 KB range at the top of the address space that is always hooked when eager=True (the default). A unicorn memory hook that exists from the
# first translation makes every guest access go through the hook machinery; one added later misses reads of blocks and TLB entries made before it. The sentinel
# keeps the hook alive before the first WC range exists; nothing is ever mapped there, so it never fires.
SENTINEL = (0xFFFFF000, 0xFFFFFFFF)   # [lo, hi): hi - 1 is the last hooked byte
TCAP = 4096                         # distinct (EIP, range) pairs kept; more are counted as `lost` (and fail the suite)

C_SRC = r'''
#include <stdint.h>
typedef struct { uint64_t lo, hi; uint32_t rid, pad; } wseg_t;                /* a live WC range, sorted by lo, disjoint */
typedef struct { uint32_t eip, rid; uint64_t cnt, first; } went_t;            /* distinct (eip, rid); cnt == 0: empty slot */
typedef struct {
    int (*regrd)(void *uc, int regid, void *value);
    int r_eip; uint32_t nseg; wseg_t *seg;
    uint64_t total, lost, ran; uint64_t tcap; went_t *t; uint64_t nent;
} wc_t;

void h720_wcread(void *uc, int acc, uint64_t ad, int sz, int64_t val, void *ud)
{
    wc_t *s = (wc_t *)ud; uint32_t lo = 0, hi = s->nseg, e = 0; uint64_t i, h; wseg_t *g;
    (void)acc; (void)val;
    s->ran++;
    uint64_t last = ad + (uint64_t)(sz > 0 ? sz : 1);                       /* the access is [ad, last); a segment is hit when it overlaps that */
    while (lo < hi) { uint32_t m = (lo + hi) / 2; if (s->seg[m].lo < last) lo = m + 1; else hi = m; }
    if (!lo) return;
    g = &s->seg[lo - 1];
    if (ad >= g->hi) return;
    s->regrd(uc, s->r_eip, &e);
    s->total++;
    h = (((uint64_t)e << 20) ^ g->rid) * 0x9E3779B97F4A7C15ull >> 40;
    for (i = 0;; i++) {
        went_t *w = &s->t[(h + i) % s->tcap];
        if (w->cnt && w->eip == e && w->rid == g->rid) { w->cnt++; return; }
        if (!w->cnt) {
            if (4 * (s->nent + 1) > 3 * s->tcap) { s->lost++; return; }
            w->eip = e; w->rid = g->rid; w->cnt = 1; w->first = ad; s->nent++; return;
        }
    }
}
'''


class _Seg(ctypes.Structure):
    _fields_ = [('lo', ctypes.c_uint64), ('hi', ctypes.c_uint64), ('rid', ctypes.c_uint32), ('pad', ctypes.c_uint32)]


class _Ent(ctypes.Structure):
    _fields_ = [('eip', ctypes.c_uint32), ('rid', ctypes.c_uint32), ('cnt', ctypes.c_uint64), ('first', ctypes.c_uint64)]


class _State(ctypes.Structure):
    _fields_ = [('regrd', ctypes.c_void_p), ('r_eip', ctypes.c_int), ('nseg', ctypes.c_uint32), ('seg', ctypes.POINTER(_Seg)),
                ('total', ctypes.c_uint64), ('lost', ctypes.c_uint64), ('ran', ctypes.c_uint64), ('tcap', ctypes.c_uint64),
                ('t', ctypes.POINTER(_Ent)), ('nent', ctypes.c_uint64)]


_clib = None


def _load_c():
    """the shared object (None when the C hooks are not in use: EMU_NATIVE=0, no compiler)"""
    global _clib
    if _clib is None:
        _clib = False
        if uc_native.native():
            try: _clib = uc_native.build_so(C_SRC, 'h720_uc_wcread')
            except Exception as e:
                uc_native.WHY_PYTHON = 'wcread: %s' % e
                sys.stderr.write('uc_wcread: Python hooks (slow), %s\n' % e)
    return _clib or None


class Off:
    """what a suite gets without EMU_WCREAD=1: no hook, no output (a memory hook changes what the suites' own measuring hooks see, e.g. emu_gpu BENCH032)"""
    native = False
    def alloc(self, base, size, protect, owner='kernel'): return base
    def fixed(self, owner, base, size): pass
    def free(self, base): pass
    def finish(self): pass


def for_suite(mu, symbols, suite):
    """Trap installed eagerly (the hook exists from the start: full fidelity) when EMU_WCREAD=1, else Off"""
    return Trap(mu, symbols, suite) if os.environ.get('EMU_WCREAD') == '1' else Off()


def read_baseline(path=BASELINE):
    """{function symbol: reason}; a line without a reason is an error (the baseline is a list of bugs, each with its why)"""
    out = {}
    if not os.path.exists(path): return out
    for n, ln in enumerate(open(path), 1):
        ln = ln.strip()
        if not ln or ln.startswith('#'): continue
        p = ln.split(None, 1)
        if len(p) < 2: raise ValueError('%s:%d: baseline line needs `symbol reason`' % (path, n))
        out[p[0]] = p[1]
    return out


def clusters(ranges, gap=CLUSTER_GAP):
    """[(lo, hi)] merged: sorted ranges that overlap or lie less than `gap` apart become one"""
    out = []
    for lo, hi in sorted(ranges):
        if out and lo - out[-1][1] < gap: out[-1][1] = max(out[-1][1], hi)
        else: out.append([lo, hi])
    return [tuple(c) for c in out]


class Trap:
    def __init__(self, mu, symbols, suite, baseline=None, native=None, eager=True):
        self.mu = mu; self.suite = suite
        self.baseline = read_baseline() if baseline is None else baseline
        pairs = sorted((a, n[4:] if n.startswith('OCC_') else n) for n, a in symbols.items() if a >= 0x10000)
        self._sa = [a for a, _ in pairs]; self._sn = [n for _, n in pairs]
        self.ranges = []                    # rid -> dict(lo, hi, owner, protect, live)
        self._live = {}                     # (lo, hi) -> rid (a block handed out again at the same place reuses its range)
        self._by_base = {}                  # base -> rid
        self._hooks = {}                    # (lo, hi) of a cluster -> hook handle
        self._keep = []
        lib = _load_c() if native is None else (_load_c() if native else None)
        self.native = lib is not None
        self._pyhits = {}; self._pyseg = []; self._pylo = []; self._pyran = 0
        if self.native:
            self._st = _State(); self._t = (_Ent * TCAP)(); self._segs = (_Seg * 1)()
            self._st.regrd = ctypes.cast(uc_native._uclib.uc_reg_read, ctypes.c_void_p).value; self._st.r_eip = UC_X86_REG_EIP
            self._st.tcap = TCAP; self._st.t = ctypes.cast(self._t, ctypes.POINTER(_Ent)); self._st.seg = ctypes.cast(self._segs, ctypes.POINTER(_Seg))
            self._cfn = ctypes.cast(lib.h720_wcread, ctypes.c_void_p)
        self._done = False
        self.eager = eager
        if eager: self._sync()                # the hook exists from the start (see SENTINEL)

    # ---- ranges ----
    # A range is a block the allocator handed out with the WC bit; `pieces` are the parts of it still live. A block handed out later over
    # (part of) a live one TRIMS that part away (whatever its protect): the old block is gone there, whether or not the suite's allocator
    # model called free (emu_gpu resets / frees host-side, wraps the burst ring, returns one fixed address again and again).
    def alloc(self, base, size, protect, owner='kernel'):
        """the emulated allocator returned `base` for `size` bytes with `protect`; returns base (so a stub can `return wc.alloc(...)`)"""
        if base and size:
            if protect & WC_BIT: self._place(base, base + size, owner, protect)
            elif self._trim(base, base + size): self._sync()
        return base

    def fixed(self, owner, base, size):
        """a WC range the suite declares itself (a block its allocator model does not hand out: the fb pool, a hand-set base)"""
        self._place(base, base + size, owner, WC_BIT)

    def free(self, base):
        rid = self._by_base.pop(base, None)
        if rid is None: return
        r = self.ranges[rid]; r['pieces'] = []; r['live'] = False; self._live.pop((r['lo'], r['hi']), None); self._sync()

    def _trim(self, lo, hi):
        """cut [lo, hi) out of every live range; True when anything changed"""
        changed = False
        for rid in list(self._live.values()):
            r = self.ranges[rid]; new = []
            for a, b in r['pieces']:
                if b <= lo or a >= hi: new.append((a, b))
                else:
                    changed = True
                    if a < lo: new.append((a, lo))
                    if b > hi: new.append((hi, b))
            r['pieces'] = new
            if not new: r['live'] = False; self._live.pop((r['lo'], r['hi']), None)
        return changed

    def _place(self, lo, hi, owner, protect):
        rid = self._live.get((lo, hi))
        if rid is not None and self.ranges[rid]['pieces'] == [(lo, hi)]:       # the same block again, untouched: one range
            self.ranges[rid]['owner'] = owner; self._by_base[lo] = rid; return
        self._trim(lo, hi)
        rid = len(self.ranges); self.ranges.append(dict(lo=lo, hi=hi, owner=owner, protect=protect, live=True, pieces=[(lo, hi)]))
        self._live[(lo, hi)] = rid; self._by_base[lo] = rid; self._sync()

    def _segments(self):
        """[(lo, hi, rid)] sorted: the live pieces of every range (disjoint by construction)"""
        return sorted((a, b, rid) for rid in self._live.values() for a, b in self.ranges[rid]['pieces'])

    def _sync(self):
        segs = self._segments()
        if self.native:
            arr = (_Seg * max(1, len(segs)))()
            for i, (lo, hi, rid) in enumerate(segs): arr[i].lo = lo; arr[i].hi = hi; arr[i].rid = rid
            self._keep = self._keep[-1:] + [arr]
            self._st.seg = ctypes.cast(arr, ctypes.POINTER(_Seg)); self._st.nseg = len(segs)
        else:
            self._pyseg = segs; self._pylo = [s[0] for s in segs]
        want = set(clusters([(lo, hi) for lo, hi, _ in segs] + ([SENTINEL] if self.eager else [])))
        for c in [c for c in self._hooks if c not in want]: self.mu.hook_del(self._hooks.pop(c))
        new = want - set(self._hooks); first = not self._hooks
        for c in new: self._hooks[c] = self._hook(c)
        if new and first: self.mu.ctl_flush_tb()    # the first hook: code translated before it would not call it, translate again (a Trap can be created at any time). Later
                                                    # clusters need no flush (the memory-hook instrumentation is already there) and a flush mid-run moved emu_gpu's timing checks

    def _hook(self, c):
        lo, hi = c
        if self.native:
            h = uc_native._hook_h()
            st = uc_native._uclib.uc_hook_add(self.mu._uch, ctypes.byref(h), UC_HOOK_MEM_READ, self._cfn, ctypes.cast(ctypes.byref(self._st), ctypes.c_void_p),
                                              ctypes.c_uint64(max(lo - 15, 0)), ctypes.c_uint64(hi - 1))
            if st: raise RuntimeError('uc_hook_add: %d' % st)
            self.mu._callbacks[h.value] = self
            return h.value
        bounds = (max(lo - 15, 0), hi - 1)               # a Python hook, bounded to the cluster of WC ranges (gate hotpath check: bounds are not constants here)
        return self.mu.hook_add(UC_HOOK_MEM_READ, self._py, None, *bounds)

    def _py(self, uc, acc, ad, sz, val, ud):
        self._pyran += 1
        i = bisect.bisect_left(self._pylo, ad + max(sz, 1)) - 1                  # the last segment starting below the end of the access
        if i < 0 or ad >= self._pyseg[i][1]: return
        e = uc.reg_read(UC_X86_REG_EIP); rid = self._pyseg[i][2]
        cnt, first = self._pyhits.get((e, rid), (0, ad))
        self._pyhits[(e, rid)] = (cnt + 1, first)

    # ---- results ----
    def hits(self):
        """{(eip, rid): (count, first address)}"""
        if not self.native: return dict(self._pyhits)
        return {(e.eip, e.rid): (e.cnt, e.first) for e in self._t if e.cnt}

    @property
    def total(self): return self._st.total if self.native else sum(c for c, _ in self._pyhits.values())

    @property
    def lost(self): return self._st.lost if self.native else 0

    @property
    def calls(self):
        """how many times the C callback ran (reads inside a cluster, WC or not): proof that the C path was in use"""
        return self._st.ran if self.native else self._pyran

    def sym(self, eip):
        i = bisect.bisect_right(self._sa, eip) - 1
        return self._sn[i] if i >= 0 and eip - self._sa[i] < 0x10000 else 'sub_%x' % eip

    def offenders(self):
        """[(symbol, eip, first address, owner, count, baselined)] sorted by symbol, eip"""
        out = []
        for (e, rid), (cnt, first) in self.hits().items():
            s = self.sym(e); out.append((s, e, first, self.ranges[rid]['owner'], cnt, s in self.baseline))
        return sorted(out)

    def counts(self):
        """(N reads, M baselined, K new); reads that did not fit the table (lost) are new"""
        offs = self.offenders(); m = sum(o[4] for o in offs if o[5])
        n = sum(o[4] for o in offs) + self.lost
        return n, m, n - m

    def verdict(self, out=print):
        """prints the verdict line; returns K (the new offenders)"""
        return verdict_all([self], out)

    def finish(self):
        """print the verdict line when the interpreter exits (after the suite's own ALL OK line)"""
        finish_all([self])

    def remove(self):
        for h in self._hooks.values(): self.mu.hook_del(h)
        self._hooks.clear()


def verdict_all(traps, out=print):
    """one line for one or more traps (a suite that boots several emulators): `wcread: R ranges, H hook calls, N guest reads, M baselined, K new`.
    R = blocks registered as write-combined, H = times the C hook ran (reads inside a cluster of WC ranges, WC or not): both show that the
    trap was wired up. Returns the number of failures: K new reads, plus one when no range was ever registered (broken routing must not read as 0)."""
    n = m = k = r = h = 0
    for t in traps:
        a, b, c = t.counts(); n += a; m += b; k += c; r += len(t.ranges); h += t.calls
        if c:
            for s, e, ad, o, cnt, base in t.offenders():
                if not base: out('  wcread NEW %s EIP 0x%x read 0x%x (%s) x%d' % (s, e, ad, o, cnt))
            if t.lost: out('  wcread NEW %d reads not recorded (table full)' % t.lost)
    out('wcread: %d ranges, %d hook calls, %d guest reads, %d baselined, %d new' % (r, h, n, m, k))
    if not r: out('  wcread FAIL no write-combined range was registered: the allocator routing is broken or the suite has no WC block')
    return k + (0 if r else 1)


def finish_all(traps):
    """verdict_all at interpreter exit; a failure makes the exit status 1"""
    state = [False]
    def at_exit():
        if state[0]: return
        state[0] = True
        bad = verdict_all(traps); sys.stdout.flush(); sys.stderr.flush()
        if bad: os._exit(1)
    atexit.register(at_exit)


def _selftest():
    assert clusters([(0x1000, 0x2000), (0x1800, 0x3000), (0x5000000, 0x5001000)]) == [(0x1000, 0x3000), (0x5000000, 0x5001000)]
    import tempfile
    with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False) as f: f.write('# c\nfoo_fn the reason\n\n')
    assert read_baseline(f.name) == {'foo_fn': 'the reason'}
    with open(f.name, 'w') as g: g.write('bare\n')
    try: read_baseline(f.name); raise SystemExit('baseline line without a reason accepted')
    except ValueError: pass
    os.unlink(f.name)
    print('uc_wcread self test OK')


if __name__ == '__main__':
    _selftest()
