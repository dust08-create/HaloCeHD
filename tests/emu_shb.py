#!/usr/bin/env python3
"""emu_shb.py - task 215: arena stage S3 = MEM v0 (src/gpu_arena.c mm_*) + the shadow batch (src/shd_batch.c) + owner rounds (D-geaa-13).

Halo's REAL boot code makes RT 2..6 and the mod's REAL res_halo_apply builds the arena (as tests/emu_arena.py: only the kernel's
contiguous allocator and D3D's header heap are modelled). Then:
  A. MEM v0 policy through the real mm_batch_get: fit + overflow for N = 0, 1, 8, 11, 17, 64, 100, 256 on non-mirror and mirror frames,
     rounds caps 1 / 3 / 4, 480P / 720P / 1080I, the mm_hmax table value, the two-scratch option (shb_f1 1, MM_O_SCR2); checked against a
     Python model of the owner rule and its properties (units per round, distinct cells, scratch blocks, viewports inside the draw
     header, header Data = atlas base + cell offset, swizzled R5G6B5, smallest dropped / demoted first, rounds non-decreasing in item
     order). The per-mode quarter bpp table (ar_qbpp): a row != 4 is refused at the switch (stock path, AR_ST_FAIL).
  B. clock + quarter liveness: mm_q_live in single view with a mirror and in split screen (no mirror window there, task 218), mm_window kinds.
  C. lifetimes: mm_put, a stale put, a leak at mm_frame (I4), mode switch (gen bump + header rebuild), DYN step (noq: no rebuild); the
     lifetime checks fire on SEEDED real errors (TELEM): I1 arena gone under a live grant, I2 (a) clock vs window copy, (b) ripple live
     under a mirror-frame grant, (c) a SHD-live slot, I3 a corrupted draw header at its bind; and stay 0 on every normal grant.
  D. the batch driver on Halo's REAL shadow code: the render-list loop 0x5B710 (with the F2 hook at 0x5B72C), the per-object 0x5B4A0
     (gates 0x5A9A0 / flags / 0x5A430 / 0x5AE10 hit path), the setup 0x5A860 (+ its math), the culler's shd_pre, 0x6A910 (caster
     states + RT 2 bind site), the blur 0x6A630, the receiver box 0x5AE60, Halo's receiver callback 0x62880 -> 0x6AB50 (blur skip,
     texsel, 0x1F96F8 rebind test, receiver states) and 0x7E790 (texture target -> SetTexture). MODELLED (stubs): the object table /
     lighting cache lookup 0x5ACB0 (data), the caster draw 0x5B190 (object model renderer), the BSP receiver collection 0x54430 (a fake
     that calls 0x62880 once per shadow), the receiver triangles (shd_rdraw / o3_sub), every D3D setter (logged into a state model),
     Halo's PS / VS / stencil / bitmap setters (logged), the window bind 0x7E8A0 (logged), the culler's gate (cull set).
     Checks: knob 0 = the stock sequence; batch + round caps, plain and mirror frame, 40 shadows into 128 x 256: per round ONE atlas bind
     (zeta NULL) + ONE window rebind; casters / receivers of kept shadows in walk order; receivers' SetTexture = their slot header;
     viewports / clears inside the draw header; blur from the scratch; F2: objects outside the round never reach 0x5B4A0 (counted by a
     code hook at 0x5B4A0) and the setups per window are N + 2 x kept; F3: a planned shadow whose CAST setup is suppressed is never
     received, and a round that casts nothing has no receiver walk; F1: knob 1 alternates scratch blocks 0 / 1, knob 2 pushes
     NO_OPERATION + WAIT_FOR_IDLE before each blur; F4: the D3D state model at every caster / receiver draw, batch vs stock (printed,
     the differences that are expected by design are named, any other difference FAILS).
  E. owner pad switch: owner-test builds only (OWNERTEST); absent in normal dev builds and in release.
  F. the atlas bind through D3D's REAL SetRenderTarget 0x1812C0 (push helpers stubbed): SET_SURFACE_FORMAT / PITCH / COLOR_OFFSET words
     as pushed (swizzled R5G6B5 128 x H, pitch 0x100, offset = the atlas base), one atlas bind per round.
Task 220d removes the refused swizzled B8 path. The 220c byte/order model checks ONE planned-block
clear per bound round, scratch copies and untouched bytes. F runs the real SetRenderTarget, SetViewport,
Clear and CopyRects, with driver calls and emitted clear words checked across both map sizes and frame kinds.
SHB_MEASURE=1 in the environment: only D's world, then the CAST / RECV cost per window for N = 11 / 17, R = 1 / 3 (shb_st CYC_*, the
emulator's virtual TSC = VT_CPI per instruction; works on a build without the F2 hook too, for the before / after numbers).
  G. disjoint blurred silhouettes through real Clear/CopyRects/blur/quad calls, one and two rounds, persistent poisoned memory.
     GPU pixel effects use a conservative provenance rasterizer; hardware texture-cache visibility is not simulated.
  H. real Clear and target-bind counts for 1/2/4/11/64 casters, plus removed-mode fallback.
SHB_GPU_AUDIT=1: instead run shb_gpu_audit.py's command fixture (also accepts main without MEM batch).
SHB_GPU_AUDIT_OUT=directory: save raw command words/methods there; shader/model limitations are printed.
usage: emu_shb.py build.xbe build.map"""
import sys, os, struct, random, subprocess, tempfile
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
_sy = os.path.splitext(sys.argv[2])[0] + '.syms'
if os.path.exists(_sy):
    for _l in open(_sy):
        _q = _l.split()
        if len(_q) == 3 and _q[1] == 'equ': S.setdefault(_q[0], int(_q[2], 16))
fails = []
def check(name, ok, info=''):
    print('  %-100s %s %s' % (name, 'OK' if ok else 'FAIL', info if not ok else ''))
    if not ok: fails.append(name)
GPU_AUDIT = os.environ.get('SHB_GPU_AUDIT') == '1'
if 'OCC_mm_batch_get' not in S and not GPU_AUDIT:
    print('no MEM v0 in this build'); print('FAILURES'); sys.exit(1)
TELEM = 'OCC_mm_st' in S
MEASURE = os.environ.get('SHB_MEASURE') == '1'
NEW = 'OCC_shb_nexth' in S                         # the fix round (F2 hook, F3 bit, F1 knob, MEM layout)
stock_surface_format = E.mem(0x189640,0x130)
E.call(S['apply_static_patches'])
E.kx(181, 'MmQueryStatistics', 1)
# ---- kernel / heap model (as emu_arena) ----
PHYS0, PHYS1 = 0x00800000, 0x00F00000
live = {}
def k_alloc(a):
    n, lo, hi, align, prot = a
    pages = (n + 0xFFF) & ~0xFFF; al = max(align, 0x1000); p = PHYS0
    while True:
        p = (p + al - 1) & ~(al - 1)
        if p + pages > min(PHYS1, hi + 1): return 0
        clash = [q + b for q, b in live.items() if p < q + b and q < p + pages]
        if not clash: live[p] = pages; return 0x80000000 | p
        p = max(clash)
def k_free(a): live.pop(a[0] & 0x0FFFFFFF, None); return 0
CEX, CFREE = EMU_STUB + 0xD100, EMU_STUB + 0xD110
E.w32(0x1D6728, CEX); E.w32(0x1D66DC, CFREE)
E.stubs[CEX] = ('MmAllocateContiguousMemoryEx', 5, k_alloc)
E.stubs[CFREE] = ('MmFreeContiguousMemory', 1, k_free)
HEAP = [0x80F00000]
def h_alloc(a):
    p = HEAP[0]; HEAP[0] += (a[1] + 15) & ~15; E.mu.mem_write(p, bytes(a[1])); return p
E.stubs[0x13585] = ('HeapAlloc', 2, h_alloc)
E.stubs[0x13567] = ('HeapFree', 1, lambda a: 1)
E.w32(0x192390, 0); E.w32(0x18F7F0, 0)
DEV = 0x18F800
E.w32(DEV + 0x40C, 0x80E00000); E.w32(DEV + 0x410, 0x80E00100)
for g in range(0x2E35AC, 0x2E35F0, 4): E.w32(g, 0)
sp = 0x50E000; E.mu.mem_write(sp, bytes(0x40)); E.mu.mem_write(sp + 0x13, b'\x01')
E.mu.reg_write(UC_X86_REG_EBX, 0); E.mu.reg_write(UC_X86_REG_ESP, sp)
E.mu.emu_start(0x7FD38, 0x7FE98, count=2_000_000)
E.call(S['res_boot_init'])
def put(sym, v, n=1): E.mu.mem_write(S[sym], v.to_bytes(n, 'little'))
def get(sym, n=1): return int.from_bytes(E.mem(S[sym], n), 'little')
def apply(mode):
    E.call(S['res_compute'], eax=mode); E.call(S['res_halo_apply'])
    return E.r32(S['g_res_W']), E.r32(S['g_res_H'])
E.mu.mem_write(0x2E350D, b'\x01')                  # (gm_wb's 211 re-arm at the window begin: the ripple not yet generated at SHD)
put('OCC_arena_on', 1)
W, H = apply(3)
check('720P: arena active (MEM v0 needs it)', get('OCC_arena_act') == 1)
AH = S['OCC_ar_h']; AS = S['OCC_ar_s']
def ar_va(): return E.r32(S['OCC_ar_va'])
def ar_bytes(): return E.r32(S['OCC_ar_bytes'])
def slot(i): return struct.unpack('<3I', E.mem(AS + 12 * i, 12))
def page(n): return (n + 0xFFF) & ~0xFFF
def mirror(q, mw=0):
    E.mu.mem_write(0x2FC6C4, bytes([q])); E.mu.mem_write(0x2FC6C0, struct.pack('<H', mw))
def hdr(p): return list(struct.unpack('<6I', E.mem(p, 24)))
MMS = S.get('OCC_mm_s',0)  # main's stock-only GPU audit has no MEM batch
SET_SZ = 44 if NEW else 8 + 24 + 24 * 80
def draw_of(q): return MMS + SET_SZ * q + (16 if NEW else 8)
def tex_of(q, out):
    if not NEW: return MMS + SET_SZ * q + 32 + 24 * out
    p = MMS + SET_SZ * q; nb = E.r32(p + 8); t = E.r32(p + 40)
    return t + 24 * (out if out < 16 else nb + out - 16)

# =====================================================================================================================================
# D's world: Halo's real shadow code with the modelled parts (objects, lighting cache, caster draw, BSP receivers, D3D)
# =====================================================================================================================================
OH = 0x80E40000; ODATA = OH + 0x100; OBJ0 = 0x80E41000; LT = 0x80E48000; LA = LT + 0x100; PZ = 0x80E4C000; CTX = 0x80E2E000
E.mu.mem_write(OH, bytes(0xD000))
E.w32(0x2FC6AC, OH); E.w32(OH + 0x34, ODATA)
E.w32(0x39BE18, LT); E.w32(LT + 0x34, LA)
E.mu.mem_write(LA + 0x14 + 0x5C, struct.pack('<3f', 0.0, 0.0, -1.0))       # the cached light: direction down, colour 0 (bright)
E.w32(0x2FEB88, 0xFFFF); E.mu.mem_write(0x2331D8, b'\x00')                # 0x5A9A0: no special object -> pass
E.w32(0x2F9138, PZ)                                                         # 0x5A430: [P + 9] = 0 -> the distance path
for a, v in ((0x2FEC00, 0.0), (0x2FEC0C, 0.0), (0x2FEC18, 0.0), (0x2FEC24, 5.0), (0x2FED6C, 500.0)): E.mu.mem_write(a, struct.pack('<f', v))
def world(n):
    hs = []
    for i in range(n):
        o = OBJ0 + 0x400 * i
        E.mu.mem_write(o, bytes(0x400))
        E.mu.mem_write(o + 0x50, struct.pack('<4f', float(i), 0.0, 0.0, 1.0))  # position, bounding radius
        E.mu.mem_write(o + 0x64, b'\x02')                                   # (not a unit: no +0x32C fade)
        E.w32(ODATA + 12 * i + 8, o)
        hs.append(0xE1000000 | i)
    E.mu.mem_write(0x2D1FD8, struct.pack('<H', n))
    for i, h_ in enumerate(hs): E.w32(0x2D1FDC + 4 * i, h_)
    return hs
