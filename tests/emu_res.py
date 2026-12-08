#!/usr/bin/env python3
"""Emulate resolution machinery. usage: emu_res.py build.xbe build.map [ref_v2.2.xbe ref_v2.2.map]
Without the historical reference, skip only the two v2.2 comparisons (reported explicitly).
"""
import sys, struct, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from unicorn import *; from unicorn.x86_const import *
import uc_native
from xbe_info import parse
# task 008: emulator-only addresses, defined here only (tools/build.py reads EMU_STUB and warns if a cave reaches it).
# Kernel / engine stubs go in EMU_STUB + 0xD000 .. + 0xFFFF, the return sentinel at EMU_RET: inside the 0x400000-0x4FFFFF
# block Emu maps, above the largest cave (image end 0x445000 = ORG + the largest CAVE_SIZES entry, task 029) and below the stack (0x500000-0x50FFFF).
# Stubs are code-hook addresses (never executed); a few legacy settings get a scratch byte at EMU_STUB + 0xFE00.
EMU_STUB = 0x4F0000
EMU_RET = EMU_STUB + 0xFFF0
VT_CPI = 2                  # BUG-013: virtual TSC cycles per executed instruction
class Syms(dict):
    """the build's symbols; a name that moved to C (the asm keeps an equ alias, or none) falls back to its OCC_<name> equate once the build's .syms is merged (#397, D-arch-118)"""
    def __missing__(s, k):
        if 'OCC_' + k in s: return s['OCC_' + k]
        raise KeyError(k)
    def __contains__(s, k): return dict.__contains__(s, k) or dict.__contains__(s, 'OCC_' + k)   # (`'fb_pool_alloc' in S` guards whole sections: a moved name must not silently skip them)
def load_syms(p):
    S = Syms()
    for line in open(p):
        q = line.split()
        if len(q) == 3:
            try: S[q[2]] = int(q[1], 16)
            except: pass
        elif len(q) == 2 and q[1].endswith('_SLOT0'):         # BUG-012: report slot constants (equ)
            try: S.setdefault(q[1], int(q[0], 16))
            except ValueError: pass
    # gov2b: triple buffering always on, one pool size -> these settings are gone; legacy prints below
    # write a scratch byte instead (TB is fixed, the pool is always FB_POOL_HUGE)
    for k in ('set_tbuf', 'g_fbpool_big', 'g_fbpool_huge', 'set_dyn_msaa', 'set_dyn_fps'): S.setdefault(k, EMU_STUB + 0xFE00)
    return S
class Emu:
    def __init__(s, xbe, mapf):
        D, H, secs = parse(xbe); s.S = load_syms(mapf)
        s.mu = mu = Uc(UC_ARCH_X86, UC_MODE_32)
        mu.mem_map(0, 0x400000); mu.mem_map(0x400000, 0x100000); mu.mem_map(0x500000, 0x10000); mu.mem_map(0x80000000, 0x1000000)
        mu.mem_write(0x10000, D[:0x1000])
        for x in secs: mu.mem_write(x['va'], D[x['ra']:x['ra'] + x['rs']])
        s.log = []
        s.vt_base = 0; s.vt_cpi = VT_CPI     # BUG-013: virtual TSC = vt_base + vt_cpi * (instructions executed so far)
        s.vt_c = {}                                       # addr -> is a 2-byte instruction there RDTSC (0F 31)? (cached; see mem_write)
        _mw = mu.mem_write
        def mem_write(a, d, *r):                          # a write over code drops the cached answers it can change
            if len(d) > 64: s.vt_c.clear()
            else:
                for x in range(a - 1, a + len(d)): s.vt_c.pop(x, None)
            return _mw(a, d, *r)
        mu.mem_write = mem_write                          # suites that patch code (emu_telem: RDTSC -> INT 0x80) just use mu.mem_write
        # task 046: hk runs in Python only where it acts (tests/uc_native.py: the instruction count and the address / byte
        # tests are done in C): a stub address (s.stubs, a dict the filter follows), a 2-byte RDTSC anywhere, or MOV from /
        # to CR0 / CLI / STI in the mod's first 64 KB. s.vt_n is the filter's instruction count (counted before hk runs).
        s.hkf = uc_native.code_filter(mu, s.hk, rules=[(0, 1 << 32, 2, b'\x0f\x31', None), (0x3B5000, 0x3C5000, 0, b'\x0f\x20', None),
                                                        (0x3B5000, 0x3C5000, 0, b'\x0f\x22', None), (0x3B5000, 0x3C5000, 0, b'\xfa', b'\xfe')])
        s.stubs = uc_native.WatchDict().bind(s.hkf)
    vt_n = property(lambda s: s.hkf.n, lambda s, v: setattr(s.hkf, 'n', v))
    def hk(s, uc, addr, size, ud):
        # BUG-013: RDTSC (0F 31) is deterministic: a virtual cycle counter advanced VT_CPI per executed instruction,
        # never host time, so timing-derived values (gov_frame telemetry cost, gocc/occ cycle meters) do not depend
        # on host load. A suite that wants its own clock adds a later code hook (it overrides EAX/EDX) or sets
        # E.vt_base. This hook runs for every instruction, so: size test first, then a per-address cache of the byte test
        # (mem_read per 2-byte instruction cost +26..160% suite time). The cache is invalidated by mu.mem_write (wrapped
        # above); code that rewrites code while it runs inside the emulator (apply_static_patches) never creates an
        # RDTSC, but a suite doing so can call E.vt_c.clear().
        if size == 2:
            r = s.vt_c.get(addr)
            if r is None: r = s.vt_c[addr] = uc.mem_read(addr, 2) == b'\x0f\x31'
            if r:
                t = s.vt_base + s.vt_cpi * s.vt_n
                uc.reg_write(UC_X86_REG_EAX, t & 0xffffffff); uc.reg_write(UC_X86_REG_EDX, (t >> 32) & 0xffffffff)
                uc.reg_write(UC_X86_REG_EIP, addr + 2); return
        if addr in s.stubs:
            name, nargs, fn = s.stubs[addr]
            sp = uc.reg_read(UC_X86_REG_ESP)
            args = struct.unpack('<%dI' % nargs, uc.mem_read(sp + 4, 4 * nargs)) if nargs else ()
            s.log.append((name, [hex(a) for a in args], hex(uc.reg_read(UC_X86_REG_ECX))))
            ret = fn(args) if fn else 0
            uc.reg_write(UC_X86_REG_EAX, ret or 0)
            r = struct.unpack('<I', uc.mem_read(sp, 4))[0]
            uc.reg_write(UC_X86_REG_ESP, sp + 4 + 4 * nargs); uc.reg_write(UC_X86_REG_EIP, r); return
        if 0x3B5000 <= addr < 0x3C5000:
            b = bytes(uc.mem_read(addr, 3))
            if b[:2] == b'\x0f\x20': uc.reg_write(UC_X86_REG_EAX, 0x8001003b); uc.reg_write(UC_X86_REG_EIP, addr + 3)
            elif b[:2] == b'\x0f\x22': uc.reg_write(UC_X86_REG_EIP, addr + 3)
            elif b[0] in (0xfa, 0xfb): uc.reg_write(UC_X86_REG_EIP, addr + 1)
    def w32(s, a, v): s.mu.mem_write(a, struct.pack('<I', v & 0xffffffff))
    def r32(s, a): return struct.unpack('<I', s.mu.mem_read(a, 4))[0]
    def kx(s, o, name, n, fn=None):                    # task 098: xboxkrnl export o -> a stub (the PE export table at 0x80010000 that
        s.w32(0x80010000 + 0x3C, 0x80); s.w32(0x80010000 + 0x80 + 0x78, 0x1000)   # kx_export parses; layout = fatx_sim's)
        s.w32(0x80011000 + 0x10, 1); s.w32(0x80011000 + 0x1C, 0x2000)
        a = 0x80040000 + o * 16; s.w32(0x80012000 + 4 * (o - 1), a - 0x80010000); s.stubs[a] = (name, n, fn)
    def call(s, fn, eax=None, args=(), ecx=None, edx=None):
        if ecx is not None: s.mu.reg_write(UC_X86_REG_ECX, ecx)
        if edx is not None: s.mu.reg_write(UC_X86_REG_EDX, edx)
        sp = 0x50F000
        for a in reversed(args): sp -= 4; s.w32(sp, a)
        sp -= 4; s.w32(sp, EMU_RET); s.mu.reg_write(UC_X86_REG_ESP, sp)
        if eax is not None: s.mu.reg_write(UC_X86_REG_EAX, eax)
        s.mu.emu_start(fn, EMU_RET, count=10_000_000)
    def mem(s, a, n): return bytes(s.mu.mem_read(a, n))

E = Emu(sys.argv[1], sys.argv[2]); S = E.S
import pf_ids; pf_ids.legacy(S, sys.argv[2])   # (S5b #350: the stats page's old cells are rows of the profiling module: g_gt_* / g_ovl_* ...)
R = Emu(sys.argv[3], sys.argv[4]) if len(sys.argv) >= 5 else None
E.call(S['apply_static_patches'])
if R: R.call(R.S['apply_static_patches'])
print('static mismatches', E.r32(S['static_patch_mismatches']))
E.call(S['res_boot_init'])
print('site mismatches (boot verify)', E.r32(S['g_res_site_mismatch']))
# ===== #606 / #55 O1: the culler's window / frame glue (occ_fhook, bsp_collect, occ_cull, occ_pub) through the real asm stubs + C, Halo's collection 0x542F0 and
# walk 0x54010 (a hand-written walker that calls the draw callback with seeded lists), KickOff 0x188180 and the ExAllocatePool slot 0x1D66A0 stubbed. The hash
# must be equal on main and on the branch, release and telem (the author runs both builds and posts the four hashes; no gate suite covers the culler).
def occ_glue_check():
    import hashlib, random
    rnd = random.Random(606); hh = hashlib.sha256(); trace = []
    LOG, VB, IBS, IB, DESC, SHD, PLS, POOL = 0x80500000, 0x80600000, 0x80630000, 0x80620000, 0x80640000, 0x80650000, 0x80700000, 0x80800000
    NV = 4096
    reg = lambda n: S[n]
    # the culler's state: camera + frustum (0x2FC6C8, 0x2FC7FC), the window words, the player count, the BSP lists
    f = lambda *v: b''.join(struct.pack('<f', x) for x in v)
    E.mu.mem_write(0x2FC6C8, f(0, 0, 0) + f(1, 0, 0) + f(0, 0, 1))
    E.mu.mem_write(0x2FC7FC, f(0, 0, 0) + f(100, -50, -28) + f(100, 50, -28) + f(100, 50, 28) + f(100, -50, 28))
    E.w32(0x2FAD20, PLS); E.w32(0x1F8C70, 1000)
    E.mu.mem_write(VB, b''.join(f(rnd.uniform(4, 90), rnd.uniform(-60, 60), rnd.uniform(-30, 30)) + bytes(20) for _ in range(NV)))   # stride 32
    E.mu.mem_write(IB, b''.join(struct.pack('<H', rnd.randrange(NV)) for _ in range(3 * 700)))
    E.w32(0x27FBB0, IBS); E.w32(IBS + 4, IB)
    for i, b in enumerate((0, 200, 400)): E.w32(0x27CBA8 + 12 * i, b)
    for t, st in ((3, 32), (7, 8)): E.mu.mem_write(0x1E0AB4 + 2 * t, struct.pack('<h', st))
    E.w32(VB + 0x20000 + 4, VB & 0x7FFFFFFF)                                    # the vertex buffer record: [+4] = the data without bit 31
    def desc(i, typ, vc, ptr):
        a = DESC + 0x40 * i; E.mu.mem_write(a, struct.pack('<h', typ)); E.w32(a + 4, vc); E.w32(a + 0x10, ptr); return a
    d_ok, d_big, d_bads, d_badt, d_noptr = desc(0, 3, NV, VB + 0x20000), desc(1, 3, 0x20000, VB + 0x20000), desc(2, 7, NV, VB + 0x20000), desc(3, 12, NV, VB + 0x20000), desc(4, 3, NV, 0)
    for i, fl in enumerate((0, 1, 0, 0)): E.w32(SHD + 0x40 * i + 0x28, fl)
    runs = [(SHD, 0x11, 0, 0, 40, d_ok), (SHD + 0x40, 0x22, 1, 0, 25, d_ok), (SHD, 0x33, -1 & 0xFFFFFFFF, 0, 9, d_ok), (SHD, 0x44, 0, 4, 0, d_ok),
            (SHD, 0x55, 2, 0, 300, d_big), (SHD, 0x66, 0, 0, 7, d_bads), (SHD, 0x77, 0, 0, 7, d_badt), (SHD, 0x88, 0, 0, 7, d_noptr), (SHD, 0x99, 0, 0, 7, 0)]
    # Halo's walk 0x54010 (stack: k, begin cb, draw cb, end cb, transparent cb; ret 0x14): logs ECX / EAX / k, calls begin, the draw cb per seeded run
    # (callee-saved registers loaded with sentinels, read back after each), end; the draw cb pops its 4 stack arguments (fastcall / stdcall)
    p32 = lambda v: struct.pack('<I', v & 0xFFFFFFFF)
    mov_r = lambda r, v: bytes([0xB8 + r]) + p32(v)
    st_r = lambda r, a: bytes([0x89, 0x05 | (r << 3)]) + p32(a)
    call_esp = lambda d: bytes([0xFF, 0x54, 0x24, d])
    c = b'\xFF\x05' + p32(LOG) + st_r(1, LOG + 4) + st_r(0, LOG + 8) + bytes([0x8B, 0x54, 0x24, 4]) + st_r(2, LOG + 12) + b'\x55\x57\x56\x53' + call_esp(24)   # (keeps the caller's EBP / EDI / ESI / EBX like Halo's walk)
    for i, (shd, lm, rid, first, count, ds) in enumerate(runs):
        c += mov_r(3, 0xB1B1B1B1) + mov_r(6, 0xE5E5E5E5) + mov_r(7, 0xD1D1D1D1) + mov_r(5, 0xB9B9B9B9)
        c += b''.join(b'\x68' + p32(v) for v in (ds, count, first, rid)) + mov_r(1, shd) + mov_r(2, lm) + call_esp(44)
        c += st_r(3, LOG + 0x20 + 0x10 * i) + st_r(6, LOG + 0x24 + 0x10 * i) + st_r(7, LOG + 0x28 + 0x10 * i) + st_r(5, LOG + 0x2C + 0x10 * i)
    c += call_esp(32) + b'\x5B\x5E\x5F\x5D\xC2\x14\x00'
    E.mu.mem_write(0x54010, c)
    state = {'bsp1': 1, 'pool': POOL, 'sizes': []}
    def collect(a): E.w32(0x2D2B80, state['bsp1']); E.w32(0x2D2B84, 0); E.w32(0x38BE10, 5); return 0
    def alloc(a):
        p = state['pool']; state['sizes'].append(a[0]); state['pool'] = (p + a[0] + 0xFF) & ~0xFF
        E.mu.mem_write(p, b'\xAA' * a[0]); return p
    E.stubs[0x542F0] = ('collect', 0, collect); E.stubs[0x188180] = ('KickOff', 0, None); E.stubs[EMU_STUB + 0x100] = ('ExAlloc', 1, alloc)
    E.w32(0x1D66A0, EMU_STUB + 0x100)
    for n in ('occ_zb', 'occ_log', 'occ_log_cap', 'occ_cbuf', 'occ_sctri', 'occ_rbc', 'occ_pcache', 'occ_rec', 'occ_log_n', 'occ_mism', 'g_oc_n', 'g_vis_late', 'g_vis_late_l', 'occ_valid'): E.w32(S[n], 0)
    for i in range(4): E.w32(S['g_oc_sum'] + 4 * i, 0)
    bsp_col = S['occ_bsp_collect'] if 'occ_bsp_collect' in S else S['bsp_collect']
    SENT = [(UC_X86_REG_EBX, 0xA1A1A1A1), (UC_X86_REG_ESI, 0xA2A2A2A2), (UC_X86_REG_EDI, 0xA3A3A3A3), (UC_X86_REG_EBP, 0xA4A4A4A4)]
    XS = [(UC_X86_REG_XMM0 + i, (0x0102030405060708 * (i + 1)) << 64 | (0x1112131415161718 + i)) for i in range(8)]
    def digest(*parts):
        for p in parts: hh.update(p if isinstance(p, bytes) else repr(p).encode())
    def snap(tag):
        zb = E.r32(S['occ_zb']); lg = E.r32(S['occ_log']); n = E.r32(S['occ_log_n']); pc = E.r32(S['occ_pcache'])
        digest(tag, [E.r32(S[k]) for k in ('occ_valid', 'g_occ_mm_l', 'occ_mism', 'occ_log_n', 'occ_log_cap', 'occ_rec_on', 'g_oc_n', 'g_vis_late', 'g_vis_late_l')],
               E.mem(S['g_occ_early'], 1), [E.r32(S['g_oc_sum'] + 4 * i) == [E.r32(S['pf_cull_us']) * E.r32(S['gov_tsc_us']), E.r32(S['ovf_c_bsp']), E.r32(S['ovf_c_scn']), E.r32(S['ovf_c_env'])][i] for i in range(4)],   # (the sums are TSC meters: their values depend on the instructions run, so the hash takes only "= the published value")
               [int(E.r32(S[k]) != 0) for k in ('occ_zb', 'occ_log', 'occ_cbuf', 'occ_sctri', 'occ_rbc', 'occ_pcache', 'occ_rec')],
               E.mem(zb, 72 * 1024) if zb else b'', E.mem(lg, 12 * min(n, 4096)) if lg and n else b'', E.mem(pc, 2048 * 40) if pc else b'', E.mem(IB, 6 * 700), E.mem(0x2D2B80, 8), state['sizes'])
    def hook(name, addr):
        for r, v in SENT: E.mu.reg_write(r, v)
        for r, v in XS: E.mu.reg_write(r, v)
        E.log.clear(); E.mu.mem_write(LOG, bytes(0x200))
        E.call(addr)
        got = [E.mu.reg_read(r) for r, v in SENT]
        assert got == [v for r, v in SENT], '%s clobbered a callee-saved register: %s' % (name, [hex(g) for g in got])
        assert [E.mu.reg_read(r) for r, v in XS] == [v for r, v in XS], '%s changed xmm0-7' % name
        assert E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000, '%s left ESP at %x' % (name, E.mu.reg_read(UC_X86_REG_ESP))
        lg = E.mem(LOG, 0x20 + 0x10 * len(runs))
        walked = struct.unpack('<I', lg[:4])[0]
        if walked: assert all(lg[0x20 + 0x10 * i:0x30 + 0x10 * i] == struct.pack('<4I', 0xB1B1B1B1, 0xE5E5E5E5, 0xD1D1D1D1, 0xB9B9B9B9) for i in range(len(runs))), 'the draw callback clobbered a callee-saved register'
        digest(name, [l[0] for l in E.log], lg[:16], lg[0x20:])
        snap(name)
        if os.environ.get('OCC_GLUE_TRACE'): print('   ', name, [l[0] for l in E.log], hh.copy().hexdigest()[:8])
        return walked
    wins = [  # (name, g_occ_on, mirror, window idx, players, bsp1 flag after Halo's collection, set_pstats)
        ('screen', 2, 0, 0, 1, 1, 0), ('split p2', 2, 0, 1, 2, 1, 0), ('present A', ),
        ('mirror', 2, 1, 0, 1, 1, 0), ('no bsp1', 2, 0, 0, 1, 0, 0), ('culler off', 0, 0, 0, 1, 1, 0), ('screen, mism, rec', 1, 0, 0, 1, 1, 1), ('present B', )]
    nwin = npres = 0; walks = []; valid = []
    for w in wins:
        if len(w) == 1:
            E.w32(S['g_vis_late'], 5 + 4 * npres); E.w32(S['occ_mism'], 3 * (1 - npres)); E.mu.mem_write(S['set_pstats'], bytes([npres]))
            hook(w[0] + ' occ_pub', S['occ_pub']); npres += 1; continue
        name, on, mir, idx, pl, bsp1, ps = w
        E.mu.mem_write(S['g_occ_on'], bytes([on])); E.mu.mem_write(0x2FC6C0, struct.pack('<HH', mir, idx)); E.w32(PLS + 0x24, pl)
        E.mu.mem_write(0x2FC6EC, bytes([mir])); E.mu.mem_write(S['set_pstats'], bytes([ps])); state['bsp1'] = bsp1; E.w32(0x2D2B80, 1)
        walks.append(hook(name + ' occ_fhook', S['occ_fhook'])); valid.append(E.r32(S['occ_valid']))
        hook(name + ' bsp_collect', bsp_col); hook(name + ' occ_cull', S['occ_cull']); nwin += 1
    for a in (0x542F0, 0x188180, EMU_STUB + 0x100): del E.stubs[a]
    print('  #606 culler glue: %d windows, %d presents, walks %s, occ_valid %s, pools %s' % (nwin, npres, walks, valid, state['sizes']))
    print('  #606 culler glue hash %s' % hh.hexdigest()[:32])
