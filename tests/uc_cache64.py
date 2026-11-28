#!/usr/bin/env python3
"""uc_cache64.py - task 048a: the task-064 cache model (emu_gpu.py cache64) as C hook callbacks, in the style of uc_native.

The Python model costs a unicorn ctypes round trip for every executed instruction (code hook) and every memory access
(mem hook). Here both hooks are C functions: L1D / L1I (16 KB, 4-way) and L2 (unified, 8-way), 32 B lines, LRU, the
section entry / exit stacks, the counters (instr rd rfo ifetch pf l2hit) per section and per frame, the seam_post reset,
and the prefetcht0 effective address. Only the decode of a prefetch instruction (once per address, capstone) calls
Python. Every number is the same as the Python model's: tests/test_uc_cache64.py runs both and compares.

  h = install(mu, {name: entry address}, l2kb, seam_post)   -> C hooks, or PyModel (the original) with EMU_CACHE64_PY=1 / EMU_NATIVE=0 / no cc
  h.totals() -> {name: dict(instr, rd, rfo, ifetch, pf, l2hit), 'frame': ...}   (bus / cyc are added by the caller)
  h.remove()
"""
import ctypes, os
import uc_native
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_WRITE
from unicorn.x86_const import UC_X86_REG_ESP

C_SRC = r'''
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef struct { uint32_t nset, ways; uint64_t *ln; uint32_t *cnt; } cache_t;      /* per set: lines in LRU order, oldest first */
typedef struct { uint32_t *v; uint32_t n, cap; } stack_t_;
typedef struct { uint64_t key; uint32_t base, index, scale, disp; int pf; } pfe_t;     /* key = address + 1 */

typedef struct {
    int (*rd)(void *uc, uint64_t addr, void *bytes, uint64_t size);          /* uc_mem_read */
    int (*regrd)(void *uc, int regid, void *value);                         /* uc_reg_read */
    int (*resolve)(uint64_t ad, uint32_t sz, uint32_t *out);                /* Python: prefetch operands (once per address) */
    int esp;
    uint64_t seam_post;
    int on; int64_t lastline;
    cache_t l1d, l1i, l2;
    uint32_t nsec, nent; uint64_t *entad; uint32_t *entidx;
    stack_t_ *stk; uint32_t nact;                                            /* nact = number of sections with a non-empty stack */
    uint64_t *tot;                                                          /* (nsec + 1) rows of 6; the last row is the frame */
    pfe_t *pft; uint64_t pmask, pcount;
} c64_t;
typedef struct {
    void (*py)(void *uc, int acc, uint64_t ad, int sz, int64_t val, void *ud);
    int (*regrd)(void *uc, int regid, void *value);
    int eip; uint64_t lo, hi;
} eipf_t;
void h720_mem_eip(void *uc, int acc, uint64_t ad, int sz, int64_t val, void *ud)     /* Python only when EIP is in [lo, hi) */
{
    eipf_t *f = (eipf_t *)ud; uint32_t e = 0;
    f->regrd(uc, f->eip, &e);
    if (e >= f->lo && e < f->hi) f->py(uc, acc, ad, sz, val, 0);
}

enum { K_INSTR, K_RD, K_RFO, K_IFETCH, K_PF, K_L2HIT };

static void cinit(cache_t *c, uint32_t kb, uint32_t ways)
{
    c->ways = ways; c->nset = kb * 1024 / 32 / ways;
    c->ln = calloc((size_t)c->nset * ways, 8); c->cnt = calloc(c->nset, 4);
}
static void cfree(cache_t *c) { free(c->ln); free(c->cnt); }
static void cclear(cache_t *c) { memset(c->cnt, 0, (size_t)c->nset * 4); }
static int chit(cache_t *c, uint64_t ln)
{
    uint32_t s = (uint32_t)(ln % c->nset), n = c->cnt[s], i; uint64_t *st = c->ln + (size_t)s * c->ways;
    for (i = 0; i < n; i++) if (st[i] == ln) { memmove(st + i, st + i + 1, (n - 1 - i) * 8); st[n - 1] = ln; return 1; }
    return 0;
}
static void cput(cache_t *c, uint64_t ln)
{
    uint32_t s = (uint32_t)(ln % c->nset), n = c->cnt[s], i; uint64_t *st = c->ln + (size_t)s * c->ways;
    for (i = 0; i < n; i++) if (st[i] == ln) { memmove(st + i, st + i + 1, (n - 1 - i) * 8); st[n - 1] = ln; return; }
    if (n >= c->ways) { memmove(st, st + 1, (n - 1) * 8); n--; }
    st[n] = ln; c->cnt[s] = n + 1;
}

static void bump(c64_t *s, int k)
{
    uint32_t i;
    s->tot[s->nsec * 6 + k]++;
    if (s->nact) for (i = 0; i < s->nsec; i++) if (s->stk[i].n) s->tot[i * 6 + k]++;
}
static void data(c64_t *s, uint64_t ln, int wr, int pf)
{
    if (chit(&s->l1d, ln)) return;
    if (chit(&s->l2, ln)) { if (!pf) bump(s, K_L2HIT); }
    else { bump(s, pf ? K_PF : wr ? K_RFO : K_RD); cput(&s->l2, ln); }
    cput(&s->l1d, ln);
}

void h720_c64_mem(void *uc, int acc, uint64_t ad, int sz, int64_t val, void *ud)
{
    c64_t *s = (c64_t *)ud; uint64_t a, b;
    (void)uc; (void)val;
    if (!s->on) return;
    a = ad >> 5; b = (ad + (uint64_t)(sz > 1 ? sz : 1) - 1) >> 5;
    for (; a <= b; a++) data(s, a, acc == 17, 0);
}

static pfe_t *pfget(c64_t *s, uint64_t ad)
{
    uint64_t i = (ad * 0x9E3779B97F4A7C15ull) >> 40;
    for (;; i++) { pfe_t *e = &s->pft[i & s->pmask]; if (e->key == ad + 1) return e; if (!e->key) return 0; }
}
static pfe_t *pfadd(c64_t *s, uint64_t ad)
{
    uint64_t i;
    if (4 * (s->pcount + 1) > 3 * (s->pmask + 1)) {                          /* grow */
        pfe_t *old = s->pft; uint64_t om = s->pmask, j;
        s->pmask = 2 * (om + 1) - 1; s->pft = calloc(s->pmask + 1, sizeof(pfe_t));
        for (j = 0; j <= om; j++) if (old[j].key) {
            uint64_t k = ((old[j].key - 1) * 0x9E3779B97F4A7C15ull) >> 40;
            while (s->pft[k & s->pmask].key) k++;
            s->pft[k & s->pmask] = old[j];
        }
        free(old);
    }
    i = (ad * 0x9E3779B97F4A7C15ull) >> 40;
    while (s->pft[i & s->pmask].key) i++;
    s->pft[i & s->pmask].key = ad + 1; s->pcount++; return &s->pft[i & s->pmask];
}

void h720_c64_code(void *uc, uint64_t ad, uint32_t sz, void *ud)
{
    c64_t *s = (c64_t *)ud; uint32_t i; uint64_t l, ln[2]; pfe_t *e; int j;
    if (ad == s->seam_post) { cclear(&s->l1d); cclear(&s->l1i); cclear(&s->l2); s->on = 1; s->lastline = -1; }
    if (!s->on) return;
    if (s->nact) for (i = 0; i < s->nsec; i++) { stack_t_ *k = &s->stk[i]; if (k->n && ad == k->v[k->n - 1]) { k->n--; if (!k->n) s->nact--; } }
    for (i = 0; i < s->nent; i++) if (s->entad[i] == ad) {
        stack_t_ *k = &s->stk[s->entidx[i]]; uint32_t esp = 0, ret = 0;
        s->regrd(uc, s->esp, &esp); s->rd(uc, esp, &ret, 4);
        if (k->n == k->cap) { k->cap = k->cap ? 2 * k->cap : 16; k->v = realloc(k->v, k->cap * 4); }
        if (!k->n) s->nact++;
        k->v[k->n++] = ret; break;
    }
    bump(s, K_INSTR);
    ln[0] = ad >> 5; ln[1] = (ad + sz - 1) >> 5;
    for (j = 0; j < 2; j++) {
        l = ln[j];
        if ((int64_t)l == s->lastline) continue;
        s->lastline = (int64_t)l;
        if (chit(&s->l1i, l)) continue;
        if (chit(&s->l2, l)) bump(s, K_L2HIT); else { bump(s, K_IFETCH); cput(&s->l2, l); }
        cput(&s->l1i, l);
    }
    e = pfget(s, ad);
    if (!e) {
        uint8_t raw[2] = {0, 0}; uint32_t out[4];
        e = pfadd(s, ad);
        if (sz >= 2 && !s->rd(uc, ad, raw, 2) && raw[0] == 0x0f && raw[1] == 0x18 && s->resolve(ad, sz, out)) {
            e->pf = 1; e->base = out[0]; e->index = out[1]; e->scale = out[2]; e->disp = out[3];
        }
    }
    if (e->pf) {
        uint32_t ea = e->disp, v;
        if (e->base) { v = 0; s->regrd(uc, (int)e->base, &v); ea += v; }
        if (e->index) { v = 0; s->regrd(uc, (int)e->index, &v); ea += v * e->scale; }
        data(s, ea >> 5, 0, 1);
    }
}

void *h720_c64_new(void *rd, void *regrd, void *resolve, int esp, uint64_t seam_post, uint32_t l2kb, uint32_t nsec, uint32_t nent,
                   const uint64_t *entad, const uint32_t *entidx)
{
    c64_t *s = calloc(1, sizeof(c64_t));
    s->rd = rd; s->regrd = regrd; s->resolve = resolve; s->esp = esp; s->seam_post = seam_post; s->lastline = -1;
    cinit(&s->l1d, 16, 4); cinit(&s->l1i, 16, 4); cinit(&s->l2, l2kb, 8);
    s->nsec = nsec; s->nent = nent; s->entad = malloc(8 * (nent + 1)); s->entidx = malloc(4 * (nent + 1));
    memcpy(s->entad, entad, 8 * nent); memcpy(s->entidx, entidx, 4 * nent);
    s->stk = calloc(nsec + 1, sizeof(stack_t_)); s->tot = calloc((size_t)(nsec + 1) * 6, 8);
    s->pmask = 1023; s->pft = calloc(1024, sizeof(pfe_t));
    return s;
}
uint64_t *h720_c64_tot(void *p) { return ((c64_t *)p)->tot; }
void h720_c64_free(void *p)
{
    c64_t *s = (c64_t *)p; uint32_t i;
    for (i = 0; i < s->nsec; i++) free(s->stk[i].v);
    cfree(&s->l1d); cfree(&s->l1i); cfree(&s->l2); free(s->entad); free(s->entidx); free(s->stk); free(s->tot); free(s->pft); free(s);
}
'''

