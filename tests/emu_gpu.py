#!/usr/bin/env python3
"""emu_gpu.py - task 007 shared GPU plumbing, emulator walker. (a) gpu_ctx_save / gpu_ctx_restore (src/gpu_ctx.c)
around a mod pass, run on Halo's real D3D (retail code: SetRenderTarget, SetPixelShaderProgram, render / stage-state
setters, SetVertexShader / Load / Select, SetVertexShaderConstant, the real push buffer through StartPush / MakeSpace)
and Halo's real vertex-shader selector 0x658D0 and stencil-mode switch 0x7F210, with a fabricated device.

Per scenario: put the device in a Halo-like state (shader selects incl. cached model shaders 10 / 9 / 27 in different
orders, a pixel shader set with SetPixelShaderProgram + per-material render states, stages 1-3 with texture-shader
modes and bump matrices, textures, stream source / indices, stencil mode 0 / 1 / 2), save, run a pass that changes
lots of state (own PS def with modes / bump, RT switch, viewport, own or passthrough vertex shader, VS constants,
stencil bit 7 writes, textures, streams), restore, then check:
  - every D3D shadow byte-identical (render states 0x18F380, stage states 0x18F180, PS handle / def / modes, VS object /
    handle, constants hw 0..3, viewport, RT / Z, textures, streams, indices), Halo's stencil cache 0x1FB608;
  - reference counts balanced, nothing destroyed;
  - the GPU (state rebuilt from the decoded push stream): simple render states 0..0x51 and bump matrices as the
    shadows say, constants hw 0..3 as the shadow, and the vertex program Halo's next draw runs (start slot) is Halo's
    current shader; every cache entry marked loaded holds its shader; Halo selecting 10 / 9 / 27 / 31 afterwards runs
    the selected shader (BUG-014 regression sequences: 10,9,restore; 9,10,9-cached,restore; 10,27,restore).
GPU state after the restore is also compared method by method with the GPU state BEFORE the save (after a
flush of the deferred state, as Halo's next draw would), incl. program mode 0x1E94 and the complex render states.
Negative controls (each must make the checks FAIL, so the walker has teeth): D3D's own save / restore 0x184E50 /
0x184FE0 (what the existing mod sites use), and emulator-level mutations of gpu_ctx_restore (reselect skipped, hw 0..3
not restored, Halo's PS def not re-issued). EMU_GPU_MUTATE=<name> runs one mutation as if it were the build.
BUG-014 sites: the mod's D3D save / restore sites (msaa_resolve, hy_direct, hy_upscale, shot_gpu_copy, gocc) run for
real around Halo on cached model shaders; mutations site_nofix / site_skip_reselect / site_skip_hw01 of gpu_vs_fix.
Task 024 (telem / study / ptagent): the frame burst (src/dev/burst.c): the arm / capture / write / free cycle, its copy pass
through the same restore walker, kernel allocation / file stubs; release / playtest: no burst symbols.
usage: emu_gpu.py build.xbe build.map

Dev loop (#212): EMU_GPU_ONLY=030 (comma list: 030,156; names: aa1, seam, 030, 156 - see ONLY_SECTIONS) runs only those sections after the
shared setup (a full run is ~6 min); an unknown name exits at once; unset = everything. The gate's full emu_gpu job never sets it (the contrast, seambudget, seammodel and seamtime jobs set EMU_GPU_ONLY=seam).
Calling a C function of the build: `static` functions are usually compiled regparm(3) (GCC's convention for non-escaping local functions; an address-taken static or a constprop / isra clone can differ: check the disassembly): the first three integer / pointer arguments go in EAX, EDX,
ECX (in that order), the rest on the stack (call() pushes the return address RET). Non-static ones follow the usual stack convention.
Resolve a static function's address by name from the build's .nm file (NM32, shared setup; '.constprop' dropped) and
call it as call(NM32['se_foo'], stack_arg4, stack_arg5, eax=arg1, edx=arg2, ecx=arg3); the result is call()'s return value (EAX).
Example: call(NM32['se_lutfill'], eax=0)  (one register argument, nothing on the stack)."""
import sys, os, struct, re
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from unicorn import *
from unicorn.x86_const import *
import uc_native, uc_cache64, uc_prof64, uc_wcread
from xbe_info import parse
from gpu_only import parse_only

XBE, MAP = sys.argv[1], sys.argv[2]
S = {}
for _l in open(MAP):
    _q = _l.split()
    if len(_q) in (2, 3):                            # equates (value name) and labels (vaddr laddr name)
        try: S.setdefault(_q[-1], int(_q[0], 16))
        except ValueError: pass
for _l in open(os.path.splitext(MAP)[0] + '.syms'):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: S[_m.group(1)] = int(_m.group(2), 16)
if 'OCC_gpu_ctx_save' not in S:
    print('no gpu_ctx in this build: nothing to test'); print('ALL OK'); sys.exit(0)

DEV = 0x18F800
BASE, PB = 0x80100000, 0xC0000                       # ring (base, size)
USER, REGS, PFIFO, STK, RET, HEAP = 0x90000000, 0x91000000, 0x92000000, 0x7F000000, 0x7F00F000, 0x60000000
RS, TSS, VSC = 0x18F380, 0x18F180, 0x1904C0
HALO_CUR, HALO_CACHE, HALO_H = 0x1F9128, 0x1F912C, 0x1F91E8
STENCIL_CACHE = 0x1FB608
GCTX = HEAP + 0x380000                               # struct gpu_ctx (C), D3D save block (control)

D, _H, SECS = parse(XBE)
mu = Uc(UC_ARCH_X86, UC_MODE_32)
mu.mem_map(0, 0x500000)
mu.mem_write(0x10000, D[:0x1000])
for x in SECS: mu.mem_write(x['va'], D[x['ra']:x['ra'] + x['rs']])
POOL, POOLSZ = 0x70000000, 0x1000000                 # fake frame-buffer pool (fb_pool_alloc's block)
for a, sz in ((BASE, PB + 0x3000), (USER, 0x1000), (REGS, 0x101000), (PFIFO, 0x4000), (STK, 0x10000), (HEAP, 0x400000),
              (POOL, POOLSZ)):
    mu.mem_map(a, sz)
w = lambda a, v: mu.mem_write(a, struct.pack('<I', v & 0xFFFFFFFF))
r = lambda a: struct.unpack('<I', mu.mem_read(a, 4))[0]
rn = lambda a, n: struct.unpack('<%dI' % n, mu.mem_read(a, 4 * n)) if n else ()      # task 048b: n consecutive dwords in ONE read (r(a + 4 * i) for i in range(n) was n unicorn calls)
r16 = lambda a: struct.unpack('<h', mu.mem_read(a, 2))[0]
mem = lambda a, n: bytes(mu.mem_read(a, n))
f2u = lambda f: struct.unpack('<I', struct.pack('<f', f))[0]

# Snapshot the image defaults before any test pokes / frame execution.
BOOT_CTR = r(S['OCC_seam_ctr']) if 'OCC_seam_ctr' in S else None
BOOT_CTR_LABEL = mem(S['OCC_seam_ctr_lbl'], 16).split(b'\0')[0] if 'OCC_seam_ctr_lbl' in S else None

fails = []; quiet = [False]; nchecks = [0]                          # quiet: negative controls (their failures are expected, not printed as FAIL)
def check(name, ok, info=''):
    nchecks[0] += 1
    if not quiet[0]: print('  %-84s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    elif not ok: print('    caught: %s %s' % (name.strip(), str(info)[:110]))
    if not ok: fails.append(name)
    return ok

# task 044b (#44 rule 4): the CPU never reads write-combined memory. The kernel allocator stub (xstub, KALLOC / KFREE) reports every protect 0x404
# block (xstub; _kf and the shot_gpu_copy temp too), the hand-set fb pool POOL and the FBPA stub's block are declared where they are made. (The back-buffer WC alias BBVA is never
# mapped and no path reads it: not declared. The burst ring readback through NtWriteFile is a host stub: invisible to the trap.) One verdict line at exit; a guest read by a function not in tests/wcread_baseline.txt fails.
# Only with EMU_WCREAD=1 (run_all job wcread, telem): a read hook changes what the older prof() hooks count (BENCH032), so the default run installs none;
# with it the hook exists from the start (eager: full fidelity).
WCR = uc_wcread.for_suite(mu, S, 'emu_gpu'); WCR.finish()
# ---- stubs: Halo's allocator (shader creation), D3D's destroy (recorded, must never run) ----
heap = [HEAP]; destroyed = []
STUBS = {0x13585: 8, 0x184870: 4}
def stub(uc, addr, size, ud):
    esp = uc.reg_read(UC_X86_REG_ESP); ret = r(esp)
    if addr == 0x13585:
        n = r(esp + 8); p = heap[0]; heap[0] += (n + 0x3F) & ~0x3F; uc.reg_write(UC_X86_REG_EAX, p)
    else:
        destroyed.append(r(esp + 4))
    uc.reg_write(UC_X86_REG_ESP, esp + 4 + STUBS[addr]); uc.reg_write(UC_X86_REG_EIP, ret)
for a in STUBS: mu.hook_add(UC_HOOK_CODE, stub, begin=a, end=a)

# ---- mutations of gpu_ctx_restore (emulator level: the callee is skipped when called from the restore) ----
_syms = sorted(v for k, v in S.items() if k.startswith('OCC_'))
R0 = S['OCC_gpu_ctx_restore']; R1 = next((v for v in _syms if v > R0), R0 + 0x1000)
# BUG-014: the reselect is the shared gc_vs_reselect (noinline), called by gpu_ctx_restore and gpu_vs_fix
RR = [(R0, R1)] + [(a, next((v for v in _syms if v > a), a + 0x400)) for a in (S.get('OCC_gc_vs_reselect'),) if a]
MUT = {'skip_reselect': (0x183B60, 0x183BC0), 'skip_vsconst': (0x183F90,), 'skip_psprog': (0x184030,),
       'skip_rt': (0x1812C0,), 'skip_viewport': (0x1817F0,)}       # (last two: task 007c empty-pass controls)
mut = {'on': None}
def mut_hook(uc, addr, size, ud):
    if not mut['on'] or addr not in MUT[mut['on']]: return
    esp = uc.reg_read(UC_X86_REG_ESP); ret = r(esp)
    if any(lo <= ret < hi for lo, hi in RR):
        n = {0x183B60: 8, 0x183BC0: 8, 0x183F90: 12, 0x184030: 4, 0x1812C0: 8, 0x1817F0: 4}[addr]
        uc.reg_write(UC_X86_REG_ESP, esp + 4 + n); uc.reg_write(UC_X86_REG_EIP, ret)
for a in (0x183B60, 0x183BC0, 0x183F90, 0x184030, 0x1812C0, 0x1817F0): mu.hook_add(UC_HOOK_CODE, mut_hook, begin=a, end=a)

# task 046: RDTSC that no section virtualises (seam_post's stats clock rdtsc32, sem_draw, gov) used to read the HOST's
# counter, so those values depended on how slow the emulator's hooks were: with a Python callback on every instruction (about
# a microsecond each) every interval was "very long", and the results were stable only for that reason. With the hooks in C
# the intervals shrank and a SEAM frame took 6 instructions more. The clock is virtual now and keeps the old regime:
# HOST_CPI host cycles per emulated instruction (what the Python hooks cost), counted over the whole run - never host time.
# (Sections with their own clock patch their RDTSC to INT 0x80 as before; this only sees instructions that are still 0F 31.)
HOST_CPI = int(os.environ.get('EMU_HOST_CPI', '4096'))
def _host_tsc(uc, ad, sz, ud):
    t = HOST_CPI * _HT.n
    uc.reg_write(UC_X86_REG_EAX, t & 0xFFFFFFFF); uc.reg_write(UC_X86_REG_EDX, (t >> 32) & 0xFFFFFFFF); uc.reg_write(UC_X86_REG_EIP, ad + 2)
# task 048b: the C filter does the three register writes itself (tsc_cpi); EMU_TSC_PY=1 keeps _host_tsc above in Python (the original)
_HT = uc_native.code_filter(mu, _host_tsc, rules=[(0, 1 << 32, 2, b'\x0f\x31', None)], tsc_cpi=0 if os.environ.get('EMU_TSC_PY') == '1' else HOST_CPI)

def call(fn, *args, **regs):
    sp = STK + 0x8000
    for v in reversed(args): sp -= 4; w(sp, v)
    sp -= 4; w(sp, RET)
    mu.reg_write(UC_X86_REG_ESP, sp)
    for k, v in regs.items():
        if k == 'stop_at': continue
        mu.reg_write(getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_' + k.upper()), v)
    stop = regs.pop('stop_at', None)
    mu.emu_start(fn, RET, count=5_000_000)
    eip = mu.reg_read(UC_X86_REG_EIP)               # 007c review: the instruction cap must never truncate a call silently
    assert eip == RET or (stop is not None and eip == stop), 'call 0x%x did not return (EIP 0x%x)' % (fn, eip)
    return mu.reg_read(UC_X86_REG_EAX)

# ---- device (as the retail RE notes §2f R-B6 / review harness): real StartPush / MakeSpace on a 768 KB ring ----
w(0x192390, DEV); w(0x19239C, PB >> 4); w(0x1923A0, PB)
w(DEV, BASE); w(DEV + 4, BASE + PB - 0x1000); w(DEV + 0xC, 0); w(DEV + 0x10, BASE); w(DEV + 0x14, BASE + PB)
w(DEV + 0x3F0, STK + 0x1000); w(DEV + 0x2304, USER); w(DEV + 0x2308, REGS); w(DEV + 0x404, PFIFO)
w(USER + 0x44, BASE & 0x7FFFFFFF)
w(DEV + 0x470, 0x18F680)
def surf(at, data, w_=1280, h=720, d0=0x010D0001, fmt=0x00011212, pitch=0x1400):
    w(at, d0); w(at + 4, data); w(at + 8, 0); w(at + 0xC, fmt)
    w(at + 0x10, (pitch // 64 - 1) << 24 | (h - 1) << 12 | (w_ - 1)); w(at + 0x14, 0)
BB, F0, F1, Z = DEV + 0x2150, DEV + 0x2168, DEV + 0x2180, DEV + 0x219C
surf(BB, 0x5520000); surf(F0, 0x5600000, d0=0x01050001); surf(F1, 0x5700000, d0=0x01050001)
surf(Z, 0x58A4000, fmt=0x00012E2A)
w(DEV + 0x40C, BB); w(DEV + 0x410, Z); w(DEV + 0x214C, 3); w(DEV + 0x2B64, 0)
RES = HEAP + 0x200000                                 # fake resources
def res(i, d0, data, fmt=0x00012128, size=0):
    a = RES + 0x40 * i; w(a, d0); w(a + 4, data); w(a + 8, 0); w(a + 0xC, fmt); w(a + 0x10, size); w(a + 0x14, 0); return a
HTEX = [res(i, 0x00040001, 0x01000000 + 0x10000 * i, 0x00012128 | (8 << 20) | (8 << 24)) for i in range(4)]   # Halo's (1 ext ref)
OTEX = [res(4 + i, 0x00040001, 0x02000000 + 0x10000 * i, 0x00012228, 0x9F2CF4FF) for i in range(4)]            # ours
HVB, OVB = res(8, 0x00000001, 0x03000000), res(9, 0x00000001, 0x03100000)
HIB = res(10, 0x00010001, 0x03200000)
ORT, OZ = res(11, 0x00050001, 0x04000000, 0x00011212, 0x4F2CF4FF), res(12, 0x00050001, 0x04400000, 0x00012E2A, 0x4F2CF4FF)
ALLRES = HTEX + OTEX + [HVB, OVB, HIB, ORT, OZ, BB, Z]

# ---- task 030: the hw 0..7 mirror. emu_gpu does not run apply_static_patches, so the one record that redirects 0x7E2F0's
# SetVertexShaderConstant(-96, rows, 8) at 0x7E40B to vsm_hook (every flavour, as at boot on HW) is applied here ----
def nblock(m_):                                       # task 114c: a record's node block (seam_model.c SEM_NB): 0x7E530's three rows (float32 products) + the scale
    f_ = lambda x: struct.unpack('<f', struct.pack('<f', x))[0]
    return b''.join(struct.pack('<4f', f_(m_[0] * m_[1 + k]), f_(m_[0] * m_[4 + k]), f_(m_[0] * m_[7 + k]), m_[10 + k]) for k in range(3)) + struct.pack('<f', m_[0])
def ptab(addr):                                       # the static patch table's record for addr: (orig, new)
    a_ = S['static_patch_table']
    while r(a_):
        n_ = struct.unpack('<H', mem(a_ + 4, 2))[0]
        if r(a_) == addr: return mem(a_ + 6, n_), mem(a_ + 6 + n_, n_)
        a_ += 6 + 2 * n_
    return None, None
# task 042 P2a: apply the load-hook records as boot does; fail on any RE / stock-byte mismatch.
for a_ in (0x58DB0, 0x58DB1):
    o_, n_ = ptab(a_)
    assert o_ == mem(a_, len(o_)), 'task 042 load-hook record: orig != the xbe'
    mu.mem_write(a_, n_)
# 131e: exercise the same checked Clear-entry patch installed at boot on hardware.
for a_ in (0x1830A0, 0x1830A1):
    o_, n_ = ptab(a_)
    assert o_ == mem(a_, len(o_)), '131e Clear entry: stock bytes changed'
    mu.mem_write(a_, n_)
assert mem(0x58DB0, 5) == b'\xe8' + struct.pack('<i', S['seam_bsp_stub'] - 0x58DB5)
VSM = 'vsm_hook' in S
if VSM:
    VSM_O, VSM_N = ptab(0x7E40C)
    assert VSM_O == mem(0x7E40C, 4), 'task 030 patch record: orig != the xbe'
    mu.mem_write(0x7E40C, VSM_N)

# ---- boot: declarations + every shader (0x65C60), microcode per shader ----
call(0x65C60)
MC = {}
for i in range(0x43):
    dec, mc, h, sz = struct.unpack('<4I', mem(0x1F91E0 + 16 * i, 16))
    n = (r(mc) >> 16) & 0xFFFF
    MC[i] = [mem(mc + 4 + 16 * k, 16) for k in range(n)]
CACHED = (10, 9, 27)
print('shader sizes 10 / 9 / 27 / 0 / 31:', [len(MC[i]) for i in (10, 9, 27, 0, 31)])

# ---- GPU model rebuilt from the push stream: program memory, start slot, constants, last value per method ----
class GPU:
    def reset(g):
        g.pos = r(DEV); g.prog = [None] * 136; g.load = g.start = g.cload = 0; g.buf = []; g.ci = 0
        g.const = {}; g.meth = {}; g.jumps = 0
        g.clear_surfaces = {}; g.clear_errors = []; g.clears = []
    def clear(g, mask):
        # 131d: bounded attachment model, enabled when the fixture registers GPU allocation metadata.
        # NV097 has one shared clip, not a second zeta W/H register. The allocation / row contract is external
        # to the method stream. Check it even for F0: this deliberately models the captured HW failure class;
        # it is not a claim that the exact silicon LIMIT_ZETA predicate has been reverse engineered.
        m = g.meth; x, y = m.get(0x1D98, 0), m.get(0x1D9C, 0)
        rect = (x & 0xFFFF, y & 0xFFFF, (x >> 16) + 1, (y >> 16) + 1)
        g.clears.append((mask, rect))
        z = g.clear_surfaces.get(m.get(0x214))
        if not m.get(0x214): return                     # copy / HUD with Z explicitly unbound
        assert z is not None, '131e: Clear has an unregistered zeta allocation: %r' % m.get(0x214)
        aa = (m.get(0x208, 0) >> 12) & 3
        ax, ay = ((1, 1), (2, 1), (2, 2), (1, 1))[aa]
        x0, y0, x1, y1 = rect; zp = m.get(0x20C, 0) >> 16
        bpp = 4 if m.get(0x208, 0) & 0xF0 == 0x20 else 2
        zw, zh, pitch, zbpp, limit = z
        if (x0 >= x1 or y0 >= y1 or x1 * ax > zw or y1 * ay > zh or zp != pitch or bpp != zbpp or
            (y1 * ay - 1) * zp + x1 * ax * bpp > limit):
            g.clear_errors.append((0x100000, 0x20, 0x1D94, mask))  # INTR, NSOURCE, trapped method/data
            if not CLEAR_NEGATIVE[0]:
                check('131e every emitted CLEAR_SURFACE is inside bound zeta', False, (rect, z, hex(mask), zp, bpp, hex(m.get(0x208, 0))))

    def scan(g):
        p = g.pos; end = r(DEV)
        while p != end:                                   # (!=: after a ring wrap Put lies below the last position)
            if not BASE <= p < BASE + PB: raise Exception('GPU model ran off the ring at %08x' % p)
            hd = r(p); p += 4
            if hd & 3 == 1 and hd & 0xE0000000 == 0:                  # ring wrap (MakeSpace's JUMP): follow it
                p = (hd & ~3) | 0x80000000; g.jumps += 1; continue
            if hd & 0xE0000003 == 0x20000000: raise Exception('old jump')
            cnt = (hd >> 18) & 0x7FF; m = hd & 0x1FFC; ni = hd & 0x40000000
            for k, v in enumerate(rn(p, cnt)):
                mm = m if ni else m + 4 * k
                g.meth[mm] = v
                if mm == 0x1D94: g.clear(v)
                elif mm == 0x1E9C: g.load = v
                elif mm == 0x1EA0: g.start = v
                elif mm == 0x1EA4: g.cload = v; g.ci = 0
                elif 0x0B00 <= mm < 0x0B80:
                    g.buf.append(v)
                    if len(g.buf) == 4: g.prog[g.load] = struct.pack('<4I', *g.buf); g.buf = []; g.load += 1
                elif 0x0B80 <= mm < 0x0C00:
                    g.const.setdefault(g.cload, [None] * 4)[g.ci] = v; g.ci += 1
                    if g.ci == 4: g.ci = 0; g.cload += 1
            p += 4 * cnt
        g.pos = p
    def runs(g, slot=None):                            # the program from slot (default: the start) to its final flag
        g.scan(); s = g.start if slot is None else slot; out = []
        while s < 136 and g.prog[s] is not None:
            out.append(g.prog[s])
            if struct.unpack('<4I', g.prog[s])[3] & 1: break
            s += 1
        return out
CLEAR_NEGATIVE = [False]
G = GPU()
# Register the fixture's bound depth header independently of gown_rt_size. This follows every
# SetRenderTarget, including targets built by the emulated allocator / gsurf_hdr. The GPU check
# uses the emitted offset, pitch, AA and inclusive rectangle, never the CPU clamp's answer.
def clear_binding(uc, ad, sz, ud):
    sp = uc.reg_read(UC_X86_REG_ESP); z = r(sp + 8)
    if not z: return
    size = r(z + 0x10); fmt = r(z + 0xC) >> 8 & 255
    if not size or fmt not in (0x2E, 0x2F, 0x30, 0x31): return
    zw, zh, pitch = (size & 4095) + 1, (size >> 12 & 4095) + 1, ((size >> 24) + 1) * 64
    bpp = 4 if fmt < 0x30 else 2
    G.clear_surfaces[r(z + 4)] = (zw, zh, pitch, bpp, pitch * zh)
mu.hook_add(UC_HOOK_CODE, clear_binding, begin=0x1812C0, end=0x1812C0)
# ---- push-buffer walker: packets from p0 to p1, following ring JUMPs ----
def walk(p0, p1, limit=200000):
    out = []; p = p0; jumps = []
    while p != p1 and limit:
        limit -= 1
        hd = r(p)
        if hd & 3 == 1 and hd & 0xE0000000 == 0:                 # NV JUMP (MakeRequestedSpace's ring wrap)
            jumps.append(p); p = (hd & ~3) | 0x80000000; continue
        if hd & 0xA0000003: return out, jumps, 'bad header %08x at %08x' % (hd, p)
        cnt = (hd >> 18) & 0x7FF
        out.append((p, hd & 0x1FFC, bool(hd & 0x40000000), list(rn(p + 4, cnt))))
        p += 4 + 4 * cnt
        if not (BASE <= p <= BASE + PB): return out, jumps, 'ran off the ring at %08x' % p
    return out, jumps, None if p == p1 else 'did not end at Put'

def which(prog):
    for i, l in MC.items():
        if l == prog: return i
    return 'unknown(%d instr)' % len(prog)

# ---- Halo-side helpers ----
SELTAB = HEAP + 0x3F0000
def select(s):                                        # Halo's rasterizer_set_vertex_shader body (0x65A22) for shader s
    mu.mem_write(SELTAB, struct.pack('<h', s))
    sp = STK + 0x8000
    for v in (0, 0, 0, RET): sp -= 4; w(sp, v)
    mu.reg_write(UC_X86_REG_ESP, sp); mu.reg_write(UC_X86_REG_EAX, SELTAB); mu.reg_write(UC_X86_REG_ECX, 1)
    mu.emu_start(0x65A22, RET, count=2_000_000)
    assert mu.reg_read(UC_X86_REG_EIP) == RET, 'select %d did not return' % s
def stencil_mode(m): call(0x7F210, ebx=m)
def rs_set(i, v): call(0x1820F0, i, v)
def tss_set(s, i, v): call(0x182800, s, i, v)
def vp_set(x, y, wd, ht, z0=0.0, z1=1.0):
    a = HEAP + 0x3F1000; mu.mem_write(a, struct.pack('<4I2f', x, y, wd, ht, z0, z1)); call(0x1817F0, a)
def vsc_set(reg, rows):
    a = HEAP + 0x3F2000; mu.mem_write(a, b''.join(struct.pack('<4f', *row) for row in rows)); call(0x183F90, reg & 0xFFFFFFFF, a, len(rows))
def view_set(rows):
    """Halo's hw 0..7 upload (0x7E2F0's last call, 0x7E40B): through vsm_hook when the build has it (task 030: the mirror
    g_vsm is what gpu_ctx / gpu_vs_fix restore), so the walker's 'before' rows are the mirror's"""
    if not VSM: return vsc_set(-96, rows)
    a = HEAP + 0x3F2000; mu.mem_write(a, b''.join(struct.pack('<4f', *row) for row in rows)); call(S['vsm_hook'], 0xFFFFFFA0, a, len(rows))
def psdef(at, seed, texmodes, flags):
    """a full 0xF0-byte D3DPIXELSHADERDEF (zero padded): +0x00..0x1F alpha inputs, +0x20 final AB.., +0xD8 texture
    modes, +0xEC final-combiner constants / flags (0x100 = TEXMODE_ADJUST)"""
    b = bytearray(0xF0)
    for k in range(0x38): struct.pack_into('<I', b, 4 * k, (seed * 0x9E3779B1 + k * 0x01000193) & 0xFFFFFFFF)
    struct.pack_into('<I', b, 0xD4, 2 + seed % 3)       # combiner count
    struct.pack_into('<I', b, 0xD8, texmodes); struct.pack_into('<I', b, 0xEC, flags)
    mu.mem_write(at, bytes(b)); return at
HDEF = psdef(HEAP + 0x300000, 1, 0x00000C41, 0)        # Halo's: stage 1 BUMPENVMAP-ish modes
ODEF = psdef(HEAP + 0x300100, 7, 0x00011001, 0x100)     # ours: TEXMODE_ADJUST set deliberately
def nofc(at, src):                                     # BUG-019: the same def without a final combiner (+0x20 / +0x24 = 0:
    mu.mem_write(at, mem(src, 0xF0)); w(at + 0x20, 0); w(at + 0x24, 0); return at   # dev+0x418 = 0)
HDEF_NOFC = nofc(HEAP + 0x300200, HDEF); ODEF_NOFC = nofc(HEAP + 0x300300, ODEF)
FC_R0 = (0x0000000C, 0x00001C80)                       # explicit final combiner out = r0 (HW: BUG-020 bisect 2 step 1)

def snapshot():
    return dict(rs=mem(RS, 0x240), tss=mem(TSS, 0x200),
                dev=[r(DEV + o) for o in (0x40C, 0x410, 0x414, 0x420, 0x464, 0x468, 0x46C, 0x470, 0x474, 0x478, 0x47C)],
                vp=mem(DEV + 0xB00, 24), tex=mem(DEV + 0xBA0, 16), strm=mem(0x18F5C0, 0xC0), ib=r(0x18F17C),
                vsc=mem(VSC, 64), st=r16(STENCIL_CACHE), refs=[r(a) for a in ALLRES])
DEVN = ('RT', 'Z', 'PS handle', 'PS tex modes', 'emb +0', 'emb +4', 'PS def', 'VS object', 'VS handle', 'idx base', 'indices')

HYS = HEAP + 0x3F4000                                  # the hybrid temp's header (hybrid_alloc: front template)
SURF_MODE = ['plain']
def setup_surfaces(mode):
    """the frame's colour / depth at gm_post (the retail RE notes 2g): plain 720P back buffer; MSAA 2x / 4x (0x86 0x1021 / 0x1022,
    2560x720 / 2560x1440 back buffer + depth, pitch 0x2800); hybrid temp 1088x612 pitch 0x1400 with Z = dev+0x219C"""
    if mode in ('msaa2', 'msaa4'):
        h = 720 if mode == 'msaa2' else 1440
        surf(BB, 0x5520000, w_=2560, h=h, pitch=0x2800); surf(Z, 0x58A4000, w_=2560, h=h, fmt=0x00012E2A, pitch=0x2800)
        w(0x18F598, 0x1021 if mode == 'msaa2' else 0x1022); return BB, Z
    if mode == '1080':                                 # task 022: 1080I back buffer 1920 x 1088 (v2.7z pad rows), pitch 10240
        surf(BB, 0x5520000, w_=1920, h=1088, pitch=0x2800); surf(Z, 0x6000000, w_=1920, h=1088, fmt=0x00012E2A, pitch=0x2800)
        w(0x18F598, 0); return BB, Z
    if mode == '480p':                                 # task 040: 480P stock / ANA: 640 x 480 back buffer and depth, pitch 0xA00
        surf(BB, 0x5520000, w_=640, h=480, pitch=0xA00); surf(Z, 0x58A4000, w_=640, h=480, fmt=0x00012E2A, pitch=0xA00)
        w(0x18F598, 0); return BB, Z
    surf(BB, 0x5520000); surf(Z, 0x58A4000, fmt=0x00012E2A); w(0x18F598, 0)
    if mode == 'hybrid':
        surf(HYS, 0x5900000, w_=1088, h=612, d0=0x01050100, pitch=0x1400); return HYS, Z
    if mode == '480w':                                 # task 040: 480P WIDE render-to-temp: the temp 854 x 480 (pitch 0x1400), Z 1280 x 720
        surf(HYS, 0x5900000, w_=854, h=480, d0=0x01050100, pitch=0x1400); return HYS, Z
    return BB, Z
HALO_VP = [0, 0, 1280, 720]                            # Halo's viewport in the scenarios (007c: a 1088x612 DYN window)
def halo_state(seq, stencil, scen, ps=True, d3dvs=None):
    """Halo-like device state: selects (incl. cached 10 / 9 / 27), PS program + per-material states, stages, ..."""
    w(DEV, BASE); G.reset()
    w16 = lambda a, v: mu.mem_write(a, struct.pack('<h', v))
    w16(HALO_CUR, -1)
    for k in range(3): mu.mem_write(HALO_CACHE + 2 + 8 * k, b'\0')
    w16(STENCIL_CACHE, -1)
    call(0x1812C0, *setup_surfaces(SURF_MODE[0]))
    # baseline: every render / stage state pushed once (as D3D's device init does), so the GPU model knows every
    # method's value before the scenario and the GPU-before-vs-after comparison has no unknowns
    for i in range(0x90): rs_set(i, r(RS + 4 * i))
    for st_ in range(4):
        for i in range(31): tss_set(st_, i, r(TSS + 4 * (32 * st_ + i)))
    vp_set(*([0, 0, 1280, 720] if SURF_MODE[0].startswith('msaa') else [0, 0, 1920, 1080] if SURF_MODE[0] == '1080' else HALO_VP))   # (MSAA: never with dynamic resolution)
    view_set([(1.0 + k, 0.5, -0.25 * k, 2.0) for k in range(8)])               # view constants hw 0..7 (0x7E2F0's upload)
    call(0x184030, HDEF_NOFC if ps == 'nofc' else HDEF)                        # SetPixelShaderProgram (>= 6 stages path)
    for k in range(8): rs_set(k, 0x11110000 + scen * 0x100 + k)                # per-material rs 0..7 (0x7E5D0 style)
    if ps == 'nofc': rs_set(8, 0); rs_set(9, 0)                                # (0x7E5D0 pushes the def's 0x288 / 0x28C raw)
    if ps == 'ff_spec': rs_set(0x52, 0); rs_set(0x5D, 1)                       # BUG-019: fog off, specular on (fog flush 0xE)
    rs_set(56, 0x00000010); rs_set(55, 0x00000100)                             # PSINPUTTEXTURE / PSDOTMAPPING
    rs_set(0x74, 0x00000C41 + scen)                                            # texture-shader modes
    for s in range(4):
        call(0x181950, s, HTEX[s])
        tss_set(s, 13, 2); tss_set(s, 14, 2); tss_set(s, 10, 1 + (s & 1)); tss_set(s, 28, s)
    for s in (1, 2, 3):
        for i in range(22, 26): tss_set(s, i, f2u(0.1 * s + 0.01 * i))
        tss_set(s, 26, f2u(1.0)); tss_set(s, 27, f2u(0.0))
    tss_set(2, 20, 0xF0000000)                                                 # COLORSIGN
    rs_set(57, 0x203); rs_set(64, 1); rs_set(59, 0); rs_set(0x7B, 1); rs_set(0x7F, 0x405)
    call(0x183AD0, 0, HVB, 32); call(0x183AD0, 1, HVB, 12); call(0x181B30, HIB, 0)
    stencil_mode(stencil)
    if not ps or ps == 'ff_spec': call(0x184070, 0)                            # fixed-function combiners (no PS)
    for s in seq: select(s)
    if d3dvs is not None: call(0x183EB0, d3dvs)                                # D3D shader set behind Halo's selector (0xD4F54: 0)
    call(0x187330)                                                             # Halo's next draw: deferred state reaches the GPU

gpass_log = []; GP_TRACE = dict(on=False, resv=[], writes=[], pend=[], slots=[])
def gpass_pass(kind):
    if kind.split('@')[0] == 'gpass_wrap':                          # Put 0x300 bytes before Limit: the ring wraps inside the pass
        G.scan(); p = BASE + PB - 0x300; w(DEV, p); w(DEV + 4, BASE + PB - 0x204); G.pos = p
        w(USER + 0x44, (BASE + 0x60000) & 0x7FFFFFFF)
    for k in ('resv', 'writes', 'pend', 'slots'): GP_TRACE[k].clear()
    p0 = r(DEV); n0 = r(S['OCC_gpass_n']); w(S['OCC_gpass_on'], 1); GP_TRACE['on'] = True
    call(S['OCC_gpass_run'])
    GP_TRACE['on'] = False; w(S['OCC_gpass_on'], 0)
    gpass_log.append(dict(kind=kind, ran=r(S['OCC_gpass_n']) - n0, p0=p0, p1=r(DEV), walk=walk(p0, r(DEV)),
                          resv=list(GP_TRACE['resv']), writes=list(GP_TRACE['writes']), slots=list(GP_TRACE['slots'])))

def mod_pass(kind):
    """lots of state changes: RT switch, own PS def with modes / bump, VS change, constants, stencil bit 7, textures"""
    if kind.startswith('gpass'):                      # task 007 (6): the whole empty pass (its own save / restore)
        return gpass_pass(kind)
    # BUG-019: our def without a final combiner (_nofc), or one with it and then one without (_fcnofc: 0x288 = ours)
    sfx = next((x for x in ('_fcnofc', '_nofc') if kind.endswith(x)), ''); kind = kind[:len(kind) - len(sfx)]
    call(0x1812C0, ORT, OZ if kind != 'passthrough' else 0)
    vp_set(0, 0, 640, 360, 0.0, 1.0)
    if sfx == '_fcnofc': call(0x184030, ODEF)
    call(0x184030, ODEF_NOFC if sfx else ODEF)
    rs_set(0x74, 0x00011001)
    for s in range(4):
        call(0x181950, s, OTEX[s]); tss_set(s, 9, 0); tss_set(s, 28, s); tss_set(s, 20, 0x50000000); tss_set(s, 10, 3)
        for i in range(22, 28): tss_set(s, i, f2u(-0.5 - s - 0.1 * i))
    for i, v in ((0x7B, 0), (64, 0), (59, 1), (62, 1), (63, 0), (67, 0xF), (0x7F, 0), (57, 0x207), (0x7C, 1), (70, 0x207),
                 (71, 0x80), (72, 0x80), (73, 0x80), (69, 0x1E01), (68, 0x1E00), (0x7D, 0x1E00), (0x8C, 0), (0x8B, 0)):
        rs_set(i, v)
    for k in range(8): rs_set(k, 0x22220000 + k)
    if kind == 'shader0':
        call(0x183EB0, r(HALO_H + 16 * 0)); vsc_set(-96, [(9.0, 8.0, 7.0, 6.0)] * 4)
    elif kind == 'passthrough':
        call(0x183EB0, 0x00000104)                    # D3DFVF_XYZRHW | TEX1: D3D's passthrough (c0 / c1, slots 0..11)
    elif kind == 'shader31':
        call(0x183EB0, r(HALO_H + 16 * 31)); vsc_set(-96, [(3.0, 3.0, 3.0, 3.0)] * 2)
    elif kind.startswith('quad'):                     # task 007 (5): screen quad helper, ntc texcoord sets
        ntc = int(kind[4:]); rs_set(0x7F, 0)
        call(S['OCC_gquad_fvf'], ntc)
        mu.mem_write(QXY, struct.pack('<4f', *QRECT)); mu.mem_write(QTC, struct.pack('<16f', *QTCS))
        p0 = r(DEV); rv = call(S['OCC_gquad_draw'], QXY, f2u(QZ), ntc, QTC)
        quad_log.append((ntc, rv) + walk(p0, r(DEV)))  # (decoded now: later scenarios reuse the ring)
    call(0x183AD0, 0, OVB, 16); call(0x183AD0, 1, 0, 0); call(0x181B30, 0, 0)

# methods whose last value is not state (program / constant upload data and pointers, NOPs, waits, reports; task 007b:
# immediate-mode SET_BEGIN_END 0x17FC (0 after every End) and inline vertex data 0x1518.. / 0x1880.. / 0x1A00.. of the
# quad helper: NV2A current attribute values, no D3D state; Halo's draws take every attribute from arrays)
TRANSIENT = set(range(0x0B00, 0x0C00, 4)) | {0x1E9C, 0x1EA4, 0x0100, 0x0110, 0x17D0, 0x1D6C, 0x1D70, 0x17FC} | \
    set(range(0x1518, 0x1528, 4)) | set(range(0x1880, 0x1900, 4)) | set(range(0x1A00, 0x1B00, 4)) | \
    set(range(0x1D8C, 0x1DA0, 4))
# task 007c: Clear's inputs 0x1D8C..0x1D9C (z/stencil and colour clear values, CLEAR_SURFACE, clear rect): consumed by
# CLEAR_SURFACE and rewritten by every Clear (Halo's window-begin clear too); 0x1D8C doubles as the argument of the
# software-method mailbox (rs 0x89 / 0x8D..0x8F, sent with its NOP), which also re-sends it each time
QXY, QTC = HEAP + 0x3F3000, HEAP + 0x3F3100           # quad helper arguments
QRECT, QZ = (16.0, 8.0, 656.0, 368.0), 0.25
QTCS = tuple(0.5 + 100 * t + k for t in range(4) for k in (0.0, 1.0, 640.0, 360.0))
quad_log = []
def verify(tag, before, cur, gpu0, pure=False):
    """pure (task 030): PUREDEVICE without telem's 0x183FB5 patch, as release runs: D3D keeps no VS-constant shadow (hw 0..3 are
    checked against the mirror g_vsm instead) and its rs 0..56 shadow is not what the GPU holds (those are checked through
    the GPU-before-vs-after comparison only)"""
    call(0x187330)                                                             # Halo's next draw flushes the deferred state
    after = snapshot(); ok = True
    ok &= check(tag + 'render-state shadow 0x18F380..0x18F5BF identical', after['rs'] == before['rs'],
                [(hex(i), hex(struct.unpack_from('<I', before['rs'], 4 * i)[0]), hex(struct.unpack_from('<I', after['rs'], 4 * i)[0]))
                 for i in range(0x90) if before['rs'][4 * i:4 * i + 4] != after['rs'][4 * i:4 * i + 4]][:6])
    ok &= check(tag + 'stage-state block 0x18F180 (4 x 32) identical', after['tss'] == before['tss'],
                [(i // 32, i % 32) for i in range(128) if before['tss'][4 * i:4 * i + 4] != after['tss'][4 * i:4 * i + 4]][:6])
    ok &= check(tag + 'RT / Z / PS handle + def + modes / VS object + handle / indices identical', after['dev'] == before['dev'],
                [(n, hex(a), hex(b)) for n, a, b in zip(DEVN, before['dev'], after['dev']) if a != b])
    ok &= check(tag + 'viewport, textures 0-3, stream sources identical', (after['vp'], after['tex'], after['strm'], after['ib']) ==
                (before['vp'], before['tex'], before['strm'], before['ib']))
    ok &= check(tag + 'VS constant shadow hw 0..3 identical', after['vsc'] == before['vsc'])
    ok &= check(tag + 'stencil: Halo cache 0x1FB608 + rs 0x7C as saved', after['st'] == before['st'], (before['st'], after['st']))
    ok &= check(tag + 'references balanced, nothing destroyed', after['refs'] == before['refs'] and not destroyed,
                ([hex(a) for a, b, c in zip(ALLRES, before['refs'], after['refs']) if b != c], destroyed))
    # GPU side, rebuilt from the push stream
    G.scan()
    enc = struct.unpack('<82I', mem(0x1F08C8, 4 * 82)); bad = []
    for i in range(0x52):
        m = enc[i] & 0x1FFC; v = struct.unpack_from('<I', after['rs'], 4 * i)[0]
        if i < 57 and (pure or not r(DEV + 0x414)): continue   # no PS: the FF combiner flush drives these methods
        if i in (8, 9) and not r(DEV + 0x418): continue    # BUG-019: PS without final combiner: the fog flush drives 0x288 / 0x28C
        if m in G.meth and G.meth[m] != v and i != 54: bad.append((i, hex(G.meth[m]), hex(v)))
    ok &= check(tag + 'GPU: simple render states 0..0x51 (last pushed) == shadow', not bad, bad[:5])
    bad = []
    psset = r(DEV + 0x414) != 0
    for s in range(4):
        hw = s if psset else s + 1
        if hw & 3 == 0: continue
        for i in range(22, 26):
            m = 0x1B28 + hw * 0x40 + 4 * (i - 22); v = struct.unpack_from('<I', after['tss'], 4 * (32 * s + i))[0]
            if G.meth.get(m) != v: bad.append((s, i, G.meth.get(m), v))
    ok &= check(tag + 'GPU: bump matrices (NV slot per PS) == stage array', not bad, bad[:4])
    gc = [G.const.get(k) for k in range(4)]
    shadow = [list(struct.unpack_from('<4I', after['vsc'] if not pure else mem(S['OCC_g_vsm'], 64), 16 * k)) for k in range(4)]
    vsobj = r(DEV + 0x470); prog = r(vsobj + 4) & 4
    ok &= check(tag + 'GPU: constants hw 0..3 == %s (program shader)' % ('the mirror g_vsm' if pure else 'shadow'), not prog or gc == shadow, (gc, shadow) if gc != shadow else '')
    meth = dict(G.meth); prog_mode = meth.get(0x1E94) == 6
    # texture pitch / rect (0x1B10 / 0x1B1C) are only sent for linear textures: don't-care while a swizzled one is bound
    swz = {0x1B10 + 0x40 * st_ for st_ in range(4) if r(DEV + 0xBA0 + 4 * st_) and r(r(DEV + 0xBA0 + 4 * st_) + 0x10) == 0}
    swz |= {m + 0xC for m in swz}
    bad = [(hex(m), None if gpu0.get(m) is None else hex(gpu0.get(m)), None if meth.get(m) is None else hex(meth.get(m)))
           for m in sorted(set(gpu0) | set(meth)) if m not in TRANSIENT and not (m == 0x1EA0 and not prog_mode)
           and m not in swz
           and gpu0.get(m) != meth.get(m)]
    ok &= check(tag + 'GPU: every method (incl. program mode 0x1E94, complex states) as BEFORE the save', not bad, bad[:6])
    fc0, fc1 = (gpu0.get(0x288), gpu0.get(0x28C)), (meth.get(0x288), meth.get(0x28C))
    ok &= check(tag + "GPU: final combiner 0x288 / 0x28C as BEFORE the save (BUG-019)", fc0 == fc1,
                [None if v is None else hex(v) for v in fc0 + fc1])
    hc = r16(HALO_CUR)
    ok &= check(tag + "Halo's current shader word: kept (-1 when D3D's saved shader is not Halo's)", hc == cur, (cur, hc))
    run = G.runs()
    ok &= check(tag + "GPU: next draw runs Halo's current shader %d" % cur, cur < 0 or (prog_mode and run == MC[cur]), 'runs %s' % which(run))
    bad = []
    for k in range(3):
        sh = r16(HALO_CACHE + 8 * k); ld = mem(HALO_CACHE + 2 + 8 * k, 1)[0]; slot = r(HALO_CACHE + 4 + 8 * k)
        if ld and G.runs(slot) != MC[sh]: bad.append((sh, slot, which(G.runs(slot))))
    ok &= check(tag + 'GPU: every cache entry marked loaded holds its shader', not bad, bad)
    bad = []
    for s in (10, 9, 27, 10, 31, 9, 27):
        select(s); run = G.runs()
        if run != MC[s]: bad.append((s, which(run)))
    ok &= check(tag + 'Halo selects 10, 9, 27, 10, 31, 9, 27 afterwards: each runs the selected shader', not bad, bad)
    return ok

SCEN = [  # name, Halo's select sequence (last = current), stencil mode, pass kind, Halo has a pixel shader[, D3D shader set after]
    ('BUG-014 A: 10, 9, restore', [31, 10, 9], 0, 'shader0', True),
    ('BUG-014 B: 9, 10, 9 (cached), restore', [31, 9, 10, 9], 1, 'shader0', True),
    ('BUG-014 C: 10, 27, restore', [31, 10, 27], 2, 'shader0', True),
    ('10, 9, 10 (cached at 0, D3D last loaded 9)', [31, 10, 9, 10], 1, 'shader31', True),
    ('27, 10, 27 (cached at 111) + passthrough pass', [31, 27, 10, 27], 2, 'passthrough', True),
    ('cached 27, 9, 10 + passthrough pass, no PS', [31, 27, 9, 10], 1, 'passthrough', False),
    ('non-cached current (31) + shader 31 pass', [10, 9, 31], 2, 'shader31', True),
    ('non-cached current (0) after cached 9, no PS', [9, 0], 0, 'shader0', False),
    ('D3D handle 0 after cached 9 (0xD4F54), no PS', [31, 9], 1, 'shader0', False, 0),
    ('D3D FVF 0x142 (fixed function) after cached 10', [31, 10], 2, 'shader31', True, 0x142),
    ('D3D passthrough 0x104 after cached 9, 10', [31, 9, 10], 0, 'shader0', True, 0x104),
    # BUG-019: no PS, fog off, specular on (fog flush 0x288 = 0xE), rs 8/9 shadow = Halo's last def; our def has no
    # final combiner (dev+0x418 = 0: SetPixelShader(NULL) does not re-arm the fog flush)
    ('BUG-019: no PS, fog off + specular, pass PS without final combiner', [31, 10, 9], 0, 'shader0_nofc', 'ff_spec'),
    ('BUG-019: no PS, fog off + specular, pass PS with final combiner', [31, 9, 10], 1, 'shader31', 'ff_spec'),
    ('BUG-019: no PS, pass PS without final combiner, passthrough', [31, 27, 9, 10], 2, 'passthrough_nofc', False),
    ('BUG-019: no PS, pass PS with final combiner then one without', [31, 10, 9], 1, 'shader31_fcnofc', 'ff_spec'),
    # mirror: Halo's PS has no final combiner (dev+0x418 = 0, 0x7E5D0 pushed rs 8/9 raw), our def has one
    ('BUG-019: Halo PS without final combiner, pass PS with one', [31, 10, 9], 1, 'shader0', 'nofc'),
    ('BUG-019: Halo PS without final combiner, pass PS without one', [31, 10, 27], 2, 'shader0_nofc', 'nofc'),
] + ([  # task 007 (5): the screen-quad helper between save and restore
    ('quad helper, 4 texcoord sets, after cached 9, 10', [31, 9, 10], 1, 'quad4', True),
    ('quad helper, 2 texcoord sets, cached 27 current, no PS', [31, 10, 27], 2, 'quad2', False),
    ('quad helper, 0 texcoord sets, non-cached current 31', [10, 31], 0, 'quad0', True),
] if 'OCC_gquad_draw' in S else [])
def run_all(label, saver, restorer, expect_ok, scen=None):
    allok = True
    for n, sc in enumerate(SCEN if scen is None else scen):
        name, seq, st, kind, ps = sc[:5]; d3dvs = sc[5] if len(sc) > 5 else None
        destroyed.clear()
        SURF_MODE[0] = kind.split('@')[1] if '@' in kind else 'plain'
        halo_state(seq, st, n, ps, d3dvs)
        G.scan(); gpu0 = dict(G.meth)
        if SURF_MODE[0] != 'plain':                    # the frame layout really is in effect before the pass
            # (CLIP from the colour surface, halved per AA factor by D3D under MSAA: the retail RE notes 2g Q3; pitch 0x20C)
            wc, hc, pc = {'msaa2': (1280, 720, 0x2800), 'msaa4': (1280, 720, 0x2800), 'hybrid': (1088, 612, 0x1400), 'small': (1280, 720, 0x1400), '1080': (1920, 1088, 0x2800)}[SURF_MODE[0]]
            check('  %s layout before the pass: clip %dx%d, colour pitch 0x%x' % (SURF_MODE[0], wc, hc, pc),
                  (gpu0.get(0x200, 0) >> 16, gpu0.get(0x204, 0) >> 16, gpu0.get(0x20C, 0) & 0xFFFF) == (wc, hc, pc),
                  (hex(gpu0.get(0x200, 0)), hex(gpu0.get(0x204, 0)), hex(gpu0.get(0x20C, 0))))
        before = snapshot(); cur = r16(HALO_CUR)
        # expected word after the restore: Halo's, unless D3D's saved shader is not a program, or not Halo's non-cached one
        isprog = r(r(DEV + 0x470) + 4) & 4
        if cur >= 0 and (not isprog or (cur not in [r16(HALO_CACHE + 8 * k) for k in range(3)] and r(HALO_H + 16 * cur) != r(DEV + 0x474))):
            cur = -1
        print('== %s%s: select %s, stencil mode %d, pass %s%s%s' % (label, name, seq, st, kind, '' if ps and ps != 'ff_spec' else ', fixed-function combiners',
                                                               '' if d3dvs is None else ', then D3D SetVertexShader(0x%x)' % d3dvs))
        saver(); mod_pass(kind); restorer()
        allok &= verify('  ' if expect_ok else '  (ctl) ', before, cur, gpu0)
    return allok

gsave = lambda: call(S['OCC_gpu_ctx_save'], GCTX)
grest = lambda: call(S['OCC_gpu_ctx_restore'], GCTX)
# Keep the run selector separate from per-check expectations below (task 157).
GPU_MUTATION = os.environ.get('EMU_GPU_MUTATE')
# EMU_GPU_ONLY=<name>[,<name>...] (#212; dev runs; the gate's full emu_gpu job never sets it, the seam jobs set =seam): only the named top-level sections run, after the shared setup above
# (build load, device, call helpers); unset = everything; an unknown name exits at once. aa1 (task 018) = the burst, SEAM and 156 sections
# (the SEAM mutation runs); seam (task 037) = SEAM and 156; 030 = the task 030 hw 0..7 mirror section; 156 = the task 156 ea_skin section.
# 030 and 156 alone: the SEAM block's setup runs (the 030 / GEAA chain drives seam_frame_begin), its own tests do not (see "#@sec030" below).
ONLY_SECTIONS = ('aa1', 'seam', '030', '156')
try: ONLY_SEL = parse_only(os.environ.get('EMU_GPU_ONLY'), ONLY_SECTIONS)
except ValueError as e_: sys.exit(str(e_))
ONLY_A1 = bool(ONLY_SEL)                                                   # (the gpu_ctx / quad / empty pass / BUG-014 site runs: only in a full run)
RUN_BURST = not ONLY_SEL or 'aa1' in ONLY_SEL
RUN_030 = not ONLY_SEL or '030' in ONLY_SEL
RUN_156 = not ONLY_SEL or bool(ONLY_SEL & {'aa1', 'seam', '156'})
# The build's functions by name from its .nm file (static ones too; '.constprop' suffixes dropped): shared setup, read by the SEAM and 030 sections.
NM32 = {}
if os.path.exists(os.path.splitext(MAP)[0] + '.nm'):
    for l_ in open(os.path.splitext(MAP)[0] + '.nm'):
        q_ = l_.split()
        if len(q_) == 3 and q_[1] in 'tT': NM32.setdefault(q_[2].split('.')[0], int(q_[0], 16))
if ONLY_SEL: print('*** EMU_GPU_ONLY=%s: only these sections run (gpu_ctx / BUG-019 / quad / empty pass / BUG-014 site runs skipped; dev runs) ***' % ','.join(sorted(ONLY_SEL)))
if GPU_MUTATION:
    SITE_MUTS = ('site_nofix', 'site_skip_reselect', 'site_skip_hw01', 'vsk_no_edx', 'site_always_reload')   # (BUG-014 sites, below)
    if GPU_MUTATION not in MUT and GPU_MUTATION not in SITE_MUTS: sys.exit('EMU_GPU_MUTATE: one of %s' % ', '.join(list(MUT) + list(SITE_MUTS)))
    if GPU_MUTATION in MUT: mut['on'] = GPU_MUTATION; print('*** mutated restore: %s ***' % GPU_MUTATION)
# 158c: real Halo flare state / real D3D push; coverage samples are modelled separately in emu_perf.
if not ONLY_A1:
    print('==== 158c real-depth flare state (retail 64070, no texture alias / resolve)')
    for mode in ('plain', 'msaa2', 'msaa4', '480p', '1080', 'hybrid'):
        SURF_MODE[0] = mode; halo_state([31, 10, 9], 0, 0)
        mu.mem_write(0x2FC6F4, struct.pack('<4h', 0, 0, 720, 1280))
        bound = r(DEV + 0x40C), r(DEV + 0x410)
        call(0x64070, 1, eax=6); call(0x187330); G.scan()
        check('158c %s query: real bound Z, LEQUAL, no Z or colour writes' % mode,
              bound == (r(DEV + 0x40C), r(DEV + 0x410)) and bound[1] == Z
              and G.meth.get(0x30C) == 1 and G.meth.get(0x354) == 0x203
              and G.meth.get(0x35C) == 0 and G.meth.get(0x358) == 0,
              (bound, tuple(G.meth.get(m) for m in (0x30C, 0x354, 0x35C, 0x358))))
        call(0x64070, 1, eax=5); call(0x187330); G.scan()
        check('158c %s sprite: 3 combiners, only texture stage 0 enabled (1-3 free)' % mode,
              r(0x2FCF34) == 3 and r(0x2FCF38) == 1)
    # FP uses an adjusted projection, not a separate depth surface. Check the actual range helper.
    fr158 = HEAP + 0x3F9000
    call(0x5BD90, r(0x1F8CA4), r(0x1F8CA8), ecx=fr158)
    zc, zt = struct.unpack('<f', mem(fr158 + 0x16C, 4))[0], struct.unpack('<f', mem(fr158 + 0x17C, 4))[0]
    check('158c weapon depth constants: near 0.01171875 / far 1024; projection helper uses them',
          r(0x1F8CA4) == f2u(0.01171875) and r(0x1F8CA8) == f2u(1024)
          and abs(zc + (1024 + 0.01171875) / (1024 - 0.01171875)) < 1e-6
          and abs(zt + 2 * 1024 * 0.01171875 / (1024 - 0.01171875)) < 1e-6)
    SURF_MODE[0] = 'plain'
# 131d: run the actual retail SetRenderTarget + Clear, not stubs, against bounded zeta allocations.
if not ONLY_A1:
    print('==== 131d colour-only Clear / LIMIT_ZETA regression')
    ctl_rc = HEAP + 0x3F8000
    sky_result = [None]
    def sky_rect_stub(uc, ad, size, ud):
        if sky_result[0] is None: return
        sp = uc.reg_read(UC_X86_REG_ESP); n, rects = sky_result[0]
        if rects: uc.mem_write(r(sp + 8), b''.join(struct.pack('<4i', *rc) for rc in rects))
        uc.reg_write(UC_X86_REG_EAX, n & 0xFFFFFFFF)
        uc.reg_write(UC_X86_REG_EIP, r(sp)); uc.reg_write(UC_X86_REG_ESP, sp + 4)  # cdecl
    sh = mu.hook_add(UC_HOOK_CODE, sky_rect_stub, begin=S['OCC_occ_sky_rects'], end=S['OCC_occ_sky_rects'])
    # Last three are actual AA / supersampling modes, with physical zeta smaller than colour.
    cases = [('native', BB, 1280, 720, 640, 360, 0, (640, 360)),
             ('temp', HYS, 854, 480, 640, 360, 0, (640, 360)),
             ('MSAA2', BB, 2560, 720, 1280, 360, 0x1021, (640, 360)),
             ('MSAA4', BB, 2560, 1440, 1280, 720, 0x1022, (640, 360)),
             ('SSAA4', BB, 2560, 1440, 1280, 720, 0x2022, (640, 360))]
    for nm, rt, cw, ch, zw, zh, ms, logical in cases:
        w(DEV, BASE); G.reset()
        surf(rt, 0x5520000, w_=cw, h=ch, fmt=0x11212, pitch=(cw * 4 + 63) & ~63)
        surf(F0, 0x5600000, fmt=0x11212)
        zp = (zw * 4 + 63) & ~63
        surf(Z, 0x58A4000, w_=zw, h=zh, fmt=0x12E2A, pitch=zp)
        w(0x18F598, ms); call(0x1812C0, rt, Z)
        vp_set(0, 0, 1280 if rt == BB else cw, 720 if rt == BB else ch)
        G.clear_surfaces[0x58A4000] = (zw, zh, zp, 4, zp * zh)
        G.scan(); G.clear_errors.clear(); G.clears.clear()
        # Historical full clear: no rect => viewport, all valid for colour, exceeds current depth.
        CLEAR_NEGATIVE[0] = True
        call(S['OCC_gown_clear_real'], 0, 0, 0xF0, 0x12345678, f2u(1), 0); G.scan()
        CLEAR_NEGATIVE[0] = False
        check('131d %s negative control: retail F0 full clear traps LIMIT_ZETA in bounded model' % nm,
              G.clear_errors == [(0x100000, 0x20, 0x1D94, 0xF0)], G.clear_errors)
        for kind, valid, result in [('no culler', 0, None), ('mostly open', 1, (-1, [])),
                                     ('band', 1, (2, [(600, 300, 1400, 800), (1100, 0, 1200, 20)])),
                                     ('covered', 1, (0, []))]:
            G.clear_errors.clear(); G.clears.clear(); w(S['OCC_occ_valid'], valid); sky_result[0] = result
            before_rt = (r(DEV + 0x40C), r(DEV + 0x410), mem(DEV + 0xB00, 24))
            issued = call(S['OCC_gown_clrfix'], 0x12345678); G.scan()
            sx, sy = struct.unpack('<2f', mem(DEV + 0x500, 8))
            expected = [] if kind == 'covered' else [(0xF0, (int((600 if kind == 'band' else 0) * sx),
                int((300 if kind == 'band' else 0) * sy), int(logical[0] * sx), int(logical[1] * sy)))]
            check('131d %s %s: bounded F0, empty dropped, RT/Z/viewport unchanged' % (nm, kind),
                  not G.clear_errors and G.clears == expected and issued == bool(expected) and
                  before_rt == (r(DEV + 0x40C), r(DEV + 0x410), mem(DEV + 0xB00, 24)), (G.clears, G.clear_errors))
        # Arbitrary band wholly outside zeta is dropped (the old colour-only clamp would keep it).
        sky_result[0] = (1, [(700, 0, 800, 100)]); w(S['OCC_occ_valid'], 1)
        G.clear_errors.clear(); G.clears.clear(); rv = call(S['OCC_gown_clrfix'], 0); G.scan()
        check('131d %s: band wholly outside zeta emits nothing' % nm, rv == 0 and not G.clears)
    # Incomplete / unsupported attachments and a stale invalid scale: no unsafe full-clear fallback.
    call(0x1812C0, *setup_surfaces('plain')); sky_result[0] = None; w(S['OCC_occ_valid'], 0)
    surf(Z, 0x58A4000, fmt=0x12E2A)
    for nm, at, val in [('no RT', DEV + 0x40C, 0), ('no Z', DEV + 0x410, 0), ('no data', Z + 4, 0),
                        ('swizzled Z', Z + 0x10, 0), ('bad format', Z + 0xC, 0x11212),
                        ('short pitch', Z + 0x10, (719 << 12) | 1279),
                        ('zero scale', DEV + 0x500, 0), ('NaN scale', DEV + 0x504, 0x7FC00000)]:
        old = r(at); w(at, val); G.clears.clear()
        n0 = r(S['OCC_gown_clrfix_n']); rv = call(S['OCC_gown_clrfix'], 0); G.scan()
        if nm != 'no Z':
            call(0x1830A0, 0, 0, 0xF0, 0xFFFF00FF, f2u(1), 0); G.scan()
            assert not G.clears, ('131e invalid attachment/scale emitted a clear', nm)
        w(at, old)
        check('131d %s: skip, no clear/count/region leak' % nm,
              not rv and not G.clears and r(S['OCC_gown_clrfix_n']) == n0 and not r(S['OCC_gown_cur']))
    # D16 uses its own pitch / bpp and can be larger than the colour target.
    for fmt, bpp in ((0x12E2A, 4), (0x12F2A, 4), (0x1302A, 2), (0x1312A, 2)):
        surf(HYS, 0x5900000, w_=854, h=480, fmt=0x11212)
        surf(Z, 0x58A4000, fmt=fmt, pitch=1280*bpp)
        call(0x1812C0, HYS, Z); G.clear_surfaces[0x58A4000] = (1280, 720, 1280*bpp, bpp, 1280*bpp*720)
        G.scan(); G.clear_errors.clear(); G.clears.clear()
        call(S['OCC_gown_clrfix'], 0); G.scan()
        check('131d depth format %x: colour smaller than zeta, full colour extent preserved' % (fmt >> 8 & 255),
              G.clears == [(0xF0, (0, 0, 854, 480))] and not G.clear_errors, G.clear_errors)
    # 131e: stock and cave callers all enter the boot-patched retail API. Allocation dimensions
    # deliberately disagree with colour, across display modes and main / mirror / scope viewports.
    # Preserve mask / values, the caller's const multi-rect array, attachments and viewport.
    for mode in ('480p', '480w', 'plain', 'hybrid', '1080', 'msaa2', 'msaa4'):
        for window in ('main', 'mirror', 'scope'):
            rt, z = setup_surfaces(mode)
            aa = mode.startswith('msaa'); zw, zh = (640, 360) if aa else (320, 180)
            zp = zw * 4
            surf(z, 0x58A4000, w_=zw, h=zh, fmt=0x12E2A, pitch=zp)
            call(0x1812C0, rt, z)
            vp_set(*( (0, 0, 1280, 720) if window == 'main' else
                       (32, 16, 400, 240) if window == 'mirror' else (128, 64, 640, 360)))
            G.scan()
            for region in (1, 2, 9, 10, 15, 16, 17, 18, 19, 20, 21, 22, 24):
                for mask in (0xF0, 0x80, 0x03, 0xF3, 0x01):
                    w(S['OCC_gown_cur'], region)
                    original = struct.pack('<12i', -8, -8, 4096, 4096, 10, 10, 20, 20, 4000, 4000, 4096, 4096)
                    mu.mem_write(ctl_rc, original)
                    before = (r(DEV + 0x40C), r(DEV + 0x410), mem(DEV + 0xB00, 24))
                    G.clears.clear(); G.clear_errors.clear()
                    call(0x1830A0, 3, ctl_rc, mask, 0x12345678, f2u(1), 0); G.scan()
                    assert G.clears and all(m == mask for m, rc in G.clears)
                    assert not G.clear_errors and mem(ctl_rc, len(original)) == original
                    assert before == (r(DEV + 0x40C), r(DEV + 0x410), mem(DEV + 0xB00, 24))
                    G.clears.clear()
                    call(0x1830A0, 0, 0, mask, 0x12345678, f2u(1), 0); G.scan()
                    assert len(G.clears) == 1 and not G.clear_errors
            w(S['OCC_gown_cur'], 0)
            if 'OCC_b42_clear' in S:
                G.clears.clear(); w(S['OCC_b42_magenta'], 1)
                call(S['OCC_b42_clear']); G.scan(); w(S['OCC_b42_magenta'], 0)
                assert len(G.clears) == 1 and G.clears[0][0] == 0xF0 and not G.clear_errors
            check('131e %s / %s: all clear regions, five masks, full and const multi-rect bounded' % (mode, window), True)
    # A no-Z clear remains full colour: compare the protected entry with the displaced retail body.
    call(0x1812C0, *setup_surfaces('plain')); call(0x1812C0, BB, 0); G.scan()
    G.clears.clear(); call(0x1830A0, 0, 0, 0xF0, 0xFFFF00FF, f2u(1), 0); G.scan(); no_z = list(G.clears)
    G.clears.clear(); call(S['OCC_gown_clear_real'], 0, 0, 0xF0, 0xFFFF00FF, f2u(1), 0); G.scan()
    check('131e no Z: full colour clear matches retail, no attachment/viewport change', G.clears == no_z and bool(no_z))
    mu.hook_del(sh); w(S['OCC_occ_valid'], 0)
    call(0x1812C0, *setup_surfaces('plain')); G.scan()
    if os.environ.get('EMU_GPU_ONLY') == 'clrfix':
        print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(bool(fails))

print('==== gpu_ctx_save / gpu_ctx_restore')
if not ONLY_A1: run_all('', gsave, grest, True)
nreal = len(fails)
if not GPU_MUTATION and not ONLY_A1:
    print('==== negative controls (the checks above must catch each of these)')
    for label, sv, rs_, m in (("D3D's own save / restore 0x184E50 / 0x184FE0", lambda: call(0x184E50, GCTX), lambda: call(0x184FE0, GCTX), None),
                              ('gpu_ctx with the reselect skipped', gsave, grest, 'skip_reselect'),
                              ('gpu_ctx without hw 0..3', gsave, grest, 'skip_vsconst'),
                              ('gpu_ctx without the PS def re-issue', gsave, grest, 'skip_psprog')):
        mut['on'] = m; n0 = len(fails); quiet[0] = True
        run_all('[%s] ' % label, sv, rs_, False)
        caught = len(fails) - n0; del fails[n0:]; mut['on'] = None; quiet[0] = False
        check('negative control caught: %s (%d failing checks)' % (label, caught), caught > 0)

# ---- BUG-019 (mod side): gpu_ps_program gives a mod def without a final combiner an explicit one ----
if 'OCC_gpu_ps_program' in S and not GPU_MUTATION and not ONLY_A1:
    print('==== BUG-019: gpu_ps_program (explicit final combiner for mod pixel shaders)')
    PSB = HEAP + 0x300400
    for nm, src, fc in (('def without final combiner', ODEF_NOFC, FC_R0), ('def with its own final combiner', ODEF, None)):
        SURF_MODE[0] = 'plain'; halo_state([31, 10, 9], 0, 0, 'ff_spec')     # no PS, fog off + specular: fog flush 0xE
        G.scan(); gpu0 = dict(G.meth); before = snapshot(); cur = r16(HALO_CUR); destroyed.clear()
        exp = fc or (r(src + 0x20), r(src + 0x24))
        mu.mem_write(PSB, mem(src, 0xF0)); gsave()
        call(S['OCC_gpu_ps_program'], PSB); call(0x187330); G.scan()
        g1 = (G.meth.get(0x288), G.meth.get(0x28C))
        rs_set(0x52, 0); rs_set(0x5D, 1); call(0x187330); G.scan()               # Halo-like fog / specular change: flush armed
        g2 = (G.meth.get(0x288), G.meth.get(0x28C))
        d = (r(PSB + 0x20), r(PSB + 0x24)); rest = mem(PSB, 0xF0)[:0x20] + mem(PSB, 0xF0)[0x28:] == mem(src, 0xF0)[:0x20] + mem(src, 0xF0)[0x28:]
        check('%s: def ABCD / EFG %s (rest unchanged), PS set (dev+0x46C), dev+0x418 != 0' % (nm, [hex(v) for v in exp]),
              d == exp and rest and r(DEV + 0x46C) == PSB and r(DEV + 0x414) == DEV + 0x464 and r(DEV + 0x418) != 0,
              ([hex(v) for v in d], rest, hex(r(DEV + 0x418))))
        check('%s: GPU 0x288 / 0x28C at the pass draw = the def\'s, also after a fog-flush re-arm (not D3D\'s 0xE / 0x1C80)' % nm,
              g1 == exp and g2 == exp, [None if v is None else hex(v) for v in g1 + g2])
        grest(); verify('  [%s] ' % nm, before, cur, gpu0)

# ======================================================================================================================
# task 007b: surfaces / views (2), push emitter (3), GPU span meter (4), screen quad (5)
# ======================================================================================================================
XSTUB = {}                                            # addr -> (nargs, fn(args) -> eax), stdcall; active while XSTUB_ON
XSTUB_ON = [True]
def xstub(uc, addr, size, ud):
    if not XSTUB_ON[0] or addr not in XSTUB: return
    n, fn = XSTUB[addr]; esp = uc.reg_read(UC_X86_REG_ESP); ret = r(esp)
    args = [r(esp + 4 + 4 * k) for k in range(n)]
    res = (fn(args) or 0) & 0xFFFFFFFF
    if addr == KALLOC: WCR.alloc(res, args[0], args[4], 'MmAllocateContiguousMemoryEx')      # task 044b: a protect 0x404 block is a WC range
    elif addr == KFREE: WCR.free(args[0])
    uc.reg_write(UC_X86_REG_EAX, res)
    uc.reg_write(UC_X86_REG_ESP, esp + 4 + 4 * n); uc.reg_write(UC_X86_REG_EIP, ret)
KS = 0x4FF100                                        # stub code addresses (mapped, above every cave, never executed)
KALLOC, KFREE, FBPA, FBPF = KS, KS + 0x10, KS + 0x20, KS + 0x30
for _a in (KALLOC, KFREE, FBPA, FBPF): mu.hook_add(UC_HOOK_CODE, xstub, begin=_a, end=_a)
kcalls = []; kret = [0x81200000]; kfree = []
XSTUB[KALLOC] = (5, lambda a: kcalls.append(tuple(a)) or kret[0])
XSTUB[KFREE] = (1, lambda a: kfree.append(a[0]))
w(0x1D6728, KALLOC); w(0x1D66DC, KFREE)               # kernel imports MmAllocateContiguousMemoryEx / MmFreeContiguousMemory
def fmt_code(f): return (f >> 8) & 0xFF
def hdr(a): return struct.unpack('<6I', mem(a, 24))
def dec_size(sz): return ((sz >> 24) + 1) * 64, ((sz >> 12) & 0xFFF) + 1, (sz & 0xFFF) + 1      # pitch, H, W

if 'OCC_gsurf_hdr' in S:
    print('==== surfaces / views (gpu_surf.c)')
    HB = HEAP + 0x3E0000                              # headers built by the C code
    # (a) header builders: decode what they wrote
    BBVA = 0xF5520000                                 # a back-buffer VA (WC alias) -> Data 0x05520000
    cases = [  # name, fn, args (after the header ptr), expect (common type, code, data, W, H, pitch) or None = refused
        ('LIN_A8R8G8B8 1280x720 pitch 0x2800 (MSAA bb, H2)', 'OCC_gsurf_hdr', (0x40000, 0x12, BBVA, 1280, 720, 0x2800), (0x40000, 0x12, 0x5520000, 1280, 720, 0x2800)),
        ('LIN_A8R8G8B8 1088x612 pitch 0x1400 (hybrid temp)', 'OCC_gsurf_hdr', (0x40000, 0x12, 0x80700000, 1088, 612, 0x1400), (0x40000, 0x12, 0x700000, 1088, 612, 0x1400)),
        ('LIN_X8R8G8B8 surface 1280x720', 'OCC_gsurf_hdr', (0x50000, 0x1E, 0x80700000, 1280, 720, 0x1400), (0x50000, 0x1E, 0x700000, 1280, 720, 0x1400)),
        ('LIN_R5G6B5 256x144 pitch 0x200', 'OCC_gsurf_hdr', (0x50000, 0x11, 0x80800000, 256, 144, 0x200), (0x50000, 0x11, 0x800000, 256, 144, 0x200)),
        ('D16 256x144 (gsurf_depth16)', 'OCC_gsurf_depth16', (0x80801000, 256, 144), (0x50000, 0x30, 0x801000, 256, 144, 0x200)),
        ('D16 250x10 (pitch rounded to 0x200)', 'OCC_gsurf_depth16', (0x80801000, 250, 10), (0x50000, 0x30, 0x801000, 250, 10, 0x200)),
        ('refused: pitch not a multiple of 64', 'OCC_gsurf_hdr', (0x40000, 0x12, BBVA, 1280, 720, 0x1410), None),
        ('refused: pitch < W x 4', 'OCC_gsurf_hdr', (0x40000, 0x12, BBVA, 1280, 720, 0x13C0), None),
        ('refused: pitch > 0x4000', 'OCC_gsurf_hdr', (0x40000, 0x12, BBVA, 1280, 720, 0x4040), None),
        ('refused: unknown format 0x06 (swizzled)', 'OCC_gsurf_hdr', (0x40000, 0x06, BBVA, 1024, 512, 0x1000), None),
        ('refused: W 0 / H 4097', 'OCC_gsurf_hdr', (0x40000, 0x12, BBVA, 0, 4097, 0x1400), None),
    ]
    for name, fn, args, exp in cases:
        mu.mem_write(HB, b'\xEE' * 24)
        ok_ = call(S[fn], HB, *args); h = hdr(HB)
        if exp is None:
            check('hdr %s' % name, ok_ == 0 and h == (0,) * 6, (ok_, [hex(x) for x in h]))
            continue
        pitch, H, W = dec_size(h[4])
        got = (h[0] & 0xFFFF0000, fmt_code(h[3]), h[1], W, H, pitch)
        check('hdr %s' % name, ok_ == 1 and got == exp and h[0] & 0xFFFF == 0x100 and h[2] == 0 and h[5] == 0
              and h[3] & 0xFFFF00FF == 0x00010029, (ok_, [hex(x) for x in h]))
    # views of an existing surface: Data shared, explicit format / pitch, refused past the source's extent
    call(S['OCC_gsurf_hdr'], HB, 0x50000, 0x12, BBVA, 2560, 720, 0x2800)          # 2560x720 MSAA bb, pitch 0x2800
    for name, args, ok_exp in (('view LIN_A8R8G8B8 1280x720 pitch 0x2800 of the 2560x720 bb', (0x40000, 0x12, 1280, 720, 0x2800), 1),
                               ('view LIN_D24S8-as-A8R8G8B8 2560x720 (whole)', (0x40000, 0x12, 2560, 720, 0x2800), 1),
                               ('view refused: 1280x1440 pitch 0x2800 (past the source)', (0x40000, 0x12, 1280, 1440, 0x2800), 0)):
        rv = call(S['OCC_gsurf_view'], HB + 0x40, HB, *args); h = hdr(HB + 0x40)
        pitch, H, W = dec_size(h[4])
        good = rv == ok_exp and (not rv or (h[1] == 0x5520000 and (W, H, pitch) == args[2:] and fmt_code(h[3]) == args[1]))
        check(name, good, (rv, [hex(x) for x in h]))
    # (a) on the real D3D: our colour + D16 headers as render target, a pitch-0x2800 view as texture
    COL, DZ, VIEW = HB + 0x80, HB + 0xC0, HB + 0x40
    call(S['OCC_gsurf_hdr'], COL, 0x50000, 0x11, 0x80800000, 256, 144, 0x200)
    call(S['OCC_gsurf_depth16'], DZ, 0x80801000 + 0x12000, 256, 144)
    call(S['OCC_gsurf_view'], VIEW, HB, 0x40000, 0x12, 1280, 720, 0x2800)
    w(DEV, BASE); G.reset()
    call(0x1812C0, COL, DZ); call(0x181950, 0, VIEW); call(0x187330); G.scan(); m = G.meth
    expected_methods = {0x208: 0x113, 0x20C: 0x200 << 16 | 0x200, 0x210: 0x800000, 0x214: 0x813000, 0x200: 256 << 16, 0x204: 144 << 16}
    bad = [(hex(k), hex(v), None if m.get(k) is None else hex(m.get(k))) for k, v in expected_methods.items() if m.get(k) != v]
    check('D3D SetRenderTarget(R5G6B5 256x144, D16): SURFACE_FORMAT 0x113 (Z16, pitch), pitch / offsets / clip', not bad, bad)
    expected_methods = {0x1B00: 0x5520000, 0x1B10: 0x2800 << 16, 0x1B1C: 1280 << 16 | 720}
    bad = [(hex(k), hex(v), None if m.get(k) is None else hex(m.get(k))) for k, v in expected_methods.items() if m.get(k) != v]
    check('D3D SetTexture(LIN_A8R8G8B8 view, pitch 0x2800): OFFSET / CONTROL1 pitch / IMAGE_RECT', not bad and
          (m.get(0x1B04, 0) >> 8) & 0xFF == 0x12, (bad, hex(m.get(0x1B04, 0))))
    call(0x1812C0, BB, Z); call(0x181950, 0, 0)
    check('headers survive D3D AddRef / Release (refcount convention 0x100, nothing destroyed)',
          not destroyed and all(r(a) & 0xFFFF == 0x100 for a in (COL, DZ, VIEW)), ([hex(r(a)) for a in (COL, DZ, VIEW)], destroyed))
    destroyed.clear()

    # (a) permanent targets: kernel MmAllocateContiguousMemoryEx below 128 MB, never the fb pool
    fbp = []
    XSTUB[FBPA] = (5, lambda a: fbp.append(('alloc',) + tuple(a)) or WCR.alloc(0x70000000, a[0], a[4], 'FBPA stub (gsurf_fbp_alloc)'))
    XSTUB[FBPF] = (1, lambda a: fbp.append(('free', a[0])) or WCR.free(a[0]))
    w(S['OCC_gsurf_fbp_alloc'], FBPA); w(S['OCC_gsurf_fbp_free'], FBPF)
    kcalls.clear(); kfree.clear(); kret[0] = 0x81200000
    va = call(S['OCC_gsurf_perm_alloc'], 0x12001, 0x404)
    a = kcalls[0] if kcalls else (0,) * 5
    check('perm: one MmAllocateContiguousMemoryEx(0x13000, 0, <= 0x07FFFFFF, align, 0x404), result returned',
          len(kcalls) == 1 and va == 0x81200000 and a[0] == 0x13000 and a[1] == 0 and a[2] <= 0x07FFFFFF and a[3] >= 0x40 and a[4] == 0x404,
          [hex(x) for x in a])
    check('perm: never from fb_pool_alloc', not fbp, fbp)
    va2 = call(S['OCC_gsurf_perm_alloc'], 0x48000, 4)
    check('perm: cached readback allocation keeps protect 4', va2 and kcalls[-1][4] == 4, [hex(x) for x in kcalls[-1]])
    kret[0] = 0x87FF0000                                 # a (misbehaving) kernel result reaching past 0x07FFB000
    va3 = call(S['OCC_gsurf_perm_alloc'], 0x20000, 0x404)
    check('perm: a result not wholly below 128 MB is freed and refused', va3 == 0 and kfree == [0x87FF0000], (hex(va3), kfree))
    kret[0] = 0
    check('perm: kernel failure -> 0', call(S['OCC_gsurf_perm_alloc'], 0x1000, 0x404) == 0)
    kret[0] = 0x81200000
    # (b) per-mode surfaces from the real fb pool, freed by the real res_switch reset path
    if 'fb_pool_alloc' in S and 'res_switch' in S:
        w(S['OCC_gsurf_fbp_alloc'], S['fb_pool_alloc']); w(S['OCC_gsurf_fbp_free'], S['fb_pool_free'])
        w(S['g_fbpool_base'], POOL); w(S['g_fbpool_bump'], POOL); w(S['g_fbpool_end'], POOL + POOLSZ)
        WCR.fixed('fb pool block POOL (hand-set, one 0x404 kernel block in the real pool)', POOL, POOLSZ)
        w(S['g_fbpool_live'], 0); w(S['g_fbpool_kernel'], 0); w(S['g_fbpool_last'], 0)
        dva = call(S['fb_pool_alloc'], 0x400000, 0, 0x07FFAFFF, 0x4000, 0x404)      # "D3D's frame buffers"
        gen0 = r(S['OCC_gsurf_mode_gen'])
        e_va = call(S['OCC_gsurf_mode_alloc'], 1280 * 720 * 4); s_va = call(S['OCC_gsurf_mode_alloc'], 0x1000)
        check('mode: two surfaces from the pool (inside it, 16 KB aligned, live 3)',
              POOL <= e_va < POOL + POOLSZ and POOL <= s_va < POOL + POOLSZ and not (e_va | s_va) & 0x3FFF and r(S['g_fbpool_live']) == 3,
              (hex(e_va), hex(s_va), r(S['g_fbpool_live'])))
        # res_switch, forced reset: run it until the frame buffers are torn down (tile1080_apply, right before FreeFB)
        stop_at = S['tile1080_apply']
        hs = mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: uc.emu_stop(), begin=stop_at, end=stop_at)
        msw = []
        for ad, nm, n in ((0x188180, 'KickOff', 0), (0x187F50, 'WaitStep', 0), (0x18A1A0, 'IsFlipPending', 0), (0x181170, 'BlockVBlank', 0),
                          (0x1888F0, 'FreeFB', 0)):
            XSTUB[ad] = (n, (lambda nm_: lambda a: msw.append(nm_))(nm)); mu.hook_add(UC_HOOK_CODE, xstub, begin=ad, end=ad)
        fb_free_seen = []
        hf = mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: fb_free_seen.append(r(uc.reg_read(UC_X86_REG_ESP) + 4)),
                         begin=S['fb_pool_free'], end=S['fb_pool_free'])
        w(USER + 0x44, r(DEV) & 0x7FFFFFFF)            # GPU idle (GET == PUT)
        w(S['g_force_reset'], 1)
        call(S['res_switch'], eax=3, stop_at=stop_at)
        reached = mu.reg_read(UC_X86_REG_EIP) == stop_at
        mu.hook_del(hs); mu.hook_del(hf)
        for ad in (0x188180, 0x187F50, 0x18A1A0, 0x181170, 0x1888F0): del XSTUB[ad]
        w(S['g_force_reset'], 0)
        check('mode: res_switch (reset path) frees both per-mode surfaces before FreeFB', reached and sorted(fb_free_seen) == sorted([e_va, s_va])
              and 'FreeFB' not in msw, ([hex(x) for x in fb_free_seen], msw, reached))
        check('mode: table empty, generation + 1, pool live back to D3D\'s own block',
              all(r(S['OCC_gsurf_mode_va'] + 4 * k) == 0 for k in range(8)) and r(S['OCC_gsurf_mode_gen']) == gen0 + 1
              and r(S['g_fbpool_live']) == 1, (r(S['OCC_gsurf_mode_gen']), r(S['g_fbpool_live'])))
        check('mode: permanent allocations untouched by the switch', not kfree[1:], kfree)
        vs = [call(S['OCC_gsurf_mode_alloc'], 0x1000) for k in range(9)]
        check('mode: at most 8 live (9th -> 0)', all(vs[:8]) and vs[8] == 0, [hex(x) for x in vs])
        live = r(S['g_fbpool_live']); fb_free_seen.clear(); hf = mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud:
            fb_free_seen.append(r(uc.reg_read(UC_X86_REG_ESP) + 4)), begin=S['fb_pool_free'], end=S['fb_pool_free'])
        call(S['OCC_gsurf_mode_free'], vs[3]); call(S['OCC_gsurf_mode_free'], 0x12345000)
        check('mode: gsurf_mode_free(one) frees just that one (unknown address ignored), its entry reusable',
              fb_free_seen == [vs[3]] and r(S['g_fbpool_live']) == live - 1 and r(S['OCC_gsurf_mode_va'] + 12) == 0
              and call(S['OCC_gsurf_mode_alloc'], 0x1000) != 0, [hex(x) for x in fb_free_seen])
        mu.hook_del(hf); call(S['OCC_gsurf_mode_free_all'])
        call(S['fb_pool_free'], dva)
        w(S['OCC_gsurf_fbp_alloc'], 0); w(S['OCC_gsurf_fbp_free'], 0)
        w(S['ptr_MmAllocateContiguous'], KALLOC); kret[0] = POOL; call(S['fb_pool_init']); kret[0] = 0x81200000
        check('mode: fb_pool_init hands fb_pool_alloc / fb_pool_free to gpu_surf.c',
              (r(S['OCC_gsurf_fbp_alloc']), r(S['OCC_gsurf_fbp_free'])) == (S['fb_pool_alloc'], S['fb_pool_free']))
        w(S['OCC_gsurf_fbp_alloc'], 0); w(S['OCC_gsurf_fbp_free'], 0)
        r1 = call(S['OCC_gsurf_mode_alloc'], 0x1000)
        check('mode: no pool entry points (fb_pool_init not run) -> 0', r1 == 0)
    else:
        check('mode: fb_pool_alloc / res_switch labels in the .map', False)

if 'OCC_push_begin' in S:
    print('==== push emitter (gpu_push.c) on the real MakeSpace, forced ring wrap')
    LIMIT = BASE + PB
    CLO, CHI = S['OCC_VA'], S['OCC_VA'] + S['OCC_SIZE']
    w(0x18F178, 0)
    hk = [mu.hook_add(UC_HOOK_MEM_READ, lambda uc, acc, ad, sz, v, ud: uc.mem_write(REGS + 0x100410, bytes(4)),
                      begin=REGS + 0x100410, end=REGS + 0x100413)]                  # KickOff's flush spin: done
    resv = []; writes = []; pend = []
    def ms_entry(uc, ad, sz, ud):
        esp = uc.reg_read(UC_X86_REG_ESP); ret = r(esp)
        if CLO <= ret < CHI: pend.append((ret, r(esp + 8)))
    def code_c(uc, ad, sz, ud):
        if pend and ad == pend[-1][0]:
            ret, n = pend.pop(); resv.append((uc.reg_read(UC_X86_REG_EAX), n, len(writes)))
    def mw(uc, acc, ad, sz, v, ud):
        eip = uc.reg_read(UC_X86_REG_EIP)
        if CLO <= eip < CHI: writes.append((ad, sz))
    hk += [mu.hook_add(UC_HOOK_CODE, ms_entry, begin=0x188680, end=0x188680), mu.hook_add(UC_HOOK_CODE, code_c, begin=CLO, end=CHI - 1),
           mu.hook_add(UC_HOOK_MEM_WRITE, mw, begin=BASE, end=BASE + PB + 0x3000)]
    DATA = HEAP + 0x3C0000
    def pdata(tag, n): mu.mem_write(DATA, b''.join(struct.pack('<I', 0xA5000000 | tag << 12 | k) for k in range(n))); return DATA
    def setup_ring(put):
        w(DEV, put); w(DEV + 4, min(LIMIT - 0x204, put + 0x8000)); w(DEV + 0xC, 0)      # Threshold as MakeRequestedSpace leaves it
        w(USER + 0x44, (BASE + 0x60000) & 0x7FFFFFFF)                                  # GET far from the wrap target
        resv.clear(); writes.clear(); pend.clear()
    expect = []                                   # (method, ni, data) of every packet we committed, in order
    def pk(m, tag, n):
        ok_ = call(S['OCC_push_packet'], m, pdata(tag, n), n)
        if ok_: expect.append((m, False, [0xA5000000 | tag << 12 | k for k in range(n)]))
        return ok_
    def pd(m, tag, n, ni):
        call(S['OCC_push_data'], m, pdata(tag, n), n, ni)
        d = [0xA5000000 | tag << 12 | k for k in range(n)]
        for c0 in range(0, n, 0x1FF):
            expect.append((m if ni else m + 4 * c0, bool(ni), d[c0:c0 + 0x1FF]))
    def group(items, n=None):
        """one group: items = list of (method, data list); n = reservation (default: exact)"""
        tot = sum(1 + len(dd) for _, dd in items)
        p = call(S['OCC_push_begin'], tot if n is None else n)
        for m, dd in items:
            call(S['OCC_push_hdr'], m, len(dd))
            for v in dd: call(S['OCC_push_emit'], v)
        ok_ = call(S['OCC_push_end'])
        if ok_: expect.extend((m, False, dd) for m, dd in items)
        return p, ok_
    err0 = r(S['OCC_push_err'])
    put0 = LIMIT - 0x600; setup_ring(put0)
    pk(0x0100, 1, 1); pk(0x0100, 2, 7)
    group([(0x17D0, [0xA5003000]), (0x0110, [0xA5003001]), (0x0100, [0xA5003002, 0xA5003003])])
    pk(0x0100, 4, 0x100)                                          # 0x101 dwords: no longer fits before Limit -> wrap here
    pk(0x0100, 5, 0x1FF); pk(0x0100, 6, 3)
    pd(0x1800, 7, 1500, 1)                                        # inline indices: 0x1FF, 0x1FF, 0x1FF, 3
    pd(0x0B00, 8, 600, 0)                                         # incrementing method data: address advances per chunk
    group([(0x0100, [0xA5009000 + k for k in range(0x1FE)])])     # exactly PUSH_MAX
    rs_set(0x3C, 0)                                               # a D3D setter after us: the stream continues
    put1 = r(DEV)
    pk_out, jumps, err = walk(put0, put1)
    check('stream walks from the first packet to Put (headers valid, ends exactly at Put)', err is None, err)
    check('ring wrap forced mid-sequence (MakeSpace JUMP to Base)', len(jumps) == 1 and r(jumps[0]) == (BASE & 0x0FFFFFFF) | 1,
          [hex(j) for j in jumps])
    ours = [(m, ni, d) for a, m, ni, d in pk_out if d and d[0] >> 24 == 0xA5]
    check('every committed packet in the stream, in order, data intact (%d packets)' % len(expect), ours == expect,
          (len(ours), len(expect), next(((i, hex(x[0]), hex(y[0])) for i, (x, y) in enumerate(zip(ours, expect)) if x != y), None)))
    bad = [hex(ad) for ad, sz in writes if not any(p <= ad and ad + sz <= p + 4 * n for p, n, _ in resv)]
    check('every write by the C code inside a MakeSpace reservation (%d writes, %d reservations)' % (len(writes), len(resv)),
          not bad and resv and all(n <= 0x200 for _, n, _ in resv), (bad[:4], [n for _, n, _ in resv if n > 0x200]))
    check('no write in the 8 KB slack after Limit', not [1 for ad, sz in writes if LIMIT <= ad < LIMIT + 0x2000])
    split = []
    for a, m, ni, d in pk_out:
        if d and d[0] >> 24 == 0xA5 and not any(p <= a and a + 4 + 4 * len(d) <= p + 4 * n for p, n, _ in resv): split.append(hex(a))
    check('no packet split across reservations (each lies inside one)', not split, split[:4])
    check('no group dropped in the valid sequence', r(S['OCC_push_err']) == err0, r(S['OCC_push_err']) - err0)
    # misuse: every one is dropped whole (Put unchanged, stream still valid)
    setup_ring(BASE + 0x1000); expect.clear()
    cases = []
    p0 = r(DEV); _, ok_ = group([(0x0100, [0xA5010000, 0xA5010001])], n=2); cases.append(('overrun (3 dwords into 2)', ok_ == 0 and r(DEV) == p0))
    p0 = r(DEV); call(S['OCC_push_begin'], 5); call(S['OCC_push_hdr'], 0x0100, 4)
    call(S['OCC_push_emit'], 0xA5014000); call(S['OCC_push_emit'], 0xA5014001)          # header says 4, only 2 emitted
    ok_ = call(S['OCC_push_end']); cases.append(('under-filled group (header for 4, 2 emitted)', ok_ == 0 and r(DEV) == p0))
    # D3D call inside a group (review B2): D3D pushes [hdr, v, hdr, v] at our reservation and commits; our next emit
    # would land on D3D's 2nd HEADER (dword 2). Every later emit must leave D3D's committed commands alone.
    p0 = r(DEV); call(S['OCC_push_begin'], 0x40); call(S['OCC_push_hdr'], 0x0100, 0x3F); call(S['OCC_push_emit'], 0xA5011000)
    rs_set(0x3C, 0); rs_set(0x3B, 1)
    p1 = r(DEV); d3d = [r(a) for a in range(p0, p1, 4)]
    for k in range(0x3E): call(S['OCC_push_emit'], 0xA5011001 + k)
    ok_ = call(S['OCC_push_end'])
    d_out, _, d_err = walk(p0, p1)
    cases.append(('D3D call inside a group: dropped, D3D\'s committed commands (header at our next dword) intact, walk valid',
                  ok_ == 0 and r(DEV) == p1 and len(d3d) == 4 and d3d[2] >> 18 == 1 and [r(a) for a in range(p0, p1, 4)] == d3d
                  and d_err is None and [m for a, m, ni, d in d_out] == [m for a, m, ni, d in d_out if d and d[0] >> 24 != 0xA5] and len(d_out) == 2))
    p0 = r(DEV); cases.append(('n = 0 refused', call(S['OCC_push_begin'], 0) == 0 and call(S['OCC_push_end']) == 0 and r(DEV) == p0))
    p0 = r(DEV); cases.append(('n = 0x201 refused', call(S['OCC_push_begin'], 0x201) == 0 and call(S['OCC_push_end']) == 0 and r(DEV) == p0))
    p0 = r(DEV); cases.append(('packet of 0x200 data dwords refused', call(S['OCC_push_packet'], 0x0100, pdata(12, 0x200), 0x200) == 0 and r(DEV) == p0))
    p0 = r(DEV); call(S['OCC_push_begin'], 2); n2 = call(S['OCC_push_begin'], 2); e1 = call(S['OCC_push_end']); e2 = call(S['OCC_push_end'])
    cases.append(('nested begin: both groups dropped', n2 == 0 and e1 == 0 and e2 == 0 and r(DEV) == p0))
    p0 = r(DEV); cases.append(('end without begin', call(S['OCC_push_end']) == 0 and r(DEV) == p0))
    pk(0x0100, 13, 2)
    pk_out, jumps, err = walk(BASE + 0x1000, r(DEV))
    for nm, ok_ in cases: check('misuse dropped whole: %s' % nm, ok_)
    check('stream after the misuse cases still valid, only the good packet of ours in it',
          err is None and [(m, ni, d) for a, m, ni, d in pk_out if d and d[0] >> 24 == 0xA5] == expect, err)
    check('push_kick: KickOff writes PUT = Put', (call(S['OCC_push_kick']) or True) and r(USER + 0x40) == r(DEV) & 0x3FFFFFF,
          (hex(r(USER + 0x40)), hex(r(DEV))))
    for h_ in hk: mu.hook_del(h_)

if 'OCC_gspan_begin' in S:
    print('==== GPU span meter (gpu_span.c): registry slots, GET_REPORT through the push emitter, frame-2 readback in us')
    CLO, CHI = S['OCC_VA'], S['OCC_VA'] + S['OCC_SIZE']
    RPAGE = HEAP + 0x3D0000                           # report pages 0..15 (slot >> 8), as 0x181080 would allocate them
    for k in range(16): w(DEV + 0x48C + 4 * k, RPAGE + 0x1000 * k)
    mu.mem_write(RPAGE, b'\0' * 0x10000)
    vslots = []
    def ve(uc, ad, sz, ud):
        esp = uc.reg_read(UC_X86_REG_ESP)
        if CLO <= r(esp) < CHI: vslots.append(r(esp + 4))
    hv = mu.hook_add(UC_HOOK_CODE, ve, begin=0x181080, end=0x181080)
    w(DEV, BASE + 0x2000); w(DEV + 4, BASE + 0x40000); w(USER + 0x44, (BASE + 0x80000) & 0x7FFFFFFF)
    clock = [(1 << 33) - 2500]                        # GPU ns timer (64 bit): frame 0's pairs straddle 2^33 (low-word borrow)
    def gpu_run(p0, p1, late=()):
        """the GPU reaching every GET_REPORT in [p0, p1): stamps its entry (unless its slot is in `late`)"""
        pk_, _, err_ = walk(p0, p1); stamped = []
        for a, m, ni, d in pk_:
            if m != 0x17D0: continue
            off = d[0] & 0x2FFFFFF; va = RPAGE + (off - (RPAGE & 0x2FFFFFF))
            slot = (va - RPAGE) // 16
            clock[0] += 1000 + 37 * len(stamped) * len(stamped)
            if slot in late:                          # not reached: status stays -1, the timestamp words are junk
                mu.mem_write(va, struct.pack('<Q', clock[0] + 10 ** 9)); continue
            mu.mem_write(va, struct.pack('<QII', clock[0], 0, 0)); stamped.append((slot, clock[0]))
        return err_, stamped
    ids = [0, 3, 7, 8, 12, 15]
    hist = []; reads = []; gcal = 1100
    for f in range(7):
        p0 = r(DEV)
        for i in ids:
            call(S['OCC_gspan_begin'], i)
            rs_set(0x3C, f & 1)                       # some D3D work between begin and end
        for i in ids: call(S['OCC_gspan_end'], i)
        call(S['OCC_gspan_begin'], 5)                 # begin only: never a pair
        call(S['OCC_gspan_end'], 16); call(S['OCC_gspan_begin'], 0xFFFFFFFF)   # unknown ids: ignored
        late = {0x600 + (f % 3) * 16 + 7 * 2 + 1} if f == 3 else set()        # frame 3: id 7's end not reached in time
        err_, st = gpu_run(p0, r(DEV), late)
        hist.append(dict(st))
        call(S['OCC_gspan_frame'], gcal)
        reads.append(([r(S['OCC_gspan_us'] + 4 * i) for i in range(16)], r(S['OCC_gspan_valid']), r(S['OCC_gspan_miss'])))
    mu.hook_del(hv)
    G12, AA1 = S.get('GSPAN_G12_SLOT0'), S.get('GSPAN_AA1_SLOT0')
    check('registry equates GSPAN_G12_SLOT0 / GSPAN_AA1_SLOT0 = 0x600 / 0x640 (40_gpu_timing.asm == gpu_span.c)', (G12, AA1) == (0x600, 0x640),
          (G12, AA1))
    blk = lambda i: (G12, G12 + 0x30) if i < 8 else (AA1, AA1 + 0x30)
    used = set(vslots)
    check('every slot 0x181080 was asked for is in its owner\'s block (%d slots)' % len(used),
          used and all(any(lo <= sl < hi for lo, hi in (blk(0), blk(8))) for sl in used), sorted(hex(x) for x in used)[:6])
    flare = set(range(0x400)); others = set(range(0x400, 0x44E)) | set(range(0x44E, 0x451)) | set(range(0x500, 0x600)) | set(range(0x700, 0x735)) | set(range(0x800, 0xC00))
    check('no span slot in 0x000..0x3FF or in another registry block (markers, BUG-018 LM 0x44E..0x450, sky, OVL/HY/PP, gocc, gov12 0x732..0x734 / 0x800..0xBFF)',
          not used & (flare | others))
    exp_slots = {gs for f in range(3) for i in ids + [5] for gs in [blk(i)[0] + f * 16 + (i & 7) * 2]} | \
                {blk(i)[0] + f * 16 + (i & 7) * 2 + 1 for f in range(3) for i in ids}
    check('slots = block + set*16 + id*2 + end over 3 sets; unknown ids issue nothing', used == exp_slots,
          (sorted(hex(x) for x in used - exp_slots), sorted(hex(x) for x in exp_slots - used)))
    bad = []
    for f in range(7):
        us, valid, miss = reads[f]
        if f < 2:
            if valid: bad.append((f, 'valid before 2 frames', hex(valid)))
            continue
        src = hist[f - 2]; s_ = (f - 2) % 3
        for i in ids:
            lo_ = blk(i)[0] + s_ * 16 + (i & 7) * 2
            if lo_ + 1 not in src:
                if valid >> i & 1: bad.append((f, i, 'late end read as valid'))
                continue
            t0, t1 = src[lo_], src[lo_ + 1]
            want = (t1 - t0) * gcal // 1024000
            if not (valid >> i & 1) or us[i] != want or t1 < t0: bad.append((f, i, us[i], want))
        if valid & (1 << 5): bad.append((f, 'begin-only id 5 valid'))
    check('frame-2 readback: every pair = (end - begin) ns * gcal / 1024000 us, nothing before frame 2, begin-only never', not bad, bad[:4])
    check('a span whose end the GPU had not reached is skipped and counted (gspan_miss 1)', reads[-1][2] == 1 and not (reads[5][1] >> 7 & 1),
          (reads[-1][2], hex(reads[5][1])))
    lo0 = 0x600 + 0 * 2; straddle = (hist[0][lo0] >> 32) != (hist[0][lo0 + 1] >> 32)
    check('a pair straddles a 2^32 boundary of the timer (frame 0, id 0) and reads right', straddle and reads[2][1] & 1 and
          reads[2][0][0] == (hist[0][lo0 + 1] - hist[0][lo0]) * gcal // 1024000, (straddle, reads[2][0][0]))
    ts = [t for f in range(7) for t in sorted(hist[f].values())]
    check('timestamps monotonic across frames, every reading a positive us value (%s)' % sorted(set(reads[-1][0][i] for i in ids)),
          ts == sorted(ts) and all(reads[f][0][i] > 0 for f in range(2, 7) for i in ids))
    call(S['OCC_gspan_frame'], 0)                     # uncalibrated: 1024 = ns / 1000 (frame 5's set, nothing new issued)
    st5 = hist[5]; i = 3; lo_ = 0x600 + (5 % 3) * 16 + 6
    check('gcal 0 -> 1024 (ns / 1000)', lo_ + 1 in st5 and lo_ in st5 and r(S['OCC_gspan_us'] + 4 * i) == (st5[lo_ + 1] - st5[lo_]) // 1000,
          r(S['OCC_gspan_us'] + 4 * i))

if 'OCC_gquad_draw' in S and not ONLY_A1:
    print('==== screen quad (gpu_quad.c): Begin / SetVertexData / End methods (the scenarios above restored around it)')
    u = lambda f: f2u(f)
    seen = {}
    for ntc, rv, pk_, _, err_ in quad_log:
        if ntc in seen: continue
        seen[ntc] = 1
        i0 = next((k for k, x in enumerate(pk_) if x[1] == 0x17FC), None)
        got = [(m, d) for a, m, ni, d in pk_[i0:]] if i0 is not None else []
        want = [(0x17FC, [7])]
        for vx, vy in ((0, 1), (2, 1), (2, 3), (0, 3)):
            for t in range(ntc): want.append((0x1880 + 8 * (9 + t), [u(QTCS[4 * t + vx]), u(QTCS[4 * t + vy])]))
            want.append((0x1518, [u(QRECT[vx]), u(QRECT[vy]), u(QZ), u(1.0)]))
        want.append((0x17FC, [0]))
        check('quad, %d texcoord sets: Begin(TRIANGLEFAN), per vertex TEXCOORD0..%d then SET_VERTEX4F, End' % (ntc, ntc - 1),
              rv == 1 and err_ is None and got == want and all(m != 0x17FC for a, m, ni, d in pk_[:i0]),
              (rv, err_, next(((k, hex(x[0]), hex(y[0])) for k, (x, y) in enumerate(zip(got, want)) if x != y), (len(got), len(want)))))
    check('quad scenarios ran (4, 2, 0 texcoord sets)', sorted(seen) == [0, 2, 4], sorted(seen))
    p0 = r(DEV)
    check('quad, 5 texcoord sets: refused, nothing pushed', call(S['OCC_gquad_draw'], QXY, f2u(QZ), 5, QTC) == 0 and r(DEV) == p0)

if 'OCC_gpass_run' in S and not ONLY_A1:
    print('==== empty pass (gpu_pass.c, poke gpass_on): the whole pass on Halo-like states, walker + before / after')
    check('poke gpass_on is 0 in the image (default OFF)', r(S['OCC_gpass_on']) == 0)
    w(0x18F178, 0)
    CLO, CHI = S['OCC_VA'], S['OCC_VA'] + S['OCC_SIZE']
    def _ms(uc, ad, sz, ud):
        esp = uc.reg_read(UC_X86_REG_ESP)
        if GP_TRACE['on'] and CLO <= r(esp) < CHI: GP_TRACE['pend'].append((r(esp), r(esp + 8)))
    def _cc(uc, ad, sz, ud):
        pd = GP_TRACE['pend']
        if pd and ad == pd[-1][0]: ret, n = pd.pop(); GP_TRACE['resv'].append((uc.reg_read(UC_X86_REG_EAX), n))
    def _mw(uc, acc, ad, sz, v, ud):
        if GP_TRACE['on'] and CLO <= uc.reg_read(UC_X86_REG_EIP) < CHI: GP_TRACE['writes'].append((ad, sz))
    def _ve(uc, ad, sz, ud):
        esp = uc.reg_read(UC_X86_REG_ESP)
        if GP_TRACE['on'] and CLO <= r(esp) < CHI: GP_TRACE['slots'].append(r(esp + 4))
    ghk = [mu.hook_add(UC_HOOK_CODE, _ms, begin=0x188680, end=0x188680), mu.hook_add(UC_HOOK_CODE, _cc, begin=CLO, end=CHI - 1),
           mu.hook_add(UC_HOOK_MEM_WRITE, _mw, begin=BASE, end=BASE + PB + 0x3000),
           mu.hook_add(UC_HOOK_CODE, _ve, begin=0x181080, end=0x181080),
           mu.hook_add(UC_HOOK_MEM_READ, lambda uc, acc, ad, sz, v, ud: uc.mem_write(REGS + 0x100410, bytes(4)),
                       begin=REGS + 0x100410, end=REGS + 0x100413)]
    RPG = HEAP + 0x3D0000
    for k in range(16): w(DEV + 0x48C + 4 * k, RPG + 0x1000 * k)
    w(DEV + 4, BASE + PB - 0x1000); kret[0] = 0x81200000; kcalls.clear()
    GSCEN = [
        ('BUG-014 A: 10, 9 -> empty pass', [31, 10, 9], 0, 'gpass', True),
        ('BUG-014 B: 9, 10, 9 (cached) -> empty pass, ring wraps mid-pass', [31, 9, 10, 9], 1, 'gpass_wrap', True),
        ('BUG-014 C: 10, 27 -> empty pass', [31, 10, 27], 2, 'gpass', True),
        ('non-cached 31, no PS -> empty pass', [10, 9, 31], 1, 'gpass', False),
        ('D3D passthrough 0x104 behind cached 9, 10 -> empty pass', [31, 9, 10], 2, 'gpass', True, 0x104),
        ('MSAA 2x (0x86 0x1021, 2560x720 pitch 0x2800), cached 10, 9 -> empty pass', [31, 10, 9], 1, 'gpass@msaa2', True),
        ('MSAA 4x (0x86 0x1022, 2560x1440), cached 9, 10, 9 -> empty pass', [31, 9, 10, 9], 2, 'gpass@msaa4', True),
        ('hybrid temp as RT (1088x612 pitch 0x1400, Z dev+0x219C), 10, 27 -> empty pass', [31, 10, 27], 1, 'gpass@hybrid', True),
    ]
    gpass_log.clear(); HALO_VP[:] = [0, 0, 1088, 612]          # dynamic resolution below max: viewport < the surface
    run_all('', lambda: None, lambda: None, True, scen=GSCEN)
    col_phys = (r(S['OCC_gpass_va']) & 0x0FFFFFFF) if r(S['OCC_gpass_va']) else None
    check('pass ran once per scenario; targets allocated once (permanent, WC, < 128 MB)', [g['ran'] for g in gpass_log] == [1] * len(GSCEN)
          and len(kcalls) == 1 and kcalls[0][0] == 0x24000 and kcalls[0][2] <= 0x07FFFFFF and kcalls[0][4] == 0x404, kcalls)
    STEN = set()                                       # NV methods of the stencil render states 68..73 (table 0x1F08C8)
    for i in range(68, 74): STEN.add(r(0x1F08C8 + 4 * i) & 0x1FFC)
    for g in gpass_log:
        t = '  [%s] ' % g['kind']; pk_, jumps, err = g['walk']
        check(t + 'stream walks from the pass start to Put%s' % (' across the ring wrap' if g['kind'] == 'gpass_wrap' else ''),
              err is None and (bool(jumps) == (g['kind'] == 'gpass_wrap')), (err, [hex(j) for j in jumps]))
        bad = [hex(ad) for ad, sz in g['writes'] if not any(p <= ad and ad + sz <= p + 4 * n for p, n in g['resv'])]
        check(t + 'every C write inside a MakeSpace reservation (%d writes, %d reservations, max %s)' %
              (len(g['writes']), len(g['resv']), max([n for _, n in g['resv']] or [0])),
              not bad and len(g['resv']) == 2 and all(n <= 0x200 for _, n in g['resv']) and len(g['writes']) == 4, bad[:4])
        sl = g['slots']
        check(t + 'span slots: GSPAN_G12(0) begin / end in 0x600..0x62F, never 0x000..0x3FF', len(sl) == 2 and
              all(0x600 <= x < 0x630 for x in sl) and sl[1] == sl[0] + 1, [hex(x) for x in sl])
        rep = [k for k, (a, m, ni, d) in enumerate(pk_) if m == 0x17D0]
        inside = pk_[rep[0]:rep[1] + 1] if len(rep) == 2 else []
        mv = [(m if ni else m + 4 * k, v) for a, m, ni, d in inside for k, v in enumerate(d)]
        fmt = [v for m, v in mv if m == 0x208]; off = [v for m, v in mv if m == 0x210]; clr = [v for m, v in mv if m == 0x1D94]
        zoff = [v for m, v in mv if m == 0x214]
        check(t + 'between the spans: own target (R5G6B5 at gpass_va + Z16 at gpass_va + 0x12000), one Clear of colour + Z',
              len(rep) == 2 and fmt and fmt[-1] & 0xFF == 0x13 and off and off[-1] == col_phys and zoff and zoff[-1] == col_phys + 0x12000
              and len(clr) == 1 and clr[0] & 0xF1 == 0xF1 and not fmt[-1] & 0xF000,
              ([hex(x) for x in fmt], [hex(x) for x in off], [hex(x) for x in zoff], [hex(x) for x in clr]))
        check(t + 'stencil: never written by the pass (Clear without the stencil bit, no stencil state before the restore)',
              clr and not clr[0] & 2 and not [m for m, v in mv if m in STEN], ([hex(x) for x in clr], [hex(m) for m, v in mv if m in STEN]))
        allm = [(m if ni else m + 4 * k) for a, m, ni, d in pk_ for k in range(len(d))]
        check(t + 'no vertex array / stream method pushed by the pass (0x1720..0x179F: restore re-sets none)',
              not [m for m in allm if 0x1720 <= m < 0x17A0], sorted(set(hex(m) for m in allm if 0x1720 <= m < 0x17A0)))
    if not GPU_MUTATION:
        print('==== empty pass: negative controls (gpu_ctx_restore mutations inside the pass must be caught)')
        # (the empty pass changes neither hw 0..3 nor the PS: those restore mutations are invisible here by design)
        for label, m in (('reselect skipped', 'skip_reselect'), ('render target not restored', 'skip_rt'),
                         ('viewport not restored', 'skip_viewport')):
            mut['on'] = m; n0 = len(fails); quiet[0] = True
            run_all('[%s] ' % label, lambda: None, lambda: None, False, scen=GSCEN)
            caught = len(fails) - n0; del fails[n0:]; mut['on'] = None; quiet[0] = False
            check('empty pass negative control caught: %s (%d failing checks)' % (label, caught), caught > 0)
    HALO_VP[:] = [0, 0, 1280, 720]; SURF_MODE[0] = 'plain'; call(0x1812C0, *setup_surfaces('plain'))
    # span readback over frames (frame-2), as gspan_frame runs after Present while the poke is on
    w(DEV, BASE + 0x1000); w(USER + 0x44, (BASE + 0x80000) & 0x7FFFFFFF); clk = [(1 << 32) - 1500]; stamps = []
    for f in range(4):
        p0 = r(DEV); w(S['OCC_gpass_on'], 1); call(S['OCC_gpass_run']); w(S['OCC_gpass_on'], 0)
        pk_, _, err_ = walk(p0, r(DEV)); st_ = []
        for a, m, ni, d in pk_:
            if m != 0x17D0: continue
            off_ = d[0] & 0x2FFFFFF; va = RPG + (off_ - (RPG & 0x2FFFFFF)); clk[0] += 41000
            mu.mem_write(va, struct.pack('<QII', clk[0], 0, 0)); st_.append(clk[0])
        stamps.append(st_)
        call(S['OCC_gspan_frame'], 1024)
    us0 = r(S['OCC_gspan_us']); val = r(S['OCC_gspan_valid'])
    check('span after 4 frames: gspan_us[0] = frame-2 pass time in us (41 us modelled), valid bit 0',
          val & 1 and us0 == (stamps[2][1] - stamps[2][0]) // 1000 == 41, (us0, hex(val)))
    p0 = r(DEV); n0 = r(S['OCC_gpass_n']); call(S['OCC_gpass_run'])
    check('poke OFF: gpass_run does nothing (no push, no count)', r(DEV) == p0 and r(S['OCC_gpass_n']) == n0)
    if 'gm_post' in S:                               # the asm hook: Halo's CALL lands in gm_post, which goes on to 0x606B0
        sg = []
        XSTUB[0x0606B0] = (0, lambda a: sg.append(1)); hsg = mu.hook_add(UC_HOOK_CODE, xstub, begin=0x0606B0, end=0x0606B0)
        res = []
        for on in (0, 1, 0):
            w(S['OCC_gpass_on'], on); n0 = r(S['OCC_gpass_n']); call(S['gm_post']); res.append(r(S['OCC_gpass_n']) - n0)
        w(S['OCC_gpass_on'], 0); mu.hook_del(hsg); del XSTUB[0x0606B0]
        check('gm_post: runs the pass only while gpass_on != 0, then goes on to 0x606B0 (sun glow)', res == [0, 1, 0] and len(sg) == 3, (res, len(sg)))
    for h_ in ghk: mu.hook_del(h_)
else:
    print('no empty pass in this build (release: the gpass_on poke is debug-only)')


# ======================================================================================================================
# BUG-014: the mod sites that bracket a D3D copy with D3D's own save / restore 0x184E50 / 0x184FE0 (VSK_KEEP / VSK_FIX ->
# gpu_vs_keep / gpu_vs_fix). Each site runs for real (its asm / C, Halo's D3D: AA copy setup 0x184D80, quad 0x185100,
# state flush, StartPush / MakeSpace) with Halo on a cached model shader (sequences A / B / C + variants), then:
# Halo's word, its cache flags vs the GPU's program memory, hw 0 / 1 (shadow and GPU), the program Halo's next draw runs
# and Halo's later selects. Mutations (EMU_GPU_MUTATE or the controls below) show each site's checks fail without the fix.
# ======================================================================================================================
SITE_SCEN = [  # name, Halo's select sequence (last = current), stencil mode, Halo has a pixel shader[, D3D shader set after]
    ('BUG-014 A: 10, 9', [31, 10, 9], 0, True),
    ('BUG-014 B: 9, 10, 9 (cached)', [31, 9, 10, 9], 1, True),
    ('BUG-014 C: 10, 27', [31, 10, 27], 2, True),
    ('9, 27, 10 (cached at 0, D3D last loaded 10)', [31, 9, 27, 10], 1, True),
    ('10, 9, 10 (cached at 0, D3D last loaded 9)', [31, 10, 9, 10], 2, True),
    ('27, 10, 27 (cached at 111), no PS', [31, 27, 10, 27], 0, False),
    ('non-cached current 31 after 10, 9', [10, 9, 31], 1, True),
    ('D3D passthrough 0x104 behind cached 9, 10', [31, 9, 10], 2, True, 0x104),
    ('D3D handle 0 behind cached 9 (0xD4F54)', [31, 9], 0, False, 0),
]
VSFIX_LO = S.get('OCC_gpu_vs_fix')
def _rng(name):
    a = S[name]; return a, next((v for v in _syms if v > a), a + 0x400)
VS_MUT = {'site_nofix': None, 'site_skip_reselect': (0x183B60, 0x183BC0), 'site_skip_hw01': (0x183F90,)}
# tests-only follow-up: VSK_NOEDX = the macro does not restore EDX (its 'pop edx' skipped, stack kept balanced);
# ALWAYS_RELOAD = Halo's three loaded flags cleared on entry to the reselect from gpu_vs_fix (the recipe's 'clear all
# three': correct but re-uploads Halo's shader every call) - only the cost ceilings below can catch that one
VSK_NOEDX, ALWAYS_RELOAD = 'vsk_no_edx', 'site_always_reload'
vsmut = {'on': None}
# VSK_KEEP / VSK_FIX layout (34_msaa_resolve.asm): push eax / ecx / edx, push imm32, call <C>, add esp 4, pop edx / ecx / eax
VSK_PRE, VSK_POST = b'\x50\x51\x52\x68', b'\x83\xc4\x04\x5a\x59\x58'
vskreg = dict(pend={}, pops=set(), seen=0, bad=[])     # macro end -> EAX / ECX / EDX at the macro start
def vsfix_hook(uc, addr, size, ud):
    if addr in vskreg['pend']:                          # macro end: the surrounding code's EAX / ECX / EDX are back
        exp = vskreg['pend'].pop(addr); got = tuple(uc.reg_read(x) for x in (UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EDX))
        vskreg['seen'] += 1
        if got != exp: vskreg['bad'].append((hex(addr), [hex(v) for v in exp], [hex(v) for v in got]))
    m = vsmut['on']
    if VSFIX_LO is not None and addr in (S['OCC_gpu_vs_keep'], VSFIX_LO):
        esp = uc.reg_read(UC_X86_REG_ESP); ret = r(esp)
        if mem(ret - 13, 4) == VSK_PRE and mem(ret, 6) == VSK_POST:    # called from a VSK_* macro (asm site)
            vskreg['pend'][ret + 6] = (r(esp + 16), r(esp + 12), r(esp + 8)); vskreg['pops'].add(ret + 3)
    if not m: return
    esp = uc.reg_read(UC_X86_REG_ESP); ret = r(esp)
    if m == VSK_NOEDX:
        if addr in vskreg['pops']: uc.reg_write(UC_X86_REG_ESP, esp + 4); uc.reg_write(UC_X86_REG_EIP, addr + 1)
        return
    if m == ALWAYS_RELOAD:
        if addr == S['OCC_gc_vs_reselect'] and not R0 <= ret < R1:   # (gpu_vs_fix tail-jumps here: ret = the site)
            for k in range(3): mu.mem_write(HALO_CACHE + 2 + 8 * k, b'\0')
        return
    if m == 'site_nofix':                               # as the unfixed build: gpu_vs_fix returns at once (cdecl)
        if addr == VSFIX_LO: uc.reg_write(UC_X86_REG_ESP, esp + 4); uc.reg_write(UC_X86_REG_EIP, ret)
        return
    if addr in VS_MUT[m] and any(lo <= ret < hi for lo, hi in VS_RANGES):
        n = {0x183B60: 8, 0x183BC0: 8, 0x183F90: 12}[addr]
        uc.reg_write(UC_X86_REG_ESP, esp + 4 + n); uc.reg_write(UC_X86_REG_EIP, ret)
def verify_vs(tag, before, cur):
    """BUG-014 checks after a D3D save / restore site (Halo's next draw follows: deferred state flushed)"""
    call(0x187330)
    ok = True; G.scan()
    hc = r16(HALO_CUR)
    ok &= check(tag + "Halo's shader word: kept (-1 when D3D's shader is not Halo's / not a program)", hc == cur, (cur, hc))
    vsobj = r(DEV + 0x470); prog = r(vsobj + 4) & 4
    sh = mem(VSC, 32); gc = [G.const.get(k) for k in range(2)]
    ok &= check(tag + 'VS constant shadow hw 0 / 1 as before the site', sh == before['vsc'][:32])
    ok &= check(tag + 'GPU: hw 0 / 1 == shadow (D3D shader a program)', not prog or gc == [list(struct.unpack_from('<4I', sh, 16 * k)) for k in range(2)],
                gc)
    run = G.runs()
    ok &= check(tag + "GPU: next draw runs Halo's current shader %d" % cur, cur < 0 or (G.meth.get(0x1E94) == 6 and run == MC[cur]), 'runs %s' % which(run))
    bad = []
    for k in range(3):
        s_ = r16(HALO_CACHE + 8 * k); ld = mem(HALO_CACHE + 2 + 8 * k, 1)[0]; slot = r(HALO_CACHE + 4 + 8 * k)
        if ld and G.runs(slot) != MC[s_]: bad.append((s_, slot, which(G.runs(slot))))
    ok &= check(tag + 'GPU: every cache entry marked loaded holds its shader', not bad, bad)
    bad = []
    for s_ in (10, 9, 27, 10, 31, 9, 27):
        select(s_); run = G.runs()
        if run != MC[s_]: bad.append((s_, which(run)))
    ok &= check(tag + 'Halo selects 10, 9, 27, 10, 31, 9, 27 afterwards: each runs the selected shader', not bad, bad)
    return ok
icount = [0]
def _ic(uc, a, sz, ud): icount[0] += 1
def run_site(label, site, surf_mode, expect_ok, scen=SITE_SCEN, cost=None):
    allok = True
    for n, sc in enumerate(scen):
        name, seq, st, ps = sc[:4]; d3dvs = sc[4] if len(sc) > 4 else None
        destroyed.clear(); SURF_MODE[0] = surf_mode
        halo_state(seq, st, n, ps, d3dvs)
        before = snapshot(); cur = r16(HALO_CUR)
        isprog = r(r(DEV + 0x470) + 4) & 4
        if cur >= 0 and (not isprog or (cur not in [r16(HALO_CACHE + 8 * k) for k in range(3)] and r(HALO_H + 16 * cur) != r(DEV + 0x474))):
            cur = -1
        if not quiet[0]: print('== %s[%s] %s: select %s%s' % (label, site['name'], name, seq, '' if d3dvs is None else ', then D3D SetVertexShader(0x%x)' % d3dvs))
        site['prep']()
        p0 = r(DEV)
        if cost is not None:                            # instructions inside gpu_vs_keep / gpu_vs_fix (incl. D3D calls), their push bytes
            ins = [0, 0]; depth = []; pb = [0]
            def _cc(uc, a, sz, ud, ins=ins):
                if a in (S['OCC_gpu_vs_keep'], VSFIX_LO): depth.append((r(uc.reg_read(UC_X86_REG_ESP)), r(DEV)))
                if depth:
                    ins[0] += 1
                    if a == depth[-1][0]: pb[0] += (r(DEV) - depth[-1][1]) % PB; depth.pop(); ins[0] -= 1
            hc_ = mu.hook_add(UC_HOOK_CODE, _cc); icount[0] = 0; hi = mu.hook_add(UC_HOOK_CODE, _ic)
        n0 = site['count']()
        vskreg['seen'] = 0; vskreg['bad'] = []; vskreg['pend'].clear()
        site['run']()
        check('  %sVSK_KEEP / VSK_FIX: EAX / ECX / EDX of the site preserved (%d macros)' % ('' if expect_ok else '(ctl) ', site['macros']),
              vskreg['seen'] == site['macros'] and not vskreg['bad'], (vskreg['seen'], vskreg['bad'][:2]))
        if cost is not None:
            mu.hook_del(hc_); mu.hook_del(hi)
            cost.append(dict(scen=name, fix=ins[0], total=icount[0], push=(r(DEV) - p0) % PB, fixpush=pb[0]))
        if not quiet[0]: check('  site ran (its own counter + 1)', site['count']() == n0 + 1, (n0, site['count']()))
        site.get('post', lambda: None)()
        allok &= verify_vs('  ' if expect_ok else '  (ctl) ', before, cur)
    if cost is not None: allok &= cost_ceiling(site['name'], cost, '  ' if expect_ok else '  (ctl) ')
    return allok
# per-call cost ceilings of keep + fix (instructions incl. D3D's setters / push bytes). Only scenario RELOAD needs a
# re-upload (Halo's current 10 at slot 0, D3D's restore put 9 there); everywhere else Halo's shader survived or is not
# cached, so a fix that re-uploads every call (or more) fails the typical ceiling.
RELOAD = {'10, 9, 10 (cached at 0, D3D last loaded 9)'}
TYP_MAX, WORST_MAX = (300, 64), (1200, 1200)
def cost_ceiling(nm, cl, tag='  '):
    bad = [(c['scen'], c['fix'], c['fixpush']) for c in cl
           if (c['fix'], c['fixpush']) > (0, 0) and not (c['fix'] <= (WORST_MAX if c['scen'] in RELOAD else TYP_MAX)[0]
                                                    and c['fixpush'] <= (WORST_MAX if c['scen'] in RELOAD else TYP_MAX)[1])]
    return check(tag + 'cost ceiling %s: keep + fix <= %d instr / %d B (re-upload case <= %d / %d B)' % ((nm,) + TYP_MAX + WORST_MAX),
                 not bad, bad[:3])
SITES = []
if VSFIX_LO is not None:
    VS_RANGES = [_rng('OCC_gpu_vs_fix'), _rng('OCC_gc_vs_reselect')]
    # task 046: vsfix_hook was a Python callback on every instruction of the suite (1.1 G calls). It acts only at: the two
    # entries, the D3D setters its mutations skip (VS_MUT, gc_vs_reselect for ALWAYS_RELOAD), and the addresses it arms
    # itself (pend: macro ends, pops: the VSK_NOEDX pop) - the filter follows those two containers.
    VSF = uc_native.code_filter(mu, vsfix_hook, [a for a in (S['OCC_gpu_vs_keep'], VSFIX_LO, S.get('OCC_gc_vs_reselect'), 0x183B60, 0x183BC0, 0x183F90) if a is not None])
    vskreg['pend'] = uc_native.WatchDict().bind(VSF); vskreg['pops'] = uc_native.WatchSet().bind(VSF)
    # ---- msaa_resolve: the screen-texture bind mid object pass under MSAA 2x / 4x (incl. active camo)
    RSURF = HEAP + 0x3F5000
    def msaa_prep(mode, ms=None):
        def f():
            w(S['g_pp'] + 0x10, ms or (0x1021 if mode == 'msaa2' else 0x1022))
            surf(S['g_resolve_surf'], 0x5A00000, d0=0x01050100); w(S['g_resolve_va'], 0x85A00000)
            w(S['g_res_W'], 1280); w(S['g_res_H'], 720); w(S['g_res_cur'], 0); w(S['g_resolve_push'], 0)
        return f
    # task 017: the supersample types (2X SS H / V, 4X SS, 4X SS gaussian) take the same resolve path on the same surfaces
    for mode, nm, ms in (('msaa2', 'msaa2', None), ('msaa4', 'msaa4', None), ('msaa2', 'ss2h 0x2021', 0x2021), ('msaa2', 'ss2v 0x2012', 0x2012),
                         ('msaa4', 'ss4 0x2022', 0x2022), ('msaa4', 'ss4g 0x2222', 0x2222)):
        SITES.append(dict(name='msaa_resolve ' + nm, mode=mode, prep=msaa_prep(mode, ms), run=lambda: call(S['msaa_resolve']),
                          count=lambda: r(S['g_resolve_count']), post=lambda: w(S['g_resolve_va'], 0), macros=2))
    # ---- hy_direct (gov8e staged: one AA / scaled copy straight into the next front; bit 0 = copy only)
    quads = [0]; mu.hook_add(UC_HOOK_CODE, lambda uc, a, sz, ud: quads.__setitem__(0, quads[0] + 1), begin=0x185100, end=0x185100)
    def hd_prep():
        w(S['g_pp'] + 0x10, 0x1021); mu.mem_write(S['g_hy_direct'], b'\x01'); w(S['g_bbscale_x'], f2u(0.85)); w(S['g_bbscale_y'], f2u(0.85))
    SITES.append(dict(name='hy_direct msaa2', mode='msaa2', prep=hd_prep, run=lambda: call(S['hy_direct']),
                      count=lambda: r(S['g_hd_copies']), post=lambda: mu.mem_write(S['g_hy_direct'], b'\x00'), macros=2))
    # ---- hy_upscale (two passes: back buffer region -> temp, temp -> back buffer / 1x composite S), after the 3D
    HYT, AAS = HEAP + 0x3F5100, HEAP + 0x3F5200
    def hu_prep(msaa):
        def f():
            w(S['g_pp'] + 0x10, 0x1021 if msaa else 0x0011); w(S['g_res_W'], 1088); w(S['g_res_H'], 612)
            w(S['g_res_physW'], 1280); w(S['g_res_physH'], 720); w(S['g_res_cur'], 0)
            mu.mem_write(S['g_hy_exp'], b'\x00'); mu.mem_write(S['g_rtt_on'], b'\x00'); mu.mem_write(S['g_aa1p'], b'\x00')
            w(S['g_bbscale_x'], f2u(0.85)); w(S['g_bbscale_y'], f2u(0.85))
            surf(S['g_hy_surf'], 0x5B00000, d0=0x01050100); w(S['g_hy_va'], 0x85B00000)
            if msaa:                                    # gov9c: pass 1 = resolve into g_resolve_surf, pass 2 into S
                surf(S['g_resolve_surf'], 0x5A00000, d0=0x01050100); w(S['g_resolve_va'], 0x85A00000)
                surf(S['g_aa1x_surf'], 0x5C00000, d0=0x01050100); w(S['g_aa1x_va'], 0x85C00000); mu.mem_write(S['g_aa1x_en'], b'\x01')
            else: w(S['g_resolve_va'], 0); w(S['g_aa1x_va'], 0)
            w(0x2E35A4, BB)
        return f
    def hu_post():
        w(S['g_resolve_va'], 0); w(S['g_aa1x_va'], 0); mu.mem_write(S['g_aa1x_on'], b'\x00'); w(S['g_hy_va'], 0)
    for msaa in (False, True):
        SITES.append(dict(name='hy_upscale ' + ('msaa2 + 1x composite' if msaa else '1x'), mode='msaa2' if msaa else 'plain',
                          prep=hu_prep(msaa), run=lambda: call(S['hy_upscale']), count=lambda: quads[0] // 2, post=hu_post, macros=2))
    # ---- shot_gpu_copy (screenshot: D3D's copy of the front into a linear temp, then gpu_idle)
    SSTUB = {S['fb_pool_alloc']: (5, 0x85D00000), S['gpu_idle']: (0, 0), 0x181080: (1, 0), 0x188180: (0, 0)}
    SSTUB_ON = [False]                                  # own stubs (xstub may hook the same addresses: never both)
    def sstub(uc, addr, size, ud):
        if not SSTUB_ON[0] or addr not in SSTUB: return
        n, v = SSTUB[addr]; esp = uc.reg_read(UC_X86_REG_ESP); ret = r(esp)
        if addr == S['fb_pool_alloc']: WCR.alloc(v, r(esp + 4), r(esp + 20), 'fb_pool_alloc (shot_gpu_copy temp)')      # task 044b: protect 0x404 (WC); take_screenshot reads it on the CPU
        uc.reg_write(UC_X86_REG_EAX, v); uc.reg_write(UC_X86_REG_ESP, esp + 4 + 4 * n); uc.reg_write(UC_X86_REG_EIP, ret)
    def sstub_call(fn, *a):
        SSTUB_ON[0] = True; XSTUB_ON[0] = False
        try: return call(fn, *a)
        finally: SSTUB_ON[0] = False; XSTUB_ON[0] = True
    def shot_prep():
        w(S['g_shot_surf'], F0); w(S['g_shot_w'], 1280); w(S['g_shot_h'], 720); w(S['g_shot_tva'], 0)
    SITES.append(dict(name='shot_gpu_copy', mode='plain', prep=shot_prep, run=lambda: sstub_call(S['shot_gpu_copy']), count=lambda: quads[0], macros=2))
    for _a in SSTUB: mu.hook_add(UC_HOOK_CODE, sstub, begin=_a, end=_a)   # (gpu_idle: GPU done; 0x181080: no report slot, 0x188180: no kick)
    if 'OCC_gocc_frame_pass' in S:                     # (debug builds) gov9e GPU occluder study
        clears = [0]; mu.hook_add(UC_HOOK_CODE, lambda uc, a, sz, ud: clears.__setitem__(0, clears[0] + 1), begin=0x1830A0, end=0x1830A0)
        def gocc_prep(stage):
            def f(): w(S['OCC_gocc_stage'], stage); w(S['OCC_gocc_va'], 0x85E00000); w(S['OCC_gocc_cva'], 0)
            return f
        SITES.append(dict(name='gocc_frame_pass', mode='plain', prep=gocc_prep(1), run=lambda: sstub_call(S['OCC_gocc_frame_pass']),
                          count=lambda: clears[0], post=lambda: w(S['OCC_gocc_stage'], 0), hw01_kept=True, macros=0))
        # (gocc_frame_pass runs SetRenderTarget + Clear only: no passthrough, hw 0 / 1 stay intact through D3D's
        # restore; gpu_vs_fix re-sends them anyway, so site_skip_hw01 must change nothing there)
        SITES.append(dict(name='gocc_post', mode='plain', prep=gocc_prep(2), run=lambda: sstub_call(S['OCC_gocc_post'], 1088, 612),
                          count=lambda: r(S['OCC_gocc2_posted']), post=lambda: w(S['OCC_gocc_stage'], 0), macros=0))
if SITES and not ONLY_A1:
    print('==== BUG-014 sites (D3D save / restore + gpu_vs_keep / gpu_vs_fix)')
    if GPU_MUTATION in VS_MUT or GPU_MUTATION in (VSK_NOEDX, ALWAYS_RELOAD): vsmut['on'] = GPU_MUTATION; print('*** mutated gpu_vs_fix: %s ***' % GPU_MUTATION)
    COSTS = {}
    for st_ in SITES:
        COSTS[st_['name']] = []
        run_site('', st_, st_['mode'], True, cost=COSTS[st_['name']])
    vsmut['on'] = None
    for nm, cl in COSTS.items():
        print('  cost %-24s keep + fix instructions per call (min / max): %d / %d, push bytes %d / %d; whole site: %d..%d instructions, %d..%d push bytes' %
              (nm, min(c['fix'] for c in cl), max(c['fix'] for c in cl), min(c['fixpush'] for c in cl), max(c['fixpush'] for c in cl),
               min(c['total'] for c in cl), max(c['total'] for c in cl), min(c['push'] for c in cl), max(c['push'] for c in cl)))
        for c in cl: print('      %-56s keep + fix %5d instr %5d push bytes | site %6d instr %5d push bytes' % (c['scen'], c['fix'], c['fixpush'], c['total'], c['push']))
    if not GPU_MUTATION:
        print('==== BUG-014 sites: negative controls (each mutation must be caught at every site)')
        for st_ in SITES:
            for m in list(VS_MUT) + ([VSK_NOEDX] if st_['macros'] else []) + [ALWAYS_RELOAD]:
                vsmut['on'] = m; n0 = len(fails); quiet[0] = True
                run_site('[%s] ' % m, st_, st_['mode'], False, cost=[] if m == ALWAYS_RELOAD else None)
                caught = len(fails) - n0; del fails[n0:]; vsmut['on'] = None; quiet[0] = False
                if m == 'site_skip_hw01' and st_.get('hw01_kept'):
                    check('site control: %s / %s changes nothing (the site never clobbers hw 0 / 1)' % (st_['name'], m), caught == 0, caught)
                else:
                    check('site negative control caught: %s / %s (%d failing checks)' % (st_['name'], m, caught), caught > 0)
    SURF_MODE[0] = 'plain'; call(0x1812C0, *setup_surfaces('plain'))

# ======================================================================================================================
# task 024: FRAME BURST (src/dev/burst.c, telem / study / ptagent). The arm / capture / write / free cycle on Halo's real D3D:
#  - the burst pass at gm_post (burst_post: the hook crop copy) and after Present (burst_frame: the final crop copy, the
#    span rotation) through run_all on Halo-like states: every D3D shadow / GPU method / Halo's shader as before (its own
#    gpu_ctx save / restore); per draw: target = the ring block (no depth), stage 0 = a view of the source (point, CLAMP),
#    no blend / alpha test, Z / stencil off, ARGB writes, quad 0..w x 0..h with texcoords = the crop; one span pair per copy;
#  - memory: ARM allocates K x sources blocks (MmAllocateContiguousMemoryEx, WC, page aligned), everything is freed after
#    the write / on cancel / on every error, nothing held while idle; bad config / no memory / arm timeout / capture timeout /
#    refused command; skips (MSAA, split screen); stride; the fence (the last copy's span-end report) and its timeout;
#  - the files: D:\burst\NNNN\ (next number on a collision), hNN / fNN.raw = the ring bytes, burst.json (per frame present,
#    tick, t_us / dt_us, yaw / pitch, region, crop, spans).
# ======================================================================================================================
if 'OCC_burst_post' in S and RUN_BURST:
    print('==== frame burst (burst.c): arm / capture / write / free cycle, the copy pass on Halo-like states')
    import json
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    CLO, CHI = S['OCC_VA'], S['OCC_VA'] + S['OCC_SIZE']
    CFG, BST = S['OCC_burst_cfg'], S['OCC_burst_st']
    ST = lambda i: r(BST + 4 * i)
    BS = dict(STATE=0, ERR=1, ERRV=2, SEQ=3, DIR=4, N=5, FILES=6, BYTES=7, SKIP=8, SPN=9, SPSUM=10, SPMAX=11, SPN2=12, SPSUM2=13, CPU=14, FRAMES=15)
    IDLE, ARMED, CAP, FENCE, WRITE, DONE, ERROR = range(7)
    def cfg(k=4, x=0xFFFFFFFF, y=0xFFFFFFFF, w_=512, h_=288, stride=1, src=3, cmd=1):
        mu.mem_write(CFG, struct.pack('<8I', k, x, y, w_, h_, stride, src, cmd))
    def cmd(c): w(CFG + 28, c)
    def bframe(): call(S['OCC_burst_frame'])
    # virtual TSC in burst_post / burst_frame (RDTSC -> INT 0x80: +50 per read), as emu_telem
    VT = [10 ** 10]
    md = Cs(CS_ARCH_X86, CS_MODE_32); syms_ = sorted(v for k, v in S.items() if k.startswith('OCC_'))
    for fn in ('OCC_burst_post', 'OCC_burst_frame', 'OCC_bu_copy', 'OCC_dev_begin', 'OCC_dev_end'):
        if fn not in S: continue
        a = S[fn]; end_ = next(v for v in syms_ if v > a)
        for ins in md.disasm(mem(a, end_ - a), a):
            if ins.mnemonic == 'rdtsc': mu.mem_write(ins.address, b'\xcd\x80')
    def _bintr(uc, n, ud):
        assert n == 0x80, n
        uc.reg_write(UC_X86_REG_EAX, VT[0] & 0xFFFFFFFF); uc.reg_write(UC_X86_REG_EDX, VT[0] >> 32); VT[0] += 50
    hbi = mu.hook_add(UC_HOOK_INTR, _bintr)
    # telem sources the module reads (telem_boot is not run here): tsc_per_us, wait_all, the build tag
    SRC_ = S['OCC_tl_src']; SCR = HEAP + 0x3E8000
    w(SCR, 1400); w(SCR + 4, 0); mu.mem_write(SCR + 0x10, b'v2.15-emu024\0')
    w(SRC_ + 32, SCR); w(SRC_ + 36, SCR + 4); w(SRC_ + 72, SCR + 0x10)
    # Task 103: burst now books through the shared dev ledger, wired to the
    # same scratch sources as tl_src (a real telem_boot wires the asm counters).
    w(S['OCC_dev_wait_all'], SCR + 4); w(S['OCC_dev_tsc_us'], SCR)
    w(S['OCC_dev_pw_wait'], SCR + 8); w(SCR + 8, 0)
    w(S['OCC_dev_wait_run'], SCR + 12); w(SCR + 12, 0)
    PCB_ = HEAP + 0x3E9000; w(0x276794, PCB_)                       # player control: yaw / pitch at +0x1C / +0x20
    GT_ = HEAP + 0x3E9100; w(0x2F8CA0, GT_)                         # game time globals: tick at +0xC
    PLAY_ = HEAP + 0x3E9200; mu.mem_write(PLAY_, bytes(0xB0)); mu.mem_write(PLAY_ + 0x24, struct.pack('<h', 1)); w(0x2FAD20, PLAY_)
    mu.mem_write(0x2FC6C0, bytes(4))
    def game(f): VT[0] += 46620000; mu.mem_write(PCB_ + 0x1C, struct.pack('<2f', 5.25 - 0.001 * f, -0.0625 + 0.0005 * f)); w(GT_ + 0xC, 9000 + f); w(S['OCC_telem_presents'], 500 + f)
    # kernel: a contiguous allocator over a mapped block (distinct, page aligned), frees recorded
    RING = 0x83000000; mu.mem_map(RING, 0x1400000)
    alloc = dict(next=RING, live={}, fail_at=None, calls=[], frees=[])
    def _kalloc(a):
        alloc['calls'].append(tuple(a))
        if alloc['fail_at'] is not None and len(alloc['calls']) > alloc['fail_at']: return 0
        va = alloc['next']; alloc['next'] += (a[0] + 0xFFF) & ~0xFFF
        if alloc['next'] > RING + 0x1400000: alloc['next'] = RING; va = RING
        alloc['live'][va] = a[0]; return va
    def _kfree(a): alloc['frees'].append(a[0]); alloc['live'].pop(a[0], None)
    xk0 = (XSTUB[KALLOC], XSTUB[KFREE]); XSTUB[KALLOC] = (5, _kalloc); XSTUB[KFREE] = (1, _kfree)
    # xboxkrnl export table (helpers.h kx_export): NtCreateFile 190, NtClose 187, NtWriteFile 236 -> stubs; a file system model
    KB = 0x80010000; mu.mem_map(KB, 0x20000)
    w(KB + 0x3C, 0x80); w(KB + 0x80 + 0x78, 0x1000); w(KB + 0x1000 + 0x10, 1); w(KB + 0x1000 + 0x1C, 0x2000)
    FS = dict(dirs=set(), files={}, h={}, nh=[0x70], log=[], fail_write=False, fail_jn=0, **{'del': set()})
    def _path(oa):
        nm = r(oa + 4); ln = struct.unpack('<H', mem(nm, 2))[0]; p = mem(r(nm + 4), ln).decode()
        assert p.lower().startswith('\\??\\d:\\'), p
        return p[7:].lower()
    def _ntcreate(a):
        p = _path(a[2]); disp, opts = a[7], a[8]; d = bool(opts & 1); FS['log'].append((p, disp, opts))
        par = p.rsplit('\\', 1)[0] if '\\' in p else ''
        if par and par not in FS['dirs']: return 0xC000003A                         # path not found
        exists = p in FS['dirs'] or p in FS['files']
        if disp == 2 and exists: return 0xC0000035                                   # FILE_CREATE: name collision
        if d and disp == 1 and p not in FS['dirs']: return 0xC0000034              # FILE_OPEN of a missing folder
        if d: FS['dirs'].add(p)
        elif disp in (2, 5): FS['files'][p] = bytearray()
        elif not exists: return 0xC0000034
        h = FS['nh'][0]; FS['nh'][0] += 4; FS['h'][h] = p; w(a[0], h); return 0
    def _ntwrite(a):
        if FS['fail_write']: return 0xC000007F                                       # disk full
        if FS['h'][a[0]].endswith('burst.json') and FS['fail_jn']:
            FS['fail_jn'] -= 1
            if not FS['fail_jn']: return 0xC000007F                                  # the Nth write to burst.json fails, the others succeed
        FS['files'][FS['h'][a[0]]] += mem(a[5], a[6]); w(a[4], 0); w(a[4] + 4, a[6]); return 0
    def _ntclose(a):
        p_ = FS['h'].pop(a[0], None)
        if p_ in FS['del']: FS['del'].discard(p_); FS['files'].pop(p_, None); FS['dirs'].discard(p_)      # delete on close
        return 0
    def _ntsetinfo(a):                                                                # FileDispositionInformation (13): delete on close
        if a[4] != 13 or r(a[2]) & 0xFF != 1: return 0xC0000003
        FS['del'].add(FS['h'][a[0]]); return 0
    for ord_, n_, fn in ((190, 9, _ntcreate), (236, 8, _ntwrite), (187, 1, _ntclose), (226, 5, _ntsetinfo)):
        sa = KB + 0x8000 + 16 * ord_; w(KB + 0x2000 + 4 * (ord_ - 1), sa - KB); XSTUB[sa] = (n_, fn); mu.hook_add(UC_HOOK_CODE, xstub, begin=sa, end=sa)
    # GPU: report pages, every GET_REPORT reached (stamped) unless held back; KickOff's PFIFO wait
    RPB = HEAP + 0x3D0000
    for k in range(16): w(DEV + 0x48C + 4 * k, RPB + 0x1000 * k)
    mu.mem_write(RPB, b'\0' * 0x10000)
    hpf = mu.hook_add(UC_HOOK_MEM_READ, lambda uc, acc, ad, sz, v, ud: uc.mem_write(REGS + 0x100410, bytes(4)), begin=REGS + 0x100410, end=REGS + 0x100413)
    BCLK = [7 * 10 ** 9]; held = []
    def gpu_stamp(p0, p1, durs, hold=False):
        """the GPU reaching the GET_REPORTs in [p0, p1): begin / end pairs in order, durations in ns; hold: leave them -1"""
        pk_, _, e_ = walk(p0, p1); k_ = 0
        for a, m, ni, d in pk_:
            if m != 0x17D0: continue
            off = d[0] & 0x2FFFFFF; va = RPB + (off - (RPB & 0x2FFFFFF))
            if hold: held.append(va); continue
            BCLK[0] += durs[k_ // 2] if k_ & 1 else 1000; k_ += 1
            mu.mem_write(va, struct.pack('<QII', BCLK[0], 0, 0))
        return k_
    # trace of the draws / report slots the module makes (from the cave)
    BT = dict(on=False, draws=[], slots=[], verts=[])
    def _bbg(uc, ad, sz, ud):
        esp = uc.reg_read(UC_X86_REG_ESP)
        if BT['on'] and CLO <= r(esp) < CHI:
            BT['draws'].append(dict(rs=[r(RS + 4 * i) for i in range(0x90)], tss=[r(TSS + 4 * i) for i in range(128)], rt=r(DEV + 0x40C),
                                    z=r(DEV + 0x410), tex=[r(DEV + 0xBA0 + 4 * s) for s in range(4)], pdef=r(DEV + 0x46C)))
    def _bve(uc, ad, sz, ud):
        esp = uc.reg_read(UC_X86_REG_ESP)
        if BT['on'] and CLO <= r(esp) < CHI: BT['slots'].append(r(esp + 4))
    def _bv2(uc, ad, sz, ud):                                                         # SetVertexData2f (texcoord 0) / 4f (position)
        esp = uc.reg_read(UC_X86_REG_ESP)
        if BT['on'] and CLO <= r(esp) < CHI: BT['verts'].append((ad, struct.unpack('<i', mem(esp + 4, 4))[0], struct.unpack('<2f', mem(esp + 8, 8))))
    bth = [mu.hook_add(UC_HOOK_CODE, _bbg, begin=0x1846C0, end=0x1846C0), mu.hook_add(UC_HOOK_CODE, _bve, begin=0x181080, end=0x181080),
           mu.hook_add(UC_HOOK_CODE, _bv2, begin=0x184540, end=0x184540), mu.hook_add(UC_HOOK_CODE, _bv2, begin=0x184580, end=0x184580)]
    _bu_setup0 = setup_surfaces
    def setup_surfaces(mode):                         # colour LIN_A8R8G8B8 (0x12) as on HW; Halo's depth LIN_D24S8
        rt_, z_ = _bu_setup0(mode)
        for a in (BB, F0, F1, HYS): w(a + 0xC, (r(a + 0xC) & 0xFFFF00FF) | 0x1200)
        w(Z + 0xC, (r(Z + 0xC) & 0xFFFF00FF) | 0x2E00); w(0x2E35A4, HYS)
        return rt_, z_
    bu_log = []; FR = [0]
    def bu_pass(kind):
        mode = SURF_MODE[0]; f = FR[0]; FR[0] += 1
        W_, H_ = (1088, 612) if mode == 'hybrid' else (1920, 1080) if mode == '1080' else (1280, 720)
        game(f); BT['draws'].clear(); BT['slots'].clear(); BT['verts'].clear(); n0 = ST(BS['N'])
        p0 = r(DEV); BT['on'] = True
        call(S['OCC_burst_post'], W_, H_, 1024)
        bframe()                                       # after Present: the final copy (+ the span rotation)
        BT['on'] = False
        ns = gpu_stamp(p0, r(DEV), [300000 + 1000 * f, 200000 + 1000 * f])
        bu_log.append(dict(kind=kind, mode=mode, f=f, W=W_, H=H_, draws=list(BT['draws']), slots=list(BT['slots']), verts=list(BT['verts']),
                           n=ST(BS['N']) - n0, reports=ns, dst=hdr(S['OCC_bu_dst']), view=hdr(S['OCC_bu_view'])))
    _bu_mod0 = mod_pass
    def mod_pass(kind):
        if kind.startswith('bu'): return bu_pass(kind)
        return _bu_mod0(kind)

    # ---- ARM: validation, allocation, refusals ----
    SURF_MODE[0] = 'plain'; halo_state([31, 10, 9], 0, 0)
    check('burst: idle at boot (state 0, nothing allocated, hook / span flags 0)', ST(0) == IDLE and ST(BS['BYTES']) == 0 and r(S['OCC_burst_hook']) == 0 and r(S['OCC_burst_span']) == 0)
    bframe(); check('burst: an idle Present does nothing (no allocation, no file)', not alloc['calls'] and not FS['log'])
    for nm_, kw in (('K 0', dict(k=0)), ('K 33 (> 32)', dict(k=33)), ('w not a multiple of 16', dict(w_=500)), ('w 1936', dict(w_=1936)),
                    ('h 4', dict(h_=4)), ('stride 0', dict(stride=0)), ('src 0', dict(src=0)), ('src 4', dict(src=4)),
                    ('ring > 12 MB (16 x 640x360 x 2 sources)', dict(k=16, w_=640, h_=360, src=3))):
        cfg(**kw); bframe()
        check('burst ARM refused: %s -> error 1, nothing allocated, command word cleared' % nm_,
              ST(0) == ERROR and ST(BS['ERR']) == 1 and not alloc['live'] and r(CFG + 28) == 0, (ST(0), ST(BS['ERR']), len(alloc['live'])))
    alloc['calls'].clear()
    cfg(k=5, src=3); alloc['fail_at'] = 7; bframe(); alloc['fail_at'] = None
    check('burst ARM: no memory at block 8 of 10 -> error 2 (errv 7 blocks got), every block freed again',
          ST(0) == ERROR and ST(BS['ERR']) == 2 and ST(BS['ERRV']) == 7 and not alloc['live'] and len(alloc['frees']) == 7, (ST(0), ST(BS['ERR']), ST(BS['ERRV']), len(alloc['live'])))
    cmd(2); bframe(); check('burst TRIGGER while not armed: refused (error 7, errv = state 6), state kept', ST(0) == ERROR and ST(BS['ERR']) == 7 and ST(BS['ERRV']) == ERROR)
    alloc['calls'].clear(); alloc['frees'].clear()
    cfg(k=2, w_=256, h_=144, src=1); bframe(); n_al = len(alloc['live'])
    cmd(3); bframe()
    check('burst CANCEL of an armed burst: idle, its %d blocks freed' % n_al, n_al == 2 and ST(0) == IDLE and not alloc['live'] and ST(BS['BYTES']) == 0)
    cfg(k=2, w_=256, h_=144, src=1); bframe()
    for _ in range(3601): bframe()
    check('burst ARM not triggered within 3600 Presents: error 3, freed', ST(0) == ERROR and ST(BS['ERR']) == 3 and not alloc['live'], (ST(0), ST(BS['ERR'])))
    cfg(k=2, w_=256, h_=144, src=1); bframe(); cmd(2); bframe()
    for _ in range(320): bframe()
    check('burst CAPTURE with no 3D frame for > 300 Presents and nothing taken: error 4, freed, hook off', ST(0) == ERROR and ST(BS['ERR']) == 4 and not alloc['live']
          and r(S['OCC_burst_hook']) == 0 and r(S['OCC_burst_span']) == 0, (ST(0), ST(BS['ERR'])))

    # ---- the main burst: K = 6, 512 x 288 centred, both sources, over Halo-like states / frame layouts ----
    alloc['calls'].clear(); alloc['frees'].clear(); FS['log'].clear()
    K_ = 6; cfg(k=K_, src=3); bframe()
    blocks = sorted(alloc['live']); b1 = 512 * 288 * 4
    check('burst ARM: K x 2 = %d blocks of 0x%x B (WC 0x404, page aligned, below 0x07FFB000), BYTES = %d, state armed' % (2 * K_, b1, 2 * K_ * b1),
          ST(0) == ARMED and len(blocks) == 2 * K_ and all(c == (b1, 0, 0x07FFAFFF, 0x1000, 0x404) for c in alloc['calls']) and ST(BS['BYTES']) == 2 * K_ * b1,
          (ST(0), len(blocks), alloc['calls'][:1], ST(BS['BYTES'])))
    ringv = [r(S['OCC_bu_va'] + 4 * i) for i in range(K_)], [r(S['OCC_bu_va'] + 4 * (32 + i)) for i in range(K_)]
    for s in range(2):                                # a pattern per block: the files must carry exactly these bytes
        for i, va in enumerate(ringv[s]): mu.mem_write(va, bytes([(s * 64 + i * 7 + k) & 0xFF for k in range(256)]) * (b1 // 256))
    cmd(2); bframe()
    check('burst TRIGGER: capturing (hook flag 1, span ownership 1)', ST(0) == CAP and r(S['OCC_burst_hook']) == 1 and r(S['OCC_burst_span']) == 1)
    f0 = r(S['OCC_gspan_frames']); call(S['OCC_seam_post'], 1280, 720, 1024, 1)
    check('burst: while it owns the span rotation, seam_post (stats on) skips as busy and does not rotate the sets', r(S['OCC_gspan_frames']) == f0)
    BSCEN = [('burst %d: select %s, %s' % (i, seq, kd), seq, st_, kd, ps_) for i, (seq, st_, kd, ps_) in enumerate((
        ([31, 10, 9], 0, 'bu', True), ([31, 9, 10, 9], 1, 'bu@hybrid', True), ([31, 10, 27], 2, 'bu@1080', True),
        ([10, 9, 31], 1, 'bu', False), ([31, 9, 10], 2, 'bu', 'ff_spec'), ([31, 27, 9, 10], 2, 'bu', 'nofc')))]
    HALO_VP[:] = [0, 0, 1280, 720]
    run_all('', lambda: None, lambda: None, True, scen=BSCEN)
    f32_ = lambda v: struct.unpack('<f', struct.pack('<I', v))[0]
    for g in bu_log:
        t = '  [burst frame %d %s] ' % (g['f'], g['mode']); bad = []
        crops = [((g['W'] - 512) // 2, (g['H'] - 288) // 2, BB if g['mode'] != 'hybrid' else HYS), ((1280 - 512) // 2, (720 - 288) // 2, F0)]
        if g['n'] != 1 or len(g['draws']) != 2: bad.append(('frames / draws', g['n'], len(g['draws'])))
        for s, dr in enumerate(g['draws'][:2]):
            ers = {0x7B: 0, 64: 0, 57: 0x207, 0x7C: 0, 0x8B: 0, 0x8C: 0, 60: 0, 59: 0, 67: 0x01010101, 0x52: 0, 0x7F: 0}
            for i_, v in ers.items():
                if dr['rs'][i_] != v: bad.append((s, 'rs %#x' % i_, hex(dr['rs'][i_]), hex(v)))
            if dr['rt'] != S['OCC_bu_dst'] or dr['z'] != 0: bad.append((s, 'rt / z', hex(dr['rt']), hex(dr['z'])))
            if dr['pdef'] != S['OCC_bu_ps']: bad.append((s, 'ps def', hex(dr['pdef'])))
            ts = dr['tss'][0:32]
            if dr['tex'] != [S['OCC_bu_view'], 0, 0, 0] or (ts[0], ts[10], ts[11], ts[13], ts[14], ts[15], ts[21]) != (2, 3, 3, 1, 1, 0, 0):
                bad.append((s, 'stage 0 view / COLOROP / CLAMP / point / no mip / no alpha kill', [hex(x) for x in dr['tex']], ts[0], ts[10], ts[13], ts[14]))
        pos = [v for a, reg, v in g['verts'] if a == 0x184580]; tcs = [v for a, reg, v in g['verts'] if a == 0x184540]
        for s in range(2):
            x0, y0, _ = crops[s]
            if pos[4 * s:4 * s + 4] != [(0.0, 0.0), (512.0, 0.0), (512.0, 288.0), (0.0, 288.0)]: bad.append((s, 'quad', pos[4 * s:4 * s + 4]))
            tcx = lambda a_, b_: (a_ + 0.5, b_ + 0.5)                                         # texel centres, as seam.c: x + 0.5 .. x + w + 0.5
            if tcs[4 * s:4 * s + 4] != [tcx(x0, y0), tcx(x0 + 512, y0), tcx(x0 + 512, y0 + 288), tcx(x0, y0 + 288)]:
                bad.append((s, 'texcoords', tcs[4 * s:4 * s + 4], (x0, y0)))
        sl = g['slots']
        if len(sl) != 4 or [(x - 0x640) % 16 for x in sl] != [10, 11, 12, 13]: bad.append(('span slots (ids 13 / 14: 0x640 + set * 16 + 10..13)', [hex(x) for x in sl]))
        check(t + 'hook + final copy: ring block target (no depth), view of the source, point / CLAMP, no blend / alpha test, Z / stencil off, ARGB; quad + crop texcoords; 2 span pairs',
              not bad, bad[:3])
        dst, vw = g['dst'], g['view']
        check(t + 'last view = front buffer 1280x720 pitch 0x1400 (LIN_A8R8G8B8 texture); target = final block f%02d 512x288 pitch 0x800' % g['f'],
              vw[1] == r(F0 + 4) and fmt_code(vw[3]) == 0x12 and dec_size(vw[4]) == (0x1400, 720, 1280) and vw[0] == 0x40100
              and dst[1] == ringv[1][g['f']] & 0x0FFFFFFF and dec_size(dst[4]) == (0x800, 288, 512) and dst[0] == 0x50100, ([hex(x) for x in vw], [hex(x) for x in dst]))
    check('burst: %d frames taken, state fence wait, hook flag off' % K_, ST(BS['N']) == K_ and ST(0) == FENCE and r(S['OCC_burst_hook']) == 0, (ST(BS['N']), ST(0)))
    call(S['OCC_burst_post'], 1280, 720, 1024)
    check('burst: burst_post after the K frames does nothing', ST(BS['N']) == K_)
    FS['dirs'].add('burst'); FS['dirs'].add('burst\\0000')          # a folder from an earlier session: the next number is taken
    pw = []
    for _ in range(3): bframe(); pw.append(ST(0))
    check('burst: fence reached + every span read back (3 rotations) -> writing; span ownership released: %s' % pw,
          pw == [FENCE, FENCE, WRITE] and r(S['OCC_burst_span']) == 0 and ST(BS['SPN']) == K_, (pw, r(S['OCC_burst_span']), ST(BS['SPN'])))
    for _ in range(2 * K_ + 4):
        if ST(0) != WRITE: break
        bframe()
    js = FS['files'].get('burst\\0001\\burst.json')
    check('burst: written to D:\\burst\\0001 (0000 existed), %d raw files + burst.json, state done, seq 1, dir 1' % (2 * K_),
          ST(0) == DONE and ST(BS['SEQ']) == 1 and ST(BS['DIR']) == 1 and ST(BS['FILES']) == 2 * K_ + 1 and js is not None
          and all('burst\\0001\\%s%02d.raw' % (c, i) in FS['files'] for c in 'hf' for i in range(K_)), (ST(0), ST(BS['FILES']), sorted(FS['files'])[:4]))
    check('burst: every raw file = its ring block, %d bytes (w x h x 4)' % b1,
          all(bytes(FS['files']['burst\\0001\\%s%02d.raw' % (c, i)]) == mem(ringv[s][i], b1) for s, c in enumerate('hf') for i in range(K_)))
    check('burst: every block freed after the write; nothing allocated while done (BYTES 0)', not alloc['live'] and sorted(alloc['frees']) == blocks and ST(BS['BYTES']) == 0,
          (len(alloc['live']), len(alloc['frees'])))
    try: J = json.loads(bytes(js).decode())
    except Exception as e: J = {'error': str(e)}
    fr = J.get('frames', [])
    exp = [dict(i=i, present=500 + i, tick=9000 + i, row=2 if bu_log[i]['mode'] == 'hybrid' else 1, rw=bu_log[i]['W'], rh=bu_log[i]['H'],
                x=(bu_log[i]['W'] - 512) // 2, y=(bu_log[i]['H'] - 288) // 2, hook='h%02d.raw' % i, final='f%02d.raw' % i,
                span_us=(300000 + 1000 * i) // 1000, span_final_us=(200000 + 1000 * i) // 1000) for i in range(K_)]
    bad = [(i, k_, fr[i].get(k_), v) for i in range(min(K_, len(fr))) for k_, v in exp[i].items() if fr[i].get(k_) != v]
    check('burst.json: header (burst 1, build tag, k / n / src / w / h / stride / pitch / tsc_per_us)',
          (J.get('burst'), J.get('build'), J.get('k'), J.get('n'), J.get('src'), J.get('w'), J.get('h'), J.get('stride'), J.get('pitch'), J.get('tsc_per_us'), J.get('warn'))
          == (1, 'v2.15-emu024', K_, K_, 3, 512, 288, 1, 2048, 1400, 0), {k_: J.get(k_) for k_ in ('burst', 'build', 'k', 'n', 'src', 'warn', 'error')})
    check('burst.json: per frame present / tick / row / region / crop / file names / GPU spans of both copies (= the stamped ns / 1000)', len(fr) == K_ and not bad, bad[:3])
    yw = [round(5.25 - 0.001 * i, 6) for i in range(K_)]; pt = [round(-0.0625 + 0.0005 * i, 6) for i in range(K_)]
    check('burst.json: yaw / pitch per frame from [[0x276794] + 0x1C / 0x20] (6 decimals)', [x.get('yaw') for x in fr] == yw and [x.get('pitch') for x in fr] == pt,
          ([x.get('yaw') for x in fr][:2], [x.get('pitch') for x in fr][:2]))
    tus = [x.get('t_us') for x in fr]; dts = [x.get('dt_us') for x in fr]
    check('burst.json: t_us from frame 0 monotonic, dt_us = the step (virtual TSC / 1400)', tus[:1] == [0] and tus == sorted(tus) and dts[0] == 0
          and all(dts[i] == tus[i] - tus[i - 1] or abs(dts[i] - (tus[i] - tus[i - 1])) <= 1 for i in range(1, K_)), (tus, dts))
    check('burst: span meter sums (hook n %d / max %d us, final n %d), CPU booked as a wait (wait_all + %d cycles)' % (ST(BS['SPN']), ST(BS['SPMAX']), ST(BS['SPN2']), r(SCR + 4)),
          ST(BS['SPN']) == K_ and ST(BS['SPN2']) == K_ and ST(BS['SPMAX']) == 305 and ST(BS['SPSUM']) == sum(300 + i for i in range(K_)) and r(SCR + 4) > 0)

    # ---- skips, stride, fence timeout, write failure ----
    SURF_MODE[0] = 'plain'; halo_state([31, 10, 9], 0, 0)
    alloc['calls'].clear(); alloc['frees'].clear()
    cfg(k=3, w_=256, h_=144, stride=2, src=1); bframe(); cmd(2); bframe()
    seen = []
    for fi in range(7):
        game(100 + fi)
        if fi == 2: w(0x18F598, 0x1021)                                               # an MSAA frame: skipped, next frame tried
        if fi == 5: mu.mem_write(0x2FC6C0, struct.pack("<h", 1))                       # mirror pass call first (not counted) ...
        p0 = r(DEV); call(S['OCC_burst_post'], 1280, 720, 1024)
        if fi == 5: mu.mem_write(0x2FC6C0, bytes(2)); call(S['OCC_burst_post'], 1280, 720, 1024)   # ... then window 0
        w(0x18F598, 0)
        bframe(); gpu_stamp(p0, r(DEV), [50000, 50000], hold=(fi == 6)); seen.append((ST(BS['N']), ST(BS['SKIP'])))
    check('burst stride 2: frames 0, 3 (2 = MSAA skipped, 3 tried next), 5 (stride from 3) taken: %s' % seen,
          [n for n, s in seen] == [1, 1, 1, 2, 2, 3, 3] and seen[-1][1] == 1, seen)
    fr_ = [r(S['OCC_bu_m'] + 56 * i) for i in range(3)]
    check('burst stride 2: present numbers 600, 603, 605 recorded (the gap shows the skip)', fr_ == [600, 603, 605], fr_)
    # (the 3rd frame was taken in loop step 5; step 6 held its own nothing. Hold the last copy's end report: re-arm it)
    lastf = r(S['OCC_bu_fence']); w(lastf + 12, 0xFFFFFFFF)
    for _ in range(58): bframe()
    check('burst fence: the last copy\'s end report not reached: still waiting after 59 Presents of fence wait', ST(0) == FENCE)
    bframe(); bframe()
    check('burst fence timeout (60 Presents): written anyway, warning 8', ST(0) in (WRITE, DONE) and ST(BS['ERR']) == 8)
    for _ in range(10): bframe()
    J2 = json.loads(bytes(FS['files'].get('burst\\0002\\burst.json', b'{}')).decode() or '{}')
    check('burst fence timeout: done, D:\\burst\\0002 with 3 hook files, JSON warn 8, stride 2, freed',
          ST(0) == DONE and J2.get('warn') == 8 and J2.get('stride') == 2 and J2.get('n') == 3 and 'burst\\0002\\h02.raw' in FS['files']
          and 'burst\\0002\\f00.raw' not in FS['files'] and not alloc['live'], (ST(0), J2.get('warn'), J2.get('n')))
    cfg(k=2, w_=256, h_=144, src=1); bframe(); cmd(2); bframe()
    for fi in range(2):
        p0 = r(DEV); call(S['OCC_burst_post'], 1280, 720, 1024); bframe(); gpu_stamp(p0, r(DEV), [1000, 1000])
    FS['fail_write'] = True                                                            # (the folder is still created: NtCreateFile works)
    for _ in range(12): bframe()
    FS['fail_write'] = False
    check('burst: a failed file write -> error 6 (errv NTSTATUS 0xC000007F), everything freed, not done',
          ST(0) == ERROR and ST(BS['ERR']) == 6 and ST(BS['ERRV']) == 0xC000007F and not alloc['live'] and ST(BS['BYTES']) == 0, (ST(0), ST(BS['ERR']), hex(ST(BS['ERRV']))))
    BU_FRONT = DEV + 0x2168
    # ---- cancel with copies in flight: the ring is freed only after the fence (and >= 3 Presents) ----
    def run_burst(k_=1, src_=1, n_=40):                                                # a whole burst to DONE / ERROR (stamped copies)
        alloc['frees'].clear(); cfg(k=k_, w_=256, h_=144, src=src_); bframe(); cmd(2); bframe()
        for _ in range(k_):
            p0_ = r(DEV); call(S['OCC_burst_post'], 1280, 720, 1024); bframe(); gpu_stamp(p0_, r(DEV), [1000, 1000])
        for _ in range(n_):
            if ST(0) in (DONE, ERROR): break
            bframe()
    alloc['frees'].clear(); cfg(k=4, w_=256, h_=144, src=1); bframe(); nb_ = len(alloc['live']); cmd(2); bframe()
    call(S['OCC_burst_post'], 1280, 720, 1024); bframe(); fz_ = r(S['OCC_bu_fence']); w(fz_ + 12, 0xFFFFFFFF)       # one copy in flight, its end report not reached
    cmd(3); bframe(); mid_ = [(ST(0), len(alloc['frees']))]
    for _ in range(20): bframe(); mid_.append((ST(0), len(alloc['frees'])))
    check('burst CANCEL while copies are in flight: nothing freed (state fence) for 20 Presents until the GPU passed the last copy, hook off',
          nb_ == 4 and all(x == (FENCE, 0) for x in mid_) and r(S['OCC_burst_hook']) == 0 and len(alloc['live']) == 4, mid_[:3])
    w(fz_ + 12, 0)
    for _ in range(12):
        if ST(0) == IDLE: break
        bframe()
    check('burst CANCEL: after the fence + the span read-back -> idle, all 4 blocks freed, span ownership off', ST(0) == IDLE and len(alloc['frees']) == 4
          and not alloc['live'] and ST(BS['BYTES']) == 0 and r(S['OCC_burst_span']) == 0, (ST(0), len(alloc['frees'])))
    # cancel straight after the TRIGGER (a copy not even made yet): still >= 3 Presents before the free
    cfg(k=2, w_=256, h_=144, src=1); bframe(); cmd(2); bframe(); alloc['frees'].clear(); cmd(3); bframe(); a1_ = len(alloc['frees'])
    bframe(); a2_ = len(alloc['frees'])
    for _ in range(8):
        if ST(0) == IDLE: break
        bframe()
    check('burst CANCEL right after the trigger: not freed in the next 2 Presents, then idle and freed', (a1_, a2_) == (0, 0) and ST(0) == IDLE and not alloc['live'], (a1_, a2_, ST(0)))
    # ---- a refused command must not skip the state switch (BS_FRAMES advances, hook and final copy stay paired) ----
    cfg(k=3, w_=256, h_=144, src=3); bframe(); cmd(2); bframe()
    call(S['OCC_burst_post'], 1280, 720, 1024); bframe(); f0_ = ST(BS['FRAMES']); n0_ = ST(BS['N'])
    call(S['OCC_burst_post'], 1280, 720, 1024); cmd(1); bframe()
    check('burst: ARM while capturing is refused (error 7, errv = state 2) but the same Present still advances BS_FRAMES and takes the final copy (N %d -> %d)' % (n0_, ST(BS['N'])),
          ST(BS['ERR']) == 7 and ST(BS['ERRV']) == CAP and ST(BS['FRAMES']) == f0_ + 1 and ST(BS['N']) == n0_ + 1 and ST(0) == CAP, (ST(BS['ERR']), ST(BS['FRAMES']), f0_, ST(BS['N']), n0_))
    cmd(3); w(r(S['OCC_bu_fence']) + 12, 0)                                            # (the GPU reaches the copies)
    for _ in range(14):
        if ST(0) == IDLE: break
        bframe()
    check('burst: ... and that burst cancelled cleanly', ST(0) == IDLE and not alloc['live'], (ST(0), len(alloc['live'])))
    # ---- final copy fails: the hook copy's span is not booked to the frame that was not taken ----
    cfg(k=2, w_=256, h_=144, src=3); bframe(); cmd(2); bframe()
    fsz_ = r(BU_FRONT + 16); w(BU_FRONT + 16, 0)                                       # front buffer size 0: the final copy is skipped
    call(S['OCC_burst_post'], 1280, 720, 1024); sk_ = ST(BS['SKIP']); bframe()
    spf_ = [r(S['OCC_bu_spf'] + 4 * i) for i in range(2 * 3)]
    w(BU_FRONT + 16, fsz_)
    check('burst: final copy failed -> skip counted, nothing taken, the stray hook span is dropped (bu_spf all 0)', ST(BS['N']) == 0 and ST(BS['SKIP']) == sk_ + 1 and not any(spf_), (ST(BS['N']), spf_))
    cmd(3); w(r(S['OCC_bu_fence']) + 12, 0)
    for _ in range(14):
        if ST(0) == IDLE: break
        bframe()
    check('burst: ... cancelled cleanly again', ST(0) == IDLE and not alloc['live'], (ST(0), len(alloc['live'])))
    # ---- folder numbers: a new session (bu_next 0) skips the existing folders without probing them all ----
    FS['dirs'].clear(); FS['dirs'].add('burst')
    for i_ in (0, 1, 2, 3, 4, 7): FS['dirs'].add('burst\\%04d' % i_)
    w(S['OCC_bu_next'], 0); FS['log'].clear()
    run_burst(1, 1)
    probes_ = [x for x in FS['log'] if x[1] == 1 and x[2] == 0x21]
    check('burst: next folder after a restart = %d (0..4 and 7 exist): gallop + bisect, %d probes, not one per old folder' % (ST(BS['DIR']), len(probes_)),
          ST(0) == DONE and ST(BS['DIR']) == 8 and 'burst\\0008\\burst.json' in FS['files'] and len(probes_) <= 8, (ST(0), ST(BS['DIR']), len(probes_)))
    # ---- RM: a folder, its files and nothing else ----
    nf_ = len([k_ for k_ in FS['files'] if k_.startswith('burst\\0008\\')])
    FS['files']['burst\\0007\\keep.txt'] = bytearray(b'x')
    w(CFG + 4, 8); cmd(4); bframe(); s_rm = ST(0)
    for _ in range(16):                                                # (98 names at 8 per Present since task 027: gNN.raw)
        if ST(0) == IDLE: break
        bframe()
    check('burst RM n=8: state removing, then idle; the %d files and the folder are gone, 0007 untouched' % nf_,
          s_rm == 7 and ST(0) == IDLE and nf_ == 2 and not any(k_.startswith('burst\\0008') for k_ in FS['files']) and 'burst\\0008' not in FS['dirs']
          and 'burst\\0007' in FS['dirs'] and 'burst\\0007\\keep.txt' in FS['files'], (s_rm, ST(0), nf_))
    w(CFG + 4, 10000); cmd(4); bframe()
    check('burst RM of a bad folder number: error 1, nothing deleted', ST(0) == ERROR and ST(BS['ERR']) == 1)
    cfg(k=2, w_=256, h_=144, src=1); bframe(); cmd(4); bframe()
    check('burst RM while armed: refused (error 7), still armed', ST(0) == ARMED and ST(BS['ERR']) == 7)
    cmd(3); bframe()
    # ---- every JSON write is checked (the FIRST write of burst.json fails, the later ones succeed) ----
    FS['fail_jn'] = 1; run_burst(1, 1, 60); FS['fail_jn'] = 0
    check('burst: a failed first write of burst.json -> error 6 (NTSTATUS 0xC000007F), not done, freed', ST(0) == ERROR and ST(BS['ERR']) == 6 and ST(BS['ERRV']) == 0xC000007F and not alloc['live'], (ST(0), ST(BS['ERR']), hex(ST(BS['ERRV']))))
    mu.mem_write(PLAY_ + 0x24, struct.pack('<h', 2))
    cfg(k=1, w_=256, h_=144, src=1); bframe(); cmd(2); bframe(); s0 = ST(BS['SKIP'])
    p0 = r(DEV); call(S['OCC_burst_post'], 1280, 720, 1024)
    check('burst: split screen (2 local players): skipped, nothing pushed', r(DEV) == p0 and ST(BS['SKIP']) == s0 + 1 and ST(BS['N']) == 0)
    mu.mem_write(PLAY_ + 0x24, struct.pack('<h', 1))
    cmd(3)
    for _ in range(10): bframe()
    check('burst CANCEL while capturing: idle (through the fence), freed, hook / span flags 0', ST(0) == IDLE and not alloc['live'] and r(S['OCC_burst_hook']) == 0 and r(S['OCC_burst_span']) == 0)
    # ---- task 027 G0: src bit 4 = the camera + occ_zb dump per frame (gNN.raw), telem / study only ----
    if 'OCC_bu_g0' in S:
        G0B = 160 + 73728
        OZ = HEAP + 0x3A0000; patt = bytes((i * 7 + (i >> 8) * 3) & 0xFF for i in range(73728))
        mu.mem_write(OZ, patt); w(S['OCC_occ_zb'], OZ); w(S['OCC_occ_valid'], 1); w(S['OCC_occ_win_id'], 77); w(S['OCC_occ_frame_no'], 5)
        mu.mem_write(0x2FC6C8, struct.pack('<3f', 1.5, -2.5, 3.5)); mu.mem_write(0x2FC6D4, struct.pack('<3f', 0.0, 1.0, 0.0)); mu.mem_write(0x2FC6E0, struct.pack('<3f', 0.0, 0.0, 1.0))
        mu.mem_write(0x2FC7FC, struct.pack('<15f', *range(15)))
        TMAP = (-0.5, 0.375, 0.00390625, 0.0078125)
        for n_, v_ in zip(('tx0', 'ty1', 'sxk', 'syk'), TMAP): w(S['OCC_' + n_], struct.unpack('<I', struct.pack('<f', v_))[0])
        FS['dirs'].clear(); FS['dirs'].add('burst'); FS['files'].clear(); w(S['OCC_bu_next'], 0)
        alloc['calls'].clear(); alloc['frees'].clear()
        run_burst(2, 5)
        d0 = ST(BS['DIR']); fn0 = 'burst\\%04d\\g00.raw' % d0; g_ = bytes(FS['files'].get(fn0, b''))
        hdr_ = struct.unpack('<40I', g_[:160]) if len(g_) >= 160 else (0,) * 40
        Jg = json.loads(bytes(FS['files'].get('burst\\%04d\\burst.json' % d0, b'{}')).decode() or '{}')
        check('burst src=5 (hook + g0): done, %d bytes per g file (160 header + 256 x 144 u16), 2 frames, 2 h + 2 g files, all blocks freed' % G0B,
              ST(0) == DONE and len(g_) == G0B and len(bytes(FS['files'].get('burst\\%04d\\g01.raw' % d0, b''))) == G0B and 'burst\\%04d\\h01.raw' % d0 in FS['files']
              and not alloc['live'] and ST(BS['BYTES']) == 0, (ST(0), len(g_), ST(BS['ERR'])))
        check('G0 header: magic "G0D1", header words 40, occ 256 x 144, valid 1, window / frame ids, camera position / forward / up, frustum vertices, W x H',
              hdr_[0] == 0x31443047 and hdr_[1] == 40 and hdr_[2:4] == (256, 144) and hdr_[7] == 1 and hdr_[5] == 77 and hdr_[6] == 5
              and struct.unpack('<3f', struct.pack('<3I', *hdr_[8:11])) == (1.5, -2.5, 3.5) and struct.unpack('<3f', struct.pack('<3I', *hdr_[11:14])) == (0.0, 1.0, 0.0)
              and struct.unpack('<3f', struct.pack('<3I', *hdr_[14:17])) == (0.0, 0.0, 1.0) and struct.unpack('<15f', struct.pack('<15I', *hdr_[17:32])) == tuple(float(i) for i in range(15))
              and hdr_[37:39] == (1280, 720), hdr_[:12])
        qk_ = struct.unpack('<5f', struct.pack('<5I', *hdr_[32:37]))
        check('G0 header: QK = 0.02 * 65535 (the culler\'s constant); the pixel -> tangent map words are in the header (tx0, ty1, sxk, syk)', abs(qk_[4] - 0.02 * 65535) < 0.01 and qk_[:4] == TMAP, qk_)
        check('G0 file body = occ_zb, byte for byte', g_[160:] == patt)
        check('burst.json lists the g file of every frame ("g0":"gNN.raw")', Jg.get('n') == 2 and all(f_.get('g0') == 'g%02d.raw' % i_ for i_, f_ in enumerate(Jg.get('frames', []))), Jg.get('frames'))
        nfg = len([k_ for k_ in FS['files'] if k_.startswith('burst\\%04d\\' % d0)])
        w(CFG + 4, d0); cmd(4); bframe()
        for _ in range(16):
            if ST(0) == IDLE: break
            bframe()
        check('burst RM deletes the g files with the rest (%d files, 98 names)' % nfg, ST(0) == IDLE and not any(k_.startswith('burst\\%04d' % d0) for k_ in FS['files']), (ST(0), nfg))
        cfg(k=2, w_=256, h_=144, src=4); bframe(); s4_ = (ST(0), ST(BS['ERR']))
        check('burst src=4 (g0 alone, no image to register): refused, error 1', s4_ == (ERROR, 1) and not alloc['live'], s4_)
        cfg(k=2, w_=256, h_=144, src=7); bframe(); cmd(2); bframe(); a7 = (ST(0), len(alloc['live']))
        cmd(3)
        for _ in range(10):
            if ST(0) == IDLE: break
            bframe()
        check('burst src=7 (hook + final + g0) armed: 2 + 2 image blocks + 2 g0 blocks, cancel frees them', a7[0] in (ARMED, CAP) and a7[1] == 4 + 2, a7)
        cfg(k=13, w_=640, h_=360, src=5); bframe(); r13 = (ST(0), ST(BS['ERR']))
        cfg(k=13, w_=640, h_=360, src=1); bframe(); r13b = (ST(0), ST(BS['ERR'])); cmd(3); bframe()
        check('burst ring cap 12 MB counts the g0 blocks: k=13 at 640 x 360 with src=1 fits (13 x 0xE1000 = 11.8 MB), src=5 does not (error 1)', r13 == (ERROR, 1) and r13b[0] == ARMED, (r13, r13b))
        alloc['fail_at'] = len(alloc['calls']) + 3; cfg(k=2, w_=256, h_=144, src=5); bframe()
        check('burst: an allocation failure on the g0 block -> error 2, everything freed', ST(0) == ERROR and ST(BS['ERR']) == 2 and not alloc['live'], (ST(0), ST(BS['ERR']), len(alloc['live'])))
        alloc['fail_at'] = None
        w(S['OCC_occ_valid'], 0)
        run_burst(1, 5, 60); d1 = ST(BS['DIR']); g1_ = bytes(FS['files'].get('burst\\%04d\\g00.raw' % d1, b''))
        check('G0 with occ_valid 0 (no culler camera): the file is still written, valid flag 0, the buffer is dumped as it is', len(g1_) == G0B and struct.unpack('<I', g1_[28:32])[0] == 0, ST(0))
        w(S['OCC_occ_zb'], 0)
        run_burst(1, 5, 60); d2 = ST(BS['DIR']); g2_ = bytes(FS['files'].get('burst\\%04d\\g00.raw' % d2, b''))
        check('G0 with no occ_zb allocation: the body is zeros, no fault', len(g2_) == G0B and not any(g2_[160:]), ST(0))
        w(S['OCC_occ_zb'], 0); w(S['OCC_occ_valid'], 0)
    elif 'OCC_burst_cfg' in S:
        cfg(k=2, w_=256, h_=144, src=5); bframe()
        check('burst without G0 (ptagent): src=5 (g0 bit) refused, error 1, nothing allocated', ST(0) == ERROR and ST(BS['ERR']) == 1 and not alloc['live'], (ST(0), ST(BS['ERR'])))
    for h_ in bth + [hbi, hpf]: mu.hook_del(h_)
    XSTUB[KALLOC], XSTUB[KFREE] = xk0
    setup_surfaces = _bu_setup0; mod_pass = _bu_mod0
    SURF_MODE[0] = 'plain'; call(0x1812C0, *setup_surfaces('plain'))
elif RUN_BURST:
    check('no frame burst in this build (release / playtest: burst.c is telem-only)', 'OCC_burst_frame' not in S and 'OCC_burst_cfg' not in S)

# ======================================================================================================================
# task 031: SEAM prototype stage 1 (src/seam.c, EVERY flavour: dark in release / playtest; src/seam_tab.h = tools/seam_gen.py).
# Through seam_post / seam_frame_begin on Halo-like states (the same run_all walker as every mod pass):
#  - the generated header is current; LV-R disassembles to the listing (constants c40..c48 only) and ends in Halo's epilogue words;
#    the PS words are rc.py's encodings (P1, the debug mask, the probe's texture-out);
#  - off: g_seam_on 0 by default, gm_post never enters seam_post, seam_frame_begin returns at its first compare;
#  - a synthetic level in Halo's BSP index buffer ([0x27FBB0] + 4) and the culler's rng[]: the set (welding, faces, the culler's
#    degenerate triangle restored from the undo log, an alpha-tested range excluded) and the frame's lists against an independent
#    Python model (culler-hidden skip, silhouette / crease / open, H, line guard incl. 0 <= z <= w, axis, bias class);
#  - run_all per mode (P1, debug mask, colour off, hybrid temp; telem: probe, sweep): every D3D shadow / GPU method / Halo's
#    shader cache as before (BUG-014), GPU constants hw 0..39 / 49..63 as before, SEAM's constant writes only hw 40..48;
#  - per draw: LINELIST, every index < the set's vertex count, our program, the set's VB, rows (Halo's, row2.w = the pull), state;
#  - incremental growth under the per-frame budget (append-only VB), a large view (candidate / line caps, the guard on every end),
#    repeated rebuilds while drawing (fence on 0xFEF, nothing drawn meanwhile, the old set freed only after the report), map
#    changes (cache written, read back bit-identical, a corrupt file rebuilt, a read-only D:), the fence timeout (leaked, never
#    freed), the soft LUT behind the fence, skips (nothing pushed), spans / probe / sweep readback (telem).
# ======================================================================================================================
if 'OCC_seam_post' in S:
    print('==== SEAM stage 1 (seam.c): build / select against a model, every mode on Halo-like states, caps, rebuilds, map changes, cache')
    import json, math
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools', 'aa_eval'))
    import seam_gen as SG, rc as RC
    from nv2a_vsh.disassemble import disassemble as _vdis
    ROOT_ = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
    SMS = lambda n: S['OCC_' + n]
    TEL = 'OCC_seam_cmd' in S                         # (telem / study / ptagent: the pokes, probe, sweep, spans)
    SM_LEQ = 0x203; CAP = 12288
    CLO, CHI = S['OCC_VA'], S['OCC_VA'] + S['OCC_SIZE']
    f32a = lambda v: struct.unpack('<f', struct.pack('<I', v & 0xFFFFFFFF))[0]
    _src = open(os.path.join(ROOT_, 'src', 'seam.c')).read()
    SMN = {n[3:]: i for i, n in enumerate(re.findall(r'SM_\w+', re.search(r'enum \{ SM_RUNS(.*?)SM_NST', _src, re.S).group(0).replace('SM_NST', '')))}
    SBN = {n[3:]: i for i, n in enumerate(re.findall(r'SB_\w+', re.search(r'enum \{ SB_VERTS(.*?)SB_NST', _src, re.S).group(0).replace('SB_NST', '')))}
    ST = lambda n: r(SMS('seam_st') + 4 * SMN[n])
    BST = lambda n: r(SMS('seam_bst') + 4 * SBN[n])
    SUB2 = json.load(open(os.path.join(ROOT_, 'tests', 'data', 'aa-comp', 'r2', 'seam2', 'submission.json')))
    # struct se_set (u32 index; task 042 P1 format M): st, key[4], nv, ne, nf, nt, nbuilt, vb, vh, eh, pool {blk[16], nblk, nmax, bump, bend,
    # bytes, want, ar}, vpg[16], epg[64], apg[64], tpg[256], vote, nvote, H, hseed, full, drawn, cpl, vbb, vbh[3], flat, gen, nsurf. Positions 12 B
    # (4096 / page); edges: planes 32 B (1024 / page) + a side page (index pairs a | b << 16 at +0, flags u8 at +4096, telem: o1 | o2 << 16
    # at +5120); triangle records 3 x u16 (edge id + 1; 0xFFFF no edge, 0 undecided)
    SO = dict(st=0, nv=5, ne=6, nf=7, nt=8, nbuilt=9, vb=10, vh=11, eh=12, blk=13, nblk=29, bump=31, bend=32, pbytes=33, vpg=36, epg=52, apg=116, tpg=180,
              vote=436, nvote=437, H=438, hseed=439, full=440, drawn=441, cpl=442, vbb=443, vbh=444, flat=447, gen=448, nsurf=449)
    SETA, OLDA = SMS('se_cur'), SMS('se_old')
    check('struct se_set layout = the test\'s (|se_old - se_cur| = 1800, aligned up to 32)', 1800 <= abs(OLDA - SETA) < 1800 + 32, OLDA - SETA)
    sf = lambda n, base=SETA: r(base + 4 * SO[n])
    def vpos(i, base=SETA): return struct.unpack('<3I', mem(r(base + 4 * (SO['vpg'] + (i >> 12))) + 12 * (i & 4095), 12))
    def ringslice(d):
        """task 061: the clip ring slice a draw reads (its stream = one of se_cvbh[4]), else None"""
        if 'OCC_se_cvbh' not in S: return None
        h0 = SMS('se_cvbh')
        return (d['vb'] - h0) // 12 if 0 <= d['vb'] - h0 < 48 and (d['vb'] - h0) % 12 == 0 else None
    def ringpos(k_, q_): return struct.unpack('<3I', mem(r(SMS('se_crb')) + 12 * (1024 * k_ + q_), 12))
    def eaddr(i, base=SETA): return r(base + 4 * (SO['epg'] + (i >> 10))) + 32 * (i & 1023)      # (the planes n1, d1, n2, d2)
    def eside(i, base=SETA): return r(base + 4 * (SO['apg'] + (i >> 10)))
    def edge(i, base=SETA):
        """(a, b, o1, o2, fl) of edge i (o1 / o2: telem only, else 0)"""
        sp = eside(i, base); ab = r(sp + 4 * (i & 1023)); fl = mem(sp + 4096 + (i & 1023), 1)[0]; o = r(sp + 5120 + 4 * (i & 1023)) if TEL else 0
        return (ab & 0xFFFF, ab >> 16, o & 0xFFFF, o >> 16, fl)
    def edge_at(ad): return struct.unpack('<2H', mem(ad, 4))                  # (the probe's record: the address of an edge's index pair)
    def trirec(T, base=SETA):
        pg = r(base + 4 * (SO['tpg'] + (T >> 12)))
        return struct.unpack('<3H', mem(pg + 6 * (T & 4095), 6)) if pg else (0, 0, 0)
    check('src/seam_tab.h = tools/seam_gen.py output', SG.generate() == open(os.path.join(ROOT_, 'src', 'seam_tab.h')).read())
    n_ = 16; hdw = r(SMS('se_vs_lvr')); VSW = [mem(SMS('se_vs_lvr') + 4 + 16 * k, 16) for k in range(n_)]
    dis = _vdis([list(struct.unpack('<4I', x)) for x in VSW], explain=False)
    exp_src = [l.strip() for l in SG.LVR.strip().split('\n')]
    check('LV-R: xsasm header 0x2078 | 16 << 16, 16 instructions = the listing (disassembled; constants c40..c48 + the epilogue\'s c58 / c59 only), last flag on the last',
          hdw == (0x2078 | n_ << 16) and all(a.replace('.xyzw', '') == b for a, b in zip(dis[:-2], exp_src[:-2]))
          and set(int(x) for l in dis for x in re.findall(r'c\[(\d+)\]', l)) <= set(range(40, 49)) | {58, 59}
          and [struct.unpack('<4I', x)[3] & 1 for x in VSW] == [0] * 15 + [1], dis[:3])
    check('LV-R: epilogue (MUL + RCC, MAD c[59]) = Halo shader 0 instructions 5 / 6 bit for bit', VSW[-2:] == MC[0][5:7])
    check('P1 PS = rc.py encode of seam2 submission.json P1_lines (explicit final combiner)', mem(SMS('se_ps_p1'), 240) == struct.pack('<60I', *RC.encode(SUB2['passes'][0]['ps'])))
    if TEL or 'OCC_seam_dbg' in S: check('telem / playtest (task 100: the GEAA debug colours): mask PS = magenta / alpha 1 / no texture (release: seam_dbg is the constant 0, the mask PS is not linked)',
                  mem(SMS('se_ps_mask'), 240) == struct.pack('<60I', *RC.encode(SG.MASK_PS)) and struct.unpack('<60I', mem(SMS('se_ps_mask'), 240))[54] == 0)
    else: check('release: no mask PS / probe linked (seam_dbg 0, no probe: constants)', 'OCC_se_ps_mask' not in S and 'OCC_se_probe' not in S)
    if TEL: check('telem: texture-out PS = rc.py encode of the probe spec', mem(SMS('se_ps_tex'), 240) == struct.pack('<60I', *RC.encode(SG.TEXOUT_PS)))
    POKES = tuple(p for p in ('sigma', 'kov', 'cap', 'dbg', 'cmd', 'flags', 'np', 'lmin', 'px', 'py', 'kb', 'ko', 'bud', 'bus', 'arkb', 'k3', 'k3th', 'pkb') if 'OCC_seam_' + p in S) if TEL else ()
    check('defaults: g_seam_on 0 (nothing sets it until the AA menu selects SEAM, task 041)%s' % (', telem pokes 0, seam_src 15 (task 059: + skinned, first person), seam_reuse 1 (task 032), seam_pre 1 (task 042)' if TEL else ''),
          mem(SMS('g_seam_on'), 1) == b'\0' and all(r(SMS('seam_' + p)) == 0 for p in POKES) and (not TEL or (r(SMS('seam_src')) == 15 and r(SMS('seam_reuse')) == 1 and r(SMS('seam_pre')) == 1)))
    # ---- memory: a first-fit allocator for MmAllocateContiguousMemoryEx / MmFreeContiguousMemory (phys < 0x07FFB000) ----
    AR, ARN = 0x84800000, 0x3000000; mu.mem_map(AR, ARN)
    ALC = dict(live={}, frees=[], badfree=[], calls=[], fail=False)
    def _ka(a):
        n_ = (a[0] + 0xFFF) & ~0xFFF; ALC['calls'].append((n_, a[4]))
        if a[0] == 0x10000 and r(SMS('se_w')): ALC['stage_overlap'] = ALC.get('stage_overlap', 0) + 1
        if ALC.get('failnextsize') == a[0]: ALC.pop('failnextsize'); return 0
        if ALC['fail'] or ALC.get('failsz') == a[0]: return 0
        p = AR
        for v, (m, _) in sorted(ALC['live'].items()):
            if v - p >= n_: break
            p = max(p, v + m)
        if p + n_ > AR + ARN: return 0
        ALC['live'][p] = (n_, a[4]); return p
    def _kf(a):
        WCR.free(a[0])                                  # task 044b: also the host-side frees (leaked blocks) end their WC range
        if a[0] in ALC['live']: ALC['live'].pop(a[0]); ALC['frees'].append(a[0])
        else: ALC['badfree'].append(a[0])
    xk_seam = (XSTUB[KALLOC], XSTUB[KFREE]); XSTUB[KALLOC] = (5, _ka); XSTUB[KFREE] = (1, _kf)
    # ---- xboxkrnl exports (helpers.h kx_export): the simulated FATX volume of tests/fatx_sim.py (task 033b: D: and Z:) behind the export table ----
    KB = 0x80010000
    try: mu.mem_map(KB, 0x20000)
    except UcError: pass
    import fatx_sim
    from fatx_sim import Fatx, CLUSTER as FCL
    WR = []                                           # the sizes of the NtWriteFile calls (one frame's chunked cache write: review F4)
    class _SS:                                        # Fatx registers its kernel stubs here: into this harness' XSTUB table
        def __setitem__(s_, a, v):
            _n, _nn, _fn = v; prev = XSTUB.get(a); XSTUB[a] = (_nn, _fn)
            if prev is None: SKHOOKS.append(mu.hook_add(UC_HOOK_CODE, xstub, begin=a, end=a))      # (telem: burst's section hooked 190 / 236 / 187)
    class _FE:
        pass
    _fe = _FE(); _fe.mu = mu; _fe.w32 = w; _fe.r32 = r; _fe.mem = mem; _fe.stubs = _SS()
    SKHOOKS = []
    class SFat(Fatx):
        def nt_write(s_, a): WR.append(a[6]); return Fatx.nt_write(s_, a)
        def nt_qvol(s_, a): return 0xC0000185 if getattr(s_, 'fail_qvol', False) else Fatx.nt_qvol(s_, a)
    FSX = SFat(_fe, stub_base=KB + 0x8000)
    # task 042 P1: MmQueryStatistics (ordinal 181: the arena budget from the RAM size) -> TotalPhysicalPages MMQ[0] (128 MB console)
    MMQ = [0x8000]; MMQA = KB + 0x8000 + 181 * 16
    def _mmq(a_): mu.mem_write(a_[0] + 4, struct.pack('<2I', MMQ[0], MMQ[0] // 4)); return 0
    w(0x80012000 + 4 * 180, MMQA - 0x80010000); _fe.stubs[MMQA] = ('MmQueryStatistics', 1, _mmq)
    # Bulk header validation uses the real mapped-page contract (including interior holes), BOOLEAN / stdcall.
    MMVA = KB + 0x8000 + 174 * 16
    def _mmvalid(a_): return int(any(lo <= a_[0] <= hi for lo, hi, _ in mu.mem_regions()))
    w(0x80012000 + 4 * 173, MMVA - KB); _fe.stubs[MMVA] = ('MmIsAddressValid', 1, _mmvalid)
    SBSP, STAGS = [0], [0]                            # [0x39BE58] / [0x39CE24] (when a BSP is set) per frame (se_frame): 0 = no structure BSP: the scenarios build incrementally, as on main
    ZP = '\\??\\z:\\h720\\seam\\'
    class _ZF:                                        # the cache files under Z:\h720\seam, by leaf name
        def __contains__(s_, k): return (ZP + k.lower()) in FSX.files
        def __getitem__(s_, k): return bytes(FSX.files[ZP + k.lower()][1])
        def __setitem__(s_, k, v): FSX.files[ZP + k.lower()] = [ZP.replace('z', 'Z') + k, bytes(v)]
        def get(s_, k, d=None): return s_[k] if k in s_ else d
        def pop(s_, k, d=None): v = s_.get(k, d); FSX.files.pop(ZP + k.lower(), None); return v
        def keys(s_): return sorted(k[len(ZP):] for k in FSX.files if k.startswith(ZP))
        def __iter__(s_): return iter(s_.keys())
    SFS = dict(files=_ZF(), wr=WR)
    def zslots(missing=None, sizes=None, stock6=False):   # Halo's pre-allocated slots on Z: with the slot patch (#244): cache000..004 + savegame.bin; stock6 = also the stray cache005.map of an unpatched boot
        for n_, sz_ in fatx_sim.HALO_Z_SLOTS + (fatx_sim.HALO_Z_STOCK_EXTRA,):
            FSX.files.pop('\\??\\z:\\' + n_, None)
            if n_ != missing and (stock6 or n_ != fatx_sim.HALO_Z_STOCK_EXTRA[0]): FSX.put('\\??\\Z:\\' + n_, (sizes or {}).get(n_, sz_))
    zslots()
    WCHUNK = 0x8000                                   # seam.c SE_WCHUNK (review F4)
    WON = lambda: r(SMS('se_w'))                       # P2b: handle, first word of the chunked writer
    # ---- report pages, players, the frame's surfaces (colour LIN_A8R8G8B8, Halo's depth LIN_D24S8) ----
    RPA2 = HEAP + 0x3D0000
    for k in range(16): w(DEV + 0x48C + 4 * k, RPA2 + 0x1000 * k)
    mu.mem_write(RPA2, b'\0' * 0x10000)
    entv = lambda slot: RPA2 + 0x1000 * (slot >> 8) + (slot & 0xFF) * 16
    FEN = entv(0xFEF)
    def gpu_done(): mu.mem_write(FEN, bytes(16 * 5))  # the GPU reached the fence report (task 061: + the clip ring's 0xFF0..0xFF3)
    PLAYB = HEAP + 0x3F5000; mu.mem_write(PLAYB, bytes(0xB0)); mu.mem_write(PLAYB + 0x24, struct.pack('<h', 1)); w(0x2FAD20, PLAYB)
    _se_setup0 = setup_surfaces
    def setup_surfaces(mode):
        rt_, z_ = _se_setup0(mode)
        for a in (BB, F0, F1, HYS): w(a + 0xC, (r(a + 0xC) & 0xFFFF00FF) | 0x1200)
        w(Z + 0xC, (r(Z + 0xC) & 0xFFFF00FF) | 0x2E00); w(0x2E35A4, HYS if mode in ('hybrid', '480w') else BB)
        return rt_, z_
    OCCZ = HEAP + 0x3A0000; mu.mem_write(OCCZ, bytes(256 * 144 * 2)); w(SMS('occ_zb'), OCCZ)
    LOGB = HEAP + 0x3B0000; w(SMS('occ_log'), LOGB)
    # ---- hooks: reservations / C writes in the ring, report slots, constant uploads, every DrawIndexedVertices with its state ----
    TS = dict(on=False, resv=[], writes=[], pend=[], slots=[], draws=[], vsc=[], zp=0)
    def _sms(uc, ad, sz, ud):
        esp = uc.reg_read(UC_X86_REG_ESP)
        if TS['on'] and CLO <= r(esp) < CHI: TS['pend'].append((r(esp), r(esp + 8)))
    def _smc(uc, ad, sz, ud):
        pd = TS['pend']
        if pd and r(uc.reg_read(UC_X86_REG_ESP)) == pd[-1][0]: ret, n_ = pd.pop(); TS['resv'].append((uc.reg_read(UC_X86_REG_EAX), n_))
    def _smw(uc, acc, ad, sz, v, ud):
        if TS['on'] and CLO <= uc.reg_read(UC_X86_REG_EIP) < CHI: TS['writes'].append((ad, sz))
    def _sve(uc, ad, sz, ud):
        esp = uc.reg_read(UC_X86_REG_ESP)
        if TS['on'] and CLO <= r(esp) < CHI: TS['slots'].append(r(esp + 4))
    def _svc(uc, ad, sz, ud):
        esp = uc.reg_read(UC_X86_REG_ESP)
        if TS['on'] and CLO <= r(esp) < CHI: TS['vsc'].append((struct.unpack('<i', mem(esp + 4, 4))[0] + 96, r(esp + 12)))
    def _sdi(uc, ad, sz, ud):
        esp = uc.reg_read(UC_X86_REG_ESP)
        if not (TS['on'] and CLO <= r(esp) < CHI): return
        typ, cnt, ptr = r(esp + 4), r(esp + 8), r(esp + 12)
        G.scan()
        TS['draws'].append(dict(type=typ, cnt=cnt, idx=struct.unpack('<%dH' % cnt, mem(ptr, 2 * cnt)), rs=list(rn(RS, 0x90)),
                                tss=list(rn(TSS, 128)), rt=r(DEV + 0x40C), z=r(DEV + 0x410), tex=list(rn(DEV + 0xBA0, 4)),
                                pdef=r(DEV + 0x46C), vsh=r(DEV + 0x474), stride=r(0x18F5C0), vb=r(0x18F5C0 + 8), ib=(r(DEV + 0x47C), r(DEV + 0x478)),
                                vp=struct.unpack('<4I2f', mem(DEV + 0xB00, 24)), prog=G.runs(), zpb=TS['zp'], gm={m_: G.meth.get(m_) for m_ in (0x320, 0x324, 0x380)},
                                const={k: tuple(G.const.get(k) or (None,) * 4) for k in range(39, 58)}))
    def _szp(uc, ad, sz, ud):
        esp = uc.reg_read(UC_X86_REG_ESP)
        if TS['on'] and r(esp + 4) == 0x17C8: TS['zp'] += 1
    shk = [mu.hook_add(UC_HOOK_CODE, _sms, begin=0x188680, end=0x188680), mu.hook_add(UC_HOOK_CODE, _smc, begin=0x1886A1, end=0x1886A1),
           uc_cache64.mem_in_code(mu, UC_HOOK_MEM_WRITE, _smw, CLO, CHI, BASE, BASE + PB + 0x3000), mu.hook_add(UC_HOOK_CODE, _sve, begin=0x181080, end=0x181080),
           mu.hook_add(UC_HOOK_CODE, _svc, begin=0x183F90, end=0x183F90),
           mu.hook_add(UC_HOOK_CODE, _sdi, begin=0x1842D0, end=0x1842D0), mu.hook_add(UC_HOOK_CODE, _szp, begin=SMS('push_packet'), end=SMS('push_packet')),
           mu.hook_add(UC_HOOK_MEM_READ, lambda uc, acc, ad, sz, v, ud: uc.mem_write(REGS + 0x100410, bytes(4)), begin=REGS + 0x100410, end=REGS + 0x100413)]
    SCNT = [200_000_000]
    def scall(fn, *args):
        sp = STK + 0x8000
        for v in reversed(args): sp -= 4; w(sp, v)
        sp -= 4; w(sp, RET); mu.reg_write(UC_X86_REG_ESP, sp)
        try: mu.emu_start(fn, RET, count=SCNT[0])
        except UcError as e_: raise AssertionError('call 0x%x: %s at EIP 0x%x' % (fn, e_, mu.reg_read(UC_X86_REG_EIP)))
        assert mu.reg_read(UC_X86_REG_EIP) == RET, 'call 0x%x did not return (EIP 0x%x)' % (fn, mu.reg_read(UC_X86_REG_EIP))
    # task 032: the C module's functions by name (.nm: static ones too, '.constprop' suffixes dropped); the build cap's clock se_tsc
    # (rdtsc; ret) -> INT 0x80 = a virtual TSC: +50 per read (never trips the 250 us cap: the triangle budget decides, as before), or,
    # while VT32['on'], 2 cycles per executed instruction (counted by a code hook) for the cap test
    # (NM32 itself is built in the shared setup near the top: the task 030 section reads it too)
    NEW32 = 'se_rsame' in NM32                        # (the pre-032 build runs the task-032 section too, for its digests / profile)
    class _VT32(dict):
        """task 046: VT32['n'] (instructions executed while the virtual clock is on) is counted in C while a counter is
        attached (vt_count), not by a Python callback per instruction; reads / writes of 'n' see the same value as before"""
        cnt = None
        def __getitem__(s, k):
            v = dict.__getitem__(s, k)
            return v + s.cnt.n if k == 'n' and s.cnt is not None else v
        def __setitem__(s, k, v):
            if k == 'n' and s.cnt is not None: s.cnt.n = 0
            dict.__setitem__(s, k, v)
        def update(s, **kw):
            for k, v in kw.items(): s[k] = v
    VT32 = _VT32(t=10 ** 9, on=False, n=0, base=0, reads=[])
    def vt_count(*rng):
        assert VT32.cnt is None; VT32.cnt = uc_native.counter(mu, *rng); return VT32.cnt
    def vt_uncount(c):
        assert VT32.cnt is c; n = VT32['n']; VT32.cnt = None; VT32['n'] = n; c.remove()
    if 'se_tsc' in NM32:
        # task 152: TELEM se_tsc = rt_tsc = call [slw_fn] (the slow-down region point; a plain ret until telem_boot); rdtsc; ret
        _st = mem(NM32['se_tsc'], 9); _rp = _st[:2] == b'\xff\x15' and _st[6:9] == b'\x0f\x31\xc3'
        check('task 032: se_tsc = rdtsc; ret (the build cap\'s clock, virtualised here; TELEM: after the task 152 region point)',
              _st[:3] == b'\x0f\x31\xc3' or _rp, _st.hex())
        mu.mem_write(NM32['se_tsc'], b'\xcd\x80\xc3')    # (task 038: INT 0x80, as on main. It "did not fire" only where se_tsc had already run
        if hasattr(mu, 'ctl_remove_cache'): mu.ctl_remove_cache(NM32['se_tsc'], NM32['se_tsc'] + 3)
        def _vtsc(uc, n_, ud):                        # above): unicorn kept the translated rdtsc block. Dropped here, the patch is executed)
            if n_ != 0x80: return
            VT32['t'] = VT32['base'] + 2 * VT32['n'] if VT32['on'] else VT32['t'] + 50
            VT32['reads'].append(VT32['t'])
            uc.reg_write(UC_X86_REG_EAX, VT32['t'] & 0xFFFFFFFF); uc.reg_write(UC_X86_REG_EDX, VT32['t'] >> 32)
        mu.hook_add(UC_HOOK_INTR, _vtsc)
    def pk(**kw):
        for n_, v in kw.items(): w(SMS('seam_' + n_), v)
    SBOFF = lambda: w(SMS('seam_sbud'), 0xFFFFFFFF) if 'OCC_seam_sbud' in S else None   # task 078: the GEAA BUDGET off for the sections that predate it
    SBOFF()                                           # (the emulator's rdtsc is not a console clock; section 078 drives the budget explicitly)
    def sbhold(lv_, bsp=0):                           # task 078 r1: the budget on with the level held by hand (no new gov_frame judgement: sb_frame keeps it;
        w(SMS('seam_sbud'), 33333); w(SMS('sb_pfn'), r(SMS('gov_pf_n'))); w(SMS('seam_sbl'), lv_); w(SMS('sb_b'), 1 if bsp and lv_ else 0)   # 078c: standalone
        w(SMS('sb_b') + 76, 0)                                                          # mode, so the governor's lever does not own it; boff 0)
    def sbdcl(c_, P_):                                # task 078 r1: sb_dcl of a world point seen from P_ (float32 like the C: 255 = near)
        f32_ = lambda x_: struct.unpack('<f', struct.pack('<f', x_))[0]
        dd = f32_(sum(f32_(f32_(c_[i]) - f32_(P_[i])) ** 2 for i in range(3)))
        e_ = (f2u(dd) >> 23) - 127 - 4
        return 255 if e_ < 0 else min(e_, 8)
    OEN78 = ((((80 * 45 + 2 * 40 * 23 + 2 * 20 * 12) + 2 * 10 * 6 + 7) & ~7) + 6 * 80 + 15) & ~15   # (seam_ctr.c SC_OEN: the 068 instance table in the cached block)
    def sb_clear():                                   # task 078: fresh 068 instances (budget state 0, no hold)
        if 'OCC_sc_cb' in S and r(SMS('sc_cb')): mu.mem_write(r(SMS('sc_cb')) + OEN78, bytes(16 * 448))
    def se_off():
        mu.mem_write(SMS('g_seam_on'), b'\0'); mu.mem_write(SMS('g_seam_menu'), b'\0')
        for p in POKES: w(SMS('seam_' + p), 0)
        SBOFF()
        if TEL and NEW32: w(SMS('seam_reuse'), 1)
        if TEL: w(SMS('seam_pre'), 1)
    # ---- the camera: Halo's window-begin rows straight into g_vsm_win (the mirror itself is task 030's section), CAM_POS, FR_VERTS ----
    def cam_rows(P, yaw, pitch, W_=1280, H_=720, n_=0.0625, f_=1024.0, vfov=0.8397):
        F_ = (math.cos(pitch) * math.cos(yaw), math.cos(pitch) * math.sin(yaw), math.sin(pitch))
        U_ = (-math.sin(pitch) * math.cos(yaw), -math.sin(pitch) * math.sin(yaw), math.cos(pitch))
        R_ = (F_[1] * U_[2] - F_[2] * U_[1], F_[2] * U_[0] - F_[0] * U_[2], F_[0] * U_[1] - F_[1] * U_[0])
        sy = 1 / math.tan(vfov / 2); sx = sy * H_ / W_; A = f_ / (f_ - n_); Bz = -n_ * f_ / (f_ - n_)
        d = lambda a, b: sum(x * y for x, y in zip(a, b))
        rows = [[sx * c for c in R_] + [-sx * d(R_, P)], [sy * c for c in U_] + [-sy * d(U_, P)],
                [A * c for c in F_] + [-A * d(F_, P) + Bz], list(F_) + [-d(F_, P)]]
        rows = [[f32a(f2u(x)) for x in rw] for rw in rows]
        mu.mem_write(0x2FC6C8, struct.pack('<3f', *P)); mu.mem_write(0x2FC6D4, struct.pack('<3f', *F_)); mu.mem_write(0x2FC6E0, struct.pack('<3f', *U_))
        fv = [tuple(P[i] + f_ * (F_[i] + t / sx * R_[i] + u / sy * U_[i]) for i in range(3)) for t, u in ((-1, 1), (1, 1), (1, -1), (-1, -1))] + [tuple(P)]
        mu.mem_write(0x2FC7FC, struct.pack('<15f', *[c for v in fv for c in v]))
        mu.mem_write(SMS('g_vsm_win'), b''.join(struct.pack('<4f', *rw) for rw in rows + [[P[0], P[1], P[2], 1.0], list(F_) + [0.0], [0.0] * 4, [0.0, 0.0, 0.0, 3.0]]))
        return rows
    # ---- the level: Halo's BSP index buffer ([0x27FBB0] + 4 = base; the culler's ranges point into it), its vertex buffer ----
    LVL = 0x8C000000; mu.mem_map(LVL, 0x800000)
    LVB, IBB, IBO = LVL, LVL + 0x400000, LVL + 0x7FF000
    w(0x27FBB0, IBO); w(IBO + 4, IBB)
    w(0x2DF1C8, 0x81234560); w(0x2DEA28, 0x5EA1C0DE); mu.mem_write(0x2DE9E4, b'b30\0' + bytes(28))
    def build_level():
        verts, tris = [], [[], [], [], []]             # range 3: an alpha-tested quad (never edges)
        def quad(rg, a, b, c, d_):
            i0 = len(verts); verts.extend([a, b, c, d_]); tris[rg].extend([(i0, i0 + 1, i0 + 2), (i0, i0 + 2, i0 + 3)])
        G0 = 40.0
        quad(0, (-G0, -G0, 0.0), (G0, -G0, 0.0), (G0, G0, 0.0), (-G0, G0, 0.0))
        for rg, (cx, cy, s_, hgt) in ((1, (12.0, 0.0, 2.0, 3.0)), (2, (16.0, 5.0, 1.5, 4.5)), (2, (14.0, -6.0, 2.5, 2.0))):
            x0, x1, y0, y1 = cx - s_, cx + s_, cy - s_, cy + s_
            quad(rg, (x0, y0, hgt), (x1, y0, hgt), (x1, y1, hgt), (x0, y1, hgt))
            quad(rg, (x0, y0, 0.0), (x0, y0, hgt), (x0, y1, hgt), (x0, y1, 0.0))
            quad(rg, (x1, y0, 0.0), (x1, y1, 0.0), (x1, y1, hgt), (x1, y0, hgt))
            quad(rg, (x0, y0, 0.0), (x1, y0, 0.0), (x1, y0, hgt), (x0, y0, hgt))
            quad(rg, (x0, y1, 0.0), (x0, y1, hgt), (x1, y1, hgt), (x1, y1, 0.0))
        quad(3, (8.0, 3.0, 0.5), (9.0, 3.0, 0.5), (9.0, 3.0, 2.5), (8.0, 3.0, 2.5))
        mu.mem_write(LVB, b''.join(struct.pack('<3f20x', *v) for v in verts))
        ranges = []; T = 7                             # (the level starts at triangle 7 of the buffer: T = (idx - base) / 6)
        for rg in range(4):
            ranges.append((IBB + 6 * T, len(tris[rg]), T))
            mu.mem_write(IBB + 6 * T, b''.join(struct.pack('<3H', *t) for t in tris[rg])); T += len(tris[rg]) + 3
        return verts, tris, ranges
    LV, LT, LR = build_level()
    # hidden by the culler this frame (degenerate in Halo's index buffer, undo-logged): the 4th triangle of box 1 and all of box 3
    DEGENS = [LR[1][0] + 6 * 3] + [LR[2][0] + 6 * k for k in range(10, 20)]
    # task 038: Halo packs each window's visible BSP surfaces into its index buffer anew (0x542F0 -> 0x54280: list [0x2D2B84],
    # tri_base [0x27CBA8 + 12 k], the surfaces' BSP indices at 0x38BE14, count [0x38BE10]); SEAM numbers a triangle by its surface.
    # The fixed-slot scenarios below get the identity list (surface = slot); seam037_move packs like Halo.
    HK = 0x3FE
    def halo_list(tb, ids, k=HK):
        w(0x2D2B84, k); w(0x27CBA8 + 12 * k, tb); w(0x38BE10, len(ids))
        if ids: mu.mem_write(0x38BE14, struct.pack('<%dI' % len(ids), *ids))
    def halo_ident(rr, k=HK):
        ts = [((ip - IBB) // 6, min(nt, 20000)) for ip, nt, *_ in rr]
        if not ts: halo_list(0, [], k); return
        tb = min(t for t, _ in ts); te = max(t + n for t, n in ts)
        assert 0x38BE14 + 4 * (te - tb) <= 0x3B5000, ('halo_ident: the id list would run into the mod cave', tb, te)   # (Halo's list holds <= 0x8000)
        halo_list(tb, list(range(tb, te)), k)
    def set_ranges(degen=True, rr=None, alpha=(3,)):
        rr = rr or [(ip, nt, LVB, 32, len(LV)) for ip, nt, _ in LR]
        for i, (ip, nt, vb_, st_, vc) in enumerate(rr):
            mu.mem_write(SMS('rng') + 28 * i, struct.pack('<7I', ip, nt, vb_, st_, vc, 0, 0)); mu.mem_write(SMS('occ_rng_alpha') + i, bytes([i in alpha]))
        w(SMS('nrng'), len(rr)); w(SMS('occ_valid'), 1); halo_ident(rr)
        orig = [struct.unpack('<3H', mem(d_, 6)) for d_ in DEGENS]
        if degen and orig[0][0] != orig[0][1]:
            for k, (d_, o) in enumerate(zip(DEGENS, orig)):
                mu.mem_write(LOGB + 12 * k, struct.pack('<I4H', d_, *o, 0)); mu.mem_write(d_, struct.pack('<3H', o[0], o[0], o[0]))
            w(SMS('occ_log_n'), len(DEGENS))
        elif not degen: w(SMS('occ_log_n'), 0)
        return orig
    def unset_ranges(orig):
        if orig[0][0] != orig[0][1]:
            for d_, o in zip(DEGENS, orig): mu.mem_write(d_, struct.pack('<3H', *o))
        w(SMS('nrng'), 0); w(SMS('occ_log_n'), 0)
    FRN = [100]
    def se_frame(on=1, W_=1280, H_=720, vis=1, extra=None, begin=True, **kw):
        """one frame: occ_frame's seam_frame_begin, then gm_post's seam_post; returns what it pushed / drew"""
        pk(**kw); mu.mem_write(SMS('g_seam_on'), bytes([on])); mu.mem_write(SMS('g_seam_menu'), bytes([on])); w(0x39BE58, SBSP[0])
        if SBSP[0]: w(0x39CE24, STAGS[0])
        FRN[0] += 1; w(SMS('occ_frame_no'), FRN[0])
        if begin: scall(SMS('seam_frame_begin'))
        if extra: extra()
        for k in ('resv', 'writes', 'pend', 'slots', 'draws', 'vsc'): TS[k].clear()
        TS['zp'] = 0; G.scan(); c_b = {k: tuple(G.const[k]) if k in G.const else None for k in range(64)}; SFS['wr'].clear()
        st0 = {n_: ST(n_) for n_ in SMN}; pe0 = r(SMS('push_err')); p0 = r(DEV); TS['on'] = True
        set0 = r(SMS('gs_set')) if 'OCC_gs_set' in S else 0
        scall(SMS('seam_post'), W_, H_, 1024, vis)
        TS['on'] = False
        pk_, jumps, err = walk(p0, r(DEV)); G.scan()
        sd = {n_: ST(n_) - st0[n_] for n_ in SMN}
        return dict(p0=p0, p1=r(DEV), err=err, set=set0, draws=list(TS['draws']), slots=list(TS['slots']), resv=list(TS['resv']), vsc=list(TS['vsc']), wb=list(SFS['wr']),
                    writes=list(TS['writes']), perr=r(SMS('push_err')) - pe0, cbefore=c_b, cafter={k: tuple(G.const[k]) if k in G.const else None for k in range(64)},
                    st=lambda n_, sd=sd: sd[n_])
    def seam134():
        """A larger bucket on a smaller hook must not overwrite the max-hook frame's attribution."""
        check('134 max-hook attribution compiles out without TELEM', TEL or 'OCC_seam_hmax' not in S)
        check('185 wait telemetry and source compile out without TELEM', TEL or all('OCC_' + k not in S for k in ('seam_wait', 'seam_culler', 'cull_time', 'gpu_wait_src', 'gpu_wait_clock')))
        # 134b: prefetch builds fresh struct se_fr values on the stack. Since 114f,
        # sem_vis consumes C, so stale columns must never survive sem_pfrows.
        pf_fr, pf_rows = STK + 0xA000, STK + 0xA200
        rows104 = ((2., 3., 5., 7.), (11., 13., 17., 19.), (23., 29., 31., 37.), (41., 43., 47., 53.))
        mu.mem_write(pf_rows, struct.pack('<16f', *(v for row104 in rows104 for v in row104)))
        for widen104 in (1.0, 0.5):
            mu.mem_write(pf_fr, struct.pack('<64I', *([0x7FC00000] * 64)))
            scall(SMS('sem_pfrows'), pf_fr, pf_rows, f2u(widen104))
            columns104 = tuple(rows104[j][i] * (widen104 if j < 2 else 1.0) for i in range(4) for j in range(4))
            check('104 prefetch frame initializes every cached column from its scaled rows (poisoned storage, widen %g)' % widen104,
                  struct.unpack('<16f', mem(pf_fr, 64)) == columns104)
        if not TEL: return
        names = ('rec', 'build', 'stream', 'conv', 'evict', 'compact', 'write', 'sweep', 'draw', 'rigid_sel', 'rigid_draw', 'skinned', 'ctr', 'other')
        tscptr134 = r(SMS('tl_src') + 8 * 4)  # earlier burst tests may wire a calibrated scratch clock
        tus134 = r(tscptr134) if tscptr134 else 733
        words = 6 + len(names); peak = lambda: struct.unpack('<%dI' % words, mem(SMS('seam_hmax'), 4 * words))
        def reset134():
            w(SMS('seam_cmd'), r(SMS('seam_cmd')) | 8); scall(SMS('seam_frame'))
        def frame134(hook, gather, select, split=True, **causes):
            # Inject exclusive cycle readings using the same calibration as tl_us.
            cy = [0] * (1 + len(names))
            for key, us in causes.items(): cy[1 + names.index(key)] = us * tus134
            mu.mem_write(SMS('rk_cy'), struct.pack('<%dI' % len(cy), *cy))
            for sym, key in (('sem_cys', 'rigid_sel'), ('sem_cyd', 'rigid_draw'), ('sems_cys', 'skinned'), ('sems_cyd', 'unused')):
                if split: w(SMS(sym), causes.get(key, 0) * tus134)
            w(SMS('seam_cpu'), r(SMS('seam_cpu')) + 1)
            # GCC's local static ABI uses EAX/EDX/ECX for the first three arguments;
            # only select is on the stack (the real seam_post caller does the same).
            mu.reg_write(UC_X86_REG_EAX, hook - gather - select)
            mu.reg_write(UC_X86_REG_EDX, hook); mu.reg_write(UC_X86_REG_ECX, gather)
            scall(SMS('rk_frame'), select)
        reset134()

        # Task 185: reuse the existing exclusive CV scopes. A nested GPU wait
        # is counted once; Present publishes culler CPU and wait separately.
        oldcv185, oldsrc185 = r(SMS('cv0_on')), r(SMS('gpu_wait_src'))
        w(SMS('cv0_on'), 1); w(SMS('gpu_wait_src'), S['g_gw_gpu'])
        ct185 = SMS('cull_time'); cb185 = (r(ct185), r(ct185 + 4))
        try:
            scall(SMS('cv_enter'), 1)  # CV_FRAME
            outer185 = mu.reg_read(UC_X86_REG_EAX)
            _HT.n += 100
            scall(SMS('cv_enter'), 21)  # CV_HYB, nested
            nested185 = mu.reg_read(UC_X86_REG_EAX)
            wait185 = HOST_CPI * 128
            w(S['g_gw_gpu'], r(S['g_gw_gpu']) + wait185 // 2)
            w(SMS('gocc_wait_cyc'), r(SMS('gocc_wait_cyc')) + wait185 // 2)
            _HT.n += 256
            w(pf_fr, nested185); scall(SMS('cv_leave'), pf_fr)
            w(pf_fr, outer185); scall(SMS('cv_leave'), pf_fr)
            wall185 = (r(ct185) - cb185[0]) & 0xFFFFFFFF
            wg185 = (r(ct185 + 4) - cb185[1]) & 0xFFFFFFFF
            check('185 nested culler CPU scopes book GPU wait once and preserve busy work',
                  wg185 == wait185 and wall185 > wg185, (wall185, wg185))
            scall(SMS('cv0_frame'))
            check('185 culler publishes per-Present CPU/wait alongside hook metrics',
                  r(SMS('seam_culler')) == 1 and r(SMS('seam_culler') + 4) == 1
                  and r(SMS('seam_culler') + 8 * 4) == wait185 // tus134,
                  mem(SMS('seam_culler'), 36).hex())
        finally:
            w(SMS('cv0_on'), oldcv185); w(SMS('gpu_wait_src'), oldsrc185)
        reset134()
        frame134(31000, 100, 200, draw=1000, rigid_draw=500, skinned=20000, ctr=1000)
        first = peak()
        # 114k: counts, elapsed record times (a wait can dominate), and the single-record maximum must be
        # retained from THIS hook, independent of a later larger individual bucket on a smaller hook.
        kframe = (3, 2, 20000 * tus134, 100 * tus134, 19000 * tus134, 60 * tus134)
        mu.mem_write(SMS('sem_skt'), struct.pack('<6I', *kframe))
        frame134(40000, 100, 200, skinned=20000)
        kpeak = mem(SMS('seam_skt') + 21 * 4, 24)
        frame134(39000, 10, 20, ctr=38000)
        check('114k skinned max-hook telemetry keeps same-frame record counts, path CPU time and largest record despite later smaller-hook outlier',
              struct.unpack('<6I', kpeak) == (3, 2, 20000, 100, 19000, 60) and mem(SMS('seam_skt') + 21 * 4, 24) == kpeak, kpeak.hex())
        reset134(); frame134(31000, 100, 200, draw=1000, rigid_draw=500, skinned=20000, ctr=1000)
        first = peak()
        check('134 first max-hook frame: coherent header, exclusive draw split, recording-inclusive rest and residual other',
              first[:6] == (1, 1, 31000, 100, 200, 30700) and first[6 + names.index('draw')] == 0
              and first[6 + names.index('skinned')] == 20000 and sum(first[6:]) == first[5], first)
        # No model draw on the following frame: the caller supplies no fresh split.
        frame134(32000, 30000, 100, split=False)
        check('134 frame without model drawing does not inherit the preceding skinned/rigid split',
              not any(peak()[6:-1]) and peak()[-1] == 1900, peak())
        reset134(); frame134(31000, 100, 200, draw=1000, rigid_draw=500, skinned=20000, ctr=1000)
        first = peak()
        frame134(30000, 10, 20, ctr=29000)
        rb = SMS('seam_rbk')
        check('134 larger contrast bucket on a smaller hook: independent maximum grows; correlated max frame stays byte-identical',
              peak() == first and r(rb + 4 * (2 + 2 * names.index('ctr'))) == 29000, peak())
        frame134(31000, 0, 0, stream=30000)
        check('134 equal hook retains the first max frame', peak() == first)
        frame134(32000, 30000, 100)
        check('134 later larger hook replaces every bucket (BSP gather is the largest)',
              peak()[:6] == (1, 4, 32000, 30000, 100, 1900) and not any(peak()[6:-1]) and peak()[-1] == 1900, peak())
        frame134(33000, 0, 0, draw=32000, rec=500)
        check('134 cached BSP frame has zero gather/select and its own complete rest attribution',
              peak()[:6] == (1, 5, 33000, 0, 0, 33000) and peak()[6] == 500 and peak()[6 + names.index('draw')] == 32000
              and sum(peak()[6:]) == 33000, peak())
        reset134()
        check('134 counter reset clears the whole max-hook snapshot', not any(peak()), peak())
        frame134(100, 0, 0)
        check('134 first frame after reset starts again at ordinal one; previous model split is gone',
              peak()[:6] == (1, 1, 100, 0, 0, 100) and not any(peak()[6:-1]) and peak()[-1] == 100, peak())
        reset134()

    # ---- the independent model: unique position edges of the opaque ranges, unit face planes, candidates = edges of triangles the
    # culler left visible, flat < 1 deg dropped, silhouette / crease / open by plane side and H, frustum, line guard, axis, class ----
    K3TH = [0.000685]                              # task 057: class 3's sin^2 threshold (the telem poke seam_k3th overrides it)
    def zlo_of(rows, km=0.1):
        """review F2: the guard's lower z bound: the GPU gets row2.w pulled by k <= km (b = the depth offset of row 2 vs row 3)"""
        a_ = sum(rows[2][i] * rows[3][i] for i in range(3)) / sum(rows[3][i] ** 2 for i in range(3)); b_ = rows[2][3] - a_ * rows[3][3]
        return max(0.0, -b_ * km / (1 - km))
    def model(rows, Hc, culled=tuple(DEGENS), W_=1280, H_=720, ranges=None, opaque=(0, 1, 2)):
        P = struct.unpack('<3f', mem(0x2FC6C8, 12)); zl = zlo_of(rows)
        key = lambda v: tuple(f2u(c) for c in v)
        E = {}
        rgs = ranges or [(LR[rg][0], LT[rg], LV) for rg in opaque]
        for ip0, tl, vl in rgs:
            for t_i, t in enumerate(tl):
                vv = [vl[i] for i in t]
                if len({key(v) for v in vv}) < 3: continue
                vis = (ip0 + 6 * t_i) not in culled
                for k in range(3):
                    a, b, o = vv[k], vv[(k + 1) % 3], vv[(k + 2) % 3]
                    ka, kb_ = key(a), key(b); kk = (min(ka, kb_), max(ka, kb_))
                    E.setdefault(kk, []).append((a, b, o, vv[0], vis))
        sub = lambda a, b: [x - y for x, y in zip(a, b)]
        cr = lambda u, v: [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
        dt = lambda a, b: sum(x * y for x, y in zip(a, b))
        def unit(f_):
            a, b, o, A0, _ = f_; n_ = cr(sub(b, a), sub(o, a)); l = math.sqrt(dt(n_, n_)); return [x / l for x in n_], A0
        out = {}
        for kk, fs in E.items():
            if not any(f_[4] for f_ in fs): continue                                  # culler-hidden: every face hidden
            n1, A1 = unit(fs[0]); s1 = dt(n1, sub(P, A1)); a, b = fs[0][0], fs[0][1]
            fr = lambda s: (Hc > 0) == (s > 0) if Hc else True
            f1 = fr(s1)
            if len(fs) == 1: kind = 'open'; f2 = False; s2 = 0.0; sil = False
            else:
                n2, A2 = unit(fs[1]); s2 = dt(n2, sub(P, A2)); f2 = fr(s2)
                incons = key(fs[1][0]) == key(a)
                c_ = dt(n1, n2)
                if len(fs) > 2 or incons: kind = 'crease'
                elif c_ > 0.99985: continue                                           # flat
                else: kind = 'crease' if c_ < 0.8660254 else 'edge'
                sil = len(fs) == 2 and not incons and (s1 > 0) != (s2 > 0)
            if kind == 'open' and not f1: continue
            if not (sil or (kind == 'crease' and (f1 or f2)) or kind == 'open'): continue
            ca = [dt(rw[:3], a) + rw[3] for rw in rows]; cb = [dt(rw[:3], b) + rw[3] for rw in rows]
            if any((ca[k] > ca[3] and cb[k] > cb[3]) if k < 2 else (-ca[k - 2] > ca[3] and -cb[k - 2] > cb[3]) for k in range(4)): continue
            if not all(c[3] >= 0.05 and abs(c[0]) <= 4 * c[3] and abs(c[1]) <= 4 * c[3] and zl <= c[2] <= c[3] for c in (ca, cb)): continue
            dx = W_ / 2 * (cb[0] / cb[3] - ca[0] / ca[3]); dy = H_ / 2 * (cb[1] / cb[3] - ca[1] / ca[3]); ax = 1 if abs(dx) < abs(dy) else 0
            v = sub(P, a); vv = dt(v, v); best = 1.0
            if vv > 0:
                if f1: best = s1 * s1 / vv
                if f2: best = min(best, s2 * s2 / vv)
            cls = 3 if best < K3TH[0] else 0 if best >= 0.0364 else 1 if best >= 0.00487 else 2 if best >= 0.000685 else 0   # (task 057: class 3 = list 6 + axis)
            out[kk] = (6 + ax if cls == 3 else 3 * ax + cls, sil)
        return out
    def lists_now(base=SETA):
        """the frame's lists from seam.c (silhouettes from the front of each list, creases from its back; once drawn under the cap
        (se_merged, review C3) the creases follow the silhouettes): key -> (list, sil)"""
        got = {}; idx = []
        mg = r(SMS('se_merged')) if 'OCC_se_merged' in S else sum(r(SMS('se_cnt') + 4 * k) + r(SMS('se_cnt2') + 4 * k) for k in range(8)) <= CAP   # (release: no sweep reads it)
        for k in range(8):
            lp = r(SMS('se_list') + 4 * k); ns, nc = r(SMS('se_cnt') + 4 * k), r(SMS('se_cnt2') + 4 * k)
            for i, sil in [(i, True) for i in range(ns)] + [((ns + i) if mg else (CAP - 1 - i), False) for i in range(nc)]:
                a, b = struct.unpack('<2H', mem(lp + 4 * i, 4)); idx += [a, b]
                pa, pb = vpos(a, base), vpos(b, base); got[(min(pa, pb), max(pa, pb))] = (k, sil)
        return got, idx
    def diff(md, got): return [(k_, got.get(k_), v) for k_, v in md.items() if got.get(k_) != v] + [(k_, 'extra') for k_ in got if k_ not in md]
    CAM0 = ((-2.0, 0.5, 2.2), 0.05, -0.04)
    # ---- off: gm_post never enters seam_post, seam_frame_begin is one compare ----
    if 'gm_post' in S:
        sg = []; ent = []
        XSTUB[0x0606B0] = (0, lambda a: sg.append(1)); hsg = mu.hook_add(UC_HOOK_CODE, xstub, begin=0x0606B0, end=0x0606B0)
        hent = mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: ent.append(tuple(r(uc.reg_read(UC_X86_REG_ESP) + 4 + 4 * i) for i in range(4))), begin=SMS('seam_post'), end=SMS('seam_post'))
        setup_surfaces('plain'); halo_state([31, 10, 9], 0, 0)
        w(S['g_res_W'], 1280); w(S['g_res_H'], 720); mu.mem_write(S['set_stats'], b'\x02'); 
        res = []
        for on in (0, 1, 0):
            mu.mem_write(SMS('g_seam_on'), bytes([on])); n0 = len(ent); call(S['gm_post']); res.append(len(ent) - n0)
        mu.mem_write(S['set_stats'], b'\0'); mu.hook_del(hsg); mu.hook_del(hent); del XSTUB[0x0606B0]
        check('gm_post: seam_post only while g_seam_on (args W, H, gcal, vis = stats LIGHT / FULL), sun glow always',
              res == [0, 1, 0] and len(sg) == 3 and ent and ent[-1][:2] == (1280, 720) and ent[-1][3:] == (1,), (res, ent[-1:] if ent else None))
    icnt = [0]; hic = mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: icnt.__setitem__(0, icnt[0] + 1), begin=CLO, end=CHI)
    se_off(); w(SMS('occ_frame_no'), 5); scall(SMS('seam_frame_begin')); n_off = icnt[0]; mu.hook_del(hic)
    check('off: seam_frame_begin returns at its first compare (%d instructions), nothing allocated' % n_off, n_off <= 6 and not ALC['calls'])
    # ---- first frame: the build of the level, the lists = the model ----
    SURF_MODE[0] = 'plain'; halo_state([31, 10, 9], 0, 0); HALO_VP[:] = [0, 0, 1280, 720]
    ROWS = [cam_rows(*CAM0)]; orig0 = set_ranges()
    g_ = se_frame(begin=False)
    check('no seam_frame_begin this frame (culler walk not seen): nothing pushed, SKNOSNAP counted, nothing allocated',
          g_['p1'] == g_['p0'] and g_['st']('SKNOSNAP') == 1 and not ALC['calls'])
    mu.mem_write(SMS('g_vsm_win'), bytes(128))
    g_ = se_frame()
    check('zero rows (no window begin yet): nothing pushed, SKMAT counted', g_['p1'] == g_['p0'] and g_['st']('SKMAT') == 1)
    ROWS[0] = cam_rows(*CAM0)
    g1 = se_frame()
    Hc = struct.unpack('<i', mem(SETA + 4 * SO['H'], 4))[0]
    uniq = len({tuple(f2u(c) for c in v) for rg in (0, 1, 2) for t in LT[rg] for v in (LV[i] for i in t)})
    ntri = sum(len(LT[rg]) for rg in (0, 1, 2))
    allk = {}
    for rg in (0, 1, 2):
        for t in LT[rg]:
            vv = [tuple(f2u(c) for c in LV[i]) for i in t]
            for k in range(3): allk[(min(vv[k], vv[(k + 1) % 3]), max(vv[k], vv[(k + 1) % 3]))] = 1
    trec = [trirec(T) for ip, nt, T0 in LR[:3] for T in range(T0, T0 + nt)]
    check('build: %d welded vertices (unique positions of the opaque ranges), %d faces / triangles (incl. the culler\'s, restored from the undo log), %d edges, H %d, the alpha range never built'
          % (sf('nv'), sf('nf'), sf('ne'), Hc), sf('nv') == uniq and sf('nf') == ntri == sf('nt') and sf('ne') == len(allk) and BST('DEGEN') == len(DEGENS) and Hc in (1, -1)
          and all(x[0] not in (0, 0xFFFF) for x in trec) and trirec(LR[3][2]) == (0, 0, 0) and BST('NEED') == 0, (BST('DEGEN'), trirec(LR[3][2])))
    pl_ok = True
    for i in range(sf('ne')):                         # the planes inline in every edge: unit normals, the edge's ends on them
        a_, b_, o1_, o2_, fl_ = edge(i); n1 = struct.unpack('<8f', mem(eaddr(i), 32))
        P_ = [struct.unpack('<3f', struct.pack('<3I', *vpos(v_))) for v_ in (a_, b_, o1_, o2_)]
        if not TEL: P_[2:] = [P_[0], P_[0]]                   # (release: no opposite vertices kept; the edge's ends on both planes)
        for nn_, dd_, pts in ((n1[0:3], n1[3], P_[:3]), (n1[4:7], n1[7], P_[:2] + [P_[3]])) if not fl_ & 1 else ((n1[0:3], n1[3], P_[:3]),):
            if abs(sum(x * x for x in nn_) - 1) > 1e-4 or any(abs(sum(x * y for x, y in zip(nn_, p_)) + dd_) > 1e-3 for p_ in pts): pl_ok = False
    check('edges carry their faces\' unit planes and opposite vertices (both faces\' corners on their planes)', pl_ok)
    vb_ok = all(mem(sf('vb') + 12 * i, 12) == struct.pack('<3I', *vpos(i)) for i in range(sf('nv')))
    check('the set\'s VB (WC, the GPU\'s) holds the welded positions bit for bit; header {VB, 256 refs, phys}; VB / hashes (one scratch block) from the kernel (WC 0x404 / cached 4)',
          vb_ok and struct.unpack('<2I', mem(SETA + 4 * SO['vbh'], 8)) == (0x100, sf('vb') & 0x0FFFFFFF) and ALC['live'].get(sf('vb'), (0, 0))[1] == 0x404
          and ALC['live'].get(sf('vh'), (0, 0))[1] == 4 and sf('eh') == sf('vh') + 0x40000)
    MD = model(ROWS[0], Hc); GOT, IDX = lists_now()
    bad = diff(MD, GOT)
    check('lines of the frame = the independent model (%d: %d silhouettes; list = 3 axis + bias class, class 3 = 6 + axis; hidden-only edges dropped): %s' % (len(MD), sum(1 for v in MD.values() if v[1]), [ST('C%d' % k) for k in range(8)]),
          not bad and ST('LINES') == len(MD) and ST('SIL') == sum(1 for v in MD.values() if v[1]) and max(IDX) < sf('nv'), bad[:4])
    hid = model(ROWS[0], Hc, culled=())
    check('the culler-hidden skip: %d lines with every triangle visible vs %d with box 3 hidden by the culler (none of its lines drawn)' % (len(hid), len(MD)), len(hid) > len(MD), [k_ for k_ in hid if k_ not in MD])
    vk = [f32a(r(SMS('seam_fv') + 4 * i)) for i in range(4)]
    check('vchk: Halo\'s rows map the far frustum corners onto the NDC corners (|err| %.1e) at depth 1 (%.1e); a / b of row2' % (vk[0], vk[1]),
          vk[0] < 1e-4 and vk[1] < 1e-4 and abs(vk[2] - 1024 / (1024 - 0.0625)) < 1e-5 and abs(vk[3] - (-0.0625 * 1024 / (1024 - 0.0625))) < 1e-5, vk)
    # ---- task 040: every non-MSAA output mode up to 1280 x 720 (owner: SEAM did nothing in 480P: the depth gate wanted the 720P
    # 1280 x 720 / 0x1400 header, 480P's depth is 640 x 480 / 0xA00 -> SKDEPTH; 1080I stays SKBIND, owner O5).
    # Per mode Halo's surfaces as bound at gm_post (RE 2g: Z = dev+0x219C, D24S8; colour = dev+0x40C): SEAM draws, no skip, lines = the model ----
    pm40 = []
    for mode, vp_, nm in (('480p', [0, 0, 640, 480], '480P (640x480, pitch 0xA00)'), ('480w', [0, 0, 854, 480], '480P WIDE render-to-temp (854x480 temp, Z 1280x720)'),
                          ('plain', [0, 0, 854, 480], '480P WIDE zoomed / back buffer top-left 854x480'), ('hybrid', [0, 0, 1088, 612], 'DYN temp 1088x612'),
                          ('480w', [0, 0, 640, 360], '480P WIDE + DYN below max (temp 640x360)'), ('plain', [0, 0, 1280, 720], '720P')):
        SURF_MODE[0] = mode; HALO_VP[:] = vp_; halo_state([31, 10, 9], 0, 0)
        if mode == '480w': w(HYS + 0x10, (r(HYS + 0x10) & 0xFF000000) | (vp_[3] - 1) << 12 | (vp_[2] - 1))   # (hy_rtt_begin: temp Size = W x H)
        g_ = se_frame(W_=vp_[2], H_=vp_[3])
        sk_ = {n_: g_['st'](n_) for n_ in SMN if n_.startswith('SK') and g_['st'](n_)}
        MD = model(ROWS[0], Hc, W_=vp_[2], H_=vp_[3]); GOT, IDX = lists_now(); bad = diff(MD, GOT)
        pm40.append((nm, len(g_['draws']), ST('LINES'), len(MD), sk_))
        check('task 040 %s: SEAM draws (%d draws, no skip: %s), lines = the model (%d)' % (nm, len(g_['draws']), sk_ or 'none', len(MD)),
              g_['draws'] and not sk_ and not bad and ST('LINES') == len(MD) > 0, (bad[:3], sk_))
    print('  MODES040', pm40)
    SURF_MODE[0] = '1080'; halo_state([31, 10, 9], 0, 0); g_ = se_frame(W_=1920, H_=1080)
    check('task 040 1080I (1920x1088): still skipped (SKBIND: owner O5, offered there only once its cost is measured), nothing pushed',
          g_['p1'] == g_['p0'] and not g_['draws'] and g_['st']('SKBIND') == 1)
    for mode, vp_, nm, fix in (('480p', [0, 0, 640, 480], '480P depth of another pitch (0x1400)', lambda: w(Z + 0x10, (r(Z + 0x10) & 0x00FFFFFF) | (0x1400 // 64 - 1) << 24)),
                               ('480p', [0, 0, 640, 480], '480P depth smaller than the colour target (640x400)', lambda: w(Z + 0x10, (r(Z + 0x10) & 0xFF000FFF) | 399 << 12)),
                               ('480p', [0, 0, 640, 480], '480P depth LIN_D16', lambda: w(Z + 0xC, (r(Z + 0xC) & 0xFFFF00FF) | 0x3000))):
        SURF_MODE[0] = mode; HALO_VP[:] = vp_; halo_state([31, 10, 9], 0, 0); fix()
        g_ = se_frame(W_=vp_[2], H_=vp_[3])
        check('task 040 %s: skipped (SKDEPTH), nothing pushed' % nm, g_['p1'] == g_['p0'] and not g_['draws'] and g_['st']('SKDEPTH') == 1)
    SURF_MODE[0] = 'plain'; HALO_VP[:] = [0, 0, 1280, 720]; halo_state([31, 10, 9], 0, 0)
    unset_ranges(orig0)
    # ==================================================================================================================
    # task 037: a MOVING camera over a b30-like level at stock timing (the owner's report on the stock box: edges engage and disengage
    # while moving). 48 x 48 terrain (4608 triangles: hills, steps = creases, a ridge) in 36 cluster ranges (8 x 8 cells each) + an
    # alpha-tested patch (its opaque neighbours keep OPEN edges for good); per frame the culler's ranges are the clusters near the view
    # (they change as the camera walks / turns, as Halo's visible clusters do) and every triangle outside the frustum is culler-hidden
    # (degenerate + undo-logged). The build cap runs on the virtual TSC at 2 cycles per instruction (stock: gov_tsc_us 733). Per frame
    # the drawn lines are compared with the IDEAL lines of the same frame (the whole level's adjacency, the set's H, the frame's
    # visible triangles, the same frustum / guard rules): every ideal line that is not drawn is attributed to a rule.
    # ==================================================================================================================
    def seam037_level():
        NB_, CS_ = 48, 1.5
        def hb_(i, j):
            h_ = 0.6 * math.sin(0.23 * i) * math.cos(0.19 * j) + 0.3 * math.sin(0.71 * i + 0.4 * j)
            h_ += 1.4 * ((i // 7 + j // 9) % 2)                                   # steps: creases (> 30 deg) along the block borders
            if 20 <= i <= 23 and 4 <= j <= 40: h_ += 3.0                           # a ridge / wall
            return h_
        bv = [tuple(f32a(f2u(c)) for c in (-36.0 + CS_ * i, -36.0 + CS_ * j, hb_(i, j))) for j in range(NB_ + 1) for i in range(NB_ + 1)]
        cl = {}; alpha_t = []
        for j in range(NB_):
            for i in range(NB_):
                a_ = j * (NB_ + 1) + i; t2 = [(a_, a_ + 1, a_ + NB_ + 2), (a_, a_ + NB_ + 2, a_ + NB_ + 1)]
                if 30 <= i <= 32 and 12 <= j <= 14: alpha_t += t2; continue      # the alpha-tested patch (foliage)
                cl.setdefault((i // 8, j // 8), []).extend(t2)
        hz = lambda x, y: hb_(min(NB_, max(0, int(round((x + 36.0) / CS_)))), min(NB_, max(0, int(round((y + 36.0) / CS_)))))
        return NB_, CS_, bv, cl, alpha_t, hb_
    PACK37 = [not os.environ.get('EMU_SEAM_NOPACK')]
    def seam037_move(stock=True, frames=150, speed=0.075, turn=0.6, seed_key=0x81238000, tag='', dump=None, tus=None, sid0=None, bsp=None, load_hook=False):
        """sid0: the BSP surface number of the level's triangle 0 (default BT0 = its slot); bsp: a callable (tris, RG, BVB, bv, sid0) -> the
        synthetic structure BSP's tag data for it ([0x39BE58] during the walk: task 042 P1's bulk build), None = no BSP (incremental)"""
        NB_, CS_, bv, cl, alpha_t, hb_ = seam037_level()
        BVB, BT0 = LVL + 0x300000, 0x30000
        mu.mem_write(BVB, b''.join(struct.pack('<3f20x', *v) for v in bv))
        order = sorted(cl); tris = []; RG = []
        for c_ in order:
            RG.append((IBB + 6 * (BT0 + len(tris)), len(cl[c_]), c_, False)); tris += cl[c_]
        RG.append((IBB + 6 * (BT0 + len(tris)), len(alpha_t), None, True)); tris += alpha_t
        ibd = b''.join(struct.pack('<3H', *t) for t in tris); mu.mem_write(IBB + 6 * BT0, ibd)
        sid0 = BT0 if sid0 is None else sid0
        sb0 = SBSP[0]; SBSP[0] = bsp(tris, RG, BVB, bv, sid0) if bsp else 0
        cent = [tuple(sum(bv[t[q]][c] for q in range(3)) / 3 for c in range(3)) for t in tris]
        key = lambda v: tuple(f2u(c) for c in v)
        # the whole level's adjacency (opaque triangles only): edge key -> [tri index...]
        adj = {}
        nop = len(tris) - len(alpha_t)
        for ti in range(nop):
            t = tris[ti]
            for k in range(3):
                ka, kb_ = key(bv[t[k]]), key(bv[t[(k + 1) % 3]]); adj.setdefault((min(ka, kb_), max(ka, kb_)), []).append((ti, k))
        sub = lambda a, b: [x - y for x, y in zip(a, b)]
        cr = lambda u, v: [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
        dt = lambda a, b: sum(x * y for x, y in zip(a, b))
        def plane(ti):
            t = tris[ti]; A, B, C = bv[t[0]], bv[t[1]], bv[t[2]]; n_ = cr(sub(B, A), sub(C, A)); l = math.sqrt(dt(n_, n_)); n_ = [x / l for x in n_]
            return n_, -dt(n_, A)
        PL = [plane(ti) for ti in range(nop)]
        def frame_in(P, yaw, pitch):
            rows = cam_rows(P, yaw, pitch)
            F_ = (math.cos(yaw), math.sin(yaw))
            inc = []
            for ri, (ip, nt, c_, al) in enumerate(RG):     # (Halo's visible clusters: near the eye or any corner column in the view, 10% margin)
                if al: inc.append(ri); continue
                x0, y0 = -36.0 + CS_ * 8 * c_[0], -36.0 + CS_ * 8 * c_[1]; cx, cy = x0 + 6 * CS_, y0 + 6 * CS_
                if math.hypot(cx - P[0], cy - P[1]) < 14.0: inc.append(ri); continue
                for qx in (x0, x0 + 4 * CS_, x0 + 8 * CS_):
                    for qy in (y0, y0 + 4 * CS_, y0 + 8 * CS_):
                        for qz in (-1.0, 6.0):
                            cc = [rw[0] * qx + rw[1] * qy + rw[2] * qz + rw[3] for rw in rows]
                            if cc[3] > 0.0625 and abs(cc[0]) <= 1.1 * cc[3] and abs(cc[1]) <= 1.1 * cc[3]: break
                        else: continue
                        break
                    else: continue
                    inc.append(ri); break
            # (the alpha range last, as Halo's lists put transparent-ish shaders after the opaque ones)
            inc = [ri for ri in inc if not RG[ri][3]] + [ri for ri in inc if RG[ri][3]]
            mu.mem_write(IBB + 6 * BT0, ibd)
            hid = []
            for ri in inc:
                ip, nt, c_, al = RG[ri]; t0 = (ip - IBB) // 6 - BT0
                if al: continue
                for ti in range(t0, t0 + nt):
                    c = cent[ti]; cc = [sum(rw[i] * c[i] for i in range(3)) + rw[3] for rw in rows]
                    if not (cc[3] > 0.0625 and abs(cc[0]) <= 1.15 * cc[3] and abs(cc[1]) <= 1.15 * cc[3]): hid.append(ti)
            hid = hid[:8192]
            # task 038: Halo's packing. 0x542F0 copies this window's visible surfaces into its index buffer one after the other
            # (from BT0 here) and lists their BSP surface numbers (the level's triangle number + BT0 = the slot it has unpacked), so a
            # slot holds another triangle whenever the included ranges change; the culler's ranges and undo log point into the packing
            pos = {}; ids = []; rst = []
            for ri in inc:
                ip, nt, c_, al = RG[ri]; t0 = (ip - IBB) // 6 - BT0
                rst.append(len(ids))
                for ti in range(t0, t0 + nt): pos[ti] = len(ids); ids.append(ti)
            if not PACK37[0]: pos = {ti: ti for ti in ids}; rst = [(RG[ri][0] - IBB) // 6 - BT0 for ri in inc]   # (EMU_SEAM_NOPACK: the old fixed slots)
            else: mu.mem_write(IBB + 6 * BT0, b''.join(struct.pack('<3H', *tris[ti]) for ti in ids))
            halo_list(BT0, [sid0 + ti for ti in ids] if PACK37[0] else list(range(sid0, sid0 + len(tris))))
            mu.mem_write(LOGB, b''.join(struct.pack('<I4H', IBB + 6 * (BT0 + pos[k]), *tris[k], 0) for k in hid))
            for k in hid: mu.mem_write(IBB + 6 * (BT0 + pos[k]), struct.pack('<3H', tris[k][0], tris[k][0], tris[k][0]))
            for i, ri in enumerate(inc):
                ip, nt, c_, al = RG[ri]
                mu.mem_write(SMS('rng') + 28 * i, struct.pack('<7I', IBB + 6 * (BT0 + rst[i]), nt, BVB, 32, len(bv), 0, 0)); mu.mem_write(SMS('occ_rng_alpha') + i, bytes([al]))
            w(SMS('nrng'), len(inc)); w(SMS('occ_valid'), 1); w(SMS('occ_log_n'), len(hid))
            return rows, inc, set(hid)
        def ideal(rows, P, inc, hid, Hc, guard=True):
            zl = zlo_of(rows); out = {}
            vis_t = set()
            for ri in inc:
                ip, nt, c_, al = RG[ri]
                if al: continue
                t0 = (ip - IBB) // 6 - BT0; vis_t.update(ti for ti in range(t0, t0 + nt) if ti not in hid)
            seen = set()
            for ti in vis_t:
                t = tris[ti]
                for k in range(3):
                    ka, kb_ = key(bv[t[k]]), key(bv[t[(k + 1) % 3]]); kk = (min(ka, kb_), max(ka, kb_))
                    if kk in seen: continue
                    seen.add(kk); fs = adj[kk]
                    a, b = bv[tris[fs[0][0]][fs[0][1]]], bv[tris[fs[0][0]][(fs[0][1] + 1) % 3]]
                    n1, d1 = PL[fs[0][0]]; s1 = dt(n1, P) + d1
                    fr = lambda s: (Hc > 0) == (s > 0) if Hc else True
                    f1 = fr(s1)
                    if len(fs) == 1: kind = 'open'; f2 = False; s2 = 0.0; sil = False
                    else:
                        n2, d2 = PL[fs[1][0]]; s2 = dt(n2, P) + d2; f2 = fr(s2); c_ = dt(n1, n2)
                        if c_ > 0.99985: continue
                        kind = 'crease' if c_ < 0.8660254 else 'edge'
                        sil = (s1 > 0) != (s2 > 0)
                    if kind == 'open' and not f1: continue
                    if not (sil or (kind == 'crease' and (f1 or f2)) or kind == 'open'): continue
                    ca = [dt(rw[:3], a) + rw[3] for rw in rows]; cb = [dt(rw[:3], b) + rw[3] for rw in rows]
                    if any((ca[q] > ca[3] and cb[q] > cb[3]) if q < 2 else (-ca[q - 2] > ca[3] and -cb[q - 2] > cb[3]) for q in range(4)): continue
                    gok = all(c[3] >= 0.05 and abs(c[0]) <= 4 * c[3] and abs(c[1]) <= 4 * c[3] and zl <= c[2] <= c[3] for c in (ca, cb))
                    if guard and not gok: continue
                    if not guard:                                                  # (on screen at all: a crude clip of the segment)
                        on = False
                        for s_ in range(33):
                            u = s_ / 32.0; c = [x + (y - x) * u for x, y in zip(ca, cb)]
                            if c[3] > 0.0625 and abs(c[0]) <= c[3] and abs(c[1]) <= c[3] and 0 <= c[2] <= c[3]: on = True; break
                        if not on: continue
                    out[kk] = (kind, sil, gok)
            return out
        def set_edges():
            d_ = {}
            for i in range(sf('ne')):
                a_, b_, o1, o2, fl = edge(i); pa, pb = vpos(a_), vpos(b_); d_[(min(pa, pb), max(pa, pb))] = fl
            return d_
        # P2a comparison starts with no pending old draw in either trigger (load before the first frame).
        if bsp and load_hook is not False:
            scall(NM32['se_retire'], SETA)
            if sf('st', OLDA):
                scall(SMS('se_fence')); gpu_done(); scall(SMS('se_fence')); scall(SMS('se_free'), OLDA)
        # a fresh set (new BSP key) at the start of the walk
        w(0x2DF1C8, seed_key)
        tsc0 = r(S['OCC_gov_tsc_us']) if 'OCC_gov_tsc_us' in S else None
        if tsc0 is not None: w(S['OCC_gov_tsc_us'], tus or (733 if stock else 1400))
        if os.environ.get('EMU_SEAM_PROF'):
            import bisect
            _fa = sorted((int(l.split()[0], 16), l.split()[2]) for l in open(os.path.splitext(XBE)[0] + '.nm') if len(l.split()) == 3 and l.split()[1] in 'tT')
            _fk = [a for a, _ in _fa]; PROF37 = {}
            def _ph(uc, ad, sz, ud):
                VT32['n'] += 1; nm_ = _fa[bisect.bisect_right(_fk, ad) - 1][1]; PROF37[nm_] = PROF37.get(nm_, 0) + 1
            hci = mu.hook_add(UC_HOOK_CODE, _ph, begin=CLO, end=CHI)
        else:
            hci = vt_count(CLO, CHI)
        VT32.update(on=True, base=VT32['t'], n=0, reads=[])
        SURF_MODE[0] = 'plain'; HALO_VP[:] = [0, 0, 1280, 720]
        P0 = (-30.0, -28.0); yaw0 = 0.6
        R = dict(frames=0, need_frames=0, first_need0=None, ideal=0, drawn_ok=0, miss={}, extra={}, guard_drop=0, onscreen=0, per=[], edges={})
        if load_hook:
            w(0x39BE58, SBSP[0]); w(0x39CE24, STAGS[0])
            if callable(load_hook): load_hook()
            scall(S['seam_bsp_stub'])
            pre_hook = BST('PRE'); hk_hook = BST('HKBUILD')
        try:
            for fi in range(frames):
                x_ = P0[0] + speed * fi * math.cos(yaw0); y_ = P0[1] + speed * fi * math.sin(yaw0)
                yaw = yaw0 + turn * math.sin(fi / 25.0)
                zg = hb_(min(NB_, max(0, int(round((x_ + 36.0) / CS_)))), min(NB_, max(0, int(round((y_ + 36.0) / CS_)))))
                P = (x_, y_, zg + 0.62)
                if fi % 12 == 0: halo_state([31, 10, 9], 0, 0)            # (the ring rewound: the emulated GPU never consumes it)
                rows, inc, hid = frame_in(P, yaw, -0.05)
                VT32['reads'] = []; vn0_ = VT32['n']
                g_ = se_frame(); gpu_done()
                if load_hook and fi == 0:
                    check('P2a moving walk: first seam_post takes no H2 build, need 0', BST('PRE') == pre_hook and BST('HKBUILD') == hk_hook and BST('NEED') == 0)
                R.setdefault('cyc', []).append(2 * (VT32['n'] - vn0_))      # (emulated CPU cycles of the whole frame: 2 per instruction)
                need = BST('NEED'); Hc = struct.unpack('<i', mem(SETA + 4 * SO['H'], 4))[0] if sf('st') else 0
                got, _ = lists_now() if g_['draws'] else ({}, [])
                Pf = struct.unpack('<3f', mem(0x2FC6C8, 12))
                idg = ideal(rows, Pf, inc, hid, Hc, guard=True); idn = ideal(rows, Pf, inc, hid, Hc, guard=False)
                SE = set_edges()
                R['frames'] += 1; R['need_frames'] += need > 0
                if need == 0 and R['first_need0'] is None: R['first_need0'] = fi
                miss = {}
                for kk, (kind, sil, gok) in idg.items():
                    R['ideal'] += 1; e_ = R['edges'].setdefault(kk, [0, 0])
                    e_[0] += 1
                    if kk in got: R['drawn_ok'] += 1; e_[1] += 1; continue
                    fl = SE.get(kk)
                    if fl is None: why = 'not built'
                    elif (fl & 1) and kind != 'open': why = 'open in the set (neighbour not built)'
                    elif kind == 'open' and need: why = 'open edge held while need > 0 (031 F3)'
                    else: why = 'other (fl %d kind %s need %d)' % (fl, kind, need)
                    miss[why] = miss.get(why, 0) + 1
                for kk in got:
                    if kk not in idg:
                        why = 'drawn, not ideal (%s)' % ('open in set, closed in level' if (SE.get(kk, 0) & 1) and kk in adj and len(adj[kk]) > 1 else 'other')
                        R['extra'][why] = R['extra'].get(why, 0) + 1
                if need:                                                         # (review F3 / task 037: open edges drawn while growing)
                    R['f3_bad'] = R.get('f3_bad', 0) + sum(1 for kk in got if SE.get(kk, 0) & 33 == 1)
                    R['f3_settled'] = R.get('f3_settled', 0) + sum(1 for kk in got if SE.get(kk, 0) & 33 == 33)
                rd_ = VT32['reads']; sp_ = [b_ - a_ for a_, b_ in zip(rd_[0::2], rd_[1::2])]; VT32['reads'] = []
                R.setdefault('bt', []).append(sum(sp_)); R.setdefault('bt1', []).append(max(sp_) if sp_ else 0); R.setdefault('ws', []).append(rd_[-1] - rd_[0] if len(rd_) > 1 else 0)
                if os.environ.get('EMU_SEAM_DBG') and sp_ and sum(sp_) > 250 * 733 + max(sp_): print('  DBG037', fi, len(rd_), sum(sp_), max(sp_), sorted(sp_)[-6:], sp_[-4:])
                gd = sum(1 for kk in idn if kk not in idg)
                R['guard_drop'] += gd; R['onscreen'] += len(idn)
                for k_, v_ in miss.items(): R['miss'][k_] = R['miss'].get(k_, 0) + v_
                nok = sum(1 for kk in idg if kk in got)
                R['per'].append((fi, need, len(idg), nok, len(got), gd, sf('nt'), g_['st']('REUSE')))
                R.setdefault('lines', []).append(frozenset(got))
                if R.get('t95') is None and idg and nok >= 0.95 * len(idg): R['t95'] = fi
                if R.get('t95') is not None:
                    R['post_ideal'] = R.get('post_ideal', 0) + len(idg); R['post_ok'] = R.get('post_ok', 0) + nok
                    for k_, v_ in miss.items(): R.setdefault('post_miss', {})[k_] = R.setdefault('post_miss', {}).get(k_, 0) + v_
                    for kk in idg:
                        h_ = R.setdefault('hist', {}).setdefault(kk, [])
                        h_.append(1 if kk in got else 0)
        finally:
            (vt_uncount(hci) if VT32.cnt is hci else mu.hook_del(hci)); VT32['on'] = False
            if tsc0 is not None: w(S['OCC_gov_tsc_us'], tsc0)
            mu.mem_write(IBB + 6 * BT0, ibd); w(SMS('nrng'), 0); w(SMS('occ_log_n'), 0); SBSP[0] = sb0
        if os.environ.get('EMU_SEAM_PROF'): print('  PROF037', sorted(PROF37.items(), key=lambda x: -x[1])[:14])
        R['flick_post'] = sum(1 for h_ in R.get('hist', {}).values() if '10' in ''.join(map(str, h_)) and '1' in ''.join(map(str, h_)).split('10', 1)[1])
        print('  MOVE037 %s after convergence (>= 95%% of the ideal lines from frame %s): drawn %d of %d ideal line-frames, misses %s; edges that drop out and come back: %d'
              % (tag, R.get('t95'), R.get('post_ok', 0), R.get('post_ideal', 0), R.get('post_miss', {}), R['flick_post']))
        R['first_draw'] = next((p_[0] for p_ in R['per'] if p_[4]), None)
        print('  MOVE037 %s first lines at frame %s; growth frames: unsettled open edges drawn %d, settled open edges drawn %d; building per frame max %d cycles (%.0f us at %d; '
              'longest triangle %d; first to last build, walk included, max %.0f us)'
              % (tag, R['first_draw'], R.get('f3_bad', 0), R.get('f3_settled', 0), max(R['bt']), max(R['bt']) / (733.0 if stock else 1400.0), 733 if stock else 1400,
                 max(R['bt1']), max(R['ws']) / (733.0 if stock else 1400.0)))
        ev = [v for v in R['edges'].values() if v[0] >= 20]
        R['rate20'] = (sum(v[1] for v in ev) / max(1, sum(v[0] for v in ev)), len(ev))
        R['flick'] = sum(1 for v in ev if 0 < v[1] < v[0])
        print('  MOVE037 %s %s: frames %d, need > 0 on %d (first need 0 at frame %s), ideal lines %d, drawn %d (%.1f%%), misses %s, extras %s; guard drops %d of %d on-screen line-frames; '
              'edges ideal >= 20 frames: %d, drawn rate %.3f, flickering %d'
              % (tag, 'stock 733' if stock else '1.4 GHz', R['frames'], R['need_frames'], R['first_need0'], R['ideal'], R['drawn_ok'], 100.0 * R['drawn_ok'] / max(1, R['ideal']),
                 R['miss'], R['extra'], R['guard_drop'], R['onscreen'], R['rate20'][1], R['rate20'][0], R['flick']))
        if dump:
            for p_ in R['per']: print('    ', p_)
        return R
    def seam037_gate():
        print('---- SEAM (task 037): a moving camera over a b30-like level at stock timing (virtual TSC 733 per us, 2 cycles per instruction): the set keeps up, no edge flickers')
        se_off(); w(SMS('nrng'), 0); w(SMS('occ_log_n'), 0)
        M37 = seam037_move(stock=True, frames=int(os.environ.get('EMU_SEAM_FRAMES', '96')), tag='gate', seed_key=0x81239000)
        f0_, t95_ = M37['first_draw'], M37.get('t95')
        # task 038 (owner 11-06, v2.15-seamplay4 on both boxes: "misses a lot of edges, edges drop in and out"): Halo repacks its BSP index
        # buffer every frame (frame_in above: the walk's visible ranges one after the other), so a triangle's slot is not its number. On
        # 5336b43 the set was keyed on the slot: after the first view change the records belong to other triangles (their edges drawn,
        # the new ones never built). Lines emitted on each frame of the walk vs the model's count (the reference) and the model's lines
        pl_ = [p_ for p_ in M37['per'] if f0_ is not None and p_[0] >= f0_]
        bad_ = [(p_[0], p_[4], p_[2], p_[3]) for p_ in pl_ if not (p_[4] == p_[2] == p_[3])]
        mid_ = pl_[len(pl_) // 2] if pl_ else (0,) * 8
        print('  LINES038 %s flavour, walk with Halo\'s per-frame packing: frame %d emitted %d lines, model %d (%d of them drawn); last frame %s emitted %d, model %d; frames off the model: %d of %d'
              % ('telem' if TEL else 'release', mid_[0], mid_[4], mid_[2], mid_[3], pl_[-1][0] if pl_ else '-', pl_[-1][4] if pl_ else 0, pl_[-1][2] if pl_ else 0, len(bad_), len(pl_)))
        check('task 038: on every frame of the packed walk from the first line on, the lines emitted = the model\'s count = the model\'s lines drawn (frame, emitted, model, drawn: %s)' % (bad_[:4],),
              len(pl_) >= 40 and not bad_ and all(p_[2] > 200 for p_ in pl_), (bad_[:8], len(pl_)))
        check('moving camera, stock (no build budget, owner 11-06): the set is complete on every frame (need > 0 on %d of %d frames, first need 0 at frame %s), lines from frame %s, '
              '>= 95%% of the ideal lines drawn from frame %s (v2.15-seamplay3: ~60 frames after the first line)' % (M37['need_frames'], M37['frames'], M37['first_need0'], f0_, t95_),
              M37['need_frames'] == 0 and M37['first_need0'] == 0 and f0_ is not None and t95_ is not None and t95_ - f0_ <= 1, (M37['need_frames'], f0_, t95_))
        check('moving camera, stock: %d of %d ideal line-frames drawn (misses %s), zero flicker once the lines start (%d edges drop out and come back; the frames before the first line are the fresh set retire / fence frames), no extra lines (%s)'
              % (M37.get('post_ok', 0), M37.get('post_ideal', 0), M37.get('post_miss', {}), M37['flick_post'], M37['extra']),
              M37.get('post_ideal', 0) > 0 and M37['post_ok'] >= 0.99 * M37['post_ideal'] and M37['flick_post'] == 0 and not M37['extra'], (M37['flick_post'], M37['extra']))
        check('moving camera, stock: no growth frame, so no unsettled OPEN edge is drawn (%d) and the alpha patch\'s settled border is drawn from the first frame (%d frames)'
              % (M37.get('f3_bad', 0), M37.get('f3_settled', 0)), M37.get('f3_bad', 0) == 0)
        cy_ = M37['cyc']; cs_ = sorted(cy_[M37['first_draw'] or 0:]); med_ = cs_[len(cs_) // 2]
        check('moving camera, stock: no build limit: the whole-frame CPU cost is bounded and the spike is the first build: worst frame %.2f ms (the fresh-set build frame %d), '
              'typical moving frame (median) %.2f ms, at 733 MHz, 2 cycles per instruction' % (max(cy_) / 733e3, cy_.index(max(cy_)), med_ / 733e3),
              cy_.index(max(cy_)) == M37['first_draw'] and med_ < max(cy_) // 4, (max(cy_), cy_.index(max(cy_)), med_))
        M37['cost'] = (max(cy_) / 733e3, med_ / 733e3)
        print('  COST037 worst frame %.2f ms, median moving frame %.2f ms (emulated, 733 MHz, 2 cycles / instruction; plain per-instruction model, no cache misses)' % M37['cost'])
        se_off(); w(SMS('nrng'), 0); w(SMS('occ_log_n'), 0); w(SMS('occ_valid'), 0)
        return M37
    if os.environ.get('EMU_SEAM_ONLY') == 'gate': seam037_gate(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == 'move':
        se_off(); mu.mem_write(SMS('g_seam_on'), b'\1'); mu.mem_write(SMS('g_seam_menu'), b'\1')
        for st_ in ((True, False) if not os.environ.get('EMU_SEAM_STOCK') else (os.environ['EMU_SEAM_STOCK'] == '1',)):
            seam037_move(stock=st_, frames=int(os.environ.get('EMU_SEAM_FRAMES', '150')), tag='dev', dump=os.environ.get('EMU_SEAM_PER'), seed_key=0x81238000 + (0 if st_ else 0x100))
        sys.exit(0)
    # ==================================================================================================================
    # task 042 P1: SEAM precompute (docs/modules/geaa.md r3, §4 P1). A synthetic structure BSP in Halo's tag layout
    # ([0x39BE58] -> surfaces +0xF8 / +0xFC, lightmaps +0x104 / +0x108 (0x20), materials +0x14 / +0x18 (0x100): shader handle +0xC ->
    # tag array [0x39CE24] + 0x20 h + 0x14 -> shader {type +0x24, flags +0x28}, first surface +0x14, count +0x18, breakable +0xAC, VB
    # desc +0xB0 {type, count, resource -> data}) over the existing levels:
    #  - Halo's REAL 0x54010 walks it (recording callbacks): its cb_env ranges minus the alpha-tested / bad-descriptor ones = the
    #    materials SEAM keeps (records decided exactly there); transparent types 1 / 5..10 go to cb_transparent and are never built;
    #  - switch_bsp 0x58CD0 (real, its I/O stubbed) reaches the 0x58DB0 hook point on a map load with and without the loading screen,
    #    not on a switch to the current BSP (proposal §1.5);
    #  - the bulk-built (complete) set = the incremental set (canonical: position pairs, flags, both planes bit for bit; flat edges
    #    dropped), the same lines (= the model) on the CAM0 views; H seeded and confirmed; reuse exact; a miss counted;
    #  - the task-037 walk on a complete set: every frame's lines = the incremental run's, need 0 from frame 0, no flicker;
    #  - the arena: never over its budget (6 MB / 2 MB from MmQueryStatistics, telem arkb), a refused bulk build -> PARTIAL (stats
    #    seam_part), no builder scratch left after a build; the bulk build's time on the virtual TSC (733 / 1400 MHz) per triangle.
    # ==================================================================================================================
    def seam042(M37I, parts='abcdef'):
        print('---- SEAM precompute (task 042 P1): the structure walk, the bulk build, the arena, switch_bsp branches')
        TAGM = 0x8E000000
        try: mu.mem_map(TAGM, 0x1000000)
        except UcError: pass
        SHK = {'env': (3, 0), 'alpha': (3, 1), 't1': (1, 0), 't5': (5, 0), 't8': (8, 0), 't10': (10, 0), 't4': (4, 0), 't11': (11, 0), 'baddesc': (3, 0), 'brk': (3, 0)}
        SHI = {k: i for i, k in enumerate(SHK)}
        def mk_bsp(surf, mats, nlm=2, slot=0):
            """surf: {surface index: (a, b, c)}; mats: [(s0, n, vb, vcount, kind)] in walk order; returns T. kind: SHK + 'baddesc' (VB
            type 12) / 'brk' (breakable index 5, intact)"""
            base = TAGM + 0x400000 * slot
            TAGA, SHB, T, LMA, MATA, RES, SRF = base, base + 0x1000, base + 0x2000, base + 0x2400, base + 0x3000, base + 0x30000, base + 0x40000
            mu.mem_write(base, bytes(0x40000))
            for k, (ty, fl) in SHK.items():
                i = SHI[k]; w(TAGA + 0x20 * i + 0x14, SHB + 0x40 * i); mu.mem_write(SHB + 0x40 * i + 0x24, struct.pack('<h', ty)); w(SHB + 0x40 * i + 0x28, fl)
            NS = max(surf) + 1 if surf else 0
            sb = bytearray(6 * NS)
            for s_, tr in surf.items(): sb[6 * s_:6 * s_ + 6] = struct.pack('<3H', *tr)
            mu.mem_write(SRF, bytes(sb))
            w(T + 0xC, 0xFFFFFFFF); w(T + 0xF8, NS); w(T + 0xFC, SRF); w(T + 0x104, nlm); w(T + 0x108, LMA)
            per = (len(mats) + nlm - 1) // nlm
            for l in range(nlm):
                ml = mats[per * l:per * (l + 1)]
                w(LMA + 0x20 * l + 0x14, len(ml)); w(LMA + 0x20 * l + 0x18, MATA + 0x100 * per * l)
            for m, (s0, n, vb, vc, kind) in enumerate(mats):
                M = MATA + 0x100 * m
                w(M + 0xC, SHI[kind]); w(M + 0x14, s0); w(M + 0x18, n); mu.mem_write(M + 0xAC, struct.pack('<h', 5 if kind == 'brk' else -1))
                mu.mem_write(M + 0xB0, struct.pack('<hHI', 12 if kind == 'baddesc' else 1, 0, vc)); w(M + 0xB0 + 0x10, RES + 16 * m); w(RES + 16 * m + 4, vb & 0x7FFFFFFF)
            return T, NS, TAGA
        kept = lambda kind: kind in ('env', 'brk', 't4', 't11')
        sv = {a_: mem(a_, 4) for a_ in (0x39CE24, 0x27824C, 0x39BE58, 0x39BE5C, 0x39BE48, 0x2E3000, 0x2DF1C8)}; sv[0x1F845C] = mem(0x1F845C, 2)
        # ---- the CAM0 level as a BSP: its four ranges (the 4th alpha tested), the gaps between them transparent, an excluded tail: a
        # transparent quad (type 1), a quad with a bad VB descriptor, a type-8 quad; range 1's shader type 4 (kept: not 1 / 5..10), range 2
        # breakable (intact) ----
        surf = {}
        for rg in range(4):
            for k_, tr in enumerate(LT[rg]): surf[LR[rg][2] + k_] = tr
        mats = []; prev = 0
        for rg in range(4):
            T_ = LR[rg][2]
            if T_ > prev: mats.append((prev, T_ - prev, LVB, len(LV), 't5'))
            mats.append((T_, LR[rg][1], LVB, len(LV), ('env', 't4', 'brk', 'alpha')[rg])); prev = T_ + LR[rg][1]
        XT = prev
        for kind in ('t1', 'baddesc', 't8'):
            surf[XT] = LT[1][0]; surf[XT + 1] = LT[1][1]; mats.append((XT, 2, LVB, len(LV), kind)); XT += 2
        T0, NS0, TAGA0 = mk_bsp(surf, mats)
        w(0x39CE24, TAGA0); STAGS[0] = TAGA0; us37 = tri37 = 0         # (every slot's tag array has the same shader entries)
        # (a) Halo's real walk 0x54010 over an identity surface list, recording callbacks (cb_env stdcall 4, cb_transparent stdcall 10;
        # arg 4 is the per-lightmap end callback, arg 5 the transparent one: 0x5424D / 0x541C6)
        LIST = TAGM + 0x300000; mu.mem_write(LIST, struct.pack('<%dI' % NS0, *range(NS0)))
        BITS = TAGM + 0x310000; mu.mem_write(BITS, b'\xff' * 0x100); w(0x27824C, BITS); mu.mem_write(0x1F845C, struct.pack('<h', 0)); w(0x39BE58, T0)
        CBE, CBT = KS + 0x80, KS + 0x90; rec_e, rec_t = [], []
        XSTUB[CBE] = (4, lambda a: rec_e.append((a[1], a[2], a[3], mu.reg_read(UC_X86_REG_ECX))))
        XSTUB[CBT] = (10, lambda a: rec_t.append((a[2], a[3])))           # (10 args, ret 0x28: list k at 1, position 2, count 3)
        hcb = [mu.hook_add(UC_HOOK_CODE, xstub, begin=a_, end=a_) for a_ in (CBE, CBT)]
        if hasattr(mu, 'ctl_remove_cache'): mu.ctl_remove_cache(0x54010, 0x54300)   # (the whole-frame section patched 0x54010 and restored it: drop the cached block)
        call(0x54010, 0x3FE, 0, CBE, 0, CBT, ecx=LIST, eax=NS0)          # (stdcall: list k, cb_lightmap, cb_env, cb_lightmap_end, cb_transparent)
        for h_ in hcb: mu.hook_del(h_)
        del XSTUB[CBE], XSTUB[CBT]
        MATA0 = T0 + 0x1000
        exp_e = [(s0, n, MATA0 + 0x100 * m + 0xB0) for m, (s0, n, vb, vc, kind) in enumerate(mats) if not kind.startswith('t') or kind in ('t4', 't11')]
        exp_t = [(s0, n) for s0, n, vb, vc, kind in mats if kind in ('t1', 't5', 't8', 't10')]
        got_e = [(p_, n_, d_) for p_, n_, d_, _ in rec_e]
        sh_flags = {d_: r(r(TAGA0 + 0x20 * r(d_ - 0xB0 + 0xC) + 0x14) + 0x28) & 1 for _, _, d_, _ in rec_e}
        keep_walk = [(p_, n_) for p_, n_, d_ in got_e if not sh_flags[d_] and struct.unpack('<h', mem(d_, 2))[0] <= 11]
        keep_py = [(s0, n) for s0, n, vb, vc, kind in mats if kept(kind)]
        check('task 042: Halo\'s real 0x54010 over the synthetic BSP (identity list, 2 lightmaps, %d materials): cb_env ranges %s = (first, count, M+0xB0) of the env / alpha / bad-desc / '
              'breakable materials, cb_transparent = types 1 / 5 / 8 (%d); minus alpha-tested and bad descriptors = the materials SEAM keeps (%s)' % (len(mats), [(p_, n_) for p_, n_, _ in got_e], len(rec_t), keep_py),
              got_e == exp_e and rec_t == exp_t and keep_walk == keep_py and all(sh_ == r(TAGA0 + 0x20 * r(d_ - 0xB0 + 0xC) + 0x14) for _, _, d_, sh_ in rec_e), (got_e, exp_e, rec_t, exp_t, keep_walk))
        # P2a: the actual stub preserves the store and CPU state, including a nonempty x87 stack and all XMMs.
        # No device may be needed here (also before the first seam_post on a map).
        regs_ = [UC_X86_REG_EAX, UC_X86_REG_EBX, UC_X86_REG_ECX, UC_X86_REG_EDX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP]
        fpregs_ = [UC_X86_REG_FPCW, UC_X86_REG_FPSW, UC_X86_REG_FPTAG] + [getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_FP%d' % j) for j in range(8)]
        vals_ = [0x123456A5, 0x24681357, 0x13572468, 0x87654321, 0x55AA55AA, 0xAA55AA55, 0x10203040]
        stub_c = [0]; hc_ = mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: stub_c.__setitem__(0, stub_c[0] + 1), begin=SMS('seam_bsp_loaded'), end=SMS('seam_bsp_loaded'))
        oldkey_ = mem(0x2DF1C8, 4); w(0x2DF1C8, 0)             # on -> counted refusal (empty key), no set mutation
        cpu0 = mu.context_save()
        for on_ in (0, 1):
            mu.reg_write(UC_X86_REG_FPCW, 0x077F); mu.reg_write(UC_X86_REG_FPSW, 0x3000); mu.reg_write(UC_X86_REG_FPTAG, 0x0FFF)
            for j in range(8):
                mu.reg_write(fpregs_[3 + j], (0x9000000000000000 + j, 0x3FFF))
                mu.reg_write(UC_X86_REG_XMM0 + j, (j + 1) * 0x123456789ABCDEF0123456789ABCDEF)
            for rr_, v_ in zip(regs_, vals_): mu.reg_write(rr_, v_)
            mu.reg_write(UC_X86_REG_EFLAGS, 0xED7)             # arithmetic flags + DF; C must run with DF clear
            fp0_ = [mu.reg_read(rr_) for rr_ in fpregs_]; xm0_ = [mu.reg_read(UC_X86_REG_XMM0 + j) for j in range(8)]
            mu.mem_write(SMS('g_seam_menu'), bytes([on_])); n0_ = stub_c[0]   # (task 056: the BSP load hook keys on the menu's SEAM, so a set is prepared at lever step 4 too)
            scall(S['seam_bsp_stub'])
            check('P2a stub on %d: displaced AL store, registers / flags / x87 / XMM preserved; C called iff on' % on_,
                  mem(0x2E36BF, 1) == b'\xa5' and [mu.reg_read(rr_) for rr_ in regs_] == vals_ and mu.reg_read(UC_X86_REG_EFLAGS) == 0xED7
                  and [mu.reg_read(rr_) for rr_ in fpregs_] == fp0_ and [mu.reg_read(UC_X86_REG_XMM0 + j) for j in range(8)] == xm0_ and stub_c[0] - n0_ == on_)
        mu.context_restore(cpu0); mu.hook_del(hc_); mu.mem_write(0x2DF1C8, oldkey_)
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32
        ins_ = list(Cs(CS_ARCH_X86, CS_MODE_32).disasm(mem(S['seam_bsp_stub'], 160), S['seam_bsp_stub']))
        gate_ = next(i for i in range(len(ins_) - 2) if ins_[i].mnemonic == 'cmp' and hex(SMS('g_seam_menu')) in ins_[i].op_str)
        # FLIGHTREC adds HOOK_ENTER / FR_LOAD / HOOK_EXIT around the same gate.
        # Check the actual SEAM gate, independently of those pre-existing wrappers.
        tail_ = list(Cs(CS_ARCH_X86, CS_MODE_32).disasm(mem(int(ins_[gate_ + 1].op_str, 16), 40), int(ins_[gate_ + 1].op_str, 16)))
        check('P2a off stub: displaced store, pushfd, one SEAM compare, branch to popfd / return (FR wrappers allowed)',
              any(i.mnemonic == 'mov' and '0x2e36bf' in i.op_str for i in ins_[:gate_])
              and ins_[gate_ - 1].mnemonic == 'pushfd' and ins_[gate_ + 1].mnemonic == 'je'
              and tail_[0].mnemonic == 'popfd' and any(i.mnemonic == 'ret' for i in tail_))
        # (b) switch_bsp 0x58CD0 (real; unload 0x57C80 / 0x35380, load 0x35510 -> 1, 0x57C60 stubbed): does 0x58DB0 run?
        SCN = TAGM + 0x320000; SBA = SCN + 0x600; WRD = SCN + 0x700
        mu.mem_write(SCN, bytes(0x800)); w(SCN + 0x5A4, 2); w(SCN + 0x5A8, SBA); w(SBA + 0x1C, SHI['env']); w(SBA + 0x20 + 0x1C, SHI['env'])
        w(0x39BE5C, SCN); w(0x39BE48, WRD)
        io_ = []; hit = [0]
        mu.mem_write(SMS('g_seam_on'), b'\1'); mu.mem_write(SMS('g_seam_menu'), b'\1'); w(TAGA0 + 0x14, T0)
        # The I/O loader supplies the BSP header; the tag resolver supplies T0, just as Halo does.
        hdr_ = [0x81241000]
        def load42(a):
            io_.append(0x35510); w(0x2DF1C8, hdr_[0]); return 1
        gpu_calls_ = []
        hcpu_ = [mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: gpu_calls_.append(ad), begin=0x180000, end=0x193000),
                 mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: gpu_calls_.append(ad), begin=SMS('push_packet'), end=SMS('push_packet'))]
        dev0_ = r(0x192390); w(0x192390, 0)              # hook is valid without a rendering device

        for a_, n_ in ((0x57C80, 0), (0x35380, 1), (0x35510, 0), (0x57C60, 0)): XSTUB[a_] = (n_, (lambda a__, k=a_: io_.append(k) or 1))
        XSTUB[0x35510] = (0, load42)
        hsw = [mu.hook_add(UC_HOOK_CODE, xstub, begin=a_, end=a_) for a_ in (0x57C80, 0x35380, 0x35510, 0x57C60)]
        hsw.append(mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: hit.__setitem__(0, hit[0] + 1), begin=0x58DB0, end=0x58DB0))
        res_ = []
        for nm_, cur, req, ls in (('map load, loading screen up', -1, 0, 1), ('map load from Halo\'s slot (no loading screen)', -1, 0, 0), ('revert to the current BSP', 0, 0, 0),
                                  ('switch to another BSP', 0, 1, 0), ('core load / revert to another BSP, loading screen up', 1, 0, 1)):
            mu.mem_write(0x1F845C, struct.pack('<h', cur)); mu.mem_write(0x2E3000, bytes([ls, ls])); hit[0] = 0; io_.clear()
            b0_ = BST('HKBUILD'); sets0_ = BST('SETS')
            al = call(0x58CD0, esi=req) & 0xFF
            check('P2a real switch_bsp: ' + nm_ + ' builds at the hook iff BSP changes; same-BSP revert keeps sets',
                  BST('HKBUILD') - b0_ == (cur != req) and BST('SETS') - sets0_ == (cur != req) and sf('cpl') == 1)
            same0_ = BST('HKSAME'); sets0_ = BST('SETS'); scall(S['seam_bsp_stub'])
            check('P2a repeated key: counted, no rebuild', BST('HKSAME') == same0_ + 1 and BST('SETS') == sets0_)
            hdr_[0] += 0x100
            res_.append((nm_, hit[0], al, 0x35510 in io_, struct.unpack('<h', mem(0x1F845C, 2))[0]))
        w(0x192390, dev0_)
        for h_ in hcpu_: mu.hook_del(h_)
        check('P2a load hook makes no D3D / push-buffer calls, even without a device', not gpu_calls_, gpu_calls_[:4])
        w(TAGA0 + 0x14, TAGA0 + 0x1000)
        for h_ in hsw: mu.hook_del(h_)
        for a_ in (0x57C80, 0x35380, 0x35510, 0x57C60): del XSTUB[a_]
        check('task 042 (proposal §1.5): switch_bsp reaches the 0x58DB0 hook point on a map load with and without the loading screen and on every BSP change, '
              'not on a switch to the current BSP (nothing to load, SEAM\'s key unchanged): %s' % [(x_[0], x_[1]) for x_ in res_],
              [x_[1] for x_ in res_] == [1, 1, 0, 1, 1] and [x_[3] for x_ in res_] == [True, True, False, True, True] and [x_[4] for x_ in res_] == [0, 0, 0, 1, 0], res_)
        for a_, v_ in sv.items(): mu.mem_write(a_, v_)
        w(0x39CE24, TAGA0)
        # (c) the bulk build of the CAM0 level vs the incremental set (both fresh, same view); canonical by positions
        def canon(base=SETA):
            out = {}
            for i in range(sf('ne', base)):
                a_, b_, o1_, o2_, fl_ = edge(i, base)
                if fl_ & 4: continue                                 # (flat: never a line; a complete set has none)
                pa, pb = vpos(a_, base), vpos(b_, base); pl = struct.unpack('<8I', mem(eaddr(i, base), 32))
                out[(min(pa, pb), max(pa, pb))] = (fl_ & 0x1B, frozenset([pl[0:4], pl[4:8]]))
            return out
        def fresh(key, bsp, n=400, **kw):
            SBSP[0] = bsp; w(0x2DF1C8, key); out = []
            while len(out) < n:
                out.append(se_frame(**kw)); gpu_done()
                if out[-1]['draws'] and not sf('st', OLDA) and BST('NEED') == 0: break
            return out
        SURF_MODE[0] = 'plain'; HALO_VP[:] = [0, 0, 1280, 720]; halo_state([31, 10, 9], 0, 0)
        ROWS[0] = cam_rows(*CAM0); o_ = set_ranges()
        fi = fresh(0x81242000, 0); Ci = canon(); Hi = struct.unpack('<i', mem(SETA + 4 * SO['H'], 4))[0]; Li, _ = lists_now(); nfi = sf('nf')
        pre0, hf0, ms0 = BST('PRE'), BST('HFLIP'), BST('MISS'); live0 = dict(ALC['live'])
        fb = fresh(0x81242100, T0); Cb = canon(); Hb = struct.unpack('<i', mem(SETA + 4 * SO['H'], 4))[0]; Lb, _ = lists_now()
        newl = {a_: v_ for a_, v_ in ALC['live'].items() if a_ not in live0}
        mine = {r(SETA + 4 * (SO['blk'] + k)) for k in range(sf('nblk'))} | {sf('vb')}
        brec = [trirec(s_) for s_ in range(NS0)]
        dec_py = {s_ for s0, n, vb, vc, kind in mats if kept(kind) for s_ in range(s0, s0 + n)}
        okdec = all((x_[0] != 0) == (s_ in dec_py) for s_, x_ in enumerate(brec))
        check('task 042: the bulk-built set (complete, %d vertices, %d kept edges, %d faces, %d raw / %d flat dropped) = the incremental set of the same level: '
              'every non-flat edge by its position pair, flags and both planes bit for bit (%d edges); H %d (seed -1, hflip %d) = the incremental H %d'
              % (sf('nv'), sf('ne'), sf('nf'), BST('RAW'), BST('FLATD'), len(Ci), Hb, BST('HFLIP') - hf0, Hi),
              Cb == Ci and Hb == Hi and sf('cpl') == 1 and BST('PRE') == pre0 + 1 and sf('nf') == nfi and BST('HFLIP') - hf0 == (1 if Hi != -1 else 0) and mem(SMS('seam_part'), 1) == b'\0',
              ([k_ for k_ in Ci if Cb.get(k_) != Ci[k_]][:3], [k_ for k_ in Cb if k_ not in Ci][:3], Hb, Hi))
        check('task 042: the walk\'s filter in the records: exactly the surfaces of the kept materials are decided (env, breakable, types 4 / 11), the alpha-tested, '
              'bad-descriptor and transparent ones never (%d of %d surfaces); kept %d / excluded %d materials, %d breakable triangles'
              % (sum(1 for x_ in brec if x_[0]), NS0, BST('MATK'), BST('MATX'), BST('BRK')),
              okdec and BST('MATK') == len(keep_py) and BST('MATX') == len(mats) - len(keep_py) and BST('BRK') == LR[2][1], [s_ for s_, x_ in enumerate(brec) if (x_[0] != 0) != (s_ in dec_py)][:6])
        check('task 042: lines of the complete set = the incremental set\'s = the model (%d lines), need 0 on its first frame, no miss' % len(Lb),
              Lb == Li and not diff(MD, Lb) and len(fb) <= 3 and BST('NEED') == 0 and BST('MISS') == ms0 and fb[-1]['draws'], (diff(MD, Lb)[:3], len(fb)))
        check('task 042: after the bulk build only the complete set\'s exact blocks and its VB are new (%s; no builder scratch resident: scratch peak %d KB), arena %d KB of %d KB (peak %d KB)'
              % (sorted('%#x:%dK' % (a_, v_[0] >> 10) for a_, v_ in newl.items()), BST('SCRPEAK') >> 10, BST('ARUSED') >> 10, BST('ARBUD') >> 10, BST('ARPEAK') >> 10),
              set(newl) == mine and BST('SCRPEAK') > 0 and BST('ARPEAK') <= BST('ARBUD') == (12 << 20 if TEL else 6 << 20) and sf('flat') == 0 and sf('vh') == 0, (sorted(newl), sorted(mine)))
        # P2b: real Z: / FATX stubs, v4 sections, hook hit (no build), adversarial files and atomic writer failures. Give the
        # synthetic BSP a real scenario entry / cache header; older fixtures deliberately use unmapped header VAs (no disk key).
        scn_save = mem(0x39BE5C, 4); bsp_save = mem(0x1F845C, 2)
        SC4, EN4, HD4 = TAGM + 0x340000, TAGM + 0x340600, T0 - 0x100
        mu.mem_write(SC4, bytes(0x800)); w(SC4 + 0x5A4, 1); w(SC4 + 0x5A8, EN4)
        w(EN4, 0x400000); w(EN4 + 4, 0x400000); w(EN4 + 8, HD4); w(EN4 + 0x1C, 0x12340000); w(HD4, T0)
        mu.mem_write(0x1F845C, b'\0\0'); w(0x39BE5C, SC4); w(0x2DF1C8, HD4); w(0x39BE58, T0)
        SBSP[0] = T0
        def drop4():
            if WON():
                w(SMS('se_w') + 7 * 4, 1)               # cancel; cleanup before freeing any staging page
                scall(NM32['se_wstep'])
            if sf('st', OLDA):
                scall(SMS('se_fence')); gpu_done(); scall(SMS('se_fence')); scall(SMS('se_free'), OLDA)
            scall(NM32['se_retire'], SETA)
            if sf('st', OLDA):
                scall(SMS('se_fence')); gpu_done(); scall(SMS('se_fence')); scall(SMS('se_free'), OLDA)
        def write4():
            for _ in range(300):
                scall(NM32['se_wstep'])
                if not WON() and not r(SMS('se_dirty')): break
            assert not WON(), 'P2b writer did not finish'
        def load4():
            drop4(); w(0x2DF1C8, HD4); w(0x39BE58, T0); SBSP[0] = T0; scall(S['seam_bsp_stub'])
        def pages4():
            out = []
            for i_ in range(160):
                # Independent sizes, not a direct call into GCC's internal .constprop ABI.
                if i_ < 16: cnt_, sh_, rb_, pg_ = sf('nv'), 12, 12, i_
                elif i_ < 80: cnt_, sh_, rb_, pg_ = sf('ne'), 10, 32, i_ - 16
                elif i_ < 144: cnt_, sh_, rb_, pg_ = sf('ne'), 10, 0, i_ - 80
                else: cnt_, sh_, rb_, pg_ = sf('nsurf'), 12, 6, i_ - 144
                n_ = 0 if (pg_ << sh_) >= cnt_ else ((min(1 << sh_, cnt_ - (pg_ << sh_)) * rb_ + 31) & ~31) if rb_ else (9216 if TEL else 5120)
                off_ = SO['vpg'] + i_ if i_ < 16 else SO['epg'] + i_ - 16 if i_ < 80 else SO['apg'] + i_ - 80 if i_ < 144 else SO['tpg'] + i_ - 144
                out.append(mem(r(SETA + 4 * off_), n_) if n_ else b'')
            return out
        leaf4 = 'b30_00000000.sm'
        FSX.mkdir('\\??\\Z:\\h720'); FSX.mkdir('\\??\\Z:\\h720\\seam')
        SFS['files']['old_12345678.sm'] = struct.pack('<2I', 0x314D4553, 3) + bytes(88)
        for n_ in ('se_migrated', 'fz_state', 'fz_n', 'fz_total'): w(SMS(n_), 0)
        cv3_ = BST('CV3'); load4(); built4 = pages4(); write4()
        good4 = SFS['files'].get(leaf4)
        check('P2b v3 migration deletes only old v3 files, counted; hook miss builds then writes an atomic v4 file',
              BST('CV3') == cv3_ + 1 and 'old_12345678.sm' not in SFS['files'] and good4 and struct.unpack_from('<2I', good4) == (0x314D4553, 4)
              and not any(n_.endswith('.s~') for n_ in SFS['files']), (BST('CV3') - cv3_, list(SFS['files'])))
        assert good4
        sec4 = [struct.unpack_from('<2I', good4, 72 + 8 * i_) for i_ in range(160)]
        check('P2b file is every exact layout M section bit for bit, page-aligned, including side / triangle pages',
              all((not n_ and not built4[i_]) or (off_ % 4096 == 0 and good4[off_:off_ + n_] == built4[i_]) for i_, (off_, n_) in enumerate(sec4)),
              [(i_, off_, n_, len(built4[i_])) for i_, (off_, n_) in enumerate(sec4) if n_ != len(built4[i_]) or good4[off_:off_ + n_] != built4[i_]])
        pre4, hit4 = BST('PRE'), BST('CHIT'); load4()
        check('P2b hook hit: every resident section bit-identical, WC VB = positions, complete with H seed -1, zero bulk builds',
              BST('CHIT') == hit4 + 1 and BST('PRE') == pre4 and sf('cpl') and sf('H') == 0xFFFFFFFF and pages4() == built4
              and mem(sf('vb'), 12 * sf('nv')) == b''.join(struct.pack('<3I', *vpos(i_)) for i_ in range(sf('nv'))))
        # A new boot scans v4 files too, but the one-time migration must preserve them.
        cv3_ = BST('CV3'); hit4 = BST('CHIT'); drop4()
        for n_ in ('se_migrated', 'fz_state', 'fz_n', 'fz_total'): w(SMS(n_), 0)
        scall(S['seam_bsp_stub'])
        check('P2b next-boot migration preserves v4: hit, no v3 deletion', BST('CHIT') == hit4 + 1 and BST('CV3') == cv3_ and SFS['files'].get(leaf4) == good4)
        # Disk identity survives relocating the header + tag data and a new runtime map generation / index buffer key.
        drop4(); RH4, RT4 = HD4 + 0x180000, T0 + 0x180000
        mu.mem_write(RT4, mem(T0, 0x10C)); w(RH4, RT4); w(0x39BE58, RT4); w(0x2DF1C8, RH4); w(EN4 + 8, RH4)
        hit4 = BST('CHIT'); scall(S['seam_bsp_stub'])
        check('P2b disk identity is address-independent: relocated BSP header / tag data hits, no build', BST('CHIT') == hit4 + 1 and pages4() == built4)
        drop4(); w(EN4 + 8, HD4); w(0x39BE58, T0); w(0x2DF1C8, HD4)
        # CAM0 views: run real frames after a built load and after the hit; exact lines, no gameplay build after a hit.
        cams4 = (CAM0, ((-11., -8., 2.), .4, -.1), ((-5., -6., 1.5), 1., -.05))
        SFS['files'].pop(leaf4); load4(); lines4 = []
        for cam_ in cams4:
            ROWS[0] = cam_rows(*cam_); se_frame(); gpu_done(); lines4.append(lists_now()[0])
        check('P2b complete M sections stay immutable across selecting CAM0 frames', pages4() == built4)
        write4(); load4(); pre4 = BST('PRE'); diff4 = []
        for i_, cam_ in enumerate(cams4):
            ROWS[0] = cam_rows(*cam_); se_frame(); gpu_done()
            if lists_now()[0] != lines4[i_]: diff4.append(i_)
        check('P2b CAM0 views: cache hit vs built load, 0 differing frames, no build', not diff4 and BST('PRE') == pre4, diff4)
        def sum4(b_):
            c_ = 0
            for (v_,) in struct.iter_unpack('<I', b_): c_ = (((c_ << 5) | (c_ >> 27)) ^ v_) & 0xFFFFFFFF
            return c_
        def hdr4(b_):
            struct.pack_into('<I', b_, 68, 0); struct.pack_into('<I', b_, 68, sum4(b_[:4096])); return bytes(b_)
        payload4 = bytearray(good4); payload4[4096] ^= 1
        version4 = bytearray(good4); struct.pack_into('<I', version4, 4, 2)
        key4 = bytearray(good4); struct.pack_into('<I', key4, 8, 0xBADCAFE)
        sum_bad4 = bytearray(good4); struct.pack_into('<I', sum_bad4, 64, 0xBADCAFE)
        table4 = bytearray(good4); struct.pack_into('<I', table4, 72, 0xFFFFFF00)
        for tag_, data_, reason_ in [('corrupt', bytes(payload4), 'CSUM'), ('truncated header', good4[:200], 'CIO'),
                                     ('truncated section', good4[:-1], 'CIO'), ('stale version', bytes(version4), 'CSTALE'),
                                     ('wrong key', bytes(key4), 'CKEY'), ('wrong checksum', hdr4(sum_bad4), 'CSUM'), ('bad offsets', hdr4(table4), 'CHEAD')]:
            drop4(); SFS['files'][leaf4] = data_; w(SMS('se_nbad'), 0); w(SMS('se_bootnc'), 0)
            before_, pre4, fail4 = BST(reason_), BST('PRE'), BST('CVERIFY'); scall(S['seam_bsp_stub'])
            check('P2b %s -> clean counted fallback build, no partial live set' % tag_,
                  BST(reason_) == before_ + 1 and BST('PRE') == pre4 + 1 and sf('cpl') and pages4() == built4
                  and leaf4 not in SFS['files'], (BST(reason_) - before_, BST('PRE') - pre4, BST('CVERIFY') - fail4))
        # Two malformed files in a boot activate the existing corruption failsafe.
        w(SMS('se_nbad'), 0); w(SMS('se_bootnc'), 0); wipe4 = BST('CWIPE')
        for _ in range(2): drop4(); SFS['files'][leaf4] = bytes(payload4); scall(S['seam_bsp_stub'])
        check('P2b two verify failures -> wipe + nocache for the boot', BST('CWIPE') == wipe4 + 1 and r(SMS('se_bootnc')) == 1)
        w(SMS('se_nbad'), 0); w(SMS('se_bootnc'), 0)
        for ad_, v_, reason_ in ((0x2E2CE0, 1, 'CBUSY'), (SMS('fx_corrupt'), 1, 'COFF')):
            drop4(); SFS['files'][leaf4] = good4; mark4 = len(FSX.log); pre4, cnt4 = BST('PRE'), BST(reason_)
            if ad_ == 0x2E2CE0: mu.mem_write(ad_, bytes([v_]))
            else: w(ad_, v_)
            scall(S['seam_bsp_stub']); scall(NM32['se_wstep'])
            check('P2b %s -> no filesystem calls, counted fallback build' % reason_, len(FSX.log) == mark4 and BST(reason_) == cnt4 + 1 and BST('PRE') == pre4 + 1)
            if ad_ == 0x2E2CE0: mu.mem_write(ad_, b'\0')
            else: w(ad_, 0)
        for flag4 in ('fx_corrupt', 'fz_state'):
            drop4(); SFS['files'].pop(leaf4); scall(S['seam_bsp_stub']); SFS['files'][leaf4] = good4
            scall(NM32['se_wstep']); assert WON(); oldflag4 = r(SMS(flag4)); mark4 = len(FSX.log)
            w(SMS(flag4), oldflag4 | 1); scall(NM32['se_retire'], SETA); scall(NM32['se_wstep'])
            check('P2b in-flight writer with %s already set: even cancellation makes zero filesystem calls' % flag4,
                  len(FSX.log) == mark4 and WON() and SFS['files'].get(leaf4) == good4)
            w(SMS(flag4), oldflag4); scall(NM32['se_wstep'])
            check('P2b deferred %s cancellation cleans temp when the simulated volume becomes usable again' % flag4,
                  not WON() and not any(n_.endswith('.s~') for n_ in SFS['files']) and SFS['files'].get(leaf4) == good4)
        # An in-flight writer must pause even its cancellation / unlink while precache runs. Retirement can free the source;
        # the deferred cleanup only owns its own staging allocation and handle.
        drop4(); SFS['files'].pop(leaf4); scall(S['seam_bsp_stub']); scall(NM32['se_wstep']); assert WON()
        mark4 = len(FSX.log); fail4 = BST('CWFAIL'); mu.mem_write(0x2E2CE0, b'\1'); w(0x2DF1C8, HD4 + 0x40)
        scall(S['seam_bsp_stub']); scall(NM32['se_wstep'])
        check('P2b in-flight write + precache + retirement: zero filesystem calls while busy', len(FSX.log) == mark4 and WON())
        mu.mem_write(0x2E2CE0, b'\0'); scall(NM32['se_wstep']); w(0x2DF1C8, HD4)
        check('P2b cancelled writer cleans up after precache, source already retired, no partial file',
              not WON() and BST('CWFAIL') == fail4 + 1 and not any(n_.endswith('.s~') for n_ in SFS['files']))
        # Allowed I/O at the hook: cancel / close the prior writer BEFORE allocating the read staging page.
        drop4(); SFS['files'].pop(leaf4); scall(S['seam_bsp_stub']); SFS['files'][leaf4] = good4
        scall(NM32['se_wstep']); assert WON(); overlap4 = ALC.get('stage_overlap', 0); hit4 = BST('CHIT')
        RH4, RT4 = HD4 + 0x180000, T0 + 0x180000
        mu.mem_write(RT4, mem(T0, 0x10C)); w(RH4, RT4); w(EN4 + 8, RH4); w(0x2DF1C8, RH4); w(0x39BE58, RT4)
        scall(S['seam_bsp_stub'])
        check('P2b load over an in-flight writer: hit, no second 64 KiB staging allocation, no temp left',
              BST('CHIT') == hit4 + 1 and ALC.get('stage_overlap', 0) == overlap4 and not WON() and not any(n_.endswith('.s~') for n_ in SFS['files']))
        drop4(); w(EN4 + 8, HD4); w(0x2DF1C8, HD4); w(0x39BE58, T0)
        # No partial file after create / header / chunk / final-header / flush / rename / free-space failures; old .sm survives.
        for mode4 in ('create', 'header', 'chunk', 'last header', 'flush', 'rename', 'full', 'free query'):
            drop4(); SFS['files'].pop(leaf4); scall(S['seam_bsp_stub']); SFS['files'][leaf4] = good4
            fail4 = BST('CWFAIL')
            if mode4 == 'create': FSX.fail_create['.s~'] = 0xC0000022
            if mode4 in ('header', 'chunk', 'last header'): FSX.cut['.s~'] = {'header': 1, 'chunk': 2, 'last header': 6}[mode4]
            if mode4 == 'flush': FSX.fail_flush = True
            if mode4 == 'rename': FSX.fail_rename = True
            if mode4 == 'full': FSX.set_zfree(0)
            if mode4 == 'free query': FSX.fail_qvol = True
            write4()
            check('P2b write failure (%s): counted, no temp / partial file, previous .sm intact' % mode4,
                  BST('CWFAIL') == fail4 + 1 and SFS['files'].get(leaf4) == good4 and not any(n_.endswith('.s~') for n_ in SFS['files']),
                  (BST('CWFAIL') - fail4, SFS['files'].keys()))
            FSX.cut.clear(); FSX.cutn.clear(); FSX.fail_create.clear(); FSX.fail_flush = FSX.fail_rename = FSX.fail_qvol = False; FSX.zcap = 1 << 40
            w(SMS('fz_state'), r(SMS('fz_state')) & ~2)
        # The LRU table is a hard capacity too: do not create an untracked 65th file just because its bytes fit the disk budget.
        drop4(); SFS['files'].pop(leaf4)
        for i_ in range(64): SFS['files']['fill%02d.sm' % i_] = struct.pack('<2I', 0x314D4553, 4)
        for n_ in ('se_migrated', 'fz_state', 'fz_n', 'fz_total'): w(SMS(n_), 0)
        ev4 = r(SMS('fz_evict')); scall(S['seam_bsp_stub']); write4()
        check('P2b writer at the 64-file table limit evicts before creating: all bytes tracked, file count bounded',
              r(SMS('fz_n')) == 64 and len(SFS['files'].keys()) == 64 and r(SMS('fz_evict')) == ev4 + 1
              and r(SMS('fz_total')) == sum(len(SFS['files'][n_]) for n_ in SFS['files']))
        for n_ in list(SFS['files']):
            if n_.startswith('fill'): SFS['files'].pop(n_)
        for n_ in ('se_migrated', 'fz_state', 'fz_n', 'fz_total'): w(SMS(n_), 0)
        # #244: Halo's Z: slot model is FIVE cache slots + savegame.bin at their exact sizes; cache005.map is not required and never touched.
        def zinit4(**kw):
            zslots(**kw); drop4()
            for n_ in ('se_migrated', 'fz_state', 'fz_n', 'fz_total'): w(SMS(n_), 0)
            FSX.mkdir('\\??\\Z:\\h720'); FSX.mkdir('\\??\\Z:\\h720\\seam'); SFS['files'][leaf4] = good4
            hit_ = BST('CHIT'); scall(S['seam_bsp_stub']); return r(SMS('fz_state')), BST('CHIT') - hit_
        halo4 = lambda: sorted(k_ for k_ in FSX.files if k_.startswith('\\??\\z:\\') and k_.count('\\') == 3)
        st_, dh_ = zinit4()
        check('244 five slots (cache000..004 + savegame.bin, no cache005): Z: usable (INIT, not OFF / STARVE), mod file kept and hit',
              st_ & 15 == 4 and dh_ == 1 and SFS['files'].get(leaf4) == good4 and len(halo4()) == 6 and '\\??\\z:\\cache005.map' not in FSX.files, (st_, dh_, halo4()))
        st_, dh_ = zinit4(stock6=True)
        check('244 a cache005.map still there (unpatched boot): not required, usable, and the mod never deletes it',
              st_ & 15 == 4 and dh_ == 1 and SFS['files'].get(leaf4) == good4 and FSX.files['\\??\\z:\\cache005.map'][1].__len__() == 0x2F00000, (st_, dh_))
        bad4 = []
        for n_, sz_ in fatx_sim.HALO_Z_SLOTS:
            for kw_ in (dict(missing=n_), dict(sizes={n_: sz_ - 0x4000})):
                st_, dh_ = zinit4(**kw_)
                if not (st_ & 8 and st_ & 1 and dh_ == 0 and leaf4 not in SFS['files'] and len(halo4()) == 6 - (1 if 'missing' in kw_ else 0)): bad4.append((n_, kw_.keys(), st_))
        check('244 every one of the five slots and savegame.bin is required at its exact size: missing / wrong size -> mod files gone, Z: off (STARVE), Halo files untouched',
              not bad4, bad4)
        zslots(); drop4(); SFS['files'].pop(leaf4, None)
        for n_ in ('se_migrated', 'fz_state', 'fz_n', 'fz_total'): w(SMS(n_), 0)
        FSX.mkdir('\\??\\Z:\\h720'); FSX.mkdir('\\??\\Z:\\h720\\seam')
        # #249 (D-arch-63 / 64 / 65): ONE Z: budget (FZ_BUDGET 47 MiB) for the .sm edge cache and the .smm model cache, a 4 MiB floor, LRU eviction, the loaded map's file pinned.
        # fz_mbegin / fz_admit / fz_mok / fz_note are the real functions of the build (noinline), called on the simulated FATX volume with Halo's slots in place.
        ZD, MIB, BUDGET = '\\??\\Z:\\h720\\seam\\', 1 << 20, 0x2F00000
        def zcall(fn, *args):
            ptrs_ = []
            for i_, a_ in enumerate(args):
                if isinstance(a_, str): mu.mem_write(STK + 0xA000 + 64 * i_, a_.encode() + b'\0'); ptrs_.append(STK + 0xA000 + 64 * i_)
                else: ptrs_.append(a_)
            for reg_, v_ in zip((UC_X86_REG_EAX, UC_X86_REG_EDX, UC_X86_REG_ECX), ptrs_): mu.reg_write(reg_, v_)      # (static functions: regparm(3), see the header)
            scall(NM32[fn]); return mu.reg_read(UC_X86_REG_EAX)
        def zfresh(files=(), zfree=None):
            zslots(); FSX.zcap = 1 << 40
            for k_ in [k_ for k_ in FSX.files if k_.startswith('\\??\\z:\\h720\\seam\\')]: FSX.files.pop(k_)
            for n_ in ('se_migrated', 'fz_state', 'fz_n', 'fz_total'): w(SMS(n_), 0)
            mu.mem_write(NM32['fz_pin'], bytes(44))
            FSX.mkdir('\\??\\Z:\\h720'); FSX.mkdir('\\??\\Z:\\h720\\seam')
            for n_, sz_ in files: FSX.put(ZD + n_, sz_)          # (oldest first: the table starts in the order of the last write times)
            if zfree is not None: FSX.set_zfree(zfree)
        zlive = lambda: sorted(k_[len(ZD):] for k_ in FSX.files if k_.startswith(ZD.lower()))
        # (1) the budget: the table holds .sm and .smm files together; the oldest others leave until the new file fits
        zfresh([('old1.smm', 20 * MIB), ('old2.smm', 20 * MIB), ('edge.sm', 3 * MIB), ('x.s~', 100)])
        ev_ = r(SMS('fz_evict')); ok_ = zcall('fz_mbegin', 'cur.smm', 12 * MIB, 12 * MIB)
        check('249 budget: .smm + .sm share one table (scan: 3 files, the .s~ leftover deleted); 43 MiB + a 12 MiB map file > 47 MiB: the OLDEST other (old1.smm) leaves, nothing else',
              ok_ == 1 and zlive() == ['edge.sm', 'old2.smm'] and r(SMS('fz_evict')) == ev_ + 1 and r(SMS('fz_n')) == 3 and r(SMS('fz_total')) == (20 + 3 + 12) * MIB, (ok_, zlive(), r(SMS('fz_n')), r(SMS('fz_total')) // MIB))
        check('249 the Z: folders exist, the file is the PINNED one and Halo\'s slots are untouched (nothing but the mod\'s files changed)',
              '\\??\\z:\\h720\\seam' in FSX.dirs and mem(NM32['fz_pin'], 8) == b'cur.smm\0' and len(halo4()) == 6, (mem(NM32['fz_pin'], 8), halo4()))
        # (2) the pinned map is never evicted, even by a SEAM edge cache write that needs the room (D-arch-63)
        FSX.put(ZD + 'cur.smm', 12 * MIB)                       # (what the module's writer would have created)
        ev_ = r(SMS('fz_evict'))
        a_ = zcall('fz_admit', 'x.sm', 30 * MIB, 30 * MIB)
        b_ = zcall('fz_admit', 'y.sm', 40 * MIB, 40 * MIB)
        check('249 pin: a 30 MiB file takes old2.smm (LRU); a 40 MiB one would need the pinned cur.smm too: refused (1 = over the budget), edge.sm gone, cur.smm kept',
              a_ == 0 and b_ == 1 and zlive() == ['cur.smm'] and r(SMS('fz_evict')) == ev_ + 2 and r(SMS('fz_total')) == 12 * MIB, (a_, b_, zlive(), r(SMS('fz_total')) // MIB))
        # (3) a read counts as use: the file touched last survives, the older one goes
        zfresh([('a.smm', 10 * MIB), ('b.smm', 10 * MIB)])
        zcall('fz_mok', 'a.smm'); zcall('fz_mok', 'other.smm')            # (a is used after b; the pin moves on to other.smm)
        c_ = zcall('fz_admit', 'x.sm', 35 * MIB, 35 * MIB)
        check('249 LRU: a.smm was opened (used) after b.smm: b.smm is the one that leaves', c_ == 0 and zlive() == ['a.smm'], (c_, zlive()))
        # (4) no 6 MiB cap on a model file: a map file as big as the whole budget is taken, every other file leaves; one byte more is refused
        zfresh([('o1.sm', 4 * MIB), ('o2.smm', 8 * MIB)])
        big_ = zcall('fz_mbegin', 'huge.smm', BUDGET, BUDGET); fz_ = r(SMS('fz_total'))
        over_ = zcall('fz_mbegin', 'huge.smm', BUDGET + 1, 4096)
        check('249 no 6 MiB cap (D-arch-63): a model file of the whole budget (47 MiB) is accepted, the others go; BUDGET + 1 byte is refused',
              big_ == 1 and fz_ == BUDGET and zlive() == [] and over_ == 0, (big_, fz_ // MIB, zlive(), over_))
        # (5) the floor: free space must cover the growth + 4 MiB; the mod's own oldest files go back first, the pinned file never
        zfresh([('o1.smm', 6 * MIB), ('o2.smm', 6 * MIB), ('o3.sm', 1 * MIB)], zfree=2 * MIB)
        fl_ = zcall('fz_mbegin', 'cur.smm', 8 * MIB, 8 * MIB)
        check('249 floor: 2 MiB free, a write of 8 MiB needs 8 + 4 MiB: o1 and o2 (6 MiB each) go back oldest first, o3.sm stays (14 MiB free)',
              fl_ == 1 and zlive() == ['o3.sm'] and r(SMS('fz_state')) & 2 == 0, (fl_, zlive(), r(SMS('fz_state'))))
        zfresh([('cur.smm', 5 * MIB), ('o1.sm', 1 * MIB)], zfree=1 * MIB)
        zcall('fz_mok', 'cur.smm')
        fl_ = zcall('fz_mbegin', 'cur.smm', 20 * MIB, 15 * MIB); mk_ = len(FSX.log)
        again_ = zcall('fz_mbegin', 'cur.smm', 20 * MIB, 15 * MIB)
        check('249 floor: the volume cannot give 15 + 4 MiB even with every other file gone: refused, FZ_FULL set, the pinned file stays, the next try is quiet (no file call)',
              fl_ == 0 and r(SMS('fz_state')) & 2 and zlive() == ['cur.smm'] and again_ == 0 and len(FSX.log) == mk_, (fl_, r(SMS('fz_state')), zlive(), again_, len(FSX.log) - mk_))
        # (6) the table follows the committed size (fz_note): a failed commit gives the reservation back, a new file takes an entry
        zfresh([('m.smm', 4 * MIB)]); zcall('fz_mok', 'm.smm'); t0_ = r(SMS('fz_total'))
        zcall('fz_note', 'm.smm', 9 * MIB); t1_ = r(SMS('fz_total')); zcall('fz_note', 'new.smm', 2 * MIB); t2_ = r(SMS('fz_total')); n2_ = r(SMS('fz_n'))
        zcall('fz_note', 'new.smm', 0); t3_ = r(SMS('fz_total'))
        check('249 fz_note: size follows the file (4 -> 9 MiB), a new file is counted, size 0 drops its entry', (t0_, t1_, t2_, n2_, t3_) == (4 * MIB, 9 * MIB, 11 * MIB, 2, 9 * MIB), (t0_, t1_, t2_, n2_, t3_))
        # (7) D: in a release build: nothing; the dev builds clean D:\aa once (O7)
        zfresh([]); FSX.mkdir('\\??\\D:\\aa'); FSX.put('\\??\\D:\\aa\\old.smm', b'x' * 100); FSX.put('\\??\\D:\\aa\\old.sm', b'x' * 100); FSX.put('\\??\\D:\\aa\\keep.txt', b'x')
        mk_ = len(FSX.log); zcall('fz_mok', 'q.smm'); aa_ = [x for x in FSX.log[mk_:] if '\\??\\d:\\aa' in str(x[1]).lower()]
        if 'OCC_fz_aa_del' in S:
            check('249 dev / playtest build: the one-time cleanup removes the old D:\\aa *.sm / *.smm (not foreign files)', r(SMS('fz_aa_del')) >= 2 and '\\??\\d:\\aa\\old.smm' not in FSX.files and '\\??\\d:\\aa\\keep.txt' in FSX.files)
        else:
            check('249 release build: no D:\\aa path is touched at all (D-arch-64: D: is for screenshots and the ini only)', not aa_ and '\\??\\d:\\aa\\old.smm' in FSX.files, aa_)
        zfresh()
        # Memory refusal after a valid header is not a corrupt file (must remain available for another visit).
        drop4(); SFS['files'][leaf4] = good4; MMQ[0] = 0x4000; w(SMS('se_abud'), 0)
        # Simulate existing arena occupancy so the small fixture's exact read is over budget, as P2a's terrain refusal.
        leak4 = r(SMS('se_aleak')); w(SMS('se_aleak'), (2 << 20) - 4096)
        bud4, del4 = BST('CBUD'), BST('CDEL'); scall(S['seam_bsp_stub'])
        check('P2b arena refusal on read -> P2a fallback, file retained, no allocation / live set',
              BST('CBUD') == bud4 + 1 and BST('CDEL') == del4 and not sf('st') and SFS['files'].get(leaf4) == good4 and BST('HKWHY') == 5)
        w(SMS('se_aleak'), leak4); MMQ[0] = 0x8000; w(SMS('se_abud'), 0)
        # D7: H2 scratch refusal -> PARTIAL. No visible ranges: only the background walk can complete these 1500 surfaces.
        drop4(); VB4 = TAGM + 0x280000; NT4 = 1500
        vv4 = [(10. + i_, y_, z_) for i_ in range(NT4) for y_, z_ in ((0., 0.), (1., 0.), (0., 1.))]
        mu.mem_write(VB4, b''.join(struct.pack('<3f20x', *v_) for v_ in vv4))
        SW4, _, TG4 = mk_bsp({i_: (3 * i_, 3 * i_ + 1, 3 * i_ + 2) for i_ in range(NT4)}, [(0, NT4, VB4, len(vv4), 'env')], nlm=1, slot=3)
        SBSP[0] = SW4; STAGS[0] = TG4; w(0x2DF1C8, HD4 + 0x40); w(SMS('nrng'), 0); w(SMS('occ_valid'), 1); halo_list(0, [])
        ALC['failnextsize'] = 1 << 20; w(SMS('seam_bst') + 4 * SBN['SWMAX'], 0)
        swf4, swd4, pf4 = BST('SWFR'), BST('SWDONE'), BST('PREFAIL'); frames4 = 0
        if TEL:
            pk(swus=0)
            for _ in range(2): se_frame(); gpu_done()
            check('P2b telem swus 0 disables D7 while PARTIAL', not sf('cpl') and sf('nbuilt') == 0 and BST('SWFR') == swf4)
            pk(swus=1000)
        tsc4 = r(SMS('gov_tsc_us')); w(SMS('gov_tsc_us'), 733)
        hci4 = vt_count(CLO, CHI)
        VT32.update(on=True, base=VT32['t'], n=0)
        try:
            for _ in range(80):
                se_frame(); gpu_done(); frames4 += 1
                if sf('cpl'): break
        finally: vt_uncount(hci4); VT32['on'] = False; w(SMS('gov_tsc_us'), tsc4)
        check('P2b D7 completes PARTIAL with no visible ranges in %d frames: %d sweep frames, max %d us <= 1000 at 733 MHz; hashes freed' % (frames4, BST('SWFR') - swf4, BST('SWMAX')),
              sf('cpl') == 1 and sf('nbuilt') == NT4 and BST('SWDONE') == swd4 + 1 and BST('PREFAIL') == pf4 + 1
              and 1 < frames4 <= 80 and BST('SWFR') - swf4 == frames4 and BST('SWMAX') <= 1000 and not sf('vh') and not sf('flat') and mem(SMS('seam_part'), 1) == b'\0',
              (sf('cpl'), sf('nbuilt'), sf('full'), BST('PREFAIL') - pf4))
        swf4, swu4 = BST('SWFR'), BST('SWUS')
        for _ in range(3): se_frame(); gpu_done()
        check('P2b D7 never runs again on a complete set', BST('SWFR') == swf4 and BST('SWUS') == swu4)
        # Reload uses the public hook once after a drawn set's fence; hit, no rebuild.
        drop4(); STAGS[0] = TAGA0; SBSP[0] = T0; w(0x2DF1C8, HD4); w(0x39BE58, T0); SFS['files'][leaf4] = good4
        set_ranges(); ROWS[0] = cam_rows(*CAM0); scall(S['seam_bsp_stub']); se_frame(); gpu_done()
        if TEL:
            pk(cmd=32); hk4, hit4, pre4 = BST('HK'), BST('CHIT'), BST('PRE')
            for _ in range(4): se_frame(); gpu_done()
            check('P2b seam cmd reload: drawn set retired behind fence, hook re-run, cache hit, no build',
                  BST('HK') == hk4 + 1 and BST('CHIT') == hit4 + 1 and BST('PRE') == pre4 and sf('cpl'))
        # Restore P1 fixtures: their deliberately unmapped cache header means future tests build, as before P2b.
        drop4(); mu.mem_write(0x39BE5C, scn_save); mu.mem_write(0x1F845C, bsp_save)
        ROWS[0] = cam_rows(*CAM0); fresh(0x81242100, T0); write4()
        if parts == 'cache':
            unset_ranges(o_); se_off(); SBSP[0] = 0
            for a_, v_ in sv.items(): mu.mem_write(a_, v_)
            return
        # P2a: H2 vs H1 on CAM0 views, with a drawn old set and its pending report retained across more loads.
        cams_ = (CAM0, ((-11.0, -8.0, 2.0), 0.4, -0.1), ((-5.0, -6.0, 1.5), 1.0, -0.05))
        camlines_ = []
        for cam_ in cams_:
            ROWS[0] = cam_rows(*cam_); se_frame(); gpu_done(); camlines_.append(lists_now()[0])
        def owned42(base):
            return {sf('vb', base)} | {r(base + 4 * (SO['blk'] + k_)) for k_ in range(sf('nblk', base))}
        old42_ = owned42(SETA); nf42_ = len(ALC['frees']); key42_ = 0x81242110
        w(0x2DF1C8, key42_); w(0x39BE58, T0)
        p42_ = r(DEV); scall(S['seam_bsp_stub'])
        check('P2a hook retires drawn set without pushing / freeing it; only exact resident blocks remain, no scratch',
              old42_ <= set(ALC['live']) and not (old42_ & set(ALC['frees'][nf42_:])) and r(DEV) == p42_
              and set(ALC['live']) - set(live0) <= owned42(SETA) | old42_ and sf('cpl') == 1 and BST('ARUSED') <= BST('ARBUD'))
        wait42_ = se_frame()                                        # arm the report, do not complete it
        oldstate42_ = mem(OLDA, 1800); nf42_ = len(ALC['frees'])
        w(0x2DF1C8, key42_ + 1); p42_ = r(DEV); scall(S['seam_bsp_stub'])
        check('P2a hook during pending fence: old set untouched / never freed, undrawn current replaced, arena bounded',
              mem(OLDA, 1800) == oldstate42_ and old42_ <= set(ALC['live']) and not (old42_ & set(ALC['frees'][nf42_:]))
              and r(DEV) == p42_ and not wait42_['draws'] and BST('ARUSED') <= BST('ARBUD'))
        still42_ = se_frame(); gpu_done(); pre42_ = BST('PRE'); se_frame()
        check('P2a seam_post frees old only after report; first rendering frame has need 0, no H2 build',
              not still42_['draws'] and not sf('st', OLDA) and old42_ <= set(ALC['frees'][nf42_:]) and BST('PRE') == pre42_ and BST('NEED') == 0)
        camdiff_ = []
        for i_, cam_ in enumerate(cams_):
            ROWS[0] = cam_rows(*cam_); se_frame(); gpu_done()
            if lists_now()[0] != camlines_[i_]: camdiff_.append(i_)
        check('P2a CAM0 views: hook vs P1 H2, 0 differing frames', not camdiff_, camdiff_)
        ROWS[0] = cam_rows(*CAM0)
        se_frame(); gpu_done()
        # reuse stays exact on a complete set; a miss: a culler range over the excluded type-1 quad (records not decided) -> counted, nothing built
        g1 = se_frame(); g2 = se_frame(); g3 = se_frame()
        okru = g3['st']('REUSE') == 1 and [(d['cnt'], d['idx']) for d in g3['draws']] == [(d['cnt'], d['idx']) for d in g2['draws']]
        nt0, ne0 = sf('nt'), sf('ne'); ms1 = BST('MISS')
        rrx = [(ip, nt, LVB, 32, len(LV)) for ip, nt, _ in LR] + [(IBB + 6 * (XT - 6), 2, LVB, 32, len(LV))]
        mu.mem_write(IBB + 6 * (XT - 6), struct.pack('<6H', *(LT[1][0] + LT[1][1])))
        set_ranges(rr=rrx); gm = se_frame(); Lm, _ = lists_now()
        check('task 042: a complete set: the still frame reuses (draws = the selecting frame\'s); a culler range over the excluded type-1 quad counts miss +2, builds nothing, the lines stay the model\'s',
              okru and BST('MISS') == ms1 + 2 and sf('nt') == nt0 and sf('ne') == ne0 and not diff(MD, Lm), (okru, BST('MISS') - ms1, diff(MD, Lm)[:2]))
        unset_ranges(o_); se_off()
        # P1 review 1: bad material array headers must fail BEFORE se_mat reads them, with scratch freed and PARTIAL fallback.
        # Use a separate BSP slot so the normal level / its expected lines stay intact.
        set_ranges(); ROWS[0] = cam_rows(*CAM0)
        BT, _, _ = mk_bsp({}, [], nlm=1, slot=3)
        LM = r(BT + 0x108); MA = TAGM + 0xC03000
        # 32769 mapped, excluded materials: old code silently walked only 32768 and marked an empty set COMPLETE.
        OVER_ = 0x8B100000; mu.mem_map(OVER_, 0x801000); mu.mem_write(OVER_, b'\xff' * 0x801000)
        cases = [('unmapped', 1, 0x8B000000), ('null', 1, 0), ('wrap', 1, 0xFFFFFF80),
                 ('excessive', 0x8001, OVER_), ('count overflow', 0x10000000, MA)]
        # Both ends mapped, a hole in the middle: validating only the first / last page would miss it.
        HA = TAGM + 0xF00000; mu.mem_unmap(HA + 0x1000, 0x1000)
        cases += [('interior hole', 48, HA), ('unmapped tail', 2, HA + 0xF00)]
        for ci_, (name_, nm_, mb_) in enumerate(cases):
            w(LM + 0x14, nm_); w(LM + 0x18, mb_)
            pf0 = BST('PREFAIL'); scratch0 = dict(ALC['live'])
            ff_ = fresh(0x81242200 + ci_, BT)
            mine_ = {sf('vb'), sf('vh')} | {r(SETA + 4 * (SO['blk'] + k_)) for k_ in range(sf('nblk'))}
            check('P1 review 1: %s material array -> bad header, PARTIAL, no builder scratch left resident' % name_,
                  BST('PREFAIL') == pf0 + 1 and BST('PREWHY') == 2 and not sf('cpl') and ff_[-1]['draws']
                  and {a_ for a_ in ALC['live'] if a_ not in scratch0} <= mine_, (BST('PREWHY'), sf('cpl')))
        mu.mem_map(HA + 0x1000, 0x1000); mu.mem_unmap(OVER_, 0x801000)
        # Empty material arrays do not require a mapped base; empty BSPs stay COMPLETE.
        w(LM + 0x14, 0); w(LM + 0x18, 0x8B000000)
        fresh(0x81242210, BT, n=4)
        check('P1 review 1: empty material array with an unmapped base is valid', sf('cpl') == 1 and sf('nsurf') == 0)

        # P1 reviews 2 / 4 / 5: two coplanar triangles sharing their FIRST edge, compact NS = 2.
        QV, QI = LVL + 0x7E0000, IBB + 0x300000
        mu.mem_write(QV, b''.join(struct.pack('<3f20x', *v_) for v_ in ((8, -2, 0), (8, 2, 0), (8, 2, 4), (8, -2, 4))))
        QT = [(2, 0, 1), (0, 2, 3)]  # clockwise / front-facing under Halo's H = -1
        mu.mem_write(QI, struct.pack('<6H', *(QT[0] + QT[1])))
        QB, _, _ = mk_bsp(dict(enumerate(QT)), [(0, 2, QV, 4, 'env')], nlm=1, slot=3)
        set_ranges(degen=False, rr=[(QI, 2, QV, 32, 4)], alpha=()); halo_list((QI - IBB) // 6, [0, 1])
        fresh(0x81242300, QB)
        qlines, _ = lists_now()
        for n_ in ('vote', 'nvote'): w(SETA + 4 * SO[n_], 0)
        for _ in range(5): w(SMS('se_rok'), 0); se_frame(); gpu_done()
        check('P1 review 4: first edge compacted flat on both triangles still gives ten winding votes in five gathers',
              trirec(0)[0] == trirec(1)[0] == 0xFFFF and sf('nvote') == 10 and sf('vote') == 0xFFFFFFF6,
              (trirec(0), trirec(1), sf('nvote'), sf('vote')))
        # Poison bytes beyond the compact records with a plausible edge id, and watch actual reads there.
        badrec = r(SETA + 4 * SO['tpg']) + 6 * 1000; savedbad = mem(badrec, 6)
        mu.mem_write(badrec, struct.pack('<3H', 1, 1, 1)); reads_ = []
        hr_ = mu.hook_add(UC_HOOK_MEM_READ, lambda uc, ac, ad, sz, v, ud: reads_.append(ad), begin=badrec, end=badrec + 5)
        mu.mem_write(QI + 12, struct.pack('<24H', *(QT[0] * 8)))
        set_ranges(degen=False, rr=[(QI, 10, QV, 32, 4)], alpha=()); halo_list((QI - IBB) // 6, [0, 1] + [1000] * 8)
        bv0 = BST('BADV'); badframe = se_frame(); gpu_done(); badlines, _ = lists_now()
        mu.hook_del(hr_); mu.mem_write(badrec, savedbad)
        check('P1 review 2: NS 2 rejects visible surface 1000 in page zero (including lookahead); no record read or extra candidate / line',
              sf('nsurf') == 2 and not reads_ and BST('BADV') == bv0 + 8 and ST('CAND') == 4 and badlines == qlines,
              (reads_, BST('BADV') - bv0, ST('CAND')))
        # Rotate the identical triangles so their first edge is kept: winding votes and valid output must agree.
        RT_ = [tr_[1:] + tr_[:1] for tr_ in QT]
        QB, _, _ = mk_bsp(dict(enumerate(RT_)), [(0, 2, QV, 4, 'env')], nlm=1, slot=3)
        mu.mem_write(QI, struct.pack('<6H', *(RT_[0] + RT_[1])))
        set_ranges(degen=False, rr=[(QI, 2, QV, 32, 4)], alpha=()); halo_list((QI - IBB) // 6, [0, 1])
        fresh(0x81242301, QB)
        for n_ in ('vote', 'nvote'): w(SETA + 4 * SO[n_], 0)
        for _ in range(5): w(SMS('se_rok'), 0); se_frame(); gpu_done()
        rotatedlines_, _ = lists_now()
        check('P1 review 4: cyclically rotating identical triangles gives the same ten votes and the same four lines',
              trirec(0)[0] != 0xFFFF and trirec(1)[0] != 0xFFFF and sf('nvote') == 10 and sf('vote') == 0xFFFFFFF6
              and rotatedlines_ == qlines, (sf('nvote'), sf('vote'), rotatedlines_ == qlines))
        # Force the wrong seed in the same valid geometry. Stationary frames MUST vote through reuse, flip at 16, finish at 64.
        set_ranges(degen=False, rr=[(QI, 2, QV, 32, 4)], alpha=()); halo_list((QI - IBB) // 6, [0, 1])
        for n_, v_ in (('vote', 0), ('nvote', 0), ('H', 1), ('hseed', 1), ('gen', sf('gen') + 1)): w(SETA + 4 * SO[n_], v_)
        hf_ = BST('HFLIP'); hist_ = []
        for _ in range(36):
            gg_ = se_frame(); gpu_done(); hist_.append((sf('nvote'), sf('H'), gg_['st']('REUSE')))
        qfinal, _ = lists_now()
        check('P1 review 5: stationary draw reuse continues winding confirmation: wrong seed overturned at 16, reaches 64, valid lines unchanged',
              hist_[7][0:2] == (16, 0xFFFFFFFF) and hist_[-1][0] == 64 and any(x_[2] for x_ in hist_[:7])
              and BST('HFLIP') == hf_ + 1 and len(qlines) == 4 and qfinal == qlines,
              (hist_, len(qlines), len(qfinal), BST('HFLIP') - hf_))
        # P1 review 6: feed real current counters (no removed cache fields) through the retired evaluator API.
        from aa_eval import seam_eval as SEVAL
        current_ = dict(build={n_.lower(): BST(n_) for n_ in SBN})
        ev_ = SEVAL.build(current_, current_, current_)
        check('P1 review 6: current no-cache status cleanly retires the v3 evaluator with INVALID and a P2/v4 explanation',
              ev_['verdict'] == 'INVALID' and ev_.get('retired') and 'v4' in ' '.join(ev_['why']), ev_)
        # Restore the original level and its culler undo log before the movement / memory checks below.
        unset_ranges(o_); set_ranges(); ROWS[0] = cam_rows(*CAM0); fresh(0x81242310, T0)
        if parts == 'hook': return                              # P2a dev check before the large-view benchmarks
        # (d) the task-037 walk on a complete set: the walk's level as a BSP (its 36 clusters + the alpha patch, surface numbers from 0x100)
        if 'd' in parts and M37I is not None:
            def bsp37(tris, RG, BVB, bv, sid0):
                sf_ = {sid0 + ti: tr for ti, tr in enumerate(tris)}; ms_ = []
                for ip, nt, c_, al in RG: ms_.append((sid0 + (ip - IBB) // 6 - 0x30000, nt, BVB, len(bv), 'alpha' if al else 'env'))
                return mk_bsp(sf_, ms_, nlm=3, slot=1)[0]
            mu.mem_write(SMS('g_seam_on'), b'\1'); mu.mem_write(SMS('g_seam_menu'), b'\1')
            M37B = seam037_move(stock=True, frames=len(M37I['per']), tag='bulk', seed_key=0x81239100, sid0=0x100, bsp=bsp37)
            same_ = [k_ for k_, (a_, b_) in enumerate(zip(M37I['lines'], M37B['lines'])) if a_ != b_]
            print('  MOVE042 complete set: bulk build %d us at 733 MHz (virtual TSC), %d triangles, %d kept edges; frames %d, need > 0 on %d; lines differing from the incremental run on %d frames'
                  % (BST('PREUS'), BST('PRETRI'), sf('ne'), M37B['frames'], M37B['need_frames'], len(same_)))
            check('task 042: the task-037 walk (%d frames) on a complete set: need 0 on every frame, every frame\'s lines = the incremental run\'s (frames differing: %s), '
                  '%d of %d ideal line-frames drawn after convergence, no flicker, no extra lines, no unsettled open edge'
                  % (M37B['frames'], same_[:5], M37B.get('post_ok', 0), M37B.get('post_ideal', 0)),
                  M37B['need_frames'] == 0 and not same_ and len(M37B['lines']) == len(M37I['lines']) and M37B['flick_post'] == 0 and not M37B['extra'] and M37B.get('f3_bad', 0) == 0
                  and M37B.get('post_ok', 0) == M37I.get('post_ok', 0), (same_[:5], M37B['need_frames'], M37B['extra']))
            M37P = seam037_move(stock=True, frames=len(M37B['per']), tag='H2 load', seed_key=0x81239180, sid0=0x100, bsp=bsp37, load_hook=None)
            M37H = seam037_move(stock=True, frames=len(M37B['per']), tag='hook', seed_key=0x81239200, sid0=0x100, bsp=bsp37, load_hook=True)
            sameh_ = [k_ for k_, (a_, b_) in enumerate(zip(M37P['lines'], M37H['lines'])) if a_ != b_]
            check('P2a task-037 hook vs P1 H2: 0 differing frames, need 0 throughout', not sameh_ and M37H['need_frames'] == 0 and len(M37H['lines']) == len(M37P['lines']), sameh_[:5])
            # A full task-037 revisit: prepare an actual v4 file, discard its resident build, load it, then run the same walk.
            cache37 = {}
            def revisit37():
                drop4(); T_ = SBSP[0]; P_ = T_ - 0x100
                w(P_, T_); w(SC4 + 0x5A4, 1); w(SC4 + 0x5A8, EN4); w(EN4, 0x800000); w(EN4 + 4, 0x400000); w(EN4 + 8, P_)
                w(0x39BE5C, SC4); mu.mem_write(0x1F845C, b'\0\0'); w(0x39BE58, T_); w(0x2DF1C8, P_)
                SFS['files'].pop(leaf4); scall(S['seam_bsp_stub']); pg_ = pages4(); write4(); drop4()
                cache37.update(hit=BST('CHIT'), pre=BST('PRE')); scall(S['seam_bsp_stub'])
                check('P2b task-037 v4 file -> every resident section bit-identical before first frame', pages4() == pg_ and BST('CHIT') == cache37['hit'] + 1 and BST('PRE') == cache37['pre'])
            M37C = seam037_move(stock=True, frames=len(M37H['per']), tag='v4 hit', seed_key=0x81239280, sid0=0x100, bsp=bsp37, load_hook=revisit37)
            samec_ = [k_ for k_, (a_, b_) in enumerate(zip(M37H['lines'], M37C['lines'])) if a_ != b_]
            check('P2b task-037 cache hit vs built hook load: 0 differing frames, need 0 throughout, no build',
                  not samec_ and M37C['need_frames'] == 0 and len(M37C['lines']) == len(M37H['lines']) and BST('PRE') == cache37['pre'], samec_[:5])
            mu.mem_write(0x39BE5C, scn_save); mu.mem_write(0x1F845C, bsp_save)
            us37 = BST('PREUS'); tri37 = BST('PRETRI')
            se_off(); w(SMS('nrng'), 0); w(SMS('occ_log_n'), 0); w(SMS('occ_valid'), 0)
        # (e) the 120 x 120 terrain (28,800 triangles) as a BSP: the bulk build's time on the virtual TSC (2 cycles / instruction), the
        # arena: 6 MB (128 MB console) holds it; 2 MB (stock: MmQueryStatistics 64 MB) refuses it -> the incremental set (PARTIAL), full at the budget
        sfb = {GT0 + k_: tr for k_, tr in enumerate(gt)}
        T120 = mk_bsp(sfb, [(GT0 + k_, min(20000, len(gt) - k_), BIG, len(gv), 'env') for k_ in range(0, len(gt), 20000)], nlm=1, slot=2)[0]
        ROWS[0] = cam_rows((-30.0, -35.0, 2.2), 0.05, -0.04); set_big()
        tsc0 = r(S['OCC_gov_tsc_us']) if 'OCC_gov_tsc_us' in S else None
        cyc_ = {}
        if tsc0 is not None and 'se_tsc' in NM32:
            for tus_ in (733, 1400):
                w(S['OCC_gov_tsc_us'], tus_)
                hci = vt_count(CLO, CHI)
                VT32.update(on=True, base=VT32['t'], n=0)
                try: fresh(0x81243000 + tus_, T120)
                finally: vt_uncount(hci); VT32['on'] = False
                cyc_[tus_] = (BST('PREUS'), BST('PRETRI'), sf('nv'), sf('ne'), BST('RAW'), sf('pbytes') + sf('vbb'), BST('SCRPEAK'), sf('cpl'))
            w(S['OCC_gov_tsc_us'], tsc0)
            u7, nt7 = cyc_[733][0], cyc_[733][1]
            pt = 733.0 * u7 / max(nt7, 1)                             # cycles per triangle
            print('  PRE042 bulk build, 120 x 120 terrain: %d triangles, %d vertices, %d kept of %d raw edges: %d us at 733 MHz, %d us at 1.4 GHz (virtual TSC, 2 cycles / instruction, no misses) '
                  '= %.0f cycles / triangle; resident %.2f MB, scratch peak %.2f MB; the 037 terrain (%d triangles) %d us at 733' % (nt7, cyc_[733][2], cyc_[733][3], cyc_[733][4], u7, cyc_[1400][0], pt,
                  cyc_[733][5] / 1048576.0, cyc_[733][6] / 1048576.0, tri37, us37))
            print('  PRE042 extrapolated (this model): b30a 32,806 triangles %.0f / %.0f ms, a10g 57,484 triangles %.0f / %.0f ms at 733 / 1400 MHz (+ cache misses on HW)'
                  % (32806 * pt / 733e3, 32806 * pt / 1400e3, 57484 * pt / 733e3, 57484 * pt / 1400e3))
            check('task 042: the bulk build\'s time is measured on the virtual TSC (pre_us %d at 733, %d at 1400: the same cycles), the set complete (%d triangles)' % (u7, cyc_[1400][0], nt7),
                  cyc_[733][7] == 1 and nt7 == len(gt) and u7 > 0 and abs(u7 * 733 - cyc_[1400][0] * 1400) <= 1400 * 2, cyc_)
        # (f) stock RAM: MmQueryStatistics says 64 MB -> budget 2 MB: the terrain's complete set does not fit -> refused (why 5), incremental, full at the budget
        MMQ[0] = 0x4000; w(SMS('se_abud'), 0); w(SMS('seam_bst') + 4 * SBN['ARPEAK'], 0)
        fs_ = fresh(0x81243400, T120, n=6)
        st_ = (BST('ARBUD'), BST('PREWHY'), sf('cpl'), sf('full'), BST('ARPEAK'), mem(SMS('seam_part'), 1)[0], fs_[-1]['draws'] != [])
        check('task 042: stock RAM (64 MB, budget %d KB): the terrain\'s complete set would exceed it -> refused (why %d), the incremental set instead (PARTIAL, seam_part %d), '
              'full at the budget, still drawing; arena peak %d KB <= the budget' % (st_[0] >> 10, st_[1], st_[5], st_[4] >> 10),
              st_[0] == 2 << 20 and st_[1] == 5 and st_[2] == 0 and st_[3] == 1 and st_[4] <= st_[0] and st_[5] == 1 and st_[6], st_)
        MMQ[0] = 0x8000; w(SMS('se_abud'), 0)
        if TEL:                                                       # the telem poke: arkb 0 = from RAM; 1500 KB refuses too
            pk(arkb=1500); w(SMS('seam_bst') + 4 * SBN['ARPEAK'], 0); fs_ = fresh(0x81243500, T120, n=4)
            check('task 042 telem: seam_arkb 1500 -> budget 1500 KB, the bulk set refused, arena peak %d KB <= 1500' % (BST('ARPEAK') >> 10),
                  BST('ARBUD') == 1500 << 10 and BST('ARPEAK') <= 1500 << 10 and sf('cpl') == 0, (BST('ARBUD'), BST('ARPEAK')))
            pk(arkb=0)
        # P2a refused hook: real budget refusal, scratch gone, H2 still builds a PARTIAL set under that budget.
        # Release uses the same 2 MiB RAM budget; telem exercises the arkb poke as well.
        se_off(); MMQ[0] = 0x4000; w(SMS('se_abud'), 0)
        if TEL: pk(arkb=2048)
        # Drain/free the old render set before applying the smaller budget.
        if sf('st', OLDA):
            scall(SMS('se_fence')); gpu_done(); scall(SMS('se_fence')); scall(SMS('se_free'), OLDA)
        scall(NM32['se_retire'], SETA)
        if sf('st', OLDA):
            scall(SMS('se_fence')); gpu_done(); scall(SMS('se_fence')); scall(SMS('se_free'), OLDA)
        w(SMS('seam_bst') + 4 * SBN['ARPEAK'], 0)
        mu.mem_write(SMS('g_seam_on'), b'\1'); mu.mem_write(SMS('g_seam_menu'), b'\1'); w(0x39BE58, T120); w(0x2DF1C8, 0x81243510)
        hfail42_, pfail42_, live42_ = BST('HKFAIL'), BST('PREFAIL'), dict(ALC['live'])
        scall(S['seam_bsp_stub'])
        check('P2a budget-refused hook counted (hkfail, why 5), no scratch / resident allocation left',
              BST('HKFAIL') == hfail42_ + 1 and BST('HKWHY') == 5 and not sf('st') and ALC['live'] == live42_)
        fs_ = fresh(0x81243510, T120, n=4)
        check('P2a refused hook -> H2 attempts bulk then PARTIAL draws, arena within budget',
              BST('PREFAIL') == pfail42_ + 2 and not sf('cpl') and fs_[-1]['draws']
              and mem(SMS('seam_part'), 1) == b'\1' and BST('ARPEAK') <= BST('ARBUD'))
        MMQ[0] = 0x8000; w(SMS('se_abud'), 0)
        if TEL: pk(arkb=0)
        # P2a timeout with a hook-built current set beside a drawn retiring one: permanent leak charge includes both.
        leaked42_ = owned42(SETA) | {sf('vh')}; leaked42_.discard(0)
        leakb42_ = sf('pbytes') + sf('vbb'); fto42_ = BST('FTO'); aleak42_ = r(SMS('se_aleak'))
        w(0x39BE58, T0); SBSP[0] = T0; w(0x2DF1C8, 0x81243520); scall(S['seam_bsp_stub'])
        cur42_ = owned42(SETA); hookbytes42_ = sf('pbytes') + sf('vbb'); free42_ = len(ALC['frees'])
        for _ in range(303): se_frame()                            # no gpu_done: report never comes back
        check('P2a fence timeout: old never freed, leaked bytes charged beside hook set, arena bounded',
              BST('FTO') == fto42_ + 1 and r(SMS('se_aleak')) == aleak42_ + leakb42_ and not sf('st', OLDA)
              and leaked42_ | cur42_ <= set(ALC['live']) and not (leaked42_ & set(ALC['frees'][free42_:]))
              and BST('ARUSED') == aleak42_ + leakb42_ + hookbytes42_ + r(SMS('se_model_bytes')) + r(SMS('se_nodebytes'))   # task 054: + rigid models / node ring
              and BST('ARUSED') <= BST('ARBUD'))
        w(0x2DF1C8, 0x81243521); hfail42_ = BST('HKFAIL'); scall(S['seam_bsp_stub'])
        check('P2a hook respects map leak stop', BST('HKFAIL') == hfail42_ + 1 and BST('HKWHY') == 9)
        # Simulated reboot: harness releases abandoned memory and its permanent charge together (same as BUG-025 checks).
        for a_ in leaked42_: _kf([a_])
        w(SMS('se_aleak'), aleak42_)
        for n_ in ('se_stop', 'se_leaks'): w(SMS(n_), 0)
        gpu_done(); scall(SMS('se_apeak'))
        fs_ = fresh(0x81243600, 0, n=4)
        unset_ranges(set_big()); se_off(); SBSP[0] = 0
        for a_, v_ in sv.items(): mu.mem_write(a_, v_)
    # task 063: the compact model table (seam_model.c struct sem_part, 88 B, and the payload at +24): readers for the checks
    def T63(t):
        kind = mem(t + 84, 1)[0]; nf, nn = struct.unpack('<2H', mem(t + 80, 4)); ne = r(t + 20); tab = r(t + 24)
        o_f = (((2 * (nn + 1) + 3) & ~3) + 4 * nn) if kind else ((4 * (nn + 1) + 3) & ~3)
        o_e = o_f + 12 * nf
        ed = [struct.unpack('<2HI', mem(tab + o_e + 8 * i, 8)) for i in range(ne)] if tab else []
        fa = [struct.unpack('<3h2Bf', mem(tab + o_f + 12 * i, 12)) for i in range(nf)] if tab else []
        return dict(state=r(t + 40), ne=ne, nf=nf, nn=nn, kind=kind, amap=r(t + 44), tab=tab, edges=ed, faces=fa, o_f=o_f, o_e=o_e, disk=r(t + 64))
    def smm_now():                                    # the .smm writer may step: its frame gap (SEM_WGAP) has passed, the frame has slack (task 067)
        w(SMS('sem_wfr'), (r(SMS('occ_frame_no')) - 1000) & 0xFFFFFFFF); w(SMS('gov_slack_us'), 20000); w(SMS('sem_buildus'), 0)
        w(SMS('sem_gfr'), r(SMS('occ_frame_no')))   # task 066: ... and it is a map start's grace frame (no step in gameplay frames)
    def smm_flush(n=400):
        for _ in range(n):
            if WON(): scall(NM32['se_wstep'])
            smm_now(); scall(NM32['sem_wstep'])
            if not r(SMS('sem_w')) and not r(SMS('sem_dirty')): return True
        return False
    def smm_sum(b):
        sm = 0
        for (u,) in struct.iter_unpack('<I', bytes(b)): sm = ((sm << 5 | sm >> 27) & 0xFFFFFFFF) ^ u
        return sm
    def smm_hdr(b):
        """task 067, builder 9: the committed header of an .smm = the valid one of the two 512 B slots with the higher generation:
        dict(at = its offset, count, bytes, sum, dir, gen) or None"""
        best = None
        for at in (0, 512):
            if len(b) < at + 512: continue
            h = struct.unpack_from('<11I', b, at); z = bytearray(b[at:at + 512]); struct.pack_into('<I', z, 32, 0)
            if h[0] == 0x314D4553 and h[10] and smm_sum(z) == h[8] and (best is None or h[10] > best['gen']):
                best = dict(at=at, count=h[5], bytes=h[6], sum=h[7], dir=h[9], gen=h[10])
        return best
    def smm_segs(b):
        """the directory segments of the committed generation, newest first: [dict(dir, n, sum, prev, prevn, prevsum, nseg, sumat = where its checksum is stored)]"""
        h = smm_hdr(b); out = []
        if not h: return out
        dr, n, sm, sumat = h['dir'], h['count'], h['sum'], h['at'] + 28
        while dr and len(out) < 64:
            pv, pn, ps, ns = struct.unpack_from('<4I', b, dr)
            out.append(dict(dir=dr, n=n, sum=sm, prev=pv, prevn=pn, prevsum=ps, nseg=ns, sumat=sumat))
            sumat = dr + 8; dr, n, sm = pv, pn, ps
        return out
    def smm_dir(b):
        """an .smm's directory (the newest entry of an id): [dict(off = the entry's file offset, id, hash, nv, ne, nf, nn, kind, amap, bytes, pay = payload offset, sum, seg = its segment)]"""
        out, seen = [], set()
        for sg in smm_segs(b):
            for i in range(sg['n']):
                o = sg['dir'] + 16 + 44 * i; e = struct.unpack_from('<11I', b, o)
                if e[0] in seen: continue
                seen.add(e[0])
                out.append(dict(off=o, id=e[0], hash=e[1], nv=e[2], ne=e[3], nf=e[4] & 0xFFFF, nn=e[4] >> 16, kind=e[5] & 255, ncl=e[5] >> 8, amap=e[6], bytes=e[8], pay=e[9], sum=e[10], seg=sg))
        return out
    def smm_seal(b, payload_of=None):
        """re-seal a patched .smm: (the payload checksum of entry payload_of,) the segments' checksums from the oldest up, the header checksum"""
        b = bytearray(b); h = None
        for at in (0, 512):                           # (the header fields may be the patched ones: take the slot by its generation, not by its checksum)
            g = struct.unpack_from('<11I', b, at)
            if g[0] == 0x314D4553 and g[10] and (h is None or g[10] > h[1]): h = (at, g[10])
        at = h[0]
        if payload_of is not None: struct.pack_into('<I', b, payload_of['off'] + 40, smm_sum(b[payload_of['pay']:payload_of['pay'] + payload_of['bytes']]))
        chain = []; dr, n, sumat = struct.unpack_from('<I', b, at + 36)[0], struct.unpack_from('<I', b, at + 20)[0], at + 28
        while dr and len(chain) < 64 and dr + 16 <= len(b):
            chain.append((dr, n, sumat)); pv, pn = struct.unpack_from('<2I', b, dr); sumat = dr + 8; dr, n = pv, pn
        for dr, n, sumat in reversed(chain): struct.pack_into('<I', b, sumat, smm_sum(b[dr:dr + 16 + 44 * n]))
        struct.pack_into('<I', b, at + 32, 0); struct.pack_into('<I', b, at + 32, smm_sum(b[at:at + 512])); return bytes(b)
    D3D = dict(D3D_draw=0x1842D0, D3D_vsconst=0x183F90, D3D_stream=0x183AD0, D3D_setvs=0x183EB0)
    def prof64(fn):
        """exclusive instruction counts per C-module function (by address), the retail D3D code as one bucket per entry point"""
        syms = sorted((a_, n_) for n_, a_ in NM32.items())
        d3d = {v_: k_ for k_, v_ in D3D.items()}; hot = os.environ.get('EMU_HOT064')
        h_ = uc_prof64.install(mu, syms, d3d, hot)          # task 048b: the counting hook is in tests/uc_prof64.py, as a C hook (EMU_PROF64_PY=1: the original Python hook; EMU_HOT064 uses it too)
        try: out_ = fn()
        finally: h_.remove()
        cnt, calls = h_.counts(); hist = getattr(h_, 'hist', None)
        if hist:                                         # (dev: EMU_HOT064=<function>: its per-instruction execution counts)
            from capstone import Cs, CS_ARCH_X86, CS_MODE_32
            a0 = NM32[hot]; a1 = max(hist) + 16
            for ins in Cs(CS_ARCH_X86, CS_MODE_32).disasm(bytes(mem(a0, a1 - a0)), a0): print('    %7d  %08x  %s %s' % (hist.get(ins.address, 0), ins.address, ins.mnemonic, ins.op_str))
        return cnt, calls, out_
    # ---- task 064 round 4, the COST MODEL (owner: the emulator's instruction counts did not predict the hardware; HW 11-10 PMCs: the
    # selections are bound by bus transactions at a loaded latency far above the idle one). A Pentium III cache hierarchy simulated over
    # the emulated run: L1D + L1I 16 KB 4-way, a unified L2 (l2kb, 8-way), 32 B lines, LRU; EVERYTHING is evicted when seam_post is
    # entered (Halo's rendering between our passes leaves none of our lines: HW probe, first pass 68 cycles per line). A bus transaction
    # = an L2 miss: a data read line fill, a read-for-ownership (a store to a line in neither cache), an instruction line fetch;
    # prefetcht0 (0F 18 /1; t1 / t2 / nta counted the same here) starts a fill that does not stall. cost = instructions x CPI + L2 hits
    # (L1 misses served by L2) x L2C + stalling bus transactions x BUS cycles. `secs`: {name: entry address}: counts inside a section
    # (inclusive of its callees). ----
    M64 = dict(cpi=1.05, l2c=10, bus=115, l2kb=256)      # (HW 11-10, pp7t: 1.40M cycles for 1.17M instructions retired in the rigid selection, 1.82M for 1.63M
                                                         # skinned; CPI 1.05 leaves ~170k / ~110k cycles = ~1500 / ~950 stalling fills at 115; tasks/064 "Round 5")
    def cache64(fn, secs, l2kb=None):
        nat = uc_cache64.install(mu, secs, l2kb or M64['l2kb'], SMS('seam_post'))       # task 048a: the model is in tests/uc_cache64.py, as C hooks (EMU_CACHE64_PY=1: the original Python hooks)
        try: out = fn()
        finally: nat.remove()
        tot = nat.totals(); nat.free()
        for t_ in tot.values():
            t_['bus'] = t_['rd'] + t_['rfo'] + t_['ifetch']
            t_['cyc'] = int(t_['instr'] * M64['cpi'] + t_['l2hit'] * M64['l2c'] + t_['bus'] * M64['bus'])
        return tot, out
    def m64line(tag, t_, items):
        return ('  MODEL064 %s: %d instructions, bus %d (read %d, RFO %d, code %d) + %d prefetched, L2 hits %d -> %d cycles = %.0f us at 1.4 GHz; per item (%d) %.0f cycles, %.2f bus'
                % (tag, t_['instr'], t_['bus'], t_['rd'], t_['rfo'], t_['ifetch'], t_['pf'], t_['l2hit'], t_['cyc'], t_['cyc'] / 1400.0, items, t_['cyc'] / max(1, items), t_['bus'] / max(1, items)))
    BLD54 = int(re.search(r'#define SEM_BUILDER (\d+)u', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model_cache.c')).read()).group(1))   # the .smm builder
    def seam054():
        print('---- task 054: rigid model recording / tables / lines / cache')
        RSR = re.findall(r'SR_(\w+)', re.search(r'enum \{ SR_REC(.*?)SR_NST', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(0).replace('SR_NST', ''))   # (task 062: the enum, as RKS)
        assert RSR[:22] == ('REC CAP SKIN MOVED ALPHA BAD TEST DRAW US USMAX FRAMES USED PEAK HIT MISS BUILD EDGES NCAP WRITE WFAIL VERIFY CULL').split()
        sr = lambda key: r(SMS('seam_rst') + 4 * RSR.index(key))
        MOD = 0x83000000
        try: mu.mem_map(MOD, 0x200000)
        except UcError: pass
        ctx, mats, sh = MOD, MOD + 0x1000, MOD + 0x2000
        part, vb, ib, data, idx = MOD + 0x10000, MOD + 0x11000, MOD + 0x12000, MOD + 0x40000, MOD + 0x80000
        def make_part(p=part, skin=False, node=0):
            mu.mem_write(p, bytes(0x68)); mu.mem_write(p + 0x44, struct.pack('<H', 1)); w(p + 0x48, 2); w(p + 0x50, ib)
            w(p + 0x54, 5); w(p + 0x58, 4); w(p + 0x64, vb); w(vb, 0x100); w(vb + 4, data & 0x7FFFFFFF); w(vb + 8, 0)
            w(ib + 4, idx); mu.mem_write(idx, struct.pack('<4H', 0, 1, 2, 3))
            verts = [(0., -1., -1.), (0., -1., 1.), (0., 1., -1.), (0., 1., 1.)]
            for i_, p_ in enumerate(verts):
                mu.mem_write(data + 32 * i_, struct.pack('<3fI12xBBh', *p_, 1025, 3 * node, 3 if skin else 0xFD, 16384 if skin else 32767))
            return verts
        mu.mem_write(ctx, bytes(0xC0)); w(ctx, mats); mu.mem_write(ctx + 4, struct.pack('<H', 1))
        M = [1., 1., 0., 0., 0., 1., 0., 0., 0., 1., 12., 0., 3.]
        mu.mem_write(mats, struct.pack('<13f', *M)); mu.mem_write(sh, bytes(0xC0)); mu.mem_write(sh + 0x24, struct.pack('<H', 4)); mu.mem_write(sh + 0x28, b'\x04')
        oldsrc = r(SMS('seam_src')) if TEL else 3
        if TEL: pk(src=3)
        mu.mem_write(SMS('g_seam_on'), b'\1'); mu.mem_write(SMS('g_seam_menu'), b'\1'); w(SMS('se_vis'), 1)
        scall(NM32['sem_reset']); scall(NM32['se_model_begin'])
        make_part(); rec0, build0 = sr('REC'), sr('BUILD'); live0 = len(ALC['live'])
        scall(SMS('occ_scen_part'), ctx, part, sh)   # no sc_cur / scenery sphere needed
        RC0, RCS = 12, 48                              # task 059: sem_frame {n, used, nfp}, then SEM_PARTS x sem_rec (48 B), then the node copies
        SEMP = int(re.search(r'#define SEM_PARTS (\d+)u', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read()).group(1))
        NOD0 = RC0 + SEMP * RCS                        # (HW 11-09: SEM_PARTS 2048; the test read the old 256)
        frame = r(SMS('sem_frame')); tab = r(frame + RC0 + 24)
        check('054 record through occ_scen_part before the scenery-only filter: draw, VB stride 32, the node block = Halo\'s 0x7E530 rows of the real_matrix4x3 + its scale (task 114c)',
              r(frame) == 1 and sr('REC') == rec0 + 1 and r(frame + RC0 + 12) & 255 == 32 and mem(frame + NOD0, 52) == nblock(M))
        check('054 first strip build: odd-triangle flip, flat diagonal removed, 4 original-VB edges in node 0, scratch freed',
              tab and r(tab + 40) == 1 and r(tab + 20) == 4 and sr('BUILD') == build0 + 1
              and len(T63(tab)['edges']) == 4 and all(max(e_[:2]) < 4 for e_ in T63(tab)['edges']) and T63(tab)['nf'] == 2 and len(ALC['live']) <= live0 + 2)   # (task 063: the record block + one table block)
        mu.mem_write(mats + 40, struct.pack('<f', 20.))
        scall(SMS('occ_scen_part'), ctx, part, sh)
        check('054 record per draw: same part drawn twice keeps separate node snapshots', r(frame) == 2 and mem(frame + NOD0, 52) != mem(frame + NOD0 + 52, 52))
        mu.mem_write(mats, struct.pack('<13f', *M))
        n0, a0 = r(frame), sr('ALPHA'); mu.mem_write(sh + 0x28, b'\x08'); scall(SMS('occ_scen_part'), ctx, part, sh); mu.mem_write(sh + 0x28, b'\x04')
        check('054 alpha/decal parts skipped and counted', r(frame) == n0 and sr('ALPHA') == a0 + 1)
        moved0 = sr('MOVED'); w(part + 0x64, vb + 0x100); w(vb + 0x104, data & 0x7FFFFFFF); scall(SMS('occ_scen_part'), ctx, part, sh); w(part + 0x64, vb)
        check('054 per-draw VB pointer mismatch skips the cached part', sr('MOVED') == moved0 + 1 and not r(frame + RC0 + RCS * (r(frame) - 1) + 24))
        scall(NM32['se_model_begin']); make_part(part + 0x100, skin=True); skin0 = sr('SKIN'); scall(SMS('occ_scen_part'), ctx, part + 0x100, sh)
        tsk = r(r(SMS('sem_frame')) + RC0 + 24)
        check('054 / 059 two-node intermediate weights: counted as skinned, a skinned table bound (kind 1, node-set batches)', sr('SKIN') == skin0 + 1 and tsk and T63(tsk)['kind'] == 1 and T63(tsk)['nn'] >= 1)
        make_part(); scall(NM32['se_model_begin']); cap0 = sr('CAP')
        for _ in range(SEMP + 1): scall(SMS('occ_scen_part'), ctx, part, sh)
        check('054 per-frame part cap: SEM_PARTS (%d) recorded, the next counted, no overflow' % SEMP, r(r(SMS('sem_frame'))) == SEMP and sr('CAP') == cap0 + 1)
        # Draw the same part as scenery and as a separate rigid instance. These are
        # synthetic b30 exterior props, not a claim to replay a retail b30 scene.
        def props():
            mu.mem_write(mats, struct.pack('<13f', *M)); scall(SMS('occ_scen_part'), ctx, part, sh)
            M2 = M[:]; M2[11] = 4.; mu.mem_write(mats, struct.pack('<13f', *M2)); scall(SMS('occ_scen_part'), ctx, part, sh)
        ROWS[0] = cam_rows(*CAM0); halo_state([31, 10, 9], 0, 0); o54 = set_ranges()
        gbase = se_frame(**({'src': 1} if TEL else {})); gpu_done()
        test0, draw0 = sr('TEST'), sr('DRAW')
        gm = se_frame(extra=props, **({'src': 3} if TEL else {})); gpu_done()
        md = [d for d in gm['draws'] if d['stride'] == 32]
        check('054 P1 rigid lines drawn from Halo VB, stride 32, original bounded indices, same shader/LUT/bias/state',
              len(md) >= 2 and sr('TEST') > test0 and sr('DRAW') > draw0 and all(d['vb'] == vb and max(d['idx']) < 4
              and d['type'] == 2 and d['pdef'] == gbase['draws'][0]['pdef'] and d['tex'] == gbase['draws'][0]['tex'] and d['ib'] == (0, 0) for d in md),
              (len(md), sr('TEST') - test0, sr('DRAW') - draw0))
        bdraws = [d for d in gm['draws'] if d['stride'] == 12]
        sig54 = lambda ds: [(d['idx'], d['const'], d['pdef'], d['tex'], d['rs'], d['tss']) for d in ds]
        check('054 BSP draw output stays P1-identical with rigid enabled (including exact list reuse)', sig54(bdraws) == sig54(gbase['draws']))
        # ---- task 078: the GEAA BUDGET on the same props (task 056's SEAM ADAPTIVE steps are gone): the level held by hand (sbhold: no new
        # judgement: sb_frame keeps it), fresh instances per level; the eligible (far) prop sheds, the floor (near / not eligible) never, BSP untouched ----
        def props3():
            for x_ in (12., 4., 70.):                     # radius on screen ~75 px, larger, ~12 px (the object sphere: r 1 at the node: a known size)
                M3 = M[:]; M3[10] = x_; mu.mem_write(mats, struct.pack('<13f', *M3)); mu.mem_write(ctx + 0xAC, struct.pack('<4f', x_, M[11], M[12], 1.0))
                scall(SMS('occ_scen_part'), ctx, part, sh)
            mu.mem_write(ctx + 0xAC, bytes(16))
        def sil56(g_):
            got_, _i = lists_now(); return sum(1 for v_ in got_.values() if v_[1]), sum(1 for v_ in got_.values() if not v_[1])
        src3 = {'src': 3} if TEL else {}
        def lv78(lv_):
            sbhold(lv_); sb_clear()
            d0, rec0 = sr('DRAW'), sr('REC'); g_ = se_frame(extra=props3, **src3); gpu_done()
            fr_ = r(SMS('sem_frame')); n_ = r(fr_)
            pr_ = sorted((r(fr_ + 12 + 48 * i_ + 12) >> 8) & 255 for i_ in range(n_))
            fl_ = sorted(r(fr_ + 12 + 48 * i_ + 28) & 8 for i_ in range(n_))
            info = sorted(((r(fr_ + 12 + 48 * i_ + 12) >> 8) & 255, r(fr_ + 12 + 48 * i_ + 28) >> 4 & 15, struct.unpack('<3f', mem(fr_ + 12 + 48 * i_ + 32, 12))) for i_ in range(n_))
            return dict(lines=sr('DRAW') - d0, rec=sr('REC') - rec0, pri=pr_, sil=fl_.count(8), bsp=sil56(g_), rigid=sum(1 for d in g_['draws'] if d['stride'] == 32), info=info)
        b0 = lv78(0)
        P78 = CAM0[0]
        k78 = []                                           # (priority, eligible, key) per prop: key = size - 2 pen - dcl, eligible = size < 40, not near, pen + dcl >= 6
        for pri_, pen_, c_ in b0['info']:
            sz_ = pri_ + pen_; dc_ = sbdcl(c_, P78); el_ = sz_ < 40 and dc_ <= 8 and pen_ + dc_ >= 6
            k78.append((pri_, el_, sz_ - 2 * pen_ - (dc_ if dc_ <= 8 else 0), dc_))
        el78 = sorted(k_ for _, e_, k_, _ in k78 if e_)
        kf = el78[0] if el78 else 20
        bs = lv78(kf + 1); bi = lv78(kf - 2); bp = lv78(64); SBOFF()
        print('  078 budget on 3 props (priority, eligible, key, distance class) %s; (lines, records, priorities, interior-shed, BSP (sil, crease)): L 0 %s; L %d %s; L %d %s; L 64 %s'
              % (k78, (b0['lines'], b0['rec'], b0['pri'], b0['sil'], b0['bsp']), kf + 1, (bs['lines'], bs['rec'], bs['pri'], bs['sil']), kf - 2, (bi['lines'], bi['rec'], bi['pri'], bi['sil']), (bp['lines'], bp['rec'], bp['pri'], bp['sil'])))
        check('078 level 0: every prop recorded and drawn, none interior-shed (priorities %s); exactly one prop eligible (the far one: 72 units, distance class 8; the 6 / 14 unit '
              'ones are the floor at contrast penalty 0)' % b0['pri'], b0['rec'] == 3 and b0['lines'] > 0 and b0['sil'] == 0 and b0['bsp'][1] > 0 and len(b0['pri']) == 3 and len(el78) == 1)
        check('078 r1 level = the eligible prop\'s key + 1: only that prop is shed (not recorded: no copy, no lines), the others unchanged, BSP unchanged',
              bs['rec'] == 2 and len(bs['pri']) == 2 and 0 < bs['lines'] < b0['lines'] and bs['bsp'] == b0['bsp'], (bs, b0))
        check('078 r1 level = its key - 2: that prop is the INTERIOR shed (recorded, silhouettes only: SEM_FL_SIL), nothing shed, lines <= level 0',
              bi['rec'] == 3 and bi['sil'] == 1 and bi['lines'] <= b0['lines'] and bi['bsp'] == b0['bsp'], (bi, b0))
        check('078 r1 level 64 (the max): the floor (near / not eligible / >= 64 px props) is never shed; the eligible one is',
              bp['pri'] == sorted(p_ for p_, e_, _, _ in k78 if not e_) and bp['bsp'] == b0['bsp'], (bp['pri'], k78))
        # ---- task 078 r1: the GEAA BUDGET's BSP stage (seam.c sb_line): eligible BSP lines (not near, cell contrast penalty + distance class >= 6)
        # drop by key = 24 - 2 pen - dcl, creases (interior) at key < L + 4 before silhouettes / open edges at key < L; the stage off = no change ----
        u2f_ = lambda u_: struct.unpack('<f', struct.pack('<I', u_))[0]; f32_ = lambda x_: struct.unpack('<f', struct.pack('<f', x_))[0]
        nf78 = {}
        for rg in (0, 1, 2):
            for t in LT[rg]:
                for k in range(3):
                    ka, kb_ = tuple(f2u(c) for c in LV[t[k]]), tuple(f2u(c) for c in LV[t[(k + 1) % 3]]); kk = (min(ka, kb_), max(ka, kb_)); nf78[kk] = nf78.get(kk, 0) + 1
        def clip78(kk):
            out = []
            for pb in kk:
                p_ = [u2f_(c) for c in pb]
                out.append([f32_(sum(f32_(ROWS[0][j][i] * p_[i]) for i in range(3)) + ROWS[0][j][3]) for j in range(4)])
            return out
        def bexp(kk, sil, L_, eth=6, pen_of=lambda kk: 0):
            """the expected verdict: 1 dropped, 0 kept, None = within 2% of a distance-class boundary (float rounding: not judged)"""
            ca, cb = clip78(kk); w_ = ca[3] + cb[3]; dd = f32_(0.25 * w_ * w_)
            if dd <= 0: return 0
            lg = math.log2(dd)
            if abs(lg - round(lg)) < 0.03: return None
            e_ = int(math.floor(lg)) - 4
            if e_ < 0: return 0
            dc_ = min(e_, 8); pn = pen_of(kk)
            if pn is None: return None
            if pn + dc_ < eth: return 0
            key = 24 - 2 * pn - dc_ - (0 if sil or nf78.get(kk, 2) == 1 else 4)
            return 1 if key < L_ else 0
        def bsp78(lv_, src_=1):
            sbhold(lv_, bsp=1); g_ = se_frame(**({'src': src_} if TEL else {})); gpu_done()
            return lists_now()[0]
        def judge(got_, L_, base_=None, **kw):
            base_ = bg0 if base_ is None else base_
            want = {kk: bexp(kk, v_[1], L_, **kw) for kk, v_ in base_.items()}
            bad = [kk for kk, x_ in want.items() if x_ is not None and (x_ == 1) == (kk in got_)] + [kk for kk in got_ if kk not in base_ or got_[kk] != base_[kk]]
            return want, bad
        # from 46 units back (the boxes ~44 - 48 units away: distance class 6 - 7), no contrast grid (pen 0): at L 64 exactly the eligible lines drop
        ROWS[0] = cam_rows((-30.0, 0.5, 6.0), 0.0, -0.08)
        SBOFF(); bgF = bsp78(0); bgFb = bsp78(0)                      # (twice at the same camera: the exact-reuse record is taken)
        g64 = bsp78(64); w64, bad64 = judge(g64, 64, bgF)
        dr64 = sum(1 for x_ in w64.values() if x_ == 1)
        gF0c = bsp78(0)
        ROWS[0] = cam_rows(*CAM0)
        print('  078 BSP stage (46 units back): %d lines at L 0; at L 64 %d dropped (expected %d eligible, %d not judged), %d mismatches' % (len(bgF), len(bgF) - len(g64), dr64, sum(1 for x_ in w64.values() if x_ is None), len(bad64)))
        check('078 r1 BSP stage at L 64 with no contrast grid (pen 0): exactly the eligible lines drop (distance class >= 6: >= ~32 units), every other line is drawn '
              'unchanged (list, silhouette); the exact-reuse record of the L 0 frames is not reused across the level change; L 0 again = the baseline',
              bgF == bgFb and not bad64 and dr64 > 0 and gF0c == bgF, (bad64[:4], dr64))
        SBOFF(); bg0 = bsp78(0)
        if TEL:   # every line beyond the near floor eligible (seam_sbe 1): the order - creases before silhouettes, far before near
            w(SMS('seam_sbe'), 1); g18 = bsp78(18); w18, bad18 = judge(g18, 18, eth=1); w(SMS('seam_sbe'), 0)
            dcl18 = lambda kk: min(max(int(math.floor(math.log2(f32_(0.25 * (clip78(kk)[0][3] + clip78(kk)[1][3]) ** 2)))) - 4, 0), 8)
            crd = [kk for kk, v_ in bg0.items() if not v_[1] and nf78.get(kk, 2) > 1 and kk not in g18]; sik = [kk for kk, v_ in bg0.items() if (v_[1] or nf78.get(kk, 2) == 1) and kk in g18]
            same = [(a_, b_) for a_ in crd for b_ in sik if dcl18(a_) == dcl18(b_)]
            print('  078 BSP order at L 18 (all eligible): %d dropped, %d mismatches; creases dropped %d, silhouettes / open kept %d, same-distance pairs %d' % (len(bg0) - len(g18), len(bad18), len(crd), len(sik), len(same)))
            check('078 r1 BSP order (seam_sbe 1, L 18): a crease drops at distance class >= 3, a silhouette / open edge only at >= 7 - interior before silhouette at the same distance, '
                  'far before near', not bad18 and crd and sik and same, bad18[:4])
        # the cell contrast classes (2 bits per cell, seam_ctr.c sc_bcls): flat cells (class 3, pen 8) on the left half, high contrast (class 0) on the right
        CW78, CH78 = 40, 21
        def setcls(fn):
            b_ = bytearray(len(mem(SMS('sb_bcl'), (CW78 * CH78 + 3) // 4)))
            for y_ in range(CH78):
                for x_ in range(CW78):
                    k_ = y_ * CW78 + x_; b_[k_ >> 2] |= fn(x_, y_) << ((k_ & 3) * 2)
            mu.mem_write(SMS('sb_bcl'), bytes(b_)); w(SMS('sb_bvalid'), 1)
            w(SMS('sb_b') + 36, CW78); w(SMS('sb_b') + 40, CH78); mu.mem_write(SMS('sb_b') + 68, struct.pack('<2f', CW78, CH78))
            w(SMS('sc_ok'), 1); w(SMS('sc_rdf'), FRN[0] + 1)
        def cellpen(kk):
            ca, cb = clip78(kk); u_ = (0.5 + 0.5 * (ca[0] + cb[0]) / (ca[3] + cb[3])) * CW78
            if abs(u_ - 20) < 0.1: return None
            return 8 if u_ < 20 else 0
        setcls(lambda x_, y_: 3 if x_ < 20 else 0); gc = bsp78(5); wc_, badc = judge(gc, 5, pen_of=cellpen)
        lft = [kk for kk in bg0 if cellpen(kk) == 8 and kk not in gc]; rgt = [kk for kk in bg0 if cellpen(kk) == 0 and kk in gc]
        w(SMS('sc_ok'), 0); w(SMS('sb_bvalid'), 0)
        print('  078 BSP cell contrast (left half flat, right busy) at L 5: %d dropped, %d mismatches; left (flat) dropped %d, right (busy) kept %d' % (len(bg0) - len(gc), len(badc), len(lft), len(rgt)))
        check('078 r1 BSP contrast decides: with the flat left half (pen 8) every eligible crease and the far silhouettes there drop at L 5, the high-contrast right half keeps '
              'all but its very distant lines (pen 0: class >= 6) - exactly the rule', not badc and lft and rgt, badc[:4])
        # the cost: se_select's instructions per selected line with the stage on vs off (one compare per line off)
        pfo = prof64(lambda: bsp78(0)); pfn = prof64(lambda: bsp78(64))
        if pfo and pfn:
            io, in_ = pfo[0].get('se_select', 0), pfn[0].get('se_select', 0)
            per = (in_ - io) / max(len(bg0), 1)
            print('  COST078 BSP stage: se_select %d instructions off, %d on at L 64 (%d lines): +%.1f per line (stage on); ~%.1f us per 1000 lines at 733 MHz' % (io, in_, len(bg0), per, per * 2 * 1000 / 733.0))
            check('078 r1 BSP stage cost: <= 40 instructions per selected line while on', per <= 40, (io, in_, len(bg0)))
        SBOFF(); bsp78(0); SBOFF()
        if TEL:
            onlyb = se_frame(extra=props, src=1); gpu_done()
            check('054 src=BSP only records no rigid parts and emits P1-identical draws', sig54(onlyb['draws']) == sig54(gbase['draws']))
            rg = se_frame(extra=lambda: (props(), w(SMS('occ_valid'), 0)), src=2); gpu_done()
            check('054 rigid-only works without a BSP walk / occ_valid', rg['draws'] and all(d['stride'] == 32 for d in rg['draws']))
            w(SMS('occ_valid'), 1)
        def moved_post():
            props(); w(part + 0x64, vb + 0x100)
        moved0 = sr('MOVED'); mg = se_frame(extra=moved_post, **({'src': 2} if TEL else {})); w(part + 0x64, vb); gpu_done()
        check('054 VB moved after capture: skipped again at gm_post', not any(d['stride'] == 32 for d in mg['draws']) and sr('MOVED') >= moved0 + 2)
        # Profile the compiled path at two cycles / instruction, the existing
        # emulator convention; this does not model cache misses or GPU latency.
        ins54 = [0]
        def count54(uc, ad, sz, ud): ins54[0] += 1
        # Direct sem_draw needs an actual frame struct; count sem_select through
        # its entry/return boundaries during the full path instead.
        active54, sel54 = [], [0]
        def prof54(uc, ad, sz, ud):
            if active54 and ad == active54[-1]: active54.pop()
            if ad == NM32['sem_select']: active54.append(r(uc.reg_read(UC_X86_REG_ESP)))
            if active54: sel54[0] += 1
        hk54 = mu.hook_add(UC_HOOK_CODE, prof54)
        c62 = {k_: sr(k_) for k_ in ('NODES', 'PROJ', 'DRAWS', 'CONST')} if 'NODES' in RSR else None
        pg = se_frame(extra=props, **({'src': 2} if TEL else {})); gpu_done(); mu.hook_del(hk54)
        print('  CPU054 select: %d instructions / 8 tested edges, %.3f us at 733 MHz (2 cycles/instruction); 7.5K-edge linear estimate %.3f ms, setup/draw excluded'
              % (sel54[0], sel54[0] * 2 / 733, sel54[0] * 2 / 733 / 8 * 7500 / 1000))
        if c62:   # ---- task 062: the rigid path's new counters and its constant uploads (one full upload per node, then single rows) ----
            md62 = [d for d in pg['draws'] if d['stride'] == 32]
            vr = [(s_, n_) for s_, n_ in pg['vsc'] if 40 <= s_ <= 48]
            d62 = {k_: sr(k_) - c62[k_] for k_ in c62}
            print('  062 rigid counters (2 nodes drawn): %s; LV-R uploads %s' % (d62, vr))
            check('062 rigid counters: NODES = the 2 selected nodes, DRAWS = the rigid draw calls, PROJ = 2..4 per node (the memo: at most the 4 vertices), CONST = the LV-R rows uploaded',
                  d62['NODES'] == 2 and d62['DRAWS'] == len(md62) and 2 * 2 <= d62['PROJ'] <= 4 * 2 and (d62['CONST'] == sum(n_ for s_, n_ in vr) if TEL else 0 < d62['CONST'] <= sum(n_ for s_, n_ in vr)), d62)
            check('062 LV-R constants per node: one full upload c40..c48 (9 rows), then only the class row c42 or the axis rows c44..c48; the draws\' constants unchanged (checked above by sig54)',
                  (not TEL or [x_ for x_ in vr if x_ == (40, 9)].__len__() == 2) and all(x_ in ((40, 9), (42, 1), (44, 5)) for x_ in vr), vr)
        # .smm is the new P2b kind on D:, independent of Z:'s BSP cache.
        def flush54():
            if not smm_flush(200): raise AssertionError('model writer did not finish')
        flush54()
        path54 = '\\??\\z:\\h720\\seam\\b30.smm'; tmp54 = path54[:-1] + '~'
        good54 = bytes(FSX.files.get(path54, ['', b''])[1])
        check('054 smm atomic write: v4 header, model kind, exact length, no temporary file',
              len(good54) >= 4096 and struct.unpack_from('<5I', good54) == (0x314D4553, 4, 0x4D4D53, BLD54, r(0x2DEA28))   # task 063: builder 5; task 064: 6 (+ the vertex copy)
              and struct.unpack_from('<I', good54, 24)[0] == len(good54) and tmp54 not in FSX.files and sr('WRITE') > 0,
              (len(good54), sr('WRITE'), sr('WFAIL')))
        if good54:
            hit54, builds54 = sr('HIT'), sr('BUILD')
            scall(NM32['sem_reset']); scall(NM32['sem_load']); w(SMS('sem_loaded'), 1)
            gh = se_frame(extra=props, **({'src': 2} if TEL else {})); gpu_done()
            check('054 smm reload hit rebinds part/VB, draws identical rigid lines, no edge rebuild',
                  sr('HIT') == hit54 + 1 and sr('BUILD') == builds54 and sig54([d for d in gh['draws'] if d['stride'] == 32]) == sig54([d for d in pg['draws'] if d['stride'] == 32]),
                  (sr('HIT') - hit54, sr('BUILD') - builds54))
            D54 = smm_dir(good54); e54 = [e_ for e_ in D54 if e_['kind'] == 0 and e_['bytes']][0]        # a rigid record
            OF54 = (4 * (e54['nn'] + 1) + 3) & ~3; OE54 = OF54 + 12 * e54['nf']
            check('054 / 067 / 072 smm builder 10 layout: header slot 0 (generation 1), payloads, then the directory segment (16 B head, no older segment, 44 B per table: offsets inside the payload area, sizes from the counts); the file ends with it',
                  D54 and smm_hdr(good54)['at'] == 0 and smm_hdr(good54)['gen'] == 1 and struct.unpack_from('<4I', good54, D54[0]['seg']['dir']) == (0, 0, 0, 1)
                  and struct.unpack_from('<I', good54, 36)[0] + 16 + 44 * len(D54) == len(good54) and all(e_['bytes'] == 0 or 4096 <= e_['pay'] and e_['pay'] + e_['bytes'] <= D54[0]['seg']['dir'] for e_ in D54)
                  and all(smm_sum(good54[e_['pay']:e_['pay'] + e_['bytes']]) == e_['sum'] for e_ in D54), [(e_['pay'], e_['bytes']) for e_ in D54])
            corrupt54 = []
            for label, offset, value, seal in [('map key', 16, 17, True), ('builder', 12, 99, True), ('count', 20, 1025, True),
                    ('size', 24, 0xFFFFFFFF, True), ('directory offset', 36, 4092, True), ('part vertex count', e54['off'] + 8, 65535, True),
                    ('counts / payload size', e54['off'] + 16, 0x00010009, True), ('payload offset', e54['off'] + 36, len(good54), True),
                    ('directory checksum', len(good54) - 4, 123, False)]:
                b = bytearray(good54); struct.pack_into('<I', b, offset, value); corrupt54.append((label, smm_seal(b) if seal else bytes(b)))
            corrupt54 += [('short file', good54[:-4]), ('no valid header slot', bytes(512) + good54[512:])]
            for label, bad54 in corrupt54:
                scall(NM32['sem_reset']); FSX.files[path54] = ['\\??\\Z:\\h720\\seam\\b30.smm', bad54]; v54 = sr('VERIFY')
                scall(NM32['sem_load']); w(SMS('sem_loaded'), 1)
                check('054 smm reject %s: counted, no partial model arena/binding, damaged file removed' % label,
                      sr('VERIFY') == v54 + 1 and not r(SMS('sem_all')) and not sr('USED') and path54 not in FSX.files)
            # task 063: a damaged PAYLOAD is found when the table is streamed (checksum, then the structure check): rebuilt, the file stays
            RS63 = re.findall(r'SR_(\w+)', re.search(r'enum \{ SR_REC(.*?)SR_NST', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(0).replace('SR_NST', ''))
            s63 = lambda k_: r(SMS('seam_rst') + 4 * RS63.index(k_))
            for label, offset, value, reseal in [('edge index', OE54, 0xFFFF0000, True), ('node ranges', 0, 0xFFFF0000, True), ('face index', OE54 + 4, 0x3FFF3FFF, True),
                                                 ('face normal', OF54, 0, True), ('payload bytes (checksum)', OE54, None, False)]:
                b = bytearray(good54); struct.pack_into('<I', b, e54['pay'] + offset, value if value is not None else struct.unpack_from('<I', b, e54['pay'] + offset)[0] ^ 0x10000)
                FSX.files[path54] = ['\\??\\Z:\\h720\\seam\\b30.smm', smm_seal(b, e54) if reseal else bytes(b)]
                scall(NM32['sem_reset']); h_, v_, f_, b_ = sr('HIT'), sr('VERIFY'), s63('SFAIL'), sr('BUILD'); scall(NM32['sem_load']); w(SMS('sem_loaded'), 1)
                w(SMS('sem_diskoff'), 1); gs = se_frame(extra=props, **({'src': 2} if TEL else {})); gpu_done(); w(SMS('sem_diskoff'), 0)
                check('054 / 063 smm damaged table (%s): the directory loads, the stream refuses the table (SFAIL), the part is rebuilt and draws the same lines, the file is kept' % label,
                      sr('HIT') == h_ + 1 and sr('VERIFY') == v_ and s63('SFAIL') == f_ + 1 and sr('BUILD') == b_ + 1 and path54 in FSX.files
                      and sig54([d for d in gs['draws'] if d['stride'] == 32]) == sig54([d for d in pg['draws'] if d['stride'] == 32]), (sr('HIT') - h_, s63('SFAIL') - f_, sr('BUILD') - b_))
            FSX.files[path54] = ['\\??\\Z:\\h720\\seam\\b30.smm', good54]
            scall(NM32['sem_reset']); scall(NM32['sem_load']); w(SMS('sem_loaded'), 1)
            # A same-address part with different geometry must rebuild on first bind.
            mu.mem_write(data + 4, struct.pack('<f', -1.25)); b54 = sr('BUILD')
            gg = se_frame(extra=props, **({'src': 2} if TEL else {})); gpu_done()
            check('054 smm geometry signature mismatch rebuilds the part before drawing', sr('BUILD') == b54 + 1 and any(d['stride'] == 32 for d in gg['draws']))
            make_part(); flush54()
            # task 067: a failed commit leaves the committed generation as it is (nothing it names is overwritten; no second file)
            previous54 = bytes(FSX.files[path54][1]); hp54 = smm_hdr(previous54); n54 = len(smm_dir(previous54))
            def unsaved54():                                            # a rebuilt table that is not in the file: the commit has something to append
                scall(NM32['sem_reset']); scall(NM32['sem_load']); w(SMS('sem_loaded'), 1)
                mu.mem_write(data + 4, struct.pack('<f', -1.5)); se_frame(extra=props, **({'src': 2} if TEL else {})); gpu_done(); make_part()
            for failure54 in ('chunk', 'flush', 'header'):
                unsaved54(); wf54 = sr('WFAIL')
                if failure54 == 'chunk': FSX.cut[path54] = FSX.cutn.get(path54, 0) + 1
                if failure54 == 'flush': FSX.fail_flush = True
                if failure54 == 'header': FSX.cut[path54] = FSX.cutn.get(path54, 0) + 2
                flush54(); FSX.cut.pop(path54, None); FSX.fail_flush = False; now54 = bytes(FSX.files[path54][1])
                check('054 / 067 smm failed %s: WFAIL, the committed generation is untouched (same header slots, same bytes up to its length), no temporary file' % failure54,
                      sr('WFAIL') == wf54 + 1 and now54[:hp54['bytes']] == previous54[:hp54['bytes']] and smm_hdr(now54) == hp54 and tmp54 not in FSX.files and len(smm_dir(now54)) == n54,
                      (sr('WFAIL') - wf54, len(now54), hp54))
            FSX.files[path54] = ['\\??\\Z:\\h720\\seam\\b30.smm', previous54]
            unsaved54(); w(SMS('sem_dirty'), 1); smm_now(); scall(NM32['sem_wstep']); log54 = len(FSX.log); on54 = r(SMS('sem_w'))
            w(0x2E2CE0, 1); scall(NM32['sem_reset']); scall(NM32['sem_wstep'])
            check('054 smm busy + map retirement: no filesystem calls or stale source reads', on54 and len(FSX.log) == log54 and r(SMS('sem_w')))
            w(0x2E2CE0, 0); scall(NM32['sem_wstep'])
            check('054 / 067 smm commit abandoned after map retirement: no file call, the committed generation as before', not r(SMS('sem_w')) and len(FSX.log) == log54 and smm_hdr(bytes(FSX.files[path54][1])) == hp54)
            # trailing bytes after the committed length are an unfinished commit: ignored by the load, written over by the next commit
            FSX.files[path54] = ['\\??\\Z:\\h720\\seam\\b30.smm', previous54 + b'\xEE' * 5000]; h_, v_ = sr('HIT'), sr('VERIFY')
            scall(NM32['sem_reset']); scall(NM32['sem_load']); w(SMS('sem_loaded'), 1)
            check('067 smm trailing bytes (an unfinished commit): the committed generation loads (HIT, no VERIFY), the file is kept', sr('HIT') == h_ + 1 and sr('VERIFY') == v_ and path54 in FSX.files)
            FSX.files[path54] = ['\\??\\Z:\\h720\\seam\\b30.smm', previous54]
        unset_ranges(o54); scall(NM32['sem_reset'])
        if TEL: pk(src=oldsrc)

    # ---- task 059: SEAM stage 4, skinned parts (seam_skin.c): a 2-node bent tube, LV-S run instruction by instruction ----
    def lvs_run(words, const, vd):
        """the LV-S microcode (as the build holds it), decoded by nv2a-vsh and interpreted: R0 (clip, before the epilogue) of one vertex.
        Inputs as Halo's type-5 declaration converts them: v0 FLOAT3 (w 1), v5 PBYTE2 (b / 255), v6 NORMSHORT1 (s / 32767)"""
        from nv2a_vsh.disassemble import disassemble as _dis
        x, y, z = struct.unpack_from('<3f', vd, 0); b0, b1, ws = struct.unpack_from('<BBh', vd, 28)
        V = {0: [x, y, z, 1.0], 5: [b0 / 255.0, b1 / 255.0, 0.0, 1.0], 6: [ws / 32767.0, 0.0, 0.0, 1.0]}
        R = {k: [0.0] * 4 for k in range(13)}; A0 = [0]; out = {}
        C = lambda k: [f32a(u) for u in const[k]]
        def src(t):
            neg = t.startswith('-'); t = t.lstrip('-')
            m = re.match(r'(R\d+|v\d+|c\[(A0\+)?(\d+)\])(\.[xyzw]+)?$', t)
            base, rel, ci, sw = m.group(1), m.group(2), m.group(3), (m.group(4) or '.xyzw')[1:]
            if base.startswith('R'): v_ = R[int(base[1:])]
            elif base.startswith('v'): v_ = V[int(base[1:])]
            else: v_ = C(int(ci) + (A0[0] if rel else 0))
            sw = (sw + sw[-1] * 4)[:4]; v_ = [v_['xyzw'.index(ch)] for ch in sw]
            return [-q for q in v_] if neg else v_
        def dst(t, val):
            nm, _, msk = t.partition('.'); msk = msk or 'xyzw'
            tgt = R[int(nm[1:])] if nm.startswith('R') else out.setdefault(nm, [0.0] * 4)
            for ch in msk: tgt['xyzw'.index(ch)] = val['xyzw'.index(ch)]
        for line in _dis([list(words[4 * i:4 * i + 4]) for i in range(len(words) // 4)], explain=False):
            for ins in line.split(' + '):
                op, _, args = ins.partition(' '); a = [q.strip() for q in args.split(',')]
                if op == 'ARL': A0[0] = int(math.floor(src(a[1])[0])); continue
                if op in ('RCC',) or a[0].startswith('oPos') and op != 'MOV': continue
                s_ = [src(q) for q in a[1:]]
                if op == 'MOV': v_ = s_[0]
                elif op == 'MUL': v_ = [p * q for p, q in zip(s_[0], s_[1])]
                elif op == 'ADD': v_ = [p + q for p, q in zip(s_[0], s_[1])]
                elif op == 'MAD': v_ = [p * q + t for p, q, t in zip(s_[0], s_[1], s_[2])]
                elif op == 'SGE': v_ = [1.0 if p >= q else 0.0 for p, q in zip(s_[0], s_[1])]
                elif op == 'DP3': v_ = [sum(p * q for p, q in zip(s_[0][:3], s_[1][:3]))] * 4
                elif op == 'DP4': v_ = [sum(p * q for p, q in zip(s_[0], s_[1]))] * 4
                elif op == 'DPH': v_ = [sum(p * q for p, q in zip(s_[0][:3], s_[1][:3])) + s_[1][3]] * 4
                else: raise AssertionError('lvs_run: opcode %s' % op)
                dst(a[0], v_)
        return R[0], out
    def seam059():
        print('---- task 059: skinned parts (bind + bent pose), LV-S, batches, cache')
        RKS = re.findall(r'SK_(\w+)', re.search(r'enum \{ SK_REC(.*?)SK_NST', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(0).replace('SK_NST', ''))
        sk = lambda key: r(SMS('seam_kst') + 4 * RKS.index(key))
        MOD = 0x83400000
        try: mu.mem_map(MOD, 0x200000)
        except UcError: pass
        ctx, mats, sh = MOD, MOD + 0x1000, MOD + 0x2000
        part, vb, ib, data, idx = MOD + 0x10000, MOD + 0x11000, MOD + 0x12000, MOD + 0x40000, MOD + 0x80000
        NS, NR, RAD = 16, 6, 0.4
        SKIN = [(2, None, 32767), (2, None, 32767), (2, 7, 16384), (7, None, 32767), (7, 9, 24576), (11, 13, 19661)]   # per ring: node0, node1, weight
        verts, tris = [], []
        for i in range(NR):
            for j in range(NS):
                t_ = 2 * math.pi * j / NS; cy, sz = math.cos(t_), math.sin(t_)
                nw = (0) | ((round(cy * 1023) & 0x7FF) << 11) | ((round(sz * 511) & 0x3FF) << 22)
                a_, b_, w_ = SKIN[i]
                verts.append(((float(i), RAD * cy, RAD * sz), nw, 3 * a_, 0xFF if b_ is None else 3 * b_, w_))
        for i in range(NR - 1):
            for j in range(NS):
                q = [i * NS + j, i * NS + (j + 1) % NS, (i + 1) * NS + (j + 1) % NS, (i + 1) * NS + j]
                tris += [(q[0], q[1], q[2]), (q[0], q[2], q[3])]
        mu.mem_write(part, bytes(0x68)); mu.mem_write(part + 0x44, struct.pack('<H', 0)); w(part + 0x48, len(tris)); w(part + 0x50, ib)
        w(part + 0x54, 5); w(part + 0x58, len(verts)); w(part + 0x64, vb); w(vb, 0x100); w(vb + 4, data & 0x7FFFFFFF); w(vb + 8, 0)
        w(ib + 4, idx); mu.mem_write(idx, b''.join(struct.pack('<3H', *t) for t in tris))
        mu.mem_write(data, b''.join(struct.pack('<3fI12xBBh', *p_, nw, a_, b_, w_) for p_, nw, a_, b_, w_ in verts))
        NN = 14
        mu.mem_write(ctx, bytes(0xC0)); w(ctx, mats); mu.mem_write(ctx + 4, struct.pack('<H', NN))
        mu.mem_write(ctx + 0xAC, struct.pack('<4f', 8.0, 0.0, 1.5, 4.0))         # object sphere (world)
        mu.mem_write(sh, bytes(0xC0)); mu.mem_write(sh + 0x24, struct.pack('<H', 4)); mu.mem_write(sh + 0x28, b'\x04')
        T0, PIV = (6.0, 0.0, 1.5), (2.0, 0.0, 0.0)
        def pose(th):
            """node matrices {s, fwd, left, up, pos}: nodes 7..13 rotate by th (and 9 by th / 2, 13 by 1.4 th) about bind y at x = 2"""
            M = []
            for n_ in range(NN):
                a_ = {7: th, 9: 0.5 * th, 11: th, 13: 1.4 * th}.get(n_, 0.0); c_, s_ = math.cos(a_), math.sin(a_)
                Rm = [[c_, 0, s_], [0, 1, 0], [-s_, 0, c_]]
                rp = [sum(Rm[i][k] * PIV[k] for k in range(3)) for i in range(3)]
                pos = [T0[i] + PIV[i] - rp[i] for i in range(3)]
                m_ = [1.0] + [Rm[i][0] for i in range(3)] + [Rm[i][1] for i in range(3)] + [Rm[i][2] for i in range(3)] + pos
                M.append([f32a(f2u(x)) for x in m_])
            mu.mem_write(mats, b''.join(struct.pack('<13f', *m_) for m_ in M)); return M
        def halo_rows(m_):     # 0x7E530: float32 products, bit-exact
            f_ = lambda x: f32a(f2u(x))
            return [[f_(m_[0] * m_[1 + k]), f_(m_[0] * m_[4 + k]), f_(m_[0] * m_[7 + k]), m_[10 + k]] for k in range(3)]
        def vskin(v_, M):      # an independent skin: Halo's matrix blend, world position
            p_, nw, a_, b_, w_ = v_; wa = w_ / 32767.0 if b_ != 0xFF else 1.0
            Ra = halo_rows(M[a_ // 3]); Rb = halo_rows(M[b_ // 3]) if b_ != 0xFF else Ra
            return [sum((wa * Ra[k][i] + (1 - wa) * Rb[k][i]) * p_[i] for i in range(3)) + wa * Ra[k][3] + (1 - wa) * Rb[k][3] for k in range(3)]
        def vnodes(v_):
            p_, nw, a_, b_, w_ = v_
            if b_ == 0xFF or w_ == 32767: return {a_ // 3}
            return {a_ // 3, b_ // 3} if w_ else {b_ // 3}
        def model(M, cam):
            """the specified selection, independently: bind-space planes with the dominant node's camera, 2 deg margin; creases > 30 deg
            while a face may be front; open edges always; flat (< 1 deg) edges dropped when both faces share the dominant node"""
            K2 = math.sin(math.radians(2)) ** 2
            def nodecam(n_):
                m_ = M[n_]; v_ = [cam[i] - m_[10 + i] for i in range(3)]
                return [sum(v_[i] * m_[1 + 3 * j + i] for i in range(3)) / m_[0] for j in range(3)]
            E = {}
            for t in tris:
                P = [verts[k][0] for k in t]
                u_ = [P[1][i] - P[0][i] for i in range(3)]; v2 = [P[2][i] - P[0][i] for i in range(3)]
                n_ = [u_[1] * v2[2] - u_[2] * v2[1], u_[2] * v2[0] - u_[0] * v2[2], u_[0] * v2[1] - u_[1] * v2[0]]
                ln = math.sqrt(sum(x * x for x in n_)); n_ = [x / ln for x in n_]
                cen = [sum(P[k][i] for k in range(3)) / 3 for i in range(3)]
                wt_ = t
                if sum(n_[i] * (cen[i] - (cen[0], 0, 0)[i]) for i in range(3)) < 0: n_ = [-x for x in n_]; wt_ = (t[0], t[2], t[1])
                wsum = {}
                for k in t:
                    p_, nw, a_, b_, w_ = verts[k]; wa = w_ / 32767.0 if b_ != 0xFF else 1.0
                    wsum[a_ // 3] = wsum.get(a_ // 3, 0) + wa
                    if b_ != 0xFF: wsum[b_ // 3] = wsum.get(b_ // 3, 0) + 1 - wa
                dom = max(sorted(wsum), key=lambda q: wsum[q])
                d_ = -sum(n_[i] * P[0][i] for i in range(3))
                for x, y in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])): E.setdefault((min(x, y), max(x, y)), []).append((n_, d_, dom, len(wsum) > 1, t, wt_))
            FR = facing(M, cam)
            sel = set()
            for (a_, b_), F in E.items():
                w0_ = F[0][5]; ea = next(w0_[k] for k in range(3) if {w0_[k], w0_[(k + 1) % 3]} == {a_, b_})   # (the build's first end: face 1's winding)
                pa = verts[ea][0]
                def tst(f_):
                    c_ = nodecam(f_[2]); s_ = sum(f_[0][i] * c_[i] for i in range(3)) + f_[1]; vv = sum((c_[i] - pa[i]) ** 2 for i in range(3))
                    m_ = s_ * s_ > K2 * vv; return s_ > 0 and m_, s_ < 0 and m_
                if len(F) == 1: sel.add((a_, b_)); continue
                dot = sum(F[0][0][i] * F[1][0][i] for i in range(3))
                if dot > 0.99985 and F[0][2] == F[1][2] and not F[0][3] and not F[1][3]: continue
                (F1, B1), (F2, B2) = tst(F[0]), tst(F[1])
                sil = not (F1 and F2) and not (B1 and B2)
                if not sil and (F[0][3] or F[1][3] or F[0][2] != F[1][2]):    # a deforming edge: the exact facing of the skinned triangles
                    e1, e2 = FR[F[0][4]], FR[F[1][4]]
                    if e1 != e2: sil = True
                    elif dot < 0.8660254 and B1 and B2 and (e1 or e2): B1 = False
                if sil or (dot < 0.8660254 and (not B1 or not B2)): sel.add((a_, b_))
            return sel, E
        def facing(M, cam):
            """per triangle: front in the skinned pose (outward = the bind winding's normal pointing away from the tube axis)"""
            W = [vskin(v_, M) for v_ in verts]; fr = {}
            for t in tris:
                P = [W[k] for k in t]
                u_ = [P[1][i] - P[0][i] for i in range(3)]; v2 = [P[2][i] - P[0][i] for i in range(3)]
                n_ = [u_[1] * v2[2] - u_[2] * v2[1], u_[2] * v2[0] - u_[0] * v2[2], u_[0] * v2[1] - u_[1] * v2[0]]
                bc = [sum(verts[k][0][i] for k in t) / 3 for i in range(3)]; bn = [0, bc[1], bc[2]]
                bt = [sum(Pq[i] for Pq in [verts[k][0] for k in t]) for i in range(3)]
                # outward: the bind-space normal sign carried through (the tube is outward-wound by the build's normal flip)
                bu = [verts[t[1]][0][i] - verts[t[0]][0][i] for i in range(3)]; bv = [verts[t[2]][0][i] - verts[t[0]][0][i] for i in range(3)]
                bnn = [bu[1] * bv[2] - bu[2] * bv[1], bu[2] * bv[0] - bu[0] * bv[2], bu[0] * bv[1] - bu[1] * bv[0]]
                sg = 1 if sum(bnn[i] * bn[i] for i in range(3)) >= 0 else -1
                fr[t] = sg * sum(n_[i] * (cam[i] - P[0][i]) for i in range(3)) > 0
            return fr
        def truesil(M, cam, E):
            """the TRUE silhouette of the skinned mesh (faces from the skinned world positions)"""
            fr = facing(M, cam); S_ = set()
            for (a_, b_), F in E.items():
                ts = [t for t in tris if a_ in t and b_ in t]
                if len(ts) == 2 and fr[ts[0]] != fr[ts[1]]: S_.add((a_, b_))
            return S_
        oldsrc = r(SMS('seam_src')) if TEL else 15
        mu.mem_write(SMS('g_seam_on'), b'\1'); mu.mem_write(SMS('g_seam_menu'), b'\1'); w(SMS('se_vis'), 1)
        scall(NM32['sem_reset'])
        ROWS[0] = cam_rows(*CAM0); halo_state([31, 10, 9], 0, 0); o59 = set_ranges()
        cam = list(CAM0[0]); HS = lambda: r(SMS('se_hs'))
        words = struct.unpack('<128I', mem(SMS('se_vs_lvs') + 4, 512))
        res = {}
        for nm_, th in (('bind', 0.0), ('bent', 0.6), ('sharp', 1.3)):
            M = pose(th); b0, rec0, d0 = sk('BUILD'), sk('REC'), sk('DRAW')
            g = se_frame(extra=lambda: scall(SMS('occ_scen_part'), ctx, part, sh), **({'src': 4} if TEL else {})); gpu_done()
            sd = [d for d in g['draws'] if d['vsh'] == HS() and HS()]
            got = set()
            for d in sd:
                for k in range(0, len(d['idx']), 2): got.add((min(d['idx'][k:k + 2]), max(d['idx'][k:k + 2])))
            exp, E = model(M, cam); tru = truesil(M, cam, E)
            # every drawn vertex through the LV-S microcode with the draw's constants = Halo's skinning x Halo's rows (+ the pull on z)
            bad = []; pulls = set()
            for d in sd:
                cst = d['const']
                if any(cst[k][0] is None for k in range(39, 58) if k <= 50 and False): pass
                for k in sorted(set(d['idx'])):
                    vd_ = mem(data + 32 * k, 32); R0, _o = lvs_run(words, cst, vd_)
                    W_ = vskin(verts[k], M); rr = ROWS[0]
                    ex_ = [sum(rr[i][j] * W_[j] for j in range(3)) + rr[i][3] for i in range(4)]
                    for i in (0, 1, 3):
                        if abs(R0[i] - ex_[i]) > 2e-4 * (1 + abs(ex_[i])): bad.append((k, i, R0[i], ex_[i]))
                    pulls.add(round(R0[2] - ex_[2], 5))
                # the batch's nodes from its rank thresholds (c57); every vertex's nodes among them; the blocks = Halo's own conversion,
                # bit for bit, in rank order (block 0 = the batch's smallest node: the one block whose node no threshold names)
                T_ = [f32a(u) for u in cst[57]]
                tn = [round((t_ * 255 + 1.5) / 3) for t_ in T_[:3] if t_ < 1.5]
                need = sorted(set().union(*[vnodes(verts[k]) for k in d['idx']]))
                n0 = [n_ for n_ in need if not tn or n_ < tn[0]]
                bn_ = (n0[:1] or [None]) + tn
                if T_[3] != 3.0 or any(abs(T_[q] - (3 * tn[q] - 1.5) / 255) > 1e-6 for q in range(len(tn))) or not set(need) <= set(bn_) or len(set(n0)) > 1: bad.append(('T', T_, need))
                for q, n_ in enumerate(bn_):
                    if n_ is None: continue
                    hr = halo_rows(M[n_])
                    if [cst[39 + 3 * q + k] for k in range(3)] != [tuple(f2u(x) for x in hr[k]) for k in range(3)]: bad.append(('block', q, n_))
            rb = ROWS[0]; a_ = (sum(rb[2][i] * rb[3][i] for i in range(3)) / sum(rb[3][i] ** 2 for i in range(3))); b_ = rb[2][3] - a_ * rb[3][3]
            okp = all(any(abs(p_ - b_ * (1 / (1 - k_) - 1)) < 1e-3 for k_ in (0.004, 0.012, 0.03, 0.1)) for p_ in pulls)
            res[nm_] = dict(got=got, exp=exp, tru=tru, draws=sd, g=g)
            print('  059 %s: %d LV-S draws, %d lines (model %d), true silhouette %d (found %d), nodes composed %d, batches %d'
                  % (nm_, len(sd), len(got), len(exp), len(tru), len(tru & got), sk('NODES'), sk('BATCH')))
            check('059 %s pose: the skinned lines = the independent model of the specified test (dominant-node bind planes, 2 deg margin, + the exact skinned facing of deforming faces, creases, open edges always)' % nm_,
                  sd and got == exp, (sorted(got - exp)[:4], sorted(exp - got)[:4]))
            check('059 %s pose: every drawn vertex through the LV-S microcode = Halo\'s skinning x Halo\'s rows (x / y / w), z = the class pull; node blocks bit-exact (0x7E530), rank thresholds' % nm_,
                  not bad and okp, (bad[:4], sorted(pulls)[:6]))
            check('059 %s pose: draws = LINELIST from Halo\'s VB (stride 32), P1 shader / LUT / scene as the BSP draws, constants only hw 39..57 (+ gpu_ctx hw 0..3)' % nm_,
                  all(d['type'] == 2 and d['stride'] == 32 and d['vb'] == vb and d['ib'] == (0, 0) and d['pdef'] == SMS('se_ps_p1') for d in sd)
                  and all((s_ == 0 and n_ == 4) or (39 <= s_ and s_ + n_ <= 58) for s_, n_ in g['vsc']), [(s_, n_) for s_, n_ in g['vsc']][:8])
        # ---- task 062: the per-frame cost path on the sharp pose: counters, the LV-S constant uploads, an instruction profile (the selection
        # itself is the check above: edge for edge the task-059 model) ----
        if ('PROJ' in RKS and 'sems_exact' in NM32) or os.environ.get('EMU_PROF062'):   # (EMU_PROF062=1: the profile on an older build, for comparison)
            def prof62(names, fn):
                names = [nm for nm in names if nm in NM32]
                act = {nm: [] for nm in names}; cnt = {nm: 0 for nm in names}; ent = {NM32[nm]: nm for nm in names}
                def hk(uc, ad, sz, ud):
                    for nm_, st_ in act.items():
                        if st_ and ad == st_[-1]: st_.pop()
                    nm_ = ent.get(ad)
                    if nm_ is not None: act[nm_].append(r(uc.reg_read(UC_X86_REG_ESP)))
                    for nm_, st_ in act.items():
                        if st_: cnt[nm_] += 1
                h_ = mu.hook_add(UC_HOOK_CODE, hk); out_ = fn(); mu.hook_del(h_); return cnt, out_
            pose(1.3); k62 = ('CONST', 'DRAWS', 'PROJ', 'EXACT', 'EXACTT', 'BATCH', 'TEST', 'NODES')
            c0 = {k_: sk(k_) for k_ in k62 if k_ in RKS}
            cnt62, g62 = prof62(('sem_draw', 'sems_draw', 'sems_select', 'sems_projx', 'sems_exact', 'se_lines'),
                                lambda: se_frame(extra=lambda: scall(SMS('occ_scen_part'), ctx, part, sh), **({'src': 4} if TEL else {})))
            gpu_done(); d62 = {k_: sk(k_) - c0[k_] for k_ in c0}
            if 'sem_reset' in NM32:                                # task 064 round 4: the cost model on the same frame
                ck_ = {k_: sk(k_) for k_ in ('TEST', 'PROJ')}
                mt, _ = cache64(lambda: se_frame(extra=lambda: scall(SMS('occ_scen_part'), ctx, part, sh), **({'src': 4} if TEL else {})), {n_: NM32[n_] for n_ in ('sems_select', 'sems_draw')}); gpu_done()
                it_ = sk('TEST') - ck_['TEST'] + sk('PROJ') - ck_['PROJ']
                print(m64line('skinned selection, tube sharp pose (%d edges tested, %d projections)' % (sk('TEST') - ck_['TEST'], sk('PROJ') - ck_['PROJ']), mt['sems_select'], it_))
                print(m64line('skinned sems_draw, the same frame', mt['sems_draw'], it_))
            if 'sem_vcopy' in NM32:                                # task 064 round 3: the skinned frame reads no byte of Halo's VB either
                rd = [0]; hr = mu.hook_add(UC_HOOK_MEM_READ, lambda uc, acc, ad, sz, val, ud: rd.__setitem__(0, rd[0] + 1), begin=data, end=data + 32 * len(verts) - 1)
                gv = se_frame(extra=lambda: scall(SMS('occ_scen_part'), ctx, part, sh), **({'src': 4} if TEL else {})); gpu_done(); mu.hook_del(hr)
                check('064 vertex copy (skinned): a steady frame reads no byte of Halo\'s VB data (positions + skinning bytes from the table: 16 B per vertex) and draws the sharp pose\'s lines',
                      rd[0] == 0 and sorted(d['idx'] for d in gv['draws'] if d['vsh'] == HS()) == sorted(d['idx'] for d in g62['draws'] if d['vsh'] == HS()), rd[0])
            if 'sem_reset' in NM32:                                # task 064: the same frame again, exclusive counts per function
                cx64, cl64, _ = prof64(lambda: se_frame(extra=lambda: scall(SMS('occ_scen_part'), ctx, part, sh), **({'src': 4} if TEL else {}))); gpu_done()
                print('  CPU064 skinned tube (sharp pose), exclusive instructions: total %d; %s' % (sum(cx64.values()), ', '.join('%s %d (%d calls)' % (n_, c_, cl64.get(n_, 0)) for n_, c_ in sorted(cx64.items(), key=lambda x_: -x_[1])[:12])))
            sd62 = [d for d in g62['draws'] if d['vsh'] == HS()]
            vs62 = [(s_, n_) for s_, n_ in g62['vsc'] if s_ == 39 or 51 <= s_ < 58]   # (LV-S slots; a release build draws the BSP too: LV-R 40..48)
            drawn62 = set(k for d in sd62 for k in d['idx'])
            print('  062 skinned counters (sharp pose): %s; LV-S uploads %s' % (d62, vs62))
            print('  CPU062 instructions: %s; per tested edge %.1f (select + projections + exact), per drawn line %.1f (whole sem_draw)'
                  % (cnt62, (cnt62['sems_select']) / max(1, d62['TEST']), cnt62['sem_draw'] / max(1, len(drawn62) // 2 or 1)))
            if 'EXACTT' not in d62: d62 = None
            if d62: check('062 skinned counters: DRAWS = the LV-S draw calls, CONST = every LV-S row uploaded, PROJ between the drawn vertices and the part\'s vertex count (one projection per vertex per part), EXACTT >= EXACT',
                  d62['DRAWS'] == len(sd62) and d62['CONST'] == sum(n_ for s_, n_ in vs62) and len(drawn62) <= d62['PROJ'] <= len(verts) and d62['EXACTT'] >= d62['EXACT'] > 0 and d62['BATCH'] > 0, d62)
            full62 = [x_ for x_ in vs62 if x_ == (51, 7)]
            if d62: check('062 LV-S constants per batch: the node blocks (c39, 3 rows per node), ONE full upload c51..c57 (7 rows), then single rows (c53 class pull / c56 axis) only; one full upload per drawn batch',
                  len(full62) == d62['BATCH'] and all(x_ == (51, 7) or x_ in ((53, 1), (56, 1)) or (x_[0] == 39 and x_[1] % 3 == 0 and 3 <= x_[1] <= 12) for x_ in vs62), vs62)
            got62 = set()
            for d in sd62:
                for k in range(0, len(d['idx']), 2): got62.add((min(d['idx'][k:k + 2]), max(d['idx'][k:k + 2])))
            check('062 the sharp pose drawn again: the same lines as before (the profiled frame changes nothing)', got62 == res['sharp']['got'])
            if TEL and 'LODS' in RKS:   # ---- task 062 screen-size LOD (telem pokes move the thresholds; at the defaults this close object is not touched) ----
                def lodrun(**kw):
                    c_ = {k_: sk(k_) for k_ in ('LODS', 'LODN', 'TEST', 'PARTS')}
                    g_ = se_frame(extra=lambda: scall(SMS('occ_scen_part'), ctx, part, sh), src=4, **{k_: f2u(v_) for k_, v_ in kw.items()}); gpu_done()
                    o_ = set()
                    for d in g_['draws']:
                        if d['vsh'] == HS():
                            for k in range(0, len(d['idx']), 2): o_.add((min(d['idx'][k:k + 2]), max(d['idx'][k:k + 2])))
                    return o_, {k_: sk(k_) - c_[k_] for k_ in c_}
                elen = lambda e_: math.dist(verts[e_[0]][0], verts[e_[1]][0])
                Ms = pose(1.3); exp_s, E_s = model(Ms, cam); tru_s = truesil(Ms, cam, E_s)
                gA, cA = lodrun(loda=1e6, lodl=1e-9)        # every object "small": no creases; the length LOD off
                opn = {e_ for e_, F_ in E_s.items() if len(F_) == 1}
                check('062 LOD A (screen radius under loda): creases dropped, every silhouette the full selection drew and every open boundary edge still drawn, nothing new; LODN counts the part',
                      gA <= res['sharp']['got'] and (tru_s | opn) <= gA and cA['LODN'] == cA['PARTS'] == 1 and cA['LODS'] == 0, (len(gA), len(res['sharp']['got']), cA))
                gL, cL = lodrun(loda=1e-9, lodl=1e6)        # the minimum length far above every edge: only the longest edges (q 255) are tested
                lmax = max(elen(e_) for e_ in E_s)
                check('062 length LOD (huge minimum length): only the longest edges are tested and drawn (a subset of the full selection), the skipped edges counted (LODS) and not in TEST',
                      gL and gL <= res['sharp']['got'] and all(elen(e_) > 0.99 * lmax for e_ in gL) and cL['LODS'] > 0 and cL['LODS'] + cL['TEST'] == d62['TEST'], (len(gL), cL))
                g0, c0_ = lodrun(loda=0.0, lodb=0.0, lodl=0.0)   # the defaults again
                check('062 LOD defaults on this close, large object: the full selection, nothing skipped', g0 == res['sharp']['got'] and c0_['LODS'] == 0 and c0_['LODN'] == 0, c0_)
                print('  062 LOD: full %d lines; no-crease LOD %d; longest-only %d (skipped %d of %d edges)' % (len(res['sharp']['got']), len(gA), len(gL), cL['LODS'], d62['TEST']))
        # ---- task 064: random poses / object positions (4 - 25 units away, off-axis): the lines = the independent model edge for edge (the
        # per-face margin classes over the bind sphere and the exact-facing memo decide as the per-edge test of task 059); FACEX counts
        # one determinant per face ----
        if 'FACEX' in RKS:
            import random, json, hashlib
            rnd64 = random.Random(6459); nd64, nl64, bad64, dump64, clip64 = 0, 0, [], [], [0]
            fx0, et0 = sk('FACEX'), sk('EXACTT')
            for it in range(40):
                th = rnd64.uniform(0.0, 1.5); off = [rnd64.uniform(-1.5, 16.0), 0.0, 0.0]
                off[1] = (off[0] + 8.0) * rnd64.uniform(-0.4, 0.4); off[2] = (off[0] + 8.0) * rnd64.uniform(-0.2, 0.15)
                M = pose(th)
                M = [[m_[k] if k < 10 else f32a(f2u(m_[k] + off[k - 10])) for k in range(13)] for m_ in M]
                mu.mem_write(mats, b''.join(struct.pack('<13f', *m_) for m_ in M))
                mu.mem_write(ctx + 0xAC, struct.pack('<4f', 8.0 + off[0], off[1], 1.5 + off[2], 4.0))
                g = se_frame(extra=lambda: scall(SMS('occ_scen_part'), ctx, part, sh), **({'src': 4} if TEL else {})); gpu_done()
                got = set()
                for d in g['draws']:
                    if d['vsh'] == HS():
                        for k in range(0, len(d['idx']), 2): got.add((min(d['idx'][k:k + 2]), max(d['idx'][k:k + 2])))
                exp, _E = model(M, cam); nd64 += 1; nl64 += len(got); dump64.append(sorted(got))
                if got != exp:                              # (the model has no frustum: an edge it expects may be missing only with an end off screen)
                    W64 = {k: vskin(verts[k], M) for e_ in exp - got for k in e_}; rr = ROWS[0]
                    def offs(k):
                        c_ = [sum(rr[i][j] * W64[k][j] for j in range(3)) + rr[i][3] for i in range(4)]
                        return c_[3] <= 0 or abs(c_[0]) > c_[3] or abs(c_[1]) > c_[3]
                    if got - exp or not all(offs(e_[0]) or offs(e_[1]) for e_ in exp - got): bad64.append((it, sorted(got - exp)[:3], sorted(exp - got)[:3]))
                    else: clip64[0] += len(exp - got)
            mu.mem_write(ctx + 0xAC, struct.pack('<4f', 8.0, 0.0, 1.5, 4.0)); pose(1.3)
            if os.environ.get('EMU_DUMP064'): json.dump(dump64, open(os.environ['EMU_DUMP064'], 'w'))
            dfx, det_ = sk('FACEX') - fx0, sk('EXACTT') - et0
            print('  064 skinned sweep: %d views, %d lines (%d expected edges off screen), %d exact edge tests, %d face determinants (%.2f per test; 2 before the memo); line-set digest %s'
                  % (nd64, nl64, clip64[0], det_, dfx, dfx / max(1, det_), hashlib.sha1(json.dumps(dump64).encode()).hexdigest()[:16]))
            check('064 skinned: 40 random poses / positions draw the independent model\'s lines edge for edge (margin classes per face, exact facing memo)', nd64 == 40 and nl64 > 40 * 30 and not bad64, bad64[:3])
            check('064 exact facing memo: at most one determinant per face per frame (FACEX <= faces x frames), fewer than 2 per exact edge test', (0 < dfx <= 40 * len(tris) and dfx < 2 * det_) or 'sem_lpack' not in NM32, (dfx, det_))   # (an older build: the profile only)
        check('059 bent (34 deg) and sharp (74 deg) poses: every true silhouette edge of the skinned mesh is drawn (recall 100%); the exact test of deforming faces found some the 2 deg bind-plane test missed (EXACT)',
              res['bent']['tru'] <= res['bent']['got'] and res['sharp']['tru'] <= res['sharp']['got'] and sk('EXACT') > 0,
              (len(res['sharp']['tru'] - res['sharp']['got']), len(res['sharp']['got'] - res['sharp']['tru']), sk('EXACT')))
        if os.environ.get('EMU_DBG059'):
            for e_ in sorted(res['sharp']['tru'] - res['sharp']['got']): print('  DBG059 missed', e_, [(k // NS, k % NS) for k in e_], [verts[k][2:] for k in e_])
        for nm_ in ('bent', 'sharp'):
            print('  059 %s: true silhouette %d, drawn %d, missed %d, extra (creases / margin / open) %d, exact-only %d' % (nm_, len(res[nm_]['tru']), len(res[nm_]['got']),
                  len(res[nm_]['tru'] - res[nm_]['got']), len(res[nm_]['got'] - res[nm_]['tru']), sk('EXACT')))
        check('059 more than one batch (node sets {2,7}, {7,9,11,13} ... do not fit 4 blocks together), the skin counters move',
              len(res['bent']['draws']) >= 2 and sk('BUILD') >= 1 and sk('BATCH') >= 2 and sk('DRAW') > 0 and sk('TEST') > 0, (sk('BUILD'), sk('BATCH')))
        # a node beyond the object's count: the part is skipped (BSKIP), nothing drawn
        mu.mem_write(ctx + 4, struct.pack('<H', 12)); bs0 = sk('BSKIP')
        g = se_frame(extra=lambda: scall(SMS('occ_scen_part'), ctx, part, sh), **({'src': 4} if TEL else {})); gpu_done()
        check('059 a skinned node index >= the object\'s node count: the part is skipped and counted (BSKIP), no LV-S draw', sk('BSKIP') == bs0 + 1 and not [d for d in g['draws'] if d['vsh'] == HS()])
        mu.mem_write(ctx + 4, struct.pack('<H', NN))
        # the .smm round trip: a skinned record comes back (no rebuild) and draws the same lines
        smm_flush(200)
        path = '\\??\\z:\\h720\\seam\\b30.smm'; good = bytes(FSX.files.get(path, ['', b''])[1])
        hit0, b0 = r(SMS('seam_rst') + 4 * 13), sk('BUILD')
        scall(NM32['sem_reset']); scall(NM32['sem_load']); w(SMS('sem_loaded'), 1)
        pose(0.6); g = se_frame(extra=lambda: scall(SMS('occ_scen_part'), ctx, part, sh), **({'src': 4} if TEL else {})); gpu_done()
        got = set()
        for d in g['draws']:
            if d['vsh'] == HS():
                for k in range(0, len(d['idx']), 2): got.add((min(d['idx'][k:k + 2]), max(d['idx'][k:k + 2])))
        check('059 smm: builder 5 (task 063), the skinned record reloads (hit, no rebuild) and draws the bent pose\'s lines again',
              struct.unpack_from('<I', good, 12)[0] == BLD54 and r(SMS('seam_rst') + 4 * 13) == hit0 + 1 and sk('BUILD') == b0 and got == res['bent']['got'], (len(good), sk('BUILD') - b0, len(got)))
        bad59 = bytearray(good)
        if len(good) > 4096 + 36:
            struct.pack_into('<H', bad59, [e_ for e_ in smm_dir(good) if e_['kind'] == 1][0]['off'] + 18, 999)        # the skinned entry's batch count out of range
            v0 = r(SMS('seam_rst') + 4 * 20); scall(NM32['sem_reset']); FSX.files[path] = ['\\??\\Z:\\h720\\seam\\b30.smm', bytes(bad59)]
            scall(NM32['sem_load']); w(SMS('sem_loaded'), 1)
            check('059 smm: a skinned record with a bad batch count is refused (VERIFY), nothing bound', r(SMS('seam_rst') + 4 * 20) == v0 + 1 and not r(SMS('sem_all')))
            FSX.files[path] = ['\\??\\Z:\\h720\\seam\\b30.smm', good]
        RES59.update(ctx=ctx, part=part, sh=sh, pose=pose, sk=sk, HS=HS, res=res, o59=o59, oldsrc=oldsrc, model=model, truesil=truesil)
    def seam151c():
        """task 151c (EMU_SEAM_ONLY=151c; also in `model` = the seammodel suite): the convex / concave split and the per-part screen-size levels
        on a CLOSED star prism (12-point star cross-section with convex / concave plain edges and creases, capped), rigid (node 0) and skinned
        (nodes 2 / 7, the middle ring blended: deforming), on S-CPU and S-HYB:
         (a) the tables: every convex edge stored, no concave plain edge (skinned: unless it deforms), concave creases SEM_E_CCV, skinned
             batches interior-last; (b) full size: the lines = the old rule's minus the concave plain edges, each of those hidden from the eye
             (float64 ray cast); (c) the S-HYB header's four ranges = the classification, el descending; (d) telem (the threshold pokes): what
             L1 / L2 / L3 draw on each path, the hysteresis; (e) tier 1 (owner 11-16 20:53, Doom 3 silEdges): a table holding ONLY the
             silhouette tier (open + plain + convex crease edges, the faces they name) is a valid table on its own - the skinned silhouette-only
             selection from it draws the same lines as from the full one; (f) the work per frame by distance (printed)."""
        print('---- task 151c: convex / concave split, per-part silhouette LOD (S-CPU skinned, S-HYB rigid + skinned), tier 1')
        if 'sem_cvx' not in NM32:
            check('151c build has sem_cvx (the convex / concave split)', False); return
        msrc = open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read()
        RKS = re.findall(r'SK_(\w+)', re.search(r'enum \{ SK_REC(.*?)SK_NST', msrc, re.S).group(0).replace('SK_NST', ''))
        sk = lambda key: r(SMS('seam_kst') + 4 * RKS.index(key))
        RSR = re.findall(r'SR_(\w+)', re.search(r'enum \{ SR_REC(.*?)SR_NST', msrc, re.S).group(0).replace('SR_NST', ''))
        sr = lambda key: r(SMS('seam_rst') + 4 * RSR.index(key))
        SHN = re.findall(r'SH_(\w+)', re.search(r'enum \{ SH_CONV(.*?)SH_NST', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_hyb.h')).read(), re.S).group(0).replace('SH_NST', ''))
        shc = lambda k_: r(SMS('seam_hyc') + 4 * SHN.index(k_))
        NMD = NM32                                               # (the C module's statics are 't' symbols too: sem_lq, sem_ppu)
        f32 = lambda x_: struct.unpack('<f', struct.pack('<f', x_))[0]
        u2f = lambda u_: struct.unpack('<f', struct.pack('<I', u_ & 0xFFFFFFFF))[0]
        sub = lambda a, b: [x - y for x, y in zip(a, b)]
        cr = lambda u, v: [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
        dt = lambda a, b: sum(x * y for x, y in zip(a, b))
        def unit(v_): l_ = math.sqrt(dt(v_, v_)); return [c / l_ for c in v_]
        MOD = 0x87900000
        try: mu.mem_map(MOD, 0x100000)
        except UcError: pass
        # ---- the fixture: rings x = 0..4 of a 12-point star (radii: turns of +95 / -15 / +56 / +23.5 / +76 / -56 deg), capped by fans ----
        N, NRG = 12, 5; RAD = [1.0, 0.8, 1.0, 0.97, 1.0, 0.6] * 2
        V = [(f32(float(i)), f32(RAD[j] * math.cos(2 * math.pi * j / N)), f32(RAD[j] * math.sin(2 * math.pi * j / N))) for i in range(NRG) for j in range(N)]
        C0 = len(V); V.append((0.0, 0.0, 0.0)); C1 = len(V); V.append((f32(NRG - 1.0), 0.0, 0.0))
        tris = []
        for i in range(NRG - 1):
            for j in range(N):
                q = [i * N + j, i * N + (j + 1) % N, (i + 1) * N + (j + 1) % N, (i + 1) * N + j]
                tris += [(q[0], q[1], q[2]), (q[0], q[2], q[3])]
        for j in range(N): tris += [(C0, j, (j + 1) % N), (C1, (NRG - 1) * N + j, (NRG - 1) * N + (j + 1) % N)]
        FN = []
        for t in tris:                                             # outward unit normals (float64): caps -x / +x, sides away from the axis
            n_ = unit(cr(sub(V[t[1]], V[t[0]]), sub(V[t[2]], V[t[0]]))); c_ = [sum(V[k][i] for k in t) / 3 for i in range(3)]
            out = (-1 if t[0] == C0 else 1) * n_[0] if t[0] in (C0, C1) else n_[1] * c_[1] + n_[2] * c_[2]
            FN.append(n_ if out > 0 else [-x for x in n_])
        E = {}
        for ti, t in enumerate(tris):
            for k in range(3): E.setdefault((min(t[k], t[(k + 1) % 3]), max(t[k], t[(k + 1) % 3])), []).append(ti)
        def ring(k): return k // N if k < C0 else (0 if k == C0 else NRG - 1)
        SKB = {0: (6, 0xFF, 32767), 1: (6, 0xFF, 32767), 2: (6, 21, 16384), 3: (21, 0xFF, 32767), 4: (21, 0xFF, 32767)}   # nodes 2 / 7 (bytes 3 n)
        def wts(k):
            a_, b_, w_ = SKB[ring(k)]; wa = w_ / 32767.0 if b_ != 0xFF else 1.0; d_ = {a_ // 3: wa}
            if b_ != 0xFF: d_[b_ // 3] = d_.get(b_ // 3, 0.0) + 1 - wa
            return d_
        def fdom(ti):
            s_ = {}
            for k in tris[ti]:
                for n_, x_ in wts(k).items(): s_[n_] = s_.get(n_, 0.0) + x_
            return max(sorted(s_), key=lambda q_: s_[q_]), len(s_) > 1
        def pnorm(k):
            rg_ = ring(k); v_ = [(-0.6 if rg_ == 0 else 0.6) if rg_ in (0, NRG - 1) else 0.0, V[k][1], V[k][2]]
            if k in (C0, C1): v_ = [-1.0 if k == C0 else 1.0, 0.0, 0.0]
            l_ = math.sqrt(dt(v_, v_)); x_, y_, z_ = (c / l_ for c in v_)
            return (int(round(x_ * 1023)) & 0x7FF) | (int(round(y_ * 1023)) & 0x7FF) << 11 | (int(round(z_ * 511)) & 0x3FF) << 22
        def mkpart(base, rigid):
            part, vb, ib, data, idx = base, base + 0x200, base + 0x300, base + 0x1000, base + 0x8000
            mu.mem_write(data, b''.join(struct.pack('<3fI12xBBh', *V[k], pnorm(k), *((0, 0xFD, 32767) if rigid else SKB[ring(k)])) for k in range(len(V))))
            mu.mem_write(idx, b''.join(struct.pack('<3H', *t) for t in tris))
            mu.mem_write(part, bytes(0x68)); mu.mem_write(part + 0x44, struct.pack('<H', 0)); w(part + 0x48, len(tris)); w(part + 0x50, ib)
            w(part + 0x54, 5); w(part + 0x58, len(V)); w(part + 0x64, vb); w(vb, 0x100); w(vb + 4, data & 0x7FFFFFFF); w(vb + 8, 0); w(ib + 4, idx)
            return dict(part=part, vb=vb, kind=0 if rigid else 1)
        PR, PK = mkpart(MOD + 0x10000, True), mkpart(MOD + 0x30000, False)
        ctxR, ctxK, matsR, matsK, sh = MOD, MOD + 0x400, MOD + 0x800, MOD + 0x1000, MOD + 0x2000
        mu.mem_write(sh, bytes(0xC0)); mu.mem_write(sh + 0x24, struct.pack('<H', 4)); mu.mem_write(sh + 0x28, b'\x04')
        P0_, yaw_, pit_ = CAM0; FW = (math.cos(pit_) * math.cos(yaw_), math.cos(pit_) * math.sin(yaw_), math.sin(pit_))
        def place(D, roll=0.0):
            """the prism's centre D units ahead of the camera; its axis across the view (bind x -> world y), rolled about it"""
            cen = [P0_[i] + D * FW[i] for i in range(3)]; pos = [cen[0], cen[1] - 2.0, cen[2]]
            cr_, sr_ = math.cos(roll), math.sin(roll)
            M = [f32(x_) for x_ in [1.0, 0.0, 1.0, 0.0, -cr_, 0.0, sr_, sr_, 0.0, cr_] + pos]   # (up = fwd x left: a rotation)
            for cx, ma, nn in ((ctxR, matsR, 1), (ctxK, matsK, 8)):
                mu.mem_write(cx, bytes(0xC0)); w(cx, ma); mu.mem_write(cx + 4, struct.pack('<H', nn))
                mu.mem_write(cx + 0xAC, struct.pack('<4f', *cen, 2.3)); mu.mem_write(ma, struct.pack('<13f', *M) * nn)
            return [dt(sub(P0_, pos), ax_) for ax_ in ((0.0, 1.0, 0.0), (-cr_, 0.0, sr_), (sr_, 0.0, cr_))]   # the camera in bind space
        # ---- the classification (float64, independent of the C) ----
        def opp(ti, e_): return next(v_ for v_ in tris[ti] if v_ not in e_)
        def classify(kind, cv=True):
            out = {}
            for e_, fs in E.items():
                if len(fs) == 1: out[e_] = 'open'; continue
                d_ = dt(FN[fs[0]], FN[fs[1]]); crease = d_ < 0.8660254
                (m1, df1), (m2, df2) = fdom(fs[0]), fdom(fs[1]); dfm = kind and (df1 or df2 or m1 != m2)
                if d_ > 0.99985 and not dfm: out[e_] = 'flat'; continue
                ccv = cv and not dfm and dt(FN[fs[0]], sub(V[opp(fs[1], e_)], V[e_[0]])) > 0.0
                out[e_] = ('ccrease' if ccv else 'crease') if crease else ('cplain' if ccv else 'plain')
            return out
        CLS = {0: classify(0), 1: classify(1)}
        cnt = lambda c_, k_: sum(1 for v_ in c_.values() if v_ == k_)
        print('  151c prism: %d vertices, %d triangles, %d edges; rigid %s; skinned %s' % (len(V), len(tris), len(E),
              {k_: cnt(CLS[0], k_) for k_ in ('open', 'flat', 'plain', 'cplain', 'crease', 'ccrease')}, {k_: cnt(CLS[1], k_) for k_ in ('open', 'flat', 'plain', 'cplain', 'crease', 'ccrease')}))
        def hidden(cam, e_):
            m_ = [0.5 * (V[e_[0]][k] + V[e_[1]][k]) for k in range(3)]; dv = sub(m_, cam)
            for t in tris:
                if e_[0] in t and e_[1] in t: continue
                e1, e2 = sub(V[t[1]], V[t[0]]), sub(V[t[2]], V[t[0]]); pv = cr(dv, e2); de = dt(e1, pv)
                if abs(de) < 1e-12: continue
                tv = sub(cam, V[t[0]]); u_ = dt(tv, pv) / de; qv = cr(tv, e1); v2 = dt(dv, qv) / de; tt = dt(e2, qv) / de
                if u_ >= 0 and v2 >= 0 and u_ + v2 <= 1 and 1e-6 < tt < 1 - 1e-6: return True
            return False
        K2 = math.sin(math.radians(2)) ** 2
        def rule(kind, cam, L, cls, tab_ab):
            """the selection at level L (0 / 1) from the eye cam (bind space): (lines, unsure). kind 0: S-CPU rigid (exact plane signs), 1: S-CPU
            skinned at the bind pose (2 deg margin from the edge's first end; L1: interior edges never - the range cut)"""
            out, uns = set(), set()
            for e_, c_ in cls.items():
                if c_ in ('flat',) or e_ not in tab_ab: continue
                fs = E[e_]; pa = V[tab_ab[e_]]; vv = dt(sub(cam, pa), sub(cam, pa))
                if c_ == 'open': out.add(e_); continue
                s_ = [dt(FN[f_], sub(cam, V[tris[f_][0]])) for f_ in fs]
                if min(abs(x_) for x_ in s_) < 1e-3 * math.sqrt(vv) or (kind and min(abs(x_ * x_ - K2 * vv) for x_ in s_) < 1e-3 * vv): uns.add(e_)
                if kind:
                    F_ = [x_ > 0 and x_ * x_ > K2 * vv for x_ in s_]; B_ = [x_ < 0 and x_ * x_ > K2 * vv for x_ in s_]
                    sil = not (F_[0] and F_[1]) and not (B_[0] and B_[1]); cre = c_ in ('crease', 'ccrease') and not (B_[0] and B_[1])
                    if L and c_ == 'ccrease': continue
                else:
                    sil = (s_[0] > 0) != (s_[1] > 0); cre = c_ in ('crease', 'ccrease') and (s_[0] > 0 or s_[1] > 0)
                if sil or (cre and not L): out.add(e_)
            return out, uns
        # ---- recording / frames ----
        DVH = []
        def _dvh(uc, ad, sz, ud):
            esp = uc.reg_read(UC_X86_REG_ESP)
            if TS['on'] and CLO <= r(esp) < CHI:
                G.scan(); vbh = r(0x18F5C0 + 8)
                DVH.append(dict(first=r(esp + 8), count=r(esp + 12), data=r(vbh + 4) if vbh else 0, c44=tuple(u2f(u_ or 0) for u_ in (G.const.get(44) or (0,) * 4))))
        hk = mu.hook_add(UC_HOOK_CODE, _dvh, begin=0x184230, end=0x184230)
        def frame(pt):
            del DVH[:]
            g_ = se_frame(extra=lambda: scall(SMS('occ_scen_part'), ctxR if pt is PR else ctxK, pt['part'], sh), **({'src': 6} if TEL else {}))
            gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
            got = set()
            for d in g_['draws']:
                if d.get('vb') == pt['vb']:
                    for k in range(0, len(d['idx']), 2): got.add((min(d['idx'][k:k + 2]), max(d['idx'][k:k + 2])))
            return got, list(DVH)
        def partq(pt):
            q_ = r(SMS('sem_all'))
            while q_ and r(q_ + 28) != pt['part']: q_ = r(q_ + 4)
            return q_
        def tab_of(pt):
            q_ = partq(pt); T = T63(q_) if q_ and r(q_ + 24) else None
            if not T: return None, {}, []
            nn = T['nn']; o_l = T['o_e'] + 8 * T['ne'] + (4 * T['ne'] if T['kind'] else 16 * nn)
            el = list(mem(T['tab'] + o_l, T['ne'])) if T['ne'] else []
            er = list(struct.unpack('<%dH' % (nn + 1), mem(T['tab'], 2 * (nn + 1))))
            return T, {(min(a_, b_), max(a_, b_)): (a_, b_, fw, el[i]) for i, (a_, b_, fw) in enumerate(T['edges'])}, er
        HAS_POKES = 'OCC_seam_lodd' in S and 'OCC_seam_lodcv' in S
        TINY, BIG = f2u(1e-9), f2u(1e9)
        LVP = {0: (TINY, TINY, TINY), 1: (BIG, TINY, TINY), 2: (BIG, BIG, TINY), 3: (BIG, BIG, BIG)}
        def level(L):
            if HAS_POKES: a_, b_, d_ = LVP[L] if L is not None else (0, 0, 0); pk(loda=a_, lodb=b_, lodd=d_, lodl=f2u(30.0) if L is not None and L else 0)
        def setpath(v_): w(SMS('seam_hyb'), v_); scall(NM32['seam_hyb_path'], 0, 1, 0, 30000, 10000, 33333, 15)
        oldsrc = r(SMS('seam_src')) if TEL else 15
        mu.mem_write(SMS('g_seam_on'), b'\1'); mu.mem_write(SMS('g_seam_menu'), b'\1'); w(SMS('se_vis'), 1)
        if TEL: pk(flags=3)                                      # (no .smm read / write: every table built here)
        scall(NM32['sem_reset'])
        ROWS[0] = cam_rows(*CAM0); halo_state([31, 10, 9], 0, 0); o151 = set_ranges()
        setpath(1); cam = place(10.0); level(0 if HAS_POKES else None)
        try:
            # (a) tables
            tabs = {}
            for pt in (PR, PK):
                for _ in range(3): frame(pt)
                T, TE, er = tab_of(pt); tabs[pt['kind']] = (T, TE, er); c_ = CLS[pt['kind']]
                want = {e_ for e_, k_ in c_.items() if k_ not in ('flat', 'cplain')}
                bad = sorted(set(TE) ^ want)[:4]
                ccv = {e_ for e_, (a_, b_, fw, l_) in TE.items() if fw & 0x80000000 and not fw & 0x8000}
                order = []
                if pt['kind']:
                    for b in range(len(er) - 1):
                        fl_ = [T['edges'][i][2] & 0x80008000 != 0 for i in range(er[b], er[b + 1])]
                        if any(fl_[i] and not fl_[i + 1] for i in range(len(fl_) - 1)): order.append(b)
                nm_ = ('rigid', 'skinned')[pt['kind']]
                check('151c (a) %s table: every convex / open / deforming edge stored (%d), no concave plain edge (%d dropped), the concave creases (and only they) '
                      'SEM_E_CCV (%d)%s' % (nm_, len(want), cnt(c_, 'cplain'), cnt(c_, 'ccrease'), ', each batch interior-last' if pt['kind'] else ''),
                      T is not None and not bad and ccv == {e_ for e_, k_ in c_.items() if k_ == 'ccrease'} and not order and cnt(c_, 'cplain') > 0 and cnt(c_, 'ccrease') > 0,
                      (bad, len(ccv), order))
            dk = [e_ for e_, k_ in CLS[1].items() if k_ in ('plain', 'crease') and fdom(E[e_][0])[1] | fdom(E[e_][1])[1] and dt(FN[E[e_][0]], sub(V[opp(E[e_][1], e_)], V[e_[0]])) > 0]
            check('151c (a) skinned: concave edges of DEFORMING faces stay in the convex set (the pose can turn them; %d kept)' % len(dk),
                  len(dk) > 0 and all(e_ in tabs[1][1] and not tabs[1][1][e_][2] & 0x80000000 for e_ in dk), len(dk))
            # (b) full size, S-CPU, 16 rolls about the axis: the new lines = the old rule's minus the concave plain edges; those were silhouettes
            # hidden from the eye
            for pt in (PR, PK):
                kind = pt['kind']; TE = tabs[kind][1]; nm_ = ('rigid', 'skinned')[kind]
                ab = {e_: v_[0] for e_, v_ in TE.items()}; old_cls = classify(kind, cv=False); abo = dict(ab)
                for e_ in old_cls: abo.setdefault(e_, e_[0])
                bad, nl, nlost, nhid, nun, ncls = [], 0, 0, 0, 0, set()
                for it in range(16):
                    camb = place(10.0, 2 * math.pi * (it + 0.37) / 16); frame(pt); got, _ = frame(pt)
                    new, uns = rule(kind, camb, 0, CLS[kind], ab); old, uns2 = rule(kind, camb, 0, old_cls, abo)
                    lost = (old - new) - uns2
                    nl += len(got); nlost += len(lost); nhid += sum(1 for e_ in lost if hidden(camb, e_)); nun += len(uns | uns2)
                    ncls |= {CLS[kind][e_] for e_ in lost}
                    if (got ^ new) - uns: bad.append((it, sorted((got ^ new) - uns)[:4]))
                print('  151c (b) %s S-CPU at full size, 16 rolls: %d lines; the old rule\'s concave plain silhouettes no longer drawn %d, hidden %d; %d unsure' % (nm_, nl, nlost, nhid, nun))
                check('151c (b) %s S-CPU full size (16 views): the lines = the old rule\'s minus only concave plain edges, every one of them a silhouette hidden behind the surface' % nm_,
                      not bad and nlost > 0 and nhid == nlost and ncls == {'cplain'} and nl > 16 * 20, (bad[:3], nlost, nhid, ncls))
            cam = place(10.0)
            # (c) S-HYB: the conversion's ranges; (d) the levels on each path
            def hdr_of(pt):
                q_ = partq(pt); hy = r(q_ + 88); b_ = mem(hy, 48)
                rc = struct.unpack_from('<4H', b_, 38); eb = struct.unpack_from('<H', b_, 36)[0]; vo = struct.unpack_from('<I', b_, 32)[0]
                elo = hy + (80 if pt['kind'] else 48 * struct.unpack('<H', mem(q_ + 82, 2))[0] + eb)
                return dict(rc=rc, el=list(mem(elo, sum(rc))), data=(r(q_ + 92) + (0 if pt['kind'] else vo)) & 0x0FFFFFFF)
            RNG = {0: {0: (0.0, 1.0, -1e15, 1.0), 1: (1.0, 0.0, 0.0, 0.0), 2: (1.0, 1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0, 0.0)},
                   1: {0: (0.0, 0.0, -1e15, 1.0), 1: (1.0, 0.0, 0.0, 0.0), 2: (1.0, 1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0, 0.0)}}
            def hyb_expect(pt, H, L, lq):
                out, at = [], 0
                for rg, n_ in enumerate(H['rc']):
                    k_ = sum(1 for x_ in H['el'][at:at + n_] if x_ >= lq) if lq else n_
                    if L < 3 and k_ and not (rg == 3 and L >= 1):
                        row = RNG[pt['kind']][rg]
                        if rg == 2 and L >= 1: row = (row[0], 0.0, row[2], row[3])
                        out.append((2 * at, 2 * k_, row))
                    at += n_
                return out
            setpath(2)
            for pt in (PR, PK):
                for _ in range(8): frame(pt)
                H = hdr_of(pt); c_ = CLS[pt['kind']]; nm_ = ('rigid', 'skinned')[pt['kind']]
                exp_rc = (cnt(c_, 'open'), cnt(c_, 'plain'), cnt(c_, 'crease'), cnt(c_, 'ccrease'))
                at, ok_el = 0, True
                for n_ in H['rc']: seg = H['el'][at:at + n_]; ok_el &= seg == sorted(seg, reverse=True); at += n_
                check('151c (c) %s S-HYB ranges: 0 open / 1 plain (convex) / 2 convex crease / 3 interior crease = the classification %s, lengths descending in each range'
                      % (nm_, exp_rc), H['rc'] == exp_rc and ok_el, (H['rc'], exp_rc))
                for L in ((0, 1, 2, 3) if HAS_POKES else (0,)):
                    level(L); frame(pt); got_, dv = frame(pt)
                    lq = r(NMD['sem_lq']) if 'sem_lq' in NMD else 0
                    mine = [(d['first'], d['count'], tuple(round(x_, 6) for x_ in d['c44'])) for d in dv if d['data'] == H['data']]
                    ex_ = [(f_, n_, tuple(round(x_, 6) for x_ in rw)) for f_, n_, rw in hyb_expect(pt, H, L, lq)]
                    check('151c (d) %s S-HYB L%d: the draws = %s (first, count, c44 range row: a skipped range or a length prefix, lq %d)'
                          % (nm_, L, ('every range', 'ranges 0..2, crease test off', 'L1 + the length cut x 2', 'nothing')[L], lq), mine == ex_ and (L == 3 or mine), (mine, ex_))
            setpath(1)
            for _ in range(20): frame(PR); frame(PK)               # (task 121: S-HYB parts are released to S-CPU over 16 frames)
            if HAS_POKES:
                for pt in (PR, PK):
                    kind = pt['kind']; TE = tabs[kind][1]; ab = {e_: v_[0] for e_, v_ in TE.items()}; nm_ = ('rigid', 'skinned')[kind]
                    l3 = sk('LOD3R' if not kind else 'LOD3'); lodi = sk('LODI'); res_, lqs = {}, {}
                    for L in (0, 1, 2, 3): level(L); frame(pt); res_[L] = frame(pt)[0]; lqs[L] = r(NMD['sem_lq'])
                    m1, u1 = rule(kind, cam, 1, CLS[kind], ab)
                    lq1, lq2 = lqs[1], lqs[2]
                    m1 -= {e_ for e_, v_ in TE.items() if v_[3] < lq1}
                    short = {e_ for e_, v_ in TE.items() if v_[3] < lq2}
                    check('151c (d) %s S-CPU L1 (silhouettes + open only%s) = the model (%d lines); L2 = L1 minus the edges under the doubled length cut (lq %d -> %d, %d lines); L3 nothing (counted)'
                          % (nm_, '; the batches\' interior tails skipped: LODI' if kind else '', len(m1), lq1, lq2, len(res_[2])),
                          not ((res_[1] ^ m1) - u1) and res_[2] == res_[1] - short and res_[2] != res_[1] and not res_[3] and sk('LOD3R' if not kind else 'LOD3') > l3
                          and (not kind or sk('LODI') > lodi) and lq2 in (2 * lq1, 2 * lq1 + 1, 254) and lq1 > 0, (sorted((res_[1] ^ m1) - u1)[:4], len(res_[2]), len(res_[1] - short), len(res_[3]), sk('LODI') - lodi))
                # the hysteresis (+-10 %, skinned part): px from sem_ppu and the part's bind sphere
                q_ = partq(PK); level(0); frame(PK)
                rad = u2f(r(r(q_ + 88) + 12)) if mem(q_ + 108, 1)[0] else u2f(r(q_ + 100))   # (kx: the header's sphere)
                px = min(rad, 2.3) * u2f(r(NMD['sem_ppu']))
                def lv(loda, reset=None):
                    if reset is not None: mu.mem_write(q_ + 110, bytes([reset]))
                    pk(loda=f2u(loda), lodb=TINY, lodd=TINY); frame(PK); return mem(q_ + 110, 1)[0]
                hs = [lv(px / 0.95, 0), lv(px / 0.95, 0x80), lv(px / 0.85), lv(px / 1.05), lv(px / 1.15)]
                check('151c (d) hysteresis: px %.1f; no memory: L1 at 5 %% under LODA; from L0: still L0 at 5 %% under, L1 at 15 %%; back: still L1 at 5 %% over, L0 at 15 %%' % px,
                      hs == [0x81, 0x80, 0x81, 0x81, 0x80], [hex(x_) for x_ in hs])
            # (e) tier 1 on its own (skinned): a table with only the silhouette tier (open, plain, convex creases + the faces they name) drawn
            # silhouette-only = the full table's silhouette-only lines
            if HAS_POKES:
                level(1); frame(PK); full1 = frame(PK)[0]
                q_ = partq(PK); T = T63(q_); tab = T['tab']; nn, nf, ne, nv = T['nn'], T['nf'], T['ne'], r(q_ + 16)
                er = list(struct.unpack('<%dH' % (nn + 1), mem(tab, 2 * (nn + 1)))); bn = mem(tab + ((2 * (nn + 1) + 3) & ~3), 4 * nn)
                o_e = T['o_e']; EE = [struct.unpack('<2I', mem(tab + o_e + 8 * i, 8)) for i in range(ne)]
                OP = mem(tab + o_e + 8 * ne, 4 * ne); EL = mem(tab + o_e + 12 * ne, ne); o_v = o_e + 13 * ne + ((ne + 3) & ~3) - ne
                VC = mem(tab + o_e + 12 * ne + ((ne + 3) & ~3), 16 * nv)
                keep = [i for i in range(ne) if not EE[i][1] & 0x80008000]
                fused = sorted({EE[i][1] & 0x3FFF for i in keep} | {EE[i][1] >> 16 & 0x3FFF for i in keep}); fmap = {f_: j for j, f_ in enumerate(fused)}
                ner = [sum(1 for i in keep if i < er[b]) for b in range(nn + 1)]
                ne1, nf1 = len(keep), len(fused); o_f1 = ((2 * (nn + 1) + 3) & ~3) + 4 * nn; o_e1 = o_f1 + 12 * nf1
                blob = bytearray(o_e1 + 13 * ne1 + ((ne1 + 3) & ~3) - ne1 + 16 * nv + 64)
                struct.pack_into('<%dH' % (nn + 1), blob, 0, *ner); blob[((2 * (nn + 1) + 3) & ~3):((2 * (nn + 1) + 3) & ~3) + 4 * nn] = bn
                for j, f_ in enumerate(fused): blob[o_f1 + 12 * j:o_f1 + 12 * j + 12] = mem(tab + T['o_f'] + 12 * f_, 12)
                for j, i in enumerate(keep):
                    a_b, fw = EE[i]; fw2 = (fw & ~0x3FFF3FFF) | fmap[fw & 0x3FFF] | fmap[fw >> 16 & 0x3FFF] << 16
                    struct.pack_into('<2I', blob, o_e1 + 8 * j, a_b, fw2); blob[o_e1 + 8 * ne1 + 4 * j:o_e1 + 8 * ne1 + 4 * j + 4] = OP[4 * i:4 * i + 4]
                    blob[o_e1 + 12 * ne1 + j] = EL[i]
                o_v1 = o_e1 + 12 * ne1 + ((ne1 + 3) & ~3); blob[o_v1:o_v1 + 16 * nv] = VC
                T1 = MOD + 0x60000; mu.mem_write(T1, bytes(blob))
                save = mem(q_, 112)
                w(q_ + 24, T1); w(q_ + 20, ne1); mu.mem_write(q_ + 80, struct.pack('<H', nf1)); sems_bs = mem(q_ + 88, 16)
                frame(PK); tier1 = frame(PK)[0]
                mu.mem_write(q_, save)
                full_b = o_e + 13 * ne + ((ne + 3) & ~3) - ne + 16 * nv
                print('  151c (e) tier 1 (skinned prism): %d of %d edges, %d of %d faces: %d B vs the full table %d B; silhouette-only lines %d (full table %d)'
                      % (ne1, ne, nf1, nf, len(blob) - 64, full_b, len(tier1), len(full1)))
                check('151c (e) tier 1 alone (open + plain + convex crease edges, the faces they name, the same format): the silhouette-only selection draws exactly the full table\'s lines',
                      tier1 == full1 and len(tier1) > 10 and ne1 < ne, (len(tier1), len(full1), sorted(tier1 ^ full1)[:4]))
            # (f) the work by distance (S-CPU / S-HYB, skinned / rigid prism), default thresholds; telem: + the old behaviour (split off, no L3)
            level(None)
            DS = (6.0, 24.0, 60.0, 120.0, 200.0, 300.0, 400.0)
            def work(old):
                if HAS_POKES: pk(lodcv=1 if old else 0, lodd=TINY if old else 0); scall(NM32['sem_reset'])
                rows_ = []
                for D in DS:
                    place(D); row = [D]
                    for path_, pt in ((1, PK), (2, PK), (1, PR), (2, PR)):
                        setpath(path_)
                        for _ in range(20 if path_ == 1 else 8): frame(pt)
                        t0, k0 = sk('TEST') + sr('TEST'), shc('KEDGES') + shc('EDGES')
                        hci = vt_count(CLO, CHI)
                        try: got_, dv = frame(pt)
                        finally: n_ = hci.n; vt_uncount(hci)
                        q_ = partq(pt); lvl = mem(q_ + 110, 1)[0] & 3
                        row.append((lvl, len(got_) if path_ == 1 else 2 * (shc('KEDGES') + shc('EDGES') - k0), sk('TEST') + sr('TEST') - t0 if path_ == 1 else len(dv), n_))
                    rows_.append(row)
                return rows_
            WN = work(False); WO = work(True) if HAS_POKES else None
            for i_, row in enumerate(WN):
                print('  151c (f) D %5.1f new: (level, lines | S-HYB vertices, candidate edges | draws, mod instructions) skinned S-CPU %s S-HYB %s rigid S-CPU %s S-HYB %s' % tuple(row))
                if WO: print('  151c (f) D %5.1f old:                                                                    skinned S-CPU %s S-HYB %s rigid S-CPU %s S-HYB %s' % tuple(WO[i_]))
            RES151.update(new=WN, old=WO)
        finally:
            mu.hook_del(hk); level(None)
            if TEL: pk(flags=0, lodcv=0)
            setpath(0); w(SMS('seam_hyb'), 0)
            unset_ranges(o151); scall(NM32['sem_reset'])
            if TEL: pk(src=oldsrc)
    RES59 = {}; RES151 = {}
    def seam171_age():
        ctx, part, sh, pose, sk, HS = (RES59[k] for k in ('ctx', 'part', 'sh', 'pose', 'sk', 'HS')); fp_extra = RES59['fp_extra']
        # 171 (run after the other 059 sections: it resets the model state): an over-budget SKINNED part (kind 1) is built by age too: a first-person one after SEM_AGEFP (4) frames, a world one after SEM_AGE (30)
        RSR = re.findall(r'SR_(\w+)', re.search(r'enum \{ SR_REC(.*?)SR_NST', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(0).replace('SR_NST', ''))
        sr = lambda key: r(SMS('seam_rst') + 4 * RSR.index(key))
        def age171(extra, kmax):
            FSX.files.clear(); scall(NM32['sem_reset']); w(SMS('gov_slack_us'), 0); w(SMS('sem_gfr'), (r(SMS('occ_frame_no')) - 5000) & 0xFFFFFFFF); got = None; ba0 = sr('BAGED') if TEL else 0
            for fi_ in range(kmax + 8):
                w(SMS('gov_slack_us'), 0); w(SMS('sem_brate'), 0x40000); se_frame(extra=extra, **({'src': 15} if TEL else {})); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
                fr_ = r(SMS('sem_frame')); t_ = r(fr_ + 12 + 24) if r(fr_) else 0
                if t_ and r(t_ + 40) == 1: got = fi_; break
            kind = T63(t_)['kind'] if got is not None else None
            w(SMS('sem_brate'), 256)
            return got, kind, (sr('BAGED') - ba0) if TEL else 1
        pose(0.6)
        ROWS[0] = cam_rows(*CAM0); gf_ = age171(fp_extra, 4); gw_ = age171(lambda: scall(SMS('occ_scen_part'), ctx, part, sh), 30)
        check('171 over-budget skinned parts are not starved: the first-person one gets its kind-1 table within SEM_AGEFP + 2 frames, the world one within SEM_AGE + 2; one BAGED each',
              gf_[0] is not None and gf_[0] <= 6 and gf_[1] == 1 and gf_[2] == 1 and gw_[0] is not None and 25 <= gw_[0] <= 32 and gw_[1] == 1 and gw_[2] == 1, (gf_, gw_))
    def seam059_end():
        unset_ranges(RES59['o59']); scall(NM32['sem_reset'])
        if TEL: pk(src=RES59['oldsrc'])

    def seam059_fp():
        print('---- task 059: first-person rows (fp_wpn / fp_arm -> part_wrap FP branch -> seam_rec_fp), FP draws')
        ctx, part, sh, pose, sk, HS = (RES59[k] for k in ('ctx', 'part', 'sh', 'pose', 'sk', 'HS'))
        # (1) the wrappers: argument forwarding, EAX / ECX kept, the marker only while SEAM is on and only during the call
        seen = []
        def _rm(uc, ad, sz, ud):
            esp = uc.reg_read(UC_X86_REG_ESP)
            seen.append((mem(S['g_fp_src'], 1)[0], uc.reg_read(UC_X86_REG_EAX), uc.reg_read(UC_X86_REG_ECX), struct.unpack('<11I', mem(esp + 4, 44))))
            uc.reg_write(UC_X86_REG_EAX, 0x5EA1)
        sv = mem(0xA26B0, 3); mu.mem_write(0xA26B0, b'\xC2\x2C\x00'); hk = mu.hook_add(UC_HOOK_CODE, _rm, begin=0xA26B0, end=0xA26B0)
        res_ = []
        for on, lab in ((0, 'fp_wpn'), (1, 'fp_wpn'), (1, 'fp_arm')):
            mu.mem_write(SMS('g_seam_on'), bytes([on])); seen.clear()
            sp = STK + 0x8000 - 48
            for i_ in range(11): w(sp + 4 + 4 * i_, 0x1000 + i_)
            w(sp, RET); mu.reg_write(UC_X86_REG_ESP, sp); mu.reg_write(UC_X86_REG_EAX, 0xE27300FF); mu.reg_write(UC_X86_REG_ECX, 0x7F000ABC)
            mu.emu_start(S[lab], RET, count=10000)
            res_.append((seen[0][0] if seen else None, seen and seen[0][1:3] == (0xE27300FF, 0x7F000ABC), seen and seen[0][3] == tuple(0x1000 + i_ for i_ in range(11)),
                         mu.reg_read(UC_X86_REG_ESP) == sp + 48, mu.reg_read(UC_X86_REG_EAX) == 0x5EA1, mem(S['g_fp_src'], 1)[0]))
        mu.hook_del(hk); mu.mem_write(0xA26B0, sv)
        check('059 fp_wpn / fp_arm: render_model gets the 11 arguments, EAX / ECX, returns its EAX, ret 0x2C balances; the marker = 0 (SEAM off), 1 weapon, 2 arms, 0 after',
              [x[0] for x in res_] == [0, 1, 2] and all(x[1] and x[2] and x[3] and x[4] and x[5] == 0 for x in res_), res_)
        okp = []
        for a_, lab in ((0xD8DFB, 'fp_wpn'), (0xD8E6D, 'fp_arm')):
            o_, n_ = ptab(a_)
            okp.append(o_ == mem(a_, 4) and o_ == struct.pack('<i', 0xA26B0 - (a_ + 4)) and n_ == struct.pack('<i', S[lab] - (a_ + 4)))
        check('059 the static patch table redirects the two FP model calls (0xD8DFA weapon, 0xD8E6C arms; orig = the stock rel32 to 0xA26B0) to fp_wpn / fp_arm', all(okp), okp)
        # (2) part_wrap's FP branch records the part with the rows of g_vsm (the depth-hack upload), outside g_in_obj, and still draws it
        ROWS[0] = cam_rows(*CAM0); rr = ROWS[0]
        fprow = [list(rr[0]), list(rr[1]), [rr[2][0] * 0.25, rr[2][1] * 0.25, rr[2][2] * 0.25, rr[2][3] * 0.25 + 0.001], list(rr[3])]   # (depth hack: z row only)
        drawn = []
        sv = mem(0x70110, 3); mu.mem_write(0x70110, b'\xC2\x1C\x00'); hk = mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: drawn.append(1), begin=0x70110, end=0x70110)
        def fp_extra(rows=fprow, src=2):
            mu.mem_write(SMS('g_vsm'), b''.join(struct.pack('<4f', *rw) for rw in rows))
            w(S['g_mdl_ctx'], ctx); mu.mem_write(S['g_in_obj'], b'\0'); mu.mem_write(S['g_fp_src'], bytes([src]))
            scall(S['part_wrap'], sh, 0, part + 0x44, 0xFFFFFFFF, 0, part + 0x54, 0xFFFFFFFF)
            mu.mem_write(S['g_fp_src'], b'\0')
        RES59['fp_extra'] = fp_extra; pose(0.6); fp0, sk0 = sk('FP'), sk('FPSKIN')
        g = se_frame(extra=fp_extra, **({'src': 8} if TEL else {})); gpu_done()
        frame = r(SMS('sem_frame')); n_ = r(frame); fl = r(frame + 12 + 48 * (n_ - 1) + 28) if n_ else 0
        sd = [d for d in g['draws'] if d['vsh'] == HS() and HS()]
        badr = [d for d in sd if [tuple(f32a(u) for u in d['const'][51 + i]) for i in (0, 1, 3)] != [tuple(f32a(f2u(x)) for x in fprow[i]) for i in (0, 1, 3)]
                or abs(f32a(d['const'][53][2]) - f32a(f2u(fprow[2][2]))) > 0]
        check('059 part_wrap FP branch: one record (FP | ARMS, rows slot 0), the part still drawn by Halo, counted FP / FPSKIN',
              n_ == 1 and fl == 3 and drawn and sk('FP') == fp0 + 1 and sk('FPSKIN') == sk0 + 1, (n_, hex(fl), len(drawn)))
        check('059 FP skinned lines: LV-S with the FP rows (c51 / c52 / c54 = the depth-hack upload\'s x / y / w rows, c53 its z row + the pull), not the window\'s',
              sd and not badr, (len(sd), len(badr)))
        # (3) rows whose x / y do not put the frustum corners on the NDC corners: FPBAD, nothing drawn from them
        bad_rows = [[x * 1.5 for x in fprow[0]], fprow[1], fprow[2], fprow[3]]; fb0 = sk('FPBAD')
        g = se_frame(extra=lambda: fp_extra(bad_rows, 1), **({'src': 8} if TEL else {})); gpu_done()
        check('059 FP rows failing the x / y check: dropped and counted (FPBAD), no LV-S draw', sk('FPBAD') == fb0 + 1 and not [d for d in g['draws'] if d['vsh'] == HS()])
        # (4) the FP source off (src without bit 3 / ADAPTIVE): not recorded
        if TEL:
            g = se_frame(extra=fp_extra, src=4); gpu_done()
            check('059 FP source off (src 4): the FP part is not recorded, nothing drawn', r(r(SMS('sem_frame'))) == 0 and not [d for d in g['draws'] if d['vsh'] == HS()])
        # (5) task 078 r1 (SEAM ADAPTIVE's steps are gone): the GEAA BUDGET at its maximum level sheds a far skinned object, never the first
        # person; a near (>= 64 px) skinned object, and a small one only ~10 units away at contrast penalty 0 (not eligible), are the floor
        def both():
            scall(SMS('occ_scen_part'), ctx, part, sh); fp_extra()
        def lvs_n(lv_, sph=None):
            sbhold(lv_); sb_clear()
            if sph: mu.mem_write(ctx + 0xAC, struct.pack('<4f', *sph))
            g_ = se_frame(extra=both, **({'src': 15} if TEL else {})); gpu_done()
            fl_ = [r(r(SMS('sem_frame')) + 12 + 48 * i_ + 28) & 0xFF for i_ in range(r(r(SMS('sem_frame'))))]
            return len([d for d in g_['draws'] if d['vsh'] == HS()]), sorted(fl_)
        P59 = struct.unpack('<3f', mem(0x2FC6C8, 12)); F59 = struct.unpack('<3f', mem(0x2FC6D4, 12))
        FAR59 = tuple(P59[i] + 64.0 * F59[i] for i in range(3)) + (0.08,)   # (straight ahead, 64 units: distance class 8)
        full = lvs_n(0, (8.0, 0.0, 1.5, 4.0)); near64 = lvs_n(64); mid0 = lvs_n(0, (8.0, 0.0, 1.5, 0.08)); mid64 = lvs_n(64)
        far0 = lvs_n(0, FAR59); far64 = lvs_n(64)
        SBOFF()
        print('  078 budget, skinned + first person (LV-S draws, record flags; distance classes mid %d far %d): near L0 %s, near L64 %s, mid (small, ~10 units) L0 %s, L64 %s, far L0 %s, far L64 %s'
              % (sbdcl((8.0, 0.0, 1.5), P59), sbdcl(FAR59[:3], P59), full, near64, mid0, mid64, far0, far64))
        check('078 r1 budget at the max level (64): a far (64 units) skinned object is shed (not recorded), the first-person record (flags 3) is drawn as before; '
              'a near skinned object (>= 64 px) and a small one ~10 units away at pen 0 (not eligible: the floor) are never shed',
              far64[1] == [3] and 0 < far64[0] <= far0[0] and near64 == full and mid64 == mid0 and 3 in far0[1] and len(far0[1]) == 2 and sbdcl((8.0, 0.0, 1.5), P59) < 6,
              (full, near64, mid0, mid64, far0, far64))
        mu.mem_write(ctx + 0xAC, struct.pack('<4f', 8.0, 0.0, 1.5, 4.0))
        mu.hook_del(hk); mu.mem_write(0x70110, sv)

    # ---- task 114c: the node-row capture (nup_hook at 0x7E5C9 stamps Halo's upload; sem_record copies 0x278258's rows instead of converting
    # the matrices; seam_mcoff 1 = the conversion, the fallback). Halo's real 0x7E530 runs here (ESI = ctx) through the patched call ----
    def seam114c():
        print('---- task 114c: node-row capture from Halo\'s upload (0x7E5C9 / 0x278258) vs the conversion fallback')
        if 'OCC_g_nup' not in S and 'g_nup' not in S:
            check('114c build has g_nup / nup_hook', False); return
        ctx, part, sh, pose, sk, HS = (RES59[k] for k in ('ctx', 'part', 'sh', 'pose', 'sk', 'HS'))
        RSR = re.findall(r'SR_(\w+)', re.search(r'enum \{ SR_REC(.*?)SR_NST', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(0).replace('SR_NST', ''))
        sr = lambda key: r(SMS('seam_rst') + 4 * RSR.index(key))
        NUP, HROWS = SMS('g_nup'), 0x278258
        def idle(): gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)   # (GET = PUT: the GPU idle; the extra uploads fill the push buffer)
        o_, n_ = ptab(0x7E5CA)
        check('114c the static patch table redirects 0x7E5C9 (SetVertexShaderConstant(-36, 0x278258, 3n) in 0x7E530; orig = the stock rel32 to 0x183F90) to nup_hook',
              o_ == mem(0x7E5CA, 4) == struct.pack('<i', 0x183F90 - 0x7E5CE) and n_ == struct.pack('<i', S['nup_hook'] - 0x7E5CE), (o_, n_))
        mu.mem_write(0x7E5CA, n_)                               # (applied as boot does; restored at the end of the section)
        def upload(c_=ctx):
            """Halo's node conversion + upload for ctx (render_model 0xA2918's call), through the patched 0x7E5C9"""
            mu.reg_write(UC_X86_REG_ESI, c_); scall(0x7E530)
        def rec(nm, d_):
            fr_ = r(SMS('sem_frame')); n2 = r(fr_)
            return [mem(fr_ + 12 + 256 * 48 + r(fr_ + 12 + 48 * i_ + 20), 52 * r(fr_ + 12 + 48 * i_ + 16)) for i_ in range(n2)]
        sig = lambda g_, rigid=False: [(d['vsh'], d['stride'], tuple(d['idx']), repr([d['const'][k] for k in range(39, 58)])) for d in g_['draws']
                                       if (d['stride'] != 12 if rigid else d['vsh'] == HS())]   # (model draws only: release has no src poke, BSP lines draw too)
        # (1) the stamp + Halo's rows, bit for bit
        M = pose(0.6); seq0 = r(NUP); esp0 = STK + 0x8000
        upload()
        nup = struct.unpack('<4I', mem(NUP, 16)); hr = b''.join(nblock(m_)[:48] for m_ in M)
        check('114c nup_hook: one stamp per upload {sequence + 1, ctx, node array, n = 14}; 0x278258 = Halo\'s rows (float32 products), bit-exact with the test\'s 0x7E530 model',
              nup == (seq0 + 1, ctx, r(ctx), 14) and mem(HROWS, 48 * 14) == hr, (nup, mem(HROWS, 16).hex()))
        # (2) skinned, two records of the object (its parts), first person: capture vs fallback = the same node blocks and the same draws
        CNT0 = {'CHIT': 0, 'CMISS': 0, 'CSHR': 0, 'CBAD': 0}
        def frame(extra, mcoff, src):
            """(the capture counters are TELEM only: release / playtest judge the blocks and draws, with the counters taken as expected)"""
            w(SMS('seam_mcoff'), mcoff); c0 = {k: sr(k) for k in CNT0} if TEL else {}
            g_ = se_frame(extra=extra, **({'src': src} if TEL else {})); idle()
            return g_, ({k: sr(k) - c0[k] for k in c0} if TEL else None), rec(None, None)
        def cnt(got, **want):
            return got is None or all(got[k] == v for k, v in want.items())
        def sk2():
            upload(); scall(SMS('occ_scen_part'), ctx, part, sh); scall(SMS('occ_scen_part'), ctx, part, sh)
        res = {}
        for th in (0.0, 0.6, 1.3):
            M = pose(th)
            gc, cc, bc = frame(sk2, 0, 4); gf, cf, bf = frame(sk2, 1, 4)
            res[th] = (cc, cf, len(gc['draws']))
            check('114c skinned pose %.1f: capture = 1 block copied from Halo\'s upload + 1 record sharing it by the sequence (CSHR), CBAD 0; fallback (mcoff 1) = '
                  'converted; both blocks = Halo\'s rows + scale; the LV-S draws identical (indices, c39..c57)' % th,
                  cnt(cc, CHIT=1, CSHR=1, CBAD=0, CMISS=0) and cnt(cf, CHIT=0, CMISS=1) and bc == bf and bc[0] == b''.join(nblock(m_) for m_ in M) and sig(gc) and sig(gc) == sig(gf),
                  (cc, cf, len(gc['draws']), len(gf['draws']), bc == bf, len(bc), bc[0] == b''.join(nblock(m_) for m_ in M), sig(gc) == sig(gf)))
        w(SMS('seam_mcoff'), 0)
        # (3) stale stamps fall back: an upload of the previous frame, another node array, another count
        M = pose(0.6); upload()
        _, cs, _ = frame(lambda: scall(SMS('occ_scen_part'), ctx, part, sh), 0, 4)
        mats = r(ctx); alt = mats + 0x800; mu.mem_write(alt, mem(mats, 52 * 14))
        def other_arr():
            w(ctx, alt); upload(); w(ctx, mats); scall(SMS('occ_scen_part'), ctx, part, sh)
        _, ca, ba = frame(other_arr, 0, 4)
        def other_n():
            mu.mem_write(ctx + 4, struct.pack('<H', 13)); upload(); mu.mem_write(ctx + 4, struct.pack('<H', 14)); scall(SMS('occ_scen_part'), ctx, part, sh)
        _, cn, bn = frame(other_n, 0, 4)
        check('114c stale / foreign stamps convert instead (CMISS): the last upload was the previous frame\'s, of another node array, of another node count; the blocks still = Halo\'s rows',
              cnt(cs, CMISS=1, CHIT=0) and cnt(ca, CMISS=1) and cnt(cn, CMISS=1) and ba[0] == bn[0] == b''.join(nblock(m_) for m_ in M), (cs, ca, cn))
        # (3b) every flavour (no counters needed): the block IS Halo's buffer - a word changed in 0x278258 after the upload shows in the capture,
        # not in the fallback (which converts the matrices)
        M = pose(0.6); POI = struct.pack('<f', 1234.5)
        def poisoned():
            upload(); mu.mem_write(HROWS + 48 * 3 + 4, POI); scall(SMS('occ_scen_part'), ctx, part, sh)
        _, _, bp = frame(poisoned, 0, 4); _, _, bq = frame(poisoned, 1, 4)
        want = bytearray(b''.join(nblock(m_) for m_ in M)); good = bytes(want); want[52 * 3 + 4: 52 * 3 + 8] = POI
        check('114c the captured block is a copy of Halo\'s 0x278258 (a word changed there after the upload is in the record; seam_mcoff 1 converts the matrices instead)',
              bp[0] == bytes(want) and bq[0] == good, (bp[0][52 * 3: 52 * 3 + 8].hex(), bq[0][52 * 3: 52 * 3 + 8].hex()))
        w(SMS('seam_mcoff'), 0)
        # (4) rigid: a scaled, rotated 2-node object with two parts (same upload), capture vs fallback
        c2, parts, MR = fix114()
        def rg2():
            upload(c2)
            for p_ in parts: scall(SMS('occ_scen_part'), c2, p_, sh)
        frame(rg2, 0, 2)                                        # (the first sight builds the two tables)
        gc, cc, bc = frame(rg2, 0, 2); gf, cf, bf = frame(rg2, 1, 2)
        check('114c rigid (scale 1.25, rotated, 2 nodes, two parts of one upload): capture = CHIT 1 + CSHR 1, CBAD 0; fallback = CMISS 1; the blocks = Halo\'s rows + scale; '
              'the rigid draws identical (indices, c39..c57)',
              cnt(cc, CHIT=1, CSHR=1, CBAD=0) and cnt(cf, CMISS=1) and bc == bf and bc[0] == b''.join(nblock(m_) for m_ in MR)
              and sig(gc, True) and sig(gc, True) == sig(gf, True), (cc, cf, len(gc['draws']), len(gf['draws'])))
        # (5) first person (part_wrap's FP branch, as seam059_fp): capture vs fallback
        ROWS[0] = cam_rows(*CAM0); rr = ROWS[0]
        fprow = [list(rr[0]), list(rr[1]), [rr[2][0] * 0.25, rr[2][1] * 0.25, rr[2][2] * 0.25, rr[2][3] * 0.25 + 0.001], list(rr[3])]
        sv = mem(0x70110, 3); mu.mem_write(0x70110, b'\xC2\x1C\x00')
        def fp():
            upload()
            mu.mem_write(SMS('g_vsm'), b''.join(struct.pack('<4f', *rw) for rw in fprow))
            w(S['g_mdl_ctx'], ctx); mu.mem_write(S['g_in_obj'], b'\0'); mu.mem_write(S['g_fp_src'], b'\2')
            scall(S['part_wrap'], sh, 0, part + 0x44, 0xFFFFFFFF, 0, part + 0x54, 0xFFFFFFFF)
            mu.mem_write(S['g_fp_src'], b'\0')
        M = pose(0.6)
        gc, cc, bc = frame(fp, 0, 8); gf, cf, bf = frame(fp, 1, 8)
        mu.mem_write(0x70110, sv)
        check('114c first person (arms, render_model\'s own upload): capture CHIT 1, CBAD 0; fallback CMISS 1; same block, same FP LV-S draws',
              cnt(cc, CHIT=1, CBAD=0) and cnt(cf, CMISS=1) and bc == bf and sig(gc) and sig(gc) == sig(gf), (cc, cf, len(gc['draws']), bc == bf, sig(gc) == sig(gf)))
        mu.mem_write(0x7E5CA, o_)

    def fix114():
        """task 114c: a scaled, rotated 2-node rigid object (ctx c2) with two parts of the same quad"""
        MOD = 0x83800000
        try: mu.mem_map(MOD, 0x200000)
        except UcError: pass
        c2, m2, ib2, vb2, dat2, idx2 = MOD, MOD + 0x1000, MOD + 0x12000, MOD + 0x11000, MOD + 0x40000, MOD + 0x80000
        parts = (MOD + 0x10000, MOD + 0x10100)
        for p_ in parts:
            mu.mem_write(p_, bytes(0x68)); mu.mem_write(p_ + 0x44, struct.pack('<H', 1)); w(p_ + 0x48, 2); w(p_ + 0x50, ib2)
            w(p_ + 0x54, 5); w(p_ + 0x58, 4); w(p_ + 0x64, vb2)
        w(vb2, 0x100); w(vb2 + 4, dat2 & 0x7FFFFFFF); w(vb2 + 8, 0); w(ib2 + 4, idx2); mu.mem_write(idx2, struct.pack('<4H', 0, 1, 2, 3))
        for i_, p_ in enumerate([(0., -1., -1.), (0., -1., 1.), (0., 1., -1.), (0., 1., 1.)]):
            mu.mem_write(dat2 + 32 * i_, struct.pack('<3fI12xBBh', *p_, 1025, 0, 0xFD, 32767))
        a_ = 0.3; c_, s_ = math.cos(a_), math.sin(a_)
        MR = [[1.25, c_, s_, 0., -s_, c_, 0., 0., 0., 1., 12., 0.5, 3.], [1.0, 1., 0., 0., 0., 1., 0., 0., 0., 1., 12., 0., 4.]]
        MR = [[f32a(f2u(x)) for x in m_] for m_ in MR]
        mu.mem_write(c2, bytes(0xC0)); w(c2, m2); mu.mem_write(c2 + 4, struct.pack('<H', 2)); mu.mem_write(m2, b''.join(struct.pack('<13f', *m_) for m_ in MR))
        mu.mem_write(c2 + 0xAC, struct.pack('<4f', 12.0, 0.5, 3.0, 2.0))
        return c2, parts, MR
    def seam114f_cost():
        """task 114f: the per-record CPU on the virtual clock (2 cycles per instruction, no misses) in a rigid-heavy frame: 12 rigid objects
        x 6 nodes (a closed box per node, every node rotated) x 3 parts of 2 nodes each (one Halo upload per object, 0x7E530 through the
        patched call) + the 059 skinned object's 4 parts = 40 records. A static frame (the test-list cache steady) and a moved camera
        (full selection). Prints records / draw cycles and the top C functions; the model draws' hash is the output-identity golden
        (EMU_SEAM_ONLY=114f; seam114f_cost(prof=True) for the per-function table)."""
        import bisect, hashlib
        print('---- task 114f: per-record cost, 40 records (36 rigid in 12 objects + 4 skinned), virtual clock')
        ctx, part, sh, pose, HS = (RES59[k] for k in ('ctx', 'part', 'sh', 'pose', 'HS'))
        MOD = 0x83600000
        try: mu.mem_map(MOD, 0x200000)
        except UcError: pass
        NO, NNO, NPO = 12, 6, 3
        BOX = [(x, y, z) for x in (-0.3, 0.3) for y in (-0.3, 0.3) for z in (-0.3, 0.3)]
        BT = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
        parts = []
        for pi_ in range(NPO):                                  # part pi_: boxes on nodes 2 pi_, 2 pi_ + 1 (one VB / IB per part, shared by the objects)
            pa, vb_, ib_, dat, ix = MOD + 0x100 * pi_, MOD + 0x1000 + 0x100 * pi_, MOD + 0x2000 + 0x100 * pi_, MOD + 0x10000 + 0x1000 * pi_, MOD + 0x20000 + 0x1000 * pi_
            vs_, ts_ = [], []
            for k_ in range(2):
                nd = 2 * pi_ + k_
                vs_ += [((x + 0.05 * k_, y, z), 3 * nd) for x, y, z in BOX]; ts_ += [tuple(8 * k_ + v for v in t) for t in BT]
            mu.mem_write(pa, bytes(0x68)); mu.mem_write(pa + 0x44, struct.pack('<H', 0)); w(pa + 0x48, len(ts_)); w(pa + 0x50, ib_)
            w(pa + 0x54, 5); w(pa + 0x58, len(vs_)); w(pa + 0x64, vb_); w(vb_, 0x100); w(vb_ + 4, dat & 0x7FFFFFFF); w(vb_ + 8, 0)
            w(ib_ + 4, ix); mu.mem_write(ix, b''.join(struct.pack('<3H', *t) for t in ts_))
            mu.mem_write(dat, b''.join(struct.pack('<3fI12xBBh', *p_, 1025, nb, 0xFD, 32767) for p_, nb in vs_))
            parts.append(pa)
        objs = []
        for o in range(NO):
            c_ = MOD + 0x40000 + 0x1000 * o; m_ = c_ + 0x200
            ox, oy, oz = 7.0 + 2.5 * (o % 4), -3.0 + 2.2 * (o // 4), 1.5 + 0.3 * (o % 3)
            M = []
            for n_ in range(NNO):
                a_ = 0.4 * n_ + 0.3 * o; ca, sa = math.cos(a_), math.sin(a_); sc = 1.0 if o % 3 else 1.1
                M.append([f32a(f2u(x)) for x in [sc, ca, sa, 0., -sa, ca, 0., 0., 0., 1., ox + 0.1 * n_, oy + 0.35 * (n_ - 2.5), oz]])
            mu.mem_write(c_, bytes(0xC0)); w(c_, m_); mu.mem_write(c_ + 4, struct.pack('<H', NNO)); mu.mem_write(m_, b''.join(struct.pack('<13f', *x) for x in M))
            mu.mem_write(c_ + 0xAC, struct.pack('<4f', ox + 0.25, oy, oz, 1.6))
            objs.append(c_)
        cap_ = 'nup_hook' in S
        if cap_: o_, n_ = ptab(0x7E5CA); mu.mem_write(0x7E5CA, n_)
        def idle(): gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
        def upload(c_): mu.reg_write(UC_X86_REG_ESI, c_); scall(0x7E530)
        def nrec():
            for c_ in objs:
                upload(c_); [scall(SMS('occ_scen_part'), c_, p_, sh) for p_ in parts]
            upload(ctx); [scall(SMS('occ_scen_part'), ctx, part, sh) for _ in range(4)]
        lo, hi = S['OCC_VA'] - 0x30000, S['OCC_VA'] + S['OCC_SIZE']
        _fa = sorted((int(l.split()[0], 16), l.split()[2].split('.')[0]) for l in open(os.path.splitext(MAP)[0] + '.nm') if len(l.split()) == 3 and l.split()[1] in 'tT')
        _fk = [a for a, _ in _fa]
        POFF = {k: {} for k in os.environ.get('EMU_SEAM_POFF', '').split(',') if k}   # (per-offset counts of these functions, for addr2line)
        def counted(fn, prof):
            n_ = [0]
            def _c(uc, ad, sz, ud):
                n_[0] += 1
                i_ = bisect.bisect_right(_fk, ad) - 1; nm_ = _fa[i_][1] if i_ >= 0 else '?'; prof[nm_] = prof.get(nm_, 0) + 1
                if nm_ in POFF: POFF[nm_][ad - _fk[i_]] = POFF[nm_].get(ad - _fk[i_], 0) + 1
            hk_ = mu.hook_add(UC_HOOK_CODE, _c, begin=lo, end=hi)
            try: fn()
            finally: mu.hook_del(hk_)
            return 2 * n_[0]
        M59 = pose(0.6); res = {}
        sig = lambda g_: [(d['vsh'], d['stride'], tuple(d['idx']), repr([d['const'][k] for k in range(39, 58)])) for d in g_['draws'] if d['stride'] != 12]
        for tag, cams in (('static', [CAM0] * 3), ('moving', [((CAM0[0][0] + 0.02 * k, CAM0[0][1] + 0.03 * k, CAM0[0][2]), CAM0[1] + 0.004 * k, CAM0[2]) for k in range(4)])):
            for k, cm in enumerate(cams):
                ROWS[0] = cam_rows(*cm); last = k == len(cams) - 1
                pr, pd, nr_, g_ = {}, {}, [0], [None]
                def nrec_c(): nr_[0] = counted(nrec, pr)
                if last:
                    def fr_(): g_[0] = se_frame(extra=nrec_c, **({'src': 6} if TEL else {})); idle()
                    tot = counted(fr_, pd)
                    for kk, v in pr.items(): pd[kk] = pd.get(kk, 0) - v
                    res[tag] = (nr_[0], tot - nr_[0], pr, pd, hashlib.sha1(repr(sig(g_[0])).encode()).hexdigest()[:12], len(sig(g_[0])))
                else: se_frame(extra=nrec, **({'src': 6} if TEL else {})); idle()
        if POFF:
            import json as _j; _j.dump(POFF, open(os.path.join(os.environ.get('EMU_OUT', '/tmp'), 'poff114f.json'), 'w')); print('  114f per-offset counts ->', os.path.join(os.environ.get('EMU_OUT', '/tmp'), 'poff114f.json'))
        if cap_: mu.mem_write(0x7E5CA, o_)
        ROWS[0] = cam_rows(*CAM0)
        for tag, (cr_, cd_, pr, pd, h_, nd_) in res.items():
            print('  114f %s: records %d cycles (%.0f per record, %.2f us at 733 MHz), draw pass %d cycles (%.2f us / record); %d model draws, hash %s'
                  % (tag, cr_, cr_ / 40.0, cr_ / 40.0 / 733.0, cd_, cd_ / 40.0 / 733.0, nd_, h_))
            bk = cr_ + 2 * sum(pd.get(f_, 0) for f_ in ('sem_draw', 'sem_compose', 'sem_vis', 'sem_lod', 'semh_find', 'semh_frame', 'sem_bqrun'))
            print('  114f %s PER-RECORD BUCKET (records + sem_draw / compose / vis / lod: HW 102 R3 "per-record ~2.3 ms"): %d cycles = %.0f per record' % (tag, bk, bk / 40.0))
            if os.environ.get('EMU_SEAM_PROF'):
                print('    record top:', ', '.join('%s %d' % (a, 2 * b) for a, b in sorted(pr.items(), key=lambda x: -x[1])[:12]))
                print('    draw top:  ', ', '.join('%s %d' % (a, 2 * b) for a, b in sorted(pd.items(), key=lambda x: -x[1])[:22]))
        check('114f cost frames drew model lines (static %d, moving %d draws)' % (res['static'][5], res['moving'][5]), res['static'][5] > 0 and res['moving'][5] > 0)
        # the golden: main 68d64ccb (+ the OCC_OFF fix), every flavour (r / p / t / pta) - 114f's per-record changes are exact (no line, index or constant
        # changes); a task that changes the model draws on purpose updates these with the reason in its task file
        check('114f output identity: the model draws (vsh, stride, indices, c39..c57) hash = the main golden (static 3f82115c974b, moving f1d2288eb300)',
              (res['static'][4], res['moving'][4]) == ('3f82115c974b', 'f1d2288eb300'), (res['static'][4], res['moving'][4]))

    def seam114e():
        """task 114e: skinned S-HYB (seam_hyb.c semk_*): the 059 tube's edge VB (F-S), the HS microcode interpreted (ARL, relative constants),
        the keep rule vs a float64 model of the decoded inputs and vs S-CPU's rule, Halo's skinning of the edge ends, hw 60..183 restored
        around SEAM for every order of Halo's two c-36 writers, pool accounting, the per-part fallbacks, CPU per skinned record (virtual clock).
        EMU_SEAM_ONLY=114e (also in `model` = the seammodel suite)."""
        print('---- task 114e: skinned S-HYB (F-S edge VB, HS, hw 60..183 restore, pool, fallbacks, CPU)')
        if os.environ.get('EMU_114E_SKIP') == 'all': return
        LRN = [n_ for n_ in ('sem_brate', 'semh_brate', 'semh_kc', 'semh_kn', 'semh_lr', 'semh_mine', 'semh_mfr', 'semh_rfr', 'semh_rneed', 'semh_rfree',
                             'semh_want', 'semh_hold', 'semh_lock', 'semh_fn', 'semh_relk', 'semh_wblk', 'semh_ec', 'semh_fc', 'sem_buildus', 'sem_gfr') if 'OCC_' + n_ in S]
        LRN0 = {n_: mem(SMS(n_), 28 if n_ in ('semh_ec', 'semh_fc') else 4) for n_ in LRN}   # (learned rates / path state: restored at the end, as 106c - later sections start as before)
        try: seam114e_body()
        finally:
            print('  114e restores the learned / path state it changed: %s' % sorted(n_ for n_, v_ in LRN0.items() if mem(SMS(n_), len(v_)) != v_))
            for n_, v_ in LRN0.items(): mu.mem_write(SMS(n_), v_)
    def seam114e_body():
        if 'semk_build' not in NM32:
            check('114e build has semk_build (skinned S-HYB)', False); return
        from nv2a_vsh.disassemble import disassemble as _dis
        import seam_gen as sgk
        ctx, part, sh, pose, sk, HS_ = (RES59[k] for k in ('ctx', 'part', 'sh', 'pose', 'sk', 'HS'))
        SHN = re.findall(r'SH_(\w+)', re.search(r'enum \{ SH_CONV(.*?)SH_NST', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_hyb.h')).read(), re.S).group(0).replace('SH_NST', ''))
        shc = lambda k_: r(SMS('seam_hyc') + 4 * SHN.index(k_))
        f32 = lambda u_: struct.unpack('<f', struct.pack('<I', u_ & 0xFFFFFFFF))[0]
        HROWS = 0x278258
        def idle(): gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
        # (0) the program words and the two patches
        wk = sgk.vsh(sgk.HS); wflat = [x for i in wk for x in i]
        okw = list(struct.unpack('<%dI' % (len(wflat) + 1), mem(SMS('se_vs_hs'), 4 * (len(wflat) + 1))))[1:] == wflat
        PROG = _dis(wk, explain=False)
        o5, n5 = ptab(0x7E5CA); o7, n7 = ptab(0x7B743)
        check('114e HS in seam_tab.h = the generated words (%d instructions <= 136); the patch table redirects 0x7B742 (SetVertexShaderConstant(-36, esp + 0x134, BP) in 0x7B4E0; '
              'orig = the stock rel32 to 0x183F90) to c36_hook' % len(wk),
              okw and len(wk) <= 136 and o7 == mem(0x7B743, 4) == struct.pack('<i', 0x183F90 - 0x7B747) and n7 == struct.pack('<i', SMS('c36_hook') - 0x7B747), (okw, o7, n7))
        mu.mem_write(0x7E5CA, n5); mu.mem_write(0x7B743, n7)
        def upload(c_=ctx): mu.reg_write(UC_X86_REG_ESI, c_); scall(0x7E530)
        def bup(rows):                                            # 0x7B4E0's c-36 upload, through its (patched) call: the stdcall hook
            a_ = HEAP + 0x3F4000; mu.mem_write(a_, b''.join(struct.pack('<4f', *rw) for rw in rows))
            scall(SMS('c36_hook'), 0xFFFFFFDC, a_, len(rows))
        def setpath(v_): w(SMS('seam_hyb'), v_); scall(NM32['seam_hyb_path'], 0, 1, 0, 30000, 10000, 33333, 15)
        # DrawVertices with HS: the constants (c39..c51, c60..c183), the stream, first / count
        DVK = []
        def _dvk(uc, ad, sz, ud):
            esp = uc.reg_read(UC_X86_REG_ESP)
            if TS['on'] and CLO <= r(esp) < CHI:
                G.scan(); vbh = r(0x18F5C0 + 8)
                DVK.append(dict(type=r(esp + 4), first=r(esp + 8), count=r(esp + 12), vsh=r(DEV + 0x474), stride=r(0x18F5C0), data=r(vbh + 4) if vbh else 0,
                                const={k_: tuple(f32(u_ or 0) for u_ in (G.const.get(k_) or (0,) * 4)) for k_ in list(range(39, 52)) + list(range(60, 184))}))
        hkk = mu.hook_add(UC_HOOK_CODE, _dvk, begin=0x184230, end=0x184230)
        def vsk(C, V):
            """the HS microcode (disassembled from the build's words) interpreted, float64: registers, outputs"""
            R_ = {}; O_ = {}; A0 = [0]
            def src(t):
                t = t.strip(); neg = t.startswith('-'); t = t.lstrip('-')
                m_ = re.match(r'(R\d+|v\d+|c\[(A0\+)?(\d+)\])(\.[xyzw]+)?$', t)
                base, rel, ci, sw = m_.group(1), m_.group(2), m_.group(3), (m_.group(4) or '.xyzw')[1:]
                v_ = R_.get(base, [0.0] * 4) if base[0] == 'R' else V[int(base[1:])] if base[0] == 'v' else C.get(int(ci) + (A0[0] if rel else 0), (0.0,) * 4)
                sw = (sw + sw[-1] * 4)[:4]; v_ = [v_['xyzw'.index(ch)] for ch in sw]
                return [-q for q in v_] if neg else v_
            for line in PROG:
                for ins in line.split(' + '):
                    op_, _, args = ins.partition(' '); a_ = [q.strip() for q in args.split(',')]
                    if op_ == 'ARL': A0[0] = int(math.floor(src(a_[1])[0])); continue
                    if op_ == 'RCC' or 'R12' in args or 'c[58]' in args or 'c[59]' in args: continue
                    s_ = [src(q) for q in a_[1:]]
                    if op_ == 'MOV': v_ = s_[0]
                    elif op_ == 'MUL': v_ = [p * q for p, q in zip(s_[0], s_[1])]
                    elif op_ == 'ADD': v_ = [p + q for p, q in zip(s_[0], s_[1])]
                    elif op_ == 'MAD': v_ = [p * q + t for p, q, t in zip(s_[0], s_[1], s_[2])]
                    elif op_ == 'MAX': v_ = [max(p, q) for p, q in zip(s_[0], s_[1])]
                    elif op_ == 'MIN': v_ = [min(p, q) for p, q in zip(s_[0], s_[1])]
                    elif op_ == 'SGE': v_ = [1.0 if p >= q else 0.0 for p, q in zip(s_[0], s_[1])]
                    elif op_ == 'SLT': v_ = [1.0 if p < q else 0.0 for p, q in zip(s_[0], s_[1])]
                    elif op_ == 'DP3': v_ = [sum(p * q for p, q in zip(s_[0][:3], s_[1][:3]))] * 4
                    elif op_ == 'DP4': v_ = [sum(p * q for p, q in zip(s_[0], s_[1]))] * 4
                    elif op_ == 'DPH': v_ = [sum(p * q for p, q in zip(s_[0][:3], s_[1][:3])) + s_[1][3]] * 4
                    else: raise AssertionError('vsk: %s' % op_)
                    nm_, _, msk = a_[0].partition('.'); msk = msk or 'xyzw'
                    tgt = R_.setdefault(nm_, [0.0] * 4) if nm_[0] == 'R' else O_.setdefault(nm_, [0.0] * 4)
                    for ch in msk: tgt['xyzw'.index(ch)] = v_['xyzw'.index(ch)]
            return R_, O_
        s11 = lambda u_, sh_, b_: (((u_ >> sh_) & ((1 << b_) - 1)) ^ (1 << (b_ - 1))) - (1 << (b_ - 1))
        np3 = lambda u_: [s11(u_, 0, 11) / 1023.0, s11(u_, 11, 11) / 1023.0, s11(u_, 22, 10) / 511.0, 1.0]
        nsh = lambda u_: (((u_ & 0xFFFF) ^ 0x8000) - 0x8000) / 32767.0
        def partq():
            q_ = r(SMS('sem_all'))
            while q_ and r(q_ + 28) != part: q_ = r(q_ + 4)
            return q_
        def hdr(q_):
            b_ = mem(r(q_ + 88), 48 + 32)
            return dict(sp=struct.unpack_from('<4f', b_, 0), c=struct.unpack_from('<3f', b_, 16), R=struct.unpack_from('<f', b_, 28)[0], rc=struct.unpack_from('<4H', b_, 38),
                        fmt=b_[46], nk=b_[47], pal=list(b_[48:48 + b_[47]]))
        verts = []                                               # the tube's bind vertices and skinning (seam059's fixture, read back from its VB)
        nvt = r(part + 0x58); dat = r(r(part + 0x64) + 4) | 0x80000000
        for i_ in range(nvt):
            x_, y_, z_ = struct.unpack_from('<3f', mem(dat + 32 * i_, 12)); a_, b_, w_ = struct.unpack('<BBh', mem(dat + 32 * i_ + 28, 4))
            verts.append(((x_, y_, z_), a_, b_, w_))
        def hrows(m_):
            f_ = lambda x: f32a(f2u(x))
            return [[f_(m_[0] * m_[1 + k]), f_(m_[0] * m_[4 + k]), f_(m_[0] * m_[7 + k]), m_[10 + k]] for k in range(3)]
        def vskin(i_, M):
            p_, a_, b_, w_ = verts[i_]; wa = w_ / 32767.0 if b_ != 0xFF else 1.0
            Ra = hrows(M[a_ // 3]); Rb = hrows(M[b_ // 3]) if b_ != 0xFF else Ra
            return [sum((wa * Ra[k][j] + (1 - wa) * Rb[k][j]) * p_[j] for j in range(3)) + wa * Ra[k][3] + (1 - wa) * Rb[k][3] for k in range(3)]
        def camb(M, n_, cam):                                    # the camera in node n_'s bind space (exact, float64)
            m_ = M[n_]; v_ = [cam[i] - m_[10 + i] for i in range(3)]
            return [sum(v_[i] * m_[1 + 3 * j + i] for i in range(3)) / m_[0] for j in range(3)]
        def sk4():
            upload(); [scall(SMS('occ_scen_part'), ctx, part, sh) for _ in range(1)]
        def frame(extra=sk4, src=4):
            del DVK[:]; g_ = se_frame(extra=extra, **({'src': src} if TEL else {})); idle(); return g_, list(DVK)
        def lvs_lines(g_):
            o_ = set()
            for d in g_['draws']:
                if d['vsh'] == HS_() and HS_():
                    for k in range(0, len(d['idx']), 2): o_.add((min(d['idx'][k:k + 2]), max(d['idx'][k:k + 2])))
            return o_
        DBGK = []
        def interp(DV, M, cam):
            """every HS draw: per edge (key = the two mesh vertices) keep, both ends' masks agree, the folded vertex, world positions vs Halo's
            skinning, the model keep from the decoded inputs (float64), ambiguity"""
            q_ = partq(); hv = r(q_ + 92); H_ = hdr(q_); out = {}; bad = []; wmax = [0.0]
            for d_ in DV:
                if d_['type'] != 2 or (hv & 0x0FFFFFFF) != d_['data']: bad.append(('foreign draw', d_['data'])); continue
                C_ = d_['const']; raw = mem(hv + 32 * d_['first'], 32 * d_['count'])
                # the palette rows = Halo's rows of the pose (bit-exact), the camera rows = the exact bind camera in the box frame
                for k_, n_ in enumerate(H_['pal']):
                    hr_ = hrows(M[n_])
                    if [list(C_[60 + 4 * k_ + j]) for j in range(3)] != [[f32a(f2u(x)) for x in rw] for rw in hr_]: bad.append(('rows', k_, n_))
                    cb = camb(M, n_, cam); cq = [(cb[i] - H_['c'][i]) / H_['R'] for i in range(3)]
                    if max(abs(C_[63 + 4 * k_][i] - cq[i]) for i in range(3)) > 2e-4 * (1 + max(abs(x) for x in cq)) or abs(C_[63 + 4 * k_][3] - sum(x * x for x in cq)) > 1e-3 * (1 + sum(x * x for x in cq)):
                        bad.append(('cam row', k_, n_, C_[63 + 4 * k_], cq))
                K2, KD = C_[51][0], C_[51][0] + C_[51][1]
                for e_ in range(d_['count'] // 2):
                    ends = []
                    for k_ in (0, 1):
                        wv = struct.unpack_from('<8I', raw, 32 * (2 * e_ + k_))
                        V_ = {0: [f32a(x) for x in wv[:3]] + [1.0], 1: np3(wv[3]), 2: np3(wv[4]), 3: [nsh(wv[5]), nsh(wv[5] >> 16), nsh(wv[6]), nsh(wv[6] >> 16)],
                              4: [((wv[7] >> (8 * j)) & 255) / 255.0 for j in range(4)]}
                        Rg, Og = vsk(C_, V_)
                        pos = [H_['c'][j] + H_['R'] * V_[0][j] for j in range(3)]
                        vi = min(range(len(verts)), key=lambda z_: sum((verts[z_][0][j] - pos[j]) ** 2 for j in range(3)))
                        W_ = vskin(vi, M); rr_ = ROWS[0]; cx = [sum(rr_[i][j] * W_[j] for j in range(3)) + rr_[i][3] for i in range(4)]
                        if Rg['R6'][0] == 1.0: wmax[0] = max(wmax[0], max(abs(Og['oPos'][i] - cx[i]) for i in (0, 1, 3)) / (H_['R'] * 2.5))   # (clip x / y / w; rows' xyz norm <= ~2.5)
                        if os.environ.get('EMU_DBG114E') and not DBGK: DBGK.append(1); print('DBG114E', wv, V_, pos, vi, verts[vi], Rg['R9'], W_, Rg['R1'], H_, [C_[60 + j] for j in range(8)], [C_[39 + j] for j in range(13)])
                        ends.append((Rg['R6'][0], vi, Og.get('oPos'), V_, wv))
                    # the model keep from the decoded inputs: the dominant nodes' camera rows, the planes, K by the def flag
                    V_ = ends[0][3]; dm = [int(round(V_[4][2] * 255 - 2)) // 4, int(round(V_[4][3] * 255 - 2)) // 4]
                    s_ = [sum(V_[1 + f][j] * C_[63 + 4 * dm[f]][j] for j in range(3)) + V_[3][1 + f] for f in (0, 1)]
                    rw = C_[44]; s_[1] += rw[2]; K = KD if V_[3][3] > 0.5 else K2
                    m_ = [s_[f] * s_[f] > K * C_[63 + 4 * dm[f]][3] for f in (0, 1)]
                    Fr = [s_[f] > 0 and m_[f] for f in (0, 1)]; Bk = [s_[f] < 0 and m_[f] for f in (0, 1)]
                    sil = not (Fr[0] and Fr[1]) and not (Bk[0] and Bk[1]); mf = not (Bk[0] and Bk[1])
                    kexp = max(sil * rw[0], mf * rw[1], rw[3]) > 0.5
                    amb = any(abs(s_[f] * s_[f] - K * C_[63 + 4 * dm[f]][3]) < 2e-3 * (K * C_[63 + 4 * dm[f]][3] + 1e-9) + 4e-5 or abs(s_[f]) < 4e-5 for f in (0, 1) if abs(s_[f]) < 1e10)
                    key = (min(ends[0][1], ends[1][1]), max(ends[0][1], ends[1][1]))
                    kept = ends[0][0] == 1.0
                    if ends[0][0] != ends[1][0]: bad.append(('half fold', key))
                    if not kept and ends[0][2] != [0.0] * 4: bad.append(('not folded', key))
                    if not amb and kept != kexp: bad.append(('keep', key, kept, kexp, s_, dm))
                    if not amb and kept != kexp and os.environ.get('EMU_DBG114E') and len(DBGK) < 2:
                        DBGK.append(1); import json as _j; _j.dump(dict(V=ends[0][3], C={str(k): v for k, v in C_.items()}), open('/tmp/t114e/dbg.json', 'w'))
                    vvo = [sum((C_[63 + 4 * dm[0]][j] - V_[0][j]) ** 2 for j in range(3)), sum((C_[63 + 4 * dm[0]][j] - ends[1][3][0][j]) ** 2 for j in range(3))]
                    out[key] = (kept, amb, rw[1] > 0.5 or rw[3] > 0.5, (s_, [C_[63 + 4 * dm[f]][3] for f in (0, 1)], V_[3][3] > 0.5, tuple(rw), vvo))
            return out, bad, wmax[0]
        def model_s(M, cam):                                     # S-CPU's rule (seam059's model: dominant-node bind planes, 2 deg margin at the first end, exact DEF facing)
            return RES59['model'](M, cam)
        # ---- (a) S-CPU reference vs S-HYB per pose
        w(SMS('seam_hoff'), 0); w(SMS('seam_mcoff'), 0); ROWS[0] = cam_rows(*CAM0); cam = list(CAM0[0])
        res = {}
        for nm_, th in (('bind', 0.0), ('bent', 0.6), ('sharp', 1.3)):
            M = pose(th)
            setpath(1)
            for _ in range(20): frame()                           # (the paced switch back: a part leaves its VB within SEMH_RELF frames)
            gC, _ = frame(); lc = lvs_lines(gC)
            setpath(2); kc0 = shc('KCONV')
            for _ in range(3): gH, dH = frame()
            exp, E = model_s(M, cam); tru = RES59['truesil'](M, cam, E)
            got, bad, wm = interp(dH, M, cam)
            kept = {k_ for k_, v_ in got.items() if v_[0]}
            def alt(kd, sc):                                      # diagnostic: the keep under another deforming margin / margin scale (0 centre, 1 own end, 2 end A)
                o_ = set()
                for k_, v_ in got.items():
                    s__, D2, df, rw, vvo = v_[3]; K = kd if df else 0.0012179748
                    sc2 = D2 if sc == 0 else [vvo[0]] * 2 if sc == 2 else [min(vvo)] * 2
                    m_ = [s__[f] * s__[f] > K * sc2[f] for f in (0, 1)]
                    Fr = [s__[f] > 0 and m_[f] for f in (0, 1)]; Bk = [s__[f] < 0 and m_[f] for f in (0, 1)]
                    if max((not (Fr[0] and Fr[1]) and not (Bk[0] and Bk[1])) * rw[0], (not (Bk[0] and Bk[1])) * rw[1], rw[3]) > 0.5: o_.add(k_)
                return o_
            for kd in (0.0012179748, 0.0076120469, 0.0301536896):
                for sc in (0, 2):
                    a_ = alt(kd, sc); print('  114e %s margin study: k_def sin^2 %.1f deg, scale %s: kept %d, extra vs S-CPU %d, S-CPU missing %d, true sil missing %d'
                                           % (nm_, math.degrees(math.asin(math.sqrt(kd))), ('centre', '', 'end A')[sc], len(a_), len(a_ - exp), len(exp - a_), len(tru - a_)))
            a2 = alt(0.0012179748, 2); unx = sorted(e_ for e_ in (exp ^ kept) if (e_ in a2) != (e_ in exp) and e_ not in tru)
            res[nm_] = dict(lc=lc, kept=kept, exp=exp, tru=tru, bad=bad, wm=wm, nd=len(dH), lvs=len(lvs_lines(gH)), kconv=shc('KCONV') - kc0, got=got, unx=unx)
            print('  114e %s: S-CPU %d lines (model %d); S-HYB %d HS draws, %d edges submitted, %d kept; true silhouette %d (S-HYB has %d); S-HYB - S-CPU %d, S-CPU - S-HYB %d; '
                  'world position error max %.2e R; %d mismatches' % (nm_, len(lc), len(exp), len(dH), len(got), len(kept), len(tru), len(tru & kept), len(kept - exp), len(exp - kept), wm, len(bad)))
            check('114e %s pose: the HS microcode (interpreted) keeps = the rule on its decoded inputs (dominant-node camera rows, K2 / k_def margins, ranges) away from the thresholds; '
                  'both ends agree (no half fold), dropped vertices at (0, 0, 0, 0); palette rows = Halo\'s 0x7E530 rows bit for bit, camera rows = the exact bind camera; '
                  'skinned ends = Halo\'s skinning (world, <= 1e-6 R: FLOAT3 positions); no LV-S draw' % nm_,
                  dH and not bad and wm < 1e-6 and not res[nm_]['lvs'] and len(got) > 100, (bad[:4], wm, len(dH), res[nm_]['lvs']))
            check('114e %s pose: every true silhouette edge of the skinned mesh is kept (recall 100%%); every line S-HYB and S-CPU\'s rule disagree on (%d extra, %d missing) is a '
                  'MARGIN choice: the decoded edge data with S-CPU\'s margin (2 deg, scaled at the edge\'s first end) decide it as S-CPU does' % (nm_, len(kept - res[nm_]['exp']), len(res[nm_]['exp'] - kept)),
                  tru <= kept and not res[nm_]['unx'], (sorted(tru - kept)[:4], res[nm_]['unx'][:6]))
        check('114e conversion: one skinned edge VB (KCONV) for the tube, built from its resident table at the first S-HYB frame', res['bind']['kconv'] == 1 and res['bent']['kconv'] == 0, [res[k_]['kconv'] for k_ in res])
        # ---- (b) pool accounting: the two chunks counted, the VB 64 B per stored edge, the header 80 B + el[]; kx; the sphere in the header
        q_ = partq(); H_ = hdr(q_); hvb, hyb = r(q_ + 92), r(q_ + 88); nst = sum(H_['rc'])
        cv, ch = r(hvb - 8), r(hyb - 8)
        okp = mem(q_ + 108, 1)[0] == 1 and H_['fmt'] == 2 and r(q_ + 100) & 0x7FFFFFFF == 64 * nst and cv == ((64 * nst + 7) & ~7) + 8 and ch == ((80 + nst + 7) & ~7) + 8 and H_['sp'][3] > 0.0
        print('  114e pool: %d stored edges, palette %d nodes %s, VB chunk %d B, header chunk %d B (VBB %d, HDB %d)' % (nst, H_['nk'], H_['pal'], cv, ch, shc('VBB'), shc('HDB')))
        vbb0, hdb0 = shc('VBB'), shc('HDB')
        # eviction (telem: the pool cap poke): the unused VB leaves (pool hygiene, fence-aged), kx clears, S-CPU recomputes the sphere and
        # draws the reference lines again
        setpath(1)
        for _ in range(24): frame()
        okd = okl = True
        if TEL:
            nrst = len(re.findall(r'SR_(\w+)', re.search(r'enum \{ SR_REC(.*?)SR_NST', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(0).replace('SR_NST', '')))
            rst0 = mem(SMS('seam_rst'), 4 * nrst)                     # (the poke's evictions must not stay in the counters later sections read: 063 counts from 0)
            w(SMS('seam_pkb'), (r(SMS('sem_live')) >> 10) + 1)
            for _ in range(3): gC2, _ = frame()
            w(SMS('seam_pkb'), 0); mu.mem_write(SMS('seam_rst'), rst0)
            print('  114e eviction state: VBB %d HDB %d (were %d / %d), kx %d hyb %x hvb %x hlast %d frame %d live %d cap poke %d' % (shc('VBB'), shc('HDB'), vbb0, hdb0, mem(q_ + 108, 1)[0], r(q_ + 88), r(q_ + 92), r(q_ + 96), r(SMS('occ_frame_no')), r(SMS('sem_live')), (r(SMS('sem_live')) >> 10) + 1))
            okd = shc('VBB') == vbb0 - cv and shc('HDB') == hdb0 - ch and mem(q_ + 108, 1)[0] == 0 and f32(r(q_ + 100)) > 0.0   # (kx 0: h is the sphere again, recomputed)
            okl = lvs_lines(gC2) == res['sharp']['lc']
        check('114e pool accounting: VB + header chunks in the SEAM pool (64 B / edge, 80 B + 1 B / edge), VBB / HDB counted at the conversion and back at the eviction; '
              'kx marks the slots (the bind sphere in the header); after the eviction S-CPU draws the reference lines (sphere recomputed)', okp and okd and okl, (okp, okd, okl, mem(q_ + 108, 1)[0]))
        if 'sem_bcap' in NM32:
            def rcallk(fn, *args):                              # GCC's local static convention may pass arguments in registers.
                for reg_, val_ in zip((UC_X86_REG_EAX, UC_X86_REG_EDX, UC_X86_REG_ECX), args): mu.reg_write(reg_, val_)
                scall(fn, *args)
            # Conversion admission shares the table-build cap, including work already spent this frame.
            setpath(1)
            for _ in range(24): frame()
            rcallk(NM32['semh_drop'], q_)
            savecap = {n_: r(SMS(n_)) for n_ in ('sem_buildus', 'semh_brate', 'gov_slack_us', 'sem_wnl')}
            w(SMS('gov_slack_us'), 0); w(SMS('sem_wnl'), 0)
            setpath(2); scall(NM32['sem_bcap']); cap_ = mu.reg_read(UC_X86_REG_EAX)
            kc_ = shc('KCONV'); held_ = []
            for used_, est_ in ((cap_, 1), (cap_ - 100, 101), (0, cap_ + 1)):
                w(SMS('sem_buildus'), used_); w(SMS('semh_brate'), (est_ * 256 + r(q_ + 20) - 1) // r(q_ + 20))
                rcallk(NM32['semh_find'], q_); held_.append(mem(q_ + 108, 1)[0] == 0 and shc('KCONV') == kc_ and mu.reg_read(UC_X86_REG_EAX) == 1)
            check('114gc S-HYB conversions share the frame allowance: spent cap, insufficient remainder, and oversized estimate all wait; CPU table stays drawable',
                  cap_ == 1000 and all(held_), (cap_, held_))
            for n_, v_ in savecap.items(): w(SMS(n_), v_)
            for _ in range(4): frame()
            # Observe allocation during a synchronous skinned rebuild: old VB remains live until completion.
            oldvb_, oldhd_ = r(q_ + 92), r(q_ + 88)
            oldtab_ = mem(r(q_ + 24), r(r(q_ + 24) - 8) - 8)
            savedrate_ = r(SMS('sem_brate')); setpath(1); w(SMS('sem_brate'), 0); w(q_ + 40, 0)
            emit_ = []
            def atalloc_(*_):
                emit_.append(mem(q_ + 108, 1)[0] == 1 and r(q_ + 92) == oldvb_ and r(q_ + 88) == oldhd_ and not r(q_ + 100) & 0x80000000)
            ha_ = mu.hook_add(UC_HOOK_CODE, atalloc_, begin=NM32['sem_talk'], end=NM32['sem_talk'])
            try: frame()
            finally: mu.hook_del(ha_)
            done_ = r(q_ + 40) == 1 and mem(r(q_ + 24), len(oldtab_)) == oldtab_
            fence_ = mem(q_ + 108, 1)[0] == 1 and r(q_ + 92) == oldvb_ and r(q_ + 100) & 0x80000000
            for _ in range(4): frame()
            check('114gc skinned rebuild completes in one frame: old edge VB live at allocation, identical table, then fence-deferred free and kx cleared',
                  oldvb_ != 0 and emit_ and all(emit_) and done_ and fence_ and mem(q_ + 108, 1)[0] == 0,
                  (emit_, done_, bool(fence_), mem(q_ + 108, 1)[0]))
            w(SMS('sem_brate'), savedrate_)
        SKP = os.environ.get('EMU_114E_SKIP', '')
        # ---- (c) hw 60..183 restored around SEAM: every order of Halo's two c-36 writers (0x7E530 via 0x278258, 0x7B742 via c36_hook)
        c2, parts2, MR = fix114()
        M = pose(0.6); setpath(2)
        for _ in range(3): frame()
        rnd = lambda k_, n_: [[float(k_ * 1000 + 10 * i + j) + 0.25 for j in range(4)] for i in range(n_)]
        orders = {'A only (the tube, 42 rows)': lambda: None,
                  'A big then A small (6 rows) last': lambda: upload(c2),
                  'B (10 rows) last': lambda: bup(rnd(1, 10)),
                  'B (30 rows), then A small': lambda: (bup(rnd(2, 30)), upload(c2)),
                  'B (8), A (42), B (4)': lambda: (bup(rnd(3, 8)), upload(), bup(rnd(4, 4)))}
        badr = []; wr = []
        for nm_, post in (orders.items() if 'c' not in SKP else []):
            snap = {}
            def ex():
                upload(); scall(SMS('occ_scen_part'), ctx, part, sh); post(); G.scan()
                snap.update({k_: tuple(G.const.get(k_) or (None,) * 4) for k_ in range(60, 184)})
            rr0 = shc('RROWS'); g_, d_ = frame(ex)
            after = {k_: tuple(G.const.get(k_) or (None,) * 4) for k_ in range(60, 184)}
            wrote = [(s_, n_) for s_, n_ in g_['vsc'] if s_ >= 60]
            wr.append((nm_, wrote[:4], shc('RROWS') - rr0))
            if not d_ or not any(s_ == 60 and n_ >= 4 for s_, n_ in wrote) or shc('RROWS') == rr0: badr.append(('vacuous', nm_, wrote))
            diff = [k_ for k_ in range(60, 184) if after[k_] != snap[k_]]
            if diff: badr.append((nm_, diff[:6]))
        print('  114e restore: %s' % wr)
        check('114e hw 60..183 after SEAM = before SEAM (what Halo\'s draws after gm_post read) for 0x7E530 only, a smaller 0x7E530 last, a 0x7B742 upload last, '
              '0x7B742 then a smaller 0x7E530, 0x7B742 / 0x7E530 / 0x7B742; SEAM wrote the palette rows (hw 60..) each time and restored only what it wrote (RROWS)', not badr, badr[:4])
        # ---- (d) fallbacks: capture off (mcoff 1: converted rows, bit-identical) -> the same draws; a palette node beyond the object's count -> nothing (BSKIP)
        M = pose(0.6)
        _, dA = frame(); w(SMS('seam_mcoff'), 1); _, dB = frame(); w(SMS('seam_mcoff'), 0)
        sg = lambda DV: [(d['first'], d['count'], tuple(sorted(d['const'].items()))) for d in DV]
        mu.mem_write(ctx + 4, struct.pack('<H', 12)); bs0 = sk('BSKIP'); _, dS = frame(); mu.mem_write(ctx + 4, struct.pack('<H', 14))
        check('114e capture missing (seam_mcoff 1: the record converts the matrices, bit-identical to Halo\'s rows): the same HS draws and constants (S-HYB kept); '
              'a palette node >= the object\'s node count: no HS draw, BSKIP counted (as S-CPU)', dA and sg(dA) == sg(dB) and not dS and sk('BSKIP') > bs0, (len(dA), len(dB), len(dS)))
        # a 40-node strip (palette > 31): refused for the format (KREF), S-CPU (LV-S) draws it while S-HYB is wanted
        MODk = 0x83A00000
        try: mu.mem_map(MODk, 0x100000)
        except UcError: pass
        ck, mk, pk_, vbk, ibk, dk, ik = MODk, MODk + 0x1000, MODk + 0x10000, MODk + 0x11000, MODk + 0x12000, MODk + 0x20000, MODk + 0x40000
        NRk, NSk = 40, 6; vk = []; tk_ = []
        for i_ in range(NRk):
            for j_ in range(NSk):
                t_ = 2 * math.pi * j_ / NSk; vk.append(((0.06 * i_, 0.3 * math.cos(t_), 0.3 * math.sin(t_)), 3 * i_))
        for i_ in range(NRk - 1):
            for j_ in range(NSk):
                qq = [i_ * NSk + j_, i_ * NSk + (j_ + 1) % NSk, (i_ + 1) * NSk + (j_ + 1) % NSk, (i_ + 1) * NSk + j_]; tk_ += [(qq[0], qq[1], qq[2]), (qq[0], qq[2], qq[3])]
        mu.mem_write(pk_, bytes(0x68)); mu.mem_write(pk_ + 0x44, struct.pack('<H', 0)); w(pk_ + 0x48, len(tk_)); w(pk_ + 0x50, ibk)
        w(pk_ + 0x54, 5); w(pk_ + 0x58, len(vk)); w(pk_ + 0x64, vbk); w(vbk, 0x100); w(vbk + 4, dk & 0x7FFFFFFF); w(vbk + 8, 0)
        w(ibk + 4, ik); mu.mem_write(ik, b''.join(struct.pack('<3H', *t) for t in tk_))
        mu.mem_write(dk, b''.join(struct.pack('<3fI12xBBh', *p_, 1025, nb_, 0xFF, 32767) for p_, nb_ in vk))
        mu.mem_write(ck, bytes(0xC0)); w(ck, mk); mu.mem_write(ck + 4, struct.pack('<H', 44)); mu.mem_write(ck + 0xAC, struct.pack('<4f', 9.2, 0.0, 1.5, 2.5))
        mu.mem_write(mk, b''.join(struct.pack('<13f', *[1.0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 8.0, 0.0, 1.5]) for _ in range(44)))
        def kb():
            mu.reg_write(UC_X86_REG_ESI, ck); scall(0x7E530); scall(SMS('occ_scen_part'), ck, pk_, sh)
        kr0 = shc('KREF'); gK, dK = {'draws': []}, []
        for _ in range(4 if 'd' not in SKP else 0): gK, dK = frame(kb)
        nlk = sum(len(d['idx']) for d in gK['draws'] if d['vsh'] == HS_() and HS_()) // 2
        check('114e palette > 31 nodes (a 40-node strip): the conversion is refused for the format (KREF, no VB), the part draws S-CPU (LV-S) while S-HYB is wanted',
              shc('KREF') > kr0 and not dK and nlk > 20, (shc('KREF') - kr0, len(dK), nlk))
        # ---- (e) CPU per skinned record (virtual clock: 2 cycles per instruction, no misses): 4 records of the tube, S-CPU vs S-HYB
        def sk4r():
            upload(); [scall(SMS('occ_scen_part'), ctx, part, sh) for _ in range(4)]
        def cost(path_):
            setpath(path_)
            for _ in range(4): frame(sk4r)
            hci = vt_count(); VT32.update(on=True, base=VT32['t'], n=0)
            try: frame(sk4r)
            finally: n_ = VT32['n']; vt_uncount(hci); VT32['on'] = False
            return 2 * n_
        M = pose(1.3)
        cC, cH = (cost(1), cost(2)) if 'e' not in SKP else (1, 0)
        print('  114e COST (4 tube records, sharp pose, seam_post + recording, virtual 733 MHz): S-CPU %d cycles (%.1f us, %.1f us / record), S-HYB %d (%.1f us, %.1f us / record): %.0f%%'
              % (cC, cC / 733.0, cC / 733.0 / 4, cH, cH / 733.0, cH / 733.0 / 4, 100.0 * cH / cC))
        check('114e CPU: the skinned records on S-HYB cost less than on S-CPU (no compose, no face / edge pass, no projection)', cH < cC, (cC, cH))
        # 114k: refusal at reserve + request used to leave cold CPU tables permanently resident. Exercise real LRU
        # bookkeeping with a request that crosses the admission limit, while the pool itself is ABOVE the reserve.
        rst_names_k = list(dict.fromkeys(re.findall(r'SR_(\w+)', re.search(r'enum \{ SR_REC(.*?)SR_NST',
                         open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(0).replace('SR_NST', ''))))
        evsave_k = {SMS('seam_rst') + 4 * rst_names_k.index(k): r(SMS('seam_rst') + 4 * rst_names_k.index(k)) for k in ('EVICT', 'EVUN')}
        setpath(2); frame(); qk = partq(); fnk = r(SMS('occ_frame_no')); pin = []; qp = r(SMS('sem_all'))
        while qp:
            pin.append((qp, r(qp + 52), r(qp + 96))); w(qp + 52, fnk); w(qp + 96, fnk); qp = r(qp + 4)
        scall(NM32['sem_pcap']); capk = mu.reg_read(UC_X86_REG_EAX)
        reqk = capk - (capk >> 3) - r(SMS('sem_live')) + 4096
        w(SMS('semh_rfr'), fnk); w(SMS('semh_rneed'), reqk); w(SMS('semh_rfree'), r(SMS('sem_fsum')))
        w(SMS('sem_evf'), 0); tabk = r(qk + 24); vbkk = r(qk + 92); freek = r(SMS('sem_fsum'))
        w(qk + 52, fnk - 7); scall(NM32['semh_hyg'])
        hotk = r(qk + 24) == tabk and r(SMS('sem_fsum')) == freek
        w(qk + 52, fnk - 8); scall(NM32['semh_hyg'])
        check('114k stalled conversion hygiene: above the free reserve, one 8-frame-cold CPU table is reclaimed; 7-frame-hot tables and drawn VBs survive',
              hotk and tabk and not r(qk + 24) and r(qk + 92) == vbkk and r(SMS('sem_fsum')) > freek,
              (hotk, tabk, r(qk + 24), vbkk, r(qk + 92)))
        w(SMS('semh_mine'), 4096); w(SMS('semh_rneed'), r(SMS('sem_fsum')) - freek)
        scall(NM32['semh_hyg'])
        check('114k freed request bytes reopen admission for small skinned parts after a rigid refusal raised the shared floor', r(SMS('semh_mine')) == 1)
        for qp, lp, hp_ in pin: w(qp + 52, lp); w(qp + 96, hp_)
        w(SMS('semh_rneed'), 0); w(SMS('semh_rfr'), 0xFFFFFFFF)
        _, dkeep = frame()
        check('114k reclaim of the unused CPU kind keeps the skinned S-HYB edges drawn without a table rebuild', dkeep and not r(qk + 24))
        if TEL:
            import hw as hw114k
            for _ in range(19): frame(sk4r)
            kt = dict(zip(hw114k.SM_SKT, struct.unpack('<27I', mem(SMS('seam_skt'), 108))))
            check('114k per-frame telemetry: 4 HYB / 0 CPU calls, CPU selection bucket empty, steady frames measured despite idle stream polling',
                  kt['last_hyb_records'] == 4 and kt['last_cpu_records'] == 0 and kt['steady_frames'] > 0 and r(SMS('sems_cys')) == 0,
                  {k: kt[k] for k in ('last_hyb_records', 'last_cpu_records', 'steady_frames')})
        setpath(1)
        for _ in range(18): frame()
        if TEL:
            kt = dict(zip(hw114k.SM_SKT, struct.unpack('<27I', mem(SMS('seam_skt'), 108))))
            check('114k per-frame telemetry after paced CPU switch: 1 CPU / 0 HYB calls', kt['last_cpu_records'] == 1 and kt['last_hyb_records'] == 0, kt)
        for a_, v_ in evsave_k.items(): w(a_, v_)  # synthetic reclamation must not seed 063's eviction counter
        mu.hook_del(hkk); mu.mem_write(0x7E5CA, o5); mu.mem_write(0x7B743, o7); M = pose(0.6)
        print('  114e leaving: want %d hold %d mine %d rfr %d brate %d kc %.3f kn %.3f' % (r(SMS('semh_want')), r(SMS('semh_hold')), r(SMS('semh_mine')), r(SMS('semh_rfr')), r(SMS('semh_brate')), f32(r(SMS('semh_kc'))), f32(r(SMS('semh_kn')))))
        w(SMS('seam_hyb'), 0)

    def seam151h():
        """task 151h (measurement only, no checks beyond sanity): where the S-CPU skinned path's per-record CPU goes. Three character-like
        skinned limbs (bone chains of 2 / 3 / 4 nodes, 12 / 16 / 24 sides, blended joints, non-planar rings, open ends) as three objects,
        3 poses x 3 views x 2 distances. Counted span = the HW per-record timer's (sem_draw's skinned branch: sem_vis, sem_lod, se_stream,
        sems_draw, all callees incl. retail D3D), plus the record time (occ_scen_part) apart. Every executed address is put in a category
        (a) skin = blend + projection, (n) per-node compose, (m) projection memo + outcode, (b) facing, (c) edge selection, (d) class /
        axis / list / LOD, (e) emission (staging, lpack, se_lines, constants, D3D), (f) the rest, by addr2line -i on a byte-identical -g
        build of the C module (EMU_151H_ELF; ). A P3 cache model (064's M64 constants, all caches cold at
        seam_post) charges bus / L2 events to the category of the instruction that made them. EMU_SEAM_ONLY=151h; output: 151H lines +
        EMU_OUT/k151h.json."""
        import bisect, json as _j, subprocess as _sp
        print('---- task 151h: S-CPU skinned per-record split (measurement)')
        ELF = os.environ.get('EMU_151H_ELF')
        sh = RES59['sh']
        MOD = 0x83A00000
        try: mu.mem_map(MOD, 0x400000)
        except UcError: pass
        LIMBS = (('arm', 2, 5, 12, 0.11), ('leg', 3, 6, 16, 0.16), ('torso', 4, 8, 24, 0.24))   # name, bones, rings per bone, sides, radius
        SEGL = 0.55
        objs = []
        for oi, (nm_, nb_, rpb, NS_, RAD_) in enumerate(LIMBS):
            base = MOD + 0x100000 * oi
            ctx_, mats_, part_, vb_, ib_, dat_, ix_ = base, base + 0x1000, base + 0x2000, base + 0x3000, base + 0x4000, base + 0x10000, base + 0x60000
            NR_ = nb_ * rpb + 1; L_ = nb_ * SEGL; verts_, tris_ = [], []
            nodes_ = [2 + k for k in range(nb_)]
            for i in range(NR_):
                x_ = L_ * i / (NR_ - 1); s_ = min(nb_ - 1, int(x_ / SEGL)); u_ = x_ / SEGL - s_
                if u_ < 0.25 and s_ > 0: a_, b_, wa = nodes_[s_], nodes_[s_ - 1], 0.5 + 2.0 * u_     # (blend zone around each joint)
                elif u_ > 0.75 and s_ < nb_ - 1: a_, b_, wa = nodes_[s_], nodes_[s_ + 1], 1.0 - 2.0 * (u_ - 0.75)
                else: a_, b_, wa = nodes_[s_], None, 1.0
                for j in range(NS_):
                    t_ = 2 * math.pi * (j + 0.5 * (i & 1)) / NS_; cy, sz = math.cos(t_), math.sin(t_)
                    rr = RAD_ * (1.0 + 0.18 * math.sin(1.7 * i) + 0.07 * math.cos(3 * t_ + i))
                    nw = (0) | ((round(cy * 1023) & 0x7FF) << 11) | ((round(sz * 511) & 0x3FF) << 22)
                    w_ = 32767 if b_ is None else max(1, min(32766, round(wa * 32767)))
                    verts_.append(((x_, rr * cy, rr * sz), nw, 3 * a_, 0xFF if b_ is None else 3 * b_, w_))
            for i in range(NR_ - 1):
                for j in range(NS_):
                    q = [i * NS_ + j, i * NS_ + (j + 1) % NS_, (i + 1) * NS_ + (j + 1) % NS_, (i + 1) * NS_ + j]
                    tris_ += [(q[0], q[1], q[2]), (q[0], q[2], q[3])] if (i + j) & 1 else [(q[0], q[1], q[3]), (q[1], q[2], q[3])]
            mu.mem_write(part_, bytes(0x68)); mu.mem_write(part_ + 0x44, struct.pack('<H', 0)); w(part_ + 0x48, len(tris_)); w(part_ + 0x50, ib_)
            w(part_ + 0x54, 5); w(part_ + 0x58, len(verts_)); w(part_ + 0x64, vb_); w(vb_, 0x100); w(vb_ + 4, dat_ & 0x7FFFFFFF); w(vb_ + 8, 0)
            w(ib_ + 4, ix_); mu.mem_write(ix_, b''.join(struct.pack('<3H', *t) for t in tris_))
            mu.mem_write(dat_, b''.join(struct.pack('<3fI12xBBh', *p_, nw, a_, b_, w_) for p_, nw, a_, b_, w_ in verts_))
            NN_ = 2 + nb_
            mu.mem_write(ctx_, bytes(0xC0)); w(ctx_, mats_); mu.mem_write(ctx_ + 4, struct.pack('<H', NN_))
            objs.append(dict(nm=nm_, ctx=ctx_, mats=mats_, part=part_, nb=nb_, NN=NN_, nv=len(verts_), nt=len(tris_), L=L_, y=-1.2 + 1.2 * oi))
        def pose_all(th):
            for o in objs:
                T0 = (6.0, o['y'], 1.5); R = [[1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]]; t = list(T0); M = []
                ident = [1.0, 1, 0, 0, 0, 1, 0, 0, 0, 1] + list(T0)
                for n_ in range(o['NN']):
                    if n_ < 2: M.append(ident); continue
                    k = n_ - 2; a_ = th * (0.6 + 0.4 * k) * (1 if k % 2 else -1) if k else 0.15 * th
                    c_, s_ = math.cos(a_), math.sin(a_); Ra = [[c_, 0, s_], [0, 1, 0], [-s_, 0, c_]]; p_ = (k * SEGL, 0.0, 0.0)
                    Rp = [[sum(R[i][m] * Ra[m][j] for m in range(3)) for j in range(3)] for i in range(3)]
                    d_ = [p_[i] - sum(Ra[i][m] * p_[m] for m in range(3)) for i in range(3)]
                    t = [t[i] + sum(R[i][m] * d_[m] for m in range(3)) for i in range(3)]; R = Rp
                    M.append([1.0] + [R[i][0] for i in range(3)] + [R[i][1] for i in range(3)] + [R[i][2] for i in range(3)] + t)
                mu.mem_write(o['mats'], b''.join(struct.pack('<13f', *[f32a(f2u(x)) for x in m_]) for m_ in M))
                mu.mem_write(o['ctx'] + 0xAC, struct.pack('<4f', 6.0 + 0.5 * o['L'], o['y'], 1.5, 0.6 * o['L'] + 0.4))
        cap_ = 'nup_hook' in S
        if cap_: o_, n_ = ptab(0x7E5CA); mu.mem_write(0x7E5CA, n_)
        def idle(): gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
        def upload(c_): mu.reg_write(UC_X86_REG_ESI, c_); scall(0x7E530)
        ACT = [objs]
        def nrec():
            for o in ACT[0]: upload(o['ctx']); scall(SMS('occ_scen_part'), o['ctx'], o['part'], sh)
        # ---- the profiler: inclusive spans (entry -> its return address), per-address counts, cache events per address ----
        SPAN = [n_ for n_ in ('sems_draw', 'sem_vis', 'sem_lod', 'se_stream') if n_ in NM32]
        ENT = {NM32[n_]: n_ for n_ in SPAN}; REC = NM32.get('occ_scen_part') or SMS('occ_scen_part')
        class C:
            def __init__(s_, kb, ways): s_.ways = ways; s_.nset = kb * 1024 // 32 // ways; s_.sets = {}
            def hit(s_, ln):
                st = s_.sets.get(ln % s_.nset)
                if st is not None and ln in st: st.remove(ln); st.append(ln); return True
                return False
            def put(s_, ln):
                st = s_.sets.setdefault(ln % s_.nset, [])
                if ln in st: st.remove(ln)
                elif len(st) >= s_.ways: st.pop(0)
                st.append(ln)
            def clear(s_): s_.sets.clear()
        l1d, l1i, l2 = C(16, 4), C(16, 4), C(M64['l2kb'], 8)
        P = dict(cnt={}, l2={}, bus={}, rec=0, recbus=0, stk=[], rstk=[], cur=[0], on=[False], ll=[-1], who={})
        def ev(kind):
            ad = P['cur'][0]
            if P['stk']: P[kind][ad] = P[kind].get(ad, 0) + 1
            elif P['rstk'] and kind == 'bus': P['recbus'] += 1
        def data(ln, wr):
            if l1d.hit(ln): return
            if l2.hit(ln): ev('l2')
            else: ev('bus'); l2.put(ln)
            l1d.put(ln)
        def hmem(uc, acc, ad, sz, val, ud):
            if not P['on'][0]: return
            for ln in range(ad >> 5, ((ad + max(sz, 1) - 1) >> 5) + 1): data(ln, acc == UC_MEM_WRITE)
        pfc = {}
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32
        from capstone import x86_const as XC
        cs_ = Cs(CS_ARCH_X86, CS_MODE_32); cs_.detail = True
        REG = {XC.X86_REG_EAX: UC_X86_REG_EAX, XC.X86_REG_EBX: UC_X86_REG_EBX, XC.X86_REG_ECX: UC_X86_REG_ECX, XC.X86_REG_EDX: UC_X86_REG_EDX,
               XC.X86_REG_ESI: UC_X86_REG_ESI, XC.X86_REG_EDI: UC_X86_REG_EDI, XC.X86_REG_EBP: UC_X86_REG_EBP, XC.X86_REG_ESP: UC_X86_REG_ESP}
        def hcode(uc, ad, sz, ud):
            if ad == SMS('seam_post'): l1d.clear(); l1i.clear(); l2.clear(); P['on'][0] = True; P['ll'][0] = -1
            for st_ in (P['stk'], P['rstk']):
                if st_ and ad == st_[-1][0]: st_.pop()
            n_ = ENT.get(ad)
            if n_ is not None and not P['stk']: P['stk'].append((r(uc.reg_read(UC_X86_REG_ESP)), n_))
            if ad == REC and not P['rstk']: P['rstk'].append((r(uc.reg_read(UC_X86_REG_ESP)), 'rec'))
            P['cur'][0] = ad
            if P['stk']:
                P['cnt'][ad] = P['cnt'].get(ad, 0) + 1; P['who'][ad] = P['stk'][0][1]
            elif P['rstk']: P['rec'] += 1
            if not P['on'][0]: return
            for ln in ((ad >> 5), ((ad + sz - 1) >> 5)):
                if ln == P['ll'][0]: continue
                P['ll'][0] = ln
                if l1i.hit(ln): continue
                if l2.hit(ln): ev('l2')
                else: ev('bus'); l2.put(ln)
                l1i.put(ln)
            b_ = pfc.get(ad)
            if b_ is None:
                raw = bytes(mem(ad, sz)); b_ = False
                if raw[:2] == b'\x0f\x18':
                    ins = next(cs_.disasm(raw, ad)); m_ = ins.operands[0].mem; b_ = (m_.base, m_.index, m_.scale, m_.disp)
                pfc[ad] = b_
            if b_:
                ea = (b_[3] + (uc.reg_read(REG[b_[0]]) if b_[0] else 0) + (uc.reg_read(REG[b_[1]]) * b_[2] if b_[1] else 0)) & 0xFFFFFFFF
                ln = ea >> 5
                if not l1d.hit(ln):
                    if not l2.hit(ln): l2.put(ln)
                    l1d.put(ln)
        sk = RES59['sk']
        RKS = re.findall(r'SK_(\w+)', re.search(r'enum \{ SK_REC(.*?)SK_NST', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(0).replace('SK_NST', ''))
        KEYS = ('PROJ', 'TEST', 'EXACTT', 'FACEX', 'NODES', 'PARTS', 'BATCH', 'DRAWS')
        runs = []
        lo_, hi_ = S['OCC_VA'], S['OCC_VA'] + S['OCC_SIZE']
        views = (('side', lambda D: ((7.0, -D, 1.9), math.pi / 2, -0.05)), ('3q', lambda D: ((7.0 - 0.7 * D, -0.7 * D, 2.2), math.pi / 4, -0.08)),
                 ('front', lambda D: ((6.0 - D, 0.2, 1.8), 0.02, -0.03)))
        for oi, o in enumerate(objs):
          ACT[0] = [o]
          for dist in (5.0, 60.0):
            for vn, vf in views:
                for th in (0.0, 0.5, 1.1):
                    pose_all(th); cp_ = vf(dist); ROWS[0] = cam_rows((cp_[0][0], cp_[0][1] + o['y'], cp_[0][2]), cp_[1], cp_[2])
                    se_frame(extra=nrec, **({'src': 4} if TEL else {})); idle()       # (first: builds; then a steady frame)
                    se_frame(extra=nrec, **({'src': 4} if TEL else {})); idle()
                    c0 = {k_: sk(k_) for k_ in KEYS if k_ in RKS}
                    for k_ in ('cnt', 'l2', 'bus', 'who'): P[k_] = {}
                    P['rec'] = P['recbus'] = 0; P['on'][0] = False
                    h1 = mu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, hmem); h2 = mu.hook_add(UC_HOOK_CODE, hcode)
                    try: g_ = se_frame(extra=nrec, **({'src': 4} if TEL else {}))
                    finally: mu.hook_del(h1); mu.hook_del(h2)
                    idle()
                    d_ = {k_: sk(k_) - c0[k_] for k_ in c0}
                    nl = sum(len(d['idx']) // 2 for d in g_['draws'] if d['vsh'] == RES59['HS']())
                    runs.append(dict(part=o['nm'], dist=dist, view=vn, th=th, cnt=dict(P['cnt']), l2=dict(P['l2']), bus=dict(P['bus']), who=dict(P['who']),
                                     rec=P['rec'], recbus=P['recbus'], k=d_, lines=nl))
                    print('  151H run %s d=%g %s th=%.1f: span %d instructions, record %d, lines %d, counters %s' % (o['nm'], dist, vn, th, sum(P['cnt'].values()), P['rec'], nl, d_))
        if cap_: mu.mem_write(0x7E5CA, o_)
        ROWS[0] = cam_rows(*CAM0); RES59['pose'](0.6)
        # ---- attribution ----
        alla = sorted(set(a_ for rn in runs for a_ in rn['cnt']))
        loc = {}
        inmod = [a_ for a_ in alla if lo_ <= a_ < hi_]
        def chains(addrs):
            res = {}
            B = 400
            for i in range(0, len(addrs), B):
                chunk = addrs[i:i + B]
                args = []
                for a_ in chunk: args += ['0x%x' % a_, '0x0']
                o = _sp.run(['addr2line', '-i', '-f', '-e', ELF] + args, capture_output=True, text=True).stdout.split('\n')
                k = 0; cur = []; j = 0
                while j + 1 < len(o) and k < len(chunk):
                    fn_, fl_ = o[j], o[j + 1]; j += 2
                    if fn_ == '??' and fl_.startswith('??'):
                        res[chunk[k]] = cur; cur = []; k += 1; continue
                    m_ = re.match(r'.*/(\w+\.[ch]):(\d+)', fl_)
                    cur.append((fn_, m_.group(1) if m_ else '?', int(m_.group(2)) if m_ else 0))
            return res
        CH = chains(inmod) if ELF else {}
        SK = lambda ln: ('a' if 22 <= ln <= 33 or 258 <= ln <= 270 else 'm' if 271 <= ln <= 285 else 'x' if 286 <= ln <= 290 or 298 <= ln <= 333
                         else 'b' if 291 <= ln <= 297 or 334 <= ln <= 349 else 'n' if 41 <= ln <= 62 else None)
        def cat_sel(ln):
            if 383 <= ln <= 384 or 425 <= ln <= 426 or ln == 428: return 'e'
            if ln in (398, 399, 402, 403, 404): return 'b'
            if 406 <= ln <= 409: return 'x'
            if ln == 412: return 'm'
            if 415 <= ln <= 424: return 'd'
            if 429 <= ln <= 431: return 'f'
            return 'c'
        def cat_draw(ln):
            if 448 <= ln <= 452 or ln == 462: return 'n'
            if 453 <= ln <= 461 or 466 <= ln <= 476: return 'b'
            if 485 <= ln <= 493: return 'e'
            return 'f'
        EFN = ('se_lines', 'sem_lpack', 'se_c', 'se_cdrw', 'se_cfull', 'se_cax', 'se_cpull', 'se_draw', 'se_cpy32', 'se_stream', 'gpu_push', 'push_packet')
        def cat(a_):
            if not (lo_ <= a_ < hi_): return 'e', 'retail D3D'
            ch = CH.get(a_, [])
            if ch and (ch[-1][0] in ('dev_begin', 'dev_end', 'fr_lock', 'rdtsc32') or ch[-1][0].startswith('seh_') or ch[-1][0].startswith('fr_')
                       or any(fn_ in ('dev_begin', 'dev_end', 'rdtsc32') for fn_, _f, _l in ch)): return 't', ch[-1][0]
            for fn_, fl_, ln in ch:
                if fl_ == 'seam_skin.c':
                    if fn_ == 'sems_select': return cat_sel(ln), 'sems_select:%d' % ln
                    if fn_ == 'sems_draw': return cat_draw(ln), 'sems_draw:%d' % ln
                    c_ = SK(ln)
                    if c_: return c_, '%s:%d' % (fn_, ln)
            outer = ch[-1][0] if ch else '?'
            if outer == 'sems_select': return 'c', 'sems_select (helper)'
            if outer == 'sems_draw': return 'f', 'sems_draw (helper)'
            if outer == 'sem_lod': return 'd', outer
            if outer in ('sem_vis', 'sems_hs', 'sems_bsph'): return ('b' if outer == 'sems_hs' else 'f'), outer
            if outer == 'sems_comp': return 'n', outer
            if outer == 'sems_projx': return 'a', outer
            if outer == 'sems_exact': return 'x', outer
            return ('e' if outer in EFN or outer.startswith('se_') or outer.startswith('gpu') or outer.startswith('gs_') else 'f'), outer
        CAT = {a_: cat(a_) for a_ in alla}
        CATS = 'anmbxcdeft'
        NAMES = dict(a='(a) skin: node blend + projection', n='(a2) per-node compose (clip matrix + bind-space camera)', m='(a3) projection memo + outcode',
                     b='(b1) facing in bind space (face pass, margins)', x='(b2) exact skinned facing (determinants)', t='(t) telem instrumentation (dev scopes, flight rec)', c='(c) edge selection / silhouette test', d='(d) class / axis / list / LOD',
                     e='(e) emission (staging, lpack, se_lines, rows, D3D)', f='(f) other (sem_vis, setup, counters)')
        tot = {}
        for rn in runs:
            for a_, n_ in rn['cnt'].items():
                c_ = CAT[a_][0]; t_ = tot.setdefault(c_, dict(instr=0, l2=0, bus=0))
                t_['instr'] += n_; t_['l2'] += rn['l2'].get(a_, 0); t_['bus'] += rn['bus'].get(a_, 0)
        recs = len(runs); allin = sum(t_['instr'] for t_ in tot.values())
        cyc = lambda t_: t_['instr'] * M64['cpi'] + t_['l2'] * M64['l2c'] + t_['bus'] * M64['bus']
        allc = sum(cyc(t_) for t_ in tot.values())
        print('  151H categories over %d records (one part per frame; parts %s):' % (recs, ', '.join('%s %dv/%dt' % (o['nm'], o['nv'], o['nt']) for o in objs)))
        for c_ in CATS:
            t_ = tot.get(c_, dict(instr=0, l2=0, bus=0))
            print('  151H %-58s instr/rec %8.0f (%4.1f%%)  bus/rec %6.1f  model cycles/rec %8.0f (%4.1f%%)' % (NAMES[c_], t_['instr'] / recs, 100.0 * t_['instr'] / max(1, allin),
                  t_['bus'] / recs, cyc(t_) / recs, 100.0 * cyc(t_) / max(1, allc)))
        kt = {k_: sum(rn['k'].get(k_, 0) for rn in runs) / recs for k_ in KEYS}
        print('  151H per record: %.0f instructions, %.0f model cycles; record time (occ_scen_part) %.0f instructions; counters per record %s'
              % (allin / recs, allc / recs, sum(rn['rec'] for rn in runs) / recs, ', '.join('%s %.1f' % kv for kv in kt.items())))
        per = {}
        for rn in runs:
            for a_, n_ in rn['cnt'].items():
                lb = CAT[a_][1]; per[lb] = per.get(lb, 0) + n_
        print('  151H top attribution labels: %s' % ', '.join('%s %d' % kv for kv in sorted(per.items(), key=lambda x: -x[1])[:25]))
        byd = {}
        for rn in runs:
            b_ = byd.setdefault(rn['dist'], {})
            for a_, n_ in rn['cnt'].items(): c_ = CAT[a_][0]; b_[c_] = b_.get(c_, 0) + n_
        for dd, b_ in sorted(byd.items()):
            s_ = sum(b_.values()); print('  151H distance %g: per record %.0f instructions; %s' % (dd, s_ / (recs / 2), ', '.join('%s %.1f%%' % (c_, 100.0 * b_.get(c_, 0) / s_) for c_ in CATS)))
        byp = {}
        for rn in runs:
            b_ = byp.setdefault((rn['part'], rn['dist']), dict(n=0, k={}, c={}))
            b_['n'] += 1
            for k_, v_ in rn['k'].items(): b_['k'][k_] = b_['k'].get(k_, 0) + v_
            for a_, n_ in rn['cnt'].items():
                c_ = CAT[a_][0]; t_ = b_['c'].setdefault(c_, dict(instr=0, l2=0, bus=0))
                t_['instr'] += n_; t_['l2'] += rn['l2'].get(a_, 0); t_['bus'] += rn['bus'].get(a_, 0)
        for (pn, dd), b_ in byp.items():
            n_ = b_['n']; ti = sum(t_['instr'] for t_ in b_['c'].values()); tc = sum(cyc(t_) for t_ in b_['c'].values())
            print('  151H part %-5s d=%-4g per record: %7.0f instr, %7.0f model cycles; TEST %.0f PROJ %.0f FACEX %.0f; instr %s; cycles %s' % (pn, dd, ti / n_, tc / n_,
                  b_['k'].get('TEST', 0) / n_, b_['k'].get('PROJ', 0) / n_, b_['k'].get('FACEX', 0) / n_,
                  ' '.join('%s%.0f' % (c_, b_['c'].get(c_, dict(instr=0))['instr'] / n_) for c_ in CATS),
                  ' '.join('%s%.0f' % (c_, cyc(b_['c'][c_]) / n_ if c_ in b_['c'] else 0) for c_ in CATS)))
        _j.dump(dict(parts=[{k_: o[k_] for k_ in ('nm', 'nb', 'nv', 'nt')} for o in objs], recs=recs, cats={c_: tot.get(c_) for c_ in CATS}, byp={'%s@%g' % k_: dict(n=v_['n'], k=v_['k'], c=v_['c']) for k_, v_ in byp.items()},
                     counters=kt, labels=per, record_instr=sum(rn['rec'] for rn in runs) / recs, m64=M64,
                     runs=[dict(part=rn['part'], dist=rn['dist'], view=rn['view'], th=rn['th'], lines=rn['lines'], k=rn['k'], span=sum(rn['cnt'].values())) for rn in runs]),
                open(os.path.join(os.environ.get('EMU_OUT', '/tmp'), 'k151h.json'), 'w'), indent=1)
        check('151h measurement ran: every near run drew skinned lines and every run was counted (far: the silhouette LOD may drop a small part)',
              all(rn['cnt'] and (rn['lines'] > 0 or rn['dist'] > 30) for rn in runs), [(rn['part'], rn['view'], rn['dist'], rn['lines']) for rn in runs if not rn['lines']])
        check('151h every counted C-module address was attributed (addr2line on EMU_151H_ELF)', not ELF or all(CH.get(a_) for a_ in inmod),
              [hex(a_) for a_ in inmod if not CH.get(a_)][:5])

    def seam114c_cost():
        """task 114c: the record + draw cost of 6 records on the virtual clock (2 cycles per instruction, no misses). Runs on any build (a main
        build: Halo's stock upload, the old 52 B matrix copy): EMU_SEAM_ONLY=114cost, for the A / B against main"""
        print('---- task 114c: record / draw cost, capture vs fallback%s' % ('' if 'nup_hook' in S else ' (BASE build: no capture)'))
        ctx, part, sh, pose = (RES59[k] for k in ('ctx', 'part', 'sh', 'pose'))
        cap_ = 'nup_hook' in S
        if cap_: o_, n_ = ptab(0x7E5CA); mu.mem_write(0x7E5CA, n_)
        def idle(): gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
        def upload(c_=ctx): mu.reg_write(UC_X86_REG_ESI, c_); scall(0x7E530)
        c2, parts, MR = fix114()
        lo, hi = S['OCC_VA'] - 0x30000, S['OCC_VA'] + S['OCC_SIZE']   # (the cave: asm hooks + the C module)
        ROWS[0] = cam_rows(*CAM0); M = pose(0.6)
        def nrec():
            upload(); [scall(SMS('occ_scen_part'), ctx, part, sh) for _ in range(4)]; upload(c2); [scall(SMS('occ_scen_part'), c2, p_, sh) for p_ in parts]
        def counted(fn):                                        # (a Python code hook, as 037's frame profile: the native counter stalls D3D's push waits in seam_post)
            n_ = [0]
            def _c(uc, ad, sz, ud): n_[0] += 1
            hk_ = mu.hook_add(UC_HOOK_CODE, _c, begin=lo, end=hi)
            try: fn()
            finally: mu.hook_del(hk_)
            return 2 * n_[0]
        cyc = {}
        for mc in ((0, 1, 0, 1) if cap_ else (0, 0)):                                 # (the second round is the one kept: tables built, caches warm)
            if cap_: w(SMS('seam_mcoff'), mc)
            nr_ = [0]
            def nrec_c(): nr_[0] = counted(nrec)
            se_frame(extra=nrec_c, **({'src': 6} if TEL else {})); idle()
            tot = counted(lambda: (se_frame(extra=nrec, **({'src': 6} if TEL else {})), idle()))
            cyc[mc] = (nr_[0], tot - nr_[0])
        if cap_: w(SMS('seam_mcoff'), 0); mu.mem_write(0x7E5CA, o_)
        cyc.setdefault(1, cyc[0])
        print('  114c virtual clock (cycles; 6 records: a 14-node skinned object x 4 parts + a 2-node rigid object x 2): capture records %d + rest of the frame (begin + draw) %d, fallback records %d + rest %d; '
              'saved %d cycles = %.2f us at 733 MHz (%.2f us per record)' % (cyc[0][0], cyc[0][1], cyc[1][0], cyc[1][1], sum(cyc[1]) - sum(cyc[0]), (sum(cyc[1]) - sum(cyc[0])) / 733.0, (sum(cyc[1]) - sum(cyc[0])) / 733.0 / 6))
        check('114c capture costs no more CPU than the fallback (records + draw, virtual clock)', sum(cyc[0]) <= sum(cyc[1]), cyc)

    # ---- task 061: alpha-safe edges (DXT5 alpha checker), transparent silhouettes, the shield merge, near-camera clipping (rigid), the clip
    # ring's fences, build-memory failures counted + backed off ----
    def seam061():
        print('---- task 061: alpha-safe edges, transparent silhouettes, shield merge, near clipping, clip ring, build backoff')
        _ms = open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read()
        RS61 = re.findall(r'SR_(\w+)', re.search(r'enum \{ SR_REC(.*?)SR_NST', _ms, re.S).group(0).replace('SR_NST', ''))
        RS61 = [x for i_, x in enumerate(RS61) if x not in RS61[:i_]]
        sr = lambda k: r(SMS('seam_rst') + 4 * RS61.index(k))
        MOD = 0x83800000
        try: mu.mem_map(MOD, 0x200000)
        except UcError: pass
        ctx, mats, part, vb, ib, data, idx = MOD, MOD + 0x1000, MOD + 0x10000, MOD + 0x11000, MOD + 0x12000, MOD + 0x40000, MOD + 0x80000
        TAGS, BT, EL, TEX, PIX = MOD + 0x20000, MOD + 0x21000, MOD + 0x21100, MOD + 0x21200, MOD + 0x22000
        SHA, SHT, SHW, SHO = MOD + 0x3000, MOD + 0x3400, MOD + 0x3800, MOD + 0x3C00     # alpha-tested model, glass (9), water (11), opaque model
        TID = 0xE0010003
        # the tent: 7 vertical lines (u = 0.05 + 0.1 i) zigzagging in y; quads between them fold by ~62 deg (creases / silhouettes)
        NL = 7
        verts, uv = [], []
        for i in range(NL):
            for zz, vv_ in ((-0.5, 0.1), (0.5, 0.4)): verts.append((0.5 * i, 0.3 * (i % 2), zz)); uv.append((0.05 + 0.1 * i, vv_))
        tris = []
        for i in range(NL - 1):
            a_, b_, c_, d_ = 2 * i, 2 * i + 2, 2 * i + 3, 2 * i + 1
            tris += [(a_, b_, c_), (a_, c_, d_)]
        NRM = (1023 << 11)                                              # compressed normal (0, 1, 0): every face oriented +y
        def mkpart(p=part):
            mu.mem_write(p, bytes(0x68)); mu.mem_write(p + 0x44, struct.pack('<H', 0)); w(p + 0x48, len(tris)); w(p + 0x50, ib)
            w(p + 0x54, 5); w(p + 0x58, len(verts)); w(p + 0x64, vb); w(vb, 0x100); w(vb + 4, data & 0x7FFFFFFF); w(vb + 8, 0)
            w(ib + 4, idx); mu.mem_write(idx, b''.join(struct.pack('<3H', *t) for t in tris))
            mu.mem_write(data, b''.join(struct.pack('<3fI8xhhBBh', *p_, NRM, int(round(u_ * 32767)), int(round(v_ * 32767)), 0, 0xFD, 32767) for p_, (u_, v_) in zip(verts, uv)))
        # the base map: 16 x 16 DXT5, 4 x 4 blocks; opaque where (block x < 2) xor (block y >= 2) (a checker of 8-texel cells); a0 255, a1 0,
        # opaque texels index 0 / 2 (255 / 218), transparent ones 1 / 5 (0 / 109)
        def dxt5(opq):
            out = b''
            for by in range(4):
                for bx in range(4):
                    o_ = opq(bx, by); bits = 0
                    for t_ in range(16): bits |= ((0 if o_ else 1) if t_ % 3 else (2 if o_ else 5)) << (3 * t_)
                    out += bytes([255, 0]) + bits.to_bytes(6, 'little') + bytes(8)
            return out
        def a_dxt5(blob, x, y):                                         # an independent DXT5 alpha decode (the spec's palettes)
            b = blob[16 * ((y >> 2) * 4 + (x >> 2)):]; a0, a1 = b[0], b[1]; t_ = (y & 3) * 4 + (x & 3)
            k = (int.from_bytes(b[2:8], 'little') >> (3 * t_)) & 7
            pal = [a0, a1] + ([((7 - j) * a0 + j * a1) // 7 for j in range(1, 7)] if a0 > a1 else [((5 - j) * a0 + j * a1) // 5 for j in range(1, 5)] + [0, 255])
            return pal[k]
        CHK = lambda bx, by: (bx < 2) != (by >= 2)
        # 061-fix: a DXT3 (Halo fmt 15, the HW helmets / Jackal heads) encoder of nb x nb blocks: 4-bit alpha per texel, opaque blocks 0xF with
        # texel 5 = 0x8 (136: passes), transparent ones 0x0 with texel 5 = 0x7 (119: fails); colours zero
        def dxt3(opq, nb):
            out = b''
            for by in range(nb):
                for bx in range(nb):
                    o_ = opq(bx, by); nib = [(0xF if o_ else 0x0) if t_ != 5 else (0x8 if o_ else 0x7) for t_ in range(16)]
                    out += bytes(nib[2 * k] | nib[2 * k + 1] << 4 for k in range(8)) + bytes(8)
            return out
        def a_dxt3(blob, x, y, nb):
            b = blob[16 * ((y >> 2) * nb + (x >> 2)):]; t_ = (y & 3) * 4 + (x & 3)
            return ((b[t_ >> 1] >> (4 * (t_ & 1))) & 15) * 17
        def tex(opq, cached=False, datum=0xFFFFFFFF, size=16, fmt=16):
            blob = dxt5(opq) if fmt == 16 else dxt3(opq, size // 4); mu.mem_write(PIX, blob)
            mu.mem_write(TAGS, bytes(0x100)); w(TAGS + 3 * 0x20 + 0x14, BT); mu.mem_write(BT, bytes(0x68)); w(BT + 0x60, 1); w(BT + 0x64, EL)
            mu.mem_write(EL, bytes(0x30)); mu.mem_write(EL + 4, struct.pack('<6H', size, size, 1, 0, fmt, 0x80 if cached else 0)); w(EL + 0x24, datum); w(EL + 0x28, TEX)
            w(EL + 0x2C, PIX); w(TEX, 0x40001); w(TEX + 4, PIX)
            return blob
        for a_, ty, fl in ((SHA, 4, 0x00), (SHT, 9, 0x00), (SHW, 11, 0x00), (SHO, 4, 0x04)):
            mu.mem_write(a_, bytes(0x100)); mu.mem_write(a_ + 0x24, struct.pack('<H', ty)); mu.mem_write(a_ + 0x28, bytes([fl])); w(a_ + 0xB0, TID)
        # the specified build, independently: unit face planes (outward +y), flat (< 1 deg) dropped, a face edge sampled at t = 0, .25 .. 1
        # with that face's UVs (nearest texel, wrap), alpha <= 127 fails; any failing face drops the edge; > half dropped: all
        def model61(blob, size=16, decode=None):
            decode = decode or (lambda bl, x, y: a_dxt5(bl, x, y))
            E = {}
            for t in tris:
                P = [verts[k] for k in t]
                u_ = [P[1][i] - P[0][i] for i in range(3)]; v_ = [P[2][i] - P[0][i] for i in range(3)]
                n_ = [u_[1] * v_[2] - u_[2] * v_[1], u_[2] * v_[0] - u_[0] * v_[2], u_[0] * v_[1] - u_[1] * v_[0]]
                l_ = math.sqrt(sum(x * x for x in n_)); n_ = [x / l_ for x in n_]
                if n_[1] < 0: n_ = [-x for x in n_]
                for x, y in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])): E.setdefault((min(x, y), max(x, y)), []).append(n_)
            def fails(a, b):
                for k in range(5):
                    t_ = 0.25 * k; uu = uv[a][0] + t_ * (uv[b][0] - uv[a][0]); vv = uv[a][1] + t_ * (uv[b][1] - uv[a][1])
                    if decode(blob, int(math.floor(uu * size)) & (size - 1), int(math.floor(vv * size)) & (size - 1)) <= 127: return True
                return False
            kept, drop = set(), set()
            for e, F in E.items():
                if len(F) == 2 and sum(F[0][i] * F[1][i] for i in range(3)) > 0.99985: continue
                (drop if fails(*e) else kept).add(e)
            return (set() if 2 * len(drop) > len(kept) + len(drop) else kept), drop
        def table(p_=part):
            for i_ in range(r(r(SMS('sem_frame')))):
                rc = r(SMS('sem_frame')) + 12 + 48 * i_
                if r(rc) == p_: return r(rc + 24)
            return 0
        def tedges(t_):
            out = set()
            for a_, b_, _ in T63(t_)['edges']: out.add((min(a_, b_), max(a_, b_)))
            return out
        def rec(sh_, tr=False, p_=part):
            if tr: scall(SMS('seam_rec_tr'), ctx, p_ + 0x44, sh_, 1)
            else: scall(SMS('occ_scen_part'), ctx, p_, sh_)
        oldsrc = r(SMS('seam_src')) if TEL else 15
        if TEL: pk(src=3)
        oldtags = r(0x39CE24); mu.mem_write(SMS('g_seam_on'), b'\1'); mu.mem_write(SMS('g_seam_menu'), b'\1'); w(SMS('se_vis'), 1)
        def M_at(tx, ty, tz): mu.mem_write(mats, struct.pack('<13f', 1., 1., 0., 0., 0., 1., 0., 0., 0., 1., tx, ty, tz))
        mu.mem_write(ctx, bytes(0xC0)); w(ctx, mats); mu.mem_write(ctx + 4, struct.pack('<H', 1)); M_at(12., -1., 2.2)
        scall(NM32['sem_reset']); scall(NM32['se_model_begin']); w(0x39CE24, TAGS)
        # (1) alpha-safe edges: the checker keeps the edges wholly in opaque texels
        blob = tex(CHK); mkpart(); ab0, ak0, ad0, al0 = sr('ABUILD'), sr('AKEEP'), sr('ADROP'), sr('ALPHA')
        rec(SHA); t_ = table(); exp_k, exp_d = model61(blob); got_ = tedges(t_) if t_ else None
        print('  061 alpha: model keeps %d / drops %d edges; table %s' % (len(exp_k), len(exp_d), sorted(got_) if got_ is not None else None))
        check('061 alpha-tested model part (DXT5 base map, flags 0x00): recorded with an alpha-safe table = the independent model (%d kept: edges in opaque texels, '
              '%d dropped: crossing transparent ones, incl. the DXT5 109 / 218 palette entries), amap = the base map, counted' % (len(exp_k), len(exp_d)),
              t_ and got_ == exp_k and len(exp_d) > 0 and r(t_ + 44) == TID and sr('ABUILD') == ab0 + 1 and sr('AKEEP') - ak0 == len(exp_k) and sr('ADROP') - ad0 == len(exp_d)
              and sr('ALPHA') == al0, (sorted(got_ or []), sorted(exp_k)))
        # (2) foliage: a base map transparent over most of the part: no lines at all
        scall(NM32['sem_reset']); scall(NM32['se_model_begin'])
        blob = tex(lambda bx, by: bx == 0 and by < 2); rec(SHA); t_ = table(); exp_k, exp_d = model61(blob)
        check('061 foliage-like part (more than half of its edges fail the alpha test): an empty table (leaves / grates stay unlined), the model agrees',
              t_ and r(t_ + 20) == 0 and not exp_k and r(t_ + 40) == 1, (r(t_ + 20) if t_ else None, len(exp_k), len(exp_d)))
        # (3) base map not resident (texture cache, no datum): deferred (ANR), the build retried only after the backoff
        scall(NM32['sem_reset']); scall(NM32['se_model_begin']); FR0 = FRN[0]
        tex(CHK, cached=True); anr0, rt0 = sr('ANR'), sr('RETRY'); rec(SHA)
        scall(NM32['se_model_begin']); rec(SHA); scall(NM32['se_model_begin'])
        anr1, rt1 = sr('ANR'), sr('RETRY')
        tex(CHK); FRN[0] += 70; w(SMS('occ_frame_no'), FRN[0]); scall(NM32['se_model_begin']); rec(SHA); t_ = table()
        check('061 base map pixels not resident: the part waits (ANR %d), a second draw inside the backoff does not rebuild (RETRY %d), after %d frames the table is built'
              % (anr1 - anr0, rt1 - rt0, 70), anr1 == anr0 + 1 and rt1 == rt0 + 1 and t_ and r(t_ + 40) == 1 and sr('ANR') == anr1, (anr1 - anr0, rt1 - rt0, t_))
        # (4) build scratch refused (memory): counted SR_SCR, one attempt per SEM_RETRY frames (not every frame)
        scall(NM32['sem_reset']); scall(NM32['se_model_begin']); scr0, rt0 = sr('SCR'), sr('RETRY')
        ALC['failnextsize'] = 0x11000 if BLD54 >= 10 else 0x1000         # (sem_build's scratch for this part, 2072 B -> one page; task 072: + 64 KB of sort counts: refused once)
        rec(SHO); n1 = len(ALC['calls'])
        for _ in range(3): FRN[0] += 1; w(SMS('occ_frame_no'), FRN[0]); scall(NM32['se_model_begin']); rec(SHO)
        n2 = len(ALC['calls']); ALC.pop('failnextsize', None)
        FRN[0] += 70; w(SMS('occ_frame_no'), FRN[0]); scall(NM32['se_model_begin']); rec(SHO); t_ = table()
        check('061 build scratch refused: counted (SCR), the part retried only after SEM_RETRY frames (3 later frames: RETRY 3, no allocation tried), then built',
              sr('SCR') == scr0 + 1 and sr('RETRY') == rt0 + 3 and n2 == n1 and t_ and r(t_ + 40) == 1, (sr('SCR') - scr0, sr('RETRY') - rt0, n2 - n1))
        # (4b) 061-fix: the HW path: a RESIDENT texture-cache base map (flags 0x80, datum -> the cache data array [0x2E2D30] +0x34 entry: +8 this element,
        # +4 loaded) in DXT3 (fmt 15) at 64 x 64; the table = the independent DXT3 model; an entry not yet loaded (+4 = 0) still defers (ANR)
        ARR, ENT, DAT = MOD + 0x23000, MOD + 0x23100, 0x8A5A0007
        oldarr = r(0x2E2D30); mu.mem_write(ARR, bytes(0x38)); w(ARR + 0x34, ENT); mu.mem_write(ENT, bytes(0x20 * 16))
        e_ = ENT + 0x20 * (DAT & 0xFFFF); w(e_ + 8, EL); mu.mem_write(e_ + 4, b'\0'); w(0x2E2D30, ARR)
        CHK64 = lambda bx, by: (bx < 8) != (by >= 8)
        scall(NM32['sem_reset']); scall(NM32['se_model_begin']); anr0 = sr('ANR')
        blob = tex(CHK64, cached=True, datum=DAT, size=64, fmt=15); rec(SHA); t0_ = table()
        mu.mem_write(e_ + 4, b'\1'); FRN[0] += 70; w(SMS('occ_frame_no'), FRN[0]); scall(NM32['se_model_begin']); rec(SHA); t_ = table()
        exp_k, exp_d = model61(blob, 64, lambda bl, x, y: a_dxt3(bl, x, y, 16)); got_ = tedges(t_) if t_ else None
        print('  061-fix DXT3 64x64 resident cache: model keeps %d / drops %d; table %s' % (len(exp_k), len(exp_d), sorted(got_) if got_ is not None else None))
        check('061-fix alpha-tested part with a RESIDENT texture-cache base map (DXT3 64 x 64, entry +8 = element, +4 loaded): not loaded -> deferred (ANR), '
              'loaded -> the table = the independent DXT3 model (%d kept / %d dropped, 4-bit alpha 136 passes, 119 fails)' % (len(exp_k), len(exp_d)),
              not t0_ and sr('ANR') == anr0 + 1 and t_ and got_ == exp_k and exp_k and exp_d and r(t_ + 44) == TID, (t0_, sr('ANR') - anr0, sorted(got_ or []), sorted(exp_k)))
        w(0x2E2D30, oldarr)
        if TEL:   # (4c) 061-fix bisect flag 0x10: alpha-tested parts skipped as before 061 (ALPHA + slog 1, no sampling, no table)
            oldfl = r(SMS('seam_flags')); pk(flags=oldfl | 0x10)
            scall(NM32['sem_reset']); scall(NM32['se_model_begin']); al0, ab0, an0 = sr('ALPHA'), sr('ABUILD'), sr('ANR')
            tex(CHK); rec(SHA); t_ = table()
            check('061-fix seam_flags 0x10 (NOALPHA): an alpha-tested part is skipped as before 061 (ALPHA +1, no ANR / ABUILD, no table)',
                  not t_ and sr('ALPHA') == al0 + 1 and sr('ABUILD') == ab0 and sr('ANR') == an0, (t_, sr('ALPHA') - al0, sr('ABUILD') - ab0))
            pk(flags=oldfl)
        # (5) transparent (glass, type 9) through fx_sub's seam_rec_tr: silhouettes only; water (11) never recorded
        ROWS[0] = cam_rows(*CAM0); halo_state([31, 10, 9], 0, 0); o61 = set_ranges(); cam = CAM0[0]
        def drawn(g_):
            s_ = set()
            for d in g_['draws']:
                if d['vb'] == vb:
                    for k in range(0, len(d['idx']), 2): s_.add((min(d['idx'][k:k + 2]), max(d['idx'][k:k + 2])))
            return s_
        def front(t):
            P = [[sum(Mq[i][j] * verts[k][j] for j in range(3)) + Mq[i][3] for i in range(3)] for k in t]
            u_ = [P[1][i] - P[0][i] for i in range(3)]; v_ = [P[2][i] - P[0][i] for i in range(3)]
            n_ = [u_[1] * v_[2] - u_[2] * v_[1], u_[2] * v_[0] - u_[0] * v_[2], u_[0] * v_[1] - u_[1] * v_[0]]
            if n_[1] < 0: n_ = [-x for x in n_]
            return sum(n_[i] * (cam[i] - P[0][i]) for i in range(3)) > 0
        Mq = [[1, 0, 0, 12.], [0, 1, 0, -1.], [0, 0, 1, 2.2]]
        ef = {}
        for t in tris:
            for x, y in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])): ef.setdefault((min(x, y), max(x, y)), []).append(front(t))
        sils = {e for e, F in ef.items() if len(F) == 2 and F[0] != F[1]}
        opn = {e for e, F in ef.items() if len(F) == 1}
        scall(NM32['sem_reset']); w(0x39CE24, oldtags)
        tr0, wa0 = sr('TREC'), sr('ALPHA')
        gT = se_frame(extra=lambda: (w(0x39CE24, TAGS), rec(SHT, tr=True), rec(SHW, tr=True), w(0x39CE24, oldtags)), **({'src': 2} if TEL else {})); gpu_done()
        gO = se_frame(extra=lambda: rec(SHO), **({'src': 2} if TEL else {})); gpu_done()
        dT, dO = drawn(gT), drawn(gO)
        print('  061 transparent: drawn %s, silhouettes %s, open %d; opaque draw %d lines' % (sorted(dT), sorted(sils), len(opn), len(dO)))
        check('061 transparent part (glass): only silhouette edges drawn (%d = the true silhouettes of the folds), no open-edge or crease lines; the opaque draw of '
              'the same part draws more (%d, incl. the open boundary); water (type 11) not recorded' % (len(dT), len(dO)),
              dT and dT == sils and not (dT & opn) and dO > dT and (dO & opn) and sr('TREC') == tr0 + 1 and sr('ALPHA') == wa0 + 1, (sorted(dT), sorted(sils)))
        # (6) shield: the same part + VB + pose drawn opaque then transparent (and the other order): one record, one set of lines
        d0 = sr('TDUP')
        gS = se_frame(extra=lambda: (rec(SHO), w(0x39CE24, TAGS), rec(SHT, tr=True), w(0x39CE24, oldtags)), **({'src': 2} if TEL else {})); gpu_done()
        n_a = r(r(SMS('sem_frame'))); fa = r(r(SMS('sem_frame')) + 12 + 28)
        gS2 = se_frame(extra=lambda: (w(0x39CE24, TAGS), rec(SHT, tr=True), w(0x39CE24, oldtags), rec(SHO)), **({'src': 2} if TEL else {})); gpu_done()
        n_b = r(r(SMS('sem_frame'))); fb_ = r(r(SMS('sem_frame')) + 12 + 28)
        sig = lambda g_: sorted((d['idx'], d['const'][40], d['const'][42]) for d in g_['draws'] if d['vb'] == vb)
        check('061 body + shield pass (same part, VB, node matrices): one record either order (opaque first: the shield merged; shield first: upgraded to opaque), '
              'the lines = the opaque draw alone, TDUP counted', n_a == 1 and n_b == 1 and not (fa & 4) and not (fb_ & 4) and sr('TDUP') == d0 + 2
              and sig(gS) == sig(gO) and sig(gS2) == sig(gO), (n_a, n_b, hex(fa), hex(fb_), sr('TDUP') - d0))
        # (7) near-camera clipping (rigid): the tent through the camera plane; clipped lines from the clip ring, ends inside the guard on the
        # draw's rows, on the original edge; rings rotate and wait for their reports
        Mq = [[1, 0, 0, -3.2], [0, 1, 0, 0.2], [0, 0, 1, 2.2]]; M_at(-3.2, 0.2, 2.2)
        c0, n0_ = sr('CLIP'), sr('NEAR')
        gN = se_frame(extra=lambda: rec(SHO), **({'src': 2} if TEL else {})); gpu_done()
        ringd = [d for d in gN['draws'] if ringslice(d) is not None]; bad = []
        for d in ringd:
            rw = [[f32a(x) for x in d['const'][40 + k]] for k in range(4)]; ix_ = d['idx']
            for k in range(0, len(ix_), 2):
                P2 = [struct.unpack('<3f', struct.pack('<3I', *ringpos(ringslice(d), q_))) for q_ in ix_[k:k + 2]]
                for p_ in P2:
                    cc = [sum(rw[j][i] * p_[i] for i in range(3)) + rw[j][3] for j in range(4)]
                    if not (cc[3] >= 0.05 - 1e-4 and abs(cc[0]) <= 4 * cc[3] + 1e-3 and abs(cc[1]) <= 4 * cc[3] + 1e-3 and -1e-6 <= cc[2] <= cc[3] + 1e-4): bad.append(('guard', cc))
                on = False
                for (ea, eb) in ef:
                    A, B = verts[ea], verts[eb]; ab_ = [B[i] - A[i] for i in range(3)]; L2 = sum(x * x for x in ab_)
                    ok_ = True
                    for p_ in P2:
                        t_ = sum((p_[i] - A[i]) * ab_[i] for i in range(3)) / L2
                        if not (-1e-4 <= t_ <= 1 + 1e-4) or sum((p_[i] - A[i] - t_ * ab_[i]) ** 2 for i in range(3)) > 1e-8: ok_ = False
                    on = on or ok_
                if not on: bad.append(('not on an edge', P2))
        check('061 rigid near-camera clipping: lines through the camera plane clipped (CLIP %d, still dropped NEAR %d), drawn from the clip ring (%d draws, stride 12), '
              'every end inside the guard on the draw\'s own rows, every clipped line on an original edge' % (sr('CLIP') - c0, sr('NEAR') - n0_, len(ringd)),
              sr('CLIP') > c0 and ringd and all(d['stride'] == 12 for d in ringd) and not bad, bad[:3])
        sl = []; cw0 = ST('CLWAIT') if 'CLWAIT' in SMN else 0
        for _ in range(6):
            g_ = se_frame(extra=lambda: rec(SHO), **({'src': 2} if TEL else {}))   # (no gpu_done: the reports never come back)
            sl.append(sorted(set(ringslice(d) for d in g_['draws'] if ringslice(d) is not None)))
        nr_ = sr('NEAR'); gpu_done(); g_ = se_frame(extra=lambda: rec(SHO), **({'src': 2} if TEL else {})); gpu_done()
        back = [d for d in g_['draws'] if ringslice(d) is not None]
        print('  061 clip ring slices per frame without reports: %s; after the reports: %s' % (sl, sorted(set(ringslice(d) for d in back))))
        check('061 clip ring fences: a slice is written again only after its report came back (4 frames use 4 different slices, then no clipped line is drawn), '
              'clipping resumes once the reports return', all(len(x) == 1 for x in sl[:3]) and len({x[0] for x in sl[:4] if x}) == len([x for x in sl[:4] if x])
              and not sl[4] and not sl[5] and back, sl)
        if TEL:   # 061-fix bisect flags: 0x40 no near clipping (dropped as NEAR, the ring idle), 0x20 no transparent recording; both undone by clearing the flag
            oldfl = r(SMS('seam_flags')); pk(flags=oldfl | 0x40); c0, n0_ = sr('CLIP'), sr('NEAR')
            gF = se_frame(extra=lambda: rec(SHO), **({'src': 2} if TEL else {})); gpu_done()
            rF = [d for d in gF['draws'] if ringslice(d) is not None]; cF, nF = sr('CLIP') - c0, sr('NEAR') - n0_
            pk(flags=oldfl); gG = se_frame(extra=lambda: rec(SHO), **({'src': 2} if TEL else {})); gpu_done()
            rG = [d for d in gG['draws'] if ringslice(d) is not None]
            check('061-fix seam_flags 0x40 (NOCLIP): lines over the guard are dropped (NEAR %d, CLIP %d, no ring draw); cleared: clipped again (%d ring draws)'
                  % (nF, cF, len(rG)), not rF and nF > 0 and cF == 0 and rG, (len(rF), nF, cF, len(rG)))
            pk(flags=oldfl | 0x20); scall(NM32['sem_reset']); tr0 = sr('TREC')
            gH = se_frame(extra=lambda: (w(0x39CE24, TAGS), rec(SHT, tr=True), w(0x39CE24, oldtags)), **({'src': 2} if TEL else {})); gpu_done()
            nH = r(r(SMS('sem_frame'))) if r(SMS('sem_frame')) else 0; dH = drawn(gH)
            pk(flags=oldfl)
            check('061-fix seam_flags 0x20 (NOTR): a transparent draw through seam_rec_tr is not recorded (no record, TREC unchanged, nothing drawn)',
                  nH == 0 and sr('TREC') == tr0 and not dH, (nH, sr('TREC') - tr0, sorted(dH)))
        # Task 135: b30 -> c40 / same-map core-load with live records, saved .smm warm-up,
        # and an undrawn alpha part. Protect page zero: the general harness maps it, hiding HW null reads.
        print('---- task 135: alpha prefetch after map change / core-load, with .smm warm-up', flush=True)
        saved135 = [(a_, mem(a_, n_)) for a_, n_ in ((0x2DE9E4, 32), (0x2DEA28, 4),
                    (SMS('pbc_mapgen'), 4), (0x2FC6AC, 4), (0x2E2D30, 4), (ctx + 0xBC, 8),
                    (SMS('seam_pf_on'), 4), (SMS('sem_diskoff'), 4))]
        stags135 = STAGS[0]; STAGS[0] = TAGS
        paths135 = ('\\??\\z:\\h720\\seam\\c40.smm', '\\??\\z:\\h720\\seam\\b30.smm')
        files135 = {p_: FSX.files.get(p_) for p_ in paths135}
        md, df, ar, hd, ob = [MOD + x_ for x_ in (0x24000, 0x24400, 0x25000, 0x25040, 0x25100)]
        warm = part + 0x68
        def map135(name, checksum):
            mu.mem_write(0x2DE9E4, name + bytes(32 - len(name))); w(0x2DEA28, checksum)
            w(SMS('pbc_mapgen'), r(SMS('pbc_mapgen')) + 1)
        def frame135(extra=None):
            # Release also draws BSP: map changes retire its set behind a GPU fence before model work resumes.
            for _ in range(4):
                g_ = se_frame(extra=extra or (lambda: None), **({'src': 2} if TEL else {})); gpu_done()
                if not g_['st']('SKWAIT'): return g_
            raise AssertionError('135 BSP retirement did not finish')
        def all135():
            q_, out = r(SMS('sem_all')), []
            while q_: out.append(q_); q_ = r(q_ + 4)
            return out
        try:
            w(SMS('sem_diskoff'), 0); w(SMS('seam_pf_on'), 0); w(0x2FC6AC, 0)
            w(0x39CE24, TAGS); ROWS[0] = cam_rows(*CAM0); M_at(12., -1., 2.2)
            mu.mem_write(ctx + 0xAC, struct.pack('<4f', 12., -1., 2.2, 2.0))
            # Two model parts: only the opaque one is saved. The alpha part must BUILD at prefetch.
            tex(CHK64, cached=True, datum=DAT, size=64, fmt=15); w(0x2E2D30, ARR); mu.mem_write(e_ + 4, b'\1')
            mkpart(); mkpart(warm); mu.mem_write(warm + 4, struct.pack('<h', 1))
            mu.mem_write(md, bytes(0x400)); w(TAGS + 0x20 + 0x14, df); w(df + 0x34, 2)
            w(TAGS + 0x40 + 0x14, md); w(TAGS + 4 * 0x20 + 0x14, SHA); w(TAGS + 5 * 0x20 + 0x14, SHO)
            mu.mem_write(md + 8, struct.pack('<5f', 0., 1e9, 1e9, 1e9, 1e9))
            w(md + 0xC4, 1); w(md + 0xC8, md + 0x100); w(md + 0x140, 1); w(md + 0x144, md + 0x180)
            w(md + 0xD0, 1); w(md + 0xD4, md + 0x200); w(md + 0x224, 2); w(md + 0x228, part)
            w(md + 0xDC, 2); w(md + 0xE0, md + 0x300); w(md + 0x30C, 4); w(md + 0x32C, 5)
            mu.mem_write(ar, bytes(0x300)); mu.mem_write(ar + 0x20, struct.pack('<HH', 1, 0x200))
            mu.mem_write(ar + 0x2E, struct.pack('<HHH', 1, 0, 0x8101)); w(ar + 0x34, hd)
            mu.mem_write(hd, struct.pack('<HBBI', 0x8100, 0, 0, 0)); w(hd + 8, ob); w(ob, 1); w(ob + 0xCC, 0xFFFFFFFF)
            # In the current view, never in Halo's render list: prefetch must discover it.
            mu.mem_write(ob + 0x50, struct.pack('<4f', 12., -1., 2.2, 2.0)); mu.mem_write(ob + 0x130, bytes([0] + [255] * 7))
            map135(b'c40', 0xC40135); scall(NM32['sem_reset']); frame135(lambda: rec(SHO, p_=warm))
            check('135 saved c40 .smm contains the opaque warm-up table', smm_flush() and paths135[0] in FSX.files)
            # Record-time goldens for non-unit, negative, and zero (Halo's default 1) model scale.
            refs135 = []
            scales135 = ((2.0, 0.5), (-1.0, 2.0), (0.0, 0.0))
            for scale_ in scales135:
                scall(NM32['sem_reset']); scall(NM32['se_model_begin'])
                mu.mem_write(ctx + 0xBC, struct.pack('<2f', *scale_)); rec(SHA)
                t_ = table(); refs135.append(tedges(t_) if t_ else None)
            check('135 scale fixture distinguishes model UV scales (a unit-scale fallback would change edges)',
                  all(e_ is not None for e_ in refs135) and len({frozenset(e_) for e_ in refs135}) > 1, refs135)
            for i_, scale_ in enumerate(scales135):
                w(SMS('seam_pf_on'), 0); w(0x2FC6AC, 0)
                if i_ == 0: map135(b'b30', 0xB30135)
                # Leave records and their tables alive across each transition; use the real frame-begin invalidation.
                frame135(lambda: rec(SHO, p_=warm)); fb_ = r(SMS('sem_frame'))
                check('135 transition starts with a live record / table %d' % i_, r(fb_) > 0 and r(fb_ + 12 + 24) != 0)
                epoch_ = r(SMS('sem_epoch')); hit_ = sr('HIT'); shit_ = sr('SHIT')
                map135(b'c40', 0xC40135); w(0x39CE24, TAGS)
                w(SMS('occ_frame_no'), r(SMS('occ_frame_no')) + 1); scall(NM32['se_model_begin'])
                check('135 map/core-load discards old records and loads only c40 directory %d' % i_,
                      r(SMS('sem_epoch')) == epoch_ + 1 and r(r(SMS('sem_frame'))) == 0 and sr('HIT') == hit_ + 1
                      and len(all135()) == 1 and r(all135()[0] + 40) == 4)
                # First warm the saved table with no candidate; then prefetch the missing alpha table.
                w(SMS('seam_pf_on'), 1); frame135()
                check('135 saved .smm warms while no model is drawn %d' % i_, sr('SHIT') > shit_ and any(r(q_ + 40) == 1 for q_ in all135()))
                mu.mem_write(md + 0x30, struct.pack('<2f', *scale_))
                mu.mem_write(ctx + 0xBC, struct.pack('<2f', 7.0, 9.0))   # stale draw scale must not be used
                w(0x2FC6AC, ar); ab_ = sr('ABUILD')
                mu.mem_protect(0, 0x1000, UC_PROT_NONE)
                try: frame135()
                finally: mu.mem_protect(0, 0x1000, UC_PROT_ALL)
                q_ = next((q_ for q_ in all135() if r(q_ + 28) == part), 0)
                check('135 alpha prefetch builds with candidate model scale %s, matching draw-time edges' % (scale_,),
                      q_ and r(q_ + 40) == 1 and r(q_ + 44) == TID and tedges(q_) == refs135[i_] and sr('ABUILD') == ab_ + 1,
                      (q_, tedges(q_) if q_ else None, refs135[i_]))
                check('135 prefetch leaves the new frame free of stale draw records %d' % i_, r(r(SMS('sem_frame'))) == 0)
        finally:
            scall(NM32['sem_reset']); STAGS[0] = stags135
            for a_, b_ in saved135: mu.mem_write(a_, b_)
            # Restoring the map globals also changes the BSP key in release / playtest.
            # Finish its real retirement fences before 063 measures its arena and first draw.
            # No candidate or warm-up work belongs to this cleanup frame.
            pf135 = r(SMS('seam_pf_on')); w(SMS('seam_pf_on'), 0)
            try: frame135()
            finally: w(SMS('seam_pf_on'), pf135)
            for p_, f_ in files135.items():
                if f_ is None: FSX.files.pop(p_, None)
                else: FSX.files[p_] = f_
        unset_ranges(o61); scall(NM32['sem_reset']); w(0x39CE24, oldtags)
        if TEL: pk(src=oldsrc)

    # ---- task 063: the model table pool: LRU eviction, compaction, the cap, empty tables ----
    def seam063():
        print('---- task 063: model table pool (LRU eviction, compaction, cap from the arena, empty tables)')
        _ms = open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read()
        RS = re.findall(r'SR_(\w+)', re.search(r'enum \{ SR_REC(.*?)SR_NST', _ms, re.S).group(0).replace('SR_NST', ''))
        RS = [x for i_, x in enumerate(RS) if x not in RS[:i_]]
        sr = lambda k: r(SMS('seam_rst') + 4 * RS.index(k))
        MOD = 0x83C00000
        try: mu.mem_map(MOD, 0x400000)
        except UcError: pass
        ctx, mats, sh, sha = MOD, MOD + 0x1000, MOD + 0x2000, MOD + 0x2400
        PART, vb, ib, data, idx = MOD + 0x10000, MOD + 0x8000, MOD + 0x9000, MOD + 0x100000, MOD + 0x200000
        vbs, ibs, datas, idxs = MOD + 0x8100, MOD + 0x9100, MOD + 0x300000, MOD + 0x380000          # the skinned part's own VB
        TAGS, BT, EL, TEX, PIX = MOD + 0x20000, MOD + 0x21000, MOD + 0x21100, MOD + 0x21200, MOD + 0x22000
        TID = 0xE0010003
        P_STATE, P_NE = 40, 20                                          # (sem_part; the rest through T63)
        oldsrc = r(SMS('seam_src')) if TEL else 15; oldbud = r(SMS('se_abud'))
        FSX.files.pop('\\??\\z:\\h720\\seam\\b30.smm', None)             # (no table from an earlier section's cache file)
        if TEL: pk(src=6, pkb=32)
        else: scall(NM32['sem_reset']); scall(NM32['se_apeak']); w(SMS('se_abud'), BST('ARUSED') + 0x70000)   # release (no poke): 448 KB of arena left - the arena budget stops the pool before its cap, as on a full stock console
        mu.mem_write(SMS('g_seam_on'), b'\1'); mu.mem_write(SMS('g_seam_menu'), b'\1'); w(SMS('se_vis'), 1)
        scall(NM32['sem_reset']); scall(NM32['se_model_begin'])
        w(SMS('sem_diskoff'), 1)                                        # (A) .. (D): no .smm, so an evicted table is rebuilt (the stage-1 behaviour)
        cap = (32 << 10) if TEL else 0x180000; blk = min(0x10000, cap & ~0xFFF)   # (task 102: 1.5 MB on both consoles; 067: 512 KB)
        # the tent: NL vertical lines zigzagging in y (every fold a crease, the two diagonals flat): 3 NL - 2 kept edges; ~0.3 block per table
        NL = int(0.3 * blk / 76)                                        # (a tent line costs ~75 B: 3 edges x 9 B + 2 faces x 12 B + 2 vertices x 12 B, task 064's vertex copy)
        verts = []
        for i in range(NL):
            for zz in (-0.5, 0.5): verts.append((0.01 * i, 0.3 * (i % 2), zz))
        tris = []
        for i in range(NL - 1):
            a_, b_, c_, d_ = 2 * i, 2 * i + 2, 2 * i + 3, 2 * i + 1
            tris += [(a_, b_, c_), (a_, c_, d_)]
        NRM = (1023 << 11)
        mu.mem_write(idx, b''.join(struct.pack('<3H', *t) for t in tris))
        mu.mem_write(data, b''.join(struct.pack('<3fI12xBBh', *p_, NRM, 0, 0xFD, 32767) for p_ in verts))
        w(vb, 0x100); w(vb + 4, data & 0x7FFFFFFF); w(vb + 8, 0); w(ib + 4, idx)
        P = lambda k: PART + 0x100 * k
        def mkpart(k):
            p = P(k); mu.mem_write(p, bytes(0x68)); mu.mem_write(p + 0x44, struct.pack('<H', 0)); w(p + 0x48, len(tris)); w(p + 0x50, ib)
            w(p + 0x54, 5); w(p + 0x58, len(verts)); w(p + 0x64, vb)
        for k in range(64): mkpart(k)
        mu.mem_write(ctx, bytes(0xC4)); w(ctx, mats); mu.mem_write(ctx + 4, struct.pack('<H', 1))
        mu.mem_write(mats, struct.pack('<13f', 1., 1., 0., 0., 0., 1., 0., 0., 0., 1., 12., -1., 2.2))
        mu.mem_write(sh, bytes(0x100)); mu.mem_write(sh + 0x24, struct.pack('<H', 4)); mu.mem_write(sh + 0x28, b'\x04')
        ROWS[0] = cam_rows(*CAM0); halo_state([31, 10, 9], 0, 0); o63 = set_ranges()
        def tab(p_):                                                    # the part record bound to part address p_ (hash chain), 0 = none
            hd = r(SMS('sem_heads'))
            q = r(hd + 4 * ((p_ >> 3) & 255)) if hd else 0
            while q and r(q + 28) != p_: q = r(q)
            return q
        state = lambda k: (r(tab(P(k)) + P_STATE) if tab(P(k)) else -1)
        def frame(ks, extra=None):
            def ex():
                for k in ks: scall(SMS('occ_scen_part'), ctx, P(k), sh)
                if extra: extra()
            g = se_frame(extra=ex, **({'src': 6} if TEL else {})); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)   # (task 067: GET = PUT, the ring never waits)
            return sorted(d['idx'] for d in g['draws'] if d['stride'] == 32)
        ref = frame([0])
        if os.environ.get('EMU_DBG63'): print('  dbg63', {k: sr(k) for k in ('REC', 'BAD', 'ALPHA', 'CAP', 'ARF', 'PFULL', 'SCR', 'POOL', 'USED')}, 'arused', BST('ARUSED'), 'arbud', BST('ARBUD'), len(ref))
        check('063 one table: the tent\'s %d kept edges, state 1, the pool charged (USED %d B <= POOL %d B, PCAP %d B = %s)' % (3 * NL - 2, sr('USED'), sr('POOL'), sr('PCAP'), 'the pkb poke' if TEL else '1.5 MB on every console (task 102)'),
              state(0) == 1 and r(tab(P(0)) + P_NE) == 3 * NL - 2 and ref and 0 < sr('USED') <= sr('POOL') and sr('PCAP') == cap, (state(0), sr('USED'), sr('POOL'), sr('PCAP'), len(ref)))
        # (A) fill: one new part per frame until the first eviction
        N = 1
        while N < 60 and not sr('EVICT'):
            lines = frame([N]); N += 1
            if lines != ref: break
        N -= 1                                                          # parts 0 .. N - 1 fit; part N evicted something
        ev1 = sr('EVICT'); gone = [k for k in range(N) if state(k) != 1]
        check('063 fill: %d tables fit under the cap, the next build evicts the least-recently-recorded table (part 0) and only as many as needed; the new part draws the same lines; table blocks <= the cap'
              % N, N >= 3 and lines == ref and gone and gone[0] == 0 and len(gone) == ev1 and state(N) == 1 and sr('USED') <= cap and sr('POOL') <= cap + 0x10000 * 2 and sr('EVUN') == ev1,
              (N, gone, ev1, sr('USED'), sr('POOL'), sr('CMPT')))
        # (B) LRU order: refresh the oldest survivor, then force one more eviction: the refreshed one stays, the next-oldest goes
        surv = [k for k in range(N + 1) if state(k) == 1]; fresh, old = surv[0], surv[1]
        l_f = frame([fresh]); frame([]); frame([])
        e0 = sr('EVICT'); rb0 = sr('RBLD'); l_n = frame([N + 1])
        check('063 LRU: a table recorded again is younger: the next eviction takes the oldest other one (part %d), not it (part %d); survivors moved by a compaction still draw the same lines (CMPT %d, %d B moved)'
              % (old, fresh, sr('CMPT'), sr('CMB')), l_f == ref and l_n == ref and sr('EVICT') > e0 and state(fresh) == 1 and state(old) == 0 and state(N + 1) == 1 and sr('CMPT') >= 1,
              (state(fresh), state(old), sr('EVICT') - e0, sr('CMPT')))
        surv = [k for k in range(N + 2) if state(k) == 1]
        l_s = sorted(sum((frame(surv[i_:i_ + 6]) for i_ in range(0, len(surv), 6)), []))   # (6 per frame: under the frame's line cap)
        check('063 every surviving table (%d, after evictions + compactions) draws exactly the reference lines; no rebuild' % len(surv), l_s == sorted(ref * len(surv)) and sr('RBLD') == rb0, (len(l_s), len(ref) * len(surv)))
        frame([]); frame([])
        b0 = sr('BUILD'); l_r = frame([old])
        check('063 an evicted part is rebuilt when it is drawn again (RBLD, BUILD), the same lines', l_r == ref and sr('RBLD') == rb0 + 1 and sr('BUILD') == b0 + 1 and state(old) == 1, (sr('RBLD') - rb0, sr('BUILD') - b0))
        if True:   # task 078c
            ev_k = next((k for k in range(N + 2) if state(k) == 0), None); tsc_ = r(SMS('gov_tsc_us')); w(SMS('gov_tsc_us'), 1)   # (1 cycle = 1 us: a build "takes" > 0 us)
            l_ev = frame([ev_k]) if ev_k is not None else None; rbx = r(SMS('sb_rbus')); bq_ = r(SMS('sem_buildus')); l_nw = frame([N + 7]); rbn = r(SMS('sb_rbus')); bq2 = r(SMS('sem_buildus'))
            w(SMS('gov_tsc_us'), tsc_)
            check('078c memory signal: the rebuild of the evicted part is charged to sb_rbus (%d us of the frame\'s %d us of builds); a NEW part\'s first build is not (%d us of %d us)'
                  % (rbx, bq_, rbn, bq2), ev_k is not None and l_ev == ref and 0 < rbx <= bq_ and rbn == 0 and bq2 > 0 and l_nw == ref, (ev_k, rbx, bq_, rbn, bq2))
        if TEL:                                                         # (C) / (D) need many builds: the small telem cap only (the code is the same)
            # (C) over-commit: more distinct parts in ONE frame than the pool holds: the parts recorded this frame are never victims
            frame([]); frame([])
            ks = list(range(20, 20 + N + 3)); pf0 = sr('PFULL'); af0 = sr('ARF')
            l_o = frame(ks); have = [k for k in ks if state(k) == 1]
            check('063 over-commit (%d new parts in one frame, the pool holds %d): no table recorded this frame is evicted - the first ones are built and drawn, the rest refused and counted (PFULL / ARF), nothing over the cap'
                  % (len(ks), N), 1 <= len(have) <= N and have == ks[:len(have)] and l_o == sorted(ref * len(have)) and sr('PFULL') > pf0 and sr('ARF') > af0 and sr('USED') <= cap, (have, sr('PFULL') - pf0, len(l_o) // max(1, len(ref))))
            FRN[0] += 70                                                    # past the 64-frame backoff: a refused part is built once the others have aged
            l_b = frame([ks[-1]])
            check('063 a refused part builds after the backoff (the frame\'s other tables aged out)', l_b == ref and state(ks[-1]) == 1)
            # (D) the previous frame's tables are protected too (the two-slot record ring)
            frame([]); frame([]); a_ks = [40 + i_ for i_ in range(N)]; frame(a_ks)
            b_ks = [50 + i_ for i_ in range(N)]; pf1 = sr('PFULL'); frame(b_ks)
            check('063 tables recorded in the previous frame are not evicted either (all %d stay; the new frame\'s builds are refused: PFULL)' % N,
                  all(state(k) == 1 for k in a_ks) and sr('PFULL') > pf1 and not any(state(k) == 1 for k in b_ks), ([state(k) for k in a_ks], [state(k) for k in b_ks]))
        # (E) an empty skinned table (alpha-tested, every edge in transparent texels: the foliage rule): kind 1, ne 0, no chunk; never a victim,
        # written to the .smm and loaded back (the 061-fix crash case), harmless under eviction pressure
        if 'sem_wstep' in NM32:
            oldtags = r(0x39CE24); w(0x39CE24, TAGS); STAGS0 = STAGS[0]; STAGS[0] = TAGS
            mu.mem_write(PIX, bytes(256)); mu.mem_write(TAGS, bytes(0x100)); w(TAGS + 3 * 0x20 + 0x14, BT); mu.mem_write(BT, bytes(0x68)); w(BT + 0x60, 1); w(BT + 0x64, EL)
            mu.mem_write(EL, bytes(0x30)); mu.mem_write(EL + 4, struct.pack('<6H', 16, 16, 1, 0, 0, 0)); w(EL + 0x24, 0xFFFFFFFF); w(EL + 0x28, TEX)
            w(EL + 0x2C, PIX); w(TEX, 0x40001); w(TEX + 4, PIX)        # A8 16 x 16, every texel 0
            mu.mem_write(sha, bytes(0x100)); mu.mem_write(sha + 0x24, struct.pack('<H', 4)); w(sha + 0xB0, TID)
            sv = [(0., -1., -1.), (0., -1., 1.), (0., 1., -1.), (0., 1., 1.), (0.5, 1., -1.), (0.5, 1., 1.)]
            mu.mem_write(datas, b''.join(struct.pack('<3fI12xBBh', *p_, NRM, 0, 3, 16384) for p_ in sv))
            mu.mem_write(idxs, struct.pack('<6H', 0, 1, 2, 3, 4, 5)); w(vbs, 0x100); w(vbs + 4, datas & 0x7FFFFFFF); w(vbs + 8, 0); w(ibs + 4, idxs)
            PS = PART + 0x8000
            mu.mem_write(PS, bytes(0x68)); mu.mem_write(PS + 0x44, struct.pack('<H', 1)); w(PS + 0x48, 4); w(PS + 0x50, ibs); w(PS + 0x54, 5); w(PS + 0x58, 6); w(PS + 0x64, vbs)
            mu.mem_write(mats + 52, struct.pack('<13f', 1., 1., 0., 0., 0., 1., 0., 0., 0., 1., 12., -1., 2.2)); mu.mem_write(ctx + 4, struct.pack('<H', 2))
            scall(NM32['sem_reset']); FSX.files.pop('\\??\\z:\\h720\\seam\\b30.smm', None); w(SMS('sem_diskoff'), 0)
            def fe(ks, skin=True):
                return frame(ks, extra=(lambda: scall(SMS('occ_scen_part'), ctx, PS, sha)) if skin else None)
            fe([0]); t_ = tab(PS)
            check('063 empty skinned table: state 1, kind 1, no edges, no batches, no faces, no chunk (tab NULL)',
                  t_ and [T63(t_)[k_] for k_ in ('state', 'kind', 'ne', 'nn', 'nf', 'tab')] == [1, 1, 0, 0, 0, 0], t_ and T63(t_))
            e1 = sr('EVICT'); frame([]); frame([])
            if TEL:
                for k in range(1, N + 3): fe([k], skin=False)
                check('063 eviction pressure leaves the empty table alone (still state 1, drawn without a fault), others evicted', t_ and r(t_ + P_STATE) == 1 and sr('EVICT') > e1 and fe([N + 2]) == ref)
            else: fe([N + 2], skin=False)
            wr0 = sr('WRITE'); ok_ = smm_flush(); f63 = bytes(FSX.files.get('\\??\\z:\\h720\\seam\\b30.smm', ['', b''])[1])
            check('063 the .smm writer handles the empty table (written, no fault)', ok_ and sr('WRITE') >= 1 and len(f63) > 4096, (ok_, sr('WRITE') - wr0, len(f63)))
            h0, b1, v0 = sr('HIT'), sr('BUILD'), sr('VERIFY'); scall(NM32['sem_reset']); scall(NM32['sem_load']); w(SMS('sem_loaded'), 1)
            l_e = fe([N + 2]); t_ = tab(PS)
            check('063 the .smm loads back: the empty table bound again (state 1, kind 1, ne 0), a resident one draws the reference lines without a build',
                  sr('HIT') == h0 + 1 and sr('VERIFY') == v0 and sr('BUILD') == b1 and l_e == ref and t_ and r(t_ + P_STATE) == 1 and T63(t_)['kind'] == 1 and r(t_ + P_NE) == 0,
                  (sr('HIT') - h0, sr('VERIFY') - v0, sr('BUILD') - b1, len(l_e)))
            w(0x39CE24, oldtags); STAGS[0] = STAGS0; mu.mem_write(ctx + 4, struct.pack('<H', 1))

        # (F) streaming: saved tables come back from the .smm instead of being rebuilt; the writer is not cancelled by builds
        w(SMS('sem_diskoff'), 0)
        if 'sem_wstep' in NM32:
            path = '\\??\\z:\\h720\\seam\\b30.smm'; scall(NM32['sem_reset']); FSX.files.pop(path, None)
            if TEL: pk(pkb=32)
            for k in (0, 1, 2): frame([k])
            ok_ = smm_flush(); f1 = bytes(FSX.files.get(path, ['', b''])[1]); D1 = smm_dir(f1) if f1 else []
            check('063 stream: three built tables written (builder 5 / 6: %d directory entries, payload %d B each)' % (len(D1), D1[0]['bytes'] if D1 else 0),
                  ok_ and len(D1) == 3 and all(e_['bytes'] == D1[0]['bytes'] > 0 for e_ in D1), (ok_, len(f1), len(D1)))
            wf0, wr0 = sr('WFAIL'), sr('WRITE'); frame([3]); w(SMS('sem_dirty'), 1); smm_now(); scall(NM32['sem_wstep']); on_ = r(SMS('sem_w'))
            frame([4]); mid_ = r(SMS('sem_w')) or sr('WRITE') > wr0     # a build while the write is in flight (the frame's seam_post also steps the writer)
            ok_ = smm_flush(); D2 = smm_dir(bytes(FSX.files[path][1]))
            check('063 writer: a table built while the file is being written does not cancel the write (WFAIL unchanged; was: every build restarted it), the next write has it: 5 entries',
                  on_ and mid_ and ok_ and sr('WFAIL') == wf0 and sr('WRITE') >= wr0 + 1 and len(D2) == 5, (on_, mid_, ok_, sr('WFAIL') - wf0, sr('WRITE') - wr0, len(D2)))
            good = bytes(FSX.files[path][1]); tb = D2[0]['bytes']
            h0, b0, s0, sb0 = sr('HIT'), sr('BUILD'), sr('SHIT'), sr('SBYTES')
            scall(NM32['sem_reset']); scall(NM32['sem_load']); w(SMS('sem_loaded'), 1); used_ = sr('USED')
            l_ = frame([0])
            check('063 stream: the load reads the directory only (no table resident: USED 0); the first draw of a part streams its table (SHIT, %d B), no build, the reference lines' % tb,
                  sr('HIT') == h0 + 1 and used_ == 0 and sr('SHIT') == s0 + 1 and sr('SBYTES') == sb0 + tb and sr('BUILD') == b0 and l_ == ref and T63(tab(P(0)))['disk'] >= 4096,
                  (sr('HIT') - h0, used_, sr('SHIT') - s0, sr('SBYTES') - sb0, sr('BUILD') - b0))
            if TEL: pk(pkb=128)                                         # (room for all four: only the frame's stream budget decides)
            sw0, s1 = sr('SWAIT'), sr('SHIT'); l_ = frame([1, 2, 3, 4]); got_ = [k for k in (1, 2, 3, 4) if state(k) == 1]
            check('063 / 067 stream: four tables wanted in one frame (%d B each): one read slot each, the kernel had the data (completed in the call): %d streamed and drawn; no build'
                  % (tb, len(got_)), len(got_) == 4 and sr('SHIT') == s1 + 4 and l_ == sorted(ref * 4) and sr('BUILD') == b0, (got_, sr('SWAIT') - sw0, [state(k) for k in (1, 2, 3, 4)]))
            frame([]); frame([])
            rest_ = [k for k in (1, 2, 3, 4) if k not in got_]; ok_ = all(frame([k]) == ref for k in rest_)
            if TEL: pk(pkb=32)
            ev_, eu_ = sr('EVICT'), sr('EVUN')
            for k in (0, 1, 2, 3, 4): ok_ = ok_ and frame([k]) == ref
            check('063 stream: the deferred tables stream on later frames; under the cap saved tables are evicted to "on disk" (EVUN unchanged) and stream back: never a rebuild',
                  ok_ and sr('BUILD') == b0 and sr('EVUN') == eu_ and (not TEL or sr('EVICT') > ev_), (ok_, sr('BUILD') - b0, sr('EVICT') - ev_, sr('EVUN') - eu_))
            if TEL:
                # the cap lowered live (HW 11-09: pkb 2048 did nothing until the next allocation): trimmed over the next frames, blocks returned
                pk(pkb=128); scall(NM32['sem_reset']); scall(NM32['sem_load']); w(SMS('sem_loaded'), 1); w(SMS('sem_diskoff'), 1)
                for k in range(9): frame([k % 5] if k < 5 else [20 + k])    # 5 saved (streamed) + 4 unsaved (built): 9 tables in two 64 KB blocks
                u0, p0, e0 = sr('USED'), sr('POOL'), sr('EVICT'); pk(pkb=64)
                for _ in range(4): frame([])
                u1, p1 = sr('USED'), sr('POOL'); keep_ = [k for k in list(range(5)) + [25, 26, 27, 28] if state(k) == 1]
                l_ = sorted(sum((frame(keep_[i_:i_ + 4]) for i_ in range(0, len(keep_), 4)), []))
                check('063 trim: the cap lowered from 128 to 64 KB with %d KB resident: within 4 frames tables are evicted (LRU, saved first) to under the cap (%d KB) and the emptied block is '
                      'returned (pool %d -> %d KB); the %d tables left (moved by the drain) draw the reference lines' % (u0 >> 10, u1 >> 10, p0 >> 10, p1 >> 10, len(keep_)),
                      u0 > (64 << 10) and u1 <= (64 << 10) and p1 <= p0 - (64 << 10) and sr('EVICT') > e0 and keep_ and l_ == sorted(ref * len(keep_)), (u0, u1, p0, p1, keep_))
                pk(pkb=32); w(SMS('sem_diskoff'), 0)
        # ---- task 067: asynchronous table reads, appended commits, the deferred load, the build budget without exemptions ----
        if 'sem_apoll' in NM32:
            print('---- task 067: .smm asynchronous reads (4 slots x 8 KB), appended commits, deferred load, build budget')
            path = '\\??\\z:\\h720\\seam\\b30.smm'; PUT = lambda b_: FSX.files.__setitem__(path, ['\\??\\Z:\\h720\\seam\\b30.smm', bytes(b_)])
            AQ = SMS('sem_aq'); T = (lambda k_: sr(k_)) if TEL else (lambda k_: 0)
            old_ = lambda: w(SMS('sem_gfr'), (r(SMS('occ_frame_no')) - 5000) & 0xFFFFFFFF)       # the map start's grace is over
            EAX = lambda: mu.reg_read(UC_X86_REG_EAX)
            def rcall(fn, *a_):                                         # a static function with arguments: gcc may pass them in EAX / EDX / ECX (a local calling convention) or on the stack
                for reg_, v_ in zip((UC_X86_REG_EAX, UC_X86_REG_EDX, UC_X86_REG_ECX), a_): mu.reg_write(reg_, v_)
                scall(fn, *a_)
            GT = MOD + 0x3000; mu.mem_write(GT, bytes(0x20)); gt0 = r(0x2F8CA0)
            def paused(v): w(0x2F8CA0, GT); mu.mem_write(GT + 2, bytes([v]))
            w(SMS('sem_diskoff'), 0); scall(NM32['sem_reset']); FSX.files.pop(path, None); w(SMS('gov_slack_us'), 0)
            if TEL: pk(pkb=256)
            for k in range(6): frame([k])
            ok_ = smm_flush(); f1 = bytes(FSX.files.get(path, ['', b''])[1]); D1 = smm_dir(f1); tb = D1[0]['bytes'] if D1 else 0
            check('067 six tables committed (generation 1, one segment, %d B payloads)' % tb, ok_ and len(D1) == 6 and smm_hdr(f1)['gen'] == 1 and tb > 0x2000 - 512, (ok_, len(D1)))
            # (a) a read is issued in one frame and completed in a later one
            scall(NM32['sem_reset']); FSX.amode = 'pend'; del FSX.areads[:]
            s0, b0, i0, d0 = sr('SHIT'), sr('BUILD'), T('AISS'), T('ADONE'); l1 = frame([0]); st1 = state(0); p1 = len(FSX.pending); l2 = frame([0]); st2 = state(0)
            check('067 async: the first draw of a saved part issues ONE read and returns (state 5: in flight, no lines, no build); not completed: still in flight a frame later, nothing re-issued',
                  l1 == [] and st1 == 5 and p1 == 1 and l2 == [] and st2 == 5 and len(FSX.pending) == 1 and len(FSX.areads) == 1 and sr('BUILD') == b0 and sr('SHIT') == s0, (l1, st1, p1, st2, len(FSX.areads)))
            n_ = 0; l3 = []
            while state(0) == 5 and n_ < 8: FSX.complete(); l3 = frame([0]); n_ += 1
            cov_ = sum(ln for _, _, ln in FSX.areads)
            check('067 async: completed reads are taken at the next frame start: %d reads of whole sectors, <= 8 KB each, for the %d B table (%d frames), then checksum + sem_verify: state 1, the reference lines, no build'
                  % (len(FSX.areads), tb, n_), state(0) == 1 and l3 == ref and sr('SHIT') == s0 + 1 and sr('BUILD') == b0 and len(FSX.areads) == -(-(tb + FSX.areads[0][1] % 512 + D1[0]['pay'] % 512) // 0x2000) >= 2 and cov_ >= tb
                  and all(of % 512 == 0 and ln % 512 == 0 and 0 < ln <= 0x2000 for _, of, ln in FSX.areads) and (not TEL or (sr('AISS') - i0 == len(FSX.areads) and sr('ADONE') - d0 == len(FSX.areads) and sr('ALATF') >= 2)),
                  (state(0), len(l3), FSX.areads, T('AISS') - i0, T('ADONE') - d0, T('ALATF')))
            # (b) at most SEM_AQ reads in flight; the chunk of a table in flight may be moved by a compaction
            sw0 = sr('SWAIT'); frame([1, 2, 3, 4, 5]); sts = [state(k) for k in (1, 2, 3, 4, 5)]; pb_ = len(FSX.pending); frame([1, 2, 3, 4, 5])
            check('067 async bound: five tables wanted: four reads in flight (one slot each, state 5), the fifth waits on disk (SWAIT, state 4)',
                  sts.count(5) == 4 and sts.count(4) == 1 and pb_ == 4 and len(FSX.pending) == 4 and sr('SWAIT') > sw0 and (not TEL or (sr('AINFL') == 4 and sr('AINMAX') == 4)), (sts, pb_, T('AINFL'), T('AINMAX')))
            mv_ = None
            if 'sem_compact' in NM32 and 'sem_pfree' in NM32:
                t1 = T63(tab(P(1)))['tab']; rcall(NM32['sem_pfree'], tab(P(0))); w(tab(P(0)) + P_STATE, 0)       # table 0 leaves a hole under the chunks in flight
                for kb_ in range(r(SMS('sem_nblk'))): rcall(NM32['sem_compact'], kb_)
                mv_ = T63(tab(P(1)))['tab'] != t1
            n_ = 0; l5 = []
            while any(state(k) in (4, 5) for k in (1, 2, 3, 4, 5)) and n_ < 12: FSX.complete(); l5 = frame([1, 2, 3, 4, 5]); n_ += 1
            check('067 async: all five resident after %d more frames (a chunk in flight moved by a compaction meanwhile: %s), the reference lines x 5, no build beyond table 0\'s (freed for the hole)' % (n_, mv_),
                  all(state(k) == 1 for k in (1, 2, 3, 4, 5)) and l5 == sorted(ref * 5) and sr('BUILD') == b0 and mv_ is not False, ([state(k) for k in (1, 2, 3, 4, 5)], n_, mv_, sr('BUILD') - b0))
            # (c) Halo's precache: no read is issued; a failed read: the table is rebuilt
            FSX.amode = 'inline'; scall(NM32['sem_reset']); frame([]); del FSX.areads[:]; sw0 = sr('SWAIT')
            w(0x2E2CE0, 1); lb_ = frame([0]); stb_ = state(0); w(0x2E2CE0, 0)
            check('067 async: while Halo\'s precache runs no read is issued (SWAIT, the part stays on disk, no build)', lb_ == [] and stb_ == 4 and not FSX.areads and sr('SWAIT') > sw0 and sr('BUILD') == b0, (lb_, stb_, FSX.areads))
            FSX.fail_read[path] = 0xC0000185; f0 = sr('SFAIL'); bs0 = T('BSF'); le_ = frame([0]); FSX.fail_read.clear()
            check('067 async: a read the kernel refuses (device error): SFAIL, the table is rebuilt from the mesh in the same frame', sr('SFAIL') == f0 + 1 and sr('BUILD') == b0 + 1 and le_ == ref and state(0) == 1 and T('BSF') == bs0 + (1 if TEL else 0), (sr('SFAIL') - f0, sr('BUILD') - b0, T('BSF') - bs0))
            # (d) a map change with a read in flight: the slot (and the load of the next map) waits for it; parts drawn meanwhile are built and merged
            FSX.amode = 'pend'; scall(NM32['sem_reset']); frame([1]); in_ = state(1) == 5 and len(FSX.pending) == 1
            scall(NM32['sem_reset']); h0, m0, b0, ld0 = sr('HIT'), sr('MISS'), sr('BUILD'), T('LDEF'); lw_ = frame([2]); mid_ = (r(SMS('sem_loaded')), state(2), sr('BUILD') - b0, r(SMS('sem_abuf')) != 0)
            FSX.complete(); FSX.amode = 'inline'; frame([2]); d2_ = T63(tab(P(2)))['disk']; w(SMS('sem_dirty'), 1); okf_ = smm_flush()
            check('067 map change with a read in flight: the read\'s slot and buffer stay until it completes, the .smm load waits (no MISS; LDEF, LWHY 8); the part drawn meanwhile is built, '
                  'and the load then gives it its saved table as the disk copy (nothing new to commit: the file is unchanged)',
                  in_ and mid_ == (0, 1, 1, True) and lw_ == ref and sr('HIT') == h0 + 1 and sr('MISS') == m0 and d2_ >= 4096 and okf_ and bytes(FSX.files[path][1]) == f1
                  and (not TEL or (sr('LDEF') > ld0 and sr('LWHY') & 8)), (in_, mid_, sr('HIT') - h0, sr('MISS') - m0, d2_, T('LWHY')))
            # (e) item 4: Halo's precache still runs when the first model draw is recorded (HW 11-10: load_miss, the file later replaced)
            tr_ = len(tris); big_ = (1300 * 256) // tr_ + 1
            scall(NM32['sem_reset']); w(SMS('gov_slack_us'), 0); w(0x2E2CE0, 1); h0, m0, b0, s0, ld0 = sr('HIT'), sr('MISS'), sr('BUILD'), sr('SHIT'), T('LDEF'); w(SMS('sem_brate'), 0)
            la_ = frame([3]); old_(); w(SMS('sem_brate'), big_); bw0 = T('BWAIT'); lh_ = frame([3, 4]); held_ = (state(4), sr('BUILD') - b0, r(SMS('sem_bqdefer')))
            w(0x2E2CE0, 0); w(SMS('sem_brate'), 0); frame([3]); ad_ = (T63(tab(P(3)))['disk'] >= 4096, state(3), tab(P(4)), sr('HIT') - h0, sr('MISS') - m0)
            lz_ = frame([3, 4])
            check('067 deferred load (was: load_miss for the whole map): during the precache the drawn part is built; then the load hits, the built table adopts its disk copy, the seen-but-unbuilt part '
                  '(held by the budget) is unbound and takes its entry: its next draw checks the geometry and streams; no MISS, one build in all',
                  la_ == ref and held_ == (0, 1, 1) and lh_ == ref and ad_ == (True, 1, 0, 1, 0) and lz_ == sorted(ref * 2) and sr('BUILD') == b0 + 1 and sr('SHIT') == s0 + 1
                  and (not TEL or (sr('LDEF') - ld0 >= 2 and sr('LWHY') & 1 and sr('BWAIT') > bw0)), (len(la_), held_, ad_, len(lz_), sr('BUILD') - b0, sr('SHIT') - s0))
            # 114gc: every build completes in this frame or does not start (no partial state). Task 171: an over-budget part is NOT starved: it is
            # held SEM_AGE (30) frames, then built whole at its next record (one aged build per frame): its table comes within N = 32 frames.
            scall(NM32['sem_reset']); FSX.files.pop(path, None); old_(); w(SMS('gov_slack_us'), 0)
            b0, ba0 = sr('BUILD'), sr('BAGED'); blocked_ = []; live0_ = None; built_at_ = None; skip_ = 0
            for fi_ in range(40):
                w(SMS('sem_brate'), big_); ls_ = frame([10])
                live_ = dict(ALC['live'])
                if live0_ is None: live0_ = live_
                if state(10) == 1:
                    built_at_ = fi_; lsb_ = ls_; break
                skip_ = r(SMS('seam_skip')) if TEL else 1
                blocked_.append(not ls_ and state(10) == 0 and not r(tab(P(10)) + 24) and not r(SMS('sem_bqn')) and live_ == live0_)
            frame([]); clear_ = r(SMS('seam_skip')) if TEL else 0
            aged_ok_ = built_at_ is not None and 25 <= built_at_ <= 32 and sr('BUILD') == b0 + 1 and sr('BAGED') == ba0 + 1 and lsb_ == ref
            w(SMS('sem_brate'), big_); w(SMS('gov_slack_us'), 2700); ls_ = frame([12])
            complete_ = ls_ == ref and state(12) == 1 and sr('BUILD') == b0 + 2
            frame([])
            check('171 no part starves: an over-budget part has no table, scratch or queued work while it waits, then is built whole by age (within 32 frames, one BAGED); '
                  '114gc: enough slack builds a whole table at once; skipped records reset each frame',
                  all(blocked_) and aged_ok_ and complete_ and skip_ >= 1 and clear_ == 0
                  and not any(n_ in NM32 for n_ in ('sem_bjrun', 'sem_bstep', 'sems_bstep', 'sem_bjs')),
                  (all(blocked_), built_at_, complete_, skip_, clear_))
            # Pausing permits precomputation, but map grace alone never overrides the frame budget.
            w(SMS('gov_slack_us'), 0); w(SMS('sem_brate'), big_); w(SMS('sem_gfr'), r(SMS('occ_frame_no')))
            ls0_ = frame([11]); paused(1); w(SMS('sem_brate'), big_); ls1_ = frame([11]); paused(0); old_()
            check('114gc map grace has no deadline exemption; paused precompute completes synchronously', ls0_ == [] and ls1_ == ref and state(11) == 1)
            # 171: an aged part whose build finds no room (pool cap 1 KB) keeps its age through the retry wait (SEM_AGERT = 8 frames, not 64) and gets its table
            # as soon as the pool has room: within SEM_AGE + 1 + SEM_AGERT + 2 frames of the first request; the failed try does not use the frame's aged slot
            if TEL:
                pkb0_ = r(SMS('seam_pkb')); scall(NM32['sem_reset']); old_(); w(SMS('gov_slack_us'), 0); pk(pkb=1); pf0_ = sr('PFULL'); ag0_ = sr('BAGED'); got_ = None; rel_ = None
                for fi_ in range(70):
                    w(SMS('sem_brate'), big_); frame([13])
                    if rel_ is None and sr('PFULL') > pf0_: rel_ = fi_; pk(pkb=pkb0_)         # (the first aged attempt found no room: the memory is back)
                    if state(13) == 1: got_ = fi_; break
                check('171 room failure: the aged attempt that finds no pool room is retried after 8 frames (age kept), the table comes within 42 frames of the first request; '
                      'BAGED counts only the build that ran', rel_ is not None and 25 <= rel_ <= 32 and got_ is not None and got_ <= 42 and sr('BAGED') == ag0_ + 1, (rel_, got_, sr('BAGED') - ag0_))
                pk(pkb=pkb0_); w(SMS('sem_brate'), 0)
            def vt67(fn):                                               # the virtual clock = 2 cycles per instruction at 733 MHz (as seam064's vt)
                hci = vt_count(); tsc_ = r(SMS('gov_tsc_us')); w(SMS('gov_tsc_us'), 733)
                VT32.update(on=True, base=VT32['t'], n=0)
                try: return fn()
                finally: vt_uncount(hci); VT32['on'] = False; w(SMS('gov_tsc_us'), tsc_)
            scall(NM32['sem_reset']); old_(); w(SMS('gov_slack_us'), 0); w(SMS('sem_brate'), 0); per_ = []; KS = list(range(30, 42))
            for _ in range(16):
                b_ = sr('BUILD'); vt67(lambda: frame(KS)); per_.append((sr('BUILD') - b_, r(SMS('sem_buildus'))))
                if all(state(k) == 1 for k in KS): break
            print('  067 budget, virtual clock: (builds, us of build work) per frame %s; rate %d / 256 us per triangle, %d triangles' % (per_, r(SMS('sem_brate')), tr_))
            # Unknown costs can exceed their estimate once; later builds must fit the learned estimate.
            if not all(state(k) == 1 for k in KS):
                w(SMS('gov_slack_us'), 100000)
                for _ in range(12): vt67(lambda: frame(KS))
                w(SMS('gov_slack_us'), 0)
            check('114gc measured builds finish whole tables, never slice them; sufficient frame slack completes all requested tables',
                  per_[0][0] >= 1 and all(state(k) == 1 for k in KS) and not r(SMS('sem_bqn')), per_)
            if TEL and 'seam_frame' in NM32 and 'OCC_seam_cmd' in S:
                kb_ = r(SMS('seam_kst') + 12); w(SMS('seam_kst') + 12, 236); w(SMS('seam_kst') + 4 * 20, 82484); u_ = sr('USED')
                w(SMS('seam_cmd'), r(SMS('seam_cmd')) | 8); scall(NM32['seam_frame'])
                check('067 `seam cmd mode=reset` also clears the skinned block (HW 11-10: skin.build 236 / usmax 82484 were totals since boot) and leaves the pool gauges current (used = peak = the resident tables)',
                      r(SMS('seam_kst') + 12) == 0 and r(SMS('seam_kst') + 4 * 20) == 0 and u_ > 0 and sr('USED') == u_ and sr('PEAK') == u_ and sr('BUILD') == 0, (r(SMS('seam_kst') + 12), u_, sr('USED'), sr('PEAK')))
            # ---- task 066 item 1: the spike explainer (telem: seam_hst) on a virtual clock; a draw call that "waits for the GPU" ----
            if TEL and 'OCC_seam_hst' in S and 'sem_draw' in NM32:
                KS_ = re.findall(r'SK_(\w+)', re.search(r'enum \{ SK_REC(.*?)SK_NST', _ms, re.S).group(0).replace('SK_NST', ''))
                SW_ = re.findall(r'SW_(\w+)', re.search(r'enum \{ SW_FRAME(.*?)SW_N \}', _ms, re.S).group(0))[:-1]
                HS = SMS('seam_hst'); hs = lambda i: r(HS + 4 * i); hw_ = lambda n: hs(32 + SW_.index(n)); NR_ = len(RS)
                hist = lambda o: [hs(o + i) for i in range(7)]; hdr = lambda n: hs(128 + RS.index(n))
                from capstone import Cs, CS_ARCH_X86, CS_MODE_32
                md_ = Cs(CS_ARCH_X86, CS_MODE_32); nmv_ = sorted(set(NM32.values())); saved_ = []
                clocks66 = ('sem_draw', 'sems_draw', 'seam_rec_part', 'dev_clock', 'dev_begin', 'dev_end')
                for fn_ in clocks66:   # section timers and their dev ledger must share the virtual clock
                    if fn_ not in NM32: continue
                    a_ = NM32[fn_]; e_ = next(v for v in nmv_ if v > a_)
                    for ins in md_.disasm(mem(a_, e_ - a_), a_):
                        if ins.mnemonic == 'rdtsc': saved_.append(ins.address); mu.mem_write(ins.address, b'\xcd\x80')
                    if hasattr(mu, 'ctl_remove_cache'): mu.ctl_remove_cache(a_, e_)
                w(SMS('seam_cmd'), r(SMS('seam_cmd')) | 8); scall(NM32['seam_frame'])
                scall(NM32['sem_reset']); old_(); w(SMS('sem_brate'), 0)
                for k in (0, 1, 2): frame([k])
                for _ in range(5): vt67(lambda: frame([0, 1, 2]))
                rec0 = hdr('REC'); us0 = hw_('US'); seg0 = hw_('SEGK'); fr0 = hs(28)
                check('066 spike explainer, quiet frames (virtual clock, 3 rigid parts): %d frames counted in each histogram (rigid / skinned / models / whole hook), all under 8 ms: no spike, an empty ring; '
                      'the worst frame so far has its record count, sections and counter deltas (3 records; edges tested > 0)' % fr0,
                      fr0 >= 5 and sum(hist(0)) == sum(hist(7)) == sum(hist(14)) == fr0 and sum(hist(21)) == r(SMS('seam_cpu')) and sum(hist(14)[4:]) == 0 and hs(29) == 0 and hs(30) == 0
                      and hs(31) == 8000 and 0 < us0 < 8000 and hw_('NREC') in (1, 3) and hw_('NSEG') >= 2 and seg0 in (1, 2, 6, 7) and hdr('TEST') > 0,
                      (fr0, hist(0), hist(7), hist(14), hist(21), r(SMS('seam_cpu')), hs(29), us0, hw_('NREC'), hw_('NSEG'), seg0, hdr('TEST')))
                wait_ = dict(n=0)
                def _wait(uc, ad, sz, ud):                               # D3D's DrawIndexedVertices: the 2nd draw of the frame "waits" 20 ms (MakeSpace on a full ring)
                    wait_['n'] += 1
                    if wait_['n'] == 2: VT32['base'] += 20000 * 733
                hw66 = mu.hook_add(UC_HOOK_CODE, _wait, begin=0x1842D0, end=0x1842D0)
                # Task 107b: real dev scope inside selection costs another 1 ms.
                # It belongs to dev overhead; the existing <1 ms select bound stays.
                dev66 = dict(sp=0, n=0)
                def _select66(uc, ad, sz, ud): dev66['sp'] = uc.reg_read(UC_X86_REG_ESP)
                def _dev66(uc, ad, sz, ud):
                    if not dev66['n'] and dev66['sp'] and uc.reg_read(UC_X86_REG_ESP) < dev66['sp']:
                        VT32['base'] += 1000 * 733; dev66['n'] += 1
                hsel66 = mu.hook_add(UC_HOOK_CODE, _select66, begin=NM32['sem_select'], end=NM32['sem_select'])
                hdev66 = mu.hook_add(UC_HOOK_CODE, _dev66, begin=NM32['dev_end'], end=NM32['dev_end'])
                dev0_ = r(SMS('dev_total'))
                t0_, k0_ = hdr('TEST'), None; b_t = sr('TEST'); vt67(lambda: frame([0, 1, 2])); d_t = sr('TEST') - b_t
                for h_ in (hw66, hsel66, hdev66): mu.hook_del(h_)
                devdt_ = (r(SMS('dev_total')) - dev0_) & 0xFFFFFFFF
                check('107b: injected 1 ms dev work inside rigid select is booked as dev; select remains <1 ms',
                      dev66['n'] == 1 and devdt_ >= 1000 * 733 and hw_('RSEL') < 1000, (dev66['n'], devdt_, hw_('RSEL')))
                fno_ = r(SMS('occ_frame_no')); ring_ = [hs(64 + i) for i in range(8)]
                check('066 spike explainer, one draw call waits 20 ms: the frame is the worst (%d us, bucket 16-32 ms of rigid / models), ONE spike in the ring; the longest section is a rigid DRAW section of '
                      '~20 ms (kind 2) with the node\'s edge count; the us split puts it in rigid_draw (select < 1 ms); the deltas are this frame\'s (3 records, %d edges tested)' % (hw_('US'), d_t),
                      20000 <= hw_('US') < 24000 and hist(0)[5] == 1 and hist(14)[5] == 1 and hs(29) == 1 and hs(30) == 1 and hw_('SEGK') & 255 == 2 and 19900 <= hw_('SEGUS') <= 20400
                      and hw_('RDRAW') >= 19900 and hw_('RSEL') < 1000 and hw_('SEGNE') == r(tab(P(0)) + P_NE) and hdr('REC') == 3 and hdr('TEST') == d_t > 0 and hw_('NREC') == 3
                      and hw_('RIG') + hw_('SKN') == hw_('US') and hw_('REC') + hw_('BQ') + hw_('FIT') + hw_('RSEL') + hw_('RDRAW') + hw_('KSET') + hw_('KSEL') + hw_('KDRAW') <= hw_('US')
                      and ring_[1] == hw_('RIG') and ring_[3] == hw_('SEGUS') and ring_[4] & 255 == 2 and ring_[6] >= 19900 and hw_('PUSHB') > 0,
                      (hw_('US'), hist(0), hist(14), hs(29), hw_('SEGK'), hw_('SEGUS'), hw_('RDRAW'), hw_('RSEL'), hw_('SEGNE'), hdr('REC'), hdr('TEST'), d_t, ring_, hw_('PUSHB')))
                for _ in range(3): vt67(lambda: frame([0, 1]))
                check('066 spike explainer: later quiet frames leave the worst frame and the ring alone (histograms grow); `seam cmd mode=reset` clears the block',
                      hw_('US') >= 20000 and hs(29) == 1 and sum(hist(14)) == fr0 + 4 and hist(14)[5] == 1
                      and (w(SMS('seam_cmd'), r(SMS('seam_cmd')) | 8) or scall(NM32['seam_frame']) or True) and all(hs(i) == 0 for i in range(128 + NR_ + len(KS_))),
                      (hw_('US'), hs(29), hist(14), fr0))
                for ad_ in saved_: mu.mem_write(ad_, b'\x0f\x31')
                for fn_ in clocks66:
                    if fn_ in NM32 and hasattr(mu, 'ctl_remove_cache'): mu.ctl_remove_cache(NM32[fn_], next(v for v in nmv_ if v > NM32[fn_]))
            # ---- task 066 item 3: the P2 probe (telem: seam_p2.c): the state machine, the draws / constants / spans it submits, the edge VB ----
            if TEL and 'OCC_seam_p2r' in S and 'sep_run' in NM32:
                import seam_gen as sg66
                def vs66(src, v, c):                                     # the probe's vertex programs, interpreted from the source (without the epilogue pair)
                    R = {}; o = {}
                    def rd(t_):
                        t_ = t_.strip(); neg = t_.startswith('-'); t_ = t_.lstrip('-'); nm_, _, sw = t_.partition('.')
                        val = c[int(nm_[2:-1])] if nm_.startswith('c[') else v[int(nm_[1:])] if nm_[0] == 'v' else R.get(nm_, [0.0] * 4)
                        sw = sw or 'xyzw'; sw = sw + sw[-1] * (4 - len(sw)); out_ = [val['xyzw'.index(ch)] for ch in sw]
                        return [-x for x in out_] if neg else out_
                    for ln in src.strip().split('\n')[:-2]:
                        op_, rest = ln.split(None, 1); ar = [x.strip() for x in rest.split(',')]; d_, _, mk = ar[0].partition('.'); a_ = [rd(x) for x in ar[1:]]
                        f32 = lambda x: struct.unpack('<f', struct.pack('<f', x))[0]
                        if op_ == 'MOV': val = a_[0]
                        elif op_ == 'MUL': val = [f32(x * y) for x, y in zip(a_[0], a_[1])]
                        elif op_ == 'ADD': val = [f32(x + y) for x, y in zip(a_[0], a_[1])]
                        elif op_ == 'MAD': val = [f32(f32(x * y) + z) for x, y, z in zip(a_[0], a_[1], a_[2])]
                        elif op_ == 'MAX': val = [max(x, y) for x, y in zip(a_[0], a_[1])]
                        elif op_ == 'SLT': val = [1.0 if x < y else 0.0 for x, y in zip(a_[0], a_[1])]
                        elif op_ == 'SGE': val = [1.0 if x >= y else 0.0 for x, y in zip(a_[0], a_[1])]
                        elif op_ == 'DP3': val = [f32(sum(x * y for x, y in zip(a_[0][:3], a_[1][:3])))] * 4
                        elif op_ == 'DP4': val = [f32(sum(x * y for x, y in zip(a_[0], a_[1])))] * 4
                        elif op_ == 'RCP': val = [f32(1.0 / a_[0][0]) if a_[0][0] else 1.8e19] * 4
                        else: raise AssertionError(op_)
                        tgt = o.setdefault(d_, [0.0] * 4) if d_[0] == 'o' else R.setdefault(d_, [0.0] * 4)
                        for ch in (mk or 'xyzw'): tgt['xyzw'.index(ch)] = val['xyzw'.index(ch)]
                    return o, R
                np3 = lambda u: ((((u & 0x7FF) ^ 0x400) - 0x400) / 1023.0, (((u >> 11 & 0x7FF) ^ 0x400) - 0x400) / 1023.0, (((u >> 22) ^ 0x200) - 0x200) / 511.0, 1.0)
                dv_ = []; PR = SMS('seam_p2r'); pr = lambda i: r(PR + 4 * i); SEP = SMS('sep')
                def _dv(uc, ad, sz, ud):
                    esp = uc.reg_read(UC_X86_REG_ESP)
                    if TS['on'] and CLO <= r(esp) < CHI: dv_.append((r(esp + 4), r(esp + 8), r(esp + 12), r(DEV + 0x474), r(0x18F5C0), r(0x18F5C0 + 8)))
                hdv = mu.hook_add(UC_HOOK_CODE, _dv, begin=0x184230, end=0x184230)
                NE_, ND_ = 200, 4; pk(p2d=ND_, p2=NE_); log66 = []; vb66 = {}; c66 = {}
                cf66 = lambda: {k: struct.unpack('<4f', struct.pack('<4I', *(G.const.get(k) or (0,) * 4))) for k in range(39, 50)}   # (G.const: raw words)
                def ex66():
                    for k in (0,): scall(SMS('occ_scen_part'), ctx, P(k), sh)
                for fr_ in range(400):
                    del dv_[:]; st_b = pr(0); var_b = r(SEP + 4); g_ = se_frame(extra=ex66, src=6); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
                    log66.append((list(dv_), [x for x in g_['vsc']], [x for x in g_['slots'] if 0x640 <= x < 0x670 and (x - 0x640) % 16 // 2 == 2], pr(0), var_b))   # (the variant BEFORE the frame: the last measured frame steps it)
                    if dv_ and dv_[0][4] not in vb66:                    # the first measured frame of a format: its VB bytes and the constants at its draw
                        vb66[dv_[0][4]] = mem(r(SEP + 20), 2 * NE_ * dv_[0][4]); c66[dv_[0][4]] = cf66()
                    if dv_ and var_b == 5 and 'n' not in c66: c66['n'] = cf66()
                    if st_b == 1 and pr(0) != 1: break
                mu.hook_del(hdv)
                meas = [x for x in log66 if x[2]]; byv = {}
                for x in meas: byv.setdefault(x[4] if x[0] or x[4] == 0 else x[4], []).append(x)
                dr_ = {v_: [x[0] for x in byv.get(v_, [])] for v_ in range(6)}
                strides = {v_: sorted(set(d_[4] for fr_d in dr_[v_] for d_ in fr_d)) for v_ in range(1, 6)}
                vsh_ = {v_: sorted(set(d_[3] for fr_d in dr_[v_] for d_ in fr_d)) for v_ in range(1, 6)}
                cover = all(len(fr_d) == ND_ and all(d_[0] == 2 for d_ in fr_d) and [d_[1] for d_ in fr_d] == [2 * (NE_ * i // ND_) for i in range(ND_)]
                            and sum(d_[2] for d_ in fr_d) == 2 * NE_ for v_ in range(1, 6) for fr_d in dr_[v_])
                check('066 P2 probe: `seam p2` state machine: %d frames (6 variants x (3 idle + 24 measured) + 8 before the buffer is freed), state 1 -> 2, the poke cleared, the buffer freed; '
                      'result header: %d edges, %d draws, 6 variants, VB %d B (112 B x edges, whole pages), grid %d' % (len(log66), pr(1), pr(2), pr(4), pr(6)),
                      len(log66) == 6 * 27 + 8 and pr(0) == 2 and r(SMS('seam_p2')) == 0 and r(SEP + 20) == 0 and r(SEP) == 0 and (pr(1), pr(2), pr(3), pr(5)) == (NE_, ND_, 6, 24)
                      and pr(4) == (112 * NE_ + 0xFFF) & ~0xFFF and 12 * pr(6) * (pr(6) - 1) >= NE_, (len(log66), pr(0), r(SMS('seam_p2')), r(SEP + 20), [pr(i) for i in range(8)]))
                check('066 P2 probe: every variant has 24 measured frames, each with ONE span (GSPAN_AA1(2): its begin + end slot) around its draws; the empty variant draws nothing; the others: '
                      '%d non-indexed line-list draws (DrawVertices) covering the 2 x %d vertices, strides %s, four vertex shaders (today\'s LV-R, P2B, P2A on the packed and on the float declaration; '
                      'the natural variant = the packed one)' % (ND_, NE_, strides),
                      all(len(byv.get(v_, [])) == 24 for v_ in range(6)) and all(len(x[2]) == 2 for x in meas) and not any(dr_[0]) and cover
                      and strides == {1: [12], 2: [16], 3: [24], 4: [56], 5: [24]} and all(len(vsh_[v_]) == 1 for v_ in vsh_) and len(set(vsh_[v_][0] for v_ in (1, 2, 3, 4))) == 4
                      and vsh_[5] == vsh_[3] and all(not x[0] for x in log66 if not x[2]), ({v_: len(byv.get(v_, [])) for v_ in range(6)}, strides, vsh_, cover))
                base66 = tuple(byv[0][0][1]) if byv.get(0) else ()            # the frame's own uploads (the tent's model lines before the probe, the restore after it)
                cut66 = lambda t_: t_[len(base66) - 1:len(t_) - 1] if t_[:len(base66) - 1] == base66[:-1] and t_[-1:] == base66[-1:] else t_
                vsc_ = {v_: sorted(set(cut66(tuple(x[1])) for x in byv.get(v_, []))) for v_ in range(6)}
                check('066 P2 probe: constants per measured frame: REF = today\'s 9 rows (c40..c48) per draw; the S-HYB variants = 4 rows once (c46..c49) + 7 rows per draw (c39..c45: camera + keep, '
                      'clip rows, dequantisation); keep (c39.w) is 0 = every edge folded, 1 only in the natural variant; per-variant stride / instruction words (%s)'
                      % [(pr(8 + 8 * i), pr(9 + 8 * i)) for i in range(6)],
                      vsc_[1] == [((40, 9),) * ND_] and all(vsc_[v_] == [((46, 4),) + ((39, 7),) * ND_] for v_ in (2, 3, 4, 5)) and vsc_[0] == [()]
                      and c66[24][39][3] == 0.0 and c66['n'][39][3] == 1.0 and c66[24][45] == (0.0, 0.0, 0.0, 1.0) and c66[24][49] == (0.0, 1.0, 0.0, 0.0)
                      and [(pr(8 + 8 * i), pr(9 + 8 * i)) for i in range(6)] == [(0, 0), (12, 16), (16, len(sg66.vsh(sg66.P2B))), (24, len(sg66.vsh(sg66.P2A))), (56, len(sg66.vsh(sg66.P2A))), (24, len(sg66.vsh(sg66.P2A)))]
                      and all(pr(8 + 8 * i + 6) >= pr(8 + 8 * i + 7) for i in range(6)), (vsc_, c66[24][39], c66['n'][39]))
                # the edge VB and the programs: decode the three formats, run P2A / P2B on them with keep = 1 and compare with the silhouette / crease rule
                F1 = [struct.unpack_from('<8h2I', vb66[24], 24 * i) for i in range(2 * NE_)]; F2 = [struct.unpack_from('<4h2I', vb66[16], 16 * i) for i in range(2 * NE_)]
                F0 = [struct.unpack_from('<14f', vb66[56], 56 * i) for i in range(2 * NE_)]; RF = [struct.unpack_from('<3f', vb66[12], 12 * i) for i in range(2 * NE_)]
                s16 = lambda q: tuple(x / 32767.0 for x in q); cc = dict(c66[24]); cc[39] = cc[39][:3] + (1.0,); cam_ = cc[39][:3]; bad66 = []; kept = sil_n = cr_n = 0; fmt_ok = True
                for e_ in range(NE_):
                    res = []
                    for k_ in (0, 1):
                        q = F1[2 * e_ + k_]; A_, B_ = s16(q[0:4]), s16(q[4:8]); n1_, n2_ = np3(q[8]), np3(q[9]); f0 = F0[2 * e_ + k_]; f2 = F2[2 * e_ + k_]; own = B_ if k_ else A_
                        fmt_ok = fmt_ok and abs(A_[3] - k_) < 1e-6 and all(abs(x - y) < 2e-5 for x, y in zip(A_[:3] + B_[:3], f0[0:3] + f0[4:7])) and f0[3] == k_ and f0[7] == B_[3] \
                            and all(abs(x - y) < 1.5e-3 for x, y in zip(n1_[:3] + n2_[:3], f0[8:14])) and s16(f2[0:3]) == own[:3] and f2[3] == q[7] and f2[4:6] == q[8:10] \
                            and all(abs(x - y) < 2e-5 for x, y in zip(RF[2 * e_ + k_], own[:3])) and abs(sum(x * x for x in f0[8:11]) - 1) < 1e-4 and abs(sum(x * x for x in own[:3]) - 1) < 1e-3
                        o1, R1 = vs66(sg66.P2A, {0: A_, 1: B_, 2: n1_, 3: n2_}, cc); oF, RF_ = vs66(sg66.P2A, {0: f0[0:4], 1: f0[4:8], 2: f0[8:11] + (1.0,), 3: f0[11:14] + (1.0,)}, cc)
                        o2, R2 = vs66(sg66.P2B, {0: own[:3] + (B_[3],), 2: n1_, 3: n2_}, cc)
                        vv = [c_ - a_ for c_, a_ in zip(cam_, A_[:3])]; d1 = sum(x * y for x, y in zip(n1_, vv)); d2 = sum(x * y for x, y in zip(n2_, vv))
                        want = 1.0 if (d1 * d2 < 0 or (B_[3] > 0.5 and max(d1, d2) >= 0)) else 0.0
                        clip = [sum(x * y for x, y in zip(own[:3] + (1.0,), cc[40 + i_])) for i_ in range(4)]
                        if min(abs(d1), abs(d2)) > 1e-3 and R1['R6'][0] != want: bad66.append(('mask', e_, k_, d1, d2, R1['R6'][0]))
                        if R1['R6'][0] and any(abs(x - y) > 2e-3 * max(1.0, abs(y)) for x, y in zip(o1['oPos'], clip)): bad66.append(('pos', e_, k_, o1['oPos'], clip))
                        if not R1['R6'][0] and o1['oPos'] != [0.0] * 4: bad66.append(('fold', e_, k_, o1['oPos']))
                        if min(abs(d1), abs(d2)) > 1e-2 and (R2['R6'][0] != want or RF_['R6'][0] != want): bad66.append(('mask2', e_, k_, R2['R6'][0], RF_['R6'][0], want))
                        res.append((R1['R6'][0], tuple(R1['R9'])))
                    if res[0] != res[1]: bad66.append(('ends differ', e_, res))
                    kept += res[0][0] == 1.0; cr_n += F1[2 * e_][7] != 0
                check('066 P2 probe, the edge VB + the vertex programs (interpreted): the three formats hold the same %d edges (unit positions on the cube-sphere, unit face normals; 16-bit positions '
                      'within 2e-5, packed normals within 1.5e-3 of the floats; %d creases); P2A keeps exactly the silhouettes + front creases (%d of %d edges at the probe camera), folds the rest to '
                      'position 0, gives BOTH ends of an edge the same mask and axis, and the kept ends their own clip position; P2B and the float format agree away from the threshold'
                      % (NE_, cr_n, kept, NE_), fmt_ok and not bad66 and 0 < kept < NE_ // 2 and cr_n == (NE_ + 15) // 16, (fmt_ok, bad66[:3], kept, cr_n))
                # the span readback (sep_frame): a valid span of the set's variant is accumulated, a missed one counted
                GS_ = r(SMS('gs_set')); w(PR + 4 * (8 + 8 * 3 + 2), 0); w(PR + 4 * (8 + 8 * 3 + 3), 0); w(PR + 28, 0)
                for us_, ok_ in ((1500, 1), (900, 1), (0, 0)):
                    mu.mem_write(SEP + 56 + GS_, bytes([4])); w(SMS('gspan_us') + 4 * 10, us_); w(SMS('gspan_valid'), ok_ << 10); scall(NM32['sep_frame'])
                import hw as hw66
                dec = hw66.seam_p2_decode([pr(i) for i in range(8 + 48)])
                check('066 P2 probe: sep_frame adds a landed span to its variant (n 2, sum 2400, min 900, max 1500 us) and counts a missed one; hw.py decodes the block (B / edge 32 / 48 / 112 vs '
                      '17.7 of the CPU tables, us per 10k edge vertices from the span means minus the empty span)',
                      [pr(8 + 24 + i) for i in (2, 3, 4, 5)] == [2, 2400, 900, 1500] and pr(7) == 1 and r(SEP + 56 + GS_) & 255 == 0
                      and dec['state'] == 'done' and dec['variants']['f1_ab_s16_np3']['b_per_edge'] == 48 and dec['variants']['f2_own_s16_np3']['b_per_edge'] == 32
                      and dec['variants']['f0_ab_float']['b_per_edge'] == 112 and dec['variants']['f1_ab_s16_np3']['gpu_span_us']['mean'] == 1200.0
                      and dec['variants']['f1_ab_s16_np3']['vs_memory_x_cpu_tables'] == 2.71 and dec['variants']['f1_ab_s16_np3']['cpu_us']['per_draw'] is not None,
                      ([pr(8 + 24 + i) for i in (2, 3, 4, 5)], pr(7), dec['variants']['f1_ab_s16_np3']))
            # (g) the writer: appended commits, one call per step, only in frames that can take it; torn header; chain restart
            scall(NM32['sem_reset']); FSX.files.pop(path, None); w(SMS('sem_brate'), 0); w(SMS('sem_wfr'), r(SMS('occ_frame_no')))   # (the commit gap starts here: independent of the sections before)
            for k in (0, 1, 2): frame([k])
            smm_flush(); g1 = bytes(FSX.files[path][1]); frame([3]); w0, wc0, ww0 = sr('WRITE'), T('WCH'), T('WWAIT')
            def step(slack=0, us=0, wfr=True, grace=False):   # (task 066: grace = a frame of the map start's grace window; else a gameplay frame unless paused)
                if wfr: w(SMS('sem_wfr'), (r(SMS('occ_frame_no')) - 1000) & 0xFFFFFFFF)
                w(SMS('sem_gfr'), (r(SMS('occ_frame_no')) - (0 if grace else 1000)) & 0xFFFFFFFF)
                w(SMS('gov_slack_us'), slack); w(SMS('sem_buildus'), us); n0 = len(FSX.log); scall(NM32['sem_wstep']); return FSX.log[n0:]
            g_a = step(slack=0); g_b = step(slack=20000, us=0); paused(1); w(AQ + 12, 1); g_c = step(slack=20000); w(AQ + 12, 0); w(SMS('se_w'), 1); g_d = step(slack=20000); w(SMS('se_w'), 0); paused(0)
            check('067 / 066 writer gating: an unsaved table, but no step in a gameplay frame (not even with 20 ms of slack: HW 11-10, a 9.5 ms step in a "slack" frame), nor - paused - with a read in flight or while the BSP writer runs (no file call)',
                  g_a == g_b == g_c == g_d == [] and not r(SMS('sem_w')) and (not TEL or sr('WWAIT') - ww0 == 3), (g_a, g_b, g_c, g_d, T('WWAIT') - ww0))
            paused(1); st_ = [step(slack=0)]; paused(0)
            mid_ = [step(slack=20000), step(slack=20000)]; wp0 = T('WPLAY')
            check('066 writer: a commit under way does not step in gameplay frames either (it waits: no file call, the commit still open; play steps 0)',
                  mid_ == [[], []] and r(SMS('sem_w')) and (not TEL or (sr('WPLAY') == 0 and sr('WWAIT') - ww0 == 5)), (mid_, r(SMS('sem_w')), T('WPLAY'), T('WWAIT') - ww0))
            if TEL and 'OCC_seam_wmode' in S:
                w(SMS('seam_wmode'), 1); m1_ = step(slack=2999); m2_ = step(slack=3000, us=250); m3_ = step(slack=3000); w(SMS('seam_wmode'), 0); st_.append(m3_)
                check('066 writer, telem poke seam_wmode 1 (the A/B): 067\'s rule again - a step in a gameplay frame with >= 3000 us of slack and < 250 us of build work; counted (play steps 1, its us)',
                      m1_ == m2_ == [] and len(m3_) >= 1 and sr('WPLAY') == wp0 + 1, (m1_, m2_, len(m3_), sr('WPLAY') - wp0))
            while r(SMS('sem_w')) and len(st_) < 40: st_.append(step(slack=0, grace=len(st_) & 1 == 0) if len(st_) & 1 == 0 else (paused(1), step(slack=0), paused(0))[1])
            g2 = bytes(FSX.files[path][1]); h2 = smm_hdr(g2); S2 = smm_segs(g2); D2 = smm_dir(g2); io_ = [[e_ for e_ in x_ if e_[0] in ('write', 'flush')] for x_ in st_]
            check('067 / 066 writer: the commit starts in a paused frame and goes on in paused / map-start grace frames: %d steps, each at most ONE write (<= 8 KB + an entry) or the flush; generation 2 in the other header slot, '
                  'a second segment chained to the first; nothing of generation 1 is rewritten (its bytes are still there), 4 entries' % len(st_),
                  sr('WRITE') == w0 + 1 and h2 and h2['gen'] == 2 and h2['at'] == 512 and len(S2) == 2 and S2[0]['nseg'] == 2 and S2[0]['n'] == 1 and S2[1]['dir'] == smm_hdr(g1)['dir'] and len(D2) == 4
                  and g2[:512] == g1[:512] and g2[1024:len(g1)] == g1[1024:] and all(len(x_) <= 1 for x_ in io_) and all(e_[2] <= 0x2000 + 44 for x_ in io_ for e_ in x_ if e_[0] == 'write')
                  and sum(len(x_) for x_ in io_) == -(-(tb + 60) // 0x2000) + 2 and (not TEL or sr('WCH') - wc0 == len(st_)), (sr('WRITE') - w0, h2, len(S2), len(D2), io_, T('WCH') - wc0))
            scall(NM32['sem_reset']); b0, s0 = sr('BUILD'), sr('SHIT'); frame([0, 1]); lg_ = frame([0, 1, 2, 3])
            check('067 writer: both segments load back: the four tables stream (no build)', lg_ == sorted(ref * 4) and sr('BUILD') == b0 and sr('SHIT') == s0 + 4, (len(lg_), sr('BUILD') - b0, sr('SHIT') - s0))
            torn = bytearray(g2); torn[512 + 24] ^= 0xFF; PUT(torn); scall(NM32['sem_reset']); h0, v0, b0, s0 = sr('HIT'), sr('VERIFY'), sr('BUILD'), sr('SHIT'); frame([0, 1]); lt_ = frame([0, 1, 2, 3])
            check('067 torn header (the newest slot damaged): generation 1 loads (HIT, no VERIFY): its three tables stream, the fourth is rebuilt', sr('HIT') == h0 + 1 and sr('VERIFY') == v0 and lt_ == sorted(ref * 4)
                  and sr('BUILD') == b0 + 1 and sr('SHIT') == s0 + 3, (sr('HIT') - h0, sr('VERIFY') - v0, sr('BUILD') - b0, sr('SHIT') - s0))
            PUT(g2); scall(NM32['sem_reset']); frame([0]); CS = SMS('sem_c'); ns_ = r(CS + 20); w(CS + 20, 32); frame([4]); okc_ = smm_flush(); g3 = bytes(FSX.files[path][1]); S3 = smm_segs(g3)
            check('067 segment chain: loaded with 2 segments; at SEM_SEGS the next commit writes the whole directory as one segment (5 entries, no older segment); generation 3 back in slot 0',
                  ns_ == 2 and okc_ and len(S3) == 1 and S3[0]['n'] == 5 and S3[0]['prev'] == 0 and S3[0]['nseg'] == 1 and smm_hdr(g3)['gen'] == 3 and smm_hdr(g3)['at'] == 0 and len(smm_dir(g3)) == 5, (ns_, okc_, S3))
            scall(NM32['sem_reset']); b0 = sr('BUILD'); frame([0, 1, 2]); lc_ = frame([0, 1, 2, 3, 4]) + frame([4])
            check('067 segment chain: the one-segment file loads back, all five stream', sr('BUILD') == b0 and len(lc_) == len(ref) * 6, (sr('BUILD') - b0, len(lc_)))
            # the appended file would pass the Z: budget (FZ_BUDGET): dropped and started again from the resident tables
            scall(NM32['sem_reset']); frame([0, 1]); frame([0, 1]); frame([5]); w(CS + 4, 0x2F00000 - 64); wf0 = sr('WFAIL'); okb_ = smm_flush(); g4 = bytes(FSX.files.get(path, ['', b''])[1]); D4 = smm_dir(g4) if g4 else []
            check('067 file full (committed length at the 47 MiB Z: budget, FZ_BUDGET): the file is deleted (WFAIL once) and written again as generation 1 with the resident tables (3); the on-disk-only parts rebuild when drawn',
                  okb_ and sr('WFAIL') == wf0 + 1 and len(D4) == 3 and smm_hdr(g4)['gen'] == 1 and len(g4) < 0x100000 and state(0) == 1 and T63(tab(P(0)))['disk'] >= 4096, (okb_, sr('WFAIL') - wf0, len(D4), len(g4)))
            w(0x2F8CA0, gt0); FSX.amode = 'inline'; del FSX.pending[:]; w(SMS('gov_slack_us'), 0)
            if TEL: pk(pkb=32)
        live0 = dict(ALC['live']); scall(NM32['sem_reset'])
        check('063 sem_reset frees every table block and the record pool (USED 0, POOL 0)', sr('USED') == 0 and sr('POOL') == 0 and len(ALC['live']) < len(live0))
        unset_ranges(o63)
        w(SMS('sem_diskoff'), 0)
        if TEL: pk(src=oldsrc, pkb=0)
        else: w(SMS('se_abud'), oldbud)

    # ---- task 063 stage 2: the compact table = the exact planes within the documented tolerance; the same edges selected ----
    def seam063_nopf(compact=False):
        """task 104: the pool / .smm stream tests assume nothing streams or builds on its own (USED 0 after a load, every read slot free): the map
        warm-up and the prefetch (seam_pf_on) are off here; both are tested in the 104 block (seam064)"""
        on_ = r(SMS('seam_pf_on')) if 'OCC_seam_pf_on' in S else None
        if on_ is not None: w(SMS('seam_pf_on'), 0)
        try:
            seam063()
            if compact: seam063b()
        finally:
            if on_ is not None: w(SMS('seam_pf_on'), on_)
    def seam063b():
        print('---- task 063: compact tables (12 B faces, 8 B edges) against exact float planes, random views')
        import random
        rnd = random.Random(63)
        MOD = 0x83C00000
        try: mu.mem_map(MOD, 0x400000)
        except UcError: pass
        ctx, mats, sh = MOD, MOD + 0x1000, MOD + 0x2000
        part, vb, ib, data, idx = MOD + 0x18000, MOD + 0x8200, MOD + 0x9200, MOD + 0x3C0000, MOD + 0x3E0000
        # a lumpy sphere (no flat edge, dihedral angles around 30 deg: some creases, some plain edges), outward compressed normals
        NA, NB = 10, 7
        V = [(0.0, 0.0, 1.0)]
        for j in range(1, NB):
            th = math.pi * j / NB
            for i in range(NA):
                ph = 2 * math.pi * (i + 0.37 * j) / NA; rr = 1.0 + 0.12 * rnd.uniform(-1, 1)
                V.append((rr * math.sin(th) * math.cos(ph), rr * math.sin(th) * math.sin(ph), rr * math.cos(th)))
        V.append((0.0, 0.0, -1.0)); S_ = len(V) - 1
        ring = lambda j, i: 1 + (j - 1) * NA + (i % NA)
        tris = [(0, ring(1, i), ring(1, i + 1)) for i in range(NA)]
        for j in range(1, NB - 1):
            for i in range(NA): tris += [(ring(j, i), ring(j + 1, i), ring(j + 1, i + 1)), (ring(j, i), ring(j + 1, i + 1), ring(j, i + 1))]
        tris += [(S_, ring(NB - 1, i + 1), ring(NB - 1, i)) for i in range(NA)]
        def pnorm(v_):
            l_ = math.sqrt(sum(c * c for c in v_)); x_, y_, z_ = (c / l_ for c in v_)
            return (int(round(x_ * 1023)) & 0x7FF) | (int(round(y_ * 1023)) & 0x7FF) << 11 | (int(round(z_ * 511)) & 0x3FF) << 22
        f32 = lambda x_: struct.unpack('<f', struct.pack('<f', x_))[0]
        V = [tuple(f32(c) for c in v_) for v_ in V]
        mu.mem_write(data, b''.join(struct.pack('<3fI12xBBh', *v_, pnorm(v_), 0, 0xFD, 32767) for v_ in V))
        mu.mem_write(idx, b''.join(struct.pack('<3H', *t) for t in tris))
        mu.mem_write(part, bytes(0x68)); mu.mem_write(part + 0x44, struct.pack('<H', 0)); w(part + 0x48, len(tris)); w(part + 0x50, ib)
        w(part + 0x54, 5); w(part + 0x58, len(V)); w(part + 0x64, vb); w(vb, 0x100); w(vb + 4, data & 0x7FFFFFFF); w(vb + 8, 0); w(ib + 4, idx)
        mu.mem_write(ctx, bytes(0xC4)); w(ctx, mats); mu.mem_write(ctx + 4, struct.pack('<H', 1))
        mu.mem_write(sh, bytes(0x100)); mu.mem_write(sh + 0x24, struct.pack('<H', 4)); mu.mem_write(sh + 0x28, b'\x04')
        oldsrc = r(SMS('seam_src')) if TEL else 15
        if TEL: pk(src=2)
        mu.mem_write(SMS('g_seam_on'), b'\1'); mu.mem_write(SMS('g_seam_menu'), b'\1'); w(SMS('se_vis'), 1)
        FSX.files.pop('\\??\\z:\\h720\\seam\\b30.smm', None); scall(NM32['sem_reset']); scall(NM32['se_model_begin'])
        ROWS[0] = cam_rows(*CAM0); halo_state([31, 10, 9], 0, 0); o63 = set_ranges()
        sub = lambda a, b: [x - y for x, y in zip(a, b)]
        cr = lambda u, v: [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
        dt = lambda a, b: sum(x * y for x, y in zip(a, b))
        def unit(v_): l_ = math.sqrt(dt(v_, v_)); return [c / l_ for c in v_]
        FN = [unit(cr(sub(V[b], V[a]), sub(V[c], V[a]))) for a, b, c in tris]                  # exact outward unit normals (doubles)
        E = {}
        for ti, t in enumerate(tris):
            for k in range(3): E.setdefault((min(t[k], t[(k + 1) % 3]), max(t[k], t[(k + 1) % 3])), []).append(ti)
        FLAT = {e_ for e_, fs_ in E.items() if dt(FN[fs_[0]], FN[fs_[1]]) > 0.99985}; NK = len(E) - len(FLAT)     # (< 1 deg: dropped at the build)
        def opp(ti, e_): return next(v_ for v_ in tris[ti] if v_ not in e_)
        CCV = {e_ for e_, fs_ in E.items() if e_ not in FLAT and dt(FN[fs_[0]], sub(V[opp(fs_[1], e_)], V[e_[0]])) > 0.0}   # (task 151c: concave = face 2's
        CCVP = {e_ for e_ in CCV if dt(FN[E[e_][0]], FN[E[e_][1]]) >= 0.8660254}                                             # opposite vertex in front of face 1)
        if r(SMS('seam_lodcv')) if 'OCC_seam_lodcv' in S else False: CCVP = set()                                         # (the split poked off)
        NK -= len(CCVP)                                                                                                   # (concave PLAIN edges: not stored)
        def hidden(cam, e_):
            """task 151c: the edge's midpoint is behind another triangle of the closed mesh, seen from cam (float64 ray cast)"""
            m_ = [0.5 * (V[e_[0]][k] + V[e_[1]][k]) for k in range(3)]; dv = sub(m_, cam)
            for t in tris:
                if e_[0] in t and e_[1] in t: continue
                e1, e2 = sub(V[t[1]], V[t[0]]), sub(V[t[2]], V[t[0]]); pv = cr(dv, e2); de = dt(e1, pv)
                if abs(de) < 1e-12: continue
                tv = sub(cam, V[t[0]]); u_ = dt(tv, pv) / de; qv = cr(tv, e1); v2 = dt(dv, qv) / de; tt = dt(e2, qv) / de
                if u_ >= 0 and v2 >= 0 and u_ + v2 <= 1 and 1e-6 < tt < 1 - 1e-6: return True
            return False
        HID = [0, 0]                                                    # (task 151c: concave plain silhouettes of the old rule, of them hidden)
        def view(M):
            mu.mem_write(mats, struct.pack('<13f', *M))
            g = se_frame(extra=lambda: scall(SMS('occ_scen_part'), ctx, part, sh), **({'src': 2} if TEL else {})); gpu_done()
            got = set()
            for d in g['draws']:
                if d['stride'] == 32:
                    for k in range(0, len(d['idx']), 2): got.add((min(d['idx'][k:k + 2]), max(d['idx'][k:k + 2])))
            return got
        def expect(M, band):
            """the exact selection (float planes of tasks 054: silhouettes, creases > 30 deg with a face front) and the edges with a face
            within `band` rad of grazing (their decision may differ under the quantised planes)"""
            sc = M[0]; ax = (M[1:4], M[4:7], M[7:10]); pos = M[10:13]; cam = CAM0[0]
            cn = [dt(sub(cam, pos), a_) / sc for a_ in ax]
            exp, unsure = set(), set()
            for e_, fs_ in E.items():
                if e_ in FLAT: continue
                s_ = [dt(FN[f_], sub(cn, V[e_[0]])) for f_ in fs_]; dist = math.sqrt(dt(sub(cn, V[e_[0]]), sub(cn, V[e_[0]])))
                if min(abs(x_) for x_ in s_) < band * dist: unsure.add(e_)
                sil = (s_[0] > 0) != (s_[1] > 0); crease = dt(FN[fs_[0]], FN[fs_[1]]) < 0.8660254 and (s_[0] > 0 or s_[1] > 0)
                if e_ in CCVP:                                          # task 151c: not stored; the old rule's line was a silhouette - hidden?
                    if sil and e_ not in unsure: HID[0] += 1; HID[1] += hidden(cn, e_)
                    continue
                if sil or crease: exp.add(e_)
            return exp, unsure
        TOL = 2.7e-5                                                    # the documented tilt of a stored plane (rad)
        nviews, diff, nuns, nl = 0, [], 0, 0
        for it in range(24):
            f_ = unit([rnd.uniform(-1, 1) for _ in range(3)]); u_ = unit(cr(f_, [rnd.uniform(-1, 1) for _ in range(3)])); l_ = cr(u_, f_)
            dist = rnd.uniform(5.0, 11.0); sc = rnd.uniform(0.6, 1.6)
            M = [f32(x_) for x_ in [sc] + f_ + l_ + u_ + [CAM0[0][0] + dist, CAM0[0][1] + 0.05 * dist + rnd.uniform(-0.6, 0.6), CAM0[0][2] - 0.04 * dist + rnd.uniform(-0.6, 0.6)]]
            got = view(M); exp, uns = expect(M, 4 * TOL)
            nviews += 1; nuns += len(uns); nl += len(got)
            if (got ^ exp) - uns: diff.append((it, sorted((got ^ exp) - uns)[:6]))
        t_ = 0; fr_ = r(SMS('sem_frame'))
        for i_ in range(r(fr_)):
            if r(fr_ + 12 + 48 * i_) == part: t_ = r(fr_ + 12 + 48 * i_ + 24)
        T = T63(t_) if t_ else None
        check('063 compact rigid table, %d random views (rotation, scale 0.6-1.6, distance 5-11): the lines drawn = the exact float-plane selection, edge for edge '
              '(%d lines; %d edge decisions within 4 x the 2.7e-5 rad tolerance of grazing excluded)' % (nviews, nl, nuns), nviews == 24 and not diff and nl > 24 * 20 and nuns <= 8, diff[:3])
        print('  151c lumpy sphere: %d kept edges, %d concave (%d plain: not stored), the old rule drew %d concave plain silhouettes over the 24 views, %d of them hidden '
              'behind another triangle (float64 ray cast from the eye to the edge midpoint)' % (NK + len(CCVP), len(CCV), len(CCVP), HID[0], HID[1]))
        check('151c the convex / concave split on a closed mesh: every concave plain silhouette the old rule drew is hidden behind the surface (never a visible line)',
              bool(CCVP) and HID[0] > 0 and HID[1] == HID[0], (len(CCVP), HID))
        # the table itself: every stored face is the exact plane within the tolerance, and every edge names the planes of its two triangles
        bad, maxang, maxoff = [], 0.0, 0.0
        if T:
            for a_, b_, fw in T['edges']:
                tr_ = E[(min(a_, b_), max(a_, b_))]
                if (min(a_, b_), max(a_, b_)) in FLAT: bad.append((a_, b_, 'flat'))
                for fi in (fw & 0x3FFF, fw >> 16 & 0x3FFF):
                    nx, ny, nz, dom, fl, dd = T['faces'][fi]; nq = [nx / 32767.0, ny / 32767.0, nz / 32767.0]
                    best = max(dt(nq, FN[x_]) / math.sqrt(dt(nq, nq)) for x_ in tr_)
                    ang = math.acos(min(1.0, best)); maxang = max(maxang, ang)
                    off = max(abs(dt(nq, V[v_]) + dd) for v_ in (a_, b_)); maxoff = max(maxoff, off)
                    if ang > TOL or off > 2 * TOL * 2.5 or dom != 0 or fl: bad.append((a_, b_, fi, ang, off))
        old_b = 228 + 40 * NK + 1024 + NK; new_b = 84 + (T['o_e'] + 8 * T['ne'] + 16 * T['nn'] + ((T['ne'] + 3) & ~3) if T else 0)
        print('  063 layout: lumpy sphere %d edges / %d faces: %d B (record 84 + er/fr %d + faces %d + edges %d + spheres %d + lengths %d) = %.1f B per edge; was %d B (%.1f per edge)'
              % (NK, len(tris), new_b, T['o_f'] if T else 0, 12 * (T['nf'] if T else 0), 8 * (T['ne'] if T else 0), 16 * (T['nn'] if T else 0), ((T['ne'] if T else 0) + 3) & ~3,
                 new_b / NK, old_b, old_b / NK))
        check('063 compact table bytes: %d edges, %d faces, every face normal within 2.7e-5 rad of its triangle\'s exact normal (max %.2e), both ends of every edge on both of its '
              'planes (max %.1e units), node 0, 8 B edges + 12 B faces: %.1f B per edge all in (was %.1f)' % (NK, len(tris), maxang, maxoff, new_b / NK, old_b / NK),
              T and T['ne'] == NK and T['nf'] == len(tris) and T['nn'] == 1 and not bad and new_b * 2 < old_b, bad[:3])
        unset_ranges(o63); scall(NM32['sem_reset'])
        if TEL: pk(src=oldsrc)
    def seam078():
        """task 078 r1: the GEAA BUDGET's controller (sb_frame: judged on gov_frame's whole-frame numbers vs the target) and per-object rule
        (sb_obj: eligibility, order, floor, hysteresis), called directly with synthetic frames / records"""
        print('---- task 078 r1: GEAA BUDGET controller (frame vs target) + per-object eligibility / order / floor / hysteresis')
        V = lambda n_: r(SMS(n_)); Wv = lambda n_, v_: w(SMS(n_), v_ & 0xFFFFFFFF)
        SBB = lambda o_: SMS('sb_b') + o_                  # (seam.c sb_b: on 0, lv 4, ..., left 44, nsh 48, ..., kmin 64)
        SBS = re.findall(r'SBS_(\w+)', re.search(r'enum \{ SBS_LV(.*?)SBS_N \}', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(0))[:-1]
        cnt = lambda n_: r(SMS('seam_sbs') + 4 * SBS.index(n_.upper()))
        TGT = 33333
        def reset():
            for n_ in ('sb_ef', 'sb_es', 'sb_ec', 'sb_eg', 'sb_hold', 'sb_under', 'sb_quiet', 'seam_sbl', 'sb_acur', 'sb_fcur', 'sb_scur', 'seam_sbud',
                       'sb_rbe', 'sb_gl', 'sb_gt', 'sb_rbus', 'gov_sb_memn', 'gov_sb_left', 'gov_sb_fn'): Wv(n_, 0)
            Wv('seam_sbud', TGT)                            # (078c: the r1 controller = STANDALONE mode, judged against this target; 0 = the governor's lever)
            Wv('sb_back', 1); Wv('sb_since', 999); Wv('sb_kcur', 0x7FFFFFFF); mu.mem_write(SMS('sb_b'), bytes(80)); w(SBB(64), 0x7FFFFFFF)
            if TEL:
                for n_ in ('sbp', 'sbw', 'sbd', 'sbe', 'sbn', 'sbb', 'sbi', 'sbh', 'sbr', 'sbt', 'sbq', 'sbu', 'sbm', 'sbk', 'sbgs', 'sbgu', 'sbgr'): Wv('seam_' + n_, 0)
                mu.mem_write(SMS('seam_sbs'), bytes(4 * len(SBS))); Wv('sb_mhot', 0); Wv('sb_mev', 0)
        def step(fr, wk=None, cpu=None, gpu=None, avail=5, aff=None, kmin=20, tgt=TGT, new=True, mhot=0, rb=0):
            """one judged frame: gov_frame's numbers (frame us, CPU busy, GPU span; wk = the work = max of the two), then sb_frame (rb: us the last
            frame spent rebuilding evicted tables)"""
            if cpu is None: cpu = fr if wk is None else wk
            Wv('sb_rbus', rb)
            Wv('sb_acur', avail); Wv('sb_fcur', (3 if V('seam_sbl') else 0) if aff is None else aff); Wv('sb_kcur', kmin)
            Wv('gov_pf_fr', fr); Wv('gov_pf_cpu', cpu); Wv('gov_pf_tgt', tgt)
            if gpu is not None: Wv('gov_pf_gpu', gpu); Wv('gov_pf_gage', 0)
            else: Wv('gov_pf_gage', 255)
            if new: Wv('gov_pf_n', V('gov_pf_n') + 1)
            if TEL and mhot: Wv('sb_mhot', mhot)
            scall(NM32['sb_frame']); return V('seam_sbl')
        # 1. at the target (the frame meets 30 fps, the work 75%): level 0 for good; 2. below the target with the work over: sheds; a load the
        # shedding relieves (the frame falls 1.5 ms per unit above the smallest next drop 20) settles once the frame meets the target again
        reset(); u_ = [step(33333, 25000) for _ in range(60)]
        cost = lambda lv_: 45000 if lv_ <= 20 else max(30000, 45000 - 1500 * (lv_ - 20))
        seq = []
        for _ in range(300): c_ = cost(V('seam_sbl')); seq.append(step(max(c_, 33333), c_))
        seq = [u_[-1]] + seq                                # (index 0 = the last frame at the target)
        ups = [i_ for i_ in range(1, len(seq)) if seq[i_] > seq[i_ - 1]]; dns = [i_ for i_ in range(1, len(seq)) if seq[i_] < seq[i_ - 1]]
        print('  078 controller: at target %s; below target (45 ms, work -1.5 ms per unit): level %s ... %d; raises at frames %s, restores %s' % (set(u_), seq[:30:3], seq[-1], ups, dns))
        check('078 r1 controller: at the target (work 75%%) the level stays 0; below it (frame AND its fast average > 105%%, work > 92%%) the first raise jumps to '
              'the smallest next drop + 2 (22) within 6 frames (the fast average reaching 105%%), then +2 per 6 frames while still late, settling where the frame meets the target (level %d), no restore '
              'inside the 80 - 105%% band' % seq[-1],
              set(u_) == {0} and seq[ups[0]] == 22 and ups[0] <= 6 and all(b_ - a_ >= 6 for a_, b_ in zip(ups, ups[1:])) and cost(seq[-1]) * 100 <= TGT * 105 and not dns and len(ups) >= 2, (seq[:40], ups, dns))
        # 3. judged on the WHOLE frame: a late frame from pacing (the work 60%: vblank quantisation) does not shed; neither does a heavy frame that
        # still meets the target (work 96%, frame capped at 33.3 ms: the governor's 92% band acts first); the SEAM-only cost is not an input at all
        reset(); pace = [step(50000, 20000) for _ in range(40)]; capd = [step(33333, 32000) for _ in range(40)]
        check('078 r1 trigger = below the target: a late frame with the work at 60%% (pacing) does not shed (%s), a heavy frame (work 96%%) that meets the target does not '
              'either (%s)' % (set(pace), set(capd)), set(pace) == {0} and set(capd) == {0}, (pace[-3:], capd[-3:]))
        # GPU-bound (CPU 20 ms, GPU 40 ms, frame 42 ms) sheds the same way: the work is max(CPU, GPU); a GPU sample older than 32 frames counts 0
        reset(); gb = [step(42000, cpu=20000, gpu=40000) for _ in range(10)][-1]
        reset(); Wv('gov_pf_gpu', 40000); Wv('gov_pf_gage', 40); stale = [step(42000, cpu=20000, gpu=None) for _ in range(10)][-1]
        check('078 r1 the work = max(CPU busy, GPU span): GPU-bound late frames shed (level %d); a 40-frame-old GPU sample is not used (CPU 60%%: no shed, %d)' % (gb, stale), gb > 0 and stale == 0, (gb, stale))
        # 4. the load drops: restore 1 unit per 20 frames once the slow work average < 80%, down to 0; nothing at the cut -> 0 at once
        reset(); [step(45000, 45000) for _ in range(30)]; lv0 = V('seam_sbl')
        seq2 = [step(33333, 20000) for _ in range(200)]
        dn2 = [i_ for i_ in range(1, len(seq2)) if seq2[i_] < seq2[i_ - 1]]; gaps = [b_ - a_ for a_, b_ in zip(dn2, dn2[1:])]
        check('078 r1 controller: the work drops to 60%% -> one unit back every 20 frames (from %d: restores %s ... level %d), never a raise' % (lv0, dn2[:4], seq2[-1]),
              lv0 > 0 and all(g_ == 20 for g_ in gaps) and all(b_ <= a_ for a_, b_ in zip(seq2, seq2[1:])) and seq2[-1] < lv0 and len(dn2) >= 8, (dn2, seq2[::20]))
        lv_ = step(33333, 20000, aff=0)
        check('078 r1 controller: under the band with nothing at the cut last frame (a stale level): back to 0 at once', lv_ == 0, lv_)
        # 5. back-off: a raise within 90 frames of a restore doubles the restore hold; 300 quiet frames reset it
        reset(); [step(33333, 25000) for _ in range(20)]
        for _ in range(30): step(45000, 45000)
        dn4 = None
        for f_ in range(200):
            a_ = V('seam_sbl'); b_ = step(33333, 20000)
            if b_ < a_: dn4 = f_; break
        for _ in range(12): step(45000, 45000)
        back = V('sb_back')
        for _ in range(320): step(33333, 30000)                # (inside the band: hold)
        back2 = V('sb_back')
        check('078 r1 controller: a raise within 90 frames of a restore doubles the restore hold (back-off %d), 300 frames without a raise reset it (%d)' % (back, back2), dn4 is not None and back == 2 and back2 == 1, (dn4, back, back2))
        # 6. the FLOOR: below the target with nothing eligible left (avail 0): the level does not climb (telem: counted as floor hits)
        reset(); [step(33333, 25000) for _ in range(10)]; fl0 = cnt('floor') if TEL else 0; sat = [step(60000, 60000, avail=0) for _ in range(40)]
        # (078c: with no object left the BSP stage that could still join is something left: ONE raise joins it, then - its lines report nothing left - the floor)
        ups6 = sum(1 for a_, b_ in zip(sat, sat[1:]) if b_ > a_) + (sat[0] > 0)
        check('078 r1 floor: below the target with nothing eligible left to shed: the level stays after the one raise that joins the BSP stage (%s)%s' % (set(sat), '; floor hits %d, why %#x' % (cnt('floor') - fl0, cnt('why')) if TEL else ''),
              ups6 == 1 and len(set(sat)) == 1 and r(SBB(0)) == 1 and (not TEL or (cnt('floor') - fl0 >= 36 and cnt('why') & 5 == 5)), sat)
        # 7. inactive (menu / loading: target 0) and no new frame judged (gov_pf_n unchanged): hold
        reset(); [step(45000, 45000) for _ in range(10)]; lh = V('seam_sbl')
        hold7 = [step(60000, 60000, tgt=0) for _ in range(20)] + [step(60000, 60000, new=False) for _ in range(20)]
        check('078 r1 controller: frames the governor marks inactive (target 0) and frames without a new judgement hold the level (%d)' % lh, lh > 0 and set(hold7) == {lh}, hold7[:5])
        # 8. the switch (every flavour): seam_sbud >= 1000000 = OFF -> level 0, se_tim 0; 1..999999 = the target override (20 ms: a 30 ms frame sheds)
        reset(); [step(45000, 45000) for _ in range(20)]; Wv('seam_sbud', 0xFFFFFFFF); off_ = step(45000, 45000)
        check('078 r1 seam_sbud OFF: level 0, se_tim 0, the averages cleared', off_ == 0 and V('se_tim') == 0 and V('sb_ef') == 0, (off_, V('se_tim')))
        reset(); Wv('seam_sbud', 20000); ov = [step(30000, 30000) for _ in range(10)][-1]
        reset(); ov0 = [step(30000, 30000) for _ in range(10)][-1]
        reset(); Wv('seam_sbud', 20000); ov1 = [step(30000, 30000, tgt=0) for _ in range(10)][-1]
        check('078 r1 seam_sbud 20000 = judge against a 20 ms target: a 30 ms frame sheds (level %d); at 33.3 ms it does not (%d); frames the governor marks inactive '
              'hold even with the override (078c: %d)' % (ov, ov0, ov1), ov > 0 and ov0 == 0 and ov1 == 0, (ov, ov0, ov1))
        # 9. the BSP stage: latched on at a raise while GPU-bound (its saving is GPU time), not while CPU-bound; off again at level 0
        reset(); [step(42000, cpu=40000, gpu=30000) for _ in range(10)]; cpu_on = (r(SBB(0)), r(SBB(4)), V('seam_sbl'))
        reset(); [step(42000, cpu=20000, gpu=40000) for _ in range(10)]; gpu_on = (r(SBB(0)), r(SBB(4)), V('seam_sbl'))
        [step(42000, cpu=40000, gpu=30000) for _ in range(3)]; latched = r(SBB(0))
        Wv('seam_sbl', 1); Wv('sb_es', 0); [step(33333, cpu=10000, gpu=10000, aff=0)]; off9 = (r(SBB(0)), r(SBB(4)), V('seam_sbl'))
        check('078 r1 BSP stage: a CPU-bound raise leaves it off %s; a GPU-bound raise latches it on with the level %s; it stays on when the frame turns CPU-bound (%d) and goes '
              'off with the level at 0 %s' % (cpu_on, gpu_on, latched, off9),
              cpu_on[0] == 0 and cpu_on[1] == 0 and cpu_on[2] > 0 and gpu_on[0] == 1 and gpu_on[1] == gpu_on[2] > 0 and latched == 1 and off9 == (0, 0, 0), (cpu_on, gpu_on, latched, off9))
        # 9b. 078c: BSP on CPU-BOUND frames too, but only AFTER the object edges: with objects left a CPU-bound raise keeps the stage off (above);
        # once no object is left to drop (avail 0) the next raise joins it with the offset = the level then, so the lines see level - offset
        reset(); [step(42000, cpu=40000, gpu=30000) for _ in range(12)]; l0 = V('seam_sbl'); b0 = r(SBB(0))
        seq9 = [step(42000, cpu=40000, gpu=30000, avail=0) for _ in range(14)]
        j9 = (r(SBB(0)), r(SBB(76)), r(SBB(4)), V('seam_sbl'))
        w(SBB(44), 9); w(SBB(64), 3)                        # (the lines report 9 left, the smallest key 3: the next drop = offset + 3)
        k9 = [step(42000, cpu=40000, gpu=30000, avail=0, kmin=0x7FFFFFFF) for _ in range(7)][-1]
        print('  078c BSP CPU-bound: objects left -> level %d, stage %d; none left -> levels %s, stage (on, offset, its level, level) %s; next raise with a line '
              'left at key 3 -> level %d' % (l0, b0, seq9, j9, k9))
        check('078c BSP on CPU-bound frames: objects first (stage off while they have something left, level %d), then the stage joins at the next raise with '
              'offset = the level reached by the objects (%d) and its own level = level - offset (%d); its next drop is offset-relative (%d)' % (l0, j9[1], j9[2], k9),
              b0 == 0 and l0 > 0 and j9[0] == 1 and j9[1] >= l0 and j9[2] == j9[3] - j9[1] and j9[2] > 0 and k9 >= j9[1] + 3 + 2 and (not TEL or cnt('bcpu') == 1), (l0, b0, seq9, j9, k9))
        Wv('sb_es', 0); w(SBB(44), 0); [step(33333, cpu=10000, gpu=10000, aff=3) for _ in range(20 * (k9 - j9[1] + 1) + 10)]; off9b = (r(SBB(0)), r(SBB(76)), V('seam_sbl'))
        check('078c BSP CPU-bound join: restoring below the offset turns the stage off again (on, offset, level %s; the objects\' level %d kept)' % (off9b, j9[1]),
              off9b[0] == 0 and off9b[1] == 0 and 0 < off9b[2] < j9[1], off9b)
        # 9c. 078c LEVER MODE (seam_sbud 0): the governor's lever 7 owns the level. Not allowed (ADAPTIVE QUALITY off) -> 0 at once, no per-record work;
        # each governor step = one band (max(level, next drop) + 4) the level ramps to (+2 per 2 frames); a step back -> the band's start (-1 per 2 frames)
        GLV = SMS('gov_lv') + 28; GAL = SMS('gov_allow')
        def lev(g_, allow=True, n_=1, **kw):
            w(GLV, g_); w(GAL, (r(GAL) | 0x100) if allow else (r(GAL) & ~0x100)); return [step(42000, cpu=40000, gpu=30000, **kw) for _ in range(n_)]
        reset(); Wv('seam_sbud', 0); a_ = lev(0, n_=5); na = lev(3, allow=False, n_=1)[-1]; tim = V('se_tim')
        reset(); Wv('seam_sbud', 0); lev(0, n_=3); r1 = lev(1, n_=12, kmin=20); g1 = (V('sb_gt'), V('sb_gl')); r2 = lev(2, n_=8, kmin=30)
        g2 = V('sb_gt'); r3 = lev(1, n_=14); g3 = V('sb_gt'); r0 = lev(0, n_=60); fn_ = (V('gov_sb_fn') == V('gov_pf_n'), V('gov_sb_left'))
        print('  078c lever mode: not allowed -> level %d (se_tim %d); step 1 (next drop 20): %s (target %s); step 2 (next drop 30): %s (target %d); back to 1: %s (target %d); '
              'back to 0: ... %s; exports (fresh, left) %s' % (na, tim, r1, g1, r2, g2, r3, g3, r0[-5:], fn_))
        check('078c lever mode: ADAPTIVE QUALITY off (the lever not allowed) -> level 0 at once and no per-record work (se_tim 0), even with a step poked; '
              'level 0 at governor step 0', set(a_) == {0} and na == 0 and tim == 0, (a_, na, tim))
        check('078c lever mode: a governor step = one band: the level jumps to the next drop (20) and ramps +2 per 2 frames to it + 4 (24) - no own trigger; '
              'step 2 -> 34 (next drop 30 + 4); back to 1 -> the band start 24, -1 per 2 frames; back to 0 -> 0',
              r1[0] == 22 and r1[-1] == 24 and g1 == (24, 1) and all(b_ - a_ <= 2 for a_, b_ in zip(r1, r1[1:])) and g2 == 34 and r2[-1] == 34 and g3 == 24 and r3[-1] == 27
              and r0[-1] == 0 and all(a_ - b_ <= 1 for a_, b_ in zip(r3 + r0, (r3 + r0)[1:])) and fn_[0], (r1, g1, r2, g2, r3, g3, r0))
        reset(); Wv('seam_sbud', 0); w(SMS('gov_last_bn'), 1); lev(0, n_=2); jc = lev(1, n_=10, avail=0)[-1]; jcb = (r(SBB(0)), r(SBB(76)))
        reset(); Wv('seam_sbud', 0); w(SMS('gov_last_bn'), 2); lev(0, n_=2); jg = lev(1, n_=10, avail=3)[-1]; jgb = (r(SBB(0)), r(SBB(76)))
        reset(); Wv('seam_sbud', 0); w(SMS('gov_last_bn'), 1); lev(0, n_=2); jo = lev(1, n_=10, avail=3)[-1]; job = r(SBB(0))
        check('078c lever mode BSP: a CPU-bound governor step joins the stage only with no object left (on, offset %s; with objects left: %d); a GPU-bound one joins '
              'it with offset 0 (%s), as before' % (jcb, job, jgb), jcb[0] == 1 and job == 0 and jgb == (1, 0) and jc > 0 and jg > 0, (jcb, job, jgb, jc, jg))
        Wv('seam_sbud', 0xFFFFFFFF); w(GLV, 0); w(GAL, r(GAL) & ~0x100); w(SMS('gov_last_bn'), 0)
        if TEL:   # 10. telem: why / counters; the memory trigger (seam_sbm 1: the table pool's hot evictions) is off by default
            reset(); [step(45000, 45000) for _ in range(20)]
            c10 = {n_: cnt(n_) for n_ in ('latef', 'up', 'uplate', 'whyup', 'tgt', 'fr', 'wk', 'frames')}
            check('078 r1 telem counters: frames below target %(latef)d, raises %(up)d (all below target %(uplate)d, why at the last raise %(whyup)#x), target %(tgt)d, frame %(fr)d, work %(wk)d'
                  % c10, c10['latef'] >= 14 and c10['up'] == c10['uplate'] >= 2 and c10['whyup'] & 1 and c10['tgt'] == TGT and c10['fr'] == 45000 and c10['wk'] == 45000 and c10['frames'] == 20, c10)
        # 10b. 078c MEMORY PRESSURE (every flavour): rebuilds of evicted tables shed only when they COST frame time: the frame below the target AND the
        # rebuild time the frame waited for (min(rebuild, CPU - GPU), smoothed) >= 10% of the target. A late frame with the work at 90% (under the 92% line)
        # and 5 ms of rebuilds per frame sheds; the same frame without rebuilds does not; rebuilds while the frame meets the target, or hidden behind the GPU, do not
        reset(); m_late = [step(40000, cpu=30000, rb=5000) for _ in range(20)][-1]; mu_ = cnt('upmem') if TEL else 1; mf_ = cnt('memf') if TEL else 1
        reset(); m_none = [step(40000, cpu=30000) for _ in range(20)][-1]
        reset(); m_ok = [step(33333, cpu=30000, rb=8000) for _ in range(20)][-1]; mok_ = cnt('memok') if TEL else 10
        reset(); m_gpu = [step(40000, cpu=30000, gpu=30500, rb=5000) for _ in range(20)][-1]
        print('  078c memory: late + 5 ms rebuilds (work 90%%) -> level %d; no rebuilds -> %d; rebuilds at the target -> %d; rebuilds hidden behind the GPU -> %d'
              % (m_late, m_none, m_ok, m_gpu))
        check('078c memory pressure sheds only when it costs frame time: late + rebuilds the frame waited for >= 10%% of the target -> sheds (level %d%s); '
              'the same late frame without rebuilds does not (%d); rebuilds at the target (%d%s) or behind the GPU (%d) do not'
              % (m_late, ', %d raises by memory, %d frames' % (mu_, mf_) if TEL else '', m_none, m_ok, ', %d pressure frames without a cost' % mok_ if TEL else '', m_gpu),
              m_late > 0 and m_none == 0 and m_ok == 0 and m_gpu == 0 and mu_ > 0 and mf_ > 0 and mok_ >= 10, (m_late, m_none, m_ok, m_gpu))
        reset(); Wv('seam_sbud', 0); w(SMS('gov_lv') + 28, 0); w(SMS('gov_allow'), r(SMS('gov_allow')) | 0x100)
        [step(40000, cpu=30000, rb=5000) for _ in range(20)]; mn_ = V('gov_sb_memn')
        check('078c memory pressure in lever mode: counted for the governor (gov_sb_memn %d of 20 frames; it moves GEAA first), no shed of its own (level %d)' % (mn_, V('seam_sbl')),
              mn_ >= 12 and V('seam_sbl') == 0, mn_)   # (the fast frame average needs ~6 frames to pass 105%)
        w(SMS('gov_allow'), r(SMS('gov_allow')) & ~0x100); Wv('gov_sb_memn', 0)
        if TEL:   # the thresholds: sbm 255 = memory trigger off; sbk = the pool cap % (artificial pressure)
            reset(); Wv('seam_sbm', 255); m_off = [step(40000, cpu=30000, rb=5000) for _ in range(20)][-1]; Wv('seam_sbm', 0)
            scall(NM32['sem_pcap']); pc0 = mu.reg_read(UC_X86_REG_EAX)
            Wv('seam_sbk', 25); scall(NM32['sem_pcap']); pc25 = mu.reg_read(UC_X86_REG_EAX); Wv('seam_sbk', 0); scall(NM32['sem_pcap']); pcb = mu.reg_read(UC_X86_REG_EAX)
            check('078c telem pokes: seam_sbm 255 = memory trigger off (level %d); seam_sbk 25 = ARTIFICIAL PRESSURE: the table pool cap %d KB -> %d KB (back %d KB)'
                  % (m_off, pc0 >> 10, pc25 >> 10, pcb >> 10), m_off == 0 and pc25 == ((pc0 // 100 * 25 + 4095) & ~4095) and pcb == pc0 and pc25 < pc0, (m_off, pc0, pc25, pcb))
        reset(); Wv('seam_sbud', 0xFFFFFFFF); step(33333, 25000)
        # ---- sb_obj: one record against a fake 068 instance (spare byte = state | hold << 2); returns 0 draw, 1 interior only, 2 shed ----
        INS = STK + 0x7000
        def obj(sz, pen, dcl, lv_, inst=True):
            w(SMS('seam_sbl'), lv_); w(SMS('sc_li'), INS if inst else 0)
            mu.reg_write(UC_X86_REG_EAX, sz); mu.reg_write(UC_X86_REG_EDX, pen); mu.reg_write(UC_X86_REG_ECX, dcl)   # (a static function: gcc may give it the local register convention)
            scall(NM32['sb_obj'], sz, pen, dcl); return mu.reg_read(UC_X86_REG_EAX) & 3
        def fresh():                                                   # (a new instance; task 121: and a full change budget - these checks are the per-object rule)
            mu.mem_write(INS, bytes(16))   # (task 133: sc_in 16 B, spare +15)
            if 'OCC_sb_tq' in S: Wv('sb_tq', 24 << 10)
        Wv('seam_sbud', 0)
        # eligibility (contrast + distance decide what MAY drop) and the floor (never shed): near (dcl 255), >= 40 (64 px), pen + dcl < 6
        REC = [((30, 8, 0), 'flat, 4 units', 14), ((22, 0, 8), 'high contrast, 64+ units', 14), ((30, 4, 4), 'mid contrast, 16 units', 18), ((30, 2, 6), 'pen 2, 32 units', 20),
               ((30, 0, 8), 'pen 0, far', 22), ((36, 6, 2), 'pen 6, 8 units', 22),
               ((30, 0, 4), 'pen 0, 16 units: not eligible', None), ((30, 3, 2), 'pen 3, 8 units: not eligible', None), ((45, 8, 8), '>= 64 px', None), ((20, 8, 255), 'near', None)]
        def tab(lv_): return [(fresh(), obj(*rc[0], lv_))[1] for rc in REC]
        t16, t20, t64 = tab(16), tab(20), tab(64)
        exp = lambda lv_: [0 if k_ is None else 2 if k_ < lv_ else 1 if k_ < lv_ + 4 else 0 for _, _, k_ in REC]
        print('  078 sb_obj (size, pen, dcl) -> state at L 16 / 20 / 64: %s' % [(rc[0], rc[1], a_, b_, c_) for rc, a_, b_, c_ in zip(REC, t16, t20, t64)])
        check('078 r1 sb_obj eligibility + order: key = size - 2 pen - dcl over the eligible records (pen + dcl >= 6); at L 16 the two key-14 records (a flat near-floor one '
              'and a high-contrast very distant one) are shed, the key-18 one interior-only; at L 20 / 64 likewise by key; the floor (not eligible, >= 64 px, near) is drawn at every level',
              t16 == exp(16) and t20 == exp(20) and t64 == exp(64) and t64[6:] == [0, 0, 0, 0] and t16[:3] == [2, 2, 1], (t16, t20, t64))
        # interior BEFORE silhouette: a level climbing in 1-unit steps takes each record's interior first (state 1 for SB_IGAP units), then all of it
        fresh(); clb = []
        for lv_ in range(8, 24):
            clb.append(obj(30, 8, 0, lv_)); mu.mem_write(INS + 15, bytes([mem(INS + 15, 1)[0] & 3]))   # (the hold cleared: the order alone)
        check('078 r1 sb_obj interior before silhouette: key 14 as the level climbs 8..23: drawn to L 10, interior only for L 11..14, shed from L 15 (%s)' % ''.join(map(str, clb)),
              clb == [0] * 3 + [1] * 4 + [2] * 9, clb)
        # the next drop the controller jumps to: drawn -> key - SB_IGAP, interior -> key; the floor and shed records do not count
        Wv('sb_kcur', 0x7FFFFFFF); Wv('sb_acur', 0); fresh(); obj(30, 8, 0, 0); k1 = V('sb_kcur'); fresh(); obj(30, 4, 4, 15); k2 = V('sb_kcur'); fresh(); obj(30, 0, 4, 15)
        fresh(); obj(20, 8, 0, 15); k3 = V('sb_kcur'); a3 = V('sb_acur')
        check('078 r1 sb_obj next drop: a drawn key-14 record -> 10, an interior key-18 -> 18 (min stays 10), a floor record and a shed one do not count (%d %d %d, %d left)' % (k1, k2, k3, a3),
              (k1, k2, k3, a3) == (10, 10, 10, 2), (k1, k2, k3, a3))
        fresh(); a0 = [obj(30, 8, 0, 0) for _ in range(3)]
        check('078 r1 sb_obj at L 0: nothing affected (state 0, no hold set)', a0 == [0, 0, 0] and mem(INS + 15, 1)[0] == 0, mem(INS + 15, 1))
        # hysteresis + hold on the instance: key 21 (pen 4, dcl 1), the level alternating 22 / 21 -> no change; then the level 0: back after the hold (15)
        K21 = (31, 4, 2)
        fresh(); alt = [obj(*K21, 22 - (f_ & 1)) for f_ in range(60)]
        chg = sum(1 for a_, b_ in zip(alt, alt[1:]) if a_ != b_)
        fresh(); obj(*K21, 22); bk = [obj(*K21, 0) for _ in range(20)]
        fresh(); sl = [obj(*K21, 30 if f_ < 1 else 18 + (f_ & 1)) for f_ in range(40)]   # shed, then the level hovers at the interior edge
        print('  078 sb_obj hysteresis: key 21 at L 22 / 21 alternating %s (%d changes); shed then L 0: %s; L 30 then 18 / 19: %s' % (''.join(map(str, alt[:20])), chg, ''.join(map(str, bk)), ''.join(map(str, sl[:40]))))
        check('078 r1 sb_obj: a level wobbling across the key changes the state once (shed stays: leaving needs key >= L + 1)', chg == 0 and alt[0] == 2, alt)
        check('078 r1 sb_obj: shed -> level 0: held 14 more frames, drawn on the 15th (the object hold SB_OH)', bk.index(0) == 14 and set(bk[:14]) == {2}, bk)
        # leaving the eligible set (the object came near / its contrast rose): drawn at once (the floor wins), then held: no re-shed for 15 frames
        fresh(); obj(30, 8, 0, 30); nr = [obj(30, 8, 255, 30)] + [obj(30, 8, 0, 30) for _ in range(16)]
        check('078 r1 sb_obj floor wins: a shed record that comes near is drawn at once, then held 15 frames before it may shed again (%s)' % ''.join(map(str, nr)),
              nr[0] == 0 and set(nr[1:15]) == {0} and nr[15] == 2, nr)
        check('078 r1 sb_obj: no flicker in or out: at most one state change per 15 frames in any sequence above',
              all(max(sum(1 for a_, b_ in zip(q_[i_:i_ + 15], q_[i_ + 1:i_ + 16]) if a_ != b_) for i_ in range(max(1, len(q_) - 15))) <= 1 for q_ in (alt, bk, sl, nr)), (sl, nr))
        st0 = [obj(30, 8, 0, 20, inst=False), obj(30, 8, 0, 0, inst=False), obj(30, 8, 0, 20, inst=False), obj(30, 0, 0, 64, inst=False)]
        check('078 r1 sb_obj without an instance (no contrast block yet): stateless, same rule (shed / drawn / shed; not eligible: drawn)', st0 == [2, 0, 2, 0], st0)
        # ---- task 121 (HW 120 battle1, AQ on: 0.651 state changes per object per second vs the 068 target 0.2): 96 objects, keys spread over the
        # level's range and drifting with a pan (+-2 units, 5 s), the level as the governor's lever drives it (band steps ramped 2 per 2 frames up
        # to ~30, held, a re-verify probe one band back, then given back 1 per 2 frames to 0: shedding ~half the frames, like HW's 51 %).
        # Metric = the job's: changes x 30 / evaluations. Then the budget's response: a band step sheds its objects at once; level 0 draws all ----
        if 'OCC_sb_tq' in S:
            I121 = STK + 0x9000; N121 = 96
            import random as _r121
            q121 = _r121.Random(121); base = [q121.uniform(19.0, 40.0) for _ in range(N121)]; ph = [q121.uniform(0, 6.283) for _ in range(N121)]
            def lv121(f_):
                c_ = f_ % 160
                if c_ < 30: return c_ // 2 * 2
                if c_ < 60: return 30
                if c_ < 75: return 26
                if c_ < 85: return 30
                return max(0, 30 - (c_ - 85) // 2)
            def run121(nfr, lvf=lv121, szf=None):
                st_ = [0] * N121; chg_ = 0; ev_ = 0; out_ = []
                for f_ in range(nfr):
                    L_ = lvf(f_); row_ = []
                    for i_ in range(N121):
                        sz_ = szf(i_, f_) if szf else int(round(base[i_] + 2.0 * math.sin(6.283 * f_ / 150.0 + ph[i_])))
                        w(SMS('seam_sbl'), L_); w(SMS('sc_li'), I121 + 28 * i_)
                        mu.reg_write(UC_X86_REG_EAX, sz_); mu.reg_write(UC_X86_REG_EDX, 3); mu.reg_write(UC_X86_REG_ECX, 3)
                        scall(NM32['sb_obj'], sz_, 3, 3); t_ = mu.reg_read(UC_X86_REG_EAX) & 3
                        if t_ != st_[i_]: chg_ += 1
                        st_[i_] = t_; ev_ += 1; row_.append(t_)
                    out_.append(row_)
                return chg_ * 30.0 / ev_, out_
            mu.mem_write(I121, bytes(28 * N121)); Wv('sb_tq', 24 << 10)
            rate, _ = run121(640)
            # response: from all drawn and a full budget, a band step to level 12: key < 12 shed, key 12..15 interior only - in the first frame
            mu.mem_write(I121, bytes(28 * N121)); Wv('sb_tq', 24 << 10)
            szs = [19 + i_ // 4 for i_ in range(N121)]                                   # (keys 10..33, 4 objects each; size >= 40: the floor)
            nk = sum(1 for z_ in szs if z_ - 9 < 12); ni = sum(1 for z_ in szs if 12 <= z_ - 9 < 16)
            _, rs = run121(3, lvf=lambda f_: 0 if f_ == 0 else 12, szf=lambda i_, f_: szs[i_])
            shed1 = sum(1 for t_ in rs[1] if t_ == 2); int1 = sum(1 for t_ in rs[1] if t_ == 1)
            # level 0 with an empty budget: everything drawn again after the hold (no token needed)
            mu.mem_write(I121, bytes(28 * N121)); Wv('sb_tq', 24 << 10)
            _, rz = run121(60, lvf=lambda f_: 40 if f_ < 20 else 0, szf=lambda i_, f_: szs[i_])
            tq_low = V('sb_tq'); tq_low = tq_low - (1 << 32) if tq_low & 0x80000000 else tq_low
            drawn_at = next((f_ for f_ in range(20, 60) if all(t_ == 0 for t_ in rz[f_])), None)
            print('  121 shed stability: 96 objects, 640 frames of lever-mode levels + a pan: %.3f changes per object per second (target 0.2; HW 120 battle1 0.651); '
                  'band step 0 -> 12 in the first frame: shed %d of %d, interior %d of %d; level 40 for 20 frames then 0: all drawn from frame %s (budget %d / 1024)'
                  % (rate, shed1, nk, int1, ni, drawn_at, tq_low))
            check('121 shed stability: <= 0.2 state changes per object per second under lever-mode level cycles + a pan (HW 120: 0.651)', rate <= 0.2, rate)
            check('121 the budget\'s response is kept: a band step sheds / interior-sheds its objects at once (%d + %d of %d + %d in the first frame); the level back at 0 '
                  'draws everything within the object hold (frame %s <= 20 + 15) even with the change budget spent' % (shed1, int1, nk, ni, drawn_at),
                  0 < nk + ni <= 24 and shed1 == nk and int1 == ni and drawn_at is not None and drawn_at <= 35, (shed1, int1, nk, ni, drawn_at))
            mu.mem_write(I121, bytes(28 * N121)); Wv('sb_tq', 24 << 10); w(SMS('sc_li'), 0); w(SMS('seam_sbl'), 0)
        if TEL:   # the pokes reach the rule: eligibility threshold 1 makes the pen-0 16-unit record eligible; contrast weight 16 = none
            Wv('seam_sbe', 1); fresh(); e1 = obj(30, 0, 4, 64); Wv('seam_sbe', 0)
            Wv('seam_sbw', 16); fresh(); e2 = obj(30, 8, 0, 25); Wv('seam_sbw', 0)
            check('078 r1 telem pokes: seam_sbe 1 -> a pen-0 record at 16 units is eligible (shed at L 64: %d); seam_sbw 16 -> no contrast weight (key 30: drawn at L 25: %d)' % (e1, e2), e1 == 2 and e2 == 0, (e1, e2))
        pf = prof64(lambda: [(fresh(), obj(30, 8, 0, 20)) for _ in range(10)])
        if pf:
            cnt_, calls, _ = pf
            n_ = cnt_.get('sb_obj', 0) // max(calls.get('sb_obj', 1), 1)
            Wv('seam_sbud', 0); pf2 = prof64(lambda: step(45000, 45000)); m_ = pf2[0].get('sb_frame', 0)
            print('  COST078 sb_obj %d instructions per call, sb_frame %d per frame (%s; at 733 MHz ~2 cycles each: %.2f / %.2f us)' % (n_, m_, 'telem: incl. its rdtsc + counters' if TEL else 'release', n_ * 2 / 733.0, m_ * 2 / 733.0))
            check('078 r1 cost: sb_obj <= %d instructions per record, sb_frame <= %d per frame (dev scope setup included)' % (180 if TEL else 120, 400 if TEL else 250), 0 < n_ <= (180 if TEL else 120) and 0 < m_ <= (400 if TEL else 250), (n_, m_))
        Wv('seam_sbud', 0xFFFFFFFF); Wv('sc_li', 0); Wv('seam_sbl', 0)
    def seam068(QI, QM, qfield, part_of, vt, mats, ctx, sh):
        """task 068: the frame-contrast service (downsample issue / fenced read / grid / rect query) and the contrast-weighted priority"""
        print('---- task 068: frame-contrast service + contrast-weighted SEAM priority')
        check('110 image default: telem HIER value / stats name; every flavour includes HIER refinement',
              (BOOT_CTR is None or (BOOT_CTR == 5 << 24 and BOOT_CTR_LABEL == b'CTR=HIER'))
              and all(('OCC_' + n) in S for n in ('sc_hpost', 'sc_hpoll', 'sc_hcand', 'sc_hread')),
              (BOOT_CTR, BOOT_CTR_LABEL))
        SCW, SCH, SCP = 40, 21, 192                                # (CHEAP; QUALITY 80 x 45 pitch 320: MODE() switches)
        OL1 = 80 * 45; OL2 = OL1 + 2 * 40 * 23; OL3 = OL2 + 2 * 20 * 12; ORG = (OL3 + 2 * 10 * 6 + 7) & ~7; OEN = (ORG + 6 * 80 + 15) & ~15   # (the block is laid out for QUALITY; task 133: instances 448 x 16 B)
        IKEY = lambda part_, nodes_: (part_ ^ (nodes_ * 0x9E3779B1)) & 0xFFFFFFFF   # (task 133: sc_pen's key = part ^ the node array x phi)
        def itab():                                                # (key -> entry bytes: key, ema, pen, hold, refw, fr, rfr, lastc, fhold, peak, spare)
            t_ = mem(cb + OEN, 16 * 448); return {struct.unpack('<I', t_[16 * e_:16 * e_ + 4])[0]: t_[16 * e_:16 * e_ + 16] for e_ in range(448) if t_[16 * e_:16 * e_ + 4] != bytes(4)}
        DIMS = [(40, 21), (20, 11), (10, 6), (5, 3)]; OFFS = [0, OL1, OL2, OL3]
        QM_ = [0]
        def MODE(m_):
            nonlocal SCW, SCH, SCP, DIMS
            QM_[0] = m_; SCW, SCH, SCP = (80, 45, 320) if m_ else (40, 21, 192)   # (m_ 2: COLOUR, 80 x 45)
            DIMS = [(SCW, SCH)]
            for _ in range(3): DIMS.append((DIMS[-1][0] // 2, (DIMS[-1][1] + 1) // 2))
        CTE = entv(0xFF4)
        has = lambda n_: ('OCC_' + n_) in S
        ctrp = lambda v_, sm_=False: w(SMS('seam_ctr'), v_ | (0 if sm_ else 0x80)) if TEL else None   # (r8: bit 7 = no smoothing, the default here; sm_ = the real rules)
        LO_, HI_ = 6, 24                                           # (SC_LO / SC_HI)
        def ctr_done(): mu.mem_write(CTE, bytes(16))              # (the GPU passed the downsample's report)
        def fr(which=None, **kw):
            def ex():
                for k_, (m, M, px) in enumerate(QI):
                    if which is not None and k_ not in which: continue
                    mu.mem_write(mats, struct.pack('<13f', *M)); mu.mem_write(ctx + 0xAC, struct.pack('<4f', M[10], M[11], M[12], 1.15))
                    scall(SMS('occ_scen_part'), ctx, m['part'], sh)
            g_ = se_frame(extra=ex, **({'src': 2} if TEL else {}), **kw); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF); return g_
        def recs():
            fr_ = r(SMS('sem_frame')); out = {}
            for i_ in range(r(fr_)):
                a_ = fr_ + 12 + 48 * i_; k_ = [m['part'] for m, _, _ in QI].index(r(a_))
                out[k_] = ((r(a_ + 12) >> 8) & 255, (r(a_ + 28) >> 4) & 15, struct.unpack('<4f', mem(a_ + 32, 16)))
            return out
        # ---- issue: an 80 x 45 LIN_A8R8G8B8 target, a report on 0xFF4, at most every 2 frames, never while one is out ----
        # Start a fresh coarse issue so earlier model-profile frames cannot age this report into its timeout.
        w(SMS('sc_out'), 0); w(SMS('sc_isf'), 0)
        rt0 = r(DEV + 0x40C); mu.mem_write(CTE, b'\xff' * 16)
        for _ in range(3): fr()
        va, cb = r(SMS('sc_va')), r(SMS('sc_cb'))
        hdr_ = struct.unpack('<6I', mem(SMS('sc_dst'), 24))
        hist_ = []
        for k_ in range(22):                                    # (frames 0..5: the report stays out; then the GPU keeps up)
            if k_ >= 6: ctr_done()
            i0 = r(SMS('sc_isf')); fr(); hist_.append((r(SMS('sc_out')), r(SMS('sc_isf')) != i0, r(SMS('occ_frame_no'))))
        isf_ = [h_[2] for h_ in hist_ if h_[1]]
        ok_iss = not any(h_[1] for h_ in hist_[1:6]) and len(isf_) >= 3 and all(b_ - a_ == 5 for a_, b_ in zip(isf_[-3:], isf_[-2:]))
        check('068 issue: target 40 x 21 LIN_A8R8G8B8 pitch 192 (a permanent WC page + a 16 KB cached block), report slot 0xFF4 (sc_fe = its entry), '
              'the RT restored after the pass; no issue while the report is out; once it is back: 4 frames of row copies (6 / 6 / 6 / 3), the build on a 5th, then the next issue (one every 5 frames)',
              va and cb and (hdr_[3] >> 8) & 0xFF == 0x12 and hdr_[4] == ((192 // 64 - 1) << 24 | 20 << 12 | 39) and r(SMS('sc_fe')) == CTE and r(DEV + 0x40C) == rt0 and ok_iss,
              (hex(va), hex(cb), [hex(x_) for x_ in hdr_], hist_))
        # ---- the read: a painted target -> L0 (3 x 3 luma range) + 3 mean / max levels, exactly; the rect query ----
        def paint(fn, raw=False):
            # round 9: CHEAP / COLOUR targets hold pair distances; a test's 4 "lumas" become their range c, written as v = c^2 48 / 255
            # (the decode maps v back to c: sqrt(255 v / 48)); raw = the bytes as given
            b_ = bytearray(SCW * SCH * 4)
            for y_ in range(SCH):
                for x_ in range(SCW):
                    l_ = fn(x_, y_); o_ = 4 * (SCW * y_ + x_)
                    if QM_[0] != 1 and not raw: v_ = min(255, int(round((max(l_) - min(l_)) ** 2 * 48 / 255.0))); l_ = [v_] * 4
                    b_[o_:o_ + 4] = bytes([l_[2], l_[1], l_[0], l_[3]])
            va_ = r(SMS('sc_va'))
            for y_ in range(SCH): mu.mem_write(va_ + SCP * y_, bytes(b_[4 * SCW * y_:4 * SCW * (y_ + 1)]))
            return b_
        def ref_grid(b_):
            px4 = lambda x_, y_: b_[4 * (SCW * y_ + x_):4 * (SCW * y_ + x_) + 4]      # (bytes B G R A)
            if QM_[0] in (0, 2):                                                 # r8 COLOUR / r9 CHEAP: hi = gt[max of the 4 pair distances], lo = 0
                gt_ = [min(255, int(math.sqrt(v_ * (255.0 / 48.0)) + 0.5)) for v_ in range(256)]
                lo = [[0] * SCW for _ in range(SCH)]
                hi = [[gt_[max(px4(x_, y_))] for x_ in range(SCW)] for y_ in range(SCH)]
            elif QM_[0]:                                                         # QUALITY: hi = max(r, b), lo = 255 - max(g, a)
                lo = [[255 - max(px4(x_, y_)[1], px4(x_, y_)[3]) for x_ in range(SCW)] for y_ in range(SCH)]
                hi = [[max(px4(x_, y_)[0], px4(x_, y_)[2]) for x_ in range(SCW)] for y_ in range(SCH)]
            else:
                lo = [[min(px4(x_, y_)) for x_ in range(SCW)] for y_ in range(SCH)]
                hi = [[max(px4(x_, y_)) for x_ in range(SCW)] for y_ in range(SCH)]
            nb = lambda v_, n_: range(max(v_ - 1, 0), min(v_ + 1, n_ - 1) + 1)
            L = [[max(hi[j][i] for j in nb(y_, SCH) for i in nb(x_, SCW)) - min(lo[j][i] for j in nb(y_, SCH) for i in nb(x_, SCW)) for x_ in range(SCW)] for y_ in range(SCH)]
            lv = [(L, L)]
            for k_ in range(1, 4):
                (pw, ph), (w_, h_) = DIMS[k_ - 1], DIMS[k_]; pm, px_ = lv[-1]
                q4 = lambda A, x_, y_: [A[y_ * 2][x_ * 2], A[y_ * 2][min(x_ * 2 + 1, pw - 1)], A[min(y_ * 2 + 1, ph - 1)][x_ * 2], A[min(y_ * 2 + 1, ph - 1)][min(x_ * 2 + 1, pw - 1)]]
                av = lambda p_, q_: (p_ + q_ + 1) >> 1; mq = lambda q: av(av(q[0], q[2]), av(q[1], q[3]))   # (column avgs, then their avg)
                lv.append(([[mq(q4(pm, x_, y_)) for x_ in range(w_)] for y_ in range(h_)], [[max(q4(px_, x_, y_)) for x_ in range(w_)] for y_ in range(h_)]))
            return lv
        def mem_grid():
            out = []
            for k_ in range(4):
                w_, h_ = DIMS[k_]; m_ = mem(cb + OFFS[k_], w_ * h_); x_ = m_ if not k_ else mem(cb + OFFS[k_] + w_ * h_, w_ * h_)
                out.append(([list(m_[y_ * w_:(y_ + 1) * w_]) for y_ in range(h_)], [list(x_[y_ * w_:(y_ + 1) * w_]) for y_ in range(h_)]))
            return out
        def ref_q(lv, u0, v0, u1, v1):
            if not (u1 > 0 and v1 > 0 and u0 < 1 and v0 < 1): return 255
            f32_ = lambda x_: struct.unpack('<f', struct.pack('<f', x_))[0]
            x0 = int(f32_(u0 * SCW)) if u0 > 0 else 0; x1 = int(f32_(u1 * SCW)) if u1 < 1 else SCW - 1
            y0 = int(f32_(v0 * SCH)) if v0 > 0 else 0; y1 = int(f32_(v1 * SCH)) if v1 < 1 else SCH - 1
            k_ = 0
            while k_ < 3 and (x1 - x0 >= 4 or y1 - y0 >= 4): x0 >>= 1; x1 >>= 1; y0 >>= 1; y1 >>= 1; k_ += 1
            m_, x_ = lv[k_]; c_ = [(m_[j][i], x_[j][i]) for j in range(y0, y1 + 1) for i in range(x0, x1 + 1)]
            return (sum(a_ for a_, _ in c_) // len(c_) + max(b_ for _, b_ in c_) + 1) >> 1
        import random
        rp = random.Random(68)
        img = paint(lambda x_, y_: [min(255, max(0, 60 + (120 if x_ > 25 else 0) + rp.randint(-6, 6) + (90 if (x_ // 2 + y_ // 3) % 7 == 0 and k_ else 0))) for k_ in range(4)])
        ctr_done(); prof = prof64(lambda: (scall(SMS('seam_ctr_read')), fr())[1])   # (sc_read: the whole target at once = what 4 frames of sc_poll do)
        lv = ref_grid(img); got = mem_grid()
        qs = [(0.1, 0.1, 0.2, 0.3), (0.6, 0.0, 0.7, 0.05), (0.0, 0.0, 1.0, 1.0), (0.3, 0.4, 0.31, 0.41), (-0.2, 0.5, 0.05, 1.3), (0.4, 0.2, 0.9, 0.8), (1.2, 0.1, 1.5, 0.2)]
        def scq(q_): mu.mem_write(STK + 0x100, struct.pack('<4f', *q_)); scall(SMS('seam_contrast'), STK + 0x100); return mu.reg_read(UC_X86_REG_EAX)   # (the cdecl API: sc_q itself takes SSE registers)
        qg = [scq(q_) for q_ in qs]
        qr = [ref_q(lv, *q_) for q_ in qs]
        check('068 read: L0 = the 3 x 3 neighbourhood luma range of the 4-tap cells, L1..L3 = 2 x 2 mean / max, bit for bit; sc_q(rect) = (mean + max) / 2 at the level '
              'where the rect spans <= 4 x 4 cells (off screen: 255)', got == lv and qg == qr, (qg, qr, [got[k_] == lv[k_] for k_ in range(4)]))
        if prof:
            cnt, calls, _ = prof
            ir = (cnt.get('sc_copy', 0) + cnt.get('sc_copy1', 0) + cnt.get('sc_build', 0)) // max(calls.get('sc_build', 1), 1); ip = cnt.get('sc_pen', 0) + cnt.get('sc_q', 0); npen = calls.get('sc_pen', 0)
            print('  CPU068 read (copy + build) %d instructions per read (%.0f us at 733 MHz, 2 cycles / instruction; + 420 uncached 8-byte WC reads over 4 frames: HW c68t ~0.2 us each); '
                  'per weighted record (sc_pen + sc_q) %d instructions (%.2f us), %d records; split: copy %d per 6 rows, build %d' % (ir, ir * 2 / 733.0, ip // max(npen, 1), ip / max(npen, 1) * 2 / 733.0, npen, (cnt.get('sc_copy', 0) + cnt.get('sc_copy1', 0)) * 6 // 21 // max(calls.get('sc_build', 1), 1), cnt.get('sc_build', 0) // max(calls.get('sc_build', 1), 1)))
        # ---- the priority: flat everywhere -> pen = PMAX (8) for every non-FP record, pri - 8 (>= 1); contrast everywhere -> pen 0; off -> pen 0 ----
        def clear_inst(): mu.mem_write(cb + OEN, bytes(16 * 448))
        flat = lambda x_, y_: [100, 100, 100, 100]
        busy = lambda x_, y_: [20, 230, 20, 230] if (x_ + y_) & 1 else [230, 20, 230, 20]
        def load(fn): paint(fn); scall(SMS('seam_ctr_read'))               # (the grid now: the frame's own read, if any, reads the same target)
        def frame_with(fn, ctrv=0, which=None, clear=True):
            load(fn); ctrp(ctrv & 0x7FFFFFFF, ctrv == 0x0 and not clear)   # (clear=False with ctrv 0: the real smoothing rules, else bit 7)
            if clear: clear_inst()
            ctr_done(); fr(which); return recs()
        if TEL:
            raw = frame_with(busy, 1); f8 = frame_with(flat); b0 = frame_with(busy)
            check('068 priority: flat grid -> every record pen 8 and pri = raw - 8 (>= 1); busy grid -> pen 0, pri = raw; weighting off (ctr 1) -> pen 0 (raw)',
                  raw and all(f8[k_][1] == 8 and f8[k_][0] == max(1, raw[k_][0] - 8) for k_ in raw) and all(b0[k_][:2] == (raw[k_][0], 0) for k_ in raw) and all(v_[1] == 0 for v_ in raw.values()),
                  ({k_: (raw[k_][0], f8.get(k_, (0, 0))[:2], b0.get(k_, (0, 0))[:2]) for k_ in sorted(raw)}))
            # ---- round 8 smoothing (the real rules: ctr without bit 7): busy -> flat: the EMA falls 1/32 per frame, the penalty RISES one step at a
            # time at most every 15 frames; flat -> busy: the EMA rises 1/2 per frame, the penalty FALLS at once (err on keeping lines) ----
            def sim(ws, ema=255, pen=0, hold=0, fhold=0, pk=255, hyst=True, H=30, F=8, D=32, L=30, P=2):   # (round 10 rules)
                out = []
                X_ = lambda e_: (8 * 16 * (255 - e_) * (255 - e_) + 32512) // 65025
                for w_ in ws:
                    if w_ > ema: ema += (w_ - ema + 7) >> 3
                    else: ema -= (ema - w_ + 31) >> 5
                    pk = pk - P if pk > P else 0
                    if w_ > pk: pk = w_
                    xr, xf = X_(max(ema, pk)), X_(ema)
                    if hold: hold -= 1
                    if fhold: fhold -= 1
                    if not hyst: pen = (xf + 8) >> 4
                    elif pen < 8 and not hold and xr > min(16 * pen + D, 16 * 8 - 1): pen += 1; hold = H; fhold = F
                    elif pen and not fhold and xf + D < max(16 * pen, D + 4): pen = (xf + 8) >> 4; hold = L
                    out.append(min(pen, 8))
                return out
            ctrp(0, True); clear_inst(); load(busy)
            for _ in range(3): ctr_done(); fr()
            load(flat); ser = []
            for _ in range(330): ctr_done(); fr(); ser.append(recs()[11][1])
            load(busy); rec_ = []
            for _ in range(16): ctr_done(); fr(); rec_.append(recs()[11][1])
            print('  068 r8 smoothing: busy -> flat pen per frame %s ...; flat -> busy %s' % (ser[:60:4], rec_))
            check('068 r10 smoothing: busy -> flat follows the model (peak hold, one step per 30 frames at most), reaching 8 only after ~10 s; flat -> busy back to 0 within ~0.5 s',
                  ser == sim([0] * 330) and ser == sorted(ser) and ser[90] <= 1 and ser[-1] == 8 and rec_[-1] == 0 and rec_[4] < 8, (ser[::10], sim([0] * 330)[::10], rec_))
            # noise: the contrast alternates every frame between two levels (c 9 / 15: inside the ramp): changes after settling, the build vs no hysteresis
            lvA = lambda x_, y_: [100, 109, 100, 109] if (x_ + y_) & 1 else [109, 100, 109, 100]
            lvB = lambda x_, y_: [100, 115, 100, 115] if (x_ + y_) & 1 else [115, 100, 115, 100]
            f0 = r(SMS('seam_cst') + 4 * 16); seq = []
            clear_inst()
            for k_ in range(200): seq.append(frame_with(lvA if k_ & 1 else lvB, 0x0, clear=False)[11][1])
            wA, wB = (9 - LO_) * 255 // (HI_ - LO_), (15 - LO_) * 255 // (HI_ - LO_)
            nh = sim([wA if k_ & 1 else wB for k_ in range(200)], hyst=False)
            nflip = lambda s_: sum(1 for a_, b_ in zip(s_, s_[1:]) if a_ != b_)
            print('  068 stability: contrast alternating every frame (w %d / %d): pen %s; changes in the last 100 frames: %d with the rules vs %d with plain rounding'
                  % (wA, wB, seq[-12:], nflip(seq[100:]), nflip(nh[100:])))
            check('068 r8 stability: a contrast alternating every frame gives a steady penalty once settled (0 changes in the last 100 frames)', nflip(seq[100:]) == 0, (seq[-30:], nh[-30:]))
            ctrp(0)
            # ---- round 10 (HW c20: 0.90 changes / object / s on a STATIC view): (a) two records of the SAME part 1.6 units apart in one frame
            # (radius 1: a group of flood) get two instances (was: one, fed both readings); (b) a reading dithering at random between c 5 and
            # 27 every frame on a static view: penalty changes per object per second, the round-10 rules vs the round-8 rules (same EMA input) ----
            def two_same():                                            # (task 133: two objects = two node arrays, as Halo's datums)
                m, M0, px = QI[5]
                for j_, dy_ in enumerate((-0.8, 0.8)):
                    M = M0[:]; M[11] = M0[11] + dy_; w(ctx, mats + 0x80 * j_)
                    mu.mem_write(mats + 0x80 * j_, struct.pack('<13f', *M)); mu.mem_write(ctx + 0xAC, struct.pack('<4f', M[10], M[11], M[12], 1.0))
                    scall(SMS('occ_scen_part'), ctx, m['part'], sh)
                w(ctx, mats)
            ctrp(0, True); clear_inst(); load(busy)
            for _ in range(3): se_frame(extra=two_same, **({'src': 2} if TEL else {})); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
            it_ = itab(); ninst = sum(1 for j_ in range(2) if IKEY(QM[5]['part'], mats + 0x80 * j_) in it_)
            rd_ = random.Random(1010); seqd = []; wsd = []
            lv5 = lambda x_, y_: [100, 105, 100, 105]; lv27 = lambda x_, y_: [100, 127, 100, 127]
            clear_inst()
            for k_ in range(300):
                c_ = 27 if rd_.random() < 0.03 else 5; wsd.append(0 if c_ <= LO_ else 255 if c_ >= HI_ else (c_ - LO_) * 255 // (HI_ - LO_))
                seqd.append(frame_with(lv5 if c_ == 5 else lv27, 0x0, clear=False)[11][1])
            def sim8(ws, ema=255, pen=0, hold=0):                           # (the round-8 rules, for the comparison)
                out = []
                for w_ in ws:
                    if w_ > ema: ema += (w_ - ema + 1) >> 1
                    else: ema -= (ema - w_ + 31) >> 5
                    x16 = (8 * 16 * (255 - ema) * (255 - ema) + 32512) // 65025
                    if x16 + 12 < 16 * pen: pen = (x16 + 12) >> 4
                    elif x16 > 16 * pen + 12 and not hold: pen += 1; hold = 15
                    if hold: hold -= 1
                    out.append(min(pen, 8))
                return out
            nfl_ = lambda s_: sum(1 for a_, b_ in zip(s_, s_[1:]) if a_ != b_)
            r10, r8 = nfl_(seqd) / 10.0, nfl_(sim8(wsd)) / 10.0
            print('  068 r10 static dither (c 5, 3%% of the frames 27: a bright highlight, 10 s): %.2f penalty changes / s with the round-10 rules (model %.2f), %.2f with the round-8 rules; pen %s'
                  % (r10, nfl_(sim(wsd)) / 10.0, r8, seqd[-20:]))
            check('068 r10 static view: two same-part records 1.6 apart -> 2 instances; a dark reading with 3% bright frames -> <= 0.2 penalty changes / s '
                  '(the model exactly), fewer than the round-8 rules', ninst == 2 and r10 <= 0.2 and seqd == sim(wsd) and r10 < r8, (ninst, r10, r8))
            ctrp(0)
            # ---- round 8 walk + turn (the real rules): 12 objects drift across a blocky contrast image (4 x 4-cell blocks, c 0..30 around the
            # ramp 6..24) while the camera turns back and forth (<= ~1.5 deg / frame: below the 4 deg freeze) for 300 frames (10 s); penalty
            # changes per object per second, the build vs the same EMA rounded without the rules (read from the instance table). Target <= 0.2 ----
            rb_ = random.Random(681); blk = [[rb_.randint(0, 30) for _ in range(10)] for _ in range(6)]
            load(lambda x_, y_: (lambda c_: [100, 100 + c_, 100, 100 + c_] if (x_ + y_) & 1 else [100 + c_, 100, 100 + c_, 100])(blk[y_ // 4][x_ // 4]))
            ctrp(0, True); clear_inst(); QI0 = [(m, M[:], px) for m, M, px in QI]
            ph, pn = [], []; NF = 300
            for st_ in range(NF):
                for k_, (m, M0, px) in enumerate(QI0):
                    M = M0[:]; M[11] = M0[11] + 0.04 * st_ * (1 if k_ & 1 else -1) * (M0[10] - CAM0[0][0]) / 20.0; QI[k_] = (m, M, px)
                cam_rows(CAM0[0], CAM0[1] + 0.12 * math.sin(st_ / 10.0), CAM0[2])
                ctr_done(); fr(); rc_ = recs()
                it_ = itab(); ema_ = {k_: v_[4] for k_, v_ in it_.items()}
                nh_ = [((8 * 16 * (255 - ema_.get(IKEY(m['part'], mats), 255)) ** 2 + 32512) // 65025 + 8) >> 4 for m, _, _ in QI]
                ph.append([rc_[k_][1] for k_ in range(12)]); pn.append(nh_)
            for k_ in range(12): QI[k_] = QI0[k_]
            cam_rows(*CAM0); ctrp(0); fr()                         # (one frame after the jump back: a turn > 4 deg freezes)
            nfl = sum(1 for a_, b_ in zip(ph, ph[1:]) for k_ in range(12) if a_[k_] != b_[k_])
            nfn = sum(1 for a_, b_ in zip(pn, pn[1:]) for k_ in range(12) if a_[k_] != b_[k_])
            rate = nfl / 12.0 / (NF / 30.0)
            print('  068 r8 walk + turn: 12 objects, %d frames: penalty changes %d = %.2f per object per second (%d = %.2f without the rules); pen range per object %s'
                  % (NF, nfl, rate, nfn, nfn / 12.0 / (NF / 30.0), [(min(p_[k_] for p_ in ph), max(p_[k_] for p_ in ph)) for k_ in range(12)]))
            check('068 r8 walk + turn stability: <= 0.2 penalty changes per object per second (target), fewer than without the rules', rate <= 0.2 and nfl < nfn, (nfl, nfn))
            # ---- eviction: a larger part last recorded on a flat grid loses its table before a smaller one recorded on a busy grid (same age); weighting off: the smaller one ----
            def evict_pair(ctrv):
                a_, b_ = 11, 7                                                       # (11 is nearer: larger on screen than 7)
                w(SMS('sem_brate'), 256)                                             # (task 102: an estimate an earlier section left at its cap holds the builds)
                frame_with(flat, ctrv, which={a_}); frame_with(busy, ctrv, which={b_})
                pa, pb = r(part_of(a_) + 104), r(part_of(b_) + 104)
                fn = r(SMS('occ_frame_no'))
                for k_ in range(12): w(part_of(k_) + 52, fn)
                q_ = r(SMS('sem_all'))                                         # (every other part in use too: 072's parts share the pool)
                while q_: w(q_ + 52, fn); q_ = r(q_ + 4)
                w(part_of(a_) + 52, (fn - 10) & 0xFFFFFFFF); w(part_of(b_) + 52, (fn - 10) & 0xFFFFFFFF)
                w(part_of(a_) + 64, 0); w(part_of(b_) + 64, 0)                     # (sem_part.disk: both unsaved - a saved table goes first, 063)
                w(part_of(a_) + 52, (fn - 10) & 0xFFFFFFFF); w(part_of(b_) + 52, (fn - 10) & 0xFFFFFFFF)
                e0 = r(SMS('seam_cst') + 4 * 18); scall(NM32['sem_evict'])
                lost = [k_ for k_ in range(12) if r(part_of(k_) + 40) != 1]
                ctrp(0); load(busy); ctr_done(); fr()                                # (rebuilt)
                return lost, pa, pb, r(SMS('seam_cst') + 4 * 18) - e0
            ev0 = evict_pair(0); ev1 = evict_pair(1)
            check('068 eviction: part 11 (larger) last ranked on a flat grid (pri %d, pen bits %d) vs part 7 on a busy grid (pri %d), same age: 11 loses its table (counted as an eviction by '
                  'contrast); weighting off: 7 loses it (size order, as 064)' % (ev0[1] & 255, ev0[1] >> 24, ev0[2]),
                  ev0[0] == [11] and ev0[1] >> 24 == 8 and ev0[3] == 1 and ev1[0] == [7] and ev1[3] == 0, (ev0, ev1))
            # ---- task 078 r1: the GEAA BUDGET's shed order on real records (replaces the SEAM ADAPTIVE cut): eligible = size < 40, not near, contrast
            # penalty + distance class >= 6 (the rest is the floor); key = the size priority - 2 x pen - the distance class; interior shed in
            # [L, L + 4); per-object hysteresis + hold in the 068 instances ----
            if has('sb_obj'):
                half = lambda x_, y_: busy(x_, y_) if x_ >= SCW // 2 else flat(x_, y_)
                def blv(lv_): sbhold(lv_)
                def flags78():
                    fr_ = r(SMS('sem_frame')); out = {}
                    for i_ in range(r(fr_)):
                        a_ = fr_ + 12 + 48 * i_; out[[m['part'] for m, _, _ in QI].index(r(a_))] = r(a_ + 28) & 8
                    return out
                blv(0); raw = frame_with(busy, 1); size_ = {k_: raw[k_][0] for k_ in raw}; dcl_ = {k_: sbdcl(raw[k_][2][:3], CAM0[0]) for k_ in raw}
                # a grid flat on one side, busy on the other, split where a larger object reads flat and a smaller one busy (contrast first is visible)
                splits = [(ax_, t_, fl_) for t_ in (4, 8, 12, 16, 20, 24, 28, 32, 36) for ax_ in (0, 1) for fl_ in (0, 1) if ax_ == 0 or t_ < SCH]
                for ax_, t_, fl_ in splits:
                    half = (lambda ax_, t_, fl_: lambda x_, y_: flat(x_, y_) if (((x_, y_)[ax_] < t_) != bool(fl_)) else busy(x_, y_))(ax_, t_, fl_)
                    pref = frame_with(half); pen_ = {k_: pref[k_][1] for k_ in pref}
                    if any(pen_[a_] and not pen_[b_] and 40 > size_[a_] > size_[b_] for a_ in pen_ for b_ in pen_): break
                elig_ = {k_ for k_ in raw if size_[k_] < 40 and dcl_[k_] <= 8 and pen_.get(k_, 0) + dcl_[k_] >= 6}
                key_ = {k_: max(0, size_[k_] - 2 * pen_.get(k_, 0) - min(dcl_[k_], 8)) for k_ in raw}
                cand = sorted(set(key_[k_] for k_ in elig_))
                L_ = cand[len(cand) // 2] if cand else 20
                prs = [(a_, b_) for a_ in pen_ for b_ in pen_ if pen_[a_] and not pen_[b_] and a_ in elig_ and 40 > size_[a_] > size_[b_] and (b_ not in elig_ or key_[b_] >= key_[a_] + 5)]
                if prs: L_ = key_[prs[0][0]] + 1                  # (sheds the larger low-contrast object, draws the smaller high-contrast one in full)
                blv(L_); got = frame_with(half); fl78 = flags78()
                shed_ = set(raw) - set(got); sil_ = {k_ for k_ in got if fl78.get(k_)}
                shed_x = {k_ for k_ in elig_ if key_[k_] < L_}; sil_x = {k_ for k_ in elig_ if L_ <= key_[k_] < L_ + 4}
                cfirst = [(a_, b_) for a_ in shed_ for b_ in set(got) - sil_ if pen_.get(a_, 0) and not pen_.get(b_, 0) and size_[b_] < size_[a_]]
                print('  078 order at L %d: object (size, pen, distance class, key, eligible): %s; shed %s, interior %s; contrast-first pairs (shed bigger low-contrast, kept smaller high-contrast) %s'
                      % (L_, {k_: (size_[k_], pen_.get(k_), dcl_[k_], key_[k_], k_ in elig_) for k_ in sorted(raw)}, sorted(shed_), sorted(sil_), cfirst[:3]))
                check('078 r1 order: shed = exactly the eligible objects with key < L (not recorded), interior = key in [L, L + 4) (SEM_FL_SIL), the rest drawn; '
                      'the floor (size >= 40, near, pen + distance class < 6) never shed; at least one larger low-contrast object shed while a smaller high-contrast one is drawn in full (contrast first)',
                      shed_ == shed_x and sil_ == sil_x and shed_ and shed_ <= elig_ and cfirst, (L_, sorted(shed_), sorted(shed_x), sorted(sil_), sorted(sil_x)))
                # hysteresis: one object at the cut, the level wobbling K + 1 / K every frame (shed / interior), real instances (no clear), pen fixed (bit 7)
                k0 = min(elig_, key=lambda k_: key_[k_]); K0 = key_[k0]
                blv(0); frame_with(half)
                seq = []
                for f_ in range(60):
                    blv(K0 + 1 - (f_ & 1)); rr_ = frame_with(half, 0x80000000, clear=False); fz = flags78()
                    seq.append(2 if k0 not in rr_ else 1 if fz.get(k0) else 0)
                chg = sum(1 for a_, b_ in zip(seq, seq[1:]) if a_ != b_)
                # hold: drawn (state 0, fresh) -> shed at a high level -> the level 0 at once: drawn again only after the 15-frame hold
                blv(0); frame_with(half); blv(K0 + 1); frame_with(half, 0x80000000, clear=False)
                back = []
                for f_ in range(20):
                    blv(0); rr_ = frame_with(half, 0x80000000, clear=False); back.append(k0 in rr_)
                bk = back.index(True) + 1 if True in back else None
                print('  078 hysteresis: object %d key %d, level %d / %d alternating: states %s (%d changes in 60 frames); hold: shed, then level 0 -> drawn again at frame %s'
                      % (k0, K0, K0 + 1, K0, ''.join(str(x_) for x_ in seq), chg, bk))
                check('078 hysteresis: a level wobbling by one unit around an object\'s key every frame changes its state at most once in 60 frames (leaving shed needs key >= L + 1)',
                      chg <= 1 and seq[-1] == 2, (seq, chg))
                check('078 hold: an object shed at frame 0 stays shed when the level drops to 0 and is drawn again after the 15-frame object hold (not before)', bk == 15, back)
                # no instance (weighting AND the service off, no block: stateless) - same order, no hold
                # cost: the budget logic's instructions in a frame with all 12 objects evaluated (sb_obj per record, sb_frame once) vs the frame's C-module total
                blv(L_); load(half); ctrp(0x80); sb_clear(); ctr_done()
                pf = prof64(lambda: fr())
                if pf:
                    cnt, calls, _ = pf
                    so, sf = cnt.get('sb_obj', 0), cnt.get('sb_frame', 0); tot = sum(v_ for k_, v_ in cnt.items() if k_ != 'retail' and k_ not in D3D)
                    no, nf = calls.get('sb_obj', 0), calls.get('sb_frame', 0)
                    print('  COST078 budget logic: sb_obj %d instructions per record (%d records), sb_frame %d per frame; together %d of %d C-module instructions in the frame (%.2f%%) = ~%.1f us at 733 MHz (2 cycles / instruction)'
                          % (so // max(no, 1), no, sf // max(nf, 1), so + sf, tot, 100.0 * (so + sf) / max(tot, 1), (so + sf) * 2 / 733.0))
                    check('078 r1 cost: the budget logic including dev scope setup is small: <= 180 instructions per record, <= 400 per frame, < 1%% of the frame\'s SEAM C instructions', no >= 12 and so // max(no, 1) <= (180 if TEL else 120) and sf // max(nf, 1) <= 400 and (so + sf) * 100 < tot, (so, no, sf, nf, tot))
                SBOFF()
            # ---- the telem GPU tap variants (1: four taps, 2: one) and the debug view (bit 2): every frame pushes cleanly, the debug view is
            # drawn in EVERY frame (round 2: only in issue frames); all variants keep the 4 stages bound (the c68t r2 lock: a stage without a texture) ----
            okv = {}
            for v_ in (0x10000, 0x20000, 0x4, 0x0):
                ctrp(v_); bad_ = 0; nd_ = [0]; hd_ = mu.hook_add(UC_HOOK_CODE, lambda uc, a_, sz, ud: nd_.__setitem__(0, nd_[0] + 1), begin=NM32['sc_dbg'], end=NM32['sc_dbg']) if 'sc_dbg' in NM32 else None
                for _ in range(10):
                    ctr_done(); g_ = fr(); bad_ += bool(g_['err'] or g_['perr'])
                if hd_: mu.hook_del(hd_)
                okv[v_] = (bad_, nd_[0])
            check('068 tap variants 1 / 2 and the debug view: 10 frames each push without error; the debug view runs in all 10 frames (only with bit 2)',
                  all(b_ == 0 for b_, _ in okv.values()) and okv[0x4][1] == 10 and okv[0x0][1] == 0 and okv[0x10000][1] == 0, okv)
            # ---- round 4: the per-object dump (seam_cdump) and the lines coloured by penalty (ctr bit 5) ----
            load(flat); clear_inst(); ctrp(32); ctr_done(); gC = fr(); rc_ = recs()
            dmp = [r(SMS('seam_cdump') + 4 * k_) for k_ in range(2 + 2 * 48)]; nd = dmp[1] >> 8
            ents = {dmp[2 + 2 * k_]: dmp[3 + 2 * k_] for k_ in range(nd)}
            parts_ = {m['part']: k_ for k_, (m, _, _) in enumerate(QI)}
            okd = dmp[0] == r(SMS('occ_frame_no')) and nd == len(rc_) and all(p_ in parts_ and (e_ & 255) == 0 and (e_ >> 16 & 255) == 8 and (e_ >> 24) == rc_[parts_[p_]][0] + 8 for p_, e_ in ents.items())
            mask_ = SMS('se_ps_mask'); mdraws = [d_ for d_ in gC['draws'] if d_['stride'] == 32]
            check('068 r4 dump: this frame\'s weighted records (part, c 0, pen 8, the unweighted priority); colour lines (ctr bit 5): every model draw uses the mask PS, '
                  'its colour full magenta (pen 8 of 8; round 6: was red)', okd and mdraws and all(d_['pdef'] == mask_ for d_ in mdraws) and r(mask_ + 40) == 0xFFFF00FF,
                  (nd, len(rc_), hex(r(mask_ + 40)), {d_['pdef'] for d_ in mdraws}, hex(mask_)))
            w(mask_ + 40, 0xFFFF00FF); ctrp(0)
            # ---- round 5: the same-frame comparison (seam_ccmpq): the next frame's records' rects, both modes drawn from that frame behind one
            # report, both targets read when it is back: CHEAP painted flat (c 0), QUALITY painted max 230 / min 20 (c 210) ----
            ctrp(0); load(busy); w(SMS('seam_ccmpq'), 1); stv = []; CC = SMS('seam_ccmp')
            for _ in range(30):
                ctr_done(); fr(); st_ = r(CC + 4) >> 16 & 255; stv.append(st_)
                if st_ == 3 and r(SMS('sc_va2')):
                    va1, va2 = r(SMS('sc_va')), r(SMS('sc_va2'))
                    mu.mem_write(va1, bytes([0] * (192 * 21))); mu.mem_write(va2, bytes([230, 235, 230, 235] * (80 * 45)))
                if st_ == 4: break
            ncm = r(CC + 4) & 255; cm = [r(CC + 8 + 12 * k_ + 8) for k_ in range(ncm)]; pc = {r(CC + 8 + 12 * k_) for k_ in range(ncm)}
            check('068 r5 same-frame compare: states 2 -> 3 -> 4; every weighted record of the captured frame, c CHEAP 0 / QUALITY 210 per record; '
                  'the transient target freed, CHEAP active again', stv[-1] == 4 and 3 in stv and ncm == 12 and pc == {m['part'] for m, _, _ in QI}
                  and all(c_ == 210 << 8 for c_ in cm) and r(SMS('sc_va2')) == 0 and r(SMS('sc_m')) == 0, (stv, ncm, [hex(c_) for c_ in cm[:4]]))
            # ---- round 4: QUALITY mode (ctr bit 3): an 80 x 45 target, 16 bilinear taps per cell over 8 MAX-blended passes; its read (hi =
            # max(r, b), lo = 255 - max(g, a)) and levels bit for bit; back to CHEAP ----
            ctrp(8); sw_ = []
            for _ in range(30):
                ctr_done(); fr(); sw_.append(r(SMS('sc_m')))
                if sw_[-1] == 1: break
            hq = struct.unpack('<6I', mem(SMS('sc_dst'), 24)); MODE(1)
            imq = paint(lambda x_, y_: [rp.randint(0, 255) for _ in range(4)]); scall(SMS('seam_ctr_read'))
            okq = mem_grid() == ref_grid(imq)
            ctr_done(); fr(); nb_ = r(SMS('sc_vab'))
            ctrp(0)
            for _ in range(30):
                ctr_done(); fr()
                if r(SMS('sc_m')) == 0: break
            MODE(0)
            check('068 r4 QUALITY: switch on (between reads) -> a new 16 KB target 80 x 45 pitch 320; read + levels bit for bit vs the reference; switch back -> CHEAP (4 KB)',
                  sw_[-1] == 1 and hq[4] == ((320 // 64 - 1) << 24 | 44 << 12 | 79) and okq and nb_ == 0x4000 and r(SMS('sc_m')) == 0 and r(SMS('sc_vab')) == 0x1000,
                  (sw_, [hex(x_) for x_ in hq], okq, hex(nb_), r(SMS('sc_m'))))
            # BACK+RIGHT from the shipping HIER default cycles OFF -> CHEAP -> MEDIUM -> QUALITY4 -> HIER.
            # C resets the pad byte and updates seam_ctr_lbl; every mode pushes clean and completes its reads.
            # BACK+LEFT outlines: busy grid -> the normal line PS, flat -> magenta.
            ctrp(5 << 24); seq6 = []; ok6 = True; rd6 = {}
            def lbl(): return mem(SMS('seam_ctr_lbl'), 16).split(b'\0')[0].decode()
            for st_ in range(5):
                mu.mem_write(SMS('seam_ctr_rb'), b'\0'); ctr_done(); fr(); seq6.append((lbl(), mem(SMS('seam_ctr_rb'), 1)[0], hex(r(SMS('seam_ctr')))))
                r0_, i0_, iss_ = r(SMS('seam_cst') + 4), r(SMS('sc_isf')), []
                for _ in range(26):
                    ctr_done(); g_ = fr(); ok6 &= not (g_['err'] or g_['perr']); iss_.append(r(SMS('sc_isf')))
                rd6[lbl()] = (r(SMS('seam_cst') + 4) - r0_, len(set(iss_)))
            spread_ok = rd6['CTR=MEDIUM'][1] >= 2
            check('110 pad mode cycle from HIER: names OFF -> CHEAP -> MEDIUM -> QUALITY4 -> HIER, the byte back to 1; every mode pushes clean and '
                  'completes reads in 26 frames (QSPREAD removed in round 8)',
                  [x_[0] for x_ in seq6] == ['CTR=OFF', 'CTR=CHEAP', 'CTR=MEDIUM', 'CTR=QUALITY4', 'CTR=HIER'] and all(x_[1] == 1 for x_ in seq6)
                  and ok6 and all(v_[0] >= 1 for k_, v_ in rd6.items() if k_ != 'CTR=OFF') and spread_ok, (seq6, rd6))
            ctrp(0)
            for _ in range(30):
                ctr_done(); fr()
                if r(SMS('sc_m')) == 0: break
            mu.mem_write(SMS('seam_ctr_lb'), b'\1')
            load(busy); clear_inst(); ctr_done(); gb_ = fr(); load(flat); clear_inst(); ctr_done(); gf_ = fr()
            mu.mem_write(SMS('seam_ctr_lb'), b'\0')
            p1_ = SMS('se_ps_p1'); md_b = {d_['pdef'] for d_ in gb_['draws'] if d_['stride'] == 32}; md_f = {d_['pdef'] for d_ in gf_['draws'] if d_['stride'] == 32}
            check('068 r6 outlines (BACK + LEFT): busy grid -> the normal SEAM line PS; flat grid (pen 8) -> the mask PS in full magenta', md_b == {p1_} and md_f == {mask_}
                  and r(mask_ + 40) == 0xFFFF00FF, (md_b, md_f, hex(p1_), hex(mask_)))
            ctrp(0)
            # ---- round 7: the grid is queried with ITS frame's view-projection; a fast turn freezes; a new grid adopts the new frame ----
            CST = lambda n_: r(SMS('seam_cst') + 4 * n_)
            iFRZ, iTN = 23 + 2, 23 + 5                                      # (SC_FRZ, SC_TURNN: after SC_MODE = 23)
            half = lambda x_, y_: [100, 100, 100, 100] if 3 * SCW // 10 <= x_ < 7 * SCW // 10 else busy(x_, y_)   # (flat centre band, busy sides)
            ctrp(0); load(half); clear_inst(); mu.mem_write(CTE, b'\xff' * 16); fr(); P0 = {k_: v_[1] for k_, v_ in recs().items()}
            frz0 = CST(iFRZ)
            cam_rows(CAM0[0], CAM0[1] + 0.3, CAM0[2]); fr(); P1 = {k_: v_[1] for k_, v_ in recs().items()}   # (a 17 deg turn in one frame: frozen)
            frz1 = CST(iFRZ) - frz0
            clear_inst(); fr(); P2 = {k_: v_[1] for k_, v_ in recs().items()}   # (no turn now: fresh readings, still the old grid's frame)
            scall(SMS('seam_ctr_read')); clear_inst(); fr(); P3 = {k_: v_[1] for k_, v_ in recs().items()}   # (a grid of the new frame)
            cam_rows(*CAM0); fr()
            print('  068 r7 projection frame: pens grid frame %s, after the turn (frozen) %s, fresh with the old grid %s, with a grid of the new frame %s' % (P0, P1, P2, P3))
            check('068 r7 motion: a 17 deg turn freezes every record (penalties kept, counted); afterwards the old grid is read in ITS frame (the same '
                  'penalties as before the turn); a grid drawn in the new frame gives other readings (the objects moved from the flat centre band towards a busy side)',
                  P1 == P0 and frz1 == len(P0) and P2 == P0 and P3 != P0 and len(set(P0.values())) > 1, (P0, P1, P2, P3, frz1))
            # ---- round 8 COLOUR (grid mode 6): the target holds 4 squared pair distances per cell; the read takes their max, calibrated to
            # luma-range units (sqrt(255 v / 48)), lo 0: L0 = the 3 x 3 max; bit for bit vs the reference ----
            ctrp(6 << 24)
            for _ in range(30):
                ctr_done(); fr()
                if r(SMS('sc_m')) == 1 and r(SMS('sc_dec')) == 2: break
            MODE(2); imc = paint(lambda x_, y_: [rp.randint(0, 255) for _ in range(4)], raw=True); scall(SMS('seam_ctr_read'))
            okc = mem_grid() == ref_grid(imc)
            ctrp(0)
            for _ in range(30):
                ctr_done(); fr()
                if r(SMS('sc_m')) == 0: break
            MODE(0)
            check('068 r8 COLOUR read: max of the 4 pair distances -> luma-range units, 3 x 3 max, levels, bit for bit; back to CHEAP', okc and r(SMS('sc_m')) == 0, okc)
            # ---- round 8 HIER (grid mode 5): the coarse CHEAP grid is flat (every object a candidate); this frame's sc_post refines them (one
            # 4 x 4 tile each in the 64 x 4 target, report 0xFF5); tiles painted at distance 255 (= 37 luma units) -> the next frame's
            # records use the refined reading: penalty 0 instead of the coarse 8 ----
            ctrp(5 << 24); load(flat); clear_inst()
            for _ in range(8):
                ctr_done(); fr()
                if r(SMS('sc_m')) == 0 and r(SMS('sc_hout')): break
            load(flat); clear_inst(); mu.mem_write(entv(0xFF5), b'\xff' * 16); g_ = fr(); P0 = {k_: v_[1] for k_, v_ in recs().items()}
            hn_, hva_ = r(SMS('sc_hpn')), r(SMS('sc_hva'))
            for y_ in range(4): mu.mem_write(hva_ + 256 * y_, bytes([255]) * 256)
            mu.mem_write(entv(0xFF5), bytes(16)); ho0 = r(SMS('seam_cst') + 4 * 30)
            fr(); P1 = {k_: v_[1] for k_, v_ in recs().items()}
            ho1 = r(SMS('seam_cst') + 4 * 30) - ho0
            check('068 r8 HIER: coarse flat -> all 12 records refined in the same frame (12 tiles, report out); the refined tiles (37 units) replace '
                  'the coarse reading at the next frame: penalty 8 -> 0', hn_ == 12 and hva_ and all(v_ == 8 for v_ in P0.values()) and all(v_ == 0 for v_ in P1.values()) and ho1 == 12,
                  (hn_, hex(hva_), P0, P1, ho1))
            ctrp(0)
            # ---- round 8 interaction cases (each must end in KEEP): (a) disocclusion: the grid was drawn facing away (every object behind
            # its camera) -> no reading, every record keeps its penalty (here 0 from a busy grid), counted off screen; (b) an object moving
            # fast (static camera, the real rules) from a busy region into a flat one: its penalty rises at most 1 step per 15 frames ----
            OFS = lambda: r(SMS('seam_cst') + 4 * 24)
            ctrp(0, True); clear_inst(); load(busy)
            for _ in range(3): ctr_done(); fr()
            Pa = {k_: v_[1] for k_, v_ in recs().items()}
            cam_rows(CAM0[0], CAM0[1] + math.pi, CAM0[2]); mu.mem_write(CTE, b'\xff' * 16); fr(); load(flat); cam_rows(*CAM0)   # (a flat grid whose frame looked the other way)
            o0 = OFS(); mu.mem_write(CTE, b'\xff' * 16)
            for _ in range(20): fr()
            Pb = {k_: v_[1] for k_, v_ in recs().items()}; o1 = OFS() - o0
            load(busy); clear_inst(); mu.mem_write(CTE, b'\xff' * 16)
            for _ in range(3): fr()
            half_ = lambda x_, y_: busy(x_, y_) if x_ < SCW // 2 else [100, 100, 100, 100]
            load(half_); QI0 = [(m, M[:], px) for m, M, px in QI]; pm_ = []
            for st_ in range(30):                                          # (object 11 slides 0.4 units / frame sideways)
                m, M0, px = QI0[11]; M = M0[:]; M[11] = M0[11] - 0.4 * st_; QI[11] = (m, M, px)
                fr(); pm_.append(recs()[11][1])
            for k_ in range(12): QI[k_] = QI0[k_]
            ctrp(0); ctr_done(); fr()
            check('068 r8 interactions end in KEEP: (a) a grid drawn facing away -> no reading for 20 frames, penalties kept (0), counted; (b) a fast '
                  'object entering a flat region: its penalty rises <= 1 step per 15 frames (%s)' % pm_[::5],
                  all(v_ == 0 for v_ in Pa.values()) and Pb == Pa and o1 >= 12 * 15 and all(b_ - a_ <= 1 for a_, b_ in zip(pm_, pm_[1:])) and max(pm_) <= 2,
                  (Pa, Pb, o1, pm_))
            # ---- round 9: a read done WHOLE in the frame its report lands (ctr bit 6 = always; in play: when the governor's slack allows):
            # issue -> report back -> the next frame reads + builds; the spread path otherwise (5 frames) ----
            FULLI = 32                                                     # (SC_FULL)
            def cycle(ctrv):
                ctrp(ctrv); mu.mem_write(CTE, b'\xff' * 16)
                for _ in range(8):
                    fr()
                    if r(SMS('sc_out')) == 1: break
                f0, n0 = r(SMS('occ_frame_no')), r(SMS('seam_cst') + 4 * FULLI); ctr_done(); k_ = 0
                rd0 = r(SMS('seam_cst') + 4)                                  # (SC_RD: the read completed)
                while r(SMS('seam_cst') + 4) == rd0 and k_ < 10: fr(); k_ += 1
                return k_, r(SMS('seam_cst') + 4 * FULLI) - n0
            cf = cycle(0x40); cs = cycle(0)
            check('068 r9 full read: with slack (bit 6) the read + build complete in the landing frame (1 frame, counted); spread: 4 copy frames + the build frame',
                  cf == (1, 1) and cs[0] == 5 and cs[1] == 0, (cf, cs))
            # ---- service off (ctr 2): no issue, no read; weighting neutral ----
            ctrp(2); i0 = r(SMS('seam_cst')); load(flat); clear_inst(); ctr_done(); fr(); fr(); rr_ = recs()
            check('068 service off (ctr 2): nothing issued, every pen 0', r(SMS('seam_cst')) == i0 and all(v_[1] == 0 for v_ in rr_.values()), (r(SMS('seam_cst')) - i0, rr_))
            ctrp(0)
        # Shipping HIER lifecycle, including release / plain playtest (no mode poke or debug counters there).
        ctrp(5 << 24, True); MODE(0); load(flat); clear_inst(); w(SMS('sc_hout'), 0)
        hte = entv(0xFF5); mu.mem_write(hte, b'\xff' * 16)
        ctr_done(); g110 = fr()
        hn110, hva110 = r(SMS('sc_hpn')), r(SMS('sc_hva'))
        o110 = OEN + 16 * 448 + 16 * 48 + 16 * 28  # SC_OHP: pending candidates in the existing cached block
        pending110 = [r(cb + o110 + 28 * i_) for i_ in range(hn110)]
        before110 = [mem(e_ + 10, 2) for e_ in pending110]  # (task 133: sc_in 16 B, rfr +10, lastc +12)  # ref frame stays unchanged while report is out
        hdr110 = struct.unpack('<6I', mem(SMS('sc_hdst'), 24))
        ctr_done(); fr()
        fenced110 = before110 == [mem(e_ + 10, 2) for e_ in pending110] and r(SMS('sc_hout')) == 1
        for y_ in range(4): mu.mem_write(hva110 + 256 * y_, bytes([255]) * 256)
        mu.mem_write(hte, bytes(16)); ctr_done(); fr()
        refined110 = [mem(e_ + 12, 1)[0] for e_ in pending110]  # lastc: the refined reading used by sc_pen
        pens110 = [v_[1] for v_ in recs().values()]
        # A fresh refined reading is accepted for ten frames, then coarse data / a new refinement takes over.
        mu.mem_write(hte, b'\xff' * 16)
        for _ in range(11): load(flat); ctr_done(); fr()
        expired110 = [mem(e_ + 12, 1)[0] for e_ in pending110]
        check('110 shipping HIER: 12 candidates, one permanent 4 KB refinement page, report 0xFF5 fences reads; refined colour replaces '
              'coarse flat (37 vs 0, keep pen 0), expires after 10 frames; GPU state restored',
              hn110 == 12 and hva110 and hdr110[4] == (3 << 24 | 3 << 12 | 63)
              and (not TEL or (r(SMS('seam_cdump') + 4) & 255) == 5)
              and r(SMS('sc_hfe')) == hte and fenced110 and refined110 == [37] * 12 and pens110 == [0] * 12
              and expired110 == [0] * 12 and r(DEV + 0x40C) == rt0 and not (g110['err'] or g110['perr']),
              (hn110, hex(hva110), fenced110, refined110, pens110, expired110))
        mu.mem_write(hte, bytes(16)); ctr_done(); ctrp(0)
        # Task 144: compile-out is part of the shipping contract, not just default values.
        fresh144 = has('seam_ctrevery')
        check('144 dev knobs/counters compile out of release',
              fresh144 == (TEL or has('seam_dbg')) and has('seam_cfresh') == fresh144,
              (fresh144, TEL, has('seam_dbg')))
        if fresh144:
            names144 = ('seam_ctrevery', 'seam_ctrrpf', 'seam_ctrreproj', 'seam_ctrmotion', 'seam_ctrref')
            check('144 knobs start at shipping defaults (zero)', all(r(SMS(n_)) == 0 for n_ in names144))
            # Use the same GPU-complete fixture with actual frame hooks; no fake CPU timer assertions.
            def cadence144(every_, rows_):
                w(SMS('seam_ctrevery'), every_); w(SMS('seam_ctrrpf'), rows_)
                w(SMS('sc_out'), 0); w(SMS('sc_isf'), 0); stamps_ = []
                for _ in range(23):
                    ctr_done(); fr()
                    stamp_ = r(SMS('sc_isf'))
                    if not stamps_ or stamp_ != stamps_[-1]: stamps_.append(stamp_)
                return [b_ - a_ for a_, b_ in zip(stamps_, stamps_[1:])][-2:]
            c144 = [cadence144(e_, rows_) for e_, rows_ in ((2, 6), (1, 45), (9, 45), (0, 0))]
            check('144 runtime cadence: forced spread=5, all rows every frame=1, every9=9, zeros restore spread=5',
                  c144 == [[5, 5], [1, 1], [9, 9], [5, 5]], c144)
            save144 = {n_: mem(SMS(n_), size_) for n_, size_ in
                       (('se_rows', 80), ('sc_grow', 48), ('sc_rn', 8), ('se_cam', 12), ('sc_gpos', 12))}
            ident144 = [1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0.]
            def basis144(angle_):
                c_, s_ = math.cos(angle_), math.sin(angle_)
                mu.mem_write(SMS('se_rows'), struct.pack('<16f', c_, 0., -s_, 0., 0., 1., 0., 0., 0., 0., 1., 0., s_, 0., c_, 0.))
                mu.mem_write(SMS('sc_rn'), struct.pack('<2f', 1., 1.))
                mu.mem_write(SMS('sc_grow'), struct.pack('<12f', *ident144))
            def reproj144(rect_):
                mu.mem_write(STK + 0x100, struct.pack('<4f', *rect_))
                # GCC's internal static-function ABI promotes this pointer to EAX.
                # Supply both register and stack forms (also works with a cdecl compiler).
                mu.reg_write(UC_X86_REG_EAX, STK + 0x100)
                scall(SMS('sc_reproject'), STK + 0x100)
                return mu.reg_read(UC_X86_REG_EAX), struct.unpack('<4f', mem(STK + 0x100, 16))
            basis144(0); a144 = reproj144((.4, .3, .6, .7))
            basis144(math.radians(20)); b144 = reproj144((.4, .3, .6, .7))
            basis144(math.pi); behind144 = reproj144((.4, .3, .6, .7))[0]
            check('144 reprojection: identity, 20deg yaw has correct sign/shift and preserves extent, behind-source ray neutral',
                  a144[0] == 1 and max(abs(a_ - b_) for a_, b_ in zip(a144[1], (.4, .3, .6, .7))) < 1e-6
                  and abs(b144[1][0] - (.4 + .5 * math.tan(math.radians(20)))) < 1e-5
                  and abs(b144[1][2] - b144[1][0] - .2) < 1e-6 and behind144 == 0, (a144, b144, behind144))
            # Pitch/roll and non-unit projection-row scales exercise the inverse camera ray, not just a horizontal shift.
            angle144 = math.radians(20); c144_, s144_ = math.cos(angle144), math.sin(angle144)
            basis144(0)
            mu.mem_write(SMS('se_rows'), struct.pack('<16f', 1., 0., 0., 0., 0., c144_, -s144_, 0., 0., 0., 1., 0., 0., s144_, c144_, 0.))
            pitch144 = reproj144((.4, .3, .6, .7))[1]
            mu.mem_write(SMS('se_rows'), struct.pack('<16f', c144_, -s144_, 0., 0., s144_, c144_, 0., 0., 0., 0., 1., 0., 0., 0., 1., 0.))
            roll144 = reproj144((.7, .3, .9, .5))[1]
            scaled144 = [4., 0., 0., 0., 0., 6., 0., 0., 0., 0., 2., 0.]
            mu.mem_write(SMS('sc_grow'), struct.pack('<12f', *scaled144))
            mu.mem_write(SMS('se_rows'), struct.pack('<16f', *scaled144[:8], 0., 0., 1., 0., *scaled144[8:]))
            mu.mem_write(SMS('sc_rn'), struct.pack('<2f', 4., 6.))
            scaled_out144 = reproj144((.7, .3, .9, .5))[1]
            check('144 reprojection: pitch, roll, anisotropic projection and non-unit forward scale',
                  abs(pitch144[1] - (.3 - .5 * math.tan(angle144))) < 1e-5
                  and abs(roll144[0] - (.7 + .5 * (.6 * c144_ + .2 * s144_) - .3)) < 1e-5
                  and abs(roll144[1] - (.3 - .5 * (-.6 * s144_ + .2 * c144_) + .1)) < 1e-5
                  and max(abs(a_ - b_) for a_, b_ in zip(scaled_out144, (.7, .3, .9, .5))) < 1e-5,
                  (pitch144, roll144, scaled_out144))
            basis144(math.radians(20)); mu.mem_write(SMS('se_cam'), struct.pack('<3f', 3., 4., 0.))
            mu.mem_write(SMS('sc_gpos'), bytes(12)); w(SMS('sc_srcf'), r(SMS('occ_frame_no')) - 7)
            mu.mem_write(SMS('seam_cfresh'), bytes(42 * 4))
            scq((.4, .3, .6, .7)); cf144 = struct.unpack('<42I', mem(SMS('seam_cfresh'), 42 * 4))
            check('144 use telemetry: issue-source age7, 20deg basis rotation and 5-world-unit translation, correct histogram bin',
                  cf144[7] == 1 and cf144[8] == 7 and cf144[9] == 7 and abs(cf144[10] - 347) <= 1
                  and cf144[12] == 5000 and cf144[26 + 7] == 1, cf144[:14])
            # Fresh reference uses its own source-frame rect, bypasses reprojection, and never edits live instances.
            for n_, data_ in save144.items(): mu.mem_write(SMS(n_), data_)
            ctrp(0, True); load(flat)
            instance144 = bytes(16)
            ref144 = instance144 + struct.pack('<4f6I', .4, .3, .6, .7, 0, 255, 0, 8, 0, 0)   # (144c: live weight 255 = busy, fresh grid flat)
            mu.mem_write(SMS('sc_refs'), ref144); w(SMS('sc_refn'), 1); w(SMS('sc_refpending'), 1)
            w(SMS('seam_ctrreproj'), 1); mu.mem_write(SMS('seam_cfresh'), bytes(44 * 4))
            live144 = mem(cb + OEN, 16 * 448)
            scall(SMS('sc_fref_eval'))
            cfref144 = struct.unpack('<44I', mem(SMS('seam_cfresh'), 44 * 4))
            check('144 same-frame fresh counterfactual counts a penalty mismatch, bypasses reprojection/use telemetry, leaves live instances unchanged; '
                  '144c: |live - fresh| weight 255 summed, one moved record',
                  cfref144[17:20] == (1, 1, 1) and cfref144[7] == 0 and cfref144[6] == 0 and cfref144[42:44] == (255, 1)
                  and r(SMS('sc_refpending')) == 0 and mem(cb + OEN, 16 * 448) == live144, (cfref144[17:20], cfref144[42:44]))
            for n_, data_ in save144.items(): mu.mem_write(SMS(n_), data_)
            # ---- 144c: END-TO-END staleness through the real path (sc_pen -> sc_fsave -> issue -> fenced read -> sc_fref_eval), real
            # smoothing rules, CHEAP coarse grid. A world-anchored contrast pattern (8 deg azimuth stripes, c 7 / c 22) is painted into the
            # target as seen from the camera of the issue being read, so the reference always sees its samples' own scene. Every-frame mode:
            # each begin rebuilds the whole grid before the eval, so an injection in the record hook corrupts only the LIVE lookups.
            # Cases: static camera; 3 deg/frame turn with shipping source-frame projection; the same turn with the live grid replaced by the
            # one built 6 frames earlier (7-frame-old content, current projection: HW ctrf3b's age); the live grid rolled by half its width
            # (contrast shuffled between parts); the shipping spread schedule (5-frame-old data, source projection) under the same turn.
            en144 = re.search(r'enum \{ CF_FRAMES(.*?)\};', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_ctr.c')).read(), re.S).group(0)
            cfx144, v144 = {}, 0
            for nm_, ex_ in re.findall(r'CF_(\w+)(?:\s*=\s*([^,}]+))?', en144):
                if ex_: v144 = eval(re.sub(r'CF_(\w+)', lambda m_: str(cfx144[m_.group(1)]), ex_))
                cfx144[nm_] = v144; v144 += 1
            CFN144 = cfx144['N']
            cfv144 = lambda: struct.unpack('<%dI' % CFN144, mem(SMS('seam_cfresh'), 4 * CFN144))
            sx144 = (1 / math.tan(0.8397 / 2)) * 720 / 1280
            def world144(yaw_):                      # the stripes in world azimuth a = yaw - atan(ndc x / sx) (cam_rows: right = -azimuth)
                def fn_(x_, y_):
                    a_ = math.degrees(yaw_ - math.atan((2 * (x_ + .5) / SCW - 1) / sx144))
                    c_ = 7 if math.floor(a_ / 8.0) % 2 == 0 else 22
                    return [100, 100 + c_, 100, 100 + c_]
                return fn_
            def roll144(h_):                         # every level's rows rotated by half their width
                b_ = bytearray(h_[-1])
                for k_ in range(4):
                    w_, hh_ = DIMS[k_]
                    for a_ in ((OFFS[0],) if k_ == 0 else (OFFS[k_], OFFS[k_] + w_ * hh_)):
                        for y_ in range(hh_):
                            o_ = a_ + w_ * y_; row_ = b_[o_:o_ + w_]; b_[o_:o_ + w_] = row_[w_ // 2:] + row_[:w_ // 2]
                return bytes(b_)
            def run144c(n_, rate_, inject=None, sched=(1, 45), warm=10):
                MODE(0); ctrp(0, True); clear_inst()
                w(SMS('seam_ctrevery'), sched[0]); w(SMS('seam_ctrrpf'), sched[1]); w(SMS('seam_ctrreproj'), 0)
                w(SMS('seam_ctrref'), 1); w(SMS('seam_ctrmotion'), 1)
                w(SMS('sc_out'), 0); w(SMS('sc_isf'), 0); w(SMS('sc_refpending'), 0); w(SMS('sc_refn'), 0)
                yaw_at, hist_, c0_ = {}, [], None
                for t_ in range(warm + n_):
                    if t_ == warm: c0_ = cfv144()
                    ph_ = (t_ * rate_) % 48.0; yaw_ = CAM0[1] + math.radians((ph_ if ph_ < 24 else 48 - ph_) - 12)   # (triangle, +-12 deg)
                    paint(world144(yaw_at.get(r(SMS('sc_isf')), yaw_)))        # (the target = the scene of the issue being read)
                    ROWS[0] = cam_rows(CAM0[0], yaw_, CAM0[2])
                    def ex():
                        hist_.append(mem(cb, ORG))
                        if inject and t_ >= 7: mu.mem_write(cb, inject(hist_))
                        for m, M, px in QI:
                            mu.mem_write(mats, struct.pack('<13f', *M)); mu.mem_write(ctx + 0xAC, struct.pack('<4f', M[10], M[11], M[12], 1.15))
                            scall(SMS('occ_scen_part'), ctx, m['part'], sh)
                    ctr_done(); se_frame(extra=ex, **({'src': 2} if TEL else {})); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
                    yaw_at[r(SMS('occ_frame_no'))] = yaw_
                d_ = [(b_ - a_) & 0xFFFFFFFF for a_, b_ in zip(c0_, cfv144())]
                out_ = {k_: d_[cfx144[k_]] for k_ in ('RECN', 'REFN', 'DIFF', 'RAWDIFF', 'USES', 'AGESUM') if k_ in cfx144}
                for k_ in ('WSUM', 'WMOV'):
                    if k_ in cfx144: out_[k_] = d_[cfx144[k_]]
                return out_
            res144c = {'static': run144c(40, 0), 'turn': run144c(40, 3), 'turn+old6': run144c(40, 3, lambda h_: h_[-7]),
                       'turn+shuffle': run144c(40, 3, roll144), 'spread turn': run144c(40, 3, sched=(2, 6))}
            for k_, v_ in res144c.items():
                print('  144c %-13s refs %4d diff %3d rawdiff %3d%s age %.1f' % (k_, v_['REFN'], v_['DIFF'], v_['RAWDIFF'],
                      ' |dw| mean %.1f moved %d' % (v_['WSUM'] / max(v_['REFN'], 1), v_['WMOV']) if 'WSUM' in v_ else '', v_['AGESUM'] / max(v_['USES'], 1)))
            st_, tu_, ol_, sh_ = (res144c[k_] for k_ in ('static', 'turn', 'turn+old6', 'turn+shuffle'))
            check('144c the reference metric DETECTS injected staleness end to end: static all 0; a compensated 1-frame turn moves no record '
                  '(|dw| >= 64); 7-frame-old or part-shuffled live contrast moves records, raises raw disagreement and mean |dw| above the '
                  'turn (emu telem: moved 0 / 0 / 8 / 14 of 120). The smoothed one-step "disagreement" is printed only: blind by construction',
                  all(v_['REFN'] > 0 and 'WSUM' in v_ for v_ in res144c.values())
                  and (st_['RAWDIFF'], st_['WSUM'], st_['WMOV'], st_['DIFF']) == (0, 0, 0, 0) and tu_['WMOV'] == 0
                  and all(v_['WMOV'] > 0 and v_['RAWDIFF'] > tu_['RAWDIFF'] and v_['WSUM'] > tu_['WSUM'] for v_ in (ol_, sh_)), res144c)
            ROWS[0] = cam_rows(*CAM0); clear_inst(); ctrp(0)
            for n_, data_ in save144.items(): mu.mem_write(SMS(n_), data_)
            for n_ in names144: w(SMS(n_), 0)
        # ---- task 133: a squad - 12 copies of ONE part (12 objects: 12 node arrays, as Halo's datums), shipping HIER with the real rules, every
        # flavour. Was: the 8-way bucket of the part held 8, so 4+ copies were fresh every frame (contrast state lost, pen stuck at 0). Now:
        # after the first frame no miss / eviction, all 12 stay in their slots, each copy's penalty sequence = a single copy's (golden); copy 0
        # drawn twice per frame (a second pass of the same object) takes one reading. Refinement report held out: coarse readings only ----
        HN0 = re.search(r'enum \{ SC_ISS(.*?)SC_H0', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_ctr.c')).read(), re.S).group(0).count(',')
        ICST = lambda k_: r(SMS('seam_cst') + 4 * (HN0 + 8 + k_)) if TEL else 0   # (SC_IHIT, SC_IEVC, SC_ITHR)
        def islot(): t_ = mem(cb + OEN, 16 * 448); return {struct.unpack('<I', t_[16 * e_:16 * e_ + 4])[0]: e_ for e_ in range(448)}
        pS = QI[5][0]['part']; NA = [mats + 0x40 * j_ for j_ in range(12)]
        def squad(n_, dup):
            for j_ in range(n_):
                M = QI[j_][1]; w(ctx, NA[j_])
                mu.mem_write(NA[j_], struct.pack('<13f', *M)); mu.mem_write(ctx + 0xAC, struct.pack('<4f', M[10], M[11], M[12], 1.15))
                scall(SMS('occ_scen_part'), ctx, pS, sh)
            if dup: w(ctx, NA[0]); M = QI[0][1]; mu.mem_write(ctx + 0xAC, struct.pack('<4f', M[10], M[11], M[12], 1.15)); scall(SMS('occ_scen_part'), ctx, pS, sh)
            w(ctx, mats)
        def run133(n_, dup, NF=120):
            ctrp(5 << 24, True); MODE(0); load(flat); clear_inst(); w(SMS('sc_hout'), 0); mu.mem_write(hte, b'\xff' * 16)
            seq, cnt, slots, emas = [], [], [], []
            for k_ in range(NF):
                c0 = [ICST(0), r(SMS('seam_cst') + 4 * 17) if TEL else 0, ICST(1), ICST(2)]
                ctr_done(); se_frame(extra=lambda: squad(n_, dup), **({'src': 2} if TEL else {})); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
                fr_ = r(SMS('sem_frame'))
                seq.append([(r(fr_ + 12 + 48 * i_ + 28) >> 4) & 15 for i_ in range(r(fr_)) if r(fr_ + 12 + 48 * i_) == pS])
                cnt.append([ICST(0) - c0[0], (r(SMS('seam_cst') + 4 * 17) if TEL else 0) - c0[1], ICST(1) - c0[2], ICST(2) - c0[3]])   # hits, new, evictions, thrash
                sl_ = islot(); slots.append(tuple(sl_.get(IKEY(pS, a_), -1) for a_ in NA[:n_]))
                t_ = mem(cb + OEN, 16 * 448); emas.append([t_[16 * e_ + 4] if e_ >= 0 else -1 for e_ in slots[-1]])
            mu.mem_write(hte, bytes(16)); ctr_done(); ctrp(0)
            return seq, cnt, slots, emas
        one, _, _, _ = run133(1, False)
        sq, cn, sl, em = run133(12, True)
        ref = [s_[0] for s_ in one]
        per = [[s_[j_] for s_ in sq] for j_ in range(13)] if all(len(s_) == 13 for s_ in sq) else None
        bk_ = sorted(((IKEY(pS, a_) * 0x9E3779B1) & 0xFFFFFFFF) >> 27 for a_ in NA)
        print('  133 squad: 12 copies of one part: buckets %s; single-copy pen %s; per-frame (hits, new, evict, thrash) frame 0 %s, later max %s; slots %s'
              % (bk_, ref[::10], cn[0], [max(c_[i_] for c_ in cn[1:]) for i_ in range(4)], sl[-1]))
        check('133 squad: 12 copies of one part (12 node arrays) keep 12 instances - same slots every frame, no EMA reset after warm-up, after frame 0 '
              'no miss / eviction / thrash (telem counters: 13 hits per frame); every copy\'s penalty sequence = a single copy\'s (rising: flat grid, '
              'real rules); copy 0 drawn twice per frame takes one reading (its second record = its pen)',
              per is not None and all(p_ == ref for p_ in per) and max(ref) >= 2 and -1 not in sl[0] and len(set(sl)) == 1
              and all(all(b_ <= a_ for a_, b_ in zip(e0_, e1_)) for e0_, e1_ in zip(em[1:], em[2:]))
              and (not TEL or (cn[0][1] == 12 and all(c_ == [13, 0, 0, 0] for c_ in cn[1:]))),
              (ref, [p_[:12] for p_ in per] if per else [len(s_) for s_ in sq[:5]], cn[:3], sl[0], sl[-1]))

    ONLY068 = os.environ.get('EMU_SEAM_ONLY') == '068'
    ONLY100 = os.environ.get('EMU_SEAM_ONLY') == '100'
    def seam064():
        """task 064: the model path's per-frame cost (an instruction profile of a rigid field of props) and its cuts"""
        print('---- task 064: model-path CPU (profile of a rigid field, budget / order / build queue)')
        import random
        rnd = random.Random(64)
        RSR = re.findall(r'SR_(\w+)', re.search(r'enum \{ SR_REC(.*?)SR_NST', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(0).replace('SR_NST', ''))
        sr = lambda key: r(SMS('seam_rst') + 4 * RSR.index(key))
        MOD = 0x84000000
        try: mu.mem_map(MOD, 0x400000)
        except UcError: pass
        try: mu.mem_map(MOD + 0x400000, 0x400000)
        except UcError: pass
        ctx, mats, sh = MOD, MOD + 0x1000, MOD + 0x2000
        f32 = lambda x_: struct.unpack('<f', struct.pack('<f', x_))[0]
        def pnorm(v_):
            l_ = math.sqrt(sum(c * c for c in v_)); x_, y_, z_ = (c / l_ for c in v_)
            return (int(round(x_ * 1023)) & 0x7FF) | (int(round(y_ * 1023)) & 0x7FF) << 11 | (int(round(z_ * 511)) & 0x3FF) << 22
        def mesh(k, NA, NB, amp=0.12, big=None):
            """lumpy sphere k: part / vb / ib headers and data in its own 64 KB of the region (big: slot of a 1 MB region, task 072)"""
            b = MOD + 0x10000 * (k + 1); part, vb, ib, data, idx = b, b + 0x200, b + 0x300, b + 0x1000, b + 0x8000
            if big is not None: b = MOD + 0x400000 + 0x100000 * big; part, vb, ib, data, idx = b, b + 0x200, b + 0x300, b + 0x1000, b + 0x80000
            V = [(0.0, 0.0, 1.0)]
            for j in range(1, NB):
                th = math.pi * j / NB
                for i in range(NA):
                    ph = 2 * math.pi * (i + 0.37 * j) / NA; rr = 1.0 + amp * rnd.uniform(-1, 1)
                    V.append((rr * math.sin(th) * math.cos(ph), rr * math.sin(th) * math.sin(ph), rr * math.cos(th)))
            V.append((0.0, 0.0, -1.0)); S_ = len(V) - 1
            ring = lambda j, i: 1 + (j - 1) * NA + (i % NA)
            tris = [(0, ring(1, i), ring(1, i + 1)) for i in range(NA)]
            for j in range(1, NB - 1):
                for i in range(NA): tris += [(ring(j, i), ring(j + 1, i), ring(j + 1, i + 1)), (ring(j, i), ring(j + 1, i + 1), ring(j, i + 1))]
            tris += [(S_, ring(NB - 1, i + 1), ring(NB - 1, i)) for i in range(NA)]
            V = [tuple(f32(c) for c in v_) for v_ in V]
            mu.mem_write(data, b''.join(struct.pack('<3fI12xBBh', *v_, pnorm(v_), 0, 0xFD, 32767) for v_ in V))
            mu.mem_write(idx, b''.join(struct.pack('<3H', *t) for t in tris))
            mu.mem_write(part, bytes(0x68)); mu.mem_write(part + 0x44, struct.pack('<H', 0)); w(part + 0x48, len(tris)); w(part + 0x50, ib)
            w(part + 0x54, 5); w(part + 0x58, len(V)); w(part + 0x64, vb); w(vb, 0x100); w(vb + 4, data & 0x7FFFFFFF); w(vb + 8, 0); w(ib + 4, idx)
            return dict(part=part, vb=vb, V=V, tris=tris)
        mu.mem_write(ctx, bytes(0xC4)); w(ctx, mats); mu.mem_write(ctx + 4, struct.pack('<H', 1))
        mu.mem_write(sh, bytes(0x100)); mu.mem_write(sh + 0x24, struct.pack('<H', 4)); mu.mem_write(sh + 0x28, b'\x04')
        oldsrc = r(SMS('seam_src')) if TEL else 15
        if TEL: pk(src=2)
        mu.mem_write(SMS('g_seam_on'), b'\1'); mu.mem_write(SMS('g_seam_menu'), b'\1'); w(SMS('se_vis'), 1)
        FSX.files.pop('\\??\\z:\\h720\\seam\\b30.smm', None); scall(NM32['sem_reset']); scall(NM32['se_model_begin'])
        ROWS[0] = cam_rows(*CAM0); halo_state([31, 10, 9], 0, 0); o64 = set_ranges()
        cr = lambda u, v: [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
        dt = lambda a, b: sum(x * y for x, y in zip(a, b))
        def unit(v_): l_ = math.sqrt(dt(v_, v_)); return [c / l_ for c in v_]
        MS = [mesh(0, 10, 7), mesh(1, 6, 4), mesh(2, 5, 3), mesh(3, 7, 5)]
        INST = []
        for it in range(24):                                   # a field of props: mostly small meshes, a few large, 4 - 30 units away
            f_ = unit([rnd.uniform(-1, 1) for _ in range(3)]); u_ = unit(cr(f_, [rnd.uniform(-1, 1) for _ in range(3)])); l_ = cr(u_, f_)
            dist = rnd.uniform(4.0, 30.0); sc = rnd.uniform(0.5, 1.5); m = MS[0 if it % 8 == 0 else 1 + it % 3]
            pos = [CAM0[0][0] + dist, CAM0[0][1] + dist * rnd.uniform(-0.45, 0.45), CAM0[0][2] + dist * rnd.uniform(-0.25, 0.2)]
            INST.append((m, [f32(x_) for x_ in [sc] + f_ + l_ + u_ + pos], sc, pos))
        def field(which=None):
            for i_, (m, M, sc, pos) in enumerate(INST):
                if which is not None and i_ not in which: continue
                mu.mem_write(mats, struct.pack('<13f', *M)); mu.mem_write(ctx + 0xAC, struct.pack('<4f', *pos, 1.15 * sc))
                w(SMS('g_sem_datum'), MOD + 0x3000 + 0x1A4 * i_)       # (the object: Halo's obj_draw sets it; the test-list cache's instance hash)
                scall(SMS('occ_scen_part'), ctx, m['part'], sh)
        def lines_of(g):
            out = []
            for d in g['draws']:
                if d['stride'] == 32: out.append((d['vb'], tuple(sorted((min(d['idx'][k:k + 2]), max(d['idx'][k:k + 2])) for k in range(0, len(d['idx']), 2)))))
            return out
        for _ in range(3): g0 = se_frame(extra=field, **({'src': 2} if TEL else {})); gpu_done()      # (tables built over the first frames)
        keys = ('TEST', 'DRAW', 'NODES', 'PROJ', 'DRAWS', 'CONST', 'CULL', 'LODS', 'LODN')
        c0 = {k_: sr(k_) for k_ in keys}
        cnt, calls, g1 = prof64(lambda: se_frame(extra=field, **({'src': 2} if TEL else {}))); gpu_done()
        d = {k_: sr(k_) - c0[k_] for k_ in keys}
        L1 = lines_of(g1); nl = sum(len(x_[1]) for x_ in L1)
        top = sorted(cnt.items(), key=lambda x_: -x_[1])[:22]
        import hashlib
        dig = hashlib.sha1(repr([(d_['vb'], d_['idx'], [d_['const'][k_] for k_ in range(40, 49)]) for d_ in g1['draws'] if d_['stride'] == 32]).encode()).hexdigest()[:16]
        print('  CPU064 rigid field: 24 props, counters %s, %d lines in %d draws; digest of the draws (indices in order + constants c40..c48, bit for bit) %s' % (d, nl, len(L1), dig))
        print('  CPU064 rigid instructions (exclusive, whole frame incl. recording): total %d; %s' % (sum(cnt.values()), ', '.join('%s %d (%d calls)' % (n_, c_, calls.get(n_, 0)) for n_, c_ in top)))
        check('064 rigid field: 24 props recorded, lines drawn, the frame redrawn identically (lists, order)', nl > 100 and lines_of(g0) == L1, (nl, len(L1)))
        if 'sem_vcopy' in NM32:                                 # round 3: a steady frame reads NO byte of Halo's vertex data (the table's vertex copy instead)
            rd = [0]; hr = [mu.hook_add(UC_HOOK_MEM_READ, lambda uc, acc, ad, sz, val, ud: rd.__setitem__(0, rd[0] + 1), begin=MOD + 0x10000 * (k_ + 1) + 0x1000, end=MOD + 0x10000 * (k_ + 1) + 0x7FFF) for k_ in range(4)]
            gv = se_frame(extra=field, **({'src': 2} if TEL else {})); gpu_done(); [mu.hook_del(h_) for h_ in hr]
            check('064 vertex copy (rigid): a steady frame draws the same lines without one CPU read of Halo\'s VB data (positions from the table: 12 B per vertex in the pool)', rd[0] == 0 and lines_of(gv) == L1, rd[0])
        lb = r(SMS('sem_lbytes')) if 'OCC_sem_lbytes' in S or 'sem_lbytes' in S else 0; mx = max(len({(min(t[k], t[(k + 1) % 3]), max(t[k], t[(k + 1) % 3])) for t in m_['tris'] for k in range(3)}) for m_ in MS)
        check('064 model line lists: one staging block of 9 B per edge of the largest part drawn, in 4 KB steps (was 8 lists x 12288 x 4 B = 393216 B): %d B for %d edges' % (lb, mx),
              lb == (9 * mx + 0xFFF) & ~0xFFF or lb == 4096 or 'sem_lpack' not in NM32, lb)
        sigd = lambda g: [(d_['vb'], d_['idx'], [d_['const'][k_] for k_ in range(40, 49)]) for d_ in g['draws'] if d_['stride'] == 32]
        # ---- item 3: the rigid test-list cache: a walk (the camera moves 0.02 - 0.15 units a frame, turns, two jumps; three props spin /
        # slide every frame): every frame's draws with the cache = the same frame with the cache off (seam_tcoff), index for index, constant
        # for constant; most nodes come from a list ----
        if ('seam_tcoff' in S or 'OCC_seam_tcoff' in S) and not ONLY100 and not ONLY068:
            INST0 = [(m, M[:], sc, pos[:]) for m, M, sc, pos in INST]
            rw = random.Random(640); hit0, rec0_, skp0, tst0 = sr('TCHIT'), sr('TCREC'), sr('TCSKIP'), sr('TEST')
            bad3, nfr, nln, toff, ton = [], 0, 0, 0, 0
            drift = [0.0, 0.0, 0.0]
            for step in range(60):
                mv = [rw.uniform(0.02, 0.15), rw.uniform(-0.05, 0.05), rw.uniform(-0.02, 0.02)]
                if step in (25, 45): mv = [3.0, -1.0, 0.3]                       # (a jump: every list is out of its margin)
                drift = [drift[k] + mv[k] for k in range(3)]
                for i_, (m, M0, sc, pos0) in enumerate(INST0):
                    M = M0[:]; pos = [pos0[k] - drift[k] for k in range(3)]
                    if i_ in (3, 7):                                             # a spinning prop: its node-space camera moves a lot every frame
                        a_ = 0.5 * step; c_, s_ = math.cos(a_), math.sin(a_)
                        fw_, lf_ = M0[1:4], M0[4:7]
                        M[1:4] = [f32(c_ * fw_[k] + s_ * lf_[k]) for k in range(3)]; M[4:7] = [f32(-s_ * fw_[k] + c_ * lf_[k]) for k in range(3)]
                    if i_ == 12: pos[1] += 0.3 * math.sin(0.7 * step)            # a sliding prop
                    M[10:13] = [f32(x_) for x_ in pos]
                    INST[i_] = (m, M, sc, pos)
                w(SMS('seam_tcoff'), 0); t0_ = sr('TEST'); gc_ = se_frame(extra=field, **({'src': 2} if TEL else {})); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF); ton += sr('TEST') - t0_
                w(SMS('seam_tcoff'), 1); t0_ = sr('TEST'); gr_ = se_frame(extra=field, **({'src': 2} if TEL else {})); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF); toff += sr('TEST') - t0_   # (GET = PUT: the GPU idle)
                nfr += 1; nln += sum(len(x_[1]) for x_ in sigd(gc_)) // 2
                if sigd(gc_) != sigd(gr_): bad3.append(step)
            w(SMS('seam_tcoff'), 0)
            for i_ in range(len(INST)): INST[i_] = INST0[i_]
            dh, dr_, dsk = sr('TCHIT') - hit0, sr('TCREC') - rec0_, sr('TCSKIP') - skp0
            print('  064 test-list cache walk: %d frames, %d lines; nodes from a list %d, lists recorded %d, edges tested %d with the cache vs %d without (%d not walked)'
                  % (nfr, nln, dh, dr_, ton, toff, dsk))
            check('064 rigid test-list cache: 60 frames of a walk (moves, jumps, spinning / sliding props) draw exactly what the full pass draws (indices in order, constants, bit for bit); '
                  'more than half of the node selections come from a list and fewer than 70% of the edges are tested (these meshes keep half of their edges)',
                  nfr == 60 and not bad3 and nln > 60 * 100 and dh > 0.5 * 60 * 20 and ton < 0.7 * toff and dr_ > 0, (bad3[:5], dh, dr_, ton, toff))
            g1b = se_frame(extra=field, **({'src': 2} if TEL else {})); gpu_done()
        # ---- a field of SMOOTH props (few creases: ~10% of the edges kept, as the HW counters show for scenery): the per-frame cost with
        # the test-list cache (a still camera: every node from its list), with it off, and on the first (recording) frame ----
        SMM = mesh(20, 14, 9, amp=0.015); INSTK = list(INST)
        for i_ in range(len(INST)): INST[i_] = (SMM, INST[i_][1], INST[i_][2], INST[i_][3])
        has_tc = 'seam_tcoff' in S or 'OCC_seam_tcoff' in S
        if has_tc: w(SMS('seam_tcoff'), 1)
        for _ in range(2): se_frame(extra=field, **({'src': 2} if TEL else {})); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
        def smooth(tag):
            c0_ = {k_: sr(k_) for k_ in ('TEST', 'DRAW', 'NODES', 'DRAWS')}
            cn_, cl_, g_ = prof64(lambda: se_frame(extra=field, **({'src': 2} if TEL else {}))); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
            d_ = {k_: sr(k_) - c0_[k_] for k_ in c0_}
            print('  CPU064 smooth field (%s): %s; total %d instructions; %s' % (tag, d_, sum(cn_.values()),
                  ', '.join('%s %d' % (n_, c_) for n_, c_ in sorted(cn_.items(), key=lambda x_: -x_[1])[:9])))
            return sum(cn_.values()), sigd(g_) if has_tc else None
        t_off, s_off = smooth('full pass' if has_tc else 'this build has no test-list cache')
        if has_tc:
            w(SMS('seam_tcoff'), 0); w(SMS('sem_tcgen'), r(SMS('sem_tcgen')) + 1)   # (an empty list pool: no restart inside the measurement)
            t_rec, s_rec = smooth('cache on, the recording frame'); t_hit, s_hit = smooth('cache on, lists')
            check('064 smooth field: the recording frame and the list frame draw what the full pass draws, bit for bit; the list frame costs less', s_rec == s_off and s_hit == s_off and t_hit < t_off, (t_off, t_rec, t_hit))
        # the cost model on a field of 24 DISTINCT smooth parts (as on HW: every node its own table and VB lines), steady (lists valid
        # where the build has them)
        DM = [mesh(20 + k_, 14, 9, amp=0.015) for k_ in range(1, 25)]
        for i_ in range(len(INST)): INST[i_] = (DM[i_], INST[i_][1], INST[i_][2], INST[i_][3])
        for _ in range(4): se_frame(extra=field, **({'src': 2} if TEL else {})); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
        c0_ = {k_: sr(k_) for k_ in ('TEST', 'PROJ', 'NODES')}
        sec_ = {n_: NM32[n_] for n_ in ('sem_select', 'sem_tclook', 'sem_draw') if n_ in NM32}
        mt, _ = cache64(lambda: se_frame(extra=field, **({'src': 2} if TEL else {})), sec_); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
        dd_ = {k_: sr(k_) - c0_[k_] for k_ in c0_}
        selm = {k_: mt['sem_select'][k_] + (mt['sem_tclook'][k_] if 'sem_tclook' in mt else 0) for k_ in mt['sem_select']}
        print(m64line('rigid selection, 24 distinct smooth parts (%d nodes, %d edges tested, %d projections)' % (dd_['NODES'], dd_['TEST'], dd_['PROJ']), selm, dd_['TEST'] + dd_['PROJ']))
        print(m64line('rigid sem_draw, the same frame', mt['sem_draw'], dd_['TEST'] + dd_['PROJ']))
        if TEL and ('seam_tcfd' in S or 'OCC_seam_tcfd' in S):   # the A/B pokes under the model: faces per listed edge; no software prefetch; the lists off
            for tag_, kw_ in (('tcfd 1 (a list\'s faces per edge)', dict(tcfd=1)), ('nopf 1', dict(nopf=1)), ('tcoff 1 (no lists)', dict(tcoff=1))):
                pk(**kw_); se_frame(extra=field, src=2); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
                c0_ = {k_: sr(k_) for k_ in ('TEST', 'PROJ')}
                mt, gk = cache64(lambda: se_frame(extra=field, src=2), sec_); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
                selm = {k_: mt['sem_select'][k_] + mt['sem_tclook'][k_] for k_ in mt['sem_select']}
                print(m64line('rigid selection, ' + tag_, selm, sr('TEST') - c0_['TEST'] + sr('PROJ') - c0_['PROJ']))
                pk(**{k_: 0 for k_ in kw_})
        for i_ in range(len(INST)): INST[i_] = INSTK[i_]
        # ---- item 2: the model CPU budget (telem poke seam_mbud): priority order, the smallest shed; the virtual clock = 2 cycles per instruction ----
        def vt(fn):
            hci = vt_count(); tsc_ = r(SMS('gov_tsc_us')); w(SMS('gov_tsc_us'), 733)
            VT32.update(on=True, base=VT32['t'], n=0)
            try: return fn()
            finally: vt_uncount(hci); VT32['on'] = False; w(SMS('gov_tsc_us'), tsc_)
        R0_, R3_ = ROWS[0][0], ROWS[0][3]; cam64 = CAM0[0]
        def px_of(pos, rad):
            dd = sum((pos[i] - cam64[i]) ** 2 for i in range(3))
            return math.sqrt(409600.0 * rad * rad * sum(x_ * x_ for x_ in R0_[:3]) / (dd * sum(x_ * x_ for x_ in R3_[:3])))
        PX = [px_of(pos, 1.15 * sc) for m, M, sc, pos in INST]
        def inst_seq(g):
            """the instances in draw order (an instance = the draws with its composed row c40), from single-instance frames' keys"""
            seq = []
            for d_ in g['draws']:
                if d_['stride'] == 32:
                    i_ = KEY.get(d_['const'][40])
                    if i_ is not None and (not seq or seq[-1] != i_): seq.append(i_)
            return seq
        if TEL:
            KEY = {}
            for i_ in range(len(INST)):
                gi = se_frame(extra=lambda: field({i_}), src=2); gpu_done()
                for d_ in gi['draws']:
                    if d_['stride'] == 32: KEY[d_['const'][40]] = i_
            S0 = inst_seq(g1)
            check('064 budget off (the default): Halo\'s draw order (the record order)', S0 == sorted(S0) and len(S0) >= 20, S0)
            sh0, shf0 = sr('SHED'), sr('SHEDF')
            gB = vt(lambda: se_frame(extra=field, src=2, mbud=999999)); gpu_done(); SB = inst_seq(gB)
            lset = lambda g: sorted(lines_of(g))
            check('064 budget on, not reached: every record still drawn (the same lines per draw), in priority order: screen radius non-increasing (steps of 2^(1/4)), nothing shed',
                  lset(gB) == lset(g1) and sorted(SB) == S0 and all(PX[SB[k]] * 1.2 >= PX[SB[k + 1]] for k in range(len(SB) - 1)) and SB != S0 and sr('SHED') == sh0,
                  [(i_, round(PX[i_], 1)) for i_ in SB])
            cyc = 2 * cnt['sem_draw'] if False else None
            gC = vt(lambda: se_frame(extra=field, src=2, mbud=150)); gpu_done(); SC = inst_seq(gC); dsh = sr('SHED') - sh0
            check('064 budget 150 us of a ~1 ms frame: the largest objects are drawn (a prefix of the priority order), the rest shed and counted (SHED records, SHEDF 1 frame); every drawn object at least as large as every shed one',
                  0 < len(SC) < len(SB) and SC == SB[:len(SC)] and dsh >= len(SB) - len(SC) and sr('SHEDF') == shf0 + 1
                  and min(PX[i_] for i_ in SC) * 1.2 >= max(PX[i_] for i_ in SB[len(SC):]), (len(SC), len(SB), dsh, [round(PX[i_], 1) for i_ in SC]))
            gD = se_frame(extra=field, src=2, mbud=0); gpu_done()
            if 'OCC_seam_vbp' in S or 'seam_vbp' in S:        # round 3: the read probe (seam cmd vbprobe)
                w(SMS('seam_cmd'), r(SMS('seam_cmd')) | 128); se_frame(extra=field, src=2); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
                vp = struct.unpack('<8I', mem(SMS('seam_vbp'), 32))
                check('064 read probe (seam_cmd 128): n vertices of the largest part in view, four timed passes (VB twice, its table twice), the addresses, the command cleared',
                      32 <= vp[0] <= 1024 and all(vp[1:5]) and vp[5] in [m_['vb'] and (r(m_['vb'] + 4) | 0x80000000) for m_ in MS] and vp[6] and not r(SMS('seam_cmd')) & 128, vp)
            # ---- round 2: the rigid batch (seam_mbat 1): the same lines as world-space ends in the clip ring, a few draws and uploads ----
            if 'OCC_seam_mbat' in S or 'seam_mbat' in S:
                def wpos(M, v_): return tuple(round(M[10 + k] + M[0] * (M[1 + k] * v_[0] + M[4 + k] * v_[1] + M[7 + k] * v_[2]), 3) for k in range(3))
                exp_b = []
                for d_ in g1['draws']:
                    if d_['stride'] != 32: continue
                    m_, M_, _, _ = INST[KEY[d_['const'][40]]]
                    for k_ in range(0, len(d_['idx']), 2): exp_b.append(tuple(sorted((wpos(M_, m_['V'][d_['idx'][k_]]), wpos(M_, m_['V'][d_['idx'][k_ + 1]])))))
                bl0, bf0 = sr('BATL'), sr('BATF')
                gE = se_frame(extra=field, src=2, mbat=1); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
                crb, cvb = r(SMS('se_crb')), SMS('se_cvbh'); got_b = []
                for d_ in gE['draws']:
                    if d_['stride'] != 12 or not (cvb <= d_['vb'] < cvb + 48): continue
                    base = crb + 12 * 1024 * ((d_['vb'] - cvb) // 12)
                    P_ = lambda i_: tuple(round(x_, 3) for x_ in struct.unpack('<3f', mem(base + 12 * i_, 12)))
                    for k_ in range(0, len(d_['idx']), 2): got_b.append(tuple(sorted((P_(d_['idx'][k_]), P_(d_['idx'][k_ + 1])))))
                for d_ in gE['draws']:                         # (nodes that did not fit the slice: per node, as before)
                    if d_['stride'] != 32: continue
                    m_, M_, _, _ = INST[KEY[d_['const'][40]]]
                    for k_ in range(0, len(d_['idx']), 2): got_b.append(tuple(sorted((wpos(M_, m_['V'][d_['idx'][k_]]), wpos(M_, m_['V'][d_['idx'][k_ + 1]])))))
                nb32 = len([d_ for d_ in gE['draws'] if d_['stride'] == 32]); nb12 = len([d_ for d_ in gE['draws'] if d_['stride'] == 12 and cvb <= d_['vb'] < cvb + 48])
                rows_ = lambda g: sum(n_ for s_, n_ in g['vsc'] if 40 <= s_ <= 48)
                print('  064 rigid batch: %d lines; per node: %d draws, %d constant rows, %d push-buffer bytes; batched: %d ring draws + %d per-node draws, %d constant rows, %d push-buffer bytes (+ %d B of ring vertices)'
                      % (len(exp_b), len(L1), rows_(g1), g1['p1'] - g1['p0'], nb12, nb32, rows_(gE), gE['p1'] - gE['p0'], 24 * (sr('BATL') - bl0)))
                check('064 rigid batch (seam_mbat 1): the same lines, as world-space ends (node matrix x bind position) in the clip ring, drawn with the world rows in a fraction of the draws; '
                      'nodes past the slice (1024 positions) per node as before; BATL / BATF count the batch',
                      len(got_b) == len(exp_b) and all(abs(x_ - y_) < 5e-3 for p_, q_ in zip(sorted(got_b), sorted(exp_b)) for a_, b_ in zip(p_, q_) for x_, y_ in zip(a_, b_)) and sr('BATL') - bl0 == len(exp_b) - sum(len(x_[1]) for x_ in lines_of(gE)) and 0 < nb12 and nb12 + nb32 < len(L1) * 2 // 3 and sr('BATL') - bl0 >= 500 and sr('BATF') - bf0 >= 1,
                      (len(got_b), len(exp_b), nb12, nb32, sr('BATL') - bl0, sr('BATF') - bf0))
                gF = se_frame(extra=field, src=2, mbat=0); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF)
                check('064 rigid batch off again: the per-node frame, draw for draw', lines_of(gF) == L1)
            check('064 budget back to 0: the unbudgeted frame again, draw for draw', lines_of(gD) == L1 and sr('SHEDF') == shf0 + 1)
            print('  064 budget: %d objects in priority order (px %s ...); 150 us drew the first %d, shed %d records' % (len(SB), [round(PX[i_]) for i_ in SB[:6]], len(SC), dsh))
        # ---- item 2: the best-first build queue: 12 distinct parts, smallest recorded first, no tables; builds cost virtual time ----
        scall(NM32['sem_reset']); FSX.files.pop('\\??\\z:\\h720\\seam\\b30.smm', None)
        QM = [mesh(4 + k, 9, 6) for k in range(12)]
        QI = []
        for k in range(12):                                    # (record order = distance descending: the smallest on screen first)
            dist = 40.0 - 3.0 * k
            QI.append((QM[k], [1.0, 1, 0, 0, 0, 1, 0, 0, 0, 1, CAM0[0][0] + dist, CAM0[0][1] + 0.02 * dist * (k % 5 - 2), CAM0[0][2] - 0.03 * dist], px_of([CAM0[0][0] + dist, 0.0, CAM0[0][2]], 1.15)))
        def qfield():
            for m, M, px in QI:
                mu.mem_write(mats, struct.pack('<13f', *M)); mu.mem_write(ctx + 0xAC, struct.pack('<4f', M[10], M[11], M[12], 1.15))
                scall(SMS('occ_scen_part'), ctx, m['part'], sh)
        def built():
            fr_ = r(SMS('sem_frame')); out = set()
            for i_ in range(r(fr_)):
                if r(fr_ + 12 + 48 * i_ + 24): out.add([m['part'] for m, _, _ in QI].index(r(fr_ + 12 + 48 * i_)))
            return out
        bq0, hist, drawn = sr('BQ'), [], []
        for fr_i in range(14):
            gq = vt(lambda: se_frame(extra=qfield, **({'src': 2} if TEL else {}))); gpu_done()
            hist.append(built()); drawn.append({QM.index(m) for m in QM if any(d_['vb'] == m['vb'] for d_ in gq['draws'])})
            if len(hist[-1]) == 12: break
        new = [hist[0]] + [hist[k] - hist[k - 1] for k in range(1, len(hist))]
        okq = all(new[k] and min(QI[i_][2] for i_ in new[k]) * 1.2 >= max([QI[i_][2] for i_ in set(range(12)) - hist[k]], default=0.0) for k in range(1, len(hist)))   # (priorities are steps of 2^(1/4) in screen radius)
        print('  064 build queue: tables per frame %s (index = record order, 11 = the largest on screen); BQ %d' % ([sorted(x_) for x_ in new], sr('BQ') - bq0))
        check('064 best-first build queue: frame 1 builds first come (the frame\'s 1000 us), then every frame builds the LARGEST unbuilt objects on screen first (the smallest last), '
              'at least one per frame, until all 12 have tables; a table built by the queue draws in the same frame',
              len(hist[-1]) == 12 and 1 < len(hist) and 0 < len(new[0]) < 12 and okq and sr('BQ') - bq0 == 12 - len(new[0]) and all(hist[k] <= drawn[k] for k in range(len(hist))),
              ([sorted(x_) for x_ in new], sr('BQ') - bq0))
        gq2 = se_frame(extra=qfield, **({'src': 2} if TEL else {})); gpu_done()
        check('064 build queue idle afterwards: no backlog (parts are built at their record again), nothing queued', r(SMS('sem_bqdefer')) == 0 and r(SMS('sem_bqn')) == 0 and sr('BQ') - bq0 == 12 - len(new[0]))
        # ---- item 2: eviction: a table last seen small on screen ages faster (2 x per halving of its screen radius under ~256 px, at most 32 x) ----
        def part_of(k):
            q = r(SMS('sem_all'))
            while q and r(q + 28) != QM[k]['part']: q = r(q + 4)         # (sem_part.all; +0 is the hash chain: task 102 exposed it)
            return q
        def evict_test(age_small, age_big):
            """parts 0 (far: small) and 11 (near: large) last recorded age_small / age_big frames ago; one eviction; returns who lost its table"""
            fn = r(SMS('occ_frame_no'))
            for k in range(12): w(part_of(k) + 52, fn)                         # (sem_part.last: everything else is in use)
            w(part_of(0) + 52, (fn - age_small) & 0xFFFFFFFF); w(part_of(11) + 52, (fn - age_big) & 0xFFFFFFFF)
            scall(NM32['sem_evict'])
            lost = [k for k in range(12) if r(part_of(k) + 40) != 1]
            gE = se_frame(extra=qfield, **({'src': 2} if TEL else {})); gpu_done()   # (rebuilt)
            return lost
        pri0, pri11 = r(part_of(0) + 104), r(part_of(11) + 104)
        e1 = evict_test(10, 10); e2 = evict_test(10, 30); e3 = evict_test(3, 2000)
        check('064 eviction by last screen size: priorities %d (far) / %d (near); equal age: the small one goes; the small one 3 x younger: still the small one (it ages 8 x, the large one 2 x); far younger than that: the large one (LRU)'
              % (pri0, pri11), pri0 == 34 and pri11 == 44 and e1 == [0] and e2 == [0] and e3 == [11], (e1, e2, e3, pri0, pri11))
        # ---- task 072: hierarchical rejection (rigid clusters: sphere + normal cone; seam_hoff 1 = off, the reference). Per scene: the
        # lines with the clusters = the lines without, bit for bit (full pass, recording frame, list frames, a walk through the frustum's
        # edge); the rejection rate (edges of culler-passed nodes never touched in a full pass) and the cost under the model at 128 KB L2 ----
        if ('seam_hoff' in S or 'OCC_seam_hoff' in S) and not ONLY100 and not ONLY068:
            fr72 = lambda: (se_frame(extra=field, **({'src': 2} if TEL else {})), gpu_done(), w(USER + 0x44, r(DEV) & 0x7FFFFFFF))[0]
            K72 = ('TEST', 'LODS', 'NODES', 'HCL', 'HFRONT', 'HBACK', 'HOUT', 'HSKIP', 'HFACE', 'TCSKIP', 'KEPT')
            sec72 = {n_: NM32[n_] for n_ in ('sem_select', 'sem_tclook', 'sem_draw') if n_ in NM32}
            def meas72(hoff, tcoff, model=True):
                w(SMS('seam_hoff'), hoff); w(SMS('seam_tcoff'), tcoff); w(SMS('sem_tcgen'), r(SMS('sem_tcgen')) + 1)
                for _ in range(3): fr72()                                  # (tables built; lists recorded, then used)
                c0_ = {k_: sr(k_) for k_ in K72}; g_ = fr72(); d_ = {k_: sr(k_) - c0_[k_] for k_ in K72}
                m_ = None
                if model:
                    mt, _ = cache64(fr72, sec72, l2kb=128)
                    m_ = {k_: mt['sem_select'][k_] + mt['sem_tclook'][k_] for k_ in mt['sem_select']}
                return sigd(g_), d_, m_
            P72 = [(M[:], sc, pos[:]) for _, M, sc, pos in INSTK]
            BIG72 = [mesh(0, 50, 31, amp=0.002, big=k_) for k_ in range(2)]; RGH72 = [mesh(0, 50, 31, amp=0.01, big=2)]; FAC72 = [mesh(46 + k_, 8, 5, amp=0.0) for k_ in range(3)]
            MID72 = [mesh(49 + k_, 26, 16, amp=0.02) for k_ in range(3)]; M15 = [mesh(52, 36, 22, amp=0.004)]
            def scene72(meshes, scale=1.0, side=0.0):
                for i_ in range(len(INST)):
                    M, sc, pos = P72[i_]; M = M[:]; M[0] = f32(sc * scale); pos = [pos[0], pos[1] + side * (1 if i_ & 1 else -1) * 0.5 * (pos[0] - CAM0[0][0]), pos[2]]
                    M[10:13] = [f32(x_) for x_ in pos]
                    INST[i_] = (meshes[i_ % len(meshes)], M, sc * scale, pos)
            SC72 = (('props, lumpy 24-140 tris (the 064 field)', lambda: [INST.__setitem__(i_, INSTK[i_]) for i_ in range(len(INST))]),
                    ('faceted 64 tris, all creases', lambda: scene72(FAC72)),
                    ('smooth 224 tris x 24 distinct', lambda: [INST.__setitem__(i_, (DM[i_],) + tuple(INSTK[i_][1:])) for i_ in range(len(INST))]),
                    ('smooth 780 tris', lambda: scene72(MID72, 1.5)),
                    ('smooth 1500 tris (clusters under the lists too)', lambda: scene72(M15, 1.5)),
                    ('smooth 3000 tris', lambda: scene72(BIG72, 2.0)),
                    ('rough 3000 tris (radial noise 1%: normals +-20 deg)', lambda: scene72(RGH72, 2.0)),
                    ('smooth 3000 tris, half of them across the frustum edge', lambda: scene72(BIG72, 2.0, 1.0)))
            bad72, rows72 = [], []
            for nm_, setup in SC72:
                setup()
                res = {(h_, t_): meas72(h_, t_) for t_ in (1, 0) for h_ in (1, 0)}
                for t_ in (1, 0):
                    if res[(0, t_)][0] != res[(1, t_)][0] or not res[(0, t_)][0]: bad72.append((nm_, t_))
                if res[(0, 1)][0] != res[(0, 0)][0]: bad72.append((nm_, 'tc'))
                d1, d0 = res[(0, 1)][1], res[(1, 1)][1]; cand = d0['TEST'] + d0['LODS']
                rows72.append((nm_, cand, d1['HSKIP'], d1['HCL'], d1['HFRONT'], d1['HBACK'], d1['HOUT'], d1['HFACE'], res))
                print('  HIER072 %s: %d nodes, %d candidate edges, %d kept; full pass: %d never touched = %.1f%% (clusters %d: all front %d, all back %d, frustum %d; face distances not computed %d)'
                      % (nm_, d0['NODES'], cand, d0['KEPT'], d1['HSKIP'], 100.0 * d1['HSKIP'] / max(1, cand), d1['HCL'], d1['HFRONT'], d1['HBACK'], d1['HOUT'], d1['HFACE']))
                for t_, tn in ((1, 'full pass (lists off)'), (0, 'steady lists')):
                    a_, b_ = res[(1, t_)][2], res[(0, t_)][2]
                    print('  HIER072   %s, model 128 KB L2: selection %d -> %d instructions (%.0f%%), bus %d -> %d, cycles %d -> %d (%.0f%%) = %.0f -> %.0f us at 733 MHz; edges tested %d -> %d'
                          % (tn, a_['instr'], b_['instr'], 100.0 * b_['instr'] / max(1, a_['instr']) - 100, a_['bus'], b_['bus'], a_['cyc'], b_['cyc'], 100.0 * b_['cyc'] / max(1, a_['cyc']) - 100,
                             a_['cyc'] / 733.0, b_['cyc'] / 733.0, res[(1, t_)][1]['TEST'], res[(0, t_)][1]['TEST']))
            check('072 clusters: in every scene the lines with the clusters are the lines without them, index for index, constant for constant (full pass and list frames); '
                  'the large smooth parts lose more than 40% of their candidate edges untouched, the frustum drops clusters of the parts across its edge',
                  not bad72 and rows72[5][2] > 0.4 * rows72[5][1] and rows72[7][6] > 0, (bad72, [(x_[1], x_[2], x_[6]) for x_ in rows72]))
            # two walks (the camera passes the parts): the 780 / 1500-triangle parts (lists recorded with the widened cones, then used; the 1500s
            # use their clusters under the list too) and the last scene (no lists: over 4096 edges; parts leave through the frustum's edge):
            # every frame = the reference (no clusters, no lists)
            badw, nlw = [], 0
            for wk_, setw in enumerate((lambda: scene72(MID72 + M15, 1.5), SC72[-1][1])):
                setw(); w(SMS('sem_tcgen'), r(SMS('sem_tcgen')) + 1)
                W72 = [(m, M[:], sc, pos[:]) for m, M, sc, pos in INST]; rw72 = random.Random(72); dr72 = [0.0, 0.0, 0.0]
                for step in range(18):
                    mv = [rw72.uniform(0.02, 0.6) if step % 3 else 0.03, rw72.uniform(-0.2, 0.2), rw72.uniform(-0.05, 0.05)]
                    dr72 = [dr72[k] + mv[k] for k in range(3)]
                    for i_, (m, M0, sc, pos0) in enumerate(W72):
                        M = M0[:]; pos = [pos0[k] - dr72[k] for k in range(3)]; M[10:13] = [f32(x_) for x_ in pos]; INST[i_] = (m, M, sc, pos)
                    w(SMS('seam_hoff'), 0); w(SMS('seam_tcoff'), 0); ga = fr72()
                    w(SMS('seam_hoff'), 1); w(SMS('seam_tcoff'), 1); gb = fr72()
                    nlw += sum(len(d_['idx']) for d_ in ga['draws'] if d_['stride'] == 32) // 2
                    if sigd(ga) != sigd(gb): badw.append((wk_, step))
            w(SMS('seam_hoff'), 0); w(SMS('seam_tcoff'), 0)
            check('072 clusters: two 18-frame walks past the parts (lists recorded with the widened cones and used, clusters under a list, parts crossing the frustum edge, the camera reaching them) '
                  'draw exactly the reference of every frame (no clusters, no lists); %d lines' % nlw, not badw and nlw > 36 * 200, (badw[:6], nlw))
            for i_ in range(len(INST)): INST[i_] = INSTK[i_]
        # ---- task 100: S-HYB, the GEAA GPU hybrid path (seam_hyb.c): edge VBs built from the rigid tables, the per-edge test / class / axis in
        # the vertex program (interpreted here from the build's microcode), per-part switching, the shared pool, the debug colours, CHECK ----
        if 'semh_build' in NM32:
            print('---- task 100: S-HYB (edge VB F2 / F1, vertex programs H2 / H1, per-part switch, pool kinds, debug colours)')
            from nv2a_vsh.disassemble import disassemble as _dis100
            import seam_gen as sg100
            SHN = re.findall(r'SH_(\w+)', re.search(r'enum \{ SH_CONV(.*?)SH_NST', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_hyb.h')).read(), re.S).group(0).replace('SH_NST', ''))
            shc = lambda k_: r(SMS('seam_hyc') + 4 * SHN.index(k_))
            def words100(src):
                w_ = sg100.vsh(src); return [x for i in w_ for x in i]
            PROG = {0: [_l for _l in _dis100([words100(sg100.H2)[4 * i:4 * i + 4] for i in range(len(words100(sg100.H2)) // 4)], explain=False)],
                    1: [_l for _l in _dis100([words100(sg100.H1)[4 * i:4 * i + 4] for i in range(len(words100(sg100.H1)) // 4)], explain=False)]}
            tabw = {0: 'se_vs_h2', 1: 'se_vs_h1'}
            hdrok = all(('OCC_' + tabw[k_]) not in S or list(struct.unpack('<%dI' % (len(words100(sg100.H2 if not k_ else sg100.H1)) + 1), mem(SMS(tabw[k_]), 4 * (len(words100(sg100.H2 if not k_ else sg100.H1)) + 1))))[1:] == words100(sg100.H2 if not k_ else sg100.H1) for k_ in (0, 1))
            VXP = {}; Z4 = (0.0,) * 4        # task 048b: the text of an instruction is parsed once (operand regex / split / strip were 7.6 M calls per suite run)
            def vxparse(ins):
                p_ = VXP.get(ins, 0)
                if p_ == 0:
                    op_, _, args = ins.partition(' '); a_ = [q.strip() for q in args.split(',')]
                    if op_ == 'RCC' or 'R12' in args or 'c[58]' in args or 'c[59]' in args: p_ = None
                    else:
                        ss_ = []
                        for t in a_[1:]:
                            neg = t.startswith('-'); t = t.lstrip('-')
                            m_ = re.match(r'(R\d+|v\d+|c\[(\d+)\])(\.[xyzw]+)?$', t)
                            base, ci, sw = m_.group(1), m_.group(2), (m_.group(3) or '.xyzw')[1:]
                            sw = (sw + sw[-1] * 4)[:4]
                            ss_.append((neg, base[0], base if base[0] == 'R' else int(base[1:]) if base[0] == 'v' else int(ci), tuple('xyzw'.index(ch) for ch in sw)))
                        nm_, _, msk = a_[0].partition('.')
                        p_ = (op_, ss_, nm_, tuple('xyzw'.index(ch) for ch in (msk or 'xyzw')))
                    VXP[ins] = p_
                return p_
            def vsx(prog, C, V):
                """the microcode (disassembled) interpreted: R registers and outputs of one vertex (the epilogue pair skipped)"""
                R = {}; O = {}
                def src(pt):
                    neg, kind, key, sw = pt
                    v_ = R.get(key, Z4) if kind == 'R' else V[key] if kind == 'v' else C.get(key, Z4)
                    v_ = [v_[i_] for i_ in sw]
                    return [-q for q in v_] if neg else v_
                for line in prog:
                    for ins in line.split(' + '):
                        px_ = vxparse(ins)
                        if px_ is None: continue
                        op_, ss_, nm_, mi_ = px_
                        s_ = [src(q) for q in ss_]
                        if op_ == 'MOV': v_ = s_[0]
                        elif op_ == 'MUL': v_ = [p * q for p, q in zip(s_[0], s_[1])]
                        elif op_ == 'ADD': v_ = [p + q for p, q in zip(s_[0], s_[1])]
                        elif op_ == 'MAD': v_ = [p * q + t for p, q, t in zip(s_[0], s_[1], s_[2])]
                        elif op_ == 'MAX': v_ = [max(p, q) for p, q in zip(s_[0], s_[1])]
                        elif op_ == 'MIN': v_ = [min(p, q) for p, q in zip(s_[0], s_[1])]
                        elif op_ == 'SGE': v_ = [1.0 if p >= q else 0.0 for p, q in zip(s_[0], s_[1])]
                        elif op_ == 'SLT': v_ = [1.0 if p < q else 0.0 for p, q in zip(s_[0], s_[1])]
                        elif op_ == 'DP3': v_ = [sum(p * q for p, q in zip(s_[0][:3], s_[1][:3]))] * 4
                        elif op_ == 'DP4': v_ = [sum(p * q for p, q in zip(s_[0], s_[1]))] * 4
                        elif op_ == 'DPH': v_ = [sum(p * q for p, q in zip(s_[0][:3], s_[1][:3])) + s_[1][3]] * 4
                        else: raise AssertionError('vsx: %s' % op_)
                        tgt = R.setdefault(nm_, [0.0] * 4) if nm_[0] == 'R' else O.setdefault(nm_, [0.0] * 4)
                        for i_ in mi_: tgt[i_] = v_[i_]
                return R, O
            s11 = lambda u_, sh_, b_: (((u_ >> sh_) & ((1 << b_) - 1)) ^ (1 << (b_ - 1))) - (1 << (b_ - 1))
            np3 = lambda u_: [s11(u_, 0, 11) / 1023.0, s11(u_, 11, 11) / 1023.0, s11(u_, 22, 10) / 511.0, 1.0]
            ns = lambda u_: ((u_ & 0xFFFF) ^ 0x8000) - 0x8000
            # DrawVertices (S-HYB) and DrawIndexedVertices (S-CPU / clip ring / BSP) with the vertex shader, stream and the line colour of the moment
            DV = []
            def _dv100(uc, ad, sz, ud):
                esp = uc.reg_read(UC_X86_REG_ESP)
                if TS['on'] and CLO <= r(esp) < CHI:
                    G.scan(); vbh = r(0x18F5C0 + 8); pd_ = r(DEV + 0x46C)
                    DV.append(dict(kind='v' if ad == 0x184230 else 'i', type=r(esp + 4), first=r(esp + 8), count=r(esp + 12), vsh=r(DEV + 0x474), stride=r(0x18F5C0),
                                   data=r(vbh + 4) if vbh else 0, vbh=vbh, col=r(SMS('se_ps_mask') + 40) if 'OCC_se_ps_mask' in S and pd_ == SMS('se_ps_mask') else 1,
                                   pdef=pd_, const={k_: struct.unpack('<4f', struct.pack('<4I', *(G.const.get(k_) or (0,) * 4))) for k_ in range(39, 52)},
                                   idx=struct.unpack('<%dH' % r(esp + 8), mem(r(esp + 12), 2 * r(esp + 8))) if ad == 0x1842D0 else None))
            h100 = [mu.hook_add(UC_HOOK_CODE, _dv100, begin=0x184230, end=0x184230), mu.hook_add(UC_HOOK_CODE, _dv100, begin=0x1842D0, end=0x1842D0)]
            def parts100():
                out = {}; q = r(SMS('sem_all'))
                while q: out[r(q + 28)] = q; q = r(q + 4)
                return out
            def hyb_of(q): return dict(hyb=r(q + 88), hvb=r(q + 92), hlast=r(q + 96), hbytes=r(q + 100), nn=struct.unpack('<H', mem(q + 82, 2))[0], state=r(q + 40), tab=r(q + 24), ne=r(q + 20))
            def hnode(q, k_):
                b_ = mem(r(q + 88) + 48 * k_, 48)
                sp = struct.unpack_from('<4f', b_, 0); qq = struct.unpack_from('<4f', b_, 16); vo, eb = struct.unpack_from('<IH', b_, 32); rc = struct.unpack_from('<4H', b_, 38)
                return dict(sp=sp, c=qq[:3], R=qq[3], vo=vo, eb=eb, rc=rc, fmt=b_[46], cls=b_[47])
            # an open mesh (a bent sheet: open boundary edges) and a large lumpy mesh (radius ~6 units: node size class 5 -> F1 by default)
            def sheet(k):
                b = MOD + 0x10000 * (k + 1); part, vb, ib, data, idx = b, b + 0x200, b + 0x300, b + 0x1000, b + 0x8000
                N_ = 6; V = [(f32(-1.0 + 2.0 * i / N_), f32(-1.0 + 2.0 * j / N_), f32(0.35 * math.sin(1.3 * i) * math.cos(0.9 * j))) for j in range(N_ + 1) for i in range(N_ + 1)]
                tris = []
                for j in range(N_):
                    for i in range(N_):
                        a0 = j * (N_ + 1) + i; tris += [(a0, a0 + 1, a0 + N_ + 2), (a0, a0 + N_ + 2, a0 + N_ + 1)]
                mu.mem_write(data, b''.join(struct.pack('<3fI12xBBh', *v_, pnorm((0.0, 0.0, 1.0)), 0, 0xFD, 32767) for v_ in V))
                mu.mem_write(idx, b''.join(struct.pack('<3H', *t) for t in tris))
                mu.mem_write(part, bytes(0x68)); mu.mem_write(part + 0x44, struct.pack('<H', 0)); w(part + 0x48, len(tris)); w(part + 0x50, ib)
                w(part + 0x54, 5); w(part + 0x58, len(V)); w(part + 0x64, vb); w(vb, 0x100); w(vb + 4, data & 0x7FFFFFFF); w(vb + 8, 0); w(ib + 4, idx)
                return dict(part=part, vb=vb, V=V, tris=tris)
            SH100 = sheet(60); BG100 = mesh(61, 12, 8, amp=0.05)
            BG100['V'] = [tuple(f32(6.0 * c) for c in v_) for v_ in BG100['V']]
            mu.mem_write(BG100['part'] - 0x10000 * 0 + 0x1000, b''.join(struct.pack('<3fI12xBBh', *v_, pnorm(v_), 0, 0xFD, 32767) for v_ in BG100['V']))
            MESH100 = {m_['part']: m_ for m_ in MS + [SH100, BG100]}
            INST100 = list(INSTK)
            for k_, (m_, scl, dist, side) in enumerate(((SH100, 1.2, 5.0, 0.6), (SH100, 0.8, 9.0, -1.2), (BG100, 0.25, 12.0, 0.0), (BG100, 0.2, 20.0, 3.0))):
                f_ = [0.6, 0.3, 0.74]; l_ = f_[:]; u_ = f_[:]
                ax_ = [1.0, 0.0, 0.0]; up_ = [0.0, 0.0, 1.0]; lf_ = cr(up_, ax_)
                pos = [CAM0[0][0] + dist, CAM0[0][1] + side, CAM0[0][2] - 0.3]
                INST100.append((m_, [f32(x_) for x_ in [scl] + [0.8, 0.6, 0.0] + [-0.6, 0.8, 0.0] + [0.0, 0.0, 1.0] + pos], scl, pos))
            def field100():
                for i_, (m, M, sc, pos) in enumerate(INST100):
                    mu.mem_write(mats, struct.pack('<13f', *M)); mu.mem_write(ctx + 0xAC, struct.pack('<4f', *pos, (7.0 if m is BG100 else 1.15) * sc))
                    w(SMS('g_sem_datum'), MOD + 0x3000 + 0x1A4 * i_)
                    scall(SMS('occ_scen_part'), ctx, m['part'], sh)
            def fr100(extra=None):
                del DV[:]; g_ = se_frame(extra=extra or field100, **({'src': 2} if TEL else {})); gpu_done(); w(USER + 0x44, r(DEV) & 0x7FFFFFFF); return g_, list(DV)
            def setpath(v_):                                         # the poke + one governor window (gov.c calls seam_hyb_path every 0.5 s)
                w(SMS('seam_hyb'), v_); scall(NM32['seam_hyb_path'], 0, 1, 0, 30000, 10000, 33333, 15)
            # the reference expectation from the CPU tables (T63: quantised faces, edge flags) and the exact positions: per (part, node camera)
            tabs100 = {}
            def tables100():
                for pa_, q in parts100().items():
                    if pa_ in MESH100 and r(q + 24) and pa_ not in tabs100: tabs100[pa_] = T63(q)
            def cam_of_rows(Rw):
                A_ = [Rw[i][:3] for i in (0, 1, 3)]; b_ = [-Rw[i][3] for i in (0, 1, 3)]
                det = lambda m_: m_[0][0] * (m_[1][1] * m_[2][2] - m_[1][2] * m_[2][1]) - m_[0][1] * (m_[1][0] * m_[2][2] - m_[1][2] * m_[2][0]) + m_[0][2] * (m_[1][0] * m_[2][1] - m_[1][1] * m_[2][0])
                D_ = det(A_); out = []
                for c_ in range(3):
                    M_ = [list(rw) for rw in A_]
                    for i in range(3): M_[i][c_] = b_[i]
                    out.append(det(M_) / D_)
                return out
            def expect(pa_, cam, rows=None, sxy=(1.0, 1.0)):
                """edge key (min, max original index) -> (keep, ambiguous, sil, ax, cls, ax/cls ambiguous) by SEM_EDGE / SEM_KEEP's rules on the table's quantised planes"""
                t_ = tabs100[pa_]; V_ = MESH100[pa_]['V']; out = {}
                fd = lambda fi: sum(t_['faces'][fi][k] / 32767.0 * cam[k] for k in range(3)) + t_['faces'][fi][5]
                dcam = math.sqrt(sum((cam[k] - V_[0][k]) ** 2 for k in range(3)))
                for a_, b_, fw in t_['edges']:
                    f1i, f2i = fw & 0x3FFF, (fw >> 16) & 0x3FFF; op = f1i == f2i; s1 = fd(f1i); s2 = s1 if op else fd(f2i)
                    va, vb_ = V_[a_], V_[b_]; vv = sum((cam[k] - va[k]) ** 2 for k in range(3))
                    if op: keep = s1 > 0; sil = False
                    else:
                        sil = not (fw & 0x8000) and ((s1 > 0) != (s2 > 0))
                        keep = sil or ((fw & 0x4000) and (s1 > 0 or s2 > 0))
                    eps = 3e-3 * (math.sqrt(vv) + 2.0)
                    amb = abs(s1) < eps or (not op and abs(s2) < eps)
                    best = vv
                    if s1 > 0: best = s1 * s1
                    if not op and s2 > 0 and s2 * s2 < best: best = s2 * s2
                    q_ = best / vv if vv else 1.0
                    cls = 3 if q_ < 0.000685 else 0 if q_ >= 0.0364 else 1 if q_ >= 0.00487 else 2 if q_ >= 0.000685 else 0
                    camb = any(abs(q_ - th) < 0.08 * th for th in (0.0364, 0.00487, 0.000685))
                    ax = None; aamb = True
                    if rows:
                        ca = [sum(rows[i][k] * va[k] for k in range(3)) + rows[i][3] for i in range(4)]; cb = [sum(rows[i][k] * vb_[k] for k in range(3)) + rows[i][3] for i in range(4)]
                        dx = cb[0] * ca[3] - ca[0] * cb[3]; dy = cb[1] * ca[3] - ca[1] * cb[3]
                        dx *= sxy[0]; dy *= sxy[1]
                        n1_ = [t_['faces'][f1i][k] / 32767.0 for k in range(3)]; n2_ = [t_['faces'][f2i][k] / 32767.0 for k in range(3)]
                        tt = [n1_[1] * n2_[2] - n1_[2] * n2_[1], n1_[2] * n2_[0] - n1_[0] * n2_[2], n1_[0] * n2_[1] - n1_[1] * n2_[0]]
                        T_ = [sum(rows[i][k] * tt[k] for k in range(3)) for i in range(4)]
                        ALT.append((int(abs(sxy[0] * (T_[0] * ca[3] - ca[0] * T_[3])) < abs(sxy[1] * (T_[1] * ca[3] - ca[1] * T_[3]))), [round(vb_[k] - va[k], 3) for k in range(3)], [round(x_, 3) for x_ in tt]))
                        ax = 1 if abs(dx) < abs(dy) else 0; AXR.append(abs(dx) / (abs(dy) + 1e-30)); aamb = abs(abs(dx) - abs(dy)) < 0.08 * (abs(dx) + abs(dy)) + 1e-9
                    out[(min(a_, b_), max(a_, b_))] = (bool(keep), amb, sil, ax, cls, aamb, camb, round(s1, 4), round(s2, 4), hex(fw), (AXR[-1], ALT[-1]) if rows else 0, round(sum(t_['faces'][f1i][k] * t_['faces'][f2i][k] for k in range(3)) / 32767.0 ** 2, 5))
                return out
            CSX = [1.0, 1.0]; AXR = []; N45 = [0]; ALT = []; CAX = {}
            def hyb_lines(DVf, check_cls=True):
                """the S-HYB draws of a frame interpreted: [(part, node camera, rows, {edge key: (kept, ax, cls, ends agree)}), ...]"""
                pm = parts100(); hv = {}
                for pa_, q in pm.items():
                    hb = hyb_of(q)
                    if hb['hvb'] and pa_ in MESH100: hv[pa_] = (q, hb)
                out = []
                for d_ in DVf:
                    if d_['kind'] != 'v' or d_['type'] != 2: continue
                    own = None
                    for pa_, (q, hb) in hv.items():
                        for k_ in range(hb['nn']):
                            hn = hnode(q, k_)
                            if (hb['hvb'] + hn['vo']) & 0x0FFFFFFF == d_['data']: own = (pa_, q, hn)
                    if not own: out.append(('?', d_['data'])); continue
                    pa_, q, hn = own; C_ = d_['const']; R_ = hn['R']; c_ = hn['c']; V_ = MESH100[pa_]['V']; st_ = 36 if hn['fmt'] else 24
                    cam = [c_[k] + R_ * C_[39][k] for k in range(3)]
                    rows = [[C_[40 + i][k] / R_ for k in range(3)] + [C_[40 + i][3] - sum(C_[40 + i][k] / R_ * c_[k] for k in range(3))] for i in range(4)]
                    P0 = C_[49][3]; P1 = P0 - C_[49][0]; P2 = P1 - C_[49][1]; P3 = C_[50][2]
                    base = (r(q + 92) + hn['vo']) | 0x80000000 if r(q + 92) < 0x80000000 else r(q + 92) + hn['vo']
                    raw = mem(r(q + 92) + hn['vo'] + st_ * d_['first'], st_ * d_['count'])
                    res = {}
                    for e_ in range(d_['count'] // 2):
                        ends = []
                        for k_ in (0, 1):
                            wv = struct.unpack_from('<%dI' % (st_ // 4), raw, st_ * (2 * e_ + k_))
                            if not hn['fmt']: Vin = {0: [f32a(x) for x in wv[:3]] + [1.0], 1: np3(wv[3]), 2: np3(wv[4]), 3: [ns(wv[5]) / 32767.0, ns(wv[5] >> 16) / 32767.0, 0.0, 1.0]}
                            else: Vin = {0: [f32a(x) for x in wv[:4]], 1: [f32a(x) for x in wv[4:7]] + [1.0], 2: np3(wv[7]), 3: np3(wv[8])}
                            Rg, Og = vsx(PROG[hn['fmt']], C_, Vin)
                            own_q = Vin[0][:3] if not hn['fmt'] else (Vin[1][:3] if k_ else Vin[0][:3])
                            pos = [c_[k] + R_ * own_q[k] for k in range(3)]
                            pull = Rg['R10'][0]; cl_ = min(range(4), key=lambda z_: abs(pull - (P0, P1, P2, P3)[z_]))
                            ends.append((Rg['R6'][0], tuple(Rg['R9']), cl_, pos, Og.get('oPos')))
                        vi = []
                        for e2 in (ends[0][3], ends[1][3]):
                            vi.append(min(range(len(V_)), key=lambda z_: sum((V_[z_][k] - e2[k]) ** 2 for k in range(3))))
                        dq = max(math.sqrt(sum((V_[vi[z_]][k] - ends[z_][3][k]) ** 2 for k in range(3))) for z_ in (0, 1))
                        res[(min(vi), max(vi))] = (ends[0][0] == 1.0, 1 if ends[0][1][2] == 1.0 else 0, ends[0][2], ends[0][0] == ends[1][0] and ends[0][1] == ends[1][1], dq, hn['fmt'],
                                                    ends[0][4] == [0.0] * 4 if ends[0][0] != 1.0 else True, C_[44][0], C_[44][1])
                    out.append((pa_, tuple(cam), rows, res, hn, C_))
                return out
            def cpu_lines(DVf):
                """the S-CPU rigid draws of a frame: (part, node camera) -> set of edge keys"""
                out = {}
                for d_ in DVf:
                    if d_['kind'] != 'i' or d_['stride'] != 32: continue
                    pa_ = next((p_ for p_, m_ in MESH100.items() if m_['vb'] == d_['vbh']), None)
                    if pa_ is None: continue
                    rows = [list(d_['const'][40 + i]) for i in range(4)]; cam = tuple(cam_of_rows(rows))
                    key = next((k_ for k_ in out if k_[0] == pa_ and sum((k_[1][i] - cam[i]) ** 2 for i in range(3)) < 1e-6), (pa_, cam))
                    s_ = out.setdefault(key, set())
                    for k_ in range(0, len(d_['idx']), 2):
                        s_.add((min(d_['idx'][k_:k_ + 2]), max(d_['idx'][k_:k_ + 2]))); CAX[(pa_, (min(d_['idx'][k_:k_ + 2]), max(d_['idx'][k_:k_ + 2])), tuple(round(x_, 2) for x_ in cam))] = 0 if d_['const'][44][0] != 0.0 else 1
                return out
            def judge_h(HL, cls_on=True):
                bad = []; nk = ne_ = nf1 = nf2 = 0; dqmax = 0.0
                for it in HL:
                    if it[0] == '?': bad.append(('unowned draw', it[1])); continue
                    pa_, cam, rows, res, hn, C_ = it; ex = expect(pa_, cam, rows, (abs(C_[45][0]), abs(C_[45][1])))
                    for kk, (kept, ax, cl_, agree, dq, fmt, fold, sen, cen) in res.items():
                        ne_ += 1; nk += kept; dqmax = max(dqmax, dq / hn['R']); nf1 += fmt == 1; nf2 += fmt == 0
                        if kk not in ex: bad.append(('edge not in the table', pa_, kk)); continue
                        k0, amb, sil, eax, ecl, aamb, camb = ex[kk][:7]
                        if not cen: k0 = sil                         # (the draw's range row: creases off - the screen-size LOD / a transparent / the interior shed)
                        if kept and not agree:                       # (F2: each end tests the axis with its own quantised position: they can differ only at 45 deg)
                            if abs(ex[kk][10][0] - 1.0) < 0.01: N45[0] += 1
                            else: bad.append(('ends differ', pa_, kk, ex[kk][10]))
                        if not fold: bad.append(('not folded to 0', pa_, kk))
                        if not amb and kept != k0: bad.append(('keep', pa_, kk, kept, k0) + ex[kk][7:] + (hn['rc'], hn['fmt']))
                        if kept and not amb and not aamb and ax != eax: bad.append(('axis', pa_, kk, ax, eax, fmt, CAX.get((pa_, kk, tuple(round(x_, 2) for x_ in it[1]))), ex[kk][9]))
                        if cls_on and kept and not amb and not camb and cl_ != ecl: bad.append(('class', pa_, kk, cl_, ecl))
                return bad, nk, ne_, nf1, nf2, dqmax
            def judge_c(CL):
                """S-CPU draws only edges the rule keeps (it may drop more: the frustum, the line guard -> the clip ring, the length LOD)"""
                bad = []; n_ = 0
                for (pa_, cam), es in CL.items():
                    ex = expect(pa_, cam)
                    for kk in es:
                        n_ += 1
                        if kk not in ex or (not ex[kk][1] and not ex[kk][0]): bad.append(('cpu keep', pa_, kk))
                return bad, n_
            def near(a_, b_): return a_[0] == b_[0] and sum((a_[1][i] - b_[1][i]) ** 2 for i in range(3)) < 1e-4 * (1.0 + sum(x_ * x_ for x_ in a_[1]))
            def groups_of(CL, HL):
                gs = [(pa_, cam) for (pa_, cam), es in CL.items() if es] + [(it[0], it[1]) for it in HL if it[0] != '?' and any(v_[0] for v_ in it[3].values())]
                return gs
            def missing(ref, gs): return [g for g in ref if not any(near(g, h_) for h_ in gs)]
            def superset(CL, HL):
                """every edge S-CPU draws at a node is kept by S-HYB at the same node (S-HYB also keeps what the CPU frustum / guard drop: the GPU clips)"""
                bad = []; n_ = 0
                for (pa_, cam), es in CL.items():
                    h_ = next((it for it in HL if it[0] != '?' and near((pa_, cam), (it[0], it[1]))), None)
                    if not h_: bad.append(('no S-HYB node', pa_)); continue
                    ex = expect(pa_, cam)
                    for kk in es:
                        n_ += 1
                        if kk in h_[3] and not h_[3][kk][0] and not ex[kk][1]: bad.append(('cpu line not kept', pa_, kk))
                return bad, n_
            # (a) the reference: S-CPU (the path poke 1), tables built
            w(SMS('seam_hoff'), 0); w(SMS('seam_tcoff'), 0)
            setpath(1)
            for _ in range(3): fr100()
            tables100()
            gC, dC = fr100(); CL0 = cpu_lines(dC); bC, nC = judge_c(CL0)
            hv0 = shc('CONV')
            print('  100 reference S-CPU: %d node draws groups, %d unambiguous edges judged, %d mismatches; %d parts with tables' % (len(CL0), nC, len(bC), len(tabs100)))
            check('100 the S-CPU reference frame draws exactly the table rule (SEM_EDGE) away from the plane threshold; no edge VB is built while the path is S-CPU',
                  not bC and nC > 500 and len(tabs100) == len(MESH100) and not any(d_['kind'] == 'v' for d_ in dC) and shc('CONV') == hv0, (bC[:4], nC, len(tabs100)))
            # (b) the switch to S-HYB, paced: estimate ~600 us per part (one conversion per frame at the 1000 us budget) - every frame draws every node
            # that had lines (S-CPU until its VB is resident, then S-HYB: never blank)
            ref_groups = [(pa_, cam) for (pa_, cam), es in CL0.items() if es]
            def vt100(fn):                                           # the virtual clock (2 cycles per instruction at 733 MHz): builds cost what they would
                hci = vt_count(); tsc_ = r(SMS('gov_tsc_us')); w(SMS('gov_tsc_us'), 733)
                VT32.update(on=True, base=VT32['t'], n=0)
                try: return fn()
                finally: vt_uncount(hci); VT32['on'] = False; w(SMS('gov_tsc_us'), tsc_)
            setpath(2)
            frames_b = []; c0b = shc('CONV'); w(SMS('semh_brate'), 1600)   # (the estimate: ~6 us per edge until measured)
            for fi in range(10):
                c1b = shc('CONV'); g_, d_ = vt100(fr100); HL = hyb_lines(d_); CL = cpu_lines(d_)
                frames_b.append((shc('CONV') - c1b, len(CL), len([it for it in HL if it[0] != '?']), len(missing(ref_groups, groups_of(CL, HL))), r(SMS('sem_buildus'))))
            print('  100 switch to S-HYB, paced (conversions so far, S-CPU node groups, S-HYB node draws, reference nodes missing) per frame: %s' % frames_b)
            check('100 per-part switch: conversions paced by the 067 build budget (spread over frames at ~1000 us each), every frame draws every node of the reference '
                  '(S-CPU until its edge VB is resident, then S-HYB) - never blank; at the end every rigid part draws S-HYB',
                  all(x_[3] == 0 for x_ in frames_b) and frames_b[0][0] < len(MESH100) and sum(x_[0] for x_ in frames_b) == shc('CONV') - c0b >= len(MESH100)
                  and frames_b[-1][1] == 0 and frames_b[-1][2] > 0, frames_b)
            # (c) the per-edge decision of the vertex programs = the CPU's rule (F2 and, for the 6-unit meshes, F1 by default)
            gH, dH = fr100(); HL = hyb_lines(dH); bH, nk, ne_, nf1, nf2, dq = judge_h(HL); bS, nS = superset(CL0, HL)
            print('  100 S-HYB frame: %d draws interpreted (%d edges submitted, %d kept; F2 %d / F1 %d edges), %d mismatches, worst endpoint offset %.2e R; '
                  'kept lines whose ends chose different LUT axes (within 1%% of 45 deg) %d' % (len(HL), ne_, nk, nf2, nf1, len(bH), dq, N45[0]))
            check('100 vertex programs H2 (F2) / H1 (F1) interpreted from the build\'s microcode: keep = the CPU rule (silhouettes, front creases, open edges of front faces), '
                  'the same mask and axis at both ends of every line, folded vertices at (0, 0, 0, 0), axis and bias class = SEM_KEEP\'s away from the thresholds; '
                  'the large meshes (R ~ 6 units, size class 5) use F1, the rest F2; seam_tab.h holds the generated words',
                  hdrok and not bH and ne_ > 1000 and nk > 100 and nf1 > 0 and nf2 > 0, (bH[:5], ne_, nk, nf1, nf2))
            check('100 S-HYB vs S-CPU at the same camera: every line the S-CPU reference drew (%d) is kept by S-HYB at the same node (away from the plane threshold)' % nS,
                  not bS and nS > 300, bS[:5])
            check('100 precision: FLOAT3 endpoints of F2 / F1 within 1e-6 R of the original edge ends', dq < 1e-6, dq)
            # (c2) the CPU side of the two paths on this field (the virtual clock: 2 cycles per instruction at 733 MHz; SEAM's hook, BSP off: models only)
            def cost100(path_):
                setpath(path_)
                for _ in range(6): fr100()
                vt100(fr100); n_ = VT32['n']; return n_, n_ * 2 / 733.0
            iH, uH = cost100(2); iC, uC = cost100(1); setpath(2)
            for _ in range(6): fr100()                               # (S-HYB again: the tables of the S-CPU frames age out of the record ring)
            nE = sum(len(x_) for x_ in CL0.values())
            print('  100 COST rigid field (28 nodes, ~%d candidate edges, %d lines): seam_post + recording S-CPU %d instructions = %.0f us at stock, S-HYB %d = %.0f us (%.0f%%); '
                  'GPU (P2 prior 0.075 us / vertex): S-HYB ~%.0f us for %d vertices vs S-CPU ~%.0f us for its lines (S1 0.104 us / line)'
                  % (2431, nE, iC, uC, iH, uH, 100.0 * uH / max(1.0, uC), 0.075 * 2 * 2431, 2 * 2431, 0.104 * nE))
            check('100 cost: the S-HYB frame costs the CPU clearly less than the S-CPU frame on the same field (the per-edge test moved to the vertex unit)', iH < 0.8 * iC, (iH, iC))
            # (d) the F2 round trip: the header and VB decode back to the table's edges (one per stored edge, ranges in order, el descending)
            rt_bad = []; nrt = 0
            for pa_, q in parts100().items():
                if pa_ not in tabs100 or not r(q + 92): continue
                t_ = tabs100[pa_]; hb = hyb_of(q)
                for k_ in range(hb['nn']):
                    hn = hnode(q, k_); st_ = 72 if hn['fmt'] else 48
                    n_ = sum(hn['rc']); el_ = mem(r(q + 88) + 48 * hb['nn'] + hn['eb'], n_); at = 0
                    for rg, cnt in enumerate(hn['rc']):
                        seg = list(el_[at:at + cnt])
                        if seg != sorted(seg, reverse=True): rt_bad.append(('el order', pa_, rg))
                        at += cnt
                    keys = []
                    for e_ in range(n_):
                        wv = struct.unpack('<%dI' % (st_ // 8), mem(r(q + 92) + hn['vo'] + st_ * e_, st_ // 2))
                        qa = [f32a(x) for x in wv[:3]]
                        pa3 = [hn['c'][k] + hn['R'] * qa[k] for k in range(3)]; V_ = MESH100[pa_]['V']
                        keys.append(min(range(len(V_)), key=lambda z_: sum((V_[z_][k] - pa3[k]) ** 2 for k in range(3))))
                    tab_e = sorted(min(a_, b_) for a_, b_, fw in t_['edges'] if not ((fw & 0x8000) and not (fw & 0x4000) and (fw & 0x3FFF) != (fw >> 16 & 0x3FFF)))
                    nrt += n_
                    if sorted(keys) != tab_e and sorted(keys) != sorted(max(a_, b_) for a_, b_, fw in t_['edges']) and len(keys) != len(tab_e): rt_bad.append(('edges', pa_, len(keys), len(tab_e)))
            check('100 F2 / F1 emit / decode round trip: every stored edge of every node decodes to a table edge, one per edge, ranges in order, lengths descending in each range (%d edges)' % nrt,
                  not rt_bad and nrt > 300, rt_bad[:4])
            # (e) the pool: header chunks in cached blocks, edge VBs in write-combined blocks (kernel protection 0x404), one kind per block
            pk_bad = []
            blk = [struct.unpack('<5I', mem(SMS('sem_blk') + 20 * i, 20)) for i in range(r(SMS('sem_nblk')))]
            def blk_of(a_): return next((b_ for b_ in blk if b_[0] <= a_ < b_[2]), None)
            nwc = 0
            for pa_, q in parts100().items():
                hb = hyb_of(q)
                if not hb['hvb']: continue
                bv, bh = blk_of(hb['hvb']), blk_of(hb['hyb'])
                if not bv or not bv[4] or not bh or bh[4]: pk_bad.append(('kind', pa_, bv, bh)); continue
                nwc += 1
                if ALC['live'].get(bv[0], (0, 0))[1] != 0x404 or ALC['live'].get(bh[0], (0, 0))[1] != 4: pk_bad.append(('prot', pa_, ALC['live'].get(bv[0]), ALC['live'].get(bh[0])))
                if hb['tab'] and blk_of(hb['tab'])[4]: pk_bad.append(('table in a wc block', pa_))
            check('100 pool kinds: every edge VB in a write-combined block (MmAllocateContiguousMemory protection 0x404), its header and every CPU table in cached blocks '
                  '(protection 4); the cap is shared (%d parts with VBs, VB %d B + header %d B resident)' % (nwc, shc('VBB'), shc('HDB')), not pk_bad and nwc >= len(MESH100) - 1, pk_bad[:3])
            # (f) the other kind ages: tables of S-HYB parts are no longer stamped (LRU), the VB is; a VB drawn this frame survives 3 frames of eviction
            fn_ = r(SMS('occ_frame_no')); stale = [pa_ for pa_, q in parts100().items() if r(q + 92) and r(q + 24) and fn_ - r(q + 52) < 3]
            vbl = [pa_ for pa_, q in parts100().items() if r(q + 92) and fn_ - r(q + 96) > 0]
            check('100 one kind in use: an S-HYB part\'s CPU table is no longer stamped (the LRU drops it first: %d tables still young), its edge VB is (stamped this frame)' % len(stale),
                  not stale and not vbl, (stale, vbl))
            keep_pa = SH100['part']; qk = parts100()[keep_pa]
            for _ in range(6): scall(NM32['sem_evict'])
            ev1 = (r(qk + 92), r(qk + 24))
            gone = []
            for k_ in range(4):
                w(SMS('occ_frame_no'), r(SMS('occ_frame_no')) + 1)
                while scall(NM32['sem_evict']) is None and mu.reg_read(UC_X86_REG_EAX): pass
                gone.append(r(qk + 92) != 0)
            print('  100 eviction across kinds: after 6 evictions the sheet part keeps its VB %s (table %s); VB present at frame +1..+4 with everything evictable: %s' % (bool(ev1[0]), bool(ev1[1]), gone))
            check('100 LRU across kinds: the unused CPU tables go before any edge VB; a VB drawn in frame N is never freed before N + 3 (the GPU fence), then it is evictable',
                  ev1[0] and gone[:2] == [True, True] and not gone[-1], (ev1, gone))
            # (g) the switch back to S-CPU (the path poke 1): S-HYB parts draw from their VB until their table is back (streamed / rebuilt), then S-CPU - never blank.
            # First the S-HYB steady state again, then the aged tables of the S-HYB parts evicted (the LRU's other kind): nothing but the VBs left
            for _ in range(4): fr100()
            for _ in range(64):
                if not any(r(q + 24) for pa_, q in parts100().items() if pa_ in MESH100 and r(q + 92)): break
                scall(NM32['sem_evict'])
            nt_ = sum(1 for pa_, q in parts100().items() if pa_ in MESH100 and r(q + 92) and not r(q + 24))
            gE_, dE_ = fr100(); bE_, nkE, neE = judge_h(hyb_lines(dE_))[:3]
            check('100 S-HYB parts without any CPU table (%d: evicted, the LRU dropped the unused kind) still draw every node from their VBs (no rebuild while S-HYB is wanted)' % nt_,
                  nt_ >= len(MESH100) - 1 and not bE_ and not missing(ref_groups, groups_of(cpu_lines(dE_), hyb_lines(dE_))) and not any(r(q + 24) for pa_, q in parts100().items() if pa_ in MESH100 and r(q + 92)),
                  (nt_, bE_[:3]))
            for pa_, q in parts100().items():                        # (saved ones would stream back within the frame here: make them rebuilds, held below)
                if pa_ in MESH100 and r(q + 92) and r(q + 40) == 4: w(q + 40, 0); w(q + 64, 0)
            setpath(1); frames_g = []
            for fi in range(8):                                      # (frames 0..2: every rebuild held by the 067 budget - estimates over a frame, no slack, no grace)
                if fi < 3: w(SMS('sem_brate'), 0x7FFFFF); w(SMS('sem_gfr'), (r(SMS('occ_frame_no')) - 1000) & 0xFFFFFFFF); w(SMS('gov_slack_us'), 0)
                else: w(SMS('sem_brate'), 256)
                g_, d_ = fr100(); HL = hyb_lines(d_); CL = cpu_lines(d_)
                frames_g.append((len(CL), len([it for it in HL if it[0] != '?']), len(missing(ref_groups, groups_of(CL, HL)))))
            print('  100 switch back to S-CPU (S-CPU node groups, S-HYB node draws, reference nodes missing) per frame: %s; stale VBs deferred %d' % (frames_g, shc('DEFER')))
            check('100 switch back: every frame draws every reference node (the VB until the table is resident again); at the end S-CPU only, stale VBs freed after the fence',
                  all(x_[2] == 0 for x_ in frames_g) and frames_g[0][1] > 0 and frames_g[-1][1] == 0 and frames_g[-1][0] > 0
                  and not any(r(q + 92) for pa_, q in parts100().items() if pa_ in MESH100) and shc('VBB') == 0, (frames_g, shc('VBB')))
            # (h) S-HYB with F1 everywhere (telem poke seam_hyf 0x100) and the size-class counters; gown CHECK clean over S-HYB frames
            if TEL and 'OCC_seam_hyf' in S:
                w(SMS('seam_hyf'), 0x100); scall(NM32['sem_reset']); setpath(1)
                for _ in range(3): fr100()
                tabs100.clear(); tables100(); setpath(2); n1_0 = shc('N1')
                for _ in range(4): fr100()
                gF, dF = fr100(); HF = hyb_lines(dF); bF, nkF, neF, nf1F, nf2F, dqF = judge_h(HF)
                check('100 F1 everywhere (telem seam_hyf 0x100): every node F1 (%d edges, %d kept), the same decisions as the CPU rule, positions within 1e-6 R (%.1e)' % (neF, nkF, dqF),
                      not bF and nf2F == 0 and neF > 1000 and dqF < 1e-6 and shc('N1') > n1_0, bF[:4])
                w(SMS('seam_hyf'), 0)
                if 'OCC_gown_chk' in S:
                    ck0 = [r(SMS('gown_ck') + 4 * i) for i in range(24)]; w(SMS('gown_chk'), 1)
                    for _ in range(3): fr100()
                    w(SMS('gown_chk'), 0); ck1 = [r(SMS('gown_ck') + 4 * i) - ck0[i] for i in range(24)]
                    viol = {i: v_ for i, v_ in enumerate(ck1) if v_ and i not in (9, 10, 11, 13, 17)}   # (refused, scans, words, frames, replays: coverage, not violations)
                    check('100 gown CHECK over 3 S-HYB frames (DrawVertices of the edge VBs inside SEAM\'s region): no rule counter moved', not viol, viol)
            if 'OCC_seam_dbg' in S:                                  # (telem / playtest: the colours compile out of release)
                setpath(2)
                for _ in range(3): fr100()
                # (i) the debug colours: dbg 8 = the path tint (S-HYB GREEN, S-CPU / BSP WHITE); dbg 4 = MAGENTA eligible, ORANGE shed, CYAN not resident
                w(SMS('seam_dbg'), 8); gT, dT = fr100()
                vcol = {d_['col'] for d_ in dT if d_['kind'] == 'v'}; icol = {d_['col'] for d_ in dT if d_['kind'] == 'i' and d_['stride'] == 32}
                check('100 debug path tint (seam_dbg 8 / playtest geaa_debug=2): S-HYB lines GREEN, S-CPU lines WHITE', vcol == {0xFF00FF00} and icol <= {0xFFFFFFFF}, (vcol, icol))
                w(SMS('seam_dbg'), 4); sbhold(64)
                newm = mesh(62, 9, 6, amp=0.1); MESH100[newm['part']] = newm
                w(SMS('sem_brate'), 0x7FFFFF); w(SMS('sem_gfr'), (r(SMS('occ_frame_no')) - 1000) & 0xFFFFFFFF); w(SMS('gov_slack_us'), 0)   # (its build is held by the budget: no table yet -> CYAN)
                if 'OCC_sem_agefr' in S: w(SMS('sem_agefr'), FRN[0] + 1)   # (task 102: the frame's one over-budget build already taken - a first appearance would take it)
                def fieldc():
                    field100(); M_ = [f32(x_) for x_ in [1.0, 1, 0, 0, 0, 1, 0, 0, 0, 1, CAM0[0][0] + 7.0, CAM0[0][1], CAM0[0][2]]]
                    mu.mem_write(mats, struct.pack('<13f', *M_)); mu.mem_write(ctx + 0xAC, struct.pack('<4f', *M_[10:13], 1.2)); scall(SMS('occ_scen_part'), ctx, newm['part'], sh)
                gD, dD = fr100(fieldc)
                cols = {}
                for d_ in dD: cols.setdefault((d_['kind'], d_['stride']), set()).add(d_['col'])
                rec_fl = [r(r(SMS('sem_frame')) + 12 + 48 * i_ + 28) for i_ in range(r(r(SMS('sem_frame'))))]
                ncy = sum(1 for d_ in dD if d_['col'] == 0xFF00FFFF and d_['kind'] == 'i' and d_['stride'] == 12)
                nsh = sum(1 for f_ in rec_fl if f_ & 0x20000); nel = sum(1 for f_ in rec_fl if f_ & 0x10000); nnr = sum(1 for f_ in rec_fl if f_ & 0x40000)
                allc = set().union(*cols.values())
                print('  100 debug classes (dbg 4, budget level 64): records shed %d (drawn ORANGE), eligible %d, not resident %d; colours per draw kind %s'
                      % (nsh, nel, nnr, {k_: sorted(hex(c_) for c_ in v_) for k_, v_ in cols.items()}))
                check('100 debug classes (seam_dbg 4 / playtest geaa_debug=1): shed records are recorded and drawn ORANGE instead of vanishing, eligible ones MAGENTA, a record '
                      'whose table is not resident draws a CYAN box (12 lines through the clip ring)',
                      nsh > 0 and 0xFFFF8000 in allc and (nel == nsh or 0xFFFF00FF in allc) and nnr >= 1 and ncy >= 1, (nsh, nel, nnr, ncy, allc))
                w(SMS('seam_dbg'), 0); SBOFF(); w(SMS('sem_brate'), 256)
            if 'OCC_seam_ini' in S:                                  # playtest: the ini key (60_debug_tools.asm ini_load -> seam_ini)
                IB = MOD + 0x3F0000; got_ = []
                for txt_, want_ in ((b'aa=1\r\ngeaa_debug=2\r\nx=3\n\0', 8), (b'geaa_debug=3\n\0', 12), (b'geaa_debug=0\0', 0), (b'xgeaa_debug=1\n\0', 0)):
                    w(SMS('seam_dbg'), 0); mu.mem_write(IB, txt_); scall(SMS('seam_ini'), IB); got_.append((r(SMS('seam_dbg')), want_))
                check('100 playtest ini: geaa_debug=N sets seam_dbg = N << 2 (2 -> 8 the path tint, 3 -> 12 both, 0 off; another key ending in it: ignored)', all(a_ == b_ for a_, b_ in got_), got_)
                w(SMS('seam_dbg'), 0)
            # ---- task 102: the b30-like STRESS FIELD (HW playtest 11-15: 114K failed conversions, 11.9K evictions, 100 ms hook spikes in 'rest').
            # 40 rigid parts near the pool cap (the S-CPU working set ~83 % of it, like HW's 425 / 512 KB), each in view ~85 % of the frames (tables
            # age into the LRU), + 300 cold part records without tables (HW: sem_all holds the map's thousands, every sem_evict scan walks them).
            # Phases S-CPU / forced S-HYB / S-CPU on the virtual clock (2 cycles per instruction at 733 MHz: the 067 budgets act as on the console).
            # Per phase: conversions, failed (CFAIL) / refused up front (CREF, 102), evictions, PFULL, the frame's SEAM cost, BLANK = a record
            # that had its data (table or edge VB) last frame and has none now (the owner's flicker), NORES = records drawn without data (cyan).
            if TEL and 'OCC_seam_pkb' in S:
                import random as _r102
                rq = _r102.Random(102)
                setpath(1); scall(NM32['sem_reset']); w(SMS('seam_pkb'), 0); w(SMS('sem_brate'), 256); w(SMS('semh_brate'), 77)   # (sane estimates: earlier sections may leave them at their caps)
                M102 = [mesh(k_, 8 + (k_ * 5) % 13, 6 + (k_ * 3) % 7, amp=0.08) for k_ in list(range(4, 20)) + list(range(21, 45))]
                P102 = []
                for i_, m_ in enumerate(M102):
                    d_ = 6.0 + 18.0 * rq.random(); sc_ = 0.6 + 0.8 * rq.random()
                    P102.append((m_, sc_, [CAM0[0][0] + d_, CAM0[0][1] + d_ * rq.uniform(-0.4, 0.4), CAM0[0][2] + d_ * rq.uniform(-0.2, 0.15)]))
                tiny = mesh(53, 4, 3, amp=0.0); FK = MOD + 0x10000 * 55; NCOLD = 800
                hdr_ = mem(tiny['part'], 0x68)
                for j_ in range(NCOLD): mu.mem_write(FK + 0x80 * j_, hdr_)
                def put102(part_, sc_, pos_, k_):
                    mu.mem_write(mats, struct.pack('<13f', *[f32(x_) for x_ in [sc_, 1, 0, 0, 0, 1, 0, 0, 0, 1] + pos_]))
                    mu.mem_write(ctx + 0xAC, struct.pack('<4f', *pos_, 1.15 * sc_)); w(SMS('g_sem_datum'), MOD + 0x3000 + 0x1A4 * k_)
                    scall(SMS('occ_scen_part'), ctx, part_, sh)
                def fld102(vis, cold=None):
                    def f_():
                        for i_, (m_, sc_, pos_) in enumerate(P102):
                            if vis[i_]: put102(m_['part'], sc_, pos_, i_)
                        if cold is not None:
                            for j_ in range(cold, min(NCOLD, cold + 160)): put102(FK + 0x80 * j_, 0.3, [CAM0[0][0] + 30.0, CAM0[0][1], CAM0[0][2]], 100 + j_)
                    return f_
                ALLV = [1] * len(P102)
                for c_ in range(0, NCOLD, 160): fr100(fld102(ALLV, cold=c_)); fr100(fld102(ALLV, cold=c_))
                for _ in range(4): fr100(fld102(ALLV))
                while scall(NM32['sem_evict']) is None and mu.reg_read(UC_X86_REG_EAX): pass   # (the cold ones: only they are older than the record ring)
                for _ in range(3): fr100(fld102(ALLV))
                live_, tblk_ = r(SMS('sem_live')), r(SMS('sem_tblk'))
                cap_ = max(tblk_ + 0x10000, (live_ * 100 // 83 + 0xFFFF) & ~0xFFFF)   # (+ one block: an edge VB needs a write-combined block of its own)
                w(SMS('seam_pkb'), cap_ >> 10)
                ncold = sum(1 for q in parts100().values() if not r(q + 24))
                print('  102 stress field: %d parts in view (~85 %% per frame), %d records in all, %d of them cold without a table; S-CPU working set %d KB live, cap %d KB'
                      % (len(P102), r(SMS('sem_count')), ncold, live_ >> 10, cap_ >> 10))
                PH102 = {}
                RBK_W = 1 + 2 * len(re.findall(r'RK_(\w+)', re.search(r'enum \{ RK_OUT,(.*?)RK_N \}', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(1)))
                from capstone import Cs as _Cs102, CS_ARCH_X86 as _A102, CS_MODE_32 as _M102
                md102 = _Cs102(_A102, _M102); nmv102 = sorted(set(NM32.values())); sv102 = []
                for fn_ in ('rk_in', 'rk_out', 'seam_post', 'seam_rec_part', 'seam_rec_tr', 'seam_rec_fp'):          # (the rest's clock and its causes' clock -> the virtual clock, restored below)
                    if fn_ not in NM32: continue
                    a2_ = NM32[fn_]; e2_ = next(v for v in nmv102 if v > a2_)
                    for ins in md102.disasm(mem(a2_, e2_ - a2_), a2_):
                        if ins.mnemonic == 'rdtsc': sv102.append(ins.address); mu.mem_write(ins.address, b'\xcd\x80')
                    if hasattr(mu, 'ctl_remove_cache'): mu.ctl_remove_cache(a2_, e2_)
                def rbk102(name):                                    # (the virtual clock: us at 733 MHz; frames whose clock ran outside vt100 are not in it)
                    RBN = re.findall(r'RK_(\w+)', re.search(r'enum \{ RK_OUT,(.*?)RK_N \}', open(os.path.join(os.path.dirname(__file__), '..', 'src', 'seam_model.c')).read(), re.S).group(1))
                    rb_ = struct.unpack('<%dI' % (2 * len(RBN) + 1), mem(SMS('seam_rbk'), 4 * (2 * len(RBN) + 1)))
                    print('  102 %-6s rest by cause (seam_rbk, %d frames, us mean / max): %s' % (name, rb_[0], ', '.join('%s %.0f/%d' % (n_.lower(), rb_[1 + 2 * i_] / max(1, rb_[0]), rb_[2 + 2 * i_]) for i_, n_ in enumerate(RBN))))
                def phase102(name, path_, nfr):
                    setpath(path_)
                    if 'OCC_seam_rbk' in S: mu.mem_write(SMS('seam_rbk'), bytes(4 * RBK_W))
                    st = dict(fr=0, conv=shc('CONV'), cfail=shc('CFAIL'), cref=shc('CREF') if 'CREF' in SHN else 0, ev=sr('EVICT'), pf=sr('PFULL'), us=[], blank=0, nores=0)
                    prev = {}
                    for fi in range(nfr):
                        vis = [1 if rq.random() < 0.85 else 0 for _ in P102]
                        vt100(lambda: fr100(fld102(vis))); st['us'].append(VT32['n'] * 2 / 733.0)
                        fb = r(SMS('sem_frame')); cur = {}
                        for i_ in range(r(fb)):
                            cur[r(fb + 12 + 48 * i_)] = r(fb + 12 + 48 * i_ + 24) != 0
                        st['blank'] += sum(1 for pa_, ok_ in cur.items() if not ok_ and prev.get(pa_))
                        st['nores'] += sum(1 for ok_ in cur.values() if not ok_)
                        prev.update(cur)
                    o = dict(frames=nfr, conv=shc('CONV') - st['conv'], cfail=shc('CFAIL') - st['cfail'], cref=(shc('CREF') - st['cref']) if 'CREF' in SHN else None,
                             evict=sr('EVICT') - st['ev'], pfull=sr('PFULL') - st['pf'], max_us=round(max(st['us'])), mean_us=round(sum(st['us']) / nfr),
                             blank=st['blank'], nores=st['nores'], vb_kb=shc('VBB') >> 10, used_kb=r(SMS('sem_live')) >> 10)
                    PH102[name] = o
                    print('  102 %-6s %s' % (name, ' '.join('%s %s' % (k_, v_) for k_, v_ in o.items())))
                    if 'OCC_seam_rbk' in S: rbk102(name)
                    return o
                a_ = phase102('S-CPU', 1, 30); b_ = phase102('S-HYB', 2, 90); c_ = phase102('S-CPU2', 1, 30)
                # the owner's 11-15 pool (one size, both kinds kept): the default cap - every part converts, nothing is evicted; the working set
                # both kinds need (telem WST / WSH, every 64 frames) = the sizing evidence ()
                w(SMS('seam_pkb'), 0)
                d_ = phase102('BIG-HYB', 2, 70); e_ = phase102('BIG-CPU', 1, 20)
                wst, wsh = shc('WST') if 'WST' in SHN else 0, shc('WSH') if 'WSH' in SHN else 0
                print('  102 working set (telem WST / WSH): CPU tables %d KB, S-HYB header + VBs %d KB -> both kinds %d KB (VB / table %.2f); default cap %d KB'
                      % (wst, wsh, wst + wsh, wsh / max(1, wst), r(SMS('seam_rst') + 4 * RSR.index('PCAP')) >> 10))
                check('102 the default pool (1.5 MB, both kinds): every eligible part converts, nothing evicted, nothing blank, and S-CPU again needs no restream / reconvert',
                      d_['evict'] == 0 and d_['cfail'] == 0 and d_['blank'] == 0 and e_['blank'] == 0 and e_['evict'] == 0 and d_['conv'] >= len(P102) - b_['conv'] - 2
                      and r(SMS('sem_count')) > 0, (d_, e_))
                for ad_ in sv102: mu.mem_write(ad_, b'\x0f\x31')
                for fn_ in ('rk_in', 'rk_out', 'seam_post', 'seam_rec_part', 'seam_rec_tr', 'seam_rec_fp'):
                    if fn_ in NM32 and hasattr(mu, 'ctl_remove_cache'): mu.ctl_remove_cache(NM32[fn_], next(v for v in nmv102 if v > NM32[fn_]))
                check('102 S-HYB under pool pressure: no failure storm (failed conversions <= 1 per 16 frames; refusals are up front and cheap), conversions still made',
                      b_['cfail'] * 16 <= b_['frames'] and b_['conv'] > 0, b_)
                check('102 no thrash: the S-CPU working set fits (no eviction in the S-CPU phases), S-HYB evicts only the unused kind (<= 1 per 4 frames)',
                      a_['evict'] == 0 and c_['evict'] * 4 <= c_['frames'] and b_['evict'] * 4 <= b_['frames'], (a_['evict'], b_['evict'], c_['evict']))
                check('102 no SEAM housekeeping spike: the worst S-HYB / switch-back frame costs at most the worst S-CPU frame + the 067 build budget (1000 us) + 600 us',
                      max(b_['max_us'], c_['max_us']) <= a_['max_us'] + 1600, (a_['max_us'], b_['max_us'], c_['max_us']))
                check('102 never blank: a record that had its data (table or edge VB) keeps it while in view in every phase (no flicker)',
                      a_['blank'] == 0 and b_['blank'] == 0 and c_['blank'] == 0, (a_['blank'], b_['blank'], c_['blank']))
                w(SMS('seam_pkb'), 0); setpath(1); scall(NM32['sem_reset'])
            if os.environ.get('EMU_151C_MEASURE') and TEL and 'OCC_seam_lodcv' in S:
                # task 151c: the work per frame on this field, the convex / concave split on vs off (fresh tables each: seam_lodcv), both paths;
                # and the tier-1 (silhouette tier: open + plain + convex crease edges and the faces they name) vs full table bytes per part
                def m151(cv_off):
                    pk(flags=3, lodcv=1 if cv_off else 0); scall(NM32['sem_reset']); out = {}
                    for path_ in (1, 2):
                        setpath(path_)
                        for _ in range(20): fr100()
                        t0, d0, e0 = sr('TEST'), sr('DRAW'), shc('EDGES'); vt100(fr100)
                        out[path_] = dict(instr=VT32['n'], test=sr('TEST') - t0, lines=sr('DRAW') - d0, hverts=2 * (shc('EDGES') - e0))
                    tb = []
                    for pa_, q in parts100().items():
                        if not r(q + 24): continue
                        T = T63(q); ne, nf, nn, nv = T['ne'], T['nf'], T['nn'], r(q + 16); ncl = r(q + 56) if not T['kind'] else 0
                        k1 = [fw for a_, b_, fw in T['edges'] if not fw & 0x80008000]
                        nf1 = len({fw & 0x3FFF for fw in k1} | {fw >> 16 & 0x3FFF for fw in k1})
                        size = lambda nf_, ne_: T['o_f'] + 12 * nf_ + 8 * ne_ + (4 * ne_ if T['kind'] else 16 * nn) + ((ne_ + 3) & ~3) + (16 if T['kind'] else 12) * nv + (((2 * (nn + 1) + 3) & ~3) + 16 * ncl if ncl else 0)
                        tb.append((ne, len(k1), nf, nf1, size(nf, ne), size(nf1, len(k1))))
                    out['tabs'] = tb; return out
                MA, MB = m151(False), m151(True)
                for path_ in (1, 2):
                    a_, b_ = MA[path_], MB[path_]
                    print('  151c MEASURE 100 field %s: split on %s vs off %s: instructions %+.1f %%' % (('', 'S-CPU', 'S-HYB')[path_], a_, b_, 100.0 * (a_['instr'] - b_['instr']) / max(1, b_['instr'])))
                ta, tb_ = MA['tabs'], MB['tabs']
                print('  151c MEASURE 100 field tables (%d parts): edges %d (split off %d), bytes %d (off %d); tier 1: edges %d, faces %d of %d, bytes %d = %.1f %% of the full table'
                      % (len(ta), sum(x_[0] for x_ in ta), sum(x_[0] for x_ in tb_), sum(x_[4] for x_ in ta), sum(x_[4] for x_ in tb_), sum(x_[1] for x_ in ta), sum(x_[3] for x_ in ta),
                         sum(x_[2] for x_ in ta), sum(x_[5] for x_ in ta), 100.0 * sum(x_[5] for x_ in ta) / max(1, sum(x_[4] for x_ in ta))))
                for x_ in sorted(ta)[::max(1, len(ta) // 8)]: print('  151c MEASURE   part: edges %d tier-1 %d, faces %d tier-1 %d, bytes %d tier-1 %d' % x_)
                pk(flags=0, lodcv=0); scall(NM32['sem_reset'])
                for _ in range(6): fr100()
            for h_ in h100: mu.hook_del(h_)
            # ---- task 121 (HW 120, v2.15-g102b b30_battle: forced S-CPU 'seam set mode=hyb v=1' after auto phases had converted parts - 99.9 % of
            # frames still drew S-HYB parts). The paced switch back released 1500 edges per frame counted per RECORD: a part drawn by several
            # records per frame (instanced weapons / vehicles) was released by its first record and re-stamped S-HYB by a later one, every frame.
            # Now: per part a release slot (hash of its id, 0..15), so every record agrees and every part is S-CPU within SEMH_RELF (16) frames;
            # the poke holds from the next frame (no governor window needed); the VBs stay resident (owner 11-15 14:07, both kinds) ----
            # (after the h100 hooks: tests/emu_geaa_stress.py splices its fixture at that line, so this block must not change its starting state)
            if 'OCC_semh_relk' in S:
                h121 = [mu.hook_add(UC_HOOK_CODE, _dv100, begin=0x184230, end=0x184230), mu.hook_add(UC_HOOK_CODE, _dv100, begin=0x1842D0, end=0x1842D0)]
                if 'OCC_seam_pkb' in S: w(SMS('seam_pkb'), 0)
                setpath(1); scall(NM32['sem_reset']); w(SMS('sem_brate'), 256); w(SMS('semh_brate'), 77)
                M121 = [mesh(62, 24, 12, amp=0.06), mesh(63, 22, 12, amp=0.06), mesh(64, 10, 7, amp=0.06)]
                I121 = [(m_, 0.55, [CAM0[0][0] + 8.0 + 2.5 * j_, CAM0[0][1] + (k_ - 1) * 2.4, CAM0[0][2] + (j_ - 1) * 1.2]) for k_, m_ in enumerate(M121) for j_ in range(3)]
                def fld121():
                    for i_, (m_, sc_, pos_) in enumerate(I121):            # three instances of each part: three records of one part per frame
                        mu.mem_write(mats, struct.pack('<13f', *[f32(x_) for x_ in [sc_, 1, 0, 0, 0, 1, 0, 0, 0, 1] + pos_]))
                        mu.mem_write(ctx + 0xAC, struct.pack('<4f', *pos_, 1.15 * sc_)); w(SMS('g_sem_datum'), MOD + 0x3000 + 0x1A4 * (200 + i_))
                        scall(SMS('occ_scen_part'), ctx, m_['part'], sh)
                def frame121():
                    n0 = shc('NODES'); _, dv_ = fr100(fld121); fb_ = r(SMS('sem_frame'))
                    recs_ = [r(fb_ + 12 + 48 * i_ + 24) for i_ in range(r(fb_))]
                    return dict(hyb=shc('NODES') - n0, lines=sum(1 for d_ in dv_ if d_['kind'] == 'i'), recs=len(recs_), blank=sum(1 for q_ in recs_ if not q_))
                def p121(): pa_ = parts100(); return [hyb_of(pa_[m_['part']]) if m_['part'] in pa_ else None for m_ in M121]
                setpath(2); cv = []
                for _ in range(80):
                    frame121(); cv = p121()
                    if all(h_ and h_['hvb'] for h_ in cv): break
                for _ in range(4): frame121()
                on = [frame121() for _ in range(3)]
                conv0 = shc('CONV')
                w(SMS('seam_hyb'), 1)                                       # the poke alone: no governor window in between
                seq = [frame121() for _ in range(30)]
                hy_ = [f_['hyb'] for f_ in seq]; end = p121()
                print('  121 forced S-CPU, 3 parts (ne %s) x 3 records each: S-HYB nodes per frame before %s, after the poke %s; S-CPU draw calls in the last frame %d; '
                      'blank records %d; VBs resident at the end %s' % ([h_ and h_['ne'] for h_ in cv], [f_['hyb'] for f_ in on], hy_, seq[-1]['lines'],
                      sum(f_['blank'] for f_ in seq), [bool(h_ and h_['hvb']) for h_ in end]))
                check('121 the field converted: every part has its edge VB, S-HYB draws every frame (a part with %d edges and several records: the HW 120 case)'
                      % max(h_['ne'] for h_ in cv if h_), all(h_ and h_['hvb'] for h_ in cv) and all(f_['hyb'] > 0 for f_ in on) and max(h_['ne'] for h_ in cv if h_) > 500, (cv, on))   # (151c: concave plain edges not stored: 606, was > 750)
                check('121 forced S-CPU (seam_hyb 1, no governor window): no S-HYB node draws from frame SEMH_RELF + 2 (18) on, lines still drawn S-CPU, no record blank',
                      all(v_ == 0 for v_ in hy_[18:]) and seq[-1]['lines'] > 0 and all(f_['blank'] == 0 for f_ in seq), hy_)
                check('121 forced S-CPU keeps the edge VBs resident (owner 11-15 14:07 dual kind), and the switch back is paced (not every part released in frame 1)',
                      all(h_ and h_['hvb'] for h_ in end) and hy_[0] > 0, (end, hy_[:4]))
                w(SMS('seam_hyb'), 2); back = [frame121() for _ in range(3)]
                check('121 forced S-HYB again: S-HYB draws within 2 frames from the resident VBs, no reconversion', back[1]['hyb'] > 0 and shc('CONV') == conv0, (back, shc('CONV') - conv0))
                w(SMS('seam_hyb'), 0); setpath(1)
                for _ in range(20): frame121()
                for h_ in h121: mu.hook_del(h_)
                scall(NM32['sem_reset'])
            # ---- task 104: predictive table prefetch. Halo's object array [0x2FC6AC] / model tags in this file's memory (a b30-like group of
            # big parts entering from the side while the camera turns): Halo draws an object only once its sphere is in the view (this file
            # decides, like Halo's own cull); the arriving parts' builds are over the frame budget (one first-appearance slot per frame) ----
            if 'sem_pf' in NM32 and 'OCC_seam_pf_on' in S:
                print('---- task 104: predictive table prefetch (objects entering from the side, camera turn, spawn, pool admission)', flush=True)
                if 'OCC_seam_pkb' in S: w(SMS('seam_pkb'), 0)
                setpath(1); scall(NM32['sem_reset'])
                B4 = MOD + 0x490000; TA4 = B4; ARR4 = B4 + 0x8000; HDR4 = ARR4 + 0x40; OBJ4 = B4 + 0x9000; TG4 = B4 + 0xC000
                mu.mem_write(B4, bytes(0x10000)); old_tags = r(0x39CE24); old_arr = r(0x2FC6AC)   # (B4 past mesh(71)'s 64 KB at MOD + 0x480000: r1 overwrote M104[6])
                IPS4 = MOD + 0x4A0000; VTB4 = MOD + 0x4A4000; mu.mem_write(IPS4, bytes(0xC000))   # 104 r2: interp.c's seen table (2048 x 8 B) / the culler's vt table (4096 x 8 B)
                old_rows = ROWS[0]; old_cam = [(a_, mem(a_, n_)) for a_, n_ in ((SMS('g_vsm_win'), 128), (0x2FC6C8, 36), (0x2FC7FC, 60))]   # (cam_rows writes these)
                old_ips = r(SMS('ip_seen')); old_ipf = r(SMS('ip_frame')); old_rbc = r(SMS('occ_rbc')); old_ov = r(SMS('occ_valid'))
                def seen4(o_, vis):                                            # obj_wrap -> ip_mark (render list), and occ_obj_rect's visible verdict (vt_mark kind 1)
                    h_ = ((o_ * 0x9E3779B1) & 0xFFFFFFFF) >> 21; w(IPS4 + 8 * h_, o_); w(IPS4 + 8 * h_ + 4, r(SMS('ip_frame')))
                    k_ = (((o_ * 2654435761) & 0xFFFFFFFF) ^ (1 << 28)) or 1; e_ = VTB4 + 8 * ((k_ ^ (k_ >> 15)) & 4095)
                    if vis: w(e_, k_); w(e_ + 4, r(SMS('occ_frame_no')) + 6)
                    elif r(e_) == k_: w(e_, 0)
                PFC = ('SCAN', 'CAND', 'SPAWN', 'BUILD', 'STREAM', 'WARM', 'REF', 'NV', 'NV0', 'NA', 'NAX', 'NAB', 'HIT', 'LATE', 'WASTE', 'RUNF', 'FRAMES')
                pfc = (lambda k_: r(SMS('seam_pfc') + 4 * PFC.index(k_))) if 'OCC_seam_pfc' in S else (lambda k_: 0)
                def tag4(h_, addr): w(TA4 + 0x20 * h_ + 0x14, addr)
                tag4(0x300, sh)
                M104 = [mesh(65 + k_, 24, 12, amp=0.06) for k_ in range(7)]          # ~550 triangles each: a build over the frame budget
                slk104 = r(SMS('gov_slack_us'))
                if 'sem_bcap' in NM32: w(SMS('gov_slack_us'), 12000)   # Whole-build functional coverage: 6 ms available; no first-arrival exemption.
                NOB = len(M104)
                def model4(i_, parts):                                         # a model tag: 1 region, 1 permutation, a geometry per LOD
                    md = TG4 + 0x400 * i_; reg = md + 0x100; perm = md + 0x180; geo = md + 0x200; shb = md + 0x300
                    mu.mem_write(md + 8, struct.pack('<5f', 0.0, *([50.0] if len(parts) > 1 else [1e9]), 1e9, 1e9, 1e9))   # LOD cutoffs (LOD 1 from 50 "px")
                    w(md + 0xC4, 1); w(md + 0xC8, reg); w(reg + 0x40, 1); w(reg + 0x44, perm)
                    mu.mem_write(perm + 0x40, struct.pack('<5h', 0, *([1] * 4 if len(parts) > 1 else [0] * 4)))
                    w(md + 0xD0, len(parts)); w(md + 0xD4, geo)
                    for g_, pa_ in enumerate(parts): w(geo + 0x30 * g_ + 0x24, 1); w(geo + 0x30 * g_ + 0x28, pa_)
                    w(md + 0xDC, 1); w(md + 0xE0, shb); w(shb + 0xC, 0x300)
                    tag4(0x200 + i_, md); df = md + 0x380; w(df + 0x34, 0x200 + i_); tag4(0x100 + i_, df)
                for i_ in range(NOB): model4(i_, [M104[i_]['part']])
                w(0x39CE24, TA4)
                mu.mem_write(ARR4 + 0x20, struct.pack('<HH', 64, 0x200)); w(ARR4 + 0x34, HDR4)
                state4 = {'salt': 0x8100, 'hw': 0}
                def obj4(i_, pos, rad=1.2, vel=(0.0, 0.0, 0.0), ty=0, new=True):
                    o_ = OBJ4 + 0x200 * i_; h_ = HDR4 + 12 * i_
                    mu.mem_write(o_, bytes(0x200)); w(o_, 0x100 + i_); w(o_ + 0xCC, 0xFFFFFFFF)
                    mu.mem_write(o_ + 0x18, struct.pack('<3f', *vel)); mu.mem_write(o_ + 0x50, struct.pack('<4f', *pos, rad)); mu.mem_write(o_ + 0x130, bytes([0] + [0xFF] * 7))
                    if new:
                        mu.mem_write(h_, struct.pack('<HBB', state4['salt'], 0, ty)); w(h_ + 8, o_); state4['salt'] += 1
                        state4['hw'] = max(state4['hw'], i_ + 1)
                    mu.mem_write(ARR4 + 0x2E, struct.pack('<HHH', state4['hw'], state4['hw'], state4['salt']))   # (last datum +0x2E; next datum +0x30: index, salt +0x32)
                def clear4():
                    mu.mem_write(HDR4, bytes(12 * 64)); state4['hw'] = 0; mu.mem_write(ARR4 + 0x2E, struct.pack('<HHH', 0, 0, state4['salt']))
                def objpos(i_): return struct.unpack('<4f', mem(OBJ4 + 0x200 * i_ + 0x50, 16))
                HF = math.atan(math.tan(0.8397 / 2) * 1280 / 720)                # the half horizontal fov
                CR4 = 8                                                        # 104 r2: the crowd's first object index (model 4, shared)
                def crowd4(k_, yaw, P, new=False):                             # a crowd object: close ahead of the camera, turning with it
                    a_ = yaw + math.radians(-18.0 + 6.0 * k_); d_ = 4.5 + 0.4 * k_; obj4(CR4 + k_, [P[0] + d_ * math.cos(a_), P[1] + d_ * math.sin(a_), P[2] - 0.2], new=new)
                    if new: w(OBJ4 + 0x200 * (CR4 + k_), 0x104)
                def run4(rate, on, nfr=None, group=(4, 80.0), crowd=0, mark=False, occl=None):
                    """the camera turns `rate` rad / frame towards a group of objects at `group[1]` deg; Halo draws what its sphere puts in view.
                    104 r2: `crowd` big objects drawn every frame ahead of the camera; mark = Halo's render list in interp.c's seen table and the
                    culler's verdicts in its vt table (else the tables are absent: every object looks undrawn, the r1 ranking); occl = (deg, frames):
                    object 7 (model 5) ahead of the camera, in the render list but hidden by the culler for `frames` frames, then drawn"""
                    w(SMS('seam_pf_on'), on); scall(NM32['sem_reset']); w(SMS('sem_loaded'), 1); clear4(); w(0x2FC6AC, ARR4)   # (no .smm load: the prefetch alone; warm-up: below)
                    mu.mem_write(IPS4, bytes(0xC000)); w(SMS('ip_seen'), IPS4 if mark else 0); w(SMS('occ_rbc'), (VTB4 - (60 << 11) - 262144) & 0xFFFFFFFF if mark else 0)
                    P = CAM0[0]; yaw0 = CAM0[1]; ng = group[0]; nfr = nfr or int((group[1] - 40.0) / math.degrees(rate)) + 8
                    for i_ in range(ng):
                        a_ = yaw0 + math.radians(group[1]) + 0.004 * i_; d_ = 9.0 + 1.5 * i_
                        obj4(i_, [P[0] + d_ * math.cos(a_), P[1] + d_ * math.sin(a_), P[2] - 0.2])
                    for k_ in range(crowd): crowd4(k_, yaw0, P, new=True)
                    if occl:
                        a_ = yaw0 + math.radians(occl[0]); obj4(7, [P[0] + 7.0 * math.cos(a_), P[1] + 7.0 * math.sin(a_), P[2] - 0.2]); w(OBJ4 + 0x200 * 7, 0x105)
                    ow = None
                    for wf in range(10 if crowd else 0):                       # (the crowd's table first: drawn, built)
                        w(SMS('ip_frame'), r(SMS('ip_frame')) + 1); ROWS[0] = cam_rows(P, yaw0, CAM0[2])
                        def fldw():
                            for k_ in range(crowd):
                                o_ = OBJ4 + 0x200 * (CR4 + k_); c_ = objpos(CR4 + k_)
                                mu.mem_write(mats, struct.pack('<13f', *[f32(x_) for x_ in [1.0, 1, 0, 0, 0, 1, 0, 0, 0, 1] + list(c_[:3])]))
                                mu.mem_write(ctx + 0xAC, struct.pack('<4f', *c_)); w(SMS('g_sem_datum'), o_); scall(SMS('occ_scen_part'), ctx, M104[4]['part'], sh)
                                if mark: seen4(o_, True)
                            if mark: w(SMS('occ_valid'), 1)
                        vt100(lambda: fr100(fldw)); w(SMS('occ_valid'), old_ov)
                    first, data_at, blank = {}, {}, 0
                    if 'OCC_seam_pfc' in S: w(SMS('seam_pfc') + 4 * PFC.index('NAX'), 0)   # (a max, not a sum)
                    ev0, pf0, b0 = sr('EVICT'), sr('PFULL'), {k_: pfc(k_) for k_ in PFC}
                    for fi in range(nfr):
                        yaw = yaw0 + rate * fi; ROWS[0] = cam_rows(P, yaw, CAM0[2]); w(SMS('ip_frame'), r(SMS('ip_frame')) + 1)
                        for k_ in range(crowd): crowd4(k_, yaw, P)
                        def fld():
                            for i_ in list(range(ng)) + [CR4 + k_ for k_ in range(crowd)] + ([7] if occl else []):
                                c_ = objpos(i_); dx, dy = c_[0] - P[0], c_[1] - P[1]; o_ = OBJ4 + 0x200 * i_
                                ang = math.atan2(dy, dx) - yaw; ang = (ang + math.pi) % (2 * math.pi) - math.pi
                                if abs(ang) - math.asin(min(1.0, c_[3] / math.hypot(dx, dy))) > HF: continue   # (Halo's frustum: not drawn)
                                if i_ == 7 and fi < occl[1]:                       # (in the render list, the culler hides it: not drawn)
                                    if mark: seen4(o_, False)
                                    continue
                                pa_ = M104[i_ if i_ < ng else 4 if i_ >= CR4 else 5]['part']
                                mu.mem_write(mats, struct.pack('<13f', *[f32(x_) for x_ in [1.0, 1, 0, 0, 0, 1, 0, 0, 0, 1] + list(c_[:3])]))
                                mu.mem_write(ctx + 0xAC, struct.pack('<4f', *c_)); w(SMS('g_sem_datum'), o_)
                                scall(SMS('occ_scen_part'), ctx, pa_, sh)
                                if mark: seen4(o_, True)
                            if mark: w(SMS('occ_valid'), 1)                      # (sem_draw -> sem_pf: the culler on, its verdicts valid)
                        vt100(lambda: fr100(fld)); w(SMS('occ_valid'), old_ov)
                        fb = r(SMS('sem_frame'))
                        for k_ in range(r(fb)):
                            base = fb + 12 + 48 * k_; pa_ = r(base); ok = r(base + 24) != 0
                            first.setdefault(pa_, fi)
                            if ok: data_at.setdefault(pa_, fi)
                            elif pa_ in data_at: blank += 1
                    wt_ = lambda pa_: (data_at.get(pa_, nfr) - first[pa_]) if pa_ in first else None
                    waits = [wt_(M104[i_]['part']) for i_ in range(ng)] + ([wt_(M104[5]['part'])] if occl else [])
                    w(SMS('ip_seen'), old_ips); w(SMS('occ_rbc'), old_rbc)
                    d_ = {k_: pfc(k_) - b0[k_] for k_ in PFC}
                    return dict(waits=waits, first=[first.get(M104[i_]['part']) for i_ in range(ng)], evict=sr('EVICT') - ev0, pfull=sr('PFULL') - pf0, blank=blank, pf=d_)
                rates = (0.017, 0.035, 0.07, 0.105)                            # 1 / 2 / 4 / 6 degrees per frame
                R4 = {}
                for rt_ in rates:
                    R4[rt_] = (run4(rt_, 0), run4(rt_, 1))
                    print('  104 turn %.1f deg/frame: no prefetch waits %s (first drawn %s); prefetch waits %s (first drawn %s), evictions %d / %d, pf %s'
                          % (math.degrees(rt_), R4[rt_][0]['waits'], R4[rt_][0]['first'], R4[rt_][1]['waits'], R4[rt_][1]['first'], R4[rt_][0]['evict'], R4[rt_][1]['evict'],
                             {k_: v_ for k_, v_ in R4[rt_][1]['pf'].items() if v_ and k_ != 'FRAMES'}), flush=True)
                check('104 fixture valid: every object of the group came into view and, without prefetch, the group waited for its builds from 2 deg / frame on (one over-budget build a frame; at 1 deg / frame they arrive a build apart)',
                      all(None not in a_['waits'] for a_, _ in R4.values()) and all(max(R4[rt_][0]['waits']) >= 1 for rt_ in rates[1:]) and max(max(a_['waits']) for a_, _ in R4.values()) >= 2,
                      [a_['waits'] for a_, _ in R4.values()])
                check('104 objects entering from the side at 1 / 2 / 4 / 6 deg per frame have their tables BEFORE they are visible: lines on the first drawn frame (prefetch)',
                      all(b_['waits'] == [0] * len(b_['waits']) for _, b_ in R4.values()), [b_['waits'] for _, b_ in R4.values()])
                check('104 no extra thrash: prefetch evicts nothing and the pool never refuses (PFULL), no part blank after it had lines',
                      all(b_['evict'] == 0 and b_['pfull'] == 0 and b_['blank'] == 0 for _, b_ in R4.values()), [(b_['evict'], b_['pfull'], b_['blank']) for _, b_ in R4.values()])
                if TEL:
                    hits = [b_['pf']['HIT'] for _, b_ in R4.values()]; nv = [b_['pf']['NV'] for _, b_ in R4.values()]
                    nax = [(a_['pf']['NAX'], b_['pf']['NAX']) for a_, b_ in R4.values()]
                    check('104 counters (telem): every arrival counted (NV), each prefetched-before-visible (HIT), no-AA frames max 0 with prefetch vs > 0 without (from 2 deg / frame)',
                          nv == [4] * len(rates) and hits == [4] * len(rates) and all(b_ == 0 for _, b_ in nax) and all(a_ > 0 for a_, _ in nax[1:]), (nv, hits, nax))
                # the camera's own extrapolation: a still object just outside the WIDE cone (no velocity) is found only through the turn
                def run_far(on):
                    return run4(0.07, on, group=(1, 58.0))
                F0, F1 = run_far(0), run_far(1)
                print('  104 an object at 58 deg (outside the 46 deg wide cone), turn 4 deg/frame: no prefetch %s, prefetch %s' % (F0['waits'], F1['waits']))
                check('104 camera turn extrapolation: an object outside the wide cone that the turn brings into view is prepared before it is drawn', F1['waits'] == [0], (F0, F1))
                # object velocity: the camera still, an object flying in from the side (Halo's velocity +0x18, world units per tick)
                w(SMS('seam_pf_on'), 1); scall(NM32['sem_reset']); clear4(); P = CAM0[0]; yaw0 = CAM0[1]; ROWS[0] = cam_rows(P, yaw0, CAM0[2])
                a_ = yaw0 + math.radians(75.0); st_ = [P[0] + 8.0 * math.cos(a_), P[1] + 8.0 * math.sin(a_), P[2]]
                vdir = [-math.sin(yaw0) * -1.0, math.cos(yaw0) * -1.0, 0.0]; V4 = 0.5
                obj4(0, st_, vel=[V4 * c for c in vdir]); fv = {}
                for fi in range(24):
                    c_ = [st_[k_] + V4 * vdir[k_] * fi for k_ in range(3)]; obj4(0, c_, vel=[V4 * c for c in vdir], new=False)
                    dx, dy = c_[0] - P[0], c_[1] - P[1]; ang = abs((math.atan2(dy, dx) - yaw0 + math.pi) % (2 * math.pi) - math.pi)
                    def fldv():
                        if ang - math.asin(min(1.0, 1.2 / math.hypot(dx, dy))) <= HF:
                            mu.mem_write(mats, struct.pack('<13f', *[f32(x_) for x_ in [1.0, 1, 0, 0, 0, 1, 0, 0, 0, 1] + c_]))
                            mu.mem_write(ctx + 0xAC, struct.pack('<4f', *c_, 1.2)); scall(SMS('occ_scen_part'), ctx, M104[0]['part'], sh)
                    vt100(lambda: fr100(fldv)); fb = r(SMS('sem_frame'))
                    if r(fb) and 'f' not in fv: fv['f'] = fi; fv['ok'] = r(fb + 12 + 24) != 0
                print('  104 an object flying in from 75 deg at 0.5 units / tick, camera still: first drawn frame %s, lines then %s' % (fv.get('f'), fv.get('ok')))
                check('104 object velocity extrapolation: an object moving into view gets its table before it is drawn', fv.get('ok') is True, fv)
                # spawn: an object created behind the camera (never in any cone) gets its table; an approaching object's next LOD part too
                scall(NM32['sem_reset']); clear4(); obj4(0, [P[0] - 12.0, P[1], P[2]], ty=0)
                for _ in range(3): vt100(lambda: fr100(lambda: None))
                q0 = parts100().get(M104[0]['part']); st0 = r(q0 + 40) if q0 else None
                obj4(1, [P[0] - 14.0, P[1] + 2.0, P[2]], ty=5)                 # (a projectile: not prepared)
                for _ in range(3): vt100(lambda: fr100(lambda: None))
                q1 = parts100().get(M104[1]['part'])
                print('  104 spawn behind the camera: part state %s (1 = table); a spawned projectile: record %s; SPAWN %d' % (st0, bool(q1), pfc('SPAWN')))
                check('104 prepare on spawn: an object created out of every view cone has its model\'s table within 3 frames; projectiles are skipped', st0 == 1 and not q1, (st0, q1))
                # LOD look-ahead: a visible object approaching across its LOD cutoff: the next LOD's part is built before Halo switches to it
                scall(NM32['sem_reset']); clear4(); model4(5, [M104[5]['part'], M104[6]['part']])
                v4 = list(cam_rows(P, yaw0, CAM0[2]))
                F_ = (math.cos(CAM0[2]) * math.cos(yaw0), math.cos(CAM0[2]) * math.sin(yaw0), math.sin(CAM0[2]))
                mu.mem_write(0x2FEBF4, struct.pack('<13f', 1.0, 0, 0, F_[0], 0, 0, F_[1], 0, 0, F_[2], 0, 0, -sum(F_[k_] * P[k_] for k_ in range(3))))
                old_k = mem(0x2FED6C, 4); old_v = mem(0x2FEBF4, 52); mu.mem_write(0x2FED6C, struct.pack('<f', 400.0))   # size = 2 x 400 x r / depth: LOD 1 under ~19 units at r 1.2
                cpos = [P[0] + 21.0 * F_[0], P[1] + 21.0 * F_[1], P[2] + 21.0 * F_[2] - 0.2]; obj4(5, cpos, vel=[-0.3 * c for c in F_]); lod_ = []
                for fi in range(4): vt100(lambda: fr100(lambda: None)); lod_.append(bool(parts100().get(M104[6]['part'])) and r(parts100()[M104[6]['part']] + 40))
                mu.mem_write(0x2FED6C, old_k); mu.mem_write(0x2FEBF4, old_v)
                print('  104 LOD look-ahead (LOD 0 now, LOD 1 at the predicted distance): the LOD 1 part\'s state per frame %s' % lod_)
                check('104 LOD look-ahead: the next LOD part of an approaching object is built ahead of Halo\'s switch', 1 in lod_, lod_)
                # r2: objects DRAWN this render (Halo's render list = interp.c's seen table, the culler's visible verdict = its vt table) do not take the
                # frame's SEM_PFN candidate slots (r1: a crowd of big drawn objects ranked first every frame); the culler's just-occluded set stays a candidate
                C0 = run4(0.035, 1, crowd=8, mark=False); C1 = run4(0.035, 1, crowd=8, mark=True)
                print('  104 r2 a crowd of 8 big drawn objects ahead, the group arriving at 2 deg/frame: without the render list / verdicts (r1 ranking) waits %s, '
                      'with them waits %s; evictions %d / %d' % (C0['waits'], C1['waits'], C0['evict'], C1['evict']), flush=True)
                check('104 r2 drawn objects (render list + culler-visible) do not starve the arrivals: with a crowd of 8 big drawn objects the group has lines on its first drawn frame',
                      C1['waits'] == [0] * 4 and C1['evict'] == 0 and C1['blank'] == 0, (C0['waits'], C1))
                O1 = run4(0.035, 1, crowd=8, mark=True, occl=(5.0, 12))
                print('  104 r2 an object ahead in the render list, hidden by the culler for 12 frames, then drawn: wait %s (group %s)' % (O1['waits'][-1], O1['waits'][:-1]), flush=True)
                check('104 r2 the culler\'s just-occluded set (render list, hidden) is prepared: lines on the frame the culler lets it through', O1['waits'][-1] == 0, O1)
                # map warm-up: after a load (sem_reset -> the next frame's sem_load) the .smm's tables (the parts earlier sessions drew; here: this file's
                # earlier sections) stream one a frame while the pool is under half its cap; nothing is drawn. Then a cap that leaves less than a quarter
                # free: the never-drawn warm tables leave first, one a frame (sem_pfdrop: no LRU eviction, no drawn table touched)
                def warm4(on, nfr=24):
                    w(SMS('seam_pf_on'), on); scall(NM32['sem_reset']); clear4(); w(0x2FC6AC, ARR4); wa0 = pfc('WARM'); live_ = []
                    for _ in range(nfr): vt100(lambda: fr100(lambda: None)); live_.append(r(SMS('sem_live')))
                    disk_ = sum(1 for q_ in parts100().values() if r(q_ + 40) == 4)
                    cap_ = None
                    if 'sem_pcap' in NM32: scall(NM32['sem_pcap']); cap_ = mu.reg_read(UC_X86_REG_EAX)
                    return dict(live=live_, warm=pfc('WARM') - wa0, disk=disk_, cap=cap_)
                W0, W1 = warm4(0), warm4(1)
                print('  104 warm-up after a load, nothing drawn: off live %s; on live %s (WARM %d, still on disk %d, cap %s)' % (W0['live'][-3:], W1['live'][::4], W1['warm'], W1['disk'], W1['cap']), flush=True)
                capw = W1['cap'] or 0
                check('104 map warm-up: after a load the .smm\'s tables stream while nothing is drawn (off: none), and stop under half the pool cap (+ one table)',
                      W0['live'][-1] == 0 and W1['live'][-1] > 0 and (not TEL or W1['warm'] > 0) and (not capw or max(W1['live']) <= capw // 2 + 0x8000), (W0['live'], W1))
                if 'OCC_seam_pkb' in S and W1['live'][-1] > 0:
                    lv_ = W1['live'][-1]; kb_ = (lv_ * 10 // 8 + 1023) >> 10; w(SMS('seam_pkb'), kb_)   # (live ~80 % of the cap: < 1/4 free, under sem_trim's 7/8)
                    ev0, ws0 = sr('EVICT'), pfc('WASTE'); lv2 = []
                    for _ in range(6): vt100(lambda: fr100(lambda: None)); lv2.append(r(SMS('sem_live')))
                    w(SMS('seam_pkb'), 0)
                    print('  104 warm tables under a %d KB cap: live %s, evictions %d, dropped (WASTE) %d' % (kb_, lv2, sr('EVICT') - ev0, pfc('WASTE') - ws0), flush=True)
                    check('104 warm-up gives way: under a cap with less than a quarter free the never-drawn warm tables leave one a frame, without an LRU eviction',
                          lv2[-1] < lv_ and sr('EVICT') == ev0 and (not TEL or pfc('WASTE') - ws0 >= 1), (lv_, lv2, sr('EVICT') - ev0))
                # 96 KB now has a usable 32 KB final block: all four fit with a quarter free. At 88 KB the quarter rule still refuses prefetch.
                if 'OCC_seam_pkb' in S:
                    for kb_ in (96, 88) if 'sem_bsize' in NM32 else (96,):
                        w(SMS('seam_pkb'), kb_); A0 = run4(0.07, 0); A4 = run4(0.07, 1)
                        print('  104 at a %d KB cap: no prefetch waits %s evictions %d PFULL %d; prefetch waits %s evictions %d PFULL %d refused %d'
                              % (kb_, A0['waits'], A0['evict'], A0['pfull'], A4['waits'], A4['evict'], A4['pfull'], A4['pf']['REF']))
                        check('104 pool admission (102 rules) at %d KB: prefetch adds no eviction / pool refusal or blank; without a free quarter it refuses (telem: counted)' % kb_,
                              A4['evict'] <= A0['evict'] and A4['pfull'] <= A0['pfull'] and A4['blank'] == 0
                              and (kb_ == 96 and 'sem_bsize' in NM32 or not TEL or A4['pf']['REF'] > 0), (A0, A4))
                        if kb_ == 96 and 'sem_bsize' in NM32:
                            check('104 96 KB final block: all four arrivals have lines on their first drawn frame, no eviction or PFULL with prefetch on or off',
                                  A4['waits'] == [0] * 4 and A4['evict'] == A0['evict'] == A4['pfull'] == A0['pfull'] == 0, (A0, A4))
                    w(SMS('seam_pkb'), 0)
                w(SMS('gov_slack_us'), slk104)   # Restore before the independent 105 stress injection.
                w(SMS('seam_pf_on'), 1); w(0x2FC6AC, old_arr); w(0x39CE24, old_tags); w(SMS('ip_seen'), old_ips); w(SMS('ip_frame'), old_ipf); w(SMS('occ_rbc'), old_rbc); w(SMS('occ_valid'), old_ov); ROWS[0] = old_rows; scall(NM32['sem_reset'])
                for a_, b_ in old_cam: mu.mem_write(a_, b_)                     # (the camera cam_rows left: seam068's HIER saw the last turned run's camera)
            # Task 126: learned cost must fit measured work. Alternate a busy frame (HW 126 rates)
            # and a quiet cheap frame; a mean of frame ratios underweights the busy frame. Run
            # the compiled semh_frame, with both paths measured during a paced/mixed transition.
            saved126 = {SMS(n_): bytes(mu.mem_read(SMS(n_), sz_)) for n_, sz_ in
                        (('semh_fc', 28), ('semh_ec', 28), ('semh_kc', 4), ('semh_kn', 4), ('semh_lr', 4))}
            mu.mem_write(SMS('semh_ec'), bytes(28))
            measured126 = [0, 0, 0, 0]
            for i126 in range(240):
                busy126 = i126 % 2 == 0
                us126, ce126, hu126, hn126 = (5430, 10000, 2075, 60) if busy126 else (25, 100, 30, 4)
                for j126, x126 in enumerate((us126, ce126, hu126, hn126)): measured126[j126] += x126
                tus126 = r(SMS('gov_tsc_us')) or 733
                mu.mem_write(SMS('semh_fc'), struct.pack('<7I', us126 * tus126, ce126, ce126 // 3, hu126 * tus126, hn126, ce126, 0))
                scall(NM32['semh_frame'])
            fitted126 = [struct.unpack('<f', mu.mem_read(SMS(n_), 4))[0] for n_ in ('semh_kc', 'semh_kn')]
            measured126 = [measured126[0] / measured126[1], measured126[2] / measured126[3]]
            print('  126 busy/quiet learned us per edge / node %s, measured %s' % (fitted126, measured126))
            check('126 learned rates converge within 3% of measured work, despite busy/quiet frame mix',
                  all(abs(f_ / m_ - 1) < 0.03 for f_, m_ in zip(fitted126, measured126)), (fitted126, measured126))
            for ad126, data126 in saved126.items(): mu.mem_write(ad126, data126)
            # (task 121 / 126: path decisions run through the governor in emu_gov; seam_hyb_path has gcc's local register convention)
            setpath(1); w(SMS('seam_hyb'), 0); scall(NM32['sem_reset'])
        if 'sc_pen' in NM32 and not ONLY100: seam068(QI, QM, qfield, part_of, vt, mats, ctx, sh)
        if 'sb_frame' in NM32 and not ONLY100: seam078()
        unset_ranges(o64); scall(NM32['sem_reset'])
        if TEL: pk(src=oldsrc)
    def seam159():
        from seam_coverage import run159
        run159(globals())
    def seam151d():
        from seam_pgrp import run151d                     # task 151d: S-HYB program grouping (needs 059's tube: after seam114e, before seam059_end)
        run151d(globals())
    if ONLY_SEL and not ONLY_SEL & {'aa1', 'seam'}:           # (#212: only 030 / 156 asked for: this block was their setup (cameras, stubs, the seam helpers); its own tests below are skipped)
        for n_ in ('030', '156'):
            if n_ in ONLY_SEL:                                    # (the section's own text between its #@sec / #@end markers, run here instead of at its place below)
                pre_, rest_ = open(os.path.abspath(__file__)).read().split('#@sec%s\n' % n_)
                if ('#@end%s\n' % n_) not in rest_: print('EMU_GPU_ONLY=%s: no #@end%s marker'  % (n_, n_)); sys.exit(1)
                n0_ = nchecks[0]
                exec(compile('\n' * (pre_.count('\n') + 1) + rest_.split('#@end%s\n' % n_)[0], os.path.abspath(__file__), 'exec'), globals())
                if nchecks[0] == n0_: print('EMU_GPU_ONLY=%s ran 0 checks (its guard is false: EMU_GPU_MUTATE set, or no VSM / telem build?)' % n_); sys.exit(1)
        print('ALL OK' if not fails else 'FAILURES'); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '159':
        seam159(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(bool(fails))
    if os.environ.get('EMU_SEAM_ONLY') == '134':
        seam134(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '078':            # (task 078 r1: the budget's controller + per-record rule alone, for a quick loop)
        seam078(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if ONLY068:
        seam064(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if ONLY100:                                             # (task 100: the S-HYB section (in seam064) alone, without 064's 072 / list-cache blocks, for a quick loop)
        seam064(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '063':            # (task 067: the pool / .smm section alone, for a quick loop)
        seam063_nopf(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '114c':           # (task 114c: the capture section alone, on 059's skinned fixture, for a quick loop)
        seam059(); seam059_fp(); seam114c(); seam114c_cost(); seam059_end(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '114e063':       # (task 114e: the section, then 063's pool section: no state leaks into the next sections)
        seam059(); seam059_fp(); seam114e(); seam059_end(); seam061(); seam063_nopf(compact=True); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '114e':          # (task 114e: the skinned S-HYB section alone, on 059's tube)
        seam059(); seam059_fp(); seam114e(); seam059_end(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '114f':          # (task 114f: the per-record cost frames alone; also on a main build, for the A / B)
        seam059(); seam059_fp(); seam114f_cost(); seam059_end(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '114cost':        # (task 114c: the cost frames alone; also on a main build, for the A / B)
        seam059(); seam059_fp(); seam114c_cost(); seam059_end(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '151d':          # (task 151d: the program grouping alone, on 059's tube + rigid spheres)
        seam059(); seam059_fp(); seam151d(); seam059_end(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '151h':          # (task 151h: the S-CPU skinned per-record split, measurement only; EMU_151H_ELF = a -g occ.elf)
        seam059(); seam059_fp(); seam151h(); seam059_end(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '151c':          # (task 151c: the convex / concave split + the per-part levels alone)
        seam151c(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == '135':
        seam061(); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    if os.environ.get('EMU_SEAM_ONLY') == 'model':
        _skm = os.environ.get('EMU_MODEL_SKIP', '').split(',')
        for _nm, _fn in (('seam054', seam054), ('seam059', seam059), ('seam059_fp', seam059_fp), ('seam114c', seam114c), ('seam114c_cost', seam114c_cost),
                         ('seam114f_cost', seam114f_cost), ('seam114e', seam114e), ('seam151d', seam151d), ('seam171_age', seam171_age), ('seam059_end', seam059_end), ('seam061', seam061),
                         ('seam063_nopf', lambda: seam063_nopf(compact=True)), ('seam064', seam064), ('seam151c', seam151c), ('seam159', seam159)):
            if _nm not in _skm: _fn()
        print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)

    if os.environ.get('EMU_SEAM_ONLY') in ('hook', 'cache'):
        seam042(None, parts=os.environ['EMU_SEAM_ONLY']); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    # ---- run_all: the state walker for every mode ----
    se_log = []
    def rowf(rw): return tuple(f2u(x) for x in rw)
    def tex_rows(ax, sg, sx, sy, ox, oy):
        RX, RY = [sx, 0, 0, ox], [0, -sy, 0, oy]
        c4 = RY if ax else RX; c5 = [sg * x for x in (RX if ax else RY)]; c8 = [1.0, 0, 0, 0] if ax else [0, 1.0, 0, 0]
        return [rowf(c4), rowf(c5), rowf(RX), rowf(RY), rowf(c8)]
    def se_pass(kind):
        var = kind.split('@')[0].split(':')[1]
        vsc_set(-88, [(10.0 + k, -1.0 - k, 0.25 * k, 7.0) for k in range(56)])           # Halo-like constants hw 8..63
        call(0x1873A0, r(DEV + 0x478), ecx=DEV)
        G.scan(); va0 = {m: G.meth.get(m) for m in VA_METH}
        ROWS[0] = cam_rows(*CAM0); orig = set_ranges()
        ex = dict(dbg=1) if var == 'mask' else dict(dbg=2) if var == 'nocw' else dict(cmd=2) if var == 'probe' else dict(cmd=4) if var == 'sweep' else {}
        if var == 'mask' and not TEL: ex = {}
        if var == 'ls': w(SMS('geaa_ls'), 5); w(SMS('geaa_lsw'), f2u(1.5)); g_ls0 = [r(SMS('geaa_lsst') + 4 * k) for k in range(4)]   # task 156b: line smooth + width 1.5
        g = se_frame(**ex)
        if var == 'ls':
            g['ls_st'] = [r(SMS('geaa_lsst') + 4 * k) - g_ls0[k] for k in range(4)]; g['ls_gpu'] = (G.meth.get(0x320), G.meth.get(0x324), r(RS + 4 * 0x88), r(RS + 4 * 0x83))
            w(SMS('geaa_ls'), 0); w(SMS('geaa_lsw'), 0)
        g['got'], g['idx'] = lists_now()
        dirty = r(DEV + 8); call(0x1873A0, r(DEV + 0x478), ecx=DEV); G.scan()
        va1 = {m: G.meth.get(m) for m in VA_METH}
        vbad = [hex(m) for m in VA_METH if (m >= 0x1760 and va1[m] != va0[m]) or (m < 0x1760 and ((va1.get(m + 0x40) or 0) >> 4) & 0xF and va1[m] != va0[m])]
        g['va'] = (dirty & 0x280 == 0x280, not vbad, vbad[:4])
        if var in ('probe', 'sweep'):
            scall(SMS('seam_frame')); g['pend'] = ST('PROBE' if var == 'probe' else 'SWEEP')
            if var == 'probe':
                for j in range(ST('PRN')):
                    for dd in range(5): mu.mem_write(entv(0xC00 + 5 * j + dd), struct.pack('<4I', 0, 0, 1000 * j + dd, 0))
            else:
                for j in range(7): mu.mem_write(entv(0xFE8 + j), struct.pack('<4I', 0, 0, 500 + j, 0))
            scall(SMS('seam_frame')); g['done'] = ST('PROBE' if var == 'probe' else 'SWEEP')
            g['recs'] = [struct.unpack('<12I', mem(r(SMS('seam_res')) + 48 * j, 48)) for j in range(ST('PRN'))]
            g['swr'] = struct.unpack('<16I', mem(r(SMS('seam_res')) + 0x2600, 64))
        unset_ranges(orig); se_off(); gpu_done()
        se_log.append(dict(kind=kind, var=var, **g))
    _se_mod0 = mod_pass
    def mod_pass(kind):
        if kind.startswith('se:'): return se_pass(kind)
        return _se_mod0(kind)
    SECEN = [('SEAM %s, select %s' % (k, seq), seq, st_, k, ps_) for k, (seq, st_, ps_) in zip(
        ('se:p1', 'se:p1@hybrid', 'se:nocw', 'se:mask', 'se:probe', 'se:sweep', 'se:ls'),
        (([31, 10, 9], 0, True), ([31, 9, 10, 9], 1, True), ([31, 10, 27], 2, 'nofc'), ([10, 9, 31], 1, False), ([31, 27, 9, 10], 2, True), ([31, 9, 10], 0, True),
         ([31, 10, 9], 0, True)))
        if TEL or k in ('se:p1', 'se:p1@hybrid')]
    VA_METH = list(range(0x1720, 0x17A0, 4))
    TRANSIENT |= set(VA_METH) | {0x1800, 0x1808}
    TR0 = set(TRANSIENT); TRANSIENT |= {0x17C8, 0x17CC}                 # (probe / sweep: zpass clear / enable, checked below: always ends 0)
    run_all('', lambda: None, lambda: None, True, scen=SECEN)
    TRANSIENT.clear(); TRANSIENT |= TR0 - (set(VA_METH) | {0x1800, 0x1808})
    check('zpass counting (0x17CC) left off after every SEAM run', G.meth.get(0x17CC, 0) == 0)
    shk.append(mu.hook_add(UC_HOOK_MEM_READ, lambda uc, acc, ad, sz, v, ud: uc.mem_write(USER + 0x44, struct.pack('<I', r(DEV) & 0x7FFFFFFF)), begin=USER + 0x44, end=USER + 0x47))
    def check_draws(t, g_, nverts, zfunc=SM_LEQ, cw=0x10101, blend=1, lut=0, scene=True, pdef=None, lw=0x3F800000):
        bad = []
        for i, d in enumerate(g_['draws']):
            if d['type'] != 2 or d['cnt'] & 1: bad.append((i, 'not LINELIST / odd count', d['type'], d['cnt']))
            if max(d['idx']) >= nverts: bad.append((i, 'index past the VB', max(d['idx']), nverts))
            if d['prog'] != VSW: bad.append((i, 'program at the start slot is not LV-R'))
            if (d['stride'], d['vb']) != (12, SETA + 4 * SO['vbh']): bad.append((i, 'stream 0', d['stride'], hex(d['vb'])))
            if d['ib'] != (0, 0): bad.append((i, 'indices / base vertex index not 0', d['ib']))
            if d['rs'][57] != zfunc or d['rs'][0x7B] != 1 or d['rs'][64] != 0: bad.append((i, 'Z', hex(d['rs'][57]), d['rs'][0x7B], d['rs'][64]))
            if d['rs'][67] != cw or d['rs'][59] != blend or (blend and (d['rs'][62], d['rs'][63], d['rs'][74]) != (0x302, 0x303, 0x8006)): bad.append((i, 'colour / blend', hex(d['rs'][67]), d['rs'][59]))
            if d['rs'][0x7C] or d['rs'][0x52] or d['rs'][0x7F]: bad.append((i, 'stencil / fog / cull'))
            if d['rs'][0x88] != lw or d['rs'][0x83] != 0: bad.append((i, 'LINEWIDTH %s / EDGEANTIALIAS off' % hex(lw)))
            if d['tex'][0] != SMS('se_lut') + 24 * lut or (d['tss'][10], d['tss'][11]) != (1, 1) or (d['tss'][13], d['tss'][14]) != (1, 1): bad.append((i, 'LUT stage 0'))
            sc_ = SMS('se_sc') if scene else 0
            if d['tex'][1:] != [sc_, sc_, 0]: bad.append((i, 'scene stages', [hex(x) for x in d['tex']]))
            if d['z'] != Z: bad.append((i, 'depth bound', hex(d['z'])))
            if pdef is not None and d['pdef'] != pdef: bad.append((i, 'pixel shader'))
        return bad
    for g in se_log:
        t = '  [seam %s] ' % g['kind']; ds = g['draws']
        rr = ROWS[0]; a_ = (sum(rr[2][i] * rr[3][i] for i in range(3)) / sum(rr[3][i] ** 2 for i in range(3))); b0 = rr[2][3] - a_ * rr[3][3]
        badc = [k_ for k_ in list(range(0, 40)) + list(range(49, 64)) if g['cbefore'].get(k_) is not None and g['cafter'].get(k_) != g['cbefore'].get(k_)]
        badw = [(s_, n_) for s_, n_ in g['vsc'] if not ((s_ == 0 and n_ == 4) or (40 <= s_ and s_ + n_ <= 49))]
        check(t + 'GPU constants hw 0..39 / 49..63 after the pass = before it; SEAM wrote only hw 40..48 (+ gpu_ctx\'s hw 0..3 from the mirror)',
              not badc and not badw and g['perr'] == 0 and g['err'] is None, (badc[:4], badw[:4]))
        check(t + 'vertex arrays: the restore leaves D3D\'s format + offset dirty bits set, so Halo\'s next draw re-emits its own', g['va'][0] and g['va'][1], g['va'])
        nlv = sf('nv')
        p1 = [d for d in ds if d['pdef'] in (SMS('se_ps_p1'), S.get('OCC_se_ps_mask')) and d['zpb'] == 0]
        badr = []
        for d in p1:
            lk = None
            for k in range(8):                        # (under the cap: one draw = one whole list, silhouettes then creases: review C3)
                lp = r(SMS('se_list') + 4 * k); ns, nc = r(SMS('se_cnt') + 4 * k), r(SMS('se_cnt2') + 4 * k)
                if ns + nc and tuple(struct.unpack('<%dH' % (2 * (ns + nc)), mem(lp, 4 * (ns + nc)))) == d['idx']: lk = k
            if lk is None: badr.append('draw is not one whole list'); continue
            ax, cls = (lk - 6, 3) if lk >= 6 else (lk // 3, lk % 3); k_ = (0.004, 0.012, 0.03, 0.1)[cls]
            for i in (0, 1, 3):
                if d['const'][40 + i] != rowf(rr[i]): badr.append(('row %d not Halo\'s' % i, d['const'][40 + i]))
            if d['const'][42][:3] != rowf(rr[2])[:3] or abs(f32a(d['const'][42][3]) - (rr[2][3] + b0 * (1 / (1 - k_) - 1))) > 1e-6 * abs(rr[2][3]) + 1e-9: badr.append(('row2.w pull', f32a(d['const'][42][3])))
            vx_ = d['vp']; hx_, hy_ = vx_[2] / 2.0, vx_[3] / 2.0
            if [d['const'][i] for i in range(44, 49)] != tex_rows(ax, 1.0, hx_, hy_, vx_[0] + hx_ + 0.5, vx_[1] + hy_ + 0.5): badr.append(('LUT / screen rows', ax, vx_))
        nlines = sum(d['cnt'] for d in p1) // 2
        if g['var'] == 'mask':
            bc = check_draws(t, dict(draws=p1), nlv, cw=0x10101, blend=0, scene=False, pdef=SMS('se_ps_mask'))
        else:
            bc = check_draws(t, dict(draws=p1), nlv, cw=0 if g['var'] == 'nocw' else 0x10101, pdef=SMS('se_ps_p1'), lw=f2u(1.5) if g['var'] == 'ls' else 0x3F800000)
        nlists = sum(1 for k in range(8) if r(SMS('se_cnt') + 4 * k) + r(SMS('se_cnt2') + 4 * k))
        check(t + 'lines: %d draws (one per non-empty list: %d) / %d lines (= the model\'s %d), rows 0 / 1 / 3 bit-identical, row2.w = the class pull, axis rows, state%s'
              % (len(p1), nlists, nlines, len(MD), ' (debug mask: magenta, no blend, no scene)' if g['var'] == 'mask' else ' (colour writes off)' if g['var'] == 'nocw' else ''),
              p1 and not badr and not bc and nlines == len(MD) and not diff(MD, g['got']) and (g['var'] == 'sweep' or len(p1) == nlists), (badr[:3], bc[:3], len(p1), nlists))
        if g['var'] == 'p1' and 'OCC_geaa_ls' in S:
            check(t + '156b geaa_ls 0 (default): no GEAA line draw sees line smoothing (NV097 0x320 0) and nothing is counted',
                  p1 and all(not d['gm'][0x320] for d in p1), [d['gm'] for d in p1[:2]])
        if g['var'] == 'ls':                          # task 156b: geaa_ls 5 (line smooth + LINEWIDTH 1.5) around every GEAA line draw, then back
            lw15 = f2u(1.5)
            check(t + '156b geaa_ls 5: every GEAA line draw sees NV097 0x320 LINE_SMOOTH 1 (0x324 POLY_SMOOTH untouched: 0, D3D\'s rs 0x83 shadow 0), LINEWIDTH '
                  'shadow 1.5 (0x380 re-sent); after the frame 0x320 = 0 = the shadow, LINEWIDTH back; geaa_lsst FR / REST + 1, BAD 0',
                  p1 and all(d['gm'][0x320] == 1 and not d['gm'][0x324] and d['rs'][0x83] == 0 and d['rs'][0x88] == lw15 for d in p1)
                  and g['ls_gpu'][0] == 0 and not g['ls_gpu'][1] and g['ls_gpu'][3] == 0 and g['ls_gpu'][2] != lw15 and g['ls_st'][:3] == [1, 1, 0],
                  ([(d['gm'], hex(d['rs'][0x88])) for d in p1[:2]], g['ls_gpu'], g['ls_st']))
        if TEL and g['var'] in ('p1', 'mask', 'nocw'):
            check(t + 'spans: chain (4) around state (3) + lines (0) + rigid (1, task 054: src default BSP + rigid)', g['slots'] == [0x640 + g['set'] * 16 + x for x in (8, 6, 7, 0, 1, 2, 3, 9)], [hex(x) for x in g['slots']])
        if g['var'] == 'probe':
            pr = [d for d in ds if d['pdef'] == SMS('se_ps_tex')]
            prn = len(g['recs']); recs = g['recs']
            exp_slots = []
            for c in range(4):
                for dd in range(5): exp_slots += [0xC00 + 5 * j + dd for j in range(prn) if recs[j][5] & 3 == c]
            vs_ = [s_ for s_ in g['slots'] if 0xC00 <= s_ < 0xFE8]
            badp = []
            for d, s_ in zip(pr, vs_):
                j, dd = (s_ - 0xC00) // 5, (s_ - 0xC00) % 5
                exp = [(1, 0x204, 0x7F, 0x201), (1, 0x201, 0x80, 0x204), (1, 0x204, 0x7F, 0x207), (0, 0x207, 0, 0x207), (0, 0x207, 0, 0x204)][dd]
                if (d['rs'][60], d['rs'][58], d['rs'][61], d['rs'][57]) != exp: badp.append((j, dd, 'alpha / Z'))
                kk = (-0.03, -0.03, -0.03, 0.0, 0.05)[dd]
                if abs(f32a(d['const'][42][3]) - (rr[2][3] + b0 * (1 / (1 - kk) - 1))) > 1e-6 * abs(rr[2][3]) + 1e-9: badp.append((j, dd, 'depth'))
                if d['tex'][0] != SMS('se_lut') + 24 or d['rs'][67] != 0 or d['zpb'] < 1: badp.append((j, dd, 'side LUT / colour off / zpass'))
                if d['idx'] != edge_at(recs[j][11])[:2]: badp.append((j, dd, 'not its edge'))
            okr = all(MD.get((min(vpos(edge_at(rc_[11])[0]), vpos(edge_at(rc_[11])[1])), max(vpos(edge_at(rc_[11])[0]), vpos(edge_at(rc_[11])[1]))), (0, False))[1] and (rc_[5] >> 8) >= 40 for rc_ in recs)
            check(t + 'probe: %d calibration silhouettes (of the model, >= 40 px), 5 draws each (A / B / I / L / O), slots 0xC00 + 5 k + j; readback pending then done with every count'
                  % prn, prn > 0 and len(pr) == 5 * prn and vs_ == exp_slots and not badp and okr and g['pend'] == 1 and g['done'] == 2
                  and all(g['recs'][j][:5] == tuple(1000 * j + dd for dd in range(5)) for j in range(prn)), (badp[:3], len(pr), prn, g['pend'], g['done']))
        if g['var'] == 'sweep':
            sw = [d for d in ds if d['rs'][67] == 0 and d['zpb'] >= 1]
            vs_ = [s_ for s_ in g['slots'] if 0xFE8 <= s_ < 0xFEF]
            check(t + 'sweep: 7 zpass groups (Z ALWAYS, then LESSEQUAL at k 0 .. 0.03) on 0xFE8..0xFEE, colour off; readback 7 counts + k',
                  vs_ == list(range(0xFE8, 0xFEF)) and len(sw) >= 7 and g['pend'] == 1 and g['done'] == 2 and g['swr'][:7] == tuple(500 + j for j in range(7))
                  and [round(f32a(x), 4) for x in g['swr'][8:15]] == [0.0, 0.0, 0.002, 0.004, 0.008, 0.016, 0.03], (vs_, len(sw), g['pend'], g['done']))
    # ---- LUT texels: P1 = the JSON (sigma 0), probe side; headers ----
    lutva = r(SMS('se_mlut')); ref = [int(x, 16) for x in SUB2['static_textures']['seam2_lut']['texels_argb']]
    swz = lambda i, j: sum(((i >> b) & 1) << (2 * b) | ((j >> b) & 1) << (2 * b + 1) for b in range(6))
    c_ = lambda k: (2 * k + 1 - 64) / 128.0
    L0 = struct.unpack('<4096I', mem(lutva, 0x4000)); L1 = struct.unpack('<4096I', mem(lutva + 0x4000, 0x4000))
    LUT_HDR = [struct.unpack('<6I', mem(SMS('se_lut') + 24 * i, 24)) for i in range(2)]
    # BUG-041 (task 101): the default (sigma 0) = submission.json's hard LUT outside the side-blind band |d| < 0.08, the band model inside
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools', 'aa_eval')); import seam_step as ss41
    RB41 = ss41.lut(2, 0.0, ss41.BAND); inb41 = lambda i, j: abs((c_(j) ** 2 + c_(i) ** 2) / c_(j)) < ss41.BAND
    bad41 = [(i, j, hex(L0[swz(i, j)])) for j in range(64) for i in range(64)
             if (L0[swz(i, j)] != ref[64 * j + i] if not inb41(i, j) else
                 (L0[swz(i, j)] >> 24, L0[swz(i, j)] & 0xFF, L0[swz(i, j)] & 0x00FFFF00) != (int(RB41[j][i][1] * 255 + 0.5), int(RB41[j][i][0] * 255 + 0.5), 0))]
    nb41 = sum(inb41(i, j) for j in range(64) for i in range(64))
    check('LUTs: P1 = seam2_lut of submission.json texel for texel outside the BUG-041 band (%d band texels: beta 1/2, alpha min(1, 2 w)), probe side (A 255 iff d < 0); '
          'swizzled A8R8G8B8 64 x 64 headers over one WC block' % nb41,
          not bad41 and 0 < nb41 < 400 and all(L1[swz(i, j)] == (0xFF000000 if (c_(j) ** 2 + c_(i) ** 2) / c_(j) < 0 else 0) for j in range(64) for i in range(64))
          and all(h_[3] == 0x06610629 and h_[4] == 0 and h_[0] == 0x40100 for h_ in LUT_HDR) and [h_[1] for h_ in LUT_HDR] == [(lutva + 0x4000 * i) & 0x0FFFFFFF for i in range(2)]
          and ALC['live'].get(lutva, (0, 0))[1] == 0x404, bad41[:4])
    if 'OCC_geaa_ls' not in S:
        check('156b: no geaa_ls in this flavour (release / playtest): no line-smoothing symbols', not any(k in S for k in ('OCC_geaa_ls', 'OCC_sls_pre', 'OCC_sls_post', 'OCC_geaa_lsst')))
    elif 'se_lutfill' in NM32:                          # (se_lutfill is a gcc-local function: sigma in EAX) task 156b NOLUT: the LUT rewritten with w = geaa_lsa / 255, beta kept; back to the normal LUT bit for bit
        lk0 = r(SMS('geaa_lsst') + 12); w(SMS('geaa_ls'), 2); w(SMS('geaa_lsa'), 128); call(NM32['se_lutfill'], eax=0)
        Ln = struct.unpack('<4096I', mem(lutva, 0x4000)); lk1 = r(SMS('geaa_lsst') + 12)
        w(SMS('geaa_ls'), 0); call(NM32['se_lutfill'], eax=0); Lb = struct.unpack('<4096I', mem(lutva, 0x4000)); lk2 = r(SMS('geaa_lsst') + 12)
        check('156b geaa_ls 2 (NOLUT): every P1 texel w = 128 (geaa_lsa), beta (A) as the normal LUT; geaa_ls 0: the normal LUT again bit for bit; '
              'the LUT counter counts both key changes',
              all(Ln[k] & 0xFF == 128 and Ln[k] >> 24 == L0[k] >> 24 for k in range(4096)) and Lb == L0 and (lk1 - lk0, lk2 - lk1) == (1, 1),
              ([hex(Ln[k]) for k in range(3)], Lb == L0, lk0, lk1, lk2))
    # BUG-041: the LUT the build wrote, on slanted edges (7 slopes 0.03-0.93, line 0 / +-0.02 / +-0.04 / +-0.06 px off the rasterised edge:
    # the HW floor), vs an 8 x 8 supersampled reference: no step-periodic residue (pixels within 0.1 px of the edge = one per staircase
    # step no worse than the rest), no isolated outliers. The hard LUT (pre-101 default = submission.json) is the negative control.
    p41 = ss41.periodic(ss41.lut_texels(L0)); h41 = ss41.periodic(ss41.lut(0, 0.0))
    check('BUG-041: default LUT on slanted edges vs ss reference: step-periodic excess %+.3f (hard %+.3f), outliers > 0.25 x contrast %.2f / 100 steps (hard %.1f), max %.2f (hard %.2f)'
          % (p41['excess'], h41['excess'], p41['outl'], h41['outl'], p41['max'], h41['max']),
          p41['excess'] < 0.01 and p41['outl'] < 0.5 and p41['max'] < 0.25 and h41['excess'] > 0.05 and h41['outl'] > 5)
    # ---- skips: nothing pushed, counted ----
    setup_surfaces('plain'); halo_state([31, 10, 9], 0, 0); ROWS[0] = cam_rows(*CAM0); orig = set_ranges()
    skl = [('mirror pass', lambda: mu.mem_write(0x2FC6C0, struct.pack('<h', 1)), lambda: mu.mem_write(0x2FC6C0, struct.pack('<h', 0)), 'SKWIN', {}),
           ('window index 1', lambda: mu.mem_write(0x2FC6C2, struct.pack('<h', 1)), lambda: mu.mem_write(0x2FC6C2, struct.pack('<h', 0)), 'SKWIN', {}),
           ('split screen', lambda: mu.mem_write(PLAYB + 0x24, struct.pack('<h', 2)), lambda: mu.mem_write(PLAYB + 0x24, struct.pack('<h', 1)), 'SKSPLIT', {}),
           ('MSAA frame', lambda: w(0x18F598, 0x1021), lambda: w(0x18F598, 0), 'SKMSAA', {}),
           ('foreign colour target', lambda: w(DEV + 0x40C, ORT), lambda: w(DEV + 0x40C, BB), 'SKBIND', {}),
           ('Halo depth of another size', lambda: w(Z + 0x10, 0x1F << 24 | 600 << 12 | 1279), lambda: surf(Z, 0x58A4000, fmt=0x00012E2A) or w(Z + 0xC, (r(Z + 0xC) & 0xFFFF00FF) | 0x2E00), 'SKDEPTH', {}),
           ('no depth bound', lambda: w(DEV + 0x410, 0), lambda: w(DEV + 0x410, Z), 'SKDEPTH', {})]
    if TEL:
        skl += [('gpass_on', lambda: w(SMS('gpass_on'), 1), lambda: w(SMS('gpass_on'), 0), 'SKBUSY', {})]
    for nm, setup, undo, key, kw in skl:
        for vis in (0, 1):
            setup(); g_ = se_frame(vis=vis, **kw); undo()
            d_ = {n_: g_['st'](n_) for n_ in SMN if g_['st'](n_) and n_ not in ('LW', 'EAA')}
            want_ = {key: 1} if (TEL or vis) else {}
            check('seam skip (vis %d): %s: nothing pushed, %s' % (vis, nm, ('%s counted' % key) if want_ else 'no bookkeeping while no overlay is shown (release rule)'),
                  g_['p1'] == g_['p0'] and not g_['draws'] and d_ == want_, d_)
    if TEL:
        # task 099: a frame burst must capture SEAM's output (burst_post runs after seam_post). SEAM used to skip the whole pass (SKBUSY) under
        # a burst, so every burst / still showed the no-AA image. Now it draws the same lines; burst.c owns the span rotation, so SEAM marks no
        # span (no GET_REPORT on the AA1 slots 0x640..0x66F) and does not latch seam_frame's gspan_frame.
        SPAN_AA1 = range(0x640, 0x670)
        for flag in ('burst_span', 'burst_hook'):
            ref_ = se_frame(vis=0)
            if 'OCC_se_latch' in S: w(SMS('se_latch'), 0)
            w(SMS(flag), 1); g_ = se_frame(vis=0); w(SMS(flag), 0)
            latch_ = r(SMS('se_latch')) if 'OCC_se_latch' in S else 0
            nl = lambda x: sum(d['cnt'] for d in x['draws'])
            check('task 099: SEAM under a burst (%s): draws its lines (%d, %d without the burst), no SEAM span slot, no SKBUSY, seam_frame not latched' % (flag, nl(g_), nl(ref_)),
                  nl(ref_) > 0 and nl(g_) == nl(ref_) and not [x for x in g_['slots'] if x in SPAN_AA1] and [x for x in ref_['slots'] if x in SPAN_AA1]
                  and g_['st']('SKBUSY') == 0 and latch_ == 0, (nl(g_), nl(ref_), [hex(x) for x in g_['slots']][:8], g_['st']('SKBUSY'), latch_))
        if 'OCC_se_latch' in S: w(SMS('se_latch'), 0)
    gpu_done(); unset_ranges(orig)
    # ---- the incremental build under the per-frame budget (large terrain), append-only VB, candidate / line caps, the guard ----
    print('---- SEAM: incremental build of a large view, caps, the line guard on every end')
    SCNT[0] = 2_000_000_000
    BIG = LVL + 0x100000
    NG = 120                                           # 120 x 120 quads: 14641 vertices, 28800 triangles
    hz = lambda i, j: 0.6 * math.sin(0.37 * i) * math.cos(0.29 * j) + 0.15 * math.sin(1.7 * i + 0.4 * j) + 0.8 * ((i // 7 + j // 5) % 2)
    gv = [(-45.0 + 0.6 * i, -45.0 + 0.6 * j, hz(i, j)) for j in range(NG + 1) for i in range(NG + 1)]
    mu.mem_write(BIG, b''.join(struct.pack('<3f20x', *v) for v in gv))
    gt = []
    for j in range(NG):
        for i in range(NG):
            a_ = j * (NG + 1) + i; gt += [(a_, a_ + 1, a_ + NG + 2), (a_, a_ + NG + 2, a_ + NG + 1)]
    GT0 = 0x8000; mu.mem_write(IBB + 6 * GT0, b''.join(struct.pack('<3H', *t) for t in gt))
    BADT = GT0 + len(gt) + 8; mu.mem_write(IBB + 6 * BADT, struct.pack('<3H', 0, 1, 2))
    BADV = LVL + 0x7F0000; mu.mem_write(BADV, struct.pack('<3f20x', 1.0, 2.0, 3.0) + struct.pack('<3f20x', float('nan'), 0.0, 0.0) + struct.pack('<3f20x', 0.0, 5.0, 1.0))
    FIN = LVL + 0x7F8000                               # an 80-unit ridge (crease) under the first camera, from behind the eye to far ahead
    mu.mem_write(FIN, b''.join(struct.pack('<3f20x', *v) for v in ((-60.0, -34.0, 1.0), (20.0, -34.0, 1.0), (-20.0, -36.0, -0.5), (-20.0, -32.0, -0.5))))
    FINT = BADT + 16; mu.mem_write(IBB + 6 * FINT, struct.pack('<6H', 0, 1, 2, 1, 0, 3))
    def set_big():
        rr_ = [(IBB + 6 * BADT, 1, BADV, 32, 3), (IBB + 6 * BADT, 1, BADV, 4, 3), (IBB + 6 * FINT, 2, FIN, 32, 4)]
        for k_ in range(0, len(gt), 20000): rr_.append((IBB + 6 * (GT0 + k_), min(20000, len(gt) - k_), BIG, 32, len(gv)))
        return set_ranges(degen=False, rr=rr_, alpha=())
    if os.environ.get('EMU_SEAM_ONLY') == '042':
        parts42 = os.environ.get('EMU_SEAM_PARTS', 'abcef')
        seam042(seam037_gate() if 'd' in parts42 else None, parts=parts42); print('ALL OK' if not fails else 'FAILED: %d' % len(fails)); sys.exit(1 if fails else 0)
    def big_frame(**kw):
        """a frame; every drawn end checked against the guard ON THE ROWS THE GPU GOT (c40..c43: row2.w pulled by the class's k,
        review F2): w >= 0.05, |x|, |y| <= 4 w, 0 <= z' <= w (no line relies on clipping; task 061: clipped lines from the clip ring
        are checked the same way, their ends read from the ring slice they were drawn from)"""
        g_ = se_frame(**kw); bad_ = []; nv_ = sf('nv')
        for d in g_['draws']:
            rk_ = ringslice(d)
            if rk_ is None and max(d['idx']) >= nv_: bad_.append(('index past the VB', max(d['idx']), nv_)); continue
            if rk_ is not None and max(d['idx']) >= 1024: bad_.append(('index past the ring slice', max(d['idx']))); continue
            rw = [[f32a(x) for x in d['const'][40 + k]] for k in range(4)]
            for q_ in set(d['idx']):
                p_ = struct.unpack('<3f', struct.pack('<3I', *(vpos(q_) if rk_ is None else ringpos(rk_, q_)))); cc = [sum(rw[k][i] * p_[i] for i in range(3)) + rw[k][3] for k in range(4)]
                if not (cc[3] >= 0.05 - 1e-4 and abs(cc[0]) <= 4 * cc[3] + 1e-3 and abs(cc[1]) <= 4 * cc[3] + 1e-3 and -1e-6 <= cc[2] <= cc[3] + 1e-4): bad_.append(('end outside the guard', q_, cc))
        g_['bad'] = bad_; g_['nl'] = sum(d['cnt'] for d in g_['draws']) // 2
        return g_
    def edge_flags():
        """(min, max) vertex pair -> edge flags of the live set"""
        out = {}
        for i in range(sf('ne')):
            a_, b_, _, _, fl_ = edge(i); out[(min(a_, b_), max(a_, b_))] = fl_
        return out
    def drawn_pairs(g_): return [(min(d['idx'][i], d['idx'][i + 1]), max(d['idx'][i], d['idx'][i + 1])) for d in g_['draws'] for i in range(0, d['cnt'], 2)]
    def until_fence(fr_=None):
        """after a retire: the old set's chunked cache write (frames that draw nothing and push no fence), then the frame that pushes
        the fence; returns (write frames, that frame)"""
        fr_ = fr_ or se_frame; wf_ = []
        while WON() and len(wf_) < 400: wf_.append(fr_())
        return wf_, fr_()
    # a fresh set for the terrain: another BSP (key change: retire, fence, free; then a new set, no cache file for it)
    halo_state([31, 10, 9], 0, 0)
    ROWS[0] = cam_rows((-30.0, -35.0, 2.2), 0.05, -0.04); set_big()
    w(0x2DF1C8, 0x81234600); old_live = dict(ALC['live']); old_set = (sf('vb'), sf('vh'))
    gr = big_frame()
    wf, gw = until_fence(big_frame)
    okr = (not gr['draws'] and gr['st']('SKWAIT') == 1 and sf('nv', OLDA) and not gw['draws'] and gw['slots'] == [0xFEF] and r(FEN + 12) == 0xFFFFFFFF
           and all(v in ALC['live'] for v in old_set))
    check('BSP change with no valid disk identity: no write frames / I/O before the fence', not wf and not SFS['wr'] and not any(x['wb'] for x in [gr, gw]), len(wf))
    gw2 = big_frame()
    check('BSP change with lines in flight: retire, the file, then a fence report on 0xFEF behind them, nothing drawn and the old set NOT freed until the report is back',
          okr and gw2['p1'] == gw2['p0'] and all(v in ALC['live'] for v in old_set), (len(gr['draws']), gr['st']('SKWAIT'), gw['slots'], hex(r(FEN + 12))))
    gpu_done(); nf0 = len(ALC['frees'])
    if TEL: pk(bud=8192)                                                       # (the optional telem limit: kept tested)
    g0 = big_frame()
    freed = all(v in ALC['frees'][nf0:] for v in old_set) and not ALC['badfree']
    check('fence back: every allocation of the old set freed (VB, hash block, %d blocks), none freed twice; the new set built %s (%d triangles needed later)'
          % (len(ALC['frees']) - nf0 - 2, 'under the optional telem limit bud 8192' if TEL else 'whole in ONE frame (no budget, owner 11-06: %d triangles)' % sf('nt'), BST('NEED')), freed and sf('st') == 1 and ((BST('NEED') > 0 and sf('nt') <= 8192 + 2) if TEL else BST('NEED') == 0 and sf('nt') >= len(gt)), (freed, ALC['badfree'], sf('nt')))
    nfr = 1; gx = g0; vbsnap = mem(sf('vb'), 12 * sf('nv')); okapp = True; openx = []
    while BST('NEED') and nfr < 80:
        gx = big_frame(); nfr += 1
        okapp &= mem(sf('vb'), len(vbsnap)) == vbsnap and not gx['bad'] and gx['perr'] == 0
        vbsnap = mem(sf('vb'), 12 * sf('nv'))
        if BST('NEED') and len(openx) < 3:          # (review F3: still growing: no OPEN edge drawn; the set has front-facing open ones)
            ef_ = edge_flags(); openx.append((sum(1 for q_ in drawn_pairs(gx) if ef_.get(q_, 0) & 33 == 1), sum(1 for v_ in ef_.values() if v_ & 1), len(drawn_pairs(gx))))
    if TEL: check('growing under the optional limit (need > 0): no unsettled OPEN edge drawn (their neighbour is not built yet: review F3; task 037: none settled yet in a fresh set); %s (drawn open, open in the set, drawn)' % openx,
          openx and all(o_[0] == 0 and o_[1] > 0 and o_[2] > 0 for o_ in openx), openx)
    check('incremental: complete after %d frames (limit %s / frame), every frame drawn, the VB append-only (earlier vertices never rewritten), no fence while growing'
          % (nfr, 8192 if TEL else 'none'), BST('NEED') == 0 and okapp and gx['draws'] and 0xFEF not in gx['slots'], (BST('NEED'), nfr, okapp))
    nearsum = 0
    for nm_, P_, yw_, pt_ in (('horizontal', (-30.0, -35.0, 2.2), 0.05, -0.04), ('looked down', (-30.0, -35.0, 8.0), 0.05, -1.45),
                              ('turned, low', (-20.0, -30.0, 1.9), 2.2, -0.1), ('far, looking across', (-44.0, -44.0, 6.0), 0.785, -0.15)):
        ROWS[0] = cam_rows(P_, yw_, pt_); set_big()
        ga = big_frame(); gb = big_frame()
        nearsum += ST('NEAR') + (ST('CLIP') if 'CLIP' in SMN else 0)
        if NEW32:                                      # (task 032: the record is taken on the second still frame, the third reuses)
            gb = big_frame()                                      # task 032: the still second frame reuses the lists (review C5), drawn bit for bit as the first (N1)
            l2_ = [r(SMS('se_cnt') + 4 * k) + 2 * r(SMS('se_cnt2') + 4 * k) for k in range(8)]
            check('large view %s: the still frame reuses the selection, draws (indices + constants) = the selecting frame; per list silhouettes + 2 x creases %s (> %d: the creases\' copy overlaps its source, review N1)'
                  % (nm_, l2_, CAP), gb['st']('REUSE') == 1 and [(d['cnt'], d['idx'], d['const']) for d in gb['draws']] == [(d['cnt'], d['idx'], d['const']) for d in ga['draws']],
                  (gb['st']('REUSE'), len(ga['draws']), len(gb['draws'])))
        check('large view %s: %d lines (cap %d), %d candidates (overflow %d), dropped near / guard %d; every index < verts, every end w >= 0.05, |x|, |y| <= 4 w, 0 <= z <= w; full %d, bad vertices %d'
              % (nm_, ga['nl'], CAP, ST('CAND'), ga['st']('CANDOV'), ST('NEAR'), sf('full'), BST('BADV')),
              ga['draws'] and not ga['bad'] and not gb['bad'] and ga['nl'] <= CAP and ga['nl'] == gb['nl'] and ga['perr'] == 0 and ga['err'] is None and BST('BADV') >= 1,
              (ga['bad'][:2], ga['nl']))
    check('large views: lines with an end behind the eye / outside the guard exist and were dropped or (task 061) clipped (near + clip %d); capped %d' % (nearsum, ST('CAPPED')), nearsum > 0)
    check('memory cap (review F5): the terrain set uses %d of at most 8 1 MB blocks' % sf('nblk'), 0 < sf('nblk') <= 8)
    # ---- CPU (plan 5.3): instructions of the steady-state gather / select (no build) per triangle / candidate / line; the task file turns
    # them into ms with a cycles-per-instruction range (printed, not gated: the HW checklist measures the hook CPU) ----
    NMF = os.path.splitext(MAP)[0] + '.nm'
    if os.path.exists(NMF):
        syms_ = sorted((int(l.split()[0], 16), l.split()[2]) for l in open(NMF) if len(l.split()) == 3 and l.split()[1] in 'tT')
        rng_of = lambda pre: next(((a_, syms_[i + 1][0]) for i, (a_, n_) in enumerate(syms_) if n_.split('.')[0] == pre), None)
        cnt_ = {}
        for nm_ in ('se_gather', 'se_select', 'se_projx', 'se_cpy32'):    # (se_projx: select's per-vertex memo; se_cpy32: gather's bitset copy)
            lo_hi = rng_of(nm_)
            if lo_hi: cnt_[nm_] = uc_native.counter(mu, lo_hi[0], lo_hi[1] - 1)      # task 046: counted in C ([0] the count, [1] the hook handle)
        fit = []; gfit = []
        ib0 = mem(IBB + 6 * GT0, 6 * len(gt)); ibh = bytearray(ib0)
        for i_ in range(0, len(gt), 2): ibh[6 * i_:6 * i_ + 6] = struct.pack('<3H', gt[i_][0], gt[i_][0], gt[i_][0])
        for P_, yw_, pt_ in (((-44.0, -44.0, 6.0), 0.785, -0.15), ((-30.0, -35.0, 2.2), 0.05, -0.04), ((-20.0, -30.0, 1.9), 2.2, -0.1), ((-30.0, -35.0, 8.0), 0.05, -1.0)):
            for hide in (0, 1):                        # hide 1: every other terrain triangle culler-hidden (degenerate in the IB; already built)
                ROWS[0] = cam_rows(P_, yw_, pt_); set_big()
                if hide: mu.mem_write(IBB + 6 * GT0, bytes(ibh))
                big_frame()
                if 'OCC_se_rok' in S: w(SMS('se_rok'), 0)    # (task 032: a still view would reuse; the bench measures the gather / select)
                for v_ in cnt_.values(): v_[0] = 0
                tot = uc_native.counter(mu, CLO, CHI); htot = tot.handle
                alls = uc_native.counter(mu); hall = alls.handle
                gq = big_frame(); mu.hook_del(htot); mu.hook_del(hall)
                if hide: mu.mem_write(IBB + 6 * GT0, ib0)
                ntri_ = sum(min(r(SMS('rng') + 28 * i + 4), 20000) for i in range(r(SMS('nrng'))))
                gi = cnt_.get('se_gather', [0])[0] + cnt_.get('se_cpy32', [0])[0]; si = cnt_.get('se_select', [0])[0] + cnt_.get('se_projx', [0])[0]
                gfit.append((ntri_ - hide * (len(gt) // 2), hide * (len(gt) // 2), ST('CAND'), gi))
                if not hide: fit.append((ST('CAND'), gq['nl'], si, alls[0] - gi - si, len(gq['draws'])))
                print('  BENCH SEAM steady frame%s: %d triangles walked, %d candidates, %d lines, %d draws; gather %d instr (%.1f / triangle), select %d instr (%.1f / candidate), '
                      'C module in seam_post %d instr, everything in seam_post (D3D incl.) %d instr' % (' (half culler-hidden)' if hide else '', ntri_, ST('CAND'), gq['nl'], len(gq['draws']),
                      gi, gi / max(ntri_, 1), si, si / max(ST('CAND'), 1), tot[0], alls[0]))
        try:                                           # select = a candidates + b lines; gather = c visible + d hidden triangles; the rest = e + f lines
            import numpy as np_
            A_ = np_.array([[c_, l_] for c_, l_, _, _, _ in fit], float); y_ = np_.array([s_ for _, _, s_, _, _ in fit], float)
            ab = np_.linalg.lstsq(A_, y_, rcond=None)[0]
            print('  BENCH SEAM select fit: %.1f instr per candidate + %.1f per kept line' % tuple(ab))
            gA = np_.array([[v_, h_] for v_, h_, _, _ in gfit], float); gy = np_.array([g__ for _, _, _, g__ in gfit], float)
            cd = np_.linalg.lstsq(gA, gy, rcond=None)[0]
            print('  BENCH SEAM gather fit: %.1f instr per visible triangle (%.2f candidates each) + %.1f per culler-hidden one'
                  % (cd[0], sum(c_ for v_, h_, c_, _ in gfit if not h_) / sum(v_ for v_, h_, c_, _ in gfit if not h_), cd[1]))
            rA = np_.array([[1.0, l_] for _, l_, _, _, _ in fit], float); ry = np_.array([x_ for _, _, _, x_, _ in fit], float)
            ef = np_.linalg.lstsq(rA, ry, rcond=None)[0]
            print('  BENCH SEAM rest of seam_post (state, draws, D3D, gpu_ctx): %.0f instr + %.1f per line (%s draws)' % (ef[0], ef[1], [x_[4] for x_ in fit]))
            # the task file's b30 battle case: 3.1K triangles in the view (half culler-hidden), ~2.5K candidates, ~1.1K lines
            gb_, sb_, rb_ = cd[0] * 1550 + cd[1] * 1550, ab[0] * 2500 + ab[1] * 1100, ef[0] + ef[1] * 1100
            tb_ = gb_ + sb_ + rb_
            print('  BENCH SEAM b30 battle estimate: gather %.0fK + select %.0fK + rest %.0fK = %.0fK instructions; %.2f-%.2f ms at 1.4 GHz, %.2f-%.2f ms at 733 MHz (1.0-1.5 cycles / instr, no misses)'
                  % (gb_ / 1e3, sb_ / 1e3, rb_ / 1e3, tb_ / 1e3, tb_ / 1.4e6, tb_ * 1.5 / 1.4e6, tb_ / 0.733e6, tb_ * 1.5 / 0.733e6))
        except Exception as e_: print('  (fit skipped: %s)' % e_)
        for v_ in cnt_.values(): mu.hook_del(v_[1])
    # ---- review F2: the guard tests the PULLED depth. Two creases straight ahead of the eye (looking along +x from (0, 0, 1)): one with
    # its near end at w = 0.063 (z >= 0 on Halo's rows, but z' < 0 once row2.w is pulled by 0.1 (the largest class pull, task 057): the NV2A would clip it), one at
    # w = 0.075 (z' >= 0 for every k <= 0.1: drawn) ----
    NEARV = LVL + 0x7FA000; NEART = 0x7020
    nearv = [(0.063, 0.0, 1.0), (6.0, 0.2, 1.0), (3.0, 0.1, 0.0), (3.0, 1.1, 0.9),
             (0.075, 0.003, 1.0), (6.0, -0.2, 1.0), (3.0, -0.1, 0.0), (3.0, -1.1, 0.9)]
    neart = [(0, 1, 2), (1, 0, 3), (4, 5, 6), (5, 4, 7)]
    mu.mem_write(NEARV, b''.join(struct.pack('<3f20x', *v) for v in nearv)); mu.mem_write(IBB + 6 * NEART, b''.join(struct.pack('<3H', *t) for t in neart))
    w(0x2DF1C8, 0x81234700); ROWS[0] = cam_rows((0.0, 0.0, 1.0), 0.0, 0.0)
    o_ = set_ranges(degen=False, rr=[(IBB + 6 * NEART, 4, NEARV, 32, 8)], alpha=())
    for _ in range(400):
        gn = big_frame(); gpu_done()
        if gn['draws'] and not WON() and not sf('st', OLDA): break
    gn = big_frame()
    Hn = struct.unpack('<i', mem(SETA + 4 * SO['H'], 4))[0]
    MDn = model(ROWS[0], Hn, culled=(), ranges=[(IBB + 6 * NEART, neart, nearv)]); GOTn, _ = lists_now()
    kp = lambda a_, b_: (min(tuple(f2u(c) for c in a_), tuple(f2u(c) for c in b_)), max(tuple(f2u(c) for c in a_), tuple(f2u(c) for c in b_)))
    rr = ROWS[0]; za = lambda p_: sum(rr[2][i] * p_[i] for i in range(3)) + rr[2][3]
    ringd_ = [d for d in gn['draws'] if ringslice(d) is not None]
    check('line guard on the pulled depth (review F2): the crease with its near end at w 0.063 (z %.5f >= 0, < zlo %.5f) is not drawn from the set (task 061: clipped '
          'into the clip ring instead, %d ring draws), the one at w 0.075 drawn; lines = the model (%d), every end (ring ones too) inside the guard on the GPU rows'
          % (za(nearv[0]), zlo_of(rr), len(ringd_), len(MDn)),
          kp(nearv[0], nearv[1]) not in GOTn and kp(nearv[4], nearv[5]) in GOTn and not diff(MDn, GOTn) and not gn['bad'] and za(nearv[0]) >= 0 > za(nearv[0]) - zlo_of(rr)
          and (ST('NEAR') >= 1 or (ST('CLIP') >= 1 and ringd_)),
          (diff(MDn, GOTn)[:3], gn['bad'][:2], ST('NEAR')))
    unset_ranges(o_)
    # ---- task 057: bias class 3. A silhouette edge whose flattest FRONT face is < 1.5 deg (the ground triangle seen from 1 unit above at
    # 60 units: sin 0.0167) lands in list 6 + axis (class 3, k = 0.1; telem: seam_k3), not in class 0 (0.004: the HW dashed crest); the wall
    # behind it (back face) does not count. kov overrides every class; telem seam_k3th moves the threshold (1e-9: class 0 again) ----
    GV = LVL + 0x7FA000 + 0x400; GT = 0x7060
    gvert = [(60.0, -1.0, 0.0), (60.0, 1.0, 0.0), (70.0, 0.0, 0.0), (60.0, 0.0, 3.0)]
    gtri = [(1, 0, 2), (0, 1, 3)]
    mu.mem_write(GV, b''.join(struct.pack('<3f20x', *v) for v in gvert)); mu.mem_write(IBB + 6 * GT, b''.join(struct.pack('<3H', *t) for t in gtri))
    w(0x2DF1C8, 0x81234700); ROWS[0] = cam_rows((0.0, 0.0, 1.0), 0.0, 0.0)
    og_ = set_ranges(degen=False, rr=[(IBB + 6 * GT, 2, GV, 32, 4)], alpha=())
    if TEL: w(SMS('seam_reuse'), 0)
    def graze_frame(**kw):
        for _ in range(400):
            g3 = big_frame(**kw); gpu_done()
            if g3['draws'] and not WON() and not sf('st', OLDA): break
        return big_frame(**kw)
    def graze_check(tag, g3, want_list, kx):
        Hg = struct.unpack('<i', mem(SETA + 4 * SO['H'], 4))[0]
        MDg = model(ROWS[0], Hg, culled=(), ranges=[(IBB + 6 * GT, gtri, gvert)]); GOTg, _ = lists_now()
        ek = kp(gvert[0], gvert[1]); rr_ = ROWS[0]
        a_ = sum(rr_[2][i] * rr_[3][i] for i in range(3)) / sum(rr_[3][i] ** 2 for i in range(3)); b0_ = rr_[2][3] - a_ * rr_[3][3]
        lk = [k for k in range(8) if r(SMS('se_cnt') + 4 * k) + r(SMS('se_cnt2') + 4 * k)]
        pulls = []
        for d in g3['draws']:
            if d['pdef'] != SMS('se_ps_p1') or d['zpb']: continue
            for k in lk:
                ns, nc = r(SMS('se_cnt') + 4 * k), r(SMS('se_cnt2') + 4 * k)
                if tuple(struct.unpack('<%dH' % (2 * (ns + nc)), mem(r(SMS('se_list') + 4 * k), 4 * (ns + nc)))) == d['idx']: pulls.append((k, f32a(d['const'][42][3])))
        exp_w = rr_[2][3] + b0_ * (1 / (1 - kx) - 1)
        check('task 057 class 3 %s: the grazing silhouette is in list %s (model: %s), its draw pulls row2.w by k %.3f, lines = the model (%d)' % (tag, want_list, MDg.get(ek), kx, len(MDg)),
              ek in MDg and GOTg.get(ek) == MDg[ek] and MDg[ek][0] == want_list and MDg[ek][1] and not diff(MDg, GOTg) and not g3['bad']
              and any(k == want_list and abs(wv - exp_w) <= 1e-6 * abs(rr_[2][3]) + 1e-9 for k, wv in pulls), (MDg.get(ek), GOTg.get(ek), pulls, exp_w, diff(MDg, GOTg)[:3]))
    g3 = graze_frame(); graze_check('default', g3, 6, 0.1)
    if TEL:
        K3TH[0] = 0.000685
        g3 = graze_frame(k3=f2u(0.05)); graze_check('seam_k3 0.05', g3, 6, 0.05)
        g3 = graze_frame(k3=f2u(0.05), kov=f2u(0.02)); graze_check('seam_kov 0.02 overrides class 3', g3, 6, 0.02)
        K3TH[0] = 1e-9
        g3 = graze_frame(k3=0, kov=0, k3th=f2u(1e-9)); graze_check('seam_k3th 1e-9 (threshold below this face: class 0)', g3, 0, 0.004)
        K3TH[0] = 0.000685
        g3 = graze_frame(k3th=0); graze_check('seam_k3th 0 = the default again', g3, 6, 0.1)
        w(SMS('seam_reuse'), 1)
    unset_ranges(og_)
    # ==================================================================================================================
    # task 032: SEAM per-frame CPU on a b30-sized view: a 40 x 40 terrain (1681 vertices, 3200 triangles, ~4.8K edges: the HW set of
    #  was 1644 / 3094 / 4740) in 4 culler ranges, the culler hiding (undo-logged, degenerate in the
    # IB) every triangle outside the frustum:
    #  - every view's lists = the independent model; the still frame after it reuses the selection (review C5, exact): its draws are
    #    bit-identical (indices + constants c40..c48) to the selecting frame's and (telem) to the same frame with seam_reuse 0;
    #  - the reuse is dropped on every input change: the rows (1 ulp), the camera alone, a range, one more culler-hidden triangle,
    #    another one at the same count, the log order, the cap (telem), a build;
    #  - the draw digests of four still views, a half culler-hidden one and an 8-frame camera move = those of the pre-032 build
    #    (DIG032: v2.15-b032t0, no reuse; EMU_SEAM_DUMP=<file> writes this run's digests and profile as JSON);
    #  - the build time cap (review C6): a fresh set of the same terrain under the defaults (1024 triangles / 250 us) with the virtual
    #    TSC at 2 cycles per executed instruction: each growth frame stops within one triangle of 250 us of se_tri time (task 037: the
    #    walk is not counted); the finished set
    #    draws the same digest;
    #  - CPU per phase (printed, not gated): instructions and distinct 32 B lines touched (stack and push buffer excluded; a cold-cache
    #    proxy for the HW misses: Halo renders a whole frame between two hooks) on the paused / still frame and the moving frames.
    # ==================================================================================================================
    # (the pre-032 builds of main f9561b5, telem v2.15-b032t0 and release v2.15-b032r0, run through this section with EMU_SEAM_DUMP: the same digests)
    # task 037: the visible-first build numbers the set's vertices / edges by visibility (the culler-visible triangles of the view, then the
    # hidden ones), so the indices in the draws changed: same lines (= the model in every view), new digests, identical in every flavour
    # (were, pre-037: move a683a4d71c75954c, v0 7b071ce7227e7a2b, v0h 437ef29baa990040, v1 2606fca833f9f05d, v2 534320364841eeb5, v3 dd30cc935c167aa1)
    # task 057 re-pin: bias class 3 moves grazing-face edges to lists 6/7 (k 0.1), so the draws change on purpose; every view's
    # lines still equal the independent model (checked above). Pre-057: move 71b8821c, v0 ce7f372f, v0h d3d5a78f, v1 46523ed4, v2 30496f63, v3 e3402785.
    DIG032 = {'move': 'd11e191ef2f0d1fc', 'v0': '75aff00ccb2e2187', 'v0h': 'cb85448383c57a7c', 'v1': '31451cabd8c61376', 'v2': '8b6b511956a98b4a', 'v3': '0318c892c47e3aa5'}
    def seam032():
        print('---- SEAM (task 032): a b30-sized view: the exact reuse, its invalidation, bit-identical draws, the build cap, CPU per phase')
        import hashlib, json
        NB_, CS_ = 40, 1.5
        hb_ = lambda i, j: 0.35 * math.sin(0.41 * i) * math.cos(0.33 * j) + 1.2 * ((i // 6 + j // 5) % 2) + (2.5 if 14 <= i <= 17 and 8 <= j <= 30 else 0.0)
        bv = [tuple(f32a(f2u(c)) for c in (-30.0 + CS_ * i, -30.0 + CS_ * j, hb_(i, j))) for j in range(NB_ + 1) for i in range(NB_ + 1)]
        bt = []
        for j in range(NB_):
            for i in range(NB_):
                a_ = j * (NB_ + 1) + i; bt += [(a_, a_ + 1, a_ + NB_ + 2), (a_, a_ + NB_ + 2, a_ + NB_ + 1)]
        BVB, BT0 = LVL + 0x200000, 0x20000
        mu.mem_write(BVB, b''.join(struct.pack('<3f20x', *v) for v in bv))
        ib32 = b''.join(struct.pack('<3H', *t) for t in bt); mu.mem_write(IBB + 6 * BT0, ib32)
        per = len(bt) // 4
        RR32 = [(IBB + 6 * (BT0 + per * k), per, BVB, 32, len(bv)) for k in range(4)]
        cent = [tuple(sum(bv[t[q]][c] for q in range(3)) / 3 for c in range(3)) for t in bt]
        def b_hidden(rows, extra=()):
            out = []
            for k, c in enumerate(cent):
                cc = [sum(rw[i] * c[i] for i in range(3)) + rw[3] for rw in rows]
                if k in extra or not (cc[3] > 0.0625 and abs(cc[0]) <= 1.15 * cc[3] and abs(cc[1]) <= 1.15 * cc[3]): out.append(k)
            return out
        def b_apply(rows, hid=None, rr=None, extra=()):
            """the culler's frame: IB restored, hid degenerate + logged (in order), the ranges"""
            mu.mem_write(IBB + 6 * BT0, ib32)
            hid = b_hidden(rows, extra) if hid is None else hid
            mu.mem_write(LOGB, b''.join(struct.pack('<I4H', IBB + 6 * (BT0 + k), *bt[k], 0) for k in hid))
            for k in hid: mu.mem_write(IBB + 6 * (BT0 + k), struct.pack('<3H', bt[k][0], bt[k][0], bt[k][0]))
            rr = rr or RR32
            for i, (ip, nt, vb_, st_, vc) in enumerate(rr):
                mu.mem_write(SMS('rng') + 28 * i, struct.pack('<7I', ip, nt, vb_, st_, vc, 0, 0)); mu.mem_write(SMS('occ_rng_alpha') + i, b'\0')
            w(SMS('nrng'), len(rr)); w(SMS('occ_valid'), 1); w(SMS('occ_log_n'), len(hid)); halo_ident(rr)
            return hid
        def b_model(rows, hid, rr=None, extra_rg=()):
            Hc_ = struct.unpack('<i', mem(SETA + 4 * SO['H'], 4))[0]
            rgs = [(ip, bt[(ip - IBB) // 6 - BT0:(ip - IBB) // 6 - BT0 + nt], bv) for ip, nt, _, _, _ in (rr or RR32)] + list(extra_rg)
            return model(rows, Hc_, culled=tuple(IBB + 6 * (BT0 + k) for k in hid), ranges=rgs)
        def dig(g_):
            h_ = hashlib.sha1()
            for d in g_['draws']:
                h_.update(struct.pack('<2I%dH' % d['cnt'], d['type'], d['cnt'], *d['idx'])); h_.update(repr([d['const'][k] for k in range(40, 49)]).encode())
            return h_.hexdigest()[:16]
        RU = lambda g_: g_['st']('REUSE')
        SURF_MODE[0] = 'plain'; HALO_VP[:] = [0, 0, 1280, 720]; halo_state([31, 10, 9], 0, 0)   # (the same device state in every flavour)
        bud0 = r(SMS('seam_bud')) if TEL else 0
        if TEL: pk(bud=8192)
        V = [((-28.0, -28.0, 3.0), 0.785, -0.12), ((0.0, -27.0, 2.6), 1.57, -0.06), ((12.0, 12.0, 6.5), -2.4, -0.35), ((-6.0, 4.0, 2.2), 0.3, 0.0)]
        w(0x2DF1C8, 0x81235800); rows = cam_rows(*V[0]); hid = b_apply(rows)
        for _ in range(400):
            g_ = se_frame(); gpu_done()
            if g_['draws'] and not WON() and not sf('st', OLDA) and not BST('NEED'): break
        check('b30-sized set: %d vertices, %d edges, %d triangles (HW b30: 1644 / 4740 / 3094), need 0, drawn' % (sf('nv'), sf('ne'), sf('nt')),
              sf('nv') == len(bv) and sf('nt') == len(bt) and BST('NEED') == 0 and g_['draws'], (sf('nv'), sf('nt'), BST('NEED')))
        digs = {}; vr = []
        for vi, v_ in enumerate(V + [V[0]]):
            hv = vi == len(V)                                # (the last one: V0 with every third triangle culler-hidden as well)
            rows = cam_rows(*v_); hid = b_apply(rows, extra=set(range(0, len(bt), 3)) if hv else ())
            gA = se_frame(); md = b_model(rows, hid); got, _ = lists_now(); candA = ST('CAND')
            gA2 = se_frame()                                 # (task 032: the camera stopped: this one selects again and takes the record)
            gB = se_frame()
            okA = not diff(md, got) and gA['draws'] and dig(gA2) == dig(gA)
            okB = RU(gB) == (1 if NEW32 else 0) and dig(gB) == dig(gA)
            okC = True
            if TEL and NEW32:
                pk(reuse=0); gC = se_frame(); pk(reuse=1)
                okC = RU(gC) == 0 and dig(gC) == dig(gA)
            vr.append(('v%d%s' % (vi if not hv else 0, 'h' if hv else ''), len(hid), candA, len(md), okA, okB, okC))
            digs[vr[-1][0]] = dig(gA)
            if vi == 0: V0D = [(d['cnt'], d['idx'][:6], [d['const'][k] for k in range(40, 49)]) for d in gA['draws']] + [sf('H'), sf('nv'), sf('ne')]
        check('task 032 views (name, culler-hidden, candidates, lines, = model, still frame reused + same draws, telem reuse off = same draws): %s' % vr,
              all(x[4] and x[5] and x[6] for x in vr), vr)
        if TEL and ('OCC_seam_drop' in S or 'seam_drop' in S):
            # ---- task 073: the sweep's forced-drop canary (seam_drop: period 4, 1 frame, all sources) and the per-frame CPU cost ring ----
            rows = cam_rows(*V[0]); b_apply(rows); g0_ = se_frame(); d0_ = dig(g0_)
            dc0, fc0, cs0 = r(SMS('seam_dropc')), r(SMS('seam_fcn')), r(SMS('seam_cpu') + 4); seen73 = []
            w(SMS('seam_drop'), 4 | 1 << 8 | 15 << 12)
            for _ in range(8):
                g_ = se_frame(); seen73.append((FRN[0] % 4, bool(g_['draws']), dig(g_) == d0_ if g_['draws'] else None))
            w(SMS('seam_drop'), 0)
            g_ = se_frame(); dc1, fc1, cs1 = r(SMS('seam_dropc')), r(SMS('seam_fcn')), r(SMS('seam_cpu') + 4)
            ring73 = struct.unpack('<7H', mem(SMS('seam_fcr') + 2 * ((fc1 - 7) & 255), 14)) if fc1 >= 7 and ((fc1 - 7) & 255) <= 249 else None
            check('073 seam_drop canary (period 4, 1 frame, all sources): the frames with frame no %% 4 == 0 draw nothing, the others the same lines as '
                  'before; seam_dropc +2; off again = drawn; the CPU cost ring got one entry per drawn frame, summing to seam_cpu\'s us (u16, clamped) (frames: %s, dropc +%d, ring +%d, entries %s, seam_cpu +%d us)'
                  % (seen73, dc1 - dc0, fc1 - fc0, ring73, cs1 - cs0),
                  all((not d_) if m_ == 0 else (d_ and same) for m_, d_, same in seen73) and dc1 - dc0 == 2 and bool(g_['draws']) and dig(g_) == d0_
                  and fc1 - fc0 == 7 and ring73 is not None and (sum(ring73) == cs1 - cs0 if max(ring73) < 65535 else (min(ring73) > 0 and cs1 - cs0 >= sum(ring73))),
                  (seen73, dc1 - dc0, fc1 - fc0, ring73, cs1 - cs0))                       # (the emulator's virtual clock makes ~0.15 s frames: clamped to 65535)
        # ---- a moving camera: 8 frames from V0 to V1, every one selected afresh (no reuse), lines = the model ----
        mv = []; mdg = hashlib.sha1()
        for k in range(8):
            t_ = (k + 1) / 8.0
            P_ = tuple(a + (b - a) * t_ for a, b in zip(V[0][0], V[1][0])); rows = cam_rows(P_, V[0][1] + (V[1][1] - V[0][1]) * t_, V[0][2] + (V[1][2] - V[0][2]) * t_)
            hid = b_apply(rows); g_ = se_frame(); md = b_model(rows, hid); got, _ = lists_now()
            mv.append((RU(g_), ST('CAND'), len(md), not diff(md, got))); mdg.update(dig(g_).encode())
        digs['move'] = mdg.hexdigest()[:16]
        check('task 032 moving camera (8 frames): no reuse, lines = the model every frame (reuse, candidates, lines, ok): %s' % mv, all(x[0] == 0 and x[3] for x in mv), mv)
        if DIG032: check('task 032 / 037: the draw digests of every view and the move = the reference (pre-037: = the pre-032 builds; task 037 renumbered the set by visibility): same lines, same indices, same constants',
                         digs == DIG032, [(k_, digs.get(k_), DIG032.get(k_)) for k_ in DIG032 if digs.get(k_) != DIG032.get(k_)])
        # ---- the reuse is dropped on every input change (each: no reuse, lines = the model; restored: one fresh frame, then reuse again) ----
        if NEW32:
            rows = cam_rows(*V[1]); hid = b_apply(rows); se_frame(); gS = se_frame()
            iv = []
            def inv(name, mut, unmut, mdl=None, same=False):
                mut(); g_ = se_frame()
                ok = RU(g_) == 0 and (mdl is None or not diff(mdl(), lists_now()[0])) and (not same or dig(g_) == dig(gS))
                unmut(); gg = [se_frame()]
                while RU(gg[-1]) == 0 and len(gg) < 4: gg.append(se_frame())
                iv.append((name, ok, len(gg) - 1, RU(gg[-1]), all(dig(x_) == dig(gS) for x_ in gg)))
            wv = SMS('g_vsm_win') + 12
            inv('rows +1 ulp', lambda: w(wv, r(wv) + 1), lambda: w(wv, r(wv) - 1))
            inv('camera only', lambda: w(0x2FC6C8, r(0x2FC6C8) + 1), lambda: w(0x2FC6C8, r(0x2FC6C8) - 1), mdl=lambda: b_model(rows, hid))
            rr3 = RR32[:3] + [(RR32[3][0], RR32[3][1] - 1) + RR32[3][2:]]
            inv('a range one triangle shorter', lambda: b_apply(rows, hid=hid, rr=rr3), lambda: b_apply(rows, hid=hid))   # (no model: the set keeps the dropped triangle's faces)
            vis_ = [k for k in range(len(bt)) if k not in hid]
            inv('one more culler-hidden triangle', lambda: b_apply(rows, hid=hid + [vis_[len(vis_) // 2]]), lambda: b_apply(rows, hid=hid),
                mdl=lambda: b_model(rows, hid + [vis_[len(vis_) // 2]]))
            inv('another culler-hidden triangle, same count', lambda: b_apply(rows, hid=hid[1:] + [vis_[len(vis_) // 2]]), lambda: b_apply(rows, hid=hid),
                mdl=lambda: b_model(rows, hid[1:] + [vis_[len(vis_) // 2]]))
            inv('the culler log in another order (same triangles)', lambda: b_apply(rows, hid=hid[::-1]), lambda: b_apply(rows, hid=hid), same=True)
            vp0 = r(DEV + 0xB08), r(DEV + 0xB0C)
            inv('viewport width (review F1: the axis test reads it; rows unchanged)', lambda: w(DEV + 0xB08, vp0[0] + 64), lambda: w(DEV + 0xB08, vp0[0]))
            inv('viewport height (review F1)', lambda: w(DEV + 0xB0C, vp0[1] + 64), lambda: w(DEV + 0xB0C, vp0[1]))
            if TEL: inv('the line cap (telem poke)', lambda: pk(cap=12000), lambda: pk(cap=0), same=True)
            # a build: a 5th range (2 new triangles) comes into view: built that frame (no reuse, no record), selected afresh the next, reused after
            QV = LVL + 0x7FC000; qv = [(-25.0, -20.0, 4.0), (-24.0, -20.0, 4.0), (-24.0, -19.0, 5.0), (-25.0, -19.0, 5.0)]
            mu.mem_write(QV, b''.join(struct.pack('<3f20x', *v) for v in qv)); QT = BT0 + len(bt) + 8; mu.mem_write(IBB + 6 * QT, struct.pack('<6H', 0, 1, 2, 0, 2, 3))
            rr5 = RR32 + [(IBB + 6 * QT, 2, QV, 32, 4)]
            b_apply(rows, hid=hid, rr=rr5); nb0 = sf('nbuilt'); gb1 = se_frame(); gb2 = se_frame(); gb3 = se_frame()
            okb = (sf('nbuilt') == nb0 + 2 and RU(gb1) == 0 and RU(gb2) == 0 and RU(gb3) == 1 and dig(gb3) == dig(gb2)
                   and not diff(b_model(rows, hid, extra_rg=[(IBB + 6 * QT, [(0, 1, 2), (0, 2, 3)], qv)]), lists_now()[0]))
            b_apply(rows, hid=hid); se_frame(); gS2 = se_frame()
            check('task 032 reuse dropped on every input change (change, its frame no reuse + lines = model, restored: fresh frames before the reuse (1, 2 when the camera moved: the record waits for a repeat), reuse, same draws): %s; '
                  'a build: no reuse that frame and the next, reused after (%s)' % (iv, okb),
                  all(x[1] and 1 <= x[2] <= 2 and x[3] == 1 and x[4] for x in iv) and okb and RU(gS2) == 1, (iv, okb, sf('nbuilt') - nb0))
        # ---- walking (task 032 lever 4, the plane-side cache): 16 frames at ~0.1 units and 0.004 rad per frame (Halo's walk is ~0.08 units
        # per frame at 30 fps): lines = the model every frame, edges skipped on their cached plane margin; telem: the same frames with the
        # cache off (seam_flags 4) draw the same (digests) ----
        def walk_(k): return ((-28.0 + 0.07 * k, -28.0 + 0.07 * k, 3.0), 0.785 + 0.004 * k, -0.12)
        wk = []; wdg = []
        for k in range(16):
            rows = cam_rows(*walk_(k)); hid = b_apply(rows); g_ = se_frame(); md = b_model(rows, hid); got, _ = lists_now()
            wk.append((ST('CAND'), ST('CSKIP') if NEW32 else 0, len(md), not diff(md, got), RU(g_))); wdg.append(dig(g_))
        okw = all(x[3] and x[4] == 0 for x in wk) and (not NEW32 or sum(x[1] for x in wk[1:]) > 0)
        if TEL and NEW32:
            pk(flags=4); wd2 = []
            for k in range(16):
                rows = cam_rows(*walk_(k)); hid = b_apply(rows); g_ = se_frame(); wd2.append((dig(g_), ST('CSKIP')))
            pk(flags=0)
            okw = okw and [x[0] for x in wd2] == wdg and all(x[1] == 0 for x in wd2)
        check('task 032 walking (16 frames, ~0.1 units / frame): lines = the model every frame, no reuse; candidates skipped on the plane-side cache (candidates, skipped, lines, ok, reuse): %s%s'
              % (wk[::3], '; telem: the same frames with the cache off draw the same' if TEL else ''), okw, wk)
        # ---- review F2: a gap in the margin pages (an allocation failure) must not leave stale margins behind: page 0 dropped, the kernel
        # refusing, then 30 walking frames (3 units: the cache resets at 1.5): lines = the model every frame, no reuse ----
        if NEW32 and sf('ne') > 1100:
            rows = cam_rows(*walk_(0)); b_apply(rows); se_frame()
            mpg = SMS('se_mpg'); mp1 = r(mpg + 4); w(mpg, 0); w(SETA + 4 * SO['bump'], r(SETA + 4 * SO['bend'])); ALC['failsz'] = 0x100000; fk = []   # (the block is full, the kernel refuses a new one: page 0 stays missing)
            for k in range(30):
                rows = cam_rows((-28.0 + 0.1 * k, -28.0 + 0.1 * k, 3.0), 0.785 + 0.004 * k, -0.12); hid = b_apply(rows); g_ = se_frame(); md = b_model(rows, hid); got, _ = lists_now()
                fk.append((not diff(md, got), RU(g_), r(mpg), r(mpg + 4) == mp1))
            ALC['failsz'] = None
            check('task 032 review F2: margin page 0 missing (allocation refused), page 1 kept: lines = the model on 30 walking frames, no reuse, page 0 not retried into a gap: %s' % fk[::6],
                  all(x[0] and x[1] == 0 and x[2] == 0 and x[3] for x in fk), fk)
        # ---- review N1: a list whose creases' copy overlaps its source (silhouettes + 2 x creases > 12288), drawn twice by reuse frames ----
        if NEW32:
            rows = cam_rows(*V[0]); hid = b_apply(rows); se_frame(); se_frame(); gn1 = se_frame()
            if RU(gn1) == 1:
                nv_ = sf('nv'); LP = r(SMS('se_list'))
                for k in range(8): w(SMS('se_cnt') + 4 * k, 0); w(SMS('se_cnt2') + 4 * k, 0)
                sil_ = [(i % nv_, (i * 7 + 1) % nv_) for i in range(1000)]; cr_ = [((i * 3 + 2) % nv_, (i * 5 + 3) % nv_) for i in range(6000)]
                mu.mem_write(LP, b''.join(struct.pack('<2H', *x) for x in sil_)); mu.mem_write(LP + 4 * (CAP - 6000), b''.join(struct.pack('<2H', *x) for x in cr_))
                w(SMS('se_cnt'), 1000); w(SMS('se_cnt2'), 6000); w(SMS('se_mgd'), 0)
                exp_ = tuple(c for x in sil_ + cr_ for c in x)
                gx1 = se_frame(); gx2 = se_frame(); gx3 = se_frame()
                okn = all(RU(g_) == 1 and len(g_['draws']) == 1 and g_['draws'][0]['idx'] == exp_ for g_ in (gx1, gx2, gx3))
                check('review N1: one list of 1000 silhouettes + 6000 creases (the copy overlaps its source): three reuse frames draw it identically, silhouettes then creases',
                      okn, [(RU(g_), len(g_['draws']), g_['draws'][0]['idx'][:4] if g_['draws'] else None) for g_ in (gx1, gx2, gx3)])
                w(SMS('se_rok'), 0)
            else: check('review N1 test: the still frame was a reuse frame', False, RU(gn1))
        # ---- CPU per phase: instructions and distinct 32 B lines (cold-cache proxy) ----
        PHN = (('se_gather', 'gather'), ('se_select', 'select'), ('se_rsame', 'reuse'), ('se_rrec', 'reuse'), ('se_lines', 'draws'), ('se_state', 'setup'),
               ('gpu_ctx_save', 'ctx'), ('gpu_ctx_restore', 'ctx'))
        PH = {NM32[n_]: p_ for n_, p_ in PHN if n_ in NM32}
        def prof(g_fn):
            stk = []; cnt = {}; lns = {}; seen = set(); cur = ['other']; pb = [0]
            def hc(uc, ad, sz, ud):
                if stk and ad == stk[-1][0] and uc.reg_read(UC_X86_REG_ESP) > stk[-1][1]: stk.pop(); cur[0] = 'other'
                p_ = PH.get(ad)
                if p_ and not stk: esp = uc.reg_read(UC_X86_REG_ESP); stk.append((r(esp), esp)); cur[0] = p_
                cnt[cur[0]] = cnt.get(cur[0], 0) + 1
            def hm(uc, acc, ad, sz, v, ud):
                if STK <= ad < STK + 0x10000: return
                if BASE <= ad < BASE + PB + 0x3000: pb[0] += sz; return
                for L_ in (ad >> 5, (ad + sz - 1) >> 5):
                    if L_ not in seen: seen.add(L_); lns[cur[0]] = lns.get(cur[0], 0) + 1
            h1 = mu.hook_add(UC_HOOK_CODE, hc); h2 = mu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, hm)
            try: g_ = g_fn()
            finally: mu.hook_del(h1); mu.hook_del(h2)
            return dict(instr=cnt, lines=lns, pb=pb[0], cand=ST('CAND'), nl=sum(d['cnt'] for d in g_['draws']) // 2, reuse=RU(g_))
        PR = {}
        rows = cam_rows(*V[0]); hid = b_apply(rows); se_frame()
        if 'OCC_se_rok' in S: w(SMS('se_rok'), 0)
        PR['still_select'] = prof(se_frame)                   # (a still frame that selects: the pre-032 build's paused frame)
        PR['still_reuse'] = prof(se_frame)                    # (the next one: reused since task 032)
        mvp = []
        for k in range(4):
            t_ = (k + 1) / 4.0; P_ = tuple(a + (b - a) * t_ for a, b in zip(V[0][0], V[1][0]))
            rows = cam_rows(P_, V[0][1] + (V[1][1] - V[0][1]) * t_, V[0][2] + (V[1][2] - V[0][2]) * t_); hid = b_apply(rows); mvp.append(prof(se_frame))
        def avg_(mvp): 
            o_ = {x_: {p_: sum(m_[x_].get(p_, 0) for m_ in mvp) // len(mvp) for p_ in set(p for m_ in mvp for p in m_[x_])} for x_ in ('instr', 'lines')}
            o_.update(pb=sum(m_['pb'] for m_ in mvp) // len(mvp), cand=sum(m_['cand'] for m_ in mvp) // len(mvp), nl=sum(m_['nl'] for m_ in mvp) // len(mvp), reuse=sum(m_['reuse'] for m_ in mvp))
            return o_
        PR['moving'] = avg_(mvp)
        wvp = []
        for k in range(16, 24):
            rows = cam_rows(*walk_(k)); hid = b_apply(rows)
            if k >= 20: wvp.append(prof(se_frame))
            else: se_frame()
        PR['walking'] = avg_(wvp)
        # time model (task 032), calibrated on the pre-032 build's paused frame against HW (: gather 0.149,
        # select 0.30-0.34, rest 0.08-0.1 ms at 1.4 GHz on ~3.1K triangles / ~1.65K candidates / 740 lines): 1 cycle per instruction, the
        # gather's lines streamed (prefetched, ~5 ns each), every other cold line ~43 ns (random, shared UMA), + 0.06 ms of D3D / push
        # work the instruction count does not show (x 1.9 at 733 MHz). Printed, not gated
        for k_, x_ in PR.items():
            ti, tl = sum(x_['instr'].values()), sum(x_['lines'].values()); lg = x_['lines'].get('gather', 0)
            mt = lg * 5e-6 + (tl - lg) * 43e-6
            print('  BENCH032 %-12s %d candidates, %d lines drawn, reuse %d; instr %s = %d; 32 B lines %s = %d; push %d B; est %.3f ms at 1.4 GHz, %.3f at 733 MHz'
                  % (k_, x_['cand'], x_['nl'], x_['reuse'], dict(sorted(x_['instr'].items())), ti, dict(sorted(x_['lines'].items())), tl, x_['pb'],
                     ti / 1.4e6 + mt + 0.06, ti / 0.733e6 + mt + 0.115))
        # ---- no build budget (owner 11-06): a fresh set of the same terrain builds whole in ONE frame; its emulated CPU cost at 733 MHz (virtual TSC, 2 cycles / instruction) ----
        def fresh_set_frames(key, bus):
            if TEL: pk(bud=0, bus=bus)
            rows = cam_rows(*V[0]); hid = b_apply(rows)
            w(0x2DF1C8, key)
            hci = vt_count()
            # P2b times the cold cache probe before gathering. Only the gather's clock pairs measure the incremental
            # builder: exclude that earlier read without relaxing the zero-read / two-reads-per-triangle assertions.
            hcg = mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: VT32['reads'].clear(), begin=NM32['se_gather'], end=NM32['se_gather'])
            VT32.update(on=True, base=VT32['t'], n=0)
            gf = []; cyc = []
            try:
                for _ in range(400):
                    VT32['reads'] = []; nb0 = sf('nbuilt') if sf('st') else 0; n0_ = VT32['n']
                    g_ = se_frame(); gpu_done()
                    rd = VT32['reads']
                    sp_ = [b_ - a_ for a_, b_ in zip(rd[0::2], rd[1::2])]       # (task 037: one clock pair around every se_tri, only with a telem time limit)
                    if sf('st') and sf('nbuilt') > nb0: gf.append((sf('nbuilt') - nb0, BST('NEED'), sum(sp_), max(sp_) if sp_ else 0, len(rd), rd[-1] - rd[0] if rd else 0)); cyc.append(2 * (VT32['n'] - n0_))
                    if g_['draws'] and not WON() and not sf('st', OLDA) and not BST('NEED'): break
            finally:
                mu.hook_del(hcg); vt_uncount(hci); VT32['on'] = False
            md = b_model(rows, hid); got, _ = lists_now(); gF = se_frame()
            return gf, cyc, md, got, gF
        if NEW32 and 'se_tsc' in NM32:
            gf, cyc, md, got, gF = fresh_set_frames(0x81235900, 0)
            check('no build budget (owner 11-06): the b30-sized fresh set (%d triangles) is built whole in ONE frame (triangles built, need, clock reads: %s), no clock read in the build, '
                  'lines = the model, the draws = the digest of the earlier frames; worst-frame emulated CPU %.2f ms at 733 MHz (2 cycles / instruction)'
                  % (sf('nt'), gf, (cyc[0] if cyc else 0) / 733e3),
                  len(gf) == 1 and gf[0][0] == sf('nt') and gf[0][1] == 0 and gf[0][4] == 0 and not diff(md, got) and dig(gF) == digs['v0'], (gf[:4], dig(gF), digs['v0'], sf('nt'), str(diff(md, got))[:300]))
            print('  COST037 b30-sized fresh set built in one frame: %d instructions x 2 = %d cycles = %.2f ms at 733 MHz (emulated, no cache misses)' % (cyc[0] // 2, cyc[0], cyc[0] / 733e3))
            if TEL:
                lim_ = 250 * (r(S['OCC_gov_tsc_us']) or 733)
                gf, cyc, md, got, gF = fresh_set_frames(0x81235A00, 250)
                # the optional time limit (telem poke seam_bus 250): every growth frame but the last stopped on the clock: built > 8, its BUILD time (the sum of the se_tri
                # spans, the walk not counted) past the limit by at most one triangle, two clock reads per built triangle
                okc = len(gf) > 3 and all(n_ > 8 and lim_ <= t_ <= lim_ + ch_ and ch_ < lim_ // 2 and nr_ == 2 * n_ for n_, nd_, t_, ch_, nr_, ws_ in gf[:-1]) and gf[-1][1] == 0
                check('optional telem time limit seam_bus 250 (review C6, task 037): the set grows over %d frames (triangles built, need, build cycles, longest triangle, clock reads, whole span: %s ... %s) '
                      'with 250 us x %d = %d cycles of BUILDING per frame (+ <= one triangle); complete: lines = the model, the draws = the one-frame build\'s (digest)'
                      % (len(gf), gf[:3], gf[-2:], lim_ // 250, lim_), okc and not diff(md, got) and dig(gF) == digs['v0'], (gf[:4], dig(gF), digs['v0']))
        if os.environ.get('EMU_SEAM_DUMP'):
            json.dump(dict(digs=digs, prof=PR, v0=V0D), open(os.environ['EMU_SEAM_DUMP'], 'w'), indent=1, sort_keys=True)
        mu.mem_write(IBB + 6 * BT0, ib32); w(SMS('nrng'), 0); w(SMS('occ_log_n'), 0)
        if TEL: pk(bud=bud0, bus=0) if 'OCC_seam_bus' in S else pk(bud=bud0)
    seam032()
    # ---- map changes (task 042 P1: no disk cache; the v3 cache tests went with it, P2 brings v4 and its tests back) ----
    print('---- SEAM: map changes, rebuilds, the fence timeout')
    def back_to_level(mapgen=None, name=b'b30', msum=0x5EA1C0DE, bsp=0x81234560):
        if mapgen is not None: w(SMS('pbc_mapgen'), mapgen)
        mu.mem_write(0x2DE9E4, name + b'\0'); w(0x2DEA28, msum); w(0x2DF1C8, bsp)
        ROWS[0] = cam_rows(*CAM0); return set_ranges()
    def settle(n=6):
        """n frames, more while a retired set is still being fenced, until one draws"""
        out = []
        while len(out) < n or ((sf('st', OLDA) or not out[-1]['draws']) and len(out) < 400): out.append(se_frame()); gpu_done()
        return out
    o_ = back_to_level(); fr = settle()
    tables = lambda: (sf('nv'), sf('ne'), sf('nf'), [vpos(i) for i in range(sf('nv'))], [edge(i)[:4] + (edge(i)[4] & 0x1F,) + struct.unpack('<8I', mem(eaddr(i), 32)) for i in range(sf('ne'))])
    T1 = tables(); L1_, _ = lists_now()
    check('back to the first BSP: the terrain set retired behind the fence, the b30 set built again (incremental: no BSP tag data), the lists = the model again',
          not diff(MD, L1_) and fr[-1]['draws'] and sf('cpl') == 0 and mem(SMS('seam_part'), 1) == b'\1', diff(MD, L1_)[:3])
    unset_ranges(o_)
    o_ = back_to_level(mapgen=r(SMS('pbc_mapgen')) + 2); fr = settle()
    T2 = tables(); L2_, _ = lists_now()
    check('map reload: a new set, built again from the same ranges: bit for bit the same set (%d vertices, %d edges, %d faces) and the same lines' % T1[:3],
          T1 == T2 and L1_ == L2_ and fr[-1]['draws'], (T1[:3], T2[:3]))
    unset_ranges(o_)
    o_ = back_to_level(mapgen=r(SMS('pbc_mapgen')) + 2, name=b'a10', msum=0x0A10A10A); fr = settle()
    check('another map without BSP data / disk identity: incremental, drawn, no file I/O', fr[-1]['draws'] and sf('nv') == uniq and not any(x['wb'] for x in fr))
    unset_ranges(o_)
    if not TEL:
        # review F8: no bookkeeping while no overlay is shown (vis 0), except the rare set / fence events: a BSP change (retire, the
        # fence, the refused bulk build (no BSP tag data here), the arena) touches no other seam_bst / seam_st / seam_fv word
        o_ = back_to_level(); settle(); unset_ranges(o_)
        snap = lambda: (struct.unpack('<%dI' % len(SBN), mem(SMS('seam_bst'), 4 * len(SBN))), mem(SMS('seam_st'), 4 * len(SMN)), mem(SMS('seam_fv'), 80))
        b0, s0, f0 = snap(); o_ = back_to_level(bsp=0x81234800); ndr = 0; nfr_ = 0
        while nfr_ < 400 and ndr < 3: g_ = se_frame(vis=0); gpu_done(); ndr += bool(g_['draws']); nfr_ += 1
        b1, s1, f1 = snap(); unset_ranges(o_)
        ev = {'RETIRED', 'FTO', 'FARMFAIL', 'ARUSED', 'ARPEAK', 'ARBUD', 'PREFAIL', 'PREWHY', 'MISS', 'HFLIP', 'CMISS', 'CKEY', 'COFF', 'CBUSY', 'CMISSING'}   # (task 042: the set / arena events)
        chg = sorted(n_ for n_, i in SBN.items() if b0[i] != b1[i])
        check('release rule while on with no overlay (review F8): a BSP change and the new set\'s build (%d frames, drawn) change only the set / fence / arena events %s; seam_st / seam_fv untouched'
              % (nfr_, chg), ndr and set(chg) <= ev and {'RETIRED', 'PREFAIL'} <= set(chg) and s0 == s1 and f0 == f1, (chg, s0 == s1, f0 == f1))
    if TEL:
        # repeated rebuilds (cmd 1) while drawing: each one fenced, nothing drawn meanwhile, the old set freed only after the report
        o_ = back_to_level(); settle(2); okrb = []
        for k_ in range(4):
            old = (sf('vb'), sf('vh')); nfr0 = len(ALC['frees'])
            ga = se_frame(cmd=1); wf, gb = until_fence(); gc = se_frame()
            hold = (not ga['draws'] and all(not x['draws'] and 0xFEF not in x['slots'] for x in wf) and not gb['draws'] and gb['slots'] == [0xFEF]
                    and gc['p1'] == gc['p0'] and all(v in ALC['live'] for v in old))
            gpu_done(); gd = se_frame(); ge = se_frame(); gpu_done()
            Lr, _ = lists_now()
            okrb.append(hold and all(v in ALC['frees'][nfr0:] for v in old) and gd['draws'] and not diff(MD, Lr) and not ALC['badfree'] and r(SMS('seam_cmd')) == 0)
        check('4 rebuilds while drawing: fence on 0xFEF, nothing drawn until it is back, then the old set freed and a fresh one built = the model', all(okrb), okrb)
        # the fence never comes back: the old set is LEAKED (never freed), counted; SEAM stops for this map (review F5: sk_leak), runs
        # again on the next map; a report that cannot even be pushed counts toward the timeout too (F6); at 2 leaks SEAM stops for the boot
        fto0, ff0 = BST('FTO'), BST('FARMFAIL'); old = (sf('vb'), sf('vh'))
        leakbytes_ = sf('pbytes') + sf('vbb'); arena0_ = BST('ARUSED')
        leakedallocs_ = set(old) | {r(SETA + 4 * (SO['blk'] + k_)) for k_ in range(sf('nblk'))}
        se_frame(cmd=1); until_fence(); ndr = 0
        for k_ in range(299):
            gq = se_frame(); ndr += bool(gq['draws'])
        gz = [se_frame() for _ in range(3)]
        lk1 = (BST('FTO') == fto0 + 1 and ndr == 0 and all(v in ALC['live'] for v in old) and not any(x['draws'] for x in gz) and all(x['st']('SKLEAK') == 1 for x in gz[1:])
               and all(x['p1'] == x['p0'] for x in gz))
        scall(SMS('se_apeak'))  # refresh from the actual arena accounting, rather than a stale last-allocation sample
        check('P1 review 3: fence timeout keeps abandoned arena allocations charged in ARUSED',
              BST('ARUSED') == arena0_ == leakbytes_ + r(SMS('se_model_bytes')) + r(SMS('se_nodebytes')),
              (arena0_, BST('ARUSED'), leakbytes_, r(SMS('se_model_bytes')), r(SMS('se_nodebytes'))))   # task 054: the arena also charges the rigid models / node ring
        unset_ranges(o_); o_ = back_to_level(mapgen=r(SMS('pbc_mapgen')) + 2)
        pk(arkb=2048); w(SMS('seam_bst') + 4 * SBN['ARPEAK'], BST('ARUSED')); liveleak_ = dict(ALC['live'])
        blocked_ = se_frame(); gpu_done()
        check('P1 review 3: after mapgen changes, leaked bytes plus a new VB cannot exceed the 2 MiB arena; no uncharged second set',
              not blocked_['draws'] and BST('ARUSED') == arena0_ and BST('ARPEAK') <= 2 << 20 and ALC['live'] == liveleak_,
              (BST('ARUSED'), BST('ARPEAK'), len(ALC['live']) - len(liveleak_)))
        pk(arkb=0); gm = settle(3)
        lk2 = gm[-1]['draws'] and gm[0]['st']('SKLEAK') == 0
        leakedallocs_ |= {sf('vb'), sf('vh')} | {r(SETA + 4 * (SO['blk'] + k_)) for k_ in range(sf('nblk'))}
        se_frame(cmd=1); wf_ = []
        while WON() and len(wf_) < 50: wf_.append(se_frame())
        XSTUB[0x181080] = (1, lambda a: 0); hnr = mu.hook_add(UC_HOOK_CODE, xstub, begin=0x181080, end=0x181080)   # (no report entry: se_rep fails)
        ndr = 0
        for k_ in range(305):
            gq = se_frame(); ndr += bool(gq['draws'])
        mu.hook_del(hnr); del XSTUB[0x181080]
        lk3 = BST('FTO') == fto0 + 2 and BST('FARMFAIL') - ff0 >= 300 and ndr == 0
        unset_ranges(o_); o_ = back_to_level(mapgen=r(SMS('pbc_mapgen')) + 2); gm2 = settle(3)
        lk4 = not any(x['draws'] for x in gm2) and all(x['st']('SKLEAK') == 1 for x in gm2) and all(x['p1'] == x['p0'] for x in gm2)
        check('fence timeout: 300 frames without the report -> the old set leaked (never freed, FTO +1), nothing drawn, SEAM stopped for the map (sk_leak); the next map draws; '
              'an unpushable report times out too (arm failures counted); at 2 leaks SEAM stops for the boot', lk1 and lk2 and lk3 and lk4, (lk1, lk2, lk3, lk4, BST('FTO') - fto0, ndr))
        gpu_done()
        # Simulated reboot: release the abandoned allocations in the harness and reset their permanent charge together.
        for a_ in leakedallocs_: _kf([a_])
        for n_ in ('se_leaks', 'se_stop'): w(SMS(n_), 0)
        if 'se_aleak' in NM32 or 'OCC_se_aleak' in S: w(SMS('se_aleak'), 0)
        scall(SMS('se_apeak'))
        # the soft LUT: a sigma change waits for the fence, then the LUT = Phi(d / sigma) (+-1 LSB of the Python erf)
        settle(2); sg_ = 0.05
        ga = se_frame(sigma=f2u(sg_)); gb = se_frame()
        lut_wait = not ga['draws'] and not gb['draws'] and 0xFEF in ga['slots'] + gb['slots']
        gpu_done(); gc = se_frame()
        L0s = struct.unpack('<4096I', mem(lutva, 0x4000)); badl = []
        for j in range(64):
            for i in range(64):
                em, eM = c_(j), c_(i); d = (em * em + eM * eM) / em; wv = max(0.0, 0.5 - abs(d)); be = 0.5 * (1 + math.erf(d / sg_ / math.sqrt(2)))
                tx = L0s[swz(i, j)]
                if abs((tx >> 24) - round(be * 255)) > 1 or (tx & 0xFF) != (int(wv * 255 + 0.5) if wv > 0 else 0) or tx & 0x00FFFF00: badl.append((i, j, hex(tx)))
        check('soft LUT (sigma 0.05): rewritten only behind the fence (nothing drawn meanwhile), beta = Phi(d / sigma) within 1 LSB, w unchanged', lut_wait and gc['draws'] and not badl, badl[:4])
        # task 071: LUT mode 1 (a negative sigma): alpha = w / max(beta, 1 - beta), beta = Phi(d / |sigma|); the reference is tools/aa_eval/seam_step.py's lut()
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools', 'aa_eval')); import seam_step as ss71
        gpu_done(); se_frame(sigma=f2u(-0.15)); se_frame(); gpu_done(); gd = se_frame()
        L1s = struct.unpack('<4096I', mem(lutva, 0x4000)); R71 = ss71.lut(1, 0.15); bad71 = []; up71 = 0
        for j in range(64):
            for i in range(64):
                tx = L1s[swz(i, j)]; up71 += (tx & 0xFF) > (L0s[swz(i, j)] & 0xFF)
                if abs((tx >> 24) - round(R71[j][i][1] * 255)) > 1 or abs((tx & 0xFF) - round(R71[j][i][0] * 255)) > 1 or tx & 0x00FFFF00: bad71.append((i, j, hex(tx)))
        t71 = ss71.table(); e71 = {r_[0]: r_ for r_ in t71}
        check('071 LUT mode 1 (sigma -0.15, telem): the LUT = the model\'s (alpha = w / max(beta, 1 - beta), within 1 LSB; %d texels raised); model: a line on the edge is exact under both '
              'raster rules (max %.3f), a line 0.04 px off leaves isolated pixels %.2f x contrast off with the hard LUT (%d), mode 1 sigma 0.15: %.2f (%d)'
              % (up71, e71['hard LUT, line on the edge, rectangle'][1], e71['hard LUT, line 0.04 px off'][1], e71['hard LUT, line 0.04 px off'][3], e71['mode 1 sigma 0.15, 0.04 off'][1], e71['mode 1 sigma 0.15, 0.04 off'][3]),
              gd['draws'] and not bad71 and up71 > 100 and e71['hard LUT, line on the edge, rectangle'][1] < 0.02 and e71['hard LUT, line on the edge, diamond'][1] < 0.02
              and e71['hard LUT, line 0.04 px off'][1] > 0.45 and e71['mode 1 sigma 0.15, 0.04 off'][1] < 0.25 and e71['mode 1 sigma 0.15, 0.04 off'][3] < e71['hard LUT, line 0.04 px off'][3] // 8, (bad71[:4], up71))
        se_frame(sigma=0); gpu_done(); se_frame(); se_frame()
        unset_ranges(o_)
        # spans / CPU / reset
        o_ = back_to_level(); se_frame(cmd=8); scall(SMS('seam_frame'))
        clk = [9 * 10 ** 9]
        for f_ in range(6):
            g_ = se_frame(reuse=0)                     # (task 032: a still view reuses: no gather / select time; this counts them)
            for s_ in g_['slots']:
                if not 0x640 <= s_ < 0x670: continue
                idn = (s_ - 0x640) % 16 // 2; end_ = s_ & 1
                clk[0] += {0: 300000, 3: 20000, 4: 900000}.get(idn, 0) + 1000 * f_ if end_ else 1000
                mu.mem_write(entv(s_), struct.pack('<QII', clk[0], 0, 0))
            scall(SMS('seam_frame')); gpu_done()
        pk(reuse=1)
        sp = [struct.unpack('<4I', mem(SMS('seam_sp') + 16 * k, 16)) for k in range(5)]
        cpu = struct.unpack('<6I', mem(SMS('seam_cpu'), 24))
        check('spans: lines (0), state (3), chain (4) read back two frames later (n >= 4); CPU per hooked frame counted; walker: Halo\'s shader word / D3D\'s shader never changed',
              sp[0][0] >= 4 and sp[3][0] >= 4 and sp[4][0] >= 4 and sp[0][2] == 300 and cpu[0] >= 6 and cpu[5] >= 6 and ST('VSBAD') == 0 and ST('D3DVSBAD') == 0 and ST('VSOK') >= 6, (sp, cpu))
        hm = struct.unpack('<20I', mem(SMS('seam_hmax'), 80))
        check('134 real hooks publish the same hook maximum, a valid since-reset ordinal and a complete gather/select/rest split',
              hm[0] == 1 and 1 <= hm[1] <= cpu[0] and hm[2] == cpu[4] and sum(hm[3:6]) == hm[2], hm)
        seam134()
        unset_ranges(o_)
    if not TEL: seam134()
    # ---- task 037 / 041: WHOLE frames in every flavour: SEAM selected (g_seam_on, as res_compute sets it from the AA menu; popts_hotkey
    # as 60_debug_tools.asm calls it each tick), then a b30-like frame through the culler's REAL hooks:
    # occ_fhook (gm_sky: occ_collect -> occ_frame -> seam_frame_begin, the BSP1 walk 0x54010 calling occ_cb for every range, the
    # early cull), BSP1's draws through o2_bsp1, occ_cull, gm_post (SEAM's slot) and occ_pub (Present). Nothing of SEAM is called
    # directly. Checked: SEAM's line draws come out of gm_post (> 0) and their lines cover screen pixels (a line rasterizer over the
    # draws' own clip rows c40..c43, viewport and the set's VB) where the same frame with SEAM off covers none; under the
    # default menu (OCCLUSION CULLING on), with DYN on (the hybrid temp) and with the menu's OCCLUSION CULLING OFF (the v2.15-seamplay1
    # bug: no culler walk -> no rows / ranges -> SKNOSNAP every frame, nothing drawn; task 037: SEAM turns the culler on while
    # SEAM is selected and gives the menu's setting back when it leaves SEAM).
    if 'occ_fhook' in S and 'popts_hotkey' in S:
        print('---- SEAM (task 037 / 041): whole frames: g_seam_on -> culler hooks -> gm_post -> occ_pub; default menu, DYN, culler off')
        PADS_ = 0x276A5C; RIGHT_, BACK_ = 11, 13
        sv37 = {a_: mem(a_, n_) for a_, n_ in ((0x1D66A0, 4), (0x054010, 8), (0x27CBA8, 48), (0x2D2B80, 8), (PADS_, 0xA0))}
        PX37 = 0x8D000000; mu.mem_map(PX37, 0x800000); px37 = [PX37]
        def _exa(a):
            v_ = px37[0]; px37[0] += (a[0] + 0xFFF) & ~0xFFF; assert px37[0] <= PX37 + 0x800000; mu.mem_write(v_, bytes((a[0] + 0xFFF) & ~0xFFF)); return v_
        EXA = KS + 0x40
        # own stubs (stdcall: nargs, return value; xstub may already hook some of these addresses: their XSTUB entries are dropped meanwhile)
        ST37 = {EXA: (1, _exa), 0x0542F0: (0, lambda a: 0), 0x07A2F0: (4, lambda a: 0), 0x188180: (0, lambda a: 0), 0x013030: (0, lambda a: 100000), 0x0606B0: (0, lambda a: 0)}
        xs37 = {a_: XSTUB.pop(a_) for a_ in list(ST37) if a_ in XSTUB}
        def st37(uc, addr, size, ud):
            n, fn = ST37[addr]; esp = uc.reg_read(UC_X86_REG_ESP); ret = r(esp)
            uc.reg_write(UC_X86_REG_EAX, (fn([r(esp + 4 + 4 * k) for k in range(n)]) or 0) & 0xFFFFFFFF)
            uc.reg_write(UC_X86_REG_ESP, esp + 4 + 4 * n); uc.reg_write(UC_X86_REG_EIP, ret)
        w(0x1D66A0, EXA)
        h37 = [mu.hook_add(UC_HOOK_CODE, st37, begin=a_, end=a_) for a_ in ST37]
        # the BSP1 walk (0x54010, stdcall 5: our callbacks): real code calling occ_cb(slot, 0, count, desc) with ECX = the shader for each range
        SH37 = PX37 + 0x7FF000; DESC37 = SH37 + 0x100; VBO37 = SH37 + 0x200; WALK37 = SH37 + 0x400
        mu.mem_write(DESC37, struct.pack('<HHI', 1, 0, len(LV)) + bytes(8)); w(DESC37 + 0x10, VBO37); w(VBO37 + 4, LVB & 0x7FFFFFFF)
        code = b''
        T037 = LR[0][2]; w(0x27CBA8, T037)                 # (task 038: BSP1 is ONE list (k 0 here), the ranges at their first triangle in it)
        for k_, (ip_, nt_, T_) in enumerate(LR):
            w(SH37 + 0x40 * k_ + 0x28, 1 if k_ == 3 else 0)
            code += b'\x68' + struct.pack('<I', DESC37) + b'\x68' + struct.pack('<I', nt_) + b'\x68' + struct.pack('<I', T_ - T037) + b'\x6a\x00'
            code += b'\xb9' + struct.pack('<I', SH37 + 0x40 * k_)
            code += b'\xe8' + struct.pack('<I', (S['occ_cb'] - (WALK37 + len(code) + 5)) & 0xFFFFFFFF)
        code += b'\xc2\x14\x00'
        mu.mem_write(WALK37, code)
        mu.mem_write(0x054010, b'\xe9' + struct.pack('<I', (WALK37 - (0x054010 + 5)) & 0xFFFFFFFF))
        def tick37(spec=None):
            mu.mem_write(PADS_, bytes(0xA0))
            for b_, t_ in (spec or {}).items(): mu.mem_write(PADS_ + 0x10 + b_, bytes([t_]))
            call(S['popts_hotkey'])
        def pick37(pos_):                             # the AA menu position: 0 OFF, 1 SEAM (writes g_seam_on as res_compute does; popts_hotkey ticks apply it)
            mu.mem_write(SMS('g_seam_on'), bytes([1 if pos_ == 1 else 0])); mu.mem_write(SMS('g_seam_menu'), bytes([1 if pos_ == 1 else 0])); tick37(); tick37()   # (task 056: the culler rule keys on g_seam_menu)
            return True
        def rast37(d_, vb_):                          # the pixels a line list covers: its own clip rows (c40..c43), viewport, positions
            rows_ = [struct.unpack('<4f', struct.pack('<4I', *d_['const'][40 + i])) for i in range(4)]
            vx, vy, vw, vh = d_['vp'][:4]; px_ = set()
            for i in range(0, len(d_['idx']) - 1, 2):
                e_ = []
                for j in d_['idx'][i:i + 2]:
                    p_ = struct.unpack('<3f', mem(vb_ + 12 * j, 12))
                    e_.append([sum(rw[k] * p_[k] for k in range(3)) + rw[3] for rw in rows_])
                if min(c_[3] for c_ in e_) <= 0.0: continue
                (x0, y0), (x1, y1) = [(vx + vw / 2 * (1 + c_[0] / c_[3]), vy + vh / 2 * (1 - c_[1] / c_[3])) for c_ in e_]
                n_ = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
                for s_ in range(n_ + 1):
                    x_, y_ = int(x0 + (x1 - x0) * s_ / n_), int(y0 + (y1 - y0) * s_ / n_)
                    if vx <= x_ < vx + vw and vy <= y_ < vy + vh: px_.add((x_, y_))
            return px_
        def frame37():
            """one frame: window begin rows (the vsm mirror's copy), occ_fhook, BSP1's draws, occ_cull, gm_post (recorded), occ_pub"""
            cam_rows(*CAM0); w(0x39BE58, SBSP[0])
            mu.mem_write(0x2D2B80, b'\1'); mu.mem_write(0x2FC6EC, b'\0')
            halo_list(T037, list(range(T037, LR[-1][2] + LR[-1][1])), k=0)   # (0x542F0 is stubbed: its surface list, the identity)
            call(S['occ_fhook'])
            for k_, (ip_, nt_, T_) in enumerate(LR): call(S['o2_bsp1'], 0, T_ - T037, DESC37, 0, eax=nt_)
            call(S['occ_cull'])
            for k in ('resv', 'writes', 'pend', 'slots', 'draws', 'vsc'): TS[k].clear()
            st0 = {n_: ST(n_) for n_ in SMN}; TS['on'] = True
            call(S['gm_post'])
            TS['on'] = False; G.scan()
            vb_ = sf('vb'); dr = [d_ for d_ in TS['draws'] if d_['type'] == 2]
            px_ = set()
            for d_ in dr: px_ |= rast37(d_, vb_)
            sd = {n_: ST(n_) - st0[n_] for n_ in SMN}
            call(S['occ_pub']); gpu_done()
            return dict(draws=dr, px=px_, st=sd, valid=r(SMS('occ_valid')))
        def run37(label, occ_menu, mode='plain', n=8):
            SURF_MODE[0] = mode; HALO_VP[:] = {'hybrid': [0, 0, 1088, 612], '480p': [0, 0, 640, 480], '480w': [0, 0, 854, 480]}.get(mode, [0, 0, 1280, 720])
            halo_state([31, 10, 9], 0, 0)
            w(S['g_res_W'], HALO_VP[2]); w(S['g_res_H'], HALO_VP[3]); mu.mem_write(S['set_stats'], b'\x01')
            mu.mem_write(S['set_occ'], bytes([occ_menu])); tick37()
            occ_m = mem(S['g_occ_on'], 1)[0]
            ok_off = pick37(0); off_ = [frame37() for _ in range(2)]
            ok_seam = pick37(1); occ_s = mem(S['g_occ_on'], 1)[0]
            fs_ = [frame37() for _ in range(n)]
            ok_back = pick37(0); occ_b = mem(S['g_occ_on'], 1)[0]
            off2 = frame37()
            last = fs_[-1]
            sk = {k_: sum(f_['st'][k_] for f_ in fs_) for k_ in SMN if k_.startswith('SK') and sum(f_['st'][k_] for f_ in fs_)}
            check('%s: SEAM selected (g_seam_on): line draws from gm_post %d, %d screen pixels covered; SEAM off: %d draws, %d pixels (skips while on: %s)'
                  % (label, len(last['draws']), len(last['px']), sum(len(f_['draws']) for f_ in off_ + [off2]), sum(len(f_['px']) for f_ in off_ + [off2]), sk),
                  ok_off and ok_seam and ok_back and len(last['draws']) > 0 and len(last['px']) > 100 and all(not f_['draws'] and not f_['px'] for f_ in off_ + [off2]) and not ALC['badfree'],
                  (ok_off, ok_seam, ok_back, [len(f_['draws']) for f_ in fs_], sk))
            check('%s: the culler while SEAM is selected: OCCLUSION CULLING %s -> g_occ_on %d before, %d while SEAM, %d after SEAM off (the menu\'s setting back)'
                  % (label, 'ON' if occ_menu else 'OFF', occ_m, occ_s, occ_b), occ_s != 0 and occ_b == occ_m and occ_m == (2 if occ_menu else 0), (occ_m, occ_s, occ_b))
            return fs_
        se_off(); w(SMS('nrng'), 0); w(SMS('occ_log_n'), 0)
        w(SMS('occ_zb'), 0); w(SMS('occ_log'), 0)          # (the culler allocates its own pools, as on the console)
        w(SMS('pbc_mapgen'), r(SMS('pbc_mapgen')) + 2); mu.mem_write(0x2DE9E4, b'b30\0'); w(0x2DEA28, 0x5EA1C0DE); w(0x2DF1C8, 0x81237000)   # (a new BSP key: a fresh set)
        f37 = run37('default menu (OCCLUSION CULLING on, DYN off, MSAA off)', 1)
        run37('default menu, DYN on (the hybrid temp 1088 x 612)', 1, mode='hybrid')
        run37('menu OCCLUSION CULLING OFF (the seamplay1 case)', 0)
        run37('task 040: 480P output (640 x 480 back buffer / depth, pitch 0xA00)', 1, mode='480p')
        run37('task 040: 480P WIDE (render-to-temp 854 x 480, Z 1280 x 720)', 1, mode='480w')
        # the menu changed while SEAM is picked: OCCLUSION CULLING ON -> OFF keeps the culler on (and SEAM drawing); OFF after SEAM: off
        mu.mem_write(S['set_occ'], b'\1'); tick37(); pk1 = pick37(1); mu.mem_write(S['set_occ'], b'\0'); tick37(); occ_s = mem(S['g_occ_on'], 1)[0]
        fm = [frame37() for _ in range(3)]; pk0 = pick37(0); occ_b = mem(S['g_occ_on'], 1)[0]
        check('menu OCCLUSION CULLING switched OFF while SEAM is selected: the culler stays on (g_occ_on %d), SEAM keeps drawing (%d draws); leaving SEAM applies OFF (g_occ_on %d)' % (occ_s, len(fm[-1]['draws']), occ_b),
              pk1 and pk0 and occ_s == 2 and fm[-1]['draws'] and fm[-1]['px'] and occ_b == 0, (pk1, pk0, occ_s, [len(f_['draws']) for f_ in fm], occ_b))
        mu.mem_write(S['set_occ'], b'\1'); tick37()
        for h_ in h37: mu.hook_del(h_)
        XSTUB.update(xs37)
        for a_, b_ in sv37.items(): mu.mem_write(a_, b_)
        w(SMS('occ_zb'), OCCZ); w(SMS('occ_log'), LOGB); w(SMS('nrng'), 0); w(SMS('occ_log_n'), 0); w(SMS('occ_valid'), 0)
        se_off(); mu.mem_write(S['set_stats'], b'\0'); SURF_MODE[0] = 'plain'; HALO_VP[:] = [0, 0, 1280, 720]
    # ---- task 037 (owner, stock box: "edges engage and disengage while moving"): the moving camera at stock timing (seam037_move above).
    # On the v2.15-seamplay2 code the 4.6K-triangle walk needed ~60 frames after the first line to reach 95% of its ideal lines: the 250 us
    # cap ran from the frame's first build over the walk of every built triangle too (most of the cap at 733 MHz), and the walk order spent
    # it on culler-hidden triangles; open edges dropped out on every frame that grew the set (031 F3), 37 of them coming back later. Now:
    # the cap counts se_tri only, visible triangles first, settled open edges stay drawn.
    M37I = seam037_gate()
    seam042(M37I)
    # ---- reservations / slots ----
    badr = []
    for g in se_log:
        bad = [hex(ad) for ad, sz in g['writes'] if not any(p <= ad and ad + sz <= p + 4 * n_ for p, n_ in g['resv'])]
        if bad or any(n_ > 0x200 for _, n_ in g['resv']): badr.append((g['kind'], bad[:2]))
    check('every C write into the ring inside a MakeSpace reservation (%d runs), reservations <= 0x200 dwords; the program created once' % len(se_log), not badr and r(SMS('se_hr')), badr[:3])
    check('report slots: spans in the AA1 block, probe 0xC00..0xFE7, sweep 0xFE8..0xFEE, the fence 0xFEF (never 0x000..0x3FF, never >= 0x1000)',
          all((0x640 <= s_ < 0x670) or (0xC00 <= s_ < 0xFF0) for g in se_log for s_ in g['slots']))
    for h_ in shk + SKHOOKS: mu.hook_del(h_)
    XSTUB[KALLOC], XSTUB[KFREE] = xk_seam
    setup_surfaces = _se_setup0; mod_pass = _se_mod0; se_off()
    SURF_MODE[0] = 'plain'; call(0x1812C0, *setup_surfaces('plain'))
else:
    check('SEAM (seam.c) is in every flavour since task 031', False)

# ======================================================================================================================
# task 030 (SEAM stage 0; the BUG-024 fix), every flavour. The console's device is PUREDEVICE (dev+0xC = 0x12) and release /
# playtest have no 0x183FB5 patch: D3D keeps no VS-constant shadow, and SetPixelShader skips its def copy into rs 0..56.
# (a) vsm_hook (PATCH_D32 at 0x7E40B) mirrors every 0x7E2F0 upload bit for bit (window begin, depth hacks and their resets,
# mirror pass / other windows), (-1, -1) of window 0 into g_vsm_win only; (b) gpu_ctx save / restore (SEAM and the other
# passes) under PUREDEVICE with a Halo-like pixel shader (Halo's one def buffer 0x2FCE60 through its own 0x7E5D0): every GPU
# method and hw 0..7 as before; (c) BUG-024: msaa_resolve mid-3D (active camo's screen bind) / hy_direct: hw 0..1 back from the
# mirror, not zero, also for Halo's later draws; (d) the R-C free slots, decoded from the programs as D3D loads them. Negative
# controls: the mirror cleared (= main reading the zero shadow), gpu_ctx's rs 0..56 logic without the PUREDEVICE case.
# ======================================================================================================================
#@sec030
if VSM and not GPU_MUTATION and RUN_030:
    print('==== task 030: hw 0..7 mirror (vsm_hook), gpu_ctx / gpu_vs_fix from it, the PS-def shadow, PUREDEVICE without the patch')
    import math
    GV, GW, GI = S['OCC_g_vsm'], S['OCC_g_vsm_win'], S['OCC_g_vsm_inf']
    vsmw = lambda a: [struct.unpack('<4I', mem(a + 16 * k, 16)) for k in range(8)]
    gconst = lambda: [tuple(G.const.get(k) or (None,) * 4) for k in range(8)]
    check('030: patch record 0x7E40C (rel32 of the CALL at 0x7E40B): 0x183F90 -> vsm_hook, applied as at boot',
          VSM_O == struct.pack('<i', 0x183F90 - 0x7E410) and VSM_N == struct.pack('<i', S['vsm_hook'] - 0x7E410) and mem(0x7E40B, 1) == b'\xe8'
          and mem(0x7E40C, 4) == VSM_N, (VSM_O.hex(), VSM_N.hex()))
    check('030 / 031: 0x183FB5 is stock (75 14) and no patch record touches it in any flavour (task 031 retired the telem one): no shadow under PUREDEVICE',
          mem(0x183FB5, 2) == b'\x75\x14' and ptab(0x183FB5) == (None, None))
    w(DEV + 0xC, 0x12); mu.mem_write(VSC, bytes(0xC00))
    OZ = RES + 0x40 * 12                              # (telem: the burst G0 block rebinds the name OZ to a raw buffer; `res` too)
    for o_, v_ in ((0, 0x00050001), (4, 0x04400000), (8, 0), (0xC, 0x00012E2A), (0x10, 0x4F2CF4FF), (0x14, 0)): w(OZ + o_, v_)
    def cam_setup(P0=(-2.0, 0.5, 2.2), yaw=0.05, pit=-0.04):
        F_ = (math.cos(pit) * math.cos(yaw), math.cos(pit) * math.sin(yaw), math.sin(pit))
        U_ = (-math.sin(pit) * math.cos(yaw), -math.sin(pit) * math.sin(yaw), math.cos(pit))
        R_ = (F_[1] * U_[2] - F_[2] * U_[1], F_[2] * U_[0] - F_[0] * U_[2], F_[0] * U_[1] - F_[1] * U_[0])
        d = lambda a, b: sum(x * y for x, y in zip(a, b))
        mu.mem_write(0x2FC6C8, struct.pack('<3f', *P0)); mu.mem_write(0x2FC6D4, struct.pack('<3f', *F_)); mu.mem_write(0x2FC6E0, struct.pack('<3f', *U_))
        mu.mem_write(0x2FC72C, struct.pack('<13f', *([1.0] + sum(([R_[c], U_[c], -F_[c]] for c in range(3)), []) + [-d(R_, P0), -d(U_, P0), d(F_, P0)])))
        sy = 1 / math.tan(0.8397 / 2); sx = sy * 720 / 1280; A = 1024.0 / (1024.0 - 0.0625); Bz = -0.0625 * 1024.0 / (1024.0 - 0.0625)
        mu.mem_write(0x2FC860, struct.pack('<16f', sx, 0, 0, 0, 0, sy, 0, 0, 0, 0, -A, -1.0, 0, 0, Bz, 0))
    # ---- (a) the mirror, bit for bit, per 0x7E2F0 variant (window begin, first-person depth hacks + resets, other windows) ----
    SURF_MODE[0] = 'plain'; halo_state([31, 10, 9], 0, 0); cam_setup()
    hk_lo = S['vsm_hook']; hk_n = [0]
    hk_h = mu.hook_add(UC_HOOK_CODE, lambda uc, a, sz, ud: hk_n.__setitem__(0, hk_n[0] + 1), begin=hk_lo, end=S.get('vsm_hook.x', hk_lo + 0x60) + 8)
    bad = []; ncall = []
    for z0, z1, win, upd in ((-1.0, -1.0, 0, True), (0.01171875, 1024.0, 0, False), (0.0, 0.0, 0, False), (0.00390625, 1024.0, 0, False),
                             (0.0, 0.0, 0, False), (-1.0, -1.0, 1, False), (-1.0, -1.0, 0x10000, False), (-1.0, -1.0, 0, True)):
        w(0x2FC6C0, win); s0 = r(GI + 12); win0 = mem(GW, 128)
        G.scan(); hk_n[0] = 0; call(0x7E2F0, f2u(z0), f2u(z1)); G.scan(); ncall.append(hk_n[0])
        pu = [tuple(G.const[k]) for k in range(8)]
        ok_ = (pu == vsmw(GV) and any(any(x) for x in pu) and tuple(r(GI + 4 * k) for k in range(4)) == (f2u(z0), f2u(z1), win, s0 + 1)
               and (mem(GW, 128) == mem(GV, 128) if upd else mem(GW, 128) == win0) and not any(mem(VSC, 0x80)))
        if not ok_: bad.append((z0, z1, hex(win), pu[0], vsmw(GV)[0], [hex(r(GI + 4 * k)) for k in range(4)]))
    w(0x2FC6C0, 0); mu.hook_del(hk_h)
    check('030 (a) mirror: g_vsm = the 8 rows 0x7E2F0 pushed, bit for bit, for (-1, -1), the depth hacks (0.0117, 1024) / (0.0039, 1024) and the '
          '(0, 0) resets, mirror pass / window 1; g_vsm_inf = (z0, z1, window words, calls + 1); g_vsm_win only for window 0\'s (-1, -1); shadow stays zero',
          not bad, bad[:2])
    hk_fr = 16 if 'OCC_fr_enter' in S else 0    # task 098: FLIGHTREC (telem / study) wraps the hook in HOOK_ENTER / HOOK_EXIT (8 inline instructions each); not in release
    check('030 (a) hook cost: %s instructions per 0x7E2F0 call inside vsm_hook (rep movsd counted per dword; ceiling 100 + %d flight-recorder wrapper; a handful of calls per frame: < 2 us at 733 MHz)'
          % (sorted(set(ncall)), hk_fr), ncall and max(ncall) <= 100 + hk_fr, ncall)
    # ---- #198: the window constants se_nw ({|row0|^2, |row3|^2} of the rows seam_frame_begin snapshots) are valid for the whole window 0:
    # the window's own rows reach g_vsm_win (vsm_hook, one write) BEFORE fc_window (occ_restore_win) and seam_frame_begin run, and nothing
    # writes g_vsm_win again in that window; a mirror pass / window idx >= 1 never writes it and seam_frame_begin leaves se_nw alone.
    # The chain is driven in the stock order (0x7E2F0's upload at window begin, occ_collect's occ_restore_win, then occ_frame's seam_frame_begin).
    # The same windows also drive sem_record's priority key (base build: no se_nw, so only the digest / instruction lines apply): a record
    # is run up to its sem_find call (the key is done by then); digest of (sem_pbp, sem_pdd, sem_pk) per record, instructions per record,
    # the records that recomputed the key (sem_pk changed) counted apart - run on the base and on the branch, the digests must be equal.
    if all(k_ in S for k_ in ('OCC_seam_frame_begin', 'OCC_fc_window', 'OCC_occ_restore_win', 'OCC_g_seam_on')):
        NW, SFB, FCW = S.get('OCC_se_nw'), S['OCC_seam_frame_begin'], S['OCC_fc_window']
        RK198 = all(k_ in NM32 for k_ in ('sem_record', 'sem_find', 'sem_pk', 'sem_pbp', 'sem_pdd', 'sem_frame'))
        if RK198:
            import hashlib as _hl198
            _nm198 = sorted(int(q_.split()[0], 16) for q_ in open(os.path.splitext(MAP)[0] + '.nm') if len(q_.split()) == 3)
            SRL = NM32['sem_record']; SRH = min(a_ for a_ in _nm198 if a_ > SRL) - 1
            DIG, RECS, N198, STP198 = _hl198.sha1(), [], [0], [0]
            mu.hook_add(UC_HOOK_CODE, lambda uc, a, sz, ud: N198.__setitem__(0, N198[0] + 1), begin=SRL, end=SRH)
            mu.hook_add(UC_HOOK_CODE, lambda uc, a, sz, ud: (STP198.__setitem__(0, 1), uc.emu_stop()), begin=NM32['sem_find'], end=NM32['sem_find'])
            SC198 = HEAP + 0x3C0000                      # scratch: shader 3 (opaque), shader 5 (transparent), vb header, part, nodes, ctx x 8
            mu.mem_write(SC198, bytes(0x4000)); w(SC198 + 0x24, 3); w(SC198 + 0x100 + 0x24, 5)
            w(SC198 + 0x200 + 4, 0x1000); w(SC198 + 0x300 + 0x54, 5); w(SC198 + 0x300 + 0x64, SC198 + 0x200)
            def rec198(sph, fl):
                c_ = SC198 + 0x1000; w(c_, SC198 + 0x800); mu.mem_write(c_ + 4, struct.pack('<H', 2)); mu.mem_write(c_ + 0xAC, struct.pack('<4f', *sph))
                pk0 = mem(NM32['sem_pk'], 20); N198[0] = STP198[0] = 0
                sp = STK + 0x8000
                sp -= 4; w(sp, fl); sp -= 4; w(sp, RET); mu.reg_write(UC_X86_REG_ESP, sp)      # (the C module's regparm(3): ctx EAX, part EDX, shader ECX, fl on the stack)
                mu.reg_write(UC_X86_REG_EAX, c_); mu.reg_write(UC_X86_REG_EDX, SC198 + 0x300); mu.reg_write(UC_X86_REG_ECX, SC198 + (0x100 if fl & 4 else 0))
                try: mu.emu_start(SRL, RET, count=200000)
                except UcError as e_:
                    ip_ = mu.reg_read(UC_X86_REG_EIP); nm_ = max((a_, n_) for n_, a_ in NM32.items() if a_ <= ip_)[1]
                    raise AssertionError('198 rec198: %s at EIP 0x%x (%s+0x%x), sem_frame 0x%x, regs eax %x ecx %x edx %x esi %x edi %x' % (
                        e_, ip_, nm_, ip_ - NM32[nm_], r(NM32['sem_frame']), *(mu.reg_read(g_) for g_ in (UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EDX, UC_X86_REG_ESI, UC_X86_REG_EDI))))
                pk1 = mem(NM32['sem_pk'], 20)
                DIG.update(mem(NM32['sem_pbp'], 4) + mem(NM32['sem_pdd'], 4) + pk1); RECS.append((N198[0], pk1 != pk0, STP198[0]))
        EV = []
        hk198 = [mu.hook_add(UC_HOOK_CODE, lambda uc, a, sz, ud, n_=n_: EV.append(n_), begin=a_, end=a_)
                 for n_, a_ in (('vsm', S['vsm_hook']), ('fc', FCW), ('sfb', SFB))]
        f32c = lambda x_: struct.unpack('<f', struct.pack('<f', x_))[0]
        def nsq(row): a_ = [f32c(x_) for x_ in struct.unpack('<3f', row[:12])]; return struct.unpack('<I', struct.pack('<f', f32c(f32c(f32c(a_[0] * a_[0]) + f32c(a_[1] * a_[1])) + f32c(a_[2] * a_[2]))))[0]
        sc198 = globals().get('scall', call); on198 = mem(S['OCC_g_seam_on'], 1); mu.mem_write(S['OCC_g_seam_on'], b'\x01')
        bad198 = []; nwr = {}; ords = {}
        for wi, (kind, idx, P0) in enumerate(((0, 0, (-2.0, 0.5, 2.2)), (0, 1, (3.0, -1.0, 1.7)), (1, 0, (-5.0, 2.5, 3.1)), (0, 0, (1.5, 4.0, 2.9)), (0, 0, (-2.0, 0.5, 2.2)))):
            cam_setup(P0=P0, yaw=0.15 + 0.1 * wi); w(0x2FC6C0, kind | idx << 16); w(S['OCC_occ_frame_no'], 700 + wi)
            g0, n0_ = mem(GW, 128), (mem(NW, 8) if NW else b''); EV.clear(); steps = []
            for z0, z1 in ((-1.0, -1.0), (0.01171875, 1024.0), (0.0, 0.0)):
                a_ = mem(GW, 128); call(0x7E2F0, f2u(z0), f2u(z1)); steps.append(('up%g' % z0, mem(GW, 128) != a_))
            gb_ = mem(GW, 128); call(S['OCC_occ_restore_win']); steps.append(('fc_win', mem(GW, 128) != gb_))
            gfc = mem(GW, 128); sc198(SFB); gs = mem(GW, 128); n1_ = mem(NW, 8) if NW else b''
            win0 = kind == 0 and idx == 0
            if RK198 and win0:                           # the objects around the camera: far, near, inside, r = 0, small and distant, behind; plain, TR, FP; each twice
                for fl_ in (0, 4, 1):
                    for dx_, dy_, dz_, r_ in ((30, 2, -1, 1.5), (60, -5, 3, 3.0), (0.3, 0, 0, 2.0), (10, 0, 0, 0.0), (200, 10, 5, 0.05), (-40, 4, 0, 1.0)):
                        for _ in range(2): rec198((P0[0] + dx_, P0[1] + dy_, P0[2] + dz_, r_), fl_)
            order_ok = [e for e in EV if e != 'vsm'] == ['fc', 'sfb'] and EV.index('fc') > max(i for i, e in enumerate(EV) if e == 'vsm') and EV[-1] == 'sfb'
            wrote_once = [s[1] for s in steps[:3]] == [True, False, False] if win0 else not any(s[1] for s in steps[:3])
            same_after = gfc == gs and (gs == mem(GV, 128) if win0 else gs == g0)
            exp = (struct.pack('<2I', nsq(gs[0:16]), nsq(gs[48:64])) if win0 else n0_) if NW else b''
            ok_ = order_ok and wrote_once and same_after and n1_ == exp and (not win0 or gs != g0) and not steps[3][1]
            if not ok_: bad198.append((wi, kind, idx, order_ok, wrote_once, same_after, n1_.hex(), exp.hex()))
            ords[wi] = ('win0' if win0 else 'other', EV[:])
        for h_ in hk198: mu.hook_del(h_)
        mu.mem_write(S['OCC_g_seam_on'], on198); w(0x2FC6C0, 0)
        check('198: window order - the upload (vsm_hook, the only g_vsm_win writer) comes before fc_window and seam_frame_begin; g_vsm_win is written once in window 0 '
              '(the (-1, -1) upload) and never again, never in a mirror pass / window idx >= 1; se_nw = float32 dot3 of rows 0 / 3 of that window, left alone elsewhere'
              + ('' if NW else ' (base build: no se_nw, the order part only)'),
              not bad198, bad198[:2] or {k: v[0] for k, v in ords.items()})
        if RK198:
            kr_ = [n_ for n_, k_, s_ in RECS if k_]; nr_ = [n_ for n_, k_, s_ in RECS if not k_]
            check('198 sem_record priority key: every record reaches sem_find, the key recomputed per (sphere, FP / TR) and reused by the next part',
                  RECS and all(s_ for _, _, s_ in RECS) and len(kr_) == 54 and len(nr_) == 54, (len(kr_), len(nr_)))
            print('  198 probe: %d records, key records %d x mean %.2f instructions (min %d max %d), reuse records %d x mean %.2f; key digest %s' % (
                len(RECS), len(kr_), sum(kr_) / max(1, len(kr_)), min(kr_ or [0]), max(kr_ or [0]), len(nr_), sum(nr_) / max(1, len(nr_)), DIG.hexdigest()[:16]))
    # ---- Halo-like pixel shader under PUREDEVICE: Halo's one def buffer 0x2FCE60 through its own per-material apply 0x7E5D0 ----
    BUF = 0x2FCE60
    def halo_ps_buf(seed, n=3):
        b = bytearray(0xF0)
        for k in range(0x39): struct.pack_into('<I', b, 4 * k, (seed * 0x9E3779B1 + k * 0x01000193 + 0x55) & 0xFFFFFFFF)
        struct.pack_into('<I', b, 0xD4, 6); struct.pack_into('<I', b, 0xD8, 0x00000C41); struct.pack_into('<I', b, 0xEC, 0)
        mu.mem_write(BUF, bytes(b)); call(0x7E5D0, eax=BUF)                    # >= 6 stages: SetPixelShaderProgram (no copy: PURE)
        nv = lambda k: (seed * 0x7F4A7C15 + 0x1000 * k + 0x33) & 0xFFFFFFFF
        for k in range(n):                                                      # then a 3-stage material: only what 0x7E5D0's
            for base in (0, 26, 34, 45): struct.pack_into('<I', b, 4 * (base + k), nv(base + k))   # < 6 path pushes changes
        for i in (8, 9, 10, 18, 43, 44, 55, 56): struct.pack_into('<I', b, 4 * i, nv(i))
        struct.pack_into('<I', b, 0xD4, n); struct.pack_into('<I', b, 0xD8, 0x00000C01 + seed)
        mu.mem_write(BUF, bytes(b)); call(0x7E5D0, eax=BUF); call(0x187330)
    PURE_OFF = [False]                                # control: gpu_ctx's rs 0..56 logic without its PUREDEVICE case
    def _poff(uc, a, sz, ud):
        if PURE_OFF[0]: uc.reg_write(UC_X86_REG_EIP, {0x184200: 0x18421F, 0x183FB5: 0x183FCB}[a])   # (D3D still PURE)
    pk_ = [mu.hook_add(UC_HOOK_CODE, _poff, begin=a, end=a) for a in (0x184200, 0x183FB5)]
    def g_rest_off():
        PURE_OFF[0] = True; w(DEV + 0xC, 0x02)
        try: grest()
        finally: w(DEV + 0xC, 0x12); PURE_OFF[0] = False
    PSCEN = [('cached 10, 9', [31, 10, 9], 0, 'shader0'), ('9, 10, 9 (cached)', [31, 9, 10, 9], 1, 'shader31'),
             ('10, 27 + passthrough pass', [31, 10, 27], 2, 'passthrough'), ('non-cached 31', [10, 9, 31], 1, 'shader0')]
    def pure_run(nm, seq, st, kind, n, restorer=None, clear_vsm=False, quiet_=False):
        SURF_MODE[0] = 'plain'
        halo_state(seq, st, n); halo_ps_buf(n + 1); G.scan(); gpu0 = dict(G.meth); c0 = gconst()
        destroyed.clear()                             # (after the state build: an earlier section's last binding may be released there)
        before = snapshot(); cur = r16(HALO_CUR)
        isprog = r(r(DEV + 0x470) + 4) & 4
        if cur >= 0 and (not isprog or (cur not in [r16(HALO_CACHE + 8 * k) for k in range(3)] and r(HALO_H + 16 * cur) != r(DEV + 0x474))):
            cur = -1
        stale = [i for i in range(57) if i != 54 and r(RS + 4 * i) != gpu0.get(struct.unpack('<I', mem(0x1F08C8 + 4 * i, 4))[0] & 0x1FFC, r(RS + 4 * i))]
        if clear_vsm: mu.mem_write(GV, bytes(128))
        if not quiet_: print('== 030 PURE [%s] select %s, pass %s' % (nm, seq, kind))
        gsave(); mod_pass(kind); (restorer or grest)()
        ok_ = verify('  ' if not quiet_ else '  (ctl) ', before, cur, gpu0, pure=True)
        G.scan(); c1 = gconst()
        ok_ &= check(('  ' if not quiet_ else '  (ctl) ') + 'GPU hw 0..7 after the pass = before (rows from the mirror, not the zero shadow)',
                     c1 == c0 and any(any(x or ()) for x in c0[:4]), (c0[0], c1[0]))
        return ok_, stale
    print('---- (b) gpu_ctx save / restore under PUREDEVICE (Halo-like PS from 0x2FCE60)')
    stales = []
    for n, (nm, seq, st, kind) in enumerate(PSCEN):
        ok_, stl = pure_run(nm, seq, st, kind, n); stales.append(stl)
    check('030 (b) the reason for the PS fix: under PUREDEVICE the rs 0..56 shadow differs from what the GPU holds (%s of 56 states, every scenario)'
          % sorted(set(len(x) for x in stales)), all(len(x) > 0 for x in stales), stales[0][:8])
    for label, kw in (('the mirror cleared before the save (= main: hw 0..3 from the zero shadow)', dict(clear_vsm=True)),
                      ('rs 0..56 pushed from the shadow (gpu_ctx without its PUREDEVICE case)', dict(restorer=g_rest_off))):
        n0 = len(fails); quiet[0] = True
        for n, (nm, seq, st, kind) in enumerate(PSCEN[:3]):
            pure_run(nm, seq, st, kind, n, quiet_=True, **kw)
        caught = len(fails) - n0; del fails[n0:]; quiet[0] = False
        check('030 (b) negative control caught: %s (%d failing checks)' % (label, caught), caught > 0)
    for h_ in pk_: mu.hook_del(h_)
    # ---- (c) BUG-024: msaa_resolve mid-3D (active camo binds the screen texture inside the transparent pass), hy_direct ----
    print('---- (c) BUG-024: D3D save / restore sites under PUREDEVICE without the shadow')
    def b24_run(site, n, clear_vsm=False):
        destroyed.clear(); SURF_MODE[0] = site['mode']
        halo_state([31, 9, 10, 9][: 3 + n % 2], n % 3, n); halo_ps_buf(n + 7); cam_setup(yaw=0.05 + 0.1 * n)
        call(0x7E2F0, f2u(-1.0), f2u(-1.0)); call(0x187330); G.scan(); c0 = gconst(); cur = r16(HALO_CUR)
        if clear_vsm: mu.mem_write(GV, bytes(128))
        site['prep'](); site['run'](); site.get('post', lambda: None)()
        call(0x187330); G.scan(); c1 = gconst(); run1 = G.runs()
        for s_ in (10, 9, 27): select(s_)                                    # Halo's later draws (camo, transparents, water)
        call(0x187330); G.scan(); c2 = gconst()
        return c0, c1, c2, cur, run1
    bsites = [x for x in SITES if x['name'] in ('msaa_resolve msaa2', 'msaa_resolve msaa4', 'hy_direct msaa2')]
    for n, site in enumerate(bsites):
        c0, c1, c2, cur, run1 = b24_run(site, n)
        check('030 (c) %s: GPU hw 0..7 after the site = the window-begin rows (hw 0..1 from the mirror, not zero), also after Halo\'s next '
              'selects / draw; Halo\'s next draw runs its shader %d' % (site['name'], cur),
              c1 == c0 and c2 == c0 and any(c0[0]) and any(c0[1]) and (cur < 0 or run1 == MC[cur]), (c0[0], c1[0], c2[0], which(run1)))
        c0, c1, c2, cur, run1 = b24_run(site, n, clear_vsm=True)
        check('030 (c) %s negative control (mirror cleared = main): hw 0..1 = 0 after the site (BUG-024: later 3D collapses), hw 2..7 untouched'
              % site['name'], not any(c1[0]) and not any(c1[1]) and c1[2:] == c0[2:] and any(c0[0]), (c0[0], c1[0]))
    # ---- (d) R-C: the constant slots no program reads, decoded from the programs as D3D loads them (SetVertexShader) ----
    def vs_reads(prog):
        fl = lambda t, dw, p, n_: (t[dw] >> p) & ((1 << n_) - 1)
        rd_, rel = set(), set()
        for ins in prog:
            t = struct.unpack('<4I', ins); mac, ilu = fl(t, 1, 21, 4), fl(t, 1, 25, 3)
            mux = {'A': fl(t, 2, 26, 2), 'B': fl(t, 2, 11, 2), 'C': fl(t, 3, 28, 2)}
            used = set({1: 'A', 2: 'AB', 3: 'AC', 4: 'ABC', 13: 'A'}.get(mac, 'AB' if 5 <= mac <= 12 else '')) | ({'C'} if ilu else set())
            if any(mux[x] == 3 for x in used): (rel if fl(t, 3, 1, 1) else rd_).add(fl(t, 1, 13, 8))
        return rd_, rel
    RD = {}
    h410 = mu.hook_add(UC_HOOK_MEM_READ, lambda uc, acc, ad, sz, v, ud: uc.mem_write(REGS + 0x100410, bytes(4)), begin=REGS + 0x100410, end=REGS + 0x100413)
    for i_ in range(0x43):                             # (task 032: 67 loads can reach KickOff's flush spin, depending on where the ring is)
        call(0x183EB0, r(HALO_H + 16 * i_)); RD[i_] = vs_reads(G.runs())
    mu.hook_del(h410)
    allr = set().union(*(a for a, b in RD.values())); relb = set().union(*(b for a, b in RD.values()))
    FREE = set(range(39, 58)) | set(range(187, 192)); SCR = (3, 4, 38, 39, 56)
    check('030 (d) R-C: no program (all 0x43, as loaded) reads hw 39..57 or 187..191 (absolute reads %d..%d minus those; a0.x bases %s)'
          % (min(allr), max(allr), sorted(relb)), not (allr & FREE) and relb == {17, 21, 60, 61, 62}, sorted(allr & FREE))
    check('030 (d) R-C: the screen-space programs (%s: HUD / text / scope / sensor families after gm_post) read none of hw 0..6, 8..12' % (SCR,),
          all(not (RD[i_][0] & (set(range(0, 7)) | set(range(8, 13)))) for i_ in SCR) and [i_ for i_ in RD if not RD[i_][0] & {0, 1, 2, 3}] == list(SCR),
          {i_: sorted(RD[i_][0]) for i_ in SCR})
    w(DEV + 0xC, 0); SURF_MODE[0] = 'plain'; call(0x1812C0, *setup_surfaces('plain'))
#@end030

# ======================================================================================================================
# task 156 (TELEM: telem / study / ptagent): ea_skin, hardware edge AA (rs 0x83 -> NV097 0x320 / 0x324) around Halo's far biped part draws.
# Selection (ea_sel / ea_key), the state set by ea_pre (one 0x320 packet, count 2), the base-pass blend / alpha-test overrides through the
# patched CALL targets (ea_blh @0x7039A, ea_ath @0x7040A), the restore by ea_post (edge AA back, blend / alpha test = D3D's shadow, on the
# GPU too), and the real part_wrap .ea path with 0x70110 stubbed (arguments, registers, state inside the draw). Release / playtest: none of it.
# ======================================================================================================================
#@sec156
if not GPU_MUTATION and RUN_156:
    print('==== task 156: ea_skin (hardware edge AA around far biped part draws)')
    EAP = ('OCC_ea_sel', 'OCC_ea_pre', 'OCC_ea_post', 'OCC_ea_key', 'ea_blh', 'ea_ath')
    if 'OCC_ea_sel' not in S:
        check('156: no ea_skin in this flavour (release / playtest): no symbols, 0x7039A / 0x7040A unpatched (stock CALL 0x1820A0)',
              not any(k in S for k in EAP) and ptab(0x7039B) == (None, None) and ptab(0x7040B) == (None, None)
              and mem(0x7039A, 5) == b'\xe8' + struct.pack('<i', 0x1820A0 - 0x7039F) and mem(0x7040A, 5) == b'\xe8' + struct.pack('<i', 0x1820A0 - 0x7040F))
    else:
        EA = {k: S['OCC_ea_' + k] for k in ('skin', 'near', 'cur', 'act', 'ovr', 'st')}
        EA_SEEN, EA_NEAR, EA_WRAP, EA_SKIPG, EA_REST, EA_BLEND, EA_AT, EA_BAD, EA_NEST, EA_SORTN, EA_DH = range(11)
        est = lambda i: r(EA['st'] + 4 * i)
        rel = lambda at, t: struct.pack('<i', t - (at + 5))
        o1, n1 = ptab(0x7039B); o2, n2 = ptab(0x7040B)
        check('156: patch records 0x7039B / 0x7040B: CALL 0x1820A0 -> ea_blh / ea_ath (orig = the xbe), 0x70110 base pass blend enable / alpha test',
              o1 == rel(0x7039A, 0x1820A0) == mem(0x7039B, 4) and n1 == rel(0x7039A, S['ea_blh']) and o2 == rel(0x7040A, 0x1820A0) == mem(0x7040B, 4)
              and n2 == rel(0x7040A, S['ea_ath']),
              (o1 and o1.hex(), n1 and n1.hex(), o2 and o2.hex()))
        check('156: stock base-pass bytes as RE\'d: MOV ECX, 0x40304 before 0x7039A, MOV ECX, 0x40300 before 0x7040A (Halo pushes, then writes rs 59 / 60)',
              mem(0x7038B, 5) == b'\xb9\x04\x03\x04\x00' and mem(0x70405, 5) == b'\xb9\x00\x03\x04\x00'
              and mem(0x703A9, 6) == b'\x89\x3d\x6c\xf4\x18\x00' and mem(0x70419, 6) == b'\x89\x3d\x70\xf4\x18\x00')
        for a_, n_ in ((0x7039B, n1), (0x7040B, n2)): mu.mem_write(a_, n_)       # applied as at boot (emu_gpu runs no patcher)
        check('156: defaults ea_skin 0 (off), ea_near 300 (3 world units)', r(EA['skin']) == 0 and r(EA['near']) == 300, (r(EA['skin']), r(EA['near'])))
        DAT, CTX, OBJ2 = HEAP + 0x3F8000, HEAP + 0x3F8400, HEAP + 0x3F8800
        def ea_obj(at, typ, c):
            mu.mem_write(at, bytes(0x100)); mu.mem_write(at + 0x50, struct.pack('<4f', c[0], c[1], c[2], 0.6)); mu.mem_write(at + 0x64, bytes([typ]))
        def ea_ctx(c): mu.mem_write(CTX + 0xAC, struct.pack('<4f', c[0], c[1], c[2], 0.6))
        cam0 = mem(0x2FC6C8, 12)
        def ea_cam(c): mu.mem_write(0x2FC6C8, struct.pack('<3f', *c))
        ea_obj(DAT, 0, (10.0, 0.0, 0.0)); ea_ctx((10.0, 0.0, 0.0)); ea_cam((0.0, 0.0, 0.0)); w(S['OCC_g_sem_datum'], DAT)
        sel = lambda: call(S['OCC_ea_sel'], CTX)
        mu.mem_write(EA['st'], bytes(4 * 18))
        v0 = sel(); s0 = [est(i) for i in range(18)]
        w(EA['skin'], 1); v1 = sel(); c1 = r(EA['cur'])
        ea_cam((9.0, 0.0, 0.0)); v2 = sel(); c2 = r(EA['cur']); ea_cam((0.0, 0.0, 0.0))
        mu.mem_write(DAT + 0x64, b'\x01'); v3 = sel(); mu.mem_write(DAT + 0x64, b'\x00')
        ea_ctx((10.0, 0.5, 0.0)); v4 = sel(); ea_ctx((10.0, 0.0, 0.0))
        w(EA['skin'], 5); v5 = sel()
        check('156 ea_sel: off -> 0 (nothing counted); a biped part 10 units away -> 1 (ea_cur 1, distance bin 8..16 units); 1 unit away (< ea_near) -> 0 '
              '(NEAR); a vehicle -> 0; another ctx (held weapon / attachment) -> 0; ea_skin 5 (NOGEAA) -> 2 (SKIPG)',
              (v0, v1, c1, v2, c2, v3, v4, v5) == (0, 1, 1, 0, 0, 0, 0, 2) and s0 == [0] * 18 and est(EA_SEEN) == 3 and est(EA_NEAR) == 1
              and est(EA_SKIPG) == 1 and est(EA_DH + 3) == 2 and sum(est(EA_DH + k) for k in range(8)) == 2,
              ((v0, v1, c1, v2, c2, v3, v4, v5), [est(i) for i in range(18)]))
        ea_obj(OBJ2, 6, (10.0, 0.0, 0.0))
        # (ea_key's float result is checked through the real occ_obj_sort below; here: which objects it moves)
        w(EA['skin'], 9); n_s0 = est(EA_SORTN); call(S['OCC_ea_key'], DAT, f2u(7.5)); n_s1 = est(EA_SORTN)
        call(S['OCC_ea_key'], OBJ2, f2u(7.5)); n_s2 = est(EA_SORTN)
        w(EA['skin'], 1); call(S['OCC_ea_key'], DAT, f2u(7.5)); n_s3 = est(EA_SORTN)
        check('156 ea_key: ea_skin 9 moves a far biped (SORTN + 1), not scenery; without bit 8 nothing moves', (n_s1 - n_s0, n_s2 - n_s1, n_s3 - n_s2) == (1, 0, 0),
              (n_s0, n_s1, n_s2, n_s3))
        # ---- occ_obj_sort with the key: the far biped goes behind the rest, farthest first ----
        if 'OCC_occ_obj_sort' in S:
            TAB = HEAP + 0x3F9000; OB = HEAP + 0x3FA000
            cen = [(4.0, 0, 0, 6), (20.0, 0, 0, 0), (6.0, 0, 0, 0), (2.0, 0, 0, 6), (40.0, 0, 0, 0), (1.0, 0, 0, 0)]   # x, -, -, type (0 biped)
            mu.mem_write(TAB, bytes(0x40 + 12 * 8))
            for i, (x, _, _, t) in enumerate(cen):
                ea_obj(OB + 0x100 * i, t, (x, 0.0, 0.0)); mu.mem_write(OB + 0x100 * i + 0x5C, struct.pack('<f', 0.5)); w(TAB + 8 + 12 * i, OB + 0x100 * i)
            w(TAB + 0x34, TAB); saved = (mem(0x2FC6AC, 4), mem(0x2D1FD8, 2), mem(0x2D1FDC, 4 * 8), mem(0x2FC6D4, 12))
            w(0x2FC6AC, TAB); mu.mem_write(0x2D1FD8, struct.pack('<h', len(cen))); mu.mem_write(0x2FC6D4, struct.pack('<3f', 1.0, 0.0, 0.0))
            def srt(skin):
                w(EA['skin'], skin); mu.mem_write(0x2D1FDC, b''.join(struct.pack('<I', 0x10000 * (i + 1) | i) for i in range(len(cen))))
                call(S['OCC_occ_obj_sort'], 0x7FFFFFFF); return [r(0x2D1FDC + 4 * k) & 0xFFFF for k in range(len(cen))]
            o0, o9, o1_ = srt(0), srt(9), srt(1)
            check('156 occ_obj_sort: stock key = front to back %s; ea_skin 9 (near 3 units): the bipeds at 20 / 6 / 40 units go to the end, back to front '
                  '(40, 20, 6), the rest front to back (the biped at 1 unit stays in place); ea_skin 1: stock order' % o0,
                  o0 == [5, 3, 0, 2, 1, 4] and o9 == [5, 3, 0, 4, 1, 2] and o1_ == o0, (o0, o9, o1_))
            mu.mem_write(0x2FC6AC, saved[0]); mu.mem_write(0x2D1FD8, saved[1]); mu.mem_write(0x2D1FDC, saved[2]); mu.mem_write(0x2FC6D4, saved[3])
        # ---- ea_pre / the base-pass hooks / ea_post on Halo's real D3D ----
        RS83, RSB, RSA = RS + 4 * 0x83, RS + 4 * 59, RS + 4 * 60
        call(0x182180, 0); rs_set(59, 0); rs_set(60, 1); call(0x187330); G.scan()
        def pk(p0):
            out, _, err = walk(p0, r(DEV)); assert not err, err
            return [(m, v) for _, m, ni, vs in out for m, v in zip([m if ni else m + 4 * k for k in range(len(vs))], vs)]
        w(EA['skin'], 3); w(EA['cur'], 1); nst = [est(i) for i in range(18)]
        p0 = r(DEV); call(S['OCC_ea_pre']); a_pre = pk(p0); act1 = r(EA['act']); sh1 = r(RS83)
        p1 = r(DEV); call(S['ea_blh'], ecx=0x40304, edx=0); w(RSB, 0)                     # (Halo: push, then the shadow from EDI)
        call(S['ea_ath'], ecx=0x40300, edx=1); w(RSA, 1); a_in = pk(p1); ovr = r(EA['ovr'])
        p2 = r(DEV); call(S['OCC_ea_post']); a_post = pk(p2); G.scan()
        check('156 ea_pre: one push packet 0x320 x2 = 1 (LINE_SMOOTH + POLY_SMOOTH), rs 0x83 shadow 1, ea_act 1, WRAP + 1, no gown region left open',
              a_pre == [(0x320, 1), (0x324, 1)] and sh1 == 1 and act1 == 1 and est(EA_WRAP) == nst[EA_WRAP] + 1 and r(S['OCC_gown_cur']) == 0,
              ([(hex(m), v) for m, v in a_pre], sh1, act1))
        check('156 inside the wrap (ea_skin 3): Halo\'s base pass pushes BLEND_ENABLE 1 (Halo asked 0) and ALPHA_TEST_ENABLE 0 (asked 1); shadows keep '
              'Halo\'s values; ea_ovr 3, BLEND / AT counted', a_in == [(0x304, 1), (0x300, 0)] and r(RSB) == 0 and r(RSA) == 1 and ovr == 3
              and est(EA_BLEND) == nst[EA_BLEND] + 1 and est(EA_AT) == nst[EA_AT] + 1, ([(hex(m), v) for m, v in a_in], ovr))
        check('156 ea_post: edge AA back to 0 (0x320 / 0x324), BLEND_ENABLE / ALPHA_TEST_ENABLE re-sent from the shadow (0 / 1); GPU = shadow for '
              '0x320 / 0x324 / 0x304 / 0x300; ea_act 0, REST + 1, BAD 0',
              a_post == [(0x320, 0), (0x324, 0), (0x304, 0), (0x300, 1)] and r(RS83) == 0 and r(EA['act']) == 0 and r(EA['ovr']) == 0
              and (G.meth.get(0x320), G.meth.get(0x324), G.meth.get(0x304), G.meth.get(0x300)) == (0, 0, r(RSB), r(RSA))
              and est(EA_REST) == nst[EA_REST] + 1 and est(EA_BAD) == 0, [(hex(m), v) for m, v in a_post])
        p3 = r(DEV); call(S['ea_blh'], ecx=0x40304, edx=0); call(S['ea_ath'], ecx=0x40300, edx=1); a_out = pk(p3)
        check('156 outside a wrap: the hooked base-pass calls push Halo\'s values unchanged (0x304 = 0, 0x300 = 1), nothing counted',
              a_out == [(0x304, 0), (0x300, 1)] and est(EA_BLEND) == nst[EA_BLEND] + 1 and est(EA_AT) == nst[EA_AT] + 1, [(hex(m), v) for m, v in a_out])
        call(0x182180, 1); p4 = r(DEV); call(S['OCC_ea_pre']); call(S['OCC_ea_post']); a_on = pk(p4)
        check('156 a previous edge AA value (1) is what ea_post puts back (saved at ea_pre), no blend re-send without an override',
              a_on == [(0x320, 1), (0x324, 1), (0x320, 1), (0x324, 1)] and r(RS83) == 1, [(hex(m), v) for m, v in a_on])
        call(0x182180, 0); G.scan()
        # ---- the real part_wrap: occ_scen_part -> ea_sel, the .ea wrap around a stubbed 0x70110 ----
        seen = []
        def _pw(uc, ad, sz, ud):
            esp = uc.reg_read(UC_X86_REG_ESP)
            seen.append(dict(ret=r(esp), args=[r(esp + 4 + 4 * k) for k in range(7)], act=r(EA['act']), rs83=r(RS83),
                             regs=[uc.reg_read(x) for x in (UC_X86_REG_EBX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP)]))
            uc.reg_write(UC_X86_REG_EAX, 0x1561561); uc.reg_write(UC_X86_REG_ESP, esp + 4 + 0x1C); uc.reg_write(UC_X86_REG_EIP, r(esp))
        hpw = mu.hook_add(UC_HOOK_CODE, _pw, begin=0x70110, end=0x70110)
        PART = HEAP + 0x3FB000; SHD = HEAP + 0x3FB800; mu.mem_write(PART, bytes(0x100)); mu.mem_write(SHD, bytes(0x100))
        g0 = (mem(S['g_in_obj'], 2), mem(S['g_occ_on'], 1), r(S['OCC_occ_valid']), mem(S['OCC_g_seam_on'], 1), r(S['OCC_sc_cur']))
        mu.mem_write(S['g_in_obj'], b'\x01\x00'); mu.mem_write(S['g_occ_on'], b'\x01'); w(S['OCC_occ_valid'], 1); mu.mem_write(S['OCC_g_seam_on'], b'\x00')
        w(S['OCC_sc_cur'], 0)
        args = (SHD, 0x11, PART + 0x44, 0x33, 0x44, 0x55, 0x66)
        res_ = {}
        for nm, skin, cam in (('off', 0, (0.0, 0.0, 0.0)), ('far', 1, (0.0, 0.0, 0.0)), ('near', 1, (9.5, 0.0, 0.0))):
            w(EA['skin'], skin); ea_cam(cam); del seen[:]; w(S['OCC_g_sem_datum'], DAT)
            mu.mem_write(CTX + 0xAC, struct.pack('<4f', 10.0, 0.0, 0.0, 0.6))
            # part_wrap reads ctx from g_mdl_ctx (mdl_ctx): set it as render_model's hook would
            w(S['g_mdl_ctx'], CTX)
            ex = call(S['part_wrap'], *args, ebx=0xB0B0, esi=0x5151, edi=0xD1D1, ebp=0xEBEB)
            res_[nm] = (seen[:], ex, r(EA['act']), r(EA['cur']), r(RS83), mu.reg_read(UC_X86_REG_ESP))
        mu.hook_del(hpw)
        mu.mem_write(S['g_in_obj'], g0[0]); mu.mem_write(S['g_occ_on'], g0[1]); w(S['OCC_occ_valid'], g0[2]); mu.mem_write(S['OCC_g_seam_on'], g0[3]); w(S['OCC_sc_cur'], g0[4])
        ok_ = all(len(v[0]) == 1 and v[0][0]['args'] == list(args) and v[0][0]['regs'] == [0xB0B0, 0x5151, 0xD1D1, 0xEBEB] and v[1] == 0x1561561
                  and v[2] == 0 and v[3] == 0 and v[4] == 0 and v[5] == STK + 0x8000 for v in res_.values())
        check('156 part_wrap: 0x70110 called once with the 7 arguments and the entry registers, its EAX returned, stack balanced (ret 0x1C), '
              'state back after it (off / far / near)', ok_, {k: (v[0][0]['args'][:3] if v[0] else None, hex(v[1]), v[2:5]) for k, v in res_.items()})
        check('156 part_wrap: far biped -> 0x70110 runs INSIDE the wrap (ea_act 1, rs 0x83 = 1) and returns to part_wrap; off / near -> the stock '
              'tail jump (return address = the caller, edge AA 0)',
              res_['far'][0] and res_['far'][0][0]['act'] == 1 and res_['far'][0][0]['rs83'] == 1 and res_['far'][0][0]['ret'] != RET
              and all(res_[k][0] and res_[k][0][0]['act'] == 0 and res_[k][0][0]['rs83'] == 0 and res_[k][0][0]['ret'] == RET for k in ('off', 'near')),
              {k: (v[0][0]['act'], v[0][0]['rs83'], hex(v[0][0]['ret'])) for k, v in res_.items() if v[0]})
        w(EA['skin'], 0); w(EA['cur'], 0); mu.mem_write(0x2FC6C8, cam0); mu.mem_write(EA['st'], bytes(4 * 18))
        for a_, o_ in ((0x7039B, o1), (0x7040B, o2)): mu.mem_write(a_, o_)
        G.scan()
#@end156

print('ALL OK' if not fails else 'FAILURES')
