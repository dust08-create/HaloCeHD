#!/usr/bin/env python3
"""uc_native.py - task 046: keep unicorn hook callbacks out of Python when the hook has nothing to do there.

A UC_HOOK_CODE callback written in Python costs about a microsecond per emulated instruction (ctypes trampoline,
unicorn's exception guard, the callback itself). Most of the suites' per-instruction hooks either only count, or act at
a handful of addresses. The two helpers below register a tiny C callback instead (built at first use with the system C
compiler, loaded with ctypes; no dependency beyond cc and the unicorn the suites already use):

  c = counter(mu, begin, end)              every instruction in [begin, end] (begin > end: everywhere) does c.n += 1 in C.
                                           c.n is readable / writable from Python at any time (also inside other hooks).
  f = code_filter(mu, cb, addrs, begin, end)
                                           cb(uc, addr, size, None) runs in Python only when addr is in f's address set;
                                           f.n counts every instruction in the hook's range (as a counter does).
                                           rules=[(lo, hi, size, bytes, mask)]: also call cb at lo <= addr < hi when the
                                           instruction has that size (0: any) and its first bytes (& mask) are `bytes`
                                           (read from guest memory in C at every such instruction, never cached).
                                           f.add(a) / f.discard(a) / f.set(iterable) change the set at any time, also
                                           from inside cb. WatchSet / WatchDict are a set / dict whose keys stay in a
                                           filter automatically (for hooks that arm addresses while running).
  t = intr_tsc(mu, cb, no, step, t0)      048i: a UC_HOOK_INTR hook: INT `no` (an RDTSC a suite patched to INT no) sets
                                           EDX:EAX = t.t and adds step, in C; cb(uc, intno, None) runs for any other
                                           interrupt. t.t is readable / writable from Python at any time.
  all: .handle is a normal unicorn hook handle: mu.hook_del(x.handle) or x.remove() takes the hook out.

What stays exactly as with a Python hook (so a suite's output cannot change):
  - the hook is still a unicorn code hook over the same range, registered at the same point: unicorn translates the
    same blocks, keeps EIP exact at the same instructions, and calls hooks in the same order;
  - cb is wrapped by unicorn's own exception guard (an exception in cb stops the emulation and is raised by emu_start).
The only difference: cb is not called at addresses outside the set. So the set must hold EVERY address at which cb
would do something; cb itself is left unchanged (it still tests the address), so an address too many is harmless and an
address too few is a silently dead hook. Each converted hook lists its addresses next to the registration.

EMU_NATIVE=0 (or no C compiler / an unknown unicorn layout) falls back to plain Python hooks with the same interface
and results; `python3 tests/uc_native.py` runs a self-test of both paths against each other."""
import ctypes, hashlib, os, platform, shutil, stat, subprocess, sys, tempfile
from unicorn import UC_HOOK_CODE

