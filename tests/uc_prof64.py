#!/usr/bin/env python3
"""uc_prof64.py - task 048b: the per-function instruction counter of emu_gpu.py prof64 as a C code hook, in the style of uc_cache64.

prof64 counts every executed instruction into the bucket of the C-module function it is in (binary search in the sorted symbol
table), counts function entries (an instruction at the symbol's own address), and treats the retail D3D entry points as one bucket
each (everything executed after one of them, outside the symbol range, up to the next entry or the next symbol-range instruction;
retail code before any entry is 'retail'). As a Python hook that was one unicorn ctypes round trip per instruction (70 % of the
Python callbacks of the contrast suite). Here the whole hook is C; Python only reads the counts back.

  h = install(mu, syms, d3d, hot=None)   syms = [(address, name)] sorted, d3d = {address: name}; C hooks, or PyModel (the original,
                                         with the EMU_HOT064 per-instruction histogram) when EMU_PROF64_PY=1 / EMU_NATIVE=0 / no cc / hot is set
  h.counts() -> (cnt, calls)             dicts in first-seen order (as the Python hook built them)
  h.remove()
"""
import bisect, ctypes, os
import uc_native
from unicorn import UC_HOOK_CODE

C_SRC = r'''
#include <stdint.h>
#include <stdlib.h>
typedef struct {
    uint64_t lo, hi;
    uint32_t nsym, nd3d, last;
    int32_t cur;                    /* current D3D bucket (index into the d3d table) or -1 */
    uint64_t seqc, seqk;
    uint64_t *ads;                  /* nsym sorted addresses (duplicates kept) */
    uint64_t *d3da;                 /* nd3d entry addresses */
    uint64_t *cnt, *calls, *sc, *sk;   /* nsym + nd3d + 1 buckets (the last: retail): counts, calls, first-seen order of each */
} p64_t;

void h720_p64(void *uc, uint64_t addr, uint32_t size, void *ud)
{
    p64_t *p = (p64_t *)ud; uint32_t b; (void)uc; (void)size;
    if (addr >= p->lo && addr < p->hi) {
        uint32_t i = p->last, n = p->nsym;
        p->cur = -1;
        if (!(p->ads[i] <= addr && (i + 1 == n || p->ads[i + 1] > addr))) {      /* the last i with ads[i] <= addr (bisect_right - 1) */
            uint32_t a = 0, z = n;
            while (a < z) { uint32_t m = (a + z) >> 1; if (p->ads[m] <= addr) a = m + 1; else z = m; }
            i = a - 1; p->last = i;
        }
        b = i;
        if (addr == p->ads[i]) { if (!p->calls[b]) p->sk[b] = ++p->seqk; p->calls[b]++; }
    } else {
        uint32_t j;
        for (j = 0; j < p->nd3d; j++) if (addr == p->d3da[j]) {
            p->cur = (int32_t)j; b = p->nsym + j;
            if (!p->calls[b]) p->sk[b] = ++p->seqk; p->calls[b]++;
            break;
        }
        b = p->cur >= 0 ? p->nsym + (uint32_t)p->cur : p->nsym + p->nd3d;
    }
    if (!p->cnt[b]) p->sc[b] = ++p->seqc;
    p->cnt[b]++;
}

p64_t *h720_p64_new(uint64_t lo, uint64_t hi, uint32_t nsym, const uint64_t *ads, uint32_t nd3d, const uint64_t *d3da)
{
    p64_t *p = calloc(1, sizeof *p); uint32_t nb = nsym + nd3d + 1;
    p->lo = lo; p->hi = hi; p->nsym = nsym; p->nd3d = nd3d; p->cur = -1;
    p->ads = malloc(8 * (nsym + 1)); p->d3da = malloc(8 * (nd3d + 1));
    for (uint32_t i = 0; i < nsym; i++) p->ads[i] = ads[i];
    for (uint32_t i = 0; i < nd3d; i++) p->d3da[i] = d3da[i];
    p->cnt = calloc(nb, 8); p->calls = calloc(nb, 8); p->sc = calloc(nb, 8); p->sk = calloc(nb, 8);
    return p;
}
uint64_t *h720_p64_get(p64_t *p, int which) { return which == 0 ? p->cnt : which == 1 ? p->calls : which == 2 ? p->sc : p->sk; }
void h720_p64_free(p64_t *p) { free(p->ads); free(p->d3da); free(p->cnt); free(p->calls); free(p->sc); free(p->sk); free(p); }
'''