ev = []; stm = {}; snaps = []
def S_(k, v): stm[k] = v
def tex(): return (E.r32(0x2E35BC), E.r32(0x2E35C4))
def reg(r): return E.mu.reg_read(r)
def snap(kind, h_): snaps.append((kind, h_, dict(stm)))
E.stubs[0x5ACB0] = ('lightcache', 2, lambda a: 0)                          # cache hit, entry 0
def cdraw(a):
    ev.append(('cdraw', a[0])); snap('cdraw', a[0])
    if 'real_casters' in globals(): real_casters.append((a[0],tuple(struct.unpack('<4I',E.mem(DEV+0xB00,16)))))
E.stubs[0x5B190] = ('cdraw', 1, cdraw)
E.stubs[0x7E8A0] = ('bind', 3, lambda a: (ev.append(('bind', reg(UC_X86_REG_EDI) & 0xFFFF, reg(UC_X86_REG_EAX) & 0xFF, a)), S_('bind', reg(UC_X86_REG_EDI) & 0xFFFF)) and 0)
E.stubs[0x1812C0] = ('setrt', 2, lambda a: (ev.append(('setrt', a[0], a[1])), S_('rt', a)) and 0)
E.stubs[0x1817F0] = ('setvp', 1, lambda a: (ev.append(('setvp', struct.unpack('<4I', E.mem(a[0], 16)))), S_('vp', struct.unpack('<4I', E.mem(a[0], 16)))) and 0)
E.stubs[0x181560] = ('copyrects', 5, lambda a: ev.append(('copyrects', *a)))
E.stubs[0x1830A0] = ('clear', 6, lambda a: ev.append(('clear', a[0], struct.unpack('<4i', E.mem(a[1], 16)) if a[0] else None, a[2], a[3])))
E.stubs[0x1820A0] = ('rs', 0, lambda a: S_(('rs', reg(UC_X86_REG_ECX)), reg(UC_X86_REG_EDX)))
E.stubs[0x182150] = ('tss', 1, lambda a: S_(('tss', reg(UC_X86_REG_ECX), reg(UC_X86_REG_EDX)), a[0]))
E.stubs[0x182230] = ('x182230', 1, lambda a: S_('x182230', a[0]))
E.stubs[0x182D50] = ('zenable', 1, lambda a: S_('zenable', a[0]))
E.stubs[0x182440] = ('x182440', 1, lambda a: S_('x182440', a[0]))
def vsc(a):
    r_, p, n = struct.unpack('<i', struct.pack('<I', a[0]))[0], a[1], a[2]
    for k in range(n): S_(('vsc', r_ + k), E.mem(p + 16 * k, 16))
E.stubs[0x183F90] = ('vsconst', 3, vsc)
E.stubs[0x7E5D0] = ('ps', 0, lambda a: S_('ps', E.mem(0x2FCE60, 0xF0)))
E.stubs[0x7F210] = ('stencil', 0, lambda a: S_('stencil', reg(UC_X86_REG_EBX) & 0xFFFF))
E.stubs[0x658D0] = ('vs', 3, lambda a: S_('vs', a))
E.stubs[0x804D0] = ('bitmap', 2, lambda a: S_(('tex', a[0]), ('bitmap', reg(UC_X86_REG_EAX))))
E.stubs[0x56DC0] = ('x56dc0', 0, lambda a: 0)
E.stubs[0x181950] = ('settex', 2, lambda a: (ev.append(('settex', a[0], a[1])), S_(('tex', a[0]), a[1])) and 0)
for _a, _n in ((0x1846C0, 1), (0x1845E0, 3), (0x184540, 3), (0x184700, 0)):
    E.stubs[_a] = ('quad', _n, lambda a, addr=_a: ev.append(('quad', addr)))
E.stubs[0x181520] = ('GetBackBuffer', 3, None); E.stubs[0x1849D0] = ('Release', 1, None)
E.stubs[S['OCC_shd_rdraw']] = ('shd_rdraw', 0, lambda a: 1)                 # (receiver triangles: features/shadows, emu_shadows' job)
def rdraw(a): ev.append(('rdraw', E.r32(CTX), tex())); snap('rdraw', E.r32(CTX))
E.stubs[S['o3_sub']] = ('rdraw', 3, rdraw)
CULL = set()
E.stubs[S['OCC_occ_shadow_gate']] = ('gate', 0, lambda a: 1 if E.r32(E.r32(reg(UC_X86_REG_ESP) + 4)) in CULL else 0)   # (cdecl)
RCVLOG = EMU_STUB + 0xD200
E.stubs[RCVLOG] = ('rcv', 0, lambda a: ev.append(('rcv', E.r32(reg(UC_X86_REG_EBX) - 0x34), tex())))
fake54 = '''bits 32
org 0x54430
 push esi
 mov eax, %d
 call eax
 push %d
 push %d
 push %d
 push %d
 xor ecx, ecx
 xor edx, edx
 mov eax, 0x62880
 call eax
 pop esi
 ret 8
''' % (RCVLOG, PZ, PZ + 0x100, PZ + 0x200, PZ + 0x300)
td = tempfile.mkdtemp()
_p = os.path.join(td, 'f54.asm'); open(_p, 'w').write(fake54)
subprocess.check_call(['nasm', '-f', 'bin', _p, '-o', _p + '.bin'])
E.mu.mem_write(0x54430, open(_p + '.bin', 'rb').read())
nhits = [0]
def _h4a0(uc, addr, size, ud): nhits[0] += 1
E.mu.hook_add(UC_HOOK_CODE, _h4a0, begin=0x5B4A0, end=0x5B4A0)
put('OCC_occ_valid', 1, 4)
def frame_walk():
    ev.clear(); snaps.clear(); stm.clear(); nhits[0] = 0
    E.mu.mem_write(CTX, bytes(0x48)); E.mu.mem_write(CTX + 8, b'\x01')
    E.mu.mem_write(0x2E351C, b'\x00'); E.mu.mem_write(0x1F96F8, b'\x00')
    E.call(S['shb_t_walk'] if 'shb_t_walk' in S else 0x5B710, eax=CTX)
    return list(ev)
def knob(v): put('OCC_shb_on', v)
SHB = dict(zip('WIN STOCK STK_FULL STK_B NPROBE NSLOT MISS CYC_P CYC_C CYC_R NMAXW BINDS BACK BLUR NORCV RDN SKIP NOCAST RNOB IDLE SCR2'.split(), range(21)))
def shst(k): return E.r32(S['OCC_shb_st'] + 4 * SHB[k]) if TELEM else 0

if MEASURE:
    print('== M. CAST / RECV cost per window (virtual TSC = %d per instruction; %s)' % (VT_CPI, 'F2 hook' if NEW else 'NO F2 hook: before'))
    mirror(0); CULL.clear()
    for n in (11, 17):
        world(n)
        for R, hmax in ((1, 2048), (3, 512)):
            put('OCC_mm_hmax', hmax, 2); put('OCC_shb_rmax', R)
            knob(0); n0 = E.vt_n; frame_walk(); stock = E.vt_n - n0; h0 = nhits[0]
            knob(1); frame_walk()                                   # (warm: MEM's headers for this H built outside the measured frame)
            c0 = [shst(k) for k in ('CYC_P', 'CYC_C', 'CYC_R')]; n0 = E.vt_n
            frame_walk(); tot = E.vt_n - n0
            c1 = [shst(k) for k in ('CYC_P', 'CYC_C', 'CYC_R')]
            sb = S['OCC_shb_b']; rounds = E.mem(sb + 12, 1)[0]
            d = [(b - a) for a, b in zip(c0, c1)]
            print('  N=%d R=%d (rounds %d): stock walk %d instr (%d setups); batch %d instr = %d cyc, probe %d cyc, cast %d, recv %d (cast+recv %d); setups %d'
                  % (n, R, rounds, stock, h0, tot, tot * VT_CPI, d[0], d[1], d[2], d[1] + d[2], nhits[0]))
    knob(0); put('OCC_mm_hmax', 2048, 2); put('OCC_shb_rmax', 4)
    print('MEASURED'); sys.exit(0)

if GPU_AUDIT:
    exec(open(os.path.join(os.path.dirname(__file__), 'shb_gpu_audit.py')).read())
    sys.exit(0)

# =====================================================================================================================================
B_SZ = 24 if NEW else 20; BFMT = '<HHHHHBBBBHHxxI' if NEW else '<HHHHHBBBBHI'
IT = 0x80E20000; BT = 0x80E1F000; GR = 0x80E1F100
def batch(items, rmax, opt=0):
    n = len(items)
    E.mu.mem_write(IT, b''.join(struct.pack('<HBBBB', r, f, 0, 0, 0) for r, f in items) or b'\0')
    E.mu.mem_write(BT, struct.pack(BFMT, n, 0, 0, 0, 0, 0, rmax, 0, opt, 0, 0, IT))
    E.call(S['OCC_mm_batch_get'], args=(BT, GR)); rc = E.mu.reg_read(UC_X86_REG_EAX)
    n_, kept, dem, drop, h, st, rm, rounds, _, scr, scr2, _ = struct.unpack(BFMT, E.mem(BT, B_SZ))
    its = [struct.unpack('<HBBBB', E.mem(IT + 6 * i, 6)) for i in range(n)]
    return dict(rc=rc, kept=kept, dem=dem, drop=drop, h=h, set=st, rounds=rounds, scr=scr, scr2=scr2, it=its,
                gen=struct.unpack('<HH', E.mem(GR, 4)))
def mmput(g): E.call(S['OCC_mm_put'], args=(g[0] | g[1] << 16,))
def vp_of(out):
    if out < 16: return (0, 128 * out, 128, 128)
    b, q = (out - 16) >> 2, (out - 16) & 3
    return (64 * (q & 1), 128 * b + 64 * (q >> 1), 64, 64)