C_SRC = r'''
#include <stdint.h>
typedef struct {
    uint64_t n;                 /* instructions seen in the hook's range */
    uint64_t mask;              /* table size - 1 (a power of two) */
    uint64_t *tab;              /* open addressing, linear probe; a slot holds address + 1, 0 = empty */
    void (*py)(void *uc, uint64_t addr, uint32_t size, void *ud);
    int (*rd)(void *uc, uint64_t addr, void *bytes, uint64_t size);   /* uc_mem_read */
    uint64_t nrules;
    struct { uint64_t lo, hi; uint32_t size, value, mask, pad; } rule[8];   /* lo <= addr < hi, size 0 = any */
    uint64_t tsc_cpi;           /* task 048b: != 0: a rule match (not an address-set match) is an RDTSC of the virtual clock, done here, not in py */
    int (*regw)(void *uc, int regid, const void *value);                    /* uc_reg_write */
    int r_eax, r_edx, r_eip;
} h720_filter_t;

/* the rule matched at addr: py, or (tsc_cpi) what emu_gpu.py's _host_tsc does: EDX:EAX = tsc_cpi * (instructions seen so far, this one included), EIP = addr + 2 */
static void h720_rule_hit(h720_filter_t *f, void *uc, uint64_t addr, uint32_t size)
{
    if (f->tsc_cpi) {
        uint64_t t = f->tsc_cpi * f->n; uint32_t a = (uint32_t)t, d = (uint32_t)(t >> 32), e = (uint32_t)(addr + 2);
        f->regw(uc, f->r_eax, &a); f->regw(uc, f->r_edx, &d); f->regw(uc, f->r_eip, &e);
    } else f->py(uc, addr, size, 0);
}

void h720_count(void *uc, uint64_t addr, uint32_t size, void *ud) { (void)uc; (void)addr; (void)size; ++*(uint64_t *)ud; }

/* 048i: an interrupt hook whose interrupt `no` is a virtual TSC read: EDX:EAX = t, t += step; any other interrupt goes to py */
typedef struct {
    uint64_t t, step;
    uint32_t no, pad;
    void (*py)(void *uc, uint32_t intno, void *ud);
    int (*regw)(void *uc, int regid, const void *value);
    int r_eax, r_edx;
} h720_itsc_t;

void h720_intr_tsc(void *uc, uint32_t intno, void *ud)
{
    h720_itsc_t *f = (h720_itsc_t *)ud;
    if (intno == f->no) {
        uint32_t a = (uint32_t)f->t, d = (uint32_t)(f->t >> 32);
        f->regw(uc, f->r_eax, &a); f->regw(uc, f->r_edx, &d); f->t += f->step;
    } else f->py(uc, intno, 0);
}

void h720_filter(void *uc, uint64_t addr, uint32_t size, void *ud)
{
    h720_filter_t *f = (h720_filter_t *)ud;
    uint64_t k = addr + 1, i = (addr * 0x9E3779B97F4A7C15ull) >> 40;
    f->n++;
    for (;; i++) {
        uint64_t v = f->tab[i & f->mask];
        if (v == k) { f->py(uc, addr, size, 0); return; }
        if (!v) break;
    }
    if (f->nrules) {            /* instruction bytes: read (once) only when a rule's range and size match */
        uint32_t b = 0; int have = 0; uint64_t r;
        for (r = 0; r < f->nrules; r++) {
            if (addr < f->rule[r].lo || addr >= f->rule[r].hi || (f->rule[r].size && f->rule[r].size != size)) continue;
            if (!have) { have = 1; if (f->rd(uc, addr, &b, 4)) { h720_rule_hit(f, uc, addr, size); return; } }   /* unreadable: let Python decide (the callback is called as for a match) */
            if ((b & f->rule[r].mask) == f->rule[r].value) { h720_rule_hit(f, uc, addr, size); return; }
        }
    }
}
'''


class _RuleT(ctypes.Structure):
    _fields_ = [('lo', ctypes.c_uint64), ('hi', ctypes.c_uint64), ('size', ctypes.c_uint32), ('value', ctypes.c_uint32), ('mask', ctypes.c_uint32), ('pad', ctypes.c_uint32)]


class _FilterT(ctypes.Structure):
    _fields_ = [('n', ctypes.c_uint64), ('mask', ctypes.c_uint64), ('tab', ctypes.POINTER(ctypes.c_uint64)), ('py', ctypes.c_void_p),
                ('rd', ctypes.c_void_p), ('nrules', ctypes.c_uint64), ('rule', _RuleT * 8),
                ('tsc_cpi', ctypes.c_uint64), ('regw', ctypes.c_void_p), ('r_eax', ctypes.c_int), ('r_edx', ctypes.c_int), ('r_eip', ctypes.c_int)]


_lib = None
WHY_PYTHON = None          # set when the Python fallback is in use: the reason


def _owned_private(path, st):
    """POSIX: the path is ours and others cannot write it. Windows has neither uid nor mode bits (the per-user profile ACL stands in)"""
    return os.name == 'nt' or (st.st_uid == os.getuid() and not st.st_mode & 0o022)