occ_glue_check()
if os.environ.get('OCC_GLUE_ONLY'): sys.exit(0)
# 1. boot (720P) memory == v2.2 static memory, except known new patch sites
known = set()
for a, n in [(0x7EF86, 4), (0x7FB7B, 4), (0x9C4C7, 1), (0x9E27B, 1), (0xC74E4, 1), (0xC7557, 1), (0xC8ED6, 1), (0x58DD5, 4), (0x20903C, 8), (0x208938, 4)]:
    known |= set(range(a, a + n))
if R:
    diffs = [a for a in range(0x11000, 0x3A6000) if a not in known and E.mem(a, 1) != R.mem(a, 1)]
    print('720P boot vs v2.2: unexpected diff bytes:', len(diffs), [hex(x) for x in diffs[:12]])
else: print('SKIP 720P boot vs v2.2: historical reference not supplied')
# site table walk helper
def sites():
    p = S['res_site_table']; out = []
    while True:
        a = E.r32(p)
        if a == 0: break
        k = E.mem(p + 4, 1)[0]; n = E.mem(p + 5, 1)[0]; out.append((a, k, n, E.mem(p + 6, n)))
        p += 6 + n + (n if k in (1, 16) else 0)
    return out
ST = sites(); print('sites:', len(ST))
stock = open(sys.argv[1].replace('v2.3-res1', 'v2.3-res1'), 'rb').read()
from xbe_info import parse as P
D0 = open('base/defaultHaloCE.xbe', 'rb').read(); _, _, secs0 = P('base/defaultHaloCE.xbe')
def stockbytes(a, n):
    for x in secs0:
        if x['va'] <= a < x['va'] + x['rs']: o = x['ra'] + a - x['va']; return D0[o:o + n]
def apply(mode):
    E.call(S['res_compute'], eax=mode)
    E.call(S['res_apply_sites'], eax=0)
apply(0)
bad = [hex(a) for a, k, n, o in ST if E.mem(a, n) != stockbytes(a, n)]
print('480P: sites == stock?', not bad, bad, ' g_hd=', E.mem(S['g_hd'], 1)[0])
apply(3)
if R:
    bad = [hex(a) for a, k, n, o in ST if k != 16 and E.mem(a, n) != R.mem(a, n)]
    print('720P: sites == v2.2 static values?', not bad, bad)
else: print('SKIP 720P sites vs v2.2: historical reference not supplied')
apply(4)
print('1080I values:')
for a, k, n, o in ST:
    v = E.mem(a, n)
    if n == 4 and k in (7, 8, 9, 10, 11, 12, 13, 14): print('   %06x k%-2d %.7g' % (a, k, struct.unpack('<f', v)[0]))
    elif n == 4: print('   %06x k%-2d 0x%08x' % (a, k, struct.unpack('<I', v)[0]))
    elif n == 2: print('   %06x k%-2d %d' % (a, k, struct.unpack('<H', v)[0]))
    else: print('   %06x k%-2d %s' % (a, k, v.hex()))
for nm in ['viewport_scaled', 'viewport_full', 'viewport_sniper', 'viewport_sniper_numbers']:
    print('  ', nm, struct.unpack('<4i', E.mem(S[nm], 16)))
print('   scale', struct.unpack('<f', E.mem(S['scale_factor'], 4))[0], 'xoff', struct.unpack('<f', E.mem(S['x_offset'], 4))[0])
# 2. full res_switch with D3D stubbed
apply(3); E.call(S['res_compute'], eax=3)
for k in range(16): E.w32(S['g_boot_pp'] + 4 * k, [1280, 720, 6, 0, 0, 1, 0, 0, 1, 0x2a, 0x51, 0, 0, 0, 0, 0][k])
# GPU idle: [dev] == [[dev+0x2304]+0x44]
E.w32(0x18F800 + 0x2304, 0x80100000); E.w32(0x80100044, 0x1234); E.w32(0x18F800, 0x1234)
BB, DS = 0x80200000, 0x80200100; E.w32(0x2E35A4, BB); E.w32(0x2E35A8, DS)
E.w32(BB + 4, 0x03000000); E.w32(DS + 4, 0x03800000)
for i, p in enumerate([0x80200200, 0x80200300, 0x80200400, 0x80200500]): E.w32([0x2E359C, 0x2E35A0, 0x2E35F0, 0x2E35F4][i], p)
E.w32(0x2E35AC, 0x80200600); E.w32(0x2E35B4, 0x80200700); E.w32(0x18F800 + 0x2198, 1)
def createtex(a): E.w32(a[6], 0x80300000); return 0
def getsurf(a): E.w32(a[2], 0x80300100); return 0
for addr, name, n, fn in [(0x181C30, 'EndVis', 1, None), (0x181C00, 'BeginVis', 0, None),      # (hy_gmark: gov8b GPU timestamp reports)
                          (0x188180, 'KickOff', 0, None), (0x1888F0, 'FreeFB', 0, None), (0x1889F0, 'InitFB', 1, None),
                          (0x1811E0, 'SurfHelp', 1, lambda a: 0x77), (0x18A018, 'SetVideoMode', 7, None), (0x1812C0, 'SetRT', 2, None),
                          (0x1830A0, 'Clear', 6, None), (0x1849D0, 'Release', 1, None), (0x180E60, 'CreateTex', 7, createtex),
                          (0x184B60, 'GetSurfLevel', 3, getsurf), (0x187F50, 'WaitStep', 0, None),
                          (0x18A1A0, 'IsFlipPending', 0, None), (0x181170, 'BlockVBlank', 0, None)]:
    E.stubs[addr] = (name, n, fn)
E.w32(S['g_res_pending'], 0)                                       # request 480P
E.call(S['present_hook'] if False else S['res_switch'], eax=0)
for l in E.log: print('   ', l)
print('  cur', E.r32(S['g_res_cur']), 'switches', E.r32(S['g_res_switches']), 'g_hd', E.mem(S['g_hd'], 1)[0])
print('  window', struct.unpack('<4H', E.mem(0x1F8C5C, 8)), 'title-safe y0,x0,y1,x1', struct.unpack('<4H', E.mem(0x1F8C64, 8)))
for nm, p in [('alias0', 0x80200200), ('alias1', 0x80200300), ('depth', 0x80200400), ('bbcopy', 0x80200500)]:
    print('  %-7s data=%08x size=%08x' % (nm, E.r32(p + 4), E.r32(p + 0x10)))
print('  quarter tex', hex(E.r32(0x2E35AC)), 'surf', hex(E.r32(0x2E35B4)))
bad = [hex(a) for a, k, n, o in ST if E.mem(a, n) != stockbytes(a, n)]
print('  sites stock after switch to 480P:', not bad)

# ===== v2.5: backbuffer scale via Present AA-copy path =====
if 'aa_copy_hook' in S:
    print('\n== v2.5 checks')
    pp_seen = []
    PPS = lambda i: pp_seen[-1][i] if pp_seen else -1      # (a switch to the same frame buffers makes no InitFB call)
    def initfb(a): pp_seen.append(struct.unpack('<13I', E.mem(a[0], 52))); return 0
    E.stubs[0x1889F0] = ('InitFB', 1, initfb)
    E.call(S['res_switch'], eax=3)                      # back to 720P (from 480P)
    E.log.clear(); pp_seen.clear()
    E.call(S['res_switch'], eax=2)                      # 480P WIDE
    print('  720->480W calls:', [l[0] for l in E.log])
    if pp_seen: print('  pp W,H,fmt,count,MS,..flags:', [hex(x) for x in pp_seen[-1][:5]], hex(PPS(10)))
    else: print('  no InitFB: 720P <-> 480P WIDE share the frame buffers (res_switch .halo path, no D3D reset)')
    print('  logical', E.r32(S['g_res_W']), E.r32(S['g_res_H']), 'ir', E.r32(S['g_ir']),
          'bbscale', struct.unpack('<2f', E.mem(S['g_bbscale_x'], 8)), 'pitchW', E.r32(S['g_res_pitchW']),
          'desc 7E7EB %08x' % E.r32(0x7E7EB))
    # aa copy hook: fake quad builder writes pos/tex like FUN_185100 at scale 1
    PB = 0x80400000
    def aaquad(a):
        p = a[0]
        vals = [0, 0, 0, 0, 5120, 0, 5120, 0, 0, 2880, 0, 2880]   # pos0 tex0 pos1 tex1 pos2 tex2 (4x oversize tri)
        for i, v in enumerate(vals): E.mu.mem_write(p + (0x18 + i) * 4, struct.pack('<f', v))
        return p + 0x26 * 4
    E.stubs[0x185100] = ('AAQuad', 4, aaquad)
    E.call(S['aa_copy_hook'], args=(PB, 1, 1, 0))
    print('  AA quad after hook (pos,tex):', [round(x, 2) for x in struct.unpack('<12f', E.mem(PB + 0x18 * 4, 48))])
    print('  hook return eax %x (expect %x)' % (E.mu.reg_read(UC_X86_REG_EAX), PB + 0x98))
    # MSAA 2x + triple buffering at 720P
    E.w32(S['g_req_msaa'], 1); E.mu.mem_write(S['set_tbuf'], b'\x01')
    E.log.clear(); pp_seen.clear(); E.call(S['res_switch'], eax=3)
    print('  720P+MSAA2x+TB: pp count,MS', PPS(3), hex(PPS(4)), 'pitchW', E.r32(S['g_res_pitchW']),
          'desc %08x' % E.r32(0x7E7EB))
    E.w32(S['g_req_msaa'], 0); E.mu.mem_write(S['set_tbuf'], b'\x00')
    # caps force: HDTV pack, 480p+720p enabled, 1080i disabled
    E.stubs[0x189F80] = ('GetCaps', 0, lambda a: E.r32(0x18F150) or 0xA0004)
    E.w32(0x18F150, 0xA0004)
    E.mu.mem_write(S['set_res_sp'], bytes([4])); E.mu.mem_write(0x2DEA24, b'\x00\x00')
    E.call(S['res_request_for_map'])
    print('  SP 1080I request -> pending', E.r32(S['g_res_pending']), 'caps cache %x' % E.r32(0x18F150), 'forced', E.r32(S['g_res_forced']))
    E.mu.mem_write(S['set_res_menu'], bytes([2])); E.mu.mem_write(0x2DEA24, b'\x02\x00'); E.call(S['res_request_for_map'])
    print('  UI map, MENU=480P WIDE -> pending', E.r32(S['g_res_pending']))
    E.mu.mem_write(S['set_res_mp'], bytes([0])); E.mu.mem_write(0x2DEA24, b'\x01\x00'); E.call(S['res_request_for_map'])
    print('  MP map, MP=480P -> pending', E.r32(S['g_res_pending']))

# ===== v2.6 =====
if 'fb_pool_alloc' in S:
    print('\n== v2.6 checks')
    # pool
    E.w32(S['g_fbpool_base'], 0x81000000); E.w32(S['g_fbpool_bump'], 0x81000000); E.w32(S['g_fbpool_end'], 0x81000000 + 0x1A00000); E.w32(S['g_fbpool_live'], 0)
    rets = []
    for sz in [7372800, 7372800, 11059200]:
        E.call(S['fb_pool_alloc'], args=(sz, 0, 0x7FFB000, 0x4000, 0x404)); rets.append(E.mu.reg_read(UC_X86_REG_EAX))
    print('  allocs', [hex(r) for r in rets], 'bump %x live %d' % (E.r32(S['g_fbpool_bump']), E.r32(S['g_fbpool_live'])))
    E.stubs[E.r32(S['ptr_MmAllocateContiguous']) or EMU_STUB + 0xFF00] = ('KernelAlloc', 5, lambda a: 0x82000000)
    KTHUNK0 = E.r32(0x1D6728)   # task 098: telem's fb pool allocates through fr_contig_alloc = the import slot 0x1D6728 (restored after the pool sections)
    E.w32(S['ptr_MmAllocateContiguous'], EMU_STUB + 0xFF00); E.w32(0x1D6728, EMU_STUB + 0xFF00); E.stubs[EMU_STUB + 0xFF00] = ('KernelAlloc', 5, lambda a: 0x82000000)
    E.call(S['fb_pool_alloc'], args=(8000000, 0, 0x7FFB000, 0x4000, 0x404))
    print('  over-size -> %x (kernel fallback), kernel count %d' % (E.mu.reg_read(UC_X86_REG_EAX), E.r32(S['g_fbpool_kernel'])))
    for r in rets: E.call(S['fb_pool_free'], args=(r,))
    print('  after frees: live %d bump reset %s' % (E.r32(S['g_fbpool_live']), E.r32(S['g_fbpool_bump']) == 0x81000000))
    # MSAA-only change at same mode triggers switch; constraints
    E.stubs[0x1889F0] = ('InitFB', 1, initfb)
    E.w32(S['g_req_msaa'], 0); E.call(S['res_switch'], eax=3)
    E.log.clear(); E.call(S['res_switch'], eax=3)
    print('  same mode, same MSAA -> calls:', [l[0] for l in E.log])
    E.w32(S['g_req_msaa'], 2); E.log.clear(); pp_seen.clear(); E.call(S['res_switch'], eax=3)
    print('  720P MSAA 4X request -> reset:', 'FreeFB' in [l[0] for l in E.log], 'MS %x (clamped to 2x)' % PPS(4))
    E.mu.mem_write(S['set_tbuf'], b'\x01'); pp_seen.clear(); E.call(S['res_switch'], eax=4)
    print('  1080I w/ MSAA4x+TB -> MS %x count %d' % (PPS(4), PPS(3)))
    E.mu.mem_write(S['set_tbuf'], b'\x00'); E.w32(S['g_req_msaa'], 0); E.mu.mem_write(S['set_filter'], b'\x01'); pp_seen.clear(); E.call(S['res_switch'], eax=2)
    print('  480W gaussian -> MS %x' % PPS(4))