def off_of(out, bpp=2):
    bb = 0x4000 * bpp
    if out < 16: return out * bb
    b, q = (out - 16) >> 2, (out - 16) & 3
    return b * bb + q * (bb // 4)
# ---- Python model of the owner rule ----
def model(items, units, rmax, scr2=False):
    n = len(items); order = sorted(range(n), key=lambda i: (items[i][0], i)); smax = 2 if scr2 else 1
    def pack(d, x):
        size = {}
        for k, i in enumerate(order): size[i] = 'drop' if k < x else 64 if k < d else 128
        r = 0; u = 0; scr = 0
        for i in range(n):
            if size[i] == 'drop': continue
            sb = size[i] == 128 and items[i][1] & 1
            cost = (1 if size[i] == 64 else 4) + (4 if sb and scr < smax else 0)
            if u + cost > units:
                if u: r += 1
                u = 0; scr = 0; cost = (1 if size[i] == 64 else 4) + (4 if sb else 0)
                if cost > units: return 99
            if sb and scr < smax: scr += 1
            u += cost
        return r + (1 if u else 0)
    if pack(0, 0) <= rmax: return 0, 0, pack(0, 0)
    if pack(n, 0) <= rmax:
        d = next(d for d in range(n + 1) if pack(d, 0) <= rmax); return d, 0, pack(d, 0)
    x = next(x for x in range(n + 1) if pack(n, x) <= rmax); return n, x, pack(n, x)

# The refused design must leave no hook, knob or format-dependent MEM storage behind.
check('220d: D3D SurfaceFormat + tables unchanged by patches; rejected format symbols absent',
      E.mem(0x189640,0x130) == stock_surface_format and
      not ({'OCC_shb_f8','shb_t_sfmt'} & S.keys()))
# Separate chip-state check, based on ch0688/ch0695b, NOT a claim that emitted words imply GPU acceptance.
def shadow_chip_legal(surface_format):
    colour,kind = surface_format & 15,surface_format >> 8 & 15
    return colour == 3 and kind in (1,2)  # proven R5G6B5 target + D3D Clear's pitched view
check('chip evidence policy: swizzled R5G6B5 allowed, swizzled B8 rejected independently of emission',
      shadow_chip_legal(0x0B070213) and not shadow_chip_legal(0x0B070219))

print('== A. MEM v0 policy (mm_batch_get)')
random.seed(215)
def run_case(N, rmax, q, label, blur_p=0.5, opt=0):
    items = [(random.randrange(0, 600), 1 if random.random() < blur_p else 0) for _ in range(N)]
    mirror(q)
    r = batch(items, rmax, opt)
    lo = page(slot(0)[1]) if q else 0
    hmax = get('OCC_mm_hmax', 2)
    bpp = 2
    h = min(hmax, 2048, (256 * 2 // bpp) if q else 2048)
    while h >= 128 and ar_bytes() - lo < 128 * bpp * h: h //= 2
    units = h // 32
    d, x, rounds = model(items, units, max(1, rmax), bool(opt & 1))
    ok = r['rc'] == 0 and r['h'] == h and r['set'] == q and r['dem'] == d - x and r['drop'] == x and r['kept'] == N - x and r['rounds'] == rounds
    order = sorted(range(N), key=lambda i: (items[i][0], i))
    dropped = {i for i in range(N) if r['it'][i][2] == 0xFF}
    at64 = {i for i in range(N) if r['it'][i][2] != 0xFF and r['it'][i][2] >= 16}
    ok_sz = dropped == set(order[:x]) and at64 == set(order[x:d])
    per = {}; bad = []; lastr = -1
    base = ar_va() & 0x0FFFFFFF
    draw = hdr(draw_of(q))
    for i in range(N):
        rk, fl, out, rnd, _ = r['it'][i]
        if out == 0xFF: continue
        if rnd < lastr: bad.append(('order', i))
        lastr = rnd
        per.setdefault(rnd, []).append((i, out))
        vx, vy, vw, vh = vp_of(out)
        if vx + vw > 128 or vy + vh > h: bad.append(('vp', i))
        t = hdr(tex_of(q, out))
        lw, lh = t[3] >> 20 & 15, t[3] >> 24 & 15
        if t[1] != base + lo + off_of(out, bpp) or (1 << lw) != vw or (1 << lh) != vh or t[3] >> 8 & 0xFF != (5 if bpp == 2 else 0) or t[4] != 0: bad.append(('hdr', i))
    for rnd, lst in per.items():
        cells = [o for _, o in lst]
        nscr = (r['scr'] >> rnd & 1) + (r['scr2'] >> rnd & 1)
        used = sum(4 if o < 16 else 1 for o in cells) + 4 * nscr
        if len(set(cells)) != len(cells) or used > units: bad.append(('round', rnd, used))
        if any((o if o < 16 else (o - 16) >> 2) < nscr for o in cells): bad.append(('scratch', rnd))
        nb128 = sum(1 for i, o in lst if o < 16 and items[i][1] & 1)
        if bool(nb128) != bool(r['scr'] >> rnd & 1) or (bool(opt & 1 and nb128 >= 2) != bool(r['scr2'] >> rnd & 1)): bad.append(('scrflag', rnd))
    dok = draw[1] == base + lo and (1 << (draw[3] >> 24 & 15)) == h and (1 << (draw[3] >> 20 & 15)) == 128 and draw[0] & 0x70000 == 0x50000 \
        and draw[3] >> 8 & 0xFF == (5 if bpp == 2 else 0)
    check('%s N=%d rmax=%d %s%s: H=%d, %d rounds, kept %d / demoted %d / dropped %d == model; sizes, cells, headers, order' %
          (label, N, rmax, 'mirror' if q else 'plain', (' 2-scratch' if opt & 1 else ''), h, r['rounds'], r['kept'], r['dem'], r['drop']),
          ok and ok_sz and not bad and dok, (r['rc'], r['h'], h, (r['dem'], r['drop'], r['rounds']), (d - x, x, rounds), bad[:4], ok_sz, dok))
    mmput(r['gen'])
    return r
for q in (0, 1):
    for N in (1, 8, 11, 17, 64, 100, 256):
        for rmax in ((1, 3) if q else (1, 4)):
            run_case(N, rmax, q, '720P')
for q in (0, 1):
    for N in (8, 17, 40):
        run_case(N, 4 if not q else 3, q, '720P F1', opt=1)
r0 = batch([], 4)
check('N = 0: granted, nothing kept, 0 rounds', r0['rc'] == 0 and r0['kept'] == 0 and r0['rounds'] == 0, r0); mmput(r0['gen'])
mirror(0)
r = batch([(100, 1)] * 11, 1)
check('720P plain: battle1-like 11 blurred shadows fit ONE round at 128 (15 + scratch)', r['rounds'] == 1 and r['dem'] == 0 and r['drop'] == 0, r); mmput(r['gen'])
r = batch([(100, 1)] * 15, 1, 1)
check('F1 knob 1 (two scratch blocks): 15 blurred at 128 x 2048 -> 13 at 128 + 2 at 64 in one round (knob 0: all 15 at 128)',
      r['rounds'] == 1 and r['dem'] == 2 and r['scr2'] == 1, r); mmput(r['gen'])
mirror(1)
r = batch([(100 + i, 1) for i in range(11)], 3)
check('720P mirror frame (8 units): 11 blurred shadows in <= 3 rounds, none dropped (mostly 64)', r['rounds'] <= 3 and r['drop'] == 0, r); mmput(r['gen'])
r1 = batch([(100 + i, 1) for i in range(11)], 3, 1)
check('F1 knob 1 on a mirror frame: same result as knob 0 (8 units never hold a second scratch: 0 cost)',
      (r1['kept'], r1['dem'], r1['drop'], r1['rounds'], r1['scr2']) == (r['kept'], r['dem'], r['drop'], r['rounds'], 0), (r1, r)); mmput(r1['gen'])
r = batch([(100 + i, 1) for i in range(11)], 1)
check('720P mirror frame, squeeze + drop (rmax 1): 8 kept at 64, the 3 smallest dropped', r['rounds'] == 1 and r['kept'] == 8 and r['drop'] == 3 and
      all(r['it'][i][2] == 0xFF for i in range(3)), r); mmput(r['gen'])
mirror(0)
put('OCC_mm_hmax', 512, 2)
run_case(20, 4, 0, '720P hmax 512 (table value)')
put('OCC_mm_hmax', 2048, 2)
for mode, nm in ((0, '480P'), (4, '1080I')):
    apply(mode)
    for N in (11, 40):
        run_case(N, 4, 0, nm); run_case(N, 3, 1, nm)
W, H = apply(3)
if 'OCC_ar_qbpp' in S:
    f0 = E.r32(S['OCC_arena_st'] + 4 * 6)
    E.mu.mem_write(S['OCC_ar_qbpp'] + 1, b'\x02'); apply(3)
    check('ar_qbpp table: a 16-bit row (2) at 720P is refused at the switch (stock quarter, AR_ST_FAIL + 1) until its stage lands',
          get('OCC_arena_act') == 0 and E.r32(S['OCC_arena_st'] + 4 * 6) == f0 + 1, (get('OCC_arena_act'), E.r32(S['OCC_arena_st'] + 4 * 6) - f0))
    E.mu.mem_write(S['OCC_ar_qbpp'] + 1, b'\x04'); W, H = apply(3)
    check('  ... row back to 4: the arena again', get('OCC_arena_act') == 1)
    # task 220g: a refused row while the arena is active AND the give-back fails (CreateTexture answers 0): the arena stays and must rebuild
    # the quarter with the 32-bit size its AR_QFMT header describes (the old code kept qb = 2: half the bytes, overran into RT 2..6)
    q4 = slot(0)[1]; f1 = E.r32(S['OCC_arena_st'] + 4 * 6)
    E.mu.mem_write(S['OCC_ar_qbpp'] + 1, b'\x02')
    E.stubs[0x180E60] = ('CreateTexFail', 7, lambda a: (E.w32(a[6], 0), 0)[1])
    W, H = apply(3)
    del E.stubs[0x180E60]
    check('ar_qbpp 2 + failed give-back: the arena stays active, AR_ST_FAIL + 1, quarter slot still the 32-bit size (not halved)',
          get('OCC_arena_act') == 1 and E.r32(S['OCC_arena_st'] + 4 * 6) == f1 + 1 and slot(0)[1] == q4 and q4 == ((W // 2 * 4 + 63) & ~63) * (H // 2),
          (get('OCC_arena_act'), E.r32(S['OCC_arena_st'] + 4 * 6) - f1, slot(0)[1], q4))
    E.mu.mem_write(S['OCC_ar_qbpp'] + 1, b'\x04'); W, H = apply(3)
    check('  ... row back to 4: still the arena, same quarter', get('OCC_arena_act') == 1 and slot(0)[1] == q4)

print('== B. clock + quarter liveness')
def qlive(): E.call(S['OCC_mm_q_live']); return E.mu.reg_read(UC_X86_REG_EAX)
seq = []
for mw, flag in ((1, 1), (0, 1)):
    mirror(flag, mw); seq.append(qlive())
check('mm_q_live: single view with a mirror: mirror window 1, main window after the drawn mirror 1', seq == [1, 1], seq)
seq = []
for mw, flag in ((0, 0), (0, 0)):
    mirror(flag, mw); seq.append(qlive())
check('mm_q_live: split screen (no mirror): P1 0, P2 0 (each window gets the whole block)', seq == [0, 0], seq)
mirror(0)
if TELEM:
    MS = S['OCC_mm_st']
    def mst(i): return E.r32(MS + 4 * i)
    SN = 10; I1, I2, I3, I4, STALE, CKF, CKW, CKK, CKM, BIND, FMIRW = range(2 * SN, 2 * SN + 11)
    PRM = 0x80E1E000
    E.call(S['OCC_mm_frame']); f0 = mst(CKF)
    for kind in (1, 0, 0):
        E.mu.mem_write(PRM, struct.pack('<H', kind)); E.call(S['OCC_mm_window'], args=(PRM,))
    check('clock: mm_frame resets the window sequence; mm_window counts windows and reads the kind (mirror windows counted, per frame too)',
          mst(CKW) == 3 and mst(CKK) == 0 and mst(CKM) >= 1 and mst(CKF) == f0 and mst(FMIRW) == 1, (mst(CKW), mst(CKK), mst(CKM), mst(FMIRW)))
    E.call(S['OCC_mm_frame'])

print('== C. lifetimes / invariants')
mirror(0)
r = batch([(5, 1), (9, 0)], 4); g1 = r['gen']
mmput(g1)
if TELEM:
    s0 = mst(STALE); mmput(g1)
    check('stale put (same handle twice) counted, nothing else', mst(STALE) == s0 + 1)
    r = batch([(5, 1)], 4); l0 = mst(I4); E.call(S['OCC_mm_frame'])
    check('I4: a grant still alive at mm_frame (no put) counted as a leak and ended', mst(I4) == l0 + 1)
    s0 = mst(STALE); mmput(r['gen'])
    check('  ... its late put is then stale', mst(STALE) == s0 + 1)
r = batch([(5, 1)], 4); gold = r['gen']
apply(0)
if TELEM: s0 = mst(STALE)
mmput(gold)
check('mode switch 720P -> 480P: the grant of the old mode is stale; the draw header is rebuilt at the next grant (128 x 1024)',
      (not TELEM or mst(STALE) == s0 + 1) and batch([(5, 1)], 4)['h'] == 1024, (TELEM and mst(STALE)))
mmput(struct.unpack('<HH', E.mem(GR, 4)))
W, H = apply(3)
r = batch([(5, 1)], 4); mmput(r['gen'])
before = E.mem(MMS, 2 * SET_SZ); gen0 = get('OCC_mm_gen', 2)
put('g_halo_noq', 1); E.call(S['res_halo_apply']); put('g_halo_noq', 0)
check('DYN step (g_halo_noq 1): no header rebuilt, no generation bump (design 2.5)', E.mem(MMS, 2 * SET_SZ) == before and get('OCC_mm_gen', 2) == gen0)
if TELEM:
    c1, c2, c3 = mst(I1), mst(I2), mst(I3)
    check('I1 / I2 / I3 stay 0 over every normal grant above (plain + mirror frames, all modes)', c1 == 0 and c2 == 0 and c3 == 0, (c1, c2, c3))
    sl6 = AS + 12 * 6
    E.mu.mem_write(sl6, struct.pack('<3I', 0x4000, 0x1000, 2))          # a slot live at SHD inside the atlas range (seeded)
    r = batch([(5, 1)], 4); mmput(r['gen'])
    check('I2 (c): a seeded SHD-live slot inside the atlas is caught', mst(I2) == c2 + 1, mst(I2))
    E.mu.mem_write(sl6, bytes(12))
    r = batch([(5, 1)], 4); mmput(r['gen'])
    check('  ... and not after it is removed', mst(I2) == c2 + 1)
    E.w32(MS + 4 * FMIRW, 1)                                            # the clock saw a mirror window, but the window copy says none
    r = batch([(5, 1)], 4); mmput(r['gen'])
    check('I2 (a): clock (mirror window begun this frame) vs mm_q_live 0 -> a plain-frame grant over the live quarter is caught', mst(I2) == c2 + 2, mst(I2))
    E.call(S['OCC_mm_frame'])
    mirror(1); E.mu.mem_write(0x2E350D, b'\x00')                        # this window's ripple already generated (0x650B9 cleared it)
    r = batch([(5, 1)], 3); mmput(r['gen'])
    check('I2 (b): a mirror-frame grant (R6 region) while the ripple is live ([0x2E350D] = 0) is caught', mst(I2) == c2 + 3, mst(I2))
    E.mu.mem_write(0x2E350D, b'\x01'); mirror(0)
    r = batch([(5, 1)], 4); put('OCC_arena_act', 0); mmput(r['gen']); put('OCC_arena_act', 1)
    check('I1: the arena gone under a live grant (arena_act 0 at its put) is caught', mst(I1) == c1 + 1, mst(I1))
    r = batch([(5, 1)], 4); mmput(r['gen'])
    d0 = draw_of(0); f_ = E.r32(d0 + 12)
    E.call(S['OCC_arena_bind'], args=(d0,)); i30 = mst(I3)
    E.w32(d0 + 12, f_ ^ 0x01000000); E.call(S['OCC_arena_bind'], args=(d0,)); E.w32(d0 + 12, f_)
    check('I3: the atlas bind of an intact draw header is clean, of a corrupted one (Format changed after the build) caught',
          i30 == c3 and mst(I3) == c3 + 1, (i30, mst(I3), c3))

print('== D. the batch driver on Halo\'s REAL shadow walk')
mirror(0)
OBJ = world(6)
CULL.clear(); CULL.add(OBJ[2])
knob(0)
evs = frame_walk(); stock_snaps = list(snaps)
check('knob 0: the stock walk: per drawn shadow bind RT 2 (DI 2) -> caster -> receivers -> window rebind; the culled one absent; every object set up',
      len([e for e in evs if e[0] == 'bind' and e[1] == 2]) == 5 and [e[1] for e in evs if e[0] == 'cdraw'] == [o for o in OBJ if o != OBJ[2]]
      and [e[1] for e in evs if e[0] == 'rcv'] == [o for o in OBJ if o != OBJ[2]] and not any(e[0] == 'setrt' for e in evs)
      and len([e for e in evs if e[0] == 'rdraw']) == 5 and nhits[0] == 6, ([e[0] for e in evs][:30], nhits[0]))
def batch_state(evs):
    sb = S['OCC_shb_b']
    n_, kept, dem, drop, h, st, rm, rounds, _, scr, scr2, itp = struct.unpack(BFMT, E.mem(sb, B_SZ))
    its = [struct.unpack('<HBBBB', E.mem(S['OCC_shb_it'] + 6 * i, 6)) for i in range(n_)]
    objs = [E.r32(S['OCC_shb_obj'] + 4 * i) for i in range(n_)]
    return dict(n=n_, kept=kept, dem=dem, drop=drop, h=h, set=st, rounds=rounds, scr=scr, scr2=scr2, its=its, objs=objs)
MORTON7 = [sum((x >> i & 1) << (2*i) for i in range(7)) for x in range(128)]
def round_memory(evs, b):
    """GPU memory model: real Clear PITCH bytes, sparse caster writes, full copy + blur output.
    Draws/DMA are modelled, not GPU-emulated. Distinct shapes + poisoned memory expose stale scratch.
    The Morton calculation is independent of mm_vp / off_of and enumerates every touched texel byte.
    Padding in the final 64-map block belongs to the round; unused BLOCKS must stay untouched.
    """
    bpp = 2
    mem = bytearray([0xA5]) * (128 * b['h'] * bpp)
    errors = []; rnd = None; vp = None; src = None; expected = {}; written = set(); cleared = set()
    before = None; allowed = set(); nclear = 0; pending = False; copied = {}; current = None
    def fail(msg):
        if len(errors) < 8: errors.append((rnd, msg))
    def block(out): return out if out < 16 else (out - 16) // 4
    def interleave(x, y):
        return MORTON7[x] | (MORTON7[y] << 1)
    def indices(v):
        x, y, w, h = v
        return [((yy >> 7) * 16384 + interleave(xx, yy & 127)) * bpp + j
                for yy in range(y, y+h) for xx in range(x, x+w) for j in range(bpp)]
    def finish():
        if rnd is None: return
        if nclear != 1: fail(('clear count', nclear))
        if any(mem[i] != before[i] for i in range(len(mem)) if i not in allowed): fail('outside round blocks changed')
    for pos, e in enumerate(evs):
        kind = e[0]
        if pending:
            if kind != 'clear': fail('clear not immediately after bind')
            pending = False
        if kind == 'setrt':
            finish()
            # The bound round may skip planned objects; get its actual index from the next caster.
            caster = next(x[1] for x in evs[pos+1:] if x[0] == 'cdraw')
            rnd = b['its'][b['objs'].index(caster)][3]
            cells = [it[2] for it in b['its'] if it[2] != 255 and it[3] == rnd]
            nscr = (b['scr'] >> rnd & 1) + (b['scr2'] >> rnd & 1)
            blocks = (sum(4 if o < 16 else 1 for o in cells) + 3) // 4
            rect = (0, 128*nscr, 128, 128*(nscr+blocks))
            # Placement must be dense at whole-block granularity, excluding the scratch prefix.
            if set(map(block, cells)) != set(range(nscr, nscr+blocks)): fail('noncontiguous planned blocks')
            lo, hi = 16384*bpp*nscr, 16384*bpp*(nscr+blocks)
            allowed = set(range(hi)); before = mem[:]; cleared = set(); written = set(); expected = {}; nclear = 0
            pending = True; copied = {}
        elif kind == 'clear':
            nclear += 1
            if rnd is None or e[1:] != (1, rect, 0xF0, 0): fail(('rect/mask/colour', e)); continue
            # Linear rows and all swizzled texel bytes must describe EXACTLY the same interval.
            swz = set(indices((0, rect[1], 128, rect[3]-rect[1])))
            if swz != set(range(lo, hi)): fail('PITCH != Morton bytes')
            mem[lo:hi] = bytes(hi-lo); cleared.update(range(lo, hi))
        elif kind == 'setvp': vp = e[1]
        elif kind == 'cdraw' and rnd is not None:
            it = b['its'][b['objs'].index(e[1])]; out = it[2]; current = e[1]
            ix = indices(vp)
            if vp != vp_of(out) or not set(ix) <= cleared: fail('caster slot not round-cleared')
            # Sparse, object-specific shape; all other pixels must remain this round's clear colour.
            image = bytearray(len(ix)); size = vp[2]
            for y in range(8, 24):
                for x in range(4 + (e[1] & 7), 20 + (e[1] & 7)):
                    for j in range(bpp): image[(y*size+x)*bpp+j] = 1 + (e[1] & 127)
            for i, v in zip(ix, image):
                if v: mem[i] = v
            expected[e[1]] = bytes(image); written.add(e[1])
        elif kind == 'copyrects' and rnd is not None:
            _, sh, rr, nr, dh, pt = e
            if rr or nr or pt: fail('copy must be entire image')
            size = 16384*bpp; so = hdr(sh)[1] - hdr(draw_of(b['set']))[1]; dst = hdr(dh)[1] - hdr(draw_of(b['set']))[1]
            if not set(range(so,so+size)) <= cleared or dst not in (0, 16384*bpp) or dst+size > lo: fail('copy outside slot/scratch')
            mem[dst:dst+size] = mem[so:so+size]
            copied[dst] = current; src = dh
        elif kind == 'settex' and e[1] == 0: src = e[2]
        elif kind == 'quad' and e[1] == 0x184700 and rnd is not None:
            # Stock blur overwrites its whole viewport with blending/depth/stencil disabled.
            # Model a full write from scratch; precise PS filtering is a hardware visual check.
            if src is None: fail('blur without source'); continue
            so = hdr(src)[1] - hdr(draw_of(b['set']))[1]
            if copied.get(so) != current: fail('scratch not fully overwritten for this shadow before blur')
            ix = indices(vp)
            if not set(ix) <= cleared: fail('blur output not round-cleared')
            # Convert scratch Morton bytes to raster order for the modelled quad.
            image = [mem[so + interleave(x,y)*bpp+j] for y in range(128) for x in range(128) for j in range(bpp)]
            for i, v in zip(ix, image): mem[i] = v
        elif kind == 'rdraw' and rnd is not None:
            it = b['its'][b['objs'].index(e[1])]; ix = indices(vp_of(it[2]))
            if it[3] != rnd or e[1] not in written or not set(ix) <= cleared: fail('receiver lacks same-round clear/write')
            if bytes(mem[i] for i in ix) != expected.get(e[1]): fail('receiver stale/mixed shape')
    finish()
    return not errors, errors

def batch_checks(label, objs_kept, mirror_frame):
    evs = frame_walk()
    b = batch_state(evs); h, st, rounds, its, objs = b['h'], b['set'], b['rounds'], b['its'], b['objs']
    draw = draw_of(st)
    binds_in = [e for e in evs if e[0] == 'setrt']
    backs = [e for e in evs if e[0] == 'bind' and e[1] == 0 and e[2] == 1]
    other_binds = [e for e in evs if e[0] == 'bind' and not (e[1] == 0 and e[2] == 1)]
    cd = [e[1] for e in evs if e[0] == 'cdraw']; rc = [e for e in evs if e[0] == 'rdraw']
    keptobjs = [objs[i] for i in range(b['n']) if its[i][2] != 0xFF]
    ok = (len(binds_in) == rounds and all(x[1] == draw and x[2] == 0 for x in binds_in) and len(backs) == rounds and not other_binds
          and cd == keptobjs and [e[1] for e in rc] == keptobjs and b['n'] == len(objs_kept) and objs == objs_kept)
    # per round: atlas bind ... casters ... window rebind ... receivers (no caster after the bind back of its round)
    seq = [e[0] if e[0] != 'bind' else 'back' for e in evs if e[0] in ('setrt', 'cdraw', 'bind', 'rdraw')]
    rs = []
    for x in seq:
        if x == 'setrt': rs.append([])
        rs[-1].append(x) if rs else None
    shape = all(r_[0] == 'setrt' and 'back' in r_ and all(y == 'cdraw' for y in r_[1:r_.index('back')]) and all(y == 'rdraw' for y in r_[r_.index('back') + 1:]) for r_ in rs)
    # receivers: SetTexture of their stage-0 texture (0x7E790 via texsel) = the slot header of their shadow
    st_ = [e for e in evs if e[0] == 'settex']
    slot_ok = all(e[2][0] == e[2][1] == tex_of(st, its[objs.index(e[1])][2]) for e in rc)
    tex_ok = all(any(t[2] == tex_of(st, its[objs.index(e[1])][2]) for t in st_) for e in rc)
    vps = [e[1] for e in evs if e[0] == 'setvp']; cls = [e for e in evs if e[0] == 'clear']
    in_ok = all(v[0] + v[2] <= 128 and v[1] + v[3] <= h for v in vps) and all(c[1] == 1 and c[2][2] <= 128 and c[2][3] <= h and c[3] == 0xF0 and c[4] == 0 for c in cls)
    restored = tex() == (AH + 24 * 2, AH + 24 * 4)
    mem_ok, mem_info = round_memory(evs, b)
    fmt_ok = all(hdr(tex_of(st, it[2]))[3] >> 8 & 0xFF == 5 for it in its if it[2] != 255)
    check('%s: ONE exact planned-block clear immediately after each bound round bind; cleared then written before every receiver; '
          'scratch fully copied before read; no outside byte touched; slot format' % label, mem_ok and fmt_ok, (mem_info, fmt_ok))
    check('%s: probe draws nothing; %d round(s): ONE atlas bind (no zeta) + ONE window rebind each, casters then receivers per round, kept shadows in walk order'
          % (label, rounds), ok and shape, (len(binds_in), len(backs), rounds, cd, [e[1] for e in rc], objs, other_binds[:2], rs[:3]))
    check('%s: receivers sample the slot (RT 2 = RT 3 global = its header, SetTexture of it); viewports / clears inside 128 x %d, colour-only 0; globals restored'
          % (label, h), slot_ok and tex_ok and in_ok and restored and len(vps) == len(cd), (slot_ok, tex_ok, in_ok, restored))
    check('%s: F2: 0x5B4A0 ran for the N probed + 2 x kept objects only (%d), the culled one never drawn'
          % (label, nhits[0]), nhits[0] == len(OBJ_CUR) + 2 * len(keptobjs) and not (set(cd) & CULL), (nhits[0], len(OBJ_CUR), len(keptobjs)))
    return evs, b
OBJ_CUR = OBJ
KEPT = [o for o in OBJ if o != OBJ[2]]
for k, nm in ((1, 'BATCH+ROUNDS'),):
    knob(k); batch_checks('knob %d %s, plain frame' % (k, nm), KEPT, 0)
# F4: the D3D state model at every caster / receiver draw, batch (knob 1) vs stock (knob 0), same objects
knob(1); batch_checks('knob 1 (state run)', KEPT, 0); batch_snaps = list(snaps)
def diffs(kind):
    a = [s for s in stock_snaps if s[0] == kind]; b = [s for s in batch_snaps if s[0] == kind]
    out = {}
    for (k1, h1, s1), (k2, h2, s2) in zip(a, b):
        for key in set(s1) | set(s2):
            if s1.get(key) != s2.get(key): out.setdefault(key, []).append((h1 & 0xFF, s1.get(key), s2.get(key)))
    return out, len(a), len(b)
def short(v): return v.hex()[:16] if isinstance(v, bytes) else v
for kind, nm in (('cdraw', 'caster draw 0x5B190'), ('rdraw', 'receiver draw 0x7A3D0')):
    dd, na, nb = diffs(kind)
    print('   F4 state at every %s, stock vs batch (%d / %d draws): %s' % (nm, na, nb,
          {str(k): [(h_, short(x), short(y)) for h_, x, y in v][:2] for k, v in sorted(dd.items(), key=str)} or 'no difference'))
    # expected by design: the bound target / viewport (atlas + slot viewport instead of RT 2 / the window), the texture headers
    # (slot / scratch headers instead of RT 2 / RT 3 and the receivers' bitmaps), the window bind case. LEFT (task file F4, console
    # crops) at the CASTER only: the receivers' blend / depth func / depth mask (0x40344 / 0x348 / 0x350 / 0x354 / 0x35C: blending is
    # off (0x6A94B) and Z off (0x6A996) with no zeta for the caster: not read), their VS constants c-81..-77 (the PREVIOUS shadow's
    # receiver projection in stock) and VS id (0x658D0's cache). The TSS of stages 0-2 are re-set by shb_cbind (F4 fix): any TSS
    # difference fails.
    exp = {'rt', 'vp', 'bind', ('tex', 0), ('tex', 1), ('tex', 2), ('tex', 3)}
    if kind == 'cdraw': exp |= {('rs', 0x40344), ('rs', 0x40348), ('rs', 0x40350), ('rs', 0x40354), ('rs', 0x4035C), 'vs'} | {('vsc', r_) for r_ in range(-81, -76)}
    other = {k: v for k, v in dd.items() if k not in exp}
    check('F4 %s: no D3D state differs from stock except by design / the listed console items%s' % (nm, '' if not other else ': ' + str(sorted(map(str, other)))),
          not other or not NEW, other)
# F2 + F3 on a frame where one planned shadow's CAST setup is suppressed (seeded: the culler gate stub answers 'hidden' in CAST only)
if NEW:
    knob(1)
    E.stubs[S['OCC_occ_shadow_gate']] = ('gate', 0, lambda a: 0)
    # seeded: a 0x5B4A0 gate that differs between walks (object flag 0x40000 set for OBJ 3 in the CAST walk only): its CAST setup is
    # never reached, so its slot is never written; the RECV walk meets it again (flag clear) and must NOT receive it
    hk = []
    o3 = E.r32(ODATA + 12 * 3 + 8)
    def _supp(uc, addr, size, ud):
        on = E.mem(S['OCC_shb_walk'], 1)[0] == 2 and E.r32(reg(UC_X86_REG_EDI)) == OBJ[3]
        E.w32(o3 + 4, 0x40000 if on else 0)
        if on: hk.append(1)
    hh = E.mu.hook_add(UC_HOOK_CODE, _supp, begin=0x5B4A0, end=0x5B4A0)
    nc0 = shst('NOCAST'); evs = frame_walk(); E.mu.hook_del(hh); E.w32(o3 + 4, 0)
    cd = [e[1] for e in evs if e[0] == 'cdraw']; rc = [e[1] for e in evs if e[0] == 'rdraw']
    mem_ok, mem_info = round_memory(evs, batch_state(evs))
    check('220c suppressed planned caster: clear uses planned slots, unwritten slot never received', mem_ok, mem_info)
    check('F3: a planned shadow whose CAST setup a gate stopped (seeded: OBJ 3) is NOT received (no unwritten slot sampled); the others are',
          hk and OBJ[3] not in cd and OBJ[3] not in rc and rc == [o for o in OBJ if o != OBJ[3]] and (not TELEM or shst('NOCAST') == nc0 + 1), (cd, rc))
    E.stubs[S['OCC_occ_shadow_gate']] = ('gate', 0, lambda a: 1 if E.r32(E.r32(reg(UC_X86_REG_ESP) + 4)) in CULL else 0)
    # a round that binds nothing: every CAST hit suppressed -> no bind back, no receiver walk
    def _supp2(uc, addr, size, ud):
        if E.mem(S['OCC_shb_walk'], 1)[0] == 2: E.w32(S['OCC_shb_nexth'], 0xFFFFFFFE)
    hh = E.mu.hook_add(UC_HOOK_CODE, _supp2, begin=0x5B72C, end=0x5B72C)
    rn0 = shst('RNOB'); evs = frame_walk(); E.mu.hook_del(hh)
    check('F3: a round where nothing was cast: no atlas bind, no window rebind, no receiver (RECV walk skipped)',
          not any(e[0] in ('setrt', 'clear', 'copyrects', 'rdraw', 'cdraw') for e in evs) and not any(e[0] == 'bind' for e in evs) and (not TELEM or shst('RNOB') == rn0 + 1),
          [e[0] for e in evs][:20])
    # F1 knob 1: two scratch blocks alternate (all 5 blurred? depends on rank: force the blur flag through a 2-round case below)
    put('OCC_shb_f1', 1); evs = frame_walk(); b = batch_state(evs)
    blur_src = [e for e in evs if e[0] == 'settex' and e[1] == 0 and e[2] in (tex_of(b['set'], 0), tex_of(b['set'], 1))]
    nbl = sum(1 for i in range(b['n']) if b['its'][i][1] & 1 and b['its'][i][2] < 16)
    srcs = [e[2] for e in blur_src]
    check('F1 knob 1: with >= 2 blurred 128 maps in a round the blurs alternate scratch blocks 0 / 1 (MEM gave the round two); else block 0',
          (nbl >= 2 and b['scr2'] & 1 and srcs[:2] == [tex_of(b['set'], 0), tex_of(b['set'], 1)]) or (nbl < 2 and set(srcs) <= {tex_of(b['set'], 0)}),
          (nbl, b['scr2'], [hex(x) for x in srcs]))
    put('OCC_shb_f1', 0)
knob(1); mirror(1)
batch_checks('knob 1, mirror frame (8 units, rounds)', KEPT, 1)
put('OCC_shb_rmax_m', 1)
batch_checks('one-round cap, mirror frame (squeeze + drop)', KEPT, 1)
put('OCC_shb_rmax_m', 3)
knob(1); mirror(0, 1); evs = frame_walk()
check('mirror WINDOW ([0x2FC6C0] = 1): the stock walk', not any(e[0] == 'setrt' for e in evs))
mirror(0)
BIG = world(40); OBJ_CUR = BIG
CULL.clear()
put('OCC_mm_hmax', 256, 2)
knob(1); evs, b = batch_checks('knob 1, 40 shadows into a 128 x 256 atlas (rounds, then demote / drop at the cap)', BIG, 0)
check('  ... setups per window: 40 probed + 2 per kept shadow (before the F2 hook: (1 + 2 x %d rounds) x 40 = %d)' % (b['rounds'], (1 + 2 * b['rounds']) * 40),
      nhits[0] == 40 + 2 * b['kept'], nhits[0])
check('  ... the case has 64 maps (demoted %d), so the rounded map-block clear was exercised' % b['dem'], b['dem'] > 0, b['dem'])
# 220c: exhaustive configured round counts, formats, map sizes and frame kinds. Force the probe's
# blur flag at MEM entry (policy/layout and all stock CAST/RECV code still execute normally).
def _blur_flags(uc, addr, size, ud):
    bt = E.r32(reg(UC_X86_REG_ESP)+4); n = int.from_bytes(E.mem(bt,2),'little'); itp = E.r32(bt+20)
    for i in range(n): E.mu.mem_write(itp+6*i+2, bytes([matrix_blur]))
hh = E.mu.hook_add(UC_HOOK_CODE, _blur_flags, begin=S['OCC_mm_batch_get'], end=S['OCC_mm_batch_get'])
for q in (0, 1):
    mirror(q); CULL.clear(); put('OCC_mm_hmax', 256, 2); knob(1)
    cap = 3 if q else 4
    for R in range(1, cap+1):
        put('OCC_shb_rmax_m' if q else 'OCC_shb_rmax', R)
        for mapsize, matrix_blur, per in ((128, 0, 2), (128, 1, 1), (64, 0, 8)):
            OBJ_CUR = world(per*R)
            evs, b = batch_checks('220c %d-bit mirror %d R%d maps %d blur %d' % (16, q, R, mapsize, matrix_blur), OBJ_CUR, q)
            check('  ... requested rounds / map size actually exercised', b['rounds'] == R and
                  all((it[2] < 16) == (mapsize == 128) for it in b['its'] if it[2] != 255), (b['rounds'], b['dem']))
    # Also exercise the absolute MEM mask limit (16), beyond the default client caps.
    put('OCC_shb_rmax_m' if q else 'OCC_shb_rmax', 16); matrix_blur = 1; OBJ_CUR = world(16)
    evs, b = batch_checks('220c %d-bit mirror %d absolute R16' % (16, q), OBJ_CUR, q)
    check('  ... all 16 scratch-mask rounds exercised', b['rounds'] == 16, b['rounds'])
# Exact command savings case: fifteen maps, plus a partial 64-map block and two scratch blocks.
mirror(0); put('OCC_shb_rmax', 1)
for size, matrix_blur, height in ((128,0,2048), (128,1,2048), (64,0,512)):
    put('OCC_mm_hmax', height, 2); OBJ_CUR = world(15)
    evs15, b15 = batch_checks('220c fifteen %d-bit maps %d blur %d' % (16,size,matrix_blur), OBJ_CUR, 0)
    check('  ... fifteen casters, ONE clear, ONE viewport per caster',
          b15['kept'] == 15 and b15['rounds'] == 1 and sum(e[0] == 'clear' for e in evs15) == 1 and
          sum(e[0] == 'setvp' for e in evs15) == 15)
put('OCC_shb_f1', 1); put('OCC_mm_hmax', 2048, 2); matrix_blur = 1; OBJ_CUR = world(3)
evs2, b2 = batch_checks('220c %d-bit two-scratch full overwrite' % (16), OBJ_CUR, 0)
check('  ... two scratch blocks actually exercised', b2['scr2'] == 1)
put('OCC_shb_f1', 0)
# Seed invalid command streams to prove the memory/order assertions can fail.
for name, broken in (
    ('missing clear', [e for e in evs if e[0] != 'clear']),
    ('extra per-slot clear', [e for e in evs for _ in range(2 if e[0] == 'clear' else 1)]),
    ('missing full scratch copy', [e for e in evs if e[0] != 'copyrects']),
    ('clear outside planned rows', [(e[0], e[1], (0,0,128,b['h']), *e[3:]) if e[0] == 'clear' else e for e in evs]),
):
    check('220c seeded %s is rejected by the byte/order model' % name, not round_memory(broken,b)[0])
E.mu.hook_del(hh)
put('OCC_shb_rmax', 4); put('OCC_shb_rmax_m', 3); mirror(0)
put('OCC_mm_hmax', 2048, 2)
OBJ = world(6); OBJ_CUR = OBJ; CULL.add(OBJ[2])
if TELEM:
    l0 = mst(I4)
    frame_walk(); frame_walk(); E.call(S['OCC_mm_frame'])
    check('the walk run twice in one frame: two grants, both put, no leak at mm_frame', mst(I4) == l0)
    E.call(S['OCC_mm_frame'])
    check('a frame with no shadow pass (walk skipped): nothing to put, no leak', mst(I4) == l0)
    check('I1 / I3 stay at their seeded counts over every batched window above (no lifetime error in the real walks)',
          mst(I1) == c1 + 1 and mst(I3) == c3 + 1, (mst(I1), mst(I3)))
put('OCC_arena_on', 0); apply(3)
knob(1); evs = frame_walk()
check('arena off: the stock walk (MM needs the arena)', get('OCC_arena_act') == 0 and not any(e[0] == 'setrt' for e in evs))
knob(0)

print('== E. owner pad switch (owner-test builds only) / absence elsewhere')
if 'OCC_shb_tick' in S:
    ABS = 0x80E1D000; orig = [0x1111, 0x2222, 0x3333, 0x4444]
    E.mu.mem_write(ABS, struct.pack('<4I', *orig))
    def tick():
        E.call(S['OCC_shb_tick'], args=(ABS,)); return E.mu.reg_read(UC_X86_REG_EAX)
    def label():
        t = E.mem(S['OCC_shb_ltext'], 160); return ''.join(chr(c) for c in struct.unpack('<80H', t)).split('\0')[0]
    put('OCC_arena_on', 0); apply(3); knob(0)
    r0 = tick(); sl = struct.unpack('<4I', E.mem(ABS, 16))
    check('owner-test build, boot: the switch takes the two A/B pad slots over (shb_pad 1 at boot), label STOCK, knob untouched',
          get('OCC_shb_padon', 4) == 1 and sl == (S['OCC_shb_rb'], S['OCC_shb_rlbl'], S['OCC_shb_lb'], S['OCC_shb_llbl']) and
          label().startswith('SHADOWS STOCK') and get('OCC_shb_on') == 0 and r0 == 0, (label(), sl))
    seq = []
    for b_ in ('OCC_shb_rb',) * 2 + ('OCC_shb_lb',) * 2:
        put(b_, 0); rq = tick(); seq.append((get('OCC_shb_on'), rq, label().split(' |')[0]))
    check('BACK+RIGHT / LEFT toggle STOCK -> BATCH 16-BIT -> STOCK; arena off requests a same-mode switch',
          [x[0] for x in seq] == [1, 0, 1, 0] and seq[0][1] == 1 and get('OCC_arena_on') == 1 and
          '16-BIT R5G6B5' in seq[0][2] and seq[1][2] == 'SHADOWS STOCK', seq)
    put('OCC_shb_pad', 0, 4); tick()
    check('shb_pad 0: the pad slots are given back, label cleared', struct.unpack('<4I', E.mem(ABS, 16)) == tuple(orig) and label() == '')
    knob(0)
else:
    check('no owner switch / label compiled in (not an owner-test build: playtest / telem pad combos stay theirs; release never has it); knob shb_on present',
          'OCC_shb_ltext' not in S and 'OCC_shb_pad' not in S and 'OCC_shb_on' in S)

print('== F. the atlas bind through D3D\'s REAL SetRenderTarget (push words) + the F1 knob 2 idle words')
put('OCC_arena_on', 1); W, H = apply(3); mirror(0)
PB = 0x80100000
E.mu.mem_write(PB, bytes(0x4000))
E.w32(0x192390, DEV)
def surf(at, data, w=1280, h=720, d0=0):
    E.w32(at + 0, d0); E.w32(at + 4, data); E.w32(at + 8, 0); E.w32(at + 0xC, 0); E.w32(at + 0x10, (0x1400 // 64 - 1) << 24 | (h - 1) << 12 | (w - 1)); E.w32(at + 0x14, 0)
BB, Z = DEV + 0x2150, DEV + 0x219C
surf(BB, 0x5520000, d0=0x010D0001); surf(Z, 0x58A4000, d0=0x010D0001)
E.w32(DEV + 0x40C, BB); E.w32(DEV + 0x410, Z); E.w32(DEV + 0x214C, 3); E.w32(DEV + 0x2B64, 0)
E.w32(DEV, PB); E.w32(DEV + 4, PB + 0x10000)
del E.stubs[0x1812C0]
E.stubs[0x188660] = ('StartPush', 1, lambda a: E.r32(DEV))
E.stubs[0x188680] = ('MakeSpace', 2, lambda a: E.r32(DEV))
E.stubs[0x189780] = ('x189780', 2, lambda a: E.r32(DEV))
E.stubs[0x182AD0] = ('x182ad0', 0, lambda a: E.mu.reg_read(UC_X86_REG_EDX))
E.stubs[0x183DB0] = ('passthrough VS', 0, None)                 # (0x182B30 runs: it pushes SET_SURFACE_FORMAT with the AA bits)
destroyed = []
E.stubs[0x184870] = ('DESTROY', 1, lambda a: destroyed.append(a[0]) or 0)
def setrt_log(uc, addr, size, ud): ev.append(('setrt', E.r32(reg(UC_X86_REG_ESP) + 4), E.r32(reg(UC_X86_REG_ESP) + 8)))
E.mu.hook_add(UC_HOOK_CODE, setrt_log, begin=0x1812C0, end=0x1812C0)
def words_between(p0, p1):
    w = struct.unpack('<%dI' % ((p1 - p0) // 4), E.mem(p0, p1 - p0)); out = []; i = 0
    while i < len(w):
        hd = w[i]; c = hd >> 18 & 0x7FF; m = hd & 0x1FFC
        if hd & 0x40000000 or c == 0: i += 1; continue
        for k in range(c):
            if i + 1 + k < len(w): out.append((m + 4 * k, w[i + 1 + k]))
        i += 1 + c
    return out
OBJ = world(3); CULL.clear(); OBJ_CUR = OBJ
knob(1); put('OCC_shb_rmax', 1); p0 = E.r32(DEV); evs = frame_walk(); p1 = E.r32(DEV)
b = batch_state(evs); draw = draw_of(b['set']); dh = hdr(draw)
ws = words_between(p0, p1); md = {}
for m, v in ws: md.setdefault(m, []).append(v)
fmt, pit, coff = md.get(0x208, [None])[0], md.get(0x20C, [None])[0], md.get(0x210, [None])[0]
print('   pushed by the atlas bind: FORMAT %s PITCH %s COLOR_OFFSET %s (draw header Data %s, Format %s)' %
      (fmt and hex(fmt), pit and hex(pit), coff and hex(coff), hex(dh[1]), hex(dh[3])))
print('   all methods', [(hex(m), hex(v)) for m, v in ws][:40])
nb = len([e for e in evs if e[0] == 'setrt' and e[1] == draw])
check('real SetRenderTarget, one round: ONE atlas bind; SET_SURFACE_PITCH = 0x01000100 (colour 0x100 = 128 x 2 B, zeta repeats it: the recover net RCV_P128)',
      nb == 1 and pit == 0x01000100, (nb, pit and hex(pit)))
check('  SET_SURFACE_FORMAT: swizzled (type 2), colour R5G6B5 (3), log2 width 7, log2 height = log2(%d); COLOR_OFFSET = the atlas base' % b['h'],
      fmt is not None and fmt >> 8 & 0xF == 2 and fmt & 0xF == 3 and fmt >> 16 & 0xFF == 7 and fmt >> 24 & 0xFF == b['h'].bit_length() - 1 and
      coff is not None and coff & 0x0FFFFFFF == dh[1] & 0x0FFFFFFF, (fmt and hex(fmt), coff and hex(coff)))
def real_copy_words(b, bpp):
    # Execute retail CopyRects, not the D stub. Its NULL-rect swizzled path must copy the ENTIRE
    # image as raw bytes via D3D's 2D blit, no Kelvin surface change, in either format.
    sh = tex_of(b['set'], next(it[2] for it in b['its'] if it[2] < 16))
    dh = tex_of(b['set'], 0)
    stub = E.stubs.pop(0x181560)
    p0 = E.r32(DEV); E.call(0x181560, args=(sh, 0, 0, dh, 0)); p1 = E.r32(DEV)
    E.stubs[0x181560] = stub
    ws = struct.unpack('<%dI' % ((p1-p0)//4), E.mem(p0,p1-p0))
    wanted = (0x108300, 1, 0x10001000, hdr(sh)[1], hdr(dh)[1], 0xC6300, 0, 0, ((16384*bpp//4096)<<16)|4096)
    check('%d-bit real CopyRects: exact whole-image byte blit (4096 x %d), no RT/viewport write or clear' % (bpp*8, 4*bpp),
          ws == wanted, [hex(x) for x in ws])
real_copy_words(b, 2)
if NEW:
    put('OCC_shb_rmax',4); put('OCC_mm_hmax', 256, 2); OBJ = world(8); OBJ_CUR = OBJ; knob(1)
    evs = frame_walk(); b = batch_state(evs)
    nb = len([e for e in evs if e[0] == 'setrt' and e[1] == draw_of(b['set'])])
    check('real SetRenderTarget, %d rounds (8 shadows into 128 x 256): one atlas bind per round' % b['rounds'], b['rounds'] >= 2 and nb == b['rounds'], (nb, b['rounds']))
    put('OCC_shb_f1', 2); p0 = E.r32(DEV); evs = frame_walk(); p1 = E.r32(DEV); put('OCC_shb_f1', 0)
    ws = words_between(p0, p1); nbl = len([e for e in evs if e[0] == 'quad']) // 9
    idle = [i for i in range(len(ws) - 1) if ws[i] == (0x100, 0) and ws[i + 1] == (0x110, 0)]
    nblur = shst('BLUR') if TELEM else None
    check('F1 knob 2: NO_OPERATION + WAIT_FOR_IDLE pushed before each blur (pairs %d, blurs %s)' % (len(idle), nblur),
          len(idle) >= 1 and (not TELEM or len(idle) == sum(1 for i in range(b['n']) if b['its'][i][1] & 1 and b['its'][i][2] < 16)), (len(idle), nblur))
    put('OCC_mm_hmax', 2048, 2)
# F2/F4: execute the DRIVER with retail RT, viewport and Clear, not independently fabricated dev+B00.
# Only push allocation, unrelated state helpers and the game/model draws remain modelled.
for addr in (0x1817F0, 0x1830A0): del E.stubs[addr]
clear_runs = []; vp_runs = []
def observe_vp(uc, addr, size, ud):
    arg = E.r32(reg(UC_X86_REG_ESP)+4)
    vp_runs.append(tuple(struct.unpack('<6I', E.mem(arg,24))))
E.mu.hook_add(UC_HOOK_CODE, observe_vp, begin=0x1817F0, end=0x1817F0)
def observe_clear(uc, addr, size, ud):
    sp = reg(UC_X86_REG_ESP); ret = E.r32(sp)
    args = struct.unpack('<6I', E.mem(sp+4,24)); p0 = E.r32(DEV)
    vp = struct.unpack('<6I', E.mem(DEV+0xB00,24))
    rect = struct.unpack('<4i', E.mem(args[1],16)) if args[0] else None
    rnd = get('OCC_shb_round')
    def returned(uc, addr, size, ud):
        clear_runs.append((rnd, args, rect, vp, words_between(p0,E.r32(DEV))))
        E.mu.hook_del(handle)
    if ret != EMU_RET: handle = E.mu.hook_add(UC_HOOK_CODE, returned, begin=ret, end=ret)
E.mu.hook_add(UC_HOOK_CODE, observe_clear, begin=0x1830A0, end=0x1830A0)
# Read-only observer: each real viewport setter must have updated the driver's CPU shadow before a caster.
real_casters = []
def emitted_coverage(run, b):
    rnd, args, rect, vp, ws = run
    cells = [it[2] for it in b['its'] if it[2] != 255 and it[3] == rnd]
    nscr = (b['scr'] >> rnd & 1) + (b['scr2'] >> rnd & 1)
    blocks = (sum(4 if o < 16 else 1 for o in cells)+3)//4
    y0, y1 = nscr*128, (nscr+blocks)*128
    md = {}
    for m,v in ws: md.setdefault(m,[]).append(v)
    swz_format = (b['h'].bit_length()-1)<<24 | 7<<16 | 0x213
    ok = (args[0] == 1 and args[2:] == (0xF0,0,0x3F800000,0) and rect == (0,y0,128,y1) and
          vp == (0,0,128,b['h'],0,0x3F800000) and
          md.get(0x208) == [(swz_format & ~0x200)|0x100, swz_format] and
          all(shadow_chip_legal(v) for v in md.get(0x208,[])) and
          md.get(0x1D98) == [127<<16] and md.get(0x1D9C) == [((y1-1)<<16)|y0] and
          md.get(0x1D8C) == [0] and md.get(0x1D90) == [0] and md.get(0x1D94) == [0xF0])
    # Apply the EMITTED inclusive PITCH bounds to sentinel bytes; compare with independently enumerated Morton blocks.
    memory = bytearray([0xA5]) * (256*b['h'])
    for hword,vword in zip(md.get(0x1D98,[]),md.get(0x1D9C,[])):
        x0,x1 = hword & 65535,hword >> 16; top,bottom = vword & 65535,vword >> 16
        for y in range(top,bottom+1):
            a,z = (y*128+x0)*2,(y*128+x1+1)*2
            memory[a:z] = bytes(z-a)
    expected = {2*(16384*block + MORTON7[x] + 2*MORTON7[y])+j
                for block in range(nscr,nscr+blocks) for y in range(128) for x in range(128) for j in (0,1)}
    touched = {i for i,v in enumerate(memory) if v != 0xA5}
    return ok and touched == expected, (rnd,rect,vp,{hex(m):v for m,v in md.items()},len(touched),len(expected))
def real_frame(label, mapsize=None, skip_first=False, unbound=False):
    clear_runs.clear(); vp_runs.clear(); real_casters.clear(); E.w32(DEV,PB)
    E.w32(DEV+0x40C,BB); E.w32(DEV+0x410,Z)
    # Start with a stale 64 viewport. Only real SetRenderTarget -> real SetViewport may repair it.
    E.mu.mem_write(DEV+0xB00,struct.pack('<6I',64,64,64,64,0,0x3F800000))
    suppressed = []
    def suppress(uc, addr, size, ud):
        cast = get('OCC_shb_walk') == 2
        it = S['OCC_shb_it']; n = get('OCC_shb_n',2)
        rnd = get('OCC_shb_round')
        planned = [i for i in range(n) if E.mem(it+6*i+3,1)[0] != 255 and E.mem(it+6*i+4,1)[0] == rnd]
        first = planned[0] if planned else -1
        obj = E.r32(reg(UC_X86_REG_EDI)); idx = (obj & 65535)
        flag = cast and (unbound or skip_first and idx == first)
        E.w32(E.r32(ODATA+12*idx+8)+4,0x40000 if flag else 0)
        if flag: suppressed.append(obj)
    h = E.mu.hook_add(UC_HOOK_CODE,suppress,begin=0x5B4A0,end=0x5B4A0) if skip_first or unbound else None
    evs = frame_walk(); b = batch_state(evs)
    if h is not None: E.mu.hook_del(h)
    for i in range(len(OBJ_CUR)): E.w32(E.r32(ODATA+12*i+8)+4,0)
    checks = [emitted_coverage(run,b) for run in clear_runs]
    bound = len([e for e in evs if e[0] == 'setrt'])
    caster_ok = all(vp == vp_of(b['its'][b['objs'].index(obj)][2]) for obj,vp in real_casters)
    ok = (bound == len(clear_runs) and all(c[0] for c in checks) and caster_ok and
          (bound == 0 if unbound else bound == b['rounds']) and
          (not skip_first or suppressed) and not (set(suppressed) & {e[1] for e in evs if e[0] == 'rdraw'}))
    # SetRenderTarget itself supplies one full-atlas viewport; adapter supplies exactly one slot viewport per caster.
    ok &= len(vp_runs) == bound + len(real_casters)
    if mapsize: ok &= all((it[2]<16) == (mapsize==128) for it in b['its'] if it[2]!=255)
    check('220d REAL RT/VP/Clear '+label+': exact words, one clear/bind, restored FORMAT, sentinel bytes, slot VP',
          ok, (bound,b['rounds'],len(clear_runs),[x[1] for x in checks if not x[0]],caster_ok,len(vp_runs)))
    return b,clear_runs[:]
hh = E.mu.hook_add(UC_HOOK_CODE,_blur_flags,begin=S['OCC_mm_batch_get'],end=S['OCC_mm_batch_get'])
for q in (0,1):
    mirror(q); CULL.clear(); put('OCC_mm_hmax',256,2); knob(1)
    for R in range(1,(3 if q else 4)+1):
        put('OCC_shb_rmax_m' if q else 'OCC_shb_rmax',R)
        for size,matrix_blur,per in ((128,0,2),(128,1,1),(64,0,8)):
            OBJ_CUR = world(per*R)
            b,_ = real_frame('mirror %d R%d map%d blur%d'%(q,R,size,matrix_blur),size)
            check('  ... real-driver requested round count',b['rounds']==R,b['rounds'])
            if size == 64: real_frame('mirror %d R%d missing first quadrant'%(q,R),64,skip_first=True)
        matrix_blur = 0; OBJ_CUR = world(8*R-1)
        b,_ = real_frame('mirror %d R%d 64-map partial final block'%(q,R),64)
        check('  ... partial final block and requested rounds exercised',b['rounds']==R and
              sum(it[2]!=255 for it in b['its']) % 4 == 3,(b['rounds'],b['kept']))
        # Mixed 128/64: highest-ranked final object keeps 128, smaller objects demote.
        matrix_blur = 0; OBJ_CUR = world(8*R-3)
        b,_ = real_frame('mirror %d R%d mixed 128/64'%(q,R))
        sizes = {it[2]<16 for it in b['its'] if it[2]!=255}
        check('  ... mixed sizes actually exercised',sizes=={False,True},sizes)
    put('OCC_shb_rmax_m' if q else 'OCC_shb_rmax',16); matrix_blur=1; OBJ_CUR=world(16)
    real_frame('mirror %d absolute R16'%q,128)
    real_frame('mirror %d no caster/no clear'%q,unbound=True)
# Regression sensitivity: execute real SetViewport(64x64) then real Clear(full planned band).
# This is the reviewed bad ordering: it must emit a clipped 64x64 clear and FAIL coverage.
E.mu.hook_del(hh)
mirror(0); put('OCC_shb_rmax',1); OBJ_CUR=world(8)
b = real_frame('seed setup: all 64 maps',64)[0]
VPBUF,RCBUF=0x80E1D000,0x80E1D100
E.call(0x1812C0,args=(draw_of(0),0))
E.mu.mem_write(VPBUF,struct.pack('<6I',64,64,64,64,0,0x3F800000))
E.call(0x1817F0,args=(VPBUF,))
E.mu.mem_write(RCBUF,struct.pack('<4i',0,0,128,256))
clear_runs.clear(); p0=E.r32(DEV)
E.call(0x1830A0,args=(1,RCBUF,0xF0,0,0x3F800000,0))
seed=(get('OCC_shb_round'),(1,RCBUF,0xF0,0,0x3F800000,0),(0,0,128,256),
      tuple(struct.unpack('<6I',E.mem(DEV+0xB00,24))),words_between(p0,E.r32(DEV)))
md=dict(seed[4])
check('F2 seed: real 64 VP clips real Clear to 8192 bytes; emitted-word coverage rejects it',
      md.get(0x1D98)==(127<<16|64) and md.get(0x1D9C)==(127<<16|64) and
      md.get(0x1D94)==0xF0 and not emitted_coverage(seed,b)[0],seed)
check('F4: RT, viewport and Clear under test have no stubs',
      not ({0x1812C0,0x1817F0,0x1830A0} & E.stubs.keys()))
check('nothing destroyed by the atlas binds (refcounts of the window target untouched)', not destroyed, destroyed)
# 220e independent review: observe actual commands, then execute their memory effects.
# Unicorn executes x86, not NV2A pixels. The support rasterizer below tracks provenance,
# not colour precision/cache visibility; these remain a console gate.
print('== G. 220e disjoint blurred silhouettes, real Clear/CopyRects/stock blur')
from collections import Counter
for addr in (0x181560, 0x1846C0, 0x1845E0, 0x184540, 0x184700):
    E.stubs.pop(addr, None)
trace = []; audit_calls = Counter(); audit_active = False
# Read-only entry/return observers; no replacement of the routine being checked.
def audit_observer(addr, nargs, label):
    def entry(uc, at, size, ud):
        if not audit_active: return
        audit_calls[label] += 1
        sp = reg(UC_X86_REG_ESP); ret = E.r32(sp); p0 = E.r32(DEV)
        args = struct.unpack('<%dI'%nargs, E.mem(sp+4,4*nargs)) if nargs else ()
        obj = E.r32(CTX); rnd = get('OCC_shb_round')
        vp = tuple(struct.unpack('<4I', E.mem(DEV+0xB00,16)))
        textures = tuple(stm.get(('tex',i),0) for i in range(4))
        constants = tuple(stm.get(('vsc',-81+i),b'') for i in range(8))
        def returned(uc, at, size, ud):
            trace.append((label,args,words_between(p0,E.r32(DEV)),obj,rnd,vp,textures,constants,
                          (E.r32(DEV)-p0)//4))
            E.mu.hook_del(handle)
        handle = E.mu.hook_add(UC_HOOK_CODE,returned,begin=ret,end=ret)
    E.mu.hook_add(UC_HOOK_CODE,entry,begin=addr,end=addr)
for addr,nargs,label in ((0x1812C0,2,'rt'),(0x1817F0,1,'vp'),(0x1830A0,6,'clear'),
                         (0x181560,5,'copy'),(0x1846C0,1,'begin'),(0x1845E0,3,'uv'),
                         (0x184540,3,'xy'),(0x184700,0,'end')):
    audit_observer(addr,nargs,label)
# Caster draws are the existing synthetic object renderer; its only new effect is sparse pixels.
def caster_observer(uc,at,size,ud):
    if audit_active:
        trace.append(('caster',(),[],E.r32(CTX),get('OCC_shb_round'),
                      tuple(struct.unpack('<4I',E.mem(DEV+0xB00,16))),(),(),0))
E.mu.hook_add(UC_HOOK_CODE,caster_observer,begin=0x5B190,end=0x5B190)
def review_run(n,height,roundcap,suppressed=()):
    global OBJ_CUR, matrix_blur, audit_active
    mirror(0); CULL.clear(); knob(1); put('OCC_shb_f1',0)
    put('OCC_mm_hmax',height,2); put('OCC_shb_rmax',roundcap)
    OBJ_CUR=world(n); matrix_blur=1
    h=E.mu.hook_add(UC_HOOK_CODE,_blur_flags,begin=S['OCC_mm_batch_get'],end=S['OCC_mm_batch_get'])
    E.w32(DEV,PB); E.w32(DEV+0x40C,BB); E.w32(DEV+0x410,Z)
    E.mu.mem_write(DEV+0xB00,struct.pack('<6I',64,64,64,64,0,0x3F800000))
    trace.clear(); audit_calls.clear(); audit_active=True
    def suppress(uc,addr,size,ud):
        i=E.r32(reg(UC_X86_REG_EDI))&65535
        E.w32(E.r32(ODATA+12*i+8)+4,0x40000 if get('OCC_shb_walk')==2 and i in suppressed else 0)
    hs=E.mu.hook_add(UC_HOOK_CODE,suppress,begin=0x5B4A0,end=0x5B4A0) if suppressed else None
    evs=frame_walk()
    if hs is not None: E.mu.hook_del(hs)
    for i in suppressed: E.w32(E.r32(ODATA+12*i+8)+4,0)
    audit_active=False; E.mu.hook_del(h)
    return batch_state(evs),list(trace),dict(audit_calls),list(evs)
def ghost_support(b,stream,seed=None):
    # Real clear inclusive PITCH coordinates and real 2D blit addresses drive a
    # persistent poisoned Morton atlas. Four real blur transforms supply taps.
    base=hdr(draw_of(b['set']))[1]
    pixels=[1<<30]*(128*b['h']); errors=[]; outputs={}; scratch_checks=0
    shapes=[(12,16,24,28),(92,88,104,100),(36,96,48,108),(88,24,100,36)]
    def idx(x,y): return (y>>7)*16384+MORTON7[x]+2*MORTON7[y&127]
    def support(shape):
        x0,y0,x1,y1=shape
        return {(x,y) for y in range(y0-1,y1+1) for x in range(x0-1,x1+1)}
    quad=[]
    for event in stream:
        label,args,ws,obj,rnd,vp,textures,constants,_=event
        if label=='begin': quad=[]
        if label in ('uv','xy'): quad.append((label,args))
        if label=='clear':
            if seed=='omit round2 clear' and rnd==1: continue
            md=dict(ws); hor,ver=md[0x1D98],md[0x1D9C]
            for y in range(ver&65535,(ver>>16)+1):
                for x in range(hor&65535,(hor>>16)+1): pixels[y*128+x]=0
        elif label=='caster':
            j=b['objs'].index(obj); shape=shapes[j%4]; bit=1<<j
            for y in range(shape[1],shape[3]):
                for x in range(shape[0],shape[2]): pixels[idx(vp[0]+x,vp[1]+y)] |= bit
        elif label=='copy':
            if seed=='omit copy' and obj==b['objs'][1]: continue
            # Decode exact NV_IMAGE_BLIT subchannel 3 packets; raw byte copy,
            # with no invented source/destination from the intended slot ids.
            # First packet: colour format, pitches, source and destination offsets.
            # Second packet: source point, destination point, width/height.
            assert len(ws)==7 and ws[0]==(0x300,1)
            pitch=ws[1][1]; src=ws[2][1]; dstaddr=ws[3][1]
            srcpt,dstpt,extent=(x[1] for x in ws[4:])
            assert srcpt==dstpt==0 and pitch==0x10001000
            so=(src-base)//2; dst=(dstaddr-base)//2
            nbytes=(extent&65535)*(extent>>16)
            if seed=='partial copy' and obj==b['objs'][1]: nbytes//=2
            pixels[dst:dst+nbytes//2]=pixels[so:so+nbytes//2]
        elif label=='end':
            j=b['objs'].index(obj); bit=1<<j
            wanted=[]
            for u,v,x,y in ((0,0,0xBF810000,0x3F810000),(1,0,0x3F7E0000,0x3F810000),
                            (1,1,0x3F7E0000,0xBF7E0000),(0,1,0xBF810000,0xBF7E0000)):
                wanted += [('uv',(4,u,v)),('xy',(0,x,y))]
            if quad!=wanted: errors.append(('unexpected real quad',quad)); continue
            # The REAL stock blur binds the same scratch on all four stages;
            # its constants are four +/- half-texel transforms, not identity.
            if len(set(textures))!=1: errors.append('four blur textures differ'); continue
            vals=[struct.unpack('<4f',v) for v in constants]
            offsets={(vals[k][3],vals[k+1][3]) for k in range(0,8,2)}
            if offsets!={(x/256,y/256) for x in (-1,1) for y in (-1,1)}:
                errors.append(('unexpected real blur taps',offsets)); continue
            so=(hdr(textures[0])[1]-base)//2
            expected=support(shapes[j%4]); image=[]
            # At pixel x the actual quad UV is (x+.5)/128. Bilinear
            # samples at +/- .5 texel have positive support in x-1,x,x+1.
            # OR tracks every possible contributing caster; no zeroing shortcut.
            for y in range(128):
                for x in range(128):
                    value=0
                    for dy in (-1,0,1):
                        for dx in (-1,0,1):
                            xx,yy=x+dx,y+dy
                            if 0<=xx<128 and 0<=yy<128: value |= pixels[so+idx(xx,yy)]
                    image.append(value)
                    if value & ~bit or (value and (x,y) not in expected): errors.append(('foreign blur support',rnd,j,x,y,value))
                    if pixels[so+idx(x,y)] & ~bit: errors.append(('foreign scratch',rnd,j,x,y))
            scratch_checks+=1
            for y in range(128):
                for x in range(128): pixels[idx(vp[0]+x,vp[1]+y)]=image[y*128+x]
            outputs[(rnd,j)]=(vp,bit,expected)
            # Check BOTH finished maps after every subsequent blur, not just when
            # each one is first produced (catches writes into an earlier slot).
            for (rr,jj),(vv,bb,extent) in outputs.items():
                if rr!=rnd: continue
                actual={(x,y):pixels[idx(vv[0]+x,vv[1]+y)] for y in range(128) for x in range(128)
                        if pixels[idx(vv[0]+x,vv[1]+y)]}
                if set(actual)!=extent or any(v!=bb for v in actual.values()): errors.append(('slot ghost/extent',rr,jj))
    return not errors and scratch_checks==sum(e[0]=='caster' for e in stream), errors[:5]
# A 512-row grant packs three maps + scratch. Suppress its third CAST in
# each round using the existing supported no-caster path: exactly A/B then C/D
# execute, in identical slots 1/2, with the SAME scratch 0 across both rounds.
for n,height,roundcap,suppressed in ((2,512,1,()),(6,512,2,(2,5))):
    b,stream,counts,events=review_run(n,height,roundcap,suppressed)
    actual=n-len(suppressed)
    ok,why=ghost_support(b,stream)
    if roundcap==2: ok &= [it[2] for it in b['its'][:2]] == [it[2] for it in b['its'][3:5]]
    check('220e ghost: %d disjoint casters, %d round(s), reused slots, no foreign slot/scratch texel'%(actual,b['rounds']),
          ok and b['rounds']==roundcap and counts.get('copy')==actual and counts.get('end')==actual,why)
    for seed in ('omit copy','partial copy')+ (('omit round2 clear',) if roundcap==2 else ()):
        check('220e ghost sensitivity: '+seed,not ghost_support(b,stream,seed)[0])
check('220e real-call guard: clear internals, viewport, CopyRects, stock blur and quad APIs have no stubs',
      not ({0x1830A0,0x1830E5,0x1817F0,0x181560,0x6A630,0x1846C0,0x1845E0,0x184540,0x184700}&E.stubs.keys()))
# Count the window bind through the retail wrapper too, not D's bind stub.
E.stubs.pop(0x7E8A0,None)
E.w32(0x2E35A4,BB); E.w32(0x2E35A8,Z)
E.mu.mem_write(0x2FC6F4,struct.pack('<4H',0,0,720,1280))
def observe_bind(uc,addr,size,ud):
    sp=reg(UC_X86_REG_ESP)
    ev.append(('bind',reg(UC_X86_REG_EDI)&65535,reg(UC_X86_REG_EAX)&255,
               struct.unpack('<3I',E.mem(sp+4,12))))
E.mu.hook_add(UC_HOOK_CODE,observe_bind,begin=0x7E8A0,end=0x7E8A0)
print('== H. 220e clear/bind counts with REAL setters (128x2048, caps 4)')
for n in (1,2,4,11,64):
    b,stream,counts,events=review_run(n,2048,4)
    perround=[]
    for rnd in range(b['rounds']):
        selected=[e for e in stream if e[4]==rnd]
        perround.append((sum(e[0]=='caster' for e in selected),sum(e[0]=='clear' for e in selected),sum(e[0]=='rt' and e[1][0]==draw_of(b['set']) for e in selected)))
    print('220e COUNTS N=%d kept=%d demoted=%d rounds=%d per-round(casters,clears,atlas binds)=%s backs=%d copies=%d blur=%d words=%d methods=%d'%
          (n,b['kept'],b['dem'],b['rounds'],perround,sum(e[0]=='bind' for e in events),counts.get('copy',0),counts.get('end',0),
           (E.r32(DEV)-PB)//4,len(words_between(PB,E.r32(DEV)))))
    check('220e N%d: one real Clear, atlas bind and window bind per bound round'%n,
          all(c==r==1 for _,c,r in perround) and sum(e[0]=='bind' for e in events)==b['rounds']
          and counts['rt']==2*b['rounds'])
for value in (2,3,255):
    knob(value); OBJ_CUR=world(2); events=frame_walk()
    check('220e removed shb_on mode %d takes stock (no atlas/copy)'%value,
          not any(e[0] in ('copyrects',) or e[0]=='setrt' and e[1]==draw_of(0) for e in events)
          and sum(e[0]=='cdraw' for e in events)==2)
knob(0)
print('ALL OK' if not fails else 'FAILURES')
sys.exit(bool(fails))