def private_dir():
    """~/.cache/h720 (or $XDG_CACHE_HOME/h720): created 0700, and refused unless it is a real directory of ours that others cannot write.
    Windows: always the per-user profile cache, XDG_CACHE_HOME ignored, so the profile's ACL (which stands in for the POSIX owner / mode check) applies"""
    d = os.path.join((os.name != 'nt' and os.environ.get('XDG_CACHE_HOME')) or os.path.expanduser('~/.cache'), 'h720')
    os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode) or not _owned_private(d, st): raise OSError('%s is not a private directory of this user' % d)
    return d


def _compilers():
    """C compilers to try, in order: $CC, cc, gcc; on Windows also clang and the MSYS2 / LLVM installs (not on PATH by default)"""
    cands = [os.environ.get('CC'), 'cc', 'gcc']
    if os.name == 'nt':
        cands += ['clang']
        for root in (os.environ.get('MSYS2_ROOT') or 'C:/msys64', 'C:/msys64'):
            cands += [os.path.join(root, d, 'bin', 'gcc.exe') for d in ('ucrt64', 'mingw64', 'clang64')]
        cands += [os.path.join(os.environ.get(v, ''), 'LLVM', 'bin', 'clang.exe') for v in ('ProgramFiles', 'ProgramW6432')]
    seen = []
    for c in cands:
        if c and c not in seen and (os.name != 'nt' or os.path.isabs(c) is False or os.path.isfile(c)): seen.append(c)
    return seen