# ===== v2.7b =====
if 'clear_front_buffers' in S:
    print('\n== v2.7b checks')
    pend = [1, 1, 0]
    E.stubs[0x18A1A0] = ('IsFlipPending', 0, lambda a: pend.pop(0) if pend else 0)
    E.w32(S['g_req_msaa'], 0); E.mu.mem_write(S['set_tbuf'], b'\x01'); E.log.clear(); pp_seen.clear()
    # front buffer with garbage -> must be zeroed after the reset
    E.w32(0x18F800 + 0x2168 + 4, 0x00700000); E.w32(0x18F800 + 0x2168 + 0x10, 0x4F2CF4FF); E.mu.mem_write(0x80700000, b'\xAB' * 64); E.mu.mem_write(0x80700000 + 5120 * 719, b'\xAB' * 64)
    def initfb2(a):
        pp_seen.append(struct.unpack('<13I', E.mem(a[0], 52))); return 0
    E.stubs[0x1889F0] = ('InitFB', 1, initfb2)
    E.call(S['res_switch'], eax=4); E.call(S['res_switch'], eax=3)
    names = [l[0] for l in E.log]
    print('  flip wait before FreeFB:', names[:names.index('FreeFB')].count('BlockVBlank'), 'vblanks; front zeroed (first+last row):', E.mem(0x80700000, 64) == b'\0' * 64 and E.mem(0x80700000 + 5120 * 719, 64) == b'\0' * 64)
    E.w32(0x18F800 + 0x2168 + 4, 0)
    E.w32(S['g_req_msaa'], 2); E.mu.mem_write(S['set_tbuf'], b'\x01'); pp_seen.clear()      # task 019: one pool size since gov2b (no g_fbpool_big loop)
    E.call(S['res_switch'], eax=2); E.call(S['res_switch'], eax=3)
    print('  720 4x+TB req -> MS %x count %d' % (PPS(4), PPS(3)))
    E.w32(S['g_req_msaa'], 1); pp_seen.clear(); E.call(S['res_switch'], eax=0); E.call(S['res_switch'], eax=3)
    print('  720 2x+TB -> MS %x count %d' % (PPS(4), PPS(3)))
    E.w32(S['g_force_plain'], 1); pp_seen.clear(); E.call(S['res_switch'], eax=3)
    print('  force_plain (loading) -> MS %x count %d' % (PPS(4), PPS(3)))
    E.w32(S['g_force_plain'], 0); E.w32(S['g_req_msaa'], 0); E.mu.mem_write(S['set_tbuf'], b'\x00')
    # pool init: big first, fallback
    sizes = []
    def kalloc(a): sizes.append(a[0]); return 0 if a[0] > 0x1A00000 and fail_big else 0x81000000
    E.w32(S['ptr_MmAllocateContiguous'], EMU_STUB + 0xFF00); E.w32(0x1D6728, EMU_STUB + 0xFF00); E.stubs[EMU_STUB + 0xFF00] = ('KernelAlloc', 5, kalloc)
    for fail_big in (False, True):
        sizes.clear(); E.call(S['fb_pool_init'])
        print('  fb_pool_init fail_big=%s -> tries %s big=%d size %x' % (fail_big, [hex(x) for x in sizes], E.r32(S['g_fbpool_big']), E.r32(S['g_fbpool_end']) - E.r32(S['g_fbpool_base'])))

# ===== v2.7c =====
if 'msaa_resolve' in S:
    print('\n== v2.7c checks')
    E.stubs[0x1889F0] = ('InitFB', 1, initfb2); E.stubs[0x18A1A0] = ('IsFlipPending', 0, None)
    E.w32(S['g_fbpool_base'], 0x80800000); E.w32(S['g_fbpool_bump'], 0x80800000); E.w32(S['g_fbpool_end'], 0x80800000 + 0x2380000); E.w32(S['g_fbpool_live'], 0)
    E.w32(S['g_fbpool_big'], 1); E.mu.mem_write(S['set_tbuf'], b'\x00'); E.mu.mem_write(S['set_filter'], b'\x00')
    # glyph inset per mode / msaa
    for mode, msidx in [(0, 0), (0, 1), (1, 0), (1, 1), (2, 0), (2, 1), (3, 0), (3, 1), (4, 0)]:
        E.w32(S['g_req_msaa'], msidx); E.call(S['res_compute'], eax=mode)
        u, v = struct.unpack('<2f', E.mem(S['g_uv_inset_u'], 8))
        print('  inset mode %d msaa %d (ms %04x): on=%d u=%.3f v=%.3f' % (mode, msidx, E.r32(S['g_res_ms']), E.r32(S['g_uv_inset_on']), u, v))
    # 1080 pitch from the real surface
    E.w32(0x18F800 + 0x2150 + 0x10, 0x9F43777F); E.w32(S['g_req_msaa'], 0); E.call(S['res_switch'], eax=4)
    print('  1080: pitchW from surface', E.r32(S['g_res_pitchW']), 'alias1 desc %08x' % E.r32(0x80200300 + 0x10), 'site 7E7EB %08x' % E.r32(0x7E7EB))
    # MSAA 4x at 720: resolve target from template front surface
    E.w32(0x18F800 + 0x2150 + 0x10, 0x9F59F9FF)                         # AA bb 2560x1440 pitch 10240
    E.w32(0x18F800 + 0x2168, 0x01050002); E.w32(0x18F800 + 0x2168 + 4, 0x00700000); E.w32(0x18F800 + 0x2168 + 0xC, 0x1122A); E.w32(0x18F800 + 0x2168 + 0x10, 0x4F2CF4FF)
    E.w32(S['g_req_msaa'], 2); E.log.clear(); E.call(S['res_switch'], eax=3)
    va = E.r32(S['g_resolve_va']); surf = struct.unpack('<6I', E.mem(S['g_resolve_surf'], 24))
    print('  720 4x: resolve va %x surf %s pitchW %d alias1 desc %08x pool bump %x' % (va, [hex(x) for x in surf], E.r32(S['g_res_pitchW']), E.r32(0x80200300 + 0x10), E.r32(S['g_fbpool_bump'])))
    E.call(S['sync_screen_alias'])
    print('  sync: alias0 data %x alias1 data %x' % (E.r32(0x80200200 + 4), E.r32(0x80200300 + 4)))
    # hook: case 0 -> resolve once per frame, regs preserved, falls into original
    calls = []
    for addr, nm, n in [(0x184E50, 'save', 1), (0x184D80, 'setup', 4), (0x188660, 'startpush', 1), (0x185100, 'quad', 4), (0x184FE0, 'restore', 1), (0x182800, 'tss', 3), (0x187330, 'flush', 0)]:
        E.stubs[addr] = (nm, n, (lambda nm: lambda a: (calls.append((nm, [hex(x) for x in a])), 0x80500000 if nm == 'startpush' else (0x80500098 if nm == 'quad' else 0))[1])(nm))
    orig_hits = []
    def at_orig(uc, addr, size, ud):
        sp = uc.reg_read(UC_X86_REG_ESP)
        orig_hits.append((hex(uc.reg_read(UC_X86_REG_ECX)), hex(uc.reg_read(UC_X86_REG_EAX)), [hex(x) for x in struct.unpack('<2I', uc.mem_read(sp, 8))]))
        uc.emu_stop()
    E.mu.hook_add(UC_HOOK_CODE, at_orig, begin=0x7E795, end=0x7E795)
    E.w32(0x18F198, 0x77)   # stage0 ALPHAARG1 before resolve
    E.w32(0x1F8C70, 100); E.mu.reg_write(UC_X86_REG_ECX, 0); E.mu.reg_write(UC_X86_REG_ESI, 0x1234)
    E.call(S['screen_tex_hook'], eax=0x55)
    E.call(S['screen_tex_hook'], eax=0x55)            # nothing drawn since -> no second resolve
    E.w32(0x18F800, 0x80600000); E.call(S['screen_tex_hook'], eax=0x55)   # something drawn -> resolve again
    for c in calls[:10]: print('   ', c)
    print('  reached original body (ecx, eax, [esp] = esi,ecx):', orig_hits[0])
    print('  resolves', E.r32(S['g_resolve_count']), '(expect 2: dedupe on unchanged push pointer), push ptr stored %x' % E.r32(0x18F800))
    E.mu.reg_write(UC_X86_REG_ECX, 3); calls.clear(); E.w32(0x1F8C70, 102); E.call(S['screen_tex_hook'], eax=0x55)
    print('  case 3 -> no resolve:', calls == [])
    # back to no MSAA: resolve freed, pool reset
    E.w32(0x18F800, 0x1234); E.w32(S['g_req_msaa'], 0); E.w32(0x18F800 + 0x2150 + 0x10, 0x4F2CF4FF); E.call(S['res_switch'], eax=3)
    print('  720 no MSAA: resolve va %x, live %d, alias data back to bb: %x' % (E.r32(S['g_resolve_va']), E.r32(S['g_fbpool_live']), (E.call(S['sync_screen_alias']), E.r32(0x80200200 + 4))[1]))

# ===== v2.7e =====
if 'g_force_reset' in S:
    print('\n== v2.7e checks')
    E.w32(0x18F800, 0x1234); E.w32(S['g_req_msaa'], 0); E.mu.mem_write(S['set_tbuf'], b'\x01')
    E.w32(S['g_force_reset'], 0); E.call(S['res_switch'], eax=1)   # ANA + TB
    E.w32(S['g_res_pending'], 0xffffffff); E.log.clear(); E.call(S['res_switch'], eax=4)
    n1 = [l[0] for l in E.log].count('FreeFB')
    print('  -> 1080I: resets %d, pending %d, force %d' % (n1, E.r32(S['g_res_pending']), E.r32(S['g_force_reset'])))
    E.w32(S['g_res_pending'], 0xffffffff); E.log.clear(); E.call(S['res_switch'], eax=4)
    print('  forced second: resets %d, pending %x, force %d' % ([l[0] for l in E.log].count('FreeFB'), E.r32(S['g_res_pending']), E.r32(S['g_force_reset'])))
    E.log.clear(); E.call(S['res_switch'], eax=4)
    print('  third (same mode): resets', [l[0] for l in E.log].count('FreeFB'))
    # pool top reclaim
    E.w32(S['g_fbpool_base'], 0x80800000); E.w32(S['g_fbpool_bump'], 0x80900000); E.w32(S['g_fbpool_end'], 0x80800000 + 0x2380000); E.w32(S['g_fbpool_live'], 3)
    E.call(S['fb_pool_alloc'], args=(0x7E9000, 0, 0x3FFB000, 0x4000, 0x404)); t = E.mu.reg_read(UC_X86_REG_EAX)
    E.call(S['fb_pool_free'], args=(t,))
    print('  temp alloc %x freed -> bump back %s, live %d' % (t, E.r32(S['g_fbpool_bump']) == 0x80900000, E.r32(S['g_fbpool_live'])))

# ===== v2.7h hybrid =====
if 'hybrid_begin' in S:
    print('\n== v2.7h hybrid (480P WIDE: 3D 854x480, HUD/UI 720p)')
    E.w32(0x18F800, 0x1234); E.w32(S['g_req_msaa'], 0); E.mu.mem_write(S['set_tbuf'], b'\x00'); E.mu.mem_write(S['set_filter'], b'\x00')
    E.w32(0x18F800 + 0x2168 + 4, 0x00700000); E.w32(0x18F800 + 0x2168 + 0x10, 0x4F2CF4FF); E.w32(0x18F800 + 0x2150 + 0x10, 0x4F2CF4FF)
    E.w32(S['g_fbpool_base'], 0x80800000); E.w32(S['g_fbpool_bump'], 0x80800000); E.w32(S['g_fbpool_live'], 0)
    E.call(S['res_switch'], eax=2)
    print('  temp va %x surf size %08x pitch %d' % (E.r32(S['g_hy_va']), E.r32(S['g_hy_surf'] + 0x10), E.r32(S['g_hy_pitch'])))
    assert (E.r32(S['g_hy_va']), E.r32(S['g_hy_surf'] + 0x10), E.r32(S['g_hy_pitch'])) == (0x80800000, 0x4F1DF355, 5120), 'the temp: pool block, Size = pitch 5120 (the front surface\'s), 854x480'
    E.mu.mem_write(0x2FC6F4, struct.pack('<4H', 0, 0, 480, 854))       # bounds: y0 x0 | y1 x1
    E.mu.mem_write(0x2FEBBC, struct.pack('<8H', 0, 0, 480, 854, 36, 32, 444, 822))
    PI = 0x80C00000; E.w32(0x2FAD20, PI); E.mu.mem_write(PI + 0x24, struct.pack('<H', 1))
    calls = []
    def quad(a):
        calls.append(('quad', a[1], a[2])); p = a[0]
        for i, v in enumerate([0, 0, 0, 0, 2560, 0, 2560, 0, 0, 1440, 0, 1440]): E.mu.mem_write(p + (0x18 + i) * 4, struct.pack('<f', v))
        return p + 0x26 * 4
    for addr, nm, n, fn in [(0x184E50, 'save', 1, None), (0x184D80, 'setup', 4, lambda a: calls.append(('setup', hex(a[1]), hex(a[2]), a[3])) or 0),
                            (0x188660, 'startpush', 1, lambda a: 0x80500000), (0x185100, 'quad', 4, quad), (0x184FE0, 'restore', 1, None),
                            (0x1817F0, 'SetViewport', 1, lambda a: calls.append(('vp', struct.unpack('<4i', E.mem(a[0], 16)))) or 0)]:
        E.stubs[addr] = (nm, n, fn)
    E.call(S['hybrid_begin'])
    for c in calls: print('   ', c)
    assert [c[0] for c in calls] == ['setup', 'quad', 'setup', 'quad', 'vp'] and calls[-1][1] == (0, 0, 1280, 720) and calls[0][3] == calls[2][3] == 2, 'pass 1 (back buffer -> temp), pass 2 (temp -> back buffer), then the 720p viewport: %s' % calls
    assert calls[0][1] == calls[2][2] and calls[0][2] == calls[2][1], 'pass 2 reads what pass 1 wrote (src / dst swap)'
    print('  pass2 texcoords:', [round(x, 1) for x in struct.unpack('<12f', E.mem(0x80500000 + 0x18 * 4, 48))[2::4]], [round(x, 1) for x in struct.unpack('<12f', E.mem(0x80500000 + 0x18 * 4, 48))[3::4]])
    tcs = struct.unpack('<12f', E.mem(0x80500000 + 0x18 * 4, 48)); assert [round(x, 1) for x in tcs[2::4]] == [0.0, 1708.0, 0.0] and [round(x, 1) for x in tcs[3::4]] == [0.0, 0.0, 960.0], 'pass 2 samples the 854x480 region over the 2560x1440 quad'
    print('  bounds', struct.unpack('<4H', E.mem(0x2FC6F4, 8)), 'window/safe', struct.unpack('<8H', E.mem(0x2FEBBC, 16)))
    assert struct.unpack('<4H', E.mem(0x2FC6F4, 8)) == (0, 0, 720, 1280) and struct.unpack('<8H', E.mem(0x2FEBBC, 16)) == (0, 0, 720, 1280, 54, 47, 666, 1232), 'the UI state scaled to 720p'
    print('  hook vars: W,H', E.r32(S['g_res_W']), E.r32(S['g_res_H']), 'scale %.2f xoff %.0f ir %d active %d' % (struct.unpack('<f', E.mem(S['scale_factor'], 4))[0], struct.unpack('<f', E.mem(S['x_offset'], 4))[0], E.r32(S['g_ir']), E.r32(S['g_hy_active'])))
    assert (E.r32(S['g_res_W']), E.r32(S['g_res_H']), E.r32(S['g_ir']), E.r32(S['g_hy_active'])) == (1280, 720, 0, 1) and abs(struct.unpack('<f', E.mem(S['scale_factor'], 4))[0] - 1.5) < 1e-6 and struct.unpack('<f', E.mem(S['x_offset'], 4))[0] == 160.0, 'the 720p hook variables'
    calls.clear(); E.call(S['hybrid_begin']); assert calls == [], 'second call in the same frame does no work'; print('  second call same frame -> no work: True')
    E.call(S['hybrid_end'])
    print('  after present: bounds', struct.unpack('<4H', E.mem(0x2FC6F4, 8)), 'window', struct.unpack('<8H', E.mem(0x2FEBBC, 16)), 'W', E.r32(S['g_res_W']), 'ir', E.r32(S['g_ir']), 'bbscale %.3f' % struct.unpack('<f', E.mem(S['g_bbscale_x'], 4))[0])
    assert struct.unpack('<4H', E.mem(0x2FC6F4, 8)) == (0, 0, 480, 854) and struct.unpack('<8H', E.mem(0x2FEBBC, 16)) == (0, 0, 480, 854, 36, 32, 444, 822) and (E.r32(S['g_res_W']), E.r32(S['g_ir'])) == (854, 1) and abs(struct.unpack('<f', E.mem(S['g_bbscale_x'], 4))[0] - 0.667) < 1e-3, 'hybrid_end puts the 854x480 state back'

# ===== v2.7j hybrid + MSAA =====
print('\n== v2.7j hybrid with 2x MSAA')
E.w32(S['g_req_msaa'], 1); E.w32(0x18F800, 0x1234); E.w32(S['g_force_reset'], 0)
E.w32(0x18F800 + 0x2150 + 0x10, 0x9F2CF9FF)
E.call(S['res_switch'], eax=2)
print('  480W 2x: pp ms %x  hy temp %x  resolve %x' % (E.r32(S['g_pp'] + 0x10), E.r32(S['g_hy_va']), E.r32(S['g_resolve_va'])))
assert (E.r32(S['g_pp'] + 0x10), E.r32(S['g_hy_va']), E.r32(S['g_resolve_va'])) == (0x1021, 0, 0x80800000), '480W 2x: the resolve surface is the temp, no pool temp'
E.mu.mem_write(0x2FC6F4, struct.pack('<4H', 0, 0, 480, 854)); E.mu.mem_write(0x2FEBBC, struct.pack('<8H', 0, 0, 480, 854, 36, 32, 444, 822))
calls.clear(); E.w32(S['g_hy_active'], 0); E.call(S['hybrid_begin'])
print('  calls:', calls[:4])
assert [c[0] for c in calls[:4]] == ['setup', 'quad', 'setup', 'quad'] and calls[1][1:] == (2, 1) and calls[3][1:] == (1, 1), '2x: pass 1 is the 2x1 AA copy, pass 2 the 1x1 stretch'
v = struct.unpack('<12f', E.mem(0x80500000 + 0x18 * 4, 48))
print('  pass2 verts (x,y,u,v):', [tuple(round(x, 1) for x in v[i:i+4]) for i in range(0, 12, 4)])
assert [tuple(round(x, 1) for x in v[i:i+4]) for i in range(0, 12, 4)] == [(0.0, 0.0, 0.0, 0.0), (2560.0, 0.0, 1708.0, 0.0), (0.0, 1440.0, 0.0, 960.0)], '2x pass 2 vertices'
E.call(S['hybrid_end'])