KEYS = ('instr', 'rd', 'rfo', 'ifetch', 'pf', 'l2hit')
_clib = None


def _build():
    """a second shared object next to uc_native's, built the same way (private directory, see uc_native.build_so)"""
    lib = uc_native.build_so(C_SRC, 'h720_uc_cache64')
    lib.h720_c64_new.restype = ctypes.c_void_p
    lib.h720_c64_new.argtypes = [ctypes.c_void_p] * 3 + [ctypes.c_int, ctypes.c_uint64, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
    lib.h720_c64_tot.restype = ctypes.POINTER(ctypes.c_uint64); lib.h720_c64_tot.argtypes = [ctypes.c_void_p]
    lib.h720_c64_free.argtypes = [ctypes.c_void_p]
    return lib


def available():
    global _clib
    if os.environ.get('EMU_CACHE64_PY') == '1' or not uc_native.native(): return False
    if _clib is None:
        try: _clib = _build()
        except Exception as e:
            uc_native.WHY_PYTHON = 'cache64: %s' % e
            import sys; sys.stderr.write('uc_cache64: Python hooks (slow), %s\n' % e)
            _clib = False
    return bool(_clib)


_RESOLVE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_uint64, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32))


class Handle:
    def __init__(self, mu, secs, l2kb, seam_post):
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32, x86_const as XC
        from unicorn.x86_const import (UC_X86_REG_EAX, UC_X86_REG_EBX, UC_X86_REG_ECX, UC_X86_REG_EDX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP)
        self.mu = mu; self.names = list(secs); self.err = []
        cs = Cs(CS_ARCH_X86, CS_MODE_32); cs.detail = True
        REG = {XC.X86_REG_EAX: UC_X86_REG_EAX, XC.X86_REG_EBX: UC_X86_REG_EBX, XC.X86_REG_ECX: UC_X86_REG_ECX, XC.X86_REG_EDX: UC_X86_REG_EDX,
               XC.X86_REG_ESI: UC_X86_REG_ESI, XC.X86_REG_EDI: UC_X86_REG_EDI, XC.X86_REG_EBP: UC_X86_REG_EBP, XC.X86_REG_ESP: UC_X86_REG_ESP}

        def resolve(ad, sz, out):                     # as the Python model: the first operand's memory reference (a failure is raised after the run)
            try:
                raw = bytes(mu.mem_read(ad, sz)); ins = next(cs.disasm(raw, ad)); m_ = ins.operands[0].mem
                b_, i_ = (REG[m_.base] if m_.base else 0), (REG[m_.index] if m_.index else 0)
                out[0] = b_; out[1] = i_; out[2] = m_.scale & 0xFFFFFFFF; out[3] = m_.disp & 0xFFFFFFFF
                return 1
            except BaseException as e:
                self.err.append(e); uc_native._uclib.uc_emu_stop(mu._uch); return 0
        self._resolve = _RESOLVE(resolve)
        ent = {a_: i_ for i_, (n_, a_) in enumerate(secs.items())}      # (the last section of an address wins, as the Python dict)
        ea = (ctypes.c_uint64 * max(1, len(ent)))(*ent.keys()); ei = (ctypes.c_uint32 * max(1, len(ent)))(*ent.values())
        rd = ctypes.cast(uc_native._uclib.uc_mem_read, ctypes.c_void_p); rr = ctypes.cast(uc_native._uclib.uc_reg_read, ctypes.c_void_p)
        self._s = _clib.h720_c64_new(rd, rr, ctypes.cast(self._resolve, ctypes.c_void_p), UC_X86_REG_ESP, seam_post, l2kb, len(secs), len(ent), ea, ei)
        ud = ctypes.c_void_p(self._s)
        self._keep = [ea, ei]
        self.h_mem = self._add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, ctypes.cast(_clib.h720_c64_mem, ctypes.c_void_p), ud)
        self.h_code = self._add(UC_HOOK_CODE, ctypes.cast(_clib.h720_c64_code, ctypes.c_void_p), ud)

    def _add(self, typ, cfn, ud):
        h = uc_native._hook_h()
        st = uc_native._uclib.uc_hook_add(self.mu._uch, ctypes.byref(h), typ, cfn, ud, ctypes.c_uint64(1), ctypes.c_uint64(0))
        if st: raise RuntimeError('uc_hook_add: %d' % st)
        self.mu._callbacks[h.value] = self
        return h.value

    def totals(self):
        t = _clib.h720_c64_tot(self._s); out = {}
        for i, n_ in enumerate(self.names + ['frame']): out[n_] = {k: t[6 * i + j] for j, k in enumerate(KEYS)}
        return out

    def remove(self):
        self.mu.hook_del(self.h_mem); self.mu.hook_del(self.h_code)
        if self.err: raise self.err[0]

    def free(self):
        if self._s: _clib.h720_c64_free(self._s); self._s = None


