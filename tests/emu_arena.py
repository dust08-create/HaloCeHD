#!/usr/bin/env python3
"""emu_arena.py - task 211: the offscreen arena, stage S2 (src/gpu_arena.c; design docs/modules/memory.md 9.1 / R+).

Halo's REAL boot code makes RT 2..6 (0x7FD38..0x7FE98) and the mod's REAL res_halo_apply makes the quarter, through Halo's
statically linked D3D (CreateTexture 0x180E60, GetSurfaceLevel 0x184B60, Release 0x1849D0 and its destroy 0x184870). Only the
kernel / heap underneath are modelled: MmAllocateContiguousMemoryEx / MmFreeContiguousMemory (whole pages, alignment kept, every
live block recorded) and D3D's header heap. So the byte counts below are D3D's own requests, not this test's arithmetic.

Checks: knob 0 = the stock path (no arena, same D3D calls); knob 1 per mode (480P, 480P WIDE, 720P, 1080I): every header Halo reads
equals D3D's own header for that target except Data / references, the layout (overlap only between slots with disjoint live phases,
page-aligned offsets, 16 KB base, render pitch >= 64), the memory table (live kernel bytes stock vs arena: net <= 0), mode cycling
without leaks, knob back to 0 = the stock textures again, a same-mode request applies a knob change, the refusal when a stock target is
still referenced (nothing released), the allocator API (ar_place / ar_hdr), the ripple re-arm at window begin (gm_wb) and, on telem
builds, the bind counters / bytes-in-use through rt74_srt.
usage: emu_arena.py build.xbe build.map"""
import sys, os, struct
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
    print('  %-86s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
if 'OCC_arena_switch' not in S:
    print('no arena in this build (OCC_arena_switch missing)'); print('FAILURES'); sys.exit(1)
TELEM = 'OCC_arena_bind' in S
E.call(S['apply_static_patches'])
E.kx(181, 'MmQueryStatistics', 1)

# ---- kernel / heap model -----------------------------------------------------------------------------------------------------
PHYS0, PHYS1 = 0x00800000, 0x00F00000            # physical window handed out (VA = 0x80000000 | phys, inside the emulator's map)
live = {}                                         # phys -> page-rounded bytes
REFUSE = [None]                                   # a request size the kernel refuses (allocation-failure check)
allocs = []
def k_alloc(a):
    n, lo, hi, align, prot = a
    allocs.append((n, align, hex(hi), hex(prot)))
    if n == REFUSE[0]: return 0
    pages = (n + 0xFFF) & ~0xFFF; al = max(align, 0x1000); p = PHYS0
    while True:
        p = (p + al - 1) & ~(al - 1)
        if p + pages > min(PHYS1, hi + 1): return 0
        clash = [q + b for q, b in live.items() if p < q + b and q < p + pages]
        if not clash: live[p] = pages; return 0x80000000 | p
        p = max(clash)
frees = []
def k_free(a):
    p = a[0] & 0x0FFFFFFF
    frees.append(p)
    if p not in live: bad_free.append(hex(a[0]))
    live.pop(p, None); return 0
bad_free = []
CEX, CFREE = EMU_STUB + 0xD100, EMU_STUB + 0xD110
E.w32(0x1D6728, CEX); E.w32(0x1D66DC, CFREE)
E.stubs[CEX] = ('MmAllocateContiguousMemoryEx', 5, k_alloc)
E.stubs[CFREE] = ('MmFreeContiguousMemory', 1, k_free)
HEAP = [0x80F00000]
def h_alloc(a):
    p = HEAP[0]; HEAP[0] += (a[1] + 15) & ~15; E.mu.mem_write(p, bytes(a[1])); return p
E.stubs[0x13585] = ('HeapAlloc', 2, h_alloc)
destroyed = []
E.stubs[0x13567] = ('HeapFree', 1, lambda a: destroyed.append(a[0]) or 1)
E.w32(0x192390, 0)                               # (no device: D3D's destroy skips BlockOnResource; nothing is in flight)
E.w32(0x18F7F0, 0)
DEV = 0x18F800
E.w32(DEV + 0x40C, 0x80E00000); E.w32(DEV + 0x410, 0x80E00100)   # D3D's render target / zeta: the back buffer (not an RT 2..6)
def kbytes(): return sum(live.values())

# ---- Halo's boot: RT 2..6 exactly as rasterizer_initialize makes them ---------------------------------------------------------
for g in range(0x2E35AC, 0x2E35F0, 4): E.w32(g, 0)
sp = 0x50E000; E.mu.mem_write(sp, bytes(0x40)); E.mu.mem_write(sp + 0x13, b'\x01')
E.mu.reg_write(UC_X86_REG_EBX, 0); E.mu.reg_write(UC_X86_REG_ESP, sp)
E.mu.emu_start(0x7FD38, 0x7FE98, count=2_000_000)
RT = [(0x2E35BC, 1, 'RT2'), (0x2E35C4, 1, 'RT3'), (0x2E35CC, 1, 'RT4'), (0x2E35D4, 1, 'RT5'), (0x2E35DC, 4, 'RT6')]
def hdr(p, n=6): return list(struct.unpack('<%dI' % n, E.mem(p, 4 * n)))
stock = {}
for g, lv, nm in RT:
    t = E.r32(g); stock[nm] = (hdr(t, 5), [hdr(E.r32(g + 4 + 4 * l)) for l in range(lv)])
boot_sizes = sorted(live.values())
print('   boot RT 2..6 kernel blocks', boot_sizes, '= %d B' % sum(boot_sizes))
check('boot: Halo made RT 2..6 through D3D (5 blocks 16/16/32/32/88 KB, mark byte still 1)',
      boot_sizes == [16384, 16384, 32768, 32768, 90112] and E.mem(sp + 0x13, 1) == b'\x01', boot_sizes)
for nm in ('RT2', 'RT4', 'RT6'):
    t, ss = stock[nm]
    print('   %s tex %s surfaces %s' % (nm, [hex(x) for x in t], [[hex(x) for x in s] for s in ss]))
BOOT_LIVE = dict(live)

# ---- res_halo_apply per mode ----------------------------------------------------------------------------------------------------
E.call(S['res_boot_init'])
MODES = [(0, '480P'), (2, '480P WIDE'), (3, '720P'), (4, '1080I')]
def put(sym, v, n=1): E.mu.mem_write(S[sym], v.to_bytes(n, 'little'))
def knob(v): put('OCC_arena_on', v)
def act(): return E.mem(S['OCC_arena_act'], 1)[0]
def st(i): return E.r32(S['OCC_arena_st'] + 4 * i)
ST_BYTES, ST_STOCK, ST_ACT, ST_SW, ST_REFUSE, ST_WHY, ST_FAIL, ST_LEAK, ST_GIVEF, ST_INUSE, ST_MAX, ST_FRAME, ST_VIOL, ST_BIND = range(14)
AH = S['OCC_ar_h']; AS = S['OCC_ar_s']
def apply(mode):
    E.call(S['res_compute'], eax=mode)
    E.log.clear(); E.call(S['res_halo_apply'])
    return E.r32(S['g_res_W']), E.r32(S['g_res_H'])
def d3dlog(): return [n for n, a, c in E.log if n not in ('HeapAlloc', 'HeapFree')]

knob(0)
stock_mode = {}; dq = {}
print('== knob 0: the stock path')
for mode, mn in MODES:
    w, h = apply(mode)
    q, qs = E.r32(0x2E35AC), E.r32(0x2E35B4)
    dq[mode] = (hdr(q, 5), hdr(qs))
    stock_mode[mode] = kbytes()
    lg = d3dlog()
    check('%s %dx%d: stock quarter by D3D, no arena, only the quarter allocation (+%d B)' % (mn, w, h, stock_mode[mode] - sum(boot_sizes)),
          act() == 0 and st(ST_BYTES) == 0 and set(BOOT_LIVE) <= set(live) and len(live) == len(BOOT_LIVE) + 1 and
          lg.count('MmAllocateContiguousMemoryEx') == 1 and set(lg) <= {'MmFreeContiguousMemory', 'MmAllocateContiguousMemoryEx'}, lg)
    print('      D3D quarter tex %s surf %s' % ([hex(x) for x in dq[mode][0]], [hex(x) for x in dq[mode][1]]))

print('== knob 1: the arena')
knob(1)
table = []
def slots():
    return [struct.unpack('<3I', E.mem(AS + 12 * i, 12)) for i in range(8)]
def pitch(h):
    if h[4]: return ((h[4] >> 24) + 1) * 64
    return (1 << (h[3] >> 20 & 15)) * (2 if (h[3] >> 8 & 0xFF) == 5 else 4)
HN = {0: 'Qtex', 1: 'Qsurf'}
hi = 2
for g, lv, nm in RT:
    HN[hi] = nm + 'tex'
    for l in range(lv): HN[hi + 1 + l] = nm + 'surf%d' % l
    hi += 1 + lv
def arena_checks(mode, mn, w, h, first):
    base = E.r32(S['OCC_ar_va']); nbytes = E.r32(S['OCC_ar_bytes']); phys = base & 0x0FFFFFFF
    check('%s: arena active, ONE kernel block = the arena (%d B), 16 KB aligned, stock RT 2..6 + quarter gone' % (mn, nbytes),
          act() == 1 and list(live.items()) == [(phys, nbytes)] and phys % 0x4000 == 0 and st(ST_BYTES) == nbytes, (hex(phys), live))
    sl = slots()
    ov = [(i, j) for i in range(8) for j in range(i + 1, 8) if sl[i][1] and sl[j][1] and sl[i][2] & sl[j][2] and
          sl[i][0] < sl[j][0] + sl[j][1] and sl[j][0] < sl[i][0] + sl[i][1]]
    check('%s: slots inside the block, page aligned, overlapping only with disjoint live phases' % mn,
          not ov and all(s[0] % 0x1000 == 0 and s[0] + s[1] <= nbytes for s in sl if s[1]), (sl, ov))
    qp = ((w // 2) * 4 + 63) & ~63
    expect = {0: (0, qp * (h // 2)), 1: (((qp * (h // 2)) + 0xFFF) & ~0xFFF, 87040)}
    check('%s: layout Q @0 (%d B), R6 @page(Q), R2 / R3 / R4 / R5 inside R6 level 0' % (mn, qp * (h // 2)),
          sl[0][:2] == expect[0] and sl[1][:2] == expect[1] and sl[2][:2] == (expect[1][0], 0x8000) and sl[3][:2] == (expect[1][0] + 0x8000, 0x8000)
          and sl[4][:2] == (expect[1][0], 0x4000) and sl[5][:2] == (expect[1][0] + 0x4000, 0x4000), sl[:6])
    # headers Halo reads
    gq, gqs = E.r32(0x2E35AC), E.r32(0x2E35B4)
    Q, QS = hdr(gq), hdr(gqs)
    check('%s: quarter globals -> arena headers; Format / Size == D3D\'s own quarter for this mode; Data = arena + 0' % mn,
          gq == AH and gqs == AH + 24 and Q[3:5] == dq[mode][0][3:5] and QS[3:5] == dq[mode][1][3:5] and Q[1] == phys and QS[1] == phys
          and Q[0] == 0x40100 and QS[0] == 0x50100 and QS[5] == AH, ([hex(x) for x in Q], [hex(x) for x in QS]))
    ok = True; bad = []; hi = 2
    for g, lv, nm in RT:
        t = E.r32(g); T = hdr(t); st5, ss = stock[nm]
        slot = {'RT2': 2, 'RT3': 3, 'RT4': 4, 'RT5': 5, 'RT6': 1}[nm]
        good = (t == AH + 24 * hi and T[0] == 0x40100 and T[2:5] == st5[2:5] and T[1] == phys + sl[slot][0])
        for l in range(lv):
            s = E.r32(g + 4 + 4 * l); SS = hdr(s)
            good &= (s == AH + 24 * (hi + 1 + l) and SS[0] == 0x50100 and SS[2:5] == ss[l][2:5] and SS[5] == t and
                     SS[1] - T[1] == ss[l][1] - st5[1] and pitch(SS) >= 64)
        if not good: ok = False; bad.append(nm)
        hi += 1 + lv
    check('%s: RT 2..6 globals -> arena headers: D3D\'s Format / Size / mip offsets, Data in their slot, parents, pitch >= 64' % mn, ok, bad)
    table.append((mn, w, h, stock_mode[mode], nbytes, st(ST_STOCK)))
    check('%s: arena_st STOCK (the build\'s number) == the stock kernel bytes measured here (%d)' % (mn, stock_mode[mode]),
          st(ST_STOCK) == stock_mode[mode], st(ST_STOCK))

first = True
for mode, mn in MODES:
    destroyed.clear(); frees.clear()
    w, h = apply(mode)
    if first:
        nd = len(destroyed)
        check('first knob-1 switch: 5 stock textures + 8 level surfaces + the D3D quarter destroyed by D3D (15 headers), no bad free',
              nd == 15 and not bad_free and st(ST_LEAK) == 0, (nd, bad_free))
        first = False
    arena_checks(mode, mn, w, h, first)
print('   memory per mode (live kernel contiguous bytes; build numbers: arena_st[BYTES] / [STOCK]):')
print('   %-10s %-10s %12s %12s %10s' % ('mode', 'W x H', 'stock B', 'arena B', 'net B'))
for mn, w, h, sb, ab, bs in table:
    print('   %-10s %-10s %12d %12d %10d' % (mn, '%dx%d' % (w, h), sb, ab, ab - sb))
check('memory: net <= 0 in every mode (-98,304 B: RT 2..6 inside the arena)', all(ab - sb == -98304 for mn, w, h, sb, ab, bs in table),
      [ab - sb for mn, w, h, sb, ab, bs in table])

# ---- allocator API (slot 6 / 7 are free in S2) ------------------------------------------------------------------------------------
sl = slots(); q = sl[1][0]; nbytes = E.r32(S['OCC_ar_bytes'])
SHD, TR, POST, HUD, MIR = 2, 4, 8, 16, 1
def place(i, off, n, lv):
    E.call(S['OCC_ar_place'], args=(i, off, n, lv)); return E.mu.reg_read(UC_X86_REG_EAX)
cases = [('overlaps RT 2 in SHD', (6, q, 0x8000, SHD), 0), ('overlaps RT 6 in TR', (6, q + 0x10000, 0x1000, TR), 0),
         ('overlaps the quarter on a mirror frame', (6, 0, 0x1000, MIR), 0), ('misaligned offset', (6, q + 0x800, 0x1000, HUD), 0),
         ('past the block end', (6, nbytes - 0x1000, 0x2000, HUD), 0), ('no live phase', (6, q + 0x8000, 0x1000, 0), 0),
         ('zero bytes', (6, q, 0, HUD), 0), ('slot id out of range', (8, q, 0x1000, HUD), 0),
         ('RT 3 range in HUD (RT 3 / RT 6 not live then)', (6, q + 0x8000, 0x8000, HUD), 1),
         ('then another HUD slot over it', (7, q + 0x8000, 0x1000, HUD), 0)]
res = [(nm, place(*a), want) for nm, a, want in cases]
check('ar_place: refuses overlap in a shared phase / misalignment / range / empty; allows reuse by timing',
      all(got == want for nm, got, want in res), [(nm, got) for nm, got, want in res if got != want])
E.mu.mem_write(AS + 12 * 6, bytes(24))
SCR = 0x80E10000
def mkhdr(fmt, size):
    E.mu.mem_write(SCR, struct.pack('<6I', 0x40001, 0, 0, fmt, size, 0))
    E.call(S['OCC_ar_hdr'], args=(SCR + 0x40, SCR, 0x40000, 2, 0)); return E.mu.reg_read(UC_X86_REG_EAX), hdr(SCR + 0x40)
r16 = mkhdr(0x04410529, 0)                                     # R5G6B5 swizzled 16 x 16: 32 B rows
r32 = mkhdr(0x05510529, 0)                                     # R5G6B5 swizzled 32 x 32: 64 B rows
l64 = mkhdr(0x00011229, (0 << 24) | (15 << 12) | 15)           # linear 16x16 x 4 B, pitch 64
q2 = sl[2][0]
check('ar_hdr: a 16-bit render level < 32 px (pitch 32 B) refused and zeroed; 64 B swizzled / linear accepted, Data = slot',
      r16[0] == 0 and r16[1] == [0] * 6 and r32[0] == 1 and r32[1][1] == (E.r32(S['OCC_ar_va']) & 0x0FFFFFFF) + q2 and l64[0] == 1, (r16, r32, l64))
E.call(S['OCC_ar_hdr'], args=(SCR + 0x40, SCR, 0x40000, 2, 0x8000))
check('ar_hdr: an offset past the slot is refused', E.mu.reg_read(UC_X86_REG_EAX) == 0)

# ---- ripple re-arm at window begin (gm_wb) -------------------------------------------------------------------------------------
def run_wb():
    E.stubs[S['hy_rtt_begin']] = ('hy_rtt_begin', 0, None); E.stubs[S['sky_decide']] = ('sky_decide', 0, None)
    hk = E.mu.hook_add(UC_HOOK_CODE, lambda uc, a, s, u: uc.emu_stop(), begin=S['gm_common'], end=S['gm_common'])
    E.mu.mem_write(0x2E350D, b'\0'); E.call(S['gm_wb']); E.mu.hook_del(hk)
    return E.mem(0x2E350D, 1)[0]
on = run_wb()
put('OCC_arena_act', 0); off = run_wb(); put('OCC_arena_act', 1)
check('gm_wb: arena active -> 0x2E350D = 1 at every window begin; arena off -> untouched (stock: frame begin only)', on == 1 and off == 0, (on, off))

# ---- telemetry: rt74_srt -> arena_bind (telem builds) ---------------------------------------------------------------------------
if TELEM:
    def bind(s):
        hk = E.mu.hook_add(UC_HOOK_CODE, lambda uc, a, z, u: uc.emu_stop(), begin=0x1812C5, end=0x1812C5)
        E.call(S['rt74_srt'], args=(s, 0)); E.mu.hook_del(hk)
    w, h = apply(3); sl = slots()
    b0 = [st(ST_BIND + i) for i in range(15)]
    E.w32(0x1F8C70, 100); bind(AH + 24 * 3); bind(AH + 24 * 5)                         # frame 100: RT2 + RT3 (a shadow)
    for l in range(4): bind(AH + 24 * (11 + l))                                        # ripple levels
    bind(AH + 24 * 7); bind(AH + 24 * 9); bind(AH + 24 * 7); bind(0x80E00000)           # sun RT4 / RT5, sensor RT4, the back buffer
    E.w32(0x1F8C70, 101); bind(AH + 24 * 1)                                            # frame 101: the quarter (camo)
    u100 = st(ST_INUSE)
    E.w32(0x1F8C70, 102); bind(AH + 24 * 3)
    u101 = st(ST_INUSE)
    b1 = [st(ST_BIND + i) - b0[i] for i in range(15)]
    check('telem: bind counters per header through rt74_srt (back buffer not counted)',
          b1 == [0, 1, 0, 2, 0, 1, 0, 2, 0, 1, 0, 1, 1, 1, 1], b1)
    check('telem: bytes in use per frame = union of the bound slots (frame 100: 87,040 = R6 covers RT 2..5; frame 101: the quarter), max',
          u100 == 87040 and u101 == sl[0][1] and st(ST_MAX) >= max(u100, u101), (u100, u101, st(ST_MAX)))

    if True:                                                                           # F4: Halo's globals still point at the arena headers
        E.w32(0x1F8C70, 103); bind(AH + 24 * 3); v0 = st(ST_VIOL)
        g3 = E.r32(0x2E35C8); E.w32(0x2E35C8, 0x2E35C8)                                # a stray store over RT 3's surface global
        E.w32(0x1F8C70, 104); bind(AH + 24 * 3); v1 = st(ST_VIOL)
        E.w32(0x2E35C8, g3); E.w32(0x1F8C70, 105); bind(AH + 24 * 3); v2 = st(ST_VIOL)
        check('telem F4: globals intact -> 0 violations; a global moved off the arena header -> +1 (once); restored -> no more',
              v0 == 0 and v1 == 1 and v2 == 1, (v0, v1, v2))

# ---- same-mode request applies a knob change (res_switch .same -> .halo) ------------------------------------------------------------
for nm in ('res_gpu_idle', 'OCC_gown_res_begin', 'OCC_gown_res_end', 'hybrid_free', 'hybrid_alloc', 'aa1x_alloc'):
    E.stubs[S[nm]] = (nm, 0 if nm != 'OCC_gown_res_end' else 0, None)
E.call(S['res_compute'], eax=3)
for k, v in (('g_res_cur', 3), ('g_force_reset', 0)): E.w32(S[k], v)
E.w32(S['g_cur_ms'], E.r32(S['g_res_ms'])); E.w32(S['g_cur_bbcount'], E.r32(S['g_res_bbcount']))
n0 = E.r32(S['g_res_switches'])
E.call(S['res_switch'], eax=3)
check('same-mode request, knob 1 = in force: nothing done (.same)', E.r32(S['g_res_switches']) == n0 and act() == 1)
knob(0); E.call(S['res_switch'], eax=3)
check('same-mode request, knob 0 while active: the Halo side re-applied -> arena off, stock RT 2..6 + D3D quarter back, no leak',
      E.r32(S['g_res_switches']) == n0 + 1 and act() == 0 and len(live) == 6 and kbytes() == stock_mode[3] and E.r32(S['OCC_ar_va']) == 0,
      (act(), sorted(live.values())))
ok = True
for g, lv, nm in RT:
    t = E.r32(g); T = hdr(t, 5)
    ok &= T[0] == stock[nm][0][0] and T[2:5] == stock[nm][0][2:5]
    for l in range(lv): ok &= hdr(E.r32(g + 4 + 4 * l))[2:5] == stock[nm][1][l][2:5] and hdr(E.r32(g + 4 + 4 * l))[0] == stock[nm][1][l][0]
check('knob 0 again: RT 2..6 re-made by D3D with the boot headers (references, Format, Size)', ok)
n1 = E.r32(S['g_res_switches']); E.call(S['res_switch'], eax=3)
check('same-mode request, knob 0 = in force: nothing done', E.r32(S['g_res_switches']) == n1 and act() == 0)

# ---- refusal: a stock target still referenced -> nothing released ----------------------------------------------------------------
s3 = E.r32(0x2E35C8); E.w32(s3, E.r32(s3) | 0x80000)                                  # RT 3's surface: an internal (bound) reference
knob(1); r0 = st(ST_REFUSE); before = dict(live); destroyed.clear()
w, h = apply(3)
check('refusal: RT 3 surface bound -> arena off, refusals +1, why = 0x2E35C8, RT 2..6 kept, only the stock quarter re-made',
      act() == 0 and st(ST_REFUSE) == r0 + 1 and st(ST_WHY) == 0x2E35C8 and kbytes() == stock_mode[3] and len(destroyed) == 2,
      (act(), st(ST_REFUSE), hex(st(ST_WHY)), len(destroyed)))
# F3: knob on but refused: a same-mode request is done ONCE (knob value last applied), then nothing
put('OCC_arena_app', 0); n2 = E.r32(S['g_res_switches']); r1 = st(ST_REFUSE)
E.call(S['res_switch'], eax=3); n3 = E.r32(S['g_res_switches']); r2 = st(ST_REFUSE)
E.call(S['res_switch'], eax=3); E.call(S['res_switch'], eax=3); n4 = E.r32(S['g_res_switches'])
check('F3: knob 1, arena refused: the first same-mode request re-applies once (refusal +1), the next two do nothing',
      n3 == n2 + 1 and r2 == r1 + 1 and n4 == n3 and act() == 0, (n2, n3, n4, r1, r2))
E.w32(s3, E.r32(s3) & ~0x80000)
w, h = apply(3)
check('after the reference is gone: arena on at the next switch', act() == 1 and kbytes() == stock_mode[3] - 98304)

# ---- F1: give-back with a failing creation: the arena stays, no global dangles, nothing leaks -------------------------------------
rt6n = [n for n, al, hi_, pr in allocs[:5] if (n + 0xFFF) & ~0xFFF == 90112][0]
def rt_globals_arena():
    return all(E.r32(g + 4 * l) == AH + 24 * (2 + sum(1 + x[1] for x in RT[:i]) + l) for i, (g, lv, nm) in enumerate(RT) for l in range(lv + 1)) \
        and E.r32(0x2E35AC) == AH and E.r32(0x2E35B4) == AH + 24
w, h = apply(3); arena_kb = kbytes(); sw0 = E.r32(S['OCC_ar_va'])
knob(0); REFUSE[0] = rt6n; g0 = st(ST_GIVEF); destroyed.clear(); allocs.clear()
w, h = apply(3)
check('F1: knob 0, RT 6 creation refused -> give-back counted (GIVEF +1), arena kept (act 1, same block), every global still on an arena header',
      st(ST_GIVEF) == g0 + 1 and act() == 1 and E.r32(S['OCC_ar_va']) == sw0 and rt_globals_arena(), (st(ST_GIVEF), act()))
check('F1: the stock textures made before the failure were Released again: kernel bytes unchanged, block not freed',
      kbytes() == arena_kb and len(live) == 1 and not frees[-1:] == [sw0 & 0x0FFFFFFF], (kbytes(), arena_kb, len(live)))
REFUSE[0] = None; w, h = apply(3)
check('F1: memory back -> the next switch gives the stock targets back (act 0, stock bytes, no leak)',
      act() == 0 and E.r32(S['OCC_ar_va']) == 0 and kbytes() == stock_mode[3] and len(live) == 6, (act(), sorted(live.values())))
knob(1); w, h = apply(3)

# ---- allocation failure: back to stock -------------------------------------------------------------------------------------------
w, h = apply(4)
REFUSE[0] = 921600 + 90112                     # the 720P arena request
f0 = st(ST_FAIL); w, h = apply(3)
REFUSE[0] = None
check('arena allocation refused at a switch (1080I -> 720P): fail +1, stock RT 2..6 re-made, quarter by the stock path, no leak',
      st(ST_FAIL) == f0 + 1 and act() == 0 and E.r32(S['OCC_ar_va']) == 0 and kbytes() == stock_mode[3] and len(live) == 6,
      (st(ST_FAIL), act(), sorted(live.values())))
print('   kernel requests seen (size, align, highest, protect), last 4:', allocs[-4:])
print('ALL OK' if not fails else 'FAILURES')
sys.exit(bool(fails))