# ===== v2.7l =====
print('\n== v2.7l 480W 4x, resolve rect, ANA UI state')
E.w32(S['g_req_msaa'], 2); E.w32(S['g_fbpool_big'], 1); E.w32(0x18F800, 0x1234); E.w32(S['g_force_reset'], 0)
E.w32(0x18F800 + 0x2150 + 0x10, 0x9F59F9FF)
E.call(S['res_switch'], eax=2)
print('  480W 4x: pp ms %x  hy temp %x  resolve %x' % (E.r32(S['g_pp'] + 0x10), E.r32(S['g_hy_va']), E.r32(S['g_resolve_va'])))
assert (E.r32(S['g_pp'] + 0x10), E.r32(S['g_hy_va']), E.r32(S['g_resolve_va'])) == (0x1022, 0, 0x80800000), '480W 4x: resolve surface is the temp'
E.mu.mem_write(0x2FC6F4, struct.pack('<4H', 0, 0, 480, 854)); E.mu.mem_write(0x2FEBBC, struct.pack('<8H', 0, 0, 480, 854, 36, 32, 444, 822))
rects = []
def quad2(a):
    rects.append((a[1], a[2], struct.unpack('<4i', E.mem(a[3], 16)) if a[3] else None)); return quad(a)
E.stubs[0x185100] = ('quad', 4, quad2)
calls.clear(); E.w32(S['g_hy_active'], 0); E.call(S['hybrid_begin'])
print('  hybrid frames %d, quads (sx,sy,rect):' % E.r32(S['g_hy_count']), rects)
assert rects == [(2, 2, (0, 0, 854, 480)), (1, 1, None)], '4x: pass 1 = the 2x2 AA copy of the 854x480 rect, pass 2 the 1x1 stretch: %s' % rects
E.call(S['hybrid_end'])
E.stubs[0x182800] = ('tss', 3, None); E.stubs[0x187330] = ('flush', 0, None)
rects.clear(); E.w32(0x18F800, 0x80600000); E.w32(S['g_resolve_push'], 0); E.call(S['msaa_resolve'])
print('  480W resolve rect:', rects)
assert rects == [(2, 2, (0, 0, 854, 480))], '480W resolve rect'
# ANA
E.w32(S['g_req_msaa'], 0); E.w32(0x18F800, 0x1234); E.w32(0x18F800 + 0x2150 + 0x10, 0x1DF27F)
E.call(S['res_switch'], eax=1)
E.mu.mem_write(0x2FC6F4, struct.pack('<4H', 0, 0, 480, 640)); E.mu.mem_write(0x2FEBBC, struct.pack('<8H', 0, 0, 480, 640, 24, 32, 456, 608))
calls.clear(); rects.clear(); E.w32(S['g_hy_active'], 0); E.call(S['hybrid_begin'])
vp = lambda n: struct.unpack('<4i', E.mem(S[n], 16))
print('  ANA: copies %s  bounds %s window/safe %s' % (rects, struct.unpack('<4H', E.mem(0x2FC6F4, 8)), struct.unpack('<8H', E.mem(0x2FEBBC, 16))))
assert rects == [] and struct.unpack('<4H', E.mem(0x2FC6F4, 8)) == (0, 0, 480, 854) and struct.unpack('<8H', E.mem(0x2FEBBC, 16)) == (0, 0, 480, 854, 24, 42, 456, 811), 'ANA: no copy, bounds / window rescaled 640 -> 854'
print('  ANA UI: W %d UIw %d xoff %d ana %d vp_on %d  vp full %s scaled %s sniper %s' % (E.r32(S['g_res_W']), E.r32(S['g_res_UIw']), E.r32(S['g_res_xoff']), E.r32(S['g_ana']), E.r32(S['g_vp_on']), vp('viewport_full'), vp('viewport_scaled'), vp('viewport_sniper')))
assert (E.r32(S['g_res_W']), E.r32(S['g_res_UIw']), E.r32(S['g_res_xoff']), E.r32(S['g_ana']), E.r32(S['g_vp_on'])) == (854, 640, 107, 0, 1) and (vp('viewport_full'), vp('viewport_scaled'), vp('viewport_sniper')) == ((0, 0, 640, 480), (80, 0, 480, 480), (68, 0, 480, 480)), 'ANA UI state and viewports'
print('   calls', calls)
# vp hook: Halo case-0 viewport from bounds (0,0,854,480) -> physical
VP = 0x80C10000; E.mu.mem_write(VP, struct.pack('<4i2f', 0, 0, 854, 480, 0, 1)); calls.clear()
E.mu.mem_write(VP + 0x100, struct.pack('<4i2f', 107, 10, 640, 400, 0, 1))
for v in (VP, VP + 0x100):
    E.call(S['vp_halo_hook'], args=[v]); calls.append(('esp ok', E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000))
print('   vp hook ->', calls)
assert calls == [('vp', (0, 0, 640, 480)), ('esp ok', True), ('vp', (80, 10, 480, 400)), ('esp ok', True)], 'vp_halo_hook maps x * 640 / 854'
E.call(S['hybrid_end'])
print('  after present: W %d ana %d vp_on %d vp full %s bounds %s' % (E.r32(S['g_res_W']), E.r32(S['g_ana']), E.r32(S['g_vp_on']), vp('viewport_full'), struct.unpack('<4H', E.mem(0x2FC6F4, 8))))
assert (E.r32(S['g_res_W']), E.r32(S['g_ana']), E.r32(S['g_vp_on']), vp('viewport_full'), struct.unpack('<4H', E.mem(0x2FC6F4, 8))) == (640, 1, 0, (0, 0, 640, 480), (0, 0, 480, 640)), 'ANA hybrid_end'

# ===== #408 hybrid UI state in the map-load states (loading screen, no temp, first game frame) =====
# main (asm) and the branch (C) must agree on every one of these: the same stub calls, the same 2D state afterwards, the same registers.
print('\n== #408 hybrid_begin / cine_overlay_hook / hud_draw_hook / hybrid_end in the map-load states')
def hy_ctx(mode, msaa, players, temp, ir, low24=0):
    E.w32(S['g_req_msaa'], msaa); E.w32(0x18F800, 0x1234); E.w32(S['g_force_reset'], 0); E.w32(S['g_fbpool_big'], 1 if msaa == 2 else 0)
    E.w32(0x18F800 + 0x2150 + 0x10, {0: 0x4F2CF4FF, 1: 0x9F2CF9FF, 2: 0x9F59F9FF}[msaa])
    E.call(S['res_switch'], eax=mode)
    if not temp: E.call(S['hybrid_free'])
    E.w32(S['g_ir'], ir); E.w32(S['g_hy_active'], 0)
    E.mu.mem_write(0x24, struct.pack('<H', low24))     # what main's `mov eax,[0x2FAD20] / cmp word [eax+0x24],2` reads when the players block is not there yet
    if players is None: E.w32(0x2FAD20, 0)
    else: E.w32(0x2FAD20, 0x80C00000); E.mu.mem_write(0x80C00000 + 0x24, struct.pack('<H', players))
    h = 480 if mode in (1, 2) else 720
    E.mu.mem_write(0x2FC6F4, struct.pack('<4H', 0, 0, h, 854 if mode != 1 else 640))
    E.mu.mem_write(0x2FEBBC, struct.pack('<8H', 0, 0, h, 854 if mode != 1 else 640, 36, 32, 444, 822))
E.stubs[0xE3330] = ('hud_draw', 0, None); E.stubs[0x11A3A0] = ('cine_draw', 0, None)
E.stubs[0x1817F0] = ('SetViewport', 1, lambda a: calls.append(('vp', struct.unpack('<4i', E.mem(a[0], 16)))) or 0)
def hy_state(tag, fn, **kw):
    calls.clear(); rects.clear(); E.log.clear()
    sent = {UC_X86_REG_EBX: 0xB1B1B1B1, UC_X86_REG_ESI: 0x51515151, UC_X86_REG_EDI: 0xD1D1D1D1, UC_X86_REG_EBP: 0xB9B9B9B9, UC_X86_REG_ECX: 0xC1C1C1C1, UC_X86_REG_EDX: 0xD2D2D2D2}
    for r, v in sent.items(): E.mu.reg_write(r, v)
    E.call(S[fn], **kw)
    bad = [hex(r) for r, v in sent.items() if E.mu.reg_read(r) != v]
    assert not bad and E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000, '%s: registers clobbered %s / esp unbalanced' % (tag, bad)
    g = lambda n: E.r32(S[n]) if n in S else -1
    print('  %-34s clobbered %s esp %s | active %d ran %d count %d ir %d W %d H %d resolve_push %x | bounds %s win/safe %s' % (
        tag, bad, E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000, g('g_hy_active'), g('g_hy_ran'), g('g_hy_count'), g('g_ir'), g('g_res_W'), g('g_res_H'), g('g_resolve_push'),
        struct.unpack('<4H', E.mem(0x2FC6F4, 8)), struct.unpack('<8H', E.mem(0x2FEBBC, 16))))
    print('      stub calls %s' % ([l[0] for l in E.log],), 'vp/quad calls', [c if c[0] == 'vp' else c[:1] + tuple(x for x in c[1:] if not isinstance(x, str)) for c in calls[:6]], 'rects', rects[:4])
for mode, msaa in ((2, 0), (6, 0), (2, 1), (1, 0)):
    for name, players, temp, ir, low24 in (('loading, players NULL', None, True, 1, 0), ('loading, players NULL, no temp', None, False, 1, 0),
                                           ('loading, players NULL, word at 0x24 = 2', None, True, 1, 2), ('loading, players NULL, word at 0x24 = 0xFFFF', None, True, 1, 0xFFFF),
                                           ('no temp, ir on', 1, False, 1, 0), ('no temp, ir off', 1, False, 0, 0), ('first game frame', 1, True, 1, 0), ('split screen', 2, True, 1, 0)):
        print(' mode %d msaa %d: %s' % (mode, msaa, name))
        for fn, kw in (('hybrid_begin', {}), ('cine_overlay_hook', {}), ('hud_draw_hook', {})):
            hy_ctx(mode, msaa, players, temp, ir, low24)
            hy_state(fn, fn, **kw)
            if fn == 'cine_overlay_hook':
                hy_state('cine_overlay_hook (2nd, rescale)', fn)
            hy_state('hybrid_end', 'hybrid_end')
            hy_state('hybrid_end (idle)', 'hybrid_end')

# the same states as checks (the loop above only prints, for the main-vs-branch diff): the values main's asm gives
def hy_run(fn, mode, players, low24, df=False):
    hy_ctx(mode, 0, players, True, 1, low24)
    cnt0 = E.r32(S['g_hy_count']); gm = []
    h = E.mu.hook_add(UC_HOOK_CODE, lambda uc, a, sz, ud: gm.append(a), begin=S['hy_gmark'], end=S['hy_gmark'])
    if df: E.mu.reg_write(UC_X86_REG_EFLAGS, E.mu.reg_read(UC_X86_REG_EFLAGS) | 0x400)     # DF set by the caller: the stub's cld must clear it
    hy_state('check ' + fn, fn)
    E.mu.hook_del(h)
    return E.r32(S['g_hy_active']), E.r32(S['g_hy_count']) - cnt0, len(gm)
B720 = (0, 0, 720, 1280); W720 = (0, 0, 720, 1280, 54, 47, 666, 1232)
for fn in ('hybrid_begin', 'cine_overlay_hook', 'hud_draw_hook'):
    a, dc, _ = hy_run(fn, 2, None, 2); assert (a, dc) == (0, 0), fn + ': word 0x24 = 2 must not start the UI state'
    assert [l[0] for l in E.log] in ([], ['cine_draw'], ['hud_draw']), fn + ': no stub call but the hooked draw: %s' % [l[0] for l in E.log]
    a, dc, _ = hy_run(fn, 2, None, 0)
    assert (a, dc) == (1, 1), fn + ': players NULL + word 0: UI state on, count + 1'
    assert struct.unpack('<4H', E.mem(0x2FC6F4, 8)) == B720 and struct.unpack('<8H', E.mem(0x2FEBBC, 16)) == W720, fn + ': 720P bounds / window / safe rect'
    a, dc, _ = hy_run(fn, 2, None, 0, df=True); assert (a, dc) == (1, 1) and struct.unpack('<4H', E.mem(0x2FC6F4, 8)) == B720, fn + ': DF set by the caller'
    a, dc, _ = hy_run(fn, 2, 2, 0)
    assert (a, dc) == (0, 0) and struct.unpack('<4H', E.mem(0x2FC6F4, 8)) == (0, 0, 480, 854) and struct.unpack('<8H', E.mem(0x2FEBBC, 16)) == (0, 0, 480, 854, 36, 32, 444, 822), fn + ': split screen: no change'
    E.call(S['hybrid_end'])
a, dc, ng = hy_run('hybrid_begin', 2, 1, 0)       # hy_direct, g_hy_direct and g_hy_mark_at are deleted (D-arch-128): one path, the marker brackets the upscale
print('  hybrid_begin: active %d count +%d hy_gmark calls %d' % (a, dc, ng)); assert (a, dc, ng) == (1, 1, 2), 'the marker runs once before the upscale and once after it'
E.call(S['hybrid_end'])
# already on: main's `pushad / cmp dword [g_hy_active], 0 / jne .x / popad / ret` costs 5 instructions (the stub: 3); the stub must not build the table first
hy_ctx(2, 0, 1, True, 1, 0); E.call(S['hybrid_begin']); n0 = E.vt_n; E.call(S['hybrid_begin']); n1 = E.vt_n - n0
print('  hybrid_begin with the UI state already on: %d instructions' % n1); assert n1 <= 3, 'the already-on early-out must come before the table'
E.call(S['hybrid_end'])

# ===== v2.7m =====
print('\n== v2.7m ANA screen-space circles')
print('  patched bytes 63E80', E.mem(0x63E80, 7).hex(), '71F62', E.mem(0x71F62, 4).hex(), '7244C', E.mem(0x72448, 9).hex(), '7248F', E.mem(0x7248F, 4).hex(), '724AE', E.mem(0x724AE, 4).hex())
for mode in (1, 3):
    E.call(S['res_compute'], eax=mode)
    got = []
    def at(uc, addr, size, ud): got.append((uc.reg_read(UC_X86_REG_EAX), uc.reg_read(UC_X86_REG_ESP))); uc.emu_stop()
    h = E.mu.hook_add(UC_HOOK_CODE, at, begin=0x63E87, end=0x63E87)
    SC = 0x80C20000; E.mu.mem_write(SC, struct.pack('<2f', 2.0, 3.0))
    E.call(S['flare_ana_hook'], eax=SC, args=[0, 0x40000000]); a1 = got[-1][0]
    r1 = struct.unpack('<2f', E.mem(a1, 8))
    E.call(S['flare_ana_hook'], eax=0, args=[0, 0x40000000]); a2 = got[-1][0]
    r2 = struct.unpack('<2f', E.mem(a2, 8)) if a2 else None
    E.mu.hook_del(h)
    # zoom consts: 8 rows, c0 = 1/256, c3 = offset; screen 640 wide
    E.mu.mem_write(0x2FC6F4, struct.pack('<4H', 0, 0, 480, 640))
    ZP = 0x80C30000; rows = [(1/256, 0, 0, (257 - 640) * 0.5 / 256)] * 8
    E.mu.mem_write(ZP, b''.join(struct.pack('<4f', *r) for r in rows))
    E.stubs[0x183F90] = ('vsc', 3, None)
    E.mu.mem_write(ZP + 0x200, b''.join(struct.pack('<4f', *r) for r in rows))
    E.mu.mem_write(S['g_zoom_mask'], b'\x00\x00\x00\x00'); E.call(S['zoom_vsc_hook'], args=[0xFFFFFFAF, ZP + 0x200, 8])
    zr = struct.unpack('<4f', E.mem(ZP + 0x200, 16)); print('    no mask bound -> row0 u(0) %.4f (unscaled -0.7480)' % (zr[0] * 0 + zr[3]))
    E.mu.mem_write(S['g_zoom_mask'], b'\x01\x01\x01\x00')
    E.call(S['zoom_vsc_hook'], args=[0xFFFFFFAF, ZP, 8])
    z = [struct.unpack('<4f', E.mem(ZP + i * 16, 16)) for i in range(8)]
    u = lambda r, x: r[0] * x + r[3]
    print('  mode %d: k %.3f sun_hx %.1f  flare scale %s / null -> %s  zoom row2 u(320)=%.4f u(0)=%.4f u(640)=%.4f  row0(screen) u(0)=%.4f' % (mode, struct.unpack('<f', E.mem(S['g_ana_k'], 4))[0], struct.unpack('<f', E.mem(S['g_sun_hx'], 4))[0], r1, r2, u(z[2], 320), u(z[2], 0), u(z[2], 640), u(z[0], 0)))

# god-ray loop 0x72425..0x72513 run on the CPU: quads must match stock when k = 1
for mode in (3, 1):
    E.call(S['res_compute'], eax=mode)
    verts = []
    for a, n in ((0x1846C0, 1), (0x184580, 5), (0x1845E0, 3), (0x184700, 0)): E.stubs[a] = ('d3d', n, None)
    E.stubs[0x184540] = ('v2f', 3, lambda a: verts.append(struct.unpack('<2f', struct.pack('<2I', a[1], a[2]))) or 0)
    B = 0x50E000; E.mu.mem_write(B, b'\0' * 0x100)
    E.mu.mem_write(B + 0x24, struct.pack('<4f', 268, 332, 100, 164)); E.mu.mem_write(B + 0x40, struct.pack('<f', 1.0))
    E.mu.reg_write(UC_X86_REG_ESP, B); E.mu.emu_start(0x72425, 0x72513, count=200000)
    q = verts[-4:]
    print('  ray loop mode %d: last quad x %.1f..%.1f y %.1f..%.1f (stock: 197..403 x 29..235; ANA x = 268-53.25..332+53.25)' % (mode, q[0][0], q[1][0], q[0][1], q[2][1]))