class PyModel:
    """the original Python model (moved here unchanged from emu_gpu.py cache64): the fallback and the reference of the test"""
    def __init__(self, mu, secs, l2kb, seam_post):
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32
        from capstone import x86_const as XC
        from unicorn.x86_const import (UC_X86_REG_EAX, UC_X86_REG_EBX, UC_X86_REG_ECX, UC_X86_REG_EDX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP)
        import struct
        r = lambda a: struct.unpack('<I', mu.mem_read(a, 4))[0]
        mem = lambda a, n: bytes(mu.mem_read(a, n))
        self.mu = mu
        cs = Cs(CS_ARCH_X86, CS_MODE_32); cs.detail = True
        class C:
            def __init__(s_, kb, ways): s_.ways = ways; s_.nset = kb * 1024 // 32 // ways; s_.sets = {}
            def hit(s_, ln):                       # True = present (made most recent)
                st = s_.sets.get(ln % s_.nset)
                if st is not None and ln in st: st.remove(ln); st.append(ln); return True
                return False
            def put(s_, ln):
                st = s_.sets.setdefault(ln % s_.nset, [])
                if ln in st: st.remove(ln)
                elif len(st) >= s_.ways: st.pop(0)
                st.append(ln)
            def clear(s_): s_.sets.clear()
        l1d, l1i, l2 = C(16, 4), C(16, 4), C(l2kb, 8)
        ent = {a_: n_ for n_, a_ in secs.items()}; act = {n_: [] for n_ in secs}
        Z = lambda: dict(instr=0, rd=0, rfo=0, ifetch=0, pf=0, l2hit=0)
        tot = {n_: Z() for n_ in secs}; tot['frame'] = Z(); on = [False]; pfc = {}; lastline = [-1]
        self.tot = tot
        def bump(k):
            tot['frame'][k] += 1
            for n_, st_ in act.items():
                if st_: tot[n_][k] += 1
        def data(ln, wr, pf=False):
            if l1d.hit(ln): return
            if l2.hit(ln):
                if not pf: bump('l2hit')
            else: bump('pf' if pf else 'rfo' if wr else 'rd'); l2.put(ln)
            l1d.put(ln)
        def hmem(uc, acc, ad, sz, val, ud):
            if not on[0]: return
            wr = acc == UC_MEM_WRITE
            for ln in range(ad >> 5, ((ad + max(sz, 1) - 1) >> 5) + 1): data(ln, wr)
        REG = {XC.X86_REG_EAX: UC_X86_REG_EAX, XC.X86_REG_EBX: UC_X86_REG_EBX, XC.X86_REG_ECX: UC_X86_REG_ECX, XC.X86_REG_EDX: UC_X86_REG_EDX,
               XC.X86_REG_ESI: UC_X86_REG_ESI, XC.X86_REG_EDI: UC_X86_REG_EDI, XC.X86_REG_EBP: UC_X86_REG_EBP, XC.X86_REG_ESP: UC_X86_REG_ESP}
        def hcode(uc, ad, sz, ud):
            if ad == seam_post: l1d.clear(); l1i.clear(); l2.clear(); on[0] = True; lastline[0] = -1
            if not on[0]: return
            for n_, st_ in act.items():
                if st_ and ad == st_[-1]: st_.pop()
            n_ = ent.get(ad)
            if n_ is not None: act[n_].append(r(uc.reg_read(UC_X86_REG_ESP)))
            bump('instr')
            for ln in ((ad >> 5), ((ad + sz - 1) >> 5)):
                if ln == lastline[0]: continue
                lastline[0] = ln
                if l1i.hit(ln): continue
                if l2.hit(ln): bump('l2hit')
                else: bump('ifetch'); l2.put(ln)
                l1i.put(ln)
            b_ = pfc.get(ad)
            if b_ is None:
                raw = bytes(mem(ad, sz)); b_ = False
                if raw[:2] == b'\x0f\x18':
                    ins = next(cs.disasm(raw, ad)); m_ = ins.operands[0].mem; b_ = (m_.base, m_.index, m_.scale, m_.disp)
                pfc[ad] = b_
            if b_:
                ea = (b_[3] + (uc.reg_read(REG[b_[0]]) if b_[0] else 0) + (uc.reg_read(REG[b_[1]]) * b_[2] if b_[1] else 0)) & 0xFFFFFFFF
                data(ea >> 5, False, pf=True)
        self.h1 = mu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, hmem); self.h2 = mu.hook_add(UC_HOOK_CODE, hcode)

    def totals(self): return self.tot
    def remove(self): self.mu.hook_del(self.h1); self.mu.hook_del(self.h2)
    def free(self): pass