_clib = None


def _build():
    lib = uc_native.build_so(C_SRC, 'h720_uc_prof64')
    lib.h720_p64_new.restype = ctypes.c_void_p
    lib.h720_p64_new.argtypes = [ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    lib.h720_p64_get.restype = ctypes.POINTER(ctypes.c_uint64); lib.h720_p64_get.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.h720_p64_free.argtypes = [ctypes.c_void_p]
    return lib


def available():
    global _clib
    if os.environ.get('EMU_PROF64_PY') == '1' or not uc_native.native(): return False
    if _clib is None:
        try: _clib = _build()
        except Exception as e:
            import sys; sys.stderr.write('uc_prof64: Python hook (slow), %s\n' % e)
            _clib = False
    return bool(_clib)


class Handle:
    def __init__(self, mu, syms, d3d):
        self.mu = mu; self._res = None; ads = [a_ for a_, _ in syms]; nm = [n_ for _, n_ in syms]
        d3da = list(d3d); self.names = nm + [d3d[a_] for a_ in d3da] + ['retail']; self.nsym = len(nm)
        A = (ctypes.c_uint64 * max(1, len(ads)))(*ads); D = (ctypes.c_uint64 * max(1, len(d3da)))(*d3da)
        self._s = _clib.h720_p64_new(ads[0], max(ads) + 0x4000, len(ads), A, len(d3da), D)
        h = uc_native._hook_h()
        st = uc_native._uclib.uc_hook_add(mu._uch, ctypes.byref(h), UC_HOOK_CODE, ctypes.cast(_clib.h720_p64, ctypes.c_void_p), ctypes.c_void_p(self._s),
                                          ctypes.c_uint64(1), ctypes.c_uint64(0))
        if st: _clib.h720_p64_free(self._s); raise RuntimeError('uc_hook_add: %d' % st)
        mu._callbacks[h.value] = self; self.handle = h.value

    def counts(self):
        if self._res is not None: return self._res
        n = len(self.names); out = []
        for w in (0, 2), (1, 3):
            v = _clib.h720_p64_get(self._s, w[0]); sq = _clib.h720_p64_get(self._s, w[1])
            rows = sorted((sq[i], self.names[i], v[i]) for i in range(n) if v[i])
            d = {}
            for _, nm, c in rows: d[nm] = d.get(nm, 0) + c
            out.append(d)
        return out[0], out[1]

    def remove(self):
        """takes the hook out and frees the C state; counts() stays readable (the result is read first)"""
        self.mu.hook_del(self.handle)
        if self._s: self._res = self.counts(); _clib.h720_p64_free(self._s); self._s = None


class PyModel:
    """the original Python hook (moved here unchanged from emu_gpu.py prof64): the fallback, the reference of the test, and the EMU_HOT064
    per-instruction histogram (self.hist) of the function `hot`"""
    def __init__(self, mu, syms, d3d, hot=None):
        self.mu = mu; ads = [a_ for a_, _ in syms]; lo, hi = ads[0], max(ads) + 0x4000
        cnt, calls, cur = {}, {}, [None]; hist = self.hist = {}; self.cnt, self.calls = cnt, calls
        nm_addr = {n_: a_ for a_, n_ in syms}
        def hk(uc, ad, sz, ud):
            if lo <= ad < hi:
                nm_ = syms[bisect.bisect_right(ads, ad) - 1][1]; cur[0] = None
                if nm_ == hot: hist[ad] = hist.get(ad, 0) + 1
                if ad == nm_addr[nm_]: calls[nm_] = calls.get(nm_, 0) + 1
            else:
                if ad in d3d: cur[0] = d3d[ad]; calls[cur[0]] = calls.get(cur[0], 0) + 1
                nm_ = cur[0] or 'retail'
            cnt[nm_] = cnt.get(nm_, 0) + 1
        self.handle = mu.hook_add(UC_HOOK_CODE, hk)

    def counts(self): return self.cnt, self.calls
    def remove(self): self.mu.hook_del(self.handle)


def install(mu, syms, d3d, hot=None, force_py=False):
    """syms: [(address, name)] sorted ascending (as sorted((a, n) for n, a in NM32.items())); d3d: {entry address: bucket name}"""
    if not force_py and not hot and available(): return Handle(mu, syms, d3d)
    return PyModel(mu, syms, d3d, hot)