print('\n== v2.7o back buffer count (AA/copy Present needs 2 fronts)')
for tb, ms, mode in [(0, 0, 3), (0, 1, 3), (0, 2, 3), (0, 0, 2), (1, 0, 3), (1, 0, 4), (0, 0, 4)]:
    E.mu.mem_write(S['set_tbuf'], bytes([tb])); E.w32(S['g_req_msaa'], ms); E.w32(S['g_force_plain'], 0)
    E.call(S['res_compute'], eax=mode)
    print('  tb %d msaa %d mode %d -> MS %04x bbcount %d' % (tb, ms, mode, E.r32(S['g_res_ms']), E.r32(S['g_res_bbcount'])))
E.mu.mem_write(S['set_tbuf'], b'\x00'); E.w32(S['g_req_msaa'], 0)

print('\n== v2.7p vsync / AA present')
print('  patched 0x1853C3', E.mem(0x1853C3, 2).hex(), '0x185461', E.mem(0x185461, 1).hex())
for v in (0, 1, 1, 0):
    E.mu.mem_write(S['set_vsync'], bytes([v])); E.call(S['vsync_apply'])
    print('  vsync %d -> dev+0x2B64 %08x  AA flip arg %x  esp ok %s' % (v, E.r32(0x18F800 + 0x2B64), E.r32(0x185544), E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000))
E.w32(S['g_cur_physH'], 1080); E.mu.mem_write(S['set_vsync'], b'\x00'); E.call(S['vsync_apply'])
print('  1080 + vsync 0 (ON) -> dev+0x2B64 %08x flip %x (forced on)' % (E.r32(0x18F800 + 0x2B64), E.r32(0x185544)))
E.w32(S['g_cur_physH'], 720)
E.mu.mem_write(S['set_vsync'], b'\x01')
for tb, ms, mode in [(1, 0, 4), (0, 1, 3)]:
    E.mu.mem_write(S['set_tbuf'], bytes([tb])); E.w32(S['g_req_msaa'], ms); E.call(S['res_compute'], eax=mode)
    print('  tb %d msaa %d mode %d -> bbcount %d' % (tb, ms, mode, E.r32(S['g_res_bbcount'])))
E.mu.mem_write(S['set_tbuf'], b'\x00'); E.w32(S['g_req_msaa'], 0)

# (v2.7q MSAA double-buffer flip stall: removed in gov2b)

print('\n== v2.7r TB across menu -> loading -> SP')
E.w32(0x18F800, 0x1234); E.w32(S['g_force_reset'], 0)
def present_tail():
    if E.r32(S['g_res_pending']) != 0xFFFFFFFF:
        m = E.r32(S['g_res_pending']); E.w32(S['g_res_pending'], 0xFFFFFFFF); E.call(S['res_switch'], eax=m)
    E.call(S['loading_override_present'])
E.mu.mem_write(S['set_res_menu'], b'\x03'); E.mu.mem_write(S['set_res_sp'], b'\x03')
E.mu.mem_write(S['set_msaa_menu'], b'\x00'); E.mu.mem_write(S['set_msaa_sp'], b'\x00'); E.w32(S['g_force_plain'], 0); E.w32(S['g_loading_override'], 0)
E.mu.mem_write(0x2DEA24, struct.pack('<H', 2)); E.call(S['res_request_for_map'])
print('  menu req: pending %x ovr %d loading_req %d' % (E.r32(S['g_res_pending']), E.r32(S['g_loading_override']), E.r32(S['g_loading_req'])))
present_tail()
print('  menu: cur bb %d ms %x res_bb %d did_reset %d hr %x pp bb %d' % (E.r32(S['g_cur_bbcount']), E.r32(S['g_cur_ms']), E.r32(S['g_res_bbcount']), E.r32(S['g_res_did_reset']), E.r32(S['g_res_last_hr']), E.r32(S['g_pp']+12)))
E.mu.mem_write(0x2DEA24, struct.pack('<H', 0))
for f in range(3):
    E.call(S['loading_override_tick']); present_tail()
    print('  loading frame %d: cur bb %d force %d ovr %d' % (f, E.r32(S['g_cur_bbcount']), E.r32(S['g_force_plain']), E.r32(S['g_loading_override'])))
E.call(S['res_request_for_map'])   # map load request during loading
for f in range(3):
    present_tail()
    print('  game frame %d: cur bb %d ms %x pending %x' % (f, E.r32(S['g_cur_bbcount']), E.r32(S['g_cur_ms']), E.r32(S['g_res_pending'])))
E.mu.mem_write(S['set_tbuf'], b'\x00')

print('\n== v2.7s 1080I triple buffering pool')
sizes = []
def kalloc2(a): sizes.append(a[0]); return 0x81000000
E.w32(S['ptr_MmAllocateContiguous'], EMU_STUB + 0xFF00); E.w32(0x1D6728, EMU_STUB + 0xFF00); E.stubs[EMU_STUB + 0xFF00] = ('KernelAlloc', 5, kalloc2)
for res, tb in [(3, 1), (4, 0), (4, 1)]:
    E.mu.mem_write(S['set_res_sp'], bytes([res])); sizes.clear()
    E.call(S['fb_pool_init'])
    E.mu.mem_write(S['set_tbuf'], b'\x01'); E.w32(S['g_req_msaa'], 0); E.call(S['res_compute'], eax=4)
    print('  sp res %d tb %d -> pool %s huge %d big %d; 1080 TB bbcount %d' % (res, tb, [hex(x) for x in sizes], E.r32(S['g_fbpool_huge']), E.r32(S['g_fbpool_big']), E.r32(S['g_res_bbcount'])))
E.mu.mem_write(S['set_res_sp'], b'\x03'); E.mu.mem_write(S['set_tbuf'], b'\x00'); E.w32(S['g_fbpool_huge'], 0)
if 'KTHUNK0' in globals(): E.w32(0x1D6728, KTHUNK0)   # task 098: retail D3D's own allocations keep the unstubbed slot, as before

print('\n== v2.7s InitFB failure -> FreeFB + plain 720P')
hrs = [0x8007000E, 0]; calls2 = []
def ifb(a): calls2.append(('InitFB', struct.unpack('<5I', E.mem(a[0], 20)))); return hrs.pop(0) if hrs else 0
E.stubs[0x1889F0] = ('InitFB', 1, ifb); E.stubs[0x1888F0] = ('FreeFB', 0, lambda a: calls2.append(('FreeFB',)) or 0)
E.w32(0x18F800, 0x1234); E.w32(S['g_force_reset'], 0); E.w32(S['g_fbpool_huge'], 1)
E.mu.mem_write(S['set_tbuf'], b'\x01'); E.w32(S['g_req_msaa'], 0); E.call(S['res_switch'], eax=4)
for c in calls2: print('   ', c if c[0] == 'FreeFB' else (c[0], [hex(x) for x in c[1]]))
print('  -> cur res %d bb %d physH %d fallbacks %d' % (E.r32(S['g_res_cur']), E.r32(S['g_cur_bbcount']), E.r32(S['g_cur_physH']), E.r32(S['g_res_fallbacks'])))
E.stubs[0x1889F0] = ('InitFB', 1, initfb2); E.w32(S['g_fbpool_huge'], 0); E.mu.mem_write(S['set_tbuf'], b'\x00')

print('\n== v2.7u cinematic overlay window')
print('  0x5D3CF call ->', hex((0x5D3CF + 5 + struct.unpack('<i', E.mem(0x5D3D0, 4))[0]) & 0xFFFFFFFF), 'hook', hex(S['cine_overlay_hook']), ' 0x11A463 bytes', E.mem(0x11A461, 6).hex())
E.stubs[0x11A3A0] = ('cine', 0, None)
E.w32(0x18F800, 0x1234); E.w32(S['g_force_reset'], 0); E.w32(S['g_req_msaa'], 0); E.call(S['res_switch'], eax=1)
PI = 0x80C00000; E.w32(0x2FAD20, PI); E.mu.mem_write(PI + 0x24, struct.pack('<H', 1))
E.mu.mem_write(0x2FC6F4, struct.pack('<4H', 0, 0, 480, 640)); E.mu.mem_write(0x2FEBBC, struct.pack('<8H', 0, 0, 480, 640, 24, 32, 456, 608))
E.w32(S['g_hy_active'], 0); E.call(S['cine_overlay_hook'])
print('  ANA, no HUD this frame -> hybrid %d window/safe %s UIw %d xoff %d' % (E.r32(S['g_hy_active']), struct.unpack('<8H', E.mem(0x2FEBBC, 16)), E.r32(S['g_res_UIw']), E.r32(S['g_res_xoff'])))
E.mu.mem_write(0x2FC6F4, struct.pack('<4H', 0, 0, 480, 640)); E.mu.mem_write(0x2FEBBC, struct.pack('<8H', 0, 0, 480, 640, 24, 32, 456, 608)); calls.clear(); E.call(S['cine_overlay_hook'])
print('  ANA, already active, fresh 640 bounds/rects -> bounds %s rects %s vp %s' % (struct.unpack('<4H', E.mem(0x2FC6F4, 8)), struct.unpack('<8H', E.mem(0x2FEBBC, 16)), calls))
E.call(S['hybrid_end'])
print('  after present: window %s W %d' % (struct.unpack('<8H', E.mem(0x2FEBBC, 16)), E.r32(S['g_res_W'])))

print('\n== v2.7x split screen 480W + MSAA: upscale at Present')
E.stubs[0x182800] = ('tss', 3, None); E.stubs[0x187330] = ('flush', 0, None)
E.w32(0x18F800, 0x1234); E.w32(S['g_force_reset'], 0); E.w32(S['g_req_msaa'], 1); E.call(S['res_switch'], eax=2)
PI = 0x80C00000; E.w32(0x2FAD20, PI); E.mu.mem_write(PI + 0x24, struct.pack('<H', 2))
rects.clear(); E.w32(S['g_hy_active'], 0); E.call(S['hybrid_begin']); print('  hybrid in split screen ran:', rects != [])
rects.clear(); E.call(S['late_upscale'])
print('  late_upscale quads (sx,sy,rect):', rects, ' g_ir during present %d late %d' % (E.r32(S['g_ir']), E.r32(S['g_late_up'])))
E.w32(S['g_late_up'], 0); E.w32(S['g_ir'], 1); E.mu.mem_write(PI + 0x24, struct.pack('<H', 1)); E.w32(S['g_req_msaa'], 0)

print('\n== v2.7y 343GS overlay constants per mode')
for m in (1, 2, 3, 4):
    E.call(S['res_compute'], eax=m)
    c = struct.unpack('<8f', E.mem(S['constants_vec23_2x'], 32))
    print('  mode %d W %d H %d: u = x*%.7f (1/%.0f) + %.3f   v = y*%.7f (1/%.0f) + %.3f' % (m, E.r32(S['g_res_W']), E.r32(S['g_res_H']), c[0], 1/c[0], c[3], c[5], 1/c[5], c[7]))
E.call(S['res_compute'], eax=3)

print('\n== v2.7z 1080I surface padding')
hs = []
E.stubs[0x1889F0] = ('InitFB', 1, lambda a: hs.append(struct.unpack('<2I', E.mem(a[0], 8))) or 0)
E.w32(0x18F800, 0x1234); E.w32(S['g_force_reset'], 0); E.w32(S['g_req_msaa'], 0)
E.call(S['res_switch'], eax=3); E.call(S['res_switch'], eax=4)
print('  InitFB pp W,H:', hs, ' pp H after:', E.r32(S['g_pp'] + 4), ' cur physH', E.r32(S['g_cur_physH']))
E.stubs[0x1889F0] = ('InitFB', 1, initfb2); E.w32(S['g_force_reset'], 0); E.call(S['res_switch'], eax=3)

print('\n== v2.7z sniper viewport x = (W-w)/2 - (W-640)*3/40')
for m in (0, 1, 2, 3, 4, 5):
    E.call(S['res_compute'], eax=m)
    print('  mode %d W %d: sniper %s numbers %s' % (m, E.r32(S['g_res_W']), struct.unpack('<4i', E.mem(S['viewport_sniper'], 16)), struct.unpack('<4i', E.mem(S['viewport_sniper_numbers'], 16))))
E.call(S['res_compute'], eax=3)

print('\n== v2.8 dynamic resolution')
E.stubs[0x1889F0] = ('InitFB', 1, initfb2); E.w32(0x18F800, 0x1234); E.w32(S['g_force_reset'], 0)
E.mu.mem_write(S['set_dyn_sp'], b'\x01'); E.mu.mem_write(S['set_dyn_max'], b'\x00'); E.mu.mem_write(S['set_dyn_min'], b'\x00'); E.mu.mem_write(S['set_dyn_msaa'], b'\x00')
E.mu.mem_write(0x2DEA24, struct.pack('<H', 0)); E.w32(S['g_loading_override'], 0); E.w32(S['g_force_plain'], 0)
E.call(S['res_request_for_map']); m = E.r32(S['g_res_pending']); E.w32(S['g_res_pending'], 0xFFFFFFFF); E.call(S['res_switch'], eax=m)
print('  request -> mode %d  W,H %d,%d  phys %dx%d  ms %x bb %d  tbuf %d vsync %d  min/max H %d/%d  hy temp %x' % (E.r32(S['g_res_cur']), E.r32(S['g_res_W']), E.r32(S['g_res_H']), E.r32(S['g_res_physW']), E.r32(S['g_res_physH']), E.r32(S['g_cur_ms']), E.r32(S['g_cur_bbcount']), E.mem(S['set_tbuf'],1)[0], E.mem(S['set_vsync'],1)[0], E.r32(S['g_dyn_minH']), E.r32(S['g_dyn_maxH']), E.r32(S['g_hy_va'])))
# controller: feed slow frames (50ms) -> steps down
t = [1000]
E.stubs[0x013030] = ('tick', 0, lambda a: int(t[0]))
# v2.9-perf: the controller reads RDTSC (733 MHz)
tsc = [0]
RATE = [1400000]                           # 1.4 GHz upgraded CPU (cycles per ms)
E.stubs[S['dyn_clock']] = ('clock', 0, lambda a: tsc[0] & 0xFFFFFFFF)
def frames(n, dt, log=None):
    for _ in range(n):
        t[0] += dt; tsc[0] += int(dt * RATE[0]); E.call(S['dyn_tick'])
        if log is not None: log.append(E.r32(S['g_res_H']))
frames(1, 33.3)
L = []; frames(16, 50, L)
print('  16 frames @50ms (budget 33.3) -> H %s  (sites: quarter quad W/2 imm %d)' % (L[::2], E.r32(0x07D3F3)))
L = []; frames(200, 33.4, L); print('  200 frames @33.4ms -> H', L[::10], 'up_wait', E.r32(S['g_dyn_up_wait']))
# vsync-quantised model: raw GPU time = c * (H/720)^2 (+ a missed vblank every 7th frame),
# shown on whole 16.68 ms refreshes, 30 FPS cap (>= 2 refreshes)
import math, random
random.seed(1)
def model(c, n, jitter=True):
    L = []
    for i in range(n):
        H = E.r32(S['g_res_H']); raw = c * (H / 720.0) ** 2
        if jitter and i % 7 == 3: raw += 17
        dt = max(2, math.ceil(raw / 16.683)) * 16.683
        t[0] += dt; tsc[0] += int(dt * RATE[0]); E.call(S['dyn_tick']); L.append(H)
    return L
E.call(S['dyn_set_level'], eax=720)
for c in (30, 40, 55, 30):
    L = model(c, 300); print('  model GPU %d ms @720 (holds 30 at H <= %d): H %s' % (c, int(720 * math.sqrt(33.3 / c)), L[::20]))
# FRAME RATE 60 cap, TARGET 20 (user's test): frames >= 1 refresh
def model60(c, n):
    L = []
    for i in range(n):
        H = E.r32(S['g_res_H']); raw = c * (H / 720.0) ** 2 + (17 if i % 7 == 3 else 0)
        dt = max(1, math.ceil(raw / 16.683)) * 16.683
        t[0] += dt; tsc[0] += int(dt * RATE[0]); E.call(S['dyn_tick']); L.append(H)
    return L
fps0 = E.r32(S['g_dyn_fps']); E.w32(S['g_dyn_fps'], 20); E.call(S['dyn_set_level'], eax=360)
for c in (40, 70, 110):
    L = model60(c, 300); print('  60 cap, target 20, GPU %d ms @720 (holds 20 at H <= %d): H %s' % (c, min(720, int(720 * math.sqrt(50 / c))), L[::20]))
E.w32(S['g_dyn_fps'], fps0)
print('  TSC calibration: %d cycles/us (CPU 1400 MHz)' % E.r32(S['OCC_gov_tsc_us']))
try: E.mu.mem_map(0xFD680000, 0x1000); E.w32(0xFD680500, 0x00011C01)   # NV2A PLL (the --dbg-stats page reads it: nv2a_mhz)
except Exception: pass
E.w32(S['g_res_cur'], 6); E.mu.mem_write(S['set_stats'], b'\x07'); E.call(S['stats_tier']); STATS_TOP = E.mem(S['set_stats'], 1)[0]; E.call(S['stats_build'])
HINT = 'BACK+DOWN: cycle stats'
def st_lines(): return [l for l in E.mem(S['st_text'], 8192).decode('utf-16-le').split('\0')[:40]]
def st_page():
    L = st_lines(); return L[:L.index('')] if '' in L else L
assert STATS_TOP == (3 if 'OCC_telem_net_state' in S or 'telem_net_state' in S else 2), STATS_TOP        # (the build's top: DEV in dev flavours, DETAILED in release; a poke above it is clamped)
assert HINT in st_page(), ('first page after boot carries the hint', st_page())
E.mu.mem_write(S['set_stats'], b'\x00'); E.call(S['stats_tier'])
print('  overlay:', ' / '.join(l for l in E.mem(S['st_text'], 512).decode('utf-16-le').split('\0')[:2]))
# #465 / D-arch-150: set_stats = the TOP level (menu), pf_ov_lv = the LIVE level, BACK+DOWN (popts_hotkey, pad_held_mask stubbed) cycles OFF .. top, the page of each level, the hint
def st_lv(): return E.mem(S['pf_ov_lv'], 1)[0]
def press():
    pad = lambda a: (E.mu.reg_write(UC_X86_REG_EDX, 0x2200), 0x2200)[1]
    E.stubs[S['pad_held_mask']] = ('pad', 0, pad); E.call(S['popts_hotkey']); del E.stubs[S['pad_held_mask']]