def install(mu, secs, l2kb, seam_post, force_py=False):
    """the model's hooks on mu: C when possible (and EMU_CACHE64_PY is not 1), else the Python original. Same totals either way."""
    if not force_py and available(): return Handle(mu, secs, l2kb, seam_post)
    return PyModel(mu, secs, l2kb, seam_post)


class _EipF(ctypes.Structure):
    _fields_ = [('py', ctypes.c_void_p), ('regrd', ctypes.c_void_p), ('eip', ctypes.c_int), ('lo', ctypes.c_uint64), ('hi', ctypes.c_uint64)]


class MemInCode:
    """a memory hook over [begin, end] whose Python callback cb(uc, access, addr, size, value, None) is only called while EIP is in
    [lo, hi): the C side reads EIP (as cb's own uc.reg_read(UC_X86_REG_EIP) would) and skips the rest. cb must still do its own EIP test
    (an extra call is harmless, a missing one is not). .handle works with mu.hook_del."""
    def __init__(self, mu, htype, cb, lo, hi, begin=1, end=0):
        from unicorn import UC_HOOK_MEM_WRITE
        from unicorn.x86_const import UC_X86_REG_EIP
        from unicorn.unicorn_py3.unicorn import HOOK_MEM_ACCESS_CFUNC
        self.mu = mu; self._f = _EipF()
        self._cb = uc_native._uccallback(mu, HOOK_MEM_ACCESS_CFUNC)(lambda uc, acc, ad, sz, val, key: cb(uc, acc, ad, sz, val, None))
        self._f.py = ctypes.cast(self._cb, ctypes.c_void_p).value
        self._f.regrd = ctypes.cast(uc_native._uclib.uc_reg_read, ctypes.c_void_p).value
        self._f.eip = UC_X86_REG_EIP; self._f.lo = lo; self._f.hi = hi
        h = uc_native._hook_h()
        st = uc_native._uclib.uc_hook_add(mu._uch, ctypes.byref(h), htype, ctypes.cast(_clib.h720_mem_eip, ctypes.c_void_p),
                                          ctypes.cast(ctypes.byref(self._f), ctypes.c_void_p), ctypes.c_uint64(begin), ctypes.c_uint64(end))
        if st: raise RuntimeError('uc_hook_add: %d' % st)
        mu._callbacks[h.value] = self; self.handle = h.value


def mem_in_code(mu, htype, cb, lo, hi, begin=1, end=0):
    """MemInCode when the C path is on, else the plain Python hook (same results; handle for hook_del either way)"""
    if available(): return MemInCode(mu, htype, cb, lo, hi, begin, end).handle
    return mu.hook_add(htype, cb, begin=begin, end=end)