def build_so(c_src, stem):
    """the shared object for c_src, built once per source text in the private directory: compiled in a fresh mkdtemp inside it, then renamed
    into place (parallel suites may race). An existing .so is loaded only if it is a regular file of ours that others cannot write.
    (Windows: a .dll, same flow; the helpers are plain C with the one x64 calling convention unicorn also uses; no runtime DLLs needed.)"""
    tag = hashlib.sha256((c_src + sys.platform + platform.machine()).encode()).hexdigest()[:16]
    ext = '.dll' if os.name == 'nt' else '.so'
    so = os.path.join(private_dir(), '%s_%s%s' % (stem, tag, ext))
    if not os.path.lexists(so):
        work = tempfile.mkdtemp(dir=os.path.dirname(so)); src = os.path.join(work, 'x.c'); tmp = os.path.join(work, 'x' + ext)
        err = 'no C compiler (tried $CC, cc, gcc)'
        flags = ['-O2', '-shared', '-static-libgcc'] if os.name == 'nt' else ['-O2', '-shared', '-fPIC']
        try:
            fd = os.open(src, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as fh: fh.write(c_src)
            for cc in _compilers():
                env = None
                if os.name == 'nt' and os.path.isabs(cc):       # MSYS2 gcc finds its cc1 / as / ld DLLs only through PATH (the compiler gets just PATH, SystemRoot and the temp folders)
                    env = {k: os.environ.get(k, '') for k in ('SystemRoot', 'TEMP', 'TMP')}; env['PATH'] = os.path.dirname(cc) + os.pathsep + os.environ.get('PATH', '')
                try: p = subprocess.run([cc, *flags, '-o', tmp, src], capture_output=True, text=True, env=env)
                except OSError: continue
                if p.returncode == 0:
                    os.chmod(tmp, 0o755)       # (a 0002 umask would leave it group-writable, and the owner check below would refuse it)
                    try: os.replace(tmp, so)
                    except OSError:            # Windows: a parallel suite renamed first and has it loaded; ours is the same bytes
                        if not os.path.lexists(so): raise
                    err = None; break
                err = '%s: %s' % (cc, p.stderr.strip()[:200])
        finally: shutil.rmtree(work, ignore_errors=True)
        if err: raise OSError(err)
    st = os.lstat(so)
    if not stat.S_ISREG(st.st_mode) or not _owned_private(so, st): raise OSError('refusing to load %s (not a regular file of this user, or writable by others)' % so)
    return ctypes.CDLL(so)


def _build():
    return build_so(C_SRC, 'h720_uc_native')


def _load():
    global _lib, WHY_PYTHON, _uclib, _uccallback, _CODE_CFUNC, _hook_h
    if _lib is not None or WHY_PYTHON: return _lib
    if os.environ.get('EMU_NATIVE', '1') == '0': WHY_PYTHON = 'EMU_NATIVE=0'; return None
    try:
        from unicorn.unicorn_py3.unicorn import uclib as _uclib, uccallback as _uccallback, HOOK_CODE_CFUNC as _CODE_CFUNC, uc_hook_h as _hook_h
        _lib = _build()
    except Exception as e:                  # the suites must still run (slowly): same results from the Python path
        WHY_PYTHON = '%s: %s' % (type(e).__name__, e)
        sys.stderr.write('uc_native: Python hooks (slow), %s\n' % WHY_PYTHON)
    return _lib


def native():
    """True when the C callbacks are in use"""
    return _load() is not None


def _add(mu, cfn, ud, begin, end, keep, htype=UC_HOOK_CODE):
    h = _hook_h()
    st = _uclib.uc_hook_add(mu._uch, ctypes.byref(h), htype, ctypes.cast(cfn, ctypes.c_void_p), ud, ctypes.c_uint64(begin), ctypes.c_uint64(end))
    if st: raise RuntimeError('uc_hook_add: %d' % st)
    mu._callbacks[h.value] = keep           # as Uc.hook_add: keeps our objects alive, and mu.hook_del(handle) works
    return h.value


class Counter:
    def __init__(self, mu, begin=1, end=0):
        self.mu = mu
        if _load():
            self._c = ctypes.c_uint64(0)
            self.handle = _add(mu, _lib.h720_count, ctypes.cast(ctypes.byref(self._c), ctypes.c_void_p), begin, end, self)
        else:
            self._c = None; self._n = 0
            self.handle = mu.hook_add(UC_HOOK_CODE, self._py, begin=begin, end=end)

    def _py(self, uc, addr, size, ud): self._n += 1

    @property
    def n(self): return self._c.value if self._c is not None else self._n

    @n.setter
    def n(self, v):
        if self._c is not None: self._c.value = v
        else: self._n = v

    def remove(self): self.mu.hook_del(self.handle)

    # a counter drops in where a Python hook kept its count in a list: c[0] is the count, c[1] the hook handle
    def __getitem__(self, i): return (self.n, self.handle)[i]

    def __setitem__(self, i, v):
        if i != 0: raise IndexError(i)
        self.n = v


class Filter:
    def __init__(self, mu, cb, addrs=(), begin=1, end=0, rules=(), tsc_cpi=0):
        """tsc_cpi (task 048b): C does what cb does for RDTSC on a rule match (cb must be exactly: EDX:EAX = tsc_cpi * f.n, EIP = addr + 2); cb still
        runs for address-set matches and in the Python fallback"""
        self.mu = mu; self.cb = cb; self.addrs = set(addrs)
        self.rules = [(lo, hi, size, int.from_bytes(val, 'little'), int.from_bytes(mask or b'\xff' * len(val), 'little')) for lo, hi, size, val, mask in rules]
        assert len(self.rules) <= 8 and all(len(r[3]) <= 4 for r in rules)
        if _load():
            self._f = _FilterT(); self._old = []
            self._f.rd = ctypes.cast(_uclib.uc_mem_read, ctypes.c_void_p).value; self._f.nrules = len(self.rules)
            if tsc_cpi:
                from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_EDX, UC_X86_REG_EIP
                self._f.tsc_cpi = tsc_cpi; self._f.regw = ctypes.cast(_uclib.uc_reg_write, ctypes.c_void_p).value
                self._f.r_eax = UC_X86_REG_EAX; self._f.r_edx = UC_X86_REG_EDX; self._f.r_eip = UC_X86_REG_EIP
            for i, (lo, hi, size, val, mask) in enumerate(self.rules):
                self._f.rule[i].lo = lo; self._f.rule[i].hi = hi; self._f.rule[i].size = size; self._f.rule[i].value = val; self._f.rule[i].mask = mask
            self._fp = _uccallback(mu, _CODE_CFUNC)(lambda uc, address, size, key: cb(uc, address, size, None))
            self._f.py = ctypes.cast(self._fp, ctypes.c_void_p).value
            self._sync()
            self.handle = _add(mu, _lib.h720_filter, ctypes.cast(ctypes.byref(self._f), ctypes.c_void_p), begin, end, self)
        else:
            self._f = None; self._n = 0
            self.handle = mu.hook_add(UC_HOOK_CODE, self._py, begin=begin, end=end)

    def _py(self, uc, addr, size, ud):
        self._n += 1
        if addr in self.addrs: return self.cb(uc, addr, size, None)
        b = None
        for lo, hi, sz, val, mask in self.rules:
            if not lo <= addr < hi or (sz and sz != size): continue
            if b is None:
                try: b = int.from_bytes(uc.mem_read(addr, 4), 'little')
                except Exception: return self.cb(uc, addr, size, None)
            if b & mask == val: return self.cb(uc, addr, size, None)

    def _sync(self):
        """rebuild the C table (sets are a few addresses; a rebuild inside cb is safe: C does not touch the table
        again after calling cb, and the previous tables stay allocated)"""
        if self._f is None: return
        size = 16
        while size < 4 * len(self.addrs): size *= 2
        tab = (ctypes.c_uint64 * size)(); mask = size - 1
        for a in self.addrs:
            i = ((a * 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF) >> 40
            while tab[i & mask]: i += 1
            tab[i & mask] = a + 1
        self._old = self._old[-1:] + [tab]
        if size - 1 >= self._f.mask: self._f.tab = ctypes.cast(tab, ctypes.POINTER(ctypes.c_uint64)); self._f.mask = mask
        else: self._f.mask = mask; self._f.tab = ctypes.cast(tab, ctypes.POINTER(ctypes.c_uint64))

    def add(self, a):
        if a not in self.addrs: self.addrs.add(a); self._sync()

    def discard(self, a):
        if a in self.addrs: self.addrs.discard(a); self._sync()

    def set(self, addrs):
        addrs = set(addrs)
        if addrs != self.addrs: self.addrs = addrs; self._sync()

    @property
    def n(self): return self._f.n if self._f is not None else self._n

    @n.setter
    def n(self, v):
        if self._f is not None: self._f.n = v
        else: self._n = v

    def remove(self): self.mu.hook_del(self.handle)


class _ItscT(ctypes.Structure):
    _fields_ = [('t', ctypes.c_uint64), ('step', ctypes.c_uint64), ('no', ctypes.c_uint32), ('pad', ctypes.c_uint32), ('py', ctypes.c_void_p),
                ('regw', ctypes.c_void_p), ('r_eax', ctypes.c_int), ('r_edx', ctypes.c_int)]


class IntrTsc:
    def __init__(self, mu, cb, no, step, t=0):
        """048i: a UC_HOOK_INTR hook for code whose RDTSC was patched to INT `no`: EDX:EAX = .t, then .t += step, done in C;
        cb(uc, intno, None) runs (in Python) for every other interrupt. .t is readable / writable from Python at any time"""
        self.mu = mu; self.cb = cb; self.no = no; self.step = step
        if _load():
            from unicorn.unicorn_py3.unicorn import HOOK_INTR_CFUNC
            from unicorn import UC_HOOK_INTR
            from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_EDX
            self._f = _ItscT(); self._f.t = t; self._f.step = step; self._f.no = no
            self._f.regw = ctypes.cast(_uclib.uc_reg_write, ctypes.c_void_p).value; self._f.r_eax = UC_X86_REG_EAX; self._f.r_edx = UC_X86_REG_EDX
            self._fp = _uccallback(mu, HOOK_INTR_CFUNC)(lambda uc, intno, key: cb(uc, intno, None))
            self._f.py = ctypes.cast(self._fp, ctypes.c_void_p).value
            self.handle = _add(mu, _lib.h720_intr_tsc, ctypes.cast(ctypes.byref(self._f), ctypes.c_void_p), 1, 0, self, UC_HOOK_INTR)
        else:
            from unicorn import UC_HOOK_INTR
            self._f = None; self._t = t
            self.handle = mu.hook_add(UC_HOOK_INTR, self._py)

    def _py(self, uc, intno, ud):
        if intno != self.no: return self.cb(uc, intno, None)
        from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_EDX
        uc.reg_write(UC_X86_REG_EAX, self._t & 0xffffffff); uc.reg_write(UC_X86_REG_EDX, (self._t >> 32) & 0xffffffff); self._t += self.step

    @property
    def t(self): return self._f.t if self._f is not None else self._t

    @t.setter
    def t(self, v):
        if self._f is not None: self._f.t = v
        else: self._t = v

    def remove(self): self.mu.hook_del(self.handle)


counter, code_filter, intr_tsc = Counter, Filter, IntrTsc


class _Watched:
    """keys of this container are addresses a filter must call Python for. The filter's set is the union of its own
    static addresses (filter.static) and every watched container bound to it."""
    def bind(self, flt):
        self._flt = flt
        if not hasattr(flt, 'static'): flt.static = set(flt.addrs); flt.watched = []
        flt.watched.append(self); self._push(); return self

    def _push(self):
        f = getattr(self, '_flt', None)
        if f is not None: f.set(f.static.union(*f.watched))


class WatchSet(set, _Watched):
    def add(self, a): set.add(self, a); self._push()
    def discard(self, a): set.discard(self, a); self._push()
    def remove(self, a): set.remove(self, a); self._push()
    def clear(self): set.clear(self); self._push()
    def update(self, *a): set.update(self, *a); self._push()
    def pop(self): v = set.pop(self); self._push(); return v
    def _no(self, *a, **k): raise TypeError('WatchSet: use add / discard / remove / clear / update / pop')
    __ior__ = __iand__ = __isub__ = __ixor__ = difference_update = intersection_update = symmetric_difference_update = _no


class WatchDict(dict, _Watched):
    def __setitem__(self, k, v): dict.__setitem__(self, k, v); self._push()
    def __delitem__(self, k): dict.__delitem__(self, k); self._push()
    def pop(self, *a): v = dict.pop(self, *a); self._push(); return v
    def clear(self): dict.clear(self); self._push()
    def update(self, *a, **k): dict.update(self, *a, **k); self._push()
    def setdefault(self, k, d=None): v = dict.setdefault(self, k, d); self._push(); return v
    def popitem(self): v = dict.popitem(self); self._push(); return v
    def __ior__(self, o): raise TypeError('WatchDict: use update')


def _selftest():
    """native against the Python path on the same code: counts, the calls cb gets, add / discard inside cb, a watched
    dict, hook order with a plain Python hook, exceptions, removal"""
    import unicorn
    from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_ECX
    code = bytes.fromhex('b900010000' '40' '40' '49' '75fb' '90' 'f4')   # mov ecx,256; L: inc eax; inc eax; dec ecx; jnz L; nop; hlt
    BASE = 0x10000; L = BASE + 5; END = BASE + len(code) - 1

    def run(force_py):
        global _lib, WHY_PYTHON
        _lib = None; WHY_PYTHON = 'self-test' if force_py else None
        mu = unicorn.Uc(unicorn.UC_ARCH_X86, unicorn.UC_MODE_32); mu.mem_map(BASE, 0x1000); mu.mem_write(BASE, code)
        log = []; wd = WatchDict()
        def cb(uc, a, sz, ud):
            log.append(('f', a, uc.reg_read(UC_X86_REG_ECX)))
            if a == L and uc.reg_read(UC_X86_REG_ECX) == 250: f.add(L + 2); wd[END - 1] = 1
            if a == L + 2 and uc.reg_read(UC_X86_REG_ECX) == 240: f.discard(L + 2); f.discard(L)
            if a == END - 1: wd.pop(a)
        c0 = counter(mu)
        f = code_filter(mu, cb, [L], begin=BASE, end=END, rules=[(BASE, END, 1, b'\x90', None), (L, END, 2, b'\x75\x00', b'\xff\x00'), (BASE, L, 0, b'\x40', None)]); wd.bind(f)
        f.static.add(L + 2)                       # (static follows add / discard by hand in this test)
        plain = mu.hook_add(UC_HOOK_CODE, lambda uc, a, sz, ud: log.append(('p', a)) if a in (L, END - 1) and uc.reg_read(UC_X86_REG_ECX) in (256, 0) else None)
        c1 = counter(mu, L, L + 1)
        f.static.discard(L + 2)
        mu.emu_start(BASE, END); out = [c0.n, c1.n, f.n, len(log), hashlib.sha256(repr(log).encode()).hexdigest()[:12], mu.reg_read(UC_X86_REG_EAX)]
        c1.remove(); c0.n = 0; mu.reg_write(UC_X86_REG_EAX, 0); mu.emu_start(BASE, END); out += [c0.n, c1.n]
        def boom(uc, a, sz, ud): raise KeyError('boom')
        g = code_filter(mu, boom, [END - 1])
        try: mu.emu_start(BASE, END); out.append('no exception')
        except KeyError as e: out.append('KeyError %s at ecx %d' % (e, mu.reg_read(UC_X86_REG_ECX)))
        mu.hook_del(g.handle); f.remove(); mu.hook_del(plain); n = len(log); mu.emu_start(BASE, END); out += [len(log) - n, c0.n]
        return out, (not force_py and native())

    def run_intr(force_py):          # 048i: intr_tsc: INT 0x80 = the virtual TSC in C, INT 0x81 reaches cb, .t read / written between runs
        global _lib, WHY_PYTHON
        from unicorn.x86_const import UC_X86_REG_EBX, UC_X86_REG_EDX, UC_X86_REG_ESI
        _lib = None; WHY_PYTHON = 'self-test' if force_py else None
        # mov ecx,300; xor ebx,ebx; xor esi,esi; L: int 0x80; add ebx,eax; add esi,edx; dec ecx; jnz L; int 0x81; hlt
        icode = bytes.fromhex('b92c010000' '31db' '31f6' 'cd80' '01c3' '01d6' '49' '75f7' 'cd81' 'f4')
        mu = unicorn.Uc(unicorn.UC_ARCH_X86, unicorn.UC_MODE_32); mu.mem_map(BASE, 0x1000); mu.mem_write(BASE, icode)
        seen = []
        tsc = intr_tsc(mu, lambda uc, n, ud: seen.append((n, uc.reg_read(UC_X86_REG_ECX))), 0x80, 50, (1 << 32) - 7000)
        mu.emu_start(BASE, BASE + len(icode) - 1); out = [tsc.t, mu.reg_read(UC_X86_REG_EBX), mu.reg_read(UC_X86_REG_ESI), list(seen)]
        tsc.t = 5; mu.emu_start(BASE, BASE + len(icode) - 1); out += [tsc.t, mu.reg_read(UC_X86_REG_EBX), mu.reg_read(UC_X86_REG_EDX)]
        tsc.remove(); return out

    a, was_native = run(False); b, _ = run(True)
    ia, ib = run_intr(False), run_intr(True)
    globals().update(_lib=None, WHY_PYTHON=None)
    print('native %s' % a); print('python %s' % b); print('intr native %s' % ia); print('intr python %s' % ib)
    t0 = (1 << 32) - 7000
    want_ebx = sum((t0 + 50 * i) & 0xffffffff for i in range(300)) & 0xffffffff
    ok = a == b and a[0] == 1 + 4 * 256 + 1 and a[1] == 512 and a[-1] == a[6] * 3
    ok = ok and ia == ib and ia[:3] == [t0 + 300 * 50, want_ebx, sum((t0 + 50 * i) >> 32 for i in range(300))] and ia[3] == [(0x81, 0)] * 1 and ia[4] == 5 + 300 * 50
    print('uc_native self-test: %s (%s)' % ('ALL OK' if ok else 'FAILED', 'C callbacks' if was_native else 'NO C COMPILER: Python path only'))
    return 0 if ok and was_native else 1


if __name__ == '__main__':
    sys.exit(_selftest())