print('  STATS LEVELS (build top %d): the page of each level and the BACK+DOWN cycle from each top level' % STATS_TOP)
for top in range(1, STATS_TOP + 1):
    E.mu.mem_write(S['set_stats'], bytes([top])); E.call(S['stats_tier'])
    assert st_lv() == top, ('the live level follows the menu top', top, st_lv())
    E.w32(S['g_ini_dirty'], 0); order = [st_lv()]; pages = {}
    for i in range(top + 1):
        press(); order.append(st_lv()); assert E.mem(S['set_stats'], 1)[0] == top and E.r32(S['g_ini_dirty']) == 0, 'a BACK+DOWN press writes neither set_stats nor the ini'
        if st_lv(): pages[st_lv()] = st_page(); assert pages[st_lv()][-1] == HINT, ('the hint follows a change at once', pages[st_lv()])
        assert E.mem(S['set_pstats'], 1)[0] == (1 if st_lv() == STATS_TOP and STATS_TOP == 3 else 0), ('set_pstats only on the DEV level', st_lv())
    assert order == [top] + [(top + 1 + i) % (top + 1) for i in range(top + 1)], order      # top -> OFF -> FPS -> .. -> top
    print('    top %d: cycle %s' % (top, ' -> '.join(('OFF', 'FPS', 'DETAILED', 'DEV')[v] for v in order)))
    for lv_, pg in sorted(pages.items()):
        print('    level %s page (%d lines):' % (('OFF', 'FPS', 'DETAILED', 'DEV')[lv_], len(pg)))
        for l in pg: print('    | ' + l)
        body = pg[:-1]
        if lv_ == 1: assert len(body) == 1 and body[0].startswith('FPS ') and 'VSYNC' not in body[0] and 'x' not in body[0], body        # FPS and nothing else
        if lv_ >= 2: assert 'VSYNC' in body[0] and any(x.startswith('CPU ') for x in body) and any(x.startswith('GPU ') for x in body), body       # (long lines wrap: the line count is not asserted)
        if lv_ == 3: assert (any(' NET ' in x and ' LAN ' in x for x in body)) == ('telem_net_state' in S), body              # (telem: the NET / LAN line is on the DEV page)
        if lv_ < 3: assert not any(' NET ' in x or 'CAMO' in x for x in body), body                                    # (the DEV lines only on the DEV level)
    # the hint: shown by the forced build and the next three 1 s builds, gone at the fourth
    press(); press()                                      # top -> OFF -> FPS: a change shows the hint
    shown = [HINT in st_page()]
    for i in range(4): E.call(S['stats_build']); shown.append(HINT in st_page())
    assert shown == [True, True, True, True, False], ('hint timing: forced + 3 ticks, then hidden', shown)
    while st_lv(): press()
    E.call(S['stats_build']); assert st_page() == [], ('OFF draws nothing', st_page())
E.mu.mem_write(S['set_stats'], b'\x00'); E.call(S['stats_tier']); assert st_lv() == 0
E.mu.mem_write(S['set_stats'], b'\x02'); E.call(S['stats_tier']); E.mu.mem_write(S['set_stats'], b'\x01'); E.call(S['stats_tier']); assert st_lv() == 1, 'a menu change of the top moves the live level'
E.mu.mem_write(S['set_stats'], b'\x00'); E.call(S['stats_tier'])
E.w32(0x80300000 + 0x10, 0x4F2CF27F); E.w32(0x2E35AC, 0x80300000); E.w32(0x2E35B4, 0x80300040); E.w32(0x80300040 + 0x10, 0x4F2CF27F)
E.call(S['dyn_set_level'], eax=720)
ct = []
E.stubs[0x180E60] = ('CreateTex', 7, lambda a: ct.append((a[0], a[1])) or createtex(a))
E.call(S['dyn_set_level'], eax=360)
print('  dyn_set_level(360) -> W,H %d,%d  quarter tex created %s (want none)  tex/surf Size %08x/%08x' % (E.r32(S['g_res_W']), E.r32(S['g_res_H']), ct, E.r32(E.r32(0x2E35AC) + 0x10) if E.r32(0x2E35AC) else 0, E.r32(E.r32(0x2E35B4) + 0x10) if E.r32(0x2E35B4) else 0))
# dyn2: zoom mask rows scaled by phys/W, phys/H about the bounds centre
E.mu.mem_write(0x2FC6F4, struct.pack('<4H', 0, 0, 360, 640))
ZP = 0x80C30000; rows = []
for i in range(4): rows += [(1/256, 0, 0, (257 - 640) * 0.5 / 256), (0, 1/256, 0, (257 - 360) * 0.5 / 256)]
E.mu.mem_write(ZP, b''.join(struct.pack('<4f', *r) for r in rows))
E.mu.mem_write(S['g_zoom_mask'], b'\x00\x01\x00\x00')
E.call(S['zoom_vsc_hook'], args=[0xFFFFFFAF, ZP, 8])
z = [struct.unpack('<4f', E.mem(ZP + i * 16, 16)) for i in range(8)]
print('  zoom @640x360: stage1 u(320)=%.4f u(0)=%.4f u(640)=%.4f  v(180)=%.4f v(0)=%.4f  (centre 0.5020, span x2)  stage0 untouched u(0)=%.4f' % (z[2][0]*320+z[2][3], z[2][3], z[2][0]*640+z[2][3], z[3][1]*180+z[3][3], z[3][3], z[0][3]))
E.stubs[0x180E60] = ('CreateTex', 7, createtex)
# dyn6: pass-2 sub-pixel correction (dyn only): u = u*tsx + A*W/physW + B
if 'g_hy_ou' in S and 0x185100 in E.stubs:
    hv0 = None
    E.call(S['dyn_set_level'], eax=432); hv = E.r32(S['g_hy_va']); rv = E.r32(S['g_resolve_va'])
    print('  (hy_va %x resolve_va %x)' % (hv, rv)); E.w32(S['g_hy_va'], hv or 0x81000000)
    dev0 = E.r32(0x18F800); sp0 = E.stubs.get(0x188660); q0 = E.stubs.get(0x185100)
    E.stubs[0x188660] = ('startpush', 1, lambda a: 0x80500000); E.stubs[0x185100] = ('quad', 4, quad)
    for lv, ms in ((432, 0), (432, 0x1022), (360, 0), (540, 0x1021)):
        E.w32(0x18F800, dev0); E.call(S['dyn_set_level'], eax=lv); E.w32(S['g_hy_va'], hv or 0x81000000)
        E.w32(S['g_pp'] + 0x10, ms); E.mu.mem_write(0x80500000 + 0x18 * 4, b'\0' * 48); E.call(S['hy_upscale'])
        tc = struct.unpack('<12f', E.mem(0x80500000 + 0x18 * 4, 48))
        print('  dyn %dx%d ms %04x: k %.6f ou %.3f ov %.3f  pass2 u %s v %s' % (E.r32(S['g_res_W']), E.r32(S['g_res_H']), ms, struct.unpack('<f', E.mem(S['g_hy_k'], 4))[0], struct.unpack('<f', E.mem(S['g_hy_ou'], 4))[0], struct.unpack('<f', E.mem(S['g_hy_ov'], 4))[0], [round(x, 2) for x in tc[2::4]], [round(x, 2) for x in tc[3::4]]))
        gfl = lambda n: struct.unpack('<f', E.mem(S[n], 4))[0]; want = {(432, 0): (0.999695, -0.300, -0.300, -0.18, 1535.35, 863.5), (432, 0x1022): (0.999695, -0.560, -0.638, -0.44, 767.32, 431.3), (360, 0): (1.000004, 0.281, 0.281, 0.28, 1280.29, 720.28), (540, 0x1021): (1.000068, -0.081, -0.710, -0.11, 959.95, 1079.34)}[(lv, ms)]   # k = 1 + table[i]; ou / ov = A * W / physW + B (+ 0.53125 at W 640 / 960 or H 360)
        assert abs(gfl('g_hy_k') - want[0]) < 2e-6 and abs(gfl('g_hy_ou') - want[1]) < 2e-3 and abs(gfl('g_hy_ov') - want[2]) < 2e-3 and abs(tc[2] - want[3]) < 0.01 and abs(tc[6] - want[4]) < 0.05 and abs(tc[11] - want[5]) < 0.05, 'dyn %d ms %x: k / ou / ov / pass 2 u v' % (lv, ms)
    E.w32(0x18F800, dev0); E.w32(S['g_pp'] + 0x10, 0x1022); E.w32(S['g_resolve_push'], 0); E.mu.mem_write(0x80500000 + 0x18 * 4, b'\0' * 48)
    E.call(S['msaa_resolve']); tc = struct.unpack('<12f', E.mem(0x80500000 + 0x18 * 4, 48))
    print('  dyn msaa_resolve 1022: u %s v %s (stub quad 0/2560/0 - 1.3)' % ([round(x, 2) for x in tc[2::4]], [round(x, 2) for x in tc[3::4]]))
    assert [round(x, 1) for x in tc[2::4]] == [-1.3, 2558.7, -1.3] and [round(x, 1) for x in tc[3::4]] == [-1.3, -1.3, 1438.7], 'dyn msaa_resolve 1022 corners'
    E.w32(S['g_pp'] + 0x10, 0); E.w32(S['g_hy_va'], hv); E.w32(0x18F800, dev0)
    for a_, v_ in ((0x188660, sp0), (0x185100, q0)):
        if v_ is None: E.stubs.pop(a_, None)
        else: E.stubs[a_] = v_
# #409 render-to-temp (the default 480W / DYN no-AA path): hy_rtt_begin (the asm stub, then C) swaps the screen target and the current parity's alias Data to the temp,
# hy_rtt_present (the HUD hook never ran) stretches and hands both back. Real code paths; only D3D's calls are stubbed.
if 'hy_rtt_begin' in S and 0x185100 in E.stubs:
    print('\n== #409 render-to-temp: hy_rtt_begin / hy_rtt_present (DYN 432, no AA)')
    BB, FRAME, ALIAS = 0x2E35A4, 0x1F8C70, 0x2E359C
    dev0 = E.r32(0x18F800); sp0 = E.stubs.get(0x188660); q0 = E.stubs.get(0x185100); rt0 = E.stubs.get(0x1812C0)
    save = {k: E.r32(S[k]) for k in ('g_hy_va', 'g_resolve_va', 'g_ir', 'g_rtt_count')} | {'surf4': E.r32(S['g_hy_surf'] + 0x10), 'surf1': E.r32(S['g_hy_surf'] + 4)}
    saved_mem = {a: E.r32(a) for a in (BB, FRAME, ALIAS, ALIAS + 4)}
    rtcalls = []; rtt_on = lambda: E.mem(S['g_rtt_on'], 1)[0]; rtt_on0 = rtt_on()
    E.stubs[0x188660] = ('startpush', 1, lambda a: 0x80500000); E.stubs[0x185100] = ('quad', 4, quad)
    E.stubs[0x1812C0] = ('SetRT', 2, lambda a: rtcalls.append((a[0], a[1])) or 0)
    E.w32(0x18F800, dev0); E.w32(S['g_resolve_va'], 0); E.mu.mem_write(S['g_rtt_on'], b'\0'); E.w32(S['g_hy_va'], 0x80800000); E.w32(S['g_ir'], 1)
    E.call(S['dyn_set_level'], eax=432); E.w32(S['g_resolve_va'], 0); E.w32(S['g_ir'], 1); E.w32(S['g_hy_va'], 0x80800000)
    assert E.r32(S['g_res_cur']) == 6 and (E.r32(S['g_res_W']), E.r32(S['g_res_H'])) == (768, 432), 'DYN 768x432'
    PITCH = 0x14; SIZE0 = (PITCH << 24) | (719 << 12) | 1279          # the temp: 1280x720 pitch 0x1400 (the front surface's)
    E.w32(S['g_hy_surf'] + 0x10, SIZE0); E.w32(S['g_hy_surf'] + 4, 0x00A00000)
    AD0, AD1, HALO_BB = 0x80C20000, 0x80C20040, 0x80C20080              # alias descriptors (frame parity 0 / 1) and Halo's own screen target
    E.w32(AD0 + 4, 0x00700000); E.w32(AD1 + 4, 0x00710000); E.w32(ALIAS, AD0); E.w32(ALIAS + 4, AD1); E.w32(BB, HALO_BB); E.w32(FRAME, 7)   # odd frame -> alias[1]
    n0 = E.r32(S['g_rtt_count']); rtcalls.clear()
    E.call(S['hy_rtt_begin'], args=[])
    surf = S['g_hy_surf']
    assert rtt_on() == 1, 'begin: g_rtt_on'
    assert E.r32(S['g_rtt_count']) == n0 + 1, 'begin: g_rtt_count'
    assert E.r32(BB) == surf, 'begin: Halo screen target -> the temp surface'
    assert E.r32(AD1 + 4) == 0x00A00000 and E.r32(AD0 + 4) == 0x00700000, 'begin: only the current parity alias (frame 7 -> alias[1]) gets the temp Data'
    assert E.r32(surf + 0x10) == (PITCH << 24) | (431 << 12) | 767, 'begin: temp Size = current 768x432, pitch kept'
    assert rtcalls == [], 'begin: no SetRenderTarget (window begin sets the target)'
    E.call(S['hy_rtt_begin'], args=[]); assert E.r32(S['g_rtt_count']) == n0 + 1 and E.r32(BB) == surf, 'a second begin while on does nothing'
    q = []; E.stubs[0x185100] = ('quad', 4, lambda a: q.append((a[1], a[2])) or quad(a))
    E.mu.mem_write(0x80500000 + 0x18 * 4, b'\0' * 48)
    E.call(S['hy_rtt_present'], args=[])
    assert rtt_on() == 0, 'present: g_rtt_on cleared'
    assert E.r32(BB) == HALO_BB, 'present: Halo screen target back'
    assert E.r32(AD1 + 4) == 0x00710000 and E.r32(AD0 + 4) == 0x00700000, 'present: alias Data back (both parities as before)'
    assert E.r32(surf + 0x10) == SIZE0, 'present: temp Size back to the full size'
    assert rtcalls == [(0x18F800 + 0x2150, 0x18F800 + 0x219C)], 'present: one SetRenderTarget(back buffer, depth) hand-back: %s' % rtcalls
    assert q == [(1, 1)], 'present: pass 2 only (no pass 1 into the temp: the 3D was rendered there): %s' % q
    gf = lambda n: struct.unpack('<f', E.mem(S[n], 4))[0]
    tc = struct.unpack('<12f', E.mem(0x80500000 + 0x18 * 4, 48))
    k, ou, ov = gf('g_hy_k'), gf('g_hy_ou'), gf('g_hy_ov')
    print('  rtt DYN 768x432: k %.6f ou %.3f ov %.3f  u %s v %s  SetRT %s' % (k, ou, ov, [round(x, 2) for x in tc[2::4]], [round(x, 2) for x in tc[3::4]], rtcalls))
    # the DYN correction at 432 (no AA): x / y A -0.5 * (W / physW 0.6) = -0.3; k = 1 + table[8] = 0.999695
    assert abs(ou + 0.3) < 1e-3 and abs(ov + 0.3) < 1e-3 and abs(k - 0.999695) < 1e-5, 'DYN 432 offsets / scale'
    assert abs(tc[2] + 0.18) < 0.01 and abs(tc[6] - 1535.35) < 0.05 and abs(tc[11] - 863.5) < 0.05, 'DYN 432 pass 2 u / v corners'
    # no alias descriptor: begin must still swap the target and present restore it (the `if (d)` guards)
    E.w32(ALIAS + 4, 0); E.w32(BB, HALO_BB); E.call(S['hy_rtt_begin'], args=[])
    assert rtt_on() == 1 and E.r32(BB) == surf, 'no alias: target swapped'
    E.call(S['hy_rtt_present'], args=[]); assert rtt_on() == 0 and E.r32(BB) == HALO_BB, 'no alias: handed back'
    E.w32(ALIAS + 4, AD1)
    # the refusals: none may touch a target
    def refuses(name, setup, undo):
        setup(); E.w32(BB, HALO_BB); c = E.r32(S['g_rtt_count']); E.call(S['hy_rtt_begin'], args=[])
        ok = rtt_on() == 0 and E.r32(BB) == HALO_BB and E.r32(S['g_rtt_count']) == c
        undo(); assert ok, 'hy_rtt_begin must refuse: ' + name
    refuses('no temp (g_hy_va 0)', lambda: E.w32(S['g_hy_va'], 0), lambda: E.w32(S['g_hy_va'], 0x80800000))
    refuses('MSAA resolve surface live', lambda: E.w32(S['g_resolve_va'], 0x80900000), lambda: E.w32(S['g_resolve_va'], 0))
    refuses('IR off', lambda: E.w32(S['g_ir'], 0), lambda: E.w32(S['g_ir'], 1))
    refuses('PC poke g_hy_rtt = 0', lambda: E.mu.mem_write(S['g_hy_rtt'], b'\0'), lambda: E.mu.mem_write(S['g_hy_rtt'], b'\1'))
    refuses('split screen', lambda: E.mu.mem_write(PI + 0x24, struct.pack('<H', 2)), lambda: E.mu.mem_write(PI + 0x24, struct.pack('<H', 1)))
    refuses('720P mode', lambda: E.w32(S['g_res_cur'], 0), lambda: E.w32(S['g_res_cur'], 6))
    refuses('at the max size (no upscale)', lambda: E.call(S['dyn_set_level'], eax=720), lambda: (E.call(S['dyn_set_level'], eax=432), E.w32(S['g_hy_va'], 0x80800000), E.w32(S['g_ir'], 1), E.w32(S['g_resolve_va'], 0)))
    for k_, v_ in save.items():
        if k_ in S: E.w32(S[k_], v_)
    E.w32(S['g_hy_surf'] + 0x10, save['surf4']); E.w32(S['g_hy_surf'] + 4, save['surf1'])
    for a_, v_ in saved_mem.items(): E.w32(a_, v_)
    E.w32(0x18F800, dev0); E.mu.mem_write(S['g_rtt_on'], bytes([rtt_on0]))
    for a_, v_ in ((0x188660, sp0), (0x185100, q0), (0x1812C0, rt0)):
        if v_ is None: E.stubs.pop(a_, None)
        else: E.stubs[a_] = v_
# dyn4: ini dyn_test -> A/B screenshot pair across max/min
shots = []
E.stubs[S['take_screenshot']] = ('shot', 0, lambda a: shots.append(E.r32(S['g_res_H'])) or 0)
E.w32(S['g_dyn_test'], 1); E.call(S['dyn_set_level'], eax=720)
E.call(S['dyn_test_shot'])
for _ in range(80): t[0] += 33; E.call(S['dyn_tick'])
print('  dyn_test sweep: shot heights %s (want 720..360 step 36, then 720)  H now %d' % (shots, E.r32(S['g_res_H'])))
print('  dyn max/min tables -> W:', [((h*16)//9+1)&~1 for h in (720,648,576,540,468,432,360)])
E.w32(S['g_dyn_test'], 0); del E.stubs[S['take_screenshot']]
E.mu.mem_write(S['set_dyn_sp'], b'\x00')

# ===== v2.9 AA types, dynamic TARGET 20..60, texture filter override
if 'tex_filter_hook' in S:
    print('\n== v2.9 AA list / target / texture filter')
    E.w32(0x18F800, 0x1234); E.w32(S['g_force_reset'], 0); E.w32(S['g_fbpool_big'], 1)
    for idx in range(7):
        E.w32(S['g_req_msaa'], idx); E.call(S['res_compute'], eax=3)
        print('    MSAA idx %d -> 720P ms %04x bbcount %d' % (idx, E.r32(S['g_res_ms']), E.r32(S['g_res_bbcount'])), end='')
        E.call(S['res_compute'], eax=4); print('   | 1080I ms %04x' % E.r32(S['g_res_ms']))
    E.w32(S['g_fbpool_big'], 0); E.w32(S['g_req_msaa'], 4); E.call(S['res_compute'], eax=3); print('    small pool, 4X GAUSSIAN -> ms %04x' % E.r32(S['g_res_ms']))
    E.w32(S['g_fbpool_big'], 1); E.w32(S['g_req_msaa'], 0); E.call(S['res_compute'], eax=3)
    for cap in (0, 1):
        E.mu.mem_write(S['set_fps_sp'], bytes([cap])); E.w32(S['g_fps_acc'], 0)
        for i in (0, 10, 25, 40):
            E.mu.mem_write(S['set_dyn_fps'], bytes([i])); E.mu.mem_write(S['set_dyn_sp'], b'\x01'); E.mu.mem_write(0x2DEA24, struct.pack('<H', 0))
            E.call(S['res_request_for_map']); E.w32(S['g_res_pending'], 0xFFFFFFFF)
            E.w32(S['g_res_cur'], 6); E.w32(S['g_dyn_H'], 720); seq = []
            for _ in range(6):
                E.call(S['vsync_apply']); seq.append(60 // (struct.unpack('<H', E.mem(0x1F8C98, 2))[0] or 30))
            print('    FRAME RATE %s, TARGET index %d -> controller fps %d, vblanks/frame %s' % ('60' if cap else '30', i, E.r32(S['g_dyn_fps']), seq))
    E.mu.mem_write(S['set_fps_sp'], b'\x00'); E.w32(S['g_res_cur'], 3)
    for mt, nm in ((0, 'SP'), (1, 'MP'), (2, 'MENU')):
        E.mu.mem_write(S['set_texf_sp'], b'\x01'); E.mu.mem_write(S['set_texf_mp'], b'\x02'); E.mu.mem_write(S['set_texf_menu'], b'\x03')
        E.mu.mem_write(0x2DEA24, struct.pack('<H', mt)); E.call(S['res_request_for_map']); E.w32(S['g_res_pending'], 0xFFFFFFFF)
        print('    texture filter per map type: %s -> %d' % (nm, E.mem(S['set_texfilt'], 1)[0]))
    for k in ('set_texf_sp', 'set_texf_mp', 'set_texf_menu'): E.mu.mem_write(S[k], b'\x00')
    E.mu.mem_write(0x2DEA24, struct.pack('<H', 0))
    E.mu.mem_write(S['set_dyn_sp'], b'\x00')
    # texture filter: stage 0 bilinear swizzled 2D, 1 cube, 2 linear (rect) texture, 3 point
    TSS = 0x18F180; DEV = 0x18F800
    texs = {0: (0x00000020 | (2 << 4), 0), 1: (0x00000024 | (2 << 4), 0), 2: ((2 << 4), 0x4F2CF4FF), 3: ((2 << 4), 0)}
    for st, (fmt, size) in texs.items():
        t = 0x80C40000 + st * 0x20; E.mu.mem_write(t, b'\0' * 0x20); E.w32(t + 0xC, fmt); E.w32(t + 0x10, size); E.w32(DEV + 0xBA0 + st * 4, t)
        for k, v in ((13, 2), (14, 2 if st != 3 else 1), (15, 1), (18, 1)): E.w32(TSS + st * 0x80 + k * 4, v)
    seen = []
    E.stubs[0x1862B0] = ('texflush', 1, lambda a: seen.append([tuple(E.r32(TSS + st * 0x80 + k * 4) for k in (13, 14, 15, 18)) for st in range(4)]) or 0)
    for opt in range(4):
        E.mu.mem_write(S['set_texfilt'], bytes([opt])); seen.clear(); E.call(S['tex_filter_hook'], args=[DEV])
        after = [tuple(E.r32(TSS + st * 0x80 + k * 4) for k in (13, 14, 15, 18)) for st in range(4)]
        print('    filter opt %d: during flush (mag,min,mip,aniso) %s  restored %s' % (opt, seen[0], after == [(2, 2, 1, 1), (2, 2, 1, 1), (2, 2, 1, 1), (2, 1, 1, 1)]))
    E.mu.mem_write(S['set_texfilt'], b'\x00')
    # GPU timing (PERF STATS) markers / accounting / overlay (GPU probe removed in v2.10-stable2)
    print('\n== v2.10 GPU timing (PERF STATS)')
    for a, t, n in ((0x5D4DD, 0x17FCC0, 'gm_sky'), (0x5D4E2, 0xD80C0, 'gm_prep'), (0x5D4EC, 0x5B760, 'gm_obj'), (0x5D4F6, 0x54740, 'gm_bsp1'), (0x5D4FB, 0x60560, 'gm_bsp1e'),
                    (0x5D6C7, 0x769D0, 'gm_lmap'), (0x5D7ED, 0x10C300, 'gm_bspe'), (0x5D8C1, 0x606B0, 'gm_post')):
        tgt = a + 5 + struct.unpack('<i', E.mem(a + 1, 4))[0]
        print('    CALL @%s -> %s %s' % (hex(a), n, tgt == S[n]))
    print('    JMP @0x6c460 -> scope_wrap %s' % (0x6C465 + struct.unpack('<i', E.mem(0x6C461, 4))[0] == S['scope_wrap']))
    gev = []
    E.stubs[0x181C30] = ('endvis', 1, lambda a: gev.append(('end', hex(a[0]))) or 0)
    E.stubs[0x181C00] = ('beginvis', 0, lambda a: gev.append(('begin',)) or 0)
    seen = []
    E.stubs[0x17FCC0] = ('sky', 0, lambda a: seen.append(('sky', hex(E.mu.reg_read(UC_X86_REG_ESI)))) or 0)
    for ps in (0, 1):
        E.mu.mem_write(S['set_pstats'], bytes([ps])); E.mu.mem_write(S['g_gmark'], bytes([ps])); E.w32(S['g_gm_set'], 1); gev.clear(); seen.clear()
        E.mu.reg_write(UC_X86_REG_ESI, 0x1111); E.call(S['gm_sky'])
        print('    perf_stats %d: gm_sky -> %s esp %s, timing events %s' % (ps, seen, hex(E.mu.reg_read(UC_X86_REG_ESP)), gev))
    E.mu.mem_write(S['set_pstats'], b'\x00'); E.mu.mem_write(S['g_gmark'], b'\x00')
    del E.stubs[0x17FCC0]
    # screen effect wrapper (stdcall, markers 8/9)
    gev.clear(); E.stubs[0x061AA0] = ('params', 0, lambda a: 0)
    E.mu.mem_write(S['set_pstats'], b'\x01'); E.mu.mem_write(S['g_gmark'], b'\x01'); E.w32(S['g_gm_set'], 0); E.mu.mem_write(S['g_gm_mask'], b'\0' * 12)
    E.call(0x6C460, args=[0x1234]); print('    screen effect call -> %s esp %s (want 0x50f000 after ret 4)' % (gev, hex(E.mu.reg_read(UC_X86_REG_ESP))))
    del E.stubs[0x061AA0]
    # full frames of markers then accounting 2 frames later with synthetic timestamps + TSC
    for k in ('g_gt_n', 'g_gt_span', 'g_gt_per', 'g_gt_nper', 'g_gt_frames', 'g_gt_prev', 'g_vw_cyc', 'g_gm_set'): E.w32(S[k], 0)
    for a_, n_ in pf_ids.gt_block(S): E.mu.mem_write(a_, b'\0' * 4 * n_)
    E.mu.mem_write(S['g_gm_mask'], b'\0' * 12)
    # v2.11: 26 markers / 25 fine phases (CLR SKY PREP OBJ BSP1 | FLR LGT DC1 SHD DC2 SPL | P1..P6 | PRE TR1 WAT TR2 FOG | GLOW SCOPE HUD)
    phase_us = [600, 800, 3500, 3200, 2100, 100, 300, 200, 200, 100, 100, 4000, 2000, 1500, 1000, 600, 500, 300, 1500, 800, 1200, 200, 300, 9100, 500]
    pix = [0, 900000, 0, 300000, 1200000, 0, 100000, 100000, 100000, 50000, 50000, 1500000, 1000000, 800000, 600000, 300000, 200000, 0, 600000, 300000, 500000, 100000, 100000, 1800000, 50000]
    cpu_us = [100, 200, 3400, 3000, 600, 100, 100, 100, 100, 50, 50, 300, 200, 100, 100, 100, 100, 200, 500, 300, 400, 100, 300, 400, 700]
    GN = 26
    wait_us = [0] * 24 + [600]     # HUD phase: 600 of its 700 us were a push-buffer wait
    E.w32(S['OCC_gov_tsc_us'], 1400)
    def get_vis(a):
        slot, pc, pts = a; st = slot - S['GM_SLOT0']; fs, m = st // GN, st % GN
        t = 1_000_000_000 + fs * 33_366_000 + 1000 * sum(phase_us[:m]); E.w32(pts, t); E.w32(pts + 4, 0); E.w32(pc, pix[m - 1] if m else 7)
        return 0
    E.stubs[0x1810F0] = ('getvis', 3, get_vis)
    for f in range(6):
        for m in ([m for m in range(GN) if m not in (23, 24)] if f % 2 else range(GN)):   # odd frames: no screen effect call
            E.call(S['gpu_mark'], eax=m)
        for m in range(GN):
            sl = E.r32(S['g_gm_set']) * GN + m; E.w32(S['g_gm_tsc'] + 4 * sl, 5_000_000 + 1400 * sum(cpu_us[:m]))
            if 'g_gm_wts' in S: E.w32(S['g_gm_wts'] + 4 * sl, 1400 * sum(wait_us[:m]))   # v2.11-perf28: CPU waits per phase
        E.call(S['gpu_frame'])
    print('    after 6 frames: n %d span %d per %d/%d frames %d set %d masks %s' % (E.r32(S['g_gt_n']), E.r32(S['g_gt_span']), E.r32(S['g_gt_per']), E.r32(S['g_gt_nper']),
          E.r32(S['g_gt_frames']), E.r32(S['g_gm_set']), [hex(E.r32(S['g_gm_mask'] + 4 * i)) for i in range(3)]))
    # VIS WAIT accumulates only with PERF STATS on
    vw = []
    for ps in (0, 1):
        E.mu.mem_write(S['set_pstats'], bytes([ps])); E.mu.mem_write(S['g_gmark'], bytes([ps])); E.w32(S['g_vw_cyc'], 0); E.call(S['vis_result_hook'], eax=10); vw.append(E.r32(S['g_vw_cyc']) > 0)
    print('    VIS WAIT accumulates: perf stats off %s, on %s' % tuple(vw))
    # #503 / #516: the sky + clear tiles come from the hi-Z tiles of the CPU buffer, computed once per window (occ_sky_tiles / occ_clear_tiles / occ_sky_get); the real C code runs
    import random
    ZB, VPA, OWc, OHc, VW, VH = 0x80300000, DEV + 0xB00, 256, 144, 1280, 720
    E.w32(0x192390, DEV); E.w32(S['occ_zb'], ZB); E.w32(S['occ_valid'], 1); E.w32(S['occ_win_id'], 40)
    for i, v in enumerate((0, 0, VW, VH, 0, 0x3F800000)): E.w32(VPA + 4 * i, v)
    E.mu.mem_write(S['zx0'], bytes(OHc)); E.mu.mem_write(S['zx1'], bytes([OWc - 1]) * OHc)
    RCD = 0x80340000                                                    # scratch rects: direct +0, tiles ptr +0x100, sky copy +0x200
    sg = lambda v: v - (1 << 32) if v >> 31 else v
    eax = lambda: sg(E.mu.reg_read(UC_X86_REG_EAX) & 0xffffffff)
    rects = lambda a, n: [struct.unpack('<4i', E.mem(a + 16 * i, 16)) for i in range(max(n, 0))]
    full = lambda v: [[v] * OWc for _ in range(OHc)]                    # the buffer as rows of texels: 0 = open (q 0), 1 = closed
    def setzb(Z):                                                       # a raster wrote the buffer: the tiles are stale (raster() clears hiz_ok)
        E.mu.mem_write(ZB, b''.join(struct.pack('<%dH' % OWc, *r) for r in Z)); E.w32(S['hiz_ok'], 0)
    get = lambda: (E.call(S['occ_sky_get'], args=[VPA, RCD + 0x200]), eax())[1]
    til = lambda: (E.call(S['occ_sky_tiles'], args=[RCD + 0x100]), eax())[1]
    def clr():
        E.call(S['occ_clear_tiles'], args=[RCD + 0x100]); n = eax()
        return n, rects(E.r32(RCD + 0x100), n)
    cl = lambda v, lo, hi: max(lo, min(hi, v))
    VP = [0, 0, VW, VH]                                                 # the viewport words in the device (x, y, w, h)
    SPAN = [0, OWc - 1]                                                 # the written column span of every buffer row (zx0, zx1): tiles outside it are open
    def setenv(vp, span):
        VP[:] = vp; SPAN[:] = span
        for i, v in enumerate(vp): E.w32(VPA + 4 * i, v)
        E.mu.mem_write(S['zx0'], bytes([span[0]]) * OHc); E.mu.mem_write(S['zx1'], bytes([span[1]]) * OHc)
    def boxpx(c0, r0, c1, r1):                                          # texels (inclusive, dilated + clamped) -> viewport pixels: the C conversion
        vx, vy, vw, vh = VP
        return (cl(vx + (c0 * vw) // OWc - 2, vx, vx + vw), cl(vy + (r0 * vh) // OHc - 2, vy, vy + vh), cl(vx + ((c1 + 1) * vw + OWc - 1) // OWc + 2, vx, vx + vw), cl(vy + ((r1 + 1) * vh + OHc - 1) // OHc + 2, vy, vy + vh))
    def mask_of(rs):                                                    # a pixel mask: one int (bit per column) per row
        m = [0] * VH
        for x0, y0, x1, y1 in rs:
            bits = ((1 << (x1 - x0)) - 1) << x0
            for y in range(y0, y1): m[y] |= bits
        return m
    area = lambda m: sum(bin(r).count('1') for r in m)
    uncovered = lambda need, m: any(n & ~r for n, r in zip(need, m))
    def open_tiles(Z): return [[tx < SPAN[0] // 8 or tx > SPAN[1] // 8 or any(Z[ty * 8 + j][tx * 8 + i] == 0 for j in range(8) for i in range(8)) for tx in range(32)] for ty in range(18)]
    def need_mask(ot):                                                  # every open tile, dilated one texel, in pixels (what must stay covered)
        return mask_of([boxpx(max(tx * 8 - 1, 0), max(ty * 8 - 1, 0), min(tx * 8 + 8, OWc - 1), min(ty * 8 + 8, OHc - 1)) for ty in range(18) for tx in range(32) if ot[ty][tx]])
    def exact_rects(ot):                                                # the exact tile runs, merged downward (the reference of tr_runs)
        R = []
        for ty in range(18):
            tx = 0
            while tx < 32:
                if not ot[ty][tx]: tx += 1; continue
                a = tx
                while tx < 32 and ot[ty][tx]: tx += 1
                for r in R:
                    if r[3] == ty - 1 and r[0] == a and r[2] == tx - 1: r[3] = ty; break
                else: R.append([a, ty, tx - 1, ty])
        return R
    def old_bands(Z):                                                   # the #503 mask scan's 8 full-width bands, for the area comparison
        rs = []
        lo = [r.index(0) if 0 in r else OWc for r in Z]; hi = [OWc - 1 - r[::-1].index(0) if 0 in r else -1 for r in Z]
        for b in range(8):
            y0, y1 = b * OHc // 8, (b + 1) * OHc // 8 - 1; yy0, yy1 = max(y0 - 1, 0), min(y1 + 1, OHc - 1)
            c0, c1 = min(lo[yy0:yy1 + 1]), max(hi[yy0:yy1 + 1])
            if c1 < 0: continue
            rs.append(boxpx(max(c0 - 1, 0), yy0, min(c1 + 1, OWc - 1), yy1))
        return mask_of(rs)
    def fill(Z, y0, y1, x0, x1, v):
        for y in range(y0, y1):
            Z[y][x0:x1] = [v] * (x1 - x0)
    rng = random.Random(516)
    pats = {}
    Z = full(1); fill(Z, 0, OHc, 128, OWc, 0); pats['half'] = Z                                # left half closed, right half open
    Z = full(1)
    for x in range(OWc):
        for y in range(int(30 + x * 0.35)): Z[y][x] = 0
    pats['slant'] = Z                                                                         # a slanted horizon
    Z = full(1); fill(Z, 40, 70, 100, 150, 0); fill(Z, 20, 30, 30, 45, 0); fill(Z, 100, 110, 200, 230, 0); pats['skylight'] = Z   # holes in a closed ceiling
    Z = full(1); fill(Z, 0, 72, 0, OWc, 0)
    for c, h in ((3, 3), (8, 5), (13, 2), (18, 6), (23, 4), (28, 1)): fill(Z, h * 8, 72, c * 8, c * 8 + 8, 1)   # pillars on open air above a ground
    pats['pillars'] = Z
    Z = full(1)
    for ty in range(18):
        for tx in range(32):
            if rng.random() >= 0.55: fill(Z, ty * 8, ty * 8 + 8, tx * 8, tx * 8 + 8, 0)
    pats['scatter'] = Z                                                                       # random open tiles
    pats['slant_split'] = pats['slant']                                                       # the slant in a split-screen viewport with a non-zero origin
    Z = full(1); fill(Z, 40, 100, 100, 130, 0); pats['span'] = Z                              # a narrow written span (columns 96..159): the buffer is closed, the tiles outside the span are open
    Z = full(0); k_ = 0
    for ty in range(18):
        for tx in range(32):
            if k_ < 58: fill(Z, ty * 8, ty * 8 + 8, tx * 8, tx * 8 + 8, 1)                    # 58 closed tiles = 518 of 576 open: not yet more than 90 %
            k_ += 1
    pats['open518'] = Z
    envs = {'slant_split': ((640, 360, 640, 360), (0, OWc - 1)), 'span': ((0, 0, VW, VH), (96, 159))}
    kinds = {}
    for pi, (name, Z) in enumerate(pats.items()):
        setenv(*envs.get(name, ((0, 0, VW, VH), (0, OWc - 1))))
        E.w32(S['occ_win_id'], 100 + pi); E.w32(S['hiz_ok'], 1)                               # (a stale tile set of the last pattern is still marked valid ...)
        setzb(Z); ot = open_tiles(Z); kex = len(exact_rects(ot)); need = need_mask(ot)          # ... until the raster that wrote this one cleared the mark: the sky must rebuild it
        ns = get(); sk = rects(RCD + 0x200, ns); nc, cr = clr()
        assert E.r32(S['hiz_ok']) == 1, name + ': the tiles were rebuilt'
        assert 0 < ns <= 8, '%s: sky n %d (want 1..8)' % (name, ns)
        sm, cm = mask_of(sk), mask_of(cr)
        assert not uncovered(need, sm), name + ': the sky rects cover every open tile (dilated)'
        assert not uncovered(need, cm), name + ': the clear rects cover every open tile (dilated)'
        if kex <= 8: assert ns == kex and sm == need, '%s: <= 8 exact rects: the sky is the exact cover (n %d, exact %d)' % (name, ns, kex)
        if kex <= 16: assert nc == kex and cm == need, '%s: the clear is the exact tile area (n %d, exact %d)' % (name, nc, kex)
        else: assert nc == ns and cr == sk, name + ': more than 16 exact rects: the clear takes the sky\'s'
        ob = old_bands(Z); kinds[name] = kex; tot = float(VW * VH)
        if name in ('slant', 'skylight', 'slant_split'): assert area(sm) < area(ob), '%s: sky area %d below the old bands %d' % (name, area(sm), area(ob))
        print('    sky tiles %-8s open tiles %3d exact rects %3d: sky n %d area %5.2f%% (old bands %5.2f%%), clear n %d area %5.2f%% (need %5.2f%%)' % (name, sum(map(sum, ot)), kex, ns, 100 * area(sm) / tot, 100 * area(ob) / tot, nc, 100 * area(cm) / tot, 100 * area(need) / tot))
    assert any(9 <= k <= 12 for k in kinds.values()) and any(k > 16 for k in kinds.values()), 'the patterns reach the pair merge (9-12 exact rects) and the row spans / clear fallback (> 16): %s' % kinds
    setenv((0, 0, VW, VH), (0, OWc - 1))
    Z = full(0); k_ = 0                                                 # the 90 % rule at its boundary: 57 closed tiles = 519 of 576 open (more than 90 %) -> -1 for sky and clear
    for ty in range(18):
        for tx in range(32):
            if k_ < 57: fill(Z, ty * 8, ty * 8 + 8, tx * 8, tx * 8 + 8, 1)
            k_ += 1
    E.w32(S['occ_win_id'], 150); setzb(Z); nb, ncb = get(), clr()[0]
    assert (nb, ncb) == (-1, -1), '519 of 576 tiles open: whole sky and full clear, got %s' % ((nb, ncb),)
    # once per window: the sky first computes, clr_fix after it and the sky again read the cache even when the buffer changed under it
    E.w32(S['occ_win_id'], 40); setzb(pats['half'])
    E.call(S['occ_sky_rects'], args=[VPA, RCD]); n_direct = eax(); rect_d = E.mem(RCD, 16 * max(n_direct, 0))
    n1 = get(); rect_1 = E.mem(RCD + 0x200, 16 * max(n1, 0))           # order A: the sky first, no clr_fix yet: it computes
    setzb(full(1))                                                      # poison: everything closed; a recompute would now give 0
    n2 = til(); n3 = get(); rect_3 = E.mem(RCD + 0x200, 16 * max(n3, 0)); nc3, cr3 = clr()   # clr_fix after it: cached; the sky again: cached
    E.w32(S['occ_win_id'], 41); n4 = til(); n5 = get(); nc4, _ = clr()   # order B: clr_fix first (computes, all closed -> 0), the sky hits it
    setzb(pats['half'])                                                 # open the right half again: only a recompute would see it
    n6 = get()
    E.w32(VPA + 8, 640); n7 = get()                                     # another viewport recomputes
    E.w32(VPA + 8, VW)
    assert n_direct == n1 > 0 and rect_1 == rect_d, 'direct call and the sky-first call agree'
    assert n2 == n1 and n3 == n1 and rect_3 == rect_d and nc3 == len(cr3) > 0, 'clr_fix after the sky and the sky again: the cached tiles, computed once'
    assert (n4, n5, nc4, n6) == (0, 0, 0, 0), 'next window all closed: 0 for sky and clear, and the cache holds when the buffer changes later: %s' % ((n4, n5, nc4, n6),)
    assert n7 > 0, 'another viewport recomputes'
    # 0 / -1: nothing open, mostly open (> 90 % of the tiles), no buffer, the GPU depth (hybrid)
    E.w32(S['occ_win_id'], 200); setzb(full(1)); n8 = get(); nc8, _ = clr()
    assert (n8, nc8) == (0, 0), 'all closed: no sky, no clear'
    E.w32(S['occ_win_id'], 201); Z = full(0); fill(Z, 0, 16, 0, 16, 1); setzb(Z); n9 = get(); nc9, _ = clr()
    assert (n9, nc9) == (-1, -1), 'more than 90 % of the tiles open: the whole sky and the full clear'
    E.w32(S['occ_win_id'], 202); setzb(pats['half']); E.w32(S['occ_valid'], 0); n10 = get(); E.call(S['occ_sky_rects'], args=[VPA, RCD]); rv = eax()
    assert (n10, rv) == (-1, -1), 'no culler buffer: -1'
    E.w32(S['occ_valid'], 1)
    if 'hyb_used' in S:
        E.w32(S['hyb_used'], 1); E.call(S['occ_sky_rects'], args=[VPA, RCD]); rh = eax(); E.w32(S['hyb_used'], 0)
        assert rh == -1, 'GPU depth in use: -1'
    print('    sky tiles: once per window ok (direct %d, sky-first %d, cached %d/%d, next window %d/%d/%d, other viewport %d); all closed %d/%d, mostly open %d/%d, no buffer %d/%d' % (n_direct, n1, n2, n3, n4, n5, n6, n7, n8, nc8, n9, nc9, n10, rv))
    # #592: the colour-clear decision (the real clr_hook glue + gown_clr_hook, then the real clr_fix + gown_clrfix + occ_clear_tiles; only the retail Clear body 0x1830A5 is captured)
    cleared = []
    def clr_cap(uc, addr, size, ud):
        sp = uc.reg_read(UC_X86_REG_ESP); ret = E.r32(sp + 0x40)
        a = struct.unpack('<6I', E.mem(sp + 0x44, 24)); n = a[0]
        cleared.append((n, [struct.unpack('<4i', E.mem(a[1] + 16 * i, 16)) for i in range(n)], a[2], a[3]))
        uc.reg_write(UC_X86_REG_ESP, sp + 0x40 + 4 + 0x18); uc.reg_write(UC_X86_REG_EIP, ret); uc.reg_write(UC_X86_REG_EAX, 0)
    E.mu.hook_add(UC_HOOK_CODE, clr_cap, begin=0x1830A5, end=0x1830A5)
    RTH, ZH = RCD + 0x1000, RCD + 0x1100                                # real surface headers for gown_clamp_rects: 1280 x 720 colour + D24S8 depth, scale 1.0
    for h, f in ((RTH, 0x0), (ZH, 0x2E00)): E.w32(h + 0xC, f); E.w32(h + 4, 0x1000); E.w32(h + 0x10, 1279 | (719 << 12) | (79 << 24))
    E.w32(DEV + 0x40C, RTH); E.w32(DEV + 0x410, ZH); E.w32(DEV + 0x500, 0x3F800000); E.w32(DEV + 0x504, 0x3F800000)
    def hook(di, wb, video, col, mapt=0, cine=0):
        E.mu.mem_write(S['g_wb_flag'], bytes([wb])); E.w32(0x2E3198, video); E.mu.mem_write(0x2DEA24, struct.pack('<H', mapt)); E.w32(0x2F9138, cine)
        E.w32(S['gown_clr_pend'], 0); E.mu.reg_write(UC_X86_REG_EDI, di); E.mu.reg_write(UC_X86_REG_ECX, 0xC1); E.mu.reg_write(UC_X86_REG_EDX, 0xD1)
        s0 = E.r32(S['g_clr_skip']); E.call(S['clr_hook'], args=[0] * 15 + [col])
        assert (E.mu.reg_read(UC_X86_REG_ECX), E.mu.reg_read(UC_X86_REG_EDX)) == (0xC1, 0xD1), 'clr_hook kept ECX / EDX'
        return E.mu.reg_read(UC_X86_REG_EAX), E.r32(S['gown_clr_pend']), E.r32(S['g_clr_skip']) - s0, E.mu.mem_read(S['g_wb_flag'], 1)[0]
    assert hook(0, 1, 0, 0xAB) == (0x03, 1, 1, 0), 'target 0, window begin, scene drawn: the colour clear is owed to clr_fix'
    assert hook(1, 1, 0, 0xAB)[:3] == (0xF3, 0, 0), 'target 1: stock'
    assert hook(0, 0, 0, 0xAB)[:3] == (0xF3, 0, 0), 'a clear outside window begin: stock'
    assert hook(0, 1, 1, 0xAB) == (0xF3, 0, 0, 0), 'a video plays (no sky call this window): stock'
    assert hook(0, 1, 0, 0xAB, mapt=2)[:3] == (0x03, 1, 1), 'the UI map has no exclusion any more: the clear is owed'
    assert hook(0, 1, 0, 0xAB, cine=0x2F9000)[:3] == (0x03, 1, 1), 'cinematics have no exclusion any more'
    def fix(valid, cases):
        E.w32(S['occ_valid'], valid); cleared.clear(); E.w32(S['occ_win_id'], cases[0]); cases[1]()
        E.w32(S['gown_clr_pend'], 1); E.call(S['clr_fix']); return list(cleared)
    hook(0, 1, 0, 0x55AA55)
    c_none = fix(0, (300, lambda: None))                                   # no culler buffer: the full colour clear, the colour clr_hook saw
    assert len(c_none) == 1 and c_none[0][0] == 1 and c_none[0][1][0] == (0, 0, VW, VH) and c_none[0][2] == 0xF0 and c_none[0][3] == 0x55AA55, 'no culler buffer: one full clear %s' % (c_none,)
    assert E.r32(S['gown_clr_pend']) == 0, 'clr_fix consumes the owed clear'
    E.w32(S['gown_clr_pend'], 0); cleared.clear(); E.call(S['clr_fix']); assert not cleared, 'nothing owed: no Clear'
    c_half = fix(1, (302, lambda: setzb(pats['half'])))                    # a culler buffer, the right half closed: only the open tiles
    E.w32(S['occ_win_id'], 302); exp_n, exp_rc = clr()
    assert len(c_half) == 1 and c_half[0][0] == exp_n > 0 and c_half[0][1] == [tuple(r) for r in exp_rc], 'culler tiles: one Clear over exactly occ_clear_tiles %s vs %s' % (c_half, exp_rc)
    assert not fix(1, (303, lambda: setzb(full(1)))), 'every tile closed (0): no clear at all'
    c_all = fix(1, (304, lambda: (lambda Z: (fill(Z, 0, 16, 0, 16, 1), setzb(Z)))(full(0))))   # mostly open: -1, the full clear
    assert len(c_all) == 1 and c_all[0][1][0] == (0, 0, VW, VH), 'mostly open: the full clear'
    E.w32(S['occ_valid'], 1)
    print('    clear decision: hook %s, no buffer -> full, culler tiles -> %d rect(s), all closed -> none' % ('0x03 / 0xF3 per window', exp_n))
    # #404: flare visibility in C (gpu_resolve.c vis_result / vis_poll) through the asm stub, with D3D's status call stubbed (stock code, not ours)
    vs = {'ready': True, 'cnt': 800}; keep = E.stubs[0x1810F0]
    def vget(a):
        if vs['ready']: E.w32(a[1], vs['cnt'])
        return 0 if vs['ready'] else 1
    E.stubs[0x1810F0] = ('getvis', 3, vget)
    def vread(i, exp):
        for r, v in ((UC_X86_REG_ESI, i), (UC_X86_REG_EDI, 0xE1), (UC_X86_REG_EBX, 0xB1), (UC_X86_REG_EBP, 0xB9)): E.mu.reg_write(r, v)
        E.call(S['vis_result_hook'], eax=exp)
        assert [E.mu.reg_read(r) for r in (UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBX, UC_X86_REG_EBP)] == [i, 0xE1, 0xB1, 0xB9], 'vis hook clobbered a callee-saved register'
        return E.mu.reg_read(UC_X86_REG_EAX)
    E.w32(S['g_vis_div'], 4); E.w32(S['g_vis_force'], 0); E.w32(S['g_vis_late'], 0); E.w32(S['g_vis_dbg_exp'], 0)
    ok = [vread(5, 300)]                                  # ready: 800 samples / 4
    vs['ready'] = False; vs['cnt'] = 1000
    ok += [vread(5, 50), vread(200, 50)]                   # late: id 5 reads its cache (800 / 4), id 200 (no cache) reads 0
    E.call(S['vis_poll']); ok += [E.r32(S['g_vis_late']), E.r32(S['g_vis_dbg_exp']), E.r32(S['g_vis_dbg_raw'])]
    vs['ready'] = True; E.call(S['vis_poll']); vs['ready'] = False  # the poll while ready collects id 5's report (1000)
    ok += [vread(5, 50)]
    E.w32(S['g_vis_force'], 2); ok += [vread(5, 50)]       # ini override
    print('    VIS read (ready, late, late uncached, late count, biggest test, its raw, after poll, forced): %s' % ok)
    assert ok == [200, 200, 0, 2, 300, 800, 250, 500], ok
    E.stubs[0x1810F0] = keep
    E.w32(S['g_vw_cyc'], 1400 * 300 * 6); E.w32(S['g_resolve_last_n'], 3); E.w32(S['g_res_cur'], 3)
    try: E.mu.mem_map(0xFD680000, 0x1000); E.w32(0xFD680500, 0x00011C01)   # NV2A PLL (nv2a_mhz reads it)
    except Exception: pass
    for st in range(1, STATS_TOP + 1):           # the stats levels FPS / DETAILED / (dev) DEV
        gt_save = [(a_, E.mem(a_, 4 * n_)) for a_, n_ in pf_ids.gt_block(S)]
        E.mu.mem_write(S['set_stats'], bytes([st])); E.call(S['stats_tier'])
        E.call(S['stats_build'])
        for a_, b_ in gt_save: E.mu.mem_write(a_, b_)
        print('    overlay STATS level %d:' % st)
        for l in E.mem(S['st_text'], 3072).decode('utf-16-le').split('\0')[:13]:
            if not l: break
            print('    | ' + l)
    del E.stubs[0x181C30], E.stubs[0x181C00], E.stubs[0x1810F0]
    for k in ('set_stats', 'set_pstats'): E.mu.mem_write(S[k], b'\x00')
    E.w32(S['g_resolve_last_n'], 0)

# ===== v2.7i RT7 =====
print('\n== v2.7i render target 7 (zoom blur scratch) descriptor')
E.stubs[0x184E50] = ('save', 1, None); E.w32(0x18F800, 0x1234); E.w32(S['g_force_reset'], 0)
for mode, ms, bbsize in [(2, 0, 0x4F2CF4FF), (3, 0, 0x4F2CF4FF), (3, 1, 0x9F2CF9FF), (4, 0, 0x9F43777F)]:
    E.w32(0x18F800 + 0x219C + 0x10, bbsize)
    E.w32(S['g_req_msaa'], ms); E.w32(0x18F800 + 0x2150 + 0x10, bbsize); E.call(S['res_switch'], eax=mode)
    print('  mode %d msaa %d: RT7 size %08x  depth alias %08x  screen alias %08x' % (mode, ms, E.r32(0x80200500 + 0x10), E.r32(0x80200400 + 0x10), E.r32(0x80200300 + 0x10)))
